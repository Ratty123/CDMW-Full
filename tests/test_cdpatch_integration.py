"""`#5` + `#6`: recipe components, several mods' recipes merged, Patch Health and rebase.

The unified project build, the Conflict Inspector and Patch Health are not built yet; these
tests hold the `.cdpatch` side of their contract (`cdmw.services.cdpatch_integration`) on
owned base and `.dlc_01` table pairs, through simulated game build bumps.
"""

import json
import os

import pytest

from cdmw.domain.game_tables.cdpatch_schema import parse_recipe
from cdmw.services import cdpatch_integration as hooks
from cdmw.services import cdpatch_service as service
from cdmw.services.game_table_edits import GENERATOR, TableLayer, TableModResult, mod_destination
from tests.compact_item_fixtures import table
from tests.test_game_table_edits import ROOT, layers
from tests.test_static_table_records import inventory_row


class _Entry:
    def __init__(self, path):
        self.path = path


def recipe(recipe_id, rules, **extra):
    return parse_recipe({"format": "cdmw_cdpatch_v1", "id": recipe_id, "title": recipe_id, "rules": rules, **extra})


def bags(factor=2):
    """Every bag below 300 slots gets `factor` times its maximum (a relative query rule)."""

    return recipe("bags", [{"id": "r1", "table": "inventory", "selector": {"kind": "query", "where": [
        {"field": "_maxSlotCount", "op": "lt", "value": 300}]}, "target": "_maxSlotCount",
        "operation": {"op": "multiply", "factor": factor, "max": 600}, "on_vanilla_change": "rebase_if_relative"}])


def quest(value=350, key=3, recipe_id="quest", name="Quest"):
    """Set row `key` (`name`) to `value` maximum slots."""

    return recipe(recipe_id, [{"id": "q1", "table": "inventory",
                               "selector": {"kind": "row", "key": key, "string_key": name},
                               "target": "_maxSlotCount", "operation": {"op": "set", "value": value}}])


def game(base_rows=None, dlc_rows=None):
    """{"inventory": [base, dlc]}: the fixture pair, or other rows for a patched game."""

    base, dlc = layers()
    if base_rows is not None:
        body, header = table(base_rows, width=2)
        base = TableLayer("inventory", header, body)
    if dlc_rows is not None:
        body, header = table(dlc_rows, width=2)
        dlc = TableLayer("inventory.dlc_01", header, body)
    entries = (_Entry(ROOT + "inventory.staticinfoheader"), _Entry(ROOT + "inventory.staticinfobody"))
    return {"inventory": [TableLayer(base.stem, base.header, base.body, entries), dlc]}


BASE = [(1, inventory_row(1, "Money", 20, 240)), (2, inventory_row(2, "Character", 50, 240)),
        (3, inventory_row(3, "Quest", 300, 300))]
DLC = [(2, inventory_row(2, "Character", 60, 240)), (9, inventory_row(9, "DlcHouse", 10, 99))]


@pytest.fixture
def written(monkeypatch):
    """`write_table_edit_mod` without the native accelerator: it writes the folder and the
    root manifest as the real writer does, and records the edits."""

    out = []

    def writer(files, *, parent, title, edits, manifest_extra, stage_hook, **_kwargs):
        folder, replaced = mod_destination(parent, title)
        folder.mkdir(parents=True, exist_ok=True)
        stage_hook(folder)
        manifest = {"title": title, "name": title, "generator": GENERATOR,
                    "table_edits": [{"table": e.table, "key": e.key, "target": e.target, "value": e.value} for e in edits],
                    **manifest_extra}
        (folder / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        out.append({(e.key, e.target): e.value for e in edits})
        return TableModResult(folder, replaced, title, tuple(files))

    monkeypatch.setattr(service, "write_table_edit_mod", writer)
    return out


def fingerprint(folder):
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(folder.rglob("*")) if p.is_file()}


# --------------------------------------------------------------------------- components


