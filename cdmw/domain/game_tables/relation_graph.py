"""Relations between gameplay tables, read from the closed schema, and table export rules.

The serializer stores a reference to another table's row as that row's key. The schema
names such a field after its target (`_itemInfo`, `_storeInfo`, `_completeStageInfo`,
`_itemInfoWrapper`, `_parentSkill`), so a relation is inferred when a field's name ends in
a table's name and its read is exactly as wide as that table's `_key`. A list whose
elements have that width (`_skillInfoList`) refers to many rows. Inferred relations are
leads: a value is only offered as a link when it resolves to a row of the target table,
and no relation is ever used to change data. Names that end in a table's name for another
reason, or references stored at another width, are not found.

`to_csv`/`to_json` turn rows into export text deterministically; CSV cells that a
spreadsheet would run as a formula are quoted with a leading apostrophe.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from types import MappingProxyType
from typing import Iterable, Mapping, Sequence

from cdmw.core._compact_static_schema import READERS, TABLE_READERS
from cdmw.core.static_table_records import (
    DECODED_TABLES,
    LEGACY_TABLE_STEMS,
    _generations,
    _program_ops,
)

#: Legacy names a field may still use for a renamed table.
_ALIASES = MappingProxyType({**{old: new for old, new in LEGACY_TABLE_STEMS.items()}})
_STRIP = ("wrapper",)
_LIST_SUFFIX = "list"
#: References the names do not reveal: (owner, field) -> target table. A drop entry (in drop
#: sets, shop stock and item use) names the item it gives in a u64; when the entry gives
#: something else the value simply does not resolve to an item.
DECLARED = MappingProxyType({("DropInfoData", "_keyRaw"): "iteminfo"})


@dataclass(frozen=True, slots=True)
class Relation:
    """`source` rows refer to `target` rows through `owner.field` (a top-level field when
    `nested` is false); `many` for a list of keys."""

    source: str
    owner: str
    field: str
    target: str
    width: int
    nested: bool = False
    many: bool = False

    @property
    def label(self) -> str:
        return self.field if not self.nested else f"{self.owner}.{self.field}"


@dataclass(frozen=True, slots=True)
class RelationGraph:
    forward: Mapping[str, tuple[Relation, ...]]
    reverse: Mapping[str, tuple[Relation, ...]]

    def from_table(self, table: str) -> tuple[Relation, ...]:
        return self.forward.get(table, ())

    def into_table(self, table: str) -> tuple[Relation, ...]:
        return self.reverse.get(table, ())


def key_width(table: str) -> int:
    """The byte width of `table`'s `_key` read (0 when it has none)."""

    for op in READERS[TABLE_READERS[table]][1:]:
        if isinstance(op, tuple) and op[:1] == ("field",) and op[2] == "_key":
            shape = _resolved(op[3])
            return shape[1] if shape[0] == "raw" else 0
    return 0


def _resolved(op):
    while op[0] == "call" or (op[0] == "seq" and len(op) == 2):
        op = READERS[op[1]] if op[0] == "call" else op[1]
    return op


def target_of(name: str, tables: Iterable[str] = DECODED_TABLES) -> str | None:
    """The table a field name refers to by its ending, the longest match first."""

    folded = str(name or "").lstrip("_").casefold()
    for suffix in _STRIP:
        if folded.endswith(suffix) and len(folded) > len(suffix):
            folded = folded[: -len(suffix)]
    names = {*tables, *_ALIASES}
    found = sorted((table for table in names if folded.endswith(table) and folded != ""), key=len, reverse=True)
    if not found:
        return None
    target = _ALIASES.get(found[0], found[0])
    return target if target in tables else None


def _reference_shape(shape, width):
    """(is a reference, is a list) for a resolved read of `width`-byte keys."""

    if shape == ("raw", width):
        return True, False
    if shape[0] == "array" and shape[1] == 4:
        element = _resolved(shape[2])
        return element == ("raw", width), element == ("raw", width)
    return False, False


