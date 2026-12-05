"""Anatomical joint limits (swing-twist & 1-DOF hinges) and spine/clavicle follow-through IK."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .edit import (
    _inverse,
    _solve_limb,
    bind_transform,
    character_axes,
    decompose,
    limb_chain,
    matrix_multiply,
    matrix_of,
    transform_of,
)
from .pose import (
    IDENTITY_QUAT,
    Matrix,
    Quat,
    Transform,
    Vec3,
    compose,
    quat_multiply,
    quat_normalize,
    quat_rotate,
)
from .rig_slots import (
    BODY_SLOTS,
    Mat3,
    compute_body_facing,
    mat3_from_quat,
    mat3_mul,
    mat3_transpose,
    mat3_vec,
    quat_from_mat3,
    rotation_mat3_from_matrix16,
)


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


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _axis_angle_quat(axis: Vec3, radians: float) -> Quat:
    half = 0.5 * radians
    s = math.sin(half)
    ax = _v_norm(axis)
    return quat_normalize((ax[0] * s, ax[1] * s, ax[2] * s, math.cos(half)))


@dataclass(frozen=True)
class JointLimitSpec:
    """Anatomical joint constraint expressed in canonical body axes (`+X` left, `+Y` up, `-Z` forward)."""

    slot: str
    kind: str  # "ball" | "hinge"
    twist_axis: Vec3
    min_deg: float
    max_deg: float
    swing_max_deg: float = 0.0
    swing_y_deg: float = 0.0
    swing_z_deg: float = 0.0


# Canonical body-space constraints covering all 22 body slots.
# Hinges define positive flexion around `twist_axis`:
#   - Knee flexion bends shin toward body back (+Z) around body `-X` (`0..150 deg`).
#   - Elbow flexion bends forearm forward/inward (`0..150 deg`).
HUMANOID_JOINT_LIMITS: Dict[str, JointLimitSpec] = {
    "spine": JointLimitSpec("spine", "ball", (0.0, 1.0, 0.0), -35.0, 35.0, 38.0, 38.0, 38.0),
    "spine1": JointLimitSpec("spine1", "ball", (0.0, 1.0, 0.0), -35.0, 35.0, 38.0, 38.0, 38.0),
    "spine2": JointLimitSpec("spine2", "ball", (0.0, 1.0, 0.0), -40.0, 40.0, 42.0, 42.0, 42.0),
    "neck": JointLimitSpec("neck", "ball", (0.0, 1.0, 0.0), -45.0, 45.0, 48.0, 48.0, 45.0),
    "head": JointLimitSpec("head", "ball", (0.0, 1.0, 0.0), -65.0, 65.0, 58.0, 58.0, 52.0),
    "left_shoulder": JointLimitSpec("left_shoulder", "ball", (1.0, 0.0, 0.0), -25.0, 25.0, 35.0, 35.0, 35.0),
    "right_shoulder": JointLimitSpec("right_shoulder", "ball", (-1.0, 0.0, 0.0), -25.0, 25.0, 35.0, 35.0, 35.0),
    "left_upper_arm": JointLimitSpec("left_upper_arm", "ball", (1.0, 0.0, 0.0), -95.0, 95.0, 125.0, 125.0, 125.0),
    "right_upper_arm": JointLimitSpec("right_upper_arm", "ball", (-1.0, 0.0, 0.0), -95.0, 95.0, 125.0, 125.0, 125.0),
    "left_forearm": JointLimitSpec("left_forearm", "hinge", (1.0, 0.0, 0.0), -2.0, 152.0, 18.0),
    "right_forearm": JointLimitSpec("right_forearm", "hinge", (-1.0, 0.0, 0.0), -2.0, 152.0, 18.0),
    "left_hand": JointLimitSpec("left_hand", "ball", (1.0, 0.0, 0.0), -60.0, 60.0, 80.0, 80.0, 75.0),
    "right_hand": JointLimitSpec("right_hand", "ball", (-1.0, 0.0, 0.0), -60.0, 60.0, 80.0, 80.0, 75.0),
    "left_thigh": JointLimitSpec("left_thigh", "ball", (0.0, -1.0, 0.0), -55.0, 55.0, 120.0, 120.0, 115.0),
    "right_thigh": JointLimitSpec("right_thigh", "ball", (0.0, -1.0, 0.0), -55.0, 55.0, 120.0, 120.0, 115.0),
    "left_shin": JointLimitSpec("left_shin", "hinge", (-1.0, 0.0, 0.0), -2.0, 152.0, 5.0),
    "right_shin": JointLimitSpec("right_shin", "hinge", (-1.0, 0.0, 0.0), -2.0, 152.0, 5.0),
    "left_foot": JointLimitSpec("left_foot", "ball", (0.0, -1.0, 0.0), -35.0, 35.0, 65.0, 65.0, 55.0),
    "right_foot": JointLimitSpec("right_foot", "ball", (0.0, -1.0, 0.0), -35.0, 35.0, 65.0, 65.0, 55.0),
    "left_toe": JointLimitSpec("left_toe", "hinge", (1.0, 0.0, 0.0), -35.0, 72.0, 5.0),
    "right_toe": JointLimitSpec("right_toe", "hinge", (1.0, 0.0, 0.0), -35.0, 72.0, 5.0),
}


def swing_twist_decompose(q: Quat, twist_axis: Vec3) -> Tuple[Quat, Quat]:
    """Decompose unit quaternion `q` into `swing * twist` about normalized `twist_axis`."""

    qn = quat_normalize(q)
    if qn[3] < 0.0:
        qn = (-qn[0], -qn[1], -qn[2], -qn[3])
    ax = _v_norm(twist_axis, (0.0, 1.0, 0.0))
    proj = qn[0] * ax[0] + qn[1] * ax[1] + qn[2] * ax[2]
    twist = quat_normalize((ax[0] * proj, ax[1] * proj, ax[2] * proj, qn[3]))
    if twist[3] < 0.0:
        twist = (-twist[0], -twist[1], -twist[2], -twist[3])
    swing = quat_normalize(quat_multiply(qn, _quat_conj(twist)))
    if swing[3] < 0.0:
        swing = (-swing[0], -swing[1], -swing[2], -swing[3])
    return swing, twist


def _signed_angle_about(q: Quat, axis: Vec3) -> float:
    qn = quat_normalize(q)
    if qn[3] < 0.0:
        qn = (-qn[0], -qn[1], -qn[2], -qn[3])
    ax = _v_norm(axis)
    sin_half = qn[0] * ax[0] + qn[1] * ax[1] + qn[2] * ax[2]
    return 2.0 * math.atan2(sin_half, qn[3])


def _clamp_angle_about_axis(q: Quat, axis: Vec3, min_deg: float, max_deg: float) -> Quat:
    angle = _signed_angle_about(q, axis)
    clamped = _clamp(angle, math.radians(min_deg), math.radians(max_deg))
    return _axis_angle_quat(axis, clamped)


def _clamp_swing_cone(swing: Quat, max_deg: float) -> Quat:
    qn = quat_normalize(swing)
    if qn[3] < 0.0:
        qn = (-qn[0], -qn[1], -qn[2], -qn[3])
    vx, vy, vz, w = qn
    vec_len = math.sqrt(vx * vx + vy * vy + vz * vz)
    if vec_len < 1e-8:
        return IDENTITY_QUAT
    angle = 2.0 * math.atan2(vec_len, _clamp(w, -1.0, 1.0))
    limit = math.radians(max(0.0, max_deg))
    if angle <= limit:
        return qn
    axis = (vx / vec_len, vy / vec_len, vz / vec_len)
    return _axis_angle_quat(axis, limit)


def clamp_joint_local_rotation(
    slot: str,
    delta_q: Quat,
    *,
    bone_to_body: Optional[Mat3] = None,
    hinge_axis_body: Optional[Vec3] = None,
) -> Quat:
    """Clamp a bone's local delta quaternion `delta_q` using the canonical `HUMANOID_JOINT_LIMITS`."""

    spec = HUMANOID_JOINT_LIMITS.get(slot)
    if spec is None:
        return quat_normalize(delta_q)

    if bone_to_body is not None:
        m_bone = mat3_from_quat(delta_q)
        m_body = mat3_mul(mat3_mul(mat3_transpose(bone_to_body), m_bone), bone_to_body)
        q_body = quat_from_mat3(m_body)
    else:
        q_body = quat_normalize(delta_q)

    axis = _v_norm(hinge_axis_body, spec.twist_axis) if hinge_axis_body is not None else spec.twist_axis
    swing, twist = swing_twist_decompose(q_body, axis)
    twist_clamped = _clamp_angle_about_axis(twist, axis, spec.min_deg, spec.max_deg)
    if spec.kind == "hinge":
        # Strip off-axis wobble almost entirely on 1-DOF anatomical hinges.
        swing_clamped = _clamp_swing_cone(swing, spec.swing_max_deg)
        clamped_body = quat_normalize(quat_multiply(swing_clamped, twist_clamped))
    else:
        swing_clamped = _clamp_swing_cone(swing, spec.swing_max_deg)
        clamped_body = quat_normalize(quat_multiply(swing_clamped, twist_clamped))

    if bone_to_body is not None:
        m_clamped_body = mat3_from_quat(clamped_body)
        m_bone_out = mat3_mul(mat3_mul(bone_to_body, m_clamped_body), mat3_transpose(bone_to_body))
        return quat_from_mat3(m_bone_out)
    return clamped_body


