"""Canonical 52-slot humanoid rig taxonomy, body-facing basis, and reference stance.

All canonical math operates in right-handed body axes (`+X` left, `+Y` up, `-Z` forward),
matching Crimson Desert's character orientation. Foreign skeletons (Mixamo, glTF, FBX, VRM,
Character Creator, Unreal, Unity, Rigify, ValveBiped, CMU) are mapped into this common
coordinate frame and reference stance before transferring motion or fitting proportions.
"""

from __future__ import annotations

import math
import re
from typing import Dict, Mapping, Optional, Sequence, Tuple

from .pose import IDENTITY_QUAT, Matrix, Quat, Vec3, quat_multiply, quat_normalize, quat_rotate

Mat3 = Tuple[
    Tuple[float, float, float],
    Tuple[float, float, float],
    Tuple[float, float, float],
]

BODY_SLOTS: Tuple[str, ...] = (
    "hips",
    "spine",
    "spine1",
    "spine2",
    "neck",
    "head",
    "left_shoulder",
    "left_upper_arm",
    "left_forearm",
    "left_hand",
    "right_shoulder",
    "right_upper_arm",
    "right_forearm",
    "right_hand",
    "left_thigh",
    "left_shin",
    "left_foot",
    "left_toe",
    "right_thigh",
    "right_shin",
    "right_foot",
    "right_toe",
)

_DIGIT_NAMES: Tuple[str, ...] = ("thumb", "index", "middle", "ring", "pinky")

FINGER_SLOTS: Tuple[str, ...] = tuple(
    f"{side}_{digit}{joint}"
    for side in ("left", "right")
    for digit in _DIGIT_NAMES
    for joint in (1, 2, 3)
)

ALL_SLOTS: Tuple[str, ...] = BODY_SLOTS + FINGER_SLOTS

BIP01_SLOT_ALIASES: Dict[str, Tuple[str, ...]] = {
    "hips": ("bip01pelvis", "pelvis", "bip01"),
    "spine": ("bip01spine",),
    "spine1": ("bip01spine1",),
    "spine2": ("bip01spine2", "bip01chest"),
    "neck": ("bip01neck", "bip01neck1"),
    "head": ("bip01head",),
    "left_shoulder": ("bip01lclavicle", "bip01leftclavicle"),
    "left_upper_arm": ("bip01lupperarm", "bip01leftupperarm"),
    "left_forearm": ("bip01lforearm", "bip01leftforearm"),
    "left_hand": ("bip01lhand", "bip01lefthand"),
    "right_shoulder": ("bip01rclavicle", "bip01rightclavicle"),
    "right_upper_arm": ("bip01rupperarm", "bip01rightupperarm"),
    "right_forearm": ("bip01rforearm", "bip01rightforearm"),
    "right_hand": ("bip01rhand", "bip01righthand"),
    "left_thigh": ("bip01lthigh", "bip01leftthigh"),
    "left_shin": ("bip01lcalf", "bip01leftcalf"),
    "left_foot": ("bip01lfoot", "bip01leftfoot"),
    "left_toe": ("bip01ltoe0", "bip01lefttoe0", "bip01ltoe"),
    "right_thigh": ("bip01rthigh", "bip01rightthigh"),
    "right_shin": ("bip01rcalf", "bip01rightcalf"),
    "right_foot": ("bip01rfoot", "bip01rightfoot"),
    "right_toe": ("bip01rtoe0", "bip01righttoe0", "bip01rtoe"),
    "left_thumb1": ("bip01lfinger0",),
    "left_thumb2": ("bip01lfinger01",),
    "left_thumb3": ("bip01lfinger02",),
    "left_index1": ("bip01lfinger1",),
    "left_index2": ("bip01lfinger11",),
    "left_index3": ("bip01lfinger12",),
    "left_middle1": ("bip01lfinger2",),
    "left_middle2": ("bip01lfinger21",),
    "left_middle3": ("bip01lfinger22",),
    "left_ring1": ("bip01lfinger3",),
    "left_ring2": ("bip01lfinger31",),
    "left_ring3": ("bip01lfinger32",),
    "left_pinky1": ("bip01lfinger4",),
    "left_pinky2": ("bip01lfinger41",),
    "left_pinky3": ("bip01lfinger42",),
    "right_thumb1": ("bip01rfinger0",),
    "right_thumb2": ("bip01rfinger01",),
    "right_thumb3": ("bip01rfinger02",),
    "right_index1": ("bip01rfinger1",),
    "right_index2": ("bip01rfinger11",),
    "right_index3": ("bip01rfinger12",),
    "right_middle1": ("bip01rfinger2",),
    "right_middle2": ("bip01rfinger21",),
    "right_middle3": ("bip01rfinger22",),
    "right_ring1": ("bip01rfinger3",),
    "right_ring2": ("bip01rfinger31",),
    "right_ring3": ("bip01rfinger32",),
    "right_pinky1": ("bip01rfinger4",),
    "right_pinky2": ("bip01rfinger41",),
    "right_pinky3": ("bip01rfinger42",),
}

