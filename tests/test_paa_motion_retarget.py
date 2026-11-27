"""Unit tests for universal `.bvh`, foreign `.gltf`, and landmark retargeting onto `Bip01`."""

from __future__ import annotations

import json
import math
from types import SimpleNamespace

from cdmw.modding.skeleton_parser import Bone, Skeleton
from tools.paa_motion.bvh import parse_bvh
from tools.paa_motion.encode import encode_paa
from tools.paa_motion.format import (
    FLAG_BOUNDS,
    FLAG_BOUNDS_SECOND,
    FLAG_SKELETON_PATH,
    FLAG_TAG,
    FLAG_UNIT_SCALE,
    BoneTrack,
    MotionClip,
    Passthrough,
    parse_paa,
)
from tools.paa_motion.pose import IDENTITY_QUAT, world_matrices, world_positions
from tools.paa_motion.retarget import (
    LiveLandmarkRetargeter,
    conform_clip_to_template,
    detect_rig_mapping,
    is_humanoid_skeleton,
    retarget_bvh_to_clip,
    retarget_gltf_to_clip,
    retarget_landmarks_to_clip,
)


def humanoid_skeleton() -> Skeleton:
    specs = (
        ("Bip01", -1, (0.0, 0.0, 0.0)),
        ("Bip01 Pelvis", 0, (0.0, 0.95, 0.0)),
        ("Bip01 Spine", 1, (0.0, 0.12, 0.0)),
        ("Bip01 Spine1", 2, (0.0, 0.14, 0.0)),
        ("Bip01 Spine2", 3, (0.0, 0.16, 0.0)),
        ("Bip01 Neck", 4, (0.0, 0.14, 0.0)),
        ("Bip01 Head", 5, (0.0, 0.12, 0.0)),
        ("Bip01 L Clavicle", 4, (0.05, 0.10, 0.0)),
        ("Bip01 L UpperArm", 7, (0.14, 0.0, 0.0)),
        ("Bip01 L Forearm", 8, (0.28, 0.0, 0.0)),
        ("Bip01 L Hand", 9, (0.24, 0.0, 0.0)),
        ("Bip01 L Finger0", 10, (0.06, 0.0, 0.0)),
        ("Bip01 R Clavicle", 4, (-0.05, 0.10, 0.0)),
        ("Bip01 R UpperArm", 12, (-0.14, 0.0, 0.0)),
        ("Bip01 R Forearm", 13, (-0.28, 0.0, 0.0)),
        ("Bip01 R Hand", 14, (-0.24, 0.0, 0.0)),
        ("Bip01 R Finger0", 15, (-0.06, 0.0, 0.0)),
        ("Bip01 L Thigh", 1, (0.10, -0.05, 0.0)),
        ("Bip01 L Calf", 17, (0.0, -0.42, 0.0)),
        ("Bip01 L Foot", 18, (0.0, -0.40, 0.0)),
        ("Bip01 L Toe0", 19, (0.0, -0.05, 0.12)),
        ("Bip01 R Thigh", 1, (-0.10, -0.05, 0.0)),
        ("Bip01 R Calf", 21, (0.0, -0.42, 0.0)),
        ("Bip01 R Foot", 22, (0.0, -0.40, 0.0)),
        ("Bip01 R Toe0", 23, (0.0, -0.05, 0.12)),
    )
    bones = [
        Bone(index=i, name=name, name_hash=0x2000 + i, parent_index=parent, position=pos)
        for i, (name, parent, pos) in enumerate(specs)
    ]
    return Skeleton(path="character/model/1_pc/1_phm/phm_01.pab", bones=bones, bone_count=len(bones))


