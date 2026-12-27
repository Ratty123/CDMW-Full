"""Closed reads and constrained in-place edits for compact static data tables.

Every table listed in the compact schema decodes through
`cdmw.core.compact_static.read_compact_layout`; this module turns a header/body
pair into keyed records with their top-level fields, and edits only the
fixed-width fields named in `EDITABLE_FIELDS`. An edit keeps every byte length,
so the row directory is unchanged, and each edited row is decoded again with the
closed schema before the result is returned. Nested members (a value inside a
list element, such as one drop entry's chance) are addressed by their path,
for example `("_list", 3, "_percent")`, and editable when `EDITABLE_MEMBERS`
names their owner and member. Units and gameplay meaning are not inferred: a
field is editable because its storage width is proven on every shipped row,
not because its effect in game is known.
"""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from typing import Mapping

from cdmw.core._compact_static_schema import READERS, TABLE_READERS
from cdmw.core.compact_static import read_compact_layout
from cdmw.core.dye_material_tags import DYE_TABLE
from cdmw.core.new_item_record import Cursor, RecordError
from cdmw.core.structured_binary_editor import parse_pabgh_table

# Reader roots that are not whole tables.
_NON_TABLE_KINDS = frozenset({"stockdata"})
# Tables renamed by the October 2026 data update; old archives keep the old stem.
LEGACY_TABLE_STEMS = MappingProxyType({"skillinfo": "skill", "reserveslotinfo": "reserveslot"})

DECODED_TABLES = frozenset(kind for kind in TABLE_READERS if kind not in _NON_TABLE_KINDS)


class StaticTableError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class FieldRule:
    """A typed field or nested member.

    `kind` is "uint", "int" (two's complement), "bool", "float32", or "raw" for an
    experimental value whose number type the schema does not name (a 4-byte read may be
    an integer, a float or a hash). `sentinels` are stored values that stand for "none"
    or "no limit"; bulk arithmetic leaves them alone. A "dye_tag" is a choice ID
    with width zero, handled separately from in-place scalar edits.
    """

    kind: str
    width: int
    minimum: float
    maximum: float
    note: str
    sentinels: tuple = ()
    experimental: bool = False

    def allows(self, value) -> bool:
        """Whether `value` lies between the bounds as the field stores them: float32 keeps
        0.01 as 0.0099999998, and that stored value is still the bound itself."""

        lowest, highest = self.minimum, self.maximum
        if self.kind == "float32":
            lowest, highest = _float32_bounds(lowest, highest)
        return lowest <= value <= highest


@lru_cache(maxsize=1024)
def _float32_bounds(minimum: float, maximum: float) -> tuple[float, float]:
    def nearest(value):
        try:
            return struct.unpack("<f", struct.pack("<f", value))[0]
        except OverflowError:  # past float32 itself
            return value

    return min(minimum, nearest(minimum)), max(maximum, nearest(maximum))


def _uint(width, minimum, maximum, note, sentinels=()):
    return FieldRule("uint", width, minimum, maximum, note, tuple(sentinels))


def _int(width, minimum, maximum, note):
    return FieldRule("int", width, minimum, maximum, note)


def _float(minimum, maximum, note, sentinels=()):
    return FieldRule("float32", 4, minimum, maximum, note, tuple(sentinels))


def _bool(note):
    return FieldRule("bool", 1, 0, 1, note)


def typed_value(rule: FieldRule, raw: int):
    """The stored little-endian integer `raw` read the way `rule` says the value is typed."""

    raw = int(raw)
    if rule.kind == "float32":
        return struct.unpack("<f", raw.to_bytes(4, "little"))[0]
    if rule.kind == "int":
        return int.from_bytes(raw.to_bytes(rule.width, "little"), "little", signed=True)
    return raw