_RIG_PREFIXES: Tuple[str, ...] = (
    "mixamorig",
    "bip001",
    "bip01",
    "ccbase",
    "jbipc",
    "jbipl",
    "jbipr",
    "jbip",
    "def",
    "valvebiped",
    "bip",
)

_SIDED_PART_MAP: Tuple[Tuple[str, str], ...] = (
    ("clavicle", "shoulder"),
    ("collar", "shoulder"),
    ("shoulder", "shoulder"),
    ("arm", "upper_arm"),
    ("upperarm", "upper_arm"),
    ("uparm", "upper_arm"),
    ("forearm", "forearm"),
    ("lowerarm", "forearm"),
    ("elbow", "forearm"),
    ("hand", "hand"),
    ("wrist", "hand"),
    ("upleg", "thigh"),
    ("upperleg", "thigh"),
    ("thigh", "thigh"),
    ("leg", "shin"),
    ("lowerleg", "shin"),
    ("shin", "shin"),
    ("calf", "shin"),
    ("knee", "shin"),
    ("foot", "foot"),
    ("ankle", "foot"),
    ("toebase", "toe"),
    ("toe0", "toe"),
    ("toes", "toe"),
    ("toe", "toe"),
    ("ball", "toe"),
)

_PHALANGES = ("proximal", "intermediate", "distal")
_THUMBS = ("thumbmetacarpal", "thumbproximal", "thumbdistal")


def compact_bone_name(raw: str) -> str:
    """Normalize a bone name by stripping namespaces, Blender suffixes, and rig prefixes."""

    text = str(raw or "").strip()
    for sep in (":", "|", "/"):
        if sep in text:
            text = text.rsplit(sep, 1)[-1]
    text = re.sub(r"\.\d{3}$", "", text)
    compact = re.sub(r"[^a-z0-9]+", "", text.lower())
    # Mixamo numbered namespaces (`mixamorig1:Hips` -> `mixamorig1hips`)
    if compact.startswith("mixamorig"):
        stripped = re.sub(r"^mixamorig\d*", "", compact)
        if stripped:
            return stripped
    changed = True
    while changed:
        changed = False
        for prefix in _RIG_PREFIXES:
            if len(compact) > len(prefix) and compact.startswith(prefix):
                side = "l" if prefix == "jbipl" else "r" if prefix == "jbipr" else ""
                compact = side + compact[len(prefix):]
                changed = True
                break
    return compact


def _split_sided(name: str) -> Optional[Tuple[str, str]]:
    """Return `(side, part)` when `name` begins or ends with `left`/`right`/`l`/`r`."""

    for word, side in (("left", "left"), ("right", "right"), ("l", "left"), ("r", "right")):
        if len(name) <= len(word):
            continue
        if name.startswith(word):
            return side, name[len(word):]
        if name.endswith(word):
            return side, name[: -len(word)]
    return None


def _match_finger_part(part: str) -> Optional[str]:
    for digit_idx, digit in enumerate(_DIGIT_NAMES):
        alt = "little" if digit_idx == 4 else digit
        for joint_idx in range(3):
            ordinal = str(joint_idx + 1)
            zero = f"0{ordinal}"
            biped = f"finger{digit_idx}{'' if joint_idx == 0 else str(joint_idx)}"
            candidates = [
                biped,
                f"{digit}{ordinal}",
                f"{digit}{zero}",
                f"hand{digit}{ordinal}",
                f"{alt}{ordinal}",
                f"{alt}{zero}",
                f"f{digit}{zero}",
                f"f{alt}{zero}",
            ]
            if digit_idx > 0:
                candidates.append(f"{alt}{_PHALANGES[joint_idx]}")
                candidates.append(f"{digit}{_PHALANGES[joint_idx]}")
            else:
                candidates.append(_THUMBS[joint_idx])
            if part in candidates:
                return f"{digit}{ordinal}"
    return None


