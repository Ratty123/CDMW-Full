"""The original normals for the vertices a mesh has now, for Copy Source Normals.

Vertices are renumbered when faces are deleted and added when a part is subdivided, so
a row number no longer names the original vertex. The stored record it came from does.
"""

from __future__ import annotations

import copy

from cdmw.services.mesh_asset_context import ORIGIN_ATTRIBUTE
from cdmw.services.mesh_item_set_rebuild import record_origins, topology_changed

#: The native command leaves a vertex alone when its source normal has no direction.
_KEEP = (0.0, 0.0, 0.0)


def source_normals_mesh(base_mesh, mesh, part_indices):
    """``base_mesh`` with one original normal, or none, for every current vertex of the listed parts."""
    if all(index < len(base_mesh.submeshes) and not topology_changed(base_mesh.submeshes[index], mesh.submeshes[index])
           for index in part_indices):
        return base_mesh
    result = copy.copy(base_mesh)
    result.submeshes = [copy.copy(part) for part in mesh.submeshes]
    for index in part_indices:
        result.submeshes[index].normals = _original_normals(base_mesh, index, mesh.submeshes[index])
    return result


def _original_normals(base_mesh, index, part):
    origin = getattr(part, ORIGIN_ATTRIBUTE, None)
    if origin is not None:
        sources = [row for row in base_mesh.submeshes if getattr(row, ORIGIN_ATTRIBUTE, None) == origin]
    else:
        sources = list(base_mesh.submeshes)
    own = base_mesh.submeshes[index] if index < len(base_mesh.submeshes) else None
    if own is not None and not topology_changed(own, part):
        return list(own.normals)
    if len(part.source_vertex_offsets) == len(part.vertices):
        records = {int(offset): normal for source in sources if len(source.normals) == len(source.source_vertex_offsets)
                   for offset, normal in zip(source.source_vertex_offsets, source.normals)}
        return [records.get(int(offset), _KEEP) for offset in part.source_vertex_offsets]
    if own is None or len(own.normals) != len(own.vertices):
        return [_KEEP] * len(part.vertices)
    return [own.normals[row.parents[0]] if row is not None and not row.derived else _KEEP
            for row in record_origins(part, own)]
