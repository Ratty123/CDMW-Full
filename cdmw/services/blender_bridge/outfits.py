"""Whole outfits and single items by their in-game name, for the list Blender browses.

The game has no record of an outfit: "Solas Plate Helm" and "Solas Plate Gloves" are two items
that share the internal name `Solas_PlateArmor` and a word of their own in their display name.
Items that agree on both are one outfit here.
"""

from __future__ import annotations

import re
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from types import SimpleNamespace
from typing import Any

from cdmw.domain.archives.item_sets import prefab_group, worn_set_members

PATH_PREFIX = "outfit:"
EXTENSION = ".outfit"
MAX_ITEMS = 12

#: Item slot in the game data -> the slot code the add-on has a translated word for.
_SLOTS = {"Helm": "hel", "Mask": "mask", "Upperbody": "ub", "Cloak": "cloak", "Hand": "hand", "Gauntlet": "hand",
          "Foot": "foot"}
_SLOT_ORDER = ("hel", "mask", "ub", "cloak", "hand", "foot")
_SLOT_WORDS = frozenset((
    "armor", "attire", "body", "boot", "boots", "bracers", "cap", "cape", "cloak", "coat", "crown", "gauntlet",
    "gauntlets", "glove", "gloves", "hat", "headgear", "helm", "helmet", "hood", "mask", "pants", "shoes", "wristband",
))
_MATERIAL_WORDS = frozenset(("chain", "chainmail", "cloth", "fabric", "leahter", "leather", "mail", "plate",
                             "platearmor"))
_NUMERAL = re.compile(r"[IVX]+")
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)
#: Oongka shares Kliff's skeleton and wears what was made for Kliff, except for a few pieces of his own.
_WEARS_TOO = {"om": "hm"}
#: A word used by the items of more families than this says nothing about one outfit.
_MAX_FAMILIES_PER_WORD = 25


@dataclass(frozen=True, slots=True)
class WornItem:
    item_id: int
    internal_name: str
    name: str
    slot: str
    #: Lower-case words of its name in every language.
    words: frozenset[str]
    prefab_stems: tuple[str, ...]
    model_files: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Outfit:
    name: str
    items: tuple[WornItem, ...]
    haystack: str = field(default="", compare=False)

    @property
    def path(self) -> str:
        return PATH_PREFIX + "+".join(str(item.item_id) for item in self.items)

    def row(self) -> dict[str, Any]:
        """The outfit as one line of the browse list."""

        return {
            "path": self.path, "name": "", "stem": self.path, "display_name": self.name, "ext": EXTENSION,
            "category": "Outfit", "size": 0, "slots": [item.slot for item in self.items],
        }


# -- reading the item list ---------------------------------------------------------

def _name_words(text: str) -> list[str]:
    folded = str(text or "").replace("’", "'").casefold()
    return _WORD.findall(re.sub(r"'s\b", "", folded))


def _internal_words(name: str) -> list[str]:
    return [word for word in re.split(r"[_\s]+", str(name or "")) if word]


def parse_worn_items(rows: Iterable[Any]) -> tuple[WornItem, ...]:
    """Every item a character wears that has a model of its own, from the item catalogue's rows."""

    items = []
    for row in rows:
        if not isinstance(row, Mapping) or row.get("test_memo"):
            continue
        slot = _SLOTS.get(str(row.get("equip_type") or ""))
        name = " ".join(str(row.get("display_name") or "").split())
        models = tuple(str(pac).lower() for pac in row.get("pac_files") or () if "dropitem" not in str(pac).lower())
        if slot is None or not name or not models:
            continue
        stems = tuple(dict.fromkeys(str(stem).lower() for stem in row.get("model_stems") or ()
                                    if "dropitem" not in str(stem).lower()))
        words = frozenset(word for text in (name, *(row.get("localized_names") or ())) for word in _name_words(text))
        items.append(WornItem(int(row.get("item_id") or 0), str(row.get("internal_name") or ""), name, slot, words,
                              stems, models))
    return tuple(items)


def _family(item: WornItem) -> tuple[str, ...]:
    """The internal name without what the piece is and what it is made of."""

    return tuple(word for word in map(str.lower, _internal_words(item.internal_name))
                 if word not in _SLOT_WORDS and word not in _MATERIAL_WORDS)


def _one_per_slot(items: Sequence[WornItem]) -> list[list[WornItem]]:
    """The items as they can be worn together: all at once, else split by material."""

    def unique(group: Sequence[WornItem]) -> bool:
        return len({item.slot for item in group}) == len(group)

    if unique(items):
        return [list(items)]
    by_material: dict[tuple[str, ...], list[WornItem]] = defaultdict(list)
    for item in items:
        by_material[tuple(word for word in map(str.lower, _internal_words(item.internal_name))
                          if word in _MATERIAL_WORDS)].append(item)
    return [group for group in by_material.values() if unique(group)]


