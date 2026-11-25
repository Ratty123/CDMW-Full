"""Tier B: structural edits of action charts (frame events and windows), proven by invariants.

Synthetic charts from `test_action_chart_binary`. The `real_game` gate checks the invariants on
every shipped chart and samples, per chart, a mid-buffer delete of a singly used event (the
relocation path), a delete of one instance of a shared event, a duplicate/delete round trip,
and window insert/delete in an animation with later non-empty arrays; after each one the
canonical dump may differ only at the target.
"""

from __future__ import annotations

import struct
from collections import Counter

import pytest

from cdmw.core.action_chart_binary import (
    BRANCH_STRUCTURE_REFUSAL,
    FRAME_EVENT_KINDS,
    STRUCTURAL_WINDOW_ARRAYS,
    ActionChartError,
    chart_canonical,
    check_chart_invariants,
    decode_action_chart,
    delete_branch,
    delete_frame_event,
    delete_window,
    duplicate_branch,
    duplicate_frame_event,
    duplicate_window,
    frame_event_at,
    insert_branch,
    insert_frame_event,
    insert_window,
    walk_frame_events,
)
from tests import test_action_chart_binary as fixtures
from tests.test_combat_payload_codecs import _event

ATTACK = FRAME_EVENT_KINDS.index("Attack")
TIMESCALE = FRAME_EVENT_KINDS.index("TimeScale")


