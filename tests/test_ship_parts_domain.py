"""Pure ship-part rules: hulls, `ship_recipe` shape and merge, clone allocation, cross-hull donors."""

import pytest

from cdmw.core.stringinfo_table import stringinfo_key
from cdmw.domain.ship_parts import delivery
from cdmw.domain.ship_parts.allocation import (
    CloneAllocationError,
    CloneKeys,
    allocate_clone_keys,
    cloned_path,
    cloned_string_key,
    same_length_clone_path,
)
from cdmw.domain.ship_parts.catalog import HULLS, SHIP_SLOTS, hull, hull_for_selector, hull_keys, is_ship_slot
from cdmw.domain.ship_parts.hulls import (
    DOCKING_LIST,
    DOCKING_SINGLE,
    HullUnlockRefused,
    PartFacts,
    hull_support,
    plan_hull_unlock,
)
from cdmw.domain.ship_parts.recipe import (
    MaterialEdit,
    MeshSwap,
    PriceEdit,
    RecipeError,
    ShipPartClone,
    ShipPartEdit,
    ShipRecipe,
    StatEdit,
    merge_recipes,
    recipe_from_data,
)


def test_hull_selectors_are_the_shipped_hashes():
    # The seven hashes the 102 shipped parts carry (census 2026-11-25).
    assert {item.key: item.selector for item in HULLS} == {
        "small": 1611026103, "standard": 1957944328, "large": 240512000, "verylarge": 2820301115,
        "galleyship": 2197556662, "turtleship": 140613580, "panokseon": 2717567644}
    assert hull_for_selector(stringinfo_key("verybigboat_none")).key == "standard"
    assert hull_keys((240512000, 1, 240512000)) == ("large", "#1")
    assert sum(item.shipped for item in SHIP_SLOTS) == 102
    assert is_ship_slot("turtleshipbowcannon") and not is_ship_slot("Upperbody")


def test_delivery_writes_ship_rows_to_the_dlc_layer():
    assert delivery.layer_stem("iteminfo") == "iteminfo.dlc_01"
    assert delivery.layer_stem("gimmickinfo.dlc_01") == "gimmickinfo.dlc_01"
    assert delivery.layer_table_paths("storeinfo")[0].endswith("storeinfo.dlc_01.staticinfobody")
    assert "DMM mod folders only" in delivery.CDMW_PACKAGE_REFUSAL
    assert delivery.MIN_DMM_VERSION in delivery.EXPERIMENTAL_NOTE


def _recipe():
    return ShipRecipe(
        title="Fast sails",
        overrides=(ShipPartEdit(item_key=1005571, stats=(StatEdit(0, 1000090, 4000),), prices=(PriceEdit(1, 900),),
                                hulls=("Standard",), shops=("Store_Del_Shipitem_01",),
                                materials=(MaterialEdit("_tintColorR", "1, 0.5, 0", kind="color"),)),),
        clones=(ShipPartClone(donor=1005584, names={"eng": "Gold Prow"},
                              edit=ShipPartEdit(materials=(MaterialEdit("_baseColorTexture", "Object\\Texture\\gold.dds",
                                                                        gimmick=1013602),))),),
    )


def test_recipe_round_trips_and_normalises_values():
    recipe = _recipe()
    edit = recipe.overrides[0]
    assert edit.hulls == ("standard",)
    assert edit.materials[0].value == "1.000000 0.500000 0.000000"
    assert recipe.clones[0].edit.materials[0].value == "object/texture/gold.dds"
    assert recipe_from_data(recipe.to_data()) == recipe


@pytest.mark.parametrize("build, message", [
    (lambda: StatEdit(0, 1, 2 ** 31), "Stat value"),
    (lambda: MaterialEdit("_baseColorTexture", "a.png"), ".dds"),
    (lambda: MaterialEdit("_tint", "1 2", kind="color"), "three numbers"),
    (lambda: MaterialEdit("_x", "1", kind="float", file="a.prefab"), ".pami or .pac_xml"),
    (lambda: MeshSwap("object/a.pam", "C:/mesh.pac"), "same kind"),
    (lambda: MeshSwap("object/a.dds", "C:/a.dds"), "only a .pam"),
    (lambda: ShipPartEdit(item_key=1, hulls=("rowboat",)), "Unknown hull"),
    (lambda: ShipPartEdit(item_key=1, stats=(StatEdit(0, 5, 1), StatEdit(0, 5, 2))), "twice"),
    (lambda: ShipPartClone(donor=5, names={"de": "Bug"}), "English name"),
    (lambda: ShipRecipe(overrides=(ShipPartEdit(item_key=0, stats=(StatEdit(0, 1, 1),)),)), "item key"),
])
def test_malformed_recipes_name_the_value(build, message):
    with pytest.raises(RecipeError, match=message):
        build()


@pytest.mark.parametrize("damage", [
    {"overrides": 5}, {"clones": 5}, {"overrides": [{"item_key": 1, "stats": ["x"]}]},
    {"clones": [{"donor": 1, "names": "Bob"}]},
])
def test_a_damaged_recipe_file_is_refused_in_words(damage):
    with pytest.raises(RecipeError, match="ship recipe"):
        recipe_from_data({"schema": "cdmw.ship_recipe", "version": 1, **damage})


