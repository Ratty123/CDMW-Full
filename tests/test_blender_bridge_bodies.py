"""T1: real rig and body targets, built-in test poses, live texture pushes, real Docked Textures Undo.

Owned fixtures stand in for the mounted archives (an index with the game's
own paths) and for an installed DMM mod; nothing reads installed game files.
"""

from __future__ import annotations

import struct
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from cdmw.services.blender_bridge.bodies import ArchiveBodies, CHARACTER_RIGS, DMM_PREFIX, SKELETON_FOLDERS
from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog


def pab_bytes(bones) -> bytes:
    """A fixed-layout PAB with (name, hash, parent, position) bones."""

    data = bytearray(b"PAR " + b"\x00" * (0x16 - 4))
    struct.pack_into("<H", data, 0x14, len(bones))
    world = []
    for name, name_hash, parent, position in bones:
        base = world[parent] if 0 <= parent < len(world) else (0.0, 0.0, 0.0)
        head = tuple(b + p for b, p in zip(base, position))
        world.append(head)
        bind = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, *head, 1)
        inverse = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, *(-v for v in head), 1)
        data.extend(struct.pack("<I", name_hash))
        data.append(len(name))
        data.extend(name.encode("ascii"))
        data.extend(struct.pack("<i", parent))
        data.extend(struct.pack("<16f", *bind))
        data.extend(struct.pack("<16f", *inverse))
        data.extend(b"\x00" * 128)
        data.extend(struct.pack("<fff", 1.0, 1.0, 1.0))
        data.extend(struct.pack("<ffff", 0.0, 0.0, 0.0, 1.0))
        data.extend(struct.pack("<fff", *position))
    return bytes(data)


RIG = [("Bip01", 0, -1, (0.0, 0.0, 0.0)), ("Bip01 Spine", 1, 0, (0.0, 1.0, 0.0)),
       ("Bip01 L UpperArm", 2, 1, (0.2, 0.5, 0.0)), ("Bip01 R UpperArm", 3, 1, (-0.2, 0.5, 0.0)),
       ("Bip01 L Thigh", 4, 0, (0.1, -0.1, 0.0)), ("Bip01 L Calf", 5, 4, (0.0, -0.5, 0.0)),
       ("Bip01 R Thigh", 6, 0, (-0.1, -0.1, 0.0)), ("Bip01 R Calf", 7, 6, (0.0, -0.5, 0.0))]


class FakeIndex:
    """The resident archive index's lookups over game-shaped paths."""

    def __init__(self, files):
        self.files = dict(files)
        self.by_path = {path: [SimpleNamespace(path=path)] for path in self.files}

    def add(self, path, data):
        self.files[path] = data
        self.by_path[path] = [SimpleNamespace(path=path)]

    def active_entry(self, path):
        rows = self.by_path.get(path)
        return rows[0] if rows else None

    def matching(self, extensions, *, contains=""):
        return [rows[0] for path, rows in self.by_path.items() if path.endswith(extensions) and contains in path]


def _clip(name_hash):
    import math

    from tools.paa_motion import parse_paa
    from tests.test_paa_motion_format import _clip_bytes, _track

    half = math.sqrt(0.5)
    data = _clip_bytes([_track(name_hash, rotation=[(0, (half, 0.0, 0.0, half)), (30, (half, 0.0, 0.0, half))])],
                       skeletal=1, roots=0, flags=0, duration=1.0)
    parse_paa(data)
    return data


RIG = [(name, 0xA2000000 + index, parent, position) for index, (name, _h, parent, position) in enumerate(RIG)]


def _body_pac():
    """The owned skinned PAC with a palette table naming RIG's bones."""
    from tests.test_mesh_pac_topology_serializer import _pac_fixture
    from tests.test_mesh_rust_authoring import _with_resolvable_bone_palette

    return _with_resolvable_bone_palette(_pac_fixture(skinned=True), tuple(row[1] for row in RIG))


