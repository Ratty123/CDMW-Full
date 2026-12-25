"""Write topology edits the exact PAC writer cannot prove, for the edited item set parts only.

The exact LOD0 writer needs every vertex to name its original records, and refuses a
blended vertex whose parents disagree on any byte it does not own. Extrude, Inset,
Bridge, Fill and most real Subdivide edits fail one of those rules. An item set keeps
every other part and every other change on the exact writer, then rebuilds only the
refused parts from their own original vertex records, as Import Replacement does.
A rebuilt part carries its edited LOD0 geometry at every stored detail level.
"""

from __future__ import annotations

import copy
import math
import struct
from dataclasses import replace

from cdmw.domain.mesh.operations import mesh_edit_operations_from_dicts
from cdmw.domain.mesh.topology import (
    TOPOLOGY_MAX_PAC_VERTEX_COUNT,
    VertexOrigin,
)
from cdmw.services.mesh_static_part_rebuild import is_static_mesh, rebuild_static_parts

#: Per-vertex ``VertexOrigin | None`` rows for a part whose complete lineage is unproven.
RECORD_ORIGINS_ATTRIBUTE = "_cdmw_item_set_record_origins"
PART_REBUILD_SERIALIZER_ID = "pac_item_set_part_rebuild_v1"
_CLOTH_SKIN_CAPACITY = 4


def record_origins(part, original) -> list[VertexOrigin | None]:
    """The original records each vertex came from, or None where the edit did not say."""
    count = len(part.vertices)
    known = getattr(part, RECORD_ORIGINS_ATTRIBUTE, None)
    if known is not None and len(known) == count:
        return list(known)
    lineage = part.topology_provenance
    if (lineage is not None and len(lineage.vertex_origins) == count
            and lineage.original_vertex_count == len(original.vertices)):
        return list(lineage.vertex_origins)
    parents = list(part.source_vertex_map)
    if len(parents) != count:
        return [None] * count
    return [VertexOrigin((int(parent),), (1.0,)) if 0 <= int(parent) < len(original.vertices) else None
            for parent in parents]


def topology_changed(original, part) -> bool:
    """True when the part no longer has its original vertices and faces in their original order."""
    if len(original.vertices) != len(part.vertices) or list(original.faces) != list(part.faces):
        return True
    parents = list(part.source_vertex_map)
    return len(parents) == len(part.vertices) and parents != list(range(len(parents)))


def _topology_changed_parts(snapshot) -> tuple[int, ...]:
    return tuple(index for index, (original, part) in enumerate(
        zip(snapshot.base_mesh.submeshes, snapshot.mesh.submeshes, strict=True))
        if topology_changed(original, part))


def parts_the_exact_writer_refuses(snapshot) -> tuple[int, ...]:
    """Parts with changed topology that the exact LOD0 writer cannot write."""
    from cdmw.modding.mesh_pac_topology_builder import topology_rebuild_blockers

    base, mesh = snapshot.base_mesh, snapshot.mesh
    if is_static_mesh(base):
        # PAM and PAMLOD have no topology contract: every changed part is written again.
        return _topology_changed_parts(snapshot)
    refused = []
    for index in _topology_changed_parts(snapshot):
        part = mesh.submeshes[index]
        if part.topology_provenance is None:
            refused.append(index)
            continue
        trial = copy.copy(mesh)
        trial.submeshes = list(base.submeshes)
        trial.submeshes[index] = part
        trial.lod_levels = [trial.submeshes, *mesh.lod_levels[1:]] if mesh.lod_levels else []
        if topology_rebuild_blockers(base, trial, snapshot.original_data):
            refused.append(index)
    return tuple(refused)