def test_a_recipe_component_is_recorded_relative_and_read_back_with_its_digest(tmp_path):
    project = tmp_path / "project"
    (project / "components").mkdir(parents=True)
    service.write_recipe(project / "components" / "bags.cdpatch", bags())

    component = hooks.describe_component(project, project / "components" / "bags.cdpatch")
    document = component.document()

    assert document == {"experimental_scalars": False, "kind": "patch_recipe", "path": "components/bags.cdpatch",
                        "recipe_id": "bags", "sha256": component.sha256, "tables": ["inventory"], "title": "bags"}
    loaded = hooks.load_component(project, document)
    assert loaded.recipe == bags() and not loaded.changed
    service.write_recipe(project / "components" / "bags.cdpatch", bags(3))
    assert hooks.load_component(project, document).changed


@pytest.mark.parametrize("path", ["../bags.cdpatch", "C:/bags.cdpatch", "/bags.cdpatch", "components\\bags.cdpatch",
                                  "components//bags.cdpatch", "./bags.cdpatch", "components/bags.json", ""])
def test_a_component_path_outside_the_project_or_not_a_recipe_is_refused(tmp_path, path):
    (tmp_path / "components").mkdir()
    service.write_recipe(tmp_path / "components" / "bags.cdpatch", bags())

    with pytest.raises(service.CdpatchServiceError):
        hooks.load_component(tmp_path, {"kind": "patch_recipe", "path": path})


def test_a_component_reached_through_a_link_is_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    service.write_recipe(outside / "bags.cdpatch", bags())
    project = tmp_path / "project"
    project.mkdir()
    try:
        os.symlink(outside, project / "linked", target_is_directory=True)
    except OSError:
        pytest.skip("this account cannot make symbolic links")

    with pytest.raises(service.CdpatchServiceError, match="link"):
        hooks.load_component(project, {"kind": "patch_recipe", "path": "linked/bags.cdpatch"})
    with pytest.raises(service.CdpatchServiceError, match="not inside the project"):
        hooks.describe_component(project, outside / "bags.cdpatch")