def _mixamo_bvh() -> str:
    return """HIERARCHY
ROOT mixamorig:Hips
{
    OFFSET 0.0 95.0 0.0
    CHANNELS 6 Xposition Yposition Zposition Zrotation Xrotation Yrotation
    JOINT mixamorig:Spine
    {
        OFFSET 0.0 15.0 0.0
        CHANNELS 3 Zrotation Xrotation Yrotation
        JOINT mixamorig:Spine2
        {
            OFFSET 0.0 20.0 0.0
            CHANNELS 3 Zrotation Xrotation Yrotation
            JOINT mixamorig:Neck
            {
                OFFSET 0.0 15.0 0.0
                CHANNELS 3 Zrotation Xrotation Yrotation
                JOINT mixamorig:Head
                {
                    OFFSET 0.0 12.0 0.0
                    CHANNELS 3 Zrotation Xrotation Yrotation
                    End Site { OFFSET 0.0 10.0 0.0 }
                }
            }
            JOINT mixamorig:LeftArm
            {
                OFFSET 18.0 10.0 0.0
                CHANNELS 3 Zrotation Xrotation Yrotation
                JOINT mixamorig:LeftForeArm
                {
                    OFFSET 26.0 0.0 0.0
                    CHANNELS 3 Zrotation Xrotation Yrotation
                    JOINT mixamorig:LeftHand
                    {
                        OFFSET 24.0 0.0 0.0
                        CHANNELS 3 Zrotation Xrotation Yrotation
                        End Site { OFFSET 10.0 0.0 0.0 }
                    }
                }
            }
            JOINT mixamorig:RightArm
            {
                OFFSET -18.0 10.0 0.0
                CHANNELS 3 Zrotation Xrotation Yrotation
                JOINT mixamorig:RightForeArm
                {
                    OFFSET -26.0 0.0 0.0
                    CHANNELS 3 Zrotation Xrotation Yrotation
                    JOINT mixamorig:RightHand
                    {
                        OFFSET -24.0 0.0 0.0
                        CHANNELS 3 Zrotation Xrotation Yrotation
                        End Site { OFFSET -10.0 0.0 0.0 }
                    }
                }
            }
        }
    }
    JOINT mixamorig:LeftUpLeg
    {
        OFFSET 10.0 -5.0 0.0
        CHANNELS 3 Zrotation Xrotation Yrotation
        JOINT mixamorig:LeftLeg
        {
            OFFSET 0.0 -42.0 0.0
            CHANNELS 3 Zrotation Xrotation Yrotation
            JOINT mixamorig:LeftFoot
            {
                OFFSET 0.0 -40.0 0.0
                CHANNELS 3 Zrotation Xrotation Yrotation
                End Site { OFFSET 0.0 -5.0 12.0 }
            }
        }
    }
    JOINT mixamorig:RightUpLeg
    {
        OFFSET -10.0 -5.0 0.0
        CHANNELS 3 Zrotation Xrotation Yrotation
        JOINT mixamorig:RightLeg
        {
            OFFSET 0.0 -42.0 0.0
            CHANNELS 3 Zrotation Xrotation Yrotation
            JOINT mixamorig:RightFoot
            {
                OFFSET 0.0 -40.0 0.0
                CHANNELS 3 Zrotation Xrotation Yrotation
                End Site { OFFSET 0.0 -5.0 12.0 }
            }
        }
    }
}
MOTION
Frames: 10
Frame Time: 0.0333333
""" + "\n".join(
        # Root moves forward in Z, RightArm swings up 45 deg around Z/X.
        f"0.0 95.0 {f * 3.0:.2f} "
        + "0 0 0  0 0 0  0 0 0  0 0 0  0 0 0  "
        + "0 0 0  0 0 0  0 0 0  "
        + f"{f * 6.0:.2f} 0 0  0 0 0  0 0 0  "
        + "0 0 0  0 0 0  0 0 0  0 0 0  0 0 0  0 0 0"
        for f in range(10)
    ) + "\n"


def test_humanoid_guardrail_distinguishes_biped_and_creature() -> None:
    ok, msg = is_humanoid_skeleton(humanoid_skeleton())
    assert ok and msg == ""

    wolf = Skeleton(
        path="wolf.pab",
        bones=[Bone(index=0, name="WolfRoot", name_hash=1, parent_index=-1), Bone(index=1, name="Tail", name_hash=2, parent_index=0)],
        bone_count=2,
    )
    ok_w, msg_w = is_humanoid_skeleton(wolf)
    assert not ok_w
    assert "humanoid" in msg_w.lower()


