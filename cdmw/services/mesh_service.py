from __future__ import annotations

import copy
from contextlib import contextmanager
import logging
import hashlib
import math
import os
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterable, Mapping, Sequence
from uuid import uuid4

from cdmw.core.atomic_file import atomic_write_bytes
from cdmw.core.filesystem import filesystem_path
from cdmw.domain.mesh import (
    DEVELOPER_OVERRIDABLE_REBUILD_BLOCKERS,
    MESH_EDIT_ACTIONS,
    MESH_EDIT_MODES,
    MESH_MORPH_ACTIONS,
    MeshAnimationClip,
    MeshEditCommand,
    MeshEditHistoryEntry,
    MeshEditResult,
    MeshEditSelection,
    MeshEditSessionView,
    MeshObjectTransformState, MeshPanelUnavailableError,
    MeshCompareSummary, MeshExportValidationReport,
    MeshPartSummary, MeshSkeletonSummary,
    MeshTextureEditTarget, MeshUvIslandSummary,
    MeshUvSummary, MeshWorkspaceSummary,
    compare_meshes,
    mesh_pose_deformed_vertices,
    sample_mesh_animation_pose,
    selected_mesh_texture_edit_target,
    summarize_mesh_skinning,
    summarize_mesh_uvs,
    summarize_mesh_workspace,
    validate_mesh_export,
)
from cdmw.domain.mesh.operations import MeshEditOperation, mesh_edit_operations_from_dicts
from cdmw.domain.mesh.authoring_capability import (
    FREE_EDIT_WORKING_MESH_FORMATS,
    MeshOutputPolicy,
    normalize_mesh_format,
    output_policy_state,
)
from cdmw.domain.mesh.topology import (
    topology_operation_for_native_action,
    topology_operation_metadata,
    validate_topology_provenance,
)
from cdmw.domain.textures.material_authority import complete_swap_material_authority_contract, sanitize_texture_component
from cdmw.modding.mesh_deformer import clone_mesh_for_editing, copy_extra_submesh_attrs
from cdmw.modding.mesh_deformer import recompute_mesh_normals
from cdmw.modding.mesh_edit_ops import (
    MESH_GEOMETRY_ACTIONS,
    MESH_TOPOLOGY_ACTIONS,
    NativeLiveHistoryUnavailable,
    apply_mesh_edit_geometry_action,
    refresh_mesh_totals,
)
from cdmw.modding.mesh_native_core import (
    NATIVE_MESH_HISTORY_VERTEX_DELTA_ATTR,
    apply_native_mesh_editor_session,
    copy_native_mesh_editor_session,
    last_native_mesh_core_job_error,
    last_native_mesh_editor_apply_error,
    apply_native_mesh_pose_preview,
    apply_native_mesh_recalculate_normals,
    apply_native_mesh_selection,
    apply_native_mesh_sparse_vertex_restore,
    apply_native_mesh_skin_weights,
    close_native_mesh_editor_session,
    dispose_native_mesh_history_delta,
    dispose_native_mesh_sparse_vertex_snapshot,
    dispose_native_mesh_submesh_snapshot,
    export_native_mesh_editor_session_snapshot,
    export_native_mesh_editor_session_to_mesh,
    invalidate_native_mesh_session_submeshes,
    native_mesh_history_delta_positions,
    native_mesh_core_available,
    native_mesh_core_fallback_events,
    native_mesh_editor_session_preview_triangle_groups,
    native_mesh_editor_session_preview_vertex_update_groups,
    native_mesh_editor_session_selection_from_report,
    native_mesh_editor_session_selection_groups_from_report,
    native_mesh_editor_source_normals_payload,
    prune_native_mesh_selection,
    record_native_mesh_core_fallback,
    restore_native_mesh_submesh_snapshot,
    open_native_mesh_editor_session,
    redo_native_mesh_editor_session,
    select_native_mesh_uv_vertices,
    select_native_mesh_editor_session,
    snapshot_native_mesh_submeshes,
    summarize_native_mesh_editor_session,
    summarize_native_mesh_uvs,
    transfer_native_mesh_skin_weights_from_source,
    undo_native_mesh_editor_session,
)
from cdmw.modding.mesh_asset import mesh_asset_from_parsed_mesh
from cdmw.modding.mesh_importer import MeshRebuildReport, apply_operation_channels_to_original, rebuild_mesh_with_report
from cdmw.modding.mesh_obj_importer import validate_obj_sidecar_source_identity
from cdmw.modding.mesh_pac_paste_fold import PastedPartFoldBlocked, fold_pasted_parts
from cdmw.modding.mesh_parser import ParsedMesh, is_mesh_file, parse_mesh
from cdmw.modding.mesh_roundtrip import roundtrip_mesh_bytes
from cdmw.models import RunCancelled
from cdmw.services.mesh_import_vertex_sources import renumbered_import_state
from cdmw.services.mesh_new_parts import archive_source, use_replacement_state
from cdmw.services.mesh_service_state import (
    _MeshCommandExecution,
    _MeshEditSession,
    note_native_editor_session_open,
    _MeshGeometryLayer,
    _MeshHistorySnapshot,
    _MeshRestoreOutcome,
    _MeshVertexPositionDelta,
    _NativeEditorApplyResult,
    MeshPreparedWorkingMeshReplacement,
)
from cdmw.services.mesh_layer_project_service import (
    discover_mesh_layer_project_context,
    load_mesh_layer_project,
    save_mesh_layer_project,
)
from cdmw.services.mesh_free_edit_output import (
    MeshFreeEditOutputResult,
    publish_free_edit_output,
    unused_free_edit_destination,
)
from cdmw.services.mesh_service_rigging import (
    MeshRiggingServiceMixin,
    _bone_indices_by_name,
    _bone_name,
    _bone_name_remap,
    _bone_names_by_index,
    _clean_weight_pairs,
    _coerce_animation_speed,
    _coerce_fraction,
    _coerce_time_seconds,
    _coerce_weight_delta,
    _effective_pose_rotations,
    _own_skinning_rows,
    _normalize_weight_row,
    _nudge_bone_weight,
    _pack_weight_pairs,
    _position3,
    _remap_weight_row,
    _require_clean_python_skeleton_state,
    _rotation_vec3,
    _row_tuple,
    _source_vertex_index_for_transfer,
    _transfer_vertex_indices,
    _valid_vertex_indices,
)
from cdmw.services.mesh_service_rebuild import MeshRebuildServiceMixin, _native_source_parse_eligible
from cdmw.services.mesh_service_replacement import MeshWorkingReplacementServiceMixin
from cdmw.services.mesh_service_materials import MeshResidentMaterialServiceMixin
from cdmw.services.mesh_single_file_rebuild import GROWING_ACTIONS, guard_left_out_islands, guard_single_file_topology
from cdmw.services.mesh_service_selection import (
    _apply_selection_operation_to_mesh,
    _command_selection,
    _prune_selection_to_mesh,
    _record_blocked_python_selection_fallback,
    _selected_skin_weight_vertex_count,
    _selection_after_working_mesh_replace,
)
from cdmw.services.mesh_service_reports import (
    _CHANGED_VERTEX_RESULT_TUPLE_LIMIT,
    _bounded_native_editor_changed_vertices,
    _changed_vertex_descriptor_for_result,
    _changed_vertex_indices_for_result,
    _coerce_index,
    _mesh_texture_edit_target_from_native_summary,
    _mesh_uv_summary_from_native,
    _mesh_workspace_summary_from_native,
    _native_editor_dirty_counts_from_report,
    _native_editor_report_affected_indices,
    _native_editor_report_changed_vertices,
    _native_editor_report_submesh_counts,
    _vec2,
)
from cdmw.services.mesh_service_payloads import (
    _LEGACY_SCREEN_CAMERA_FIELDS,
    _NATIVE_EDITOR_SCREEN_PAYLOAD_KEYS,
    _NATIVE_MATERIAL_OVERRIDE_KEYS,
    _native_editor_selection_payload,
    _native_editor_select_payload_for_params,
    _add_native_editor_screen_selection_payload,
    _native_editor_screen_payload,
    _native_editor_selection_target_indices,
    _native_editor_edit_payload,
    _native_editor_material_extra_attrs,
    _first_param,
    _material_route_value,
    _optional_int,
    _native_editor_transform_payload,
    _native_editor_transform_vec3_payload,
    _native_editor_stroke_phase,
    _native_editor_stroke_id,
    _mesh_edit_selection_signature,
    _native_editor_selection_payload_for_apply,
    _add_native_editor_binary_vertex_selection_payload,
    _native_editor_selection_request_for_apply, _native_editor_selection_signature_for_apply,
    _freeze_native_selection_value,
    _can_reuse_native_live_stroke_selection,
    _can_reuse_native_stroke_begin_selection,
    _can_reuse_native_stroke_begin_mesh_selection,
    _native_editor_selection_signature_matches_resident,
    _native_editor_vec3,
    _native_editor_positive_float,
    _native_editor_mirror_pairs_by_submesh,
    _native_editor_metrics,
    _native_editor_stroke_metrics,
    _prefixed_metrics,
    _coerce_metrics,
    _native_editor_json_value,
    _can_defer_native_live_history,
    _stop_event_from_params,
)
from cdmw.services.mesh_service_history import (
    _dispose_history_snapshot_without_state_failure,
    _reconcile_journal_depth,
    _capture_history_material_state,
    _capture_history_session_state,
    _restore_history_session_state,
    _restore_history_material_state,
    _restore_geometry_layer_structure,

    MeshHistoryServiceMixin,
    _history_metrics,
    _history_snapshot_retained_bytes,
    _history_stack_retained_bytes,
    _history_value_retained_bytes,
    _mesh_morph_profile_directory_state,
    _mesh_morph_profile_state_fingerprint,
    _native_submesh_snapshot_payload_bytes,
    _restore_mesh_morph_profile_directory_state,
    _validate_mesh_morph_profile_history_state,
)
from cdmw.services.mesh_service_morph import MeshMorphServiceMixin
from cdmw.services.mesh_service_object_transform import (
    MeshObjectTransformServiceMixin,
    mesh_source_bounds_pivot,
)
from cdmw.services.mesh_service_resident_transaction import apply_resident_interaction_transaction
from cdmw.services.mesh_service_uv import MeshUvServiceMixin
from cdmw.services.mesh_service_kernel import (
    _TANGENT_INVALIDATING_ACTIONS,
    _append_unique_diagnostics,
    _apply_native_editor_dirty_counts,
    _brush_selection_for_command,
    _command_may_change_topology,
    _diagnostic_count,
    _invalidate_tangents_after_edit,
    _mesh_count_hint,
    _mesh_structure_signature,
    _mode,
    _native_blocked_fallback_diagnostics,
    _native_editor_mesh_storage_signature,
    _operation_names_for_command,
    _operation_target_indices,
    _record_session_edit_operations,
    _records_history,
    _required_mode,
    _submesh_channel_changed,
    _truthy,
    _vector_has_non_identity_scale,
    _vector_has_value,
    _with_recomputed_normals,
)
_DEFAULT_MESH_HISTORY_BYTES = 256 * 1024 * 1024
from cdmw.services.mesh_service_native_session import (
    _LEGACY_DISPLAY_CLEANUP_ACTIONS,
    _NATIVE_EDITOR_SESSION_ACTIONS,
    _abandon_lost_native_editor_session,
    _allow_python_history_restore_fallback,
    _allow_python_history_snapshot_fallback,
    _allow_python_pose_preview_fallback,
    _allow_python_service_clone_fallback,
    _allow_python_skin_weight_fallback,
    _apply_native_editor_session_geometry_action,
    _apply_native_editor_session_selection_operation,
    _close_native_editor_session,
    _coerce_vertex_position_delta,
    _current_vertex_position_deltas,
    _delta_positions_by_vertex,
    _native_live_history_snapshot,
    _refresh_native_editor_session_if_mesh_changed,
    _restore_vertex_position_deltas,
    _sync_native_editor_session_to_working_mesh,
)
from cdmw.services.mesh_service_native_clone import (
    _clone_history_snapshot_for_python_fallback,
    _clone_mesh_for_service_native_snapshot,
    _clone_mesh_for_service_python_fallback,
    _clone_mesh_pair_for_service_python_fallback,
    _clone_mesh_pair_for_session_open,
    _copy_draft_validation_metadata,
    _copy_mesh_validation_metadata,
    _service_session_native_clone_supported,
)


def _visible_geometry_layer_indices(session: _MeshEditSession) -> tuple[int, ...]:
    visible: set[int] = set()
    for layer in session.geometry_layers:
        if layer.base or layer.visible:
            visible.update(layer.submesh_indices)
    return tuple(sorted(visible))


def _geometry_layer_state_payload(session: _MeshEditSession) -> dict[str, object]:
    return {
        "revision": session.geometry_layer_revision,
        "active_layer_id": session.active_geometry_layer_id,
        "clipboard_ready": session.native_clipboard_ready,
        "autosave_pending": (
            session.mesh_layer_project_path is not None
            and (session.revision, session.geometry_layer_revision) != session.mesh_layer_autosave_saved_key
        ),
        "autosave_error": session.mesh_layer_autosave_error,
        "workspace_mode": session.mesh_layer_workspace_mode,
        "loaded_generation": session.mesh_layer_loaded_generation,
        "layers": [
            {
                "layer_id": layer.layer_id,
                "name": layer.name,
                "submesh_indices": layer.submesh_indices,
                "visible": layer.visible,
                "base": layer.base,
                "active": layer.layer_id == session.active_geometry_layer_id,
            }
            for layer in session.geometry_layers
        ],
    }


def _geometry_layers_from_project_payload(
    payload: Mapping[str, object],
    submesh_count: int,
) -> tuple[_MeshGeometryLayer, ...]:
    raw_layers = payload.get("layers")
    if not isinstance(raw_layers, list):
        raise ValueError("Mesh layer project omitted its layer list")
    layers: list[_MeshGeometryLayer] = []
    seen_ids: set[str] = set()
    assigned_indices: set[int] = set()
    for raw_layer in raw_layers:
        if not isinstance(raw_layer, Mapping):
            raise ValueError("Mesh layer project contains a malformed layer")
        layer_id = str(raw_layer.get("layer_id") or "").strip()
        name = str(raw_layer.get("name") or "").strip()
        raw_indices = raw_layer.get("submesh_indices")
        if not layer_id or layer_id in seen_ids or not name or not isinstance(raw_indices, (list, tuple)):
            raise ValueError("Mesh layer project contains invalid layer identity metadata")
        try:
            indices = tuple(sorted({int(value) for value in raw_indices}))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Mesh layer project contains invalid submesh indices") from exc
        if any(index < 0 or index >= submesh_count for index in indices):
            raise ValueError("Mesh layer project layer indices exceed the saved mesh")
        if assigned_indices.intersection(indices):
            raise ValueError("Mesh layer project assigns one submesh to multiple layers")
        base = bool(raw_layer.get("base", False))
        visible = True if base else bool(raw_layer.get("visible", True))
        layers.append(
            _MeshGeometryLayer(
                layer_id=layer_id,
                name=name,
                submesh_indices=indices,
                visible=visible,
                base=base,
            )
        )
        seen_ids.add(layer_id)
        assigned_indices.update(indices)
    if not layers or layers[0].layer_id != "base" or not layers[0].base:
        raise ValueError("Mesh layer project must begin with Base mesh")
    if assigned_indices != set(range(submesh_count)):
        raise ValueError("Mesh layer project does not account for every saved submesh")
    return tuple(layers)


def _project_non_negative_int(value: object, *, field: str) -> int:
    try:
        parsed = int(value or 0)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Mesh layer project contains an invalid {field}") from exc
    if parsed < 0:
        raise ValueError(f"Mesh layer project contains an invalid {field}")
    return parsed


def _selection_without_submeshes(
    selection: MeshEditSelection,
    removed: set[int],
) -> MeshEditSelection:
    return MeshEditSelection(
        vertices_by_submesh=tuple(item for item in selection.vertices_by_submesh if item[0] not in removed),
        edges_by_submesh=tuple(item for item in selection.edges_by_submesh if item[0] not in removed),
        faces_by_submesh=tuple(item for item in selection.faces_by_submesh if item[0] not in removed),
        source_indices=tuple(index for index in selection.source_indices if index not in removed),
    )


def _selection_params_for_visible_geometry_layers(
    session: _MeshEditSession,
    params: Mapping[str, object],
) -> dict[str, object]:
    # Selection spans every visible layer; the active layer only receives layer
    # actions and new Parts. Morph & Refit and Rig select Parts in any layer.
    result = dict(params)
    allowed = _visible_geometry_layer_indices(session)
    result["allowed_submesh_indices"] = allowed
    raw_screen = result.get("_native_screen_selection_payload")
    if not isinstance(raw_screen, Mapping):
        return result
    screen = dict(raw_screen)
    for key in ("screen_brush", "screen_region"):
        value = screen.get(key)
        if isinstance(value, Mapping):
            screen[key] = {**dict(value), "source_submesh_indices": allowed}
    for key in ("screen_brushes", "screen_regions"):
        value = screen.get(key)
        if isinstance(value, (tuple, list)):
            screen[key] = [
                {**dict(item), "source_submesh_indices": allowed}
                for item in value
                if isinstance(item, Mapping)
            ]
    result["_native_screen_selection_payload"] = screen
    return result



def _attach_mesh_asset_status(mesh: ParsedMesh, original_data: bytes, *, run_roundtrip: bool) -> None:
    source_data = bytes(original_data or b"")
    setattr(mesh, "_cdmw_original_data", source_data)
    setattr(mesh, "_cdmw_mesh_asset_source_hash", hashlib.sha256(source_data).hexdigest() if source_data else "")
    asset = None
    try:
        asset = mesh_asset_from_parsed_mesh(mesh, source_data, source_path=str(mesh.path or ""))
    except Exception:
        asset = None
        setattr(mesh, "_cdmw_mesh_asset_parse_confidence", "failed")
        setattr(mesh, "_cdmw_mesh_asset_inferred_bone_count", 0)
        setattr(mesh, "_cdmw_mesh_asset_lods", ())
        setattr(mesh, "_cdmw_mesh_asset_material_slots", ())
        setattr(mesh, "_cdmw_mesh_asset_unknown_sections", ())
    else:
        setattr(mesh, "_cdmw_mesh_asset_parse_confidence", asset.parse_confidence)
        setattr(mesh, "_cdmw_mesh_asset_source_hash", asset.original_file_hash)
        setattr(mesh, "_cdmw_mesh_asset_lods", tuple(asset.lods))
        setattr(mesh, "_cdmw_mesh_asset_material_slots", tuple(asset.material_slots))
        setattr(mesh, "_cdmw_mesh_asset_unknown_sections", tuple(asset.unknown_sections))
        skeleton_info = asset.skeleton_info if isinstance(asset.skeleton_info, Mapping) else {}
        bone_count = _positive_int(skeleton_info.get("skeleton_bone_count")) or _positive_int(
            skeleton_info.get("inferred_bone_count")
        )
        setattr(mesh, "_cdmw_mesh_asset_inferred_bone_count", bone_count)
    if not run_roundtrip:
        if source_data:
            setattr(mesh, "_cdmw_no_op_roundtrip_deferred", True)
        return
    setattr(mesh, "_cdmw_no_op_roundtrip_deferred", False)
    try:
        # The asset view above describes exactly the mesh the parser lambda
        # returns, so the roundtrip reuses it instead of walking every vertex
        # a second time.
        result = roundtrip_mesh_bytes(
            source_data,
            str(mesh.path or ""),
            parser=lambda _data, _filename: mesh,
            asset=asset,
        )
        setattr(mesh, "_cdmw_no_op_roundtrip_report", dict(result.report))
    except Exception as exc:
        setattr(
            mesh,
            "_cdmw_no_op_roundtrip_report",
            {"result": "FAIL", "parse": "FAIL", "rebuild": "NOT_RUN", "error": str(exc)},
        )


#: The deferred no-op round-trip report, kept on the parsed meshes it was computed for.
_DEFERRED_ROUNDTRIP_REPORT_ATTR = "_cdmw_deferred_roundtrip_report"