def _named_alike(items: Sequence[WornItem], common: frozenset[str]) -> list[WornItem]:
    """The largest group of items whose names share a word that is their own."""

    counts = Counter(word for item in items for word in item.words - common)
    if not counts:
        return []
    word, count = max(counts.items(), key=lambda row: (row[1], len(row[0]), row[0]))
    return [item for item in items if word in item.words] if count > 1 else []


def _outfit_name(items: Sequence[WornItem]) -> str:
    """What the names have in common: "Solas Plate Helm" and "Solas Plate Gloves" are "Solas Plate"."""

    shared = set.intersection(*(set(_name_words(item.name)) for item in items)) - _SLOT_WORDS
    kept = [word for word in items[0].name.split() if set(_name_words(word)) & shared]
    return " ".join(kept) or " ".join(word.capitalize() for word in _family(items[0]))


def _haystack(items: Sequence[WornItem]) -> str:
    return " ".join((*(item.name for item in items), *(item.internal_name.replace("_", " ") for item in items),
                     *sorted(set().union(*(item.words for item in items))))).casefold()


def group_outfits(items: Sequence[WornItem]) -> tuple[Outfit, ...]:
    """Outfits of two or more items first, then every item on its own."""

    families: dict[tuple[str, ...], list[WornItem]] = defaultdict(list)
    for item in items:
        families[_family(item)].append(item)
    spread = Counter(word for members in families.values() for word in set().union(*(i.words for i in members)))
    common = frozenset(word for word, count in spread.items() if count > _MAX_FAMILIES_PER_WORD) \
        | _SLOT_WORDS | _MATERIAL_WORDS
    found: list[tuple[str, str, list[WornItem]]] = []
    for family, members in families.items():
        for group in _one_per_slot(members) if family else ():
            alike = _named_alike(group, common)
            if len(alike) > 1:
                alike.sort(key=lambda item: _SLOT_ORDER.index(item.slot))
                numeral = next((word for word in reversed(_internal_words(alike[0].internal_name))
                                if _NUMERAL.fullmatch(word)), "")
                found.append((_outfit_name(alike), numeral, alike))
    taken = Counter(name for name, _numeral, _items in found)
    seen: Counter[str] = Counter()
    sets = []
    for name, numeral, group in found:
        label = f"{name} {numeral}" if numeral and taken[name] > 1 else name
        seen[label] += 1
        sets.append(Outfit(f"{label} ({seen[label]})" if seen[label] > 1 else label, tuple(group), _haystack(group)))
    singles = [Outfit(item.name, (item,), _haystack((item,))) for item in items]
    return (*sorted(sets, key=lambda outfit: outfit.name.casefold()),
            *sorted(singles, key=lambda outfit: outfit.name.casefold()))


# -- the models of an outfit ---------------------------------------------------------

def _path_of(entry: Any) -> str:
    return str(getattr(entry, "path", "") or "").replace("\\", "/").strip("/").lower()


def _prefab_models(data: bytes) -> tuple[str, ...]:
    from cdmw.core.prefab_binary import decode_prefab_binary

    texts = (item.text.replace("\\", "/").strip("/ ").lower() for item in decode_prefab_binary(data).resource_strings())
    return tuple(dict.fromkeys(text for text in texts if text.endswith(".pac")))


