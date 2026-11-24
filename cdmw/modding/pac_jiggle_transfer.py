"""Write Morph & Refit's experimental body-jiggle transfer into a garment PAC.

The garment's vertex records are matched to the body surface at every stored
LOD of the garment (the body's LOD 0 is the source). Only two record lanes can
change: the low four bits of byte 38 and, when the weight
blend is on, the skeletal skin lanes (10-bit palette slots at bytes 20-27 and
weight bytes from 28). Cloth-simulated records keep their four guide indices
and guide weights: only their four skeletal slots and weights move. Every
other byte, including positions, normals, UVs and byte 38's high nibble, is
checked unchanged before the result is returned.

The math lives in :mod:`cdmw.domain.mesh.jiggle_transfer`; this module owns
the byte layout. Nothing here proves in-game jiggle.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import math
import struct

import numpy as np

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.mesh.jiggle_transfer import (
    JiggleTransferPartReport, JiggleTransferReport, JiggleTransferSettings, blend_skin_row,
    distance_falloff, is_jiggle_helper_bone, jiggle_numerator, quantize_weights, target_numerator,
    with_numerator,
)
from .mesh_parser import (
    PAC_SKIN_GATE_DISABLED, PAC_SKIN_GATE_MASK, PAC_SKIN_GATE_OFFSET, PAC_SKIN_SLOT_GROUPS,
    PAC_SKIN_SLOT_MASK, PAC_SKIN_WEIGHT_OFFSET,
)
from .pac_cloth import pac_cloth_lods

PAC_JIGGLE_OFFSET = 38
_CHUNK = 512


def _key(name: str) -> str:
    return str(name or "").casefold()


def _capacity(data: bytes, offset: int) -> int:
    gate = data[offset + PAC_SKIN_GATE_OFFSET] & PAC_SKIN_GATE_MASK
    return 6 if gate == PAC_SKIN_GATE_DISABLED else 4


class BodySurface:
    """The body's LOD 0 surface with each vertex's jiggle numerator and helper weights."""

    def __init__(self, body_data: bytes, body_palette_names: Sequence[str], *, name_key=_key,
                 current_data: bytes | None = None, appearance=None,
                 current_points: Sequence[Sequence[Sequence[float]]] | None = None):
        """``current_data`` is the body as it is now (after Fit sliders or sculpting): its
        positions place the surface, while jiggle values and weights come from
        ``body_data``. ``appearance`` maps both into the editor's neutral space.
        ``current_points`` (one list per LOD 0 Part, already in the neutral space) place
        the surface directly: the editor's live body, for the Morph & Refit preview."""
        levels = pac_cloth_lods(body_data)
        if current_points is not None:
            placed_vertices = [np.asarray(points, dtype=np.float64).reshape(-1, 3) for points in current_points]
        else:
            placed = pac_cloth_lods(current_data)[0] if current_data is not None else levels[0]
            if appearance is not None:
                placed = appearance.to_neutral(placed)
            placed_vertices = [np.asarray(part.vertices, dtype=np.float64).reshape(-1, 3)
                               for part in placed.submeshes]
        if [len(p) for p in placed_vertices] != [len(p.vertices) for p in levels[0].submeshes]:
            raise ValueError("The body's current shape no longer matches its original vertices.")
        points, numerators, helpers, faces = [], [], [], []
        offset = 0
        for part, vertices in zip(levels[0].submeshes, placed_vertices, strict=True):
            if not len(vertices):
                continue
            points.append(vertices)
            numerators.extend(jiggle_numerator(body_data[o + PAC_JIGGLE_OFFSET]) for o in part.source_vertex_offsets)
            for index in range(len(vertices)):
                row = {}
                slots = part.bone_indices[index] if index < len(part.bone_indices) else ()
                weights = part.bone_weights[index] if index < len(part.bone_weights) else ()
                for slot, weight in zip(slots, weights):
                    if 0 <= slot < len(body_palette_names):
                        name = str(body_palette_names[slot])
                        if is_jiggle_helper_bone(name):
                            row[name_key(name)] = row.get(name_key(name), 0.0) + float(weight)
                helpers.append(row)
            part_faces = np.asarray(part.faces, dtype=np.int64).reshape(-1, 3)
            if len(part_faces):
                faces.append(part_faces + offset)
            offset += len(vertices)
        if not points:
            raise ValueError("The body has no surface to take jiggle from.")
        self.points = np.concatenate(points)
        self.numerators = np.asarray(numerators, dtype=np.float64)
        self.helpers = helpers
        self.faces = np.concatenate(faces) if faces else np.zeros((0, 3), dtype=np.int64)
        self.names = {name_key(name): str(name) for name in body_palette_names}
        ring: list[list[int]] = [[] for _ in range(len(self.points))]
        for face_index, face in enumerate(self.faces):
            for corner in face:
                ring[int(corner)].append(face_index)
        self.ring = ring
        if not np.any(self.numerators > 0):
            raise ValueError("The body has no jiggle to transfer (every byte-38 value is off).")

    def nearest(self, query: np.ndarray, stop_event=None) -> np.ndarray:
        result = np.empty(len(query), dtype=np.int64)
        body = self.points.astype(np.float32)
        squared = (body * body).sum(axis=1)
        for start in range(0, len(query), _CHUNK):
            raise_if_cancelled(stop_event, "Jiggle transfer cancelled.")
            chunk = query[start:start + _CHUNK].astype(np.float32)
            distances = squared[None, :] - 2.0 * chunk @ body.T
            result[start:start + len(chunk)] = np.argmin(distances, axis=1)
        return result

    def project(self, point: np.ndarray, vertex: int) -> tuple[float, float, dict[str, float]]:
        """Distance to the surface near ``vertex`` and the values interpolated there."""
        best = (float(np.linalg.norm(point - self.points[vertex])), vertex, None)
        for face_index in self.ring[vertex]:
            a, b, c = (self.points[int(i)] for i in self.faces[face_index])
            normal = np.cross(b - a, c - a)
            length = float(np.linalg.norm(normal))
            if length <= 1e-12:
                continue
            normal /= length
            height = float(np.dot(point - a, normal))
            foot = point - height * normal
            bary = _barycentric(foot, a, b, c)
            if bary is not None and abs(height) < best[0]:
                best = (abs(height), face_index, bary)
        distance, where, bary = best
        if bary is None:
            return distance, float(self.numerators[where]), dict(self.helpers[where])
        corners = [int(i) for i in self.faces[where]]
        numerator = float(sum(w * self.numerators[i] for w, i in zip(bary, corners)))
        helpers: dict[str, float] = {}
        for w, i in zip(bary, corners):
            for name, value in self.helpers[i].items():
                helpers[name] = helpers.get(name, 0.0) + w * value
        return distance, numerator, helpers


