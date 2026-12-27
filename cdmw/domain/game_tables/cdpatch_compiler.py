"""Compile `cdmw_cdpatch_v1` rules against decoded tables into exact value changes.

Pure: `cdmw.services.cdpatch_service` decodes the table copies the game loads and hands
them in as `TableView`s (one row per key, taken from the DLC copy where the DLC replaces
the base row, the `layer: "active"` rule). This module selects rows, resolves targets,
does the arithmetic and classifies each rule against the game's current values:

- integer values use exact rational arithmetic (a u64 such as 9,000,000,000,000,000,000
  survives a multiply), then the operation's rounding; `float32` values are computed in
  binary floating point and stored at float32 precision;
- relative operations (`multiply`, `add`, `clamp`) leave a stored sentinel (a "no limit"
  value the rule names) or a value outside the safe range alone, and report it as skipped;
- an operation's `min`/`max` and then the rule's safe range bound the result, and a bounded
  result is reported as clamped;
- a value whose number type is unknown (experimental `raw`) or a switch (`bool`) only takes
  `set`;
- rules apply in recipe order, so a later rule sees an earlier rule's result.

A rule with any error contributes no change and makes the recipe `incompatible`; nothing
is guessed. A recipe's health is its worst rule: `verified_healthy` (its pinned
`expected_before` equals the game's values), `auto_rebasable` (nothing pinned, a moved row
found again by its string key, or a relative rule whose values changed and that may rebase),
`needs_review` (pinned values changed under a `set` rule or a `warn` policy) or
`incompatible` (a table, row or value it needs cannot be read or edited).
"""

from __future__ import annotations

import math
import struct
from collections import Counter
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Mapping, Sequence

from cdmw.core.static_table_records import FieldRule, typed_value
from cdmw.domain.game_tables.cdpatch_schema import (
    WILDCARD,
    Operation,
    Predicate,
    Recipe,
    Rule,
    Selector,
    has_wildcard,
    is_owner_path,
)

HEALTH_ORDER = ("verified_healthy", "auto_rebasable", "needs_review", "incompatible")


class OperationError(ValueError):
    """An operation that cannot produce a valid stored value."""


@dataclass(frozen=True, slots=True)
class ValueView:
    """One readable value of a row: `target` is a field name or a member's full path."""

    target: str | tuple
    owner: str
    raw: int
    rule: FieldRule | None = None

    @property
    def value(self):
        return typed_value(self.rule, self.raw) if self.rule is not None else self.raw


@dataclass(frozen=True, slots=True)
class RowView:
    key: int
    string_key: str
    layer: str
    in_base: bool
    values: tuple[ValueView, ...]


@dataclass(frozen=True, slots=True)
class TableView:
    """The rows the game loads: one per key, from the copy that supplies it."""

    table: str
    rows: tuple[RowView, ...]
    refused: tuple[int, ...] = ()
    experimental: bool = False


@dataclass(frozen=True, slots=True)
class OperationResult:
    after: int | float
    clamped: bool = False
    skipped: str = ""


@dataclass(frozen=True, slots=True)
class ValueChange:
    recipe_id: str
    rule_id: str
    table: str
    key: int
    string_key: str
    layer: str
    target: str | tuple
    owner: str
    vanilla: int | float
    before: int | float
    after: int | float
    clamped: bool
    operation: Operation
    rule: FieldRule


@dataclass(frozen=True, slots=True)
class RuleReport:
    rule_id: str
    table: str
    health: str
    matched_rows: int = 0
    changed: int = 0
    unchanged: int = 0
    clamped: int = 0
    skipped: tuple[tuple[str, int], ...] = ()
    messages: tuple[str, ...] = ()
    remapped_key: int | None = None
    vanilla: object = None


@dataclass(frozen=True, slots=True)
class CompiledRecipe:
    recipe: Recipe
    changes: tuple[ValueChange, ...]
    reports: tuple[RuleReport, ...]
    health: str
    #: Every operation that applied, in rule order: `changes` and those that left their
    #: value as it was (a Set to the value it already has, a clamp already inside its
    #: limits). A merge needs them, because another recipe may move that value.
    applied: tuple[ValueChange, ...] = ()

    @property
    def ok(self) -> bool:
        return self.health != "incompatible"

    def errors(self) -> tuple[str, ...]:
        return tuple(f"{r.rule_id}: {m}" for r in self.reports if r.health == "incompatible" for m in r.messages)


class _RuleError(ValueError):
    pass


def worst_health(values: Sequence[str]) -> str:
    return max(values, key=HEALTH_ORDER.index) if values else "verified_healthy"


# --------------------------------------------------------------------------- arithmetic


