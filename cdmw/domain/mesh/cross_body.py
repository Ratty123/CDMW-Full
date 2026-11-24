"""Pure rules for Morph & Refit's cross-body outfit port.

Skeleton matching
    Bones match by exact name first, then by a normalised alias key that ignores
    case, spaces versus underscores and zero padding in numbers (``Bip01 L
    ForeTwist1`` = ``Bip01 L ForeTwist01``, ``Elbow_In`` = ``Elbow In``). An
    alias key shared by several bones on either side is ambiguous and never
    matches. A source bone with no match folds to its nearest matched ancestor.

Hybrid Smart Retarget
    A garment keeps its authored weights. Each influence moves from its source
    bone to the matched (or folded) target bone, and onto a garment palette slot
    that names that target bone. A PAC palette never grows here: an influence
    whose target bone no palette slot names folds further up the target
    hierarchy, and a row that still cannot be placed refuses the Part. Rows keep
    their record capacity: six influences, four on cloth-simulated records,
    whose guide data is kept.

Palette validation
    Every palette slot the output keeps must name a bone of the target skeleton.
    A slot that does not is reported, and strict validation (the default)
    refuses the output instead of shipping an unverified slot. Palette
    extension and slot renaming stay unavailable (research section 5.2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import math
import re

CROSS_BODY_VERSION = 1
CROSS_BODY_KEY = "cross_body"
RETARGET_MODES = ("hybrid", "full")
ORDINARY_CAPACITY = 6
CLOTH_CAPACITY = 4
_DIGITS = re.compile(r"\d+")
_SEPARATORS = re.compile(r"[\s_]+")


def bone_alias_key(name: str, *, digits: bool = True) -> str:
    """The normalised alias key of a bone name; ``digits`` also drops zero padding."""
    text = _SEPARATORS.sub(" ", str(name or "").strip()).casefold()
    if digits:
        text = _DIGITS.sub(lambda m: str(int(m.group())), text)
    return text.replace(" ", "_")


@dataclass(frozen=True)
class BoneMatch:
    """Source bone name -> target bone name, with how each was found."""

    mapping: Mapping[str, str]
    exact: tuple[str, ...]
    aliases: tuple[tuple[str, str], ...]
    ambiguous: tuple[str, ...]
    source_only: tuple[str, ...]
    target_only: tuple[str, ...]

    @property
    def matched(self) -> int:
        return len(self.mapping)


def match_bone_names(source: Sequence[str], target: Sequence[str]) -> BoneMatch:
    source_names = list(dict.fromkeys(str(n) for n in source))
    target_names = list(dict.fromkeys(str(n) for n in target))
    target_set = set(target_names)
    mapping: dict[str, str] = {}
    exact = [name for name in source_names if name in target_set]
    mapping.update({name: name for name in exact})
    remaining_source = [name for name in source_names if name not in mapping]
    used_target = set(exact)
    remaining_target = [name for name in target_names if name not in used_target]
    aliases, ambiguous = [], set()
    # Tier 1 ignores case and separators; tier 2 also zero padding. A key shared by
    # several bones on either side is ambiguous within its tier and never matches.
    for digits in (False, True):
        remaining_source = [name for name in source_names if name not in mapping]
        used_target = set(mapping.values())
        by_key_target: dict[str, list[str]] = {}
        for name in target_names:
            if name not in used_target:
                by_key_target.setdefault(bone_alias_key(name, digits=digits), []).append(name)
        by_key_source: dict[str, list[str]] = {}
        for name in remaining_source:
            by_key_source.setdefault(bone_alias_key(name, digits=digits), []).append(name)
        for key, names in by_key_source.items():
            candidates = by_key_target.get(key, [])
            if len(names) == 1 and len(candidates) == 1:
                mapping[names[0]] = candidates[0]
                aliases.append((names[0], candidates[0]))
                ambiguous.discard(names[0])
            elif candidates:
                ambiguous.update(names)
    ambiguous -= set(mapping)
    matched_target = set(mapping.values())
    return BoneMatch(
        mapping=dict(mapping), exact=tuple(exact), aliases=tuple(aliases), ambiguous=tuple(sorted(ambiguous)),
        source_only=tuple(name for name in source_names if name not in mapping),
        target_only=tuple(name for name in target_names if name not in matched_target),
    )


def fold_to_matched(name: str, parents: Mapping[str, str], mapping: Mapping[str, str]) -> tuple[str | None, int]:
    """The target bone ``name`` follows and how many ancestors it climbed (None when none matches)."""
    current, steps, seen = name, 0, set()
    while current and current not in mapping:
        if current in seen:
            return None, steps
        seen.add(current)
        current = parents.get(current, "")
        steps += 1
    return (mapping[current], steps) if current else (None, steps)


def climb_to_slot(bone: str, target_parents: Mapping[str, str], slot_of: Mapping[str, int]) -> tuple[int | None, str]:
    """The first palette slot naming ``bone`` or one of its target ancestors."""
    current, seen = bone, set()
    while current and current not in slot_of:
        if current in seen:
            return None, ""
        seen.add(current)
        current = target_parents.get(current, "")
    return (slot_of[current], current) if current else (None, "")


@dataclass
class RetargetDiagnostics:
    """The per-bone diagnostic table and refusal reasons of one retarget."""

    rows: dict[str, dict] = field(default_factory=dict)
    refused_parts: dict[str, str] = field(default_factory=dict)
    unresolved_slots: dict[int, str] = field(default_factory=dict)
    #: Slots for bones the target lacks that no vertex uses after the retarget (strict off).
    dormant_slots: dict[int, str] = field(default_factory=dict)
    capped_rows: int = 0
    cloth_rows: int = 0
    changed_rows: int = 0

    def note(self, source: str, target: str | None, how: str, slot_bone: str = "") -> None:
        row = self.rows.setdefault(source, {"source": source, "target": target, "how": how, "slot_bone": slot_bone,
                                            "influences": 0})
        row["influences"] += 1

    @property
    def ok(self) -> bool:
        return not self.refused_parts and not self.unresolved_slots

    def table(self) -> list[dict]:
        return sorted(self.rows.values(), key=lambda row: (row["how"] == "exact", row["source"]))


@dataclass(frozen=True)
class SlotPlan:
    """How each source palette slot's weight moves; None marks a slot the row cannot keep."""

    moves: Mapping[int, int | None]
    unresolved: Mapping[int, str]