def _ensure_session_roundtrip_report(session: _MeshEditSession) -> Mapping[str, object] | None:
    report = session.no_op_roundtrip_report
    if isinstance(report, Mapping):
        return report
    source_mesh = getattr(session, "source_coordinate_base_mesh", None) or session.base_mesh
    # Sessions can share these mesh objects (a shadow session's base, or its
    # source-coordinate base). The first one to compute leaves the report on the
    # meshes, so the others take it instead of seeing "not run".
    for shared in (source_mesh, session.base_mesh):
        cached = getattr(shared, _DEFERRED_ROUNDTRIP_REPORT_ATTR, None)
        if isinstance(cached, Mapping) and session.original_data:
            session.no_op_roundtrip_report = dict(cached)
            return session.no_op_roundtrip_report
    deferred = bool(
        getattr(source_mesh, "_cdmw_no_op_roundtrip_deferred", False)
        or getattr(session.base_mesh, "_cdmw_no_op_roundtrip_deferred", False)
    )
    if not deferred or not session.original_data:
        return report
    try:
        use_source_mesh = (
            source_mesh is getattr(session, "source_coordinate_base_mesh", None)
            and source_mesh is not None
        ) or bool(session.base_mesh_is_original_parse)
        if use_source_mesh and source_mesh is not None:
            result = roundtrip_mesh_bytes(
                session.original_data,
                str(getattr(source_mesh, "path", "") or ""),
                parser=lambda _data, _filename: source_mesh,
            )
        else:
            result = roundtrip_mesh_bytes(
                session.original_data,
                str(getattr(session.base_mesh, "path", "") or ""),
            )
        computed: dict[str, object] = dict(result.report)
    except Exception as exc:
        computed = {
            "result": "FAIL",
            "parse": "FAIL",
            "rebuild": "NOT_RUN",
            "error": str(exc),
        }
    session.no_op_roundtrip_report = computed
    for target in (session.base_mesh, source_mesh):
        if target is not None:
            setattr(target, _DEFERRED_ROUNDTRIP_REPORT_ATTR, dict(computed))
    for target in (session.base_mesh, session.working_mesh, source_mesh):
        if target is not None and getattr(target, "_cdmw_no_op_roundtrip_deferred", False):
            setattr(target, "_cdmw_no_op_roundtrip_deferred", False)
    return computed


def _session_roundtrip_status(session: _MeshEditSession) -> str:
    report = _ensure_session_roundtrip_report(session)
    if not isinstance(report, Mapping):
        return "not_run" if session.original_data else ""
    return str(report.get("result") or "FAIL")


def _session_roundtrip_byte_identical(session: _MeshEditSession) -> bool | None:
    report = _ensure_session_roundtrip_report(session)
    if not isinstance(report, Mapping) or "byte_identical" not in report:
        return None
    return bool(report.get("byte_identical"))


def _session_roundtrip_unexpected_differences(session: _MeshEditSession) -> int:
    report = _ensure_session_roundtrip_report(session)
    if not isinstance(report, Mapping):
        return 0
    try:
        return max(0, int(report.get("unexpected_differences") or 0))
    except (TypeError, ValueError):
        return 0


def _positive_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 0
    return number if number > 0 else 0


def _session_validation_skeleton_bone_count(session: _MeshEditSession) -> int | None:
    if session.skeleton is not None:
        return len(tuple(getattr(session.skeleton, "bones", ()) or ()))
    return session.mesh_asset_inferred_bone_count or None


def _developer_override_blocker_codes(
    report: MeshExportValidationReport,
    *,
    enabled: bool,
    output_path: str,
) -> tuple[str, ...]:
    if not enabled or not str(output_path or "").strip():
        return ()
    codes = tuple(str(issue.code or "").strip() for issue in report.blockers)
    if codes and all(code in DEVELOPER_OVERRIDABLE_REBUILD_BLOCKERS for code in codes):
        return codes
    return ()


def _developer_override_report_entries(reason: str, codes: Sequence[str]) -> tuple[str, ...]:
    if not codes:
        return ()
    text = str(reason or "").strip() or "Developer-mode unsafe rebuild override."
    return (
        "developer_override=true",
        f"override_reason={text}",
        f"unsafe_conditions={', '.join(codes)}",
    )


def _load_mesh_bytes(data: bytes, source_path: Path | str, *, run_roundtrip: bool) -> ParsedMesh:
    source_name = str(source_path)
    if not is_mesh_file(source_name):
        raise ValueError(f"Unsupported mesh file type: {Path(source_name).suffix or source_name}")
    source_data = bytes(data)
    mesh = parse_mesh(source_data, source_name)
    if not isinstance(mesh, ParsedMesh):
        raise TypeError("mesh parser did not return ParsedMesh")
    if not str(mesh.path or "").strip():
        mesh.path = source_name
    refresh_mesh_totals(mesh)
    _attach_mesh_asset_status(mesh, source_data, run_roundtrip=run_roundtrip)
    return mesh


def _load_mesh_file(path: Path | str, *, run_roundtrip: bool) -> ParsedMesh:
    source_path = Path(path).expanduser()
    if normalize_mesh_format(source_path.suffix) in FREE_EDIT_WORKING_MESH_FORMATS:
        # A model from outside the archives: edited as it is and written as a Free Edit package.
        # One that CDMW exported names the game file it came from, but nothing here can write that.
        from cdmw.modding.scene_importer import import_scene_mesh_with_report

        mesh = import_scene_mesh_with_report(source_path, attach_roundtrip_sidecar=False).mesh
        mesh.format, mesh.path = normalize_mesh_format(source_path.suffix), source_path.as_posix()
        return mesh
    if not is_mesh_file(str(source_path)):
        raise ValueError(f"Unsupported mesh file type: {source_path.suffix or source_path}")
    return _load_mesh_bytes(source_path.read_bytes(), source_path, run_roundtrip=run_roundtrip)


def _mesh_session_source_context(
    mesh: ParsedMesh,
    original_data: bytes,
) -> tuple[str, Path | None, Path | None, Mapping[str, object]]:
    discovered = discover_mesh_layer_project_context(mesh)
    source_hash = str(
        getattr(mesh, "_cdmw_mesh_asset_source_hash", "")
        or getattr(mesh, "_cdmw_sidecar_source_asset_hash", "")
        or discovered.get("source_asset_sha256", "")
        or (hashlib.sha256(original_data).hexdigest() if original_data else "")
    ).strip().lower()
    project_text = str(
        getattr(mesh, "_cdmw_mesh_layer_project_path", "")
        or discovered.get("project_path", "")
        or ""
    ).strip()
    manifest_text = str(
        getattr(mesh, "_cdmw_modify_original_workspace_manifest_path", "")
        or discovered.get("manifest_path", "")
        or ""
    ).strip()
    project_path = Path(project_text).expanduser().resolve() if project_text else None
    manifest_path = Path(manifest_text).expanduser().resolve() if manifest_text else None
    return source_hash, project_path, manifest_path, discovered


def _mesh_session_output_context(mesh: ParsedMesh) -> tuple[str, int, object]:
    mesh_format = normalize_mesh_format(getattr(mesh, "format", ""))
    try:
        lod_index = max(
            0,
            int(
                getattr(
                    mesh,
                    "active_lod_index",
                    getattr(mesh, "displayed_lod_index", 0),
                )
                or 0
            ),
        )
    except (TypeError, ValueError, OverflowError):
        lod_index = 0
    return mesh_format, lod_index, output_policy_state(mesh_format, lod_index=lod_index)


def _loaded_viewport_hidden_parts(loaded: Mapping[str, object], submesh_count: int) -> tuple[int, ...]:
    viewport = loaded.get("viewport")
    raw = viewport.get("hidden_parts") if isinstance(viewport, Mapping) else ()
    if not isinstance(raw, list):
        return ()
    return tuple(sorted({item for item in raw if isinstance(item, int) and not isinstance(item, bool)
                         and 0 <= item < submesh_count}))


def _apply_loaded_mesh_layer_project(
    session: _MeshEditSession,
    loaded: Mapping[str, object] | None,
    submesh_count: int,
) -> None:
    if loaded is None:
        session.geometry_layers = (
            _MeshGeometryLayer(
                layer_id="base",
                name="Base mesh",
                submesh_indices=tuple(range(submesh_count)),
                visible=True,
                base=True,
            ),
        )
        return
    raw_transform = loaded.get("object_transform")
    if isinstance(raw_transform, Mapping) and raw_transform:
        session.object_transform = MeshObjectTransformState(
            location=tuple(raw_transform.get("location", (0.0, 0.0, 0.0))),
            rotation_degrees=tuple(raw_transform.get("rotation_degrees", (0.0, 0.0, 0.0))),
            scale=tuple(raw_transform.get("scale", (1.0, 1.0, 1.0))),
            pivot=tuple(raw_transform.get("pivot", session.object_transform.pivot)),
        )
    session.geometry_layers = _geometry_layers_from_project_payload(loaded, submesh_count)
    session.active_geometry_layer_id = str(loaded.get("active_layer_id") or "base")
    if not any(
        layer.layer_id == session.active_geometry_layer_id and layer.visible
        for layer in session.geometry_layers
    ):
        session.active_geometry_layer_id = "base"
    session.geometry_layer_copy_counter = _project_non_negative_int(
        loaded.get("copy_counter"),
        field="copy counter",
    )
    session.geometry_layer_revision = _project_non_negative_int(
        loaded.get("layer_revision"),
        field="layer revision",
    )
    session.mesh_layer_loaded_generation = str(loaded.get("loaded_generation") or "")
    session.mesh_layer_autosave_saved_key = (session.revision, session.geometry_layer_revision)


class MeshHistoryJournalError(RuntimeError):
    """A saved history step could not be restored; the current state is unchanged."""


def _recovery_point_size(session: _MeshEditSession, project_root: Path, generation: str) -> int:
    """The recovery point's size, walked once per generation: a recovery point is
    written under a new generation name each time, so a name keeps its size."""

    from cdmw.services.mesh_history_journal import generation_size

    cached = session.history_recovery_size
    if cached is not None and cached[0] == generation:
        return cached[1]
    size = generation_size(project_root, generation)
    session.history_recovery_size = (generation, size)
    return size


def _draft_holds_only_unfinished_edits(project_path: Path) -> bool:
    """The draft has no published state, only a Mesh Editor's recovery point (P14)."""

    from cdmw.services.mesh_history_journal import read_editor_recovery

    project = Path(project_path)
    return not project.is_file() and read_editor_recovery(project.parent) is not None


def _published_by_an_untouched_close(project_root: Path, generation: str, recovery: Mapping[str, object]) -> bool:
    """``generation`` is the draft's state only because a session that changed
    nothing published it, after a recovery point made from "no state yet".

    In 0.12.0-alpha.6, closing a draft that had only restored its unfinished edits
    wrote the game's file, untouched, as the draft's first state, and the recovery
    point was then refused as made from an earlier state. Such a state holds
    nothing the user made, so the recovery point may still be restored over it.
    Anything else the draft holds, however small, keeps the refusal.
    """

    import json

    from cdmw.services import mesh_history_journal as journal
    from cdmw.services.mesh_layer_project_service import MESH_LAYER_GENERATION_FORMAT

    if not generation or str(recovery.get("base_generation") or ""):
        return False
    root = Path(project_root)
    try:
        descriptor = json.loads(filesystem_path(root / "mesh_layer_project.json").read_text(encoding="utf-8"))
        if not isinstance(descriptor, Mapping) or str(descriptor.get("current_generation") or "") != generation:
            return False
        if str(descriptor.get("previous_generation") or ""):
            return False  # the draft was saved more than once
        digest = str(descriptor.get("current_generation_manifest_sha256") or "").strip().lower()
        if not digest or journal.generation_digest(root, generation) != digest:
            return False
        payload = json.loads(filesystem_path(root / generation / "generation.json").read_text(encoding="utf-8"))
        current = journal.read_journal(root)
    except (OSError, TypeError, ValueError):
        return False
    if not isinstance(payload, Mapping) or payload.get("format") != MESH_LAYER_GENERATION_FORMAT:
        return False  # replacement, hair, cloth, jiggle or Morph & Refit state
    transform = payload.get("object_transform") or {}
    untouched = (
        payload.get("mesh_revision") == 0 and payload.get("layer_revision") == 0
        and not payload.get("edit_operations") and not payload.get("requires_edit_operations")
        and payload.get("archive_refit") is None
        and isinstance(transform, Mapping)
        and tuple(transform.get("location") or (0.0, 0.0, 0.0)) == (0.0, 0.0, 0.0)
        and tuple(transform.get("rotation_degrees") or (0.0, 0.0, 0.0)) == (0.0, 0.0, 0.0)
        and tuple(transform.get("scale") or (1.0, 1.0, 1.0)) == (1.0, 1.0, 1.0)
    )
    if not untouched:
        return False
    # Written after the recovery point, and the only step the draft's history has.
    if float(payload.get("created_at") or 0.0) < float(recovery.get("saved_at") or 0.0):
        return False
    if current.unreadable_lines or any(record.generation != generation for record in current.records):
        return False
    return True


def _open_history_journal(session: _MeshEditSession, project_path: Path) -> None:
    """Place a reopened draft at its step in the history journal (P14)."""

    from cdmw.services.mesh_history_journal import read_journal

    try:
        journal = read_journal(Path(project_path).parent)
    except (OSError, ValueError) as exc:
        # The draft opens without its history, and this session never writes the
        # journal: from depth 0 the next save would delete every step (8.8 R8).
        session.history_journal_readonly = f"{type(exc).__name__}: {exc}"
        return
    if journal.unreadable_lines:
        session.history_journal_readonly = f"{journal.unreadable_lines} line(s) of the history could not be read"
    record = journal.record_for(session.mesh_layer_loaded_generation) if session.mesh_layer_loaded_generation else None
    if record is None and not journal.records and session.mesh_layer_loaded_generation:
        session.history_journal_base_generation = str(session.mesh_layer_loaded_generation)
    if record is not None:
        session.history_journal_depth = record.depth
    elif journal.records:
        session.history_journal_depth = journal.records[-1].depth + 1


def _morph_profile_active(service: object, session: _MeshEditSession) -> bool:
    """Morph & Refit has a profile open, whose state a journal step does not hold."""

    cache = getattr(service, "_morph_sessions", {}).get(session.session_id)
    return cache is not None and getattr(cache, "profile", None) is not None


def _history_journal_of(session: _MeshEditSession):
    """The session's journal, read again only when its file changed."""

    from cdmw.services.mesh_history_journal import Journal, journal_path, read_journal

    if session.mesh_layer_project_path is None:
        return Journal()
    project_root = Path(session.mesh_layer_project_path).parent
    try:
        stat = journal_path(project_root).stat()
    except OSError:
        return Journal()
    key = (str(project_root), stat.st_mtime_ns, stat.st_size)
    cached = session.history_journal_cache
    if cached is not None and cached[0] == key:
        return cached[1]
    journal = read_journal(project_root)
    session.history_journal_cache = (key, journal)
    return journal


def _clear_requested_recovery(session: _MeshEditSession, project_root: Path) -> None:
    """The draft now holds what an editor finished: remove that editor's recovery point
    (section 8.7 A1), but never one a newer editor wrote meanwhile (8.8 R13)."""

    from cdmw.services.mesh_history_journal import clear_editor_recovery, read_editor_recovery

    if not session.history_recovery_clear_on_save:
        return
    session.history_recovery_clear_on_save = False
    requested, session.history_recovery_clear_generation = session.history_recovery_clear_generation, ""
    current = read_editor_recovery(project_root)
    if current is not None and requested and str(current["generation"]) == requested:
        clear_editor_recovery(project_root)


def _history_clean(session: _MeshEditSession) -> bool:
    if session.mesh_layer_project_path is None:
        # Layer renames, visibility and activation move the layer revision only.
        key = (int(session.revision), int(session.geometry_layer_revision))
        if session.history_clean_key is not None:
            return key == session.history_clean_key
        return not session.undo_stack and not session.geometry_layer_revision
    if (session.revision, session.geometry_layer_revision) != session.mesh_layer_autosave_saved_key:
        return False
    try:
        clean = _history_journal_of(session).clean_generation
    except OSError:
        return False
    return bool(clean) and clean == session.mesh_layer_loaded_generation


def _journal_step_target(session: _MeshEditSession, direction: int):
    """The draft step a journal undo (-1) or redo (+1) would load, or None (P14)."""

    from cdmw.services.mesh_history_journal import KIND_DRAFT

    if session.undo_stack or (direction > 0 and session.redo_stack):
        return None  # the in-memory history goes first
    _reconcile_journal_depth(session)
    if direction > 0 and session.history_journal_edited:
        return None  # an edit since the last record ends the journal's future
    try:
        journal = _history_journal_of(session)
    except OSError:
        return None
    depth = session.history_journal_depth
    candidates = [record for record in journal.records if record.kind == KIND_DRAFT]
    if direction < 0:
        earlier = [record for record in candidates if record.depth < depth]
        return earlier[-1] if earlier else None
    later = [record for record in candidates if record.depth > depth]
    return later[0] if later else None


def _install_journal_state(session: _MeshEditSession, snapshot: _MeshHistorySnapshot) -> _MeshRestoreOutcome:
    """Install a loaded journal state; unlike an undo, nothing is captured to return to."""

    before_signature = _mesh_structure_signature(session.working_mesh)
    previous_mesh = session.working_mesh
    session.working_mesh = snapshot.mesh
    # A saved state holds its parts' material bindings as paths into caches that are
    # rebuilt and pruned. Unedited materials take this session's bindings instead.
    from cdmw.services.mesh_preview_material_source import adopt_current_material_bindings

    try:
        adopt_current_material_bindings(session.working_mesh, previous_mesh)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        pass  # the state is installed as saved; its materials are prepared again on demand
    session.mode = snapshot.mode
    session.selection = snapshot.selection
    session.edit_operations = tuple(snapshot.edit_operations)
    if snapshot.object_transform is not None:
        session.object_transform = snapshot.object_transform
    session.native_editor_selection_signature = ()
    _restore_history_session_state(session, snapshot)
    after_signature = _mesh_structure_signature(session.working_mesh)
    topology_changed, affected, delta = _restore_topology_delta(before_signature, after_signature)
    return _MeshRestoreOutcome(
        snapshot=None, topology_changed=topology_changed, affected_submesh_indices=affected,
        submesh_count_delta=delta, submesh_counts=after_signature,
    )


def _journal_snapshot(session: _MeshEditSession, mesh: ParsedMesh, loaded: Mapping[str, object]) -> _MeshHistorySnapshot:
    """A full-state history entry holding one loaded journal generation."""

    layers = _geometry_layers_from_project_payload(loaded, len(mesh.submeshes))
    active = str(loaded.get("active_layer_id") or "base")
    if not any(layer.layer_id == active and layer.visible for layer in layers):
        active = "base"
    raw_transform = loaded.get("object_transform")
    transform = session.object_transform
    if isinstance(raw_transform, Mapping) and raw_transform:
        transform = MeshObjectTransformState(
            location=tuple(raw_transform.get("location", (0.0, 0.0, 0.0))),
            rotation_degrees=tuple(raw_transform.get("rotation_degrees", (0.0, 0.0, 0.0))),
            scale=tuple(raw_transform.get("scale", (1.0, 1.0, 1.0))),
            pivot=tuple(raw_transform.get("pivot", session.object_transform.pivot)),
        )
    return _MeshHistorySnapshot(
        mesh=mesh,
        mode=session.mode,
        selection=MeshEditSelection(),
        edit_operations=tuple(loaded.get("edit_operations") or ()),
        history_action="journal_step",
        history_label="Saved step",
        geometry_layers=layers,
        active_geometry_layer_id=active,
        geometry_layer_copy_counter=_project_non_negative_int(loaded.get("copy_counter"), field="copy counter"),
        restore_geometry_layer_state=True,
        object_transform=transform,
        archive_refit_context=loaded.get("archive_refit_context"),
        restore_archive_refit_context=True,
        replacement_state=loaded.get("replacement_state"),
        restore_replacement_state=True,
        hair_state=loaded.get("hair_state"),
        restore_hair_state=True,
        requires_edit_operations=bool(loaded.get("requires_edit_operations", False)),
    )


