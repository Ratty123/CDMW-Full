"""Byte-level steps of Morph & Refit's cross-body outfit port.

* :func:`proportion_report` compares two skeletons' rest joints (height,
  shoulder and hip width, torso, arm and leg length): the Stage 1 proportion
  warp the per-bone bind retarget applies, shown before a fit.
* :func:`hybrid_retarget_pac` rewrites a garment PAC's skin rows at every LOD
  so each influence sits on a palette slot whose bone is valid on the target
  skeleton (exact, alias or folded to an ancestor), within six influences, or
  four on a cloth-simulated record (its guide lanes untouched). The palette
  itself is never extended or renamed. Every row that cannot be placed refuses
  the Part; palette slots naming bones the target lacks are reported, and with
  strict validation refuse the output.

Only the skeletal slot lanes (bytes 20-27) and weight bytes (from 28) change;
every other byte is checked unchanged. Nothing here proves in-game skinning.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import struct

import numpy as np

from cdmw.domain.mesh.cross_body import (
    CLOTH_CAPACITY, ORDINARY_CAPACITY, BoneMatch, RetargetDiagnostics, plan_slot_moves, retarget_row,
)
from cdmw.domain.mesh.jiggle_transfer import quantize_weights
from .mesh_parser import (
    PAC_SKIN_GATE_DISABLED, PAC_SKIN_GATE_MASK, PAC_SKIN_GATE_OFFSET, PAC_SKIN_SLOT_GROUPS, PAC_SKIN_SLOT_MASK,
    PAC_SKIN_WEIGHT_OFFSET,
)
from .pac_cloth import pac_cloth_lods

#: Joints the proportion report measures, by exact shipped name.
_JOINTS = {
    "head": "Bip01 Head", "neck": "Bip01 Neck", "pelvis": "Bip01 Pelvis",
    "l_shoulder": "Bip01 L UpperArm", "r_shoulder": "Bip01 R UpperArm",
    "l_hand": "Bip01 L Hand", "l_forearm": "Bip01 L Forearm",
    "l_thigh": "Bip01 L Thigh", "r_thigh": "Bip01 R Thigh", "l_calf": "Bip01 L Calf", "l_foot": "Bip01 L Foot",
}


def _joint_positions(skeleton) -> dict[str, np.ndarray]:
    result = {}
    for bone in tuple(getattr(skeleton, "bones", ()) or ()):
        values = tuple(getattr(bone, "bind_matrix", ()) or ())
        if len(values) == 16:
            result[str(bone.name)] = np.asarray(values, dtype=np.float64).reshape(4, 4)[3, :3]
        elif getattr(bone, "position", None) is not None:
            result[str(bone.name)] = np.asarray(bone.position, dtype=np.float64)
    return result


def _measures(skeleton) -> dict[str, float]:
    joints = _joint_positions(skeleton)
    point = {key: joints.get(name) for key, name in _JOINTS.items()}

    def distance(a, b):
        return float(np.linalg.norm(point[a] - point[b])) if point[a] is not None and point[b] is not None else float("nan")

    heights = [float(position[1]) for position in joints.values()]
    return {
        "height": (max(heights) - min(heights)) if heights else float("nan"),
        "shoulder_width": distance("l_shoulder", "r_shoulder"),
        "hip_width": distance("l_thigh", "r_thigh"),
        "torso_length": distance("pelvis", "neck"),
        "arm_length": distance("l_shoulder", "l_forearm") + distance("l_forearm", "l_hand"),
        "leg_length": distance("l_thigh", "l_calf") + distance("l_calf", "l_foot"),
    }


def proportion_report(source_skeleton, target_skeleton) -> dict[str, dict[str, float]]:
    """Each measure on both skeletons and the target/source ratio (NaN when a joint is missing)."""
    source, target = _measures(source_skeleton), _measures(target_skeleton)
    return {key: {"source": source[key], "target": target[key],
                  "ratio": target[key] / source[key] if source[key] and np.isfinite(source[key]) else float("nan")}
            for key in source}


def skeleton_parents(skeleton) -> dict[str, str]:
    bones = tuple(getattr(skeleton, "bones", ()) or ())
    result = {}
    for bone in bones:
        parent = int(getattr(bone, "parent_index", -1))
        result[str(bone.name)] = str(bones[parent].name) if 0 <= parent < len(bones) else ""
    return result


def target_valid_slots(data: bytes, target_skeleton) -> frozenset[int] | None:
    """Palette slots whose stored bone hash the target skeleton has; None when the palette is not decoded."""
    from .mesh_parser import decoded_pac_bone_palette

    hashes = decoded_pac_bone_palette(data)
    if hashes is None:
        return None
    known = {int(getattr(bone, "name_hash", -1)) for bone in tuple(getattr(target_skeleton, "bones", ()) or ())}
    return frozenset(slot for slot, value in enumerate(hashes) if int(value) in known)


def _capacity(data: bytes, offset: int) -> int:
    gate = data[offset + PAC_SKIN_GATE_OFFSET] & PAC_SKIN_GATE_MASK
    return ORDINARY_CAPACITY if gate == PAC_SKIN_GATE_DISABLED else CLOTH_CAPACITY


def write_skin_row(result: bytearray, offset: int, slots: Sequence[int], weights: Sequence[float], capacity: int) -> None:
    """Pack one row into a 40-byte record; a cloth record's guide bits stay."""
    if any(not 0 <= int(slot) <= PAC_SKIN_SLOT_MASK for slot in slots) or len(slots) > capacity:
        raise ValueError("A skin row exceeds its record.")
    quantized = quantize_weights(weights)
    lanes = list(slots) + [0] * (capacity - len(slots))
    values = list(quantized) + [0] * (capacity - len(quantized))
    first, second = PAC_SKIN_SLOT_GROUPS
    group = struct.unpack_from("<I", result, offset + first)[0]
    struct.pack_into("<I", result, offset + first, (group & 0xC0000000) | lanes[0] | (lanes[1] << 10) | (lanes[2] << 20))
    group = struct.unpack_from("<I", result, offset + second)[0]
    if capacity == ORDINARY_CAPACITY:
        group = (group & 0xC0000000) | lanes[3] | (lanes[4] << 10) | (lanes[5] << 20)
    else:
        group = (group & ~PAC_SKIN_SLOT_MASK & 0xFFFFFFFF) | lanes[3]
    struct.pack_into("<I", result, offset + second, group)
    result[offset + PAC_SKIN_WEIGHT_OFFSET:offset + PAC_SKIN_WEIGHT_OFFSET + capacity] = bytes(values)


