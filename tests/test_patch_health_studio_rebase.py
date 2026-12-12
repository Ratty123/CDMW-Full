"""Review-First Batch Rebase for UI & HUD and Atmosphere & Weather mods (plan #6 M3 gap).

Each mod is written by its studio's own exporter (`ui_hud_export.export_hud_mod`,
`atmosphere_service.export_atmosphere_mod`) into a fixture DMM loadout, the fixture game is
patched, and the rebase must rebuild it through the same exporter, in place, keeping its
author, version and description, so that it then audits Verified Healthy. A patch that
breaks an edit blocks the step and leaves the mod's bytes and times alone.
"""

from __future__ import annotations

import hashlib
import json
import struct

import pytest

from cdmw.domain.conflicts import patch_health_rules as rules
from cdmw.services import cdmwproj_build as build
from cdmw.services import patch_health_service as health
from tests.test_dmm_conflict_inspector import fingerprint
from tests.test_patch_health import CSS, World, context

GOLD = "Gold HP"


def _export_hud(world: World, *, selector: str = ".hp", value: str = "gold"):
    from cdmw.domain.ui_hud.css_delta import CssEdit
    from cdmw.domain.ui_hud.recipe import HudRecipe
    from cdmw.services.ui_hud_export import build_hud_files, export_hud_mod

    recipe = HudRecipe(css=(CssEdit(CSS, (selector,), "color", value),))
    index = build._ReaderIndex(build.LooseGameReader(world.game))
    result = export_hud_mod(recipe, build_hud_files(recipe, index), parent=world.loadout.mods, title=GOLD,
                            author="Mira", version="2.1", description="Golden health bar.")
    world.loadout.config["activeBrowserMods"].append(GOLD)
    world.loadout.config["definitiveLoadOrder"].append(f"browser:{GOLD}")
    world.loadout.save()
    return result.folder


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_a_hud_mod_is_cdmw_owned_and_rebases_through_its_studios_exporter(world):
    folder = _export_hud(world)
    _ctx, audit = world.audit()
    verdict = next(item for item in audit.verdicts if item.name == GOLD)
    assert verdict.subject_kind == rules.SUBJECT_CDMW_MOD and verdict.tier == rules.VERIFIED_HEALTHY
    assert verdict.details["route"] == "ui_hud"

    world.patch(css=b".hp { color: red; }\n.mp { color: navy; }\n")
    ctx, audit = world.audit()
    verdict = next(item for item in audit.verdicts if item.name == GOLD)
    assert verdict.tier == rules.AUTO_REBASABLE and verdict.rebasable
    before = fingerprint(folder)
    plan = health.plan_batch_rebase(audit, ctx, [verdict.key])
    assert not plan.skipped, plan.skipped
    (step,) = plan.steps
    assert step.route == "ui_hud" and step.can_apply and (CSS, "changed") in step.files
    assert fingerprint(folder) == before, "the preview wrote nothing"

    (outcome,) = health.apply_batch_rebase(plan, ctx)
    assert outcome.ok and outcome.folder == folder, outcome.message
    css = folder.joinpath(*CSS.split("/")).read_text(encoding="utf-8-sig")
    assert "gold" in css and "navy" in css
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert (manifest["author"], manifest["version"], manifest["description"]) == ("Mira", "2.1", "Golden health bar.")
    shipped = world.game.joinpath(*CSS.split("/")).read_bytes()
    assert manifest["ui_hud_edits"]["base"][CSS] == hashlib.sha256(shipped).hexdigest()
    _ctx, again = world.audit()
    assert next(item for item in again.verdicts if item.name == GOLD).tier == rules.VERIFIED_HEALTHY


@pytest.mark.parametrize("during_export", [False, True])
def test_hud_rebase_preserves_edits_after_the_preview(world, monkeypatch, during_export):
    from cdmw.services import ui_hud_export

    folder = _export_hud(world)
    world.patch(css=b".hp { color: red; }\n.mp { color: navy; }\n")
    ctx, audit = world.audit()
    verdict = next(item for item in audit.verdicts if item.name == GOLD)
    plan = health.plan_batch_rebase(audit, ctx, [verdict.key])
    assert plan.steps[0].can_apply
    edited = folder / CSS
    if during_export:
        original = ui_hud_export.mod_destination

        def edit_while_exporting(*args, **kwargs):
            edited.write_bytes(b"edited")
            return original(*args, **kwargs)

        monkeypatch.setattr(ui_hud_export, "mod_destination", edit_while_exporting)
    else:
        edited.write_bytes(b"edited")
    outcome, = health.apply_batch_rebase(plan, ctx)
    assert not outcome.ok and "changed since the preview" in outcome.message
    assert edited.read_bytes() == b"edited"


