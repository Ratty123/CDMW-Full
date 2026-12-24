"""`.cdpatch` compilation: selectors, wildcard targets, active-layer rows, math and health."""

import struct

import pytest

from cdmw.core.static_table_records import FieldRule
from cdmw.domain.game_tables.cdpatch_compiler import (
    RowView,
    TableView,
    ValueView,
    apply_operation,
    compile_recipe,
    pinned_recipe,
)
from cdmw.domain.game_tables.cdpatch_schema import (
    Operation,
    dumps_recipe,
    loads_recipe,
    parse_recipe,
)
from cdmw.services.cdpatch_service import table_view
from cdmw.services.game_table_edits import TableLayer
from tests.compact_item_fixtures import table, text
from tests.test_game_table_edits import layers as inventory_layers


def recipe(*rules, experimental=False):
    document = {"format": "cdmw_cdpatch_v1", "id": "test", "rules": list(rules)}
    if experimental:
        document["experimental_scalars"] = True
    return parse_recipe(document)


def rule(rule_id, table_name, selector, target, operation, **extra):
    return {"id": rule_id, "table": table_name, "selector": selector, "target": target, "operation": operation, **extra}


def query(*predicates):
    return {"kind": "query", "where": [dict(zip(("field", "op", "value"), p)) for p in predicates]}


def inventory(experimental=False):
    return {"inventory": table_view("inventory", inventory_layers(), experimental=experimental)}


def by_key(compiled):
    return {(c.key, c.target): (c.before, c.after) for c in compiled.changes}


def drop_entry(item_key, percent):
    return b"\1" + struct.pack("<QBIIIIQQQQhI", item_key, 0, 0, 0, 0, 0, percent, 0, 1, 1, 0, item_key)


def dropset(key, name, percents):
    drops = b"".join(drop_entry(1001000 + i, p) for i, p in enumerate(percents))
    return (text(name) + struct.pack("<I", key) + bytes(13) + struct.pack("<I", len(percents)) + drops
            + bytes(8) + struct.pack("<Q", 1000000) + bytes(16))


def dropsets():
    body, header = table([(1024, dropset(1024, "DropSet_Boss_Example", [500000, 1000000, 250000])),
                          (2048, dropset(2048, "DropSet_Other", [100]))], width=4)
    return {"dropsetinfo": table_view("dropsetinfo", [TableLayer("dropsetinfo", header, body)])}


def test_a_query_selects_rows_from_the_copy_the_game_reads_and_clamps_to_the_operation_max():
    compiled = compile_recipe(recipe(rule("r1", "inventory", query(("_maxSlotCount", "lt", 300)), "_maxSlotCount",
                                          {"op": "multiply", "factor": 2, "max": 400})), inventory())

    assert by_key(compiled) == {(1, "_maxSlotCount"): (240, 400), (2, "_maxSlotCount"): (240, 400)}
    assert all(change.clamped for change in compiled.changes)
    assert {c.key: c.layer for c in compiled.changes} == {1: "inventory", 2: "inventory.dlc_01"}
    (report,) = compiled.reports
    # Row 3 (300) fails the filter; row 9 is the DLC's own row, which DMM cannot take.
    assert report.matched_rows == 3 and dict(report.skipped) == {"dlc_only": 1} and report.clamped == 2
    assert compiled.health == "auto_rebasable" and report.vanilla == {1: 240, 2: 240}


def test_predicates_read_the_dlc_value_where_the_dlc_replaces_a_row():
    compiled = compile_recipe(recipe(rule("r1", "inventory", query(("_defaultSlotCount", "eq", 60)), "_maxSlotCount",
                                          {"op": "add", "amount": 10})), inventory())

    assert by_key(compiled) == {(2, "_maxSlotCount"): (240, 250)}


def test_text_predicates_and_their_type_checks():
    names = compile_recipe(recipe(rule("r1", "inventory", query(("_stringKey", "prefix", "Mon")), "_maxSlotCount",
                                       {"op": "set", "value": 300})), inventory())
    assert by_key(names) == {(1, "_maxSlotCount"): (240, 300)}

    wrong = compile_recipe(recipe(rule("r1", "inventory", query(("_stringKey", "gt", 3)), "_maxSlotCount",
                                       {"op": "set", "value": 300})), inventory())
    assert wrong.health == "incompatible" and "compares with text" in wrong.errors()[0]
    wrong = compile_recipe(recipe(rule("r1", "inventory", query(("_maxSlotCount", "contains", "4")), "_maxSlotCount",
                                       {"op": "set", "value": 300})), inventory())
    assert "is a number" in wrong.errors()[0]