def canonical_slot_for_name(raw: str, *, numbered_spine: bool = False) -> Optional[str]:
    """Map a bone name from any common humanoid convention to a canonical slot or `None`."""

    name = compact_bone_name(raw)
    if not name:
        return None
    if name in ("pelvis", "hips", "hip"):
        return "hips"
    if numbered_spine:
        if name in ("spine1", "spine01"):
            return "spine"
        if name in ("spine2", "spine02"):
            return "spine1"
        if name in ("spine3", "spine03", "spine4", "spine04", "spine5", "spine05"):
            return "spine2"
    if name in ("spine", "spine01", "abdomen", "waist"):
        return "spine"
    if name in ("spine1", "spine02", "spine001", "chest"):
        return "spine1"
    if name in ("spine2", "spine03", "spine3", "spine04", "spine05", "spine002", "spine003", "upperchest"):
        return "spine2"
    if name in ("neck", "neck01", "neck1"):
        return "neck"
    if name in ("head", "head01"):
        return "head"

    # Try every side token position (`LeftUpperArm`, `upper_arm.L`, `Hand_R`, `LThigh`).
    for word, side in (("left", "left"), ("right", "right"), ("l", "left"), ("r", "right")):
        if len(name) <= len(word):
            continue
        parts = []
        if name.startswith(word):
            parts.append(name[len(word):])
        if name.endswith(word):
            parts.append(name[: -len(word)])
        for part in parts:
            for alias, canonical in _SIDED_PART_MAP:
                if part == alias:
                    return f"{side}_{canonical}"
            finger = _match_finger_part(part)
            if finger is not None:
                return f"{side}_{finger}"
    return None


def detect_numbered_spine(names: Sequence[str]) -> bool:
    """True when a rig uses `Spine1/2/3` without an unnumbered `Spine`."""

    has_plain = False
    has_third = False
    for raw in names:
        c = compact_bone_name(raw)
        if c in ("spine", "abdomen", "waist"):
            has_plain = True
        if c in ("spine3", "spine03", "spine4", "spine04", "spine5", "spine05"):
            has_third = True
    return has_third and not has_plain


# ── vector & 3x3 matrix primitives ───────────────────────────────────


def _v_sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _v_add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _v_scale(v: Vec3, s: float) -> Vec3:
    return (v[0] * s, v[1] * s, v[2] * s)


def _v_dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _v_cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _v_len(v: Vec3) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def _v_norm(v: Vec3, fallback: Vec3 = (0.0, 1.0, 0.0)) -> Vec3:
    ln = _v_len(v)
    return (v[0] / ln, v[1] / ln, v[2] / ln) if ln > 1e-8 else fallback


def _quat_conj(q: Quat) -> Quat:
    return (-q[0], -q[1], -q[2], q[3])


def _shortest_arc(u: Vec3, v: Vec3) -> Quat:
    ul = _v_len(u)
    vl = _v_len(v)
    if ul < 1e-8 or vl < 1e-8:
        return IDENTITY_QUAT
    ua = (u[0] / ul, u[1] / ul, u[2] / ul)
    va = (v[0] / vl, v[1] / vl, v[2] / vl)
    dot = max(-1.0, min(1.0, _v_dot(ua, va)))
    if dot > 0.99999:
        return IDENTITY_QUAT
    if dot < -0.99999:
        axis = _v_cross(ua, (0.0, 1.0, 0.0))
        if _v_len(axis) < 1e-5:
            axis = _v_cross(ua, (1.0, 0.0, 0.0))
        axis = _v_norm(axis)
        return (axis[0], axis[1], axis[2], 0.0)
    c = _v_cross(ua, va)
    return quat_normalize((c[0], c[1], c[2], 1.0 + dot))


