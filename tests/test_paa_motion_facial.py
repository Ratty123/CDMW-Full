"""Tests for additive `B_face_com` facial expression `.paa` layering."""

from __future__ import annotations

import math

from tests.test_paa_motion_ik_limits import _skeleton_with_face
from tests.test_paa_motion_rig_slots_and_retarget import _q_axis_deg
from tools.paa_motion.edit import ClipEdit, render
from tools.paa_motion.encode import encode_paa
from tools.paa_motion.facial import (
    FacialLayer,
    apply_facial_layers,
    discover_facial_clip_entries,
    ease_curve,
    face_bone_hashes,
    face_bone_indices,
    facial_layer_weight,
    peak_facial_frame,
)
from tools.paa_motion.format import FLAG_PACKED, BoneTrack, MotionClip, parse_paa
from tools.paa_motion.pose import IDENTITY_QUAT, Transform, quat_normalize, sample_delta


def test_face_bone_indices_exclude_body_and_peak_frame_detection() -> None:
    skel = _skeleton_with_face()
    f_idx = face_bone_indices(skel)
    f_names = {skel.bones[i].name for i in f_idx}
    assert "F_Jaw" in f_names
    assert "Bip01 Head" not in f_names
    assert "Bip01 Pelvis" not in f_names
    assert len(face_bone_hashes(skel)) == len(f_idx)

    jaw_hash = skel.bones[f_idx[0]].name_hash
    expr_clip = parse_paa(encode_paa(MotionClip(
        version=(2, 3), flags=0, tag="smile", unit_scale=0.0, skeleton_path="", duration=1.0, key_bytes=0,
        skeletal_bone_count=1, root_bone_count=0,
        tracks=(BoneTrack(jaw_hash, rotation=((0, IDENTITY_QUAT), (18, _q_axis_deg((1.0, 0.0, 0.0), 30.0)), (30, IDENTITY_QUAT))),),
    )))
    assert abs(peak_facial_frame(expr_clip, skel) - 18.0) <= 1.0


def test_ease_curves_weight_and_additive_packed_layering_in_clip_edit() -> None:
    for mode in ("linear", "smooth", "ease_in", "ease_out", "sharp"):
        vals = [ease_curve(i / 10.0, mode) for i in range(11)]
        assert abs(vals[0]) < 1e-6 and abs(vals[-1] - 1.0) < 1e-6
        assert vals == sorted(vals)

    skel = _skeleton_with_face()
    jaw_idx = face_bone_indices(skel)[0]
    jaw_hash = skel.bones[jaw_idx].name_hash
    arm_hash = next(b.name_hash for b in skel.bones if b.name == "Bip01 L UpperArm")

    # Build a real 5 Hz packed (0x10) facial expression clip (1.0 s -> keys at 0, 3, 5).
    packed_face = MotionClip(
        version=(2, 3),
        flags=FLAG_PACKED,
        tag="face_expr",
        unit_scale=0.0,
        skeleton_path="",
        duration=1.0,
        key_bytes=0,
        skeletal_bone_count=1,
        root_bone_count=0,
        tracks=(
            BoneTrack(
                jaw_hash,
                rotation=((0, IDENTITY_QUAT), (3, _q_axis_deg((1.0, 0.0, 0.0), 20.0)), (5, IDENTITY_QUAT)),
                translation=((0, (0.0, 0.0, 0.0)), (3, (0.0, -0.02, 0.0)), (5, (0.0, 0.0, 0.0))),
                packed=True,
            ),
        ),
    )

    body_clip = parse_paa(encode_paa(MotionClip(
        version=(2, 3), flags=0, tag="idle", unit_scale=0.0, skeleton_path="", duration=1.5, key_bytes=0,
        skeletal_bone_count=1, root_bone_count=0,
        tracks=(BoneTrack(arm_hash, rotation=((0, IDENTITY_QUAT), (45, _q_axis_deg((0.0, 0.0, 1.0), 25.0)))),),
    )))

    layer1 = FacialLayer(source=packed_face, label="smile", start=0.2, duration=0.8, strength=1.2, fade_in=0.1, fade_out=0.1, ease="smooth", play_motion=False)
    layer2 = FacialLayer(source=packed_face, label="talk", start=0.4, duration=0.6, strength=0.5, fade_in=0.05, fade_out=0.05, ease="linear", play_motion=True)

    assert facial_layer_weight(layer1, 0.0) == 0.0
    assert abs(facial_layer_weight(layer1, 0.5) - 1.2) < 1e-5

    out = render(ClipEdit(body_clip, facial=(layer1, layer2)), skel)
    # Body arm track must be untouched; facial jaw track is baked at peak frames.
    arm_before = sample_delta(body_clip, arm_hash, 30.0)
    arm_after = sample_delta(out, arm_hash, 30.0)
    assert arm_before == arm_after

    jaw_mid = sample_delta(out, jaw_hash, 18.0)  # t = 0.6s inside overlap of layer1 & layer2
    assert jaw_mid is not None
    assert jaw_mid.translation[1] < -0.015
    assert abs(jaw_mid.rotation[3]) < 0.995

    entries = discover_facial_clip_entries([
        "character/motion/idle.paa",
        "character/motion/99_autofacial/smile_face.paa",
        "character/motion/lip_talk.paa",
        "character/motion/readme.txt",
    ])
    assert len(entries) == 2