def test_a_row_rule_checks_its_string_key_and_finds_a_moved_row_by_it():
    moved = compile_recipe(recipe(rule("r1", "inventory", {"kind": "row", "key": 7, "string_key": "Quest"},
                                       "_maxSlotCount", {"op": "set", "value": 320}, expected_before=300)), inventory())
    assert by_key(moved) == {(3, "_maxSlotCount"): (300, 320)}
    assert moved.reports[0].remapped_key == 3 and moved.health == "auto_rebasable"
    assert pinned_recipe(moved).rules[0].selector.key == 3

    renamed = compile_recipe(recipe(rule("r1", "inventory", {"kind": "row", "key": 2, "string_key": "Nope"},
                                         "_maxSlotCount", {"op": "set", "value": 320})), inventory())
    assert renamed.health == "incompatible" and "is now 'Character'" in renamed.errors()[0]
    missing = compile_recipe(recipe(rule("r1", "inventory", {"kind": "row", "key": 77}, "_maxSlotCount",
                                         {"op": "set", "value": 320})), inventory())
    assert "has no row 77" in missing.errors()[0] and missing.changes == ()


def test_a_row_only_the_dlc_has_is_refused():
    compiled = compile_recipe(recipe(rule("r1", "inventory", {"kind": "row", "key": 9}, "_maxSlotCount",
                                          {"op": "set", "value": 120})), inventory())

    assert compiled.health == "incompatible" and "only in the DLC copy" in compiled.errors()[0]


def test_rules_apply_in_order_and_a_failing_rule_contributes_nothing():
    compiled = compile_recipe(recipe(
        rule("r1", "inventory", {"kind": "row", "key": 1}, "_maxSlotCount", {"op": "multiply", "factor": 2}),
        rule("r2", "inventory", {"kind": "row", "key": 1}, "_maxSlotCount", {"op": "add", "amount": 20}),
        rule("r3", "inventory", {"kind": "row", "key": 1}, "_maxSlotCount", {"op": "set", "value": 70000}),
    ), inventory())

    assert [(c.rule_id, c.vanilla, c.before, c.after) for c in compiled.changes] == [
        ("r1", 240, 240, 480), ("r2", 240, 480, 500)]
    assert [r.health for r in compiled.reports] == ["auto_rebasable", "auto_rebasable", "incompatible"]
    assert "outside the safe range" in compiled.errors()[0]


@pytest.mark.parametrize("target", [["DropInfoData", "*", "_percent"], ["_list", "*", "_percent"]])
def test_a_wildcard_reaches_every_list_entry(target):
    compiled = compile_recipe(recipe(rule("r2", "dropsetinfo", {"kind": "row", "key": 1024, "string_key": "DropSet_Boss_Example"},
                                          target, {"op": "multiply", "factor": 2.0, "max": 1000000})), dropsets())

    assert by_key(compiled) == {(1024, ("_list", 0, "_percent")): (500000, 1000000),
                                (1024, ("_list", 2, "_percent")): (250000, 500000)}
    (report,) = compiled.reports
    assert report.unchanged == 1 and report.vanilla == (500000, 1000000, 250000)


def test_a_concrete_path_reaches_one_entry():
    compiled = compile_recipe(recipe(rule("r1", "dropsetinfo", {"kind": "row", "key": 1024}, ["_list", 2, "_percent"],
                                          {"op": "set", "value": 750000})), dropsets())

    assert by_key(compiled) == {(1024, ("_list", 2, "_percent")): (250000, 750000)}
    assert compiled.reports[0].vanilla == 250000


@pytest.mark.parametrize("pinned, operation, policy, health", [
    (240, {"op": "multiply", "factor": 2}, "rebase_if_relative", "verified_healthy"),
    (230, {"op": "multiply", "factor": 2}, "rebase_if_relative", "auto_rebasable"),
    (230, {"op": "set", "value": 400}, "rebase_if_relative", "needs_review"),
    (230, {"op": "multiply", "factor": 2}, "warn", "needs_review"),
    (230, {"op": "set", "value": 400}, "force", "auto_rebasable"),
    (None, {"op": "set", "value": 400}, "rebase_if_relative", "auto_rebasable"),
])
def test_pinned_values_classify_the_rule(pinned, operation, policy, health):
    compiled = compile_recipe(recipe(rule("r1", "inventory", {"kind": "row", "key": 1}, "_maxSlotCount", operation,
                                          expected_before=pinned, on_vanilla_change=policy)), inventory())

    assert compiled.health == health and compiled.changes


