"""The experimental `combat.` tools: Motion & Combat's charts, tracks and edits for AI clients.

Read tools work on the shipped charts (and, with ``with_draft``, on them as the Motion & Combat
draft's queued edits leave them). `combat.preview` applies a batch of edits to a copy and
reports what it changes, writing nothing. `combat.queue` checks a whole batch against the
draft's view of the chart first and only then puts it into the draft that Motion & Combat's
Your mod lists and saves; the user saves the mod there. Edits are the draft's dicts:

* ``{"type": "value", "field", "value", "animation", "item"}``: a chart value
  (`EDITABLE_CHART_FIELDS`: event begin/end, speed, parry and defence windows, branch records);
* ``{"type": "event", "field", "value", "animation", "event", "only_this"}``: a payload field
  of a frame event (`FRAME_EVENT_VALUE_FIELDS`), copied for this move unless only_this is false;
* ``{"type": "structure", "op", "animation", "item", ...}``: insert, duplicate or delete a frame
  event or a speed/parry/defence window (Tier B). Branch records are refused: a branch's target
  and shared branch sets are matched by hash among the charts the game loads together.

The archives are only read. Nothing here is proven in game.
"""

from __future__ import annotations

from cdmw.mcp.errors import INVALID_ARGUMENTS, NOT_FOUND, UNAVAILABLE, ToolError
from cdmw.mcp.names import EDIT, READ
from cdmw.mcp.tools import ON_CALL, ON_WORKER, Tool, object_schema

EXPERIMENTAL = "Experimental: "
_TEXT = {"type": "string", "maxLength": 1024}
_PATH = {**_TEXT, "minLength": 1}
_INDEX = {"type": "integer", "minimum": 0}
#: One draft edit as a client writes it; ``check_combat_edit`` checks each type's own keys.
_EDITS = {
    "type": "array", "minItems": 1, "maxItems": 200,
    "description": (
        "value: field, value, animation, item, as combat_tracks names them (begin_field, end_field, fields, item). "
        "event: a frame event's payload field, with event as its item number; only_this false changes every move "
        "that shares it. structure: op, animation and item; events take begin and end, windows take window "
        "(speed, parry or defence), start and end; the insert ops copy source_animation's source_item. "
        "resource: a clip or blend path for the animation."),
    "items": {
        "type": "object", "required": ["type"], "additionalProperties": False,
        "properties": {
            "type": {"type": "string", "enum": ["value", "event", "structure", "resource"]},
            "animation": _INDEX, "item": _INDEX, "event": _INDEX, "field": _TEXT,
            "value": {"type": ["number", "string"]}, "only_this": {"type": "boolean"},
            "op": {"type": "string", "enum": ["insert_event", "duplicate_event", "delete_event", "insert_window",
                                              "duplicate_window", "delete_window"]},
            "window": _TEXT, "begin": {"type": "number"}, "end": {"type": "number"}, "start": {"type": "number"},
            "source_animation": _INDEX, "source_item": _INDEX, "clip": _TEXT, "blend": _TEXT, "batch": _TEXT,
        },
    },
}
_ANIMATION = {"type": "integer", "minimum": 0}


def _read(entry):
    from cdmw.services.archive_read_service import read_archive_entry_data

    return read_archive_entry_data(entry)[0]


def _index(context):
    from cdmw.core.action_chart_binary import ActionChartError
    from cdmw.services.action_chart_edit_service import chart_archive_index

    root = context.game_folder()
    if not root:
        raise ToolError(UNAVAILABLE, "No game folder is set: the user sets it in Settings > Paths.")
    try:
        return chart_archive_index(root, resident_source=context.archive_source(root))
    except ActionChartError as exc:
        raise ToolError(UNAVAILABLE, str(exc)) from None


def _draft():
    from cdmw.services import motion_mod_draft as drafts

    return drafts.motion_mod_draft()


def _errors(function):
    def run(call):
        from cdmw.core.action_chart_binary import ActionChartError

        try:
            return function(call)
        except ActionChartError as exc:
            message = str(exc)
            raise ToolError(NOT_FOUND if "not in the game archives" in message else INVALID_ARGUMENTS, message) from None
    return run


def _shipped(context, path: str) -> tuple[str, bytes]:
    from cdmw.services.action_chart_edit_service import is_editable_action_chart_path

    index = _index(context)
    entry = index.entry_for_path(path)
    if entry is None:
        raise ToolError(NOT_FOUND, f"{path} is not in the game archives; combat_charts lists them.")
    path = str(entry.path).replace("\\", "/").strip("/")
    if not is_editable_action_chart_path(path):
        raise ToolError(INVALID_ARGUMENTS, f"{path} is not an editable action chart.")
    return path, _read(entry)


def _view(path: str, data: bytes, with_draft: bool) -> bytes:
    from cdmw.services.motion_mod_compose import draft_chart_view

    if not with_draft:
        return data
    entry = _draft().combat.get(path.lower())
    return draft_chart_view(data, path, entry)