def without_parts(snapshot, indices):
    """The same export with the listed parts, and their recorded edits, put back to the source."""
    from cdmw.modding.mesh_totals import refresh_mesh_totals

    wanted = set(indices)
    mesh = copy.copy(snapshot.mesh)
    mesh.submeshes = [copy.deepcopy(original) if index in wanted else part
                      for index, (original, part) in enumerate(
                          zip(snapshot.base_mesh.submeshes, snapshot.mesh.submeshes, strict=True))]
    mesh.lod_levels = [mesh.submeshes, *mesh.lod_levels[1:]] if mesh.lod_levels else []
    refresh_mesh_totals(mesh)
    operations = tuple(row for row in mesh_edit_operations_from_dicts(snapshot.edit_operations)
                       if row.submesh_index not in wanted or row.lod_index != 0)
    setattr(mesh, "_cdmw_edit_operations", operations)
    return replace(snapshot, mesh=mesh, edit_operations=operations)


def build_with_rebuilt_parts(snapshot, build_exact):
    """Build one item set PAC, rebuilding only the parts the exact writer refuses.

    ``build_exact(snapshot)`` is the ordinary validated writer. Its refusal stands when no
    topology edit explains it.
    """
    refused = parts_the_exact_writer_refuses(snapshot)
    try:
        result = build_exact(without_parts(snapshot, refused) if refused else snapshot)
    except (RuntimeError, ValueError):
        changed = _topology_changed_parts(snapshot)
        if not set(changed) - set(refused):
            raise
        refused = changed
        result = build_exact(without_parts(snapshot, refused))
    return _rebuild_parts(snapshot, result, refused) if refused else result


def validate_component(service, snapshot):
    """Validate one item set PAC the way :func:`build_with_rebuilt_parts` will write it."""
    return validate_with_rebuilt_parts(snapshot, service.validate_export_snapshot)


def validate_with_rebuilt_parts(snapshot, validate):
    """``validate(snapshot)`` for the parts the exact writer takes, and geometry checks for the rest."""
    from cdmw.domain.mesh.export_validation import MeshExportValidationIssue, validate_mesh_export

    refused = parts_the_exact_writer_refuses(snapshot)
    report = validate(without_parts(snapshot, refused) if refused else snapshot)
    # Weights that changed without a weight edit are a fault, not something to rebuild.
    if not report.ok and all(issue.code != "skinning_data_changed" for issue in report.blockers):
        changed = _topology_changed_parts(snapshot)
        if set(changed) - set(refused):
            retry = validate(without_parts(snapshot, changed))
            if retry.ok:
                refused, report = changed, retry
    if not refused:
        return report
    # The rebuilt parts have no source layout to compare with; check their own geometry.
    geometry = validate_mesh_export(snapshot.mesh, exact_output=False, edit_operations=(),
                                    requires_edit_operations=False, require_operation_source_mapping=False)
    issues = [issue for issue in geometry.issues if issue.submesh_index in refused]
    issues.extend(MeshExportValidationIssue("blocker", "item_set_part_vertex_limit",
        f"{part.name} has {len(part.vertices):,} vertices; a game file part holds at most "
        f"{TOPOLOGY_MAX_PAC_VERTEX_COUNT:,}.", submesh_index=index)
        for index in refused for part in (snapshot.mesh.submeshes[index],)
        if len(part.vertices) > TOPOLOGY_MAX_PAC_VERTEX_COUNT)
    return replace(report, vertex_count=geometry.vertex_count, face_count=geometry.face_count,
                   issues=report.issues + tuple(issues))


