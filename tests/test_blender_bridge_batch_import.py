"""Tests for Blender Bridge browse-list multi-select and sequential batch import."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _clear_non_core_addon_modules() -> None:
    for mod in list(sys.modules):
        if mod == "cdmw.blender_addon.cdmw_blender_bridge" or mod.startswith("cdmw.blender_addon.cdmw_blender_bridge."):
            if ".core" not in mod:
                sys.modules.pop(mod, None)


class _FakeCollection(list):
    """Minimal stand-in for Blender's CollectionProperty supporting .add(), .clear(), .remove(idx)."""

    def __init__(self, item_factory):
        super().__init__()
        self._factory = item_factory

    def add(self):
        item = self._factory()
        self.append(item)
        return item

    def remove(self, index: int) -> None:
        del self[index]


def _install_fake_bpy(monkeypatch, *, scene_state=None, objects=None, active_obj=None):
    class _Operator:
        def __init__(self):
            self.reports: list[tuple[set[str], str]] = []

        def report(self, level, message):
            self.reports.append((set(level), str(message)))

    class _ExportHelper:
        pass

    class _ImportHelper:
        pass

    class _PropertyGroup:
        pass

    vl_objs = SimpleNamespace(active=active_obj)
    scene = SimpleNamespace(cdmw_bridge=scene_state)
    fake_bpy = SimpleNamespace(
        context=SimpleNamespace(
            scene=scene,
            view_layer=SimpleNamespace(objects=vl_objs),
            window=SimpleNamespace(width=1920, height=1080),
            region=SimpleNamespace(width=360),
            preferences=SimpleNamespace(
                system=SimpleNamespace(ui_scale=1.0),
                view=SimpleNamespace(ui_scale=1.0),
            ),
        ),
        data=SimpleNamespace(objects=list(objects or ()), collections={}),
        ops=SimpleNamespace(object=SimpleNamespace(mode_set=lambda **_kw: None)),
        props=SimpleNamespace(
            BoolProperty=lambda **_kw: None,
            CollectionProperty=lambda **_kw: None,
            EnumProperty=lambda **_kw: None,
            IntProperty=lambda **_kw: None,
            PointerProperty=lambda **_kw: None,
            StringProperty=lambda **_kw: None,
        ),
        types=SimpleNamespace(
            Panel=_Operator,
            Operator=_Operator,
            PropertyGroup=_PropertyGroup,
            UIList=_Operator,
            Menu=_Operator,
            AddonPreferences=_Operator,
        ),
        utils=SimpleNamespace(previews=SimpleNamespace(new=lambda: {}, remove=lambda _c: None)),
        app=SimpleNamespace(
            translations=SimpleNamespace(),
            background=True,
            version=(5, 1, 1),
            version_string="5.1.1",
            handlers=SimpleNamespace(persistent=lambda fn: fn, depsgraph_update_post=[], load_post=[]),
            timers=SimpleNamespace(is_registered=lambda _fn: True, register=lambda *_a, **_kw: None, unregister=lambda _fn: None),
        ),
    )
    fake_bpy_extras = SimpleNamespace(io_utils=SimpleNamespace(ExportHelper=_ExportHelper, ImportHelper=_ImportHelper))
    fake_mathutils = SimpleNamespace(Matrix=lambda *a: a, Vector=lambda v: v, kdtree=SimpleNamespace(KDTree=object))

    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    monkeypatch.setitem(sys.modules, "bpy.props", fake_bpy.props)
    monkeypatch.setitem(sys.modules, "bmesh", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "bpy_extras", fake_bpy_extras)
    monkeypatch.setitem(sys.modules, "bpy_extras.io_utils", fake_bpy_extras.io_utils)
    monkeypatch.setitem(sys.modules, "mathutils", fake_mathutils)
    _clear_non_core_addon_modules()
    return fake_bpy


