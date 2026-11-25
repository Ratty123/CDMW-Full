"""The Multi-Track Combat Timeline's model: one animation's combat data as tracks of bars.

Pure data, no Qt, so it is tested headless. Every bar carries the edits a drag of its edges
makes (`retime_edit`), as plain dicts the Motion & Combat draft keeps (`motion_mod_draft`):
an edge of a frame event is its instance's begin/end (`event.begin` / `event.end`), which
lives in the animation's own instance record, so retiming never needs copy-on-edit; an edge
of an array window is that record's start/end. Payload fields (the Inspector) are event edits
and do copy on edit unless "Apply to all" is chosen.

Tracks: speed windows (animationSpeedInfoArray), active attacks (Attack events), guard and
perfect parry (defenceInfoArray, justTimeFrameTagInfo), hitstop and camera shake (TimeScale,
CameraShake), effects and sounds (Effect, Projectile, SoundEvent, VoiceSound, KillSound) and
socket hand-offs (ModelAttachmentSocket), and branch windows: the [start, end) windows of the
branch records owned by the node that plays the move (`decode_branch_graph`), which the game
tests against the move's time (exe 0x142592bb0). Most branch records are open for the whole
move (0 to FLT_MAX); those are counted in a note, not drawn. Of the 1,051 shipped windows that
open later than 0 in a node with moves, 1,026 open within the move's end time, as seconds of
the move would; a window that opens after the move ends is counted, not drawn, and an end past
the move is drawn to the move's end, so branch windows never stretch the timeline. Branch
windows belong to the node, so every move of the node shows the same ones, and they are
read-only here.
An event whose end is -1 is an instant: a tick with no end to drag.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Optional

from cdmw.core.action_chart_binary import (
    FLT_MAX,
    FRAME_EVENT_KINDS,
    LEAD_EXTERNAL_SET,
    LEAD_SKIPPED_KIND,
    ActionChart,
    ActionChartError,
    decode_branch_graph,
    event_references,
    event_sound_keys,
    event_users,
    event_values,
    frame_event_at,
)

TRACKS = (
    ("speed", "Speed windows"),
    ("attack", "Active attacks"),
    ("guard", "Guard & perfect parry"),
    ("hitstop", "Hitstop & camera shake"),
    ("fx", "Effects & sounds"),
    ("sockets", "Socket hand-offs"),
    ("branches", "Branch windows"),
)
TRACK_KEYS = tuple(key for key, _label in TRACKS)
#: The note on branch windows (shown with the move).
BRANCH_TRACK_NOTE = ("Branch windows: {drawn} of node {node}'s {total} branches open only part of the move and are "
                     "drawn; {open} are open for the whole move and {late} open after it ends.")
NO_BRANCH_TRACK = "Branch windows are not shown: {reason}"
BRANCH_SOURCE = "branch_window"

_EVENT_TRACK = {
    "Attack": "attack", "TimeScale": "hitstop", "CameraShake": "hitstop", "Effect": "fx", "Projectile": "fx",
    "SoundEvent": "fx", "VoiceSound": "fx", "KillSound": "fx", "ModelAttachmentSocket": "sockets",
}
_ARRAY_TRACKS = (
    ("animationSpeedInfoArray", "speed", "speed.start_time", "speed.end_time"),
    ("defenceInfoArray", "guard", "defence.start_time", "defence.end_time"),
    ("justTimeFrameTagInfo", "guard", "just_time.start_time", "just_time.end_time"),
)
SOUND_KINDS = frozenset(FRAME_EVENT_KINDS.index(name) for name in ("SoundEvent", "VoiceSound", "KillSound"))


@dataclass(frozen=True)
class Bar:
    track: str
    label: str
    begin: float
    #: None for an instant event (end -1).
    end: Optional[float]
    source: str  # "event" or the array name
    animation: int
    item: int
    kind: int = -1
    kind_name: str = ""
    begin_field: str = ""
    end_field: str = ""
    #: Animations sharing the event (events only); more than one means payload edits copy on edit.
    shared_by: tuple[int, ...] = ()
    #: (role, key, name) for sound bars.
    sounds: tuple[tuple[str, int, str], ...] = ()
    fields: tuple[tuple[str, object], ...] = ()
    #: Bone or socket names the event places something at (Effect, Projectile, sockets).
    anchors: tuple[str, ...] = ()

    @property
    def instant(self) -> bool:
        return self.end is None

    @property
    def is_sound(self) -> bool:
        return self.kind in SOUND_KINDS

    @property
    def event_key(self) -> int:
        return next((key for role, key, _name in self.sounds if role == "event"), 0)


@dataclass(frozen=True)
class CombatTracks:
    animation: int
    clip: str
    length: float
    bars: tuple[Bar, ...] = ()
    notes: tuple[str, ...] = field(default=())

    def track(self, key: str) -> tuple[Bar, ...]:
        return tuple(bar for bar in self.bars if bar.track == key)


def _event_bar(chart: ActionChart, data: bytes, animation: int, item: int, names) -> Optional[Bar]:
    ref = chart.animations[animation].events[item]
    try:
        event = frame_event_at(chart, data, ref)
    except (ActionChartError, IndexError):
        return None
    track = _EVENT_TRACK.get(event.kind_name)
    if track is None:
        return None
    lookup = getattr(names, "name_for_key", None)
    sounds = tuple((key.role, key.key, lookup(key.key) if callable(lookup) else "")
                   for key in event_sound_keys(data, event))
    refs = event_references(chart, data, event) if event.kind_name in ("Effect", "ModelAttachmentSocket", "Prefab") \
        else ()
    anchors = tuple(ref_.value for ref_ in refs if ref_.role in ("bone", "parent socket", "child socket") and ref_.value)
    label = event.kind_name
    if sounds:
        role, key, name = next(((r, k, n) for r, k, n in sounds if r in ("event", "switch")), sounds[0])
        label = name or f"0x{key:08X}"
    elif refs:
        first = next((r.value for r in refs if r.value), "")
        label = f"{event.kind_name}: {first}" if first else event.kind_name
    try:
        values = event_values(data, event)
    except Exception:  # noqa: BLE001 - a short event shows no fields
        values = ()
    end = None if ref.end == -1 else float(ref.end)
    return Bar(track, label, float(ref.begin), end, "event", animation, item, event.kind, event.kind_name,
               "event.begin", "" if end is None else "event.end", event_users(chart, ref), sounds, values, anchors)


def _branch_bars(chart: ActionChart, data: bytes, animation: int, length: float) -> tuple[list[Bar], str]:
    """The windows of the branch records the animation's node owns, and the note about them."""

    node = next((item for item in chart.nodes
                 if item.first_animation <= animation < item.first_animation + item.animation_count), None)
    if node is None:
        return [], NO_BRANCH_TRACK.format(reason="no node plays this move.")
    try:
        graph = decode_branch_graph(chart, data)
    except ActionChartError as exc:
        return [], NO_BRANCH_TRACK.format(reason=f"{exc}.")
    labels = {item.index: f"node {item.index}" for item in chart.nodes}
    leads: dict[int, list] = {}
    for lead in graph.leads(node.index):
        leads.setdefault(lead.record, []).append(lead)
    bars = []
    late = 0
    records = graph.node_records(node.index)
    for record in records:
        if record.whole_move:
            continue
        if record.start >= length:
            late += 1
            continue
        found = leads.get(record.index, [])
        targets = [labels[lead.target_node] for lead in found if lead.target_node >= 0]
        if targets:
            label = "→ " + ", ".join(dict.fromkeys(targets))
        elif any(lead.reason == LEAD_EXTERNAL_SET for lead in found):
            label = "→ shared branch set"
        elif found and all(lead.reason == LEAD_SKIPPED_KIND for lead in found):
            label = "→ (kind not known)"
        elif found:
            label = "→ another chart" if any(lead.target_hash for lead in found) else "→ no target"
        else:
            label = "→ (empty set)"
        end = min(length, float(record.end))
        # No begin/end field: the window belongs to the node, so it is not retimed from one move.
        bars.append(Bar("branches", label, float(record.start), max(end, float(record.start)), BRANCH_SOURCE,
                        animation, record.index, kind_name="Branch window"))
    note = BRANCH_TRACK_NOTE.format(drawn=len(bars), node=node.index, total=len(records),
                                    open=len(records) - len(bars) - late, late=late)
    return bars, note