def _bar_data(bar) -> dict:
    return {"track": bar.track, "label": bar.label, "begin": bar.begin, "end": bar.end, "source": bar.source,
            "animation": bar.animation, "item": bar.item, "kind": bar.kind_name, "begin_field": bar.begin_field,
            "end_field": bar.end_field, "shared_by": list(bar.shared_by),
            "sounds": [{"role": role, "key": key, "name": name} for role, key, name in bar.sounds],
            "fields": {name: value for name, value in bar.fields}, "anchors": list(bar.anchors)}


def _names(context):
    from cdmw.core.archive_wwise_pasound import entry_lookup_from_entries
    from cdmw.services.combat_sound_service import current_sound_names, sound_names_for_lookup

    found = current_sound_names()
    if found is not None:
        return found
    index = _index(context)
    entries = [index.entry_for_path(path) for path in index.paths_by_extension.get(".pasound", ())]
    return sound_names_for_lookup(entry_lookup_from_entries(entry for entry in entries if entry is not None))


def _tracks_payload(path, data, animation, names) -> dict:
    from cdmw.services.action_chart_edit_service import load_editable_chart
    from tools.placement_studio.combat_tracks import animation_tracks
    from tools.placement_studio.combo_graph import graph_model

    chart = load_editable_chart(data, path)
    if not 0 <= animation < len(chart.animations):
        raise ToolError(NOT_FOUND, f"{path} has animations 0 to {len(chart.animations) - 1}.")
    tracks = animation_tracks(chart, data, animation, names=names)
    graph = graph_model(chart, data)
    node = graph.node_of_animation(animation)
    branches = {}
    if node is not None:
        branches = {"node": node.index,
                    "leads_to": [{"node": edge.target, "records": list(edge.records)}
                                 for edge in graph.edges_from(node.index)],
                    "led_from": [edge.source for edge in graph.edges_to(node.index)],
                    "not_drawn": {reason: count for reason, count in graph.undrawn_of(node.index)}}
    return {"path": path, "animation": animation, "clip": tracks.clip, "length": tracks.length,
            "animations": len(chart.animations), "bars": [_bar_data(bar) for bar in tracks.bars],
            "nodes": len(graph.nodes), "branch_records": graph.branch_records, "branches": branches,
            "notes": [*tracks.notes, graph.note]}


def _apply(path: str, data: bytes, edits) -> bytes:
    from cdmw.services.motion_mod_compose import _combat_step
    from cdmw.services.motion_mod_draft import check_combat_edit
    from cdmw.services.animation_speed_service import SpeedTuningError

    try:
        checked = [check_combat_edit(edit) for edit in edits]
    except (SpeedTuningError, TypeError, ValueError) as exc:
        raise ToolError(INVALID_ARGUMENTS, str(exc)) from None
    return _combat_step(path, checked)(data), checked


# --- handlers -----------------------------------------------------------------------------------


@_errors
def _charts(call):
    from cdmw.services.chart_rig_service import read_chart_catalog

    args = call.arguments
    needle = str(args.get("filter") or "").lower()
    rows = [entry for entry in read_chart_catalog(_index(call.context), _read)
            if not needle or needle in entry.path.lower() or any(needle in name.lower() for name in entry.characters)]
    limit = int(args.get("limit", 200))
    return {"charts": [{"path": e.path, "label": e.label, "group": e.group, "skeleton": e.skeleton, "rule": e.rule,
                        "playable": e.playable, "characters": list(e.characters)} for e in rows[:limit]],
            "total": len(rows)}


@_errors
def _tracks(call):
    args = call.arguments
    path, data = _shipped(call.context, args["path"])
    view = _view(path, data, bool(args.get("with_draft", True)))
    return _tracks_payload(path, view, int(args.get("animation", 0)), _names(call.context))


@_errors
def _preview(call):
    from cdmw.core.action_chart_binary import check_chart_invariants, decode_action_chart

    args = call.arguments
    path, data = _shipped(call.context, args["path"])
    view = _view(path, data, bool(args.get("with_draft", True)))
    edited, checked = _apply(path, view, args.get("edits") or ())
    check_chart_invariants(decode_action_chart(edited, virtual_path=path), edited)
    changed = sum(1 for a, b in zip(view, edited) if a != b) + abs(len(edited) - len(view))
    payload = _tracks_payload(path, edited, int(args.get("animation", checked[0]["animation"] if checked else 0)),
                              _names(call.context))
    return {**payload, "edits": checked, "changed_bytes": changed, "size_before": len(view),
            "size_after": len(edited), "written": False}


