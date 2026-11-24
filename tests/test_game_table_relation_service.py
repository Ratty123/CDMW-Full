"""Relations between tables, display names, Used By caching and export rules (owned fixtures)."""

from __future__ import annotations

import json
import threading

import pytest

from cdmw.domain.cancellation import RunCancelled
from cdmw.domain.game_tables.relation_graph import (
    key_width,
    relation_graph,
    relations_from,
    target_of,
    to_csv,
    to_json,
)
from cdmw.services.game_table_relation_service import (
    BADGE_BASE,
    BADGE_DLC_ONLY,
    BADGE_OVERRIDE,
    GameTableRelationService,
    badge,
    name_category,
)
from tests.test_game_tables_studio import named_inventory_layers, skill_layers


def test_relations_need_a_matching_name_and_the_target_key_width():
    graph = relation_graph()

    assert target_of("_itemInfo") == "iteminfo" and target_of("_itemInfoWrapper") == "iteminfo"
    assert target_of("_completeStageInfo") == "stageinfo" and target_of("_parentSkill") == "skill"
    assert target_of("_convertItemInfoByDropNPC") is None and target_of("_maxSlotCount") is None
    stock = {(r.owner, r.field): r for r in relations_from("storeinfo")}
    assert stock[("StockData", "_storeInfo")].target == "storeinfo" and key_width("storeinfo") == 2
    assert stock[("StockData", "_storeInfo")].width == 2
    assert stock[("DropInfoData", "_keyRaw")].target == "iteminfo"  # declared: drop entries name their item
    groups = {r.field: r for r in relations_from("skillgroupinfo")}
    assert groups["_skillInfoList"].many and groups["_skillInfoList"].target == "skill"
    sources = {r.source for r in graph.into_table("iteminfo")}
    assert {"dropsetinfo", "storeinfo", "itemgroupinfo"} <= sources
    for relations in graph.forward.values():
        for relation in relations:
            assert relation.width >= key_width(relation.target) > 0


def service(counter=None, texts=None):
    data = {"inventory": named_inventory_layers(), "skill": skill_layers()}

    def layers(name, _stop):
        if counter is not None:
            counter.append(name)
        if name not in data:
            raise ValueError(f"The game archives have no {name} table.")
        return data[name]

    identity_calls = []

    def identity(_stop):
        identity_calls.append(1)
        return {"exe": "test"}

    result = GameTableRelationService(layers, texts=texts, identity=identity)
    result.identity_calls = identity_calls
    return result


def test_an_unset_or_missing_game_folder_is_refused(tmp_path):
    from cdmw.services.game_table_relation_service import for_game

    for root in ("", "   ", None, tmp_path / "missing"):
        with pytest.raises(ValueError, match="Set the game folder"):
            for_game(root)
    assert for_game(tmp_path).game_root == tmp_path


def test_rows_get_badges_and_names_from_their_name_field():
    reads = []
    names_seen = []

    def texts(category, _stop):
        names_seen.append(category)
        return {"7001": "Coin Purse", "7002": "Backpack"}

    relations = service(reads, texts)
    loaded = relations.load("inventory")

    assert {row.key: badge(row) for row in loaded.view.rows} == {1: BADGE_BASE, 2: BADGE_OVERRIDE, 3: BADGE_BASE,
                                                                  9: BADGE_DLC_ONLY}
    assert loaded.name_keys[1][0] == 7001  # the bag's name, not its pick-up alert text
    names = relations.display_names(loaded)
    assert names == {1: "Coin Purse", 2: "Backpack", 3: "Quest", 9: "DlcHouse"}
    relations.display_names(loaded)
    assert names_seen == ["inventory"] and name_category("iteminfo") == "item" and name_category("skill") == "skill"


def test_used_by_is_indexed_once_per_game_and_honours_cancellation():
    reads = []
    relations = service(reads)

    assert [(u.source, u.key, u.field) for u in relations.used_by("skill", 1)] == [("skill", 2, "_parentSkill")]
    reads_after_index = list(reads)
    assert [(u.source, u.key) for u in relations.used_by("skill", 2)] == [("skill", 3)]
    assert relations.used_by("skill", 3) == ()
    assert reads == reads_after_index and relations.identity_calls == [1]

    stop = threading.Event()
    stop.set()
    with pytest.raises(RunCancelled):
        service().used_by("skill", 1, stop_event=stop)


def test_references_resolve_lists_and_single_values():
    relations = service()
    loaded = relations.load("skill")

    references = relations.references(loaded, 2)

    assert [(r.relation.field, r.value, r.relation.target) for r in references
            if r.relation.field == "_parentSkill"] == [("_parentSkill", 1, "skill")]
    assert relations.references(loaded, 999) == ()


def test_layer_versions_give_each_copy_of_a_row():
    relations = service()
    loaded = relations.load("inventory")

    versions = relations.layer_versions(loaded, 2)

    assert [v.stem for v in versions] == ["inventory", "inventory.dlc_01"]
    assert versions[0].values["_defaultSlotCount"] == 50 and versions[1].values["_defaultSlotCount"] == 60


def test_exports_are_deterministic_and_never_run_as_formulas():
    text = to_csv(["key", "name"], [{"key": 1, "name": "=HYPERLINK(\"x\")"}, {"key": 2, "name": "-5"},
                                    {"key": 3, "name": "+cmd"}])

    assert text.splitlines() == ["key,name", "1,\"'=HYPERLINK(\"\"x\"\")\"", "2,-5", "3,'+cmd"]
    document = json.loads(to_json("inventory", ["key", "values"], [{"key": 1, "values": (1, 2)}]))
    assert document == {"table": "inventory", "columns": ["key", "values"], "rows": [{"key": 1, "values": [1, 2]}]}
    relations = service()
    loaded = relations.load("inventory")
    csv_text = relations.export_text(loaded, loaded.view.rows, {1: "Coin Purse"}, "csv")
    assert csv_text.splitlines()[1].startswith("1,Money,Coin Purse,Base,")
