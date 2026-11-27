"""The built-in test poses CDMW shares between Blender Bridge and the Mesh Editor Rig page.

One table drives both: Blender Bridge turns a rule into a quaternion for its pose
package, and the Rig page turns the same rule into the Euler degrees its live pose
preview takes. A pose only ever turns bones; it never moves the bind pose, and the Rig
page never exports it.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence

POSE_NAMES = ("Rest", "Idle", "Arms Raised", "Crouch", "Walk Stride", "Weapon Swing")

#: pose -> ((bone name words, (axis x, y, z), degrees), ...); "L"/"R" sides mirror the angle.
PROCEDURAL_RULES: dict[str, tuple[tuple[tuple[str, ...], tuple[float, float, float], float], ...]] = {
    "Idle": ((("spine",), (1.0, 0.0, 0.0), 3.0), (("upperarm", "upper_arm"), (0.0, 0.0, 1.0), 8.0)),
    "Arms Raised": ((("upperarm", "upper_arm", "shoulder"), (0.0, 0.0, 1.0), 75.0),
                    (("forearm", "lowerarm"), (0.0, 0.0, 1.0), 20.0)),
    "Crouch": ((("thigh",), (1.0, 0.0, 0.0), 60.0), (("calf", "knee", "shin"), (1.0, 0.0, 0.0), -95.0),
               (("spine",), (1.0, 0.0, 0.0), 15.0)),
    "Walk Stride": ((("thigh",), (1.0, 0.0, 0.0), 28.0), (("calf", "knee", "shin"), (1.0, 0.0, 0.0), -20.0),
                    (("upperarm", "upper_arm"), (1.0, 0.0, 0.0), -18.0)),
    "Weapon Swing": ((("spine",), (0.0, 1.0, 0.0), 30.0), (("upperarm", "upper_arm"), (0.0, 0.0, 1.0), 70.0),
                     (("forearm", "lowerarm"), (0.0, 1.0, 0.0), 40.0)),
}
#: Anatomical world-space pose targets (+X=Left, +Y=Up, -Z=Forward) used when bones carry bind matrices.
#: Format per entry: (role_keywords, rx_deg, ry_deg, rz_deg, mirror_y, mirror_z, distribute_count)
#: where mirror_y/z negate angles on right-side bones; rx/ry/rz can also specify per-side (left, right) tuples.
_WORLD_POSE_RULES: dict[str, tuple[tuple[tuple[str, ...], object, object, object, bool, bool, bool], ...]] = {
    "Idle": (
        (("spine",), -3.0, 0.0, 0.0, False, False, True),
        (("upperarm", "upper_arm"), 5.0, 0.0, -5.0, False, True, False),
        (("forearm", "lowerarm"), 10.0, 0.0, 0.0, False, False, False),
    ),
    "Arms Raised": (
        (("upperarm", "upper_arm", "shoulder"), 10.0, 0.0, 65.0, False, True, False),
        (("forearm", "lowerarm"), 10.0, 0.0, 15.0, False, True, False),
    ),
    "Crouch": (
        (("thigh",), 65.0, 0.0, 0.0, False, False, False),
        (("calf", "knee", "shin"), -95.0, 0.0, 0.0, False, False, False),
        (("spine",), -18.0, 0.0, 0.0, False, False, True),
    ),
    "Walk Stride": (
        (("thigh",), (30.0, -24.0), 0.0, 0.0, False, False, False),
        (("calf", "knee", "shin"), (-18.0, -28.0), 0.0, 0.0, False, False, False),
        (("upperarm", "upper_arm"), (-18.0, 20.0), 0.0, 0.0, False, False, False),
        (("forearm", "lowerarm"), (15.0, 22.0), 0.0, 0.0, False, False, False),
        (("spine",), 0.0, 8.0, 0.0, False, False, True),
    ),
    "Weapon Swing": (
        (("spine",), -8.0, 24.0, 0.0, False, False, True),
        (("upperarm", "upper_arm"), (-18.0, 35.0), (-15.0, 35.0), (20.0, -55.0), False, False, False),
        (("forearm", "lowerarm"), (25.0, 25.0), (15.0, 50.0), 0.0, False, False, False),
        (("thigh",), (14.0, -10.0), 0.0, 0.0, False, False, False),
        (("calf", "knee", "shin"), (-15.0, -15.0), 0.0, 0.0, False, False, False),
    ),
}
#: For a rig no keyword matches: which bones (by hierarchy depth) turn, and how far, per pose.
GENERIC_POSE_RULES = {"Idle": (1, 6.0), "Arms Raised": (2, 70.0), "Crouch": (3, -60.0), "Walk Stride": (1, 25.0),
                      "Weapon Swing": (2, 45.0)}
_GENERIC_AXES = ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 1.0, 0.0))
_HELPER_TOKENS = frozenset({
    "sub", "twist", "dummy", "muscle", "helper", "front", "back", "side",
    "bottom", "top", "in", "out", "target", "ik", "nub", "end", "body",
})
_HELPER_SUBSTRINGS = ("twist", "dummy", "muscle", "helper", "clavicle_body")
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def side_sign(name: str) -> float:
    """-1 for a right-side bone, +1 otherwise (so a pose mirrors across the body)."""
    lowered = name.lower()
    tokens = lowered.replace("_", " ").replace(".", " ").replace("-", " ").split()
    if "r" in tokens or "right" in lowered or lowered.endswith(("_r", " r", ".r")):
        return -1.0
    return 1.0


def _is_helper_bone(name: str) -> bool:
    lowered = name.lower()
    if any(marker in lowered for marker in _HELPER_SUBSTRINGS):
        return True
    tokens = _TOKEN_RE.findall(lowered)
    return any(token in _HELPER_TOKENS for token in tokens)


def hierarchy_depths(bones: Iterable[object]) -> list[int]:
    depths: list[int] = []
    for index, bone in enumerate(bones):
        parent = int(getattr(bone, "parent_index", -1))
        depths.append(depths[parent] + 1 if 0 <= parent < index else 0)
    return depths


def _normalize(vec: tuple[float, float, float]) -> tuple[float, float, float]:
    length = math.sqrt(vec[0] * vec[0] + vec[1] * vec[1] + vec[2] * vec[2])
    if length <= 1e-12:
        return (0.0, 0.0, 0.0)
    return (vec[0] / length, vec[1] / length, vec[2] / length)


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _mat3_mul(a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, ...]:
    return tuple(
        a[r * 3 + 0] * b[0 + c] + a[r * 3 + 1] * b[3 + c] + a[r * 3 + 2] * b[6 + c]
        for r in range(3)
        for c in range(3)
    )


def _mat3_transpose(a: tuple[float, ...]) -> tuple[float, ...]:
    return (a[0], a[3], a[6], a[1], a[4], a[7], a[2], a[5], a[8])


def _world_euler_mat3(rx_deg: float, ry_deg: float, rz_deg: float) -> tuple[float, ...]:
    x, y, z = math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)
    cx, sx = math.cos(x), math.sin(x)
    cy, sy = math.cos(y), math.sin(y)
    cz, sz = math.cos(z), math.sin(z)
    rx = (1.0, 0.0, 0.0, 0.0, cx, -sx, 0.0, sx, cx)
    ry = (cy, 0.0, sy, 0.0, 1.0, 0.0, -sy, 0.0, cy)
    rz = (cz, -sz, 0.0, sz, cz, 0.0, 0.0, 0.0, 1.0)
    return _mat3_mul(rz, _mat3_mul(ry, rx))


def _axis_angle_from_mat3(r: tuple[float, ...]) -> tuple[tuple[float, float, float], float] | None:
    trace = max(-1.0, min(3.0, r[0] + r[4] + r[8]))
    cos_a = max(-1.0, min(1.0, (trace - 1.0) * 0.5))
    angle = math.acos(cos_a)
    if angle <= 1e-6:
        return None
    if math.pi - angle > 1e-4:
        axis = _normalize((r[7] - r[5], r[2] - r[6], r[3] - r[1]))
    else:
        diag = (r[0], r[4], r[8])
        major = max(range(3), key=diag.__getitem__)
        if major == 0:
            x = math.sqrt(max(0.0, (r[0] + 1.0) * 0.5))
            axis = _normalize((x, (r[1] + r[3]) / (4.0 * x) if x > 1e-6 else 0.0, (r[2] + r[6]) / (4.0 * x) if x > 1e-6 else 0.0))
        elif major == 1:
            y = math.sqrt(max(0.0, (r[4] + 1.0) * 0.5))
            axis = _normalize(((r[1] + r[3]) / (4.0 * y) if y > 1e-6 else 0.0, y, (r[5] + r[7]) / (4.0 * y) if y > 1e-6 else 0.0))
        else:
            z = math.sqrt(max(0.0, (r[8] + 1.0) * 0.5))
            axis = _normalize(((r[2] + r[6]) / (4.0 * z) if z > 1e-6 else 0.0, (r[5] + r[7]) / (4.0 * z) if z > 1e-6 else 0.0, z))
    if axis == (0.0, 0.0, 0.0):
        return None
    return (axis, math.degrees(angle))


def _mat3_from_axis_angle(axis: tuple[float, float, float], degrees: float) -> tuple[float, ...]:
    ax, ay, az = _normalize(axis)
    rad = math.radians(degrees)
    c, s = math.cos(rad), math.sin(rad)
    t = 1.0 - c
    return (
        t * ax * ax + c, t * ax * ay - s * az, t * ax * az + s * ay,
        t * ax * ay + s * az, t * ay * ay + c, t * ay * az - s * ax,
        t * ax * az - s * ay, t * ay * az + s * ax, t * az * az + c,
    )


def _euler_deg_from_mat3(r: tuple[float, ...]) -> tuple[float, float, float]:
    sy = max(-1.0, min(1.0, -r[6]))
    if abs(sy) < 0.999999:
        y = math.asin(sy)
        x = math.atan2(r[7], r[8])
        z = math.atan2(r[3], r[0])
    else:
        y = math.copysign(math.pi * 0.5, sy)
        x = math.atan2(-r[5], r[4])
        z = 0.0
    return (math.degrees(x), math.degrees(y), math.degrees(z))


def _skeleton_prefers_row_major(bones: Sequence[object]) -> bool:
    total_col = 0.0
    total_row = 0.0
    checked = 0
    for bone in bones:
        try:
            raw = tuple(float(v) for v in getattr(bone, "bind_matrix", ()))
        except (TypeError, ValueError, OverflowError):
            continue
        if len(raw) != 16 or any(not math.isfinite(v) for v in raw):
            continue
        total_col += abs(raw[3]) + abs(raw[7]) + abs(raw[11])
        total_row += abs(raw[12]) + abs(raw[13]) + abs(raw[14])
        checked += 1
    return checked > 0 and total_row > total_col and total_col <= 1e-5 * checked


def _bone_bind_orthonormal(bone: object, *, force_row_major: bool) -> tuple[float, ...] | None:
    try:
        raw = tuple(float(v) for v in getattr(bone, "bind_matrix", ()))
    except (TypeError, ValueError, OverflowError):
        return None
    if len(raw) != 16 or any(not math.isfinite(v) for v in raw):
        return None
    if not any(abs(v) > 1e-12 for v in raw):
        return None
    if force_row_major:
        # Row i of row-major bind matrix becomes column i in column-vector world basis.
        c0 = _normalize((raw[0], raw[1], raw[2]))
        c1_raw = (raw[4], raw[5], raw[6])
        c2_raw = (raw[8], raw[9], raw[10])
    else:
        c0 = _normalize((raw[0], raw[4], raw[8]))
        c1_raw = (raw[1], raw[5], raw[9])
        c2_raw = (raw[2], raw[6], raw[10])
    if c0 == (0.0, 0.0, 0.0):
        return None
    dot01 = _dot(c0, c1_raw)
    c1 = _normalize((c1_raw[0] - dot01 * c0[0], c1_raw[1] - dot01 * c0[1], c1_raw[2] - dot01 * c0[2]))
    if c1 == (0.0, 0.0, 0.0):
        return None
    c2 = _cross(c0, c1)
    if _dot(c2, c2_raw) < 0.0:
        c2 = (-c2[0], -c2[1], -c2[2])
    return (c0[0], c1[0], c2[0], c0[1], c1[1], c2[1], c0[2], c1[2], c2[2])


def _resolve_angle(spec: object, sign: float) -> float:
    if isinstance(spec, tuple):
        return float(spec[0] if sign >= 0.0 else spec[1])
    return float(spec)


def _world_pose_axis_turns(bones: Sequence[object], pose: str) -> dict[int, tuple[tuple[float, float, float], float]]:
    rules = _WORLD_POSE_RULES.get(pose, ())
    if not rules:
        return {}
    force_row_major = _skeleton_prefers_row_major(bones)
    accum_rot: dict[int, tuple[float, ...]] = {}
    for words, rx_spec, ry_spec, rz_spec, mirror_y, mirror_z, distribute in rules:
        matches: list[int] = []
        for ordinal, bone in enumerate(bones):
            name = str(getattr(bone, "name", ""))
            lowered = name.lower()
            if _is_helper_bone(name):
                continue
            if any(word in lowered for word in words):
                matches.append(ordinal)
        if not matches:
            continue
        divisor = float(len(matches)) if distribute else 1.0
        for ordinal in matches:
            name = str(getattr(bones[ordinal], "name", ""))
            sign = side_sign(name)
            rx = _resolve_angle(rx_spec, sign) / divisor
            ry = (_resolve_angle(ry_spec, sign) * (sign if mirror_y else 1.0)) / divisor
            rz = (_resolve_angle(rz_spec, sign) * (sign if mirror_z else 1.0)) / divisor
            world_rot = _world_euler_mat3(rx, ry, rz)
            prev = accum_rot.get(ordinal)
            accum_rot[ordinal] = world_rot if prev is None else _mat3_mul(world_rot, prev)
    turns: dict[int, tuple[tuple[float, float, float], float]] = {}
    for ordinal, world_rot in accum_rot.items():
        basis = _bone_bind_orthonormal(bones[ordinal], force_row_major=force_row_major)
        local_rot = world_rot if basis is None else _mat3_mul(_mat3_transpose(basis), _mat3_mul(world_rot, basis))
        turn = _axis_angle_from_mat3(local_rot)
        if turn is not None:
            turns[ordinal] = turn
    return turns


def pose_axis_turns(bones: Iterable[object], pose: str) -> dict[int, tuple[tuple[float, float, float], float]]:
    """Bone ordinal -> (axis, degrees) for a pose; never empty on a rig with two bones."""
    bones = list(bones)
    if pose == "Rest" or not bones:
        return {}
    force_row_major = _skeleton_prefers_row_major(bones)
    has_bind_frames = any(_bone_bind_orthonormal(bone, force_row_major=force_row_major) is not None for bone in bones)
    if has_bind_frames and pose in _WORLD_POSE_RULES:
        turns = _world_pose_axis_turns(bones, pose)
    else:
        turns = {}
        for words, axis, degrees in PROCEDURAL_RULES.get(pose, ()):
            for ordinal, bone in enumerate(bones):
                name_str = str(getattr(bone, "name", ""))
                if _is_helper_bone(name_str):
                    continue
                if any(word in name_str.lower() for word in words) and ordinal not in turns:
                    turns[ordinal] = (axis, degrees * side_sign(name_str))
    if not turns and len(bones) > 1 and pose in GENERIC_POSE_RULES:
        depth_wanted, degrees = GENERIC_POSE_RULES[pose]
        depths = hierarchy_depths(bones)
        chosen = [i for i, d in enumerate(depths) if d == depth_wanted] or [i for i, d in enumerate(depths) if d > 0]
        for order, ordinal in enumerate(chosen[:4]):
            turns[ordinal] = (_GENERIC_AXES[order % 3], degrees * (1 if order % 2 == 0 else -1))
    return turns


def stress_pose_rotations(bones: Iterable[object], pose: str) -> dict[int, tuple[float, float, float]]:
    """Skeleton bone index -> XYZ Euler degrees for the Rig page's live pose preview.

    Stub rigs without bind matrices keep direct cardinal-axis degrees; skeletons with
    bind matrices rotate anatomically in world space mapped into each primary bone's frame.
    ``Rest`` (or an unknown pose) is empty: the bind pose.
    """
    bones = list(bones)
    rotations: dict[int, tuple[float, float, float]] = {}
    for ordinal, (axis, degrees) in pose_axis_turns(bones, pose).items():
        index = int(getattr(bones[ordinal], "index", ordinal))
        if axis in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
            rotations[index] = tuple(float(component) * float(degrees) for component in axis)  # type: ignore[assignment]
        else:
            rotations[index] = _euler_deg_from_mat3(_mat3_from_axis_angle(axis, float(degrees)))
    return rotations


__all__ = ["GENERIC_POSE_RULES", "POSE_NAMES", "PROCEDURAL_RULES", "hierarchy_depths", "pose_axis_turns",
           "side_sign", "stress_pose_rotations"]