def test_detect_rig_mapping_recognizes_mixamo_and_smpl() -> None:
    skel = humanoid_skeleton()
    res = detect_rig_mapping(
        ["mixamorig:Hips", "mixamorig:Spine", "mixamorig:RightArm", "mixamorig:LeftUpLeg"],
        skel,
    )
    assert res.preset == "mixamo"
    assert res.mapping["mixamorig:Hips"] == "Bip01 Pelvis"
    assert res.mapping["mixamorig:RightArm"] == "Bip01 R UpperArm"

    smpl = detect_rig_mapping(["Pelvis", "L_Shoulder", "L_Elbow", "L_Wrist", "R_Hip"], skel)
    assert smpl.preset == "smpl"
    assert smpl.mapping["L_Wrist"] == "Bip01 L Hand"


def test_retarget_bvh_produces_valid_encodable_paa_motion() -> None:
    skel = humanoid_skeleton()
    bvh = parse_bvh(_mixamo_bvh())
    report = retarget_bvh_to_clip(bvh, skel)
    assert report.preset == "mixamo"
    assert "Bip01 R UpperArm" in report.matched
    raw = encode_paa(report.clip)
    decoded = parse_paa(raw)
    assert decoded.duration > 0.25

    start_pos = world_positions(skel, decoded, 0.0)
    end_pos = world_positions(skel, decoded, decoded.last_frame)
    r_hand_idx = next(b.index for b in skel.bones if b.name == "Bip01 R Hand")
    delta_hand = math.sqrt(sum((a - b) ** 2 for a, b in zip(end_pos[r_hand_idx], start_pos[r_hand_idx])))
    assert delta_hand > 0.08


def test_retarget_foreign_gltf_mixamo_maps_onto_bip01(tmp_path) -> None:
    skel = humanoid_skeleton()
    gltf_doc = {
        "asset": {"version": "2.0"},
        "nodes": [
            {"name": "mixamorig:Hips", "translation": [0.0, 0.95, 0.0], "children": [1]},
            {"name": "mixamorig:RightArm", "translation": [-0.2, 0.4, 0.0], "children": []},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 2, "type": "SCALAR"},
            {"bufferView": 1, "componentType": 5126, "count": 2, "type": "VEC4"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": 8},
            {"buffer": 0, "byteOffset": 8, "byteLength": 32},
        ],
        "buffers": [{"uri": "anim.bin", "byteLength": 40}],
        "animations": [
            {"name": "MixamoSwing", "samplers": [{"input": 0, "output": 1}], "channels": [{"sampler": 0, "target": {"node": 1, "path": "rotation"}}]}
        ],
    }
    import struct

    s45 = math.sin(math.radians(45) / 2.0)
    c45 = math.cos(math.radians(45) / 2.0)
    bin_bytes = struct.pack("<2f8f", 0.0, 0.5, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, s45, c45)
    (tmp_path / "anim.bin").write_bytes(bin_bytes)
    gltf_path = tmp_path / "swing.gltf"
    gltf_path.write_text(json.dumps(gltf_doc), encoding="utf-8")

    rep = retarget_gltf_to_clip(gltf_path, skel)
    assert rep.preset == "mixamo"
    assert "Bip01 R UpperArm" in rep.matched
    assert rep.seconds == 0.5


