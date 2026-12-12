"""DLC ship parts (#8a): the read-only catalogue, `ship_recipe` planning and the DMM mod.

* :func:`load_ship_catalog` walks every ship-slot ItemInfo row through its gimmicks to
  its prefab tree (:mod:`cdmw.core.ship_gimmick_graph`). It only reads.
* :func:`plan_ship_mod` turns a :class:`~cdmw.domain.ship_parts.recipe.ShipRecipe` into
  changed archive files, new files and DMM operations against the game it reads.
  Overrides edit the shipped part's own rows and files. A clone gets new ItemInfo and
  GimmickInfo keys for its whole gimmick family, its own root prefabs, and its own
  copy of every file an edit touches; untouched meshes and child prefabs stay shared.
* :func:`export_ship_mod` writes a DMM mod folder, read back before it is swapped in.
  A `.cdmw` item package is refused (:data:`~cdmw.domain.ship_parts.delivery.CDMW_PACKAGE_REFUSAL`).

Where rows go is :mod:`cdmw.domain.ship_parts.delivery`'s decision. Nothing here writes
into the game folder or DMM's folder, and none of it has been loaded by the game.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from cdmw.core.ship_gimmick_graph import (
    DOCK_LIST_FIELD,
    ShipGraphError,
    ShipPartGraph,
    append_docking_elements,
    docking_bindings,
    docking_element,
    hull_selectors,
    new_walker,
    pac_companions,
    resolve_ship_part,
    set_hull_selectors,
)
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.ship_parts import delivery
from cdmw.domain.ship_parts.allocation import (
    CloneAllocationError,
    CloneKeys,
    allocate_clone_keys,
    cloned_path,
    cloned_string_key,
    same_length_clone_path,
)
from cdmw.domain.ship_parts.catalog import SHIP_SLOTS, hull, hull_keys, is_ship_slot
from cdmw.domain.ship_parts.hulls import HullUnlockRefused, PartFacts, plan_hull_unlock
from cdmw.domain.ship_parts.recipe import (
    KIND_TEXTURE,
    MaterialEdit,
    MeshSwap,
    RecipeError,
    ShipPartClone,
    ShipPartEdit,
    ShipRecipe,
    recipe_from_data,
)

__all__ = [
    "GENERATOR",
    "MOD_KIND",
    "ShipCatalog",
    "ShipExportResult",
    "ShipModPlan",
    "ShipPart",
    "ShipPartsError",
    "ShipPartsSource",
    "ShipShop",
    "clone_payload",
    "export_ship_mod",
    "is_ship_mod",
    "load_ship_catalog",
    "load_ship_draft",
    "open_ship_catalog",
    "plan_ship_mod",
    "read_ship_mod",
    "refuse_item_package",
    "save_ship_draft",
]

GENERATOR = "Crimson Desert Mod Workbench - ship parts"
MOD_KIND = "ship_parts_mod"
MANIFEST_KEY = "ship_recipe"
DMM_ARCHIVE_GROUP = "0036"
DRAFT_FORMAT = "cdmw-ship-parts-draft"
_BIN = "gamedata/binarystaticinfo__/bin/"


class ShipPartsError(ValueError):
    """A ship-part operation that cannot be done; the message is for the user."""


def refuse_item_package() -> None:
    """Ship parts never become `.cdmw` item packages."""

    raise ShipPartsError(delivery.CDMW_PACKAGE_REFUSAL)


def _normal(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().strip("/").lower()


# ----------------------------------------------------------------------------- reading


@dataclass
class ShipPartsSource:
    """What ship-part planning reads: the game's entries, with a mod folder's files over them.

    `tables` maps a table stem (`iteminfo`, `iteminfo.dlc_01`) to its body and header
    paths; `item_paloc` a language code to its base `item.paloc`.
    """

    entry_of: Callable[[str], Optional[object]]
    read_game: Callable[[str], bytes]
    tables: Mapping[str, Tuple[str, str]]
    strings: Mapping[int, str] = field(default_factory=dict)
    status_names: Mapping[int, str] = field(default_factory=dict)
    equip_type_names: Mapping[int, str] = field(default_factory=dict)
    display_names: Mapping[int, str] = field(default_factory=dict)
    string_display_names: Mapping[str, str] = field(default_factory=dict)
    item_paloc: Mapping[str, str] = field(default_factory=dict)
    gimmick_paloc: Mapping[str, str] = field(default_factory=dict)
    overlay: Mapping[str, Callable[[], bytes]] = field(default_factory=dict)
    _cache: Dict[str, bytes] = field(default_factory=dict, repr=False)
    _rows: Dict[str, Dict[int, bytes]] = field(default_factory=dict, repr=False)
    _meta: Dict[str, Tuple[Optional[str], Dict[int, str], int]] = field(default_factory=dict, repr=False)

    @classmethod
    def from_snapshot(cls, snapshot, overlay: Optional[Mapping[str, Callable[[], bytes]]] = None) -> "ShipPartsSource":
        sources = getattr(snapshot, "sources", None)
        if sources is None:
            raise ShipPartsError("The game tables have not been read yet. Read the archives first.")
        tables = {stem: (pair[0].path, pair[1].path) for stem, pair in sources.tables.items()}
        getter = getattr(snapshot, "item_display_names", None)
        names = dict(getter()) if callable(getter) else {}
        palocs = {language: entry.path for language, entry in (getattr(snapshot, "paloc_entries", {}) or {}).items()}
        gimmick_palocs = {}
        for language, item_path in palocs.items():
            gp = str(PurePosixPath(item_path).with_name("gimmick.paloc"))
            if snapshot.has_entry(gp):
                gimmick_palocs[language] = gp
        return cls(
            entry_of=lambda path: snapshot.entries.get(_normal(path)),
            read_game=snapshot.payload,
            tables=tables,
            strings=dict(getattr(snapshot, "stringinfo_texts", {}) or {}),
            status_names=dict(getattr(snapshot, "status_names", {}) or {}),
            equip_type_names=dict(getattr(snapshot, "equip_type_names", {}) or {}),
            display_names=names,
            item_paloc=palocs,
            gimmick_paloc=gimmick_palocs,
            overlay=dict(overlay or {}),
        )

    @classmethod
    def from_entries(cls, entries: Iterable[object], read_entry: Callable[[object], bytes], *,
                     overlay: Optional[Mapping[str, Callable[[], bytes]]] = None) -> "ShipPartsSource":
        """A source over a game folder's archive entries (a DLC copy wins over the base file)."""

        from cdmw.core.iteminfo_row import parse_status_names
        from cdmw.domain.archives.filters import archive_entry_dlc_layer
        from cdmw.services.new_item_snapshot import TablePair, _parse_names_by_key

        by_path: Dict[str, object] = {}
        for entry in entries:
            path = _normal(getattr(entry, "path", ""))
            old = by_path.get(path)
            if old is None or archive_entry_dlc_layer(entry) > archive_entry_dlc_layer(old):
                by_path[path] = entry
        cache: Dict[str, bytes] = {}

        def read(path: str) -> bytes:
            if path not in cache:
                cache[path] = bytes(read_entry(by_path[path]))
            return cache[path]

        tables = {path[len(_BIN):-len(".staticinfobody")]: (path, path[:-len("staticinfobody")] + "staticinfoheader")
                  for path in by_path if path.startswith(_BIN) and path.endswith(".staticinfobody")}

        def pair(stem: str):
            paths = tables.get(stem)
            if paths is None or paths[1] not in by_path:
                raise ShipPartsError(f"The game has no {stem} table. Check the game folder.")
            return read(paths[0]), read(paths[1])

        def _layer_stems(stem: str) -> list[str]:
            matched = [s for s in tables if s == stem or s.startswith(stem + ".")]
            if not matched:
                pair(stem)
            return sorted(matched, key=lambda s: (s != stem, s))

        equip: Dict[int, str] = {}
        for stem in _layer_stems("equiptypeinfo"):
            equip.update(_parse_names_by_key(TablePair(None, None, *pair(stem))))
        status: Dict[int, str] = {}
        for stem in _layer_stems("statusinfo"):
            status.update(parse_status_names(*pair(stem)))
        palocs = {path.split("/")[-2]: path for path in by_path
                  if path.startswith("gamedata/stringtable/binary__/") and path.endswith("/item.paloc")}
        gimmick_palocs = {path.split("/")[-2]: path for path in by_path
                          if path.startswith("gamedata/stringtable/binary__/") and path.endswith("/gimmick.paloc")}
        display_names: Dict[int, str] = {}
        string_names: Dict[str, str] = {}
        eng_dir = "gamedata/stringtable/binary__/eng/"
        eng_palocs = []
        if eng_dir + "item.paloc" in by_path:
            eng_palocs.append(eng_dir + "item.paloc")
        eng_palocs.extend(sorted(
            path for path in by_path
            if path.startswith(eng_dir + "item.dlc_") and path.endswith(".paloc")
        ))
        if eng_palocs:
            try:
                from cdmw.core.paloc_format import parse_paloc

                for paloc_path in eng_palocs:
                    table = parse_paloc(read(paloc_path), name=paloc_path)
                    for key, entry_item in table.index().items():
                        if entry_item.text:
                            string_names[key.casefold()] = entry_item.text
                            if key.isdigit() and (int(key) & 0xFFFFFFFF) == 0x70:
                                display_names[int(key) >> 32] = entry_item.text
            except Exception:  # noqa: BLE001 - unreadable localization falls back to string_key
                pass
        return cls(entry_of=by_path.get, read_game=read, tables=tables, status_names=status, equip_type_names=equip,
                   display_names=display_names, string_display_names=string_names,
                   item_paloc=palocs, gimmick_paloc=gimmick_palocs, overlay=dict(overlay or {}))

    def has(self, path: str) -> bool:
        return _normal(path) in self.overlay or self.entry_of(_normal(path)) is not None

    def entry(self, path: str):
        entry = self.entry_of(_normal(path))
        if entry is None:
            raise ShipPartsError(f"The game has no file {path}.")
        return entry

    def read(self, path: str) -> bytes:
        key = _normal(path)
        if key not in self._cache:
            loader = self.overlay.get(key)
            self._cache[key] = bytes(loader() if loader is not None else self.read_game(key))
        return self._cache[key]

    def read_or_none(self, path: str) -> Optional[bytes]:
        if not self.has(path):
            return None
        try:
            return self.read(path)
        except Exception:  # noqa: BLE001  (an unreadable file reads as absent)
            return None

    def rows(self, stem: str) -> Dict[int, bytes]:
        if stem in self._rows:
            return self._rows[stem]
        paths = self.tables.get(stem)
        result: Dict[int, bytes] = {}
        meta: Tuple[Optional[str], Dict[int, str], int] = (None, {}, -1)
        if paths is not None:
            from cdmw.core.structured_binary_editor import parse_pabgh_table

            body, header = self.read(paths[0]), self.read(paths[1])
            if len(header) >= 2 and int.from_bytes(header[:2], "little") == 0 and not body:
                result = {}  # an empty layer
            else:
                parsed = parse_pabgh_table(header, payload=body)
                max_idx = -1
                if parsed.key_layout == "indexed":
                    kw = int(parsed.key_width)
                    for row, start, end in parsed.row_spans(len(body)):
                        result[int(row.row_id)] = body[start:end]
                        if end - start >= kw + 4:
                            idx = int.from_bytes(body[start + kw:start + kw + 4], "little")
                            if idx > max_idx:
                                max_idx = idx
                else:
                    result = {int(row.row_id): body[start:end] for row, start, end in parsed.row_spans(len(body))}
                meta = (parsed.key_layout, {int(row.row_id): row.string_key for row in parsed.rows}, max_idx)
        self._meta[stem] = meta
        self._rows[stem] = result
        return result

    def table_key_layout(self, stem: str) -> Optional[str]:
        if stem not in self._meta:
            self.rows(stem)
        return self._meta.get(stem, (None, {}, -1))[0]

    def row_string_key(self, stem: str, key: int) -> str:
        if stem not in self._meta:
            self.rows(stem)
        return self._meta.get(stem, (None, {}, -1))[1].get(int(key), "")

    def table_max_static_index(self, stem: str) -> int:
        if stem not in self._meta:
            self.rows(stem)
        return self._meta.get(stem, (None, {}, -1))[2]

    def layered_rows(self, stem: str) -> Dict[int, Tuple[str, bytes]]:
        """`key -> (stem the row is read from, row)`: the DLC layer replaces the base row."""

        found = {key: (stem, raw) for key, raw in self.rows(stem).items()}
        layer = delivery.layer_stem(stem)
        found.update({key: (layer, raw) for key, raw in self.rows(layer).items()})
        return found


