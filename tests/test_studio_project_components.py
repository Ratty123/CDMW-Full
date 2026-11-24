"""The studios' Add to Active Project at the service level (plan #6).

The Active Project record, each studio's adapter (#2 `ui_hud_edits`, #4 `atmosphere_edits`,
#1 `audio_edit`), replacing an earlier add, and proof that an audio component added from a
checked batch builds the same bytes as the studio's own Write Loose Mod.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from cdmw.services import cdmwproj_service as svc
from cdmw.services import studio_project_components as studio


@pytest.fixture
def drafts(tmp_path):
    return tmp_path / "drafts"


@pytest.fixture
def project(tmp_path, drafts):
    folder = tmp_path / "projects" / "outfit"
    svc.create_project(folder, "Outfit", draft_root=drafts)
    return folder


def test_the_last_opened_project_is_the_active_project_and_survives_other_registrations(tmp_path, drafts, project):
    assert svc.active_workspace(drafts) == project.resolve()
    other = tmp_path / "projects" / "other"
    made = svc.create_project(other, "Other")
    svc.register_workspace(drafts, other, made, active=False)
    assert svc.active_workspace(drafts) == project.resolve(), "a background registration keeps the active one"
    assert {item.name for item in svc.list_workspaces(drafts)} == {"Outfit", "Other"}
    svc.register_workspace(drafts, other, made)
    assert svc.active_workspace(drafts) == other.resolve()
    svc.forget_workspace(drafts, other)
    assert svc.active_workspace(drafts) is None and [item.name for item in svc.list_workspaces(drafts)] == ["Outfit"]
    assert svc.active_workspace("") is None


def test_no_active_project_is_reported_and_a_chosen_folder_becomes_active(tmp_path, project):
    drafts = tmp_path / "fresh-drafts"
    with pytest.raises(studio.NoActiveProject):
        studio.resolve_project(drafts)
    with pytest.raises(svc.ProjectServiceError, match="cdmwproj.json"):
        studio.resolve_project(drafts, tmp_path)
    assert studio.resolve_project(drafts, project) == project
    assert svc.active_workspace(drafts) == project.resolve()


def _hud_recipe(tmp_path, font_bytes: bytes = b"FONT-BYTES"):
    from cdmw.domain.ui_hud.css_delta import CssEdit
    from cdmw.domain.ui_hud.recipe import FileReplacement, HudRecipe

    font = tmp_path / "My Font.ttf"
    font.write_bytes(font_bytes)
    return HudRecipe(css=(CssEdit("ui/xml/hud.css", (".hp",), "color", "green"),),
                     replacements=(FileReplacement("ui/fonts/basefont_eng.ttf", str(font),
                                                   hashlib.sha256(font_bytes).hexdigest()),),
                     base={"ui/xml/hud.css": "0" * 64})


def test_a_hud_recipe_is_added_with_its_font_copied_in_and_no_path_on_this_pc(tmp_path, drafts, project):
    recipe = _hud_recipe(tmp_path)
    result = studio.add_to_active_project(drafts, "ui_hud_edit", "Green HP", studio.hud_component(recipe),
                                          studio=studio.STUDIO_UI_HUD)
    component = result.component
    assert component.kind == "ui_hud_edit" and component.role == "studio:ui_hud" and result.replaced is None
    stored = component.document["ui_hud_edits"]
    (replacement,) = stored["replacements"]
    assert replacement["source"] == f"components/{component.id}/My-Font.ttf"
    assert (project / replacement["source"]).read_bytes() == b"FONT-BYTES"
    assert stored.get("base", {}) == {}, "the base digests belong to an exported mod, not to a project"
    text = (project / "cdmwproj.json").read_text(encoding="utf-8")
    assert str(tmp_path) not in text and str(tmp_path).replace("\\", "/") not in text
    reopened = svc.open_project(project)
    assert [item.id for item in reopened.components] == [component.id]
    assert component.id in next(p for p in reopened.presets if p.name == "Full Mod").components


def test_adding_again_under_the_same_name_replaces_the_component_in_place(tmp_path, drafts, project):
    from cdmw.domain.projects.project_schema import set_enabled

    first = studio.add_to_active_project(drafts, "ui_hud_edit", "Green HP", studio.hud_component(_hud_recipe(tmp_path)),
                                         studio=studio.STUDIO_UI_HUD)
    other = studio.add_to_active_project(drafts, "atmosphere_edit", "Sky", studio.atmosphere_component(_edits()),
                                         studio=studio.STUDIO_ATMOSPHERE)
    svc.save_project(project, set_enabled(other.project, first.component.id, False))
    old_folder = project / first.component.source.path
    again = studio.add_to_active_project(drafts, "ui_hud_edit", "green hp",
                                         studio.hud_component(_hud_recipe(tmp_path, b"NEW-FONT")),
                                         studio=studio.STUDIO_UI_HUD)
    assert again.replaced is not None and again.replaced.id == first.component.id
    components = svc.open_project(project).components
    assert [item.kind for item in components] == ["ui_hud_edit", "atmosphere_edit"], "same place in the order"
    replaced = components[0]
    assert replaced.id != first.component.id and not replaced.enabled and replaced.order == first.component.order
    assert not old_folder.exists(), "the replaced component's files are gone"
    source = replaced.document["ui_hud_edits"]["replacements"][0]["source"]
    assert (project / source).read_bytes() == b"NEW-FONT"
    full = next(p for p in svc.open_project(project).presets if p.name == "Full Mod")
    assert first.component.id not in full.components and replaced.id in full.components
    third = studio.add_to_active_project(drafts, "ui_hud_edit", "Blue HP", studio.hud_component(_hud_recipe(tmp_path)),
                                         studio=studio.STUDIO_UI_HUD)
    assert third.replaced is None and len(svc.open_project(project).components) == 3


def test_a_failed_check_leaves_the_project_as_it_was(tmp_path, drafts, project):
    before = (project / "cdmwproj.json").read_bytes()

    def broken(component_id, folder):
        return {"ui_hud_edits": {"css": "not a list"}}, {f"{folder}/x.bin": b"x"}

    with pytest.raises(svc.ProjectServiceError):
        studio.add_to_active_project(drafts, "ui_hud_edit", "Broken", broken, studio=studio.STUDIO_UI_HUD)
    assert (project / "cdmwproj.json").read_bytes() == before
    assert not list((project / "components").iterdir()) if (project / "components").exists() else True

    def escapes(component_id, folder):
        return {}, {"assets/elsewhere.bin": b"x"}

    with pytest.raises(svc.ProjectServiceError, match="outside the component"):
        studio.add_to_active_project(drafts, "atmosphere_edit", "Escape", escapes, studio=studio.STUDIO_ATMOSPHERE)
    assert not (project / "assets" / "elsewhere.bin").exists()


def test_a_component_another_tool_added_meanwhile_is_kept(tmp_path, drafts, project):
    held = svc.open_project(project)
    studio.add_to_active_project(drafts, "atmosphere_edit", "Sky", studio.atmosphere_component(_edits()),
                                 studio=studio.STUDIO_ATMOSPHERE)
    stamp = svc.project_stamp(project)
    assert stamp is not None and held.components == ()
    added = studio.add_to_active_project(drafts, "ui_hud_edit", "Green HP", studio.hud_component(_hud_recipe(tmp_path)),
                                         studio=studio.STUDIO_UI_HUD)
    assert [item.title for item in added.project.components] == ["Sky", "Green HP"]
    assert svc.project_stamp(project) != stamp


# --------------------------------------------------------------------------- atmosphere


def _edits():
    from cdmw.services.atmosphere_service import AtmosphereEdits
    from tests.test_atmosphere_service import WEATHER

    edits = AtmosphereEdits()
    edits.set_value(WEATHER, "WeatherConstant._cloudiness", 0.75)
    return edits


def test_atmosphere_edits_are_added_and_dds_files_and_empty_edits_are_refused(drafts, project):
    from cdmw.services.atmosphere_service import AtmosphereEdits

    result = studio.add_to_active_project(drafts, "atmosphere_edit", "Clear sky", studio.atmosphere_component(_edits()),
                                          studio=studio.STUDIO_ATMOSPHERE)
    assert result.component.document == {"atmosphere_edits": _edits().to_data()}
    with pytest.raises(svc.ProjectServiceError, match="change nothing"):
        studio.atmosphere_component(AtmosphereEdits())
    textured = _edits()
    textured.set_texture_file("texture/moon.dds", "C:/textures/moon.dds")
    with pytest.raises(svc.ProjectServiceError, match="DDS"):
        studio.atmosphere_component(textured)


# --------------------------------------------------------------------------- audio


def test_a_mixer_plan_is_added_with_the_bank_it_was_made_against(drafts, project):
    from cdmw.core.archive_wwise_bank_edit import HircEdit
    from cdmw.core.archive_wwise_bank_plan import SoundBankEditPlan
    from cdmw.domain.audio.audio_edit import component_from_document
    from cdmw.services.audio_edit_service import build_audio_components, load_component
    from tests.test_audio_edit_component import TWO, two_bank

    plan = SoundBankEditPlan(values=(HircEdit(101, "property:Volume", -6.0),))
    base = hashlib.sha256(two_bank()).hexdigest()
    make = studio.audio_component("Quieter", banks=(studio.AudioBankPlan(TWO, plan, base),))
    result = studio.add_to_active_project(drafts, "audio_edit", "Quieter", make, studio=studio.STUDIO_AUDIO)
    component = component_from_document(result.component.document)
    assert component.id == result.component.id and component.banks[0].base_sha256 == base
    loaded = load_component(project, result.component.document)
    build = build_audio_components([loaded.component], {TWO: two_bank()}.get, project)
    assert [path for path, _data in build.files] == [TWO]
    with pytest.raises(svc.ProjectServiceError):
        studio.audio_component("Nothing")


def test_a_checked_batch_builds_in_the_project_exactly_as_its_loose_mod(tmp_path, drafts, project, monkeypatch):
    from cdmw.domain.audio.audio_batch_plan import TARGET_MEDIA, TARGET_NAMED_VOICE, ReplacementInput, plan_batch
    from cdmw.services.audio_edit_service import build_audio_components, load_component
    from cdmw.services.voiceover_service import build_batch_replacements
    from tests.test_archive_wwise_bank_structure import vorbis
    from tests.test_archive_wwise_hirc import bank, sound, wem
    from tests.test_audio_studio_domain import _Entry, _lookup
    from tests.test_audio_voiceover import NAMED, _write_wav

    monkeypatch.setattr("cdmw.core.archive_extraction.read_archive_entry_data",
                        lambda entry, **_kw: (entry.data, False, ""))
    original_media = wem(b"\x10" * 400, channels=1, rate=48000)
    media_path = "sound/windows/media/english(us)/7000.wem"
    bank_path = "sound/windows/1234.bnk"
    entries = [_Entry(NAMED, vorbis(8, 32)), _Entry(media_path, original_media),
               _Entry(bank_path, bank([sound(101, 7000, len(original_media))]))]
    user_wem = tmp_path / "mine.wem"
    user_wem.write_bytes(vorbis(4, 16))
    user_wav = _write_wav(tmp_path / "boom.wav", [100] * 480)
    plan = plan_batch([ReplacementInput(NAMED, str(user_wem), TARGET_NAMED_VOICE),
                       ReplacementInput(media_path, str(user_wav), TARGET_MEDIA)], wwise_available=False)
    media: dict = {}
    loose = dict(build_batch_replacements(plan, _lookup(*entries), entries, work_root=tmp_path / "work",
                                          media_out=media).files)
    assert set(media) == {item.target_path for item in plan.items}
    make = studio.audio_component("Voices", media=tuple(studio.AudioMedia(target, data, base, banks)
                                                        for target, (data, base, banks) in sorted(media.items())))
    result = studio.add_to_active_project(drafts, "audio_edit", "Voices", make, studio=studio.STUDIO_AUDIO)
    assets = [item["asset"] for item in result.component.document["media"]]
    assert all(asset.startswith(f"components/{result.component.id}/media/") for asset in assets)
    loaded = load_component(project, result.component.document)
    assert not loaded.missing and not loaded.changed
    game = {entry.path.casefold(): entry.data for entry in entries}
    built = build_audio_components([loaded.component], lambda path: game.get(path.casefold()), project)
    assert {path.casefold(): data for path, data in built.files} == {path.casefold(): data for path, data in loose.items()}
    document = json.loads((project / "cdmwproj.json").read_text(encoding="utf-8"))
    assert str(tmp_path) not in json.dumps(document)