def _skeleton_body_context(skeleton):
    from .retarget import _canonical_rest_positions_for_target, detect_rig_mapping

    bones = list(getattr(skeleton, "bones", ()) or ())
    if not bones:
        return {}, None, {}, {}, None
    bind_world: List[Matrix] = []
    for i, b in enumerate(bones):
        lm = matrix_of(bind_transform(b))
        p = b.parent_index
        bind_world.append(matrix_multiply(lm, bind_world[p]) if 0 <= p < i else lm)

    res = detect_rig_mapping([b.name for b in bones], skeleton)
    by_name = {b.name: i for i, b in enumerate(bones)}
    idx_to_slot: Dict[int, str] = {}
    slot_to_idx: Dict[str, int] = {}
    for slot, t_name in res.canonical_to_target.items():
        idx = by_name.get(t_name)
        if idx is not None:
            idx_to_slot[idx] = slot
            slot_to_idx[slot] = idx

    canon_pos = _canonical_rest_positions_for_target(skeleton, bind_world)
    facing = compute_body_facing(canon_pos)
    to_body = mat3_transpose(facing)
    bone_to_body_map: Dict[int, Mat3] = {}
    for idx in idx_to_slot:
        r_bind = rotation_mat3_from_matrix16(bind_world[idx])
        bone_to_body_map[idx] = mat3_mul(r_bind, to_body)

    # Derive exact bind hinge axes and bind pre-flexion angles in body coordinates for knees and elbows.
    hinge_axes: Dict[int, Vec3] = {}
    hinge_rest_flex_deg: Dict[int, float] = {}

    def _p_body(slot: str) -> Optional[Vec3]:
        i = slot_to_idx.get(slot)
        if i is None:
            return None
        w = bind_world[i]
        return mat3_vec((float(w[12]), float(w[13]), float(w[14])), to_body)

    def _segment_flex_deg(u_dir: Vec3, l_dir: Vec3, axis: Vec3) -> float:
        ax = _v_norm(axis)
        c = _v_dot(u_dir, l_dir)
        s = _v_dot(_v_cross(u_dir, l_dir), ax)
        return math.degrees(math.atan2(s, _clamp(c, -1.0, 1.0)))

    for side in ("left", "right"):
        k_i = slot_to_idx.get(f"{side}_shin")
        p_t = _p_body(f"{side}_thigh")
        p_k = _p_body(f"{side}_shin")
        p_f = _p_body(f"{side}_foot")
        if k_i is not None and p_k is not None and (p_t is not None or p_f is not None):
            # Lower leg direction flexed toward +Z (body back): cross(limb_dir, +Z) -> -X.
            limb_dir = _v_norm(_v_sub(p_f or p_k, p_k if p_f is not None else p_t), (0.0, -1.0, 0.0))  # type: ignore[arg-type]
            ax = _v_cross(limb_dir, (0.0, 0.0, 1.0))
            if _v_len(ax) > 1e-4:
                hinge_axes[k_i] = _v_norm(ax)
                if p_t is not None and p_f is not None:
                    hinge_rest_flex_deg[k_i] = _clamp(
                        _segment_flex_deg(_v_norm(_v_sub(p_k, p_t)), _v_norm(_v_sub(p_f, p_k)), hinge_axes[k_i]),
                        0.0,
                        45.0,
                    )

        e_i = slot_to_idx.get(f"{side}_forearm")
        p_s = _p_body(f"{side}_upper_arm")
        p_e = _p_body(f"{side}_forearm")
        p_h = _p_body(f"{side}_hand")
        if e_i is not None and p_e is not None and (p_s is not None or p_h is not None):
            arm_dir = _v_norm(_v_sub(p_h or p_e, p_e if p_h is not None else p_s), (1.0 if side == "left" else -1.0, -0.5, 0.0))  # type: ignore[arg-type]
            # Anatomical elbow flexes forearm toward body forward (-Z).
            ax = _v_cross(arm_dir, (0.0, 0.0, -1.0))
            if _v_len(ax) > 1e-4:
                hinge_axes[e_i] = _v_norm(ax)
                if p_s is not None and p_h is not None:
                    hinge_rest_flex_deg[e_i] = _clamp(
                        _segment_flex_deg(_v_norm(_v_sub(p_e, p_s)), _v_norm(_v_sub(p_h, p_e)), hinge_axes[e_i]),
                        0.0,
                        45.0,
                    )

    return idx_to_slot, bone_to_body_map, hinge_axes, hinge_rest_flex_deg, (facing, to_body, bind_world)


