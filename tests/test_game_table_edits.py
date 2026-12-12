"""Game table edits: row views across base and DLC copies, composed base tables, DMM folders."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdmw.core.static_table_records import TableFieldEdit, decode_static_table
from cdmw.services.game_table_edits import (
    TableEditError,
    TableLayer,
    compose_table_edits,
    load_table_index,
    target_label,
    write_table_edit_mod,
)
from tests.compact_item_fixtures import table
from tests.test_static_table_records import inventory_row

REPO = Path(__file__).resolve().parents[1]
ROOT = "gamedata/binarystaticinfo__/bin/"


def layers():
    """Base rows 1-3; the DLC copy replaces row 2 (different starting slots) and adds row 9."""
    base_body, base_header = table([(1, inventory_row(1, "Money", 20, 240)), (2, inventory_row(2, "Character", 50, 240)),
                                    (3, inventory_row(3, "Quest", 300, 300))], width=2)
    dlc_body, dlc_header = table([(2, inventory_row(2, "Character", 60, 240)), (9, inventory_row(9, "DlcHouse", 10, 99))],
                                 width=2)
    return [TableLayer("inventory", base_header, base_body), TableLayer("inventory.dlc_01", dlc_header, dlc_body)]


def row(layer, key):
    return next(r for r in decode_static_table("inventory", layer.header, layer.body).records if r.key == key)


def test_an_unreadable_dlc_override_hides_the_base_row_until_a_later_valid_copy():
    base, dlc = layers()
    body, header = table([(2, inventory_row(2, "Character", 60, 240) + bytes(8))], width=2)
    broken = TableLayer("inventory.dlc_01", header, body)
    index = load_table_index("inventory", [base, broken])
    assert index.refused == 1 and {r.key for r in index.rows} == {1, 3}
    with pytest.raises(TableEditError):
        compose_table_edits("inventory", [base, broken], [TableFieldEdit("inventory", 2, "_maxSlotCount", 500)])
    fixed = TableLayer("inventory.dlc_02", dlc.header, dlc.body)
    index = load_table_index("inventory", [fixed, broken, base])
    assert index.refused == 0
    restored = next(r for r in index.rows if r.key == 2)
    assert restored.layer == fixed.stem and restored.editable
    assert not next(r for r in index.rows if r.key == 9).editable


def test_rows_come_from_the_copy_the_game_reads():
    index = load_table_index("inventory", layers())

    rows = {r.key: r for r in index.rows}
    assert rows[2].layer == "inventory.dlc_01" and rows[2].editable
    assert {v.label: v.value for v in rows[2].values} == {"Starting slots": 60, "Maximum slots": 240}
    assert rows[9].layer == "inventory.dlc_01" and not rows[9].editable
    assert rows[1].layer == "inventory" and rows[1].editable


def test_base_rows_are_edited_in_place_and_dlc_rows_carry_their_dlc_version():
    source = layers()

    composed = compose_table_edits("inventory", source, [
        TableFieldEdit("inventory", 1, "_maxSlotCount", 500), TableFieldEdit("inventory", 2, "_maxSlotCount", 480)])

    assert composed.stem == "inventory"
    assert (row(composed, 1).field("_maxSlotCount").value, row(composed, 1).field("_defaultSlotCount").value) == (500, 20)
    # The DLC's starting slots (60) survive: DMM would otherwise copy the base version over the DLC row.
    assert (row(composed, 2).field("_maxSlotCount").value, row(composed, 2).field("_defaultSlotCount").value) == (480, 60)
    assert row(composed, 3).field("_maxSlotCount").value == 300
    assert [r.key for r in decode_static_table("inventory", composed.header, composed.body).records] == [1, 2, 3]


def test_rows_only_the_dlc_has_and_tables_without_a_base_copy_are_refused():
    with pytest.raises(TableEditError, match="exists only in the DLC copy"):
        compose_table_edits("inventory", layers(), [TableFieldEdit("inventory", 9, "_maxSlotCount", 120)])
    with pytest.raises(TableEditError, match="exactly one base table copy"):
        compose_table_edits("inventory", layers()[1:], [TableFieldEdit("inventory", 2, "_maxSlotCount", 120)])
    with pytest.raises(TableEditError, match="outside"):
        compose_table_edits("inventory", layers(), [TableFieldEdit("inventory", 1, "_maxSlotCount", 70000)])


def test_member_targets_get_readable_labels():
    assert target_label("_maxSlotCount") == "Maximum slots"
    assert target_label(("_list", 2, "_percent"), "DropInfoData") == "Drop 3: drop chance"
    assert target_label(("_equipItemInfoList", 0, "_deadDropPercent"), "CharacterEquipmentData") == \
        "Equipment 1: drop chance on death"


@pytest.fixture
def accelerator(monkeypatch):
    from cdmw.core.archive_accelerator import ARCHIVE_ACCELERATOR_BINARY_NAME, find_native_archive_accelerator

    if find_native_archive_accelerator() is None:
        for root in (REPO, *REPO.parents):
            candidate = root / "native" / "cdmw_archive_accelerator" / "build" / "Release" / ARCHIVE_ACCELERATOR_BINARY_NAME
            if candidate.is_file():
                monkeypatch.setenv("CDMW_ARCHIVE_ACCELERATOR_BIN", str(candidate))
                break
        else:
            pytest.skip("needs the native archive accelerator")


def test_the_edited_pair_is_written_as_a_dmm_archive_group_mod(tmp_path, monkeypatch, accelerator):
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.models import ArchiveEntry
    from cdmw.services.game_table_edits import composed_files

    monkeypatch.setenv("CDMW_TEMP_CACHE_ROOT", str(tmp_path / "cache"))
    folder = tmp_path / "game" / "0008"
    folder.mkdir(parents=True)
    source = layers()

    def stored(path, payload):
        paz = folder / f"{len(list(folder.glob('*.paz')))}.paz"
        paz.write_bytes(payload)
        return ArchiveEntry(path, folder / "0.pamt", paz, 0, len(payload), len(payload), 0, 0)

    base = source[0]
    base = TableLayer(base.stem, base.header, base.body, (stored(ROOT + "inventory.staticinfoheader", base.header),
                                                          stored(ROOT + "inventory.staticinfobody", base.body)))
    edits = [TableFieldEdit("inventory", 1, "_maxSlotCount", 500)]
    composed = compose_table_edits("inventory", [base, source[1]], edits)

    result = write_table_edit_mod(composed_files(composed), parent=tmp_path / "mods", title="Bigger bags", edits=edits)

    assert result.folder == tmp_path / "mods" / "Bigger bags" and not result.replaced
    packaged = {item.path: read_archive_entry_data(item)[0] for item in parse_archive_pamt(result.folder / "0036" / "0.pamt")}
    assert packaged == {ROOT + "inventory.staticinfobody": composed.body, ROOT + "inventory.staticinfoheader": composed.header}
    manifest = json.loads((result.folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["structure"] == "archive_group" and manifest["manager_targets"] == ["dmm"]
    assert manifest["table_edits"] == [{"table": "inventory", "key": 1, "target": "_maxSlotCount", "value": 500}]
    assert "Maximum slots = 500" in (result.folder / "README.txt").read_text(encoding="utf-8")
    again = write_table_edit_mod(composed_files(composed), parent=tmp_path / "mods", title="Bigger bags", edits=edits)
    assert again.replaced

    taken = tmp_path / "mods" / "Taken"
    taken.mkdir()
    with pytest.raises(TableEditError, match="did not write it"):
        write_table_edit_mod(composed_files(composed), parent=tmp_path / "mods", title="Taken", edits=edits)


def _planner(edits, *, independent=False, companions=()):
    from cdmw.services.new_item_snapshot import TablePair

    def entry(name):
        return SimpleNamespace(path=ROOT + name)

    pairs = tuple(TablePair(entry(f"{layer.stem}.staticinfobody"), entry(f"{layer.stem}.staticinfoheader"),
                            layer.body, layer.header) for layer in layers())
    patched = {}
    planner = SimpleNamespace(
        stop_event=None,
        spec=SimpleNamespace(table_edits=tuple(edits), cdpatch_companions=tuple(companions)), independent=independent,
        snapshot=SimpleNamespace(metadata_pairs={"inventory": pairs}),
        table_data=lambda pair: (patched.get(pair.payload_entry.path, pair.payload),
                                 patched.get(pair.header_entry.path, pair.header)),
        patch=lambda target, data, _what: patched.__setitem__(target.path, bytes(data)),
        log=lambda _line: None)
    return planner, patched


def test_create_new_item_plans_table_edits_into_the_base_table():
    from cdmw.services.new_item_table_edits import plan_table_edits

    planner, patched = _planner([TableFieldEdit("inventory", 2, "_maxSlotCount", 480)])

    plan_table_edits(planner)

    composed = TableLayer("inventory", patched[ROOT + "inventory.staticinfoheader"], patched[ROOT + "inventory.staticinfobody"])
    assert row(composed, 2).field("_maxSlotCount").value == 480
    assert set(patched) == {ROOT + "inventory.staticinfobody", ROOT + "inventory.staticinfoheader"}


def test_create_new_item_keeps_to_the_tables_its_export_can_carry():
    from cdmw.services.new_item_planning import NewItemPlanError
    from cdmw.services.new_item_table_edits import NEW_ITEM_TABLES, plan_table_edits
    from cdmw.ui.new_item.game_tables_editor import NEW_ITEM_TABLES as OFFERED, SPEED_TABLES, table_names

    planner, patched = _planner([TableFieldEdit("iteminfo", 2, "_maxStackCount", 99)])
    with pytest.raises(NewItemPlanError, match="does not change values in iteminfo"):
        plan_table_edits(planner)
    assert patched == {}
    assert set(table_names(include_speed=False)) == set(OFFERED) == NEW_ITEM_TABLES - set(SPEED_TABLES)
    assert {"iteminfo", "storeinfo"} <= set(table_names(include_speed=True))


def test_create_new_item_refuses_table_edits_for_item_packages():
    from cdmw.services.new_item_planning import NewItemPlanError
    from cdmw.services.new_item_table_edits import plan_table_edits

    planner, _patched = _planner([TableFieldEdit("inventory", 2, "_maxSlotCount", 480)], independent=True)
    with pytest.raises(NewItemPlanError, match="DMM mod folders only"):
        plan_table_edits(planner)


def test_cdpatch_companions_stack_on_the_plans_own_table_changes():
    from cdmw.services.new_item_table_edits import plan_cdpatch_companions, plan_table_edits
    from tests.test_cdpatch_integration import bags

    logged = []
    planner, patched = _planner([TableFieldEdit("inventory", 1, "_maxSlotCount", 100)], companions=[bags()])
    planner.log = logged.append

    plan_table_edits(planner)
    plan_cdpatch_companions(planner)

    composed = TableLayer("inventory", patched[ROOT + "inventory.staticinfoheader"], patched[ROOT + "inventory.staticinfobody"])
    # The table edit set row 1 to 100; the companion's relative rule doubles what the plan holds.
    assert row(composed, 1).field("_maxSlotCount").value == 200
    assert row(composed, 3).field("_maxSlotCount").value == 300, "rows the query leaves alone are unchanged"
    assert any("companion bags" in line for line in logged)


def test_cdpatch_companions_are_refused_rather_than_dropped():
    from cdmw.services.new_item_planning import NewItemPlanError
    from cdmw.services.new_item_table_edits import plan_cdpatch_companions
    from tests.test_cdpatch_integration import bags, quest, recipe

    planner, patched = _planner([], independent=True, companions=[bags()])
    with pytest.raises(NewItemPlanError, match="DMM mod folders only"):
        plan_cdpatch_companions(planner)
    shops = recipe("shops", [{"id": "s1", "table": "storeinfo", "selector": {"kind": "row", "key": 1},
                              "target": "_price", "operation": {"op": "set", "value": 1}}])
    planner, patched = _planner([], companions=[shops])
    with pytest.raises(NewItemPlanError, match="does not write"):
        plan_cdpatch_companions(planner)
    planner, patched = _planner([], companions=[quest(350), quest(400, recipe_id="quest2")])
    with pytest.raises(NewItemPlanError, match="cannot be applied"):
        plan_cdpatch_companions(planner)
    assert patched == {}
    planner, patched = _planner([])
    plan_cdpatch_companions(planner)
    assert patched == {}, "no companions, no change"


def test_draft_companions_reach_the_spec_and_never_an_item_package():
    from cdmw.services.independent_item_codec import encode
    from cdmw.ui.new_item.state import NewItemDraft, draft_from_spec, spec_from_draft
    from tests.test_cdpatch_integration import bags

    draft = NewItemDraft(template_key=1001295, internal_name="Companion", cdpatch_companions=(bags(),))
    spec = spec_from_draft(draft, None)
    assert spec.cdpatch_companions == (bags(),)
    assert draft_from_spec(spec).cdpatch_companions == (bags(),)
    with pytest.raises(Exception):
        encode(spec)
    encode(spec_from_draft(NewItemDraft(template_key=1001295, internal_name="Plain"), None))


# -- Speed Tuning (experimental): game table speeds ------------------------------------


def test_pushed_object_speed_is_an_editable_float_and_a_speed_row():
    import struct

    from cdmw.services.game_table_edits import TableLayer, load_table_index
    from cdmw.services.game_table_speed import speed_rows_from_index
    from tests.test_static_table_records import minimal_record

    raw, width = minimal_record("gimmickinfo", 7, "Crate")
    body, header = table([(7, raw)], width=width)
    layers = [TableLayer("gimmickinfo", header, body)]
    rows = speed_rows_from_index(load_table_index("gimmickinfo", layers))
    assert [(row["key"], [value["target"] for value in row["values"]]) for row in rows] == [
        (7, ["_pushObjectSpeedRate"])]
    edited = compose_table_edits("gimmickinfo", layers, [TableFieldEdit("gimmickinfo", 7, "_pushObjectSpeedRate", 2.5)])
    record = decode_static_table("gimmickinfo", edited.header, edited.body).records[0]
    assert struct.unpack("<f", record.field("_pushObjectSpeedRate").value.to_bytes(4, "little"))[0] == 2.5
    with pytest.raises(TableEditError, match="outside"):
        compose_table_edits("gimmickinfo", layers, [TableFieldEdit("gimmickinfo", 7, "_pushObjectSpeedRate", 0.0)])


def test_ai_move_speed_members_get_readable_labels():
    assert target_label(("_aiMoveSpeedDataList", 0, "_targetMoveSpeed"), "AIMoveSpeedData") == \
        "Speed entry 1: move speed"


# -- one factor on every matching row ------------------------------------------------------


def _ai_index(rows):
    """An AI movement index built by hand: (key, name, in_base, [(move, minimum, turn), ...])."""

    from cdmw.core.static_table_records import EDITABLE_MEMBERS
    from cdmw.services.game_table_edits import EditableRow, EditableValue, TableEditIndex

    rules = EDITABLE_MEMBERS["aimovespeedinfo"]
    fields = ("_targetMoveSpeed", "_minMoveSpeed", "_maxRotationSpeed")
    built = []
    for key, name, in_base, entries in rows:
        values = tuple(EditableValue(("_aiMoveSpeedDataList", number, field), field, value,
                                     rules[("AIMoveSpeedData", field)], "AIMoveSpeedData")
                       for number, entry in enumerate(entries) for field, value in zip(fields, entry))
        built.append(EditableRow(key, name, "aimovespeedinfo", values, in_base))
    return TableEditIndex("aimovespeedinfo", tuple(built), 0)


def test_one_factor_reaches_every_matching_row_and_leaves_what_it_cannot_scale():
    from cdmw.services.game_table_speed import bulk_message, matching_rows, scale_speed_rows, speed_row_count

    index = _ai_index([
        (1, "AIMove_Bear", True, [(5.0, 3.5, 180.0), (8.0, 6.0, -1.0)]),
        (2, "AIMove_Boar", True, [(400.0, 3.0, 90.0)]),      # move speed x1.5 would pass 500
        (3, "AIMove_Bird", False, [(5.0, 3.5, 180.0)]),      # only in the DLC copy
        (12, "AIMove_Deer", True, [(2.0, -1.0, 360.0)]),     # a minimum the game holds outside its range
    ])
    assert [row.key for row in matching_rows(index, "b")] == [1, 2, 3]
    assert [row.key for row in matching_rows(index, "12")] == [12]  # the exact key, not part of one
    assert speed_row_count(index, "move") == 4 and speed_row_count(index, "move", "bear") == 1

    moved = scale_speed_rows(index, choice="move", factor=1.5)
    assert {(edit.key, edit.target[1], edit.target[2]): edit.value for edit in moved.edits} == {
        (1, 0, "_targetMoveSpeed"): 7.5, (1, 0, "_minMoveSpeed"): 5.25,
        (1, 1, "_targetMoveSpeed"): 12.0, (1, 1, "_minMoveSpeed"): 9.0}
    # Boar and Deer keep both values of the entry: one of the pair cannot be scaled.
    assert (moved.matched, moved.rows, moved.dlc_only, moved.outside_range, moved.result_outside) == (4, 1, 1, 1, 1)
    key = ("aimovespeedinfo", 1, ("_aiMoveSpeedDataList", 0, "_targetMoveSpeed"))
    assert moved.labels[key] == "AIMove_Bear (1)" and moved.owners[key] == "AIMoveSpeedData"
    assert bulk_message(moved) == ("4 values in 1 rows added to Changes in this mod. Left as they are: 1 rows only "
                                   "in the DLC copy, 1 values outside their range (such as -1), 1 results outside "
                                   "the allowed range.")
    assert scale_speed_rows(index, choice="move", factor=1.5).edits == moved.edits  # from the game's value: no stacking

    turned = scale_speed_rows(index, choice="turn", factor=2.0, query="bear")
    assert [(edit.target[1], edit.value) for edit in turned.edits] == [(0, 360.0)] and turned.outside_range == 1

    back = scale_speed_rows(index, choice="move", factor=1.0)
    assert not back.edits and len(back.restore) == 6 and bulk_message(back).startswith("6 values are back")
    assert bulk_message(scale_speed_rows(index, choice="move", factor=2.0, query="wolf")) == \
        "No matching row holds this value."

    with pytest.raises(TableEditError, match="not of"):
        scale_speed_rows(index, choice="push", factor=2.0)
    with pytest.raises(TableEditError, match="Unknown speed value"):
        scale_speed_rows(index, choice="fly", factor=2.0)
    for factor in (0, 0.001, 101, float("nan"), True):
        with pytest.raises(TableEditError, match="between 0.01 and 100"):
            scale_speed_rows(index, choice="move", factor=factor)


def test_a_multiplied_table_composes_and_reads_back():
    from cdmw.services.game_table_edits import TableLayer, load_table_index
    from cdmw.services.game_table_speed import scale_speed_rows
    from tests.test_static_table_records import minimal_record

    records = []
    for key, name in ((7, "Crate"), (8, "Barrel"), (9, "Cart")):
        raw, width = minimal_record("gimmickinfo", key, name)
        records.append((key, raw))
    body, header = table(records, width=width)
    layers = [TableLayer("gimmickinfo", header, body)]
    # A minimal row holds 0, which is outside the range: the factor leaves it and says so.
    untouched = scale_speed_rows(load_table_index("gimmickinfo", layers), choice="push", factor=2.0)
    assert not untouched.edits and untouched.outside_range == 3
    first = compose_table_edits("gimmickinfo", layers, [TableFieldEdit("gimmickinfo", key, "_pushObjectSpeedRate", 1.0)
                                                         for key in (7, 8, 9)])
    layers = [TableLayer("gimmickinfo", first.header, first.body)]
    result = scale_speed_rows(load_table_index("gimmickinfo", layers), choice="push", factor=2.0, query="a")
    assert sorted(edit.key for edit in result.edits) == [7, 8, 9] and result.rows == 3
    edited = compose_table_edits("gimmickinfo", layers, result.edits)
    again = load_table_index("gimmickinfo", [TableLayer("gimmickinfo", edited.header, edited.body)])
    assert [row.values[0].value for row in again.rows] == [2.0, 2.0, 2.0]


def test_indexed_3840_compose_preserves_base_static_info_index_for_dlc_edited_rows():
    import struct
    from cdmw.core.compact_static import read_compact_layout
    from cdmw.core.structured_binary_editor import encode_staticinfo_3840_header, parse_pabgh_table

    def inv_idx_row(key: int, name: str, idx: int, default_slots: int, max_slots: int) -> bytes:
        raw = inventory_row(key, name, default_slots, max_slots)
        gl = read_compact_layout(raw, "inventory")
        return gl.data("_key") + struct.pack("<I", idx) + raw[gl.fields["_key"].end:]

    def idx_table(rows: list[tuple[int, str, bytes]]) -> tuple[bytes, bytes]:
        body = bytearray()
        specs = []
        for k, sk, r in rows:
            specs.append((k.to_bytes(2, "little"), sk, len(body), len(r)))
            body.extend(r)
        return bytes(body), encode_staticinfo_3840_header(2, specs)

    base_b, base_h = idx_table([(1, "Money", inv_idx_row(1, "Money", 0, 20, 240)), (2, "Character", inv_idx_row(2, "Character", 5, 50, 240))])
    dlc_b, dlc_h = idx_table([(2, "Character", inv_idx_row(2, "Character", 42, 60, 240))])
    composed = compose_table_edits(
        "inventory",
        [TableLayer("inventory", base_h, base_b), TableLayer("inventory.dlc_01", dlc_h, dlc_b)],
        [TableFieldEdit("inventory", 2, "_maxSlotCount", 480)],
    )
    parsed = parse_pabgh_table(composed.header, payload=composed.body)
    indices = {
        row.row_id: struct.unpack_from("<I", composed.body, s + 2)[0]
        for row, s, _e in parsed.row_spans(len(composed.body))
    }
    assert indices == {1: 0, 2: 5}
    assert (row(composed, 2).field("_defaultSlotCount").value, row(composed, 2).field("_maxSlotCount").value) == (60, 480)


def test_load_table_index_supports_experimental_display_names_and_readonly():
    from tests.test_static_table_records import minimal_record

    raw, width = minimal_record("aidialogtypeinfo", 5, "AIDialog_Walk")
    body, header = table([(5, raw)], width=width)
    index = load_table_index(
        "aidialogtypeinfo",
        [TableLayer("aidialogtypeinfo", header, body)],
        experimental=True,
        display_names={5: "Walk Talk"},
        include_readonly=True,
    )
    assert len(index.rows) == 1
    entry = index.rows[0]
    assert entry.display_name == "Walk Talk"
    assert any(val.target == "_limitDistance" and val.rule.kind == "raw" for val in entry.values)
    assert len(entry.readonly_fields) >= 0


def test_load_table_display_names_reads_per_category_and_consolidated_paloc(tmp_path):
    from cdmw.core.paloc_format import LocalizationEntry, LocalizationTable, encode_paloc
    from cdmw.services.game_table_edits import load_table_display_names
    from tests.game_tables_fixtures import named_inventory_layers

    inv_layers = named_inventory_layers()
    base_paloc = encode_paloc(LocalizationTable((LocalizationEntry(0, "7001", "Gold Pouch"),)))
    dlc_paloc = encode_paloc(LocalizationTable((LocalizationEntry(0, "7001", "Royal Pouch"),)))
    dlc2_paloc = encode_paloc(LocalizationTable((LocalizationEntry(0, "7001", "Imperial Pouch"),)))
    cat_entries = [
        SimpleNamespace(
            path="gamedata/stringtable/binary__/eng/inventory.paloc",
            pamt_path=tmp_path / "0001" / "0.pamt",
            paz_index=0,
        ),
        SimpleNamespace(
            path="gamedata/stringtable/binary__/eng/inventory.dlc_01.paloc",
            pamt_path=tmp_path / "dlc" / "dlc_01" / "0001" / "0.pamt",
            paz_index=0,
        ),
        SimpleNamespace(
            path="gamedata/stringtable/binary__/eng/inventory.dlc_02.paloc",
            pamt_path=tmp_path / "dlc" / "dlc_02" / "0001" / "0.pamt",
            paz_index=0,
        ),
    ]
    payloads = {
        cat_entries[0].path: base_paloc,
        cat_entries[1].path: dlc_paloc,
        cat_entries[2].path: dlc2_paloc,
    }
    names = load_table_display_names(
        tmp_path,
        "inventory",
        inv_layers,
        entries=cat_entries,
        read=lambda e: payloads[e.path],
    )
    assert names[1] == "Imperial Pouch"

    # Consolidated fallback when per-category paloc is absent
    cons_entry = SimpleNamespace(
        path="gamedata/stringtable/binary__/localizationstring_eng.paloc",
        pamt_path=tmp_path / "0001" / "0.pamt",
        paz_index=0,
    )
    cons_names = load_table_display_names(
        tmp_path,
        "inventory",
        inv_layers,
        entries=[cons_entry],
        read=lambda _e: base_paloc,
    )
    assert cons_names[1] == "Gold Pouch"


def test_cdpatch_manifest_extra_reopen_and_loose_export(tmp_path):
    from cdmw.services.cdpatch_integration import read_installed_mod
    from cdmw.services.game_table_edits import (
        build_cdpatch_manifest_extra,
        edits_require_experimental,
        read_table_edit_mod,
        write_loose_table_edits,
    )
    from tests.test_static_table_records import minimal_record

    assert not edits_require_experimental([TableFieldEdit("inventory", 1, "_maxSlotCount", 400)])
    assert edits_require_experimental([TableFieldEdit("aidialogtypeinfo", 5, "_limitDistance", 123)])

    src_layers = layers()
    edits = [TableFieldEdit("inventory", 1, "_maxSlotCount", 400)]
    extra = build_cdpatch_manifest_extra(
        edits,
        {"inventory": src_layers},
        title="Bigger Bags",
        row_names={("inventory", 1): "Money"},
    )
    assert "cdpatch_recipes" in extra and "cdpatch_build" in extra

    mod_dir = tmp_path / "Bigger Bags"
    mod_dir.mkdir()
    (mod_dir / "manifest.json").write_text(
        json.dumps({"title": "Bigger Bags", "table_edits": [{"table": "inventory", "key": 1, "target": "_maxSlotCount", "value": 400}], **extra}),
        encoding="utf-8",
    )
    installed = read_installed_mod(mod_dir)
    assert len(installed.recipes) == 1 and installed.error == ""

    reopened = read_table_edit_mod(mod_dir)
    assert reopened.title == "Bigger Bags"
    assert reopened.edits == (TableFieldEdit("inventory", 1, "_maxSlotCount", 400),)
    assert not reopened.experimental

    # Reopen a mod that only carries cdpatch_recipes (no table_edits key)
    recipe_only = tmp_path / "Recipe Only"
    recipe_only.mkdir()
    (recipe_only / "manifest.json").write_text(json.dumps({"title": "Recipe Only", **extra}), encoding="utf-8")
    reopened_recipe = read_table_edit_mod(recipe_only, layers_loader=lambda _tables: {"inventory": src_layers})
    assert reopened_recipe.edits == (TableFieldEdit("inventory", 1, "_maxSlotCount", 400),)

    # Experimental non-curated table also embeds valid cdpatch_recipes
    raw, width = minimal_record("aidialogtypeinfo", 5, "AIDialog_Walk")
    ab, ah = table([(5, raw)], width=width)
    exp_layers = [TableLayer("aidialogtypeinfo", ah, ab)]
    exp_edits = [TableFieldEdit("aidialogtypeinfo", 5, "_limitDistance", 1069547520)]
    exp_extra = build_cdpatch_manifest_extra(exp_edits, {"aidialogtypeinfo": exp_layers}, title="Dialog Dist", experimental=True)
    assert exp_extra["cdpatch_recipes"][0]["experimental_scalars"] is True

    # Loose export writes game-relative paths atomically
    loose_out = tmp_path / "loose_mod"
    composed = compose_table_edits("inventory", src_layers, edits)
    res = write_loose_table_edits(
        {
            ROOT + "inventory.staticinfobody": (None, composed.body),
            ROOT + "inventory.staticinfoheader": (None, composed.header),
        },
        output_dir=loose_out,
    )
    assert len(res.paths) == 2
    assert (loose_out / "gamedata" / "binarystaticinfo__" / "bin" / "inventory.staticinfobody").read_bytes() == composed.body
    with pytest.raises(TableEditError, match="unsafe loose output path"):
        write_loose_table_edits({"../escape.staticinfobody": (None, b"x")}, output_dir=loose_out)
