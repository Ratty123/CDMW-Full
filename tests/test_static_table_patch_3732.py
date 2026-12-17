"""The 1.0.0.3732 layouts of eight gameplay tables (P-31, P-35), on owned synthetic rows.

Each test writes rows field by field from a layout's own program: the 1.0.0.3732 layout
(with its reader overrides) and the earlier one. A row must decode under exactly the
layout it was written with; a 1.0.0.3732 row the earlier layout would also accept is
the same bytes either way, and rows where the layouts differ decode only under their own.
The installed game is checked by `test_patch_day_format_guards.py::test_static_table_decodes`.
"""

import struct

import pytest

from cdmw.core import compact_static as cs
from cdmw.core._compact_static_schema import READERS, TABLE_READERS
from cdmw.core.new_item_record import RecordError
from cdmw.core.static_table_records import apply_field_edits, decode_static_table
from tests.compact_item_fixtures import table, text


def _reaches(op, target, overrides, memo, active):
    """True when walking `op` can read the reader `target` (follows calls and overrides)."""

    key = id(op)
    if key in memo:
        return memo[key]
    if key in active:
        return False
    active.add(key)
    found = False
    if isinstance(op, dict):
        found = any(_reaches(case, target, overrides, memo, active) for case in op.values())
    elif isinstance(op, tuple) and op:
        if op[0] in ("call", "optional"):
            found = op[1] == target or _reaches(overrides.get(op[1], READERS[op[1]]), target, overrides, memo, active)
        else:
            found = any(_reaches(child, target, overrides, memo, active) for child in op[1:]
                        if isinstance(child, (tuple, dict)))
    active.discard(key)
    memo[key] = found
    return found


def encode(program, overrides, *, target=None, values=None, top=None):
    """The smallest row `program` reads, with one element on every list (and every option
    present) on the way to reader `target`; `values` fills fields by name, `top` the
    top-level fields."""

    values, top, memo = dict(values or {}), dict(top or {}), {}
    out = bytearray()

    def wants(op):
        return target is not None and _reaches(op, target, overrides, memo, set())

    def walk(op, depth=0):
        code = op[0]
        if code == "raw":
            out.extend(bytes(op[1]))
        elif code == "text":
            out.extend(text(""))
        elif code == "seq":
            for child in op[1:]:
                walk(child, depth)
        elif code == "call":
            walk(overrides.get(op[1], READERS[op[1]]), depth + 1)
        elif code == "optional":
            inner = overrides.get(op[1], READERS[op[1]])
            if op[1] == target or wants(inner):
                out.append(1)
                walk(inner, depth + 1)
            else:
                out.append(0)
        elif code == "presence":
            if wants(op[1]):
                out.append(1)
                walk(op[1], depth + 1)
            else:
                out.append(0)
        elif code == "array":
            if wants(op[2]):
                out.extend((1).to_bytes(op[1], "little"))
                walk(op[2], depth + 1)
            else:
                out.extend(bytes(op[1]))
        elif code == "repeat":
            for _ in range(op[1]):
                walk(op[2], depth + 1)
        elif code == "field":
            if depth == 0 and op[2] in top:
                out.extend(top[op[2]])
            elif op[2] in values:
                out.extend(values[op[2]])
            else:
                walk(op[3], depth)
        elif code in ("variant", "tagged"):
            cases = sorted(op[-1].items())
            preferred = [item for item in cases if wants(item[1])] or cases
            for tag, case in preferred:
                if case[0] == "unsupported":
                    continue
                out.extend(tag.to_bytes(op[1], "little"))
                if code == "tagged":
                    walk(op[2], depth)
                walk(case, depth)
                return
            raise LookupError("no encodable case")
        elif code == "unsupported":
            raise LookupError("unsupported")
        else:
            raise AssertionError(code)

    walk(program)
    return bytes(out)


def _key_width(kind):
    op = READERS[TABLE_READERS[kind]]
    while op[0] == "seq" and len(op) == 2 and op[1][0] == "call":
        op = READERS[op[1][1]]
    return next((child[3][1] for child in op[1:] if isinstance(child, tuple) and child[0] == "field" and child[2] == "_key"), 4)


