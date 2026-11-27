"""Retarget external `.bvh`, foreign `.glb`/`.gltf`, and 3D pose landmarks onto `Bip01` `.paa` clips."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from .bvh import BvhMotion
from .edit import (
    _Mirror,
    _bind_world,
    _rebuild,
    blank_clip,
    body_regions,
    character_axes,
    decompose,
    transform_of,
)
from .format import (
    FPS,
    FLAG_PACKED,
    FLAG_SKELETON_PATH,
    FLAG_UNIT_SCALE,
    PAA_VERSION,
    BoneTrack,
    MotionClip,
)
from .pose import (
    IDENTITY_MATRIX,
    IDENTITY_QUAT,
    Matrix,
    Quat,
    Transform,
    Vec3,
    bind_transform,
    compose,
    matrix_multiply,
    matrix_of,
    quat_multiply,
    quat_normalize,
    quat_rotate,
    quat_slerp,
    sample_delta,
    sample_delta_channel,
)


class RetargetError(ValueError):
    """Raised when a source skeleton or pose stream cannot map onto the target `.pab` rig."""


CANONICAL_JOINTS: Tuple[str, ...] = (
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
    "left_thumb1",
    "left_thumb2",
    "left_index1",
    "left_index2",
    "left_middle1",
    "left_middle2",
    "left_ring1",
    "left_ring2",
    "left_pinky1",
    "left_pinky2",
    "right_thumb1",
    "right_thumb2",
    "right_index1",
    "right_index2",
    "right_middle1",
    "right_middle2",
    "right_ring1",
    "right_ring2",
    "right_pinky1",
    "right_pinky2",
)

CORE_HUMANOID_JOINTS: Tuple[str, ...] = (
    "hips",
    "spine",
    "left_upper_arm",
    "left_forearm",
    "left_hand",
    "right_upper_arm",
    "right_forearm",
    "right_hand",
    "left_thigh",
    "left_shin",
    "left_foot",
    "right_thigh",
    "right_shin",
    "right_foot",
)


def _norm_bone(name: str) -> str:
    text = str(name or "").strip()
    if "|" in text:
        text = text.rsplit("|", 1)[-1]
    if ":" in text:
        text = text.rsplit(":", 1)[-1]
    text = re.sub(r"\.\d{3}$", "", text)
    if text.lower().startswith("mixamorig"):
        text = re.sub(r"^mixamorig\d*[_\-\s]*", "", text, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]+", "", text.lower())


_BIP01_ALIASES: Dict[str, Tuple[str, ...]] = {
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
    "left_index1": ("bip01lfinger1",),
    "left_index2": ("bip01lfinger11",),
    "left_middle1": ("bip01lfinger2",),
    "left_middle2": ("bip01lfinger21",),
    "left_ring1": ("bip01lfinger3",),
    "left_ring2": ("bip01lfinger31",),
    "left_pinky1": ("bip01lfinger4",),
    "left_pinky2": ("bip01lfinger41",),
    "right_thumb1": ("bip01rfinger0",),
    "right_thumb2": ("bip01rfinger01",),
    "right_index1": ("bip01rfinger1",),
    "right_index2": ("bip01rfinger11",),
    "right_middle1": ("bip01rfinger2",),
    "right_middle2": ("bip01rfinger21",),
    "right_ring1": ("bip01rfinger3",),
    "right_ring2": ("bip01rfinger31",),
    "right_pinky1": ("bip01rfinger4",),
    "right_pinky2": ("bip01rfinger41",),
}

RIG_PRESETS: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "bip01": _BIP01_ALIASES,
    "mixamo": {
        "hips": ("hips", "mixamorighips"),
        "spine": ("spine",),
        "spine1": ("spine1",),
        "spine2": ("spine2", "chest"),
        "neck": ("neck",),
        "head": ("head",),
        "left_shoulder": ("leftshoulder",),
        "left_upper_arm": ("leftarm",),
        "left_forearm": ("leftforearm",),
        "left_hand": ("lefthand",),
        "right_shoulder": ("rightshoulder",),
        "right_upper_arm": ("rightarm",),
        "right_forearm": ("rightforearm",),
        "right_hand": ("righthand",),
        "left_thigh": ("leftupleg",),
        "left_shin": ("leftleg",),
        "left_foot": ("leftfoot",),
        "left_toe": ("lefttoebase", "lefttoe"),
        "right_thigh": ("rightupleg",),
        "right_shin": ("rightleg",),
        "right_foot": ("rightfoot",),
        "right_toe": ("righttoebase", "righttoe"),
        "left_thumb1": ("lefthandthumb1",),
        "left_thumb2": ("lefthandthumb2",),
        "left_index1": ("lefthandindex1",),
        "left_index2": ("lefthandindex2",),
        "left_middle1": ("lefthandmiddle1",),
        "left_middle2": ("lefthandmiddle2",),
        "left_ring1": ("lefthandring1",),
        "left_ring2": ("lefthandring2",),
        "left_pinky1": ("lefthandpinky1",),
        "left_pinky2": ("lefthandpinky2",),
        "right_thumb1": ("righthandthumb1",),
        "right_thumb2": ("righthandthumb2",),
        "right_index1": ("righthandindex1",),
        "right_index2": ("righthandindex2",),
        "right_middle1": ("righthandmiddle1",),
        "right_middle2": ("righthandmiddle2",),
        "right_ring1": ("righthandring1",),
        "right_ring2": ("righthandring2",),
        "right_pinky1": ("righthandpinky1",),
        "right_pinky2": ("righthandpinky2",),
    },
    "smpl": {
        "hips": ("pelvis", "root", "hips"),
        "spine": ("spine1", "spine"),
        "spine1": ("spine2",),
        "spine2": ("spine3", "chest"),
        "neck": ("neck",),
        "head": ("head",),
        "left_shoulder": ("leftcollar", "lcollar"),
        "left_upper_arm": ("leftshoulder", "lshoulder", "leftupperarm"),
        "left_forearm": ("leftelbow", "lelbow", "leftforearm"),
        "left_hand": ("leftwrist", "lwrist", "lefthand"),
        "right_shoulder": ("rightcollar", "rcollar"),
        "right_upper_arm": ("rightshoulder", "rshoulder", "rightupperarm"),
        "right_forearm": ("rightelbow", "relbow", "rightforearm"),
        "right_hand": ("rightwrist", "rwrist", "righthand"),
        "left_thigh": ("lefthip", "lhip"),
        "left_shin": ("leftknee", "lknee"),
        "left_foot": ("leftankle", "lankle"),
        "left_toe": ("leftfoot", "lfoot", "lefttoe"),
        "right_thigh": ("righthip", "rhip"),
        "right_shin": ("rightknee", "rknee"),
        "right_foot": ("rightankle", "rankle"),
        "right_toe": ("rightfoot", "rfoot", "righttoe"),
    },
    "rokoko": {
        "hips": ("hip", "hips", "pelvis"),
        "spine": ("spine",),
        "spine1": ("chest", "spine1"),
        "spine2": ("upperchest", "spine2"),
        "neck": ("neck",),
        "head": ("head",),
        "left_shoulder": ("leftshoulder", "lclavicle"),
        "left_upper_arm": ("leftupperarm", "lupperarm"),
        "left_forearm": ("leftlowerarm", "leftforearm", "lforearm"),
        "left_hand": ("lefthand", "lhand"),
        "right_shoulder": ("rightshoulder", "rclavicle"),
        "right_upper_arm": ("rightupperarm", "rupperarm"),
        "right_forearm": ("rightlowerarm", "rightforearm", "rforearm"),
        "right_hand": ("righthand", "rhand"),
        "left_thigh": ("leftthigh", "leftupleg", "lthigh"),
        "left_shin": ("leftshin", "leftlowerleg", "lshin"),
        "left_foot": ("leftfoot", "lfoot"),
        "left_toe": ("lefttoe", "lefttoebase", "ltoe"),
        "right_thigh": ("rightthigh", "rightupleg", "rthigh"),
        "right_shin": ("rightshin", "rightlowerleg", "rshin"),
        "right_foot": ("rightfoot", "rfoot"),
        "right_toe": ("righttoe", "righttoebase", "rtoe"),
    },
    "rigify": {
        "hips": ("torso", "hips", "defspine"),
        "spine": ("defspine001", "spine001"),
        "spine1": ("defspine002", "spine002"),
        "spine2": ("defspine003", "spine003", "chest"),
        "neck": ("defspine004", "neck"),
        "head": ("defspine006", "head"),
        "left_shoulder": ("defshoulderl", "shoulderl"),
        "left_upper_arm": ("defupperarml", "upperarml"),
        "left_forearm": ("defforearml", "forearml"),
        "left_hand": ("defhandl", "handl"),
        "right_shoulder": ("defshoulderr", "shoulderr"),
        "right_upper_arm": ("defupperarmr", "upperarmr"),
        "right_forearm": ("defforearmr", "forearmr"),
        "right_hand": ("defhandr", "handr"),
        "left_thigh": ("defthighl", "thighl"),
        "left_shin": ("defshinl", "shinl"),
        "left_foot": ("deffootl", "footl"),
        "left_toe": ("deftoel", "toel"),
        "right_thigh": ("defthighr", "thighr"),
        "right_shin": ("defshinr", "shinr"),
        "right_foot": ("deffootr", "footr"),
        "right_toe": ("deftoer", "toer"),
    },
    "cmu": {
        "hips": ("hips", "root"),
        "spine": ("lowerback", "spine"),
        "spine1": ("spine1", "thorax"),
        "spine2": ("chest",),
        "neck": ("neck", "neck1"),
        "head": ("head",),
        "left_shoulder": ("leftshoulder", "lclavicle"),
        "left_upper_arm": ("leftarm", "lshoulder"),
        "left_forearm": ("leftforearm", "lelbow"),
        "left_hand": ("lefthand", "lwrist"),
        "right_shoulder": ("rightshoulder", "rclavicle"),
        "right_upper_arm": ("rightarm", "rshoulder"),
        "right_forearm": ("rightforearm", "relbow"),
        "right_hand": ("righthand", "rwrist"),
        "left_thigh": ("leftupleg", "lfemur", "lhip"),
        "left_shin": ("leftleg", "ltibia", "lknee"),
        "left_foot": ("leftfoot", "lfoot"),
        "left_toe": ("lefttoebase", "ltoes"),
        "right_thigh": ("rightupleg", "rfemur", "rhip"),
        "right_shin": ("rightleg", "rtibia", "rknee"),
        "right_foot": ("rightfoot", "rfoot"),
        "right_toe": ("righttoebase", "rtoes"),
    },
}


@dataclass(frozen=True)
class RigMappingResult:
    preset: str
    mapping: Dict[str, str]
    canonical_to_target: Dict[str, str]
    unmatched_sources: Tuple[str, ...]
    coverage: float


@dataclass(frozen=True)
class RetargetReport:
    clip: MotionClip
    preset: str
    matched: Tuple[str, ...]
    unmatched: Tuple[str, ...]
    seconds: float
    animation: str = ""
    legs_tracked: bool = True


def _resolve_target_canonical_bones(skeleton) -> Dict[str, object]:
    bones = list(getattr(skeleton, "bones", ()) or ())
    by_norm: Dict[str, object] = {}
    for bone in bones:
        by_norm.setdefault(_norm_bone(bone.name), bone)
    resolved: Dict[str, object] = {}
    for canonical, aliases in _BIP01_ALIASES.items():
        for alias in aliases:
            if alias in by_norm:
                resolved[canonical] = by_norm[alias]
                break
    return resolved


def is_humanoid_skeleton(skeleton) -> Tuple[bool, str]:
    """Return `(True, "")` if `skeleton` carries standard humanoid `Bip01` limb and spine bones."""

    bones = list(getattr(skeleton, "bones", ()) or ())
    if not bones:
        return False, "No character skeleton is loaded."
    resolved = _resolve_target_canonical_bones(skeleton)
    required = (
        "hips",
        "spine",
        "left_upper_arm",
        "left_forearm",
        "left_hand",
        "right_upper_arm",
        "right_forearm",
        "right_hand",
        "left_thigh",
        "left_shin",
        "left_foot",
        "right_thigh",
        "right_shin",
        "right_foot",
    )
    missing = [name for name in required if name not in resolved]
    if missing:
        return (
            False,
            f"The loaded rig is not a standard humanoid Bip01 skeleton (missing {', '.join(missing[:4])}). "
            "Human motion capture only targets humanoid rigs automatically.",
        )
    return True, ""


def detect_rig_mapping(
    source_names: Sequence[str],
    skeleton,
    *,
    custom_mapping: Optional[Mapping[str, str]] = None,
) -> RigMappingResult:
    """Detect the best source preset and build a `{source_name: target_bone_name}` map."""

    target_by_canonical = _resolve_target_canonical_bones(skeleton)
    target_names_exact = {bone.name: bone for bone in getattr(skeleton, "bones", ()) or ()}
    canonical_to_target = {k: b.name for k, b in target_by_canonical.items()}

    source_by_norm: Dict[str, str] = {}
    for src in source_names:
        norm = _norm_bone(src)
        if norm and norm not in source_by_norm:
            source_by_norm[norm] = src

    best_preset = "custom"
    best_hits: Dict[str, str] = {}
    for preset_name, table in RIG_PRESETS.items():
        hits: Dict[str, str] = {}
        for canonical, aliases in table.items():
            if canonical not in target_by_canonical:
                continue
            for alias in aliases:
                if alias in source_by_norm:
                    hits[source_by_norm[alias]] = target_by_canonical[canonical].name  # type: ignore[attr-defined]
                    break
        if len(hits) > len(best_hits):
            best_hits = hits
            best_preset = preset_name

    # Fallback direct exact normalized match for extra matching names.
    target_by_norm = {_norm_bone(b.name): b.name for b in getattr(skeleton, "bones", ()) or ()}
    for src in source_names:
        if src not in best_hits:
            norm = _norm_bone(src)
            if norm in target_by_norm:
                best_hits[src] = target_by_norm[norm]

    if custom_mapping:
        for src, dst in custom_mapping.items():
            if not src:
                continue
            if dst and dst in target_names_exact:
                best_hits[src] = dst
            elif dst == "" and src in best_hits:
                del best_hits[src]

    unmatched = tuple(s for s in source_names if s not in best_hits)
    core_hits = sum(1 for c in CORE_HUMANOID_JOINTS if canonical_to_target.get(c) in set(best_hits.values()))
    coverage = core_hits / float(len(CORE_HUMANOID_JOINTS))
    return RigMappingResult(
        preset=best_preset if best_hits else "unknown",
        mapping=best_hits,
        canonical_to_target=canonical_to_target,
        unmatched_sources=unmatched,
        coverage=coverage,
    )


def _v_sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _v_dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _v_cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _v_norm(v: Vec3) -> Vec3:
    ln = math.sqrt(_v_dot(v, v))
    return (v[0] / ln, v[1] / ln, v[2] / ln) if ln > 1e-8 else (0.0, 1.0, 0.0)


def _quat_conj(q: Quat) -> Quat:
    return (-q[0], -q[1], -q[2], q[3])


def _quat_from_vectors(u: Vec3, v: Vec3) -> Quat:
    ua = _v_norm(u)
    va = _v_norm(v)
    dot = max(-1.0, min(1.0, _v_dot(ua, va)))
    if dot > 0.99999:
        return IDENTITY_QUAT
    if dot < -0.99999:
        ortho = _v_cross(ua, (1.0, 0.0, 0.0) if abs(ua[0]) < 0.8 else (0.0, 1.0, 0.0))
        axis = _v_norm(ortho)
        return (axis[0], axis[1], axis[2], 0.0)
    axis = _v_cross(ua, va)
    return quat_normalize((axis[0], axis[1], axis[2], 1.0 + dot))


def _basis_quat(right: Vec3, up: Vec3) -> Quat:
    """Right-handed rotation matrix whose columns match orthonormalized `(right, up, forward)`."""

    u = _v_norm(up)
    r_proj = _v_sub(right, (u[0] * _v_dot(right, u), u[1] * _v_dot(right, u), u[2] * _v_dot(right, u)))
    if math.sqrt(_v_dot(r_proj, r_proj)) < 1e-5:
        r_proj = _v_cross(u, (0.0, 0.0, 1.0) if abs(u[2]) < 0.8 else (0.0, 1.0, 0.0))
    r = _v_norm(r_proj)
    f = _v_norm(_v_cross(r, u))
    # Matrix columns r, u, f -> row-major components for transform_of or direct quat conversion:
    m00, m01, m02 = r[0], u[0], f[0]
    m10, m11, m12 = r[1], u[1], f[1]
    m20, m21, m22 = r[2], u[2], f[2]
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


def _compute_world_alignment(
    src_positions: Mapping[str, Vec3],
    target_positions: Mapping[str, Vec3],
) -> Quat:
    def axes(pos: Mapping[str, Vec3]) -> Tuple[Vec3, Vec3]:
        hips = pos.get("hips", (0.0, 1.0, 0.0))
        top = pos.get("head") or pos.get("neck") or pos.get("spine2") or pos.get("spine")
        up = _v_sub(top, hips) if top is not None else (0.0, 1.0, 0.0)
        l_arm = pos.get("left_upper_arm") or pos.get("left_thigh")
        r_arm = pos.get("right_upper_arm") or pos.get("right_thigh")
        right = _v_sub(l_arm, r_arm) if l_arm is not None and r_arm is not None else (1.0, 0.0, 0.0)
        return right, up

    sr, su = axes(src_positions)
    tr, tu = axes(target_positions)
    q_src = _basis_quat(sr, su)
    q_dst = _basis_quat(tr, tu)
    return quat_normalize(quat_multiply(q_dst, _quat_conj(q_src)))


def _canonical_rest_positions_for_target(skeleton, bind_world) -> Dict[str, Vec3]:
    by_can = _resolve_target_canonical_bones(skeleton)
    return {
        canonical: tuple(bind_world[bone.index][12:15])  # type: ignore[attr-defined]
        for canonical, bone in by_can.items()
    }


def _hip_height(pos: Mapping[str, Vec3]) -> float:
    hips = pos.get("hips")
    feet = [pos[k] for k in ("left_foot", "right_foot", "left_toe", "right_toe") if k in pos]
    if hips is None or not feet:
        return 0.95
    top = pos.get("head") or pos.get("neck") or pos.get("spine2")
    up = _v_norm(_v_sub(top, hips)) if top is not None else (0.0, 1.0, 0.0)
    avg_foot = (
        sum(f[0] for f in feet) / len(feet),
        sum(f[1] for f in feet) / len(feet),
        sum(f[2] for f in feet) / len(feet),
    )
    return max(0.25, abs(_v_dot(_v_sub(hips, avg_foot), up)))


def _root_delta_for_world_target(
    bones,
    bind_world,
    target_world_rot: Dict[int, Quat],
    hips_idx: Optional[int],
    hips_world_pos: Optional[Vec3],
    target_hips_rest: Vec3,
    clip_template: MotionClip,
) -> Dict[int, List[Transform]]:
    """Build per-frame delta `Transform` from solved target world rotations + pelvis position."""

    world_rot: List[Quat] = [IDENTITY_QUAT] * len(bones)
    out: Dict[int, Transform] = {}
    root_hashes = {t.name_hash for t in clip_template.tracks if t.root_motion}
    pelvis_delta = _v_sub(hips_world_pos, target_hips_rest) if hips_world_pos is not None else (0.0, 0.0, 0.0)
    for index, bone in enumerate(bones):
        bind = bind_transform(bone)
        parent = bone.parent_index
        parent_w_rot = world_rot[parent] if 0 <= parent < index else transform_of(bind_world[parent]).rotation if 0 <= parent < len(bind_world) else IDENTITY_QUAT
        desired_w_rot = target_world_rot.get(index)
        if desired_w_rot is not None:
            local_rot = quat_normalize(quat_multiply(_quat_conj(parent_w_rot), desired_w_rot))
        else:
            local_rot = bind.rotation
        world_rot[index] = quat_normalize(quat_multiply(parent_w_rot, local_rot))
        local_trans = bind.translation
        if hips_idx is not None and index == hips_idx and hips_world_pos is not None:
            world_offset = quat_rotate(_quat_conj(parent_w_rot), pelvis_delta)
            local_trans = (
                bind.translation[0] + world_offset[0],
                bind.translation[1] + world_offset[1],
                bind.translation[2] + world_offset[2],
            )
        delta = decompose(bind, Transform(translation=local_trans, rotation=local_rot, scale=bind.scale))
        if bone.name_hash in root_hashes and desired_w_rot is None and hips_idx is not None and index != hips_idx:
            # Keep root helper identity unless directly targeted.
            delta = Transform()
        out[index] = delta
    return out


def _stretch_track_to_last(track: BoneTrack, last_frame: int, template: MotionClip) -> BoneTrack:
    """Keep an untouched `template` track clipped/held cleanly at `last_frame`."""

    if not track.animated or last_frame >= template.last_frame:
        return replace(track, packed=False) if track.packed else track
    keep = {}
    for channel in ("scale", "rotation", "translation"):
        keys = getattr(track, channel)
        if not keys:
            keep[channel] = ()
            continue
        kept = tuple(k for k in keys if k[0] <= last_frame) or keys[:1]
        if kept[0][0] > last_frame:
            kept = ((0, kept[0][1]),)
        if kept[-1][0] < last_frame and keys[-1][0] > last_frame:
            value = getattr(sample_delta_channel(track, channel, float(last_frame)), channel)
            kept += ((last_frame, tuple(float(v) for v in value)),)
        keep[channel] = kept
    return replace(track, packed=False, **keep)


def _is_non_identity_track(track: BoneTrack) -> bool:
    for _f, r in track.rotation:
        if len(r) == 4 and abs(r[3]) < 0.99995:
            return True
    for _f, t in track.translation:
        if len(t) == 3 and (abs(t[0]) + abs(t[1]) + abs(t[2])) > 1e-5:
            return True
    for _f, s in track.scale:
        if len(s) == 3 and (abs(s[0] - 1.0) + abs(s[1] - 1.0) + abs(s[2] - 1.0)) > 1e-4:
            return True
    return False


def _has_series_motion(series: Sequence[Transform]) -> bool:
    return any(
        abs(t.rotation[3]) < 0.99995 or sum(abs(c) for c in t.translation) > 1e-5
        for t in series
    )


def _derive_unit_scale(skeleton) -> float:
    bones = list(getattr(skeleton, "bones", ()) or ())
    pelvis = next((b for b in bones if b.name.lower() == "bip01 pelvis"), None)
    if pelvis is not None:
        bw = _bind_world(skeleton)
        y = abs(float(bw[pelvis.index][13]))
        if 0.3 < y < 3.0:
            return y
    return 0.97225 if bones else 0.0


def conform_clip_to_template(
    clip: MotionClip,
    template: Optional[MotionClip],
    skeleton=None,
) -> MotionClip:
    """Apply `clip`'s animated deltas onto `template`'s `.paa` header, bounds, and root layout."""

    if template is None or (template.flags & FLAG_PACKED) or any(t.packed for t in template.tracks):
        return clip

    last_frame = max(1, int(round(max(1.0 / FPS, clip.duration) * FPS)))
    clip_by_hash = {t.name_hash: t for t in clip.tracks}
    skeletal: List[BoneTrack] = []
    root: List[BoneTrack] = []
    seen = set()

    for tpl_track in template.tracks:
        seen.add(tpl_track.name_hash)
        src = clip_by_hash.get(tpl_track.name_hash)
        if src is not None and (_is_non_identity_track(src) or len(src.rotation) > 1 or len(src.translation) > 1):
            trans = src.translation
            if not tpl_track.root_motion and not tpl_track.translation:
                if all(sum(abs(c) for c in t) <= 1e-5 for _f, t in trans):
                    trans = ()
            updated = replace(
                tpl_track,
                packed=False,
                scale=src.scale if tpl_track.scale or any(
                    (abs(s[0] - 1.0) + abs(s[1] - 1.0) + abs(s[2] - 1.0)) > 1e-4 for _f, s in src.scale
                ) else (),
                rotation=src.rotation or tpl_track.rotation or ((0, IDENTITY_QUAT),),
                translation=trans if (trans or not tpl_track.root_motion) else (((0, (0.0, 0.0, 0.0)),)),
            )
            (root if tpl_track.root_motion else skeletal).append(updated)
        else:
            stretched = _stretch_track_to_last(tpl_track, last_frame, template)
            (root if tpl_track.root_motion else skeletal).append(stretched)

    order_map = {b.name_hash: b.index for b in getattr(skeleton, "bones", ()) or ()}
    extra_hashes = sorted(
        (t.name_hash for t in clip.tracks if t.name_hash not in seen and _is_non_identity_track(t)),
        key=lambda h: order_map.get(h, 0),
    )
    for name_hash in extra_hashes:
        src = clip_by_hash[name_hash]
        trans = src.translation if any(sum(abs(c) for c in t) > 1e-5 for _f, t in src.translation) else ()
        scale = src.scale if any(
            (abs(s[0] - 1.0) + abs(s[1] - 1.0) + abs(s[2] - 1.0)) > 1e-4 for _f, s in src.scale
        ) else ()
        skeletal.append(
            BoneTrack(
                name_hash=name_hash,
                scale=scale,
                rotation=src.rotation or ((0, IDENTITY_QUAT),),
                translation=trans,
                root_motion=False,
                wide_translation=False,
                packed=False,
            )
        )

    return replace(
        template,
        duration=clip.duration,
        tracks=tuple(skeletal + root),
        skeletal_bone_count=len(skeletal),
        root_bone_count=len(root),
        key_bytes=0,
        passthrough=replace(template.passthrough, trailing=b""),
    )


def _bake_retarged_clip(
    skeleton,
    template: Optional[MotionClip],
    frame_deltas: Sequence[Mapping[int, Transform]],
    last_frame: int,
) -> MotionClip:
    bones = list(getattr(skeleton, "bones", ()) or ())
    hash_to_index = {bone.name_hash: bone.index for bone in bones}
    can_keep_template = (
        template is not None
        and not (template.flags & FLAG_PACKED)
        and not any(t.packed for t in template.tracks)
    )

    if can_keep_template:
        assert template is not None
        skeletal: List[BoneTrack] = []
        root: List[BoneTrack] = []
        seen = set()
        for track in template.tracks:
            seen.add(track.name_hash)
            b_idx = hash_to_index.get(track.name_hash)
            if b_idx is None:
                (root if track.root_motion else skeletal).append(_stretch_track_to_last(track, last_frame, template))
                continue
            series = [frame_deltas[f].get(b_idx, Transform()) for f in range(last_frame + 1)]
            if not _has_series_motion(series):
                (root if track.root_motion else skeletal).append(_stretch_track_to_last(track, last_frame, template))
                continue
            tpl_track = replace(
                track,
                packed=False,
                rotation=track.rotation or ((0, IDENTITY_QUAT),),
                translation=track.translation or (((0, (0.0, 0.0, 0.0)),) if track.root_motion else ()),
            )
            (root if track.root_motion else skeletal).append(_rebuild(tpl_track, series))

        for bone in bones:
            if bone.name_hash in seen:
                continue
            series = [frame_deltas[f].get(bone.index, Transform()) for f in range(last_frame + 1)]
            if not _has_series_motion(series):
                continue
            has_trans = any(sum(abs(c) for c in t.translation) > 1e-5 for t in series)
            tpl_extra = BoneTrack(
                bone.name_hash,
                rotation=((0, IDENTITY_QUAT),),
                translation=((0, (0.0, 0.0, 0.0)),) if has_trans else (),
            )
            skeletal.append(_rebuild(tpl_extra, series))

        return replace(
            template,
            duration=last_frame / FPS,
            tracks=tuple(skeletal + root),
            skeletal_bone_count=len(skeletal),
            root_bone_count=len(root),
            key_bytes=0,
            passthrough=replace(template.passthrough, trailing=b""),
        )

    # No usable vanilla template: emit a compact clip with only moving skeletal tracks + Bip01 root.
    bip01_bone = next((b for b in bones if b.name.lower() == "bip01"), None)
    pelvis_bone = next((b for b in bones if b.name.lower() == "bip01 pelvis"), None)
    keep_hashes = set()
    if pelvis_bone is not None:
        keep_hashes.add(pelvis_bone.name_hash)

    skeletal = []
    root = []
    for bone in bones:
        is_root = bip01_bone is not None and bone.name_hash == bip01_bone.name_hash
        series = [frame_deltas[f].get(bone.index, Transform()) for f in range(last_frame + 1)]
        moving = _has_series_motion(series)
        if not is_root and not moving and bone.name_hash not in keep_hashes:
            continue
        if is_root:
            tpl_root = BoneTrack(
                bone.name_hash,
                rotation=((0, IDENTITY_QUAT),),
                translation=((0, (0.0, 0.0, 0.0)),),
                root_motion=True,
                wide_translation=True,
            )
            root.append(_rebuild(tpl_root, series) if moving else tpl_root)
        else:
            has_trans = any(sum(abs(c) for c in t.translation) > 1e-5 for t in series)
            tpl_skel = BoneTrack(
                bone.name_hash,
                rotation=((0, IDENTITY_QUAT),),
                translation=((0, (0.0, 0.0, 0.0)),) if has_trans else (),
            )
            skeletal.append(_rebuild(tpl_skel, series) if moving else tpl_skel)

    skeleton_path = str(getattr(skeleton, "path", "") or "")
    unit_scale = _derive_unit_scale(skeleton)
    flags = (FLAG_UNIT_SCALE if unit_scale else 0) | (FLAG_SKELETON_PATH if skeleton_path else 0)
    return MotionClip(
        version=PAA_VERSION,
        flags=flags,
        tag="",
        unit_scale=unit_scale,
        skeleton_path=skeleton_path,
        duration=last_frame / FPS,
        key_bytes=0,
        skeletal_bone_count=len(skeletal),
        root_bone_count=len(root),
        tracks=tuple(skeletal + root),
    )


def retarget_bvh_to_clip(
    bvh: BvhMotion,
    skeleton,
    template: Optional[MotionClip] = None,
    *,
    custom_mapping: Optional[Mapping[str, str]] = None,
    should_stop=None,
) -> RetargetReport:
    """Retarget a parsed `BvhMotion` onto Crimson Desert's `skeleton` at 30 Hz."""

    def check() -> None:
        if should_stop is not None and should_stop():
            raise RetargetError("Mocap retarget cancelled.")

    bones = list(getattr(skeleton, "bones", ()) or ())
    if not bones:
        raise RetargetError("No skeleton loaded to retarget onto.")

    src_names = [j.name for j in bvh.joints]
    mapping_res = detect_rig_mapping(src_names, skeleton, custom_mapping=custom_mapping)
    if not mapping_res.mapping:
        raise RetargetError("Could not match any BVH joint to this character skeleton.")

    bind_world = _bind_world(skeleton)
    target_by_name = {bone.name: bone for bone in bones}
    target_canonical_pos = _canonical_rest_positions_for_target(skeleton, bind_world)

    src_rest_pos, src_rest_rot = bvh.rest_world_transforms()
    target_to_canonical = {v: k for k, v in mapping_res.canonical_to_target.items()}
    src_canonical_pos: Dict[str, Vec3] = {}
    for s_name, t_name in mapping_res.mapping.items():
        s_idx = bvh.joint_index(s_name)
        canon = target_to_canonical.get(t_name)
        if s_idx is not None and canon is not None:
            src_canonical_pos[canon] = src_rest_pos[s_idx]

    q_align = _compute_world_alignment(src_canonical_pos, target_canonical_pos)
    q_align_inv = _quat_conj(q_align)
    scale_ratio = _hip_height(target_canonical_pos) / _hip_height(src_canonical_pos)

    src_hips_name = next((s for s, t in mapping_res.mapping.items() if target_to_canonical.get(t) == "hips"), src_names[0])
    src_hips_idx = bvh.joint_index(src_hips_name) or 0
    tgt_hips_bone = target_by_name.get(mapping_res.mapping[src_hips_name])
    tgt_hips_idx = tgt_hips_bone.index if tgt_hips_bone is not None else None
    tgt_hips_rest = tuple(bind_world[tgt_hips_idx][12:15]) if tgt_hips_idx is not None else (0.0, 0.95, 0.0)
    src_hips_rest = src_rest_pos[src_hips_idx]

    pair_indices: List[Tuple[int, int]] = []
    for s_name, t_name in mapping_res.mapping.items():
        s_idx = bvh.joint_index(s_name)
        t_bone = target_by_name.get(t_name)
        if s_idx is not None and t_bone is not None:
            pair_indices.append((s_idx, t_bone.index))

    target_rest_rot = [transform_of(bind_world[i]).rotation for i in range(len(bones))]
    last_frame = max(1, int(round(bvh.duration * FPS)))
    tpl = template if template is not None else blank_clip(skeleton, length=last_frame / FPS)

    frame_deltas: List[Dict[int, Transform]] = []
    for out_f in range(last_frame + 1):
        if out_f % 12 == 0:
            check()
        src_f = (out_f / FPS) / max(bvh.frame_time, 1e-6)
        s_pos, s_rot = bvh.evaluate_world_transforms(src_f)
        target_world_rot: Dict[int, Quat] = {}
        for s_idx, t_idx in pair_indices:
            # Delta world rotation in aligned world frame * target bind world rotation.
            delta_src = quat_multiply(s_rot[s_idx], _quat_conj(src_rest_rot[s_idx]))
            delta_aligned = quat_multiply(q_align, quat_multiply(delta_src, q_align_inv))
            target_world_rot[t_idx] = quat_normalize(quat_multiply(delta_aligned, target_rest_rot[t_idx]))

        hips_disp = _v_sub(s_pos[src_hips_idx], src_hips_rest)
        hips_aligned = quat_rotate(q_align, hips_disp)
        hips_world_pos: Vec3 = (
            tgt_hips_rest[0] + hips_aligned[0] * scale_ratio,
            tgt_hips_rest[1] + hips_aligned[1] * scale_ratio,
            tgt_hips_rest[2] + hips_aligned[2] * scale_ratio,
        )
        frame_deltas.append(
            _root_delta_for_world_target(
                bones, bind_world, target_world_rot, tgt_hips_idx, hips_world_pos, tgt_hips_rest, tpl
            )
        )

    clip = _bake_retarged_clip(skeleton, template, frame_deltas, last_frame)
    matched = tuple(sorted(set(mapping_res.mapping.values())))
    return RetargetReport(
        clip=clip,
        preset=mapping_res.preset,
        matched=matched,
        unmatched=mapping_res.unmatched_sources,
        seconds=clip.duration,
        animation="",
    )


