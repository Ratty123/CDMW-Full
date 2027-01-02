"""Detached prepare and narrow atomic commit for imported mesh replacements."""

from __future__ import annotations

import copy
import hashlib
import sys
from dataclasses import dataclass
from collections.abc import Sequence
from pathlib import Path

from cdmw.services.mesh_package_return import returned_onto_edited_mesh
from cdmw.services.mesh_morph_file_data import ProfileFileData

from cdmw.domain.mesh import MeshObjectTransformState
from cdmw.domain.mesh.authoring_capability import MeshOutputPolicy, output_policy_state
from cdmw.domain.mesh.replacement import MeshReplacementState, PART_ID_ATTRIBUTE
from cdmw.modding.mesh_interchange_identity import is_companion_return, recover_returned_vertex_splits
from cdmw.modding.mesh_obj_importer import with_source_lod_identity
from cdmw.modding.mesh_parser import ParsedMesh
from cdmw.services.mesh_new_parts import source_for_state, use_replacement_state
from cdmw.services.mesh_single_file_rebuild import (
    export_base_mesh,
    parts_differ,
    session_rebuilds_parts,
    validate_output,
)
from cdmw.services.mesh_service_history import _active_native_history_indices
from cdmw.services.mesh_service_state import (
    MeshPreparedWorkingMeshReplacement,
    _MeshEditSession,
    _MeshHistorySnapshot,
    _MeshMorphSessionState,
)


def _service_call(name: str, *args: object, **kwargs: object) -> object:
    return getattr(sys.modules["cdmw.services.mesh_service"], name)(*args, **kwargs)


def _session_return_base(
    base_mesh: ParsedMesh,
    current_mesh: ParsedMesh,
    returned_mesh: ParsedMesh,
    session_operations: Sequence[object],
    *,
    lod_index: int = 0,
) -> tuple[ParsedMesh, ParsedMesh] | None:
    """Rebuild a package return onto the session's edits, not the open-time parse.

    A companion return names every same-count channel it carries except skin
    weights, which it names only when they differ from the exported rows. The
    session's own edits for channels it does not name (Adjust Weight, tangents,
    visibility, material assignments) are copied from the current working mesh
    into a copy of the source, and their operations are kept beside the
    returned ones. Returns None when the session has no same-count edits to
    carry, so the return rebuilds onto the source as before.
    """

    from cdmw.domain.mesh.operations import (
        TOPOLOGY_MESH_EDIT_OPERATIONS,
        mesh_edit_operation_changed_channel,
        mesh_edit_operations_from_dicts,
    )
    from cdmw.modding.mesh_edit_ops import _MATERIAL_ROUTE_ATTRS
    from cdmw.modding.mesh_importer import _copy_operation_channel, _has_topology_contract

    returned_operations = mesh_edit_operations_from_dicts(
        getattr(returned_mesh, "_cdmw_edit_operations", ()) or ()
    )
    if (not is_companion_return(returned_mesh) or not returned_operations
            or _has_topology_contract(returned_mesh) or _has_topology_contract(current_mesh)):
        return None
    active_lod = int(lod_index or 0)
    base_levels = getattr(base_mesh, "lod_levels", None) or ()
    base_parts = tuple(
        base_levels[active_lod] if 0 < active_lod < len(base_levels) else (base_mesh.submeshes or ())
    )
    current_parts = tuple(current_mesh.submeshes or ())
    returned_parts = tuple(returned_mesh.submeshes or ())
    if not base_parts or not len(base_parts) == len(current_parts) == len(returned_parts):
        return None
    same_count = {
        index
        for index, (base, current, returned) in enumerate(zip(base_parts, current_parts, returned_parts))
        if len(base.vertices or ()) == len(current.vertices or ()) == len(returned.vertices or ())
    }
    declared = {
        (operation.lod_index, operation.submesh_index, mesh_edit_operation_changed_channel(operation.operation))
        for operation in returned_operations
    }
    carried: list[object] = []
    carried_channels: set[tuple[int, str]] = set()
    for raw, operation in zip(tuple(session_operations or ()), mesh_edit_operations_from_dicts(session_operations or ())):
        channel = mesh_edit_operation_changed_channel(operation.operation)
        if (not channel or operation.operation in TOPOLOGY_MESH_EDIT_OPERATIONS
                or int(operation.lod_index) != active_lod or operation.submesh_index not in same_count
                or (operation.lod_index, operation.submesh_index, channel) in declared):
            continue
        carried.append(copy.deepcopy(raw))
        carried_channels.add((operation.submesh_index, channel))
    material_attrs = ("material", "texture", *_MATERIAL_ROUTE_ATTRS, "preview_native_material_overrides")
    material_parts = {
        index for index in same_count
        if any(getattr(current_parts[index], name, None) != getattr(base_parts[index], name, None)
               for name in material_attrs)
    }
    if not carried and not material_parts:
        return None
    session_base = copy.deepcopy(base_mesh)
    target_parts = (
        session_base.lod_levels[active_lod]
        if 0 < active_lod < len(getattr(session_base, "lod_levels", ()) or ())
        else session_base.submeshes
    )
    for index in material_parts:
        for name in material_attrs:
            if hasattr(current_parts[index], name):
                setattr(target_parts[index], name, copy.deepcopy(getattr(current_parts[index], name)))
    for index, channel in carried_channels:
        _copy_operation_channel(current_parts[index], target_parts[index], channel)
    merged = copy.copy(returned_mesh)
    merged._cdmw_edit_operations = (
        *carried,
        *(dict(operation) if isinstance(operation, dict) else operation.to_dict()
          for operation in getattr(returned_mesh, "_cdmw_edit_operations", ()) or ()),
    )
    allowed = getattr(returned_mesh, "_cdmw_sidecar_allowed_edit_operations", None)
    if allowed is not None:
        # The companion bounds what the returned file may declare; the carried
        # operations are the session's own, already accepted when recorded.
        merged._cdmw_sidecar_allowed_edit_operations = tuple(dict.fromkeys((
            *tuple(allowed),
            *(operation.operation for operation in mesh_edit_operations_from_dicts(carried)),
        )))
    return session_base, merged


