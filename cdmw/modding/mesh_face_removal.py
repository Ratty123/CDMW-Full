"""Bring back a PAC edit whose only structural change is that triangles were removed.

Blender deletes the vertices a removed face leaves behind, so a returned Part holds fewer
rows than the game mesh. Each remaining row still names its source through its CDMW vertex
id. That is enough to write the file exactly, in two steps CDMW already proves on their own:

1. the missing rows and triangles are put back, unedited, so every other change goes through
   the ordinary same-topology writer;
2. the removed triangles are taken out of that result with full topology provenance, the same
   contract Face Delete in the Mesh Editor records.
"""

from __future__ import annotations

import copy
import math
import struct
from collections.abc import Sequence
from dataclasses import dataclass

from cdmw.domain.mesh.operations import MeshEditOperation, mesh_edit_operations_to_dicts
from cdmw.domain.mesh.topology import (
    TOPOLOGY_METADATA_CONTRACT,
    TOPOLOGY_METADATA_INPUT_FACE_COUNT,
    TOPOLOGY_METADATA_INPUT_VERTEX_COUNT,
    TOPOLOGY_METADATA_OUTPUT_FACE_COUNT,
    TOPOLOGY_METADATA_OUTPUT_VERTEX_COUNT,
    TOPOLOGY_METADATA_RESULT_REVISION,
    TOPOLOGY_METADATA_SOURCE_REVISION,
    TOPOLOGY_OPERATION_DELETE_FACES,
    TOPOLOGY_PROVENANCE_VERSION,
    compose_topology_provenance,
    identity_topology_provenance,
)

__all__ = ["FaceRemoval", "collapse_faces", "find_face_removal", "remove_faces"]

_ROWS = ("normals", "tangents", "tangent_signs", "uvs", "bone_indices", "bone_weights",
         "source_vertex_offsets", "shader_masks", "vertex_colors", "source_vertex_map")
_ROW_MAPS = ("uv_sets", "morph_targets", "morph_normals", "morph_tangents")


@dataclass(frozen=True, slots=True)
class FaceRemoval:
    """`restored` is the edit with the removed triangles back; `kept` lists, per changed
    Part, the source triangles that stay."""

    restored: object
    kept: dict[int, tuple[int, ...]]
    removed_faces: int


def _corners(face: Sequence[int]) -> tuple[int, ...]:
    return tuple(sorted(int(value) for value in face[:3]))


def _kept_faces(original_faces, returned_faces) -> tuple[int, ...] | None:
    """Source triangles still present, or None when the edit joined other vertices."""

    from cdmw.blender_addon.cdmw_blender_bridge.core.checks import distinct_triangles

    returned = {_corners(face): face for face in distinct_triangles(returned_faces)}
    source = {_corners(face): face for face in distinct_triangles(original_faces)}
    if any(source.get(key) != face for key, face in returned.items()):
        return None
    # A triangle the game stores twice came back once; both copies stay with it.
    return tuple(index for index, face in enumerate(original_faces) if _corners(face) in returned)


def find_face_removal(edited, original) -> FaceRemoval | None:
    """Recognise an edit that only removed triangles, or return None."""

    parts, donors = tuple(edited.submeshes), tuple(original.submeshes)
    if len(parts) != len(donors):
        return None
    kept: dict[int, tuple[int, ...]] = {}
    removed = 0
    for index, (part, donor) in enumerate(zip(parts, donors)):
        ids = [int(value) for value in getattr(part, "interchange_vertex_ids", ()) or ()]
        if len(ids) != len(part.vertices) or any(not 0 <= value < len(donor.vertices) for value in ids):
            return None
        faces = [tuple(ids[corner] for corner in face) for face in part.faces]
        stays = _kept_faces(donor.faces, faces)
        if stays is None:
            return None
        if len(stays) < sum(1 for face in donor.faces if len(set(_corners(face))) == 3):
            kept[index] = stays
            removed += len(donor.faces) - len(stays)
    if not kept:
        return None
    restored = copy.deepcopy(edited)
    for index in kept:
        _put_back(restored.submeshes[index], donors[index], kept[index])
    return FaceRemoval(restored, kept, removed)


def _put_back(part, donor, kept: Sequence[int]) -> None:
    """Append the source rows and triangles the edit no longer holds."""

    count = len(part.vertices)
    ids = [int(value) for value in part.interchange_vertex_ids]
    missing = sorted(set(range(len(donor.vertices))) - set(ids))
    for attr in _ROWS:
        rows, source = getattr(part, attr, None), getattr(donor, attr, None)
        if not rows:
            continue
        if attr == "source_vertex_map":
            # Rows count in the exported order here, which is the donor's own order.
            part.source_vertex_map = [*ids, *missing]
            continue
        complete = len(rows) == count and len(source or ()) == len(donor.vertices)
        setattr(part, attr, [*rows, *(source[i] for i in missing)] if complete else [])
    for attr in _ROW_MAPS:
        rows, source = getattr(part, attr, None) or {}, getattr(donor, attr, None) or {}
        setattr(part, attr, {name: [*values, *(source[name][i] for i in missing)] for name, values in rows.items()
                             if len(values) == count and len(source.get(name, ())) == len(donor.vertices)})
    rows_by_id: dict[int, int] = {}
    for row, source_id in enumerate([*ids, *missing]):
        rows_by_id.setdefault(source_id, row)
    part.vertices = [*part.vertices, *(donor.vertices[i] for i in missing)]
    part.interchange_vertex_ids = [*ids, *missing]
    part.source_vertex_map = [*ids, *missing]
    part.vertex_count = len(part.vertices)
    stays = set(kept)
    part.faces = [*part.faces, *(tuple(rows_by_id[int(corner)] for corner in face[:3])
                                 for index, face in enumerate(donor.faces) if index not in stays)]
    part.face_count = len(part.faces)