def _allowed(capacity: int) -> set[int]:
    lanes = set(range(20, 24)) | set(range(24, 28) if capacity == ORDINARY_CAPACITY else range(24, 26))
    return lanes | set(range(PAC_SKIN_WEIGHT_OFFSET, PAC_SKIN_WEIGHT_OFFSET + capacity))


@dataclass(frozen=True)
class HybridRetargetResult:
    data: bytes
    diagnostics: RetargetDiagnostics

    @property
    def ok(self) -> bool:
        return self.diagnostics.ok


def hybrid_retarget_pac(
    data: bytes,
    palette_names: Sequence[str],
    match: BoneMatch,
    source_parents: Mapping[str, str],
    target_names: Sequence[str],
    target_parents: Mapping[str, str],
    *,
    strict_palette: bool = True,
    valid_slots: frozenset[int] | None = None,
) -> HybridRetargetResult:
    """Retarget every skin row of ``data`` onto target-valid palette slots, at every LOD.

    ``valid_slots`` comes from :func:`target_valid_slots` when the palette's
    hashes can be read; it then decides validity instead of bone names.
    """
    diagnostics = RetargetDiagnostics()
    plan = plan_slot_moves(palette_names, match, source_parents, target_names, target_parents, diagnostics,
                           valid_slots=valid_slots)
    levels = pac_cloth_lods(data)
    result = bytearray(data)
    changed: dict[int, int] = {}
    used_after: set[int] = set()
    for lod, level in enumerate(levels):
        for part in level.submeshes:
            for vertex, offset in enumerate(part.source_vertex_offsets):
                slots = part.bone_indices[vertex] if vertex < len(part.bone_indices) else ()
                weights = part.bone_weights[vertex] if vertex < len(part.bone_weights) else ()
                if not slots:
                    continue
                capacity = _capacity(data, offset)
                if capacity == CLOTH_CAPACITY:
                    diagnostics.cloth_rows += 1
                for slot in slots:
                    name = palette_names[slot] if 0 <= slot < len(palette_names) else ""
                    if name in diagnostics.rows:
                        diagnostics.rows[name]["influences"] += 1
                row = retarget_row(slots, weights, plan, capacity)
                if row is None:
                    names = sorted({palette_names[s] if 0 <= s < len(palette_names) else f"#{s}"
                                    for s in slots if plan.moves.get(int(s)) is None})
                    diagnostics.refused_parts.setdefault(
                        f"LOD {lod} {part.name}", f"no target palette slot for {', '.join(names)}")
                    continue
                new_slots, new_weights = row
                used_after.update(new_slots)
                if len(set(slots)) > capacity or len(new_slots) < len({plan.moves.get(int(s)) for s in slots}):
                    diagnostics.capped_rows += 1
                before = {int(a): float(b) for a, b in zip(slots, weights)}
                after = dict(zip(new_slots, new_weights))
                if before.keys() == after.keys() and all(abs(before[k] - after[k]) < 1e-9 for k in before):
                    continue  # the same influences, perhaps listed in another order: leave the record
                write_skin_row(result, offset, new_slots, new_weights, capacity)
                changed[offset] = capacity
                diagnostics.changed_rows += 1
    if strict_palette:
        diagnostics.unresolved_slots = dict(plan.unresolved)
    else:
        # Reported, not refused: slots no vertex uses after the retarget.
        dormant = {slot: name for slot, name in plan.unresolved.items() if slot not in used_after}
        diagnostics.dormant_slots = dict(dormant)
        diagnostics.unresolved_slots = {slot: name for slot, name in plan.unresolved.items() if slot in used_after}
        for slot, name in dormant.items():
            diagnostics.rows.setdefault(name, {"source": name, "target": None, "how": "dormant palette slot",
                                               "slot_bone": "", "influences": 0})
    _verify(data, bytes(result), changed)
    return HybridRetargetResult(bytes(result), diagnostics)


def _verify(original: bytes, result: bytes, changed: Mapping[int, int]) -> None:
    import bisect

    if len(original) != len(result):
        raise ValueError("The retarget changed the PAC size.")
    difference = np.flatnonzero(np.frombuffer(original, np.uint8) != np.frombuffer(result, np.uint8))
    records = sorted(changed)
    for position in difference.tolist():
        at = bisect.bisect_right(records, position) - 1
        if at < 0 or position >= records[at] + 40 or position - records[at] not in _allowed(changed[records[at]]):
            raise ValueError("The retarget touched a byte outside the skin lanes.")
    pac_cloth_lods(result)


__all__ = ["HybridRetargetResult", "hybrid_retarget_pac", "proportion_report", "skeleton_parents",
           "target_valid_slots", "write_skin_row"]