@dataclass(frozen=True, slots=True)
class ShipStat:
    level: int
    status_key: int
    name: str
    value: int


@dataclass(frozen=True, slots=True)
class ShipPart:
    item_key: int
    string_key: str
    name: str
    slot: str
    #: The table stem the row lives in (`iteminfo.dlc_01`).
    table: str
    hulls: Tuple[str, ...]
    stats: Tuple[ShipStat, ...]
    prices: Tuple[Tuple[int, int], ...]
    graph: ShipPartGraph

    @property
    def pipeline(self) -> str:
        return self.graph.pipeline

    @property
    def label(self) -> str:
        return f"{self.name or self.string_key} ({self.item_key})"

    def facts(self) -> PartFacts:
        return PartFacts(self.item_key, self.slot, self.hulls, self.graph.sockets, self.graph.docking_form)


@dataclass(frozen=True, slots=True)
class ShipShop:
    key: int
    name: str
    table: str
    items: Tuple[int, ...]


@dataclass(frozen=True, slots=True)
class ShipCatalog:
    parts: Tuple[ShipPart, ...]
    shops: Tuple[ShipShop, ...] = ()
    #: archive path -> item keys whose trees use it
    users: Mapping[str, Tuple[int, ...]] = field(default_factory=dict)
    left_out: Tuple[Tuple[int, str], ...] = ()

    def part(self, item_key: int) -> ShipPart:
        for part in self.parts:
            if part.item_key == int(item_key):
                return part
        raise ShipPartsError(f"Item {item_key} is not a ship part of this game.")

    def has_part(self, item_key: int) -> bool:
        return any(part.item_key == int(item_key) for part in self.parts)

    def filtered(self, slot: str = "", hull_key: str = "", text: str = "") -> Tuple[ShipPart, ...]:
        needle = str(text or "").strip().casefold()
        return tuple(part for part in self.parts
                     if (not slot or part.slot.casefold() == slot.casefold())
                     and (not hull_key or hull_key in part.hulls)
                     and (not needle or needle in part.label.casefold() or needle in part.string_key.casefold()))

    def facts(self) -> Tuple[PartFacts, ...]:
        return tuple(part.facts() for part in self.parts)

    def shop(self, name: str) -> ShipShop:
        for shop in self.shops:
            if shop.name.casefold() == str(name).casefold():
                return shop
        raise ShipPartsError(f"There is no ship shop named {name}.")

    @property
    def missing_count(self) -> int:
        return len({path for part in self.parts for path in part.graph.missing})


