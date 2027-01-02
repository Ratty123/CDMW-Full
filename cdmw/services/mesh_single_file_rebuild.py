"""Save topology edits on one opened game mesh that the exact writer refuses.

An opened set already rebuilds a part whose new vertices or faces the exact LOD0
writer cannot trace (``mesh_item_set_rebuild``). A PAC, PAM or PAMLOD opened by itself
uses the same rebuild here, so Subdivide, Extrude, Mirror and the other mesh commands
work without Free Edit. Parts made while editing (Duplicate, Mirror, Create Part, Paste) are written
back into the game part they came from, because the file keeps its own part list.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace

from cdmw.domain.mesh.authoring_capability import STATIC_MESH_FORMATS, MeshOutputPolicy, normalize_mesh_format
from cdmw.domain.mesh.operations import MeshEditOperation, mesh_edit_operations_from_dicts
from cdmw.domain.mesh.topology import (
    TOPOLOGY_MAX_PAC_VERTEX_COUNT,
    TOPOLOGY_METADATA_RESULT_REVISION,
    TOPOLOGY_OPERATION_DELETE_FACES,
    TOPOLOGY_PROVENANCE_VERSION,
    SubmeshTopologyProvenance,
    VertexOrigin,
    topology_operation_metadata,
)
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
from cdmw.services.mesh_static_part_rebuild import (
    is_static_mesh,
    static_file_rebuilds,
    with_emptied_parts_hidden,
)

PAC_REBUILD_STRIDE = 40
_EDGE_SPLITTING_ACTIONS = frozenset({"subdivide", "refine_smooth"})
#: Commands that can push a part over the vertices one part of a file can hold.
GROWING_ACTIONS = _EDGE_SPLITTING_ACTIONS | {"duplicate", "mirror", "extrude", "inset"}
_ROW_CHANNELS = ("uvs", "normals", "bone_indices", "bone_weights")


def session_rebuilds_parts(session, output_policy: str | None = None) -> bool:
    """True for one game mesh under Exact output, edited without an import or a loaded set."""
    if (
        (output_policy or session.output_policy) != MeshOutputPolicy.EXACT_GAME_ASSET.value
        or session.archive_refit_context is not None
        or session.replacement_state is not None
        or session.hair_state is not None
        or not session.original_data
    ):
        return False
    mesh_format = normalize_mesh_format(session.mesh_format)
    if mesh_format in STATIC_MESH_FORMATS:
        return static_file_rebuilds(session.original_data, mesh_format)
    # The PAC rebuild starts from the 40-byte vertex records of the part itself.
    return mesh_format == "pac" and all(
        part.source_vertex_stride == PAC_REBUILD_STRIDE for part in session.base_mesh.submeshes)


def editor_keeps_whole_mesh(session) -> bool:
    """True where the editor's own mesh is taken as it stands, not replayed on the opened one.

    Free Edit writes a new file from the whole mesh. Its recorded operations name only some
    of the edits, so copying their channels onto the opened mesh mixes old and new geometry.
    """
    return session_rebuilds_parts(session) or (
        session.output_policy == MeshOutputPolicy.FREE_EDIT.value
        and session.archive_refit_context is None
        and session.replacement_state is None
    )


def replacement_rebuilds_parts(session) -> bool:
    """True once a part was imported, left out or given its own settings.

    That output writes a changed part from the edited mesh, so a part may gain or lose
    vertices and faces, while every part has to stay one of the file's own.
    """
    return (
        session.output_policy == MeshOutputPolicy.REPLACEMENT_GAME_ASSET.value
        and session.replacement_state is not None
        and session.archive_refit_context is None
        and session.hair_state is None
        and bool(session.original_data)
    )


def file_mesh(session):
    """The game file's own mesh. An editor opened on an earlier edit has that edit as its base."""
    return session.source_coordinate_base_mesh or session.base_mesh


def displayed_file_mesh(session):
    """``file_mesh`` in the shape the session shows and edits."""
    if session.source_coordinate_base_mesh is None or not session_rebuilds_parts(session):
        return session.base_mesh
    if session.displayed_appearance is None:
        return session.source_coordinate_base_mesh
    if session.displayed_source_base_mesh is None:
        session.displayed_source_base_mesh = session.displayed_appearance.to_neutral(
            session.source_coordinate_base_mesh)
    return session.displayed_source_base_mesh


def opened_on_changed_parts(authoritative, base_mesh) -> bool:
    """Whether an editor opens on an edit that already changed a part's vertices or faces.

    Its records of that edit describe the game file, so ``base_mesh`` cannot stand in for it.
    """
    return (authoritative.base_mesh_is_original_parse and authoritative.archive_refit_context is None
            and authoritative.replacement_state is None and authoritative.hair_state is None
            and parts_differ(authoritative.base_mesh, base_mesh))


def export_base_mesh(session):
    """The mesh an edit is checked against: the opened one, or the file once a part has changed."""
    source = session.source_coordinate_base_mesh
    if source is None or not parts_differ(source, session.base_mesh):
        return session.base_mesh
    return displayed_file_mesh(session)