def _free_edit_material(part, digests: dict[Path, str]) -> dict:
    """Keep edits to a binding but replace unedited working copies with their originals."""

    material = copy.deepcopy(part.interchange_material)
    textures = material.get("textures", {})
    packed_alpha = bool(getattr(part, "_cdmw_embedded_base", False) and "opacityTexture" in textures)
    for role, (expected, original) in getattr(part, "_cdmw_working_images", {}).items():
        slot = textures.get(role)
        if not slot or not slot.get("path") or (original and not Path(original).is_file()):
            continue
        image = Path(slot["path"])
        if image not in digests:
            with image.open("rb") as stream:
                digests[image] = hashlib.file_digest(stream, "sha256").hexdigest()
        if digests[image] != expected:
            continue
        # A packed slot may be entirely generated from separate source maps.
        # Rebuild it at the next export's resolution if its binding also matches.
        if (role == "baseColorTexture" and packed_alpha) or (role == "metallicRoughnessTexture" and not original):
            names = ("opacityTexture",) if role == "baseColorTexture" else ("metallicTexture", "roughnessTexture")
            sources = [textures[key] for key in names if key in textures]
            if not sources or any(
                slot.get("texCoord", 0) != source.get("texCoord", 0)
                or slot.get("extensions", {}) != source.get("extensions", {})
                or (not original and slot.get("sampler", {}) != source.get("sampler", {}))
                or not Path(source.get("path", "")).is_file()
                for source in sources
            ):
                continue
            if role == "baseColorTexture":
                packed_alpha = False
            if not original:
                textures.pop(role)
        if original:
            slot["path"] = original
    if packed_alpha:
        textures.pop("opacityTexture")
    return material


def _carry_free_edit_channels(edited: ParsedMesh, rebuilt: ParsedMesh) -> None:
    """Keep authored interchange channels outside the protected game operation list.

    The companion reader has already filled omitted UVs and material properties.
    Finish replays the accepted shadow a second time, so it needs the same carry.
    """

    if edited is rebuilt or len(edited.submeshes) != len(rebuilt.submeshes):
        return
    digests: dict[Path, str] = {}
    for source, target in zip(edited.submeshes, rebuilt.submeshes):
        if len(source.vertices) != len(target.vertices):
            continue
        if source.interchange_material:
            target.interchange_material = _free_edit_material(source, digests)
        for channel, rows in source.uv_sets.items():
            if channel > 0 and len(rows) == len(target.vertices):
                target.uv_sets[channel] = list(rows)
        if target.uvs:
            target.uv_sets[0] = list(target.uvs)


def _keep_edited_level(mesh: ParsedMesh, base_mesh: ParsedMesh, level: int) -> None:
    """Make the edited parts the level they were opened from; a copy keeps the two apart."""
    levels = list(getattr(mesh, "lod_levels", None) or getattr(base_mesh, "lod_levels", None) or ())
    if 0 <= level < len(levels):
        levels[level] = mesh.submeshes
        mesh.lod_levels, mesh.active_lod_index = levels, level


def _publish_prepared_replacement(
    session: _MeshEditSession,
    prepared: MeshPreparedWorkingMeshReplacement,
) -> None:
    """Publish only already-validated values; kept narrow for rollback testing."""

    session.working_mesh = prepared.working_mesh
    session.selection = prepared.selection
    session.sidecar_warnings = prepared.sidecar_warnings
    session.edit_operations = prepared.edit_operations
    session.requires_edit_operations = prepared.requires_edit_operations
    session.archive_refit_context = prepared.archive_refit_context
    use_replacement_state(session, prepared.replacement_state)
    session.hair_state = prepared.hair_state
    session.object_transform = MeshObjectTransformState(pivot=session.object_transform.pivot)
    session.revision += 1


def _restore_previous_replacement_state(
    session: _MeshEditSession,
    prepared: MeshPreparedWorkingMeshReplacement,
) -> None:
    session.working_mesh = prepared.previous_working_mesh
    session.selection = prepared.previous_selection
    session.object_transform = prepared.previous_object_transform
    session.sidecar_warnings = prepared.previous_sidecar_warnings
    session.edit_operations = prepared.previous_edit_operations
    session.requires_edit_operations = prepared.previous_requires_edit_operations
    session.archive_refit_context = prepared.previous_archive_refit_context
    use_replacement_state(session, prepared.previous_replacement_state)
    session.hair_state = prepared.previous_hair_state
    session.revision = prepared.expected_revision


