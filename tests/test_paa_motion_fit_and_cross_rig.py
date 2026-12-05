"""Tests for contact/proportion body fitting, shear-safe decomposition, and cross-rig `.paa` retargeting."""

from __future__ import annotations

import math

from cdmw.modding.skeleton_parser import Bone, Skeleton
from tests.test_paa_motion_rig_slots_and_retarget import _q_axis_deg, _target_bip01_skeleton
from tools.paa_motion.encode import encode_paa
from tools.paa_motion.fit import (
    BodyFitSolver,
    BodyGirth,
    FitOptions,
    measure_girth_from_locals,
    pose_rigidly,
    retarget_paa_between_skeletons,
    split_joint_matrix,
)
from tools.paa_motion.format import FLAG_PACKED, BoneTrack, MotionClip, parse_paa
from tools.paa_motion.mocap_cleanup import MocapCleanupOptions, apply_mocap_cleanup
from tools.paa_motion.pose import (
    IDENTITY_QUAT,
    Transform,
    bind_transform,
    compose,
    matrix_multiply,
    matrix_of,
    quat_normalize,
    world_matrices,
)
from tools.paa_motion.rig_slots import BODY_SLOTS, fill_missing_body_places


def _scaled_longer_skeleton() -> Skeleton:
    """A taller + wider humanoid `.pab`-style rig (scaled proportions)."""

    rows = (
        ("Bip01", -1, (0.0, 0.0, 0.0)),
        ("Bip01 Pelvis", 0, (0.0, 1.18, 0.0)),
        ("Bip01 Spine", 1, (0.0, 0.18, 0.0)),
        ("Bip01 Spine1", 2, (0.0, 0.18, 0.0)),
        ("Bip01 Spine2", 3, (0.0, 0.20, 0.0)),
        ("Bip01 Neck", 4, (0.0, 0.14, 0.0)),
        ("Bip01 Head", 5, (0.0, 0.14, 0.0)),
        ("Bip01 L Clavicle", 4, (0.07, 0.12, 0.0)),
        ("Bip01 L UpperArm", 7, (0.18, 0.0, 0.0)),
        ("Bip01 L Forearm", 8, (0.34, 0.0, 0.0)),
        ("Bip01 L Hand", 9, (0.30, 0.0, 0.0)),
        ("Bip01 R Clavicle", 4, (-0.07, 0.12, 0.0)),
        ("Bip01 R UpperArm", 11, (-0.18, 0.0, 0.0)),
        ("Bip01 R Forearm", 12, (-0.34, 0.0, 0.0)),
        ("Bip01 R Hand", 13, (-0.30, 0.0, 0.0)),
        ("Bip01 L Thigh", 1, (0.13, -0.06, 0.0)),
        ("Bip01 L Calf", 15, (0.0, -0.52, 0.0)),
        ("Bip01 L Foot", 16, (0.0, -0.52, 0.0)),
        ("Bip01 L Toe0", 17, (0.0, -0.06, -0.16)),
        ("Bip01 R Thigh", 1, (-0.13, -0.06, 0.0)),
        ("Bip01 R Calf", 19, (0.0, -0.52, 0.0)),
        ("Bip01 R Foot", 20, (0.0, -0.52, 0.0)),
        ("Bip01 R Toe0", 21, (0.0, -0.06, -0.16)),
    )
    bones = [Bone(index=i, name=n, name_hash=0x9000 + i, parent_index=p, position=pos) for i, (n, p, pos) in enumerate(rows)]
    return Skeleton(path="tall.pab", bones=bones, bone_count=len(bones))


def test_split_joint_matrix_and_pose_rigidly_eliminate_shear() -> None:
    sheared = (
        1.5, 0.0, 0.0, 0.0,
        0.4, 2.0, 0.0, 0.0,
        0.0, 0.0, 0.8, 0.0,
        0.2, 1.0, -0.3, 1.0,
    )
    t, q, s = split_joint_matrix(sheared)
    assert t == (0.2, 1.0, -0.3)
    assert abs(sum(c * c for c in q) - 1.0) < 1e-6
    assert all(sv > 0.0 for sv in s)

    skel = _target_bip01_skeleton()
    parents = [b.parent_index for b in skel.bones]
    locals_m = [matrix_of(bind_transform(b)) for b in skel.bones]
    posed = pose_rigidly(parents, locals_m, {8: _q_axis_deg((0.0, 0.0, 1.0), 30.0)}, weight=1.0)
    # Check orthogonality of posed row vectors (no shear injected).
    r = posed[8]
    dot01 = r[0] * r[4] + r[1] * r[5] + r[2] * r[6]
    assert abs(dot01) < 1e-5
    girth = measure_girth_from_locals(skel, locals_m)
    assert 0.7 <= girth.chest <= 1.65