# Widths are the serializer's reads, proven on every decoded shipped row
# (1.0.0.3479 base and DLC). Bounds keep values inside the storage type and
# away from sentinels; they are not gameplay limits.
EDITABLE_FIELDS: Mapping[str, Mapping[str, FieldRule]] = MappingProxyType({
    "inventory": MappingProxyType({
        "_defaultSlotCount": _uint(2, 1, 65535, "Slots a new save starts with (shipped 1-300)."),
        "_maxSlotCount": _uint(2, 1, 65535, "Slot ceiling the bag can grow to (shipped 3-1,400)."),
    }),
    "skill": MappingProxyType({
        "_maxLevel": _uint(4, 1, 1000, "Highest learnable level (shipped 1-30)."),
        "_cooltime": _uint(4, 0, 1_000_000, "Raw cooldown value; units unknown (shipped 0-20)."),
        "_allowSkillWithLowResource": FieldRule("bool", 1, 0, 1, "Allow use without enough resource."),
    }),
    "wantedinfo": MappingProxyType({
        "_increasePrice": _uint(8, 0, 1_000_000_000_000, "Bounty increase per offence (shipped 30-1,500)."),
    }),
    "mercenaryinfo": MappingProxyType({
        "_defaultLimitHireCount": _uint(4, 0, 0xFFFFFFFF, "Default hire limit; 4294967295 on uncapped rows.",
                                        (0xFFFFFFFF,)),
        "_maxLimitHireCount": _uint(4, 0, 0xFFFFFFFF, "Hire limit ceiling; 4294967295 on every shipped row.",
                                    (0xFFFFFFFF,)),
        "_defaultLimitSummonCount": _uint(4, 0, 0xFFFFFFFF, "Default summon limit (shipped 1-50)."),
    }),
    "characterinfo": MappingProxyType({
        "_characterScale": FieldRule("float32", 4, 0.01, 1000.0, "Model scale (shipped 0.06-300)."),
        "_callMercenaryCoolTime": _uint(8, 0, 1_000_000_000, "Raw companion call cooldown (shipped 0-9,000)."),
    }),
    "gameplayvariableinfo": MappingProxyType({
        "_initialVariable": FieldRule("bool", 1, 0, 1, "Initial state of the global gameplay switch."),
    }),
    # Speed Tuning (experimental). 4 bytes on all 14,218 shipped rows (checked 2026-11-20).
    "gimmickinfo": MappingProxyType({
        "_pushObjectSpeedRate": FieldRule("float32", 4, 0.01, 100.0, "Speed rate of a pushed object (shipped 0.6-1)."),
    }),
    # Curated Gameplay Whitelist, second pass (1.0.0.3732 base and DLC, read 2026-11-24). The
    # shipped ranges come from every decoded row; the number type is the serializer's read.
    "iteminfo": MappingProxyType({
        "_maxStackCount": _uint(8, 1, 9_000_000_000_000_000_000,
                                "Largest stack (shipped 1 to 9,000,000,000,000,000,000, the no-limit value).",
                                (9_000_000_000_000_000_000,)),
        "_maxEndurance": _uint(2, 1, 65535, "Durability (shipped 1-65,535; 65,535 looks like no wear).", (65535,)),
    }),
    "storeinfo": MappingProxyType({
        "_sellPercents": _uint(8, 0, 1_000_000, "Raw sell share in millionths (shipped 0-1,000,000)."),
    }),
    "buffinfo": MappingProxyType({
        "_maxLevel": _uint(4, 0, 1000, "Highest buff level (shipped 0-85)."),
    }),
    "statusinfo": MappingProxyType({
        "_isFullRecoverWhenRevived": _bool("Refill this status on revive."),
        "_isResetOnRevive": _bool("Reset this status on revive."),
        "_decreaseOnItemBroken": _bool("Lower this status when an item breaks."),
    }),
    "vehicleinfo": MappingProxyType({
        "_removeFogRadius": _float(0.0, 10_000.0, "Fog-clearing radius around the vehicle (shipped 0-200)."),
        "_checkDistanceToGround": _float(0.0, 1000.0, "Ground distance check (shipped 0-30)."),
    }),
    "houseinfo": MappingProxyType({
        "_overridePlacementLimit": _uint(4, 0, 100_000, "Placement limit override; 0 keeps the default (shipped 0-1,500)."),
    }),
})


