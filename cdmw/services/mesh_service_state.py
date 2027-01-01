from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

from cdmw.services.mesh_morph_file_data import ProfileFileData

from cdmw.domain.mesh import (
    MeshAnimationClip,
    MeshEditCommand,
    MeshEditSelection,
    MeshObjectTransformState,
    MeshExportValidationReport,
)
from cdmw.modding.mesh_native_core import native_mesh_editor_session_generation
from cdmw.modding.mesh_parser import ParsedMesh
from cdmw.domain.mesh.replacement import MeshReplacementState
from cdmw.domain.mesh.hair import HairAuthoringState


@dataclass(slots=True)
class _MeshVertexPositionDelta:
    submesh_index: int
    vertex_indices: Sequence[int]
    positions: tuple[tuple[float, float, float], ...]
    native_sparse_snapshot_id: str = ""
    before_positions_binary: Mapping[str, object] | None = None


@dataclass(frozen=True, slots=True)
class _MeshHairVertexDelta:
    """Hair deformation history retains authored card normals, never smooths seams."""

    submesh_index: int
    vertex_indices: tuple[int, ...]
    positions: tuple[tuple[float, float, float], ...]
    normals: tuple[tuple[float, float, float], ...]
    tangents: tuple[tuple[float, ...], ...]
    tangent_signs: tuple[float, ...]
    tangent_report: object | None = None


@dataclass(frozen=True, slots=True)
class _MeshGeometryLayer:
    layer_id: str
    name: str
    submesh_indices: tuple[int, ...]
    visible: bool = True
    base: bool = False


@dataclass(slots=True)
class _MeshMorphSessionState:
    """Owned, transferable Morph & Refit runtime plus its Python metadata."""

    present: bool
    native_snapshot: Mapping[str, object] | None = None
    cache: object | None = None
    retained_bytes: int = 0
    session_revision: int = 0


@dataclass(slots=True)
class _MeshHistorySnapshot:
    mesh: ParsedMesh | None
    mode: str
    selection: MeshEditSelection
    edit_operations: tuple[object, ...] = ()
    vertex_position_deltas: tuple[_MeshVertexPositionDelta, ...] = ()
    native_submesh_snapshot: Mapping[str, object] | None = None
    native_editor_history: bool = False
    native_editor_stroke_id: str = ""
    history_action: str = ""
    history_label: str = ""
    # Immutable pixel deltas belonging to this geometry edit, shared by its reciprocal.
    blender_texture_batch: tuple = ()
    selection_only: bool = False
    geometry_layers: tuple[_MeshGeometryLayer, ...] | None = None
    active_geometry_layer_id: str | None = None
    geometry_layer_copy_counter: int | None = None
    restore_geometry_layer_state: bool = False
    output_policy: str | None = None
    output_destination: str | None = None
    output_destination_ready: bool | None = None
    morph_profile_root: str | None = None
    morph_profile_root_existed: bool | None = None
    morph_profile_files: tuple[tuple[str, ProfileFileData], ...] | None = None
    morph_profile_expected_fingerprint: str | None = None
    morph_session_state: _MeshMorphSessionState | None = None
    material_generation: int | None = None
    committed_texture_resources: tuple[_MeshCommittedTextureResource, ...] | None = None
    retained_bytes: int = 0
    object_transform: MeshObjectTransformState | None = None
    archive_refit_context: object | None = None
    restore_archive_refit_context: bool = False
    replacement_state: MeshReplacementState | None = None
    restore_replacement_state: bool = False
    hair_state: HairAuthoringState | None = None
    restore_hair_state: bool = False
    hair_vertex_deltas: tuple[_MeshHairVertexDelta, ...] = ()
    requires_edit_operations: bool | None = None
    # P14: the history journal depth of the state this entry restores.
    journal_depth: int | None = None


