"""Opt-in transfer of an unchanged-topology PAC reshape onto its reduced meshes.

Work in the original file's coordinate space, after the regular writer has
validated the edit. Only position words and shared bounds belong to this pass.
"""

from __future__ import annotations

import copy
import struct

import numpy as np

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.mesh.weight_transfer import nearest_surface_samples, spatial_transfer_distance_limit
from .mesh_pac_builder import _pac_in_place_bounds, _patch_pac_descriptor_bounds, _quantize_pac_u16
from .pac_cloth import pac_cloth_lods


def _tolerance(part):
    return np.abs(part.source_bbox_extent) / 65534.0 + 1e-9


def _positions(part):
    points = np.asarray(part.vertices, dtype=np.float64).reshape(-1, 3)
    if (not np.isfinite(points).all() or not np.isfinite(part.source_bbox_extent).all()
            or min(part.source_bbox_extent) < 0):
        raise ValueError("PAC shape transfer requires finite positions and valid bounds.")
    return points


def _same_layout(source, target):
    return (source.source_descriptor_offset == target.source_descriptor_offset
            and source.source_vertex_offsets == target.source_vertex_offsets
            and source.source_index_offset == target.source_index_offset
            and source.source_index_count == target.source_index_count
            and source.source_face_slots == target.source_face_slots
            and source.faces == target.faces and source.name == target.name)


def _corner_features(part):
    """What tells apart the vertices that share one point: shading direction and UV."""
    count = len(part.vertices)
    normals = np.asarray(part.normals, dtype=np.float64).reshape(-1, 3) if part.normals else np.zeros((count, 3))
    uvs = np.asarray(part.uvs, dtype=np.float64).reshape(-1, 2) if part.uvs else np.zeros((count, 2))
    if len(normals) != count or len(uvs) != count:
        raise ValueError("PAC shape transfer requires one normal and UV for each vertex.")
    return np.column_stack((normals, uvs))


def _shared_point_offset(part, delta, indices, features, wanted, tolerance):
    """The edit of the vertex on the same side of a seam or hard edge.

    Vertices that share a point move apart when an edit follows their normals.
    The reduced vertex then follows the one whose shading direction and UV it
    has. When those do not decide it and the edits differ, there is no answer.
    """
    rows = np.asarray(indices)
    gaps = np.sum((features[rows] - wanted) ** 2, axis=1)
    rows = rows[gaps <= gaps.min() + 1e-6]
    if np.any(np.ptp(delta[rows], axis=0) > 2 * tolerance):
        raise ValueError(f"{part.name} has coincident vertices with conflicting shape edits.")
    return delta[rows[0]]


def _project(part, near, reduced, reduced_features, stop_event):
    points = _positions(part)
    delta = _positions(near) - points
    # Expanding shared bounds can round untouched points on every level.
    delta[np.abs(delta) <= _tolerance(near)] = 0.0
    if not np.any(delta):
        return None

    lookup = {}
    for i, point in enumerate(part.vertices):
        lookup.setdefault(point, []).append(i)
    features, tolerance = _corner_features(part), _tolerance(near)
    result = reduced.copy()
    missing = []
    for i, point in enumerate(reduced):
        match = lookup.get(tuple(point))
        if match is None:
            missing.append(i)
        elif np.all(delta[match] == delta[match[0]]):
            result[i] += delta[match[0]]
        else:
            result[i] += _shared_point_offset(part, delta, match, features, reduced_features[i], tolerance)
    if not missing:
        return result

    # A true scale, translation or rotation should move the offset between
    # each reduced point and the surface as well. Test the fit at every row.
    design = np.column_stack((points, np.ones(len(points))))
    transform, _, rank, _ = np.linalg.lstsq(design, delta, rcond=None)
    if rank == 4 and np.all(np.abs(design @ transform - delta) <= 2 * tolerance):
        result[missing] += reduced[missing] @ transform[:3] + transform[3]
        return result

    # The closest-surface sampler with unit rows returns corner IDs and
    # barycentric coefficients. Include unmoved corners so local sculpts fade
    # out at their boundary. Never sample a different part or the edited pose.
    faces = [f for f in part.faces if len({part.vertices[i] for i in f}) == 3]
    ids = [(i,) for i in range(len(points))]
    weights = [(1.0,)] * len(points)
    # Simplified silhouettes can extend farther than a skin transfer target.
    # Reject outliers beyond 10% of the original part's diagonal.
    limit = 2 * spatial_transfer_distance_limit(part.vertices)
    for start in range(0, len(missing), 1024):
        raise_if_cancelled(stop_event)
        rows = missing[start:start + 1024]
        samples = nearest_surface_samples(reduced[rows], part.vertices, faces, ids, weights)
        for i, sample in zip(rows, samples, strict=True):
            if sample.source_face is None or sample.distance > limit:
                raise ValueError(f"{part.name} has a lower LOD vertex too far from its original surface.")
            result[i] += np.asarray(sample.bone_weights) @ delta[list(sample.bone_indices)]
    return result