def row(kind, key, generation, **kwargs):
    _label, program, overrides = next(g for g in cs.table_generations(kind) if g[0] == generation)
    key_bytes = key.to_bytes(_key_width(kind), "little")
    top = {"_stringKey": text(f"{kind}_{key}"), "_key": key_bytes, **kwargs.pop("top", {})}
    values = dict(kwargs.pop("values", {}) or {})
    root = READERS[TABLE_READERS[kind]]
    if root[0] == "seq" and len(root) == 2 and root[1][0] == "call":
        values.setdefault("_key", key_bytes)
    return encode(program, overrides, values=values, top=top, **kwargs)


def generations_reading(kind, raw):
    names = []
    for label, program, overrides in cs.table_generations(kind):
        try:
            cs._read_compact_layout(raw, kind, program, overrides=overrides)
        except (RecordError, UnicodeError):
            continue
        names.append(label)
    return names


def decoded(kind, rows):
    body, header = table(rows, width=_key_width(kind))
    result = decode_static_table(kind, header, body)
    assert result.refused == (), result.refused
    return result, header, body


def members(kind, raw):
    return {(m.owner, m.name) for m in cs.read_compact_layout(raw, kind).members}


@pytest.mark.parametrize("kind", sorted(cs.TABLE_GENERATIONS))
def test_every_table_generation_still_reads_its_own_minimal_row(kind):
    from cdmw.core.static_table_records import DECODED_TABLES
    from cdmw.core.structured_binary_editor import encode_staticinfo_3840_header

    key_width = _key_width(kind)
    for label, _program, _overrides in cs.table_generations(kind):
        raw = row(kind, 7, label)
        assert label in generations_reading(kind, raw), (kind, label)
        if kind not in DECODED_TABLES:
            continue
        if label in cs.INDEXED_GENERATIONS:
            header = encode_staticinfo_3840_header(2, [((7).to_bytes(key_width, "little"), f"{kind}_7", 0, len(raw))])
            body = raw
        else:
            body, header = table([(7, raw)], width=key_width)
        assert decode_static_table(kind, header, body).refused == ()


def test_detectinfo_reads_the_moved_detail_run_behind_a_presence_byte():
    sense = struct.pack("<9f", 20, -1.396, 1.396, 10, 2, 30, -20, 10, -1) + b"\1\1" + bytes(4)
    absent = row("detectinfo", 1, "3732")
    present = absent[:-1] + b"\1" + sense * 64
    old = row("detectinfo", 3, "pre-3732")

    result, _header, _body = decoded("detectinfo", [(1, absent), (2, present[:0] + row("detectinfo", 2, "3732")[:-1]
                                                       + b"\1" + sense * 64), (3, old)])

    assert [r.key for r in result.records] == [1, 2, 3]
    assert generations_reading("detectinfo", present) == ["3732"] and generations_reading("detectinfo", old) == ["pre-3732"]
    assert ("DetectDetailData", "_detectDetailDataListNew") in members("detectinfo", present)
    detail = next(f for f in result.records[1].fields if f.name == "_detectDetailData")
    assert detail.end - detail.start == 1 + 64 * len(sense)
    with pytest.raises(RecordError):
        cs.read_compact_layout(absent[:-1] + b"\1" + sense * 63, "detectinfo")


def test_skillgroupinfo_reads_its_group_type_and_skill_list():
    skills = struct.pack("<I", 3) + struct.pack("<3I", 13001, 1068, 10278)
    name = text("스킬_무기")
    new = row("skillgroupinfo", 5, "3732", top={"_groupType": b"\1", "_groupName": name, "_skillInfoList": skills})
    old = row("skillgroupinfo", 6, "pre-3732", top={"_groupName": name, "_skillKeyList": skills})

    result, _header, _body = decoded("skillgroupinfo", [(5, new), (6, old)])

    assert generations_reading("skillgroupinfo", new) == ["3732"]
    assert result.records[0].field("_groupType").value == 1
    assert result.records[0].field("_skillInfoList").end - result.records[0].field("_skillInfoList").start == 16
    assert "_groupType" not in {f.name for f in result.records[1].fields}
    # A group type of 1 followed by an empty name reads as a one-character name under the
    # earlier layout: both layouts fit, so the row is refused, not guessed. Every shipped
    # group is named.
    ambiguous = row("skillgroupinfo", 7, "3732", top={"_groupType": b"\1", "_skillInfoList": skills})
    assert generations_reading("skillgroupinfo", ambiguous) == ["pre-3732", "3732"]
    with pytest.raises(RecordError, match="ambiguous"):
        cs.read_compact_layout(ambiguous, "skillgroupinfo")


