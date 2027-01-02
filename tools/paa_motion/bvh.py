"""Parse ASCII Biovision Hierarchy (`.bvh`) motion-capture files and sample transforms."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

from .pose import (
    IDENTITY_QUAT,
    Quat,
    Transform,
    Vec3,
    quat_multiply,
    quat_normalize,
    quat_rotate,
    quat_slerp,
)


class BvhError(ValueError):
    """Raised when a `.bvh` file is malformed or holds no motion frames."""


@dataclass(frozen=True)
class BvhJoint:
    name: str
    index: int
    parent_index: int
    offset: Vec3
    channels: Tuple[str, ...]
    end_site: Optional[Vec3] = None


@dataclass(frozen=True)
class BvhMotion:
    joints: Tuple[BvhJoint, ...]
    frame_time: float
    frames: Tuple[Tuple[float, ...], ...]
    unit_scale: float = 1.0

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def fps(self) -> float:
        return 1.0 / self.frame_time if self.frame_time > 1e-6 else 30.0

    @property
    def duration(self) -> float:
        if len(self.frames) <= 1:
            return max(0.0, self.frame_time)
        return (len(self.frames) - 1) * self.frame_time

    def joint_index(self, name: str) -> Optional[int]:
        for joint in self.joints:
            if joint.name == name:
                return joint.index
        return None

    def rest_world_transforms(self) -> Tuple[List[Vec3], List[Quat]]:
        """World-space joint origins (scaled to metres) and rest identity rotations."""

        positions: List[Vec3] = []
        rotations: List[Quat] = [IDENTITY_QUAT] * len(self.joints)
        for joint in self.joints:
            scaled = (
                joint.offset[0] * self.unit_scale,
                joint.offset[1] * self.unit_scale,
                joint.offset[2] * self.unit_scale,
            )
            if 0 <= joint.parent_index < joint.index:
                parent_pos = positions[joint.parent_index]
                positions.append((
                    parent_pos[0] + scaled[0],
                    parent_pos[1] + scaled[1],
                    parent_pos[2] + scaled[2],
                ))
            else:
                positions.append(scaled)
        return positions, rotations

    def evaluate_local_transforms(self, frame_index: float) -> List[Transform]:
        """Local transform for each joint at `frame_index` (supports fractional frames)."""

        if not self.frames:
            return [
                Transform(translation=(
                    j.offset[0] * self.unit_scale,
                    j.offset[1] * self.unit_scale,
                    j.offset[2] * self.unit_scale,
                ))
                for j in self.joints
            ]
        clamped = max(0.0, min(float(len(self.frames) - 1), float(frame_index)))
        i0 = int(math.floor(clamped))
        i1 = min(len(self.frames) - 1, i0 + 1)
        alpha = clamped - i0
        f0 = _sample_frame_locals(self.joints, self.frames[i0], self.unit_scale)
        if i0 == i1 or alpha <= 1e-6:
            return f0
        f1 = _sample_frame_locals(self.joints, self.frames[i1], self.unit_scale)
        out: List[Transform] = []
        for a, b in zip(f0, f1):
            out.append(Transform(
                translation=(
                    a.translation[0] + (b.translation[0] - a.translation[0]) * alpha,
                    a.translation[1] + (b.translation[1] - a.translation[1]) * alpha,
                    a.translation[2] + (b.translation[2] - a.translation[2]) * alpha,
                ),
                rotation=quat_slerp(a.rotation, b.rotation, alpha),
            ))
        return out

    def evaluate_world_transforms(self, frame_index: float) -> Tuple[List[Vec3], List[Quat]]:
        """World-space joint origins and orientations at `frame_index`."""

        locals_ = self.evaluate_local_transforms(frame_index)
        positions: List[Vec3] = [(0.0, 0.0, 0.0)] * len(self.joints)
        rotations: List[Quat] = [IDENTITY_QUAT] * len(self.joints)
        for joint in self.joints:
            local = locals_[joint.index]
            parent = joint.parent_index
            if parent < 0 or parent >= joint.index:
                positions[joint.index] = local.translation
                rotations[joint.index] = local.rotation
            else:
                offset = quat_rotate(rotations[parent], local.translation)
                pp = positions[parent]
                positions[joint.index] = (
                    pp[0] + offset[0],
                    pp[1] + offset[1],
                    pp[2] + offset[2],
                )
                rotations[joint.index] = quat_normalize(quat_multiply(rotations[parent], local.rotation))
        return positions, rotations


_VALID_CHANNELS = frozenset({
    "Xposition", "Yposition", "Zposition",
    "Xrotation", "Yrotation", "Zrotation",
})


def _axis_quat(axis: str, degrees: float) -> Quat:
    half = math.radians(degrees) * 0.5
    s = math.sin(half)
    c = math.cos(half)
    if axis == "Xrotation":
        return (s, 0.0, 0.0, c)
    if axis == "Yrotation":
        return (0.0, s, 0.0, c)
    if axis == "Zrotation":
        return (0.0, 0.0, s, c)
    return IDENTITY_QUAT


def _sample_frame_locals(
    joints: Sequence[BvhJoint],
    values: Sequence[float],
    unit_scale: float,
) -> List[Transform]:
    out: List[Transform] = []
    cursor = 0
    for joint in joints:
        tx = joint.offset[0] * unit_scale
        ty = joint.offset[1] * unit_scale
        tz = joint.offset[2] * unit_scale
        # Pos channels overwrite (root) or add to offset in BVH convention: for ROOT at origin
        # offset is typically 0, while child offsets represent bone length in parent frame.
        pos_seen = False
        px, py, pz = 0.0, 0.0, 0.0
        rot = IDENTITY_QUAT
        for ch in joint.channels:
            val = float(values[cursor])
            cursor += 1
            if ch == "Xposition":
                px = val * unit_scale
                pos_seen = True
            elif ch == "Yposition":
                py = val * unit_scale
                pos_seen = True
            elif ch == "Zposition":
                pz = val * unit_scale
                pos_seen = True
            else:
                # BVH applies channel rotations sequentially left-to-right in moving local axes.
                rot = quat_multiply(rot, _axis_quat(ch, val))
        if pos_seen:
            tx, ty, tz = px, py, pz
        out.append(Transform(translation=(tx, ty, tz), rotation=quat_normalize(rot)))
    return out


def _estimate_unit_scale(joints: Sequence[BvhJoint]) -> float:
    positions: List[Vec3] = []
    for j in joints:
        off = j.offset
        if 0 <= j.parent_index < j.index:
            pp = positions[j.parent_index]
            positions.append((pp[0] + off[0], pp[1] + off[1], pp[2] + off[2]))
        else:
            positions.append(off)
        if j.end_site is not None:
            cur = positions[-1]
            positions.append((cur[0] + j.end_site[0], cur[1] + j.end_site[1], cur[2] + j.end_site[2]))
    if not positions:
        return 1.0
    span_y = max(p[1] for p in positions) - min(p[1] for p in positions)
    span_z = max(p[2] for p in positions) - min(p[2] for p in positions)
    max_span = max(span_y, span_z)
    # Typical centimetre skeletons (Mixamo/CMU/Rokoko) span ~150..200 units vs ~1.6..1.9 in metres.
    return 0.01 if max_span > 5.0 else 1.0


_CHANNEL_NAMES = {name.lower(): name for name in _VALID_CHANNELS}


def _numbers(tokens: Sequence[str], line: str) -> Tuple[float, ...]:
    try:
        values = tuple(float(token) for token in tokens)
    except ValueError:
        values = (math.nan,)
    if not all(math.isfinite(value) for value in values):
        raise BvhError(f"The .bvh file has a value that is not a number: {line[:60]!r}")
    return values


def parse_bvh(source: Union[str, Path], *, unit_scale: Optional[float] = None) -> BvhMotion:
    """Read an ASCII `.bvh` file or text string into a `BvhMotion`."""

    if isinstance(source, Path) or (isinstance(source, str) and "\n" not in source and "\r" not in source and Path(source).is_file()):
        text = Path(source).read_text(encoding="utf-8-sig", errors="replace")
    else:
        text = str(source)

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or lines[0].upper() != "HIERARCHY":
        raise BvhError("Expected HIERARCHY header at start of .bvh file.")

    joints: List[Dict[str, object]] = []
    stack: List[int] = []
    in_end_site = False
    motion_idx: Optional[int] = None
    idx = 1
    while idx < len(lines):
        line = lines[idx]
        tokens = line.split()
        kw = tokens[0].upper()
        if kw == "MOTION":
            motion_idx = idx + 1
            break
        if kw in {"ROOT", "JOINT"}:
            name = line[len(tokens[0]):].strip()
            parent = stack[-1] if stack else -1
            joint_index = len(joints)
            joints.append({
                "name": name,
                "index": joint_index,
                "parent": parent,
                "offset": (0.0, 0.0, 0.0),
                "channels": (),
                "end_site": None,
            })
            stack.append(joint_index)
            in_end_site = False
        elif kw == "END" and len(tokens) >= 2 and tokens[1].upper() == "SITE":
            in_end_site = True
        elif kw == "{":
            pass
        elif kw == "}":
            if in_end_site:
                in_end_site = False
            elif stack:
                stack.pop()
        elif kw == "OFFSET":
            if len(tokens) < 4 or not stack:
                raise BvhError(f"Malformed OFFSET line: {line!r}")
            vec = _numbers(tokens[1:4], line)
            if in_end_site:
                joints[stack[-1]]["end_site"] = vec
            else:
                joints[stack[-1]]["offset"] = vec
        elif kw == "CHANNELS":
            if len(tokens) < 2 or not stack:
                raise BvhError(f"Malformed CHANNELS line: {line!r}")
            count = int(_numbers(tokens[1:2], line)[0])
            chans = tuple(_CHANNEL_NAMES.get(token.lower(), token) for token in tokens[2:2 + count])
            if len(chans) != count:
                raise BvhError(f"CHANNELS count mismatch on line: {line!r}")
            for c in chans:
                if c not in _VALID_CHANNELS:
                    raise BvhError(f"Unsupported BVH channel {c!r}")
            joints[stack[-1]]["channels"] = chans
        idx += 1

    if not joints:
        raise BvhError("No joints found in .bvh HIERARCHY.")
    if motion_idx is None:
        raise BvhError("Missing MOTION section in .bvh file.")

    parsed_joints = tuple(
        BvhJoint(
            name=str(item["name"]),
            index=int(item["index"]),  # type: ignore[arg-type]
            parent_index=int(item["parent"]),  # type: ignore[arg-type]
            offset=item["offset"],  # type: ignore[arg-type]
            channels=item["channels"],  # type: ignore[arg-type]
            end_site=item["end_site"],  # type: ignore[arg-type]
        )
        for item in joints
    )
    expected_channels = sum(len(j.channels) for j in parsed_joints)
    if expected_channels <= 0:
        raise BvhError(".bvh hierarchy has zero animated channels.")

    declared_frames: Optional[int] = None
    frame_time = 1.0 / 30.0
    frame_rows: List[Tuple[float, ...]] = []
    for number, line in enumerate(lines[motion_idx:], motion_idx):
        low = line.lower()
        if low.startswith("frames:"):
            declared_frames = int(_numbers([line.split(":", 1)[1].strip()], line)[0])
        elif low.startswith("frame time:"):
            stored = _numbers([line.split(":", 1)[1].strip()], line)[0]
            # Some exporters write zero; the 30 frames a second above is the better guess.
            frame_time = stored if stored > 1e-5 else frame_time
        else:
            tokens = line.replace(",", " ").split()
            if not tokens:
                continue
            if len(tokens) < expected_channels and frame_rows and number == len(lines) - 1:
                break  # A recording that stopped while it wrote its last frame.
            nums = _numbers(tokens, line)
            if len(nums) != expected_channels:
                raise BvhError(
                    f"BVH frame expected {expected_channels} channels, got {len(nums)}."
                )
            frame_rows.append(tuple(nums))

    if not frame_rows:
        raise BvhError(".bvh file contains no motion frames.")
    if declared_frames is not None and declared_frames > 0:
        frame_rows = frame_rows[:declared_frames]

    scale = float(unit_scale) if unit_scale is not None else _estimate_unit_scale(parsed_joints)
    return BvhMotion(
        joints=parsed_joints,
        frame_time=frame_time,
        frames=tuple(frame_rows),
        unit_scale=scale,
    )


__all__ = ["BvhError", "BvhJoint", "BvhMotion", "parse_bvh"]