def retarget_gltf_to_clip(
    path,
    skeleton,
    template: Optional[MotionClip] = None,
    *,
    animation: int = 0,
    custom_mapping: Optional[Mapping[str, str]] = None,
    should_stop=None,
) -> RetargetReport:
    """Import a `.glb`/`.gltf` clip, retargeting Mixamo/SMPL/custom hierarchies onto `skeleton`."""

    from pathlib import Path
    from .gltf_import import GltfImportError, _accessor, _bone_for, _load, _sample, import_animation

    def check() -> None:
        if should_stop is not None and should_stop():
            raise RetargetError("Mocap retarget cancelled.")

    bones = list(getattr(skeleton, "bones", ()) or ())
    if not bones:
        raise RetargetError("No skeleton loaded to retarget onto.")

    document, blob = _load(Path(path))
    animations = document.get("animations") or []
    if not animations:
        raise GltfImportError("The file has no animation in it")
    if not 0 <= animation < len(animations):
        raise GltfImportError(f"The file has {len(animations)} animation(s)")
    chosen = animations[animation]
    nodes = document.get("nodes") or []

    # Check whether this file already uses exact Bip01 names without custom mapping overrides.
    by_exact = {bone.name: bone for bone in bones}
    anim_node_indices = sorted({
        ch.get("target", {}).get("node")
        for ch in chosen.get("channels", [])
        if ch.get("target", {}).get("node") is not None
    })
    anim_names = [
        str(nodes[i].get("name", f"node {i}")) if i < len(nodes) else f"node {i}"
        for i in anim_node_indices
    ]
    exact_hits = sum(1 for name in anim_names if _bone_for(name, by_exact) is not None)
    if custom_mapping is None and exact_hits >= max(3, len(anim_names) // 2):
        tpl = template if template is not None else blank_clip(skeleton, length=1.0)
        direct = import_animation(path, skeleton, tpl, animation=animation, should_stop=should_stop)
        return RetargetReport(
            clip=direct.clip,
            preset="bip01",
            matched=direct.matched,
            unmatched=direct.unmatched,
            seconds=direct.seconds,
            animation=direct.animation,
        )

    mapping_res = detect_rig_mapping(anim_names, skeleton, custom_mapping=custom_mapping)
    if not mapping_res.mapping:
        raise GltfImportError(
            "No animated node in the file matches a bone of this character."
        )

    # Reconstruct node parent pointers & rest local TRS.
    parents = [-1] * len(nodes)
    for p_idx, node in enumerate(nodes):
        for child_idx in node.get("children", ()):
            if 0 <= child_idx < len(nodes):
                parents[child_idx] = p_idx

    rest_locals: List[Transform] = []
    for node in nodes:
        if "matrix" in node and len(node["matrix"]) == 16:
            mat = tuple(float(v) for v in node["matrix"])
            # Column-major glTF matrix -> row-major transform_of input.
            row_major = (
                mat[0], mat[4], mat[8], mat[12],
                mat[1], mat[5], mat[9], mat[13],
                mat[2], mat[6], mat[10], mat[14],
                mat[3], mat[7], mat[11], mat[15],
            )
            tr = transform_of(row_major)  # type: ignore[arg-type]
        else:
            t = tuple(float(v) for v in node.get("translation", (0.0, 0.0, 0.0))[:3])
            r = quat_normalize(tuple(float(v) for v in node.get("rotation", (0.0, 0.0, 0.0, 1.0))[:4]))  # type: ignore[arg-type]
            s = tuple(float(v) for v in node.get("scale", (1.0, 1.0, 1.0))[:3])
            tr = Transform(translation=t, rotation=r, scale=s)  # type: ignore[arg-type]
        rest_locals.append(tr)

    channels: Dict[int, Dict[str, Tuple[List[float], List[Tuple[float, ...]], bool]]] = {}
    end = 0.0
    for channel in chosen.get("channels", []):
        target = channel.get("target", {})
        node, path_name = target.get("node"), target.get("path")
        if node is None or path_name not in {"translation", "rotation", "scale"}:
            continue
        sampler = chosen["samplers"][channel["sampler"]]
        times = [row[0] for row in _accessor(document, blob, sampler["input"])]
        values = _accessor(document, blob, sampler["output"])
        interp = sampler.get("interpolation", "LINEAR")
        if interp == "CUBICSPLINE":
            values = values[1::3]
        if not times or len(values) != len(times):
            continue
        channels.setdefault(node, {})[path_name] = (times, values, interp == "STEP")
        end = max(end, times[-1])

    def eval_world(at: Optional[float]) -> Tuple[List[Vec3], List[Quat]]:
        pos: List[Vec3] = [(0.0, 0.0, 0.0)] * len(nodes)
        rot: List[Quat] = [IDENTITY_QUAT] * len(nodes)
        computed = [False] * len(nodes)

        def solve(n: int) -> None:
            if computed[n]:
                return
            p = parents[n]
            if 0 <= p < len(nodes):
                solve(p)
            base = rest_locals[n]
            tr = base
            if at is not None and n in channels:
                ch = channels[n]
                t_val = _sample(ch["translation"][0], ch["translation"][1], at, False, ch["translation"][2]) if "translation" in ch else base.translation
                r_val = _sample(ch["rotation"][0], ch["rotation"][1], at, True, ch["rotation"][2]) if "rotation" in ch else base.rotation
                s_val = _sample(ch["scale"][0], ch["scale"][1], at, False, ch["scale"][2]) if "scale" in ch else base.scale
                tr = Transform(translation=t_val[:3], rotation=quat_normalize(r_val[:4]), scale=s_val[:3])  # type: ignore[arg-type]
            if 0 <= p < len(nodes):
                offset = quat_rotate(rot[p], tr.translation)
                pos[n] = (pos[p][0] + offset[0], pos[p][1] + offset[1], pos[p][2] + offset[2])
                rot[n] = quat_normalize(quat_multiply(rot[p], tr.rotation))
            else:
                pos[n] = tr.translation
                rot[n] = tr.rotation
            computed[n] = True

        for n in range(len(nodes)):
            solve(n)
        return pos, rot

    src_rest_pos, src_rest_rot = eval_world(None)
    node_by_name = {
        str(nodes[i].get("name", f"node {i}")): i
        for i in anim_node_indices
        if i < len(nodes)
    }

    bind_world = _bind_world(skeleton)
    target_by_name = {bone.name: bone for bone in bones}
    target_canonical_pos = _canonical_rest_positions_for_target(skeleton, bind_world)
    target_to_canonical = {v: k for k, v in mapping_res.canonical_to_target.items()}

    src_canonical_pos: Dict[str, Vec3] = {}
    for s_name, t_name in mapping_res.mapping.items():
        n_idx = node_by_name.get(s_name)
        canon = target_to_canonical.get(t_name)
        if n_idx is not None and canon is not None:
            src_canonical_pos[canon] = src_rest_pos[n_idx]

    q_align = _compute_world_alignment(src_canonical_pos, target_canonical_pos)
    q_align_inv = _quat_conj(q_align)
    scale_ratio = _hip_height(target_canonical_pos) / _hip_height(src_canonical_pos)

    src_hips_name = next((s for s, t in mapping_res.mapping.items() if target_to_canonical.get(t) == "hips"), anim_names[0])
    src_hips_idx = node_by_name.get(src_hips_name, 0)
    tgt_hips_bone = target_by_name.get(mapping_res.mapping[src_hips_name])
    tgt_hips_idx = tgt_hips_bone.index if tgt_hips_bone is not None else None
    tgt_hips_rest = tuple(bind_world[tgt_hips_idx][12:15]) if tgt_hips_idx is not None else (0.0, 0.95, 0.0)
    src_hips_rest = src_rest_pos[src_hips_idx]

    pairs: List[Tuple[int, int]] = []
    for s_name, t_name in mapping_res.mapping.items():
        n_idx = node_by_name.get(s_name)
        t_bone = target_by_name.get(t_name)
        if n_idx is not None and t_bone is not None:
            pairs.append((n_idx, t_bone.index))

    target_rest_rot = [transform_of(bind_world[i]).rotation for i in range(len(bones))]
    last_frame = max(1, int(round(end * FPS)))
    tpl = template if template is not None else blank_clip(skeleton, length=last_frame / FPS)

    frame_deltas: List[Dict[int, Transform]] = []
    for f in range(last_frame + 1):
        if f % 12 == 0:
            check()
        s_pos, s_rot = eval_world(f / FPS)
        target_world_rot: Dict[int, Quat] = {}
        for n_idx, t_idx in pairs:
            delta_src = quat_multiply(s_rot[n_idx], _quat_conj(src_rest_rot[n_idx]))
            delta_aligned = quat_multiply(q_align, quat_multiply(delta_src, q_align_inv))
            target_world_rot[t_idx] = quat_normalize(quat_multiply(delta_aligned, target_rest_rot[t_idx]))
        hips_disp = _v_sub(s_pos[src_hips_idx], src_hips_rest)
        hips_aligned = quat_rotate(q_align, hips_disp)
        hips_world_pos: Vec3 = (
            tgt_hips_rest[0] + hips_aligned[0] * scale_ratio,
            tgt_hips_rest[1] + hips_aligned[1] * scale_ratio,
            tgt_hips_rest[2] + hips_aligned[2] * scale_ratio,
        )
        frame_deltas.append(
            _root_delta_for_world_target(
                bones, bind_world, target_world_rot, tgt_hips_idx, hips_world_pos, tgt_hips_rest, tpl
            )
        )

    clip = _bake_retarged_clip(skeleton, template, frame_deltas, last_frame)
    matched = tuple(sorted(set(mapping_res.mapping.values())))
    return RetargetReport(
        clip=clip,
        preset=mapping_res.preset,
        matched=matched,
        unmatched=mapping_res.unmatched_sources,
        seconds=clip.duration,
        animation=str(chosen.get("name", "")),
    )


_SEGMENT_CHILD: Tuple[Tuple[str, str], ...] = (
    ("spine", "spine1"),
    ("spine1", "spine2"),
    ("spine2", "neck"),
    ("neck", "head"),
    ("left_shoulder", "left_upper_arm"),
    ("left_upper_arm", "left_forearm"),
    ("left_forearm", "left_hand"),
    ("right_shoulder", "right_upper_arm"),
    ("right_upper_arm", "right_forearm"),
    ("right_forearm", "right_hand"),
    ("left_thigh", "left_shin"),
    ("left_shin", "left_foot"),
    ("left_foot", "left_toe"),
    ("right_thigh", "right_shin"),
    ("right_shin", "right_foot"),
    ("right_foot", "right_toe"),
)


def _triad_quat(primary: Vec3, secondary: Vec3) -> Quat:
    """Right-handed orthonormal basis quaternion whose columns are `(e1, e2, e1 x e2)`."""

    e1 = _v_norm(primary)
    d = _v_dot(secondary, e1)
    perp = _v_sub(secondary, (e1[0] * d, e1[1] * d, e1[2] * d))
    if math.sqrt(_v_dot(perp, perp)) < 1e-5:
        perp = _v_cross(e1, (0.0, 0.0, 1.0) if abs(e1[2]) < 0.8 else (1.0, 0.0, 0.0))
    e2 = _v_norm(perp)
    e3 = _v_norm(_v_cross(e1, e2))
    m00, m01, m02 = e1[0], e2[0], e3[0]
    m10, m11, m12 = e1[1], e2[1], e3[1]
    m20, m21, m22 = e1[2], e2[2], e3[2]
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


def _frame_rotation(bind_a: Vec3, bind_b: Vec3, obs_a: Vec3, obs_b: Vec3) -> Quat:
    """Proper rotation mapping orthonormal triad `(bind_a, bind_b)` onto `(obs_a, obs_b)`."""

    return quat_normalize(quat_multiply(_triad_quat(obs_a, obs_b), _quat_conj(_triad_quat(bind_a, bind_b))))


def _clamp_relative_rot(ref: Quat, target: Quat, max_deg: float) -> Quat:
    """Keep `target` within `max_deg` of `ref` along shortest geodesic."""

    dot = max(-1.0, min(1.0, abs(ref[0] * target[0] + ref[1] * target[1] + ref[2] * target[2] + ref[3] * target[3])))
    deg = math.degrees(2.0 * math.acos(dot))
    if deg <= max_deg or deg <= 1e-4:
        return target
    return quat_slerp(ref, target, max_deg / deg)


class _OneEuro1D:
    """Adaptive low-pass filter suppressing monocular mocap jitter while keeping fast swings responsive."""

    def __init__(self, min_cutoff: float = 1.8, beta: float = 0.04, d_cutoff: float = 1.0) -> None:
        self._min_cutoff = float(min_cutoff)
        self._beta = float(beta)
        self._d_cutoff = float(d_cutoff)
        self._x_prev: Optional[float] = None
        self._dx_prev: float = 0.0

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * max(cutoff, 1e-4))
        return 1.0 / (1.0 + tau / max(dt, 1e-4))

    def reset(self) -> None:
        self._x_prev = None
        self._dx_prev = 0.0

    def filter(self, value: float, dt: float) -> float:
        if self._x_prev is None:
            self._x_prev = value
            self._dx_prev = 0.0
            return value
        dx = (value - self._x_prev) / max(dt, 1e-4)
        a_d = self._alpha(self._d_cutoff, dt)
        edx = a_d * dx + (1.0 - a_d) * self._dx_prev
        cutoff = self._min_cutoff + self._beta * abs(edx)
        a_x = self._alpha(cutoff, dt)
        out = a_x * value + (1.0 - a_x) * self._x_prev
        self._x_prev = out
        self._dx_prev = edx
        return out


