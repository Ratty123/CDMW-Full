"""Bounded, address-free layouts for the DLC static-table serialization."""
from types import MappingProxyType

from cdmw.core._compact_static_schema import READERS, TABLE_READERS
from cdmw.core.new_item_record import Cursor, RecordError


# (record bytes, walk steps). Faction and quest rows carry whole relation and
# stage graphs (largest shipped rows about 204 KiB and 1.5 MiB); deep condition
# trees and gimmick scripts need more steps or bytes than an item row.
_RECORD_LIMITS = {
    "faction": (1 << 20, 4_000_000),
    "questinfo": (4 << 20, 16_000_000),
    "conditioninfo": (65536, 1_000_000),
    "gimmickinfo": (1 << 20, 4_000_000),
    "gimmickgroupinfo": (1 << 20, 4_000_000),
    "factionnodespawninfo": (1 << 20, 4_000_000),
}
_DEFAULT_LIMITS = (65536, 200000)
# Condition logic nests AND/OR/NOT nodes; each level costs about four walk levels
# and the deepest shipped condition needs about 300.
_DEPTH_LIMIT = 400

# 1.0.0.3527 inserts two UTF-8 strings after _filterType. The executable hashes
# the socket name after reading its length and bytes; the wire value is text.
# Keep the earlier grammar for old packages and require exactly one complete walk.
# The two corrected spelling labels in that executable retain their existing API names.
_ITEMINFO_BASE = READERS[TABLE_READERS["iteminfo"]]
_SOUND_INSERT = next(i + 1 for i, op in enumerate(_ITEMINFO_BASE)
                     if isinstance(op, tuple) and op[:3] == ("field", "ItemInfo", "_filterType"))
_ITEMINFO_3527 = (
    *_ITEMINFO_BASE[:_SOUND_INSERT],
    ("field", "ItemInfo", "_soundNameOnMaxCharged", ("text",)),
    ("field", "ItemInfo", "_soundSocketNameOnMaxCharged", ("text",)),
    *_ITEMINFO_BASE[_SOUND_INSERT:],
)
# 1.0.0.3732 adds two one-byte fields. ItemInfo._discardSingleCount sits in the
# run of one-byte flags before _itemType. Parsing alone accepts it anywhere in
# that run; the shield flags only line up with shield items when it comes before
# _isTowerShieldItem, and the executable's field labels (stored in reverse field
# order: _useAveragePrice, _discardSingleCount, _discardable) place it after
# _discardable. PageData gains _uiTextureRotationType after
# _rightPageRelatedKnowledgeInfo, placed by the labels the same way; fixed and
# dynamic page lists share the record and both decode on 3732.
def _insert_after(program, owner, name, *ops):
    at = next(i + 1 for i, op in enumerate(program)
              if isinstance(op, tuple) and op[:3] == ("field", owner, name))
    return (*program[:at], *ops, *program[at:])


_PAGE_BASE = READERS[808][1][2]
assert _PAGE_BASE[-1][:3] == ("field", "PageData", "_rightPageRelatedKnowledgeInfo")
_PAGE_3732 = (*_PAGE_BASE, ("field", "PageData", "_uiTextureRotationType", ("raw", 1)))
_ITEMINFO_3732 = tuple(
    ("field", "ItemInfo", op[2], ("presence", ("seq", ("array", 4, _PAGE_3732))))
    if isinstance(op, tuple) and op[0] == "field" and op[2] in ("_fixedPageDataList", "_dynamicPageDataList")
    else op
    for op in _insert_after(_ITEMINFO_3527, "ItemInfo", "_discardable",
                            ("field", "ItemInfo", "_discardSingleCount", ("raw", 1))))
assert READERS[513] == ("optional", 808)
# Oldest first. A row must match exactly one; each later build adds bytes, so a
# row from one build cannot complete under another's grammar by accident.
ITEMINFO_GENERATIONS = (("pre-3527", _ITEMINFO_BASE), ("3527", _ITEMINFO_3527), ("3732", _ITEMINFO_3732))

_DROPSET_BASE = READERS[TABLE_READERS["dropsetinfo"]]
_VEHICLE_INSERT = next(i + 1 for i, op in enumerate(_DROPSET_BASE)
                       if isinstance(op, tuple) and op[:3] == ("field", "DropSetInfo", "_isEqualPercent"))