@_errors
def _queue(call):
    from cdmw.core.action_chart_binary import check_chart_invariants, decode_action_chart
    from cdmw.mcp.rail_actions import ui

    args = call.arguments
    path, data = _shipped(call.context, args["path"])
    edits = list(args.get("edits") or ())
    if not edits:
        raise ToolError(INVALID_ARGUMENTS, "Give at least one edit.")
    draft = _draft()
    expected_revision = draft.revision
    try:
        edited, checked = _apply(path, _view(path, data, True), edits)  # the whole batch, before any is queued
        check_chart_invariants(decode_action_chart(edited, virtual_path=path), edited)
    except Exception as exc:  # noqa: BLE001 - a refused batch queues nothing
        if isinstance(exc, ToolError):
            raise
        raise ToolError(INVALID_ARGUMENTS, str(exc)) from None
    label = str(args.get("label") or path.rsplit("/", 1)[-1])

    def operation():
        if draft.revision != expected_revision:
            raise ToolError(INVALID_ARGUMENTS, "The Motion & Combat draft changed while preparing edits; retry.")
        draft.add_combat_edits(path, label, checked)
        entry = draft.combat.get(path.lower())
        return {"queued": len(checked), "chart_edits": len(entry.edits) if entry else 0,
                "note": "Saved with Motion & Combat > Your mod; nothing is written yet."}

    return ui(call, operation)


@_errors
def _draft_state(call):
    draft = _draft()
    return {"speed": [entry.to_data() for entry in draft.speed_entries()],
            "combat": [entry.to_data() for entry in draft.combat_entries()],
            "blend": [entry.to_data() for entry in draft.blend_entries()],
            "load_error": draft.load_error}


@_errors
def _discard(call):
    from cdmw.mcp.rail_actions import ui

    args = call.arguments
    path = str(args.get("path") or "").replace("\\", "/").strip("/")

    def operation():
        draft = _draft()
        if args.get("last"):
            if not path or not draft.undo_combat_edit(path):
                raise ToolError(NOT_FOUND, "No combat edit of that chart is queued.")
        elif path:
            draft.remove_combat([path])
        else:
            draft.clear_combat()
        return {"combat": [entry.to_data() for entry in draft.combat_entries()]}

    return ui(call, operation)


def _tool(name, effect, description, handler, properties=None, required=(), runs_on=ON_WORKER, **options):
    return Tool(name=name, family="combat", title=name, description=EXPERIMENTAL + description,
                input_schema=object_schema(properties, required), effect=effect,
                route=options.pop("route", "service:cdmw.services.motion_mod_compose"), handler=handler,
                keywords=("combat", "motion", "action chart", "experimental"), runs_on=runs_on, **options)


def combat_tools() -> list[Tool]:
    return [
        _tool("combat.charts", READ, "Every action chart (bosses and NPCs too) with the skeleton its moves play on "
              "(rule: a named blend space's skeleton, else the clips' rig folder) and the playable character it "
              "belongs to, and the characters whose action package loads it (Oongka's package loads Kliff's "
              "charts). filter narrows by path or character name.", _charts,
              {"filter": _TEXT, "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 200}},
              route="service:cdmw.services.chart_rig_service.read_chart_catalog"),
        _tool("combat.tracks", READ, "One animation of a chart as Motion & Combat's combat timeline shows it: "
              "bars per track (speed windows, attacks, guard and parry, hitstop and camera shake, effects and "
              "sounds with Wwise names, socket hand-offs, read-only branch windows), each with the fields it "
              "can edit, plus the chart's node count and the nodes of this chart the move's node branches to "
              "(leads to other charts are counted, not resolved). with_draft (default) shows the draft's queued "
              "edits applied.", _tracks,
              {"path": _PATH, "animation": _ANIMATION, "with_draft": {"type": "boolean", "default": True}}, ("path",)),
        _tool("combat.preview", READ, "Apply a batch of combat edits (see edits) to a copy of the "
              "chart and return its tracks afterwards and how many bytes change. "
              "Writes nothing; refuses a batch a chart cannot take.", _preview,
              {"path": _PATH, "edits": _EDITS, "animation": _ANIMATION,
               "with_draft": {"type": "boolean", "default": True}}, ("path", "edits")),
        _tool("combat.queue", EDIT, "Put a batch of combat edits into the Motion & Combat draft, which Your mod "
              "lists and saves as one DMM mod with every other change. The whole batch is checked against the "
              "chart as the draft already leaves it; a refused batch queues nothing.", _queue,
              {"path": _PATH, "edits": _EDITS, "label": _TEXT}, ("path", "edits"), runs_on=ON_CALL),
        _tool("combat.draft", READ, "What the Motion & Combat draft holds: queued speed sets, combat edits and "
              "blend space edits.", _draft_state, {}, runs_on=ON_CALL,
              route="service:cdmw.services.motion_mod_draft"),
        _tool("combat.discard", EDIT, "Take combat edits out of the draft: last undoes the latest edit of path, "
              "path alone drops that chart's edits, neither drops every combat edit.", _discard,
              {"path": _TEXT, "last": {"type": "boolean", "default": False}}, runs_on=ON_CALL,
              route="service:cdmw.services.motion_mod_draft"),
    ]


__all__ = ["combat_tools"]
