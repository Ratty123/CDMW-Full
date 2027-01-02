"""AI connections: the Mesh Editor, Browse view, Texture Editor and Create New Item tools,
each through the real server and bridge, driving the handlers the interface's controls drive."""
from __future__ import annotations

import base64
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, QSettings, QTimer, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSlider,
    QWidget,
)

from cdmw.app import app_folder
from cdmw.mcp import approvals
from cdmw.services.settings_service import create_settings
from cdmw.ui.commands.registry import command_registry
from tests.mcp_full_helpers import McpApp

# The automation tests' stand-ins: a real host session behind the Mesh Editor's protocol
# code, and Create New Item's Template page with the real New painting dialog.
from tests.test_automation_authoring_commands import editor, studio

pytestmark = pytest.mark.skipif(os.name != "nt", reason="AI connections are Windows-only")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def profile(monkeypatch, tmp_path) -> Path:
    folder = tmp_path / "profile"
    folder.mkdir()
    monkeypatch.setenv(app_folder.PROFILE_DIR_ENV, str(folder))
    app_folder._reset_for_tests()
    yield folder
    app_folder._reset_for_tests()


@pytest.fixture
def settings(tmp_path):
    return create_settings(settings_file_path=tmp_path / "ai.cfg")


@pytest.fixture
def connect(app, profile, settings):
    """``connect(window)``: the AI connection around ``window``, closed afterwards."""

    sessions: list[McpApp] = []

    def make(window) -> McpApp:
        sessions.append(McpApp(app, profile, settings, window))
        return sessions[-1]

    yield make
    for session in sessions:
        session.close()


def _game(tmp_path, settings) -> Path:
    game = tmp_path / "Crimson Desert"
    (game / "meta").mkdir(parents=True)
    (game / "meta" / "0.papgt").write_bytes(b"\0")
    settings.setValue(approvals.GAME_FOLDER_KEY, str(game))
    return game


# ===== the Mesh Editor ==================================================================
@pytest.fixture
def mesh(editor, connect):
    """The stand-in editor with a recording helper, and the connection around its window."""

    ui = editor.ui
    # Record what would go to the helper; nothing answers, so no worker starts.
    ui._send_rust_message = lambda message: (editor.sent.append(dict(message)), True)[1]
    highlights: list[object] = []
    ui.live_edit = SimpleNamespace(viewport_binding=None, highlight_part_in_view=highlights.append)
    editor.highlights = highlights
    editor.mcp = connect(editor.window)
    yield editor
    from cdmw.ui.mesh_editor.editor_commands import clear_helper_commands

    clear_helper_commands(command_registry())


def test_mesh_state_is_empty_until_a_mesh_is_open(connect) -> None:
    mcp = connect(SimpleNamespace(shell=SimpleNamespace(mesh_editor_tab=None)))
    assert mcp.ok("mesh_state") == {"documents": [], "open": False}
    for tool, arguments in (("mesh_geometry", {"part": 0}), ("mesh_lods", {}), ("mesh_select_parts", {"parts": [0]}),
                            ("mesh_undo", {}), ("mesh_export", {"path": str(Path.home() / "nowhere-x.obj")}),
                            ("mesh_discard", {}), ("textures_stroke", {"points": [[0, 0]]})):
        error = mcp.error(tool, arguments)
        assert error["code"] == "unavailable" and "Mesh Editor" in error["message"], tool


def test_mesh_state_says_why_the_editor_cannot_start(connect, app) -> None:
    """A page whose helper failed its checks says so, as its status line does."""

    holder = QWidget()
    holder.active = SimpleNamespace(standalone_rust_incompatible_reason="provenance manifest is missing",
                                    standalone_rust_authoring_session=None)
    holder.documents = [holder.active]
    try:
        mcp = connect(SimpleNamespace(shell=SimpleNamespace(mesh_editor_tab=holder)))
        state = mcp.ok("mesh_state")
        assert state["open"] is False
        assert state["unavailable"] == "Mesh Editor unavailable: provenance manifest is missing"
        assert "asks" not in state
        # Build Mod runs after Finish, when no edit is open: its answer points here for it.
        holder.active._mesh_direct_output_busy = lambda: True
        assert mcp.ok("mesh_state")["building"] is True
        holder.active._mesh_direct_output_busy = lambda: False
        assert mcp.ok("mesh_state")["building"] is False
        assert mcp.error("mesh_draft_choice", {"answer": "fresh"})["code"] == "unavailable"
        # "Continue where you left off?": shown as 'asks', answered by its own buttons.
        pressed = []
        page = SimpleNamespace(**{name: SimpleNamespace(click=lambda n=name: pressed.append(n)) for name in (
            "draft_resume_button", "draft_start_fresh_button", "draft_choose_button", "draft_choice_cancel_button")})
        holder.active.__dict__.update(page.__dict__, _draft_choice_showing=lambda: not pressed,
                                      draft_choice_label=SimpleNamespace(text=lambda: "1 saved draft"))
        asks = mcp.ok("mesh_state")["asks"]
        assert asks["text"] == "1 saved draft" and asks["answers"] == ["cancel", "choose", "fresh", "resume"]
        assert mcp.ok("mesh_draft_choice", {"answer": "fresh"})["answered"] == "fresh"
        assert pressed == ["draft_start_fresh_button"] and "asks" not in mcp.ok("mesh_state")
        # Choose a Draft... hands over to Drafts & Mods, which the saved tools work.
        pressed.clear()
        chosen = mcp.ok("mesh_draft_choice", {"answer": "choose"})
        assert pressed == ["draft_choose_button"] and "saved_change" in chosen["message"]
    finally:
        holder.deleteLater()


def test_mesh_state_and_geometry_are_the_sessions_parts_counts_and_selection(mesh) -> None:
    mcp = mesh.mcp
    service, session_id = mesh.host.shadow_service, mesh.host.shadow_session_id
    model = service.working_mesh(session_id)
    state = mcp.ok("mesh_state")
    assert state["open"] and state["ready"] and not state["busy"]
    assert [(part["index"], part["name"], part["vertices"], part["triangles"]) for part in state["parts"]] == [
        (index, part.name, len(part.vertices), len(part.faces)) for index, part in enumerate(model.submeshes)]
    assert state["vertices"] == sum(len(part.vertices) for part in model.submeshes) > 0
    assert state["selection"] == {"parts": [], "vertices": 0, "edges": 0, "faces": 0, "by_part": []}
    assert state["history"]["undo"] == 0 and not state["history"]["can_undo"]
    assert state["revision"] == service.session_view(session_id).revision

    part = model.submeshes[0]
    summary = mcp.ok("mesh_geometry", {"part": 0})
    assert summary["vertices"] == len(part.vertices) and summary["triangles"] == len(part.faces)
    xs = [vertex[0] for vertex in part.vertices]
    assert summary["bounds"]["min"][0] == pytest.approx(min(xs)) and summary["bounds"]["max"][0] == pytest.approx(
        max(xs))
    page = mcp.ok("mesh_geometry", {"part": 0, "what": "vertices", "limit": 2})
    assert page["total"] == len(part.vertices) and len(page["rows"]) == 2
    assert page["rows"][0] == pytest.approx(list(part.vertices[0]))
    triangles = mcp.ok("mesh_geometry", {"part": 0, "what": "triangles", "limit": 500})
    assert triangles["rows"][0] == list(part.faces[0])
    assert mcp.ok("mesh_geometry", {"part": 0, "what": "selection"})["vertices"] == []
    assert mcp.error("mesh_geometry", {"part": 99})["code"] == "not_found"
    # A hairstyle being made (Hair Tools): its style, template and how much is authored.
    assert "hair" not in state
    session = service._session(session_id)
    session.hair_state = SimpleNamespace(revision=4, payload={
        "style_name": "Braids", "revision": 4,
        "template": {"path": "character/model/cd_phw_hair_0003.pac", "character": "phw"},
        "guides": [{}, {}, {}], "groups": [{}], "locks": [{}, {}], "prepared_parts": [0]})
    try:
        assert mcp.ok("mesh_state")["hair"] == {
            "style_name": "Braids", "template": "character/model/cd_phw_hair_0003.pac",
            "character": "phw", "guides": 3, "groups": 1, "locks": 2, "prepared_parts": 1, "revision": 4}
    finally:
        session.hair_state = None


def test_mesh_state_reports_textures_from_the_materials_the_view_draws(mesh) -> None:
    """Preview Core layers texture a part with no DDS payload; mesh_state said
    "unavailable" over a textured view, and named no part (2026-11-17)."""

    host, mcp = mesh.host, mesh.mcp
    model = host.shadow_service.working_mesh(host.shadow_session_id)
    reason = "Resolved Archive Browser material bindings did not contain readable DDS texture payloads."
    saved = (dict(host.archive_refit_material_cache), host.active_material_key, host.texture_unavailable_reason)
    host.archive_refit_material_cache["layers-only"] = {
        "textures": [], "preview_core_material_graph": {"materials": [
            {"lod_index": 0, "material_index": 0, "layers": [{"diffuse": {"file": {"path": "a.dds"}}}]}]}}
    host.active_material_key = "layers-only"
    host.texture_unavailable_reason = reason
    try:
        state = mcp.ok("mesh_state")
        textures = state["textures"]
        assert textures["available"] and textures["textured_parts"] == 1
        assert textures["from_material_layers"] == 1 and textures["from_dds"] == 0
        assert textures["parts"] == len(model.submeshes) == 1 and textures["untextured_parts"] == []
        assert "textures_unavailable" not in state and textures["warning"] == reason
        # Really untextured: said so, with the part named.
        host.archive_refit_material_cache["layers-only"]["preview_core_material_graph"] = None
        state = mcp.ok("mesh_state")
        assert not state["textures"]["available"] and state["textures_unavailable"] == reason
        assert state["textures"]["untextured_parts"] == [{"index": 0, "name": model.submeshes[0].name}]
    finally:
        host.archive_refit_material_cache.clear()
        host.archive_refit_material_cache.update(saved[0])
        host.active_material_key, host.texture_unavailable_reason = saved[1], saved[2]


def test_parts_are_selected_and_highlighted_with_the_parts_lists_own_messages(mesh) -> None:
    mcp = mesh.mcp
    assert mcp.ok("mesh_select_parts", {"parts": [1, 0, 1]})["selected_parts"] == [0, 1]
    sent = mesh.sent[-1]
    assert sent["event"] == "select_parts" and sent["indices"] == [0, 1]
    assert mcp.ok("mesh_highlight_part", {"part": 1}) == {"highlighted": 1}
    mcp.ok("mesh_highlight_part")
    assert mesh.highlights == [1, None]
    # Not ready: nothing is sent, and the reason is the editor's.
    mesh.ui.standalone_rust_ready = False
    count = len(mesh.sent)
    assert "preparing" in mcp.error("mesh_select_parts", {"parts": [0]})["message"] and len(mesh.sent) == count


def test_the_editors_commands_run_by_id_with_their_reason_and_class(mesh, settings) -> None:
    from cdmw.ui.mesh_editor.editor_commands import mirror_helper_commands

    mcp = mesh.mcp
    ran: list[str] = []
    mirror_helper_commands(command_registry(), [
        {"id": "tool.grab", "label": "Grab", "keys": ["G"]},
        {"id": "topology.delete_selection", "label": "Delete Selection", "keys": ["Delete"]},
        {"id": "topology.merge", "label": "Merge", "reason": "Select two or more vertices."},
        {"id": "session.undo", "label": "Undo", "keys": ["Ctrl+Z"]},
    ], lambda helper_id: ran.append(helper_id) or True, lambda: True)
    assert mcp.ok("mesh_state")["commands"] == 4
    assert mcp.ok("mesh_command", {"command": "tool.grab"})["sent"] and ran == ["tool.grab"]
    assert mcp.ok("mesh_command", {"command": "mesh_editor.tool.grab"})["sent"], "the registry's id works too"
    assert mcp.error("mesh_command", {"command": "topology.merge"}) == {
        "code": "unavailable", "message": "Select two or more vertices."}
    assert mcp.error("mesh_command", {"command": "tool.nothing"})["code"] == "not_found"
    # Undo is mirrored: it runs as the palette runs it. Redo and Finish are not in this
    # helper's list: they are sent by id, as the editor's own Finish button's host sends them.
    mcp.ok("mesh_undo")
    assert ran[-1] == "session.undo"
    mcp.ok("mesh_redo")
    mcp.ok("mesh_finish")
    assert [(m["event"], m["command"]) for m in mesh.sent[-2:]] == [("run_command", "session.redo"),
                                                                    ("run_command", "session.finish")]
    # A command that deletes asks as destructive, by its own name.
    settings.setValue(approvals.FULL_ACCESS_KEY, False)
    mcp.send("mesh_command", {"command": "topology.delete_selection"})
    prompt = mcp.wait_for_prompt()
    assert prompt.request.effect == "destructive"
    assert prompt.request.tool == "mesh.command:mesh_editor.topology.delete_selection"
    prompt.deny_button.click()
    assert mcp.read()["isError"] and "topology.delete_selection" not in ran


def test_export_and_import_replacement_send_the_panel_buttons_messages(mesh, tmp_path, settings,
                                                                      monkeypatch) -> None:
    from cdmw.mcp import mesh_edit_tools

    mcp = mesh.mcp
    # Nothing answers here, so each step waits only briefly for the helper's request
    # (tests/test_mcp_mesh_tool_repairs.py drives them with a helper that answers).
    monkeypatch.setattr(mesh_edit_tools, "ARRIVE_S", 0.2)
    mcp.controller.server.quick_result_s = 30.0
    target = tmp_path / "part.obj"
    exported = mcp.ok("mesh_export", {"path": str(target)})
    assert (exported["sent"], exported["path"], exported["format"]) == (True, str(target), "obj")
    assert not exported["done"] and "did not send" in exported["message"]
    sent = mesh.sent[-1]
    assert (sent["event"], sent["command"]) == ("cdmw_command", "export_mesh")
    assert sent["arguments"] == {"path": str(target), "format": "obj"}
    count = len(mesh.sent)
    # FBX is on the editor's Export menu too.
    fbx = tmp_path / "part.fbx"
    assert mcp.ok("mesh_export", {"path": str(fbx)})["format"] == "fbx"
    assert mesh.sent[-1]["arguments"] == {"path": str(fbx), "format": "fbx"}
    count = len(mesh.sent)
    # Never into the game, never over a file, and only the formats the Export menu writes.
    game = _game(tmp_path, settings)
    assert "does not write into" in mcp.error("mesh_export", {"path": str(game / "part.obj")})["message"]
    (tmp_path / "old.obj").write_text("o")
    assert mcp.error("mesh_export", {"path": str(tmp_path / "old.obj")})["code"] == "refused"
    assert mcp.error("mesh_export", {"path": str(tmp_path / "part.dae")})["code"] == "invalid_arguments"
    assert len(mesh.sent) == count

    state = mcp.ok("mesh_replacement_state")
    assert state["ready"] and state["supported"] and state["pending"] is None and state["parts"]
    fbx_model = tmp_path / "model.fbx"
    fbx_model.write_bytes(b"Kaydara FBX Binary")
    monkeypatch.setattr("cdmw.ui.new_item.blender_setting.blender_for_fbx", lambda: "")
    no_blender = mcp.error("mesh_replacement_import", {"path": str(fbx_model)})
    assert no_blender["code"] == "invalid_arguments" and "no Blender is chosen" in no_blender["message"]
    assert mcp.error("mesh_replacement_import", {"path": str(tmp_path / "missing.obj")})["code"] == (
        "invalid_arguments")
    assert "import one first" in mcp.error("mesh_replacement_apply")["message"]
    model = tmp_path / "model.obj"
    model.write_text("o a\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")
    assert mcp.ok("mesh_replacement_import", {"path": str(model)})["sent"]
    sent = mesh.sent[-1]
    assert sent["command"] == "replacement_choose" and sent["arguments"] == {"scope": "entire", "part_ids": []}
    # Nothing came back to use it: the path does not wait to answer the user's next Import click.
    from cdmw.ui.mesh_editor import replacement_flow

    assert replacement_flow.source_path_override is None
    # With a Blender chosen, an FBX goes the same way; the button's own Blender chooser is not asked.
    monkeypatch.setattr("cdmw.ui.new_item.blender_setting.blender_for_fbx", lambda: "C:/Blender/blender.exe")
    assert mcp.ok("mesh_replacement_import", {"path": str(fbx_model)})["sent"]
    assert mesh.sent[-1]["command"] == "replacement_choose"
    assert mcp.ok("mesh_replacement_cancel")["sent"] and mesh.sent[-1]["command"] == "replacement_cancel"


