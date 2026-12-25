"""Slice 3: role-mapped texture sync, the Live Link chain and the blender_bridge_* MCP tools.

T0 rules, T1 fake-peer and stub-tab tests, and T2 real-Blender texture round
trips (set CDMW_TEST_BLENDER_EXE).
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from cdmw.blender_addon.cdmw_blender_bridge.core import textures as rules
from cdmw.services.blender_bridge.controller import BlenderBridgeController
from tests.blender_bridge_helpers import FakeBlender, blender_executable, publish_link, run_driver
from tests.test_blender_bridge_link import fake_blender_exe, run


# -- T0: the one green-channel flip -------------------------------------------------

def test_the_normal_flip_is_symmetric_and_only_for_normals():
    rng = np.random.default_rng(3)
    data = rng.integers(0, 256, size=4 * 37, dtype=np.uint8).tobytes()
    flipped = rules.flip_green_rgba(data)
    assert rules.flip_green_rgba(flipped) == data
    reference = np.frombuffer(data, dtype=np.uint8).reshape(-1, 4).copy()
    reference[:, 1] = 255 - reference[:, 1]
    assert flipped == reference.tobytes()
    assert rules.needs_flip("normal", rules.OPENGL) and not rules.needs_flip("normal", rules.DIRECTX)
    assert not rules.needs_flip("albedo", rules.OPENGL)
    assert rules.to_space(data, "normal", rules.OPENGL, rules.DIRECTX) == flipped
    assert rules.to_space(rules.to_space(data, "normal", rules.DIRECTX, rules.OPENGL), "normal",
                          rules.OPENGL, rules.DIRECTX) == data
    with pytest.raises(ValueError):
        rules.flip_green_rgba(b"\0\0\0")
    assert set(rules.BRIDGE_ROLES) <= {"albedo", "roughness_metallic", "normal", "emissive", "alpha_cutout"}


# -- T1: Review, Docked Textures and Blender reload ----------------------------------

@pytest.fixture
def linked(tmp_path):
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    source, service, session = _open_exact_session(tmp_path / "session")
    controller = BlenderBridgeController(tmp_path / "ws", launch=lambda command: 4242, alive=lambda pid: True)
    session.blender_bridge = controller
    run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    peer = FakeBlender(controller.link.root, controller.link.link_id)
    peer.hello()
    controller.poll()
    peer.receive()
    yield session, controller, peer
    controller.close()
    if not session.closed:
        session.cancel()
    service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


def _send_with_texture(peer, tmp_path, role="albedo", color=(200, 10, 20, 255), *, part=0, corrupt=False,
                       glb_data=None):
    from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

    folder = peer.root / "returns" / "tex"
    folder.mkdir(parents=True, exist_ok=True)
    glb = folder / "asset.glb"
    glb.write_bytes(peer.original_glb() if glb_data is None else glb_data)
    png = folder / f"{role}.png"
    Image.new("RGBA", (2, 2), color).save(png)
    if corrupt:
        png.write_bytes(png.read_bytes()[:24])
    files = [protocol.file_ref(peer.root, glb, role="asset", asset_id="asset"),
             protocol.file_ref(peer.root, png, role="texture", texture_role=role, asset_id="asset", part_index=part)]
    return peer.mailbox.send("return_ready", {"route": "edit", "files": files, "generation": peer.generation,
                                              "include_textures": True})


@pytest.mark.parametrize("part,corrupt", [(17, False), (0, True)])
def test_refuse_unknown_texture_part_or_unreadable_png_before_apply(linked, tmp_path, part, corrupt):
    session, controller, peer = linked
    before = session.shadow_service.session_view(session.shadow_session_id).revision
    _send_with_texture(peer, tmp_path, part=part, corrupt=corrupt)
    controller.poll()
    assert run(session, "blender_bridge_review")["result"]["outcome"] == "refused"
    assert session.shadow_service.session_view(session.shadow_session_id).revision == before
    assert controller.take_after_apply() is None


def _texture_context(tmp_path):
    import hashlib
    from cdmw.ui.mesh_editor.live_texture_updates import rgba8_dds_bytes
    from cdmw.ui.mesh_editor.textures_panel import TexturePartGroup, TextureRow

    path = tmp_path / "source.dds"
    path.write_bytes(rgba8_dds_bytes(2, 2, bytes((15, 25, 35, 255)) * 4))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    row = TextureRow("coat", "base_color", "character/coat.dds", str(path), source_sha256=sha, in_renderer=False)
    return "document", {0: TexturePartGroup(0, "Panel", "coat.pac", (row,))}, {}


def test_a_texture_return_pauses_fast_apply_and_requires_a_document(linked, tmp_path):
    session, controller, peer = linked
    run(session, "blender_bridge_fast_apply", {"enabled": True})
    _send_with_texture(peer, tmp_path)
    controller.poll()
    review = run(session, "blender_bridge_review")["result"]
    assert review["outcome"] == "review" and "TEXTURE_OVERWRITE" in review["pause_reasons"]
    state = review["blender_bridge"]["review"]
    assert state["textures"] == [{"part_index": 0, "role": "albedo"}] and state["live_link"] is False
    with pytest.raises(Exception, match="mesh document is unavailable"):
        run(session, "blender_bridge_apply", {"token": state["token"]})
    result = run(session, "blender_bridge_apply", {
        "token": state["token"], "_texture_context": _texture_context(tmp_path),
    })["result"]
    rows = result["blender_bridge_textures"]
    assert [row["key"] for row in rows] == ["asset:0:albedo"]
    assert rows[0]["part_name"] == peer.package["parts"][0]["name"]
    assert controller.link.private_root in Path(rows[0]["path"]).parents
    assert result["blender_bridge_live_edit"] is False


class StubDock:
    def __init__(self, targets):
        self._targets = {index: target for index, target in enumerate(targets)}
        self.synced = []

    def sync_external_texture_edit(self, session_id, source_sha256, rgba, *, label):
        self.synced.append((session_id, source_sha256, rgba.shape, tuple(rgba[0, 0]), label))
        return True


def test_docked_textures_take_one_matching_target_and_refuse_the_rest(tmp_path):
    from cdmw.ui.mesh_editor.blender_bridge_flow import apply_textures_to_dock

    png = tmp_path / "albedo.png"
    Image.new("RGBA", (3, 2), (9, 8, 7, 255)).save(png)
    target = SimpleNamespace(channel="base", session_id="s", source_sha256="ab" * 32)
    dock = StubDock([target, SimpleNamespace(channel="normal", session_id="s", source_sha256="cd" * 32)])
    tab = SimpleNamespace(standalone_workspace=SimpleNamespace(texture_tools_dock=dock))
    rows = [{"key": "asset:0:albedo", "path": str(png)}, {"key": "asset:0:emissive", "path": str(png)}]
    problems = apply_textures_to_dock(tab, rows)
    assert dock.synced == [("s", "ab" * 32, (2, 3, 4), (9, 8, 7, 255), "Blender texture")]
    assert len(problems) == 1 and problems[0].startswith("emissive: open that texture")
    two = StubDock([target, SimpleNamespace(channel="base_color", session_id="s", source_sha256="ef" * 32)])
    problems = apply_textures_to_dock(SimpleNamespace(standalone_workspace=SimpleNamespace(texture_tools_dock=two)),
                                      rows[:1])
    assert two.synced == [] and "Close all but one" in problems[0]


def test_return_targets_the_original_part_and_document_even_with_only_one_open_texture(tmp_path):
    from cdmw.ui.mesh_editor.blender_bridge_flow import apply_textures_to_dock
    from cdmw.ui.mesh_editor.textures_panel import TexturePartGroup, TextureRow

    png = tmp_path / "albedo.png"
    Image.new("RGBA", (2, 2)).save(png)
    returned = [{"key": "asset:0:albedo", "path": str(png), "part_name": "Panel", "source_part_index": 2}]
    groups = [TexturePartGroup(0, "Panel", "coat.pac"), TexturePartGroup(2, "Panel", "belt.pac")]
    coat = SimpleNamespace(channel="base", session_id="current", source_sha256="coat", users=("Panel (coat.pac)",))
    belt = SimpleNamespace(channel="base", session_id="current", source_sha256="belt", users=("Panel (belt.pac)",))
    old = SimpleNamespace(channel="base", session_id="previous", source_sha256="old", users=belt.users)
    dock = StubDock([coat])
    tab = SimpleNamespace(_texture_tools_panel=lambda: dock, _textures_panel=lambda: SimpleNamespace(groups=groups),
                          _live_texture_session_id=lambda: "current")
    assert apply_textures_to_dock(tab, returned)
    assert not dock.synced
    dock = StubDock([SimpleNamespace(channel="base", session_id="current", source_sha256="unknown", users=())])
    assert str(png) in apply_textures_to_dock(tab, returned)[0]
    assert not dock.synced
    dock = StubDock([coat, old, belt])
    assert not apply_textures_to_dock(tab, returned)
    assert [row[1] for row in dock.synced] == ["belt"]

    # Two parts in one file can also share their display name.
    groups[:] = [
        TexturePartGroup(i, "Panel", "coat.pac", (TextureRow(key, "base_color", "", "", source_sha256=key),))
        for i, key in [(0, "coat"), (2, "lining")]
    ]
    dock = StubDock([coat])
    assert apply_textures_to_dock(tab, returned)
    assert not dock.synced
    lining = SimpleNamespace(channel="base", session_id="current", source_sha256="lining", users=coat.users)
    dock = StubDock([coat, lining])
    assert not apply_textures_to_dock(tab, returned)
    assert [row[1] for row in dock.synced] == ["lining"]


def test_cdmw_sends_texture_only_updates_to_blender(linked):
    session, controller, peer = linked
    rgba = np.zeros((2, 2, 4), dtype=np.uint8)
    rgba[..., 0] = 255
    rgba[..., 3] = 255
    controller.send_texture_update([{"role": "albedo", "part_index": 0, "rgba": rgba}])
    message = peer.receive()[-1]
    assert message["type"] == "texture_update"
    ref = message["body"]["files"][0]
    assert ref["texture_role"] == "albedo" and ref["normal_space"] == "directx"
    from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

    with Image.open(protocol.resolve_payload(peer.root, ref)) as image:
        assert image.getpixel((0, 0)) == (255, 0, 0, 255)


def test_live_edit_is_unavailable_in_this_build(linked, tmp_path):
    from cdmw.services.blender_bridge import live_link
    from cdmw.ui.mesh_editor.blender_bridge_flow import _hub_live_preview

    session, controller, peer = linked
    assert live_link.live_link_available() is False
    assert "unavailable" in live_link.preview_in_live_edit(None).casefold()
    assert _hub_live_preview() == live_link.preview_in_live_edit(None)
    _send_with_texture(peer, tmp_path)
    controller.poll()
    review = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]
    assert review["live_link"] is False
    result = run(session, "blender_bridge_apply", {
        "token": review["token"], "_texture_context": _texture_context(tmp_path),
    })["result"]
    assert result["blender_bridge_live_edit"] is False


# -- MCP -------------------------------------------------------------------------------

def test_the_blender_bridge_tools_are_typed_and_send_the_panel_commands(monkeypatch):
    from cdmw.mcp import mesh_edit_tools
    from cdmw.mcp.blender_bridge_tools import blender_bridge_tools
    from cdmw.mcp.names import EDIT, READ, wire_name
    from cdmw.mcp.schema import validate_arguments
    from cdmw.mcp.server import ToolCall

    tools = {tool.name: tool for tool in blender_bridge_tools()}
    read_only = {f"blender_bridge.{n}" for n in ("status", "hub_status", "pulled_assets", "inspect_provenance",
                                                 "find", "scene", "scene_fit")}
    assert set(tools) == {
        f"blender_bridge.{n}"
        for n in ("status", "hub_status", "pulled_assets", "inspect_provenance",
                  "edit", "review", "apply", "discard", "update_blender", "fast_apply",
                  "find", "scene", "scene_fit", "scene_add", "scene_show", "scene_restore")
    }
    assert "blender_bridge.install" not in tools  # the user's Blender profile stays the user's click
    assert all(tools[name].effect == READ for name in read_only)
    assert all(tool.effect == EDIT for name, tool in tools.items() if name not in read_only)
    assert wire_name("blender_bridge.apply") == "blender_bridge_apply"
    sent = []
    monkeypatch.setattr(mesh_edit_tools, "_send_output", lambda call, command, arguments: sent.append(
        (command, arguments)) or {"done": True})
    monkeypatch.setattr("cdmw.mcp.blender_bridge_tools._state", lambda call: {"link": "connected"})
    apply = tools["blender_bridge.apply"]
    arguments = validate_arguments({"token": "abcdef0123456789", "choice": "apply_blender"}, apply.input_schema)
    outcome = apply.handler(ToolCall(apply, arguments, SimpleNamespace()))
    assert sent == [("blender_bridge_apply", {"token": "abcdef0123456789", "choice": "apply_blender"})]
    assert outcome["blender_bridge"] == {"link": "connected"}
    with pytest.raises(Exception):
        validate_arguments({"token": "short"}, apply.input_schema)
    fast = tools["blender_bridge.fast_apply"]
    fast.handler(ToolCall(fast, validate_arguments({"enabled": True}, fast.input_schema), SimpleNamespace()))
    assert sent[-1] == ("blender_bridge_fast_apply", {"enabled": True})


# -- T2: real Blender -------------------------------------------------------------

@pytest.mark.parametrize("shared", [False, True])
def test_working_copies_preserve_source_selection_and_pending_paint(tmp_path, shared):
    blender_executable()
    from tests.test_mesh_interchange_authoring import authored_mesh

    mesh = authored_mesh(tmp_path / "source")
    source = tmp_path / "source" / "baseColorTexture.png"
    Image.new("RGBA", (2048, 512), (185, 90, 50, 255)).save(source)
    link, _prepared = publish_link(tmp_path / "ws", mesh)
    facts = run_driver(tmp_path / "blender", None, [
        {"do": "resize_textures", "limit": 512, "shared": shared},
        {"do": "resize_textures", "limit": 1024},
        {"do": "resize_textures", "limit": 0},
        {"do": "resize_textures", "limit": 512},
        {"do": "paint_role", "role": "albedo", "rgba": [19, 38, 57, 255]},
        {"do": "resize_textures", "limit": 0},
    ], link_root=link.root, link_id=link.link_id)
    changes = facts["resizes"]
    assert [r["selected"] for r in changes] == [[512, 128], [1024, 256], [2048, 512], [512, 128], [512, 128]]
    if shared:
        assert all(r["other"] == [2048, 512] for r in changes)
    assert all(r["count"] == 1 and not r["dirty"] for r in changes[:-1])
    assert changes[-1]["skipped"] == 1 and changes[-1]["dirty"] == ["asset"]


def test_resizing_alone_never_sends_lower_resolution_paint(tmp_path):
    blender_executable()
    from tests.test_mesh_interchange_authoring import authored_mesh

    mesh = authored_mesh(tmp_path / "source")
    Image.new("RGBA", (1024, 512), (80, 90, 50, 255)).save(tmp_path / "source" / "baseColorTexture.png")
    link, _prepared = publish_link(tmp_path / "ws", mesh)
    facts = run_driver(tmp_path / "blender", None, [
        {"do": "resize_textures", "limit": 512},
        {"do": "move", "vertices": [0], "dx": 0.02},
        {"do": "send", "route": "edit", "include_textures": True},
    ], link_root=link.root, link_id=link.link_id)
    assert facts["resizes"][0]["selected"] == [512, 256]
    link.poll()
    files = link.return_waiting["body"]["files"]
    assert files and not any(row.get("texture_role") for row in files)


@pytest.mark.parametrize("send_paint", [False, True])
def test_unsent_edits_during_review_are_in_the_next_send(tmp_path, send_paint):
    blender_executable()
    from tests.test_mesh_interchange_authoring import authored_mesh

    mesh = authored_mesh(tmp_path / "source")
    link, _prepared = publish_link(tmp_path / "ws", mesh)
    reply = tmp_path / "applied.json"
    reply.write_text(json.dumps({"outcome": "applied", "synced_revision": 1}), encoding="utf-8")
    facts = run_driver(tmp_path / "blender", None, [
        {"do": "paint_role", "role": "albedo", "rgba": [200, 30, 10, 255]},
        {"do": "send", "route": "edit", "include_textures": send_paint},
        *([
            {"do": "move", "vertices": [0], "dx": 0.02},
            {"do": "paint_role", "role": "albedo", "rgba": [10, 30, 200, 255]},
        ] if send_paint else []),
        {"do": "inject_message", "type": "return_result", "body": str(reply)},
        {"do": "pump"}, {"do": "collections"},
        {"do": "send", "route": "edit", "include_textures": True},
    ], link_root=link.root, link_id=link.link_id)
    assert facts["dirty"] == ["asset"]
    link.poll()
    files = link.return_waiting["body"]["files"]
    png = next(row for row in files if row.get("texture_role") == "albedo")
    with Image.open(link.root / png["path"]) as image:
        assert image.getpixel((0, 0)) == ((10, 30, 200, 255) if send_paint else (200, 30, 10, 255))


def test_blender_texture_sync_round_trips_both_ways(tmp_path):
    blender_executable()
    from cdmw.services.blender_bridge.returns import stage_return
    from tests.test_mesh_interchange_authoring import authored_mesh

    mesh = authored_mesh(tmp_path / "source")
    link, _prepared = publish_link(tmp_path / "ws", mesh, part_facts=[{"normal_space": "directx"}])
    red = tmp_path / "red.png"
    Image.new("RGBA", (4, 4), (255, 0, 0, 255)).save(red)
    from cdmw.blender_addon.cdmw_blender_bridge.core.protocol import file_ref

    texture_folder = link.root / "textures" / "manual"
    texture_folder.mkdir(parents=True)
    staged_red = texture_folder / "albedo.png"
    staged_red.write_bytes(red.read_bytes())
    body = {"files": [file_ref(link.root, staged_red, role="texture", texture_role="albedo", asset_id="asset",
                               part_index=0, normal_space="directx")]}
    (tmp_path / "texture_update.json").write_text(json.dumps(body))
    facts = run_driver(tmp_path / "blender", None, [
        {"do": "image_facts"},
        {"do": "paint_role", "role": "albedo", "rgba": [10, 200, 30, 255]},
        {"do": "new_normal_image", "rgba": [128, 200, 255, 255]},
        {"do": "send", "route": "edit", "include_textures": True},
        {"do": "inject_message", "type": "texture_update", "body": str(tmp_path / "texture_update.json")},
        {"do": "pump"}, {"do": "image_facts"},
    ], link_root=link.root, link_id=link.link_id)
    first, last = facts["images"]
    assert {"albedo", "normal", "roughness_metallic", "emissive"} <= set(first)
    # CDMW's red texture replaced the pixels of the same image datablock; the mesh did not move.
    assert last["albedo"]["name"] == first["albedo"]["name"] and last["albedo"]["first"] == [255, 0, 0, 255]
    assert facts["vertex0"][0] == facts["vertex0"][1]
    link.poll()
    staged = stage_return(link.root, link.private_root, link.return_waiting, link.package)
    roles = {key.split(":")[2]: path for key, path in staged.textures.items()}
    assert set(roles) == {"albedo", "normal"}  # unchanged images stay in Blender
    with Image.open(roles["albedo"]) as image:
        assert image.getpixel((0, 0)) == (10, 200, 30, 255)
    with Image.open(roles["normal"]) as image:
        # Blender's OpenGL bake reached CDMW as DirectX: green flipped once.
        assert image.getpixel((0, 0)) == (128, 55, 255, 255)


def test_preview_core_dds_and_material_layers_embed_into_editable_glb_and_preserve_live_overrides(tmp_path):
    from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify
    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.modding.mesh_interchange_materials import interchange_material
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.services.blender_bridge.package import normal_space_for_submesh
    from cdmw.services.mesh_interchange_export import _strip_submesh_textures

    pkg_dir = tmp_path / "pc_pkg"
    pkg_dir.mkdir()
    base0 = tmp_path / "base0.png"
    norm0 = tmp_path / "norm0.png"
    mask0 = tmp_path / "char_ma.png"
    layer1 = tmp_path / "layer1.png"
    Image.new("RGBA", (4, 4), (200, 50, 40, 255)).save(base0)
    Image.new("RGBA", (4, 4), (128, 128, 255, 255)).save(norm0)
    Image.new("RGBA", (4, 4), (10, 20, 30, 255)).save(mask0)
    Image.new("RGBA", (4, 4), (220, 220, 220, 255)).save(layer1)

    sub0 = SubMesh(
        name="armor_part",
        material="CD_Metal_01",
        texture="CD_Metal_01",
        vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
        normals=[(0.0, 0.0, 1.0)] * 3,
        uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
        faces=[(0, 1, 2)],
    )
    shared_overrides0 = {
        "preview_core_material_source": {
            "package": str(pkg_dir),
            "batch": {
                "dds_textures": {
                    "base": {"source_path": str(base0), "archive_path": "character/texture/cd_metal_01.dds"},
                    "normal": {"source_path": str(norm0), "archive_path": "character/texture/cd_metal_01_n.dds"},
                    "material": {
                        "source_path": str(mask0),
                        "archive_path": "character/texture/cd_metal_01_ma.dds",
                        "packed_channels": "",
                    },
                },
                "material_layers": [],
            },
        }
    }
    sub0.preview_native_material_overrides = shared_overrides0

    sub1 = SubMesh(
        name="belt_part",
        material="CD_PHM_00_Belt",
        texture="CD_PHM_00_Belt",
        vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
        normals=[(0.0, 0.0, 1.0)] * 3,
        uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
        faces=[(0, 1, 2)],
    )
    sub1.preview_native_material_overrides = {
        "preview_core_material_source": {
            "package": str(pkg_dir),
            "batch": {
                "dds_textures": {
                    "normal": {"source_path": str(norm0), "archive_path": "character/texture/cd_belt_n.dds"},
                },
                "material_layers": [
                    {"layer_role": "base", "diffuse_source": ""},
                    {
                        "layer_role": "grime",
                        "diffuse_source": str(layer1),
                        "tint": [0.5, 0.25, 0.125, 1.0],
                    },
                ],
            },
        }
    }

    mat0 = interchange_material(sub0)
    assert Path(mat0["textures"]["baseColorTexture"]["path"]) == base0
    assert Path(mat0["textures"]["normalTexture"]["path"]) == norm0
    assert "metallicRoughnessTexture" not in mat0["textures"]
    assert normal_space_for_submesh(sub0) == "opengl"

    mat1 = interchange_material(sub1)
    assert Path(mat1["textures"]["baseColorTexture"]["path"]) == layer1
    assert mat1["pbrMetallicRoughness"]["baseColorFactor"][:3] == [0.5, 0.25, 0.125]

    mesh = ParsedMesh(path="armor.pac", format="pac", submeshes=[sub0, sub1], has_uvs=True)
    exported = export_glb(mesh, tmp_path / "out", "armor")
    glb_path = exported[0]
    doc, _bin = glb_verify.parse_glb(Path(glb_path).read_bytes())
    assert len(doc.get("images", ())) >= 3
    assert len(doc.get("textures", ())) >= 3

    _strip_submesh_textures(sub0)
    assert "preview_core_material_source" in shared_overrides0
    assert "preview_core_material_source" not in sub0.preview_native_material_overrides


def test_edit_in_blender_falls_back_to_archive_pac_xml_textures_when_preview_paths_blank(tmp_path):
    import io
    from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify
    from cdmw.services.mesh_interchange_export import _strip_submesh_textures
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    _source, service, session = _open_exact_session(tmp_path / "session")
    try:
        shadow_sess = session.shadow_service._session(session.shadow_session_id)
        for sub in shadow_sess.working_mesh.submeshes:
            _strip_submesh_textures(sub)

        # Build a valid 2x2 RGBA DDS in memory using Pillow or raw uncompressed DDS header.
        png_buf = io.BytesIO()
        Image.new("RGBA", (2, 2), (180, 40, 20, 255)).save(png_buf, format="PNG")
        dds_bytes = png_buf.getvalue()

        mesh_path = str(shadow_sess.working_mesh.path).replace("\\", "/").strip("/")
        xml_path = str(Path(mesh_path).with_suffix(".pac_xml")).replace("\\", "/")
        mat_name = str(shadow_sess.working_mesh.submeshes[0].material or shadow_sess.working_mesh.submeshes[0].name or "mat0")
        xml_text = (
            f'<ModelProperty><Material name="{mat_name}">'
            f'<Texture name="_baseColorTexture" path="character/texture/{mat_name}.dds"/>'
            f"</Material></ModelProperty>"
        ).encode("utf-8")
        tex_path = f"character/texture/{mat_name}.dds".lower()

        entries = {
            xml_path.lower(): SimpleNamespace(path=xml_path, extension=".pac_xml", size=len(xml_text)),
            tex_path: SimpleNamespace(path=tex_path, extension=".dds", size=len(dds_bytes)),
        }
        payloads = {xml_path.lower(): xml_text, tex_path: dds_bytes}

        class FakeIndex:
            by_path = {k: [v] for k, v in entries.items()}

            def active_entry(self, p):
                return entries.get(str(p or "").replace("\\", "/").strip("/").lower())

        class FakeArchiveSource:
            def open(self):
                return FakeIndex()

            def read_entry(self, entry):
                return payloads[str(entry.path).replace("\\", "/").strip("/").lower()], {}

        # Wire ArchiveBodies.read to work with FakeArchiveSource via read_archive_entry_data or direct index
        from cdmw.services.blender_bridge import controller as ctrl_mod

        orig_bodies = ctrl_mod.BlenderBridgeController._archive_texture_fallback_resolver
        controller = BlenderBridgeController(tmp_path / "ws", launch=lambda command: 4242, alive=lambda pid: True)
        session.blender_bridge = controller
        try:
            import cdmw.services.archive_read_service as ars
            orig_read = ars.read_archive_entry_data
            ars.read_archive_entry_data = lambda entry, **_kw: (payloads[str(entry.path).replace("\\", "/").strip("/").lower()], {})
            try:
                res = run(session, "blender_bridge_edit", {
                    "_blender": fake_blender_exe(tmp_path),
                    "_archive_source": FakeArchiveSource(),
                    "include_textures": True,
                })
            finally:
                ars.read_archive_entry_data = orig_read
            assert res["result"]["blender_bridge"]["link"] in {"waiting_hello", "launching", "connected"}
            glb_path = controller.link.root / "packages" / "0001" / "asset.glb"
            doc, _bin = glb_verify.parse_glb(glb_path.read_bytes())
            assert len(doc.get("images", ())) >= 1
            assert len(doc.get("textures", ())) >= 1
            assert not getattr(shadow_sess.working_mesh.submeshes[0], "texture_slots", ())
        finally:
            controller.close()
    finally:
        if not session.closed:
            session.cancel()
        service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


def test_bake_preview_core_material_composites_ver2_layers_orm_and_emissive(tmp_path):
    from cdmw.modding.material_layer_bake import bake_preview_core_material
    from cdmw.modding.mesh_interchange_materials import interchange_material
    from cdmw.modding.mesh_parser import SubMesh

    pkg = tmp_path / "pc_ver2"
    pkg.mkdir()

    # Quadrant RGB mask: top-left R, top-right G, bottom-left B, bottom-right R
    mask = np.zeros((4, 4, 4), dtype=np.uint8)
    mask[:2, :2] = (255, 0, 0, 255)
    mask[:2, 2:] = (0, 255, 0, 255)
    mask[2:, :2] = (0, 0, 255, 255)
    mask[2:, 2:] = (255, 0, 0, 255)
    mask_p = pkg / "sword_ma.png"
    Image.fromarray(mask, "RGBA").save(mask_p)

    # Grime detail mask: top row bright green -> grime applies; bottom rows zero -> clean
    mg = np.zeros((4, 4, 4), dtype=np.uint8)
    mg[0, :2] = (0, 255, 0, 255)
    mg_p = pkg / "sword_mg.png"
    Image.fromarray(mg, "RGBA").save(mg_p)

    diff_r = pkg / "layer_r.png"
    diff_g = pkg / "layer_g.png"
    diff_b = pkg / "layer_b.png"
    diff_grime = pkg / "grime_r.png"
    sp_r = pkg / "layer_r_sp.png"
    sp_g = pkg / "layer_g_sp.png"
    sp_b = pkg / "layer_b_sp.png"
    emi_p = pkg / "blade_emi.png"

    Image.new("RGBA", (2, 2), (240, 200, 120, 255)).save(diff_r)
    Image.new("RGBA", (2, 2), (180, 180, 180, 255)).save(diff_g)
    Image.new("RGBA", (2, 2), (200, 140, 80, 255)).save(diff_b)
    Image.new("RGBA", (2, 2), (30, 20, 15, 255)).save(diff_grime)
    Image.new("RGBA", (2, 2), (255, 70, 230, 255)).save(sp_r)   # rough ~0.27, metal ~0.90
    Image.new("RGBA", (2, 2), (255, 180, 30, 255)).save(sp_g)   # rough ~0.71, metal ~0.12
    Image.new("RGBA", (2, 2), (255, 110, 200, 255)).save(sp_b)  # rough ~0.43, metal ~0.78
    Image.new("RGBA", (2, 2), (255, 255, 255, 255)).save(emi_p)

    batch = {
        "base_color": [1.0, 1.0, 1.0],
        "shader_family": "SkinnedMeshEmissive_Ver2",
        "emissive_color": [0.02, 0.95, 0.62],
        "emissive_intensity": 2.5,
        "dds_textures": {
            "emissive": {"source_path": str(emi_p), "archive_path": "character/texture/sword_emi.dds"},
        },
        "material_layers": [
            {"layer_role": "base", "mask_channel": "r", "diffuse_source": ""},
            {
                "layer_role": "detail",
                "mask_channel": "r",
                "mask_parameter": "_colorBlendingMaskTexture",
                "mask_source": str(mask_p),
                "diffuse_source": str(diff_r),
                "material_source": str(sp_r),
                "tint": [0.95, 0.78, 0.25, 1.0],
                "uv_transform": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                "blend_flags": 15,
                "blend_opacity": 1.0,
            },
            {
                "layer_role": "detail",
                "mask_channel": "g",
                "mask_parameter": "_colorBlendingMaskTexture",
                "mask_source": str(mask_p),
                "diffuse_source": str(diff_g),
                "material_source": str(sp_g),
                "tint": [0.25, 0.45, 0.90, 1.0],
                "uv_transform": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                "blend_flags": 15,
                "blend_opacity": 1.0,
            },
            {
                "layer_role": "detail",
                "mask_channel": "b",
                "mask_parameter": "_colorBlendingMaskTexture",
                "mask_source": str(mask_p),
                "diffuse_source": str(diff_b),
                "material_source": str(sp_b),
                "tint": [0.9, 0.35, 0.2, 1.0],
                "uv_transform": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                "blend_flags": 15,
                "blend_opacity": 1.0,
            },
            {
                "layer_role": "grime",
                "mask_channel": "r",
                "mask_parameter": "_colorBlendingMaskTexture",
                "mask_source": str(mask_p),
                "detail_mask_source": str(mg_p),
                "diffuse_source": str(diff_grime),
                "tint": [0.2, 0.15, 0.1, 1.0],
                "uv_transform": [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
                "grime_blend": [64, 192, 128],
            },
        ],
    }

    baked = bake_preview_core_material({"package": str(pkg), "batch": batch, "conservation": {}})
    assert Path(baked["base_path"]).is_file()
    assert Path(baked["metallic_roughness_path"]).is_file()
    out_rgb = np.asarray(Image.open(baked["base_path"]).convert("RGB"))
    out_orm = np.asarray(Image.open(baked["metallic_roughness_path"]).convert("RGB"))

    # Distinct colors per quadrant + darkened grime in row 0
    tl_clean = out_rgb[1, 1]
    tr = out_rgb[1, 3]
    bl = out_rgb[3, 1]
    tl_grime = out_rgb[0, 0]
    assert int(tl_clean[0]) > int(tl_clean[2]) + 30   # warm gold
    assert int(tr[2]) > int(tr[0]) + 30               # blue-tinted G channel
    assert int(bl[0]) > int(bl[2]) + 30               # bronze/copper B channel
    assert float(tl_grime.mean()) < float(tl_clean.mean()) - 30.0
    assert int(out_orm[1, 1, 2]) > int(out_orm[1, 3, 2]) + 80  # metal in B matches R vs G

    sub = SubMesh(name="blade", material="blade", vertices=[(0, 0, 0)], normals=[(0, 0, 1)], uvs=[(0, 0)], faces=[])
    sub.preview_native_material_overrides = {"preview_core_material_source": {"package": str(pkg), "batch": batch, "conservation": {}}}
    mat = interchange_material(sub)
    assert Path(mat["textures"]["baseColorTexture"]["path"]) == Path(baked["base_path"])
    assert Path(mat["textures"]["metallicRoughnessTexture"]["path"]) == Path(baked["metallic_roughness_path"])
    assert Path(mat["textures"]["emissiveTexture"]["path"]) == emi_p
    assert mat["emissiveFactor"] == pytest.approx([0.02, 0.95, 0.62], abs=1e-4)
    assert mat["extensions"]["KHR_materials_emissive_strength"]["emissiveStrength"] == pytest.approx(2.5)


def test_catalog_pac_xml_fallback_skips_grime_as_base_and_uses_detaildiffuse(tmp_path):
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog

    grime_png = tmp_path / "grime.png"
    detail_png = tmp_path / "detail.png"
    Image.new("RGBA", (2, 2), (25, 20, 15, 255)).save(grime_png)
    Image.new("RGBA", (2, 2), (210, 175, 95, 255)).save(detail_png)
    xml_bytes = (
        '<ModelProperty><MaterialList>'
        '<MaterialWrapper _subMeshName="BladeSub">'
        '<MaterialParameterTexture _name="_grimeDiffuseTextureR">'
        '<Texture _path="character/texture/grime_r.dds"/>'
        '</MaterialParameterTexture>'
        '<MaterialParameterTexture _name="_detailDiffuseMaskR">'
        '<Texture _path="character/texture/detail_r.dds"/>'
        '</MaterialParameterTexture>'
        '</MaterialWrapper>'
        '</MaterialList></ModelProperty>'
    ).encode("utf-8")
    pac_entry = SimpleNamespace(path="character/model/1_pc/1_phm/weapon/blade.pac", extension=".pac", size=8)
    xml_entry = SimpleNamespace(path="character/modelproperty/1_pc/1_phm/weapon/blade.pac_xml", extension=".pac_xml", size=len(xml_bytes))
    grime_entry = SimpleNamespace(path="character/texture/grime_r.dds", extension=".dds", size=grime_png.stat().st_size)
    detail_entry = SimpleNamespace(path="character/texture/detail_r.dds", extension=".dds", size=detail_png.stat().st_size)
    entries = {e.path: e for e in (pac_entry, xml_entry, grime_entry, detail_entry)}
    payloads = {
        xml_entry.path: xml_bytes,
        grime_entry.path: grime_png.read_bytes(),
        detail_entry.path: detail_png.read_bytes(),
    }

    class FakeIndex:
        by_path = {k: [v] for k, v in entries.items()}

        def active_entry(self, p):
            return entries.get(str(p or "").replace("\\", "/").strip("/").lower())

    bodies = ArchiveBodies(index=FakeIndex(), read_entry=lambda e: payloads[e.path])
    catalog = ArchiveMeshCatalog(bodies)
    sub = SubMesh(name="BladeSub", material="BladeMat", texture="BladeSub")
    mesh = ParsedMesh(path=pac_entry.path, format="pac", submeshes=[sub])
    catalog._attach_pac_xml_textures(pac_entry, mesh, FakeIndex(), tmp_path / "tex")

    base_slots = [p for k, p in sub.texture_slots if k == "base"]
    assert len(base_slots) == 1
    assert Path(base_slots[0]).name.endswith("detail_r.dds")


def test_catalog_attach_preview_core_textures_binds_material_source(tmp_path, monkeypatch):
    from cdmw.models import ArchiveEntry
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    import cdmw.rendering.native_preview_core as npc

    pamt = tmp_path / "0.pamt"
    pamt.write_bytes(b"pamt")
    pac_entry = ArchiveEntry(
        path="character/model/1_pc/1_phm/weapon/sword.pac",
        pamt_path=pamt,
        paz_file="0.paz",
        offset=0,
        comp_size=10,
        orig_size=10,
        flags=0,
        paz_index=0,
    )
    pkg_dir = tmp_path / "pc_out"
    pkg_dir.mkdir()
    manifest_file = pkg_dir / "manifest.json"
    manifest_file.write_text(
        json.dumps({
            "schema_version": 8,
            "batches": [
                {
                    "index": 0,
                    "material_name": "SwordMat",
                    "editor_identity": {"source_submesh_index": 0},
                    "material_layers": [],
                }
            ],
            "material_conservation": {"parameters": []},
        }),
        encoding="utf-8",
    )

    monkeypatch.setattr(npc, "find_native_preview_core_binary", lambda: tmp_path / "cdmw-preview-core.exe")
    monkeypatch.setattr(
        npc,
        "run_native_preview_core_preview_job",
        lambda *_a, **_kw: SimpleNamespace(succeeded=True, package_path=manifest_file),
    )

    class FakeIndex:
        by_path = {pac_entry.path: [pac_entry]}

        def active_entry(self, p):
            return pac_entry if p == pac_entry.path else None

    catalog = ArchiveMeshCatalog(ArchiveBodies(index=FakeIndex(), read_entry=lambda _e: b"pac"))
    sub = SubMesh(name="SwordSub", material="SwordMat")
    mesh = ParsedMesh(path=pac_entry.path, format="pac", submeshes=[sub])
    assert catalog._attach_preview_core_textures(pac_entry, mesh, tmp_path / "work") is True
    bound = sub.preview_native_material_overrides["preview_core_material_source"]
    assert Path(bound["package"]) == pkg_dir
    assert bound["batch"]["material_name"] == "SwordMat"
