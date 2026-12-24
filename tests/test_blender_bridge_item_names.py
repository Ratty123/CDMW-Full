"""Focused tests for CDMW item display names, Blender Outliner/shading/status fixes, and staged add-on reload."""

from __future__ import annotations

import importlib
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest


def _write_item_catalog(workspace: Path, payload: dict, *, gen_id: str = "gen1") -> Path:
    gen_dir = workspace / "cache" / "index" / "c2" / "root1" / "g" / gen_id
    gen_dir.mkdir(parents=True, exist_ok=True)
    catalog_path = gen_dir / "item-catalog-v9-ABC.json"
    catalog_path.write_text(json.dumps(payload), encoding="utf-8")
    current_json = workspace / "cache" / "index" / "c2" / "root1" / "current.json"
    current_json.write_text(json.dumps({"generation_id": gen_id}), encoding="utf-8")
    return catalog_path


def test_format_concise_item_name_and_piece_disambiguation():
    from cdmw.services.blender_bridge.item_names import (
        disambiguate_piece_labels,
        format_concise_item_name,
        piece_slot_hint,
    )

    assert format_concise_item_name("") == ""
    assert format_concise_item_name("Balton Longsword") == "Balton Longsword"
    assert format_concise_item_name("A / B / A") == "A / B"
    assert format_concise_item_name("Amanas Chain Mail / Amantia Chain Mail / Antuka Chain Mail") == "Amanas Chain Mail (+2)"
    long_two = "A Very Long First Sword Name Here / Another Very Long Second Sword Name Here"
    assert format_concise_item_name(long_two).endswith(" (+1)")

    assert piece_slot_hint("cd_m0001_00_de_phm_ub_32013") == "Upper"
    assert piece_slot_hint("cd_m0001_00_de_phm_lb_32013") == "Lower"
    assert piece_slot_hint("cd_m0001_00_de_phm_cloak_32013") == "Cloak"

    labels = disambiguate_piece_labels(
        ["cd_m0001_00_de_phm_ub_32013", "cd_m0001_00_de_phm_lb_32013", "cd_cloak_0001"],
        ["Amanas Chain Mail (+2)", "Amanas Chain Mail (+2)", "Crimson Cloak"],
    )
    assert labels == [
        "Amanas Chain Mail (+2) · Upper",
        "Amanas Chain Mail (+2) · Lower",
        "Crimson Cloak",
    ]


def test_item_display_name_resolver_reads_catalog_prioritizes_exact_and_merges_live_names(tmp_path):
    from cdmw.services.blender_bridge.item_names import ItemDisplayNameResolver

    ws = tmp_path / "ws"
    _write_item_catalog(
        ws,
        {
            "schema_version": 9,
            "exact_names": {
                "cd_m0001_00_de_phm_ub_32013": "Amanas Chain Mail / Amantia Chain Mail / Antuka Chain Mail",
                "cd_phm_01_sword_0001": "Balton Longsword",
            },
            "related_names": {
                "cd_m0001_00_de_phm_ub_32013": "Should Not Override Exact",
                "cd_phm_01_axe_0005": "Delonde Axe",
            },
            "items": [
                {
                    "item_id": 240018,
                    "display_name": "Balton Longsword",
                    "localized_names": ["Balton Longsword", "Grande épée de Balton", "발튼 양손검"],
                    "model_stems": ["cd_phm_01_sword_0001"],
                    "pac_files": ["cd_phm_01_sword_0001.pac"],
                },
                {
                    "item_id": 999,
                    "display_name": "Item Only Name",
                    "localized_names": ["Item Only Name"],
                    "model_stems": ["cd_item_only_01"],
                    "pac_files": ["cd_item_only_01.pac"],
                },
            ],
        },
    )

    live_override: dict[str, str] = {}
    resolver = ItemDisplayNameResolver(ws, extra_names=lambda: live_override)
    assert resolver.display_name_for("character/model/cd_m0001_00_de_phm_ub_32013.pac") == "Amanas Chain Mail (+2)"
    assert resolver.display_name_for("cd_phm_01_sword_0001") == "Balton Longsword"
    assert resolver.display_name_for("cd_phm_01_axe_0005") == "Delonde Axe"
    assert resolver.display_name_for("cd_item_only_01.pac") == "Item Only Name"

    aliases = resolver.search_alias_for("cd_phm_01_sword_0001")
    assert "Grande épée de Balton" in aliases and "발튼 양손검" in aliases

    live_override["cd_phm_01_sword_0001"] = "Custom Live Sword"
    assert resolver.display_name_for("cd_phm_01_sword_0001") == "Custom Live Sword"

    # Updating current.json to a new generation refreshes cached data automatically.
    _write_item_catalog(
        ws,
        {"exact_names": {"cd_phm_01_axe_0005": "Refreshed Axe"}, "related_names": {}, "items": []},
        gen_id="gen2",
    )
    assert resolver.display_name_for("cd_phm_01_axe_0005") == "Refreshed Axe"


def test_catalog_search_and_pull_use_item_names_and_unicode_tokens(tmp_path):
    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.item_names import ItemDisplayNameResolver
    from tests.test_mesh_interchange_authoring import authored_mesh

    ws = tmp_path / "ws"
    _write_item_catalog(
        ws,
        {
            "exact_names": {
                "cd_phm_01_sword_0001": "Balton Longsword",
                "cd_m0001_00_de_phm_ub_32013": "Amanas Chain Mail / Amantia Chain Mail / Antuka Chain Mail",
            },
            "related_names": {},
            "items": [
                {
                    "item_id": 1,
                    "display_name": "Balton Longsword",
                    "localized_names": ["Grande épée de Balton", "발튼 양손검"],
                    "model_stems": ["cd_phm_01_sword_0001"],
                    "pac_files": ["cd_phm_01_sword_0001.pac"],
                }
            ],
        },
    )
    entries = {
        "character/model/1_pc/1_phm/weapon/cd_phm_01_sword_0001.pac": SimpleNamespace(
            path="character/model/1_pc/1_phm/weapon/cd_phm_01_sword_0001.pac", size=128
        ),
        "character/model/2_mon/armor/cd_m0001_00_de_phm_ub_32013.pac": SimpleNamespace(
            path="character/model/2_mon/armor/cd_m0001_00_de_phm_ub_32013.pac", size=256
        ),
    }

    class FakeIndex:
        by_path = {k: [v] for k, v in entries.items()}

        def active_entry(self, p):
            return entries.get(p)

    bodies = ArchiveBodies(index=FakeIndex(), read_entry=lambda _e: b"pac")
    resolver = ItemDisplayNameResolver(ws)
    catalog = ArchiveMeshCatalog(bodies, name_resolver=resolver)

    res_en = catalog.search_meshes("Balton Longsword")
    assert [r["stem"] for r in res_en["results"]] == ["cd_phm_01_sword_0001"]
    assert res_en["results"][0]["display_name"] == "Balton Longsword"

    res_ko = catalog.search_meshes("발튼")
    assert [r["stem"] for r in res_ko["results"]] == ["cd_phm_01_sword_0001"]

    res_fr = catalog.search_meshes("épée")
    assert [r["stem"] for r in res_fr["results"]] == ["cd_phm_01_sword_0001"]

    res_armor = catalog.search_meshes("Antuka")
    assert [r["stem"] for r in res_armor["results"]] == ["cd_m0001_00_de_phm_ub_32013"]
    assert res_armor["results"][0]["display_name"] == "Amanas Chain Mail (+2)"

    # Verify _build_mesh_bridge_payload embeds display_name onto PreparedAsset and parts
    mesh = authored_mesh(tmp_path / "src")
    from cdmw.services import mesh_service

    orig_load = mesh_service.MeshService.load_mesh_bytes
    mesh_service.MeshService.load_mesh_bytes = lambda self, _b, _p, **_kw: mesh
    try:
        payload = catalog.resolve_mesh_for_bridge(
            "character/model/1_pc/1_phm/weapon/cd_phm_01_sword_0001.pac",
            work_dir=tmp_path / "work",
            options={"load_textures": False, "load_skeleton": False},
        )
    finally:
        mesh_service.MeshService.load_mesh_bytes = orig_load

    assert payload["display_name"] == "Balton Longsword"
    assert payload["prepared"].display_name == "Balton Longsword"
    assert payload["prepared"].parts[0]["piece_display_name"] == "Balton Longsword"