def test_retarget_landmarks_to_clip_moves_arm_and_stays_valid() -> None:
    skel = humanoid_skeleton()
    frames = []
    for i in range(10):
        raise_y = 0.05 * i
        pts = {
            "hips": (0.0, 0.95, 0.0),
            "spine": (0.0, 1.08, 0.0),
            "spine1": (0.0, 1.22, 0.0),
            "spine2": (0.0, 1.38, 0.0),
            "neck": (0.0, 1.52, 0.0),
            "head": (0.0, 1.66, 0.0),
            "left_shoulder": (0.08, 1.46, 0.0),
            "left_upper_arm": (0.18, 1.44, 0.0),
            "left_forearm": (0.44, 1.44, 0.0),
            "left_hand": (0.68, 1.44, 0.0),
            "right_shoulder": (-0.08, 1.46, 0.0),
            "right_upper_arm": (-0.18, 1.44, 0.0),
            "right_forearm": (-0.38, 1.44 + raise_y, 0.12),
            "right_hand": (-0.52, 1.44 + raise_y * 1.4, 0.25),
            "left_thigh": (0.10, 0.90, 0.0),
            "left_shin": (0.10, 0.48, 0.0),
            "left_foot": (0.10, 0.08, 0.0),
            "left_toe": (0.10, 0.02, 0.12),
            "right_thigh": (-0.10, 0.90, 0.0),
            "right_shin": (-0.10, 0.48, 0.0),
            "right_foot": (-0.10, 0.08, 0.0),
            "right_toe": (-0.10, 0.02, 0.12),
        }
        frames.append(SimpleNamespace(timestamp_s=i / 30.0, keypoints_3d=pts, confidences={k: 0.95 for k in pts}))

    rep = retarget_landmarks_to_clip(frames, 30.0, skel)
    decoded = parse_paa(encode_paa(rep.clip))
    r_hand_idx = next(b.index for b in skel.bones if b.name == "Bip01 R Hand")
    p0 = world_positions(skel, decoded, 0)[r_hand_idx]
    p1 = world_positions(skel, decoded, decoded.last_frame)[r_hand_idx]
    assert math.sqrt(sum((a - b) ** 2 for a, b in zip(p1, p0))) > 0.10


def _phm_convention_skeleton() -> Skeleton:
    """Humanoid skeleton matching shipped `phm_01.pab` axes (`left=+X, up=+Y, forward=-Z`, A-pose)."""

    specs = (
        ("Bip01", -1, (0.0, 0.0, 0.0)),
        ("Bip01 Pelvis", 0, (0.0, 0.97, 0.0)),
        ("Bip01 Spine", 1, (0.0, 0.08, -0.01)),
        ("Bip01 Spine1", 2, (0.0, 0.12, -0.01)),
        ("Bip01 Spine2", 3, (0.0, 0.14, 0.0)),
        ("Bip01 Neck", 4, (0.0, 0.22, 0.02)),
        ("Bip01 Head", 5, (0.0, 0.12, -0.04)),
        ("Bip01 L Clavicle", 4, (0.04, 0.19, 0.01)),
        ("Bip01 L UpperArm", 7, (0.15, 0.0, 0.0)),
        ("Bip01 L Forearm", 8, (0.14, -0.29, 0.01)),
        ("Bip01 L Hand", 9, (0.07, -0.23, -0.07)),
        ("Bip01 R Clavicle", 4, (-0.04, 0.19, 0.01)),
        ("Bip01 R UpperArm", 11, (-0.15, 0.0, 0.0)),
        ("Bip01 R Forearm", 12, (-0.14, -0.29, 0.01)),
        ("Bip01 R Hand", 13, (-0.07, -0.23, -0.07)),
        ("Bip01 L Thigh", 1, (0.11, 0.0, 0.0)),
        ("Bip01 L Calf", 15, (0.04, -0.45, 0.04)),
        ("Bip01 L Foot", 16, (0.04, -0.43, 0.04)),
        ("Bip01 L Toe0", 17, (0.02, -0.08, -0.16)),
        ("Bip01 R Thigh", 1, (-0.11, 0.0, 0.0)),
        ("Bip01 R Calf", 19, (-0.04, -0.45, 0.04)),
        ("Bip01 R Foot", 20, (-0.04, -0.43, 0.04)),
        ("Bip01 R Toe0", 21, (-0.02, -0.08, -0.16)),
    )
    bones = [
        Bone(index=i, name=name, name_hash=0x3000 + i, parent_index=parent, position=pos)
        for i, (name, parent, pos) in enumerate(specs)
    ]
    return Skeleton(path="character/model/1_pc/1_phm/phm_01.pab", bones=bones, bone_count=len(bones))