def _make_ui_scene_state(ui_mod):
    class _SearchItem:
        def __init__(self):
            self.path = ""
            self.name = ""
            self.display_name = ""
            self.ext = ""
            self.category = ""
            self._selected = False

        @property
        def selected(self) -> bool:
            return self._selected

        @selected.setter
        def selected(self, value: bool) -> None:
            self._selected = bool(value)
            ui_mod._on_search_item_selected_changed(self, ui_mod.bpy.context)

    class _BatchItem:
        def __init__(self):
            self.path = ""
            self.name = ""
            self.display_name = ""
            self.kind = "mesh"

    return SimpleNamespace(
        browse_source="ARCHIVE",
        browse_category="all",
        search_query="",
        hide_lods=True,
        load_textures=False,
        load_skeleton=True,
        load_poses=True,
        rig_display="stick",
        auto_material_preview=True,
        show_preview=False,
        preview_angle="front",
        attach_selected_rig=False,
        search_results=_FakeCollection(_SearchItem),
        search_index=0,
        batch_queue=_FakeCollection(_BatchItem),
        on_existing="keep",
        include_textures=False,
        dmm_mod_title="Mod",
    )


def test_session_pull_batch_serial_queue_dedup_append_and_intervals(tmp_path: Path, monkeypatch) -> None:
    fake_bpy = _install_fake_bpy(monkeypatch)
    addon_session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    monkeypatch.setattr(addon_session, "bpy", fake_bpy)
    try:
        link_root = tmp_path / "ws" / "CDMW-11112222"
        link_root.mkdir(parents=True)
        sess = addon_session.BridgeSession(link_root, "CDMW-11112222")
        sess.state = "connected"
        sess.archives_loaded = True

        sent: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            sess.mailbox,
            "send",
            lambda msg_type, body=None: sent.append((msg_type, dict(body or {}))) or {"type": msg_type, "body": dict(body or {})},
        )
        monkeypatch.setattr(sess, "_load_package", lambda _body: None)

        count = sess.pull_batch(
            [
                {"kind": "mesh", "path": "a/armor_ub.pac", "label": "Upper"},
                {"kind": "mesh", "path": "a/armor_ub.pac", "label": "Upper Dup"},
                {"kind": "mesh", "path": ""},
                {"kind": "character", "path": "c/kliff.app_xml", "label": "Kliff"},
            ],
            options={"load_textures": True},
        )
        assert count == 2
        assert sess.pull_pending is True
        pulls = lambda: [m for m in sent if m[0] == "asset_pull_request"]
        assert len(pulls()) == 1
        assert pulls()[0] == ("asset_pull_request", {"kind": "mesh", "path": "a/armor_ub.pac", "options": {"load_textures": True}})
        assert addon_session.pump_all() == addon_session.ACTIVE_PUMP_INTERVAL

        # Appending while a batch is active increments total and deduplicates against active & queued.
        added = sess.pull_batch(
            [
                {"kind": "mesh", "path": "a/armor_ub.pac", "label": "Already Active"},
                {"kind": "character", "path": "c/kliff.app_xml", "label": "Already Queued"},
                {"kind": "animation", "path": "m/idle.paa", "label": "Idle"},
            ],
            options={"load_textures": False},
        )
        assert added == 1
        st = sess.batch_status()
        assert st == {
            "active": True,
            "stopping": False,
            "total": 3,
            "done": 0,
            "failed": 0,
            "remaining": 3,
            "current_label": "Upper",
            "errors": [],
        }

        # Complete item 1 -> dispatches item 2, stays pull_pending=True.
        sess._handle({"type": "package_ready", "body": {"generation": 1, "files": []}})
        assert sess.pull_pending is True
        assert len(pulls()) == 2
        assert pulls()[1][1]["path"] == "c/kliff.app_xml"
        assert sess.batch_status()["done"] == 1
        assert sess.batch_status()["current_label"] == "Kliff"

        # Complete item 2 -> dispatches item 3.
        sess._handle({"type": "package_ready", "body": {"generation": 2, "files": []}})
        assert sess.pull_pending is True
        assert len(pulls()) == 3
        assert pulls()[2][1]["path"] == "m/idle.paa"

        # Complete item 3 -> finishes batch cleanly.
        sess._handle({"type": "package_ready", "body": {"generation": 3, "files": []}})
        assert sess.pull_pending is False
        assert sess.batch_status()["active"] is False
        assert sess.batch_status()["done"] == 3
        assert sess.batch_status()["remaining"] == 0
        assert addon_session.pump_all() == addon_session.IDLE_PUMP_INTERVAL
    finally:
        addon_session._sessions.clear()
        _clear_non_core_addon_modules()