def _filter_landmark_series(
    series: List[Tuple[Dict[str, Vec3], Dict[str, float]]],
    dt: float,
    confidence_threshold: float,
) -> None:
    """Filter resampled 30 Hz landmark streams in place using One-Euro smoothing per coordinate."""

    if len(series) < 4:
        return
    filters: Dict[str, Tuple[_OneEuro1D, _OneEuro1D, _OneEuro1D]] = {}
    missing_run: Dict[str, int] = {}
    keys = {k for pts, _c in series for k in pts}
    for k in keys:
        filters[k] = (_OneEuro1D(), _OneEuro1D(), _OneEuro1D())
        missing_run[k] = 0
    for pts, confs in series:
        for k in keys:
            if k in pts and confs.get(k, 1.0) >= confidence_threshold:
                if missing_run[k] > 5:
                    for f in filters[k]:
                        f.reset()
                missing_run[k] = 0
                x, y, z = pts[k]
                fx, fy, fz = filters[k]
                pts[k] = (fx.filter(x, dt), fy.filter(y, dt), fz.filter(z, dt))
            else:
                missing_run[k] += 1


class _LandmarkFrameSolver:
    """Shared per-frame humanoid retargeting state (torso, ears+nose head, Aim+Pole limbs)."""

    def __init__(self, skeleton, confidence_threshold: float = 0.40) -> None:
        self.bones = list(skeleton.bones)
        self.binds = [bind_transform(b) for b in self.bones]
        self.parents = [b.parent_index for b in self.bones]
        self.bind_world = _bind_world(skeleton)
        self.bind_world_rot = [transform_of(m).rotation for m in self.bind_world]
        self.target_by_can = _resolve_target_canonical_bones(skeleton)
        self.target_pos = _canonical_rest_positions_for_target(skeleton, self.bind_world)
        self.target_rest_rot = {can: self.bind_world_rot[b.index] for can, b in self.target_by_can.items()}
        self.tgt_left, self.tgt_up, self.tgt_fwd = character_axes(skeleton)
        self.neg_fwd: Vec3 = (-self.tgt_fwd[0], -self.tgt_fwd[1], -self.tgt_fwd[2])
        self.tgt_hips_idx: Optional[int] = self.target_by_can["hips"].index if "hips" in self.target_by_can else None  # type: ignore[attr-defined]
        self.tgt_hips_rest: Vec3 = self.target_pos.get("hips", (0.0, 0.95, 0.0))
        self.confidence_threshold = float(confidence_threshold)

        def _bind_dir(a: str, b: str) -> Vec3:
            return _v_norm(_v_sub(self.target_pos[b], self.target_pos[a]))

        self.arm_chains = (
            ("left_upper_arm", "left_forearm", "left_hand", self.tgt_fwd),
            ("right_upper_arm", "right_forearm", "right_hand", self.tgt_fwd),
        )
        self.leg_chains = (
            ("left_thigh", "left_shin", "left_foot", self.neg_fwd),
            ("right_thigh", "right_shin", "right_foot", self.neg_fwd),
        )
        self.limb_bind: Dict[str, Tuple[Vec3, Vec3, Vec3]] = {}
        for u_k, l_k, e_k, default_pole in self.arm_chains + self.leg_chains:
            if all(k in self.target_pos for k in (u_k, l_k, e_k)):
                bu = _bind_dir(u_k, l_k)
                bl = _bind_dir(l_k, e_k)
                d_b = _v_dot(bl, bu)
                bl_perp = _v_sub(bl, (bu[0] * d_b, bu[1] * d_b, bu[2] * d_b))
                b_sec = _v_norm(bl_perp) if math.sqrt(_v_dot(bl_perp, bl_perp)) > 0.12 else default_pole
                self.limb_bind[u_k] = (bu, bl, b_sec)

        self.bind_neck_head = (
            _bind_dir("neck", "head")
            if ("neck" in self.target_pos and "head" in self.target_pos)
            else self.tgt_up
        )
        self.bind_foot_toe = {
            side: _bind_dir(f"{side}_foot", f"{side}_toe")
            for side in ("left", "right")
            if f"{side}_foot" in self.target_pos and f"{side}_toe" in self.target_pos
        }
        self.hand_bind_dir = {
            side: _bind_dir(f"{side}_forearm", f"{side}_hand")
            for side in ("left", "right")
            if f"{side}_forearm" in self.target_pos and f"{side}_hand" in self.target_pos
        }
        self.reset_state()

    def reset_state(self) -> None:
        self.last_valid_rot: Dict[str, Quat] = dict(self.target_rest_rot)
        self.last_limb_sec: Dict[str, Vec3] = {u_k: vals[2] for u_k, vals in self.limb_bind.items()}
        self.prev_hips_delta: Quat = IDENTITY_QUAT
        self.prev_chest_delta: Quat = IDENTITY_QUAT
        self.matched_names: set[str] = (
            {self.target_by_can["hips"].name}  # type: ignore[attr-defined]
            if "hips" in self.target_by_can
            else set()
        )

    def src_to_target(self, v: Vec3, yaw_rot: Quat = IDENTITY_QUAT) -> Vec3:
        fwd = -v[2]
        out: Vec3 = (
            v[0] * self.tgt_left[0] + v[1] * self.tgt_up[0] + fwd * self.tgt_fwd[0],
            v[0] * self.tgt_left[1] + v[1] * self.tgt_up[1] + fwd * self.tgt_fwd[1],
            v[0] * self.tgt_left[2] + v[1] * self.tgt_up[2] + fwd * self.tgt_fwd[2],
        )
        return quat_rotate(yaw_rot, out) if yaw_rot != IDENTITY_QUAT else out

    @staticmethod
    def _keep_hemi(q: Quat, prev: Quat) -> Quat:
        if (q[0] * prev[0] + q[1] * prev[1] + q[2] * prev[2] + q[3] * prev[3]) < 0.0:
            return (-q[0], -q[1], -q[2], -q[3])
        return q

    def _solve_two_bone_limb(
        self,
        pts: Mapping[str, Vec3],
        confs: Mapping[str, float],
        u_k: str,
        l_k: str,
        e_k: str,
        parent_delta: Quat,
        thresh: float,
        target_world_rot: Dict[int, Quat],
    ) -> None:
        if u_k not in self.limb_bind or u_k not in self.target_by_can or l_k not in self.target_by_can:
            return
        u_idx = self.target_by_can[u_k].index  # type: ignore[attr-defined]
        l_idx = self.target_by_can[l_k].index  # type: ignore[attr-defined]
        bu, bl, b_sec = self.limb_bind[u_k]
        u_ok = (u_k in pts and l_k in pts and confs.get(u_k, 1.0) >= thresh and confs.get(l_k, 1.0) >= thresh)
        e_ok = (u_ok and e_k in pts and confs.get(e_k, 1.0) >= thresh)
        if u_ok:
            seg_u = _v_sub(pts[l_k], pts[u_k])
            if math.sqrt(_v_dot(seg_u, seg_u)) > 1e-4:
                obs_u = _v_norm(seg_u)
                fb_sec = quat_rotate(parent_delta, b_sec)
                cur_sec = self.last_limb_sec.get(u_k, fb_sec)
                if e_ok:
                    seg_l = _v_sub(pts[e_k], pts[l_k])
                    if math.sqrt(_v_dot(seg_l, seg_l)) > 1e-4:
                        obs_l = _v_norm(seg_l)
                        d_o = _v_dot(obs_l, obs_u)
                        perp = _v_sub(obs_l, (obs_u[0] * d_o, obs_u[1] * d_o, obs_u[2] * d_o))
                        bend = math.sqrt(_v_dot(perp, perp))
                        if bend > 0.15:
                            p_norm = _v_norm(perp)
                            if bend >= 0.30:
                                cur_sec = p_norm
                            else:
                                w = (bend - 0.15) / 0.15
                                cur_sec = _v_norm((
                                    cur_sec[0] * (1.0 - w) + p_norm[0] * w,
                                    cur_sec[1] * (1.0 - w) + p_norm[1] * w,
                                    cur_sec[2] * (1.0 - w) + p_norm[2] * w,
                                ))
                        else:
                            cur_sec = fb_sec
                    else:
                        e_ok = False
                else:
                    cur_sec = fb_sec
                self.last_limb_sec[u_k] = cur_sec
                delta_u = _frame_rotation(bu, b_sec, obs_u, cur_sec)
                self.last_valid_rot[u_k] = self._keep_hemi(
                    quat_normalize(quat_multiply(delta_u, self.target_rest_rot[u_k])),
                    self.last_valid_rot[u_k],
                )
                self.matched_names.add(self.target_by_can[u_k].name)  # type: ignore[attr-defined]
                if e_ok:
                    fold = _quat_from_vectors(quat_rotate(delta_u, bl), obs_l)
                    delta_l = quat_normalize(quat_multiply(fold, delta_u))
                else:
                    delta_l = delta_u
                self.last_valid_rot[l_k] = self._keep_hemi(
                    quat_normalize(quat_multiply(delta_l, self.target_rest_rot[l_k])),
                    self.last_valid_rot[l_k],
                )
                self.matched_names.add(self.target_by_can[l_k].name)  # type: ignore[attr-defined]
        target_world_rot[u_idx] = self.last_valid_rot[u_k]
        target_world_rot[l_idx] = self.last_valid_rot[l_k]

    def step(
        self,
        pts: Mapping[str, Vec3],
        confs: Mapping[str, float],
        *,
        legs_tracked: bool,
        leg_conf_thresh: float,
    ) -> Tuple[Dict[int, Quat], Quat]:
        """Solve target world rotations for one frame and return `(target_world_rot, delta_chest)`."""

        target_world_rot: Dict[int, Quat] = {}
        thresh = self.confidence_threshold

        # 1. Chest orientation from shoulders + spine vertical.
        shld_ok = all(k in pts and confs.get(k, 1.0) >= thresh for k in ("left_upper_arm", "right_upper_arm"))
        hips_spine_ok = all(k in pts and confs.get(k, 1.0) >= thresh for k in ("hips", "spine2"))
        obs_torso_up = self.tgt_up
        if hips_spine_ok:
            cand_up = _v_sub(pts["spine2"], pts["hips"])
            if math.sqrt(_v_dot(cand_up, cand_up)) > 0.08 and _v_dot(_v_norm(cand_up), self.tgt_up) > 0.05:
                obs_torso_up = _v_norm(cand_up)
        if shld_ok:
            obs_shld_left = _v_sub(pts["left_upper_arm"], pts["right_upper_arm"])
            if math.sqrt(_v_dot(obs_shld_left, obs_shld_left)) > 0.08:
                delta_chest = _frame_rotation(self.tgt_up, self.tgt_left, obs_torso_up, obs_shld_left)
                self.prev_chest_delta = self._keep_hemi(delta_chest, self.prev_chest_delta)
        delta_chest = self.prev_chest_delta

        # 2. Pelvis orientation.
        if legs_tracked and all(
            k in pts and confs.get(k, 1.0) >= leg_conf_thresh for k in ("left_thigh", "right_thigh", "hips")
        ):
            obs_hip_left = _v_sub(pts["left_thigh"], pts["right_thigh"])
            if math.sqrt(_v_dot(obs_hip_left, obs_hip_left)) > 0.05:
                delta_hips = _frame_rotation(self.tgt_up, self.tgt_left, obs_torso_up, obs_hip_left)
                self.prev_hips_delta = self._keep_hemi(delta_hips, self.prev_hips_delta)
        else:
            self.prev_hips_delta = self._keep_hemi(quat_slerp(IDENTITY_QUAT, delta_chest, 0.25), self.prev_hips_delta)
        delta_hips = self.prev_hips_delta

        # 3. Spine chain & clavicles.
        for can_name, weight in (("hips", 0.0), ("spine", 0.35), ("spine1", 0.70), ("spine2", 1.0)):
            if can_name not in self.target_by_can:
                continue
            d_seg = delta_hips if weight <= 0.0 else (delta_chest if weight >= 1.0 else quat_slerp(delta_hips, delta_chest, weight))
            rot_w = self._keep_hemi(
                quat_normalize(quat_multiply(d_seg, self.target_rest_rot[can_name])),
                self.last_valid_rot[can_name],
            )
            self.last_valid_rot[can_name] = rot_w
            target_world_rot[self.target_by_can[can_name].index] = rot_w  # type: ignore[attr-defined]
            self.matched_names.add(self.target_by_can[can_name].name)  # type: ignore[attr-defined]

        for clav_k in ("left_shoulder", "right_shoulder"):
            if clav_k in self.target_by_can:
                rot_w = self._keep_hemi(
                    quat_normalize(quat_multiply(delta_chest, self.target_rest_rot[clav_k])),
                    self.last_valid_rot[clav_k],
                )
                self.last_valid_rot[clav_k] = rot_w
                target_world_rot[self.target_by_can[clav_k].index] = rot_w  # type: ignore[attr-defined]

        # 4. Head & neck orientation.
        if "head" in self.target_by_can:
            if all(k in pts and confs.get(k, 1.0) >= thresh for k in ("left_ear", "right_ear", "nose")):
                ear_mid = (
                    (pts["left_ear"][0] + pts["right_ear"][0]) * 0.5,
                    (pts["left_ear"][1] + pts["right_ear"][1]) * 0.5,
                    (pts["left_ear"][2] + pts["right_ear"][2]) * 0.5,
                )
                head_left = _v_sub(pts["left_ear"], pts["right_ear"])
                head_fwd = _v_sub(pts["nose"], ear_mid)
                if math.sqrt(_v_dot(head_left, head_left)) > 0.04 and math.sqrt(_v_dot(head_fwd, head_fwd)) > 0.03:
                    delta_head = _clamp_relative_rot(
                        delta_chest, _frame_rotation(self.tgt_left, self.tgt_fwd, head_left, head_fwd), 75.0
                    )
                    self.last_valid_rot["head"] = self._keep_hemi(
                        quat_normalize(quat_multiply(delta_head, self.target_rest_rot["head"])),
                        self.last_valid_rot["head"],
                    )
                    self.matched_names.add(self.target_by_can["head"].name)  # type: ignore[attr-defined]
                    if "neck" in self.target_by_can:
                        delta_neck = quat_slerp(delta_chest, delta_head, 0.45)
                        self.last_valid_rot["neck"] = self._keep_hemi(
                            quat_normalize(quat_multiply(delta_neck, self.target_rest_rot["neck"])),
                            self.last_valid_rot["neck"],
                        )
                        self.matched_names.add(self.target_by_can["neck"].name)  # type: ignore[attr-defined]
            elif all(k in pts and confs.get(k, 1.0) >= thresh for k in ("neck", "head")) and "neck" in self.target_by_can:
                obs_nh = _v_sub(pts["head"], pts["neck"])
                if math.sqrt(_v_dot(obs_nh, obs_nh)) > 0.03:
                    swing = _quat_from_vectors(self.bind_neck_head, obs_nh)
                    delta_nh = _clamp_relative_rot(delta_chest, swing, 65.0)
                    self.last_valid_rot["neck"] = self._keep_hemi(
                        quat_normalize(quat_multiply(delta_nh, self.target_rest_rot["neck"])),
                        self.last_valid_rot["neck"],
                    )
                    self.last_valid_rot["head"] = self._keep_hemi(
                        quat_normalize(quat_multiply(delta_nh, self.target_rest_rot["head"])),
                        self.last_valid_rot["head"],
                    )
                    self.matched_names.add(self.target_by_can["neck"].name)  # type: ignore[attr-defined]
                    self.matched_names.add(self.target_by_can["head"].name)  # type: ignore[attr-defined]
            if "neck" in self.target_by_can:
                target_world_rot[self.target_by_can["neck"].index] = self.last_valid_rot["neck"]  # type: ignore[attr-defined]
            target_world_rot[self.target_by_can["head"].index] = self.last_valid_rot["head"]  # type: ignore[attr-defined]

        # 5. Aim+Pole two-bone arms & legs.
        for u_k, l_k, e_k, _pole in self.arm_chains:
            self._solve_two_bone_limb(pts, confs, u_k, l_k, e_k, delta_chest, thresh, target_world_rot)

        if legs_tracked:
            for u_k, l_k, e_k, _pole in self.leg_chains:
                self._solve_two_bone_limb(pts, confs, u_k, l_k, e_k, delta_hips, leg_conf_thresh, target_world_rot)
            for side in ("left", "right"):
                f_k, t_k = f"{side}_foot", f"{side}_toe"
                if f_k in self.target_by_can and side in self.bind_foot_toe:
                    if f_k in pts and t_k in pts and min(confs.get(f_k, 1.0), confs.get(t_k, 1.0)) >= leg_conf_thresh:
                        obs_ft = _v_sub(pts[t_k], pts[f_k])
                        if math.sqrt(_v_dot(obs_ft, obs_ft)) > 0.03:
                            swing = _quat_from_vectors(self.bind_foot_toe[side], obs_ft)
                            self.last_valid_rot[f_k] = self._keep_hemi(
                                quat_normalize(quat_multiply(swing, self.target_rest_rot[f_k])),
                                self.last_valid_rot[f_k],
                            )
                            self.matched_names.add(self.target_by_can[f_k].name)  # type: ignore[attr-defined]
                    target_world_rot[self.target_by_can[f_k].index] = self.last_valid_rot[f_k]  # type: ignore[attr-defined]
        else:
            for leg_k in ("left_thigh", "left_shin", "left_foot", "left_toe", "right_thigh", "right_shin", "right_foot", "right_toe"):
                if leg_k in self.target_by_can:
                    target_world_rot[self.target_by_can[leg_k].index] = self.target_rest_rot[leg_k]  # type: ignore[attr-defined]

        # 6. Hand orientation when index/pinky landmarks are available.
        for side in ("left", "right"):
            hand_can = f"{side}_hand"
            idx_can = f"{side}_index1"
            pnk_can = f"{side}_pinky1"
            if hand_can in self.target_by_can and all(k in pts and confs.get(k, 1.0) >= thresh for k in (hand_can, idx_can)):
                hand_dir = _v_sub(pts[idx_can], pts[hand_can])
                if pnk_can in pts and confs.get(pnk_can, 1.0) >= thresh and side in self.hand_bind_dir:
                    swing = _quat_from_vectors(self.hand_bind_dir[side], hand_dir)
                    self.last_valid_rot[hand_can] = self._keep_hemi(
                        quat_normalize(quat_multiply(swing, self.target_rest_rot[hand_can])),
                        self.last_valid_rot[hand_can],
                    )
                target_world_rot[self.target_by_can[hand_can].index] = self.last_valid_rot[hand_can]  # type: ignore[attr-defined]
                self.matched_names.add(self.target_by_can[hand_can].name)  # type: ignore[attr-defined]

        return target_world_rot, delta_chest