def _frame_basis(direction: Vec3, hint: Vec3) -> Mat3:
    x = _v_norm(direction, (1.0, 0.0, 0.0))
    z = _v_cross(x, hint)
    if _v_len(z) < 1e-6:
        ortho = (0.0, 0.0, 1.0) if abs(x[2]) < 0.8 else (0.0, 1.0, 0.0)
        z = _v_cross(x, ortho)
    z = _v_norm(z, (0.0, 0.0, 1.0))
    y = _v_norm(_v_cross(z, x), (0.0, 1.0, 0.0))
    return (x, y, z)


def _frame_arc(from_dir: Vec3, from_hint: Vec3, to_dir: Vec3, to_hint: Vec3) -> Quat:
    """Shortest proper rotation carrying row-basis `(from_dir, from_hint)` to `(to_dir, to_hint)`."""

    fa = _frame_basis(from_dir, from_hint)
    fb = _frame_basis(to_dir, to_hint)
    # Row-vector matrices: R = fa^T * fb (so v * fa^T * fb transforms basis fa -> fb)
    r = mat3_mul(mat3_transpose(fa), fb)
    return quat_from_mat3(r)


def mat3_from_quat(q: Quat) -> Mat3:
    """Row-vector 3x3 rotation matrix for quaternion `q` (matches `pose.matrix_of`)."""

    x, y, z, w = quat_normalize(q)
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return (
        (1.0 - 2.0 * (yy + zz), 2.0 * (xy + wz), 2.0 * (xz - wy)),
        (2.0 * (xy - wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz + wx)),
        (2.0 * (xz + wy), 2.0 * (yz - wx), 1.0 - 2.0 * (xx + yy)),
    )


def quat_from_mat3(m: Mat3) -> Quat:
    """Extract normalized quaternion from row-vector 3x3 rotation matrix `m`."""

    # Column-vector entries are transpose of row-vector rows.
    m00, m01, m02 = m[0][0], m[1][0], m[2][0]
    m10, m11, m12 = m[0][1], m[1][1], m[2][1]
    m20, m21, m22 = m[0][2], m[1][2], m[2][2]
    trace = m00 + m11 + m22
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        q = ((m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s, 0.25 * s)
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        q = (0.25 * s, (m01 + m10) / s, (m02 + m20) / s, (m21 - m12) / s)
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        q = ((m01 + m10) / s, 0.25 * s, (m12 + m21) / s, (m02 - m20) / s)
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        q = ((m02 + m20) / s, (m12 + m21) / s, 0.25 * s, (m10 - m01) / s)
    return quat_normalize(q)


def mat3_mul(a: Mat3, b: Mat3) -> Mat3:
    return tuple(  # type: ignore[return-value]
        tuple(
            a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j]
            for j in range(3)
        )
        for i in range(3)
    )


def mat3_transpose(m: Mat3) -> Mat3:
    return (
        (m[0][0], m[1][0], m[2][0]),
        (m[0][1], m[1][1], m[2][1]),
        (m[0][2], m[1][2], m[2][2]),
    )


def mat3_vec(v: Vec3, m: Mat3) -> Vec3:
    """Row-vector transform `v * m`."""

    return (
        v[0] * m[0][0] + v[1] * m[1][0] + v[2] * m[2][0],
        v[0] * m[0][1] + v[1] * m[1][1] + v[2] * m[2][1],
        v[0] * m[0][2] + v[1] * m[1][2] + v[2] * m[2][2],
    )


def rotation_mat3_from_matrix16(m: Matrix) -> Mat3:
    """Shear-safe Gram-Schmidt orthonormalized 3x3 rotation rows from a 4x4 row-major matrix."""

    rx: Vec3 = (m[0], m[1], m[2])
    ry: Vec3 = (m[4], m[5], m[6])
    x = _v_norm(rx, (1.0, 0.0, 0.0))
    z_raw = _v_cross(x, ry)
    if _v_len(z_raw) < 1e-6:
        z_raw = _v_cross(x, (0.0, 1.0, 0.0) if abs(x[1]) < 0.8 else (0.0, 0.0, 1.0))
    z = _v_norm(z_raw, (0.0, 0.0, 1.0))
    y = _v_norm(_v_cross(z, x), (0.0, 1.0, 0.0))
    return (x, y, z)