def test_session_pull_batch_error_resilience_cancel_and_reset(tmp_path: Path, monkeypatch) -> None:
    fake_bpy = _install_fake_bpy(monkeypatch)
    addon_session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    monkeypatch.setattr(addon_session, "bpy", fake_bpy)
    try:
        link_root = tmp_path / "ws" / "CDMW-33334444"
        link_root.mkdir(parents=True)
        sess = addon_session.BridgeSession(link_root, "CDMW-33334444")
        sess.state = "connected"
        sess.archives_loaded = True

        sent: list[str] = []
        monkeypatch.setattr(
            sess.mailbox,
            "send",
            lambda msg_type, body=None: sent.append(str((body or {}).get("path", ""))) or {"type": msg_type, "body": dict(body or {})},
        )
        loaded_gens: list[int] = []

        def _fake_load(body):
            if body.get("error"):
                sess.last_error = str(body["error"])
                return
            loaded_gens.append(int(body["generation"]))

        monkeypatch.setattr(sess, "_load_package", _fake_load)

        # 1) Refusal on item 2 of 3 records error and continues to item 3.
        sess.pull_batch([
            {"kind": "mesh", "path": "a/one.pac", "label": "One"},
            {"kind": "mesh", "path": "a/two.pac", "label": "Two"},
            {"kind": "mesh", "path": "a/three.pac", "label": "Three"},
        ])
        sess._handle({"type": "package_ready", "body": {"generation": 1, "files": []}})
        sess._handle({"type": "package_ready", "body": {"generation": 2, "files": [], "error": "Missing asset"}})
        assert sess.pull_pending is True
        assert sent == ["a/one.pac", "a/two.pac", "a/three.pac"]
        assert sess.batch_failed == 1
        assert sess.batch_errors == ["Two: Missing asset"]

        sess._handle({"type": "package_ready", "body": {"generation": 3, "files": []}})
        assert sess.pull_pending is False
        assert loaded_gens == [1, 3]
        assert sess.batch_done == 3
        assert sess.batch_failed == 1
        assert sess.last_error == "1 of 3 could not be added. Two: Missing asset"

        # 2) Stop drops unstarted items and ignores the answer that is still on its way.
        sent.clear()
        sess.pull_batch([
            {"kind": "mesh", "path": "b/one.pac", "label": "B1"},
            {"kind": "mesh", "path": "b/two.pac", "label": "B2"},
            {"kind": "mesh", "path": "b/three.pac", "label": "B3"},
        ])
        dropped = sess.cancel_batch_pull()
        assert dropped == 3
        assert sess.pull_pending is True
        assert sess.batch_status()["active"] is False
        assert sess.batch_status()["stopping"] is True
        assert sess.cancel_batch_pull() == 0
        sess._handle({"type": "package_ready", "body": {"generation": 4, "files": []}})
        assert sess.pull_pending is False
        assert loaded_gens == [1, 3]
        assert sent == ["b/one.pac"]

        # 2b) A piece asked for while the stopped one is still out there waits its turn, then loads.
        sent.clear()
        sess.pull_batch([{"kind": "mesh", "path": "b/four.pac", "label": "B4"}])
        sess.cancel_batch_pull()
        sess.pull_batch([{"kind": "mesh", "path": "b/five.pac", "label": "B5"}])
        assert sent == ["b/four.pac"]
        sess._handle({"type": "package_ready", "body": {"generation": 5, "files": []}})
        assert sent == ["b/four.pac", "b/five.pac"]
        sess._handle({"type": "package_ready", "body": {"generation": 6, "files": []}})
        assert loaded_gens == [1, 3, 6]
        assert sess.last_error == ""

        # 2c) What failed can be asked for again, and the details can be copied.
        sent.clear()
        sess.pull_batch([{"kind": "mesh", "path": "b/six.pac", "label": "B6"}])
        sess._handle({"type": "package_ready", "body": {"generation": 7, "files": [], "error": "Broken file"}})
        assert sess.last_error == "Broken file"
        assert "mesh: b/six.pac" in sess.error_details() and "Broken file" in sess.error_details()
        assert sess.retry_failed() == 1
        assert sess.last_error == "" and sent == ["b/six.pac", "b/six.pac"]
        sess._handle({"type": "package_ready", "body": {"generation": 8, "files": []}})
        assert loaded_gens[-1] == 8 and sess.failed_pulls == []

        # 3) reset_scene_state clears batch queue & counters.
        sess.pull_batch([
            {"kind": "mesh", "path": "c/one.pac"},
            {"kind": "mesh", "path": "c/two.pac"},
        ])
        sess.reset_scene_state()
        assert sess._pull_queue == []
        assert sess._active_pull is None
        assert sess.pull_pending is False
        assert sess.batch_total == 0
        assert sess.batch_done == 0
        assert sess.batch_failed == 0
        assert sess.batch_errors == []
        assert sess.batch_target_armature == ""
    finally:
        addon_session._sessions.clear()
        _clear_non_core_addon_modules()