def test_spawning_pool_reads_its_scene_collect_switch():
    new = row("spawningpoolautospawninfo", 1, "3732", top={"_useSceneCollectSpawn": b"\1"})
    old = row("spawningpoolautospawninfo", 2, "pre-3732")

    result, _header, _body = decoded("spawningpoolautospawninfo", [(1, new), (2, old)])

    assert result.records[0].field("_useSceneCollectSpawn").value == 1
    assert generations_reading("spawningpoolautospawninfo", new) == ["3732"]


def test_uimaptextureinfo_reads_the_platform_icon_fields():
    size, offset = struct.pack("<2f", 12.5, 48.6), struct.pack("<2f", 0.0, 3.6)
    new = row("uimaptextureinfo", 1, "3732", top={"_platformIconSize": size, "_platformIconCenterOffset": offset})
    old = row("uimaptextureinfo", 2, "pre-3732")

    result, _header, _body = decoded("uimaptextureinfo", [(1, new), (2, old)])

    fields = {f.name: f for f in result.records[0].fields}
    assert "_isMovingPlatform" not in fields and "_platformIconZIndex" in fields
    assert new[fields["_platformIconSize"].start:fields["_platformIconSize"].end] == size
    assert len(new) == len(old) + 15
    assert generations_reading("uimaptextureinfo", new) == ["3732"]


NESTED = [
    ("statusinfo", cs._FRAME_EVENT, {"_aiMoveAcc": struct.pack("<f", 0.8), "_aiMoveDcc": struct.pack("<f", 0.8),
                                     "_aiMoveSpeed": struct.pack("<f", 0.75)},
     {("FrameEventAttribute", "_aiMoveSpeed"), ("FrameEventAttribute", "_aiMoveAcc")}),
    ("factionspawndatainfo", cs._PATROL_GROUP, {"_spawnGroupType": b"\2", "_formationInfo": struct.pack("<I", 220)},
     {("PatrolGroupSetData", "_spawnGroupType"), ("PatrolGroupSetData", "_formationInfo")}),
    ("missioninfo", cs._MISSION_RESULT, {"_levelGimmickSceneObjectInfo": struct.pack("<I", 0)},
     {("MissionResultData", "_levelGimmickSceneObjectInfo")}),
]


@pytest.mark.parametrize("kind, target, values, added", NESTED, ids=[item[0] for item in NESTED])
def test_nested_records_read_their_new_fields(kind, target, values, added):
    new = row(kind, 1, "3732", target=target, values=values)
    old = row(kind, 2, "pre-3732", target=target)

    result, _header, _body = decoded(kind, [(1, new), (2, old)])

    assert [r.key for r in result.records] == [1, 2]
    assert added <= members(kind, new) and not added & members(kind, old)
    assert generations_reading(kind, new) == ["3732"] and generations_reading(kind, old) == ["pre-3732"]


def test_stage_game_events_carry_a_further_u32():
    event = cs._STAGE_EVENTS
    new = row("stageinfo", 1, "3732", target=182)
    old = row("stageinfo", 2, "pre-3732", target=182)

    result, _header, _body = decoded("stageinfo", [(1, new), (2, old)])

    assert len(new) == len(old) + 4 and cs.TABLE_GENERATIONS["stageinfo"][1][2][event][2][-1] == ("raw", 4)
    assert generations_reading("stageinfo", new) == ["3732"] and generations_reading("stageinfo", old) == ["pre-3732"]
    assert ("GameEventExecuteData", "_gameEventType") in members("stageinfo", new)
    assert [r.key for r in result.records] == [1, 2]


def test_rows_without_the_changed_records_read_the_same_under_both_layouts():
    for kind in ("statusinfo", "factionspawndatainfo", "missioninfo", "stageinfo"):
        raw = row(kind, 3, "3732")
        assert raw == row(kind, 3, "pre-3732")
        assert generations_reading(kind, raw) == ["pre-3732", "3732"]
        cs.read_compact_layout(raw, kind)  # the same layout twice is one candidate, not an ambiguity


