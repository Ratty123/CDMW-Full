"""Prove that a Blender edit only took faces away, so the exact PAC writer can serve it."""

from __future__ import annotations

import copy
from collections import defaultdict

from cdmw.domain.mesh.topology import TOPOLOGY_PROVENANCE_VERSION, SubmeshTopologyProvenance, VertexOrigin
from cdmw.modding.mesh_face_removal import collapse_faces
from cdmw.modding.mesh_interchange_identity import _restore_vertex_order, collapse_split_vertices


def _winding(face):
    face = tuple(face)
    start = face.index(min(face))
    return face[start:] + face[:start]


def _surviving_faces(part, ids, original):
    """The original faces that came back, or None when a face is not one of them."""
    known, same_vertices = defaultdict(list), defaultdict(list)
    for index, face in enumerate(original.faces):
        known[_winding(face)].append(index)
        same_vertices[tuple(sorted(face))].append(index)
    kept = set()
    for face in part.faces:
        face = tuple(ids[index] for index in face)
        if _winding(face) not in known:
            return None
        # Blender keeps one triangle per vertex set; its repeats were not deleted.
        kept.update(same_vertices[tuple(sorted(face))])
    return sorted(kept)


def _part_without_deleted_faces(part, original):
    # Without its companion file, a model still numbers its vertices itself.
    ids = [int(value) for value in part.source_vertex_map or getattr(part, "interchange_vertex_ids", ())]
    count = len(original.vertices)
    if not ids or len(ids) != len(part.vertices) or any(not 0 <= value < count for value in ids):
        return None
    faces = _surviving_faces(part, ids, original)
    if not faces:
        return None
    vertices = sorted(set(ids))
    slot = {vertex: index for index, vertex in enumerate(vertices)}
    result = copy.deepcopy(part)
    result.source_vertex_map = [slot[value] for value in ids]
    if len(ids) > len(vertices):
        # Blender splits a vertex whose corners shade differently; the PAC holds it once.
        donor = copy.copy(original)
        donor.vertices = [original.vertices[index] for index in vertices]
        donor.normals = [original.normals[index] for index in vertices] if original.normals else []
        if not collapse_split_vertices(result, donor, donor, label=str(original.name)):
            return None
    elif result.source_vertex_map != list(range(len(vertices))):
        _restore_vertex_order(result, list(result.source_vertex_map))
    result.faces = [tuple(slot[index] for index in original.faces[face]) for face in faces]
    result.face_count, result.vertex_count = len(result.faces), len(vertices)
    result.source_vertex_map, result.source_vertex_map_authority = list(vertices), "topology"
    result.source_vertex_offsets = [original.source_vertex_offsets[index] for index in vertices]
    result.topology_provenance = SubmeshTopologyProvenance(
        TOPOLOGY_PROVENANCE_VERSION, count, len(original.faces),
        tuple(VertexOrigin((index,), (1.0,)) for index in vertices), tuple(faces))
    return result


def with_deleted_faces(edited, original):
    """``edited`` with every Part's lineage recorded, or None when more than deletion happened.

    A moved vertex, a new UV or repainted weights are still fine: they belong
    to a vertex the original has.
    """
    if len(edited.submeshes) != len(original.submeshes):
        return None
    parts = [_part_without_deleted_faces(part, source) for part, source in zip(edited.submeshes, original.submeshes)]
    if any(part is None for part in parts):
        return None
    result = copy.copy(edited)
    result.submeshes = parts
    return result


def deleted_face_count(trimmed, original) -> int:
    """How many of the original's triangles ``trimmed`` no longer has."""
    return sum(len(source.faces) - len(part.faces) for part, source in zip(trimmed.submeshes, original.submeshes))


def fold_deleted_faces(trimmed, original, original_bytes):
    """Write ``trimmed`` with its deleted triangles folded onto one that stays.

    This is for files the exact topology writer refuses, such as one whose close-up
    model would end with fewer triangles than its next simpler one. Every count stays
    as it was. The other edits go through the ordinary writer first.
    """
    from cdmw.modding.mesh_pac_builder import build_pac
    from cdmw.modding.mesh_parser import parse_pac

    from .returns import EDITED_CHANNELS, copy_edited_channels

    whole = copy.deepcopy(original)
    kept = {}
    for index, (part, source) in enumerate(zip(trimmed.submeshes, original.submeshes)):
        vertices = part.source_vertex_map
        for attr in {name for names in EDITED_CHANNELS.values() for name in names}:
            rows, target = getattr(part, attr, None), getattr(whole.submeshes[index], attr, None)
            if rows and target and len(rows) == len(vertices) and len(target) == len(source.vertices):
                for vertex, row in zip(vertices, rows):
                    target[vertex] = row
        if len(part.faces) < len(source.faces):
            kept[index] = part.topology_provenance.face_origins
    path = str(getattr(original, "path", "") or "model.pac")
    data = build_pac(copy_edited_channels(original, whole, set(range(len(original.submeshes)))), original_bytes)
    return collapse_faces(data, parse_pac(data, path), kept)
