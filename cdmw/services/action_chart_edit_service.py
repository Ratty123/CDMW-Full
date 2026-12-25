"""Edit a shipped `.paac` action chart and write it as a DMM mod.

Every write is one `cdmw.core.action_chart_binary` proves:

- a string-table entry replaced everywhere it is used (any of the ten tables);
- one animation given its own clip or blend space (the new path is appended);
- a frame event's named references (socket, part, effect, prefab, sequencer) and a
  socket event's mode and blend time, on a copy of a shared event or on every user;
- f32 timing values from `EDITABLE_CHART_FIELDS`.

The result is decoded again and compared with the shipped chart, so what the user
reviews is what the new bytes say. Export writes the chart as a DMM archive-group
mod (`0036/0.pamt` + `0.paz`, manifest.json, modinfo.json), the layout DMM mounts.

Clip strings are stored relative to `character/motion/`, where 65,305 of the 65,320
clip references in the shipped charts resolve (game 2.04.03). Blend spaces and camera
clips are full archive paths, sequencers `sequencer/<name>.paseq`; effects, sockets
and parts are names the chart defines.
"""

from __future__ import annotations

import json
import os
import re
import struct
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Iterator, Mapping, Optional, Sequence

from cdmw.core.action_chart_binary import (
    ACTION_CHART_STRING_TABLES,
    ANIMATION_TABLE,
    BLEND_TABLE,
    FRAME_EVENT_REFERENCES,
    LAYOUT_CHART,
    MODEL_ATTACHMENT_SOCKET_KIND,
    NAME_TABLE,
    NO_INDEX,
    ActionChart,
    ActionChartError,
    ChartValueEdit,
    EventEdit,
    action_chart_layout,
    apply_chart_value_edits,
    apply_event_edits,
    chart_value_offset,
    frame_tag_type,
    decode_action_chart,
    decode_action_package_description,
    COMBAT_EVENT_KINDS,
    chart_record_count,
    check_event_layout,
    event_edit_fields,
    event_sound_keys,
    event_users,
    event_values,
    paired_lower_clip_hash,
    read_chart_value,
    frame_event_at,
    retarget_chart_string,
    set_animation_resources,
    socket_event_payload,
    walk_frame_events,
)
from cdmw.domain.archives.mutation import ArchivePatchRequest
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.models import ArchiveEntry
from cdmw.services.action_chart_timing import blend_path

CLIP_ROOT = "character/motion/"
ACTION_CHART_EXTENSION = ".paac"
CHART_ROOT = "actionchart/bin__/"
#: DMM treats this group inside a package as a standalone overlay and picks its slot.
DMM_ARCHIVE_GROUP = "0036"
CDMW_GENERATOR = "Crimson Desert Mod Workbench"
#: Tables whose entries are names the chart defines rather than files.
NAME_TABLES = frozenset({3, 6, 7, 9})
MASK_ANIMATION_PARTS_PATH = "character/descriptors/maskanimationlayer/maskanimationparts.xml"
DEFAULT_MASK_PART_NAMES = (
    "FullBody",
    "Pelvis",
    "Spine_Upper",
    "Spine2_Upper",
    "BothArms",
    "BothArmsNoSplice",
    "BothHands",
    "RightArm",
    "LeftArm",
    "Head",
)
_MASK_PART_NAME_RE = re.compile(r'<MaskPart\b[^>]*\bName="([^"]+)"')

#: Per-animation fields in the order the editor lists them; `item` counts records.
_ARRAY_FIELDS = (
    ("animationSpeedInfoArray", ("speed.start_time", "speed.end_time", "speed.rate")),
    ("frameTag", ("frame_tag.start_time", "frame_tag.end_time")),
    ("justTimeFrameTagInfo", ("just_time.start_time", "just_time.end_time")),
    ("defenceInfoArray", ("defence.start_time", "defence.end_time", "defence.type", "defence.angle_min",
                          "defence.angle_max")),
    ("onHitEventInfoArray", ("on_hit.start_time", "on_hit.end_time")),
    ("moveSpeedInfoArray", ("move_speed.start_time", "move_speed.end_time")),
)
#: Chart-wide record arrays and their fields (`chart_record_rows`).
_RECORD_FIELDS = (
    ("branchInstanceArray", ("branch.float_0", "branch.float_8", "branch.float_12", "branch.int_52")),
    ("branchInstanceArray records (32 bytes)", ("branch_window.start_time", "branch_window.end_time",
                                                "branch_window.int_20")),
)
#: How a table's strings name archive files: (prefix, suffix) around the stored value.
_PATH_FORMS = (
    ("", ""),
    (CLIP_ROOT, ""),
    ("sequencer/", ".paseq"),
    (CHART_ROOT, ACTION_CHART_EXTENSION),
    ("character/prefab/", ""),
    ("object/prefab/", ""),
)


# --- requests and results -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StringRetarget:
    """Replace entry `old` of string table `table` with `new`; every user changes."""

    table: int
    old: str
    new: str


@dataclass(frozen=True, slots=True)
class AnimationResourceEdit:
    """Give one animation its own clip, blend space, body mask, or paired lower clip (None keeps it, "" clears)."""

    animation: int
    clip: Optional[str] = None
    blend: Optional[str] = None
    mask_part: Optional[str] = None
    paired_lower_clip: Optional[str] = None


@dataclass(frozen=True, slots=True)
class EventFieldEdit:
    """Set one field of an animation's frame event; see `event_edit_fields`."""

    animation: int
    event: int
    field: str
    value: object
    only_this_animation: bool = True


@dataclass(frozen=True, slots=True)
class ActionChartEditRequest:
    retargets: tuple[StringRetarget, ...] = ()
    resources: tuple[AnimationResourceEdit, ...] = ()
    events: tuple[EventFieldEdit, ...] = ()
    values: tuple[ChartValueEdit, ...] = ()

    @property
    def empty(self) -> bool:
        return (not any(item.old != item.new for item in self.retargets) and not self.resources
                and not self.events and not self.values)


@dataclass(frozen=True, slots=True)
class ChartValueRow:
    """One editable f32 as the chart holds it. `animation` is -1 for the chart's own rate."""

    field: str
    animation: int
    item: int
    value: float
    event_kind: str = ""
    tag_type: Optional[int] = None

    @property
    def key(self) -> tuple[str, int, int]:
        return self.field, self.animation, self.item

    def edit(self, value: float) -> ChartValueEdit:
        return ChartValueEdit(self.field, float(value), animation=max(self.animation, 0), item=self.item)


@dataclass(frozen=True, slots=True)
class StringRow:
    table: int
    index: int
    value: str
    uses: Optional[int]


@dataclass(frozen=True, slots=True)
class EventRow:
    """One frame event of one animation, with what it names and which animations share it."""

    animation: int
    item: int
    kind: int
    kind_name: str
    begin: float
    end: float
    fields: tuple[tuple[str, object], ...]
    shared_by: tuple[int, ...]
    #: Read-only Wwise names a sound event carries: (role, key, resolved name or "").
    #: Never editable here; `fields` alone lists what the editor can change.
    sounds: tuple[tuple[str, int, str], ...] = ()

    def field_value(self, name: str) -> object:
        return dict(self.fields).get(name)

    @property
    def sound_text(self) -> str:
        """`role: name` for every key with a name, else the key in hex."""

        return ", ".join(f"{role}: {name or f'0x{key:08X}'}" for role, key, name in self.sounds)


@dataclass(frozen=True, slots=True)
class StringChange:
    table: int
    index: int
    old: str
    new: str


@dataclass(frozen=True, slots=True)
class ResourceChange:
    animation: int
    field: str  # "clip" or "blend"
    old: str
    new: str


@dataclass(frozen=True, slots=True)
class EventChange:
    animation: int
    item: int
    kind_name: str
    field: str
    old: object
    new: object


@dataclass(frozen=True, slots=True)
class ValueChange:
    row: ChartValueRow
    old: float


@dataclass(frozen=True, slots=True)
class ActionChartChanges:
    """Differences between the shipped chart and the edited bytes, both decoded."""

    strings: tuple[StringChange, ...] = ()
    resources: tuple[ResourceChange, ...] = ()
    events: tuple[EventChange, ...] = ()
    values: tuple[ValueChange, ...] = ()
    appended: tuple[tuple[int, str], ...] = ()

    @property
    def empty(self) -> bool:
        return not (self.strings or self.resources or self.events or self.values)

    @property
    def count(self) -> int:
        return len(self.strings) + len(self.resources) + len(self.events) + len(self.values)