def _ship_stores(source: ShipPartsSource) -> Tuple[ShipShop, ...]:
    from cdmw.core.storeinfo_table import parse_store_row

    found = []
    for key, (stem, raw) in sorted(source.layered_rows("storeinfo").items()):
        name = source.row_string_key(stem, key)
        key_layout = source.table_key_layout(stem)
        for layout in ("compact", "current", "legacy"):
            try:
                row = parse_store_row(raw, key=key, layout=layout, name=name, key_layout=key_layout)
            except ValueError:
                continue
            if "ship" in row.name.casefold():
                found.append(ShipShop(int(key), row.name, stem, tuple(entry.item_key for entry in row.entries)))
            break
    return tuple(found)


def load_ship_catalog(source: ShipPartsSource, *, stop_event: Optional[threading.Event] = None,
                      on_progress: Optional[Callable[[str], None]] = None) -> ShipCatalog:
    """Every ship part the game has, each with its whole gimmick graph. Read-only."""

    from cdmw.core.iteminfo_row import parse_iteminfo_row

    log = on_progress or (lambda _text: None)
    items = source.layered_rows("iteminfo")
    gimmicks = source.layered_rows("gimmickinfo")
    walker = new_walker(source.read_or_none, source.has)
    parts, left_out = [], []
    users: Dict[str, List[int]] = {}
    for key in sorted(items):
        stem, raw = items[key]
        key_layout = source.table_key_layout(stem)
        string_key = source.row_string_key(stem, key)
        try:
            row = parse_iteminfo_row(raw, string_key=string_key, key_layout=key_layout)
        except Exception:  # noqa: BLE001  (rows CDMW cannot read are not ship parts it can show)
            continue
        slot = source.equip_type_names.get(row.equip_type_key, "")
        if not is_ship_slot(slot):
            continue
        raise_if_cancelled(stop_event, "Reading the ship parts was cancelled.")
        try:
            graph = resolve_ship_part(
                raw,
                slot=slot,
                gimmick_row=lambda k: (gimmicks.get(k) or (None, None))[1],
                read=source.read_or_none,
                has=source.has,
                walker=walker,
                key_layout=key_layout,
                gimmick_key_layout=lambda k: source.table_key_layout(gimmicks[k][0]) if k in gimmicks else None,
                string_key=row.string_key,
            )
        except ShipGraphError as exc:
            left_out.append((key, str(exc)))
            continue
        stats = tuple(ShipStat(level.level, stat.status_key, source.status_names.get(stat.status_key, f"#{stat.status_key}"),
                               stat.value) for level in row.enchant_levels for stat in level.stats)
        prices = tuple((entry.item_key, entry.price) for entry in row.price_list)
        display_name = str(
            source.display_names.get(key)
            or source.string_display_names.get(row.string_key.casefold(), "")
            or ""
        )
        part = ShipPart(key, row.string_key, display_name, slot, stem,
                        hull_keys(graph.selectors), stats, prices, graph)
        parts.append(part)
        for path in graph.files():
            users.setdefault(path, []).append(key)
        if len(parts) % 20 == 0:
            log(f"Read {len(parts)} ship parts...")
    order = {item.name.casefold(): index for index, item in enumerate(SHIP_SLOTS)}
    parts.sort(key=lambda part: (order.get(part.slot.casefold(), 99), part.item_key))
    return ShipCatalog(tuple(parts), _ship_stores(source), {k: tuple(v) for k, v in users.items()}, tuple(left_out))


# ----------------------------------------------------------------------------- planning


@dataclass
class ShipModPlan:
    recipe: ShipRecipe
    #: archive path -> new bytes of a file the game has
    patches: Dict[str, bytes] = field(default_factory=dict)
    #: archive path -> (path of the shipped file it is shaped like, bytes)
    additions: Dict[str, Tuple[str, bytes]] = field(default_factory=dict)
    #: DMM V3 operation targets (`[{"file": ..., "intents": [...]}]`)
    operations: List[dict] = field(default_factory=list)
    summary: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    #: clone id -> its keys and files, kept in the mod's manifest
    clones: Dict[str, dict] = field(default_factory=dict)
    #: game path -> SHA-256 of every shipped file the output was built from (Patch Health's witness)
    witnesses: Dict[str, str] = field(default_factory=dict)

    @property
    def paths(self) -> Tuple[str, ...]:
        return tuple(sorted(set(self.patches) | set(self.additions)))

    @property
    def is_empty(self) -> bool:
        return not self.patches and not self.additions and not self.operations

    def item_keys(self) -> Tuple[int, ...]:
        keys = [edit.item_key for edit in self.recipe.overrides]
        keys += [int(value["item_key"]) for value in self.clones.values()]
        return tuple(keys)


class _Builder:
    def __init__(self, source: ShipPartsSource, catalog: ShipCatalog, plan: ShipModPlan,
                 read_local: Callable[[str], bytes], stop_event):
        self.source, self.catalog, self.plan = source, catalog, plan
        self.read_local = read_local
        self.stop_event = stop_event
        self.rows: Dict[str, Dict[int, bytes]] = {}
        self.appended: Dict[str, List[Tuple[int, bytes, str]]] = {}
        self.files: Dict[str, bytes] = {}
        self.added_by_shop: Dict[int, int] = {}
        self.planned_shop_items: set[tuple[int, int]] = set()

    # -- tables
    def row(self, stem: str, key: int) -> bytes:
        edited = self.rows.get(stem, {}).get(int(key))
        if edited is not None:
            return edited
        found = self.source.rows(stem).get(int(key))
        if found is None:
            raise ShipPartsError(f"Row {key} is not in {stem}.")
        return found

    def set_row(self, stem: str, key: int, raw: bytes) -> None:
        self.rows.setdefault(stem, {})[int(key)] = bytes(raw)

    def append_row(self, stem: str, key: int, raw: bytes, string_key: str = "") -> None:
        self.appended.setdefault(stem, []).append((int(key), bytes(raw), str(string_key)))

    # -- files
    def current(self, path: str) -> bytes:
        key = _normal(path)
        if key in self.files:
            return self.files[key]
        return self.source.read(key)

    def witness(self, path: str) -> None:
        key = _normal(path)
        if key not in self.plan.witnesses and self.source.has(key):
            self.plan.witnesses[key] = hashlib.sha256(self.source.read(key)).hexdigest()

    def put(self, path: str, data: bytes) -> None:
        self.files[_normal(path)] = bytes(data)

    def taken(self, path: str) -> bool:
        key = _normal(path)
        return key in self.files or self.source.has(key)

    def finish(self) -> None:
        from cdmw.core.structured_binary_editor import (
            append_table_rows, parse_pabgh_table, replace_table_row, set_row_static_info_index,
        )

        for stem in sorted(set(self.rows) | set(self.appended)):
            paths = self.source.tables.get(stem)
            if paths is None:
                raise ShipPartsError(f"The game has no {stem} table.")
            body, header = self.source.read(paths[0]), self.source.read(paths[1])
            for key, raw in sorted(self.rows.get(stem, {}).items()):
                body, header = replace_table_row(body, header, key, raw)
            added = self.appended.get(stem, [])
            if added:
                table = parse_pabgh_table(header, payload=body)
                if table.header_format == "indexed_3840":
                    base = stem.removesuffix("." + delivery.TABLE_LAYER)
                    family_stems = [
                        s for s in dict.fromkeys((base, delivery.layer_stem(base), stem))
                        if s in self.source.tables
                    ]
                    next_idx = max((self.source.table_max_static_index(s) for s in family_stems), default=-1) + 1
                    stamped = [
                        set_row_static_info_index(raw, table.key_width, next_idx + i)
                        for i, (_key, raw, _sk) in enumerate(added)
                    ]
                    body, header = append_table_rows(body, header, stamped, string_keys=[sk for _key, _raw, sk in added])
                else:
                    body, header = append_table_rows(body, header, [raw for _key, raw, _sk in added])
            self.plan.patches[paths[0]] = body
            self.witness(paths[0])
            self.witness(paths[1])
            self.plan.patches[paths[1]] = header
            changed = len(self.rows.get(stem, {}))
            self.plan.summary.append(f"{stem}: {changed} row(s) changed, {len(added)} row(s) added")
        for path, data in sorted(self.files.items()):
            if self.source.has(path):
                if data != self.source.read(path):
                    self.plan.patches[path] = data
                    self.witness(path)
            else:
                template = self._template_for(path)
                self.plan.additions[path] = (template, data)

    def _template_for(self, path: str) -> str:
        """A shipped file of the same kind, whose archive flags a new file copies."""

        suffix = PurePosixPath(path).suffix.lower()
        for part in self.catalog.parts:
            for candidate in part.graph.files():
                if candidate.endswith(suffix) and self.source.has(candidate):
                    return candidate
        raise ShipPartsError(f"No shipped {suffix} file is left to shape {path} on.")


