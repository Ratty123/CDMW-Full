"""Tests for Motion Pack (`.fapspack` / `FSM1` `.motion`) binary interchange and security bounds."""

from __future__ import annotations

import json
import struct
import zipfile
from pathlib import Path

import pytest

from tests.test_paa_motion_fit_and_cross_rig import _scaled_longer_skeleton
from tests.test_paa_motion_rig_slots_and_retarget import _q_axis_deg, _target_bip01_skeleton
from tools.paa_motion.encode import encode_paa
from tools.paa_motion.fit import FitOptions
from tools.paa_motion.format import BoneTrack, MotionClip, parse_paa
from tools.paa_motion.gltf_import import import_mocap_file, inspect_mocap_file
from tools.paa_motion.motion_pack import (
    FSM1_HEADER_STRUCT,
    FSM1_MAGIC,
    CanonicalMotion,
    MotionPackError,
    canonical_to_motion_clip,
    export_clip_as_motion_pack,
    import_motion_pack,
    inspect_motion_pack,
    motion_clip_to_canonical,
    read_fsm1_motion,
    write_fsm1_motion,
)
from tools.paa_motion.pose import IDENTITY_QUAT, world_matrices


def test_fsm1_roundtrip_and_strict_rejection(tmp_path: Path) -> None:
    skel = _target_bip01_skeleton()
    arm_h = next(b.name_hash for b in skel.bones if b.name == "Bip01 L UpperArm")
    hip_h = next(b.name_hash for b in skel.bones if b.name == "Bip01 Pelvis")

    clip = parse_paa(encode_paa(MotionClip(
        version=(2, 3), flags=0, tag="slash", unit_scale=0.0, skeleton_path="", duration=0.8, key_bytes=0,
        skeletal_bone_count=1, root_bone_count=1,
        tracks=(
            BoneTrack(arm_h, rotation=((0, IDENTITY_QUAT), (24, _q_axis_deg((0.0, 0.0, 1.0), 48.0)))),
            BoneTrack(hip_h, rotation=((0, IDENTITY_QUAT),), translation=((0, (0.0, 0.0, 0.0)), (24, (0.05, 0.02, -0.15))), root_motion=True, wide_translation=True),
        ),
    )))

    canon = motion_clip_to_canonical(clip, skel, name="slash")
    m_path = tmp_path / "slash.motion"
    write_fsm1_motion(canon, m_path)
    loaded = read_fsm1_motion(m_path)
    assert loaded.frame_count == canon.frame_count
    assert "left_upper_arm" in loaded.slot_rotations

    report = canonical_to_motion_clip(loaded, skel)
    hand_idx = next(b.index for b in skel.bones if b.name == "Bip01 L Hand")
    orig_pos = world_matrices(skel, clip, clip.last_frame)[hand_idx][12:15]
    rt_pos = world_matrices(skel, report.clip, report.clip.last_frame)[hand_idx][12:15]
    for a, b in zip(orig_pos, rt_pos):
        assert abs(a - b) < 0.01

    # Corrupt magic
    raw = bytearray(m_path.read_bytes())
    bad_magic = bytearray(raw)
    bad_magic[:4] = b"NOPE"
    with pytest.raises(MotionPackError):
        read_fsm1_motion(bytes(bad_magic))

    # Truncated
    with pytest.raises(MotionPackError):
        read_fsm1_motion(bytes(raw[:-8]))

    # Non-finite NaN float
    bad_nan = bytearray(raw)
    struct.pack_into("<f", bad_nan, FSM1_HEADER_STRUCT.size, float("nan"))
    with pytest.raises(MotionPackError):
        read_fsm1_motion(bytes(bad_nan))


def test_fapspack_export_import_cross_rig_takes_and_zip_slip_rejection(tmp_path: Path) -> None:
    src_skel = _target_bip01_skeleton()
    tgt_skel = _scaled_longer_skeleton()
    arm_h = next(b.name_hash for b in src_skel.bones if b.name == "Bip01 L UpperArm")

    clip = parse_paa(encode_paa(MotionClip(
        version=(2, 3), flags=0, tag="salute", unit_scale=0.0, skeleton_path="", duration=1.0, key_bytes=0,
        skeletal_bone_count=1, root_bone_count=0,
        tracks=(BoneTrack(arm_h, rotation=((0, IDENTITY_QUAT), (30, _q_axis_deg((0.0, 0.0, 1.0), 60.0)))),),
    )))

    pack_path = tmp_path / "salute_pack.fapspack"
    export_clip_as_motion_pack(clip, src_skel, pack_path, pack_name="Salutes", motion_name="salute")
    assert pack_path.is_file()

    # Cross-rig import through inspect_mocap_file / import_mocap_file & direct folder pack.
    info = inspect_mocap_file(pack_path, tgt_skel)
    assert info.preset == "motion_pack"
    assert info.native_backend == "motion_pack"
    assert info.takes == ("salute",)

    rep, _raw = import_mocap_file(pack_path, tgt_skel)
    hand_idx = next(b.index for b in tgt_skel.bones if b.name == "Bip01 L Hand")
    assert world_matrices(tgt_skel, rep.clip, rep.clip.last_frame)[hand_idx][13] > world_matrices(tgt_skel, rep.clip, 0)[hand_idx][13] + 0.35

    # Unpacked folder pack + multiple takes in one .fapspack.
    folder = tmp_path / "unpacked_pack"
    (folder / "motions").mkdir(parents=True)
    write_fsm1_motion(motion_clip_to_canonical(clip, src_skel, name="take_a"), folder / "motions" / "a.motion")
    write_fsm1_motion(motion_clip_to_canonical(clip, src_skel, name="take_b"), folder / "motions" / "b.motion")
    f_info = inspect_motion_pack(folder, take_index=1)
    assert f_info.takes == ("a", "b")
    f_rep = import_motion_pack(folder, tgt_skel, take_index=1, fit_options=FitOptions())
    assert abs(f_rep.clip.duration - 1.0) < 0.05

    # Zip-slip traversal path must be rejected cleanly.
    evil = tmp_path / "evil.fapspack"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("../escape.motion", b"FSM1")
    with pytest.raises(MotionPackError):
        inspect_motion_pack(evil)