class OutfitCatalog:
    """Outfits from the item catalogue, with their models looked up in the loaded archives."""

    def __init__(self, bodies, items: Callable[[], tuple[WornItem, ...]]) -> None:
        """`items` returns the worn items; the same tuple again means nothing changed."""

        self.bodies = bodies
        self._items = items
        self._lock = threading.Lock()
        self._source: tuple[WornItem, ...] | None = None
        self._outfits: tuple[Outfit, ...] = ()

    def outfits(self) -> tuple[Outfit, ...]:
        items = self._items()
        with self._lock:
            if items is self._source:
                return self._outfits
        outfits = group_outfits(items)
        with self._lock:
            self._source, self._outfits = items, outfits
        return outfits

    def search(self, query: str = "", *, limit: int = 80) -> dict[str, Any]:
        outfits = self.outfits()
        words = str(query or "").casefold().split()
        matches = [outfit for outfit in outfits if all(word in outfit.haystack for word in words)]
        if words:
            # Outfits stay in front; a name that says it itself comes before one found by a piece.
            def rank(outfit: Outfit) -> tuple[bool, bool, bool]:
                pieces = " ".join(item.name for item in outfit.items).casefold()
                return (len(outfit.items) == 1, not all(word in outfit.name.casefold() for word in words),
                        not all(word in pieces for word in words))

            matches.sort(key=rank)
        error = "" if outfits else ("CDMW has no item names yet. Open Item Finder in CDMW once, then search again.")
        return {"kind": "outfit", "category": "sets", "query": str(query or ""), "ext": "all", "total": len(matches),
                "results": [outfit.row() for outfit in matches[:max(1, min(int(limit or 80), 200))]], "error": error}

    def find(self, path: str) -> Outfit | None:
        ids = str(path or "").removeprefix(PATH_PREFIX).split("+")
        by_id = {str(outfit.items[0].item_id): outfit.items[0] for outfit in self.outfits() if len(outfit.items) == 1}
        items = tuple(by_id[item_id] for item_id in ids[:MAX_ITEMS] if item_id in by_id)
        if not items or len(items) != len(ids):
            return None
        return Outfit(_outfit_name(items) if len(items) > 1 else items[0].name, items)

    def models(self, path: str, *, body: str = "") -> tuple[Outfit, list[tuple[str, WornItem]]]:
        """The outfit at `path`, with the archive path and the item of every model one character wears of it.

        `body` is a body code such as `phm`; without one, the body most of the items were made for.
        """

        outfit = self.find(path)
        if outfit is None:
            raise ValueError("This outfit is no longer in CDMW's item list. Search for it again.")
        index = self.bodies.index()
        if index is None:
            raise ValueError("Load the game archives in CDMW first.")
        prefabs = {item.item_id: self._prefabs(index, item) for item in outfit.items}
        wanted = self._wearer(prefabs.values(), body)
        preferred = {_WEARS_TOO.get(wanted): 1, wanted: 0}
        found: dict[str, WornItem] = {}
        for item in outfit.items:
            own = sorted(prefabs[item.item_id], key=lambda row: preferred.get(prefab_group(row[0])[1], 2))
            for model in self._worn(index, item, own):
                found.setdefault(model, item)
        if not found:
            raise ValueError(f"The models of {outfit.name} are not in the loaded archives.")
        return outfit, list(found.items())

    @staticmethod
    def _wearer(prefabs: Iterable[Sequence[tuple[str, tuple[str, ...]]]], body: str) -> str:
        offered = Counter(group for rows in prefabs for group in dict.fromkeys(prefab_group(path)[1] for path, _ in rows))
        asked = str(body or "").lower()[1:]
        if asked in offered or not offered or _WEARS_TOO.get(asked) in offered:
            return asked
        order = {"hm": 0, "hw": 1, "tm": 2}
        return min(offered, key=lambda group: (-offered[group], order.get(group, 3)))

    def _named(self, index: Any, name: str) -> list[Any]:
        by_name = getattr(index, "by_basename", None)
        if by_name is not None:
            return list(by_name.get(name) or ())
        return [rows[0] for path, rows in getattr(index, "by_path", {}).items() if rows and path.endswith("/" + name)]

    def _prefabs(self, index: Any, item: WornItem) -> list[tuple[str, tuple[str, ...]]]:
        """The item's own prefabs, each with the models it lists."""

        found = []
        for stem in item.prefab_stems:
            for entry in self._named(index, f"{stem}.prefab")[:1]:
                try:
                    models = _prefab_models(self.bodies.read(entry))
                except (OSError, ValueError):
                    continue
                if models:
                    found.append((_path_of(entry), models))
        return found

    def _worn(self, index: Any, item: WornItem, prefabs: Sequence[tuple[str, tuple[str, ...]]]) -> list[str]:
        paths = dict.fromkeys(path for _prefab, models in prefabs for path in models if "dropitem" not in path)
        names = {PurePosixPath(path).name for path in paths}
        for name in item.model_files:
            if name not in names:
                paths.update(dict.fromkeys(_path_of(entry) for entry in self._named(index, name)[:1]))
        entries = [entry for entry in map(self.bodies.entry, paths) if entry is not None]
        rows = tuple(
            SimpleNamespace(entry_id=number, path=_path_of(entry), extension=PurePosixPath(_path_of(entry)).suffix,
                            original_size=int(getattr(entry, "size", 0) or getattr(entry, "orig_size", 0) or 0))
            for number, entry in enumerate(entries))
        return [row.path for row in worn_set_members(rows, prefabs)]


__all__ = ["EXTENSION", "Outfit", "OutfitCatalog", "PATH_PREFIX", "WornItem", "group_outfits", "parse_worn_items"]
