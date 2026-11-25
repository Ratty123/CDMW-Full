"""How a ship-part mod reaches the game: the one place that decides the table layer.

Every shipped ship part, its gimmick rows and the six ship shops exist only in the
DLC's tables (`iteminfo.dlc_01`, `gimmickinfo.dlc_01`, `storeinfo.dlc_01`; census of
2026-11-25). Older DMM releases ignored a mod's copy of a DLC table, which is why
other CDMW exports fold their rows into the base tables. DMM 5.2.2 (2026-11-23) reads
a mod's `.dlc_01.staticinfobody` copy against the DLC's own copy, record by record,
and DMM routes record edits that name a DLC-only record to the DLC's copy. So ship
parts are written where the game keeps them: their rows, and the new rows of a
clone, go into the DLC layer of each table, and new shop lines go as DMM operations
naming the DLC shop.

That is DMM's documented behaviour, read from its release notes; no ship-part mod
has been mounted or loaded in game. If the route changes, this module changes.
"""

from __future__ import annotations

__all__ = [
    "CDMW_PACKAGE_REFUSAL",
    "EXPERIMENTAL_NOTE",
    "MIN_DMM_VERSION",
    "REQUIRES_DLC",
    "TABLE_LAYER",
    "layer_stem",
    "layer_table_paths",
]

#: The DLC layer ship-part rows are read from and written to.
TABLE_LAYER = "dlc_01"
#: The first DMM release that mounts a mod's copy of a DLC table.
MIN_DMM_VERSION = "5.2.2"
#: Every ship part needs the DLC; DMM skips a mod that says so on a game without it.
REQUIRES_DLC = True
_BIN = "gamedata/binarystaticinfo__/bin/"

CDMW_PACKAGE_REFUSAL = (
    "Ship parts are exported as DMM mod folders only. A ship part changes the DLC's item, gimmick and shop "
    "tables together with its own model files, which a .cdmw item package cannot carry. Choose Export DMM mod."
)
EXPERIMENTAL_NOTE = (
    "Experimental: ship-part mods have not been tested in the game. Mounting, cross-hull scale and clipping, "
    f"sail cloth and new gimmicks are untested. Needs the Charting the Unknown DLC and DMM {MIN_DMM_VERSION} or newer."
)


def layer_stem(stem: str) -> str:
    """`iteminfo` -> `iteminfo.dlc_01`."""

    stem = str(stem or "").strip().lower()
    if not stem:
        raise ValueError("A table stem is needed.")
    return stem if stem.endswith("." + TABLE_LAYER) else f"{stem}.{TABLE_LAYER}"


def layer_table_paths(stem: str) -> tuple[str, str]:
    """The body and header archive paths of a table's ship-part layer."""

    name = layer_stem(stem)
    return f"{_BIN}{name}.staticinfobody", f"{_BIN}{name}.staticinfoheader"
