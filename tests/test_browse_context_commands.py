"""Browse Archives' right-click actions are registry commands whose state follows the real menu."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication

from cdmw.ui.archive_browser.context_commands import CONTEXT_COMMANDS, command_reason

SAMPLES = ("object/castle_gate.prefab", "character/cd_phm_00_body.pac", "character/modelproperty/cd_phm_00_body.pac_xml",
           "character/phm_basic.pab",
           "sound/voice_01.wem", "sound/ambience.bnk", "sound/bin__/windows/soundbanksinfo_english(us).pasound",
           "sequence/cutscene_01.paseq",
           "gamedata/inventory.staticinfobody", "action/player.paac", "ui/readme.txt")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def browse(app, tmp_path, preserve_app_appearance, monkeypatch):
    from cdmw.app.events import AppEventBus
    from cdmw.models import ArchiveEntry
    from cdmw.services.service_container import ServiceContainer
    from cdmw.services.settings_service import create_settings
    from cdmw.ui.main_window import MainWindow
    from cdmw.ui.shell.app_context import AppContext

    settings = create_settings(settings_file_path=tmp_path / "browse.cfg")
    context = AppContext(settings=settings, services=ServiceContainer.create_default(settings=settings),
                         event_bus=AppEventBus())
    with patch.dict(os.environ, {"CDMW_GUI_STARTUP_SMOKE": "1"}):
        window = MainWindow(app_context=context)
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.show()
        app.processEvents()
    archive = window.archive
    package = tmp_path / "game" / "0012"
    package.mkdir(parents=True)
    (package / "0.paz").write_bytes(b"x" * 16)
    entries = [ArchiveEntry(path, package / "0.pamt", package / "0.paz", 0, 1, 1, 0, 0) for path in SAMPLES]
    monkeypatch.setattr(archive, "archive_remote_bridge", None)
    archive.archive_entries = archive.archive_filtered_entries = entries
    archive.archive_tree.use_legacy_model()
    archive.archive_tree.set_archive_state(entries, mode="flat")
    app.processEvents()
    try:
        yield window
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
        # Retire this shell's application-wide layout policy before the next test shows a widget.
        app.sendPostedEvents(window, QEvent.Type.DeferredDelete)


def test_each_commands_reason_is_empty_exactly_when_the_menu_offers_its_entry(browse):
    from cdmw.mcp.ui_menus import clean_label
    from cdmw.mcp.ui_tree import act

    archive = browse.archive
    file_specs = [spec for spec in CONTEXT_COMMANDS if spec.needs == "file"]
    for path in SAMPLES:
        name = path.rsplit("/", 1)[-1]
        listed = act(archive.archive_tree, "menu", row=name, window=browse)
        # A greyed-out entry is shown with its reason, as the command gives it.
        entries = [*listed["entries"], *(row for entry in listed["entries"] for row in entry.get("entries", ()))]
        offered = {clean_label(row["text"]) for row in entries if row.get("enabled", True)}
        assert archive._current_archive_entry().path == path
        for spec in file_specs:
            in_menu = clean_label(spec.menu_label or spec.label) in offered
            reason = command_reason(archive, spec)
            assert in_menu == (reason == ""), f"{path}: {spec.name} menu={in_menu} reason={reason!r}"


def test_the_commands_are_registered_and_run_the_menus_handler(browse, monkeypatch):
    from cdmw.mcp.ui_tree import act
    from cdmw.ui.commands.registry import CommandRefused, command_registry

    archive = browse.archive
    registry = command_registry()
    for spec in CONTEXT_COMMANDS:
        assert f"browse.{spec.name}" in registry, spec.name
    opened = []
    monkeypatch.setattr(archive, "_open_current_archive_prefab_inspector", lambda: opened.append("prefab"))
    act(archive.archive_tree, "select", row="readme.txt", window=browse)
    assert registry.reason("browse.prefab_inspector").startswith("Offered for .prefab files")
    with pytest.raises(CommandRefused):
        registry.run("browse.prefab_inspector")
    act(archive.archive_tree, "select", row="castle_gate.prefab", window=browse)
    assert registry.reason("browse.prefab_inspector") == ""
    registry.run("browse.prefab_inspector")
    assert opened == ["prefab"]
    # Without a selection the command says what to do first.
    monkeypatch.setattr(archive, "_current_archive_entry", lambda: None)
    assert registry.reason("browse.add_bones") == "Select an archive file first."


def test_speed_command_opens_the_selected_chart_or_the_general_workspace(browse, monkeypatch):
    from cdmw.mcp.ui_tree import act
    from cdmw.ui.commands.registry import command_registry

    archive = browse.archive
    opened = []
    monkeypatch.setattr(archive, "_action_chart_root", lambda: "game")
    monkeypatch.setattr(archive, "_open_speed_tuning", opened.append)
    for row in ("player.paac", "readme.txt"):
        act(archive.archive_tree, "select", row=row, window=browse)
        command_registry().run("browse.speed_tuning")
    assert opened == ["action/player.paac", ""]


def test_add_to_scene_and_remove_from_scene_reach_the_catalogue_bridge(browse, monkeypatch):
    from cdmw.mcp.ui_tree import act

    archive = browse.archive
    calls = []

    class _Bridge:
        displays_v2 = False  # the fixture lists its rows in the legacy tree

        def item_set_contains(self, _entry):
            return False

        def scene_add_reason(self):
            return ""

        def scene_file_count(self):
            return 1

        def add_to_scene(self):
            calls.append(("add", archive._current_archive_entry().path))
            return True

        def remove_from_scene(self, path):
            calls.append(("remove", path))
            return True

    monkeypatch.setattr(archive, "archive_remote_bridge", _Bridge())
    listed = act(archive.archive_tree, "menu", row="ambience.bnk", window=browse)
    assert "Add to scene" not in {row["text"] for row in listed["entries"]}
    act(archive.archive_tree, "menu", row="cd_phm_00_body.pac", menu="Add to scene", window=browse)
    assert calls == [("add", "character/cd_phm_00_body.pac")]
    # The Scene panel's Remove from scene goes to the same bridge.
    archive.archive_item_set_components.removeFileRequested.emit("character/cd_phm_00_body.pac")
    assert calls[-1] == ("remove", "character/cd_phm_00_body.pac")


def test_open_in_audio_studio_is_offered_for_banks_voice_lines_and_pasound(browse, monkeypatch):
    from cdmw.mcp.ui_tree import act
    from cdmw.ui.commands.registry import command_registry

    archive = browse.archive
    registry = command_registry()
    opened = []
    monkeypatch.setattr(archive, "_open_audio_studio", lambda path="": opened.append(path))
    for row in ("ambience.bnk", "voice_01.wem", "soundbanksinfo_english(us).pasound"):
        act(archive.archive_tree, "select", row=row, window=browse)
        assert registry.reason("browse.open_audio_studio") == ""
        registry.run("browse.open_audio_studio")
    assert opened == ["sound/ambience.bnk", "sound/voice_01.wem", "sound/bin__/windows/soundbanksinfo_english(us).pasound"]
    act(archive.archive_tree, "select", row="readme.txt", window=browse)
    assert registry.reason("browse.open_audio_studio").startswith("Offered for")


def test_open_in_audio_studio_creates_the_tool_and_hands_it_the_path(browse, monkeypatch):
    from cdmw.ui.audio_studio.workspace import AudioStudioWorkspace

    routed = []
    monkeypatch.setattr(AudioStudioWorkspace, "open_path", lambda self, path: routed.append(path))
    browse.archive._open_audio_studio("sound/ambience.bnk")
    # The lazy tab may build in later event-loop steps; finishing it runs the queued hand-off.
    workspace = browse.audio_studio_tab.ensure_widget()
    QApplication.instance().processEvents()
    assert routed == ["sound/ambience.bnk"]
    assert isinstance(workspace, AudioStudioWorkspace) and workspace.objectName() == "audio_studio"
    assert workspace.host.write_bank_plan is not None


def test_edit_table_button_and_context_menu_cover_all_decoded_tables(browse, monkeypatch):
    from cdmw.mcp.ui_menus import clean_label
    from cdmw.mcp.ui_tree import act
    from cdmw.models import ArchiveEntry
    from cdmw.ui.commands.registry import command_registry

    archive = browse.archive
    registry = command_registry()
    package = archive.archive_entries[0].pamt_path.parent
    extra_entries = list(archive.archive_entries) + [
        ArchiveEntry("gamedata/binarystaticinfo__/bin/effectinfo.staticinfobody", package / "0.pamt", package / "0.paz", 0, 1, 1, 0, 0),
        ArchiveEntry("gamedata/binarystaticinfo__/bin/stringinfo.staticinfobody", package / "0.pamt", package / "0.paz", 0, 1, 1, 0, 0),
    ]
    archive.archive_entries = archive.archive_filtered_entries = extra_entries
    archive.archive_tree.set_archive_state(extra_entries, mode="flat")
    QApplication.instance().processEvents()

    # Non-curated decoded table (effectinfo): enabled in menu, command, and preview bar button
    listed_ok = act(archive.archive_tree, "menu", row="effectinfo.staticinfobody", window=browse)
    enabled_ok = {clean_label(row["text"]) for row in listed_ok["entries"] if row.get("enabled", True)}
    assert "Edit Game Table Values" in enabled_ok
    assert registry.reason("browse.edit_game_table") == ""
    assert archive.archive_edit_game_table_button.isVisible()
    assert archive.archive_edit_game_table_button.isEnabled()

    # Non-decoded table (stringinfo): shown disabled in menu & preview bar with explanation
    listed_no = act(archive.archive_tree, "menu", row="stringinfo.staticinfobody", window=browse)
    enabled_no = {clean_label(row["text"]) for row in listed_no["entries"] if row.get("enabled", True)}
    all_no = {clean_label(row["text"]) for row in listed_no["entries"]}
    assert "Edit Game Table Values" in all_no and "Edit Game Table Values" not in enabled_no
    assert "no closed record schema" in registry.reason("browse.edit_game_table")
    assert archive.archive_edit_game_table_button.isVisible()
    assert not archive.archive_edit_game_table_button.isEnabled()

    # Non-table file hides the Edit Table button
    act(archive.archive_tree, "select", row="readme.txt", window=browse)
    assert not archive.archive_edit_game_table_button.isVisible()

    # Clicking the Edit Table button delegates to _open_game_table_editor
    opened = []
    monkeypatch.setattr(archive, "_open_game_table_editor", lambda entry: opened.append(entry.path))
    act(archive.archive_tree, "select", row="effectinfo.staticinfobody", window=browse)
    archive.archive_edit_game_table_button.click()
    assert opened == ["gamedata/binarystaticinfo__/bin/effectinfo.staticinfobody"]


def test_edit_material_values_is_offered_for_sidecars_and_runs_editor(browse, monkeypatch):
    from cdmw.mcp.ui_tree import act
    from cdmw.ui.commands.registry import CommandRefused, command_registry

    archive = browse.archive
    registry = command_registry()
    opened = []
    monkeypatch.setattr(archive, "_open_material_sidecar_editor", lambda entry: opened.append(entry.path))

    act(archive.archive_tree, "select", row="readme.txt", window=browse)
    assert "material sidecar" in registry.reason("browse.edit_material_values").lower()
    with pytest.raises(CommandRefused):
        registry.run("browse.edit_material_values")

    act(archive.archive_tree, "select", row="cd_phm_00_body.pac_xml", window=browse)
    assert registry.reason("browse.edit_material_values") == ""
    registry.run("browse.edit_material_values")
    assert opened == ["character/modelproperty/cd_phm_00_body.pac_xml"]