def remove_faces(mesh, kept: dict[int, tuple[int, ...]]):
    """A copy of `mesh` without the triangles `kept` leaves out, carrying exact provenance."""

    out = copy.deepcopy(mesh)
    operations = []
    revision = 0
    for index, stays in sorted(kept.items()):
        source, part = mesh.submeshes[index], out.submeshes[index]
        used = sorted({int(corner) for face in stays for corner in source.faces[face][:3]})
        slot = {vertex: row for row, vertex in enumerate(used)}
        total = len(source.vertices)
        for attr in ("vertices", *_ROWS):
            rows = getattr(source, attr, None)
            if rows and attr != "source_vertex_map":
                setattr(part, attr, [rows[vertex] for vertex in used] if len(rows) == total else [])
        for attr in _ROW_MAPS:
            rows = getattr(source, attr, None) or {}
            setattr(part, attr, {name: [values[vertex] for vertex in used] for name, values in rows.items()
                                 if used and len(values) == total})
        for attr in ("cloth_paint", "cloth_pin"):
            rows = getattr(source, attr, None)
            if rows:
                setattr(part, attr, [rows[vertex] for vertex in used] if len(rows) == total else [])
        part.faces = [tuple(slot[int(corner)] for corner in source.faces[face][:3]) for face in stays]
        part.vertex_count, part.face_count = len(part.vertices), len(part.faces)
        part.source_vertex_map = list(used)
        part.source_vertex_map_authority = "topology"
        part.topology_provenance = compose_topology_provenance(
            identity_topology_provenance(total, len(source.faces)),
            copy_vertex_indices=used,
            face_origins=stays,
        )
        operations.append(MeshEditOperation(
            TOPOLOGY_OPERATION_DELETE_FACES, lod_index=0, submesh_index=index,
            vertex_count=len(part.vertices), source="Blender bridge",
            metadata={
                TOPOLOGY_METADATA_CONTRACT: TOPOLOGY_PROVENANCE_VERSION,
                TOPOLOGY_METADATA_INPUT_VERTEX_COUNT: total,
                TOPOLOGY_METADATA_INPUT_FACE_COUNT: len(source.faces),
                TOPOLOGY_METADATA_OUTPUT_VERTEX_COUNT: len(part.vertices),
                TOPOLOGY_METADATA_OUTPUT_FACE_COUNT: len(part.faces),
                TOPOLOGY_METADATA_SOURCE_REVISION: revision,
                TOPOLOGY_METADATA_RESULT_REVISION: revision + 1,
            },
        ))
        revision += 1
    out._cdmw_edit_operations = mesh_edit_operations_to_dicts(operations)
    return out


def _area(vertices, face) -> float:
    a, b, c = (vertices[corner] for corner in face)
    u, v = [q - p for p, q in zip(a, b)], [q - p for p, q in zip(a, c)]
    return math.hypot(u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])


def collapse_faces(data: bytes, mesh, kept: dict[int, tuple[int, ...]]) -> bytes:
    """`data` with every removed triangle folded onto its Part's smallest kept one.

    The way out when the close-up model would end up with fewer triangles than the next
    simpler one, which CDMW could not tell apart when it reads the file back. All counts stay
    the same; game meshes themselves hold triangles that repeat.
    """

    from .mesh_parser import parse_pac

    result = bytearray(data)
    expected = {}
    for index, stays in kept.items():
        part = mesh.submeshes[index]
        start, faces = int(part.source_index_offset), [tuple(int(v) for v in face[:3]) for face in part.faces]
        end = start + len(faces) * 6
        if start <= 0 or end > len(data) or list(struct.iter_unpack("<3H", data[start:end])) != faces:
            raise ValueError(f"Part '{part.name}' has no readable triangle list.")
        if not stays:
            raise ValueError(f"Part '{part.name}' has no triangle left.")
        keep = set(stays)
        smallest = faces[min(stays, key=lambda face: _area(part.vertices, faces[face]))]
        for face in range(len(faces)):
            if face not in keep:
                faces[face] = smallest
                struct.pack_into("<3H", result, start + face * 6, *faces[face])
        expected[index] = faces
    rebuilt = bytes(result)
    parsed = parse_pac(rebuilt, str(getattr(mesh, "path", "") or ""))
    for index, part in enumerate(mesh.submeshes):
        faces = expected.get(index, [tuple(int(v) for v in face[:3]) for face in part.faces])
        if [tuple(face) for face in parsed.submeshes[index].faces] != faces:
            raise ValueError(f"Part '{part.name}' did not read back after its triangles were removed.")
    return rebuilt
