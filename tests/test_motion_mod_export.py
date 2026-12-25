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


def test_a_saved_mod_records_the_games_own_files_so_an_update_of_the_game_is_noticed(tmp_path, monkeypatch):
    """Patch Health called every mod from Motion & Combat stale, because nothing was recorded."""
    from cdmw.core.mod_compatibility import game_identity, read_compatibility

    game = tmp_path / "game"
    (game / "meta").mkdir(parents=True)
    (game / "bin64").mkdir()
    (game / "meta" / "0.paver").write_bytes(b"\x01\x00\x05\x00\x01\x00\x00\x00\x00\x00")
    (game / "bin64" / "CrimsonDesert.exe").write_bytes(b"MZ")
    monkeypatch.setenv("CDMW_PS_GAME_ROOT", str(game))
    bones = "character/binary__/driven.pab"
    outcome = save_mod.save_mod(
        None, save_mod.SaveRequest(name="Both", folder=tmp_path / "out",
                                   include=(SPEED_GROUP_KEY, save_mod.DRIVEN_BONES)),
        chart_groups=[speed_edit_group([_entry()], SHIPPED.get)],
        other_files={save_mod.DRIVEN_BONES: {bones: b"MINE"}}, originals={bones: b"SHIPPED"})
    assert outcome.saved, outcome.problems
    recorded = read_compatibility(outcome.results[0].root)
    assert {path.lower(): data for path, data in recorded.originals.items()} == {
        PATH.lower(): SHIPPED[PATH], bones: b"SHIPPED"}
    assert recorded.target_game == game_identity(game)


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


def test_window_slide_then_edge_retime_coalesces_without_inverting_start_end(tmp_path):
    from cdmw.services.motion_mod_compose import combat_edit_group, draft_chart_view

    data = chart_bytes()
    draft_path = tmp_path / "draft.json"
    draft = MotionModDraft.load(draft_path)

    # Slide speed window right to 0.50..0.70, then drag right edge to 0.75.
    draft.add_combat_edits(PATH, "Chart", [
        {"type": "value", "field": "speed.end_time", "value": 0.70, "animation": 0, "item": 0},
        {"type": "value", "field": "speed.start_time", "value": 0.50, "animation": 0, "item": 0},
    ])
    draft.add_combat_edit(PATH, "Chart", {"type": "value", "field": "speed.end_time", "value": 0.75, "animation": 0, "item": 0})

    # Also test just_time window slide left then left-edge retime.
    draft.add_combat_edits(PATH, "Chart", [
        {"type": "value", "field": "just_time.start_time", "value": 0.05, "animation": 0, "item": 0},
        {"type": "value", "field": "just_time.end_time", "value": 0.25, "animation": 0, "item": 0},
    ])
    draft.add_combat_edit(PATH, "Chart", {"type": "value", "field": "just_time.start_time", "value": 0.08, "animation": 0, "item": 0})

    reloaded = MotionModDraft.load(draft_path)
    composed = draft_chart_view(data, PATH, reloaded.combat_entries()[0])
    group = combat_edit_group(reloaded.combat_entries(), {PATH: data}.get)
    assert group.transforms[PATH].apply(None) == composed