def _item_layer(part: ShipPart) -> str:
    return part.table if part.table.endswith("." + delivery.TABLE_LAYER) else delivery.layer_stem(part.table)


def _apply_values(builder: _Builder, raw: bytes, edit: ShipPartEdit, label: str, *,
                  key_layout: Optional[str] = None) -> bytes:
    from cdmw.core.ship_part_records import ShipRecordError, apply_item_values

    try:
        return apply_item_values(raw, stats=[(s.level, s.status_key, s.value) for s in edit.stats],
                                 prices=[(p.currency, p.price) for p in edit.prices], key_layout=key_layout)
    except ShipRecordError as exc:
        raise ShipPartsError(f"{label}: {exc}") from exc


def _apply_hulls(builder: _Builder, part: ShipPart, raw: bytes, hulls: Sequence[str], gimmick_family: Sequence[int],
                 label: str, *, key_layout: Optional[str] = None) -> bytes:
    if not hulls:
        return raw
    try:
        unlock = plan_hull_unlock(part.facts(), hulls, builder.catalog.facts())
    except HullUnlockRefused as exc:
        raise ShipPartsError(f"{label}: {exc}") from exc
    if unlock.is_empty:
        return raw
    selectors = list(hull_selectors(raw, key_layout=key_layout)) + [hull(name).selector for name in unlock.added]
    raw = set_hull_selectors(raw, selectors, key_layout=key_layout)
    elements = []
    family = list(gimmick_family)
    for donor_key, socket in unlock.sockets:
        donor = builder.catalog.part(donor_key)
        donor_raw = builder.source.rows(donor.table)[donor_key]
        donor_layout = builder.source.table_key_layout(donor.table)
        binding = next(b for b in docking_bindings(donor_raw, key_layout=donor_layout)
                       if b.field == DOCK_LIST_FIELD and b.parent_socket == socket)
        donor_family = list(donor.graph.gimmick_keys)
        index = donor_family.index(binding.gimmick) if binding.gimmick in donor_family else 0
        target = family[index] if index < len(family) else family[0]
        element = bytearray(docking_element(donor_raw, binding))
        offset = binding.gimmick_start - binding.start
        element[offset:offset + 4] = int(target).to_bytes(4, "little")
        elements.append(bytes(element))
    try:
        raw = append_docking_elements(raw, elements, key_layout=key_layout)
    except ShipGraphError as exc:
        raise ShipPartsError(f"{label}: {exc}") from exc
    donors = ", ".join(f"{name} from {key}" for name, key in unlock.donors.items())
    builder.plan.summary.append(f"{label}: added hulls {', '.join(unlock.added)} ({donors}; {len(elements)} socket(s))")
    builder.plan.warnings.append(
        f"{label}: the cross-hull unlock ({', '.join(unlock.added)}) is experimental. Scale, clipping and docking on "
        "the added hulls are untested in game.")
    return raw


def _sidecars_for(part: ShipPart, edit: MaterialEdit) -> Tuple[str, ...]:
    files = part.graph.sidecars(edit.gimmick)
    if edit.gimmick and edit.gimmick not in part.graph.gimmick_keys:
        raise ShipPartsError(f"{part.label}: gimmick {edit.gimmick} is not one of this part's variants.")
    if edit.file:
        if edit.file not in files:
            raise ShipPartsError(f"{part.label}: {edit.file} is not one of this part's material files.")
        return (edit.file,)
    return files


def _material_targets(part: ShipPart, edits: Sequence[MaterialEdit]) -> Dict[str, List[MaterialEdit]]:
    found: Dict[str, List[MaterialEdit]] = {}
    for edit in edits:
        for path in _sidecars_for(part, edit):
            found.setdefault(path, []).append(edit)
    return found


def _edit_sidecar(data: bytes, path: str, edits: Sequence[MaterialEdit]) -> Tuple[bytes, int]:
    from cdmw.core.pami_material import MaterialSidecarError, apply_material_edit

    total = 0
    for edit in edits:
        try:
            data, count = apply_material_edit(data, parameter=edit.parameter, value=edit.value, kind=edit.kind,
                                              material=edit.material, path=path)
        except MaterialSidecarError as exc:
            raise ShipPartsError(f"{path}: {exc}") from exc
        total += count
    return data, total


def _check_material_hits(part: ShipPart, edits: Sequence[MaterialEdit], hits: Mapping[tuple, int]) -> None:
    for edit in edits:
        if not hits.get(edit.slot):
            where = edit.material or "any material"
            raise ShipPartsError(f"{part.label}: no material file has {edit.parameter} on {where} to change. "
                                 "Only values a part ships can be edited.")


def _mesh_bytes(builder: _Builder, part: ShipPart, swap: MeshSwap, label: str) -> bytes:
    if swap.target not in part.graph.meshes():
        raise ShipPartsError(f"{label}: {swap.target} is not one of this part's meshes.")
    try:
        data = builder.read_local(swap.source)
    except OSError as exc:
        raise ShipPartsError(f"{label}: the replacement mesh cannot be read: {exc}") from exc
    if not data:
        raise ShipPartsError(f"{label}: the replacement mesh is empty.")
    digest = hashlib.sha256(data).hexdigest()
    if swap.sha256 and swap.sha256 != digest:
        raise ShipPartsError(f"{label}: {Path(swap.source).name} has changed since it was chosen. Choose it again.")
    original = builder.source.read(swap.target)
    if data[:4] != original[:4]:
        raise ShipPartsError(f"{label}: {Path(swap.source).name} is not the same kind of mesh as {swap.target}.")
    return data


def _cloth_check(builder: _Builder, part: ShipPart, swap: MeshSwap, data: bytes, label: str) -> None:
    """A rigged sail's cloth and collision belong to the shipped topology: refuse a mismatch."""

    if not swap.target.endswith(".pac"):
        lod = str(PurePosixPath(swap.target).with_suffix(".pamlod"))
        if builder.source.has(lod):
            builder.plan.warnings.append(
                f"{label}: {swap.target} also has a .pamlod level-of-detail mesh, which still shows the shipped model at "
                "a distance.")
        return
    _pac_xml, mesh_physics, havok = pac_companions(swap.target)
    pbd = str(PurePosixPath(swap.target).with_suffix(".pbd"))
    cloth = [path for path in (mesh_physics, havok, pbd) if path and builder.source.has(path)]
    if not cloth:
        return
    from cdmw.modding.mesh_parser import parse_pac

    try:
        before = parse_pac(builder.source.read(swap.target), PurePosixPath(swap.target).name)
        after = parse_pac(data, PurePosixPath(swap.target).name)
    except Exception as exc:  # noqa: BLE001  (an unreadable mesh is refused, not guessed)
        raise ShipPartsError(f"{label}: the replacement sail cannot be checked against the shipped cloth ({exc}).") from exc
    counts = lambda mesh: [len(sub.vertices or ()) for sub in getattr(mesh, "submeshes", ())]
    if counts(before) != counts(after):
        raise ShipPartsError(
            f"{label}: the replacement sail's vertices differ from the shipped sail's, and its cloth and collision "
            f"({', '.join(PurePosixPath(p).name for p in cloth)}) are built for the shipped topology. Keep the shipped "
            "vertex layout (move vertices, do not add or remove them).")
    builder.plan.warnings.append(f"{label}: the sail keeps the shipped cloth and collision; how the reshaped sail "
                                 "moves in game is untested.")