def test_retarget_landmarks_forward_overhead_desk_and_tilted_frame0() -> None:
    skel = _phm_convention_skeleton()
    l_hand_idx = next(b.index for b in skel.bones if b.name == "Bip01 L Hand")
    r_hand_idx = next(b.index for b in skel.bones if b.name == "Bip01 R Hand")
    l_foot_idx = next(b.index for b in skel.bones if b.name == "Bip01 L Foot")

    def frame(ts: float, l_hand, r_hand, l_elb, r_elb, *, spine_x: float = 0.0, leg_conf: float = 0.1):
        pts = {
            "hips": (0.0, 0.0, 0.0),
            "spine": (spine_x * 0.3, 0.17, 0.0),
            "spine1": (spine_x * 0.6, 0.34, 0.0),
            "spine2": (spine_x, 0.52, 0.0),
            "neck": (spine_x, 0.58, 0.0),
            "nose": (spine_x, 0.68, -0.10),
            "left_ear": (spine_x + 0.07, 0.68, 0.0),
            "right_ear": (spine_x - 0.07, 0.68, 0.0),
            "head": (spine_x, 0.68, 0.0),
            "left_upper_arm": (spine_x + 0.19, 0.52, 0.0),
            "right_upper_arm": (spine_x - 0.19, 0.52, 0.0),
            "left_forearm": l_elb,
            "left_hand": l_hand,
            "right_forearm": r_elb,
            "right_hand": r_hand,
            "left_thigh": (0.11, 0.0, 0.0),
            "right_thigh": (-0.11, 0.0, 0.0),
            "left_shin": (0.12, -0.80, 0.50),
            "right_shin": (-0.12, -0.80, 0.50),
            "left_foot": (0.12, -1.10, -0.40),
            "right_foot": (-0.12, -1.10, -0.40),
        }
        confs = {k: (leg_conf if ("thigh" in k or "shin" in k or "foot" in k) else 0.95) for k in pts}
        return SimpleNamespace(timestamp_s=ts, keypoints_3d=pts, confidences=confs)

    # 1. Tilted frame 0 + upright forward guard with low-confidence legs (desk webcam).
    fwd_frames = [
        frame(0.0, (0.18, 0.60, -0.42), (-0.18, 0.60, -0.42), (0.22, 0.45, -0.25), (-0.22, 0.45, -0.25), spine_x=0.14),
        frame(0.2, (0.18, 0.60, -0.42), (-0.18, 0.60, -0.42), (0.22, 0.45, -0.25), (-0.22, 0.45, -0.25), spine_x=0.0),
    ]
    rep_fwd = retarget_landmarks_to_clip(fwd_frames, 30.0, skel)
    assert not rep_fwd.legs_tracked
    wp = world_positions(skel, rep_fwd.clip, rep_fwd.clip.last_frame)
    # Hands reach FORWARD (-Z), never backward (+Z).
    assert wp[l_hand_idx][2] < -0.25
    assert wp[r_hand_idx][2] < -0.25
    # Off-screen legs remain safely near neutral bind height (~0.09 m), not flipped behind/up.
    assert abs(wp[l_foot_idx][1] - 0.09) < 0.08

    # 2. Overhead arms raise puts both hands high above head without gimbal flip.
    up_frames = [
        frame(0.0, (0.20, 1.05, -0.05), (-0.20, 1.05, -0.05), (0.22, 0.80, -0.02), (-0.22, 0.80, -0.02), leg_conf=0.95),
        frame(0.2, (0.20, 1.05, -0.05), (-0.20, 1.05, -0.05), (0.22, 0.80, -0.02), (-0.22, 0.80, -0.02), leg_conf=0.95),
    ]
    rep_up = retarget_landmarks_to_clip(up_frames, 30.0, skel)
    assert rep_up.legs_tracked
    wp_up = world_positions(skel, rep_up.clip, 0)
    assert wp_up[l_hand_idx][1] > 1.85
    assert wp_up[r_hand_idx][1] > 1.85


