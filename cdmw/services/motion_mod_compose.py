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


def _combat_step(path: str, edits: Sequence[Mapping[str, object]]):
    """Apply the edits in order: value edits in place, event edits with their own copy-on-edit choice."""

    from cdmw.core.action_chart_binary import (
        ChartValueEdit,
        EventEdit,
        apply_chart_value_edits,
        apply_event_edits,
        set_animation_resources,
    )

    def step(data: bytes) -> bytes:
        idx = 0
        while idx < len(edits):
            edit = edits[idx]
            if edit["type"] == "structure":
                data = _ensure_event_order(data, path)
                data = apply_structure_edit(data, path, edit)
                idx += 1
            elif edit["type"] == "resource":
                data = set_animation_resources(
                    data,
                    int(edit["animation"]),
                    clip=edit.get("clip"),
                    blend=edit.get("blend"),
                    virtual_path=path,
                )
                idx += 1
            elif edit["type"] == "value":
                group = [edit]
                batch = edit.get("batch")
                if batch:
                    while (
                        idx + len(group) < len(edits)
                        and edits[idx + len(group)]["type"] == "value"
                        and edits[idx + len(group)].get("batch") == batch
                    ):
                        group.append(edits[idx + len(group)])
                else:
                    reordered_items: dict[int, set[int]] = {}
                    if str(edit["field"]) == "event.begin":
                        reordered_items.setdefault(int(edit["animation"]), set()).add(int(edit["item"]))
                    while idx + len(group) < len(edits):
                        nxt = edits[idx + len(group)]
                        if nxt["type"] != "value" or nxt.get("batch"):
                            break
                        nxt_anim = int(nxt["animation"])
                        nxt_item = int(nxt["item"])
                        nxt_field = str(nxt["field"])
                        if nxt_anim in reordered_items and nxt_field.startswith("event.") and nxt_item not in reordered_items[nxt_anim]:
                            break
                        if nxt_field == "event.begin":
                            reordered_items.setdefault(nxt_anim, set()).add(nxt_item)
                        group.append(nxt)
                data = apply_chart_value_edits(
                    data,
                    [ChartValueEdit(e["field"], e["value"], e["animation"], e["item"]) for e in group],
                    virtual_path=path,
                    keep_event_order=True,
                )
                idx += len(group)
            else:
                data = apply_event_edits(data, [EventEdit(edit["animation"], edit["event"], edit["field"],
                                                          edit["value"])],
                                         only_this_animation=bool(edit.get("only_this", True)), virtual_path=path)
                idx += 1
        return data

    return step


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
    return _combat_step(_normal(path), entry.edits)(bytes(data))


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
