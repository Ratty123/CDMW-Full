"""Contact- and proportion-aware humanoid body fitting and cross-rig `.paa` retargeting."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .format import FPS, MotionClip
from .pose import (
    IDENTITY_QUAT,
    Matrix,
    Quat,
    Transform,
    Vec3,
    bind_transform,
    compose,
    local_transforms,
    matrix_multiply,
    matrix_of,
    quat_multiply,
    quat_normalize,
    quat_rotate,
    quat_slerp,
)
from .rig_slots import (
    ALL_SLOTS,
    BODY_SLOTS,
    Mat3,
    compute_body_facing,
    compute_reference_stance,
    estimate_rest_floor_y,
    fill_missing_body_places,
    mat3_from_quat,
    mat3_mul,
    mat3_transpose,
    mat3_vec,
    measure_leg_length,
    quat_from_mat3,
    rotation_mat3_from_matrix16,
)


@dataclass(frozen=True)
class BodyGirth:
    """Proportion multipliers controlling body-capsule radii during fitting."""

    chest: float = 1.0
    waist: float = 1.0
    hips: float = 1.0
    thighs: float = 1.0
    arms: float = 1.0
    calves: float = 1.0


@dataclass(frozen=True)
class FitOptions:
    """Configuration for contact-, floor-, and clearance-aware body fitting."""

    floor: bool = True
    contacts: bool = True
    clearance: bool = True
    lift: float = 0.0
    girth: BodyGirth = BodyGirth()


def _v_add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _v_sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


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


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def split_joint_matrix(m: Matrix) -> Tuple[Vec3, Quat, Vec3]:
    """Decompose a 4x4 row-major matrix cleanly into `(translation, rotation_quat, scale)`."""

    trans: Vec3 = (float(m[12]), float(m[13]), float(m[14]))
    rx: Vec3 = (float(m[0]), float(m[1]), float(m[2]))
    ry: Vec3 = (float(m[4]), float(m[5]), float(m[6]))
    rz: Vec3 = (float(m[8]), float(m[9]), float(m[10]))
    sx = _v_len(rx) or 1.0
    sy = _v_len(ry) or 1.0
    sz = _v_len(rz) or 1.0
    rot_m = rotation_mat3_from_matrix16(m)
    rot_q = quat_from_mat3(rot_m)
    return trans, rot_q, (sx, sy, sz)


def pose_rigidly(
    parents: Sequence[int],
    local_matrices: Sequence[Matrix],
    joint_targets: Mapping[int, Quat],
    weight: float = 1.0,
) -> List[Matrix]:
    """Apply world rotation targets along parent-before-child chains rigidly without shear."""

    w = _clamp(float(weight), 0.0, 1.0)
    count = len(local_matrices)
    out_locals: List[Matrix] = list(local_matrices)
    world_rot: List[Quat] = [IDENTITY_QUAT] * count

    for i in range(count):
        trans, local_rot, scale = split_joint_matrix(local_matrices[i])
        parent = parents[i] if i < len(parents) else -1
        parent_w_rot = world_rot[parent] if 0 <= parent < i else IDENTITY_QUAT
        cur_w_rot = quat_normalize(quat_multiply(parent_w_rot, local_rot))
        desired = joint_targets.get(i)
        if desired is not None and w > 0.0:
            blended_w = quat_slerp(cur_w_rot, quat_normalize(desired), w)
            new_local_rot = quat_normalize(quat_multiply(_quat_conj(parent_w_rot), blended_w))
            world_rot[i] = blended_w
        else:
            new_local_rot = local_rot
            world_rot[i] = cur_w_rot
        out_locals[i] = matrix_of(Transform(translation=trans, rotation=new_local_rot, scale=scale))
    return out_locals


def measure_girth_from_locals(skeleton, local_matrices: Sequence[Matrix]) -> BodyGirth:
    """Estimate `BodyGirth` multipliers heuristically from rest limb/torso proportions."""

    from .retarget import detect_rig_mapping

    bones = list(getattr(skeleton, "bones", ()) or ())
    if not bones or not local_matrices:
        return BodyGirth()

    world: List[Matrix] = []
    for i, bone in enumerate(bones):
        lm = local_matrices[i] if i < len(local_matrices) else matrix_of(bind_transform(bone))
        parent = bone.parent_index
        world.append(matrix_multiply(lm, world[parent]) if 0 <= parent < i else lm)

    names = [b.name for b in bones]
    res = detect_rig_mapping(names, skeleton)
    canon_to_target = dict(res.canonical_to_target)
    by_name = {b.name: i for i, b in enumerate(bones)}

    def _pos(slot: str) -> Optional[Vec3]:
        t = canon_to_target.get(slot)
        idx = by_name.get(t, -1) if t else -1
        if 0 <= idx < len(world):
            m = world[idx]
            return (float(m[12]), float(m[13]), float(m[14]))
        return None

    canon_pos = {s: p for s in BODY_SLOTS if (p := _pos(s)) is not None}
    leg = max(0.25, measure_leg_length(canon_pos))

    hip_w = None
    if "left_thigh" in canon_pos and "right_thigh" in canon_pos:
        hip_w = _v_len(_v_sub(canon_pos["left_thigh"], canon_pos["right_thigh"]))
    shoulder_w = None
    if "left_upper_arm" in canon_pos and "right_upper_arm" in canon_pos:
        shoulder_w = _v_len(_v_sub(canon_pos["left_upper_arm"], canon_pos["right_upper_arm"]))

    hips_scale = _clamp((hip_w / (0.21 * leg)) if hip_w else 1.0, 0.70, 1.65)
    chest_scale = _clamp((shoulder_w / (0.40 * leg)) if shoulder_w else 1.0, 0.70, 1.65)
    waist_scale = _clamp(0.5 * (hips_scale + chest_scale), 0.70, 1.65)
    return BodyGirth(
        chest=chest_scale,
        waist=waist_scale,
        hips=hips_scale,
        thighs=_clamp(hips_scale, 0.75, 1.55),
        arms=_clamp(chest_scale * 0.95, 0.75, 1.55),
        calves=_clamp(0.5 * (1.0 + hips_scale), 0.75, 1.50),
    )


def _solve_two_bone_positions(
    root: Vec3,
    mid: Vec3,
    end: Vec3,
    target: Vec3,
    pole_dir: Optional[Vec3],
) -> Tuple[Quat, Quat]:
    """Compute world rotation deltas `(q_root_delta, q_mid_delta)` reaching `target`."""

    v_upper = _v_sub(mid, root)
    v_lower = _v_sub(end, mid)
    l1 = _v_len(v_upper)
    l2 = _v_len(v_lower)
    if l1 < 1e-6 or l2 < 1e-6:
        return IDENTITY_QUAT, IDENTITY_QUAT

    to_target = _v_sub(target, root)
    dist = _v_len(to_target)
    max_reach = max(1e-5, (l1 + l2) * 0.998)
    min_reach = abs(l1 - l2) + 1e-4
    clamped = _clamp(dist, min_reach, max_reach)
    reach_dir = _v_norm(to_target, _v_norm(_v_sub(end, root), (0.0, -1.0, 0.0)))

    cos_hip = _clamp((l1 * l1 + clamped * clamped - l2 * l2) / (2.0 * l1 * clamped), -0.9999, 0.9999)
    sin_hip = math.sqrt(max(0.0, 1.0 - cos_hip * cos_hip))

    # Bend plane normal from pole direction (or existing bend plane).
    if pole_dir is not None and _v_len(pole_dir) > 1e-6:
        bend_hint = pole_dir
    else:
        bend_hint = _v_sub(mid, root)
    ortho = _v_sub(bend_hint, _v_scale(reach_dir, _v_dot(bend_hint, reach_dir)))
    if _v_len(ortho) < 1e-5:
        alt = _v_sub(_v_sub(mid, root), _v_scale(reach_dir, _v_dot(_v_sub(mid, root), reach_dir)))
        ortho = alt if _v_len(alt) >= 1e-5 else _v_cross(reach_dir, (1.0, 0.0, 0.0))
        if _v_len(ortho) < 1e-5:
            ortho = _v_cross(reach_dir, (0.0, 0.0, 1.0))
    ortho_dir = _v_norm(ortho)

    new_mid = _v_add(
        root,
        _v_add(_v_scale(reach_dir, cos_hip * l1), _v_scale(ortho_dir, sin_hip * l1)),
    )
    new_end = _v_add(root, _v_scale(reach_dir, clamped))

    new_upper = _v_sub(new_mid, root)
    new_lower = _v_sub(new_end, new_mid)

    q_upper = _shortest_arc(v_upper, new_upper)
    rotated_lower = quat_rotate(q_upper, v_lower)
    q_mid_extra = _shortest_arc(rotated_lower, new_lower)
    q_mid_world_delta = quat_normalize(quat_multiply(q_mid_extra, q_upper))
    return q_upper, q_mid_world_delta


@dataclass(frozen=True)
class _SupportSpec:
    slot: str
    radius_factor: float
    is_foot: bool = False


_BODY_SUPPORT_SPECS: Tuple[_SupportSpec, ...] = (
    _SupportSpec("left_foot", 0.085, is_foot=True),
    _SupportSpec("right_foot", 0.085, is_foot=True),
    _SupportSpec("left_toe", 0.032, is_foot=True),
    _SupportSpec("right_toe", 0.032, is_foot=True),
    _SupportSpec("left_hand", 0.042, is_foot=False),
    _SupportSpec("right_hand", 0.042, is_foot=False),
    _SupportSpec("left_shin", 0.065, is_foot=False),
    _SupportSpec("right_shin", 0.065, is_foot=False),
    _SupportSpec("left_forearm", 0.045, is_foot=False),
    _SupportSpec("right_forearm", 0.045, is_foot=False),
    _SupportSpec("hips", 0.120, is_foot=False),
    _SupportSpec("spine2", 0.140, is_foot=False),
    _SupportSpec("head", 0.125, is_foot=False),
)


@dataclass(frozen=True)
class _CapsuleSpec:
    name: str
    slot_a: str
    slot_b: str
    radius_factor: float
    girth_field: str


# 13 ellipsoidal body capsules protecting limbs from penetrating head, torso, hips & legs.
_BODY_CAPSULES: Tuple[_CapsuleSpec, ...] = (
    _CapsuleSpec("head", "head", "head", 0.135, "chest"),
    _CapsuleSpec("neck", "neck", "head", 0.075, "chest"),
    _CapsuleSpec("chest", "spine1", "spine2", 0.175, "chest"),
    _CapsuleSpec("waist", "spine", "spine1", 0.145, "waist"),
    _CapsuleSpec("abdomen", "hips", "spine", 0.150, "waist"),
    _CapsuleSpec("hips", "hips", "hips", 0.165, "hips"),
    _CapsuleSpec("torso_core", "hips", "spine2", 0.155, "chest"),
    _CapsuleSpec("left_upper_thigh", "left_thigh", "left_shin", 0.095, "thighs"),
    _CapsuleSpec("right_upper_thigh", "right_thigh", "right_shin", 0.095, "thighs"),
    _CapsuleSpec("left_lower_thigh", "left_shin", "left_shin", 0.070, "thighs"),
    _CapsuleSpec("right_lower_thigh", "right_shin", "right_shin", 0.070, "thighs"),
    _CapsuleSpec("left_calf", "left_shin", "left_foot", 0.065, "calves"),
    _CapsuleSpec("right_calf", "right_shin", "right_foot", 0.065, "calves"),
)


def _closest_point_on_segment(p: Vec3, a: Vec3, b: Vec3) -> Tuple[Vec3, float]:
    ab = _v_sub(b, a)
    denom = _v_dot(ab, ab)
    if denom <= 1e-10:
        return a, 0.0
    t = _clamp(_v_dot(_v_sub(p, a), ab) / denom, 0.0, 1.0)
    return _v_add(a, _v_scale(ab, t)), t


class BodyFitSolver:
    """Proportion-, floor-, contact-, and body-clearance-aware frame solver for a target skeleton."""

    def __init__(self, skeleton) -> None:
        from .retarget import _ALIGN_REQUIRED_CHILD, _canonical_rest_positions_for_target, detect_rig_mapping

        self.skeleton = skeleton
        self.bones = list(getattr(skeleton, "bones", ()) or ())
        self.count = len(self.bones)
        self.bind_locals: List[Transform] = [bind_transform(b) for b in self.bones]
        self.bind_local_mats: List[Matrix] = [matrix_of(t) for t in self.bind_locals]
        self.bind_world: List[Matrix] = []
        for idx, b in enumerate(self.bones):
            lm = self.bind_local_mats[idx]
            p = b.parent_index
            self.bind_world.append(matrix_multiply(lm, self.bind_world[p]) if 0 <= p < idx else lm)

        self.target_rest_rot: List[Quat] = [
            quat_from_mat3(rotation_mat3_from_matrix16(m))
            for m in self.bind_world
        ]
        self.target_canonical_pos = _canonical_rest_positions_for_target(skeleton, self.bind_world)
        self.facing_tgt: Mat3 = compute_body_facing(self.target_canonical_pos)
        self.to_body_tgt: Mat3 = mat3_transpose(self.facing_tgt)
        self.tgt_leg: float = max(0.25, measure_leg_length(self.target_canonical_pos))

        res = detect_rig_mapping([b.name for b in self.bones], skeleton)
        self.canon_to_idx: Dict[str, int] = {}
        self.idx_to_canon: Dict[int, str] = {}
        by_name = {b.name: i for i, b in enumerate(self.bones)}
        for slot, t_name in res.canonical_to_target.items():
            idx = by_name.get(t_name)
            if idx is not None and slot not in self.canon_to_idx:
                self.canon_to_idx[slot] = idx
                self.idx_to_canon[idx] = slot

        self.hips_idx: Optional[int] = self.canon_to_idx.get("hips")
        self.hips_rest: Vec3 = (
            tuple(self.bind_world[self.hips_idx][12:15])  # type: ignore[assignment]
            if self.hips_idx is not None
            else (0.0, 0.95, 0.0)
        )
        self.hips_rest_body: Vec3 = mat3_vec(self.hips_rest, self.to_body_tgt)
        self.floor_y: float = estimate_rest_floor_y(
            {k: mat3_vec(p, self.to_body_tgt) for k, p in self.target_canonical_pos.items()},
            self.tgt_leg,
        )

        self.up_axis = max(range(3), key=lambda a: abs(self.to_body_tgt[a][1]))
        body_raw: Dict[str, Vec3] = {}
        for k, p in self.target_canonical_pos.items():
            pb = mat3_vec(p, self.to_body_tgt)
            body_raw[k] = (
                pb[0] - self.hips_rest_body[0],
                pb[1] - self.floor_y,
                pb[2] - self.hips_rest_body[2],
            )
        self.tgt_rest_body = fill_missing_body_places(body_raw, self.tgt_leg)
        self.tgt_align = compute_reference_stance(self.tgt_rest_body)
        self.align_required_child = _ALIGN_REQUIRED_CHILD
        self.default_girth = measure_girth_from_locals(skeleton, self.bind_local_mats)

        # Sole / rest support heights above rest floor for exact contact grounding.
        self.support_rest_height: Dict[str, float] = {}
        for spec in _BODY_SUPPORT_SPECS:
            p = self.tgt_rest_body.get(spec.slot)
            if p is not None:
                self.support_rest_height[spec.slot] = max(0.0, p[1])

    def _fk_world(self, target_world_rot: Mapping[int, Quat], hips_world_pos: Vec3) -> Tuple[List[Vec3], List[Quat]]:
        pos: List[Vec3] = [(0.0, 0.0, 0.0)] * self.count
        rot: List[Quat] = [IDENTITY_QUAT] * self.count
        hips_delta = _v_sub(hips_world_pos, self.hips_rest)

        for idx, bone in enumerate(self.bones):
            bind = self.bind_locals[idx]
            parent = bone.parent_index
            parent_rot = rot[parent] if 0 <= parent < idx else IDENTITY_QUAT
            parent_pos = pos[parent] if 0 <= parent < idx else (0.0, 0.0, 0.0)
            desired_rot = target_world_rot.get(idx)
            if desired_rot is not None:
                local_rot = quat_normalize(quat_multiply(_quat_conj(parent_rot), desired_rot))
                rot[idx] = desired_rot
            else:
                local_rot = bind.rotation
                rot[idx] = quat_normalize(quat_multiply(parent_rot, local_rot))
            if self.hips_idx is not None and idx == self.hips_idx:
                pos[idx] = hips_world_pos
            elif 0 <= parent < idx:
                offset = quat_rotate(parent_rot, bind.translation)
                pos[idx] = _v_add(parent_pos, offset)
            else:
                pos[idx] = _v_add(bind.translation, hips_delta) if self.hips_idx is None else bind.translation
        return pos, rot

    def _capsule_endpoints_world(
        self,
        cap: _CapsuleSpec,
        world_pos: Sequence[Vec3],
    ) -> Optional[Tuple[Vec3, Vec3]]:
        ia = self.canon_to_idx.get(cap.slot_a)
        ib = self.canon_to_idx.get(cap.slot_b)
        if ia is None and ib is None:
            return None
        pa = world_pos[ia] if ia is not None else world_pos[ib]  # type: ignore[index]
        pb = world_pos[ib] if ib is not None else world_pos[ia]  # type: ignore[index]
        return pa, pb

    def _capsule_radius(self, cap: _CapsuleSpec, girth: BodyGirth) -> float:
        mult = getattr(girth, cap.girth_field, 1.0)
        return max(0.02 * self.tgt_leg, cap.radius_factor * self.tgt_leg * mult)

    def _apply_two_bone_world_ik(
        self,
        target_world_rot: Dict[int, Quat],
        world_pos: List[Vec3],
        slots: Tuple[str, str, str],
        target_end: Vec3,
        pole_dir: Optional[Vec3],
    ) -> bool:
        s0 = self.canon_to_idx.get(slots[0])
        s1 = self.canon_to_idx.get(slots[1])
        s2 = self.canon_to_idx.get(slots[2])
        if s0 is None or s1 is None or s2 is None:
            return False
        q0_d, q1_d = _solve_two_bone_positions(
            world_pos[s0],
            world_pos[s1],
            world_pos[s2],
            target_end,
            pole_dir,
        )
        r0 = target_world_rot.get(s0, self.target_rest_rot[s0])
        r1 = target_world_rot.get(s1, self.target_rest_rot[s1])
        target_world_rot[s0] = quat_normalize(quat_multiply(q0_d, r0))
        target_world_rot[s1] = quat_normalize(quat_multiply(q1_d, r1))
        return True

    def solve_frame(
        self,
        sample_turns: Mapping[str, Quat],
        sample_places: Mapping[str, Vec3],
        src_has_slots: Set[str],
        src_leg: float,
        src_rest_body: Mapping[str, Vec3],
        options: FitOptions,
    ) -> Tuple[Dict[int, Quat], Vec3]:
        """Fit one source frame onto the target skeleton with floor, contact & clearance awareness."""

        src_leg_safe = max(0.25, float(src_leg))
        leg_scale = self.tgt_leg / src_leg_safe
        girth = options.girth

        # 1. Transfer reference-stance canonical rotations onto target world orientations.
        target_world_rot: Dict[int, Quat] = {}
        for slot, m_turn_q in sample_turns.items():
            req = self.align_required_child.get(slot)
            if req is not None and (req not in src_has_slots or req not in self.canon_to_idx):
                ta = IDENTITY_QUAT
            else:
                ta = self.tgt_align.get(slot, IDENTITY_QUAT)
            m_turn = mat3_from_quat(m_turn_q)
            m_tgt_body = mat3_mul(mat3_from_quat(ta), m_turn)
            m_tgt_world = mat3_mul(mat3_mul(self.to_body_tgt, m_tgt_body), self.facing_tgt)
            delta_world = quat_from_mat3(m_tgt_world)
            t_idx = self.canon_to_idx.get(slot)
            if t_idx is not None:
                target_world_rot[t_idx] = quat_normalize(quat_multiply(delta_world, self.target_rest_rot[t_idx]))

        # 2. Standing-vs-floor hip height blending + initial root placement.
        src_hips = sample_places.get("hips", src_rest_body.get("hips", (0.0, src_leg_safe * 1.05, 0.0)))
        src_hips_rest = src_rest_body.get("hips", (0.0, src_leg_safe * 1.05, 0.0))
        tgt_hips_rest_h = max(0.25, self.hips_rest_body[1] - self.floor_y)
        src_hips_y_scaled = src_hips[1] * leg_scale
        hips_delta_y = (src_hips[1] - src_hips_rest[1]) * leg_scale
        # Smooth blend: standing uses relative displacement from rest; low crouch/prone blends toward floor height.
        stand_ratio = _clamp(src_hips[1] / max(0.25, src_hips_rest[1]), 0.0, 1.2)
        crouch_w = _clamp((0.88 - stand_ratio) / 0.45, 0.0, 1.0)
        desired_hips_h = (tgt_hips_rest_h + hips_delta_y) * (1.0 - crouch_w) + src_hips_y_scaled * crouch_w

        hips_body: Vec3 = (
            self.hips_rest_body[0] + (src_hips[0] - src_hips_rest[0]) * leg_scale,
            self.floor_y + desired_hips_h + float(options.lift),
            self.hips_rest_body[2] + (src_hips[2] - src_hips_rest[2]) * leg_scale,
        )
        hips_world_pos: Vec3 = mat3_vec(hips_body, self.facing_tgt)
        floor_target = self.floor_y + float(options.lift)

        world_pos, _world_rot = self._fk_world(target_world_rot, hips_world_pos)

        # 3. Floor-support root vertical alignment (push up any sunken support; ground active foot/support).
        if options.floor:
            min_support_clearance = float("inf")
            active_ground_shift: Optional[float] = None
            for spec in _BODY_SUPPORT_SPECS:
                t_idx = self.canon_to_idx.get(spec.slot)
                if t_idx is None:
                    continue
                p_body = mat3_vec(world_pos[t_idx], self.to_body_tgt)
                rest_h = self.support_rest_height.get(spec.slot, spec.radius_factor * self.tgt_leg)
                sole = min(rest_h, spec.radius_factor * self.tgt_leg)
                bottom_y = p_body[1] - sole
                clearance = bottom_y - floor_target
                if clearance < min_support_clearance:
                    min_support_clearance = clearance

                src_p = sample_places.get(spec.slot)
                if src_p is not None:
                    src_rest_y = src_rest_body.get(spec.slot, (0.0, spec.radius_factor * src_leg_safe, 0.0))[1]
                    src_sole = min(max(0.0, src_rest_y), spec.radius_factor * src_leg_safe)
                    src_bottom = src_p[1] - src_sole
                    if src_bottom <= 0.08 * src_leg_safe:
                        # Active source contact on floor: prefer keeping bottom close to floor_target.
                        needed_shift = -clearance
                        if active_ground_shift is None or needed_shift > active_ground_shift:
                            active_ground_shift = needed_shift

            shift_y = 0.0
            if min_support_clearance < 0.0:
                shift_y = -min_support_clearance
            elif active_ground_shift is not None and -0.15 * self.tgt_leg <= active_ground_shift <= 0.25 * self.tgt_leg:
                shift_y = active_ground_shift

            if abs(shift_y) > 1e-5:
                hips_body = (hips_body[0], hips_body[1] + shift_y, hips_body[2])
                hips_world_pos = mat3_vec(hips_body, self.facing_tgt)
                world_pos, _world_rot = self._fk_world(target_world_rot, hips_world_pos)

            # 4. Stance-width preservation + 2-bone analytical leg IK & sole floor clamp.
            src_hip_half = 0.5 * _v_len(
                _v_sub(
                    src_rest_body.get("left_thigh", (0.1, 0.9, 0.0)),
                    src_rest_body.get("right_thigh", (-0.1, 0.9, 0.0)),
                )
            )
            tgt_hip_half = 0.5 * _v_len(
                _v_sub(
                    self.tgt_rest_body.get("left_thigh", (0.1, 0.9, 0.0)),
                    self.tgt_rest_body.get("right_thigh", (-0.1, 0.9, 0.0)),
                )
            )
            width_scale = _clamp(tgt_hip_half / max(1e-4, src_hip_half), 0.7, 1.5)

            body_fwd_world = mat3_vec((0.0, 0.0, -1.0), self.facing_tgt)
            for side in ("left", "right"):
                f_slot = f"{side}_foot"
                k_slot = f"{side}_shin"
                h_slot = f"{side}_thigh"
                f_idx = self.canon_to_idx.get(f_slot)
                k_idx = self.canon_to_idx.get(k_slot)
                h_idx = self.canon_to_idx.get(h_slot)
                if f_idx is None or k_idx is None or h_idx is None:
                    continue

                f_world = world_pos[f_idx]
                f_body = mat3_vec(f_world, self.to_body_tgt)
                sole_h = max(0.02 * self.tgt_leg, self.support_rest_height.get(f_slot, 0.08 * self.tgt_leg))
                min_foot_y = floor_target + sole_h
                src_f = sample_places.get(f_slot)
                needs_leg_ik = f_body[1] < min_foot_y - 1e-4

                desired_body_x = f_body[0]
                if src_f is not None and src_f[1] <= 0.16 * src_leg_safe:
                    desired_body_x = hips_body[0] + (src_f[0] - src_hips[0]) * width_scale
                    # Clamp to soft anatomical stance band so legs never cross unnaturally.
                    if abs(desired_body_x - f_body[0]) > 0.01 * self.tgt_leg:
                        desired_body_x = 0.5 * f_body[0] + 0.5 * desired_body_x
                        needs_leg_ik = True

                if needs_leg_ik:
                    clamped_y = max(min_foot_y, f_body[1])
                    desired_world = mat3_vec((desired_body_x, clamped_y, f_body[2]), self.facing_tgt)
                    k_pole = _v_sub(world_pos[k_idx], _v_scale(_v_add(world_pos[h_idx], f_world), 0.5))
                    if _v_len(k_pole) < 0.02 * self.tgt_leg:
                        k_pole = body_fwd_world
                    if self._apply_two_bone_world_ik(
                        target_world_rot,
                        world_pos,
                        (h_slot, k_slot, f_slot),
                        desired_world,
                        k_pole,
                    ):
                        world_pos, _world_rot = self._fk_world(target_world_rot, hips_world_pos)

                # Foot ankle tilt if toe dips below floor.
                t_idx = self.canon_to_idx.get(f"{side}_toe")
                if t_idx is not None:
                    t_body = mat3_vec(world_pos[t_idx], self.to_body_tgt)
                    toe_sole = 0.02 * self.tgt_leg
                    if t_body[1] < floor_target + toe_sole:
                        lift_vec = _v_sub(
                            mat3_vec((t_body[0], floor_target + toe_sole, t_body[2]), self.facing_tgt),
                            world_pos[f_idx],
                        )
                        cur_vec = _v_sub(world_pos[t_idx], world_pos[f_idx])
                        q_lift = _shortest_arc(cur_vec, lift_vec)
                        r_f = target_world_rot.get(f_idx, self.target_rest_rot[f_idx])
                        target_world_rot[f_idx] = quat_normalize(quat_multiply(q_lift, r_f))
                        world_pos, _world_rot = self._fk_world(target_world_rot, hips_world_pos)

        # 5. Soft thigh self-clearance so thighs don't intersect on narrow target pelvises.
        lk_i = self.canon_to_idx.get("left_shin")
        rk_i = self.canon_to_idx.get("right_shin")
        lt_i = self.canon_to_idx.get("left_thigh")
        rt_i = self.canon_to_idx.get("right_thigh")
        if lk_i is not None and rk_i is not None and lt_i is not None and rt_i is not None and options.clearance:
            lk_b = mat3_vec(world_pos[lk_i], self.to_body_tgt)
            rk_b = mat3_vec(world_pos[rk_i], self.to_body_tgt)
            min_sep = 0.14 * self.tgt_leg * girth.thighs
            sep_x = lk_b[0] - rk_b[0]
            if 0.0 <= sep_x < min_sep and abs(lk_b[2] - rk_b[2]) < 0.25 * self.tgt_leg:
                push = 0.5 * (min_sep - sep_x)
                for idx_h, idx_k, sign_x in ((lt_i, lk_i, 1.0), (rt_i, rk_i, -1.0)):
                    cur_v = _v_sub(world_pos[idx_k], world_pos[idx_h])
                    cur_b = mat3_vec(cur_v, self.to_body_tgt)
                    tgt_b = (cur_b[0] + sign_x * push, cur_b[1], cur_b[2])
                    q_ab = _shortest_arc(cur_v, mat3_vec(tgt_b, self.facing_tgt))
                    r_h = target_world_rot.get(idx_h, self.target_rest_rot[idx_h])
                    target_world_rot[idx_h] = quat_normalize(quat_multiply(q_ab, r_h))
                world_pos, _world_rot = self._fk_world(target_world_rot, hips_world_pos)

        # 6. Build active source capsules for hand-to-body contact preservation & target clearance.
        contacted_hands: Set[str] = set()
        if options.contacts:
            src_caps: List[Tuple[_CapsuleSpec, Vec3, Vec3, float]] = []
            for cap in _BODY_CAPSULES:
                pa = sample_places.get(cap.slot_a)
                pb = sample_places.get(cap.slot_b)
                if pa is None and pb is None:
                    continue
                src_caps.append((cap, pa or pb, pb or pa, cap.radius_factor * src_leg_safe))  # type: ignore[arg-type]

            for side in ("left", "right"):
                hand_slot = f"{side}_hand"
                elb_slot = f"{side}_forearm"
                sh_slot = f"{side}_upper_arm"
                src_h = sample_places.get(hand_slot)
                if src_h is None or hand_slot not in self.canon_to_idx:
                    continue
                # Pick nearest source body capsule excluding calves/thighs if unrelated only if close.
                best: Optional[Tuple[float, _CapsuleSpec, Vec3, Vec3, float]] = None
                for cap, ca, cb, sr in src_caps:
                    closest, seg_t = _closest_point_on_segment(src_h, ca, cb)
                    d = _v_len(_v_sub(src_h, closest)) - sr
                    if d <= 0.08 * src_leg_safe:
                        if best is None or d < best[0]:
                            best = (d, cap, closest, _v_sub(src_h, closest), sr)
                if best is not None:
                    _d, cap, _closest_s, src_off, src_r = best
                    tgt_eps = self._capsule_endpoints_world(cap, world_pos)
                    if tgt_eps is not None:
                        ta, tb = tgt_eps
                        # Evaluate fraction along segment from source positions.
                        sa = sample_places.get(cap.slot_a) or sample_places.get(cap.slot_b) or (0.0, 0.0, 0.0)
                        sb = sample_places.get(cap.slot_b) or sa
                        _c, seg_t = _closest_point_on_segment(src_h, sa, sb)
                        seg_pt = _v_add(ta, _v_scale(_v_sub(tb, ta), seg_t))
                        off_world = mat3_vec(src_off, self.facing_tgt)
                        tgt_r = self._capsule_radius(cap, girth)
                        ratio_r = tgt_r / max(1e-4, src_r)
                        desired_hand = _v_add(seg_pt, _v_scale(off_world, ratio_r))
                        elb_idx = self.canon_to_idx.get(elb_slot)
                        pole = _v_sub(world_pos[elb_idx], world_pos[self.canon_to_idx[sh_slot]]) if (elb_idx is not None and sh_slot in self.canon_to_idx) else None
                        if self._apply_two_bone_world_ik(
                            target_world_rot,
                            world_pos,
                            (sh_slot, elb_slot, hand_slot),
                            desired_hand,
                            pole,
                        ):
                            contacted_hands.add(side)
                            world_pos, _world_rot = self._fk_world(target_world_rot, hips_world_pos)

        # 7. Hand/elbow floor protection (elbow swivel around shoulder-wrist axis) & body-capsule clearance.
        up_vec = mat3_vec((0.0, 1.0, 0.0), self.facing_tgt)
        for side in ("left", "right"):
            hand_slot = f"{side}_hand"
            elb_slot = f"{side}_forearm"
            sh_slot = f"{side}_upper_arm"
            h_i = self.canon_to_idx.get(hand_slot)
            e_i = self.canon_to_idx.get(elb_slot)
            s_i = self.canon_to_idx.get(sh_slot)
            if h_i is None or e_i is None or s_i is None:
                continue

            hand_pos = world_pos[h_i]
            elb_pos = world_pos[e_i]
            sh_pos = world_pos[s_i]
            hand_changed = False

            if options.floor:
                hand_b = mat3_vec(hand_pos, self.to_body_tgt)
                hand_floor = floor_target + 0.035 * self.tgt_leg
                if hand_b[1] < hand_floor:
                    hand_pos = mat3_vec((hand_b[0], hand_floor, hand_b[2]), self.facing_tgt)
                    hand_changed = True

                elb_b = mat3_vec(elb_pos, self.to_body_tgt)
                elb_floor = floor_target + 0.045 * self.tgt_leg
                if elb_b[1] < elb_floor:
                    # Swivel elbow upward around shoulder-wrist chord.
                    swivel_dir = _v_add(_v_sub(elb_pos, sh_pos), _v_scale(up_vec, (elb_floor - elb_b[1]) * 2.0))
                    if self._apply_two_bone_world_ik(
                        target_world_rot,
                        world_pos,
                        (sh_slot, elb_slot, hand_slot),
                        hand_pos,
                        swivel_dir,
                    ):
                        world_pos, _world_rot = self._fk_world(target_world_rot, hips_world_pos)
                        hand_pos = world_pos[h_i]
                        elb_pos = world_pos[e_i]
                        hand_changed = False

            if options.clearance and side not in contacted_hands:
                palm_r = 0.035 * self.tgt_leg * girth.arms
                elb_r = 0.045 * self.tgt_leg * girth.arms
                for cap in _BODY_CAPSULES:
                    eps = self._capsule_endpoints_world(cap, world_pos)
                    if eps is None:
                        continue
                    ca, cb = eps
                    cap_r = self._capsule_radius(cap, girth) + palm_r
                    closest, _ = _closest_point_on_segment(hand_pos, ca, cb)
                    diff = _v_sub(hand_pos, closest)
                    dist = _v_len(diff)
                    if dist < cap_r:
                        push_dir = _v_norm(diff, mat3_vec((1.0 if side == "left" else -1.0, 0.0, -0.3), self.facing_tgt))
                        hand_pos = _v_add(closest, _v_scale(push_dir, cap_r * 1.03))
                        hand_changed = True

                    # Also keep elbows outside torso/head/hips capsules.
                    if cap.name in ("chest", "waist", "abdomen", "hips", "torso_core", "head"):
                        elb_cap_r = self._capsule_radius(cap, girth) + elb_r
                        closest_e, _ = _closest_point_on_segment(elb_pos, ca, cb)
                        diff_e = _v_sub(elb_pos, closest_e)
                        if _v_len(diff_e) < elb_cap_r:
                            swivel_dir = _v_add(_v_sub(elb_pos, sh_pos), _v_scale(_v_norm(diff_e, (0.0, 0.0, 1.0)), elb_cap_r))
                            if self._apply_two_bone_world_ik(
                                target_world_rot,
                                world_pos,
                                (sh_slot, elb_slot, hand_slot),
                                hand_pos,
                                swivel_dir,
                            ):
                                world_pos, _world_rot = self._fk_world(target_world_rot, hips_world_pos)
                                elb_pos = world_pos[e_i]
                                hand_changed = False

            if hand_changed:
                pole = _v_sub(world_pos[e_i], world_pos[s_i])
                if self._apply_two_bone_world_ik(
                    target_world_rot,
                    world_pos,
                    (sh_slot, elb_slot, hand_slot),
                    hand_pos,
                    pole,
                ):
                    world_pos, _world_rot = self._fk_world(target_world_rot, hips_world_pos)

        return target_world_rot, hips_world_pos


def retarget_paa_between_skeletons(
    source_clip: MotionClip,
    source_skeleton,
    target_skeleton,
    *,
    template: Optional[MotionClip] = None,
    custom_mapping: Optional[Mapping[str, str]] = None,
    fit_options: Optional[FitOptions] = None,
    should_stop: Optional[Callable[[], bool]] = None,
):
    """Retarget a `.paa` `MotionClip` from `source_skeleton` onto any `target_skeleton` (supports packed 0x10)."""

    from .retarget import RetargetError, SampledSkeletonMotion, retarget_sampled_motion_to_clip

    def check() -> None:
        if should_stop is not None and should_stop():
            raise RetargetError("Cross-rig retarget cancelled.")

    src_bones = list(getattr(source_skeleton, "bones", ()) or ())
    if not src_bones:
        raise RetargetError("Source skeleton has no bones.")
    tgt_bones = list(getattr(target_skeleton, "bones", ()) or ())
    if not tgt_bones:
        raise RetargetError("Target skeleton has no bones.")

    # Precompute source rest world transforms from its bind locals.
    src_rest_pos: List[Vec3] = [(0.0, 0.0, 0.0)] * len(src_bones)
    src_rest_rot: List[Quat] = [IDENTITY_QUAT] * len(src_bones)
    src_rest_mats: List[Matrix] = []
    for idx, bone in enumerate(src_bones):
        lm = matrix_of(bind_transform(bone))
        p = bone.parent_index
        wm = matrix_multiply(lm, src_rest_mats[p]) if 0 <= p < idx else lm
        src_rest_mats.append(wm)
        src_rest_pos[idx] = (float(wm[12]), float(wm[13]), float(wm[14]))
        src_rest_rot[idx] = quat_from_mat3(rotation_mat3_from_matrix16(wm))

    last_frame = max(1, int(round(max(1.0 / FPS, float(source_clip.duration)) * FPS)))
    frame_positions: List[List[Vec3]] = []
    frame_rotations: List[List[Quat]] = []
    for frame in range(last_frame + 1):
        if frame % 12 == 0:
            check()
        locals_f = local_transforms(source_skeleton, source_clip, float(frame))
        f_pos: List[Vec3] = [(0.0, 0.0, 0.0)] * len(src_bones)
        f_rot: List[Quat] = [IDENTITY_QUAT] * len(src_bones)
        f_mats: List[Matrix] = []
        for idx, bone in enumerate(src_bones):
            lm = matrix_of(locals_f[idx])
            p = bone.parent_index
            wm = matrix_multiply(lm, f_mats[p]) if 0 <= p < idx else lm
            f_mats.append(wm)
            f_pos[idx] = (float(wm[12]), float(wm[13]), float(wm[14]))
            f_rot[idx] = quat_from_mat3(rotation_mat3_from_matrix16(wm))
        frame_positions.append(f_pos)
        frame_rotations.append(f_rot)

    src_names = tuple(b.name for b in src_bones)
    animated_hashes = {t.name_hash for t in source_clip.tracks if t.animated}
    priorities: Dict[str, int] = {}
    reported: List[str] = []
    for bone in src_bones:
        prio = 2 if bone.name_hash in animated_hashes else 1
        if prio > priorities.get(bone.name, -1):
            priorities[bone.name] = prio
        if bone.name_hash in animated_hashes:
            reported.append(bone.name)

    sampled = SampledSkeletonMotion(
        names=src_names,
        duration=last_frame / FPS,
        fps=FPS,
        rest_candidates=((src_rest_pos, src_rest_rot),),
        frame_positions=tuple(frame_positions),
        frame_rotations=tuple(frame_rotations),
        joint_priorities=priorities,
        animation=str(source_clip.tag or ""),
        reported_names=tuple(reported) if reported else src_names,
    )
    return retarget_sampled_motion_to_clip(
        sampled,
        target_skeleton,
        template,
        custom_mapping=custom_mapping,
        fit_options=fit_options,
        should_stop=should_stop,
    )


__all__ = [
    "BodyFitSolver",
    "BodyGirth",
    "FitOptions",
    "measure_girth_from_locals",
    "pose_rigidly",
    "retarget_paa_between_skeletons",
    "split_joint_matrix",
]
