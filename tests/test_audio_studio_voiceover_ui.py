"""Voiceover & Script and Batch Replace headless: catalog, stale filters, deep links, batch check and write."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import threading
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from cdmw.core.archive_wwise_pasound import pasound_path
from cdmw.core.paloc_format import LocalizationEntry, encode_paloc
from tests.test_archive_wwise_bank_structure import vorbis
from tests.test_archive_wwise_pasound import encode_pasound, synthetic_pasound
from tests.test_audio_studio_domain import _Entry
from tests.test_audio_studio_workspace import _pump
from tests.test_audio_voiceover import NAMED, NAMED_DLC, NAMED_KO, NUMERIC, _write_wav


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class _VoiceEntry(_Entry):
    def __init__(self, path, data=b"", package="0006"):
        super().__init__(path, data)
        self.package_folder = package


@pytest.fixture
def studio(app, monkeypatch, tmp_path):
    from cdmw.core.archive_wwise_pasound import SHARED_WWISE_NAME_INDEX
    from cdmw.ui.audio_studio.workspace import AudioStudioHost, AudioStudioWorkspace

    SHARED_WWISE_NAME_INDEX.clear()
    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data",
                        lambda entry, **_kw: (entry.data, False, ""))
    quest = encode_paloc([LocalizationEntry(1, "questdialog_main_0001_00010", "We ride at dawn.")])
    ai = encode_paloc([LocalizationEntry(1, "aidialog_bump_00081", "Watch it!")])
    entries = [
        _VoiceEntry(pasound_path("sound"), encode_pasound(synthetic_pasound())),
        _VoiceEntry(NAMED, vorbis(8, 32, samples=96000)),
        _VoiceEntry(NAMED_KO, vorbis(8, 32)),
        _VoiceEntry(NAMED_DLC, vorbis(8, 32), package="dlc/dlc_01/0006"),
        _VoiceEntry(NUMERIC, vorbis(8, 32), package="0004"),
        _VoiceEntry("gamedata/stringtable/binary__/eng/questdialog.paloc", quest),
        _VoiceEntry("gamedata/stringtable/binary__/eng/aidialog.dlc_01.paloc", ai),
    ]
    mapping = {entry.path.casefold(): (entry,) for entry in entries}
    calls = {"translation": [], "writes": [], "wwise": []}
    host = AudioStudioHost(
        entries_by_normalized_path=lambda: mapping,
        archive_entries=lambda: entries,
        open_translation=lambda language, key: calls["translation"].append((language, key)),
        write_loose_files=lambda build, label_path: calls["writes"].append((build, label_path)),
        dmm_selected_language=lambda: "korean",
        wwise_console_path=lambda: "",
        save_wwise_console_path=lambda path: calls["wwise"].append(path),
        cache_dir=tmp_path / "cache",
    )
    workspace = AudioStudioWorkspace(host)
    workspace.calls = calls
    workspace.resize(1200, 800)
    workspace.show()
    assert _pump(app, lambda: workspace.names is not None)
    workspace.tabs.setCurrentWidget(workspace.voiceover_page)
    assert _pump(app, lambda: workspace.voiceover_page.catalog is not None and workspace.voiceover_page.table.rowCount())
    yield workspace
    workspace.shutdown()
    workspace.runner.wait_for_done(5000)
    workspace.close()
    workspace.deleteLater()
    app.processEvents()
    SHARED_WWISE_NAME_INDEX.clear()


def _rows(page):
    return [page.table.item(row, 0).text() for row in range(page.table.rowCount())]


def test_catalog_lists_named_lines_with_speakers_and_subtitles(app, studio) -> None:
    page = studio.voiceover_page
    assert page.catalog.matched == 3
    assert "4 voice lines (3 named)" in page.status_label.text() or page.table.rowCount() == 3
    texts = {page.table.item(row, 0).text(): page.table.item(row, 6).text() for row in range(page.table.rowCount())}
    assert texts["unique_kliff_questdialog_main_0001_00010"] == "We ride at dawn."
    speakers = [page.speaker_combo.itemText(index) for index in range(page.speaker_combo.count())]
    assert speakers[:3] == ["", "unique_kliff", "nhm_adult_soldier_3"]


def test_filters_by_language_source_and_text_and_the_last_request_wins(app, studio) -> None:
    page = studio.voiceover_page
    page.language_combo.setCurrentIndex(page.language_combo.findData("korean"))
    page.refilter()
    assert _pump(app, lambda: _rows(page) == ["unique_kliff_questdialog_main_0001_00010"]
                 and page.table.item(0, 2).text() == "korean")
    assert "korean" not in page.advisory_label.text()  # DMM is set to Korean: no advisory
    page.language_combo.setCurrentIndex(page.language_combo.findData("english(us)"))
    page._refresh_advisory()
    assert "DMM is set to korean" in page.advisory_label.text()
    page.language_combo.setCurrentIndex(0)
    page.source_combo.setCurrentIndex(page.source_combo.findData("dlc_01"))
    # Several requests in a row: only the newest is shown.
    page.search_edit.setText("nothing")
    page.refilter()
    page.search_edit.setText("watch it")
    page.refilter()
    assert _pump(app, lambda: _rows(page) == ["nhm_adult_soldier_3_aidialog_bump_00081"])
    page.source_combo.setCurrentIndex(0)
    page.search_edit.setText("")
    page.named_only.setChecked(False)
    page.refilter()
    assert _pump(app, lambda: page.table.rowCount() == 4)


def test_edit_subtitle_opens_edit_translations_on_the_key(app, studio) -> None:
    page = studio.voiceover_page
    row = _rows(page).index("unique_kliff_questdialog_main_0001_00010")
    page.table.selectRow(row)
    page.edit_selected_subtitle()
    assert studio.calls["translation"] == [("eng", "questdialog_main_0001_00010")]


def test_add_to_batch_then_check_refuses_named_wav_without_wwise(app, studio, tmp_path) -> None:
    page = studio.voiceover_page
    page.table.selectRow(_rows(page).index("unique_kliff_questdialog_main_0001_00010"))
    page.add_selected_to_batch()
    batch = studio.batch_page.replacer
    assert studio.tabs.currentWidget() is studio.batch_page
    assert batch.targets == [NAMED]
    folder = tmp_path / "replacements"
    folder.mkdir()
    _write_wav(folder / "unique_kliff_questdialog_main_0001_00010.wav", [1] * 4800)
    assert batch.match_folder(folder) == 1
    batch.check()
    assert _pump(app, lambda: batch.plan is not None)
    assert batch.plan.refused and "Wwise 2023.1" in batch.plan.refused[0].refusal
    assert not batch.write_button.isEnabled()
    assert batch.table.item(0, 2).text() == "Refused"
    assert "DMM is set to korean" in batch.advisory_label.text()


def test_a_wem_replacement_checks_clean_and_hands_the_build_to_the_writer(app, studio, tmp_path) -> None:
    batch = studio.batch_page.replacer
    batch.add_targets([NAMED])
    mine = tmp_path / "mine.wem"
    mine.write_bytes(vorbis(4, 16, samples=48000))
    batch.set_source(NAMED, str(mine))
    batch.check()
    assert _pump(app, lambda: batch.plan is not None)
    item = batch.plan.items[0]
    assert item.route == "wem_as_is"
    assert any("shorter" in warning for warning in item.warnings)  # 1.0 s against 2.0 s
    assert batch.write_button.isEnabled()
    batch.write_button.click()
    (build, label_path), = studio.calls["writes"]
    assert label_path == NAMED
    notes = []
    files = build(lambda _message: None, threading.Event(), notes)
    assert files == [(NAMED, mine.read_bytes())]
    assert any("DMM is set to korean" in note for note in notes)


def test_wwise_console_path_is_saved_and_explained(app, studio, tmp_path) -> None:
    batch = studio.batch_page.replacer
    console = tmp_path / "Wwise2023.1.9" / "WwiseConsole.exe"
    console.parent.mkdir()
    console.write_bytes(b"MZ")
    batch.wwise_edit.setText(str(console))
    batch._save_wwise()
    assert studio.calls["wwise"][-1] == str(console)
    assert "named voice lines can take" in batch.wwise_status.text()
    assert batch.wwise_console() == str(console)
    batch.wwise_edit.setText("")
    batch._save_wwise()
    assert "only a .wem" in batch.wwise_status.text()


def test_export_runs_on_its_lane_and_publishes_a_finished_folder(app, studio, tmp_path, monkeypatch) -> None:
    page = studio.voiceover_page

    def fake_export(entry, output_path, *, subsong=0):
        _write_wav(Path(output_path), [1, 2, 3])
        return Path(output_path)

    monkeypatch.setattr("cdmw.core.archive_audio.export_archive_audio_as_wav", fake_export)
    monkeypatch.setattr("cdmw.ui.audio_studio.voiceover_page.QFileDialog.getExistingDirectory",
                        lambda *_args, **_kw: str(tmp_path))
    page.table.selectRow(0)
    page.export_selected()
    assert _pump(app, lambda: "Exported" in page.status_label.text())
    assert (tmp_path / "voice_export").is_dir()
    assert any(path.suffix == ".csv" for path in (tmp_path / "voice_export").iterdir())


def test_exporting_every_match_asks_first(app, studio, monkeypatch) -> None:
    from PySide6.QtWidgets import QMessageBox

    page = studio.voiceover_page
    page.table.clearSelection()
    asked = []
    monkeypatch.setattr("cdmw.ui.audio_studio.voiceover_page.QMessageBox.question",
                        lambda *args, **_kw: asked.append(args[2]) or QMessageBox.StandardButton.No)
    monkeypatch.setattr("cdmw.ui.audio_studio.voiceover_page.QFileDialog.getExistingDirectory",
                        lambda *_args, **_kw: pytest.fail("no folder is asked for after No"))
    page.export_selected()
    assert asked and "Export all 3 voice lines" in asked[0]
    assert not studio.runner.is_busy("vo_export")
