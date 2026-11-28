"""Unit tests for Motion & Combat clipping checks, gripping-hand exclusion, and verdicts."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest

from tests.test_placement_studio_operations import BODY, FILES
from tests.test_placement_studio_task_layout import _open_window
from tools.placement_studio.meshes import (
    ClippingReport,
    Mesh,
    gripping_hand_vertex_mask,
    interpret_clipping,
    measure_clipping_with_indices,
    merge,
    weapon_mesh_path,
)
from tools.placement_studio.model import Vec3
from tools.placement_studio.skeleton import IDENTITY_MATRIX, BoneHierarchy, BoneNode
from tools.placement_studio.skinning import SkinnedMesh


def _box_mesh(cx: float, cy: float, cz: float, half: float, *, name: str = "box") -> Mesh:
    verts = tuple(
        Vec3(cx + sx * half, cy + sy * half, cz + sz * half)
        for sx in (-1.0, 1.0)
        for sy in (-1.0, 1.0)
        for sz in (-1.0, 1.0)
    )
    tris = (
        (0, 1, 3), (0, 3, 2),
        (4, 6, 7), (4, 7, 5),
        (0, 4, 5), (0, 5, 1),
        (2, 3, 7), (2, 7, 6),
        (0, 2, 6), (0, 6, 4),
        (1, 5, 7), (1, 7, 3),
    )
    return Mesh(name=name, vertices=verts, triangles=tris)


def _hierarchy() -> BoneHierarchy:
    bones = (
        BoneNode(0, "Bip01 Pelvis", -1, IDENTITY_MATRIX, Vec3(0.0, 0.9, 0.0)),
        BoneNode(1, "Bip01 R Forearm", 0, IDENTITY_MATRIX, Vec3(0.25, 1.0, 0.0)),
        BoneNode(2, "Bip01 R Hand", 1, IDENTITY_MATRIX, Vec3(0.30, 0.85, 0.0)),
        BoneNode(3, "Bip01 R Finger0", 2, IDENTITY_MATRIX, Vec3(0.30, 0.80, 0.02)),
    )
    return BoneHierarchy(bones)


def _skinned_piece(name: str, bone_rows: list[tuple[int, int]], weight_rows: list[tuple[float, float]]) -> SkinnedMesh:
    n = len(bone_rows)
    rest = np.zeros((n, 4), dtype=np.float64)
    rest[:, 3] = 1.0
    bones = np.zeros((n, 4), dtype=np.int32)
    weights = np.zeros((n, 4), dtype=np.float64)
    for i, (b_pair, w_pair) in enumerate(zip(bone_rows, weight_rows)):
        bones[i, :2] = b_pair
        weights[i, :2] = w_pair
    return SkinnedMesh(
        name=name,
        rest=rest,
        faces=np.array([[0, 1, 2]], dtype=np.int32),
        bones=bones,
        weights=weights,
    )


def test_gripping_hand_exclusion_ignores_hand_but_keeps_torso() -> None:
    torso = _box_mesh(0.0, 1.0, 0.0, 0.15, name="torso")
    hand = _box_mesh(0.35, 0.85, 0.0, 0.06, name="hand")
    body = merge([torso, hand], name="body")

    hand_mask = np.zeros(body.vertex_count, dtype=bool)
    hand_mask[torso.vertex_count :] = True

    # Weapon with one point inside the hand box and one clear point outside.
    grip_only = Mesh(
        name="sword",
        vertices=(Vec3(0.35, 0.85, 0.0), Vec3(0.90, 0.85, 0.0)),
        triangles=(),
    )
    report, inside = measure_clipping_with_indices(
        grip_only, body, excluded_body_vertices=hand_mask
    )
    assert report.inside_count == 0
    assert not report.clipping
    assert report.ignored_hand_count == 1
    assert inside == []
    assert report.summary() == "clear of the body (gripping hand ignored)"

    # Weapon with one point in the hand AND one point in the torso: only torso counts.
    both = Mesh(
        name="sword",
        vertices=(Vec3(0.35, 0.85, 0.0), Vec3(0.0, 1.0, 0.0), Vec3(0.90, 0.85, 0.0)),
        triangles=(),
    )
    report_both, inside_both = measure_clipping_with_indices(
        both, body, excluded_body_vertices=hand_mask
    )
    assert report_both.inside_count == 1
    assert report_both.ignored_hand_count == 1
    assert inside_both == [1]
    assert report_both.deepest > 0.1

    # Mismatched mask length (e.g. static proxy fallback) must degrade safely without error.
    report_mismatch, inside_mismatch = measure_clipping_with_indices(
        grip_only, body, excluded_body_vertices=np.array([True, False], dtype=bool)
    )
    assert report_mismatch.inside_count == 1
    assert report_mismatch.ignored_hand_count == 0
    assert inside_mismatch == [0]


def test_gripping_hand_vertex_mask_selects_hand_and_glove_and_guards_torso() -> None:
    hierarchy = _hierarchy()
    body_piece = _skinned_piece(
        "body",
        [(0, 1), (1, 2), (2, 0), (3, 2)],
        [(1.0, 0.0), (0.7, 0.3), (0.8, 0.2), (0.6, 0.4)],
    )
    glove_piece = _skinned_piece(
        "glove",
        [(1, 2), (2, 3), (3, 0)],
        [(0.4, 0.6), (0.5, 0.5), (1.0, 0.0)],
    )
    mask = gripping_hand_vertex_mask([body_piece, glove_piece], hierarchy, "Bip01 R Hand")
    assert mask is not None
    assert mask.tolist() == [False, False, True, True, True, True, True]

    # Rerouting a held socket onto the pelvis must never exclude torso vertices.
    assert gripping_hand_vertex_mask([body_piece, glove_piece], hierarchy, "Bip01 Pelvis") is None


def test_interpret_clipping_distinguishes_original_bind_posed_and_edited() -> None:
    clear = ClippingReport("sword", "body", 100, 0, True, 0.0, ignored_hand_count=5)
    v_clear = interpret_clipping(clear, role="held", posed=False, is_original=True)
    assert v_clear.health_state == "healthy"
    assert not v_clear.highlight_clipping
    assert "gripping hand ignored" in v_clear.message

    raw = ClippingReport("sword", "body", 100, 15, True, 0.025)
    orig = ClippingReport("sword", "body", 100, 15, True, 0.025)
    worse = ClippingReport("sword", "body", 100, 28, True, 0.055)

    # Original held in bind pose: neutral, no red highlight, no "nudge it outward".
    v_held_bind_orig = interpret_clipping(raw, role="held", posed=False, is_original=True)
    assert v_held_bind_orig.health_state == ""
    assert not v_held_bind_orig.highlight_clipping
    assert "original placement" in v_held_bind_orig.message
    assert "nudge it outward" not in v_held_bind_orig.message

    # Edited held in bind pose: no deeper than original vs deeper than original.
    v_held_bind_same = interpret_clipping(
        raw, role="held", posed=False, is_original=False, baseline_report=orig
    )
    assert v_held_bind_same.health_state == ""
    assert "no deeper than original" in v_held_bind_same.message

    v_held_bind_deeper = interpret_clipping(
        worse, role="held", posed=False, is_original=False, baseline_report=orig
    )
    assert v_held_bind_deeper.health_state == "stale"
    assert "load an animation clip" in v_held_bind_deeper.message
    assert "nudge it outward" not in v_held_bind_deeper.message

    # Held on a posed frame: original is amber/stale; edited deeper is unhealthy.
    v_held_posed_orig = interpret_clipping(raw, role="held", posed=True, is_original=True)
    assert v_held_posed_orig.health_state == "stale"
    assert "original placement" in v_held_posed_orig.message

    v_held_posed_worse = interpret_clipping(
        worse, role="held", posed=True, is_original=False, baseline_report=orig
    )
    assert v_held_posed_worse.health_state == "unhealthy"
    assert "adjust grip or offset" in v_held_posed_worse.message

    # Stowed original on bare body vs armour vs edited.
    v_stowed_orig = interpret_clipping(
        raw, role="stowed", posed=False, is_original=True, wearing_armour=False
    )
    assert v_stowed_orig.health_state == ""
    assert "original game placement" in v_stowed_orig.message
    assert "nudge it outward" not in v_stowed_orig.message

    v_stowed_armour = interpret_clipping(
        raw, role="stowed", posed=False, is_original=True, wearing_armour=True
    )
    assert v_stowed_armour.health_state == "stale"
    assert "worn armour" in v_stowed_armour.message

    v_stowed_edited = interpret_clipping(
        worse, role="stowed", posed=False, is_original=False, baseline_report=orig
    )
    assert v_stowed_edited.health_state == "unhealthy"
    assert "nudge it outward" in v_stowed_edited.message
    assert "original:" in v_stowed_edited.message


def test_window_check_for_clipping_respects_original_and_edits(monkeypatch, tmp_path) -> None:
    window = _open_window(monkeypatch, tmp_path, FILES)
    try:
        hierarchy = BoneHierarchy(
            (
                BoneNode(0, "Bip01 Pelvis", -1, IDENTITY_MATRIX, Vec3(0.0, 0.0, 0.0)),
                BoneNode(1, "Bip01 R Hand", 0, IDENTITY_MATRIX, Vec3(0.0, 0.0, 0.0)),
            )
        )
        window._session.hierarchy = hierarchy
        window._session._reposition()

        # Select the one-hand sword and provide synthetic body + weapon meshes that overlap
        # both at RHand_Socket (0,0,0) and at Pelvis_L_Socket (-0.1,0,0).
        idx = next(
            i
            for i in range(window._weapon_box.count())
            if getattr(window._weapon_box.itemData(i), "weapon_id", "") == "cd_phm_01_sword_0001_r"
        )
        window._weapon_box.setCurrentIndex(idx)
        window._session.hierarchy = hierarchy
        window._session._reposition()

        body_mesh = _box_mesh(0.0, 0.0, 0.0, 0.5, name="body")
        weapon_mesh = _box_mesh(0.0, 0.0, 0.0, 0.05, name="sword")
        wpath = weapon_mesh_path("cd_phm_01_sword_0001_r", window._session.model)
        window._body_cache_model = window._session.model
        window._body_mesh_cached = body_mesh
        window._body_problems = []
        window._weapon_mesh_entries = {wpath: object()}
        window._weapon_mesh_cache[wpath] = weapon_mesh

        # 1. Original held placement in bind pose: not unhealthy, no "nudge it outward", no red vertices.
        window._role_switch.buttons["held"].click()
        window._measure_clipping_button.click()
        assert str(window._clipping_label.property("healthState") or "") == ""
        assert "original placement" in window._clipping_label.text()
        assert "nudge it outward" not in window._clipping_label.text()
        assert window._viewport._clipping == set()

        # 2. Original stowed placement on bare body: neutral, mentions original placement.
        window._role_switch.buttons["stowed"].click()
        window._measure_clipping_button.click()
        assert str(window._clipping_label.property("healthState") or "") == ""
        assert "original game placement" in window._clipping_label.text()
        assert "nudge it outward" not in window._clipping_label.text()

        # 3. Nudge the stowed socket deeper into the body: turns unhealthy with nudge advice & red highlight.
        window._edits.nudge(BODY, "Pelvis_L_Socket", 0.05, 0.0, 0.0)
        window._after_edit()
        window._measure_clipping_button.click()
        assert str(window._clipping_label.property("healthState") or "") == "unhealthy"
        assert "nudge it outward" in window._clipping_label.text()
        assert len(window._viewport._clipping) > 0
    finally:
        window.close()
        window.deleteLater()