def test_build_mod_presses_the_button_with_its_dialog_filled_and_reports_a_refusal(mesh, tmp_path, settings) -> None:
    from cdmw.ui.mesh_editor import tab_direct_output

    mcp = mesh.mcp
    ui = mesh.ui
    holder = QWidget()
    validated, building, built = [False], [False], []

    hair = [False, None]
    bodies, included = [()], []
    broken, repairs = [()], []

    def press() -> None:  # the button's handler, cut down to its question and its dialog
        if hair[0]:  # a hairstyle gets the dialog in its hairstyle form
            dialog = tab_direct_output.MeshModExportDialog(
                holder, title="Damiane - Braids", description="", output_parent="", output_choice="hair_add",
                manager_profile="dmm", hair_mode=True, hair_stem="cd_phw_00_hair_00_braids_player",
                hair_character="Damiane", dmm_install=hair[1])
            if dialog.exec() == dialog.DialogCode.Accepted:
                built.append(("hair", dialog.hair_export_choice(), dialog.target_stem(), dialog.custom_icon(),
                              dialog.send_to_dmm_enabled(), str(dialog.output_path())))
                building[0] = True
            return
        if not validated[0]:
            QMessageBox.warning(None, "Build Mod", "Run validation successfully before building a mesh mod.")
            return
        dialog = tab_direct_output.MeshModExportDialog(holder, title="Probe Mesh Mod", description="",
                                                       output_parent="", output_choice="", manager_profile="dmm",
                                                       body_files=bodies[0], broken_lod_parts=broken[0])
        if dialog.exec() == dialog.DialogCode.Accepted:
            built.append((dialog.mod_name.text(), dialog.output_parent.text(), dialog.create_zip.isChecked(),
                          dialog.open_folder.isChecked()))
            included.append(dialog.include_body.isChecked())
            repairs.append(dialog.repair_lods.isChecked())
            building[0] = True

    ui._start_mesh_mod_build_requested = press
    ui._mesh_direct_output_busy = lambda: building[0]
    out = tmp_path / "mods"
    out.mkdir()
    refused = mcp.ok("mesh_build_mod", {"output_folder": str(out)})
    assert not refused["started"] and built == []
    assert refused["asked"][0]["text"] == "Run validation successfully before building a mesh mod."
    validated[0] = True
    started = mcp.ok("mesh_build_mod", {"output_folder": str(out), "mod_name": "Red cloak"})
    assert started["started"] and built == [("Red cloak", str(out), False, False)]
    assert mcp.ok("mesh_state")["building"]
    # The dialog's other options: the mod manager and the layers kept underneath.
    from cdmw.ui.mesh_editor.mod_export_dialog import CLOTHING_LAYERS

    building[0] = False
    options = mcp.ok("mesh_build_mod", {"output_folder": str(out), "mod_name": "Archive cloak",
                                        "manager": "dmm_archive", "keep_layers": [CLOTHING_LAYERS[0]]})
    assert options["started"] and options["manager"] == "dmm_archive"
    assert options["kept_layers"] == [CLOTHING_LAYERS[0]] and built[-1][0] == "Archive cloak"
    building[0] = False
    for wrong in ({"manager": "vortex"}, {"keep_layers": ["Wings"]}):
        error = mcp.error("mesh_build_mod", {"output_folder": str(out), **wrong})
        assert error["code"] == "invalid_arguments", wrong
    assert built[-1][0] == "Archive cloak"  # nothing more was built
    building[0] = True
    # The output folder must exist and never be in the game.
    game = _game(tmp_path, settings)
    assert "does not write into" in mcp.error("mesh_build_mod", {"output_folder": str(game)})["message"]
    assert mcp.error("mesh_build_mod", {"output_folder": str(tmp_path / "missing" / "x")})["code"] == "refused"
    assert len(built) == 2 and tab_direct_output.MeshModExportDialog.__name__ == "MeshModExportDialog"
    # Include the body is offered for a worn garment, and the call's answer is taken (the dialog is
    # never shown, so none of its controls is ever "visible").
    bodies[0], building[0] = ("cd_phm_00_body.pac",), False
    body = mcp.ok("mesh_build_mod", {"output_folder": str(out), "mod_name": "With body", "include_body": True})
    assert body["started"] and body["include_body"] and included[-1] is True
    bodies[0], building[0] = (), False
    del built[-1]
    assert not body["rebuilds_broken_lods"]  # Nothing is broken, so nothing is offered.
    # Broken LODs are rebuilt unless the call says no.
    broken[0] = ("cloak",)
    for more, rebuilds in (({}, True), ({"repair_lods": False}, False)):
        answer = mcp.ok("mesh_build_mod", {"output_folder": str(out), "mod_name": "Old cloak", **more})
        assert answer["rebuilds_broken_lods"] is rebuilds is repairs[-1]
        building[0] = False
        del built[-1]
    broken[0] = ()
    # A hairstyle: its package mode, Hairstyle ID, barber icon and Send to DMM.
    hair[0], building[0] = True, False
    hairstyle = mcp.ok("mesh_build_mod", {"output_folder": str(out), "mod_name": "Braids"})
    assert hairstyle["started"] and hairstyle["manager"] == "hair_add" and not hairstyle["send_to_dmm"]
    assert built[-1][:5] == ("hair", "hair_add", "cd_phw_00_hair_00_braids_player", None, False)
    assert hairstyle["destination"] == built[-1][5] and Path(built[-1][5]).parent == out
    icon = tmp_path / "icon.png"
    icon.write_bytes(b"png")
    building[0] = False
    full = mcp.ok("mesh_build_mod", {"output_folder": str(out), "mod_name": "Braids", "manager": "hair_add_full",
                                     "hair_stem": "cd_phw_00_hair_00_mine_player", "custom_icon_path": str(icon)})
    assert full["started"] and built[-1][:4] == ("hair", "hair_add_full", "cd_phw_00_hair_00_mine_player", icon)
    building[0] = False
    count = len(built)
    for wrong, text in (({"hair_stem": "Not A Stem"}, "lowercase"),
                        ({"custom_icon_path": str(tmp_path / "none.png")}, "existing image"),
                        ({"send_to_dmm": True}, "DMM"),
                        ({"manager": "hair_replace_loose", "hair_stem": "cd_phw_00_hair_00_x_player"}, "keeps"),
                        ({"keep_layers": [CLOTHING_LAYERS[0]]}, "no layers")):
        error = mcp.error("mesh_build_mod", {"output_folder": str(out), **wrong})
        assert error["code"] == "invalid_arguments" and text in error["message"], (wrong, error)
    assert len(built) == count
    # With DMM's mods folder found, Send to DMM writes there instead of the output folder.
    dmm = tmp_path / "DMM"
    (dmm / "mods").mkdir(parents=True)
    (dmm / "DMM.exe").write_bytes(b"")
    hair[1] = dmm
    sent = mcp.ok("mesh_build_mod", {"output_folder": str(out), "mod_name": "Braids", "send_to_dmm": True})
    assert sent["started"] and sent["send_to_dmm"] and built[-1][4]
    assert Path(sent["destination"]).parent == dmm / "mods"
    # CDMW's earlier copy there is replaced only when the call says so, as New Item's Send to DMM does.
    Path(sent["destination"]).mkdir()
    building[0], count = False, len(built)
    again = mcp.error("mesh_build_mod", {"output_folder": str(out), "mod_name": "Braids", "send_to_dmm": True})
    assert again["code"] == "invalid_arguments" and "replace" in again["message"] and len(built) == count
    replaced = mcp.ok("mesh_build_mod", {"output_folder": str(out), "mod_name": "Braids", "send_to_dmm": True,
                                         "replace": True})
    assert replaced["started"] and replaced["destination"] == sent["destination"]
    # Never into the game (set as the game folder above): a DMM kept inside it is refused.
    inside = game / "DMM"
    (inside / "mods").mkdir(parents=True)
    (inside / "DMM.exe").write_bytes(b"")
    hair[1], building[0], count = inside, False, len(built)
    refused_game = mcp.error("mesh_build_mod", {"output_folder": str(out), "mod_name": "Braids", "send_to_dmm": True})
    assert "game" in refused_game["message"] and len(built) == count
    hair[1] = None
    # A mesh mod takes none of the hairstyle's options.
    hair[0], building[0] = False, False
    assert "Hair Tools" in mcp.error("mesh_build_mod", {"output_folder": str(out), "hair_stem": "x"})["message"]
    # After Finish the helper and its session are gone; the finished document still builds.
    hair[0], building[0] = False, False
    session, ui.standalone_rust_authoring_session = ui.standalone_rust_authoring_session, None
    ui.standalone_controller = SimpleNamespace(active_session_id="finished")
    try:
        assert mcp.ok("mesh_build_mod", {"output_folder": str(out), "mod_name": "After finish"})["started"]
        assert built[-1][0] == "After finish"
        # A file opened from disk has no target: the answer says so, not only that nothing started.
        ui._mesh_output_target, building[0] = (lambda: None), False
        error = mcp.error("mesh_build_mod", {"output_folder": str(out)})
        assert error["code"] == "unavailable" and "no archive target" in error["message"]
        del ui._mesh_output_target
        ui.standalone_controller = None  # nothing open at all
        assert mcp.error("mesh_build_mod", {"output_folder": str(out)})["code"] == "unavailable"
    finally:
        ui.standalone_rust_authoring_session = session
    holder.deleteLater()


def test_open_a_worn_set_or_the_ticked_parts_as_browse_does(mesh, monkeypatch) -> None:
    from cdmw.ui.archive_browser import remote_entry_lookup
    from cdmw.ui.mesh_editor import item_set_preparation

    mcp = mesh.mcp
    paths = ["character/model/cd_probe_0001.pac", "character/model/cd_probe_0002.pac"]
    current, scoped, prepared, pressed = [None], [], [], []
    members = set()

    def lookup(owner, attribute, requests, *, on_done, on_error):
        entries = [SimpleNamespace(path=path, entry_id=index, is_active_override=False)
                   for index, path in enumerate(paths, 7)]
        QTimer.singleShot(20, lambda: on_done(SimpleNamespace(entries=entries)))

    def scope(ids, *, label, worn_set, kept_entry_ids=()):
        # Every file the set names is kept, as Add to scene keeps the files it collects.
        assert list(kept_entry_ids) == list(ids)
        scoped.append((list(ids), label, worn_set))
        members.update(paths)
        # The set scope selects its first file itself once its rows are listed.
        QTimer.singleShot(20, lambda: current.__setitem__(0, SimpleNamespace(path=paths[0])))
        return True

    def reveal(path):
        raise AssertionError("a one-file reveal would replace the set scope")

    monkeypatch.setattr(remote_entry_lookup, "start_live_catalogue_lookup", lookup)
    monkeypatch.setattr(remote_entry_lookup, "lookup_requests", lambda *args: args)
    monkeypatch.setattr(item_set_preparation, "prepare_item_set_for_editor",
                        lambda shell, entry, edit_set: prepared.append((entry.path, edit_set)) or True)
    button = SimpleNamespace(isVisible=lambda: bool(members), isEnabled=lambda: True, toolTip=lambda: "",
                             click=lambda: pressed.append(True))
    mesh.window.archive = SimpleNamespace(
        _note_archive_ui_activity=lambda: None,
        archive_remote_bridge=SimpleNamespace(current_session=SimpleNamespace(session_id="s"),
                                              apply_entry_id_scope=scope,
                                              item_set_contains=lambda entry: entry is not None
                                              and entry.path in members),
        archive_item_set_components=SimpleNamespace(edit_set_button=button),
        _reveal_archive_path_in_live_catalogue=reveal,
        _current_archive_mesh_entry=lambda: current[0], _current_archive_entry=lambda: current[0])
    # Ticked parts need a set in the Scene panel first.
    assert mcp.error("mesh_open", {"ticked_parts": True})["code"] == "unavailable"
    assert mcp.error("mesh_open", {"path": paths[0], "set": paths})["code"] == "invalid_arguments"
    assert mcp.error("mesh_open", {"set": [paths[0], paths[0].upper()]})["code"] == "invalid_arguments"
    result = mcp.ok("mesh_open", {"set": paths, "label": "Probe armour"})
    assert result["opening"] and result["set"] == paths
    assert scoped == [([7, 8], "Probe armour", True)] and prepared == [(paths[0], True)]
    assert mcp.ok("mesh_open", {"ticked_parts": True})["opening"] and pressed == [True]