def test_daemon_wires_item_display_name_resolver(tmp_path, monkeypatch):
    from cdmw.services.blender_bridge import daemon

    ws = tmp_path / "ws"
    _write_item_catalog(
        ws,
        {"exact_names": {"cd_phm_01_sword_0001": "Balton Longsword"}, "related_names": {}, "items": []},
    )
    captured = {}
    orig_catalog = daemon.ArchiveMeshCatalog

    def capture_catalog(*args, **kwargs):
        inst = orig_catalog(*args, **kwargs)
        captured["catalog"] = inst
        return inst

    monkeypatch.setattr(daemon, "ArchiveMeshCatalog", capture_catalog)
    monkeypatch.setattr(daemon, "read_saved_paths", lambda: (None, None))
    rc = daemon.run_bridge_daemon(workspace=ws, max_polls=1, poll_interval=0.0, idle_seconds=0.0)
    assert rc == 0
    assert captured["catalog"]._resolve_display_name("character/model/cd_phm_01_sword_0001.pac") == "Balton Longsword"


def _make_fake_bpy():
    collections_list = []

    class FakeCollection:
        def __init__(self, name: str):
            self.name = name
            self.objects = _ObjectLinkList(self)
            self.children = _CollectionChildren(self)
            self.hide_select = False

    class _ObjectLinkList(list):
        def __init__(self, owner):
            super().__init__()
            self._owner = owner

        def link(self, obj):
            if obj not in self:
                self.append(obj)
            if self._owner not in obj.users_collection:
                obj.users_collection.append(self._owner)

        def unlink(self, obj):
            if obj in self:
                self.remove(obj)
            if self._owner in obj.users_collection:
                obj.users_collection.remove(self._owner)

    class _CollectionChildren(dict):
        def __init__(self, owner):
            super().__init__()
            self._owner = owner

        def link(self, child):
            self[child.name] = child

    class _CollectionsAPI:
        def get(self, name):
            return next((c for c in collections_list if c.name == name), None)

        def new(self, name):
            col = FakeCollection(name)
            collections_list.append(col)
            return col

        def remove(self, col):
            if col in collections_list:
                collections_list.remove(col)

        def __iter__(self):
            return iter(list(collections_list))

    scene_col = FakeCollection("Scene Collection")
    objects_list = []
    created_on_import = []

    class _ObjectsAPI:
        def __iter__(self):
            return iter(list(objects_list))

        def remove(self, obj, do_unlink=True):
            if obj in objects_list:
                objects_list.remove(obj)

    class _Polygons(list):
        def foreach_get(self, *_a):
            pass

        def foreach_set(self, *_a):
            pass

    class FakeMeshData:
        has_custom_normals = False

        def __init__(self, name: str):
            self.name = name
            self.vertices = []
            self.loops = []
            self.uv_layers = []
            self.polygons = _Polygons()
            self._attrs = {}

        def update(self):
            pass

        def keys(self):
            return self._attrs.keys()

        def get(self, k, d=None):
            return self._attrs.get(k, d)

        def __getitem__(self, k):
            return self._attrs[k]

        def __setitem__(self, k, v):
            self._attrs[k] = v

    class FakeObject:
        def __init__(self, name: str, obj_type: str = "MESH", mesh_name: str = ""):
            self.name = name
            self.type = obj_type
            self.data = FakeMeshData(mesh_name or name) if obj_type == "MESH" else None
            self.users_collection = []
            self.material_slots = []
            self.modifiers = []
            self.matrix_world = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
            self._props = {}

        def keys(self):
            return self._props.keys()

        def get(self, k, d=None):
            return self._props.get(k, d)

        def __getitem__(self, k):
            return self._props[k]

        def __setitem__(self, k, v):
            self._props[k] = v

    def fake_import_gltf(**_kw):
        for obj in created_on_import:
            objects_list.append(obj)
            scene_col.objects.link(obj)
        return {"FINISHED"}

    fake_bpy = SimpleNamespace(
        app=SimpleNamespace(background=False, version=(5, 1, 1), translations=SimpleNamespace()),
        context=SimpleNamespace(
            scene=SimpleNamespace(collection=scene_col),
            window_manager=None,
        ),
        data=SimpleNamespace(
            collections=_CollectionsAPI(),
            objects=_ObjectsAPI(),
            screens=[],
            window_managers=[],
        ),
        ops=SimpleNamespace(
            import_scene=SimpleNamespace(
                gltf=SimpleNamespace(
                    __call__=fake_import_gltf,
                    get_rna_type=lambda: SimpleNamespace(properties=[]),
                )
            ),
            export_scene=SimpleNamespace(
                gltf=SimpleNamespace(
                    get_rna_type=lambda: SimpleNamespace(properties=[]),
                )
            ),
            object=SimpleNamespace(mode_set=lambda **_kw: None),
        ),
        props=SimpleNamespace(),
        types=SimpleNamespace(Panel=object, Operator=object, PropertyGroup=object, UIList=object, Menu=object, AddonPreferences=object),
        utils=SimpleNamespace(),
    )
    # Give ops.import_scene.gltf callable behavior via a tiny class
    class _ImportOp:
        def __call__(self, **kw):
            return fake_import_gltf(**kw)

        def get_rna_type(self):
            return SimpleNamespace(properties=[])

    fake_bpy.ops.import_scene.gltf = _ImportOp()
    return fake_bpy, FakeObject, created_on_import, collections_list


def test_blender_io_set_viewport_shading_updates_all_screens_even_without_context_wm(monkeypatch):
    fake_bpy, _FakeObject, _created, _cols = _make_fake_bpy()
    s_layout = SimpleNamespace(type="SOLID")
    s_modeling = SimpleNamespace(type="SOLID")
    s_rendered = SimpleNamespace(type="RENDERED")
    fake_bpy.data.screens = [
        SimpleNamespace(areas=[SimpleNamespace(type="VIEW_3D", spaces=[SimpleNamespace(type="VIEW_3D", shading=s_layout)])]),
        SimpleNamespace(areas=[SimpleNamespace(type="VIEW_3D", spaces=[SimpleNamespace(type="VIEW_3D", shading=s_modeling)])]),
        SimpleNamespace(areas=[SimpleNamespace(type="VIEW_3D", spaces=[SimpleNamespace(type="VIEW_3D", shading=s_rendered)])]),
    ]
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    sys.modules.pop("cdmw.blender_addon.cdmw_blender_bridge.blender_io", None)
    blender_io = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.blender_io")

    assert blender_io.set_viewport_shading("MATERIAL") is True
    assert s_layout.type == "MATERIAL"
    assert s_modeling.type == "MATERIAL"
    assert s_rendered.type == "RENDERED"


def test_blender_io_load_asset_uses_display_names_disambiguates_pieces_and_removes_empty_parent(monkeypatch):
    fake_bpy, FakeObject, created_on_import, collections_list = _make_fake_bpy()
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    sys.modules.pop("cdmw.blender_addon.cdmw_blender_bridge.blender_io", None)
    blender_io = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.blender_io")
    monkeypatch.setattr(blender_io, "require_features", lambda: None)

    obj0 = FakeObject("Part0")
    obj0["cdmw_asset_id"] = "asset"
    obj0["cdmw_part_index"] = 0
    obj1 = FakeObject("Part1")
    obj1["cdmw_asset_id"] = "asset"
    obj1["cdmw_part_index"] = 1
    created_on_import.extend([obj0, obj1])

    package = {
        "parts": [
            {
                "asset_id": "asset",
                "part_index": 0,
                "piece": "piece0",
                "piece_stem": "cd_m0001_00_de_phm_ub_32013",
                "piece_display_name": "Amanas Chain Mail (+2)",
                "node": "Part0",
                "mesh": "Part0",
                "normal_space": "opengl",
            },
            {
                "asset_id": "asset",
                "part_index": 1,
                "piece": "piece1",
                "piece_stem": "cd_m0001_00_de_phm_lb_32013",
                "piece_display_name": "Amanas Chain Mail (+2)",
                "node": "Part1",
                "mesh": "Part1",
                "normal_space": "opengl",
            },
        ]
    }
    asset = {"asset_id": "asset", "stem": "cd_m0001_00_de_phm_ub_32013.pac", "display_name": "Amanas Chain Mail (+2)"}
    loaded = blender_io.load_asset("dummy.glb", package, asset, link_id="link1", generation=1)
    assert len(loaded) == 2

    col_names = [c.name for c in collections_list]
    assert "CDMW/Amanas Chain Mail (+2)" not in col_names  # empty parent removed
    assert "CDMW/Amanas Chain Mail (+2) · Upper" in col_names
    assert "CDMW/Amanas Chain Mail (+2) · Lower" in col_names
    assert obj0["cdmw_piece"] == "piece0"
    assert obj1["cdmw_piece"] == "piece1"
    assert obj0["cdmw_display_name"] == "Amanas Chain Mail (+2)"