@dataclass(slots=True)
class _MeshRestoreOutcome:
    snapshot: _MeshHistorySnapshot
    changed_vertices_by_submesh: dict[int, Sequence[int] | set[int]] = field(default_factory=dict)
    native_preview_vertex_update_groups: tuple[Mapping[str, object], ...] = ()
    native_preview_triangle_groups: tuple[Mapping[str, object], ...] = ()
    native_selection_groups: tuple[Mapping[str, object], ...] = ()
    topology_changed: bool = False
    affected_submesh_indices: set[int] = field(default_factory=set)
    submesh_count_delta: int = 0
    submesh_counts: tuple[tuple[int, int], ...] = ()
    metrics: dict[str, float] = field(default_factory=dict)


@dataclass(slots=True)
class _NativeEditorApplyResult:
    affected: set[int]
    changed: dict[int, Sequence[int] | set[int]]
    metrics: dict[str, float] = field(default_factory=dict)
    native_preview_vertex_update_groups: tuple[Mapping[str, object], ...] = ()
    native_preview_triangle_groups: tuple[Mapping[str, object], ...] = ()
    native_selection: MeshEditSelection | None = None
    native_selection_groups: tuple[Mapping[str, object], ...] = ()
    native_stroke_id: str = ""
    native_stroke_phase: str = ""
    native_stroke_cancelled: bool = False
    topology_changed: bool | None = None
    submesh_count_delta: int = 0
    submesh_counts: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class _MeshCommittedTextureResource:
    resource_id: str
    channel: str
    affected_submeshes: tuple[int, ...]
    revision: int
    logical_path: str = ""
    source_dds_path: str = ""
    assigned_source_path: str = ""
    raw_bgra_path: str = ""
    width: int = 0
    height: int = 0
    row_pitch: int = 0


@dataclass(frozen=True, slots=True)
class MeshExportTextureSnapshot:
    resource_id: str
    channel: str
    affected_submeshes: tuple[int, ...]
    revision: int
    logical_path: str = ""
    width: int = 0
    height: int = 0
    row_pitch: int = 0
    dds_data: bytes = b""
    bgra_data: bytes = b""


@dataclass(frozen=True, slots=True)
class MeshExportSnapshot:
    session_id: str
    mesh_revision: int
    native_edit_revision: int
    material_generation: int
    texture_revisions: tuple[tuple[str, str, int], ...]
    mesh: ParsedMesh
    base_mesh: ParsedMesh | None
    original_data: bytes
    mesh_asset_parse_confidence: str = ""
    mesh_asset_source_hash: str = ""
    mesh_asset_source_size: int = 0
    mesh_asset_inferred_bone_count: int = 0
    skeleton_bone_count: int = 0
    no_op_roundtrip_report: Mapping[str, object] | None = None
    sidecar_warnings: tuple[object, ...] = ()
    edit_operations: tuple[object, ...] = ()
    requires_edit_operations: bool = False
    texture_resources: tuple[MeshExportTextureSnapshot, ...] = ()
    material_parameter_groups: tuple[Mapping[str, object], ...] = ()
    material_authority_fingerprint: str = ""
    material_authority_revision: int = 0
    archive_refit_context: object | None = None
    replacement_state: MeshReplacementState | None = None
    hair_state: HairAuthoringState | None = None
    # Per-source PAC sections, interpreted only after validated exact geometry.
    asset_part_inclusion: tuple[bool, ...] = ()
    #: One file of an item set: (part index, cloth rule, jiggle rule) to patch into the built
    #: file, and the appearance their heights are measured in.
    asset_physics_rules: tuple[tuple[int, object, object], ...] = ()
    asset_appearance: object | None = None
    #: One file of an item set: parts the exact writer refuses are rebuilt from their own records.
    rebuild_refused_parts: bool = False
    #: The geometry layers' revision with ``mesh_revision`` (None: not captured).
    geometry_layer_revision: int | None = None
    #: The appearance ``mesh`` is displayed with, when it holds the displayed shape.
    displayed_appearance: object | None = None


