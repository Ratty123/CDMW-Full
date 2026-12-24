"""Shop and group additions in the DLC's copies reach DMM through the base tables."""
import pytest

from cdmw.core.itemgroupinfo_table import parse_item_group_table
from cdmw.services.dmm_dlc_tables import DmmTableError, _stores, fold_dlc_additions
from dataclasses import replace

from cdmw.domain.new_item.spec import Placement, PlacementKind
from tests.test_new_item_compact_dlc import ROOT, setup, spec


def _shop_spec(name):
    return replace(spec(name), placement=Placement(kind=PlacementKind.INSERT, store_name="Store_Pai_BlackMarket"))


def _read(snapshot):
    return lambda path: snapshot.payload(path) if snapshot.has_entry(path) else None


def test_additions_to_dlc_copies_move_to_the_base_rows(tmp_path):
    service, snapshot = setup(tmp_path, dlc=True)
    plan = service.plan(_shop_spec("DmmFold"), snapshot, capture_independent=True)
    assert ROOT + "storeinfo.dlc_01.staticinfobody" in plan.loose_files
    folded = fold_dlc_additions(plan.loose_files, _read(snapshot))
    assert not [path for path in folded if ".dlc_01.staticinfo" in path and ("storeinfo" in path or "itemgroupinfo" in path)]
    key = plan.spec.item_key
    shops = _stores(folded[ROOT + "storeinfo.staticinfobody"], folded[ROOT + "storeinfo.staticinfoheader"])
    base_shops = _stores(snapshot.payload(ROOT + "storeinfo.staticinfobody"), snapshot.payload(ROOT + "storeinfo.staticinfoheader"))
    assert shops[2003].entries_for(key) and not base_shops[2003].entries_for(key)
    # The base row keeps its own lines; only the new one is added.
    assert [e.item_key for e in shops[2003].entries if e.item_key != key] == [e.item_key for e in base_shops[2003].entries]
    if ROOT + "itemgroupinfo.staticinfobody" in folded:
        groups = {row.key: row for row in parse_item_group_table(folded[ROOT + "itemgroupinfo.staticinfobody"],
                                                                  folded[ROOT + "itemgroupinfo.staticinfoheader"])}
        assert key in groups[17011].members


def test_a_shop_only_the_dlc_has_is_refused(tmp_path):
    service, snapshot = setup(tmp_path, dlc=True)
    plan = service.plan(_shop_spec("DmmFold"), snapshot, capture_independent=True)
    base = ROOT + "storeinfo.staticinfobody"

    def without_base_shop(path):
        if path in (base, ROOT + "storeinfo.staticinfoheader"):
            from tests.test_new_item_compact_dlc import TEMPLATE, store, table
            return table([(2004, store(2004, "Store_Other", [TEMPLATE]))], 2)[0 if path == base else 1]
        return _read(snapshot)(path)
    with pytest.raises(DmmTableError, match="only in the DLC"):
        fold_dlc_additions(plan.loose_files, without_base_shop)


def test_a_planned_item_reaches_dmm_as_operations_not_table_copies(tmp_path):
    from cdmw.services.dmm_dlc_tables import plan_for_dmm
    service, snapshot = setup(tmp_path, dlc=True)
    plan = service.plan(_shop_spec("DmmOps"), snapshot, capture_independent=True)
    dmm_plan, targets = plan_for_dmm(plan, _read(snapshot))
    assert not [path for path in dmm_plan.loose_files if "storeinfo" in path or "itemgroupinfo" in path]
    assert not [request for request in dmm_plan.patches if "storeinfo" in request.entry.path]
    shop = next(target for target in targets if target["file"] == "storeinfo.pabgb")
    assert [(intent["op"], intent["key"]) for intent in shop["intents"]] == [("array_append", 2003)]
    # Everything else the plan writes still goes to DMM as files.
    assert set(dmm_plan.loose_files) == {path for path in plan.loose_files
                                         if "storeinfo" not in path and "itemgroupinfo" not in path}