@dataclass(frozen=True, slots=True)
class _ReplacementOptions:
    history_action: str
    history_label: str
    geometry_layers: Sequence[object] | None
    active_geometry_layer_id: str | None
    geometry_layer_copy_counter: int | None
    object_transform: MeshObjectTransformState | None
    output_policy: str | None
    output_destination: str | None
    output_destination_ready: bool | None
    morph_session_state: _MeshMorphSessionState | None
    morph_profile_root: str | None
    morph_profile_root_existed: bool | None
    morph_profile_files: Sequence[tuple[str, ProfileFileData]] | None
    morph_profile_after_root_existed: bool | None
    morph_profile_after_files: Sequence[tuple[str, ProfileFileData]] | None
    morph_profile_expected_fingerprint: str | None
    require_reversible_history: bool


@dataclass(frozen=True, slots=True)
class _ReplacementCheckpoint:
    old_undo: list[_MeshHistorySnapshot]
    old_redo: list[_MeshHistorySnapshot]
    old_geometry_layers: tuple
    old_active_geometry_layer_id: str
    old_geometry_layer_copy_counter: int
    old_geometry_layer_revision: int
    old_output_policy: str
    old_output_destination: str
    old_output_destination_ready: bool
    old_morph_session_revision: int


def _restorable_history(stack, step):
    """``stack`` without the resident steps that are lost when the core opens the mesh again.

    ``step`` is the snapshot of this replacement: the steps the core saved with it stay.
    """
    state = step.morph_session_state if step is not None else None
    native = state.native_snapshot if state is not None else None
    if native is not None and native.get("history_captured") is True:
        return list(stack)
    lost = set(_active_native_history_indices(stack))
    return [snapshot for index, snapshot in enumerate(stack) if index not in lost]


