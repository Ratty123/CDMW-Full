"""Allocation policy for a new item's identity: its key, its model stem, and its
localisation keys. Pure functions over sets the caller already holds; nothing
here reads a table.

Why these shapes:

* Item keys are authored integers with no visible ranges in the shipped table
  (Wolf's Fang is 1001295, a test sword 200997, a legendary 13810). New items go
  to `1990000..1999999` by default: high enough not to meet the shipped ids, low
  enough to stay seven digits, and it is the range the in-game-verified spike used
  (1990001, 1990002). The caller passes every key it can see (ItemInfo, plus the
  tables that refer to items) and gets the lowest free one.
* Stems are the shipped `cd_phm_01_sword_0109` shape. Keeping the length equal to
  the template's is what lets the prefab's `.pac` path be rewritten in place, so
  the default suggestion only replaces the leading digit of the template's last
  four-digit run with 9 (`cd_phm_01_sword_9109`) and counts up from there.
* Localisation keys are the decimal text of a u64 the game computes from the row:
  `(item key << 32) | 0x70` for the name and `| 0x71` for the description, on all
  6,573 shipped ItemInfo rows (Wolf's Fang, 1001295, is `4300529278648432` /
  `..433`; the paloc tables are sorted by that number). An invented key that only
  looks like one is carried in the row but never found: the 2026-08-17 spike and
  the first phase 6 checks shipped `43005292` + id + `1`/`2` and had blank names.
"""

from __future__ import annotations

import re
from typing import Iterable, Mapping, Optional, Tuple

DEFAULT_ITEM_KEY_RANGE = range(1_990_000, 2_000_000)
#: First key of the per-item record blocks (drop sets, enhancement transitions).
OWNED_RECORD_BLOCK_BASE = 100_000_000
OWNED_RECORD_BLOCK_SIZE = 100
NAME_KEY_TAG = 0x70
DESCRIPTION_KEY_TAG = 0x71
_DIGIT_RUN = re.compile(r"\d{4,}")


class AllocationError(ValueError):
    """Raised when no free identity value exists under the policy."""


def allocate_item_key(
    used: Iterable[int],
    *,
    preferred: Optional[int] = None,
    key_range: range = DEFAULT_ITEM_KEY_RANGE,
) -> int:
    """The preferred key when it is free, else the lowest free key in `key_range`."""

    taken = {int(value) for value in used}
    if preferred is not None:
        candidate = int(preferred)
        if candidate <= 0 or candidate > 0xFFFFFFFF:
            raise AllocationError("item keys are positive 32-bit integers")
        if candidate in taken:
            raise AllocationError(f"item key {candidate} is already used")
        return candidate
    for candidate in key_range:
        if candidate not in taken:
            return candidate
    raise AllocationError(f"no free item key in {key_range.start}..{key_range.stop - 1}")


def owned_record_block(item_key: int) -> range:
    """The record keys a new item takes first in tables it adds rows to (DropSetInfo,
    MultiChangeInfo).

    Every mod built separately used to start at the same lowest free key, so two items
    built into different mods each created, say, DropSetInfo 1990000 with different
    contents, and DMM mounted only one of the mods. A block that follows from the item's
    own key differs for every item, whichever install or session built it. Shipped keys
    stay far below it (DropSetInfo tops out near 20,250,408; MultiChangeInfo near
    1,018,450) and the keys are u32: the slot is the item key modulo 10,000,000, so the
    highest block ends at 1,099,999,999.
    """

    slot = int(item_key) % 10_000_000
    start = OWNED_RECORD_BLOCK_BASE + slot * OWNED_RECORD_BLOCK_SIZE
    return range(start, start + OWNED_RECORD_BLOCK_SIZE)


def allocate_owned_record_keys(used: Iterable[int], count: int, item_key: int, *,
                               fallback: range = DEFAULT_ITEM_KEY_RANGE) -> Tuple[int, ...]:
    """`count` free keys from the item's own block, then from `fallback` if it is full."""

    taken = {int(value) for value in used}
    out = []
    for candidate in (*owned_record_block(item_key), *fallback):
        if len(out) == int(count):
            break
        if candidate not in taken:
            out.append(candidate)
            taken.add(candidate)
    if len(out) != int(count):
        raise AllocationError(f"no {count} free record keys for item {item_key}")
    return tuple(out)