def _whole(value: Fraction, rounding: str) -> int:
    if rounding == "floor":
        return math.floor(value)
    if rounding == "ceil":
        return math.ceil(value)
    if rounding == "none":
        if value.denominator != 1:
            raise OperationError(f"{float(value):g} is not a whole number; choose a rounding.")
        return int(value)
    half = Fraction(1, 2)
    return math.floor(value + half) if value >= 0 else -math.floor(-value + half)


def _exact(number) -> Fraction:
    return Fraction(number) if isinstance(number, int) else Fraction(repr(float(number)))


def stored(rule: FieldRule, value):
    """`value` as the field stores it (float32 precision, or a whole number)."""

    if rule.kind == "float32":
        packed = struct.unpack("<f", struct.pack("<f", float(value)))[0]
        if not math.isfinite(packed):
            raise OperationError(f"{value} does not fit a float32 value.")
        return packed
    return int(value)


def is_sentinel(rule: FieldRule, value) -> bool:
    if rule.kind == "float32":
        return any(math.isclose(float(value), float(s), rel_tol=0.0, abs_tol=1e-6) for s in rule.sentinels)
    return value in rule.sentinels


def apply_operation(operation: Operation, current, rule: FieldRule) -> OperationResult:
    """The stored value `operation` gives `current` under `rule`; see the module docstring."""

    is_float = rule.kind == "float32"
    if rule.kind == "dye_tag" and (operation.op != "set" or type(operation.value) is not int):
        raise OperationError("Dye materials require Set with a material choice.")
    if operation.op == "set":
        target = operation.value
        if not is_float:
            if isinstance(target, float):
                if not target.is_integer():
                    raise OperationError(f"{target} is not a whole number.")
                target = int(target)
            if rule.kind == "bool" and target not in (0, 1):
                raise OperationError("a switch is 0 or 1.")
        if not rule.allows(target):
            raise OperationError(f"{target} is outside the safe range {rule.minimum:g} to {rule.maximum:g}.")
        return OperationResult(stored(rule, target))
    if rule.kind in ("raw", "bool"):
        raise OperationError("this value only takes Set: its number type is unknown or it is a switch.")
    if is_sentinel(rule, current):
        return OperationResult(current, skipped="sentinel")
    if not rule.allows(current):
        return OperationResult(current, skipped="outside_safe_range")
    if is_float:
        value = float(current)
        if operation.op == "multiply":
            value *= float(operation.factor)
        elif operation.op == "add":
            value += float(operation.amount)
        computed = value
    else:
        exact = Fraction(int(current))
        if operation.op == "multiply":
            exact *= _exact(operation.factor)
        elif operation.op == "add":
            exact += _exact(operation.amount)
        computed = _whole(exact, operation.round)
    low, high = operation.minimum, operation.maximum
    if not is_float:
        low = None if low is None else math.ceil(_exact(low))
        high = None if high is None else math.floor(_exact(high))
    bounded = computed
    if low is not None and bounded < low:
        bounded = low
    if high is not None and bounded > high:
        bounded = high
    lowest, highest = (rule.minimum, rule.maximum) if is_float else (math.ceil(rule.minimum), math.floor(rule.maximum))
    bounded = min(max(bounded, lowest), highest)
    return OperationResult(stored(rule, bounded), clamped=bounded != computed)


# --------------------------------------------------------------------------- selection


def resolve_targets(row: RowView, target) -> list[ValueView]:
    """The row's values at `target`: a field, a field path with `*`, or `[Owner, '*', member]`."""

    if isinstance(target, str):
        return [v for v in row.values if v.target == target]
    if is_owner_path(target):
        owner, name = target[0], target[-1]
        return [v for v in row.values if v.owner == owner and isinstance(v.target, tuple) and v.target[-1] == name]
    return [v for v in row.values if isinstance(v.target, tuple) and _path_matches(target, v.target)]


def _path_matches(pattern: tuple, path: tuple) -> bool:
    if len(pattern) != len(path):
        return False
    for want, have in zip(pattern, path):
        if want == WILDCARD:
            if not isinstance(have, int):
                return False
        elif want != have:
            return False
    return True


def _comparable(view: ValueView, number):
    if view.rule is not None and view.rule.kind == "float32" and not isinstance(number, str):
        return struct.unpack("<f", struct.pack("<f", float(number)))[0]
    return number


def _test(op: str, have, want) -> bool:
    if op == "eq":
        return have == want
    if op == "ne":
        return have != want
    if op == "gt":
        return have > want
    if op == "gte":
        return have >= want
    if op == "lt":
        return have < want
    if op == "lte":
        return have <= want
    if op == "in":
        return have in want
    if op == "not_in":
        return have not in want
    if op == "between":
        return want[0] <= have <= want[1]
    if op == "prefix":
        return str(have).startswith(want)
    if op == "contains":
        return want in str(have)
    raise _RuleError(f"unknown predicate {op!r}.")


