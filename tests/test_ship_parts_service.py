"""Ship parts service: catalogue, override and clone planning, refusals, DMM export, reopen, drafts.

Synthetic game from `tests/ship_parts_fixtures.py`; exports go to `tmp_path` only.
"""

import hashlib
import json

import pytest

from cdmw.core.archive_extraction import read_archive_entry_data
from cdmw.core.archive_format import parse_archive_pamt
from cdmw.core.pami_material import read_material_sidecar
from cdmw.core.ship_gimmick_graph import docking_bindings, hull_selectors, item_gimmick_family
from cdmw.domain.ship_parts import delivery
from cdmw.domain.ship_parts.catalog import hull_keys
from cdmw.domain.ship_parts.recipe import (
    MaterialEdit,
    MeshSwap,
    PriceEdit,
    ShipPartClone,
    ShipPartEdit,
    ShipRecipe,
    StatEdit,
)
from cdmw.services import ship_parts_service as service
from tests import ship_parts_fixtures as fx


@pytest.fixture
def game(tmp_path, monkeypatch):
    fx.install_fake_prefabs(monkeypatch)
    return fx.Game(tmp_path / "game")


@pytest.fixture
def catalog(game):
    return service.load_ship_catalog(game.source())


def _rows(plan, game, stem):
    from cdmw.core.structured_binary_editor import parse_pabgh_table

    body_path, header_path = game.tables[stem]
    body, header = plan.patches.get(body_path, game.files[body_path]), plan.patches.get(header_path, game.files[header_path])
    parsed = parse_pabgh_table(header, payload=body)
    return {int(row.row_id): body[start:end] for row, start, end in parsed.row_spans(len(body))}


def test_catalogue_lists_ship_parts_with_their_graphs(catalog):
    assert [part.item_key for part in catalog.parts] == [fx.SAIL, fx.PROW, fx.CANNON, fx.TURTLE]
    sail = catalog.part(fx.SAIL)
    assert sail.table == "iteminfo.dlc_01" and sail.hulls == ("small",) and sail.label == "Small Sail (1005571)"
    assert sail.pipeline == "rigged" and sail.stats[0].name == "MoveSpeedLevel_Ship"
    assert catalog.part(fx.PROW).graph.gimmick_keys == (1012188, 1013602)
    assert [shop.name for shop in catalog.shops] == ["Store_Del_Shipitem_01"]
    assert catalog.users[fx.CANNON_PAMI] == (fx.CANNON, fx.TURTLE)
    assert catalog.filtered(slot="ShipCannon", hull_key="large") == (catalog.part(fx.CANNON),)
    assert catalog.missing_count == 1
    with pytest.raises(service.ShipPartsError, match="not a ship part"):
        catalog.part(1001)


def test_overrides_edit_the_dlc_rows_files_and_shops(game, catalog):
    sail = catalog.part(fx.SAIL)
    recipe = ShipRecipe(overrides=(
        ShipPartEdit(item_key=fx.SAIL, stats=(StatEdit(0, sail.stats[0].status_key, 5000),), prices=(PriceEdit(1, 777),),
                     materials=(MaterialEdit("_tintColorR", "1 0 0", kind="color"),), shops=("Store_Del_Shipitem_01",)),
        ShipPartEdit(item_key=fx.TURTLE, hulls=("large",),
                     materials=(MaterialEdit("_baseColorTexture", "object/texture/iron.dds"),)),
    ))
    plan = service.plan_ship_mod(game.source(), catalog, recipe)
    rows = _rows(plan, game, "iteminfo.dlc_01")
    from cdmw.core.iteminfo_row import parse_iteminfo_row

    edited = parse_iteminfo_row(rows[fx.SAIL])
    assert edited.stat(0, sail.stats[0].status_key).value == 5000
    assert [(p.item_key, p.price) for p in edited.price_list][0] == (1, 777)
    turtle = rows[fx.TURTLE]
    assert hull_keys(hull_selectors(turtle)) == ("turtleship", "large")
    assert [b.parent_socket for b in docking_bindings(turtle)] == ["Socket_W", "Socket_A", "Socket_B"]
    assert item_gimmick_family(turtle) == (1012500,)  # the copied sockets dock the turtle cannon's own gimmick
    assert b"#ff0000ff" in plan.patches[fx.SAIL_XML]
    assert b"object/texture/iron.dds" in plan.patches[fx.CANNON_PAMI]
    assert any("also used by 1 other ship part" in text for text in plan.warnings)
    assert any("cross-hull unlock (large) is experimental" in text for text in plan.warnings)
    assert plan.warnings[-1] == delivery.EXPERIMENTAL_NOTE
    assert not plan.additions
    [target] = plan.operations
    assert target["file"] == "storeinfo.pabgb" and target["intents"][0]["key"] == 14642
    assert target["intents"][0]["new"]["value"]["raw_q"] == fx.SAIL
    assert not {path for path in plan.patches if path.startswith(fx.BIN + "storeinfo")}