def test_live_landmark_retargeter_moves_bones_calibrates_and_respects_live_toggles() -> None:
    from tools.paa_motion.edit import blank_clip

    skel = _phm_convention_skeleton()
    l_hand_idx = next(b.index for b in skel.bones if b.name == "Bip01 L Hand")
    r_hand_idx = next(b.index for b in skel.bones if b.name == "Bip01 R Hand")
    l_foot_idx = next(b.index for b in skel.bones if b.name == "Bip01 L Foot")
    base_clip = blank_clip(skel, length=0.5)
    solver = LiveLandmarkRetargeter(skel, base_clip=base_clip)

    def mk_pose(l_hand, r_hand, l_shld=(0.19, 0.52, 0.0), r_shld=(-0.19, 0.52, 0.0)):
        pts = {
            "hips": (0.0, 0.0, 0.0),
            "spine2": (0.0, 0.52, 0.0),
            "neck": (0.0, 0.58, 0.0),
            "nose": (0.0, 0.68, -0.10),
            "left_ear": (0.07, 0.68, 0.0),
            "right_ear": (-0.07, 0.68, 0.0),
            "head": (0.0, 0.68, 0.0),
            "left_upper_arm": l_shld,
            "left_forearm": (0.22, 0.45, -0.25),
            "left_hand": l_hand,
            "right_upper_arm": r_shld,
            "right_forearm": (-0.22, 0.45, -0.25),
            "right_hand": r_hand,
            "left_thigh": (0.11, 0.0, 0.0),
            "right_thigh": (-0.11, 0.0, 0.0),
            "left_shin": (0.12, -0.45, -0.02),
            "right_shin": (-0.12, -0.45, -0.02),
            "left_foot": (0.12, -0.88, 0.15),
            "right_foot": (-0.12, -0.88, 0.02),
        }
        return SimpleNamespace(timestamp_s=0.0, keypoints_3d=pts, confidences={k: 0.95 for k in pts})

    # 1. Forward reach places left hand in front (-Z).
    pose_fwd = mk_pose((0.18, 0.60, -0.42), (-0.30, 0.25, 0.0))
    mats, legs_vis = solver.solve_frame(pose_fwd, smoothing=0.0, upper_body_only=False)
    assert legs_vis
    assert mats[l_hand_idx][14] < -0.25

    # 2. Mirror swaps left and right arm poses so right hand goes forward instead.
    solver.reset()
    mats_mir, _ = solver.solve_frame(pose_fwd, smoothing=0.0, mirror=True)
    assert mats_mir[r_hand_idx][14] < -0.25

    # 3. Upper-body-only freezes lower body at bind pose even when leg landmarks move.
    solver.reset()
    mats_ub, legs_ub = solver.solve_frame(pose_fwd, smoothing=0.0, upper_body_only=True)
    assert not legs_ub
    bind_pos = world_positions(skel, base_clip, 0)[l_foot_idx]
    assert math.sqrt(sum((mats_ub[l_foot_idx][12 + c] - bind_pos[c]) ** 2 for c in range(3))) < 0.02

    # 4. Calibrate neutral aligns a rotated standing torso straight ahead.
    solver.reset()
    turned = mk_pose((0.0, 0.60, -0.42), (0.0, 0.20, 0.20), l_shld=(0.13, 0.52, 0.14), r_shld=(-0.13, 0.52, -0.14))
    solver.solve_frame(turned, smoothing=0.0)
    solver.calibrate_neutral()
    saved_cal = solver.neutral_yaw_inv
    mats_cal, _ = solver.solve_frame(turned, smoothing=0.0)
    spine2_idx = next(b.index for b in skel.bones if b.name == "Bip01 Spine2")
    # Forward axis of spine2 stays close to character forward (0,0,-1) rather than skewed sideways.
    assert abs(mats_cal[spine2_idx][10]) > 0.7 or mats_cal[spine2_idx][14] <= 0.15

    # 5. Scrubbing / baking preserves calibration via reset(keep_calibration=True) and extra_rotation.
    solver.reset(keep_calibration=True)
    assert solver.neutral_yaw_inv == saved_cal
    turned_f1 = SimpleNamespace(timestamp_s=0.1, keypoints_3d=turned.keypoints_3d, confidences=turned.confidences)
    cal_report = retarget_landmarks_to_clip([turned, turned_f1], 10.0, skel, base_clip, extra_rotation=saved_cal)
    assert cal_report.clip.tracks
    cal_mats = world_matrices(skel, cal_report.clip, 0)
    assert math.sqrt(sum((cal_mats[spine2_idx][8 + c] - mats_cal[spine2_idx][8 + c]) ** 2 for c in range(3))) < 0.35


