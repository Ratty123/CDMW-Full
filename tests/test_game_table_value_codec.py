"""Unit tests for raw scalar interpretation/encoding and general inline bulk edits."""

from __future__ import annotations

import math
import struct

import pytest

from cdmw.core.static_table_records import FieldRule, TableFieldEdit
from cdmw.domain.game_tables.value_codec import (
    bulk_field_choices,
    compute_bulk_edits,
    encode_raw,
    format_raw_value,
    interpret_raw,
)
from cdmw.services.game_table_edits import EditableRow, EditableValue, TableEditIndex


def test_interpret_and_encode_raw_roundtrips():
    # 1-byte uint
    assert encode_raw("255", 1, "uint") == 255
    assert interpret_raw(255, 1, "uint") == 255
    with pytest.raises(ValueError):
        encode_raw("256", 1, "uint")

    # 2-byte signed int
    raw_neg5 = encode_raw("-5", 2, "int")
    assert raw_neg5 == 65531
    assert interpret_raw(raw_neg5, 2, "int") == -5
    with pytest.raises(ValueError):
        encode_raw("-40000", 2, "int")

    # 4-byte float32
    raw_one_half = encode_raw("1.5", 4, "float32")
    assert raw_one_half == 1069547520
    assert interpret_raw(raw_one_half, 4, "float32") == 1.5
    assert encode_raw("-0,25", 4, "float32") == int.from_bytes(struct.pack("<f", -0.25), "little")

    # 8-byte float64 & signed
    raw_f64 = encode_raw("3.5", 8, "float64")
    assert interpret_raw(raw_f64, 8, "float64") == 3.5
    raw_i64 = encode_raw("-1000", 8, "int")
    assert interpret_raw(raw_i64, 8, "int") == -1000

    for bad in ("nan", "inf", "-inf", "abc", ""):
        with pytest.raises(ValueError):
            encode_raw(bad, 4, "float32")
    with pytest.raises(ValueError):
        interpret_raw(0, 3, "uint")
    with pytest.raises(ValueError):
        encode_raw("1", 4, "float64")


def test_format_raw_value_hints():
    assert format_raw_value(42, 4) == "42"
    assert format_raw_value(1065353216, 4) == "1065353216 (float: 1)"
    assert format_raw_value(0xFFFFFFFF, 4) == "4294967295 (signed: -1)"
    assert format_raw_value(1069547520, 4, mode="float32") == "1.5 (raw: 1069547520)"
    assert format_raw_value(65535, 2) == "65535 (signed: -1)"
    raw_f64 = encode_raw("2.5", 8, "float64")
    assert "float: 2.5" in format_raw_value(raw_f64, 8)


def _sample_index() -> TableEditIndex:
    uint_rule = FieldRule("uint", 2, 1, 1000, "slots", sentinels=(999,))
    bool_rule = FieldRule("bool", 1, 0, 1, "flag")
    raw_rule = FieldRule("raw", 4, 0, 0xFFFFFFFF, "raw distance")
    drop_rule = FieldRule("uint", 8, 0, 1_000_000, "drop chance")

    rows = (
        EditableRow(
            1,
            "Bag_One",
            "inventory",
            (
                EditableValue("_maxSlotCount", "Maximum slots", 100, uint_rule),
                EditableValue("_isFlag", "Enabled", 0, bool_rule),
                EditableValue("_limitDistance", "_limitDistance", encode_raw("2.0", 4, "float32"), raw_rule),
                EditableValue(("_list", 0, "_percent"), "Drop 1: drop chance", 500_000, drop_rule, "DropInfoData"),
                EditableValue(("_list", 1, "_percent"), "Drop 2: drop chance", 800_000, drop_rule, "DropInfoData"),
            ),
            in_base=True,
            display_name="Starter Bag",
        ),
        EditableRow(
            2,
            "Bag_Sentinel",
            "inventory",
            (
                EditableValue("_maxSlotCount", "Maximum slots", 999, uint_rule),
                EditableValue("_isFlag", "Enabled", 1, bool_rule),
                EditableValue("_limitDistance", "_limitDistance", encode_raw("10.0", 4, "float32"), raw_rule),
            ),
            in_base=True,
        ),
        EditableRow(
            3,
            "Bag_DlcOnly",
            "inventory.dlc_01",
            (
                EditableValue("_maxSlotCount", "Maximum slots", 50, uint_rule),
            ),
            in_base=False,
        ),
    )
    return TableEditIndex("inventory", rows, 0)


def test_bulk_field_choices_and_operations():
    index = _sample_index()
    choices = {c.key: c for c in bulk_field_choices(index)}
    assert set(choices) == {
        "field:_maxSlotCount",
        "field:_isFlag",
        "field:_limitDistance",
        "member:DropInfoData:_percent",
    }
    assert choices["member:DropInfoData:_percent"].label == "Drop: drop chance (all entries)"

    # Multiply with sentinel preserved, DLC-only skipped, and max clamp
    res = compute_bulk_edits(
        index,
        choice=choices["field:_maxSlotCount"],
        op="multiply",
        value_text="2",
        max_text="150",
    )
    assert res.matched_rows == 3
    assert res.skipped_dlc == 1
    assert res.skipped_sentinel == 1
    assert res.changed_values == 1
    assert res.clamped == 1
    assert res.edits == (TableFieldEdit("inventory", 1, "_maxSlotCount", 150),)
    assert res.samples == (("Starter Bag", "100", "150"),)

    # Nested member group updates all occurrences
    drop_res = compute_bulk_edits(
        index,
        choice=choices["member:DropInfoData:_percent"],
        op="add",
        value_text="300000",
    )
    assert drop_res.edits == (
        TableFieldEdit("inventory", 1, ("_list", 0, "_percent"), 800_000),
        TableFieldEdit("inventory", 1, ("_list", 1, "_percent"), 1_000_000),
    )
    assert drop_res.clamped == 1

    # Raw 4-byte float32 multiply
    raw_res = compute_bulk_edits(
        index,
        choice=choices["field:_limitDistance"],
        op="multiply",
        value_text="1.5",
        raw_mode="float32",
        max_text="12",
    )
    assert len(raw_res.edits) == 2
    assert math.isclose(interpret_raw(raw_res.edits[0].value, 4, "float32"), 3.0, rel_tol=1e-6)
    assert math.isclose(interpret_raw(raw_res.edits[1].value, 4, "float32"), 12.0, rel_tol=1e-6)

    # Restoring back to game value puts entries into restore
    restore_res = compute_bulk_edits(
        index,
        choice=choices["field:_maxSlotCount"],
        op="set",
        value_text="100",
        rows=(index.rows[0],),
    )
    assert restore_res.edits == ()
    assert restore_res.restore == (("inventory", 1, "_maxSlotCount"),)
    assert restore_res.restored_values == 1

    # Bool only supports Set
    with pytest.raises(ValueError, match="only support Set"):
        compute_bulk_edits(index, choice=choices["field:_isFlag"], op="multiply", value_text="2")
    bool_res = compute_bulk_edits(index, choice=choices["field:_isFlag"], op="set", value_text="true")
    assert bool_res.edits == (TableFieldEdit("inventory", 1, "_isFlag", 1),)
    assert bool_res.restore == (("inventory", 2, "_isFlag"),)