# Nested members by (owning class, member). Each width holds at every occurrence in
# every decoded shipped row; ranges stay inside the shipped values' scale.
_PERCENT = "Chance in millionths: 1,000,000 is every time (shipped {})."
EDITABLE_MEMBERS: Mapping[str, Mapping[tuple[str, str], FieldRule]] = MappingProxyType({
    "dropsetinfo": MappingProxyType({
        ("DropInfoData", "_percent"): _uint(8, 0, 1_000_000, _PERCENT.format("100-1,000,000; 17,065 of 21,709 at 1,000,000")),
        ("DropInfoData", "_minValue"): _uint(8, 0, 1_000_000, "Smallest quantity dropped (shipped mostly 1-5)."),
        ("DropInfoData", "_maxValue"): _uint(8, 0, 1_000_000, "Largest quantity dropped (shipped mostly 1-5)."),
    }),
    "characterinfo": MappingProxyType({
        ("CharacterEquipmentData", "_deadDropPercent"): _uint(8, 0, 1_000_000, _PERCENT.format("0-1,000,000, mostly 30,000")),
        ("CharacterEquipmentData", "_throwDropPercent"): _uint(8, 0, 1_000_000, _PERCENT.format("0-1,000,000, mostly 30,000")),
        ("CharacterLevelData", "_experience"): _uint(8, 0, 1_000_000_000, "Raw experience value of this level (shipped 0-500)."),
    }),
    # Speed Tuning (experimental). 4 bytes in all 1,077 list entries of the 351 shipped rows
    # (checked 2026-11-20). Units are not known; -1 on some _maxRotationSpeed entries looks
    # like a sentinel, so it stays outside the range.
    "aimovespeedinfo": MappingProxyType({
        ("AIMoveSpeedData", "_targetMoveSpeed"): FieldRule("float32", 4, 0.01, 500.0, "AI move speed (shipped 0.15-50)."),
        ("AIMoveSpeedData", "_minMoveSpeed"): FieldRule("float32", 4, 0.01, 500.0, "AI minimum move speed (shipped 0.1-40)."),
        ("AIMoveSpeedData", "_maxRotationSpeed"): FieldRule("float32", 4, 0.0, 3600.0, "AI turn speed (shipped 90-360; -1 on a few entries).",
                                                            (-1.0,)),
    }),
    # Curated Gameplay Whitelist, second pass (1.0.0.3732, read 2026-11-24). GraphData and
    # UseResourceStat values are signed: buffs store resource costs such as -10,000.
    "iteminfo": MappingProxyType({
        ("ItemInfo_SharpnessData", "_maxSharpness"): _uint(2, 1, 10_000, "Highest sharpness (shipped 25-100)."),
    }),
    "storeinfo": MappingProxyType({
        ("StockData", "_minPricePercent"): _uint(8, 0, 1_000_000_000, "Raw lowest price share of a stock line (shipped 10,000-200,000,000)."),
        ("StockData", "_maxPricePercent"): _uint(8, 0, 1_000_000_000, "Raw highest price share of a stock line (shipped 10,000-200,000,000)."),
        ("StockData", "_maxRefillCount"): _uint(4, 1, 0xFFFFFFFF, "Restock limit; 4294967295 on uncapped lines.", (0xFFFFFFFF,)),
    }),
    "buffinfo": MappingProxyType({
        ("GraphData", "_minValue"): _int(8, -1_000_000_000_000, 1_000_000_000_000, "Raw value at the lowest level (shipped -10,000 to 0)."),
        ("GraphData", "_maxValue"): _int(8, -1_000_000_000_000, 1_000_000_000_000, "Raw value at the highest level (shipped -10,000 to 0)."),
        ("UseResourceStat", "_varyStatAmount"): _int(8, -1_000_000_000_000, 1_000_000_000_000, "Raw resource change; negative costs (shipped -10,000 to -5,000)."),
    }),
    "skill": MappingProxyType({
        ("GraphData", "_minValue"): _int(8, -1_000_000_000_000, 1_000_000_000_000, "Raw value at the lowest level (shipped 0-10,000,000)."),
        ("GraphData", "_maxValue"): _int(8, -1_000_000_000_000, 1_000_000_000_000, "Raw value at the highest level (shipped 0-30,000,000)."),
        ("GraphData", "_valuePerLevel"): _int(8, -1_000_000_000_000, 1_000_000_000_000, "Raw change per level (shipped 0-1,000,000)."),
        ("UseResourceStat", "_varyStatAmount"): _int(8, -1_000_000_000_000, 1_000_000_000_000, "Raw resource change; negative costs (shipped -1,000 to 0)."),
    }),
    "statchangeinfo": MappingProxyType({
        ("StatChangeRangeData", "_maxStatRate"): _float(0.0, 100.0, "Highest stat rate of a range (shipped 0.333-1)."),
    }),
    "skilltreeinfo": MappingProxyType({
        ("SkillNode", "_skillLevel"): _uint(4, 0, 1000, "Skill level a node gives (shipped 0-1)."),
    }),
    "mercenaryinfo": MappingProxyType({
        ("MercenaryExpandSlotData", "_expandSlotCount"): _uint(8, 0, 1000, "Extra slots an expansion adds (shipped 5-20)."),
    }),
    "royalsupply": MappingProxyType({
        ("RoyalSupplyRandomData", "_count"): _uint(8, 0, 1_000_000_000, "Quantity of a royal supply entry (shipped 100-500)."),
    }),
})