def test_a_curated_value_of_a_repaired_table_edits_in_place():
    new = row("statusinfo", 1, "3732", target=cs._FRAME_EVENT,
              values={"_aiMoveSpeed": struct.pack("<f", 0.75)}, top={"_isResetOnRevive": b"\0"})
    result, header, body = decoded("statusinfo", [(1, new)])

    edit = apply_field_edits("statusinfo", header, body, {(1, "_isResetOnRevive"): 1})

    span = result.records[0].field("_isResetOnRevive")
    changed = [i for i, (a, b) in enumerate(zip(body, edit.body)) if a != b]
    assert changed == [span.start] and decode_static_table("statusinfo", header, edit.body).refused == ()


@pytest.mark.parametrize("kind, reader, names", [
    ("inventory", 188, ("_keyGuideText", "_moveAllkeyGuideText", "_modalText", "_conditionFailText")),
    ("factionnode", 128, ("_operationName",)),
])
def test_4084_local_string_keys_and_earlier_inline_values(kind, reader, names):
    from cdmw.core.static_table_records import proven_scalar_rules

    # Supply the field bytes independently of the schema under test. Older references
    # have a category, a 64-bit id and a counted string. A zero key still takes four bytes.
    inline = {name: struct.pack("<BQ", 1, i) + text(str(i)) for i, name in enumerate(names, 1)}
    keys = {name: struct.pack("<I", 0 if i == 1 else 0xDEAD0000 + i) for i, name in enumerate(names)}
    for values, expected in ((inline, ["3840", "3999"]), (keys, ["4084"])):
        raw = row(kind, 7, "3999", target=reader, values=values)
        layout = cs.read_compact_layout(raw, kind, key_layout="indexed")
        assert {m.name: raw[m.span.start:m.span.end] for m in layout.members if m.name in names} == values
        assert generations_reading(kind, raw) == expected
        with pytest.raises((RecordError, UnicodeError)):
            cs.read_compact_layout(raw[:-1], kind, key_layout="indexed")

    _, editable = proven_scalar_rules(kind)
    assert not any(name in names for owner, name in editable)


def test_3999_schema_deltas_and_condition_shift():
    from cdmw.core.structured_binary_editor import encode_staticinfo_3840_header

    for kind, absent_field in (("gimmickgroupinfo", "_isHousingGimmick"), ("gimmickinfo", "_isHousingGimmick")):
        raw = row(kind, 9, "3999")
        layout = cs.read_compact_layout(raw, kind, key_layout="indexed")
        assert absent_field not in layout.fields

    for kind, expected_member in (
        ("detectreactioninfo", ("DetectReactionInfo", "_stealthReactionType")),
        ("housingobjectinfo", ("HousingObjectInfo", "_dyeingColorPalleteInfo")),
        ("characterinfo", ("CharacterInfo", "_transformCondition")),
    ):
        raw = row(kind, 9, "3999")
        layout = cs.read_compact_layout(raw, kind, key_layout="indexed")
        if expected_member[1] in layout.fields:
            assert expected_member[1] in layout.fields
        else:
            assert expected_member in {(m.owner, m.name) for m in layout.members}

    # ConditionData type 505 (0-byte leaf in 1.0.0.3999) + new type 91 refusal.
    leaf_505 = b"\1\3" + (505).to_bytes(2, "little") + b"\0\0\0\0"
    cond_raw = row("conditioninfo", 11, "3999", top={"_gameCondition": leaf_505})
    assert cs.read_compact_layout(cond_raw, "conditioninfo", key_layout="indexed").kind == "conditioninfo"
    shifted_91 = b"\1\3" + (91).to_bytes(2, "little") + b"\0\0\0\0"
    bad_raw = row("conditioninfo", 12, "3999", top={"_gameCondition": shifted_91})
    root_3999, over_3999 = cs._table_3999_spec("conditioninfo")
    with pytest.raises(RecordError, match="not been qualified"):
        cs._read_compact_layout(bad_raw, "conditioninfo", root_3999, overrides=over_3999)
