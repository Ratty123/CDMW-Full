"""The experimental `combat.` tools against a fake archive index and a private draft."""

from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

from cdmw.core.action_chart_binary import decode_action_chart
from cdmw.mcp import combat_tools as module
from cdmw.mcp.errors import ToolError
from cdmw.mcp.names import EDIT, READ
from cdmw.mcp.schema import validate_arguments
from cdmw.mcp.server import ToolCall
from cdmw.services.action_chart_edit_service import chart_archive_index
from cdmw.services.motion_mod_draft import MotionModDraft
from tests import test_action_chart_binary as fixtures
from tests.test_action_chart_editor import PATH, stored  # noqa: F401 - fixtures
from tests.test_combat_payload_codecs import ATTACK, TIMESCALE, _event

TOOLS = {tool.name: tool for tool in module.combat_tools()}


@pytest.fixture
def combat(stored, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    attack = _event(ATTACK, **{"attack id": 7})
    scale = _event(TIMESCALE, **{"float +12": 0.25})
    monkeypatch.setattr(fixtures, "frame_events", lambda: attack + scale)
    data = bytearray(fixtures.chart_bytes())
    chart = decode_action_chart(bytes(data))
    struct.pack_into("<I", data, chart.animations[0].events[1].offset + 8, len(attack) // 4)
    entries = [stored(PATH, bytes(data))]
    root = tmp_path / "game-root"
    root.mkdir()
    index = chart_archive_index(root, scan=lambda _root: entries)
    draft = MotionModDraft.load(tmp_path / "draft.json")
    monkeypatch.setattr(module, "_index", lambda context: index)
    monkeypatch.setattr(module, "_read", lambda entry: entry.paz_file.read_bytes())
    monkeypatch.setattr(module, "_draft", lambda: draft)
    monkeypatch.setattr(module, "_names", lambda context: None)
    context = SimpleNamespace(game_folder=lambda: str(root))

    def call(name, **arguments):
        tool = TOOLS[name]
        return tool.handler(ToolCall(tool, validate_arguments(arguments, tool.input_schema), context))

    call.draft = draft
    return call


def test_every_tool_is_experimental_in_the_combat_family():
    assert set(TOOLS) == {"combat.charts", "combat.tracks", "combat.preview", "combat.queue", "combat.draft",
                          "combat.discard"}
    for tool in TOOLS.values():
        assert tool.family == "combat" and "Experimental" in tool.description
        assert tool.effect == (EDIT if tool.name in ("combat.queue", "combat.discard") else READ)


def test_charts_and_tracks(combat):
    charts = combat("combat.charts")
    assert charts["total"] == 1 and charts["charts"][0]["playable"] == "Kliff"
    tracks = combat("combat.tracks", path=PATH, animation=0)
    attack = next(bar for bar in tracks["bars"] if bar["track"] == "attack")
    assert attack["fields"]["attack id"] == 7 and attack["shared_by"] == [0, 1]
    assert tracks["nodes"] == 2 and tracks["branches"] == {"node": 0, "leads_to": [], "led_from": [], "not_drawn": {}}
    assert any(note.startswith("Branch windows:") for note in tracks["notes"])
    with pytest.raises(ToolError) as missing:
        combat("combat.tracks", path="actionchart/bin__/nope.paac")
    assert missing.value.code == "not_found"


def test_preview_writes_nothing_and_refuses_a_bad_batch(combat):
    preview = combat("combat.preview", path=PATH, edits=[
        {"type": "structure", "op": "duplicate_event", "animation": 0, "item": 1, "begin": 0.5, "end": 0.6},
        {"type": "event", "field": "float +12", "value": 0.75, "animation": 0, "event": 1}])
    assert not preview["written"] and preview["size_after"] > preview["size_before"]
    assert combat.draft.empty
    with pytest.raises(ToolError) as refused:
        combat("combat.preview", path=PATH, edits=[{"type": "structure", "op": "insert_branch"}])
    assert refused.value.code == "invalid_arguments"


def test_queue_checks_the_whole_batch_first_then_discard(combat):
    with pytest.raises(ToolError):
        combat("combat.queue", path=PATH, edits=[
            {"type": "value", "field": "event.begin", "value": 0.2, "animation": 0, "item": 1},
            {"type": "value", "field": "event.begin", "value": 99999.0, "animation": 0, "item": 0}])
    assert combat.draft.empty  # nothing of a refused batch was queued
    queued = combat("combat.queue", path=PATH, label="Sword", edits=[
        {"type": "value", "field": "event.begin", "value": 0.2, "animation": 0, "item": 1},
        {"type": "structure", "op": "delete_event", "animation": 1, "item": 0}])
    assert queued["queued"] == 2 and queued["chart_edits"] == 2
    state = combat("combat.draft")
    assert [entry["label"] for entry in state["combat"]] == ["Sword"]
    tracks = combat("combat.tracks", path=PATH, animation=1)  # with the draft: animation 1 lost its event
    assert not [bar for bar in tracks["bars"] if bar["source"] == "event"]
    combat("combat.discard", path=PATH, last=True)
    assert len(combat.draft.combat_entries()[0].edits) == 1
    combat("combat.discard")
    assert combat.draft.empty


def test_clients_are_told_what_an_edit_looks_like():
    from cdmw.mcp.combat_tools import combat_tools
    from cdmw.services.motion_mod_draft import COMBAT_EDIT_TYPES, STRUCTURE_OPS

    for tool in combat_tools():
        if tool.name not in ("combat.preview", "combat.queue"):
            continue
        edits = tool.input_schema["properties"]["edits"]
        keys = edits["items"]["properties"]
        assert tuple(keys["type"]["enum"]) == COMBAT_EDIT_TYPES and tuple(keys["op"]["enum"]) == STRUCTURE_OPS
        assert {"field", "value", "animation", "item", "event", "only_this", "window", "clip"} <= set(keys)
        assert "structure" in edits["description"]