def _plan_override(builder: _Builder, edit: ShipPartEdit) -> None:
    part = builder.catalog.part(edit.item_key)
    label = part.label
    stem = part.table
    key_layout = builder.source.table_key_layout(stem)
    raw = builder.row(stem, part.item_key)
    changed = _apply_values(builder, raw, edit, label, key_layout=key_layout)
    changed = _apply_hulls(builder, part, changed, edit.hulls, part.graph.gimmick_keys, label, key_layout=key_layout)
    if changed != raw:
        builder.set_row(stem, part.item_key, changed)
        if edit.stats or edit.prices:
            builder.plan.summary.append(f"{label}: {len(edit.stats)} stat(s), {len(edit.prices)} price(s) changed")
    hits: Dict[tuple, int] = {}
    for path, edits in sorted(_material_targets(part, edit.materials).items()):
        before = builder.current(path)
        data, count = _edit_sidecar(before, path, edits)
        for value in edits:
            hits[value.slot] = hits.get(value.slot, 0) + count
        if data != before:
            builder.put(path, data)
            others = [key for key in builder.catalog.users.get(path, ()) if key != part.item_key]
            if others:
                builder.plan.warnings.append(f"{label}: {path} is also used by {len(others)} other ship part(s), "
                                             "which change with it. Clone the part to change it alone.")
    _check_material_hits(part, edit.materials, hits)
    for swap in edit.meshes:
        data = _mesh_bytes(builder, part, swap, label)
        _cloth_check(builder, part, swap, data, label)
        builder.put(swap.target, data)
        builder.plan.summary.append(f"{label}: mesh {swap.target} replaced")
    _plan_shops(builder, part.item_key, edit.shops, label, like=part.item_key)


def _plan_shops(builder: _Builder, item_key: int, shops: Sequence[str], label: str, *, like: int = 0) -> None:
    """New stock lines as DMM operations naming the shop; each copies the closest shipped line.

    A ship shop line carries a shared per-tier reference (`sub_data`), so the line is
    shaped like the donor's own line in that shop, else a part of the same slot's, else
    the shop's last ordinary line.
    """
    from dataclasses import replace as dc_replace

    from cdmw.core.dmm_item_fields import stock_value
    from cdmw.core.storeinfo_table import StoreInfoError, encode_stock_entry, insert_stock_entry, parse_store_row

    for name in shops:
        shop = builder.catalog.shop(name)
        raw = builder.source.rows(shop.table)[shop.key]
        shop_name = builder.source.row_string_key(shop.table, shop.key)
        shop_key_layout = builder.source.table_key_layout(shop.table)
        row = None
        for layout in ("compact", "current", "legacy"):
            try:
                row = parse_store_row(raw, key=shop.key, layout=layout, name=shop_name, key_layout=shop_key_layout)
                break
            except ValueError:
                continue
        if row is None:
            raise ShipPartsError(f"{label}: the shop {name} cannot be read.")
        if row.entries_for(item_key) or (shop.key, int(item_key)) in builder.planned_shop_items:
            builder.plan.warnings.append(f"{label}: {name} already sells it; no stock line added.")
            continue
        # A shop's restore row (flag byte 3) refuses items mods make; copy an ordinary line.
        buyable = [entry for entry in row.buyable_entries if not (len(entry.flags) > 3 and entry.flags[3])]
        slot = builder.catalog.part(like).slot if like and builder.catalog.has_part(like) else ""
        same_slot = {part.item_key for part in builder.catalog.parts if slot and part.slot == slot}
        template = next((entry for entry in buyable if entry.item_key == like), None) or next(
            (entry for entry in reversed(buyable) if entry.item_key in same_slot), None) or (buyable[-1] if buyable else None)
        try:
            grown = insert_stock_entry(row, item_key, template=template)
        except StoreInfoError as exc:
            raise ShipPartsError(f"{label}: {name}: {exc}") from exc
        entry = grown.entries_for(item_key)[0]
        entry_kl = entry.key_layout or shop_key_layout
        offset = builder.added_by_shop.get(shop.key, 0)
        value = stock_value(
            encode_stock_entry(dc_replace(entry, stock_index=len(row.entries) + offset), key_layout=entry_kl),
            key_layout=entry_kl,
        )
        builder.added_by_shop[shop.key] = offset + 1
        builder.planned_shop_items.add((shop.key, int(item_key)))
        target = next((t for t in builder.plan.operations if t["file"] == "storeinfo.pabgb"), None)
        if target is None:
            target = {"file": "storeinfo.pabgb", "intents": []}
            builder.plan.operations.append(target)
        target["intents"].append({"op": "array_append", "key": shop.key, "field": "stock_data_list", "new": value})
        builder.plan.summary.append(f"{label}: sold at {name}")


def _all_keys(source: ShipPartsSource, stem: str) -> set:
    return set(source.rows(stem)) | set(source.rows(delivery.layer_stem(stem)))


def _localization(builder: _Builder, plans: Sequence[Tuple[ShipPartClone, CloneKeys, ShipPart]]) -> None:
    """Names and descriptions of new parts in every language's base `item.paloc`."""

    from cdmw.core.paloc_format import LocalizationEntry, add_localization_entries, encode_paloc, parse_paloc, text_for_language
    from cdmw.core.ship_part_records import gimmick_text_key
    from cdmw.domain.new_item.allocation import localization_keys

    source = builder.source
    for language, path in sorted(source.item_paloc.items()):
        raise_if_cancelled(builder.stop_event, "Ship part plan cancelled.")
        table = parse_paloc(builder.current(path), name=path)
        index = dict(table.index())
        # The DLC keeps its own items' texts beside the base file (`item.dlc_01.paloc`); new
        # texts still go into the base file, as Create New Item writes them.
        dlc_path = str(PurePosixPath(path).with_name("item." + delivery.TABLE_LAYER + ".paloc"))
        if source.has(dlc_path):
            for key, entry in parse_paloc(source.read(dlc_path), name=dlc_path).index().items():
                index.setdefault(key, entry)
        template = next(iter(table.entries), None)
        entries = []
        for clone, keys, donor in plans:
            name_key, desc_key = localization_keys(keys.item)
            donor_name, donor_desc = localization_keys(donor.item_key)
            like = index.get(str(donor_name)) or template
            if like is None:
                raise ShipPartsError(f"The {language} item texts are empty.")
            name = text_for_language(clone.names, language).strip() or clone.names["eng"]
            entries.append(LocalizationEntry(category=like.category, key=str(name_key), text=name, reserved=like.reserved))
            described = index.get(str(donor_desc)) or like
            text = text_for_language(clone.descriptions, language).strip() or clone.descriptions.get("eng", "") or name
            entries.append(LocalizationEntry(category=described.category, key=str(desc_key), text=text,
                                             reserved=described.reserved))
        builder.put(path, encode_paloc(add_localization_entries(table, entries)))
        builder.plan.summary.append(f"{language}: {len(entries)} item text(s)")
        gimmick_path = source.gimmick_paloc.get(language) or str(PurePosixPath(path).with_name("gimmick.paloc"))
        if source.has(gimmick_path):
            g_table = parse_paloc(builder.current(gimmick_path), name=gimmick_path)
            g_index = dict(g_table.index())
            g_dlc = str(PurePosixPath(gimmick_path).with_name("gimmick." + delivery.TABLE_LAYER + ".paloc"))
            if source.has(g_dlc):
                for key, entry in parse_paloc(source.read(g_dlc), name=g_dlc).index().items():
                    g_index.setdefault(key, entry)
            g_template = next(iter(g_table.entries), None)
            g_entries = []
            for clone, keys, donor in plans:
                clone_name = text_for_language(clone.names, language).strip() or clone.names["eng"]
                for old_gimmick, new_gimmick in keys.gimmick_map(donor.graph.gimmick_keys).items():
                    g_like = g_index.get(str(gimmick_text_key(old_gimmick))) or g_template
                    if g_like is None:
                        continue
                    g_entries.append(LocalizationEntry(
                        category=g_like.category, key=str(gimmick_text_key(new_gimmick)),
                        text=clone_name, reserved=g_like.reserved,
                    ))
            if g_entries:
                builder.put(gimmick_path, encode_paloc(add_localization_entries(g_table, g_entries)))
                builder.plan.summary.append(f"{language}: {len(g_entries)} gimmick text(s)")