def animation_tracks(chart: ActionChart, data: bytes, animation: int, *, names=None) -> CombatTracks:
    """Every combat bar of one animation, sorted by begin within each track."""

    info = chart.animations[animation]
    bars = []
    for record, track, begin_field, end_field in _ARRAY_TRACKS:
        array = info.array(record)
        for item in range(array.count):
            at = array.offset + item * array.width
            start, end = struct.unpack_from("<ff", data, at)
            label = {"animationSpeedInfoArray": "speed", "defenceInfoArray": "guard",
                     "justTimeFrameTagInfo": "perfect parry"}[record]
            if record == "animationSpeedInfoArray":
                rate, = struct.unpack_from("<f", data, at + 8)
                label = f"x{rate:g}"
            bars.append(Bar(track, label, float(start), float(end), record, animation, item,
                            begin_field=begin_field, end_field=end_field))
    for item in range(len(info.events)):
        bar = _event_bar(chart, data, animation, item, names)
        if bar is not None:
            bars.append(bar)
    length = max([float(info.end_time)] + [bar.end or bar.begin for bar in bars])
    branch_bars, note = _branch_bars(chart, data, animation, length)
    bars.extend(branch_bars)
    bars.sort(key=lambda bar: (TRACK_KEYS.index(bar.track), bar.begin, bar.item))
    return CombatTracks(animation, chart.clip_name(info), max(length, 1e-3), tuple(bars), (note,))


