"""The Unified Combat Timeline's model: one animation's combat data as grouped tracks of bars.

Pure data, no Qt, so it is tested headless. Every bar carries the edits a drag of its edges
(`retime_edit`) or body (`slide_edits`) makes, as plain dicts the Motion & Combat draft keeps
(`motion_mod_draft`).

Tracks are grouped into:
- Combat: Active attacks, Guard & perfect parry, Speed windows, Branch windows
- Audio & FX: Sounds (SoundEvent/VoiceSound/KillSound), VFX & projectiles, Hitstop & camera shake
- Other Events: Socket hand-offs, Rotate & illusion, Frame tags/move speed/on-hit, Other frame events
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field, replace
from typing import Mapping, Optional, Sequence

from cdmw.core.action_chart_binary import (
    EDITABLE_CHART_FIELDS,
    FRAME_EVENT_KINDS,
    FRAME_EVENT_REFERENCES,
    FRAME_EVENT_SIZES,
    LEAD_EXTERNAL_SET,
    LEAD_SKIPPED_KIND,
    MODEL_ATTACHMENT_SOCKET_KIND,
    ActionChart,
    ActionChartError,
    decode_branch_graph,
    event_references,
    event_sound_keys,
    event_users,
    event_values,
    frame_event_at,
    frame_tag_label,
    frame_tag_type,
    socket_event_payload,
)

TRACK_GROUPS = (
    ("combat", "Combat", ("attack", "guard", "speed", "branches")),
    ("audio_fx", "Audio & FX", ("sounds", "fx", "hitstop")),
    ("other", "Other Events", ("sockets", "motion_fx", "arrays", "misc")),
)

TRACKS = (
    ("attack", "Active attacks"),
    ("guard", "Guard & perfect parry"),
    ("speed", "Speed windows"),
    ("branches", "Branch windows"),
    ("sounds", "Sounds"),
    ("fx", "VFX & projectiles"),
    ("hitstop", "Hitstop & camera shake"),
    ("sockets", "Socket hand-offs"),
    ("motion_fx", "Rotate & illusion"),
    ("arrays", "Tags, move speed & on-hit"),
    ("misc", "Other frame events"),
)
TRACK_KEYS = tuple(key for key, _label in TRACKS)

#: The note on branch windows (shown with the move).
BRANCH_TRACK_NOTE = (
    "Branch windows: {drawn} of node {node}'s {total} branches open only part of the move and are "
    "drawn; {open} are open for the whole move and {late} open after it ends."
)
NO_BRANCH_TRACK = "Branch windows are not shown: {reason}"
BRANCH_SOURCE = "branch_window"

_EVENT_TRACK = {
    "Attack": "attack",
    "AttackThrow": "attack",
    "AttackCatch": "attack",
    "ReleaseCatch": "attack",
    "RemoteCatch": "attack",
    "UpdateCatch": "attack",
    "ReleaseRemoteCatch": "attack",
    "ReflectProjectile": "attack",
    "SoundEvent": "sounds",
    "VoiceSound": "sounds",
    "KillSound": "sounds",
    "Effect": "fx",
    "Projectile": "fx",
    "TimeScale": "hitstop",
    "CameraShake": "hitstop",
    "ModelAttachmentSocket": "sockets",
    "Rotate": "motion_fx",
    "IllusionEffect": "motion_fx",
}

_ARRAY_TRACKS = (
    ("animationSpeedInfoArray", "speed", "speed.start_time", "speed.end_time"),
    ("defenceInfoArray", "guard", "defence.start_time", "defence.end_time"),
    ("justTimeFrameTagInfo", "guard", "just_time.start_time", "just_time.end_time"),
    ("frameTag", "arrays", "frame_tag.start_time", "frame_tag.end_time"),
    ("onHitEventInfoArray", "arrays", "on_hit.start_time", "on_hit.end_time"),
    ("moveSpeedInfoArray", "arrays", "move_speed.start_time", "move_speed.end_time"),
)
SOUND_KINDS = frozenset(FRAME_EVENT_KINDS.index(name) for name in ("SoundEvent", "VoiceSound", "KillSound"))

_WINDOW_LABEL = {
    "animationSpeedInfoArray": "speed",
    "defenceInfoArray": "guard",
    "justTimeFrameTagInfo": "perfect parry",
    "frameTag": "frame tag",
    "onHitEventInfoArray": "on-hit",
    "moveSpeedInfoArray": "move speed",
}

_WINDOW_INSERT_SPECS = (
    ("speed", "animationSpeedInfoArray", "Speed window", "combat"),
    ("parry", "justTimeFrameTagInfo", "Perfect parry window", "combat"),
    ("defence", "defenceInfoArray", "Guard / defence window", "combat"),
)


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
    #: (role, string_table_index, value) for reference-carrying frame events.
    references: tuple[tuple[str, int, str], ...] = ()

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
    #: Seconds the timeline covers. A bar whose end lies past it runs on until the move ends.
    length: float
    bars: tuple[Bar, ...] = ()
    notes: tuple[str, ...] = field(default=())

    def track(self, key: str) -> tuple[Bar, ...]:
        return tuple(bar for bar in self.bars if bar.track == key)


@dataclass(frozen=True)
class InsertTemplate:
    """A safe same-chart template for `+ Add at playhead` (`insert_frame_event` / `insert_window`)."""

    group: str
    label: str
    op: str  # "insert_event" or "insert_window"
    target_kind: str
    source_animation: int
    source_item: int
    default_duration: float = 0.25
    instant: bool = False


def _array_fields(record: str, data: bytes, at: int, begin_field: str, end_field: str) -> tuple[tuple[str, object], ...]:
    fields: list[tuple[str, object]] = []
    for field_name, (rec_name, offset, kind) in EDITABLE_CHART_FIELDS.items():
        if rec_name != record or field_name in (begin_field, end_field):
            continue
        code = "<I" if kind == "int" else "<f"
        value, = struct.unpack_from(code, data, at + offset)
        fields.append((field_name, int(value) if kind == "int" else float(value)))
    return tuple(fields)


def _event_bar(chart: ActionChart, data: bytes, animation: int, item: int, names) -> Optional[Bar]:
    ref = chart.animations[animation].events[item]
    try:
        event = frame_event_at(chart, data, ref)
    except (ActionChartError, IndexError):
        return None
    track = _EVENT_TRACK.get(event.kind_name, "misc")
    lookup = getattr(names, "name_for_key", None)
    sounds = tuple(
        (key.role, key.key, lookup(key.key) if callable(lookup) else "")
        for key in event_sound_keys(data, event)
    )
    refs = event_references(chart, data, event) if event.kind in FRAME_EVENT_REFERENCES else ()
    references = tuple((r.role, int(r.table), str(r.value)) for r in refs)
    anchors = tuple(
        r.value for r in refs if r.role in ("bone", "parent socket", "child socket") and r.value
    )
    label = event.kind_name
    if sounds:
        _role, key, name = next(((r, k, n) for r, k, n in sounds if r in ("event", "switch")), sounds[0])
        label = name or f"0x{key:08X}"
    elif refs:
        first = next((r.value for r in refs if r.value), "")
        label = f"{event.kind_name}: {first}" if first else event.kind_name

    combined_fields: list[tuple[str, object]] = [(r.role, str(r.value)) for r in refs]
    seen_names = {name for name, _value in combined_fields}
    if event.kind == MODEL_ATTACHMENT_SOCKET_KIND:
        try:
            payload = socket_event_payload(data, event)
            for fname, fval in (("mode", int(payload.mode)), ("blend time", float(payload.blend_time))):
                if fname not in seen_names:
                    combined_fields.append((fname, fval))
                    seen_names.add(fname)
        except Exception:  # noqa: BLE001 - malformed socket payload leaves numeric fields out
            pass
    try:
        for fname, fval in event_values(data, event):
            if fname not in seen_names:
                combined_fields.append((fname, fval))
                seen_names.add(fname)
    except Exception:  # noqa: BLE001 - a short event shows no fields
        pass

    end = None if ref.end == -1 else float(ref.end)
    return Bar(
        track,
        label,
        float(ref.begin),
        end,
        "event",
        animation,
        item,
        event.kind,
        event.kind_name,
        "event.begin",
        "" if end is None else "event.end",
        event_users(chart, ref),
        sounds,
        tuple(combined_fields),
        anchors,
        references,
    )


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
            label = _WINDOW_LABEL.get(record, record)
            if record == "animationSpeedInfoArray":
                rate, = struct.unpack_from("<f", data, at + 8)
                label = f"x{rate:g}"
            elif record == "defenceInfoArray":
                dtype, = struct.unpack_from("<I", data, at + 8)
                label = f"guard ({dtype})"
            elif record == "frameTag":
                label = frame_tag_label(frame_tag_type(info, data, item))
            fields = _array_fields(record, data, at, begin_field, end_field)
            bars.append(Bar(
                track,
                label,
                float(start),
                float(end),
                record,
                animation,
                item,
                kind_name=_WINDOW_LABEL.get(record, record),
                begin_field=begin_field,
                end_field=end_field,
                fields=fields,
            ))
    for item in range(len(info.events)):
        bar = _event_bar(chart, data, animation, item, names)
        if bar is not None:
            bars.append(bar)
    # The timeline is as long as the move, or up to the last bar that starts. A window's end does
    # not count: most moves hold frame tags or guards that end at 33.3 s, the game's "until the
    # move ends", and a 0.7 s move drawn on a 33 s timeline is two pixels per frame at best.
    length = float(info.end_time)
    if length <= 0:
        length = max([0.0] + [bar.end or bar.begin for bar in bars])
    length = max([length] + [bar.begin for bar in bars])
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


def slide_edits(bar: Bar, new_begin: float) -> tuple[dict, ...]:
    """Draft edit(s) sliding ``bar`` horizontally to ``new_begin`` while keeping its duration."""

    if not bar.begin_field:
        raise ValueError(f"{bar.label} cannot be moved here")
    new_begin = round(max(0.0, float(new_begin)), 4)
    if bar.instant or not bar.end_field or bar.end is None:
        return ({"type": "value", "field": bar.begin_field, "value": new_begin,
                 "animation": bar.animation, "item": bar.item},)
    duration = max(0.0, float(bar.end) - float(bar.begin))
    new_end = round(new_begin + duration, 4)
    begin_edit = {"type": "value", "field": bar.begin_field, "value": new_begin,
                  "animation": bar.animation, "item": bar.item}
    end_edit = {"type": "value", "field": bar.end_field, "value": new_end,
                "animation": bar.animation, "item": bar.item}
    # Moving right must push end forward before begin so begin <= end holds on every intermediate step.
    if new_begin > bar.begin:
        return (end_edit, begin_edit)
    return (begin_edit, end_edit)


def field_edit(bar: Bar, name: str, value, *, apply_to_all: bool = False) -> dict:
    """The draft edit for a payload field of an event bar or editable array window."""

    if name not in dict(bar.fields):
        raise ValueError(f"{bar.kind_name or bar.source} has no field {name!r}")
    if bar.source == "event":
        return {"type": "event", "field": name, "value": value, "animation": bar.animation,
                "event": bar.item, "only_this": not apply_to_all}
    return {"type": "value", "field": name, "value": value, "animation": bar.animation, "item": bar.item}


def with_edit(bar: Bar, edit: Mapping[str, object] | Sequence[Mapping[str, object]]) -> Bar:
    """The bar as ``edit`` (or a sequence of edits) leaves it (for drag preview before rebuild)."""

    if isinstance(edit, (list, tuple)):
        out = bar
        for item in edit:
            out = with_edit(out, item)
        return out
    if edit.get("type") == "value":
        if edit["field"] == bar.begin_field:
            return replace(bar, begin=float(edit["value"]))
        if edit["field"] == bar.end_field:
            return replace(bar, end=float(edit["value"]))
        return replace(bar, fields=tuple((name, edit["value"] if name == edit["field"] else value)
                                         for name, value in bar.fields))
    if edit.get("type") == "event":
        return replace(bar, fields=tuple((name, edit["value"] if name == edit["field"] else value)
                                         for name, value in bar.fields))
    return bar


def _template_group(track: str) -> str:
    for group_key, _label, tracks in TRACK_GROUPS:
        if track in tracks:
            return group_key
    return "other"


def chart_insert_templates(chart: ActionChart, data: bytes, *, names=None) -> tuple[InsertTemplate, ...]:
    """Safe same-chart event and window templates offered by `+ Add at playhead`."""

    templates: list[InsertTemplate] = []
    seen_windows: set[str] = set()
    seen_events: set[str] = set()
    lookup = getattr(names, "name_for_key", None)

    for info in chart.animations:
        for window_key, array_name, label, group in _WINDOW_INSERT_SPECS:
            if window_key in seen_windows:
                continue
            arr = info.array(array_name)
            if arr.count > 0:
                start, end = struct.unpack_from("<ff", data, arr.offset)
                dur = max(0.05, float(end) - float(start)) if end > start else 0.25
                templates.append(InsertTemplate(group, label, "insert_window", window_key,
                                                info.index, 0, dur, instant=False))
                seen_windows.add(window_key)
        for item, ref in enumerate(info.events):
            try:
                event = frame_event_at(chart, data, ref)
            except (ActionChartError, IndexError):
                continue
            if event.kind not in FRAME_EVENT_SIZES:
                continue
            if event.kind_name in seen_events:
                continue
            seen_events.add(event.kind_name)
            track = _EVENT_TRACK.get(event.kind_name, "misc")
            instant = ref.end == -1
            dur = 0.0 if instant else max(0.05, float(ref.end) - float(ref.begin))
            sample_label = event.kind_name
            if event.kind in SOUND_KINDS and callable(lookup):
                keys = event_sound_keys(data, event)
                if keys:
                    sname = lookup(keys[0].key)
                    if sname:
                        sample_label = f"{event.kind_name} ({sname})"
            templates.append(InsertTemplate(_template_group(track), sample_label, "insert_event",
                                            event.kind_name, info.index, item, dur, instant=instant))
    return tuple(templates)


def insert_edit(template: InsertTemplate, animation: int, at_seconds: float) -> dict:
    """Build a Tier B `insert_event` or `insert_window` draft edit at ``at_seconds``."""

    start = round(max(0.0, float(at_seconds)), 4)
    if template.op == "insert_window":
        end = round(start + max(0.05, float(template.default_duration)), 4)
        return {
            "type": "structure",
            "op": "insert_window",
            "animation": int(animation),
            "window": template.target_kind,
            "source_animation": int(template.source_animation),
            "source_item": int(template.source_item),
            "start": start,
            "end": end,
        }
    end = -1.0 if template.instant else round(start + max(0.05, float(template.default_duration)), 4)
    return {
        "type": "structure",
        "op": "insert_event",
        "animation": int(animation),
        "source_animation": int(template.source_animation),
        "source_item": int(template.source_item),
        "begin": start,
        "end": end,
    }


__all__ = [
    "BRANCH_SOURCE",
    "BRANCH_TRACK_NOTE",
    "Bar",
    "CombatTracks",
    "InsertTemplate",
    "NO_BRANCH_TRACK",
    "SOUND_KINDS",
    "TRACKS",
    "TRACK_GROUPS",
    "TRACK_KEYS",
    "animation_tracks",
    "chart_insert_templates",
    "field_edit",
    "insert_edit",
    "retime_edit",
    "slide_edits",
    "with_edit",
]
