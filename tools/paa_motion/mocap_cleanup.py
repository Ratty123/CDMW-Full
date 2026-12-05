"""Combat-ready cleanup filters for captured and imported `.paa` motion clips."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Tuple

from .edit import (
    ClipEdit,
    _inverse,
    _rebuild,
    _solve_limb,
    body_regions,
    character_axes,
    decompose,
    limb_chain,
    matrix_multiply,
    matrix_of,
    render,
    transform_of,
)
from .format import FPS, BoneTrack, MotionClip
from .pose import (
    IDENTITY_QUAT,
    Transform,
    Vec3,
    bind_transform,
    compose,
    quat_normalize,
    quat_slerp,
    sample_delta,
)


@dataclass(frozen=True)
class MocapCleanupOptions:
    smoothing: float = 0.35
    in_place: bool = False
    upper_body_only: bool = False
    preserve_weapon_grip: bool = True
    foot_ground_lock: bool = True
    loop_blend_frames: int = 0
    mirror: bool = False
    speed: float = 1.0
    trim_start: float = 0.0
    trim_end: float = 0.0
    fit_contacts: bool = False
    body_clearance: bool = False
    enforce_joint_limits: bool = False


def _sample_all_deltas(clip: MotionClip, skeleton, last_frame: int) -> Dict[int, List[Transform]]:
    """Sample delta `Transform` per bone index across `0..last_frame`."""

    out: Dict[int, List[Transform]] = {}
    for index, bone in enumerate(skeleton.bones):
        series: List[Transform] = []
        for frame in range(last_frame + 1):
            d = sample_delta(clip, bone.name_hash, float(frame))
            series.append(d if d is not None else Transform())
        out[index] = series
    return out


def _gaussian_weights(radius: int, sigma: float) -> Tuple[float, ...]:
    raw = [math.exp(-0.5 * (k / max(sigma, 0.2)) ** 2) for k in range(-radius, radius + 1)]
    total = sum(raw) or 1.0
    return tuple(w / total for w in raw)


def _smooth_series(series: List[Transform], strength: float) -> List[Transform]:
    if strength <= 0.01 or len(series) < 3:
        return series
    radius = max(1, min(6, int(round(strength * 5.0))))
    sigma = max(0.5, strength * 2.5)
    weights = _gaussian_weights(radius, sigma)
    n = len(series)
    smoothed: List[Transform] = []
    for i in range(n):
        rx = ry = rz = rw = 0.0
        tx = ty = tz = 0.0
        ref = series[i].rotation
        for offset, w in zip(range(-radius, radius + 1), weights):
            j = max(0, min(n - 1, i + offset))
            s = series[j]
            q = s.rotation
            if (q[0] * ref[0] + q[1] * ref[1] + q[2] * ref[2] + q[3] * ref[3]) < 0.0:
                q = (-q[0], -q[1], -q[2], -q[3])
            rx += q[0] * w
            ry += q[1] * w
            rz += q[2] * w
            rw += q[3] * w
            tx += s.translation[0] * w
            ty += s.translation[1] * w
            tz += s.translation[2] * w
        smoothed.append(Transform(
            translation=(tx, ty, tz),
            rotation=quat_normalize((rx, ry, rz, rw)),
            scale=series[i].scale,
        ))
    return smoothed


def _preserve_grip_hashes(skeleton) -> set[int]:
    tokens = ("finger", "thumb", "index", "middle", "ring", "pinky", "weapon", "bip_weapon")
    return {
        bone.name_hash
        for bone in skeleton.bones
        if any(tok in bone.name.lower() for tok in tokens)
    }


def _apply_foot_ground_lock(skeleton, deltas: Dict[int, List[Transform]], last_frame: int) -> None:
    """Stabilize planted feet onto the character's floor plane using 2-bone limb IK."""

    bones = skeleton.bones
    binds = {i: bind_transform(bones[i]) for i in range(len(bones))}
    left_v, up_v, forward_v = character_axes(skeleton)
    del left_v
    up_axis = max(range(3), key=lambda a: abs(up_v[a]))

    for foot_name in ("Bip01 L Foot", "Bip01 R Foot"):
        foot_bone = next((b for b in bones if b.name.lower() == foot_name.lower()), None)
        if foot_bone is None:
            continue
        chain = limb_chain(skeleton, foot_bone.name_hash)
        if chain is None:
            continue
        upper_i, lower_i, end_i = chain
        path: List[int] = []
        parent = bones[upper_i].parent_index
        while 0 <= parent < len(bones):
            path.append(parent)
            parent = bones[parent].parent_index
        path.reverse()

        holders: List[Optional[Tuple[float, ...]]] = []
        foot_world: List[Tuple[Tuple[float, ...], Tuple[float, ...], Tuple[float, ...]]] = []
        foot_positions: List[Vec3] = []
        for frame in range(last_frame + 1):
            holder = None
            for p_idx in path:
                m = matrix_of(compose(binds[p_idx], deltas[p_idx][frame]))
                holder = m if holder is None else matrix_multiply(m, holder)
            u_m = matrix_of(compose(binds[upper_i], deltas[upper_i][frame]))
            if holder is not None:
                u_m = matrix_multiply(u_m, holder)
            lo_m = matrix_multiply(matrix_of(compose(binds[lower_i], deltas[lower_i][frame])), u_m)
            e_m = matrix_multiply(matrix_of(compose(binds[end_i], deltas[end_i][frame])), lo_m)
            holders.append(holder)
            foot_world.append((u_m, lo_m, e_m))
            foot_positions.append(tuple(e_m[12:15]))  # type: ignore[arg-type]

        if not foot_positions:
            continue
        bind_foot_y = float(foot_world[0][2][12 + up_axis])
        # Compute full bind height for clamp sanity.
        foot_span = max(p[up_axis] for p in foot_positions) - min(p[up_axis] for p in foot_positions)
        horiz_span = max(
            math.hypot(p[0] - foot_positions[0][0], p[2] - foot_positions[0][2])
            for p in foot_positions
        )
        if foot_span < 0.005 and horiz_span < 0.005:
            # Foot stayed at bind pose (e.g., upper-body desk capture) -> skip IK.
            continue

        raw_floor_h = min(p[up_axis] for p in foot_positions)
        floor_h = max(bind_foot_y - 0.12, min(bind_foot_y + 0.12, raw_floor_h))
        heights = [p[up_axis] for p in foot_positions]
        speeds = [0.0]
        for i in range(1, len(foot_positions)):
            p0, p1 = foot_positions[i - 1], foot_positions[i]
            speeds.append(math.sqrt((p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2 + (p1[2] - p0[2]) ** 2))

        # Stance frame: foot sits near floor height and moves slowly (< ~0.04 m / frame).
        planted = [heights[i] <= floor_h + 0.06 and speeds[i] <= 0.045 for i in range(len(foot_positions))]
        anchor: Optional[Vec3] = None
        for f in range(last_frame + 1):
            if not planted[f]:
                anchor = None
                continue
            cur = foot_positions[f]
            if anchor is None:
                cur_l = list(cur)
                cur_l[up_axis] = floor_h
                anchor = (cur_l[0], cur_l[1], cur_l[2])
            holder = holders[f]
            u_m, lo_m, e_m = foot_world[f]
            pole = forward_v
            if holder is not None:
                # Rotate character bind forward vector by pelvis world orientation, projected horizontally.
                bind_holder = None
                for p_idx in path:
                    bm = matrix_of(binds[p_idx])
                    bind_holder = bm if bind_holder is None else matrix_multiply(bm, bind_holder)
                if bind_holder is not None:
                    rel = matrix_multiply(_inverse(bind_holder), holder)
                    px = forward_v[0] * rel[0] + forward_v[1] * rel[4] + forward_v[2] * rel[8]
                    py = forward_v[0] * rel[1] + forward_v[1] * rel[5] + forward_v[2] * rel[9]
                    pz = forward_v[0] * rel[2] + forward_v[1] * rel[6] + forward_v[2] * rel[10]
                    pl = [px, py, pz]
                    pl[up_axis] = 0.0
                    plen = math.sqrt(pl[0] * pl[0] + pl[1] * pl[1] + pl[2] * pl[2])
                    if plen > 1e-5:
                        pole = (pl[0] / plen, pl[1] / plen, pl[2] / plen)
            u2, lo2, e2 = _solve_limb(u_m, lo_m, e_m, anchor, pole, True)  # type: ignore[arg-type]
            for idx_b, m_new in (
                (upper_i, u2 if holder is None else matrix_multiply(u2, _inverse(holder))),
                (lower_i, matrix_multiply(lo2, _inverse(u2))),
                (end_i, matrix_multiply(e2, _inverse(lo2))),
            ):
                deltas[idx_b][f] = decompose(binds[idx_b], transform_of(m_new))


def apply_mocap_cleanup(
    clip: MotionClip,
    skeleton,
    options: MocapCleanupOptions,
    *,
    base_clip: Optional[MotionClip] = None,
    should_stop=None,
    _skip_body_fit: bool = False,
) -> MotionClip:
    """Apply smoothing, root lock, upper-body isolation, grip protection, foot IK, body fit, limits, and loop blending."""

    def check() -> None:
        if should_stop is not None and should_stop():
            raise ValueError("Cleanup cancelled.")

    worked = clip
    # 1. Trim / Speed / Mirror using ClipEdit non-destructively first.
    if (
        abs(options.speed - 1.0) > 1e-4
        or options.trim_start > 1e-4
        or options.trim_end > 1e-4
        or options.mirror
    ):
        edit = ClipEdit(
            worked,
            speed=max(0.1, min(5.0, float(options.speed))),
            trim_start=max(0.0, float(options.trim_start)),
            trim_end=(None if float(options.trim_end) <= 1e-4 else float(options.trim_end)),
            mirror=bool(options.mirror),
        )
        worked = render(edit, skeleton, should_stop=should_stop)

    bones = list(getattr(skeleton, "bones", ()) or ())
    if not bones:
        return worked
    last_frame = max(1, int(round(worked.duration * FPS)))
    deltas = _sample_all_deltas(worked, skeleton, last_frame)

    base_deltas = _sample_all_deltas(base_clip, skeleton, last_frame) if base_clip is not None else None
    regions = body_regions(skeleton)
    upper_hashes = regions.get("Upper body", frozenset())
    grip_hashes = _preserve_grip_hashes(skeleton)
    root_hashes = {t.name_hash for t in worked.tracks if t.root_motion}

    check()
    # 2. Temporal smoothing on non-protected tracks.
    if options.smoothing > 0.01:
        for index, bone in enumerate(bones):
            if options.preserve_weapon_grip and bone.name_hash in grip_hashes:
                continue
            deltas[index] = _smooth_series(deltas[index], options.smoothing)

    # 3. Upper-body only: lower-body & root tracks revert to base clip (sampled modulo base length) or bind pose.
    if options.upper_body_only and upper_hashes:
        base_last = max(1, base_clip.last_frame) if base_clip is not None else 1
        for index, bone in enumerate(bones):
            if bone.name_hash in upper_hashes:
                continue
            deltas[index] = [
                (sample_delta(base_clip, bone.name_hash, float(f % base_last)) or Transform())
                if base_clip is not None
                else Transform()
                for f in range(last_frame + 1)
            ]

    # 4. Preserve weapon hand grip / fingers from base clip (or bind pose).
    if options.preserve_weapon_grip and grip_hashes:
        base_last = max(1, base_clip.last_frame) if base_clip is not None else 1
        for index, bone in enumerate(bones):
            if bone.name_hash not in grip_hashes:
                continue
            deltas[index] = [
                (sample_delta(base_clip, bone.name_hash, float(f % base_last)) or Transform())
                if base_clip is not None
                else Transform()
                for f in range(last_frame + 1)
            ]

    # 5. In-place root lock: strip horizontal travel in parent/world space while keeping vertical bounce.
    if options.in_place:
        for index, bone in enumerate(bones):
            if bone.name_hash not in root_hashes:
                continue
            series = deltas[index]
            if not series:
                continue
            bind = bind_transform(bone)
            locals_ = [compose(bind, delta) for delta in series]
            start_tr = locals_[0].translation
            deltas[index] = [
                decompose(
                    bind,
                    replace(
                        local,
                        translation=(start_tr[0], local.translation[1], start_tr[2]),
                    ),
                )
                for local in locals_
            ]

    check()
    # 6. Contact & body-capsule clearance fitting (when run standalone after load/import).
    if (
        (options.fit_contacts or options.body_clearance)
        and not _skip_body_fit
        and not options.upper_body_only
    ):
        from .fit import BodyFitSolver, FitOptions
        from .pose import IDENTITY_MATRIX, quat_multiply as _qm
        from .rig_slots import (
            BODY_SLOTS,
            fill_missing_body_places,
            mat3_from_quat,
            mat3_mul,
            mat3_transpose,
            mat3_vec,
            quat_from_mat3,
            rotation_mat3_from_matrix16,
        )

        solver = BodyFitSolver(skeleton)
        fit_opt = FitOptions(
            floor=bool(options.foot_ground_lock),
            contacts=bool(options.fit_contacts),
            clearance=bool(options.body_clearance),
        )
        src_has_slots = set(solver.canon_to_idx)
        for f in range(last_frame + 1):
            if f % 12 == 0:
                check()
            world_mats = [IDENTITY_MATRIX] * len(bones)
            for idx, bone in enumerate(bones):
                bind = bind_transform(bone)
                lm = matrix_of(compose(bind, deltas[idx][f]))
                p = bone.parent_index
                world_mats[idx] = matrix_multiply(lm, world_mats[p]) if 0 <= p < idx else lm
            sample_turns = {}
            sample_places_raw = {}
            for slot, idx in solver.canon_to_idx.items():
                wrot = quat_from_mat3(rotation_mat3_from_matrix16(world_mats[idx]))
                m_dw = mat3_mul(mat3_transpose(mat3_from_quat(solver.target_rest_rot[idx])), mat3_from_quat(wrot))
                m_db = mat3_mul(mat3_mul(solver.facing_tgt, m_dw), solver.to_body_tgt)
                sa = solver.tgt_align.get(slot, IDENTITY_QUAT)
                sample_turns[slot] = quat_from_mat3(mat3_mul(mat3_transpose(mat3_from_quat(sa)), m_db))
                if slot in BODY_SLOTS:
                    pb = mat3_vec((float(world_mats[idx][12]), float(world_mats[idx][13]), float(world_mats[idx][14])), solver.to_body_tgt)
                    sample_places_raw[slot] = (
                        pb[0] - solver.hips_rest_body[0],
                        pb[1] - solver.floor_y,
                        pb[2] - solver.hips_rest_body[2],
                    )
            sample_places = fill_missing_body_places(sample_places_raw, solver.tgt_leg)
            target_world_rot, hips_world_pos = solver.solve_frame(
                sample_turns, sample_places, src_has_slots, solver.tgt_leg, solver.tgt_rest_body, fit_opt
            )
            solved_world_rot: List[Tuple[float, float, float, float]] = [IDENTITY_QUAT] * len(bones)
            hips_delta = tuple(hips_world_pos[i] - solver.hips_rest[i] for i in range(3))
            for idx, bone in enumerate(bones):
                if options.preserve_weapon_grip and bone.name_hash in grip_hashes:
                    continue
                bind = bind_transform(bone)
                parent = bone.parent_index
                p_w_rot = solved_world_rot[parent] if 0 <= parent < idx else IDENTITY_QUAT
                d_rot = target_world_rot.get(idx)
                local_rot = quat_normalize(_qm((-p_w_rot[0], -p_w_rot[1], -p_w_rot[2], p_w_rot[3]), d_rot)) if d_rot is not None else compose(bind, deltas[idx][f]).rotation
                solved_world_rot[idx] = quat_normalize(_qm(p_w_rot, local_rot))
                local_trans = compose(bind, deltas[idx][f]).translation
                if solver.hips_idx is not None and idx == solver.hips_idx:
                    off = (
                        hips_delta[0],
                        hips_delta[1],
                        hips_delta[2],
                    )
                    from .pose import quat_rotate as _qr

                    w_off = _qr((-p_w_rot[0], -p_w_rot[1], -p_w_rot[2], p_w_rot[3]), off)
                    local_trans = (bind.translation[0] + w_off[0], bind.translation[1] + w_off[1], bind.translation[2] + w_off[2])
                deltas[idx][f] = decompose(bind, Transform(translation=local_trans, rotation=local_rot, scale=bind.scale))

    # 7. Anatomical joint limits (clamps hyper-extension & extreme twist without touching face/prop bones).
    if options.enforce_joint_limits:
        from .ik_limits import clamp_pose_deltas

        for f in range(last_frame + 1):
            if f % 20 == 0:
                check()
            frame_map = {idx: deltas[idx][f] for idx in range(len(bones))}
            clamped = clamp_pose_deltas(skeleton, frame_map, preserve_authored=True)
            for idx, tr in clamped.items():
                if options.preserve_weapon_grip and bones[idx].name_hash in grip_hashes:
                    continue
                deltas[idx][f] = tr

    # 8. Foot ground-lock IK (skipped if upper_body_only already preserves game legs).
    if options.foot_ground_lock and not options.upper_body_only:
        _apply_foot_ground_lock(skeleton, deltas, last_frame)

    # 7. Seamless loop blend across the trailing N frames.
    blend_n = max(0, min(last_frame // 2, int(options.loop_blend_frames)))
    if blend_n >= 2:
        for index, bone in enumerate(bones):
            if options.preserve_weapon_grip and bone.name_hash in grip_hashes:
                continue
            series = deltas[index]
            head = series[0]
            for step in range(blend_n):
                f = last_frame - blend_n + 1 + step
                if f <= 0 or f > last_frame:
                    continue
                alpha = (step + 1) / float(blend_n)
                cur = series[f]
                series[f] = Transform(
                    translation=(
                        cur.translation[0] + (head.translation[0] - cur.translation[0]) * alpha,
                        cur.translation[1] + (head.translation[1] - cur.translation[1]) * alpha,
                        cur.translation[2] + (head.translation[2] - cur.translation[2]) * alpha,
                    ),
                    rotation=quat_slerp(cur.rotation, head.rotation, alpha),
                    scale=cur.scale,
                )

    del base_deltas
    hash_to_index = {bone.name_hash: bone.index for bone in bones}
    out_tracks: List[BoneTrack] = []
    for track in worked.tracks:
        b_idx = hash_to_index.get(track.name_hash)
        if b_idx is None:
            out_tracks.append(track)
            continue
        series = deltas[b_idx]
        animated = any(
            abs(t.rotation[3]) < 0.99995
            or sum(abs(c) for c in t.translation) > 1e-5
            or sum(abs(s - 1.0) for s in t.scale) > 1e-4
            for t in series
        )
        if not animated and not track.root_motion:
            out_tracks.append(BoneTrack(track.name_hash, rotation=((0, IDENTITY_QUAT),)))
            continue
        tpl_track = replace(
            track,
            rotation=track.rotation or ((0, IDENTITY_QUAT),),
            translation=track.translation or (((0, (0.0, 0.0, 0.0)),) if track.root_motion else ()),
        )
        out_tracks.append(_rebuild(tpl_track, series))

    return replace(
        worked,
        duration=last_frame / FPS,
        tracks=tuple(out_tracks),
        key_bytes=0,
        passthrough=replace(worked.passthrough, trailing=b""),
    )


__all__ = ["MocapCleanupOptions", "apply_mocap_cleanup"]
