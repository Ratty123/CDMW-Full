"""Save added or removed geometry in one opened PAM or PAMLOD.

The game reads both formats from plain vertex and index blocks, which Import Replacement
already writes again from the start. Exact output uses the same writers for a part whose
vertices or faces changed. Only the full-detail model changes: the lower levels of a PAMLOD
stay as they are.
"""

from __future__ import annotations

import copy
from dataclasses import replace
from functools import lru_cache

from cdmw.domain.mesh.authoring_capability import STATIC_MESH_FORMATS, normalize_mesh_format

STATIC_REBUILD_SERIALIZER_ID = "static_part_rebuild_v1"


def is_static_mesh(mesh) -> bool:
    return normalize_mesh_format(getattr(mesh, "format", "")) in STATIC_MESH_FORMATS


@lru_cache(maxsize=8)
def static_file_rebuilds(data: bytes, mesh_format: str) -> bool:
    """Whether the writer knows the layout of this PAM or PAMLOD; a few old layouts only take moves."""
    if normalize_mesh_format(mesh_format) == "pam":
        from cdmw.modding.mesh_pam_builder import _inspect_pam_layout as inspect
    else:
        from cdmw.modding.mesh_pamlod_builder import _inspect_pamlod_lod0_layout as inspect
    return inspect(data).get("kind", "unsupported") != "unsupported"


def with_emptied_parts_hidden(snapshot):
    """A part of the file without faces left becomes one triangle too small to see.

    The file keeps its part list, so a deleted part is hidden the way Include does it.
    """
    count = len(snapshot.base_mesh.submeshes)
    emptied = [index for index, part in enumerate(snapshot.mesh.submeshes[:count]) if not part.faces]
    if not emptied or (not any(part.faces for part in snapshot.mesh.submeshes)
                       and any(snapshot.mesh.submeshes[index].topology_provenance is None for index in emptied)):
        return snapshot
    from cdmw.modding.mesh_totals import refresh_mesh_totals
    from cdmw.modding.static_mesh_runtime_builder import _build_removed_runtime_placeholder_submesh

    mesh = copy.copy(snapshot.mesh)
    mesh.submeshes = list(snapshot.mesh.submeshes)
    for index in emptied:
        mesh.submeshes[index] = _build_removed_runtime_placeholder_submesh(snapshot.base_mesh.submeshes[index])
    mesh.lod_levels = [mesh.submeshes, *mesh.lod_levels[1:]] if mesh.lod_levels else []
    refresh_mesh_totals(mesh)
    return replace(snapshot, mesh=mesh)


def rebuild_static_parts(snapshot, exact, indices):
    """``exact`` holds every other change; write the parts in ``indices`` into it."""
    from cdmw.modding.mesh_importer import _build_rebuild_report
    from cdmw.modding.mesh_pam_builder import build_pam
    from cdmw.modding.mesh_pamlod_builder import build_pamlod
    from cdmw.modding.mesh_parser import parse_mesh

    path = snapshot.mesh.path
    written = parse_mesh(exact.data, path)
    if len(written.submeshes) != len(snapshot.mesh.submeshes):
        raise ValueError("The parts no longer match their source file")
    wanted = copy.copy(written)
    wanted.submeshes = list(written.submeshes)
    for index in indices:
        wanted.submeshes[index] = _written_part(written.submeshes[index], snapshot.mesh.submeshes[index])
    lod0_only = normalize_mesh_format(written.format) == "pamlod"
    if wanted.lod_levels:
        wanted.lod_levels = [] if lod0_only else [wanted.submeshes, *written.lod_levels[1:]]
    data = (build_pamlod if lod0_only else build_pam)(wanted, exact.data)
    rebuilt = parse_mesh(data, path)
    _verify(rebuilt, wanted, written)
    report = _build_rebuild_report(
        rebuilt, snapshot.original_data, data, validation_status=exact.report.validation_status,
        output_path=exact.report.output_path, original_mesh=snapshot.base_mesh)
    report = replace(report, edit_operations=exact.report.edit_operations, topology_rebuild={
        "serializer": STATIC_REBUILD_SERIALIZER_ID,
        "fallback_used": True,
        "rebuilt_part_indices": tuple(indices),
        "rebuilt_part_names": tuple(snapshot.mesh.submeshes[index].name for index in indices),
    })
    return replace(exact, data=data, report=report)


def _written_part(original, part):
    """The edited geometry under the file's own part name, without vertices no face uses.

    The game's reader drops those, so writing them would shift every index that follows.
    """
    if not part.faces:
        raise ValueError(f"Part has no geometry left to write: {part.name}")
    used = sorted({int(corner) for face in part.faces for corner in face})
    place = {vertex: index for index, vertex in enumerate(used)}
    result = copy.deepcopy(original)
    result.vertices = [tuple(part.vertices[vertex]) for vertex in used]
    result.faces = [tuple(place[int(corner)] for corner in face) for face in part.faces]
    for channel in ("uvs", "normals"):
        rows = getattr(part, channel)
        setattr(result, channel, [tuple(rows[vertex]) for vertex in used]
                if len(rows) == len(part.vertices) else [])
    result.tangents, result.tangent_signs, result.shader_masks = [], [], []
    # The writer picks the closest original record for each vertex.
    result.source_vertex_map, result.source_vertex_offsets = [], []
    result.source_vertex_map_authority, result.topology_provenance = "", None
    result.vertex_count, result.face_count = len(result.vertices), len(result.faces)
    return result


def _verify(rebuilt, wanted, written) -> None:
    """Refuse a result that does not read back as the geometry that was asked for."""
    if len(rebuilt.submeshes) != len(wanted.submeshes):
        raise ValueError("The rebuilt file does not hold the same parts as its source")
    # Positions are stored in 65,535 steps across the bounds the file states.
    allowed = [2.0 * abs(high - low) / 65535.0 + 1e-6 for low, high in zip(rebuilt.bbox_min, rebuilt.bbox_max)]
    for result, part in zip(rebuilt.submeshes, wanted.submeshes, strict=True):
        if len(result.vertices) != len(part.vertices) or list(result.faces) != list(part.faces) or any(
                abs(read[axis] - value[axis]) > allowed[axis]
                for read, value in zip(result.vertices, part.vertices) for axis in range(3)):
            raise ValueError(f"The rebuilt part does not read back as it was edited: {part.name}")
    lower = [[(len(part.vertices), len(part.faces)) for part in level] for level in written.lod_levels[1:]]
    if lower != [[(len(part.vertices), len(part.faces)) for part in level] for level in rebuilt.lod_levels[1:]]:
        raise ValueError("Rebuilding a part changed the simpler models shown at a distance")
