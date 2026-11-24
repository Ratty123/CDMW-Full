"""Morph & Refit body hiding: which shipped shrink tag an outfit's components use.

The game hides (shrinks) layers under equipment through ``partshrinkdesc.xml``:
each ``SkinnedMeshComponent`` of an outfit prefab names a ``_shrinkTag``, and
that tag's ``<ShrinkTag>`` rule lists the receiver layers it cuts (``Nude`` is
the skin). Pointing a component at another *shipped* tag changes only the
outfit's ``.prefab``, so it never conflicts with another mod's descriptor. A
custom rule (Advanced) clones a shipped tag and adds or removes receivers; it
ships the shared descriptor and so conflicts with any other mod that ships it.

These are experimental in game. The viewport highlight is an approximate
height band, not the game's shrink geometry.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import re

BODY_HIDING_VERSION = 1
BODY_HIDING_KEY = "body_hiding"
_IDENTIFIER = re.compile(r"[A-Za-z0-9_]{1,64}\Z")

#: Selector groups, in display order. A tag joins the first group whose prefix it starts with.
SHRINK_TAG_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Head", ("Helm", "Mask", "Earring")),
    ("Hair and face", ("Hair", "LongHair", "Beard")),
    ("Upper body", ("Upperbody", "Underwear", "Vest", "Jacket", "Necklace")),
    ("Shoulders and cloak", ("Shoulder", "Cloak")),
    ("Hands", ("Hand", "Fist", "Abyss_Gauntlet")),
    ("Lower body", ("Lowerbody",)),
    ("Feet", ("Foot",)),
)
OTHER_GROUP = "Other"

# Approximate share of a standing body's height each slot covers, for the
# viewport highlight only (feet at 0, crown at 1).
_BANDS = {
    "Head": (0.86, 1.0), "Hair and face": (0.84, 1.0), "Upper body": (0.50, 0.86),
    "Shoulders and cloak": (0.40, 0.86), "Hands": (0.38, 0.62), "Lower body": (0.03, 0.56),
    "Feet": (0.0, 0.10),
}


@dataclass(frozen=True, slots=True)
class ShrinkTagRule:
    """One shipped ``<ShrinkTag>``: its name and the receivers it cuts, in order."""

    name: str
    receivers: tuple[str, ...]
    depth_bias: float | None = None

    @property
    def group(self) -> str:
        return shrink_tag_group(self.name)

    @property
    def hides_skin(self) -> bool:
        return "Nude" in self.receivers


def shrink_tag_group(name: str) -> str:
    for group, prefixes in SHRINK_TAG_GROUPS:
        if any(name == prefix or name.startswith(prefix + "_") for prefix in prefixes):
            return group
    return OTHER_GROUP


def grouped_shrink_tags(rules: Sequence[ShrinkTagRule]) -> tuple[tuple[str, tuple[ShrinkTagRule, ...]], ...]:
    """Rules grouped by slot in display order, names sorted within each group."""
    order = [group for group, _ in SHRINK_TAG_GROUPS] + [OTHER_GROUP]
    buckets: dict[str, list[ShrinkTagRule]] = {}
    for rule in rules:
        buckets.setdefault(rule.group, []).append(rule)
    return tuple((group, tuple(sorted(buckets[group], key=lambda r: r.name.casefold())))
                 for group in order if group in buckets)


def approximate_cover_band(rule: ShrinkTagRule) -> tuple[float, float] | None:
    """Height band (0 feet .. 1 crown) the tag's slot roughly covers; None if it hides no skin."""
    if not rule.hides_skin:
        return None
    return _BANDS.get(rule.group, (0.0, 1.0))


def approximate_covered_vertices(points: Sequence[Sequence[float]], rule: ShrinkTagRule) -> tuple[int, ...]:
    """Body vertices inside the approximate band, for a selection highlight."""
    band = approximate_cover_band(rule)
    if band is None or not points:
        return ()
    heights = [float(point[1]) for point in points]
    low, high = min(heights), max(heights)
    extent = max(high - low, 1e-9)
    return tuple(index for index, y in enumerate(heights) if band[0] <= (y - low) / extent <= band[1])


@dataclass(frozen=True, slots=True)
class BodyHidingChoice:
    """The outfit's body hiding: one shipped tag, or a custom clone of one (Advanced)."""

    tag: str
    custom: bool = False
    add_receivers: tuple[str, ...] = ()
    remove_receivers: tuple[str, ...] = ()

    def __post_init__(self):
        if not isinstance(self.tag, str) or not _IDENTIFIER.fullmatch(self.tag):
            raise ValueError("Choose a shipped shrink tag.")
        if type(self.custom) is not bool:
            raise ValueError("Invalid custom shrink rule switch.")
        for names in (self.add_receivers, self.remove_receivers):
            if (not isinstance(names, tuple) or len(names) > 64
                    or any(not isinstance(n, str) or not _IDENTIFIER.fullmatch(n) for n in names)
                    or len(set(names)) != len(names)):
                raise ValueError("Shrink receivers must be layer names.")
        if set(self.add_receivers) & set(self.remove_receivers):
            raise ValueError("A receiver cannot be both added and removed.")
        if not self.custom and (self.add_receivers or self.remove_receivers):
            raise ValueError("Adding or removing receivers needs a custom rule (Advanced).")
        if self.custom and not (self.add_receivers or self.remove_receivers):
            raise ValueError("A custom rule must add or remove at least one receiver.")

    @property
    def ships_descriptor(self) -> bool:
        return self.custom

    def receivers(self, rule: ShrinkTagRule) -> tuple[str, ...]:
        """The receivers this choice cuts, given the shipped rule it starts from."""
        if rule.name != self.tag:
            raise ValueError("The shrink rule does not match the chosen tag.")
        removed = set(self.remove_receivers)
        kept = [name for name in rule.receivers if name not in removed]
        return tuple(dict.fromkeys([*kept, *self.add_receivers]))

    def to_dict(self) -> dict[str, object]:
        record: dict[str, object] = {"version": BODY_HIDING_VERSION, "tag": self.tag}
        if self.custom:
            record.update(custom=True, add=list(self.add_receivers), remove=list(self.remove_receivers))
        return record

    @classmethod
    def from_dict(cls, value: object) -> "BodyHidingChoice":
        if not isinstance(value, Mapping) or value.get("version") != BODY_HIDING_VERSION:
            raise ValueError("Unsupported body hiding settings version.")
        if set(value) - {"version", "tag", "custom", "add", "remove"}:
            raise ValueError("Unknown body hiding settings.")
        add, remove = value.get("add", []), value.get("remove", [])
        if not isinstance(add, (list, tuple)) or not isinstance(remove, (list, tuple)):
            raise ValueError("Shrink receivers must be layer names.")
        return cls(value.get("tag", ""), bool(value.get("custom", False)), tuple(add), tuple(remove))


CONFLICT_WARNING = (
    "A custom shrink rule ships the game's shared partshrinkdesc.xml. Any other mod that ships that "
    "file replaces this rule, or loses its own; DMM cannot merge them. Prefer a shipped tag."
)


__all__ = [
    "BODY_HIDING_KEY", "BODY_HIDING_VERSION", "BodyHidingChoice", "CONFLICT_WARNING", "OTHER_GROUP",
    "SHRINK_TAG_GROUPS", "ShrinkTagRule", "approximate_cover_band", "approximate_covered_vertices",
    "grouped_shrink_tags", "shrink_tag_group",
]