def test_open_show_document_and_close_go_through_the_shells_own_calls(mesh, settings) -> None:
    mcp = mesh.mcp
    shell = mesh.window.shell
    wanted = "character/model/cd_probe_0001.pac"
    current = [None]
    opened, shown, closed, seen = [], [], [], []
    mesh.window.archive = SimpleNamespace(
        _note_archive_ui_activity=lambda: None,
        _reveal_archive_path_in_live_catalogue=lambda path: (
            QTimer.singleShot(50, lambda: current.__setitem__(0, SimpleNamespace(path=path))), True)[1],
        _current_archive_mesh_entry=lambda: current[0])
    shell._open_current_archive_mesh_editor = lambda: opened.append(current[0].path)
    result = mcp.ok("mesh_open", {"path": wanted})
    assert result["opening"] and result["path"] == wanted and opened == [wanted]
    # The file is the current row now: it opens as it stands. A second reveal would re-list
    # Browse around it and Open would be pressed while its row is gone.
    revealed = []
    mesh.window.archive._reveal_archive_path_in_live_catalogue = lambda path: revealed.append(path) or True
    again = mcp.ok("mesh_open", {"path": wanted.upper()})
    assert again["opening"] and again["path"] == wanted and opened == [wanted, wanted] and revealed == []
    # The row went between the wait and the press: the tool says so and does not claim an open.
    shell._open_current_archive_mesh_editor = lambda: (current.__setitem__(0, None), opened.append("pressed"))
    mesh.window.archive._current_archive_mesh_entry = lambda: current[0] if len(seen.append(1) or seen) < 3 else None
    assert mcp.error("mesh_open", {"path": wanted})["code"] == "unavailable" and "pressed" not in opened
    mesh.window.archive._current_archive_mesh_entry = lambda: current[0]
    shell._open_current_archive_mesh_editor = lambda: opened.append(current[0].path)
    # Documents: the tab strip's own set_active.
    holder = shell.mesh_editor_tab
    holder.documents = (mesh.ui,)
    holder.set_active = shown.append
    assert mcp.ok("mesh_state")["documents"][0]["shown"]
    assert mcp.ok("mesh_show_document", {"index": 0})["shown"] == 0 and shown == [0]
    assert mcp.error("mesh_show_document", {"index": 3})["code"] == "not_found"
    # Closing the edit asks as destructive.
    mesh.ui.close_standalone_session = lambda: closed.append(True) or True
    settings.setValue(approvals.FULL_ACCESS_KEY, False)
    mcp.send("mesh_discard")
    prompt = mcp.wait_for_prompt()
    assert prompt.request.effect == "destructive"
    prompt.allow_once_button.click()
    assert mcp.read()["structuredContent"]["discarded"] and closed == [True]


# ===== Browse Archives' view ================================================================
class _PreviewHost:
    def __init__(self) -> None:
        self.state = {"yaw": 30.0, "pitch": 10.0, "roll": 0.0, "zoom_factor": 1.0, "pan": [0.0, 0.0, 0.0]}
        self.captures: list[Path] = []
        self.ready = True

    def view_state_snapshot(self) -> dict:
        return dict(self.state)

    def set_view(self, **values) -> bool:
        self.state.update({key: value for key, value in values.items() if value is not None})
        return True

    def reset_view(self) -> None:
        self.state.update(yaw=0.0, pitch=0.0, zoom_factor=1.0)

    def request_frame_capture(self, target: Path) -> bool:
        if not self.ready:
            return False
        self.captures.append(Path(target))

        def write() -> None:  # the helper delivers the frame a moment later
            image = QImage(400, 200, QImage.Format.Format_RGB32)
            image.fill(QColor("#2060C0"))
            image.save(str(target), "PNG")

        QTimer.singleShot(50, write)
        return True


@pytest.fixture
def browse(app, connect, tmp_path, monkeypatch):
    from cdmw.ui.archive_browser.item_set_components import ScenePanel
    from cdmw.ui.preview import preview_settings_hub as hub_module

    monkeypatch.setattr(hub_module, "_open_settings",
                        lambda: QSettings(str(tmp_path / "preview.ini"), QSettings.Format.IniFormat))
    monkeypatch.setattr(app, "_cdmw_preview_settings_hub", None, raising=False)
    panel = ScenePanel()
    sword = "character/model/cd_phm_02_sword_0015.pac"
    panel.set_parts([{"index": index, "material_name": f"Material {index}", "editor_identity": {
        "source_submesh_index": index, "source_local_submesh_index": index, "source_model_path": sword,
        "part_name": name}} for index, name in enumerate(("Blade_00", "Guard_01"))])
    host = _PreviewHost()
    selected = [None]
    archive = SimpleNamespace(
        archive_item_set_components=panel, archive_d3d11_preview_host=host, archive_preview_request_entry=None,
        _note_archive_ui_activity=lambda: None, _current_archive_entry=lambda: selected[0])

    def reveal(path: str) -> bool:
        def show() -> None:
            selected[0] = SimpleNamespace(path=path, pamt_path="0009/0.pamt")
            archive.archive_preview_request_entry = selected[0]

        QTimer.singleShot(50, show)
        return True

    archive._reveal_archive_path_in_live_catalogue = reveal
    window = SimpleNamespace(archive=archive, shell=SimpleNamespace(
        mesh_editor_tab=None, compact_workspace=SimpleNamespace(_active_tool_key="archive_browser")))
    yield SimpleNamespace(mcp=connect(window), window=window, host=host, panel=panel, sword=sword)
    panel.deleteLater()


def test_browse_selects_previews_and_shows_or_hides_parts(browse) -> None:
    mcp = browse.mcp
    assert mcp.ok("view_selection")["selected"] == ""
    opened = mcp.ok("view_open", {"path": browse.sword})
    assert opened["selected"] == opened["previewed"] == browse.sword and opened["preview"]["has_3d_view"]
    files = mcp.ok("view_parts")["files"]
    assert [(part["part"], part["label"], part["ticked"]) for part in files[0]["parts"]] == [
        (0, "Blade_00", True), (1, "Guard_01", True)]
    hidden = mcp.ok("view_set_parts", {"part": 1, "ticked": False})["files"][0]["parts"]
    assert [part["ticked"] for part in hidden] == [True, False] and tuple(browse.panel.hidden_indices) == (1,)
    assert all(part["ticked"] for part in mcp.ok("view_set_parts", {"action": "show_all"})["files"][0]["parts"])
    assert mcp.error("view_set_parts", {"part": 9})["code"] == "not_found"


def test_the_preview_camera_and_settings_are_read_and_set(browse, settings) -> None:
    mcp = browse.mcp
    assert mcp.ok("view_camera")["camera"]["yaw"] == 30.0
    turned = mcp.ok("view_camera", {"yaw": 90, "zoom": 2})["camera"]
    assert (turned["yaw"], turned["pitch"], turned["zoom_factor"]) == (90.0, 10.0, 2.0), "pitch is kept"
    assert mcp.ok("view_camera", {"reset": True})["camera"]["yaw"] == 0.0
    before = mcp.ok("view_settings")["settings"]
    assert before["shadows"] is True
    # Reading runs; changing a setting is an edit and asks.
    settings.setValue(approvals.FULL_ACCESS_KEY, False)
    assert mcp.ok("view_settings")["settings"] == before and mcp.controller.prompts == []
    mcp.send("view_settings", {"values": {"shadows": False, "no_such_setting": 1}})
    prompt = mcp.wait_for_prompt()
    assert prompt.request.effect == "edit"
    prompt.allow_once_button.click()
    changed = mcp.read()["structuredContent"]
    assert changed["changed"] == ["shadows"] and changed["not_taken"] == ["no_such_setting"]
    assert changed["settings"]["shadows"] is False


def test_a_capture_of_browse_is_the_frame_the_preview_renders(browse) -> None:
    mcp = browse.mcp
    mcp.ok("view_open", {"path": browse.sword})
    result = mcp.call("view_capture", {"view": "browse", "max_side": 200})
    assert not result["isError"], result["structuredContent"]
    picture = QImage.fromData(base64.b64decode(result["content"][0]["data"]), "PNG")
    assert (picture.width(), picture.height()) == (200, 100)
    assert QColor(picture.pixel(10, 10)).name() == "#2060c0"
    facts = result["structuredContent"]
    assert facts["view"] == "browse" and facts["file"] == browse.sword and facts["width"] == 200
    # The capture file was the tool's own and is gone again.
    assert not browse.host.captures[0].exists() and not browse.host.captures[0].parent.exists()
    browse.host.ready = False
    assert mcp.error("view_capture", {"view": "browse"})["code"] == "unavailable"


def test_a_capture_of_the_mesh_editor_is_its_viewports_rectangle(browse, app) -> None:
    mcp = browse.mcp
    assert "Mesh Editor" in mcp.error("view_capture", {"view": "mesh_editor"})["message"]
    frame = QWidget()
    frame.setStyleSheet("background: #C02040;")
    frame.resize(320, 240)
    frame.show()
    app.processEvents()
    holder = QWidget()
    holder.active = SimpleNamespace(standalone_native_host_frame=frame, live_edit=None,
                                    _current_target_entry=lambda: None)
    browse.window.shell.mesh_editor_tab = holder
    browse.window.shell.compact_workspace._active_tool_key = "mesh_editor"
    # No picture from the helper's window (none here): the screen is copied, but only
    # while CDMW is the window in front, so no other program's window can be in it.
    other = QWidget()
    other.show()
    other.activateWindow()
    mcp.wait_until(lambda: not frame.isActiveWindow())
    assert "window in front" in mcp.error("view_capture")["message"]
    other.close()
    other.deleteLater()
    frame.activateWindow()
    mcp.wait_until(frame.isActiveWindow)
    result = mcp.call("view_capture")  # the view that is shown
    assert not result["isError"], result["structuredContent"]
    facts = result["structuredContent"]
    assert facts["view"] == "mesh_editor" and facts["how"] == "copied from the screen"
    assert (facts["width"], facts["height"]) == (320, 240)
    frame.hide()
    assert "not on screen" in mcp.error("view_capture", {"view": "mesh_editor"})["message"]
    frame.deleteLater()
    holder.deleteLater()


def test_the_mesh_editors_picture_is_what_its_own_window_draws(browse, app) -> None:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                       wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    # A native window far off the screen, with no taskbar entry and never activated (Windows
    # gives no picture of a hidden one): a button, which draws a frame and its text.
    hwnd = user32.CreateWindowExW(0x08000000 | 0x80, "BUTTON", "Viewport", 0x80000000 | 0x10000000, -32000, -32000,
                                  200, 120, None, None, None, None)
    assert hwnd
    frame = QWidget()  # hidden: the helper's window gives the picture, the screen is not needed
    holder = QWidget()
    document = SimpleNamespace(standalone_native_host_frame=frame, standalone_rust_child_hwnd=hwnd,
                               standalone_rust_ready=False, live_edit=None, _current_target_entry=lambda: None)
    holder.active = document
    browse.window.shell.mesh_editor_tab = holder
    try:
        from cdmw.mcp.view_tools import _one_colour, window_picture

        # The button paints itself once its thread has handled its first messages.
        picture = browse.mcp.wait_until(lambda: (lambda p: p if p is not None and not _one_colour(p) else None)(
            window_picture(hwnd)))
        assert (picture.width(), picture.height()) == (200, 120)
        # A helper that is not ready is not asked for its picture (the call would wait on it).
        assert "not on screen" in browse.mcp.error("view_capture", {"view": "mesh_editor"})["message"]
        document.standalone_rust_ready = True
        result = browse.mcp.call("view_capture", {"view": "mesh_editor"})
        assert not result["isError"], result["structuredContent"]
        facts = result["structuredContent"]
        assert facts["how"] == "drawn by the editor's window" and (facts["width"], facts["height"]) == (200, 120)
    finally:
        user32.DestroyWindow(hwnd)
        frame.deleteLater()
        holder.deleteLater()
    assert window_picture(hwnd) is None and window_picture(0) is None


# ===== the Texture Editor =====================================================================
class _TextureEditor(QWidget):
    """The editor's controls the tools drive, recording what its handlers were asked."""

    stroke = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple] = []
        self.history_index = 0
        self.document = SimpleNamespace(
            title="belt_d.dds", width=64, height=32, active_layer_id="l1",
            source_binding=SimpleNamespace(source_path="D:/session/belt_d.dds"),
            layers=(SimpleNamespace(layer_id="l1", name="Background", visible=True),), adjustment_layers=())
        self.current_tool_settings = SimpleNamespace(tool="paint", color_hex="#C85A30")
        self.tool_buttons = {"paint": QPushButton(), "erase": QPushButton(), "fill": QPushButton()}
        self.paint_color_edit = QLineEdit("#C85A30")
        self.brush_size_slider, self.hardness_slider, self.opacity_slider, self.flow_slider = (
            QSlider(), QSlider(), QSlider(), QSlider())
        self.brush_size_slider.setRange(1, 500)
        self.adjustment_add_combo = QComboBox()
        for kind in ("levels", "hue_saturation"):
            self.adjustment_add_combo.addItem(kind.title(), kind)
        self.adjustment_param_a_slider, self.adjustment_param_b_slider, self.adjustment_param_c_slider, \
            self.adjustment_opacity_slider = QSlider(), QSlider(), QSlider(), QSlider()
        for slider in (self.adjustment_param_a_slider, self.adjustment_param_b_slider,
                       self.adjustment_param_c_slider):
            slider.setRange(-180, 180)
        self.canvas = SimpleNamespace(stroke_committed=self.stroke)
        self.stroke.connect(self._stroke)

    def _busy(self) -> bool:
        return False

    def _set_active_tool(self, tool: str) -> None:
        self.current_tool_settings.tool = tool
        self.calls.append(("tool", tool))

    def _handle_tool_settings_changed(self) -> None:
        self.current_tool_settings.color_hex = self.paint_color_edit.text()
        self.calls.append(("settings", self.brush_size_slider.value()))

    def _stroke(self, stroke: dict) -> None:
        self.history_index += 1
        self.calls.append(("stroke", stroke["tool"], list(stroke["points"])))

    def add_adjustment_layer(self) -> None:
        kind = self.adjustment_add_combo.currentData()
        self.document.adjustment_layers += (SimpleNamespace(layer_id=f"a{len(self.document.adjustment_layers)}",
                                                            adjustment_type=kind, enabled=True),)

    def preview_selected_adjustment_properties(self) -> None:
        self.calls.append(("preview", self.adjustment_param_a_slider.value()))

    def commit_selected_adjustment_properties(self) -> None:
        self.history_index += 1
        self.calls.append(("commit",))

    def undo(self) -> None:
        self.history_index -= 1

    def redo(self) -> None:
        self.history_index += 1


@pytest.fixture
def textures(app, connect):
    editor_widget = _TextureEditor()
    panel = QWidget()
    panel.editor = editor_widget
    panel.isFloating = lambda: False
    panel.notice_text, panel.sharing_text, panel.kept_text = "", "Only this model uses this texture.", ""
    opened: list[str] = []
    rows = [SimpleNamespace(texture_id="tex-0", game_path="character/texture/belt_d.dds"),
            SimpleNamespace(texture_id="tex-1", game_path="character/texture/belt_n.dds")]
    tab = SimpleNamespace(
        _texture_tools_panel=lambda: panel, open_texture_in_window=opened.append,
        standalone_workspace=SimpleNamespace(textures_dock=SimpleNamespace(groups=[SimpleNamespace(rows=rows)])),
        _live_texture_updates=SimpleNamespace(edited_textures=lambda: {"belt_d.dds"}),
        _live_texture_keeping=SimpleNamespace(unkept_count=lambda: 1))
    holder = QWidget()
    holder.active = tab
    window = SimpleNamespace(shell=SimpleNamespace(mesh_editor_tab=holder))
    yield SimpleNamespace(mcp=connect(window), editor=editor_widget, opened=opened)
    for widget in (editor_widget, panel, holder):
        widget.deleteLater()