def _archive(tmp_path):
    files = {}
    for label, rig in CHARACTER_RIGS.items():
        prefix = "" if rig == "2_phw" else "cd_"  # the DLC dropped Damiane's cd_ prefix
        if rig not in SKELETON_FOLDERS:
            files[f"character/model/1_pc/{rig}/{rig.split('_')[1]}_01.pab"] = pab_bytes(RIG)
        files[f"character/model/1_pc/{rig}/nude/{prefix}{rig.split('_')[1]}_00_nude_00_0001.pac"] = _body_pac()
        files[f"character/model/1_pc/{rig}/nude/{prefix}{rig.split('_')[1]}_00_nude_00_0001_lod_01.pac"] = b"lod"
    files["character/motion/1_pc/1_phm/cd_phm_longsword_01_01_normal_stand_idle_000.paa"] = _clip(0xA2000001)
    files["character/motion/1_pc/1_phm/cd_phm_longsword_01_00_normal_move_walkfast_f_weapon_out_000.paa"] = _clip(0xA2000004)
    index = FakeIndex(files)
    return ArchiveBodies(index=index, read_entry=lambda entry: index.files[entry.path]), index


@pytest.mark.parametrize("label", list(CHARACTER_RIGS))
def test_each_character_target_resolves_its_nude_body_on_its_rig(tmp_path, label):
    bodies, _index = _archive(tmp_path)
    mesh, skeleton = bodies.resolve(label)
    rig = CHARACTER_RIGS[label]
    assert "/nude/" in mesh.path and rig in mesh.path and "_lod_" not in mesh.path
    folder = SKELETON_FOLDERS.get(rig, rig)
    assert skeleton.path.startswith(f"character/model/1_pc/{folder}/") and len(skeleton.bones) == len(RIG)
    assert mesh.interchange_skeleton is skeleton and mesh.submeshes


def test_oongka_is_his_own_body_on_kliffs_skeleton(tmp_path):
    """The game gives him `5_pom/nude` on `phm_01.pab`. `14_ptm` is another people with a skeleton of its own."""

    bodies, index = _archive(tmp_path)
    index.add("character/model/1_pc/14_ptm/ptm_01.pab", pab_bytes(RIG[:1]))
    index.add("character/model/1_pc/14_ptm/nude/cd_ptm_00_nude_00_0001.pac", _body_pac())
    mesh, skeleton = bodies.resolve("Oongka 5_pom")
    assert mesh.path == "character/model/1_pc/5_pom/nude/cd_pom_00_nude_00_0001.pac"
    assert skeleton is bodies.rig_skeleton("1_phm")[0]
    # A scene saved with add-on 3.2.0 asks for the name he had there.
    assert bodies.resolve("Oongka 14_ptm")[0].path == mesh.path


def test_damiane_is_her_own_body_and_not_the_one_every_woman_has(tmp_path):
    bodies, index = _archive(tmp_path)
    assert bodies.resolve("Damiane 2_phw")[0].path.endswith("/phw_00_nude_00_0001.pac")
    index.add("character/model/1_pc/2_phw/nude/phw_00_nude_00_0001_damian.pac", _body_pac())
    assert bodies.resolve("Damiane 2_phw")[0].path.endswith("/phw_00_nude_00_0001_damian.pac")


def test_a_loose_file_can_be_on_any_player_skeleton(tmp_path):
    bodies, index = _archive(tmp_path)
    for name in ("14_ptm/ptm_01", "19_ppdm/ppdm_01"):
        index.add(f"character/model/1_pc/{name}.pab", pab_bytes(RIG))
    index.add("character/model/1_pc/19_ppdm/nude/other.pab", pab_bytes(RIG))
    assert bodies.player_rigs() == ["1_phm", "2_phw", "14_ptm", "19_ppdm"]
    catalog = ArchiveMeshCatalog(bodies)

    def order(path):
        return [skeleton.path.split("/")[3] for skeleton in catalog._player_rigs(path)]

    assert order("C:/mods/cd_ptm_00_ub_0001.pac")[0] == "14_ptm"
    assert order("C:/mods/cd_phw_00_ub_0001.pac")[0] == "2_phw"
    assert order("C:/mods/cd_pom_01_hel_0010.pac")[0] == "1_phm"
    assert len(order("C:/mods/helmet.pac")) == 4


def test_targets_without_archives_or_with_missing_bodies_say_why():
    assert ArchiveBodies().resolve("Kliff 1_phm") == "Load the game archives in CDMW first."
    empty = ArchiveBodies(index=FakeIndex({}), read_entry=lambda entry: b"")
    assert empty.resolve("Oongka 5_pom") == "The game archive has no 5_pom body."
    assert "does not offer" in empty.resolve("../x")