def selects_file_parts(session, selection) -> bool:
    """Whether ``selection`` names a part of the file, not only parts made while editing."""
    return any(int(index) < len(file_mesh(session).submeshes) for index in selection.source_indices)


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
    rebuilds = snapshot.rebuild_refused_parts and base is not None
    static = rebuilds and is_static_mesh(base)
    if rebuilds and not static:
        snapshot = _with_emptied_parts_recorded(snapshot)
    mesh, operations, refusal = exact_output_with_folded_copies(base, snapshot.mesh, snapshot.edit_operations)
    if refusal and rebuilds:
        try:
            mesh, operations = _joined_parts(base, snapshot.mesh, snapshot.edit_operations)
        except PastedPartFoldBlocked as exc:
            return snapshot, str(exc)
        refusal = ""
    if mesh is not snapshot.mesh:
        snapshot = replace(snapshot, mesh=mesh, edit_operations=operations)
    # Only now: a part split off whole and kept is back in its place.
    return (with_emptied_parts_hidden(snapshot) if static else snapshot), refusal


def _with_emptied_parts_recorded(snapshot):
    """Give a part that was split off whole and then deleted the record a deletion leaves."""
    base = snapshot.base_mesh
    parts = list(snapshot.mesh.submeshes)
    if not any(part.faces for part in parts):
        return snapshot
    rows = list(mesh_edit_operations_from_dicts(snapshot.edit_operations))
    revision = max((int(row.metadata.get(TOPOLOGY_METADATA_RESULT_REVISION, 0) or 0) for row in rows), default=0)
    for index, original in enumerate(base.submeshes[: len(parts)]):
        part = parts[index]
        if part.vertices or part.faces or part.topology_provenance is not None or not original.faces:
            continue
        parts[index] = part = copy.copy(part)
        part.source_vertex_map, part.source_vertex_offsets = [], []
        part.source_vertex_map_authority = "topology"
        part.topology_provenance = SubmeshTopologyProvenance(
            TOPOLOGY_PROVENANCE_VERSION, len(original.vertices), len(original.faces), (), ())
        rows.append(MeshEditOperation(TOPOLOGY_OPERATION_DELETE_FACES, submesh_index=index, metadata=(
            topology_operation_metadata(
                input_vertex_count=len(original.vertices), input_face_count=len(original.faces),
                output_vertex_count=0, output_face_count=0,
                source_revision=revision, result_revision=revision + 1))))
        revision += 1
    if all(part is known for part, known in zip(parts, snapshot.mesh.submeshes)):
        return snapshot
    mesh = copy.copy(snapshot.mesh)
    mesh.submeshes = parts
    mesh.lod_levels = [parts, *mesh.lod_levels[1:]] if mesh.lod_levels else []
    return replace(snapshot, mesh=mesh, edit_operations=tuple(rows))


def part_owner(base_mesh, part) -> int:
    """The file's own part that ``part`` was made from, or -1 when its records do not say."""
    offsets = {int(offset) for offset in part.source_vertex_offsets if int(offset) >= 0}
    if not offsets:
        return -1
    owners = {index for index, original in enumerate(base_mesh.submeshes)
              if not offsets.isdisjoint(original.source_vertex_offsets)}
    return owners.pop() if len(owners) == 1 else -1


def with_part_sources(base_mesh, working_mesh):
    """The base mesh, with the file's own part repeated for every part made from it while editing."""
    count = len(base_mesh.submeshes)
    owners = [part_owner(base_mesh, part) for part in working_mesh.submeshes[count:]]
    if not owners or min(owners) < 0:
        return base_mesh
    result = copy.copy(base_mesh)
    result.submeshes = [*base_mesh.submeshes, *(base_mesh.submeshes[owner] for owner in owners)]
    return result


def rebuilt_skin_parts(session, base_parts, exact, palette_size, cache) -> tuple[int, ...]:
    """Parts written again from the edited mesh whose weights can still be changed.

    ``exact`` names the parts whose weights go into the records they already have.
    Such a part gets new records, so every vertex takes six bones. Records that hold
    cloth take four and are carried over by position, so a cloth part stays refused.
    """
    from cdmw.modding.mesh_pac_skin_contract import pac_skin_row_capacity, replacement_skin_part_safe

    if not session_rebuilds_parts(session):
        return ()
    found = []
    for index, part in enumerate(session.working_mesh.submeshes):
        owner = index if index < len(base_parts) else part_owner(file_mesh(session), part)
        if owner < 0 or index in exact or index < len(base_parts) and not topology_changed(base_parts[index], part):
            continue
        original = base_parts[owner]
        plain = cache.get(("plain", id(original)))
        if plain is None:
            plain = cache["plain", id(original)] = all(
                pac_skin_row_capacity(session.original_data, offset) == 6 for offset in original.source_vertex_offsets)
        if plain and replacement_skin_part_safe(original, part, palette_size):
            found.append(index)
    return tuple(found)