def test_the_texture_tools_paint_adjust_and_undo_a_real_texture_editor(connect, tmp_path) -> None:
    """The real Texture Editor, not a stand-in: a stroke and an adjustment are one Undo step
    each, and Undo brings the pixels back."""

    import numpy as np

    from cdmw.models import TextureEditorDocument, TextureEditorLayer
    from cdmw.ui.texture_editor_tab import TextureEditorTab

    editor = TextureEditorTab(settings=create_settings(settings_file_path=tmp_path / "texture.cfg"),
                              base_dir=tmp_path, get_png_root=lambda: str(tmp_path))
    panel, holder = QWidget(), QWidget()
    try:
        editor.document = TextureEditorDocument("Probe", 128, 64, active_layer_id="paint",
                                                layers=(TextureEditorLayer("paint", "Paint", "unused.png"),))
        editor.layer_pixels = {"paint": np.full((64, 128, 4), 90, dtype=np.uint8)}
        editor._push_history("Open Document")
        editor._refresh_ui()
        panel.editor = editor
        panel.isFloating = lambda: False
        panel.notice_text = panel.sharing_text = panel.kept_text = ""
        holder.active = SimpleNamespace(_texture_tools_panel=lambda: panel)
        mcp = connect(SimpleNamespace(shell=SimpleNamespace(mesh_editor_tab=holder)))
        opened = mcp.ok("textures_state")
        assert opened["open"] and (opened["width"], opened["height"]) == (128, 64)
        start, before = opened["history_index"], editor.layer_pixels["paint"].copy()
        chosen = mcp.ok("textures_tool", {"tool": "paint", "colour": "#FF0000", "size": 12, "opacity": 100})
        assert chosen["tool"] == "paint" and chosen["colour"].upper() == "#FF0000"
        stroke = mcp.ok("textures_stroke", {"points": [[10, 32], [100, 32]]})
        assert stroke["changed"] and stroke["history_index"] == start + 1
        painted = editor.layer_pixels["paint"].copy()
        assert not np.array_equal(painted, before) and painted[32, 50, 0] > painted[32, 50, 1]
        kinds = [str(editor.adjustment_add_combo.itemData(row)) for row in range(editor.adjustment_add_combo.count())]
        added = mcp.ok("textures_adjust", {"type": kinds[0]})
        assert added["history_index"] == start + 2  # adding alone is one Undo step
        adjustment = editor.document.adjustment_layers[-1]
        set_too = mcp.ok("textures_adjust", {"type": kinds[0], "opacity": 40})
        assert set_too["history_index"] == start + 4  # adding, then its sliders: two
        assert editor.document.adjustment_layers[-1].opacity == 40 and adjustment.opacity != 40
        for step in (start + 3, start + 2, start + 1):
            assert mcp.ok("textures_undo")["history_index"] == step
        np.testing.assert_array_equal(editor.layer_pixels["paint"], painted)
        assert mcp.ok("textures_undo")["history_index"] == start
        np.testing.assert_array_equal(editor.layer_pixels["paint"], before)
        assert mcp.ok("textures_redo")["history_index"] == start + 1
        np.testing.assert_array_equal(editor.layer_pixels["paint"], painted)
    finally:
        editor.request_shutdown()
        for widget in (editor, panel, holder):
            widget.deleteLater()


def test_the_texture_editor_is_read_and_driven_through_its_own_controls(textures) -> None:
    mcp, editor_widget = textures.mcp, textures.editor
    state = mcp.ok("textures_state")
    assert state["open"] and (state["title"], state["width"], state["height"]) == ("belt_d.dds", 64, 32)
    assert state["tools"] == ["erase", "fill", "paint"] and state["tool"] == "paint"
    assert state["layers"] == [{"id": "l1", "name": "Background", "visible": True, "active": True,
                                "opacity": 100, "blend": "normal", "locked": False, "alpha_locked": False,
                                "mask": None, "mask_enabled": False}]
    assert state["sharing"] == "Only this model uses this texture." and state["not_kept_yet"] == 1
    # Open: by the panel's id or by game path, as a double-click on the row.
    assert mcp.ok("textures_open", {"texture": "character/texture/belt_n.dds"})["texture"] == "tex-1"
    assert mcp.ok("textures_open", {"texture": "tex-0"})["opening"] and textures.opened == ["tex-1", "tex-0"]
    assert mcp.error("textures_open", {"texture": "nothing.dds"})["code"] == "not_found"
    # Tool and settings, then one stroke: one history step.
    chosen = mcp.ok("textures_tool", {"tool": "erase", "colour": "#00FF00", "size": 24})
    assert chosen == {"tool": "erase", "colour": "#00FF00", "size": 24, "editor": "docked",
                      "history_before": 0, "history_after": 0, "history_index": 0}
    assert mcp.error("textures_tool", {"tool": "airbrush"})["code"] == "not_found"
    stroke = mcp.ok("textures_stroke", {"tool": "paint", "points": [[0, 0], [10, 5], [63, 31]]})
    assert stroke["changed"] and stroke["history_index"] == 1
    assert editor_widget.calls[-2:] == [("tool", "paint"), ("stroke", "paint", [(0, 0), (10, 5), (63, 31)])]
    assert mcp.error("textures_stroke", {"points": [[64, 0]]})["code"] == "invalid_arguments"
    # An adjustment: chosen in the Add list, its slider set, previewed and committed.
    added = mcp.ok("textures_adjust", {"type": "hue_saturation", "a": 120})
    assert added["added"] == "hue_saturation" and added["history_index"] == 2
    assert editor_widget.calls[-2:] == [("preview", 120), ("commit",)]
    assert "levels, hue_saturation" in mcp.error("textures_adjust", {"type": "sepia"})["message"]
    assert mcp.ok("textures_undo")["history_index"] == 1 and mcp.ok("textures_redo")["history_index"] == 2
    assert mcp.ok("textures_state")["adjustments"] == [{"id": "a0", "type": "hue_saturation", "enabled": True}]
    # No texture open: it says how to open one.
    editor_widget.document = None
    assert mcp.ok("textures_state")["open"] is False
    assert "textures_open" in mcp.error("textures_undo")["message"]


# ===== Create New Item =========================================================================
def test_new_painting_is_opened_filled_and_built_with_the_dialogs_own_controls(studio, connect, tmp_path,
                                                                              settings) -> None:
    from PIL import Image

    mcp = connect(studio.window)
    assert mcp.ok("new_item_painting_state") == {"open": False}
    assert "painting_open" in mcp.error("new_item_painting_build", {"folder": str(tmp_path)})["message"]
    opened = mcp.ok("new_item_painting_open")
    assert opened["open"] and studio.shown == ["new_item_studio"]
    state = mcp.wait_until(lambda: (lambda s: s["frames"] and not s["building"] and s)(
        mcp.ok("new_item_painting_state")))
    assert [frame["stem"] for frame in state["frames"]] == ["cd_in_dpw_picture_01", "cd_in_dpw_picture_07"]
    picture = tmp_path / "my_landscape.png"
    Image.new("RGB", (300, 200), (30, 90, 160)).save(picture)
    filled = mcp.ok("new_item_painting_set", {
        "frame": "cd_in_dpw_picture_07", "picture": str(picture), "fit": "whole",
        "texts": {"eng": {"name": "Blue Field", "description": "A test picture."}}, "mod_name": "AI paintings"})
    painting = filled["paintings"][0]
    assert painting["frame"].endswith("cd_in_dpw_picture_07.pam") and painting["picture"] == str(picture)
    assert painting["names"] == {"eng": "Blue Field"} and filled["mod_name"] == "AI paintings"
    assert mcp.error("new_item_painting_set", {"frame": "no_such_frame"})["code"] == "invalid_arguments"
    # Build: into a folder outside the game only.
    game = _game(tmp_path, settings)
    assert "does not write into" in mcp.error("new_item_painting_build", {"folder": str(game)})["message"]
    assert studio.controller.builds == []
    out = tmp_path / "mods"
    out.mkdir()
    assert mcp.ok("new_item_painting_build", {"folder": str(out)})["started"]
    done = mcp.wait_until(lambda: (lambda s: not s["building"] and s)(mcp.ok("new_item_painting_state")))
    requests, folder, title = studio.controller.builds[0]
    assert folder == out and title == "AI paintings" and len(requests) == 1
    assert done["status"].startswith("Wrote 1 painting(s) to")
    assert mcp.ok("new_item_painting_close")["closed"] and not mcp.ok("new_item_painting_state")["open"]


class _TemplateSearch(QObject):
    """Create New Item's controller as its search sees it: results arrive later, on a signal."""

    template_search_ready = Signal(object)
    ready = True
    busy = False