@dataclass(frozen=True, slots=True)
class MeshPreparedWorkingMeshReplacement:
    """Fully prepared replacement that can be committed by revision in one lock."""

    session_id: str
    expected_revision: int
    working_mesh: ParsedMesh
    selection: MeshEditSelection
    previous_working_mesh: ParsedMesh
    previous_selection: MeshEditSelection
    previous_object_transform: MeshObjectTransformState
    validation_report: MeshExportValidationReport
    previous_sidecar_warnings: tuple[object, ...] = ()
    previous_edit_operations: tuple[object, ...] = ()
    previous_requires_edit_operations: bool = False
    sidecar_warnings: tuple[object, ...] = ()
    edit_operations: tuple[object, ...] = ()
    requires_edit_operations: bool = False
    archive_refit_context: object | None = None
    previous_archive_refit_context: object | None = None
    replacement_state: MeshReplacementState | None = None
    previous_replacement_state: MeshReplacementState | None = None
    hair_state: HairAuthoringState | None = None
    previous_hair_state: HairAuthoringState | None = None
    blender_texture_batch: tuple = ()


@dataclass(slots=True)
class _MeshEditSession:
    session_id: str
    base_mesh: ParsedMesh
    working_mesh: ParsedMesh
    original_data: bytes = b""
    archive_refit_context: object | None = None
    # Morph & Refit's jiggle-transfer Undo history (JiggleTransferHistory), made on first use;
    # its current settings are also kept on archive_refit_context for drafts.
    jiggle_transfer_history: object | None = field(default=None, repr=False)
    # Why the last Fit to body used only the current body; empty after an authored-body Fit.
    refit_reference_reason: str = ""
    replacement_state: MeshReplacementState | None = None
    hair_state: HairAuthoringState | None = None
    mesh_asset_parse_confidence: str = ""
    replacement_output: object | None = None
    mesh_asset_source_hash: str = ""
    mesh_asset_source_size: int = 0
    mesh_asset_inferred_bone_count: int = 0
    no_op_roundtrip_report: Mapping[str, object] | None = None
    sidecar_warnings: tuple[object, ...] = ()
    edit_operations: tuple[object, ...] = ()
    requires_edit_operations: bool = False
    # Monotonic per-session counter behind the topology operations' recorded
    # source/result revisions. Continuity is proven from these, not inferred
    # from the operation names.
    topology_operation_revision: int = 0
    # Contract state from the most recent native apply report, kept because the
    # Python working mesh is still deliberately stale when an operation is
    # recorded.
    native_editor_topology_summaries: tuple[Mapping[str, int], ...] = ()
    # Part index -> for each vertex, the earlier vertices it was made of and their weights.
    native_editor_vertex_sources: Mapping[int, Sequence[Sequence[tuple[int, float]]]] = field(default_factory=dict)
    base_mesh_is_original_parse: bool = False
    neutral_appearance: object | None = None
    # Set when the working mesh itself holds the shape the character is displayed
    # in: the PABC appearance that shape came from. ``neutral_appearance`` above
    # is for a session that holds the bind pose and still has to be displayed.
    displayed_appearance: object | None = None
    source_coordinate_base_mesh: ParsedMesh | None = None
    # ``source_coordinate_base_mesh`` in the displayed shape, made on first use.
    displayed_source_base_mesh: ParsedMesh | None = field(default=None, repr=False)
    mesh_format: str = ""
    lod_index: int = 0
    output_policy: str = "read_only"
    output_destination: str = ""
    output_destination_ready: bool = False
    mode: str = "object"
    selection: MeshEditSelection = field(default_factory=MeshEditSelection)
    selection_revision: int = 0
    object_transform: MeshObjectTransformState = field(default_factory=MeshObjectTransformState)
    geometry_layers: tuple[_MeshGeometryLayer, ...] = ()
    active_geometry_layer_id: str = "base"
    geometry_layer_copy_counter: int = 0
    geometry_layer_revision: int = 0
    morph_session_revision: int = 0
    native_clipboard_ready: bool = False
    item_set_clipboard_assets: frozenset[str] = frozenset()
    mesh_layer_project_path: Path | None = None
    mesh_layer_workspace_manifest_path: Path | None = None
    mesh_layer_workspace_mode: str = ""
    # A planned saved-draft folder that the first save creates, with copies
    # of the session's source mesh (see mesh_saved_work_service).
    mesh_draft_plan: object | None = None
    # Parts hidden with View in the editor's Parts list. Viewport only; the
    # editor reports them at Finish and receives them again when it reopens.
    viewport_hidden_parts: tuple[int, ...] = ()
    # The workflow the accepted edit goes back to, such as "new_item" for a model
    # Create New Item opened. Empty for an ordinary Mesh Editor session.
    handoff_target: str = ""
    mesh_layer_autosave_timer: threading.Timer | None = field(default=None, repr=False)
    mesh_layer_autosave_thread: threading.Thread | None = field(default=None, repr=False)
    mesh_layer_autosave_stop_event: threading.Event | None = field(default=None, repr=False)
    mesh_layer_autosave_requested_key: tuple[int, int] = (-1, -1)
    mesh_layer_autosave_saved_key: tuple[int, int] = (-1, -1)
    mesh_layer_autosave_error: str = ""
    # Editor requests the user is waiting for (Mesh Editor protocol requests). An
    # autosave due while one runs starts after it instead (2026-11-23).
    foreground_requests: int = 0
    mesh_layer_autosave_after_foreground: bool = False
    mesh_layer_loaded_generation: str = ""
    # P14: where this state sits in the draft's history journal, and what the
    # steps since the last journal record were.
    history_journal_depth: int = 0
    history_journal_labels: list[str] = field(default_factory=list)
    history_journal_parts: set[int] = field(default_factory=set)
    history_journal_edited: bool = False
    history_journal_error: str = ""
    # P14: the next journal record is the state the user finished.
    history_journal_clean_pending: bool = False
    #: A mesh without a draft: the (revision, layer revision) Finish or Build last
    #: recorded as clean; None while it is the state it opened with (8.7 D4, 8.8 R12).
    history_clean_key: tuple[int, int] | None = None
    #: The draft's journal could not be read fully when it opened: this session
    #: neither rewrites nor prunes it, and adds no step to it (section 8.8 R8).
    history_journal_readonly: str = ""
    #: The generation the draft opened with when the journal names no step yet: it
    #: is journalled with the first record, so that step can be undone (8.7 D3).
    history_journal_base_generation: str = ""
    # P15 repair A1: Finish ended an editor session; the next draft save removes
    # its recovery point, once the draft holds the edits.
    history_recovery_clear_on_save: bool = False
    #: The recovery point that clean-up is for: a newer editor's is kept (8.8 R13).
    history_recovery_clear_generation: str = ""
    #: (generation, bytes) of the recovery point last measured for the cap (8.9).
    history_recovery_size: tuple[str, int] | None = None
    #: Why a recovery point that exists was not restored ("" when none, or restored).
    history_recovery_problem: str = ""
    # P14: a Mesh Editor shadow keeps its unfinished state beside the draft it
    # edits: (project path, source SHA-256, the draft generation it started from).
    history_recovery_target: tuple[Path, str, str] | None = None
    history_recovery_draft: tuple[object, bytes] | None = field(default=None, repr=False)
    # The game's file as it was read; the shadow's own base is the state it opened at.
    history_recovery_source_mesh: ParsedMesh | None = field(default=None, repr=False)
    history_journal_cache: tuple[object, object] | None = field(default=None, repr=False)
    skeleton: object | None = None
    skeleton_source: str = ""
    skeleton_resolution_reason: str = ""
    skeleton_descriptor_source: str = ""
    skeleton_variation_source: str = ""
    animation_constraint_source: str = ""
    animation_constraint_evidence: dict[str, object] = field(default_factory=dict)
    socket_source: str = ""
    pose_preview_enabled: bool = False
    pose_preview_active_cached: bool = False
    selected_bone_index: int = -1
    bone_pose_rotations: dict[int, tuple[float, float, float]] = field(default_factory=dict)
    animation_clip: MeshAnimationClip | None = None
    animation_playback_enabled: bool = False
    animation_time_seconds: float = 0.0
    animation_loop: bool = True
    animation_speed: float = 1.0
    revision: int = 0
    material_generation: int = 0
    committed_texture_resources: dict[tuple[str, str], _MeshCommittedTextureResource] = field(default_factory=dict)
    pending_bridge_textures: tuple = ()
    resident_material_parameters: dict[int, dict[str, object]] = field(default_factory=dict)
    material_authority_fingerprint: str = ""
    material_authority_revision: int = 0
    texture_resource_root: Path | None = None
    export_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    closed: bool = False
    native_editor_session_ready: bool = False
    native_editor_session_generation: int = 0
    native_editor_selection_signature: tuple[object, ...] = ()
    selection_stroke_id: str = ""
    selection_stroke_sequence: int = -1
    selection_stroke_start: MeshEditSelection | None = None
    native_editor_active_stroke_id: str = ""
    native_editor_mesh_signature: tuple[object, ...] = ()
    native_editor_mesh_dirty: bool = False
    native_editor_mesh_dirty_counts: tuple[tuple[int, int], ...] = ()
    #: The core's own edit count in its last report; it starts at 0 whenever the core opens the mesh.
    native_editor_reported_revision: int | None = None
    # Why the last native geometry apply gave up. Six branches used to return a
    # bare None that the caller reported as one sentence, so a session where
    # every stroke was refused could not say which of the six it hit.
    native_editor_last_refusal: str = ""
    # The mesh helper's own sentence when it turned the edit down and kept the session.
    native_editor_last_rejection: str = ""
    # How many times the resident session died holding edits this side never
    # received, and had to be abandoned back to the last exported state.
    native_editor_lost_recoveries: int = 0
    # The core lost this session after it was opened (a job given up on, or the
    # core starting again). Morph & Refit reads it: what the lost runtime held
    # cannot be opened again from this side's geometry.
    native_editor_runtime_lost: bool = False
    resident_interaction_process_generation: int = 0
    resident_interaction_last_sequence: int = 0
    resident_interaction_ledger: dict[int, tuple[str, object]] = field(default_factory=dict)
    undo_stack: list[_MeshHistorySnapshot] = field(default_factory=list)
    redo_stack: list[_MeshHistorySnapshot] = field(default_factory=list)
    native_history_undo_count: int = 0
    native_history_redo_count: int = 0
    native_history_retained_bytes: int = 0


def note_native_editor_session_open(session: _MeshEditSession) -> None:
    """The core has just opened this edit's mesh; remember which opening is its own."""

    session.native_editor_session_ready = True
    session.native_editor_session_generation = native_mesh_editor_session_generation(session.session_id)


@dataclass(slots=True)
class _MeshCommandExecution:
    session: _MeshEditSession
    command: MeshEditCommand
    action: str
    selection: MeshEditSelection
    service_started: float
    topology_before: tuple[tuple[int, int], ...] | None
    history_mode: str
    history_selection: MeshEditSelection
    pushed_history: bool
    defer_native_live_history: bool
    history_pushed: bool
    fallback_event_start: int
    result_metrics: dict[str, float]
    affected: set[int] = field(default_factory=set)
    changed: dict[int, Sequence[int] | set[int]] = field(default_factory=dict)
    used_native_editor_session: bool = False
    native_editor_result: _NativeEditorApplyResult | None = None
    native_preview_vertex_update_groups: tuple[Mapping[str, object], ...] = ()
    native_preview_triangle_groups: tuple[Mapping[str, object], ...] = ()
    native_selection_groups: tuple[Mapping[str, object], ...] = ()
    native_submesh_counts: tuple[tuple[int, int], ...] = ()
