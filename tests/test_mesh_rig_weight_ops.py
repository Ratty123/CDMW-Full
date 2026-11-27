from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from cdmw.domain.mesh.rig_weight_ops import (
    CLOTH_4SLOT,
    OVER_CAP,
    UNNORMALIZED,
    ZERO_WEIGHT,
    RigWeightError,
    add_slot_weight,
    bone_side,
    classify_row,
    classify_rows,
    face_adjacency,
    laplacian_smooth,
    mirror_row,
    mirror_vertex_partners,
    mirrored_bone_name,
    mirrored_slot_map,
    pack_row,
    prune_and_normalize,
    row_pairs,
    set_slot_weight,
    side_axis_sign,
)
from cdmw.domain.mesh.stress_poses import POSE_NAMES, stress_pose_rotations


def _sums_to_one(row) -> bool:
    return math.fsum(row[1]) == pytest.approx(1.0, abs=1e-12)


def test_classifiers_name_zero_unnormalized_over_cap_and_cloth_rows() -> None:
    assert classify_row((), (), 6) == {ZERO_WEIGHT}
    assert classify_row((1,), (0.0,), 6) == {ZERO_WEIGHT}
    assert classify_row((1, 2), (0.5, 0.2), 6) == {UNNORMALIZED}
    assert classify_row((1, 2), (0.5, 0.49), 6) == frozenset()  # inside the summary's 2% tolerance
    assert classify_row(tuple(range(7)), (1 / 7,) * 7, 6) == {OVER_CAP}
    assert classify_row(tuple(range(5)), (0.2,) * 5, 4) == {OVER_CAP, CLOTH_4SLOT}
    assert classify_row((3,), (1.0,), 4) == {CLOTH_4SLOT}
    found = classify_rows([(), (1,), (1, 2)], [(), (1.0,), (0.3, 0.3)], [6, 4, 6])
    assert found[ZERO_WEIGHT] == (0,)
    assert found[CLOTH_4SLOT] == (1,)
    assert found[UNNORMALIZED] == (2,)
    assert found[OVER_CAP] == ()


def test_pack_caps_keeps_largest_and_sums_exactly_to_one() -> None:
    row = pack_row({0: 0.1, 1: 0.4, 2: 0.3, 3: 0.05, 4: 0.15}, 4)
    assert row[0] == (0, 1, 2, 4)  # the four largest, in their given order
    assert _sums_to_one(row)
    with pytest.raises(RigWeightError, match="without any bones"):
        pack_row({}, 6)
    with pytest.raises(RigWeightError):
        pack_row({1: 0.0}, 6)


def test_prune_drops_tiny_keeps_largest_and_renormalizes() -> None:
    row = prune_and_normalize((1, 2, 3), (0.7, 0.295, 0.005), 6, threshold=0.01)
    assert row[0] == (1, 2)
    assert _sums_to_one(row)
    # Every influence below the threshold: the largest survives at full weight.
    assert prune_and_normalize((1, 2), (0.004, 0.003), 6, threshold=0.01) == ((1,), (1.0,))
    with pytest.raises(RigWeightError):
        prune_and_normalize((1,), (1.0,), 6, threshold=1.0)


def test_set_slot_weight_keeps_the_value_and_scales_the_others() -> None:
    row = set_slot_weight((1, 2), (0.5, 0.5), 3, 0.2, 6)
    pairs = row_pairs(*row)
    assert pairs[3] == pytest.approx(0.2)
    assert pairs[1] == pytest.approx(0.4) and pairs[2] == pytest.approx(0.4)
    assert _sums_to_one(row)
    # The only influence stays at full weight; removing it is refused.
    assert set_slot_weight((1,), (1.0,), 1, 0.3, 6) == ((1,), (1.0,))
    with pytest.raises(RigWeightError, match="without any bones"):
        set_slot_weight((1,), (1.0,), 1, 0.0, 6)
    # Zero removes the influence and hands its weight to the rest.
    assert row_pairs(*set_slot_weight((1, 2), (0.5, 0.5), 1, 0.0, 6)) == {2: 1.0}
    # A full four-slot cloth record cannot take a fifth bone; a six-slot one cannot take a seventh.
    with pytest.raises(RigWeightError, match="4 bones"):
        set_slot_weight((0, 1, 2, 3), (0.25,) * 4, 9, 0.1, 4)
    with pytest.raises(RigWeightError, match="6 bones"):
        set_slot_weight(tuple(range(6)), (1 / 6,) * 6, 9, 0.1, 6)
    assert row_pairs(*add_slot_weight((1, 2), (0.5, 0.5), 1, 0.3, 6))[1] == pytest.approx(0.8)
    assert row_pairs(*add_slot_weight((1, 2), (0.5, 0.5), 1, -0.9, 6)) == {2: 1.0}