def _rebuild_parts(snapshot, exact, indices):
    if is_static_mesh(snapshot.base_mesh):
        return rebuild_static_parts(snapshot, exact, indices)
    from cdmw.modding.mesh_importer import _build_rebuild_report
    from cdmw.modding.mesh_pac_builder import _build_pac_full_rebuild
    from cdmw.modding.mesh_parser import parse_pac

    path = snapshot.mesh.path
    written = parse_pac(exact.data, path)
    if len(written.submeshes) != len(snapshot.mesh.submeshes):
        raise ValueError("Item set parts no longer match their source file")
    working = copy.copy(written)
    working.submeshes = list(written.submeshes)
    second_uvs = {}
    for index in indices:
        working.submeshes[index], second_uvs[index] = _donor_part(
            written.submeshes[index], snapshot.mesh.submeshes[index],
            record_origins(snapshot.mesh.submeshes[index], snapshot.base_mesh.submeshes[index]), exact.data)
    data = _build_pac_full_rebuild(
        written, working, exact.data,
        preserve_original_submesh_indices=tuple(i for i in range(len(written.submeshes)) if i not in set(indices)),
        second_uv_rows=second_uvs,
    )
    rebuilt = parse_pac(data, path)
    _verify_rebuilt(rebuilt, working, written, indices)
    report = _build_rebuild_report(
        rebuilt, snapshot.original_data, data, validation_status=exact.report.validation_status,
        output_path=exact.report.output_path, original_mesh=snapshot.base_mesh)
    report = replace(report, edit_operations=exact.report.edit_operations, topology_rebuild={
        "serializer": PART_REBUILD_SERIALIZER_ID,
        "fallback_used": True,
        "rebuilt_part_indices": tuple(indices),
        "rebuilt_part_names": tuple(snapshot.mesh.submeshes[index].name for index in indices),
        "exact": dict(exact.report.topology_rebuild or {}),
    })
    return replace(exact, data=data, report=report)


def _donor_part(original, part, origins, data):
    """The edited geometry over the original part's records, one donor record per vertex."""
    from cdmw.modding.mesh_parser import (
        PAC_SKIN_GATE_DISABLED, PAC_SKIN_GATE_MASK, PAC_SKIN_GATE_OFFSET, PAC_SKIN_PALETTE_SLOTS)
    from cdmw.modding.mesh_skinning import SOURCE_VERTEX_MAP_TARGET_DONOR

    count = len(part.vertices)
    if count > TOPOLOGY_MAX_PAC_VERTEX_COUNT:
        raise ValueError(f"{part.name} has {count:,} vertices; a game file part holds at most "
                         f"{TOPOLOGY_MAX_PAC_VERTEX_COUNT:,}.")
    if not count or not part.faces:
        raise ValueError(f"Part has no geometry left to write: {part.name}")
    if original.source_vertex_stride != 40 or len(original.source_vertex_offsets) != len(original.vertices):
        raise ValueError(f"Part has no original vertex records to rebuild from: {part.name}")
    records = [bytes(data[offset:offset + 40]) for offset in original.source_vertex_offsets]
    cloth = [record[PAC_SKIN_GATE_OFFSET] & PAC_SKIN_GATE_MASK != PAC_SKIN_GATE_DISABLED for record in records]
    uvs = list(part.uvs) if len(part.uvs) == count else []
    donors = [max(zip(origin.weights, origin.parents), key=lambda pair: (pair[0], -pair[1]))[1]
              if origin is not None else -1 for origin in origins]
    _fill_nearest_donors(donors, original, part, uvs)

    result = copy.deepcopy(original)
    result.vertices = [tuple(value) for value in part.vertices]
    result.faces = [tuple(face) for face in part.faces]
    result.uvs = [tuple(value) for value in uvs]
    result.normals = [tuple(value) for value in part.normals] if len(part.normals) == count else []
    result.tangents, result.tangent_signs, result.shader_masks = [], [], []
    result.source_vertex_map = donors
    result.source_vertex_map_authority = SOURCE_VERTEX_MAP_TARGET_DONOR
    result.source_vertex_offsets = [original.source_vertex_offsets[donor] for donor in donors]
    result.topology_provenance = None
    if original.bone_indices:
        if len(part.bone_indices) != count or len(part.bone_weights) != count:
            raise ValueError(f"Part lost its bone weights: {part.name}")
        rows = [_limited_skin_row(bones, weights, _CLOTH_SKIN_CAPACITY if cloth[donor] else PAC_SKIN_PALETTE_SLOTS)
                for bones, weights, donor in zip(part.bone_indices, part.bone_weights, donors)]
        result.bone_indices, result.bone_weights = [row[0] for row in rows], [row[1] for row in rows]
    result.vertex_count, result.face_count = count, len(result.faces)
    return result, _second_uv_rows(records, cloth, origins, donors, uvs)


