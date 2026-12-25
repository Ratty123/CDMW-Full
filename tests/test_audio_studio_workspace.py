"""Audio & Voiceover headless: construction, lanes and stale results, the mixer write hand-off, routing."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import threading
import time

import pytest
from PySide6.QtWidgets import QApplication

from cdmw.core.archive_wwise_pasound import pasound_path, wwise_short_id
from cdmw.domain.audio.bus_mixer import INIT_BANK_PATH
from tests.test_archive_wwise_pasound import encode_pasound, synthetic_pasound
from tests.test_audio_studio_domain import SFX, _Entry, event_bank, init_bank


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _pump(app, condition, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    app.processEvents()
    return condition()


STEPS_PATH = f"sound/windows/{wwise_short_id('zz_bank_steps')}.bnk"


@pytest.fixture
def archives(monkeypatch):
    from cdmw.core.archive_wwise_pasound import SHARED_WWISE_NAME_INDEX

    SHARED_WWISE_NAME_INDEX.clear()
    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data",
                        lambda entry, **_kw: (entry.data, False, ""))
    entries = [
        _Entry(pasound_path("sound"), encode_pasound(synthetic_pasound())),
        _Entry(STEPS_PATH, event_bank()),
        _Entry(INIT_BANK_PATH, init_bank()),
        _Entry("sound/soundconfig.xml", b'<Config Event="zz_step"/>'),
    ]
    mapping = {entry.path.casefold(): (entry,) for entry in entries}
    yield mapping
    SHARED_WWISE_NAME_INDEX.clear()


@pytest.fixture
def studio(app, archives, tmp_path):
    from cdmw.ui.audio_studio.workspace import AudioStudioHost, AudioStudioWorkspace

    writes = []
    host = AudioStudioHost(entries_by_normalized_path=lambda: archives,
                           write_bank_plan=lambda path, plan, lines: writes.append((path, plan, lines)),
                           cache_dir=tmp_path / "cache")
    workspace = AudioStudioWorkspace(host)
    workspace.writes = writes
    workspace.resize(1100, 700)
    workspace.show()
    assert _pump(app, lambda: workspace.names is not None)
    yield workspace
    workspace.shutdown()
    workspace.runner.wait_for_done(5000)
    workspace.close()
    workspace.deleteLater()
    app.processEvents()


def test_opening_reads_names_and_lists_banks(app, studio) -> None:
    assert studio.objectName() == "audio_studio"
    assert [studio.tabs.tabText(index) for index in range(studio.tabs.count())] == [
        "Voice Lines", "Sounds", "Volume", "Sound Banks", "Sound Configs"]
    # It opens on the voice lines; the raw banks and configs wait behind Advanced.
    assert studio.tabs.currentWidget() is studio.voiceover_page
    assert not studio.tabs.isTabVisible(studio.tabs.indexOf(studio.hirc_page))
    studio.tabs.set_advanced_shown(True)
    assert studio.tabs.isTabVisible(studio.tabs.indexOf(studio.config_page))
    listed = [studio.hirc_page.bank_list.item(row).text() for row in range(studio.hirc_page.bank_list.count())]
    assert listed == ["Init", "zz_bank_steps"]
    assert "sounds in" in studio.status_label.text()


def test_the_button_to_the_advanced_pages_is_in_sight(app, studio) -> None:
    advanced = studio.tabs.advanced_button
    assert advanced.isVisible() and not advanced.visibleRegion().isEmpty()
    assert studio.rect().contains(advanced.mapTo(studio, advanced.rect().center()))


def test_choosing_a_bank_fills_the_named_event_tree(app, studio) -> None:
    page = studio.hirc_page
    page.bank_list.setCurrentRow(1)
    assert _pump(app, lambda: page.tree.topLevelItemCount() > 0)
    assert page.tree.topLevelItem(0).text(0).startswith("zz_step")
    assert "zz_bank_steps" in page.header_label.text()
    page.tree_filter.setText("nothing like this")
    page._fill_tree()
    assert page.tree.topLevelItemCount() == 0


def test_open_path_routes_banks_the_init_bank_and_pasound(app, studio) -> None:
    from cdmw.ui.audio_studio.workspace import TAB_HIRC, TAB_MIXER

    studio.open_path(INIT_BANK_PATH)
    assert studio.tabs.currentIndex() == TAB_MIXER
    studio.open_path(STEPS_PATH.upper())
    assert studio.tabs.currentIndex() == TAB_HIRC
    assert _pump(app, lambda: studio.hirc_page.view is not None)
    studio.open_path(pasound_path("sound"))
    assert "Names from .pasound" in studio.status_label.text()


def test_sounds_lists_every_named_sound_and_replaces_one(app, studio, archives, tmp_path, monkeypatch) -> None:
    from cdmw.ui.audio_studio.workspace import TAB_SOUNDS

    page, tray = studio.sounds_page, studio.replacements
    studio.tabs.setCurrentIndex(TAB_SOUNDS)
    listed = [page.sounds.item(row, 0).text() for row in range(page.sounds.rowCount())]
    assert "zz_step" in listed
    page.search_edit.setText("zz nothing")
    page.apply_search()
    assert all(page.sounds.isRowHidden(row) for row in range(page.sounds.rowCount()))
    page.search_edit.setText("steps zz_step")  # the bank's name finds it too
    page.apply_search()
    row = listed.index("zz_step")
    assert not page.sounds.isRowHidden(row)
    page.sounds.selectRow(row)
    assert _pump(app, lambda: page.versions.rowCount() > 0)
    assert page.versions.item(0, 0).text() == f"1 of {page.versions.rowCount()}"

    mine = tmp_path / "mine.wav"
    mine.write_bytes(b"RIFF")
    monkeypatch.setattr("cdmw.ui.audio_studio.replacements.QFileDialog.getOpenFileName",
                        lambda *_args, **_kw: (str(mine), ""))
    page.replace_versions([0])
    assert len(tray.targets) == 1 and tray.sources[tray.targets[0]] == str(mine)
    assert tray.table.item(0, 0).text().startswith("zz_step")
    assert tray.write_button.isVisible() and tray.write_button.isEnabled()
    assert tray.list_button.text() == "Replacements (1)"
    tray.show_list()
    tray.table.selectRow(0)
    tray.remove_button.click()
    assert not tray.targets and tray.write_button.isHidden()


def test_the_mixer_hands_its_plan_to_the_loose_mod_writer(app, studio) -> None:
    from cdmw.ui.audio_studio.workspace import TAB_MIXER

    studio.tabs.setCurrentIndex(TAB_MIXER)
    page = studio.mixer_page
    assert _pump(app, lambda: page.view is not None)
    assert "BusVolume is a bus's own gain" in page.status_label.toolTip()
    assert studio.replacements.write_button.isHidden()  # nothing to export yet
    row = next(index for index, bus in enumerate(page.view.rows) if bus.object_id == SFX)
    page.table.item(row, 4).setText("-12")
    assert "1 volume change" in studio.replacements.status_label.text()
    studio.replacements.write_button.click()
    assert len(studio.writes) == 1
    path, plan, lines = studio.writes[0]
    assert path == INIT_BANK_PATH
    assert [(edit.object_id, edit.target, edit.value) for edit in plan.values] == [(SFX, "property:BusVolume", -12.0)]
    assert lines and "-12" in lines[0]


def test_configs_load_read_only_with_names(app, studio) -> None:
    from cdmw.ui.audio_studio.workspace import TAB_CONFIGS

    studio.tabs.setCurrentIndex(TAB_CONFIGS)
    page = studio.config_page
    assert _pump(app, lambda: page.views)
    assert page.text.isReadOnly()
    assert page.names.count() == 1


def test_runner_drops_stale_results_and_rejects_everything_after_shutdown(app) -> None:
    from cdmw.workers.audio_studio_workers import AudioStudioTaskRunner

    runner = AudioStudioTaskRunner()
    results, failures = [], []
    runner.succeeded.connect(lambda lane, result: results.append((lane, result)))
    runner.failed.connect(lambda lane, message: failures.append((lane, message)))
    release = threading.Event()
    stopped = []

    def slow(stop_event):
        release.wait(5)
        stopped.append(stop_event.is_set())
        return "old"

    runner.submit("bank", slow)
    runner.submit("bank", lambda _stop: "new")
    assert _pump(app, lambda: results)
    release.set()
    runner.wait_for_done(5000)
    app.processEvents()
    assert results == [("bank", "new")]
    assert stopped == [True]  # the replaced task saw its stop event
    runner.submit("bank", lambda _stop: (_ for _ in ()).throw(ValueError("bad bank")))
    assert _pump(app, lambda: failures)
    assert failures == [("bank", "bad bank")]

    gate = threading.Event()
    runner.submit("audition", lambda _stop: gate.wait(5) and "late")
    runner.shutdown()
    assert runner.submit("bank", lambda _stop: "after") == 0
    gate.set()
    runner.wait_for_done(5000)
    app.processEvents()
    assert results == [("bank", "new")]
    runner.deleteLater()


def test_shutdown_returns_at_once_and_clears_the_audition_cache(app, archives, tmp_path) -> None:
    from cdmw.ui.audio_studio.workspace import AudioStudioHost, AudioStudioWorkspace

    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "old.wav").write_bytes(b"RIFF")
    workspace = AudioStudioWorkspace(AudioStudioHost(entries_by_normalized_path=lambda: archives, cache_dir=cache))
    gate = threading.Event()
    workspace.runner.submit("bank", lambda _stop: gate.wait(5))
    started = time.monotonic()
    workspace.request_shutdown()
    assert time.monotonic() - started < 1.0
    assert list(cache.iterdir()) == []
    gate.set()
    workspace.runner.wait_for_done(5000)
    workspace.deleteLater()
    app.processEvents()


def test_without_scanned_archives_the_studio_says_what_to_do(app, tmp_path) -> None:
    from cdmw.ui.audio_studio.workspace import AudioStudioHost, AudioStudioWorkspace

    workspace = AudioStudioWorkspace(AudioStudioHost(entries_by_normalized_path=dict, cache_dir=tmp_path))
    workspace.show()
    app.processEvents()
    assert "Scan the game" in workspace.status_label.text()
    workspace.shutdown()
    workspace.deleteLater()
    app.processEvents()


def test_sound_bank_editor_keeps_its_columns_and_adds_names_last(app) -> None:
    from cdmw.core.archive_wwise_bank_plan import build_sound_bank_editor_model
    from cdmw.ui.archive_browser.sound_bank_editor import SoundBankEditorDialog

    model = build_sound_bank_editor_model(init_bank())
    dialog = SoundBankEditorDialog(None, "init.bnk (Init)", model,
                                   names=lambda object_id: "sfx (bus)" if object_id == SFX else "")
    headers = [dialog.table.horizontalHeaderItem(index).text() for index in range(dialog.table.columnCount())]
    assert headers == ["Object", "Type", "Value", "Stored", "New", "Unit", "Wwise name"]
    row = next(index for index, item in enumerate(model.rows) if item.object_id == SFX)
    assert dialog.table.item(row, 6).text() == "sfx (bus)"
    dialog._apply_filter("sfx (bus)")
    assert not dialog.table.isRowHidden(row)
    dialog.table.item(row, 4).setText("-4")
    assert [(edit.object_id, edit.value) for edit in dialog.value_edits()] == [(SFX, -4.0)]
    dialog.close()
    plain = SoundBankEditorDialog(None, "init.bnk", model)
    assert plain.table.item(row, 6).text() == ""
    plain.close()


def test_opening_before_the_scan_retries_when_shown_again(app, archives, tmp_path) -> None:
    from cdmw.ui.audio_studio.workspace import AudioStudioHost, AudioStudioWorkspace

    scanned = {}
    workspace = AudioStudioWorkspace(AudioStudioHost(entries_by_normalized_path=lambda: scanned, cache_dir=tmp_path))
    workspace.show()
    app.processEvents()
    assert "Scan the game" in workspace.status_label.text()
    scanned.update(archives)
    workspace.hide()
    workspace.show()
    assert _pump(app, lambda: workspace.names is not None)
    # Closing the widget (a detached window) does not end its workers; only the shell's shutdown does.
    workspace.close()
    assert not workspace.runner.closed
    workspace.request_shutdown()
    assert workspace.runner.closed
    workspace.runner.wait_for_done(5000)
    workspace.deleteLater()
    app.processEvents()


def test_the_voice_page_says_the_sounds_are_still_being_read(app, tmp_path) -> None:
    from cdmw.ui.audio_studio.workspace import AudioStudioHost, AudioStudioWorkspace

    workspace = AudioStudioWorkspace(AudioStudioHost(entries_by_normalized_path=dict, cache_dir=tmp_path,
                                                     game_root=lambda: str(tmp_path)))
    try:
        assert workspace.game_folder_scan_expected()
        workspace.voiceover_page.load_catalog()
        assert "Reading the game's sounds" in workspace.voiceover_page.status_label.text()
        workspace._scan_gave_nothing("No audio files were found in the configured game folder.")
        assert not workspace.game_folder_scan_expected()
        assert "Set your Crimson Desert game folder" in workspace.voiceover_page.status_label.text()
    finally:
        workspace.shutdown()
        workspace.deleteLater()
        app.processEvents()


def test_standalone_browser_falls_back_to_game_root_audio_scan(app, archives, tmp_path, monkeypatch) -> None:
    from cdmw.services import audio_studio_service
    from cdmw.ui.audio_studio.workspace import AudioStudioHost, AudioStudioWorkspace

    game_dir = tmp_path / "game"
    game_dir.mkdir()
    pamt = game_dir / "pad00000.pamt"
    pamt.write_bytes(b"")
    flat_entries = [entry for group in archives.values() for entry in group]
    monkeypatch.setattr("cdmw.core.archive_format.discover_pamt_files", lambda root: [pamt] if root == game_dir else [])
    monkeypatch.setattr("cdmw.core.archive_format.parse_archive_pamt", lambda _table: flat_entries)

    workspace = AudioStudioWorkspace(
        AudioStudioHost(
            entries_by_normalized_path=lambda: {},
            archive_entries=lambda: (),
            game_root=lambda: str(game_dir),
            cache_dir=tmp_path / "cache",
        )
    )
    workspace.resize(1100, 700)
    workspace.show()
    assert _pump(app, lambda: workspace.names is not None and workspace.hirc_page.bank_list.count() == 2)
    assert workspace.current_entries_mapping()
    assert len(workspace.current_archive_entries()) == len(flat_entries)
    workspace.hirc_page.bank_list.setCurrentRow(1)
    assert _pump(app, lambda: workspace.hirc_page.view is not None and workspace.hirc_page.tree.topLevelItemCount() > 0)
    workspace.shutdown()
    workspace.runner.wait_for_done(5000)
    workspace.close()
    workspace.deleteLater()
    app.processEvents()


def test_hirc_tree_smart_expands_on_bank_load_and_single_click_chain(app, studio) -> None:
    page = studio.hirc_page
    page.bank_list.setCurrentRow(1)
    assert _pump(app, lambda: page.tree.topLevelItemCount() > 0)

    top = page.tree.topLevelItem(0)
    play = top.child(0)
    container = play.child(0)
    first_sound = container.child(0)
    assert top.isExpanded()
    assert play.isExpanded()
    assert container.isExpanded()
    assert first_sound.isExpanded()
    assert page.tree.currentItem() is top

    page.collapse_all_button.click()
    assert not top.isExpanded()
    assert not play.isExpanded()

    top.setExpanded(True)
    app.processEvents()
    assert play.isExpanded()
    assert container.isExpanded()
    assert first_sound.isExpanded()

    page.expand_all_button.click()
    assert top.isExpanded() and container.isExpanded()

    page.tree_filter.setText("9002")
    page._fill_tree()
    filtered_top = page.tree.topLevelItem(0)
    assert filtered_top.isExpanded()
    assert filtered_top.child(0).child(0).isExpanded()


def test_bus_mixer_inspector_faders_presets_filters_and_pending_changes(app, studio) -> None:
    from cdmw.domain.audio.bus_mixer import BusMixerError
    from cdmw.ui.audio_studio.workspace import TAB_MIXER
    from tests.test_audio_studio_domain import MASTER, REVERB

    studio.tabs.setCurrentIndex(TAB_MIXER)
    page = studio.mixer_page
    assert _pump(app, lambda: page.view is not None)

    assert page.table.currentRow() == 0
    assert "master audio bus" in page.bus_title_label.text()

    sfx_row = next(index for index, bus in enumerate(page.view.rows) if bus.object_id == SFX)
    unnamed_row = next(index for index, bus in enumerate(page.view.rows) if bus.object_id == 4242)
    reverb_row = next(index for index, bus in enumerate(page.view.rows) if bus.object_id == REVERB)

    assert page.table.item(sfx_row, 2).text() == "-3 dB"
    assert page.table.item(sfx_row, 3).text() == "0 dB (default)"

    page.table.selectRow(sfx_row)
    app.processEvents()
    assert page.bus_volume_control.spin.value() == -3.0
    assert "master audio bus" in page.bus_meta_label.text()

    page.bus_volume_control.preset_buttons[-6.0].click()
    app.processEvents()
    assert page.table.item(sfx_row, 4).text() == "-6"
    assert page.pending_list.count() == 1
    assert page.reset_all_button.isVisible()
    assert [(e.object_id, e.target, e.value) for e in page.plan().values] == [(SFX, "property:BusVolume", -6.0)]

    page.bus_volume_control.reset_button.click()
    app.processEvents()
    assert page.table.item(sfx_row, 4).text() == ""
    assert page.pending_list.count() == 0

    page.table.item(sfx_row, 4).setText("-12")
    app.processEvents()
    assert page.bus_volume_control.spin.value() == -12.0
    assert page.pending_list.count() == 1

    # Groups without a name start hidden.
    assert page.named_only.isChecked()
    assert page.table.isRowHidden(unnamed_row)
    assert not page.table.isRowHidden(sfx_row)

    page.type_filter.setCurrentIndex(2)  # Auxiliary bus
    app.processEvents()
    assert not page.table.isRowHidden(reverb_row)
    assert page.table.isRowHidden(sfx_row)

    page.type_filter.setCurrentIndex(0)
    page.named_only.setChecked(False)
    page.modified_only.setChecked(True)
    app.processEvents()
    assert not page.table.isRowHidden(sfx_row)
    assert page.table.isRowHidden(reverb_row)

    page.reset_all_button.click()
    app.processEvents()
    assert page.plan().empty
    assert page.pending_list.count() == 0

    page.modified_only.setChecked(False)
    page.table.item(sfx_row, 4).setText("bad")
    app.processEvents()
    assert not page.pending_list.isVisible()
    assert "not a number" in page.pending_empty_label.text()
    with pytest.raises(BusMixerError):
        page.plan()
    assert MASTER in {bus.object_id for bus in page.view.rows}
