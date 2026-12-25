"""Take a package that was exported from an edited mesh back onto that mesh.

A returned GLB, FBX or OBJ holds positions, normals, UVs and weights, and its
companion names the exported vertices. Rebuilding it on the game file's own
parts is exact only while the session still has those parts: after Subdivide,
Delete or Duplicate it would drop the edit, or find no vertex to match. The
session's own parts then receive the returned channels and keep their record of
which game vertices they were made from.
"""

from __future__ import annotations

import copy
from collections import Counter
from typing import Sequence

from cdmw.domain.mesh.operations import (
    mesh_edit_operation_changed_channel,
    mesh_edit_operations_from_dicts,
)
from cdmw.modding.mesh_interchange_identity import is_companion_return, recover_returned_vertex_splits
from cdmw.modding.mesh_parser import ParsedMesh
from cdmw.services.mesh_item_set_rebuild import topology_changed

__all__ = ["returned_onto_edited_mesh"]

_CHANNELS = {
    "positions": ("vertices",),
    "normals": ("normals",),
    "uv0": ("uvs",),
    "skin_weights": ("bone_indices", "bone_weights"),
}


def _triangles(faces) -> Counter:
    return Counter(min(tuple(face[i:]) + tuple(face[:i]) for i in range(3))
                   for face in faces if len(set(face)) == 3)


def returned_onto_edited_mesh(
    base_parts: Sequence[object],
    current: ParsedMesh,
    returned: ParsedMesh,
    session_operations: Sequence[object],
) -> ParsedMesh | None:
    """`current` with the channels of `returned`, or None while the parts are still the game file's.

    Raises ValueError, naming the part, when the file does not hold the vertices
    and faces the session has now.
    """

    if not is_companion_return(returned):
        return None
    parts = tuple(current.submeshes or ())
    edited = len(base_parts) != len(parts) or any(
        topology_changed(base, part) for base, part in zip(base_parts, parts))
    if not edited and not any(getattr(part, "_cdmw_exported_edited_topology", False) for part in returned.submeshes):
        return None
    if len(returned.submeshes) != len(parts):
        raise ValueError(f"This file has {len(returned.submeshes)} parts and the open mesh has {len(parts)}. "
                         "Export the mesh again, or use Import Replacement.")
    def refused(part):
        return ValueError(f"The vertices or faces of '{part.name}' are not those of the open mesh. "
                          "Export the mesh again, or use Import Replacement.")

    for part, incoming in zip(parts, returned.submeshes):
        # Blender adds copies of a vertex, with its number, but never sends one the export did not have.
        numbers = getattr(incoming, "interchange_vertex_ids", None) or range(len(part.vertices))
        if len(incoming.vertices) < len(part.vertices) or max(numbers, default=-1) >= len(part.vertices):
            raise refused(part)
    returned = recover_returned_vertex_splits(returned, current)
    for part, incoming in zip(parts, returned.submeshes):
        if (len(part.vertices) != len(incoming.vertices)
                or set(_triangles(part.faces)) != set(_triangles(incoming.faces))):
            raise refused(part)

    merged = copy.deepcopy(current)
    changed: set[tuple[int, str]] = set()
    declared = mesh_edit_operations_from_dicts(getattr(returned, "_cdmw_edit_operations", ()) or ())
    for operation in declared:
        channel = mesh_edit_operation_changed_channel(operation.operation)
        index = operation.submesh_index
        if channel not in _CHANNELS or not 0 <= index < len(parts):
            continue
        part, incoming = merged.submeshes[index], returned.submeshes[index]
        rows = {name: [tuple(row) for row in getattr(incoming, name, ()) or ()] for name in _CHANNELS[channel]}
        if any(len(values) != len(part.vertices) for values in rows.values()):
            continue
        if all([tuple(row) for row in getattr(part, name, ()) or ()] == values for name, values in rows.items()):
            continue
        for name, values in rows.items():
            setattr(part, name, values)
        changed.add((index, channel))
    merged._cdmw_edit_operations = (
        *(copy.deepcopy(row) for row in session_operations or ()),
        *(operation.to_dict() for operation in declared
          if (operation.submesh_index, mesh_edit_operation_changed_channel(operation.operation)) in changed),
    )
    return merged
