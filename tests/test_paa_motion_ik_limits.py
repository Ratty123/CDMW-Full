"""Tests for anatomical joint limits (swing-twist & 1-DOF hinges) and spine/clavicle give IK."""

from __future__ import annotations

import math

from cdmw.modding.skeleton_parser import Bone, Skeleton
from tests.test_paa_motion_rig_slots_and_retarget import _q_axis_deg, _target_bip01_skeleton
from tools.paa_motion.edit import ClipEdit, ReachKey, ReachTrack, render
from tools.paa_motion.encode import encode_paa
from tools.paa_motion.format import BoneTrack, MotionClip, parse_paa
from tools.paa_motion.ik_limits import (
    clamp_joint_local_rotation,
    clamp_pose_deltas,
    solve_limb_with_limits_and_give,
    swing_twist_decompose,
)
from tools.paa_motion.pose import (
    IDENTITY_QUAT,
    Transform,
    bind_transform,
    matrix_of,
    quat_multiply,
    world_matrices,
)
from tools.paa_motion.retarget import LiveLandmarkRetargeter, retarget_landmarks_to_clip


def _skeleton_with_face() -> Skeleton:
    base = _target_bip01_skeleton()
    head_idx = next(b.index for b in base.bones if b.name == "Bip01 Head")
    extra = [
        Bone(index=len(base.bones), name="B_face_com", name_hash=0x9900, parent_index=head_idx, position=(0.0, 0.05, -0.05)),
        Bone(index=len(base.bones) + 1, name="F_Jaw", name_hash=0x9901, parent_index=len(base.bones), position=(0.0, -0.03, -0.02)),
    ]
    all_bones = list(base.bones) + extra
    return Skeleton(path="with_face.pab", bones=all_bones, bone_count=len(all_bones))


def test_swing_twist_decompose_exact_and_hinge_blocks_backward_hyperextension() -> None:
    q = quat_multiply(_q_axis_deg((0.0, 1.0, 0.0), 35.0), _q_axis_deg((1.0, 0.0, 0.0), 40.0))
    swing, twist = swing_twist_decompose(q, (1.0, 0.0, 0.0))
    reconstructed = quat_multiply(swing, twist)
    dot = abs(sum(a * b for a, b in zip(q, reconstructed)))
    assert dot > 0.9999

    # Knee negative flexion (backward hyperextension +50 deg around +X == -50 deg around -X twist_axis).
    hyper_knee = _q_axis_deg((-1.0, 0.0, 0.0), -60.0)
    clamped = clamp_joint_local_rotation("left_shin", hyper_knee)
    # Angle around (-1, 0, 0) must now be >= -2 deg (close to identity, never -60 deg).
    assert abs(clamped[3]) > 0.999

    # Normal knee flexion (+90 deg around -X) must stay unclipped.
    flexed_knee = _q_axis_deg((-1.0, 0.0, 0.0), 90.0)
    kept = clamp_joint_local_rotation("left_shin", flexed_knee)
    assert abs(sum(a * b for a, b in zip(flexed_knee, kept))) > 0.999


def test_clamp_pose_deltas_preserves_unmapped_face_bones() -> None:
    skel = _skeleton_with_face()
    jaw_idx = next(b.index for b in skel.bones if b.name == "F_Jaw")
    head_idx = next(b.index for b in skel.bones if b.name == "Bip01 Head")
    extreme_rot = _q_axis_deg((0.0, 1.0, 0.0), 140.0)

    deltas = {
        jaw_idx: Transform(rotation=extreme_rot),
        head_idx: Transform(rotation=extreme_rot),
    }
    clamped = clamp_pose_deltas(skel, deltas, preserve_authored=True)
    # Unmapped facial jaw bone stays untouched; head yaw is clamped within +/-65 deg.
    assert clamped[jaw_idx].rotation == extreme_rot
    head_ang_deg = math.degrees(2.0 * math.acos(min(1.0, abs(clamped[head_idx].rotation[3]))))
    assert head_ang_deg < 75.0