@dataclass(slots=True)
class _MeshServiceSessionLayerCore(
    MeshRiggingServiceMixin,
    MeshResidentMaterialServiceMixin,
    MeshWorkingReplacementServiceMixin,
    MeshRebuildServiceMixin,
    MeshHistoryServiceMixin,
    MeshMorphServiceMixin,
    MeshObjectTransformServiceMixin,
):
    settings: object | None = None
    max_history: int = 64
    max_history_bytes: int = _DEFAULT_MESH_HISTORY_BYTES
    _sessions: dict[str, _MeshEditSession] = field(default_factory=dict)
    _morph_sessions: dict[str, object] = field(default_factory=dict)
    _refit_shape_recoveries: dict[str, object] = field(default_factory=dict)

    def load_mesh_bytes(self, data: bytes, source_path: Path | str, *, run_roundtrip: bool = False) -> ParsedMesh:
        return _load_mesh_bytes(data, source_path, run_roundtrip=run_roundtrip)

    def load_mesh_file(self, path: Path | str, *, run_roundtrip: bool = False) -> ParsedMesh:
        return _load_mesh_file(path, run_roundtrip=run_roundtrip)

    def capture_export_snapshot(
        self,
        session_id: str,
        *,
        stop_event: object | None = None,
        expected_mesh_revision: int | None = None,
        include_textures: bool = True,
    ):
        if stop_event is not None and getattr(stop_event, "is_set", lambda: False)():
            raise RunCancelled("Export snapshot cancelled")
        session = self._session(session_id)
        with session.export_lock:
            _ensure_session_roundtrip_report(session)
        # slots=True creates a new class. Python 3.13 can retain the original
        # class in the implicit super() closure, breaking Blender and Build Mod.
        return super(_MeshServiceSessionLayerCore, self).capture_export_snapshot(
            session_id,
            stop_event=stop_event,
            expected_mesh_revision=expected_mesh_revision,
            include_textures=include_textures,
        )

    def open_edit_session(
        self,
        mesh: ParsedMesh,
        *,
        session_id: str | None = None,
        mode: str = "object",
        load_layer_project: bool = True,
        adopt_owned_mesh: bool = False,
        adopt_parsed_mesh: bool = False,
        shared_base_mesh: ParsedMesh | None = None,
    ) -> MeshEditSessionView:
        if not isinstance(mesh, ParsedMesh):
            raise TypeError("mesh must be a ParsedMesh")
        mode = _mode(mode)
        session_key = str(session_id or uuid4())
        original_data = bytes(getattr(mesh, "_cdmw_original_data", b"") or b"")
        (
            source_asset_hash,
            project_path,
            workspace_manifest_path,
            discovered_project,
        ) = _mesh_session_source_context(mesh, original_data)
        draft_plan = getattr(mesh, "_cdmw_mesh_draft_plan", None)
        seed_text = str(getattr(mesh, "_cdmw_mesh_layer_seed_project_path", "") or "").strip()
        if not load_layer_project:
            project_path = None
            workspace_manifest_path = None
            discovered_project = {}
            draft_plan = None
            seed_text = ""
        # A seed project is restored, but saving continues into the session's
        # own project, so the draft it came from keeps its state.
        load_project_path = Path(seed_text).expanduser().resolve() if seed_text else project_path
        has_layer_project = load_project_path is not None and load_project_path.is_file()
        mesh_format, lod_index, initial_output_policy = _mesh_session_output_context(mesh)
        if adopt_owned_mesh:
            if load_layer_project:
                raise ValueError(
                    "an adopted owned mesh cannot load a mutable layer project"
                )
            # This path is only for a caller that already made an isolated,
            # disposable clone. Retain that clone as the working document and
            # reuse a verified immutable base snapshot when supplied.
            working_mesh = mesh
            if shared_base_mesh is not None:
                if shared_base_mesh is mesh:
                    raise ValueError(
                        "shared_base_mesh must be distinct from the adopted working mesh"
                    )
                base_mesh = shared_base_mesh
            else:
                base_mesh = _clone_mesh_for_service_native_snapshot(
                    mesh,
                    "session.open_adopted_base_clone",
                    "Python adopted-session base clone fallback blocked while native mesh core is available",
                )
        elif adopt_parsed_mesh:
            # Caller owns this freshly parsed mesh exclusively: adopt it for one
            # side of the (working, base) pair and clone only the other side.
            levels = getattr(mesh, "lod_levels", None)
            if levels and lod_index == 0 and levels[0] is mesh.submeshes:
                mesh.lod_levels = []
            if has_layer_project:
                base_mesh = mesh
                working_mesh = _clone_mesh_for_service_native_snapshot(
                    mesh,
                    "session.open_adopted_working_clone",
                    "Python adopted-session working clone fallback blocked while native mesh core is available",
                )
            else:
                working_mesh = mesh
                base_mesh = _clone_mesh_for_service_native_snapshot(
                    mesh,
                    "session.open_adopted_base_clone",
                    "Python adopted-session base clone fallback blocked while native mesh core is available",
                )
        else:
            working_mesh, base_mesh = _clone_mesh_pair_for_session_open(mesh)
        loaded_layer_project: Mapping[str, object] | None = None
        base_is_restored_draft = False
        base_mesh_is_original_parse = _native_source_parse_eligible(mesh, original_data)
        if has_layer_project:
            loaded_layer_project = load_mesh_layer_project(
                working_mesh,
                load_project_path,
                expected_source_asset_sha256=source_asset_hash,
            )
            if loaded_layer_project is not None:
                from cdmw.services.mesh_layer_project_service import draft_retains_original_channel_base
                # A draft over a game file keeps that file's parse as its base, as the
                # session had before it closed. Exact output folds pasted copies and
                # finds an unchanged Build against it; with the restored mesh as the
                # base, an unchanged Build matched it and wrote the game file as is.
                if not base_mesh_is_original_parse and not draft_retains_original_channel_base(
                    loaded_layer_project, base_mesh, working_mesh,
                ):
                    base_is_restored_draft = True
                    base_mesh = _clone_mesh_for_service_native_snapshot(
                        working_mesh,
                        "session.layer_project_base_clone",
                        "Python layer-project base clone fallback blocked while native mesh core is available",
                    )
        if working_mesh is not mesh:
            if loaded_layer_project is None:
                _copy_mesh_validation_metadata(mesh, working_mesh)
            else:
                _copy_draft_validation_metadata(mesh, working_mesh)
        if base_mesh is not mesh and base_mesh is not shared_base_mesh:
            if base_is_restored_draft:
                _copy_draft_validation_metadata(mesh, base_mesh)
            else:
                _copy_mesh_validation_metadata(mesh, base_mesh)
        if getattr(mesh, "_cdmw_no_op_roundtrip_deferred", False) and getattr(
            mesh, "_cdmw_no_op_roundtrip_report", None
        ) is None:
            setattr(base_mesh, "_cdmw_no_op_roundtrip_deferred", True)
            setattr(working_mesh, "_cdmw_no_op_roundtrip_deferred", True)
        refresh_mesh_totals(working_mesh)
        session = _MeshEditSession(
            session_id=session_key,
            base_mesh=base_mesh,
            working_mesh=working_mesh,
            original_data=original_data,
            mesh_asset_parse_confidence=str(getattr(mesh, "_cdmw_mesh_asset_parse_confidence", "") or ""),
            mesh_asset_source_hash=source_asset_hash,
            mesh_asset_source_size=(
                _positive_int(getattr(mesh, "_cdmw_sidecar_source_asset_size", 0)) or len(original_data)
            ),
            mesh_asset_inferred_bone_count=_positive_int(getattr(mesh, "_cdmw_mesh_asset_inferred_bone_count", 0)),
            no_op_roundtrip_report=getattr(mesh, "_cdmw_no_op_roundtrip_report", None),
            sidecar_warnings=tuple(getattr(mesh, "_cdmw_sidecar_warnings", ()) or ()),
            edit_operations=tuple(getattr(mesh, "_cdmw_edit_operations", ()) or ()),
            requires_edit_operations=bool(getattr(mesh, "_cdmw_requires_edit_operations", False))
            or (
                bool(getattr(mesh, "_cdmw_imported_from_obj", False))
                and bool(getattr(mesh, "_cdmw_obj_sidecar_present", False))
            ),
            base_mesh_is_original_parse=base_mesh_is_original_parse,
            mesh_format=mesh_format,
            lod_index=lod_index,
            output_policy=initial_output_policy.policy.value,
            output_destination=initial_output_policy.output_destination,
            output_destination_ready=initial_output_policy.destination_ready,
            mode=mode,
            object_transform=MeshObjectTransformState(
                pivot=mesh_source_bounds_pivot(base_mesh),
            ),
            mesh_layer_project_path=project_path,
            mesh_layer_workspace_manifest_path=workspace_manifest_path,
            mesh_layer_workspace_mode=str(
                getattr(mesh, "_cdmw_modify_original_workspace_mode", "")
                or discovered_project.get("workspace_mode", "")
                or ""
            ),
        )
        _apply_loaded_mesh_layer_project(
            session,
            loaded_layer_project,
            len(working_mesh.submeshes),
        )
        if project_path is not None:
            _open_history_journal(session, project_path)
        if project_path is not None and draft_plan is not None:
            session.mesh_draft_plan = draft_plan
            # An untouched session has nothing to save; its first accepted
            # edit creates the draft folder.
            session.mesh_layer_autosave_saved_key = (session.revision, session.geometry_layer_revision)
        elif project_path is not None and _draft_holds_only_unfinished_edits(project_path):
            # The draft never finished a state: all it holds is a Mesh Editor's
            # recovery point, made from "no state yet". This session is the game's
            # file as it opened, so it has nothing to save either. Publishing it on
            # close gave the draft a state the recovery point was not made from, and
            # the unfinished edits were refused the next time the draft opened.
            session.mesh_layer_autosave_saved_key = (session.revision, session.geometry_layer_revision)
        if loaded_layer_project is not None:
            session.viewport_hidden_parts = _loaded_viewport_hidden_parts(
                loaded_layer_project, len(working_mesh.submeshes),
            )
            if "edit_operations" in loaded_layer_project:
                session.edit_operations = tuple(loaded_layer_project["edit_operations"])
                session.requires_edit_operations = bool(loaded_layer_project.get("requires_edit_operations", False))
            session.archive_refit_context = loaded_layer_project.get("archive_refit_context")
            use_replacement_state(session, loaded_layer_project.get("replacement_state"))
            session.hair_state = loaded_layer_project.get("hair_state")
            if session.replacement_state is not None:
                session.output_policy = MeshOutputPolicy.REPLACEMENT_GAME_ASSET.value
        self._sessions[session_key] = session
        if loaded_layer_project is not None and loaded_layer_project.get("morph_payload") is not None:
            from cdmw.services.mesh_morph_draft import restore_morph_draft
            try:
                restore_morph_draft(self, session, loaded_layer_project["morph_payload"])
            except Exception:
                self.close_edit_session(session_key, force_without_saving=True)
                raise
        return self.session_view(session_key)

    def geometry_layer_state(self, session_id: str) -> dict[str, object]:
        session = self._session(session_id)
        with session.export_lock:
            return _geometry_layer_state_payload(session)

    def copy_selection(
        self,
        session_id: str,
        *,
        target: str = "vertex",
        selection: MeshEditSelection | None = None,
        stop_event: threading.Event | None = None,
    ) -> MeshEditResult:
        session = self._session(session_id)
        with session.export_lock:
            normalized_target = str(target or "vertex").strip().lower()
            normalized_target = {"vertices": "vertex", "wires": "edge", "wire": "edge", "edges": "edge", "faces": "face"}.get(
                normalized_target, normalized_target
            )
            if normalized_target not in {"vertex", "edge", "face"}:
                raise ValueError(f"Unsupported Mesh Editor copy target: {target}")
            if not native_mesh_core_available():
                raise RuntimeError("native Mesh Editor clipboard is unavailable")
            _refresh_native_editor_session_if_mesh_changed(session)
            if not session.native_editor_session_ready:
                opened = open_native_mesh_editor_session(
                    session.working_mesh,
                    session.session_id,
                    stop_event=stop_event,
                    timeout_seconds=10.0,
                )
                if opened is None:
                    raise RuntimeError("native Mesh Editor clipboard session failed to open")
                note_native_editor_session_open(session)
                session.native_editor_mesh_signature = _native_editor_mesh_storage_signature(session.working_mesh)
            effective_selection = selection if selection is not None else session.selection
            effective_selection = _prune_selection_to_mesh(session.working_mesh, effective_selection)
            selection_payload = _native_editor_selection_payload(effective_selection)
            selected = select_native_mesh_editor_session(
                session.session_id,
                selection_payload,
                operation="replace",
                stop_event=stop_event,
                timeout_seconds=5.0,
            )
            if selected is None:
                raise RuntimeError("native Mesh Editor clipboard selection sync failed")
            report = copy_native_mesh_editor_session(
                session.session_id,
                target=normalized_target,
                stop_event=stop_event,
                timeout_seconds=5.0,
            )
            if report is None:
                message = str(last_native_mesh_core_job_error() or "").strip()
                if "No complete faces selected to copy" in message:
                    raise RuntimeError("No complete faces selected to copy")
                raise RuntimeError(message or "native Mesh Editor copy failed")
            session.native_editor_selection_signature = _mesh_edit_selection_signature(effective_selection)
            session.native_clipboard_ready = True
            from cdmw.services.mesh_asset_context import is_item_set
            if is_item_set(session.archive_refit_context):
                from cdmw.services.mesh_item_set_editing import selected_asset_ids
                owners, _indices = selected_asset_ids(self.working_mesh(session_id), session.archive_refit_context, effective_selection)
                session.item_set_clipboard_assets = frozenset(owners)
            return self._result(session, "copy", metrics=_native_editor_metrics(report))

    def paste_selection(self, session_id: str) -> MeshEditResult:
        session = self._session(session_id)
        with session.export_lock:
            if not session.native_clipboard_ready:
                raise RuntimeError("Mesh Editor clipboard is empty")
            layers_before = session.geometry_layers
            active_before = session.active_geometry_layer_id
            counter_before = session.geometry_layer_copy_counter
            result = self.apply_command(
                session_id,
                MeshEditCommand(
                    action="paste",
                    selection=session.selection,
                    params={"_geometry_layer_paste_internal": True},
                    mode="edit",
                    label="Paste",
                ),
            )
            if not result.ok:
                return result
            pasted_indices = tuple(sorted(set(result.affected_submesh_indices)))
            if not pasted_indices:
                raise RuntimeError("Mesh Editor paste returned no geometry")
            session.geometry_layer_copy_counter += 1
            layer_id = f"selection-copy-{session.geometry_layer_copy_counter}"
            session.geometry_layers = session.geometry_layers + (
                _MeshGeometryLayer(
                    layer_id=layer_id,
                    name=f"Selection copy {session.geometry_layer_copy_counter}",
                    submesh_indices=pasted_indices,
                ),
            )
            session.active_geometry_layer_id = layer_id
            session.geometry_layer_revision += 1
            if session.undo_stack and session.undo_stack[-1].native_editor_history:
                marker = session.undo_stack[-1]
                marker.geometry_layers = layers_before
                marker.active_geometry_layer_id = active_before
                marker.geometry_layer_copy_counter = counter_before
                marker.retained_bytes = 0
                marker.retained_bytes = _history_snapshot_retained_bytes(marker)
            self._schedule_mesh_layer_autosave(session)
            return result

    def activate_geometry_layer(self, session_id: str, layer_id: str) -> dict[str, object]:
        session = self._session(session_id)
        with session.export_lock:
            requested = str(layer_id or "").strip()
            if not any(layer.layer_id == requested for layer in session.geometry_layers):
                raise KeyError(f"Unknown Mesh Editor layer: {requested}")
            if session.active_geometry_layer_id != requested:
                session.active_geometry_layer_id = requested
                session.geometry_layer_revision += 1
                self._schedule_mesh_layer_autosave(session)
            return _geometry_layer_state_payload(session)

    def rename_geometry_layer(self, session_id: str, layer_id: str, name: str) -> dict[str, object]:
        session = self._session(session_id)
        with session.export_lock:
            requested = str(layer_id or "").strip()
            normalized_name = str(name or "").strip()
            if not normalized_name:
                raise ValueError("Layer name cannot be empty")
            updated: list[_MeshGeometryLayer] = []
            found = False
            for layer in session.geometry_layers:
                if layer.layer_id != requested:
                    updated.append(layer)
                    continue
                found = True
                if layer.base:
                    raise ValueError("Base mesh cannot be renamed")
                updated.append(replace(layer, name=normalized_name))
            if not found:
                raise KeyError(f"Unknown Mesh Editor layer: {requested}")
            session.geometry_layers = tuple(updated)
            session.geometry_layer_revision += 1
            self._schedule_mesh_layer_autosave(session)
            return _geometry_layer_state_payload(session)

    def set_geometry_layer_visibility(
        self,
        session_id: str,
        layer_id: str,
        visible: bool,
    ) -> dict[str, object]:
        session = self._session(session_id)
        with session.export_lock:
            requested = str(layer_id or "").strip()
            updated: list[_MeshGeometryLayer] = []
            changed = False
            found = False
            hidden_indices: tuple[int, ...] = ()
            for layer in session.geometry_layers:
                if layer.layer_id != requested:
                    updated.append(layer)
                    continue
                found = True
                if layer.base and not visible:
                    raise ValueError("Base mesh is always visible")
                replacement = replace(layer, visible=bool(visible))
                changed = replacement != layer
                hidden_indices = layer.submesh_indices
                updated.append(replacement)
            if not found:
                raise KeyError(f"Unknown Mesh Editor layer: {requested}")
            session.geometry_layers = tuple(updated)
            if changed and not visible:
                if session.active_geometry_layer_id == requested:
                    session.active_geometry_layer_id = "base"
                self._replace_geometry_layer_selection_locked(
                    session,
                    _selection_without_submeshes(session.selection, set(hidden_indices)),
                )
            if changed:
                session.geometry_layer_revision += 1
                self._schedule_mesh_layer_autosave(session)
            return _geometry_layer_state_payload(session)

    def move_geometry_layer(self, session_id: str, layer_id: str, direction: int) -> dict[str, object]:
        session = self._session(session_id)
        with session.export_lock:
            requested = str(layer_id or "").strip()
            layers = list(session.geometry_layers)
            index = next((offset for offset, layer in enumerate(layers) if layer.layer_id == requested), -1)
            if index < 0:
                raise KeyError(f"Unknown Mesh Editor layer: {requested}")
            if layers[index].base:
                raise ValueError("Base mesh cannot be reordered")
            destination = index + (-1 if int(direction) < 0 else 1)
            destination = max(1, min(len(layers) - 1, destination))
            if destination != index:
                layers.insert(destination, layers.pop(index))
                session.geometry_layers = tuple(layers)
                session.geometry_layer_revision += 1
                self._schedule_mesh_layer_autosave(session)
            return _geometry_layer_state_payload(session)

    def delete_geometry_layer(self, session_id: str, layer_id: str) -> MeshEditResult:
        session = self._session(session_id)
        with session.export_lock:
            requested = str(layer_id or "").strip()
            layer = next((item for item in session.geometry_layers if item.layer_id == requested), None)
            if layer is None:
                raise KeyError(f"Unknown Mesh Editor layer: {requested}")
            if layer.base:
                raise ValueError("Base mesh cannot be deleted")
            layers_before = session.geometry_layers
            active_before = session.active_geometry_layer_id
            counter_before = session.geometry_layer_copy_counter
            selection = MeshEditSelection.from_maps(source_indices=layer.submesh_indices)
            result = self.apply_command(
                session_id,
                MeshEditCommand(
                    action="delete",
                    selection=selection,
                    params={"delete_parts": True, "geometry_layer_delete": True},
                    mode="edit",
                    label="Delete Layer",
                ),
            )
            if not result.ok:
                return result
            deleted_indices = tuple(sorted(set(layer.submesh_indices)))
            deleted_set = set(deleted_indices)

            def remap_index(index: int) -> int | None:
                if index in deleted_set:
                    return None
                return index - sum(1 for deleted in deleted_indices if deleted < index)

            remapped_layers: list[_MeshGeometryLayer] = []
            for item in session.geometry_layers:
                if item.layer_id == requested:
                    continue
                remapped = tuple(
                    mapped
                    for source_index in item.submesh_indices
                    if (mapped := remap_index(source_index)) is not None
                )
                remapped_layers.append(replace(item, submesh_indices=remapped))
            session.geometry_layers = tuple(remapped_layers)
            session.active_geometry_layer_id = "base"
            session.geometry_layer_revision += 1
            if session.undo_stack and session.undo_stack[-1].native_editor_history:
                marker = session.undo_stack[-1]
                marker.geometry_layers = layers_before
                marker.active_geometry_layer_id = active_before
                marker.geometry_layer_copy_counter = counter_before
                marker.retained_bytes = 0
                marker.retained_bytes = _history_snapshot_retained_bytes(marker)
            self._schedule_mesh_layer_autosave(session)
            return result

    def _replace_geometry_layer_selection_locked(
        self,
        session: _MeshEditSession,
        selection: MeshEditSelection,
    ) -> None:
        if selection == session.selection:
            return
        session.selection = selection
        session.selection_stroke_id = ""
        session.selection_stroke_sequence = -1
        session.selection_stroke_start = None
        session.native_editor_selection_signature = ()
        if not session.native_editor_session_ready:
            return
        report = select_native_mesh_editor_session(
            session.session_id,
            _native_editor_selection_payload(session.selection),
            operation="replace",
            timeout_seconds=5.0,
        )
        if report is None:
            session.native_editor_session_ready = False

    def _reconcile_geometry_layers_after_topology(
        self,
        session: _MeshEditSession,
        *,
        action: str,
        command: MeshEditCommand,
        selection: MeshEditSelection,
        before_count: int,
        after_count: int,
    ) -> bool:
        if action == "paste" or _truthy(command.params.get("geometry_layer_delete")):
            return False
        layers = list(session.geometry_layers)
        if not layers or before_count == after_count:
            return False
        if after_count < before_count:
            if action != "delete" or not _truthy(command.params.get("delete_parts")):
                return False
            removed = tuple(sorted({int(index) for index in selection.source_indices if 0 <= int(index) < before_count}))
            if before_count - len(removed) != after_count:
                return False
            removed_set = set(removed)

            def remap_index(index: int) -> int | None:
                if index in removed_set:
                    return None
                return index - sum(1 for removed_index in removed if removed_index < index)

            layers = [
                replace(
                    layer,
                    submesh_indices=tuple(
                        mapped
                        for index in layer.submesh_indices
                        if (mapped := remap_index(index)) is not None
                    ),
                )
                for layer in layers
            ]
        assigned = {index for layer in layers for index in layer.submesh_indices if 0 <= index < after_count}
        missing = tuple(index for index in range(after_count) if index not in assigned)
        if missing:
            active_index = next(
                (index for index, layer in enumerate(layers) if layer.layer_id == session.active_geometry_layer_id),
                0,
            )
            active = layers[active_index]
            layers[active_index] = replace(
                active,
                submesh_indices=tuple(sorted(set(active.submesh_indices).union(missing))),
            )
        updated = tuple(layers)
        if updated == session.geometry_layers:
            return False
        session.geometry_layers = updated
        session.geometry_layer_revision += 1
        return True

    def _schedule_mesh_layer_autosave(self, session: _MeshEditSession) -> None:
        if session.session_id in self._refit_shape_recoveries:
            return
        if session.mesh_layer_project_path is None and session.history_recovery_target is not None:
            pass  # a Mesh Editor shadow: its recovery point, on the same delay (P14)
        elif session.mesh_layer_project_path is None or len(session.mesh_asset_source_hash) != 64:
            return
        session.mesh_layer_autosave_requested_key = (session.revision, session.geometry_layer_revision)
        session.mesh_layer_autosave_error = ""
        timer = session.mesh_layer_autosave_timer
        if timer is not None:
            timer.cancel()
        if session.mesh_layer_autosave_stop_event is not None:
            session.mesh_layer_autosave_stop_event.set()
        timer = threading.Timer(0.75, self._start_mesh_layer_autosave, args=(session.session_id,))
        timer.daemon = True
        session.mesh_layer_autosave_timer = timer
        timer.start()

    @contextmanager
    def foreground_request(self, session_id: str):
        """Run an editor request the user is waiting for; the session's autosave waits.

        The autosave starts 0.75 s after an edit and holds the session's export lock
        while it exports the resident mesh and writes the recovery point. With Browse
        busy, an edit's own reply often took longer than that, so the autosave took
        the lock first and the reply waited for the whole save: 4 s of a 13 s
        transform on the Demenissian Council Robes (2026-11-23). A save already
        running is not stopped, since a cancelled native export closes the resident
        session.
        """

        session = self._sessions.get(str(session_id))
        if session is None:
            yield
            return
        with _FOREGROUND_REQUESTS_LOCK:
            session.foreground_requests += 1
        try:
            yield
        finally:
            with _FOREGROUND_REQUESTS_LOCK:
                session.foreground_requests = max(0, session.foreground_requests - 1)
                resume = (session.foreground_requests == 0 and session.mesh_layer_autosave_after_foreground
                          and not session.closed)
                if resume:
                    session.mesh_layer_autosave_after_foreground = False
            if resume:
                timer = threading.Timer(0.25, self._start_mesh_layer_autosave, args=(session.session_id,))
                timer.daemon = True
                session.mesh_layer_autosave_timer = timer
                timer.start()

    def _start_mesh_layer_autosave(self, session_id: str) -> None:
        session = self._sessions.get(str(session_id))
        if session is None or session.closed:
            return
        with _FOREGROUND_REQUESTS_LOCK:
            if session.foreground_requests > 0:
                session.mesh_layer_autosave_after_foreground = True  # foreground_request starts it
                return
        running = session.mesh_layer_autosave_thread
        if running is not None and running.is_alive():
            if session.mesh_layer_autosave_stop_event is not None:
                session.mesh_layer_autosave_stop_event.set()
            retry = threading.Timer(0.05, self._start_mesh_layer_autosave, args=(session.session_id,))
            retry.daemon = True
            session.mesh_layer_autosave_timer = retry
            retry.start()
            return
        expected_key = session.mesh_layer_autosave_requested_key
        stop_event = threading.Event()
        session.mesh_layer_autosave_stop_event = stop_event
        worker = threading.Thread(
            target=self._run_mesh_layer_autosave,
            args=(session.session_id, expected_key, stop_event),
            name=f"mesh-layer-autosave-{session.session_id}",
            daemon=True,
        )
        session.mesh_layer_autosave_thread = worker
        worker.start()

    def _run_mesh_layer_autosave(
        self,
        session_id: str,
        expected_key: tuple[int, int],
        stop_event: threading.Event,
    ) -> None:
        session = self._sessions.get(str(session_id))
        if session is None:
            return
        try:
            with session.export_lock:
                if (session.closed or expected_key != session.mesh_layer_autosave_requested_key
                        or session_id in self._refit_shape_recoveries):
                    return
                self._save_mesh_layer_project_locked(session, stop_event=stop_event)
        except RunCancelled:
            return
        except Exception as exc:
            with session.export_lock:
                if expected_key == session.mesh_layer_autosave_requested_key:
                    session.mesh_layer_autosave_error = f"{type(exc).__name__}: {exc}"

    def _save_mesh_layer_project_locked(
        self,
        session: _MeshEditSession,
        *,
        stop_event: threading.Event | None = None,
    ) -> None:
        self._require_no_pending_refit_shape_restore_locked(session)
        if session.mesh_layer_project_path is None:
            if session.history_recovery_target is not None:
                self._save_editor_recovery_locked(session, stop_event=stop_event)
            return
        if session.mesh_draft_plan is not None:
            from cdmw.services.mesh_saved_work_service import ensure_session_draft_workspace
            ensure_session_draft_workspace(session.mesh_draft_plan, archive_source(session), stop_event=stop_event)
        # The generation is an export of the native session, which a journal step
        # or a change that never needed one (a layer rename) has not opened (P14).
        if not session.native_editor_session_ready:
            if session.native_editor_mesh_dirty:
                raise RuntimeError("Replacement draft cannot save stale resident geometry.")
            opened = open_native_mesh_editor_session(session.working_mesh, session.session_id,
                                                     stop_event=stop_event, timeout_seconds=10.0)
            if opened is None:
                raise RuntimeError("Replacement draft snapshot session failed to open.")
            note_native_editor_session_open(session)
            session.native_editor_mesh_signature = _native_editor_mesh_storage_signature(session.working_mesh)
        layer_payload = _geometry_layer_state_payload(session)
        from cdmw.services.mesh_morph_draft import capture_morph_draft
        morph_payload = capture_morph_draft(self, session)
        promote = len(session.geometry_layers) > 1 or session.replacement_state is not None or session.hair_state is not None
        from cdmw.services.mesh_history_journal import project_lock

        journal_lock = project_lock(Path(session.mesh_layer_project_path).parent)
        journal_lock.acquire()
        try:
            descriptor = self._save_mesh_layer_generation_locked(
                session, layer_payload, morph_payload, promote, stop_event,
            )
            # A brand-new draft opened from the game's file has no generation for the
            # state it opened with: write it beside the first step, so that step can be
            # undone after a restart too (section 8.7 D3, option a). Only after the
            # draft's own state is safe, and only as a bonus: its failure costs that
            # one Undo step, never the save (review of 5d3785f5f).
            try:
                self._save_opened_state_generation_locked(session, layer_payload, stop_event)
            except RunCancelled:
                raise
            except Exception:
                session.history_journal_base_generation = ""
                logging.getLogger(__name__).warning(
                    "The opened state of %s could not be journalled; its first step stays the oldest Undo.",
                    session.session_id, exc_info=True)
            self._record_history_journal_locked(session, descriptor)
        finally:
            journal_lock.release()
        session.mesh_layer_loaded_generation = str(descriptor.get("current_generation") or "")
        session.mesh_layer_autosave_saved_key = (session.revision, session.geometry_layer_revision)
        session.mesh_layer_autosave_error = ""
        if promote and session.mesh_layer_workspace_mode == "internal_app_session":
            session.mesh_layer_workspace_mode = "persistent_app_draft"

    def _save_opened_state_generation_locked(
        self,
        session: _MeshEditSession,
        layer_payload: Mapping[str, object],
        stop_event: threading.Event | None,
    ) -> None:
        """Write the state a brand-new draft opened with as an unpublished generation.

        It is rebuilt from the history entry that restores journal depth 0, on a copy
        of the mesh and in a native session of its own, so the session itself does not
        move. The journal records it one step below the first saved step (D3's first
        part). Nothing is written when that entry is not a whole snapshot (a sparse
        stroke delta), when the opened layers differ from today's, or for a draft
        whose state is more than geometry (replacement, hair, refit, Morph & Refit).
        """

        from cdmw.services import mesh_history_journal as journal
        from cdmw.services.mesh_service_history import _reconcile_journal_depth

        if (session.mesh_layer_loaded_generation or session.history_journal_base_generation
                or session.history_journal_readonly or session.replacement_state is not None
                or session.hair_state is not None or session.archive_refit_context is not None
                or _morph_profile_active(self, session)):
            return
        project_root = Path(session.mesh_layer_project_path).parent
        try:
            if journal.read_journal(project_root).records:
                return
        except (OSError, ValueError):
            return
        _reconcile_journal_depth(session)
        if session.history_journal_depth < 1:
            return
        opened_entry = next((entry for entry in session.undo_stack
                             if entry.journal_depth == 0 and not entry.selection_only), None)
        if opened_entry is None or opened_entry.vertex_position_deltas:
            return
        if opened_entry.restore_geometry_layer_state and opened_entry.geometry_layers is not None \
                and tuple(opened_entry.geometry_layers) != tuple(session.geometry_layers):
            return
        if opened_entry.native_submesh_snapshot is not None:
            opened_mesh = copy.deepcopy(session.working_mesh)
            if not restore_native_mesh_submesh_snapshot(opened_mesh, opened_entry.native_submesh_snapshot,
                                                        stop_event=stop_event, timeout_seconds=None):
                return
        elif opened_entry.mesh is not None:
            opened_mesh = copy.deepcopy(opened_entry.mesh)
        else:
            return
        native_id = f"{session.session_id}:opened-state"
        if open_native_mesh_editor_session(opened_mesh, native_id, stop_event=stop_event) is None:
            return
        transform = opened_entry.object_transform or session.object_transform
        try:
            descriptor = save_mesh_layer_project(
                session_id=native_id,
                mesh=opened_mesh,
                project_path=session.mesh_layer_project_path,
                source_asset_sha256=session.mesh_asset_source_hash,
                layers=layer_payload["layers"],
                active_layer_id=session.active_geometry_layer_id,
                copy_counter=session.geometry_layer_copy_counter,
                mesh_revision=0,
                layer_revision=session.geometry_layer_revision,
                object_transform={
                    "location": transform.location,
                    "rotation_degrees": transform.rotation_degrees,
                    "scale": transform.scale,
                    "pivot": transform.pivot,
                },
                workspace_manifest_path=session.mesh_layer_workspace_manifest_path,
                stop_event=stop_event,
                edit_operations=tuple(opened_entry.edit_operations),
                requires_edit_operations=session.requires_edit_operations,
                viewport_hidden_parts=session.viewport_hidden_parts,
                prune_superseded=False,
                publish=False,
                source_mesh=session.base_mesh if session.base_mesh_is_original_parse else None,
            )
        finally:
            close_native_mesh_editor_session(native_id, timeout_seconds=2.0)
        session.history_journal_base_generation = str(descriptor.get("current_generation") or "")

    def _save_mesh_layer_generation_locked(
        self,
        session: _MeshEditSession,
        layer_payload: Mapping[str, object],
        morph_payload: Mapping[str, object] | None,
        promote: bool,
        stop_event: threading.Event | None,
    ) -> dict[str, object]:
        return save_mesh_layer_project(
            session_id=session.session_id,
            mesh=session.working_mesh,
            project_path=session.mesh_layer_project_path,
            source_asset_sha256=session.mesh_asset_source_hash,
            layers=layer_payload["layers"],
            active_layer_id=session.active_geometry_layer_id,
            copy_counter=session.geometry_layer_copy_counter,
            mesh_revision=session.revision,
            layer_revision=session.geometry_layer_revision,
            object_transform={
                "location": session.object_transform.location,
                "rotation_degrees": session.object_transform.rotation_degrees,
                "scale": session.object_transform.scale,
                "pivot": session.object_transform.pivot,
            },
            workspace_manifest_path=session.mesh_layer_workspace_manifest_path,
            promote_persistent_draft=promote,
            stop_event=stop_event,
            archive_refit_context=session.archive_refit_context,
            replacement_state=session.replacement_state,
            hair_state=session.hair_state,
            edit_operations=session.edit_operations,
            requires_edit_operations=session.requires_edit_operations,
            morph_payload=morph_payload,
            viewport_hidden_parts=session.viewport_hidden_parts,
            prune_superseded=False,
            source_mesh=session.base_mesh if session.base_mesh_is_original_parse else None,
        )

    def _save_editor_recovery_locked(
        self,
        session: _MeshEditSession,
        *,
        stop_event: threading.Event | None = None,
    ) -> None:
        """Keep a Mesh Editor shadow's unfinished state as the draft's recovery point (P14).

        The generation is written beside the draft's own but not published: the
        draft keeps the state that was last finished. It is in the shadow's own
        coordinates and is only loaded back into a shadow opened the same way.
        """

        from cdmw.services import mesh_history_journal as journal

        target = session.history_recovery_target
        if target is None or _morph_profile_active(self, session):
            return  # Morph & Refit keeps its runtime state only for the session
        project_path, source_hash, base_generation = target
        if session.history_recovery_draft is not None:
            from cdmw.services.mesh_saved_work_service import ensure_session_draft_workspace

            plan, original_data = session.history_recovery_draft
            ensure_session_draft_workspace(plan, original_data, stop_event=stop_event)
        if not session.native_editor_session_ready:
            if session.native_editor_mesh_dirty:
                return
            opened = open_native_mesh_editor_session(session.working_mesh, session.session_id,
                                                     stop_event=stop_event, timeout_seconds=10.0)
            if opened is None:
                raise RuntimeError("Mesh Editor recovery snapshot session failed to open.")
            note_native_editor_session_open(session)
            session.native_editor_mesh_signature = _native_editor_mesh_storage_signature(session.working_mesh)
        layer_payload = _geometry_layer_state_payload(session)
        project_root = Path(project_path).parent
        with journal.project_lock(project_root):
            if session.history_recovery_target is None:
                return  # finished or discarded meanwhile
            descriptor = save_mesh_layer_project(
                session_id=session.session_id,
                mesh=session.working_mesh,
                project_path=Path(project_path),
                source_asset_sha256=source_hash,
                layers=layer_payload["layers"],
                active_layer_id=session.active_geometry_layer_id,
                copy_counter=session.geometry_layer_copy_counter,
                mesh_revision=session.revision,
                layer_revision=session.geometry_layer_revision,
                object_transform={
                    "location": session.object_transform.location,
                    "rotation_degrees": session.object_transform.rotation_degrees,
                    "scale": session.object_transform.scale,
                    "pivot": session.object_transform.pivot,
                },
                stop_event=stop_event,
                archive_refit_context=session.archive_refit_context,
                replacement_state=session.replacement_state,
                hair_state=session.hair_state,
                edit_operations=session.edit_operations,
                requires_edit_operations=session.requires_edit_operations,
                viewport_hidden_parts=session.viewport_hidden_parts,
                prune_superseded=False,
                publish=False,
                source_mesh=session.history_recovery_source_mesh,
            )
            journal.write_editor_recovery(
                project_root, str(descriptor["current_generation"]), base_generation=base_generation,
            )
        session.mesh_layer_autosave_saved_key = (session.revision, session.geometry_layer_revision)
        session.mesh_layer_autosave_error = ""

    def attach_editor_recovery(
        self,
        session_id: str,
        project_path: Path,
        source_asset_sha256: str,
        *,
        base_generation: str,
        draft: tuple[object, bytes] | None = None,
        source_mesh: ParsedMesh | None = None,
        finished_generation: str = "",
    ) -> float:
        """Let a Mesh Editor shadow keep its unfinished state beside the draft (P14).

        When the draft holds a recovery point made from ``base_generation`` (an
        editor that did not finish or discard, as after a crash), the shadow
        continues from it, with one undo step back to the draft's state. Returns
        when that point was saved, or 0.0 when there was none to continue from.
        ``finished_generation`` names a point whose edits were finished already and
        only wait for the draft's save: it is no unfinished work.
        """

        from cdmw.services import mesh_history_journal as journal

        session = self._session(session_id)
        with session.export_lock:
            source_hash = str(source_asset_sha256 or "").strip().lower()
            if len(source_hash) != 64:
                return 0.0
            session.history_recovery_target = (Path(project_path), source_hash, str(base_generation or ""))
            session.history_recovery_draft = draft
            session.history_recovery_source_mesh = source_mesh
            project_root = Path(project_path).parent
            recovery = journal.read_editor_recovery(project_root)
            session.history_recovery_problem = ""
            if recovery is None or (finished_generation and str(recovery["generation"]) == finished_generation):
                return 0.0
            # A recovery point that is not restored is reported (section 8.7 A11).
            if _morph_profile_active(self, session):
                session.history_recovery_problem = (
                    "Unfinished Mesh Editor edits are not restored while Morph & Refit has a profile open.")
                return 0.0
            if recovery["base_generation"] != str(base_generation or "") and not _published_by_an_untouched_close(
                    project_root, str(base_generation or ""), recovery):
                session.history_recovery_problem = (
                    "Unfinished Mesh Editor edits were made from an earlier state of this draft and were not "
                    "restored; the draft has changed since.")
                return 0.0
            record = journal.JournalRecord(
                generation=str(recovery["generation"]), depth=0, digest=str(recovery["digest"]), size_bytes=0,
            )
            template = copy.copy(session.base_mesh)
            problem = journal.verify_record(project_root, record)
            loaded = None
            if not problem:
                try:
                    loaded = load_mesh_layer_project(
                        template, Path(project_path), expected_source_asset_sha256=source_hash,
                        generation=(record.generation, record.digest),
                    )
                except (OSError, RuntimeError, ValueError) as exc:
                    problem = str(exc)
            if loaded is None:
                session.history_recovery_problem = (
                    f"Unfinished Mesh Editor edits could not be restored ({problem or 'nothing to load'}). "
                    "The draft opens as it was last finished.")
                return 0.0
            if session.native_editor_mesh_dirty:
                self._working_mesh_locked(session, clone=False)
            # The state the editor opened at stays one undo away.
            self._push_history(session, action="recovered_edits", label="Recovered edits")
            _close_native_editor_session(session)
            _install_journal_state(session, _journal_snapshot(session, template, loaded))
            session.viewport_hidden_parts = _loaded_viewport_hidden_parts(loaded, len(session.working_mesh.submeshes))
            refresh_mesh_totals(session.working_mesh)
            session.revision += 1
            session.mesh_layer_autosave_saved_key = (session.revision, session.geometry_layer_revision)
            return float(recovery["saved_at"]) or 1.0

    def detach_editor_recovery(self, session_id: str, *, clear: bool) -> None:
        """Stop keeping the shadow's recovery point; ``clear`` deletes it (Finish or Discard)."""

        from cdmw.services import mesh_history_journal as journal

        session = self._sessions.get(str(session_id))
        if session is None:
            return
        with session.export_lock:
            target = session.history_recovery_target
            session.history_recovery_target = None
            timer = session.mesh_layer_autosave_timer
            if timer is not None:
                timer.cancel()
            if session.mesh_layer_autosave_stop_event is not None:
                session.mesh_layer_autosave_stop_event.set()
        if target is not None and clear:
            project_root = Path(target[0]).parent
            with journal.project_lock(project_root):
                journal.clear_editor_recovery(project_root)

    def _record_history_journal_locked(self, session: _MeshEditSession, descriptor: Mapping[str, object]) -> None:
        """Append the generation just saved to the draft's history journal (P14).

        The draft is saved whatever happens here; a journal that cannot be
        written only leaves its history behind, which the next save retries.
        """

        from cdmw.services import mesh_history_journal as journal

        project_root = Path(session.mesh_layer_project_path).parent
        generation = str(descriptor.get("current_generation") or "")
        keep = (generation, str(descriptor.get("previous_generation") or ""))
        if session.history_journal_readonly:
            session.history_journal_error = (
                "The draft's history could not be read fully when it opened, so this session adds no "
                f"step to it and removes nothing ({session.history_journal_readonly}).")
            _clear_requested_recovery(session, project_root)
            return
        _reconcile_journal_depth(session)
        try:
            base = session.history_journal_base_generation
            if base and base != generation and session.history_journal_depth >= 1:
                # The state the draft opened with, one step below the first saved one.
                journal.record_state(
                    project_root,
                    journal.new_record(project_root, base, depth=session.history_journal_depth - 1,
                                       kind=journal.KIND_DRAFT),
                    future_valid=True, max_steps=self.max_history, max_bytes=self.max_history_bytes,
                    keep=(base, *keep),
                )
                session.history_journal_base_generation = ""
            record = journal.new_record(
                project_root, generation, depth=session.history_journal_depth, kind=journal.KIND_DRAFT,
                labels=session.history_journal_labels, part_ids=session.history_journal_parts,
            )
            # The unfinished edits kept for a crash count toward the cap; material
            # files drafts share do not, since they are no step of history (8.7 D5).
            recovery = journal.read_editor_recovery(project_root)
            reserved = _recovery_point_size(session, project_root, str(recovery["generation"])) if recovery else 0
            journal.record_state(
                project_root, record, future_valid=not session.history_journal_edited,
                max_steps=self.max_history, max_bytes=self.max_history_bytes, keep=keep,
                recovery_bytes=reserved,
            )
            journal.prune_unjournaled_generations(project_root, keep=keep)
        except (OSError, ValueError) as exc:
            session.history_journal_error = f"{type(exc).__name__}: {exc}"
            return
        session.history_journal_error = ""
        session.history_journal_labels.clear()
        session.history_journal_parts.clear()
        session.history_journal_edited = False
        if session.history_journal_clean_pending:
            session.history_journal_clean_pending = False
            journal.mark_clean(project_root, generation)
        _clear_requested_recovery(session, project_root)

    def _step_history_journal_if_any(self, session: _MeshEditSession, direction: int) -> MeshEditResult | None:
        if session.mesh_layer_project_path is None or _journal_step_target(session, direction) is None:
            return None
        return self.step_history_journal(session.session_id, direction)

    def _save_redo_states_locked(self, session: _MeshEditSession) -> None:
        """Write every state on the in-memory redo stack to the journal, then come back."""

        def settle() -> None:
            timer = session.mesh_layer_autosave_timer
            if timer is not None:
                timer.cancel()

        from cdmw.services.mesh_history_journal import read_journal

        if (session.revision, session.geometry_layer_revision) != session.mesh_layer_autosave_saved_key:
            self._save_mesh_layer_project_locked(session)
        # A redo state the journal holds is at a depth it has a record for: any edit
        # drops the redo stack and the deeper records together. Only the others are
        # exported, and the position comes back even when one fails (section 8.8 R7).
        journalled = {record.depth for record in read_journal(Path(session.mesh_layer_project_path).parent).records}
        steps = 0
        try:
            while session.redo_stack:
                self._redo_locked(session)
                settle()
                steps += 1
                if session.history_journal_depth not in journalled:
                    self._save_mesh_layer_project_locked(session)
        finally:
            for _ in range(steps):
                self._undo_locked(session)
                settle()
        if (session.revision, session.geometry_layer_revision) != session.mesh_layer_autosave_saved_key:
            self._save_mesh_layer_project_locked(session)

    def settle_editor_recovery(self, session_id: str) -> tuple[str, str]:
        """Land the draft's waiting save before an editor opens on the draft again.

        Finish leaves the editor's recovery point until the draft's next save, which
        waits 0.75 s. An editor reopened before that took the point for unfinished
        edits and put its state, older than what was finished, back. Returns the
        draft's state, and the finished point that is still there when the save fails.
        """

        session = self._session(session_id)
        with session.export_lock:
            key = (session.revision, session.geometry_layer_revision)
            waiting = session.mesh_layer_autosave_requested_key == key != session.mesh_layer_autosave_saved_key
            if session.mesh_layer_project_path is not None and not session.closed and (
                    waiting or session.history_recovery_clear_on_save):
                try:
                    self._save_mesh_layer_project_locked(session)
                except Exception as exc:
                    session.mesh_layer_autosave_error = f"{type(exc).__name__}: {exc}"
                else:
                    # The waiting save would publish the same state once more, as a new
                    # one the reopened editor's recovery point was not made from.
                    if session.mesh_layer_autosave_timer is not None:
                        session.mesh_layer_autosave_timer.cancel()
                    if session.mesh_layer_autosave_stop_event is not None:
                        session.mesh_layer_autosave_stop_event.set()
            finished = session.history_recovery_clear_generation if session.history_recovery_clear_on_save else ""
            return str(session.mesh_layer_loaded_generation or ""), finished

    def clear_editor_recovery_after_next_save(self, session_id: str) -> None:
        """Remove the editor's recovery point once the draft's next save is on disk (8.7 A1).

        When the draft already holds the current state, it goes now.
        """

        from cdmw.services.mesh_history_journal import clear_editor_recovery, project_lock

        session = self._session(session_id)
        with session.export_lock:
            if session.mesh_layer_project_path is None:
                return
            saved = (session.revision, session.geometry_layer_revision) == session.mesh_layer_autosave_saved_key
            if not saved:
                from cdmw.services.mesh_history_journal import read_editor_recovery

                current = read_editor_recovery(Path(session.mesh_layer_project_path).parent)
                session.history_recovery_clear_on_save = True
                session.history_recovery_clear_generation = str(current["generation"]) if current else ""
                return
            project_root = Path(session.mesh_layer_project_path).parent
            with project_lock(project_root):
                clear_editor_recovery(project_root)

    def mark_history_clean(self, session_id: str, *, expected_revision: int | None = None,
                           expected_layer_revision: int | None = None) -> None:
        """Record the draft's current state as finished or built (P14).

        When that state is not on disk yet, the next autosave records it. With an
        expected revision (a Build's snapshot), nothing is marked once the session has
        moved on from it: an edit made during the Build is not "built" (8.9).
        """

        from cdmw.services.mesh_history_journal import JournalNotWritable, mark_clean, project_lock

        session = self._session(session_id)
        with session.export_lock:
            if expected_revision is not None and int(session.revision) != int(expected_revision):
                return
            if expected_layer_revision is not None and int(session.geometry_layer_revision) != int(
                    expected_layer_revision):
                return
            if session.mesh_layer_project_path is None:
                session.history_clean_key = (int(session.revision), int(session.geometry_layer_revision))
                return
            saved = (session.revision, session.geometry_layer_revision) == session.mesh_layer_autosave_saved_key
            if not saved or not session.mesh_layer_loaded_generation:
                session.history_journal_clean_pending = True
                return
            project_root = Path(session.mesh_layer_project_path).parent
            try:
                with project_lock(project_root):
                    mark_clean(project_root, session.mesh_layer_loaded_generation)
            except (JournalNotWritable, OSError) as exc:
                session.history_journal_error = f"{type(exc).__name__}: {exc}"

    def closing_loses_work(self, session_id: str) -> bool:
        """Whether closing the session now would lose an edit (P14).

        A draft's state is saved on close (or was autosaved), so only a failed
        save loses it; a mesh opened from disk has no draft and loses its edits.
        """

        session = self._session(session_id)
        with session.export_lock:
            if session.mesh_layer_project_path is None:
                return not _history_clean(session)
            return bool(session.mesh_layer_autosave_error)

    def step_history_journal(self, session_id: str, direction: int) -> MeshEditResult:
        """Load the draft's saved step before (-1) or after (+1) this one (P14).

        Only past the in-memory history: undo and redo use it first. The step's
        digest is checked before anything changes; a step that does not match
        stops here, says so, and leaves the current state and the draft as they
        were. The loaded state is the one that was saved, not an edit run again.
        """

        from cdmw.services.mesh_history_journal import verify_record
        from cdmw.services.mesh_layer_project_service import publish_generation

        session = self._session(session_id)
        action = "journal_undo" if int(direction) < 0 else "journal_redo"
        with session.export_lock:
            self._require_no_pending_refit_shape_restore_locked(session)
            if session.mesh_layer_project_path is None:
                return self._result(session, action, status="noop")
            if _morph_profile_active(self, session):
                raise MeshHistoryJournalError(
                    "Saved steps are not restored while Morph & Refit is open; its history ends with the session."
                )
            if int(direction) < 0 and session.redo_stack:
                # The in-memory redo stack may hold states the journal does not
                # (an edit undone before its save ran): save each before the step
                # clears the stacks, so Redo still reaches them (section 8.7 A2).
                self._save_redo_states_locked(session)
            # The state being left must be on disk first, or stepping away loses it.
            if (session.revision, session.geometry_layer_revision) != session.mesh_layer_autosave_saved_key:
                timer = session.mesh_layer_autosave_timer
                if timer is not None:
                    timer.cancel()
                self._save_mesh_layer_project_locked(session)
            target = _journal_step_target(session, -1 if int(direction) < 0 else 1)
            if target is None:
                return self._result(session, action, status="noop")
            project_path = Path(session.mesh_layer_project_path)
            problem = verify_record(project_path.parent, target)
            if problem:
                raise MeshHistoryJournalError(
                    f"The saved step could not be restored ({problem}). History stops at the last good step; "
                    "the draft is unchanged."
                )
            template = copy.copy(session.base_mesh)
            try:
                loaded = load_mesh_layer_project(
                    template, project_path,
                    expected_source_asset_sha256=session.mesh_asset_source_hash,
                    generation=(target.generation, target.digest),
                )
            except (OSError, RuntimeError, ValueError) as exc:
                raise MeshHistoryJournalError(
                    f"The saved step could not be restored ({exc}). History stops at the last good step; "
                    "the draft is unchanged."
                ) from exc
            if loaded is None or loaded.get("morph_payload") is not None:
                raise MeshHistoryJournalError(
                    "This saved step holds Morph & Refit state, which is restored only when the draft reopens."
                )
            if session.native_editor_mesh_dirty:
                self._working_mesh_locked(session, clone=False)
            _close_native_editor_session(session)
            outcome = _install_journal_state(session, _journal_snapshot(session, template, loaded))
            # The in-memory history led to and from the state that was left.
            _clear_history_stack(session.undo_stack)
            _clear_history_stack(session.redo_stack)
            session.viewport_hidden_parts = _loaded_viewport_hidden_parts(loaded, len(session.working_mesh.submeshes))
            refresh_mesh_totals(session.working_mesh)
            session.revision += 1
            session.history_journal_depth = target.depth
            session.history_journal_labels.clear()
            session.history_journal_parts.clear()
            session.history_journal_edited = False
            publish_generation(project_path, target.generation, target.digest)
            session.mesh_layer_loaded_generation = target.generation
            session.mesh_layer_autosave_saved_key = (session.revision, session.geometry_layer_revision)
            submesh_count = len(session.working_mesh.submeshes)
            return self._result(
                session, action,
                affected=set(range(submesh_count)) | set(outcome.affected_submesh_indices),
                topology_changed=True,
                submesh_count_delta=outcome.submesh_count_delta,
                submesh_counts=outcome.submesh_counts,
                metrics={"journal_depth": float(target.depth)},
            )

    def retry_mesh_layer_autosave(self, session_id: str) -> None:
        session = self._session(session_id)
        with session.export_lock:
            session.mesh_layer_autosave_requested_key = (session.revision, session.geometry_layer_revision)
            self._save_mesh_layer_project_locked(session)

    def save_mesh_draft_for_revision(
        self,
        session_id: str,
        *,
        expected_mesh_revision: int,
        stop_event: threading.Event | None = None,
    ) -> Path | None:
        """Save the session's draft now if it still holds ``expected_mesh_revision``.

        Returns the draft manifest, or None when the session has no draft or
        has moved on. Callers run this off the UI thread.
        """

        session = self._session(session_id)
        with session.export_lock:
            if (session.closed or session.mesh_layer_project_path is None
                    or session.mesh_layer_workspace_manifest_path is None
                    or int(session.revision) != int(expected_mesh_revision)):
                return None
            current_key = (session.revision, session.geometry_layer_revision)
            timer = session.mesh_layer_autosave_timer
            if (current_key != session.mesh_layer_autosave_saved_key or not session.mesh_layer_project_path.is_file()
                    or (timer is not None and timer.is_alive())):
                session.mesh_layer_autosave_requested_key = current_key
                self._save_mesh_layer_project_locked(session, stop_event=stop_event)
            manifest = session.mesh_layer_workspace_manifest_path
            return manifest if manifest.is_file() else None