# ── body facing, rest-pose scoring & reference stance ────────────────


def compute_body_facing(canonical_rest_pos: Mapping[str, Vec3]) -> Mat3:
    """Orthogonal 3x3 row-basis `(left, up, back)` mapping body axes into world axes.

    Using `to_body = mat3_transpose(facing)`, `mat3_vec(world_pos, to_body)` maps any
    skeleton into body axes (`+X` left, `+Y` up, `-Z` forward), and conjugation
    `facing @ R_world @ to_body` converts world rotations into proper body-space rotations
    even when the source skeleton uses `+Z` forward (`det(facing) = -1`).
    """

    left: Vec3 = (1.0, 0.0, 0.0)
    for l_slot, r_slot in (("left_thigh", "right_thigh"), ("left_upper_arm", "right_upper_arm")):
        lp = canonical_rest_pos.get(l_slot)
        rp = canonical_rest_pos.get(r_slot)
        if lp is None or rp is None:
            continue
        width = (lp[0] - rp[0], 0.0, lp[2] - rp[2])
        if _v_len(width) > 1e-4:
            left = _v_norm(width)
            break
    up: Vec3 = (0.0, 1.0, 0.0)
    ahead = _v_cross(left, up)
    toes_dot = 0.0
    for f_slot, t_slot in (("left_foot", "left_toe"), ("right_foot", "right_toe")):
        fp = canonical_rest_pos.get(f_slot)
        tp = canonical_rest_pos.get(t_slot)
        if fp is None or tp is None:
            continue
        reach = (tp[0] - fp[0], 0.0, tp[2] - fp[2])
        if _v_len(reach) > 1e-4:
            toes_dot += _v_dot(_v_norm(reach), ahead)
    back = ahead if toes_dot < -0.35 else (-ahead[0], -ahead[1], -ahead[2])
    return (left, up, back)


def measure_leg_length(canonical_rest_pos: Mapping[str, Vec3]) -> float:
    """Thigh + shin length in metres, with arm fallback for torso-only rigs."""

    def span(a: str, b: str) -> float:
        pa, pb = canonical_rest_pos.get(a), canonical_rest_pos.get(b)
        return _v_len(_v_sub(pb, pa)) if pa is not None and pb is not None else 0.0

    legs = []
    for side in ("left", "right"):
        if all(f"{side}_{part}" in canonical_rest_pos for part in ("thigh", "shin", "foot")):
            legs.append(span(f"{side}_thigh", f"{side}_shin") + span(f"{side}_shin", f"{side}_foot"))
    if legs:
        return max(0.05, sum(legs) / len(legs))
    for side in ("left", "right"):
        if all(f"{side}_{part}" in canonical_rest_pos for part in ("upper_arm", "forearm", "hand")):
            arm_len = span(f"{side}_upper_arm", f"{side}_forearm") + span(f"{side}_forearm", f"{side}_hand")
            if arm_len > 1e-4:
                return max(0.05, arm_len * 1.6)
    return 0.88


def estimate_rest_floor_y(canonical_rest_pos: Mapping[str, Vec3], leg_length: float) -> float:
    """Rest stance floor height (just under toes or ankle height below ankles)."""

    floor = float("inf")
    for slot in ("left_toe", "right_toe"):
        p = canonical_rest_pos.get(slot)
        if p is not None:
            floor = min(floor, p[1] - 0.025 * leg_length)
    for slot in ("left_foot", "right_foot"):
        p = canonical_rest_pos.get(slot)
        if p is not None:
            floor = min(floor, p[1] - 0.085 * leg_length)
    if math.isfinite(floor):
        return floor
    hips = canonical_rest_pos.get("hips", (0.0, leg_length * 1.1, 0.0))
    return hips[1] - leg_length * 1.1


