"""Additive `B_face_com` facial expression `.paa` layering."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from .format import FPS, MotionClip
from .pose import (
    IDENTITY_QUAT,
    Quat,
    Transform,
    Vec3,
    quat_multiply,
    quat_normalize,
    quat_slerp,
    sample_delta,
)


@dataclass(frozen=True)
class FacialLayer:
    """An additive facial expression clip layered onto `B_face_com` descendant bones."""

    source: MotionClip
    label: str = ""
    start: float = 0.0
    duration: float = 1.0
    strength: float = 1.0
    fade_in: float = 0.15
    fade_out: float = 0.15
    ease: str = "smooth"
    play_motion: bool = False


def face_bone_indices(skeleton) -> Tuple[int, ...]:
    """Return all descendant bone indices under `B_face_com` (never body bones)."""

    bones = list(getattr(skeleton, "bones", ()) or ())
    if not bones:
        return ()

    roots = {
        idx
        for idx, bone in enumerate(bones)
        if bone.name.lower() == "b_face_com" or "b_face_com" in bone.name.lower()
    }
    if not roots:
        return ()

    children_by_parent: Dict[int, List[int]] = {}
    for idx, bone in enumerate(bones):
        children_by_parent.setdefault(bone.parent_index, []).append(idx)

    descendants: List[int] = []
    seen = set(roots)
    queue = sorted(roots)
    while queue:
        cur = queue.pop(0)
        for child in children_by_parent.get(cur, ()):
            if child not in seen:
                seen.add(child)
                descendants.append(child)
                queue.append(child)

    if not descendants:
        return tuple(sorted(roots))
    return tuple(sorted(descendants))


def face_bone_hashes(skeleton) -> FrozenSet[int]:
    """Return `name_hash` values for all facial expression bones in `skeleton`."""

    bones = list(getattr(skeleton, "bones", ()) or ())
    return frozenset(bones[i].name_hash for i in face_bone_indices(skeleton) if 0 <= i < len(bones))


def peak_facial_frame(clip: MotionClip, skeleton) -> float:
    """Find the frame index where `clip`'s facial bones diverge furthest from bind."""

    bones = list(getattr(skeleton, "bones", ()) or ())
    f_indices = face_bone_indices(skeleton)
    if not f_indices:
        return 0.0
    hashes = [bones[i].name_hash for i in f_indices]
    last_frame = max(0, int(round(max(0.0, float(clip.duration)) * FPS)))
    best_frame = 0.0
    best_score = -1.0
    for f in range(last_frame + 1):
        score = 0.0
        for nh in hashes:
            d = sample_delta(clip, nh, float(f))
            if d is None:
                continue
            q = quat_normalize(d.rotation)
            w = min(1.0, abs(q[3]))
            angle = 2.0 * math.acos(w)
            t_mag = math.sqrt(sum(c * c for c in d.translation))
            score += angle + t_mag * 10.0
        if score > best_score:
            best_score = score
            best_frame = float(f)
    return best_frame


def ease_curve(t: float, mode: str = "smooth") -> float:
    """Evaluate fade ease curve in `[0, 1]` (`linear`, `smooth`, `ease_in`, `ease_out`, `sharp`)."""

    u = 0.0 if t <= 0.0 else (1.0 if t >= 1.0 else float(t))
    key = str(mode or "smooth").strip().lower()
    if key == "linear":
        return u
    if key == "ease_in":
        return u * u
    if key == "ease_out":
        inv = 1.0 - u
        return 1.0 - inv * inv
    if key == "sharp":
        return u * u * u * (u * (6.0 * u - 15.0) + 10.0)
    return u * u * (3.0 - 2.0 * u)


def facial_layer_weight(layer: FacialLayer, time_s: float) -> float:
    """Compute effective `[0, strength]` weight of `layer` at elapsed `time_s` seconds."""

    dur = float(layer.duration)
    if dur <= 0.0:
        dur = max(1.0 / FPS, float(getattr(layer.source, "duration", 0.0) or 0.0))
    if time_s < layer.start - 1e-9 or time_s > layer.start + dur + 1e-9:
        return 0.0

    local_t = time_s - layer.start
    fade_in = max(0.0, float(layer.fade_in))
    fade_out = max(0.0, float(layer.fade_out))
    if fade_in + fade_out > dur and (fade_in + fade_out) > 1e-9:
        scale = dur / (fade_in + fade_out)
        fade_in *= scale
        fade_out *= scale

    env = 1.0
    if fade_in > 1e-6 and local_t < fade_in:
        env = min(env, ease_curve(local_t / fade_in, layer.ease))
    if fade_out > 1e-6 and (dur - local_t) < fade_out:
        env = min(env, ease_curve((dur - local_t) / fade_out, layer.ease))
    return max(0.0, float(layer.strength)) * max(0.0, min(1.0, env))