_DROPSET_3663 = (
    *_DROPSET_BASE[:_VEHICLE_INSERT],
    ("field", "DropSetInfo", "_isToVehicle", ("raw", 1)),
    *_DROPSET_BASE[_VEHICLE_INSERT:],
)
# 1.0.0.3663 reads two further GimmickInfo members after _lookAtDataList. Every
# shipped row stores each as one zero byte, so each is read as an absent
# presence-flagged value; a present value has no qualified shape and is refused.
# The names are the executable's member labels. No shipped row tells the two
# apart, so their order follows the order of those labels.
_GIMMICKINFO_BASE = READERS[TABLE_READERS["gimmickinfo"]]
_CONSTRAINT_INSERT = next(i + 1 for i, op in enumerate(_GIMMICKINFO_BASE)
                          if isinstance(op, tuple) and op[:3] == ("field", "GimmickInfo", "_lookAtDataList"))
_GIMMICKINFO_3663 = (
    *_GIMMICKINFO_BASE[:_CONSTRAINT_INSERT],
    ("field", "GimmickInfo", "_autoTargetingConstraintDataList", ("presence", ("unsupported",))),
    ("field", "GimmickInfo", "_gimmickConstraintDataList", ("presence", ("unsupported",))),
    *_GIMMICKINFO_BASE[_CONSTRAINT_INSERT:],
)
# ConditionData's u16 type switch. 1.0.0.3663 adds type 144, so the older types
# 144 to 500 arrive as 145 to 501. No shipped row uses the new type, so its
# payload is not qualified. The executable names 504 types, one more than this
# move explains, and shipped rows use none above 501, so it is unknown whether
# 502 or 503 holds the older 501: both are not qualified. A row that reads no
# type from 144 up is the same under both numberings and is walked once.
_CONDITION_TYPES = 941
_CONDITION_SWITCH = READERS[_CONDITION_TYPES]
_NEW_CONDITION_TYPE = 144
assert _CONDITION_SWITCH[:2] == ("variant", 2) and sorted(_CONDITION_SWITCH[-1]) == list(range(502))
_CONDITION_SWITCH_3663 = (*_CONDITION_SWITCH[:-1], MappingProxyType({
    **{tag: case for tag, case in _CONDITION_SWITCH[-1].items() if tag < _NEW_CONDITION_TYPE},
    _NEW_CONDITION_TYPE: ("unsupported",),
    **{tag + 1: case for tag, case in _CONDITION_SWITCH[-1].items() if _NEW_CONDITION_TYPE <= tag < 501},
    502: ("unsupported",),
    503: ("unsupported",),
}))


# 1.0.0.3732 layouts (patch register P-31, P-35). Each new field is placed from the
# executable's read-failure labels ("<Owner>의 <field>를 읽어들이는데 실패했다"), which sit
# in reverse field order beside their owner (`tools/diff_static_schemas.py` lists them),
# and every placement decodes every shipped 1.0.0.3732 base and DLC row. Where several
# positions inside a run of equal-width reads decode alike, the labels decide; where the
# labels name a field the bytes do not show, it is a label for a read the 1.0.0.3446
# schema already has under another name, and the schema's names are kept
# (AutoSpawnTargetData._spawnTerrainType, PatrolGroupSetData._navigationMoveType,
# SequencerStageChartDesc_SpawnDesc._voxelType). The earlier layout stays accepted for
# older packages; a row must match exactly one.
def _reader_of(owner, name):
    found = [index for index, op in enumerate(READERS) if op[0] == "seq"
             and any(isinstance(child, tuple) and child[:3] == ("field", owner, name) for child in op[1:])]
    assert len(found) == 1, (owner, name, found)
    return found[0]


def _with_fields(program, owner, after, *fields):
    """`program` with new ("field", owner, name, op) entries after the last read of `after`
    (the start when `after` is empty)."""
    ops = list(program[1:])
    at = 0 if not after else max(i for i, op in enumerate(ops)
                                 if isinstance(op, tuple) and op[:3] == ("field", owner, after)) + 1
    return ("seq", *ops[:at], *(("field", owner, name, op) for name, op in fields), *ops[at:])


def _without_field(program, owner, name):
    assert sum(1 for op in program[1:] if isinstance(op, tuple) and op[:3] == ("field", owner, name)) == 1
    return ("seq", *(op for op in program[1:] if not (isinstance(op, tuple) and op[:3] == ("field", owner, name))))


def _renamed(program, owner, old, new):
    assert sum(1 for op in program[1:] if isinstance(op, tuple) and op[:3] == ("field", owner, old)) == 1
    return ("seq", *((op[0], owner, new, op[3]) if isinstance(op, tuple) and op[:3] == ("field", owner, old) else op
                     for op in program[1:]))


