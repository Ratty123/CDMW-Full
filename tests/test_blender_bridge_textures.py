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


def _send_with_texture(peer, tmp_path, role="albedo", color=(200, 10, 20, 255)):
    from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

    folder = peer.root / "returns" / "tex"
    folder.mkdir(parents=True, exist_ok=True)
    glb = folder / "asset.glb"
    glb.write_bytes(peer.original_glb())
    png = folder / f"{role}.png"
    Image.new("RGBA", (2, 2), color).save(png)
    files = [protocol.file_ref(peer.root, glb, role="asset", asset_id="asset"),
             protocol.file_ref(peer.root, png, role="texture", texture_role=role, asset_id="asset", part_index=0)]
    return peer.mailbox.send("return_ready", {"route": "edit", "files": files, "generation": peer.generation,
                                              "include_textures": True})


def test_a_texture_return_pauses_fast_apply_and_apply_hands_the_pngs_to_the_ui(linked, tmp_path):
    session, controller, peer = linked
    run(session, "blender_bridge_fast_apply", {"enabled": True})
    _send_with_texture(peer, tmp_path)
    controller.poll()
    review = run(session, "blender_bridge_review")["result"]
    assert review["outcome"] == "review" and "TEXTURE_OVERWRITE" in review["pause_reasons"]
    state = review["blender_bridge"]["review"]
    assert state["textures"] == [{"part_index": 0, "role": "albedo"}] and state["live_link"] is False
    result = run(session, "blender_bridge_apply", {"token": state["token"]})["result"]
    rows = result["blender_bridge_textures"]
    assert [row["key"] for row in rows] == ["asset:0:albedo"]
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
    assert two.synced == [] and "only one" in problems[0]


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


def test_live_edit_is_offered_only_when_live_link_is_there(linked, tmp_path, monkeypatch):
    from cdmw.services.blender_bridge import live_link

    session, controller, peer = linked
    assert live_link.live_link_available() is False
    previews = []
    module = types.ModuleType("cdmw.services.live_link")
    module.preview_service = lambda: SimpleNamespace(available=lambda: True, preview=previews.append)
    monkeypatch.setitem(sys.modules, "cdmw.services.live_link", module)
    assert live_link.live_link_available() is True
    _send_with_texture(peer, tmp_path)
    controller.poll()
    review = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]
    assert review["live_link"] is True
    result = run(session, "blender_bridge_apply", {"token": review["token"], "live_edit": True})["result"]
    assert result["blender_bridge_live_edit"] is True
    from cdmw.ui.mesh_editor import blender_bridge_flow

    messages = []
    tab = SimpleNamespace(standalone_rust_authoring_session=session, standalone_rust_capabilities=(),
                          status_message_requested=SimpleNamespace(emit=lambda text, error: messages.append(text)),
                          standalone_workspace=None)
    monkeypatch.setattr(blender_bridge_flow, "start_polling", lambda tab, controller: None)
    blender_bridge_flow.after_command(tab, {"command": "blender_bridge_apply"}, {"payload": {}})
    assert previews == [session]
    blender_bridge_flow.after_command(tab, {"command": "blender_bridge_apply"}, {"payload": {}})
    assert previews == [session]  # taken once


# -- MCP -------------------------------------------------------------------------------

def test_the_blender_bridge_tools_are_typed_and_send_the_panel_commands(monkeypatch):
    from cdmw.mcp import mesh_edit_tools
    from cdmw.mcp.blender_bridge_tools import blender_bridge_tools
    from cdmw.mcp.names import EDIT, READ, wire_name
    from cdmw.mcp.schema import validate_arguments
    from cdmw.mcp.server import ToolCall

    tools = {tool.name: tool for tool in blender_bridge_tools()}
    assert set(tools) == {f"blender_bridge.{n}" for n in ("status", "edit", "review", "apply", "discard",
                                                           "update_blender", "fast_apply")}
    assert "blender_bridge.install" not in tools  # the user's Blender profile stays the user's click
    assert tools["blender_bridge.status"].effect == READ
    assert all(tool.effect == EDIT for name, tool in tools.items() if name != "blender_bridge.status")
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