def _clone_files(builder: _Builder, donor: ShipPart, keys: CloneKeys, edit: ShipPartEdit, label: str) -> Dict[int, str]:
    """Copy the files the clone must own; returns donor gimmick key -> the clone's prefab value."""

    from cdmw.core.pami_material import set_static_mesh
    from cdmw.core.prefab_binary_edit import rename_nested_prefab_types, rewrite_prefab_paths_any_length

    stem = keys.item
    owned: Dict[str, str] = {}   # donor file -> clone file
    # 1. Sidecars the edits touch, and meshes the edits replace.
    material_targets = _material_targets(donor, edit.materials)
    swapped = {swap.target: swap for swap in edit.meshes}
    for swap in edit.meshes:
        if swap.target not in donor.graph.meshes():
            raise ShipPartsError(f"{label}: {swap.target} is not one of this part's meshes.")
    for path in material_targets:
        owned[path] = cloned_path(path, stem)
    for target in swapped:
        owned[target] = cloned_path(target, stem)
        if target.endswith(".pam"):
            for node in donor.graph.nodes():
                for sidecar in node.sidecars:
                    if sidecar.endswith(".pami") and target in node.meshes:
                        owned.setdefault(sidecar, cloned_path(sidecar, stem))
    # A .pac_xml is found by the .pac's name, so editing it means owning the .pac too,
    # and an owned .pac takes its cloth and collision along under its new name.
    for path in list(owned):
        if path.endswith(".pac_xml"):
            for node in donor.graph.nodes():
                for mesh in node.meshes:
                    if mesh.endswith(".pac") and pac_companions(mesh)[0] == path:
                        owned.setdefault(mesh, cloned_path(mesh, stem))
    for path in list(owned):
        if path.endswith(".pac"):
            pac_xml, mesh_physics, havok = pac_companions(path)
            new_pac = owned[path]
            new_xml, new_physics, new_havok = pac_companions(new_pac)
            for old, new in ((pac_xml, new_xml), (mesh_physics, new_physics), (havok, new_havok)):
                if old and builder.source.has(old):
                    owned.setdefault(old, new)
    # 2. Write the owned files.
    hits: Dict[tuple, int] = {}
    for old, new in owned.items():
        if builder.taken(new):
            raise ShipPartsError(f"{label}: {new} already exists; a clone must not overwrite it.")
        if old in swapped:
            data = _mesh_bytes(builder, donor, swapped[old], label)
            _cloth_check(builder, donor, swapped[old], data, label)
        else:
            data = builder.source.read(old)
        builder.witness(old)
        if old in material_targets:
            data, count = _edit_sidecar(data, old, material_targets[old])
            for value in material_targets[old]:
                hits[value.slot] = hits.get(value.slot, 0) + count
        if old.endswith(".pami"):
            from cdmw.core.pami_material import read_material_sidecar

            mesh = _normal(read_material_sidecar(data, old).static_mesh)
            if mesh in owned:
                data = set_static_mesh(data, owned[mesh])
        if old.endswith(".pac_xml"):
            from cdmw.core.pami_material import retarget_sidecar_paths

            physics = {a: b for a, b in owned.items() if a.endswith(".hkx")}
            physics.update({a[:-4] + ".hkt": b[:-4] + ".hkt" for a, b in owned.items() if a.endswith(".pac")})
            data, _count = retarget_sidecar_paths(data, physics, old)
        builder.put(new, data)
    _check_material_hits(donor, edit.materials, hits)
    # 3. Prefabs: every root is the clone's own; a child prefab only when something under it is.
    resources = {old: new for old, new in owned.items() if old.endswith((".pami", ".pac"))}
    nodes = {node.path: node for node in donor.graph.nodes()}

    def needs(node, seen=()) -> bool:
        if node.path in seen:
            return False
        if any(path in resources for path in (*node.sidecars, *node.meshes)):
            return True
        return any(needs(child.node, seen + (node.path,)) for child in node.children)

    prefab_names: Dict[str, str] = {}
    for gimmick in donor.graph.gimmicks:
        if gimmick.root is not None:
            prefab_names[gimmick.root.path] = _normal(cloned_path(gimmick.prefab_file, stem))
    reserved_prefabs = set(prefab_names.values())
    for path, node in nodes.items():
        if path not in prefab_names and needs(node):
            chosen = _normal(same_length_clone_path(
                path, stem, lambda cand: builder.taken(cand) or _normal(cand) in reserved_prefabs
            ))
            prefab_names[path] = chosen
            reserved_prefabs.add(chosen)
    for path, new_path in prefab_names.items():
        node = nodes[path]
        data = builder.source.read(path)
        builder.witness(path)
        wanted = {}
        for resource in (*node.sidecars, *node.meshes):
            if resource in resources:
                wanted[resource] = resources[resource]
        if wanted:
            try:
                data = rewrite_prefab_paths_any_length(data, wanted).data
            except Exception as exc:  # noqa: BLE001  (the rewriter says why it refused)
                raise ShipPartsError(f"{label}: {path} could not be copied: {exc}") from exc
        children = {}
        for child in node.children:
            child_file = _normal(child.node.path)
            if child_file in prefab_names and child_file != path:
                new_child = prefab_names[child_file]
                old_value = child.value
                lead = "/" if old_value.startswith("/") else ""
                head, _, rest = new_child.partition("/")
                children[old_value] = lead + head + "/" + rest.removeprefix("bin__/")
        if children:
            try:
                data = rename_nested_prefab_types(data, children)
            except Exception as exc:  # noqa: BLE001
                raise ShipPartsError(f"{label}: {path} could not take its copied child prefabs: {exc}") from exc
        if builder.taken(new_path):
            raise ShipPartsError(f"{label}: {new_path} already exists; a clone must not overwrite it.")
        builder.put(new_path, data)
    values = {}
    for gimmick in donor.graph.gimmicks:
        if gimmick.root is None:
            raise ShipPartsError(f"{label}: gimmick {gimmick.key} has no prefab to copy.")
        values[gimmick.key] = cloned_path(gimmick.prefab_value, stem)
    return values