def test_single_local_and_rig_imports_wait_for_the_batch(tmp_path: Path, monkeypatch) -> None:
    _install_fake_bpy(monkeypatch)
    addon_session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    try:
        sess = addon_session.BridgeSession(tmp_path, "CDMW-11112222")
        sent = []

        def send(kind, body):
            sent.append((kind, body))
            return {"type": kind, "body": body}

        monkeypatch.setattr(sess.mailbox, "send", send)
        monkeypatch.setattr(sess, "_load_package", lambda body: None)
        sess.pull_batch([{"path": "one.pac"}, {"path": "two.pac"}])
        sess.request_local_import("local.pac", options={"load_textures": True})
        sess.pull_rig("Kliff")
        sess.pull_asset("animation", "idle.paa")
        assert len(sent) == 1
        for done in range(1, 6):
            sess._handle({"type": "package_ready", "body": {"generation": done, "files": []}})
            assert sess.batch_status()["remaining"] == 5 - done
            assert len(sent) == min(done + 1, 5)
        assert sent == [
            ("asset_pull_request", {"kind": "mesh", "path": "one.pac"}),
            ("asset_pull_request", {"kind": "mesh", "path": "two.pac"}),
            ("local_import_request", {"path": "local.pac", "options": {"load_textures": True}}),
            ("rig_pull_request", {"target": "Kliff"}),
            ("asset_pull_request", {"kind": "animation", "path": "idle.paa"}),
        ]
    finally:
        addon_session._sessions.clear()
        _clear_non_core_addon_modules()


