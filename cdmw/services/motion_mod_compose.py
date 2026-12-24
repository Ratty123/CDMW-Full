"""Compose chart edits from several Motion & Combat panels onto the same output files.

A `ChartEditGroup` is one line in Your mod: a set of chart transforms (functions from chart
bytes to chart bytes) and the `manifest.json` metadata that lets the mod reopen. The
placement packager applies each transform to the bytes the isolated operation replay wrote
for that chart (a carry hand-off retime, say), or to the shipped chart when no operation
touched it, so two panels editing one `.paac` compose instead of refusing each other.

Speed sets are the first kind of group: `speed_edit_group` turns the queued sets of a
`MotionModDraft` into the same value edits `animation_speed_service.plan_speed_edits`
makes for the legacy `0036` export, and records them under `manifest.json`'s
`speed_tuning` block in the same schema, so `read_speed_set` reads either mod back.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Callable, Mapping, Optional, Sequence

from cdmw.services.action_chart_edit_service import load_editable_chart
from cdmw.services.animation_speed_service import (
    MANIFEST_KEY,
    SPEED_GENERATOR_NOTE,
    SpeedTuningError,
    _clip_factors,
    _describe,
    _normal,
    plan_speed_edits,
)

#: Your mod's key for the queued animation speed sets.
SPEED_GROUP_KEY = "speed_tuning"
#: Your mod's key, and the manifest.json block, for timeline and inspector edits.
COMBAT_GROUP_KEY = "combat_edits"

ChartReader = Callable[[str], Optional[bytes]]
"""The shipped bytes of a chart path, or None when the game does not hold it."""


@dataclass(frozen=True, slots=True)
class ChartTransform:
    """Edits for one chart, applied in order to whatever bytes the chart has by then."""

    path: str
    base: bytes
    steps: tuple[Callable[[bytes], bytes], ...]

    def apply(self, data: Optional[bytes] = None) -> bytes:
        out = self.base if data is None else bytes(data)
        for step in self.steps:
            out = step(out)
        return out


@dataclass(frozen=True, slots=True)
class ChartEditGroup:
    key: str
    title: str
    detail: tuple[str, ...] = ()
    transforms: Mapping[str, ChartTransform] = field(default_factory=dict)
    #: Top-level `manifest.json` entries this group adds (merged with other groups' blocks).
    manifest: Mapping[str, object] = field(default_factory=dict)
    name_hint: str = ""


def _speed_step(path: str, factors, clip_factors=None, scale_rate=True):
    def step(data: bytes) -> bytes:
        return plan_speed_edits(data, path, factors, clip_factors=clip_factors, scale_rate=scale_rate).edited

    return step


def _speed_lines(entries: Sequence[object]) -> tuple[str, tuple[str, ...]]:
    own = {_normal(entry.path).lower() for entry in entries}
    detail = []
    for entry in entries:
        path = _normal(entry.path)
        linked = [PurePosixPath(_normal(item)).name for item in dict.fromkeys(entry.linked)
                  if _normal(item).lower() not in own and _normal(item).lower() != path.lower()]
        line = f"{entry.label}: {_describe(entry.factors)}"
        if linked:
            line += f" (also {', '.join(linked)})"
        detail.append(line)
    count = len(entries)
    title = f"Animation speed: {entries[0].label}" if count == 1 else f"Animation speed: {count} sets"
    return title, tuple(detail)


def speed_group_summary(entries: Sequence[object]) -> ChartEditGroup:
    """The Your mod line for queued speed sets, without reading any chart (no transforms)."""

    title, detail = _speed_lines(entries)
    return ChartEditGroup(SPEED_GROUP_KEY, title, detail, name_hint=title.replace("Animation speed: ", "Speed "))


def speed_edit_group(entries: Sequence[object], read: ChartReader) -> Optional[ChartEditGroup]:
    """The queued speed sets as chart transforms, or None when nothing is queued.

    A linked chart that is also queued as a set of its own keeps its own factors, as the
    legacy export does: its moves would otherwise be scaled twice. Raises `SpeedTuningError`
    when a chart is missing or a factor would push a rate past what a chart holds.
    """

    if not entries:
        return None
    own = {_normal(entry.path).lower() for entry in entries}
    steps: dict[str, list] = {}
    bases: dict[str, bytes] = {}
    paths: dict[str, str] = {}
    charts_block: dict[str, object] = {}

    def base_of(path: str) -> bytes:
        key = path.lower()
        if key not in bases:
            data = read(path)
            if data is None:
                raise SpeedTuningError(f"{path} is not in the game archives.")
            bases[key] = bytes(data)
            paths[key] = path
        return bases[key]

    linked_clips: dict[str, dict[str, float]] = {}
    linked_owners: dict[str, str] = {}
    linked_factors: dict[str, object] = {}
    for entry in entries:
        path = _normal(entry.path)
        shipped = base_of(path)
        steps.setdefault(path.lower(), []).append(_speed_step(path, entry.factors))
        charts_block[path] = entry.factors.to_data()
        clips = _clip_factors(load_editable_chart(shipped, path), shipped, entry.factors)
        for other in dict.fromkeys(_normal(item) for item in entry.linked):
            other_key = other.lower()
            if other_key == path.lower() or other_key in own:
                continue
            if other_key not in linked_owners:
                linked_owners[other_key] = path
                linked_factors[other_key] = entry.factors
                paths.setdefault(other_key, other)
            bucket = linked_clips.setdefault(other_key, {})
            for clip_key, factor in clips.items():
                bucket.setdefault(clip_key, factor)
    for other_key, merged_clips in linked_clips.items():
        if not merged_clips:
            continue
        other = paths[other_key]
        shipped_other = base_of(other)
        factors = linked_factors[other_key]
        if plan_speed_edits(shipped_other, other, factors, clip_factors=merged_clips, scale_rate=False).empty:
            continue
        steps.setdefault(other_key, []).append(
            _speed_step(other, factors, clip_factors=merged_clips, scale_rate=False)
        )
        charts_block.setdefault(other, {"linked_to": linked_owners[other_key]})
    transforms = {paths[key]: ChartTransform(paths[key], bases[key], tuple(items)) for key, items in steps.items()}
    title, detail = _speed_lines(entries)
    return ChartEditGroup(
        SPEED_GROUP_KEY, title, detail, transforms,
        {MANIFEST_KEY: {"note": SPEED_GENERATOR_NOTE, "charts": dict(sorted(charts_block.items()))}},
        name_hint=title.replace("Animation speed: ", "Speed "),
    )


def _ensure_event_order(data: bytes, path: str) -> bytes:
    """Sort out-of-order animation event rows by `begin` before structural edits check invariants."""

    import struct
    from cdmw.core.action_chart_binary import FRAME_EVENT_INSTANCE_SIZE, _animation_layout

    chart = load_editable_chart(data, path)
    buffer = bytearray(data)
    changed = False
    for anim_idx in range(len(chart.animations)):
        _first, count_at, end = _animation_layout(chart, data, anim_idx)
        count = buffer[count_at]
        if count > 1:
            rows = [
                struct.unpack_from("<ffIII", buffer, count_at + 1 + idx * FRAME_EVENT_INSTANCE_SIZE)
                for idx in range(count)
            ]
            sorted_rows = sorted(rows, key=lambda row: row[0])
            if any(a[:3] != b[:3] or a[4] != b[4] for a, b in zip(rows, sorted_rows)):
                block = b"".join(
                    struct.pack("<ffIII", begin, finish, dword, seq, cond)
                    for seq, (begin, finish, dword, _old_seq, cond) in enumerate(sorted_rows)
                )
                buffer[count_at + 1:end] = block
                changed = True
    return bytes(buffer) if changed else data


def _combat_group_end(edits: Sequence[Mapping[str, object]], start: int) -> int:
    """Where the run of edits that is applied together from ``start`` ends.

    Only value edits go together: a batch whole, single ones until one of them addresses an event
    by a number that an earlier `event.begin` of the run may have changed.
    """

    first = edits[start]
    end = start + 1
    if first["type"] != "value":
        return end
    batch = first.get("batch")
    if batch:
        while end < len(edits) and edits[end]["type"] == "value" and edits[end].get("batch") == batch:
            end += 1
        return end
    reordered_items: dict[int, set[int]] = {}
    if str(first["field"]) == "event.begin":
        reordered_items.setdefault(int(first["animation"]), set()).add(int(first["item"]))
    while end < len(edits):
        edit = edits[end]
        if edit["type"] != "value" or edit.get("batch"):
            break
        animation, item, field_name = int(edit["animation"]), int(edit["item"]), str(edit["field"])
        if animation in reordered_items and field_name.startswith("event.") and item not in reordered_items[animation]:
            break
        if field_name == "event.begin":
            reordered_items.setdefault(animation, set()).add(item)
        end += 1
    return end


def _apply_combat_group(data: bytes, path: str, group: Sequence[Mapping[str, object]]) -> bytes:
    """Value edits in place, event edits with their own copy-on-edit choice."""

    from cdmw.core.action_chart_binary import (
        ChartValueEdit,
        EventEdit,
        apply_chart_value_edits,
        apply_event_edits,
        set_animation_resources,
    )

    edit = group[0]
    if edit["type"] == "structure":
        return apply_structure_edit(_ensure_event_order(data, path), path, edit)
    if edit["type"] == "resource":
        return set_animation_resources(data, int(edit["animation"]), clip=edit.get("clip"), blend=edit.get("blend"),
                                       virtual_path=path)
    if edit["type"] == "value":
        return apply_chart_value_edits(
            data,
            [ChartValueEdit(e["field"], e["value"], e["animation"], e["item"]) for e in group],
            virtual_path=path,
            keep_event_order=True,
        )
    return apply_event_edits(data, [EventEdit(edit["animation"], edit["event"], edit["field"], edit["value"])],
                             only_this_animation=bool(edit.get("only_this", True)), virtual_path=path)


def _combat_step(path: str, edits: Sequence[Mapping[str, object]]):
    """The edits in order, as one transform of the chart's bytes."""

    def step(data: bytes) -> bytes:
        at = 0
        while at < len(edits):
            end = _combat_group_end(edits, at)
            data = _apply_combat_group(data, path, edits[at:end])
            at = end
        return data

    return step


