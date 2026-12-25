"""Worker-owned island discovery and reversible PAC output inclusion."""

from __future__ import annotations

from dataclasses import replace

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.mesh.replacement import bound_part_indices
from cdmw.modding.mesh_islands import mesh_islands
from cdmw.services.mesh_replacement_import import (
    initial_replacement_state, mesh_with_part_ids, commit_replacement,
)


def island_ui_state(authoring, replacement):
    session = authoring.shadow_service._session(authoring.shadow_session_id)
    mesh = session.working_mesh
    selection = session.selection
    selected = set(selection.source_indices)
    for mapping in (selection.vertex_map(), selection.edge_map(), selection.face_map()):
        selected.update(mapping)
    selected = sorted(index for index in selected if 0 <= index < len(mesh.submeshes))
    if selected:
        authoring.mesh_island_focus = tuple(selected)
    else:
        selected = [index for index in authoring.mesh_island_focus if index < len(mesh.submeshes)]
    bindings = {part.target_index: part for part in session.replacement_state.parts} if session.replacement_state else {}
    cache = authoring.mesh_island_cache
    morph = authoring.shadow_service._morph_sessions.get(session.session_id)
    fit_topology = getattr(morph, 'topology_mesh', None)
    fit_state = getattr(morph, 'state', None)
    fitting = set(fit_state.refit.garment_submesh_indices) if fit_state else set()
    authoring.state_cache.observe(session)
    rows, fit_rows, color_faces = [], [], []
    reason = replacement['reason']
    if session.mesh_format != 'pac':
        reason = "Include works on .pac models opened from the game. You can still select and view islands."
    elif session.hair_state is not None:
        reason = 'Finish the hair workflow before changing island output.'
    elif replacement.get('blocked_by') == 'morph_refit':
        reason = 'Finish Morph & Refit, then choose Start next edit pass to change island inclusion.'
    elif session.output_policy == 'free_edit_rebuild':
        reason = 'Include requires Exact PAC output. Free Edit exports OBJ; select an island and use Delete to edit its geometry.'
    authoritative = authoring.authoritative_service._session(authoring.authoritative_session_id)
    source_parts = authoritative.base_mesh.submeshes if authoritative.base_mesh_is_original_parse else None
    for index, part in enumerate(mesh.submeshes):
        raise_if_cancelled(authoring._cancel_event)
        # Islands join coincident positions as well as indexed edges. A geometry
        # revision therefore invalidates seam connectivity even without topology
        # changes; selection and output inclusion keep the discovered groups.
        signature = authoring.state_cache.geometry_revision, id(part), id(fit_topology), len(part.vertices), len(part.faces)
        cached = cache.get(index)
        if cached is None or cached[0] != signature:
            # Fit overrides address the neutral islands. A live preview must not
            # rename them when fitted surfaces touch or material seams move.
            island_source = (fit_topology.submeshes[index]
                             if fit_topology is not None and index < len(fit_topology.submeshes) else part)
            groups = mesh_islands(island_source, stop_event=authoring._cancel_event)
            # Dense source-face identities are shared by the viewport and the
            # selected-Part list. Discovery and this cache stay worker-owned.
            roots = [0] * len(island_source.faces)
            for faces in groups:
                for offset, face in enumerate(faces):
                    if offset % 4096 == 0:
                        raise_if_cancelled(authoring._cancel_event)
                    roots[face] = faces[0]
            # Reopen Edit can start from accepted geometry, so its shadow base
            # is not necessarily the original PAC that owns island face IDs.
            source_topology = source_parts is None or (
                len(mesh.submeshes) == len(source_parts)
                and len(part.vertices) == len(source_parts[index].vertices)
                and part.faces == source_parts[index].faces)
            cache[index] = signature, groups, source_topology, tuple(roots)
        else:
            groups = cached[1]
            source_topology = cached[2]
        color_faces.append(cache[index][3])
        if index in fitting:
            fit_rows.append({'index': index, 'name': part.name,
                             'islands': [{'faces': list(faces)} for faces in groups]})
        if index not in selected:
            continue
        binding = bindings.get(index)
        excluded = set(binding.excluded_island_faces) if binding else set()
        part_reason = reason
        if not part_reason and binding and binding.import_positions:
            part_reason = 'Finish the imported PAC, then choose Start next edit pass before changing island inclusion.'
        if not part_reason and binding and not binding.included:
            part_reason = 'Include this part in the mod before changing its islands.'
        if not part_reason and not source_topology:
            part_reason = 'Finish the modified PAC, then choose Start next edit pass before changing island inclusion.'
        part_id = next((row['id'] for row in replacement['parts'] if row['index'] == index), '')
        rows.append({'index': index, 'part_id': part_id, 'name': part.name,
                     'available': not part_reason, 'reason': part_reason,
                     'islands': [{'id': f'{index}:{faces[0]}', 'faces': list(faces),
                                  'included': not bool(excluded.intersection(faces))}
                                 for faces in groups]})
    # One current entry per part; no unbounded retention of old mesh versions.
    for index in set(cache).difference(range(len(mesh.submeshes))):
        del cache[index]
    return {'parts': rows, 'fit_parts': fit_rows, 'join_seams': True, 'color_faces': color_faces}


