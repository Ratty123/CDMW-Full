"""The ship equipment slots and hull families the DLC's ship parts use.

Census of the installed game (`dlc/dlc_01`, game 1.0.0.3732, read on 2026-11-25):
102 ship equipment rows, all of them only in `iteminfo.dlc_01`, across seven
EquipTypeInfo slots, and seven hull selectors in their worn `_prefabDataList`
entry (`tribe_genders`). A selector is a StringInfo hash of a
`verybigboat_<hull>_none` text; the standard hull's text has no hull word
(`verybigboat_none`).

Hull eligibility lives only in those selectors: the 39 docking lists name sockets
(`ShipCannon_Socket_L_00`), never a hull, and their `_charcaterKey` is 0 on every
shipped entry. These rules are pure; nothing here reads a table.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from cdmw.core.stringinfo_table import stringinfo_key

__all__ = [
    "HULLS",
    "Hull",
    "PIPELINE_RIGGED",
    "PIPELINE_STATIC",
    "SHIP_SLOTS",
    "SHIP_STAT_NAMES",
    "ShipSlot",
    "hull",
    "hull_for_selector",
    "hull_keys",
    "is_ship_slot",
    "slot",
]


@dataclass(frozen=True, slots=True)
class ShipSlot:
    """One EquipTypeInfo slot a ship part fills."""

    name: str
    label: str
    #: Shipped part count on the 2026-11-25 census (documentation, not a rule).
    shipped: int


SHIP_SLOTS: tuple[ShipSlot, ...] = (
    ShipSlot("ShipSail", "Sail", 63),
    ShipSlot("ShipFigurehead", "Figurehead", 13),
    ShipSlot("ShipStern", "Stern decoration", 11),
    ShipSlot("ShipCannon", "Broadside cannons", 7),
    ShipSlot("ShipBowCannon", "Bow cannon", 5),
    ShipSlot("TurtleShipBowCannon", "Turtle ship bow cannon", 2),
    ShipSlot("ShipTeleporter", "Teleporter", 1),
)
_SLOTS = {item.name.casefold(): item for item in SHIP_SLOTS}


@dataclass(frozen=True, slots=True)
class Hull:
    """One hull family: what the user picks and the selector the game reads."""

    key: str
    label: str
    selector_text: str

    @property
    def selector(self) -> int:
        return stringinfo_key(self.selector_text)


HULLS: tuple[Hull, ...] = (
    Hull("small", "Small ship", "verybigboat_small_none"),
    Hull("standard", "Standard ship", "verybigboat_none"),
    Hull("large", "Large ship", "verybigboat_large_none"),
    Hull("verylarge", "Very large ship", "verybigboat_verylarge_none"),
    Hull("galleyship", "Galley", "verybigboat_galleyship_none"),
    Hull("turtleship", "Turtle ship", "verybigboat_turtleship_none"),
    Hull("panokseon", "Panokseon", "verybigboat_panokseon_none"),
)
_HULLS = {item.key: item for item in HULLS}
_BY_SELECTOR = {item.selector: item for item in HULLS}

#: Ship stat names in StatusInfo, in the order the editors show them.
SHIP_STAT_NAMES: tuple[str, ...] = ("MoveSpeedLevel_Ship", "AccLevel_Ship", "RotationLevel_Ship")

#: A part drawn by a rigged `.pac` (sails, bow cloth) or by static `.pam` meshes.
PIPELINE_RIGGED = "rigged"
PIPELINE_STATIC = "static"


def slot(name: object) -> Optional[ShipSlot]:
    return _SLOTS.get(str(name or "").strip().casefold())


def is_ship_slot(name: object) -> bool:
    return slot(name) is not None


def hull(key: object) -> Optional[Hull]:
    return _HULLS.get(str(key or "").strip().casefold())


def hull_for_selector(selector: int) -> Optional[Hull]:
    return _BY_SELECTOR.get(int(selector))


def hull_keys(selectors: Iterable[int]) -> tuple[str, ...]:
    """The hull families a selector list names, in list order; unknown selectors as `#<hash>`."""

    result = []
    for value in selectors:
        found = hull_for_selector(int(value))
        name = found.key if found is not None else f"#{int(value)}"
        if name not in result:
            result.append(name)
    return tuple(result)