def retime_edit(bar: Bar, edge: str, seconds: float) -> dict:
    """The draft edit that moves ``edge`` ("begin" or "end") of ``bar`` to ``seconds``."""

    if edge not in ("begin", "end"):
        raise ValueError("edge is begin or end")
    if edge == "end" and bar.instant:
        raise ValueError(f"{bar.label} is an instant event: it has no end to move")
    if not (bar.begin_field if edge == "begin" else bar.end_field):
        raise ValueError(f"{bar.label}: this {edge} cannot be moved here")
    seconds = round(max(0.0, float(seconds)), 4)
    if edge == "begin" and bar.end is not None and seconds > bar.end:
        raise ValueError(f"{bar.label} would begin after it ends")
    if edge == "end" and seconds < bar.begin:
        raise ValueError(f"{bar.label} would end before it begins")
    field_name = bar.begin_field if edge == "begin" else bar.end_field
    return {"type": "value", "field": field_name, "value": seconds, "animation": bar.animation, "item": bar.item}


def field_edit(bar: Bar, name: str, value, *, apply_to_all: bool = False) -> dict:
    """The draft edit for a payload field of an event bar (copy-on-edit unless ``apply_to_all``)."""

    if bar.source != "event":
        raise ValueError("only frame events have payload fields")
    if name not in dict(bar.fields):
        raise ValueError(f"{bar.kind_name} events have no field {name!r}")
    return {"type": "event", "field": name, "value": value, "animation": bar.animation, "event": bar.item,
            "only_this": not apply_to_all}


def with_edit(bar: Bar, edit: dict) -> Bar:
    """The bar as the edit leaves it (for showing a drag before the chart is rebuilt)."""

    from dataclasses import replace

    if edit.get("type") == "value":
        if edit["field"] == bar.begin_field:
            return replace(bar, begin=float(edit["value"]))
        if edit["field"] == bar.end_field:
            return replace(bar, end=float(edit["value"]))
    if edit.get("type") == "event":
        return replace(bar, fields=tuple((name, edit["value"] if name == edit["field"] else value)
                                         for name, value in bar.fields))
    return bar


__all__ = [
    "BRANCH_SOURCE",
    "BRANCH_TRACK_NOTE",
    "Bar",
    "CombatTracks",
    "NO_BRANCH_TRACK",
    "TRACKS",
    "TRACK_KEYS",
    "animation_tracks",
    "field_edit",
    "retime_edit",
    "with_edit",
]
