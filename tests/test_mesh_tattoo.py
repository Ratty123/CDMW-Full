"""The Tattoos tool's CDMW side: the sheet layout, the game's list, the mod, the kept projects."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import struct
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from cdmw.models import ArchiveEntry, ModPackageInfo
from cdmw.services import mesh_tattoo_export as export
from cdmw.services import mesh_tattoo_layout as layout

PALETTE = b"""\xef\xbb\xbf<?xml version="1.0" encoding="utf-8"?>
<TexturePalette Index="54" NormalTexture="false">
\t<Texture IsTiling="false" File="" IconPath="ui/empty.dds"/>
\t<Texture IsTiling="false" File="character/texture/CD_PHM_00_Nude_Tattoo_0049.dds" IconPath="ui/Icon_0049.dds"/>
\t<Texture IsTiling="false" File="character/texture/CD_PHM_00_Nude_Tattoo_0014.dds" IconPath="ui/Icon_0014.dds"/>
\t<Texture IsTiling="false" File="character/texture/cd_phm_00_nude_tattoo_0099.dds" ShowInGame="False"/>
</TexturePalette>
<TexturePalette Index="104" NormalTexture="false">
\t<Texture IsTiling="false" File="character/texture/cd_phm_00_nude_tattoo_0049.dds" IconPath="ui/Icon_0049.dds"/>
</TexturePalette>
<TexturePalette Index="50"><Texture File="character/texture/cd_phm_00_head_tattoo_0001.dds"/></TexturePalette>
"""


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# ----- the layout -----------------------------------------------------------------------------
def _part(name, first, second, stride=40, start=0):
    """A part and its vertex records: the first UV pair at byte 8, the second at 12."""

    records = b"".join(bytes(8) + struct.pack("<4e", *one, *two) + bytes(stride - 16)
                       for one, two in zip(first, second))
    offsets = tuple(range(start, start + len(records), stride))
    return SimpleNamespace(name=name, material=name, vertices=[(0.0, 0.0, 0.0)] * len(first), uvs=list(first),
                           source_vertex_offsets=offsets, source_vertex_stride=stride), records


def _body():
    torso, a = _part("CD_PHM_00_Nude_0001", [(0.1, 0.2), (0.9, 0.8)], [(0.1, 0.2), (0.9, 0.8)])
    hand, b = _part("CD_PHM_00_Nude_0001_Hand", [(0.0, 0.0), (1.0, 1.0)], [(0.75, 0.5), (1.0, 0.75)], start=80)
    neck, c = _part("CD_PHM_00_Head_0001_01", [(0.0, 0.0), (1.0, 1.0)], [(0.0, 0.625), (0.25, 1.0)], start=160)
    cloth, d = _part("CD_PHM_00_Cloak_0001", [(0.0, 0.0), (1.0, 1.0)], [(0.0, 0.0), (1.0, 1.0)], start=240)
    return [cloth, torso, hand, neck], a + b + c + d


def test_a_body_is_read_through_its_second_uv_set_and_other_parts_are_left_out():
    parts, data = _body()
    found = layout.read_tattoo_layout(parts, data)
    assert found.kind == layout.BODY
    assert [part.submesh for part in found.parts] == [1, 2, 3]
    np.testing.assert_allclose(found.parts[1].sheet_uvs, [(0.75, 0.5), (1.0, 0.75)])
    raw = layout.tattoo_layout_bytes(found)
    assert raw[:4] == b"CDTA" and struct.unpack_from("<III", raw, 4) == (1, 0, 3)
    assert struct.unpack_from("<II4f", raw, 16 + 24) == (2, 2, 0.75, 0.5, 1.0, 0.75)


def test_a_face_uses_its_own_uvs_and_a_mesh_without_skin_has_no_layout():
    face, data = _part("cd_phw_00_head_0001_01", [(0.25, 0.5), (0.75, 0.5)], [(0.0, 0.0), (0.0, 0.0)])
    eyes, _ = _part("cd_phw_00_head_0001_eyecover", [(0.0, 0.0), (1.0, 1.0)], [(0.0, 0.0), (0.0, 0.0)])
    found = layout.read_tattoo_layout([eyes, face], data)
    assert found.kind == layout.FACE and [part.submesh for part in found.parts] == [1]
    np.testing.assert_allclose(found.parts[0].sheet_uvs, [(0.25, 0.5), (0.75, 0.5)])
    cloth, data = _part("cd_phm_00_cloak", [(0.0, 0.0), (1.0, 1.0)], [(0.0, 0.0), (1.0, 1.0)])
    assert layout.read_tattoo_layout([cloth], data) is None


def test_a_body_whose_records_cannot_be_read_offers_no_tattoos(tmp_path):
    parts, data = _body()
    assert layout.write_tattoo_layout(tmp_path, parts, data[:60]) is None
    assert not (tmp_path / "tattoo").exists()


def test_the_session_takes_only_the_tools_own_files(tmp_path):
    parts, data = _body()
    layout.write_tattoo_layout(tmp_path, parts, data)
    folder = tmp_path / "tattoo"
    for name in ("project.json", "project.json.tmp", "sheet-3.png", "icon-3.png"):
        (folder / name).write_bytes(b"x")
    assert layout.validate_session_entry(folder) == 5
    assert layout.validate_session_entry(tmp_path) is None
    (folder / "sheet-3.exe").write_bytes(b"x")
    with pytest.raises(layout.TattooLayoutError, match="sheet-3.exe"):
        layout.validate_session_entry(folder)


# ----- the game's tattoos ---------------------------------------------------------------------
def test_the_games_list_is_read_for_the_one_who_wears_it():
    men = export.tattoo_targets(PALETTE, "body", export.MEN)
    assert [(target.label, target.shared) for target in men] == [("Tattoo 0049", True), ("Tattoo 0014", False)]
    assert men[0].path == "character/texture/cd_phm_00_nude_tattoo_0049.dds" and men[0].icon_path == "ui/icon_0049.dds"
    women = export.tattoo_targets(PALETTE, "body", export.WOMEN)
    assert [target.label for target in women] == ["Tattoo 0049"]
    assert [target.label for target in export.tattoo_targets(PALETTE, "face", export.MEN)] == ["Tattoo 0001"]
    with pytest.raises(export.TattooExportError, match="no tattoos"):
        export.tattoo_targets(PALETTE, "face", export.WOMEN)
    for damaged in (b"", b"<TexturePalette", b"<!DOCTYPE a><TexturePalette/>"):
        with pytest.raises(export.TattooExportError):
            export.tattoo_targets(damaged, "body", export.MEN)


@pytest.mark.parametrize(("path", "wearer"), [
    ("character/model/1_pc/1_phm/nude/phm_00_nude_00_0001.pac", export.MEN),
    ("character/model/1_pc/2_phw/nude/phw_00_nude_00_0001_damian.pac", export.WOMEN),
    ("character/model/1_pc/5_pom/head/head/cd_pom_00_head_0001_oongka.pac", export.MEN),
    ("C:/models/phw_00_nude_00_0001.pac", export.WOMEN)])
def test_who_wears_a_body_follows_its_folder(path, wearer):
    assert export.who_wears(path) == wearer


def _entry(folder: Path, name: str, data: bytes) -> ArchiveEntry:
    folder.mkdir(parents=True, exist_ok=True)
    paz = folder / (Path(name).name + ".paz")
    paz.write_bytes(data)
    return ArchiveEntry(path=name, pamt_path=folder / "0.pamt", paz_file=paz, offset=0, comp_size=len(data),
                        orig_size=len(data), flags=0, paz_index=0)


def test_the_mod_replaces_the_tattoo_and_its_picture_in_the_games_own_format(tmp_path):
    target = _entry(tmp_path / "game", "character/texture/cd_phm_00_nude_tattoo_0049.dds", b"DDS tattoo")
    icon = _entry(tmp_path / "game", "ui/texture/icon_0049.dds", b"DDS icon")
    (tmp_path / "sheet.png").write_bytes(b"sheet")
    (tmp_path / "icon.png").write_bytes(b"icon")
    out = tmp_path / "mods"
    out.mkdir()
    result = export.build_tattoo_mod(
        target, tmp_path / "sheet.png", icon=(icon, tmp_path / "icon.png"), parent_root=out,
        package_info=ModPackageInfo(title="My Tattoo"),
        encode=lambda source, donor, stop_event=None: Path(source).read_bytes() + b"|" + donor)
    written = {path.name: path.read_bytes() for path in result.package_root.rglob("*.dds")}
    assert written == {"cd_phm_00_nude_tattoo_0049.dds": b"sheet|DDS tattoo", "icon_0049.dds": b"icon|DDS icon"}
    assert (result.package_root / "character/texture/cd_phm_00_nude_tattoo_0049.dds").is_file()

    def refuse(_source, _donor, stop_event=None):
        raise ValueError("no encoder")

    with pytest.raises(export.TattooExportError, match="no encoder"):
        export.build_tattoo_mod(target, tmp_path / "sheet.png", parent_root=out, package_info=ModPackageInfo(),
                                encode=refuse)


def test_only_a_sheet_the_editor_wrote_is_taken(tmp_path):
    (tmp_path / "tattoo").mkdir()
    (tmp_path / "tattoo" / "sheet-1.png").write_bytes(b"x")
    assert export.sheet_file(tmp_path, "tattoo/sheet-1.png").name == "sheet-1.png"
    for name in ("tattoo/../secret.png", "C:/x/sheet-1.png", "tattoo/sheet-2.png", "", None, "tattoo/layout.bin"):
        with pytest.raises(export.TattooExportError):
            export.sheet_file(tmp_path, name)


# ----- the tattoos kept for a body --------------------------------------------------------------
def test_a_bodys_tattoos_come_back_in_its_next_session(tmp_path):
    kept = export.kept_project_path(tmp_path / "kept", "character/model/1_pc/2_phw/nude/phw_00_nude_00_0001_damian.pac")
    assert kept.name == "phw_00_nude_00_0001_damian.cdmwtattoo"
    assert export.kept_project_path(tmp_path, "") is None
    first, second = tmp_path / "one", tmp_path / "two"
    for root in (first, second):
        (root / "tattoo").mkdir(parents=True)
    assert not export.keep_project(first, kept) and not export.restore_kept_project(first, kept)
    (first / "tattoo" / "project.json").write_text("mine")
    assert export.keep_project(first, kept) and export.restore_kept_project(second, kept)
    assert (second / "tattoo" / "project.json").read_text() == "mine"
    # An editor started again on the same session keeps what it has.
    (second / "tattoo" / "project.json").write_text("newer")
    assert not export.restore_kept_project(second, kept)
    assert not export.restore_kept_project(tmp_path / "no-tattoos", kept)


# ----- the chooser and the flow -------------------------------------------------------------------
def test_the_chooser_lists_filters_and_warns_about_shared_tattoos(app):
    from cdmw.ui.mesh_editor.tattoo_target_dialog import TattooTargetDialog

    targets = export.tattoo_targets(PALETTE, "body", export.MEN)
    dialog = TattooTargetDialog(None, targets, preferred=targets[1].path)
    try:
        assert dialog.selected_target() == targets[1] and dialog.shared_note.text() == ""
        dialog.list.setCurrentRow(0)
        assert "both get your design" in dialog.shared_note.text()
        image = QImage(8, 8, QImage.Format.Format_ARGB32)
        image.fill(0xFFFFFFFF)
        dialog.set_icons({targets[0].icon_path: image})
        assert not dialog.list.item(0).icon().isNull() and dialog.list.item(1).icon().isNull()
        dialog.search.setText("0014")
        assert dialog.list.item(0).isHidden() and dialog.selected_target() is None
        dialog._accept_choice()
        assert dialog.result() == 0
        dialog.search.clear()
        dialog._accept_choice()
        assert dialog.result() == 1 and dialog.wants_icon()
        assert not TattooTargetDialog(None, targets, has_icon=False).wants_icon()
    finally:
        dialog.deleteLater()


class _Shell:
    def __init__(self):
        self.opened, self.shown = [], []

    def _run_utility_task_when_idle(self, *, status_message, task, on_complete=None, on_error=None, **_options):
        try:
            result = task(lambda _message: None)
        except Exception as error:  # noqa: BLE001 - as UtilityWorker reports it
            on_error(str(error))
            return
        on_complete(result)

    def _open_archive_mesh_editor_with_dependencies(self, entry, dependencies):
        self.opened.append((entry, dependencies))

    def _activate_tool_widget(self, widget):
        self.shown.append(widget)


class _Owner(QWidget):
    def __init__(self, tmp_path):
        super().__init__()
        self.shell = _Shell()
        game = tmp_path / "game"
        entries = [_entry(game, export.PALETTE_PATH, PALETTE)]
        entries += [_entry(game, f"character/texture/cd_phm_00_nude_tattoo_{number}.dds", b"DDS " + number.encode())
                    for number in ("0049", "0014")]
        self.archive = SimpleNamespace(
            archive_entries_by_normalized_path={entry.path: [entry] for entry in entries},
            _collect_archive_mod_ready_export_target=lambda **options: (
                tmp_path / "mods", ModPackageInfo(title=options["initial_package_title"]), True, False, None),
            archive_catalogue_service=object())


class _Tab(QWidget):
    def __init__(self, owner, tmp_path):
        super().__init__(owner)
        self.messages = []
        self.status_message_requested = SimpleNamespace(emit=lambda text, error: self.messages.append((text, error)))
        self.settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
        body = SimpleNamespace(path="character/model/1_pc/1_phm/nude/phm_00_nude_00_0001.pac")
        service = SimpleNamespace(_session=lambda _id: SimpleNamespace(base_mesh=body))
        self.standalone_rust_authoring_session = SimpleNamespace(
            root=tmp_path / "session", authoritative_service=service, authoritative_session_id="a")
        self.standalone_rust_ready = True
        self.standalone_rust_editor_controls = frozenset({"tattoo"})
        self.sent = []

    def _rust_host_message(self, event, *, request_id, extra):
        return {"event": event, **extra}

    def _send_rust_message(self, message):
        self.sent.append(message)
        return True


@pytest.fixture
def tab(app, tmp_path):
    owner = _Owner(tmp_path)
    (tmp_path / "mods").mkdir()
    folder = tmp_path / "session" / "tattoo"
    folder.mkdir(parents=True)
    (folder / "sheet-1.png").write_bytes(b"sheet")
    yield _Tab(owner, tmp_path)
    owner.deleteLater()


def test_build_tattoo_mod_asks_what_to_replace_and_writes_it(tab, tmp_path, monkeypatch):
    from cdmw.services import mesh_hair_output
    from cdmw.ui.mesh_editor.tattoo_flow import LAST_TARGET_SETTING, handle_tattoo_export

    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, _title, text: told.append(text))
    monkeypatch.setattr(mesh_hair_output, "encode_dds_like",
                        lambda source, donor, stop_event=None: Path(source).read_bytes() + b"|" + donor)
    handle_tattoo_export(tab, {"file": "tattoo/sheet-1.png", "icon": None, "kind": "body"})
    dialog = tab._tattoo_export.dialog
    assert [dialog.list.item(row).text() for row in range(dialog.list.count())] == ["Tattoo 0049", "Tattoo 0014"]
    # A second press while the chooser is open starts nothing.
    handle_tattoo_export(tab, {"file": "tattoo/sheet-1.png", "kind": "body"})
    assert "already being built" in tab.messages[-1][0]
    # The editor may have written its next sheet, or closed, before the choice is made.
    (tmp_path / "session" / "tattoo" / "sheet-1.png").unlink()
    dialog.list.setCurrentRow(1)
    dialog.accept()
    written = list((tmp_path / "mods").rglob("*.dds"))
    assert [path.name for path in written] == ["cd_phm_00_nude_tattoo_0014.dds"]
    assert written[0].read_bytes() == b"sheet|DDS 0014"
    assert "not tested in game" in told[0] and tab._tattoo_export is None
    assert tab.settings.value(LAST_TARGET_SETTING).endswith("0014.dds")


def test_a_cancelled_or_impossible_build_writes_nothing_and_says_why(tab, tmp_path, monkeypatch):
    from cdmw.ui.mesh_editor.tattoo_flow import handle_tattoo_export

    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warned.append(text))
    handle_tattoo_export(tab, {"file": "tattoo/sheet-1.png", "kind": "body"})
    tab._tattoo_export.dialog.reject()
    assert tab._tattoo_export is None and tab.messages[-1][0] == "No tattoo mod was built."
    handle_tattoo_export(tab, {"file": "tattoo/sheet-9.png", "kind": "body"})
    assert tab.messages[-1][1] is True and getattr(tab, "_tattoo_export", None) is None
    tab.window().archive.archive_entries_by_normalized_path = {}
    handle_tattoo_export(tab, {"file": "tattoo/sheet-1.png", "kind": "body"})
    assert "Load the game archives" in warned[-1] and tab._tattoo_export is None
    assert not list((tmp_path / "mods").iterdir())


def test_a_body_opens_with_the_tool_on(tab, monkeypatch):
    from cdmw.ui.mesh_editor import hair_reference_resolution, tattoo_flow

    asked = []

    class _Lookup:
        def __init__(self, _owner, _parent):
            self.done = SimpleNamespace(connect=lambda slot: setattr(self, "found", slot))

        def start(self, role, path, character):
            asked.append((role, path, character))
            self.found(SimpleNamespace(path=path), "files", "" if character == "Damiane" else "It is not there.")

        def cancel(self):
            pass

        deleteLater = cancel

    monkeypatch.setattr(hair_reference_resolution, "HairReferenceResolution", _Lookup)
    results = []
    model = tattoo_flow.tattoo_model("damiane", "body")
    tab._current_target_entry = lambda: None
    tattoo_flow.open_tattoo_model(tab, model, results.append)
    shell = tab.window().shell
    assert asked == [("body", model.path, "Damiane")] and results == [""]
    assert shell.opened[0][0].path == model.path and shell.shown == [tab]
    # The start waits until the opened document shows that body.
    assert not tab.sent and tab._pending_tattoo_start == model.path
    tab._current_target_entry = lambda: SimpleNamespace(path=model.path)
    tattoo_flow.start_pending_tattoos(tab)
    assert tab.sent[-1]["control"] == "tattoo" and tab.sent[-1]["arguments"] == {"action": "start"}
    # Chosen again, it is already open: only the tool starts.
    tattoo_flow.open_tattoo_model(tab, model, results.append)
    assert len(shell.opened) == 1 and len(tab.sent) == 2 and results == ["", ""]
    # The face waits in the same document while the body closes; the tool starts once it is there.
    face = tattoo_flow.tattoo_model("Damiane", "face")
    tab.archive_session_open_pending = {"entry": SimpleNamespace(path=face.path)}
    tattoo_flow.open_tattoo_model(tab, face, results.append)
    assert results[-1] == "" and tab._pending_tattoo_start == face.path
    tattoo_flow.start_pending_tattoos(tab)
    assert len(tab.sent) == 2
    tab.archive_session_open_pending, tab._current_target_entry = None, lambda: SimpleNamespace(path=face.path)
    tattoo_flow.start_pending_tattoos(tab)
    assert len(tab.sent) == 3 and tab._pending_tattoo_start is None
    # The user keeps the edit that is open instead.
    tattoo_flow.open_tattoo_model(tab, model, results.append)
    assert "was not opened" in results[-1] and tab._pending_tattoo_start is None
    del shell.opened[1:]
    tattoo_flow.open_tattoo_model(tab, tattoo_flow.tattoo_model("Kliff", "face"), results.append)
    assert "It is not there." in results[-1] and "Browse Archives" in results[-1] and len(shell.opened) == 1
    with pytest.raises(ValueError, match="Kliff, Damiane or Oongka"):
        tattoo_flow.tattoo_model("Yann", "body")


def test_a_body_is_asked_for_in_a_program_that_knows_its_game_folder(app, tmp_path, monkeypatch):
    """Reading the saved game folder at start-up already raises the oldest request the catalogue serves."""

    from cdmw.app.events import AppEventBus
    from cdmw.domain.archives.catalogue import ArchiveSessionHandle
    from cdmw.services.service_container import ServiceContainer
    from cdmw.services.settings_service import create_settings
    from cdmw.ui.main_window import MainWindow
    from cdmw.ui.mesh_editor import tattoo_flow
    from cdmw.ui.shell.app_context import AppContext

    monkeypatch.setenv("CDMW_GUI_STARTUP_SMOKE", "1")
    settings = create_settings(settings_file_path=tmp_path / "cdmw-test.cfg")
    settings.setValue("archive/package_root", str(tmp_path / "game"))
    window = MainWindow(app_context=AppContext(
        settings=settings, services=ServiceContainer.create_default(settings=settings), event_bus=AppEventBus()))
    try:
        service = window.archive.archive_catalogue_service
        asked, answers = [], []
        client = window.archive.archive_backend_client
        monkeypatch.setattr(type(client), "capabilities", ("character_catalog_v1",))
        monkeypatch.setattr(client, "submit",
                            lambda _operation, payload, **sent: asked.append((payload.key, sent["ui_generation"])))
        service._sessions["s"] = ArchiveSessionHandle("s", str(tmp_path / "game"), "f", 1, 3, False)
        service._current_session_id = "s"
        tab, model = QWidget(window), tattoo_flow.tattoo_model("Kliff", "body")
        tattoo_flow.open_tattoo_model(tab, model, answers.append)
        assert service.minimum_ui_generation > 0
        assert asked == [(f"asset:{model.path}", service.minimum_ui_generation)] and not answers
        # Another game folder drops the lookup: the user is told, and can choose the body again.
        window.archive.archive_package_root_edit.setText(str(tmp_path / "other"))
        assert len(answers) == 1 and "could not open Kliff's body" in answers[0]
        assert "Try again." in answers[0]
    finally:
        window._finalize_close()
        window.deleteLater()
        app.processEvents()


def test_the_entry_bar_offers_every_body_and_face(app, tmp_path):
    from cdmw.ui.mesh_editor.tab import MeshEditorTab

    editor = MeshEditorTab(settings=QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat))
    try:
        labels = [action.text() for action in editor.tattoo_entry_button.menu().actions()]
        assert labels == ["Kliff's body", "Kliff's face", "Damiane's body", "Damiane's face", "Oongka's body",
                          "Oongka's face"]
    finally:
        editor.deleteLater()
        app.processEvents()