def test_newer_or_foreign_recipes_are_refused():
    with pytest.raises(RecipeError, match="not a ship recipe"):
        recipe_from_data({"schema": "cdmw.atmosphere"})
    with pytest.raises(RecipeError, match="version 2"):
        recipe_from_data({"schema": "cdmw.ship_recipe", "version": 2})


def test_merge_combines_and_reports_conflicting_values():
    first = ShipRecipe(overrides=(ShipPartEdit(item_key=10, stats=(StatEdit(0, 1, 5),), hulls=("small",),
                                               shops=("A",)),))
    second = ShipRecipe(overrides=(
        ShipPartEdit(item_key=10, stats=(StatEdit(0, 1, 6), StatEdit(1, 1, 7)), hulls=("large", "small"), shops=("B",)),
        ShipPartEdit(item_key=11, prices=(PriceEdit(1, 3),)),
    ), clones=(ShipPartClone(donor=10, names={"eng": "Copy"}),))
    same = ShipRecipe(overrides=(ShipPartEdit(item_key=10, stats=(StatEdit(1, 1, 7),)),),
                      clones=(ShipPartClone(donor=10, names={"eng": "Copy"}),))
    merged = merge_recipes([("one", first), ("two", second), ("three", same)])
    assert [c.slot for c in merged.conflicts] == [("stat", 0, 1)]
    assert merged.conflicts[0].owners == ("one", "two") and "different values" in merged.conflicts[0].text
    ten = merged.recipe.override(10)
    assert ten.stats == (StatEdit(1, 1, 7),) and ten.hulls == ("small", "large") and ten.shops == ("A", "B")
    assert merged.recipe.override(11).prices == (PriceEdit(1, 3),)
    assert [c.clone_id for c in merged.recipe.clones] == ["clone-10", "three:clone-10"]
    # Order of equal values does not matter.
    assert merge_recipes([("two", second), ("one", first), ("three", same)]).recipe == merged.recipe


def test_clone_keys_avoid_both_tables_and_reuse_free_earlier_keys():
    keys = allocate_clone_keys(3, item_keys={1990000}, gimmick_keys={1990002}, reserved={1990003})
    assert keys == CloneKeys(1990001, (1990004, 1990005, 1990006))
    assert keys.gimmick_map((7, 8, 9)) == {7: 1990004, 8: 1990005, 9: 1990006}
    earlier = CloneKeys(1990500, (1990501,))
    assert allocate_clone_keys(1, item_keys=(), gimmick_keys=(), preferred=earlier) == earlier
    assert allocate_clone_keys(1, item_keys={1990500}, gimmick_keys=(), preferred=earlier).item == 1990000
    with pytest.raises(CloneAllocationError):
        keys.gimmick_map((1,))


def test_clone_file_names_keep_the_family_and_child_names_keep_their_length():
    assert cloned_path("/object/cd_gimmick/a/gimmick_ship_bowdeco_0001_index0002.prefab", 1990000) == \
        "/object/cd_gimmick/a/gimmick_ship_bowdeco_0001_index0002_cdmw1990000.prefab"
    assert cloned_string_key("item_ship_bowdeco_0001", 1990000) == "item_ship_bowdeco_0001_CDMW_1990000"
    taken = {"object/bin__/x/gimmick_ship_cannon_9000_parts02.prefab"}
    found = same_length_clone_path("object/bin__/x/gimmick_ship_cannon_0001_parts02.prefab", 1990000, taken.__contains__)
    assert found == "object/bin__/x/gimmick_ship_cannon_9001_parts02.prefab"
    assert len(found) == len("object/bin__/x/gimmick_ship_cannon_0001_parts02.prefab")
    with pytest.raises(CloneAllocationError, match="four-digit"):
        same_length_clone_path("object/x/lamp_a.prefab", 1990000, lambda _p: False)


PARTS = (
    PartFacts(1, "ShipCannon", ("standard", "large"), ("L_00", "L_01"), DOCKING_LIST),
    PartFacts(2, "ShipCannon", ("turtleship",), ("Wall_L_00",), DOCKING_LIST),
    PartFacts(3, "ShipSail", ("small",), ("B_GMK_05",), DOCKING_SINGLE),
    PartFacts(4, "ShipSail", ("large",), ("B_GMK_05",), DOCKING_SINGLE),
    PartFacts(5, "ShipSail", ("galleyship",), ("B_GMK_09",), DOCKING_SINGLE),
)


def test_cross_hull_unlock_copies_a_donors_missing_sockets():
    assert hull_support(PARTS)[("shipcannon", "large")] == (1,)
    unlock = plan_hull_unlock(PARTS[1], ("large", "turtleship"), PARTS)
    assert unlock.added == ("large",) and unlock.donors == {"large": 1}
    assert unlock.sockets == ((1, "L_00"), (1, "L_01"))
    sail = plan_hull_unlock(PARTS[2], ("large",), PARTS)
    assert sail.added == ("large",) and sail.sockets == ()


def test_cross_hull_unlock_is_refused_without_a_shipped_donor():
    with pytest.raises(HullUnlockRefused, match="No shipped ShipCannon part fits the panokseon"):
        plan_hull_unlock(PARTS[0], ("panokseon",), PARTS)
    with pytest.raises(HullUnlockRefused, match="dock at one socket"):
        plan_hull_unlock(PARTS[2], ("galleyship",), PARTS)
    assert plan_hull_unlock(PARTS[0], ("standard",), PARTS).is_empty
