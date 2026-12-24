"""`cdmw_cdpatch_v1`: the strict, data-only wire format of a `.cdpatch` recipe.

A recipe is deterministic UTF-8 JSON. Selectors, predicates and operations are closed
enums; there is no expression language, so nothing in a recipe is ever evaluated as
code. Every object accepts exactly the keys this module names: an unknown key, an
unknown operation (`eval`, `script`, `formula` ...), a string where a number belongs,
`NaN`/`Infinity`, a boolean used as a number or a duplicated JSON key is refused, never
ignored. A target that names a row's identity (`_key`, `_stringKey`) is refused here;
whether any other target is editable is the compiler's decision, against the closed
table schema. `schemas/cdpatch.v1.json` publishes the same contract as JSON Schema; the
enums below are the runtime authority and a test keeps the two equal.

Targets and predicate fields take two forms:

- a top-level field name, ``"_maxStackCount"``, or a field path whose first segment is a
  field name (it starts with ``_``): ``["_dropInfoList", "*", "_percent"]``, where ``"*"``
  matches any list index and an integer matches one index;
- an owner path, ``["DropInfoData", "*", "_percent"]``: the first segment is the class
  that owns the member (it does not start with ``_``), and the path means that member of
  every element of that class anywhere in the row. Owner paths have exactly three segments.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from typing import Collection, Mapping

FORMAT = "cdmw_cdpatch_v1"
MAX_BYTES = 4 * 1024 * 1024
MAX_RULES = 10_000
MAX_APPENDS = 10_000
MAX_PREDICATES = 32
MAX_IN_VALUES = 4096
MAX_TEXT = 512
MAX_FACTOR = 1_000_000
MAX_MAGNITUDE = 1e18
MAX_JSON_DEPTH = 12

SELECTOR_KINDS = ("row", "query")
PREDICATE_OPS = ("eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in", "between", "prefix", "contains")
NUMERIC_PREDICATE_OPS = ("gt", "gte", "lt", "lte", "between")
TEXT_PREDICATE_OPS = ("prefix", "contains")
OPERATION_OPS = ("set", "multiply", "add", "clamp")
RELATIVE_OPS = ("multiply", "add", "clamp")
ROUNDING = ("nearest", "floor", "ceil", "none")
LAYERS = ("active",)
VANILLA_POLICIES = ("rebase_if_relative", "warn", "force")
#: DMM V3 operations a recipe may delegate, by target file: (intent op, intent field).
DMM_APPEND_FILES = {
    "storeinfo.pabgb": ("array_append", "stock_data_list"),
    "itemgroupinfo.pabgb": ("array_append", "item_info_list"),
    "character/bin__/partprefabtable.pappt": ("list_append", "primary"),
}
PART_VALUE_KEYS = frozenset({"key_a", "key_b", "key_c", "bool_flag", "asset_id", "flag", "children"})
IDENTITY_FIELDS = frozenset({"_key", "_stringKey"})
WILDCARD = "*"

_TOP_KEYS = ("format", "id", "title", "author", "version", "authored_game_build", "description",
             "experimental_scalars", "rules", "dmm_appends")
_TOP_REQUIRED = frozenset({"format", "id", "rules"})
_TOP_TEXT = ("title", "author", "version", "authored_game_build", "description")
_RULE_KEYS = ("id", "table", "layer", "selector", "target", "operation", "expected_before", "on_vanilla_change")
_RULE_REQUIRED = frozenset({"id", "table", "selector", "target", "operation"})
_OPERATION_KEYS = {
    "set": ({"op", "value"}, {"op", "value"}),
    "multiply": ({"op", "factor"}, {"op", "factor", "round", "min", "max"}),
    "add": ({"op", "amount"}, {"op", "amount", "round", "min", "max"}),
    "clamp": ({"op"}, {"op", "min", "max"}),
}
_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_RULE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_TABLE = re.compile(r"[a-z0-9_]{1,64}")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}(\[[0-9]{1,3}\])?")
_ROW_KEY = re.compile(r"(0|[1-9][0-9]{0,19})")
#: JSON can spell one (`"\ud800"`), but no UTF-8 file or digest can hold it.
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


class CdpatchError(ValueError):
    """A recipe that is not valid `cdmw_cdpatch_v1`; `where` is the JSON path of the fault."""

    def __init__(self, message: str, where: str = "$"):
        super().__init__(f"{where}: {message}")
        self.where = where
        self.detail = message


@dataclass(frozen=True, slots=True)
class Predicate:
    field: str | tuple
    op: str
    value: object


@dataclass(frozen=True, slots=True)
class Selector:
    kind: str
    key: int | None = None
    string_key: str | None = None
    where: tuple[Predicate, ...] = ()


@dataclass(frozen=True, slots=True)
class Operation:
    op: str
    value: int | float | None = None
    factor: int | float | None = None
    amount: int | float | None = None
    minimum: int | float | None = None
    maximum: int | float | None = None
    round: str = "nearest"

    @property
    def relative(self) -> bool:
        return self.op in RELATIVE_OPS


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    table: str
    selector: Selector
    target: str | tuple
    operation: Operation
    layer: str = "active"
    expected_before: object = None
    on_vanilla_change: str = "rebase_if_relative"


@dataclass(frozen=True, slots=True)
class DmmAppend:
    id: str
    file: str
    intent: Mapping = field(hash=False, compare=True)


@dataclass(frozen=True, slots=True)
class Recipe:
    id: str
    rules: tuple[Rule, ...]
    title: str = ""
    author: str = ""
    version: str = ""
    authored_game_build: str = ""
    description: str = ""
    experimental_scalars: bool = False
    dmm_appends: tuple[DmmAppend, ...] = ()
    format: str = FORMAT

    def tables(self) -> frozenset[str]:
        return frozenset(rule.table for rule in self.rules)


# --------------------------------------------------------------------------- reading


def loads_recipe(data: bytes | str, *, tables: Collection[str] | None = None) -> Recipe:
    """Parse `.cdpatch` text (UTF-8, a BOM allowed) with every JSON hole closed."""

    if isinstance(data, str):
        raw = data.encode("utf-8")
    else:
        raw = bytes(data)
    if len(raw) > MAX_BYTES:
        raise CdpatchError(f"A recipe is limited to {MAX_BYTES // (1024 * 1024)} MiB.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CdpatchError(f"A recipe must be UTF-8 text ({exc}).") from exc
    try:
        document = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_no_constant)
    except CdpatchError:
        raise
    except (ValueError, RecursionError) as exc:
        raise CdpatchError(f"A recipe must be JSON ({exc}).") from exc
    return parse_recipe(document, tables=tables)


def _unique_object(pairs):
    seen = {}
    for name, value in pairs:
        if name in seen:
            raise CdpatchError(f"The key {name!r} appears twice in one object.")
        seen[name] = value
    return seen


def _no_constant(name):
    raise CdpatchError(f"{name} is not a number a recipe may use.")


def parse_recipe(document: object, *, tables: Collection[str] | None = None) -> Recipe:
    """A validated `Recipe` from decoded JSON; `tables`, when given, are the table names allowed."""

    top = _object(document, "$", _TOP_KEYS, _TOP_REQUIRED)
    if top["format"] != FORMAT:
        raise CdpatchError(f"format must be {FORMAT!r}.", "$.format")
    recipe_id = _identifier(top["id"], "$.id", _ID, "lowercase letters, digits, '.', '_' and '-'")
    texts = {name: _text(top.get(name, ""), f"$.{name}") for name in _TOP_TEXT}
    experimental = top.get("experimental_scalars", False)
    if not isinstance(experimental, bool):
        raise CdpatchError("must be true or false.", "$.experimental_scalars")
    rules_document = top["rules"]
    if not isinstance(rules_document, list):
        raise CdpatchError("must be a list.", "$.rules")
    if len(rules_document) > MAX_RULES:
        raise CdpatchError(f"A recipe holds at most {MAX_RULES:,} rules.", "$.rules")
    rules, seen = [], set()
    for index, item in enumerate(rules_document):
        rule = _rule(item, f"$.rules[{index}]", tables)
        if rule.id in seen:
            raise CdpatchError(f"The rule id {rule.id!r} is used twice.", f"$.rules[{index}].id")
        seen.add(rule.id)
        rules.append(rule)
    appends_document = top.get("dmm_appends", [])
    if not isinstance(appends_document, list):
        raise CdpatchError("must be a list.", "$.dmm_appends")
    if len(appends_document) > MAX_APPENDS:
        raise CdpatchError(f"A recipe holds at most {MAX_APPENDS:,} DMM appends.", "$.dmm_appends")
    appends = []
    for index, item in enumerate(appends_document):
        append = _append(item, f"$.dmm_appends[{index}]")
        if append.id in seen:
            raise CdpatchError(f"The id {append.id!r} is used twice.", f"$.dmm_appends[{index}].id")
        seen.add(append.id)
        appends.append(append)
    if not rules and not appends:
        raise CdpatchError("A recipe needs at least one rule or DMM append.", "$.rules")
    return Recipe(recipe_id, tuple(rules), experimental_scalars=experimental, dmm_appends=tuple(appends), **texts)


def _object(value, where, allowed, required):
    if not isinstance(value, dict):
        raise CdpatchError("must be an object.", where)
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise CdpatchError(f"unknown key(s) {', '.join(map(repr, unknown))}; a recipe holds data, not code.", where)
    missing = sorted(set(required) - set(value))
    if missing:
        raise CdpatchError(f"missing key(s) {', '.join(map(repr, missing))}.", where)
    return value


def _identifier(value, where, pattern, rule_text):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise CdpatchError(f"must be 1-64 characters: {rule_text}.", where)
    return value


def _text(value, where):
    if not isinstance(value, str) or len(value) > MAX_TEXT or any(ord(c) < 32 and c not in "\t\n" for c in value):
        raise CdpatchError(f"must be text of at most {MAX_TEXT} characters.", where)
    if _LONE_SURROGATE.search(value):
        raise CdpatchError("holds half a character, which cannot be written as UTF-8.", where)
    return value


def _number(value, where, *, magnitude=MAX_MAGNITUDE):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CdpatchError("must be a number.", where)
    if isinstance(value, float) and not math.isfinite(value):
        raise CdpatchError("must be a finite number.", where)
    if abs(value) > magnitude and not (isinstance(value, int) and 0 <= value < (1 << 64)):
        raise CdpatchError(f"must be at most {magnitude:g} in size.", where)
    return value


def _rule(value, where, tables):
    item = _object(value, where, _RULE_KEYS, _RULE_REQUIRED)
    rule_id = _identifier(item["id"], f"{where}.id", _RULE_ID, "letters, digits, '.', '_' and '-'")
    table = item["table"]
    if not isinstance(table, str) or not _TABLE.fullmatch(table):
        raise CdpatchError("must be a table name such as 'iteminfo'.", f"{where}.table")
    if tables is not None and table not in tables:
        raise CdpatchError(f"{table!r} is not a table CDMW has a closed schema for.", f"{where}.table")
    layer = item.get("layer", "active")
    if layer not in LAYERS:
        raise CdpatchError(f"must be one of {', '.join(LAYERS)}.", f"{where}.layer")
    selector = _selector(item["selector"], f"{where}.selector")
    target = _target(item["target"], f"{where}.target", writing=True)
    operation = _operation(item["operation"], f"{where}.operation")
    policy = item.get("on_vanilla_change", "rebase_if_relative")
    if policy not in VANILLA_POLICIES:
        raise CdpatchError(f"must be one of {', '.join(VANILLA_POLICIES)}.", f"{where}.on_vanilla_change")
    expected = _expected(item.get("expected_before"), f"{where}.expected_before", selector)
    return Rule(rule_id, table, selector, target, operation, layer, expected, policy)


def _selector(value, where):
    if not isinstance(value, dict) or value.get("kind") not in SELECTOR_KINDS:
        raise CdpatchError(f"must be an object whose kind is one of {', '.join(SELECTOR_KINDS)}.", where)
    if value["kind"] == "row":
        item = _object(value, where, ("kind", "key", "string_key"), {"kind", "key"})
        key = item["key"]
        if isinstance(key, bool) or not isinstance(key, int) or not 0 <= key < (1 << 64):
            raise CdpatchError("must be a whole row key.", f"{where}.key")
        string_key = item.get("string_key")
        if string_key is not None:
            string_key = _text(string_key, f"{where}.string_key")
        return Selector("row", key=key, string_key=string_key)
    item = _object(value, where, ("kind", "where"), {"kind", "where"})
    predicates = item["where"]
    if not isinstance(predicates, list) or len(predicates) > MAX_PREDICATES:
        raise CdpatchError(f"must be a list of at most {MAX_PREDICATES} predicates.", f"{where}.where")
    return Selector("query", where=tuple(_predicate(p, f"{where}.where[{i}]") for i, p in enumerate(predicates)))


def _predicate(value, where):
    item = _object(value, where, ("field", "op", "value"), {"field", "op", "value"})
    op = item["op"]
    if op not in PREDICATE_OPS:
        raise CdpatchError(f"unknown predicate {op!r}; use one of {', '.join(PREDICATE_OPS)}.", f"{where}.op")
    target = _target(item["field"], f"{where}.field", writing=False)
    raw = item["value"]
    if op in ("in", "not_in"):
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_IN_VALUES:
            raise CdpatchError(f"must be a list of 1-{MAX_IN_VALUES} values.", f"{where}.value")
        values = tuple(_scalar(v, f"{where}.value[{i}]") for i, v in enumerate(raw))
        if len({isinstance(v, str) for v in values}) != 1:
            raise CdpatchError("must hold only numbers or only text.", f"{where}.value")
        return Predicate(target, op, values)
    if op == "between":
        if not isinstance(raw, list) or len(raw) != 2:
            raise CdpatchError("must be [low, high].", f"{where}.value")
        low, high = (_number(v, f"{where}.value[{i}]") for i, v in enumerate(raw))
        if low > high:
            raise CdpatchError("low must not exceed high.", f"{where}.value")
        return Predicate(target, op, (low, high))
    if op in TEXT_PREDICATE_OPS:
        return Predicate(target, op, _text(raw, f"{where}.value"))
    if op in NUMERIC_PREDICATE_OPS:
        return Predicate(target, op, _number(raw, f"{where}.value"))
    return Predicate(target, op, _scalar(raw, f"{where}.value"))


def _scalar(value, where):
    if isinstance(value, str):
        return _text(value, where)
    return _number(value, where)


def _target(value, where, *, writing):
    if isinstance(value, str):
        if not _NAME.fullmatch(value) or not value.startswith("_"):
            raise CdpatchError("must be a field name such as '_maxStackCount'.", where)
        if writing and value in IDENTITY_FIELDS:
            raise CdpatchError(f"{value} identifies the row; keys are never edited.", where)
        return value
    if not isinstance(value, list) or not 2 <= len(value) <= 12:
        raise CdpatchError("must be a field name or a path of 2-12 segments.", where)
    path = []
    for index, segment in enumerate(value):
        if segment == WILDCARD:
            path.append(WILDCARD)
        elif isinstance(segment, bool):
            raise CdpatchError("a path segment is a name, an index or '*'.", f"{where}[{index}]")
        elif isinstance(segment, int):
            if not 0 <= segment <= 65535:
                raise CdpatchError("an index must be 0-65535.", f"{where}[{index}]")
            path.append(segment)
        elif isinstance(segment, str) and _NAME.fullmatch(segment):
            path.append(segment)
        else:
            raise CdpatchError("a path segment is a name, an index or '*'.", f"{where}[{index}]")
    if not isinstance(path[-1], str) or path[-1] == WILDCARD or not path[-1].startswith("_"):
        raise CdpatchError("a path ends with a member name such as '_percent'.", where)
    first = path[0]
    if not isinstance(first, str) or first == WILDCARD:
        raise CdpatchError("a path starts with a field name or an owner class.", where)
    if not first.startswith("_") and (len(path) != 3 or path[1] != WILDCARD):
        raise CdpatchError("an owner path is exactly [Owner, '*', member].", where)
    if writing and path[-1] in IDENTITY_FIELDS:
        raise CdpatchError(f"{path[-1]} identifies the row; keys are never edited.", where)
    return tuple(path)


def _operation(value, where):
    if not isinstance(value, dict):
        raise CdpatchError("must be an object.", where)
    op = value.get("op")
    if op not in OPERATION_OPS:
        raise CdpatchError(f"unknown operation {op!r}; use one of {', '.join(OPERATION_OPS)}. "
                           "A recipe cannot run code.", f"{where}.op")
    required, allowed = _OPERATION_KEYS[op]
    item = _object(value, where, sorted(allowed), required)
    rounding = item.get("round", "nearest")
    if rounding not in ROUNDING:
        raise CdpatchError(f"must be one of {', '.join(ROUNDING)}.", f"{where}.round")
    low = _number(item["min"], f"{where}.min") if "min" in item else None
    high = _number(item["max"], f"{where}.max") if "max" in item else None
    if low is not None and high is not None and low > high:
        raise CdpatchError("min must not exceed max.", where)
    if op == "set":
        return Operation("set", value=_number(item["value"], f"{where}.value"))
    if op == "multiply":
        factor = _number(item["factor"], f"{where}.factor", magnitude=MAX_FACTOR)
        if factor < 0:
            raise CdpatchError("a factor cannot be negative.", f"{where}.factor")
        return Operation("multiply", factor=factor, minimum=low, maximum=high, round=rounding)
    if op == "add":
        return Operation("add", amount=_number(item["amount"], f"{where}.amount"), minimum=low, maximum=high,
                         round=rounding)
    if low is None and high is None:
        raise CdpatchError("clamp needs min, max or both.", where)
    return Operation("clamp", minimum=low, maximum=high)


def _expected(value, where, selector):
    if value is None:
        return None
    if isinstance(value, dict):
        if selector.kind != "query":
            raise CdpatchError("a row rule pins one value or a list, not an object.", where)
        if len(value) > 1_000_000:
            raise CdpatchError("pins too many rows.", where)
        pinned = {}
        for key, item in value.items():
            if not _ROW_KEY.fullmatch(key):
                raise CdpatchError("keys are decimal row keys.", f"{where}[{key!r}]")
            pinned[int(key)] = _pinned_value(item, f"{where}[{key!r}]")
        return dict(sorted(pinned.items()))
    if selector.kind == "query":
        raise CdpatchError("a query rule pins an object of row keys.", where)
    return _pinned_value(value, where)


def _pinned_value(value, where):
    if isinstance(value, list):
        if len(value) > 65536:
            raise CdpatchError("pins too many values.", where)
        return tuple(_number(v, f"{where}[{i}]") for i, v in enumerate(value))
    return _number(value, where)


def _append(value, where):
    item = _object(value, where, ("id", "file", "intent"), {"id", "file", "intent"})
    append_id = _identifier(item["id"], f"{where}.id", _RULE_ID, "letters, digits, '.', '_' and '-'")
    name = item["file"]
    if not isinstance(name, str) or name not in DMM_APPEND_FILES:
        raise CdpatchError(f"DMM appends go to {', '.join(DMM_APPEND_FILES)} only.", f"{where}.file")
    intent = _object(item["intent"], f"{where}.intent", ("op", "key", "field", "new"), {"op", "key", "field", "new"})
    op, member = DMM_APPEND_FILES[name]
    if intent["op"] != op or intent["field"] != member:
        raise CdpatchError(f"{name} takes op {op!r} on field {member!r}.", f"{where}.intent")
    key = intent["key"]
    if isinstance(key, bool) or not isinstance(key, int) or not 0 <= key < (1 << 32):
        raise CdpatchError("must be a whole row key.", f"{where}.intent.key")
    new = intent["new"]
    _json_value(new, f"{where}.intent.new", 0)
    if name == "itemgroupinfo.pabgb":
        if isinstance(new, bool) or not isinstance(new, int) or not 0 < new < (1 << 32):
            raise CdpatchError("an item group member is an item key.", f"{where}.intent.new")
    elif name == "storeinfo.pabgb":
        if not isinstance(new, dict):
            raise CdpatchError("a stock line is an object.", f"{where}.intent.new")
    else:
        if key != 0 or not isinstance(new, dict) or set(new) != PART_VALUE_KEYS or new.get("bool_flag") != 1 \
                or not isinstance(new.get("children"), list):
            raise CdpatchError("a part registration has the shape CDMW's DMM export writes.", f"{where}.intent.new")
    return DmmAppend(append_id, name, _frozen_copy(intent))


def _json_value(value, where, depth):
    if depth > MAX_JSON_DEPTH:
        raise CdpatchError("is nested too deeply.", where)
    if isinstance(value, dict):
        for name, item in value.items():
            if not isinstance(name, str) or len(name) > 128 or _LONE_SURROGATE.search(name):
                raise CdpatchError("object keys are short text.", where)
            _json_value(item, f"{where}.{name}", depth + 1)
    elif isinstance(value, list):
        if len(value) > MAX_IN_VALUES:
            raise CdpatchError("is too long.", where)
        for index, item in enumerate(value):
            _json_value(item, f"{where}[{index}]", depth + 1)
    elif isinstance(value, str):
        _text(value, where)
    elif value is not None and not isinstance(value, bool):
        _number(value, where, magnitude=float(1 << 64))


def _frozen_copy(value):
    return json.loads(json.dumps(value))


# --------------------------------------------------------------------------- writing


def recipe_document(recipe: Recipe) -> dict:
    """The canonical JSON object of `recipe`; `parse_recipe` reads it back unchanged."""

    document: dict = {"format": FORMAT, "id": recipe.id}
    for name in _TOP_TEXT:
        if getattr(recipe, name):
            document[name] = getattr(recipe, name)
    if recipe.experimental_scalars:
        document["experimental_scalars"] = True
    document["rules"] = [_rule_document(rule) for rule in recipe.rules]
    document["dmm_appends"] = [{"id": a.id, "file": a.file, "intent": _frozen_copy(a.intent)} for a in recipe.dmm_appends]
    return document


def _rule_document(rule: Rule) -> dict:
    selector = rule.selector
    if selector.kind == "row":
        selector_document = {"kind": "row", "key": selector.key}
        if selector.string_key is not None:
            selector_document["string_key"] = selector.string_key
    else:
        selector_document = {"kind": "query", "where": [
            {"field": _target_document(p.field), "op": p.op, "value": list(p.value) if isinstance(p.value, tuple) else p.value}
            for p in selector.where]}
    expected = rule.expected_before
    if isinstance(expected, dict):
        expected = {str(key): list(value) if isinstance(value, tuple) else value for key, value in expected.items()}
    elif isinstance(expected, tuple):
        expected = list(expected)
    return {"id": rule.id, "table": rule.table, "layer": rule.layer, "selector": selector_document,
            "target": _target_document(rule.target), "operation": operation_document(rule.operation),
            "expected_before": expected, "on_vanilla_change": rule.on_vanilla_change}


def _target_document(target):
    return target if isinstance(target, str) else list(target)


def operation_document(operation: Operation) -> dict:
    document: dict = {"op": operation.op}
    if operation.op == "set":
        document["value"] = operation.value
        return document
    if operation.op == "multiply":
        document["factor"] = operation.factor
    elif operation.op == "add":
        document["amount"] = operation.amount
    if operation.op != "clamp" and operation.round != "nearest":
        document["round"] = operation.round
    if operation.minimum is not None:
        document["min"] = operation.minimum
    if operation.maximum is not None:
        document["max"] = operation.maximum
    return document


def dumps_recipe(recipe: Recipe) -> str:
    """Deterministic `.cdpatch` text: fixed key order, two-space indent, UTF-8, final newline."""

    return json.dumps(recipe_document(recipe), indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def recipe_digest(recipe: Recipe) -> str:
    """A stable identity of the recipe's content: SHA-256 of its compact canonical JSON."""

    compact = json.dumps(recipe_document(recipe), separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(compact.encode("utf-8")).hexdigest()


def is_owner_path(target) -> bool:
    return isinstance(target, tuple) and isinstance(target[0], str) and target[0] != WILDCARD \
        and not target[0].startswith("_")


def has_wildcard(target) -> bool:
    return isinstance(target, tuple) and WILDCARD in target


__all__ = [
    "CdpatchError",
    "DMM_APPEND_FILES",
    "DmmAppend",
    "FORMAT",
    "LAYERS",
    "MAX_BYTES",
    "OPERATION_OPS",
    "Operation",
    "PREDICATE_OPS",
    "Predicate",
    "RELATIVE_OPS",
    "ROUNDING",
    "Recipe",
    "Rule",
    "SELECTOR_KINDS",
    "Selector",
    "VANILLA_POLICIES",
    "WILDCARD",
    "dumps_recipe",
    "has_wildcard",
    "is_owner_path",
    "loads_recipe",
    "operation_document",
    "parse_recipe",
    "recipe_digest",
    "recipe_document",
]
