"""Edit `.motionblending` blend spaces in place, for Motion & Combat > Rig & Charts and the AI tools.

The codec is `tools/placement_studio/motionblending.py` (`apply_blend_edits`), which writes only
values the file stores and refuses unknown container versions, inferred types and any change
of shape. This service adds the path rules, readable rows and a change list. It never touches
game archives: callers pass bytes in and get bytes back for a DMM loose mod.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from tools.placement_studio import motionblending as _codec
from tools.placement_studio.motionblending import (
    EDITABLE_BLEND_MEMBERS,
    SUPPORTED_CONTAINERS,
    BlendEdit,
    BlendError,
    BlendField,
)

MOTIONBLENDING_EXTENSION = ".motionblending"


class MotionBlendEditError(ValueError):
    """Why a blend space edit was refused; nothing was written."""


@dataclass(frozen=True, slots=True)
class BlendChange:
    owner: str
    index: int
    member: str
    element: int
    before: object
    after: object

    @property
    def text(self) -> str:
        where = self.owner if self.owner == "<root>" else f"{self.owner} {self.index}"
        return f"{where}: {self.member}[{self.element}] {self.before!r} -> {self.after!r}"


@dataclass(frozen=True, slots=True)
class BlendEditResult:
    path: str
    data: bytes
    changes: tuple[BlendChange, ...]


def _check_path(path: str) -> str:
    path = str(path or "").replace("\\", "/").strip("/").lower()
    if not path.endswith(MOTIONBLENDING_EXTENSION):
        raise MotionBlendEditError(f"{path or 'This file'} is not a .motionblending blend space.")
    return path


def blend_rows(data: bytes, path: str = "") -> tuple[BlendField, ...]:
    """Every editable stored value (refuses a file the writer would refuse)."""
    return inspect_blend(data, path)[1]


def inspect_blend(data: bytes, path: str):
    """Keep the decoded clip references alongside the editable rows for timing checks."""
    _check_path(path or "x" + MOTIONBLENDING_EXTENSION)
    try:
        return _codec.decode(data, path=path), _codec.blend_fields(data)
    except BlendError as exc:
        raise MotionBlendEditError(str(exc)) from None


def edit_motionblending(data: bytes, path: str, edits: Iterable[BlendEdit]) -> BlendEditResult:
    path = _check_path(path)
    edits = tuple(edits)
    if not edits:
        raise MotionBlendEditError("No blend space value was changed.")
    try:
        before = {(f.owner, f.index, f.member, f.element): f.value for f in _codec.blend_fields(data)}
        patched = _codec.apply_blend_edits(data, edits, path=path)
        after = {(f.owner, f.index, f.member, f.element): f.value for f in _codec.blend_fields(patched)}
    except BlendError as exc:
        raise MotionBlendEditError(str(exc)) from None
    changes = tuple(BlendChange(*key, before[key], after[key]) for key in before if before[key] != after.get(key))
    return BlendEditResult(path, patched, changes)


def edits_from_data(items: Sequence[dict]) -> tuple[BlendEdit, ...]:
    """`BlendEdit`s from plain dicts (owner, member, value, index, element), for the AI tools."""

    found = []
    for item in items:
        try:
            found.append(BlendEdit(str(item["owner"]), str(item["member"]), item["value"],
                                   int(item.get("index", 0)), int(item.get("element", 0))))
        except (KeyError, TypeError, ValueError) as exc:
            raise MotionBlendEditError(f"A blend edit needs owner, member and value: {exc}") from None
    return tuple(found)


__all__ = [
    "EDITABLE_BLEND_MEMBERS",
    "SUPPORTED_CONTAINERS",
    "BlendChange",
    "BlendEdit",
    "BlendEditResult",
    "MotionBlendEditError",
    "blend_rows",
    "edit_motionblending",
    "edits_from_data",
]