def clamp_pose_deltas(
    skeleton,
    deltas: Mapping[int, Transform],
    *,
    preserve_authored: bool = True,
    _context=None,
) -> Dict[int, Transform]:
    """Clamp delta rotations on mapped body bones while preserving unmapped/face/prop tracks."""

    idx_to_slot, bone_to_body_map, hinge_axes, hinge_rest_flex_deg, _ctx = (
        _context if _context is not None else _skeleton_body_context(skeleton)
    )
    out: Dict[int, Transform] = dict(deltas)
    for idx, tr in deltas.items():
        slot = idx_to_slot.get(idx)
        if slot is None:
            continue
        spec = HUMANOID_JOINT_LIMITS.get(slot)
        if preserve_authored and spec is None:
            continue
        if spec is not None and spec.kind == "hinge" and idx in hinge_rest_flex_deg:
            rest_off = hinge_rest_flex_deg[idx]
            b2b = bone_to_body_map.get(idx)
            axis = _v_norm(hinge_axes.get(idx), spec.twist_axis)
            q_body = (
                quat_from_mat3(mat3_mul(mat3_mul(mat3_transpose(b2b), mat3_from_quat(tr.rotation)), b2b))
                if b2b is not None
                else quat_normalize(tr.rotation)
            )
            swing, twist = swing_twist_decompose(q_body, axis)
            twist_c = _clamp_angle_about_axis(twist, axis, spec.min_deg - rest_off, spec.max_deg - rest_off)
            swing_c = _clamp_swing_cone(swing, spec.swing_max_deg)
            clamped_body = quat_normalize(quat_multiply(swing_c, twist_c))
            clamped_rot = (
                quat_from_mat3(mat3_mul(mat3_mul(b2b, mat3_from_quat(clamped_body)), mat3_transpose(b2b)))
                if b2b is not None
                else clamped_body
            )
        else:
            clamped_rot = clamp_joint_local_rotation(
                slot,
                tr.rotation,
                bone_to_body=bone_to_body_map.get(idx),
                hinge_axis_body=hinge_axes.get(idx),
            )
        out[idx] = Transform(translation=tr.translation, rotation=clamped_rot, scale=tr.scale)
    return out


