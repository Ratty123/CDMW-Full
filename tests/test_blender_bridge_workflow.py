"""Blender selection, late messages and multiple concurrent CDMW links."""

import importlib
import os
import subprocess
from types import SimpleNamespace

import pytest

from tests.test_blender_bridge_batch_import import (
    _clear_non_core_addon_modules, _install_fake_bpy, _make_ui_scene_state,
)
from tests.blender_bridge_helpers import ADDON_PARENT, blender_executable


class Mesh(dict):
    type = "MESH"

    def __init__(self, link, aid, name="Skirt"):
        super().__init__(cdmw_link_id=link, cdmw_asset_id=aid, cdmw_node_name="Skirt")
        self.name = name
        self.material_slots = ()
        self.data = SimpleNamespace(vertices=[SimpleNamespace(index=0, select=False)], attributes={})
        self.selected = False

    def select_set(self, value):
        self.selected = value


@pytest.fixture
def scene(monkeypatch, tmp_path):
    bpy = _install_fake_bpy(monkeypatch)
    ui = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.ui")
    state = _make_ui_scene_state(ui)
    context = bpy.context
    context.scene.cdmw_bridge = state
    context.mode = "OBJECT"
    link = "CDMW-12345678"
    (tmp_path / link).mkdir()
    hub = ui.session.BridgeSession(tmp_path / link, link)
    hub.state = "connected"
    hub.link_kind = "hub"
    hub.archives_loaded = True
    hub.pulled_assets = {"skirt": {"stem": "Skirt"}, "vest": {"stem": "Vest"}}
    mesh = Mesh(link, "vest", "Skirt.001")
    objects = [mesh]
    context.view_layer.objects.active = mesh
    context.active_object = mesh
    context.selected_objects = [mesh]
    monkeypatch.setattr(ui.blender_io, "tagged_parts",
                        lambda lid=None: [o for o in objects if not lid or o["cdmw_link_id"] == lid])
    monkeypatch.setattr(ui, "_hub", lambda: hub)
    monkeypatch.setattr(ui, "_edit", lambda: None)
    monkeypatch.setattr(ui.session, "get_session", lambda lid: hub if lid == link else None)
    monkeypatch.setattr(hub, "dirty_assets", lambda: [])
    monkeypatch.setattr(hub, "_kitbash_info", lambda *_args: ([], []))
    try:
        yield ui, state, context, hub, objects
    finally:
        ui.session._sessions.clear()
        _clear_non_core_addon_modules()


def test_stale_explicit_export_is_blocked_instead_of_switching_to_active_mesh(scene):
    ui, _, _, hub, _ = scene
    assert hub.detect_export_context(inspect_mesh=False)["asset_id"] == "vest"
    assert hub.detect_export_context("skirt", inspect_mesh=False)["kind"] == "none"
    assert hub.check("edit", asset_id="skirt")["blocked"]
    with pytest.raises(ui.session.SendRefused):
        hub.send_return("edit", asset_id="skirt")
    with pytest.raises(ui.session.SendRefused):
        hub.export_direct("game_file", target_asset_id="skirt")


@pytest.mark.parametrize("op_name", ["CDMW_OT_export_dmm_mod", "CDMW_OT_export_game_file"])
def test_file_menu_uses_active_hub_and_never_reroutes_closed_link(scene, monkeypatch, op_name):
    ui, _, context, hub, _ = scene
    older = SimpleNamespace(link_kind="edit", link_id="Older-12345678")
    monkeypatch.setattr(ui, "_edit", lambda: older)
    exports = []
    monkeypatch.setattr(hub, "export_direct", lambda mode, **kwargs: exports.append((mode, kwargs)))
    op = getattr(ui, op_name)()
    op.target_asset_id = "__auto__"
    op.output_dir = op.filepath = op.mod_title = "result"
    op.link_id = ""
    assert op.execute(context) == {"FINISHED"}
    assert len(exports) == 1
    op.link_id = "Closed-12345678"
    monkeypatch.setattr(ui, "_edit", lambda: None)
    assert op.execute(context) == {"CANCELLED"}
    assert len(exports) == 1