@dataclass(frozen=True, slots=True)
class ActionChartEditResult:
    data: bytes
    chart: ActionChart
    changes: ActionChartChanges


# --- paths and loading --------------------------------------------------------------


def is_action_chart_path(virtual_path: str) -> bool:
    return PurePosixPath(str(virtual_path or "").replace("\\", "/").lower()).suffix == ACTION_CHART_EXTENSION


def is_editable_action_chart_path(virtual_path: str) -> bool:
    """A `.paac` read by the chart loader; the two commonactioninfo tables are not."""

    return is_action_chart_path(virtual_path) and action_chart_layout(virtual_path) == LAYOUT_CHART


def load_editable_chart(data: bytes, virtual_path: str) -> ActionChart:
    """Decode a chart the editor can change; the commonactioninfo tables are refused."""

    if action_chart_layout(virtual_path) != LAYOUT_CHART:
        name = PurePosixPath(str(virtual_path).replace("\\", "/")).name
        raise ActionChartError(f"{name} is a shared action table, not an action chart, and cannot be edited.")
    return decode_action_chart(bytes(data), virtual_path=virtual_path)


def chart_archive_path(chart: str) -> str:
    """The archive path of a chart named in a `.paacdesc` or a sub-chart string."""

    path = _normal(chart)
    if not path.lower().startswith(CHART_ROOT):
        path = CHART_ROOT + path
    return path if path.lower().endswith(ACTION_CHART_EXTENSION) else path + ACTION_CHART_EXTENSION


def _normal(path: object) -> str:
    return str(path or "").replace("\\", "/").strip().strip("/")


def _extension(value: str) -> str:
    suffix = PurePosixPath(value).suffix.lower()
    return suffix if 1 < len(suffix) <= 16 else ""


# --- resource catalog (suggestions and missing-file warnings) -----------------------


@dataclass(frozen=True, slots=True)
class TableCatalog:
    """How one string table names files, and the names it may take.

    `form` is a (prefix, suffix) pair around archive paths, "names" for tables that
    hold names the chart defines (effects, sockets, parts, prefabs), or "" when unknown.
    """

    table: int
    form: object
    suggestions: tuple[str, ...]
    known: frozenset[str]

    @property
    def names_files(self) -> bool:
        return isinstance(self.form, tuple)

    def knows(self, value: str) -> Optional[bool]:
        if not self.form:
            return None
        return str(value or "").lower() in self.known


def _value_for_path(path: str, prefix: str, suffix: str) -> Optional[str]:
    lower = path.lower()
    if not lower.startswith(prefix) or (suffix and not lower.endswith(suffix)):
        return None
    value = path[len(prefix):len(path) - len(suffix)] if suffix else path[len(prefix):]
    return value or None


def build_resource_catalog(chart: ActionChart, paths_by_extension: Mapping[str, Iterable[str]]) -> dict[int, TableCatalog]:
    """Work out, per string table, which archive files its values name.

    A form is chosen when it resolves at least half of the table's current values.
    Tables of effects, sockets, parts and prefabs that name no files suggest this
    chart's own names instead.
    """

    wanted: set[str] = set()
    for table in chart.tables:
        for value in table.values:
            for prefix, suffix in _PATH_FORMS:
                ext = _extension(prefix + value + suffix)
                if ext:
                    wanted.add(ext)
    paths = {ext: [_normal(path) for path in paths_by_extension.get(ext, ())] for ext in wanted}
    lowered = {ext: {path.lower() for path in items} for ext, items in paths.items()}
    catalogs: dict[int, TableCatalog] = {}
    for table in chart.tables:
        values = table.values
        best: tuple[int, object] = (0, "")
        for prefix, suffix in _PATH_FORMS:
            hits = 0
            for value in values:
                full = (prefix + value + suffix).lower()
                if full in lowered.get(_extension(full), ()):
                    hits += 1
            if hits > best[0]:
                best = (hits, (prefix, suffix))
        own = tuple(sorted(set(values), key=str.lower))
        if values and best[0] * 2 >= len(values):
            prefix, suffix = best[1]
            exts = {_extension(prefix + value + suffix) for value in values} - {""}
            names = sorted({name for ext in exts for path in paths.get(ext, ())
                            if (name := _value_for_path(path, prefix, suffix))}, key=str.lower)
            catalogs[table.index] = TableCatalog(table.index, best[1], tuple(names), frozenset(n.lower() for n in names))
        elif table.index in NAME_TABLES:
            catalogs[table.index] = TableCatalog(table.index, "names", own, frozenset(v.lower() for v in own))
        else:
            catalogs[table.index] = TableCatalog(table.index, "", own, frozenset())
    return catalogs


def parse_mask_part_names(xml_bytes: bytes) -> tuple[str, ...]:
    """Extract unique `<MaskPart Name="...">` entries from `maskanimationparts.xml` in order."""

    text = bytes(xml_bytes).decode("utf-8", "replace")
    seen: set[str] = set()
    names: list[str] = []
    for match in _MASK_PART_NAME_RE.finditer(text):
        name = match.group(1).strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return tuple(names)


def load_mask_part_names(
    entries_by_normalized_path: Mapping[str, ArchiveEntry],
    read_entry: Callable[[ArchiveEntry], bytes],
) -> tuple[str, ...]:
    """Read `MaskPart` names from the archive's `maskanimationparts.xml`, or return curated defaults."""

    entry = entries_by_normalized_path.get(MASK_ANIMATION_PARTS_PATH)
    if entry is None:
        return DEFAULT_MASK_PART_NAMES
    try:
        parsed = parse_mask_part_names(read_entry(entry))
    except (OSError, ValueError):
        return DEFAULT_MASK_PART_NAMES
    return parsed or DEFAULT_MASK_PART_NAMES


def unknown_resources(request: ActionChartEditRequest, catalogs: Mapping[int, TableCatalog]) -> tuple[tuple[int, str], ...]:
    """(table, value) pairs a request names that the catalog does not know."""

    named: list[tuple[int, str]] = [(item.table, item.new) for item in request.retargets if item.old != item.new]
    for item in request.resources:
        if item.clip:
            named.append((ANIMATION_TABLE, item.clip))
        if item.blend:
            named.append((BLEND_TABLE, item.blend))
        if item.paired_lower_clip:
            named.append((ANIMATION_TABLE, item.paired_lower_clip))
    for item in request.events:
        table = event_field_table(item.field)
        if table is not None and isinstance(item.value, str) and item.value:
            named.append((table, item.value))
    missing: list[tuple[int, str]] = []
    for table, value in named:
        catalog = catalogs.get(table)
        if catalog is not None and catalog.knows(value) is False and (table, value) not in missing:
            missing.append((table, value))
    return tuple(missing)


def event_field_table(field: str) -> Optional[int]:
    """The string table a named event field indexes, or None for value fields."""

    for references in FRAME_EVENT_REFERENCES.values():
        for role, _offset, table in references:
            if role == field:
                return table
    return None


# --- reading rows -------------------------------------------------------------------


def _read_f32(data: bytes, chart: ActionChart, field: str, animation: int, item: int) -> float:
    """The field's value (an f32, or a u32 for the "int" fields)."""

    return read_chart_value(chart, data, ChartValueEdit(field, 0.0, animation=max(animation, 0), item=item))


def chart_record_rows(chart: ActionChart, data: bytes) -> tuple[ChartValueRow, ...]:
    """The chart-wide combo branch records (`branchInstanceArray`), one row per field and record.

    ``item`` is the record index; ``animation`` is -1, since no animation owns these records.
    """

    rows = []
    for record, fields in _RECORD_FIELDS:
        try:
            count = chart_record_count(chart, record)
        except ActionChartError:
            continue
        for item in range(count):
            rows.extend(ChartValueRow(field, -1, item, read_chart_value(chart, data, ChartValueEdit(field, 0.0, 0, item)))
                        for field in fields)
    return tuple(rows)


def chart_rate_row(chart: ActionChart) -> ChartValueRow:
    return ChartValueRow("chart.action_speed_rate", -1, 0, chart.action_speed_rate)


