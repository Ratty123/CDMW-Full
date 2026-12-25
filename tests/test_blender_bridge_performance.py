"""Regression tests for Blender Bridge v3.1.1 multi-import & redraw performance optimizations."""

from __future__ import annotations

import hashlib
import importlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from tests.blender_bridge_helpers import ADDON_PARENT, blender_executable


def _clear_non_core_addon_modules() -> None:
    for mod in list(sys.modules):
        if mod == "cdmw.blender_addon.cdmw_blender_bridge" or mod.startswith("cdmw.blender_addon.cdmw_blender_bridge."):
            if ".core" not in mod:
                sys.modules.pop(mod, None)


def test_textures_hash_uses_packed_and_file_bytes_without_reading_pixels_when_clean(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "bpy", SimpleNamespace(path=SimpleNamespace(abspath=lambda p: p)))
    _clear_non_core_addon_modules()
    textures = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.textures")
    try:
        class _RaisingPixels:
            def __len__(self) -> int:
                raise AssertionError("len(image.pixels) must not be touched on clean packed/file images")

            def foreach_get(self, _out) -> None:
                raise AssertionError("pixels.foreach_get must not be touched on clean packed/file images")

        class _FakePackedImage:
            def __init__(self, packed_bytes: bytes, *, dirty: bool = False) -> None:
                self.is_dirty = dirty
                self.packed_file = SimpleNamespace(data=packed_bytes)
                self.source = "FILE"
                self.filepath = ""
                self.pixels = _RaisingPixels()
                self._props: dict[str, object] = {}

            @property
            def size(self):
                raise AssertionError("image.size must not be touched when checking clean packed images")

            def get(self, key, default=None):
                return self._props.get(key, default)

            def __getitem__(self, key):
                return self._props[key]

            def __setitem__(self, key, value):
                self._props[key] = value

        packed_payload = b"\x89PNG\r\n\x1a\nfake-4k-png"
        img_packed = _FakePackedImage(packed_payload, dirty=False)
        digest_packed = textures._hash(img_packed)
        assert digest_packed == "packed:" + hashlib.sha256(packed_payload).hexdigest()

        # External clean FILE image reads disk bytes without decoding pixels.
        disk_tex = tmp_path / "external_albedo.png"
        disk_bytes = b"\x89PNG\r\n\x1a\nexternal-4k"
        disk_tex.write_bytes(disk_bytes)
        img_file = _FakePackedImage(b"", dirty=False)
        img_file.packed_file = None
        img_file.filepath = str(disk_tex)
        digest_file = textures._hash(img_file)
        assert digest_file == "file:" + hashlib.sha256(disk_bytes).hexdigest()

        # Check has_changed_textures / modified_baked_preview_warnings / export_role_textures
        # never touch pixels on clean unchanged images and share hash_cache.
        img_packed["cdmw_pixels_hash"] = digest_packed
        img_packed["cdmw_baked_preview"] = True
        img_packed["cdmw_baked_role"] = "albedo"
        img_packed["cdmw_baked_hash"] = digest_packed

        class _Hashable(SimpleNamespace):
            def __hash__(self) -> int:
                return id(self)

        bsdf = _Hashable(
            type="BSDF_PRINCIPLED",
            inputs={
                "Base Color": _Hashable(
                    is_linked=True,
                    links=[_Hashable(from_node=_Hashable(type="TEX_IMAGE", image=img_packed))],
                )
            },
        )
        mat = _Hashable(use_nodes=True, node_tree=_Hashable(nodes=[bsdf]))
        class _PartObj:
            name = "Vest"
            material_slots = [_Hashable(material=mat)]

            def get(self, k, d=None):
                return {"cdmw_asset_id": "a1", "cdmw_part_index": 0}.get(k, d)

            def __getitem__(self, k):
                return {"cdmw_asset_id": "a1", "cdmw_part_index": 0}[k]

        part_obj = _PartObj()

        cache: dict[int, str] = {}
        warns, keys = textures.modified_baked_preview_warnings([part_obj], hash_cache=cache)
        assert warns == [] and keys == []
        assert textures.has_changed_textures([part_obj], hash_cache=cache) is False
        sess_stub = SimpleNamespace(root=tmp_path)
        assert textures.export_role_textures(sess_stub, tmp_path / "exp", [part_obj], hash_cache=cache) == []
        assert len(cache) == 1

        # Dirty image bypasses packed fast-path and hashes float pixels.
        import numpy as np

        class _DirtyPixels:
            def __init__(self, vals):
                self._vals = list(vals)

            def __len__(self) -> int:
                return len(self._vals)

            def foreach_get(self, out) -> None:
                out[:] = np.asarray(self._vals, dtype=np.float32)

        dirty_vals = [0.2, 0.4, 0.6, 1.0]
        img_dirty = SimpleNamespace(
            is_dirty=True,
            packed_file=SimpleNamespace(data=packed_payload),
            source="FILE",
            filepath="",
            pixels=_DirtyPixels(dirty_vals),
            get=lambda k, d=None: digest_packed if k in {"cdmw_pixels_hash", "cdmw_baked_hash"} else (True if k == "cdmw_baked_preview" else d),
        )
        dirty_digest = textures._hash(img_dirty)
        assert not dirty_digest.startswith("packed:")
        assert dirty_digest == hashlib.sha256(memoryview(np.asarray(dirty_vals, dtype=np.float32))).hexdigest()
    finally:
        _clear_non_core_addon_modules()


