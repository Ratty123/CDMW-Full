"""Save topology edits on one opened PAC that the exact writer refuses.

An opened set already rebuilds a part whose new vertices or faces the exact LOD0
writer cannot trace (``mesh_item_set_rebuild``). A PAC opened by itself uses the same
rebuild here, so Subdivide, Extrude, Mirror and the other mesh commands work without
Free Edit. Parts made while editing (Duplicate, Mirror, Create Part, Paste) are written
back into the game part they came from, because the file keeps its own part list.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace

from cdmw.domain.mesh.authoring_capability import MeshOutputPolicy
from cdmw.domain.mesh.operations import mesh_edit_operations_from_dicts
from cdmw.domain.mesh.topology import TOPOLOGY_MAX_PAC_VERTEX_COUNT, VertexOrigin
from cdmw.modding.mesh_pac_paste_fold import (
    PastedPartFoldBlocked,
    exact_output_with_folded_copies,
    with_paste_fold_refusal,
)
from cdmw.services.mesh_item_set_rebuild import (
    RECORD_ORIGINS_ATTRIBUTE,
    record_origins,
    topology_changed,
    validate_with_rebuilt_parts,
)

PAC_REBUILD_STRIDE = 40
_ROW_CHANNELS = ("uvs", "normals", "bone_indices", "bone_weights")


def session_rebuilds_parts(session, output_policy: str | None = None) -> bool:
    """True for one game PAC under Exact output, edited without an import or a loaded set."""
    return (
        str(getattr(session, "mesh_format", "") or "").strip().lower() == "pac"
        and (output_policy or session.output_policy) == MeshOutputPolicy.EXACT_GAME_ASSET.value
        and session.archive_refit_context is None
        and session.replacement_state is None
        and session.hair_state is None
        and bool(session.original_data)
        # The rebuild starts from the 40-byte vertex records of the part itself.
        and all(part.source_vertex_stride == PAC_REBUILD_STRIDE for part in session.base_mesh.submeshes)
    )


@dataclass(frozen=True, slots=True)
class _Output:
    """The part of an export snapshot that folding and the part rebuild read."""

    mesh: object
    base_mesh: object
    original_data: bytes
    edit_operations: tuple[object, ...]
    rebuild_refused_parts: bool


def validate_output(session, mesh, operations, base_mesh, validate, *, rebuild: bool):
    """Check ``mesh`` the way it will be written; ``validate(mesh, operations)`` is the exact check."""
    output, refusal = folded_snapshot(
        _Output(mesh, base_mesh, session.original_data, tuple(operations or ()), rebuild))
    if rebuild and can_rebuild(output):
        report = validate_with_rebuilt_parts(output, lambda row: validate(row.mesh, row.edit_operations))
    else:
        report = validate(output.mesh, output.edit_operations)
    return with_paste_fold_refusal(report, refusal)


def parts_differ(base_mesh, mesh) -> bool:
    """Whether a part was added or a part's vertices or faces are no longer the opened ones."""
    return len(base_mesh.submeshes) != len(mesh.submeshes) or any(
        topology_changed(original, part) for original, part in zip(base_mesh.submeshes, mesh.submeshes))


def can_rebuild(snapshot) -> bool:
    """A part can only be rebuilt beside the file's own parts, in their original order."""
    return (snapshot.rebuild_refused_parts and snapshot.base_mesh is not None
            and len(snapshot.base_mesh.submeshes) == len(snapshot.mesh.submeshes))


def folded_snapshot(snapshot):
    """``(snapshot, refusal)`` with every part beyond the file's own list folded in.

    Untouched copies fold exactly. Where that is refused, the receiving parts are
    joined without a complete lineage, which sends them to the part rebuild.
    """
    base = snapshot.base_mesh
    mesh, operations, refusal = exact_output_with_folded_copies(base, snapshot.mesh, snapshot.edit_operations)
    if refusal and snapshot.rebuild_refused_parts and base is not None:
        try:
            mesh, operations = _joined_parts(base, snapshot.mesh, snapshot.edit_operations)
        except PastedPartFoldBlocked as exc:
            return snapshot, str(exc)
        refusal = ""
    if mesh is snapshot.mesh:
        return snapshot, refusal
    return replace(snapshot, mesh=mesh, edit_operations=operations), refusal


