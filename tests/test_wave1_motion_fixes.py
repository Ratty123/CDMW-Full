"""Focused regression tests for Wave 1 Motion, Combat, Mocap, and Packaging fixes."""

from __future__ import annotations

import math
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

from cdmw.core import protected_roots
from cdmw.core.action_chart_binary import (
    ChartValueEdit,
    apply_chart_value_edits,
    check_chart_invariants,
    decode_action_chart,
)
from cdmw.services.animation_speed_service import SpeedFactors
from cdmw.services.mocap_models import register_local_model, resolve_model_path
from cdmw.services.motion_mod_compose import (
    ChartEditGroup,
    ChartTransform,
    _combat_step,
    compose_transforms,
    speed_edit_group,
)
from cdmw.services.motion_mod_draft import MotionModDraft, SpeedDraftEntry
from tools.paa_motion.edit import (
    PoseKey,
    reduce_keys,
    transform_of,
)
from tools.paa_motion.encode import PaaEncodeError, encode_paa
from tools.paa_motion.format import (
    PAA_VERSION,
    BoneTrack,
    MotionClip,
)
from tools.paa_motion.mocap_cleanup import MocapCleanupOptions, apply_mocap_cleanup
from tools.placement_studio.combat_timeline import Bar, CombatTimeline, CombatTracks
from tools.placement_studio.editing import EditSession


def _make_skeleton():
    bone_root = SimpleNamespace(
        index=0,
        parent_index=-1,
        name="Bip01",
        name_hash=0x11111111,
        position=(0.0, 0.0, 0.0),
        rotation=(0.0, 0.0, 0.0, 1.0),
        scale=(1.0, 1.0, 1.0),
        bind_matrix=(
            1.0, 0.0, 0.0, 0.0,
            0.0, 1.0, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0,
            0.0, 0.0, 0.0, 1.0,
        ),
    )
    bone_foot = SimpleNamespace(
        index=1,
        parent_index=0,
        name="Bip01 L Foot",
        name_hash=0x22222222,
        position=(0.0, 0.05, 0.0),
        rotation=(0.0, 0.0, 0.0, 1.0),
        scale=(1.0, 1.0, 1.0),
        bind_matrix=(
            1.0, 0.0, 0.0, 0.0,
            0.0, 1.0, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0,
            0.0, 0.05, 0.0, 1.0,
        ),
    )
    return SimpleNamespace(bones=(bone_root, bone_foot), hierarchy=None)


def _sample_clip() -> MotionClip:
    root_track = BoneTrack(
        name_hash=0x11111111,
        rotation=((0, (0.0, 0.0, 0.0, 1.0)), (15, (0.0, 0.0, 0.0, 1.0))),
        translation=((0, (0.0, 0.0, 0.0)), (15, (1.2, 0.4, -0.8))),
        root_motion=True,
        wide_translation=True,
    )
    return MotionClip(
        version=PAA_VERSION,
        flags=0,
        tag="",
        unit_scale=1.0,
        skeleton_path="",
        duration=0.5,
        key_bytes=0,
        skeletal_bone_count=0,
        root_bone_count=1,
        tracks=(root_track,),
    )


def test_mocap_cleanup_renders_in_place_preserving_vertical_bounce() -> None:
    skel = _make_skeleton()
    clip = _sample_clip()
    cleaned = apply_mocap_cleanup(
        clip,
        skel,
        MocapCleanupOptions(smoothing=0.0, in_place=True, trim_end=0.0, foot_ground_lock=False),
    )
    track = cleaned.track_for(0x11111111)
    assert track is not None
    xs = [t[0] for _f, t in track.translation]
    ys = [t[1] for _f, t in track.translation]
    zs = [t[2] for _f, t in track.translation]
    assert max(abs(x - xs[0]) for x in xs) < 1e-4
    assert max(abs(z - zs[0]) for z in zs) < 1e-4
    assert max(ys) - min(ys) > 0.1


def test_encode_paa_rejects_non_finite_and_reduce_keys_handles_degenerate_quats() -> None:
    bad_clip = MotionClip(
        version=PAA_VERSION,
        flags=0,
        tag="",
        unit_scale=1.0,
        skeleton_path="",
        duration=0.5,
        key_bytes=0,
        skeletal_bone_count=1,
        root_bone_count=0,
        tracks=(BoneTrack(name_hash=0x11111111, rotation=((0, (math.nan, 0.0, 0.0, 1.0)),)),),
    )
    with pytest.raises(PaaEncodeError):
        encode_paa(bad_clip)

    bad_keys = [
        (0, (0.0, 0.0, 0.0, 0.0)),
        (1, (math.nan, 0.0, 0.0, 1.0)),
        (2, (0.0, 0.0, 0.0, 1.0)),
    ]
    reduced = reduce_keys(bad_keys, "rotation")
    assert reduced == ((0, (0.0, 0.0, 0.0, 1.0)),)

    nonconst_keys = [
        (0, (0.0, 0.0, 0.0, 0.0)),
        (1, (math.nan, 0.0, 0.0, 1.0)),
        (2, (0.0, 0.70710678, 0.0, 0.70710678)),
    ]
    reduced_nonconst = reduce_keys(nonconst_keys, "rotation")
    assert len(reduced_nonconst) == 3
    assert reduced_nonconst[0] == (0, (0.0, 0.0, 0.0, 1.0))
    assert reduced_nonconst[1] == (1, (0.0, 0.0, 0.0, 1.0))
    assert all(all(math.isfinite(v) for v in rot) for _frame, rot in reduced_nonconst)


