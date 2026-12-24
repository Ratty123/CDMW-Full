"""`.cdmwproj` schema and staged composition rules (plan #6 M1): pure, no disk."""

from __future__ import annotations

import json

import pytest

from cdmw.core.paloc_format import LocalizationEntry, encode_paloc, parse_paloc
from cdmw.core.windows_paths import is_reserved_name
from cdmw.domain.projects import project_composition as comp
from cdmw.domain.projects.project_schema import (
    LOCAL_DIRNAME,
    PROJECT_FORMAT,
    ComponentSource,
    ProjectComponent,
    ProjectError,
    add_component,
    find_machine_paths,
    game_path,
    machine_paths_in_text,
    move_component,
    new_component_id,
    new_project,
    project_from_document,
    project_relative_path,
    remove_component,
    selected_components,
    set_enabled,
    set_preset,
    set_priority_winner,
)

PALOC = "gamedata/stringtable/binary__/localizationstring_eng.paloc"


def component(component_id, kind="loose_files", **extra):
    return ProjectComponent(component_id, kind, component_id.title(), source=ComponentSource("adopted",
                                                                                             f"components/{component_id}"),
                            **extra)


def project_with(*components):
    project = new_project("Outfit", now=100.0)
    for item in components:
        project = add_component(project, item)
    return project


# --------------------------------------------------------------------------- the document


def test_a_project_round_trips_as_sorted_deterministic_json():
    project = project_with(component("armour"), component("recipe", "patch_recipe", document={"path": "x.cdpatch"}))
    project = set_preset(project, "Lite", ["armour"])
    project = set_priority_winner(project, "Character/Model/A.PAC", "armour")
    document = project.to_document()
    assert document["format"] == PROJECT_FORMAT
    text = json.dumps(document, sort_keys=True)
    again = project_from_document(json.loads(text))
    assert again.to_document() == document
    assert again.priority_winners == {"character/model/a.pac": "armour"}
    assert [item.id for item in again.components] == ["armour", "recipe"]
    assert again.preset("Full Mod").components == ("armour", "recipe"), "new components join Full Mod"
    assert again.preset("Lite").components == ("armour",)


@pytest.mark.parametrize("path", ["../outside", "/abs/path", "C:/Users/me/x", "a\\b", "components/../../x", "",
                                  "a//b", "./a", "a/./b", "x:y", "bad\x00name", f"{LOCAL_DIRNAME}/bindings.json"])
def test_paths_that_leave_the_project_or_name_the_local_folder_are_refused(path):
    with pytest.raises(ProjectError):
        project_relative_path(path)


def test_a_local_path_is_allowed_only_when_asked_for():
    assert project_relative_path(f"{LOCAL_DIRNAME}/x.json", allow_local=True) == f"{LOCAL_DIRNAME}/x.json"
    assert project_relative_path("components/armour/a.pac") == "components/armour/a.pac"


@pytest.mark.parametrize("path", ["../x.pac", "C:/x.pac", "a/../b"])
def test_game_paths_are_relative_and_lower_case(path):
    with pytest.raises(ProjectError):
        game_path(path)
    assert game_path("\\Character\\Model\\A.PAC") == "character/model/a.pac"


def test_machine_paths_are_found_anywhere_in_a_document():
    found = find_machine_paths({"a": ["fine/path", {"b": r"C:\Users\someone\mods"}], "c": "/home/me/x"})
    assert len(found) == 2
    assert find_machine_paths({"path": "components/x/y.json", "note": "ratio 1:2"}) == ()


def test_a_json_file_is_judged_by_its_values_not_its_spelling():
    harmless = json.dumps({"title": "Plan B:\nmore", "note": "Option A:\tyes"})
    assert "B:\\n" in harmless and machine_paths_in_text("components/x/x.cdpatch", harmless) == ()
    for path in (r"C:\Users\someone\x.dds", r"\\server\share\x.dds", "/home/me/x.dds"):
        assert machine_paths_in_text("notes.json", json.dumps({"a": [path], path: 1})), path
        assert machine_paths_in_text("notes.xml", f'line\n{path}\n'), path
    # A file that only claims to be JSON is still read as text.
    assert machine_paths_in_text("broken.json", r"{ C:\Users\someone\x.dds")