def set_island_inclusion(authoring, snapshot, args, *, entry=None, dependencies=(), stop_event=None):
    allowed = {'part_id', 'faces', 'included', '_archive_entry', '_archive_dependencies'}
    if set(args).difference(allowed) or type(args.get('included')) is not bool:
        raise ValueError('Invalid island inclusion request.')
    session = authoring.shadow_service._session(snapshot.session_id)
    if snapshot.mesh.format.lower() != 'pac' or session.lod_index != 0:
        raise ValueError("Islands can only be left out of .pac models opened from the game, at LOD0.")
    if snapshot.hair_state is not None:
        raise ValueError('Finish the hair workflow before changing island output.')
    state = snapshot.replacement_state or initial_replacement_state(snapshot, entry, dependencies)
    part = next((part for part in state.parts if part.part_id == args.get('part_id')), None)
    if part is None or not part.included:
        raise ValueError('Choose a valid included part before changing islands.')
    if part.import_positions:
        raise ValueError('Finish the imported PAC, then choose Start next edit pass before changing island inclusion.')
    candidate = mesh_with_part_ids(snapshot, state)
    current = candidate.submeshes[bound_part_indices(candidate, state)[part.part_id]]
    values = args.get('faces')
    if (not isinstance(values, list) or not values or len(values) > len(current.faces)
            or any(type(v) is not int or not 0 <= v < len(current.faces) for v in values)
            or len(set(values)) != len(values)):
        raise ValueError('Choose valid island faces from the current part.')
    selected = set(values)
    groups = mesh_islands(current, stop_event=stop_event)
    if any(selected.intersection(group) and not selected.issuperset(group) for group in groups):
        raise ValueError('Select whole mesh islands before changing their output inclusion.')
    excluded = set(part.excluded_island_faces)
    if args['included']:
        excluded.difference_update(selected)
    else:
        excluded.update(selected)
    if excluded == set(part.excluded_island_faces):
        return authoring.shadow_service.session_view(snapshot.session_id)
    from cdmw.modding.mesh_parser import parse_mesh
    original = parse_mesh(snapshot.original_data, state.target_path).submeshes[part.target_index]
    if current.faces != original.faces or len(current.vertices) != len(original.vertices):
        raise ValueError('Finish the modified PAC, then choose Start next edit pass before changing island inclusion.')
    next_state = replace(state, revision=state.revision + 1, parts=tuple(
        replace(value, excluded_island_faces=tuple(sorted(excluded))) if value.part_id == part.part_id else value
        for value in state.parts))
    return commit_replacement(authoring.shadow_service, snapshot, candidate, next_state,
        label='Restore mesh island' if args['included'] else 'Exclude mesh island', stop_event=stop_event)