def _event_fields(chart: ActionChart, data: bytes, ref, *, raw: bool = False) -> tuple[int, str, tuple[tuple[str, object], ...]]:
    """Kind and editable field values (names, mode, blend time) of the event `ref` points at.

    With `raw`, name fields are their string-table indices instead of the names.
    """

    try:
        event = frame_event_at(chart, data, ref)
    except (ActionChartError, IndexError, ValueError, struct.error):
        return -1, "", ()
    values: list[tuple[str, object]] = []
    for role, offset, table in FRAME_EVENT_REFERENCES.get(event.kind, ()):
        index, = struct.unpack_from("<H", data, event.offset + offset)
        values.append((role, index if raw else "" if index == NO_INDEX else chart.tables[table].value(index)))
    if event.kind == MODEL_ATTACHMENT_SOCKET_KIND:
        payload = socket_event_payload(data, event)
        values += [("mode", payload.mode), ("blend time", payload.blend_time)]
    if event.kind in COMBAT_EVENT_KINDS:
        try:
            check_event_layout(event)
        except ActionChartError:
            pass  # header flags no shipped event has: shown with no editable field
        else:
            values += list(event_values(data, event))
    return event.kind, event.kind_name, tuple(values)


def animation_value_rows(chart: ActionChart, data: bytes, index: int) -> tuple[ChartValueRow, ...]:
    """Every editable value of one animation, read from `data`."""

    animation = chart.animations[index]
    rows = [
        ChartValueRow("animation.start_time", index, 0, animation.start_time),
        ChartValueRow("animation.end_time", index, 0, animation.end_time),
    ]
    for array_name, fields in _ARRAY_FIELDS:
        for item in range(animation.array(array_name).count):
            tag = frame_tag_type(animation, data, item) if array_name == "frameTag" else None
            rows.extend(ChartValueRow(field, index, item, _read_f32(data, chart, field, index, item), tag_type=tag)
                        for field in fields)
    for item, ref in enumerate(animation.events):
        kind = _event_fields(chart, data, ref)[1]
        rows.append(ChartValueRow("event.begin", index, item, ref.begin, kind))
        rows.append(ChartValueRow("event.end", index, item, ref.end, kind))
    return tuple(rows)


def iter_value_rows(chart: ActionChart, data: bytes) -> Iterator[ChartValueRow]:
    yield chart_rate_row(chart)
    for index in range(len(chart.animations)):
        yield from animation_value_rows(chart, data, index)
    yield from chart_record_rows(chart, data)


def event_sound_names(chart: ActionChart, data: bytes, ref, names=None) -> tuple[tuple[str, int, str], ...]:
    """(role, key, name) for the Wwise keys of the event `ref` points at.

    `names` is a `WwiseNameIndex` (or None: keys only). Reads nothing else, so it is safe on
    the UI thread when the caller passes `current_wwise_name_index()`.
    """

    try:
        event = frame_event_at(chart, data, ref)
        keys = event_sound_keys(data, event)
    except (ActionChartError, IndexError, ValueError, struct.error):
        return ()
    lookup = getattr(names, "name_for_key", None)
    return tuple((key.role, key.key, lookup(key.key) if callable(lookup) else "") for key in keys)


def animation_event_rows(chart: ActionChart, data: bytes, index: int, *, names=None) -> tuple[EventRow, ...]:
    """Every frame event of one animation; `names` (a `WwiseNameIndex`) resolves sound keys."""

    rows = []
    for item, ref in enumerate(chart.animations[index].events):
        kind, kind_name, values = _event_fields(chart, data, ref)
        rows.append(EventRow(index, item, kind, kind_name, ref.begin, ref.end, values, event_users(chart, ref),
                             event_sound_names(chart, data, ref, names)))
    return tuple(rows)


def string_rows(chart: ActionChart, data: bytes, table: int) -> tuple[StringRow, ...]:
    """Entries of one table with how many animations or events use each, where that is known."""

    raw = chart.tables[table].raw
    uses: Optional[list[int]] = None
    if table == ANIMATION_TABLE:
        uses = [0] * len(raw)
        for animation in chart.animations:
            for at in (animation.clip_index, animation.paired_lower_clip_index):
                if 0 <= at < len(uses):
                    uses[at] += 1
    elif table == BLEND_TABLE:
        uses = [0] * len(raw)
        for animation in chart.animations:
            at = animation.blend_index
            if 0 <= at < len(uses):
                uses[at] += 1
    elif table == NAME_TABLE:
        uses = [0] * len(raw)
        for at in chart.include_names:
            if 0 <= at < len(uses):
                uses[at] += 1
        for animation in chart.animations:
            at = animation.mask_part_index
            if 0 <= at < len(uses):
                uses[at] += 1
    elif any(ref_table == table for refs in FRAME_EVENT_REFERENCES.values() for _r, _o, ref_table in refs):
        uses = [0] * len(raw)
        try:
            events = walk_frame_events(data, chart.frame_event_buffer) if chart.frame_event_buffer else ()
        except ActionChartError:
            events = ()
        for event in events:
            for _role, offset, ref_table in FRAME_EVENT_REFERENCES.get(event.kind, ()):
                if ref_table == table:
                    at, = struct.unpack_from("<H", data, event.offset + offset)
                    if 0 <= at < len(uses):
                        uses[at] += 1
    values = chart.tables[table].values
    return tuple(StringRow(table, index, value, None if uses is None else uses[index]) for index, value in enumerate(values))


# --- applying and comparing ---------------------------------------------------------


def _same_f32(left: float, right: float) -> bool:
    return struct.pack("<f", left) == struct.pack("<f", right)


def _same_value(left: object, right: object) -> bool:
    if isinstance(left, float) or isinstance(right, float):
        try:
            return _same_f32(float(left), float(right))
        except (TypeError, ValueError):
            return False
    return left == right


def _event_probe_changed(before: ActionChart, after: ActionChart, original: bytes, edited: bytes, ref) -> bool:
    """True when the event a frame event still points at holds other editable bytes now."""

    try:
        old_event = frame_event_at(before, original, ref)
        new_event = frame_event_at(after, edited, ref)
    except (ActionChartError, IndexError, ValueError, struct.error):
        return False
    if old_event.kind != new_event.kind or not event_edit_fields(old_event.kind):
        return old_event.kind != new_event.kind
    probes = [(offset, 2) for _role, offset, _table in FRAME_EVENT_REFERENCES.get(old_event.kind, ())]
    if old_event.kind == MODEL_ATTACHMENT_SOCKET_KIND:
        probes += [(12, 4), (26, 1)]
    if any(original[old_event.offset + at:old_event.offset + at + size]
           != edited[new_event.offset + at:new_event.offset + at + size] for at, size in probes):
        return True
    if old_event.kind in COMBAT_EVENT_KINDS:
        try:
            old_combat = event_values(original, old_event)
            new_combat = event_values(edited, new_event)
        except (ActionChartError, IndexError, ValueError, struct.error):
            return False
        return old_combat != new_combat
    return False