def test_installed_dmm_bodies_are_listed_and_rigged(tmp_path):
    body = tmp_path / "mods" / "Female Armor Fit" / "files" / "nude.pac"
    body.parent.mkdir(parents=True)
    body.write_bytes(_body_pac())
    own_rig = body.with_name("own.pab")
    own_rig.write_bytes(pab_bytes([*RIG[:3], ("Extra", 0x1FF, 2, (0.0, 0.1, 0.0)), *RIG[3:]]))
    mod = SimpleNamespace(title="Female Armor Fit", files=(
        ("character/model/1_pc/2_phw/nude/phw_00_nude_00_0001.pac", body),
        ("character/model/1_pc/2_phw/phw_01.pab", own_rig),
        ("character/texture/x.dds", body)))
    bodies, _index = _archive(tmp_path)
    bodies._dmm_library = lambda: SimpleNamespace(mods=(mod,))
    label = f"{DMM_PREFIX}Female Armor Fit (2_phw)"
    assert bodies.targets() == [label]
    mesh, skeleton = bodies.resolve(label)
    assert mesh.path == "character/model/1_pc/2_phw/nude/phw_00_nude_00_0001.pac"
    assert len(skeleton.bones) == len(RIG) + 1  # the mod's own rig wins over the game's
    broken = ArchiveBodies(dmm_library=lambda: (_ for _ in ()).throw(ValueError("DMM was not found.")))
    assert broken.targets() == []


def test_poses_use_shipped_clips_and_fill_the_rest_procedurally(tmp_path):
    from cdmw.modding.skeleton_parser import parse_pab
    from cdmw.services.blender_bridge.poses import POSE_NAMES

    bodies, _index = _archive(tmp_path)
    skeleton = parse_pab(pab_bytes(RIG), "character/model/1_pc/1_phm/phm_01.pab")
    skeleton.path = "character/model/1_pc/1_phm/phm_01.pab"
    poses = bodies.pose_source()(skeleton).payload()
    assert poses["order"] == list(POSE_NAMES)
    assert all(poses["poses"][name] for name in POSE_NAMES[1:]), "every built-in pose moves the rig"
    assert poses["sources"]["Idle"].endswith("normal_stand_idle_000.paa")
    assert poses["sources"]["Walk Stride"].endswith("walkfast_f_weapon_out_000.paa")
    for name in ("Arms Raised", "Crouch", "Weapon Swing"):
        assert poses["sources"][name].startswith("procedural")
    assert poses["missing"] == {}
    # Keyword bones turn: arms for Arms Raised, legs for Crouch.
    assert {"Bip01 L UpperArm", "Bip01 R UpperArm"} <= set(poses["poses"]["Arms Raised"])
    assert {"Bip01 L Thigh", "Bip01 L Calf"} <= set(poses["poses"]["Crouch"])
    again = bodies.pose_source()(skeleton).payload()
    assert again["poses"] == poses["poses"]  # deterministic
    alone = ArchiveBodies().pose_source()(skeleton).payload()
    assert all(alone["sources"][name].startswith("procedural") for name in POSE_NAMES[1:])


def test_a_sampled_pose_moves_a_child_where_paa_motion_puts_it():
    """The delta is posed @ rest^-1: rest world times delta equals the clip's world matrix."""
    from tools.paa_motion import parse_paa
    from tools.paa_motion.pose import matrix_multiply, world_matrices

    from cdmw.modding.skeleton_parser import parse_pab
    from cdmw.services.blender_bridge.poses import SAMPLE_AT, _rest_clip, sample_test_poses

    skeleton = parse_pab(pab_bytes(RIG), "rig.pab")
    clip = parse_paa(_clip(0xA2000001))
    deltas = sample_test_poses(skeleton, {"Idle": clip}).poses["Idle"]
    frame = clip.duration * 30.0 * SAMPLE_AT
    rest = world_matrices(skeleton, _rest_clip(clip), 0.0)
    posed = world_matrices(skeleton, clip, frame)
    child = 2  # Bip01 L UpperArm, below the animated spine
    moved = matrix_multiply(rest[child], tuple(deltas[skeleton.bones[child].name]))
    assert moved[12:15] == pytest.approx(posed[child][12:15], abs=1e-5)
    assert posed[child][12:15] != pytest.approx(rest[child][12:15], abs=1e-3)


