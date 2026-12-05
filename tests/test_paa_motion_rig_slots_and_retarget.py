"""Tests for 52-slot canonical taxonomy, glTF CUBICSPLINE, rest candidates, and stance transfer."""

from __future__ import annotations

import math

from cdmw.modding.skeleton_parser import Bone, Skeleton
from tools.paa_motion.gltf_import import _sample
from tools.paa_motion.pose import IDENTITY_QUAT, world_matrices
from tools.paa_motion.retarget import SampledSkeletonMotion, detect_rig_mapping, retarget_sampled_motion_to_clip
from tools.paa_motion.rig_slots import (
    ALL_SLOTS,
    BODY_SLOTS,
    FINGER_SLOTS,
    canonical_slot_for_name,
    compute_body_facing,
    detect_numbered_spine,
    mat3_from_quat,
    mat3_mul,
    quat_from_mat3,
    rest_pose_distance,
    rotation_mat3_from_matrix16,
)


def _target_bip01_skeleton() -> Skeleton:
    rows = (
        ("Bip01", -1, (0.0, 0.0, 0.0)),
        ("Bip01 Pelvis", 0, (0.0, 0.96, 0.0)),
        ("Bip01 Spine", 1, (0.0, 0.14, 0.0)),
        ("Bip01 Spine1", 2, (0.0, 0.14, 0.0)),
        ("Bip01 Spine2", 3, (0.0, 0.16, 0.0)),
        ("Bip01 Neck", 4, (0.0, 0.12, 0.0)),
        ("Bip01 Head", 5, (0.0, 0.12, 0.0)),
        ("Bip01 L Clavicle", 4, (0.05, 0.10, 0.0)),
        ("Bip01 L UpperArm", 7, (0.14, 0.0, 0.0)),
        ("Bip01 L Forearm", 8, (0.28, 0.0, 0.0)),
        ("Bip01 L Hand", 9, (0.25, 0.0, 0.0)),
        ("Bip01 R Clavicle", 4, (-0.05, 0.10, 0.0)),
        ("Bip01 R UpperArm", 11, (-0.14, 0.0, 0.0)),
        ("Bip01 R Forearm", 12, (-0.28, 0.0, 0.0)),
        ("Bip01 R Hand", 13, (-0.25, 0.0, 0.0)),
        ("Bip01 L Thigh", 1, (0.10, -0.05, 0.0)),
        ("Bip01 L Calf", 15, (0.0, -0.43, 0.0)),
        ("Bip01 L Foot", 16, (0.0, -0.42, 0.0)),
        ("Bip01 L Toe0", 17, (0.0, -0.06, -0.14)),
        ("Bip01 R Thigh", 1, (-0.10, -0.05, 0.0)),
        ("Bip01 R Calf", 19, (0.0, -0.43, 0.0)),
        ("Bip01 R Foot", 20, (0.0, -0.42, 0.0)),
        ("Bip01 R Toe0", 21, (0.0, -0.06, -0.14)),
    )
    bones = [Bone(index=i, name=n, name_hash=0x7000 + i, parent_index=p, position=pos) for i, (n, p, pos) in enumerate(rows)]
    return Skeleton(path="target.pab", bones=bones, bone_count=len(bones))


def _q_axis_deg(axis: tuple[float, float, float], deg: float) -> tuple[float, float, float, float]:
    half = math.radians(deg) * 0.5
    s = math.sin(half)
    ln = math.sqrt(sum(c * c for c in axis)) or 1.0
    return (axis[0] / ln * s, axis[1] / ln * s, axis[2] / ln * s, math.cos(half))


def test_52_slot_taxonomy_and_naming_conventions() -> None:
    assert len(BODY_SLOTS) == 22
    assert len(FINGER_SLOTS) == 30
    assert len(ALL_SLOTS) == 52

    cases = {
        "mixamorig:Hips": "hips",
        "mixamorig:LeftHandIndex3": "left_index3",
        "mixamorig:RightHandPinky1": "right_pinky1",
        "J_Bip_L_UpperArm": "left_upper_arm",
        "J_Bip_C_UpperChest": "spine2",
        "J_Bip_R_Little3": "right_pinky3",
        "CC_Base_L_Thigh": "left_thigh",
        "CC_Base_R_Calf": "right_shin",
        "DEF-forearm.L": "left_forearm",
        "DEF-thumb.03.R": "right_thumb3",
        "ValveBiped.Bip01_L_UpperArm": "left_upper_arm",
        "upperarm_l": "left_upper_arm",
        "ball_r": "right_toe",
        "clavicle_r": "right_shoulder",
        "Bip01 L Finger12": "left_index3",
    }
    for raw, expected in cases.items():
        assert canonical_slot_for_name(raw) == expected, f"{raw} -> {canonical_slot_for_name(raw)}"

    numbered = ["Hips", "Spine1", "Spine2", "Spine3", "Neck", "Head"]
    assert detect_numbered_spine(numbered) is True
    assert canonical_slot_for_name("Spine1", numbered_spine=True) == "spine"
    assert canonical_slot_for_name("Spine2", numbered_spine=True) == "spine1"
    assert canonical_slot_for_name("Spine3", numbered_spine=True) == "spine2"


