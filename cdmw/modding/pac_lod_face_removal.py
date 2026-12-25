"""Take the faces an edit deleted from LOD0 out of a PAC's reduced meshes too.

The exact topology writer leaves lower LODs alone, so a deleted sleeve is back as
soon as the camera moves away. A reduced triangle has no record of the LOD0 faces it
stands for. Its place decides: it goes when most of it lies on deleted faces rather
than on what is left, compared in the pose the file was opened in. Only the triangle
lists change; vertex records, counts and offsets stay as they are.
"""

from __future__ import annotations

import struct
from collections.abc import Mapping

import numpy as np

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.mesh.topology import SubmeshTopologyProvenance, removed_original_faces
from cdmw.domain.mesh.weight_transfer import spatial_transfer_distance_limit
from .mesh_islands import _pac_face_slots, _preserve_empty_island_part
from .mesh_parser import ParsedMesh, SubMesh
from .pac_cloth import pac_cloth_lods

_CHUNK = 256


def _sample_weights(level: int) -> np.ndarray:
    """Barycentric centres of the ``4 ** level`` equal triangles a triangle splits into."""
    pieces = [np.eye(3)]
    for _ in range(level):
        split = []
        for a, b, c in pieces:
            ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
            split.extend(np.array(piece) for piece in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)))
        pieces = split
    return np.array([piece.mean(axis=0) for piece in pieces])


def _corners(points: object, faces: object) -> np.ndarray:
    return np.asarray(points, dtype=np.float64).reshape(-1, 3)[np.asarray(faces, dtype=np.int64).reshape(-1, 3)]


def _directions(corners: np.ndarray) -> np.ndarray:
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    return normals / np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-30)


def _squared_distances(points: np.ndarray, corners: np.ndarray) -> np.ndarray:
    """Squared distance of every point to every triangle."""
    a, b, c = corners[:, 0], corners[:, 1], corners[:, 2]
    normals = np.cross(b - a, c - a)
    lengths = np.einsum("ij,ij->i", normals, normals)
    best = np.full((len(points), len(corners)), np.inf)
    inside = np.broadcast_to(lengths > 0, best.shape).copy()
    for start, end in ((a, b), (b, c), (c, a)):
        edge, to_point = end - start, points[:, None, :] - start[None]
        size = np.maximum(np.einsum("ij,ij->i", edge, edge), 1e-30)
        along = np.clip(np.einsum("pfi,fi->pf", to_point, edge) / size, 0.0, 1.0)
        gap = to_point - along[:, :, None] * edge[None]
        best = np.minimum(best, np.einsum("pfi,pfi->pf", gap, gap))
        inside &= np.einsum("pfi,fi->pf", to_point, np.cross(normals, edge)) >= 0
    height = np.einsum("pfi,fi->pf", points[:, None, :] - a[None], normals)
    return np.where(inside, np.minimum(best, height * height / np.maximum(lengths, 1e-30)), best)


def _nearest(points: np.ndarray, normals: np.ndarray, corners: np.ndarray, directions: np.ndarray,
             reach: float) -> np.ndarray:
    """Squared distance of each point to the nearest triangle that faces its way, within ``reach``."""
    low, high = points.min(axis=0) - reach, points.max(axis=0) + reach
    close = ((corners.min(axis=1) <= high) & (corners.max(axis=1) >= low)).all(axis=1)
    if not close.any():
        return np.full(len(points), np.inf)
    # A lining lies right behind its cloth, so a triangle that faces the other way is another surface.
    faces_away = normals @ directions[close].T <= 0.0
    return np.where(faces_away, np.inf, _squared_distances(points, corners[close])).min(axis=1)


def _original_pose(part: SubMesh, original: SubMesh) -> np.ndarray:
    """Where each vertex of an edited part sits in the mesh as it was opened."""
    points = np.asarray(original.vertices, dtype=np.float64).reshape(-1, 3)
    return np.array([np.dot(origin.weights, points[list(origin.parents)])
                     for origin in part.topology_provenance.vertex_origins]).reshape(-1, 3)