def test_session_batch_preserves_target_armature_across_items(tmp_path: Path, monkeypatch) -> None:
    class _FakeObj:
        def __init__(self, name: str, obj_type: str):
            self.name = name
            self.type = obj_type
            self._props: dict[str, object] = {}

        def get(self, key, default=None):
            return self._props.get(key, default)

        def keys(self):
            return list(self._props.keys())

        def __getitem__(self, key):
            return self._props[key]

        def __setitem__(self, key, value):
            self._props[key] = value

    arm = _FakeObj("Kliff_Rig", "ARMATURE")
    mesh1 = _FakeObj("Part1", "MESH")
    mesh2 = _FakeObj("Part2", "MESH")

    other_rig = _FakeObj("Other_Rig", "ARMATURE")
    fake_bpy = _install_fake_bpy(monkeypatch, objects=[arm, other_rig, mesh1, mesh2], active_obj=arm)
    addon_session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    monkeypatch.setattr(addon_session, "bpy", fake_bpy)
    monkeypatch.setattr(addon_session.blender_io, "bpy", fake_bpy)
    monkeypatch.setattr(addon_session.blender_io, "option_report", lambda: {"import": {}, "export": {}, "missing": []})
    try:
        link_root = tmp_path / "ws" / "CDMW-55556666"
        link_root.mkdir(parents=True)
        sess = addon_session.BridgeSession(link_root, "CDMW-55556666")
        sess.state = "connected"

        monkeypatch.setattr(sess.mailbox, "send", lambda msg_type, body=None: {"type": msg_type, "body": dict(body or {})})
        attached_to: list[object] = []

        def _fake_resolve(root, ref):
            p = Path(root) / ref["path"]
            p.parent.mkdir(parents=True, exist_ok=True)
            if ref["role"] == "package":
                return p
            return p

        monkeypatch.setattr(addon_session.protocol, "resolve_payload", _fake_resolve)
        monkeypatch.setattr(addon_session.blender_io, "tagged_parts", lambda _lid: [])
        monkeypatch.setattr(addon_session.blender_io, "load_asset", lambda _g, _p, asset, **_kw: [mesh1 if asset["asset_id"] == "a1" else mesh2])
        monkeypatch.setattr(addon_session.blender_io, "attach_meshes_to_armature", lambda objs, target: attached_to.append((list(objs), target)) or len(objs))
        monkeypatch.setattr(sess, "_fingerprints", lambda **_kw: {"a1": "1"})

        import json
        for gen, aid in ((1, "a1"), (2, "a2")):
            pkg_file = link_root / f"pkg_{gen}.json"
            pkg_file.write_text(json.dumps({
                "generation": gen,
                "kind": "pulled_mesh",
                "append": True,
                "attach_selected_rig": True,
                "source_path": f"{aid}.pac",
                "assets": [{"asset_id": aid, "stem": aid}],
                "parts": [],
            }), encoding="utf-8")

        sess.pull_batch([
            {"kind": "mesh", "path": "a1.pac", "label": "A1"},
            {"kind": "mesh", "path": "a2.pac", "label": "A2"},
            {"kind": "mesh", "path": "a3.pac", "label": "A3"},
        ])
        assert sess.batch_target_armature == "Kliff_Rig"

        # Simulate glTF import leaving active object on mesh1 after first item.
        def _fake_load_asset_switches_active(_g, _p, asset, **_kw):
            obj = mesh1 if asset["asset_id"] == "a1" else mesh2
            fake_bpy.context.view_layer.objects.active = obj
            return [obj]

        monkeypatch.setattr(addon_session.blender_io, "load_asset", _fake_load_asset_switches_active)

        sess._handle({
            "type": "package_ready",
            "body": {
                "generation": 1,
                "files": [
                    {"role": "package", "path": "pkg_1.json"},
                    {"role": "asset", "asset_id": "a1", "path": "a1.glb"},
                ],
            },
        })
        # Active armature was restored after attach_meshes_to_armature.
        assert fake_bpy.context.view_layer.objects.active is arm
        # Picking another rig meanwhile must not retarget the pieces still on their way.
        fake_bpy.context.view_layer.objects.active = other_rig
        sess._handle({
            "type": "package_ready",
            "body": {
                "generation": 2,
                "files": [
                    {"role": "package", "path": "pkg_2.json"},
                    {"role": "asset", "asset_id": "a2", "path": "a2.glb"},
                ],
            },
        })
        assert attached_to == [([mesh1], arm), ([mesh2], arm)]
        # Stopping drops the third piece even though CDMW is already working on it.
        assert sess.cancel_batch_pull() == 1
        sess._handle({
            "type": "package_ready",
            "body": {
                "generation": 3,
                "files": [
                    {"role": "package", "path": "pkg_1.json"},
                    {"role": "asset", "asset_id": "a1", "path": "a1.glb"},
                ],
            },
        })
        assert attached_to == [([mesh1], arm), ([mesh2], arm)]
        assert sess.batch_target_armature == ""
    finally:
        addon_session._sessions.clear()
        _clear_non_core_addon_modules()


