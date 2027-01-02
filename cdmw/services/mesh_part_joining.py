"""Join geometry onto a game part that stays.

Both keep the number of parts; ``mesh_new_parts`` adds to it instead.
**Add to this part** keeps what an imported model's target already holds. **Combine
parts** moves parts of the same model into one of them and frees the others for a
later import. The part that stays keeps its material, options and moving cloth.
"""

from __future__ import annotations

from dataclasses import replace

from cdmw.domain.mesh.cloth import PacClothRule
from cdmw.domain.mesh.replacement import PART_ID_ATTRIBUTE, bound_part_indices
from cdmw.modding.mesh_deformer import compact_orphan_vertices, copy_extra_submesh_attrs
from cdmw.modding.mesh_totals import refresh_mesh_totals
from cdmw.modding.mesh_parser import parse_mesh
from cdmw.modding.static_mesh_clone import _clone_submesh_fast
from cdmw.modding.static_mesh_runtime_builder import (
    _build_removed_runtime_placeholder_submesh, _merge_source_submeshes,
)

JOIN_NEEDS_PAC = "Adding to a part and combining parts work on .pac models only."
JOIN_NEEDS_NO_HAIR = "Adding to a part and combining parts are not available while Hair Tools is in use."


def join_refusal(mesh_format, hair_state) -> str:
    """Why parts of this model cannot be joined, or ""."""
    # A PAM's or PAMLOD's distance models keep their own records, so a joined piece
    # would be missing from them. A rebuilt PAC part has the same mesh at every LOD.
    if str(mesh_format or "").lower() != "pac":
        return JOIN_NEEDS_PAC
    return JOIN_NEEDS_NO_HAIR if hair_state is not None else ""


def moves_with_cloth(binding, cloth_target_ids) -> bool:
    """Whether the part is cloth in the output as it stands."""
    if binding.cloth_guides is not None or binding.transfer_cloth:
        return True
    if binding.part_id not in cloth_target_ids or binding.cloth == PacClothRule(0.0):
        return False
    return not binding.source_part_ids or binding.cloth is not None


def _exported_geometry(part, excluded_faces):
    """A copy without the triangles that Mesh islands leaves out of the mod."""
    result = _clone_submesh_fast(part)
    copy_extra_submesh_attrs(part, result)
    if excluded_faces:
        excluded = set(excluded_faces)
        result.faces = [face for index, face in enumerate(result.faces) if index not in excluded]
        compact_orphan_vertices(result, recompute_normals=False)
    return result


def _padded(values, before, after, blank):
    values = list(values or ())
    return values + [blank] * (after - before) if len(values) == before else []


def join_onto(binding, kept, added, *, original, cloth_target_ids, source_part_ids):
    """``kept`` with the ``added`` parts' geometry behind its own, and its new binding.

    ``original`` is the same part of the archive model in the editor's coordinates.
    Its vertices, not edited ones, find the cloth bindings of a part that still has them.
    """
    if binding.cloth_guides is not None:
        raise ValueError(f"{kept.name or binding.part_id} has new cloth guides, which would also move what you join to it. "
                         "Restore its cloth under Physics > Cloth first.")
    base = _exported_geometry(kept, binding.excluded_island_faces)
    joined = _merge_source_submeshes([base, *added], base)
    copy_extra_submesh_attrs(base, joined)
    before, after = len(base.vertices), len(joined.vertices)
    for name, blank in (("cloth_paint", 0.0), ("cloth_pin", False)):
        if getattr(base, name, None):
            setattr(joined, name, _padded(getattr(base, name), before, after, blank))
    setattr(joined, PART_ID_ATTRIBUTE, binding.part_id)
    frame, normals = base.vertices, joined.normals
    own, rest_mask, sources = binding.kept_vertices or before, b"", ()
    if binding.import_positions:
        if binding.vertex_sources:
            # The joined geometry goes behind the import that the part's vertices still name.
            frame, own = binding.import_positions, binding.kept_vertices or len(binding.import_positions)
            normals = (*(binding.import_normals or [(0.0, 1.0, 0.0)] * len(frame)), *joined.normals[before:])
            sources = (*binding.vertex_sources,
                       *(((len(frame) + place, 1.0),) for place in range(after - before)))
            rest_mask = binding.cloth_rest_mask
        elif len(binding.import_positions) == before and not binding.vertices_renumbered:
            frame = binding.import_positions
            # The mask indexes this exact import frame. After a topology
            # change, project the kept geometry from its current positions.
            rest_mask = binding.cloth_rest_mask
        elif binding.kept_vertices and binding.transfer_cloth:
            # An older draft does not say where the rigid suffix of a previous join
            # begins after an edit. Its old boundary could give cloth to rigid additions.
            raise ValueError(f"Part topology no longer belongs to its source: {kept.name or binding.part_id}")
    elif len(original.vertices) == len(kept.vertices):
        if binding.part_id in cloth_target_ids:
            frame = _exported_geometry(original, binding.excluded_island_faces).vertices
    positions = (*frame, *(vertex for part in added for vertex in part.vertices))
    if len(sources or positions) != after or len(normals) != len(positions):
        raise ValueError(f"The geometry joined to {kept.name or binding.part_id} is incomplete.")
    return joined, replace(
        binding, included=True, excluded_island_faces=(),
        source_part_ids=tuple(dict.fromkeys((binding.part_id, *binding.source_part_ids, *source_part_ids))),
        import_positions=tuple(tuple(float(value) for value in vertex) for vertex in positions),
        import_normals=tuple(tuple(float(value) for value in normal) for normal in normals),
        transfer_cloth=moves_with_cloth(binding, cloth_target_ids),
        kept_vertices=own, cloth_rest_mask=rest_mask, vertex_sources=sources,
        vertices_renumbered=False,
    )


