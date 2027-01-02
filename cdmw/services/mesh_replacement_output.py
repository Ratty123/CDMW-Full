"""Prepare one complete, immutable archive replacement output from a snapshot."""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import copy
from pathlib import PurePosixPath

from cdmw.domain.mesh.export_validation import MeshExportValidationIssue, validate_mesh_export
from cdmw.domain.mesh.replacement import MeshReplacementState, ReplacementFile, bound_part_indices
from cdmw.modding.mesh_importer import MeshRebuildReport, _build_rebuild_report
from cdmw.modding.mesh_parser import parse_mesh
from cdmw.modding.static_mesh_replacer import (
    StaticMeshReplacementOptions, StaticReplacementTransform, StaticSubmeshMapping,
    build_static_mesh_replacement,
)


@dataclass(frozen=True, slots=True)
class MeshReplacementOutput:
    data: bytes
    report: MeshRebuildReport
    companion_files: tuple[ReplacementFile, ...]
    revision: tuple[int, int, int]
    #: What guide creation left out (``GuideBuildReport``), or None when no guides were made.
    guide_report: object = None


def replacement_target_data(snapshot, state):
    """Keep captured archive bytes authoritative; derive approved metadata locally."""
    if state.palette_extension is None:
        return snapshot.original_data
    from cdmw.modding.pac_palette_extension import extend_pac_palette
    data, contract = extend_pac_palette(snapshot.original_data,
        getattr(snapshot.mesh, "interchange_skeleton", None), state.palette_extension.appended_names)
    if contract != state.palette_extension:
        raise ValueError("The captured palette extension no longer matches this target/PAB.")
    return data


def manual_replacement_options(mappings=(), *, removed=()):
    # These defaults are local to Mesh Editor. New Item retains its own fitting.
    return StaticMeshReplacementOptions(
        transform=StaticReplacementTransform(scale_to_original_length=False, alignment_mode="manual"),
        submesh_mappings=list(mappings), removed_target_submesh_indices=list(removed),
        material_mapping_mode="keep_original", strict_static_only=False,
    )


def replacement_source_mesh(mesh, state, original):
    """Invert the displayed skin transform once, using the candidate's weights."""
    if not state.neutral_coordinates:
        return mesh
    if state.neutral_appearance is None:
        raise ValueError("Experimental replacement is missing its neutral coordinate transform.")
    indices = bound_part_indices(mesh, state)
    reference = copy.copy(original)
    reference.submeshes = [None] * len(mesh.submeshes)
    for part in state.parts:
        reference.submeshes[indices[part.part_id]] = original.submeshes[part.target_index]
    reference.lod_levels = [reference.submeshes, *original.lod_levels[1:]] if original.lod_levels else []
    return state.neutral_appearance.to_source(mesh, reference)


def validate_replacement_geometry(mesh, state: MeshReplacementState, original_data: bytes):
    report = validate_mesh_export(
        mesh, exact_output=False, edit_operations=(), requires_edit_operations=False,
        require_operation_source_mapping=False,
    )
    issues = list(report.issues)
    try:
        indices = bound_part_indices(mesh, state)
        from cdmw.modding.static_mesh_output_plan import _STATIC_REPLACEMENT_VERTEX_LIMIT
        for part in state.parts:
            submesh = mesh.submeshes[indices[part.part_id]]
            count = len(getattr(submesh, "vertices", ()) or ())
            if part.included and count > _STATIC_REPLACEMENT_VERTEX_LIMIT:
                # The Mesh Editor writers keep the target's draw-section layout, so a
                # part cannot be split across extra sections the way a complete
                # Archive Browser swap can.
                issues.append(MeshExportValidationIssue(
                    "blocker", "replacement_vertex_limit",
                    f"{submesh.name or part.part_id} has {count:,} vertices; a PAC/PAM draw section holds at most "
                    f"{_STATIC_REPLACEMENT_VERTEX_LIMIT:,}. Decimate it, or split it into parts imported over "
                    "separate target parts."))
        if hashlib.sha256(original_data).hexdigest() != state.base_sha256:
            raise ValueError("Replacement target bytes no longer match the captured archive asset.")
        if str(mesh.path).replace("\\", "/").casefold() != state.target_path.replace("\\", "/").casefold():
            raise ValueError("Replacement target identity changed.")
        targets = [part.target_index for part in state.parts]
        if len(targets) != len(set(targets)) or any(index < 0 for index in targets):
            raise ValueError("Replacement target mapping is invalid or ambiguous.")
        if any(part.material_choice not in {"original", "imported", "existing"} for part in state.parts):
            raise ValueError("Unknown replacement material choice.")
    except ValueError as exc:
        issues.append(MeshExportValidationIssue("blocker", "replacement_mapping", str(exc)))
    return replace(report, issues=tuple(issues))