def _plan_clone(builder: _Builder, clone: ShipPartClone, keys: CloneKeys) -> Tuple[CloneKeys, ShipPart]:
    from cdmw.core.ship_part_records import ShipRecordError, clone_ship_gimmick, clone_ship_item, gimmick_string_key
    from cdmw.domain.new_item.allocation import localization_keys

    donor = builder.catalog.part(clone.donor)
    label = f"{clone.names['eng']} (copy of {donor.item_key})"
    family = donor.graph.gimmick_keys
    gimmick_map = keys.gimmick_map(family)
    files_before = set(builder.files)
    prefab_values = _clone_files(builder, donor, keys, clone.edit, label)
    gimmick_rows = builder.source.layered_rows("gimmickinfo")
    item_layer = _item_layer(donor)
    gimmick_layer = delivery.layer_stem("gimmickinfo")
    for old, new in gimmick_map.items():
        stem, raw = gimmick_rows[old]
        g_layout = builder.source.table_key_layout(stem)
        g_sk = cloned_string_key(gimmick_string_key(raw, key_layout=g_layout, name=builder.source.row_string_key(stem, old)),
                                 keys.item)
        try:
            row = clone_ship_gimmick(raw, source_key=old, new_key=new, donor_item=donor.item_key, new_item=keys.item,
                                     prefab_value=prefab_values[old], string_key=g_sk, key_layout=g_layout)
        except ShipRecordError as exc:
            raise ShipPartsError(f"{label}: {exc}") from exc
        builder.append_row(gimmick_layer, new, row, string_key=g_sk)
    name_key, desc_key = localization_keys(keys.item)
    item_layout = builder.source.table_key_layout(donor.table)
    item_sk = cloned_string_key(donor.string_key, keys.item)
    try:
        item = clone_ship_item(builder.source.rows(donor.table)[donor.item_key], donor_key=donor.item_key, new_key=keys.item,
                               string_key=item_sk, name_key=str(name_key), desc_key=str(desc_key),
                               gimmick_map=gimmick_map, key_layout=item_layout, donor_string_key=donor.string_key)
    except ShipRecordError as exc:
        raise ShipPartsError(f"{label}: {exc}") from exc
    item = _apply_values(builder, item, clone.edit, label, key_layout=item_layout)
    item = _apply_hulls(builder, donor, item, clone.edit.hulls, keys.gimmicks, label, key_layout=item_layout)
    builder.append_row(item_layer, keys.item, item, string_key=item_sk)
    _plan_shops(builder, keys.item, clone.edit.shops, label, like=donor.item_key)
    builder.plan.summary.append(f"{label}: new item {keys.item}, gimmicks " + ", ".join(
        f"{old}->{new}" for old, new in gimmick_map.items()))
    builder.plan.clones[clone.clone_id] = {
        "item_key": keys.item, "gimmicks": {str(old): new for old, new in gimmick_map.items()},
        "donor": donor.item_key, "names": dict(clone.names), "files": sorted(set(builder.files) - files_before),
    }
    return keys, donor


def plan_ship_mod(
    source: ShipPartsSource,
    catalog: ShipCatalog,
    recipe: ShipRecipe,
    *,
    reserved_keys: Sequence[int] = (),
    earlier_clones: Mapping[str, Mapping] = (),
    read_local: Callable[[str], bytes] = lambda path: Path(path).read_bytes(),
    stop_event: Optional[threading.Event] = None,
) -> ShipModPlan:
    """The files and operations a recipe makes, against the game `source` reads.

    `earlier_clones` (a built mod's record) keeps a clone's keys across rebuilds when
    they are still free, so saves that hold the part keep finding it.
    """

    if recipe.is_empty:
        raise ShipPartsError("The recipe changes nothing; there is no mod to build.")
    plan = ShipModPlan(recipe=recipe)
    builder = _Builder(source, catalog, plan, read_local, stop_event)
    for edit in recipe.overrides:
        raise_if_cancelled(stop_event, "Ship part plan cancelled.")
        if not catalog.has_part(edit.item_key):
            raise ShipPartsError(f"Item {edit.item_key} is not a ship part of this game.")
        _plan_override(builder, edit)
    used_items = _all_keys(source, "iteminfo")
    used_gimmicks = _all_keys(source, "gimmickinfo")
    reserved = set(int(value) for value in reserved_keys)
    planned = []
    for clone in recipe.clones:
        raise_if_cancelled(stop_event, "Ship part plan cancelled.")
        donor = catalog.part(clone.donor)
        earlier = dict(dict(earlier_clones or {}).get(clone.clone_id) or {})
        preferred = None
        if earlier.get("item_key") and earlier.get("gimmicks"):
            mapping = {int(k): int(v) for k, v in dict(earlier["gimmicks"]).items()}
            if tuple(mapping) == donor.graph.gimmick_keys:
                preferred = CloneKeys(int(earlier["item_key"]), tuple(mapping.values()))
        try:
            keys = allocate_clone_keys(len(donor.graph.gimmick_keys), item_keys=used_items, gimmick_keys=used_gimmicks,
                                       reserved=reserved, preferred=preferred)
        except CloneAllocationError as exc:
            raise ShipPartsError(str(exc)) from exc
        reserved.update((keys.item, *keys.gimmicks))
        planned.append((clone, *_plan_clone(builder, clone, keys)))
    if planned:
        _localization(builder, planned)
    builder.finish()
    plan.warnings.append(delivery.EXPERIMENTAL_NOTE)
    return plan


# ----------------------------------------------------------------------------- the mod folder


@dataclass(frozen=True)
class ShipExportResult:
    folder: Path
    title: str
    paths: Tuple[str, ...]
    replaced: bool
    operations_file: Optional[Path] = None
    zip_path: Optional[Path] = None