def editable_kinds() -> frozenset[str]:
    return frozenset(EDITABLE_FIELDS) | frozenset(EDITABLE_MEMBERS) | {DYE_TABLE}


# --------------------------------------------------------------------------- experimental scalars

#: Never editable, whatever rules a caller passes: the row's identity.
ALWAYS_LOCKED = frozenset({"_key", "_stringKey", "_staticInfoIndex"})
# "Advanced: All Proven Fixed-Width Scalars (Experimental)" refuses, besides keys, every
# name that reads as a reference, an identifier, a count, an index or an enum/discriminant.
# A re-decode cannot catch a changed reference or a count another field depends on (shop
# stock counts, stock indexes), so such names stay locked even though they are plain reads.
_LOCKED_SUFFIXES = (
    "key", "keyraw", "hash", "info", "infowrapper", "wrapper", "path", "name", "string", "message", "id",
    "texture", "condition", "tag", "index", "count", "type", "flag", "symno", "list", "item", "skill",
    "group", "character", "npc", "faction", "stage", "mission", "quest", "buff", "status", "gimmick",
    "effect", "store", "knowledge", "region", "socket", "prefab", "parent", "child", "sequencer", "no", "actor",
)
_LOCKED_PARTS = ("info", "key", "[", "xxx", "enchantlevel")
_BOOL_PREFIXES = ("_is", "_use", "_has", "_can", "_enable", "_disable", "_check", "_allow", "_need", "_apply",
                  "_show", "_must", "_ignore", "_skip", "_block")


def scalar_locked(name: str) -> bool:
    """True when the experimental scalar rules must leave `name` alone (see `_LOCKED_SUFFIXES`).

    A switch-like name (`_isMoveableInventory`, `_useWagonRoad`) reads as a yes/no about the
    row, not a reference, so only the key and reference parts lock it.
    """

    text = str(name or "")
    folded = text.casefold().lstrip("_")
    if text in ALWAYS_LOCKED or not folded:
        return True
    if any(part in folded for part in _LOCKED_PARTS):
        return True
    if text.startswith(_BOOL_PREFIXES):
        return False
    return folded.endswith(_LOCKED_SUFFIXES) or any(folded.endswith(table) for table in DECODED_TABLES)


def _experimental_rule(name: str, width: int) -> FieldRule:
    """A read the schema proves but does not type. Its number type is unknown at every width
    (4- and 8-byte reads hold floats, float pairs and signed values), so it takes Set only."""

    if width == 1 and str(name).startswith(_BOOL_PREFIXES):
        return FieldRule("bool", 1, 0, 1, "Experimental: a one-byte switch (0 or 1).", (), True)
    return FieldRule("raw", width, 0, (1 << (8 * width)) - 1,
                     f"Experimental: a {width}-byte value whose number type is unknown; only Set is allowed.", (), True)


def _generations(kind):
    """(root program, reader overrides) for every layout `compact_static` reads `kind` with."""

    from cdmw.core import compact_static

    if kind == "dropsetinfo":
        return (
            (compact_static._DROPSET_BASE, {}),
            (compact_static._DROPSET_3663, {}),
            *((program, overrides) for label, program, overrides in compact_static.table_generations("dropsetinfo") if label in compact_static.INDEXED_GENERATIONS),
        )
    return tuple((program, overrides) for _label, program, overrides in compact_static.table_generations(kind))


def _programs(kind):
    """The table root's programs: the schema's, plus the later generations `compact_static` reads."""

    return tuple(program for program, _overrides in _generations(kind))


def _program_ops(program):
    op = program
    while op[0] == "call" or (op[0] == "seq" and len(op) == 2 and op[1][0] == "call"):
        op = READERS[op[1]] if op[0] == "call" else READERS[op[1][1]]
    return op[1:] if op[0] == "seq" else (op,)


_MEMBER_SHAPES: dict = {}


def _shape_token(shape):
    """A hashable stand-in: plain reads compare by value, anything else by identity."""
    return shape if shape[0] == "raw" else (shape[0], id(shape))