@pytest.mark.parametrize("fail_write", [False, True])
def test_hub_and_session_batch_roundtrip_with_failed_item(tmp_path: Path, monkeypatch, fail_write) -> None:
    from cdmw.services.blender_bridge import hub as hub_module
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from tests.test_blender_bridge_bodies import FakeIndex, _archive, _body_pac

    # The middle item either cannot be resolved or fails during packaging.
    bodies, base_idx = _archive(tmp_path)
    p1 = "character/model/1_pc/1_phm/armor/cd_phm_ub_0001.pac"
    p2 = "character/model/1_pc/1_phm/armor/cd_phm_lb_0001.pac"
    files = dict(base_idx.files)
    files[p1] = _body_pac()
    files[p2] = _body_pac()
    middle = "character/model/1_pc/1_phm/armor/missing.pac"
    if fail_write:
        files[middle] = _body_pac()
        write_package = hub_module.write_package

        def fail_second_package(root, private, generation, *args, **kwargs):
            if generation == 2:
                raise OSError("Could not write GLB")
            return write_package(root, private, generation, *args, **kwargs)

        monkeypatch.setattr(hub_module, "write_package", fail_second_package)
    idx = FakeIndex(files)
    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    bodies2 = ArchiveBodies(index=idx, read_entry=lambda entry: idx.files[entry.path])
    catalog = ArchiveMeshCatalog(bodies2)

    hub = BlenderBridgeHub(
        tmp_path / "ws",
        resolve_body=bodies2.resolve,
        list_targets=bodies2.targets,
        catalog=catalog,
        alive=lambda pid: True,
    )
    fake_bpy = _install_fake_bpy(monkeypatch)
    addon_session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    monkeypatch.setattr(addon_session, "bpy", fake_bpy)
    monkeypatch.setattr(addon_session.blender_io, "bpy", fake_bpy)
    monkeypatch.setattr(addon_session.blender_io, "option_report", lambda: {"import": {}, "export": {}, "missing": []})
    try:
        sess = addon_session.BridgeSession(hub.link.root, hub.link.link_id)
        sess.hello()
        hub.poll()
        sess.pump()
        assert sess.archives_loaded is True

        loaded_packages: list[str] = []

        def _record_load_asset(glb_path, package, asset, **_kw):
            assert Path(glb_path).is_file()
            loaded_packages.append(str(package.get("source_path") or ""))
            return []

        monkeypatch.setattr(addon_session.blender_io, "tagged_parts", lambda _lid: [])
        monkeypatch.setattr(addon_session.blender_io, "load_asset", _record_load_asset)
        monkeypatch.setattr(addon_session.blender_io, "load_reference", lambda _p: [])
        monkeypatch.setattr(sess, "_fingerprints", lambda **_kw: {})

        sess.pull_batch([
            {"kind": "mesh", "path": p1, "label": "UB"},
            {"kind": "mesh", "path": middle, "label": "Missing"},
            {"kind": "mesh", "path": p2, "label": "LB"},
        ])
        for _ in range(12):
            hub.poll()
            sess.pump()
            if not sess.pull_pending:
                break

        assert sess.pull_pending is False
        assert loaded_packages == [p1, p2]
        assert sess.batch_done == 3
        assert sess.batch_failed == 1
        assert len(sess.batch_errors) == 1 and "Missing" in sess.batch_errors[0]
        if fail_write:
            assert "Could not write GLB" in sess.batch_errors[0]
        assert set(hub.pulled_assets) == set(sess.pulled_assets)
        assert len(hub.pulled_assets) == 2
    finally:
        addon_session._sessions.clear()
        hub.close()
        _clear_non_core_addon_modules()