def test_body_fit_solver_floor_clamp_contacts_and_clearance() -> None:
    skel = _target_bip01_skeleton()
    solver = BodyFitSolver(skel)

    # 1. Floor clamp: drop hips by -0.50m; solver must keep foot/toe above target floor.
    low_places = dict(solver.tgt_rest_body)
    low_places["hips"] = (0.0, 0.45, 0.0)
    low_places["left_foot"] = (0.10, -0.30, 0.0)
    low_places["right_foot"] = (-0.10, -0.30, 0.0)
    turns = {slot: IDENTITY_QUAT for slot in BODY_SLOTS}
    w_rot, hips_w = solver.solve_frame(
        turns,
        fill_missing_body_places(low_places, solver.tgt_leg),
        set(solver.canon_to_idx),
        solver.tgt_leg,
        solver.tgt_rest_body,
        FitOptions(floor=True, contacts=False, clearance=False),
    )
    fk_pos, _ = solver._fk_world(w_rot, hips_w)
    lf_i = solver.canon_to_idx["left_foot"]
    assert fk_pos[lf_i][1] >= solver.floor_y + 0.01

    # 2. Clearance: swing left hand straight inside the chest capsule and ensure clearance pushes it out.
    inside_turns = dict(turns)
    inside_turns["left_upper_arm"] = _q_axis_deg((0.0, 0.0, 1.0), -80.0)
    inside_turns["left_forearm"] = _q_axis_deg((0.0, 1.0, 0.0), 100.0)
    far_places = dict(solver.tgt_rest_body)
    far_places["left_hand"] = (0.95, 1.4, -0.3)  # Not in source contact -> clearance enabled
    w_rot2, hips_w2 = solver.solve_frame(
        inside_turns,
        far_places,
        set(solver.canon_to_idx),
        solver.tgt_leg,
        solver.tgt_rest_body,
        FitOptions(floor=True, contacts=False, clearance=True, girth=BodyGirth(chest=1.2)),
    )
    fk_pos2, _ = solver._fk_world(w_rot2, hips_w2)
    lh_pos = fk_pos2[solver.canon_to_idx["left_hand"]]
    chest_pos = fk_pos2[solver.canon_to_idx["spine2"]]
    dist_chest = math.dist(lh_pos, chest_pos)
    assert dist_chest > 0.10  # Pushed outside chest radius


def test_retarget_paa_between_skeletons_standard_and_packed_plus_cleanup() -> None:
    src_skel = _target_bip01_skeleton()
    tgt_skel = _scaled_longer_skeleton()
    h_arm = next(b.name_hash for b in src_skel.bones if b.name == "Bip01 L UpperArm")
    h_hip = next(b.name_hash for b in src_skel.bones if b.name == "Bip01 Pelvis")

    raw_clip = parse_paa(
        encode_paa(
            MotionClip(
                version=(2, 3),
                flags=0,
                tag="cross_rig",
                unit_scale=0.0,
                skeleton_path="target.pab",
                duration=1.0,
                key_bytes=0,
                skeletal_bone_count=1,
                root_bone_count=1,
                tracks=(
                    BoneTrack(h_arm, rotation=((0, IDENTITY_QUAT), (30, _q_axis_deg((0.0, 0.0, 1.0), 55.0)))),
                    BoneTrack(h_hip, rotation=((0, IDENTITY_QUAT),), translation=((0, (0.0, 0.0, 0.0)), (30, (0.0, 0.05, -0.20))), root_motion=True, wide_translation=True),
                ),
            )
        )
    )
    report = retarget_paa_between_skeletons(
        raw_clip,
        src_skel,
        tgt_skel,
        fit_options=FitOptions(floor=True, contacts=True, clearance=True),
    )
    assert {"Bip01 L UpperArm", "Bip01 Pelvis"}.issubset(set(report.matched))
    tgt_arm_idx = next(b.index for b in tgt_skel.bones if b.name == "Bip01 L Hand")
    y0 = world_matrices(tgt_skel, report.clip, 0)[tgt_arm_idx][13]
    y1 = world_matrices(tgt_skel, report.clip, report.clip.last_frame)[tgt_arm_idx][13]
    assert y1 > y0 + 0.35

    # Packed (0x10) source `.paa` also retargets cleanly without raising.
    from dataclasses import replace as dc_replace

    packed_src = dc_replace(
        raw_clip,
        flags=raw_clip.flags | FLAG_PACKED,
        tracks=tuple(dc_replace(t, packed=not t.root_motion) for t in raw_clip.tracks),
    )
    packed_report = retarget_paa_between_skeletons(packed_src, src_skel, tgt_skel)
    assert abs(packed_report.clip.duration - 1.0) < 0.05

    # Standalone MocapCleanupOptions with fit_contacts + body_clearance + enforce_joint_limits.
    cleaned = apply_mocap_cleanup(
        report.clip,
        tgt_skel,
        MocapCleanupOptions(
            smoothing=0.0,
            foot_ground_lock=True,
            fit_contacts=True,
            body_clearance=True,
            enforce_joint_limits=True,
        ),
    )
    assert abs(cleaned.duration - report.clip.duration) < 0.05