class LiveLandmarkRetargeter:
    """Real-time single-frame 3D pose solver driving a humanoid `Bip01` skeleton at 30 Hz."""

    def __init__(
        self,
        skeleton,
        *,
        base_clip: Optional[MotionClip] = None,
        base_frame: float = 0.0,
        confidence_threshold: float = 0.40,
    ) -> None:
        ok, reason = is_humanoid_skeleton(skeleton)
        if not ok:
            raise RetargetError(reason)
        self._skeleton = skeleton
        self._solver = _LandmarkFrameSolver(skeleton, confidence_threshold=confidence_threshold)
        self._filters: Dict[str, Tuple[_OneEuro1D, _OneEuro1D, _OneEuro1D]] = {}
        self._missing_run: Dict[str, int] = {}
        self._neutral_yaw_inv: Quat = IDENTITY_QUAT
        self._last_raw_chest_delta: Quat = IDENTITY_QUAT
        self._mirror_solver: Optional[_Mirror] = None

        regions = body_regions(skeleton)
        upper_hashes = regions.get("Upper body", frozenset())
        grip_tokens = ("finger", "thumb", "index", "middle", "ring", "pinky", "weapon", "bip_weapon")
        self._upper_mask = [b.name_hash in upper_hashes for b in self._solver.bones] if upper_hashes else [True] * len(self._solver.bones)
        self._grip_mask = [any(tok in b.name.lower() for tok in grip_tokens) for b in self._solver.bones]
        self._base_deltas: List[Transform] = [
            (sample_delta(base_clip, b.name_hash, float(base_frame)) or Transform())
            if base_clip is not None
            else Transform()
            for b in self._solver.bones
        ]

    def reset(self, *, keep_calibration: bool = False) -> None:
        self._solver.reset_state()
        self._filters.clear()
        self._missing_run.clear()
        if not keep_calibration:
            self._neutral_yaw_inv = IDENTITY_QUAT
        self._last_raw_chest_delta = IDENTITY_QUAT

    @property
    def neutral_yaw_inv(self) -> Quat:
        return self._neutral_yaw_inv

    def set_neutral_yaw_inv(self, quat: Quat) -> None:
        self._neutral_yaw_inv = quat_normalize(quat)

    def calibrate_neutral(self) -> None:
        """Align the user's current standing yaw with the character's straight-ahead direction."""

        up = self._solver.tgt_up
        fwd = self._solver.tgt_fwd
        raw_fwd = quat_rotate(self._last_raw_chest_delta, fwd)
        d = _v_dot(raw_fwd, up)
        proj = _v_sub(raw_fwd, (up[0] * d, up[1] * d, up[2] * d))
        if math.sqrt(_v_dot(proj, proj)) > 1e-4:
            yaw_q = _frame_rotation(up, fwd, up, _v_norm(proj))
            self._neutral_yaw_inv = _quat_conj(yaw_q)
        else:
            self._neutral_yaw_inv = IDENTITY_QUAT
        self._filters.clear()

    def clear_calibration(self) -> None:
        self._neutral_yaw_inv = IDENTITY_QUAT

    def solve_frame(
        self,
        pose_frame,
        *,
        dt: float = 1.0 / 30.0,
        smoothing: float = 0.35,
        upper_body_only: bool = False,
        preserve_weapon_grip: bool = True,
        mirror: bool = False,
    ) -> Tuple[List[Matrix], bool]:
        """Solve one `PoseFrame` into skeleton-order 4x4 world matrices `(world, legs_visible)`."""

        thresh = self._solver.confidence_threshold
        leg_conf_thresh = max(0.50, thresh)
        dt = max(1.0 / 120.0, min(0.25, float(dt)))
        cutoff = 4.5 - 3.9 * max(0.0, min(1.0, float(smoothing)))

        raw_pts = dict(getattr(pose_frame, "keypoints_3d", {}) or {})
        confs = dict(getattr(pose_frame, "confidences", {}) or {})

        # Track raw chest yaw before calibration so `calibrate_neutral()` never compounds.
        shld_ok = all(k in raw_pts and confs.get(k, 1.0) >= thresh for k in ("left_upper_arm", "right_upper_arm"))
        if shld_ok:
            s_left = self._solver.src_to_target(_v_sub(raw_pts["left_upper_arm"], raw_pts["right_upper_arm"]))
            if math.sqrt(_v_dot(s_left, s_left)) > 0.08:
                s_up = self._solver.tgt_up
                if all(k in raw_pts and confs.get(k, 1.0) >= thresh for k in ("hips", "spine2")):
                    cu = self._solver.src_to_target(_v_sub(raw_pts["spine2"], raw_pts["hips"]))
                    if math.sqrt(_v_dot(cu, cu)) > 0.08 and _v_dot(_v_norm(cu), self._solver.tgt_up) > 0.05:
                        s_up = _v_norm(cu)
                self._last_raw_chest_delta = _frame_rotation(self._solver.tgt_up, self._solver.tgt_left, s_up, s_left)

        pts: Dict[str, Vec3] = {}
        all_keys = set(raw_pts) | set(self._filters)
        for key in all_keys:
            if key in raw_pts and confs.get(key, 1.0) >= thresh:
                v = self._solver.src_to_target(raw_pts[key], self._neutral_yaw_inv)
                if key not in self._filters:
                    self._filters[key] = (_OneEuro1D(cutoff), _OneEuro1D(cutoff), _OneEuro1D(cutoff))
                    self._missing_run[key] = 0
                else:
                    if self._missing_run.get(key, 0) > 5:
                        for f in self._filters[key]:
                            f.reset()
                    self._missing_run[key] = 0
                fx, fy, fz = self._filters[key]
                fx._min_cutoff = fy._min_cutoff = fz._min_cutoff = cutoff
                pts[key] = (fx.filter(v[0], dt), fy.filter(v[1], dt), fz.filter(v[2], dt))
            elif key in raw_pts:
                pts[key] = self._solver.src_to_target(raw_pts[key], self._neutral_yaw_inv)
                self._missing_run[key] = self._missing_run.get(key, 0) + 1
            else:
                self._missing_run[key] = self._missing_run.get(key, 0) + 1

        legs_visible = (not upper_body_only) and (
            all(k in pts and confs.get(k, 1.0) >= leg_conf_thresh for k in ("left_thigh", "left_shin", "left_foot"))
            or all(k in pts and confs.get(k, 1.0) >= leg_conf_thresh for k in ("right_thigh", "right_shin", "right_foot"))
        )
        target_world_rot, _ = self._solver.step(
            pts,
            confs,
            legs_tracked=legs_visible,
            leg_conf_thresh=leg_conf_thresh,
        )

        bones = self._solver.bones
        binds = self._solver.binds
        parents = self._solver.parents
        bind_world_rot = self._solver.bind_world_rot
        world_rot: List[Quat] = [IDENTITY_QUAT] * len(bones)
        deltas: List[Transform] = []

        for index in range(len(bones)):
            bind = binds[index]
            parent = parents[index]
            parent_w_rot = (
                world_rot[parent]
                if 0 <= parent < index
                else bind_world_rot[parent]
                if 0 <= parent < len(bind_world_rot)
                else IDENTITY_QUAT
            )
            desired_w_rot = target_world_rot.get(index)
            if desired_w_rot is not None:
                local_rot = quat_normalize(quat_multiply(_quat_conj(parent_w_rot), desired_w_rot))
                world_rot[index] = quat_normalize(quat_multiply(parent_w_rot, local_rot))
                deltas.append(decompose(bind, Transform(translation=bind.translation, rotation=local_rot, scale=bind.scale)))
            else:
                world_rot[index] = quat_normalize(quat_multiply(parent_w_rot, bind.rotation))
                deltas.append(Transform())

        if mirror:
            if self._mirror_solver is None:
                self._mirror_solver = _Mirror(self._skeleton)
            deltas = self._mirror_solver.frame(deltas)

        if upper_body_only or preserve_weapon_grip:
            for index in range(len(bones)):
                if (upper_body_only and not self._upper_mask[index]) or (
                    preserve_weapon_grip and self._grip_mask[index]
                ):
                    deltas[index] = self._base_deltas[index]

        world: List[Matrix] = [IDENTITY_MATRIX] * len(bones)
        for index in range(len(bones)):
            local = matrix_of(compose(binds[index], deltas[index]))
            parent = parents[index]
            world[index] = matrix_multiply(local, world[parent]) if 0 <= parent < index else local
        return world, legs_visible


