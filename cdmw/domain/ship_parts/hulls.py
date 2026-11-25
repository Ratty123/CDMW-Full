"""Experimental cross-hull unlock: let a part fit another hull, copying a shipped donor.

A part fits a hull when its worn prefab entry lists the hull's selector, and it docks
at the sockets its docking data names. Hulls do not share every socket (the five-hull
broadside cannons dock at 30 sockets, the turtle ship and panokseon cannon at 20), so
adding a hull adds its selector and every socket a shipped part of the same slot that
fits that hull docks at and this part does not. Nothing is invented: with no shipped
donor for `(slot, hull)` the unlock is refused.

A part with one docking record (`_dockingChildData`, every sail) can dock at one
socket only, so a donor that docks elsewhere is refused too. Whether the copied
layout fits the other hull's scale is untested in game. Pure rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from cdmw.domain.ship_parts.catalog import hull

__all__ = [
    "DOCKING_LIST",
    "DOCKING_NONE",
    "DOCKING_SINGLE",
    "HullUnlock",
    "HullUnlockRefused",
    "PartFacts",
    "hull_support",
    "plan_hull_unlock",
]

DOCKING_SINGLE = "single"
DOCKING_LIST = "list"
DOCKING_NONE = "none"


class HullUnlockRefused(ValueError):
    """The unlock cannot be backed by a shipped part; the message says why."""


@dataclass(frozen=True, slots=True)
class PartFacts:
    """What the hull rules need to know about one shipped part."""

    item_key: int
    slot: str
    hulls: tuple[str, ...]
    sockets: tuple[str, ...]
    docking: str = DOCKING_LIST


@dataclass(frozen=True, slots=True)
class HullUnlock:
    """What adding hulls changes: selectors to add, and sockets to copy from which donor."""

    added: tuple[str, ...]
    donors: Mapping[str, int]
    #: (donor item key, parent socket name), in the order to append.
    sockets: tuple[tuple[int, str], ...]

    @property
    def is_empty(self) -> bool:
        return not self.added


def hull_support(parts: Iterable[PartFacts]) -> dict[tuple[str, str], tuple[int, ...]]:
    """`(slot, hull) -> shipped item keys`, lowest key first."""

    found: dict[tuple[str, str], list[int]] = {}
    for part in parts:
        for name in part.hulls:
            found.setdefault((part.slot.casefold(), name), []).append(int(part.item_key))
    return {key: tuple(sorted(values)) for key, values in found.items()}


def plan_hull_unlock(part: PartFacts, add: Sequence[str], parts: Sequence[PartFacts]) -> HullUnlock:
    support = hull_support(parts)
    facts = {value.item_key: value for value in parts}
    added, donors, sockets = [], {}, []
    have = set(part.sockets)
    for value in add:
        found = hull(value)
        if found is None:
            raise HullUnlockRefused(f"Unknown hull {value!r}.")
        if found.key in part.hulls or found.key in added:
            continue
        candidates = [key for key in support.get((part.slot.casefold(), found.key), ()) if key != part.item_key]
        if not candidates:
            raise HullUnlockRefused(
                f"No shipped {part.slot} part fits the {found.label.lower()}, so there is no proven docking layout "
                "to copy. Choose another hull.")
        donor = facts[candidates[0]]
        if part.docking == DOCKING_SINGLE or donor.docking == DOCKING_SINGLE:
            if part.docking != donor.docking or set(donor.sockets) != set(part.sockets):
                raise HullUnlockRefused(
                    f"{part.slot} parts dock at one socket, and the shipped part for the {found.label.lower()} "
                    f"({donor.item_key}) docks at {', '.join(donor.sockets) or 'none'} instead of "
                    f"{', '.join(part.sockets) or 'none'}.")
        elif part.docking == DOCKING_NONE:
            raise HullUnlockRefused(f"Item {part.item_key} has no docking data to extend.")
        else:
            for socket in donor.sockets:
                if socket not in have:
                    have.add(socket)
                    sockets.append((donor.item_key, socket))
        added.append(found.key)
        donors[found.key] = donor.item_key
    return HullUnlock(tuple(added), dict(donors), tuple(sockets))
