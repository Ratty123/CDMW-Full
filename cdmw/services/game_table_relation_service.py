"""Relational reads of the game's tables for the Game Tables studio (read-only).

One decode per table gives the rows the game loads (`cdpatch_service.table_view`), the
localized-name keys of each row, its key lists and its references to other tables
(`domain.game_tables.relation_graph`). Display names come from the table's category
string table (`stringtable/binary__/<language>/<category>.paloc`, with the `.dlc_01` copy
on top), read the first time names are asked for. "Used By" back-references are indexed
per target table the first time they are asked for and kept in memory, keyed by
`mod_compatibility.game_identity()` so a patched game never answers from a stale index.

Every method may run for seconds on a large table and is meant for a worker thread; each
takes a `stop_event` and checks it between tables and every 2,048 rows. Nothing here
writes to the game folder.
"""

from __future__ import annotations

import json
import struct
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional, Sequence

from cdmw.core.static_table_records import (
    DECODED_TABLES,
    FieldRule,
    decode_record,
    table_rules,
)
from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.game_tables.cdpatch_compiler import RowView, TableView
from cdmw.domain.game_tables.relation_graph import (
    Relation,
    relation_graph,
    to_csv,
    to_json,
)
from cdmw.services.cdpatch_service import table_view
from cdmw.services.game_table_edits import TableLayer, table_label

LayersLoader = Callable[[str, Optional[threading.Event]], Sequence[TableLayer]]
TextsLoader = Callable[[str, Optional[threading.Event]], Mapping[str, str]]
IdentityLoader = Callable[[Optional[threading.Event]], object]

#: LocalStringInfo: a category byte, the u64 string key and a fallback text.
_LOCAL_STRING = ("seq", ("raw", 1), ("raw", 8), ("call", 11))
STRING_ROOT = "gamedata/stringtable/binary__"
BADGE_BASE, BADGE_OVERRIDE, BADGE_DLC_ONLY = "Base", "DLC_01 Override", "DLC_01 Only"


@dataclass(frozen=True, slots=True)
class LoadedTable:
    table: str
    view: TableView
    layers: tuple[TableLayer, ...]
    #: row key -> the u64 string keys of its LocalStringInfo fields, name-like fields first.
    name_keys: Mapping[int, tuple[int, ...]]
    #: row key -> {list field: element keys}
    lists: Mapping[int, Mapping[str, tuple[int, ...]]]
    relations: tuple[Relation, ...]
    experimental: bool = False
    index: Mapping[int, RowView] = field(default_factory=dict)

    def row(self, key: int) -> RowView | None:
        return self.index.get(int(key))


@dataclass(frozen=True, slots=True)
class Reference:
    """One link out of a row: `relation` gives `value`, a key of `relation.target`."""

    relation: Relation
    path: str | tuple
    value: int


@dataclass(frozen=True, slots=True)
class UsedBy:
    source: str
    key: int
    string_key: str
    field: str


@dataclass(frozen=True, slots=True)
class LayerVersion:
    stem: str
    values: Mapping[str, object] = field(default_factory=dict)


def badge(row: RowView) -> str:
    """`Base`, `DLC_01 Override` (the DLC replaces a base row) or `DLC_01 Only`."""

    if "." not in row.layer:
        return BADGE_BASE
    return BADGE_OVERRIDE if row.in_base else BADGE_DLC_ONLY


def name_category(table: str) -> str:
    """The string table a table's display names live in: `iteminfo` -> `item`."""

    return table[:-4] if table.endswith("info") and len(table) > 4 else table


def _name_fields(table: str) -> tuple[str, ...]:
    from cdmw.core.static_table_records import _top_level_shapes

    names = [name for name, parts in _top_level_shapes(table).items() if parts == [_LOCAL_STRING]]
    # A name field first: inventory's alert text ("acquired") must not name the bag.
    return tuple(sorted(names, key=lambda name: (0 if "name" in name.casefold() else 1 if "desc" not in name.casefold()
                                                 else 2, names.index(name))))


def _reference_rules(relations: Iterable[Relation]) -> dict[tuple[str, str], FieldRule]:
    return {(r.owner, r.field): FieldRule("uint", r.width, 0, (1 << (8 * r.width)) - 1, "reference")
            for r in relations if r.nested and not r.many}


_MAX_CACHED_TABLES = 12


