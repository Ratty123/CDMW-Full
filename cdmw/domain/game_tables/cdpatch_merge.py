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
  (`set_and_relative` until then);
- a rule that leaves the game's value as it is (a `set` to the shipped value, a `clamp`
  the shipped value is already inside) still counts where another recipe moves that value
  to one the rule would not leave alone.

`priority` settles every value; `winners` names one recipe per table that settles only the
values of that table it takes part in.

Pure and deterministic: the same inputs give the same `MergeResult`, sorted by table, row
key and target.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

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
                  priority: Sequence[str] = (), winners: Mapping[str, str] | None = None) -> MergeResult:
    """One `MergeResult` for `compiled` (each recipe's changes already apply in rule order).

    `winners` is {table: recipe id}; see the module docstring."""

    order = _order(compiled, priority)
    rank = {recipe_id: index for index, recipe_id in enumerate(order)}
    winners = dict(winners or {})
    changed = {_identity(change) for item in compiled for change in item.changes}
    touches: dict[tuple, dict[str, list[ValueChange]]] = {}
    for item in compiled:
        for change in item.applied:
            identity = _identity(change)
            if identity in changed:
                touches.setdefault(identity, {}).setdefault(item.recipe.id, []).append(change)
    values, conflicts, overridden = [], [], []
    for identity in sorted(touches, key=_sort_key):
        everyone = touches[identity]
        by_recipe = _taking_part(everyone)
        first = next(iter(by_recipe.values()))[0]
        contributors = tuple((recipe_id, change.rule_id) for recipe_id in sorted(by_recipe, key=rank.get)
                             for change in _contributing(by_recipe[recipe_id]))
        finals = {recipe_id: changes[-1].after for recipe_id, changes in by_recipe.items()}
        stacked = False
        if len(by_recipe) == 1 or len(set(finals.values())) == 1:
            after = next(iter(finals.values()))
        else:
            ops = [change.operation for changes in by_recipe.values() for change in changes]
            any_set = any(op.op == "set" for op in ops)
            all_set = all(op.op == "set" for op in ops)
            ordered = sorted(by_recipe, key=rank.get)
            winner = ordered[-1] if priority else winners.get(first.table, "")
            if stack_relative and (not any_set or priority):
                stack = [change for recipe_id in sorted(everyone, key=rank.get) for change in everyone[recipe_id]]
                try:
                    after = _stack(first.vanilla, stack)
                except OperationError as exc:
                    conflicts.append(MergeConflict(*identity, "stack_failed", tuple(ordered),
                                                   tuple(finals[r] for r in ordered), str(exc)))
                    continue
                stacked = True
            elif winner in finals:
                after = finals[winner]
                overridden.extend((*identity, recipe_id) for recipe_id in ordered if recipe_id != winner)
            else:
                kind = "set_conflict" if all_set else "set_and_relative" if any_set else "relative_overlap"
                conflicts.append(MergeConflict(*identity, kind, tuple(ordered), tuple(finals[r] for r in ordered)))
                continue
        if after == first.vanilla:
            continue
        values.append(MergedValue(first.table, first.key, first.target, first.owner, first.string_key, first.layer,
                                  first.vanilla, after, first.rule, contributors, stacked))
    return MergeResult(tuple(values), tuple(conflicts), tuple(overridden))


def _contributing(changes: Sequence[ValueChange]) -> list[ValueChange]:
    """The operations a report names: those that moved the value, or all when none did."""

    return [change for change in changes if change.after != change.before] or list(changes)


def _taking_part(touches: Mapping[str, list[ValueChange]]) -> dict[str, list[ValueChange]]:
    """The recipes with a say in one value: every one that moves it, and one that leaves the
    game's value alone when it would not leave another recipe's result alone."""

    movers = {recipe_id for recipe_id, changes in touches.items()
              if any(change.after != change.before for change in changes)}
    finals = {touches[recipe_id][-1].after for recipe_id in movers}

    def objects(changes) -> bool:
        try:
            return any(_stack(value, changes) != value for value in finals)
        except OperationError:
            return True

    return {recipe_id: changes for recipe_id, changes in touches.items()
            if recipe_id in movers or objects(changes)}


def _stack(value, changes: Sequence[ValueChange]):
    for change in changes:
        result = apply_operation(change.operation, value, change.rule)
        if not result.skipped:
            value = result.after
    return value


__all__ = ["MergeConflict", "MergeResult", "MergedValue", "merge_recipes"]