class _DraftChartViews:
    """The last chart shown with its queued edits, and the bytes it had on the way there.

    Every timeline edit shows the chart again with all edits before it. A shipped chart takes a few
    tenths of a second per step, so starting over made the tenth edit ten times as slow as the first.
    """

    KEPT_STAGES = 12

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._chart: tuple[str, bytes] = ("", b"")
        self._edits: tuple[Mapping[str, object], ...] = ()
        #: (edits applied, whether the last of them can take no more into its run, bytes).
        self._stages: list[tuple[int, bool, bytes]] = []

    def view(self, data: bytes, path: str, edits: tuple[Mapping[str, object], ...]) -> bytes:
        with self._lock:
            stages = self._stages if self._chart == (path, data) else []
            shared = next((at for at, (old, new) in enumerate(zip(self._edits, edits)) if old != new),
                          min(len(self._edits), len(edits)))
            # Bytes after `count` edits still hold when the run that ended there ends there again.
            stages = [stage for stage in stages
                      if stage[0] <= shared and (stage[0] == len(edits) or stage[1] or stage[0] < shared)]
            at, _closed, out = stages[-1] if stages else (0, True, data)
            stages = stages[-self.KEPT_STAGES:]
            while at < len(edits):
                end = _combat_group_end(edits, at)
                out = _apply_combat_group(out, path, edits[at:end])
                stages.append((end, edits[at]["type"] != "value", out))
                at = end
            self._chart, self._edits, self._stages = (path, data), edits, stages[-self.KEPT_STAGES:]
            return out


