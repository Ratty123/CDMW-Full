"""Keys and file names for a cloned ship part and its whole gimmick family.

A ship part binds one to four GimmickInfo rows (a figurehead's index variants, a
cannon and its gun port). A clone owns a new copy of every one of them, so it never
shares a gimmick with the part it came from: one new ItemInfo key and one new
GimmickInfo key per bound gimmick, from Create New Item's range, never a number used
in either table's base or DLC layer or handed to another mod.

Every file a clone owns sits beside the donor's file with the clone's stem appended
to the name (`gimmick_ship_bowdeco_0001_index0002_cdmw1990000.prefab`), so the
family stays recognisable and no shipped path is ever overwritten. Pure rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Iterable, Optional

from cdmw.domain.new_item.allocation import DEFAULT_ITEM_KEY_RANGE

__all__ = [
    "CLONE_NAME_SUFFIX",
    "CloneAllocationError",
    "CloneKeys",
    "allocate_clone_keys",
    "clone_stem",
    "cloned_path",
    "cloned_string_key",
    "same_length_clone_path",
]

CLONE_NAME_SUFFIX = "_CDMW_"


class CloneAllocationError(ValueError):
    """No free key is left, or a preferred key is taken."""


@dataclass(frozen=True, slots=True)
class CloneKeys:
    item: int
    #: One new gimmick key per bound donor gimmick, in the donor family's order.
    gimmicks: tuple[int, ...]

    @property
    def stem(self) -> str:
        return clone_stem(self.item)

    def gimmick_map(self, donor_gimmicks: Iterable[int]) -> dict[int, int]:
        donor = tuple(int(value) for value in donor_gimmicks)
        if len(donor) != len(self.gimmicks):
            raise CloneAllocationError("The clone's gimmick keys do not match the donor family.")
        return dict(zip(donor, self.gimmicks))


def allocate_clone_keys(
    gimmick_count: int,
    *,
    item_keys: Iterable[int],
    gimmick_keys: Iterable[int],
    reserved: Iterable[int] = (),
    preferred: Optional[CloneKeys] = None,
) -> CloneKeys:
    """Free keys for one clone.

    `preferred` (the same clone's keys from an earlier build) is kept while the game's
    tables do not use them, even when `reserved` lists them: CDMW's register of issued
    keys holds the mod's own keys too, and a rebuild must keep them so saves still find
    the part.
    """

    count = int(gimmick_count)
    if count < 1:
        raise CloneAllocationError("A ship part binds at least one gimmick.")
    tables = {int(v) for v in item_keys} | {int(v) for v in gimmick_keys}
    taken = tables | {int(v) for v in reserved}
    if preferred is not None and len(preferred.gimmicks) == count:
        wanted = (preferred.item, *preferred.gimmicks)
        if len(set(wanted)) == len(wanted) and not set(wanted) & tables:
            return preferred
    found = []
    for value in DEFAULT_ITEM_KEY_RANGE:
        if value not in taken:
            found.append(value)
            if len(found) == count + 1:
                return CloneKeys(item=found[0], gimmicks=tuple(found[1:]))
    raise CloneAllocationError("No free item or gimmick key is left in CDMW's range.")


def clone_stem(item_key: int) -> str:
    return f"cdmw{int(item_key)}"


def cloned_path(path: str, item_key: int) -> str:
    """`folder/name.ext` -> `folder/name_cdmw<item>.ext`, keeping a leading slash and case."""

    text = str(path or "").replace("\\", "/")
    lead = "/" if text.startswith("/") else ""
    body = text.lstrip("/")
    pure = PurePosixPath(body)
    if not pure.suffix:
        raise CloneAllocationError(f"{path!r} has no file extension.")
    stem = clone_stem(item_key)
    if pure.stem.lower().endswith("_" + stem):
        return text
    return lead + str(pure.with_name(f"{pure.stem}_{stem}{pure.suffix}"))


def cloned_string_key(donor_string_key: str, item_key: int) -> str:
    """The clone's internal name: the donor's with `_CDMW_<key>` appended."""

    base = str(donor_string_key or "").strip() or "Item_ship_part"
    marker = f"{CLONE_NAME_SUFFIX}{int(item_key)}"
    return base if base.endswith(marker) else base + marker


def same_length_clone_path(path: str, item_key: int, taken) -> str:
    """A free path of the same byte length for a child prefab a clone must own.

    A child prefab is named in its parent's type table, which only takes a name of the
    same length. The last run of four or more digits in the name becomes `9` plus the
    low digits of the clone key (counting up until `taken(path)` is false); a name with
    no such run is refused.
    """

    import re

    text = str(path or "").replace("\\", "/")
    folder, _, name = text.rpartition("/")
    stem, dot, suffix = name.rpartition(".")
    runs = list(re.finditer(r"\d{4,}", stem))
    if not dot or not runs:
        raise CloneAllocationError(f"{name} has no four-digit number to make a same-length copy from.")
    run = runs[-1]
    width = len(run.group(0))
    for offset in range(10 ** (width - 1)):
        number = (int(item_key) + offset) % (10 ** (width - 1))
        digits = "9" + f"{number:0{width - 1}d}"
        if digits == run.group(0):
            continue
        candidate_stem = stem[:run.start()] + digits + stem[run.end():]
        candidate = (folder + "/" if folder else "") + candidate_stem + dot + suffix
        if not taken(candidate):
            return candidate
    raise CloneAllocationError(f"No free same-length name is left for {name}.")