def test_adding_an_item_to_a_dmm_mod_keeps_the_earlier_items_operations(tmp_path):
    import json

    from cdmw.services.dmm_send import OPERATIONS_FILE, write_operations

    def group(key, item):
        return dict(file="itemgroupinfo.pabgb", intents=[dict(op="array_append", key=key, field="item_info_list", new=item)])

    def stock(item):
        return dict(file="storeinfo.pabgb", intents=[dict(op="array_append", key=2003, field="stock_data_list",
                                                          new={"lookup_a": 2003, "value": {"raw_q": item}})])

    folder = tmp_path / "mod"
    folder.mkdir()
    write_operations(folder, "Mod", [stock(1990000), group(17011, 1990000)], owned_items={1990000})
    write_operations(folder, "Mod", [stock(1990001), group(17011, 1990001)], owned_items={1990001})
    # Re-adding the first item to another group replaces only its own operations.
    write_operations(folder, "Mod", [stock(1990000), group(17010, 1990000)], owned_items={1990000})
    targets = json.loads((folder / OPERATIONS_FILE).read_text(encoding="utf-8"))["targets"]
    added = {(target["file"], intent["key"], intent["new"] if isinstance(intent["new"], int) else intent["new"]["value"]["raw_q"])
             for target in targets for intent in target["intents"]}
    assert added == {("storeinfo.pabgb", 2003, 1990000), ("storeinfo.pabgb", 2003, 1990001),
                     ("itemgroupinfo.pabgb", 17011, 1990001), ("itemgroupinfo.pabgb", 17010, 1990000)}
    assert sum(len(target["intents"]) for target in targets) == 4


def _stock_items(folder):
    import json

    from cdmw.services.dmm_send import OPERATIONS_FILE
    targets = json.loads((folder / OPERATIONS_FILE).read_text(encoding="utf-8"))["targets"]
    return sorted(intent["new"]["value"]["raw_q"] for target in targets if target["file"] == "storeinfo.pabgb"
                  for intent in target["intents"])


def _second_item_on(service, snapshot, folder):
    from cdmw.services.new_item_mod_base import build_mod_base_snapshot
    base = build_mod_base_snapshot(service, snapshot, folder, read_entry=snapshot.provenance.reader)
    return service.plan(_shop_spec("DmmSecond"), base)


def test_add_to_existing_mod_keeps_the_first_items_shop_and_groups(tmp_path):
    service, snapshot = setup(tmp_path, dlc=True)
    first = service.plan(_shop_spec("DmmFirst"), snapshot, capture_independent=True)
    folder = tmp_path / "out" / "Armor"
    service.export_loose(first, folder, manager="DMM")
    assert _stock_items(folder) == [first.spec.item_key]
    # A DMM mod keeps its shop lines only as operations, so the second plan's tables
    # cannot restate the first item's.
    second = _second_item_on(service, snapshot, folder)
    assert second.spec.item_key != first.spec.item_key
    service.export_loose(second, folder, manager="DMM", replace_existing=True)
    assert _stock_items(folder) == sorted([first.spec.item_key, second.spec.item_key])
    # Adding an item does not rename the mod.
    import json
    assert "DmmFirst" in json.loads((folder / "manifest.json").read_text(encoding="utf-8"))["title"]


def test_send_to_dmm_from_a_mod_base_sends_one_mod_with_both_items(tmp_path):
    from cdmw.services.dmm_send import send_plan
    from tests.test_dmm_send import _dmm
    service, snapshot = setup(tmp_path, dlc=True)
    first = service.plan(_shop_spec("DmmFirst"), snapshot, capture_independent=True)
    _install, mods = _dmm(tmp_path)
    send_plan(first, mods, "Armor", service=service)
    second = _second_item_on(service, snapshot, mods / "Armor")
    result = send_plan(second, mods, "Gloves", service=service, mod_base=mods / "Armor")
    assert result.folder == mods / "Armor" and result.replaced
    assert sorted(path.name for path in mods.iterdir()) == ["Armor"]
    assert _stock_items(result.folder) == sorted([first.spec.item_key, second.spec.item_key])


def test_a_swap_placement_is_refused_for_dmm_with_its_reason(tmp_path):
    from cdmw.domain.new_item.rules import validate_spec
    from cdmw.services.dmm_dlc_tables import plan_for_dmm
    from tests.test_new_item_compact_dlc import TEMPLATE

    service, snapshot = setup(tmp_path, dlc=True)
    swap = replace(spec("DmmSwap"), placement=Placement(kind=PlacementKind.SWAP, store_name="Store_Pai_BlackMarket",
                                                         old_item_name=snapshot.rows[TEMPLATE].string_key))
    assert "placement.swap_not_for_dmm" in {issue.code for issue in validate_spec(swap)}
    plan = service.plan(swap, snapshot)  # A .cdmw package already refuses a swap.
    with pytest.raises(DmmTableError, match="replaces an existing shop entry"):
        plan_for_dmm(plan, _read(snapshot))


def _dlc_only_group_game(tmp_path):
    """The DLC fixture, with group 17011 only in the DLC's table (like the ship groups)."""
    import tests.test_new_item_compact_dlc as fixture
    from tests.compact_item_fixtures import files as base_files, group, table

    def files():
        source = base_files()
        source[ROOT + "itemgroupinfo.staticinfobody"], source[ROOT + "itemgroupinfo.staticinfoheader"] = table(
            [(17010, group(17010, "ItemGroup_Base", [fixture.TEMPLATE]))], 2)
        return source
    original = fixture.files
    fixture.files = files
    try:
        return fixture.setup(tmp_path, dlc=True)
    finally:
        fixture.files = original