def _member_shapes():
    """Every (owner, member) in the schema with the set of its resolved shapes."""

    if _MEMBER_SHAPES:
        return _MEMBER_SHAPES
    from cdmw.core import compact_static

    found: dict[tuple[str, str], set] = _MEMBER_SHAPES
    extra = []
    for generations in compact_static.TABLE_GENERATIONS.values():
        for _label, program, overrides in generations:
            extra.append(program)
            extra.extend(overrides.values())
    for op in (*READERS, *extra):
        stack = [op]
        while stack:
            node = stack.pop()
            if isinstance(node, tuple):
                if node and node[0] == "field":
                    shape = node[3]
                    while shape[0] == "call" or (shape[0] == "seq" and len(shape) == 2):
                        shape = READERS[shape[1]] if shape[0] == "call" else shape[1]
                    found.setdefault((node[1], node[2]), set()).add(_shape_token(shape))
                stack.extend(x for x in node[1:] if isinstance(x, (tuple, MappingProxyType, dict)))
            elif isinstance(node, (dict, MappingProxyType)):
                stack.extend(node.values())
    return found


def _reachable_members(kind):
    """(owner, member) pairs nested anywhere under the table root, top-level fields excluded."""

    found: set[tuple[str, str]] = set()
    for program, overrides in _generations(kind):
        _walk_members(program, overrides, found)
    return found


def _walk_members(program, overrides, found):
    seen_readers: set[int] = set()
    stack: list = []
    for op in _program_ops(program):
        stack.append(op[3] if op[0] == "field" else op)
    while stack:
        node = stack.pop()
        if isinstance(node, (dict, MappingProxyType)):
            stack.extend(node.values())
            continue
        if not isinstance(node, tuple) or not node:
            continue
        code = node[0]
        if code in ("call", "optional"):
            if node[1] not in seen_readers:
                seen_readers.add(node[1])
                stack.append(overrides.get(node[1], READERS[node[1]]))
            continue
        if code == "field":
            found.add((node[1], node[2]))
            stack.append(node[3])
            continue
        stack.extend(child for child in node[1:] if isinstance(child, (tuple, dict, MappingProxyType)))


_SCALAR_CACHE: dict[str, tuple] = {}


def proven_scalar_rules(kind: str) -> tuple[Mapping[str, FieldRule], Mapping[tuple[str, str], FieldRule]]:
    """Experimental rules for every fixed-width scalar the closed schema proves in `kind`.

    Only a read the schema itself names as `("raw", 1|2|4|8)` qualifies; a span's size
    alone does not (an empty list count or an empty text is four bytes too). Keys, string
    keys, list counts, variant tags and presence flags are never plain reads of a field, and
    reference-, count-, index- and type-like names are refused by `scalar_locked`. The
    curated `EDITABLE_FIELDS`/`EDITABLE_MEMBERS` rules replace these where both exist.
    """

    if kind not in DECODED_TABLES:
        raise StaticTableError(f"{kind} has no closed record schema.")
    cached = _SCALAR_CACHE.get(kind)
    if cached is not None:
        return cached
    shapes: dict[str, set] = {}
    for program in _programs(kind):
        parts: dict[str, list] = {}
        for op in _program_ops(program):
            if op[0] == "field":
                parts.setdefault(op[2], []).append(_resolved_shape(op[3]))
        for name, reads in parts.items():
            shapes.setdefault(name, set()).add(tuple(_shape_token(read) for read in reads))
    fields = {}
    for name, reads in shapes.items():
        if len(reads) != 1 or scalar_locked(name):
            continue
        (only,) = reads
        if len(only) == 1 and only[0][0] == "raw" and only[0][1] in (1, 2, 4, 8):
            fields[name] = _experimental_rule(name, only[0][1])
    fields.update(EDITABLE_FIELDS.get(kind, {}))
    member_shapes = _member_shapes()
    members = {}
    for owner, name in _reachable_members(kind):
        known = member_shapes.get((owner, name), set())
        if len(known) != 1 or scalar_locked(name):
            continue
        (shape,) = known
        if shape[0] == "raw" and shape[1] in (1, 2, 4, 8):
            members[(owner, name)] = _experimental_rule(name, shape[1])
    members.update(EDITABLE_MEMBERS.get(kind, {}))
    result = (MappingProxyType(fields), MappingProxyType(members))
    _SCALAR_CACHE[kind] = result
    return result