def plan_slot_moves(
    palette_names: Sequence[str],
    match: BoneMatch,
    source_parents: Mapping[str, str],
    target_names: Sequence[str],
    target_parents: Mapping[str, str],
    diagnostics: RetargetDiagnostics | None = None,
    valid_slots: frozenset[int] | None = None,
) -> SlotPlan:
    """Each slot's destination slot: a slot whose bone is valid on the target skeleton.

    ``valid_slots`` (from the palette's bone hashes, which the game resolves) is
    the authority when given; otherwise a slot is valid when its name is a
    target bone name.
    """
    target_set = set(target_names)
    valid = {slot: name for slot, name in enumerate(palette_names)
             if name and (slot in valid_slots if valid_slots is not None else name in target_set)}
    slot_of: dict[str, int] = {}
    for slot, name in valid.items():
        slot_of.setdefault(name, slot)
    moves: dict[int, int | None] = {}
    for slot, name in enumerate(palette_names):
        if not name:
            moves[slot] = None
            continue
        if name in match.mapping:
            target, how = match.mapping[name], "exact" if match.mapping[name] == name else "alias"
        else:
            target, steps = fold_to_matched(name, source_parents, match.mapping)
            how = f"folded {steps}" if target else "unmatched"
        destination, slot_bone = (climb_to_slot(target, target_parents, slot_of) if target else (None, ""))
        if destination is not None and slot_bone != target:
            how += " (palette ancestor)"
        moves[slot] = destination
        if diagnostics is not None:
            diagnostics.rows.setdefault(name, {"source": name, "target": target, "how": how,
                                               "slot_bone": slot_bone, "influences": 0})
    unresolved = {slot: name for slot, name in enumerate(palette_names) if name and slot not in valid}
    return SlotPlan(moves, unresolved)