def _freed(part):
    """What an emptied part holds until something is imported over it."""
    placeholder = _build_removed_runtime_placeholder_submesh(part)
    donor = placeholder.source_vertex_map[0]
    copy_extra_submesh_attrs(part, placeholder)
    placeholder.source_vertex_map = []
    if len(part.bone_indices) == len(part.vertices) == len(part.bone_weights) and part.vertices:
        placeholder.bone_indices = [part.bone_indices[donor]] * 3
        placeholder.bone_weights = [part.bone_weights[donor]] * 3
    for name in ("cloth_paint", "cloth_pin"):
        if getattr(placeholder, name, None):
            setattr(placeholder, name, [])
    return placeholder


def compose_combined(snapshot, state, keep_id, part_ids):
    """Move the ``part_ids`` into ``keep_id`` and empty them. Returns the mesh and state."""
    from cdmw.services.mesh_replacement_import import _pac_parts_with_cloth_bindings, mesh_with_part_ids

    refusal = join_refusal(snapshot.mesh.format, snapshot.hair_state)
    if refusal:
        raise ValueError(refusal)
    bindings = {part.part_id: part for part in state.parts}
    moved = tuple(dict.fromkeys(str(key) for key in part_ids if str(key) != keep_id))
    if keep_id not in bindings or not moved or not set(moved).issubset(bindings):
        raise ValueError("Choose the part to keep and at least one other part to combine with it.")
    candidate = mesh_with_part_ids(snapshot, state)
    indices = bound_part_indices(candidate, state)
    cloth_indices = _pac_parts_with_cloth_bindings(snapshot.original_data, strict=True)
    cloth = frozenset(part.part_id for part in state.parts if part.target_index in cloth_indices)
    for key in (keep_id, *moved):
        name = candidate.submeshes[indices[key]].name or key
        if not bindings[key].included:
            raise ValueError(f"{name} is left out of the mod. Tick Include first, or combine the parts without it.")
        if key != keep_id and moves_with_cloth(bindings[key], cloth):
            raise ValueError(f"{name} moves with cloth physics, which it would lose in another part. "
                             "Keep that part and combine the others into it.")
    original = parse_mesh(snapshot.original_data, state.target_path)
    if state.neutral_coordinates:
        original = state.neutral_appearance.to_neutral(original)
    binding = bindings[keep_id]
    added = [_exported_geometry(candidate.submeshes[indices[key]], bindings[key].excluded_island_faces)
             for key in moved]
    candidate.submeshes[indices[keep_id]], bindings[keep_id] = join_onto(
        binding, candidate.submeshes[indices[keep_id]], added,
        original=original.submeshes[binding.target_index], cloth_target_ids=cloth, source_part_ids=moved)
    for key in moved:
        candidate.submeshes[indices[key]] = _freed(candidate.submeshes[indices[key]])
        bindings[key] = replace(bindings[key], included=False, excluded_island_faces=(),
                                import_positions=(), import_normals=None, transfer_cloth=False, kept_vertices=0,
                                cloth_rest_mask=b"", vertex_sources=(), vertices_renumbered=False)
    refresh_mesh_totals(candidate)
    return candidate, replace(state, revision=state.revision + 1,
                              parts=tuple(bindings[part.part_id] for part in state.parts))


def combine_parts(service, snapshot, keep_id, part_ids, *, entry=None, dependencies=(), stop_event=None):
    from cdmw.services.mesh_replacement_import import commit_replacement, initial_replacement_state

    state = snapshot.replacement_state or initial_replacement_state(snapshot, entry, dependencies)
    candidate, state = compose_combined(snapshot, state, str(keep_id or ""), part_ids)
    return commit_replacement(service, snapshot, candidate, state, label="Combine parts", stop_event=stop_event)