def _build_replacement_pamlod(mesh, original_data, state, original_target):
    """Use the retained LOD0 writer, then patch the preserved lower-level records."""
    from cdmw.modding.mesh_pamlod_builder import build_pamlod
    from cdmw.modding.static_mesh_runtime_builder import _build_removed_runtime_placeholder_submesh

    original = parse_mesh(original_data, mesh.path)
    requested_levels = mesh.lod_levels or original.lod_levels
    lod0 = copy.copy(mesh)
    lod0.lod_levels = []
    data = build_pamlod(lod0, original_data)
    if len(original.lod_levels) < 2:
        return data
    prepared = parse_mesh(data, mesh.path)
    by_material = {}
    for binding in state.parts:
        material = original_target.submeshes[binding.target_index].material
        if material in by_material:
            raise ValueError(f"Lower LOD material mapping is ambiguous: {material}")
        by_material[material] = binding
    for level_index, (level, requested) in enumerate(zip(prepared.lod_levels[1:], requested_levels[1:], strict=True), 1):
        if len(level) != len(requested):
            raise ValueError(f"Lower LOD {level_index} changed its required section layout.")
        for part_index, (part, desired) in enumerate(zip(level, requested, strict=True)):
            binding = by_material.get(part.material)
            if binding is None:
                raise ValueError(f"Lower LOD material has no target mapping: {part.material}")
            if not binding.included:
                triangle = _build_removed_runtime_placeholder_submesh(original.lod_levels[level_index][part_index])
                # Preserve lower-LOD topology and its indices, collapsing positions
                # into the very same retained tiny triangle used for LOD0.
                part.vertices = [triangle.vertices[index % 3] for index in range(len(part.vertices))]
            else:
                if len(part.vertices) != len(desired.vertices):
                    raise ValueError(f"Lower LOD geometry transfer is unsupported: {part.material}")
                part.vertices = list(desired.vertices)
    result = build_pamlod(prepared, data)
    checked = parse_mesh(result, mesh.path)
    if [len(level) for level in checked.lod_levels] != [len(level) for level in original.lod_levels]:
        raise ValueError("Replacement writer changed the required LOD section layout.")
    return result


def _replacement_lower_lods(original_target, prepared, state):
    """The target's LOD levels with each replaced part's lower levels on its new shape.

    A PAMLOD's lower levels keep their records, so the new LOD0 geometry reaches them
    as a displacement of their positions; their UVs stay the original's. Unchanged and
    removed parts keep their levels here (the writer collapses removed ones).
    """
    from cdmw.modding.mesh_pamlod_builder import transfer_edit_to_lower_parts

    levels = copy.deepcopy(list(original_target.lod_levels))
    if len(levels) < 2 or len(prepared.submeshes) != len(original_target.submeshes):
        return []
    owners: dict[str, list] = {}
    for binding in state.parts:
        owners.setdefault(original_target.submeshes[binding.target_index].material, []).append(binding)
    for binding in state.parts:
        before = original_target.submeshes[binding.target_index]
        after = prepared.submeshes[binding.target_index]
        if not binding.included or len(owners[before.material]) != 1 or list(after.vertices) == list(before.vertices):
            continue
        same_topology = len(after.vertices) == len(before.vertices) and list(after.faces) == list(before.faces)
        for level in levels[1:]:
            transfer_edit_to_lower_parts(before.vertices, after.vertices,
                                         [part for part in level if part.material == before.material],
                                         one_to_one=same_topology)
    return levels


