"""Copies of geometry in a session that has imported, left out or set up a part.

That output names every part of the game file once, so it cannot hold a part of its own
for a copy. The copy goes straight into the part it was made from, selected, the way
Finish writes the parts made in an ordinary edit.
"""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

from cdmw.domain.mesh.editing import MeshEditCommand, MeshEditSelection
from cdmw.services.mesh_import_vertex_sources import followed_state, renumbered_import_state
from cdmw.services.mesh_service_payloads import REPORT_VERTEX_SOURCES
from cdmw.services.mesh_single_file_rebuild import folded_snapshot, joined_rows, refuse_oversized_parts

COPYING_ACTIONS = frozenset({"duplicate", "mirror"})
SEPARATE_REFUSAL = (
    "Create Part is not possible here. After an import, or after you leave out or set up a part, "
    "every part has to stay one of the game file's own. Use Split to detach the faces inside their part."
)


def join_added_parts(snapshot, base, chosen_parts=()):
    """``snapshot`` with every part made while editing written into the file part it came from.

    ``base`` is the mesh the session opened with, and ``chosen_parts`` are the indices of
    the parts that the command is about.
    """
    if len(snapshot.mesh.submeshes) <= len(base.submeshes):
        return snapshot
    for index in chosen_parts:
        if len(base.submeshes) <= index < len(snapshot.mesh.submeshes):
            raise ValueError(
                f"'{snapshot.mesh.submeshes[index].name}' is saved inside the part it was made from. "
                "Choose that part instead, or delete this one.")
    joined, refusal = folded_snapshot(replace(snapshot, base_mesh=base, rebuild_refused_parts=True))
    if refusal:
        raise ValueError(refusal)
    return replace(joined, base_mesh=snapshot.base_mesh)


def layers_for_parts(session, part_count: int) -> dict[str, object]:
    """The commit options that keep the layers right for a model of ``part_count`` parts.

    Parts made while editing were joined into the file's own and leave their layer. New
    parts of the model go into the Base mesh layer.
    """
    known = {index for layer in session.geometry_layers for index in layer.submesh_indices}
    own = min(len(session.base_mesh.submeshes), part_count)
    added = tuple(range(own, part_count))
    if not known or (not added and max(known) < own):
        return {}
    layers = tuple(
        replace(layer, submesh_indices=(*(index for index in layer.submesh_indices if index < own),
                                        *(added if layer.base else ())))
        for layer in session.geometry_layers)
    layers = tuple(layer for layer in layers if layer.base or layer.submesh_indices)
    active = session.active_geometry_layer_id
    return {
        "geometry_layers": layers,
        "active_geometry_layer_id": active if any(layer.layer_id == active for layer in layers) else "base",
        "geometry_layer_copy_counter": session.geometry_layer_copy_counter,
    }


def copy_inside_parts(service, session_id: str, command: MeshEditCommand):
    """Run Duplicate or Mirror and leave the copy, selected, in the part it was made from."""
    from cdmw.services.mesh_replacement_import import commit_replacement

    snapshot = service.capture_export_snapshot(session_id)
    selection = command.selection
    count = len(snapshot.mesh.submeshes)
    chosen = sorted(index for index in {*selection.source_indices, *selection.vertex_map(), *selection.edge_map(),
                                        *selection.face_map()} if 0 <= index < count)
    refuse_oversized_parts(snapshot.mesh, command.action, chosen, selection, lambda index: index)
    result, edited, _selection, sources = _edited_copy(service, snapshot, command)
    copies = edited.submeshes[count:]
    if not copies:
        return result
    # The core adds one part for each chosen part that has something to copy, in their order.
    owners = [index for index in chosen
              if any(copy.name.startswith(snapshot.mesh.submeshes[index].name) for copy in copies)]
    if len(owners) != len(copies):
        raise ValueError(f"{command.label} could not tell which part each copy belongs to. Select one part at a time.")
    candidate, faces, joined = edited, {}, {}
    candidate.submeshes = list(snapshot.mesh.submeshes)
    for index, (owner, added) in enumerate(zip(owners, copies), count):
        part = candidate.submeshes[owner]
        if index in sources:
            joined[owner] = [*([(vertex, 1.0)] for vertex in range(len(part.vertices))), *sources[index]]
        candidate.submeshes[owner] = joined_rows(part, [added])[0]
        faces[owner] = range(len(part.faces), len(part.faces) + len(added.faces))
    if candidate.lod_levels:
        candidate.lod_levels = [candidate.submeshes, *candidate.lod_levels[1:]]
    return commit_replacement(
        service, snapshot, candidate, _followed(snapshot, candidate, joined), label=command.label,
        selection=MeshEditSelection.from_maps(faces_by_submesh=faces))


def edit_cloth_parts(service, session_id: str, command: MeshEditCommand):
    """Run an edit that may add or remove vertices of an imported part, and keep its cloth on them.

    The output is built before anything changes, so an edit its cloth cannot follow is
    refused here instead of at Finish.
    """
    from cdmw.services.mesh_replacement_import import commit_replacement

    snapshot = service.capture_export_snapshot(session_id)
    result, edited, selection, sources = _edited_copy(service, snapshot, command)
    if len(edited.submeshes) != len(snapshot.mesh.submeshes):
        raise ValueError(SEPARATE_REFUSAL)
    if all(list(old.vertices) == list(new.vertices) and list(old.faces) == list(new.faces)
           and list(old.uvs) == list(new.uvs)
           for old, new in zip(snapshot.mesh.submeshes, edited.submeshes)):
        return result
    return commit_replacement(service, snapshot, edited, _followed(snapshot, edited, sources), label=command.label,
                              selection=selection)


def _edited_copy(service, snapshot, command: MeshEditCommand):
    """What ``command`` gives on a copy of the mesh.

    Its result, the mesh, the selection, and for each edited part the earlier vertices that
    each of its vertices was made of.
    """
    from cdmw.services.mesh_service import MeshService

    scratch = MeshService(max_history=1, max_history_bytes=service.max_history_bytes)
    scratch_id = f"{snapshot.session_id}:copy:{uuid4()}"
    scratch.open_edit_session(snapshot.mesh, session_id=scratch_id, mode="edit", load_layer_project=False)
    try:
        result = scratch.apply_command(
            scratch_id, replace(command, params={**command.params, REPORT_VERTEX_SOURCES: True}))
        sources = scratch._session(scratch_id).native_editor_vertex_sources
        return (result, scratch.working_mesh(scratch_id, clone=True),
                scratch.session_view(scratch_id).selection, sources)
    finally:
        scratch.close_edit_session(scratch_id, force_without_saving=True)


def _followed(snapshot, edited, sources):
    """The next output state, with the cloth of each edited part on its new vertices."""
    state = replace(snapshot.replacement_state, revision=snapshot.replacement_state.revision + 1)
    counts = ([(len(part.vertices), len(part.faces)) for part in mesh.submeshes] for mesh in (snapshot.mesh, edited))
    return renumbered_import_state(snapshot.mesh, followed_state(snapshot.mesh, edited, state, sources), *counts)
