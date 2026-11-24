"""The `audio_edit` project component (plan #1 M3): round trip, conflicts, build composition, post-patch rebase."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cdmw.core.archive_wwise_bank_edit import HircEdit, HircPropertyChange
from cdmw.core.archive_wwise_bank_plan import SoundBankEditPlan, VariationRequest
from cdmw.core.archive_wwise_hirc import read_hirc_graph
from cdmw.domain.audio.audio_edit import (
    AUDIO_EDIT,
    AudioEditComponent,
    AudioEditError,
    BankEdit,
    MediaReplacement,
    component_conflicts,
    component_from_document,
    language_advisory,
    plan_from_document,
)
from cdmw.services.audio_edit_service import (
    MISSING,
    REBASED,
    STALE,
    UNCHANGED,
    build_audio_components,
    load_component,
    plan_problems,
    rebase_audio_component,
    sha256,
)
from cdmw.services.cdpatch_integration import (
    AUTO_REBASABLE,
    INCOMPATIBLE,
    STALE_REVIEW_NEEDED,
    VERIFIED_HEALTHY,
)
from tests.test_archive_wwise_hirc import (
    EMBEDDED_A,
    EMBEDDED_B,
    bank,
    random_container,
    sound,
    wem,
)

TWO = "sound/windows/two.bnk"
ONE = "sound/windows/one.bnk"
LOOSE = "sound/windows/media/7000.wem"
LINE = "sound/windows/english(us)/unique_kliff_questdialog_main_0001_00010.wem"
ORIGINAL_LOOSE = wem(b"\x07" * 300)
ORIGINAL_LINE = wem(b"\x05" * 120)


def two_bank(*, extra=(), without_102: bool = False) -> bytes:
    sounds = [sound(101, 9001, len(EMBEDDED_A), properties=[(0x00, -4.0)])]
    if not without_102:
        sounds.append(sound(102, 9002, len(EMBEDDED_B)))
    children = [101] if without_102 else [101, 102]
    media = [(9001, EMBEDDED_A)] + ([] if without_102 else [(9002, EMBEDDED_B)])
    return bank(sounds + [random_container(200, children), *extra], media=media)


def one_bank(*, extra=()) -> bytes:
    return bank([sound(1, 7000, len(ORIGINAL_LOOSE)), *extra])


def game(**overrides):
    files = {TWO: two_bank(), ONE: one_bank(), LOOSE: ORIGINAL_LOOSE, LINE: ORIGINAL_LINE}
    files.update(overrides)
    return files


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "assets" / "audio").mkdir(parents=True)
    (root / "assets" / "audio" / "hit.wem").write_bytes(wem(b"\x09" * 400))
    (root / "assets" / "audio" / "kliff.wem").write_bytes(wem(b"\x0A" * 150))
    return root


def _asset(project: Path, name: str) -> tuple[str, str]:
    relative = f"assets/audio/{name}"
    return relative, sha256((project / relative).read_bytes())


def volume_component(value: float = -2.5) -> AudioEditComponent:
    plan = SoundBankEditPlan(values=(HircEdit(101, "property:Volume", value),))
    return AudioEditComponent("quieter", "Quieter hit", (BankEdit(TWO, plan, sha256(two_bank())),))


def media_component(project: Path) -> AudioEditComponent:
    hit, hit_sha = _asset(project, "hit.wem")
    kliff, kliff_sha = _asset(project, "kliff.wem")
    plan = SoundBankEditPlan(properties=(HircPropertyChange(102, "property:Pitch", 150),))
    return AudioEditComponent(
        "new-hit", "New hit and line",
        (BankEdit(TWO, plan, sha256(two_bank())),),
        (MediaReplacement(LOOSE, hit, hit_sha, sha256(ORIGINAL_LOOSE), (ONE,)),
         MediaReplacement(LINE, kliff, kliff_sha, sha256(ORIGINAL_LINE))),
    )


# --------------------------------------------------------------------------- the document


def test_the_document_round_trips_exactly_with_sorted_keys_and_derived_metadata() -> None:
    plan = SoundBankEditPlan(
        values=(HircEdit(101, "property:Volume", -2.5), HircEdit(200, "weight:101", 70000)),
        properties=(HircPropertyChange(102, "property:Pitch", 150), HircPropertyChange(200, "range:Pitch", (-50.0, 50.0)),
                    HircPropertyChange(200, "property:Volume", None)),
        removed_variations=((200, 102),),
        added_variations=(VariationRequest(200, 101, Path("assets/audio/swing.wav"), 40000),),
    )
    component = AudioEditComponent(
        "mix", "Mix", (BankEdit(TWO, plan, "a" * 64),),
        (MediaReplacement(LINE, "assets/audio/kliff.wem", "b" * 64, "c" * 64),
         MediaReplacement(LOOSE, "assets/audio/hit.wem", "d" * 64, "", (ONE,))),
        notes=("Made in Audio & Voiceover.",))
    document = component.document()
    text = json.dumps(document)
    assert json.dumps(json.loads(text), sort_keys=True) == text, "keys are stored sorted"
    back = component_from_document(json.loads(text))
    assert back == component
    assert isinstance(back.banks[0].plan.values[1].value, int) and isinstance(back.banks[0].plan.values[0].value, float)
    assert back.banks[0].plan.properties[1].value == (-50.0, 50.0) and back.banks[0].plan.properties[2].value is None
    assert document["kind"] == AUDIO_EDIT and document["languages"] == ["english(us)"]
    assert document["paths"] == sorted([TWO, LINE, LOOSE, ONE])
    assert [item["kind"] for item in document["media"]] == ["named_voice", "media"]
    assert "\\" not in text and ":/" not in text, "no machine-local path is stored"


@pytest.mark.parametrize("change, reason", [
    (lambda d: d["media"][0].update(asset="C:/Users/me/kliff.wem"), "inside the project"),
    (lambda d: d["media"][0].update(asset="../kliff.wem"), "inside the project"),
    (lambda d: d["media"][0].update(asset="assets\\kliff.wem"), "inside the project"),
    (lambda d: d["media"][0].update(asset="assets/kliff.wav"), "not a .wem"),
    (lambda d: d["media"][0].update(target="gamedata/x.wem"), "under sound/"),
    (lambda d: d["media"][0].update(sha256="nope"), "SHA-256"),
    (lambda d: d["banks"][0]["plan"]["values"][0].update(value=True), "not a number"),
    (lambda d: d["banks"][0]["plan"]["values"][0].update(value=float("nan")), "finite"),
    (lambda d: d["banks"][0]["plan"]["values"][0].update(target="volume"), "value target"),
    (lambda d: d["banks"][0]["plan"]["properties"][0].update(target="weight:3"), "only property: and range:"),
    (lambda d: d.update(schema=2), "schema"),
    (lambda d: d.update(kind="patch_recipe"), "not an audio_edit"),
    (lambda d: d["banks"].append(dict(d["banks"][0])), "two plans"),
])
def test_bad_documents_are_refused(change, reason) -> None:
    plan = SoundBankEditPlan(values=(HircEdit(101, "property:Volume", -2.5),),
                             properties=(HircPropertyChange(102, "property:Pitch", 150),))
    document = AudioEditComponent("x", "X", (BankEdit(TWO, plan),),
                                  (MediaReplacement(LINE, "assets/k.wem", "b" * 64),)).document()
    change(document)
    with pytest.raises(AudioEditError, match=reason):
        component_from_document(document)
    with pytest.raises(AudioEditError, match="inside the project"):
        plan_from_document({"added_variations": [{"container": 1, "template_sound": 2, "audio": "/abs.wav"}]})


def test_load_component_checks_assets_inside_the_project(project: Path) -> None:
    component = media_component(project)
    loaded = load_component(project, component.document())
    assert loaded.component == component and loaded.changed == () and loaded.missing == ()
    (project / "assets" / "audio" / "hit.wem").write_bytes(b"other")
    (project / "assets" / "audio" / "kliff.wem").unlink()
    loaded = load_component(project, component.document())
    assert loaded.changed == ("assets/audio/hit.wem",) and loaded.missing == ("assets/audio/kliff.wem",)


# --------------------------------------------------------------------------- conflicts and languages


def test_conflicts_name_shared_values_and_different_media_and_keep_identical_media_once(project: Path) -> None:
    assert component_conflicts([volume_component(), media_component(project)]) == ()
    clash = component_conflicts([volume_component(-2.5), AudioEditComponent("louder", "Louder", volume_component(1.0).banks)])
    assert len(clash) == 1 and clash[0].path == TWO and clash[0].components == ("quieter", "louder")
    assert "property:Volume of object 101" in clash[0].reason
    same = media_component(project)
    twin = AudioEditComponent("twin", "Twin", (), same.media)
    assert component_conflicts([same, twin]) == ()
    other = AudioEditComponent("other", "Other", (), (MediaReplacement(LOOSE, "assets/audio/x.wem", "e" * 64),))
    found = component_conflicts([same, other])
    assert [(item.path, item.components) for item in found] == [(LOOSE, ("new-hit", "other"))]


def test_language_advisory_follows_dmms_selected_language(project: Path) -> None:
    component = media_component(project)
    assert component.languages == ("english(us)",)
    assert language_advisory([component], "english(us)") == ""
    assert "english(us)" in language_advisory([component], "korean")
    assert language_advisory([volume_component()], "korean") == ""


# --------------------------------------------------------------------------- build composition


def test_build_composes_bank_plans_and_media_into_one_copy_of_each_file(project: Path) -> None:
    files = game()
    build = build_audio_components([volume_component(), media_component(project)], files.get, project,
                                   dmm_selected="korean")
    assert not build.blocked
    out = dict(build.files)
    assert sorted(out) == sorted([TWO, ONE, LOOSE, LINE])
    two = read_hirc_graph(out[TWO]).by_id()
    assert two[101].property(0x00).as_float == -2.5, "the first component's edit"
    assert two[102].property(0x01) is not None, "the second component's added Pitch on the same bank"
    assert out[LOOSE] == (project / "assets/audio/hit.wem").read_bytes()
    assert out[LINE] == (project / "assets/audio/kliff.wem").read_bytes()
    assert out[ONE] != files[ONE], "the bank that plays the media is retargeted to its new size"
    assert "english(us)" in build.advisory
    assert files == game(), "game files are only read"


def test_a_conflicting_build_is_blocked_and_writes_nothing(project: Path) -> None:
    build = build_audio_components([volume_component(-2.5), AudioEditComponent("louder", "L", volume_component(1.0).banks)],
                                   game().get, project)
    assert build.blocked and build.files == ()


def test_a_build_refuses_a_plan_the_bank_no_longer_takes_and_a_changed_asset(project: Path) -> None:
    with pytest.raises(AudioEditError, match="no longer takes this plan"):
        build_audio_components([media_component(project)], game(**{TWO: two_bank(without_102=True)}).get, project)
    (project / "assets" / "audio" / "hit.wem").write_bytes(wem(b"\x01" * 10))
    with pytest.raises(AudioEditError, match="changed since it was added"):
        build_audio_components([AudioEditComponent(
            "m", "M", (), (MediaReplacement(LOOSE, "assets/audio/hit.wem", "f" * 64),))], game().get, project)


# --------------------------------------------------------------------------- post-patch rebase


def test_rebase_on_an_unchanged_game_is_verified_healthy(project: Path) -> None:
    result = rebase_audio_component(media_component(project), game().get, project)
    assert result.tier == VERIFIED_HEALTHY and {item.status for item in result.items} == {UNCHANGED}
    assert result.component == media_component(project) and not result.changed


def test_rebase_after_a_patch_moves_witnesses_and_the_rebuild_uses_the_new_banks(project: Path) -> None:
    patched_two = two_bank(extra=[sound(103, 9003, 10)])
    patched_one = one_bank(extra=[sound(2, 7001, 20)])
    patched_loose = wem(b"\x08" * 310)
    patched = game(**{TWO: patched_two, ONE: patched_one, LOOSE: patched_loose})
    result = rebase_audio_component(media_component(project), patched.get, project)
    assert result.tier == AUTO_REBASABLE and result.changed
    statuses = {item.path: item.status for item in result.items}
    assert statuses == {TWO: REBASED, LOOSE: REBASED, LINE: UNCHANGED}
    assert result.component.banks[0].base_sha256 == sha256(patched_two)
    assert result.component.media[0].base_sha256 == sha256(patched_loose)
    assert result.component.banks[0].plan == media_component(project).banks[0].plan
    out = dict(build_audio_components([result.component], patched.get, project).files)
    assert 103 in read_hirc_graph(out[TWO]).by_id(), "built from the patched bank"
    assert 2 in read_hirc_graph(out[ONE]).by_id(), "the media's bank is re-derived from the patched bank"


def test_rebase_flags_stale_plans_and_missing_files(project: Path) -> None:
    stale = rebase_audio_component(media_component(project), game(**{TWO: two_bank(without_102=True)}).get, project)
    assert stale.tier == STALE_REVIEW_NEEDED
    item = next(item for item in stale.items if item.path == TWO)
    assert item.status == STALE and "Object 102 cannot take property:Pitch." in item.problems
    assert stale.component.banks[0].base_sha256 == sha256(two_bank()), "a stale plan keeps its old witness"

    unplayed = rebase_audio_component(media_component(project), game(**{ONE: bank([sound(1, 7999, 10)])}).get, project)
    assert next(item for item in unplayed.items if item.path == LOOSE).status == STALE

    files = game()
    del files[LINE]
    missing = rebase_audio_component(media_component(project), files.get, project)
    assert missing.tier == INCOMPATIBLE
    assert next(item for item in missing.items if item.path == LINE).status == MISSING


def test_plan_problems_mirror_the_sound_bank_editor_checks() -> None:
    data = two_bank()
    assert plan_problems(data, SoundBankEditPlan(values=(HircEdit(101, "property:Volume", 1.0),))) == ()
    problems = plan_problems(data, SoundBankEditPlan(
        values=(HircEdit(999, "property:Volume", 1.0),),
        properties=(HircPropertyChange(101, "property:Volume", None), HircPropertyChange(102, "property:NoSuch", 1)),
        removed_variations=((200, 555),),
        added_variations=(VariationRequest(101, 102, Path("assets/a.wav")),)))
    assert problems == ("Object 999 has no value property:Volume.",
                        "Object 102 cannot take property:NoSuch.",
                        "Container 200 has no sound 555 to remove.",
                        "Object 101 is not a random container in this bank.")
