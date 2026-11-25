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

    for entry in entries:
        path = _normal(entry.path)
        shipped = base_of(path)
        steps.setdefault(path.lower(), []).append(_speed_step(path, entry.factors))
        charts_block[path] = entry.factors.to_data()
        clips = _clip_factors(load_editable_chart(shipped, path), shipped, entry.factors)
        for other in dict.fromkeys(_normal(item) for item in entry.linked):
            if other.lower() == path.lower() or other.lower() in own:
                continue
            base_of(other)
            steps.setdefault(other.lower(), []).append(
                _speed_step(other, entry.factors, clip_factors=clips, scale_rate=False))
            charts_block.setdefault(other, {"linked_to": path})
    transforms = {paths[key]: ChartTransform(paths[key], bases[key], tuple(items)) for key, items in steps.items()}
    title, detail = _speed_lines(entries)
    return ChartEditGroup(
        SPEED_GROUP_KEY, title, detail, transforms,
        {MANIFEST_KEY: {"note": SPEED_GENERATOR_NOTE, "charts": dict(sorted(charts_block.items()))}},
        name_hint=title.replace("Animation speed: ", "Speed "),
    )


def shipped_chart_reader(root: str) -> ChartReader:
    """Shipped chart bytes from the game at `root`, through the cached chart index (reads archives)."""

    from cdmw.services.action_chart_edit_service import chart_archive_index
    from cdmw.services.archive_read_service import read_archive_entry_data

    index = chart_archive_index(root)

    def read(path: str) -> Optional[bytes]:
        entry = index.entry_for_path(path)
        return read_archive_entry_data(entry)[0] if entry is not None else None

    return read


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
    "ChartEditGroup",
    "ChartReader",
    "ChartTransform",
    "SPEED_GROUP_KEY",
    "merge_manifest_blocks",
    "shipped_chart_reader",
    "speed_edit_group",
    "speed_group_summary",
]