#: A private worker action: the window's layer commands, run off its thread.
GEOMETRY_LAYER_WORKER_ACTION = "_geometry_layer_command"


#: Guards each session's foreground-request count and its deferred autosave.
_FOREGROUND_REQUESTS_LOCK = threading.Lock()


@dataclass(slots=True)
class MeshService(MeshUvServiceMixin, _MeshServiceSessionLayerCore):
    def export_free_edit_output(
        self,
        session_id: str,
        *,
        stop_event: threading.Event | None = None,
        texture_max_dimension: int = 0,
    ) -> MeshFreeEditOutputResult:
        session = self._session(session_id)
        with session.export_lock:
            policy = output_policy_state(
                session.mesh_format,
                lod_index=session.lod_index,
                requested_policy=session.output_policy,
                output_destination=session.output_destination,
                destination_ready=session.output_destination_ready,
            )
            if policy.policy is not MeshOutputPolicy.FREE_EDIT or not policy.authoring_enabled:
                raise RuntimeError(policy.reason or "Free Edit output is not active")
            snapshot = self.capture_export_snapshot(
                session_id,
                stop_event=stop_event,
                expected_mesh_revision=session.revision,
            )
            if session.neutral_appearance is not None:
                snapshot = replace(snapshot, mesh=session.neutral_appearance.to_neutral(snapshot.mesh),
                                   displayed_appearance=session.neutral_appearance)
            source_path = str(
                getattr(session.base_mesh, "path", "")
                or getattr(session.working_mesh, "path", "")
                or ""
            )
            result = publish_free_edit_output(
                snapshot,
                policy.output_destination,
                source_path=source_path,
                stop_event=stop_event,
                texture_max_dimension=texture_max_dimension,
            )
            # The package has the folder now. The next one goes beside it: without a
            # folder, editing and Finish stopped until the user chose one again.
            session.output_destination = str(unused_free_edit_destination(policy.output_destination))
            return result

    def close_edit_session(self, session_id: str, *, force_without_saving: bool = False) -> None:
        session_key = str(session_id)
        session = self._sessions.get(session_key)
        if session is not None:
            with session.export_lock:
                if self._sessions.get(session_key) is not session:
                    return
                if session_key in self._refit_shape_recoveries:
                    if force_without_saving:
                        self._discard_refit_shape_restore_locked(session)
                    else:
                        self.cancel_refit_shape_restore(session_key)
                timer = session.mesh_layer_autosave_timer
                if timer is not None:
                    timer.cancel()
                if session.mesh_layer_autosave_stop_event is not None:
                    session.mesh_layer_autosave_stop_event.set()
                current_key = (session.revision, session.geometry_layer_revision)
                if (
                    not force_without_saving
                    and session.mesh_layer_project_path is not None
                    and current_key != session.mesh_layer_autosave_saved_key
                ):
                    try:
                        self._save_mesh_layer_project_locked(session)
                    except Exception as exc:
                        session.mesh_layer_autosave_error = f"{type(exc).__name__}: {exc}"
                        raise RuntimeError(
                            "Mesh Editor has unsaved geometry layers; retry saving or explicitly close without saving"
                        ) from exc
                self._sessions.pop(session_key, None)
                self._morph_sessions.pop(session_key, None)
                session.closed = True
            _close_native_editor_session(session)
            _clear_history_stack(session.undo_stack)
            _clear_history_stack(session.redo_stack)
            from cdmw.services.mesh_service_morph import (
                retry_deferred_mesh_morph_session_state_disposals,
            )

            retry_deferred_mesh_morph_session_state_disposals()
            self.dispose_export_resources(session)

    def session_view(self, session_id: str) -> MeshEditSessionView:
        session = self._session(session_id)
        with session.export_lock:
            return self._session_view_locked(session)

    def session_revision(self, session_id: str) -> int:
        """The session's geometry revision, read without its lock or a view.

        For the window thread, which stamps each message to the Mesh Editor with
        it. A view waits for the session's lock, which a worker holds through a
        native job, and first brings the selection up to date, which can rebuild
        the native session; the revision is one integer that only changes under
        that lock, and a message sent a moment later may meet a newer one anyway.
        """
        return int(self._session(session_id).revision)

    def set_handoff_target(self, session_id: str, target: str) -> None:
        """Name the workflow an accepted edit goes back to ("new_item"), or "" for none.

        Mesh Editor reads it to label Finish Edit Mesh and to hide the Free Edit
        output controls, which the handing-off workflow owns.
        """

        session = self._session(session_id)
        with session.export_lock:
            session.handoff_target = str(target or "")

    def configure_output_policy(
        self,
        session_id: str,
        output_policy: MeshOutputPolicy | str,
        *,
        output_destination: Path | str = "",
    ) -> MeshEditSessionView:
        """Change output intent only; geometry, selection, history, and revision stay untouched."""

        session = self._session(session_id)
        with session.export_lock:
            try:
                requested = MeshOutputPolicy(
                    str(getattr(output_policy, "value", output_policy) or "")
                )
            except ValueError as exc:
                raise ValueError(f"Unsupported Mesh Editor output policy: {output_policy!r}") from exc
            if session.archive_refit_context is not None and requested is not MeshOutputPolicy.EXACT_GAME_ASSET:
                raise ValueError("Archive Refit saves the original game assets; undo the archive loads before switching output format")
            if session.replacement_state is not None and requested is not MeshOutputPolicy.REPLACEMENT_GAME_ASSET:
                raise ValueError("Undo the replacement operations before switching output policy.")
            if requested is MeshOutputPolicy.REPLACEMENT_GAME_ASSET and session.replacement_state is None:
                raise ValueError("Import a replacement or change part inclusion before choosing replacement output.")
            part_count = len(
                session.native_editor_mesh_dirty_counts
                if session.native_editor_mesh_dirty and session.native_editor_mesh_dirty_counts
                else session.working_mesh.submeshes
            )
            if (
                requested is MeshOutputPolicy.EXACT_GAME_ASSET
                and session.output_policy != requested.value
                and part_count != len(session.base_mesh.submeshes)
            ):
                # The exact writer keeps the source Part list; only pasted copies it
                # can fold back into their game Parts may stay.
                if part_count < len(session.base_mesh.submeshes):
                    raise ValueError(
                        "Exact output keeps the source file's Parts. Delete the added geometry layers "
                        "or undo the Part changes before choosing Exact."
                    )
                if session.native_editor_mesh_dirty and not _sync_native_editor_session_to_working_mesh(session):
                    raise RuntimeError("native mesh editor session export failed; Python mesh state is stale")
                try:
                    fold_pasted_parts(session.base_mesh, session.working_mesh)
                except PastedPartFoldBlocked as exc:
                    raise ValueError(str(exc)) from exc
            destination = ""
            destination_ready = False
            if requested is MeshOutputPolicy.FREE_EDIT:
                raw_destination = str(output_destination or "").strip()
                if not raw_destination:
                    raise ValueError("Free Edit requires a new output folder")
                target = Path(raw_destination).expanduser().resolve(strict=False)
                source_text = str(
                    getattr(session.base_mesh, "path", "")
                    or getattr(session.working_mesh, "path", "")
                    or ""
                ).strip()
                source = Path(source_text).expanduser().resolve(strict=False) if source_text else None
                if source is not None and target == source:
                    raise ValueError("Free Edit output must not overwrite the source asset")
                if not target.parent.is_dir():
                    raise ValueError("Free Edit output parent folder does not exist")
                if target.exists():
                    raise ValueError("Free Edit output folder must be new")
                destination = str(target)
                destination_ready = True
            state = output_policy_state(
                session.mesh_format,
                lod_index=session.lod_index,
                requested_policy=requested,
                output_destination=destination,
                destination_ready=destination_ready,
            )
            if state.policy is not requested:
                raise ValueError(state.reason or f"{session.mesh_format or 'unknown'} cannot use {requested.value}")
            session.output_policy = state.policy.value
            session.output_destination = state.output_destination
            session.output_destination_ready = state.destination_ready
            return self._session_view_locked(session)

    def _session_view_locked(
        self,
        session: _MeshEditSession,
        *,
        selection_is_authoritative: bool = False,
    ) -> MeshEditSessionView:
        if session.native_editor_mesh_dirty:
            if not session.native_editor_mesh_dirty_counts:
                raise RuntimeError("native mesh editor session view requires native submesh counts; Python mesh state is stale")
            _apply_native_editor_dirty_counts(session)
            submesh_count = len(session.native_editor_mesh_dirty_counts)
        else:
            refresh_mesh_totals(session.working_mesh)
            if not selection_is_authoritative:
                session.selection = _prune_selection_to_mesh(session.working_mesh, session.selection)
            submesh_count = len(session.working_mesh.submeshes)
        policy = output_policy_state(
            session.mesh_format,
            lod_index=session.lod_index,
            requested_policy=session.output_policy,
            output_destination=session.output_destination,
            destination_ready=session.output_destination_ready,
        )
        return MeshEditSessionView(
            session_id=session.session_id,
            mode=session.mode,
            revision=session.revision,
            selection=session.selection,
            submesh_count=submesh_count,
            vertex_count=int(session.working_mesh.total_vertices or 0),
            face_count=int(session.working_mesh.total_faces or 0),
            undo_count=len(session.undo_stack),
            redo_count=len(session.redo_stack),
            journal_undo_available=_journal_step_target(session, -1) is not None,
            journal_redo_available=_journal_step_target(session, 1) is not None,
            history_clean=_history_clean(session),
            history_journal_error=str(session.history_journal_error or ""),
            history_entries=_history_entries(session),
            history_cursor=len(session.undo_stack),
            object_transform=session.object_transform,
            resident_revision=1 + session.revision + session.selection_revision,
            mesh_format=session.mesh_format,
            lod_index=session.lod_index,
            output_policy=policy.policy.value,
            output_destination=policy.output_destination,
            output_destination_ready=policy.destination_ready,
            authoring_enabled=policy.authoring_enabled,
            exact_write_status=policy.exact_write_status.value,
            output_policy_reason=policy.reason,
            selection_revision=session.selection_revision,
            topology_generation=session.topology_operation_revision,
        )

    def native_editor_mesh_dirty(self, session_id: str) -> bool:
        return bool(self._session(session_id).native_editor_mesh_dirty)

    def history_usage(self, session_id: str) -> dict[str, int]:
        """Return retained undo/redo evidence without exporting the resident mesh."""
        session = self._session(session_id)
        python_undo_bytes = _history_stack_retained_bytes(session.undo_stack)
        python_redo_bytes = _history_stack_retained_bytes(session.redo_stack)
        return {
            "undo_count": len(session.undo_stack),
            "redo_count": len(session.redo_stack),
            "python_retained_bytes": python_undo_bytes + python_redo_bytes,
            "native_undo_count": session.native_history_undo_count,
            "native_redo_count": session.native_history_redo_count,
            "native_retained_bytes": session.native_history_retained_bytes,
            "retained_bytes": python_undo_bytes + python_redo_bytes + session.native_history_retained_bytes,
            "max_operations": max(1, int(self.max_history or 1)),
            "max_bytes": max(0, int(self.max_history_bytes or 0)),
        }

    def working_mesh(self, session_id: str, *, clone: bool = False) -> ParsedMesh:
        session = self._session(session_id)
        with session.export_lock:
            return self._working_mesh_locked(session, clone=clone)

    def _working_mesh_locked(self, session: _MeshEditSession, *, clone: bool) -> ParsedMesh:
        if session.native_editor_mesh_dirty and not _sync_native_editor_session_to_working_mesh(session):
            raise RuntimeError("native mesh editor session export failed; Python mesh state is stale")
        mesh = session.working_mesh
        from cdmw.services.mesh_asset_context import is_item_set, item_set_bindings
        if is_item_set(session.archive_refit_context):
            context = session.archive_refit_context
            bindings = item_set_bindings(mesh, context)
            if any(asset.part_indices != bindings[asset.asset_id] for asset in context.assets):
                session.archive_refit_context = replace(context, assets=tuple(
                    replace(asset, part_indices=bindings[asset.asset_id]) for asset in context.assets))
        if not clone:
            return mesh
        return _clone_mesh_for_service_native_snapshot(
            mesh,
            "session.working_mesh_clone",
            "Python working mesh clone fallback blocked while native mesh core is available",
        )

    def pose_preview_mesh(self, session_id: str) -> ParsedMesh:
        session = self._session(session_id)
        if session.native_editor_mesh_dirty:
            raise RuntimeError("native mesh editor pose preview unavailable; Python mesh state is stale")
        pose_rotations = _effective_pose_rotations(session)
        mesh = _clone_mesh_for_service_native_snapshot(
            session.working_mesh,
            "preview.pose_clone",
            "Python pose preview mesh clone fallback blocked while native mesh core is available",
        )
        if not (session.pose_preview_enabled and session.skeleton is not None and pose_rotations):
            return mesh
        native_deformed = apply_native_mesh_pose_preview(session.working_mesh, session.skeleton, pose_rotations)
        if native_deformed is None:
            if not _allow_python_pose_preview_fallback(session.working_mesh, "preview.pose_deform"):
                raise RuntimeError("native mesh editor pose preview unavailable; Python pose preview fallback is disabled")
            deformed = mesh_pose_deformed_vertices(mesh, session.skeleton, pose_rotations)
        else:
            deformed = native_deformed
        for submesh_index, vertices in deformed.items():
            if 0 <= submesh_index < len(mesh.submeshes):
                mesh.submeshes[submesh_index].vertices = list(vertices)
        if deformed:
            native_normals = apply_native_mesh_recalculate_normals(mesh, deformed.keys())
            if native_normals is None:
                if not _allow_python_pose_preview_fallback(mesh, "preview.pose_normals"):
                    raise RuntimeError("native mesh editor pose preview normals unavailable; Python pose preview fallback is disabled")
                recompute_mesh_normals(mesh)
            refresh_mesh_totals(mesh)
        return mesh

    def pose_preview_native_context(
        self,
        session_id: str,
    ) -> tuple[ParsedMesh, object, Mapping[int, tuple[float, float, float]]] | None:
        session = self._session(session_id)
        if session.native_editor_mesh_dirty:
            raise RuntimeError("native mesh editor pose preview unavailable; Python mesh state is stale")
        pose_rotations = _effective_pose_rotations(session)
        if not (session.pose_preview_enabled and session.skeleton is not None and pose_rotations):
            return None
        return session.working_mesh, session.skeleton, pose_rotations

    def base_mesh(self, session_id: str, *, clone: bool = False) -> ParsedMesh:
        mesh = self._session(session_id).base_mesh
        if not clone:
            return mesh
        return _clone_mesh_for_service_native_snapshot(
            mesh,
            "session.base_mesh_clone",
            "Python base mesh clone fallback blocked while native mesh core is available",
        )

    def _apply_geometry_layer_command_locked(self, session: _MeshEditSession,
                                             command: MeshEditCommand) -> MeshEditResult:
        """Activate, rename, show or hide, or move a layer from a worker.

        Each takes the session's lock, which an autosave holds while it saves the
        draft (opening its native session first, which may take a minute on a
        busy machine): run from the window, they would block it that long.
        """

        params = dict(command.params)
        name = str(params.get("command", "") or "").strip().lower()
        layer_id = str(params.get("layer_id", "") or "").strip()
        if name == "layer_activate":
            self.activate_geometry_layer(session.session_id, layer_id)
        elif name == "layer_rename":
            self.rename_geometry_layer(session.session_id, layer_id, str(params.get("name", "") or ""))
        elif name == "layer_visibility":
            self.set_geometry_layer_visibility(session.session_id, layer_id, _truthy(params.get("visible")))
        elif name == "layer_move":
            self.move_geometry_layer(session.session_id, layer_id, int(params.get("direction", 0) or 0))
        else:
            raise ValueError(f"Unsupported mesh edit action: {name!r}")
        return self._result(session, name)

    def apply_command(self, session_id: str, command: MeshEditCommand | str) -> MeshEditResult:
        session = self._session(session_id)
        with session.export_lock:
            if session.closed:
                raise KeyError(f"Unknown mesh edit session: {session_id}")
            return self._apply_command_locked(session, command)

    def _apply_command_locked(
        self,
        session: _MeshEditSession,
        command: MeshEditCommand | str,
    ) -> MeshEditResult:
        edit_command = _coerce_command(command)
        action = str(edit_command.action or "").strip().lower()
        if action == GEOMETRY_LAYER_WORKER_ACTION:  # the same checks as when called directly
            return self._apply_geometry_layer_command_locked(session, edit_command)
        if action not in {"select", "set_mode", "morph_refresh", "refit_restore_shape_apply", "refit_restore_shape_cancel"}:
            self._require_no_pending_refit_shape_restore_locked(session)
        morph_data = self._morph_sessions.get(session.session_id)
        if (morph_data is not None and not getattr(morph_data, "corrections_enabled", True)
                and action not in {"select", "set_mode", "morph_refresh", "morph_set_corrections_enabled"}):
            raise RuntimeError("Turn outfit corrections back on before editing the mesh.")
        if action == "_resident_interaction_transaction":
            return apply_resident_interaction_transaction(self, session, edit_command)
        if action not in (*MESH_EDIT_ACTIONS, *MESH_MORPH_ACTIONS):
            raise ValueError(f"Unsupported mesh edit action: {edit_command.action!r}")
        if action == "copy":
            return self.copy_selection(
                session.session_id,
                target=str(edit_command.params.get("target_mode", "vertex") or "vertex"),
                selection=_command_selection(edit_command),
                stop_event=_stop_event_from_params(edit_command.params),
            )
        if action == "paste" and not _truthy(edit_command.params.get("_geometry_layer_paste_internal")):
            return self.paste_selection(session.session_id)
        if action == "layer_delete":
            return self.delete_geometry_layer(
                session.session_id,
                str(edit_command.params.get("layer_id", "") or ""),
            )
        if action in MESH_MORPH_ACTIONS:
            return self._apply_morph_edit_command_locked(session, edit_command)
        if action == "set_mode":
            session.mode = _mode(edit_command.mode or edit_command.params.get("mode", session.mode))
            return self._result(session, action)
        if action in _LEGACY_DISPLAY_CLEANUP_ACTIONS and not _truthy(
            edit_command.params.get("allow_legacy_display_cleanup")
        ):
            raise RuntimeError(
                f"{action} is legacy display-shape cleanup; pass allow_legacy_display_cleanup=True "
                "from an explicit legacy/archive path"
            )
        require_native = action in _NATIVE_EDITOR_SESSION_ACTIONS
        if session.native_editor_mesh_dirty and not require_native:
            raise RuntimeError(f"{action} cannot run while native mesh state is dirty; export/read the native mesh first")
        selection = _command_selection(edit_command)
        if action == "select":
            return self._apply_selection_command(session, edit_command, selection)
        if selection is None:
            if require_native:
                selection = session.selection
            else:
                session.selection = _prune_selection_to_mesh(session.working_mesh, session.selection)
                selection = session.selection
        if action == "brush" and not (
            selection.source_indices or selection.vertex_map() or selection.edge_map() or selection.face_map()
        ):
            selection = _brush_selection_for_command(session.working_mesh, edit_command) or selection
        command_mode = _mode(edit_command.mode) if edit_command.mode is not None else session.mode
        required_mode = _required_mode(action)
        if required_mode and command_mode != required_mode:
            if edit_command.mode is not None:
                session.mode = command_mode
            return self._result(
                session,
                action,
                status="noop",
                diagnostics=(f"Mesh edit action requires {required_mode} mode: {action}.",),
            )
        if action == "copy_normals" and "source_mesh" not in edit_command.params:
            source = self.original_normals_source(session.session_id, selection)
            edit_command = replace(edit_command, params={**dict(edit_command.params or {}), "source_mesh": source})
        return self._apply_geometry_command(session, edit_command, action, selection, require_native, command_mode)

    def original_normals_source(self, session_id: str, selection: MeshEditSelection) -> ParsedMesh:
        """The mesh Copy Source Normals reads: the opened normals, one row for every current vertex."""
        from cdmw.services.mesh_source_normals import source_normals_mesh

        session = self._session(session_id)
        with session.export_lock:
            mesh = self._working_mesh_locked(session, clone=False)
            targets = [index for index in sorted(_native_editor_selection_target_indices(selection))
                       if 0 <= index < len(mesh.submeshes)]
            return source_normals_mesh(session.base_mesh, mesh, targets)

    def _apply_selection_command(
        self,
        session: _MeshEditSession,
        command: MeshEditCommand,
        selection: MeshEditSelection | None,
    ) -> MeshEditResult:
        params = _selection_params_for_visible_geometry_layers(session, command.params or {})
        metrics: dict[str, float] = {}
        operation = params.get("operation", params.get("selection_operation", "replace"))
        stop_event = _stop_event_from_params(params)
        fallback_event_start = len(native_mesh_core_fallback_events())
        stroke_id = str(params.get("selection_stroke_id", params.get("stroke_id", "")) or "").strip()
        stroke_phase = str(params.get("selection_stroke_phase", params.get("stroke_phase", "")) or "").strip().lower()
        try:
            stroke_sequence = int(params.get("selection_stroke_sequence", params.get("stroke_sequence", -1)))
        except (TypeError, ValueError, OverflowError):
            stroke_sequence = -1
        if stroke_phase:
            if stroke_phase not in {"begin", "update", "end", "cancel"} or not stroke_id or stroke_sequence < 0:
                return self._result(
                    session,
                    "select",
                    status="error",
                    diagnostics=("Selection stroke requires an id, non-negative sequence, and valid phase.",),
                )
            if stroke_phase == "begin":
                if session.selection_stroke_id and session.selection_stroke_id != stroke_id:
                    return self._result(
                        session,
                        "select",
                        status="error",
                        diagnostics=("Another selection stroke is still active.",),
                    )
                session.selection_stroke_id = stroke_id
                session.selection_stroke_sequence = stroke_sequence
                session.selection_stroke_start = session.selection
                return self._result(session, "select")
            if session.selection_stroke_id != stroke_id or session.selection_stroke_start is None:
                return self._result(
                    session,
                    "select",
                    status="error",
                    diagnostics=("Selection stroke is stale or was retired.",),
                )
            if stroke_sequence <= session.selection_stroke_sequence:
                return self._result(session, "select", status="noop")
            session.selection_stroke_sequence = stroke_sequence
            if stroke_phase == "cancel":
                baseline = session.selection_stroke_start
                selected, groups, diagnostics, metrics = _apply_native_editor_session_selection_operation(
                    session,
                    baseline,
                    "replace",
                    native_selection_payload=_native_editor_selection_payload(baseline),
                    stop_event=stop_event,
                )
                if selected is None:
                    return self._result(session, "select", status="error", diagnostics=diagnostics, metrics=metrics)
                session.selection = selected
                session.selection_revision += 1
                session.selection_stroke_id = ""
                session.selection_stroke_sequence = -1
                session.selection_stroke_start = None
                return self._result(
                    session,
                    "select",
                    diagnostics=_native_blocked_fallback_diagnostics(fallback_event_start) + diagnostics,
                    native_selection_groups=groups,
                    metrics=metrics,
                )
        previous_selection = session.selection
        if native_mesh_core_available():
            native_payload = _native_editor_select_payload_for_params(selection or MeshEditSelection(), params)
            selected, groups, diagnostics, metrics = _apply_native_editor_session_selection_operation(
                session,
                selection or MeshEditSelection(),
                operation,
                native_selection_payload=native_payload,
                stop_event=stop_event,
            )
            if selected is None:
                return self._result(session, "select", status="error", diagnostics=diagnostics, metrics=metrics)
            if stroke_phase == "end":
                baseline = session.selection_stroke_start or previous_selection
                self._record_selection_history(
                    session,
                    baseline,
                    selected,
                    label=_history_action_label("select", command),
                )
                session.selection_stroke_id = ""
                session.selection_stroke_sequence = -1
                session.selection_stroke_start = None
            elif not stroke_phase and _records_history(command):
                self._record_selection_history(
                    session,
                    previous_selection,
                    selected,
                    label=_history_action_label("select", command),
                )
            session.selection = selected
            session.selection_revision += 1
            return self._result(
                session,
                "select",
                diagnostics=_native_blocked_fallback_diagnostics(fallback_event_start) + diagnostics,
                native_selection_groups=groups,
                metrics=metrics,
            )
        if isinstance(params.get("_native_screen_selection_payload"), Mapping):
            diagnostics = ("Native screen selection is unavailable; Python selection fallback is blocked.",)
        elif session.native_editor_mesh_dirty:
            diagnostics = ("Native editor selection is unavailable and Python mesh state is stale.",)
        else:
            diagnostics = ("Native editor selection is unavailable; Python selection fallback is blocked.",)
        return self._result(session, "select", status="error", diagnostics=diagnostics, metrics=metrics)

    def _record_selection_history(
        self,
        session: _MeshEditSession,
        previous_selection: MeshEditSelection,
        selected: MeshEditSelection,
        *,
        label: str,
    ) -> None:
        if previous_selection == selected:
            return
        _clear_history_stack(session.redo_stack)
        self._push_history_snapshot(
            session,
            _MeshHistorySnapshot(
                mesh=None,
                mode=session.mode,
                selection=previous_selection,
                edit_operations=tuple(session.edit_operations),
                history_action="select",
                history_label=str(label or "Select"),
                selection_only=True,
                object_transform=session.object_transform,
            ),
        )
        self._trim_session_history(session)

    def _apply_geometry_command(
        self,
        session: _MeshEditSession,
        command: MeshEditCommand,
        action: str,
        selection: MeshEditSelection,
        require_native: bool,
        command_mode: str,
    ) -> MeshEditResult:
        service_started = time.perf_counter()
        from cdmw.services.mesh_asset_context import is_item_set
        asset_context_before = session.archive_refit_context
        if is_item_set(session.archive_refit_context) and _command_may_change_topology(action, command, selection):
            from cdmw.services.mesh_item_set_editing import guard_item_set_topology
            from cdmw.services.mesh_asset_context import PART_ATTRIBUTE
            mesh_before = self.working_mesh(session.session_id)
            guard_item_set_topology(session, mesh_before, action, selection, command.params)
            # Capture ownership before deletion/reordering can change an index.
            session.edit_operations = tuple(
                replace(row, metadata={**row.metadata, "asset_part_id": getattr(mesh_before.submeshes[row.submesh_index], PART_ATTRIBUTE)})
                if "asset_part_id" not in row.metadata and 0 <= row.submesh_index < len(mesh_before.submeshes)
                else row for row in mesh_edit_operations_from_dicts(session.edit_operations))
        else:
            if _command_may_change_topology(action, command, selection):
                guard_left_out_islands(session, self.working_mesh(session.session_id, clone=False), selection)
            if action in GROWING_ACTIONS:
                guard_single_file_topology(session, self.working_mesh(session.session_id, clone=False), action, selection)
        geometry_layers_before = session.geometry_layers
        active_geometry_layer_before = session.active_geometry_layer_id
        geometry_layer_copy_counter_before = session.geometry_layer_copy_counter
        if require_native and not native_mesh_core_available():
            raise RuntimeError(f"native mesh editor unavailable for {action}; Python mesh-edit fallback is disabled")
        topology_started = time.perf_counter()
        topology_before = (
            _session_mesh_structure_signature(session)
            if _command_may_change_topology(action, command, selection)
            else None
        )
        topology_ms = max(0.0, (time.perf_counter() - topology_started) * 1000.0)
        pushed_history = action in MESH_GEOMETRY_ACTIONS and _records_history(command)
        native_history = pushed_history and require_native
        defer_history = pushed_history and not native_history and _can_defer_native_live_history(action, command)
        history_mode = session.mode
        command_for_apply = command
        history_pushed = False
        if defer_history:
            command_for_apply = replace(
                command,
                params={**dict(command.params or {}), "_require_native_history_delta": True},
            )
        elif pushed_history and not native_history:
            self._push_history(
                session,
                prefer_native=True,
                action=action,
                label=_history_action_label(action, command),
            )
            history_pushed = True
        if command.mode is not None:
            session.mode = command_mode
        execution = _MeshCommandExecution(
            session=session,
            command=command,
            action=action,
            selection=selection,
            service_started=service_started,
            topology_before=topology_before,
            history_mode=history_mode,
            history_selection=session.selection,
            pushed_history=pushed_history,
            defer_native_live_history=defer_history,
            history_pushed=history_pushed,
            fallback_event_start=len(native_mesh_core_fallback_events()),
            result_metrics={
                "service_prepare_ms": max(0.0, (time.perf_counter() - service_started) * 1000.0),
                "service_topology_signature_ms": topology_ms,
            },
        )
        self._dispatch_geometry_command(execution, command_for_apply, require_native)
        result = self._finish_geometry_command(execution)
        if result.ok and result.topology_changed:
            self._record_topology_edit_operations(session, action, command, result, topology_before or ())
            renumbered = renumbered_import_state(
                session.working_mesh, session.replacement_state, topology_before, result.submesh_counts
                or _session_mesh_structure_signature(session))
            if renumbered is not session.replacement_state:
                if session.undo_stack and not session.undo_stack[-1].restore_replacement_state:
                    session.undo_stack[-1].replacement_state = session.replacement_state
                    session.undo_stack[-1].restore_replacement_state = True
                session.replacement_state = renumbered
                self._schedule_mesh_layer_autosave(session)
            if is_item_set(session.archive_refit_context):
                from cdmw.services.mesh_asset_context import PART_ATTRIBUTE, item_set_bindings
                mesh = self.working_mesh(session.session_id)
                item_set_bindings(mesh, session.archive_refit_context)
                live_ids = {getattr(part, PART_ATTRIBUTE) for part in mesh.submeshes}
                context = session.archive_refit_context
                if not context.excluded_part_ids.issubset(live_ids):
                    if session.undo_stack:
                        session.undo_stack[-1].archive_refit_context = asset_context_before
                        session.undo_stack[-1].restore_archive_refit_context = True
                    session.archive_refit_context = replace(context, excluded_part_ids=context.excluded_part_ids & live_ids)
                session.edit_operations = tuple(
                    replace(row, metadata={**row.metadata, "asset_part_id": getattr(mesh.submeshes[row.submesh_index], PART_ATTRIBUTE)})
                    if "asset_part_id" not in row.metadata and 0 <= row.submesh_index < len(mesh.submeshes)
                    else row for row in mesh_edit_operations_from_dicts(session.edit_operations))
        if result.ok and result.topology_changed and topology_before is not None:
            after_count = (
                len(result.submesh_counts)
                if result.submesh_counts
                else max(0, len(topology_before) + int(result.submesh_count_delta or 0))
            )
            layers_changed = self._reconcile_geometry_layers_after_topology(
                session,
                action=action,
                command=command,
                selection=selection,
                before_count=len(topology_before),
                after_count=after_count,
            )
            if layers_changed:
                if execution.history_pushed and session.undo_stack:
                    marker = session.undo_stack[-1]
                    marker.geometry_layers = geometry_layers_before
                    marker.active_geometry_layer_id = active_geometry_layer_before
                    marker.geometry_layer_copy_counter = geometry_layer_copy_counter_before
                    marker.retained_bytes = 0
                    marker.retained_bytes = _history_snapshot_retained_bytes(marker)
                self._schedule_mesh_layer_autosave(session)
        return result

    def _record_topology_edit_operations(
        self,
        session: _MeshEditSession,
        action: str,
        command: MeshEditCommand,
        result: MeshEditResult,
        counts_before: Sequence[tuple[int, int]],
    ) -> None:
        """Record one stable operation per submesh that came back rebuildable.

        Recorded from the contract the native session actually produced, not from
        the action name: an admitted action whose submesh came back
        non-rebuildable records nothing, so the operation list never claims a
        lineage the geometry does not carry. ``counts_before`` are the vertex and
        face counts of each submesh as this edit received them.
        """
        operation_name = topology_operation_for_native_action(action)
        if not operation_name:
            return
        if action == "delete" and _truthy(command.params.get("delete_parts")):
            # Deleting whole parts is not Face Delete. It removes submeshes
            # rather than triangles, and recording it as the face operation would
            # claim a lineage for geometry that is simply gone.
            return
        affected = set(int(index) for index in tuple(result.affected_submesh_indices or ()))
        recorded: list[MeshEditOperation] = []
        for summary in tuple(session.native_editor_topology_summaries or ()):
            submesh_index = int(summary.get("index", -1))
            if submesh_index < 0 or (affected and submesh_index not in affected):
                continue
            previous = session.topology_operation_revision
            session.topology_operation_revision = previous + 1
            received = counts_before[submesh_index] if submesh_index < len(counts_before) else (
                summary.get("original_vertex_count", 0), summary.get("original_face_count", 0))
            recorded.append(
                MeshEditOperation(
                    operation=operation_name,
                    lod_index=0,
                    submesh_index=submesh_index,
                    vertex_count=int(summary.get("vertex_count", 0)),
                    source="resident_native",
                    metadata=topology_operation_metadata(
                        input_vertex_count=int(received[0]),
                        input_face_count=int(received[1]),
                        output_vertex_count=int(summary.get("vertex_count", 0)),
                        output_face_count=int(summary.get("face_count", 0)),
                        source_revision=previous,
                        result_revision=previous + 1,
                    ),
                )
            )
        if recorded:
            # The admitted topology operation owns the output channels and its
            # original-relative mapping. Earlier morph rows describe the old
            # vertex count and must not reject a later Bake -> Face Delete.
            targets = {(row.lod_index, row.submesh_index) for row in recorded}
            retained = []
            for value in session.edit_operations:
                rows = mesh_edit_operations_from_dicts((value,))
                if rows and rows[0].created_by == "CDMW Morph & Refit" and (
                    rows[0].operation in {"replace_positions_same_count", "replace_normals_same_count"}
                    and (rows[0].lod_index, rows[0].submesh_index) in targets
                ):
                    continue
                retained.append(value)
            session.edit_operations = tuple(retained) + tuple(recorded)

    def _dispatch_geometry_command(
        self,
        execution: _MeshCommandExecution,
        command_for_apply: MeshEditCommand,
        require_native: bool,
    ) -> None:
        dispatch_started = time.perf_counter()
        try:
            result = _apply_native_editor_session_geometry_action(
                execution.session,
                command_for_apply,
                execution.selection,
            )
            if result is not None:
                self._accept_native_geometry_result(execution, result)
            elif require_native:
                # Say which of the six refusal branches this was. Without it the
                # reader gets one sentence for six causes, and a session where
                # every stroke, Clear Selection and Finish Edit Mesh failed
                # cannot be told apart from a missing native module.
                rejection = str(getattr(execution.session, "native_editor_last_rejection", "") or "")
                if rejection:
                    raise RuntimeError(f"{rejection[:1].upper()}{rejection[1:]}")
                refusal = str(getattr(execution.session, "native_editor_last_refusal", "") or "unrecorded")
                # The sentence itself is a translated key, so it stays exactly as
                # it shipped; the branch name is appended outside it rather than
                # folded in, which would orphan the key in every catalog.
                message = (
                    f"native mesh editor session failed for {execution.action}; Python mesh-edit fallback is disabled"
                )
                raise RuntimeError(f"{message} [{refusal}]")
            elif execution.action not in _LEGACY_DISPLAY_CLEANUP_ACTIONS:
                raise RuntimeError(f"unsupported non-native mesh edit action: {execution.action}")
            else:
                execution.affected, execution.changed = apply_mesh_edit_geometry_action(
                    execution.session.working_mesh,
                    command_for_apply,
                    execution.selection,
                )
        except NativeLiveHistoryUnavailable:
            if not execution.defer_native_live_history:
                raise
            snapshot = _snapshot(execution.session, prefer_native=True)
            self._push_history_snapshot(
                execution.session,
                _MeshHistorySnapshot(
                    mesh=snapshot.mesh,
                    mode=execution.history_mode,
                    selection=execution.history_selection,
                    edit_operations=snapshot.edit_operations,
                    vertex_position_deltas=snapshot.vertex_position_deltas,
                    native_submesh_snapshot=snapshot.native_submesh_snapshot,
                    history_action=execution.action,
                    history_label=_history_action_label(execution.action, execution.command),
                    object_transform=snapshot.object_transform,
                ),
            )
            execution.history_pushed = True
            try:
                result = _apply_native_editor_session_geometry_action(
                    execution.session,
                    execution.command,
                    execution.selection,
                )
                if result is not None:
                    self._accept_native_geometry_result(execution, result)
                elif require_native:
                    raise RuntimeError(
                        f"native mesh editor session failed for {execution.action}; Python mesh-edit fallback is disabled"
                    )
                elif execution.action not in _LEGACY_DISPLAY_CLEANUP_ACTIONS:
                    raise RuntimeError(f"unsupported non-native mesh edit action: {execution.action}")
                else:
                    execution.affected, execution.changed = apply_mesh_edit_geometry_action(
                        execution.session.working_mesh,
                        execution.command,
                        execution.selection,
                    )
            except Exception:
                _discard_history_snapshot(execution.session.undo_stack)
                execution.history_pushed = False
                raise
        except Exception:
            if execution.history_pushed:
                _discard_history_snapshot(execution.session.undo_stack)
                execution.history_pushed = False
            raise
        execution.result_metrics["service_dispatch_ms"] = max(
            0.0,
            (time.perf_counter() - dispatch_started) * 1000.0,
        )

    @staticmethod
    def _accept_native_geometry_result(
        execution: _MeshCommandExecution,
        result: _NativeEditorApplyResult,
    ) -> None:
        execution.native_editor_result = result
        execution.affected, execution.changed = result.affected, result.changed
        execution.native_preview_vertex_update_groups = result.native_preview_vertex_update_groups
        execution.native_preview_triangle_groups = result.native_preview_triangle_groups
        execution.native_selection_groups = result.native_selection_groups
        # Geometry commands may carry the operation's explicit target selection
        # even when they are no-ops. Only topology results own/remap the live
        # selection; non-topology commands must not turn their target argument
        # into a persistent session selection.
        if result.native_selection is not None and bool(result.topology_changed):
            execution.session.selection = result.native_selection
        execution.native_submesh_counts = result.submesh_counts
        execution.result_metrics.update(result.metrics)
        execution.used_native_editor_session = True

    def _finish_geometry_command(self, execution: _MeshCommandExecution) -> MeshEditResult:
        topology_started = time.perf_counter()
        native_result = execution.native_editor_result
        if native_result is not None and native_result.topology_changed is not None:
            topology_changed = bool(native_result.topology_changed)
            submesh_count_delta = int(native_result.submesh_count_delta)
        elif execution.topology_before is None:
            topology_changed = False
            submesh_count_delta = 0
        else:
            topology_after = _session_mesh_structure_signature(execution.session)
            topology_changed = topology_after != execution.topology_before
            submesh_count_delta = len(topology_after) - len(execution.topology_before)
        execution.result_metrics["service_topology_compare_ms"] = max(
            0.0,
            (time.perf_counter() - topology_started) * 1000.0,
        )
        finalize_started = time.perf_counter()
        diagnostics = self._commit_geometry_command(execution, topology_changed)
        if topology_changed and execution.action == "delete":
            # Delete intentionally leaves no element selection. The native
            # report still describes the pre-delete target in some PAC paths;
            # publishing those face indices against compacted topology lights
            # unrelated faces and makes the deletion look random.
            execution.native_selection_groups = ()
        diagnostics = _append_unique_diagnostics(
            diagnostics,
            _native_blocked_fallback_diagnostics(execution.fallback_event_start),
        )
        execution.result_metrics["service_finalize_ms"] = max(
            0.0,
            (time.perf_counter() - finalize_started) * 1000.0,
        )
        result_started = time.perf_counter()
        result = self._result(
            execution.session,
            execution.action,
            affected=execution.affected,
            changed=execution.changed,
            native_selection_groups=execution.native_selection_groups,
            native_preview_vertex_update_groups=execution.native_preview_vertex_update_groups,
            native_preview_triangle_groups=execution.native_preview_triangle_groups,
            topology_changed=topology_changed
            or (
                execution.action in MESH_TOPOLOGY_ACTIONS
                and (bool(execution.affected) or bool(execution.changed))
            ),
            submesh_count_delta=submesh_count_delta,
            submesh_counts=execution.native_submesh_counts,
            diagnostics=diagnostics,
            metrics=execution.result_metrics,
        )
        metrics = dict(result.metrics)
        metrics["service_result_build_ms"] = max(0.0, (time.perf_counter() - result_started) * 1000.0)
        metrics["service_total_ms"] = max(0.0, (time.perf_counter() - execution.service_started) * 1000.0)
        return replace(result, metrics=metrics)

    def _commit_geometry_command(
        self,
        execution: _MeshCommandExecution,
        topology_changed: bool,
    ) -> tuple[str, ...]:
        session = execution.session
        changed_any = bool(execution.affected) or bool(execution.changed) or topology_changed
        if execution.history_pushed and not changed_any:
            _discard_history_snapshot(session.undo_stack)
            execution.history_pushed = False
        elif changed_any:
            if execution.defer_native_live_history and not execution.history_pushed:
                snapshot = _native_live_history_snapshot(
                    session,
                    execution.changed,
                    mode=execution.history_mode,
                    selection=execution.history_selection,
                )
                if snapshot is None:
                    raise RuntimeError("native live edit did not provide undo history delta")
                snapshot.history_action = execution.action
                snapshot.history_label = _history_action_label(execution.action, execution.command)
                self._push_history_snapshot(session, snapshot)
            elif execution.used_native_editor_session and execution.pushed_history and not execution.history_pushed:
                result = execution.native_editor_result
                stroke_id = result.native_stroke_id if result is not None else ""
                cancelled = result.native_stroke_cancelled if result is not None else False
                if cancelled and stroke_id:
                    if (
                        session.undo_stack
                        and session.undo_stack[-1].native_editor_history
                        and session.undo_stack[-1].native_editor_stroke_id == stroke_id
                    ):
                        _discard_history_snapshot(session.undo_stack)
                elif (
                    stroke_id
                    and session.undo_stack
                    and session.undo_stack[-1].native_editor_history
                    and session.undo_stack[-1].native_editor_stroke_id == stroke_id
                ):
                    execution.history_pushed = True
                else:
                    self._push_history_snapshot(
                        session,
                        _MeshHistorySnapshot(
                            mesh=None,
                            mode=execution.history_mode,
                            selection=execution.history_selection,
                            edit_operations=tuple(session.edit_operations),
                            native_editor_history=True,
                            native_editor_stroke_id=stroke_id,
                            history_action=execution.action,
                            history_label=_history_action_label(execution.action, execution.command),
                            object_transform=session.object_transform,
                        ),
                    )
                    execution.history_pushed = True
            if execution.used_native_editor_session:
                counts = _update_native_history_usage(session, execution.result_metrics)
                _trim_native_history_markers(session, *counts)
                self._trim_session_history(session)
            diagnostics = self._finalize_changed_geometry(execution, topology_changed)
            if topology_changed:
                self._invalidate_morph_after_topology_locked(session)
            self._schedule_mesh_layer_autosave(session)
            return diagnostics
        return ()

    def _finalize_changed_geometry(
        self,
        execution: _MeshCommandExecution,
        topology_changed: bool,
    ) -> tuple[str, ...]:
        session = execution.session
        if execution.used_native_editor_session and session.native_editor_mesh_dirty:
            indices = {int(index) for index in execution.affected if 0 <= int(index) < len(session.working_mesh.submeshes)}
            indices.update(
                int(index)
                for index in execution.changed
                if 0 <= int(index) < len(session.working_mesh.submeshes)
            )
            if topology_changed and not indices:
                indices.update(range(len(session.working_mesh.submeshes)))
            invalidated = tuple(
                index
                for index in sorted(indices)
                if execution.action in _TANGENT_INVALIDATING_ACTIONS
                and getattr(session.working_mesh.submeshes[index], "tangents", None)
            )
        else:
            invalidated = _invalidate_tangents_after_edit(
                session.working_mesh,
                execution.action,
                execution.affected,
                execution.changed,
                topology_changed=topology_changed,
            )
        diagnostics = (
            (f"Invalidated tangents for {len(invalidated)} part(s); run Generate Tangents before export.",)
            if invalidated
            else ()
        )
        _clear_history_stack(session.redo_stack)
        session.revision += 1
        if session.native_editor_mesh_dirty:
            _apply_native_editor_dirty_counts(session)
        else:
            refresh_mesh_totals(session.working_mesh)
        if not execution.used_native_editor_session:
            _close_native_editor_session(session)
        if execution.action == "delete" and _truthy(execution.command.params.get("delete_parts")):
            session.selection = MeshEditSelection()
        elif execution.used_native_editor_session and topology_changed and execution.action == "delete":
            session.selection = MeshEditSelection()
        elif execution.used_native_editor_session and topology_changed and session.native_editor_mesh_dirty:
            pass
        elif execution.action in MESH_TOPOLOGY_ACTIONS or topology_changed:
            session.selection = _prune_selection_to_mesh(session.working_mesh, session.selection)
        _record_session_edit_operations(
            session,
            execution.action,
            execution.command,
            execution.affected,
            execution.changed,
            topology_changed=topology_changed,
        )
        if execution.action in {"material_assign", "material_copy"}:
            texture = execution.command.params.get("texture") if execution.action == "material_assign" else None
            source = Path(str(texture or "")).expanduser() if texture is not None else None
            if source is not None and source.is_file():
                self.record_committed_texture_assignment(
                    session.session_id,
                    source,
                    resource_id=str(
                        execution.command.params.get(
                            "resource_id",
                            execution.command.params.get("texture_resource_id", ""),
                        )
                        or ""
                    ),
                    channel=str(execution.command.params.get("channel", "base") or "base"),
                    affected_submeshes=tuple(execution.affected),
                    logical_path=str(texture or ""),
                )
            else:
                session.material_generation += 1
        return diagnostics