def test_ui_multiselect_persistence_and_batch_operators(tmp_path: Path, monkeypatch) -> None:
    fake_bpy = _install_fake_bpy(monkeypatch)
    ui_mod = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.ui")
    addon_session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    addon_previews = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.previews")
    monkeypatch.setattr(ui_mod, "bpy", fake_bpy)
    monkeypatch.setattr(addon_session, "bpy", fake_bpy)
    monkeypatch.setattr(addon_previews, "request_for", lambda *_a, **_kw: 0)

    state = _make_ui_scene_state(ui_mod)
    fake_bpy.context.scene.cdmw_bridge = state
    ui_mod.remember_workspace(tmp_path / "ws")

    batch_calls: list[tuple[list[dict], dict]] = []
    single_calls: list[tuple[str, str, dict]] = []
    cancel_calls: list[int] = []
    fake_hub = SimpleNamespace(
        link_id="CDMW-12345678",
        link_kind="hub",
        state="connected",
        archives_loaded=True,
        search_results=[
            {"path": "a/ub.pac", "name": "ub.pac", "display_name": "Upper", "ext": ".pac", "category": "Outfits"},
            {"path": "a/lb.pac", "name": "lb.pac", "display_name": "Lower", "ext": ".pac", "category": "Outfits"},
        ],
        pull_pending=False,
        pull_batch=lambda items, *, options=None: batch_calls.append((list(items), dict(options or {}))) or len(items),
        pull_asset=lambda kind, path, *, options=None: single_calls.append((kind, path, dict(options or {}))),
        cancel_batch_pull=lambda: cancel_calls.append(1) or 2,
    )
    monkeypatch.setattr(ui_mod, "_hub", lambda: fake_hub)

    try:
        # 1) Sync first search -> toggle item 0 -> persists in batch_queue across search refresh.
        ui_mod._sync_search_results(fake_hub)
        assert len(state.search_results) == 2
        state.search_results[0].selected = True
        assert [b.path for b in state.batch_queue] == ["a/ub.pac"]

        # New search replaces results, does not carry a/ub.pac, keeps it in batch_queue.
        fake_hub.search_results = [
            {"path": "w/sword.pac", "name": "sword.pac", "display_name": "Sword", "ext": ".pac", "category": "Weapons"},
        ]
        ui_mod._sync_search_results(fake_hub)
        assert state.search_results[0].selected is False
        assert [b.path for b in state.batch_queue] == ["a/ub.pac"]
        state.search_results[0].selected = True
        assert [b.path for b in state.batch_queue] == ["a/ub.pac", "w/sword.pac"]

        # Bookmarks / Favorites sync re-checks queued paths without resetting queue.
        monkeypatch.setattr(
            addon_session,
            "load_bookmarks",
            lambda _root: {
                "favorites": [
                    {"path": "a/ub.pac", "name": "Upper", "kind": "mesh"},
                    {"path": "h/hair.pac", "name": "Hair", "kind": "mesh"},
                ],
                "recents": [],
            },
        )
        ui_mod._populate_list_from_bookmarks(state, "FAVORITES")
        assert [r.selected for r in state.search_results] == [True, False]

        # 2) CDMW_OT_batch_select ALL / NONE / CLEAR
        op_sel = ui_mod.CDMW_OT_batch_select()
        op_sel.action = "ALL"
        assert op_sel.execute(fake_bpy.context) == {"FINISHED"}
        assert [r.selected for r in state.search_results] == [True, True]
        assert [b.path for b in state.batch_queue] == ["a/ub.pac", "w/sword.pac", "h/hair.pac"]

        op_sel.action = "NONE"
        assert op_sel.execute(fake_bpy.context) == {"FINISHED"}
        assert [r.selected for r in state.search_results] == [False, False]
        assert [b.path for b in state.batch_queue] == ["w/sword.pac"]

        op_sel.action = "ALL"
        op_sel.execute(fake_bpy.context)
        op_sel.action = "CLEAR"
        assert op_sel.execute(fake_bpy.context) == {"FINISHED"}
        assert len(state.batch_queue) == 0
        assert [r.selected for r in state.search_results] == [False, False]

        # 3) CDMW_OT_import_batch pulls queued items and clears selection.
        state.search_results[0].selected = True
        state.search_results[1].selected = True
        op_batch = ui_mod.CDMW_OT_import_batch()
        assert op_batch.execute(fake_bpy.context) == {"FINISHED"}
        assert len(batch_calls) == 1
        assert [i["path"] for i in batch_calls[0][0]] == ["a/ub.pac", "h/hair.pac"]
        assert len(state.batch_queue) == 0
        assert [r.selected for r in state.search_results] == [False, False]

        # 4) Closing the window still brings along what was ticked.
        state.search_results[1].selected = True
        op_popup = ui_mod.CDMW_OT_import_popup()
        assert op_popup.execute(fake_bpy.context) == {"FINISHED"}
        assert len(batch_calls) == 2
        assert [i["path"] for i in batch_calls[1][0]] == ["h/hair.pac"]

        # "Done" only closes the window when nothing is ticked.
        state.search_index = 0
        assert op_popup.execute(fake_bpy.context) == {"FINISHED"}
        assert len(batch_calls) == 2 and single_calls == []

        # "Add to Scene" takes the highlighted one then, and asks about a piece that is already there.
        assert op_batch.execute(fake_bpy.context) == {"FINISHED"}
        assert [i["path"] for i in batch_calls[2][0]] == ["a/ub.pac"]
        assert "on_existing" not in batch_calls[2][1]
        monkeypatch.setattr(ui_mod, "_scene_sources", lambda: {"a/ub.pac"})
        state.on_existing = "copy"
        assert op_batch.execute(fake_bpy.context) == {"FINISHED"}
        assert batch_calls[3][1]["on_existing"] == "copy"

        # 5) CDMW_OT_cancel_batch calls hub.cancel_batch_pull().
        op_cancel = ui_mod.CDMW_OT_cancel_batch()
        assert op_cancel.execute(fake_bpy.context) == {"FINISHED"}
        assert cancel_calls == [1]
    finally:
        addon_session._sessions.clear()
        _clear_non_core_addon_modules()


