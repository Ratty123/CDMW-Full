"""Whole outfits by in-game name: which items belong together and which models they bring."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from cdmw.blender_addon.cdmw_blender_bridge.core.names import character_of, friendly_name, slot_name
from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
from cdmw.services.blender_bridge.outfits import OutfitCatalog, group_outfits, parse_worn_items
from tests.test_blender_bridge_bodies import FakeIndex
from tests.test_prefab_binary_edit import _build as build_prefab

KLIFF = "character/model/1_pc/1_phm/armor/"
DAMIANE = "character/model/1_pc/2_phw/armor/"


def _row(item_id, internal, name, equip, *files, stems=(), **extra):
    return {"item_id": item_id, "internal_name": internal, "display_name": name, "equip_type": equip,
            "pac_files": list(files), "model_stems": list(stems), **extra}


def _solas():
    return [
        _row(3, "Solas_PlateArmor_Gloves", "Solas Plate Gloves", "Hand", "cd_phm_00_hand_0001.pac"),
        _row(1, "Solas_PlateArmor_Helm", "Solas Plate Helm", "Helm", "cd_phm_00_hel_0001.pac"),
        _row(2, "Solas_PlateArmor_Armor", "Solas Plate Armor", "Upperbody", "cd_phm_00_ub_0001.pac",
             localized_names=["Solas-Plattenrüstung"]),
    ]


def _sets(rows):
    return {outfit.name: [item.item_id for item in outfit.items]
            for outfit in group_outfits(parse_worn_items(rows)) if len(outfit.items) > 1}


# -- which items belong together ---------------------------------------------------------

def test_items_that_share_a_name_are_one_outfit_from_head_to_foot():
    outfits = group_outfits(parse_worn_items(_solas()))
    assert [(outfit.name, len(outfit.items)) for outfit in outfits] == [
        ("Solas Plate", 3), ("Solas Plate Armor", 1), ("Solas Plate Gloves", 1), ("Solas Plate Helm", 1)]
    assert outfits[0].path == "outfit:1+2+3"
    assert outfits[0].row()["slots"] == ["hel", "ub", "hand"] and outfits[0].row()["ext"] == ".outfit"


def test_only_things_a_character_wears_count():
    rows = [
        _row(1, "Solas_Sword", "Solas Sword", "OneHandSword", "cd_phm_01_sword_0001.pac"),
        _row(2, "Solas_Helm", "Solas Helm", "Helm"),
        _row(3, "Solas_Helm", "Solas Helm", "Helm", "cd_dropitem_hel_0001.pac"),
        _row(4, "Solas_Helm", "", "Helm", "cd_phm_00_hel_0001.pac"),
        _row(5, "Test_Helm", "Test Helm", "Helm", "cd_phm_00_hel_0002.pac", test_memo="test"),
    ]
    assert parse_worn_items(rows) == ()


def test_items_without_a_word_in_common_are_no_outfit():
    assert _sets([
        _row(1, "Quest_Helm", "Miner's Cap", "Helm", "a.pac"), _row(2, "Quest_Armor", "Guard Coat", "Upperbody", "b.pac"),
    ]) == {}


def test_two_versions_of_one_outfit_are_told_apart():
    rows = [
        _row(number * 10 + index, f"Vow_{numeral}_{part}", f"Vow {word}", equip, f"{numeral}{part}.pac")
        for number, numeral in enumerate(("I", "II"), 1)
        for index, (part, word, equip) in enumerate((("Helm", "Helm", "Helm"), ("Armor", "Armor", "Upperbody")))
    ]
    assert _sets(rows) == {"Vow I": [10, 11], "Vow II": [20, 21]}


def test_one_slot_twice_is_split_by_material_or_left_alone():
    def pair(material, first):
        return [_row(first, f"Bear_{material}_Helm", f"Bear {material} Helm", "Helm", f"{material}h.pac"),
                _row(first + 1, f"Bear_{material}_Armor", f"Bear {material} Armor", "Upperbody", f"{material}u.pac")]

    assert _sets(pair("Leather", 1) + pair("Plate", 3)) == {"Bear Leather": [1, 2], "Bear Plate": [3, 4]}
    twice = pair("Plate", 1) + [_row(9, "Bear_Plate_Helm", "Bear Plate Helm", "Helm", "again.pac")]
    assert _sets(twice) == {}, "two helmets of one kind cannot be worn together"


# -- searching ------------------------------------------------------------------------

def _catalog(files, rows):
    index = FakeIndex(files)
    bodies = SimpleNamespace(index=lambda: index, entry=index.active_entry, read=lambda entry: index.files[entry.path])
    worn = parse_worn_items(rows)
    return OutfitCatalog(bodies, lambda: worn)


def test_a_search_puts_whole_outfits_first_and_knows_other_languages():
    catalog = _catalog({}, _solas())
    assert [row["display_name"] for row in catalog.search("solas")["results"]] == [
        "Solas Plate", "Solas Plate Armor", "Solas Plate Gloves", "Solas Plate Helm"]
    assert [row["display_name"] for row in catalog.search("solas gloves")["results"]] == [
        "Solas Plate", "Solas Plate Gloves"]
    assert catalog.search("plattenrüstung")["total"] == 2
    assert catalog.search("dragon")["results"] == [] and catalog.search("dragon")["error"] == ""
    assert "Item Finder" in _catalog({}, []).search("solas")["error"]


def test_a_search_over_everything_shows_a_few_outfits_above_the_files():
    index = FakeIndex({f"{KLIFF}cd_phm_00_hel_0001.pac": b"pac"})
    worn = parse_worn_items(_solas())
    names = SimpleNamespace(worn_items=lambda: worn, search_maps=lambda: ({}, {}), display_name_for=lambda _path: "Solas Plate Helm",
                            search_alias_for=lambda _path: "solas plate helm")
    bodies = SimpleNamespace(index=lambda: index, entry=index.active_entry, read=lambda entry: b"")
    catalog = ArchiveMeshCatalog(bodies, name_resolver=names)
    assert catalog.search_assets("solas", kind="mesh", category="all")["results"][0]["path"] == "outfit:1+2+3"
    assert not any(row["ext"] == ".outfit" for row in catalog.search_assets("solas", kind="mesh", category="weapons")["results"])
    sets = catalog.search_assets("solas", kind="mesh", category="sets")["results"]
    assert {row["ext"] for row in sets} == {".outfit"}
    assert catalog.search_assets("", kind="mesh", category="all")["results"][0]["ext"] == ".pac"


# -- the models of an outfit --------------------------------------------------------------

def test_an_outfit_brings_the_models_of_one_wearer():
    rows = [
        _row(1, "Solas_Helm", "Solas Helm", "Helm", "cd_phm_00_hel_0001.pac", stems=["cd_phm_00_hel_0001"]),
        _row(2, "Solas_Armor", "Solas Armor", "Upperbody", "cd_phm_00_ub_0001.pac",
             stems=["cd_phm_00_ub_0001", "cd_phw_00_ub_0001"]),
    ]
    files = {
        f"{KLIFF}cd_phm_00_hel_0001.pac": b"1", f"{KLIFF}cd_phm_00_ub_0001.pac": b"2",
        f"{DAMIANE}cd_phw_00_ub_0001.pac": b"3",
        "character/bin__/prefab/1_pc/1_phm/cd_phm_00_hel_0001.prefab": build_prefab(f"{KLIFF}cd_phm_00_hel_0001.pac"),
        "character/bin__/prefab/1_pc/1_phm/cd_phm_00_ub_0001.prefab": build_prefab(f"{KLIFF}cd_phm_00_ub_0001.pac"),
        "character/bin__/prefab/1_pc/2_phw/cd_phw_00_ub_0001.prefab": build_prefab(f"{DAMIANE}cd_phw_00_ub_0001.pac"),
    }
    catalog = _catalog(files, rows)
    outfit, models = catalog.models("outfit:1+2")
    assert outfit.name == "Solas"
    assert [(path.rsplit("/", 1)[-1], item.name) for path, item in models] == [
        ("cd_phm_00_hel_0001.pac", "Solas Helm"), ("cd_phm_00_ub_0001.pac", "Solas Armor")]
    _outfit, models = catalog.models("outfit:2", body="phw")
    assert [path.rsplit("/", 1)[-1] for path, _item in models] == ["cd_phw_00_ub_0001.pac"]


def test_oongka_wears_what_was_made_for_kliff_except_for_pieces_of_his_own():
    oongka = "character/model/1_pc/5_pom/armor/"
    names = {code: [f"cd_{code}_00_{part}_0001" for part in ("hel", "ub")] for code in ("phw", "phm")}
    names["pom"] = ["cd_pom_00_hel_0001"]
    folders = {"phm": KLIFF, "phw": DAMIANE, "pom": oongka}
    files = {}
    for code, stems in names.items():
        for stem in stems:
            files[f"{folders[code]}{stem}.pac"] = stem.encode()
            files[f"character/bin__/prefab/1_pc/{code}/{stem}.prefab"] = build_prefab(f"{folders[code]}{stem}.pac")
    rows = [
        _row(1, "Solas_Helm", "Solas Helm", "Helm", "cd_phm_00_hel_0001.pac",
             stems=["cd_phw_00_hel_0001", "cd_phm_00_hel_0001", "cd_pom_00_hel_0001"]),
        _row(2, "Solas_Armor", "Solas Armor", "Upperbody", "cd_phm_00_ub_0001.pac",
             stems=["cd_phw_00_ub_0001", "cd_phm_00_ub_0001"]),
    ]
    catalog = _catalog(files, rows)

    def stems(path):
        return [row[0].rsplit("/", 1)[-1] for row in catalog.models(path, body="pom")[1]]

    assert stems("outfit:1+2") == ["cd_pom_00_hel_0001.pac", "cd_phm_00_ub_0001.pac"]
    assert stems("outfit:2") == ["cd_phm_00_ub_0001.pac"]


def test_an_outfit_that_is_gone_says_so():
    catalog = _catalog({}, _solas())
    with pytest.raises(ValueError, match="no longer"):
        catalog.models("outfit:1+77")
    with pytest.raises(ValueError, match="not in the loaded archives"):
        catalog.models("outfit:1+2+3")
    catalog.bodies.index = lambda: None
    with pytest.raises(ValueError, match="Load the game archives"):
        catalog.models("outfit:1")


# -- names of files without an item ----------------------------------------------------------

@pytest.mark.parametrize("path, expected", [
    (f"{KLIFF}9_upperbody/cd_phm_00_ub_0239_01.pac", "Upper Body 0239-01"),
    ("cd_phm_00_ub_00_0239.pac", "Upper Body 0239"),
    ("cd_phw_00_nude_00_0001.pac", "Body 0001"),
    ("cd_t0012_foot_trap_01.pac", "Foot Trap 01"),
    ("cd_phm_00_sho_0018_l.pac", "Shoulders 0018-L"),
    ("my_own_thing.pac", "My Own Thing"),
    ("", ""),
])
def test_file_names_read_as_words(path, expected):
    assert friendly_name(path) == expected


def test_words_are_translated_and_the_wearer_is_named():
    assert friendly_name("cd_phm_00_ub_0239.pac", {"Upper Body": "Oberkörper"}.get) == "Oberkörper 0239"
    assert slot_name("cd_phm_00_ub_0239.pac") == "Upper Body"
    assert [character_of(f"cd_{code}_00_ub_0001.pac") for code in ("phm", "phw", "pom", "m0001")] == [
        "Kliff", "Damiane", "Oongka", ""]