def test_session_report_status_ignores_spurious_depsgraph_noise_and_prefers_display_name(monkeypatch):
    fake_bpy, _FakeObject, _created, _cols = _make_fake_bpy()
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    sys.modules.pop("cdmw.blender_addon.cdmw_blender_bridge.session", None)
    addon_session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")

    sent = []
    sess = object.__new__(addon_session.BridgeSession)
    sess.state = "connected"
    sess.sync = "in_sync"
    sess.link_id = "l1"
    sess.link_kind = "hub"
    sess.package = {}
    sess.active_animation = None
    sess.pulled_assets = {
        "a1": {"asset_id": "a1", "stem": "cd_phm_01_sword_0001", "display_name": "Balton Longsword", "source_path": "p"}
    }
    sess._last_status = 0.0
    sess._last_dirty = False
    sess.touched = {"piece0"}
    sess.mailbox = SimpleNamespace(send=lambda kind, body: sent.append((kind, body)))

    # 1. Spurious depsgraph touch with identical fingerprints stays in_sync and sends nothing.
    sess.dirty_assets = lambda: []
    sess._report_status()
    assert sess.touched == set()
    assert sess.sync == "in_sync"
    assert sent == []

    # 2. Real edit transitions to edited_in_blender and sends verified dirty_assets.
    sess._last_status = 0.0
    sess.touched = {"piece0"}
    sess.dirty_assets = lambda: ["piece0"]
    sess._report_status()
    assert sess.sync == "edited_in_blender"
    assert sent == [("status", {"dirty": True, "sync": "edited_in_blender", "dirty_assets": ["piece0"]})]

    # 3. Display names preferred in send_target_choices and detect_export_context.
    choices = sess.send_target_choices()
    assert choices[1][1] == "Balton Longsword"
    monkeypatch.setattr(
        addon_session.blender_io,
        "tagged_parts",
        lambda _lid: [SimpleNamespace(name="Part0", get=lambda k, d="": {"cdmw_asset_id": "a1"}.get(k, d))],
    )
    ctx = sess.detect_export_context("a1", inspect_mesh=False)
    assert ctx["label"] == "Balton Longsword"


def test_launch_reloads_staged_addon_when_py_digest_differs(tmp_path, monkeypatch):
    from cdmw.services.blender_bridge import launcher

    staged_parent = tmp_path / "staged"
    staged_addon = launcher.stage_addon(staged_parent)

    stale_dir = tmp_path / "stale" / "cdmw_blender_bridge"
    stale_dir.mkdir(parents=True)
    (stale_dir / "__init__.py").write_text("ADDON_VERSION = '3.0.0'\n", encoding="utf-8")

    unregistered = []
    stale_mod = types.ModuleType("bl_ext.user_default.cdmw_blender_bridge")
    stale_mod.__file__ = str(stale_dir / "__init__.py")
    stale_mod.ADDON_VERSION = launcher.addon_version()
    stale_mod.unregister = lambda: unregistered.append(True)

    fake_bpy, *_ = _make_fake_bpy()
    for name in ("CDMW_PT_bridge", "CDMW_PT_import", "CDMW_PT_rig", "CDMW_PT_export", "CDMW_OT_import_popup"):
        setattr(fake_bpy.types, name, object)
    for mod_name in list(sys.modules):
        if (
            mod_name == "cdmw_blender_bridge"
            or mod_name.startswith("cdmw_blender_bridge.")
            or mod_name.endswith(".cdmw_blender_bridge")
            or ".cdmw_blender_bridge." in mod_name
        ):
            monkeypatch.delitem(sys.modules, mod_name, raising=False)
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    monkeypatch.setitem(sys.modules, "bl_ext.user_default.cdmw_blender_bridge", stale_mod)

    launch_spec = importlib.util.spec_from_file_location("test_staged_launch", str(staged_addon / "launch.py"))
    launch_mod = importlib.util.module_from_spec(launch_spec)
    assert launch_spec and launch_spec.loader
    launch_spec.loader.exec_module(launch_mod)

    # Verify _addon_py_digest differs and _bridge_module unregisters the stale copy and loads the staged one.
    assert launch_mod._addon_py_digest(stale_dir) != launch_mod._addon_py_digest(staged_addon)
    res = launch_mod._bridge_module()
    assert Path(res.__file__).resolve() == (staged_addon / "__init__.py").resolve()
    assert unregistered == [True]


def test_remote_finder_warmup_records_item_display_names_for_flow(tmp_path):
    from cdmw.domain.archives.item_catalogue import ItemCatalogRow, ItemCatalogSearchResult
    from cdmw.ui.archive_browser.remote_finder_warmup import RemoteItemFinderWarmupController
    from cdmw.ui.mesh_editor.blender_bridge_flow import _display_names_from_window

    fake_service = SimpleNamespace(
        result_ready=SimpleNamespace(connect=lambda *_a: None),
        request_failed=SimpleNamespace(connect=lambda *_a: None),
        request_cancelled=SimpleNamespace(connect=lambda *_a: None),
    )
    ctrl = RemoteItemFinderWarmupController(fake_service, None)
    row = ItemCatalogRow(
        item_id=10,
        internal_name="Balton_Sword",
        display_name="Balton Longsword",
        category="Weapon",
        group="Sword",
        category_evidence="table",
        pac_files=("cd_phm_01_sword_0001.pac",),
        model_stems=("cd_phm_01_sword_0001",),
        icon_paths=(),
        localized_names=(),
        variant_count=1,
        evidence="exact",
    )
    ctrl._publish_initial_search(
        ItemCatalogSearchResult(
            session_id="s1",
            total_matches=1,
            page_start=0,
            page_size=72,
            items=(row,),
            categories=(),
        )
    )
    win = SimpleNamespace(
        archive=SimpleNamespace(
            archive_item_display_names={},
            archive_item_finder_warmup_controller=ctrl,
        )
    )
    names = _display_names_from_window(win)
    assert names["cd_phm_01_sword_0001"] == "Balton Longsword"
    assert names["cd_phm_01_sword_0001.pac"] == "Balton Longsword"
    ctrl.invalidate()
    assert ctrl.item_display_names_snapshot() == {}


def test_large_catalog_search_with_live_extra_names_is_constant_callback_and_fast(tmp_path):
    import time
    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.item_names import ItemDisplayNameResolver

    ws = tmp_path / "ws"
    _write_item_catalog(
        ws,
        {"exact_names": {"cd_phm_00_ub_0001": "Catalog Armor"}, "related_names": {}, "items": []},
    )
    entries = {
        f"character/model/1_pc/1_phm/armor/cd_phm_{i:05d}.pac": SimpleNamespace(
            path=f"character/model/1_pc/1_phm/armor/cd_phm_{i:05d}.pac", size=64
        )
        for i in range(10000)
    }

    class FakeIndex:
        by_path = {k: [v] for k, v in entries.items()}

        def active_entry(self, p):
            return entries.get(p)

    calls = {"extra": 0}
    live_override = {"cd_phm_09999": "Crimson Edge Blade"}

    def extra_names():
        calls["extra"] += 1
        return live_override

    resolver = ItemDisplayNameResolver(ws, extra_names=extra_names)
    catalog = ArchiveMeshCatalog(ArchiveBodies(index=FakeIndex(), read_entry=lambda _e: b""), name_resolver=resolver)

    start = time.monotonic()
    res = catalog.search_meshes("Crimson Edge Blade", hide_lods=True, limit=20)
    elapsed = time.monotonic() - start
    assert elapsed < 1.0
    assert calls["extra"] <= 2
    assert [r["stem"] for r in res["results"]] == ["cd_phm_09999"]
    assert res["results"][0]["display_name"] == "Crimson Edge Blade"

    # Empty query over 10k rows also stays O(1) on extra_names and fast.
    calls["extra"] = 0
    res_all = catalog.search_meshes("", hide_lods=True, limit=40)
    assert res_all["total"] == 10000 and len(res_all["results"]) == 40
    assert calls["extra"] <= 2