def test_laplacian_smooth_blends_targets_only_and_is_order_independent() -> None:
    rows = {0: ((1,), (1.0,)), 1: ((2,), (1.0,)), 2: ((2,), (1.0,))}
    adjacency = face_adjacency([(0, 1, 2)], 3)
    changed = laplacian_smooth(rows, adjacency, [0], lambda _v: 6, strength=0.5)
    assert set(changed) == {0}
    assert row_pairs(*changed[0]) == {1: pytest.approx(0.5), 2: pytest.approx(0.5)}
    both = laplacian_smooth(rows, adjacency, [1, 0], lambda _v: 6, strength=1.0)
    again = laplacian_smooth(rows, adjacency, [0, 1], lambda _v: 6, strength=1.0)
    assert both == again
    assert all(_sums_to_one(row) for row in both.values())
    # A cloth record keeps its four-slot cap after blending.
    many = {0: ((0, 1, 2, 3), (0.25,) * 4), 1: ((4, 5), (0.5, 0.5))}
    capped = laplacian_smooth(many, {0: {1}, 1: {0}}, [0], lambda _v: 4, strength=0.5)
    assert len(capped[0][0]) == 4 and _sums_to_one(capped[0])
    # An existing slot keeps its place in the record.
    assert set_slot_weight((7, 3), (0.5, 0.5), 7, 0.25, 6)[0] == (7, 3)
    with pytest.raises(RigWeightError):
        laplacian_smooth(rows, adjacency, [0], lambda _v: 6, strength=0.0)


def test_mirrored_bone_names_and_palette_slots() -> None:
    assert mirrored_bone_name("Bip01 L Thigh") == "Bip01 R Thigh"
    assert mirrored_bone_name("Bip01 R Forearm") == "Bip01 L Forearm"
    assert mirrored_bone_name("B_L_Hand") == "B_R_Hand"
    assert mirrored_bone_name("LeftArm") is None or mirrored_bone_name("Left Arm") == "Right Arm"
    assert mirrored_bone_name("Bip01 Spine") is None
    assert bone_side("Bip01 L Calf") == "L" and bone_side("Bip01 Pelvis") == ""
    names = {0: "Bip01 Spine", 1: "Bip01 L Thigh", 2: "Bip01 R Thigh", 3: "Bip01 L Hand"}
    slots = mirrored_slot_map(names)
    assert slots == {0: 0, 1: 2, 2: 1, 3: None}
    assert mirror_row((1, 0), (0.75, 0.25), slots, 6)[0] == (2, 0)
    with pytest.raises(RigWeightError, match="Bip01 L Hand"):
        mirror_row((3,), (1.0,), slots, 6, slot_names=names)


def test_side_axis_and_mirror_vertex_partners() -> None:
    bones = [SimpleNamespace(name="Bip01 L Thigh", position=(0.2, 0, 0)),
             SimpleNamespace(name="Bip01 R Thigh", position=(-0.2, 0, 0))]
    assert side_axis_sign(bones) == 1.0
    assert side_axis_sign([SimpleNamespace(name="Bip01 Spine", position=(0, 0, 0))]) == 0.0
    positions = [(0.5, 1.0, 0.0), (-0.5, 1.0, 0.0), (0.0, 2.0, 0.0), (-0.9, 0.0, 0.0)]
    partners = mirror_vertex_partners(positions, [0, 1, 2, 3], tolerance=0.01)
    assert partners == {0: 1, 1: 0, 2: 2}