def _root(kind):
    program = READERS[TABLE_READERS[kind]]
    assert program[0] == "seq"
    return program


_DETECT_SENSE = _reader_of("DetectSenseData", "_frontDistance")
# DetectDetailInfo's 64-entry DetectSenseData run, retired as a table after 1.0.0.3576, now
# rides in DetectInfo behind a presence byte (absent on 25 of the 44 shipped rows).
_DETECTINFO_3732 = (*_root("detectinfo"), ("field", "DetectInfo", "_detectDetailData", ("presence", (
    "seq", ("field", "DetectDetailData", "_detectDetailDataListNew", ("repeat", 64, ("call", _DETECT_SENSE)))))))
# SkillGroupInfo gains a one-byte _groupType; the u32 skill list is now labelled _skillInfoList.
_SKILLGROUP_3732 = _renamed(_with_fields(_root("skillgroupinfo"), "SkillGroupInfo", "_isBlocked",
                                         ("_groupType", ("raw", 1))),
                            "SkillGroupInfo", "_skillKeyList", "_skillInfoList")
# A one-byte switch before the trailing hash; 0 or 1 on every shipped row only in this position.
_SPAWNPOOL_3732 = _with_fields(_root("spawningpoolautospawninfo"), "SpawningPoolAutoSpawnInfo", "_meshNameList",
                               ("_useSceneCollectSpawn", ("raw", 1)))
# _isMovingPlatform is gone, _platformZIndex is now _platformIconZIndex, and two float pairs
# (icon size, icon centre offset) follow the scale range.
_UIMAP_3732 = _with_fields(
    _renamed(_without_field(_root("uimaptextureinfo"), "UIMapTextureInfo", "_isMovingPlatform"),
             "UIMapTextureInfo", "_platformZIndex", "_platformIconZIndex"),
    "UIMapTextureInfo", "_maxScale", ("_platformIconSize", ("raw", 8)), ("_platformIconCenterOffset", ("raw", 8)))
# Three AI movement multipliers (floats, 0.7-1 on shipped rows) in a status's frame events.
_FRAME_EVENT = _reader_of("FrameEventAttribute", "_moveSpeed")
_FRAME_EVENT_3732 = _with_fields(
    _with_fields(READERS[_FRAME_EVENT], "FrameEventAttribute", "_moveSpeed",
                 ("_aiMoveAcc", ("raw", 4)), ("_aiMoveDcc", ("raw", 4))),
    "FrameEventAttribute", "_jumpHeight", ("_aiMoveSpeed", ("raw", 4)))
# A patrol group now opens with its group type and formation (they also stay on each party).
_PATROL_GROUP = _reader_of("PatrolGroupSetData", "_partyDataList")
_PATROL_GROUP_3732 = _with_fields(READERS[_PATROL_GROUP], "PatrolGroupSetData", "",
                                  ("_spawnGroupType", ("raw", 1)), ("_formationInfo", ("raw", 4)))
# A mission result names a level gimmick scene object (u32, 0 on every shipped result).
_MISSION_RESULT = _reader_of("MissionResultData", "_missionResultType")
_MISSION_RESULT_3732 = _with_fields(READERS[_MISSION_RESULT], "MissionResultData", "_completeStageInfo",
                                    ("_levelGimmickSceneObjectInfo", ("raw", 4)))
# Each entry of a stage's game event map carries a further u32 after its GameEventExecuteData
# (whose own four reads are unchanged: ItemInfo decodes them as before). The entry has no labels.
_SEQUENCER_STAGE = _reader_of("StageInfo_SequencerStage", "_stageGameEventDataList")
_STAGE_EVENTS = next(op[3][1] for op in READERS[_SEQUENCER_STAGE][1:]
                     if isinstance(op, tuple) and op[:3] == ("field", "StageInfo_SequencerStage", "_stageGameEventDataList"))
assert READERS[_STAGE_EVENTS][0] == "array" and READERS[_STAGE_EVENTS][2][1] == ("raw", 4), READERS[_STAGE_EVENTS]
_STAGE_EVENTS_3732 = ("array", 4, (*READERS[_STAGE_EVENTS][2], ("raw", 4)))