def test_spine_give_reach_IK_leans_clavicle_and_spine_and_renders_tracks() -> None:
    skel = _target_bip01_skeleton()
    clav_idx = next(b.index for b in skel.bones if b.name == "Bip01 L Clavicle")
    spine2_idx = next(b.index for b in skel.bones if b.name == "Bip01 Spine2")
    hand_idx = next(b.index for b in skel.bones if b.name == "Bip01 L Hand")
    clav_hash = skel.bones[clav_idx].name_hash
    spine2_hash = skel.bones[spine2_idx].name_hash
    hand_hash = skel.bones[hand_idx].name_hash

    clip = parse_paa(encode_paa(MotionClip(
        version=(2, 3), flags=0, tag="", unit_scale=0.0, skeleton_path="", duration=1.0, key_bytes=0,
        skeletal_bone_count=1, root_bone_count=0,
        tracks=(BoneTrack(hand_hash, rotation=((0, IDENTITY_QUAT),)),),
    )))

    # Extreme reach 45 cm past shoulder's max arm length along +X, +Y.
    track = ReachTrack(hand_hash, (ReachKey(15, (0.45, 0.35, 0.0)),), spine_give=0.85, joint_limits=True)
    out = render(ClipEdit(clip).with_reach(track), skel)
    out_hashes = {t.name_hash for t in out.tracks if t.animated}
    assert clav_hash in out_hashes or spine2_hash in out_hashes

    # Verify with solve_limb_with_limits_and_give directly: spine/clavicle extend farther toward target than spine_give=0.
    locals_m = [matrix_of(bind_transform(b)) for b in skel.bones]
    out_zero = solve_limb_with_limits_and_give(skel, locals_m, hand_idx, (1.2, 1.9, 0.0), spine_give=0.0, enforce_limits=True)
    out_give = solve_limb_with_limits_and_give(skel, locals_m, hand_idx, (1.2, 1.9, 0.0), spine_give=0.9, enforce_limits=True)
    assert set(out_zero) == {8, 9, 10}
    assert len(out_give) > 3


def test_landmark_retarget_with_joint_limits_enabled() -> None:
    skel = _target_bip01_skeleton()
    retargeter = LiveLandmarkRetargeter(skel, joint_limits=True)

    class _PF:
        def __init__(self, ts: float) -> None:
            self.timestamp_s = ts
            self.keypoints_3d = {
                "hips": (0.0, 0.96, 0.0),
                "spine2": (0.0, 1.38, 0.0),
                "neck": (0.0, 1.50, 0.0),
                "head": (0.0, 1.62, 0.0),
                "left_upper_arm": (0.18, 1.44, 0.0),
                "left_forearm": (0.42, 1.44, 0.0),
                "left_hand": (0.66, 1.44, -0.05),
                "right_upper_arm": (-0.18, 1.44, 0.0),
                "right_forearm": (-0.42, 1.44, 0.0),
                "right_hand": (-0.66, 1.44, -0.05),
                "left_thigh": (0.10, 0.90, 0.0),
                "left_shin": (0.10, 0.48, 0.0),
                "left_foot": (0.10, 0.06, 0.0),
                "right_thigh": (-0.10, 0.90, 0.0),
                "right_shin": (-0.10, 0.48, 0.0),
                "right_foot": (-0.10, 0.06, 0.0),
            }
            self.confidences = {k: 1.0 for k in self.keypoints_3d}

    world, legs_ok = retargeter.solve_frame(_PF(0.0))
    assert legs_ok is True
    assert len(world) == len(skel.bones)
    rep = retarget_landmarks_to_clip([_PF(0.0), _PF(0.5)], 30.0, skel, joint_limits=True)
    assert abs(rep.clip.duration - 0.5) < 0.05
