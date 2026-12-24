"""`cdmw_cdpatch_v1`: the strict recipe contract shared with the unified project build (#6)."""

import copy
import json
from pathlib import Path

import pytest

from cdmw.domain.game_tables import cdpatch_schema as S

REPO = Path(__file__).resolve().parents[1]

#: The wire example of docs/plans/active/relational-gameplay-and-cdpatch.md section 4, verbatim.
PLAN_EXAMPLE = """{
  "format": "cdmw_cdpatch_v1",
  "id": "balanced-loot-and-stacks",
  "title": "2x Boss Loot & 5x Consumable Stacks",
  "author": "AuthorName",
  "version": "1.0.0",
  "authored_game_build": "2.05.01",
  "rules": [
    {
      "id": "r1",
      "table": "iteminfo",
      "layer": "active",
      "selector": {
        "kind": "query",
        "where": [
          { "field": "_maxStackCount", "op": "gt", "value": 1 },
          { "field": "_maxStackCount", "op": "lt", "value": 9999 }
        ]
      },
      "target": "_maxStackCount",
      "operation": { "op": "multiply", "factor": 5, "round": "nearest", "max": 9999 },
      "on_vanilla_change": "rebase_if_relative"
    },
    {
      "id": "r2",
      "table": "dropsetinfo",
      "layer": "active",
      "selector": { "kind": "row", "key": 1024, "string_key": "DropSet_Boss_Example" },
      "target": ["DropInfoData", "*", "_percent"],
      "operation": { "op": "multiply", "factor": 2.0, "round": "nearest", "max": 1000000 },
      "expected_before": null,
      "on_vanilla_change": "rebase_if_relative"
    }
  ],
  "dmm_appends": []
}"""


def example() -> dict:
    return json.loads(PLAN_EXAMPLE)


def test_the_plan_example_parses_and_writes_back_deterministically():
    recipe = S.loads_recipe(PLAN_EXAMPLE, tables={"iteminfo", "dropsetinfo"})

    assert recipe.id == "balanced-loot-and-stacks" and recipe.authored_game_build == "2.05.01"
    stacks, loot = recipe.rules
    assert stacks.selector.kind == "query" and [(p.field, p.op, p.value) for p in stacks.selector.where] == [
        ("_maxStackCount", "gt", 1), ("_maxStackCount", "lt", 9999)]
    assert stacks.operation == S.Operation("multiply", factor=5, maximum=9999)
    assert loot.selector == S.Selector("row", key=1024, string_key="DropSet_Boss_Example")
    assert loot.target == ("DropInfoData", "*", "_percent") and S.is_owner_path(loot.target)
    assert recipe.tables() == {"iteminfo", "dropsetinfo"}
    text = S.dumps_recipe(recipe)
    assert S.loads_recipe(text) == recipe
    assert S.dumps_recipe(S.loads_recipe(text)) == text
    assert S.recipe_digest(S.loads_recipe(text)) == S.recipe_digest(recipe)
    assert text.endswith("\n") and json.loads(text)["rules"][1]["expected_before"] is None


def test_both_path_forms_are_accepted_and_told_apart():
    document = example()
    document["rules"][1]["target"] = ["_list", "*", "_percent"]
    document["rules"][0]["target"] = ["_list", 2, "_percent"]

    first, second = S.parse_recipe(document).rules

    assert first.target == ("_list", 2, "_percent") and not S.is_owner_path(first.target)
    assert not S.has_wildcard(first.target) and S.has_wildcard(second.target)


def _set(path, value):
    def mutate(document):
        node = document
        for part in path[:-1]:
            node = node[part]
        node[path[-1]] = value
    return mutate


def _delete(path):
    def mutate(document):
        node = document
        for part in path[:-1]:
            node = node[part]
        del node[path[-1]]
    return mutate