_NO_OVERRIDES = MappingProxyType({})
_LAYOUTS_3732 = {
    "detectinfo": (_DETECTINFO_3732, {}),
    "skillgroupinfo": (_SKILLGROUP_3732, {}),
    "spawningpoolautospawninfo": (_SPAWNPOOL_3732, {}),
    "uimaptextureinfo": (_UIMAP_3732, {}),
    "statusinfo": (_root("statusinfo"), {_FRAME_EVENT: _FRAME_EVENT_3732}),
    "factionspawndatainfo": (_root("factionspawndatainfo"), {_PATROL_GROUP: _PATROL_GROUP_3732}),
    "missioninfo": (_root("missioninfo"), {_MISSION_RESULT: _MISSION_RESULT_3732}),
    "stageinfo": (_root("stageinfo"), {_STAGE_EVENTS: _STAGE_EVENTS_3732}),
}
#: (label, root program, reader overrides) per table, oldest first; tables not listed have one.
TABLE_GENERATIONS = MappingProxyType({
    "iteminfo": tuple((label, program, _NO_OVERRIDES) for label, program in ITEMINFO_GENERATIONS),
    "gimmickinfo": (("pre-3663", _GIMMICKINFO_BASE, _NO_OVERRIDES), ("3663", _GIMMICKINFO_3663, _NO_OVERRIDES)),
    **{kind: (("pre-3732", _root(kind), _NO_OVERRIDES), ("3732", program, MappingProxyType(overrides)))
       for kind, (program, overrides) in _LAYOUTS_3732.items()},
})


def table_generations(kind):
    """(label, root program, reader overrides) for every layout `kind` is read with, oldest first."""
    return TABLE_GENERATIONS.get(kind) or ((kind, READERS[TABLE_READERS[kind]], _NO_OVERRIDES),)


def read_compact_layout(raw, kind="iteminfo"):
    programs = TABLE_GENERATIONS.get(kind) or ((kind, None, _NO_OVERRIDES),)
    candidates, errors, failures = [], [], []
    try:
        return _select_compact_layout(raw, kind, programs, candidates, errors, failures)
    finally:
        # A kept exception's traceback holds this read's frames, and the list holds the
        # exception: a cycle that only the garbage collector could free. Snapshots read
        # tens of thousands of rows, and the window thread's collections then freed them.
        failures.clear()


def _select_compact_layout(raw, kind, programs, candidates, errors, failures):
    for label, program, overrides in programs:
        drop_seen = set()
        for enchant_width in (2, 3):
            # A row without DropInfoData has identical layouts. Do not walk it twice.
            if enchant_width == 3 and not drop_seen and kind != "dropsetinfo":
                break
            condition_seen = set()
            for conditions_3663 in (False, True):
                if conditions_3663 and not condition_seen:
                    break
                try:
                    selected = _DROPSET_3663 if kind == "dropsetinfo" and enchant_width == 3 else program
                    layout = _read_compact_layout(raw, kind, selected, enchant_width=enchant_width, drop_seen=drop_seen,
                                                  conditions_3663=conditions_3663, condition_seen=condition_seen,
                                                  overrides=overrides)
                    if layout not in candidates:
                        candidates.append(layout)
                except (RecordError, UnicodeError) as exc:
                    errors.append(f"{label}: {exc}")
                    failures.append(exc)
    if len(candidates) != 1:
        if kind != "iteminfo":
            if not candidates:
                # The newest layout tried is the one the current game writes.
                raise failures[-1]
            raise RecordError("Unsupported or ambiguous compact static layout.")
        detail = "; ".join(errors) if not candidates else "more than one known layout matches"
        raise RecordError(f"Unsupported or ambiguous compact ItemInfo layout ({detail}).")
    return candidates[0]