class MeshWorkingReplacementServiceMixin:
    def replace_working_mesh(self, session_id: str, mesh: ParsedMesh):
        prepared = self.prepare_working_mesh_replacement(session_id, mesh)
        return self.commit_prepared_working_mesh_replacement(prepared)

    def prepare_working_mesh_replacement(
        self,
        session_id: str,
        mesh: ParsedMesh,
        *,
        validation_output_policy: str | None = None,
        validation_output_destination: str | None = None,
        validation_output_destination_ready: bool | None = None,
        archive_refit_context: object | None = None,
        replacement_state: MeshReplacementState | None = None,
        hair_state: object | None = None,
        replace_hair_state: bool = False,
        replace_output_state: bool = False,
        editor_candidate: bool = False,
    ) -> MeshPreparedWorkingMeshReplacement:
        """Build and validate an immutable candidate without publishing live state."""

        session = self._session(session_id)
        with session.export_lock:
            if session.closed:
                raise KeyError(f"Unknown mesh edit session: {session_id}")
            if not isinstance(mesh, ParsedMesh):
                raise TypeError("mesh must be a ParsedMesh")
            if replace_hair_state and hair_state is not None:
                from cdmw.domain.mesh.hair import HairAuthoringState, hair_state_from_payload
                if not isinstance(hair_state, HairAuthoringState):
                    raise TypeError("hair_state must be a validated HairAuthoringState")
                hair_state_from_payload(hair_state.payload)

            previous_working_mesh = _service_call(
                "_clone_mesh_for_service_native_snapshot",
                session.working_mesh,
                "session.prepared_replacement_previous",
                "Python replacement preparation clone fallback blocked while native mesh core is available",
            )
            if session.native_editor_mesh_dirty:
                if not session.native_editor_session_ready or not _service_call(
                    "export_native_mesh_editor_session_to_mesh",
                    previous_working_mesh,
                    session.session_id,
                    timeout_seconds=20.0,
                ):
                    raise RuntimeError(
                        "native mesh editor replacement preparation failed; authoritative resident state was not changed"
                    )
                _service_call("refresh_mesh_totals", previous_working_mesh)

            if bool(getattr(mesh, "_cdmw_imported_from_obj", False)) and bool(
                getattr(mesh, "_cdmw_obj_sidecar_present", False)
            ):
                _service_call("validate_obj_sidecar_source_identity", mesh, session.original_data)
                mesh = with_source_lod_identity(mesh, session.base_mesh)
            refit_context = archive_refit_context or session.archive_refit_context
            kept_edit = None
            if refit_context is None:
                levels, level = getattr(session.base_mesh, "lod_levels", None) or (), int(session.lod_index or 0)
                kept_edit = returned_onto_edited_mesh(
                    levels[level] if 0 < level < len(levels) else session.base_mesh.submeshes,
                    previous_working_mesh, mesh, session.edit_operations)
                if kept_edit is not None:
                    mesh, editor_candidate = kept_edit, True
            output_state = replacement_state if replacement_state is not None or replace_output_state else session.replacement_state
            if output_state is not None and refit_context is not None:
                raise ValueError("Replacement cannot be combined with active Morph & Refit bindings.")
            # A complete editor candidate already carries its part identities and
            # channels. Replaying positional operations on the open-time mesh
            # loses those identities at Finish and misroutes reordered parts.
            # Unbound package returns still need split recovery and channel merge.
            keep_bound_mesh = output_state is not None and (
                output_state.has_mesh_replacement()
                or (bool(mesh.submeshes) and all(getattr(part, PART_ID_ATTRIBUTE, None) for part in mesh.submeshes))
            )
            rebuild_base = session.base_mesh
            free_edit = (validation_output_policy if validation_output_policy is not None
                         else session.output_policy) == MeshOutputPolicy.FREE_EDIT.value
            base_levels = getattr(session.base_mesh, "lod_levels", None) or ()
            whole_free_edit = free_edit and editor_candidate and refit_context is None and not keep_bound_mesh
            if (
                refit_context is None
                and kept_edit is None
                and not keep_bound_mesh
                and not whole_free_edit
                and (not base_levels or not session.lod_index or 0 < session.lod_index < len(base_levels))
            ):
                active_lod = int(session.lod_index or 0)
                if 0 < active_lod < len(base_levels):
                    lod_base = copy.copy(session.base_mesh)
                    lod_base.submeshes = list(base_levels[active_lod])
                else:
                    lod_base = session.base_mesh
                # A package return Blender split is collapsed, or refused, before its same-count
                # channels are copied onto the source; an unnamed Part would keep the original.
                mesh = recover_returned_vertex_splits(mesh, lod_base, lod_index=active_lod)
                carried = _session_return_base(
                    session.base_mesh,
                    previous_working_mesh,
                    mesh,
                    session.edit_operations,
                    lod_index=active_lod,
                )
                if carried is not None:
                    rebuild_base, mesh = carried
            # Finish hands over the whole edited mesh. Copying its channels onto the opened
            # parts would undo a command whose new geometry the part rebuild writes.
            keep_edited_mesh = kept_edit is not None or whole_free_edit or (
                editor_candidate and refit_context is None and parts_differ(session.base_mesh, mesh))
            working_mesh = _service_call(
                "apply_operation_channels_to_original",
                rebuild_base,
                mesh,
                active_lod_index=session.lod_index,
            ) if refit_context is None and not keep_bound_mesh and not keep_edited_mesh else _service_call(
                "_clone_mesh_for_service_native_snapshot", mesh,
                "session.archive_refit_replacement", "Archive Refit snapshot failed",
            )
            if whole_free_edit:
                _keep_edited_level(working_mesh, session.base_mesh, int(session.lod_index or 0))
            if free_edit and refit_context is None and not keep_bound_mesh:
                _carry_free_edit_channels(mesh, working_mesh)
            if output_state is not None and not keep_bound_mesh and previous_working_mesh is not None:
                prev_subs = getattr(previous_working_mesh, "submeshes", None) or ()
                curr_subs = getattr(working_mesh, "submeshes", None) or ()
                if len(prev_subs) == len(curr_subs):
                    for prev_sub, curr_sub in zip(prev_subs, curr_subs):
                        part_id = getattr(prev_sub, PART_ID_ATTRIBUTE, None)
                        if part_id is not None and getattr(curr_sub, PART_ID_ATTRIBUTE, None) is None:
                            setattr(curr_sub, PART_ID_ATTRIBUTE, part_id)
            source_data = source_for_state(session, output_state)[0]
            if source_data:
                setattr(working_mesh, "_cdmw_original_data", source_data)
            if not str(working_mesh.format or "").strip():
                working_mesh.format = session.base_mesh.format
            if not str(working_mesh.path or "").strip():
                working_mesh.path = session.base_mesh.path
            _service_call("refresh_mesh_totals", working_mesh)
            preserved_selection, selection_diagnostics = _service_call(
                "_selection_after_working_mesh_replace",
                previous_working_mesh,
                working_mesh,
                session.selection,
            )
            if selection_diagnostics:
                setattr(working_mesh, "_cdmw_selection_diagnostics", selection_diagnostics)
            sidecar_warnings = tuple(getattr(working_mesh, "_cdmw_sidecar_warnings", ()) or ())
            edit_operations = tuple(getattr(working_mesh, "_cdmw_edit_operations", ()) or ())
            requires_edit_operations = bool(
                getattr(working_mesh, "_cdmw_requires_edit_operations", False)
            ) or (
                bool(getattr(working_mesh, "_cdmw_imported_from_obj", False))
                and bool(getattr(working_mesh, "_cdmw_obj_sidecar_present", False))
            )
            if output_state is not None:
                from cdmw.services.mesh_replacement_output import validate_replacement_geometry
                validation_report = validate_replacement_geometry(working_mesh, output_state, source_data)
            else:
                validation_report = self._validate_replacement_export(
                    session, working_mesh, refit_context, sidecar_warnings, edit_operations,
                    requires_edit_operations, validation_output_policy,
                    validation_output_destination, validation_output_destination_ready, editor_candidate,
                )
            return MeshPreparedWorkingMeshReplacement(
                session_id=session.session_id,
                expected_revision=session.revision,
                working_mesh=working_mesh,
                selection=preserved_selection,
                previous_working_mesh=previous_working_mesh,
                previous_selection=session.selection,
                previous_object_transform=session.object_transform,
                validation_report=validation_report,
                previous_sidecar_warnings=tuple(session.sidecar_warnings),
                previous_edit_operations=tuple(session.edit_operations),
                previous_requires_edit_operations=session.requires_edit_operations,
                sidecar_warnings=sidecar_warnings,
                edit_operations=edit_operations,
                requires_edit_operations=requires_edit_operations,
                archive_refit_context=refit_context,
                previous_archive_refit_context=session.archive_refit_context,
                replacement_state=output_state,
                previous_replacement_state=session.replacement_state,
                hair_state=hair_state if replace_hair_state else session.hair_state,
                previous_hair_state=session.hair_state,
            )

    def _validate_replacement_export(
        self, session, working_mesh, refit_context, sidecar_warnings, edit_operations,
        requires_edit_operations, validation_output_policy,
        validation_output_destination, validation_output_destination_ready, editor_candidate,
    ):
        requested_output_policy = (
            session.output_policy
            if validation_output_policy is None
            else str(validation_output_policy)
        )
        requested_output_destination = (
            session.output_destination
            if validation_output_destination is None
            else str(validation_output_destination)
        )
        requested_output_destination_ready = (
            session.output_destination_ready
            if validation_output_destination_ready is None
            else bool(validation_output_destination_ready)
        )
        validation_policy = output_policy_state(
            session.mesh_format,
            lod_index=session.lod_index,
            requested_policy=requested_output_policy,
            output_destination=requested_output_destination,
            destination_ready=requested_output_destination_ready,
        )
        if validation_policy.policy.value != requested_output_policy:
            raise RuntimeError(
                validation_policy.reason
                or "The requested Mesh Editor output policy is unavailable."
            )
        allowed_operation_lods = (
            (session.lod_index,)
            if validation_policy.policy is MeshOutputPolicy.FREE_EDIT
            and validation_policy.authoring_enabled
            else None
        )
        if refit_context is None:
            free_edit = validation_policy.policy is MeshOutputPolicy.FREE_EDIT

            base_mesh = session.base_mesh if free_edit else export_base_mesh(session)

            def validate(mesh, operations):
                return _service_call(
                    "validate_mesh_export",
                    mesh,
                    original_mesh=base_mesh,
                    original_data=session.original_data,
                    skeleton_bone_count=_service_call(
                        "_session_validation_skeleton_bone_count", session
                    ),
                    parse_confidence=session.mesh_asset_parse_confidence,
                    source_asset_hash=session.mesh_asset_source_hash,
                    no_op_roundtrip_status=_service_call("_session_roundtrip_status", session),
                    no_op_byte_identical=_service_call("_session_roundtrip_byte_identical", session),
                    no_op_unexpected_differences=_service_call(
                        "_session_roundtrip_unexpected_differences", session
                    ),
                    sidecar_warnings=sidecar_warnings,
                    edit_operations=operations,
                    # Asked of the whole list: folding takes a made part's rows with it.
                    requires_edit_operations=requires_edit_operations and not edit_operations,
                    allowed_operation_lod_indices=allowed_operation_lods,
                    require_operation_source_mapping=not free_edit,
                    exact_output=not free_edit,
                    new_file=free_edit,
                )

            if free_edit:
                validation_report = validate(working_mesh, edit_operations)
            else:
                validation_report = validate_output(
                    session, working_mesh, edit_operations, base_mesh, validate,
                    # Only what the editor itself made is rebuilt; a returned file has to match.
                    rebuild=editor_candidate and session_rebuilds_parts(session, validation_policy.policy.value),
                )
        else:
            from cdmw.services.mesh_archive_refit import (
                archive_refit_candidate_snapshot, validate_archive_refit,
            )
            validation_report = validate_archive_refit(self, archive_refit_candidate_snapshot(
                session, working_mesh, refit_context,
            ))
        return validation_report

    def _publish_replacement_with_rollback(self, session, prepared, history_snapshot, next_undo, next_redo, options, checkpoint):
        try:
            _publish_prepared_replacement(session, prepared)
            if options.geometry_layers is not None:
                session.geometry_layers = tuple(copy.deepcopy(tuple(options.geometry_layers)))
                if options.active_geometry_layer_id is not None:
                    session.active_geometry_layer_id = str(options.active_geometry_layer_id or "base")
                if options.geometry_layer_copy_counter is not None:
                    session.geometry_layer_copy_counter = max(
                        0,
                        int(options.geometry_layer_copy_counter),
                    )
                session.geometry_layer_revision = checkpoint.old_geometry_layer_revision + 1
            if options.object_transform is not None:
                if not isinstance(options.object_transform, MeshObjectTransformState):
                    raise TypeError("object_transform must be MeshObjectTransformState")
                session.object_transform = copy.deepcopy(options.object_transform)
            if options.output_policy is not None:
                session.output_policy = str(options.output_policy)
            if options.output_destination is not None:
                session.output_destination = str(options.output_destination)
            if options.output_destination_ready is not None:
                session.output_destination_ready = bool(options.output_destination_ready)
            if options.morph_session_state is not None:
                self._install_morph_session_state_locked(
                    session,
                    options.morph_session_state,
                )
            if options.morph_profile_root is not None and options.morph_session_state is None:
                self._morph_sessions.pop(prepared.session_id, None)
            session.undo_stack[:] = next_undo
            session.redo_stack[:] = next_redo
            committed_view = self._session_view_locked(session)
        except Exception as commit_error:
            close_error = None
            try:
                _service_call("_close_native_editor_session", session)
            except Exception as exc:
                close_error = exc
            rollback_errors: list[Exception] = []
            try:
                _restore_previous_replacement_state(session, prepared)
                session.geometry_layers = checkpoint.old_geometry_layers
                session.active_geometry_layer_id = checkpoint.old_active_geometry_layer_id
                session.geometry_layer_copy_counter = checkpoint.old_geometry_layer_copy_counter
                session.geometry_layer_revision = checkpoint.old_geometry_layer_revision
                session.output_policy = checkpoint.old_output_policy
                session.output_destination = checkpoint.old_output_destination
                session.output_destination_ready = checkpoint.old_output_destination_ready
                session.undo_stack[:] = checkpoint.old_undo
                session.redo_stack[:] = checkpoint.old_redo
            except Exception as exc:
                rollback_errors.append(exc)
            morph_restore_error = None
            restorable = {id(snapshot) for stack in (checkpoint.old_undo, checkpoint.old_redo)
                          for snapshot in _restorable_history(stack, history_snapshot)}
            if history_snapshot.morph_session_state is not None:
                try:
                    self._install_morph_session_state_locked(
                        session,
                        history_snapshot.morph_session_state,
                        reconcile_profiles=False,
                        advance_revision=False,
                    )
                except Exception as exc:  # pragma: no cover - catastrophic native rollback
                    morph_restore_error = exc
                    restorable = {id(snapshot) for stack in (checkpoint.old_undo, checkpoint.old_redo)
                                  for snapshot in _restorable_history(stack, None)}
            # The resident history was destroyed at the replacement boundary.
            # Keep only the steps that were saved and installed again.
            for stack in (session.undo_stack, session.redo_stack):
                stack[:] = [snapshot for snapshot in stack if id(snapshot) in restorable]
            try:
                _service_call("_dispose_history_snapshot", history_snapshot)
            except Exception as exc:
                session.mesh_layer_autosave_error = f"{type(exc).__name__}: {exc}"
            for invalid_marker in (
                snapshot
                for snapshot in (*checkpoint.old_undo, *checkpoint.old_redo)
                if id(snapshot) not in restorable
            ):
                try:
                    _service_call("_dispose_history_snapshot", invalid_marker)
                except Exception as exc:
                    session.mesh_layer_autosave_error = f"{type(exc).__name__}: {exc}"
            if close_error is not None:
                session.mesh_layer_autosave_error = (
                    f"{type(close_error).__name__}: {close_error}"
                )
            if morph_restore_error is not None:
                rollback_errors.append(morph_restore_error)
            if close_error is not None or rollback_errors:
                # A partial/failed rollback must never advertise the old
                # CAS tokens for state that may no longer match them.
                session.revision = max(
                    int(session.revision),
                    int(prepared.expected_revision),
                ) + 1
                session.geometry_layer_revision = max(
                    int(session.geometry_layer_revision),
                    int(checkpoint.old_geometry_layer_revision),
                ) + 1
                session.morph_session_revision = max(
                    int(session.morph_session_revision),
                    int(checkpoint.old_morph_session_revision),
                ) + 1
            else:
                session.morph_session_revision = checkpoint.old_morph_session_revision
            if rollback_errors:
                raise RuntimeError(
                    "Prepared mesh replacement failed and its authoritative rollback also failed."
                ) from rollback_errors[0]
            raise commit_error
        return committed_view


    def _capture_replacement_history(self, session, prepared, options):
        history_snapshot = None
        try:
            history_snapshot = _service_call("_snapshot", session, prefer_native=True)
            history_snapshot.history_action = str(options.history_action or "replace_working_mesh")
            history_snapshot.history_label = str(options.history_label or "Replace Working Mesh")
            history_snapshot.blender_texture_batch = prepared.blender_texture_batch
            history_snapshot.requires_edit_operations = session.requires_edit_operations
            history_snapshot.archive_refit_context = session.archive_refit_context
            history_snapshot.restore_archive_refit_context = True
            history_snapshot.replacement_state = session.replacement_state
            history_snapshot.restore_replacement_state = True
            history_snapshot.hair_state = session.hair_state
            history_snapshot.restore_hair_state = True
            if session.native_editor_mesh_dirty:
                previous_native_snapshot = _service_call(
                    "snapshot_native_mesh_submeshes",
                    prepared.previous_working_mesh,
                )
                if previous_native_snapshot is None:
                    raise RuntimeError(
                        "Prepared mesh replacement could not capture the authoritative "
                        "resident geometry for reversible history."
                    )
                history_snapshot.mesh = None
                history_snapshot.native_submesh_snapshot = previous_native_snapshot
            if options.geometry_layers is not None:
                history_snapshot.geometry_layers = tuple(copy.deepcopy(session.geometry_layers))
                history_snapshot.active_geometry_layer_id = session.active_geometry_layer_id
                history_snapshot.geometry_layer_copy_counter = session.geometry_layer_copy_counter
                history_snapshot.restore_geometry_layer_state = True
            if options.output_policy is not None:
                history_snapshot.output_policy = session.output_policy
            if options.output_destination is not None:
                history_snapshot.output_destination = session.output_destination
            if options.output_destination_ready is not None:
                history_snapshot.output_destination_ready = session.output_destination_ready
            if options.morph_session_state is not None:
                history_snapshot.morph_session_state = (
                    self._capture_morph_session_state_locked(session, preserve_history=True)
                )
            else:
                history_snapshot.morph_session_state = self._native_history_state_locked(session, history_snapshot)
            if options.morph_profile_root is not None:
                if (
                    options.morph_profile_root_existed is None
                    or options.morph_profile_files is None
                    or not str(options.morph_profile_expected_fingerprint or "").strip()
                ):
                    raise ValueError(
                        "Morph profile history requires the prior tree and expected fingerprint"
                    )
                if options.require_reversible_history and (
                    options.morph_profile_after_root_existed is None
                    or options.morph_profile_after_files is None
                ):
                    raise ValueError(
                        "Reversible Morph profile history requires the committed tree state"
                    )
                history_snapshot.morph_profile_root = str(options.morph_profile_root)
                history_snapshot.morph_profile_root_existed = bool(options.morph_profile_root_existed)
                history_snapshot.morph_profile_files = tuple(
                    (str(relative), data) for relative, data in options.morph_profile_files
                )
                history_snapshot.morph_profile_expected_fingerprint = str(
                    options.morph_profile_expected_fingerprint
                ).upper()
            history_snapshot.retained_bytes = _service_call(
                "_history_snapshot_retained_bytes", history_snapshot
            )
            # Morph history retains its latest edit even above the byte budget.
            # Its prospective Redo size cannot reject this commit, so do not walk
            # every vertex in that throwaway snapshot merely to discard the size.
            morph_history = (
                str(options.history_action or "").startswith(("morph_", "refit_"))
                or history_snapshot.morph_profile_root is not None
                # Plain edits can initialize an empty native Morph runtime. That
                # alone must not exempt their geometry from the history budget.
                or any(
                    bool(getattr(state, "profile_id", ""))
                    or bool(getattr(state, "definitions", ()))
                    or bool(getattr(state, "driver_submesh_indices", ()))
                    or bool(getattr(getattr(state, "refit", None), "garment_submesh_indices", ()))
                    for state in (
                        getattr(getattr(captured, "cache", None), "state", None)
                        for captured in (history_snapshot.morph_session_state, options.morph_session_state)
                    )
                )
            )
            if options.require_reversible_history and not morph_history:
                history_limit = max(0, int(self.max_history_bytes or 0))
                if history_snapshot.retained_bytes > history_limit:
                    raise RuntimeError(
                        "Edit Session cannot be committed because its reversible history "
                        "snapshot exceeds the configured history memory limit."
                    )
                after_snapshot = _MeshHistorySnapshot(
                    replacement_state=prepared.replacement_state,
                    restore_replacement_state=True,
                    hair_state=prepared.hair_state,
                    restore_hair_state=True,
                    archive_refit_context=prepared.archive_refit_context,
                    restore_archive_refit_context=True,
                    mesh=prepared.working_mesh,
                    mode=session.mode,
                    selection=prepared.selection,
                    edit_operations=tuple(prepared.edit_operations),
                    geometry_layers=(
                        tuple(copy.deepcopy(tuple(options.geometry_layers)))
                        if options.geometry_layers is not None
                        else None
                    ),
                    active_geometry_layer_id=(
                        str(options.active_geometry_layer_id or "base")
                        if options.geometry_layers is not None
                        else None
                    ),
                    geometry_layer_copy_counter=(
                        max(0, int(options.geometry_layer_copy_counter or 0))
                        if options.geometry_layers is not None
                        else None
                    ),
                    restore_geometry_layer_state=options.geometry_layers is not None,
                    output_policy=(str(options.output_policy) if options.output_policy is not None else None),
                    output_destination=(
                        str(options.output_destination) if options.output_destination is not None else None
                    ),
                    output_destination_ready=(
                        bool(options.output_destination_ready)
                        if options.output_destination_ready is not None
                        else None
                    ),
                    morph_profile_root=(
                        str(options.morph_profile_root) if options.morph_profile_root is not None else None
                    ),
                    morph_profile_root_existed=(
                        bool(options.morph_profile_after_root_existed)
                        if options.morph_profile_root is not None
                        else None
                    ),
                    morph_profile_files=(
                        tuple(
                            (str(relative), data)
                            for relative, data in tuple(options.morph_profile_after_files or ())
                        )
                        if options.morph_profile_root is not None
                        else None
                    ),
                    morph_profile_expected_fingerprint=(
                        str(options.morph_profile_expected_fingerprint or "").upper()
                        if options.morph_profile_root is not None
                        else None
                    ),
                    morph_session_state=options.morph_session_state,
                    object_transform=(
                        copy.deepcopy(options.object_transform)
                        if options.object_transform is not None
                        else copy.deepcopy(session.object_transform)
                    ),
                )
                after_retained_bytes = int(
                    _service_call("_history_snapshot_retained_bytes", after_snapshot)
                )
                if after_retained_bytes > history_limit:
                    raise RuntimeError(
                        "Edit Session cannot be committed because its result cannot fit "
                        "the configured reversible history memory limit."
                    )
        except Exception:
            if history_snapshot is not None:
                _service_call("_dispose_history_snapshot", history_snapshot)
            raise
        return history_snapshot


    def commit_prepared_working_mesh_replacement(
        self,
        prepared: MeshPreparedWorkingMeshReplacement,
        *,
        history_action: str = "replace_working_mesh",
        history_label: str = "Replace Working Mesh",
        geometry_layers: Sequence[object] | None = None,
        active_geometry_layer_id: str | None = None,
        geometry_layer_copy_counter: int | None = None,
        object_transform: MeshObjectTransformState | None = None,
        output_policy: str | None = None,
        output_destination: str | None = None,
        output_destination_ready: bool | None = None,
        expected_geometry_layer_revision: int | None = None,
        expected_morph_session_revision: int | None = None,
        morph_session_state: _MeshMorphSessionState | None = None,
        morph_profile_root: str | None = None,
        morph_profile_root_existed: bool | None = None,
        morph_profile_files: Sequence[tuple[str, ProfileFileData]] | None = None,
        morph_profile_after_root_existed: bool | None = None,
        morph_profile_after_files: Sequence[tuple[str, ProfileFileData]] | None = None,
        morph_profile_expected_fingerprint: str | None = None,
        require_reversible_history: bool = False,
    ):
        """Atomically publish a validated replacement if its session is unchanged."""

        if not isinstance(prepared, MeshPreparedWorkingMeshReplacement):
            raise TypeError("prepared must be a MeshPreparedWorkingMeshReplacement")
        session = self._session(prepared.session_id)
        with session.export_lock:
            if session.closed:
                raise KeyError(f"Unknown mesh edit session: {prepared.session_id}")
            if session.revision != prepared.expected_revision:
                raise RuntimeError(
                    "Prepared mesh replacement is stale: "
                    f"expected revision {prepared.expected_revision}, current revision {session.revision}."
                )
            if (
                expected_geometry_layer_revision is not None
                and session.geometry_layer_revision
                != int(expected_geometry_layer_revision)
            ):
                raise RuntimeError(
                    "Prepared mesh replacement geometry layers are stale: "
                    f"expected revision {int(expected_geometry_layer_revision)}, "
                    f"current revision {session.geometry_layer_revision}."
                )
            if (
                expected_morph_session_revision is not None
                and session.morph_session_revision
                != int(expected_morph_session_revision)
            ):
                raise RuntimeError(
                    "Prepared mesh replacement Morph & Refit state is stale: "
                    f"expected revision {int(expected_morph_session_revision)}, "
                    f"current revision {session.morph_session_revision}."
                )

            if morph_session_state is not None and not isinstance(
                morph_session_state,
                _MeshMorphSessionState,
            ):
                raise TypeError("morph_session_state must be a captured Mesh Morph session state")

            options = _ReplacementOptions(
                history_action=history_action,
                history_label=history_label,
                geometry_layers=geometry_layers,
                active_geometry_layer_id=active_geometry_layer_id,
                geometry_layer_copy_counter=geometry_layer_copy_counter,
                object_transform=object_transform,
                output_policy=output_policy,
                output_destination=output_destination,
                output_destination_ready=output_destination_ready,
                morph_session_state=morph_session_state,
                morph_profile_root=morph_profile_root,
                morph_profile_root_existed=morph_profile_root_existed,
                morph_profile_files=morph_profile_files,
                morph_profile_after_root_existed=morph_profile_after_root_existed,
                morph_profile_after_files=morph_profile_after_files,
                morph_profile_expected_fingerprint=morph_profile_expected_fingerprint,
                require_reversible_history=require_reversible_history or bool(prepared.blender_texture_batch),
            )
            history_snapshot = self._capture_replacement_history(session, prepared, options)
            old_undo = list(session.undo_stack)
            old_redo = list(session.redo_stack)
            old_geometry_layers = session.geometry_layers
            old_active_geometry_layer_id = session.active_geometry_layer_id
            old_geometry_layer_copy_counter = session.geometry_layer_copy_counter
            old_geometry_layer_revision = session.geometry_layer_revision
            old_output_policy = session.output_policy
            old_output_destination = session.output_destination
            old_output_destination_ready = session.output_destination_ready
            old_morph_session_revision = session.morph_session_revision
            removed_after_commit: list[_MeshHistorySnapshot] = []
            try:
                next_undo = _restorable_history(old_undo, history_snapshot)
                kept = {id(snapshot) for snapshot in next_undo}
                removed_after_commit.extend(snapshot for snapshot in old_undo if id(snapshot) not in kept)
                removed_after_commit.extend(old_redo)
                next_undo.append(history_snapshot)
                next_redo: list[_MeshHistorySnapshot] = []
                max_count = max(1, int(self.max_history or 1))
                max_bytes = max(0, int(self.max_history_bytes or 0))
                while next_undo or next_redo:
                    if len(next_undo) + len(next_redo) == 1 and (
                        history_snapshot.morph_session_state is not None
                        or history_snapshot.morph_profile_root is not None
                    ):
                        break
                    retained = int(
                        _service_call("_history_stack_retained_bytes", next_undo)
                    ) + int(_service_call("_history_stack_retained_bytes", next_redo))
                    if len(next_undo) + len(next_redo) <= max_count and retained <= max_bytes:
                        break
                    trim_stack = next_undo if next_undo else next_redo
                    removed_after_commit.append(trim_stack.pop(0))
                if options.require_reversible_history and not any(
                    snapshot is history_snapshot for snapshot in next_undo
                ):
                    raise RuntimeError(
                        "Edit Session cannot be committed because its reversible history "
                        "entry would be evicted immediately."
                    )
            except Exception:
                _service_call("_dispose_history_snapshot", history_snapshot)
                raise
            try:
                _service_call("_close_native_editor_session", session)
            except Exception:
                _service_call("_dispose_history_snapshot", history_snapshot)
                raise
            checkpoint = _ReplacementCheckpoint(old_undo, old_redo, old_geometry_layers, old_active_geometry_layer_id, old_geometry_layer_copy_counter, old_geometry_layer_revision, old_output_policy, old_output_destination, old_output_destination_ready, old_morph_session_revision)
            committed_view = self._publish_replacement_with_rollback(session, prepared, history_snapshot, next_undo, next_redo, options, checkpoint)
            if prepared.blender_texture_batch:
                session.pending_bridge_textures = ("apply", prepared.blender_texture_batch)
            disposed: set[int] = set()
            for snapshot in removed_after_commit:
                if id(snapshot) in disposed:
                    continue
                disposed.add(id(snapshot))
                try:
                    _service_call("_dispose_history_snapshot", snapshot)
                except Exception as exc:
                    session.mesh_layer_autosave_error = f"{type(exc).__name__}: {exc}"
            if geometry_layers is not None or prepared.replacement_state is not None or prepared.previous_replacement_state is not None:
                try:
                    self._schedule_mesh_layer_autosave(session)
                except Exception as exc:
                    session.mesh_layer_autosave_error = f"{type(exc).__name__}: {exc}"
            return committed_view


__all__ = ["MeshWorkingReplacementServiceMixin"]