def test_a_group_only_the_dlc_has_is_left_out_of_dmm_output_with_a_warning(tmp_path):
    from cdmw.services.dmm_dlc_tables import plan_for_dmm

    service, snapshot = _dlc_only_group_game(tmp_path)
    plan = service.plan(spec("DmmShipPart"), snapshot, capture_independent=True)
    assert set(plan.manifest["item_groups"]) == {"ItemGroup_Base", "ItemGroup_Equip"}
    warning = next(w for w in plan.warnings if w.startswith("For DMM:"))
    assert "ItemGroup_Equip" in warning and "ItemGroup_Base" not in warning
    logs = []
    dmm_plan, targets = plan_for_dmm(plan, _read(snapshot), on_log=logs.append)
    groups = [(intent["key"], intent["new"]) for target in targets if target["file"] == "itemgroupinfo.pabgb"
              for intent in target["intents"]]
    assert groups == [(17010, plan.spec.item_key)]
    assert any("ItemGroup_Equip" in line and "leaves the item out" in line for line in logs)
    # The same item exports for DMM.
    service.export_loose(plan, tmp_path / "out", manager="DMM")
    assert (tmp_path / "out" / "CDMW items - shops and groups.json").is_file()


def test_a_group_in_the_base_table_gets_no_dmm_warning(tmp_path):
    service, snapshot = setup(tmp_path, dlc=True)
    plan = service.plan(spec("DmmOrdinary"), snapshot, capture_independent=True)
    assert not [w for w in plan.warnings if w.startswith("For DMM:")]


def test_plan_for_dmm_and_build_field_json_handle_3840_store_stock():
    import struct
    from dataclasses import dataclass

    from cdmw.core.dmm_item_fields import stock_bytes, stock_value
    from cdmw.core.storeinfo_table import apply_store_row, insert_stock_entry, parse_store_table
    from cdmw.core.structured_binary_editor import encode_staticinfo_3840_header
    from cdmw.services.dmm_dlc_tables import plan_for_dmm
    from tests.test_new_item_compact_dlc import ROOT

    @dataclass(frozen=True)
    class _Plan:
        loose_files: dict
        patches: tuple
        additions: tuple
        manifest: dict

    head = struct.pack("<HQQIiIiI4B", 2003, 1000000, 1000000, 1, -1, 0, -1, 0xFFFFFFFF, 1, 1, 1, 0)
    tail = struct.pack("<IQQQQHI", 0, 1000000, 0, 1, 1, 0, 1001)
    entry_raw = head + b"\x01" + struct.pack("<QB", 1001, 0) + b"\x00\x00\x00" + tail + struct.pack("<II", 0, 0) + b"\x00" + bytes(12)
    store_row = (
        struct.pack("<HI", 2003, 0)
        + bytes(10) + bytes(24) + bytes(4) + struct.pack("<Q", 1000000) + bytes(4)
        + struct.pack("<I", 1) + entry_raw + bytes(8)
    )
    game_body = store_row
    game_head = encode_staticinfo_3840_header(2, [(struct.pack("<H", 2003), "Store_Test", 0, len(store_row))])
    store = parse_store_table(game_body, game_head, layout="current")[0]
    edited_row = insert_stock_entry(store, 1990001)
    mod_body, mod_head = apply_store_row(game_body, game_head, edited_row)

    game_files = {
        ROOT + "storeinfo.staticinfobody": game_body,
        ROOT + "storeinfo.staticinfoheader": game_head,
    }
    plan = _Plan(
        loose_files={
            ROOT + "storeinfo.staticinfobody": mod_body,
            ROOT + "storeinfo.staticinfoheader": mod_head,
        },
        patches=(),
        additions=(),
        manifest={"iteminfo": {"item_key": 1990001}},
    )
    _filtered, targets = plan_for_dmm(plan, lambda path: game_files.get(path))
    assert len(targets) == 1 and targets[0]["file"] == "storeinfo.pabgb"
    intent = targets[0]["intents"][0]
    assert intent["op"] == "array_append" and intent["key"] == 2003
    assert intent["new"]["value"]["lookup_a"] is None
    assert intent["new"]["value"]["raw_q"] == 1990001
    assert intent["new"]["value"]["payload"] == {"type": "Disc0", "body": 1990001}
    assert intent["new"]["raw_d"] == 1
    assert stock_value(stock_bytes(intent["new"]), key_layout="indexed") == intent["new"]