_DRAFT_VIEWS = _DraftChartViews()


def apply_structure_edit(data: bytes, path: str, edit: Mapping[str, object]) -> bytes:
    """One Tier B structural edit (`motion_mod_draft.STRUCTURE_OPS`) on chart bytes."""

    from cdmw.core import action_chart_binary as charts

    op, animation, item = edit["op"], int(edit["animation"]), int(edit.get("item", 0))
    source = (int(edit.get("source_animation", animation)), int(edit.get("source_item", item)))
    if op == "duplicate_event":
        return charts.duplicate_frame_event(data, animation, item, begin=edit.get("begin"), end=edit.get("end"),
                                            virtual_path=path)
    if op == "insert_event":
        return charts.insert_frame_event(data, animation, *source, begin=edit.get("begin"), end=edit.get("end"),
                                         virtual_path=path)
    if op == "delete_event":
        return charts.delete_frame_event(data, animation, item, virtual_path=path)
    window = str(edit.get("window") or "")
    if op == "duplicate_window":
        return charts.duplicate_window(data, animation, window, item, start=edit.get("start"), end=edit.get("end"),
                                       virtual_path=path)
    if op == "insert_window":
        return charts.insert_window(data, animation, window, *source, start=edit.get("start"), end=edit.get("end"),
                                    virtual_path=path)
    if op == "delete_window":
        return charts.delete_window(data, animation, window, item, virtual_path=path)
    raise SpeedTuningError(f"Unknown structural edit {op!r}.")


