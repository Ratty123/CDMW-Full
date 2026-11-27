"""Unit tests for ASCII `.bvh` hierarchy and motion parsing."""

from __future__ import annotations

import math

import pytest

from tools.paa_motion.bvh import BvhError, parse_bvh

_SAMPLE_BVH = """HIERARCHY
ROOT Hips
{
    OFFSET 0.0 95.0 0.0
    CHANNELS 6 Xposition Yposition Zposition Zrotation Xrotation Yrotation
    JOINT Spine
    {
        OFFSET 0.0 15.0 0.0
        CHANNELS 3 Zrotation Xrotation Yrotation
        JOINT Neck
        {
            OFFSET 0.0 30.0 0.0
            CHANNELS 3 Zrotation Xrotation Yrotation
            End Site
            {
                OFFSET 0.0 15.0 0.0
            }
        }
    }
    JOINT LeftUpLeg
    {
        OFFSET 10.0 -5.0 0.0
        CHANNELS 3 Zrotation Xrotation Yrotation
        JOINT LeftLeg
        {
            OFFSET 0.0 -45.0 0.0
            CHANNELS 3 Zrotation Xrotation Yrotation
            End Site
            {
                OFFSET 0.0 -45.0 0.0
            }
        }
    }
}
MOTION
Frames: 3
Frame Time: 0.0333333
0.0 95.0 0.0 0.0 0.0 0.0  0.0 0.0 0.0  0.0 0.0 0.0  0.0 0.0 0.0  0.0 0.0 0.0
10.0 96.0 5.0 0.0 0.0 0.0  0.0 0.0 45.0  0.0 0.0 0.0  0.0 30.0 0.0  0.0 -60.0 0.0
20.0 97.0 10.0 0.0 0.0 0.0  0.0 0.0 90.0  0.0 0.0 0.0  0.0 60.0 0.0  0.0 -90.0 0.0
"""


def test_parse_bvh_hierarchy_centimetres_to_metres_and_world_eval() -> None:
    motion = parse_bvh(_SAMPLE_BVH)
    assert motion.frame_count == 3
    assert motion.unit_scale == pytest.approx(0.01)
    assert motion.fps == pytest.approx(30.0, abs=0.05)
    assert len(motion.joints) == 5

    rest_pos, rest_rot = motion.rest_world_transforms()
    assert rest_pos[0] == pytest.approx((0.0, 0.95, 0.0))
    assert rest_pos[1] == pytest.approx((0.0, 1.10, 0.0))
    assert rest_rot[0] == pytest.approx((0.0, 0.0, 0.0, 1.0))

    pos1, rot1 = motion.evaluate_world_transforms(1.0)
    assert pos1[0] == pytest.approx((0.10, 0.96, 0.05), abs=1e-4)
    # Spine rotates 45 deg around Y at frame 1.
    angle_deg = math.degrees(2.0 * math.acos(max(-1.0, min(1.0, rot1[1][3]))))
    assert angle_deg == pytest.approx(45.0, abs=0.2)

    # Fractional interpolation halfway between frame 1 and frame 2.
    pos_mid, _rot_mid = motion.evaluate_world_transforms(1.5)
    assert pos_mid[0][0] == pytest.approx(0.15, abs=1e-4)


def test_parse_bvh_rejects_malformed_files() -> None:
    with pytest.raises(BvhError):
        parse_bvh("NOT A BVH FILE")
    with pytest.raises(BvhError):
        parse_bvh("HIERARCHY\nROOT Hips\n{\n OFFSET 0 0 0\n CHANNELS 3 Xposition Yposition Zposition\n}\nMOTION\nFrames: 1\nFrame Time: 0.033\n1.0 2.0\n")
