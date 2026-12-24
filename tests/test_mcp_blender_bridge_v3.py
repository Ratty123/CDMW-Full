"""Track 3.4 Blender Bridge v3/v3.1 read-only MCP parity tests."""
from __future__ import annotations

import json
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.mcp.catalogue import typed_tools
from cdmw.mcp.errors import INVALID_ARGUMENTS, NOT_FOUND, ToolError
from cdmw.mcp.schema import validate_arguments
from cdmw.mcp.server import ToolCall
from cdmw.mcp.tools import ToolTable
from cdmw.services.blender_bridge.controller import BlenderBridgeController
from cdmw.services.blender_bridge.link import CdmwLink


def _tool(name: str):
    return {t.name: t for t in ToolTable(typed_tools()).typed()}[name]


def _make_glb(path: Path, gltf: dict) -> Path:
    json_bytes = json.dumps(gltf).encode("utf-8")
    pad = (4 - (len(json_bytes) % 4)) % 4
    chunk = json_bytes + (b" " * pad)
    header = struct.pack("<3I", 0x46546C67, 2, 12 + 8 + len(chunk))
    chunk_hdr = struct.pack("<I4s", len(chunk), b"JSON")
    path.write_bytes(header + chunk_hdr + chunk)
    return path


def _ctx(*, app_folder=None):
    return SimpleNamespace(
        window=None,
        ui_call=lambda fn: fn(),
        app_folder=lambda: str(app_folder or ""),
        game_folder=lambda: "",
        services=lambda: None,
    )


def test_remote_addon_version_tracked_from_hello_in_link_and_controller(tmp_path: Path) -> None:
    link = CdmwLink(tmp_path, "kliff")
    events = link._on_message({
        "type": "hello",
        "seq": 1,
        "body": {"pid": 99999, "blender": "5.1.0", "addon_version": "3.1.0"},
    })
    assert events[0]["addon_version"] == "3.1.0"
    assert link.remote_addon_version == "3.1.0"

    controller = BlenderBridgeController(tmp_path, alive=lambda _p: True)
    fake_link = SimpleNamespace(
        status=SimpleNamespace(state="connected"),
        blender_dirty=False,
        return_waiting=None,
        link_id="kliff-1234",
        poll=lambda: [{"kind": "hello", "blender": "5.1.0", "note": "", "addon_version": "3.0.0"}],
        cdmw_changed_since_send=lambda _r: False,
        close=lambda **_kw: None,
    )
    controller.link = fake_link
    controller.poll()
    st = controller.state()
    assert st["remote_addon_version"] == "3.0.0"
    assert "outdated" in st["version_note"].casefold()


def test_hub_status_and_pulled_assets_live_and_persisted_fallback(monkeypatch, tmp_path: Path) -> None:
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub

    # 1) When hub is absent: available=False and persisted pulled_assets.json fallback works.
    monkeypatch.setattr("cdmw.mcp.blender_bridge_tools._current_hub", lambda: None)
    hub_tool = _tool("blender_bridge.hub_status")
    res = hub_tool.handler(ToolCall(hub_tool, {}, _ctx(app_folder=tmp_path), None))
    assert res["available"] is False
    assert res["addon_version"] == "3.3.0"

    bridge_dir = tmp_path / "blender_bridge"
    bridge_dir.mkdir(parents=True)
    (bridge_dir / "pulled_assets.json").write_text(
        json.dumps({
            "assets": [
                {"asset_id": "a1", "stem": "kliff_sword", "display_name": "Kliff Sword", "source_path": "x/y.pac"},
                {"asset_id": "a2", "stem": "damian_cape", "display_name": "Damian Cape", "source_path": "x/z.pac"},
            ]
        }),
        encoding="utf-8",
    )
    pulled_tool = _tool("blender_bridge.pulled_assets")
    args = validate_arguments({"query": "sword"}, pulled_tool.input_schema)
    listed = pulled_tool.handler(ToolCall(pulled_tool, args, _ctx(app_folder=tmp_path), None))
    assert listed["hub_active"] is False
    assert [row["asset_id"] for row in listed["assets"]] == ["a1"]

    # 2) Live hub exposes counts and version parity.
    hub = BlenderBridgeHub(tmp_path, catalog=SimpleNamespace(status=lambda: {"archives_loaded": True}))
    try:
        hub.link.remote_addon_version = "3.1.0"
        hub.pulled_assets["live-1"] = {
            "asset_id": "live-1",
            "stem": "live_mesh",
            "display_name": "Live Mesh",
            "character_stem": "1_phm",
            "source_path": "character/model/1_pc/1_phm/live.pac",
            "sidecar": "character/model/1_pc/1_phm/live.pac_xml",
            "local_file": False,
            "generation": 2,
            "package_path": "",
        }
        monkeypatch.setattr("cdmw.mcp.blender_bridge_tools._current_hub", lambda: hub)
        live_status = hub_tool.handler(ToolCall(hub_tool, {}, _ctx(app_folder=tmp_path), None))
        assert live_status["available"] is True
        assert live_status["archives_loaded"] is True
        assert live_status["remote_addon_version"] == "3.1.0"
        assert live_status["pulled_asset_count"] == 1

        live_assets = pulled_tool.handler(ToolCall(pulled_tool, {}, _ctx(app_folder=tmp_path), None))
        assert live_assets["hub_active"] is True
        assert live_assets["assets"][0]["asset_id"] == "live-1"
    finally:
        hub.close()