def _stem_taken(stem: str, taken: Iterable[str]) -> bool:
    """A stem is taken by an equal name, a `<stem>_...` variant, or a `..._<stem>` name
    such as the icon string `ItemIcon_Prefab_<stem>` (compared case-insensitively:
    an item that generated only an icon under a stem still owns that stem)."""

    lower = stem.lower()
    for existing in taken:
        if existing == stem or existing.startswith(stem + "_"):
            return True
        folded = existing.lower()
        if folded == lower or folded.startswith(lower + "_") or folded.endswith("_" + lower):
            return True
    return False


def suggest_stem(
    template_stem: str,
    taken: Iterable[str],
    *,
    replacement_digit: str = "9",
) -> str:
    """A free stem of the template's length: its last four-digit-or-longer run with
    the leading digit swapped for `replacement_digit`, counting up while taken and
    then from the bottom of that digit's range (the DLC ship parts all share the
    dummy stem `cd_t9999_empty`, which has nothing above it).

    `taken` should hold every stem the archives know (part-prefab stems, StringInfo
    texts, model family stems); a stem is taken when it, any `<stem>_...` variant
    or any `..._<stem>` name (an icon string) is present.
    """

    stem = str(template_stem or "")
    runs = list(_DIGIT_RUN.finditer(stem))
    if not runs:
        raise AllocationError(f"template stem {stem!r} has no digit run to vary")
    if len(replacement_digit) != 1 or not replacement_digit.isdigit():
        raise AllocationError("replacement digit must be one digit")
    run = runs[-1]
    width = run.end() - run.start()
    head, tail = stem[: run.start()], stem[run.end() :]
    taken_list = list(taken)
    start = int(replacement_digit + run.group()[1:])
    bottom = int(replacement_digit + "0" * (width - 1))
    for number in (*range(start, 10**width), *range(bottom, start)):
        candidate = f"{head}{number:0{width}d}{tail}"
        if candidate != stem and not _stem_taken(candidate, taken_list):
            return candidate
    raise AllocationError(f"no free stem of the shape {head}{replacement_digit}...{tail}")


def derive_family_stems(template_stem: str, new_stem: str, owned_stems: Iterable[str]) -> Mapping[str, str]:
    """old part stem -> new part stem, for every stem of the template's model family.

    Owned stems are the template's `<template_stem>_r`, `_l`, `_in`, ... prefabs;
    borrowed stems (another family's sheath) must not be passed, and are refused
    because they do not start with the template stem.
    """

    template = str(template_stem or "")
    replacement = str(new_stem or "")
    if not template or not replacement:
        raise AllocationError("both the template stem and the new stem are needed")
    if template == replacement:
        raise AllocationError("the new stem equals the template stem")
    mapping: dict[str, str] = {}
    for stem in owned_stems:
        if stem != template and not stem.startswith(template + "_"):
            raise AllocationError(f"{stem} is not part of the {template} family")
        mapping[stem] = replacement + stem[len(template) :]
    return mapping


def localization_keys(item_key: int) -> Tuple[str, str]:
    """(name key, description key) for an item key, the way the game derives them."""

    key = int(item_key)
    if key <= 0:
        raise AllocationError("item keys are positive")
    if key > 0xFFFFFFFF:
        raise AllocationError("item keys fit a u32")
    return str((key << 32) | NAME_KEY_TAG), str((key << 32) | DESCRIPTION_KEY_TAG)


def is_conventional_localization_key(item_key: int, key: str, *, description: bool = False) -> bool:
    """True when `key` is the one the game would compute for `item_key`."""

    try:
        name_key, desc_key = localization_keys(item_key)
    except AllocationError:
        return False
    return str(key) == (desc_key if description else name_key)


__all__ = [
    "AllocationError",
    "DEFAULT_ITEM_KEY_RANGE",
    "OWNED_RECORD_BLOCK_BASE",
    "OWNED_RECORD_BLOCK_SIZE",
    "allocate_owned_record_keys",
    "owned_record_block",
    "DESCRIPTION_KEY_TAG",
    "NAME_KEY_TAG",
    "allocate_item_key",
    "derive_family_stems",
    "is_conventional_localization_key",
    "localization_keys",
    "suggest_stem",
]