def retarget_landmarks_to_clip(
    pose_frames: Sequence[object],
    fps: float,
    skeleton,
    template: Optional[MotionClip] = None,
    *,
    confidence_threshold: float = 0.40,
    extra_rotation: Quat = IDENTITY_QUAT,
    should_stop=None,
) -> RetargetReport:
    """Convert a sequence of canonical 3D pose-landmark frames into a `MotionClip`."""

    def check() -> None:
        if should_stop is not None and should_stop():
            raise RetargetError("Landmark retarget cancelled.")

    if not pose_frames:
        raise RetargetError("No tracked pose frames to turn into an animation.")
    ok, reason = is_humanoid_skeleton(skeleton)
    if not ok:
        raise RetargetError(reason)

    solver = _LandmarkFrameSolver(skeleton, confidence_threshold=confidence_threshold)

    def _frame_pts(frame_obj) -> Tuple[float, Dict[str, Vec3], Dict[str, float]]:
        pts = dict(getattr(frame_obj, "keypoints_3d", {}) or {})
        confs = dict(getattr(frame_obj, "confidences", {}) or {})
        ts = float(getattr(frame_obj, "timestamp_s", 0.0))
        return ts, pts, confs

    first_ts, _, _ = _frame_pts(pose_frames[0])
    last_ts, _, _ = _frame_pts(pose_frames[-1])
    duration = max(1.0 / FPS, (last_ts - first_ts) if last_ts > first_ts else (len(pose_frames) - 1) / max(fps, 1.0))
    last_frame = max(1, int(round(duration * FPS)))

    tpl = template if template is not None else blank_clip(skeleton, length=last_frame / FPS)
    timestamps = [_frame_pts(pf)[0] for pf in pose_frames]

    def sample_pose_at(at_s: float) -> Tuple[Dict[str, Vec3], Dict[str, float]]:
        target_t = first_ts + at_s
        hi = 0
        while hi < len(timestamps) - 1 and timestamps[hi] < target_t:
            hi += 1
        lo = max(0, hi - 1)
        _t0, p0, c0 = _frame_pts(pose_frames[lo])
        _t1, p1, c1 = _frame_pts(pose_frames[hi])
        if lo == hi or abs(timestamps[hi] - timestamps[lo]) < 1e-6:
            return ({k: solver.src_to_target(v, extra_rotation) for k, v in p0.items()}, dict(c0))
        alpha = max(0.0, min(1.0, (target_t - timestamps[lo]) / (timestamps[hi] - timestamps[lo])))
        blended: Dict[str, Vec3] = {}
        confs: Dict[str, float] = {}
        for key in set(p0) & set(p1):
            a, b = p0[key], p1[key]
            raw_v: Vec3 = (
                a[0] + (b[0] - a[0]) * alpha,
                a[1] + (b[1] - a[1]) * alpha,
                a[2] + (b[2] - a[2]) * alpha,
            )
            blended[key] = solver.src_to_target(raw_v, extra_rotation)
            confs[key] = min(c0.get(key, 1.0), c1.get(key, 1.0))
        return blended, confs

    resampled: List[Tuple[Dict[str, Vec3], Dict[str, float]]] = [
        sample_pose_at(out_f / FPS) for out_f in range(last_frame + 1)
    ]
    _filter_landmark_series(resampled, 1.0 / FPS, confidence_threshold)

    # Check whether legs were actually visible in frame (desk webcam shots often cut below hips).
    leg_conf_thresh = max(0.50, confidence_threshold)
    leg_visible_frames = sum(
        1
        for pts, confs in resampled
        if (
            all(k in pts and confs.get(k, 1.0) >= leg_conf_thresh for k in ("left_thigh", "left_shin", "left_foot"))
            or all(k in pts and confs.get(k, 1.0) >= leg_conf_thresh for k in ("right_thigh", "right_shin", "right_foot"))
        )
    )
    legs_tracked = leg_visible_frames >= max(1, int(math.ceil(0.20 * len(resampled))))

    frame_deltas: List[Dict[int, Transform]] = []
    for out_f, (pts, confs) in enumerate(resampled):
        if out_f % 12 == 0:
            check()
        target_world_rot, _ = solver.step(
            pts,
            confs,
            legs_tracked=legs_tracked,
            leg_conf_thresh=leg_conf_thresh,
        )

        hips_world_pos: Vec3 = solver.tgt_hips_rest
        if legs_tracked and "hips" in pts and confs.get("hips", 1.0) >= leg_conf_thresh:
            first_hips = resampled[0][0].get("hips")
            if first_hips is not None:
                disp = _v_sub(pts["hips"], first_hips)
                hips_world_pos = (
                    solver.tgt_hips_rest[0] + disp[0],
                    solver.tgt_hips_rest[1] + disp[1],
                    solver.tgt_hips_rest[2] + disp[2],
                )
        frame_deltas.append(
            _root_delta_for_world_target(
                solver.bones,
                solver.bind_world,
                target_world_rot,
                solver.tgt_hips_idx,
                hips_world_pos,
                solver.tgt_hips_rest,
                tpl,
            )
        )

    clip = _bake_retarged_clip(skeleton, template, frame_deltas, last_frame)
    return RetargetReport(
        clip=clip,
        preset="landmarks",
        matched=tuple(sorted(solver.matched_names)),
        unmatched=(),
        seconds=clip.duration,
        animation="",
        legs_tracked=legs_tracked,
    )


__all__ = [
    "CANONICAL_JOINTS",
    "CORE_HUMANOID_JOINTS",
    "LiveLandmarkRetargeter",
    "RIG_PRESETS",
    "RetargetError",
    "RetargetReport",
    "RigMappingResult",
    "conform_clip_to_template",
    "detect_rig_mapping",
    "is_humanoid_skeleton",
    "retarget_bvh_to_clip",
    "retarget_gltf_to_clip",
    "retarget_landmarks_to_clip",
]