def _fields_of(table: str):
    """(owner, name, resolved shape, nested) for every field the newest layout reaches."""

    program, overrides = _generations(table)[-1]
    seen_readers: set[int] = set()
    top_names = set()
    out = []
    stack = []
    for op in _program_ops(program):
        if isinstance(op, tuple) and op[:1] == ("field",):
            top_names.add(op[2])
            out.append((op[1], op[2], _resolved(op[3]), False))
            stack.append(op[3])
        else:
            stack.append(op)
    while stack:
        node = stack.pop()
        if isinstance(node, Mapping):
            stack.extend(node.values())
            continue
        if not isinstance(node, tuple) or not node:
            continue
        if node[0] in ("call", "optional"):
            if node[1] not in seen_readers:
                seen_readers.add(node[1])
                stack.append(overrides.get(node[1], READERS[node[1]]))
            continue
        if node[0] == "field":
            out.append((node[1], node[2], _resolved(node[3]), True))
            stack.append(node[3])
            continue
        stack.extend(child for child in node[1:] if isinstance(child, (tuple, Mapping)))
    return out


def relations_from(table: str, tables: Iterable[str] = DECODED_TABLES) -> tuple[Relation, ...]:
    tables = frozenset(tables)
    found: dict[tuple, Relation] = {}
    for owner, name, shape, nested in _fields_of(table):
        if name in ("_key", "_stringKey"):
            continue
        declared = DECLARED.get((owner, name))
        if declared is not None and declared in tables and shape[0] == "raw" and shape[1] >= key_width(declared):
            found.setdefault((owner, name, nested), Relation(table, owner, name, declared, shape[1], nested, False))
            continue
        folded = name.lstrip("_").casefold()
        candidate = name[: -len(_LIST_SUFFIX)] if folded.endswith(_LIST_SUFFIX) and shape[0] == "array" else name
        target = target_of(candidate, tables)
        if target is None:
            continue
        width = key_width(target)
        if not width:
            continue
        is_reference, many = _reference_shape(shape, width)
        if not is_reference:
            continue
        relation = Relation(table, owner, name, target, width, nested, many)
        found.setdefault((owner, name, nested), relation)
    return tuple(sorted(found.values(), key=lambda r: (r.nested, r.owner, r.field)))


_GRAPH: dict[frozenset, RelationGraph] = {}


def relation_graph(tables: Iterable[str] = DECODED_TABLES) -> RelationGraph:
    """Every inferred relation between `tables` (cached; the schema is fixed per build of CDMW)."""

    key = frozenset(tables)
    cached = _GRAPH.get(key)
    if cached is not None:
        return cached
    forward, reverse = {}, {}
    for table in sorted(key):
        relations = relations_from(table, key)
        if relations:
            forward[table] = relations
        for relation in relations:
            reverse.setdefault(relation.target, []).append(relation)
    graph = RelationGraph(MappingProxyType(forward), MappingProxyType({k: tuple(v) for k, v in reverse.items()}))
    _GRAPH[key] = graph
    return graph


# --------------------------------------------------------------------------- export

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        text = repr(value)
    elif isinstance(value, (list, tuple)):
        text = " ".join(str(item) for item in value)
    else:
        text = str(value)
    if text.startswith(_FORMULA_START) and not _is_number(text):
        return "'" + text
    return text


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def to_csv(columns: Sequence[str], rows: Iterable[Mapping[str, object]]) -> str:
    """Rows as CSV text with a header; missing cells are empty."""

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(list(columns))
    for row in rows:
        writer.writerow([_cell(row.get(column)) for column in columns])
    return buffer.getvalue()


def to_json(table: str, columns: Sequence[str], rows: Iterable[Mapping[str, object]]) -> str:
    """Rows as a JSON document: `{"table", "columns", "rows": [{column: value}]}`."""

    document = {"table": table, "columns": list(columns),
                "rows": [{column: _plain(row.get(column)) for column in columns} for row in rows]}
    return json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def _plain(value):
    if isinstance(value, tuple):
        return [_plain(item) for item in value]
    if isinstance(value, float) and value != value:
        return None
    return value


__all__ = ["DECLARED", "Relation", "RelationGraph", "key_width", "relation_graph", "relations_from", "target_of", "to_csv",
           "to_json"]