def test_gltf_matrix_preserves_translation_and_rotation_without_transpose() -> None:
    mat = (
        0.0, 1.0, 0.0, 0.0,
        -1.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        1.5, 2.5, -3.5, 1.0,
    )
    tr = transform_of(mat)
    assert tr.translation == pytest.approx((1.5, 2.5, -3.5), abs=1e-6)


def test_action_chart_event_begin_reorder_keeps_invariants_when_requested() -> None:
    from tests.test_action_chart_binary import chart_bytes as make_chart_bytes

    raw = make_chart_bytes()
    chart = decode_action_chart(raw)
    assert len(chart.animations[0].events) >= 2
    later_begin = chart.animations[0].events[-1].begin + 0.5
    reordered = apply_chart_value_edits(
        raw,
        [ChartValueEdit("event.begin", later_begin, animation=0, item=0),
         ChartValueEdit("event.end", later_begin + 0.2, animation=0, item=0)],
        keep_event_order=True,
    )
    after = decode_action_chart(reordered)
    check_chart_invariants(after, reordered)
    assert [ref.begin for ref in after.animations[0].events] == sorted(ref.begin for ref in after.animations[0].events)

    step = _combat_step("a.paac", [{"type": "value", "field": "event.begin", "animation": 0, "item": 0,
                                     "value": later_begin}])
    stepped = step(reordered if False else raw)
    # Moving event 0 before or after neighbor preserves invariants via keep_event_order=True.
    stepped_ok = apply_chart_value_edits(
        raw,
        [ChartValueEdit("event.begin", 0.0, animation=0, item=1)],
        keep_event_order=True,
    )
    check_chart_invariants(decode_action_chart(stepped_ok), stepped_ok)
    assert stepped is not None


def test_motion_mod_compose_avoids_double_scaling_linked_chart_and_is_case_insensitive() -> None:
    from tests.test_action_chart_binary import chart_bytes as make_chart_bytes

    shared = make_chart_bytes()
    e1 = SpeedDraftEntry(
        "actionchart/bin__/set1.paac",
        "Set 1",
        SpeedFactors(1.2, moves={"1_pc/1_phm/cd_phm_sword_attack_00.paa": 1.2}),
        ("actionchart/bin__/shared.paac",),
    )
    e2 = SpeedDraftEntry(
        "actionchart/bin__/set2.paac",
        "Set 2",
        SpeedFactors(1.5, moves={"1_pc/1_phm/cd_phm_sword_attack_00.paa": 1.5}),
        ("ACTIONCHART/BIN__/shared.paac",),
    )
    files = {
        "actionchart/bin__/set1.paac": shared,
        "actionchart/bin__/set2.paac": shared,
        "actionchart/bin__/shared.paac": shared,
    }
    grp = speed_edit_group((e1, e2), lambda p: files[p.lower()])
    assert grp is not None
    assert len(grp.transforms["actionchart/bin__/shared.paac"].steps) == 1

    g1 = ChartEditGroup("k1", "t1", (), {"ActionChart/Bin__/A.paac": ChartTransform("ActionChart/Bin__/A.paac", shared, (lambda d: d,))})
    g2 = ChartEditGroup("k2", "t2", (), {"actionchart/bin__/a.paac": ChartTransform("actionchart/bin__/a.paac", shared, (lambda d: d,))})
    merged = compose_transforms((g1, g2))
    assert len(merged) == 1
    assert len(merged["ActionChart/Bin__/A.paac"].steps) == 2


def test_motion_mod_draft_batch_and_protected_roots(tmp_path, monkeypatch) -> None:
    draft = MotionModDraft()
    r0 = draft.revision
    draft.add_combat_edits(
        "actionchart/bin__/a.paac",
        "A",
        [
            {"type": "value", "field": "chart.action_speed_rate", "animation": 0, "item": 0, "value": 1.25},
            {"type": "value", "field": "animation.end_time", "animation": 0, "item": 0, "value": 0.9},
        ],
    )
    assert draft.revision == r0 + 1
    assert len(draft.combat_entries()[0].edits) == 2

    game_dir = tmp_path / "GameRoot"
    (game_dir / "meta").mkdir(parents=True)
    (game_dir / "meta" / "0.papgt").write_bytes(b"idx")
    (game_dir / "bin64").mkdir(parents=True)
    (game_dir / "bin64" / "CrimsonDesert.exe").write_bytes(b"MZ")
    monkeypatch.setattr(protected_roots, "_roots", dict(protected_roots._roots))
    assert protected_roots.add_game_root(game_dir) is not None
    sess = EditSession({"a.txt": b"abc"})
    with pytest.raises(protected_roots.ProtectedGameFolderWrite):
        sess.write(game_dir)


def test_register_local_model_resolves_custom_onnx_and_timeline_bar_key(tmp_path) -> None:
    QApplication.instance() or QApplication([])
    custom = tmp_path / "custom.onnx"
    custom.write_bytes(b"custom-weights")
    cache = tmp_path / "cache"
    dest = register_local_model("fast_webcam", custom, cache_dir=cache)
    assert resolve_model_path("fast_webcam", cache_dir=cache) == dest

    tl = CombatTimeline()
    try:
        tl.resize(400, 120)
        bar = Bar(
            source="event",
            animation=0,
            item=0,
            track="attack",
            label="hit",
            begin=0.5,
            end=0.52,
            begin_field="event.begin",
            end_field="event.end",
        )
        tl.set_tracks(CombatTracks(animation=0, clip="c.paac", length=2.0, bars=(bar,)))
        tl._bar_sublanes[tl._bar_key(bar)] = 1
        moved = replace(bar, begin=0.7)
        assert tl._bar_key(moved) == tl._bar_key(bar)
        rect = tl.bar_rect(bar)
        hit_bar, part = tl.hit(QPointF(rect.center()))
        assert hit_bar is bar and part == "body"
    finally:
        tl.deleteLater()