def test_inspect_provenance_reads_glb_and_rejects_bad_inputs(tmp_path: Path) -> None:
    tool = _tool("blender_bridge.inspect_provenance")
    glb = _make_glb(
        tmp_path / "model.glb",
        {
            "asset": {"version": "2.0", "extras": {"cdmw_bridge_version": "3.1.0"}},
            "nodes": [{"name": "Torso", "extras": {"cdmw_source_pac": "character/model/a.pac", "other": 1}}],
            "materials": [{"name": "Mat0", "extras": {"cdmw_source_sidecar": "character/model/a.pac_xml"}}],
        },
    )
    args = validate_arguments({"path": str(glb)}, tool.input_schema)
    res = tool.handler(ToolCall(tool, args, _ctx(), None))
    assert res["format"] == "glb"
    assert res["has_cdmw_provenance"] is True
    assert res["asset_extras"]["cdmw_bridge_version"] == "3.1.0"
    assert res["nodes"] == [{"name": "Torso", "extras": {"cdmw_source_pac": "character/model/a.pac"}}]
    assert res["materials"] == [{"name": "Mat0", "extras": {"cdmw_source_sidecar": "character/model/a.pac_xml"}}]

    with pytest.raises(ToolError) as missing:
        tool.handler(ToolCall(tool, {"path": str(tmp_path / "nope.glb")}, _ctx(), None))
    assert missing.value.code == NOT_FOUND

    bad = tmp_path / "bad.glb"
    bad.write_bytes(b"NOTGLTF")
    with pytest.raises(ToolError) as corrupt:
        tool.handler(ToolCall(tool, {"path": str(bad)}, _ctx(), None))
    assert corrupt.value.code == INVALID_ARGUMENTS


def test_pulled_assets_offline_prefers_private_pulled_index_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cdmw.mcp.blender_bridge_tools._current_hub", lambda: None)
    priv = tmp_path / "blender_bridge_private"
    priv.mkdir(parents=True)
    (priv / "pulled_index.json").write_text(
        json.dumps({
            "assets": [
                {"asset_id": "p1", "stem": "priv_cloak", "display_name": "Private Cloak", "source_path": "character/cloak.pac"}
            ]
        }),
        encoding="utf-8",
    )
    pulled_tool = _tool("blender_bridge.pulled_assets")
    res = pulled_tool.handler(ToolCall(pulled_tool, {}, _ctx(app_folder=tmp_path), None))
    assert res["hub_active"] is False
    assert [row["asset_id"] for row in res["assets"]] == ["p1"]



# -- the scene inside Blender ---------------------------------------------------------------

