"""Patch Health and the Review-First Batch Rebase through simulated game updates (plan #6 M3).

A fixture game (loose shipped files, `meta/0.paver`, `bin64/CrimsonDesert.exe`) and a
fixture DMM loadout hold: a `.cdmwproj` project built into a unified mod, a CDMW mod
with a recorded baseline, a third-party mod, and a `.cdpatch` recipe mod. The game is
then "patched" (a new build, changed shipped files) and every tier is checked. Nothing
here reads the installed game or `C:\\DMM`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cdmw.core.mod_compatibility import compatibility_from_payloads, game_identity, write_compatibility
from cdmw.core.paloc_format import parse_paloc
from cdmw.domain.conflicts import patch_health_rules as rules
from cdmw.services import cdmwproj_build as build
from cdmw.services import cdmwproj_service as svc
from cdmw.services import patch_health_service as health
from cdmw.services.dmm_inventory_service import read_dmm_inventory
from tests.test_dmm_conflict_inspector import PALOC, Loadout, fingerprint, strings, write

CSS = "ui/xml/hud.css"
PAC = "character/model/armour_a.pac"
GENERATOR = "Crimson Desert Mod Workbench"


def context(game: Path) -> health.HealthContext:
    reader = build.LooseGameReader(game)
    exe = game / "bin64" / "CrimsonDesert.exe"
    return health.HealthContext(game, reader, game_identity(game), None, build.BuildContext(game, reader), (),
                                exe.stat().st_mtime)


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.loadout = Loadout(tmp_path)
        self.game = self.loadout.game
        write(self.game, {CSS: b".hp { color: red; }\n.mp { color: blue; }\n", PAC: b"VANILLA-PAC",
                          PALOC: strings(a="Apple", b="Bread")})
        # A project: a UI edit (declarative) and an armour (a files-stage binary).
        self.project_dir = tmp_path / "projects" / "outfit"
        project = svc.create_project(self.project_dir, "Outfit", draft_root=tmp_path / "drafts")
        from cdmw.domain.ui_hud.css_delta import CssEdit
        from cdmw.domain.ui_hud.recipe import HudRecipe

        recipe = HudRecipe(css=(CssEdit(CSS, (".hp",), "color", "green"),)).to_data()
        project, _hud = svc.add_document_component(self.project_dir, project, "ui_hud_edit", "Green HP",
                                                   {"ui_hud_edits": recipe})
        armour = tmp_path / "armour"
        write(armour, {PAC: b"MY-ARMOUR"})
        project, _armour = svc.adopt_folder(self.project_dir, project, "loose_files", "Armour", armour)
        self.output = tmp_path / "built"
        plan = build.plan_build(self.project_dir, project, build.BuildContext(self.game, build.LooseGameReader(self.game)))
        assert not plan.blocked, plan.problems()
        build.execute_build(plan, parent=self.output)
        # A CDMW mod with a recorded baseline, and a third-party mod.
        self.cdmw_mod = self.loadout.mod("CDMW Strings", {PALOC: strings(a="Green apple", b="Bread")},
                                         manifest={"title": "CDMW Strings", "generator": GENERATOR})
        write_compatibility(self.cdmw_mod, compatibility_from_payloads(
            {PALOC: strings(a="Green apple", b="Bread")}, {PALOC: strings(a="Apple", b="Bread")},
            target_game=game_identity(self.game)))
        self.third = self.loadout.mod("Their Strings", {PALOC: strings(a="Apple", b="Brioche")})
        self.loadout.save()

    def audit(self):
        ctx = context(self.game)
        inventory = read_dmm_inventory(self.game, dmm_folder=str(self.loadout.dmm))
        return ctx, health.audit_loadout(ctx, inventory=inventory, project_dirs=[self.project_dir])

    def tiers(self, audit) -> dict[str, str]:
        return {item.name: item.tier for item in audit.verdicts}

    def patch(self, *, paloc=None, css=None, pac=None) -> None:
        write(self.game, {"meta/0.paver": b"\x01\x00\x06\x00\x00\x00\x00\x00\x00\x00",
                          "bin64/CrimsonDesert.exe": b"MZ" + b"\x01" * 70})
        if paloc is not None:
            write(self.game, {PALOC: paloc})
        if css is not None:
            write(self.game, {CSS: css})
        if pac is not None:
            write(self.game, {PAC: pac})


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_the_tiers_are_the_ones_the_phase_one_contracts_report():
    from cdmw.services import cdpatch_integration

    assert rules.TIERS == cdpatch_integration.TIERS and rules.TIER_LABELS == cdpatch_integration.TIER_LABELS


def test_an_unchanged_game_is_verified_healthy_except_the_third_party_mod(world):
    _ctx, audit = world.audit()
    assert world.tiers(audit) == {"Outfit": rules.VERIFIED_HEALTHY, "CDMW Strings": rules.VERIFIED_HEALTHY,
                                  "Their Strings": rules.UNVERIFIED_THIRD_PARTY}
    third = audit.verdict("mod:Their Strings")
    assert not third.rebasable and third.subject_kind == rules.SUBJECT_THIRD_PARTY


def test_a_build_bump_with_rebuildable_changes_is_auto_rebasable(world):
    world.patch(paloc=strings(a="Apple", b="Bread", c="Cake"), css=b".hp { color: red; }\n.mp { color: navy; }\n")
    _ctx, audit = world.audit()
    tiers = world.tiers(audit)
    assert tiers["Outfit"] == rules.AUTO_REBASABLE, audit.verdict(next(v.key for v in audit.verdicts
                                                                       if v.name == "Outfit")).reasons
    assert tiers["CDMW Strings"] == rules.AUTO_REBASABLE
    assert tiers["Their Strings"] == rules.UNVERIFIED_THIRD_PARTY
    third = audit.verdict("mod:Their Strings")
    assert any("Heuristic" in line and "mount" in line for line in third.heuristics)


def test_a_binary_the_game_changed_underneath_needs_review(world):
    world.patch(pac=b"PATCHED-VANILLA-PAC")
    _ctx, audit = world.audit()
    outfit = next(item for item in audit.verdicts if item.name == "Outfit")
    assert outfit.tier == rules.STALE_REVIEW_NEEDED and any(PAC in line for line in outfit.reasons)


def test_a_record_the_patch_also_changed_needs_review(world):
    world.patch(paloc=strings(a="Red apple", b="Bread"))
    _ctx, audit = world.audit()
    assert world.tiers(audit)["CDMW Strings"] == rules.STALE_REVIEW_NEEDED


def test_a_file_that_no_longer_parses_is_incompatible(world):
    world.patch()
    world.cdmw_mod.joinpath(*PALOC.split("/")).write_bytes(b"not a paloc")
    _ctx, audit = world.audit()
    assert world.tiers(audit)["CDMW Strings"] == rules.INCOMPATIBLE


def test_a_third_party_mod_is_never_verified_healthy(world, tmp_path):
    # Even one that matches the game byte for byte, and even with a CDMW-looking baseline filed for it.
    write(world.third, {PALOC: strings(a="Apple", b="Bread")})
    write_compatibility(world.third, compatibility_from_payloads(
        {PALOC: strings(a="Apple", b="Bread")}, {PALOC: strings(a="Apple", b="Bread")},
        target_game=game_identity(world.game)))
    for patch in (False, True):
        if patch:
            world.patch()
        _ctx, audit = world.audit()
        assert world.tiers(audit)["Their Strings"] == rules.UNVERIFIED_THIRD_PARTY


def test_the_review_first_rebase_previews_skips_third_party_and_rebuilds_only_cdmw_work(world):
    world.patch(paloc=strings(a="Apple", b="Bread", c="Cake"), css=b".hp { color: red; }\n.mp { color: navy; }\n")
    ctx, audit = world.audit()
    third_before = fingerprint(world.third)
    selected = [item.key for item in audit.verdicts]
    plan = health.plan_batch_rebase(audit, ctx, selected)
    assert {name for name, _why in plan.skipped} == {"Their Strings"}
    assert all("only read" in why for name, why in plan.skipped)
    routes = {step.name: step.route for step in plan.steps}
    assert routes == {"Outfit": "project", "CDMW Strings": "baseline"}
    strings_step = next(step for step in plan.steps if step.name == "CDMW Strings")
    assert (PALOC, "changed") in strings_step.files and strings_step.can_apply
    assert fingerprint(world.cdmw_mod) and world.cdmw_mod.joinpath(*PALOC.split("/")).read_bytes() == strings(
        a="Green apple", b="Bread"), "the preview wrote nothing"

    outcomes = health.apply_batch_rebase(plan, ctx)
    assert all(item.ok for item in outcomes), [item.message for item in outcomes]
    assert fingerprint(world.third) == third_before, "the third-party mod's bytes and times are untouched"
    rebased = {entry.key: entry.text for entry in parse_paloc(world.cdmw_mod.joinpath(*PALOC.split("/")).read_bytes()).entries}
    assert rebased == {"a": "Green apple", "b": "Bread", "c": "Cake"}
    manifest = json.loads((world.cdmw_mod / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generator"] == GENERATOR and manifest["structure"] == "loose"
    built_css = (world.output / "Outfit").joinpath(*CSS.split("/")).read_text()
    assert "navy" in built_css and "green" in built_css
    _ctx, again = world.audit()
    tiers = world.tiers(again)
    assert tiers["Outfit"] == rules.VERIFIED_HEALTHY and tiers["CDMW Strings"] == rules.VERIFIED_HEALTHY
    assert tiers["Their Strings"] == rules.UNVERIFIED_THIRD_PARTY


def test_a_rebase_refuses_when_the_game_changed_after_the_preview(world):
    world.patch(paloc=strings(a="Apple", b="Bread", c="Cake"))
    ctx, audit = world.audit()
    plan = health.plan_batch_rebase(audit, ctx, ["mod:CDMW Strings"])
    write(world.game, {"bin64/CrimsonDesert.exe": b"MZ" + b"\x02" * 80})
    with pytest.raises(ValueError, match="Preview the rebase again"):
        health.apply_batch_rebase(plan, ctx)


@pytest.mark.parametrize("change", ["edit", "add", "remove", "metadata"])
def test_a_stale_mod_preview_leaves_later_edits_alone_and_other_rebases_continue(world, change):
    import os

    world.patch(paloc=strings(a="Apple", b="Bread", c="Cake"), css=b".hp { color: red; }\n.mp { color: navy; }\n")
    ctx, audit = world.audit()
    plan = health.plan_batch_rebase(audit, ctx, [v.key for v in audit.verdicts if v.rebasable])
    path = world.cdmw_mod / PALOC
    if change == "edit":
        stamp = path.stat()
        path.write_bytes(strings(a="Fresh apple", b="Bread"))
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))  # equal size and mtime
    elif change == "add":
        write(world.cdmw_mod, {PAC: b"another edit"})
    elif change == "remove":
        path.unlink()
    else:
        manifest = world.cdmw_mod / "manifest.json"
        manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "author": "Alex"}))
    before = fingerprint(world.cdmw_mod)
    outcomes = {o.name: o for o in health.apply_batch_rebase(plan, ctx)}
    assert outcomes["Outfit"].ok
    assert not outcomes["CDMW Strings"].ok and "preview" in outcomes["CDMW Strings"].message
    assert fingerprint(world.cdmw_mod) == before


@pytest.mark.parametrize("edited", ["project", "mod"])
def test_rebase_preserves_edits_to_either_the_project_or_its_output_since_preview(world, edited):
    world.patch(css=b".hp { color: red; }\n.mp { color: navy; }\n")
    ctx, audit = world.audit()
    key = next(v.key for v in audit.verdicts if v.name == "Outfit")
    plan = health.plan_batch_rebase(audit, ctx, [key])
    if edited == "project":
        source = world.tmp / "extra"
        write(source, {"ui/xml/extra.css": b"new"})
        svc.adopt_folder(world.project_dir, svc.open_project(world.project_dir), "loose_files", "Extra", source)
    else:
        write(world.output / "Outfit", {PAC: b"new armour"})
    before = fingerprint(world.project_dir, world.output)
    outcome, = health.apply_batch_rebase(plan, ctx)
    assert not outcome.ok and "changed" in outcome.message
    assert fingerprint(world.project_dir, world.output) == before


def test_rebase_preview_includes_removed_project_files_and_registrations(world):
    from cdmw.domain.projects.project_schema import set_enabled
    from cdmw.services.dmm_mod_base import OPERATIONS_FILE

    folder = world.project_dir
    svc.save_project(folder, set_enabled(svc.open_project(folder), "armour", False))
    output = world.output / "Outfit"
    write(output, {OPERATIONS_FILE: b'{"format": 3, "targets": []}'})
    world.patch(css=b".hp { color: red; }\n.mp { color: navy; }\n")
    ctx, audit = world.audit()
    key = next(v.key for v in audit.verdicts if v.name == "Outfit")
    plan = health.plan_batch_rebase(audit, ctx, [key])
    assert set(plan.steps[0].files) == {(CSS, "changed"), (PAC, "removed"), (OPERATIONS_FILE, "removed")}
    outcome, = health.apply_batch_rebase(plan, ctx)
    assert outcome.ok and not (output / PAC).exists() and not (output / OPERATIONS_FILE).exists()


def test_preview_with_deferred_packages_directs_user_to_a_real_build(world):
    item = world.tmp / "Extra.cdmw"
    item.write_bytes(b"not read by a preview")
    folder = world.project_dir
    svc.adopt_file(folder, svc.open_project(folder), "item_package", "Extra", item)
    world.patch(css=b".hp { color: red; }\n.mp { color: navy; }\n")
    ctx = context(world.game)
    ctx.build_context.item_packages_deferred = True
    before = fingerprint(folder, world.output)
    audit = health.audit_loadout(ctx, project_dirs=[folder])
    plan = health.plan_batch_rebase(audit, ctx, [audit.verdicts[0].key])
    step, = plan.steps
    assert not step.can_apply and "Build Unified Mod" in " ".join(step.reasons)
    outcome, = health.apply_batch_rebase(plan, ctx)
    assert not outcome.ok and fingerprint(folder, world.output) == before


def test_rebase_accepts_the_audio_revision_computed_from_the_previewed_project(world):
    from tests.test_audio_edit_component import TWO, component_from_document, sha256, sound, two_bank, volume_component

    folder = world.project_dir
    doc = volume_component().document()
    project, audio = svc.add_document_component(folder, svc.open_project(folder), "audio_edit", "Quieter", doc)
    write(world.game, {TWO: two_bank()})
    build.execute_build(build.plan_build(folder, project, context(world.game).build_context), parent=world.output)
    changed = two_bank(extra=[sound(103, 9003, 10)])
    write(world.game, {TWO: changed})
    world.patch()
    ctx, audit = world.audit()
    key = next(v.key for v in audit.verdicts if v.name == "Outfit")
    plan = health.plan_batch_rebase(audit, ctx, [key])
    assert svc.open_project(folder).component(audio.id).document == doc
    outcome, = health.apply_batch_rebase(plan, ctx)
    assert outcome.ok, outcome.message
    updated = svc.open_project(folder).component(audio.id).document
    assert component_from_document(updated).banks[0].base_sha256 == sha256(changed)


def test_a_recipe_mod_takes_the_cdpatch_contracts_verdict(world, tmp_path):
    from cdmw.services import cdpatch_integration as hooks
    from cdmw.services.dmm_inventory_service import InventoryMod
    from tests.test_cdpatch_integration import bags, game as tables, install

    folder = install(tmp_path / "recipes", "Bags", [bags()])
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    mod = InventoryMod("Bags", "Bags", folder, True, 0, {}, True, False, manifest)
    ctx = context(world.game)
    ctx.table_layers = lambda _names: tables()
    verdict = health.audit_dmm_mod(mod, ctx)
    expected = hooks.audit_mod(hooks.read_installed_mod(folder), tables())
    assert verdict.tier == expected.tier and verdict.details["route"] == "cdpatch"


@pytest.mark.parametrize("changed", [False, True])
def test_a_project_with_a_recipe_is_healthy_right_after_a_build(tmp_path, changed):
    from cdmw.services import cdpatch_service
    from cdmw.services.game_table_edits import composed_files
    from tests.test_cdpatch_integration import game as tables, quest

    game = Loadout(tmp_path).game
    layers = tables()
    (base, *_dlc) = layers["inventory"]
    shipped = {path.lower(): bytes(data) for path, (_entry, data) in composed_files(base).items()}
    folder = tmp_path / "projects" / "bags"
    project = svc.create_project(folder, "Bags", draft_root=tmp_path / "drafts")
    cdpatch_service.write_recipe(tmp_path / "quest.cdpatch", quest())  # a rule without a recorded game value
    project, _recipe = svc.add_recipe_file(folder, project, tmp_path / "quest.cdpatch")
    ctx = build.BuildContext(game, lambda path: shipped.get(path.lower()), lambda _names: layers)
    plan = build.plan_build(folder, project, ctx)
    assert not plan.blocked, plan.problems()
    build.execute_build(plan, parent=tmp_path / "built")
    if changed:
        write(game, {"meta/0.paver": b"\x01\x00\x06\x00\x00\x00\x00\x00\x00\x00"})

    verdict = health.audit_project(folder, health.HealthContext(
        game, ctx.read_game, game_identity(game), ctx.table_layers, ctx, (), 0.0))
    assert verdict.tier == (rules.AUTO_REBASABLE if changed else rules.VERIFIED_HEALTHY), verdict.reasons


def test_one_subject_that_cannot_be_checked_does_not_stop_the_audit(world, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise ValueError("this one is broken")

    monkeypatch.setattr(health, "audit_project", refuse)
    _ctx, audit = world.audit()
    tiers = world.tiers(audit)
    assert tiers["outfit"] == rules.STALE_REVIEW_NEEDED and tiers["CDMW Strings"] == rules.VERIFIED_HEALTHY
    assert any("this one is broken" in line for line in audit.verdict("project:outfit").reasons)

    monkeypatch.undo()
    original = health.audit_dmm_mod
    monkeypatch.setattr(health, "audit_dmm_mod", lambda mod, *args, **kwargs: (
        refuse() if mod.name == "CDMW Strings" else original(mod, *args, **kwargs)))
    _ctx, audit = world.audit()
    tiers = world.tiers(audit)
    assert tiers == {"Outfit": rules.VERIFIED_HEALTHY, "CDMW Strings": rules.STALE_REVIEW_NEEDED,
                     "Their Strings": rules.UNVERIFIED_THIRD_PARTY}


def test_the_health_report_is_sanitized(world):
    import getpass

    world.patch()
    _ctx, audit = world.audit()
    document = health.health_report(audit, game_root=str(world.game), dmm_root=str(world.loadout.dmm))
    from cdmw.domain.conflicts.dmm_conflict_rules import report_markdown

    text = json.dumps(document) + report_markdown(document)
    for marker in (str(world.tmp), str(world.tmp).replace("\\", "/"), getpass.getuser()):
        assert marker not in text
    assert "## Unverified Third-Party" in report_markdown(document)


def test_classify_never_promotes_unknown_or_third_party_evidence():
    third = rules.HealthEvidence(rules.SUBJECT_THIRD_PARTY, False, True, "same")
    assert rules.classify(third)[0] == rules.UNVERIFIED_THIRD_PARTY
    unknown = rules.HealthEvidence(rules.SUBJECT_CDMW_MOD, True, False, "same")
    assert rules.classify(unknown)[0] == rules.STALE_REVIEW_NEEDED
    no_game = rules.HealthEvidence(rules.SUBJECT_CDMW_MOD, True, True, "unknown")
    assert rules.classify(no_game)[0] == rules.STALE_REVIEW_NEEDED
    healthy = rules.HealthEvidence(rules.SUBJECT_CDMW_MOD, True, True, "same")
    assert rules.verdict("k", "n", healthy).tier == rules.VERIFIED_HEALTHY and not rules.verdict("k", "n", healthy).rebasable


def test_a_packed_cdmw_mod_is_rebased_into_a_folder_beside_it(world, monkeypatch):
    from tests.test_dmm_conflict_inspector import packed

    folder = world.loadout.mod("Packed Strings", {"0036/0.pamt": b"PAMT", "0036/0.paz": b"PAZ"},
                               manifest={"title": "Packed Strings", "generator": GENERATOR,
                                         "structure": "archive_group"})
    mod_bytes = strings(a="Packed apple", b="Bread")
    write_compatibility(folder, compatibility_from_payloads({PALOC: mod_bytes}, {PALOC: strings(a="Apple", b="Bread")},
                                                            target_game=game_identity(world.game)))
    world.loadout.save()
    packed(monkeypatch, {folder.resolve(): {PALOC: mod_bytes}})
    world.patch(paloc=strings(a="Apple", b="Bread", c="Cake"))
    ctx, audit = world.audit()
    verdict = audit.verdict("mod:Packed Strings")
    assert verdict.tier == rules.AUTO_REBASABLE and verdict.rebasable
    original = fingerprint(folder)
    plan = health.plan_batch_rebase(audit, ctx, [verdict.key])
    (outcome,) = health.apply_batch_rebase(plan, ctx)
    assert outcome.ok and outcome.folder.name == "Packed Strings - rebased" and "in place of" in outcome.message
    assert fingerprint(folder) == original, "the packed original is left exactly as it was"
    rebased = parse_paloc(outcome.folder.joinpath(*PALOC.split("/")).read_bytes())
    assert {entry.key: entry.text for entry in rebased.entries} == {"a": "Packed apple", "b": "Bread", "c": "Cake"}
    manifest = json.loads((outcome.folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["title"] == "Packed Strings - rebased" and manifest["structure"] == "loose"
    # A second preview must also pin the existing loose destination beside the archive.
    plan = health.plan_batch_rebase(audit, ctx, [verdict.key])
    write(outcome.folder, {PALOC: strings(a="Edited apple", b="Bread")})
    before = fingerprint(folder, outcome.folder)
    refused, = health.apply_batch_rebase(plan, ctx)
    assert not refused.ok and "preview" in refused.message
    assert fingerprint(folder, outcome.folder) == before


from tests.test_cdpatch_integration import written  # noqa: E402,F401  (the fixture)


@pytest.mark.parametrize("change", ["none", "edited", "renamed"])
def test_an_owned_recipe_mod_rebases_through_the_cdpatch_contract(world, tmp_path, written, change):
    from cdmw.services.dmm_inventory_service import InventoryMod
    from cdmw.services.game_table_edits import GENERATOR as TABLE_GENERATOR
    from tests.test_cdpatch_integration import bags, game as tables, install

    folder = install(world.loadout.mods, "Bags", [bags()], generator=TABLE_GENERATOR)
    if change == "renamed":
        folder = folder.rename(folder.with_name("Other"))
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    ctx = context(world.game)
    ctx.table_layers = lambda _names: tables()
    verdict = health.audit_dmm_mod(InventoryMod("Bags", "Bags", folder, True, 0, {}, True, False, manifest), ctx)
    assert verdict.tier == rules.AUTO_REBASABLE and verdict.rebasable and verdict.details["route"] == "cdpatch"
    audit = health.HealthAudit(dict(ctx.identity), (verdict,))
    plan = health.plan_batch_rebase(audit, ctx, [verdict.key])
    (step,) = plan.steps
    if change == "renamed":
        assert not step.can_apply and "no longer named" in step.reasons[0]
        assert not health.apply_batch_rebase(plan, ctx)[0].ok and not written
        assert not (folder.parent / "Bags").exists()
        return
    assert step.route == "cdpatch" and step.can_apply
    if change == "edited":
        (folder / "notes.txt").write_bytes(b"edited")
    (outcome,) = health.apply_batch_rebase(plan, ctx)
    if change == "edited":
        assert not outcome.ok and "changed since the preview" in outcome.message
        assert not written and (folder / "notes.txt").read_bytes() == b"edited"
        return
    assert outcome.ok and outcome.folder == folder and written, "rebuilt in place through apply_rebase"