def table_rules(kind: str, *, experimental: bool = False):
    """(field rules, member rules) for `kind`: the curated whitelist, or the experimental set."""

    if experimental:
        return proven_scalar_rules(kind)
    return EDITABLE_FIELDS.get(kind, MappingProxyType({})), EDITABLE_MEMBERS.get(kind, MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class StaticMember:
    """One editable nested value: `target` is its path ending in the member name."""

    owner: str
    target: tuple
    start: int
    end: int
    value: int
    rule: FieldRule


@dataclass(frozen=True, slots=True)
class StaticField:
    name: str
    shape: str  # "u8", "u16", "u32", "u64", "bytes<N>", "text" or "nested"
    start: int
    end: int
    value: object


@dataclass(frozen=True, slots=True)
class StaticRecord:
    key: int
    name: str
    start: int
    end: int
    fields: tuple[StaticField, ...]
    members: tuple[StaticMember, ...] = ()

    def field(self, name: str) -> StaticField:
        for field in self.fields:
            if field.name == name:
                return field
        raise KeyError(name)


@dataclass(frozen=True, slots=True)
class StaticTable:
    kind: str
    records: tuple[StaticRecord, ...]
    refused: tuple[tuple[int, str], ...]
    row_count: int


@dataclass(frozen=True, slots=True)
class StaticFieldChange:
    key: int
    field: str | tuple
    before: object
    after: object


@dataclass(frozen=True, slots=True)
class TableFieldEdit:
    """One requested value: a whitelisted field or nested member of one row of one table."""

    table: str
    key: int
    target: str | tuple
    value: int | float


@dataclass(frozen=True, slots=True)
class StaticTableEdit:
    kind: str
    header: bytes
    body: bytes
    changes: tuple[StaticFieldChange, ...]


# A table file stem: the table name, optionally a DLC layer suffix. Nothing else, so a
# stem can never carry a path component into an output file name.
_STEM = re.compile(r"[a-z0-9_]+(\.dlc_[0-9]+)?")


def table_kind_for_stem(stem: str) -> str | None:
    """The schema table for a file stem such as `skill` or `skill.dlc_01`."""

    text = str(stem or "").casefold()
    if not _STEM.fullmatch(text):
        return None
    base = text.split(".", 1)[0]
    base = LEGACY_TABLE_STEMS.get(base, base)
    return base if base in DECODED_TABLES else None


def require_table_kind(stem: str) -> str:
    kind = table_kind_for_stem(stem)
    if kind is None:
        raise StaticTableError(f"{stem} has no closed record schema.")
    return kind


def require_same_archive(header_index, body_index) -> None:
    """A pair's halves come from one archive index; DLC layers replace whole pairs."""

    if str(header_index).casefold() != str(body_index).casefold():
        raise StaticTableError("A static table's header and body must come from the same archive.")


def _resolved_shape(op):
    while op[0] == "call" or (op[0] == "seq" and len(op) == 2):
        op = READERS[op[1]] if op[0] == "call" else op[1]
    return op


def root_ops(kind):
    """The table root's operations, stepping through a root that only calls another reader."""
    op = READERS[TABLE_READERS[kind]]
    while op[0] == "seq" and len(op) == 2 and op[1][0] == "call":
        op = READERS[op[1][1]]
    return op[1:] if op[0] == "seq" else (op,)


@lru_cache(maxsize=None)
def _top_level_shapes(kind):
    """Each top-level member's consecutive reads; some members are two or more reads. A field a
    later generation adds or reshapes takes that generation's reads. The schema is fixed, so one
    answer serves every row; callers only read it."""
    shapes = {}
    for program in _programs(kind):
        reads = {}
        for op in _program_ops(program):
            if op[0] == "field":
                reads.setdefault(op[2], []).append(_resolved_shape(op[3]))
        shapes.update(reads)
    return shapes


def _text(data):
    """A u32 length and UTF-8 text whose span the closed schema already bounded."""
    cursor = Cursor(data)
    return cursor.take(cursor.count(limit=len(data))).decode("utf-8")


def _field_value(parts, data):
    if len(parts) > 1:
        widths = [part[1] if part[0] == "raw" else None for part in parts]
        if None in widths or sum(widths) != len(data) or any(w not in (1, 2, 4, 8) for w in widths):
            return "nested", len(data)
        values, at = [], 0
        for width in widths:
            values.append(int.from_bytes(data[at:at + width], "little"))
            at += width
        return "+".join(f"u{w * 8}" for w in widths), tuple(values)
    shape = parts[0]
    if shape[0] == "raw" and len(data) in (1, 2, 4, 8):
        return f"u{len(data) * 8}", int.from_bytes(data, "little")
    if shape[0] == "raw":
        return f"bytes<{len(data)}>", data.hex()
    if shape[0] == "text":
        return "text", _text(data)
    return "nested", len(data)


def decode_record(kind: str, raw: bytes, *, start: int = 0, key_width: int = 4, name: str = "",
                  key_layout: str | None = None, member_rules: Mapping | None = None) -> StaticRecord:
    """One row's fields; `members` lists the nested values `member_rules` (default: the
    curated `EDITABLE_MEMBERS`) can edit."""

    if kind not in DECODED_TABLES:
        raise StaticTableError(f"{kind} has no closed record schema.")
    layout = read_compact_layout(raw, kind, key_layout=key_layout)
    shapes = _top_level_shapes(kind)
    fields = []
    for field_name, span in layout.fields.items():
        shape_name, value = _field_value(shapes.get(field_name, [("nested",)]), raw[span.start:span.end])
        fields.append(StaticField(field_name, shape_name, start + span.start, start + span.end, value))
    fields.sort(key=lambda field: field.start)
    resolved_name = _text(layout.data("_stringKey")) if "_stringKey" in layout.fields else str(name or "")
    rules = EDITABLE_MEMBERS.get(kind, {}) if member_rules is None else member_rules
    members = tuple(
        StaticMember(m.owner, tuple(m.path) + (m.name,), start + m.span.start, start + m.span.end,
                     int.from_bytes(raw[m.span.start:m.span.end], "little"), rules[(m.owner, m.name)])
        for m in layout.members if (m.owner, m.name) in rules and m.span.size == rules[(m.owner, m.name)].width)
    return StaticRecord(layout.integer("_key", width=key_width), resolved_name, start, start + len(raw), tuple(fields), members)


def decode_static_table(kind: str, header: bytes, body: bytes, *,
                        member_rules: Mapping | None = None, stop_event=None) -> StaticTable:
    """Decode every row; rows the closed schema refuses are reported, not guessed.

    `stop_event` is checked every 2,048 rows (RunCancelled), for the largest tables."""

    if kind not in DECODED_TABLES:
        raise StaticTableError(f"{kind} has no closed record schema.")
    table = parse_pabgh_table(bytes(header), payload=bytes(body))
    records, refused = [], []
    spans = table.row_spans(len(body))
    for index, (directory, start, end) in enumerate(spans):
        if stop_event is not None and index % 2048 == 0 and stop_event.is_set():
            from cdmw.domain.cancellation import raise_if_cancelled

            raise_if_cancelled(stop_event, f"Reading {kind} was cancelled.")
        try:
            record = decode_record(
                kind,
                body[start:end],
                start=start,
                key_width=table.key_width,
                name=directory.string_key,
                key_layout=table.key_layout,
                member_rules=member_rules,
            )
            # Composite-key tables keep only the leading u32 in row_id.
            if record.key != int.from_bytes(directory.key or directory.row_id.to_bytes(table.key_width, "little"), "little"):
                raise RecordError("The row's inline key differs from its directory key.")
        except (RecordError, StaticTableError, UnicodeDecodeError) as exc:
            refused.append((directory.row_id, str(exc)))
            continue
        records.append(record)
    return StaticTable(kind, tuple(records), tuple(refused), len(spans))


def _encode(rule: FieldRule, value) -> tuple[bytes, object]:
    if rule.kind == "float32":
        number = float(value)
        if not math.isfinite(number) or not rule.allows(number):
            raise StaticTableError(f"{number} is outside {rule.minimum}-{rule.maximum}.")
        return struct.pack("<f", number), struct.unpack("<f", struct.pack("<f", number))[0]
    if isinstance(value, bool):
        value = int(value)
    if not isinstance(value, int):
        raise StaticTableError(f"{value!r} is not an integer.")
    if not rule.minimum <= value <= rule.maximum:
        raise StaticTableError(f"{value} is outside {int(rule.minimum)}-{int(rule.maximum)}.")
    try:
        return value.to_bytes(rule.width, "little", signed=rule.kind == "int"), value
    except OverflowError as exc:
        raise StaticTableError(f"{value} does not fit in {rule.width} bytes.") from exc


def _current(rule: FieldRule, data: bytes):
    if rule.kind == "float32":
        return struct.unpack("<f", data)[0]
    return int.from_bytes(data, "little", signed=rule.kind == "int")


def _member_target(kind, layout, target, member_rules, key):
    found = [m for m in layout.members if tuple(m.path) + (m.name,) == tuple(target)]
    if len(found) != 1:
        raise StaticTableError(f"{kind} row {key} has {len(found)} values at {target}; exactly one is required.")
    member = found[0]
    rule = member_rules.get((member.owner, member.name))
    if rule is None:
        raise StaticTableError(f"{kind} {member.owner}.{member.name} is not an editable field.")
    if member.span.size != rule.width:
        raise StaticTableError(f"{kind} {member.owner}.{member.name} does not have the proven {rule.width}-byte width.")
    return rule, member.span


def apply_field_edits(
    kind: str,
    header: bytes,
    body: bytes,
    edits: Mapping[tuple[int, str], object],
    *,
    field_rules: Mapping[str, FieldRule] | None = None,
    member_rules: Mapping[tuple[str, str], FieldRule] | None = None,
) -> StaticTableEdit:
    """Rewrite whitelisted fixed-width fields in place and prove nothing else moved.

    `field_rules`/`member_rules` replace the curated whitelist, for example with
    `proven_scalar_rules(kind)`; `ALWAYS_LOCKED` names stay refused either way.
    """

    rules = EDITABLE_FIELDS.get(kind, {}) if field_rules is None else field_rules
    member_rules = EDITABLE_MEMBERS.get(kind, {}) if member_rules is None else member_rules
    if not rules and not member_rules:
        raise StaticTableError(f"{kind} has no editable fields.")
    if not edits:
        raise StaticTableError("No edits were requested.")
    for (_key, field) in edits:
        name = field if isinstance(field, str) else (field[-1] if field else "")
        if name in ALWAYS_LOCKED:
            raise StaticTableError(f"{kind}.{name} identifies the row and cannot be edited.")
    table = parse_pabgh_table(bytes(header), payload=bytes(body))
    spans, keys, ambiguous = {}, {}, set()
    for directory, start, end in table.row_spans(len(body)):
        if directory.row_id in spans:
            ambiguous.add(directory.row_id)
        spans[directory.row_id] = (start, end)
        keys[directory.row_id] = directory.key or directory.row_id.to_bytes(table.key_width, "little")
    edited = bytearray(body)
    changes, rows = [], {}
    for (key, field), value in sorted(edits.items(), key=lambda item: (item[0][0], str(item[0][1]))):
        rule = rules.get(field) if isinstance(field, str) else None
        if rule is None and not isinstance(field, tuple):
            raise StaticTableError(f"{kind}.{field} is not an editable field.")
        if key not in spans:
            raise StaticTableError(f"{kind} has no row with key {key}.")
        if key in ambiguous:
            raise StaticTableError(f"{kind} lists key {key} more than once.")
        start, end = spans[key]
        layout = read_compact_layout(bytes(body[start:end]), kind, key_layout=table.key_layout)
        if layout.data("_key") != keys[key]:
            raise StaticTableError(f"{kind} row {key} carries a different inline key; the header does not match the body.")
        if isinstance(field, tuple):
            rule, span = _member_target(kind, layout, field, member_rules, key)
        else:
            span = layout.fields.get(field)
            if span is None or span.size != rule.width:
                raise StaticTableError(f"{kind}.{field} does not have the proven {rule.width}-byte width in row {key}.")
        payload, stored = _encode(rule, value)
        before = _current(rule, layout.raw[span.start:span.end])
        edited[start + span.start:start + span.end] = payload
        rows.setdefault(key, []).append((start + span.start, start + span.end))
        changes.append(StaticFieldChange(key, field, before, stored))
    if kind == "inventory":
        for key in rows:
            start, end = spans[key]
            layout = read_compact_layout(bytes(edited[start:end]), kind, key_layout=table.key_layout)
            if layout.integer("_defaultSlotCount", width=2) > layout.integer("_maxSlotCount", width=2):
                raise StaticTableError(f"Inventory {key}: default slots exceed the maximum.")
    for key, ranges in rows.items():
        start, end = spans[key]
        read_compact_layout(bytes(edited[start:end]), kind, key_layout=table.key_layout)
        for position in range(start, end):
            if edited[position] != body[position] and not any(lo <= position < hi for lo, hi in ranges):
                raise StaticTableError(f"Edit of row {key} changed bytes outside its fields.")
    return StaticTableEdit(kind, bytes(header), bytes(edited), tuple(changes))


__all__ = [
    "ALWAYS_LOCKED",
    "DECODED_TABLES",
    "EDITABLE_FIELDS",
    "EDITABLE_MEMBERS",
    "StaticMember",
    "editable_kinds",
    "FieldRule",
    "proven_scalar_rules",
    "scalar_locked",
    "table_rules",
    "typed_value",
    "LEGACY_TABLE_STEMS",
    "StaticField",
    "StaticFieldChange",
    "StaticRecord",
    "StaticTable",
    "StaticTableEdit",
    "StaticTableError",
    "TableFieldEdit",
    "apply_field_edits",
    "decode_record",
    "decode_static_table",
    "require_same_archive",
    "require_table_kind",
    "root_ops",
    "table_kind_for_stem",
]
