"""Keep an imported part's cloth on its vertices while edits add and remove them.

An import that keeps the original cloth finds its bindings at the import's own positions,
so moving or sculpting it later does not slide it between cloth guides. Geometry joined
onto such a part stays rigid. Both are told by a vertex's place in the import. After an
edit that adds or removes vertices, ``ReplacementPart.vertex_sources`` names, for each
vertex the part has now, the import's vertices it was made of.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from cdmw.domain.mesh.replacement import PART_ID_ATTRIBUTE, VertexSources, bound_part_indices


def composed_sources(known: VertexSources, edit: Sequence[Sequence[tuple[int, float]]]) -> VertexSources:
    """``edit`` names the vertices before it; the result names those that ``known`` names."""
    rows = []
    for sources in edit:
        weights: dict[int, float] = {}
        for vertex, weight in sources:
            for source, share in known[vertex] if known else ((vertex, 1.0),):
                weights[source] = weights.get(source, 0.0) + weight * share
        rows.append(tuple(sorted(weights.items())))
    return tuple(rows)


def followed_state(before, after, state, edits: Mapping[int, Sequence[Sequence[tuple[int, float]]]]):
    """``state`` for ``after``, an edit of ``before`` that may have added or removed vertices.

    ``edits`` holds, for a part's index, the earlier vertices each of its new ones was made of.
    """
    indices = bound_part_indices(before, state)
    parts = []
    for binding in state.parts:
        index = indices[binding.part_id]
        old, new = before.submeshes[index], after.submeshes[index]
        if not binding.transfer_cloth or (
                not binding.vertex_sources and len(binding.import_positions) != len(old.vertices)):
            pass  # rigid, or edited in an older draft that did not follow the vertices
        elif index in edits:
            if len(edits[index]) != len(new.vertices):
                raise ValueError(f"The cloth of {old.name or binding.part_id} cannot follow this edit.")
            binding = replace(binding, vertex_sources=composed_sources(binding.vertex_sources, edits[index]))
        elif len(old.vertices) != len(new.vertices):
            raise ValueError(f"The cloth of {old.name or binding.part_id} cannot follow this edit.")
        parts.append(binding)
    return replace(state, parts=tuple(parts))


def renumbered_import_state(mesh, state, before, after):
    """``state`` after an edit, with the imported parts marked whose vertex count it changed.

    ``before`` and ``after`` hold each part's (vertices, faces). Reset Placement puts the
    import back by a vertex's place, which the marked parts no longer keep. New parts go
    behind the others; a removed one shifts them, so then every import is marked.
    """
    if (state is None or before is None
            or not any(part.import_positions and not part.vertices_renumbered for part in state.parts)):
        return state
    changed = {getattr(mesh.submeshes[index], PART_ID_ATTRIBUTE, "")
               for index, (old, new) in enumerate(zip(before, after)) if old[0] != new[0]}
    removed = len(after) < len(before)
    parts = tuple(replace(part, vertices_renumbered=True)
                  if part.import_positions and (removed or part.part_id in changed)
                  else part for part in state.parts)
    return state if parts == state.parts else replace(state, parts=parts)


def cloth_follows_edit(session, command) -> bool:
    """Whether ``command`` is about a part whose cloth has to follow added or removed vertices."""
    state, selection = session.replacement_state, command.selection
    chosen = {*selection.source_indices, *selection.vertex_map(), *selection.edge_map(), *selection.face_map()}
    indices = bound_part_indices(session.working_mesh, state)
    return any(part.transfer_cloth and indices[part.part_id] in chosen for part in state.parts)