def part_owner(base_mesh, part) -> int:
    """The file's own part that ``part`` was made from, or -1 when its records do not say."""
    offsets = {int(offset) for offset in part.source_vertex_offsets if int(offset) >= 0}
    if not offsets:
        return -1
    owners = {index for index, original in enumerate(base_mesh.submeshes)
              if not offsets.isdisjoint(original.source_vertex_offsets)}
    return owners.pop() if len(owners) == 1 else -1


def _joined_parts(base, mesh, operations):
    from cdmw.modding.mesh_totals import refresh_mesh_totals

    count = len(base.submeshes)
    extra: dict[int, list] = {}
    for part in mesh.submeshes[count:]:
        if not part.vertices or not part.faces:
            continue
        owner = part_owner(base, part)
        if owner < 0:
            raise PastedPartFoldBlocked(
                f"'{part.name}' has no vertices of one part of this file, so it cannot be written into it. "
                "Delete it or choose Free Edit."
            )
        if str(part.material or "") != str(base.submeshes[owner].material or ""):
            raise PastedPartFoldBlocked(
                f"'{part.name}' no longer uses the material of '{base.submeshes[owner].name}', so it cannot be "
                "written into that part."
            )
        extra.setdefault(owner, []).append(part)
    joined = copy.copy(mesh)
    joined.submeshes = [_joined_part(base.submeshes[index], part, extra[index]) if index in extra else part
                        for index, part in enumerate(mesh.submeshes[:count])]
    joined.lod_levels = [joined.submeshes, *mesh.lod_levels[1:]] if mesh.lod_levels else []
    refresh_mesh_totals(joined)
    rows = tuple(row for row in mesh_edit_operations_from_dicts(operations) if row.submesh_index not in extra
                 and row.submesh_index < count)
    setattr(joined, "_cdmw_edit_operations", rows)
    return joined, rows


def _joined_part(original, part, others):
    fragments = [row for row in (part, *others) if row.vertices and row.faces]
    total = sum(len(row.vertices) for row in fragments)
    if total > TOPOLOGY_MAX_PAC_VERTEX_COUNT:
        raise PastedPartFoldBlocked(
            f"'{original.name}' would hold {total:,} vertices with the parts made from it; a game part "
            f"holds at most {TOPOLOGY_MAX_PAC_VERTEX_COUNT:,}."
        )
    result = copy.deepcopy(part)
    result.vertices = [vertex for row in fragments for vertex in row.vertices]
    for channel in _ROW_CHANNELS:
        rows = [getattr(row, channel) for row in fragments]
        setattr(result, channel, [value for values in rows for value in values]
                if all(len(values) == len(row.vertices) for values, row in zip(rows, fragments)) else [])
    result.tangents, result.tangent_signs, result.shader_masks = [], [], []
    result.faces, origins, start = [], [], 0
    for row in fragments:
        result.faces.extend(tuple(int(corner) + start for corner in face) for face in row.faces)
        origins.extend(_origins(original, row))
        start += len(row.vertices)
    result.topology_provenance = None
    result.source_vertex_map = [origin.direct_parent if origin is not None else -1 for origin in origins]
    result.source_vertex_map_authority = ""
    result.source_vertex_offsets = []
    result.vertex_count, result.face_count = len(result.vertices), len(result.faces)
    setattr(result, RECORD_ORIGINS_ATTRIBUTE, tuple(origins))
    return result


def _origins(original, part) -> list[VertexOrigin | None]:
    """Original records by stored offset: a part made while editing keeps those, not indices."""
    if part.topology_provenance is not None:
        return record_origins(part, original)
    if len(part.source_vertex_offsets) != len(part.vertices):
        return [None] * len(part.vertices)
    index = {int(offset): vertex for vertex, offset in enumerate(original.source_vertex_offsets)}
    parents = [index.get(int(offset), -1) for offset in part.source_vertex_offsets]
    return [VertexOrigin((parent,), (1.0,)) if parent >= 0 else None for parent in parents]