def compare_charts(original: bytes, edited: bytes, *, virtual_path: str) -> ActionChartChanges:
    """Decode both copies and list what differs: strings, per-animation resources, events, values.

    A string replaced in its table is listed once, not once per user; strings the edits
    appended are listed apart. Events are compared by the indices and values they hold,
    so an event copied for one animation shows up only for the fields that changed.
    """

    before = load_editable_chart(original, virtual_path)
    after = load_editable_chart(edited, virtual_path)
    original, edited = bytes(original), bytes(edited)
    if len(before.animations) != len(after.animations):
        raise ActionChartError("the edited chart no longer has the shipped chart's animations")
    strings: list[StringChange] = []
    appended: list[tuple[int, str]] = []
    for old_table, new_table in zip(before.tables, after.tables):
        if len(new_table.raw) < len(old_table.raw):
            raise ActionChartError(f"string table {old_table.index} lost entries")
        old_values, new_values = old_table.values, new_table.values
        strings += [StringChange(old_table.index, index, old, new)
                    for index, (old, new) in enumerate(zip(old_values, new_values)) if old != new]
        appended += [(old_table.index, value) for value in new_values[len(old_values):]]
    resources: list[ResourceChange] = []
    events: list[EventChange] = []
    for old_anim, new_anim in zip(before.animations, after.animations):
        if old_anim.clip_index != new_anim.clip_index:
            resources.append(ResourceChange(old_anim.index, "clip", before.clip_name(old_anim), after.clip_name(new_anim)))
        if old_anim.blend_index != new_anim.blend_index:
            resources.append(ResourceChange(old_anim.index, "blend", before.blend_name(old_anim), after.blend_name(new_anim)))
        if old_anim.mask_part_index != new_anim.mask_part_index:
            resources.append(ResourceChange(old_anim.index, "mask_part", before.mask_part_name(old_anim), after.mask_part_name(new_anim)))
        if (old_anim.paired_lower_clip_index != new_anim.paired_lower_clip_index
                or old_anim.paired_lower_clip_hash != new_anim.paired_lower_clip_hash):
            resources.append(ResourceChange(old_anim.index, "paired_lower_clip",
                                            before.paired_lower_clip_name(old_anim), after.paired_lower_clip_name(new_anim)))
        if len(old_anim.events) != len(new_anim.events):
            raise ActionChartError(f"animation {old_anim.index} changed its number of frame events")
        for item, (old_ref, new_ref) in enumerate(zip(old_anim.events, new_anim.events)):
            if old_ref.dword_offset == new_ref.dword_offset and not _event_probe_changed(
                    before, after, original, edited, old_ref):
                continue
            _kind, kind_name, old_fields = _event_fields(before, original, old_ref)
            _kind, _name, new_fields = _event_fields(after, edited, new_ref)
            old_raw = dict(_event_fields(before, original, old_ref, raw=True)[2])
            new_raw = dict(_event_fields(after, edited, new_ref, raw=True)[2])
            old_map = dict(old_fields)
            for name, new in new_fields:
                # A renamed table entry keeps its index; that rename is listed once, above.
                if not _same_value(old_raw.get(name), new_raw.get(name)):
                    events.append(EventChange(old_anim.index, item, kind_name, name, old_map.get(name), new))
    # Motion & Combat can add/remove windows. A flat zip would compare every
    # field after the insertion with an unrelated field, even on later moves.
    values: list[ValueChange] = []

    def compare_rows(old_rows: Iterable[ChartValueRow], new_rows: Iterable[ChartValueRow]) -> None:
        previous = {row.key: row.value for row in old_rows}
        for row in new_rows:
            if row.key in previous and not _same_value(previous[row.key], row.value):
                values.append(ValueChange(row, previous[row.key]))

    compare_rows((chart_rate_row(before),), (chart_rate_row(after),))
    for animation, (old_anim, new_anim) in enumerate(zip(before.animations, after.animations)):
        for array, fields in _ARRAY_FIELDS:
            old_count, new_count = old_anim.array(array).count, new_anim.array(array).count
            if old_count != new_count:
                field = fields[0].split(".", 1)[0] + ".count"
                values.append(ValueChange(ChartValueRow(field, animation, 0, new_count), old_count))
        compare_rows(animation_value_rows(before, original, animation), animation_value_rows(after, edited, animation))
    compare_rows(chart_record_rows(before, original), chart_record_rows(after, edited))
    return ActionChartChanges(tuple(strings), tuple(resources), tuple(events), tuple(values), tuple(appended))


def _event_value(chart: ActionChart, data: bytes, animation: int, item: int, name: str) -> object:
    _kind, _name, values = _event_fields(chart, data, chart.animations[animation].events[item])
    return dict(values).get(name)


def apply_action_chart_edits(
    data: bytes,
    request: ActionChartEditRequest,
    *,
    virtual_path: str,
    original: Optional[bytes] = None,
) -> ActionChartEditResult:
    """Apply retargets, per-animation resources, event fields and values; read the result back.

    `original` is the shipped chart the changes are listed against; it defaults to
    `data`, the copy being edited. Raises `ActionChartError` when an edit is outside
    the proven scope or does not read back as asked.
    """

    data = bytes(data)
    patched = data
    before = load_editable_chart(patched, virtual_path)
    for retarget in request.retargets:
        if retarget.old != retarget.new:
            patched, _count = retarget_chart_string(patched, retarget.table, retarget.old, retarget.new,
                                                    virtual_path=virtual_path)
    for resource in request.resources:
        patched = set_animation_resources(
            patched,
            resource.animation,
            clip=resource.clip,
            blend=resource.blend,
            mask_part=resource.mask_part,
            paired_lower_clip=resource.paired_lower_clip,
            virtual_path=virtual_path,
        )
    if request.events:
        current = load_editable_chart(patched, virtual_path)
        if current.frame_event_buffer is None:
            raise ActionChartError("this chart has no frame events to edit")
        # Every event must have a known size before any is changed, so a chart from
        # another game version is refused rather than written at a wrong offset.
        walk_frame_events(patched, current.frame_event_buffer)
    for edit in request.events:
        patched = apply_event_edits(patched, [EventEdit(edit.animation, edit.event, edit.field, edit.value)],
                                    only_this_animation=edit.only_this_animation, virtual_path=virtual_path)
    values = tuple(request.values)
    if values:
        patched = apply_chart_value_edits(patched, values, virtual_path=virtual_path)

    chart = load_editable_chart(patched, virtual_path)
    for retarget in request.retargets:
        if retarget.old != retarget.new and retarget.new not in chart.tables[retarget.table].values:
            raise ActionChartError(f"the chart does not read back {retarget.new!r}")
    for resource in request.resources:
        animation = chart.animations[resource.animation]
        if resource.clip is not None and chart.clip_name(animation) != resource.clip:
            raise ActionChartError(f"animation {resource.animation} does not read back clip {resource.clip!r}")
        if resource.blend is not None and chart.blend_name(animation) != resource.blend:
            raise ActionChartError(f"animation {resource.animation} does not read back blend space {resource.blend!r}")
        if resource.mask_part is not None and chart.mask_part_name(animation) != resource.mask_part:
            raise ActionChartError(f"animation {resource.animation} does not read back body mask {resource.mask_part!r}")
        if resource.paired_lower_clip is not None:
            if chart.paired_lower_clip_name(animation) != resource.paired_lower_clip:
                raise ActionChartError(
                    f"animation {resource.animation} does not read back paired lower clip {resource.paired_lower_clip!r}"
                )
            if animation.paired_lower_clip_hash != paired_lower_clip_hash(resource.paired_lower_clip):
                raise ActionChartError(f"animation {resource.animation} paired lower clip hash mismatch")
    for edit in request.events:
        stored = _event_value(chart, patched, edit.animation, edit.event, edit.field)
        if not _same_value(stored, edit.value):
            raise ActionChartError(f"frame event {edit.event + 1} of animation {edit.animation} reads back "
                                   f"{edit.field} {stored!r}, not {edit.value!r}")
    # Speed previews run as the user adjusts a factor. The value writer already
    # checks every byte outside these fields and verifies the section layout.
    # Reuse the read-back below instead of comparing every event and branch.
    rates_only = (original is None and not (request.retargets or request.resources or request.events)
                  and all(edit.field in ("speed.rate", "chart.action_speed_rate") for edit in values))
    rates: dict[tuple[str, int, int], ValueChange] = {}
    for edit in values:
        animation = -1 if edit.field == "chart.action_speed_rate" else edit.animation
        stored = _read_f32(patched, chart, edit.field, animation, edit.item)
        if not _same_f32(stored, edit.value):
            raise ActionChartError(f"{edit.field} reads back as {stored:g}, not {edit.value:g}")
        if rates_only:
            old = _read_f32(data, before, edit.field, animation, edit.item)
            if not _same_f32(old, stored):
                row = ChartValueRow(edit.field, animation, 0 if animation < 0 else edit.item, stored)
                rates[row.key] = ValueChange(row, old)
    if rates_only:
        changes = ActionChartChanges(values=tuple(rates[key] for key in sorted(rates)))
    else:
        changes = compare_charts(data if original is None else original, patched, virtual_path=virtual_path)
    return ActionChartEditResult(patched, chart, changes)


def change_summary(changes: ActionChartChanges, *, limit: int = 12) -> str:
    """A one-paragraph package description of the changes (plain data, not UI text)."""

    parts: list[str] = []
    for change in changes.strings:
        parts.append(f"{ACTION_CHART_STRING_TABLES[change.table]}: {change.old} -> {change.new}")
    for change in changes.resources:
        field_label = {"mask_part": "body mask", "paired_lower_clip": "paired lower clip"}.get(change.field, change.field)
        parts.append(f"animation {change.animation} {field_label}: {change.old or '-'} -> {change.new or '-'}")
    for change in changes.events:
        parts.append(f"animation {change.animation} event {change.item + 1} {change.field}: {change.old} -> {change.new}")
    for change in changes.values:
        row = change.row
        where = "chart" if row.animation < 0 else f"animation {row.animation}"
        parts.append(f"{row.field} ({where}): {change.old:g} -> {row.value:g}")
    hidden = len(parts) - limit
    parts = parts[:limit]
    if hidden > 0:
        parts.append(f"and {hidden} more")
    return "; ".join(parts)