def _fill_nearest_donors(donors, original, part, uvs) -> None:
    """Give vertices without a recorded parent the closest original record.

    Coincident records are common at UV seams, so the closest UV breaks a tie.
    """
    missing = [index for index, donor in enumerate(donors) if donor < 0]
    if not missing:
        return
    import numpy as np

    positions = np.asarray(original.vertices, dtype=np.float64)
    source_uvs = (np.asarray(original.uvs, dtype=np.float64)
                  if uvs and len(original.uvs) == len(original.vertices) else None)
    for index in missing:
        delta = positions - part.vertices[index]
        distances = np.einsum("ij,ij->i", delta, delta)
        if source_uvs is None:
            donors[index] = int(np.argmin(distances))
            continue
        closest = np.flatnonzero(distances <= distances.min() + 1e-12)
        uv_delta = source_uvs[closest] - uvs[index]
        donors[index] = int(closest[int(np.argmin(np.einsum("ij,ij->i", uv_delta, uv_delta)))])


def _limited_skin_row(bones, weights, capacity):
    """Keep the strongest influences a record can hold, with their total unchanged."""
    live = [(int(bone), float(weight)) for bone, weight in zip(bones, weights) if float(weight) > 0.0]
    if len(live) <= capacity:
        return tuple(bones), tuple(weights)
    kept = sorted(live, key=lambda item: (-item[1], item[0]))[:capacity]
    scale = math.fsum(weight for _bone, weight in live) / math.fsum(weight for _bone, weight in kept)
    return tuple(bone for bone, _weight in kept), tuple(weight * scale for _bone, weight in kept)


def _second_uv_rows(records, cloth, origins, donors, uvs) -> list[bytes | None]:
    """Bytes 12-15 for each vertex: the second UV set, blended where the vertex was.

    Cloth records keep simulation guides there, so those stay with their donor record.
    """
    follows_first = all(record[12:16] == record[8:12] for record, bound in zip(records, cloth) if not bound)
    rows: list[bytes | None] = []
    for index, (origin, donor) in enumerate(zip(origins, donors)):
        if cloth[donor]:
            rows.append(None)
        elif origin is not None and not origin.derived:
            rows.append(records[donor][12:16])
        elif follows_first and uvs:
            rows.append(struct.pack("<2e", *uvs[index]))
        elif origin is not None and not any(cloth[parent] for parent in origin.parents):
            values = [struct.unpack_from("<2e", records[parent], 12) for parent in origin.parents]
            if all(math.isfinite(value) for pair in values for value in pair):
                rows.append(struct.pack("<2e", *(
                    math.fsum(pair[axis] * weight for pair, weight in zip(values, origin.weights))
                    for axis in range(2))))
            else:
                rows.append(records[donor][12:16])
        else:
            rows.append(records[donor][12:16])
    return rows


def _verify_rebuilt(rebuilt, working, written, indices) -> None:
    """Refuse a result that does not read back as the geometry that was asked for."""
    if len(rebuilt.submeshes) != len(working.submeshes):
        raise ValueError("The rebuilt file does not hold the same parts as its source")
    rebuilt_parts = set(indices)
    for index, (result, wanted, source) in enumerate(
            zip(rebuilt.submeshes, working.submeshes, written.submeshes, strict=True)):
        if index not in rebuilt_parts:
            if (result.vertices, result.faces, result.uvs) != (source.vertices, source.faces, source.uvs):
                raise ValueError(f"Rebuilding a part changed another part of the same file: {source.name}")
            continue
        if len(result.vertices) != len(wanted.vertices) or list(result.faces) != list(wanted.faces):
            raise ValueError(f"The rebuilt part does not read back as it was edited: {source.name}")
        for axis in range(3):
            values = [vertex[axis] for vertex in wanted.vertices]
            tolerance = (max(values) - min(values)) / 32767.0 + 1e-6
            if any(abs(read[axis] - value) > tolerance for read, value in zip(result.vertices, values)):
                raise ValueError(f"The rebuilt part does not read back as it was edited: {source.name}")