def test_explicit_mesh_beats_an_animation_rig(scene):
    _, _, context, hub, _ = scene
    hub.active_animation = {"asset_id": "clip", "clip_name": "Walk"}
    armature = Mesh(hub.link_id, "clip")
    armature.type = "ARMATURE"
    armature["cdmw_anim_role"] = "animation"
    context.view_layer.objects.active = armature
    context.active_object = armature
    context.selected_objects = [armature]
    assert hub.detect_export_context(inspect_mesh=False)["kind"] == "animation"
    assert hub.detect_export_context("vest", inspect_mesh=False)["asset_id"] == "vest"


def test_auto_target_uses_selection_when_active_object_is_deselected(scene, monkeypatch):
    ui, _, context, hub, objects = scene
    old = Mesh(hub.link_id, "skirt")
    objects.append(old)
    context.view_layer.objects.active = context.active_object = old
    assert hub.active_pulled_asset_id() == "vest"
    assert hub.active_pulled_asset_id(fast_only=True) == "vest"
    older = SimpleNamespace(link_id="Older-12345678", link_kind="edit", closed=False)
    old["cdmw_link_id"] = older.link_id
    monkeypatch.setattr(ui.session, "get_session", lambda lid: hub if lid == hub.link_id else older)
    assert ui._active_target_session(context, older, hub) is hub


def test_pending_search_cannot_import_the_previous_result_and_refresh_follows_path(scene, monkeypatch):
    ui, state, context, hub, _ = scene
    imports = []
    monkeypatch.setattr(hub, "pull_batch", lambda items, **_kw: imports.extend(i["path"] for i in items) or 1)
    hub.search_results = [{"path": "a.pac"}, {"path": "b.pac"}]
    ui._sync_search_results(hub)
    state.search_index = 1
    hub.request_search("mesh", "next")
    op = ui.CDMW_OT_import_asset()
    op.path = op.kind = ""
    assert op.execute(context) == {"CANCELLED"}
    assert ui.CDMW_OT_import_batch().execute(context) == {"CANCELLED"}
    assert ui.CDMW_OT_import_popup().execute(context) == {"FINISHED"}
    assert not imports
    hub.search_pending = False
    hub.search_results = [{"path": "b.pac"}, {"path": "a.pac"}]
    ui._sync_search_results(hub)
    assert op.execute(context) == {"FINISHED"}
    assert imports == ["b.pac"]


def test_cached_or_cleared_preview_rejects_late_replies(scene):
    ui, _, _, hub, _ = scene
    p = ui.previews
    first = p.request_for(hub, "mesh", "a.pac")
    assert p.on_preview_ready(hub, {"request_id": first, "ok": True, "summary": "A"})
    second = p.request_for(hub, "mesh", "b.pac")
    assert p.request_for(hub, "mesh", "a.pac") == 0
    assert not p.on_preview_ready(hub, {"request_id": second, "ok": True, "summary": "B"})
    assert p.state()["summary"] == "A"
    third = p.request_for(hub, "mesh", "c.pac")
    p.request_for(hub, "mesh", "")
    assert not p.on_preview_ready(hub, {"request_id": third, "ok": True, "summary": "C"})
    assert p.state()["status"] == "idle"


def test_select_finding_uses_correct_mesh_and_does_not_guess_vertex_ids(scene):
    ui, _, context, hub, objects = scene
    other = Mesh("Older-12345678", "other")
    objects.insert(0, other)

    class ViewObjects(list):
        active = other

    context.view_layer.objects = ViewObjects(objects)
    op = ui.CDMW_OT_select()
    op.part = "Skirt"
    op.link_id = hub.link_id
    op.target_asset_id = "vest"
    op.elements = "0"
    op.use_vertex_ids = True
    assert op.execute(context) == {"CANCELLED"}
    assert not any(obj.selected for obj in objects)
    op.use_vertex_ids = False
    assert op.execute(context) == {"FINISHED"}
    assert context.view_layer.objects.active is objects[1]
    assert objects[1].selected and not other.selected