def test_a_selector_the_patch_removed_blocks_the_hud_rebase_and_writes_nothing(world):
    folder = _export_hud(world)
    world.patch(css=b".mp { color: navy; }\n")
    ctx, audit = world.audit()
    verdict = next(item for item in audit.verdicts if item.name == GOLD)
    plan = health.plan_batch_rebase(audit, ctx, [verdict.key])
    (step,) = plan.steps
    assert not step.can_apply and any(".hp" in reason for reason in step.reasons)
    before = fingerprint(folder)
    (outcome,) = health.apply_batch_rebase(plan, ctx)
    assert not outcome.ok and ".hp" in outcome.message
    assert fingerprint(folder) == before, "a blocked step leaves the mod's bytes and times alone"


def test_a_renamed_hud_folder_is_not_rebuilt_beside_itself(world):
    from cdmw.services.dmm_inventory_service import InventoryMod

    folder = _export_hud(world)
    renamed = folder.with_name("My Gold HP")
    folder.rename(renamed)
    world.patch(css=b".hp { color: red; }\n.mp { color: navy; }\n")
    ctx = context(world.game)
    manifest = json.loads((renamed / "manifest.json").read_text(encoding="utf-8"))
    verdict = health.audit_dmm_mod(InventoryMod("My Gold HP", "My Gold HP", renamed, True, 0, {}, True, False,
                                                manifest), ctx)
    plan = health.plan_batch_rebase(health.HealthAudit(dict(ctx.identity), (verdict,)), ctx, [verdict.key])
    (step,) = plan.steps
    assert not step.can_apply and any("no longer named" in reason for reason in step.reasons)
    assert not folder.exists()


# --------------------------------------------------------------------------- atmosphere


@pytest.fixture
def atmosphere(tmp_path):
    import struct

    from cdmw.domain.atmosphere import catalog
    from cdmw.services import atmosphere_service as service
    from tests.atmosphere_builder import LIGHT_PRESET_XML, POSTPROCESS_XML, build_environment_prefab
    from tests.test_atmosphere_service import FLASHBACK, OUTDOOR, TORNADO, WEATHER, _entry

    payloads = {
        WEATHER: build_environment_prefab(),
        OUTDOOR: build_environment_prefab(weather={"_cloudiness": struct.pack("<f", 0.25)},
                                          post={"_filmGrainRatio": struct.pack("<f", 0.1)}),
        FLASHBACK: build_environment_prefab(with_weather=False),
        TORNADO: build_environment_prefab(with_post=False),
        catalog.POSTPROCESS_XML: POSTPROCESS_XML,
        catalog.LIGHT_PRESET_XML: LIGHT_PRESET_XML,
    }
    entries = [_entry(tmp_path / "game", path, "dlc/dlc_01/0000" if path == TORNADO else "0000") for path in payloads]
    entries.append(_entry(tmp_path / "game", "texture/moon.dds", "0002"))
    entries.append(_entry(tmp_path / "game", "effect/binary__/releasebin/fx_weather_a__rain.pae", "0007"))
    return service.locate_atmosphere_entries(entries), payloads, service


def _library(located, payloads, service):
    return service.load_atmosphere_library(located, lambda entry: payloads[entry.path])