@pytest.fixture
def new_item_page(app, connect, tmp_path, monkeypatch, request):
    from PySide6.QtCore import QCoreApplication, QEvent, Qt

    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.ui.new_item.controller import NewItemStudioController
    from cdmw.ui.new_item.item_preview import ItemPreviewFrame
    from cdmw.ui.new_item.tab import NewItemStudioTab
    from tests.test_new_item_service import _read, build_package, synthetic_files

    monkeypatch.setattr("cdmw.constants.MOD_FOLDER_TOOLS_ENABLED", True)
    # The owned archive fixture contains sample models and tables. These Qt
    # workflow tests do not need to start a native rendering process.
    monkeypatch.setattr(ItemPreviewFrame, "_start_package", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("cdmw.ui.new_item.effect_placement_dialog._default_host_factory", lambda *_args: None)
    monkeypatch.setattr("cdmw.ui.new_item.panels_output.QDesktopServices.openUrl", lambda _url: True)
    monkeypatch.setattr("cdmw.ui.new_item.panels_output.resolve_settings_file_path", lambda: tmp_path / "CDMW.cfg")
    if getattr(request, "param", None) == "independent":
        from tests.test_independent_items import setup_game

        _service, _snapshot, entries = setup_game(tmp_path / "snapshot")
    else:
        files = synthetic_files()
        effect = Path(__file__).parent / "fixtures" / "effects" / "fx_hit_common_fire_attach_a_loop.pae"
        files["effect/binary__/releasebin/fx_test_fire.pae"] = effect.read_bytes()
        archive = build_package(tmp_path / "snapshot", files)
        entries = tuple(parse_archive_pamt(archive))

    presenter = QWidget()
    shell = SimpleNamespace(new_item_studio_tab=presenter, settings=create_settings(settings_file_path=tmp_path / "studio.cfg"))
    window = SimpleNamespace(shell=shell)
    controller = NewItemStudioController(read_entry=_read, parent=presenter)
    controller.saved_work_root = tmp_path / "saved-work"
    tab = NewItemStudioTab(presenter, window=window, controller=controller, get_archive_entries=lambda: entries)
    presenter.workflow = tab
    presenter.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    presenter.resize(1200, 720)
    tab.resize(1200, 720)
    presenter.show()
    tab.start_snapshot()
    mcp = connect(window)
    try:
        mcp.wait_until(lambda: controller.ready and tab._panels_built)
        yield mcp, tab
    finally:
        tab.close()
        mcp.wait_until(lambda: not tab.iter_shutdown_workers())
        presenter.close()
        presenter.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def _pick_real_new_item(mcp, tab):
    from tests.test_new_item_service import TEMPLATE

    found = mcp.ok("new_item_search", {"text": str(TEMPLATE)})
    assert found["templates"]
    mcp.ok("new_item_pick", {"row": 0})
    mcp.wait_until(lambda: tab.controller.draft.template_key == TEMPLATE)


def _name_real_new_item(mcp):
    assert mcp.ok("new_item_set", {"fields": {
        "internal_name": "Mcp_Sword", "display_names": {"eng": "MCP Sword"},
    }})["refused"] == {}


def test_stage4_new_item_step_uses_the_header_and_answers_the_staged_effect_prompt(new_item_page):
    mcp, tab = new_item_page
    error = mcp.error("new_item_step", {"step": "template"})
    assert error["message"] == tab.steps.item(0).toolTip()
    _pick_real_new_item(mcp, tab)
    assert mcp.ok("new_item_step", {"step": "effects"})["step"]["id"] == "effects"
    assert tab.steps.currentRow() == tab.pages.currentIndex() == 4
    mcp.ok("new_item_effects", {"action": "search", "text": "fx_test_fire"})
    mcp.ok("new_item_effects", {"action": "pick", "stem": "fx_test_fire"})
    assert tab.perks_panel.has_staged_effect_changes()
    assert mcp.error("new_item_step", {"step": "distribution"})["data"]["asked"][0]["answer"] == "stay"
    assert tab.pages.currentIndex() == 4
    result = mcp.ok("new_item_step", {"step": "distribution", "staged": "discard"})
    assert result["asked"][0]["answer"] == "discard"
    assert tab.steps.currentRow() == tab.pages.currentIndex() == 5
    assert tab.controller.draft.effect_stem == "" and not tab.perks_panel.has_staged_effect_changes()
    assert QApplication.activeModalWidget() is None


def test_stage4_new_item_draft_reads_fields_and_current_step_issues(new_item_page):
    from dataclasses import fields

    mcp, tab = new_item_page
    snapshot = mcp.ok("new_item_draft")
    assert snapshot["step"] == "template"
    assert {name for step in snapshot["steps"] for name in step["fields"]} == {
        field.name for field in fields(tab.controller.draft)
    }
    assert snapshot["steps"][0]["state"] == "blocked"
    _pick_real_new_item(mcp, tab)
    _name_real_new_item(mcp)
    identity = mcp.ok("new_item_draft", {"step": "identity"})["steps"][0]
    assert identity["fields"]["internal_name"]["value"] == tab.identity_panel.internal_name.text() == "Mcp_Sword"
    assert identity["fields"]["display_names"]["value"]["eng"] == tab.identity_panel.display_name.text() == "MCP Sword"
    assert "eng" in {choice["value"] for choice in identity["fields"]["display_names"]["allowed"]["choices"]}


def test_stage4_new_item_set_names_prices_stats_and_shop_fields(new_item_page):
    from tests.test_new_item_service import COPPER, DDD

    mcp, tab = new_item_page
    _pick_real_new_item(mcp, tab)
    result = mcp.ok("new_item_set", {"fields": {
        "internal_name": "Bad name", "display_names": {"eng": "Copper Blade", "ger": "Kupferklinge"},
        "descriptions": {"ger": "Eine Klinge."},
        "grid_values": [{"level": 0, "kind": "stat", "key": DDD, "value": 15800}],
        "price_values": [{"key": COPPER, "value": 27}],
        "placement_kind": "insert", "store_name": "Store_Camp_Equipment",
        "unlimited_stock": False, "stock_count": 4,
    }})
    assert set(result["refused"]) == {"internal_name"}
    draft, identity = tab.controller.draft, tab.identity_panel
    assert draft.display_names["ger"] == identity.display_name.text() == "Kupferklinge"
    assert draft.descriptions["ger"] == identity.description.toPlainText() == "Eine Klinge."
    stats = tab.stats_panel
    assert int(stats.table.item(0, 0).text()) == draft.grid_values[(0, 0)] == 15800
    assert int(stats.price_table.item(0, 1).text()) == draft.price_values[COPPER] == 27
    assert tab.placement_panel.store.currentData() == draft.store_name == "Store_Camp_Equipment"
    assert tab.placement_panel.stock_count.value() == draft.stock_count == 4
    assert tab.placement_panel.insert.isChecked() and draft.placement_kind.value == "insert"


def test_stage4_new_item_pick_keeps_the_template_until_the_choices_may_go(new_item_page):
    from tests.test_new_item_service import DDD, OTHER, TEMPLATE

    mcp, tab = new_item_page
    _pick_real_new_item(mcp, tab)
    controller = tab.controller
    groups = [group.key for group in controller.snapshot.item_groups]
    result = mcp.ok("new_item_set", {"fields": {
        "item_groups": "explicit", "explicit_item_groups": groups[-1:],
        "grid_values": [{"level": 0, "kind": "stat", "key": DDD, "value": 15800}],
    }})
    assert result["refused"] == {} and controller.draft.explicit_item_groups == tuple(groups[-1:])
    assert mcp.ok("new_item_set", {"fields": {"explicit_item_groups": [999999]}})["refused"]
    assert mcp.ok("new_item_search", {"text": str(OTHER)})["templates"]
    kept = mcp.ok("new_item_pick", {"row": 0})
    assert kept["kept_template"] == controller.draft.template_key == TEMPLATE and kept["asked"]
    assert controller.draft.grid_values
    mcp.ok("new_item_pick", {"row": 0, "replace_work": True})
    mcp.wait_until(lambda: controller.draft.template_key == OTHER)
    assert not controller.draft.grid_values and not controller.draft.explicit_item_groups


@pytest.mark.parametrize("new_item_page", ["independent"], indirect=True)
def test_new_item_model_uses_one_finished_replacement(new_item_page, tmp_path):
    from tests.test_new_item_replacement import save_replacement
    from tests.test_new_item_service import PAC

    mcp, tab = new_item_page
    _pick_real_new_item(mcp, tab)
    _name_real_new_item(mcp)
    controller = tab.controller
    controller.saved_work_root = tmp_path / "drafts"
    assert mcp.ok("new_item_model", {"action": "replacement_drafts"})["drafts"] == []
    draft, expected = save_replacement(controller.saved_work_root, controller.snapshot)
    row, = mcp.ok("new_item_model", {"action": "replacement_drafts"})["drafts"]
    assert row["model_path"] == PAC
    args = {"action": "use_replacement", "draft_id": row["draft_id"], "generation": row["generation"]}
    assert "changed" in mcp.error("new_item_model", dict(args, generation="bad"))["message"]
    assert controller.model_result is None
    mcp.ok("new_item_model", args)
    mcp.wait_until(lambda: not controller.busy)
    state = mcp.ok("new_item_model", {"action": "state"})
    assert not state["replacement_error"]
    assert state["applied"] and state["replacement_source"][0] == PAC
    assert state["shape_lods"] is False and controller.model_result.pac_data == expected
    previous = controller.model_result
    mcp.ok("new_item_model", dict(args, shape_lods=True))
    mcp.wait_until(lambda: not controller.busy)
    assert "unchanged topology" in mcp.ok("new_item_model", {"action": "state"})["replacement_error"]
    assert controller.model_result is previous
    tab.recent_items.flush()
    recent, = mcp.ok("new_item_draft_file", {"action": "list"})["recent_items"]
    assert recent["replacement_drafts"] == [{"draft_id": row["draft_id"], "generation": row["generation"],
                                            "shape_lods": False}]
    resume = {"action": "continue", "recent_id": recent["recent_id"], "replace_work": True}
    assert mcp.ok("new_item_draft_file", resume)["loaded"]
    mcp.wait_until(lambda: not controller.busy)
    assert controller.model_result.pac_data == expected and not controller.replacement_error
    models, scenes, owners = controller.variant_plan_inputs()
    assert list(models) == [controller.current_variant_identity()] and not owners
    assert tab.model_panel.replacement_button.isEnabled()
    assert "Saved replacement" in tab.model_panel.import_summary.text()
    assert mcp.ok("new_item_plan", {"action": "refresh", "mode": "independent"})["current"]
    package = tmp_path / "replacement.cdmw"
    assert mcp.ok("new_item_draft_file", {"action": "save_package", "path": str(package)})["started"]
    mcp.wait_until(lambda: not controller.busy)
    assert package.is_file()
    from cdmw.services.independent_item_package import read_package, unpack_recipe
    _, _, variants, _ = unpack_recipe(read_package(package))
    assert variants[controller.current_variant_identity()].pac_data == expected
    # Continuing the package must not open the author's original draft.
    draft.project_path.unlink()
    assert "unavailable" in mcp.error("new_item_draft_file", resume)["message"]
    packages = mcp.ok("new_item_draft_file", {"action": "list"})["packages"]
    row = next(item for item in packages if Path(item["package_path"]) == package)
    assert mcp.ok("new_item_draft_file", {"action": "continue", "row_id": row["id"],
                                          "replace_work": True})["loaded"]
    assert controller.model_result.pac_data == expected
    assert mcp.ok("new_item_plan", {"action": "refresh", "mode": "independent"})["current"]
    mcp.ok("new_item_model", {"action": "discard_import"})
    assert controller.model_result is None
    assert mcp.ok("new_item_model", {"action": "state"})["source"] == "template"


@pytest.mark.parametrize("new_item_page", ["independent"], indirect=True)
def test_mcp_checks_cloth_before_swapping_and_ignores_excluded_models_on_continue(
        new_item_page, tmp_path, monkeypatch):
    from dataclasses import replace
    from cdmw.domain.mesh.replacement import ReplacementFile
    from cdmw.services.new_item_cloth_check import CATALOGUE_PATH
    from cdmw.services.new_item_recent import recent_items, write_recent_item
    from tests.test_new_item_cloth_check import CATALOGUE, PROFILE_DOCUMENT, SIDECAR, painted
    from tests.test_new_item_replacement import SOURCE, game, save_replacement, xml_path

    mcp, tab = new_item_page
    controller = tab.controller
    material = SIDECAR % b' _pbdSimulationMaterialName="Cloth_Skirt"'
    _, controller.snapshot = game(monkeypatch, tmp_path / "cloth", files={
        SOURCE: painted().rebuilt_data, xml_path(SOURCE): material,
        CATALOGUE_PATH: CATALOGUE, PROFILE_DOCUMENT: b"<Profile/>"})
    _pick_real_new_item(mcp, tab)
    _name_real_new_item(mcp)
    root = controller.saved_work_root
    draft, _ = save_replacement(root, controller.snapshot, SOURCE, use_source_material=True)

    def apply_saved(workspace):
        rows = mcp.ok("new_item_model", {"action": "replacement_drafts"})["drafts"]
        row = next(item for item in rows if item["draft_id"] == workspace.workspace_dir.name)
        mcp.ok("new_item_model", {"action": "use_replacement", "draft_id": row["draft_id"],
                                  "generation": row["generation"]})
        mcp.wait_until(lambda: not controller.busy)
        return mcp.ok("new_item_model", {"action": "state"})

    assert not apply_saved(draft)["replacement_error"]
    previous = controller.model_result
    assert previous.cloth_painted
    invalid, _ = save_replacement(root, controller.snapshot, SOURCE, use_source_material=True,
                                  extra=(ReplacementFile(xml_path(SOURCE), material.replace(b"Cloth_Skirt", b"Missing")),))
    assert "profile catalogue" in apply_saved(invalid)["replacement_error"]
    assert controller.model_result is previous
    binding = list(controller.current_variant_identity())
    old_models = tab.recent_items._model_records()
    mcp.ok("new_item_model", {"action": "component", "component": binding, "included": False})
    tab.recent_items.flush()
    recent, = mcp.ok("new_item_draft_file", {"action": "list"})["recent_items"]
    assert recent["replacement_drafts"] == []
    item, = recent_items(root)
    write_recent_item(root, replace(item, models=old_models))
    draft.project_path.unlink()
    assert mcp.ok("new_item_draft_file", {"action": "continue", "recent_id": recent["recent_id"],
                                          "replace_work": True})["loaded"]
    state = mcp.ok("new_item_model", {"action": "state"})
    assert not state["replacement_error"] and not state["applied"]
    assert not next(row["included"] for row in state["components"] if row["id"] == binding)


def test_stage4_new_item_model_uses_the_socket_and_icon_controls(new_item_page, tmp_path):
    from PIL import Image

    mcp, tab = new_item_page
    _pick_real_new_item(mcp, tab)
    mcp.ok("new_item_model", {"action": "sockets", "slots": [{"material_key": 1, "amount": 25}]})
    slot, = tab.controller.draft.socket_slots
    costs = tab.perks_panel.socket_editor.costs
    assert costs.rowCount() == 1 and costs.cellWidget(0, 2).text() == str(slot.amount) == "25"
    picture = tmp_path / "icon.png"
    Image.new("RGBA", (32, 32), (220, 160, 70, 255)).save(picture)
    mcp.ok("new_item_model", {"action": "icon", "path": str(picture)})
    assert tab.model_panel.generate_icon.isChecked() and tab.controller.draft.icon.value == "generated"
    assert tab.model_panel.icon_source.text() == tab.controller.draft.icon_source_path == str(picture)


def test_stage4_new_item_model_paints_the_published_mask_by_points(new_item_page, monkeypatch):
    from cdmw.core.material_shader_controls import equipment_shader_options
    from cdmw.services.new_item_transparency_paint import TransparencyPaintSource
    from tests.test_new_item_transparency_paint import gradient
    from tests.test_shader_controls import material

    mcp, tab = new_item_page
    _pick_real_new_item(mcp, tab)
    controller, panel = tab.controller, tab.model_panel
    monkeypatch.setattr(controller, "material_parts", lambda: (("Blade", "Blade"),))
    monkeypatch.setattr(controller, "material_shader_options", lambda: equipment_shader_options(material()))
    mask = gradient()
    prepared = TransparencyPaintSource(mask, bytes([90, 120, 160, 255]) * (mask.width * mask.height))
    monkeypatch.setattr("cdmw.services.new_item_transparency_paint.prepare_transparency_paint",
                        lambda *_args, **_kwargs: prepared)
    panel.refresh_glow_parts()
    fields = {"part": "Blade", "paint_mode": "blending"}
    mcp.ok("new_item_model", {"action": "transparency", **fields})
    mcp.ok("new_item_model", {"action": "paint", **fields, "points": [[5, 5], [20, 5]],
                              "value": 255, "brush_size": 5, "hardness": 100, "opacity": 100})
    edited = dict(controller.draft.shader_controls)["Blade"].transparency_mask
    assert edited.pixels != mask.pixels
    editor = panel.shader_controls_editor
    assert editor.part.currentData() == "Blade" and editor.restore_mask.isEnabled()
    assert editor._choices["Blade"].transparency_mask == edited
    assert QApplication.activeModalWidget() is None


def test_stage4_new_item_refuses_looks_the_part_cannot_have(new_item_page, monkeypatch):
    mcp, tab = new_item_page
    _pick_real_new_item(mcp, tab)
    controller, panel = tab.controller, tab.model_panel
    monkeypatch.setattr(controller, "material_parts", lambda: (("Blade", "Blade"), ("Ghost", "Ghost")))
    monkeypatch.setattr(controller, "parts_without_glow", lambda: frozenset({"ghost"}))
    monkeypatch.setattr(controller, "parts_without_colour", lambda: frozenset({"ghost"}))
    panel.refresh_glow_parts()
    refused = mcp.error("new_item_effects", {"action": "glow", "enabled": True, "parts": ["Ghost"]})
    assert "cannot glow" in str(refused)
    refused = mcp.error("new_item_model", {"action": "transparency", "part": "Ghost", "paint_mode": "translucency"})
    assert "no colour texture" in str(refused)
    assert not controller.draft.glow_parts and controller.draft.translucency is None


def test_stage4_new_item_effects_stages_layers_and_edits_perk_controls(new_item_page):
    mcp, tab = new_item_page
    _pick_real_new_item(mcp, tab)
    found = mcp.ok("new_item_effects", {"action": "search", "text": "fx_test_fire"})
    assert "fx_test_fire" in {row["stem"] for row in found["choices"]}
    staged = mcp.ok("new_item_effects", {"action": "pick", "stem": "fx_test_fire"})
    assert staged["unapplied"] and tab.controller.draft.effect_stem == ""
    mcp.ok("new_item_effects", {"action": "layer", "operation": "duplicate", "name": "Second flame"})
    workspace = tab.perks_panel.effects_workspace
    assert workspace.recipe_panel.layers.item(1).text() == workspace.staged_state.resolved_layers()[1].name == "Second flame"
    applied = mcp.ok("new_item_effects", {"action": "apply", "answers": {"confirm": "yes"}})
    assert not applied["unapplied"]
    assert tab.controller.draft.effect_stem == workspace.staged_state.stem == "fx_test_fire"
    assert tab.controller.draft.effect_layers[1].name == workspace.recipe_panel.layers.item(1).text() == "Second flame"
    mcp.ok("new_item_effects", {"action": "perks", "customize": True})
    assert tab.perks_panel.own_perks.isChecked() and tab.controller.draft.socket_items is not None


def test_stage4_new_item_plan_waits_for_the_published_output_review(new_item_page):
    mcp, tab = new_item_page
    _pick_real_new_item(mcp, tab)
    _name_real_new_item(mcp)
    result = mcp.ok("new_item_plan", {"action": "refresh"})
    assert result["current"] and not result["review_pending"]
    assert "Mcp_Sword" in result["review"] == tab.output_panel.summary.toPlainText()
    assert result["warnings"] == list(tab.controller.plan.warnings)
    assert result["files"] == [{"path": path, "change": change} for path, change in tab.output_panel._file_model.rows]
    mcp.ok("new_item_set", {"fields": {"internal_name": "Mcp_New_Name"}})
    assert not mcp.ok("new_item_plan")["current"] and not tab.output_panel.export_button.isEnabled()


def test_stage4_new_item_build_writes_a_new_folder_and_reports_worker_result(new_item_page, settings, tmp_path):
    mcp, tab = new_item_page
    _pick_real_new_item(mcp, tab)
    _name_real_new_item(mcp)
    assert mcp.ok("new_item_plan", {"action": "refresh"})["current"]
    game = _game(tmp_path, settings)
    error = mcp.error("new_item_build", {"folder": str(game)})
    assert "does not write into the game folder" in error["message"]
    output = tmp_path / "mods"
    output.mkdir()
    result = mcp.ok("new_item_build", {"folder": str(output), "mod_name": "Copper Sword", "zip": True})
    assert result["started"] and result["status"] in ("running", "written")
    completed = mcp.wait_until(lambda: (lambda build: build["status"] != "running" and build)(
        mcp.ok("new_item_plan")["build"]))
    assert completed["status"] == "written" and completed["asked"][0]["answer"] == "ok"
    assert Path(completed["path"]).is_dir() and Path(completed["zip"]).is_file()
    assert tab.output_panel.export_root.text() == tab.controller.draft.export_root == str(output)
    assert tab.output_panel.mod_name.text() == tab.controller.draft.mod_name == "Copper Sword"
    assert mcp.error("new_item_build", {"folder": str(output)})["code"] == "refused"


def test_new_item_build_adds_to_an_existing_mod_after_the_plan_is_rebuilt_on_it(new_item_page, tmp_path):
    mcp, tab = new_item_page
    _pick_real_new_item(mcp, tab)
    _name_real_new_item(mcp)
    assert mcp.ok("new_item_plan", {"action": "refresh"})["current"]
    output = tmp_path / "mods"
    output.mkdir()
    mcp.ok("new_item_build", {"folder": str(output), "mod_name": "Copper Sword"})
    first = mcp.wait_until(lambda: (lambda build: build["status"] != "running" and build)(
        mcp.ok("new_item_plan")["build"]))
    existing = Path(first["path"])
    # Ticking Add to existing mod builds the plan on that mod, so the first call asks for a refresh.
    stale = mcp.error("new_item_build", {"folder": str(existing), "add_to_existing": True})
    assert stale["code"] == "unavailable" and tab.output_panel.add_to_mod.isChecked()
    # The mod already holds Mcp_Sword, and the planner refuses a second item of that name.
    assert mcp.ok("new_item_set", {"fields": {
        "internal_name": "Mcp_Sword_Two", "display_names": {"eng": "MCP Sword Two"},
    }})["refused"] == {}
    assert mcp.ok("new_item_plan", {"action": "refresh"})["current"]
    assert tab.controller.mod_base_folder == existing
    mcp.ok("new_item_build", {"folder": str(existing), "add_to_existing": True})
    added = mcp.wait_until(lambda: (lambda build: build["status"] != "running" and build)(
        mcp.ok("new_item_plan")["build"]))
    assert added["status"] == "written" and Path(added["path"]) == existing
    assert tab.output_panel.add_to_mod.isChecked()


@pytest.mark.parametrize("new_item_page", ["independent"], indirect=True)
def test_stage4_new_item_draft_file_continues_settings_and_an_item_package(new_item_page, tmp_path):
    mcp, tab = new_item_page
    _pick_real_new_item(mcp, tab)
    _name_real_new_item(mcp)
    draft_path = tmp_path / "sword.draft.json"
    assert mcp.ok("new_item_draft_file", {"action": "save", "path": str(draft_path)})["saved"] == str(draft_path)
    assert draft_path.is_file()
    mcp.ok("new_item_set", {"fields": {"internal_name": "Different_Sword"}})
    # The page asks before another item replaces the one being worked on, and keeps it on its own.
    kept = mcp.ok("new_item_draft_file", {"action": "load", "file": str(draft_path)})
    assert kept["asked"] and tab.controller.draft.internal_name == "Different_Sword"
    assert mcp.ok("new_item_draft_file", {"action": "load", "file": str(draft_path), "replace_work": True})["loaded"]
    assert tab.identity_panel.internal_name.text() == tab.controller.draft.internal_name == "Mcp_Sword"
    assert tab.identity_panel.display_name.text() == tab.controller.draft.display_names["eng"] == "MCP Sword"

    assert mcp.ok("new_item_plan", {"action": "refresh", "mode": "independent"})["current"]
    package = tmp_path / "sword.cdmw"
    assert mcp.ok("new_item_draft_file", {"action": "save_package", "path": str(package)})["started"]
    mcp.wait_until(lambda: not tab.controller.busy and package.is_file())
    mcp.ok("new_item_set", {"fields": {"internal_name": "Different_Sword"}})
    packages = mcp.ok("new_item_draft_file", {"action": "list"})["packages"]
    row = next(row for row in packages if Path(row["package_path"]) == package)
    assert mcp.ok("new_item_draft_file", {"action": "continue", "row_id": row["id"],
                                          "replace_work": True})["loaded"]
    assert tab.identity_panel.internal_name.text() == tab.controller.draft.internal_name == "Mcp_Sword"
    assert tab.controller.continued_package_path == package
    assert str(package) in tab.output_panel.continued_package_button.toolTip()
    identity = tab.controller.draft.independent_identity
    mcp.ok("new_item_set", {"fields": {"display_names": {"eng": "Updated Sword"}}})
    assert mcp.ok("new_item_plan", {"action": "refresh"})["current"]
    assert mcp.ok("new_item_draft_file", {"action": "update_package", "package": str(package)})["started"]
    mcp.wait_until(lambda: not tab.controller.busy)
    assert mcp.ok("new_item_plan")["build"]["status"] == "written"
    assert tab.identity_panel.display_name.text() == tab.controller.draft.display_names["eng"] == "Updated Sword"
    assert tab.controller.draft.independent_identity == identity


def test_create_new_items_templates_are_searched_and_picked_and_its_controls_listed(app, connect) -> None:
    from PySide6.QtWidgets import QTreeWidget, QTreeWidgetItem, QVBoxLayout

    workflow = QWidget()
    layout = QVBoxLayout(workflow)
    panel = QWidget()
    panel.filter_edit = QLineEdit()
    panel.matches = QTreeWidget()
    names = ("Iron Sword", "Iron Shield", "Silk Cloak")
    picked: list[str] = []

    def refill(text: str) -> None:
        panel.matches.clear()
        for name in names:
            if text.casefold() in name.casefold():
                panel.matches.addTopLevelItem(QTreeWidgetItem([name]))

    controller = _TemplateSearch()

    def search_later(text: str) -> None:  # as the page: the old rows stay until the result is in
        QTimer.singleShot(150, lambda: (refill(text), controller.template_search_ready.emit([])))

    panel.filter_edit.textChanged.connect(search_later)
    panel.matches.itemClicked.connect(lambda item, _column: picked.append(item.text(0)))
    refill("")
    item_name = QLineEdit()
    item_name.setObjectName("item_name")
    for widget in (panel.filter_edit, panel.matches, item_name, QPushButton("Next")):
        layout.addWidget(widget)
    workflow.template_panel = panel
    workflow.controller = controller
    from cdmw.ui.new_item.workflow_header import WorkflowHeader

    workflow.steps = WorkflowHeader(["Template", "Identity", "Model"])  # the step header, as the page has
    workflow.steps.setCurrentRow(1)
    tab = QWidget()
    tab.workflow = workflow
    tab._bridge = object()  # the page is drawn by its helper from these controls
    chooser_open = [False]
    tab._dialogs = SimpleNamespace(dialogs=lambda: (), native_modal=lambda: chooser_open[0])
    window = SimpleNamespace(shell=SimpleNamespace(
        new_item_studio_tab=tab, compact_workspace=SimpleNamespace(_active_tool_key="new_item_studio")))
    mcp = connect(window)
    # Still building its pages: the page has no template list yet, and the tools say so.
    workflow.template_panel = None
    for tool, arguments in (("new_item_search", {"text": "x"}), ("new_item_pick", {"row": 0})):
        assert mcp.error(tool, arguments)["code"] == "unavailable", tool
    workflow.template_panel = panel
    state = mcp.ok("new_item_state")
    assert state["ready"] and state["templates"] == list(names) and state["picked"] == ""
    assert [row["name"] for row in state["steps"]] == ["Template", "Identity", "Model"]
    assert state["step"] == ["Template", "Identity", "Model"][workflow.steps.currentRow()]
    found = mcp.ok("new_item_search", {"text": "iron"})
    import time as _time

    started = _time.monotonic()
    again = mcp.ok("new_item_search", {"text": "iron"})  # the same text: answered at once
    assert again["templates"] == found["templates"] and not again["searching"]
    assert _time.monotonic() - started < 5
    assert found["templates"] == ["Iron Sword", "Iron Shield"] and found["search"] == "iron"
    assert mcp.ok("new_item_pick", {"match": "shield"})["picked"] == "Iron Shield" and picked == ["Iron Shield"]
    assert mcp.error("new_item_pick", {"match": "axe"})["code"] == "unavailable"
    assert mcp.ok("new_item_state")["picked"] == "Iron Shield"
    # The page's controls are never shown themselves (its helper draws them), yet app_ui
    # lists them and app_ui_act uses them: by the id new_item_state gives, or by default
    # while Create New Item is the shown tool.
    assert not workflow.isVisible()
    for arguments in ({"widget": state["controls"]}, {}):
        kinds = [row["kind"] for row in mcp.ok("app_ui", arguments)["controls"]]
        assert kinds == ["field", "tree", "field", "button"], arguments
    mcp.ok("app_ui_act", {"text": "item_name", "action": "set_text", "value": "Kliff's Blade"})
    assert item_name.text() == "Kliff's Blade"
    # As the page itself: no input while one of its file or colour choosers is open.
    chooser_open[0] = True
    refused = mcp.error("app_ui_act", {"text": "item_name", "action": "set_text", "value": "Other"})
    assert refused == {"code": "unavailable",
                       "message": "Complete the file or colour dialog before editing the item."}
    assert item_name.text() == "Kliff's Blade"
    for widget in (workflow, tab, workflow.steps):
        widget.deleteLater()


def test_mesh_state_history_counts_texture_edits_as_the_editor_does() -> None:
    """A texture edit is a step of the document's one history: mesh_state counts it as the
    editor's History list and Undo do, and still says how many are mesh steps."""

    from cdmw.mcp.mesh_tools import _shared_history
    from cdmw.ui.mesh_editor.shared_edit_history import SharedEditHistory

    history = SharedEditHistory()
    session = SimpleNamespace(shared_history=history)
    history.merged([{"action": "select", "label": "Select", "state": "applied"}])
    assert _shared_history(session) is None  # mesh steps only: the session's own counts hold
    opened, painted = object(), object()
    history.observe_texture("key", "belt_d.dds", [opened], 0)
    history.observe_texture("key", "belt_d.dds", [opened, painted], 1)
    merged = _shared_history(session)
    assert merged["undo"] == 2 and merged["redo"] == 0 and merged["can_undo"] and merged["cursor"] == 2
    assert merged["steps"] == ["Select", "Texture edit (belt_d.dds)"]
    history.observe_texture("key", "belt_d.dds", [opened, painted], 0)  # undone in the Texture Editor
    assert (_shared_history(session)["undo"], _shared_history(session)["redo"]) == (1, 1)


# ===== editing the Mesh Editor by numbers ===============================================
@pytest.mark.skipif(not __import__("cdmw.modding.mesh_native_core", fromlist=["x"]).native_mesh_core_available(),
                    reason="the native mesh core is not built (CDMW_MESH_CORE_BIN names a built one)")
def test_select_topology_output_and_findings_take_the_real_host_path(editor, connect, tmp_path) -> None:
    """Through a real host session: each tool is one request the helper sends as its button
    does, one History step, and the tool returns the history before and after."""

    ui, host = editor.ui, editor.host
    ui.standalone_rust_host_edit_commands_supported = True
    forward = ui._send_rust_message

    from_cdmw: list[dict] = []

    def helper(message):  # the real helper puts its own selection into topology and mesh actions
        if message.get("event") == "cdmw_command":
            from_cdmw.append(dict(message))
        if message.get("event") == "cdmw_command" and message["command"] in {"topology", "mesh_action"}:
            view = host.shadow_service.session_view(host.shadow_session_id)
            message = {**message, "arguments": {**message["arguments"], "selection": {
                "faces_by_submesh": {str(p): list(i) for p, i in view.selection.faces_by_submesh},
                "vertices_by_submesh": {str(p): list(i) for p, i in view.selection.vertices_by_submesh},
                "edges_by_submesh": {str(p): [list(e) for e in i] for p, i in view.selection.edges_by_submesh},
                "source_indices": list(view.selection.source_indices)}}}
        return forward(message)

    ui._send_rust_message = helper
    # Each request the stand-in sends gets a newer id, as the helper's own do.
    original_start = ui._start_next_rust_protocol_worker

    def start() -> None:
        queued = ui.standalone_rust_protocol_queue
        if queued:
            ui.standalone_rust_last_client_request_id = int(queued[-1].get("request_id", 0) or 0)
        original_start()

    ui._start_next_rust_protocol_worker = start
    mcp = connect(editor.window)
    before = mcp.ok("mesh_state")
    triangles = before["parts"][0]["triangles"]
    assert mcp.error("mesh_select", {"faces": {"0": [triangles]}})["code"] == "invalid_arguments"
    assert mcp.error("mesh_select", {"faces": {"9": [0]}})["code"] == "not_found"
    chosen = mcp.ok("mesh_select", {"faces": {"0": [0, 1]}})
    assert chosen["done"] and chosen["selection"]["faces"] == 2
    assert chosen["history"]["undo"] == chosen["history_before"]["undo"] + 1
    commands = lambda: [m for m in editor.sent if m.get("event") == "cdmw_command"]
    assert commands()[-1]["command"] == "select"
    # Move two vertices by numbers: their positions change by exactly that, one History step.
    part = 0
    before_rows = mcp.ok("mesh_geometry", {"part": part, "what": "vertices", "limit": 500})["rows"]
    assert mcp.ok("mesh_select", {"vertices": {str(part): [0, 1]}})["done"]
    moved = mcp.ok("mesh_transform", {"translate": [0.0, 0.0, 0.25]})
    assert moved["done"] and moved["history"]["undo"] == moved["history_before"]["undo"] + 1, moved
    after_rows = mcp.ok("mesh_geometry", {"part": part, "what": "vertices", "limit": 500})["rows"]
    for index in (0, 1):
        assert after_rows[index][2] == pytest.approx(before_rows[index][2] + 0.25, abs=1e-4)
    assert after_rows[2] == pytest.approx(before_rows[2])
    # Flip Normals reverses winding: the part is written again, and it is one History step.
    # Checked before the delete below, which removes this part's only triangles.
    mcp.ok("mesh_select", {"faces": {"0": [0]}})
    flipped = mcp.ok("mesh_mesh_action", {"action": "flip_normals"})
    assert flipped["done"] and flipped["history"]["undo"] == flipped["history_before"]["undo"] + 1, flipped
    chosen = mcp.ok("mesh_select", {"faces": {"0": [0, 1]}})
    deleted = mcp.ok("mesh_topology", {"action": "delete"})
    assert deleted["done"], deleted
    after = mcp.ok("mesh_state")
    assert after["parts"][0]["triangles"] == triangles - 2
    assert deleted["history"]["undo"] == chosen["history"]["undo"] + 1
    # CDMW sends no selection of its own: the helper acts on its selection, as its buttons do.
    assert from_cdmw[-1]["command"] == "topology" and "selection" not in from_cdmw[-1]["arguments"]
    assert mcp.error("mesh_transform", {})["code"] == "invalid_arguments"
    findings = mcp.ok("mesh_findings")
    assert isinstance(findings, dict) and findings
    # Free Edit needs a folder outside the game; the policy then reads back.
    assert mcp.error("mesh_output_policy", {"policy": "free_edit_rebuild"})["code"] == "invalid_arguments"
    folder = tmp_path / "free-edit"
    folder.mkdir()
    chosen_output = mcp.ok("mesh_output_policy", {"policy": "free_edit_rebuild", "destination": str(folder)})
    assert chosen_output["output"]["policy"] == "free_edit_rebuild", chosen_output["status"]
    assert Path(chosen_output["output"]["destination"]).parent == folder


@pytest.fixture
def texture_pair(connect, tmp_path):
    import numpy as np

    from cdmw.models import TextureEditorDocument, TextureEditorLayer
    from cdmw.ui.texture_editor_tab import TextureEditorTab

    editors = []
    panel, holder = QWidget(), QWidget()
    try:
        for location, colour in (("docked", [90, 110, 130, 255]), ("tool", [10, 60, 80, 255])):
            widget = TextureEditorTab(settings=create_settings(settings_file_path=tmp_path / f"{location}.cfg"),
                                      base_dir=tmp_path, get_png_root=lambda: str(tmp_path))
            editors.append(widget)
            widget.document = TextureEditorDocument(location, 32, 24, active_layer_id="top",
                layers=(TextureEditorLayer("base", "Base", "base.png"), TextureEditorLayer("top", "Top", "top.png")))
            widget.layer_pixels = {"base": np.full((24, 32, 4), 20, dtype=np.uint8),
                                   "top": np.tile(np.uint8(colour), (24, 32, 1))}
            widget._push_history("Open Document")
            widget._refresh_ui()
        panel.editor = editors[0]
        panel.isFloating = lambda: False
        holder.active = SimpleNamespace(_texture_tools_panel=lambda: panel)
        window = SimpleNamespace(shell=SimpleNamespace(mesh_editor_tab=holder, texture_editor_tab=editors[1]))
        yield connect(window), editors[0], editors[1]
    finally:
        for widget in editors:
            widget.request_shutdown()
        for widget in [*editors, panel, holder]:
            widget.deleteLater()


def _raster_state(editor):
    doc = editor.document
    return (doc.width, doc.height, doc.layers, doc.adjustment_layers, doc.selection, doc.quick_mask_enabled, doc.floating_selection,
            {key: (pixels.shape, pixels.tobytes()) for key, pixels in editor.layer_pixels.items()})


def _undoable_texture_call(mcp, editor, tool, args):
    before = _raster_state(editor)
    start = editor.history_index
    result = mcp.ok(tool, {"editor": "tool", **args})
    assert (result["history_before"], result["history_after"]) == (start, start + 1), (tool, args, result)
    assert _raster_state(editor) != before
    undo = mcp.ok("textures_undo", {"editor": "tool"})
    assert (undo["history_before"], undo["history_after"]) == (start+1, start)
    assert _raster_state(editor) == before, (tool, args)


def test_texture_layers_masks_and_editor_ownership(texture_pair):
    mcp, dock, rail = texture_pair
    states = mcp.ok("textures_state", {"editor": "tool"})
    assert states["title"] == "tool" and states["editors"]["docked"]["title"] == "docked"
    dock_start = _raster_state(dock)
    for action, parameters in [
        ("add", {}), ("duplicate", {}), ("remove", {}), ("merge_down", {}), ("move_down", {}),
        ("rename", {"name": "Leather"}), ("opacity", {"opacity": 28}), ("blend", {"mode": "multiply"}),
        ("visibility", {"enabled": False}), ("lock", {"enabled": True}), ("alpha_lock", {"enabled": True}),
        ("mask_add", {}),
    ]:
        _undoable_texture_call(mcp, rail, "textures_layer", {"action": action, **parameters})
    mcp.ok("textures_layer", {"editor": "tool", "action": "mask_add"})
    for action, parameters in [("mask_invert", {}), ("mask_enable", {"enabled": False}),
                               ("mask_delete", {}), ("mask_to_selection", {})]:
        _undoable_texture_call(mcp, rail, "textures_layer", {"action": action, **parameters})
    before = rail.history_index
    result = mcp.ok("textures_layer", {"editor": "tool", "action": "mask_target", "enabled": True})
    assert rail._editing_mask_target and result["history_before"] == result["history_after"] == before
    mcp.ok("textures_layer", {"editor": "tool", "action": "mask_target", "enabled": False})
    mcp.ok("textures_select", {"editor": "tool", "action": "rect", "points": [[2, 2], [15, 14]]})
    _undoable_texture_call(mcp, rail, "textures_layer", {"action": "selection_to_mask"})
    active = mcp.ok("textures_layer", {"editor": "tool", "action": "active", "layer": "base"})
    assert rail.document.active_layer_id == "base" and active["history_before"] == active["history_after"]
    _undoable_texture_call(mcp, rail, "textures_layer", {"action": "move_up"})
    assert _raster_state(dock) == dock_start


def test_texture_selection_fill_generate_and_derive_undo(texture_pair):
    mcp, dock, rail = texture_pair
    for args in ({"action": "all"}, {"action": "rect", "points": [[4, 5], [19, 18]]},
                 {"action": "lasso", "points": [[2, 2], [20, 2], [8, 19]]}, {"action": "quick_mask"}):
        _undoable_texture_call(mcp, rail, "textures_select", args)
    mcp.ok("textures_select", {"editor": "tool", "action": "rect", "points": [[4, 5], [19, 18]]})
    for action in ("invert", "grow", "shrink", "copy_to_layer", "clear"):
        _undoable_texture_call(mcp, rail, "textures_select", {"action": action})
    for tool, actions in (("textures_fill", ["fill", "gradient"]), ("textures_generate", ["solid", "gradient", "pattern", "noise"])):
        for action in actions:
            args = {"action": action, "colour": "#ff0000", "points": [[8, 8]]}
            if action in ("solid", "gradient"):
                args.update(secondary="#0000ff", points=[[8, 8], [19, 18]])
            _undoable_texture_call(mcp, rail, tool, args)
    for args in ({"action": "pack", "channel": "green"}, {"action": "unpack", "channel": "alpha"},
                 {"action": "resize", "width": 20, "height": 17}, {"action": "canvas_size", "width": 17, "height": 20}):
        _undoable_texture_call(mcp, rail, "textures_derive", args)
    refused = mcp.error("textures_derive", {"editor": "tool", "action": "mips", "value": "single"})
    assert refused["code"] == "invalid_arguments" and '"" (Preset Mips), "full" (Full Mips)' in refused["message"]
    for action, value, control in (("preset", "ui_icon", rail.native_dds_preset_combo),
                                   ("mips", "single", rail.native_dds_mip_combo),
                                   ("format", rail.native_dds_format_combo.itemData(0), rail.native_dds_format_combo)):
        result = mcp.ok("textures_derive", {"editor": "tool", "action": action, "value": value})
        assert result["history_before"] == result["history_after"] and control.currentData() == value


def test_texture_png_transfer_and_compare(texture_pair, tmp_path):
    from io import BytesIO

    import numpy as np
    from PIL import Image
    mcp, dock, rail = texture_pair
    patch = np.tile(np.uint8([250, 35, 15, 77]), (3, 4, 1))
    png = tmp_path / "patch.png"
    Image.fromarray(patch).save(png)
    data = base64.b64encode(png.read_bytes()).decode("ascii")
    target = {"editor": "tool"}
    for tool, source in (("textures_import_pixels", {"path": str(png), "name": "Decal"}),
                         ("textures_write_region", {"data": data})):
        before = _raster_state(rail)
        result = mcp.ok(tool, {**target, **source, "x": 5, "y": 6})
        assert result["history_after"] == result["history_before"] + 1
        added = tool == "textures_import_pixels"
        x, y = (0, 0) if added else (5, 6)
        read = mcp.ok("textures_read_region", {**target, "layer": result["layer"], "x": x, "y": y, "width": 4, "height": 3})
        np.testing.assert_array_equal(Image.open(BytesIO(base64.b64decode(read["data"]))), patch)
        if added:
            assert rail.document.layers[-1].name == "Decal"
        picture = mcp.call("view_texture_image", {**target, "max_side": 16})
        assert not picture["isError"] and picture["content"][0]["type"] == "image"
        assert picture["structuredContent"]["width"] == 16
        mcp.ok("textures_undo", target)
        assert _raster_state(rail) == before
    assert mcp.error("textures_write_region", {**target, "x": 31, "y": 23, "data": data})["code"] == "invalid_arguments"
    assert mcp.error("textures_import_pixels", {**target, "data": "abcd", "path": str(png)})["code"] == "invalid_arguments"
    assert mcp.error("textures_read_region", {**target, "width": 33, "height": 24})["code"] == "invalid_arguments"
    compare = mcp.ok("textures_compare", {**target, "mode": "split", "split": 35})
    assert compare == {"mode": "split", "split": 35} and rail.view_mode_combo.currentData() == "split"
    assert dock.view_mode_combo.currentData() == "edited"


def test_texture_export_and_reopen_project(texture_pair, tmp_path, settings):
    import numpy as np
    from PIL import Image
    mcp, dock, rail = texture_pair
    target = {"editor": "tool"}
    game = _game(tmp_path, settings)
    export = {**target, "format": "png", "path": str(game / "image.png")}
    assert mcp.error("textures_export", export)["code"] == "refused"
    png = tmp_path / "output.png"
    mcp.ok("textures_export", {**export, "path": str(png)})
    mcp.wait_until(lambda: png.exists() and not rail._busy())
    np.testing.assert_array_equal(np.array(Image.open(png)), rail._current_composite_rgba())
    assert mcp.error("textures_export", {**export, "path": str(png)})["code"] == "refused"
    from cdmw.core.texture_native import find_directxtex_texture_binary
    dds = tmp_path / "output.dds"
    dds_args = {**target, "format": "dds", "path": str(dds)}
    if find_directxtex_texture_binary():
        mcp.ok("textures_derive", {**target, "action": "mips", "value": "full"})
        mcp.ok("textures_export", dds_args)
        mcp.wait_until(lambda: dds.exists() and not rail._busy())
        data = dds.read_bytes()
        assert data[:4] == b"DDS " and int.from_bytes(data[12:16], "little") == 24
        assert int.from_bytes(data[16:20], "little") == 32 and int.from_bytes(data[28:32], "little") == 6
    else:
        assert mcp.error("textures_export", dds_args)["code"] == "unavailable"
    project = tmp_path / "layers.ctfedit.json"
    mcp.ok("textures_export", {**target, "format": "project", "path": str(project)})
    mcp.wait_until(lambda: project.exists() and not rail._busy())
    before = _raster_state(rail)
    mcp.ok("textures_open", {**target, "texture": str(png), "source": "file"})
    mcp.wait_until(lambda: not rail._busy() and rail.document.title != "tool")
    mcp.ok("textures_open", {**target, "texture": str(project), "source": "project"})
    mcp.wait_until(lambda: not rail._busy() and rail.document.title == "tool")
    assert rail.document.layers[1].name == "Top"
    assert _raster_state(rail)[-1] == before[-1]
    project.unlink()
    assert mcp.error("textures_export", {**target, "format": "project", "path": str(project)})["code"] == "refused"



def test_texture_registry_commands_follow_the_shown_owner(texture_pair):
    mcp, dock, rail = texture_pair
    dock.show()
    dock_size, rail_size = len(dock.document.layers), len(rail.document.layers)
    mcp.ok("app_run_command", {"command": "texture_editor.new_layer"})
    assert len(dock.document.layers) == dock_size + 1 and len(rail.document.layers) == rail_size
    dock.hide()
    rail.show()
    mcp.ok("app_run_command", {"command": "texture_editor.new_layer"})
    assert len(rail.document.layers) == rail_size + 1
    mcp.ok("textures_undo", {"editor": "tool"})
    assert len(rail.document.layers) == rail_size and len(dock.document.layers) == dock_size + 1


def test_texture_adjustments_floating_channels_and_stamp(texture_pair, tmp_path):
    from PIL import Image
    mcp, dock, rail = texture_pair
    target = {"editor": "tool"}
    adj = mcp.ok("textures_adjust", {**target, "type": "levels"})["id"]
    for args in ({"action": "update", "opacity": 30}, {"action": "enable", "enabled": False},
                 {"action": "mask_active"}, {"action": "duplicate"}, {"action": "remove"}):
        _undoable_texture_call(mcp, rail, "textures_adjust", {**args, "id": adj})
    for args in ({"action": "swap_channels", "channel": "red", "other_channel": "blue"},
                 {"action": "channel_to_selection", "channel": "red"}):
        _undoable_texture_call(mcp, rail, "textures_derive", args)
    _undoable_texture_call(mcp, rail, "textures_layer", {"action": "float_copy"})
    mcp.ok("textures_layer", {**target, "action": "float_copy"})
    for action, args in [("float_transform", {"scale": 75, "rotation": 25}), ("float_flip_h", {}),
                         ("float_commit", {}), ("float_cancel", {})]:
        _undoable_texture_call(mcp, rail, "textures_layer", {"action": action, **args})
    mcp.ok("textures_undo", target)
    stamp = tmp_path / "stamp.png"
    Image.new("RGBA", (5, 5), "white").save(stamp)
    result = mcp.ok("textures_fill", {**target, "action": "load_stamp", "path": str(stamp)})
    assert rail.current_tool_settings.custom_brush_tip_path == str(stamp)
    assert result["history_before"] == result["history_after"]
    _undoable_texture_call(mcp, rail, "textures_fill", {"action": "stamp", "colour": "#ff8822", "points": [[9, 7]]})
    result = mcp.ok("textures_fill", {**target, "action": "clear_stamp"})
    assert not rail.current_tool_settings.custom_brush_tip_path and result["history_before"] == result["history_after"]
    mcp.ok("textures_tool", {**target, "tool": "clone", "clone_source": [4, 3],
           "settings": {"roundness": 45, "symmetry_mode": "horizontal", "clone_aligned": False}})
    settings = rail.current_tool_settings
    assert (settings.roundness, settings.symmetry_mode, settings.clone_aligned) == (45, "horizontal", False)
    assert settings.clone_source_point == (4, 3)
    mcp.ok("textures_select", {**target, "action": "rect", "points": [[2, 3], [12, 11]]})
    _undoable_texture_call(mcp, rail, "textures_select", {"action": "feather", "radius": 2})



def test_texture_history_and_atlas(texture_pair, tmp_path):
    from PIL import Image
    mcp, dock, rail = texture_pair
    target = {"editor": "tool"}
    before = _raster_state(rail)
    selection = mcp.ok("textures_select", {**target, "action": "rect", "points": [[3, 2], [9, 10]]})
    step = selection["history_after"]
    selected = _raster_state(rail)
    region = tmp_path / "region.png"
    mcp.ok("textures_export", {**target, "format": "selection", "path": str(region), "padding": 1})
    with Image.open(region) as image:
        assert image.size == (8, 10)
    atlas = tmp_path / "atlas"
    mcp.ok("textures_export", {**target, "format": "grid", "path": str(atlas), "cell_size": 16, "padding": 0})
    assert len(list(atlas.glob("*.png"))) == 4
    assert mcp.error("textures_export", {**target, "format": "grid", "path": str(atlas)})["code"] == "refused"
    restored = mcp.ok("textures_history", {**target, "action": "restore", "index": step-1})
    assert restored["history_after"] == step-1 and _raster_state(rail) == before
    mcp.ok("textures_redo", target)
    assert _raster_state(rail) == selected
    cleared = mcp.ok("textures_history", {**target, "action": "clear"})
    assert cleared["history_after"] == 0 and cleared["steps"] == 1 and _raster_state(rail) == selected


def test_texture_worker_rejects_a_changed_document(texture_pair, tmp_path, monkeypatch):
    from threading import Event

    from PIL import Image

    from cdmw.ui.texture_workflow import editor_document_state
    mcp, dock, rail = texture_pair
    png = tmp_path / "import.png"
    Image.new("RGBA", (3, 4), "red").save(png)
    ready, resume = Event(), Event()
    prepare = editor_document_state.texture_editor_png_change

    def delayed(*args, **kwargs):
        ready.set()
        assert resume.wait(5)
        return prepare(*args, **kwargs)

    monkeypatch.setattr(editor_document_state, "texture_editor_png_change", delayed)
    mcp.send("textures_import_pixels", {"editor": "tool", "path": str(png)})
    try:
        mcp.wait_until(ready.is_set)
        rail.add_layer_button.click()
        expected = _raster_state(rail)
    finally:
        resume.set()
    result = mcp.read()
    assert result["structuredContent"]["error"]["code"] == "unavailable"
    assert _raster_state(rail) == expected and rail.history_index == 1


def test_docked_texture_output_plan_matches_build_mod(texture_pair):
    from types import MethodType

    from cdmw.ui.mesh_editor.tab_rust_process import MeshEditorRustProcessMixin
    mcp, dock, rail = texture_pair
    tab = mcp.window.shell.mesh_editor_tab.active
    tab._live_texture_plan = MethodType(MeshEditorRustProcessMixin._live_texture_plan, tab)
    rgba = dock._current_composite_rgba()
    image = QImage(rgba.data, 32, 24, 128, QImage.Format_RGBA8888).copy()
    path = "textures/owned.dds"
    source = SimpleNamespace(game_path=path, original=None, users=("Coat",))
    tab._live_texture_updates = SimpleNamespace(edited_textures=lambda: {"key": image}, sources={"key": source})
    tab._archive_texture_indexes = lambda: ({}, {})
    tab._parts_in_build = lambda *, include_body: ("Coat",) if include_body else ()
    expected = tab._live_texture_plan()
    plan = mcp.ok("textures_output_plan")
    assert plan["lines"] == list(expected.plan_lines) and path in plan["refusals"][0]
    without_body = mcp.ok("textures_output_plan", {"include_body": False})
    assert path in without_body["left_out"][0] and without_body["refusals"] == []
    assert dock.history_index == 0


@pytest.mark.skipif(not __import__("cdmw.modding.mesh_native_core", fromlist=["x"]).native_mesh_core_available(),
                    reason="the native mesh core is not built (CDMW_MESH_CORE_BIN names a built one)")
def test_panel_tools_reach_the_host_as_the_panels_do(editor, connect) -> None:  # noqa: F811
    """Weights, layers and the panels' state through a real host session: each command is
    one request the helper sends by its panel's name, checked by the host as the panel's."""

    ui, host = editor.ui, editor.host
    ui.standalone_rust_host_edit_commands_supported = True
    ui.standalone_rust_host_panel_commands_supported = True
    forward = ui._send_rust_message

    def helper(message):  # the real helper adds its selection to rig and cloth commands
        if message.get("event") == "cdmw_command" and message["command"].startswith(("rig_", "cloth_")):
            view = host.shadow_service.session_view(host.shadow_session_id)
            message = {**message, "arguments": {**message["arguments"], "selection": {
                "vertices_by_submesh": {str(p): list(i) for p, i in view.selection.vertices_by_submesh},
                "faces_by_submesh": {}, "edges_by_submesh": {}, "source_indices": []}}}
        return forward(message)

    ui._send_rust_message = helper
    original_start = ui._start_next_rust_protocol_worker

    def start() -> None:
        queued = ui.standalone_rust_protocol_queue
        if queued:
            ui.standalone_rust_last_client_request_id = int(queued[-1].get("request_id", 0) or 0)
        original_start()

    ui._start_next_rust_protocol_worker = start
    mcp = connect(editor.window)
    panels = mcp.ok("mesh_panels")
    assert panels["available"] and isinstance(panels["sections"], dict)
    assert "skeleton" in mcp.ok("mesh_panels", {"sections": ["skeleton"]})["sections"]
    assert set(panels["sections"]) <= set(panels["available"]) and panels["sections"]
    assert mcp.error("mesh_weights", {"action": "paint"})["code"] == "invalid_arguments"
    assert mcp.ok("mesh_select", {"vertices": {"0": [0, 1]}})["done"]
    normalized = mcp.ok("mesh_weights", {"action": "normalize_weights"})
    assert normalized["done"], normalized
    # A command the host refuses says why in the status line, and changes nothing.
    refused = mcp.ok("mesh_layers", {"action": "activate", "arguments": {"layer_id": "no-such-layer"}})
    assert refused["history"]["undo"] == refused["history_before"]["undo"], refused
    assert refused["status"], refused


@pytest.mark.skipif(not __import__("cdmw.modding.mesh_native_core", fromlist=["x"]).native_mesh_core_available(),
                    reason="the native mesh core is not built (CDMW_MESH_CORE_BIN names a built one)")
def test_output_commands_and_the_camera_go_to_the_helper(editor, connect, tmp_path) -> None:  # noqa: F811
    """MCP gap plan items 9 and 10: the commands the editor's file buttons send, and set_camera,
    reach the helper only when its hello names them, with the paths CDMW checked."""

    import math

    ui = editor.ui
    ui.standalone_rust_host_edit_commands_supported = True
    ui.standalone_rust_host_panel_commands_supported = True
    ui.standalone_rust_host_output_commands_supported = False
    ui.standalone_rust_camera_supported = False
    mcp = connect(editor.window)
    # An older helper: the page's own reason, and nothing sent.
    assert "host_output_commands_v1" in mcp.error("mesh_output_files", {"action": "free_edit"})["message"]
    assert "host_output_commands_v1" in mcp.error("mesh_hair", {"action": "texture_export",
                                                                "texture_path": "character/hair.dds"})["message"]
    assert "host_camera_v1" in mcp.error("mesh_camera", {})["message"]
    ui.standalone_rust_host_output_commands_supported = True
    ui.standalone_rust_camera_supported = True
    sent, forward = [], ui._send_rust_message

    def helper(message):
        sent.append(message)
        if message.get("event") == "set_camera":  # the helper answers with its camera
            ui.standalone_rust_camera = {"yaw": message.get("yaw", 0.0), "pitch": 0.0,
                                         "distance": message.get("distance", 3.0),
                                         "target_x": 0.0, "target_y": 1.0, "target_z": 0.0}
            return True
        return forward(message)

    ui._send_rust_message = helper
    camera = mcp.ok("mesh_camera", {"yaw": 90, "distance": 2.5})["camera"]
    assert camera["yaw"] == pytest.approx(90) and camera["distance"] == 2.5 and camera["target"] == [0.0, 1.0, 0.0]
    assert sent[-1]["yaw"] == pytest.approx(math.pi / 2) and "pitch" not in sent[-1]
    rig = tmp_path / "rig"
    rig.mkdir()
    def command_sent():  # the app may answer with a command_result after it
        return next(message for message in reversed(sent) if "command" in message)

    mcp.ok("mesh_output_files", {"action": "rig", "folder": str(rig)})
    assert command_sent()["command"] == "replacement_export_rig"
    assert command_sent()["arguments"] == {"folder": str(rig)}
    mcp.ok("mesh_output_files", {"action": "morph_preset", "path": str(tmp_path / "mine.json"), "name": "Mine"})
    assert command_sent()["command"] == "morph_export_preset" and command_sent()["arguments"]["name"] == "Mine"
    count = len(sent)
    assert mcp.error("mesh_output_files", {"action": "morph_setup",
                                           "path": str(tmp_path / "mine.txt")})["code"] == "invalid_arguments"
    assert mcp.error("mesh_output_files", {"action": "rig"})["code"] == "invalid_arguments"
    assert mcp.error("mesh_open_package", {"path": str(tmp_path / "missing")})["code"] == "not_found"
    assert len(sent) == count


@pytest.mark.skipif(not __import__("cdmw.modding.mesh_native_core", fromlist=["x"]).native_mesh_core_available(),
                    reason="the native mesh core is not built (CDMW_MESH_CORE_BIN names a built one)")
def test_view_settings_go_to_the_helper_and_come_back_as_it_holds_them(editor, connect) -> None:  # noqa: F811
    """MCP gap plan item 10: mesh_view sends set_view_state only to a helper whose hello names
    it, refuses bad values before sending, and returns the view_state the helper answers with.
    The helper's own handling is headless_ui_tests' host_view_state_sets_the_panels_values_and_reports_them."""

    ui = editor.ui
    mcp = connect(editor.window)
    ui.standalone_rust_view_state_supported = False
    assert "host_view_state_v1" in mcp.error("mesh_view", {})["message"]
    ui.standalone_rust_view_state_supported = True
    held = {"selection_shape": "click", "selection_operation": "replace", "selection_xray": False,
            "brush_radius": 48.0, "brush_strength": 0.18, "brush_falloff": "smooth",
            "colours": {"wire": "#697D9B"}, "wire_width": 1.2, "vertex_size": 2.5, "hidden_parts": []}
    sent, forward = [], ui._send_rust_message

    def helper(message):  # the helper applies what it is given and answers with its view
        sent.append(message)
        if message.get("event") != "set_view_state":
            return forward(message)
        if message.get("reset") == "overlay":
            held["colours"] = {"wire": "#697D9B"}
        for key in ("selection_shape", "selection_operation", "selection_xray", "brush_radius",
                    "brush_strength", "brush_falloff", "wire_width", "vertex_size"):
            if key in message:
                held[key] = message[key]
        held["colours"] = {**held["colours"], **message.get("colours", {})}
        hidden = (set(held["hidden_parts"]) | set(message.get("hide_parts", []))) - set(message.get("show_parts", []))
        held["hidden_parts"] = sorted(hidden)
        ui.standalone_rust_view_state = {**held, "colours": dict(held["colours"])}
        return True

    ui._send_rust_message = helper
    # Bad values are refused before anything is sent.
    assert mcp.error("mesh_view", {"colours": {"wire": "blue!!"}})["code"] == "invalid_arguments"
    assert mcp.error("mesh_view", {"colours": {"floor": "#000000"}})["code"] == "invalid_arguments"
    assert mcp.error("mesh_view", {"show_parts": [0], "hide_parts": [0]})["code"] == "invalid_arguments"
    assert mcp.error("mesh_view", {"brush_radius": 500})["code"] == "invalid_arguments"
    assert sent == []
    before = mcp.ok("mesh_view")["view"]
    assert before["selection_shape"] == "click" and before["hidden_parts"] == []
    assert sent[-1]["event"] == "set_view_state" and "hide_parts" not in sent[-1]
    view = mcp.ok("mesh_view", {"selection_shape": "lasso", "selection_operation": "add", "selection_xray": True,
                                "brush_radius": 80, "brush_falloff": "linear", "colours": {"wire": "#102030"},
                                "hide_parts": [0]})["view"]
    assert sent[-1]["hide_parts"] == [0] and sent[-1]["colours"] == {"wire": "#102030"}
    assert (view["selection_shape"], view["selection_operation"], view["selection_xray"]) == ("lasso", "add", True)
    assert view["colours"]["wire"] == "#102030" and view["hidden_parts"] == [0]
    reset = mcp.ok("mesh_view", {"reset": "overlay", "show_parts": [0]})["view"]
    assert reset["colours"]["wire"] == before["colours"]["wire"] and reset["hidden_parts"] == []


@pytest.mark.skipif(not __import__("cdmw.modding.mesh_native_core", fromlist=["x"]).native_mesh_core_available(),
                    reason="the native mesh core is not built (CDMW_MESH_CORE_BIN names a built one)")
def test_view_lighting_and_studio_look_need_the_look_capability(editor, connect) -> None:  # noqa: F811
    """mesh_view's experimental Lighting, Wetness, Exposure and Light rotation go to the helper only
    when its hello names host_view_look_v1; out-of-range values are refused before sending. The
    helper's own handling is headless_ui_tests' host_view_state_sets_the_lighting_preset_and_studio_look."""

    ui = editor.ui
    mcp = connect(editor.window)
    ui.standalone_rust_view_state_supported = True
    ui.standalone_rust_view_look_supported = False
    held = {"selection_shape": "click", "hidden_parts": [], "lighting_preset": "neutral_studio",
            "wetness": 0.0, "exposure": 1.0, "light_rotation": 0.0, "look_applies": False}
    sent, forward = [], ui._send_rust_message

    def helper(message):
        sent.append(message)
        if message.get("event") != "set_view_state":
            return forward(message)
        if message.get("reset") == "look":
            held.update(wetness=0.0, exposure=1.0, light_rotation=0.0)
        for key in ("lighting_preset", "wetness", "exposure", "light_rotation"):
            if key in message:
                held[key] = message[key]
        held["look_applies"] = held["lighting_preset"] == "studio_fixed"
        ui.standalone_rust_view_state = dict(held)
        return True

    ui._send_rust_message = helper
    for arguments in ({"wetness": 0.5}, {"lighting_preset": "studio_fixed"}, {"reset": "look"}):
        assert "host_view_look_v1" in mcp.error("mesh_view", arguments)["message"]
    assert sent == []
    ui.standalone_rust_view_look_supported = True
    for bad in ({"wetness": 1.5}, {"exposure": 0.1}, {"light_rotation": 270}, {"lighting_preset": "icon_studio"}):
        assert mcp.error("mesh_view", bad)["code"] == "invalid_arguments"
    assert sent == []
    view = mcp.ok("mesh_view", {"lighting_preset": "studio_fixed", "wetness": 0.4, "exposure": 1.5,
                                "light_rotation": -90})["view"]
    assert sent[-1]["lighting_preset"] == "studio_fixed" and sent[-1]["light_rotation"] == -90
    assert (view["wetness"], view["exposure"], view["light_rotation"]) == (0.4, 1.5, -90)
    assert view["look_applies"] is True
    reset = mcp.ok("mesh_view", {"reset": "look"})["view"]
    assert (reset["wetness"], reset["exposure"], reset["light_rotation"]) == (0.0, 1.0, 0.0)
    assert reset["lighting_preset"] == "studio_fixed"


def test_export_pac_runs_the_button_and_reports_its_refusal(editor, connect, tmp_path) -> None:  # noqa: F811
    """Export PAC As before the edit is finished: the button's own warning comes back as 'asked'."""

    from PySide6.QtWidgets import QFileDialog

    ui = editor.ui
    ui.standalone_controller = getattr(ui, "standalone_controller", None) or SimpleNamespace(
        active_session_id=editor.host.shadow_session_id, mesh_service=editor.service)
    finished, written = [False], []

    def press() -> None:  # the button's handler, cut down to its refusal and its chooser
        if not finished[0]:
            QMessageBox.warning(None, "Export PAC As…", "Finish Edit Mesh or run Check mesh successfully before "
                                                        "exporting the PAC.")
            return
        target, _filter = QFileDialog.getSaveFileName(None, "Export PAC As…", "mesh.pac", "PAC files (*.pac)")
        written.append(target)

    ui._start_standalone_export_pac_requested = press
    mcp = connect(editor.window)
    assert mcp.error("mesh_export_pac", {"path": str(tmp_path / "x.obj")})["code"] == "invalid_arguments"
    refused = mcp.ok("mesh_export_pac", {"path": str(tmp_path / "x.pac")})
    assert refused["asked"] and "Export PAC As" in refused["asked"][0]["title"], refused
    assert not (tmp_path / "x.pac").exists() and written == []
    finished[0] = True
    started = mcp.ok("mesh_export_pac", {"path": str(tmp_path / "x.pac")})
    assert started["started"] and written == [str(tmp_path / "x.pac")]
