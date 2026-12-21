"""Readable names for game files that have no in-game item name (pure Python)."""

from __future__ import annotations

import re

#: The game's slot codes, in the words an artist uses. Shown through the add-on's translations.
SLOT_LABELS: dict[str, str] = {
    "ub": "Upper Body",
    "lb": "Lower Body",
    "hand": "Gloves",
    "hel": "Helmet",
    "sho": "Shoulders",
    "foot": "Boots",
    "shoes": "Boots",
    "cloak": "Cloak",
    "jacket": "Jacket",
    "vest": "Vest",
    "belt": "Belt",
    "acc": "Accessory",
    "bag": "Bag",
    "earring": "Earring",
    "necklace": "Necklace",
    "ring": "Ring",
    "mask": "Mask",
    "hair": "Hair",
    "beard": "Beard",
    "head": "Head",
    "uw": "Underwear",
    "nude": "Body",
    "shield": "Shield",
    "towershield": "Tower Shield",
    "sword": "Sword",
    "dagger": "Dagger",
    "axe": "Axe",
    "mace": "Mace",
    "hammer": "Hammer",
    "spear": "Spear",
    "pike": "Pike",
    "bow": "Bow",
    "pst": "Pistol",
    "quiver": "Quiver",
}
#: Body codes and the character they belong to.
CHARACTERS: dict[str, str] = {"phm": "Kliff", "phw": "Damiane", "ptm": "Oongka"}
_CODE = re.compile(r"[a-z]{3}|p[a-z]{3}|[a-z]\d{4}")
_SUFFIX = re.compile(r"sub\d+")
#: Codes inside a name that say nothing to an artist: bodies again, and regions.
_NOISE = frozenset({"phm", "phw", "ptm", "ptw", "pdm", "pdw", "pom", "pow", "pgm", "pgw", "so", "no"})
_SIDES = {"l": "L", "r": "R"}


def _tokens(path_or_stem: str) -> list[str]:
    name = str(path_or_stem or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = name.split(".", 1)[0]
    return [token for token in stem.lower().split("_") if token]


def character_of(path_or_stem: str) -> str:
    """The playable character a file was made for, or nothing."""

    return next((CHARACTERS[token] for token in _tokens(path_or_stem) if token in CHARACTERS), "")


def friendly_name(path_or_stem: str, translate=None) -> str:
    """`cd_phm_00_ub_0239_01.pac` reads as "Upper Body 0239-01"; other names keep their own words."""

    say = translate or (lambda text: text)
    tokens = _tokens(path_or_stem)
    if not tokens:
        return ""
    rest = tokens[1:] if tokens[0] == "cd" else list(tokens)
    slots = SLOT_LABELS
    if len(rest) > 1 and _CODE.fullmatch(rest[0]) and rest[0] not in SLOT_LABELS:
        if rest[0][1:].isdigit() and rest[0][0] == "t":
            # Props use the same words for real things: a foot trap is not a pair of boots.
            slots = {}
        rest = rest[1:]
        if len(rest) > 1 and rest[0].isdigit() and len(rest[0]) <= 2:
            rest = rest[1:]
    words: list[str] = []
    numbers: list[str] = []
    for index, token in enumerate(rest):
        if token.isdigit():
            # "ub_00_0239": the short group number in front says nothing on its own.
            following = rest[index + 1] if index + 1 < len(rest) else ""
            if len(token) <= 2 and not numbers and following.isdigit():
                continue
            numbers.append(token)
        elif token in _SIDES and index:
            numbers.append(_SIDES[token])
        elif _SUFFIX.fullmatch(token):
            numbers.append(token)
        elif token in slots:
            words.append(say(slots[token]))
        elif token not in _NOISE:
            words.append(token.capitalize())
    label = " ".join(dict.fromkeys(words))
    return f"{label} {'-'.join(numbers)}".strip() or tokens[-1]


__all__ = ["CHARACTERS", "SLOT_LABELS", "character_of", "friendly_name"]