def rest_pose_distance(canonical_rest_pos: Mapping[str, Vec3]) -> float:
    """Score how far a candidate rest pose is from a neutral standing stance (lower = better)."""

    def away(d: Vec3, wanted: Vec3) -> float:
        if _v_len(d) < 1e-6:
            return 1.0
        return 1.0 - _v_dot(_v_norm(d), wanted)

    facing = compute_body_facing(canonical_rest_pos)
    left_axis = facing[0]
    up: Vec3 = (0.0, 1.0, 0.0)
    down: Vec3 = (0.0, -1.0, 0.0)
    total = 0.0

    for a, b in (
        ("left_thigh", "left_shin"),
        ("left_shin", "left_foot"),
        ("right_thigh", "right_shin"),
        ("right_shin", "right_foot"),
    ):
        pa, pb = canonical_rest_pos.get(a), canonical_rest_pos.get(b)
        if pa is not None and pb is not None:
            total += away(_v_sub(pb, pa), down)

    top_slot = "neck" if "neck" in canonical_rest_pos else "head" if "head" in canonical_rest_pos else None
    if "hips" in canonical_rest_pos and top_slot is not None:
        total += 2.0 * away(_v_sub(canonical_rest_pos[top_slot], canonical_rest_pos["hips"]), up)

    if all(
        s in canonical_rest_pos
        for s in ("left_upper_arm", "left_forearm", "right_upper_arm", "right_forearm")
    ):
        la = _v_sub(canonical_rest_pos["left_forearm"], canonical_rest_pos["left_upper_arm"])
        ra = _v_sub(canonical_rest_pos["right_forearm"], canonical_rest_pos["right_upper_arm"])
        dot_l = _v_dot(ra, left_axis)
        ra_mirrored = _v_sub(ra, _v_scale(left_axis, 2.0 * dot_l))
        total += away(ra_mirrored, _v_norm(la))
    return total


def fill_missing_body_places(positions_body: Mapping[str, Vec3], leg_length: float) -> Dict[str, Vec3]:
    """Ensure every one of the 22 `BODY_SLOTS` has a plausible body-axis position."""

    out: Dict[str, Vec3] = {s: positions_body[s] for s in BODY_SLOTS if s in positions_body}
    up: Vec3 = (0.0, 1.0, 0.0)
    hips = out.setdefault("hips", (0.0, leg_length * 1.1, 0.0))

    if "left_upper_arm" in out and "right_upper_arm" in out:
        shoulders = _v_scale(_v_add(out["left_upper_arm"], out["right_upper_arm"]), 0.5)
    else:
        shoulders = _v_add(hips, _v_scale(up, leg_length * 0.6))

    if "neck" not in out:
        if "head" in out:
            out["neck"] = _v_add(_v_scale(shoulders, 0.6), _v_scale(out["head"], 0.4))
        else:
            out["neck"] = _v_add(shoulders, _v_scale(up, leg_length * 0.05))
    if "head" not in out:
        out["head"] = _v_add(out["neck"], _v_scale(up, leg_length * 0.1))

    neck = out["neck"]
    if "spine" not in out:
        out["spine"] = _v_add(_v_scale(hips, 0.82), _v_scale(neck, 0.18))
    spine = out["spine"]
    if "spine1" not in out:
        out["spine1"] = _v_add(_v_scale(spine, 0.65), _v_scale(neck, 0.35))
    if "spine2" not in out:
        out["spine2"] = _v_add(_v_scale(spine, 0.35), _v_scale(neck, 0.65))
    spine2 = out["spine2"]

    for side in ("left", "right"):
        sign = 1.0 if side == "left" else -1.0
        across: Vec3 = (sign, 0.0, 0.0)
        ua = out.setdefault(f"{side}_upper_arm", _v_add(spine2, _v_scale(across, leg_length * 0.2)))
        out.setdefault(f"{side}_shoulder", _v_add(_v_scale(spine2, 0.7), _v_scale(ua, 0.3)))
        fa = out.setdefault(f"{side}_forearm", _v_add(ua, _v_scale(across, leg_length * 0.33)))
        out.setdefault(f"{side}_hand", _v_add(fa, _v_scale(_v_sub(fa, ua), 0.95)))

        th = out.setdefault(f"{side}_thigh", _v_add(hips, _v_scale(across, leg_length * 0.11)))
        sh = out.setdefault(f"{side}_shin", _v_add(th, (0.0, -0.5 * leg_length, 0.0)))
        ft = out.setdefault(f"{side}_foot", _v_add(sh, (0.0, -0.5 * leg_length, 0.0)))
        out.setdefault(f"{side}_toe", _v_add(ft, (0.0, -0.06 * leg_length, -0.15 * leg_length)))
    return out