def _scale_delta_quat(q: Quat, weight: float) -> Quat:
    if weight <= 1e-7:
        return IDENTITY_QUAT
    qn = quat_normalize(q)
    if weight <= 1.0:
        return quat_slerp(IDENTITY_QUAT, qn, weight)
    if qn[3] < 0.0:
        qn = (-qn[0], -qn[1], -qn[2], -qn[3])
    vx, vy, vz, w = qn
    vlen = math.sqrt(vx * vx + vy * vy + vz * vz)
    if vlen < 1e-8:
        return IDENTITY_QUAT
    angle = 2.0 * math.atan2(vlen, max(-1.0, min(1.0, w))) * min(weight, 2.5)
    half = 0.5 * angle
    s = math.sin(half) / vlen
    return quat_normalize((vx * s, vy * s, vz * s, math.cos(half)))


def apply_facial_layers(
    base_deltas: Mapping[int, Transform],
    skeleton,
    layers: Sequence[FacialLayer],
    frame: float,
    fps: float = FPS,
    *,
    _peak_cache: Optional[Dict[int, float]] = None,
) -> Dict[int, Transform]:
    """Compose active `FacialLayer` expressions additively onto `base_deltas` on face bones only."""

    out = dict(base_deltas)
    if not layers:
        return out
    bones = list(getattr(skeleton, "bones", ()) or ())
    f_indices = face_bone_indices(skeleton)
    if not f_indices:
        return out

    time_s = float(frame) / max(1e-6, float(fps))
    active: List[Tuple[FacialLayer, float, float]] = []
    for layer in layers:
        w = facial_layer_weight(layer, time_s)
        if w <= 1e-6:
            continue
        if layer.play_motion:
            src_last = max(0, int(round(max(0.0, float(layer.source.duration)) * FPS)))
            src_frame = max(0.0, min(float(src_last), (time_s - layer.start) * FPS))
        else:
            key = id(layer.source)
            if _peak_cache is not None and key in _peak_cache:
                src_frame = _peak_cache[key]
            else:
                src_frame = peak_facial_frame(layer.source, skeleton)
                if _peak_cache is not None:
                    _peak_cache[key] = src_frame
        active.append((layer, w, src_frame))

    if not active:
        return out

    for b_idx in f_indices:
        nh = bones[b_idx].name_hash
        base = out.get(b_idx, Transform())
        tx, ty, tz = base.translation
        rot = quat_normalize(base.rotation)
        sx, sy, sz = base.scale
        changed = False
        for layer, w, src_frame in active:
            d = sample_delta(layer.source, nh, src_frame)
            if d is None:
                continue
            changed = True
            tx += d.translation[0] * w
            ty += d.translation[1] * w
            tz += d.translation[2] * w
            rot = quat_normalize(quat_multiply(rot, _scale_delta_quat(d.rotation, w)))
            sx *= 1.0 + (d.scale[0] - 1.0) * w
            sy *= 1.0 + (d.scale[1] - 1.0) * w
            sz *= 1.0 + (d.scale[2] - 1.0) * w
        if changed:
            out[b_idx] = Transform(translation=(tx, ty, tz), rotation=rot, scale=(sx, sy, sz))
    return out


_FACIAL_KEYWORDS = ("face", "facial", "emotion", "expression", "lip", "talk", "mouth", "blink")


def discover_facial_clip_entries(entries_or_paths: Sequence[object]) -> Tuple[object, ...]:
    """Filter archive clip entries or paths likely containing `B_face_com` facial expressions."""

    matches = []
    for item in entries_or_paths:
        text = str(getattr(item, "path", "") or getattr(item, "name", "") or item).replace("\\", "/").lower()
        if not text.endswith(".paa"):
            continue
        if any(tok in text for tok in _FACIAL_KEYWORDS):
            matches.append(item)
    return tuple(matches)


__all__ = [
    "FacialLayer",
    "apply_facial_layers",
    "discover_facial_clip_entries",
    "ease_curve",
    "face_bone_hashes",
    "face_bone_indices",
    "facial_layer_weight",
    "peak_facial_frame",
]