@pytest.mark.parametrize("edited", [False, True])
def test_an_atmosphere_mod_rebases_in_place_and_stays_packed(tmp_path, atmosphere, edited):
    from cdmw.core.archive_extraction import read_archive_entry_data
    from cdmw.core.archive_format import parse_archive_pamt
    from cdmw.core.environment_prefab import read_environment_prefab
    from cdmw.services.dmm_inventory_service import InventoryMod
    from tests.atmosphere_builder import build_environment_prefab
    from tests.test_atmosphere_service import WEATHER

    located, payloads, service = atmosphere
    edits = service.AtmosphereEdits()
    edits.set_value(WEATHER, "WeatherConstant._cloudiness", 0.75)
    mods = tmp_path / "DMM" / "mods"
    exported = service.export_atmosphere_mod(_library(located, payloads, service), edits, parent=mods,
                                             title="Clear Sky", author="Mira", version="3.0",
                                             description="Clear skies everywhere.")
    folder = exported.folder
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["structure"] == "archive_group"

    def ctx_for(files):
        library = _library(located, files, service)
        return health.HealthContext(None, files.get, {}, None,
                                    build.BuildContext(atmosphere_library=lambda: library))

    def audited(ctx):
        current = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        mod = InventoryMod("Clear Sky", "Clear Sky", folder, True, 0, {}, True, False, current)
        return health.audit_dmm_mod(mod, ctx)

    verdict = audited(ctx_for(payloads))
    assert verdict.details["route"] == "atmosphere" and verdict.tier == rules.VERIFIED_HEALTHY, verdict.reasons

    patched = dict(payloads)
    patched[WEATHER] = build_environment_prefab(post={"_filmGrainRatio": struct.pack("<f", 0.3)})
    assert patched[WEATHER] != payloads[WEATHER]
    ctx = ctx_for(patched)
    verdict = audited(ctx)
    assert verdict.rebasable, (verdict.tier, verdict.reasons)
    plan = health.plan_batch_rebase(health.HealthAudit({}, (verdict,)), ctx, [verdict.key])
    (step,) = plan.steps
    assert step.route == "atmosphere" and step.can_apply and (WEATHER, "changed") in step.files, step.reasons
    if edited:
        (folder / manifest["archive_group"] / "0.pamt").write_bytes(b"updated archive")
        before = fingerprint(folder)
    (outcome,) = health.apply_batch_rebase(plan, ctx)
    if edited:
        assert not outcome.ok and "changed since the preview" in outcome.message
        assert fingerprint(folder) == before
        return
    assert outcome.ok and outcome.folder == folder and "packed as before" in outcome.message

    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["structure"] == "archive_group" and manifest["generator"] == service.GENERATOR
    assert (manifest["author"], manifest["version"], manifest["description"]) == ("Mira", "3.0",
                                                                                   "Clear skies everywhere.")
    assert manifest["atmosphere_sources"][WEATHER] == hashlib.sha256(patched[WEATHER]).hexdigest()
    packaged = {entry.path: read_archive_entry_data(entry)[0]
                for entry in parse_archive_pamt(folder / manifest["archive_group"] / "0.pamt")}
    prefab = read_environment_prefab(packaged[WEATHER])
    assert prefab.field("WeatherConstant._cloudiness").value == 0.75
    assert packaged[WEATHER] == service.build_file(_library(located, patched, service).file(WEATHER), edits)
    assert not (folder.parent / "Clear Sky - rebased").exists()
    assert audited(ctx).tier == rules.VERIFIED_HEALTHY


def test_atmosphere_rebase_needs_the_presets(tmp_path, atmosphere):
    from cdmw.services.dmm_inventory_service import InventoryMod
    from tests.test_atmosphere_service import WEATHER

    located, payloads, service = atmosphere
    edits = service.AtmosphereEdits()
    edits.set_value(WEATHER, "WeatherConstant._cloudiness", 0.75)
    folder = service.export_atmosphere_mod(_library(located, payloads, service), edits,
                                           parent=tmp_path / "mods", title="Clear Sky").folder
    patched = dict(payloads)
    patched[WEATHER] = b"changed"
    ctx = health.HealthContext(None, patched.get, {}, None, build.BuildContext())
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    verdict = health.audit_dmm_mod(InventoryMod("Clear Sky", "Clear Sky", folder, True, 0, {}, True, False,
                                                manifest), ctx)
    before = fingerprint(folder)
    plan = health.plan_batch_rebase(health.HealthAudit({}, (verdict,)), ctx, [verdict.key])
    (step,) = plan.steps
    assert not step.can_apply and "presets" in step.reasons[0]
    (outcome,) = health.apply_batch_rebase(plan, ctx)
    assert not outcome.ok and fingerprint(folder) == before