def _barycentric(p, a, b, c):
    v0, v1, v2 = b - a, c - a, p - a
    d00, d01, d11 = float(v0 @ v0), float(v0 @ v1), float(v1 @ v1)
    d20, d21 = float(v2 @ v0), float(v2 @ v1)
    denom = d00 * d11 - d01 * d01
    if abs(denom) <= 1e-18:
        return None
    v = (d11 * d20 - d01 * d21) / denom
    w = (d00 * d21 - d01 * d20) / denom
    u = 1.0 - v - w
    if min(u, v, w) < -1e-6:
        return None
    return (u, v, w)


def _write_skin_row(result: bytearray, offset: int, slots, weights, capacity: int) -> None:
    quantized = quantize_weights(weights)
    lanes = list(slots) + [0] * (capacity - len(slots))
    bytes_ = list(quantized) + [0] * (capacity - len(quantized))
    first, second = PAC_SKIN_SLOT_GROUPS
    group = struct.unpack_from("<I", result, offset + first)[0]
    group = (group & 0xC0000000) | lanes[0] | (lanes[1] << 10) | (lanes[2] << 20)
    struct.pack_into("<I", result, offset + first, group)
    group = struct.unpack_from("<I", result, offset + second)[0]
    if capacity == 6:
        group = (group & 0xC0000000) | lanes[3] | (lanes[4] << 10) | (lanes[5] << 20)
    else:
        # Bits 10-29 of a cloth record's second group are guide indices.
        group = (group & ~PAC_SKIN_SLOT_MASK & 0xFFFFFFFF) | lanes[3]
    struct.pack_into("<I", result, offset + second, group)
    result[offset + PAC_SKIN_WEIGHT_OFFSET:offset + PAC_SKIN_WEIGHT_OFFSET + capacity] = bytes(bytes_)