def _coerce_command(command: MeshEditCommand | str) -> MeshEditCommand:
    if isinstance(command, MeshEditCommand):
        return command
    return MeshEditCommand(action=str(command))


def _history_action_label(action: str, command: MeshEditCommand | None = None) -> str:
    if command is not None and str(command.label or "").strip():
        return str(command.label).strip()
    normalized = str(action or "mesh_edit").strip().lower()
    params = dict(command.params or {}) if command is not None else {}
    if normalized == "select":
        operation = str(params.get("operation", params.get("selection_operation", "replace")) or "replace").strip().lower()
        return {
            "all": "Select All",
            "add": "Add Selection",
            "subtract": "Subtract Selection",
            "toggle": "Toggle Selection",
            "grow": "Grow Selection",
            "shrink": "Shrink Selection",
            "invert": "Invert Selection",
        }.get(operation, "Select")
    if normalized == "brush":
        tool = str(params.get("tool") or "brush").strip().replace("_", " ")
        return tool.title()
    if normalized == "transform":
        return "Move"
    return normalized.replace("_", " ").title() or "Mesh Edit"


def _history_entries(session: _MeshEditSession) -> tuple[MeshEditHistoryEntry, ...]:
    def entry(snapshot: _MeshHistorySnapshot, state: str) -> MeshEditHistoryEntry:
        action = str(snapshot.history_action or "mesh_edit").strip().lower()
        label = str(snapshot.history_label or "").strip() or _history_action_label(action)
        return MeshEditHistoryEntry(action=action, label=label, state=state)

    return tuple(entry(snapshot, "applied") for snapshot in session.undo_stack) + tuple(
        entry(snapshot, "undone") for snapshot in reversed(session.redo_stack)
    )