@pytest.fixture
def chart_data(monkeypatch):
    """Animation 0: Attack (dword 0, shared with animation 1) and TimeScale (only animation 0)."""

    attack = _event(ATTACK, **{"attack id": 7})
    scale = _event(TIMESCALE, **{"float +12": 0.25})
    monkeypatch.setattr(fixtures, "frame_events", lambda: attack + scale)
    data = bytearray(fixtures.chart_bytes())
    chart = decode_action_chart(bytes(data))
    struct.pack_into("<I", data, chart.animations[0].events[1].offset + 8, len(attack) // 4)
    return bytes(data)


def test_the_fixture_and_its_edits_keep_every_invariant(chart_data):
    chart = decode_action_chart(chart_data)
    check_chart_invariants(chart, chart_data)
    broken = bytearray(chart_data)
    struct.pack_into("<I", broken, chart.animations[0].events[0].offset + 8, 1)  # points inside an event
    with pytest.raises(ActionChartError, match="inside events"):
        check_chart_invariants(decode_action_chart(bytes(broken)), bytes(broken))


def test_duplicate_appends_the_event_and_orders_the_instance(chart_data):
    out = duplicate_frame_event(chart_data, 0, 1, begin=0.05, end=-1)
    chart = decode_action_chart(out)
    begins = [ref.begin for ref in chart.animations[0].events]
    assert begins == sorted(begins) and len(begins) == 3
    assert [ref.sequence for ref in chart.animations[0].events] == [0, 1, 2]
    new = next(ref for ref in chart.animations[0].events if abs(ref.begin - 0.05) < 1e-6)
    assert new.begin == pytest.approx(0.05) and new.end == -1 and new.condition == 0x1FFFF
    assert frame_event_at(chart, out, new).kind == TIMESCALE
    assert len(out) == len(chart_data) + 32 + 20


def test_insert_copies_an_event_from_another_animation(chart_data):
    out = insert_frame_event(chart_data, 1, 0, 1, begin=0.5, end=0.6)
    chart = decode_action_chart(out)
    assert [frame_event_at(chart, out, ref).kind for ref in chart.animations[1].events] == [ATTACK, TIMESCALE]


def test_deleting_a_shared_instance_keeps_the_event_and_a_single_one_relocates(chart_data):
    before = decode_action_chart(chart_data)
    shared = delete_frame_event(chart_data, 1, 0)  # the Attack stays: animation 0 still uses it
    after = decode_action_chart(shared)
    assert len(after.animations[1].events) == 0 and after.frame_event_buffer.size == before.frame_event_buffer.size

    # Deleting the shared Attack from both moves its bytes out and the TimeScale down by 4 dwords.
    gone = delete_frame_event(delete_frame_event(chart_data, 1, 0), 0, 0)
    chart = decode_action_chart(gone)
    assert chart.frame_event_buffer.size == before.frame_event_buffer.size - 16
    assert chart.animations[0].events[0].dword_offset == 0
    assert frame_event_at(chart, gone, chart.animations[0].events[0]).kind == TIMESCALE
    canonical_before, canonical_after = chart_canonical(before, chart_data), chart_canonical(chart, gone)
    assert canonical_after["animations"][0][2] == canonical_before["animations"][0][2][1:]


def test_duplicate_then_delete_is_the_shipped_chart(chart_data):
    out = duplicate_frame_event(chart_data, 0, 1)
    chart = decode_action_chart(out)
    last = max(range(3), key=lambda i: chart.animations[0].events[i].dword_offset)
    assert delete_frame_event(out, 0, last) == chart_data


def test_windows_insert_and_delete_shift_the_later_arrays(chart_data):
    chart = decode_action_chart(chart_data)
    # animationSpeedInfoArray (slot 1) has justTimeFrameTagInfo (slot 10) after it, non-empty.
    out = duplicate_window(chart_data, 0, "speed", 0, start=0.5, end=0.9)
    after = decode_action_chart(out)
    assert after.animations[0].array("animationSpeedInfoArray").count == 2
    assert after.animations[0].array("justTimeFrameTagInfo").count == 1
    check_chart_invariants(after, out)
    before_dump, after_dump = chart_canonical(chart, chart_data), chart_canonical(after, out)
    assert before_dump["animations"][1] == after_dump["animations"][1]
    assert after_dump["animations"][0][1]["justTimeFrameTagInfo"] == before_dump["animations"][0][1]["justTimeFrameTagInfo"]
    assert delete_window(out, 0, "speed", 1) == chart_data
    moved = insert_window(chart_data, 1, "parry", 0, 0)  # a window copied to another animation
    assert decode_action_chart(moved).animations[1].array("justTimeFrameTagInfo").count == 1


@pytest.mark.parametrize(("call", "message"), [
    (lambda d: delete_frame_event(d, 0, 9), "no frame event 9"),
    (lambda d: duplicate_frame_event(d, 5, 0), "animation 5 does not exist"),
    (lambda d: duplicate_frame_event(d, 0, 0, begin=2.0, end=1.0), "end before it begins"),
    (lambda d: duplicate_frame_event(d, 0, 0, begin=-5.0), "between -1 and 3600"),
    (lambda d: insert_window(d, 0, "defence", 0, 0), "no defenceInfoArray record 0"),
    (lambda d: duplicate_window(d, 0, "StumbleOnHitInfoArray", 0), "StumbleOnHitInfoArray"),
    (lambda d: duplicate_window(d, 0, "moveSpeed", 0), "not a window array"),
    (lambda d: duplicate_window(d, 0, "speed", 0, start=0.9, end=0.1), "end before it starts"),
    (lambda d: insert_branch(d), BRANCH_STRUCTURE_REFUSAL[:40]),
    (lambda d: delete_branch(d), BRANCH_STRUCTURE_REFUSAL[:40]),
    (lambda d: duplicate_branch(d), BRANCH_STRUCTURE_REFUSAL[:40]),
])
def test_structural_refusals(chart_data, call, message):
    with pytest.raises(ActionChartError, match=message.replace("(", r"\(")):
        call(chart_data)


def test_an_animation_holds_at_most_255_events(chart_data):
    out = chart_data
    for _ in range(253):
        out = duplicate_frame_event(out, 0, 0)
    with pytest.raises(ActionChartError, match="at most 255"):
        duplicate_frame_event(out, 0, 0)


def test_structural_edits_go_through_the_draft_and_your_mod(tmp_path, chart_data):
    from cdmw.services.motion_mod_compose import COMBAT_GROUP_KEY, combat_edit_group
    from cdmw.services.motion_mod_draft import MotionModDraft
    from tools.placement_studio import save_mod

    path = "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac"
    draft = MotionModDraft.load(tmp_path / "draft.json")
    draft.add_combat_edit(path, "Sword", {"type": "value", "field": "event.begin", "value": 0.2, "animation": 0,
                                          "item": 1})
    draft.add_combat_edit(path, "Sword", {"type": "structure", "op": "delete_event", "animation": 0, "item": 0})
    # Same (field, animation, item) as before the delete, but it names another event now: both stay.
    draft.add_combat_edit(path, "Sword", {"type": "value", "field": "event.begin", "value": 0.3, "animation": 0,
                                          "item": 1 - 1})
    edits = draft.combat_entries()[0].edits
    assert [edit["type"] for edit in edits] == ["value", "structure", "value"]
    assert draft.undo_combat_edit(path) and len(draft.combat_entries()[0].edits) == 2

    group = combat_edit_group(draft.combat_entries(), {path: chart_data}.get)
    out = group.transforms[path].apply(None)
    chart = decode_action_chart(out)
    assert len(chart.animations[0].events) == 1 and chart.animations[0].events[0].begin == pytest.approx(0.2)
    outcome = save_mod.save_mod(None, save_mod.SaveRequest(name="Combat", folder=tmp_path / "out",
                                                           include=(COMBAT_GROUP_KEY,)), chart_groups=[group])
    assert outcome.saved, outcome.problems
    assert (outcome.results[0].root / path).read_bytes() == out


def test_a_structurally_edited_chart_is_not_read_back_as_speed_factors(chart_data):
    from cdmw.services.animation_speed_service import SpeedTuningError, factors_from_charts

    out = duplicate_window(chart_data, 0, "speed", 0)
    with pytest.raises(SpeedTuningError, match="different layout"):
        factors_from_charts(chart_data, out, "actionchart/bin__/upperaction/1_pc/1_phm/sword_upper.paac")


# --- real_game -------------------------------------------------------------------------------


@pytest.mark.real_game
def test_every_shipped_chart_keeps_its_invariants_through_sampled_structural_edits():
    from cdmw.core.archive_extraction import read_archive_entry_data
    from tools.placement_studio import corpus

    if not corpus.game_root().is_dir():
        pytest.skip("needs the installed game")
    done = Counter()
    for _package, entry in corpus._iter_archive_entries(corpus.game_root()):
        path = corpus.normalize_game_path(entry.path)
        if not path.endswith(".paac"):
            continue
        data = read_archive_entry_data(entry)[0]
        chart = decode_action_chart(data, virtual_path=path)
        if chart.frame_event_buffer is None:
            continue
        check_chart_invariants(chart, data)
        done["charts"] += 1
        before = chart_canonical(chart, data)
        users = Counter(ref.dword_offset for a in chart.animations for ref in a.events)
        users.update(ref.dword_offset for ref in chart.child_events)
        single = [(a.index, i) for a in chart.animations for i, ref in enumerate(a.events)
                  if users[ref.dword_offset] == 1 and ref.dword_offset * 4 < chart.frame_event_buffer.size - 400]
        shared = [(a.index, i) for a in chart.animations for i, ref in enumerate(a.events) if users[ref.dword_offset] > 1]
        picks = [(single[len(single) // 2], "single")] if single else []
        picks += [(shared[len(shared) // 2], "shared")] if shared else []
        for (animation, item), kind in picks:
            out = delete_frame_event(data, animation, item, virtual_path=path)
            after_chart = decode_action_chart(out, virtual_path=path)
            walk_frame_events(out, after_chart.frame_event_buffer)
            after = chart_canonical(after_chart, out)
            for index, (left, right) in enumerate(zip(before["animations"], after["animations"])):
                if index == animation:
                    assert left[:2] == right[:2] and left[2][:item] + left[2][item + 1:] == right[2], (path, kind)
                else:
                    assert left == right, (path, kind, index)
            assert before["child"] == after["child"] and before["others"] == after["others"], (path, kind)
            if kind == "single":
                assert after_chart.frame_event_buffer.size < chart.frame_event_buffer.size, path
            else:
                assert after_chart.frame_event_buffer.size == chart.frame_event_buffer.size, path
            done[kind] += 1
        animated = [a for a in chart.animations if a.events]
        if animated:
            target = animated[len(animated) // 2]
            out = duplicate_frame_event(data, target.index, 0, virtual_path=path)
            new = max(range(len(target.events) + 1),
                      key=lambda i: decode_action_chart(out).animations[target.index].events[i].dword_offset)
            assert delete_frame_event(out, target.index, new, virtual_path=path) == data, path
            done["round trip"] += 1
        for window, name in STRUCTURAL_WINDOW_ARRAYS.items():
            def later_filled(info):
                slots = [array.name for array in info.arrays]
                return any(array.count for array in info.arrays[slots.index(name) + 1:])
            holders = [a for a in chart.animations if a.array(name).count and later_filled(a)] or \
                      [a for a in chart.animations if a.array(name).count]
            if not holders:
                continue
            holder = holders[len(holders) // 2]
            out = duplicate_window(data, holder.index, window, 0, virtual_path=path)
            after = chart_canonical(decode_action_chart(out, virtual_path=path), out)
            for index, (left, right) in enumerate(zip(before["animations"], after["animations"])):
                if index == holder.index:
                    assert {k: v for k, v in left[1].items() if k != name} == \
                           {k: v for k, v in right[1].items() if k != name}, (path, window)
                    assert right[1][name] == left[1][name] + (left[1][name][0],) and left[2] == right[2], (path, window)
                else:
                    assert left == right, (path, window, index)
            assert delete_window(out, holder.index, window, holder.array(name).count, virtual_path=path) == data
            done["window " + window] += 1
    assert done["charts"] >= 558 and done["single"] > 300 and done["shared"] > 300, done
    assert done["round trip"] > 450 and done["window speed"] > 400 and done["window defence"] > 300, done
    assert done["window parry"] > 100, done
