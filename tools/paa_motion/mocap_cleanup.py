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
        bind_foot_y = float(foot_world[0][2][up_axis])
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
) -> MotionClip:
    """Apply smoothing, root lock, upper-body isolation, grip protection, foot IK, and loop blending."""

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
            trim_end=max(0.0, float(options.trim_end)),
            mirror=bool(options.mirror),
        )
        worked = edit.render(skeleton, should_stop=should_stop)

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

    # 5. In-place root lock: strip horizontal travel while keeping vertical bounce.
    if options.in_place:
        _left, up_axis_vec, _fwd = character_axes(skeleton)
        up_idx = max(range(3), key=lambda a: abs(up_axis_vec[a]))
        for index, bone in enumerate(bones):
            if bone.name_hash not in root_hashes:
                continue
            series = deltas[index]
            if not series:
                continue
            start_tr = series[0].translation
            deltas[index] = [
                Transform(
                    translation=tuple(
                        t.translation[c] if c == up_idx else start_tr[c]
                        for c in range(3)
                    ),  # type: ignore[arg-type]
                    rotation=t.rotation,
                    scale=t.scale,
                )
                for t in series
            ]

    check()
    # 6. Foot ground-lock IK (skipped if upper_body_only already preserves game legs).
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
