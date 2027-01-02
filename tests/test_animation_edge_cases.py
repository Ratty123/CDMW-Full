"""Animation files and edits at their limits: odd headers, cut-short files, held poses, empty trims."""

from __future__ import annotations

import json
import struct
from dataclasses import replace

import pytest

from tests.test_paa_motion_edit import _clip, _skeleton
from tools.paa_motion import format as paa
from tools.paa_motion.edit import ClipEdit, EditError, blank_clip, hold_pose, render
from tools.paa_motion.encode import encode_paa
from tools.paa_motion.format import BoneTrack, MotionClip, PaaFormatError, parse_paa
from tools.paa_motion.gltf import write_glb
from tools.paa_motion.gltf_import import GltfImportError, import_animation
from tools.paa_motion.timing import last_timeline_frame

ONE = (0.0, 0.0, 0.0, 1.0)


def _header_clip(flags: int, *, tag: str = "", packed: bool = False) -> bytes:
    """A file with the longer table, put together field by field rather than by the encoder."""

    quantised = struct.pack("<IB", 0x11, 0) + bytes([1, 0, 0, 0, 0, 64, 0]) if packed else b""
    half = struct.pack("<IHHH4eH", 0x22, 0, 1, 0, *ONE, 0)
    root = struct.pack("<IHHHHH3f", 0x33, 0, 0, 1, 0, 0, 1.0, 2.0, 3.0)
    out = paa.PAR_MAGIC + bytes([2, 3]) + bytes(range(10)) + struct.pack("<I", flags)
    if flags & paa.FLAG_PACKED:
        out += struct.pack("<I", 0xCBD6DCAF)
    if flags & paa.FLAG_TAG:
        blob = tag.encode() + b"\x00"
        out += struct.pack("<H", len(blob)) + blob
    if flags & paa.FLAG_STAMP:
        out += struct.pack("<I", 0x6B081ECE)
    if flags & paa.FLAG_BOUNDS:
        out += struct.pack("<10f", 1, 1, 1, 0, 0, 0, 1, 0, 0, 0)
    out += struct.pack("<f", 0.9722) + bytes([7]) + b"a/b.pab" + struct.pack("<f", 1.5)
    key_bytes = (5 if packed else 0) + 10 + 16
    out += struct.pack("<IHHHHI", 5, 1 if packed else 0, 1, 1, 0, key_bytes)
    return out + quantised + half + root


BASE = paa.FLAG_UNIT_SCALE | paa.FLAG_SKELETON_PATH | paa.FLAG_WIDE_TABLE


@pytest.mark.parametrize("flags, tag, packed", [
    (BASE, "", False),
    (BASE | paa.FLAG_STAMP, "", False),
    (BASE | paa.FLAG_STAMP | paa.FLAG_BOUNDS, "", False),
    (BASE | paa.FLAG_STAMP | paa.FLAG_BOUNDS | paa.FLAG_TAG, "walk;", False),
    (BASE | paa.FLAG_STAMP | paa.FLAG_BOUNDS | paa.FLAG_PACKED, "", True),
    (BASE | paa.FLAG_STAMP | paa.FLAG_PACKED, "", False),
])
def test_every_header_layout_reads_and_writes_back(flags, tag, packed) -> None:
    data = _header_clip(flags, tag=tag, packed=packed)
    clip = parse_paa(data)
    assert clip.duration == 1.5 and clip.skeleton_path == "a/b.pab"
    assert [(t.packed, t.root_motion) for t in clip.tracks] == (
        [(True, False)] if packed else []) + [(False, False), (False, True)]
    assert clip.tracks[-1].translation == ((0, (1.0, 2.0, 3.0)),)
    assert not clip.passthrough.prelude_gap
    assert encode_paa(clip) == data


def test_a_file_cut_short_anywhere_is_refused_as_one() -> None:
    data = _header_clip(BASE | paa.FLAG_STAMP | paa.FLAG_BOUNDS | paa.FLAG_TAG, tag="walk;")
    for length in range(len(data) - 3):
        try:
            parse_paa(data[:length])
        except PaaFormatError:
            continue
        raise AssertionError(f"read as a whole clip at {length} of {len(data)} bytes")