def test_hub_persists_pulled_index_across_daemon_to_gui_restart(tmp_path):
    from cdmw.blender_addon.cdmw_blender_bridge.core import protocol
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from tests.blender_bridge_helpers import FakeBlender
    from tests.test_mesh_interchange_authoring import authored_mesh

    ws = tmp_path / "ws"
    mesh = authored_mesh(tmp_path / "src")

    class FakeCatalog:
        def status(self):
            return {"archives_loaded": True, "archive_entries": 1}

        def resolve_mesh_for_bridge(self, path, *, work_dir, options=None):
            from cdmw.modding.mesh_glb_interchange import export_glb
            from cdmw.services.blender_bridge.package import prepare_asset_glb

            export_dir = Path(work_dir) / "pulled" / "sword-123456"
            exported = export_glb(mesh, export_dir, name="sword-123456")
            return {
                "asset_id": "sword-123456",
                "stem": "cd_phm_02_sword_0014",
                "display_name": "Vessel of Dark Pursuit",
                "source_path": path,
                "prepared": prepare_asset_glb(Path(exported[0]).read_bytes(), asset_id="sword-123456", stem="cd_phm_02_sword_0014", part_facts=[{}], display_name="Vessel of Dark Pursuit"),
                "sidecar": Path(exported[1]),
                "poses": None,
            }

    daemon_hub = BlenderBridgeHub(ws, catalog=FakeCatalog(), gui_running=False)
    peer = FakeBlender(daemon_hub.link.root, daemon_hub.link.link_id)
    peer.hello()
    daemon_hub.poll()
    peer.mailbox.send("asset_pull_request", {"kind": "mesh", "path": "character/model/cd_phm_02_sword_0014.pac"})
    daemon_hub.poll()
    msgs = peer.receive()
    status_msg = next(m for m in msgs if m["type"] == "hub_status")
    assert status_msg["body"]["gui_running"] is False
    assert (ws / "blender_bridge_private" / "pulled_index.json").is_file()
    daemon_hub.close()

    gui_hub = BlenderBridgeHub(ws, catalog=FakeCatalog(), gui_running=True)
    try:
        assert "sword-123456" in gui_hub.pulled_assets
        gui_peer = FakeBlender(gui_hub.link.root, gui_hub.link.link_id)
        gui_peer.hello()
        gui_hub.poll()
        gui_msgs = gui_peer.receive()
        assert next(m for m in gui_msgs if m["type"] == "hub_status")["body"]["gui_running"] is True

        # Re-send the asset pulled during the daemon session using package generation 1
        ret_dir = gui_peer.root / "returns" / "ret01"
        ret_dir.mkdir(parents=True)
        pkg_glb = daemon_hub.link.root / "packages" / "0001" / "sword-123456.glb"
        ret_glb = ret_dir / "sword-123456.glb"
        ret_glb.write_bytes(pkg_glb.read_bytes())
        gui_peer.mailbox.send(
            "return_ready",
            {
                "route": "edit",
                "generation": 1,
                "include_textures": False,
                "asset_id": "sword-123456",
                "source_path": "character/model/cd_phm_02_sword_0014.pac",
                "files": [protocol.file_ref(gui_peer.root, ret_glb, role="asset", asset_id="sword-123456")],
            },
        )
        events = gui_hub.poll()
        assert any(ev.get("kind") == "hub_mesh_return_ready" for ev in events)
    finally:
        gui_hub.close()


def test_session_adopts_orphaned_hub_assets_and_flushes_queued_gui_send(tmp_path, monkeypatch):
    from cdmw.blender_addon.cdmw_blender_bridge.core import mailbox, protocol

    fake_bpy, FakeObject, _created, _cols = _make_fake_bpy()
    fake_bpy.app.version_string = "5.1.1"
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    for mod in list(sys.modules):
        if mod == "cdmw.blender_addon.cdmw_blender_bridge" or mod.startswith("cdmw.blender_addon.cdmw_blender_bridge."):
            if ".core" not in mod:
                sys.modules.pop(mod, None)
    session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    blender_io = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.blender_io")
    try:
        monkeypatch.setattr(session.blender_io, "option_report", lambda: {"missing": []})
        monkeypatch.setattr(session.blender_io, "export_parts", lambda parts, target: target.parent.mkdir(parents=True, exist_ok=True) or target.write_bytes(b"glb"))

        # Simulate an orphaned object left over from a prior CDMW daemon hub
        obj = FakeObject("Blade")
        obj["cdmw_link_id"] = "CDMW-00000001"
        obj["cdmw_asset_id"] = "sword-123456"
        obj["cdmw_part_index"] = 0
        obj["cdmw_source_path"] = "character/model/cd_phm_02_sword_0014.pac"
        obj["cdmw_display_name"] = "Vessel of Dark Pursuit"
        obj["cdmw_generation"] = 4
        fake_bpy.data.objects = [obj]
        monkeypatch.setattr(session.blender_io, "tagged_parts", lambda link_id=None: [obj] if link_id in {None, obj.get("cdmw_link_id")} else [])

        link_dir = tmp_path / "CDMW-00000002"
        mb_to_blender = mailbox.Mailbox(link_dir, "CDMW-00000002", outbox=protocol.TO_BLENDER, inbox=protocol.TO_CDMW)
        sess = session.open_link(link_dir, "CDMW-00000002")
        sess.package = {"generation": 4, "assets": [{"asset_id": "sword-123456", "stem": "cd_phm_02_sword_0014"}], "parts": [{"asset_id": "sword-123456", "part_index": 0}]}
        monkeypatch.setattr(sess, "check", lambda route="edit", asset_id=None: {"blocked": False, "blocking_codes": [], "findings": []})

        session.queue_send_when_gui_ready("edit", include_textures=False, asset_id="sword-123456")
        mb_to_blender.send("hub_status", {"archives_loaded": True, "archive_entries": 10, "gui_running": True})
        handled = sess.pump()
        assert "hub_status" in handled
        assert not sess.last_error, f"sess.last_error={sess.last_error!r} sync={sess.sync!r}"
        assert obj["cdmw_link_id"] == "CDMW-00000002"
        assert "sword-123456" in sess.pulled_assets
        assert sess.pulled_assets["sword-123456"]["generation"] == 4
        sent_returns = [m for m in mb_to_blender.receive() if m["type"] == "return_ready"]
        assert len(sent_returns) == 1
        assert sent_returns[0]["body"]["asset_id"] == "sword-123456"
        assert sent_returns[0]["body"]["source_path"] == "character/model/cd_phm_02_sword_0014.pac"
        assert sent_returns[0]["body"]["generation"] == 4
    finally:
        session._sessions.clear()
        session._last_hub_state.clear()
        session._pending_gui_send = None
        for mod in (
            "cdmw.blender_addon.cdmw_blender_bridge.blender_io",
            "cdmw.blender_addon.cdmw_blender_bridge.session",
        ):
            sys.modules.pop(mod, None)