@pytest.mark.parametrize("title", ["Aux", "CON", "com1", "nul"])
def test_a_component_folder_never_gets_a_windows_device_name(title):
    first = new_component_id(title, ())
    assert not is_reserved_name(first) and first == f"component-{title.lower()}"
    assert new_component_id(title, (first,)) == f"{first}-2"


@pytest.mark.parametrize("value", [[1], "soon", float("inf"), float("nan"), {"a": 1}])
@pytest.mark.parametrize("name", ["created_at", "updated_at", "built_at"])
def test_a_time_that_is_no_time_is_refused_in_words(name, value):
    document = new_project("Knight", now=1.0).to_document()
    (document["witness"] if name == "built_at" else document)[name] = value
    with pytest.raises(ProjectError, match="not a time"):
        project_from_document(document)


@pytest.mark.parametrize("change", [
    lambda d: d.update(format="other"),
    lambda d: d.update(id="nothex"),
    lambda d: d["components"].append(dict(d["components"][0])),
    lambda d: d["components"][0].update(id="Bad Id"),
    lambda d: d["components"][0].update(enabled="yes"),
    lambda d: d["components"][0]["source"].update(path="../escape"),
    lambda d: d["witness"].update(files={"a/b.pac": "nothash"}),
])
def test_documents_cdmw_does_not_write_are_refused(change):
    document = project_with(component("armour")).to_document()
    change(document)
    with pytest.raises(ProjectError):
        project_from_document(document)


def test_presets_and_enable_toggles_choose_the_build_in_stage_order():
    project = project_with(component("armour"), component("recipe", "patch_recipe"), component("sound", "audio_edit"),
                           component("hud", "ui_hud_edit"))
    assert [item.id for item in selected_components(project)] == ["recipe", "hud", "sound", "armour"]
    project = set_enabled(project, "sound", False)
    assert "sound" not in {item.id for item in selected_components(project)}
    project = set_preset(project, "Lite / No Gameplay Tables", ["armour", "hud", "sound"])
    assert [item.id for item in selected_components(project, "Lite / No Gameplay Tables")] == ["hud", "armour"]
    with pytest.raises(ProjectError):
        selected_components(project, "Missing")
    moved = move_component(project, "armour", -10)
    assert sorted(moved.components, key=lambda item: item.order)[0].id == "armour"
    removed = remove_component(set_priority_winner(project, "a/b.pac", "armour"), "armour")
    assert removed.priority_winners == {} and all("armour" not in p.components for p in removed.presets)


# --------------------------------------------------------------------------- composition


def staged(owner, files, stage="files", operations=()):
    return comp.StagedOutput((owner,), owner.title(), stage, files, operations)


def no_game(_path):
    return None


def test_identical_bytes_are_kept_once_and_one_writer_is_used_as_is():
    plan = comp.compose([staged("a", {"x/same.dds": b"1", "x/a.pac": b"A"}), staged("b", {"x/same.dds": b"1"})],
                        read_vanilla=no_game)
    assert not plan.blocked
    assert plan.files == {"x/a.pac": b"A", "x/same.dds": b"1"}
    assert {item.path: item.outcome for item in plan.decisions} == {"x/a.pac": comp.SINGLE,
                                                                    "x/same.dds": comp.KEPT_ONCE}


def test_two_different_binaries_block_the_build_until_a_priority_winner_is_named():
    outputs = [staged("armour", {"character/model/a.pac": b"A"}), staged("other", {"character/model/a.pac": b"B"})]
    blocked = comp.compose(outputs, read_vanilla=no_game)
    assert blocked.blocked and "a.pac" not in "".join(blocked.files)
    (problem,) = blocked.problems()
    assert "Armour, Other write different bytes" in problem and "priority winner" in problem
    settled = comp.compose(outputs, read_vanilla=no_game, priority_winners={"Character/Model/A.pac": "other"})
    assert not settled.blocked and settled.files == {"character/model/a.pac": b"B"}
    (decision,) = settled.decisions
    assert decision.outcome == comp.WINNER and decision.winner == "other" and "Other wins over Armour" in decision.detail


def strings(**texts):
    return encode_paloc([LocalizationEntry(1, key, text) for key, text in texts.items()])