@pytest.mark.parametrize("mutate, message", [
    (_set(("eval",), "__import__('os')"), "unknown key"),
    (_set(("rules", 0, "operation"), {"op": "eval", "expr": "x * 5"}), "unknown operation 'eval'"),
    (_set(("rules", 0, "operation"), {"op": "multiply", "factor": 5, "script": "x"}), "unknown key"),
    (_set(("rules", 0, "operation"), {"op": "set", "value": "1+1"}), "must be a number"),
    (_set(("rules", 0, "operation"), {"op": "multiply", "factor": True}), "must be a number"),
    (_set(("rules", 0, "operation"), {"op": "multiply", "factor": -1}), "cannot be negative"),
    (_set(("rules", 0, "operation"), {"op": "multiply", "factor": 2, "round": "banker"}), "must be one of"),
    (_set(("rules", 0, "operation"), {"op": "clamp"}), "clamp needs min, max or both"),
    (_set(("rules", 0, "operation"), {"op": "add", "amount": 1, "min": 5, "max": 1}), "min must not exceed max"),
    (_set(("rules", 0, "selector", "where", 0, "op"), "regex"), "unknown predicate 'regex'"),
    (_set(("rules", 0, "selector", "where", 0, "value"), [1, "a"]), "must be a number"),
    (_set(("rules", 0, "selector", "kind"), "sql"), "kind is one of"),
    (_set(("rules", 0, "target"), "_key"), "keys are never edited"),
    (_set(("rules", 0, "target"), "_stringKey"), "keys are never edited"),
    (_set(("rules", 1, "target"), ["DropInfoData", "*", "_key"]), "keys are never edited"),
    (_set(("rules", 1, "target"), ["DropInfoData", "_percent"]), "owner path is exactly"),
    (_set(("rules", 1, "target"), ["*", "_percent"]), "starts with a field name or an owner class"),
    (_set(("rules", 1, "target"), ["_list", "*", "*"]), "ends with a member name"),
    (_set(("rules", 0, "target"), "maxStackCount"), "must be a field name"),
    (_set(("rules", 0, "layer"), "dlc_01"), "must be one of active"),
    (_set(("rules", 0, "on_vanilla_change"), "ignore"), "must be one of"),
    (_set(("rules", 1, "expected_before"), {"1024": 5}), "pins one value or a list"),
    (_set(("rules", 0, "expected_before"), 7), "pins an object of row keys"),
    (_set(("rules", 0, "expected_before"), {"x": 7}), "decimal row keys"),
    (_set(("rules", 1, "selector", "key"), -1), "whole row key"),
    (_set(("rules", 1, "id"), "r1"), "used twice"),
    (_set(("format",), "cdmw_cdpatch_v2"), "format must be"),
    (_set(("id",), "Has Spaces"), "lowercase letters"),
    (_delete(("rules", 0, "operation")), "missing key"),
    (_set(("rules",), []), "at least one rule"),
    (_set(("dmm_appends",), [{"id": "a1", "file": "iteminfo.pabgb",
                              "intent": {"op": "array_append", "key": 1, "field": "x", "new": 1}}]), "DMM appends go to"),
    (_set(("dmm_appends",), [{"id": "a1", "file": "itemgroupinfo.pabgb",
                              "intent": {"op": "list_append", "key": 1, "field": "item_info_list", "new": 1}}]),
     "takes op 'array_append'"),
    (_set(("dmm_appends",), [{"id": "a1", "file": "itemgroupinfo.pabgb",
                              "intent": {"op": "array_append", "key": 1, "field": "item_info_list", "new": "x"}}]),
     "item group member is an item key"),
])
def test_anything_that_is_not_plain_data_is_refused(mutate, message):
    document = copy.deepcopy(example())
    mutate(document)

    with pytest.raises(S.CdpatchError, match=message):
        S.parse_recipe(document)


def test_an_unknown_table_is_refused_when_the_tables_are_known():
    with pytest.raises(S.CdpatchError, match="'iteminfo' is not a table"):
        S.loads_recipe(PLAN_EXAMPLE, tables={"dropsetinfo"})


@pytest.mark.parametrize("text, message", [
    ('{"format": "cdmw_cdpatch_v1", "id": "a", "rules": [], "id": "b"}', "appears twice"),
    (PLAN_EXAMPLE.replace('"factor": 5,', '"factor": NaN,'), "NaN is not a number"),
    (PLAN_EXAMPLE.replace('"factor": 5,', '"factor": Infinity,'), "Infinity is not a number"),
    ("[1, 2]", "must be an object"),
    ("not json", "must be JSON"),
])
def test_json_holes_are_closed(text, message):
    with pytest.raises(S.CdpatchError, match=message):
        S.loads_recipe(text)


