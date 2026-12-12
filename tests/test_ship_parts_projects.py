"""`ship_recipe` in `.cdmwproj` projects, the Conflict Inspector and Patch Health (#8a with #6).

Synthetic ship game from `tests/ship_parts_fixtures.py`; projects, mods and the fixture
"DMM" live under `tmp_path`. No real DMM or game is read.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from cdmw.domain.conflicts import dmm_conflict_rules as rules
from cdmw.domain.conflicts import patch_health_rules as health_rules
from cdmw.domain.projects.project_schema import kind_info
from cdmw.domain.ship_parts.recipe import MaterialEdit, PriceEdit, ShipPartClone, ShipPartEdit, ShipRecipe, StatEdit
from cdmw.services import cdmwproj_build as build
from cdmw.services import cdmwproj_service as svc
from cdmw.services import ship_parts_service as service
from tests import ship_parts_fixtures as fx


@pytest.fixture
def game(tmp_path, monkeypatch):
    fx.install_fake_prefabs(monkeypatch)
    return fx.Game(tmp_path / "game")


def _context(game):
    def ships():
        source = game.source()
        return source, service.load_ship_catalog(source)

    return build.BuildContext(read_game=game.files.get, ship_catalog=ships)


def _new(tmp_path, name="Fleet"):
    folder = tmp_path / "projects" / name.lower()
    return folder, svc.create_project(folder, name, draft_root=tmp_path / "drafts")


def _doc(recipe, clones=None):
    document = {"ship_recipe": recipe.to_data()}
    if clones:
        document["clones"] = clones
    return document


def test_ship_recipe_is_a_buildable_declarative_component():
    info = kind_info("ship_recipe")
    assert info.buildable and not info.planned and info.stage == "declarative" and info.owner == "#8a"
    housing = kind_info("housing_recipe")
    assert not housing.buildable and housing.planned


def test_project_recipes_merge_and_a_disagreement_blocks(tmp_path, game):
    folder, project = _new(tmp_path)
    fast = ShipRecipe(overrides=(ShipPartEdit(item_key=fx.SAIL, stats=(StatEdit(0, 1000002, 5000),)),))
    gold = ShipRecipe(overrides=(ShipPartEdit(item_key=fx.SAIL, prices=(PriceEdit(1, 900),)),),
                      clones=(ShipPartClone(donor=fx.CANNON, names={"eng": "Big Gun"}, clone_id="gun"),))
    project, _a = svc.add_document_component(folder, project, "ship_recipe", "Fast sail", _doc(fast))
    project, _b = svc.add_document_component(folder, project, "ship_recipe", "Gold sail", _doc(
        gold, {"gun": {"item_key": 1990500, "gimmicks": {"1012337": 1990501}}}))
    plan = build.plan_build(folder, project, _context(game))
    assert not plan.blocked, plan.problems()
    (output,) = plan.outputs
    assert output.stage == "declarative" and len(output.owners) == 2 and output.title == "Ship parts"
    assert fx.tables_path("iteminfo.dlc_01") in plan.composition.files
    from cdmw.core.iteminfo_row import parse_iteminfo_row
    from cdmw.core.structured_binary_editor import parse_pabgh_table

    body = plan.composition.files[fx.tables_path("iteminfo.dlc_01")]
    header = plan.composition.files[fx.tables_path("iteminfo.dlc_01", header=True)]
    rows = {row.row_id for row, _s, _e in parse_pabgh_table(header, payload=body).row_spans(len(body))}
    assert 1990500 in rows  # the clone keeps the key its component recorded
    sail = next(parse_iteminfo_row(body[s:e]) for row, s, e in parse_pabgh_table(header, payload=body).row_spans(len(body))
                if row.row_id == fx.SAIL)
    assert sail.stat(0, 1000002).value == 5000 and sail.price_list[0].price == 900
    no_game = build.plan_build(folder, project, build.BuildContext())
    assert no_game.blocked and any("Set the game folder" in line for line in no_game.problems())
    slow = ShipRecipe(overrides=(ShipPartEdit(item_key=fx.SAIL, stats=(StatEdit(0, 1000002, 10),)),))
    project, _c = svc.add_document_component(folder, project, "ship_recipe", "Slow sail", _doc(slow))
    blocked = build.plan_build(folder, project, _context(game))
    assert blocked.blocked and any("5000" in line and "10" in line for line in blocked.problems())


def test_a_component_with_a_bad_recipe_is_refused_when_added(tmp_path, game):
    folder, project = _new(tmp_path)
    with pytest.raises(svc.ProjectServiceError, match="not a ship recipe"):
        svc.add_document_component(folder, project, "ship_recipe", "Broken", {"ship_recipe": {"schema": "x"}})


def test_add_to_active_project_copies_replacement_meshes_in(tmp_path, game):
    from cdmw.services.studio_project_components import STUDIO_SHIP_PARTS, add_to_active_project, ship_component

    mesh = tmp_path / "prow.pam"
    mesh.write_bytes(b"PAR my prow")
    recipe = ShipRecipe(overrides=(ShipPartEdit(item_key=fx.PROW, meshes=(
        __import__("cdmw.domain.ship_parts.recipe", fromlist=["MeshSwap"]).MeshSwap(
            fx.PROW_PAM, str(mesh), hashlib.sha256(mesh.read_bytes()).hexdigest()),)),))
    folder, _project = _new(tmp_path)
    result = add_to_active_project(tmp_path / "drafts", "ship_recipe", "My prow", ship_component(recipe),
                                   studio=STUDIO_SHIP_PARTS, project_dir=folder)
    project = svc.open_project(folder)
    component = next(item for item in project.components if item.kind == "ship_recipe")
    stored = component.document["ship_recipe"]["overrides"][0]["meshes"][0]
    assert not Path(stored["source"]).is_absolute() and stored["source"].endswith("prow.pam")
    assert (folder / stored["source"]).read_bytes() == b"PAR my prow"
    assert str(tmp_path) not in json.dumps(component.document)
    plan = build.plan_build(folder, project, _context(game))
    assert not plan.blocked, plan.problems()
    assert plan.composition.files[fx.PROW_PAM] == b"PAR my prow"
    assert result is not None
    with pytest.raises(svc.ProjectServiceError, match="changes nothing"):
        ship_component(ShipRecipe())


def _export(game, tmp_path, recipe, title):
    source = game.source()
    catalog = service.load_ship_catalog(source)
    plan = service.plan_ship_mod(source, catalog, recipe)
    return service.export_ship_mod(plan, source, parent=tmp_path / "DMM" / "mods", title=title)


def _mod(result):
    from cdmw.services.dmm_inventory_service import InventoryMod, ModFile

    manifest = json.loads((result.folder / "manifest.json").read_text(encoding="utf-8"))
    files = {path: ModFile(path, result.folder / "0036" / "0.pamt", 1, 0) for path in result.paths}
    return InventoryMod(result.title, result.title, result.folder, True, 0, files, True, False, manifest)


def test_two_ship_mods_colliding_offer_a_recipe_merge(tmp_path, game):
    from dataclasses import replace

    from cdmw.services.dmm_conflict_service import analyze_semantics, handoffs, scan_conflicts, ship_recipe_merge
    from cdmw.services.dmm_inventory_service import DmmInventory

    first = _export(game, tmp_path, ShipRecipe(overrides=(ShipPartEdit(item_key=fx.SAIL, prices=(PriceEdit(1, 5),)),)),
                    "Cheap Sail")
    second = _export(game, tmp_path, ShipRecipe(overrides=(
        ShipPartEdit(item_key=fx.SAIL, stats=(StatEdit(0, 1000002, 7),)),
        ShipPartEdit(item_key=fx.PROW, materials=(MaterialEdit("_tintColor", "1 1 1", kind="color"),)))),
        "Fast Sail")
    mods = (_mod(first), replace(_mod(second), order=1))
    inventory = DmmInventory(None, None, tmp_path / "DMM" / "mods", mods=mods)
    scan = scan_conflicts(inventory)
    report = analyze_semantics(scan)
    found = [item for item in report.findings if item.kind == "ship_recipe_merge"]
    assert found and set(found[0].mods) == {"Cheap Sail", "Fast Sail"}
    assert fx.tables_path("iteminfo.dlc_01") in {item.path for item in found}
    (offer,) = handoffs(found[0], scan)
    assert offer.label == "Merge the ship-part recipes" and len(offer.targets) == 2
    merged = ship_recipe_merge(scan, ["Cheap Sail", "Fast Sail"])
    assert not merged.conflicts and merged.recipe.override(fx.SAIL).prices[0].price == 5
    assert merged.recipe.override(fx.SAIL).stats[0].value == 7 and merged.recipe.title == "Cheap Sail + Fast Sail"
    assert rules.ship_recipe_handoffs(scan.conflicts, ()) == ()


@pytest.mark.parametrize("edited", [False, True])
def test_patch_health_rebases_a_ship_mod_and_keeps_clone_keys(tmp_path, game, edited):
    from cdmw.services import patch_health_service as health
    from tests.test_dmm_conflict_inspector import fingerprint

    recipe = ShipRecipe(overrides=(ShipPartEdit(item_key=fx.SAIL, prices=(PriceEdit(1, 5),)),),
                        clones=(ShipPartClone(donor=fx.PROW, names={"eng": "Gold Prow"}, clone_id="gold",
                                              edit=ShipPartEdit(materials=(MaterialEdit("_tintColor", "1 0.8 0",
                                                                                        kind="color"),))),))
    result = _export(game, tmp_path, recipe, "Gold Prow")
    folder = result.folder

    def ctx_for(state):
        return health.HealthContext(None, state.files.get, {}, None, _context(state))

    def audited(ctx):
        return health.audit_dmm_mod(_mod(type(result)(folder, result.title, result.paths, True)), ctx)

    verdict = audited(ctx_for(game))
    assert verdict.details["route"] == "ship_parts" and verdict.tier == health_rules.VERIFIED_HEALTHY, verdict.reasons
    # A game patch reshapes the prow's material file the clone was copied from.
    game.files[fx.PROW_PAMI] = game.files[fx.PROW_PAMI].replace(b"object/texture/wood.dds", b"object/texture/oak.dds")
    game.add("object/texture/oak.dds", b"DDS oak")
    ctx = ctx_for(game)
    verdict = audited(ctx)
    assert verdict.rebasable, (verdict.tier, verdict.reasons)
    plan = health.plan_batch_rebase(health.HealthAudit({}, (verdict,)), ctx, [verdict.key])
    (step,) = plan.steps
    copy = "object/00_common/gimmick/ship/cd_gimmick_ship_bowdeco_0001_cdmw1990000.pami"
    assert step.route == "ship_parts" and step.can_apply and (copy, "changed") in step.files, step.reasons
    if edited:
        (folder / "README.txt").write_text("Notes from later", encoding="utf-8")
        before = fingerprint(folder)
    (outcome,) = health.apply_batch_rebase(plan, ctx)
    if edited:
        assert not outcome.ok and "changed since the preview" in outcome.message
        assert fingerprint(folder) == before
        return
    assert outcome.ok and outcome.folder == folder and "keep their keys" in outcome.message
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["clones"]["gold"]["item_key"] == 1990000
    assert manifest["sources"][fx.PROW_PAMI] == hashlib.sha256(game.files[fx.PROW_PAMI]).hexdigest()
    assert audited(ctx).tier == health_rules.VERIFIED_HEALTHY
    # Without the ship parts the step is not written, and the mod is left as it was.
    before = fingerprint(folder)
    game.files[fx.PROW_PAMI] += b" "
    bare = health.HealthContext(None, game.files.get, {}, None, build.BuildContext())
    plan = health.plan_batch_rebase(health.HealthAudit({}, (audited(bare),)), bare, [audited(bare).key])
    (step,) = plan.steps
    assert not step.can_apply and "Set the game folder" in step.reasons[0]
    assert fingerprint(folder) == before


def test_adopted_ship_mod_preserves_its_named_shop_operations_when_shared(tmp_path, game):
    from cdmw.services.dmm_mod_base import OPERATIONS_FILE

    recipe = ShipRecipe(overrides=(ShipPartEdit(item_key=fx.SAIL, prices=(PriceEdit(1, 5),),
                                               shops=("Store_Del_Shipitem_01",)),))
    result = _export(game, tmp_path, recipe, "Blue Sail")
    expected = json.loads(result.operations_file.read_text())["targets"]
    assert expected[0]["intents"]
    folder, project = _new(tmp_path)
    project, _ = svc.adopt_folder(folder, project, "loose_files", "Renamed", result.folder)
    archive = svc.export_archive(folder, tmp_path / "share", read_game=game.files.get)
    imported = svc.import_archive(archive.archive, tmp_path / "copy", read_game=game.files.get)
    for root, doc in ((folder, project), (imported.folder, imported.project)):
        plan = build.plan_build(root, doc, _context(game))
        output = build.execute_build(plan, parent=tmp_path / "out" / root.name)
        operations = json.loads((output.folder / OPERATIONS_FILE).read_text())
        assert operations["targets"] == expected
        assert operations["modinfo"]["requires_dlc"] is True


def test_ship_recipe_build_sets_requires_dlc_on_manifest_modinfo_and_operations(tmp_path, game):
    from cdmw.services.dmm_mod_base import OPERATIONS_FILE

    folder, project = _new(tmp_path)
    recipe = ShipRecipe(
        overrides=(ShipPartEdit(item_key=fx.SAIL, prices=(PriceEdit(1, 777),)),),
        clones=(ShipPartClone(donor=fx.CANNON, names={"eng": "Project Gun"}, clone_id="pgun",
                              edit=ShipPartEdit(shops=("Store_Del_Shipitem_01",))),),
    )
    project, _ = svc.add_document_component(folder, project, "ship_recipe", "Project Ships", _doc(recipe))
    plan = build.plan_build(folder, project, _context(game))
    assert not plan.blocked, plan.problems()
    built = build.execute_build(plan, parent=tmp_path / "mods")
    manifest = json.loads((built.folder / "manifest.json").read_text(encoding="utf-8"))
    modinfo = json.loads((built.folder / "modinfo.json").read_text(encoding="utf-8"))
    ops = json.loads((built.folder / OPERATIONS_FILE).read_text(encoding="utf-8"))
    assert manifest["requires_dlc"] is True
    assert modinfo["requires_dlc"] is True
    assert ops["modinfo"]["requires_dlc"] is True

    # ArchiveGameReader also resolves dlc/*/meta/0.pathc on disk before archive entries.
    dlc_pathc = tmp_path / "disk_game" / "dlc" / "dlc_01" / "meta" / "0.pathc"
    dlc_pathc.parent.mkdir(parents=True)
    dlc_pathc.write_bytes(b"DLC-PATHC")
    reader = build.ArchiveGameReader(tmp_path / "disk_game")
    assert reader("dlc/dlc_01/meta/0.pathc") == b"DLC-PATHC"