class GameTableRelationService:
    """Table reads, display names and Used By for one game installation."""

    def __init__(self, layers: LayersLoader, *, texts: Optional[TextsLoader] = None,
                 identity: Optional[IdentityLoader] = None, language: str = "eng",
                 game_root: Optional[Path] = None):
        self._layers = layers
        self.game_root = Path(game_root) if game_root else None
        self._texts = texts
        self._identity_loader = identity
        self.language = str(language or "eng")
        self._lock = threading.RLock()
        self._identity: object = None
        self._tables: OrderedDict[tuple, LoadedTable] = OrderedDict()
        self._names: dict[tuple, Mapping[str, str]] = {}
        self._used_by: dict[tuple, dict[int, tuple[UsedBy, ...]]] = {}
        self._graph = relation_graph()

    # ----------------------------------------------------------------- identity

    def identity(self, stop_event: Optional[threading.Event] = None) -> str:
        with self._lock:
            if self._identity is None:
                value = self._identity_loader(stop_event) if self._identity_loader else "synthetic"
                self._identity = json.dumps(value, sort_keys=True, default=str)
            return self._identity

    # ----------------------------------------------------------------- tables

    def tables(self) -> tuple[str, ...]:
        return tuple(sorted(DECODED_TABLES))

    def relations(self, table: str) -> tuple[Relation, ...]:
        return self._graph.from_table(table)

    def table_layers(self, table: str, *, stop_event: Optional[threading.Event] = None) -> tuple[TableLayer, ...]:
        """The base and DLC copies of `table`, as the game ships them (read-only)."""

        if table not in DECODED_TABLES:
            raise ValueError(f"{table} has no closed record schema.")
        return tuple(self._layers(table, stop_event))

    def load(self, table: str, *, experimental: bool = False,
             stop_event: Optional[threading.Event] = None) -> LoadedTable:
        if table not in DECODED_TABLES:
            raise ValueError(f"{table} has no closed record schema.")
        raise_if_cancelled(stop_event, "Reading the table was cancelled.")
        cache_key = (self.identity(stop_event), table, bool(experimental))
        with self._lock:
            cached = self._tables.get(cache_key)
            if cached is not None:
                self._tables.move_to_end(cache_key)
                return cached
        layers = tuple(self._layers(table, stop_event))
        raise_if_cancelled(stop_event, "Reading the table was cancelled.")
        relations = self.relations(table)
        name_fields = _name_fields(table)
        list_fields = {r.field: r.width for r in relations if r.many and not r.nested}
        name_keys: dict[int, tuple[int, ...]] = {}
        lists: dict[int, dict[str, tuple[int, ...]]] = {}

        def capture(layer: TableLayer, record) -> None:
            keys, found = [], {}
            for item in record.fields:
                if item.name in name_fields and item.end - item.start >= 9:
                    keys.append((name_fields.index(item.name), struct.unpack_from("<Q", layer.body, item.start + 1)[0]))
                width = list_fields.get(item.name)
                if width and item.end - item.start >= 4:
                    count = struct.unpack_from("<I", layer.body, item.start)[0]
                    if 4 + count * width == item.end - item.start:
                        found[item.name] = tuple(int.from_bytes(layer.body[item.start + 4 + i * width:
                                                                            item.start + 4 + (i + 1) * width], "little")
                                                 for i in range(count))
            name_keys[record.key] = tuple(value for _rank, value in sorted(keys))
            lists[record.key] = found

        view = table_view(table, layers, experimental=experimental, stop_event=stop_event,
                          readable_members=_reference_rules(relations), on_record=capture)
        loaded = LoadedTable(table, view, layers, name_keys, lists, relations, experimental,
                             {row.key: row for row in view.rows})
        with self._lock:
            self._tables[cache_key] = loaded
            self._tables.move_to_end(cache_key)
            while len(self._tables) > _MAX_CACHED_TABLES:
                self._tables.popitem(last=False)
        return loaded

    def references(self, loaded: LoadedTable, key: int) -> tuple[Reference, ...]:
        """The row's links to other tables' rows (unresolved values included; see `resolves`)."""

        row = loaded.row(key)
        if row is None:
            return ()
        # One pass over the row's values: a quest row holds tens of thousands of them.
        single = {(r.owner if r.nested else "", r.field, r.nested): r for r in loaded.relations if not r.many}
        out = []
        for value in row.values:
            nested = isinstance(value.target, tuple)
            relation = single.get((value.owner if nested else "", value.target[-1] if nested else value.target, nested))
            if relation is not None and value.raw:
                out.append(Reference(relation, value.target, int(value.raw)))
        for relation in loaded.relations:
            if relation.many:
                for index, value in enumerate(loaded.lists.get(key, {}).get(relation.field, ())):
                    if value:
                        out.append(Reference(relation, (relation.field, index), value))
        return tuple(out)

    # ----------------------------------------------------------------- names

    def display_names(self, loaded: LoadedTable, *, stop_event: Optional[threading.Event] = None) -> dict[int, str]:
        """{row key: localized name}; rows without one keep their string key."""

        texts = self._category_texts(name_category(loaded.table), stop_event)
        names = {}
        for row in loaded.view.rows:
            name = ""
            for string_key in loaded.name_keys.get(row.key, ()):
                text = texts.get(str(string_key), "")
                if text.strip():
                    name = text.strip()
                    break
            names[row.key] = name or row.string_key
        return names

    def _category_texts(self, category: str, stop_event) -> Mapping[str, str]:
        if self._texts is None:
            return {}
        key = (self.identity(stop_event), self.language, category)
        with self._lock:
            cached = self._names.get(key)
        if cached is not None:
            return cached
        texts = dict(self._texts(category, stop_event) or {})
        with self._lock:
            self._names[key] = texts
        return texts

    # ----------------------------------------------------------------- used by

    def used_by(self, table: str, key: int, *, stop_event: Optional[threading.Event] = None,
                progress: Optional[Callable[[int, int, str], None]] = None) -> tuple[UsedBy, ...]:
        """Every row of any table that refers to `table` row `key` (index built once per game)."""

        cache_key = (self.identity(stop_event), table)
        with self._lock:
            index = self._used_by.get(cache_key)
        if index is None:
            index = self._build_used_by(table, stop_event, progress)
            with self._lock:
                self._used_by[cache_key] = index
        return index.get(int(key), ())

    def used_by_ready(self, table: str) -> bool:
        with self._lock:
            return self._identity is not None and (self._identity, table) in self._used_by

    def _build_used_by(self, table, stop_event, progress) -> dict[int, tuple[UsedBy, ...]]:
        incoming: dict[str, list[Relation]] = {}
        for relation in self._graph.into_table(table):
            incoming.setdefault(relation.source, []).append(relation)
        found: dict[int, list[UsedBy]] = {}
        sources = sorted(incoming)
        for position, source in enumerate(sources):
            raise_if_cancelled(stop_event, "Finding where the row is used was cancelled.")
            if progress is not None:
                progress(position, len(sources), table_label(source))
            try:
                loaded = self.load(source, stop_event=stop_event)
            except ValueError:
                continue  # a source table the game does not ship
            wanted = {(r.owner, r.field, r.nested, r.many): r for r in incoming[source]}
            for row in loaded.view.rows:
                for reference in self.references(loaded, row.key):
                    relation = reference.relation
                    if (relation.owner, relation.field, relation.nested, relation.many) not in wanted:
                        continue
                    found.setdefault(reference.value, []).append(
                        UsedBy(source, row.key, row.string_key, relation.label))
        if progress is not None:
            progress(len(sources), len(sources), "")
        return {key: tuple(dict.fromkeys(items)) for key, items in found.items()}

    # ----------------------------------------------------------------- layers

    def layer_versions(self, loaded: LoadedTable, key: int) -> tuple[LayerVersion, ...]:
        """The row as each table copy holds it, for the Base / DLC_01 diff."""

        from cdmw.core.structured_binary_editor import parse_pabgh_table

        _fields, member_rules = table_rules(loaded.table, experimental=loaded.experimental)
        versions = []
        for layer in sorted(loaded.layers, key=lambda item: (not item.is_base, item.stem)):
            parsed = parse_pabgh_table(layer.header, payload=layer.body)
            for directory, start, end in parsed.row_spans(len(layer.body)):
                if directory.row_id != int(key):
                    continue
                try:
                    record = decode_record(loaded.table, layer.body[start:end], start=start,
                                           key_width=parsed.key_width, member_rules=member_rules,
                                           key_layout=parsed.key_layout, name=directory.string_key)
                except ValueError:
                    versions.append(LayerVersion(layer.stem, {"(row)": "not readable"}))
                    break
                values: dict[str, object] = {item.name: item.value for item in record.fields
                                             if not isinstance(item.value, bytes)}
                values.update({"/".join(map(str, m.target)): m.value for m in record.members})
                versions.append(LayerVersion(layer.stem, values))
                break
        return tuple(versions)

    # ----------------------------------------------------------------- export

    def export_text(self, loaded: LoadedTable, rows: Sequence[RowView], names: Mapping[int, str], fmt: str) -> str:
        columns = ["key", "string_key", "name", "layer"]
        seen = []
        for row in rows:
            for value in row.values:
                if isinstance(value.target, str) and value.target not in seen:
                    seen.append(value.target)
        columns.extend(seen[:300])
        records = []
        for row in rows:
            record: dict[str, object] = {"key": row.key, "string_key": row.string_key,
                                         "name": names.get(row.key, row.string_key), "layer": badge(row)}
            for value in row.values:
                if isinstance(value.target, str):
                    record[value.target] = value.value
            records.append(record)
        if fmt == "json":
            return to_json(loaded.table, columns, records)
        return to_csv(columns, records)