def test_a_pose_held_past_its_keys_keeps_its_length_through_blender(tmp_path) -> None:
    skeleton = _skeleton()
    for clip in (hold_pose(_clip(), 0.2, length=2.0, skeleton=skeleton), blank_clip(skeleton, length=2.0)):
        assert last_timeline_frame(clip) == 60
        path = tmp_path / "held.glb"
        write_glb(path, skeleton, clip, name="held", armature=True)
        assert import_animation(path, skeleton, _clip()).seconds == pytest.approx(2.0)


def test_a_trim_that_leaves_nothing_is_refused() -> None:
    edit = replace(ClipEdit(_clip()), trim_start=0.5, trim_end=0.5)
    with pytest.raises(EditError, match="Nothing is left"):
        render(edit, _skeleton())
    assert render(replace(edit, hold_end=1.0), _skeleton()).duration == pytest.approx(1.0)


def test_a_damaged_blender_file_is_refused_in_words(tmp_path) -> None:
    good = tmp_path / "good.glb"
    write_glb(good, _skeleton(), _clip(), name="x", armature=True)
    data = good.read_bytes()
    bad = tmp_path / "bad.glb"
    for length in (4, 9, 13, 40, len(data) // 2, len(data) - 40):
        bad.write_bytes(data[:length])
        with pytest.raises(GltfImportError):
            import_animation(bad, _skeleton(), _clip())


def test_an_accessor_without_data_reads_as_zeros(tmp_path) -> None:
    good = tmp_path / "good.glb"
    write_glb(good, _skeleton(), _clip(), name="x", armature=True)
    data = good.read_bytes()
    size = struct.unpack_from("<I", data, 12)[0]
    document = json.loads(data[20:20 + size])
    animation = document["animations"][0]
    channel = next(c for c in animation["channels"] if c["target"]["path"] == "translation")
    accessor = document["accessors"][animation["samplers"][channel["sampler"]]["output"]]
    del accessor["bufferView"]
    payload = json.dumps(document).encode()
    payload += b" " * (-len(payload) % 4)
    rest = data[20 + size:]
    good.write_bytes(struct.pack("<4sIIII", b"glTF", 2, 20 + len(payload) + len(rest), len(payload), 0x4E4F534A)
                     + payload + rest)
    import_animation(good, _skeleton(), _clip())


def test_packed_tracks_have_to_come_first() -> None:
    from tools.paa_motion.encode import PaaEncodeError

    clip = MotionClip(version=paa.PAA_VERSION, flags=paa.FLAG_PACKED, tag="", unit_scale=0.0, skeleton_path="",
                      duration=1.0, key_bytes=0, skeletal_bone_count=2, root_bone_count=0,
                      tracks=(BoneTrack(1, rotation=((0, ONE),)), BoneTrack(2, packed=True)))
    with pytest.raises(PaaEncodeError):
        encode_paa(clip)


BVH = """HIERARCHY
ROOT Hips
{
OFFSET 0 0 0
CHANNELS 3 ZROTATION Xrotation Yrotation
}
MOTION
Frames: 3
Frame Time: %s
1 2 3
4 5 6
%s
"""


def test_motion_capture_files_other_programs_write_still_load() -> None:
    from tools.paa_motion.bvh import parse_bvh

    motion = parse_bvh(BVH % ("0", "7 8"))  # no frame time, and cut off inside the last frame
    assert motion.fps == pytest.approx(30.0) and motion.frame_count == 2
    assert motion.joints[0].channels[0] == "Zrotation"


@pytest.mark.parametrize("time, row", [("abc", "7 8 9"), ("0.033", "7 nan 9"), ("0.033", "7 x 9")])
def test_motion_capture_values_that_are_no_numbers_are_named(time, row) -> None:
    from tools.paa_motion.bvh import BvhError, parse_bvh

    with pytest.raises(BvhError, match="not a number"):
        parse_bvh(BVH % (time, row))