def _faces_on_deleted_surface(lower: SubMesh, original: SubMesh, edited: SubMesh, *, stop_event=None) -> list[int]:
    gone = _corners(original.vertices, [original.faces[index]
                                        for index in removed_original_faces(edited.topology_provenance)])
    kept = _corners(_original_pose(edited, original), edited.faces)
    triangles = _corners(lower.vertices, lower.faces)
    reach = spatial_transfer_distance_limit(original.vertices)
    low, high = gone.min(axis=(0, 1)) - reach, gone.max(axis=(0, 1)) + reach
    rows = np.flatnonzero(((triangles.min(axis=1) <= high) & (triangles.max(axis=1) >= low)).all(axis=1))
    if not len(rows):
        return []
    # Neighbours together, so that each chunk only meets the faces around it.
    cells = np.floor((triangles[rows].mean(axis=1) - low) / max(float((high - low).max()) / 24, 1e-12)).astype(int)
    rows = rows[np.lexsort(cells.T)]
    gone_directions, kept_directions, directions = _directions(gone), _directions(kept), _directions(triangles)
    margin = float(np.max(np.abs(original.source_bbox_extent))) / 32767.0

    def share(chosen, level):
        weights = _sample_weights(level)
        result = np.empty(len(chosen))
        for start in range(0, len(chosen), _CHUNK):
            raise_if_cancelled(stop_event)
            chunk = chosen[start:start + _CHUNK]
            points = np.einsum("sk,fki->fsi", weights, triangles[chunk]).reshape(-1, 3)
            normals = np.repeat(directions[chunk], len(weights), axis=0)
            to_gone = _nearest(points, normals, gone, gone_directions, reach)
            to_kept = _nearest(points, normals, kept, kept_directions, reach)
            on_gone = (to_gone <= reach * reach) & (np.sqrt(to_gone) + margin < np.sqrt(to_kept))
            result[start:start + len(chunk)] = on_gone.reshape(-1, len(weights)).mean(axis=1)
        return result

    shares = share(rows, 1)
    mixed = np.flatnonzero((shares > 0) & (shares < 1))
    if len(mixed):
        shares[mixed] = share(rows[mixed], 2)
    return sorted(int(row) for row in rows[shares > 0.5])


def parts_with_deleted_faces(original_mesh: ParsedMesh, edited_mesh: ParsedMesh) -> tuple[int, ...]:
    """The parts that lost some, but not all, of the faces they were opened with."""
    return tuple(
        index for index, part in enumerate(edited_mesh.submeshes[:len(original_mesh.submeshes)])
        if part.faces and isinstance(getattr(part, "topology_provenance", None), SubmeshTopologyProvenance)
        and removed_original_faces(part.topology_provenance)
    )


def remove_deleted_faces_from_lods(
    original_data: bytes,
    rebuilt: bytes,
    original_mesh: ParsedMesh,
    edited_mesh: ParsedMesh,
    *,
    stop_event=None,
) -> tuple[bytes, Mapping[int, Mapping[int, int]]]:
    """``rebuilt`` without the reduced triangles on deleted faces, and how many went per part and LOD.

    A part's LOD that no longer holds the opened file's triangles is left alone: it
    already follows the edit.
    """
    source, levels = pac_cloth_lods(original_data), pac_cloth_lods(rebuilt)
    if len(source) != len(levels) or any(len(a.submeshes) != len(b.submeshes) for a, b in zip(source, levels)):
        raise ValueError("The simpler models of this PAC no longer match the opened file.")
    result = bytearray(rebuilt)
    removed: dict[int, dict[int, int]] = {}
    expected = {}
    descriptors = {part.source_descriptor_offset: slot for slot, part in enumerate(source[0].submeshes)}
    for index in parts_with_deleted_faces(original_mesh, edited_mesh):
        original = original_mesh.submeshes[index]
        slot = descriptors.get(original.source_descriptor_offset)
        if slot is None:
            raise ValueError(f"Part '{original.name}' has no record of its simpler models.")
        for lod in range(1, len(levels)):
            before, after = source[lod].submeshes[slot], levels[lod].submeshes[slot]
            if not before.faces or after.faces != before.faces or len(after.vertices) != len(before.vertices):
                continue
            faces = _faces_on_deleted_surface(before, original, edited_mesh.submeshes[index], stop_event=stop_event)
            if not faces:
                continue
            slots = _pac_face_slots(after)
            for face in faces:
                corner = after.faces[face][0]
                struct.pack_into("<3H", result, after.source_index_offset + slots[face] * 6, corner, corner, corner)
            if len(faces) == len(after.faces):
                _preserve_empty_island_part(result, after, lod)
            removed.setdefault(index, {})[lod] = len(faces)
            hidden = set(faces)
            expected[lod, slot] = ([face for row, face in enumerate(after.faces) if row not in hidden]
                                   or after.faces[:1])
    if not removed:
        return rebuilt, {}
    output = bytes(result)
    checked = pac_cloth_lods(output)
    for lod, level in enumerate(levels):
        for slot, part in enumerate(level.submeshes):
            after = checked[lod].submeshes[slot]
            if (after.source_vertex_offsets != part.source_vertex_offsets
                    or after.faces != expected.get((lod, slot), part.faces)):
                raise ValueError(f"Part '{part.name}' did not read back after its simpler model at LOD {lod} was cut.")
    return output, removed


__all__ = ["parts_with_deleted_faces", "remove_deleted_faces_from_lods"]