def test_a_pinned_recipe_is_verified_on_the_same_game_and_round_trips():
    source = recipe(rule("r1", "inventory", query(("_maxSlotCount", "lte", 240)), "_maxSlotCount",
                         {"op": "multiply", "factor": 1.5}))
    pinned = pinned_recipe(compile_recipe(source, inventory()))

    assert pinned.rules[0].expected_before == {1: 240, 2: 240}
    again = compile_recipe(loads_recipe(dumps_recipe(pinned)), inventory())
    assert again.health == "verified_healthy" and by_key(again) == {(1, "_maxSlotCount"): (240, 360),
                                                                    (2, "_maxSlotCount"): (240, 360)}


def _gimmicks():
    from cdmw.core._compact_static_schema import READERS, TABLE_READERS
    from tests.test_static_table_records import _key_width, _minimal

    rows = []
    for key, rate in ((5, 0.8), (6, 1.0)):
        out = bytearray()
        _minimal(READERS[TABLE_READERS["gimmickinfo"]], out,
                 {"_stringKey": text(f"G{key}"), "_key": key.to_bytes(_key_width("gimmickinfo"), "little"),
                  "_pushObjectSpeedRate": struct.pack("<f", rate)})
        rows.append((key, bytes(out)))
    body, header = table(rows, width=_key_width("gimmickinfo"))
    return {"gimmickinfo": table_view("gimmickinfo", [TableLayer("gimmickinfo", header, body)])}


def test_float_values_compare_and_store_at_float32_precision():
    compiled = compile_recipe(recipe(rule("r1", "gimmickinfo", query(("_pushObjectSpeedRate", "eq", 0.8)),
                                          "_pushObjectSpeedRate", {"op": "multiply", "factor": 1.5})), _gimmicks())

    ((key, before, after),) = [(c.key, c.before, c.after) for c in compiled.changes]
    assert key == 5 and before == struct.unpack("<f", struct.pack("<f", 0.8))[0]
    assert after == struct.unpack("<f", struct.pack("<f", before * 1.5))[0]


def _single(rule_object, raw, name="_value"):
    view = TableView("inventory", (RowView(1, "Row", "inventory", True, (ValueView(name, "", raw, rule_object),)),))
    return {"inventory": view}


def test_bulk_math_leaves_sentinels_and_out_of_range_values_alone():
    limit = FieldRule("uint", 4, 0, 0xFFFFFFFF, "", (0xFFFFFFFF,))
    skipped = compile_recipe(recipe(rule("r1", "inventory", query(), "_value", {"op": "multiply", "factor": 2})),
                             _single(limit, 0xFFFFFFFF))
    assert skipped.changes == () and dict(skipped.reports[0].skipped) == {"sentinel": 1}
    capped = compile_recipe(recipe(rule("r1", "inventory", query(), "_value", {"op": "set", "value": 50})),
                            _single(limit, 0xFFFFFFFF))
    assert [c.after for c in capped.changes] == [50]
    narrow = FieldRule("uint", 4, 10, 100, "")
    outside = compile_recipe(recipe(rule("r1", "inventory", query(), "_value", {"op": "add", "amount": 1})),
                             _single(narrow, 5))
    assert dict(outside.reports[0].skipped) == {"outside_safe_range": 1}


def test_large_integers_use_exact_arithmetic():
    stack = FieldRule("uint", 8, 1, 9_000_000_000_000_000_000, "", (9_000_000_000_000_000_000,))

    result = apply_operation(Operation("multiply", factor=2), 3_000_000_000_000_000_001, stack)

    assert result.after == 6_000_000_000_000_000_002 and not result.clamped
    assert apply_operation(Operation("multiply", factor=0.1), 1_234_567_890_123_456_789, stack).after == \
        123_456_789_012_345_679


@pytest.mark.parametrize("rounding, value", [("nearest", 4), ("floor", 3), ("ceil", 4)])
def test_rounding_modes(rounding, value):
    rule_object = FieldRule("uint", 4, 0, 1000, "")
    assert apply_operation(Operation("multiply", factor=1.25, round=rounding), 3, rule_object).after == value


