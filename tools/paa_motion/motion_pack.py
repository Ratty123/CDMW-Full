"""Motion Pack (`.fapspack` / `FSM1` `.motion`) canonical interchange codec and retargeting."""

from __future__ import annotations

import json
import math
import os
import re
import struct
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .fit import BodyFitSolver, FitOptions
from .format import FPS, MotionClip
from .pose import (
    IDENTITY_QUAT,
    Matrix,
    Quat,
    Vec3,
    bind_transform,
    local_transforms,
    matrix_multiply,
    matrix_of,
    quat_multiply,
    quat_normalize,
    quat_slerp,
)
from .retarget import (
    RetargetReport,
    _bake_retarged_clip,
    _canonical_rest_positions_for_target,
    _root_delta_for_world_target,
    blank_clip,
    detect_rig_mapping,
)
from .rig_slots import (
    ALL_SLOTS,
    BODY_SLOTS,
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

FSM1_MAGIC = 0x314D5346  # "FSM1" little-endian
FSM1_VERSION = 1
FSM1_SLOT_COUNT = len(ALL_SLOTS)  # 52 canonical slots
FSM1_FLAG_HAS_HIPS_TRANSLATION = 1
FSM1_HEADER_STRUCT = struct.Struct("<IHHIfQII")  # 32 bytes

_MAX_FRAME_COUNT = 120000
_MAX_SLOT_COUNT = 64
_MAX_ARCHIVE_ENTRIES = 512
_MAX_ENTRY_BYTES = 64 * 1024 * 1024


class MotionPackError(ValueError):
    """Raised when a `.motion` or `.fapspack` file is malformed or unsafe."""


@dataclass(frozen=True)
class CanonicalMotion:
    """Canonical 52-slot humanoid animation at `fps` Hz in body space (`+X` left, `+Y` up, `-Z` forward)."""

    name: str
    fps: float
    frame_count: int
    slot_mask: int
    flags: int
    hips_translation: Tuple[Vec3, ...]
    slot_rotations: Dict[str, Tuple[Quat, ...]]

    @property
    def duration(self) -> float:
        if self.frame_count <= 1 or self.fps <= 0.0:
            return 0.0
        return (self.frame_count - 1) / float(self.fps)

    @property
    def active_slots(self) -> Tuple[str, ...]:
        return tuple(
            ALL_SLOTS[i]
            for i in range(min(FSM1_SLOT_COUNT, _MAX_SLOT_COUNT))
            if (self.slot_mask >> i) & 1
        )


@dataclass(frozen=True)
class MotionPackInspectResult:
    """Summary of one `.motion`, `.fapspack` ZIP, or unpacked pack folder."""

    format: str
    pack_name: str
    takes: Tuple[str, ...]
    entries: Tuple[str, ...]
    slot_names: Tuple[str, ...]
    duration_s: float
    frame_count: int


def _active_slot_indices(slot_mask: int, slot_count: int) -> List[int]:
    return [i for i in range(slot_count) if (slot_mask >> i) & 1]


def _validate_finite(values: Sequence[float], label: str) -> None:
    if not all(math.isfinite(float(v)) for v in values):
        raise MotionPackError(f"Non-finite float value in {label}.")


def read_fsm1_motion(data_or_path: bytes | bytearray | Path | str, *, name: str = "") -> CanonicalMotion:
    """Parse and validate a binary `FSM1` `.motion` payload or file."""

    if isinstance(data_or_path, (str, Path)):
        p = Path(data_or_path)
        if not p.is_file():
            raise MotionPackError(f"Motion file does not exist: {p}")
        data = p.read_bytes()
        resolved_name = name or p.stem
    else:
        data = bytes(data_or_path)
        resolved_name = name or "motion"

    if len(data) < FSM1_HEADER_STRUCT.size:
        raise MotionPackError("Truncated FSM1 header.")

    magic, version, slot_count, frame_count, fps, slot_mask, flags, _reserved = FSM1_HEADER_STRUCT.unpack_from(data, 0)
    if magic != FSM1_MAGIC:
        raise MotionPackError(f"Invalid FSM1 magic: 0x{magic:08X}")
    if version != FSM1_VERSION:
        raise MotionPackError(f"Unsupported FSM1 version: {version}")
    if not (1 <= slot_count <= _MAX_SLOT_COUNT):
        raise MotionPackError(f"Invalid FSM1 slot_count: {slot_count}")
    if not (1 <= frame_count <= _MAX_FRAME_COUNT):
        raise MotionPackError(f"Invalid FSM1 frame_count: {frame_count}")
    if not math.isfinite(fps) or not (1.0 <= fps <= 240.0):
        raise MotionPackError(f"Invalid FSM1 fps: {fps}")

    # Mask out bits beyond declared slot_count cleanly or reject out-of-range mask bits.
    if slot_mask >> slot_count:
        raise MotionPackError("FSM1 slot_mask sets bits above declared slot_count.")

    active_indices = _active_slot_indices(slot_mask, slot_count)
    has_hips = bool(flags & FSM1_FLAG_HAS_HIPS_TRANSLATION)
    hips_floats = frame_count * 3 if has_hips else 0
    quat_floats = frame_count * len(active_indices) * 4
    expected_bytes = FSM1_HEADER_STRUCT.size + (hips_floats + quat_floats) * 4
    if len(data) != expected_bytes:
        raise MotionPackError(
            f"FSM1 payload size mismatch: got {len(data)} bytes, expected {expected_bytes}."
        )

    offset = FSM1_HEADER_STRUCT.size
    if has_hips:
        raw_hips = struct.unpack_from(f"<{hips_floats}f", data, offset)
        _validate_finite(raw_hips, "hips_translation")
        hips_list: Tuple[Vec3, ...] = tuple(
            (float(raw_hips[i * 3]), float(raw_hips[i * 3 + 1]), float(raw_hips[i * 3 + 2]))
            for i in range(frame_count)
        )
        offset += hips_floats * 4
    else:
        hips_list = tuple((0.0, 0.0, 0.0) for _ in range(frame_count))

    raw_quats = struct.unpack_from(f"<{quat_floats}f", data, offset)
    _validate_finite(raw_quats, "slot_rotations")

    per_slot: Dict[str, List[Quat]] = {}
    slot_names_ordered: List[str] = []
    for idx in active_indices:
        slot_name = ALL_SLOTS[idx] if idx < FSM1_SLOT_COUNT else f"slot_{idx}"
        slot_names_ordered.append(slot_name)
        per_slot[slot_name] = []

    stride = len(active_indices) * 4
    for f in range(frame_count):
        base = f * stride
        for pos_idx, slot_name in enumerate(slot_names_ordered):
            q_off = base + pos_idx * 4
            q = quat_normalize(
                (
                    float(raw_quats[q_off]),
                    float(raw_quats[q_off + 1]),
                    float(raw_quats[q_off + 2]),
                    float(raw_quats[q_off + 3]),
                )
            )
            per_slot[slot_name].append(q)

    return CanonicalMotion(
        name=resolved_name,
        fps=float(fps),
        frame_count=int(frame_count),
        slot_mask=int(slot_mask),
        flags=int(flags),
        hips_translation=hips_list,
        slot_rotations={k: tuple(v) for k, v in per_slot.items()},
    )


def serialize_fsm1_motion(motion: CanonicalMotion) -> bytes:
    """Serialize a `CanonicalMotion` into binary `FSM1` `.motion` bytes."""

    frame_count = max(1, int(motion.frame_count))
    if frame_count > _MAX_FRAME_COUNT:
        raise MotionPackError(f"Frame count {frame_count} exceeds FSM1 limit.")
    fps = float(motion.fps)
    if not math.isfinite(fps) or not (1.0 <= fps <= 240.0):
        raise MotionPackError(f"Invalid fps for FSM1: {fps}")

    slot_mask = 0
    active_slots: List[Tuple[int, str]] = []
    for idx, slot in enumerate(ALL_SLOTS):
        if slot in motion.slot_rotations:
            slot_mask |= 1 << idx
            active_slots.append((idx, slot))

    flags = int(motion.flags) | FSM1_FLAG_HAS_HIPS_TRANSLATION
    header = FSM1_HEADER_STRUCT.pack(
        FSM1_MAGIC,
        FSM1_VERSION,
        FSM1_SLOT_COUNT,
        frame_count,
        fps,
        slot_mask,
        flags,
        0,
    )

    floats: List[float] = []
    hips = motion.hips_translation
    for f in range(frame_count):
        h = hips[f] if f < len(hips) else (hips[-1] if hips else (0.0, 0.0, 0.0))
        _validate_finite(h, "hips_translation")
        floats.extend((float(h[0]), float(h[1]), float(h[2])))

    for f in range(frame_count):
        for _idx, slot in active_slots:
            series = motion.slot_rotations[slot]
            q = series[f] if f < len(series) else (series[-1] if series else IDENTITY_QUAT)
            qn = quat_normalize(q)
            _validate_finite(qn, f"slot_rotations[{slot}]")
            floats.extend(qn)

    payload = struct.pack(f"<{len(floats)}f", *floats) if floats else b""
    return header + payload


def _atomic_write_bytes(out_path: Path, data: bytes) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=out_path.suffix, dir=str(out_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, out_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return out_path


def write_fsm1_motion(motion: CanonicalMotion, path: Path | str) -> Path:
    """Write a `CanonicalMotion` to `path` atomically as binary `FSM1`."""

    out = Path(path)
    return _atomic_write_bytes(out, serialize_fsm1_motion(motion))


def motion_clip_to_canonical(clip: MotionClip, skeleton, *, name: str = "") -> CanonicalMotion:
    """Convert a `.paa` `MotionClip` + `Skeleton` into canonical 52-slot body-space `CanonicalMotion`."""

    bones = list(getattr(skeleton, "bones", ()) or ())
    if not bones:
        raise MotionPackError("No skeleton loaded to extract canonical motion.")

    res = detect_rig_mapping([b.name for b in bones], skeleton)
    by_name = {b.name: i for i, b in enumerate(bones)}
    slot_to_idx: Dict[str, int] = {}
    for slot in ALL_SLOTS:
        t_name = res.canonical_to_target.get(slot)
        if t_name and t_name in by_name:
            slot_to_idx[slot] = by_name[t_name]

    bind_world: List[Matrix] = []
    for idx, bone in enumerate(bones):
        lm = matrix_of(bind_transform(bone))
        p = bone.parent_index
        bind_world.append(matrix_multiply(lm, bind_world[p]) if 0 <= p < idx else lm)

    bind_rot = [quat_from_mat3(rotation_mat3_from_matrix16(m)) for m in bind_world]
    bind_rot_m3_inv = [mat3_transpose(mat3_from_quat(q)) for q in bind_rot]
    canon_pos = {
        slot: (float(bind_world[idx][12]), float(bind_world[idx][13]), float(bind_world[idx][14]))
        for slot, idx in slot_to_idx.items()
    }
    facing = compute_body_facing(canon_pos)
    to_body = mat3_transpose(facing)
    leg = max(0.01, measure_leg_length(canon_pos))
    unit_to_m = 0.01 if leg > 10.0 else 1.0

    hips_idx = slot_to_idx.get("hips")
    hips_rest: Vec3 = (
        (float(bind_world[hips_idx][12]), float(bind_world[hips_idx][13]), float(bind_world[hips_idx][14]))
        if hips_idx is not None
        else (0.0, 0.95, 0.0)
    )

    last_frame = max(1, int(round(max(1.0 / FPS, float(clip.duration)) * FPS)))
    frame_count = last_frame + 1
    hips_list: List[Vec3] = []
    slot_series: Dict[str, List[Quat]] = {slot: [] for slot in ALL_SLOTS if slot in slot_to_idx}

    for frame in range(frame_count):
        locals_f = local_transforms(skeleton, clip, float(frame))
        world_mats: List[Matrix] = []
        for idx, bone in enumerate(bones):
            lm = matrix_of(locals_f[idx])
            p = bone.parent_index
            world_mats.append(matrix_multiply(lm, world_mats[p]) if 0 <= p < idx else lm)

        if hips_idx is not None:
            hw = world_mats[hips_idx]
            disp = (float(hw[12]) - hips_rest[0], float(hw[13]) - hips_rest[1], float(hw[14]) - hips_rest[2])
            body_disp = mat3_vec(disp, to_body)
            hips_list.append((body_disp[0] * unit_to_m, body_disp[1] * unit_to_m, body_disp[2] * unit_to_m))
        else:
            hips_list.append((0.0, 0.0, 0.0))

        for slot, idx in slot_to_idx.items():
            w_rot = quat_from_mat3(rotation_mat3_from_matrix16(world_mats[idx]))
            m_delta_world = mat3_mul(bind_rot_m3_inv[idx], mat3_from_quat(w_rot))
            m_delta_body = mat3_mul(mat3_mul(facing, m_delta_world), to_body)
            slot_series[slot].append(quat_from_mat3(m_delta_body))

    slot_mask = 0
    for idx, slot in enumerate(ALL_SLOTS):
        if slot in slot_series:
            slot_mask |= 1 << idx

    return CanonicalMotion(
        name=name or str(clip.tag or "clip"),
        fps=float(FPS),
        frame_count=frame_count,
        slot_mask=slot_mask,
        flags=FSM1_FLAG_HAS_HIPS_TRANSLATION,
        hips_translation=tuple(hips_list),
        slot_rotations={slot: tuple(vals) for slot, vals in slot_series.items()},
    )


def _sample_canonical_frame(motion: CanonicalMotion, src_frame: float) -> Tuple[Vec3, Dict[str, Quat]]:
    last = max(0, motion.frame_count - 1)
    u = 0.0 if src_frame <= 0.0 else (float(last) if src_frame >= last else float(src_frame))
    lo = int(math.floor(u))
    hi = min(last, lo + 1)
    alpha = u - lo

    h0 = motion.hips_translation[lo] if lo < len(motion.hips_translation) else (0.0, 0.0, 0.0)
    h1 = motion.hips_translation[hi] if hi < len(motion.hips_translation) else h0
    hips = (
        h0[0] + (h1[0] - h0[0]) * alpha,
        h0[1] + (h1[1] - h0[1]) * alpha,
        h0[2] + (h1[2] - h0[2]) * alpha,
    )
    rots: Dict[str, Quat] = {}
    for slot, series in motion.slot_rotations.items():
        q0 = series[lo] if lo < len(series) else IDENTITY_QUAT
        q1 = series[hi] if hi < len(series) else q0
        rots[slot] = q0 if alpha <= 1e-6 else quat_slerp(q0, q1, alpha)
    return hips, rots


def canonical_to_motion_clip(
    motion: CanonicalMotion,
    skeleton,
    *,
    template: Optional[MotionClip] = None,
    fit_options: Optional[FitOptions] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> RetargetReport:
    """Retarget a `CanonicalMotion` onto `skeleton` at 30 Hz, optionally using `BodyFitSolver`."""

    def check() -> None:
        if should_stop is not None and should_stop():
            raise MotionPackError("Motion pack import cancelled.")

    bones = list(getattr(skeleton, "bones", ()) or ())
    if not bones:
        raise MotionPackError("No skeleton loaded to import Motion Pack onto.")

    res = detect_rig_mapping([b.name for b in bones], skeleton)
    by_name = {b.name: b for b in bones}
    slot_to_bone = {
        slot: by_name[t_name]
        for slot, t_name in res.canonical_to_target.items()
        if t_name in by_name
    }
    bind_world: List[Matrix] = []
    for idx, bone in enumerate(bones):
        lm = matrix_of(bind_transform(bone))
        p = bone.parent_index
        bind_world.append(matrix_multiply(lm, bind_world[p]) if 0 <= p < idx else lm)

    target_rest_rot = [quat_from_mat3(rotation_mat3_from_matrix16(m)) for m in bind_world]
    tgt_canon_pos = _canonical_rest_positions_for_target(skeleton, bind_world)
    facing_tgt = compute_body_facing(tgt_canon_pos)
    to_body_tgt = mat3_transpose(facing_tgt)
    tgt_leg = max(0.01, measure_leg_length(tgt_canon_pos))
    m_to_tgt = 100.0 if tgt_leg > 10.0 else 1.0

    tgt_hips_bone = slot_to_bone.get("hips")
    tgt_hips_idx = tgt_hips_bone.index if tgt_hips_bone is not None else None
    tgt_hips_rest: Vec3 = (
        (float(bind_world[tgt_hips_idx][12]), float(bind_world[tgt_hips_idx][13]), float(bind_world[tgt_hips_idx][14]))
        if tgt_hips_idx is not None
        else (0.0, 0.95, 0.0)
    )
    tgt_hips_rest_body = mat3_vec(tgt_hips_rest, to_body_tgt)
    tgt_floor = estimate_rest_floor_y({k: mat3_vec(p, to_body_tgt) for k, p in tgt_canon_pos.items()}, tgt_leg)

    duration = max(1.0 / FPS, motion.duration if motion.duration > 0.0 else (motion.frame_count - 1) / FPS)
    last_frame = max(1, int(round(duration * FPS)))
    tpl = template if template is not None else blank_clip(skeleton, length=last_frame / FPS)

    fit_solver = BodyFitSolver(skeleton) if fit_options is not None else None
    canon_leg_ref = max(0.25, tgt_leg / m_to_tgt)
    tgt_rest_body = fill_missing_body_places(
        {
            k: (
                (mat3_vec(p, to_body_tgt)[0] - tgt_hips_rest_body[0]) / m_to_tgt,
                (mat3_vec(p, to_body_tgt)[1] - tgt_floor) / m_to_tgt,
                (mat3_vec(p, to_body_tgt)[2] - tgt_hips_rest_body[2]) / m_to_tgt,
            )
            for k, p in tgt_canon_pos.items()
        },
        canon_leg_ref,
    )

    matched_slots = [slot for slot in motion.slot_rotations if slot in slot_to_bone]
    matched_names = tuple(sorted(slot_to_bone[slot].name for slot in matched_slots))
    unmatched = tuple(sorted(slot for slot in motion.slot_rotations if slot not in slot_to_bone))

    frame_deltas: List[Dict[int, object]] = []
    for out_f in range(last_frame + 1):
        if out_f % 16 == 0:
            check()
        src_t = (out_f / FPS) * motion.fps
        hips_m, rots_body = _sample_canonical_frame(motion, src_t)

        if fit_solver is not None and fit_options is not None:
            # Build body-centered sample places using target rest proportions shifted by hips_m + FK turns.
            sample_turns: Dict[str, Quat] = {}
            for slot in matched_slots:
                m_body = mat3_from_quat(rots_body[slot])
                sa = fit_solver.tgt_align.get(slot, IDENTITY_QUAT)
                sample_turns[slot] = quat_from_mat3(mat3_mul(mat3_transpose(mat3_from_quat(sa)), m_body))
            tgt_world_prelim: Dict[int, Quat] = {}
            for slot in matched_slots:
                t_idx = slot_to_bone[slot].index
                m_w = mat3_mul(mat3_mul(to_body_tgt, mat3_from_quat(rots_body[slot])), facing_tgt)
                tgt_world_prelim[t_idx] = quat_normalize(quat_multiply(quat_from_mat3(m_w), target_rest_rot[t_idx]))
            h_w = mat3_vec((hips_m[0] * m_to_tgt, hips_m[1] * m_to_tgt, hips_m[2] * m_to_tgt), facing_tgt)
            hips_prelim = (tgt_hips_rest[0] + h_w[0], tgt_hips_rest[1] + h_w[1], tgt_hips_rest[2] + h_w[2])
            fk_pos, _fk_rot = fit_solver._fk_world(tgt_world_prelim, hips_prelim)
            sample_places_raw = {}
            for slot in BODY_SLOTS:
                if slot in slot_to_bone:
                    pb = mat3_vec(fk_pos[slot_to_bone[slot].index], to_body_tgt)
                    sample_places_raw[slot] = (
                        (pb[0] - tgt_hips_rest_body[0]) / m_to_tgt,
                        (pb[1] - tgt_floor) / m_to_tgt,
                        (pb[2] - tgt_hips_rest_body[2]) / m_to_tgt,
                    )
            sample_places = fill_missing_body_places(sample_places_raw, canon_leg_ref)
            target_world_rot, hips_world_pos = fit_solver.solve_frame(
                sample_turns,
                sample_places,
                set(matched_slots),
                canon_leg_ref,
                tgt_rest_body,
                fit_options,
            )
        else:
            target_world_rot = {}
            for slot in matched_slots:
                b_idx = slot_to_bone[slot].index
                m_tgt_world = mat3_mul(mat3_mul(to_body_tgt, mat3_from_quat(rots_body[slot])), facing_tgt)
                delta_world = quat_from_mat3(m_tgt_world)
                target_world_rot[b_idx] = quat_normalize(quat_multiply(delta_world, target_rest_rot[b_idx]))

            hips_world_disp = mat3_vec(
                (hips_m[0] * m_to_tgt, hips_m[1] * m_to_tgt, hips_m[2] * m_to_tgt),
                facing_tgt,
            )
            hips_world_pos = (
                tgt_hips_rest[0] + hips_world_disp[0],
                tgt_hips_rest[1] + hips_world_disp[1],
                tgt_hips_rest[2] + hips_world_disp[2],
            )

        frame_deltas.append(
            _root_delta_for_world_target(
                bones,
                bind_world,
                target_world_rot,
                tgt_hips_idx,
                hips_world_pos,
                tgt_hips_rest,
                tpl,
            )
        )

    clip = _bake_retarged_clip(skeleton, template, frame_deltas, last_frame)
    return RetargetReport(
        clip=clip,
        preset="motion_pack",
        matched=matched_names,
        unmatched=unmatched,
        seconds=clip.duration,
        animation=motion.name,
    )


def _safe_zip_member_name(name: str) -> str:
    clean = name.replace("\\", "/").lstrip("/")
    if not clean or ".." in Path(clean).parts or ":" in clean:
        raise MotionPackError(f"Unsafe archive entry path rejected: {name!r}")
    return clean


def _load_fapspack_entries(path: Path) -> Tuple[str, List[Tuple[str, bytes]], Optional[dict]]:
    with zipfile.ZipFile(path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ARCHIVE_ENTRIES:
            raise MotionPackError("Motion Pack archive contains too many entries.")
        manifest: Optional[dict] = None
        motions: List[Tuple[str, bytes]] = []
        by_member: Dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            if info.is_dir():
                continue
            member = _safe_zip_member_name(info.filename)
            if info.file_size > _MAX_ENTRY_BYTES:
                raise MotionPackError(f"Motion Pack entry exceeds size limit: {member}")
            by_member[member] = info

        if "pack.json" in by_member:
            raw_meta = zf.read(by_member["pack.json"])
            if len(raw_meta) > 1024 * 1024:
                raise MotionPackError("pack.json exceeds 1 MB limit.")
            manifest = json.loads(raw_meta.decode("utf-8"))

        motion_members = sorted(m for m in by_member if m.lower().endswith(".motion"))
        for member in motion_members:
            motions.append((member, zf.read(by_member[member])))

        pack_name = str((manifest or {}).get("name") or path.stem)
        return pack_name, motions, manifest


def inspect_motion_pack(path: Path | str, *, take_index: int = 0) -> MotionPackInspectResult:
    """Inspect a `.motion` file, `.fapspack` ZIP archive, or unpacked pack folder."""

    src = Path(path)
    if src.is_dir():
        motion_files = sorted(src.rglob("*.motion"))
        if not motion_files:
            raise MotionPackError(f"Folder contains no .motion files: {src}")
        takes = tuple(p.stem for p in motion_files)
        chosen = motion_files[min(max(0, take_index), len(motion_files) - 1)]
        motion = read_fsm1_motion(chosen, name=chosen.stem)
        return MotionPackInspectResult(
            format="fapspack",
            pack_name=src.name,
            takes=takes,
            entries=tuple(str(p.relative_to(src)).replace("\\", "/") for p in motion_files),
            slot_names=motion.active_slots,
            duration_s=motion.duration,
            frame_count=motion.frame_count,
        )

    ext = src.suffix.lower()
    if ext == ".motion":
        motion = read_fsm1_motion(src, name=src.stem)
        return MotionPackInspectResult(
            format="motion",
            pack_name=src.stem,
            takes=(motion.name,),
            entries=(src.name,),
            slot_names=motion.active_slots,
            duration_s=motion.duration,
            frame_count=motion.frame_count,
        )
    if ext == ".fapspack":
        pack_name, entries_bytes, _manifest = _load_fapspack_entries(src)
        if not entries_bytes:
            raise MotionPackError(f"No .motion entries found in {src.name}.")
        takes = tuple(Path(m).stem for m, _ in entries_bytes)
        member, blob = entries_bytes[min(max(0, take_index), len(entries_bytes) - 1)]
        motion = read_fsm1_motion(blob, name=Path(member).stem)
        return MotionPackInspectResult(
            format="fapspack",
            pack_name=pack_name,
            takes=takes,
            entries=tuple(m for m, _ in entries_bytes),
            slot_names=motion.active_slots,
            duration_s=motion.duration,
            frame_count=motion.frame_count,
        )
    raise MotionPackError(f"Unsupported Motion Pack file type: {src.suffix}")


def import_motion_pack(
    path: Path | str,
    skeleton,
    *,
    take_index: int = 0,
    template: Optional[MotionClip] = None,
    fit_options: Optional[FitOptions] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> RetargetReport:
    """Import one `.motion` take from a `.motion` file, `.fapspack` ZIP, or pack folder."""

    src = Path(path)
    if src.is_dir():
        motion_files = sorted(src.rglob("*.motion"))
        if not motion_files:
            raise MotionPackError(f"Folder contains no .motion files: {src}")
        if not (0 <= take_index < len(motion_files)):
            raise MotionPackError(f"Motion Pack has {len(motion_files)} take(s).")
        motion = read_fsm1_motion(motion_files[take_index], name=motion_files[take_index].stem)
    elif src.suffix.lower() == ".motion":
        motion = read_fsm1_motion(src, name=src.stem)
    elif src.suffix.lower() == ".fapspack":
        _pack_name, entries_bytes, _manifest = _load_fapspack_entries(src)
        if not entries_bytes:
            raise MotionPackError(f"No .motion entries found in {src.name}.")
        if not (0 <= take_index < len(entries_bytes)):
            raise MotionPackError(f"Motion Pack has {len(entries_bytes)} take(s).")
        member, blob = entries_bytes[take_index]
        motion = read_fsm1_motion(blob, name=Path(member).stem)
    else:
        raise MotionPackError(f"Unsupported Motion Pack file type: {src.suffix}")

    return canonical_to_motion_clip(
        motion,
        skeleton,
        template=template,
        fit_options=fit_options,
        should_stop=should_stop,
    )


def _sanitize_filename(name: str, fallback: str = "motion") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "").strip()).strip("._")
    return cleaned or fallback


def export_clip_as_motion_pack(
    clip: MotionClip,
    skeleton,
    out_path: Path | str,
    *,
    pack_name: str = "",
    motion_name: str = "",
) -> Path:
    """Export `clip` + `skeleton` atomically as `.fapspack` (stored ZIP) or `.motion` (`FSM1`)."""

    out = Path(out_path)
    safe_motion = _sanitize_filename(motion_name or str(clip.tag or "") or out.stem, "motion")
    canonical = motion_clip_to_canonical(clip, skeleton, name=safe_motion)
    if out.suffix.lower() == ".motion":
        return write_fsm1_motion(canonical, out)

    motion_bytes = serialize_fsm1_motion(canonical)
    manifest = {
        "format": "motion_pack",
        "version": 1,
        "name": pack_name or out.stem or safe_motion,
        "motions": [
            {
                "name": canonical.name,
                "path": f"motions/{safe_motion}.motion",
                "fps": canonical.fps,
                "frame_count": canonical.frame_count,
                "duration": round(canonical.duration, 4),
                "slots": list(canonical.active_slots),
            }
        ],
    }
    meta_bytes = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")

    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=out.suffix or ".fapspack", dir=str(out.parent))
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("pack.json", meta_bytes)
            zf.writestr(f"motions/{safe_motion}.motion", motion_bytes)
        os.replace(tmp_path, out)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return out


__all__ = [
    "CanonicalMotion",
    "FSM1_FLAG_HAS_HIPS_TRANSLATION",
    "FSM1_MAGIC",
    "FSM1_SLOT_COUNT",
    "FSM1_VERSION",
    "MotionPackError",
    "MotionPackInspectResult",
    "canonical_to_motion_clip",
    "export_clip_as_motion_pack",
    "import_motion_pack",
    "inspect_motion_pack",
    "motion_clip_to_canonical",
    "read_fsm1_motion",
    "serialize_fsm1_motion",
    "write_fsm1_motion",
]