def test_detect_rig_mapping_recognizes_vrm_cc_unreal_with_priority_dedup() -> None:
    tgt = _target_bip01_skeleton()
    vrm_names = [
        "J_Bip_C_Hips",
        "J_Bip_C_Spine",
        "J_Bip_C_Chest",
        "J_Bip_C_UpperChest",
        "J_Bip_C_Neck",
        "J_Bip_C_Head",
        "J_Bip_L_UpperArm",
        "J_Bip_L_LowerArm",
        "J_Bip_L_Hand",
        "J_Bip_R_UpperArm",
        "J_Bip_R_LowerArm",
        "J_Bip_R_Hand",
        "J_Bip_L_UpperLeg",
        "J_Bip_L_LowerLeg",
        "J_Bip_L_Foot",
        "J_Bip_R_UpperLeg",
        "J_Bip_R_LowerLeg",
        "J_Bip_R_Foot",
    ]
    res = detect_rig_mapping(vrm_names, tgt)
    assert res.preset == "vrm"
    assert res.coverage > 0.9
    assert res.mapping["J_Bip_L_UpperArm"] == "Bip01 L UpperArm"

    cc_names = ["CC_Base_Pelvis", "CC_Base_Spine01", "CC_Base_L_Upperarm", "CC_Base_L_Forearm", "CC_Base_L_Hand", "CC_Base_L_Thigh", "CC_Base_L_Calf", "CC_Base_L_Foot"]
    res_cc = detect_rig_mapping(cc_names, tgt)
    assert res_cc.preset == "cc"

    unreal_names = ["pelvis", "spine_01", "upperarm_l", "lowerarm_l", "hand_l", "thigh_l", "calf_l", "foot_l"]
    res_ue = detect_rig_mapping(unreal_names, tgt)
    assert res_ue.preset == "unreal"


def test_gltf_cubicspline_hermite_differs_from_linear_and_sheared_mat3_orthonormalizes() -> None:
    times = [0.0, 1.0]
    # [in0, val0, out0, in1, val1, out1]
    values = [
        (0.0, 0.0, 0.0),
        (0.0, 0.0, 0.0),
        (0.0, 3.0, 0.0),  # strong upward out-tangent -> bows above 0.5 at t=0.5
        (0.0, -3.0, 0.0),
        (1.0, 0.0, 0.0),
        (0.0, 0.0, 0.0),
    ]
    mid_cubic = _sample(times, values, 0.5, rotation=False, step=False, cubic=True)
    assert abs(mid_cubic[0] - 0.5) < 1e-6
    assert mid_cubic[1] > 0.70  # Hermite h10*3 - h11*3 = 0.75 at t=0.5

    sheared = (
        2.0, 0.0, 0.0, 0.0,
        0.5, 1.5, 0.0, 0.0,
        0.0, 0.0, 3.0, 0.0,
        1.0, 2.0, 3.0, 1.0,
    )
    rot_m = rotation_mat3_from_matrix16(sheared)
    prod = mat3_mul(rot_m, (
        (rot_m[0][0], rot_m[1][0], rot_m[2][0]),
        (rot_m[0][1], rot_m[1][1], rot_m[2][1]),
        (rot_m[0][2], rot_m[1][2], rot_m[2][2]),
    ))
    for i in range(3):
        for j in range(3):
            assert abs(prod[i][j] - (1.0 if i == j else 0.0)) < 1e-6