def test_signed_values_and_whole_number_checks():
    signed = FieldRule("int", 8, -1_000_000, 1_000_000, "")
    assert apply_operation(Operation("multiply", factor=2), -10_000, signed).after == -20_000
    assert apply_operation(Operation("multiply", factor=1.25, round="nearest"), -3, signed).after == -4
    with pytest.raises(ValueError, match="not a whole number"):
        apply_operation(Operation("multiply", factor=1.25, round="none"), 3, signed)
    with pytest.raises(ValueError, match="not a whole number"):
        apply_operation(Operation("set", value=1.5), 3, signed)


def test_raw_and_switch_values_only_take_set():
    raw = FieldRule("raw", 4, 0, 0xFFFFFFFF, "", (), True)
    refused = compile_recipe(recipe(rule("r1", "inventory", query(), "_value", {"op": "multiply", "factor": 2}),
                                    experimental=True), _single(raw, 7))
    assert refused.health == "incompatible" and "only takes Set" in refused.errors()[0]
    switch = FieldRule("bool", 1, 0, 1, "")
    assert compile_recipe(recipe(rule("r1", "inventory", query(), "_value", {"op": "set", "value": 2})),
                          _single(switch, 0)).health == "incompatible"


def test_experimental_values_need_the_recipe_to_opt_in():
    target = "_isMoveableInventory"
    plain = compile_recipe(recipe(rule("r1", "inventory", {"kind": "row", "key": 1}, target, {"op": "set", "value": 0})),
                           inventory())
    assert "not an editable value" in plain.errors()[0]
    unflagged = compile_recipe(recipe(rule("r1", "inventory", {"kind": "row", "key": 1}, target,
                                           {"op": "set", "value": 0})), inventory(experimental=True))
    assert "must set experimental_scalars" in unflagged.errors()[0]
    flagged = compile_recipe(recipe(rule("r1", "inventory", {"kind": "row", "key": 1}, target,
                                         {"op": "set", "value": 0}), experimental=True), inventory(experimental=True))
    assert flagged.ok and by_key(flagged) == {(1, target): (1, 0)}


def test_unreadable_rows_block_queries_but_not_other_rows():
    view = TableView("inventory", (RowView(1, "Row", "inventory", True,
                                           (ValueView("_value", "", 3, FieldRule("uint", 4, 0, 10, "")),)),), (5,))
    blocked = compile_recipe(recipe(rule("r1", "inventory", query(), "_value", {"op": "set", "value": 4})),
                             {"inventory": view})
    assert "could not be read" in blocked.errors()[0]
    row = compile_recipe(recipe(rule("r1", "inventory", {"kind": "row", "key": 1}, "_value", {"op": "set", "value": 4})),
                         {"inventory": view})
    assert row.ok
    refused_row = compile_recipe(recipe(rule("r1", "inventory", {"kind": "row", "key": 5}, "_value",
                                             {"op": "set", "value": 4})), {"inventory": view})
    assert "could not be read with the closed schema" in refused_row.errors()[0]


def test_a_missing_table_makes_the_recipe_incompatible():
    compiled = compile_recipe(recipe(rule("r1", "skill", {"kind": "row", "key": 1}, "_maxLevel",
                                          {"op": "set", "value": 3})), inventory())

    assert compiled.health == "incompatible" and "not available" in compiled.errors()[0]


def test_a_rule_that_leaves_the_value_alone_is_kept_as_applied_but_is_no_change():
    compiled = compile_recipe(recipe(
        rule("same", "inventory", {"kind": "row", "key": 1}, "_maxSlotCount", {"op": "set", "value": 240}),
        rule("more", "inventory", {"kind": "row", "key": 1}, "_maxSlotCount", {"op": "add", "amount": 10}),
    ), inventory())

    assert [(c.rule_id, c.before, c.after) for c in compiled.applied] == [("same", 240, 240), ("more", 240, 250)]
    assert [c.rule_id for c in compiled.changes] == ["more"]
    assert [(r.changed, r.unchanged) for r in compiled.reports] == [(0, 1), (1, 0)]


def test_a_float_limit_accepts_its_own_stored_value():
    # float32 keeps 0.01 as 0.0099999998, which is below the float64 limit 0.01.
    limits = FieldRule("float32", 4, 0.01, 100.0, "")
    stored = apply_operation(Operation("set", value=0.01), 1.0, limits).after
    assert stored < 0.01

    assert limits.allows(stored) and not limits.allows(0.009) and not limits.allows(100.1)
    result = apply_operation(Operation("multiply", factor=2), stored, limits)
    assert not result.skipped and result.after == pytest.approx(0.02)