def test_the_hub_serves_character_and_dmm_targets(tmp_path):
    from cdmw.blender_addon.cdmw_blender_bridge.core import registry
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from tests.blender_bridge_helpers import FakeBlender

    bodies, _index = _archive(tmp_path)
    bodies._dmm_library = lambda: SimpleNamespace(mods=())
    hub = BlenderBridgeHub(tmp_path / "ws", resolve_body=bodies.resolve, list_targets=bodies.targets,
                           alive=lambda pid: True)
    try:
        peer = FakeBlender(hub.link.root, hub.link.link_id)
        peer.hello()
        hub.poll()
        for target in CHARACTER_RIGS:
            peer.mailbox.send("rig_pull_request", {"target": target})
            assert [e["kind"] for e in hub.poll()] == ["rig_sent"], target
            assert peer.receive()[-1]["body"]["target"] == target
        row = next(r for r in registry.read_registry(hub.link.bridge_root) if r["link_id"] == hub.link.link_id)
        assert row["targets"][:3] == list(CHARACTER_RIGS)
    finally:
        hub.close()


# -- live CDMW -> Blender texture updates ----------------------------------------------

def test_a_finished_texture_edit_reaches_a_linked_blender(tmp_path, monkeypatch):
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication

    from cdmw.ui.mesh_editor import blender_bridge_flow as flow
    from cdmw.ui.mesh_editor.textures_panel import TexturePartGroup, TextureRow

    app = QApplication.instance() or QApplication([])
    sent = []
    link = SimpleNamespace(status=SimpleNamespace(state="connected"),
                           package={"parts": [{"asset_id": "coat", "part_index": 0, "source_part_index": 2,
                                               "name": "Panel"}, {"part_index": 1, "name": "Panel"}]})
    controller = SimpleNamespace(link=link, send_texture_update=lambda entries, **kw: sent.append(entries))
    live = SimpleNamespace(sources={"aa": SimpleNamespace(role="BaseColor", users=("Panel (coat.pac)",)),
                                    "mm": SimpleNamespace(role="Material", users=("Coat",))})
    groups = [
        TexturePartGroup(i, "Panel", "coat.pac", (TextureRow(key, "base_color", "", "", source_sha256=key),))
        for i, key in [(1, "bb"), (2, "aa")]
    ]
    tab = SimpleNamespace(standalone_rust_authoring_session=SimpleNamespace(blender_bridge=controller),
                          _textures_panel=lambda: SimpleNamespace(groups=groups),
                          _live_texture_updates=live)
    image = QImage(4, 2, QImage.Format.Format_RGBA8888)
    image.fill(QColor(200, 30, 10, 255))
    monkeypatch.setattr(flow, "TEXTURE_PUSH_DELAY_MS", 10)
    assert flow.forward_texture_edit(tab, "aa", image)
    assert flow.forward_texture_edit(tab, "aa", image)  # debounced into one send
    assert not flow.forward_texture_edit(tab, "mm", image)  # the game's material map is not glTF's
    deadline = time.monotonic() + 5
    while not sent and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert len(sent) == 1 and [(e["role"], e["part_index"]) for e in sent[0]] == [("albedo", 0)]
    assert sent[0][0]["asset_id"] == "coat"
    assert sent[0][0]["rgba"].shape == (2, 4, 4) and tuple(sent[0][0]["rgba"][0, 0]) == (200, 30, 10, 255)
    assert flow.forward_texture_edit(tab, "aa", image)
    link.package = {"parts": []}
    flow._flush_textures(tab)
    assert len(sent) == 1
    link.status.state = "blender_closed"
    assert not flow.forward_texture_edit(tab, "aa", image)


# -- Docked Textures Undo, against the real Texture Editor -------------------------------