class ClothTransferError(ValueError):
    """The original cloth bindings do not fit the replacement."""


def prepare_replacement_output(snapshot) -> MeshReplacementOutput:
    state = snapshot.replacement_state
    if state is None:
        raise ValueError("This session has no replacement output state.")
    for part in state.parts:
        if part.cloth_rest_mask and not part.cloth_rest_mask_matches_import(state.neutral_appearance):
            raise ValueError("Invalid replacement import placement data.")
    validation = validate_replacement_geometry(snapshot.mesh, state, snapshot.original_data)
    if not validation.ok:
        raise ValueError("; ".join(issue.message for issue in validation.blockers))
    captured_original = snapshot.original_data
    snapshot = replace(snapshot, original_data=replacement_target_data(snapshot, state))
    original = parse_mesh(snapshot.original_data, state.target_path)
    indices = bound_part_indices(snapshot.mesh, state)
    if {part.target_index for part in state.parts} != set(range(len(original.submeshes))):
        raise ValueError("Replacement mappings do not cover the original target sections.")
    if original.format.lower() == "pac":
        fully_excluded = {part.part_id for part in state.parts
                          if part.included and part.excluded_island_faces
                          and len(part.excluded_island_faces) == len(original.submeshes[part.target_index].faces)
                          and set(part.excluded_island_faces) == set(range(len(original.submeshes[part.target_index].faces)))}
        if fully_excluded:
            # An all-degenerate section is omitted by the PAC reader. Use the
            # established whole-part placeholder across LODs, keeping the live
            # island masks and part inclusion untouched for restoration/Undo.
            state = replace(state, parts=tuple(
                replace(part, included=False) if part.part_id in fully_excluded else part
                for part in state.parts))
    displayed = snapshot.mesh
    snapshot = replace(snapshot, mesh=replacement_source_mesh(snapshot.mesh, state, original))
    mappings = [StaticSubmeshMapping(
        part.target_index, original.submeshes[part.target_index].name,
        [indices[part.part_id]] if part.included else [], part.target_index,
    ) for part in state.parts]
    options = manual_replacement_options(mappings, removed=[part.target_index for part in state.parts if not part.included])
    options.global_transform_exempt_source_indices = list(range(len(snapshot.mesh.submeshes)))
    if original.format.lower() == "pamlod":
        from cdmw.modding.static_mesh_runtime_builder import _build_mapped_replacement_mesh
        prepared = _build_mapped_replacement_mesh(original, snapshot.mesh, mappings, options)
        # The editor owns LOD0; the writer keeps the other levels' records, moved
        # onto each replaced part's new shape.
        prepared.lod_levels = _replacement_lower_lods(original, prepared, state)
        data = _build_replacement_pamlod(prepared, snapshot.original_data, state, original)
    else:
        preserved = ()
        original_parts = False
        skin_reference = original
        edited_skin_targets = set()
        edited_vertex_targets = set()
        if original.format.lower() == "pac":
            from cdmw.modding.mesh_pac_builder import (
                _build_pac_in_place, _pac_submesh_channels_unchanged, _patch_exact_pac_skin_weights,
                _require_exact_pac_skin_target,
            )
            from cdmw.modding.mesh_skinning import (
                pac_skin_weights_changed, source_vertex_map_is_target_donor_lineage,
            )
            # The static import builder takes weights from exact donor rows.
            # Retained parts can have authored positions, weights, UVs or normals. Keep
            # their validated channels in the comparison reference, preserve
            # the original LOD records, and patch authored LOD0 lanes below.
            skin_reference = copy.copy(original)
            skin_reference.submeshes = list(original.submeshes)
            for part in state.parts:
                source = original.submeshes[part.target_index]
                edited = snapshot.mesh.submeshes[indices[part.part_id]]
                vertex_channels_changed = (not part.import_positions
                    and len(edited.vertices) == len(source.vertices)
                    and list(edited.faces) == list(source.faces)
                    and any(list(getattr(edited, channel)) != list(getattr(source, channel))
                            for channel in ("vertices", "uvs", "normals")))
                donor_lineage = source_vertex_map_is_target_donor_lineage(source, edited)
                skin_source = source
                if (donor_lineage and len(source.bone_indices) == len(source.vertices)
                        and len(source.bone_weights) == len(source.vertices)):
                    # Hair cuts retain/reorder original records. Compare each
                    # surviving row with its donor before treating it as a
                    # weight edit that requires unchanged topology.
                    skin_source = copy.copy(source)
                    skin_source.bone_indices = [source.bone_indices[int(i)] for i in edited.source_vertex_map]
                    skin_source.bone_weights = [source.bone_weights[int(i)] for i in edited.source_vertex_map]
                skin_changed = pac_skin_weights_changed(skin_source, edited)
                if (part.included and (vertex_channels_changed or
                        (donor_lineage and skin_changed))):
                    checked = edited
                    if edited.source_vertex_stride == 0:
                        # Older drafts omitted stride metadata. The exact patch
                        # still requires every original offset, identity map,
                        # face and palette before accepting this source layout.
                        checked = copy.copy(edited)
                        checked.source_vertex_stride = source.source_vertex_stride
                    _require_exact_pac_skin_target(source, checked, snapshot.original_data,
                                                  submesh_index=part.target_index)
                    target = copy.copy(source)
                    target.bone_indices = edited.bone_indices
                    target.bone_weights = edited.bone_weights
                    if vertex_channels_changed:
                        target.vertices = edited.vertices
                        target.uvs = edited.uvs
                        target.normals = edited.normals
                        edited_vertex_targets.add(part.target_index)
                    skin_reference.submeshes[part.target_index] = target
                    if skin_changed:
                        edited_skin_targets.add(part.target_index)
            original_parts = all(_pac_submesh_channels_unchanged(
                skin_reference.submeshes[part.target_index], snapshot.mesh.submeshes[indices[part.part_id]])
                for part in state.parts)
            preserved = tuple(part.target_index for part in state.parts if part.included and
                _pac_submesh_channels_unchanged(skin_reference.submeshes[part.target_index], snapshot.mesh.submeshes[indices[part.part_id]]))
        hair = getattr(snapshot, "hair_state", None)
        hair_payload = hair.payload if hair is not None else None
        hair_converted = bool(hair_payload is not None and hair_payload.get("converted"))
        hair_has_generated = bool(hair_payload is not None and any(
            lock.get("kind") == "generated" for lock in hair_payload.get("locks", ())
        ))
        hair_all_existing = bool(
            hair_payload is not None
            and not hair_converted
            and not hair_has_generated
            and all(group["mode"] == "existing" for group in hair_payload["groups"])
        )
        preserve_hair_records = (original.format.lower() == "pac" and hair_all_existing
            and all(part.included for part in state.parts)
            and all(len(before.vertices) == len(after.vertices) and before.faces == after.faces
                    and before.uvs == after.uvs and before.bone_indices == after.bone_indices
                    and before.bone_weights == after.bone_weights
                    for before, after in zip(original.submeshes, snapshot.mesh.submeshes, strict=True)))
        if original_parts and all(part.included for part in state.parts):
            # Mod inclusion does not author geometry or skin weights. Restoring
            # all original parts must retain skeletal and cloth guide lanes.
            data = snapshot.original_data
        elif preserve_hair_records:
            # Geometry-only grooming retains the exact skeletal and guide
            # records rather than passing them through a weight writer.
            from cdmw.modding.mesh_pac_builder import build_pac
            data = build_pac(snapshot.mesh, snapshot.original_data)
        elif (original_parts or (original.format.lower() == "pac" and hair_all_existing)):
            from cdmw.modding.mesh_pac_builder import _build_pac_full_rebuild
            from cdmw.modding.mesh_skinning import SOURCE_VERTEX_MAP_TARGET_DONOR
            from cdmw.modding.static_mesh_runtime_builder import _build_removed_runtime_placeholder_submesh
            prepared = copy.deepcopy(skin_reference if original_parts else snapshot.mesh)
            for binding in state.parts:
                index = binding.target_index
                output_index = index if original_parts else indices[binding.part_id]
                part = prepared.submeshes[output_index]
                if not binding.included:
                    placeholder = _build_removed_runtime_placeholder_submesh(original.submeshes[index])
                    # Retain the established hidden-section package contract,
                    # including the donor's skeletal and cloth guide records.
                    placeholder.source_vertex_map = [0] * len(placeholder.vertices)
                    placeholder.source_vertex_map_authority = SOURCE_VERTEX_MAP_TARGET_DONOR
                    placeholder.bone_indices = [original.submeshes[index].bone_indices[0]] * len(placeholder.vertices) if original.submeshes[index].bone_indices else []
                    placeholder.bone_weights = [original.submeshes[index].bone_weights[0]] * len(placeholder.vertices) if original.submeshes[index].bone_weights else []
                    prepared.submeshes[output_index] = placeholder
                elif len(part.source_vertex_map) != len(part.vertices):
                    raise ValueError("Existing hair lost its original vertex record provenance.")
            data = _build_pac_full_rebuild(skin_reference, prepared, snapshot.original_data,
                preserve_original_submesh_indices=preserved,
                preserve_source_skin_record_indices=tuple(range(len(prepared.submeshes))))
        else:
            data, _ = build_static_mesh_replacement(snapshot.original_data, skin_reference, snapshot.mesh, options,
                                                  preserve_original_pac_submesh_indices=preserved)
        if edited_skin_targets or edited_vertex_targets:
            # Preserved sections retain every original LOD record. Patch only
            # the authored LOD0 channels at their final offsets, even if another
            # part's replacement or exclusion moved those records in the file.
            written = parse_mesh(data, state.target_path)
            weighted = copy.copy(written)
            weighted.submeshes = list(written.submeshes)
            for index in edited_skin_targets | edited_vertex_targets:
                source = skin_reference.submeshes[index]
                target = copy.copy(written.submeshes[index])
                if len(target.vertices) != len(source.vertices) or target.faces != source.faces:
                    raise ValueError("Replacement changed an authored vertex-channel part's mapping.")
                if index in edited_skin_targets:
                    target.bone_indices = source.bone_indices
                    target.bone_weights = source.bone_weights
                if index in edited_vertex_targets:
                    target.vertices = source.vertices
                    target.uvs = source.uvs
                    target.normals = source.normals
                weighted.submeshes[index] = target
            if edited_vertex_targets:
                data = _build_pac_in_place(written, weighted, data)
            if edited_skin_targets:
                data = _patch_exact_pac_skin_weights(written, weighted, data, data,
                                                    frozenset(edited_skin_targets))
    transfers = {}
    for part in state.parts:
        if part.included and part.transfer_cloth:
            shown = displayed.submeshes[indices[part.part_id]]
            # The import's own positions, unless an edit in an older draft added or removed vertices.
            # A part something was added to needs them: they tell its own vertices from the others.
            positions = (part.import_positions if part.kept_vertices or part.vertex_sources
                         or len(part.import_positions) == len(shown.vertices) and not part.vertices_renumbered
                         else shown.vertices)
            if part.cloth_rest_mask and positions is part.import_positions:
                # Match in the original bind pose without changing the model,
                # its authored positions for Reset, or any of its skin weights.
                rest = original.submeshes[part.target_index].vertices
                mask = part.cloth_rest_mask
                if len(mask) != len(rest):
                    raise ValueError("Invalid replacement import placement data.")
                positions = [rest[i] if i < len(mask) and mask[i] else point for i, point in enumerate(positions)]
            transfers[part.target_index] = positions, shown.faces, part.kept_vertices, part.vertex_sources
    if transfers:
        from cdmw.modding.pac_cloth_transfer import transfer_pac_cloth_bindings
        try:
            data = transfer_pac_cloth_bindings(snapshot.original_data, data, transfers,
                                               appearance=state.neutral_appearance)
        except ValueError as exc:
            raise ClothTransferError(str(exc)) from exc
    guide_rules = {part.target_index: part.cloth_guides for part in state.parts
                   if part.included and part.cloth_guides is not None}
    guide_report = None
    if guide_rules:
        if original.format.lower() != "pac":
            raise ValueError("Guide creation is supported only for PAC meshes.")
        from cdmw.modding.pac_cloth_guide_builder import create_pac_cloth_guides_with_report
        data, guide_report = create_pac_cloth_guides_with_report(
            data, guide_rules, appearance=state.neutral_appearance)
    cloth_rules = {part.target_index: part.cloth for part in state.parts
                   if part.included and part.cloth is not None}
    if cloth_rules:
        if original.format.lower() != "pac":
            raise ValueError("Cloth influence editing is supported only for PAC meshes.")
        from cdmw.modding.pac_cloth import apply_pac_cloth_rules
        data = apply_pac_cloth_rules(data, cloth_rules, appearance=state.neutral_appearance)
    jiggle_rules = {part.target_index: part.jiggle for part in state.parts
                    if part.included and part.jiggle is not None}
    if jiggle_rules:
        if original.format.lower() != "pac":
            raise ValueError("Jiggle editing is supported only for PAC meshes.")
        from cdmw.modding.pac_jiggle import apply_pac_jiggle_rules
        data = apply_pac_jiggle_rules(data, jiggle_rules, appearance=state.neutral_appearance)
    if getattr(snapshot, "hair_state", None) is not None:
        # New and imported hair drop the donor cloth binding they were cloned with.
        from cdmw.services.mesh_hair_output import apply_hair_physics_paint
        data = apply_hair_physics_paint(data, snapshot)
    island_exclusions = {part.target_index: part.excluded_island_faces for part in state.parts
                         if part.included and part.excluded_island_faces}
    if island_exclusions:
        if original.format.lower() != "pac":
            raise ValueError("Islands can only be left out of .pac models opened from the game, at LOD0.")
        from cdmw.modding.mesh_islands import apply_pac_island_exclusions
        data = apply_pac_island_exclusions(data, snapshot.original_data, island_exclusions)
    model_volumes = next((edit for edit in state.collision_edits if edit.source == "model"), None)
    if model_volumes is not None:
        if original.format.lower() != "pac":
            raise ValueError("Collision volume edits are supported only for PAC meshes.")
        from cdmw.modding.collision_volume_edit import apply_pac_volume_edit
        data = apply_pac_volume_edit(data, model_volumes)
    if state.weapon_collisions:
        from cdmw.modding.pac_weapon_collisions import create_weapon_colliders
        data = create_weapon_colliders(data)
    parsed = parse_mesh(data, state.target_path)
    if state.palette_extension is not None:
        from cdmw.modding.pac_palette_extension import validate_palette_extension
        validate_palette_extension(captured_original, data, snapshot.mesh.interchange_skeleton, state.palette_extension)
    if not parsed.submeshes or len(parsed.submeshes) != len(original.submeshes):
        raise ValueError("Replacement writer changed the required target section layout.")
    final_report = validate_mesh_export(parsed, exact_output=False, edit_operations=(), requires_edit_operations=False)
    if not final_report.ok:
        raise ValueError("Rebuilt replacement is invalid: " + "; ".join(i.message for i in final_report.blockers))
    files = list(state.companion_files)
    if state.part_extension is not None:
        # A new part has a material wrapper of its own, also when nothing else changed the file.
        from cdmw.services.mesh_replacement_materials import captured_sidecar
        sidecar = captured_sidecar(state)
        if sidecar is not None and all(file.path.casefold() != sidecar.path.casefold() for file in files):
            files.append(sidecar)
    # Colours first: the translucency, glow and glass bakes below read the edited tints.
    if any(part.material_colours for part in state.parts):
        from cdmw.services.mesh_material_colours import build_material_colour_files
        files = list(build_material_colour_files(state, original, files))
    if any(part.translucency is not None for part in state.parts):
        from cdmw.services.mesh_translucency import build_translucency_files
        files = list(build_translucency_files(state, original, files))
    if any(part.emission is not None for part in state.parts):
        from cdmw.services.mesh_emission import build_emission_files
        files = list(build_emission_files(state, original, files))
    if any(part.shader_controls is not None for part in state.parts):
        from cdmw.services.mesh_shader_controls import build_shader_control_files
        files = list(build_shader_control_files(state, original, files))
    if any(part.physics_profiles for part in state.parts):
        from cdmw.services.mesh_physics_profile_output import build_physics_profile_files
        files = list(build_physics_profile_files(state, original, files))
    if any(edit.source != "model" for edit in state.collision_edits):
        from cdmw.services.mesh_collision_volumes import build_collision_volume_files
        files = list(build_collision_volume_files(state, files))
    if original.format.lower() == "pam":
        paired_path = str(PurePosixPath(state.target_path).with_suffix(".pamlod"))
        paired = next((file for file in state.dependencies if file.path.casefold() == paired_path.casefold()), None)
        if paired is not None:
            from cdmw.modding.mesh_pamlod_builder import transfer_pam_edit_to_pamlod_mesh, build_pamlod
            try:
                lod_mesh = transfer_pam_edit_to_pamlod_mesh(parsed, snapshot.original_data, paired.data, paired.path)
                original_lod = parse_mesh(paired.data, paired.path)
                by_material = {}
                for part in state.parts:
                    material = original.submeshes[part.target_index].material
                    if material in by_material:
                        raise ValueError(f"Paired LOD material mapping is ambiguous: {material}")
                    by_material[material] = part
                for level_index, (level, original_level) in enumerate(zip(lod_mesh.lod_levels, original_lod.lod_levels, strict=True)):
                    for index, lod_part in enumerate(level):
                        binding = by_material.get(lod_part.material)
                        if binding is None:
                            raise ValueError(f"Paired LOD material has no target mapping: {lod_part.material}")
                        current = snapshot.mesh.submeshes[indices[binding.part_id]]
                        baseline = original.submeshes[binding.target_index]
                        if not binding.included and level_index == 0:
                            from cdmw.modding.static_mesh_runtime_builder import _build_removed_runtime_placeholder_submesh
                            level[index] = _build_removed_runtime_placeholder_submesh(original_level[index])
                        elif list(current.vertices) == list(baseline.vertices) and list(current.faces) == list(baseline.faces):
                            level[index] = original_level[index]
                lod_mesh.submeshes = lod_mesh.lod_levels[0]
                lod_data = _build_replacement_pamlod(lod_mesh, paired.data, state, original)
                checked_lod = parse_mesh(lod_data, paired.path)
                if len(checked_lod.submeshes) != len(original_lod.submeshes):
                    raise ValueError("Paired LOD writer changed the required section layout.")
            except Exception as exc:
                raise ValueError(f"Required companion {paired.path} could not be rebuilt: {exc}") from exc
            files.append(replace(paired, data=lod_data))
    seen = {state.target_path.casefold()}
    for file in files:
        path = PurePosixPath(file.path.replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts or ":" in str(path) or not file.data:
            raise ValueError(f"Invalid replacement companion: {file.path}")
        if str(path).casefold() in seen:
            raise ValueError(f"Duplicate replacement companion: {file.path}")
        seen.add(str(path).casefold())
    report = _build_rebuild_report(parsed, snapshot.original_data, data, validation_status="passed", output_path="", original_mesh=original)
    report = replace(report, export_snapshot={
        "session_id": snapshot.session_id, "mesh_revision": snapshot.mesh_revision,
        "replacement_revision": state.revision, "policy": "replacement_game_asset",
        "files": [{"path": f.path, "sha256": hashlib.sha256(f.data).hexdigest()} for f in files],
    })
    return MeshReplacementOutput(data, report, tuple(files), (snapshot.mesh_revision, snapshot.native_edit_revision, snapshot.material_generation),
                                 guide_report)