def _wants_text(predicate: Predicate) -> bool:
    value = predicate.value
    if predicate.op in ("prefix", "contains"):
        return True
    if isinstance(value, tuple):
        return bool(value) and isinstance(value[0], str)
    return isinstance(value, str)


def matches(row: RowView, predicate: Predicate) -> bool:
    """True when the row passes `predicate`; a wildcard field passes when any value does."""

    text = _wants_text(predicate)
    if predicate.field == "_stringKey":
        if not text:
            raise _RuleError("_stringKey compares with text.")
        return _test(predicate.op, row.string_key, predicate.value)
    if text:
        raise _RuleError(f"{_label(predicate.field)} is a number; compare it with numbers.")
    if predicate.field == "_key":
        return _test(predicate.op, row.key, predicate.value)
    for view in resolve_targets(row, predicate.field):
        want = predicate.value
        if isinstance(want, tuple):
            want = tuple(_comparable(view, item) for item in want)
        else:
            want = _comparable(view, want)
        if _test(predicate.op, view.value, want):
            return True
    return False


def _label(target) -> str:
    return target if isinstance(target, str) else "/".join(str(part) for part in target)


def _resolve_row(view: TableView, by_key: Mapping[int, RowView], selector: Selector):
    """(row, remapped key or None). A moved row is found again by a unique string key."""

    row = by_key.get(selector.key)
    if row is not None and (selector.string_key is None or row.string_key == selector.string_key):
        return row, None
    if selector.string_key:
        named = [candidate for candidate in view.rows if candidate.string_key == selector.string_key]
        if len(named) == 1:
            return named[0], named[0].key
        if len(named) > 1:
            raise _RuleError(f"{len(named)} rows are named {selector.string_key!r}; the key no longer decides.")
    if row is not None:
        raise _RuleError(f"row {selector.key} is now {row.string_key!r}, not {selector.string_key!r}.")
    if selector.key in view.refused:
        raise _RuleError(f"row {selector.key} could not be read with the closed schema.")
    raise _RuleError(f"{view.table} has no row {selector.key}.")


# --------------------------------------------------------------------------- compile


def compile_recipe(recipe: Recipe, views: Mapping[str, TableView]) -> CompiledRecipe:
    """Every rule of `recipe` against `views` ({table: TableView}); see the module docstring."""

    state: dict[tuple, object] = {}
    indexes: dict[str, dict[int, RowView]] = {}
    applied: list[ValueChange] = []
    reports: list[RuleReport] = []
    for rule in recipe.rules:
        view = views.get(rule.table)
        if view is None:
            reports.append(RuleReport(rule.id, rule.table, "incompatible",
                                      messages=(f"the {rule.table} table is not available.",)))
            continue
        by_key = indexes.setdefault(rule.table, {row.key: row for row in view.rows})
        trial = dict(state)
        try:
            rule_applied, report = _compile_rule(recipe, rule, view, by_key, trial)
        except (_RuleError, OperationError) as exc:
            reports.append(RuleReport(rule.id, rule.table, "incompatible", messages=(str(exc),)))
            continue
        state = trial
        applied.extend(rule_applied)
        reports.append(report)
    changes = tuple(change for change in applied if change.after != change.before)
    return CompiledRecipe(recipe, changes, tuple(reports), worst_health([r.health for r in reports]), tuple(applied))