def _snapshot(session: _MeshEditSession, *, prefer_native: bool = False) -> _MeshHistorySnapshot:
    if _service_session_native_clone_supported(session.working_mesh):
        native_snapshot = snapshot_native_mesh_submeshes(session.working_mesh)
        if native_snapshot is not None:
            return _MeshHistorySnapshot(
                mesh=None,
                mode=session.mode,
                selection=session.selection,
                edit_operations=tuple(session.edit_operations),
                native_submesh_snapshot=native_snapshot,
                material_generation=session.material_generation,
                committed_texture_resources=tuple(
                    session.committed_texture_resources[key]
                    for key in sorted(session.committed_texture_resources)
                ),
                object_transform=session.object_transform,
            )
        if not _allow_python_history_snapshot_fallback(session.working_mesh, "history.snapshot"):
            raise RuntimeError("native mesh history snapshot capture failed and Python fallback was blocked")
    return _clone_history_snapshot_for_python_fallback(session)


def _dispose_history_snapshot(snapshot: _MeshHistorySnapshot) -> None:
    if snapshot.native_submesh_snapshot is not None:
        dispose_native_mesh_submesh_snapshot(snapshot.native_submesh_snapshot)
    disposed_sparse_ids: set[str] = set()
    for delta in snapshot.vertex_position_deltas:
        if delta.before_positions_binary is not None:
            dispose_native_mesh_history_delta(delta.before_positions_binary)
        snapshot_id = str(delta.native_sparse_snapshot_id or "").strip()
        if snapshot_id and snapshot_id not in disposed_sparse_ids:
            dispose_native_mesh_sparse_vertex_snapshot(snapshot_id)
            disposed_sparse_ids.add(snapshot_id)
    if snapshot.morph_session_state is not None:
        from cdmw.services.mesh_service_morph import (
            defer_mesh_morph_session_state_disposal,
            dispose_mesh_morph_session_state,
        )

        morph_state = snapshot.morph_session_state
        snapshot.morph_session_state = None
        try:
            dispose_mesh_morph_session_state(morph_state)
        except RuntimeError:
            defer_mesh_morph_session_state_disposal(morph_state)