def test_findings_show_on_the_piece_they_are_about(scene):
    ui, _, _, hub, _ = scene
    pieces = ui.pieces
    pieces._state.rows = [pieces.Row(hub.link_id, key, key, key.title(), "game") for key in ("vest", "skirt")]
    finding = {"code": "HARD_EDGE", "severity": "block", "part": "Skirt"}
    pieces.remember_for(hub, "vest", {"findings": [finding, {"code": "NOT_RETURNED", "severity": "info"}]})
    vest, skirt = pieces.rows()
    assert pieces.report_for(vest)["issues"] == [finding]
    assert pieces.describe(vest) == ("blocked", 1)
    assert pieces.report_for(skirt) == {} and pieces.describe(skirt) == ("clean", 0)


def test_late_or_duplicate_export_receipts_do_not_replace_latest_result(scene):
    _, _, _, hub, _ = scene
    hub.export_seq = 7
    hub.export_pending = True
    hub._handle({"type": "export_result", "body": {"request_id": 6, "ok": False}})
    assert hub.export_pending and not hub.last_export_result
    hub._handle({"type": "export_result", "body": {"request_id": 7, "ok": True}})
    assert not hub.export_pending and hub.last_export_result["ok"]
    hub._handle({"type": "export_result", "body": {"request_id": 7, "ok": False}})
    assert hub.last_export_result["ok"]


def test_the_chosen_piece_stays_chosen_when_an_earlier_one_is_removed(tmp_path):
    # Blender stores the choice as a position in the list, which another piece can slide into.
    code = """
import sys, bpy
from pathlib import Path
sys.path.insert(0, sys.argv[-2])
from cdmw_blender_bridge import pieces, session, ui
ui.register()
try:
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj)
    link = "CDMW-12345678"
    (Path(sys.argv[-1]) / link).mkdir()
    hub = session.BridgeSession(Path(sys.argv[-1]) / link, link)
    hub.state = "connected"
    for number, name in enumerate("abc"):
        obj = bpy.data.objects.new(name, bpy.data.meshes.new(name))
        obj["cdmw_link_id"], obj["cdmw_asset_id"], obj["cdmw_part_index"] = link, name, 0
        bpy.context.scene.collection.objects.link(obj)
        hub.pulled_assets[name] = {"stem": name, "display_name": name.upper()}
    pieces.refresh(force=True)
    state = pieces.list_state()
    assert [row.label for row in state.rows] == ["A", "B", "C"]
    state.index = 1
    assert pieces.target(bpy.context) == (hub, "b")
    assert [o.name for o in bpy.context.selected_objects] == ["b"], "a click in the list selects the piece"
    bpy.data.objects.remove(bpy.data.objects["a"])
    pieces.refresh(force=True)
    assert pieces.target(bpy.context) == (hub, "b")
    bpy.ops.object.select_all(action="DESELECT")
    bpy.data.objects["c"].select_set(True)
    bpy.context.view_layer.objects.active = bpy.data.objects["c"]
    assert pieces.follow_selection() and pieces.target(bpy.context) == (hub, "c")
    bpy.data.objects.remove(bpy.data.objects["c"])
    pieces.refresh(force=True)
    assert pieces.target(bpy.context) == (hub, "b")
finally:
    ui.unregister()
"""
    run = subprocess.run(
        [blender_executable(), "--background", "--factory-startup", "--python-exit-code", "31",
         "--python-expr", code, "--", str(ADDON_PARENT), str(tmp_path)],
        env={**os.environ, "BLENDER_USER_RESOURCES": str(tmp_path / "profile")},
        capture_output=True, text=True, errors="replace", timeout=70,
    )
    assert run.returncode == 0, (run.stdout + run.stderr)[-1800:]