@pytest.mark.parametrize("edit, message", [
    (ShipPartEdit(item_key=fx.PROW, hulls=("panokseon",)), "No shipped ShipFigurehead part fits"),
    (ShipPartEdit(item_key=fx.SAIL, stats=(StatEdit(0, 42, 1),)), "no stat 42"),
    (ShipPartEdit(item_key=fx.SAIL, materials=(MaterialEdit("_nope", "object/a.dds"),)), "no material file has _nope"),
    (ShipPartEdit(item_key=fx.SAIL, shops=("Store_Nowhere",)), "no ship shop named Store_Nowhere"),
    (ShipPartEdit(item_key=1001, stats=(StatEdit(0, 1, 1),)), "not a ship part"),
    (ShipPartEdit(item_key=fx.PROW, materials=(MaterialEdit("_tintColor", "1 1 1", kind="color", gimmick=77),)),
     "not one of this part's variants"),
])
def test_override_refusals_name_the_reason(game, catalog, edit, message):
    with pytest.raises(service.ShipPartsError, match=message):
        service.plan_ship_mod(game.source(), catalog, ShipRecipe(overrides=(edit,)))


def test_mesh_swaps_check_the_file_and_fail_closed_on_sail_cloth(game, catalog, tmp_path):
    good = tmp_path / "prow.pam"
    good.write_bytes(b"PAR new prow mesh")
    swap = MeshSwap(fx.PROW_PAM, str(good), hashlib.sha256(good.read_bytes()).hexdigest())
    plan = service.plan_ship_mod(game.source(), catalog, ShipRecipe(overrides=(ShipPartEdit(item_key=fx.PROW, meshes=(swap,)),)))
    assert plan.patches[fx.PROW_PAM] == b"PAR new prow mesh"
    good.write_bytes(b"PAR changed")
    with pytest.raises(service.ShipPartsError, match="has changed since it was chosen"):
        service.plan_ship_mod(game.source(), catalog, ShipRecipe(overrides=(ShipPartEdit(item_key=fx.PROW, meshes=(swap,)),)))
    wrong = tmp_path / "wrong.pam"
    wrong.write_bytes(b"XXXX")
    with pytest.raises(service.ShipPartsError, match="not the same kind of mesh"):
        service.plan_ship_mod(game.source(), catalog, ShipRecipe(overrides=(
            ShipPartEdit(item_key=fx.PROW, meshes=(MeshSwap(fx.PROW_PAM, str(wrong)),)),)))
    sail = tmp_path / "sail.pac"
    sail.write_bytes(b"PAR new sail")
    with pytest.raises(service.ShipPartsError, match="checked against the shipped cloth"):
        service.plan_ship_mod(game.source(), catalog, ShipRecipe(overrides=(
            ShipPartEdit(item_key=fx.SAIL, meshes=(MeshSwap(fx.SAIL_PAC, str(sail)),)),)))