def is_ship_mod(folder: Path | str) -> bool:
    try:
        manifest = json.loads((Path(folder) / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(manifest, dict) and manifest.get("generator") == GENERATOR and manifest.get("kind") == MOD_KIND


def mod_destination(parent: Path | str, title: str) -> Tuple[Path, bool]:
    from cdmw.domain.packages.layout import sanitize_mod_package_folder_name

    title = str(title or "").strip()
    if not title:
        raise ShipPartsError("Give the mod a name.")
    folder = Path(parent) / sanitize_mod_package_folder_name(title)
    if not folder.exists():
        return folder, False
    if folder.is_dir() and is_ship_mod(folder):
        return folder, True
    raise ShipPartsError(f"A folder named {folder.name} already exists and is not a ship-part mod CDMW wrote. "
                         "Choose another mod name.")


def operations_file_name(title: str) -> str:
    """One name per mod, so two CDMW ship mods never offer DMM the same file to pick."""

    from cdmw.domain.packages.layout import sanitize_mod_package_folder_name

    return f"{sanitize_mod_package_folder_name(title)} - ship shops.json"


def export_ship_mod(plan: ShipModPlan, source: ShipPartsSource, *, parent: Path | str, title: str,
                    author: str = "", version: str = "1.0", description: str = "", game_root: Optional[Path] = None,
                    make_zip: bool = False, manager: str = "dmm", on_log: Optional[Callable[[str], None]] = None,
                    stop_event: Optional[threading.Event] = None,
                    validate_output: Optional[Callable[[Path], None]] = None, require_new: bool = False) -> ShipExportResult:
    """Write the plan as the DMM mod `title` under `parent`, read back before it is swapped in."""

    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.services.studio_mod_output import publish_studio_mod
    from cdmw.core.protected_roots import check_writable
    from cdmw.domain.archives.mutation import ArchiveAddRequest, ArchivePatchRequest
    from cdmw.services.archive_overlay_package_service import export_archive_overlay_package

    if str(manager or "").strip().lower() not in ("dmm", ""):
        refuse_item_package()
    if plan.is_empty:
        raise ShipPartsError("The recipe changes nothing; there is no mod to write.")
    title = str(title or "").strip()
    folder, replaced = mod_destination(Path(parent), title)
    if require_new:
        if replaced:
            raise ShipPartsError(f"{folder.name} already exists. Choose a new name for the merged mod.")
        if validate_output is not None:
            validate_output(folder)
    check_writable(folder)
    log = on_log or (lambda _text: None)
    requests = [ArchivePatchRequest(source.entry(path), data) for path, data in sorted(plan.patches.items())]
    additions = [ArchiveAddRequest.from_template(source.entry(template), path, data)
                 for path, (template, data) in sorted(plan.additions.items())]
    for request in requests:
        log(f"Changed: {request.entry.path}")
    for addition in additions:
        log(f"New: {addition.path}")
    description = str(description or "").strip() or "Ship parts edited and cloned with CDMW (experimental)."
    folder.parent.mkdir(parents=True, exist_ok=True)
    from cdmw.services.atmosphere_service import _staging_parent

    with tempfile.TemporaryDirectory(prefix=".cdmw-ship-", dir=_staging_parent(folder)) as staging:
        stage = Path(staging) / folder.name
        stage.mkdir()
        paths: Tuple[str, ...] = ()
        if requests or additions:
            shared = export_archive_overlay_package(requests, additions, package_root=stage, group=DMM_ARCHIVE_GROUP,
                                                    game_root=game_root, for_dmm=True, on_log=on_log,
                                                    stop_event=stop_event)
            wanted = {_normal(path): data for path, data in plan.patches.items()}
            wanted.update({_normal(path): data for path, (_template, data) in plan.additions.items()})
            packaged = parse_archive_pamt(stage / shared.group / "0.pamt")
            if len(packaged) != len(wanted) or any(
                    read_archive_entry_data(entry)[0] != wanted.get(_normal(entry.path)) for entry in packaged):
                raise ShipPartsError("The written mod archive does not read back as the planned files.")
            paths = tuple(shared.paths)
        operations_path = None
        if plan.operations:
            name = operations_file_name(title)
            document = {"format": 3, "modinfo": {"title": f"{title} (ship shops)", "version": version, "author": "CDMW",
                                                 "description": "Adds this mod's ship parts to ship shops.",
                                                 "requires_dlc": True},
                        "targets": plan.operations}
            (stage / name).write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
            operations_path = folder / name
        manifest = {
            "format": "v1", "schema_version": 1, "kind": MOD_KIND, "name": title, "title": title,
            "game": "Crimson Desert", "version": version, "author": author, "description": description,
            "generator": GENERATOR, "files_dir": ".", "manager_targets": ["dmm"], "structure": "archive_group",
            "archive_group": DMM_ARCHIVE_GROUP, "experimental": True, "requires_dlc": delivery.REQUIRES_DLC,
            "minimum_dmm": delivery.MIN_DMM_VERSION, "table_layer": delivery.TABLE_LAYER, "overrides": list(paths),
            MANIFEST_KEY: plan.recipe.to_data(), "clones": plan.clones,
            "sources": dict(sorted(plan.witnesses.items())),
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        (stage / "modinfo.json").write_text(json.dumps(
            {"name": title, "title": title, "version": version, "author": author, "description": description,
             "requires_dlc": delivery.REQUIRES_DLC}, indent=2) + "\n", encoding="utf-8")
        (stage / "README.txt").write_text(
            f"{title}\n\n{description}\n\n" + "\n".join(plan.summary) + "\n\nAdd this folder in DMM "
            f"({delivery.MIN_DMM_VERSION} or newer) and enable it there.\n" + "\n".join(plan.warnings) + "\n",
            encoding="utf-8")
        raise_if_cancelled(stop_event, "Writing the ship-part mod was cancelled.")

        def check_ready():
            mod_destination(Path(parent), title)
            if validate_output is not None:
                validate_output(folder)
            raise_if_cancelled(stop_event, "Writing the ship-part mod was cancelled.")

        zip_path = publish_studio_mod(stage, folder, replaced=replaced, make_zip=make_zip, check_ready=check_ready)
    return ShipExportResult(folder, title, paths, replaced, operations_path, zip_path)


def read_ship_mod(folder: Path | str) -> Tuple[ShipRecipe, dict]:
    """The recipe and record of a ship-part mod CDMW wrote, to reopen it for editing."""

    root = Path(folder)
    if not is_ship_mod(root):
        raise ShipPartsError(f"{root.name} is not a ship-part mod CDMW wrote.")
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    try:
        recipe = recipe_from_data(manifest.get(MANIFEST_KEY))
    except RecipeError as exc:
        raise ShipPartsError(f"{root.name}: {exc}") from exc
    return recipe, manifest


def save_ship_draft(recipe: ShipRecipe, path: Path | str) -> None:
    """Keep unsaved edits across restarts; an empty recipe removes the draft."""

    from cdmw.core.atomic_file import atomic_write_text

    target = Path(path)
    if recipe.is_empty:
        target.unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target, json.dumps({"format": DRAFT_FORMAT, MANIFEST_KEY: recipe.to_data()}, indent=2) + "\n")


def load_ship_draft(path: Path | str) -> Optional[ShipRecipe]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("format") != DRAFT_FORMAT:
        return None
    try:
        return recipe_from_data(data.get(MANIFEST_KEY))
    except RecipeError:
        return None


def clone_payload(catalog: ShipCatalog, item_key: int) -> dict:
    """What *Clone as New Ship Part...* hands Create New Item: the donor and its family."""

    part = catalog.part(item_key)
    return {
        "kind": "ship", "template_key": part.item_key, "slot": part.slot, "hulls": list(part.hulls),
        "pipeline": part.pipeline, "gimmicks": list(part.graph.gimmick_keys), "name": part.name or part.string_key,
    }


_OPENED: Dict[str, Tuple[tuple, "ShipPartsSource", ShipCatalog]] = {}
_OPENED_LOCK = threading.Lock()


def open_ship_catalog(root: Path | str, *, scan: Optional[Callable[[Path], Iterable[object]]] = None,
                      read_entry: Optional[Callable[[object], bytes]] = None,
                      stop_event: Optional[threading.Event] = None,
                      on_progress: Optional[Callable[[str], None]] = None) -> Tuple["ShipPartsSource", ShipCatalog]:
    """The game folder's ship parts, read once per set of archive tables (kept until a .pamt changes)."""

    from cdmw.services.atmosphere_service import _pamt_stamp

    text = str(root or "").strip()
    if not text or not Path(text).is_dir():
        raise ShipPartsError("Set the game folder in Archive Browser before opening Ship Parts.")
    folder = Path(text)
    key = str(folder.resolve()).lower()
    stamp = _pamt_stamp(folder) if scan is None else ()
    if stamp:
        with _OPENED_LOCK:
            cached = _OPENED.get(key)
        if cached is not None and cached[0] == stamp:
            return cached[1], cached[2]
    log = on_progress or (lambda _text: None)
    if scan is None:
        from cdmw.core.archive_scan_cache import scan_archive_entries as scan
    if read_entry is None:
        from cdmw.services.archive_read_service import read_archive_entry_data

        read_entry = lambda entry: read_archive_entry_data(entry)[0]  # noqa: E731
    log("Reading the archive tables...")
    raise_if_cancelled(stop_event, "Opening Ship Parts was cancelled.")
    source = ShipPartsSource.from_entries(scan(folder), read_entry)
    log("Reading the ship parts and their gimmicks...")
    catalog = load_ship_catalog(source, stop_event=stop_event, on_progress=log)
    if stamp:
        with _OPENED_LOCK:
            _OPENED[key] = (stamp, source, catalog)
    return source, catalog