def _compile_rule(recipe: Recipe, rule: Rule, view: TableView, by_key, state):
    selector = rule.selector
    remapped = None
    if selector.kind == "row":
        row, remapped = _resolve_row(view, by_key, selector)
        rows = [row]
    else:
        if view.refused:
            raise _RuleError(f"{len(view.refused)} rows of {view.table} could not be read with the closed schema; "
                             "a query would miss them.")
        rows = [row for row in view.rows if all(matches(row, predicate) for predicate in selector.where)]
    skipped: Counter = Counter()
    applied: list[ValueChange] = []
    unchanged = clamped = 0
    snapshot: dict[int, object] = {}
    for row in rows:
        values = resolve_targets(row, rule.target)
        if not values:
            if selector.kind == "row":
                raise _RuleError(f"row {row.key} has no value at {_label(rule.target)}.")
            skipped["no_value"] += 1
            continue
        if not row.in_base:
            if selector.kind == "row":
                raise _RuleError(f"row {row.key} exists only in the DLC copy of {view.table}, and DMM does not take "
                                 "a mod's copy of a DLC table.")
            skipped["dlc_only"] += 1
            continue
        pinned = []
        for value in values:
            field_rule = value.rule
            if field_rule is None:
                raise _RuleError(f"{_label(rule.target)} is not an editable value of {view.table}.")
            if field_rule.kind == "dye_tag" and (selector.kind != "row" or rule.target != value.target):
                raise _RuleError("Dye material edits require an exact model, part and channel.")
            if field_rule.experimental and not recipe.experimental_scalars:
                raise _RuleError(f"{_label(rule.target)} is an experimental value; the recipe must set "
                                 "experimental_scalars to change it.")
            pinned.append(value.value)
            identity = (rule.table, row.key, value.target)
            current = state.get(identity, value.value)
            result = apply_operation(rule.operation, current, field_rule)
            if result.skipped:
                skipped[result.skipped] += 1
                continue
            if result.after == current:
                unchanged += 1
            else:
                clamped += int(result.clamped)
                state[identity] = result.after
            applied.append(ValueChange(recipe.id, rule.id, rule.table, row.key, row.string_key, row.layer,
                                       value.target, value.owner, value.value, current, result.after,
                                       result.clamped, rule.operation, field_rule))
        snapshot[row.key] = pinned[0] if len(pinned) == 1 and not has_wildcard(rule.target) else tuple(pinned)
    if selector.kind == "row":
        vanilla = next(iter(snapshot.values()))
    else:
        vanilla = dict(sorted(snapshot.items()))
    health, messages = _health(rule, vanilla, remapped)
    if selector.kind == "query" and not rows:
        messages = (*messages, "no row matches the query.")
    report = RuleReport(rule.id, rule.table, health, len(rows), len(applied) - unchanged, unchanged, clamped,
                        tuple(sorted(skipped.items())), messages, remapped, vanilla)
    return applied, report


def _same(pinned, current) -> bool:
    if isinstance(pinned, dict) or isinstance(current, dict):
        if not isinstance(pinned, dict) or not isinstance(current, dict) or set(pinned) != set(current):
            return False
        return all(_same(pinned[key], current[key]) for key in pinned)
    if isinstance(pinned, tuple) or isinstance(current, tuple):
        if not isinstance(pinned, tuple) or not isinstance(current, tuple) or len(pinned) != len(current):
            return False
        return all(_same(a, b) for a, b in zip(pinned, current))
    if isinstance(pinned, float) or isinstance(current, float):
        return math.isclose(float(pinned), float(current), rel_tol=1e-6, abs_tol=1e-9)
    return pinned == current


def _health(rule: Rule, vanilla, remapped) -> tuple[str, tuple[str, ...]]:
    messages: list[str] = []
    if remapped is not None:
        messages.append(f"row {rule.selector.key} moved to key {remapped}; found by its string key.")
    if rule.expected_before is None:
        return "auto_rebasable", tuple(messages)
    if _same(rule.expected_before, vanilla):
        return ("auto_rebasable" if remapped is not None else "verified_healthy"), tuple(messages)
    messages.append("the game's values differ from the recipe's pinned expected_before.")
    if rule.on_vanilla_change == "force":
        messages.append("applied anyway (on_vanilla_change: force).")
        return "auto_rebasable", tuple(messages)
    if rule.operation.relative and rule.on_vanilla_change == "rebase_if_relative":
        messages.append("a relative rule rebases onto the new values.")
        return "auto_rebasable", tuple(messages)
    return "needs_review", tuple(messages)


def pinned_recipe(compiled: CompiledRecipe) -> Recipe:
    """The recipe with every compiled rule's `expected_before` set to the values it saw, and
    moved row keys replaced by the keys they were found under: the rebased recipe for `#6`."""

    reports = {report.rule_id: report for report in compiled.reports}
    rules = []
    for rule in compiled.recipe.rules:
        report = reports.get(rule.id)
        if report is None or report.health == "incompatible":
            rules.append(rule)
            continue
        selector = rule.selector
        if report.remapped_key is not None:
            selector = replace(selector, key=report.remapped_key)
        rules.append(replace(rule, selector=selector, expected_before=report.vanilla))
    return replace(compiled.recipe, rules=tuple(rules))


__all__ = [
    "CompiledRecipe",
    "HEALTH_ORDER",
    "OperationError",
    "OperationResult",
    "RowView",
    "RuleReport",
    "TableView",
    "ValueChange",
    "ValueView",
    "apply_operation",
    "compile_recipe",
    "is_sentinel",
    "matches",
    "pinned_recipe",
    "resolve_targets",
    "stored",
    "worst_health",
]