def _discard_history_snapshot(stack: list[_MeshHistorySnapshot], index: int = -1) -> None:
    snapshot = stack.pop(index)
    _dispose_history_snapshot(snapshot)


def _clear_history_stack(stack: list[_MeshHistorySnapshot]) -> None:
    while stack:
        _discard_history_snapshot(stack)




def _update_native_history_usage(
    session: _MeshEditSession,
    metrics: Mapping[str, object] | None,
) -> tuple[bool, bool]:
    raw = dict(metrics or {})
    undo_count = _coerce_index(raw.get("native_history_undo_count"))
    redo_count = _coerce_index(raw.get("native_history_redo_count"))
    retained_bytes = _coerce_index(raw.get("native_history_retained_bytes"))
    if undo_count is not None and undo_count >= 0:
        session.native_history_undo_count = undo_count
    if redo_count is not None and redo_count >= 0:
        session.native_history_redo_count = redo_count
    if retained_bytes is not None and retained_bytes >= 0:
        session.native_history_retained_bytes = retained_bytes
    return undo_count is not None and undo_count >= 0, redo_count is not None and redo_count >= 0


def _trim_native_history_markers(
    session: _MeshEditSession,
    undo_count_known: bool,
    redo_count_known: bool,
) -> None:
    from cdmw.services.mesh_service_history import _active_native_history_indices

    for stack, retained_count, count_known in (
        (session.undo_stack, session.native_history_undo_count, undo_count_known),
        (session.redo_stack, session.native_history_redo_count, redo_count_known),
    ):
        if not count_known:
            continue
        indices = _active_native_history_indices(stack)
        for index in reversed(indices[:max(0, len(indices) - retained_count)]):
            _discard_history_snapshot(stack, index)