def compute_reference_stance(positions_body: Mapping[str, Vec3]) -> Dict[str, Quat]:
    """Body-space alignment quaternions bringing a skeleton into the canonical T-pose stance.

    Arms level along `±X` with palms down (thumb ahead `-Z`), legs straight down `-Y`,
    and feet yawed forward toward `-Z` while preserving rest floor slope.
    """

    align: Dict[str, Quat] = {slot: IDENTITY_QUAT for slot in ALL_SLOTS}
    down: Vec3 = (0.0, -1.0, 0.0)
    fwd: Vec3 = (0.0, 0.0, -1.0)

    def aim(slot: str, nxt: str, direction: Vec3) -> bool:
        a, b = positions_body.get(slot), positions_body.get(nxt)
        if a is None or b is None:
            return False
        d = _v_sub(b, a)
        if _v_len(d) < 1e-4:
            return False
        align[slot] = _shortest_arc(d, direction)
        return True

    for side in ("left", "right"):
        out_dir: Vec3 = (1.0 if side == "left" else -1.0, 0.0, 0.0)
        ua, fa, hd = f"{side}_upper_arm", f"{side}_forearm", f"{side}_hand"
        aim(ua, fa, out_dir)
        if not aim(fa, hd, out_dir):
            align[fa] = align[ua]

        th, sh, ft, toe = f"{side}_thigh", f"{side}_shin", f"{side}_foot", f"{side}_toe"
        aim(th, sh, down)
        if not aim(sh, ft, down):
            align[sh] = align[th]
        if ft in positions_body and toe in positions_body:
            td = _v_sub(positions_body[toe], positions_body[ft])
            td_flat = (td[0], 0.0, td[2])
            if _v_len(td_flat) > 1e-4:
                align[ft] = _shortest_arc(td_flat, fwd)
        align[toe] = align[ft]

        mid1 = f"{side}_middle1"
        idx1 = f"{side}_index1"
        pnk1 = f"{side}_pinky1"
        align[hd] = align[fa]
        if hd in positions_body and mid1 in positions_body:
            reach = _v_sub(positions_body[mid1], positions_body[hd])
            if _v_len(reach) > 1e-4:
                if idx1 in positions_body and pnk1 in positions_body:
                    span_ip = _v_sub(positions_body[idx1], positions_body[pnk1])
                    if _v_len(span_ip) > 1e-4:
                        align[hd] = _frame_arc(reach, span_ip, out_dir, fwd)
                    else:
                        align[hd] = _shortest_arc(reach, out_dir)
                else:
                    align[hd] = _shortest_arc(reach, out_dir)

        hand_q = align[hd]
        for digit_idx, digit in enumerate(_DIGIT_NAMES):
            for joint_idx in (1, 2, 3):
                slot = f"{side}_{digit}{joint_idx}"
                align[slot] = hand_q
                if digit_idx == 0 or slot not in positions_body:
                    continue  # Thumbs keep their varied anatomical rest angles.
                nxt_slot = f"{side}_{digit}{joint_idx + 1}" if joint_idx < 3 else None
                if nxt_slot and nxt_slot in positions_body:
                    seg = quat_rotate(hand_q, _v_sub(positions_body[nxt_slot], positions_body[slot]))
                    if _v_len(seg) > 3e-5:
                        align[slot] = quat_normalize(quat_multiply(_shortest_arc(seg, out_dir), hand_q))
                elif joint_idx > 1:
                    align[slot] = align[f"{side}_{digit}{joint_idx - 1}"]

    return align


__all__ = [
    "ALL_SLOTS",
    "BIP01_SLOT_ALIASES",
    "BODY_SLOTS",
    "FINGER_SLOTS",
    "Mat3",
    "canonical_slot_for_name",
    "compact_bone_name",
    "compute_body_facing",
    "compute_reference_stance",
    "detect_numbered_spine",
    "estimate_rest_floor_y",
    "fill_missing_body_places",
    "mat3_from_quat",
    "mat3_mul",
    "mat3_transpose",
    "mat3_vec",
    "measure_leg_length",
    "quat_from_mat3",
    "rest_pose_distance",
    "rotation_mat3_from_matrix16",
]