# --- character packages (.paacdesc) -------------------------------------------------


@dataclass(frozen=True, slots=True)
class CharacterChartRow:
    package: str
    slot: str
    chart: str
    main: bool

    @property
    def archive_path(self) -> str:
        return chart_archive_path(self.chart)


def character_chart_rows(data: bytes) -> tuple[CharacterChartRow, ...]:
    """Every (character package, slot, chart) the action package description names."""

    rows = []
    for package in decode_action_package_description(data).packages:
        rows.append(CharacterChartRow(package.name, package.main_slot, package.main_chart, True))
        rows += [CharacterChartRow(package.name, slot, chart, False) for slot, chart in package.sub_packages]
    return tuple(rows)


# --- archive index ------------------------------------------------------------------

#: Extensions the editor looks up: charts, the descriptor, clips and the files tables name.
INDEX_EXTENSIONS = (".paa", ".paac", ".paacdesc", ".motionblending", ".paseq", ".prefab", ".pab", ".pasound")


@dataclass(frozen=True, slots=True)
class ChartArchiveIndex:
    """The archive paths and entries the editor needs, from one scan of the game's tables."""

    root: Path
    paths_by_extension: Mapping[str, tuple[str, ...]]
    entries_by_path: Mapping[str, ArchiveEntry]

    def entry_for_path(self, path: str) -> Optional[ArchiveEntry]:
        return self.entries_by_path.get(_normal(path).lower())

    @property
    def description_entry(self) -> Optional[ArchiveEntry]:
        paths = self.paths_by_extension.get(".paacdesc", ())
        preferred = next((path for path in paths if PurePosixPath(path).name.lower()
                          == "characteractionpackagedescription.paacdesc"), None)
        return self.entry_for_path(preferred or paths[0]) if paths else None


_INDEX_LOCK = threading.Lock()
_INDEX_CACHE: dict[str, tuple[tuple, ChartArchiveIndex]] = {}


def _pamt_stamp(root: Path) -> tuple:
    from cdmw.core.archive_format import discover_pamt_files
    from cdmw.domain.archives.discovery import BUILTIN_IGNORED_ARCHIVE_FOLDERS

    base = Path(root)
    ignored = {name.replace("\\", "/").casefold() for name in BUILTIN_IGNORED_ARCHIVE_FOLDERS}
    mount_lists = [p for p in (base / "meta/0.papgt", *base.glob("dlc/*/meta/0.papgt")) if p.is_file()]
    paths: set[Path] = set()
    stat_cache: dict[Path, tuple[int, int]] = {}
    used_mount_lists = False
    if mount_lists:
        try:
            from cdmw.core.papgt_format import read_papgt_directories

            resolved_base: Optional[Path] = None
            mount_paths: set[Path] = set()
            for mount_list in mount_lists:
                mount_paths.add(mount_list)
                mount_root = mount_list.parent.parent
                try:
                    root_rel = mount_root.relative_to(base)
                except ValueError:
                    root_rel = None
                for mount in read_papgt_directories(mount_list.read_bytes()):
                    folder = mount_root / mount.name
                    if root_rel is not None and ".." not in Path(mount.name).parts:
                        rel = (root_rel / mount.name).as_posix().casefold()
                    else:
                        if resolved_base is None:
                            resolved_base = base.resolve()
                        try:
                            rel = folder.resolve().relative_to(resolved_base).as_posix().casefold()
                        except (OSError, ValueError):
                            continue
                    if rel in ignored or not folder.is_dir():
                        continue
                    try:
                        with os.scandir(folder) as entries:
                            for entry in entries:
                                if entry.is_file() and entry.name.lower().endswith(".pamt"):
                                    entry_path = Path(entry.path)
                                    mount_paths.add(entry_path)
                                    if not entry.is_symlink():
                                        try:
                                            st = entry.stat()
                                            stat_cache[entry_path] = (st.st_mtime_ns, st.st_size)
                                        except OSError:
                                            pass
                    except OSError:
                        pass
            paths = mount_paths
            used_mount_lists = True
        except (OSError, ValueError):
            paths = set()
            stat_cache.clear()
            used_mount_lists = False

    if not used_mount_lists:
        paths = set(discover_pamt_files(base))

    stamps = []
    for path in paths:
        cached = stat_cache.get(path)
        if cached is not None:
            mtime_ns, size = cached
        else:
            try:
                stat = path.stat()
            except OSError:
                continue
            mtime_ns, size = stat.st_mtime_ns, stat.st_size
        stamps.append((str(path), mtime_ns, size))
    return tuple(sorted(stamps))


def chart_archive_index(
    root: Path | str,
    *,
    scan: Optional[Callable[[Path], Iterable[ArchiveEntry]]] = None,
    stop_event: Optional[threading.Event] = None,
    resident_source=None,
) -> ChartArchiveIndex:
    """Index the game's charts, clips and related files; reused until a .pamt changes.

    The full scan takes seconds, so this runs on a worker and the result is kept per
    game folder for the session.
    """

    text = str(root or "").strip()
    if not text or not Path(text).is_dir():
        raise ActionChartError("Set the game folder in Browse Archives before editing action charts.")
    root = Path(text)
    raise_if_cancelled(stop_event, "Reading the game archives was cancelled.")
    # A full scan and a published catalogue can select different active overrides.
    stamp = (resident_source, _pamt_stamp(root))
    key = str(root.resolve()).lower()
    with _INDEX_LOCK:
        cached = _INDEX_CACHE.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    raise_if_cancelled(stop_event, "Reading the game archives was cancelled.")
    wanted = set(INDEX_EXTENSIONS)
    paths: dict[str, list[str]] = {ext: [] for ext in wanted}
    entries: dict[str, ArchiveEntry] = {}
    catalogue = None
    if scan is None and resident_source is not None:
        catalogue = resident_source.open(stop_event, package_root=root)
        candidates = catalogue.matching(tuple(sorted(wanted)), active_only=True, stop_event=stop_event)
    elif scan is not None:
        candidates = scan(root)
    else:
        from cdmw.core.archive_scan_cache import scan_archive_entries

        candidates = scan_archive_entries(root, stop_event=stop_event)
    for entry in candidates:
        path = _normal(entry.path)
        key_path = path.lower()
        if key_path in entries:
            continue
        # Hundreds of thousands of files: building a path object for each took seconds.
        name = key_path.rsplit("/", 1)[-1]
        dot = name.rfind(".")
        ext = name[dot:] if dot > 0 else ""
        if ext in wanted:
            paths[ext].append(path)
            entries[key_path] = entry
        elif key_path == MASK_ANIMATION_PARTS_PATH:
            entries[key_path] = entry
    if catalogue is not None:
        # Resolve one XML file directly instead of enumerating all XML resources.
        if hasattr(catalogue, "active_entry"):
            mask = catalogue.active_entry(MASK_ANIMATION_PARTS_PATH)
            if mask is not None:
                entries[MASK_ANIMATION_PARTS_PATH] = mask
        catalogue.validate_sources(stop_event)
    raise_if_cancelled(stop_event, "Reading the game archives was cancelled.")
    index = ChartArchiveIndex(root, {ext: tuple(sorted(items, key=str.lower)) for ext, items in paths.items()}, entries)
    with _INDEX_LOCK:
        _INDEX_CACHE[key] = (stamp, index)
    return index


def character_rows_from_index(index: ChartArchiveIndex, read: Callable[[ArchiveEntry], bytes]) -> tuple["CharacterChartRow", ...]:
    entry = index.description_entry
    if entry is None:
        raise ActionChartError("The character action package description (.paacdesc) is not in the game archives.")
    return character_chart_rows(read(entry))


def chart_users(
    rows: Iterable["CharacterChartRow"],
    chart_path: str,
    includes: Optional[Mapping[str, Sequence[str]]] = None,
) -> tuple[str, ...]:
    """Character slots that use a chart, directly or through a slot chart that includes it."""

    wanted = _normal(chart_path).lower()
    users: list[str] = []
    for row in rows:
        path = row.archive_path.lower()
        if path == wanted:
            users.append(f"{row.package} ({row.slot})")
        elif includes is not None and wanted in {item.lower() for item in included_charts(includes, path)}:
            users.append(f"{row.package} ({row.slot}, via {PurePosixPath(row.chart).name})")
    return tuple(dict.fromkeys(users))


@dataclass(frozen=True, slots=True)
class ClipInfo:
    clip: str
    archive_path: str
    duration: float
    frames: int