def test_detect_export_context_inspect_mesh_false_never_calls_dirty_assets(monkeypatch) -> None:
    arm_obj = SimpleNamespace(name="Kliff_Rig", type="ARMATURE", get=lambda _k, d=None: d)
    mesh_a = SimpleNamespace(
        name="ArmorA",
        type="MESH",
        get=lambda k, d=None: {"cdmw_asset_id": "a1", "cdmw_part_index": 0, "cdmw_piece": "p_a"}.get(k, d),
        material_slots=[],
    )
    mesh_b = SimpleNamespace(
        name="ArmorB",
        type="MESH",
        get=lambda k, d=None: {"cdmw_asset_id": "b2", "cdmw_part_index": 0, "cdmw_piece": "p_b"}.get(k, d),
        material_slots=[],
    )
    vl = SimpleNamespace(objects=SimpleNamespace(active=None))
    fake_bpy = SimpleNamespace(
        app=SimpleNamespace(handlers=SimpleNamespace(persistent=lambda fn: fn), background=True, version=(5, 1, 1)),
        data=SimpleNamespace(objects=[arm_obj, mesh_a, mesh_b], collections={}),
        context=SimpleNamespace(view_layer=vl, scene=SimpleNamespace(collection=None)),
        types=SimpleNamespace(Object=object, Mesh=object),
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    _clear_non_core_addon_modules()
    session_mod = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    try:
        sess = object.__new__(session_mod.BridgeSession)
        sess.link_id = "CDMW-00000001"
        sess.link_kind = "hub"
        sess.package = {"parts": []}
        sess.active_animation = None
        sess.pulled_assets = {
            "a1": {"asset_id": "a1", "stem": "a_stem", "display_name": "Armor A", "source_path": "a.pac"},
            "b2": {"asset_id": "b2", "stem": "b_stem", "display_name": "Armor B", "source_path": "b.pac"},
        }
        sess.touched = {"p_b"}
        sess.baseline = {"p_a": "x", "p_b": "y"}

        monkeypatch.setattr(session_mod.blender_io, "tagged_parts", lambda _lid: [mesh_a, mesh_b])
        monkeypatch.setattr(session_mod.blender_io, "user_models", lambda _lid: [])
        monkeypatch.setattr(session_mod.blender_io, "associated_extra_objects", lambda _p, _l: [])

        fp_calls: list[object] = []

        def _forbid_fp(**kwargs):
            fp_calls.append(kwargs)
            raise AssertionError("_fingerprints must not run during detect_export_context(inspect_mesh=False)")

        sess._fingerprints = _forbid_fp

        # 1) active_obj is None -> resolves touched asset "b2" from self.touched without hashing
        vl.objects.active = None
        ctx_none = sess.detect_export_context(inspect_mesh=False)
        assert ctx_none["asset_id"] == "b2"
        assert ctx_none["label"] == "Armor B"
        assert fp_calls == []

        # 2) active_obj is an Armature -> skips _associated_extras and hashing
        extra_calls: list[object] = []
        monkeypatch.setattr(
            sess,
            "_associated_extras",
            lambda _parts: extra_calls.append(True) or [],
        )
        vl.objects.active = arm_obj
        aid = sess.active_pulled_asset_id(fast_only=True)
        assert aid == "b2"
        assert extra_calls == []
        assert fp_calls == []
    finally:
        session_mod._sessions.clear()
        _clear_non_core_addon_modules()


def test_depsgraph_guard_and_scoped_report_status(monkeypatch) -> None:
    class _Obj:
        def __init__(self, name, data=None, **props):
            self.name = name
            self.type = "MESH"
            self.data = data
            self._props = props

        def keys(self):
            return list(self._props.keys())

        def get(self, k, d=None):
            return self._props.get(k, d)

    class _Mesh:
        pass

    class _Mat:
        pass

    mesh_a = _Mesh()
    mesh_b = _Mesh()
    mat = _Mat()
    obj_a = _Obj("PartA", data=mesh_a, cdmw_link_id="L-1", cdmw_part_index=0, cdmw_asset_id="a", cdmw_piece="piece_a")
    obj_b = _Obj("PartB", data=mesh_b, cdmw_link_id="L-1", cdmw_part_index=0, cdmw_asset_id="b", cdmw_piece="piece_b")

    fake_bpy = SimpleNamespace(
        app=SimpleNamespace(handlers=SimpleNamespace(persistent=lambda fn: fn)),
        data=SimpleNamespace(objects=[obj_a, obj_b]),
        context=SimpleNamespace(view_layer=None, scene=None),
        types=SimpleNamespace(Object=_Obj, Mesh=_Mesh),
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    _clear_non_core_addon_modules()
    session_mod = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.session")
    try:
        sess = object.__new__(session_mod.BridgeSession)
        sess.link_id = "L-1"
        sess.state = "connected"
        sess.sync = "in_sync"
        sess._loading_package = False
        sess._last_status = 0.0
        sess._last_dirty = False
        sess.touched = set()
        sess.unchecked = set()
        sess._part_counts = Counter()
        sess.baseline = {"piece_a": "h_a", "piece_b": "h_b"}
        sent: list[tuple[str, dict]] = []
        sess.mailbox = SimpleNamespace(send=lambda kind, body: sent.append((kind, body)))
        session_mod._sessions["L-1"] = sess

        dg = SimpleNamespace(
            updates=[
                SimpleNamespace(is_updated_geometry=True, is_updated_transform=False, id=mat),
                SimpleNamespace(is_updated_geometry=True, is_updated_transform=False, id=mesh_b),
            ]
        )
        # During _load_package, depsgraph updates are ignored.
        sess._loading_package = True
        session_mod.on_depsgraph_update(None, dg)
        assert sess.touched == set()

        # Normal connected update marks only piece_b (non-Mesh datablock mat was ignored).
        sess._loading_package = False
        session_mod.on_depsgraph_update(None, dg)
        assert sess.touched == {"piece_b"}
        assert sess.unchecked == {"piece_b"}

        # _report_status verifies ONLY touched pieces (pieces={"piece_b"}), not the whole scene.
        seen_pieces: list[object] = []

        def _fake_fp(*, pieces=None, include_textures=True):
            seen_pieces.append(pieces)
            return {"piece_b": "changed_b"} if pieces == {"piece_b"} else {"piece_a": "h_a", "piece_b": "changed_b"}

        sess._fingerprints = _fake_fp
        sess._report_status()
        assert seen_pieces == [{"piece_b"}]
        assert sess.sync == "edited_in_blender"
        assert sent == [("status", {"dirty": True, "sync": "edited_in_blender", "dirty_assets": ["piece_b"]})]
    finally:
        session_mod._sessions.clear()
        _clear_non_core_addon_modules()


def test_associated_extra_objects_guards_shared_starter_rig_siblings(monkeypatch) -> None:
    class _FakeCol:
        def __init__(self, name):
            self.name = name

    class _FakeMod:
        def __init__(self, arm):
            self.type = "ARMATURE"
            self.object = arm

    class _FakeArmature:
        def __init__(self, name, **props):
            self.type = "ARMATURE"
            self.name = name
            self._props = props

        def get(self, key, default=None):
            return self._props.get(key, default)

    class _FakeObj:
        def __init__(self, name, *, cols=(), parent=None, arm=None, selected=False, **props):
            self.name = name
            self.type = "MESH"
            self.users_collection = list(cols)
            self.parent = parent
            self.modifiers = [_FakeMod(arm)] if arm is not None else []
            self._selected = selected
            self._arm = arm
            self._props = props

        def find_armature(self):
            return self._arm

        def select_get(self):
            return self._selected

        def hide_get(self):
            return False

        def keys(self):
            return list(self._props.keys())

        def get(self, key, default=None):
            return self._props.get(key, default)

        def __getitem__(self, key):
            return self._props[key]

    fake_bpy = SimpleNamespace(
        data=SimpleNamespace(collections={}, objects=[]),
        context=SimpleNamespace(
            view_layer=SimpleNamespace(objects=None),
            scene=SimpleNamespace(collection=_FakeCol("Scene Collection")),
        ),
        ops=SimpleNamespace(),
    )
    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    _clear_non_core_addon_modules()
    blender_io = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.blender_io")
    try:
        monkeypatch.setattr(blender_io, "_active_cdmw_link_ids", lambda lid: {lid})
        starter_rig = _FakeArmature("Kliff_Rig", cdmw_rig=True)
        col_a = _FakeCol("CDMW/OutfitA")
        col_b = _FakeCol("CDMW/OutfitB")

        outfit_a = _FakeObj(
            "OutfitA_Body",
            cols=(col_a,),
            parent=starter_rig,
            arm=starter_rig,
            cdmw_link_id="CDMW-00000001",
            cdmw_asset_id="a1",
            cdmw_part_index=0,
        )
        outfit_b_separate = _FakeObj(
            "OutfitB_Boots",
            cols=(col_b,),
            parent=starter_rig,
            arm=starter_rig,
            cdmw_link_id="CDMW-00000001",
            cdmw_asset_id="b2",
            cdmw_part_index=0,
        )
        custom_gloves = _FakeObj(
            "CustomGloves",
            cols=(_FakeCol("Scene Collection"),),
            parent=starter_rig,
            arm=starter_rig,
        )
        explicit_in_col = _FakeObj(
            "KitbashCape",
            cols=(col_a,),
            parent=starter_rig,
            arm=starter_rig,
            cdmw_link_id="CDMW-00000001",
            cdmw_asset_id="c3",
            cdmw_part_index=0,
        )

        fake_bpy.data.objects = [outfit_a, outfit_b_separate, custom_gloves, explicit_in_col]
        fake_bpy.context.view_layer.objects = {o.name: o for o in fake_bpy.data.objects}

        extras = blender_io.associated_extra_objects([outfit_a], "CDMW-00000001")
        names = [o.name for o in extras]
        assert "OutfitB_Boots" not in names
        # Two pieces share the armature, so riding on it does not say whose the gloves are.
        assert "CustomGloves" not in names
        assert "KitbashCape" in names

        custom_gloves._props["cdmw_added_to"] = "a1"
        assert "CustomGloves" in [o.name for o in blender_io.associated_extra_objects([outfit_a], "CDMW-00000001")]
        assert "CustomGloves" not in [
            o.name for o in blender_io.associated_extra_objects([outfit_b_separate], "CDMW-00000001")
        ]

        # On its own, the piece on the armature is the only one that can claim them.
        del custom_gloves._props["cdmw_added_to"]
        fake_bpy.data.objects = [outfit_a, custom_gloves]
        assert "CustomGloves" in [o.name for o in blender_io.associated_extra_objects([outfit_a], "CDMW-00000001")]
    finally:
        _clear_non_core_addon_modules()


def test_ui_home_payload_and_link_targets_cache_by_mtime(tmp_path: Path, monkeypatch) -> None:
    import types

    def _make_stub_class(name):
        return type(name, (), {})

    prop = lambda **_kw: None
    fake_bpy_props = types.ModuleType("bpy.props")
    for _pname in (
        "BoolProperty",
        "CollectionProperty",
        "EnumProperty",
        "IntProperty",
        "PointerProperty",
        "StringProperty",
    ):
        setattr(fake_bpy_props, _pname, prop)
    fake_bpy = types.ModuleType("bpy")
    fake_bpy.__path__ = []
    fake_bpy.app = SimpleNamespace(handlers=SimpleNamespace(persistent=lambda fn: fn))
    fake_bpy.props = fake_bpy_props
    fake_bpy.types = SimpleNamespace(
        AddonPreferences=_make_stub_class("AddonPreferences"),
        PropertyGroup=_make_stub_class("PropertyGroup"),
        UIList=_make_stub_class("UIList"),
        Menu=_make_stub_class("Menu"),
        Operator=_make_stub_class("Operator"),
        Panel=_make_stub_class("Panel"),
        Scene=SimpleNamespace(),
    )
    fake_utils_previews = types.ModuleType("bpy.utils.previews")
    fake_utils_previews.new = lambda: {}
    fake_utils_previews.remove = lambda _col: None
    fake_bpy_utils = types.ModuleType("bpy.utils")
    fake_bpy_utils.previews = fake_utils_previews

    fake_bpy.utils = fake_bpy_utils
    fake_bpy.context = SimpleNamespace(scene=None)
    fake_bpy.data = SimpleNamespace(objects=[])

    fake_io_utils = types.ModuleType("bpy_extras.io_utils")
    fake_io_utils.ExportHelper = _make_stub_class("ExportHelper")
    fake_io_utils.ImportHelper = _make_stub_class("ImportHelper")
    fake_bpy_extras = types.ModuleType("bpy_extras")
    fake_bpy_extras.__path__ = []
    fake_bpy_extras.io_utils = fake_io_utils

    monkeypatch.setitem(sys.modules, "bpy", fake_bpy)
    monkeypatch.setitem(sys.modules, "bpy.props", fake_bpy_props)
    monkeypatch.setitem(sys.modules, "bpy.utils", fake_bpy_utils)
    monkeypatch.setitem(sys.modules, "bpy.utils.previews", fake_utils_previews)
    monkeypatch.setitem(sys.modules, "bpy_extras", fake_bpy_extras)
    monkeypatch.setitem(sys.modules, "bpy_extras.io_utils", fake_io_utils)
    monkeypatch.setitem(sys.modules, "bmesh", SimpleNamespace())
    monkeypatch.setitem(
        sys.modules,
        "mathutils",
        SimpleNamespace(Matrix=lambda *_a, **_kw: None, Vector=lambda *_a, **_kw: None, kdtree=SimpleNamespace()),
    )
    _clear_non_core_addon_modules()
    ui = importlib.import_module("cdmw.blender_addon.cdmw_blender_bridge.ui")
    from cdmw.blender_addon.cdmw_blender_bridge.core import registry

    try:
        root = tmp_path / "bridge"
        (root / "CDMW-12345678").mkdir(parents=True)
        registry.register_link(
            root,
            link_id="CDMW-12345678",
            asset_label="Hub",
            cdmw_pid=1234,
            kind="hub",
            targets=["Kliff 1_phm"],
        )
        ui.remember_workspace(root)

        calls = 0
        orig_read = ui.registry.read_registry

        def _counting_read(arg):
            nonlocal calls
            calls += 1
            return orig_read(arg)

        monkeypatch.setattr(ui.registry, "read_registry", _counting_read)
        ui._link_targets_cache = None

        assert ui._link_targets("CDMW-12345678") == ["Kliff 1_phm"]
        assert ui._link_targets("CDMW-12345678") == ["Kliff 1_phm"]
        assert ui._link_targets("CDMW-12345678") == ["Kliff 1_phm"]
        assert calls == 1

        # Updating links.json invalidates cache immediately via mtime_ns/size.
        reg_file = registry.registry_path(root)
        payload = json.loads(reg_file.read_text(encoding="utf-8"))
        payload["links"][0]["targets"] = ["Kliff 1_phm", "Damiane 2_phw"]
        reg_file.write_text(json.dumps(payload), encoding="utf-8")

        assert ui._link_targets("CDMW-12345678") == ["Kliff 1_phm", "Damiane 2_phw"]
        assert calls == 2

        # _home_payload also caches by mtime/size and updates when rewritten.
        home_file = Path(ui.__file__).with_name("cdmw_home.json")
        if not home_file.exists():
            fake_home = tmp_path / "addon" / "cdmw_home.json"
            fake_home.parent.mkdir(parents=True)
            ui.__file__ = str(tmp_path / "addon" / "ui.py")
            fake_home.write_text(json.dumps({"bridge_root": str(root)}), encoding="utf-8")
            ui._home_payload_cache = None
            reads = 0
            orig_read_text = Path.read_text

            def _counting_read_text(self, *args, **kwargs):
                nonlocal reads
                if self == fake_home:
                    reads += 1
                return orig_read_text(self, *args, **kwargs)

            monkeypatch.setattr(Path, "read_text", _counting_read_text)
            assert ui._home_payload()["bridge_root"] == str(root)
            assert ui._home_payload()["bridge_root"] == str(root)
            assert reads == 1
            fake_home.write_text(json.dumps({"bridge_root": str(root / "v2")}), encoding="utf-8")
            assert ui._home_payload()["bridge_root"] == str(root / "v2")
            assert reads == 2
    finally:
        _clear_non_core_addon_modules()


def test_blender51_multi_import_4k_hashing_and_fast_snapshot(tmp_path: Path) -> None:
    """Headless Blender 5.1 proof for 4K packed hashing, painted/repacked detection, and fast snapshot."""

    exe = blender_executable()
    report = tmp_path / "perf_report.json"
    script = tmp_path / "perf_probe.py"
    script.write_text(
        f"""
import hashlib
import json
import sys
import tempfile
from pathlib import Path

import bmesh
import bpy
import numpy as np

sys.path.insert(0, {json.dumps(str(ADDON_PARENT))})
from cdmw_blender_bridge import blender_io, session as bridge_session, textures
from cdmw_blender_bridge.core import glb_verify

bpy.ops.wm.read_factory_settings(use_empty=True)
work = Path({json.dumps(str(tmp_path))})

# 1. Create a 4096x4096 PNG + skinned mesh GLB with _CDMW_VERTEX_ID and UVMap.
img = bpy.data.images.new("baked_albedo_4k", width=4096, height=4096, alpha=True)
arr = np.full(4096 * 4096 * 4, 0.5, dtype=np.float32)
img.pixels.foreach_set(arr)
png_path = work / "albedo_4k.png"
img.filepath_raw = str(png_path)
img.file_format = "PNG"
img.save()
bpy.data.images.remove(img)

bpy.ops.object.armature_add(enter_editmode=True)
arm = bpy.context.active_object
arm.data.edit_bones[0].name = "Bip01 Spine"
bpy.ops.object.mode_set(mode="OBJECT")

mesh = bpy.data.meshes.new("ArmorMesh")
bm = bmesh.new()
bmesh.ops.create_grid(bm, x_segments=40, y_segments=40, size=1.0)
bm.to_mesh(mesh)
bm.free()
mesh.uv_layers.new(name="UVMap")
id_attr = mesh.attributes.new("_CDMW_VERTEX_ID", "FLOAT", "POINT")
id_attr.data.foreach_set("value", np.arange(len(mesh.vertices), dtype=np.float32))

obj = bpy.data.objects.new("ArmorObj", mesh)
bpy.context.scene.collection.objects.link(obj)
obj["cdmw_asset_id"] = "armor_piece"
obj["cdmw_part_index"] = 0
obj.parent = arm
obj.modifiers.new("Armature", "ARMATURE").object = arm
vg = obj.vertex_groups.new(name="Bip01 Spine")
vg.add(list(range(len(mesh.vertices))), 1.0, "REPLACE")

mat = bpy.data.materials.new("ArmorMat")
mat.use_nodes = True
tree = mat.node_tree
bsdf = next(n for n in tree.nodes if n.type == "BSDF_PRINCIPLED")
tex_loaded = bpy.data.images.load(str(png_path))
tex_loaded.pack()
tex_node = tree.nodes.new("ShaderNodeTexImage")
tex_node.image = tex_loaded
tree.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
mat["cdmw_game_material_json"] = json.dumps({{"version": 1, "source_mesh_path": "character/model/a.pac", "wrapper_name": "WrapA", "baked_preview": True, "baked_preview_roles": ["albedo"]}})
obj.data.materials.append(mat)

glb_path = work / "armor_4k.glb"
bpy.ops.object.select_all(action="DESELECT")
arm.select_set(True)
obj.select_set(True)
bpy.context.view_layer.objects.active = arm
bpy.ops.export_scene.gltf(filepath=str(glb_path), use_selection=True, export_format="GLB", export_extras=True, export_attributes=True)
base_glb_doc, base_glb_bin = glb_verify.parse_glb(glb_path.read_bytes())

# 2. Clean scene and import 3 separate assets via load_asset.
bpy.ops.wm.read_factory_settings(use_empty=True)
sess = bridge_session.BridgeSession.__new__(bridge_session.BridgeSession)
sess.link_id = "CDMW-00001234"
sess.link_kind = "hub"
sess.package = {{"parts": []}}
sess.active_animation = None
sess.pulled_assets = {{}}
sess.baseline = {{}}
sess.touched = set()
sess.state = "connected"
sess._loading_package = False

imported_meshes = []
for i in range(3):
    aid = f"asset_{{i}}"
    doc_i = json.loads(json.dumps(base_glb_doc))
    for node in doc_i.get("nodes", ()):
        if "extras" in node and "cdmw_part_index" in node["extras"]:
            node["extras"]["cdmw_asset_id"] = aid
    glb_i = work / f"armor_{{i}}.glb"
    glb_i.write_bytes(glb_verify.pack_glb_chunks(doc_i, base_glb_bin))
    pkg = {{
        "assets": [{{"asset_id": aid, "stem": f"Outfit_{{i}}", "display_name": f"Outfit {{i}}"}}],
        "parts": [{{"asset_id": aid, "part_index": 0, "name": "ArmorObj", "mesh": "ArmorMesh", "piece": aid}}],
    }}
    objs = blender_io.load_asset(glb_i, pkg, pkg["assets"][0], link_id=sess.link_id, generation=i + 1)
    mesh_obj = next(o for o in objs if o.type == "MESH" and "cdmw_part_index" in o.keys())
    imported_meshes.append(mesh_obj)
    sess.pulled_assets[aid] = {{"asset_id": aid, "stem": f"Outfit_{{i}}", "display_name": f"Outfit {{i}}", "source_path": f"a_{{i}}.pac"}}

# Verify packed hashes start with "packed:" and detect_export_context(inspect_mesh=False) never touches _fingerprints
sess.baseline = sess._fingerprints()
first_img = textures.role_images(imported_meshes[0])["albedo"]
assert str(first_img.get("cdmw_pixels_hash") or "").startswith("packed:"), first_img.get("cdmw_pixels_hash")
assert textures.has_changed_textures(imported_meshes) is False

arms = [o for o in bpy.data.objects if o.type == "ARMATURE"]
bpy.context.view_layer.objects.active = arms[0]
orig_fp = sess._fingerprints
sess._fingerprints = lambda **_kw: (_ for _ in ()).throw(AssertionError("_fingerprints called during inspect_mesh=False"))
ctx = sess.detect_export_context(inspect_mesh=False)
assert ctx["asset_id"] == "asset_0"
sess._fingerprints = orig_fp

# 3. Verify snapshot() fast-path matches raw Blender mesh arrays bit-for-bit.
# Ensure _CDMW_VERTEX_ID is present on the imported mesh for snapshot() verification.
raw_mesh = imported_meshes[0].data
if "_CDMW_VERTEX_ID" not in raw_mesh.attributes:
    id_attr_imp = raw_mesh.attributes.new("_CDMW_VERTEX_ID", "FLOAT", "POINT")
    id_attr_imp.data.foreach_set("value", np.arange(len(raw_mesh.vertices), dtype=np.float32))
snap = blender_io.snapshot(imported_meshes[0])
assert len(snap["positions"]) == len(raw_mesh.vertices)
assert tuple(snap["positions"][0]) == tuple(raw_mesh.vertices[0].co)
raw_n0 = raw_mesh.corner_normals[0].vector
assert snap["corner_normals"][0] == (float(raw_n0[0]), float(raw_n0[2]), -float(raw_n0[1]))
assert tuple(snap["corner_uvs"][0]) == tuple(raw_mesh.uv_layers[0].data[0].uv)
assert snap["vertex_ids"] is not None and len(snap["vertex_ids"]) == len(raw_mesh.vertices)
assert snap["vertex_ids"][17] == float(raw_mesh.attributes["_CDMW_VERTEX_ID"].data[17].value)

# 4. Verify editing a packed 4K image via pixels triggers dirty + warning, and repacking stays detected.
first_img["cdmw_baked_preview"] = True
first_img["cdmw_baked_role"] = "albedo"
first_img["cdmw_baked_hash"] = first_img["cdmw_pixels_hash"]
px = np.empty(len(first_img.pixels), dtype=np.float32)
first_img.pixels.foreach_get(px)
px[0] = 0.9 if abs(px[0] - 0.9) > 0.1 else 0.1
first_img.pixels.foreach_set(px)
first_img.update()
assert first_img.is_dirty is True
assert textures.has_changed_textures([imported_meshes[0]]) is True
warns, keys = textures.modified_baked_preview_warnings([imported_meshes[0]])
assert len(warns) == 1 and keys[0][2] == "albedo"
assert sess.dirty_assets(pieces={{"asset_0"}}) == ["asset_0"]

# Repack edited image: is_dirty resets to False, packed_file digest updates and stays detected.
first_img.pack()
assert first_img.is_dirty is False
assert textures.has_changed_textures([imported_meshes[0]]) is True
warns2, _ = textures.modified_baked_preview_warnings([imported_meshes[0]])
assert len(warns2) == 1

Path({json.dumps(str(report))}).write_text(json.dumps({{"ok": True, "count": len(imported_meshes)}}), encoding="utf-8")
""",
        encoding="utf-8",
    )
    run = subprocess.run(
        [exe, "--background", "--factory-startup", "--python-exit-code", "31", "--python", str(script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert run.returncode == 0 and report.is_file(), (run.stdout + run.stderr)[-3000:]
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["count"] == 3
