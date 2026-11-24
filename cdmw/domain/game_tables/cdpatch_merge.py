"""Compose several compiled `.cdpatch` recipes into one set of value changes.

The contract `#6` (project build, Conflict Inspector, Patch Health) consumes:

- changes to disjoint `(table, row key, target)` values always merge;
- recipes that give one value the same result merge, whatever operations got there;
- `set` rules that give one value different results block the build (`set_conflict`)
  until a `priority` (load order, lowest first) names the winner;
- relative rules (`multiply`, `add`, `clamp`) from different recipes on one value block
  too (`relative_overlap`) unless `stack_relative` is opted into: then every recipe's
  operations apply in load order, starting from the game's value, and the combined
  `vanilla -> after` is reported as stacked. With a `set` among them stacking also needs a
  `priority`, because where the `set` falls in the order decides the result
  (`set_and_relative` until then).

Pure and deterministic: the same inputs give the same `MergeResult`, sorted by table, row
key and target.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from cdmw.core.static_table_records import FieldRule
from cdmw.domain.game_tables.cdpatch_compiler import (
    CompiledRecipe,
    OperationError,
    ValueChange,
    apply_operation,
)


@dataclass(frozen=True, slots=True)
class MergedValue:
    table: str
    key: int
    target: str | tuple
    owner: str
    string_key: str
    layer: str
    vanilla: int | float
    after: int | float
    rule: FieldRule
    contributors: tuple[tuple[str, str], ...]
    stacked: bool = False


@dataclass(frozen=True, slots=True)
class MergeConflict:
    table: str
    key: int
    target: str | tuple
    kind: str  # "set_conflict", "relative_overlap", "set_and_relative" or "stack_failed"
    recipes: tuple[str, ...]
    afters: tuple
    detail: str = ""


@dataclass(frozen=True, slots=True)
class MergeResult:
    values: tuple[MergedValue, ...]
    conflicts: tuple[MergeConflict, ...]
    #: (table, key, target, recipe id) whose result a higher-priority recipe replaced.
    overridden: tuple[tuple, ...] = ()

    @property
    def blocked(self) -> bool:
        return bool(self.conflicts)

    def edits(self) -> tuple[tuple[str, int, str | tuple, int | float], ...]:
        """(table, row key, target, stored value) for every value that differs from the game's."""

        return tuple((v.table, v.key, v.target, v.after) for v in self.values)


def _order(compiled: Sequence[CompiledRecipe], priority: Sequence[str]) -> list[str]:
    ids = [item.recipe.id for item in compiled]
    if len(set(ids)) != len(ids):
        raise ValueError("Two recipes share an id; give each recipe its own id before combining them.")
    if not priority:
        return ids
    order = list(priority)
    if sorted(order) != sorted(ids):
        raise ValueError("The priority must list every recipe being combined exactly once.")
    return order


def _identity(change: ValueChange):
    return change.table, change.key, change.target


def _sort_key(identity):
    table, key, target = identity
    return table, key, target if isinstance(target, str) else "/".join(map(str, target))


def merge_recipes(compiled: Sequence[CompiledRecipe], *, stack_relative: bool = False,
                  priority: Sequence[str] = ()) -> MergeResult:
    """One `MergeResult` for `compiled` (each recipe's changes already apply in rule order)."""

    order = _order(compiled, priority)
    rank = {recipe_id: index for index, recipe_id in enumerate(order)}
    touches: dict[tuple, dict[str, list[ValueChange]]] = {}
    for item in compiled:
        for change in item.changes:
            touches.setdefault(_identity(change), {}).setdefault(item.recipe.id, []).append(change)
    values, conflicts, overridden = [], [], []
    for identity in sorted(touches, key=_sort_key):
        by_recipe = touches[identity]
        first = next(iter(by_recipe.values()))[0]
        contributors = tuple((recipe_id, change.rule_id) for recipe_id in sorted(by_recipe, key=rank.get)
                             for change in by_recipe[recipe_id])
        finals = {recipe_id: changes[-1].after for recipe_id, changes in by_recipe.items()}
        stacked = False
        if len(by_recipe) == 1 or len(set(finals.values())) == 1:
            after = next(iter(finals.values()))
        else:
            ops = [change.operation for changes in by_recipe.values() for change in changes]
            any_set = any(op.op == "set" for op in ops)
            all_set = all(op.op == "set" for op in ops)
            ordered = sorted(by_recipe, key=rank.get)
            if stack_relative and (not any_set or priority):
                try:
                    after = _stack(first, [change for recipe_id in ordered for change in by_recipe[recipe_id]])
                except OperationError as exc:
                    conflicts.append(MergeConflict(*identity, "stack_failed", tuple(ordered),
                                                   tuple(finals[r] for r in ordered), str(exc)))
                    continue
                stacked = True
            elif priority:
                winner = ordered[-1]
                after = finals[winner]
                overridden.extend((*identity, recipe_id) for recipe_id in ordered[:-1])
            else:
                kind = "set_conflict" if all_set else "set_and_relative" if any_set else "relative_overlap"
                conflicts.append(MergeConflict(*identity, kind, tuple(ordered), tuple(finals[r] for r in ordered)))
                continue
        if after == first.vanilla:
            continue
        values.append(MergedValue(first.table, first.key, first.target, first.owner, first.string_key, first.layer,
                                  first.vanilla, after, first.rule, contributors, stacked))
    return MergeResult(tuple(values), tuple(conflicts), tuple(overridden))


def _stack(first: ValueChange, changes: Sequence[ValueChange]):
    value = first.vanilla
    for change in changes:
        result = apply_operation(change.operation, value, change.rule)
        if not result.skipped:
            value = result.after
    return value


__all__ = ["MergeConflict", "MergeResult", "MergedValue", "merge_recipes"]
