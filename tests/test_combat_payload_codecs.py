"""Tier A combat codecs: typed frame-event payload fields and combat array records, edited in place.

Synthetic charts come from `test_action_chart_binary`. The `real_game` gates walk every shipped
chart: each declared slot holds its type in every event or record (no misread), and an edit of
each kind of field changes those bytes alone, reads back, and reverts to the shipped bytes.
"""

from __future__ import annotations

import math
import struct

import pytest

from cdmw.core.action_chart_binary import (
    CHART_RECORD_ARRAYS,
    EDITABLE_CHART_FIELDS,
    FRAME_EVENT_KINDS,
    FRAME_EVENT_KNOWN_FLAGS,
    FRAME_EVENT_SIZES,
    FRAME_EVENT_VALUE_FIELDS,
    ActionChartError,
    ChartValueEdit,
    EventEdit,
    apply_chart_value_edits,
    apply_event_edits,
    chart_record_count,
    decode_action_chart,
    event_edit_fields,
    event_values,
    frame_event_at,
    read_chart_value,
    walk_frame_events,
)
from cdmw.services.action_chart_edit_service import animation_event_rows, animation_value_rows, chart_record_rows
from tests import test_action_chart_binary as fixtures

TIMESCALE = FRAME_EVENT_KINDS.index("TimeScale")
ATTACK = FRAME_EVENT_KINDS.index("Attack")


def _event(kind: int, flags: int = 0x100, **values) -> bytes:
    raw = bytearray(FRAME_EVENT_SIZES[kind])
    struct.pack_into("<5H", raw, 0, kind, 0, 0, flags, 0xFFFF)
    for name, offset, code in FRAME_EVENT_VALUE_FIELDS[kind]:
        if name in values:
            struct.pack_into("<" + code, raw, offset, values[name])
    return bytes(raw)