def test_stress_poses_turn_named_bones_and_mirror_sides() -> None:
    assert POSE_NAMES[0] == "Rest"
    bones = [SimpleNamespace(index=10, name="Bip01 Pelvis", parent_index=-1),
             SimpleNamespace(index=11, name="Bip01 L UpperArm", parent_index=0),
             SimpleNamespace(index=12, name="Bip01 R UpperArm", parent_index=0)]
    raised = stress_pose_rotations(bones, "Arms Raised")
    assert raised[11] == (0.0, 0.0, 75.0)
    assert raised[12] == (0.0, 0.0, -75.0)
    assert stress_pose_rotations(bones, "Rest") == {}
    # A rig no keyword matches still gets a deterministic pose.
    generic = [SimpleNamespace(index=i, name=f"Bone {i}", parent_index=i - 1) for i in range(4)]
    assert stress_pose_rotations(generic, "Crouch")


def test_stress_poses_skip_helper_bones_and_project_biped_world_axes() -> None:
    from cdmw.domain.mesh.skeleton import _bone_skinning_matrices, _transform_point

    # Simulate 3ds Max Biped row-major bind matrices (Spine: local X=world +Y, Y=+X, Z=-Z;
    # Thigh: local X=world -Y, Y=-X, Z=-Z), plus helper bones that must NOT be rotated separately.
    spine_bind = (0.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 1.0, 0.0, 1.0)
    spine1_bind = (0.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 1.25, 0.0, 1.0)
    l_thigh_bind = (0.0, -1.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.1, 0.9, 0.0, 1.0)
    l_upper_bind = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.2, 1.45, 0.0, 1.0)
    r_upper_bind = (-1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, -0.2, 1.45, 0.0, 1.0)
    bones = [
        SimpleNamespace(index=0, name="Bip01 Pelvis", parent_index=-1, bind_matrix=(1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 1.0, 0, 1)),
        SimpleNamespace(index=1, name="Bip01 Spine", parent_index=0, bind_matrix=spine_bind),
        SimpleNamespace(index=2, name="Bip01 Spine1", parent_index=1, bind_matrix=spine1_bind),
        SimpleNamespace(index=3, name="Bip01 Spine_Sub", parent_index=1, bind_matrix=spine_bind),
        SimpleNamespace(index=4, name="Bip01 L Thigh", parent_index=0, bind_matrix=l_thigh_bind),
        SimpleNamespace(index=5, name="Bip01 L ThighTwist", parent_index=4, bind_matrix=l_thigh_bind),
        SimpleNamespace(index=6, name="Bip01 L UpperArm", parent_index=2, bind_matrix=l_upper_bind),
        SimpleNamespace(index=7, name="Bip01 R UpperArm", parent_index=2, bind_matrix=r_upper_bind),
        SimpleNamespace(index=8, name="Bip01 R ForearmTwist_Side", parent_index=7, bind_matrix=r_upper_bind),
    ]
    crouch = stress_pose_rotations(bones, "Crouch")
    swing = stress_pose_rotations(bones, "Weapon Swing")
    # Helper bones (3, 5, 8) are excluded cleanly.
    assert 3 not in swing and 5 not in crouch and 8 not in swing
    # Crouch must swing L Thigh FORWARD (-Z) rather than twisting in place.
    crouch_mats = _bone_skinning_matrices(tuple(bones), crouch)
    knee = _transform_point(crouch_mats[4], (0.1, 0.5, 0.0))
    assert knee[2] < -0.25 and knee[1] > 0.5
    # Weapon Swing leans torso slightly forward (-Z), never arched 90deg backwards (+Z).
    swing_mats = _bone_skinning_matrices(tuple(bones), swing)
    top_spine = _transform_point(swing_mats[2], (0.0, 1.65, 0.0))
    assert top_spine[2] < 0.0 and top_spine[1] > 1.55
    # Exact 4x4 affine inversion handles non-unit bone scale cleanly with zero rest drift.
    scaled_bind = (0.95, 0.0, 0.0, 0.0, 0.0, 1.05, 0.0, 0.0, 0.0, 0.0, 0.98, 0.0, 0.0, 0.0, 0.0, 1.0)
    scaled_child = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0, 0.0, 1.0)
    scaled_bones = (
        SimpleNamespace(index=0, name="B_EnemyCatch_C_00", parent_index=-1, bind_matrix=scaled_bind),
        SimpleNamespace(index=1, name="B_EnemyCatch_C_Child_00", parent_index=0, bind_matrix=scaled_child),
    )
    zero_mats = _bone_skinning_matrices(scaled_bones, {})
    assert _transform_point(zero_mats[1], (0.3, 1.2, -0.4)) == pytest.approx((0.3, 1.2, -0.4), abs=1e-6)