def _native_history_selection(report):
    native_selection_payload = native_mesh_editor_session_selection_from_report(report)
    native_selection = (
        MeshEditSelection.from_maps(
            vertices_by_submesh=native_selection_payload.get("vertices_by_submesh"),  # type: ignore[arg-type]
            edges_by_submesh=native_selection_payload.get("edges_by_submesh"),  # type: ignore[arg-type]
            faces_by_submesh=native_selection_payload.get("faces_by_submesh"),  # type: ignore[arg-type]
            source_indices=native_selection_payload.get("source_indices"),  # type: ignore[arg-type]
        )
        if native_selection_payload is not None
        else None
    )
    return native_selection


def _restore_native_editor_history(
    session: _MeshEditSession,
    snapshot: _MeshHistorySnapshot,
    action: str,
) -> _MeshRestoreOutcome:
    if not session.native_editor_session_ready:
        raise RuntimeError("native mesh editor history is unavailable for this session")
    current_mode = session.mode
    current_selection = session.selection
    current_edit_operations = tuple(session.edit_operations)
    current_geometry_layers = session.geometry_layers
    current_active_geometry_layer_id = session.active_geometry_layer_id
    current_geometry_layer_copy_counter = session.geometry_layer_copy_counter
    current_output_policy = session.output_policy
    current_output_destination = session.output_destination
    current_output_destination_ready = session.output_destination_ready
    current_object_transform = session.object_transform
    current_archive_refit_context = session.archive_refit_context
    current_replacement_state = session.replacement_state
    dirty_at_start = session.native_editor_mesh_dirty
    before_signature = (
        session.native_editor_mesh_dirty_counts
        if dirty_at_start and session.native_editor_mesh_dirty_counts
        else _mesh_structure_signature(session.working_mesh)
    )
    command = "redo" if action == "redo" else "undo"
    native_history_started = time.perf_counter()
    report = (
        redo_native_mesh_editor_session(session.session_id, timeout_seconds=20.0)
        if command == "redo"
        else undo_native_mesh_editor_session(session.session_id, timeout_seconds=20.0)
    )
    native_history_roundtrip_ms = max(0.0, (time.perf_counter() - native_history_started) * 1000.0)
    if report is None:
        raise RuntimeError(f"native mesh editor {command} failed: {last_native_mesh_core_job_error()}")
    native_preview_vertex_update_groups = native_mesh_editor_session_preview_vertex_update_groups(report)
    native_preview_triangle_groups = native_mesh_editor_session_preview_triangle_groups(report)
    native_selection = _native_history_selection(report)
    native_selection_groups = native_mesh_editor_session_selection_groups_from_report(report)
    apply_started = time.perf_counter()
    current_submesh_count = len(before_signature)
    dirty_counts = _native_editor_dirty_counts_from_report(
        report,
        current_submesh_count=current_submesh_count,
    )
    if dirty_counts:
        session.native_editor_mesh_dirty = True
        session.native_editor_mesh_dirty_counts = dirty_counts
        session.native_editor_reported_revision = _coerce_index(report.get("edit_revision"))
        _apply_native_editor_dirty_counts(session)
        applied = (
            _native_editor_report_affected_indices(report, len(dirty_counts)),
            _native_editor_report_changed_vertices(report, dirty_counts),
        )
    else:
        session.native_editor_session_ready = False
        raise RuntimeError(f"native mesh editor {command} did not return dirty submesh counts")
    python_apply_ms = max(0.0, (time.perf_counter() - apply_started) * 1000.0)
    if not session.native_editor_mesh_dirty:
        session.native_editor_mesh_signature = _native_editor_mesh_storage_signature(session.working_mesh)
    affected, changed_vertices_by_submesh = applied
    session.mode = snapshot.mode
    session.selection = native_selection if native_selection is not None else snapshot.selection
    session.edit_operations = tuple(snapshot.edit_operations)
    if snapshot.object_transform is not None:
        session.object_transform = snapshot.object_transform
    if snapshot.restore_geometry_layer_state:
        _restore_history_session_state(session, snapshot)
    elif snapshot.geometry_layers is not None:
        session.geometry_layers = _restore_geometry_layer_structure(
            snapshot.geometry_layers,
            current_geometry_layers,
        )
        layer_action_changes_active = (
            str(snapshot.history_action or "").strip().lower() == "paste"
            or str(snapshot.history_label or "").strip().lower() == "delete layer"
        )
        requested_active = (
            snapshot.active_geometry_layer_id
            if layer_action_changes_active
            else current_active_geometry_layer_id
        ) or "base"
        session.active_geometry_layer_id = (
            requested_active
            if any(layer.layer_id == requested_active for layer in session.geometry_layers)
            else "base"
        )
        session.geometry_layer_copy_counter = int(snapshot.geometry_layer_copy_counter or 0)
        session.geometry_layer_revision += 1
    session.native_editor_selection_signature = ()
    after_signature = session.native_editor_mesh_dirty_counts if session.native_editor_mesh_dirty else _mesh_structure_signature(session.working_mesh)
    topology_changed, topology_affected, submesh_count_delta = _restore_topology_delta(
        before_signature,
        after_signature,
    )
    metrics = _native_editor_metrics(report)
    metrics["native_history_roundtrip_ms"] = native_history_roundtrip_ms
    metrics["native_history_overhead_ms"] = max(
        0.0,
        native_history_roundtrip_ms - metrics.get("cpp_ms", 0.0) - metrics.get("io_serialization_ms", 0.0),
    )
    metrics["python_apply_ms"] = python_apply_ms
    metrics["python_apply_deferred"] = 1.0 if session.native_editor_mesh_dirty else 0.0
    current_snapshot = _capture_history_material_state(
        session,
        _MeshHistorySnapshot(
            mesh=None,
            mode=current_mode,
            selection=current_selection,
            edit_operations=current_edit_operations,
            native_editor_history=True,
            native_editor_stroke_id=snapshot.native_editor_stroke_id,
            history_action=snapshot.history_action,
            history_label=snapshot.history_label,
            geometry_layers=(current_geometry_layers if snapshot.geometry_layers is not None else None),
            active_geometry_layer_id=(
                current_active_geometry_layer_id if snapshot.geometry_layers is not None else None
            ),
            geometry_layer_copy_counter=(
                current_geometry_layer_copy_counter if snapshot.geometry_layers is not None else None
            ),
            restore_geometry_layer_state=snapshot.restore_geometry_layer_state,
            output_policy=(current_output_policy if snapshot.output_policy is not None else None),
            output_destination=(
                current_output_destination if snapshot.output_destination is not None else None
            ),
            output_destination_ready=(
                current_output_destination_ready
                if snapshot.output_destination_ready is not None
                else None
            ),
            archive_refit_context=(
                current_archive_refit_context if snapshot.restore_archive_refit_context else None
            ),
            restore_archive_refit_context=snapshot.restore_archive_refit_context,
            replacement_state=(current_replacement_state if snapshot.restore_replacement_state else None),
            restore_replacement_state=snapshot.restore_replacement_state,
            object_transform=current_object_transform,
        ),
    )
    if not snapshot.restore_geometry_layer_state:
        _restore_history_session_state(session, snapshot)
    _restore_history_material_state(session, snapshot)
    return _MeshRestoreOutcome(
        snapshot=current_snapshot,
        changed_vertices_by_submesh=dict(changed_vertices_by_submesh),
        native_preview_vertex_update_groups=native_preview_vertex_update_groups,
        native_preview_triangle_groups=native_preview_triangle_groups,
        native_selection_groups=native_selection_groups,
        topology_changed=topology_changed,
        affected_submesh_indices=set(affected) | topology_affected,
        submesh_count_delta=submesh_count_delta,
        submesh_counts=after_signature,
        metrics=metrics,
    )


def _restore_snapshot(session: _MeshEditSession, snapshot: _MeshHistorySnapshot) -> _MeshRestoreOutcome:
    current_mode = session.mode
    current_selection = session.selection
    current_edit_operations = tuple(session.edit_operations)
    current_object_transform = session.object_transform
    before_signature = _mesh_structure_signature(session.working_mesh)
    if snapshot.selection_only:
        current_snapshot = _capture_history_material_state(
            session,
            _MeshHistorySnapshot(
                mesh=None,
                mode=current_mode,
                selection=current_selection,
                edit_operations=current_edit_operations,
                history_action=snapshot.history_action,
                history_label=snapshot.history_label,
                selection_only=True,
                object_transform=current_object_transform,
            ),
        )
        _capture_history_session_state(session, current_snapshot, snapshot)
        session.mode = snapshot.mode
        session.selection = snapshot.selection
        session.edit_operations = tuple(snapshot.edit_operations)
        if snapshot.object_transform is not None:
            session.object_transform = snapshot.object_transform
        session.native_editor_selection_signature = ()
        _restore_history_session_state(session, snapshot)
        _restore_history_material_state(session, snapshot)
        return _MeshRestoreOutcome(
            snapshot=current_snapshot,
            submesh_counts=before_signature,
        )
    changed_vertices_by_submesh: dict[int, Sequence[int] | set[int]] = {}
    if snapshot.mesh is not None:
        current_snapshot = _snapshot(session)
        session.working_mesh = snapshot.mesh
    elif snapshot.native_submesh_snapshot is not None:
        current_snapshot = _snapshot(session, prefer_native=True)
        if not restore_native_mesh_submesh_snapshot(session.working_mesh, snapshot.native_submesh_snapshot):
            raise RuntimeError("native mesh history snapshot restore failed")
    elif snapshot.hair_vertex_deltas:
        from cdmw.services.mesh_service_hair_transaction import restore_hair_vertices

        current_deltas = restore_hair_vertices(session.working_mesh, snapshot.hair_vertex_deltas)
        current_snapshot = _MeshHistorySnapshot(
            mesh=None, mode=current_mode, selection=current_selection,
            edit_operations=current_edit_operations, hair_vertex_deltas=current_deltas,
            object_transform=current_object_transform,
        )
        changed_vertices_by_submesh = {
            delta.submesh_index: delta.vertex_indices for delta in current_deltas
        }
    elif snapshot.vertex_position_deltas:
        current_deltas = _restore_vertex_position_deltas(session.working_mesh, snapshot.vertex_position_deltas)
        current_snapshot = _MeshHistorySnapshot(
            mesh=None,
            mode=current_mode,
            selection=current_selection,
            edit_operations=current_edit_operations,
            vertex_position_deltas=current_deltas,
            object_transform=current_object_transform,
        )
        changed_vertices_by_submesh = _changed_vertices_from_deltas(
            session.working_mesh,
            current_deltas or snapshot.vertex_position_deltas,
        )
    else:
        current_snapshot = _snapshot(session)
    current_snapshot.history_action = snapshot.history_action
    current_snapshot.history_label = snapshot.history_label
    _capture_history_material_state(session, current_snapshot)
    _capture_history_session_state(session, current_snapshot, snapshot)
    session.mode = snapshot.mode
    session.selection = snapshot.selection
    session.edit_operations = tuple(snapshot.edit_operations)
    if snapshot.object_transform is not None:
        session.object_transform = snapshot.object_transform
    session.native_editor_selection_signature = ()
    _restore_history_session_state(session, snapshot)
    _restore_history_material_state(session, snapshot)
    after_signature = _mesh_structure_signature(session.working_mesh)
    topology_changed, affected_submesh_indices, submesh_count_delta = _restore_topology_delta(
        before_signature,
        after_signature,
    )
    return _MeshRestoreOutcome(
        snapshot=current_snapshot,
        changed_vertices_by_submesh=changed_vertices_by_submesh,
        topology_changed=topology_changed,
        affected_submesh_indices=affected_submesh_indices,
        submesh_count_delta=submesh_count_delta,
        submesh_counts=after_signature,
    )


def _restore_topology_delta(
    before: tuple[tuple[int, int], ...],
    after: tuple[tuple[int, int], ...],
) -> tuple[bool, set[int], int]:
    if before == after:
        return False, set(), 0
    affected = {
        index
        for index in range(min(len(before), len(after)))
        if before[index] != after[index]
    }
    affected.update(range(min(len(before), len(after)), max(len(before), len(after))))
    return True, affected, len(after) - len(before)


def _changed_vertices_from_deltas(
    mesh: ParsedMesh,
    deltas: tuple[_MeshVertexPositionDelta, ...],
) -> dict[int, Sequence[int] | set[int]]:
    changed: dict[int, Sequence[int] | set[int]] = {}
    for delta in deltas:
        submesh_index = int(delta.submesh_index)
        if not 0 <= submesh_index < len(mesh.submeshes):
            continue
        vertex_count = len(mesh.submeshes[submesh_index].vertices or ())
        if (
            isinstance(delta.vertex_indices, range)
            and delta.vertex_indices.step == 1
            and delta.vertex_indices.start >= 0
            and delta.vertex_indices.stop <= vertex_count
        ):
            changed[submesh_index] = delta.vertex_indices
            continue
        indices = {
            int(index)
            for index in delta.vertex_indices
            if 0 <= int(index) < vertex_count
        }
        if indices:
            changed[submesh_index] = indices
    return changed




def _session_mesh_structure_signature(session: _MeshEditSession) -> tuple[tuple[int, int], ...]:
    if session.native_editor_mesh_dirty and session.native_editor_mesh_dirty_counts:
        return session.native_editor_mesh_dirty_counts
    return _mesh_structure_signature(session.working_mesh)