def test_a_clone_owns_its_whole_gimmick_family_and_only_the_files_it_edits(game, catalog):
    recipe = ShipRecipe(clones=(
        ShipPartClone(donor=fx.PROW, names={"eng": "Gold Prow", "de": "Goldbug"}, clone_id="gold", edit=ShipPartEdit(
            materials=(MaterialEdit("_baseColorTexture", "object/texture/gold.dds", file=fx.PROW_LAMP_PAMI),),
            shops=("Store_Del_Shipitem_01",), hulls=("large",))),
        ShipPartClone(donor=fx.SAIL, names={"eng": "Red Sail"}, clone_id="red",
                      edit=ShipPartEdit(materials=(MaterialEdit("_tintColorR", "1 0 0", kind="color"),))),
    ))
    with pytest.raises(service.ShipPartsError, match="No shipped ShipFigurehead part fits the large"):
        service.plan_ship_mod(game.source(), catalog, recipe)
    recipe = ShipRecipe(clones=(recipe.clones[0].__class__(**{**_as_dict(recipe.clones[0]),
                                                                 "edit": ShipPartEdit(materials=recipe.clones[0].edit.materials,
                                                                                      shops=("Store_Del_Shipitem_01",))}),
                                recipe.clones[1]))
    plan = service.plan_ship_mod(game.source(), catalog, recipe, reserved_keys=(1990000,))
    gold, red = plan.clones["gold"], plan.clones["red"]
    assert gold["item_key"] == 1990001 and gold["gimmicks"] == {"1012188": 1990002, "1013602": 1990003}
    assert red["item_key"] == 1990004
    items = _rows(plan, game, "iteminfo.dlc_01")
    gimmicks = _rows(plan, game, "gimmickinfo.dlc_01")
    assert item_gimmick_family(items[1990001]) == (1990002, 1990003)
    assert {1990002, 1990003, 1990005} <= set(gimmicks) and fx.PROW in items
    from cdmw.core.ship_gimmick_graph import gimmick_prefab_value

    assert gimmick_prefab_value(gimmicks[1990002]) == (
        "/object/cd_gimmick/00_common/ships/gimmick_ship_bowdeco_0001_cdmw1990001.prefab", 1990001)
    assert gimmick_prefab_value(gimmicks[1990003])[1] == 0  # a variant that converts to nothing stays so
    added = set(plan.additions)
    lamp_copy = "object/00_common/gimmick/lamp/cd_gimmick_ship_lamp_0001_cdmw1990001.pami"
    assert lamp_copy in added and b"object/texture/gold.dds" in plan.additions[lamp_copy][1]
    # The edited lamp sits in a child prefab, which the clone owns under a same-length name.
    child = "object/bin__/cd_gimmick/00_common/lamp/gimmick_ship_lamp_9001.prefab"
    assert child in added and lamp_copy.encode() in plan.additions[child][1]
    root = json.loads(plan.additions["object/bin__/cd_gimmick/00_common/ships/gimmick_ship_bowdeco_0001_cdmw1990001.prefab"][1][6:])
    assert root["children"][0][0] == "/object/cd_gimmick/00_common/lamp/gimmick_ship_lamp_9001.prefab"
    assert root["resources"] == [fx.PROW_PAMI]  # the unedited prow material stays shared
    assert fx.PROW_PAM not in plan.patches and not any(path.endswith(".pam") for path in added)
    # The sail clone owns its .pac, .pac_xml and both physics files under its stem.
    assert {"character/model/4_riding/cd_r0048_00_ship/cd_r0048_00_smallship_sail_0001_cdmw1990004.pac",
            "character/modelproperty/4_riding/cd_r0048_00_ship/cd_r0048_00_smallship_sail_0001_cdmw1990004.pac_xml",
            "character/bin__/meshphysics/4_riding/cd_r0048_00_ship/cd_r0048_00_smallship_sail_0001_cdmw1990004.hkx",
            "character/bin__/havokphysics/4_riding/cd_r0048_00_ship/cd_r0048_00_smallship_sail_0001_cdmw1990004.hkx"} <= added
    xml = plan.additions["character/modelproperty/4_riding/cd_r0048_00_ship/cd_r0048_00_smallship_sail_0001_cdmw1990004.pac_xml"][1]
    assert b"#ff0000ff" in xml and xml.startswith(b"\xef\xbb\xbf")
    assert b"sail_0001_cdmw1990004.hkt" in xml
    assert fx.SAIL_XML not in plan.patches
    # Names in item.paloc, and the shop line through a DMM operation.
    from cdmw.core.paloc_format import parse_paloc

    texts = {entry.key: entry.text for entry in parse_paloc(plan.patches[fx.PALOC]).entries}
    assert texts[str((1990001 << 32) | 0x70)] == "Gold Prow" and texts[str((1990004 << 32) | 0x70)] == "Red Sail"
    assert plan.operations[0]["intents"][0]["new"]["value"]["raw_q"] == 1990001