def transfer_pac_lod_positions(original: bytes, rebuilt: bytes, *, stop_event=None) -> tuple[bytes, tuple[int, ...]]:
    """Return a verified copy and the levels with additional position changes."""
    raise_if_cancelled(stop_event)
    source = pac_cloth_lods(original)
    current = pac_cloth_lods(rebuilt)
    if (len(source) < 2 or len(source) != len(current) or len(original) != len(rebuilt)
            or any(len(a.submeshes) != len(b.submeshes) for a, b in zip(source, current))):
        raise ValueError("Shape transfer requires a multi-LOD PAC with its original part layout.")
    output = bytearray(rebuilt)
    expected = {}
    changed = set()
    for index, high in enumerate(source[0].submeshes):
        raise_if_cancelled(stop_event)
        before = [level.submeshes[index] for level in source]
        parts = [level.submeshes[index] for level in current]
        if not all(_same_layout(a, b) for a, b in zip(before, parts)):
            raise ValueError("Shape transfer requires the original PAC vertex order and triangles at every LOD.")
        lower = [_positions(p) for p in before[1:]]
        for positions, part in zip(lower, parts[1:]):
            if np.any(np.abs(_positions(part) - positions) > _tolerance(part)):
                raise ValueError("This PAC already has edits to its lower LODs. Shape transfer would overwrite them.")
        near = parts[0]
        projected = _project(high, near, np.vstack(lower), np.vstack([_corner_features(p) for p in before[1:]]),
                             stop_event)
        if projected is None:
            continue
        targets = [_positions(near), *np.split(projected, np.cumsum([len(v) for v in lower[:-1]]))]
        moved = {lod for lod in range(1, len(parts))
                 if np.any(np.abs(targets[lod] - lower[lod - 1]) > _tolerance(parts[lod]))}
        if not moved:
            continue
        changed.update(moved)
        # A descriptor's range belongs to all LODs. Expand once for the union
        # and re-encode LOD0 only if its range changed. Keep sparse slots empty.
        combined = copy.copy(near)
        combined.vertices = np.vstack(targets).tolist()
        low, extent = _pac_in_place_bounds(near, combined)
        expanded = (low, extent) != (near.source_bbox_min, near.source_bbox_extent)
        if expanded:
            _patch_pac_descriptor_bounds(output, near.source_descriptor_offset, low, extent)
        for lod, (part, positions) in enumerate(zip(parts, targets, strict=True)):
            if not expanded and lod not in moved:
                continue
            expected[lod, index] = positions
            for offset, point in zip(part.source_vertex_offsets, positions, strict=True):
                packed = [_quantize_pac_u16(point[k], low[k], extent[k]) for k in range(3)]
                struct.pack_into("<3H", output, offset, *packed)
    raise_if_cancelled(stop_event)
    if not changed:
        return rebuilt, ()
    result = bytes(output)
    checked = pac_cloth_lods(result)
    for (lod, index), target in expected.items():
        part = checked[lod].submeshes[index]
        if (not _same_layout(current[lod].submeshes[index], part)
                or np.any(np.abs(_positions(part) - target) > _tolerance(part))):
            raise ValueError(f"Could not verify transferred PAC positions at LOD {lod}.")
    return result, tuple(sorted(changed))