def guard_left_out_islands(session, mesh, selection) -> None:
    """Islands are left out by the numbers of the file's faces, so their part keeps those faces."""
    if session.replacement_state is None:
        return
    held = {part.target_index for part in session.replacement_state.parts
            if part.included and part.excluded_island_faces}
    chosen = {*selection.source_indices, *selection.vertex_map(), *selection.edge_map(), *selection.face_map()}
    for index in sorted(held & chosen):
        if index < len(mesh.submeshes):
            raise ValueError(f"Islands of '{mesh.submeshes[index].name}' are left out of the mod. Include them again before you add or remove geometry on this part.")


def guard_single_file_topology(session, mesh, action, selection) -> None:
    """Refuse a command whose result the file could not hold, before the command runs."""
    if replacement_rebuilds_parts(session):
        chosen = {*selection.source_indices, *selection.vertex_map(), *selection.edge_map(), *selection.face_map()}
        refuse_oversized_parts(mesh, action, sorted(index for index in chosen if 0 <= index < len(mesh.submeshes)),
                               selection, lambda index: index)
        return
    if not session_rebuilds_parts(session):
        return
    base = file_mesh(session)
    sections = [index if index < len(base.submeshes) else part_owner(base, part)
                for index, part in enumerate(mesh.submeshes)]
    chosen = {*selection.source_indices, *selection.vertex_map(), *selection.edge_map(), *selection.face_map()}
    refuse_oversized_parts(mesh, action, sorted(index for index in chosen if 0 <= index < len(sections)),
                           selection, sections.__getitem__)


def refuse_oversized_parts(mesh, action, indices, selection, section_of):
    """Refuse an edit whose result could not fit the source section's 16-bit vertex indices.

    Parts made from one section are written back into it together, so they share its limit;
    ``section_of(index)`` names the section of a part.
    """
    splits_edges = action in _EDGE_SPLITTING_ACTIONS
    if action not in GROWING_ACTIONS:
        return
    whole, by_face, by_vertex = set(selection.source_indices), selection.face_map(), selection.vertex_map()
    for index in indices:
        part = mesh.submeshes[index]
        chosen = part.faces
        if index not in whole and index in by_face:
            chosen = [part.faces[face] for face in by_face[index] if 0 <= face < len(part.faces)]
        elif index not in whole and index in by_vertex:
            vertices = set(by_vertex[index])
            chosen = [face for face in part.faces if vertices.intersection(face)]
        if splits_edges:
            added = len({tuple(sorted((face[n], face[(n + 1) % 3]))) for face in chosen for n in range(3)})
        else:
            added = len({vertex for face in chosen for vertex in face})
        section = section_of(index)
        total = added + sum(len(other.vertices) for row, other in enumerate(mesh.submeshes)
                            if section_of(row) == section)
        if total > TOPOLOGY_MAX_PAC_VERTEX_COUNT:
            raise ValueError(f"{part.name} would have {total:,} vertices; a game file part holds at most "
                             f"{TOPOLOGY_MAX_PAC_VERTEX_COUNT:,}. Select fewer faces.")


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


def joined_rows(part, others):
    """``part`` with the vertices and faces of ``others`` after its own, and nothing about their origin."""
    fragments = [row for row in (part, *others) if row.vertices and row.faces]
    total = sum(len(row.vertices) for row in fragments)
    if total > TOPOLOGY_MAX_PAC_VERTEX_COUNT:
        raise PastedPartFoldBlocked(
            f"'{part.name}' would hold {total:,} vertices with the parts made from it; a game part "
            f"holds at most {TOPOLOGY_MAX_PAC_VERTEX_COUNT:,}."
        )
    result = copy.deepcopy(part)
    result.vertices = [vertex for row in fragments for vertex in row.vertices]
    for channel in _ROW_CHANNELS:
        rows = [getattr(row, channel) for row in fragments]
        setattr(result, channel, [value for values in rows for value in values]
                if all(len(values) == len(row.vertices) for values, row in zip(rows, fragments)) else [])
    result.tangents, result.tangent_signs, result.shader_masks = [], [], []
    result.faces, start = [], 0
    for row in fragments:
        result.faces.extend(tuple(int(corner) + start for corner in face) for face in row.faces)
        start += len(row.vertices)
    result.topology_provenance = None
    result.source_vertex_map, result.source_vertex_map_authority, result.source_vertex_offsets = [], "", []
    result.vertex_count, result.face_count = len(result.vertices), len(result.faces)
    return result, fragments


def _joined_part(original, part, others):
    result, fragments = joined_rows(part, others)
    origins = [origin for row in fragments for origin in _origins(original, row)]
    result.source_vertex_map = [origin.direct_parent if origin is not None else -1 for origin in origins]
    if not topology_changed(original, result):
        # A whole part split off and joined again: the file's own records, in their order.
        result.source_vertex_map_authority = original.source_vertex_map_authority
        result.source_vertex_offsets = list(original.source_vertex_offsets)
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