@pytest.fixture
def combat_chart(monkeypatch):
    """Animation 0 points at a TimeScale (dword 0) and an Attack; animation 1 shares the TimeScale."""

    scale = _event(TIMESCALE, **{"float +12": 0.25, "float +24": 0.0667, "int +28": 1})
    attack = _event(ATTACK, **{"attack id": 0xCFE45272})
    monkeypatch.setattr(fixtures, "frame_events", lambda: scale + attack)
    data = bytearray(fixtures.chart_bytes())
    chart = decode_action_chart(bytes(data))
    struct.pack_into("<I", data, chart.animations[0].events[1].offset + 8, len(scale) // 4)
    return bytes(data)


def test_every_declared_slot_fits_inside_its_event_and_has_known_flags():
    for kind, fields in FRAME_EVENT_VALUE_FIELDS.items():
        assert kind in FRAME_EVENT_KNOWN_FLAGS
        offsets = [offset for _name, offset, _code in fields]
        assert len(set(offsets)) == len(offsets) and len({name for name, _o, _c in fields}) == len(fields)
        for _name, offset, code in fields:
            assert 12 <= offset and offset + struct.calcsize(code) <= FRAME_EVENT_SIZES[kind]
        assert set(event_edit_fields(kind)) >= {name for name, _o, _c in fields}


def test_typed_fields_read_and_edit_in_place_with_copy_on_edit(combat_chart):
    chart = decode_action_chart(combat_chart)
    event = frame_event_at(chart, combat_chart, chart.animations[0].events[0])
    assert dict(event_values(combat_chart, event))["float +12"] == 0.25
    rows = animation_event_rows(chart, combat_chart, 0)
    assert rows[0].field_value("int +28") == 1 and rows[1].field_value("attack id") == 0xCFE45272

    edited = apply_event_edits(combat_chart, [EventEdit(0, 0, "float +12", 0.5)])  # shared: copied first
    after = decode_action_chart(edited)
    mine = frame_event_at(after, edited, after.animations[0].events[0])
    theirs = frame_event_at(after, edited, after.animations[1].events[0])
    assert dict(event_values(edited, mine))["float +12"] == 0.5
    assert dict(event_values(edited, theirs))["float +12"] == 0.25
    assert len(edited) == len(combat_chart) + FRAME_EVENT_SIZES[TIMESCALE]

    everyone = apply_event_edits(combat_chart, [EventEdit(0, 0, "float +12", 0.5)], only_this_animation=False)
    assert len(everyone) == len(combat_chart)
    changed = [i for i, (a, b) in enumerate(zip(combat_chart, everyone)) if a != b]
    at = frame_event_at(chart, combat_chart, chart.animations[0].events[0]).offset + 12
    assert changed and all(at <= i < at + 4 for i in changed)  # only the four bytes of the value

    restored = apply_event_edits(everyone, [EventEdit(0, 0, "float +12", 0.25)], only_this_animation=False)
    assert restored == combat_chart


@pytest.mark.parametrize(("field", "value", "message"), [
    ("float +12", math.nan, "finite"), ("float +12", "fast", "finite"), ("int +28", -1, "whole number"),
    ("int +28", 2 ** 32, "whole number"), ("int +28", 1.5, "whole number"), ("no such field", 1, "no editable field"),
])
def test_bad_values_are_refused(combat_chart, field, value, message):
    with pytest.raises(ActionChartError, match=message):
        apply_event_edits(combat_chart, [EventEdit(0, 0, field, value)], only_this_animation=False)


def test_an_event_with_unknown_header_flags_is_refused(monkeypatch):
    monkeypatch.setattr(fixtures, "frame_events", lambda: _event(TIMESCALE, flags=0x777, **{"float +12": 0.25})
                        + _event(ATTACK))
    data = fixtures.chart_bytes()
    with pytest.raises(ActionChartError, match="header flags 0x0777"):
        apply_event_edits(data, [EventEdit(0, 0, "float +12", 1.0)])
    chart = decode_action_chart(data)
    assert "float +12" not in dict(animation_event_rows(chart, data, 0)[0].fields)  # shown, never offered


def test_array_fields_edit_in_place_and_keep_their_pairs_ordered():
    defence = struct.pack("<ffIffIIII", 0.2, 0.5, 3, -1.5, 1.5, 0x10000, 0, 0, 0xFFFF)
    data = fixtures.chart_bytes()
    # The fixture's first animation has no defence record: give it one through the builder.
    monkey = fixtures.animation

    def with_defence(index, *, end, arrays, events, layout=fixtures.ANIMATION_ARRAYS):
        if index == 0:
            arrays = {**arrays, "defenceInfoArray": [defence]}
        return monkey(index, end=end, arrays=arrays, events=events, layout=layout)

    fixtures.animation = with_defence
    try:
        data = fixtures.chart_bytes()
    finally:
        fixtures.animation = monkey
    chart = decode_action_chart(data)
    rows = {row.field: row.value for row in animation_value_rows(chart, data, 0) if row.field.startswith("defence")}
    assert rows["defence.type"] == 3 and math.isclose(rows["defence.angle_max"], 1.5)
    edited = apply_chart_value_edits(data, [ChartValueEdit("defence.type", 5.0, 0, 0),
                                            ChartValueEdit("defence.end_time", 0.75, 0, 0)])
    after = decode_action_chart(edited)
    assert read_chart_value(after, edited, ChartValueEdit("defence.type", 0, 0, 0)) == 5
    # Shipped defence records may end before they start (15 of 19,818 do), so no order is enforced
    # there; the frame tag pair still is.
    apply_chart_value_edits(data, [ChartValueEdit("defence.end_time", 0.1, 0, 0)])
    with pytest.raises(ActionChartError, match="end before it starts"):
        apply_chart_value_edits(data, [ChartValueEdit("frame_tag.end_time", 0.1, 0, 0)])
    with pytest.raises(ActionChartError, match="StumbleOnHitInfoArray"):
        EDITABLE_CHART_FIELDS["stumble.test"] = ("StumbleOnHitInfoArray", 0, "time")
        try:
            apply_chart_value_edits(data, [ChartValueEdit("stumble.test", 0.1, 0, 0)])
        finally:
            del EDITABLE_CHART_FIELDS["stumble.test"]


def test_branch_records_are_chart_wide():
    data = fixtures.chart_bytes()
    chart = decode_action_chart(data)
    assert chart_record_count(chart, "branchInstanceArray") == 1
    rows = chart_record_rows(chart, data)
    assert {row.field for row in rows} == {"branch.float_0", "branch.float_8", "branch.float_12", "branch.int_52"}
    edited = apply_chart_value_edits(data, [ChartValueEdit("branch.float_8", 6.0, 0, 0)])
    assert read_chart_value(decode_action_chart(edited), edited, ChartValueEdit("branch.float_8", 0, 0, 0)) == 6.0
    with pytest.raises(ActionChartError, match="no branchInstanceArray entry 3"):
        apply_chart_value_edits(data, [ChartValueEdit("branch.float_8", 6.0, 0, 3)])


# --- real_game gates --------------------------------------------------------------------------


def _shipped_charts():
    from cdmw.core.archive_extraction import read_archive_entry_data
    from tools.placement_studio import corpus

    if not corpus.game_root().is_dir():
        pytest.skip("needs the installed game")
    for _package, entry in corpus._iter_archive_entries(corpus.game_root()):
        path = corpus.normalize_game_path(entry.path)
        if path.endswith(".paac"):
            yield path, read_archive_entry_data(entry)[0]


def _floatlike(raw: int) -> bool:
    if raw in (0, 0x80000000, 0x7F7FFFFF, 0xFF7FFFFF):
        return True
    value, = struct.unpack("<f", struct.pack("<I", raw))
    return math.isfinite(value) and abs(value) >= 1e-6


def _slot_ok(raw: int, code: str, name: str = "") -> bool:
    if code == "f":
        return _floatlike(raw)
    # ids and Wwise keys are whole u32 values; every other int slot is a small number or 0xFFFFFFFF.
    return name.endswith(("key", "id")) or raw < 0x10000 or raw == 0xFFFFFFFF


@pytest.mark.real_game
def test_every_shipped_combat_slot_holds_its_type_and_edits_revert_byte_for_byte():
    charts = events = edits = 0
    seen_kinds: set[int] = set()
    seen_fields: set[str] = set()
    for path, data in _shipped_charts():
        chart = decode_action_chart(data, virtual_path=path)
        if chart.frame_event_buffer is None:
            continue
        charts += 1
        first_of_kind = {}
        for event in walk_frame_events(data, chart.frame_event_buffer):
            fields = FRAME_EVENT_VALUE_FIELDS.get(event.kind)
            if fields is None:
                continue
            events += 1
            assert event.flags in FRAME_EVENT_KNOWN_FLAGS[event.kind], (path, event)
            for name, offset, code in fields:
                raw, = struct.unpack_from("<I", data, event.offset + offset)
                assert _slot_ok(raw, code, name), (path, event.kind_name, name, hex(raw))
            first_of_kind.setdefault(event.kind, event)
        # One edit per kind present: the first float (else int) field of its first referenced event.
        refs = {}
        for animation in chart.animations:
            for item, ref in enumerate(animation.events):
                kind = frame_event_at(chart, data, ref).kind
                if kind in FRAME_EVENT_VALUE_FIELDS:
                    refs.setdefault(kind, (animation.index, item))
        for kind, (animation, item) in refs.items():
            name, offset, code = next((f for f in FRAME_EVENT_VALUE_FIELDS[kind] if f[2] == "f"),
                                      FRAME_EVENT_VALUE_FIELDS[kind][0])
            event = frame_event_at(chart, data, chart.animations[animation].events[item])
            old, = struct.unpack_from("<" + code, data, event.offset + offset)
            new = ((old + 0.75) if abs(old) < 1e30 else 1.0) if code == "f" else (old ^ 1)
            edited = apply_event_edits(data, [EventEdit(animation, item, name, new)], only_this_animation=False,
                                       virtual_path=path)
            diff = [i for i, (a, b) in enumerate(zip(data, edited)) if a != b]
            assert len(edited) == len(data) and diff and all(event.offset + offset <= i < event.offset + offset + 4
                                                             for i in diff), (path, name)
            back = apply_event_edits(edited, [EventEdit(animation, item, name, old)], only_this_animation=False,
                                     virtual_path=path)
            assert back == data, (path, name)
            edits += 1
            seen_kinds.add(kind)
            seen_fields.add(name)
        # Array and branch fields: every record's slots hold their type; the first record's first
        # float edits and reverts.
        for field, (record, offset, kind) in EDITABLE_CHART_FIELDS.items():
            if not field.startswith(("defence.", "on_hit.", "move_speed.", "branch.", "branch_window.")):
                continue  # the M2 combat fields; the older ones have their own tests
            if record in CHART_RECORD_ARRAYS:
                targets = [(0, item) for item in range(chart_record_count(chart, record))]
            elif record in ("chart", "animation", "event"):
                continue
            else:
                targets = [(a.index, item) for a in chart.animations for item in range(a.array(record).count)]
            for animation, item in targets:
                value = read_chart_value(chart, data, ChartValueEdit(field, 0, animation, item))
                if kind != "int":
                    raw = struct.unpack("<I", struct.pack("<f", value))[0]
                    assert _floatlike(raw), (path, field, hex(raw))
            if targets and kind != "int":
                animation, item = targets[0]
                old = read_chart_value(chart, data, ChartValueEdit(field, 0, animation, item))
                if old in (struct.unpack("<f", struct.pack("<I", 0x7F7FFFFF))[0],):
                    continue
                try:
                    edited = apply_chart_value_edits(data, [ChartValueEdit(field, old, animation, item)],
                                                     virtual_path=path)
                except ActionChartError as exc:  # never expected: a shipped record must stay editable
                    pytest.fail(f"{path}: rewriting {field} with its own value was refused: {exc}")
                assert edited == data, (path, field)
                seen_fields.add(field)
    assert charts >= 558 and events > 29000 and edits > 1000  # 29,646 typed events in game 2.05 + dlc_01
    assert len(seen_kinds) == len(FRAME_EVENT_VALUE_FIELDS)
    assert {"defence.start_time", "on_hit.start_time", "move_speed.float_32", "branch.float_8",
            "branch_window.end_time"} <= seen_fields