def test_body_facing_and_apose_to_tpose_reference_stance_roundtrip() -> None:
    tgt = _target_bip01_skeleton()

    # Source skeleton in +Z forward coordinates, with A-pose shoulders pitched 35 deg downward.
    src_names = ("Hips", "Spine", "Chest", "LeftArm", "LeftForeArm", "LeftHand", "RightArm", "RightForeArm", "RightHand", "LeftUpLeg", "LeftLeg", "LeftFoot", "LeftToeBase", "RightUpLeg", "RightLeg", "RightFoot", "RightToeBase")
    # Note: +Z forward, left on -X (or left = -X when facing +Z with Y up: left x up = -X x +Y = -Z? No: in right-hand +Z forward, +X is left!)
    # Let's place left on +X? With left=+X, up=+Y, left x up = (0,0,+1) (+Z = ahead!). Toes at +0.14 Z -> facing = diag(1, 1, -1).
    crumpled_pos = [(0.0, 0.2, 0.0)] * len(src_names)
    crumpled_rot = [IDENTITY_QUAT] * len(src_names)

    neutral_pos = [
        (0.0, 0.96, 0.0),    # Hips
        (0.0, 1.12, 0.0),    # Spine
        (0.0, 1.38, 0.0),    # Chest
        (0.18, 1.46, 0.0),   # LeftArm (rest in A-pose toward (0.38, 1.30))
        (0.38, 1.30, 0.0),   # LeftForeArm
        (0.55, 1.14, 0.0),   # LeftHand
        (-0.18, 1.46, 0.0),  # RightArm
        (-0.38, 1.30, 0.0),  # RightForeArm
        (-0.55, 1.14, 0.0),  # RightHand
        (0.10, 0.90, 0.0),   # LeftUpLeg
        (0.10, 0.48, 0.0),   # LeftLeg
        (0.10, 0.06, 0.0),   # LeftFoot
        (0.10, 0.0, 0.14),   # LeftToeBase (+Z forward!)
        (-0.10, 0.90, 0.0),  # RightUpLeg
        (-0.10, 0.48, 0.0),  # RightLeg
        (-0.10, 0.06, 0.0),  # RightFoot
        (-0.10, 0.0, 0.14),  # RightToeBase (+Z forward!)
    ]
    neutral_rot = [IDENTITY_QUAT] * len(src_names)

    # Confirm candidate scoring picks neutral over crumpled.
    neutral_score = rest_pose_distance({
        "hips": neutral_pos[0],
        "neck": neutral_pos[2],
        "left_upper_arm": neutral_pos[3],
        "left_forearm": neutral_pos[4],
        "right_upper_arm": neutral_pos[6],
        "right_forearm": neutral_pos[7],
        "left_thigh": neutral_pos[9],
        "left_shin": neutral_pos[10],
        "left_foot": neutral_pos[11],
        "right_thigh": neutral_pos[13],
        "right_shin": neutral_pos[14],
        "right_foot": neutral_pos[15],
    })
    crumpled_score = rest_pose_distance({
        "hips": (0.0, 0.2, 0.0),
        "neck": (0.0, 0.2, 0.0),
        "left_thigh": (0.0, 0.2, 0.0),
        "left_shin": (0.0, 0.2, 0.0),
        "left_foot": (0.0, 0.2, 0.0),
        "right_thigh": (0.0, 0.2, 0.0),
        "right_shin": (0.0, 0.2, 0.0),
        "right_foot": (0.0, 0.2, 0.0),
    })
    assert neutral_score < crumpled_score

    # Confirm +Z toe produces diag(1, 1, -1) facing conjugation.
    facing = compute_body_facing({
        "left_thigh": neutral_pos[9],
        "right_thigh": neutral_pos[13],
        "hips": neutral_pos[0],
        "left_foot": neutral_pos[11],
        "left_toe": neutral_pos[12],
    })
    assert abs(facing[2][2] + 1.0) < 1e-4

    # Frame 1 raises entire left arm (shoulder + forearm rigidly in FK) from A-pose to straight T-pose (+X).
    frame1_rot = list(neutral_rot)
    raise_q = _q_axis_deg((0.0, 0.0, 1.0), 40.0)
    frame1_rot[3] = raise_q
    frame1_rot[4] = raise_q
    frame1_rot[5] = raise_q
    sampled = SampledSkeletonMotion(
        names=src_names,
        duration=1.0,
        fps=30.0,
        rest_candidates=((crumpled_pos, crumpled_rot), (neutral_pos, neutral_rot)),
        frame_positions=(neutral_pos, neutral_pos),
        frame_rotations=(neutral_rot, frame1_rot),
    )
    report = retarget_sampled_motion_to_clip(sampled, tgt, use_reference_stance=True)
    # On T-pose target skeleton, forearm remains high/above or near horizontal shoulder height (y >= 1.38).
    wm_f1 = world_matrices(tgt, report.clip, 1.0)
    hand_idx = next(b.index for b in tgt.bones if b.name == "Bip01 L Hand")
    shoulder_idx = next(b.index for b in tgt.bones if b.name == "Bip01 L UpperArm")
    assert wm_f1[hand_idx][13] >= wm_f1[shoulder_idx][13] - 0.10
