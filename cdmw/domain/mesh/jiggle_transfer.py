"""Pure rules for Morph & Refit's experimental body-jiggle transfer.

A garment fitted to a body does not share that body's jiggle data: the body PAC
carries a per-vertex value in the low four bits of record byte 38, which the
skinned-mesh setup reads as ``(15 - (value & 15)) / 15``, and its jiggle regions
are weighted to helper bones (``_sub`` and chest helpers on the shipped bodies).
Which of these the game's jiggle actually uses at runtime is not proven here. The transfer projects each garment vertex onto the nearest body vertex
and moves the garment towards the body's values there:

* the byte-38 numerator rises towards the body's, scaled by Strength and a
  distance falloff that reaches zero at the cutoff, so a cloak or pauldron that
  hangs clear of the skin keeps its own (usually zero) jiggle;
* optionally, the garment's weights on the body's jiggle helper bones are
  raised towards the body's shares there (never above them), only for bones
  the garment's PAC palette already names (palettes never grow), within each
  record's capacity.

The transfer never lowers an authored contribution: reducing jiggle is
**Mesh Data > Jiggle**'s job. Settings are source-relative, so Undo and Restore
rebuild from the unedited PAC. None of this proves in-game deformation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import math
import re

JIGGLE_TRANSFER_VERSION = 1
JIGGLE_TRANSFER_KEY = "jiggle_transfer"
REGIONS = ("all", "upper", "lower", "selected")
#: Default cutoff: garment points farther than this from the body surface keep their values.
DEFAULT_MAX_DISTANCE = 0.03
MAX_DISTANCE_LIMIT = 0.5
PAC_JIGGLE_MASK = 0x0F

# Helper bones the shipped bodies weight their jiggle regions to (measured on the
# PHW, PGW, PHM and PTM nude bodies, 2026-11-24): the ``_sub``/``_Sub`` helpers,
# the female chest helpers and the muscle/side helpers. A main chain bone (Chest,
# Thigh) also carries jiggle vertices but is never moved onto: every garment
# already follows it.
_JIGGLE_BONE = re.compile(r"(?:[ _]sub\b|_sub$|chest[ _]side|chest_muscle|clavicle_body[ _]sub|breast|butt)", re.I)


def is_jiggle_helper_bone(name: str) -> bool:
    """Whether ``name`` is a body jiggle helper bone the weight blend may add."""
    return bool(_JIGGLE_BONE.search(str(name or "")))


def jiggle_numerator(value: int) -> int:
    """The byte-38 contribution numerator, 0 (none) to 15 (full)."""
    return PAC_JIGGLE_MASK - (int(value) & PAC_JIGGLE_MASK)


def with_numerator(value: int, numerator: int) -> int:
    """``value`` with its low four bits set for ``numerator``; the high bits stay."""
    numerator = max(0, min(PAC_JIGGLE_MASK, int(numerator)))
    return (int(value) & 0xF0) | (PAC_JIGGLE_MASK - numerator)


def distance_falloff(distance: float, cutoff: float) -> float:
    """1 on the surface, smoothly 0 at ``cutoff`` and beyond."""
    if not math.isfinite(distance) or cutoff <= 0 or distance >= cutoff:
        return 0.0
    t = max(0.0, distance) / cutoff
    return 1.0 - t * t * (3.0 - 2.0 * t)


@dataclass(frozen=True, slots=True)
class JiggleTransferSettings:
    """One transfer recipe; source-relative and versioned for drafts and setups."""

    strength: float = 1.0
    max_distance: float = DEFAULT_MAX_DISTANCE
    region: str = "all"
    #: Garment Part names, used when ``region`` is "selected".
    selected_parts: tuple[str, ...] = ()
    exclude_rigid: bool = True
    blend_bone_weights: bool = True

    def __post_init__(self):
        if type(self.strength) not in {int, float} or not math.isfinite(self.strength) or not 0 <= self.strength <= 1:
            raise ValueError("Jiggle transfer strength must be between 0% and 100%.")
        if (type(self.max_distance) not in {int, float} or not math.isfinite(self.max_distance)
                or not 0 < self.max_distance <= MAX_DISTANCE_LIMIT):
            raise ValueError("Jiggle transfer distance must be above 0 and at most 0.5 m.")
        if self.region not in REGIONS:
            raise ValueError(f"Jiggle transfer region must be one of {', '.join(REGIONS)}.")
        if (not isinstance(self.selected_parts, tuple) or len(self.selected_parts) > 256
                or any(not isinstance(name, str) or not name for name in self.selected_parts)):
            raise ValueError("Invalid jiggle transfer Part selection.")
        if self.region == "selected" and not self.selected_parts:
            raise ValueError("Choose at least one Part for a Selected parts jiggle transfer.")
        if type(self.exclude_rigid) is not bool or type(self.blend_bone_weights) is not bool:
            raise ValueError("Invalid jiggle transfer switches.")

    def to_dict(self) -> dict[str, object]:
        return {"version": JIGGLE_TRANSFER_VERSION, "strength": float(self.strength),
                "max_distance": float(self.max_distance), "region": self.region,
                "selected_parts": list(self.selected_parts), "exclude_rigid": self.exclude_rigid,
                "blend_bone_weights": self.blend_bone_weights}

    @classmethod
    def from_dict(cls, value: object) -> "JiggleTransferSettings":
        if not isinstance(value, Mapping) or value.get("version") != JIGGLE_TRANSFER_VERSION:
            raise ValueError("Unsupported jiggle transfer settings version.")
        allowed = {"version", "strength", "max_distance", "region", "selected_parts", "exclude_rigid",
                   "blend_bone_weights"}
        if set(value) - allowed:
            raise ValueError("Unknown jiggle transfer settings.")
        parts = value.get("selected_parts", [])
        if not isinstance(parts, (list, tuple)):
            raise ValueError("Invalid jiggle transfer Part selection.")
        return cls(strength=value.get("strength", 1.0), max_distance=value.get("max_distance", DEFAULT_MAX_DISTANCE),
                   region=value.get("region", "all"), selected_parts=tuple(parts),
                   exclude_rigid=value.get("exclude_rigid", True),
                   blend_bone_weights=value.get("blend_bone_weights", True))

    def part_included(self, name: str) -> bool:
        if self.region != "selected":
            return True
        wanted = {part.casefold() for part in self.selected_parts}
        return str(name).casefold() in wanted

    def height_included(self, y: float, split_y: float) -> bool:
        if self.region == "upper":
            return y >= split_y
        if self.region == "lower":
            return y < split_y
        return True


def target_numerator(garment: int, body: int, amount: float) -> int:
    """The garment's new numerator: towards the body's, never below its own."""
    if amount <= 0 or body <= garment:
        return garment
    return max(garment, min(PAC_JIGGLE_MASK, math.floor(garment + amount * (body - garment) + 0.5)))


def blend_skin_row(
    slots: Sequence[int],
    weights: Sequence[float],
    targets: Mapping[int, float],
    capacity: int,
) -> tuple[tuple[int, ...], tuple[float, ...]]:
    """Raise each helper slot in ``targets`` (slot -> share) towards its share, never above it.

    A helper already at or above its share keeps its weight, so moving a row
    towards the body never adds a share the row already holds. The room comes
    from the row's other influences, scaled down together; the row is then cut
    to ``capacity`` strongest influences and renormalised. A row needing no raise
    is returned unchanged.
    """
    if capacity < 1:
        raise ValueError("A skin record must hold at least one influence.")
    wanted = {int(slot): float(share) for slot, share in targets.items() if share > 0}
    total_wanted = sum(wanted.values())
    if not math.isfinite(total_wanted) or total_wanted > 1.0 + 1e-9:
        raise ValueError("Jiggle weight shares cannot exceed the whole row.")
    base = sum(float(w) for w in weights)
    row: dict[int, float] = {}
    if base > 0:
        for slot, weight in zip(slots, weights, strict=True):
            row[int(slot)] = row.get(int(slot), 0.0) + float(weight) / base
    raised = {slot: max(row.get(slot, 0.0), share) for slot, share in wanted.items()}
    increase = sum(raised.values()) - sum(row.get(slot, 0.0) for slot in raised)
    # Below half a byte step the stored row would not change.
    if increase <= 0.5 / 255:
        return tuple(slots), tuple(weights)
    others = {slot: weight for slot, weight in row.items() if slot not in raised}
    room = sum(others.values())
    scale = max(0.0, room - increase) / room if room > 0 else 0.0
    merged = {**{slot: weight * scale for slot, weight in others.items()}, **raised}
    ranked = sorted((item for item in merged.items() if item[1] > 0), key=lambda item: (-item[1], item[0]))[:capacity]
    total = sum(weight for _, weight in ranked)
    if total <= 0:
        return tuple(slots), tuple(weights)
    return tuple(slot for slot, _ in ranked), tuple(weight / total for _, weight in ranked)


def quantize_weights(weights: Sequence[float], total: int = 255) -> tuple[int, ...]:
    """Largest-remainder bytes summing to ``total``."""
    values = [max(0.0, float(w)) for w in weights]
    whole = sum(values)
    if whole <= 0:
        raise ValueError("A skin row needs a positive weight.")
    raw = [v / whole * total for v in values]
    result = [math.floor(v) for v in raw]
    order = sorted(range(len(raw)), key=lambda i: (-(raw[i] - result[i]), i))
    for index in order[: total - sum(result)]:
        result[index] += 1
    return tuple(result)


@dataclass
class JiggleTransferPartReport:
    lod: int
    part: str
    vertices: int = 0
    raised: int = 0
    reweighted: int = 0
    beyond_cutoff: int = 0
    rigid: int = 0
    outside_region: int = 0


@dataclass
class JiggleTransferReport:
    """What one transfer changed, for the Experimental readout."""

    parts: list[JiggleTransferPartReport] = field(default_factory=list)
    missing_palette_bones: dict[str, tuple[str, ...]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def raised(self) -> int:
        return sum(row.raised for row in self.parts)

    @property
    def reweighted(self) -> int:
        return sum(row.reweighted for row in self.parts)

    def summary(self) -> str:
        lods = sorted({row.lod for row in self.parts})
        text = (f"Experimental jiggle transfer: {self.raised} vertex jiggle values raised and "
                f"{self.reweighted} skin rows blended across {len(lods)} LOD(s).")
        if self.missing_palette_bones:
            names = sorted({name for values in self.missing_palette_bones.values() for name in values})
            text += f" The garment palette lacks {', '.join(names)}; those weights were not added."
        return text


__all__ = [
    "DEFAULT_MAX_DISTANCE", "JIGGLE_TRANSFER_KEY", "JIGGLE_TRANSFER_VERSION", "JiggleTransferPartReport",
    "JiggleTransferReport", "JiggleTransferSettings", "REGIONS", "blend_skin_row", "distance_falloff",
    "is_jiggle_helper_bone", "jiggle_numerator", "quantize_weights", "target_numerator", "with_numerator",
]