@pytest.mark.parametrize("change", [
    lambda d: d.update(title="\ud800"),
    lambda d: d["dmm_appends"][0]["intent"].update(new={"\ud800": 1}),
])
def test_half_a_character_is_refused_because_no_file_can_hold_it(change):
    document = {"format": "cdmw_cdpatch_v1", "id": "x", "rules": [], "dmm_appends": [
        {"id": "a1", "file": "storeinfo.pabgb",
         "intent": {"op": "array_append", "key": 1, "field": "stock_data_list", "new": {"a": 1}}}]}
    S.parse_recipe(document)
    change(document)
    with pytest.raises(S.CdpatchError):
        S.loads_recipe(json.dumps(document))


@pytest.mark.parametrize("name", [[], {}, 5, None])
def test_an_append_file_that_is_not_text_is_refused_in_words(name):
    with pytest.raises(S.CdpatchError, match="DMM appends go to"):
        S.parse_recipe({"format": "cdmw_cdpatch_v1", "id": "x", "rules": [], "dmm_appends": [
            {"id": "a1", "file": name,
             "intent": {"op": "array_append", "key": 1, "field": "item_info_list", "new": 5}}]})


def test_size_and_encoding_are_bounded():
    with pytest.raises(S.CdpatchError, match="limited to 4 MiB"):
        S.loads_recipe(b" " * (S.MAX_BYTES + 1))
    with pytest.raises(S.CdpatchError, match="must be UTF-8"):
        S.loads_recipe(b"\xff\xfe{}")
    assert S.loads_recipe(b"\xef\xbb\xbf" + PLAN_EXAMPLE.encode()).id == "balanced-loot-and-stacks"


def test_pins_and_appends_round_trip():
    document = example()
    document["rules"][0]["expected_before"] = {"7": 20, "12": 3}
    document["rules"][1]["expected_before"] = [500000, 1000000]
    document["experimental_scalars"] = True
    document["dmm_appends"] = [{"id": "g1", "file": "itemgroupinfo.pabgb",
                                "intent": {"op": "array_append", "key": 4, "field": "item_info_list", "new": 1001295}}]

    recipe = S.parse_recipe(document)

    assert recipe.rules[0].expected_before == {7: 20, 12: 3}
    assert recipe.rules[1].expected_before == (500000, 1000000)
    assert recipe.experimental_scalars and recipe.dmm_appends[0].intent["new"] == 1001295
    assert S.loads_recipe(S.dumps_recipe(recipe)) == recipe


def _enums(node, found):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "enum":
                found.append(tuple(value))
            _enums(value, found)
    elif isinstance(node, list):
        for value in node:
            _enums(value, found)
    return found


def test_the_published_json_schema_names_the_runtime_enums():
    schema = json.loads((REPO / "schemas" / "cdpatch.v1.json").read_text(encoding="utf-8"))
    enums = set(_enums(schema, []))
    defs = schema["$defs"]

    assert schema["properties"]["format"] == {"const": S.FORMAT}
    assert set(schema["properties"]) == set(S._TOP_KEYS) and set(schema["required"]) == S._TOP_REQUIRED
    assert set(defs["rule"]["properties"]) == set(S._RULE_KEYS) and set(defs["rule"]["required"]) == S._RULE_REQUIRED
    assert tuple(defs["predicate"]["properties"]["op"]["enum"]) == S.PREDICATE_OPS
    assert tuple(defs["round"]["enum"]) == S.ROUNDING
    assert tuple(defs["rule"]["properties"]["layer"]["enum"]) == S.LAYERS
    assert tuple(defs["rule"]["properties"]["on_vanilla_change"]["enum"]) == S.VANILLA_POLICIES
    assert tuple(defs["dmm_append"]["properties"]["file"]["enum"]) == tuple(S.DMM_APPEND_FILES)
    operations = {branch["properties"]["op"]["const"]: branch for branch in defs["operation"]["oneOf"]}
    assert tuple(operations) == S.OPERATION_OPS
    for op, (required, allowed) in S._OPERATION_KEYS.items():
        assert set(operations[op]["properties"]) == allowed and set(operations[op]["required"]) == required
    assert {branch["properties"]["kind"]["const"] for branch in defs["selector"]["oneOf"]} == set(S.SELECTOR_KINDS)
    assert ("_key", "_stringKey") in enums