def test_event_payload_edits_respect_event_begin_reorder_barriers(tmp_path, monkeypatch):
    import struct
    from cdmw.core.action_chart_binary import FRAME_EVENT_KINDS, FRAME_EVENT_SIZES, decode_action_chart, event_sound_keys
    from cdmw.services.motion_mod_compose import draft_chart_view
    from tests import test_action_chart_binary as fixtures

    sound = FRAME_EVENT_KINDS.index("SoundEvent")
    s0 = bytearray(FRAME_EVENT_SIZES[sound])
    struct.pack_into("<5H", s0, 0, sound, 0, 0, 0x100, 0xFFFF)
    struct.pack_into("<I", s0, 196, 0x1111)
    s1 = bytearray(FRAME_EVENT_SIZES[sound])
    struct.pack_into("<5H", s1, 0, sound, 0, 0, 0x100, 0xFFFF)
    struct.pack_into("<I", s1, 196, 0x2222)
    monkeypatch.setattr(fixtures, "frame_events", lambda: bytes(s0) + bytes(s1))
    data = bytearray(fixtures.chart_bytes())
    chart = decode_action_chart(bytes(data))
    first, second = chart.animations[0].events
    struct.pack_into("<ffI", data, first.offset, 0.1, -1.0, 0)
    struct.pack_into("<ffI", data, second.offset, 0.3, -1.0, len(s0) // 4)
    shipped = bytes(data)

    draft = MotionModDraft.load(tmp_path / "draft.json")
    draft.add_combat_edit(PATH, "Sword", {"type": "event", "field": "event key", "value": 0xAAAA, "animation": 0, "event": 0, "only_this": True})
    draft.add_combat_edit(PATH, "Sword", {"type": "value", "field": "event.begin", "value": 0.5, "animation": 0, "item": 0})
    draft.add_combat_edit(PATH, "Sword", {"type": "event", "field": "event key", "value": 0xBBBB, "animation": 0, "event": 0, "only_this": True})

    out = draft_chart_view(shipped, PATH, draft.combat_entries()[0])
    redecoded = decode_action_chart(out, virtual_path=PATH)
    from cdmw.core.action_chart_binary import frame_event_at
    keys = [event_sound_keys(out, frame_event_at(redecoded, out, ref))[0].key for ref in redecoded.animations[0].events]
    assert keys == [0xBBBB, 0xAAAA]


def test_speed_edit_group_composes_disjoint_clips_on_shared_linked_chart_and_skips_unchanged():
    other = "actionchart/bin__/upperaction/1_pc/1_phm/other_upper.paac"
    shared = {PATH: chart_bytes(), BASIC: chart_bytes(), other: chart_bytes()}

    group = speed_edit_group(
        [
            SpeedDraftEntry(PATH, "Sword", SpeedFactors(1.0, {"attack": 2.0}), (BASIC,)),
            SpeedDraftEntry(other, "Other", SpeedFactors(1.0, {"guard": 1.5}), (BASIC,)),
        ],
        shared.get,
    )
    assert BASIC in group.transforms
    assert _rates(group.transforms[BASIC].apply(None), BASIC) == [2.0]

    # Whole-set only (no clip factors) has no per-clip changes for linked chart BASIC, so BASIC is skipped.
    set_only = speed_edit_group(
        [SpeedDraftEntry(PATH, "Sword", SpeedFactors(2.0), (BASIC,))],
        shared.get,
    )
    assert BASIC not in set_only.transforms
    assert BASIC not in set_only.manifest["speed_tuning"]["charts"]


def test_draft_partial_load_failure_preserves_file_and_commit_rolls_back_on_oserror(tmp_path, monkeypatch):
    from cdmw.core import atomic_file

    path = tmp_path / "draft.json"
    bad_payload = {
        "schema": 1,
        "speed": [
            {"path": PATH, "factors": {"set": 1.5}},
            {"path": "broken.paac", "factors": {"kinds": {"bad_kind": 2}}},
        ],
    }
    raw = json.dumps(bad_payload)
    path.write_text(raw, encoding="utf-8")
    partial = MotionModDraft.load(path)
    assert partial.load_error and partial.path is None
    partial.set_speed(BASIC, "Basic", SpeedFactors(2.0))
    assert path.read_text(encoding="utf-8") == raw

    draft = MotionModDraft.load(tmp_path / "clean.json")
    draft.set_speed(PATH, "Sword", SpeedFactors(1.5))
    rev_before = draft.revision
    monkeypatch.setattr(atomic_file, "atomic_write_text", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        draft.set_speed(BASIC, "Basic", SpeedFactors(2.0))
    assert draft.revision == rev_before
    assert BASIC.lower() not in draft.speed


def test_carry_retime_and_combat_structural_edit_compose_on_same_chart(tmp_path):
    from cdmw.core.action_chart_binary import decode_action_chart
    from cdmw.services.motion_mod_compose import COMBAT_GROUP_KEY, combat_edit_group
    from cdmw.services.motion_mod_draft import CombatDraftEntry
    from tests.test_placement_studio_carry_timing import CHART, chart_bytes
    from tests.test_placement_studio_operations import FILES, _Baseline
    from tools.placement_studio import carry_timing
    from tools.placement_studio.editing import EditSession, OperationScope
    from tools.placement_studio.editing_operations import OP_RETIME_EVENTS

    shipped = chart_bytes()
    edits = EditSession({**FILES, CHART: shipped})
    scope = OperationScope(kind=OP_RETIME_EVENTS, model="1_phm", allowed_chart_events=(carry_timing.event_key(CHART, 0, 0),))
    with edits.begin_operation(scope, label="Timing") as handle:
        # Move event 0 past event 1 (creating unsorted begin order in EditSession).
        handle.retime_event(CHART, 0, 0, 0.95)
    operation = edits.latest_operation()

    combat = combat_edit_group(
        [CombatDraftEntry(CHART, "Two-hand", ({"type": "structure", "op": "duplicate_event", "animation": 0, "item": 0},))],
        {CHART: shipped}.get,
    )
    request = save_mod.SaveRequest(name="Retime + Dup", folder=tmp_path / "out", include=(operation.operation_id, COMBAT_GROUP_KEY))
    outcome = save_mod.save_mod(edits, request, baseline=_Baseline({**FILES, CHART: shipped}), chart_groups=[combat])
    assert outcome.saved, outcome.problems
    redecoded = decode_action_chart((outcome.results[0].root / CHART).read_bytes(), virtual_path=CHART)
    assert len(redecoded.animations[0].events) == 4


def test_the_shown_chart_is_the_same_however_the_edits_came_in(monkeypatch):
    """`_DraftChartViews` keeps the bytes between edits; adding, undoing and changing one must not show."""

    from cdmw.services import motion_mod_compose as compose

    data = SHIPPED[PATH]
    edits = [
        {"type": "value", "field": "event.end", "value": 0.7, "animation": 0, "item": 1},
        {"type": "value", "field": "event.begin", "value": 0.2, "animation": 0, "item": 1},
        {"type": "value", "field": "event.begin", "value": 0.4, "animation": 0, "item": 0},
        {"type": "resource", "animation": 0, "clip": "character/anim/other.paa"},
        {"type": "value", "field": "event.end", "value": 0.9, "animation": 0, "item": 0},
    ]

    def fresh(chosen):
        return compose._combat_step(PATH, chosen)(data)

    views = compose._DraftChartViews()
    changed = [*edits[:2], dict(edits[2], value=0.5), *edits[3:]]
    for chosen in ([], edits[:1], edits[:2], edits[:3], edits[:4], edits, edits[:4], edits[:2], changed, edits[1:], edits):
        assert views.view(data, PATH, tuple(chosen)) == fresh(chosen), len(chosen)

    applied = []
    apply_group = compose._apply_combat_group
    monkeypatch.setattr(compose, "_apply_combat_group",
                        lambda *args: applied.append(len(args[2])) or apply_group(*args))
    views.view(data, PATH, (*edits, {"type": "resource", "animation": 1, "clip": "character/anim/other.paa"}))
    assert len(applied) == 2  # the last run, which could have grown, and the new edit; not all before them