def test_retarget_and_conform_preserve_vanilla_paa_header_bounds_unit_scale_and_compact_tracks() -> None:
    skel = _phm_convention_skeleton()
    pelvis_hash = next(b.name_hash for b in skel.bones if b.name == "Bip01 Pelvis")
    bip01_hash = next(b.name_hash for b in skel.bones if b.name == "Bip01")
    r_arm_hash = next(b.name_hash for b in skel.bones if b.name == "Bip01 R UpperArm")
    bounds = bytes(range(80))
    vanilla_template = MotionClip(
        version=(2, 3),
        flags=FLAG_BOUNDS | FLAG_UNIT_SCALE | FLAG_BOUNDS_SECOND | FLAG_SKELETON_PATH | FLAG_TAG,
        tag="test_tag",
        unit_scale=0.97225,
        skeleton_path="character/model/1_pc/1_phm/phm_01.pab",
        duration=2.0,
        key_bytes=0,
        skeletal_bone_count=2,
        root_bone_count=1,
        tracks=(
            BoneTrack(pelvis_hash, rotation=((0, IDENTITY_QUAT),)),
            BoneTrack(r_arm_hash, rotation=((0, IDENTITY_QUAT),)),
            BoneTrack(bip01_hash, rotation=((0, IDENTITY_QUAT),), translation=((0, (0.0, 0.0, 0.0)),), root_motion=True, wide_translation=True),
        ),
        passthrough=Passthrough(bounds=bounds),
    )

    def mk_arm_frame(ts: float, z_reach: float):
        pts = {
            "hips": (0.0, 0.0, 0.0),
            "spine2": (0.0, 0.50, 0.0),
            "left_upper_arm": (0.18, 0.50, 0.0),
            "left_forearm": (0.28, 0.42, -0.10),
            "left_hand": (0.28, 0.30, -0.18),
            "right_upper_arm": (-0.18, 0.50, 0.0),
            "right_forearm": (-0.22, 0.48, z_reach * 0.5),
            "right_hand": (-0.22, 0.50, z_reach),
        }
        return SimpleNamespace(timestamp_s=ts, keypoints_3d=pts, confidences={k: 0.95 for k in pts})

    frames = [mk_arm_frame(0.0, -0.10), mk_arm_frame(0.1, -0.35), mk_arm_frame(0.2, -0.45)]
    with_tpl = retarget_landmarks_to_clip(frames, 30.0, skel, template=vanilla_template).clip
    assert with_tpl.flags & FLAG_BOUNDS_SECOND
    assert abs(with_tpl.unit_scale - 0.97225) < 1e-4
    assert with_tpl.passthrough.bounds == bounds
    assert with_tpl.root_bone_count == 1
    assert len(with_tpl.tracks) < len(skel.bones)
    parsed_tpl = parse_paa(encode_paa(with_tpl))
    assert parsed_tpl.flags == with_tpl.flags
    assert parsed_tpl.root_bone_count == 1
    assert parsed_tpl.passthrough.bounds == bounds

    no_tpl = retarget_landmarks_to_clip(frames, 30.0, skel, template=None).clip
    assert no_tpl.unit_scale > 0.5
    assert no_tpl.root_bone_count <= 1
    assert len(no_tpl.tracks) < len(skel.bones)

    conformed = conform_clip_to_template(no_tpl, vanilla_template, skel)
    assert conformed.flags == with_tpl.flags
    assert abs(conformed.unit_scale - 0.97225) < 1e-4
    assert conformed.passthrough.bounds == bounds
    assert conformed.root_bone_count == 1
    assert len(conformed.tracks) < len(skel.bones)
    parsed_conf = parse_paa(encode_paa(conformed))
    assert parsed_conf.root_bone_count == 1
    assert parsed_conf.passthrough.bounds == bounds