def test_blender_textures_land_in_the_real_texture_editor_as_one_undo_step(tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication, QWidget

    from cdmw.ui.mesh_editor.blender_bridge_flow import apply_textures_to_dock
    from cdmw.ui.mesh_editor.shared_edit_history import SharedEditHistory
    from cdmw.ui.mesh_editor.texture_tools_dock import LiveTextureTarget, MeshEditorTextureTools
    from cdmw.ui.texture_editor_tab import TextureEditorTab

    app = QApplication.instance() or QApplication([])
    decoded = tmp_path / "decoded.png"
    Image.fromarray(np.full((2, 4, 4), [20, 40, 60, 255], dtype=np.uint8), mode="RGBA").save(decoded)
    from_blender = tmp_path / "albedo.png"
    Image.fromarray(np.full((2, 4, 4), [210, 90, 30, 255], dtype=np.uint8), mode="RGBA").save(from_blender)
    parent = QWidget()
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    dock = MeshEditorTextureTools(parent, settings=settings, base_dir=tmp_path, editor_factory=lambda d: TextureEditorTab(
        settings=settings, base_dir=tmp_path, get_png_root=lambda: "", parent=d))
    try:
        history = SharedEditHistory()
        dock.shared_history = history
        dock.open_target(LiveTextureTarget(session_id="s", source_path=str(decoded), source_sha256="ab" * 32,
                                           channel="BaseColor", display_name="coat_d.dds",
                                           game_path="character/texture/coat_d.dds"))
        deadline = time.monotonic() + 5.0
        while (dock.editor.document is None or not dock.editor.history_snapshots) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        editor = dock.editor
        before = editor._current_composite_rgba().copy()
        tab = SimpleNamespace(standalone_workspace=SimpleNamespace(texture_tools_dock=dock))
        assert apply_textures_to_dock(tab, [{"key": "asset:0:albedo", "path": str(from_blender)}]) == []
        app.processEvents()
        assert tuple(editor._current_composite_rgba()[0, 0]) == (210, 90, 30, 255)
        assert editor.history_index == 1
        step = history.next_undo()
        assert step is not None and step.kind == "texture"
        editor.undo()
        app.processEvents()
        assert editor.history_index == 0
        assert np.array_equal(editor._current_composite_rgba(), before)
        editor.redo()
        app.processEvents()
        assert tuple(editor._current_composite_rgba()[0, 0]) == (210, 90, 30, 255)
    finally:
        if dock.editor is not None and hasattr(dock.editor, "shutdown"):
            dock.editor.shutdown()
        dock.deleteLater()
        parent.deleteLater()
        app.processEvents()


# -- ArchiveMeshCatalog search & tagged GLB pull ----------------------------------------

def test_archive_mesh_catalog_searches_by_token_display_name_and_extension(tmp_path):
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog

    bodies, _index = _archive(tmp_path)
    bodies._index.files["weapon/sword_CantaBlade_01.pam"] = b"pam"
    bodies._index.by_path["weapon/sword_CantaBlade_01.pam"] = [SimpleNamespace(path="weapon/sword_CantaBlade_01.pam")]
    bodies._index.files["world/rock_01.pamlod"] = b"lod"
    bodies._index.by_path["world/rock_01.pamlod"] = [SimpleNamespace(path="world/rock_01.pamlod")]

    catalog = ArchiveMeshCatalog(
        bodies,
        display_names={"weapon/sword_cantablade_01.pam": "Vow of the Dead King"},
    )
    assert catalog.status()["archives_loaded"] is True
    assert catalog.search_meshes("", ext="all")["total"] >= 5
    by_display = catalog.search_meshes("Dead King", ext=".pam")
    assert [r["path"] for r in by_display["results"]] == ["weapon/sword_cantablade_01.pam"]
    assert by_display["results"][0]["display_name"] == "Vow of the Dead King"
    by_camel = catalog.search_meshes("canta blade")
    assert [r["path"] for r in by_camel["results"]] == ["weapon/sword_cantablade_01.pam"]
    assert catalog.search_meshes("rock", ext=".pac")["results"] == []
    assert ArchiveMeshCatalog(ArchiveBodies()).search_meshes("nude")["error"] == "Load the game archives in CDMW first."


def test_archive_mesh_catalog_resolves_tagged_glb_with_skeleton_and_poses(tmp_path):
    from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog

    bodies, _index = _archive(tmp_path)
    catalog = ArchiveMeshCatalog(bodies)
    target = "character/model/1_pc/1_phm/nude/cd_phm_00_nude_00_0001.pac"
    pulled = catalog.resolve_mesh_for_bridge(target, work_dir=tmp_path / "work")
    assert isinstance(pulled, dict)
    assert pulled["source_path"] == target
    assert Path(pulled["sidecar"]).is_file()
    assert pulled["poses"] is not None and "Idle" in pulled["poses"]["poses"]
    tables = glb_verify.part_tables(pulled["prepared"].glb_bytes)
    assert tables and all(row["has_vertex_ids"] for row in tables.values())


def test_archive_mesh_catalog_searches_and_resolves_complete_character(tmp_path):
    from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog

    bodies, index = _archive(tmp_path)
    pac_a = "character/model/1_pc/1_phm/armor/cd_phm_knight_body.pac"
    pac_b = "character/model/1_pc/1_phm/armor/cd_phm_knight_boots.pac"
    app_xml = "character/model/1_pc/1_phm/cd_phm_knight.app_xml"
    index.files[pac_a] = _body_pac()
    index.by_path[pac_a] = [SimpleNamespace(path=pac_a)]
    index.files[pac_b] = _body_pac()
    index.by_path[pac_b] = [SimpleNamespace(path=pac_b)]
    index.files[app_xml] = (
        b"<Appearance>"
        b"<UpperBody Name=\"cd_phm_knight_body\"/>"
        b"<Shoes Name=\"cd_phm_knight_boots\"/>"
        b"</Appearance>"
    )
    index.by_path[app_xml] = [SimpleNamespace(path=app_xml)]

    catalog = ArchiveMeshCatalog(bodies)
    search = catalog.search_characters("knight")
    assert [r["path"] for r in search["results"]] == [app_xml]
    pulled = catalog.resolve_character_for_bridge(app_xml, work_dir=tmp_path / "work")
    assert isinstance(pulled, dict)
    assert pulled["character_stem"] == "cd_phm_knight"
    assert len(pulled["prepared"]) == 2
    assert set(pulled["asset_sources"].values()) == {pac_a, pac_b}
    assert pulled["poses"] is not None and "Idle" in pulled["poses"]["poses"]
    for prep in pulled["prepared"]:
        tables = glb_verify.part_tables(prep.glb_bytes)
        assert tables and all(row["has_vertex_ids"] for row in tables.values())


def test_archive_mesh_catalog_searches_and_resolves_animation_glb(tmp_path):
    from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog

    bodies, _index = _archive(tmp_path)
    catalog = ArchiveMeshCatalog(bodies)
    found = catalog.search_animations("idle")
    target = "character/motion/1_pc/1_phm/cd_phm_longsword_01_01_normal_stand_idle_000.paa"
    assert [r["path"] for r in found["results"]] == [target]

    pulled = catalog.resolve_animation_for_bridge(target, work_dir=tmp_path / "work")
    assert isinstance(pulled, dict)
    assert pulled["source_path"] == target
    assert "1_phm" in pulled["skeleton_path"]
    assert pulled["frame_end"] >= 1
    glb_path = Path(pulled["glb_path"])
    assert glb_path.is_file()
    doc, _ = glb_verify.parse_glb(glb_path.read_bytes())
    assert doc.get("animations")


def test_catalog_search_assets_categories_and_hide_lods(tmp_path):
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog

    bodies, index = _archive(tmp_path)
    extra = {
        "weapon/sword_hero_01.pac": _body_pac(),
        "character/model/1_pc/1_phm/armor/cd_phm_knight_chest.pac": _body_pac(),
        "character/model/1_pc/1_phm/hair/cd_phm_hair_01.pac": _body_pac(),
        "character/model/2_npc/guard_01.pac": _body_pac(),
        "character/model/1_pc/1_phm/cd_phm_starter.app_xml": b"<Appearance/>",
    }
    for path, data in extra.items():
        index.files[path] = data
        index.by_path[path] = [SimpleNamespace(path=path)]

    catalog = ArchiveMeshCatalog(bodies)
    hidden = catalog.search_assets("", kind="mesh", hide_lods=True)
    shown = catalog.search_assets("", kind="mesh", hide_lods=False)
    assert all("_lod_" not in row["path"].lower() for row in hidden["results"])
    assert any("_lod_" in row["path"].lower() for row in shown["results"])

    assert [r["path"] for r in catalog.search_assets("", kind="mesh", category="weapons")["results"]] == [
        "weapon/sword_hero_01.pac"
    ]
    assert [r["path"] for r in catalog.search_assets("", kind="mesh", category="hair")["results"]] == [
        "character/model/1_pc/1_phm/hair/cd_phm_hair_01.pac"
    ]
    assert [r["path"] for r in catalog.search_assets("", kind="mesh", category="npcs")["results"]] == [
        "character/model/2_npc/guard_01.pac"
    ]
    outfit_paths = [r["path"] for r in catalog.search_assets("", kind="mesh", category="outfits")["results"]]
    assert "character/model/1_pc/1_phm/armor/cd_phm_knight_chest.pac" in outfit_paths
    assert [r["path"] for r in catalog.search_assets("", kind="character", category="characters")["results"]] == [
        "character/model/1_pc/1_phm/cd_phm_starter.app_xml"
    ]
    assert catalog.search_assets("", kind="animation", category="animations")["total"] >= 2


def test_catalog_resolves_local_pac_paa_and_cdmw_files(tmp_path):
    import zipfile
    from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog

    bodies, _index = _archive(tmp_path)
    catalog = ArchiveMeshCatalog(bodies)
    local_dir = tmp_path / "local"
    local_dir.mkdir()
    pac_path = local_dir / "custom_armor.pac"
    pac_path.write_bytes(_body_pac())
    pab_path = local_dir / "phm_01.pab"
    pab_path.write_bytes(pab_bytes(RIG))
    paa_path = local_dir / "custom_idle.paa"
    paa_path.write_bytes(_clip(0xA2000001))
    cdmw_path = local_dir / "custom_pack.cdmw"
    with zipfile.ZipFile(cdmw_path, "w") as zf:
        zf.writestr("mesh/inside_pack.pac", _body_pac())

    pulled_pac = catalog.resolve_local_file_for_bridge(str(pac_path), work_dir=tmp_path / "work")
    assert isinstance(pulled_pac, dict)
    assert pulled_pac["kind"] == "pulled_mesh"
    assert glb_verify.part_tables(pulled_pac["prepared"].glb_bytes)

    pulled_cdmw = catalog.resolve_local_file_for_bridge(str(cdmw_path), work_dir=tmp_path / "work")
    assert isinstance(pulled_cdmw, dict)
    assert pulled_cdmw["kind"] == "pulled_mesh"

    pulled_paa = catalog.resolve_local_file_for_bridge(str(paa_path), work_dir=tmp_path / "work")
    assert isinstance(pulled_paa, dict)
    assert pulled_paa["kind"] == "pulled_animation"
    doc, _ = glb_verify.parse_glb(Path(pulled_paa["glb_path"]).read_bytes())
    assert doc.get("animations")


def test_catalog_prefers_modelproperty_pac_xml_over_sibling(tmp_path, monkeypatch):
    from cdmw.modding import pac_xml_profiles
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog

    bodies, index = _archive(tmp_path)
    pac_path = "character/model/1_pc/1_phm/armor/cd_phm_knight_chest.pac"
    prop_xml = "character/modelproperty/1_pc/1_phm/armor/cd_phm_knight_chest.pac_xml"
    sib_xml = "character/model/1_pc/1_phm/armor/cd_phm_knight_chest.pac_xml"
    index.files[prop_xml] = b"<ModelProperty source='modelproperty'/>"
    index.by_path[prop_xml] = [SimpleNamespace(path=prop_xml)]
    index.files[sib_xml] = b"<ModelProperty source='sibling'/>"
    index.by_path[sib_xml] = [SimpleNamespace(path=sib_xml)]

    seen = []
    monkeypatch.setattr(pac_xml_profiles, "parse_pac_xml_profile", lambda data, *_: seen.append(str(data)) or SimpleNamespace(wrappers=()))
    catalog = ArchiveMeshCatalog(bodies)
    mesh = SimpleNamespace(submeshes=[])
    catalog._attach_pac_xml_textures(SimpleNamespace(path=pac_path), mesh, index, tmp_path / "tex")
    assert seen == ["<ModelProperty source='modelproperty'/>"]

    del index.files[prop_xml]
    del index.by_path[prop_xml]
    catalog._attach_pac_xml_textures(SimpleNamespace(path=pac_path), mesh, index, tmp_path / "tex")
    assert seen == ["<ModelProperty source='modelproperty'/>", "<ModelProperty source='sibling'/>"]