def test_ui_active_target_session_prefers_selected_hub_object_over_older_edit(monkeypatch):
    fake_bpy, FakeObject, _created, _cols = _make_fake_bpy()
    fake_bpy.types = SimpleNamespace(
        AddonPreferences=type("AddonPreferences", (), {}),
        PropertyGroup=type("PropertyGroup", (), {}),
        UIList=type("UIList", (), {}),
        Menu=type("Menu", (), {}),
        Operator=type("Operator", (), {}),
        Panel=type("Panel", (), {}),
    )
    fake_bpy.props = SimpleNamespace(
        BoolProperty=lambda **_k: None,
        CollectionProperty=lambda **_k: None,
        EnumProperty=lambda **_k: None,
        IntProperty=lambda **_k: None,
        PointerProperty=lambda **_k: None,
        StringProperty=lambda **_k: None,
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    monkeypatch.setitem(sys.modules, "bpy.props", fake_bpy.props)
    monkeypatch.setitem(sys.modules, "bpy.utils", fake_bpy.utils)
    monkeypatch.setitem(sys.modules, "bmesh", SimpleNamespace())
    class _Mat:
        def __init__(self, *_a, **_k):
            pass

        def __matmul__(self, _other):
            return self

        def inverted(self):
            return self

    monkeypatch.setitem(
        sys.modules,
        "mathutils",
        SimpleNamespace(
            Matrix=_Mat,
            Vector=_Mat,
            kdtree=SimpleNamespace(KDTree=_Mat),
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "bpy_extras",
        SimpleNamespace(io_utils=SimpleNamespace(ExportHelper=type("ExportHelper", (), {}), ImportHelper=type("ImportHelper", (), {}))),
    )
    monkeypatch.setitem(
        sys.modules,
        "bpy_extras.io_utils",
        SimpleNamespace(ExportHelper=type("ExportHelper", (), {}), ImportHelper=type("ImportHelper", (), {})),
    )
    for mod in (
        "cdmw.blender_addon.cdmw_blender_bridge.autofix",
        "cdmw.blender_addon.cdmw_blender_bridge.blender_io",
        "cdmw.blender_addon.cdmw_blender_bridge.poses",
        "cdmw.blender_addon.cdmw_blender_bridge.previews",
        "cdmw.blender_addon.cdmw_blender_bridge.rig_tools",
        "cdmw.blender_addon.cdmw_blender_bridge.session",
        "cdmw.blender_addon.cdmw_blender_bridge.ui",
    ):
        sys.modules.pop(mod, None)
    session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    ui = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.ui")
    try:
        edit_sess = SimpleNamespace(link_id="armor-11111111", closed=False, goodbye=lambda *_a, **_k: None)
        hub_sess = SimpleNamespace(link_id="CDMW-22222222", closed=False, pulled_assets={"sword": {}}, active_animation={}, goodbye=lambda *_a, **_k: None)
        monkeypatch.setattr(session, "_sessions", {"armor-11111111": edit_sess, "CDMW-22222222": hub_sess})
        monkeypatch.setattr(ui.blender_io, "tagged_parts", lambda lid: [SimpleNamespace()] if lid == "armor-11111111" else [])
        monkeypatch.setattr(ui.blender_io, "user_models", lambda _lid: [])

        hub_obj = FakeObject("Vessel of Dark Pursuit")
        hub_obj["cdmw_link_id"] = "CDMW-22222222"
        ctx_hub = SimpleNamespace(active_object=hub_obj, selected_objects=[hub_obj])
        assert ui._active_target_session(ctx_hub, edit_sess, hub_sess) is hub_sess

        edit_obj = FakeObject("Armor")
        edit_obj["cdmw_link_id"] = "armor-11111111"
        ctx_edit = SimpleNamespace(active_object=edit_obj, selected_objects=[edit_obj])
        assert ui._active_target_session(ctx_edit, edit_sess, hub_sess) is edit_sess

        # No active selection falls back to active edit session
        ctx_none = SimpleNamespace(active_object=None, selected_objects=[])
        assert ui._active_target_session(ctx_none, edit_sess, hub_sess) is edit_sess

        # ui.register() / unregister() manages session.on_load_post on bpy.app.handlers.load_post
        fake_bpy.app.handlers = SimpleNamespace(
            depsgraph_update_post=[], load_post=[], undo_post=[], redo_post=[], persistent=lambda fn: fn,
        )
        fake_bpy.app.timers = SimpleNamespace(is_registered=lambda _fn: False, register=lambda *_a, **_k: None, unregister=lambda *_a: None)
        fake_bpy.utils.register_class = lambda _c: None
        fake_bpy.utils.unregister_class = lambda _c: None
        fake_bpy.types.Scene = SimpleNamespace()
        fake_bpy.types.WindowManager = SimpleNamespace()
        fake_bpy.types.TOPBAR_MT_file_import = SimpleNamespace(append=lambda _f: None, remove=lambda _f: None)
        fake_bpy.types.TOPBAR_MT_file_export = SimpleNamespace(append=lambda _f: None, remove=lambda _f: None)
        ui.register()
        assert session.on_load_post in fake_bpy.app.handlers.load_post
        assert fake_bpy.app.handlers.undo_post == [session.on_undo] == fake_bpy.app.handlers.redo_post
        ui.unregister()
        assert not fake_bpy.app.handlers.undo_post and not fake_bpy.app.handlers.redo_post
        assert session.on_load_post not in fake_bpy.app.handlers.load_post
    finally:
        for mod in (
            "cdmw.blender_addon.cdmw_blender_bridge.autofix",
            "cdmw.blender_addon.cdmw_blender_bridge.blender_io",
            "cdmw.blender_addon.cdmw_blender_bridge.poses",
            "cdmw.blender_addon.cdmw_blender_bridge.previews",
            "cdmw.blender_addon.cdmw_blender_bridge.rig_tools",
            "cdmw.blender_addon.cdmw_blender_bridge.session",
            "cdmw.blender_addon.cdmw_blender_bridge.ui",
        ):
            sys.modules.pop(mod, None)


def test_on_load_post_and_pump_adopt_orphans_recover_disk_package_and_user_models(tmp_path, monkeypatch):
    from cdmw.blender_addon.cdmw_blender_bridge.core import mailbox, protocol

    fake_bpy, FakeObject, _created, _cols = _make_fake_bpy()
    fake_bpy.app.version_string = "5.1.1"
    fake_bpy.app.handlers = SimpleNamespace(
        depsgraph_update_post=[],
        load_post=[],
        persistent=lambda fn: fn,
    )
    fake_bpy.app.timers = SimpleNamespace(is_registered=lambda _fn: True, register=lambda *_a, **_k: None, unregister=lambda *_a: None)

    class _ViewLayerObjs:
        def __init__(self):
            self.active = None
            self.names: set[str] = set()

        def __contains__(self, name):
            return name in self.names

    view_objs = _ViewLayerObjs()
    fake_bpy.context.view_layer = SimpleNamespace(objects=view_objs)
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    for mod in list(sys.modules):
        if mod == "cdmw.blender_addon.cdmw_blender_bridge" or mod.startswith("cdmw.blender_addon.cdmw_blender_bridge."):
            if ".core" not in mod:
                sys.modules.pop(mod, None)
    session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    blender_io = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.blender_io")
    try:
        monkeypatch.setattr(session.blender_io, "option_report", lambda: {"missing": []})

        # Prior hub package.json on disk for generation 3
        old_pkg_dir = tmp_path / "CDMW-00000001" / "packages" / "0003"
        old_pkg_dir.mkdir(parents=True)
        (old_pkg_dir / "package.json").write_text(
            json.dumps({
                "generation": 3,
                "assets": [{"asset_id": "sword-123456", "stem": "cd_phm_02_sword_0014", "display_name": "Recovered Sword"}],
                "parts": [{"asset_id": "sword-123456", "part_index": 0, "name": "Blade", "mesh": "Blade"}],
            }),
            encoding="utf-8",
        )

        # Dead edit link on disk WITH package.json source_path
        edit_pkg_dir = tmp_path / "armor-dead0001" / "packages" / "0002"
        edit_pkg_dir.mkdir(parents=True)
        (edit_pkg_dir / "package.json").write_text(
            json.dumps({
                "generation": 2,
                "source_path": "character/model/cd_phm_02_sword_0014.pac",
                "assets": [{"asset_id": "asset", "stem": "cd_phm_02_sword_0014"}],
                "parts": [{"asset_id": "asset", "part_index": 0, "name": "Blade", "mesh": "Blade"}],
            }),
            encoding="utf-8",
        )

        link_dir = tmp_path / "CDMW-00000002"
        sess = session.open_link(link_dir, "CDMW-00000002")
        sess.state = "connected"
        # Populate stale state from an earlier scene (including a deleted asset)
        sess.pulled_assets["deleted-9999"] = {"asset_id": "deleted-9999", "stem": "gone", "source_path": "gone.pac"}
        sess.package = {"generation": 9, "assets": [{"asset_id": "deleted-9999"}], "parts": []}
        sess.baseline = {"deleted-9999": "abc"}
        sess.touched = {"deleted-9999"}

        reopened_hub_obj = FakeObject("Sword_Blade")
        reopened_hub_obj.type = "MESH"
        reopened_hub_obj["cdmw_link_id"] = "CDMW-00000001"
        reopened_hub_obj["cdmw_asset_id"] = "sword-123456"
        reopened_hub_obj["cdmw_part_index"] = 0
        reopened_hub_obj["cdmw_generation"] = 3
        reopened_hub_obj["cdmw_source_path"] = "character/model/cd_phm_02_sword_0014.pac"

        dead_edit_with_src = FakeObject("Edit_Sword_With_Src")
        dead_edit_with_src.type = "MESH"
        dead_edit_with_src["cdmw_link_id"] = "armor-dead0001"
        dead_edit_with_src["cdmw_asset_id"] = "asset"
        dead_edit_with_src["cdmw_part_index"] = 0
        dead_edit_with_src["cdmw_generation"] = 2

        dead_edit_no_src = FakeObject("Legacy_Edit_No_Src")
        dead_edit_no_src.type = "MESH"
        dead_edit_no_src["cdmw_link_id"] = "legacy-dead0002"
        dead_edit_no_src["cdmw_asset_id"] = "asset"
        dead_edit_no_src["cdmw_part_index"] = 0
        dead_edit_no_src["cdmw_generation"] = 1

        manual_glb = FakeObject("Manual_GLB_Import")
        manual_glb.type = "MESH"
        manual_glb["cdmw_part_index"] = 0

        ref_obj = FakeObject("Ref_Body")
        ref_obj.type = "MESH"
        ref_obj["cdmw_reference"] = True

        fake_bpy.data.objects = [reopened_hub_obj, dead_edit_with_src, dead_edit_no_src, manual_glb, ref_obj]
        for o in fake_bpy.data.objects:
            o.select_get = lambda: False
            o.data = SimpleNamespace(
                name=f"{o.name}_Mesh",
                vertices=[],
                polygons=[],
                loops=[],
                uv_layers=[],
                corner_normals=[],
                materials=[],
            )
            o.vertex_groups = []
            o.modifiers = []
            o.matrix_world = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
            fake_bpy.context.scene.collection.objects.link(o)
            view_objs.names.add(o.name)

        # Simulate File > Open while already connected
        session.on_load_post()

        assert "deleted-9999" not in sess.pulled_assets
        assert reopened_hub_obj["cdmw_link_id"] == "CDMW-00000002"
        assert "sword-123456" in sess.pulled_assets
        assert any(str(p.get("asset_id")) == "sword-123456" for p in sess.package["parts"])

        # Dead edit link with source_path recovered from package.json was adopted and remapped from "asset" -> link id
        assert dead_edit_with_src["cdmw_link_id"] == "CDMW-00000002"
        assert dead_edit_with_src["cdmw_asset_id"] == "armor-dead0001"
        assert dead_edit_with_src["cdmw_source_path"] == "character/model/cd_phm_02_sword_0014.pac"
        assert any(str(p.get("asset_id")) == "armor-dead0001" for p in sess.package["parts"])

        # Legacy dead edit link without source_path and manual GLB remain unlinked for Create New Item
        assert dead_edit_no_src["cdmw_link_id"] == "legacy-dead0002"
        models = blender_io.user_models(sess.link_id)
        assert dead_edit_no_src in models
        assert manual_glb in models
        assert reopened_hub_obj not in models
        assert dead_edit_with_src not in models
        assert ref_obj not in models

        # Appended orphan appears later and is adopted on pump()
        appended = FakeObject("Appended_Shield")
        appended.type = "MESH"
        appended.select_get = lambda: False
        appended.data = SimpleNamespace(
            name="Appended_Shield_Mesh",
            vertices=[],
            polygons=[],
            loops=[],
            uv_layers=[],
            corner_normals=[],
            materials=[],
        )
        appended.vertex_groups = []
        appended.modifiers = []
        appended.matrix_world = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
        appended["cdmw_link_id"] = "CDMW-00000003"
        appended["cdmw_asset_id"] = "shield-654321"
        appended["cdmw_part_index"] = 0
        appended["cdmw_source_path"] = "weapon/shield.pac"
        fake_bpy.data.objects.append(appended)
        view_objs.names.add(appended.name)
        sess.pump()
        assert appended["cdmw_link_id"] == "CDMW-00000002"
        assert "shield-654321" in sess.pulled_assets

        # Deleted entry in pulled_assets never shadows live tagged objects in active_pulled_asset_id/send_target_choices
        sess.pulled_assets = {"deleted-gone": {"asset_id": "deleted-gone", "stem": "gone"}, **sess.pulled_assets}
        chosen_aid = sess.active_pulled_asset_id()
        assert chosen_aid != "deleted-gone"
        assert chosen_aid in {"sword-123456", "armor-dead0001", "shield-654321"}
        choice_ids = [cid for cid, _lbl, _desc in sess.send_target_choices()]
        assert "deleted-gone" not in choice_ids
        assert "sword-123456" in choice_ids
    finally:
        session._sessions.clear()
        session._last_hub_state.clear()
        session._pending_gui_send = None
        for mod in (
            "cdmw.blender_addon.cdmw_blender_bridge.blender_io",
            "cdmw.blender_addon.cdmw_blender_bridge.session",
        ):
            sys.modules.pop(mod, None)


def test_adopted_asset_without_package_meta_uses_replacement_checks_and_auto_direct_export(tmp_path, monkeypatch):
    from cdmw.blender_addon.cdmw_blender_bridge.core import mailbox, protocol

    fake_bpy, FakeObject, _created, _cols = _make_fake_bpy()
    fake_bpy.app.version_string = "5.1.1"
    fake_bpy.context.mode = "OBJECT"
    fake_bpy.context.view_layer = SimpleNamespace(objects=SimpleNamespace(active=None))
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    for mod in list(sys.modules):
        if mod == "cdmw.blender_addon.cdmw_blender_bridge" or mod.startswith("cdmw.blender_addon.cdmw_blender_bridge."):
            if ".core" not in mod:
                sys.modules.pop(mod, None)
    session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    try:
        monkeypatch.setattr(session.blender_io, "option_report", lambda: {"missing": []})
        monkeypatch.setattr(
            session.blender_io,
            "snapshot",
            lambda obj: {
                "object": obj.name,
                "asset_id": str(obj.get("cdmw_asset_id", "")),
                "part_index": int(obj.get("cdmw_part_index", -1)),
                "positions": [(0.0, 0.0, 0.0)],
                "faces": [[0, 0, 0]],
                "vertex_ids": None,
                "corner_normals": [(0.0, 1.0, 0.0)],
                "corner_uvs": [(0.0, 0.0)],
                "weights": [[]],
                "modifiers": [],
                "transform_changed": False,
                "shape_keys": [],
                "unreturned": [],
                "vertex_count": 1,
            },
        )
        monkeypatch.setattr(session.blender_io, "extra_objects", lambda _lid: [])
        monkeypatch.setattr(
            session.blender_io,
            "export_parts",
            lambda _parts, target: target.parent.mkdir(parents=True, exist_ok=True) or target.write_bytes(b"glb-bytes"),
        )

        obj = FakeObject("Sword")
        obj.type = "MESH"
        obj.select_get = lambda: False
        obj.data = SimpleNamespace(
            name="SwordMesh",
            vertices=[],
            polygons=[],
            loops=[],
            uv_layers=[],
            corner_normals=[],
            materials=[],
        )
        obj.vertex_groups = []
        obj.modifiers = []
        obj.matrix_world = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
        obj.find_armature = lambda: None
        obj["cdmw_link_id"] = "CDMW-00000001"
        obj["cdmw_asset_id"] = "sword-orphan"
        obj["cdmw_part_index"] = 0
        obj["cdmw_source_path"] = "character/model/cd_phm_02_sword_0014.pac"
        obj["cdmw_node_name"] = "Sword"
        obj["cdmw_mesh_name"] = "SwordMesh"
        fake_bpy.data.objects = [obj]

        link_dir = tmp_path / "CDMW-00000002"
        mb_to_blender = mailbox.Mailbox(link_dir, "CDMW-00000002", outbox=protocol.TO_BLENDER, inbox=protocol.TO_CDMW)
        sess = session.open_link(link_dir, "CDMW-00000002")
        sess.state = "connected"
        assert sess._adopt_orphaned_hub_assets() is True
        assert sess.package == {}

        # Real replacement check passes without false PART_DUPLICATED even with empty self.package.
        rep = sess.check("replacement")
        assert rep["blocked"] is False
        assert not any(f["code"] == "PART_DUPLICATED" for f in rep["findings"])

        ctx = sess.detect_export_context(inspect_mesh=True)
        assert ctx["kind"] == "mesh_replacement"
        assert ctx["route"] == "replacement"
        assert ctx["mode_label"] == "Full Replacement (topology changed)"
        assert ctx["missing_package_meta"] is True
        assert ctx["ready"] is True

        sess.export_direct("dmm_mod", mod_title="Sword Mod")
        sess.send_return(ctx["route"])
        sent = mb_to_blender.receive()
        exp_req = next(m for m in sent if m["type"] == "export_request")
        ret_req = next(m for m in sent if m["type"] == "return_ready")
        assert exp_req["body"]["route"] == "auto"
        assert exp_req["body"]["source_path"] == "character/model/cd_phm_02_sword_0014.pac"
        assert ret_req["body"]["route"] == "replacement"
        assert ret_req["body"]["source_path"] == "character/model/cd_phm_02_sword_0014.pac"
    finally:
        session._sessions.clear()
        session._last_hub_state.clear()
        session._pending_gui_send = None
        for mod in (
            "cdmw.blender_addon.cdmw_blender_bridge.blender_io",
            "cdmw.blender_addon.cdmw_blender_bridge.session",
        ):
            sys.modules.pop(mod, None)


def test_find_catalog_json_sorts_version_numerically_past_v9(tmp_path):
    from cdmw.services.blender_bridge.item_names import _find_catalog_json

    ws = tmp_path / "ws"
    gen_dir = ws / "cache" / "index" / "c2" / "root1" / "g" / "gen1"
    gen_dir.mkdir(parents=True, exist_ok=True)
    v9 = gen_dir / "item-catalog-v9-ABC.json"
    v10 = gen_dir / "item-catalog-v10-ABC.json"
    v9.write_text('{"exact_names": {"x": "Old"}}', encoding="utf-8")
    v10.write_text('{"exact_names": {"x": "New"}}', encoding="utf-8")
    (ws / "cache" / "index" / "c2" / "root1" / "current.json").write_text(
        json.dumps({"generation_id": "gen1"}), encoding="utf-8"
    )
    assert _find_catalog_json(ws)[0] == v10


def test_detect_export_context_routes_edit_mode_topology_and_zero_weight_to_replacement(tmp_path, monkeypatch):
    from cdmw.blender_addon.cdmw_blender_bridge.core import checks

    fake_bpy, FakeObject, _created, _cols = _make_fake_bpy()
    fake_bpy.app.version_string = "5.1.1"
    fake_bpy.context.mode = "OBJECT"
    fake_bpy.context.view_layer = SimpleNamespace(objects=SimpleNamespace(active=None))
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    for mod in list(sys.modules):
        if mod == "cdmw.blender_addon.cdmw_blender_bridge" or mod.startswith("cdmw.blender_addon.cdmw_blender_bridge."):
            if ".core" not in mod:
                sys.modules.pop(mod, None)
    session = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    try:
        blade = FakeObject("CD_PHM_01_Blade_0109")
        blade.select_get = lambda: True
        blade.hide_get = lambda: False
        blade.hide_viewport = False
        blade.find_armature = lambda: None
        blade.vertex_groups = []
        blade.modifiers = []
        blade.data.vertices = []
        blade.data.polygons = []
        blade.data.loops = []
        blade.data.uv_layers = []
        blade.data.corner_normals = []
        blade["cdmw_link_id"] = "CDMW-00000010"
        blade["cdmw_asset_id"] = "sword-0109"
        blade["cdmw_part_index"] = 0
        blade["cdmw_source_path"] = "character/model/1_pc/1_phm/weapon/cd_phm_01_sword_0109.pac"
        blade["cdmw_node_name"] = "CD_PHM_01_Blade_0109"
        blade["cdmw_mesh_name"] = "CD_PHM_01_Blade_0109"

        monkeypatch.setattr(fake_bpy.data.objects.__class__, "__iter__", lambda _self: iter([blade]))

        link_dir = tmp_path / "CDMW-00000010"
        sess = session.open_link(link_dir, "CDMW-00000010")
        sess.state = "connected"
        sess.package = {
            "generation": 1,
            "assets": [{"asset_id": "sword-0109", "stem": "cd_phm_01_sword_0109", "display_name": "Wolf's Fang"}],
            "parts": [{
                "asset_id": "sword-0109",
                "part_index": 0,
                "name": "CD_PHM_01_Blade_0109",
                "mesh": "CD_PHM_01_Blade_0109",
                "skinned": True,
                "palette": ["Root"],
            }],
        }
        sess.pulled_assets["sword-0109"] = {
            "asset_id": "sword-0109",
            "stem": "cd_phm_01_sword_0109",
            "display_name": "Wolf's Fang",
            "source_path": "character/model/1_pc/1_phm/weapon/cd_phm_01_sword_0109.pac",
            "generation": 1,
        }

        def fake_run_checks(_parts, _pkg, route, **_kw):
            if route == "edit":
                return {
                    "blocked": True,
                    "blocking_codes": ["TOPOLOGY_CHANGED", "ZERO_WEIGHT"],
                    "findings": [
                        {"severity": checks.BLOCK, "code": "TOPOLOGY_CHANGED", "part": "CD_PHM_01_Blade_0109", "message": "Topology changed"},
                        {"severity": checks.BLOCK, "code": "ZERO_WEIGHT", "part": "CD_PHM_01_Blade_0109", "message": "Unweighted vertices"},
                    ],
                    "route": "edit",
                }
            return {
                "blocked": True,
                "blocking_codes": ["ZERO_WEIGHT"],
                "findings": [
                    {"severity": checks.BLOCK, "code": "ZERO_WEIGHT", "part": "CD_PHM_01_Blade_0109", "message": "Unweighted vertices"},
                ],
                "route": "replacement",
            }

        monkeypatch.setattr(session.blender_io, "run_checks", fake_run_checks)
        ctx = sess.detect_export_context(inspect_mesh=True)
        assert ctx["kind"] == "mesh_replacement"
        assert ctx["route"] == "replacement"
        assert ctx["ready"] is False
        assert [f["code"] for f in ctx["issues"]] == ["ZERO_WEIGHT"]
    finally:
        session._sessions.clear()
        session._last_hub_state.clear()
        session._pending_gui_send = None
        for mod in (
            "cdmw.blender_addon.cdmw_blender_bridge.blender_io",
            "cdmw.blender_addon.cdmw_blender_bridge.session",
        ):
            sys.modules.pop(mod, None)


def test_associated_extra_cube_checks_autofix_weights_and_export(tmp_path, monkeypatch):
    collections_list = []

    class _FakeCol:
        def __init__(self, name: str):
            self.name = name
            self.objects = []
            self.children = []

        @property
        def children_recursive(self):
            out = list(self.children)
            for c in self.children:
                out.extend(c.children_recursive)
            return out

        def link(self, obj):
            if obj not in self.objects:
                self.objects.append(obj)
            if self not in obj.users_collection:
                obj.users_collection.append(self)

    scene_col = _FakeCol("Scene Collection")
    root_col = _FakeCol("CDMW")
    asset_col = _FakeCol("CDMW/Wolf's Fang")
    collections_list.extend([scene_col, root_col, asset_col])

    class _Vec:
        def __init__(self, coords):
            if isinstance(coords, _Vec):
                self.x, self.y, self.z = coords.x, coords.y, coords.z
            else:
                self.x, self.y, self.z = float(coords[0]), float(coords[1]), float(coords[2])

        def __getitem__(self, idx: int):
            return (self.x, self.y, self.z)[idx]

        def __sub__(self, other):
            return _Vec((self.x - other.x, self.y - other.y, self.z - other.z))

        @property
        def length_squared(self):
            return self.x * self.x + self.y * self.y + self.z * self.z

        def __iter__(self):
            return iter((self.x, self.y, self.z))

    class _WeightEntry:
        def __init__(self, group: int, weight: float):
            self.group = group
            self.weight = weight

    class _Vertex:
        def __init__(self, index: int, co, groups=()):
            self.index = index
            self.co = _Vec(co)
            self.groups = list(groups)

    class _VGroup:
        def __init__(self, index: int, name: str, owner):
            self.index = index
            self.name = name
            self._owner = owner

        def add(self, indices, weight: float, _mode: str):
            for idx in indices:
                v = self._owner.data.vertices[idx]
                v.groups = [g for g in v.groups if g.group != self.index]
                v.groups.append(_WeightEntry(self.index, float(weight)))

        def remove(self, indices):
            for idx in indices:
                v = self._owner.data.vertices[idx]
                v.groups = [g for g in v.groups if g.group != self.index]

    class _VGroups(list):
        def __init__(self, owner):
            super().__init__()
            self._owner = owner

        def get(self, name: str):
            return next((g for g in self if g.name == name), None)

        def new(self, *, name: str):
            g = _VGroup(len(self), name, self._owner)
            self.append(g)
            return g

    class _ModList(list):
        def new(self, *, name: str, type: str):
            m = SimpleNamespace(name=name, type=type, object=None, show_viewport=True, show_render=True)
            self.append(m)
            return m

    class _AttrMap(dict):
        pass

    class _Obj:
        def __init__(self, name: str, obj_type: str = "MESH"):
            self.name = name
            self.type = obj_type
            self.users_collection = []
            self.modifiers = _ModList()
            self.vertex_groups = _VGroups(self)
            self.material_slots = []
            self.matrix_world = [
                [1.0, 0.0, 0.0, 0.0],
                [0.0, 1.0, 0.0, 0.0],
                [0.0, 0.0, 1.0, 0.0],
                [0.0, 0.0, 0.0, 1.0],
            ]
            self.parent = None
            self.hide_viewport = False
            self._hidden = False
            self._selected = False
            self._props = {}
            self.data = SimpleNamespace(
                name=name,
                vertices=[],
                polygons=[],
                loops=[],
                uv_layers=[],
                corner_normals=[],
                attributes=_AttrMap(),
                shape_keys=None,
                bones=[],
                pose_position="POSE",
            )

        def keys(self):
            return self._props.keys()

        def get(self, k, d=None):
            return self._props.get(k, d)

        def __getitem__(self, k):
            return self._props[k]

        def __setitem__(self, k, v):
            self._props[k] = v

        def hide_get(self):
            return self._hidden

        def hide_set(self, v: bool):
            self._hidden = bool(v)

        def select_get(self):
            return self._selected

        def select_set(self, v: bool):
            self._selected = bool(v)

        def find_armature(self):
            for m in self.modifiers:
                if getattr(m, "type", "") == "ARMATURE" and getattr(m, "object", None) is not None:
                    return m.object
            return None

    arm = _Obj("Sword_Armature", "ARMATURE")
    arm.data.bones = [SimpleNamespace(name="Root", use_deform=True, parent=None)]

    blade = _Obj("CD_PHM_01_Blade_0109")
    blade["cdmw_link_id"] = "CDMW-00000099"
    blade["cdmw_asset_id"] = "sword-0109"
    blade["cdmw_part_index"] = 0
    blade["cdmw_node_name"] = "CD_PHM_01_Blade_0109"
    blade["cdmw_mesh_name"] = "CD_PHM_01_Blade_0109"
    blade.modifiers.append(SimpleNamespace(name="Armature", type="ARMATURE", object=arm, show_viewport=True, show_render=True))
    g_root = blade.vertex_groups.new(name="Root")
    blade.data.vertices = [_Vertex(0, (0, 0, 0)), _Vertex(1, (1, 0, 0)), _Vertex(2, (0, 1, 0))]
    blade.data.polygons = [SimpleNamespace(vertices=[0, 1, 2])]
    g_root.add([0, 1, 2], 1.0, "REPLACE")

    cube = _Obj("Cube")
    cube.data.vertices = [_Vertex(0, (0, 0, 0)), _Vertex(1, (1, 0, 0)), _Vertex(2, (0, 1, 0))]
    cube.data.polygons = [SimpleNamespace(vertices=[0, 1, 2])]

    ref_cube = _Obj("RefScabbard")
    ref_cube["cdmw_reference"] = True
    loose_other = _Obj("UnrelatedCameraCube")

    asset_col.link(blade)
    asset_col.link(arm)
    asset_col.link(cube)
    asset_col.link(ref_cube)
    scene_col.link(loose_other)

    all_objects = [arm, blade, cube, ref_cube, loose_other]

    class _NamedCollection(list):
        def get(self, name: str):
            return next((x for x in self if x.name == name), None)

        def __contains__(self, item):
            if isinstance(item, str):
                return any(x.name == item for x in self)
            return super().__contains__(item)

    class _VLObjects(list):
        def __init__(self, items):
            super().__init__(items)
            self.active = blade

        def __contains__(self, item):
            if isinstance(item, str):
                return any(o.name == item for o in self)
            return super().__contains__(item)

    exported_selections = []

    def fake_export_scene(**kw):
        exported_selections.append([o.name for o in all_objects if o.select_get()])
        Path(kw["filepath"]).write_bytes(b"glb")
        return {"FINISHED"}

    fake_bpy = SimpleNamespace(
        app=SimpleNamespace(background=False, version=(5, 1, 1)),
        context=SimpleNamespace(
            mode="OBJECT",
            scene=SimpleNamespace(collection=scene_col),
            view_layer=SimpleNamespace(
                objects=_VLObjects(all_objects),
                layer_collection=SimpleNamespace(
                    collection=SimpleNamespace(objects=_NamedCollection(all_objects)),
                    exclude=False, hide_viewport=False, children=(),
                ),
            ),
        ),
        data=SimpleNamespace(
            collections=_NamedCollection(collections_list),
            objects=_NamedCollection(all_objects),
            meshes=_NamedCollection([o.data for o in all_objects if o.type == "MESH"]),
            screens=[],
            window_managers=[],
        ),
        ops=SimpleNamespace(
            export_scene=SimpleNamespace(gltf=fake_export_scene),
            object=SimpleNamespace(mode_set=SimpleNamespace(poll=lambda: True, __call__=lambda **_kw: None)),
        ),
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    monkeypatch.setitem(sys.modules, "bmesh", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mathutils", SimpleNamespace(Matrix=object, Vector=lambda v: _Vec(v)))
    for mod in list(sys.modules):
        if mod == "cdmw.blender_addon.cdmw_blender_bridge" or mod.startswith("cdmw.blender_addon.cdmw_blender_bridge."):
            if ".core" not in mod:
                sys.modules.pop(mod, None)
    blender_io = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.blender_io")
    autofix = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.autofix")
    try:
        monkeypatch.setattr(blender_io, "require_features", lambda: None)
        monkeypatch.setattr(blender_io.glb_verify, "verify_glb_file", lambda _p, **_kw: {"ok": True})

        found = blender_io.associated_extra_objects([blade], "CDMW-00000099")
        assert found == [cube]

        package = {
            "parts": [{
                "asset_id": "sword-0109",
                "part_index": 0,
                "name": "CD_PHM_01_Blade_0109",
                "mesh": "CD_PHM_01_Blade_0109",
                "skinned": True,
                "palette": ["Root"],
            }]
        }
        before_fix = blender_io.run_checks(
            [blade], package, "replacement", link_id="CDMW-00000099", extra_mesh_objects=[cube]
        )
        assert "EXTRA_OBJECT" not in before_fix["blocking_codes"]
        assert "ZERO_WEIGHT" in before_fix["blocking_codes"]
        assert any(f["code"] == "ZERO_WEIGHT" and f["part"] == "Cube" for f in before_fix["findings"])

        res = autofix.run_fixer("assign_nearest_weight", [blade, cube], package)
        assert res["total"] == 3
        assert cube.find_armature() is arm

        after_fix = blender_io.run_checks(
            [blade], package, "replacement", link_id="CDMW-00000099", extra_mesh_objects=[cube]
        )
        assert after_fix["blocked"] is False

        out_glb = tmp_path / "sword_with_cube.glb"
        blender_io.export_parts([blade], out_glb, extra_objects=[cube])
        assert out_glb.is_file()
        assert set(exported_selections[-1]) == {"CD_PHM_01_Blade_0109", "Cube", "Sword_Armature"}
    finally:
        for mod in (
            "cdmw.blender_addon.cdmw_blender_bridge.autofix",
            "cdmw.blender_addon.cdmw_blender_bridge.blender_io",
        ):
            sys.modules.pop(mod, None)