def clip_info(index: ChartArchiveIndex, clip: str, read: Callable[[ArchiveEntry], bytes]) -> ClipInfo:
    """Length and frame count of a clip as a chart names it (relative to character/motion/)."""

    from tools.paa_motion.format import parse_paa
    from tools.paa_motion.timing import duration_seconds

    entry = None
    for candidate in (CLIP_ROOT + _normal(clip), _normal(clip)):
        entry = index.entry_for_path(candidate)
        if entry is not None:
            break
    if entry is None:
        raise ActionChartError(f"{clip} is not in the game archives.")
    try:
        motion = parse_paa(read(entry), name=PurePosixPath(_normal(entry.path)).name)
        duration = float(duration_seconds(motion))
    except Exception as exc:  # noqa: BLE001 - a parse failure is reported, not raised raw
        raise ActionChartError(f"{clip} could not be read as an animation clip: {exc}") from exc
    return ClipInfo(clip, _normal(entry.path), duration, int(motion.frame_count))


# --- other charts that play a clip -----------------------------------------------


@dataclass(frozen=True, slots=True)
class ClipUse:
    """One chart that plays a clip, and how many of its animations do."""

    chart: str
    animations: int


@dataclass(frozen=True, slots=True)
class LinkedClipChange:
    """Replace clip `old` with `new` everywhere in another chart of the same mod."""

    chart: str
    old: str
    new: str


@dataclass(frozen=True, slots=True)
class ChartScan:
    """What every standard chart plays and includes, from one pass over the game's charts."""

    clip_uses: Mapping[str, tuple[ClipUse, ...]]
    includes: Mapping[str, tuple[str, ...]]
    blend_rows: Mapping[str, tuple[tuple[str, int], ...]] = field(default_factory=dict)


_USAGE_LOCK = threading.Lock()
_USAGE_CACHE: dict[int, tuple[ChartArchiveIndex, ChartScan]] = {}


def chart_scan(
    index: ChartArchiveIndex,
    read: Callable[[ArchiveEntry], bytes],
    *,
    stop_event: Optional[threading.Event] = None,
) -> ChartScan:
    """Read every standard chart once: which clips it plays and which charts it includes.

    Included charts are the sub-chart names in table 0 (`include_names`), stored
    without the folder and extension. Reading all charts takes a few seconds, so the
    result is kept for as long as `index` is the current one.
    """

    raise_if_cancelled(stop_event, "Listing the charts that play a clip was cancelled.")
    with _USAGE_LOCK:
        cached = _USAGE_CACHE.get(id(index))
    if cached is not None and cached[0] is index:
        return cached[1]
    uses: dict[str, list[ClipUse]] = {}
    blend_rows: dict[str, list[tuple[str, int]]] = {}
    includes: dict[str, tuple[str, ...]] = {}
    for path in index.paths_by_extension.get(ACTION_CHART_EXTENSION, ()):
        if not is_editable_action_chart_path(path):
            continue
        raise_if_cancelled(stop_event, "Listing the charts that play a clip was cancelled.")
        entry = index.entry_for_path(path)
        if entry is None:
            continue
        try:
            data = read(entry)
            chart = load_editable_chart(data, path)
        except (ActionChartError, OSError, ValueError):
            continue
        for row in string_rows(chart, data, ANIMATION_TABLE):
            if row.uses:
                uses.setdefault(row.value.lower(), []).append(ClipUse(path, int(row.uses)))
        for animation in chart.animations:
            name = chart.blend_name(animation)
            if name:
                blend_rows.setdefault(blend_path(name), []).append((path, animation.index))
        names = chart.tables[0]
        found = []
        for at in chart.include_names:
            included = index.entry_for_path(chart_archive_path(names.value(at))) if names.value(at) else None
            if included is not None:
                found.append(_normal(included.path))
        includes[path.lower()] = tuple(dict.fromkeys(found))
    raise_if_cancelled(stop_event, "Listing the charts that play a clip was cancelled.")
    result = ChartScan({clip: tuple(items) for clip, items in uses.items()}, includes,
                       {path: tuple(items) for path, items in blend_rows.items()})
    remember_chart_scan(index, result)
    return result


def remember_chart_scan(index: ChartArchiveIndex, scan: ChartScan) -> None:
    """Hand `scan` to every later `chart_scan` of `index`."""

    with _USAGE_LOCK:
        _USAGE_CACHE.clear()
        _USAGE_CACHE[id(index)] = (index, scan)


def clip_usage_index(
    index: ChartArchiveIndex,
    read: Callable[[ArchiveEntry], bytes],
    *,
    stop_event: Optional[threading.Event] = None,
) -> Mapping[str, tuple[ClipUse, ...]]:
    """Which charts play each clip, across every standard chart in the game."""

    return chart_scan(index, read, stop_event=stop_event).clip_uses


def included_charts(includes: Mapping[str, Sequence[str]], chart: str) -> tuple[str, ...]:
    """Every chart `chart` includes, directly or through other included charts, once each."""

    seen: dict[str, str] = {}
    stack = list(reversed(includes.get(_normal(chart).lower(), ())))
    own = _normal(chart).lower()
    while stack:
        path = stack.pop()
        key = path.lower()
        if key == own or key in seen:
            continue
        seen[key] = path
        stack.extend(reversed(includes.get(key, ())))
    return tuple(seen.values())


def charts_playing_clip(
    index: ChartArchiveIndex,
    clip: str,
    read: Callable[[ArchiveEntry], bytes],
    *,
    stop_event: Optional[threading.Event] = None,
) -> tuple[ClipUse, ...]:
    return clip_usage_index(index, read, stop_event=stop_event).get(_normal(clip).lower(), ())


def apply_linked_clip_changes(data: bytes, chart_path: str, changes: Iterable[LinkedClipChange]) -> bytes:
    """Replace each linked clip everywhere in one chart; a change already made is skipped."""

    patched = bytes(data)
    for change in changes:
        if change.old.lower() == change.new.lower() or _normal(change.chart).lower() != _normal(chart_path).lower():
            continue
        values = load_editable_chart(patched, chart_path).tables[ANIMATION_TABLE].values
        # Charts write the same clip path in different cases; the archive index matches
        # them case-insensitively, so this does too, and replaces each stored spelling.
        stored = [value for value in values if value.lower() == change.old.lower()]
        # None left: the clip was already changed here, to this clip or another one.
        for value in dict.fromkeys(stored):
            patched, _count = retarget_chart_string(patched, ANIMATION_TABLE, value, change.new, virtual_path=chart_path)
    return patched


# --- chart mods CDMW wrote --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChartMod:
    folder: Path
    title: str
    author: str
    version: str
    description: str
    charts: Mapping[str, bytes]
    loose: bool = False
    speed_tuning: Optional[Mapping[str, object]] = None

    def data_for_path(self, path: str) -> Optional[bytes]:
        key = _normal(path).lower()
        return next((data for name, data in self.charts.items() if _normal(name).lower() == key), None)


