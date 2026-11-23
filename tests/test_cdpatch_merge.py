"""Combining `.cdpatch` recipes: disjoint merges, set conflicts, priority and opt-in stacking."""

import pytest

from cdmw.domain.game_tables.cdpatch_compiler import compile_recipe
from cdmw.domain.game_tables.cdpatch_merge import merge_recipes
from cdmw.domain.game_tables.cdpatch_schema import parse_recipe
from cdmw.services.cdpatch_service import table_view
from tests.test_game_table_edits import layers as inventory_layers


def views():
    return {"inventory": table_view("inventory", inventory_layers())}


def compiled(recipe_id, *rules):
    document = {"format": "cdmw_cdpatch_v1", "id": recipe_id,
                "rules": [{"id": f"r{i}", "table": "inventory", "selector": {"kind": "row", "key": key},
                           "target": target, "operation": operation}
                          for i, (key, target, operation) in enumerate(rules)]}
    result = compile_recipe(parse_recipe(document), views())
    assert result.ok, result.errors()
    return result


def edits(result):
    return {(table, key, target): value for table, key, target, value in result.edits()}


def test_disjoint_changes_always_merge():
    a = compiled("bags", (1, "_maxSlotCount", {"op": "set", "value": 300}))
    b = compiled("starts", (1, "_defaultSlotCount", {"op": "set", "value": 40}), (3, "_maxSlotCount",
                                                                                     {"op": "add", "amount": 5}))

    result = merge_recipes([a, b])

    assert not result.blocked and edits(result) == {("inventory", 1, "_maxSlotCount"): 300,
                                                     ("inventory", 1, "_defaultSlotCount"): 40,
                                                     ("inventory", 3, "_maxSlotCount"): 305}


def test_equal_results_merge_and_different_sets_block_until_prioritised():
    same = merge_recipes([compiled("a", (1, "_maxSlotCount", {"op": "set", "value": 480})),
                          compiled("b", (1, "_maxSlotCount", {"op": "multiply", "factor": 2}))])
    assert not same.blocked and edits(same) == {("inventory", 1, "_maxSlotCount"): 480}
    assert same.values[0].contributors == (("a", "r0"), ("b", "r0"))

    a = compiled("a", (1, "_maxSlotCount", {"op": "set", "value": 300}))
    b = compiled("b", (1, "_maxSlotCount", {"op": "set", "value": 500}))
    blocked = merge_recipes([a, b])
    assert blocked.blocked and blocked.conflicts[0].kind == "set_conflict" and blocked.conflicts[0].afters == (300, 500)
    assert blocked.values == ()

    resolved = merge_recipes([a, b], priority=["b", "a"])
    assert edits(resolved) == {("inventory", 1, "_maxSlotCount"): 300}
    assert resolved.overridden == (("inventory", 1, "_maxSlotCount", "b"),)


def test_relative_rules_stack_only_when_opted_in_and_in_load_order():
    double = compiled("double", (1, "_maxSlotCount", {"op": "multiply", "factor": 2}))
    plus = compiled("plus", (1, "_maxSlotCount", {"op": "add", "amount": 10}))

    overlap = merge_recipes([double, plus])
    assert overlap.blocked and overlap.conflicts[0].kind == "relative_overlap"

    stacked = merge_recipes([double, plus], stack_relative=True)
    assert edits(stacked) == {("inventory", 1, "_maxSlotCount"): 490}
    (value,) = stacked.values
    assert value.stacked and (value.vanilla, value.after) == (240, 490)
    assert edits(merge_recipes([double, plus], stack_relative=True, priority=["plus", "double"])) == {
        ("inventory", 1, "_maxSlotCount"): 500}


def test_a_set_among_relative_rules_needs_a_priority_to_stack():
    pinned = compiled("pinned", (1, "_maxSlotCount", {"op": "set", "value": 300}))
    double = compiled("double", (1, "_maxSlotCount", {"op": "multiply", "factor": 2}))

    waiting = merge_recipes([pinned, double], stack_relative=True)
    assert waiting.blocked and waiting.conflicts[0].kind == "set_and_relative"

    assert edits(merge_recipes([pinned, double], stack_relative=True, priority=["pinned", "double"])) == {
        ("inventory", 1, "_maxSlotCount"): 600}
    assert edits(merge_recipes([pinned, double], stack_relative=True, priority=["double", "pinned"])) == {
        ("inventory", 1, "_maxSlotCount"): 300}


def test_a_net_no_change_drops_out_and_priorities_must_be_complete():
    up = compiled("up", (1, "_maxSlotCount", {"op": "add", "amount": 10}))
    down = compiled("down", (1, "_maxSlotCount", {"op": "add", "amount": -10}))

    assert merge_recipes([up, down], stack_relative=True).values == ()
    with pytest.raises(ValueError, match="every recipe"):
        merge_recipes([up, down], priority=["up"])
    with pytest.raises(ValueError, match="share an id"):
        merge_recipes([up, up])
