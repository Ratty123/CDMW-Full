"""Unit tests for mocap cleanup filters (smoothing, in-place, upper-body, grip, foot lock, loop)."""

from __future__ import annotations

import math

from tests.test_paa_motion_retarget import humanoid_skeleton
from tools.paa_motion.format import BoneTrack, MotionClip
from tools.paa_motion.mocap_cleanup import MocapCleanupOptions, apply_mocap_cleanup
from tools.paa_motion.pose import IDENTITY_QUAT, sample_delta, world_positions


def _q_y(deg: float):
    r = math.radians(deg) * 0.5
    return (0.0, math.sin(r), 0.0, math.cos(r))


def _q_x(deg: float):
    r = math.radians(deg) * 0.5
    return (math.sin(r), 0.0, 0.0, math.cos(r))


def _noisy_clip(skeleton) -> MotionClip:
    by_name = {b.name: b for b in skeleton.bones}
    frames = 24
    spine_keys = tuple((f, _q_y(15.0 * (1 if f % 2 else -1) if 4 <= f <= 16 else 25.0 * f / frames)) for f in range(frames + 1))
    thigh_keys = tuple((f, _q_x(30.0 * math.sin(f * 0.25))) for f in range(frames + 1))
    finger_keys = tuple((f, _q_x(40.0)) for f in range(frames + 1))
    root_keys = tuple((f, (0.03 * f, 0.01 * math.sin(f * 0.5), 0.05 * f)) for f in range(frames + 1))
    tracks = (
        BoneTrack(by_name["Bip01 Spine"].name_hash, rotation=spine_keys),
        BoneTrack(by_name["Bip01 R Finger0"].name_hash, rotation=finger_keys),
        BoneTrack(by_name["Bip01 L Thigh"].name_hash, rotation=thigh_keys),
        BoneTrack(by_name["Bip01"].name_hash, rotation=((0, IDENTITY_QUAT),), translation=root_keys, root_motion=True, wide_translation=True),
    )
    return MotionClip(
        version=(2, 3),
        flags=0,
        tag="",
        unit_scale=0.0,
        skeleton_path=skeleton.path,
        duration=frames / 30.0,
        key_bytes=0,
        skeletal_bone_count=3,
        root_bone_count=1,
        tracks=tracks,
    )


def test_mocap_cleanup_in_place_upper_body_and_preserve_grip() -> None:
    skel = humanoid_skeleton()
    clip = _noisy_clip(skel)
    base_grip_rot = _q_x(80.0)
    by_name = {b.name: b for b in skel.bones}
    base_clip = MotionClip(
        version=(2, 3),
        flags=0,
        tag="",
        unit_scale=0.0,
        skeleton_path=skel.path,
        duration=clip.duration,
        key_bytes=0,
        skeletal_bone_count=2,
        root_bone_count=1,
        tracks=(
            BoneTrack(by_name["Bip01 R Finger0"].name_hash, rotation=((0, base_grip_rot),)),
            BoneTrack(by_name["Bip01 L Thigh"].name_hash, rotation=((0, IDENTITY_QUAT),)),
            BoneTrack(by_name["Bip01"].name_hash, rotation=((0, IDENTITY_QUAT),), translation=((0, (0.0, 0.0, 0.0)),), root_motion=True, wide_translation=True),
        ),
    )

    cleaned = apply_mocap_cleanup(
        clip,
        skel,
        MocapCleanupOptions(
            smoothing=0.8,
            in_place=True,
            upper_body_only=True,
            preserve_weapon_grip=True,
            foot_ground_lock=False,
            loop_blend_frames=6,
        ),
        base_clip=base_clip,
    )
    # 1. Weapon finger grip comes from base_clip (~80 deg around X).
    finger_delta = sample_delta(cleaned, by_name["Bip01 R Finger0"].name_hash, 12.0)
    assert abs(math.degrees(2.0 * math.acos(max(-1.0, min(1.0, finger_delta.rotation[3])))) - 80.0) < 2.0

    # 2. Lower body reverts to base_clip (L Thigh near identity).
    thigh_delta = sample_delta(cleaned, by_name["Bip01 L Thigh"].name_hash, 10.0)
    assert thigh_delta is None or abs(thigh_delta.rotation[3]) > 0.999

    # 3. Root translation in X/Z is stripped (in-place / upper body).
    root_end = sample_delta(cleaned, by_name["Bip01"].name_hash, float(cleaned.last_frame))
    assert abs(root_end.translation[0]) < 1e-3 and abs(root_end.translation[2]) < 1e-3

    # 4. Loop blend pulls spine end back near frame 0.
    sp0 = sample_delta(cleaned, by_name["Bip01 Spine"].name_hash, 0.0)
    sp_end = sample_delta(cleaned, by_name["Bip01 Spine"].name_hash, float(cleaned.last_frame))
    assert sp0 is not None and sp_end is not None
    diff_deg = math.degrees(2.0 * math.acos(max(-1.0, min(1.0, abs(sum(a * b for a, b in zip(sp0.rotation, sp_end.rotation)))))))
    assert diff_deg < 4.0


def test_mocap_cleanup_foot_ground_lock_keeps_clip_valid() -> None:
    skel = humanoid_skeleton()
    clip = _noisy_clip(skel)
    locked = apply_mocap_cleanup(
        clip,
        skel,
        MocapCleanupOptions(smoothing=0.2, foot_ground_lock=True, in_place=True),
    )
    l_foot_idx = next(b.index for b in skel.bones if b.name == "Bip01 L Foot")
    pts = [world_positions(skel, locked, f)[l_foot_idx][1] for f in range(locked.last_frame + 1)]
    assert len(pts) == locked.last_frame + 1
    assert all(math.isfinite(y) for y in pts)