def _combat_lines(entries: Sequence[object]) -> tuple[str, tuple[str, ...]]:
    detail = tuple(f"{entry.label}: {len(entry.edits)} change(s)" for entry in entries)
    title = (f"Combat edits: {entries[0].label}" if len(entries) == 1 else f"Combat edits: {len(entries)} sets")
    return title, detail


def combat_group_summary(entries: Sequence[object]) -> ChartEditGroup:
    title, detail = _combat_lines(entries)
    return ChartEditGroup(COMBAT_GROUP_KEY, title, detail, name_hint=title.replace("Combat edits: ", "Combat "))


def combat_edit_group(entries: Sequence[object], read: ChartReader) -> Optional[ChartEditGroup]:
    """Queued timeline/inspector edits as chart transforms, with a `combat_edits` manifest block."""

    if not entries:
        return None
    transforms = {}
    block = {}
    for entry in entries:
        path = _normal(entry.path)
        data = read(path)
        if data is None:
            raise SpeedTuningError(f"{path} is not in the game archives.")
        transforms[path] = ChartTransform(path, bytes(data), (_combat_step(path, entry.edits),))
        block[path] = [dict(edit) for edit in entry.edits]
    title, detail = _combat_lines(entries)
    return ChartEditGroup(COMBAT_GROUP_KEY, title, detail, transforms,
                          {COMBAT_GROUP_KEY: {"note": "CDMW Motion & Combat (experimental)", "charts": block}},
                          name_hint=title.replace("Combat edits: ", "Combat "))


#: Your mod's key, and the manifest.json block, for blend space edits.
BLEND_GROUP_KEY = "motionblending_edits"


def _blend_step(path: str, edits: Sequence[Mapping[str, object]]):
    from cdmw.services.motionblending_edit_service import edit_motionblending
    from tools.placement_studio.motionblending import BlendEdit

    blend_edits = tuple(BlendEdit(e["owner"], e["member"], e["value"], e["index"], e["element"]) for e in edits)

    def step(data: bytes) -> bytes:
        return edit_motionblending(data, path, blend_edits).data

    return step


def _blend_lines(entries: Sequence[object]) -> tuple[str, tuple[str, ...]]:
    detail = tuple(f"{entry.label}: {len(entry.edits)} value(s)" for entry in entries)
    title = (f"Blend space: {entries[0].label}" if len(entries) == 1 else f"Blend spaces: {len(entries)} files")
    return title, detail