def _allowed_lanes(capacity: int) -> set[int]:
    lanes = {PAC_JIGGLE_OFFSET}
    lanes.update(range(20, 24))
    lanes.update(range(24, 28) if capacity == 6 else range(24, 26))
    lanes.update(range(PAC_SKIN_WEIGHT_OFFSET, PAC_SKIN_WEIGHT_OFFSET + capacity))
    return lanes


def transfer_body_jiggle(
    garment_data: bytes,
    body: BodySurface,
    garment_palette_names: Sequence[str],
    settings: JiggleTransferSettings,
    *,
    split_y: float | None = None,
    rigid_parts: frozenset[int] = frozenset(),
    rigid_vertices: Mapping[int, frozenset[int]] | None = None,
    name_key: Callable[[str], str] = _key,
    appearance=None,
    stop_event=None,
    lod0_points: Mapping[int, Sequence[Sequence[float]]] | None = None,
    lod_limit: int | None = None,
) -> tuple[bytes, JiggleTransferReport]:
    """Return the garment PAC with the transfer applied, and what changed.

    ``rigid_parts`` and ``rigid_vertices`` (LOD 0 vertex indices per Part) are
    the garment's Rigid component pieces; a lower-LOD vertex takes the
    exclusion of its nearest LOD 0 vertex in the same Part.

    ``lod0_points`` (Part index -> neutral-space positions, one per LOD 0 record)
    measure those Parts where the editor shows them, and ``lod_limit`` stops after
    that many LODs: together they are the live Morph & Refit preview, which reads
    byte 38 of the LOD 0 records the build would write.
    """
    levels = pac_cloth_lods(garment_data)
    if lod_limit is not None:
        levels = levels[:max(1, int(lod_limit))]
    report = JiggleTransferReport()
    result = bytearray(garment_data)
    rigid_vertices = dict(rigid_vertices or {})
    if split_y is None:
        low, high = float(body.points[:, 1].min()), float(body.points[:, 1].max())
        split_y = low + 0.55 * (high - low)
    slot_by_name = {}
    for slot, name in enumerate(garment_palette_names):
        slot_by_name.setdefault(name_key(name), slot)
    blend = settings.blend_bone_weights and bool(garment_palette_names)
    if settings.blend_bone_weights and not garment_palette_names:
        report.notes.append("The garment's bone palette could not be named, so only jiggle values were moved.")
    # Positions in the same (neutral) space as the body surface; records from the PAC.
    displayed = [appearance.to_neutral(level) if appearance is not None else level for level in levels]
    base_points = [np.asarray(part.vertices, dtype=np.float64).reshape(-1, 3) for part in displayed[0].submeshes]
    for index, override in dict(lod0_points or {}).items():
        points = np.asarray(override, dtype=np.float64).reshape(-1, 3)
        if not 0 <= int(index) < len(base_points) or len(points) != len(base_points[int(index)]):
            raise ValueError("The garment's shown vertices no longer match its PAC records.")
        base_points[int(index)] = points
    changed: dict[int, int] = {}
    for lod, level in enumerate(levels):
        for index, part in enumerate(level.submeshes):
            raise_if_cancelled(stop_event, "Jiggle transfer cancelled.")
            row = JiggleTransferPartReport(lod, part.name, len(part.vertices))
            report.parts.append(row)
            if not part.vertices:
                continue
            if not settings.part_included(part.name):
                row.outside_region = len(part.vertices)
                continue
            if settings.exclude_rigid and index in rigid_parts:
                row.rigid = len(part.vertices)
                continue
            points = (base_points[index] if lod == 0 else
                      np.asarray(displayed[lod].submeshes[index].vertices, dtype=np.float64).reshape(-1, 3))
            excluded = frozenset()
            if settings.exclude_rigid and rigid_vertices.get(index):
                if lod == 0:
                    excluded = rigid_vertices[index]
                else:
                    # A lower LOD takes the exclusion of its nearest LOD 0 vertex.
                    base = base_points[index]
                    nearest = [int(np.argmin(((base - p) ** 2).sum(axis=1))) for p in points]
                    excluded = frozenset(v for v, n in enumerate(nearest) if n in rigid_vertices[index])
            nearest = body.nearest(points, stop_event)
            missing: set[str] = set()
            for vertex, (point, offset) in enumerate(zip(points, part.source_vertex_offsets, strict=True)):
                if vertex in excluded:
                    row.rigid += 1
                    continue
                if not settings.height_included(float(point[1]), split_y):
                    row.outside_region += 1
                    continue
                distance, numerator, helpers = body.project(point, int(nearest[vertex]))
                amount = settings.strength * distance_falloff(distance, settings.max_distance)
                if amount <= 0:
                    row.beyond_cutoff += 1
                    continue
                old = result[offset + PAC_JIGGLE_OFFSET]
                garment_num = jiggle_numerator(old)
                new_num = target_numerator(garment_num, int(math.floor(numerator + 0.5)), amount)
                if new_num != garment_num:
                    result[offset + PAC_JIGGLE_OFFSET] = with_numerator(old, new_num)
                    row.raised += 1
                    changed[offset] = _capacity(garment_data, offset)
                if not blend or not helpers or vertex >= len(part.bone_indices):
                    continue
                slots, weights = part.bone_indices[vertex], part.bone_weights[vertex]
                if not slots:
                    continue
                targets = {}
                for name, share in helpers.items():
                    slot = slot_by_name.get(name)
                    if slot is None:
                        missing.add(body.names.get(name, name))
                        continue
                    targets[slot] = targets.get(slot, 0.0) + amount * share
                if not targets:
                    continue
                scale = sum(targets.values())
                if scale > 1.0:
                    targets = {slot: share / scale for slot, share in targets.items()}
                capacity = _capacity(garment_data, offset)
                new_slots, new_weights = blend_skin_row(slots, weights, targets, capacity)
                if (tuple(new_slots), tuple(new_weights)) == (tuple(slots), tuple(weights)):
                    continue
                if any(slot > PAC_SKIN_SLOT_MASK for slot in new_slots):
                    raise ValueError("A blended jiggle weight names a slot outside the PAC palette range.")
                before = bytes(result[offset + 20:offset + 28 + capacity])
                _write_skin_row(result, offset, new_slots, new_weights, capacity)
                if bytes(result[offset + 20:offset + 28 + capacity]) != before:
                    row.reweighted += 1
                    changed[offset] = capacity
            if missing:
                report.missing_palette_bones[f"LOD {lod} {part.name}"] = tuple(sorted(missing))
    _verify_lanes(garment_data, bytes(result), changed)
    return bytes(result), report


def _verify_lanes(original: bytes, result: bytes, changed: Mapping[int, int]) -> None:
    """Refuse the result unless only the transfer's own lanes moved."""
    if len(original) != len(result):
        raise ValueError("Jiggle transfer changed the PAC size.")
    difference = np.flatnonzero(np.frombuffer(original, np.uint8) != np.frombuffer(result, np.uint8))
    records = sorted(changed)
    import bisect

    for position in difference.tolist():
        at = bisect.bisect_right(records, position) - 1
        if at < 0 or position >= records[at] + 40:
            raise ValueError("Jiggle transfer touched bytes outside a vertex record.")
        record = records[at]
        lane = position - record
        if lane not in _allowed_lanes(changed[record]):
            raise ValueError(f"Jiggle transfer touched record lane {lane}.")
        if lane == PAC_JIGGLE_OFFSET and (original[position] ^ result[position]) & 0xF0:
            raise ValueError("Jiggle transfer touched the high bits of byte 38.")
    pac_cloth_lods(result)


__all__ = ["BodySurface", "transfer_body_jiggle"]