def write_export(path: Path | str, text: str) -> Path:
    """Write export text atomically to a folder the user chose (never inside the game)."""

    from cdmw.core.atomic_file import atomic_write_text
    from cdmw.core.protected_roots import check_writable

    path = Path(path)
    check_writable(path)
    atomic_write_text(path, text)
    return path


def for_game(game_root: Path | str, *, entries: Optional[Sequence[object]] = None,
             language: str = "eng") -> GameTableRelationService:
    """The service for an installed game; archive entries are scanned once, on first use."""

    from cdmw.core.archive_resident_index import archive_table_files
    from cdmw.services.game_table_edits import STATIC_TABLE_ROOT, archive_table_layers

    text = str(game_root or "").strip()
    if not text:
        # Path("") is the working folder, which would pass the folder check below.
        raise ValueError("Set the game folder in Browse Archives before opening Game Tables.")
    root = Path(text)
    state: dict[str, object] = {
        "entries": tuple(archive_table_files(entries)) if entries else None,
        "static_entries": None,
        "paloc_by_path": None,
    }
    lock = threading.Lock()

    def scan(_root=None):
        with lock:
            if state["entries"] is None:
                from cdmw.core.archive_scan_cache import scan_archive_entries

                state["entries"] = tuple(scan_archive_entries(root))
            return state["entries"]

    def _static_entries(_root=None):
        with lock:
            cached = state["static_entries"]
        if cached is not None:
            return cached
        filtered = tuple(
            e for e in scan()
            if str(e.path).replace("\\", "/").lower().startswith(STATIC_TABLE_ROOT)
        )
        with lock:
            state["static_entries"] = filtered
        return filtered

    def _paloc_map():
        with lock:
            cached = state["paloc_by_path"]
        if cached is not None:
            return cached
        prefix = f"{STRING_ROOT}/"
        mapping = {}
        for e in scan():
            norm = str(e.path).replace("\\", "/").lower()
            if norm.startswith(prefix):
                mapping[norm] = e
        with lock:
            state["paloc_by_path"] = mapping
        return mapping

    def layers(table, stop_event):
        return archive_table_layers(root, table, scan=_static_entries, stop_event=stop_event)

    def texts(category, stop_event):
        from cdmw.core.archive_extraction import read_archive_entry_data
        from cdmw.core.paloc_format import parse_paloc

        found: dict[str, str] = {}
        wanted = [f"{STRING_ROOT}/{language}/{category}.paloc", f"{STRING_ROOT}/{language}/{category}.dlc_01.paloc"]
        by_path = _paloc_map()
        for path in wanted:
            raise_if_cancelled(stop_event, "Reading names was cancelled.")
            entry = by_path.get(path)
            if entry is not None:
                found.update({item.key: item.text for item in parse_paloc(read_archive_entry_data(entry)[0]).entries})
        return found

    def identity(stop_event):
        from cdmw.core.mod_compatibility import game_identity

        return game_identity(root, stop_event=stop_event)

    if not root.is_dir():
        raise ValueError("Set the game folder in Browse Archives before opening Game Tables.")
    return GameTableRelationService(layers, texts=texts, identity=identity, language=language, game_root=root)


__all__ = [
    "BADGE_BASE",
    "BADGE_DLC_ONLY",
    "BADGE_OVERRIDE",
    "GameTableRelationService",
    "LayerVersion",
    "LoadedTable",
    "Reference",
    "UsedBy",
    "badge",
    "for_game",
    "name_category",
    "write_export",
]