def _read_compact_layout(raw, kind, program=None, *, enchant_width=2, drop_seen=None,
                         conditions_3663=False, condition_seen=None, overrides=None):
    from cdmw.core.item_layout import ItemLayout, Member, Span

    size_limit, step_limit = _RECORD_LIMITS.get(kind, _DEFAULT_LIMITS)
    if kind not in TABLE_READERS or not isinstance(raw, (bytes, bytearray)) or not 1 <= len(raw) <= size_limit:
        raise RecordError("Unsupported compact static record.")
    cursor = Cursor(raw)
    fields, members = {}, []
    steps = 0

    def walk(op, path=(), depth=0):
        nonlocal steps
        steps += 1
        if depth > _DEPTH_LIMIT or steps > step_limit:
            raise RecordError("Compact static record exceeds the layout limit.")
        code = op[0]
        if code == 'unsupported':
            raise RecordError('This compact static variant has not been qualified.')
        if code == "raw":
            cursor.take(op[1])
        elif code == "text":
            # Gimmick tables embed state-handler XML longer than the 4 KiB item-text bound.
            cursor.take(cursor.count(limit=size_limit)).decode("utf-8")
        elif code == "seq":
            for child in op[1:]:
                walk(child, path, depth + 1)
        elif code == "call":
            if op[1] == _CONDITION_TYPES and conditions_3663:
                walk(_CONDITION_SWITCH_3663, path, depth + 1)
            else:
                walk(overrides[op[1]] if overrides and op[1] in overrides else READERS[op[1]], path, depth + 1)
        elif code in ("optional", "presence"):
            present = cursor.unpack("B")
            if present not in (0, 1):
                raise RecordError("Invalid compact static presence flag.")
            if present:
                if code == "optional":
                    walk(overrides[op[1]] if overrides and op[1] in overrides else READERS[op[1]], path, depth + 1)
                else:
                    walk(op[1], path, depth + 1)
        elif code in ("array", "repeat"):
            count = int.from_bytes(cursor.take(op[1]), "little") if code == "array" else op[1]
            if not 0 <= count <= 65536:
                raise RecordError(f"Compact static list exceeds the supported bound at {path}.")
            for index in range(count):
                walk(op[2], path + (index,), depth + 1)
        elif code == "field":
            _, owner, name, child = op
            if owner == "DropInfoData" and name == "_enchantLevel":
                # Build 1.0.0.3663 reads a further opaque byte after the i16
                # enchantment level, before the result-specific reference.
                # It shares the executable's enchantment field/error label.
                child = ("raw", enchant_width)
                if drop_seen is not None:
                    drop_seen.add(True)
            start = cursor.pos
            try:
                walk(child, path + (name,), depth + 1)
            except (RecordError, UnicodeError) as exc:
                if kind == "iteminfo" and not path:
                    raise RecordError(f"ItemInfo.{name} at row offset 0x{start:X}: {exc}") from exc
                raise
            span = Span(start, cursor.pos)
            if not path:
                previous = fields.get(name)
                if previous is not None:
                    if previous.end != start:
                        raise RecordError("Ambiguous compact static field.")
                    span = Span(previous.start, cursor.pos)
                fields[name] = span
            else:
                members.append(Member(owner, name, path, span))
        elif code in ("variant", "tagged"):
            tag = int.from_bytes(cursor.take(op[1]), "little")
            if op is _CONDITION_SWITCH and tag >= _NEW_CONDITION_TYPE and condition_seen is not None:
                condition_seen.add(True)
            if tag not in op[-1]:
                raise RecordError("Unsupported compact static discriminant.")
            if code == "tagged":
                walk(op[2], path, depth + 1)
            walk(op[-1][tag], path, depth + 1)
        else:
            raise RecordError("Unknown compact static layout operation.")

    try:
        walk(program if program is not None else READERS[TABLE_READERS[kind]])
    finally:
        # walk calls itself through its own closure cell. Empty the cell so the cycle
        # does not keep this read's cursor, fields and members for a collection.
        walk = None
    cursor.finish()
    return ItemLayout(bytes(raw), kind, "compact", MappingProxyType(fields), tuple(members), ())


def _find_field_shape(op, field):
    # A module function, not a closure that calls itself: such a closure is a cycle.
    if op[0] == "field":
        return op[3] if op[2] == field else None
    if op[0] in ("seq", "repeat"):
        for child in op[1:]:
            if isinstance(child, tuple):
                found = _find_field_shape(child, field)
                if found is not None:
                    return found
    return None


def _field_shape(kind, field):
    op = _find_field_shape(READERS[TABLE_READERS[kind]], field)
    for _label, program, _overrides in reversed(TABLE_GENERATIONS.get(kind, ())):
        if op is not None:
            break
        op = _find_field_shape(program, field)
    if op is None:
        raise RecordError("This compact static generation has no such field.")
    while op[0] == "call" or op[0] == "seq" and len(op) == 2:
        op = READERS[op[1]] if op[0] == "call" else op[1]
    return op


def field_payload(layout, field):
    """Return the declared field payload, or None for an absent optional value."""
    data = layout.data(field)
    if layout.generation == "compact" and _field_shape(layout.kind, field)[0] in ("optional", "presence"):
        return data[1:] if data[0] else None
    return data


def field_bytes(layout, field, payload):
    """Wrap an edited payload with the presence byte required by this field."""
    if layout.generation == "compact" and _field_shape(layout.kind, field)[0] in ("optional", "presence"):
        return b"\0" if payload is None else b"\1" + bytes(payload)
    if payload is None:
        raise RecordError("A required static field cannot be absent.")
    return bytes(payload)