def blend_group_summary(entries: Sequence[object]) -> ChartEditGroup:
    title, detail = _blend_lines(entries)
    return ChartEditGroup(BLEND_GROUP_KEY, title, detail, name_hint="Blend spaces")


def blend_edit_group(entries: Sequence[object], read: ChartReader) -> Optional[ChartEditGroup]:
    if not entries:
        return None
    transforms, block = {}, {}
    for entry in entries:
        path = _normal(entry.path)
        data = read(path)
        if data is None:
            raise SpeedTuningError(f"{path} is not in the game archives.")
        transforms[path] = ChartTransform(path, bytes(data), (_blend_step(path, entry.edits),))
        block[path] = [dict(edit) for edit in entry.edits]
    title, detail = _blend_lines(entries)
    return ChartEditGroup(BLEND_GROUP_KEY, title, detail, transforms,
                          {BLEND_GROUP_KEY: {"note": "CDMW Motion & Combat (experimental)", "files": block}},
                          name_hint="Blend spaces")


def compose_transforms(groups: Sequence[ChartEditGroup]) -> dict[str, ChartTransform]:
    """One transform per chart: every group's steps for it, in group order (speed, then combat)."""

    out: dict[str, ChartTransform] = {}
    canonical: dict[str, str] = {}
    for group in groups:
        for path, transform in group.transforms.items():
            lowered = path.lower()
            key = canonical.get(lowered)
            held = out.get(key) if key is not None else None
            if held is None:
                canonical[lowered] = path
                out[path] = transform
            elif held.base != transform.base:
                raise SpeedTuningError(f"Two changes start {path} from different game files.")
            else:
                out[key] = ChartTransform(key, held.base, held.steps + transform.steps)
    return out


def shipped_chart_reader(root: str, *, resident_source=None) -> ChartReader:
    """Shipped chart bytes from the game at `root`, through resident lookup or the chart index."""

    from cdmw.services.archive_read_service import read_archive_entry_data

    if resident_source is not None:
        catalogue = resident_source.open(package_root=root)
        if hasattr(catalogue, "active_entry"):
            def read_resident(path: str) -> Optional[bytes]:
                normalized = str(path or "").replace("\\", "/").strip().strip("/")
                if not normalized:
                    return None
                entry = catalogue.active_entry(normalized)
                return read_archive_entry_data(entry)[0] if entry is not None else None

            return read_resident

    from cdmw.services.action_chart_edit_service import chart_archive_index

    index = chart_archive_index(root, resident_source=resident_source)

    def read(path: str) -> Optional[bytes]:
        entry = index.entry_for_path(path)
        return read_archive_entry_data(entry)[0] if entry is not None else None

    return read


def draft_chart_view(data: bytes, path: str, entry) -> bytes:
    """A chart as the queued combat edits of a `CombatDraftEntry` leave it (for showing them)."""

    if entry is None or not entry.edits:
        return bytes(data)
    return _DRAFT_VIEWS.view(bytes(data), _normal(path), tuple(entry.edits))


def merge_manifest_blocks(groups: Sequence[ChartEditGroup]) -> dict[str, object]:
    """One dict of top-level manifest entries; two groups writing one key is refused."""

    merged: dict[str, object] = {}
    for group in groups:
        for key, value in group.manifest.items():
            if key in merged and merged[key] != value:
                raise SpeedTuningError(f"Two changes write {key} in manifest.json differently.")
            merged[key] = value
    return merged


__all__ = [
    "BLEND_GROUP_KEY",
    "blend_edit_group",
    "blend_group_summary",
    "COMBAT_GROUP_KEY",
    "combat_edit_group",
    "combat_group_summary",
    "apply_structure_edit",
    "compose_transforms",
    "draft_chart_view",
    "ChartEditGroup",
    "ChartReader",
    "ChartTransform",
    "SPEED_GROUP_KEY",
    "merge_manifest_blocks",
    "shipped_chart_reader",
    "speed_edit_group",
    "speed_group_summary",
]