def _as_dict(clone):
    return {"donor": clone.donor, "names": clone.names, "descriptions": clone.descriptions, "edit": clone.edit,
            "clone_id": clone.clone_id}


def test_clone_keys_survive_a_rebuild(game, catalog):
    recipe = ShipRecipe(clones=(ShipPartClone(donor=fx.CANNON, names={"eng": "Big Gun"}, clone_id="gun"),))
    first = service.plan_ship_mod(game.source(), catalog, recipe)
    again = service.plan_ship_mod(game.source(), catalog, recipe, reserved_keys=(1990000, 1990001),
                                  earlier_clones=first.clones)
    assert again.clones["gun"]["item_key"] == first.clones["gun"]["item_key"] == 1990000


def test_export_writes_a_dmm_folder_that_reads_back_and_reopens(game, catalog, tmp_path):
    recipe = ShipRecipe(title="Ship Test", overrides=(ShipPartEdit(item_key=fx.SAIL, prices=(PriceEdit(1, 5),),
                                                                   shops=("Store_Del_Shipitem_01",)),),
                        clones=(ShipPartClone(donor=fx.CANNON, names={"eng": "Big Gun"}, clone_id="gun",
                                              edit=ShipPartEdit(materials=(MaterialEdit("_tintColor", "1 1 1", kind="color"),))),))
    source = game.source()
    plan = service.plan_ship_mod(source, catalog, recipe)
    parent = tmp_path / "mods"
    result = service.export_ship_mod(plan, source, parent=parent, title="Ship Test", make_zip=True)
    manifest = json.loads((result.folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generator"] == service.GENERATOR and manifest["requires_dlc"] is True
    assert manifest["minimum_dmm"] == delivery.MIN_DMM_VERSION and manifest["clones"]["gun"]["item_key"] == 1990000
    assert json.loads((result.folder / "modinfo.json").read_text(encoding="utf-8"))["requires_dlc"] is True
    packaged = {entry.path: read_archive_entry_data(entry)[0]
                for entry in parse_archive_pamt(result.folder / "0036" / "0.pamt")}
    assert set(packaged) == set(plan.paths)
    assert packaged["object/00_common/gimmick/ship/cd_gimmick_ship_cannon_0001_cdmw1990000.pami"] == \
        plan.additions["object/00_common/gimmick/ship/cd_gimmick_ship_cannon_0001_cdmw1990000.pami"][1]
    operations = json.loads(result.operations_file.read_text(encoding="utf-8"))
    assert operations["format"] == 3 and operations["targets"] == plan.operations
    assert result.operations_file.name == "Ship Test - ship shops.json" and result.zip_path.is_file()
    reopened, record = service.read_ship_mod(result.folder)
    assert reopened == recipe and record["title"] == "Ship Test"
    assert service.export_ship_mod(plan, source, parent=parent, title="Ship Test").replaced
    (parent / "Other").mkdir()
    with pytest.raises(service.ShipPartsError, match="not a ship-part mod"):
        service.export_ship_mod(plan, source, parent=parent, title="Other")
    with pytest.raises(service.ShipPartsError, match="DMM mod folders only"):
        service.export_ship_mod(plan, source, parent=parent, title="Pkg", manager="cdmw")
    with pytest.raises(service.ShipPartsError, match="DMM mod folders only"):
        service.refuse_item_package()


def test_drafts_keep_recipes_and_ignore_foreign_files(tmp_path):
    path = tmp_path / "drafts" / "ship-parts.json"
    recipe = ShipRecipe(overrides=(ShipPartEdit(item_key=fx.SAIL, prices=(PriceEdit(1, 5),)),))
    service.save_ship_draft(recipe, path)
    assert service.load_ship_draft(path) == recipe
    service.save_ship_draft(ShipRecipe(), path)
    assert not path.exists() and service.load_ship_draft(path) is None
    path.write_text("{\"format\": \"other\"}", encoding="utf-8")
    assert service.load_ship_draft(path) is None


def test_planning_reads_but_never_writes_the_game(game, catalog):
    before = dict(game.files)
    service.plan_ship_mod(game.source(), catalog, ShipRecipe(clones=(ShipPartClone(donor=fx.SAIL, names={"eng": "S"}),)))
    assert game.files == before
    assert service.clone_payload(catalog, fx.PROW)["gimmicks"] == [1012188, 1013602]
    with pytest.raises(service.ShipPartsError, match="changes nothing"):
        service.plan_ship_mod(game.source(), catalog, ShipRecipe())
    assert read_material_sidecar(game.files[fx.PROW_PAMI], fx.PROW_PAMI).static_mesh == fx.PROW_PAM


def test_from_entries_resolves_dlc_status_display_names_gimmick_paloc_multi_shop_and_per_clone_files(tmp_path, monkeypatch):
    from cdmw.core.paloc_format import LocalizationEntry, LocalizationTable, encode_paloc, parse_paloc
    from cdmw.core.ship_part_records import gimmick_text_key
    from cdmw.models import ArchiveEntry

    fx.install_fake_prefabs(monkeypatch)
    g = fx.Game(tmp_path / "game")
    # Add DLC statusinfo layer with a new status name, and gimmick.paloc for donor gimmick names.
    status_dlc_b, status_dlc_h = fx.table([(1000099, fx.text("TurnSpeed_Ship") + b"\x00\x00\x00\x00")], width=4)
    # Use base statusinfo layout with width=4 and simple row via parse_status_names convention: u32 key + text + 4 bytes
    import struct
    st_row = struct.pack("<II", 1000099, len("TurnSpeed_Ship")) + b"TurnSpeed_Ship\x00\x00\x00\x00"
    status_dlc_b, status_dlc_h = fx.table([(1000099, st_row)], width=4)
    g.add(fx.BIN + "statusinfo.dlc_01.staticinfobody", status_dlc_b)
    g.add(fx.BIN + "statusinfo.dlc_01.staticinfoheader", status_dlc_h)

    gimmick_paloc_path = "gamedata/stringtable/binary__/eng/gimmick.paloc"
    g.add(fx.PALOC, encode_paloc(LocalizationTable(entries=(
        LocalizationEntry(7, str((fx.SAIL << 32) | 0x70), "Small Sail"),
        LocalizationEntry(7, str((fx.CANNON << 32) | 0x70), "Big Cannon"),
    ))))
    g.add(gimmick_paloc_path, encode_paloc(LocalizationTable(entries=(
        LocalizationEntry(7, str(gimmick_text_key(1012326)), "Small Sail"),
        LocalizationEntry(7, str(gimmick_text_key(1012337)), "Big Cannon"),
    ))))

    entries = [
        ArchiveEntry(path=p, pamt_path=tmp_path / ("dlc/dlc_01/0.pamt" if ".dlc_" in p else "0009/0.pamt"),
                     paz_file=tmp_path / "0.paz", offset=0, comp_size=len(d), orig_size=len(d), flags=0, paz_index=0)
        for p, d in g.files.items()
    ]
    source = service.ShipPartsSource.from_entries(entries, lambda e: g.files[e.path])
    assert source.status_names[1000099] == "TurnSpeed_Ship"
    assert source.display_names[fx.SAIL] == "Small Sail"
    assert source.gimmick_paloc["eng"] == gimmick_paloc_path

    cat = service.load_ship_catalog(source)
    recipe = ShipRecipe(clones=(
        ShipPartClone(donor=fx.SAIL, names={"eng": "Fast Sail A"}, clone_id="a",
                      edit=ShipPartEdit(shops=("Store_Del_Shipitem_01",))),
        ShipPartClone(donor=fx.CANNON, names={"eng": "Heavy Gun B"}, clone_id="b",
                      edit=ShipPartEdit(shops=("Store_Del_Shipitem_01",))),
    ))
    plan = service.plan_ship_mod(source, cat, recipe)
    intents = plan.operations[0]["intents"]
    assert len(intents) == 2
    assert len({intent["new"]["raw_d"] for intent in intents}) == 2
    assert set(plan.clones["a"]["files"]).isdisjoint(set(plan.clones["b"]["files"]))

    gimmick_texts = {e.key: e.text for e in parse_paloc(plan.patches[gimmick_paloc_path]).entries}
    for gk in plan.clones["a"]["gimmicks"].values():
        assert gimmick_texts[str(gimmick_text_key(int(gk)))] == "Fast Sail A"
    for gk in plan.clones["b"]["gimmicks"].values():
        assert gimmick_texts[str(gimmick_text_key(int(gk)))] == "Heavy Gun B"