def retarget_row(
    slots: Sequence[int],
    weights: Sequence[float],
    plan: SlotPlan,
    capacity: int,
) -> tuple[tuple[int, ...], tuple[float, ...]] | None:
    """One row through the slot plan, within ``capacity``; None when an influence has nowhere to go."""
    merged: dict[int, float] = {}
    for slot, weight in zip(slots, weights, strict=True):
        if weight <= 0:
            continue
        destination = plan.moves.get(int(slot))
        if destination is None:
            return None
        merged[destination] = merged.get(destination, 0.0) + float(weight)
    if not merged:
        return tuple(slots), tuple(weights)
    ranked = sorted(merged.items(), key=lambda item: (-item[1], item[0]))[:capacity]
    total = sum(weight for _, weight in ranked)
    if total <= 0 or not math.isfinite(total):
        return None
    return tuple(slot for slot, _ in ranked), tuple(weight / total for _, weight in ranked)


@dataclass(frozen=True, slots=True)
class CrossBodySettings:
    """A saved cross-body port: which bodies, which stages and which weight policy."""

    source_rig: str
    target_rig: str
    proportion_warp: bool = True
    surface_warp: bool = True
    retarget: str = "hybrid"
    #: 0..1 share of the target body's chest/hip/torso weights blended in (Hybrid only).
    target_weight_blend: float = 0.0
    strict_palette: bool = True
    source_body: str = ""

    def __post_init__(self):
        for value in (self.source_rig, self.target_rig):
            if not isinstance(value, str) or not value.startswith("character/model/") or ".." in value:
                raise ValueError("Cross-body rigs must be character model folders.")
        if self.source_rig == self.target_rig:
            raise ValueError("A cross-body port needs two different rigs.")
        if self.retarget not in RETARGET_MODES:
            raise ValueError("Weight retargeting must be hybrid or full.")
        if (type(self.target_weight_blend) not in {int, float} or not math.isfinite(self.target_weight_blend)
                or not 0 <= self.target_weight_blend <= 1):
            raise ValueError("The target-body weight blend must be between 0% and 100%.")
        if any(type(v) is not bool for v in (self.proportion_warp, self.surface_warp, self.strict_palette)):
            raise ValueError("Invalid cross-body switches.")
        if not isinstance(self.source_body, str) or len(self.source_body) > 512:
            raise ValueError("Invalid cross-body source body.")

    def to_dict(self) -> dict[str, object]:
        return {"version": CROSS_BODY_VERSION, "source_rig": self.source_rig, "target_rig": self.target_rig,
                "proportion_warp": self.proportion_warp, "surface_warp": self.surface_warp,
                "retarget": self.retarget, "target_weight_blend": float(self.target_weight_blend),
                "strict_palette": self.strict_palette, "source_body": self.source_body}

    @classmethod
    def from_dict(cls, value: object) -> "CrossBodySettings":
        if not isinstance(value, Mapping) or value.get("version") != CROSS_BODY_VERSION:
            raise ValueError("Unsupported cross-body settings version.")
        allowed = {"version", "source_rig", "target_rig", "proportion_warp", "surface_warp", "retarget",
                   "target_weight_blend", "strict_palette", "source_body"}
        if set(value) - allowed:
            raise ValueError("Unknown cross-body settings.")
        return cls(**{key: value[key] for key in allowed - {"version"} if key in value})


__all__ = [
    "BoneMatch", "CLOTH_CAPACITY", "CROSS_BODY_KEY", "CROSS_BODY_VERSION", "CrossBodySettings", "ORDINARY_CAPACITY",
    "RETARGET_MODES", "RetargetDiagnostics", "SlotPlan", "bone_alias_key", "climb_to_slot", "fold_to_matched",
    "match_bone_names", "plan_slot_moves", "retarget_row",
]
