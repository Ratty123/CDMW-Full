"""Motion & Combat's one Your mod export: speed sets compose onto charts, save loose, reopen, and persist.

Synthetic charts come from `test_action_chart_binary`; nothing here reads the game.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cdmw.services.action_chart_edit_service import (
    is_chart_mod,
    is_loose_chart_mod,
    load_editable_chart,
    read_chart_mod,
)
from cdmw.services.animation_speed_service import (
    SpeedFactors,
    SpeedTuningError,
    plan_speed_edits,
    read_speed_set,
    speed_mod_summary,
)
from cdmw.services.motion_mod_compose import (
    SPEED_GROUP_KEY,
    ChartTransform,
    merge_manifest_blocks,
    speed_edit_group,
)
from cdmw.services.motion_mod_draft import MotionModDraft, SpeedDraftEntry
from tests.test_action_chart_binary import chart_bytes
from tests.test_action_chart_editor import BASIC, PATH, stored  # noqa: F401 - fixtures
from tests.test_animation_speed_service import _index, _rates, _read
from tools.placement_studio import save_mod

SHIPPED = {PATH: chart_bytes(), BASIC: chart_bytes()}


def _entry(factors=SpeedFactors(2.0, {"attack": 3.0}), linked=()):
    return SpeedDraftEntry(PATH, "Sword", factors, tuple(linked))


def test_a_speed_group_makes_the_same_bytes_as_the_legacy_plan():
    group = speed_edit_group([_entry()], SHIPPED.get)
    assert group.key == SPEED_GROUP_KEY and set(group.transforms) == {PATH}
    expected = plan_speed_edits(SHIPPED[PATH], PATH, SpeedFactors(2.0, {"attack": 3.0})).edited
    assert group.transforms[PATH].apply(None) == expected
    block = group.manifest["speed_tuning"]["charts"]
    assert block == {PATH: SpeedFactors(2.0, {"attack": 3.0}).to_data()}


def test_linked_charts_take_the_moves_but_not_the_rate_and_a_set_of_its_own_is_not_scaled_twice():
    group = speed_edit_group([_entry(linked=[BASIC])], SHIPPED.get)
    linked = group.transforms[BASIC].apply(None)
    assert _rates(linked, BASIC) == [3.0]
    assert load_editable_chart(linked, BASIC).action_speed_rate == 1.0
    assert group.manifest["speed_tuning"]["charts"][BASIC] == {"linked_to": PATH}

    both = speed_edit_group([_entry(linked=[BASIC]),
                             SpeedDraftEntry(BASIC, "Basic", SpeedFactors(1.0, {"attack": 2.0}))], SHIPPED.get)
    assert len(both.transforms[BASIC].steps) == 1  # only its own factors
    assert _rates(both.transforms[BASIC].apply(None), BASIC) == [2.0]


def test_a_transform_composes_onto_bytes_another_change_wrote():
    group = speed_edit_group([_entry(SpeedFactors(1.0, {"attack": 2.0}))], SHIPPED.get)
    first = plan_speed_edits(SHIPPED[PATH], PATH, SpeedFactors(1.0, {"attack": 1.5})).edited
    assert _rates(group.transforms[PATH].apply(first)) == [3.0]  # 1.5 then x2


def test_a_missing_chart_is_refused():
    with pytest.raises(SpeedTuningError, match="not in the game archives"):
        speed_edit_group([_entry()], lambda _path: None)
    assert speed_edit_group([], SHIPPED.get) is None


def test_two_groups_writing_one_manifest_key_differently_are_refused():
    left = speed_edit_group([_entry()], SHIPPED.get)
    right = speed_edit_group([_entry(SpeedFactors(1.5))], SHIPPED.get)
    with pytest.raises(SpeedTuningError):
        merge_manifest_blocks([left, right])
    assert merge_manifest_blocks([left, left]) == dict(left.manifest)


def _save(tmp_path, groups, include=(SPEED_GROUP_KEY,)):
    request = save_mod.SaveRequest(name="Faster swords", folder=tmp_path / "out", include=tuple(include))
    return save_mod.save_mod(None, request, chart_groups=groups)


def test_speed_sets_alone_save_as_one_loose_dmm_mod_that_reopens(tmp_path, stored):
    group = speed_edit_group([_entry(linked=[BASIC])], SHIPPED.get)
    changes = save_mod.pending_changes(None, chart_groups=[group])
    assert [change.key for change in changes] == [SPEED_GROUP_KEY]
    assert changes[0].title == "Animation speed: Sword"

    outcome = _save(tmp_path, [group])
    assert outcome.saved, outcome.problems
    folder = outcome.results[0].root
    assert (folder / PATH).is_file() and (folder / BASIC).is_file()
    assert not (folder / "0036").exists()  # loose, not an archive group
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["speed_tuning"]["charts"][PATH]["set"] == 2.0
    assert is_loose_chart_mod(folder) and not is_chart_mod(folder)
    assert set(read_chart_mod(folder).charts) == {PATH, BASIC}

    summary = speed_mod_summary(folder)
    assert summary.factors[PATH] == SpeedFactors(2.0, {"attack": 3.0}).to_data()
    assert "changed together with" in summary.charts[BASIC]
    index = _index(tmp_path, [stored(PATH, SHIPPED[PATH]), stored(BASIC, SHIPPED[BASIC])])
    reopened = read_speed_set(index, _read, PATH, mod_folder=folder)
    assert reopened.factors.set == 2.0 and reopened.factors.kinds == {"attack": 3.0}


def test_leaving_the_speed_line_out_saves_nothing(tmp_path):
    group = speed_edit_group([_entry()], SHIPPED.get)
    outcome = _save(tmp_path, [group], include=())
    assert not outcome.saved and "Nothing is selected" in outcome.problems[0]


def test_transforms_apply_after_the_operation_replay(monkeypatch, tmp_path):
    """build_for_operations hands the replayed chart to the transform, not the shipped one."""

    from tools.placement_studio import packaging

    replayed = plan_speed_edits(SHIPPED[PATH], PATH, SpeedFactors(1.0, {"attack": 1.5})).edited
    seen = {}

    class _Verdict:
        blocked = needs_confirmation = False
        summary = None

    class _Isolated:
        def preview(self):
            return {PATH: replayed}

        def original_bytes(self, _path):
            return SHIPPED[PATH]

        def to_plan(self, name):
            from tools.placement_studio.ops import Plan

            return Plan(name=name)

    class _Session:
        def isolated_session(self, _ids):
            return _Isolated()

        def operations(self):
            return []

    monkeypatch.setattr("tools.placement_studio.preflight.run_preflight", lambda *a, **k: _Verdict())
    monkeypatch.setattr("tools.placement_studio.preflight.operation_manifest", lambda *a, **k: {})

    def fake_build_all(plan, files, metadata, **options):
        seen.update(files=files, options=options)
        return ["built"]

    monkeypatch.setattr(packaging, "build_all", fake_build_all)
    transform = ChartTransform(PATH, SHIPPED[PATH], (lambda data: data + b"",
                                                       speed_edit_group([_entry(SpeedFactors(1.0, {"attack": 2.0}))],
                                                                        SHIPPED.get).transforms[PATH].steps[0]))
    results, _verdict = packaging.build_for_operations(
        _Session(), ["op"], packaging.PackageMetadata(name="x"), out_root=tmp_path,
        file_transforms={PATH: transform}, manifest_json_extra={"speed_tuning": {"charts": {}}})
    assert results == ["built"]
    assert _rates(seen["files"][PATH]) == [3.0]
    assert seen["options"]["shipped_paths"] == (PATH,)
    assert seen["options"]["manifest_json_extra"] == {"speed_tuning": {"charts": {}}}


def test_the_draft_survives_a_restart_and_a_bad_file_is_kept(tmp_path):
    path = tmp_path / "draft.json"
    draft = MotionModDraft.load(path)
    calls = []
    draft.subscribe(lambda: calls.append(1))
    draft.set_speed(PATH, "Sword", SpeedFactors(2.0), [BASIC])
    assert calls == [1] and path.is_file()

    again = MotionModDraft.load(path)
    assert [(entry.path, entry.factors.set, entry.linked) for entry in again.speed_entries()] == [(PATH, 2.0, (BASIC,))]

    again.set_speed(PATH, "Sword", SpeedFactors())  # back at 1x leaves the queue
    assert again.empty and not path.exists()

    path.write_text("{not json", encoding="utf-8")
    broken = MotionModDraft.load(path)
    assert broken.load_error and broken.path is None
    broken.set_speed(PATH, "Sword", SpeedFactors(2.0))
    assert path.read_text(encoding="utf-8") == "{not json"  # never overwritten


def test_a_draft_from_another_version_is_left_alone(tmp_path):
    path = tmp_path / "draft.json"
    path.write_text(json.dumps({"schema": 99, "speed": []}), encoding="utf-8")
    assert "another version" in MotionModDraft.load(path).load_error
    path.write_text(json.dumps({"schema": 1, "speed": [{"path": PATH, "factors": {"kinds": {"nope": 2}}}]}),
                    encoding="utf-8")
    partial = MotionModDraft.load(path)
    assert partial.empty and "could not be restored" in partial.load_error


def test_a_real_retime_speed_and_a_combat_edit_compose_on_one_chart(tmp_path):
    """The carry hand-off retime (an operation), a speed set and a timeline edit all land on one .paac."""

    from cdmw.core.action_chart_binary import decode_action_chart
    from cdmw.services.motion_mod_compose import COMBAT_GROUP_KEY, combat_edit_group
    from cdmw.services.motion_mod_draft import CombatDraftEntry
    from tests.test_placement_studio_carry_timing import CHART, PreflightAndSaveTests, chart_bytes
    from tests.test_placement_studio_operations import FILES, _Baseline

    edits, operation = PreflightAndSaveTests._edits(None)
    shipped = {CHART: chart_bytes()}
    speed = speed_edit_group([SpeedDraftEntry(CHART, "Two-hand", SpeedFactors(1.5))], shipped.get)
    combat = combat_edit_group([CombatDraftEntry(CHART, "Two-hand", (
        {"type": "value", "field": "animation.end_time", "value": 1.75, "animation": 0, "item": 0},))], shipped.get)
    request = save_mod.SaveRequest(name="All three", folder=tmp_path / "out",
                                   include=(operation.operation_id, SPEED_GROUP_KEY, COMBAT_GROUP_KEY))
    outcome = save_mod.save_mod(edits, request, baseline=_Baseline({**FILES, CHART: chart_bytes()}),
                                chart_groups=[speed, combat])
    assert outcome.saved, outcome.problems
    folder = outcome.results[0].root
    written = (folder / CHART).read_bytes()
    chart = decode_action_chart(written, virtual_path=CHART)
    assert chart.animations[0].events[0].begin == pytest.approx(0.4)  # the retime
    assert chart.action_speed_rate == pytest.approx(1.5)  # the speed set
    assert chart.animations[0].end_time == pytest.approx(1.75)  # the combat edit
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest) >= {"speed_tuning", "combat_edits"}


def test_combat_edits_persist_replace_the_same_target_and_refuse_bad_shapes(tmp_path):
    from cdmw.services.motion_mod_draft import check_combat_edit

    path = tmp_path / "draft.json"
    draft = MotionModDraft.load(path)
    draft.add_combat_edit(PATH, "Sword", {"type": "event", "field": "begin", "value": 0.2, "animation": 1, "event": 0})
    draft.add_combat_edit(PATH, "Sword", {"type": "event", "field": "begin", "value": 0.3, "animation": 1, "event": 0})
    draft.add_combat_edit(PATH, "Sword", {"type": "value", "field": "speed.rate", "value": 2.0, "animation": 0})
    again = MotionModDraft.load(path)
    edits = again.combat_entries()[0].edits
    assert [(edit["field"], edit["value"]) for edit in edits] == [("begin", 0.3), ("speed.rate", 2.0)]
    for bad in ({"type": "move"}, {"type": "value"}, {"type": "value", "field": "x", "value": [1]}):
        with pytest.raises(SpeedTuningError):
            check_combat_edit(bad)
    again.clear_combat()
    assert again.empty and not path.exists()


def test_blend_edits_persist_compose_and_save(tmp_path, monkeypatch):
    import struct

    from cdmw.services.motion_mod_compose import BLEND_GROUP_KEY, blend_edit_group, blend_group_summary
    from tests.test_motionblending_writer import fake as _fake  # noqa: F401 - the fixture's body

    data, _state = _fake.__wrapped__(monkeypatch)
    path = "character/binary/motionblending/phm/sword_move.motionblending"
    draft = MotionModDraft.load(tmp_path / "draft.json")
    draft.add_blend_edit(path, "sword_move", {"owner": "<root>", "member": "_animationScale", "value": 1.5})
    draft.add_blend_edit(path, "sword_move", {"owner": "<root>", "member": "_animationScale", "value": 2.0})
    entries = MotionModDraft.load(tmp_path / "draft.json").blend_entries()
    assert [edit["value"] for edit in entries[0].edits] == [2.0]
    assert blend_group_summary(entries).title == "Blend space: sword_move"
    group = blend_edit_group(entries, {path: data}.get)
    out = group.transforms[path].apply(None)
    assert struct.unpack_from("<f", out, 0)[0] == 2.0 and out[4:] == data[4:]
    outcome = save_mod.save_mod(None, save_mod.SaveRequest(name="Blend", folder=tmp_path / "out",
                                                           include=(BLEND_GROUP_KEY,)), chart_groups=[group])
    assert outcome.saved, outcome.problems
    assert (outcome.results[0].root / path).read_bytes() == out


def test_resource_combat_edit_validates_composes_and_undoes(tmp_path):
    from cdmw.core.action_chart_binary import decode_action_chart
    from cdmw.services.motion_mod_compose import combat_edit_group
    from cdmw.services.motion_mod_draft import check_combat_edit
    from tests.test_placement_studio_carry_timing import CHART, chart_bytes

    bad = {"type": "resource", "animation": 0}
    with pytest.raises(SpeedTuningError):
        check_combat_edit(bad)

    custom_rel = "1_pc/1_phm/custom_draw.paa"
    draft = MotionModDraft.load(tmp_path / "draft.json")
    draft.add_combat_edit(CHART, "Two-hand", {"type": "resource", "animation": 0, "clip": custom_rel})
    group = combat_edit_group(draft.combat_entries(), {CHART: chart_bytes()}.get)
    composed = group.transforms[CHART].apply(None)
    redecoded = decode_action_chart(composed, virtual_path=CHART)
    assert redecoded.clip_name(redecoded.animations[0]) == custom_rel

    assert draft.undo_combat_edit(CHART) is True
    assert not draft.combat_entries()