def solve_limb_with_limits_and_give(
    skeleton,
    local_matrices: Sequence[Matrix],
    end_index: int,
    target_world: Vec3,
    pole_world: Optional[Vec3] = None,
    *,
    keep_angle: bool = True,
    spine_give: float = 0.0,
    enforce_limits: bool = True,
    _context=None,
) -> Dict[int, Matrix]:
    """Solve 2-bone limb IK with optional spine/clavicle follow-through and anatomical joint limits.

    Returns updated local matrices `{bone_index: local_matrix}` for modified bones.
    """

    bones = list(getattr(skeleton, "bones", ()) or ())
    if not (0 <= end_index < len(bones)):
        return {}
    chain = limb_chain(skeleton, bones[end_index].name_hash)
    if chain is None:
        return {}
    upper_i, lower_i, end_i = chain

    path: List[int] = []
    parent = bones[upper_i].parent_index
    while 0 <= parent < len(bones):
        path.append(parent)
        parent = bones[parent].parent_index
    path.reverse()

    idx_to_slot, bone_to_body_map, hinge_axes, hinge_rest_flex_deg, ctx = (
        _context if _context is not None else _skeleton_body_context(skeleton)
    )
    binds = {i: bind_transform(bones[i]) for i in range(len(bones))}

    def _compute_world(locals_arr: Sequence[Matrix]) -> Tuple[Optional[Matrix], Matrix, Matrix, Matrix]:
        holder: Optional[Matrix] = None
        for idx in path:
            lm = locals_arr[idx]
            holder = lm if holder is None else matrix_multiply(lm, holder)
        u = locals_arr[upper_i] if holder is None else matrix_multiply(locals_arr[upper_i], holder)
        lo = matrix_multiply(locals_arr[lower_i], u)
        e = matrix_multiply(locals_arr[end_i], lo)
        return holder, u, lo, e

    working_locals = list(local_matrices)
    give = _clamp(float(spine_give), 0.0, 1.0)
    modified_ancestors: List[int] = []

    # Step 1: Distribute optional follow-through lean along clavicle/upper-spine ancestors.
    if give > 1e-4:
        holder, u, lo, e = _compute_world(working_locals)
        shoulder_pos: Vec3 = tuple(u[12:15])  # type: ignore[assignment]
        elbow_pos: Vec3 = tuple(lo[12:15])  # type: ignore[assignment]
        end_pos: Vec3 = tuple(e[12:15])  # type: ignore[assignment]
        limb_max = _v_len(_v_sub(elbow_pos, shoulder_pos)) + _v_len(_v_sub(end_pos, elbow_pos))
        dist = _v_len(_v_sub(target_world, shoulder_pos))
        # Engage give proportionally both for long reaches and whenever give > 0 with meaningful target shift.
        stretch_ratio = _clamp((dist - limb_max * 0.78) / max(0.05, limb_max * 0.45), 0.0, 1.0)
        follow_strength = give * max(0.35, stretch_ratio)

        # Pick clavicle / spine ancestors along path (closest children weighted highest).
        give_weights: List[Tuple[int, float, float]] = []
        for idx in path:
            slot = idx_to_slot.get(idx, "")
            bname = bones[idx].name.lower()
            if slot in ("left_shoulder", "right_shoulder") or "clavicle" in bname:
                give_weights.append((idx, 0.55, 22.0))
            elif slot == "spine2" or "spine2" in bname:
                give_weights.append((idx, 0.35, 18.0))
            elif slot == "spine1" or "spine1" in bname:
                give_weights.append((idx, 0.25, 14.0))
            elif slot == "spine" or bname.endswith("spine"):
                give_weights.append((idx, 0.15, 10.0))

        # Build world matrices along `path` so each ancestor can pivot cleanly toward `target_world`.
        for anc_idx, w_share, max_deg in give_weights:
            # Recompute world matrix up to end and ancestor.
            w_mats: Dict[int, Matrix] = {}
            cur_h: Optional[Matrix] = None
            for p_idx in path:
                lm = working_locals[p_idx]
                cur_h = lm if cur_h is None else matrix_multiply(lm, cur_h)
                w_mats[p_idx] = cur_h
            u_cur = matrix_multiply(working_locals[upper_i], cur_h) if cur_h is not None else working_locals[upper_i]
            lo_cur = matrix_multiply(working_locals[lower_i], u_cur)
            e_cur = matrix_multiply(working_locals[end_i], lo_cur)

            anc_world = w_mats[anc_idx]
            anc_pos: Vec3 = tuple(anc_world[12:15])  # type: ignore[assignment]
            cur_vec = _v_sub(tuple(e_cur[12:15]), anc_pos)  # type: ignore[arg-type]
            want_vec = _v_sub(target_world, anc_pos)
            if _v_len(cur_vec) < 1e-4 or _v_len(want_vec) < 1e-4:
                continue
            ca = _v_norm(cur_vec)
            wa = _v_norm(want_vec)
            cross_v = _v_cross(ca, wa)
            clen = _v_len(cross_v)
            if clen < 1e-6:
                continue
            full_ang = math.atan2(clen, _clamp(_v_dot(ca, wa), -1.0, 1.0))
            step_ang = min(math.radians(max_deg) * give, full_ang * w_share * follow_strength)
            if step_ang < 1e-5:
                continue
            ax = (cross_v[0] / clen, cross_v[1] / clen, cross_v[2] / clen)
            q_world_delta = _axis_angle_quat(ax, step_ang)

            parent_idx = bones[anc_idx].parent_index
            parent_w = w_mats.get(parent_idx)
            if parent_w is None and 0 <= parent_idx < len(working_locals):
                # Reconstruct parent world if outside filtered path (shouldn't happen).
                parent_w = working_locals[parent_idx]
            parent_q = transform_of(parent_w).rotation if parent_w is not None else IDENTITY_QUAT
            cur_anc_tr = transform_of(anc_world)
            new_anc_world_rot = quat_normalize(quat_multiply(q_world_delta, cur_anc_tr.rotation))
            new_local_rot = quat_normalize(quat_multiply(_quat_conj(parent_q), new_anc_world_rot))
            if enforce_limits:
                slot = idx_to_slot.get(anc_idx)
                if slot in HUMANOID_JOINT_LIMITS:
                    delta_q = quat_normalize(quat_multiply(_quat_conj(binds[anc_idx].rotation), new_local_rot))
                    clamped_delta = clamp_joint_local_rotation(
                        slot,
                        delta_q,
                        bone_to_body=bone_to_body_map.get(anc_idx),
                    )
                    new_local_rot = quat_normalize(quat_multiply(binds[anc_idx].rotation, clamped_delta))

            cur_local_tr = transform_of(working_locals[anc_idx])
            working_locals[anc_idx] = matrix_of(
                Transform(translation=cur_local_tr.translation, rotation=new_local_rot, scale=cur_local_tr.scale)
            )
            modified_ancestors.append(anc_idx)

    # Step 2: Recompute world matrices for the limb and validate pole direction.
    holder, u, lo, e = _compute_world(working_locals)
    if pole_world is None:
        _left, _up, fwd = character_axes(skeleton)
        is_leg = any(tok in bones[end_i].name.lower() for tok in ("foot", "toe", "ankle"))
        bend = _v_sub(tuple(lo[12:15]), tuple(u[12:15]))  # type: ignore[arg-type]
        line = _v_norm(_v_sub(tuple(e[12:15]), tuple(u[12:15])))  # type: ignore[arg-type]
        perp = _v_sub(bend, _v_scale(line, _v_dot(bend, line)))
        pole_use = perp if _v_len(perp) > 1e-4 else (fwd if is_leg else (-fwd[0], -fwd[1], -fwd[2]))
    else:
        pole_use = pole_world
        if enforce_limits and ctx is not None:
            facing, _to_body, _bw = ctx
            is_leg = any(tok in bones[end_i].name.lower() for tok in ("foot", "toe", "ankle"))
            anat_pole = mat3_vec((0.0, 0.0, -1.0 if is_leg else 1.0), facing)
            # Only flip pole if clearly pointing completely backward for a knee with zero motion bend.
            if is_leg and _v_dot(_v_norm(pole_use), _v_norm(anat_pole)) < -0.85:
                pole_use = anat_pole

    u2, lo2, e2 = _solve_limb(u, lo, e, target_world, pole_use, keep_angle)

    new_u_local = u2 if holder is None else matrix_multiply(u2, _inverse(holder))
    new_lo_local = matrix_multiply(lo2, _inverse(u2))
    new_e_local = matrix_multiply(e2, _inverse(lo2))

    out: Dict[int, Matrix] = {
        upper_i: new_u_local,
        lower_i: new_lo_local,
        end_i: new_e_local,
    }

    if enforce_limits:
        # Clamp upper/lower joints only when they exceed anatomical twist/cone or hinge flexion bounds;
        # leave end orientation untouched when keep_angle=True so hand/foot world aim stays exact.
        limit_indices = (upper_i, lower_i) if keep_angle else (upper_i, lower_i, end_i)
        for j_idx in limit_indices:
            slot = idx_to_slot.get(j_idx)
            spec = HUMANOID_JOINT_LIMITS.get(slot) if slot is not None else None
            if spec is None or slot is None:
                continue
            tr_j = transform_of(out[j_idx])
            delta_q = quat_normalize(quat_multiply(_quat_conj(binds[j_idx].rotation), tr_j.rotation))
            if spec.kind == "hinge":
                # Only clamp true hinge hyper-extension or extreme over-flexion; preserve bend-plane swing.
                b2b = bone_to_body_map.get(j_idx)
                axis = _v_norm(hinge_axes.get(j_idx), spec.twist_axis)
                q_body = (
                    quat_from_mat3(mat3_mul(mat3_mul(mat3_transpose(b2b), mat3_from_quat(delta_q)), b2b))
                    if b2b is not None
                    else delta_q
                )
                swing, twist = swing_twist_decompose(q_body, axis)
                rest_off = hinge_rest_flex_deg.get(j_idx, 0.0)
                lo_deg = spec.min_deg - rest_off
                hi_deg = spec.max_deg - rest_off
                ang_deg = math.degrees(_signed_angle_about(twist, axis))
                if lo_deg <= ang_deg <= hi_deg:
                    continue
                twist_c = _clamp_angle_about_axis(twist, axis, lo_deg, hi_deg)
                clamped_body = quat_normalize(quat_multiply(swing, twist_c))
                clamped_delta = (
                    quat_from_mat3(mat3_mul(mat3_mul(b2b, mat3_from_quat(clamped_body)), mat3_transpose(b2b)))
                    if b2b is not None
                    else clamped_body
                )
            else:
                clamped_delta = clamp_joint_local_rotation(
                    slot,
                    delta_q,
                    bone_to_body=bone_to_body_map.get(j_idx),
                    hinge_axis_body=hinge_axes.get(j_idx),
                )
            dot_diff = abs(sum(a * b for a, b in zip(delta_q, clamped_delta)))
            if dot_diff < 0.99996:
                new_rot = quat_normalize(quat_multiply(binds[j_idx].rotation, clamped_delta))
                out[j_idx] = matrix_of(Transform(translation=tr_j.translation, rotation=new_rot, scale=tr_j.scale))

    for anc_idx in modified_ancestors:
        out[anc_idx] = working_locals[anc_idx]
    return out


__all__ = [
    "HUMANOID_JOINT_LIMITS",
    "JointLimitSpec",
    "clamp_joint_local_rotation",
    "clamp_pose_deltas",
    "solve_limb_with_limits_and_give",
    "swing_twist_decompose",
]