def test_project_components_merge_disjoint_values_and_name_both_paths_on_a_conflict(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    service.write_recipe(project / "bags.cdpatch", bags())
    service.write_recipe(project / "money.cdpatch", quest(250, key=1, recipe_id="money", name="Money"))
    service.write_recipe(project / "quest.cdpatch", quest())
    loaded = {name: hooks.load_component(project, hooks.describe_component(project, project / name).document())
              for name in ("bags.cdpatch", "money.cdpatch", "quest.cdpatch")}

    disjoint = hooks.build_components([loaded["bags.cdpatch"], loaded["quest.cdpatch"]], game())
    assert not disjoint.blocked and {(e.key, e.value) for e in disjoint.build.edits} == {(1, 480), (2, 480), (3, 350)}

    clash = hooks.build_components([loaded["bags.cdpatch"], loaded["money.cdpatch"]], game())
    assert clash.blocked and len(clash.conflicts) == 1
    (problem,) = clash.problems()
    assert "inventory row 1 (Money) _maxSlotCount" in problem and "bags.cdpatch makes it 480" in problem
    assert "money.cdpatch makes it 250" in problem
    settled = hooks.build_components([loaded["bags.cdpatch"], loaded["money.cdpatch"]], game(),
                                     priority=["money.cdpatch", "bags.cdpatch"])
    assert not settled.blocked and {(e.key, e.value) for e in settled.build.edits} == {(1, 480), (2, 480)}


# --------------------------------------------------------------------------- several installed mods


def install(mods, name, recipes, *, generator=GENERATOR):
    folder = mods / name
    folder.mkdir(parents=True)
    manifest = {"title": name, "generator": generator,
                "cdpatch_recipes": [json.loads(service.dumps_recipe(r)) for r in recipes]}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder


def test_two_mods_whose_recipes_share_an_id_merge_under_their_own_names(tmp_path):
    a = install(tmp_path, "Bags A", [quest(350, recipe_id="bags")])
    b = install(tmp_path, "Bags B", [quest(360, recipe_id="bags")], generator="Another tool")
    before = {a: fingerprint(a), b: fingerprint(b)}
    mods = [hooks.read_installed_mod(a), hooks.read_installed_mod(b)]

    blocked = hooks.merge_installed(mods, game())
    assert blocked.blocked and blocked.conflicts[0].owners == ("Bags A", "Bags B")
    assert blocked.conflicts[0].values == (350, 360) and blocked.conflicts[0].kind == "set_conflict"
    assert sorted(blocked.combined.recipe_ids.values()) == ["bags", "bags"]
    later_wins = hooks.merge_installed(mods, game(), follow_load_order=True)
    assert not later_wins.blocked and [(e.key, e.value) for e in later_wins.build.edits] == [(3, 360)]
    # Merging only reads the mods: no file, id or byte of theirs changes.
    assert {a: fingerprint(a), b: fingerprint(b)} == before
    assert [r.id for r in hooks.read_installed_mod(b).recipes] == ["bags"]


def test_the_same_recipe_in_two_mods_is_used_once(tmp_path):
    mods = [hooks.read_installed_mod(install(tmp_path, name, [bags()])) for name in ("One", "Two")]

    merged = hooks.merge_installed(mods, game())

    assert not merged.blocked and merged.combined.kept_once == (("Two", "bags", "One"),)
    assert {(e.key, e.value) for e in merged.build.edits} == {(1, 480), (2, 480)}


def test_mods_without_recipes_take_no_part(tmp_path):
    plain = tmp_path / "Plain"
    plain.mkdir()
    (plain / "manifest.json").write_text(json.dumps({"title": "Plain"}), encoding="utf-8")

    mod = hooks.read_installed_mod(plain)

    assert mod.recipes == () and hooks.audit_mod(mod, game()) is None
    with pytest.raises(service.CdpatchServiceError, match="carries recipes"):
        hooks.merge_installed([mod], game())


# --------------------------------------------------------------------------- Patch Health through build bumps


def test_write_dmm_mod_pins_the_recipes_and_records_the_tables_it_read(tmp_path, written):
    export = service.export_dmm_mod([bags(), quest()], game(), parent=tmp_path, title="Bags")

    mod = hooks.read_installed_mod(export.result.folder)
    assert mod.owned and [r.rules[0].expected_before for r in mod.recipes] == [{1: 240, 2: 240}, 300]
    copies = mod.build_record["tables"]["inventory"]
    assert [copy["stem"] for copy in copies] == ["inventory", "inventory.dlc_01"]
    assert all(len(copy["body_sha256"]) == 64 for copy in copies)


def test_patch_health_tiers_through_simulated_build_bumps(tmp_path, written):
    folder = service.export_dmm_mod([bags(), quest()], game(), parent=tmp_path, title="Bags").result.folder
    mod = hooks.read_installed_mod(folder)

    same = hooks.audit_mod(mod, game())
    assert same.tier == hooks.VERIFIED_HEALTHY and same.label == "Verified Healthy" and not same.tables_changed

    # A patch raises Money's maximum: the relative rule rebases; the mod's copy is stale.
    bumped = game(base_rows=[(1, inventory_row(1, "Money", 20, 250)), *BASE[1:]])
    health = hooks.audit_mod(mod, bumped)
    assert health.tier == hooks.AUTO_REBASABLE and health.rebasable and health.tables_changed == ("inventory",)
    assert [recipe.tier for recipe in health.recipes] == [hooks.AUTO_REBASABLE, hooks.VERIFIED_HEALTHY]
    plan = hooks.plan_rebase(mod, bumped)
    assert plan.can_apply and plan.repinned == (("bags", "r1", {1: 240, 2: 240}, {1: 250, 2: 240}),)
    rebuilt = hooks.apply_rebase(plan, bumped, parent=tmp_path)
    assert rebuilt.result.folder == folder and rebuilt.result.replaced
    assert written[-1] == {(1, "_maxSlotCount"): 500, (2, "_maxSlotCount"): 480, (3, "_maxSlotCount"): 350}
    assert hooks.audit_mod(hooks.read_installed_mod(folder), bumped).tier == hooks.VERIFIED_HEALTHY

    # A patch changes the value a Set rule replaces: that needs a person to look.
    moved_quest = game(base_rows=[*BASE[:2], (3, inventory_row(3, "Quest", 300, 320))])
    stale = hooks.audit_mod(mod, moved_quest)
    assert stale.tier == hooks.STALE_REVIEW_NEEDED and not stale.rebasable
    assert not hooks.plan_rebase(mod, moved_quest).can_apply
    with pytest.raises(service.CdpatchServiceError, match="review it first"):
        hooks.apply_rebase(hooks.plan_rebase(mod, moved_quest), moved_quest, parent=tmp_path)


def test_a_moved_row_and_a_new_dlc_override_rebase_onto_the_copy_the_game_reads(tmp_path, written):
    folder = service.export_dmm_mod([bags(), quest()], game(), parent=tmp_path, title="Bags").result.folder
    mod = hooks.read_installed_mod(folder)

    # The patch moves Quest to key 4 and gives Money a DLC copy with more starting slots.
    patched = game(base_rows=[*BASE[:2], (4, inventory_row(4, "Quest", 300, 300))],
                   dlc_rows=[(1, inventory_row(1, "Money", 25, 200)), *DLC])
    health = hooks.audit_mod(mod, patched)
    assert health.tier == hooks.AUTO_REBASABLE
    quest_rule = health.recipes[1].rules[0]
    assert quest_rule.tier == hooks.AUTO_REBASABLE and "moved to key 4" in quest_rule.messages[0]
    plan = hooks.plan_rebase(mod, patched)
    assert plan.results[1].recipe.rules[0].selector.key == 4
    hooks.apply_rebase(plan, patched, parent=tmp_path)
    # Money's edit starts from the DLC copy the game reads (200 -> 400), carried into the base copy.
    assert written[-1] == {(1, "_maxSlotCount"): 400, (2, "_maxSlotCount"): 480, (4, "_maxSlotCount"): 350}
    assert hooks.audit_mod(hooks.read_installed_mod(folder), patched).tier == hooks.VERIFIED_HEALTHY


def test_a_table_the_patch_made_unreadable_is_incompatible_and_never_rebuilt(tmp_path, written):
    folder = service.export_dmm_mod([bags()], game(), parent=tmp_path, title="Bags").result.folder
    mod = hooks.read_installed_mod(folder)
    broken = game(dlc_rows=[(2, inventory_row(2, "Character", 60, 240) + bytes(8)), DLC[1]])

    health = hooks.audit_mod(mod, broken)

    assert health.tier == hooks.INCOMPATIBLE and "could not be read" in health.recipes[0].rules[0].messages[0]
    plan = hooks.plan_rebase(mod, broken)
    assert not plan.can_apply
    with pytest.raises(service.CdpatchServiceError):
        hooks.apply_rebase(plan, broken, parent=tmp_path)
    assert len(written) == 1


def test_a_mod_cdmw_did_not_write_is_only_read_and_rebuilds_into_a_new_mod(tmp_path, written):
    exported = service.export_dmm_mod([bags()], game(), parent=tmp_path / "built", title="Bags").result.folder
    manifest = json.loads((exported / "manifest.json").read_text(encoding="utf-8"))
    foreign = tmp_path / "mods" / "Their bags"
    foreign.mkdir(parents=True)
    (foreign / "manifest.json").write_text(json.dumps({**manifest, "title": "Their bags", "generator": "Nexus tool"}),
                                           encoding="utf-8")
    before = fingerprint(foreign)
    mod = hooks.read_installed_mod(foreign)
    bumped = game(base_rows=[(1, inventory_row(1, "Money", 20, 250)), *BASE[1:]])

    same, after_patch = hooks.audit_mod(mod, game()), hooks.audit_mod(mod, bumped)

    assert same.tier == after_patch.tier == hooks.UNVERIFIED_THIRD_PARTY and not after_patch.rebasable
    assert after_patch.recipes[0].tier == hooks.AUTO_REBASABLE and "Auto-Rebasable" in after_patch.reasons[-1]
    plan = hooks.plan_rebase(mod, bumped)
    with pytest.raises(service.CdpatchServiceError, match="name the new mod"):
        hooks.apply_rebase(plan, bumped, parent=foreign.parent)
    with pytest.raises(service.CdpatchServiceError):
        hooks.apply_rebase(plan, bumped, parent=foreign.parent, title="Their bags")
    copy = hooks.apply_rebase(plan, bumped, parent=foreign.parent, title="Their bags rebuilt")
    assert copy.result.folder.name == "Their bags rebuilt" and not copy.result.replaced
    assert fingerprint(foreign) == before


def test_tiers_name_every_compiled_health():
    assert [hooks.tier_of(h) for h in ("verified_healthy", "auto_rebasable", "needs_review", "incompatible")] == [
        hooks.VERIFIED_HEALTHY, hooks.AUTO_REBASABLE, hooks.STALE_REVIEW_NEEDED, hooks.INCOMPATIBLE]
    assert set(hooks.TIER_LABELS) == set(hooks.TIERS)
    with pytest.raises(service.CdpatchServiceError):
        hooks.tier_of("fine")


def test_a_pinned_wildcard_rule_survives_the_manifest_and_reads_healthy(tmp_path, written):
    """The Loot Scaling starter pins a list of chances per row; it must read back as pinned."""

    from tests.test_cdpatch_compiler import dropset

    def drops(boss_chances):
        body, header = table([(1024, dropset(1024, "DropSet_Boss_Example", boss_chances)),
                              (2048, dropset(2048, "DropSet_Other", [100]))], width=4)
        entries = (_Entry(ROOT + "dropsetinfo.staticinfoheader"), _Entry(ROOT + "dropsetinfo.staticinfobody"))
        return {"dropsetinfo": [TableLayer("dropsetinfo", header, body, entries)]}

    loot = recipe("loot", [{"id": "l1", "table": "dropsetinfo", "selector": {"kind": "query", "where": [
        {"field": ["DropInfoData", "*", "_percent"], "op": "lt", "value": 1000000}]},
        "target": ["DropInfoData", "*", "_percent"], "operation": {"op": "multiply", "factor": 2, "max": 1000000},
        "on_vanilla_change": "rebase_if_relative"}])
    folder = service.export_dmm_mod([loot], drops([500000, 1000000, 250000]), parent=tmp_path,
                                    title="Loot").result.folder
    mod = hooks.read_installed_mod(folder)

    assert not mod.error and mod.recipes[0].rules[0].expected_before == {1024: (500000, 1000000, 250000),
                                                                         2048: (100,)}
    health = hooks.audit_mod(mod, drops([500000, 1000000, 250000]))
    assert health.tier == hooks.VERIFIED_HEALTHY, health
    moved = hooks.audit_mod(mod, drops([400000, 1000000, 250000]))
    assert moved.tier == hooks.AUTO_REBASABLE and moved.recipes[0].tier == hooks.AUTO_REBASABLE


def test_a_rebase_merges_the_recipes_as_the_mod_was_built(tmp_path, written):
    """Two recipes that meet on Money: the mod was built with Money's Set winning."""

    money = quest(250, key=1, recipe_id="money", name="Money")
    folder = service.export_dmm_mod([bags(), money], game(), parent=tmp_path, title="Bags",
                                    priority=["bags", "money"]).result.folder
    mod = hooks.read_installed_mod(folder)
    assert mod.build_record["settings"] == {"stack_relative": False, "priority": ["bags", "money"]}
    assert written[-1] == {(1, "_maxSlotCount"): 250, (2, "_maxSlotCount"): 480}

    # The DLC raises Character's maximum: only the relative rule moves.
    bumped = game(dlc_rows=[(2, inventory_row(2, "Character", 60, 260)), DLC[1]])
    health = hooks.audit_mod(mod, bumped)
    assert health.tier == hooks.AUTO_REBASABLE, health.reasons
    plan = hooks.plan_rebase(mod, bumped)
    assert plan.can_apply and plan.priority == ("bags", "money")
    hooks.apply_rebase(plan, bumped, parent=tmp_path)
    assert written[-1] == {(1, "_maxSlotCount"): 250, (2, "_maxSlotCount"): 520}

    # A mod that does not record how its recipes were merged cannot be rebuilt as if they did not meet.
    record = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    del record["cdpatch_build"]["settings"]
    (folder / "manifest.json").write_text(json.dumps(record), encoding="utf-8")
    unsettled = hooks.read_installed_mod(folder)
    assert hooks.audit_mod(unsettled, bumped).tier == hooks.STALE_REVIEW_NEEDED
    assert not hooks.plan_rebase(unsettled, bumped).can_apply


def test_mods_that_share_a_title_keep_their_own_names_in_a_conflict(tmp_path):
    mods = []
    for folder, value in (("Bags A", 350), ("Bags B", 360)):
        path = install(tmp_path, folder, [quest(value, recipe_id="bags")])
        manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        (path / "manifest.json").write_text(json.dumps({**manifest, "title": "Bags"}), encoding="utf-8")
        mods.append(hooks.read_installed_mod(path))

    merged = hooks.merge_installed(mods, game())

    assert [mod.name for mod in mods] == ["Bags", "Bags"]
    assert merged.conflicts[0].owners == ("Bags A", "Bags B")
    assert [(e.key, e.value) for e in hooks.merge_installed(mods, game(), follow_load_order=True).build.edits] == [
        (3, 360)]


def test_a_component_reached_through_a_junction_is_refused(tmp_path):
    _winapi = pytest.importorskip("_winapi")
    outside = tmp_path / "outside"
    outside.mkdir()
    service.write_recipe(outside / "bags.cdpatch", bags())
    project = tmp_path / "project"
    project.mkdir()
    _winapi.CreateJunction(str(outside), str(project / "linked"))

    with pytest.raises(service.CdpatchServiceError, match="link"):
        hooks.load_component(project, {"kind": "patch_recipe", "path": "linked/bags.cdpatch"})


def test_write_dmm_mod_stamps_the_game_build_it_was_built_for(tmp_path, written):
    root = tmp_path / "game"
    (root / "meta").mkdir(parents=True)
    (root / "meta" / "0.paver").write_text("1.0.0.3732", encoding="utf-8")

    folder = service.export_dmm_mod([bags()], game(), parent=tmp_path, title="Bags", game_root=root).result.folder

    mod = hooks.read_installed_mod(folder)
    assert mod.recipes[0].authored_game_build == "1.0.0.3732" and mod.build_record["game_build"] == "1.0.0.3732"
    stamped = recipe("stamped", [json.loads(service.dumps_recipe(bags()))["rules"][0]], authored_game_build="1.0.0.3663")
    again = service.export_dmm_mod([stamped], game(), parent=tmp_path, title="Kept", game_root=root).result.folder
    assert hooks.read_installed_mod(again).recipes[0].authored_game_build == "1.0.0.3663"


def test_a_recipe_two_mods_share_ranks_with_the_later_one():
    shared, other = quest(350), quest(200, recipe_id="other")
    owned = [hooks.OwnedRecipe("first", shared), hooks.OwnedRecipe("middle", other), hooks.OwnedRecipe("last", shared)]

    built = hooks.build_combined(owned, game(), priority_owners=["first", "middle", "last"])

    assert not built.blocked and [(e.key, e.value) for e in built.build.edits] == [(3, 350)]


def experimental_only_target() -> str:
    def editable(experimental):
        view = service.table_view("inventory", game()["inventory"], experimental=experimental)
        return {value.target for value in view.rows[0].values if value.rule is not None}

    return sorted(editable(True) - editable(False), key=str)[0]


def test_an_experimental_recipe_does_not_change_what_a_normal_one_may_do():
    # A Set on a value only the experimental rules open: refused alone, so refused together.
    rule = {"id": "r1", "table": "inventory", "selector": {"kind": "row", "key": 1}, "target": "_defaultSlotCount",
            "operation": {"op": "set", "value": 30}}
    normal = recipe("normal", [{**rule, "target": experimental_only_target()}])
    alone = service.build_cdpatch([normal], game())
    together = service.build_cdpatch([normal, recipe("trial", [rule], experimental_scalars=True)], game())

    assert not alone.compiled[0].ok
    assert together.compiled[0].errors() == alone.compiled[0].errors() and together.compiled[1].ok