def test_ui_cdmw_folder_preference_fallback_resolves_bridge_and_exe(tmp_path: Path, monkeypatch) -> None:
    fake_bpy = _install_fake_bpy(monkeypatch)
    ui_mod = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.ui")
    addon_session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    monkeypatch.setattr(ui_mod, "bpy", fake_bpy)
    monkeypatch.setattr(addon_session, "bpy", fake_bpy)

    cdmw_dir = tmp_path / "CDMW_App"
    ws_dir = cdmw_dir / "workspace"
    bridge_dir = ws_dir / "blender_bridge"
    bridge_dir.mkdir(parents=True)
    exe_file = cdmw_dir / "CDMW.exe"
    exe_file.write_bytes(b"")

    prefs = SimpleNamespace(cdmw_folder="")
    monkeypatch.setattr(ui_mod, "addon_preferences", lambda: prefs)
    monkeypatch.setattr(ui_mod, "_home_payload", lambda: {})
    monkeypatch.setattr(ui_mod, "_workspace", None)

    try:
        assert ui_mod.bridge_root() is None
        assert ui_mod.cdmw_launch_config() is None
        assert ui_mod.daemon_launch_config() is None

        # (a) Pointing at CDMW root folder containing workspace/blender_bridge and CDMW.exe.
        prefs.cdmw_folder = str(cdmw_dir)
        assert ui_mod.bridge_root() == bridge_dir
        assert ui_mod.cdmw_launch_config() == ([str(exe_file)], str(cdmw_dir))
        assert ui_mod.daemon_launch_config() == ([str(exe_file), "--bridge-daemon"], str(cdmw_dir))

        # (b) Pointing at workspace folder directly.
        prefs.cdmw_folder = str(ws_dir)
        assert ui_mod.bridge_root() == bridge_dir
        assert ui_mod.cdmw_launch_config() == ([str(exe_file)], str(cdmw_dir))

        # (c) Pointing at workspace/blender_bridge directly.
        prefs.cdmw_folder = str(bridge_dir)
        assert ui_mod.bridge_root() == bridge_dir
        assert ui_mod.cdmw_launch_config() == ([str(exe_file)], str(cdmw_dir))
        assert ui_mod.daemon_launch_config() == ([str(exe_file), "--bridge-daemon"], str(cdmw_dir))
    finally:
        addon_session._sessions.clear()
        _clear_non_core_addon_modules()