def test_structured_files_merge_record_by_record_on_the_shipped_file():
    shipped = strings(a="Apple", b="Bread")
    first = strings(a="Green apple", b="Bread")
    second = strings(a="Apple", b="Rye bread")
    plan = comp.compose([staged("one", {PALOC: first}), staged("two", {PALOC: second})],
                        read_vanilla={PALOC: shipped}.get)
    assert not plan.blocked
    merged = {entry.key: entry.text for entry in parse_paloc(plan.files[PALOC]).entries}
    assert merged == {"a": "Green apple", "b": "Rye bread"}
    assert plan.decisions[0].outcome == comp.MERGED


def test_a_record_both_components_change_blocks_with_the_record_named_and_a_winner_settles_it():
    shipped = strings(a="Apple")
    outputs = [staged("one", {PALOC: strings(a="Pear")}), staged("two", {PALOC: strings(a="Plum")})]
    plan = comp.compose(outputs, read_vanilla={PALOC: shipped}.get)
    assert plan.blocked
    (problem,) = plan.problems()
    assert "cannot be merged" in problem and "[a]" in problem and "same record" in problem
    settled = comp.compose(outputs, read_vanilla={PALOC: shipped}.get, priority_winners={PALOC: "one"})
    assert not settled.blocked and settled.files[PALOC] == strings(a="Pear")


def test_a_mergeable_file_the_game_does_not_ship_cannot_be_merged():
    plan = comp.compose([staged("one", {PALOC: strings(a="x")}), staged("two", {PALOC: strings(a="y")})],
                        read_vanilla=no_game)
    assert plan.blocked and "not a shipped game file" in plan.problems()[0]


def test_dmm_operations_join_per_table_and_keep_an_identical_intent_once():
    intent = {"op": "append", "new": 7}
    plan = comp.compose([
        staged("a", {"x/a.pac": b"A"}, operations=({"file": "storeinfo.pabgb", "intents": [intent]},)),
        staged("b", {"x/b.pac": b"B"}, operations=({"file": "storeinfo.pabgb", "intents": [intent, {"new": 8}]},)),
    ], read_vanilla=no_game)
    assert plan.operations == ({"file": "storeinfo.pabgb", "intents": [intent, {"new": 8}]},)


def test_table_pairs_are_one_group():
    assert comp.file_group("x/iteminfo.pabgh") == ("x/iteminfo.pabgb", "x/iteminfo.pabgh")


def test_project_stock_deduplicates_before_allocation_and_never_renumbers_nested_item_data():
    def writer(owner, shop, item, index=1):
        intent = {"op": "array_append", "key": shop, "field": "stock_data_list",
                  "new": {"raw_d": index, "value": {"raw_q": item, "raw_d": 123}}}
        return staged(owner, {}, operations=({"file": "storeinfo.pabgb", "intents": [intent]},))

    inputs = [writer("a", 3, 10), writer("b", 3, 11), writer("c", 3, 11), writer("d", 4, 12)]
    plan = comp.compose(inputs, read_vanilla=no_game)
    assert not plan.blocked
    lines = plan.operations[0]["intents"]
    assert [(i["key"], i["new"]["raw_d"]) for i in lines] == [(3, 1), (3, 2), (4, 1)]
    assert all(i["new"]["value"]["raw_d"] == 123 for i in lines)
    assert inputs[1].operations[0]["intents"][0]["new"]["raw_d"] == 1
    assert comp.compose(inputs, read_vanilla=no_game) == plan
    unique = [writer("a", 3, 10, 4), writer("b", 3, 11, 2)]
    plan = comp.compose(unique, read_vanilla=no_game)
    assert [i["new"]["raw_d"] for i in plan.operations[0]["intents"]] == [4, 2]
    overflow = [writer("a", 3, 10, 0xFFFFFFFF), writer("b", 3, 11, 0xFFFFFFFF)]
    assert comp.compose(overflow, read_vanilla=no_game).blocked
    assert comp.is_mergeable("x/iteminfo.pabgb") and not comp.is_mergeable("x/a.pac")
    assert comp.decision_target_path("tables/iteminfo.pabgb (+ header)") == "tables/iteminfo.pabgb"
    assert comp.decision_target_path("\\Character\\Model\\A.pac") == "character/model/a.pac"