@pytest.fixture
def connected(monkeypatch, tmp_path):
    """A hub with a Blender on its link; `blender()` is what Blender got, `answer()` replies to the last."""

    from cdmw.blender_addon.cdmw_blender_bridge.core import protocol
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from tests.blender_bridge_helpers import FakeBlender

    hub = BlenderBridgeHub(tmp_path, catalog=SimpleNamespace(status=lambda: {"archives_loaded": True}),
                           alive=lambda _pid: True)
    fake = FakeBlender(hub.link.root, hub.link.link_id)
    monkeypatch.setattr("cdmw.mcp.blender_bridge_tools._current_hub", lambda: hub)
    monkeypatch.setattr("cdmw.mcp.blender_bridge_tools.SCENE_WAIT_S", 0.2)

    def join(*capabilities):
        fake.mailbox.send("hello", {"pid": 4242, "blender": "5.3.1", "addon_version": "3.3.0",
                                    "capabilities": list(capabilities or (protocol.SCENE_CAPABILITY,))})
        hub.poll()

    def commands():
        return [message["body"] for message in fake.mailbox.receive() if message["type"] == "scene_command"]

    try:
        yield SimpleNamespace(hub=hub, fake=fake, join=join, commands=commands)
    finally:
        hub.close()


def _call(name, arguments, **context):
    tool = _tool(f"blender_bridge.{name}")
    call = ToolCall(tool, validate_arguments(arguments, tool.input_schema), _ctx(), None)
    call.check_cancelled = context.get("while_waiting", lambda: None)
    return tool.handler(call)


def test_scene_tools_pass_the_command_on_and_bring_the_answer_back(connected):
    connected.join()

    def blender_answers(**reply):
        def once():
            for command in connected.commands():
                seen.append(command)
                connected.fake.mailbox.send("scene_report", {"request_id": command["request_id"],
                                                             "action": command["action"], **reply})
            connected.hub.poll()
        return once

    seen = []
    answer = _call("scene_add", {"kind": "mesh", "path": "a/b.pac", "on_existing": "copy"},
                   while_waiting=blender_answers(ok=True, result={"importing": {"active": True}}))
    assert answer == {"importing": {"active": True}}
    assert seen[0]["action"] == "add" and seen[0]["arguments"]["on_existing"] == "copy"
    with pytest.raises(ToolError, match="no game piece") as refused:
        _call("scene_restore", {"piece": "x"}, while_waiting=blender_answers(ok=False, error="There is no game piece 'x'."))
    assert refused.value.code == "refused"
    assert [command["action"] for command in seen] == ["add", "restore"]
    assert connected.hub.take_scene_report(seen[0]["request_id"]) is None, "an answer is handed out once"


def test_scene_tools_say_what_is_missing(connected, monkeypatch):
    with pytest.raises(ToolError, match="No Blender"):
        _call("scene", {})
    connected.join("something_older")
    with pytest.raises(ToolError, match="too old"):
        _call("scene", {})
    connected.join()
    with pytest.raises(ToolError, match="did not answer"):
        _call("scene", {})
    monkeypatch.setattr("cdmw.mcp.blender_bridge_tools._current_hub", lambda: None)
    with pytest.raises(ToolError, match="not been started"):
        _call("scene_fit", {"poses": True})


def test_find_lists_what_scene_add_takes(connected):
    connected.hub.catalog = SimpleNamespace(search_assets=lambda query, **_kw: {"total": 3, "error": "", "results": [
        {"path": "outfit:1+2", "display_name": "Solas Plate", "ext": ".outfit", "category": "Outfit", "slots": ["hel", "ub"]},
        {"path": "a/b.pac", "name": "b.pac", "ext": ".pac", "category": "Outfits"},
        {"path": "a/walk.paa", "name": "walk.paa", "ext": ".paa", "category": "Animation"},
    ]})
    found = _call("find", {"query": "solas", "category": "sets"})
    assert [(row["kind"], row["name"]) for row in found["assets"]] == [
        ("outfit", "Solas Plate"), ("mesh", "b.pac"), ("animation", "walk.paa")]
    assert found["assets"][0]["parts"] == ["Helmet", "Upper Body"]
    kinds = _tool("blender_bridge.scene_add").input_schema["properties"]["kind"]["enum"]
    assert {row["kind"] for row in found["assets"]} < set(kinds)


def test_scene_tools_are_experimental_and_never_send_or_export():
    from cdmw.blender_addon.cdmw_blender_bridge.core.protocol import SCENE_ACTIONS

    tools = [tool for tool in typed_tools() if tool.name.startswith("blender_bridge.") and "scene" in tool.name]
    assert len(tools) == len(SCENE_ACTIONS) == 5
    assert all(tool.description.startswith("Experimental:") for tool in tools)
    assert set(SCENE_ACTIONS) == {"report", "fit", "add", "show", "restore"}