def _cdmw_manifest(folder: Path) -> dict:
    try:
        manifest = json.loads((Path(folder) / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if isinstance(manifest, dict) and str(manifest.get("generator", "")).startswith(CDMW_GENERATOR):
        return manifest
    return {}


def _is_chart_archive(manifest: dict) -> bool:
    return (manifest.get("structure") == "archive_group" and "action chart" in str(manifest.get("generator"))
            and re.fullmatch(r"[0-9]{4}", str(manifest.get("archive_group", DMM_ARCHIVE_GROUP))) is not None)


def is_chart_mod(folder: Path) -> bool:
    return _is_chart_archive(_cdmw_manifest(folder))


def is_loose_chart_mod(folder: Path) -> bool:
    """A DMM loose mod CDMW wrote (Motion & Combat's Your mod) that carries action charts.

    Its charts sit at their game paths under the folder (`archive_loose_mod`, game-relative),
    so they are read from disk; `is_chart_mod` stays the test for the `0036` archive group
    that the action chart writers replace in place.
    """

    folder = Path(folder)
    manifest = _cdmw_manifest(folder)
    if not manifest or manifest.get("structure") == "archive_group":
        return False
    charts = folder / CHART_ROOT.rstrip("/").split("/")[0]
    return charts.is_dir() and any(charts.rglob(f"*{ACTION_CHART_EXTENSION}"))


def is_readable_chart_mod(folder: Path) -> bool:
    """Either kind of chart mod CDMW wrote: the `0036` archive group or a loose mod."""

    return is_chart_mod(folder) or is_loose_chart_mod(folder)


def _read_loose_chart_mod(folder: Path, manifest: Mapping[str, object]) -> ChartMod:
    charts: dict[str, bytes] = {}
    root = folder / CHART_ROOT.rstrip("/").split("/")[0]
    for file in sorted(root.rglob(f"*{ACTION_CHART_EXTENSION}")):
        if not file.is_file() or file.is_symlink():
            continue
        path = _normal(file.relative_to(folder).as_posix())
        if not is_editable_action_chart_path(path):
            continue
        data = file.read_bytes()
        load_editable_chart(data, path)
        charts[path] = data
    if not charts:
        raise ActionChartError(f"{folder.name} holds no action charts.")
    return ChartMod(folder, str(manifest.get("title") or manifest.get("name") or folder.name),
                    str(manifest.get("author") or ""), str(manifest.get("version") or "1.0"),
                    str(manifest.get("description") or ""), charts, loose=True, speed_tuning=manifest.get("speed_tuning"))


def read_chart_mod(folder: Path | str) -> ChartMod:
    """The charts a chart mod CDMW wrote holds: from its archive group, or loose on disk."""

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt

    folder = Path(folder)
    manifest = _cdmw_manifest(folder)
    if manifest and manifest.get("structure") != "archive_group":
        return _read_loose_chart_mod(folder, manifest)
    if not _is_chart_archive(manifest):
        raise ActionChartError(f"{folder.name} is not an action chart mod CDMW wrote.")
    group = str(manifest.get("archive_group") or DMM_ARCHIVE_GROUP)
    pamt = folder / group / "0.pamt"
    if not pamt.is_file():
        raise ActionChartError(f"{folder.name} has no {group}/0.pamt.")
    charts: dict[str, bytes] = {}
    seen: set[str] = set()
    for entry in parse_archive_pamt(pamt):
        path = _normal(entry.path)
        # A later export replaces the whole archive. Never silently omit a member.
        if not is_editable_action_chart_path(path):
            raise ActionChartError(f"{path} is not an editable action chart")
        if path.lower() in seen:
            raise ActionChartError(f"{path} was given twice")
        seen.add(path.lower())
        data = read_archive_entry_data(entry)[0]
        load_editable_chart(data, path)
        charts[path] = data
    if not charts:
        raise ActionChartError(f"{folder.name} holds no action charts.")
    return ChartMod(folder, str(manifest.get("title") or manifest.get("name") or folder.name),
                    str(manifest.get("author") or ""), str(manifest.get("version") or "1.0"),
                    str(manifest.get("description") or ""), charts, speed_tuning=manifest.get("speed_tuning"))


# --- export -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionChartModResult:
    folder: Path
    replaced: bool
    title: str
    group: str
    changes: ActionChartChanges
    charts: tuple[str, ...] = ()


def mod_destination(parent: Path, title: str) -> tuple[Path, bool]:
    """The mod folder for `title` under `parent`, and whether it replaces one CDMW wrote."""

    from cdmw.domain.packages.layout import sanitize_mod_package_folder_name

    folder = Path(parent) / sanitize_mod_package_folder_name(title)
    if not folder.exists():
        return folder, False
    manifest = _cdmw_manifest(folder) if folder.is_dir() else {}
    if _is_chart_archive(manifest):
        return folder, True
    if manifest:
        raise ActionChartError(f"{folder.name} is another kind of mod CDMW wrote, not an action chart mod. "
                               "Choose another mod name.")
    raise ActionChartError(f"A folder named {folder.name} already exists and CDMW did not write it. "
                           "Choose another mod name.")


def _staging_parent(folder: Path) -> Path:
    """Where to build a mod before swapping it in: beside its parent folder, on the same drive.

    A manager lists every folder in its mods folder, so building inside it would show a
    half-written mod; dmm_send stages one level up for the same reason.
    """

    above = folder.parent.parent
    if above != folder.parent and above.drive.lower() == folder.parent.drive.lower():
        try:
            probe = Path(tempfile.mkdtemp(prefix=".cdmw-probe-", dir=above))
        except OSError:
            return folder.parent
        probe.rmdir()
        return above
    return folder.parent


def _game_root(entry: ArchiveEntry) -> Optional[Path]:
    pamt = getattr(entry, "pamt_path", None)
    return Path(pamt).parent.parent if pamt else None


_CHART_PUBLISH_LOCK = threading.Lock()


def _mod_revision(folder: Path) -> tuple:
    """Detect another editor replacing the destination while this worker prepares a mod."""

    files = [folder / "manifest.json", *sorted(folder.glob("*/0.pa*"))]
    return tuple((s.st_ino, s.st_size, s.st_mtime_ns) for s in (file.stat() for file in files))


def _publish_chart_mod(
    folder: Path,
    charts: Sequence[tuple[ArchiveEntry, bytes]],
    *,
    parent: Path,
    title: str,
    description: str,
    author: str,
    version: str,
    game_root: Optional[Path],
    revision: Optional[tuple],
    extra_manifest: Optional[Mapping[str, object]] = None,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
):
    """Build the mod folder for exactly these charts beside its target, read it back and swap it in.

    `extra_manifest` keys are added after the standard ones. Shared by the one-chart export
    and `write_action_charts_mod`, so both write the same files for the same charts.
    """

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.core.atomic_file import atomic_publish_directory
    from cdmw.core.protected_roots import check_writable
    from cdmw.services.archive_overlay_package_service import export_archive_overlay_package

    requests = [ArchivePatchRequest(shipped, data) for shipped, data in charts]
    check_writable(folder)  # decision 46
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cdmw-chart-", dir=_staging_parent(folder)) as staging:
        stage = Path(staging) / folder.name
        stage.mkdir()
        shared = export_archive_overlay_package(
            requests, package_root=stage, group=DMM_ARCHIVE_GROUP,
            game_root=game_root, on_log=on_log, stop_event=stop_event,
        )
        wanted = {_normal(request.entry.path).lower(): bytes(request.payload_data) for request in requests}
        packaged = parse_archive_pamt(stage / shared.group / "0.pamt")
        if len(packaged) != len(wanted) or any(
                read_archive_entry_data(item)[0] != wanted.get(_normal(item.path).lower()) for item in packaged):
            raise ActionChartError("the written mod archive does not read back as the edited charts")
        manifest = {
            "format": "v1", "schema_version": 1, "kind": "archive_override_mod", "name": title, "title": title,
            "game": "Crimson Desert", "target_game": shared.target_game, "version": version, "author": author,
            "description": description, "generator": f"{CDMW_GENERATOR} - action chart editor",
            "files_dir": ".", "manager_targets": ["dmm"], "structure": "archive_group",
            "archive_group": shared.group, "file_count": shared.file_count, "overrides": list(shared.paths),
        }
        manifest.update(extra_manifest or {})
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        (stage / "modinfo.json").write_text(json.dumps(
            {"name": title, "title": title, "version": version, "author": author, "description": description},
            indent=2) + "\n", encoding="utf-8")
        (stage / "README.txt").write_text(
            f"{title}\n\n{description}\n\nEdited action charts:\n" + "".join(f"  {path}\n" for path in shared.paths) +
            "Add this folder in DMM and enable it there. Action chart edits have not been confirmed in game; "
            "disable the mod in DMM to undo it. The game's own files were only read.\n", encoding="utf-8")
        raise_if_cancelled(stop_event, "Action chart export cancelled.")
        with _CHART_PUBLISH_LOCK:
            _, exists = mod_destination(parent, title)
            if (_mod_revision(folder) if exists else None) != revision:
                raise ActionChartError("The mod changed during export. Reopen the mod or choose another mod name.")
            atomic_publish_directory(stage, folder, replace_existing=exists)
    return shared


def write_action_charts_mod(
    charts: Sequence[tuple[ArchiveEntry, bytes]],
    *,
    parent: Path,
    title: str,
    description: str = "",
    author: str = "",
    version: str = "1.0",
    extra_manifest: Optional[Mapping[str, object]] = None,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> ActionChartModResult:
    """Write exactly these edited charts (game entry, bytes) as the DMM mod `title`, in one build.

    The mod holds these charts and nothing else: the caller decides what an earlier
    version's charts become. Every chart must be an editable action chart that decodes,
    and no path may come twice. A folder CDMW did not write is never replaced.
    """

    title = str(title or "").strip()
    if not title:
        raise ActionChartError("Name the mod before exporting it.")
    charts = [(entry, bytes(data)) for entry, data in charts]
    if not charts:
        raise ActionChartError("there are no charts to export")
    seen: set[str] = set()
    for entry, data in charts:
        path = _normal(entry.path)
        if not is_editable_action_chart_path(path):
            raise ActionChartError(f"{entry.path} is not an editable action chart")
        if path.lower() in seen:
            raise ActionChartError(f"{path} was given twice")
        seen.add(path.lower())
        load_editable_chart(data, path)
    folder, replaced = mod_destination(Path(parent), title)
    paths = ", ".join(_normal(entry.path) for entry, _data in charts[:3]) + (" and others" if len(charts) > 3 else "")
    shared = _publish_chart_mod(
        folder, charts, parent=Path(parent), title=title,
        revision=_mod_revision(folder) if replaced else None,
        description=str(description or "").strip() or f"Action chart edits for {paths}.",
        author=author, version=version, game_root=_game_root(charts[0][0]), extra_manifest=extra_manifest,
        on_log=on_log, stop_event=stop_event)
    return ActionChartModResult(folder, replaced, title, shared.group, None, tuple(shared.paths))


def _kept_speed_metadata(mod: ChartMod, updated: set[str]) -> dict:
    """Keep speed presets for untouched charts. Edited charts must derive their speed from the bytes."""

    block = mod.speed_tuning
    if not isinstance(block, dict) or not isinstance(block.get("charts"), dict):
        return {}
    marks = {path: value for path, value in block["charts"].items()
             if path.lower() not in updated and isinstance(value, dict)
             and str(value.get("linked_to", "")).lower() not in updated}
    if not marks:
        return {}
    kept = {**block, "charts": marks}
    profile = block.get("profile")
    if isinstance(profile, dict) and isinstance(profile.get("sets"), list):
        if any(str(path).lower() in updated for path in profile["sets"]):
            kept.pop("profile")
    return {"speed_tuning": kept}


def write_action_chart_mod(
    entry: ArchiveEntry,
    original: bytes,
    edited: bytes,
    *,
    parent: Path,
    title: str,
    description: str = "",
    author: str = "",
    version: str = "1.0",
    keep_existing: bool = True,
    source_mod: Optional[ChartMod] = None,
    shipped_entries: Optional[Callable[[str], Optional[ArchiveEntry]]] = None,
    linked: Iterable[LinkedClipChange] = (),
    read_shipped: Optional[Callable[[ArchiveEntry], bytes]] = None,
    on_log: Optional[Callable[[str], None]] = None,
    stop_event: Optional[threading.Event] = None,
) -> ActionChartModResult:
    """Write the edited chart as a DMM archive-group mod folder named after `title`.

    The chart is checked again first: it must decode as an action chart and differ from
    the shipped copy. It is built beside the target, read back from the written archive,
    then swapped in, so a failed build leaves an earlier version in place. A folder CDMW
    did not write is never replaced. The game archives are only read.

    With `keep_existing`, the other charts an earlier export put in the same mod stay
    in it, so one mod can carry a whole moveset; `shipped_entries` finds their game
    entries by path. The edited chart replaces its own earlier version. When resuming
    `source_mod`, check the open chart against its latest saved bytes before replacing it.

    `linked` replaces clips in other charts of the same mod, on top of the version
    the mod already holds or else the shipped chart (`read_shipped` reads that).
    """

    if not is_editable_action_chart_path(entry.path):
        raise ActionChartError(f"{entry.path} is not an editable action chart")
    title = str(title or "").strip()
    if not title:
        raise ActionChartError("Name the mod before exporting it.")
    changes = compare_charts(original, edited, virtual_path=entry.path)
    linked = tuple(item for item in linked if item.old.lower() != item.new.lower())
    if changes.empty and not linked:
        raise ActionChartError("the chart has no changes to export")
    folder, replaced = mod_destination(parent, title)
    revision = _mod_revision(folder) if replaced else None
    if on_log is not None:
        on_log(f"Source action chart: {entry.path}")
        on_log(f"{changes.count} change(s), read back from the edited chart.")
    edited = bytes(edited)
    own = _normal(entry.path).lower()
    # path -> (game entry, bytes); the edited chart goes in last so it wins.
    charts: dict[str, tuple[ArchiveEntry, bytes]] = {}

    def _shipped(path: str) -> ArchiveEntry:
        shipped = shipped_entries(path) if shipped_entries is not None else None
        if shipped is None:
            raise ActionChartError(f"{path} is not in the game archives. Export to a new mod name instead.")
        return shipped

    resuming = source_mod is not None and source_mod.folder.resolve() == folder.resolve()
    previous = read_chart_mod(folder) if replaced and (keep_existing or resuming) else None
    current = previous.data_for_path(own) if previous else None
    if resuming:
        if current is None or current != source_mod.data_for_path(own):
            raise ActionChartError("This chart changed since you opened the mod. Reopen the mod or choose another mod name.")
    updated: set[str] = set()
    if previous and keep_existing:
        for path, data in previous.charts.items():
            if path.lower() != own:
                charts[path.lower()] = (_shipped(path), data)
                if on_log is not None:
                    on_log(f"Keeping {path} from the earlier export.")
    targets = {_normal(item.chart).lower(): _normal(item.chart) for item in linked}
    for path in sorted(targets.values(), key=str.lower):
        if path.lower() == own:
            continue
        shipped = _shipped(path)
        if path.lower() in charts:
            base = charts[path.lower()][1]
        elif read_shipped is not None:
            base = read_shipped(shipped)
        else:
            raise ActionChartError(f"{path} cannot be read to change its clips.")
        patched = apply_linked_clip_changes(base, path, linked)
        if patched == base:
            continue
        updated.add(path.lower())
        charts[path.lower()] = (shipped, patched)
        if on_log is not None:
            on_log(f"Changing clips in {path} as well.")
    if not changes.empty:
        charts[own] = (entry, edited)
        if current != edited:
            updated.add(own)
    elif not updated:
        raise ActionChartError("the chart has no changes to export")
    elif keep_existing and current is not None:
        # A linked-only export makes no request to replace the open chart.
        charts[own] = (entry, current)
    shared = _publish_chart_mod(
        folder, list(charts.values()), parent=parent, title=title,
        revision=revision, extra_manifest=_kept_speed_metadata(previous, updated) if previous and keep_existing else None,
        description=str(description or "").strip() or f"Action chart edit for {entry.path}.",
        author=author, version=version, game_root=_game_root(entry), on_log=on_log, stop_event=stop_event)
    return ActionChartModResult(folder, replaced, title, shared.group, changes, tuple(shared.paths))


__all__ = [
    "ACTION_CHART_EXTENSION",
    "DEFAULT_MASK_PART_NAMES",
    "MASK_ANIMATION_PARTS_PATH",
    "chart_record_rows",
    "event_sound_names",
    "CHART_ROOT",
    "CLIP_ROOT",
    "DMM_ARCHIVE_GROUP",
    "NAME_TABLES",
    "ActionChartChanges",
    "ActionChartEditRequest",
    "ActionChartEditResult",
    "ActionChartModResult",
    "ChartArchiveIndex",
    "ChartMod",
    "ChartScan",
    "ClipInfo",
    "ClipUse",
    "LinkedClipChange",
    "INDEX_EXTENSIONS",
    "AnimationResourceEdit",
    "CharacterChartRow",
    "ChartValueRow",
    "EventChange",
    "EventFieldEdit",
    "EventRow",
    "ResourceChange",
    "StringChange",
    "StringRetarget",
    "StringRow",
    "TableCatalog",
    "ValueChange",
    "animation_event_rows",
    "animation_value_rows",
    "apply_linked_clip_changes",
    "charts_playing_clip",
    "chart_scan",
    "included_charts",
    "clip_usage_index",
    "apply_action_chart_edits",
    "build_resource_catalog",
    "change_summary",
    "character_chart_rows",
    "character_rows_from_index",
    "chart_archive_index",
    "chart_users",
    "clip_info",
    "is_chart_mod",
    "is_loose_chart_mod",
    "is_readable_chart_mod",
    "read_chart_mod",
    "chart_archive_path",
    "chart_rate_row",
    "compare_charts",
    "event_field_table",
    "is_action_chart_path",
    "is_editable_action_chart_path",
    "iter_value_rows",
    "load_editable_chart",
    "load_mask_part_names",
    "mod_destination",
    "parse_mask_part_names",
    "string_rows",
    "unknown_resources",
    "write_action_chart_mod",
    "write_action_charts_mod",
]
