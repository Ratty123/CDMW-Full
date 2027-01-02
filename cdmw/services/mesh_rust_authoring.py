"""Isolated Rust Mesh Editor session, package, and atomic publication boundary.

The Rust process never receives the live :class:`MeshService`.  It edits an
owned package backed by a second service and the result crosses into the live
session only through ``prepare_working_mesh_replacement`` followed by one
revision-checked commit.
"""

from __future__ import annotations

import copy
import ctypes
import hashlib
import json
import logging
import math
import os
import re
import shutil
import stat
import struct
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from ctypes import wintypes
from dataclasses import dataclass, field, fields, is_dataclass, replace
from enum import Enum
from functools import wraps
from pathlib import Path, PurePosixPath
from types import MappingProxyType, SimpleNamespace
from uuid import uuid4

from cdmw.services.mesh_morph_file_data import ProfileFileData, write_profile_file
from cdmw.services.mesh_rust_preview_files import (
    remember_verified_preview_file,
    verified_preview_file_digest,
)
from cdmw.services.mesh_service_history_files import _mesh_morph_profile_state_fingerprint
from cdmw.core.archive import ensure_archive_preview_source
from cdmw.core.common import (
    read_file_bytes_cancellable,
)
from cdmw.core.filesystem import filesystem_path, logical_path, quarantine_verified_directory, resolve_logical_path
from cdmw.domain.cancellation import RunCancelled
from cdmw.domain.mesh import MeshEditCommand, MeshEditResult, MeshEditSelection
from cdmw.domain.mesh.export_validation import MeshExportValidationReport, describe_mesh_export_issue
from cdmw.domain.mesh.morph import MeshMorphDefinition, MeshRefitDriverRegion, MeshRefitGarmentSettings
from cdmw.domain.mesh.authoring_capability import (
    MeshOutputPolicy,
    ITEM_SET_REBUILD_ACTIONS,
    action_authoring_capability,
    geometry_layer_authoring_capability,
)
from cdmw.modding.mesh_glb_interchange import import_glb_with_sidecar
from cdmw.modding.mesh_obj_importer import import_obj
from cdmw.modding.mesh_pac_skin_contract import (
    replacement_skin_part_safe,
    pac_skin_part_layout_matches,
    pac_skin_row_capacity,
    pac_skin_rows_safe,
)
from cdmw.modding.mesh_parser import (
    PAC_SKIN_PALETTE_SLOTS,
    PAC_SKIN_WEIGHT_LAYOUT,
    ParsedMesh,
    resolve_pac_bone_palette,
)
from cdmw.models import ArchiveEntry, PbdProfileContext, PreviewMaterialParameterInput
from cdmw.rendering.crimson_shader_registry import normalize_shader_family
from cdmw.rendering.material_category_contract import (
    MATERIAL_CATEGORY_UNCLASSIFIED,
    is_known_material_category,
    material_category_code,
)
from cdmw.services.material_authority_resource_service import (
    _encode_owned_dds,
    _encode_owned_image_dds_batch,
    _projected_rgba_dds_bytes,
)
from cdmw.services.mesh_dotnet_material_bindings import (
    _DOTNET_PREVIEW_MATERIAL_ATTRS,
    _native_archive_texture_path,
    copy_dotnet_preview_material_bindings,
    count_dotnet_own_material_bindings,
)
from cdmw.services.mesh_dotnet_material_package import (
    MATERIAL_SYNTHESIS_BUDGET_SKIPPED,
    compile_mesh_dotnet_material_manifest,
)
from cdmw.services.mesh_dotnet_material_state import (
    mesh_dotnet_material_state_payload,
)
from cdmw.services.mesh_free_edit_output import publish_free_edit_output, unused_free_edit_destination
from cdmw.services.mesh_morph_profiles import mesh_morph_profile_root
from cdmw.services.mesh_new_parts import archive_source, use_replacement_state
from cdmw.services.mesh_refit_loading import append_refit_mesh, stage_refit_morph_runtime
from cdmw.services.mesh_rust_contract import (
    RUST_MESH_AUTHORING_PACKAGE,
    RUST_MESH_CANDIDATE,
    RUST_MESH_EDIT_BACKEND,
    RUST_MESH_EDITOR_BINARY,
    RUST_MESH_EDITOR_PROTOCOL,
    RUST_MESH_MAX_PAYLOAD_BYTES,
    RUST_MESH_RENDERER,
    RUST_VERTEX_PARAMETERS_CAPABILITY,
    RustMeshExecutableResolution,
    resolve_rust_mesh_editor,
    rust_mesh_editor_candidate_paths,
)
from cdmw.services.mesh_rust_state_cache import (
    PreparedMeshDocument, RustMeshStateCache, source_skin_identity,
)
from cdmw.services.mesh_rust_document import (
    BINARY_MESH_DOCUMENT_TYPE, BinaryMeshDocumentError, BinaryMeshDocumentSizeError,
    decode_mesh_document, encode_mesh_document,
)
from cdmw.services.mesh_service import (
    MeshService,
    _dispose_history_snapshot,
    _geometry_layers_from_project_payload,
)
from cdmw.services.mesh_service_history import (
    _mesh_history_directory_identity,
    _mesh_morph_profile_directory_state,
    _pinned_mesh_history_parent,
)
from cdmw.services.mesh_service_kernel import _invalidate_tangents_after_edit
from cdmw.services.mesh_service_morph import mesh_morph_profile_lock
from cdmw.services.mesh_service_selection import _prune_selection_to_mesh
from cdmw.services.mesh_import_vertex_sources import cloth_follows_edit
from cdmw.services.mesh_replacement_added_parts import (
    COPYING_ACTIONS, SEPARATE_REFUSAL, copy_inside_parts, edit_cloth_parts,
)
from cdmw.services.mesh_single_file_rebuild import (
    displayed_file_mesh,
    opened_on_changed_parts,
    parts_differ,
    replacement_rebuilds_parts,
    selects_file_parts,
    editor_keeps_whole_mesh,
    session_rebuilds_parts,
)

_CANDIDATE_FILE_RE = re.compile(r"candidate-[0-9]+-[A-Za-z0-9_-]+\.json\Z")
_STATE_FILE_RE = re.compile(r"state-[0-9]+-[0-9a-f]{10}\.(?:json|bin)\Z")
_MATERIAL_STATE_FILE_RE = re.compile(r"material-state-(?:base|[0-9a-f]{32})\.json\Z")
_TEXTURE_FILE_RE = re.compile(r"texture-[0-9]{4}-[0-9a-f]{12}\.dds\Z")
#: Textures edited live in the Mesh Editor (live_texture_updates.EDITS_DIRNAME): one file
#: per edited texture, its newest revision, written as ``.partial`` then renamed.
_LIVE_TEXTURE_EDITS_DIR = "texture_edits"
_LIVE_TEXTURE_EDIT_RE = re.compile(r"[0-9a-f]{16}-r[0-9]{1,9}\.(?:dds|partial)\Z")
_LIVE_TEXTURE_EDITS_MAX_ENTRIES = 512
_LIVE_TEXTURE_EDIT_MAX_FILE_BYTES = 8192 * 8192 * 4 + 4096
#: Pictures of the 3D view the editor draws for an AI app (``editor_control`` "capture",
#: cdmw_host_controls.rs), read and removed by view_tools._helper_picture.
_VIEW_CAPTURES_DIR = "captures"
_VIEW_CAPTURE_RE = re.compile(r"view-[0-9]{1,19}\.png\Z")
_VIEW_CAPTURES_MAX_ENTRIES = 64
_VIEW_CAPTURE_MAX_FILE_BYTES = 2048 * 2048 * 4 + 4096
_LOGGER = logging.getLogger(__name__)
_REFERENCE_FILE_RE = re.compile(r"(?:reference-(?:0[1-9]|[12][0-9]|3[0-2])|companion-(?:0[1-9]|[12][0-9]|3[0-3]))\.bin\Z")
_PREVIEW_GEOMETRY_FILE_RE = re.compile(
    r"preview-geometry-[0-9]{4}-[0-9a-f]{12}\.bin\Z"
)
_PREVIEW_IDENTITY_FILE_RE = re.compile(
    r"preview-identity-[0-9]{4}-[0-9a-f]{12}\.bin\Z"
)
_TEXTURE_IDENTITY_RE = re.compile(
    r"^(?P<prefix>.+)_(?P<identity>[0-9]{4})(?P<suffix>(?:_[a-z0-9]+)*)$",
    re.IGNORECASE,
)
_TEXTURE_SLOT_DISCRIMINATOR_RE = re.compile(
    r"^(?P<base>.+_[0-9]{4})_[0-9]{2}$",
    re.IGNORECASE,
)
_TEXTURE_FAMILY_RE = re.compile(r"^(?P<family>cd_[a-z0-9]+_)", re.IGNORECASE)
_RUST_TEXTURE_SNAPSHOT_LIMIT = 2_048
_RUST_PREVIEW_MATERIAL_SOURCE_LIMIT = 4_096
# Layered armor can legitimately carry several independently owned PAC material
# graphs in one preview.  Keep the traversal bounded, but allow the seven-owner
# Wandering Freesword graph (~70k visited metadata nodes) through unchanged.
_RUST_PREVIEW_MATERIAL_VALUE_ITEMS = 131_072
# A Preview Core source carries its texture batch, whose layer colours lie nine levels down.
_RUST_PREVIEW_MATERIAL_VALUE_DEPTH = 12
_RUST_PREVIEW_PACKAGE_MANIFEST_MAX_BYTES = 16 * 1024 * 1024
_RUST_PREVIEW_PACKAGE_BATCH_LIMIT = 4_096
_RUST_PREVIEW_PACKAGE_TEXTURE_LIMIT = 65_536
_RUST_FAST_PREVIEW_TEXTURE_BUDGET_BYTES = 128 * 1024 * 1024
_RUST_EXTERNAL_PREVIEW_TEXTURE_MAX_DIMENSION = 2_048
_RUST_MATERIAL_PRESENTATION_LIMIT = 2_048
_RUST_MATERIAL_SYNTHESIS_DIAGNOSTIC_LIMIT = 64
_RUST_MATERIAL_SYNTHESIS_DIAGNOSTIC_TEXT_LIMIT = 384
_RUST_MATERIAL_SYNTHESIS_BUDGET_CODE = "material_synthesis_budget_exceeded"
# Allowance per output pixel for the material being composed: its per-layer
# PNG maps exist until it resolves. Large multi-material DLC models measured up
# to 25 bytes per pixel on 2026-10-31.
_RUST_SYNTHESIS_COMPILE_BYTES_PER_PIXEL = 32
# Resolved maps each composed material keeps until they are encoded (measured
# at most 4.3 bytes per pixel once the per-layer maps are freed).
_RUST_SYNTHESIS_RETAINED_BYTES_PER_PIXEL = 8
_RUST_SYNTHESIS_OUTPUT_MAX_DIMENSION = 2_048
_RUST_MATERIAL_LUMINANCE_GUARD_SAMPLE_DIMENSION = 128
_RUST_MATERIAL_LUMINANCE_GUARD_MAX_IMAGE_DIMENSION = 8_192
_RUST_MATERIAL_LUMINANCE_GUARD_MAX_IMAGE_PIXELS = 16_777_216
_RUST_MATERIAL_LUMINANCE_GUARD_MAX_MULTIPLIER = 1.20
_RUST_MATERIAL_LUMINANCE_GUARD_MAX_ABSOLUTE_INCREASE = 20.0 / 255.0
_RUST_MATERIAL_LUMINANCE_GUARD_MAX_SURFACE_FACES = 2_048
_RUST_MATERIAL_LUMINANCE_GUARD_SAMPLES_PER_FACE = 7
_RUST_MATERIAL_LUMINANCE_GUARD_MAX_SURFACE_SAMPLES = (
    _RUST_MATERIAL_LUMINANCE_GUARD_MAX_SURFACE_FACES
    * _RUST_MATERIAL_LUMINANCE_GUARD_SAMPLES_PER_FACE
)
_LAYER_GENERATION_RE = re.compile(r"generation-[0-9]+-[0-9a-f]{8}\Z")
_PROFILE_MAX_DEPTH = 4
#: The slider profile library the session copies, bounded as the editor bounds that folder
#: (MAX_PROFILE_FILE_BYTES, MAX_PROFILE_TOTAL_BYTES and MAX_PROFILE_ENTRIES in
#: cdmw_session.rs; tests/test_session_contract_limits.py compares them).
PROFILE_MAX_FILE_BYTES = 256 * 1024 * 1024
PROFILE_MAX_TOTAL_BYTES = 1024 * 1024 * 1024
PROFILE_MAX_ENTRIES = 4096
_MORPH_STATE_MAX_BYTES = 16 * 1024 * 1024
_GENERATED_MAX_ENTRIES = 65_536
_GENERATED_MAX_DEPTH = 8
_GENERATED_MAX_FILE_BYTES = 64 * 1024 * 1024
_GENERATED_MAX_TOTAL_BYTES = 512 * 1024 * 1024
_SESSION_MAX_ENTRIES = 131_072
_SESSION_MAX_TOTAL_BYTES = 768 * 1024 * 1024
_TEXTURE_MAX_FILE_BYTES = 512 * 1024 * 1024
_TEXTURE_RESOURCE_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "base_color",
        (
            "preview_texture_dds_path",
            "preview_texture_path",
            "preview_base_texture_default_path",
            "texture",
        ),
    ),
    (
        "normal",
        (
            "preview_normal_texture_dds_path",
            "preview_normal_texture_path",
            "preview_normal_texture_default_path",
        ),
    ),
    (
        "material",
        (
            "preview_material_texture_dds_path",
            "preview_material_texture_path",
            "preview_material_texture_default_path",
        ),
    ),
    (
        "height",
        (
            "preview_height_texture_dds_path",
            "preview_height_texture_path",
            "preview_height_texture_default_path",
        ),
    ),
    (
        "emissive",
        (
            "preview_emissive_texture_dds_path",
            "preview_emissive_texture_path",
            "preview_emissive_texture_default_path",
        ),
    ),
)
_RUST_TEXTURE_PATH_NAME_COMPANIONS: Mapping[str, str] = MappingProxyType(
    {
        "preview_normal_texture_path": "preview_normal_texture_name",
        "preview_normal_texture_dds_path": "preview_normal_texture_name",
        "preview_normal_texture_default_path": "preview_normal_texture_default_name",
        "preview_material_texture_path": "preview_material_texture_name",
        "preview_material_texture_dds_path": "preview_material_texture_name",
        "preview_material_texture_default_path": "preview_material_texture_default_name",
        "preview_height_texture_path": "preview_height_texture_name",
        "preview_height_texture_dds_path": "preview_height_texture_name",
        "preview_height_texture_default_path": "preview_height_texture_default_name",
        "preview_emissive_texture_path": "preview_emissive_texture_name",
        "preview_emissive_texture_dds_path": "preview_emissive_texture_name",
        "preview_emissive_texture_default_path": "preview_emissive_texture_default_name",
    }
)
_RUST_ARCHIVE_TEXTURE_ROLE_NAME_ATTRIBUTES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "normal": (
            "preview_normal_texture_name",
            "preview_normal_texture_default_name",
        ),
        "material": (
            "preview_material_texture_name",
            "preview_material_texture_default_name",
        ),
        "height": (
            "preview_height_texture_name",
            "preview_height_texture_default_name",
        ),
        "emissive": (
            "preview_emissive_texture_name",
            "preview_emissive_texture_default_name",
        ),
    }
)
_RUST_SYNTHESIZED_TEXTURE_ROLES: tuple[
    tuple[str, tuple[str, ...], str], ...
] = (
    ("base_color", ("base", "albedo", "diffuse"), "base"),
    ("normal", ("normal",), "normal"),
    ("roughness", ("roughness",), "roughness"),
    ("metalness", ("metallic", "metalness"), "metalness"),
    ("occlusion", ("occlusion",), "occlusion"),
    ("specular", ("specular",), "specular"),
    ("height", ("height",), "height"),
    ("emissive", ("emissive",), "emissive"),
)
_RUST_SYNTHESIZED_SCALAR_ROLES = frozenset(
    {"roughness", "metalness", "occlusion", "specular"}
)
_RUST_SYNTHESIS_OUTPUT_CHANNELS = frozenset(
    {"base", "normal", "roughness", "metalness", "occlusion", "specular", "height"}
)
_RUST_PACKED_SURFACE_COMPONENT_ROLES = frozenset({"roughness", "metalness"})
_RUST_DIRECT_FALLBACK_PARAMETER_KEYS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "base_color": frozenset({"basecolortexture", "overlaycolortexture"}),
        "normal": frozenset({"normalmap", "normaltexture"}),
        "material": frozenset({"materialtexture"}),
        "height": frozenset({"displacementtexture", "heighttexture"}),
    }
)
_RUST_DIRECT_FALLBACK_SEMANTICS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "base_color": frozenset(
            {"albedo", "base", "base_color", "color", "diffuse", "material"}
        ),
        "normal": frozenset({"material", "normal"}),
        "material": frozenset(
            {
                "material",
                "material_response",
                "packed_material",
                "specular",
                "surface",
            }
        ),
        "height": frozenset({"displacement", "height", "material"}),
    }
)
_RUST_DIRECT_FALLBACK_DISPOSITIONS = frozenset(
    {"", "direct", "layer_material_response", "promoted", "recorded"}
)
_RUST_CONSERVED_PACKED_SURFACE_OUTPUT_ROLES = frozenset(
    {"material", "roughness", "metalness", "occlusion", "specular"}
)
_RUST_DEDICATED_MATERIAL_INPUT_ROLES = frozenset(
    {
        "layer_mask",
        "skin_detail_mask",
        "skin_detail_normal",
        "skin_detail_material",
    }
)
_RUST_REJECTED_GLOBAL_INPUT_DISPOSITIONS = frozenset(
    {
        "layer_only",
        "layer_material_response",
        "layer_direction",
        "layer_flow",
        "diagnostic_only",
    }
)
_RUST_GLOBAL_INPUT_DISPOSITIONS = frozenset(
    {"", "direct", "promoted", "recorded"}
)
_RUST_REJECTED_GLOBAL_INPUT_SOURCE_KINDS = frozenset(
    {
        "crimson_flow_vector",
        "crimson_hair_aging_color",
        "crimson_hair_direction",
        "crimson_eye_layer",
    }
)
_RUST_PRIMARY_MATERIAL_SOURCE_KINDS = frozenset(
    {
        "",
        "crimson_hair_material_response",
        "crimson_layer_material_response",
        "crimson_skin_material_response",
        "crimson_static_multitextured_material_response",
    }
)


@dataclass(slots=True)
class _RustMaterialSynthesisState:
    attempted: bool = False
    generated_binding_count: int = 0
    fast_preview_texture_bytes: int = 0
    presentation_overrides: dict[tuple[int, int], dict[str, object]] = field(
        default_factory=dict
    )
    diagnostics: list[dict[str, object]] = field(default_factory=list)
    dropped_diagnostic_count: int = 0
    luminance_guard_count: int = 0
    luminance_guard_adjustments: list[dict[str, object]] = field(
        default_factory=list
    )
    dropped_luminance_guard_count: int = 0
    encoding_order: tuple[_RustMaterialSynthesisBatch, int] | None = None
    # (lod, submesh) owners left on direct DDS to keep the output in bounds.
    budget_skipped: set[tuple[int, int]] = field(default_factory=set)


class _RustMaterialSynthesisBatch:
    """Parallel composition with one ordered, shared preview encoding budget."""

    def __init__(self, state: _RustMaterialSynthesisState, stop_event: threading.Event | None):
        self.state = state
        self.stop_event = stop_event
        self.aborted = threading.Event()
        self.condition = threading.Condition()
        self.next_index = 0
        self.finished: set[int] = set()

    def is_set(self) -> bool:
        return self.aborted.is_set() or bool(self.stop_event and self.stop_event.is_set())

    def wait_for_encoding(self, index: int) -> None:
        with self.condition:
            while index != self.next_index and not self.is_set():
                self.condition.wait(timeout=0.025)
            if self.is_set():
                raise RunCancelled("Mesh texture preparation was cancelled")

    def finish(self, index: int) -> None:
        with self.condition:
            self.finished.add(index)
            while self.next_index in self.finished:
                self.finished.remove(self.next_index)
                self.next_index += 1
            self.condition.notify_all()

    def cancel(self) -> None:
        self.aborted.set()
        with self.condition:
            self.condition.notify_all()


def _encode_rust_preview_dds(
    source: Path,
    target: Path,
    channel: str,
    stop_event: threading.Event,
    synthesis_state: _RustMaterialSynthesisState,
    *,
    source_color_policy: str = "auto",
) -> dict[str, object]:
    """Encode a generated Rust preview map while bounding RGBA DDS expansion."""

    if synthesis_state.encoding_order is not None:
        batch, index = synthesis_state.encoding_order
        batch.wait_for_encoding(index)
        return _encode_rust_preview_dds(
            source, target, channel, stop_event, batch.state,
            source_color_policy=source_color_policy,
        )

    remaining_budget = max(
        0,
        _RUST_FAST_PREVIEW_TEXTURE_BUDGET_BYTES
        - max(0, int(synthesis_state.fast_preview_texture_bytes)),
    )
    artifact = _encode_owned_dds(
        source,
        target,
        channel,
        stop_event,
        source_color_policy=source_color_policy,
        preview_uncompressed_max_bytes=remaining_budget,
        # Preview maps are disposable; the full BC7 search took seconds per
        # 1024-pixel map and dominated large-model preparation.
        bc7_quick=True,
    )
    if bool(artifact.get("preview_uncompressed", False)):
        synthesis_state.fast_preview_texture_bytes += max(
            0,
            int(artifact.get("byte_count", 0) or 0),
        )
    return artifact


def _encode_rust_preview_dds_batch(
    jobs: Sequence[tuple[Path, Path, str]],
    stop_event: threading.Event,
    synthesis_state: _RustMaterialSynthesisState,
) -> tuple[dict[str, object], ...]:
    """Encode one preview's external images in a single native batch."""

    remaining_budget = max(
        0,
        _RUST_FAST_PREVIEW_TEXTURE_BUDGET_BYTES
        - max(0, int(synthesis_state.fast_preview_texture_bytes)),
    )
    artifacts = _encode_owned_image_dds_batch(
        jobs,
        stop_event,
        preview_uncompressed_max_bytes=remaining_budget,
        max_dimension=_RUST_EXTERNAL_PREVIEW_TEXTURE_MAX_DIMENSION,
        bc7_quick=True,
    )
    synthesis_state.fast_preview_texture_bytes += sum(
        max(0, int(artifact.get("byte_count", 0) or 0))
        for artifact in artifacts
        if bool(artifact.get("preview_uncompressed", False))
    )
    return artifacts


def _record_rust_material_synthesis_diagnostic(
    state: _RustMaterialSynthesisState,
    code: str,
    *,
    lod_index: int,
    submesh_index: int | None = None,
    detail: object = "",
) -> None:
    if len(state.diagnostics) >= _RUST_MATERIAL_SYNTHESIS_DIAGNOSTIC_LIMIT:
        state.dropped_diagnostic_count += 1
        return
    row: dict[str, object] = {
        "code": str(code or "material_synthesis_fallback")[:64],
        "lod_index": max(0, int(lod_index)),
        "fallback": "direct_dds",
    }
    if submesh_index is not None:
        row["submesh_index"] = max(0, int(submesh_index))
    text = " ".join(str(detail or "").split())[
        :_RUST_MATERIAL_SYNTHESIS_DIAGNOSTIC_TEXT_LIMIT
    ]
    if text:
        row["detail"] = text
    state.diagnostics.append(row)


def _record_rust_material_synthesis_budget_skip(
    state: _RustMaterialSynthesisState,
    *,
    lod_index: int,
    submesh_index: int,
    detail: object,
) -> None:
    owner = (max(0, int(lod_index)), max(0, int(submesh_index)))
    if owner not in state.budget_skipped:
        state.budget_skipped.add(owner)
        _record_rust_material_synthesis_diagnostic(
            state,
            _RUST_MATERIAL_SYNTHESIS_BUDGET_CODE,
            lod_index=owner[0],
            submesh_index=owner[1],
            detail=detail,
        )


def _record_rust_material_luminance_guard(
    state: _RustMaterialSynthesisState,
    *,
    lod_index: int,
    submesh_index: int,
    direct_mean_luma: float,
    generated_mean_luma: float,
    capped_mean_luma: float,
    rgb_scale: float,
    sampling_basis: str = "whole_image_alpha_weighted",
    sample_count: int = 0,
) -> None:
    state.luminance_guard_count += 1
    if (
        len(state.luminance_guard_adjustments)
        >= _RUST_MATERIAL_SYNTHESIS_DIAGNOSTIC_LIMIT
    ):
        state.dropped_luminance_guard_count += 1
        return
    state.luminance_guard_adjustments.append(
        {
            "code": "generated_base_luminance_capped",
            "lod_index": max(0, int(lod_index)),
            "submesh_index": max(0, int(submesh_index)),
            "direct_mean_luma": round(float(direct_mean_luma), 6),
            "generated_mean_luma": round(float(generated_mean_luma), 6),
            "capped_mean_luma": round(float(capped_mean_luma), 6),
            "rgb_scale": round(float(rgb_scale), 6),
            "sampling_basis": str(sampling_basis or "whole_image_alpha_weighted")[
                :64
            ],
            "sample_count": max(0, min(int(sample_count), 0x7FFF_FFFF)),
        }
    )


def _rust_generated_presentation_overrides(
    row: Mapping[str, object],
    applied_roles: set[str],
) -> dict[str, object]:
    overrides: dict[str, object] = {}
    if "normal" in applied_roles:
        normal_y_policy = str(
            row.get("normal_y_policy", "preserve") or "preserve"
        ).strip().casefold()
        overrides["normal_y_policy"] = (
            normal_y_policy
            if normal_y_policy in {"preserve", "invert_green_for_directx"}
            else "preserve"
        )
    if "base_color" in applied_roles:
        alpha_mode = str(row.get("alpha_mode", "") or "").strip().casefold()
        if alpha_mode in {"opaque", "cutout", "blend"}:
            overrides["alpha_mode"] = alpha_mode
        if "alpha_cutoff" in row:
            overrides["alpha_cutoff"] = row.get("alpha_cutoff")
        if "double_sided" in row:
            overrides["double_sided"] = bool(row.get("double_sided", False))
        parameters = row.get("parameters", {})
        if isinstance(parameters, Mapping):
            texture_tint = _rust_material_optional_color(
                parameters,
                "texture_tint",
            )
            if texture_tint is not None:
                overrides["texture_tint"] = texture_tint
            glow_surface_color = _rust_material_optional_color(parameters, "glow_surface_color")
            if glow_surface_color is not None:
                overrides["glow_surface_color"] = glow_surface_color
            base_tint_strength = _rust_material_optional_scalar(
                parameters,
                "base_tint_strength",
                minimum=0.0,
                maximum=1.0,
            )
            if base_tint_strength is not None:
                overrides["base_tint_strength"] = base_tint_strength
    return overrides


def _clear_rust_material_synthesis_results(
    state: _RustMaterialSynthesisState,
) -> None:
    state.generated_binding_count = 0
    state.presentation_overrides.clear()
    state.luminance_guard_count = 0
    state.luminance_guard_adjustments.clear()
    state.dropped_luminance_guard_count = 0


_HOST_TOPOLOGY_ACTION_PARAMS: dict[str, frozenset[str]] = {
    "delete": frozenset({"delete_parts"}),
    "subdivide": frozenset(),
    "refine_smooth": frozenset({"smooth_strength", "smooth_iterations"}),
    "duplicate": frozenset(),
    "extrude": frozenset({"offset"}),
    "inset": frozenset({"amount"}),
    "loop_cut": frozenset({"cuts", "factor"}),
    "edge_split": frozenset(),
    "split": frozenset(),
    "dissolve": frozenset(),
    "bridge": frozenset(),
    "fill": frozenset(),
    "merge": frozenset(),
    "weld": frozenset({"threshold"}),
    "separate": frozenset(),
}
_HOST_TOPOLOGY_ACTIONS = frozenset(_HOST_TOPOLOGY_ACTION_PARAMS)

_HOST_MESH_ACTION_PARAMS: dict[str, frozenset[str]] = {
    "mirror": frozenset({"axis", "in_place"}),
    "remove_doubles": frozenset({"threshold", "distance", "merge_distance"}),
    "delete_loose_vertices": frozenset(),
    "compact_orphans": frozenset(),
    "fix_winding": frozenset(),
    "fill_holes": frozenset(),
    "recalculate_normals": frozenset(),
    "generate_tangents": frozenset(),
    "flip_normals": frozenset(),
    "sharpen_normals": frozenset(),
    "soften_normals": frozenset(),
    "weighted_normals": frozenset(),
    "copy_normals": frozenset(),
    # Move, rotate and scale the selection by numbers (AI connections' mesh_transform): the
    # same MeshService transform the Grab, Move, Rotate and Scale tools' results become.
    "transform": frozenset({"translate", "rotate_degrees", "scale", "pivot", "recompute_normals"}),
    "uv_transform": frozenset(
        {
            "offset",
            "scale",
            "rotate",
            "rotate_degrees",
            "pivot",
            "flip_u",
            "flip_v",
            "uv_island",
            "selection_mode",
            "normalize",
            "target_min",
            "target_max",
            "align_u",
            "align_v",
            "projection",
            "plane",
            "axis",
            "pack",
            "pack_columns",
            "padding",
            "snap_grid",
            "snap_pixels",
            "texture_width",
            "texture_height",
            "texture_size",
            "auto_uv",
            "resolution",
            "allow_topology_change",
            "fallback_projection",
        }
    ),
}

# Only actions whose result can grow the mesh need the expensive disposable
# execution before the authoritative shadow command.  Same-size and shrinking
# actions are bounded from the current document and then execute their native
# kernel once.
_HOST_MESH_ACTIONS_REQUIRING_RESULT_PREFLIGHT = frozenset(
    {
        "mirror",
        "fill_holes",
        "generate_tangents",
    }
)


def _mesh_action_requires_result_preflight(command: MeshEditCommand) -> bool:
    action = str(command.action or "").strip().lower()
    if action in _HOST_MESH_ACTIONS_REQUIRING_RESULT_PREFLIGHT:
        return True
    return action == "uv_transform" and _command_truthy(
        (command.params or {}).get("auto_uv", False)
    )


def _mesh_action_capacity_factor(command: MeshEditCommand) -> int:
    """Conservatively admit same-size edits that may add one vertex channel."""

    action = str(command.action or "").strip().lower()
    if action in {
        "recalculate_normals",
        "flip_normals",
        "sharpen_normals",
        "soften_normals",
        "weighted_normals",
        "copy_normals",
        "uv_transform",
    }:
        return 2
    return 1


def _mesh_topology_counts(mesh: ParsedMesh) -> tuple[tuple[int, int], ...]:
    return tuple(
        (len(submesh.vertices), len(submesh.faces))
        for level in _mesh_lods(mesh)
        for submesh in level
    )
_RUST_MESH_ACTION_ARGUMENTS = frozenset({"action", "selection", "params", "label"})
_RUST_TOPOLOGY_ARGUMENTS = frozenset({"action", "selection", "params", "label"})
_RUST_RIG_SELECTION_ARGUMENTS = frozenset({"selection"})
_RUST_RIG_SELECT_BONE_ARGUMENTS = frozenset({"bone_index"})
# Morph & Refit's port, jiggle-transfer, body-hiding and batch settings: they change
# session records and previews, never the mesh (`mesh_rust_refit_extensions.py`).
_REFIT_EXTENSION_COMMANDS = frozenset({
    "refit_jiggle_transfer", "refit_body_hiding", "refit_port_outfit", "refit_batch",
})
_RUST_RIG_ADJUST_ARGUMENTS = frozenset({"selection", "delta"})
# Rig page pose/clip preview commands and explicit-row weight commands (mesh_rust_rig_tools.py).
from cdmw.services.mesh_rust_rig_tools import (  # noqa: E402
    RIG_POSE_COMMANDS as _RIG_POSE_COMMANDS,
    RIG_ROW_COMMANDS as _RIG_ROW_COMMANDS,
)
_SKELETON_STATE_MAX_BONES = 512
_SKELETON_STATE_MAX_PARTS = 4096
_SKELETON_STATE_MAX_SELECTED_WEIGHTS = 256
_SKELETON_STATE_MAX_TEXT = 1024


class RustMeshAuthoringError(RuntimeError):
    """Base error returned to the managed Rust process."""


class RustMeshProtocolError(RustMeshAuthoringError):
    """The process supplied a malformed, stale, or unowned protocol payload."""


class RustMeshValidationError(RustMeshAuthoringError):
    """A candidate could not pass the existing CDMW export contract."""


class RustMeshCancellationError(RustMeshAuthoringError):
    """The owning CDMW window cancelled before a Finish commit linearized."""


class _RustMaterialSynthesisBudgetError(RustMeshProtocolError):
    """Material synthesis output outgrew the session's aggregate byte limit."""


_RUST_PREVIEW_MATERIAL_CONTEXT_ATTR = "_cdmw_rust_mesh_preview_material_context"


@dataclass(frozen=True, slots=True)
class _RustMeshPreviewMaterialContext:
    preview_model: object | None
    material_package_path: str
    unavailable_reason: str
    target_entry: ArchiveEntry | None = None
    texture_entries: tuple[ArchiveEntry, ...] = ()
    physics_profile_context: PbdProfileContext | None = None
    archive_source: object | None = None


@dataclass(frozen=True, slots=True)
class _RustPreviewMaterialSourceSnapshot:
    values: Mapping[str, object]

    def __getattr__(self, name: str) -> object:
        try:
            return self.values[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


@dataclass(frozen=True, slots=True)
class _RustPreviewMaterialModelSnapshot:
    path: str
    submeshes: tuple[_RustPreviewMaterialSourceSnapshot, ...]
    meshes: tuple[object, ...] = ()


_RUST_PREVIEW_MATERIAL_IDENTITY_ATTRS = (
    "name",
    "material",
    "material_name",
    "texture",
    "texture_name",
    "submesh_index",
    "source_submesh_index",
    "material_slot_index",
    "preview_dotnet_scene_material_slot_index",
    "preview_pac_material_owner_slot_index",
)


def _validate_bounded_rust_material_value(
    value: object,
    budget: list[int],
    *,
    depth: int = 0,
    validated: dict[int, int] | None = None,
) -> None:
    budget[0] -= 1
    if budget[0] < 0 or depth > _RUST_PREVIEW_MATERIAL_VALUE_DEPTH:
        raise RustMeshAuthoringError(
            "Resolved Archive Browser material context exceeds the safe snapshot limit."
        )
    if isinstance(value, str) and len(value) > 32_768:
        raise RustMeshAuthoringError(
            "Resolved Archive Browser material context exceeds the safe snapshot limit."
        )
    if isinstance(value, (bytes, bytearray, memoryview)) and len(value) > 65_536:
        raise RustMeshAuthoringError(
            "Resolved Archive Browser material context exceeds the safe snapshot limit."
        )
    if validated is None:
        validated = {}
    # Shared parameter tables are one retained object in the detached snapshot.
    # Count every reference, but walk its fields only once at a given depth.
    # Remember only completed walks so cycles still fail the depth bound.
    if id(value) in validated and depth <= validated[id(value)]:
        return
    if isinstance(value, Mapping):
        if len(value) > _RUST_PREVIEW_MATERIAL_VALUE_ITEMS:
            raise RustMeshAuthoringError(
                "Resolved Archive Browser material context exceeds the safe snapshot limit."
            )
        for key, item in value.items():
            _validate_bounded_rust_material_value(key, budget, depth=depth + 1, validated=validated)
            _validate_bounded_rust_material_value(item, budget, depth=depth + 1, validated=validated)
        validated[id(value)] = depth
        return
    if is_dataclass(value) and not isinstance(value, type):
        for item in getattr(value, "__dataclass_fields__", {}).values():
            _validate_bounded_rust_material_value(
                getattr(value, item.name),
                budget,
                depth=depth + 1,
                validated=validated,
            )
        validated[id(value)] = depth
        return
    if isinstance(value, Sequence) and not isinstance(
        value,
        (str, bytes, bytearray, memoryview),
    ):
        if len(value) > _RUST_PREVIEW_MATERIAL_VALUE_ITEMS:
            raise RustMeshAuthoringError(
                "Resolved Archive Browser material context exceeds the safe snapshot limit."
            )
        for item in value:
            _validate_bounded_rust_material_value(item, budget, depth=depth + 1, validated=validated)
        validated[id(value)] = depth


def _deduplicate_rust_texture_input_parameters(
    value: object,
    source_parameters: tuple[object, ...],
) -> object:
    """Share equal layer tables and drop exact copies of the source table.

    Archive Browser texture bindings can each retain the complete owning PAC
    material-parameter tuple.  Copying that same immutable table into every
    Rust snapshot input multiplies a legitimate layered weapon by tens of
    thousands of recursively visited values without adding any information.
    Keep the authoritative source-level table once. Inputs with distinct layer
    values retain their tables and ownership in the detached snapshot.
    """

    if not isinstance(value, Sequence) or isinstance(
        value,
        (str, bytes, bytearray, memoryview),
    ):
        return value
    normalized: list[object] = []
    parameter_tables: dict[tuple[object, ...], tuple[object, ...]] = {}
    changed = False
    for item in value:
        input_parameters = getattr(item, "material_parameters", None)
        if (
            input_parameters
            and is_dataclass(item)
            and not isinstance(item, type)
            and source_parameters
            and tuple(input_parameters) == source_parameters
        ):
            item = replace(item, material_parameters=())
            changed = True
        elif input_parameters and is_dataclass(item) and not isinstance(item, type):
            parameters = tuple(input_parameters)
            if all(isinstance(parameter, PreviewMaterialParameterInput) for parameter in parameters):
                # Native batches carry a separate parameter table for each
                # layer, often repeated on dozens of texture inputs. Preserve
                # each layer's values and owner, sharing only equal tables.
                key = tuple(
                    tuple(getattr(parameter, field) for field in parameter.__dataclass_fields__)
                    for parameter in parameters
                )
                try:
                    retained = parameter_tables.setdefault(key, parameters)
                except TypeError:
                    # Malformed/non-scalar metadata still goes through the
                    # ordinary bounded validator, without interning it.
                    retained = parameters
                if retained is not input_parameters:
                    item = replace(item, material_parameters=retained)
                    changed = True
        normalized.append(item)
    if not changed:
        return value
    return tuple(normalized)


def _rust_rgb_texture_parameter_identity(
    value: object,
) -> tuple[str, str, str] | None:
    """Return the channel-local identity for an explicit PAC texture row."""

    parameter_name = str(getattr(value, "parameter_name", "") or "").strip()
    if not parameter_name or parameter_name[-1:] not in {"R", "G", "B"}:
        return None
    parameter_kind = str(
        getattr(value, "parameter_kind", "") or ""
    ).strip().casefold()
    if parameter_kind and parameter_kind != "texture":
        return None
    texture_path = str(
        getattr(value, "texture_path", "")
        or getattr(value, "source_texture_path", "")
        or getattr(value, "source_dds_path", "")
        or getattr(value, "texture_name", "")
        or ""
    ).replace("\\", "/").strip()
    family = "".join(
        character
        for character in parameter_name[:-1].casefold()
        if character.isalnum()
    )
    if not family or not texture_path:
        return None
    return family, parameter_name[-1].casefold(), texture_path.casefold()


def _rust_input_matches_declared_texture(value: object, texture_path: str) -> bool:
    declared = str(texture_path or "").replace("\\", "/").strip().casefold()
    if not declared:
        return False
    declared_name = PurePosixPath(declared).name
    for attribute in ("source_texture_path", "source_dds_path", "texture_name"):
        candidate = str(getattr(value, attribute, "") or "").replace(
            "\\", "/"
        ).strip().casefold()
        if not candidate:
            continue
        if candidate == declared or PurePosixPath(candidate).name == declared_name:
            return True
    return False


def _rust_input_is_owner_qualified_sidecar(value: object) -> bool:
    sidecar_kind = str(getattr(value, "sidecar_kind", "") or "").strip(
        "."
    ).casefold()
    if sidecar_kind not in {"pac_xml", "pami"}:
        return False
    authority = str(
        getattr(value, "binding_authority", "") or ""
    ).strip().casefold()
    if authority and authority not in {"authoritative", "exact"}:
        return False
    try:
        owner_slot_index = int(getattr(value, "owner_slot_index", -1))
    except (TypeError, ValueError, OverflowError):
        owner_slot_index = -1
    return owner_slot_index >= 0 or bool(
        str(getattr(value, "owner_wrapper_item_id", "") or "").strip()
    )


def _preserve_rust_same_path_rgb_texture_inputs(
    value: object,
    source_parameters: tuple[object, ...],
) -> object:
    """Restore channel-local PAC bindings collapsed by a path-only preview row.

    PAC materials legitimately bind one DDS to separate R/G/B parameters.  A
    prepared preview may retain only the first row while its authoritative
    source parameter table still contains all three declarations.  Clone only
    an owner-qualified same-family peer so Rust keeps the separate channel
    semantics without duplicating the DDS payload itself.
    """

    if not source_parameters or not isinstance(value, Sequence) or isinstance(
        value,
        (str, bytes, bytearray, memoryview),
    ):
        return value
    inputs = list(value)
    present = {
        identity[:2]
        for item in inputs
        if (identity := _rust_rgb_texture_parameter_identity(item)) is not None
    }
    changed = False
    for parameter in source_parameters:
        identity = _rust_rgb_texture_parameter_identity(parameter)
        if identity is None or identity[:2] in present:
            continue
        family, channel, texture_path = identity
        template = next(
            (
                item
                for item in inputs
                if is_dataclass(item)
                and not isinstance(item, type)
                and _rust_input_is_owner_qualified_sidecar(item)
                and (
                    item_identity := _rust_rgb_texture_parameter_identity(item)
                )
                is not None
                and item_identity[0] == family
                and _rust_input_matches_declared_texture(item, texture_path)
            ),
            None,
        )
        if template is None:
            continue
        inputs.append(
            replace(
                template,
                parameter_name=str(
                    getattr(parameter, "parameter_name", "") or ""
                ).strip(),
                source_texture_path=str(
                    getattr(parameter, "texture_path", "") or ""
                ).strip(),
                texture_name=PurePosixPath(texture_path).name,
                layer_channel=channel,
                material_parameters=source_parameters,
            )
        )
        present.add((family, channel))
        changed = True
    return tuple(inputs) if changed else value


def _snapshot_rust_preview_model(preview_model: object | None) -> object | None:
    """Capture only bounded material metadata, never preview geometry or images."""

    if preview_model is None:
        return None
    source_values = getattr(preview_model, "submeshes", ()) or getattr(
        preview_model,
        "meshes",
        (),
    ) or ()
    try:
        source_count = len(source_values)
    except TypeError as exc:
        raise RustMeshAuthoringError(
            "Resolved Archive Browser material context has an unbounded material source."
        ) from exc
    if source_count > _RUST_PREVIEW_MATERIAL_SOURCE_LIMIT:
        raise RustMeshAuthoringError(
            "Resolved Archive Browser material context has too many material sources."
        )
    sources = tuple(source_values)
    if len(sources) != source_count:
        raise RustMeshAuthoringError(
            "Resolved Archive Browser material context changed while it was captured."
        )
    attribute_names = tuple(
        dict.fromkeys(
            _RUST_PREVIEW_MATERIAL_IDENTITY_ATTRS + _DOTNET_PREVIEW_MATERIAL_ATTRS
        )
    )
    budget = [_RUST_PREVIEW_MATERIAL_VALUE_ITEMS]
    snapshots: list[_RustPreviewMaterialSourceSnapshot] = []
    try:
        for source in sources:
            source_parameters = tuple(
                getattr(source, "preview_material_parameters", ()) or ()
            )
            values: dict[str, object] = {}
            for name in attribute_names:
                if not hasattr(source, name):
                    continue
                value = getattr(source, name)
                if name == "preview_material_texture_inputs":
                    value = _preserve_rust_same_path_rgb_texture_inputs(
                        value,
                        source_parameters,
                    )
                    value = _deduplicate_rust_texture_input_parameters(
                        value,
                        source_parameters,
                    )
                _validate_bounded_rust_material_value(value, budget)
                values[name] = copy.deepcopy(value)
            snapshots.append(
                _RustPreviewMaterialSourceSnapshot(MappingProxyType(values))
            )
    except Exception as exc:
        if isinstance(exc, RustMeshAuthoringError):
            raise
        raise RustMeshAuthoringError(
            "Resolved Archive Browser material context could not be captured safely."
        ) from exc
    model_path = str(getattr(preview_model, "path", "") or "").strip()
    if len(model_path) > 32_768:
        raise RustMeshAuthoringError(
            "Resolved Archive Browser material context exceeds the safe snapshot limit."
        )
    return _RustPreviewMaterialModelSnapshot(
        path=model_path,
        submeshes=tuple(snapshots),
    )


def _rust_texture_identity_variants(value: object) -> tuple[str, ...]:
    """Return bounded DDS basename variants used by the archive preview family.

    PAC slots are not fully uniform: a wrapper may retain an owner segment such
    as ``_00_`` that the DDS omits, while a material name can omit the same
    segment even though its DDS keeps it.  The Archive Browser resolves those
    identities semantically.  Rust keeps that resolution read-only and captures
    only the exact candidate entries it may need before its worker starts.
    """

    text = str(value or "").replace("\\", "/").strip().casefold()
    if not text:
        return ()
    name = Path(text).name
    stem = name[:-4] if name.endswith(".dds") else name
    if not stem:
        return ()
    variants: list[str] = []

    def remember(candidate: str) -> None:
        normalized = str(candidate or "").strip().casefold()
        if normalized and normalized not in variants:
            variants.append(normalized)

    remember(stem)
    discriminator = _TEXTURE_SLOT_DISCRIMINATOR_RE.fullmatch(stem)
    if discriminator is not None:
        remember(discriminator.group("base"))
    for candidate in tuple(variants):
        match = _TEXTURE_IDENTITY_RE.fullmatch(candidate)
        if match is None:
            continue
        prefix = match.group("prefix")
        identity = match.group("identity")
        suffix = match.group("suffix")
        prefix_parts = prefix.rsplit("_", 1)
        if len(prefix_parts) == 2 and re.fullmatch(r"[0-9]{2}", prefix_parts[1]):
            remember(f"{prefix_parts[0]}_{identity}{suffix}")
        else:
            remember(f"{prefix}_00_{identity}{suffix}")
    return tuple(f"{candidate}.dds" for candidate in variants[:12])


def _rust_texture_identity_candidates(
    texture_name: object,
    material_name: object,
) -> tuple[str, ...]:
    """Order exact texture identity first, then material and family fallbacks."""

    texture_text = str(texture_name or "").strip()
    material_text = str(material_name or "").strip()
    identities: list[str] = []

    def remember_many(value: object) -> None:
        for candidate in _rust_texture_identity_variants(value):
            if candidate not in identities:
                identities.append(candidate)

    remember_many(texture_text)
    remember_many(material_text)
    texture_name_only = Path(texture_text.replace("\\", "/")).name.casefold()
    material_name_only = Path(material_text.replace("\\", "/")).name.casefold()
    texture_family = _TEXTURE_FAMILY_RE.match(texture_name_only)
    material_family = _TEXTURE_FAMILY_RE.match(material_name_only)
    if texture_family is not None and material_family is not None:
        blended = (
            material_family.group("family")
            + texture_name_only[texture_family.end() :]
        )
        remember_many(blended)
    return tuple(identities[:32])


def _rust_texture_candidate_basenames(
    identity_pairs: Sequence[tuple[str, str]],
    *,
    exact_basenames: Sequence[str] = (),
    suppress_material_guesses: bool | None = None,
) -> tuple[str, ...]:
    basenames: list[str] = []
    seen: set[str] = set()

    def remember(candidate: object) -> bool:
        normalized = PurePosixPath(
            str(candidate or "").replace("\\", "/")
        ).name.casefold()
        if not normalized or normalized in seen:
            return False
        seen.add(normalized)
        basenames.append(normalized)
        return len(basenames) == 512

    # Exact PAC XML texture inputs outrank family guesses.  When they are
    # available they are the complete authority for packed surface selectors:
    # never supplement them with a guessed ``*_m``/``*_sp`` binding.  Emissive
    # is never a family guess; it is valid only as an authored input or an
    # already-resolved direct channel.
    for candidate in exact_basenames:
        if remember(candidate):
            return tuple(basenames)
    suppress_material = (
        bool(basenames)
        if suppress_material_guesses is None
        else bool(suppress_material_guesses)
    )
    for texture_name, material_name in identity_pairs:
        for base_name in _rust_texture_identity_candidates(
            texture_name,
            material_name,
        ):
            stem = base_name[:-4]
            candidates = [
                base_name,
                f"{stem}_n.dds",
            ]
            if not suppress_material:
                # ``*_sp`` is the packed surface response.  ``*_m`` is a
                # selector/layer mask and must never be guessed as material.
                candidates.append(f"{stem}_sp.dds")
            for candidate in candidates:
                if remember(candidate):
                    return tuple(basenames)
    return tuple(basenames)


def _rust_exact_texture_basenames(*values: object) -> tuple[str, ...]:
    basenames: list[str] = []
    for value in values:
        text = str(value or "").replace("\\", "/").strip()
        if not text:
            continue
        name = PurePosixPath(text).name.casefold()
        suffix = PurePosixPath(name).suffix
        if not suffix:
            name = f"{name}.dds"
        elif suffix != ".dds":
            continue
        if name and name not in basenames:
            basenames.append(name)
    return tuple(basenames)


def _rust_material_input_exact_basenames(value: object) -> tuple[str, ...]:
    return _rust_exact_texture_basenames(
        *(
            getattr(value, attribute, "")
            for attribute in (
                "texture_name",
                "source_texture_path",
                "source_dds_path",
                "preview_texture_path",
            )
        )
    )


def _rust_preview_material_input_basenames(
    preview_model: object | None,
) -> tuple[str, ...]:
    basenames: list[str] = []
    seen: set[str] = set()
    sources = getattr(preview_model, "submeshes", ()) or getattr(
        preview_model,
        "meshes",
        (),
    ) or ()
    for source in sources:
        for item in tuple(
            getattr(source, "preview_material_texture_inputs", ()) or ()
        ):
            for basename in _rust_material_input_exact_basenames(item):
                if basename in seen:
                    continue
                seen.add(basename)
                basenames.append(basename)
                if len(basenames) == 512:
                    return tuple(basenames)
    return tuple(basenames)


def _rust_preview_direct_texture_basenames(
    preview_model: object | None,
) -> tuple[str, ...]:
    basenames: list[str] = []
    seen: set[str] = set()
    sources = getattr(preview_model, "submeshes", ()) or getattr(
        preview_model,
        "meshes",
        (),
    ) or ()
    for source in sources:
        for _role, attributes in _TEXTURE_RESOURCE_SPECS:
            for attribute in attributes:
                if attribute == "texture":
                    continue
                for basename in _rust_exact_texture_basenames(
                    getattr(source, attribute, "")
                ):
                    if basename in seen:
                        continue
                    seen.add(basename)
                    basenames.append(basename)
                    if len(basenames) == 512:
                        return tuple(basenames)
    return tuple(basenames)


def _rust_controller_texture_identities(
    authoritative_controller: object,
    preview_model: object | None,
) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def remember(texture_name: object, material_name: object) -> bool:
        pair = (
            str(texture_name or "").strip(),
            str(material_name or "").strip(),
        )
        if any(pair) and pair not in seen:
            seen.add(pair)
            pairs.append(pair)
        return len(pairs) >= 256

    sources = getattr(preview_model, "submeshes", ()) or getattr(
        preview_model,
        "meshes",
        (),
    ) or ()
    for source in sources:
        if remember(
            getattr(source, "texture", "")
            or getattr(source, "texture_name", ""),
            getattr(source, "material", "")
            or getattr(source, "material_name", ""),
        ):
            return tuple(pairs)
    service = getattr(authoritative_controller, "mesh_service", None)
    session_id = str(
        getattr(authoritative_controller, "active_session_id", "") or ""
    )
    if isinstance(service, MeshService) and session_id:
        session = service._session(session_id)
        with session.export_lock:
            mesh = service._working_mesh_locked(session, clone=False)
            for level in _mesh_lods(mesh):
                for source in level:
                    if remember(
                        getattr(source, "texture", ""),
                        getattr(source, "material", ""),
                    ):
                        return tuple(pairs)
    return tuple(pairs)


def _snapshot_rust_texture_entries(
    candidate_basenames: Sequence[str],
    entries_by_basename: Mapping[str, Sequence[ArchiveEntry]] | None,
) -> tuple[ArchiveEntry, ...]:
    snapshots: list[ArchiveEntry] = []
    seen: set[object] = set()
    index = entries_by_basename or {}
    for basename in candidate_basenames:
        remaining_capacity = _RUST_TEXTURE_SNAPSHOT_LIMIT - len(snapshots)
        if remaining_capacity <= 0:
            return tuple(snapshots)
        bucket_values = index.get(str(basename).casefold(), ()) or ()
        try:
            if len(bucket_values) > remaining_capacity:
                continue
        except TypeError:
            # A caller-supplied unbounded iterable is not safe to scan on the
            # UI thread. Archive basename indexes are required to be sequences.
            continue
        bucket: list[ArchiveEntry] = []
        bucket_seen: set[object] = set()
        overflow = False
        for entry in bucket_values:
            if not isinstance(entry, ArchiveEntry) or entry.extension != ".dds":
                continue
            if entry.basename.casefold() != str(basename).casefold():
                continue
            identity = entry.identity
            if identity in seen or identity in bucket_seen:
                continue
            bucket_seen.add(identity)
            bucket.append(entry)
            if len(bucket) > remaining_capacity:
                overflow = True
                break
        if overflow:
            # Never turn an ambiguous overlay collision into an apparently
            # unique DDS candidate by truncating a basename bucket midway.
            # Omitting the whole bucket makes this bounded snapshot fail closed.
            continue
        snapshots.extend(copy.deepcopy(entry) for entry in bucket)
        seen.update(bucket_seen)
        if len(snapshots) == _RUST_TEXTURE_SNAPSHOT_LIMIT:
            return tuple(snapshots)
    return tuple(snapshots)


def concise_rust_texture_unavailable_reason(value: object) -> str:
    """Convert resolver diagnostics into one honest compact viewport reason."""

    text = " ".join(str(value or "").split())
    lowered = text.casefold()
    if not text:
        return ""
    if (
        "no direct visible dds match" in lowered
        or "no resolved texture bindings" in lowered
        or "contains no texture bindings" in lowered
        or "returned no resolved texture" in lowered
    ):
        return "No matching archive DDS textures were resolved for this mesh."
    if "outside the leased package" in lowered:
        return "Resolved texture references were outside the leased package."
    if "texture package is unavailable" in lowered:
        return "The resolved Archive Browser texture package is unavailable."
    if len(text) > 220:
        return text[:217].rstrip() + "..."
    return text


_PREVIEW_CORE_LAYER_RESOURCE_ROLES = ("diffuse", "normal", "material", "height", "mask", "detail_mask")
#: Untextured parts named in a status line; the rest are counted.
_UNTEXTURED_PART_NAME_LIMIT = 8


def rust_texture_coverage(
    parts: Sequence[object],
    textures: Sequence[object],
    material_graph: Mapping[str, object] | None,
    lod_index: int = 0,
) -> dict[str, object]:
    """Which parts of one LOD the editor draws with textures, by either route.

    A part is textured by a DDS payload that names it, or by a Preview Core
    material whose layers carry a copied resource: the helper draws those
    layers (``preview_core_material_graph``) without any DDS payload, which is
    how set pieces and Browse's native materials reach the editor.
    """

    part_count = len(tuple(parts))
    by_payload: set[int] = set()
    for row in tuple(textures or ()):
        indices = row.get("material_indices_by_lod", ()) if isinstance(row, Mapping) else ()
        level = tuple(indices or ())
        if 0 <= lod_index < len(level):
            by_payload.update(int(index) for index in tuple(level[lod_index] or ()))
    by_graph: set[int] = set()
    graph = material_graph if isinstance(material_graph, Mapping) else {}
    for material in tuple(graph.get("materials", ()) or ()):
        if not isinstance(material, Mapping) or int(material.get("lod_index", 0) or 0) != lod_index:
            continue
        if any(
            isinstance(layer, Mapping) and isinstance(layer.get(role), Mapping)
            for layer in tuple(material.get("layers", ()) or ())
            for role in _PREVIEW_CORE_LAYER_RESOURCE_ROLES
        ):
            by_graph.add(int(material.get("material_index", -1)))
    owned = set(range(part_count))
    textured = (by_payload | by_graph) & owned
    untextured = [
        {"index": index, "name": str(getattr(part, "name", "") or "")}
        for index, part in enumerate(tuple(parts))
        if index not in textured
    ]
    return {
        "part_count": part_count,
        "textured_part_count": len(textured),
        "dds_part_count": len(by_payload & owned),
        "material_graph_part_count": len(by_graph & owned),
        "untextured_parts": untextured,
    }


def _session_texture_coverage(mesh: object, textures: Sequence[object],
                              material_graph: Mapping[str, object] | None) -> dict[str, object]:
    """rust_texture_coverage for the LOD the editor opens on."""

    lods = _mesh_lods(mesh)
    lod_index = int(getattr(mesh, "active_lod_index", 0) or 0)
    lod_index = lod_index if 0 <= lod_index < len(lods) else 0
    return rust_texture_coverage(lods[lod_index], textures, material_graph, lod_index)


def untextured_part_names(coverage: Mapping[str, object] | None) -> str:
    """The untextured parts' names for a status line, or "" when every part is textured."""

    rows = tuple((coverage or {}).get("untextured_parts", ()) or ())
    names = [str(row.get("name", "") or f"#{row.get('index', '?')}") for row in rows[:_UNTEXTURED_PART_NAME_LIMIT]]
    if len(rows) > _UNTEXTURED_PART_NAME_LIMIT:
        names.append("...")
    return ", ".join(names)


def prime_rust_mesh_preview_context(
    authoritative_controller: object,
    preview_model: object | None,
    *,
    material_package_path: Path | str | None = None,
    unavailable_reason: str = "",
    target_entry: ArchiveEntry | None = None,
    entries_by_basename: Mapping[str, Sequence[ArchiveEntry]] | None = None,
    physics_profile_context: PbdProfileContext | None = None,
    archive_source: object | None = None,
) -> int:
    """Attach Archive Browser material evidence for the isolated shadow clone."""

    if authoritative_controller is None:
        raise RustMeshAuthoringError("CDMW has no controller for texture context")
    preview_model_snapshot = _snapshot_rust_preview_model(preview_model)
    physics_profiles = physics_profile_context
    if physics_profiles is not None:
        if (not isinstance(physics_profiles, PbdProfileContext)
                or not isinstance(target_entry, ArchiveEntry)
                or physics_profiles.source_identity != target_entry.identity):
            raise RustMeshAuthoringError(
                "Physics profile context belongs to a different archive entry."
            )
    binding_count = (
        count_dotnet_own_material_bindings(preview_model_snapshot)
        if preview_model_snapshot is not None
        else 0
    )
    reason = concise_rust_texture_unavailable_reason(unavailable_reason)
    if preview_model_snapshot is not None and binding_count <= 0 and not reason:
        reason = "Resolved Archive Browser material context contains no texture bindings."
    identity_pairs = _rust_controller_texture_identities(
        authoritative_controller,
        preview_model_snapshot,
    )
    exact_material_inputs = _rust_preview_material_input_basenames(
        preview_model_snapshot
    )
    exact_basenames = tuple(
        dict.fromkeys(
            exact_material_inputs
            + _rust_preview_direct_texture_basenames(preview_model_snapshot)
        )
    )
    texture_entries = _snapshot_rust_texture_entries(
        _rust_texture_candidate_basenames(
            identity_pairs,
            exact_basenames=exact_basenames,
            suppress_material_guesses=bool(exact_material_inputs),
        ),
        entries_by_basename,
    )
    setattr(
        authoritative_controller,
        _RUST_PREVIEW_MATERIAL_CONTEXT_ATTR,
        _RustMeshPreviewMaterialContext(
            preview_model=preview_model_snapshot,
            material_package_path=str(material_package_path or "").strip(),
            unavailable_reason=reason,
            target_entry=copy.deepcopy(target_entry)
            if isinstance(target_entry, ArchiveEntry)
            else None,
            texture_entries=texture_entries,
            physics_profile_context=physics_profiles,
            archive_source=archive_source,
        ),
    )
    return binding_count


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def _editable_package_mesh_path(path: Path) -> Path:
    if path.is_dir():
        from cdmw.services.mesh_export_support import editable_package_mesh_in_folder
        # The unedited export must not win over the file Blender saved beside it.
        candidate = editable_package_mesh_in_folder(path)
        if candidate is not None:
            return candidate
        raise RustMeshValidationError(
            "The selected editable package does not contain a GLB, FBX, or OBJ mesh."
        )
    if not path.is_file():
        raise RustMeshValidationError("The selected editable package does not exist.")
    return path


def _editable_package_sidecar_path(mesh_path: Path) -> Path | None:
    # A mesh returned in another format still has the companion of its export.
    from cdmw.modding.mesh_obj_importer import roundtrip_companion_path

    try:
        return roundtrip_companion_path(mesh_path)
    except ValueError as exc:
        raise RustMeshValidationError(str(exc)) from exc


def _is_reparse_point(path: Path) -> bool:
    attributes = int(getattr(filesystem_path(path).lstat(), "st_file_attributes", 0) or 0)
    return bool(attributes & int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0) or 0))


def _require_owned_path(path: Path, root: Path) -> None:
    io_path = filesystem_path(path)
    if io_path.is_symlink() or _is_reparse_point(io_path):
        raise RustMeshProtocolError(
            f"Mesh session contains a link or reparse point: {path.name}"
        )
    resolved = resolve_logical_path(path, strict=True)
    owned_root = logical_path(root)
    if resolved != owned_root and owned_root not in resolved.parents:
        raise RustMeshProtocolError("Mesh session entry escaped its owned directory")


def _validate_owned_profile_tree(root: Path) -> tuple[int, int]:
    owned_root = resolve_logical_path(root, strict=True)
    _require_owned_path(owned_root, owned_root)
    stack: list[tuple[Path, int]] = [(owned_root, 0)]
    entry_count = 0
    total_bytes = 0
    while stack:
        directory, depth = stack.pop()
        for item in filesystem_path(directory).iterdir():
            entry_count += 1
            _require_owned_path(item, owned_root)
            if item.is_dir():
                if depth >= _PROFILE_MAX_DEPTH:
                    raise RustMeshProtocolError(
                        "Mesh morph profiles exceed the directory-depth limit"
                    )
                stack.append((item, depth + 1))
                continue
            if not item.is_file() or item.suffix != ".json":
                raise RustMeshProtocolError(
                    "Mesh morph profiles contain an unexpected entry"
                )
            length = item.stat().st_size
            total_bytes += length
            if length > PROFILE_MAX_FILE_BYTES or total_bytes > PROFILE_MAX_TOTAL_BYTES:
                raise RustMeshProtocolError("Mesh morph profiles exceed the size the Mesh Editor accepts")
    if entry_count > PROFILE_MAX_ENTRIES:
        raise RustMeshProtocolError("Mesh morph profiles contain too many entries")
    return entry_count, total_bytes


def _profile_files_fingerprint(files: Sequence[tuple[str, ProfileFileData]]) -> str:
    return _mesh_morph_profile_state_fingerprint(True, files)


def _capture_owned_profile_tree(
    root: Path | None,
) -> tuple[bool, tuple[tuple[str, ProfileFileData], ...], str]:
    """Use the same streamed, owned capture for history, shadow copies and CAS."""
    if root is None:
        return False, (), hashlib.sha256(b"missing").hexdigest().upper()
    try:
        if root.is_dir():
            _validate_owned_profile_tree(root)
        return _mesh_morph_profile_directory_state(root)
    except RuntimeError as exc:
        raise RustMeshProtocolError(str(exc)) from exc


def _write_owned_profile_tree(
    destination: Path,
    files: Sequence[tuple[str, ProfileFileData]],
) -> None:
    destination.mkdir()
    for relative, data in files:
        parts = tuple(Path(relative).parts)
        if not parts or any(part in {"", ".", ".."} for part in parts):
            raise RustMeshProtocolError(
                "Mesh morph profile snapshot contains an unsafe path"
            )
        target = destination.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as stream:
            write_profile_file(stream, data)


def _validate_owned_generated_tree(root: Path, session_root: Path) -> tuple[int, int]:
    stack: list[tuple[Path, int]] = [(logical_path(root), 0)]
    entry_count = 0
    total_bytes = 0
    while stack:
        directory, depth = stack.pop()
        for item in filesystem_path(directory).iterdir():
            entry_count += 1
            if entry_count > _GENERATED_MAX_ENTRIES:
                raise RustMeshProtocolError(
                    "Mesh layer history contains too many generated entries"
                )
            _require_owned_path(item, session_root)
            if item.is_dir():
                if depth >= _GENERATED_MAX_DEPTH:
                    raise RustMeshProtocolError(
                        "Mesh layer history exceeds the directory-depth limit"
                    )
                stack.append((item, depth + 1))
                continue
            if not item.is_file():
                raise RustMeshProtocolError(
                    "Mesh layer history contains an unexpected entry"
                )
            length = item.stat().st_size
            if length > _GENERATED_MAX_FILE_BYTES:
                raise RustMeshProtocolError(
                    "Mesh layer history file exceeds the 64 MiB limit"
                )
            total_bytes += length
            if total_bytes > _GENERATED_MAX_TOTAL_BYTES:
                raise RustMeshProtocolError(
                    "Mesh layer history exceeds the 512 MiB session limit"
                )
    return entry_count, total_bytes


def _session_root_identity(
    root: Path | str,
    expected: tuple[int, int] | None = None,
) -> tuple[int, int]:
    path = logical_path(os.path.abspath(os.fspath(logical_path(root))))
    io_path = filesystem_path(path)
    if not io_path.exists() or io_path.is_symlink() or _is_reparse_point(io_path):
        raise RustMeshProtocolError(
            "Mesh session root is missing, replaced, or redirected"
        )
    if not io_path.is_dir():
        raise RustMeshProtocolError("Mesh session root is not a directory")
    resolved = logical_path(io_path.resolve(strict=True))
    if resolved != path:
        raise RustMeshProtocolError("Mesh session root changed canonical location")
    root_stat = io_path.stat()
    identity = (int(root_stat.st_dev), int(root_stat.st_ino))
    if expected is not None and identity != tuple(expected):
        raise RustMeshProtocolError("Mesh session root was replaced")
    return identity


@contextmanager
def _pinned_session_root(
    root: Path,
    expected_identity: tuple[int, int],
):
    """Keep the allocated Windows directory from being renamed into a junction."""

    _session_root_identity(root, expected_identity)
    handle: int | None = None
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = (
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        )
        create_file.restype = wintypes.HANDLE
        handle = create_file(
            str(filesystem_path(root)),
            0,
            0x00000001 | 0x00000002,
            None,
            3,
            0x02000000,
            None,
        )
        if handle == wintypes.HANDLE(-1).value:
            raise RustMeshProtocolError(
                "Mesh session root could not be pinned for a safe operation"
            )
    try:
        _session_root_identity(root, expected_identity)
        yield
    finally:
        if handle is not None:
            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)


def _with_pinned_session_root(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with _pinned_session_root(self.root, self.root_identity):
            return method(self, *args, **kwargs)

    return wrapped


def _foreground_shadow_request(session):
    """The shadow session's autosave waits for this request (MeshService.foreground_request)."""

    service = getattr(session, "shadow_service", None)
    begin = getattr(service, "foreground_request", None)
    if not callable(begin):
        return nullcontext()
    return begin(str(getattr(session, "shadow_session_id", "") or ""))


def _with_protocol_lock(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._protocol_lock, _foreground_shadow_request(self):
            try:
                return method(self, *args, **kwargs)
            except BaseException:
                # An abandoned candidate must never become a later response's
                # prepared document. Published recovery files stay untouched.
                self.state_cache.discard_pending_document()
                raise

    return wrapped


def _manifest_file_names(value: object) -> set[str]:
    """Every session file a manifest names: the plain names under its ``path`` keys."""

    names: set[str] = set()
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, Mapping):
            for key, child in item.items():
                if key == "path" and isinstance(child, str) and child and "/" not in child and "\\" not in child:
                    names.add(child)
                elif isinstance(child, (Mapping, list, tuple)):
                    stack.append(child)
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return names


def _prune_unlisted_session_files(root: Path) -> list[str]:
    """Remove top-level session files the manifest does not name (P4 V3 crash recovery).

    Folders (slider profiles, effect textures) are the helper's to check and stay.
    Returns the removed names.
    """

    manifest_path = Path(root) / "manifest.json"
    listed = {"manifest.json"} | _manifest_file_names(json.loads(manifest_path.read_text(encoding="utf-8")))
    removed = []
    for entry in Path(root).iterdir():
        if entry.is_file() and not entry.is_symlink() and entry.name not in listed:
            entry.unlink()
            removed.append(entry.name)
    return sorted(removed)


def _cleanup_failed_session_root(
    root: Path,
    expected_identity: tuple[int, int],
) -> None:
    """Quarantine and remove exactly the directory allocated by create()."""

    if not os.path.lexists(root):
        return
    _session_root_identity(root, expected_identity)
    quarantine = root.parent / f".{root.name}.create-failed-{uuid4().hex}"
    status = quarantine_verified_directory(
        root,
        quarantine,
        expected_identity,
        allow_reparse_point=False,
    )
    if status == "missing":
        return
    if status != "quarantined":
        raise RustMeshProtocolError(
            "Refusing to clean a replaced Mesh session directory"
        )
    try:
        shutil.rmtree(quarantine)
    except Exception:
        if os.path.lexists(quarantine) and not os.path.lexists(root):
            os.replace(quarantine, root)
        raise


def _validate_owned_texture_edits_tree(root: Path, session_root: Path) -> int:
    """The live texture edits folder: plain files named as the editor writes them, and
    nothing else. Their bytes do not count toward the mesh session's limit (an edited 4K
    texture alone is 64 MiB); they have limits of their own."""

    entry_count = 0
    for item in filesystem_path(root).iterdir():
        entry_count += 1
        if entry_count > _LIVE_TEXTURE_EDITS_MAX_ENTRIES:
            raise RustMeshProtocolError("Live texture edits contain too many entries")
        _require_owned_path(item, session_root)
        if (
            item.is_symlink()
            or not item.is_file()
            or _LIVE_TEXTURE_EDIT_RE.fullmatch(item.name) is None
        ):
            raise RustMeshProtocolError(f"Unexpected live texture edit entry: {item.name}")
        if item.stat().st_size > _LIVE_TEXTURE_EDIT_MAX_FILE_BYTES:
            raise RustMeshProtocolError(f"Live texture edit is too large: {item.name}")
    return entry_count


def _validate_owned_view_captures(root: Path, session_root: Path) -> int:
    """The editor's view pictures: plain ``view-N.png`` files, and nothing else. Without this,
    the first command after a capture was refused and the editor closed (2026-11-24)."""

    entry_count = 0
    for item in filesystem_path(root).iterdir():
        entry_count += 1
        if entry_count > _VIEW_CAPTURES_MAX_ENTRIES:
            raise RustMeshProtocolError("View captures contain too many entries")
        _require_owned_path(item, session_root)
        if item.is_symlink() or not item.is_file() or _VIEW_CAPTURE_RE.fullmatch(item.name) is None:
            raise RustMeshProtocolError(f"Unexpected view capture entry: {item.name}")
        if item.stat().st_size > _VIEW_CAPTURE_MAX_FILE_BYTES:
            raise RustMeshProtocolError(f"View capture is too large: {item.name}")
    return entry_count


def _validate_owned_session_tree(
    root: Path,
    expected_root_identity: tuple[int, int] | None = None,
) -> tuple[int, int]:
    _session_root_identity(root, expected_root_identity)
    owned_root = resolve_logical_path(root, strict=True)
    allowed_files = {
        "manifest.json",
        "document.json",
        "document.bin",
        "channels.json",
        "shadow-mesh-layers.json",
        "hair-state.json",
        "jiggle-rig.json",
        "rig-pose.json",
        "host-control.json",
    }
    entry_count = 0
    total_bytes = 0
    for item in filesystem_path(owned_root).iterdir():
        entry_count += 1
        _require_owned_path(item, owned_root)
        name = item.name
        if item.is_file() and (
            name in allowed_files
            or _STATE_FILE_RE.fullmatch(name) is not None
            or _MATERIAL_STATE_FILE_RE.fullmatch(name) is not None
            or _CANDIDATE_FILE_RE.fullmatch(name) is not None
            or _TEXTURE_FILE_RE.fullmatch(name) is not None
            or _REFERENCE_FILE_RE.fullmatch(name) is not None
            or _PREVIEW_GEOMETRY_FILE_RE.fullmatch(name) is not None
            or _PREVIEW_IDENTITY_FILE_RE.fullmatch(name) is not None
        ):
            total_bytes += item.stat().st_size
            continue
        if item.is_dir() and name == "mesh_slider_profiles":
            child_entries, child_bytes = _validate_owned_profile_tree(item)
            entry_count += child_entries
            total_bytes += child_bytes
            continue
        if item.is_dir() and _LAYER_GENERATION_RE.fullmatch(name) is not None:
            child_entries, child_bytes = _validate_owned_generated_tree(item, owned_root)
            entry_count += child_entries
            total_bytes += child_bytes
            continue
        if item.is_dir() and not item.is_symlink() and name == _LIVE_TEXTURE_EDITS_DIR:
            # Live texture edits (B): without this, any reply carrying the document after a
            # texture edit was refused and the editor closed (B pass 4, 2026-11-16).
            entry_count += _validate_owned_texture_edits_tree(item, owned_root)
            continue
        if item.is_dir() and not item.is_symlink() and name == _VIEW_CAPTURES_DIR:
            entry_count += _validate_owned_view_captures(item, owned_root)
            continue
        if item.is_dir() and not item.is_symlink():
            # 3D PBR Paint's Apply files, kept layers and baked map cache: without this,
            # Finish and every command after the first painted stroke were refused.
            from cdmw.services.mesh_pbr_paint_edit import PbrPaintEditError, validate_session_entry

            try:
                pbr_entries = validate_session_entry(item)
            except PbrPaintEditError as exc:
                raise RustMeshProtocolError(str(exc)) from None
            if pbr_entries is not None:
                entry_count += pbr_entries
                continue
            from cdmw.services.mesh_tattoo_layout import TattooLayoutError, validate_session_entry as tattoo_entry

            try:
                tattoo_entries = tattoo_entry(item)
            except TattooLayoutError as exc:
                raise RustMeshProtocolError(str(exc)) from None
            if tattoo_entries is not None:
                entry_count += tattoo_entries
                continue
        raise RustMeshProtocolError(f"Unexpected Mesh session entry: {name}")
    if entry_count > _SESSION_MAX_ENTRIES:
        raise RustMeshProtocolError("Mesh session contains too many owned entries")
    if total_bytes > _SESSION_MAX_TOTAL_BYTES:
        raise RustMeshProtocolError("Mesh session exceeds the 768 MiB aggregate limit")
    _session_root_identity(root, expected_root_identity)
    return entry_count, total_bytes


def _discard_candidate_reference(
    root: Path,
    reference: object,
    *,
    expected_root_identity: tuple[int, int] | None = None,
) -> None:
    if not isinstance(reference, Mapping):
        return
    name = str(reference.get("path", "") or "")
    if _CANDIDATE_FILE_RE.fullmatch(name) is None:
        return
    candidate = root / name
    try:
        _session_root_identity(root, expected_root_identity)
        if (
            candidate.parent == root
            and candidate.is_file()
            and not candidate.is_symlink()
            and not _is_reparse_point(candidate)
        ):
            _require_owned_path(candidate, root)
            candidate.unlink()
    except (OSError, RustMeshProtocolError):
        pass


def _prune_state_payloads(
    root: Path,
    *,
    keep: Path | None = None,
    expected_root_identity: tuple[int, int] | None = None,
) -> None:
    _session_root_identity(root, expected_root_identity)
    for item in root.iterdir():
        if (
            item.is_file()
            and _STATE_FILE_RE.fullmatch(item.name) is not None
            and item != keep
        ):
            _require_owned_path(item, root)
            try:
                item.unlink()
            except OSError:
                # The newly published state document is already authoritative
                # for this response.  A locked obsolete document is cleanup
                # debt, not a reason to report the completed mutation as
                # failed.  Capacity projection retains every such document.
                pass


def _projected_state_payload_usage(
    root: Path,
    data_length: int,
    *,
    expected_root_identity: tuple[int, int] | None = None,
) -> tuple[int, int]:
    """Return owned entry/byte usage after adding a state payload.

    The old recovery document must remain available until the new document is
    fully serialized and atomically installed.  Obsolete documents can also
    remain locked after publication, so they stay in the projection until a
    later best-effort prune removes them.  Computing this conservative usage up
    front lets an oversized response fail without pruning recovery state or
    exceeding the stable session bounds.
    """

    entry_count, total_bytes = _validate_owned_session_tree(
        root,
        expected_root_identity,
    )
    return entry_count + 1, total_bytes + max(0, int(data_length))


def _canonical_json_bytes(payload: object) -> bytes:
    # The standard encoder already owns dict/list/tuple and scalar traversal in
    # C. Walking every vertex through _json_safe first doubled large-mesh
    # startup work; only convert the uncommon object types when requested by
    # the encoder.
    return json.dumps(
        payload,
        default=_json_safe,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _atomic_write_payload(
    root: Path,
    name: str,
    payload: object,
    *,
    data_type: str = "json",
    element_count: int | None = None,
    expected_root_identity: tuple[int, int] | None = None,
) -> dict[str, object]:
    binary = isinstance(payload, PreparedMeshDocument)
    valid_binary_name = (name == "document.bin" or _REFERENCE_FILE_RE.fullmatch(name) is not None
                         or (_STATE_FILE_RE.fullmatch(name) is not None and name.endswith(".bin")))
    if Path(name).name != name or (not valid_binary_name if binary else not name.lower().endswith(".json")):
        raise ValueError("Mesh payload name does not match its owned encoding")
    if binary and data_type not in {"json", BINARY_MESH_DOCUMENT_TYPE}:
        raise ValueError("Mesh binary payload type does not match its encoding")
    data = payload.data if binary else _canonical_json_bytes(payload)
    if len(data) > RUST_MESH_MAX_PAYLOAD_BYTES:
        raise RustMeshProtocolError("Mesh payload exceeds the 512 MiB session limit")
    entry_count, total_bytes = _projected_state_payload_usage(
        root,
        len(data),
        expected_root_identity=expected_root_identity,
    )
    if entry_count > _SESSION_MAX_ENTRIES:
        raise RustMeshProtocolError("Mesh session contains too many owned entries")
    if total_bytes > _SESSION_MAX_TOTAL_BYTES:
        raise RustMeshProtocolError("Mesh session exceeds the 768 MiB aggregate limit")
    destination = logical_path(root) / name
    temporary = logical_path(root) / f".{name}.{uuid4().hex}.tmp"
    io_temporary = filesystem_path(temporary)
    try:
        io_temporary.write_bytes(data)
        _session_root_identity(root, expected_root_identity)
        os.replace(io_temporary, filesystem_path(destination))
    finally:
        if io_temporary.exists() and not io_temporary.is_symlink():
            io_temporary.unlink()
    return {
        "path": name,
        "data_type": BINARY_MESH_DOCUMENT_TYPE if binary else str(data_type or "json"),
        "count": max(0, int(element_count if element_count is not None else 1)),
        "byte_length": len(data),
        "sha256": _sha256_bytes(data),
        "content_type": "application/octet-stream" if binary else "application/json",
    }


def _atomic_write_state_payload(
    root: Path,
    name: str,
    payload: object,
    *,
    element_count: int,
    expected_root_identity: tuple[int, int] | None = None,
) -> dict[str, object]:
    if _STATE_FILE_RE.fullmatch(name) is None:
        raise ValueError("Mesh state payload name is invalid")
    binary = isinstance(payload, PreparedMeshDocument)
    if name.endswith(".bin") != binary:
        raise ValueError("Mesh state payload name does not match its encoding")
    data = payload.data if binary else _canonical_json_bytes(payload)
    if len(data) > RUST_MESH_MAX_PAYLOAD_BYTES:
        raise RustMeshProtocolError("Mesh payload exceeds the 512 MiB session limit")
    entry_count, total_bytes = _projected_state_payload_usage(
        root,
        len(data),
        expected_root_identity=expected_root_identity,
    )
    if entry_count > _SESSION_MAX_ENTRIES:
        raise RustMeshProtocolError("Mesh session contains too many owned entries")
    if total_bytes > _SESSION_MAX_TOTAL_BYTES:
        raise RustMeshProtocolError("Mesh session exceeds the 768 MiB aggregate limit")

    destination = root / name
    temporary = root / f".{name}.{uuid4().hex}.tmp"
    try:
        temporary.write_bytes(data)
        _session_root_identity(root, expected_root_identity)
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    _prune_state_payloads(
        root,
        keep=destination,
        expected_root_identity=expected_root_identity,
    )
    return {
        "path": name,
        "data_type": BINARY_MESH_DOCUMENT_TYPE if binary else "mesh_document_json",
        "count": max(0, int(element_count)),
        "byte_length": len(data),
        "sha256": _sha256_bytes(data),
        "content_type": "application/octet-stream" if binary else "application/json",
    }


def read_owned_payload_reference(
    root: Path | str,
    reference: Mapping[str, object],
    *,
    candidate_only: bool = False,
    expected_root_identity: tuple[int, int] | None = None,
) -> dict[str, object]:
    root_path = Path(root)
    pinned_identity = _session_root_identity(root_path, expected_root_identity)
    owned_root = root_path.resolve(strict=True)
    resolved_root_stat = owned_root.stat()
    resolved_root_identity = (
        int(resolved_root_stat.st_dev),
        int(resolved_root_stat.st_ino),
    )
    if resolved_root_identity != pinned_identity:
        raise RustMeshProtocolError("Mesh session root changed while opening a payload")
    relative_text = str(reference.get("path", "") or "").strip()
    relative = Path(relative_text)
    data_type = str(reference.get("data_type", "") or "").strip()
    binary = data_type == BINARY_MESH_DOCUMENT_TYPE
    valid_binary_name = relative_text == "document.bin" or (
        _STATE_FILE_RE.fullmatch(relative_text) is not None and relative_text.endswith(".bin"))
    if (
        not relative_text
        or relative.is_absolute()
        or len(relative.parts) != 1
        or relative.name != relative_text
        or (not valid_binary_name if binary else relative.suffix.lower() != ".json")
    ):
        raise RustMeshProtocolError(
            "Mesh payload path must be one owned filename matching its encoding" if binary
            else "Mesh payload path must be one owned JSON filename")
    if candidate_only and _CANDIDATE_FILE_RE.fullmatch(relative.name) is None:
        raise RustMeshProtocolError("Mesh candidate filename is not session-owned")
    candidate = (owned_root / relative).resolve(strict=True)
    if candidate.parent != owned_root or not candidate.is_file():
        raise RustMeshProtocolError("Mesh payload escaped its owned session directory")
    _require_owned_path(candidate, owned_root)
    candidate_stat = candidate.stat()
    try:
        declared_size = int(reference.get("byte_length", -1))
    except (TypeError, ValueError, OverflowError) as exc:
        raise RustMeshProtocolError("Mesh payload byte length is invalid") from exc
    if declared_size < 0 or declared_size != candidate_stat.st_size:
        raise RustMeshProtocolError("Mesh payload byte length does not match")
    if candidate_stat.st_size > RUST_MESH_MAX_PAYLOAD_BYTES:
        raise RustMeshProtocolError("Mesh payload exceeds the 512 MiB session limit")
    content_type = str(reference.get("content_type", "") or "").strip().lower()
    try:
        declared_count = int(reference.get("count", -1))
    except (TypeError, ValueError, OverflowError) as exc:
        raise RustMeshProtocolError("Mesh payload element count is invalid") from exc
    if not data_type or declared_count < 0:
        raise RustMeshProtocolError("Mesh payload type or element count is missing")
    expected_content_type = "application/octet-stream" if binary else "application/json"
    if content_type != expected_content_type:
        raise RustMeshProtocolError(f"Mesh payload content type must be {expected_content_type}")
    if candidate_only and data_type != "mesh_candidate_json":
        raise RustMeshProtocolError("Mesh candidate data type does not match")
    with candidate.open("rb") as stream:
        opened_stat = os.fstat(stream.fileno())
        if (
            int(opened_stat.st_dev) != int(candidate_stat.st_dev)
            or int(opened_stat.st_ino) != int(candidate_stat.st_ino)
            or int(opened_stat.st_size) != declared_size
        ):
            raise RustMeshProtocolError("Mesh payload changed before it could be read")
        data = stream.read(declared_size + 1)
        final_stat = os.fstat(stream.fileno())
    if len(data) != declared_size or int(final_stat.st_size) != declared_size:
        raise RustMeshProtocolError("Mesh payload changed while it was being read")
    _session_root_identity(root_path, expected_root_identity)
    current_stat = candidate.stat()
    if (
        int(current_stat.st_dev) != int(candidate_stat.st_dev)
        or int(current_stat.st_ino) != int(candidate_stat.st_ino)
        or int(current_stat.st_size) != declared_size
    ):
        raise RustMeshProtocolError("Mesh payload was replaced while it was being read")
    declared_hash = str(reference.get("sha256", "") or "").strip().upper()
    if len(declared_hash) != 64 or declared_hash != _sha256_bytes(data):
        raise RustMeshProtocolError("Mesh payload SHA-256 does not match")
    if binary:
        try:
            return decode_mesh_document(data, expected_count=declared_count, max_payload_bytes=RUST_MESH_MAX_PAYLOAD_BYTES)
        except BinaryMeshDocumentError as exc:
            raise RustMeshProtocolError(str(exc)) from exc
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RustMeshProtocolError("Mesh payload is not valid UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise RustMeshProtocolError("Mesh payload root must be an object")
    if candidate_only:
        raw_submeshes = payload.get("submeshes")
        if not isinstance(raw_submeshes, list) or declared_count != len(raw_submeshes):
            raise RustMeshProtocolError("Mesh candidate element count does not match")
    return payload


def _morph_target_indices(
    args: Mapping[str, object], key: str = "garment_submesh_indices",
) -> tuple[int, ...]:
    """Keep selected-target commands from silently broadening malformed scopes."""
    raw = args.get(key, ())
    if not isinstance(raw, (list, tuple)):
        raise RustMeshValidationError(f"{key} must be a list of Part indices.")
    if any(type(index) is not int or index < 0 for index in raw):
        raise RustMeshValidationError(f"{key} must contain non-negative integer Part indices.")
    if len(set(raw)) != len(raw):
        raise RustMeshValidationError(f"{key} cannot contain duplicate Part indices.")
    return tuple(raw)


#: A Finish reply lists at most this many findings; its counts cover every one.
_FINISH_REPLY_FINDINGS = 64


def _finish_validation_payload(report: MeshExportValidationReport) -> dict[str, object]:
    """The accepted report for the editor's reply, whose size no mesh can grow.

    Validation lists one finding per element: a fur mesh whose cards are doubled
    has thousands. The editor reads only the outcome, and CDMW keeps the typed
    report whole on ``accepted_export_validation``.
    """

    issues = tuple(report.issues)
    counts = Counter((issue.severity, issue.code) for issue in issues)
    payload = _json_safe(replace(report, issues=issues[:_FINISH_REPLY_FINDINGS]))
    payload["issue_count"] = len(issues)
    payload["issue_counts"] = [
        {"severity": severity, "code": code, "count": count} for (severity, code), count in counts.items()
    ]
    return payload


def _json_safe(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return _json_safe(value.value)
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        # Sparse shape, correction, and selection arrays stay in the host.
        # The UI needs only metadata and counts, even for large authored profiles.
        payload = {
            item.name: _json_safe(getattr(value, item.name))
            for item in fields(value)
            if not (isinstance(value, MeshMorphDefinition) and item.name in {
                "vertices", "authored_fields", "garment_corrections",
            })
            and not (isinstance(value, MeshRefitGarmentSettings) and item.name == "vertex_mask")
            and not (isinstance(value, MeshRefitDriverRegion) and item.name == "vertex_indices")
            # Geometry and selection arrive through the acknowledged state and
            # hashed mesh document, not these duplicate native service arrays.
            and not (isinstance(value, MeshEditResult) and item.name in {
                "changed_vertices_by_submesh", "native_selection_groups",
                "native_preview_vertex_update_groups", "native_preview_triangle_groups", "session_view",
            })
        }
        if isinstance(value, MeshMorphDefinition):
            payload["authored_vertex_count"] = sum(len(item.vertex_indices) for item in value.authored_fields)
            payload["correction_vertex_count"] = sum(len(item.vertex_indices) for item in value.garment_corrections)
            payload["garment_correction_submesh_indices"] = sorted({item.submesh_index for item in value.garment_corrections})
        elif isinstance(value, MeshRefitGarmentSettings):
            payload["has_vertex_mask"] = value.vertex_mask is not None
        elif isinstance(value, MeshRefitDriverRegion):
            payload["vertex_count"] = len(value.vertex_indices)
        return payload
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return [_json_safe(item) for item in sorted(value, key=repr)]
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, memoryview)):
        return [_json_safe(item) for item in value]
    return str(value)


def _mesh_lods(mesh: ParsedMesh) -> tuple[tuple[object, ...], ...]:
    lod_levels = tuple(tuple(level or ()) for level in tuple(mesh.lod_levels or ()))
    if lod_levels:
        return lod_levels
    return (tuple(mesh.submeshes or ()),)


def _mesh_format(mesh: ParsedMesh) -> str:
    value = str(mesh.format or "").strip().lower()
    if value not in {"pac", "pam", "pamlod"}:
        raise RustMeshValidationError(
            f"Edit Mesh requires PAC, PAM, or PAMLOD input; received {value or 'unknown'}."
        )
    return value


def _source_hash(mesh: ParsedMesh) -> str:
    explicit = str(
        getattr(mesh, "_cdmw_mesh_asset_source_hash", "")
        or getattr(mesh, "_cdmw_sidecar_source_asset_hash", "")
        or ""
    ).strip()
    if explicit:
        return explicit.upper()
    original_data = bytes(getattr(mesh, "_cdmw_original_data", b"") or b"")
    return _sha256_bytes(original_data) if original_data else ""


def _submesh_indices(submesh: object) -> list[int]:
    return [int(index) for face in tuple(getattr(submesh, "faces", ()) or ()) for index in face]


def _mesh_document_arrays(
    mesh: ParsedMesh,
    *,
    allow_preview_formats: bool = False,
) -> dict[str, object]:
    lod_payloads: list[dict[str, object]] = []
    for lod_index, submeshes in enumerate(_mesh_lods(mesh)):
        encoded_submeshes: list[dict[str, object]] = []
        for submesh_index, submesh in enumerate(submeshes):
            positions = getattr(submesh, "vertices", ()) or ()
            normals = getattr(submesh, "normals", ()) or ()
            uvs = getattr(submesh, "uvs", ()) or ()
            indices = _submesh_indices(submesh)
            encoded_submeshes.append(
                {
                    "name": str(getattr(submesh, "name", "") or f"Part {submesh_index + 1}"),
                    "material": str(getattr(submesh, "material", "") or ""),
                    "positions": positions,
                    "normals": normals,
                    "uvs": uvs,
                    "indices": indices,
                    # In the managed session this is the current local vertex index.
                    # Original-relative provenance remains authoritative in CDMW.
                    "source_vertex_indices": range(len(positions)),
                    "shader_masks": (getattr(submesh, "shader_masks", ())
                                     if len(getattr(submesh, "shader_masks", ())) == len(positions) else []),
                    "source_range": {"offset": 0, "length": 0},
                    "vertex_stride": int(getattr(submesh, "source_vertex_stride", 0) or 0),
                    "layout": str(getattr(submesh, "source_skin_weight_layout", "") or "cdmw_session"),
                }
            )
        lod_payloads.append({"level": lod_index, "submeshes": encoded_submeshes})
    if allow_preview_formats:
        source_format = str(mesh.format or "").strip().lower()
        mesh_format = (
            source_format
            if source_format in {"pac", "pam", "pamlod"}
            else "preview"
        )
    else:
        mesh_format = _mesh_format(mesh)
    return {
        "format": mesh_format,
        "source_sha256": _source_hash(mesh),
        "parser": RUST_MESH_AUTHORING_PACKAGE,
        "lod_count_reported": len(lod_payloads),
        "lods": lod_payloads,
        "warnings": [],
        "structural_fingerprint": "",
    }


def _mesh_document_payload(mesh: ParsedMesh, *, allow_preview_formats: bool = False) -> dict[str, object]:
    """Retain the legacy JSON document contract for preview and older readers."""
    document = _mesh_document_arrays(mesh, allow_preview_formats=allow_preview_formats)
    fingerprint = hashlib.sha256()
    for lod in document["lods"]:
        for part in lod["submeshes"]:
            for name in ("positions", "normals", "uvs"):
                part[name] = [list(map(float, row)) for row in part[name]]
            part["source_vertex_indices"] = list(part["source_vertex_indices"])
            part["shader_masks"] = list(part["shader_masks"])
            fingerprint.update(_canonical_json_bytes((part["positions"], part["indices"])))
    document["structural_fingerprint"] = fingerprint.hexdigest().upper()
    return document


def _channel_retained_summary(values: object) -> dict[str, object]:
    try:
        count = len(values) if values is not None else 0  # type: ignore[arg-type]
    except TypeError:
        count = 0
    return {"retained_in_host": True, "count": int(count)}


def _topology_provenance_summary(provenance: object) -> dict[str, object] | None:
    if provenance is None:
        return None
    version = str(
        getattr(provenance, "version", "")
        or (provenance.get("version", "") if isinstance(provenance, Mapping) else "")
        or ""
    )
    return {"retained_in_host": True, "version": version}


def _mesh_channel_payload(mesh: ParsedMesh, *, geometry_path: str = "document.json") -> dict[str, object]:
    """Encode compact per-submesh channel provenance without duplicating per-vertex arrays.

    The Rust renderer loads positions, normals, UV0, and triangle indices from
    ``document.bin`` and validates ``channels.json`` as a lightweight manifest
    envelope while CDMW's authoritative/shadow ``MeshService`` retains all
    exact per-vertex channels (tangents, UV1, skinning, source maps, and
    topology provenance) in memory. Summarizing those host-retained channels by
    count avoids serializing and re-parsing tens of megabytes of unused JSON on
    every session open.
    """

    lods: list[dict[str, object]] = []
    for lod_index, submeshes in enumerate(_mesh_lods(mesh)):
        items: list[dict[str, object]] = []
        for submesh_index, submesh in enumerate(submeshes):
            uv1 = getattr(submesh, "uv1", None)
            if uv1 is None:
                uv1 = getattr(submesh, "uvs1", None)
            if uv1 is None:
                uv1 = getattr(submesh, "secondary_uvs", None)
            items.append(
                {
                    "submesh_index": submesh_index,
                    "name": str(getattr(submesh, "name", "") or ""),
                    "material": str(getattr(submesh, "material", "") or ""),
                    "texture": str(getattr(submesh, "texture", "") or ""),
                    "document_submesh": {
                        "lod_index": lod_index,
                        "submesh_index": submesh_index,
                    },
                    "tangents": _channel_retained_summary(getattr(submesh, "tangents", None)),
                    "uv1": _channel_retained_summary(uv1),
                    "bone_indices": _channel_retained_summary(getattr(submesh, "bone_indices", None)),
                    "bone_weights": _channel_retained_summary(getattr(submesh, "bone_weights", None)),
                    "source_vertex_map": _channel_retained_summary(getattr(submesh, "source_vertex_map", None)),
                    "source_vertex_offsets": _channel_retained_summary(getattr(submesh, "source_vertex_offsets", None)),
                    "source_index_offset": int(
                        -1
                        if getattr(submesh, "source_index_offset", None) is None
                        else getattr(submesh, "source_index_offset")
                    ),
                    "source_index_count": int(getattr(submesh, "source_index_count", 0) or 0),
                    "source_face_map": _channel_retained_summary(getattr(submesh, "source_face_map", None)),
                    "source_vertex_map_authority": str(
                        getattr(submesh, "source_vertex_map_authority", "") or ""
                    ),
                    "topology_provenance": _topology_provenance_summary(
                        getattr(submesh, "topology_provenance", None)
                    ),
                }
            )
        lods.append({"lod_index": lod_index, "submeshes": items})
    return {
        "schema": RUST_MESH_AUTHORING_PACKAGE,
        "geometry_source": {
            "path": geometry_path,
            "channels": ["positions", "normals", "uv0", "indices"],
        },
        "lods": lods,
    }


def _resolved_dds_path(value: object, *, declared_dds: bool = False) -> Path | None:
    text = str(value or "").strip()
    if not text:
        return None
    candidate = Path(text).expanduser()
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_file():
        return None
    size = resolved.stat().st_size
    if size <= 0 or size > _TEXTURE_MAX_FILE_BYTES:
        raise RustMeshProtocolError(
            f"Mesh texture payload is outside the 512 MiB file limit: {resolved.name}"
        )
    try:
        with resolved.open("rb") as stream:
            signature = stream.read(4)
    except OSError as exc:
        raise RustMeshProtocolError(
            f"Mesh could not read resolved texture {resolved.name}: {exc}"
        ) from exc
    if signature != b"DDS ":
        if declared_dds or resolved.suffix.casefold() == ".dds":
            raise RustMeshProtocolError(
                f"Mesh resolved texture is not a DDS payload: {resolved.name}"
            )
        return None
    return resolved


def _rust_material_package_root(
    material_package_path: object,
) -> tuple[Path | None, str]:
    text = str(material_package_path or "").strip()
    if not text:
        return None, ""
    try:
        candidate = Path(text).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None, "Resolved Archive Browser texture package is unavailable."
    if candidate.is_file() and candidate.name.casefold() == "manifest.json":
        candidate = candidate.parent
    if not candidate.is_dir():
        return None, "Resolved Archive Browser texture package is unavailable."
    return candidate, ""


def _rust_material_package_presentation_overrides(
    mesh: ParsedMesh,
    package_root: Path,
    *,
    stop_event: threading.Event | None,
) -> dict[tuple[int, int], dict[str, object]]:
    """Retain the exact per-owner presentation already proven by CDMW.

    ``net_materials.json`` is the compatibility material manifest emitted by
    the shared Archive Preview Core contract. The editable mesh copy can lose
    its decoded PAC category, so
    read only the bounded presentation fields from the leased package and
    require an exact part index/name match before forwarding them to Rust.
    Texture paths and arbitrary parameters are deliberately excluded here.
    """

    materials_path = package_root / "net_materials.json"
    try:
        _require_owned_path(materials_path, package_root)
        payload_bytes = read_file_bytes_cancellable(
            materials_path,
            stop_event=stop_event,
            max_bytes=_RUST_PREVIEW_PACKAGE_MANIFEST_MAX_BYTES,
        )
        payload = json.loads(payload_bytes)
    except RunCancelled as exc:
        raise RustMeshCancellationError(
            "Mesh texture preparation was cancelled"
        ) from exc
    except (OSError, UnicodeError, ValueError, TypeError):
        return {}
    if not isinstance(payload, Mapping):
        return {}
    rows = payload.get("submeshes", ())
    if not isinstance(rows, Sequence) or isinstance(
        rows,
        (str, bytes, bytearray),
    ):
        return {}

    lods = _mesh_lods(mesh)
    try:
        lod_index = max(
            0,
            min(
                len(lods) - 1,
                int(
                    getattr(
                        mesh,
                        "active_lod_index",
                        getattr(mesh, "displayed_lod_index", 0),
                    )
                    or 0
                ),
            ),
        )
    except (TypeError, ValueError, OverflowError):
        lod_index = 0
    submeshes = lods[lod_index]
    if len(rows) != len(submeshes) or len(rows) > _RUST_MATERIAL_PRESENTATION_LIMIT:
        return {}

    result: dict[tuple[int, int], dict[str, object]] = {}
    seen: set[int] = set()
    for fallback_index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            return {}
        try:
            submesh_index = int(row.get("submesh_index", fallback_index))
        except (TypeError, ValueError, OverflowError):
            return {}
        if (
            submesh_index < 0
            or submesh_index >= len(submeshes)
            or submesh_index in seen
        ):
            return {}
        expected_material = str(
            getattr(submeshes[submesh_index], "material", "") or ""
        ).strip()
        actual_material = str(
            row.get("material", row.get("material_name", "")) or ""
        ).strip()
        if expected_material.casefold() != actual_material.casefold():
            return {}
        seen.add(submesh_index)

        category = str(
            row.get("material_category", MATERIAL_CATEGORY_UNCLASSIFIED)
            or MATERIAL_CATEGORY_UNCLASSIFIED
        ).strip().casefold()
        if not is_known_material_category(category):
            category = MATERIAL_CATEGORY_UNCLASSIFIED
        try:
            confidence = float(row.get("material_category_confidence", 0.35))
        except (TypeError, ValueError, OverflowError):
            confidence = 0.35
        if not math.isfinite(confidence):
            confidence = 0.35
        shader_family = str(row.get("shader_family", "generic") or "generic").strip()
        if not shader_family or len(shader_family) > 64:
            shader_family = "generic"
        normal_y_policy = str(
            row.get("normal_y_policy", "preserve") or "preserve"
        ).strip().casefold()
        if normal_y_policy not in {"preserve", "invert_green_for_directx"}:
            normal_y_policy = "preserve"
        alpha_mode = str(row.get("alpha_mode", "opaque") or "opaque").strip().casefold()
        if alpha_mode not in {"opaque", "cutout", "blend"}:
            alpha_mode = "opaque"
        try:
            alpha_cutoff = float(row.get("alpha_cutoff", 0.5))
        except (TypeError, ValueError, OverflowError):
            alpha_cutoff = 0.5
        if not math.isfinite(alpha_cutoff):
            alpha_cutoff = 0.5
        result[(lod_index, submesh_index)] = {
            "material_category": category,
            "material_category_confidence": max(0.0, min(1.0, confidence)),
            "shader_family": shader_family,
            "normal_y_policy": normal_y_policy,
            "alpha_mode": alpha_mode,
            "alpha_cutoff": max(0.0, min(1.0, alpha_cutoff)),
            "double_sided": bool(row.get("double_sided", False)),
        }
    return result if seen == set(range(len(submeshes))) else {}


def _rust_material_package_external_texture_roots(
    package_root: Path,
) -> tuple[Path, ...]:
    """Return only the DDS caches governed by this preview package lease.

    Archive Browser's durable package is stored below ``preview/models`` while
    its native, directly uploadable DDS files live below the sibling
    ``preview/native/dds`` cache and its prepared archive DDS files live in the
    sibling ``cache/index`` store.  Similarly, Mesh Editor sessions below
    ``cache/mesh_editor_sessions`` may consume manifest-declared DDS files from
    ``cache/index``.  The package-cache lease keeps manifest-referenced DDS
    files alive during pruning, so Rust may copy those exact manifest members
    into its own session.  Unrelated absolute paths are never admitted merely
    because they appear on a preview-model object.
    """

    root = package_root.resolve()
    candidates: list[Path] = []
    for ancestor in (root, *root.parents):
        name = ancestor.name.casefold()
        if name == "models":
            candidates.append(ancestor.parent / "native" / "dds")
            if (
                ancestor.parent.name.casefold() == "preview"
                and ancestor.parent.parent.name.casefold() == "cache"
            ):
                candidates.append(ancestor.parent.parent / "index")
            break
        if name == "native_preview_core":
            candidates.append(ancestor / "dds")
            if ancestor.parent.name.casefold() == "cache":
                candidates.append(ancestor.parent / "index")
            elif (
                ancestor.parent.name.casefold() == "preview"
                and ancestor.parent.parent.name.casefold() == "cache"
            ):
                candidates.append(ancestor.parent.parent / "index")
            break
        if name == "mesh_editor_sessions" and ancestor.parent.name.casefold() == "cache":
            candidates.append(ancestor.parent / "index")
            break
    resolved: list[Path] = []
    for candidate in candidates:
        try:
            path = candidate.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        if path.is_dir() and path not in resolved:
            resolved.append(path)
    return tuple(resolved)


def _rust_material_package_declared_texture_paths(
    package_root: Path | None,
    *,
    stop_event: threading.Event | None = None,
    extra_texture_roots: Sequence[Path] = (),
) -> frozenset[str]:
    """Snapshot exact readable DDS paths declared by one leased manifest.

    This runs on the Rust preparation worker.  The UI only hands over the
    already-leased package path and never reads package or texture files.
    """

    if package_root is None:
        return frozenset()
    manifest_path = package_root / "manifest.json"
    try:
        manifest_stat = manifest_path.stat()
    except OSError:
        return frozenset()
    if (
        not manifest_path.is_file()
        or manifest_stat.st_size <= 0
        or manifest_stat.st_size > _RUST_PREVIEW_PACKAGE_MANIFEST_MAX_BYTES
    ):
        return frozenset()
    if stop_event is not None and stop_event.is_set():
        raise RustMeshCancellationError("Mesh texture preparation was cancelled")
    try:
        with manifest_path.open("rb") as stream:
            manifest_bytes = stream.read(
                _RUST_PREVIEW_PACKAGE_MANIFEST_MAX_BYTES + 1
            )
    except (OSError, UnicodeError, ValueError):
        return frozenset()
    if len(manifest_bytes) > _RUST_PREVIEW_PACKAGE_MANIFEST_MAX_BYTES:
        return frozenset()
    try:
        payload = json.loads(manifest_bytes)
    except (UnicodeError, ValueError):
        return frozenset()
    if stop_event is not None and stop_event.is_set():
        raise RustMeshCancellationError("Mesh texture preparation was cancelled")
    if not isinstance(payload, Mapping):
        return frozenset()
    batches = payload.get("batches")
    if not isinstance(batches, Sequence) or isinstance(
        batches,
        (str, bytes, bytearray),
    ):
        return frozenset()
    if len(batches) > _RUST_PREVIEW_PACKAGE_BATCH_LIMIT:
        return frozenset()

    package_root = package_root.resolve()
    external_roots = _rust_material_package_external_texture_roots(package_root)
    for extra in extra_texture_roots:
        # A caller-owned DDS cache the same native job wrote, such as an item
        # set's; only files this manifest declares are admitted from it.
        try:
            extra_root = Path(extra).resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        if extra_root.is_dir() and extra_root not in external_roots:
            external_roots = (*external_roots, extra_root)
    paths: set[str] = set()
    descriptor_count = 0

    def contained(path: Path) -> bool:
        for root in (package_root, *external_roots):
            try:
                path.relative_to(root)
                return True
            except ValueError:
                continue
        return False

    def remember(descriptor: object) -> bool:
        nonlocal descriptor_count
        if not isinstance(descriptor, Mapping):
            return True
        descriptor_count += 1
        if descriptor_count > _RUST_PREVIEW_PACKAGE_TEXTURE_LIMIT:
            return False
        if descriptor.get("available") is False or descriptor.get(
            "direct_upload_candidate"
        ) is False:
            return True
        text = str(
            descriptor.get("source_path", "")
            or descriptor.get("source_dds_path", "")
            or descriptor.get("source_texture_path", "")
            or ""
        ).strip()
        if not text or len(text) > 32_768:
            return True
        try:
            source = Path(text).expanduser()
            resolved = (
                source if source.is_absolute() else package_root / source
            ).resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            return True
        if not resolved.is_file() or not contained(resolved):
            return True
        try:
            with resolved.open("rb") as stream:
                if stream.read(4) != b"DDS ":
                    return True
        except OSError:
            return True
        paths.add(os.path.normcase(str(resolved)))
        return True

    for batch in batches:
        if stop_event is not None and stop_event.is_set():
            raise RustMeshCancellationError(
                "Mesh texture preparation was cancelled"
            )
        if not isinstance(batch, Mapping):
            continue
        dds_textures = batch.get("dds_textures")
        if not isinstance(dds_textures, Mapping):
            continue
        for key, descriptor in dds_textures.items():
            if key == "material_inputs" and isinstance(
                descriptor,
                Sequence,
            ) and not isinstance(descriptor, (str, bytes, bytearray)):
                for material_input in descriptor:
                    if not remember(material_input):
                        return frozenset()
            elif not remember(descriptor):
                return frozenset()
    return frozenset(paths)


def _rust_material_package_owned_texture_aliases(
    package_root: Path | None,
    *,
    stop_event: threading.Event | None = None,
) -> Mapping[str, str]:
    """Map package-declared source identities onto owned DDS copies.

    Full .NET preview packages keep the original absolute cache path only as
    provenance in ``net_materials.json``.  Rust must not copy that external
    path directly: it resolves the provenance key to the package-owned
    ``resources[].path`` member, verifies its content fingerprint, and copies
    that bounded file into the isolated authoring session instead.
    """

    if package_root is None:
        return MappingProxyType({})
    materials_path = package_root / "net_materials.json"
    try:
        _require_owned_path(materials_path, package_root)
        payload_bytes = read_file_bytes_cancellable(
            materials_path,
            stop_event=stop_event,
            max_bytes=_RUST_PREVIEW_PACKAGE_MANIFEST_MAX_BYTES,
        )
        payload = json.loads(payload_bytes)
    except RunCancelled as exc:
        raise RustMeshCancellationError(
            "Mesh texture preparation was cancelled"
        ) from exc
    except (OSError, UnicodeError, ValueError, TypeError):
        return MappingProxyType({})
    if not isinstance(payload, Mapping):
        return MappingProxyType({})
    resources = payload.get("resources", ())
    if not isinstance(resources, Sequence) or isinstance(
        resources,
        (str, bytes, bytearray),
    ) or len(resources) > _RUST_PREVIEW_PACKAGE_TEXTURE_LIMIT:
        return MappingProxyType({})

    root = package_root.resolve()
    aliases: dict[str, str] = {}
    alias_fingerprints: dict[str, str] = {}
    conflicts: set[str] = set()
    for resource in resources:
        if stop_event is not None and stop_event.is_set():
            raise RustMeshCancellationError(
                "Mesh texture preparation was cancelled"
            )
        if not isinstance(resource, Mapping):
            continue
        relative_text = str(resource.get("path", "") or "").strip()
        source_text = str(resource.get("source_reference", "") or "").strip()
        fingerprint = str(resource.get("fingerprint", "") or "").strip()
        if (
            not relative_text
            or not source_text
            or len(relative_text) > 32_768
            or len(source_text) > 32_768
            or "\\" in relative_text
            or ":" in relative_text
            or not re.fullmatch(r"[0-9a-fA-F]{64}", fingerprint)
        ):
            continue
        relative = PurePosixPath(relative_text)
        if relative.is_absolute() or any(
            part in {"", ".", ".."} for part in relative.parts
        ):
            continue
        try:
            owned = root.joinpath(*relative.parts).resolve(strict=True)
            owned.relative_to(root)
            source = Path(source_text).expanduser()
            if not source.is_absolute():
                continue
            source_key = os.path.normcase(os.path.abspath(os.fspath(source)))
            stat_result = owned.stat()
        except (OSError, RuntimeError, ValueError):
            continue
        if (
            not owned.is_file()
            or stat_result.st_size <= 0
            or stat_result.st_size > _TEXTURE_MAX_FILE_BYTES
        ):
            continue
        known_sha256 = verified_preview_file_digest(stat_result)
        if known_sha256 is not None:
            # Verified earlier in this process and unchanged since.
            actual_sha256 = known_sha256
        else:
            digest = hashlib.sha256()
            verified_at_ns = time.time_ns()
            try:
                with owned.open("rb") as stream:
                    if stream.read(4) != b"DDS ":
                        continue
                    digest.update(b"DDS ")
                    while chunk := stream.read(1024 * 1024):
                        if stop_event is not None and stop_event.is_set():
                            raise RustMeshCancellationError(
                                "Mesh texture preparation was cancelled"
                            )
                        digest.update(chunk)
            except RustMeshCancellationError:
                raise
            except OSError:
                continue
            actual_sha256 = digest.hexdigest().upper()
            remember_verified_preview_file(stat_result, actual_sha256, verified_at_ns, path=owned)
        if actual_sha256.casefold() != fingerprint.casefold():
            continue
        owned_text = str(owned)
        previous = aliases.get(source_key)
        if previous is not None and os.path.normcase(previous) != os.path.normcase(
            owned_text
        ):
            if alias_fingerprints.get(source_key, "").casefold() == fingerprint.casefold():
                # The package may publish the same owned bytes under multiple
                # channel-specific resource names.  Either copy is exact.
                continue
            conflicts.add(source_key)
            aliases.pop(source_key, None)
            alias_fingerprints.pop(source_key, None)
            continue
        if source_key not in conflicts:
            aliases[source_key] = owned_text
            alias_fingerprints[source_key] = fingerprint
    return MappingProxyType(aliases)


def _package_resolved_texture_path(
    value: object,
    package_root: Path | None,
    *,
    require_package_root: bool = False,
    declared_texture_paths: frozenset[str] = frozenset(),
    owned_texture_aliases: Mapping[str, str] = MappingProxyType({}),
) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        source = Path(text).expanduser()
        if package_root is None:
            if require_package_root or not source.is_absolute():
                return ""
            resolved = source.resolve(strict=True)
        else:
            if source.is_absolute():
                alias = owned_texture_aliases.get(
                    os.path.normcase(os.path.abspath(os.fspath(source)))
                )
                if alias:
                    owned = Path(alias).resolve(strict=True)
                    owned.relative_to(package_root)
                    return str(owned) if owned.is_file() else ""
            resolved = (
                source if source.is_absolute() else package_root / source
            ).resolve(strict=True)
            try:
                resolved.relative_to(package_root)
            except ValueError:
                if os.path.normcase(str(resolved)) not in declared_texture_paths:
                    return ""
    except (OSError, RuntimeError, ValueError):
        return ""
    return str(resolved) if resolved.is_file() else ""


def _is_archive_texture_identity(value: object, field_name: str, text: str) -> bool:
    """Whether ``text`` is the texture's game archive path, not a file reference.

    A native batch binding keeps the archive path (``character/texture/x.dds``) in
    ``source_texture_path`` and the file it draws in ``source_dds_path`` or
    ``preview_texture_path``. The rebase cannot find that archive path inside the
    leased package, but nothing is missing: only the file fields are checked.
    """

    if field_name != "source_texture_path" or not text:
        return False
    if _native_archive_texture_path(text) != text.replace("\\", "/"):
        return False
    return any(
        str(getattr(value, name, "") or "").strip()
        for name in ("source_dds_path", "preview_texture_path")
    )


def _rebase_rust_material_input_paths(
    value: object,
    package_root: Path | None,
    *,
    require_package_root: bool,
    declared_texture_paths: frozenset[str],
    owned_texture_aliases: Mapping[str, str],
    counts_as_rejected: Callable[[str], bool] = lambda _current: True,
) -> tuple[object, int, int]:
    updates: dict[str, str] = {}
    rejected_count = 0
    for field_name in (
        "source_dds_path",
        "source_texture_path",
        "preview_texture_path",
    ):
        current = str(getattr(value, field_name, "") or "").strip()
        rebased = _package_resolved_texture_path(
            current,
            package_root,
            require_package_root=require_package_root,
            declared_texture_paths=declared_texture_paths,
            owned_texture_aliases=owned_texture_aliases,
        )
        if current and rebased != current:
            updates[field_name] = rebased
            rejected_count += int(
                not rebased
                and not _is_archive_texture_identity(value, field_name, current)
                and counts_as_rejected(current)
            )
    if not updates:
        return value, 0, rejected_count
    if is_dataclass(value):
        field_names = set(getattr(value, "__dataclass_fields__", {}))
        applicable = {key: item for key, item in updates.items() if key in field_names}
        if applicable:
            return replace(value, **applicable), len(applicable), rejected_count
        return value, 0, rejected_count
    try:
        copied = copy.deepcopy(value)
        for key, item in updates.items():
            setattr(copied, key, item)
        return copied, len(updates), rejected_count
    except (AttributeError, TypeError, RuntimeError):
        return value, 0, rejected_count


def _rebase_rust_preview_texture_paths(
    mesh: ParsedMesh,
    material_package_path: object,
    *,
    stop_event: threading.Event | None = None,
    extra_texture_roots: Sequence[Path] = (),
    tolerate_external_files: bool = False,
) -> tuple[int, str]:
    """Keep only texture paths the leased package owns or declares; blank the rest.

    The reason names texture references that were missing or outside the lease.
    With ``tolerate_external_files`` a reference to a file that exists outside the
    lease is still blanked but not reported: a part bound to a Preview Core
    material draws through that graph, which carries its own textures, as the
    single-file open has always done with the archive worker's prepared files.
    """
    require_package_root = bool(str(material_package_path or "").strip())

    def counts_as_rejected(current: str) -> bool:
        if not tolerate_external_files:
            return True
        try:
            source = Path(current).expanduser()
            return not (source.is_absolute() and source.is_file())
        except (OSError, RuntimeError, ValueError):
            return True

    package_root, unavailable_reason = _rust_material_package_root(
        material_package_path
    )
    declared_texture_paths = _rust_material_package_declared_texture_paths(
        package_root,
        stop_event=stop_event,
        extra_texture_roots=extra_texture_roots,
    )
    owned_texture_aliases = _rust_material_package_owned_texture_aliases(
        package_root,
        stop_event=stop_event,
    )
    path_attributes = tuple(
        dict.fromkeys(
            attribute
            for _role, attributes in _TEXTURE_RESOURCE_SPECS
            for attribute in attributes
            if attribute != "texture"
        )
    )
    rebased_count = 0
    rejected_count = 0
    for submeshes in _mesh_lods(mesh):
        for submesh in submeshes:
            for attribute in path_attributes:
                current = str(getattr(submesh, attribute, "") or "").strip()
                rebased = _package_resolved_texture_path(
                    current,
                    package_root,
                    require_package_root=require_package_root,
                    declared_texture_paths=declared_texture_paths,
                    owned_texture_aliases=owned_texture_aliases,
                )
                if current and rebased != current:
                    if not rebased:
                        companion = _RUST_TEXTURE_PATH_NAME_COMPANIONS.get(attribute)
                        if companion and not str(
                            getattr(submesh, companion, "") or ""
                        ).strip():
                            basenames = _rust_exact_texture_basenames(current)
                            if basenames:
                                setattr(submesh, companion, basenames[0])
                    setattr(submesh, attribute, rebased)
                    rebased_count += 1
                    rejected_count += int(not rebased and counts_as_rejected(current))
            inputs = tuple(
                getattr(submesh, "preview_material_texture_inputs", ()) or ()
            )
            if not inputs:
                continue
            updated_inputs: list[object] = []
            changed = False
            for item in inputs:
                updated, count, rejected = _rebase_rust_material_input_paths(
                    item,
                    package_root,
                    require_package_root=require_package_root,
                    declared_texture_paths=declared_texture_paths,
                    owned_texture_aliases=owned_texture_aliases,
                    counts_as_rejected=counts_as_rejected,
                )
                updated_inputs.append(updated)
                rebased_count += count
                rejected_count += rejected
                changed = changed or count > 0
            if changed:
                setattr(
                    submesh,
                    "preview_material_texture_inputs",
                    tuple(updated_inputs),
                )
    if unavailable_reason:
        return rebased_count, unavailable_reason
    if rejected_count:
        return (
            rebased_count,
            "Resolved Archive Browser texture references were missing or outside the leased package.",
        )
    return rebased_count, ""


def _first_resolved_dds_path(source: object, attributes: Sequence[str]) -> Path | None:
    for attribute in attributes:
        path = _resolved_dds_path(
            getattr(source, attribute, ""),
            declared_dds="dds_path" in attribute,
        )
        if path is not None:
            return path
    return None


_RUST_ARCHIVE_TEXTURE_ROLE_CANDIDATES: tuple[
    tuple[str, tuple[str, ...], tuple[str, ...]], ...
] = (
    (
        "base_color",
        ("",),
        ("preview_texture_dds_path", "preview_texture_path"),
    ),
    (
        "normal",
        ("_n",),
        ("preview_normal_texture_dds_path", "preview_normal_texture_path"),
    ),
    (
        "material",
        ("_sp",),
        ("preview_material_texture_dds_path", "preview_material_texture_path"),
    ),
    (
        "height",
        (),
        ("preview_height_texture_dds_path", "preview_height_texture_path"),
    ),
    (
        "emissive",
        (),
        ("preview_emissive_texture_dds_path", "preview_emissive_texture_path"),
    ),
)


def _rust_texture_entry_basename_index(
    context: _RustMeshPreviewMaterialContext | None,
) -> dict[str, tuple[ArchiveEntry, ...]]:
    result: dict[str, list[ArchiveEntry]] = {}
    for entry in tuple(getattr(context, "texture_entries", ()) or ()):
        if not isinstance(entry, ArchiveEntry) or entry.extension != ".dds":
            continue
        key = Path(str(entry.path or "").replace("\\", "/")).name.casefold()
        if key:
            result.setdefault(key, []).append(entry)
    return {key: tuple(values) for key, values in result.items()}


def _rust_role_texture_candidates(
    texture_name: object,
    material_name: object,
    suffixes: Sequence[str],
) -> tuple[str, ...]:
    candidates: list[str] = []
    for base_name in _rust_texture_identity_candidates(texture_name, material_name):
        stem = base_name[:-4]
        for suffix in suffixes:
            candidate = f"{stem}{suffix}.dds"
            if candidate not in candidates:
                candidates.append(candidate)
    return tuple(candidates[:96])


def _rust_exact_texture_path_hints(
    candidate: str,
    *values: object,
) -> tuple[str, ...]:
    """Return only caller-supplied virtual paths that exactly name candidate."""

    expected_name = PurePosixPath(candidate.replace("\\", "/")).name.casefold()
    paths: list[str] = []
    for value in values:
        text = str(value or "").replace("\\", "/").strip().strip("/")
        if "/" not in text:
            continue
        if re.match(r"^[a-zA-Z]:/", text) or str(value or "").strip().startswith(
            ("/", "\\")
        ):
            # Local cache paths are not virtual archive ownership evidence.
            continue
        path = PurePosixPath(text.casefold())
        if path.suffix != ".dds":
            path = path.with_suffix(".dds")
        normalized = path.as_posix()
        if path.name == expected_name and normalized not in paths:
            paths.append(normalized)
    return tuple(paths)


def _unambiguous_rust_texture_entries(
    candidate: str,
    entries: Sequence[ArchiveEntry],
    *,
    target_entry: ArchiveEntry | None,
    exact_path_hints: Sequence[str] = (),
) -> tuple[ArchiveEntry, ...]:
    """Fail closed on overlay collisions unless one owner is uniquely proven."""

    unique = {
        entry.identity: entry
        for entry in entries
        if isinstance(entry, ArchiveEntry)
        and entry.extension == ".dds"
        and entry.basename.casefold()
        == PurePosixPath(candidate.replace("\\", "/")).name.casefold()
    }
    candidates = tuple(unique.values())
    if not candidates:
        return ()
    path_hints = {
        PurePosixPath(
            str(value or "").replace("\\", "/").strip().strip("/")
        )
        .as_posix()
        .casefold()
        for value in exact_path_hints
        if str(value or "").strip()
    }
    target_pamt = (
        target_entry.identity.source_pamt
        if isinstance(target_entry, ArchiveEntry)
        else ""
    )
    # Supplied ownership evidence is a constraint even when basename lookup
    # happened to yield only one entry.  Otherwise a lone wrong-path overlay
    # (or wrong PAMT owner) would be accepted merely because its collision was
    # not present in the bounded snapshot.
    proven = {entry.identity for entry in candidates}
    has_proof = False
    if path_hints:
        has_proof = True
        proven.intersection_update(
            entry.identity
            for entry in candidates
            if entry.identity.normalized_path in path_hints
        )
    if target_pamt:
        has_proof = True
        proven.intersection_update(
            entry.identity
            for entry in candidates
            if entry.identity.source_pamt == target_pamt
        )
    if not proven or (len(unique) > 1 and not has_proof):
        return ()
    if len(proven) != 1:
        return ()
    identity = next(iter(proven))
    return (unique[identity],)


def _resolve_proven_rust_texture_entry(
    entry: ArchiveEntry,
    *,
    stop_event: threading.Event | None,
) -> Path | None:
    """Extract one already-proven ArchiveEntry without a local-name lookup."""

    try:
        source_path, _note = ensure_archive_preview_source(
            entry,
            stop_event=stop_event,
        )
    except TypeError:
        # Preserve compatibility with test doubles and older archive readers
        # that predate cancellation, while retaining the exact entry identity.
        source_path, _note = ensure_archive_preview_source(entry)
    return _resolved_dds_path(source_path, declared_dds=True)


def _resolve_material_input_archive_fallbacks(inputs, submesh, entries_by_basename, target_entry, stop_event, resolved_count):
    if inputs:
        updated_inputs: list[object] = []
        inputs_changed = False
        for item in inputs:
            updated_item = item
            if _material_input_dds_path(item) is None:
                identity_values = tuple(
                    getattr(item, attribute, "")
                    for attribute in (
                        "texture_name",
                        "source_texture_path",
                        "source_dds_path",
                        "preview_texture_path",
                    )
                )
                for candidate in _rust_material_input_exact_basenames(item):
                    if stop_event is not None and stop_event.is_set():
                        raise RustMeshCancellationError(
                            "Mesh texture preparation was cancelled"
                        )
                    matching_entries = _unambiguous_rust_texture_entries(
                        candidate,
                        entries_by_basename.get(candidate.casefold(), ()),
                        target_entry=target_entry
                        if isinstance(target_entry, ArchiveEntry)
                        else None,
                        exact_path_hints=_rust_exact_texture_path_hints(
                            candidate,
                            *identity_values,
                        ),
                    )
                    if not matching_entries:
                        continue
                    try:
                        resolved = _resolve_proven_rust_texture_entry(
                            matching_entries[0],
                            stop_event=stop_event,
                        )
                    except Exception:
                        if stop_event is not None and stop_event.is_set():
                            raise RustMeshCancellationError(
                                "Mesh texture preparation was cancelled"
                            )
                        continue
                    if resolved is None:
                        continue
                    field_names = set(
                        getattr(item, "__dataclass_fields__", {})
                    )
                    if (
                        is_dataclass(item)
                        and not isinstance(item, type)
                        and "source_dds_path" in field_names
                    ):
                        updated_item = replace(
                            item,
                            source_dds_path=str(resolved),
                        )
                    else:
                        try:
                            updated_item = copy.deepcopy(item)
                            setattr(
                                updated_item,
                                "source_dds_path",
                                str(resolved),
                            )
                        except (AttributeError, TypeError, RuntimeError):
                            updated_item = item
                    if updated_item is not item:
                        inputs_changed = True
                        resolved_count += 1
                    break
            updated_inputs.append(updated_item)
        if inputs_changed:
            setattr(
                submesh,
                "preview_material_texture_inputs",
                tuple(updated_inputs),
            )
    return resolved_count


def _resolve_rust_archive_texture_fallbacks(
    mesh: ParsedMesh,
    context: _RustMeshPreviewMaterialContext | None,
    *,
    stop_event: threading.Event | None,
) -> int:
    """Resolve only captured archive entries into the isolated shadow mesh.

    This is the package-miss branch used when Archive Browser has geometry and
    material identities but its cached renderer package contains no DDS files.
    The UI captures a bounded immutable entry set before the worker starts; the
    worker performs archive I/O, validates DDS payloads, and the normal manifest
    writer immediately copies them into the owned session directory.
    """

    entries_by_basename = _rust_texture_entry_basename_index(context)
    if not entries_by_basename:
        return 0
    target_entry = getattr(context, "target_entry", None)
    resolved_count = 0
    for level in _mesh_lods(mesh):
        for submesh in level:
            inputs = tuple(
                getattr(submesh, "preview_material_texture_inputs", ()) or ()
            )
            resolved_count = _resolve_material_input_archive_fallbacks(inputs, submesh, entries_by_basename, target_entry, stop_event, resolved_count)
            texture_name = getattr(submesh, "texture", "")
            material_name = getattr(submesh, "material", "")
            has_exact_material_inputs = any(
                _rust_material_input_exact_basenames(item) for item in inputs
            )
            for role, suffixes, attributes in _RUST_ARCHIVE_TEXTURE_ROLE_CANDIDATES:
                if role == "material" and has_exact_material_inputs:
                    continue
                if _first_resolved_dds_path(submesh, attributes) is not None:
                    continue
                direct_values = tuple(
                    getattr(submesh, attribute, "") for attribute in attributes
                ) + tuple(
                    getattr(submesh, attribute, "")
                    for attribute in _RUST_ARCHIVE_TEXTURE_ROLE_NAME_ATTRIBUTES.get(
                        role,
                        (),
                    )
                )
                direct_candidates = _rust_exact_texture_basenames(*direct_values)
                family_candidates = _rust_role_texture_candidates(
                    texture_name,
                    material_name,
                    suffixes,
                )
                candidates = tuple(
                    dict.fromkeys(direct_candidates + family_candidates)
                )
                for candidate in candidates:
                    if stop_event is not None and stop_event.is_set():
                        raise RustMeshCancellationError(
                            "Mesh texture preparation was cancelled"
                        )
                    matching_entries = _unambiguous_rust_texture_entries(
                        candidate,
                        entries_by_basename.get(candidate.casefold(), ()),
                        target_entry=target_entry
                        if isinstance(target_entry, ArchiveEntry)
                        else None,
                        exact_path_hints=_rust_exact_texture_path_hints(
                            candidate,
                            *direct_values,
                            texture_name,
                            material_name,
                        ),
                    )
                    if not matching_entries:
                        continue
                    try:
                        resolved = _resolve_proven_rust_texture_entry(
                            matching_entries[0],
                            stop_event=stop_event,
                        )
                    except Exception:
                        if stop_event is not None and stop_event.is_set():
                            raise RustMeshCancellationError(
                                "Mesh texture preparation was cancelled"
                            )
                        continue
                    if resolved is None:
                        continue
                    for attribute in attributes:
                        setattr(submesh, attribute, str(resolved))
                    resolved_count += 1
                    break
    return resolved_count


def _material_input_texture_role(value: object) -> str:
    tokens = " ".join(
        str(getattr(value, name, "") or "")
        for name in ("semantic_type", "semantic_subtype", "slot_kind", "parameter_name")
    ).casefold()
    compact = "".join(character for character in tokens if character.isalnum())
    parameter_name = "".join(
        character
        for character in str(getattr(value, "parameter_name", "") or "").casefold()
        if character.isalnum()
    )
    source_kind = "".join(
        character
        for character in str(getattr(value, "source_kind", "") or "").casefold()
        if character.isalnum()
    )
    shader_family = normalize_shader_family(getattr(value, "shader_family", ""))
    if parameter_name in {"wingflowtex1", "tornpatterntexture", "posterglownoisetex", "dissolvenoisetex", "hairanisotropydetailmasktexture", "cdmweyecoveralphatexture", "cdmwveildetailheighttexture"}:
        return "shader_mask"
    if parameter_name == "hairanisotropydetailnormaltexture":
        return "shader_normal"
    if parameter_name == "skindetailmasktexture":
        return "skin_detail_mask"
    if parameter_name == "skindetailnormaltexture":
        return "skin_detail_normal"
    if parameter_name == "skindetailmaterialtexture":
        return "skin_detail_material"
    if parameter_name in {
        "basecolortexture",
        "basetexture",
        "diffusetexture",
        "albedotexture",
        "colortexture",
        "overlaycolortexture",
    }:
        return "base_color"
    if parameter_name in {"normaltexture", "normalmap"}:
        return "normal"
    if parameter_name in {"heighttexture", "displacementtexture"}:
        return "height"
    if parameter_name == "materialtexture":
        if (
            source_kind == "crimsonskinmaterialresponse"
            or shader_family == "skin"
        ):
            # Crimson skin ``*_sp`` stores specular/surface response, with a
            # flat blue channel; treating it as packed metalness makes skin
            # metallic.  Standard/cloth/weapon ``_materialTexture`` remains
            # the packed material response.
            return "specular"
        return "material"
    if parameter_name == "emissiveintensitytexture":
        return "emissive"
    if parameter_name.endswith("masktexture"):
        return "layer_mask"
    if "normal" in compact:
        return "normal"
    if "roughness" in compact:
        return "roughness"
    if "metalness" in compact or "metallic" in compact:
        return "metalness"
    if "occlusion" in compact or "ambientocclusion" in compact:
        return "occlusion"
    if "specular" in compact:
        return "specular"
    if "gloss" in compact:
        return "glossiness"
    if "emissive" in compact:
        return "emissive"
    if "opacity" in compact or "alpha" in compact:
        return "opacity"
    if "height" in compact or "displacement" in compact:
        return "height"
    if "flow" in compact or "direction" in compact:
        return "flow"
    if "detailmask" in compact or "layermask" in compact or "colorblendingmask" in compact:
        return "layer_mask"
    if "material" in compact or "surface" in compact:
        return "material"
    if any(token in compact for token in ("basecolor", "diffuse", "albedo", "colortexture")):
        return "base_color"
    return ""


def _material_input_dds_path(value: object) -> Path | None:
    for attribute in ("source_dds_path", "preview_texture_path", "source_texture_path"):
        path = _resolved_dds_path(
            getattr(value, attribute, ""),
            declared_dds=attribute == "source_dds_path",
        )
        if path is not None:
            return path
    return None


def _material_input_is_exact_owner_binding(source: object, value: object) -> bool:
    """Accept only one PAC material owner's authoritative binding metadata.

    Older import-only rows do not carry owner metadata and retain their local
    single-owner behavior.  Once a row declares PAC binding metadata, both its
    authority and owner slot must prove that it belongs to this source.
    """

    authority = str(getattr(value, "binding_authority", "") or "").strip().casefold()
    try:
        source_owner = int(
            getattr(source, "preview_pac_material_owner_slot_index", -1)
        )
    except (TypeError, ValueError, OverflowError):
        source_owner = -1
    try:
        value_owner = int(getattr(value, "owner_slot_index", -1))
    except (TypeError, ValueError, OverflowError):
        value_owner = -1

    # A few import-only callers receive a synthesized source owner from the
    # package builder even though their texture rows predate the PAC binding
    # contract.  Treat a row as legacy unless the row itself declares owner or
    # authority metadata *and* the whole input set is legacy.  A blank ownerless
    # diagnostic duplicate must not regain authority beside modern owner-bound
    # PAC rows (for example an undeclared sibling ``*_disp.dds``).
    has_input_contract = value_owner >= 0 or bool(authority)
    if not has_input_contract:
        siblings = tuple(
            getattr(source, "preview_material_texture_inputs", ()) or ()
        )
        return not any(
            _material_input_declares_owner_contract(item) for item in siblings
            if _material_input_texture_role(item) not in {"shader_mask", "shader_normal"}
        )
    if authority not in {"authoritative", "exact"}:
        return False
    if source_owner >= 0:
        return value_owner == source_owner
    return value_owner >= 0


def _material_input_declares_owner_contract(value: object) -> bool:
    authority = str(getattr(value, "binding_authority", "") or "").strip().casefold()
    try:
        owner = int(getattr(value, "owner_slot_index", -1))
    except (TypeError, ValueError, OverflowError):
        owner = -1
    return bool(authority) or owner >= 0


def _material_input_is_global_declaration_eligible(
    source: object,
    value: object,
) -> bool:
    """Validate the common global-role portion of one material declaration."""

    authority = str(getattr(value, "binding_authority", "") or "").strip().casefold()
    disposition = str(
        getattr(value, "binding_disposition", "") or ""
    ).strip().casefold()
    source_kind = str(getattr(value, "source_kind", "") or "").strip().casefold()
    if not _material_input_is_exact_owner_binding(source, value):
        return False
    if disposition in _RUST_REJECTED_GLOBAL_INPUT_DISPOSITIONS:
        return False
    if authority == "guess":
        return False
    if disposition not in _RUST_GLOBAL_INPUT_DISPOSITIONS:
        return False
    if source_kind.startswith("crimson_layer"):
        return False
    if source_kind in _RUST_REJECTED_GLOBAL_INPUT_SOURCE_KINDS:
        return False
    return True


def _material_input_has_authoritative_role_declaration(
    source: object,
    role: str,
) -> bool:
    """Return whether PAC metadata declares an owner-bound source for ``role``.

    Declaration authority is checked independently of file availability.  A
    missing declared XML DDS must fail closed rather than allowing a diagnostic
    sibling or top-level preview guess to replace it.
    """

    for item in tuple(
        getattr(source, "preview_material_texture_inputs", ()) or ()
    ):
        if _material_input_texture_role(item) != role:
            continue
        authority = str(
            getattr(item, "binding_authority", "") or ""
        ).strip().casefold()
        if authority not in {"authoritative", "exact"}:
            continue
        if _material_input_is_global_declaration_eligible(source, item):
            return True
    return False


def _material_input_matches_direct_base_path(source: object, value: object) -> bool:
    """Retain one old direct-base preview without promoting other guesses.

    A small set of PAC owners expose their visible colour only through the
    submesh's already-resolved top-level preview DDS.  Their accompanying input
    row is diagnostic/guessed metadata rather than an exact XML binding.  It is
    safe only when both references name that exact same local DDS, and only for
    ``base_color``; it must never make a guessed material/height/normal global.
    """

    input_path = _material_input_dds_path(value)
    if input_path is None:
        return False
    base_attributes = next(
        attributes
        for role, attributes in _TEXTURE_RESOURCE_SPECS
        if role == "base_color"
    )
    direct_path = _first_resolved_dds_path(source, base_attributes)
    if direct_path is None or input_path != direct_path:
        return False
    try:
        source_owner = int(
            getattr(source, "preview_pac_material_owner_slot_index", -1)
        )
    except (TypeError, ValueError, OverflowError):
        source_owner = -1
    try:
        value_owner = int(getattr(value, "owner_slot_index", -1))
    except (TypeError, ValueError, OverflowError):
        value_owner = -1
    return source_owner < 0 or value_owner < 0 or source_owner == value_owner


def _material_input_is_renderer_role_eligible(
    source: object,
    value: object,
    role: str,
) -> bool:
    """Gate raw PAC inputs before they become renderer-global textures."""

    authority = str(getattr(value, "binding_authority", "") or "").strip().casefold()
    disposition = str(
        getattr(value, "binding_disposition", "") or ""
    ).strip().casefold()
    source_kind = str(getattr(value, "source_kind", "") or "").strip().casefold()
    layer_role = str(getattr(value, "layer_role", "") or "").strip().casefold()
    layer_channel = str(
        getattr(value, "layer_channel", "") or ""
    ).strip().casefold()

    if role in {"shader_mask", "shader_normal"}:
        # These slots are used only by explicit shader-control presentations.
        return authority in {"authoritative", "exact"} and _material_input_is_exact_owner_binding(source, value)
    if role in _RUST_DEDICATED_MATERIAL_INPUT_ROLES:
        # Layer masks and the three skin-detail resources are deliberately
        # consumed as local support data, never as the global surface map.
        return _material_input_is_exact_owner_binding(source, value)

    parameter_name = "".join(
        character
        for character in str(getattr(value, "parameter_name", "") or "").casefold()
        if character.isalnum()
    )
    if (
        role == "base_color"
        and parameter_name == "basecolortexture"
        and authority == "authoritative"
        and disposition == "promoted"
        and source_kind == "crimson_hair_base"
        and not layer_role
        and not layer_channel
    ):
        # Native Preview Core already selected this exact sidecar Hair base
        # for the draw batch. Its source wrapper can differ from the editable
        # part's index, especially when that batch has other material owners.
        # Keep the selected DDS (and its alpha) without relaxing owner checks
        # for guesses, unpromoted layers or any other texture role.
        input_path = _material_input_dds_path(value)
        return input_path is not None and input_path == _first_resolved_dds_path(
            source, ("preview_texture_dds_path", "preview_texture_path")
        )
    if role == "flow":
        # Hair Flow is a renderer input, despite the registry correctly
        # classifying it as layer-local control data.  Publish only the exact
        # PAC owner's canonical ``_flowTexture`` vector; other direction maps,
        # guessed vectors, and channel-addressed layer controls stay rejected.
        return (
            parameter_name == "flowtexture"
            and authority in {"authoritative", "exact"}
            and _rust_input_is_strict_exact_owner_binding(source, value)
            and disposition == "layer_flow"
            and source_kind == "crimson_flow_vector"
            and layer_role in {"", "vector", "flow"}
            and not layer_channel
        )

    if (
        role in {"material", "specular"}
        and parameter_name == "materialtexture"
        and authority in {"authoritative", "exact"}
        and _material_input_is_exact_owner_binding(source, value)
        and disposition
        in {"", "direct", "layer_material_response", "promoted", "recorded"}
        and source_kind in _RUST_PRIMARY_MATERIAL_SOURCE_KINDS
        and layer_role in {"", "material_response"}
        and not layer_channel
    ):
        # The unsuffixed PAC XML _materialTexture is the owner's complete
        # surface response for cloth/leather/equipment (and the packed skin SP
        # map).  Registry disposition calls it a material response, but it is
        # not a subordinate grime/detail/damage layer.
        return True

    if (
        role == "base_color"
        and authority in {"", "guess"}
        and disposition in {"", "diagnostic_only"}
        and not _material_input_has_authoritative_role_declaration(
            source,
            "base_color",
        )
        and _material_input_matches_direct_base_path(source, value)
    ):
        return True

    return _material_input_is_global_declaration_eligible(source, value)


def _first_texture_resource_dds_path(
    source: object,
    role: str,
    attributes: Sequence[str],
) -> Path | None:
    """Resolve one publisher-trusted DDS while preserving binding precedence."""

    # An experiment's support map does not replace the source material's
    # binding contract. Keep a legacy import's accepted base/normal maps when
    # adding only a shader mask; existing PAC declarations still fail closed.
    material_inputs = tuple(
        item for item in (getattr(source, "preview_material_texture_inputs", ()) or ())
        if _material_input_texture_role(item) not in {"shader_mask", "shader_normal"}
    )
    declared_role_inputs = tuple(
        item
        for item in material_inputs
        if _material_input_texture_role(item) == role
    )
    exact_role_inputs = tuple(
        item
        for item in declared_role_inputs
        if _material_input_is_renderer_role_eligible(source, item, role)
    )
    if exact_role_inputs:
        paths = {
            path
            for item in exact_role_inputs
            if (path := _material_input_dds_path(item)) is not None
        }
        # A single same-owner role is safe to publish directly.  Missing or
        # conflicting files fail closed so the conserved material compositor
        # can supply the renderer-ready result instead.
        return next(iter(paths)) if len(paths) == 1 else None

    if declared_role_inputs:
        # A role was explicitly present but none of its rows passed the global
        # authority gate.  Never resurrect a rejected guess/layer map through a
        # flattened top-level preview attribute.
        return None

    has_exact_owner_contract = bool(material_inputs) and any(
        _material_input_declares_owner_contract(item)
        for item in material_inputs
    )
    if has_exact_owner_contract or (role == "material" and material_inputs):
        # PAC XML inputs are authoritative.  A flattened top-level selector,
        # layer mask, or family guess cannot invent a different texture role.
        return None
    path = _first_resolved_dds_path(source, attributes)
    if path is not None:
        return path
    for item in material_inputs:
        if _material_input_texture_role(item) != role:
            continue
        path = _material_input_dds_path(item)
        if path is not None:
            return path
    return None


def _raise_if_texture_copy_cancelled(
    stop_event: threading.Event | None,
) -> None:
    if stop_event is not None and stop_event.is_set():
        raise RustMeshCancellationError("Mesh texture preparation was cancelled")


def _bounded_luminance_image(path: Path, stop_event: threading.Event | None):
    """Load one bounded RGBA image without trusting mutable compiler output."""

    from PIL import Image

    _raise_if_texture_copy_cancelled(stop_event)
    before = path.stat()
    if before.st_size <= 0 or before.st_size > _GENERATED_MAX_FILE_BYTES:
        raise ValueError("material luminance image is outside the 64 MiB limit")
    before_identity = (
        int(before.st_dev),
        int(before.st_ino),
        int(before.st_size),
        int(before.st_mtime_ns),
    )
    with Image.open(path) as source_image:
        width = int(source_image.width)
        height = int(source_image.height)
        if (
            width <= 0
            or height <= 0
            or width > _RUST_MATERIAL_LUMINANCE_GUARD_MAX_IMAGE_DIMENSION
            or height > _RUST_MATERIAL_LUMINANCE_GUARD_MAX_IMAGE_DIMENSION
            or width * height > _RUST_MATERIAL_LUMINANCE_GUARD_MAX_IMAGE_PIXELS
        ):
            raise ValueError("material luminance image dimensions are outside the limit")
        image = source_image.convert("RGBA")
        image.load()
    after = path.stat()
    after_identity = (
        int(after.st_dev),
        int(after.st_ino),
        int(after.st_size),
        int(after.st_mtime_ns),
    )
    if after_identity != before_identity:
        raise ValueError("material luminance image changed while it was read")
    _raise_if_texture_copy_cancelled(stop_event)
    return image


def _sampled_alpha_weighted_mean_luma(image, stop_event: threading.Event | None) -> float | None:
    """Return bounded sRGB preview luma while ignoring transparent padding."""

    from PIL import Image

    sampled = image.copy()
    sampled.thumbnail(
        (
            _RUST_MATERIAL_LUMINANCE_GUARD_SAMPLE_DIMENSION,
            _RUST_MATERIAL_LUMINANCE_GUARD_SAMPLE_DIMENSION,
        ),
        resample=Image.Resampling.BOX,
    )
    _raise_if_texture_copy_cancelled(stop_event)
    weighted_luma = 0.0
    alpha_total = 0.0
    pixel_data = (
        sampled.get_flattened_data()
        if hasattr(sampled, "get_flattened_data")
        else sampled.getdata()
    )
    for red, green, blue, alpha in pixel_data:
        alpha_weight = float(alpha) / 255.0
        alpha_total += alpha_weight
        weighted_luma += alpha_weight * (
            0.2126 * (float(red) / 255.0)
            + 0.7152 * (float(green) / 255.0)
            + 0.0722 * (float(blue) / 255.0)
        )
    _raise_if_texture_copy_cancelled(stop_event)
    if alpha_total <= 0.0:
        return None
    return max(0.0, min(1.0, weighted_luma / alpha_total))


def _sampled_rgb_mean_luma(image, stop_event: threading.Event | None) -> float | None:
    """Return bounded sRGB luma for an opaque presentation, ignoring base alpha."""

    from PIL import Image

    sampled = image.convert("RGB")
    sampled.thumbnail(
        (
            _RUST_MATERIAL_LUMINANCE_GUARD_SAMPLE_DIMENSION,
            _RUST_MATERIAL_LUMINANCE_GUARD_SAMPLE_DIMENSION,
        ),
        resample=Image.Resampling.BOX,
    )
    _raise_if_texture_copy_cancelled(stop_event)
    pixel_data = (
        sampled.get_flattened_data()
        if hasattr(sampled, "get_flattened_data")
        else sampled.getdata()
    )
    total_luma = 0.0
    pixel_count = 0
    for red, green, blue in pixel_data:
        pixel_count += 1
        total_luma += (
            0.2126 * (float(red) / 255.0)
            + 0.7152 * (float(green) / 255.0)
            + 0.0722 * (float(blue) / 255.0)
        )
    _raise_if_texture_copy_cancelled(stop_event)
    if pixel_count <= 0:
        return None
    return max(0.0, min(1.0, total_luma / float(pixel_count)))


def _deterministic_luminance_face_indices(face_count: int) -> tuple[int, ...]:
    count = max(0, int(face_count))
    limit = _RUST_MATERIAL_LUMINANCE_GUARD_MAX_SURFACE_FACES
    if count <= limit:
        return tuple(range(count))
    if limit <= 1:
        return (0,)
    return tuple(
        (sample_index * (count - 1)) // (limit - 1)
        for sample_index in range(limit)
    )


def _rust_surface_uv_luminance_samples(
    submesh: object,
    stop_event: threading.Event | None,
) -> tuple[tuple[float, float, float], ...]:
    """Build bounded, deterministic area-weighted UV0 samples for one surface."""

    vertices = tuple(getattr(submesh, "vertices", ()) or ())
    uvs = tuple(getattr(submesh, "uvs", ()) or ())
    faces = tuple(getattr(submesh, "faces", ()) or ())
    if not vertices or len(uvs) != len(vertices) or not faces:
        return ()
    barycentric_points = (
        (1.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
        (0.0, 0.0, 1.0),
        (0.5, 0.5, 0.0),
        (0.0, 0.5, 0.5),
        (0.5, 0.0, 0.5),
        (1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0),
    )
    samples: list[tuple[float, float, float]] = []
    for ordinal, face_index in enumerate(
        _deterministic_luminance_face_indices(len(faces))
    ):
        if ordinal % 128 == 0:
            _raise_if_texture_copy_cancelled(stop_event)
        face = faces[face_index]
        if not isinstance(face, Sequence) or isinstance(face, (str, bytes)):
            continue
        if len(face) != 3:
            continue
        try:
            indices = tuple(int(value) for value in face)
        except (TypeError, ValueError, OverflowError):
            continue
        if (
            len(set(indices)) != 3
            or min(indices) < 0
            or max(indices) >= len(vertices)
        ):
            continue
        try:
            positions = tuple(
                tuple(float(component) for component in vertices[index][:3])
                for index in indices
            )
            triangle_uvs = tuple(
                tuple(float(component) for component in uvs[index][:2])
                for index in indices
            )
        except (TypeError, ValueError, OverflowError, IndexError):
            continue
        if any(
            len(row) != width or not all(math.isfinite(value) for value in row)
            for rows, width in ((positions, 3), (triangle_uvs, 2))
            for row in rows
        ):
            continue
        edge_a = tuple(positions[1][axis] - positions[0][axis] for axis in range(3))
        edge_b = tuple(positions[2][axis] - positions[0][axis] for axis in range(3))
        cross = (
            edge_a[1] * edge_b[2] - edge_a[2] * edge_b[1],
            edge_a[2] * edge_b[0] - edge_a[0] * edge_b[2],
            edge_a[0] * edge_b[1] - edge_a[1] * edge_b[0],
        )
        area = 0.5 * math.sqrt(sum(component * component for component in cross))
        if not math.isfinite(area) or area <= 1.0e-20:
            continue
        sample_weight = area / float(len(barycentric_points))
        for weight_a, weight_b, weight_c in barycentric_points:
            samples.append(
                (
                    triangle_uvs[0][0] * weight_a
                    + triangle_uvs[1][0] * weight_b
                    + triangle_uvs[2][0] * weight_c,
                    triangle_uvs[0][1] * weight_a
                    + triangle_uvs[1][1] * weight_b
                    + triangle_uvs[2][1] * weight_c,
                    sample_weight,
                )
            )
        if len(samples) >= _RUST_MATERIAL_LUMINANCE_GUARD_MAX_SURFACE_SAMPLES:
            break
    _raise_if_texture_copy_cancelled(stop_event)
    if not samples:
        return ()
    total_weight = sum(sample[2] for sample in samples)
    if not math.isfinite(total_weight) or total_weight <= 0.0:
        return ()
    return tuple((u, v, weight / total_weight) for u, v, weight in samples)


def _repeat_linear_rgba_sample(
    pixels: object,
    width: int,
    height: int,
    u: float,
    v: float,
) -> tuple[float, float, float, float]:
    wrapped_u = u - math.floor(u)
    wrapped_v = v - math.floor(v)
    x = wrapped_u * float(width) - 0.5
    y = wrapped_v * float(height) - 0.5
    x0 = math.floor(x)
    y0 = math.floor(y)
    fraction_x = x - float(x0)
    fraction_y = y - float(y0)
    x_indices = (x0 % width, (x0 + 1) % width)
    y_indices = (y0 % height, (y0 + 1) % height)
    rows = (
        pixels[x_indices[0], y_indices[0]],
        pixels[x_indices[1], y_indices[0]],
        pixels[x_indices[0], y_indices[1]],
        pixels[x_indices[1], y_indices[1]],
    )
    weights = (
        (1.0 - fraction_x) * (1.0 - fraction_y),
        fraction_x * (1.0 - fraction_y),
        (1.0 - fraction_x) * fraction_y,
        fraction_x * fraction_y,
    )
    return tuple(
        sum(float(row[channel]) * weights[index] for index, row in enumerate(rows))
        for channel in range(4)
    )


def _sampled_surface_uv_mean_luma(
    image,
    samples: Sequence[tuple[float, float, float]],
    *,
    alpha_mode: str,
    stop_event: threading.Event | None,
) -> float | None:
    rgba = image.convert("RGBA")
    width, height = int(rgba.width), int(rgba.height)
    if width <= 0 or height <= 0:
        return None
    pixels = rgba.load()
    opaque = str(alpha_mode or "").strip().casefold() == "opaque"
    weighted_luma = 0.0
    total_weight = 0.0
    for sample_index, (u, v, surface_weight) in enumerate(samples):
        if sample_index % 256 == 0:
            _raise_if_texture_copy_cancelled(stop_event)
        red, green, blue, alpha = _repeat_linear_rgba_sample(
            pixels,
            width,
            height,
            float(u),
            float(v),
        )
        alpha_weight = 1.0 if opaque else max(0.0, min(1.0, alpha / 255.0))
        weight = max(0.0, float(surface_weight)) * alpha_weight
        total_weight += weight
        weighted_luma += weight * (
            0.2126 * (red / 255.0)
            + 0.7152 * (green / 255.0)
            + 0.0722 * (blue / 255.0)
        )
    _raise_if_texture_copy_cancelled(stop_event)
    if total_weight <= 0.0 or not math.isfinite(total_weight):
        return None
    result = weighted_luma / total_weight
    if not math.isfinite(result):
        return None
    return max(0.0, min(1.0, result))


def _whole_image_luminance_sample_count(image, *, opaque: bool) -> int:
    from PIL import Image

    sampled = image.convert("RGB") if opaque else image.copy()
    sampled.thumbnail(
        (
            _RUST_MATERIAL_LUMINANCE_GUARD_SAMPLE_DIMENSION,
            _RUST_MATERIAL_LUMINANCE_GUARD_SAMPLE_DIMENSION,
        ),
        resample=Image.Resampling.BOX,
    )
    return max(0, int(sampled.width) * int(sampled.height))


def _guard_generated_base_luminance(
    generated_source: Path,
    direct_preview: Path,
    guarded_target: Path,
    *,
    alpha_mode: str,
    surface_uv_samples: Sequence[tuple[float, float, float]] = (),
    owned_root: Path,
    expected_root_identity: tuple[int, int],
    stop_event: threading.Event | None,
) -> dict[str, float] | None:
    """Cap a brighter synthesized base against its valid direct-base preview."""

    from PIL import Image

    _session_root_identity(owned_root, expected_root_identity)
    resolved_root = owned_root.resolve(strict=True)
    for source in (generated_source, direct_preview):
        _require_owned_path(source, resolved_root)
    generated_image = _bounded_luminance_image(generated_source, stop_event)
    direct_image = _bounded_luminance_image(direct_preview, stop_event)
    opaque = str(alpha_mode or "").strip().casefold() == "opaque"
    if surface_uv_samples:
        sampling_basis = "surface_uv0_repeat_linear"
        sample_count = len(surface_uv_samples)
        generated_mean = _sampled_surface_uv_mean_luma(
            generated_image,
            surface_uv_samples,
            alpha_mode=alpha_mode,
            stop_event=stop_event,
        )
        direct_mean = _sampled_surface_uv_mean_luma(
            direct_image,
            surface_uv_samples,
            alpha_mode=alpha_mode,
            stop_event=stop_event,
        )
    else:
        sampling_basis = (
            "whole_image_rgb_opaque"
            if opaque
            else "whole_image_alpha_weighted"
        )
        mean_luma = (
            _sampled_rgb_mean_luma
            if opaque
            else _sampled_alpha_weighted_mean_luma
        )
        generated_mean = mean_luma(generated_image, stop_event)
        direct_mean = mean_luma(direct_image, stop_event)
        sample_count = _whole_image_luminance_sample_count(
            generated_image,
            opaque=opaque,
        )
    if generated_mean is None or direct_mean is None or generated_mean <= 0.0:
        return None
    cap = min(
        1.0,
        max(
            direct_mean * _RUST_MATERIAL_LUMINANCE_GUARD_MAX_MULTIPLIER,
            direct_mean + _RUST_MATERIAL_LUMINANCE_GUARD_MAX_ABSOLUTE_INCREASE,
        ),
    )
    if generated_mean <= cap + (1.0 / 255.0):
        return None

    rgb_scale = max(0.0, min(1.0, cap / generated_mean))
    red, green, blue, alpha = generated_image.split()
    scale_table = tuple(
        max(0, min(255, int(round(value * rgb_scale)))) for value in range(256)
    )
    guarded = Image.merge(
        "RGBA",
        (
            red.point(scale_table),
            green.point(scale_table),
            blue.point(scale_table),
            alpha,
        ),
    )
    _raise_if_texture_copy_cancelled(stop_event)
    guarded_target.parent.mkdir(parents=True, exist_ok=True)
    _require_owned_path(guarded_target.parent, resolved_root)
    staged = guarded_target.with_name(f".{guarded_target.name}.{uuid4().hex}.tmp")
    try:
        guarded.save(staged, format="PNG", optimize=False)
        _require_owned_path(staged, resolved_root)
        staged_size = staged.stat().st_size
        if staged_size <= 0 or staged_size > _GENERATED_MAX_FILE_BYTES:
            raise ValueError("guarded material image is outside the 64 MiB limit")
        _raise_if_texture_copy_cancelled(stop_event)
        os.replace(staged, guarded_target)
        _require_owned_path(guarded_target, resolved_root)
    finally:
        staged.unlink(missing_ok=True)
    _session_root_identity(owned_root, expected_root_identity)
    return {
        "direct_mean_luma": direct_mean,
        "generated_mean_luma": generated_mean,
        "capped_mean_luma": cap,
        "rgb_scale": rgb_scale,
        "sampling_basis": sampling_basis,
        "sample_count": sample_count,
    }


def _guard_synthesized_base_against_direct(
    generated_source: Path,
    direct_dds: Path,
    synthesis_root: Path,
    *,
    alpha_mode: str,
    owner_submesh: object,
    lod_index: int,
    submesh_index: int,
    expected_root_identity: tuple[int, int],
    stop_event: threading.Event | None,
) -> tuple[Path, dict[str, float] | None]:
    """Fail-soft preview guard; cancellation remains an authoritative abort."""

    from cdmw.core.texture_native import decode_dds_preview_with_directxtex

    try:
        _session_root_identity(synthesis_root, expected_root_identity)
        resolved_root = synthesis_root.resolve(strict=True)
        _require_owned_path(generated_source, resolved_root)
        generated_size = generated_source.stat().st_size
        direct_dds = direct_dds.resolve(strict=True)
        direct_stat = direct_dds.stat()
        if (
            generated_size <= 0
            or generated_size > _GENERATED_MAX_FILE_BYTES
            or direct_stat.st_size <= 0
            or direct_stat.st_size > _TEXTURE_MAX_FILE_BYTES
            or direct_dds.is_symlink()
            or _is_reparse_point(direct_dds)
        ):
            return generated_source, None
        direct_identity = (
            int(direct_stat.st_dev),
            int(direct_stat.st_ino),
            int(direct_stat.st_size),
            int(direct_stat.st_mtime_ns),
        )
        guard_dir = synthesis_root / "luminance-guard"
        guard_dir.mkdir(exist_ok=True)
        _require_owned_path(guard_dir, resolved_root)
        stem = f"lod-{lod_index:04d}-material-{submesh_index:04d}"
        direct_preview = guard_dir / f"{stem}-direct.png"
        guarded_target = guard_dir / f"{stem}-guarded.png"
        _raise_if_texture_copy_cancelled(stop_event)
        report = decode_dds_preview_with_directxtex(
            direct_dds,
            direct_preview,
            max_dimension=_RUST_MATERIAL_LUMINANCE_GUARD_SAMPLE_DIMENSION,
            slot_kind="base",
            requested_mip=0,
            output_pixel_type="rgba8",
            timeout_seconds=60.0,
            temp_root=synthesis_root,
            stop_event=stop_event,
        )
        if not report or not direct_preview.is_file():
            return generated_source, None
        _require_owned_path(direct_preview, resolved_root)
        after = direct_dds.stat()
        if (
            int(after.st_dev),
            int(after.st_ino),
            int(after.st_size),
            int(after.st_mtime_ns),
        ) != direct_identity:
            return generated_source, None
        metrics = _guard_generated_base_luminance(
            generated_source,
            direct_preview,
            guarded_target,
            alpha_mode=alpha_mode,
            surface_uv_samples=_rust_surface_uv_luminance_samples(
                owner_submesh,
                stop_event,
            ),
            owned_root=synthesis_root,
            expected_root_identity=expected_root_identity,
            stop_event=stop_event,
        )
        return (guarded_target, metrics) if metrics is not None else (generated_source, None)
    except RunCancelled as exc:
        raise RustMeshCancellationError(
            "Mesh texture preparation was cancelled"
        ) from exc
    except RustMeshCancellationError:
        raise
    except Exception:
        # The direct/generated DDS remains the authoritative fallback when this
        # conservative preview-only comparison cannot be completed.
        return generated_source, None


def _atomic_copy_texture_payload(
    root: Path,
    source: Path,
    file_index: int,
    *,
    expected_root_identity: tuple[int, int],
    aggregate_bytes_before: int = 0,
    stop_event: threading.Event | None = None,
    expected_source_identity: tuple[int, int, int, int] | None = None,
) -> dict[str, object]:
    _session_root_identity(root, expected_root_identity)
    _raise_if_texture_copy_cancelled(stop_event)
    source = filesystem_path(source)
    try:
        source_size = source.stat().st_size
    except OSError as exc:
        raise RustMeshProtocolError(
            f"Mesh could not inspect resolved texture {source.name}: {exc}"
        ) from exc
    if source_size <= 0 or source_size > _TEXTURE_MAX_FILE_BYTES:
        raise RustMeshProtocolError(
            f"Mesh texture payload is outside the 512 MiB file limit: {source.name}"
        )
    aggregate_bytes_before = max(0, int(aggregate_bytes_before))
    if aggregate_bytes_before + source_size > _SESSION_MAX_TOTAL_BYTES:
        raise RustMeshProtocolError(
            "Mesh texture payload exceeds the 768 MiB aggregate limit"
        )
    _raise_if_texture_copy_cancelled(stop_event)
    temporary = filesystem_path(root / f".texture-{file_index:04d}-{uuid4().hex}.tmp")
    digest = hashlib.sha256()
    byte_length = 0
    try:
        # A session on the cache's volume shares the immutable cache file
        # instead of rewriting it; the link is hashed and identity-checked
        # exactly like a copy.
        try:
            os.link(source, temporary)
            linked = True
        except OSError:
            linked = False
        input_path = temporary if linked else source
        with input_path.open("rb") as input_stream, (
            nullcontext() if linked else temporary.open("xb")
        ) as output_stream:
            source_before = os.fstat(input_stream.fileno())
            if expected_source_identity is not None and expected_source_identity != (
                source_before.st_dev, source_before.st_ino,
                source_before.st_size, source_before.st_mtime_ns,
            ):
                raise RustMeshProtocolError(
                    f"Mesh texture changed before it was packaged: {source.name}"
                )
            # A link is the same file: one this process already verified,
            # unchanged since, needs neither a read nor a second hash.
            known_sha256 = verified_preview_file_digest(source_before) if linked else None
            verified_at_ns = time.time_ns()
            if known_sha256 is not None:
                byte_length = int(source_before.st_size)
                if byte_length > _TEXTURE_MAX_FILE_BYTES:
                    raise RustMeshProtocolError(
                        f"Mesh texture payload exceeds 512 MiB: {source.name}"
                    )
                if aggregate_bytes_before + byte_length > _SESSION_MAX_TOTAL_BYTES:
                    raise RustMeshProtocolError(
                        "Mesh texture payload exceeds the 768 MiB aggregate limit"
                    )
            while known_sha256 is None:
                _raise_if_texture_copy_cancelled(stop_event)
                chunk = input_stream.read(1024 * 1024)
                if not chunk:
                    break
                _raise_if_texture_copy_cancelled(stop_event)
                next_byte_length = byte_length + len(chunk)
                if (
                    expected_source_identity is not None
                    and next_byte_length > expected_source_identity[2]
                ):
                    raise RustMeshProtocolError(
                        f"Mesh texture changed while it was being packaged: {source.name}"
                    )
                if next_byte_length > _TEXTURE_MAX_FILE_BYTES:
                    raise RustMeshProtocolError(
                        f"Mesh texture payload exceeds 512 MiB: {source.name}"
                    )
                if (
                    aggregate_bytes_before + next_byte_length
                    > _SESSION_MAX_TOTAL_BYTES
                ):
                    raise RustMeshProtocolError(
                        "Mesh texture payload exceeds the 768 MiB aggregate limit"
                    )
                digest.update(chunk)
                if not linked:
                    output_stream.write(chunk)
                byte_length = next_byte_length
            source_after = os.fstat(input_stream.fileno())
        source_identity_before = (
            int(source_before.st_dev),
            int(source_before.st_ino),
            int(source_before.st_size),
            int(source_before.st_mtime_ns),
        )
        source_identity_after = (
            int(source_after.st_dev),
            int(source_after.st_ino),
            int(source_after.st_size),
            int(source_after.st_mtime_ns),
        )
        if source_identity_before != source_identity_after or byte_length != source_after.st_size:
            raise RustMeshProtocolError(
                f"Mesh texture changed while it was being packaged: {source.name}"
            )
        sha256 = known_sha256 or digest.hexdigest().upper()
        if known_sha256 is None:
            remember_verified_preview_file(source_before, sha256, verified_at_ns)
        name = f"texture-{file_index:04d}-{sha256[:12].lower()}.dds"
        destination = filesystem_path(root / name)
        _raise_if_texture_copy_cancelled(stop_event)
        _session_root_identity(root, expected_root_identity)
        os.replace(temporary, destination)
        return {
            "path": name,
            "data_type": "dds_texture",
            "count": 1,
            "byte_length": byte_length,
            "sha256": sha256,
            "content_type": "image/vnd-ms.dds",
        }
    finally:
        if temporary.exists() and not temporary.is_symlink():
            temporary.unlink()


def _submesh_has_material_synthesis_inputs(submesh: object) -> bool:
    from cdmw.services.mesh_preview_material_source import unedited_preview_core_material_source
    if unedited_preview_core_material_source(submesh):
        # Its native graph is copied by the package writer. Resynthesizing
        # these textures repeats decoding and replaces authored layer semantics.
        return False
    # Scene importers already bind these images to renderer roles. Their input
    # provenance survives composition with PAC references and placement helpers;
    # the combined mesh's format describes only its first role.
    for texture_input in tuple(getattr(submesh, "preview_material_texture_inputs", ()) or ()):
        confidence = str(getattr(texture_input, "confidence", "") or "").strip().casefold()
        if (
            confidence not in {"gltf", "obj_mtl", "dae", "filename", "scene"}
            or getattr(texture_input, "owner_slot_index", -1) != -1
            or getattr(texture_input, "binding_authority", "")
            or getattr(texture_input, "sidecar_path", "")
        ):
            return True
    return False


def _mesh_has_material_synthesis_inputs(mesh: ParsedMesh) -> bool:
    return any(
        _submesh_has_material_synthesis_inputs(submesh)
        for level in _mesh_lods(mesh)
        for submesh in level
    )


def rust_preview_mesh_needs_material_synthesis(mesh: ParsedMesh) -> bool:
    """Whether a full tier can add anything beyond the direct texture tier."""

    return _mesh_has_material_synthesis_inputs(mesh) or any(
        (getattr(part, "preview_native_material_overrides", {}) or {}).get("preview_core_material_source")
        for level in _mesh_lods(mesh) for part in level
    )


def _validate_rust_material_synthesis_tree(
    root: Path,
    expected_root_identity: tuple[int, int],
) -> None:
    """Bound the compiler's disposable output before any file is packaged."""

    _session_root_identity(root, expected_root_identity)
    owned_root = root.resolve(strict=True)
    stack: list[tuple[Path, int]] = [(root, 0)]
    entry_count = 0
    total_bytes = 0
    while stack:
        directory, depth = stack.pop()
        for item in directory.iterdir():
            entry_count += 1
            if entry_count > _SESSION_MAX_ENTRIES:
                raise RustMeshProtocolError(
                    "Mesh material synthesis contains too many entries"
                )
            _require_owned_path(item, owned_root)
            if item.is_dir():
                if depth >= _GENERATED_MAX_DEPTH:
                    raise RustMeshProtocolError(
                        "Mesh material synthesis exceeds the directory-depth limit"
                    )
                stack.append((item, depth + 1))
                continue
            if not item.is_file():
                raise RustMeshProtocolError(
                    "Mesh material synthesis contains an unexpected entry"
                )
            length = item.stat().st_size
            if length <= 0 or length > _TEXTURE_MAX_FILE_BYTES:
                raise RustMeshProtocolError(
                    "Mesh material synthesis contains a file outside the 512 MiB limit"
                )
            total_bytes += length
            if total_bytes > _SESSION_MAX_TOTAL_BYTES:
                raise _RustMaterialSynthesisBudgetError(
                    "Mesh material synthesis exceeds the 768 MiB aggregate limit"
                )
    _session_root_identity(root, expected_root_identity)


def _rust_material_synthesis_tree_bytes(root: Path) -> int:
    """Bytes currently in the owned synthesis tree, as the validator counts them."""

    total = 0
    stack = [root]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue  # A transient encoder file was removed while listing.
    return total


def _rust_image_dimensions(path: Path) -> tuple[int, int] | None:
    try:
        with path.open("rb") as stream:
            header = stream.read(24)
    except OSError:
        return None
    if header[:8] == b"\x89PNG\r\n\x1a\n" and len(header) >= 24:
        width, height = struct.unpack(">II", header[16:24])
    elif header[:4] == b"DDS " and len(header) >= 20:
        height, width = struct.unpack_from("<II", header, 12)
    else:
        return None
    return (width, height) if width > 0 and height > 0 else None


def _material_synthesis_output_pixels(submesh: object) -> int:
    """Largest map the compiler can emit for this material (its biggest source)."""

    width = height = 0
    for value in tuple(getattr(submesh, "preview_material_texture_inputs", ()) or ()):
        path = _material_input_dds_path(value)
        dimensions = _rust_image_dimensions(path) if path is not None else None
        if dimensions is None:
            continue
        width, height = max(width, dimensions[0]), max(height, dimensions[1])
    limit = _RUST_SYNTHESIS_OUTPUT_MAX_DIMENSION
    width = min(width, limit) if width else limit
    height = min(height, limit) if height else limit
    return width * height


class _RustMaterialSynthesisBudget:
    """Admit material synthesis only while its owned tree can stay in bounds.

    Synthesis is a preview enhancement, so a material that cannot fit keeps
    its direct DDS instead of failing the preview after every texture has
    been built. Measured bytes replace each reservation once its outputs are
    on disk; only the next material's allowance is an estimate, and the tree
    validator still enforces the limit afterwards.
    """

    def __init__(self, root: Path, state: _RustMaterialSynthesisState) -> None:
        self.root = root
        self.state = state
        self.reserved_compile = 0
        self.reserved_encode = 0
        self.lock = threading.Lock()

    def _fast_preview_remaining(self) -> int:
        return max(
            0,
            _RUST_FAST_PREVIEW_TEXTURE_BUDGET_BYTES
            - max(0, int(self.state.fast_preview_texture_bytes)),
        )

    def admit_part(self, submesh: object, *, compiled: bool = False) -> bool:
        """Reserve one material's outputs; ``compiled`` means earlier ones are on disk."""

        return self._admit((submesh,), compiled=compiled)

    def admit_parts(self, submeshes: Sequence[object]) -> bool:
        """Reserve one compile of several parts; repeated materials compose once."""

        distinct: dict[frozenset[str], object] = {}
        for submesh in submeshes:
            signature = frozenset(
                str(path)
                for value in tuple(getattr(submesh, "preview_material_texture_inputs", ()) or ())
                if (path := _material_input_dds_path(value)) is not None
            )
            distinct.setdefault(signature, submesh)
        return self._admit(tuple(distinct.values()), compiled=False)

    def _admit(self, submeshes: Sequence[object], *, compiled: bool) -> bool:
        pixels = [_material_synthesis_output_pixels(submesh) for submesh in submeshes]
        # One compile composes its materials in turn: only the largest needs
        # room for per-layer maps, the rest for the resolved maps they keep.
        largest = max(pixels, default=0)
        compile_bytes = (
            largest * _RUST_SYNTHESIS_COMPILE_BYTES_PER_PIXEL
            + (sum(pixels) - largest) * _RUST_SYNTHESIS_RETAINED_BYTES_PER_PIXEL
        )
        # Block-compressed and R8 maps hold one byte per pixel plus mips.
        encode_bytes = sum(
            len(_RUST_SYNTHESIS_OUTPUT_CHANNELS) * (count * 4 // 3 + 4096) for count in pixels
        )
        with self.lock:
            if compiled:
                self.reserved_compile = 0
            pending_encode = self.reserved_encode + encode_bytes
            # Uncompressed fast-preview encodes are four times their BC size.
            fast_slack = min(self._fast_preview_remaining(), 4 * pending_encode) * 3 // 4
            projected = (
                _rust_material_synthesis_tree_bytes(self.root)
                + self.reserved_compile
                + compile_bytes
                + pending_encode
                + fast_slack
            )
            if projected > _SESSION_MAX_TOTAL_BYTES:
                return False
            self.reserved_compile += compile_bytes
            self.reserved_encode = pending_encode
            return True

    def admit_encode(self, source: Path) -> bool:
        width, height = _rust_image_dimensions(source) or (
            _RUST_SYNTHESIS_OUTPUT_MAX_DIMENSION,
            _RUST_SYNTHESIS_OUTPUT_MAX_DIMENSION,
        )
        uncompressed = _projected_rgba_dds_bytes(
            width, height, max(width, height).bit_length()
        )
        with self.lock:
            if uncompressed > self._fast_preview_remaining():
                uncompressed = uncompressed // 4 + 4096
            return (
                _rust_material_synthesis_tree_bytes(self.root) + uncompressed
                <= _SESSION_MAX_TOTAL_BYTES
            )

    def settle(self) -> None:
        """Every admitted output is on disk and counted by measurement."""

        with self.lock:
            self.reserved_compile = 0
            self.reserved_encode = 0


def _rust_exact_direct_fallback_overrides(
    row: Mapping[str, object],
    source_submesh: object,
    *,
    lod_index: int,
    submesh_index: int,
    protected_keys: frozenset[tuple[int, int, str]],
    applied_roles: set[str],
) -> dict[tuple[int, int, str], Path]:
    """Fill only a missing compositor group from exact owner-bound DDS rows."""

    entries_value = row.get("direct_fallback_channels", {})
    if not isinstance(entries_value, Mapping) or len(entries_value) > 8:
        return {}
    entries = {
        str(role or "").strip().casefold(): entry
        for role, entry in entries_value.items()
        if isinstance(entry, Mapping)
    }
    if not entries:
        return {}

    def owner_index(value: object) -> int:
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return -1

    try:
        source_owner = int(
            getattr(source_submesh, "preview_pac_material_owner_slot_index", -1)
        )
    except (TypeError, ValueError, OverflowError):
        source_owner = -1
    entry_owners = {
        owner
        for entry in entries.values()
        if (owner := owner_index(entry.get("owner_slot_index", -1))) >= 0
    }
    if source_owner >= 0:
        effective_owner = source_owner
    elif len(entry_owners) == 1:
        effective_owner = next(iter(entry_owners))
    else:
        return {}

    packed_surface_output_present = bool(
        applied_roles & _RUST_CONSERVED_PACKED_SURFACE_OUTPUT_ROLES
    )
    source_inputs = tuple(
        getattr(source_submesh, "preview_material_texture_inputs", ()) or ()
    )
    overrides: dict[tuple[int, int, str], Path] = {}
    for role in ("base_color", "normal", "material", "height"):
        entry = entries.get(role)
        if entry is None:
            continue
        override_key = (lod_index, submesh_index, role)
        if override_key in protected_keys:
            continue
        if role in {"base_color", "normal", "height"} and role in applied_roles:
            continue
        if role == "material" and packed_surface_output_present:
            continue
        if owner_index(entry.get("owner_slot_index", -1)) != effective_owner:
            continue
        authority = str(
            entry.get("binding_authority", "") or ""
        ).strip().casefold()
        if authority not in {"authoritative", "exact"}:
            continue
        disposition = str(
            entry.get("binding_disposition", "") or ""
        ).strip().casefold()
        if disposition not in _RUST_DIRECT_FALLBACK_DISPOSITIONS:
            continue
        parameter_key = "".join(
            character
            for character in str(entry.get("parameter_name", "") or "").casefold()
            if character.isalnum()
        )
        if parameter_key not in _RUST_DIRECT_FALLBACK_PARAMETER_KEYS[role]:
            continue
        semantic = str(entry.get("semantic", "") or "").strip().casefold()
        if semantic not in _RUST_DIRECT_FALLBACK_SEMANTICS[role]:
            continue
        direct_path = _resolved_dds_path(entry.get("path", ""), declared_dds=True)
        if direct_path is None:
            continue

        # Revalidate compiler metadata against the immutable source snapshot.
        # This prevents a malformed row from promoting a layer or another PAC
        # wrapper's texture merely because it points at a readable DDS.
        exact_source_match = False
        for source_input in source_inputs:
            source_parameter_key = "".join(
                character
                for character in str(
                    getattr(source_input, "parameter_name", "") or ""
                ).casefold()
                if character.isalnum()
            )
            if source_parameter_key != parameter_key:
                continue
            if _material_input_texture_role(source_input) != role:
                continue
            try:
                input_owner = int(getattr(source_input, "owner_slot_index", -1))
            except (TypeError, ValueError, OverflowError):
                input_owner = -1
            input_authority = str(
                getattr(source_input, "binding_authority", "") or ""
            ).strip().casefold()
            if input_owner != effective_owner or input_authority not in {
                "authoritative",
                "exact",
            }:
                continue
            if _material_input_dds_path(source_input) == direct_path:
                exact_source_match = True
                break
        if not exact_source_match:
            continue
        overrides[override_key] = direct_path
    return overrides


def _encode_generated_material_channel(
    source, role, encode_channel, synthesis_root, lod_index, submesh_index, cancellation_event,
    synthesis_state, encoded_cache, cache_key,
):
    encoded_dir = synthesis_root / "encoded"
    encoded_dir.mkdir(exist_ok=True)
    encoded = encoded_dir / (
        f"lod-{lod_index:04d}-material-{submesh_index:04d}-{encode_channel}.dds"
    )
    try:
        encode_options = {}
        if role == "base_color" and source.suffix.casefold() == ".png":
            encode_options = {"source_color_policy": "assume_srgb"}
        elif role in _RUST_SYNTHESIZED_SCALAR_ROLES:
            encode_options = {
                "source_color_policy": "ignore_srgb_metadata"
            }
        _encode_rust_preview_dds(
            source,
            encoded,
            encode_channel,
            cancellation_event,
            synthesis_state,
            **encode_options,
        )
    except RunCancelled as exc:
        raise RustMeshCancellationError(
            "Mesh texture preparation was cancelled"
        ) from exc
    except Exception as exc:
        # Retain the direct DDS for this owner/channel when the
        # authoritative generated image cannot be encoded.
        _record_rust_material_synthesis_diagnostic(
            synthesis_state,
            "generated_channel_encode_failed",
            lod_index=lod_index,
            submesh_index=submesh_index,
            detail=f"{encode_channel}: {type(exc).__name__}: {exc}",
        )
        return None
    encoded_cache[cache_key] = encoded
    return encoded


def _apply_synthesized_material_roles(
    lod_index, submesh_index, submeshes, protected_keys, skin_surface_contract, generated_channels,
    resolved_channels, layered_normal_is_authoritative, runtime_skin_detail, synthesis_root, synthesis_state,
    base_alpha_mode, expected_root_identity, stop_event, encoded_cache, cancellation_event, overrides,
    applied_roles, budget=None,
):
    for role, channel_candidates, encode_channel in _RUST_SYNTHESIZED_TEXTURE_ROLES:
        override_key = (lod_index, submesh_index, role)
        if override_key in protected_keys:
            continue
        if role in _RUST_SYNTHESIZED_SCALAR_ROLES and skin_surface_contract:
            # SkinnedMeshSkin `_sp` is not an equipment surface map:
            # R is subsurface response, G is direct roughness, and B is
            # not metalness.  Keep the exact owner-bound packed DDS for
            # Rust's dedicated skin path rather than replacing it with
            # compiler-derived single-channel approximations.
            continue
        if (
            role in _RUST_PACKED_SURFACE_COMPONENT_ROLES
            and (lod_index, submesh_index, "material") in protected_keys
        ):
            # The shared material combiner already supplied exact packed G/B
            # roughness/metalness for this owner.  Separate maps would
            # override those baked channels in the Rust shader.
            continue
        source_channel = next(
            (
                channel
                for channel in channel_candidates
                if channel in generated_channels
                and str(resolved_channels.get(channel, "") or "").strip()
            ),
            "",
        )
        direct_attributes = next(
            (
                attributes
                for direct_role, attributes in _TEXTURE_RESOURCE_SPECS
                if direct_role == role
            ),
            (),
        )
        direct_path = (
            _first_texture_resource_dds_path(
                submeshes[submesh_index],
                role,
                direct_attributes,
            )
            if direct_attributes
            else None
        )
        generated_is_renderer_ready = bool(
            source_channel
            and (
                role
                in {
                    "base_color",
                    "roughness",
                    "metalness",
                    "occlusion",
                    "specular",
                    "height",
                    "emissive",
                }
                or (
                    role == "normal"
                    and layered_normal_is_authoritative
                    and not runtime_skin_detail
                )
            )
        )
        if direct_path is not None and not generated_is_renderer_ready:
            # A conserved generated base/surface/emissive/height channel
            # is the complete PAC material result and therefore outranks
            # any individual dye, overlay, mask, or source-map ingredient.
            # Normal only wins when the compiler explicitly proves it
            # combined authored normal layers; runtime skin detail stays
            # separate for Rust's dedicated skin path.
            continue
        if not source_channel:
            continue
        source = Path(
            str(resolved_channels.get(source_channel, "") or "")
        )
        try:
            source = source.resolve(strict=True)
        except OSError:
            _record_rust_material_synthesis_diagnostic(
                synthesis_state,
                "generated_channel_missing",
                lod_index=lod_index,
                submesh_index=submesh_index,
                detail=source_channel,
            )
            continue
        if source != synthesis_root and synthesis_root not in source.parents:
            _record_rust_material_synthesis_diagnostic(
                synthesis_state,
                "generated_channel_outside_owned_root",
                lod_index=lod_index,
                submesh_index=submesh_index,
                detail=source_channel,
            )
            continue
        luminance_guard_metrics: dict[str, float] | None = None
        if role == "base_color":
            direct_base = _first_texture_resource_dds_path(
                submeshes[submesh_index],
                role,
                _TEXTURE_RESOURCE_SPECS[0][1],
            )
            if direct_base is not None:
                source, luminance_guard_metrics = (
                    _guard_synthesized_base_against_direct(
                        source,
                        direct_base,
                        synthesis_root,
                        alpha_mode=base_alpha_mode,
                        owner_submesh=submeshes[submesh_index],
                        lod_index=lod_index,
                        submesh_index=submesh_index,
                        expected_root_identity=expected_root_identity,
                        stop_event=stop_event,
                    )
                )
        cache_key = (str(source), encode_channel)
        encoded = encoded_cache.get(cache_key)
        if encoded is None and budget is not None and not budget.admit_encode(source):
            # The direct DDS for this role stays authoritative.
            _record_rust_material_synthesis_budget_skip(
                synthesis_state,
                lod_index=lod_index,
                submesh_index=submesh_index,
                detail=f"{encode_channel} encoding would exceed the 768 MiB aggregate limit",
            )
            continue
        if encoded is None:
            encoded = _encode_generated_material_channel(
                source, role, encode_channel, synthesis_root, lod_index, submesh_index, cancellation_event,
                synthesis_state, encoded_cache, cache_key,
            )
            if encoded is None:
                continue
        if override_key not in overrides:
            synthesis_state.generated_binding_count += 1
        overrides[override_key] = encoded
        applied_roles.add(role)
        if luminance_guard_metrics is not None:
            _record_rust_material_luminance_guard(
                synthesis_state,
                lod_index=lod_index,
                submesh_index=submesh_index,
                **luminance_guard_metrics,
            )


def _validated_synthesized_material_row(row, lod_index, submesh_index, submeshes, synthesis_state, protected_keys, overrides):
    if not isinstance(row, Mapping):
        _record_rust_material_synthesis_diagnostic(
            synthesis_state,
            "compiler_manifest_invalid",
            lod_index=lod_index,
            submesh_index=submesh_index,
            detail="canonical material compiler returned an invalid submesh row",
        )
        _clear_rust_material_synthesis_results(synthesis_state)
        return {}
    synthesis = row.get("material_synthesis", {})
    resolved_channels = row.get("resolved_channels", {})
    if not isinstance(synthesis, Mapping) or not isinstance(
        resolved_channels,
        Mapping,
    ):
        _record_rust_material_synthesis_diagnostic(
            synthesis_state,
            "compiler_manifest_invalid",
            lod_index=lod_index,
            submesh_index=submesh_index,
            detail="canonical material compiler returned invalid channel metadata",
        )
        _clear_rust_material_synthesis_results(synthesis_state)
        return {}
    generated_value = synthesis.get("generated_channels", ())
    if not isinstance(generated_value, Sequence) or isinstance(
        generated_value,
        (str, bytes),
    ):
        _record_rust_material_synthesis_diagnostic(
            synthesis_state,
            "compiler_manifest_invalid",
            lod_index=lod_index,
            submesh_index=submesh_index,
            detail="canonical material compiler returned an invalid generated-channel list",
        )
        _clear_rust_material_synthesis_results(synthesis_state)
        return {}
    generated_channels = {
        str(value or "").strip().casefold()
        for value in generated_value
        if str(value or "").strip()
    }
    synthesis_notes_value = synthesis.get("notes", ())
    synthesis_notes = (
        {
            str(value or "").strip().casefold()
            for value in synthesis_notes_value
            if str(value or "").strip()
        }
        if isinstance(synthesis_notes_value, Sequence)
        and not isinstance(synthesis_notes_value, (str, bytes))
        else set()
    )
    layered_normal_is_authoritative = any(
        note.startswith("normal layers synthesized:")
        for note in synthesis_notes
    )
    source_submesh = submeshes[submesh_index]
    runtime_skin_detail = _rust_has_available_runtime_skin_detail(
        source_submesh
    )
    skin_surface_contract = (
        normalize_shader_family(row.get("shader_family", "")) == "skin"
        or _rust_has_exact_skin_category_evidence(
            source_submesh,
            "skin",
        )
    )
    if len(generated_channels) > 32:
        _record_rust_material_synthesis_diagnostic(
            synthesis_state,
            "compiler_manifest_invalid",
            lod_index=lod_index,
            submesh_index=submesh_index,
            detail="canonical material compiler exceeded the generated-channel limit",
        )
        _clear_rust_material_synthesis_results(synthesis_state)
        return {}
    conservation = row.get("binding_conservation", {})
    cross_owner_bindings = (
        conservation.get("cross_owner_bindings", ())
        if isinstance(conservation, Mapping)
        else ()
    )
    layer_as_base_bindings = (
        conservation.get("layer_as_base_bindings", ())
        if isinstance(conservation, Mapping)
        else ()
    )
    owner_bindings_conserved = bool(
        isinstance(conservation, Mapping)
        and conservation.get("conserved") is True
        and isinstance(cross_owner_bindings, Sequence)
        and not isinstance(cross_owner_bindings, (str, bytes, bytearray))
        and not cross_owner_bindings
        and isinstance(layer_as_base_bindings, Sequence)
        and not isinstance(layer_as_base_bindings, (str, bytes, bytearray))
        and not layer_as_base_bindings
    )
    if generated_channels and not owner_bindings_conserved:
        direct_fallbacks = _rust_exact_direct_fallback_overrides(
            row,
            source_submesh,
            lod_index=lod_index,
            submesh_index=submesh_index,
            protected_keys=protected_keys,
            applied_roles=set(),
        )
        for override_key, direct_path in direct_fallbacks.items():
            overrides.setdefault(override_key, direct_path)
        _record_rust_material_synthesis_diagnostic(
            synthesis_state,
            "compiler_owner_conservation_failed",
            lod_index=lod_index,
            submesh_index=submesh_index,
            detail=(
                "generated PAC channels were rejected because their exact material owner was not conserved"
            ),
        )
        return None
    failure_detail = synthesis.get("failure")
    skipped_detail = synthesis.get("skipped")
    if (
        bool(synthesis.get("attempted", False))
        and not bool(synthesis.get("succeeded", False))
        and (failure_detail or skipped_detail)
    ):
        detail = failure_detail or skipped_detail
        _record_rust_material_synthesis_diagnostic(
            synthesis_state,
            "compiler_fallback",
            lod_index=lod_index,
            submesh_index=submesh_index,
            detail=detail,
        )
    if skipped_detail == MATERIAL_SYNTHESIS_BUDGET_SKIPPED:
        _record_rust_material_synthesis_budget_skip(
            synthesis_state,
            lod_index=lod_index,
            submesh_index=submesh_index,
            detail="material synthesis would exceed the 768 MiB aggregate limit",
        )
    return resolved_channels, generated_channels, layered_normal_is_authoritative, source_submesh, runtime_skin_detail, skin_surface_contract


_RUST_SYNTHESIS_WORKING_BYTES = 512 * 1024 * 1024


def _material_synthesis_working_bytes(submesh: object) -> int:
    """Conservative admission estimate, never a substitute for payload validation."""
    paths = {
        path for value in tuple(getattr(submesh, "preview_material_texture_inputs", ()) or ())
        if (path := _material_input_dds_path(value)) is not None
    }
    if not paths:
        return _RUST_SYNTHESIS_WORKING_BYTES
    source_bytes = 0
    largest_output = 0
    for path in paths:
        try:
            with path.open("rb") as stream:
                header = stream.read(20)
            if len(header) != 20 or header[:4] != b"DDS ":
                return _RUST_SYNTHESIS_WORKING_BYTES
            height, width = struct.unpack_from("<II", header, 12)
            if not width or not height:
                return _RUST_SYNTHESIS_WORKING_BYTES
        except (OSError, ValueError):
            return _RUST_SYNTHESIS_WORKING_BYTES
        source_bytes += width * height * 4
        cap = _synthesis_max_dimension()
        largest_output = max(largest_output, min(width, cap) * min(height, cap))
    # Include RGBA/float source copies, composition intermediates and encode scratch.
    return source_bytes * 4 + largest_output * 64


def _merge_material_synthesis_state(
    target: _RustMaterialSynthesisState,
    source: _RustMaterialSynthesisState,
    lod_index: int,
    submesh_indices: Sequence[int],
) -> None:
    """Fold one job's state in, mapping its local submesh indices to the mesh's."""

    def owner(local_index: object) -> int:
        try:
            return int(submesh_indices[int(local_index)])
        except (IndexError, TypeError, ValueError):
            return int(submesh_indices[0])

    target.attempted |= source.attempted
    target.generated_binding_count += source.generated_binding_count
    target.luminance_guard_count += source.luminance_guard_count
    for _lod, local_index in source.budget_skipped:
        target.budget_skipped.add((lod_index, owner(local_index)))
    for (_lod, local_index), overrides in source.presentation_overrides.items():
        target.presentation_overrides.setdefault((lod_index, owner(local_index)), {}).update(overrides)
    for name, dropped in (
        ("diagnostics", "dropped_diagnostic_count"),
        ("luminance_guard_adjustments", "dropped_luminance_guard_count"),
    ):
        rows = getattr(target, name)
        dropped_count = getattr(source, dropped)
        for row in getattr(source, name):
            if len(rows) >= _RUST_MATERIAL_SYNTHESIS_DIAGNOSTIC_LIMIT:
                dropped_count += 1
                continue
            remapped = dict(row, lod_index=lod_index)
            if "submesh_index" in row:
                remapped["submesh_index"] = owner(row["submesh_index"])
            rows.append(remapped)
        setattr(target, dropped, getattr(target, dropped) + dropped_count)


def _discard_over_budget_material_synthesis(
    state: _RustMaterialSynthesisState,
    owners,
) -> dict[tuple[int, int, str], Path]:
    """Admission's estimate fell short: publish none of the oversized tree."""

    for lod_index, submesh_index in owners:
        _record_rust_material_synthesis_budget_skip(
            state,
            lod_index=lod_index,
            submesh_index=submesh_index,
            detail="material synthesis exceeded the 768 MiB aggregate limit",
        )
    _clear_rust_material_synthesis_results(state)
    return {}


def _mesh_synthesized_texture_overrides(
    mesh: ParsedMesh,
    synthesis_root: Path,
    *,
    expected_root_identity: tuple[int, int],
    stop_event: threading.Event | None,
    synthesis_state: _RustMaterialSynthesisState,
    protected_keys: frozenset[tuple[int, int, str]] = frozenset(),
    bake_layers_at_canvas: bool = False,
) -> dict[tuple[int, int, str], Path]:
    """Prepare independent materials in bounded batches, retaining owner order."""
    lods = _mesh_lods(mesh)
    # The canonical compiler reuses synthesis within one compile for repeated
    # material names, so parts sharing a name in a LOD form one job; distinct
    # materials still run in parallel.
    grouped: dict[tuple[int, str], list[tuple[int, int, object]]] = {}
    for lod_index, submeshes in enumerate(lods):
        for submesh_index, submesh in enumerate(submeshes):
            if _submesh_has_material_synthesis_inputs(submesh):
                name = str(getattr(submesh, "material", "") or getattr(submesh, "name", "") or "")
                grouped.setdefault((lod_index, name), []).append((lod_index, submesh_index, submesh))
    jobs = list(grouped.values())
    budget = _RustMaterialSynthesisBudget(synthesis_root, synthesis_state)
    if len(jobs) < 2:
        return _mesh_synthesized_texture_overrides_serial(
            mesh, synthesis_root, expected_root_identity=expected_root_identity,
            stop_event=stop_event, synthesis_state=synthesis_state, protected_keys=protected_keys,
            budget=budget, bake_layers_at_canvas=bake_layers_at_canvas,
        )
    _raise_if_texture_copy_cancelled(stop_event)
    _validate_rust_material_synthesis_tree(synthesis_root, expected_root_identity)
    batch = _RustMaterialSynthesisBatch(synthesis_state, stop_event)
    overrides: dict[tuple[int, int, str], Path] = {}

    def prepare(index: int, solo: bool):
        members = jobs[index]
        lod_index = members[0][0]
        local_state = _RustMaterialSynthesisState(encoding_order=(batch, index))
        try:
            _raise_if_texture_copy_cancelled(batch)
            # Geometry and immutable source bindings are read-only. Copy only the
            # metadata whose local index the canonical compiler needs to change.
            from cdmw.services.mesh_dotnet_material_bindings import _dotnet_pac_material_owner_slot_index
            parts = []
            for local_index, (_lod, submesh_index, submesh) in enumerate(members):
                part = copy.copy(submesh)
                part.preview_pac_material_owner_slot_index = _dotnet_pac_material_owner_slot_index(submesh, submesh_index)
                part.submesh_index = local_index
                parts.append(part)
            snapshot = copy.copy(mesh)
            snapshot.submeshes = parts
            snapshot.lod_levels = []
            owners = {submesh_index: local_index for local_index, (_lod, submesh_index, _part) in enumerate(members)}
            root = synthesis_root / f"material-{index:04d}"
            root.mkdir()
            local = _mesh_synthesized_texture_overrides_serial(
                snapshot, root, expected_root_identity=_session_root_identity(root),
                stop_event=batch, synthesis_state=local_state,
                protected_keys=frozenset((0, owners[owner], role) for lod, owner, role in protected_keys
                                         if lod == lod_index and owner in owners),
                # A job running alone admits its materials one at a time.
                budget=budget if solo else None,
                bake_layers_at_canvas=bake_layers_at_canvas,
            )
            return local, local_state
        finally:
            batch.finish(index)

    # Keep a maximum of four jobs live, including completed results waiting for
    # their turn. Large/unknown sources use the existing serial memory envelope.
    try:
        with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1),
                                thread_name_prefix="cdmw-material") as executor:
            try:
                first = 0
                while first < len(jobs):
                    indices: list[int] = []
                    solo = False
                    working_bytes = 0
                    cursor = first
                    while cursor < len(jobs) and len(indices) < 4:
                        members = jobs[cursor]
                        estimate = max(_material_synthesis_working_bytes(part) for _lod, _index, part in members)
                        if indices and working_bytes + estimate > _RUST_SYNTHESIS_WORKING_BYTES:
                            break
                        if not budget.admit_parts(tuple(part for _lod, _index, part in members)):
                            if not indices:
                                # Too large to reserve whole: compose it alone,
                                # admitting each material against measured bytes.
                                indices.append(cursor)
                                cursor += 1
                                solo = True
                            # Otherwise retry once this batch's real output has
                            # been measured and its allowances released.
                            break
                        working_bytes += estimate
                        indices.append(cursor)
                        cursor += 1
                    futures = [executor.submit(prepare, index, solo) for index in indices]
                    for index, future in zip(indices, futures):
                        local, local_state = future.result()
                        _raise_if_texture_copy_cancelled(stop_event)
                        members = jobs[index]
                        lod_index = members[0][0]
                        submesh_indices = [submesh_index for _lod, submesh_index, _part in members]
                        _merge_material_synthesis_state(synthesis_state, local_state, lod_index, submesh_indices)
                        if any(row.get("code") in {"compiler_failed", "compiler_manifest_invalid"}
                               for row in local_state.diagnostics):
                            batch.cancel()
                            _clear_rust_material_synthesis_results(synthesis_state)
                            return {}
                        overrides.update({(lod_index, submesh_indices[local_index], role): path
                                          for (_, local_index, role), path in local.items()})
                    try:
                        _validate_rust_material_synthesis_tree(synthesis_root, expected_root_identity)
                    except _RustMaterialSynthesisBudgetError:
                        return _discard_over_budget_material_synthesis(
                            synthesis_state,
                            ((lod, owner) for members in jobs for lod, owner, _part in members),
                        )
                    budget.settle()
                    first = cursor
            finally:
                # Wake jobs waiting for budget ownership before the executor joins.
                batch.cancel()
    except RunCancelled as exc:
        raise RustMeshCancellationError("Mesh texture preparation was cancelled") from exc
    return overrides


def _mesh_synthesized_texture_overrides_serial(
    mesh: ParsedMesh,
    synthesis_root: Path,
    *,
    expected_root_identity: tuple[int, int],
    stop_event: threading.Event | None,
    synthesis_state: _RustMaterialSynthesisState,
    protected_keys: frozenset[tuple[int, int, str]] = frozenset(),
    budget: _RustMaterialSynthesisBudget | None = None,
    bake_layers_at_canvas: bool = False,
) -> dict[tuple[int, int, str], Path]:
    """Compile authoritative PAC graphs and encode only renderer-safe channels.

    The canonical .NET compiler owns PAC layer/tint interpretation.  Rust's
    protocol accepts DDS resources, so authoritative generated images are
    encoded into this disposable owned tree and copied into the session by the
    normal hashed texture publisher.  Rust samples the canonical scalar maps
    through dedicated linear roughness, metalness, occlusion, and specular
    slots; skin keeps its exact packed ``_sp`` response instead.

    With a ``budget``, materials and encodes that would outgrow the tree's
    aggregate limit are skipped and keep their direct DDS.
    """

    if not _mesh_has_material_synthesis_inputs(mesh):
        return {}
    cancellation_event = stop_event or threading.Event()
    overrides: dict[tuple[int, int, str], Path] = {}
    encoded_cache: dict[tuple[str, str], Path] = {}
    for lod_index, submeshes in enumerate(_mesh_lods(mesh)):
        if not any(_submesh_has_material_synthesis_inputs(submesh) for submesh in submeshes):
            continue
        synthesis_state.attempted = True
        _raise_if_texture_copy_cancelled(stop_event)
        package_dir = synthesis_root / f"lod-{lod_index:04d}"
        requested_channels_by_submesh: dict[int, frozenset[str]] = {}
        for submesh_index, submesh in enumerate(submeshes):
            if not _submesh_has_material_synthesis_inputs(submesh):
                requested_channels_by_submesh[submesh_index] = frozenset()
                continue
            requested_channels = set(_RUST_SYNTHESIS_OUTPUT_CHANNELS)
            if (lod_index, submesh_index, "base_color") in protected_keys:
                requested_channels.discard("base")
            if (lod_index, submesh_index, "material") in protected_keys:
                requested_channels.difference_update({"roughness", "metalness"})
            if requested_channels != set(_RUST_SYNTHESIS_OUTPUT_CHANNELS):
                requested_channels_by_submesh[submesh_index] = frozenset(
                    requested_channels
                )

        def admit(index: int, _source: object, submeshes=submeshes) -> bool:
            # The compiler asks before each new material, after the previous
            # one's outputs are on disk.
            return not _submesh_has_material_synthesis_inputs(
                submeshes[index]
            ) or budget.admit_part(submeshes[index], compiled=True)

        try:
            manifest = compile_mesh_dotnet_material_manifest(
                _RustMaterialLodSnapshot(
                    path=str(getattr(mesh, "path", "") or ""),
                    submeshes=tuple(submeshes),
                ),
                sidecar_payload={},
                package_dir=package_dir,
                material_signature=f"cdmw_rust_material_synthesis_v1:lod:{lod_index}",
                role=f"rust_lod_{lod_index}",
                include_resources=True,
                cancelled=cancellation_event.is_set,
                support_map_max_dimension=_synthesis_max_dimension(),
                requested_synthesis_channels_by_submesh=(
                    requested_channels_by_submesh or None
                ),
                synthesis_admission=admit if budget is not None else None,
                # Only resolved channels are read below; per-layer maps and
                # packaged copies would just occupy the aggregate limit.
                resolved_outputs_only=True,
                bake_layers_at_canvas=bake_layers_at_canvas,
            )
        except RunCancelled as exc:
            raise RustMeshCancellationError(
                "Mesh texture preparation was cancelled"
            ) from exc
        except Exception as exc:
            # Material synthesis is preview enhancement.  A compiler failure
            # must not prevent Rust from opening when the direct DDS bindings
            # remain usable; cancellation is the sole abort path above.
            _record_rust_material_synthesis_diagnostic(
                synthesis_state,
                "compiler_failed",
                lod_index=lod_index,
                detail=f"{type(exc).__name__}: {exc}",
            )
            _clear_rust_material_synthesis_results(synthesis_state)
            return {}
        _raise_if_texture_copy_cancelled(stop_event)
        rows = manifest.get("submeshes", ()) if isinstance(manifest, Mapping) else ()
        if (
            not isinstance(rows, Sequence)
            or isinstance(rows, (str, bytes))
            or len(rows) != len(submeshes)
        ):
            _record_rust_material_synthesis_diagnostic(
                synthesis_state,
                "compiler_manifest_invalid",
                lod_index=lod_index,
                detail="canonical material compiler returned an invalid submesh list",
            )
            _clear_rust_material_synthesis_results(synthesis_state)
            return {}
        for submesh_index, row in enumerate(rows):
            row_state = _validated_synthesized_material_row(row, lod_index, submesh_index, submeshes, synthesis_state, protected_keys, overrides)
            if row_state == {}:
                return {}
            if row_state is None:
                continue
            resolved_channels, generated_channels, layered_normal_is_authoritative, source_submesh, runtime_skin_detail, skin_surface_contract = row_state
            applied_roles: set[str] = set()
            base_presentation = _rust_generated_presentation_overrides(
                row,
                {"base_color"},
            )
            base_alpha_mode = str(
                base_presentation.get("alpha_mode", "") or ""
            )
            _apply_synthesized_material_roles(lod_index, submesh_index, submeshes, protected_keys, skin_surface_contract, generated_channels, resolved_channels, layered_normal_is_authoritative, runtime_skin_detail, synthesis_root, synthesis_state, base_alpha_mode, expected_root_identity, stop_event, encoded_cache, cancellation_event, overrides, applied_roles, budget)
            direct_fallbacks = _rust_exact_direct_fallback_overrides(
                row,
                source_submesh,
                lod_index=lod_index,
                submesh_index=submesh_index,
                protected_keys=protected_keys,
                applied_roles=applied_roles,
            )
            for override_key, direct_path in direct_fallbacks.items():
                overrides.setdefault(override_key, direct_path)
            presentation_overrides = _rust_generated_presentation_overrides(
                row,
                applied_roles,
            )
            if presentation_overrides:
                synthesis_state.presentation_overrides.setdefault(
                    (lod_index, submesh_index), {}
                ).update(presentation_overrides)
        if budget is not None:
            budget.settle()
    try:
        _validate_rust_material_synthesis_tree(
            synthesis_root,
            expected_root_identity,
        )
    except _RustMaterialSynthesisBudgetError:
        return _discard_over_budget_material_synthesis(
            synthesis_state,
            (
                (lod_index, submesh_index)
                for lod_index, submeshes in enumerate(_mesh_lods(mesh))
                for submesh_index, submesh in enumerate(submeshes)
                if _submesh_has_material_synthesis_inputs(submesh)
            ),
        )
    return overrides


def _mesh_material_synthesis_context(
    root: Path,
    mesh: ParsedMesh,
    *,
    has_layer_manifest: bool,
    enabled: bool,
):
    if not enabled or not (_mesh_has_material_synthesis_inputs(mesh) or has_layer_manifest):
        return nullcontext(None)
    return tempfile.TemporaryDirectory(
        prefix="cdmw-rust-material-synthesis-",
        dir=root.parent,
    )


def _publish_rust_texture_resources(root, bindings, sources, stop_event, expected_root_identity):
    """Copy the bound textures into the session, whole-block sized for the renderer."""
    with _aligned_preview_sources(root, sources, bindings, stop_event) as prepared:
        return _copy_rust_texture_resources(root, bindings, prepared, stop_event, expected_root_identity)


def _copy_rust_texture_resources(root, bindings, sources, stop_event, expected_root_identity):
    entry_count, aggregate_bytes = _validate_owned_session_tree(
        root,
        expected_root_identity,
    )
    initial_entry_count = entry_count
    initial_aggregate_bytes = aggregate_bytes
    # Refit adds material generations to an existing session. Never overwrite
    # payloads still referenced by the initial scene or an Undo generation.
    first_file_index = 1 + max(
        (int(path.name.split("-", 2)[1]) for path in filesystem_path(root).iterdir()
         if _TEXTURE_FILE_RE.fullmatch(path.name)),
        default=-1,
    )
    if first_file_index + len(sources) > 10_000:
        raise RustMeshProtocolError("Mesh session texture payload limit reached")
    jobs = []
    for file_index, path_text in enumerate(sorted(sources, key=str.casefold), start=first_file_index):
        _raise_if_texture_copy_cancelled(stop_event)
        if entry_count + 1 > _SESSION_MAX_ENTRIES:
            raise RustMeshProtocolError(
                "Mesh session contains too many owned entries"
            )
        source = sources[path_text]
        try:
            source_stat = filesystem_path(source).stat()
        except OSError as exc:
            raise RustMeshProtocolError(
                f"Mesh could not inspect resolved texture {source.name}: {exc}"
            ) from exc
        size = source_stat.st_size
        if size <= 0 or size > _TEXTURE_MAX_FILE_BYTES:
            raise RustMeshProtocolError(
                f"Mesh texture payload is outside the 512 MiB file limit: {source.name}"
            )
        if aggregate_bytes + size > _SESSION_MAX_TOTAL_BYTES:
            raise RustMeshProtocolError("Mesh texture payload exceeds the 768 MiB aggregate limit")
        identity = (source_stat.st_dev, source_stat.st_ino, size, source_stat.st_mtime_ns)
        jobs.append((file_index, path_text, source, identity, aggregate_bytes))
        entry_count += 1
        aggregate_bytes += size

    abort = threading.Event()
    copy_stop = SimpleNamespace(
        is_set=lambda: abort.is_set() or bool(stop_event and stop_event.is_set())
    )

    def copy_source(job):
        file_index, _path_text, source, identity, bytes_before = job
        return _atomic_copy_texture_payload(
            root,
            source,
            file_index,
            expected_root_identity=expected_root_identity,
            aggregate_bytes_before=bytes_before,
            stop_event=copy_stop,
            expected_source_identity=identity,
        )

    file_references: dict[str, dict[str, object]] = {}
    if len(jobs) <= 1:
        for job in jobs:
            file_references[job[1]] = copy_source(job)
    else:
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="cdmw-texture-copy") as pool:
            for start in range(0, len(jobs), 4):
                batch = jobs[start : start + 4]
                futures = [pool.submit(copy_source, job) for job in batch]
                try:
                    for job, future in zip(batch, futures):
                        file_references[job[1]] = future.result()
                except BaseException:
                    abort.set()
                    for future in futures:
                        future.cancel()
                    raise  # The pool joins before any caller cleans its output.

    final_entry_count, final_aggregate_bytes = _validate_owned_session_tree(
        root,
        expected_root_identity,
    )
    if (
        final_entry_count != initial_entry_count + len(file_references)
        or final_aggregate_bytes
        != initial_aggregate_bytes
        + sum(
            int(reference["byte_length"])
            for reference in file_references.values()
        )
    ):
        raise RustMeshProtocolError(
            "Mesh session changed while texture payloads were being packaged"
        )

    resources: list[dict[str, object]] = []
    for (path_text, role), ownership in sorted(
        bindings.items(),
        key=lambda item: (item[0][1], item[0][0].casefold()),
    ):
        resources.append(
            {
                "label": sources[path_text].name,
                "role": role,
                "file": dict(file_references[path_text]),
                "material_indices_by_lod": [
                    sorted(indices) for indices in ownership
                ],
            }
        )
    return resources


@contextmanager
def _aligned_preview_sources(
    root: Path,
    sources: Mapping[str, Path],
    bindings: Mapping[tuple[str, str], list[set[int]]],
    stop_event: threading.Event | None,
):
    """Stage only direct BC textures that the renderer cannot upload as-is."""
    from cdmw.core.dds_native import inspect_dds_native_path
    from cdmw.domain.textures.output import material_dds_size
    from cdmw.services.material_authority_resource_service import _encode_owned_dds

    with ExitStack() as stack:
        staging = None
        prepared = dict(sources)
        channels = {role: channel for role, _, channel in _RUST_SYNTHESIZED_TEXTURE_ROLES}
        source_channels = {key: channels.get(role, role) for key, role in bindings}
        for index, (key, source) in enumerate(sources.items()):
            _raise_if_texture_copy_cancelled(stop_event)
            info = inspect_dds_native_path(filesystem_path(source))
            if info.reason or not info.supported_compressed:
                continue
            size = (info.width, info.height)
            if material_dds_size(*size, info.format_name) == size:
                continue
            # Keep the original key, label and ownership, including shared maps.
            if staging is None:
                staging = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=root.parent, prefix="cdmw-dds-")))
            target = staging / str(index) / source.name
            target.parent.mkdir()
            _encode_owned_dds(
                source, target, source_channels[key], stop_event or threading.Event(),
                bc7_quick=True, preserve_dds_format=True,
            )
            prepared[key] = target
        yield prepared


def _mesh_texture_payloads(
    root: Path,
    mesh: ParsedMesh,
    *,
    expected_root_identity: tuple[int, int],
    stop_event: threading.Event | None = None,
    synthesis_state: _RustMaterialSynthesisState | None = None,
    material_package_path: object = "",
    preview_texture_overrides: Mapping[tuple[int, int, str], Path] | None = None,
    enable_material_synthesis: bool = True,
    bake_layers_at_canvas: bool = False,
) -> list[dict[str, object]]:
    lods = _mesh_lods(mesh)
    material_synthesis = synthesis_state or _RustMaterialSynthesisState()
    package_root, _package_reason = _rust_material_package_root(
        material_package_path
    )
    package_presentations: dict[tuple[int, int], dict[str, object]] = {}
    if package_root is not None:
        package_presentations = _rust_material_package_presentation_overrides(
            mesh,
            package_root,
            stop_event=stop_event,
        )
        for key, values in package_presentations.items():
            material_synthesis.presentation_overrides.setdefault(key, {}).update(
                values
            )
    has_layer_manifest = bool(
        package_root is not None
        and (package_root / "net_materials.json").is_file()
    )
    synthesis_context = _mesh_material_synthesis_context(
        root,
        mesh,
        has_layer_manifest=has_layer_manifest,
        enabled=enable_material_synthesis,
    )
    with synthesis_context as synthesis_temporary:
        synthesized: dict[tuple[int, int, str], Path] = dict(
            preview_texture_overrides or {}
        )
        if synthesis_temporary is not None:
            synthesis_root = Path(synthesis_temporary).resolve()
            synthesis_identity = _session_root_identity(synthesis_root)
            with _pinned_session_root(synthesis_root, synthesis_identity):
                # Rust preparation is self-contained. The complete PAC/PAC_XML
                # graph and shared CDMW material combiner retain dye colours,
                # layer ordering, masks, and material response without launching
                # a hidden renderer process.
                canonical = _mesh_synthesized_texture_overrides(
                    mesh,
                    synthesis_root,
                    expected_root_identity=synthesis_identity,
                    stop_event=stop_event,
                    synthesis_state=material_synthesis,
                    protected_keys=frozenset(),
                    bake_layers_at_canvas=bake_layers_at_canvas,
                )
                synthesized.update(canonical)
                generated_binding_count = 0
                for path in synthesized.values():
                    try:
                        if path.resolve().is_relative_to(synthesis_root):
                            generated_binding_count += 1
                    except (OSError, RuntimeError, ValueError):
                        continue
                material_synthesis.generated_binding_count = generated_binding_count

        # Compiler failures clear their own partial overrides.  Restore the
        # independently validated package presentation afterward, while
        # retaining any exact exporter result for the same field.
        for key, values in package_presentations.items():
            current = dict(material_synthesis.presentation_overrides.get(key, {}))
            material_synthesis.presentation_overrides[key] = {
                **values,
                **current,
            }

        bindings: dict[tuple[str, str], list[set[int]]] = {}
        sources: dict[str, Path] = {}
        from cdmw.services.shader_controls_preview import authored_veil_layer_textures
        for lod_index, submeshes in enumerate(lods):
            for submesh_index, submesh in enumerate(submeshes):
                resolved_roles: set[str] = set()
                # An archive Ver2 net veil: the renderer adds the detail height
                # (sampled with the layer's own UV) to the wrapper's own height
                # map, so neither comes from a composed map.
                veil_height, veil_detail = authored_veil_layer_textures(submesh)
                veil_paths = {
                    role: path
                    for role, item in (("height", veil_height), ("shader_mask", veil_detail))
                    if item is not None and (path := _material_input_dds_path(item)) is not None
                }
                if "shader_mask" in veil_paths and not any(
                    _material_input_texture_role(item) == "shader_mask"
                    for item in getattr(submesh, "preview_material_texture_inputs", ()) or ()
                ):
                    path = veil_paths["shader_mask"]
                    sources[str(path)] = path
                    bindings.setdefault((str(path), "shader_mask"), [set() for _ in lods])[lod_index].add(submesh_index)
                    resolved_roles.add("shader_mask")
                for role, attributes in _TEXTURE_RESOURCE_SPECS:
                    path = synthesized.get((lod_index, submesh_index, role))
                    if role == "height" and "shader_mask" in veil_paths and "height" in veil_paths:
                        path = veil_paths["height"]
                    if path is None:
                        path = _first_texture_resource_dds_path(
                            submesh,
                            role,
                            attributes,
                        )
                    if path is None:
                        continue
                    key = (str(path), role)
                    sources[str(path)] = path
                    ownership = bindings.setdefault(key, [set() for _ in lods])
                    ownership[lod_index].add(submesh_index)
                    resolved_roles.add(role)
                for role in sorted(_RUST_SYNTHESIZED_SCALAR_ROLES):
                    path = synthesized.get((lod_index, submesh_index, role))
                    if path is None:
                        continue
                    key = (str(path), role)
                    sources[str(path)] = path
                    ownership = bindings.setdefault(key, [set() for _ in lods])
                    ownership[lod_index].add(submesh_index)
                    resolved_roles.add(role)
                for item in tuple(
                    getattr(submesh, "preview_material_texture_inputs", ()) or ()
                ):
                    role = _material_input_texture_role(item)
                    if not role or role in resolved_roles:
                        continue
                    if not _material_input_is_renderer_role_eligible(
                        submesh,
                        item,
                        role,
                    ):
                        continue
                    if (
                        role in {"roughness", "metalness"}
                        and (lod_index, submesh_index, "material") in synthesized
                    ):
                        # The exact packed surface already owns G/B for
                        # this part.  Publishing raw scalar guesses as separate
                        # roles would overwrite those authoritative channels in
                        # the Rust shader.
                        continue
                    path = _material_input_dds_path(item) if role else None
                    if path is None:
                        continue
                    key = (str(path), role)
                    sources[str(path)] = path
                    ownership = bindings.setdefault(key, [set() for _ in lods])
                    ownership[lod_index].add(submesh_index)
                    resolved_roles.add(role)

        return _publish_rust_texture_resources(root, bindings, sources, stop_event, expected_root_identity)


@dataclass(frozen=True, slots=True)
class _RustMaterialLodSnapshot:
    """Minimal mesh-shaped view used by the shared material-state translator."""

    path: str
    submeshes: tuple[object, ...]


def _rust_material_optional_scalar(
    parameters: Mapping[str, object],
    *names: str,
    minimum: float,
    maximum: float,
) -> float | None:
    for name in names:
        if name not in parameters:
            continue
        try:
            value = float(parameters[name])
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(value):
            return None
        return max(minimum, min(maximum, value))
    return None


def _rust_material_optional_color(
    parameters: Mapping[str, object],
    name: str,
) -> list[float] | None:
    raw = parameters.get(name)
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)) or len(raw) < 3:
        return None
    values: list[float] = []
    for item in raw[:3]:
        try:
            value = float(item)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(value):
            return None
        values.append(max(0.0, min(2.0, value)))
    return values


_RUST_SURFACE_PROFILE_FINISHES = frozenset(
    {"unspecified", "polished", "satin", "matte", "rough"}
)
_RUST_SURFACE_PROFILE_STRUCTURES = frozenset(
    {
        "unspecified",
        "smooth",
        "woven",
        "fibrous",
        "grained",
        "porous",
        "crystalline",
        "shell",
    }
)
_RUST_SURFACE_PROFILE_COATINGS = frozenset(
    {"none", "painted", "lacquered", "clearcoat"}
)
_RUST_SURFACE_PROFILE_FACTORS = (
    "roughness",
    "metalness",
    "specular",
    "height_scale",
    "anisotropy",
)
_RUST_SURFACE_PROFILE_AUTHORED_FACTORS = (
    "roughness",
    "metalness",
    "specular",
    "height_scale",
    "anisotropy",
)


def _rust_surface_profile(
    raw_profile: object,
    *,
    material_category: str,
    category_confidence: float,
) -> dict[str, object] | None:
    """Validate the native source-derived profile at the Python/Rust boundary."""

    if not isinstance(raw_profile, Mapping) or not raw_profile:
        return None
    family = str(raw_profile.get("family", "") or "").strip().casefold()
    try:
        family_code = int(raw_profile.get("family_code", -1))
        confidence = float(raw_profile.get("confidence", category_confidence))
    except (TypeError, ValueError, OverflowError) as exc:
        raise RustMeshProtocolError(
            "Preview Core returned an invalid material surface profile"
        ) from exc
    if (
        not is_known_material_category(family)
        or family_code != material_category_code(family)
    ):
        raise RustMeshProtocolError(
            "Preview Core surface-profile family does not match its material category"
        )
    if family != material_category:
        # Preview Core writes the profile for the class it found. This side then
        # raises a weak generic class by name (a part named like hair or fur whose
        # wrapper is missing or unresolved) or by the exact skin graph, and the
        # profile row is not rewritten. Its fallbacks describe the other class,
        # so the part draws without a profile; one such part must not fail the
        # whole package.
        return None
    if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
        raise RustMeshProtocolError(
            "Preview Core surface-profile confidence is outside 0..=1"
        )
    if abs(confidence - category_confidence) > 1.0e-6:
        raise RustMeshProtocolError(
            "Preview Core surface-profile confidence does not match its material category"
        )

    finish = str(raw_profile.get("finish", "") or "").strip().casefold()
    structure = str(raw_profile.get("structure", "") or "").strip().casefold()
    coating = str(raw_profile.get("coating", "") or "").strip().casefold()
    if finish not in _RUST_SURFACE_PROFILE_FINISHES:
        raise RustMeshProtocolError("Preview Core surface-profile finish is invalid")
    if structure not in _RUST_SURFACE_PROFILE_STRUCTURES:
        raise RustMeshProtocolError("Preview Core surface-profile structure is invalid")
    if coating not in _RUST_SURFACE_PROFILE_COATINGS:
        raise RustMeshProtocolError("Preview Core surface-profile coating is invalid")

    evidence = str(raw_profile.get("evidence", "") or "").strip()
    if (
        not evidence
        or len(evidence) > 1024
        or any(character.isprintable() is False for character in evidence)
    ):
        raise RustMeshProtocolError("Preview Core surface-profile evidence is invalid")

    raw_fallbacks = raw_profile.get("fallbacks", {})
    raw_authored = raw_profile.get("authored", {})
    raw_fallback_applied = raw_profile.get("fallback_applied", {})
    if not all(
        isinstance(value, Mapping)
        for value in (raw_fallbacks, raw_authored, raw_fallback_applied)
    ):
        raise RustMeshProtocolError("Preview Core surface-profile factors are invalid")
    fallbacks: dict[str, float] = {}
    for name in _RUST_SURFACE_PROFILE_FACTORS:
        try:
            value = float(raw_fallbacks[name])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise RustMeshProtocolError(
                f"Preview Core surface-profile fallback {name!r} is invalid"
            ) from exc
        if not math.isfinite(value) or not 0.0 <= value <= 1.0:
            raise RustMeshProtocolError(
                f"Preview Core surface-profile fallback {name!r} is outside 0..=1"
            )
        fallbacks[name] = value
    authored = {
        name: bool(raw_authored.get(name, False))
        for name in _RUST_SURFACE_PROFILE_AUTHORED_FACTORS
    }
    fallback_applied = {
        name: bool(raw_fallback_applied.get(name, False))
        for name in _RUST_SURFACE_PROFILE_FACTORS
    }
    if fallbacks["height_scale"] != 0.0 or fallback_applied["height_scale"]:
        raise RustMeshProtocolError(
            "Preview Core surface profile must not supply a height-scale fallback"
        )
    for name in _RUST_SURFACE_PROFILE_AUTHORED_FACTORS:
        if authored[name] and fallback_applied[name]:
            raise RustMeshProtocolError(
                f"Preview Core applied surface-profile fallback {name!r} over authored data"
            )
    return {
        "family": family,
        "family_code": family_code,
        "finish": finish,
        "structure": structure,
        "coating": coating,
        "confidence": confidence,
        "evidence": evidence,
        "fallbacks": fallbacks,
        "authored": authored,
        "fallback_applied": fallback_applied,
    }


def _rust_normalized_parameter_name(value: object) -> str:
    return "".join(
        character
        for character in str(value or "").casefold()
        if character.isalnum()
    )


def _rust_material_parameter_number(value: object) -> float | None:
    raw = getattr(value, "numeric_value", None)
    if raw is None:
        raw = getattr(value, "value", None)
    try:
        number = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


_RUST_HEIGHT_SCALE_PARAMETER_NAMES = (
    "screenspacedisplacementscale",
    "detailscreenspacedisplacementscale",
    "heightintensity",
)


def _rust_exact_authored_height_scale(source: object) -> float | None:
    """Return the owner-scoped PAC displacement strength when it is explicit."""

    material_inputs = tuple(
        getattr(source, "preview_material_texture_inputs", ()) or ()
    )
    for wanted_name in _RUST_HEIGHT_SCALE_PARAMETER_NAMES:
        for item in material_inputs:
            if (
                _material_input_texture_role(item) != "height"
                or not _rust_input_is_strict_exact_owner_binding(source, item)
                or str(
                    getattr(item, "binding_disposition", "") or ""
                ).strip().casefold()
                == "layer_only"
            ):
                continue
            for parameter in tuple(
                getattr(item, "material_parameters", ()) or ()
            ):
                if (
                    _rust_normalized_parameter_name(
                        getattr(parameter, "parameter_name", "")
                    )
                    != wanted_name
                ):
                    continue
                value = _rust_material_parameter_number(parameter)
                if value is not None:
                    return max(0.0, min(1.0, value))

    # Complete PAC/PAC_XML material models also retain the wrapper's exact
    # parameter list on the submesh.  This covers old prepared models whose
    # direct height input predates owner metadata without accepting native
    # package guesses under unrelated parameter names.
    parameters = tuple(getattr(source, "preview_material_parameters", ()) or ())
    for wanted_name in _RUST_HEIGHT_SCALE_PARAMETER_NAMES:
        for parameter in parameters:
            if (
                _rust_normalized_parameter_name(
                    getattr(parameter, "parameter_name", "")
                )
                != wanted_name
            ):
                continue
            value = _rust_material_parameter_number(parameter)
            if value is not None:
                return max(0.0, min(1.0, value))
    return None


def _rust_exact_authored_anisotropy(source: object) -> bool | None:
    """Resolve explicit owner-scoped anisotropy, preserving an authored zero."""

    try:
        owner_slot_index = int(
            getattr(source, "preview_pac_material_owner_slot_index", -1)
        )
    except (TypeError, ValueError, OverflowError):
        owner_slot_index = -1
    material_inputs = tuple(
        getattr(source, "preview_material_texture_inputs", ()) or ()
    )
    if owner_slot_index < 0:
        exact_owners: set[int] = set()
        for item in material_inputs:
            authority = str(
                getattr(item, "binding_authority", "") or ""
            ).strip().casefold()
            if authority not in {"authoritative", "exact"}:
                continue
            try:
                item_owner = int(getattr(item, "owner_slot_index", -1))
            except (TypeError, ValueError, OverflowError):
                continue
            if item_owner >= 0:
                exact_owners.add(item_owner)
        if len(exact_owners) == 1:
            owner_slot_index = next(iter(exact_owners))

    parameters: list[object] = []
    has_flow = False
    for item in material_inputs:
        authority = str(
            getattr(item, "binding_authority", "") or ""
        ).strip().casefold()
        try:
            item_owner = int(getattr(item, "owner_slot_index", -1))
        except (TypeError, ValueError, OverflowError):
            item_owner = -1
        if (
            owner_slot_index < 0
            or authority not in {"authoritative", "exact"}
            or item_owner != owner_slot_index
        ):
            continue
        has_flow = has_flow or _material_input_texture_role(item) == "flow"
        parameters.extend(tuple(getattr(item, "material_parameters", ()) or ()))
    # The flattened parameter list has no per-row owner identity.  It is safe
    # for an explicitly owned source, a uniquely inferred owner, or a legacy
    # source with no owner contract at all.  When authoritative inputs prove
    # multiple owners on one Preview Core batch, accepting that list would let
    # one owner's anisotropy scalar leak across the whole batch.
    if owner_slot_index >= 0 or not exact_owners:
        parameters.extend(
            tuple(getattr(source, "preview_material_parameters", ()) or ())
        )
    authored = False
    enabled = False
    for parameter in parameters:
        name = _rust_normalized_parameter_name(
            getattr(parameter, "parameter_name", "")
        )
        if "anisotrop" not in name:
            continue
        authored = True
        number = _rust_material_parameter_number(parameter)
        if number is None:
            value = str(getattr(parameter, "value", "") or "").strip()
            enabled = enabled or bool(value)
        else:
            enabled = enabled or number > 0.0
    if authored:
        return enabled
    return True if has_flow else None


def _rust_owner_scoped_surface_profile_anisotropy(
    surface_profile: dict[str, object] | None,
    authored_anisotropy: bool | None,
) -> dict[str, object] | None:
    """Make Preview Core's batch-wide hint obey the exact PAC material owner."""

    if surface_profile is None:
        return None
    authored = dict(surface_profile["authored"])
    fallback_applied = dict(surface_profile["fallback_applied"])
    owner_authored = authored_anisotropy is not None
    authored["anisotropy"] = owner_authored
    fallback_applied["anisotropy"] = bool(
        not owner_authored
        and float(dict(surface_profile["fallbacks"])["anisotropy"]) > 0.0
    )
    return {
        **surface_profile,
        "authored": authored,
        "fallback_applied": fallback_applied,
    }


_RUST_SKIN_DETAIL_PARAMETER_NAMES = frozenset(
    {
        "skindetailmasktexture",
        "skindetailnormaltexture",
        "skindetailmaterialtexture",
    }
)


def _rust_input_is_strict_exact_owner_binding(
    source: object,
    item: object,
) -> bool:
    authority = str(
        getattr(item, "binding_authority", "") or ""
    ).strip().casefold()
    if authority not in {"authoritative", "exact"}:
        return False
    try:
        source_owner = int(
            getattr(source, "preview_pac_material_owner_slot_index", -1)
        )
        item_owner = int(getattr(item, "owner_slot_index", -1))
    except (TypeError, ValueError, OverflowError):
        return False
    return source_owner >= 0 and item_owner == source_owner


def _rust_exact_skin_detail_inputs(source: object) -> tuple[object, ...]:
    return tuple(
        item
        for item in tuple(
            getattr(source, "preview_material_texture_inputs", ()) or ()
        )
        if _rust_input_is_strict_exact_owner_binding(source, item)
        and _rust_normalized_parameter_name(
            getattr(item, "parameter_name", "")
        )
        in _RUST_SKIN_DETAIL_PARAMETER_NAMES
    )


def _rust_has_exact_runtime_skin_detail(source: object) -> bool:
    return {
        _rust_normalized_parameter_name(
            getattr(item, "parameter_name", "")
        )
        for item in _rust_exact_skin_detail_inputs(source)
    } == _RUST_SKIN_DETAIL_PARAMETER_NAMES


def _rust_has_available_runtime_skin_detail(source: object) -> bool:
    available_parameters = {
        _rust_normalized_parameter_name(
            getattr(item, "parameter_name", "")
        )
        for item in _rust_exact_skin_detail_inputs(source)
        if _material_input_dds_path(item) is not None
    }
    return available_parameters == _RUST_SKIN_DETAIL_PARAMETER_NAMES


def _rust_skin_detail_factors(source: object) -> tuple[float | None, float | None]:
    """Return exact PAC skin-detail scale/opacity for one material owner.

    Crimson skin detail is support-only: the mask uses the base UVs while the
    shared pore normal/material maps repeat at ``1 / _skinDetailScale``.  Only
    exact skin-detail parameter bindings enable this path, so generic detail
    layers cannot accidentally acquire the skin shader approximation.
    """

    skin_inputs = _rust_exact_skin_detail_inputs(source)
    if not _rust_has_exact_runtime_skin_detail(source):
        return None, None

    parameters = list(
        tuple(getattr(source, "preview_material_parameters", ()) or ())
    )
    for item in skin_inputs:
        parameters.extend(tuple(getattr(item, "material_parameters", ()) or ()))

    values: dict[str, float] = {}
    for parameter in parameters:
        name = _rust_normalized_parameter_name(
            getattr(parameter, "parameter_name", "")
        )
        if name not in {"skindetailscale", "skindetailopacity"}:
            continue
        number = _rust_material_parameter_number(parameter)
        if number is not None:
            values.setdefault(name, number)

    raw_overrides = getattr(source, "preview_native_material_overrides", {})
    if isinstance(raw_overrides, Mapping):
        raw_layers = raw_overrides.get("material_layers", ())
        if isinstance(raw_layers, Sequence) and not isinstance(
            raw_layers,
            (str, bytes, bytearray),
        ):
            for layer in raw_layers:
                if not isinstance(layer, Mapping):
                    continue
                layer_role = _rust_normalized_parameter_name(
                    layer.get("layer_role", "")
                )
                source_parameter = _rust_normalized_parameter_name(
                    layer.get("source_parameter", "")
                )
                mask_parameter = _rust_normalized_parameter_name(
                    layer.get("mask_parameter", "")
                )
                if (
                    layer_role != "skindetail"
                    or "skindetailmasktexture"
                    not in {source_parameter, mask_parameter}
                ):
                    continue
                try:
                    layer_scale = float(layer.get("detail_scale"))
                except (TypeError, ValueError, OverflowError):
                    layer_scale = None
                try:
                    layer_weight = float(layer.get("weight"))
                except (TypeError, ValueError, OverflowError):
                    layer_weight = None
                if layer_scale is not None and not math.isfinite(layer_scale):
                    layer_scale = None
                if layer_weight is not None and not math.isfinite(layer_weight):
                    layer_weight = None
                if layer_scale is not None:
                    values.setdefault("skindetailscale", layer_scale)
                if layer_weight is not None:
                    values.setdefault("skindetailopacity", layer_weight)
                break
        for name, raw in raw_overrides.items():
            normalized = _rust_normalized_parameter_name(name)
            if normalized not in {"skindetailscale", "skindetailopacity"}:
                continue
            try:
                number = float(raw)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(number):
                values[normalized] = number

    scale = values.get("skindetailscale")
    opacity = values.get("skindetailopacity")
    if scale is not None:
        scale = max(0.001, min(1.0, scale))
    if opacity is not None:
        opacity = max(0.0, min(1.0, opacity))
    return scale, opacity


def _rust_has_exact_skin_category_evidence(
    source: object,
    shader_family: object,
) -> bool:
    """Recognize only the conserved PAC-XML skin material contract.

    The package classifier can preserve an authoritative ``SkinnedMeshSkin``
    shader while leaving its broad category as generic dielectric.  Rust needs
    the category to suppress metallic interpretation of skin ``*_sp`` blue,
    but a shader-looking name alone is not enough authority.  Require the
    same-owner PAC inputs that the shipped skin graph declares: its dedicated
    material response plus the complete skin-detail mask/normal/material set.
    """

    if normalize_shader_family(shader_family) != "skin":
        return False
    inputs = tuple(
        getattr(source, "preview_material_texture_inputs", ()) or ()
    )
    if not inputs:
        return False
    has_skin_material_response = False
    for item in inputs:
        if not _rust_input_is_strict_exact_owner_binding(source, item):
            continue
        parameter_name = _rust_normalized_parameter_name(
            getattr(item, "parameter_name", "")
        )
        source_kind = _rust_normalized_parameter_name(
            getattr(item, "source_kind", "")
        )
        if (
            parameter_name == "materialtexture"
            and source_kind == "crimsonskinmaterialresponse"
            and _material_input_texture_role(item) == "specular"
        ):
            has_skin_material_response = True
    return has_skin_material_response and _rust_has_exact_runtime_skin_detail(
        source
    )


def _rust_presentation_parameters(source, submeshes, material_index):
    parameters = source.get("parameters", {})
    if not isinstance(parameters, Mapping):
        parameters = {}
    raw_overrides = getattr(
        submeshes[material_index],
        "preview_native_material_overrides",
        {},
    )
    factor_parameters = (
        dict(raw_overrides) if isinstance(raw_overrides, Mapping) else {}
    )
    factor_parameters.update(parameters)
    texture_tint = _rust_material_optional_color(source, "texture_tint")
    if texture_tint is None:
        texture_tint = _rust_material_optional_color(
            factor_parameters,
            "texture_tint",
        )
    base_tint_strength = _rust_material_optional_scalar(
        source,
        "base_tint_strength",
        minimum=0.0,
        maximum=1.0,
    )
    if base_tint_strength is None:
        base_tint_strength = _rust_material_optional_scalar(
            factor_parameters,
            "base_tint_strength",
            minimum=0.0,
            maximum=1.0,
        )
    try:
        material_slot_index = int(
            source.get("material_slot_index", material_index)
        )
    except (TypeError, ValueError, OverflowError):
        material_slot_index = material_index
    material_slot_index = max(0, min(0xFFFF_FFFF, material_slot_index))
    return factor_parameters, texture_tint, base_tint_strength, material_slot_index


def _rust_presentation_surface_policy(source, submeshes, material_index):
    category = str(
        source.get("material_category", MATERIAL_CATEGORY_UNCLASSIFIED)
        or MATERIAL_CATEGORY_UNCLASSIFIED
    ).strip().casefold()
    if not is_known_material_category(category):
        category = MATERIAL_CATEGORY_UNCLASSIFIED
    try:
        category_confidence = float(
            source.get("material_category_confidence", 0.35)
        )
    except (TypeError, ValueError, OverflowError):
        category_confidence = 0.35
    if not math.isfinite(category_confidence):
        category_confidence = 0.35
    category_confidence = max(0.0, min(1.0, category_confidence))
    shader_family = str(source.get("shader_family", "generic") or "generic").strip()
    if (
        not shader_family
        or len(shader_family) > 64
        or any(character.isspace() and character not in {" "} for character in shader_family)
    ):
        shader_family = "generic"
    if _rust_has_exact_skin_category_evidence(
        submeshes[material_index],
        shader_family,
    ):
        # The conserved PAC XML shader and owner-scoped input graph are
        # stronger category evidence than the package's generic
        # dielectric fallback.  This also keeps skin *_sp blue out of
        # Rust's metalness path.
        category = "skin"
        category_confidence = max(category_confidence, 0.95)
    normal_y_policy = str(
        source.get("normal_y_policy", "preserve") or "preserve"
    ).strip().casefold()
    if normal_y_policy not in {"preserve", "invert_green_for_directx"}:
        normal_y_policy = "preserve"
    alpha_mode = str(source.get("alpha_mode", "opaque") or "opaque").strip().casefold()
    if alpha_mode not in {"opaque", "cutout", "blend"}:
        alpha_mode = "opaque"
    return category, category_confidence, shader_family, normal_y_policy, alpha_mode


def _append_rust_material_presentation(rows, source, fallback_index, submeshes, generated_overrides, lod_index):
    if not isinstance(source, Mapping):
        raise RustMeshProtocolError(
            "CDMW material-state translator returned an invalid material row"
        )
    try:
        material_index = int(source.get("submesh_index", fallback_index))
    except (TypeError, ValueError, OverflowError) as exc:
        raise RustMeshProtocolError(
            "CDMW material-state translator returned an invalid material index"
        ) from exc
    if material_index < 0 or material_index >= len(submeshes):
        raise RustMeshProtocolError(
            "CDMW material-state translator returned an out-of-range material index"
        )
    canonical_override = (
        generated_overrides.get((lod_index, material_index), {})
        if generated_overrides is not None
        else {}
    )
    if canonical_override:
        source = {**dict(source), **dict(canonical_override)}
    category, category_confidence, shader_family, normal_y_policy, alpha_mode = _rust_presentation_surface_policy(source, submeshes, material_index)
    factor_parameters, texture_tint, base_tint_strength, material_slot_index = _rust_presentation_parameters(source, submeshes, material_index)
    if "translucency" not in factor_parameters:
        from cdmw.domain.mesh.translucency import authored_translucency
        factor_parameters = {**factor_parameters, "translucency": authored_translucency(submeshes[material_index])}
    if factor_parameters.get("shader_controls") is None:
        from cdmw.services.shader_controls_preview import authored_blended_factors, authored_static_glass_factors, authored_eye_cover_factors, authored_hair_factors
        part = submeshes[material_index]
        factor_parameters = {**factor_parameters,
                             "shader_controls": authored_static_glass_factors(part) or authored_blended_factors(part) or authored_eye_cover_factors(part) or authored_hair_factors(part)}
    if factor_parameters.get("emission_animation") is None:
        from cdmw.domain.mesh.emission import authored_glow_animation
        factor_parameters = {**factor_parameters, "emission_animation": authored_glow_animation(submeshes[material_index])}
    if factor_parameters.get("emission_reveal") is None:
        from cdmw.domain.mesh.emission import authored_rgb_glow_factors
        factor_parameters = {**factor_parameters, **authored_rgb_glow_factors(submeshes[material_index])}
    skin_detail_scale, skin_detail_opacity = _rust_skin_detail_factors(
        submeshes[material_index]
    )
    authored_height_scale = _rust_exact_authored_height_scale(
        submeshes[material_index]
    )
    authored_anisotropy = _rust_exact_authored_anisotropy(
        submeshes[material_index]
    )
    surface_profile = _rust_surface_profile(
        source.get("surface_profile"),
        material_category=category,
        category_confidence=category_confidence,
    )
    surface_profile = _rust_owner_scoped_surface_profile_anisotropy(
        surface_profile,
        authored_anisotropy,
    )
    profile_anisotropy = bool(
        surface_profile
        and surface_profile["fallback_applied"]["anisotropy"]
        and surface_profile["fallbacks"]["anisotropy"] > 0.0
    )
    rows.append(
        {
            "lod_index": lod_index,
            "material_index": material_index,
            "material_slot_index": material_slot_index,
            "material_category": category,
            "category_code": material_category_code(category),
            "category_confidence": category_confidence,
            "surface_profile": surface_profile,
            "shader_family": shader_family,
            "normal_y_policy": normal_y_policy,
            "normal_y_inverted": normal_y_policy
            == "invert_green_for_directx",
            "texture_flip_vertical": bool(
                source.get(
                    "texture_flip_vertical",
                    getattr(
                        submeshes[material_index],
                        "preview_texture_flip_vertical",
                        False,
                    ),
                )
            ),
            "alpha_mode": alpha_mode,
            "gltf_metallic_roughness": factor_parameters.get("gltf_metallic_roughness") is True,
            "translucency": factor_parameters.get("translucency"),
            "translucency_surface": factor_parameters.get("translucency_surface"),
            "emission_animation": factor_parameters.get("emission_animation"),
            "emission_reveal": factor_parameters.get("emission_reveal"),
            "shader_controls": factor_parameters.get("shader_controls"),
            "opacity": _rust_material_optional_scalar(
                factor_parameters,
                "opacity",
                minimum=0.0,
                maximum=1.0,
            ),
            "alpha_cutoff": _rust_material_optional_scalar(
                source,
                "alpha_cutoff",
                minimum=0.0,
                maximum=1.0,
            ),
            "double_sided": bool(source.get("double_sided", False)),
            "roughness": _rust_material_optional_scalar(
                factor_parameters,
                "roughness",
                "roughness_hint",
                minimum=0.0,
                maximum=1.0,
            ),
            "metalness": _rust_material_optional_scalar(
                factor_parameters,
                "metalness",
                "metalness_hint",
                minimum=0.0,
                maximum=1.0,
            ),
            "specular": _rust_material_optional_scalar(
                factor_parameters,
                "specular",
                "specular_hint",
                minimum=0.0,
                maximum=1.0,
            ),
            "emissive_color": _rust_material_optional_color(
                factor_parameters,
                "emissive_color",
            ),
            "emissive_intensity": _rust_material_optional_scalar(
                factor_parameters,
                "emissive_intensity",
                minimum=0.0,
                maximum=32.0,
            ),
            "height_scale": (
                authored_height_scale
                if authored_height_scale is not None
                else _rust_material_optional_scalar(
                    factor_parameters,
                    "height_scale",
                    "height_amount",
                    minimum=0.0,
                    maximum=1.0,
                )
            ),
            "texture_tint": texture_tint,
            "glow_surface_color": (_rust_material_optional_color(source, "glow_surface_color")
                                   or _rust_material_optional_color(factor_parameters, "glow_surface_color")),
            "base_tint_strength": base_tint_strength,
            "hair_anisotropy": (
                authored_anisotropy
                if authored_anisotropy is not None
                else shader_family.casefold() == "hair" or profile_anisotropy
            ),
            "skin_detail_scale": skin_detail_scale,
            "skin_detail_opacity": skin_detail_opacity,
        }
    )


def _mesh_material_presentations(
    mesh: ParsedMesh,
    *,
    generated_overrides: Mapping[tuple[int, int], Mapping[str, object]] | None = None,
) -> list[dict[str, object]]:
    """Translate the live Archive Preview material contract for Rust.

    Rows are deliberately local to one LOD/material range.  Asking the shared
    translator for a non-replacement role makes its indices local and avoids
    leaking a scene-global or source-wrapper slot into Rust's draw ranges.
    """

    lods = _mesh_lods(mesh)
    maximum_rows = min(
        _RUST_MATERIAL_PRESENTATION_LIMIT,
        sum(len(submeshes) for submeshes in lods),
    )
    rows: list[dict[str, object]] = []
    for lod_index, submeshes in enumerate(lods):
        snapshot = _RustMaterialLodSnapshot(
            path=str(getattr(mesh, "path", "") or ""),
            submeshes=tuple(submeshes),
        )
        state = mesh_dotnet_material_state_payload(
            snapshot,
            session_id="rust-material-presentation",
            edit_revision=0,
            generation=0,
            role=f"rust_lod_{lod_index}",
            material_signature="cdmw_rust_material_presentation_v1",
        )
        material_rows = state.get("submeshes", ())
        if not isinstance(material_rows, Sequence) or isinstance(
            material_rows,
            (str, bytes),
        ):
            raise RustMeshProtocolError(
                "CDMW material-state translator returned an invalid submesh list"
            )
        for fallback_index, source in enumerate(material_rows):
            if len(rows) >= maximum_rows:
                raise RustMeshProtocolError(
                    "Mesh material presentation exceeds the owned material-range limit"
                )
            _append_rust_material_presentation(rows, source, fallback_index, submeshes, generated_overrides, lod_index)
    return rows


def _selection_payload(selection: MeshEditSelection) -> dict[str, object]:
    return {
        "vertices_by_submesh": {str(key): list(values) for key, values in selection.vertices_by_submesh},
        "edges_by_submesh": {
            str(key): [list(edge) for edge in values] for key, values in selection.edges_by_submesh
        },
        "faces_by_submesh": {str(key): list(values) for key, values in selection.faces_by_submesh},
        "source_indices": list(selection.source_indices),
    }


def _selection_from_payload(payload: object) -> MeshEditSelection:
    value = payload if isinstance(payload, Mapping) else {}
    return MeshEditSelection.from_maps(
        vertices_by_submesh=value.get("vertices_by_submesh"),
        edges_by_submesh=value.get("edges_by_submesh"),
        faces_by_submesh=value.get("faces_by_submesh"),
        source_indices=value.get("source_indices"),
    )


#: The Layers list's Copy targets (copy_selection), in the order a selection's own domain is read.
_COPY_TARGETS = ("face", "edge", "vertex")


def _selection_domain(selection: MeshEditSelection) -> str:
    """What a selection holds, as the Layers list's Copy names it: faces, then edges, then vertices."""

    holds = (any(items for _part, items in selection.faces_by_submesh) or bool(selection.source_indices),
             any(items for _part, items in selection.edges_by_submesh), True)
    return _COPY_TARGETS[holds.index(True)]


def _require_argument_keys(
    args: Mapping[str, object],
    allowed: frozenset[str],
    command: str,
) -> None:
    unexpected = sorted(str(key) for key in args if str(key) not in allowed)
    if unexpected:
        raise RustMeshProtocolError(
            f"Mesh {command} received unsupported arguments: {', '.join(unexpected)}"
        )


def _require_explicit_selection(
    service: MeshService,
    session_id: str,
    payload: object,
) -> MeshEditSelection:
    if not isinstance(payload, Mapping):
        raise RustMeshProtocolError("Mesh command requires an explicit selection object")
    selection = _selection_from_payload(payload)
    mesh = service.working_mesh(session_id, clone=False)
    if _prune_selection_to_mesh(mesh, selection) != selection:
        raise RustMeshProtocolError(
            "Mesh command selection contains invalid mesh elements"
        )
    return selection


def _finite_command_float(value: object, name: str) -> float:
    if isinstance(value, bool):
        raise RustMeshProtocolError(f"Mesh {name} must be a finite number")
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise RustMeshProtocolError(
            f"Mesh {name} must be a finite number"
        ) from exc
    if not math.isfinite(result):
        raise RustMeshProtocolError(f"Mesh {name} must be a finite number")
    return result


def _command_truthy(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "off"}
    return bool(value)


def _strict_command_index(value: object, name: str) -> int:
    if isinstance(value, bool):
        raise RustMeshProtocolError(f"Mesh {name} must be an integer")
    try:
        result = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError) as exc:
        raise RustMeshProtocolError(f"Mesh {name} must be an integer") from exc
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        raise RustMeshProtocolError(f"Mesh {name} must be an integer")
    if isinstance(value, str) and str(result) != value.strip():
        raise RustMeshProtocolError(f"Mesh {name} must be an integer")
    return result


def _bounded_text(value: object) -> str:
    return str(value or "")[:_SKELETON_STATE_MAX_TEXT]


def _source_weights_available(mesh: ParsedMesh) -> bool:
    """Return whether the immutable source contains at least one usable skin row."""

    for submesh in tuple(getattr(mesh, "submeshes", ()) or ()):
        vertex_count = len(tuple(getattr(submesh, "vertices", ()) or ()))
        bone_indices = tuple(getattr(submesh, "bone_indices", ()) or ())
        bone_weights = tuple(getattr(submesh, "bone_weights", ()) or ())
        for vertex_index in range(min(vertex_count, len(bone_indices), len(bone_weights))):
            try:
                index_row = tuple(bone_indices[vertex_index])
                weight_row = tuple(bone_weights[vertex_index])
            except TypeError:
                continue
            for raw_index, raw_weight in zip(index_row, weight_row):
                try:
                    bone_index = int(raw_index)
                    weight = float(raw_weight)
                except (TypeError, ValueError, OverflowError):
                    continue
                if bone_index >= 0 and math.isfinite(weight) and weight > 0.0:
                    return True
    return False


@dataclass(frozen=True, slots=True)
class _RustSkinWeightCapability:
    enabled: bool
    reason: str
    eligible_submesh_indices: tuple[int, ...] = ()
    palette: tuple[int, ...] = ()
    skeleton_bone_to_palette_slot: Mapping[int, int] = field(default_factory=dict)
    # Eligible imported replacement parts. Their rows have no original records,
    # so only Rig & Weights edits them; Vertex Parameters keeps exact parts.
    replacement_submesh_indices: tuple[int, ...] = ()

    def payload(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "reason": self.reason,
            "exact_pac_only": True,
            "eligible_submesh_indices": list(self.eligible_submesh_indices),
            "palette_size": len(self.palette),
        }


def _rust_skin_weight_capability(
    session: object, *, cache: RustMeshStateCache | None = None,
) -> _RustSkinWeightCapability:
    """Return the exact writer capability from source layout and current rows."""
    from cdmw.services.mesh_asset_context import is_item_set
    if is_item_set(getattr(session, "archive_refit_context", None)):
        from cdmw.services.mesh_item_set_weights import item_set_weight_capability
        return item_set_weight_capability(session)

    if str(getattr(session, "mesh_format", "") or "").strip().lower() != "pac":
        return _RustSkinWeightCapability(False, "Weights can only be changed on the full model (LOD 0) of a .pac file.")
    original_data = bytes(getattr(session, "original_data", b"") or b"")
    source_base = getattr(session, "source_coordinate_base_mesh", None)
    if not original_data or (
        source_base is None and not bool(getattr(session, "base_mesh_is_original_parse", False))
    ):
        return _RustSkinWeightCapability(
            False,
            "Weights need the game's own .pac file. Open the model from Browse Archives.",
        )
    skeleton = getattr(session, "skeleton", None)
    bones = tuple(getattr(skeleton, "bones", ()) or ())
    if not bones:
        reason = _bounded_text(getattr(session, "skeleton_resolution_reason", "")).strip()
        return _RustSkinWeightCapability(
            False,
            reason or "No skeleton was found for this model. Open it from Browse Archives so CDMW can find its .pab file.",
        )
    source_key = source_skin_identity(session) if cache is not None else ()
    cached_palette = cache.source_palette if cache is not None else None
    if cached_palette is not None and cached_palette[0] == source_key:
        palette = cached_palette[1]
    else:
        palette = tuple(resolve_pac_bone_palette(original_data, skeleton))
        if cache is not None:
            cache.source_palette = source_key, palette
            cache.source_rows.clear()
    if not palette:
        return _RustSkinWeightCapability(
            False,
            "The skeleton found does not have the bones this model uses, so its weights cannot be changed.",
        )

    bone_to_slot: dict[int, int] = {}
    for slot, bone_ordinal in enumerate(palette):
        if not 0 <= bone_ordinal < len(bones):
            return _RustSkinWeightCapability(False, "The skeleton found does not have the bones this model uses, so its weights cannot be changed.")
        bone = bones[bone_ordinal]
        try:
            bone_index = int(getattr(bone, "index", bone_ordinal))
        except (TypeError, ValueError, OverflowError):
            bone_index = bone_ordinal
        bone_to_slot.setdefault(bone_index, slot)

    imported = _replacement_imported_part_indices(session)
    if (
        str(getattr(session, "output_policy", "") or "") != MeshOutputPolicy.EXACT_GAME_ASSET.value
        and imported is None
    ):
        return _RustSkinWeightCapability(
            False,
            "Weights cannot be changed in Free Edit: an OBJ file does not hold them. Use Exact Game Asset.",
            palette=palette,
            skeleton_bone_to_palette_slot=bone_to_slot,
        )
    if int(getattr(session, "lod_index", -1)) != 0:
        return _RustSkinWeightCapability(
            False,
            "Weights can only be changed on the full model (LOD 0) of a .pac file.",
            palette=palette,
            skeleton_bone_to_palette_slot=bone_to_slot,
        )

    base_mesh = source_base if source_base is not None else getattr(session, "base_mesh", None)
    working_mesh = getattr(session, "working_mesh", None)
    base_submeshes = tuple(getattr(base_mesh, "submeshes", ()) or ())
    working_submeshes = tuple(getattr(working_mesh, "submeshes", ()) or ())
    if not base_submeshes or len(base_submeshes) > len(working_submeshes):
        return _RustSkinWeightCapability(False, "Weights cannot be changed after a part of the game file was removed.")
    imported = imported or frozenset()
    from cdmw.services.mesh_single_file_rebuild import rebuilt_skin_parts
    exact = tuple(
        index
        for index, (original, current) in enumerate(zip(base_submeshes, working_submeshes))
        if index not in imported and _safe_pac_skin_weight_submesh(
            original, current, original_data, len(palette),
            source_rows_cache=cache.source_rows if cache is not None else None,
            source_key=source_key,
        )
    )
    replaced = tuple(
        index
        for index in sorted(imported)
        if index < len(base_submeshes)
        and replacement_skin_part_safe(base_submeshes[index], working_submeshes[index], len(palette))
    ) + rebuilt_skin_parts(session, base_submeshes, exact, len(palette),
                           cache.source_rows if cache is not None else {})
    eligible = tuple(sorted(exact + replaced))
    if not eligible:
        return _RustSkinWeightCapability(
            False,
            "No part can have its weights changed: vertices of a cloth part were added or removed, or the game file stores the weights in another form.",
            palette=palette,
            skeleton_bone_to_palette_slot=bone_to_slot,
        )
    return _RustSkinWeightCapability(
        True,
        "Weights can be changed.",
        eligible_submesh_indices=eligible,
        palette=palette,
        skeleton_bone_to_palette_slot=bone_to_slot,
        replacement_submesh_indices=replaced,
    )


def _replacement_imported_part_indices(session: object) -> frozenset[int] | None:
    """Working-mesh indices of imported replacement parts, or None outside a replacement."""
    from cdmw.domain.mesh.replacement import REPLACEMENT_POLICY, bound_part_indices

    state = getattr(session, "replacement_state", None)
    if state is None or str(getattr(session, "output_policy", "") or "") != REPLACEMENT_POLICY:
        return None
    try:
        indices = bound_part_indices(getattr(session, "working_mesh", None), state)
    except (TypeError, ValueError, KeyError):
        return frozenset()
    return frozenset(indices[part.part_id] for part in state.parts
                     if part.included and part.import_positions and part.part_id in indices)


def _safe_pac_skin_weight_submesh(
    original: object,
    current: object,
    original_data: bytes,
    palette_size: int,
    *,
    source_rows_cache: dict[int, tuple] | None = None,
    source_key: tuple = (),
) -> bool:
    if not pac_skin_part_layout_matches(original, current, original_data):
        return False
    original_count = len(tuple(getattr(original, "vertices", ()) or ()))
    row_key = source_key, palette_size, original_count
    cached_rows = source_rows_cache.get(id(original)) if source_rows_cache is not None else None
    if cached_rows is not None and cached_rows[0] == row_key:
        original_rows_safe = cached_rows[1]
    else:
        original_rows_safe = _safe_pac_skin_rows(original, original_count, palette_size, original_data)
        if source_rows_cache is not None:
            source_rows_cache[id(original)] = row_key, original_rows_safe
    return original_rows_safe and _safe_pac_skin_rows(
        current,
        len(tuple(getattr(current, "vertices", ()) or ())),
        palette_size,
        original_data,
    )


# The exact writer's record contract lives in cdmw.modding.mesh_pac_skin_contract.
_pac_skin_row_capacity = pac_skin_row_capacity


def _safe_pac_skin_rows(
    submesh: object, vertex_count: int, palette_size: int, original_data: bytes,
) -> bool:
    return pac_skin_rows_safe(submesh, vertex_count, palette_size, original_data)


def _skeleton_state_payload(
    summary: object,
    *,
    source_weights_available: bool,
    weight_edit_capability: Mapping[str, object] | None = None,
    palette_slot_to_bone_index: Mapping[int, int] | None = None,
    selected_palette_slot: int | None = None,
) -> dict[str, object]:
    bones = tuple(getattr(summary, "bones", ()) or ())
    parts = tuple(getattr(summary, "parts", ()) or ())
    selected_weights = tuple(getattr(summary, "selected_vertex_weights", ()) or ())
    resolved_influences = bool(palette_slot_to_bone_index)
    pose = getattr(summary, "pose", None)
    return {
        "available": True,
        "skinned": bool(getattr(summary, "skinned", False)),
        "source_weights_available": bool(source_weights_available),
        "weight_edit_capability": dict(weight_edit_capability or {}),
        "part_count": int(getattr(summary, "part_count", 0) or 0),
        "vertex_count": int(getattr(summary, "vertex_count", 0) or 0),
        "weighted_part_count": int(getattr(summary, "weighted_part_count", 0) or 0),
        "weighted_vertex_count": int(getattr(summary, "weighted_vertex_count", 0) or 0),
        "max_bone_index": int(getattr(summary, "max_bone_index", -1)),
        "inferred_bone_count": int(getattr(summary, "inferred_bone_count", 0) or 0),
        "skeleton_bone_count": getattr(summary, "skeleton_bone_count", None),
        "skeleton_source": _bounded_text(getattr(summary, "skeleton_source", "")),
        "skeleton_parser_mode": _bounded_text(
            getattr(summary, "skeleton_parser_mode", "")
        ),
        "skeleton_parse_warning": _bounded_text(
            getattr(summary, "skeleton_parse_warning", "")
        ),
        "invalid_row_count": int(getattr(summary, "invalid_row_count", 0) or 0),
        "unnormalized_vertex_count": int(
            getattr(summary, "unnormalized_vertex_count", 0) or 0
        ),
        "selected_bone_index": int(
            getattr(pose, "selected_bone_index", -1) if pose is not None else -1
        ),
        "selected_bone_name": _bounded_text(
            getattr(pose, "selected_bone_name", "") if pose is not None else ""
        ),
        "bone_count": len(bones),
        "bones_truncated": len(bones) > _SKELETON_STATE_MAX_BONES,
        "bones": [
            {
                "index": int(getattr(bone, "index", -1)),
                "name": _bounded_text(getattr(bone, "name", "")),
                "parent_index": int(getattr(bone, "parent_index", -1)),
                "parent_name": _bounded_text(getattr(bone, "parent_name", "")),
                "child_count": int(getattr(bone, "child_count", 0) or 0),
                "depth": int(getattr(bone, "depth", 0) or 0),
                "position": [float(value) for value in tuple(getattr(bone, "position", ()) or ())[:3]],
            }
            for bone in bones[:_SKELETON_STATE_MAX_BONES]
        ],
        "parts_truncated": len(parts) > _SKELETON_STATE_MAX_PARTS,
        "parts": [
            {
                "index": int(getattr(part, "index", -1)),
                "name": _bounded_text(getattr(part, "name", "")),
                "vertex_count": int(getattr(part, "vertex_count", 0) or 0),
                "skinned": bool(getattr(part, "skinned", False)),
                "weighted_vertex_count": int(
                    getattr(part, "weighted_vertex_count", 0) or 0
                ),
                "invalid_row_count": int(getattr(part, "invalid_row_count", 0) or 0),
            }
            for part in parts[:_SKELETON_STATE_MAX_PARTS]
        ],
        "selected_weights_truncated": (
            len(selected_weights) > _SKELETON_STATE_MAX_SELECTED_WEIGHTS
        ),
        "selected_vertex_weights": [
            {
                "submesh_index": int(getattr(row, "submesh_index", -1)),
                "vertex_index": int(getattr(row, "vertex_index", -1)),
                "influences": [
                    [
                        int(
                            (palette_slot_to_bone_index or {}).get(
                                int(bone_index),
                                int(bone_index),
                            )
                        ),
                        float(weight),
                    ]
                    for bone_index, weight in tuple(getattr(row, "influences", ()) or ())[:6]
                ] if resolved_influences else [],
                "influences_resolved": resolved_influences,
                "influence_slots": [
                    [int(slot), float(weight)]
                    for slot, weight in tuple(getattr(row, "influences", ()) or ())[:6]
                ],
                "influence_labels": [
                    [f"Slot {int(slot)}", float(weight)]
                    for slot, weight in tuple(getattr(row, "influences", ()) or ())[:6]
                ] if not resolved_influences else [],
                "selected_bone_weight": float(
                    (
                        sum(
                            float(weight)
                            for bone_index, weight in tuple(
                                getattr(row, "influences", ()) or ()
                            )
                            if selected_palette_slot is not None
                            and int(bone_index) == selected_palette_slot
                        )
                        if selected_palette_slot is not None
                        else getattr(row, "selected_bone_weight", 0.0)
                    )
                    or 0.0
                ),
                "total_weight": float(getattr(row, "total_weight", 0.0) or 0.0),
                "invalid": bool(getattr(row, "invalid", False)),
            }
            for row in selected_weights[:_SKELETON_STATE_MAX_SELECTED_WEIGHTS]
        ],
    }


def _validation_blockers(report: object) -> tuple[str, ...]:
    return tuple(
        describe_mesh_export_issue(item)
        for item in tuple(getattr(report, "blockers", ()) or ())
        if str(getattr(item, "message", "") or item).strip()
    )


def _finish_viewport_hidden_parts(request: Mapping[str, object]) -> tuple[int, ...] | None:
    """Parts the editor hid with View, or None from a helper that does not report them."""

    raw = request.get("viewport_hidden_parts")
    if raw is None:
        return None
    if not isinstance(raw, list) or len(raw) > 65536:
        raise RustMeshProtocolError("Finish named invalid hidden parts")
    if any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in raw):
        raise RustMeshProtocolError("Finish named invalid hidden parts")
    return tuple(sorted(set(raw)))


def _detach_shadow_layer_project(mesh: ParsedMesh, root: Path) -> None:
    del root  # The shadow intentionally has no project or autosave location.
    for attribute in (
        "_cdmw_mesh_layer_project_path",
        "_cdmw_mesh_layer_seed_project_path",
        "_cdmw_modify_original_workspace_manifest_path",
        "_cdmw_modify_original_workspace_dir",
    ):
        if hasattr(mesh, attribute):
            setattr(mesh, attribute, "")
    if hasattr(mesh, "_cdmw_mesh_draft_plan"):
        setattr(mesh, "_cdmw_mesh_draft_plan", None)


def _geometry_layer_seed(session: object) -> dict[str, object]:
    layers = tuple(copy.deepcopy(getattr(session, "geometry_layers", ())))
    return {
        "layers": [
            {
                "layer_id": layer.layer_id,
                "name": layer.name,
                "submesh_indices": tuple(layer.submesh_indices),
                "visible": layer.visible,
                "base": layer.base,
            }
            for layer in layers
        ],
        "active_layer_id": str(getattr(session, "active_geometry_layer_id", "base")),
        "copy_counter": int(getattr(session, "geometry_layer_copy_counter", 0) or 0),
        "layer_revision": int(getattr(session, "geometry_layer_revision", 0) or 0),
        "object_transform": copy.deepcopy(getattr(session, "object_transform")),
        "workspace_mode": str(getattr(session, "mesh_layer_workspace_mode", "") or ""),
        "loaded_generation": str(
            getattr(session, "mesh_layer_loaded_generation", "") or ""
        ),
    }


def _rigging_seed(session: object) -> dict[str, object]:
    return {
        "skeleton": copy.deepcopy(getattr(session, "skeleton", None)),
        "skeleton_source": str(getattr(session, "skeleton_source", "") or ""),
        "skeleton_resolution_reason": str(
            getattr(session, "skeleton_resolution_reason", "") or ""
        ),
        "skeleton_descriptor_source": str(
            getattr(session, "skeleton_descriptor_source", "") or ""
        ),
        "skeleton_variation_source": str(
            getattr(session, "skeleton_variation_source", "") or ""
        ),
        "animation_constraint_source": str(
            getattr(session, "animation_constraint_source", "") or ""
        ),
        "animation_constraint_evidence": copy.deepcopy(
            getattr(session, "animation_constraint_evidence", {}) or {}
        ),
        "socket_source": str(getattr(session, "socket_source", "") or ""),
        "pose_preview_enabled": bool(
            getattr(session, "pose_preview_enabled", False)
        ),
        "selected_bone_index": int(getattr(session, "selected_bone_index", -1)),
        "bone_pose_rotations": copy.deepcopy(
            getattr(session, "bone_pose_rotations", {}) or {}
        ),
        "animation_clip": copy.deepcopy(getattr(session, "animation_clip", None)),
        "animation_playback_enabled": bool(
            getattr(session, "animation_playback_enabled", False)
        ),
        "animation_time_seconds": float(
            getattr(session, "animation_time_seconds", 0.0) or 0.0
        ),
        "animation_loop": bool(getattr(session, "animation_loop", True)),
        "animation_speed": float(getattr(session, "animation_speed", 1.0) or 1.0),
    }


def _install_shadow_rigging_seed(
    service: MeshService,
    session_id: str,
    seed: Mapping[str, object],
) -> None:
    session = service._session(session_id)
    with session.export_lock:
        for key, value in seed.items():
            setattr(session, key, copy.deepcopy(value))


def _install_shadow_geometry_layer_seed(
    service: MeshService,
    session_id: str,
    seed: Mapping[str, object],
) -> None:
    session = service._session(session_id)
    with session.export_lock:
        layers = _geometry_layers_from_project_payload(
            {"layers": list(seed.get("layers", ()))},
            len(session.working_mesh.submeshes),
        )
        active_layer_id = str(seed.get("active_layer_id") or "base")
        if not any(layer.layer_id == active_layer_id for layer in layers):
            raise RustMeshAuthoringError(
                "CDMW Geometry Layers named an active layer that is not present."
            )
        session.geometry_layers = layers
        session.active_geometry_layer_id = active_layer_id
        session.geometry_layer_copy_counter = max(0, int(seed.get("copy_counter", 0) or 0))
        session.geometry_layer_revision = max(0, int(seed.get("layer_revision", 0) or 0))
        session.object_transform = copy.deepcopy(seed["object_transform"])
        session.native_clipboard_ready = False
        session.mesh_layer_project_path = None
        session.mesh_layer_workspace_manifest_path = None
        session.mesh_layer_workspace_mode = str(seed.get("workspace_mode") or "")
        session.mesh_layer_loaded_generation = str(seed.get("loaded_generation") or "")
        session.mesh_layer_autosave_saved_key = (
            session.revision,
            session.geometry_layer_revision,
        )


def _restore_authoritative_metadata(candidate: ParsedMesh, authoritative: ParsedMesh) -> None:
    operations = tuple(getattr(candidate, "_cdmw_edit_operations", ()) or ())
    requires_operations = bool(getattr(candidate, "_cdmw_requires_edit_operations", False))
    for name in tuple(vars(candidate)):
        if name.startswith("_cdmw_"):
            delattr(candidate, name)
    for name, value in vars(authoritative).items():
        if name.startswith("_cdmw_"):
            setattr(candidate, name, copy.deepcopy(value))
    setattr(candidate, "_cdmw_edit_operations", operations)
    setattr(candidate, "_cdmw_requires_edit_operations", requires_operations)


@dataclass(frozen=True, slots=True)
class _ShadowSettings:
    path: Path

    def fileName(self) -> str:  # noqa: N802 - mirrors QSettings' public contract
        return str(self.path)


def _copy_shadow_morph_profiles(
    authoritative_settings: object | None,
    session_root: Path,
) -> tuple[Path | None, str]:
    try:
        source = mesh_morph_profile_root(authoritative_settings)
    except RuntimeError:
        return None, _directory_fingerprint(None)
    destination = session_root / "mesh_slider_profiles"
    with mesh_morph_profile_lock(source):
        if source.is_dir():
            sizes = [item.stat().st_size for item in source.rglob("*") if item.is_file()]
            if (len(sizes) > PROFILE_MAX_ENTRIES or any(size > PROFILE_MAX_FILE_BYTES for size in sizes)
                    or sum(sizes) > PROFILE_MAX_TOTAL_BYTES):
                # Said here, before the editor starts; the editor would refuse the folder and close.
                raise RustMeshValidationError(
                    f"The Mesh Editor cannot open with this slider profile library ({source}): it allows "
                    f"{PROFILE_MAX_ENTRIES} files, each up to {PROFILE_MAX_FILE_BYTES // (1024 * 1024)} MiB and "
                    f"{PROFILE_MAX_TOTAL_BYTES // (1024 * 1024 * 1024)} GiB in total. Move some profiles out "
                    "of that folder.")
        source_existed, source_files, base_fingerprint = _capture_owned_profile_tree(source)
        if source_existed:
            _write_owned_profile_tree(destination, source_files)
        if (
            _directory_fingerprint(source) != base_fingerprint
            or _directory_fingerprint(destination) != base_fingerprint
        ):
            if destination.is_dir():
                shutil.rmtree(destination)
            raise RustMeshValidationError(
                "Morph profiles changed while the shadow session was being created."
            )
    return source, base_fingerprint


def _directory_fingerprint(root: Path | None) -> str:
    return _capture_owned_profile_tree(root)[2]


@dataclass(slots=True)
class _MorphProfilePublication:
    source: Path
    shadow: Path
    expected_fingerprint: str
    shadow_expected_fingerprint: str
    staging: Path | None = None
    backup: Path | None = None
    published: bool = False
    published_fingerprint: str = ""
    source_existed: bool = False
    parent_identity: tuple[int, int] | None = None
    source_identity: tuple[int, int] | None = None
    staging_identity: tuple[int, int] | None = None
    staging_expected_fingerprint: str = ""
    backup_identity: tuple[int, int] | None = None
    published_identity: tuple[int, int] | None = None
    rejected: Path | None = None
    rejected_identity: tuple[int, int] | None = None
    rejected_fingerprint: str = ""

    def __post_init__(self) -> None:
        self.source = self.source.expanduser().absolute()
        self.shadow = self.shadow.expanduser().absolute()

    @staticmethod
    def _remove_exact_tree(
        path: Path | None,
        identity: tuple[int, int] | None,
        fingerprint: str,
    ) -> None:
        if path is None or identity is None or not os.path.lexists(path):
            return
        if (
            _mesh_history_directory_identity(path) != identity
            or _directory_fingerprint(path) != fingerprint
        ):
            raise RustMeshValidationError(
                "Morph profile cleanup found a replaced directory and left it untouched."
            )
        shutil.rmtree(path)

    def _require_prepared_parent(self, parent: Path, identity: tuple[int, int]) -> None:
        if self.parent_identity is None or identity != self.parent_identity:
            raise RustMeshValidationError(
                "Morph profile storage changed after Finish preparation; publication was rejected."
            )
        if _mesh_history_directory_identity(parent) != identity:
            raise RustMeshValidationError(
                "Morph profile storage changed during Finish; publication was rejected."
            )

    def _require_source_state(self) -> None:
        current_existed = os.path.lexists(self.source)
        if current_existed != self.source_existed:
            raise RustMeshValidationError(
                "Morph profiles changed outside Edit Mesh; Finish was rejected."
            )
        if current_existed and (
            self.source_identity is None
            or _mesh_history_directory_identity(self.source) != self.source_identity
        ):
            raise RustMeshValidationError(
                "Morph profile storage was replaced outside Edit Mesh; Finish was rejected."
            )
        if _directory_fingerprint(self.source) != self.expected_fingerprint:
            raise RustMeshValidationError(
                "Morph profiles changed outside Edit Mesh; Finish was rejected."
            )

    def _require_staging_state(self, *, phase: str) -> None:
        if (
            self.staging is None
            or self.staging_identity is None
            or not os.path.lexists(self.staging)
            or _mesh_history_directory_identity(self.staging)
            != self.staging_identity
            or _directory_fingerprint(self.staging)
            != self.staging_expected_fingerprint
        ):
            raise RustMeshValidationError(
                f"Morph profile staging changed {phase}; Finish was rejected."
            )

    def prepare(self) -> None:
        shadow_existed, shadow_files, _shadow_fingerprint = (
            _capture_owned_profile_tree(self.shadow)
        )
        if _shadow_fingerprint != self.shadow_expected_fingerprint:
            raise RustMeshValidationError(
                "Morph profiles changed outside an acknowledged command; Finish was rejected."
            )
        parent = self.source.parent
        parent.mkdir(parents=True, exist_ok=True)
        with _pinned_mesh_history_parent(parent) as parent_identity:
            self.parent_identity = parent_identity
            self.source_existed = os.path.lexists(self.source)
            if self.source_existed:
                self.source_identity = _mesh_history_directory_identity(self.source)
            self._require_source_state()
            self.staging = parent / f".{self.source.name}.rust-stage-{uuid4().hex}"
            try:
                if shadow_existed:
                    _write_owned_profile_tree(self.staging, shadow_files)
                else:
                    self.staging.mkdir()
                self.staging_identity = _mesh_history_directory_identity(self.staging)
                self.staging_expected_fingerprint = _directory_fingerprint(self.staging)
                self._require_staging_state(phase="during preparation")
                self._require_prepared_parent(parent, parent_identity)
                self._require_source_state()
            except Exception:
                try:
                    self._remove_exact_tree(
                        self.staging,
                        self.staging_identity,
                        self.staging_expected_fingerprint,
                    )
                except Exception:
                    pass
                raise

    def publish(self) -> None:
        if (
            self.staging is None
            or self.staging_identity is None
            or self.parent_identity is None
        ):
            raise RuntimeError("morph profile publication was not prepared")
        parent = self.source.parent
        with _pinned_mesh_history_parent(parent) as parent_identity:
            self._require_prepared_parent(parent, parent_identity)
            self._require_staging_state(phase="before publication")
            self._require_source_state()
            published_path = False
            try:
                if self.source_existed:
                    self.backup = parent / (
                        f".{self.source.name}.rust-backup-{uuid4().hex}"
                    )
                    self.backup_identity = self.source_identity
                    os.replace(self.source, self.backup)
                    if (
                        _mesh_history_directory_identity(self.backup)
                        != self.backup_identity
                    ):
                        raise RustMeshValidationError(
                            "Morph profile backup identity changed during publication."
                        )
                self._require_prepared_parent(parent, parent_identity)
                self._require_staging_state(phase="during publication")
                os.replace(self.staging, self.source)
                published_path = True
                self.published_identity = _mesh_history_directory_identity(self.source)
                self.published_fingerprint = _directory_fingerprint(self.source)
                if (
                    self.published_identity != self.staging_identity
                    or self.published_fingerprint
                    != self.staging_expected_fingerprint
                ):
                    raise RustMeshValidationError(
                        "Morph profile publication changed before validation; Finish was rejected."
                    )
                self._require_prepared_parent(parent, parent_identity)
            except Exception:
                if published_path and os.path.lexists(self.source):
                    try:
                        if (
                            _mesh_history_directory_identity(self.source)
                            == self.staging_identity
                        ):
                            self.rejected = parent / (
                                f".{self.source.name}.rust-rejected-{uuid4().hex}"
                            )
                            self.rejected_identity = self.staging_identity
                            os.replace(self.source, self.rejected)
                            if (
                                _mesh_history_directory_identity(self.rejected)
                                != self.rejected_identity
                            ):
                                raise RustMeshValidationError(
                                    "Morph profile rejection quarantine identity changed."
                                )
                            self.rejected_fingerprint = _directory_fingerprint(
                                self.rejected
                            )
                    except Exception:
                        pass
                if self.backup is not None and os.path.lexists(self.backup):
                    if os.path.lexists(self.source):
                        raise RustMeshValidationError(
                            "Morph profile rollback found a replacement at the publication target."
                        )
                    if (
                        self.backup_identity is None
                        or _mesh_history_directory_identity(self.backup)
                        != self.backup_identity
                        or _directory_fingerprint(self.backup)
                        != self.expected_fingerprint
                    ):
                        raise RustMeshValidationError(
                            "Morph profile backup changed before rollback."
                        )
                    os.replace(self.backup, self.source)
                    if (
                        _mesh_history_directory_identity(self.source)
                        != self.source_identity
                        or _directory_fingerprint(self.source)
                        != self.expected_fingerprint
                    ):
                        raise RustMeshValidationError(
                            "Morph profile rollback validation failed."
                        )
                try:
                    self._remove_exact_tree(
                        self.rejected,
                        self.rejected_identity,
                        self.rejected_fingerprint,
                    )
                except Exception:
                    pass
                raise
            self.published = True

    def rollback(self) -> None:
        if self.parent_identity is None:
            raise RuntimeError("morph profile publication was not prepared")
        parent = self.source.parent
        with _pinned_mesh_history_parent(parent) as parent_identity:
            self._require_prepared_parent(parent, parent_identity)
            if self.published:
                if (
                    not os.path.lexists(self.source)
                    or self.published_identity is None
                    or _mesh_history_directory_identity(self.source)
                    != self.published_identity
                    or _directory_fingerprint(self.source)
                    != self.published_fingerprint
                ):
                    raise RustMeshValidationError(
                        "Morph profiles changed after publication; automatic rollback was rejected."
                    )
                self.rejected = parent / (
                    f".{self.source.name}.rust-rejected-{uuid4().hex}"
                )
                self.rejected_identity = self.published_identity
                self.rejected_fingerprint = self.published_fingerprint
                os.replace(self.source, self.rejected)
                quarantine_error: Exception | None = None
                try:
                    if (
                        _mesh_history_directory_identity(self.rejected)
                        != self.rejected_identity
                    ):
                        raise RustMeshValidationError(
                            "Morph profile rollback quarantine identity changed."
                        )
                except Exception as exc:
                    # The published entry has already left the authoritative
                    # path. Restore the trusted backup before surfacing a
                    # post-move verification failure.
                    quarantine_error = exc
            else:
                quarantine_error = None
            if self.backup is not None and os.path.lexists(self.backup):
                if os.path.lexists(self.source):
                    raise RustMeshValidationError(
                        "Morph profile rollback target was unexpectedly replaced."
                    )
                if (
                    self.backup_identity is None
                    or _mesh_history_directory_identity(self.backup)
                    != self.backup_identity
                    or _directory_fingerprint(self.backup)
                    != self.expected_fingerprint
                ):
                    raise RustMeshValidationError(
                        "Morph profile backup changed before rollback."
                    )
                os.replace(self.backup, self.source)
                if (
                    _mesh_history_directory_identity(self.source)
                    != self.source_identity
                    or _directory_fingerprint(self.source)
                    != self.expected_fingerprint
                ):
                    raise RustMeshValidationError(
                        "Morph profile rollback validation failed."
                    )
            self._require_prepared_parent(parent, parent_identity)
            if quarantine_error is not None:
                raise quarantine_error
            self.published = False
            self.published_fingerprint = ""
            self.published_identity = None
            try:
                self._remove_exact_tree(
                    self.rejected,
                    self.rejected_identity,
                    self.rejected_fingerprint,
                )
            except Exception:
                pass

    def finalize(self) -> None:
        if self.parent_identity is None:
            return
        parent = self.source.parent
        with _pinned_mesh_history_parent(parent) as parent_identity:
            self._require_prepared_parent(parent, parent_identity)
            self._remove_exact_tree(
                self.staging,
                self.staging_identity,
                self.staging_expected_fingerprint,
            )
            self._remove_exact_tree(
                self.backup,
                self.backup_identity,
                self.expected_fingerprint,
            )
            self._remove_exact_tree(
                self.rejected,
                self.rejected_identity,
                self.rejected_fingerprint,
            )


def _capture_shadow_session_seed(authoritative_service: MeshService, authoritative_session):
    with authoritative_session.export_lock:
        authoritative_view = authoritative_service._session_view_locked(
            authoritative_session
        )
        shadow_mesh = authoritative_service._working_mesh_locked(
            authoritative_session,
            clone=True,
        )
        shadow_mesh._cdmw_edit_operations = tuple(copy.deepcopy(authoritative_session.edit_operations))
        shadow_mesh._cdmw_requires_edit_operations = bool(authoritative_session.requires_edit_operations)
        if isinstance(authoritative_session.no_op_roundtrip_report, Mapping):
            setattr(
                shadow_mesh,
                "_cdmw_no_op_roundtrip_report",
                dict(authoritative_session.no_op_roundtrip_report),
            )
            setattr(shadow_mesh, "_cdmw_no_op_roundtrip_deferred", False)
        elif getattr(authoritative_session.base_mesh, "_cdmw_no_op_roundtrip_deferred", False):
            setattr(shadow_mesh, "_cdmw_no_op_roundtrip_deferred", True)
        geometry_layer_seed = _geometry_layer_seed(authoritative_session)
        geometry_layer_seed["archive_refit_context"] = authoritative_session.archive_refit_context
        rigging_seed = _rigging_seed(authoritative_session)
        base_morph_session_revision = max(
            0,
            int(authoritative_session.morph_session_revision),
        )
        authoritative_morph_state = (
            authoritative_service._capture_morph_session_state_locked(
                authoritative_session
            )
        )
    return (
        authoritative_view, shadow_mesh, geometry_layer_seed, rigging_seed,
        base_morph_session_revision, authoritative_morph_state,
    )


def _prepare_shadow_mesh_materials(
    shadow_mesh: ParsedMesh,
    preview_context: object,
    texture_unavailable_reason: str,
    stop_event: threading.Event | None,
) -> tuple[int, str]:
    preview_material_binding_count = 0
    preview_model = getattr(preview_context, "preview_model", None)
    if preview_model is not None:
        preview_material_binding_count = copy_dotnet_preview_material_bindings(
            shadow_mesh,
            preview_model,
        )
        if preview_material_binding_count <= 0:
            texture_unavailable_reason = (
                texture_unavailable_reason
                or "Resolved Archive Browser material context did not match any editable mesh parts."
            )
        else:
            extra_roots: tuple[Path, ...] = ()
            index_text = str(getattr(preview_context, "archive_index_path", "") or "").strip()
            if index_text:
                try:
                    index_path = Path(index_text).expanduser()
                    if index_path.is_file():
                        extra_roots = (index_path.parent,)
                except (OSError, RuntimeError, ValueError):
                    extra_roots = ()
            _rebased, package_reason = _rebase_rust_preview_texture_paths(
                shadow_mesh,
                getattr(preview_context, "material_package_path", ""),
                stop_event=stop_event,
                extra_texture_roots=extra_roots,
            )
            if package_reason:
                texture_unavailable_reason = (
                    texture_unavailable_reason or package_reason
                )
    archive_texture_count = _resolve_rust_archive_texture_fallbacks(
        shadow_mesh,
        preview_context,
        stop_event=stop_event,
    )
    if archive_texture_count > 0:
        preview_material_binding_count = max(
            preview_material_binding_count,
            count_dotnet_own_material_bindings(shadow_mesh),
        )
        texture_unavailable_reason = ""
    else:
        texture_unavailable_reason = (
            concise_rust_texture_unavailable_reason(
                texture_unavailable_reason
            )
            or texture_unavailable_reason
        )
    if preview_material_binding_count > 0:
        from cdmw.services.mesh_preview_material_source import bind_authoring_preview_core_materials
        bind_authoring_preview_core_materials(shadow_mesh, getattr(preview_context, "material_package_path", ""))
    return preview_material_binding_count, texture_unavailable_reason


def _bind_item_set_file_preview_core_materials(
    mesh,
    contexts,
    authoritative_service,
    authoritative_session_id: str,
    session_root: Path,
    stop_event,
):
    """Give one file of a view-only set open, ``contexts[0]``, its Preview Core layers.

    Opened from an Item Finder set (Browse's Mesh button with the set in scope), the
    files had no material package: Browse's is the whole set's, so the editor resolved
    their materials itself and baked every tiled layer into one 256 px map per part
    (Fredric, 2026-11-23). The editable file and each reference piece are bound as an
    editable set binds its pieces: from Browse's set package, else from the file's own
    Preview Core job. Returns that binding's lease, which the caller holds while the
    layers are read, or None when neither binds; the mesh's materials stay as they were.
    """
    from cdmw.domain.cancellation import RunCancelled
    from cdmw.services.mesh_item_set_editing import (
        item_set_material_cache,
        lookup_item_set_browse_material_package,
    )
    from cdmw.services.mesh_preview_material_source import (
        bind_item_set_piece_from_preview_core_package,
        load_preview_core_set_package,
        prepare_item_set_material_source,
    )

    if not contexts:
        return None
    cache = item_set_material_cache(Path(session_root))
    try:
        package_path = lookup_item_set_browse_material_package(authoritative_service, authoritative_session_id)
        set_package = (
            load_preview_core_set_package(package_path, cache_root=cache, stop_event=stop_event)
            if package_path else None
        )
        try:
            lease = bind_item_set_piece_from_preview_core_package(mesh, contexts[0], set_package, stop_event)
        finally:
            if set_package is not None:
                set_package.lease.release()  # the piece holds its own lease
        if lease is None:
            lease = prepare_item_set_material_source(
                mesh, contexts[0], cache, stop_event, require_existing_inputs=False,
            )
    except (RunCancelled, RustMeshCancellationError):
        raise
    except Exception:
        _LOGGER.warning("item_set_primary_preview_core_binding_failed path=%s", getattr(mesh, "path", ""),
                        exc_info=True)
        return None
    return lease


def _configure_shadow_session_seed(
    shadow_service: MeshService,
    shadow_view,
    geometry_layer_seed,
    rigging_seed,
    authoritative_morph_state,
    authoritative_view,
):
    shadow_service._session(shadow_view.session_id).archive_refit_context = geometry_layer_seed.get("archive_refit_context")
    _install_shadow_geometry_layer_seed(
        shadow_service,
        shadow_view.session_id,
        geometry_layer_seed,
    )
    _install_shadow_rigging_seed(
        shadow_service,
        shadow_view.session_id,
        rigging_seed,
    )
    shadow_service.install_morph_session_state(
        shadow_view.session_id,
        authoritative_morph_state,
    )
    shadow_service.prime_morph_profile_cache(
        shadow_view.session_id,
        freeze=True,
    )
    if (
        authoritative_view.output_policy == MeshOutputPolicy.FREE_EDIT.value
        and not authoritative_view.output_destination
        and not authoritative_view.output_destination_ready
        and shadow_view.output_policy == MeshOutputPolicy.FREE_EDIT.value
    ):
        # Imported meshes start in Free Edit before the user chooses an output
        # folder. Keep that guarded state so the editor can show its chooser.
        return shadow_service.session_view(shadow_view.session_id)
    # A package exported from an editor that was then closed without Finish may have the folder.
    destination = authoritative_view.output_destination
    shadow_view = shadow_service.configure_output_policy(
        shadow_view.session_id,
        authoritative_view.output_policy,
        output_destination=str(unused_free_edit_destination(destination)) if destination else "",
    )
    return shadow_view


def _dispose_shadow_morph_seed(authoritative_service: MeshService, authoritative_morph_state):
    try:
        authoritative_service.dispose_morph_session_state(
            authoritative_morph_state
        )
    except Exception:
        try:
            authoritative_service.defer_morph_session_state_disposal(
                authoritative_morph_state
            )
        except Exception:
            pass


def _capability_key(action: str, params: Mapping[str, object]) -> str:
    """The output rule an action answers to: Auto UV can split vertices, the other UV edits cannot."""
    return "uv_auto_unwrap" if action == "uv_transform" and _command_truthy(params.get("auto_uv", False)) else action


@dataclass(slots=True)
class RustMeshAuthoringSession:
    authoritative_service: MeshService
    authoritative_session_id: str
    shadow_service: MeshService
    shadow_session_id: str
    root: Path
    root_identity: tuple[int, int]
    session_id: str
    process_generation: int
    base_revision: int
    base_geometry_layer_revision: int
    base_morph_session_revision: int
    source_weights_available: bool
    manifest_path: Path
    theme: Mapping[str, object]
    preview_material_binding_count: int = 0
    texture_resource_count: int = 0
    hair_file_cache: tuple[bytes, dict[str, object]] | None = None
    cloth_source_cache: tuple[bytes, object, dict[str, object]] | None = field(default=None, repr=False)
    cloth_guide_layout_cache: tuple | None = field(default=None, repr=False)
    cloth_guide_output_cache: tuple | None = field(default=None, repr=False)
    jiggle_source_cache: tuple[bytes, object, dict[str, object]] | None = field(default=None, repr=False)
    item_set_physics_cache: dict[str, dict[str, object]] = field(default_factory=dict, repr=False)
    cloth_collision_inputs: dict[str, tuple[str, object]] = field(default_factory=dict, repr=False)
    # Archive path and exact bytes of body/head PABV inputs picked from the game
    # archives: the sources collision volume edits are made against.
    cloth_collision_sources: dict[str, tuple[str, bytes]] = field(default_factory=dict, repr=False)
    collision_volume_cache: tuple | None = field(default=None, repr=False)
    physics_profile_context: PbdProfileContext | None = field(default=None, repr=False)
    physics_profile_cache: tuple | None = field(default=None, repr=False)
    hair_skin_donor_mesh: ParsedMesh | None = None
    hair_start_mode: str = ""
    archive_refit_material_cache: dict[str, dict[str, object]] = field(default_factory=dict)
    # Per material key: the bindings of parts that take a game material picked in
    # Import Replacement (LOD 0 index to part), and what owns their files.
    existing_material_sources: dict[str, tuple[dict[int, object], object]] = field(default_factory=dict)
    archive_refit_material_references: dict[str, dict[str, object]] = field(default_factory=dict)
    texture_unavailable_reason: str = ""
    # Which parts the editor opened textured (rust_texture_coverage); {} until written.
    texture_coverage: dict[str, object] = field(default_factory=dict)
    # The archive_refit_material_cache entry the editor draws now.
    active_material_key: str = "base"
    # (skipped, total) parts whose composed materials did not fit the limit.
    material_synthesis_budget_parts: tuple[int, int] = (0, 0)
    material_package_path: str = ""
    authoritative_morph_root: Path | None = None
    neutral_appearance: object | None = None
    neutral_source_mesh: ParsedMesh | None = None
    morph_profile_base_fingerprint: str = ""
    acknowledged_morph_profile_fingerprint: str = ""
    max_state_document_bytes: int = 0
    pending_replacement: object | None = None
    # Token of a pending import that Import custom hair mesh started. Applying
    # it converts the hair in the same history step; cancelling leaves it as is.
    pending_hair_import_token: str = ""
    # Why Add New Barber Hairstyle would refuse this session's donor ("" when it
    # would not); None until Hair setup has checked it.
    hair_additive_problem: str | None = None
    replacement_comparison: str = "edit"
    # What the last applied import did with its weights, shown under the parts.
    replacement_weight_notes: tuple[str, ...] = ()
    mesh_island_cache: dict = field(default_factory=dict, repr=False)
    mesh_island_focus: tuple[int, ...] = ()
    viewport_hidden_parts: tuple[int, ...] = ()
    item_set_contexts: tuple = ()
    bounded_item_set_references: dict = field(default_factory=dict, repr=False)
    #: Which set files open read-only and why, said before the editor shows (P5).
    item_set_budget_notice: str = ""
    prepared_item_set_materials: object | None = field(default=None, repr=False)
    #: A view-only set open's editable file: the lease on the Preview Core package its
    #: parts' layers are read from, held while the session lives.
    item_set_primary_material_lease: object | None = field(default=None, repr=False)
    # The first morph query runs beside manifest writing; state_payload takes it.
    morph_state_prefetch: tuple[threading.Thread, dict[str, object]] | None = field(default=None, repr=False)
    #: Milliseconds per stage of the open, for the runtime record (P4 V3).
    open_stage_ms: dict[str, float | str] = field(default_factory=dict, repr=False)
    #: P4 V3: the editor opens before the morph query, which holds the native
    #: service for about two seconds; ``query_deferred_morph_state`` sends it later.
    defer_morph_state: bool = field(default=False, repr=False)
    deferred_morph_ready: bool = field(default=False, repr=False)
    #: P14: when the unfinished edits this editor continued from were saved (0.0: none).
    recovered_edits_at: float = 0.0
    #: The shadow session's revision when the editor opened (-1: not known yet).
    shadow_base_revision: int = -1
    #: The shadow's (revision, layer revision, morph revision) when the editor
    #: opened, or None; read without the session lock (has_unfinished_changes).
    shadow_base_marks: tuple[int, int, int] | None = None
    #: Why unfinished edits that exist were not restored ("" when none were lost).
    recovery_problem: str = ""
    #: The user chose Discard for this session: its close ends the recovery point.
    discard_requested: bool = False
    #: The draft folder the recovery point is kept in, fixed at open (section 8.7 A11).
    recovery_project_root: Path | None = None
    # Copied from the opened session: where Finish Edit Mesh sends the edit back to.
    handoff_target: str = ""
    # The session's Blender Bridge link (`cdmw/services/blender_bridge/controller.py`), made on first use.
    blender_bridge: object | None = None
    # Advances whenever a command or gesture changes the mesh (not selection or presentation).
    mesh_change_generation: int = 0
    # Morph & Refit's live jiggle-transfer preview and the shipped shrink tags
    # (`cdmw/services/mesh_rust_refit_extensions.py`), made by their commands.
    refit_jiggle_preview: dict | None = field(default=None, repr=False)
    refit_shrink_tags: list | None = field(default=None, repr=False)
    refit_shrink_tags_error: str = ""
    # The Batch Queue drawer's outfits (RefitBatchOutfit: entry, bytes, archive set).
    refit_batch_outfits: list = field(default_factory=list, repr=False)
    state_cache: RustMeshStateCache = field(default_factory=RustMeshStateCache, repr=False)
    closed: bool = False
    _cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    _lifecycle_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _protocol_lock: object = field(default_factory=threading.RLock, repr=False)
    _commit_started: bool = field(default=False, repr=False)
    _finish_accepted: bool = field(default=False, repr=False)
    accepted_export_validation: tuple[int, MeshExportValidationReport] | None = field(
        default=None, init=False, repr=False,
    )
    _profile_tree_tainted: bool = field(default=False, repr=False)
    #: The document's one history for mesh and texture edits (B item 4), set by the tab;
    #: every state sent to the editor merges it (``history_fields``).
    shared_history: object | None = field(default=None, init=False, repr=False)
    #: Where this body's tattoos are kept between openings, set by the tab (``tattoo_flow``).
    kept_tattoo_project: Path | None = field(default=None, init=False, repr=False)



    @classmethod
    def create(
        cls,
        authoritative_controller: object,
        root: Path | str,
        *,
        process_generation: int,
        theme: Mapping[str, object] | None = None,
        stop_event: threading.Event | None = None,
        hair_start_mode: str = "",
        item_set_contexts: tuple = (),
        edit_item_set: bool = False,
        progress: Callable[[str], None] | None = None,
        defer_morph_state: bool = False,
    ) -> "RustMeshAuthoringSession":
        def report(message: str) -> None:
            if stop_event is not None and stop_event.is_set():
                raise RustMeshCancellationError("Mesh session preparation was cancelled")
            if progress is not None:
                progress(message)
            if stop_event is not None and stop_event.is_set():
                raise RustMeshCancellationError("Mesh session preparation was cancelled")

        if stop_event is not None and stop_event.is_set():
            raise RustMeshCancellationError("Mesh session preparation was cancelled")
        session_root = Path(root).resolve()
        session_root.mkdir(parents=True, exist_ok=False)
        root_identity = _session_root_identity(session_root)
        # Where the preparation's time goes, recorded with the launch (P4 V4).
        stage_marks: dict[str, float] = {}
        stage_clock = [time.perf_counter()]

        def mark(name: str) -> None:
            now = time.perf_counter()
            stage_marks[f"{name}_ms"] = round((now - stage_clock[0]) * 1000.0, 1)
            stage_clock[0] = now

        try:
            report("Preparing mesh geometry...")
            authoritative_service = getattr(authoritative_controller, "mesh_service", None)
            authoritative_session_id = str(
                getattr(authoritative_controller, "active_session_id", "") or ""
            )
            if not isinstance(authoritative_service, MeshService) or not authoritative_session_id:
                raise RustMeshAuthoringError("CDMW has no authoritative Mesh Edit session")
            authoritative_session = authoritative_service._session(authoritative_session_id)
            preview_context = getattr(
                authoritative_controller,
                _RUST_PREVIEW_MATERIAL_CONTEXT_ATTR,
                None,
            )
            texture_unavailable_reason = str(
                getattr(preview_context, "unavailable_reason", "") or ""
            ).strip()
            (
                authoritative_view, shadow_mesh, geometry_layer_seed, rigging_seed,
                base_morph_session_revision, authoritative_morph_state,
            ) = _capture_shadow_session_seed(authoritative_service, authoritative_session)
            mark("seed_capture")
        except Exception:
            _cleanup_failed_session_root(session_root, root_identity)
            raise
        try:
            report("Preparing mesh materials...")
            bounded_item_set_references, prepared_item_set_materials = {}, None
            item_set_budget_notice = ""
            shadow_mesh.active_lod_index = authoritative_view.lod_index
            replacement_state = authoritative_session.replacement_state
            # P4 V4: on the plain path the materials are bound after the shadow
            # session opens, so its immutable base is copied from the bare mesh
            # (about 0.06 s) instead of with the bound Preview Core material data
            # (1.4 s through the native snapshot's JSON). Sets, archive refits and
            # neutral or replacement coordinates keep the original order.
            materials_after_open = (
                geometry_layer_seed.get("archive_refit_context") is None
                and not edit_item_set
                and authoritative_session.neutral_appearance is None
                and (replacement_state is None or replacement_state.neutral_appearance is None)
            )
            preview_material_binding_count = 0
            # A view-only set open binds its editable file as an editable set binds
            # its pieces; an editable set does that itself below.
            bind_set_primary = bool(item_set_contexts) and not edit_item_set
            item_set_primary_lease = None
            if materials_after_open:
                pass
            elif geometry_layer_seed.get("archive_refit_context") is None:
                preview_material_binding_count, texture_unavailable_reason = _prepare_shadow_mesh_materials(
                    shadow_mesh, preview_context, texture_unavailable_reason, stop_event,
                )
                if bind_set_primary:
                    item_set_primary_lease = _bind_item_set_file_preview_core_materials(
                        shadow_mesh, item_set_contexts, authoritative_service, authoritative_session_id,
                        session_root, stop_event,
                    )
                    if item_set_primary_lease is not None:
                        preview_material_binding_count = count_dotnet_own_material_bindings(shadow_mesh)
                        texture_unavailable_reason = ""
            else:
                preview_material_binding_count = count_dotnet_own_material_bindings(shadow_mesh)
            neutral_appearance = authoritative_session.neutral_appearance
            mark("shadow_materials")
            (
                authoritative_morph_root,
                morph_profile_base_fingerprint,
            ) = _copy_shadow_morph_profiles(authoritative_service.settings, session_root)
            if edit_item_set and geometry_layer_seed.get("archive_refit_context") is None:
                from cdmw.services.mesh_item_set_editing import prepare_editable_item_set
                (shadow_mesh, set_context, item_set_contexts, bounded_item_set_references, prepared_item_set_materials,
                 item_set_budget_notice) = prepare_editable_item_set(
                    authoritative_service, authoritative_session_id, shadow_mesh,
                    tuple(item_set_contexts), stop_event, report, session_root, root_identity)
                geometry_layer_seed["archive_refit_context"] = set_context
                geometry_layer_seed["layers"] = [{"layer_id": "base", "name": "Base mesh", "base": True,
                    "visible": True, "submesh_indices": tuple(range(len(shadow_mesh.submeshes)))}]
                geometry_layer_seed["active_layer_id"] = "base"
                geometry_layer_seed["copy_counter"] = 0
                neutral_appearance = None
            replacement_state = authoritative_session.replacement_state
            if replacement_state is not None and replacement_state.neutral_appearance is not None:
                neutral_appearance = replacement_state.neutral_appearance
                if replacement_state.neutral_coordinates:
                    from cdmw.services.mesh_replacement_output import replacement_source_mesh
                    from cdmw.modding.mesh_parser import parse_mesh
                    shadow_mesh = replacement_source_mesh(shadow_mesh, replacement_state,
                        parse_mesh(authoritative_session.original_data, replacement_state.target_path))
            neutral_source_mesh = shadow_mesh if neutral_appearance is not None else None
            refit_context = geometry_layer_seed.get("archive_refit_context")
            if refit_context is not None:
                from cdmw.services.mesh_archive_refit import transform_archive_refit_mesh
                from cdmw.services.mesh_asset_context import is_item_set
                if is_item_set(refit_context):
                    neutral_appearance = None
                    if item_set_contexts:
                        editable = {asset.entry.identity for asset in refit_context.assets}
                        references = tuple(context for context in item_set_contexts[1:]
                                           if context.selected_entry.identity not in editable)
                        item_set_contexts = (item_set_contexts[0], *references) if references else ()
                if not refit_context.neutral_coordinates:
                    shadow_mesh = transform_archive_refit_mesh(shadow_mesh, refit_context, to_neutral=True)
                    geometry_layer_seed["archive_refit_context"] = replace(refit_context, neutral_coordinates=True)
            elif neutral_appearance is not None:
                shadow_mesh = neutral_appearance.to_neutral(shadow_mesh)
            if stop_event is not None and stop_event.is_set():
                raise RustMeshCancellationError(
                    "Mesh session preparation was cancelled"
                )
            _detach_shadow_layer_project(shadow_mesh, session_root)
            mark("morph_profiles_and_set")
            if edit_item_set:
                from cdmw.services.mesh_item_set_editing import LAST_ITEM_SET_PREPARATION_MS

                stage_marks.update({f"set_{key}": value for key, value in LAST_ITEM_SET_PREPARATION_MS.items()})
            session_id = f"rust-mesh:{uuid4()}"
            shadow_service = MeshService(
                settings=_ShadowSettings(session_root / "settings.ini"),
                max_history=authoritative_service.max_history,
                max_history_bytes=authoritative_service.max_history_bytes,
            )
            # The base copy the open makes skips the bound Preview Core material
            # sources (presentation data, and most of the copy's JSON); the working
            # parts get them back at once (P4 V4).
            from cdmw.services.mesh_preview_material_source import (
                restore_preview_core_sources, set_aside_preview_core_sources,
            )

            set_aside = set_aside_preview_core_sources(shadow_mesh)
            authoritative_base = authoritative_session.base_mesh
            shadow_parts = tuple(shadow_mesh.submeshes or ())
            base_parts = tuple(authoritative_base.submeshes or ())
            can_share_base = (
                materials_after_open
                and not set_aside
                and authoritative_session.revision == 0
                and not authoritative_session.edit_operations
                and not authoritative_session.undo_stack
                and not authoritative_session.mesh_layer_loaded_generation
                and authoritative_base is not shadow_mesh
                and len(base_parts) == len(shadow_parts)
                and int(getattr(authoritative_base, "active_lod_index", 0) or 0)
                == int(getattr(shadow_mesh, "active_lod_index", 0) or 0)
                and bool(getattr(authoritative_base, "lod_levels", None))
                == bool(getattr(shadow_mesh, "lod_levels", None))
                and all(
                    len(tuple(base_part.vertices or ())) == len(tuple(shadow_part.vertices or ()))
                    and len(tuple(base_part.faces or ())) == len(tuple(shadow_part.faces or ()))
                    for base_part, shadow_part in zip(base_parts, shadow_parts)
                )
            )
            try:
                open_kwargs: dict[str, object] = {
                    "session_id": f"{session_id}:shadow",
                    "mode": authoritative_view.mode,
                    "load_layer_project": False,
                    "adopt_owned_mesh": True,
                }
                if can_share_base:
                    open_kwargs["shared_base_mesh"] = authoritative_base
                shadow_view = shadow_service.open_edit_session(
                    shadow_mesh,
                    **open_kwargs,
                )
            finally:
                restore_preview_core_sources(set_aside)
            mark("shadow_open")
            if materials_after_open:
                adopted = shadow_service._session(shadow_view.session_id).working_mesh
                preview_material_binding_count, texture_unavailable_reason = _prepare_shadow_mesh_materials(
                    adopted, preview_context, texture_unavailable_reason, stop_event,
                )
                if bind_set_primary:
                    item_set_primary_lease = _bind_item_set_file_preview_core_materials(
                        adopted, item_set_contexts, authoritative_service, authoritative_session_id,
                        session_root, stop_event,
                    )
                    if item_set_primary_lease is not None:
                        preview_material_binding_count = count_dotnet_own_material_bindings(adopted)
                        texture_unavailable_reason = ""
                mark("shadow_materials_after_open")
            shadow_session = shadow_service._session(shadow_view.session_id)
            if neutral_appearance is not None:
                shadow_session.displayed_appearance = neutral_appearance
                shadow_session.base_mesh_is_original_parse = False
            elif opened_on_changed_parts(authoritative_session, shadow_session.base_mesh):
                shadow_session.base_mesh_is_original_parse = False
            if neutral_appearance is not None or not shadow_session.base_mesh_is_original_parse:
                shadow_session.source_coordinate_base_mesh = (
                    authoritative_session.base_mesh if authoritative_session.base_mesh_is_original_parse else None
                )
        except Exception:
            _dispose_shadow_morph_seed(authoritative_service, authoritative_morph_state)
            try:
                _cleanup_failed_session_root(session_root, root_identity)
            except Exception:
                pass
            raise
        try:
            # Older drafts retained the edited XML but had no frozen donor textures.
            # Resolve missing maps on the prepare worker, never on the UI thread.
            archive_source = getattr(preview_context, "archive_source", None)
            if replacement_state is not None and archive_source is not None:
                from cdmw.services.mesh_existing_materials import capture_existing_material_textures
                replacement_state = capture_existing_material_textures(
                    shadow_mesh, replacement_state, archive_source, stop_event)
            shadow_session = shadow_service._session(shadow_view.session_id)
            if replacement_state is not None and replacement_state.neutral_appearance is not None:
                replacement_state = replace(replacement_state, neutral_coordinates=True)
            use_replacement_state(shadow_session, replacement_state)
            shadow_session.hair_state = authoritative_session.hair_state
            shadow_view = _configure_shadow_session_seed(
                shadow_service, shadow_view, geometry_layer_seed, rigging_seed,
                authoritative_morph_state, authoritative_view,
            )
            mark("shadow_seeds")
            instance = cls(
                authoritative_service=authoritative_service,
                authoritative_session_id=authoritative_session_id,
                shadow_service=shadow_service,
                shadow_session_id=shadow_view.session_id,
                root=session_root,
                root_identity=root_identity,
                session_id=session_id,
                process_generation=max(1, int(process_generation)),
                base_revision=int(authoritative_view.revision),
                base_geometry_layer_revision=max(
                    0,
                    int(geometry_layer_seed.get("layer_revision", 0) or 0),
                ),
                base_morph_session_revision=base_morph_session_revision,
                source_weights_available=_source_weights_available(
                    shadow_service._session(shadow_view.session_id).base_mesh
                ),
                manifest_path=session_root / "manifest.json",
                theme=dict(theme or {}),
                hair_start_mode=hair_start_mode if hair_start_mode in {"generated", "existing"} else "",
                preview_material_binding_count=preview_material_binding_count,
                texture_unavailable_reason=texture_unavailable_reason,
                material_package_path=str(
                    getattr(preview_context, "material_package_path", "") or ""
                ).strip(),
                physics_profile_context=getattr(
                    preview_context, "physics_profile_context", None,
                ),
                authoritative_morph_root=authoritative_morph_root,
                neutral_appearance=neutral_appearance,
                neutral_source_mesh=neutral_source_mesh,
                morph_profile_base_fingerprint=morph_profile_base_fingerprint,
                acknowledged_morph_profile_fingerprint=morph_profile_base_fingerprint,
                viewport_hidden_parts=tuple(authoritative_session.viewport_hidden_parts),
                item_set_contexts=tuple(item_set_contexts),
                bounded_item_set_references=bounded_item_set_references,
                item_set_budget_notice=item_set_budget_notice,
                prepared_item_set_materials=prepared_item_set_materials,
                item_set_primary_material_lease=item_set_primary_lease,
                handoff_target=str(getattr(authoritative_session, "handoff_target", "") or ""),
            )
            if authoritative_morph_root is not None:
                (authoritative_morph_root.parent / "mesh_presets").mkdir(parents=True, exist_ok=True)
            instance.recovered_edits_at = instance._attach_editor_recovery(authoritative_session)
            try:
                instance.shadow_base_revision = int(
                    instance.shadow_service.session_view(instance.shadow_session_id).revision)
                instance.shadow_base_marks = instance._shadow_marks()
            except Exception:
                instance.shadow_base_revision = -1
            report("Preparing Mesh Editor files...")
            instance.defer_morph_state = bool(defer_morph_state)
            instance.open_stage_ms.update(stage_marks)
            instance._write_initial_manifest(stop_event=stop_event, progress=report)
            mark("files")
            instance.open_stage_ms.update(stage_marks)
            report("Checking the prepared Mesh Editor session...")
            _validate_owned_session_tree(session_root, root_identity)
            return instance
        except Exception:
            try:
                shadow_service.close_edit_session(
                    shadow_view.session_id,
                    force_without_saving=True,
                )
            except Exception:
                pass
            try:
                _cleanup_failed_session_root(session_root, root_identity)
            except Exception:
                pass
            raise
        finally:
            _dispose_shadow_morph_seed(authoritative_service, authoritative_morph_state)

    def _attach_editor_recovery(self, authoritative_session: object) -> float:
        """Keep the shadow's unfinished state beside the draft, and pick one up (P14)."""

        project_path = getattr(authoritative_session, "mesh_layer_project_path", None)
        source_hash = str(getattr(authoritative_session, "mesh_asset_source_hash", "") or "")
        if project_path is None or len(source_hash) != 64:
            return 0.0
        plan = getattr(authoritative_session, "mesh_draft_plan", None)
        draft = (plan, archive_source(authoritative_session)) if plan is not None else None
        self.recovery_project_root = Path(project_path).parent
        try:
            base_generation, finished_generation = self.authoritative_service.settle_editor_recovery(
                self.authoritative_session_id)
            restored = self.shadow_service.attach_editor_recovery(
                self.shadow_session_id, Path(project_path), source_hash,
                base_generation=base_generation,
                finished_generation=finished_generation,
                draft=draft,
                source_mesh=(authoritative_session.base_mesh
                             if getattr(authoritative_session, "base_mesh_is_original_parse", False) else None),
            )
            shadow = self.shadow_service._session(self.shadow_session_id)
            self.recovery_problem = str(getattr(shadow, "history_recovery_problem", "") or "")
            return restored
        except Exception as exc:
            # Recovery is a safety net; the editor opens without it, and says so.
            self.recovery_problem = f"Unfinished Mesh Editor edits could not be restored ({type(exc).__name__}: {exc})."
            return 0.0

    def _end_editor_recovery(self, *, after_draft_save: bool = False) -> None:
        """The edits were finished or discarded: their recovery point goes.

        ``after_draft_save`` (Finish): the shadow stops writing it now, and the
        draft's next save, which holds the finished edits, removes it.
        """

        from cdmw.services import mesh_history_journal as journal

        try:
            self.shadow_service.detach_editor_recovery(self.shadow_session_id, clear=False)
            if after_draft_save:
                self.authoritative_service.clear_editor_recovery_after_next_save(self.authoritative_session_id)
                return
        except Exception:
            pass
        # Discard: the folder fixed at open, whatever closed first (section 8.7 A11).
        project_root = self.recovery_project_root
        if project_root is not None:
            with journal.project_lock(project_root):
                journal.clear_editor_recovery(project_root)

    def _require_open(self) -> None:
        if self.closed:
            raise RustMeshProtocolError("Mesh authoring session is closed")

    def request_cancel(self) -> bool:
        """Linearize Cancel ahead of Finish when publication has not started.

        Returning ``False`` means the atomic authoritative commit already owns
        the publication boundary.  Callers must then wait for its terminal
        result and must not report that the authoritative mesh was unchanged.
        """

        with self._lifecycle_lock:
            if self._finish_accepted or self._commit_started:
                return False
            self._cancel_event.set()
            return True

    def _raise_if_cancelled(
        self,
        stop_event: threading.Event | None = None,
    ) -> None:
        if self._cancel_event.is_set() or (stop_event is not None and stop_event.is_set()):
            raise RustMeshCancellationError(
                "Edit Mesh Finish was cancelled before authoritative publication."
            )

    def _require_authoring_enabled(self, operation: str) -> None:
        view = self.shadow_service.session_view(self.shadow_session_id)
        if view.authoring_enabled:
            return
        reason = str(view.output_policy_reason or "").strip()
        raise RustMeshValidationError(
            reason or f"Edit Mesh cannot {operation} under the current output policy."
        )

    def _prepared_mesh_document(self, mesh: ParsedMesh) -> PreparedMeshDocument:
        session = self.shadow_service._session(self.shadow_session_id)
        cached = self.state_cache.document_payload(session, mesh)
        if cached is not None:
            return cached
        try:
            # Free Edit imports use the generic renderer document format. The
            # service keeps their real source format and output-policy guards.
            prepared = PreparedMeshDocument(encode_mesh_document(
                _mesh_document_arrays(
                    mesh,
                    allow_preview_formats=session.output_policy == MeshOutputPolicy.FREE_EDIT.value,
                ), max_payload_bytes=RUST_MESH_MAX_PAYLOAD_BYTES))
        except BinaryMeshDocumentError as exc:
            self.state_cache.discard_pending_document()
            raise RustMeshProtocolError(str(exc)) from exc
        if len(prepared.data) <= RUST_MESH_MAX_PAYLOAD_BYTES:
            self.state_cache.remember_document(session, mesh, prepared)
        return prepared

    @_with_pinned_session_root
    def _write_mesh_document(self, name: str) -> dict[str, object]:
        # Session preparation owns this shadow exclusively until the manifest
        # is complete, so another full geometry clone only delays first paint.
        name = str(Path(name).with_suffix(".bin"))
        mesh = self.shadow_service.working_mesh(self.shadow_session_id, clone=False)
        if self.replacement_comparison == "output":
            snapshot = self.shadow_service.capture_export_snapshot(self.shadow_session_id)
            output = self.shadow_service._replacement_output_for_snapshot(snapshot)
            from cdmw.modding.mesh_parser import parse_mesh
            mesh = parse_mesh(output.data, snapshot.replacement_state.target_path)
        elif self.replacement_comparison == "original":
            from cdmw.modding.mesh_parser import parse_mesh
            session = self.shadow_service._session(self.shadow_session_id)
            mesh = parse_mesh(session.original_data, session.base_mesh.path)
        if self.replacement_comparison != "edit" and self.neutral_appearance is not None:
            mesh = self.neutral_appearance.to_neutral(mesh)
        if _STATE_FILE_RE.fullmatch(name) is not None:
            reference = _atomic_write_state_payload(
                self.root,
                name,
                self._prepared_mesh_document(mesh),
                element_count=sum(len(level) for level in _mesh_lods(mesh)),
                expected_root_identity=self.root_identity,
            )
            self.max_state_document_bytes = max(
                self.max_state_document_bytes,
                int(reference["byte_length"]),
            )
            return reference
        reference = _atomic_write_payload(
            self.root,
            name,
            self._prepared_mesh_document(mesh),
            data_type=BINARY_MESH_DOCUMENT_TYPE,
            element_count=sum(len(level) for level in _mesh_lods(mesh)),
            expected_root_identity=self.root_identity,
        )
        self.max_state_document_bytes = max(
            self.max_state_document_bytes,
            int(reference["byte_length"]),
        )
        return reference

    def _hair_import_pending(self) -> bool:
        pending = self.pending_replacement
        return bool(self.pending_hair_import_token) and pending is not None and pending.token == self.pending_hair_import_token

    def _preflight_mesh_document_capacity(
        self,
        mesh: ParsedMesh,
        *,
        expansion_factor: int = 1,
    ) -> int:
        try:
            data_length = len(self._prepared_mesh_document(mesh).data)
        except RustMeshProtocolError as exc:
            if isinstance(exc.__cause__, BinaryMeshDocumentSizeError):
                raise RustMeshProtocolError(
                    "Mesh command would exceed the 512 MiB state payload limit") from exc
            raise
        projected_length = max(
            self.max_state_document_bytes,
            data_length * max(1, int(expansion_factor)),
        )
        if projected_length > RUST_MESH_MAX_PAYLOAD_BYTES:
            self.state_cache.discard_pending_document()
            raise RustMeshProtocolError(
                "Mesh command would exceed the 512 MiB state payload limit"
            )
        entry_count, total_bytes = _projected_state_payload_usage(
            self.root,
            projected_length,
            expected_root_identity=self.root_identity,
        )
        if entry_count > _SESSION_MAX_ENTRIES:
            self.state_cache.discard_pending_document()
            raise RustMeshProtocolError("Mesh session contains too many owned entries")
        if total_bytes > _SESSION_MAX_TOTAL_BYTES:
            self.state_cache.discard_pending_document()
            raise RustMeshProtocolError(
                "Mesh command would exceed the 768 MiB aggregate limit"
            )
        return data_length

    def _preflight_current_command_document(self, command: str) -> None:
        factor = 1
        if command == "layer_paste":
            factor = 4
        elif command.startswith("morph_") or command.startswith("refit_"):
            factor = 2
        mesh = self.shadow_service.working_mesh(self.shadow_session_id, clone=False)
        self._preflight_mesh_document_capacity(mesh, expansion_factor=factor)

    def _preflight_topology_command(self, command: MeshEditCommand) -> int:
        """Bound whole-part deletion by the source size; measure other edits on a clone."""

        if command.action == "delete" and _command_truthy(command.params.get("delete_parts")):
            # Whole-part deletion can only shrink the already admitted document.
            # Its current size is a conservative bound, so no disposable mesh
            # clone/session is needed. The real command still owns native
            # validation, atomic mutation and history below this preflight.
            return self._preflight_mesh_document_capacity(
                self.shadow_service.working_mesh(self.shadow_session_id, clone=False)
            )
        source_mesh = self.shadow_service.working_mesh(
            self.shadow_session_id,
            clone=True,
        )
        source_topology = _mesh_topology_counts(source_mesh)
        preflight_service = MeshService(
            max_history=1,
            max_history_bytes=self.shadow_service.max_history_bytes,
        )
        preflight_session_id = f"{self.session_id}:topology-preflight:{uuid4()}"
        preflight_service.open_edit_session(
            source_mesh,
            session_id=preflight_session_id,
            mode="edit",
            load_layer_project=False,
        )
        try:
            preflight_service.apply_command(preflight_session_id, command)
            candidate = preflight_service.working_mesh(
                preflight_session_id,
                clone=False,
            )
            if command.action not in {"delete", "separate"}:
                # Delete removes a part and Separate moves all of it into a new one. Any other
                # edit that leaves a part empty, such as a Merge of all of it, is a mistake.
                for before, after in zip(source_mesh.submeshes, candidate.submeshes):
                    if before.faces and not after.faces:
                        raise RustMeshValidationError(
                            f"{command.label} would leave {before.name} without faces. Select fewer faces, "
                            "or use Delete to remove the part.")
            if (
                command.action == "generate_tangents"
                and self.shadow_service.session_view(
                    self.shadow_session_id
                ).output_policy
                == MeshOutputPolicy.EXACT_GAME_ASSET.value
                and _mesh_topology_counts(candidate) != source_topology
            ):
                raise RustMeshValidationError(
                    "Generate Tangents would split vertices along a UV seam, and Exact output "
                    "cannot add vertices. Choose Free Edit before generating tangents for this mesh."
                )
            return self._preflight_mesh_document_capacity(candidate)
        finally:
            preflight_service.close_edit_session(
                preflight_session_id,
                force_without_saving=True,
            )

    def _geometry_layer_capability(self, action: str):
        view = self.shadow_service.session_view(self.shadow_session_id)
        return geometry_layer_authoring_capability(
            action,
            mesh_format=view.mesh_format,
            lod_index=view.lod_index,
            output_policy=view.output_policy,
            free_edit_destination_ready=view.output_destination_ready,
            rebuilds_parts=session_rebuilds_parts(self.shadow_service._session(self.shadow_session_id)),
        )

    def _require_mesh_action_policy(
        self,
        action: str,
        params: Mapping[str, object],
        selection: MeshEditSelection,
    ) -> None:
        from cdmw.services.mesh_asset_context import is_item_set
        capability_key = _capability_key(action, params)
        shadow_session = self.shadow_service._session(self.shadow_session_id)
        whole_parts = action == "delete" and _command_truthy(params.get("delete_parts", False))
        if capability_key in ITEM_SET_REBUILD_ACTIONS and (
                is_item_set(shadow_session.archive_refit_context)
                or session_rebuilds_parts(shadow_session) and not (
                    whole_parts and selects_file_parts(shadow_session, selection))):
            # The service keeps the edit inside one source file, and the writer
            # rebuilds a part whose lineage the exact route cannot prove. A part
            # made while editing is not in the file, so it can be deleted whole.
            return
        if (capability_key in ITEM_SET_REBUILD_ACTIONS and not whole_parts
                and replacement_rebuilds_parts(shadow_session)):
            if capability_key == "separate":
                raise RustMeshValidationError(SEPARATE_REFUSAL)
            return
        view = self.shadow_service.session_view(self.shadow_session_id)
        if whole_parts and view.output_policy != MeshOutputPolicy.FREE_EDIT.value:
            # The same refusal the editor's Parts list gives. Exact output keeps
            # the source Part table, so Finish would fail on the changed count.
            raise RustMeshValidationError(
                "Deleting whole parts requires Free Edit. To remove a part from the exported "
                "game file, untick Include instead."
            )
        capability = action_authoring_capability(
            capability_key,
            mesh_format=view.mesh_format,
            lod_index=view.lod_index,
            output_policy=view.output_policy,
            free_edit_destination_ready=view.output_destination_ready,
        )
        if capability is None or capability.authorable:
            return
        raise RustMeshValidationError(
            capability.message or f"This output cannot save the command {action}."
        )

    def _apply_geometry_command(self, command: MeshEditCommand):
        session = self.shadow_service._session(self.shadow_session_id)
        if replacement_rebuilds_parts(session):
            if command.action in COPYING_ACTIONS:
                return copy_inside_parts(self.shadow_service, self.shadow_session_id, command)
            if _capability_key(command.action, command.params) in ITEM_SET_REBUILD_ACTIONS and cloth_follows_edit(
                    session, command):
                return edit_cloth_parts(self.shadow_service, self.shadow_session_id, command)
        return self.shadow_service.apply_command(self.shadow_session_id, command)

    def _mesh_action_command(self, args: Mapping[str, object]) -> MeshEditCommand:
        _require_argument_keys(args, _RUST_MESH_ACTION_ARGUMENTS, "mesh_action")
        action = str(args.get("action", "") or "").strip().lower()
        allowed_params = _HOST_MESH_ACTION_PARAMS.get(action)
        if allowed_params is None:
            raise RustMeshProtocolError(
                f"Unsupported Mesh authoring action: {action or '(empty)'}"
            )
        raw_params = args.get("params", {})
        if not isinstance(raw_params, Mapping):
            raise RustMeshProtocolError("Mesh authoring action params must be an object")
        params = {str(key): value for key, value in raw_params.items()}
        unexpected_params = sorted(set(params) - allowed_params)
        if unexpected_params:
            raise RustMeshProtocolError(
                "Mesh authoring action received unsupported params: "
                + ", ".join(unexpected_params)
            )
        selection = _require_explicit_selection(
            self.shadow_service,
            self.shadow_session_id,
            args.get("selection"),
        )
        self._require_mesh_action_policy(action, params, selection)
        if action == "copy_normals":
            params["source_mesh"] = self.shadow_service.original_normals_source(self.shadow_session_id, selection)
        label_value = args.get("label", "")
        if label_value is not None and not isinstance(label_value, str):
            raise RustMeshProtocolError("Mesh authoring action label must be text")
        label = str(label_value or "").strip()
        if len(label) > 128:
            raise RustMeshProtocolError(
                "Mesh authoring action label exceeds the 128-character limit"
            )
        return MeshEditCommand(
            action,
            selection=selection,
            params=params,
            mode="edit",
            label=label or action.replace("_", " ").title(),
        )

    def _topology_command(self, args: Mapping[str, object]) -> MeshEditCommand:
        """Validate one integrated Rust topology request before native preflight."""

        _require_argument_keys(args, _RUST_TOPOLOGY_ARGUMENTS, "topology")
        action = str(args.get("action", "") or "").strip().lower()
        allowed_params = _HOST_TOPOLOGY_ACTION_PARAMS.get(action)
        if allowed_params is None:
            raise RustMeshProtocolError(
                f"Unsupported Mesh topology command: {action or '(empty)'}"
            )
        raw_params = args.get("params", {})
        if not isinstance(raw_params, Mapping):
            raise RustMeshProtocolError("Mesh topology params must be an object")
        params = {str(key): value for key, value in raw_params.items()}
        unexpected_params = sorted(set(params) - allowed_params)
        if unexpected_params:
            raise RustMeshProtocolError(
                "Mesh topology command received unsupported params: "
                + ", ".join(unexpected_params)
            )
        selection = _require_explicit_selection(
            self.shadow_service,
            self.shadow_session_id,
            args.get("selection"),
        )
        if action == "delete" and _command_truthy(params.get("delete_parts")):
            mesh = self.shadow_service.working_mesh(
                self.shadow_session_id,
                clone=False,
            )
            selected_parts = {
                int(index)
                for index in selection.source_indices
                if 0 <= int(index) < len(mesh.submeshes)
            }
            if not selected_parts:
                raise RustMeshValidationError(
                    "Delete Part requires at least one explicitly selected Part."
                )
            if len(selected_parts) >= len(mesh.submeshes):
                raise RustMeshValidationError(
                    "Delete Part cannot remove every Part because the editable mesh must retain geometry."
                )
        self._require_mesh_action_policy(action, params, selection)
        label_value = args.get("label", "")
        if label_value is not None and not isinstance(label_value, str):
            raise RustMeshProtocolError("Mesh topology label must be text")
        label = str(label_value or "").strip()
        if len(label) > 128:
            raise RustMeshProtocolError(
                "Mesh topology label exceeds the 128-character limit"
            )
        return MeshEditCommand(
            action,
            selection=selection,
            params=params,
            mode="edit",
            label=label or action.replace("_", " ").title(),
        )

    def _apply_explicit_rig_selection(
        self,
        args: Mapping[str, object],
        *,
        allowed: frozenset[str],
        command: str,
    ) -> MeshEditSelection:
        _require_argument_keys(args, allowed, command)
        selection = _require_explicit_selection(
            self.shadow_service,
            self.shadow_session_id,
            args.get("selection"),
        )
        return selection

    def _run_rig_weight_command(
        self,
        command: str,
        args: Mapping[str, object],
    ) -> object:
        from cdmw.services.mesh_rust_rig_tools import RIG_ROW_ARGUMENTS, RIG_ROW_COMMANDS
        allowed = (
            _RUST_RIG_ADJUST_ARGUMENTS
            if command == "rig_adjust_weight"
            else RIG_ROW_ARGUMENTS.get(command, _RUST_RIG_SELECTION_ARGUMENTS)
        )
        selection = self._apply_explicit_rig_selection(
            args,
            allowed=allowed,
            command=command,
        )
        if command == "rig_transfer_reference_weights" and ("donor_path" in args or "source" in args):
            # A PAC file or game archive donor: read and named once, before any lock or worn-set split.
            from cdmw.services.mesh_rust_rig_tools import outside_donor_arguments
            args = outside_donor_arguments(self, args)
        from cdmw.services.mesh_asset_context import is_item_set
        if is_item_set(self.shadow_service._session(self.shadow_session_id).archive_refit_context):
            from cdmw.services.mesh_item_set_weights import edit_item_set_weights
            return edit_item_set_weights(self, command, args, selection)
        delta = (
            _finite_command_float(args.get("delta"), "rig weight delta")
            if command == "rig_adjust_weight"
            else 0.0
        )
        session = self.shadow_service._session(self.shadow_session_id)
        with session.export_lock:
            capability = _rust_skin_weight_capability(session, cache=self.state_cache)
            if not capability.enabled:
                raise RustMeshValidationError(capability.reason)
            selected_submeshes = set(selection.vertex_map()) | set(
                selection.source_indices
            )
            if not selected_submeshes:
                raise RustMeshValidationError(
                    "Select vertices or whole parts before you change weights."
                )
            unsupported = sorted(
                selected_submeshes - set(capability.eligible_submesh_indices)
            )
            if unsupported:
                parts = session.working_mesh.submeshes
                names = ", ".join(str(parts[index].name or index) for index in unsupported if index < len(parts))
                raise RustMeshValidationError(
                    f"The weights of {names} cannot be changed: vertices of a cloth part were added or removed, or the game file stores them in another form."
                )
            selected_bone_index = int(getattr(session, "selected_bone_index", -1))
            palette_slot = capability.skeleton_bone_to_palette_slot.get(
                selected_bone_index
            )
            if command == "rig_adjust_weight" and palette_slot is None:
                raise RustMeshValidationError(
                    "This model does not use the selected bone, so nothing can be weighted to it."
                )
            if command == "rig_adjust_weight":
                # Reject unrepresentable rows before the live service changes
                # either weights or history (including an existing Redo branch).
                for submesh_index, vertex_indices in selection.vertex_map().items():
                    submesh = session.working_mesh.submeshes[submesh_index]
                    for vertex_index in vertex_indices:
                        positive = {
                            bone: weight
                            for bone, weight in zip(
                                submesh.bone_indices[vertex_index],
                                submesh.bone_weights[vertex_index],
                            )
                            if weight > 0.0
                        }
                        if (len(positive) == 1 and palette_slot in positive
                                and positive[palette_slot] + delta <= 0.0):
                            raise RustMeshValidationError(
                                "Skin-weight edit would leave a vertex without any bones, "
                                "outside the exact PAC contract. Keep at least one influence."
                            )
                        if submesh_index in capability.replacement_submesh_indices:
                            # An imported part's records are new six-lane records.
                            if (len(positive) == PAC_SKIN_PALETTE_SLOTS
                                    and palette_slot not in positive and 0.0 < delta < 1.0):
                                raise RustMeshValidationError(
                                    "A game vertex holds six bones. "
                                    "Remove an existing influence before adding another."
                                )
                            continue
                        capacity = _pac_skin_row_capacity(
                            session.original_data,
                            submesh.source_vertex_offsets[vertex_index],
                        )
                        if (capacity == 4 and len(positive) == capacity
                                and palette_slot not in positive and 0.0 < delta < 1.0):
                            raise RustMeshValidationError(
                                "Skin-weight edit would exceed the exact PAC contract: "
                                "cloth vertices support only four skeletal influences. "
                                "Remove an existing influence before adding another."
                            )
            before_rows = {
                submesh_index: (
                    tuple(
                        tuple(row or ())
                        for row in session.working_mesh.submeshes[
                            submesh_index
                        ].bone_indices
                    ),
                    tuple(
                        tuple(row or ())
                        for row in session.working_mesh.submeshes[
                            submesh_index
                        ].bone_weights
                    ),
                )
                for submesh_index in selected_submeshes
            }
            previous_selection = session.selection
            session.selection = selection
            try:
                if command == "rig_adjust_weight":
                    result = self.shadow_service.adjust_selected_vertex_bone_weight(
                        self.shadow_session_id,
                        delta,
                        bone_index=palette_slot,
                    )
                elif command == "rig_normalize_weights":
                    result = self.shadow_service.normalize_selected_vertex_weights(
                        self.shadow_session_id
                    )
                elif command in RIG_ROW_COMMANDS:
                    from cdmw.services.mesh_rust_rig_tools import run_rig_row_command
                    result = run_rig_row_command(self, command, args, session, selection, capability)
                else:
                    result = self.shadow_service.transfer_selected_vertex_weights_from_source(
                        self.shadow_session_id
                    )
            except Exception:
                session.selection = previous_selection
                raise
            changed_submeshes = tuple(
                submesh_index
                for submesh_index in sorted(selected_submeshes)
                if before_rows[submesh_index]
                != (
                    tuple(
                        tuple(row or ())
                        for row in session.working_mesh.submeshes[
                            submesh_index
                        ].bone_indices
                    ),
                    tuple(
                        tuple(row or ())
                        for row in session.working_mesh.submeshes[
                            submesh_index
                        ].bone_weights
                    ),
                )
            )
            if changed_submeshes:
                from cdmw.services.mesh_single_file_rebuild import file_mesh, part_owner
                base_parts = (
                    getattr(session, "source_coordinate_base_mesh", None) or session.base_mesh
                ).submeshes
                invalid = tuple(
                    submesh_index
                    for submesh_index in changed_submeshes
                    if not (
                        replacement_skin_part_safe(
                            base_parts[submesh_index if submesh_index < len(base_parts)
                                       else part_owner(file_mesh(session), session.working_mesh.submeshes[submesh_index])],
                            session.working_mesh.submeshes[submesh_index],
                            len(capability.palette),
                        )
                        if submesh_index in capability.replacement_submesh_indices
                        else _safe_pac_skin_rows(
                            session.working_mesh.submeshes[submesh_index],
                            len(session.working_mesh.submeshes[submesh_index].vertices),
                            len(capability.palette),
                            session.original_data,
                        )
                    )
                )
                if invalid:
                    self.shadow_service.rollback_last_history_step(self.shadow_session_id)
                    session.selection = previous_selection
                    raise RustMeshValidationError(
                        "Skin-weight edit produced a row outside the exact PAC contract; the edit was rolled back."
                    )
                from cdmw.domain.mesh.skin_weight_edits import SKIN_ROW_FINGERPRINTS, skin_row_fingerprints

                operations = list(tuple(session.edit_operations))
                for submesh_index in changed_submeshes:
                    if submesh_index in capability.replacement_submesh_indices:
                        # The replacement writer encodes an imported part's
                        # current rows; there are no original records to prove.
                        continue
                    submesh = session.working_mesh.submeshes[submesh_index]
                    before_indices, before_weights = before_rows[submesh_index]
                    changed_rows = [index for index in range(len(submesh.vertices))
                                    if (before_indices[index], before_weights[index])
                                    != (submesh.bone_indices[index], submesh.bone_weights[index])]
                    operations.append(
                        {
                            "operation": "replace_skin_weights_same_count",
                            "lod_index": 0,
                            "submesh_index": submesh_index,
                            "vertex_count": len(submesh.vertices or ()),
                            "source": RUST_MESH_EDIT_BACKEND,
                            "created_by": "CDMW Edit Mesh",
                            "metadata": {
                                "contract": "cdmw_exact_pac_skin_weights_v1",
                                "layout": PAC_SKIN_WEIGHT_LAYOUT,
                                "vertex_stride": 40,
                                "palette_size": len(capability.palette),
                                "service_action": command,
                                SKIN_ROW_FINGERPRINTS: skin_row_fingerprints(submesh, changed_rows),
                            },
                        }
                    )
                session.edit_operations = tuple(operations)
            if previous_selection != selection:
                session.selection_revision += 1
            return result

    @_with_pinned_session_root
    def _write_initial_manifest(
        self,
        *,
        stop_event: threading.Event | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        try:
            self._write_initial_manifest_files(stop_event=stop_event, progress=progress)
            self._hand_over_session_files()
        finally:
            # Never leave a query running against a session whose open failed.
            prefetch = self.morph_state_prefetch
            self.morph_state_prefetch = None
            if prefetch is not None:
                started = time.perf_counter()
                prefetch[0].join()
                self.open_stage_ms["morph_join_ms"] = round((time.perf_counter() - started) * 1000.0, 1)

    def _hand_over_session_files(self) -> list[str]:
        """Leave the session folder as the helper's startup check takes it, after the
        manifest is written (at open and at Retry).

        The helper opens a folder holding only what its manifest declares: the manifest's
        files, and the files inside each material state it declares. Everything else goes:
        textures named for an earlier open, material states it does not declare (it takes
        the original and the active one), a dead helper's transaction files and capture
        folder. A material state removed here is forgotten, so it is staged again if it
        is needed. 2026-11-24: after a Retry the original state named textures the old
        prune had removed, and the editor could not open.
        """

        manifest = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
        keep = {"manifest.json"} | _manifest_file_names(manifest)
        for reference in manifest.get("replacement_material_states") or ():
            state = self.root / str(reference.get("path") or "")
            if state.is_file():
                keep |= _manifest_file_names(json.loads(state.read_text(encoding="utf-8")))
        removed = []
        for entry in self.root.iterdir():
            if entry.is_symlink():
                continue
            if entry.is_file() and entry.name not in keep:
                entry.unlink()
                removed.append(entry.name)
            elif entry.is_dir() and entry.name == _VIEW_CAPTURES_DIR:
                shutil.rmtree(entry, ignore_errors=True)
                removed.append(entry.name)
        for key, reference in list(self.archive_refit_material_references.items()):
            if not (self.root / str(reference.get("path") or "")).is_file():
                del self.archive_refit_material_references[key]
                self.archive_refit_material_cache.pop(key, None)
        return sorted(removed)

    def _start_morph_state_prefetch(self) -> None:
        """Ask the helper for the morph state while the files are written.

        The query waits on the resident C++ session; the manifest writer only
        reads the shadow mesh and writes into the session folder, so they
        overlap instead of queueing.
        """

        service = self.shadow_service
        session_id = self.shadow_session_id
        result: dict[str, object] = {}

        stages = self.open_stage_ms

        def query() -> None:
            started = time.perf_counter()
            try:
                result["state"] = service.cached_morph_state_from_runtime(session_id)
            except BaseException as exc:  # handed to state_payload
                result["error"] = exc
            stages["morph_query_ms"] = round((time.perf_counter() - started) * 1000.0, 1)

        thread = threading.Thread(target=query, name="cdmw-morph-state-prefetch", daemon=True)
        thread.start()
        self.morph_state_prefetch = (thread, result)

    def rewrite_for_relaunch(self, process_generation: int) -> None:
        """Write the session files again at the shadow's current revision (P4 V3).

        After the editor's renderer exited unexpectedly the shadow session is kept;
        a new helper with ``process_generation`` opens these files and continues
        from the last accepted step. Runs on a worker, with no request in flight.
        """

        self._require_open()
        self.process_generation = int(process_generation)
        # A dead helper's half-written transaction and its pictures would fail CDMW's
        # own check of the folder on the first write below, before anything is pruned.
        for entry in self.root.iterdir():
            if entry.is_file() and not entry.is_symlink() and entry.name.startswith(".candidate-"):
                entry.unlink()
        shutil.rmtree(self.root / _VIEW_CAPTURES_DIR, ignore_errors=True)
        # Writing the manifest hands the folder over as the new helper takes it
        # (_hand_over_session_files).
        self._write_initial_manifest()

    def query_deferred_morph_state(self, done: Callable[[dict[str, object]], None]) -> bool:
        """Ask the morph state of a deferred open in the background (P4 V3).

        ``done`` gets the morph payload (or the reason it is unavailable) on the
        query's thread. False when nothing is deferred or a query already runs.
        """

        if not self.defer_morph_state or self.deferred_morph_ready or self.morph_state_prefetch is not None:
            return False
        service, session_id, stages = self.shadow_service, self.shadow_session_id, self.open_stage_ms
        result: dict[str, object] = {}

        def query() -> None:
            started = time.perf_counter()
            try:
                state: object = service.cached_morph_state_from_runtime(session_id)
            except (KeyError, RuntimeError, TypeError, ValueError) as exc:
                state = {"available": False, "reason": str(exc)}
            except BaseException as exc:  # the session closed under the query
                state = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
            stages["morph_query_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
            payload = _json_safe(state)
            if len(_canonical_json_bytes(payload)) > _MORPH_STATE_MAX_BYTES:
                payload = {"available": False, "reason": "Mesh Morph state exceeds the 16 MiB inline protocol limit"}
            result["state"] = payload
            self.deferred_morph_ready = True
            done(payload if isinstance(payload, dict) else {"available": False})

        thread = threading.Thread(target=query, name="cdmw-morph-state-deferred", daemon=True)
        self.morph_state_prefetch = (thread, result)
        thread.start()
        return True

    def _shadow_coordinates(self) -> str:
        """"neutral" when the edit's mesh is held in a refit's or replacement's neutral space."""

        try:
            shadow = self.shadow_service._session(self.shadow_session_id)
        except (AttributeError, KeyError):
            return "source"
        context = getattr(shadow, "archive_refit_context", None)
        replacement = getattr(shadow, "replacement_state", None)
        neutral = (self.neutral_appearance is not None
                   or bool(getattr(context, "neutral_coordinates", False))
                   or bool(getattr(replacement, "neutral_coordinates", False)))
        return "neutral" if neutral else "source"

    def _keep_tattoos(self) -> None:
        """Keep the tattoos placed here for the next time this body is opened. They are no
        mesh edit, so a Discard keeps them too; the Tattoos tool removes them."""

        kept = self.kept_tattoo_project
        if kept is None:
            return
        from cdmw.services.mesh_tattoo_export import keep_project

        try:
            keep_project(self.root, kept)
        except OSError as exc:
            _LOGGER.warning("The tattoos of this session could not be kept: %s", exc)

    def _write_tattoo_layout(self, mesh: object) -> None:
        """Give the helper's Tattoos tool this body's or head's tattoo UVs, when the
        game draws tattoos on it. A mesh without them opens as before, without the tool."""

        from cdmw.services.mesh_tattoo_layout import write_tattoo_layout

        try:
            shadow = self.shadow_service._session(self.shadow_session_id)
            source = self.authoritative_service._session(self.authoritative_session_id)
        except (AttributeError, KeyError):
            return
        path = str(getattr(source.base_mesh, "path", "") or "").lower()
        # A set or refit joins several files, and a replacement has none of the file's records.
        if (getattr(shadow, "archive_refit_context", None) is not None
                or getattr(shadow, "replacement_state", None) is not None or not path.endswith(".pac")):
            return
        write_tattoo_layout(self.root, _mesh_lods(mesh)[0], bytes(source.original_data or b""))

    def _write_initial_manifest_files(
        self,
        *,
        stop_event: threading.Event | None,
        progress: Callable[[str], None] | None,
    ) -> None:
        # create() has not published this session yet. Its worker exclusively
        # owns the shadow until the complete package is returned, so serializers
        # can read that isolated document without another native clone/export.
        mesh = self.shadow_service.working_mesh(self.shadow_session_id, clone=False)
        files_clock = [time.perf_counter()]

        def files_mark(name: str) -> None:
            now = time.perf_counter()
            self.open_stage_ms[f"files_{name}_ms"] = round((now - files_clock[0]) * 1000.0, 1)
            files_clock[0] = now

        # Started after the writer holds its mesh: the query keeps the
        # session's export lock while it waits on the helper. A deferred open
        # asks once the editor shows (query_deferred_morph_state).
        if not self.defer_morph_state:
            self._start_morph_state_prefetch()
        document = _atomic_write_payload(
            self.root,
            "document.bin",
            self._prepared_mesh_document(mesh),
            data_type=BINARY_MESH_DOCUMENT_TYPE,
            element_count=sum(len(level) for level in _mesh_lods(mesh)),
            expected_root_identity=self.root_identity,
        )
        self.max_state_document_bytes = max(
            self.max_state_document_bytes,
            int(document["byte_length"]),
        )
        files_mark("document")
        channels = _atomic_write_payload(
            self.root,
            "channels.json",
            _mesh_channel_payload(mesh, geometry_path=document["path"]),
            data_type="mesh_channels_compact_json",
            element_count=sum(
                len(tuple(getattr(submesh, "vertices", ()) or ()))
                for level in _mesh_lods(mesh)
                for submesh in level
            ),
            expected_root_identity=self.root_identity,
        )
        files_mark("channels")
        self._write_tattoo_layout(mesh)
        files_mark("tattoo_layout")
        material_synthesis = _RustMaterialSynthesisState()
        material_mesh = nullcontext(mesh)
        replacement = self.shadow_service._session(self.shadow_session_id).replacement_state
        if replacement is not None and replacement.dependencies:
            from cdmw.services.mesh_rust_replacement_materials import (
                prepared_replacement_material_mesh, retain_replacement_material_textures,
            )
            material_mesh = prepared_replacement_material_mesh(
                mesh, replacement.dependencies, required=False, stop_event=stop_event)
        if progress is not None:
            progress("Preparing material textures for Mesh Editor...")
        stage_started = time.perf_counter()
        with material_mesh as prepared_material_mesh:
            if self.prepared_item_set_materials is not None:
                textures, material_presentations, material_synthesis = self.prepared_item_set_materials
                self.prepared_item_set_materials = None
            else:
                textures = _mesh_texture_payloads(
                    self.root,
                    prepared_material_mesh,
                    expected_root_identity=self.root_identity,
                    stop_event=stop_event,
                    synthesis_state=material_synthesis,
                    material_package_path=(self.material_package_path if self.shadow_service._session(self.shadow_session_id).archive_refit_context is None else ""),
                    # The editor shows its parts up close: a tiled layer of a part with no
                    # Preview Core graph keeps the canvas's density (2026-11-23).
                    bake_layers_at_canvas=True,
                )
                material_presentations = _mesh_material_presentations(
                    prepared_material_mesh,
                    generated_overrides=material_synthesis.presentation_overrides,
                )
            if prepared_material_mesh is not mesh:
                textures = retain_replacement_material_textures(self, mesh, prepared_material_mesh, textures, stop_event)
            textures_done = time.perf_counter()
            from cdmw.services.mesh_rust_preview_package import _composite_preview_core_material_graph
            from cdmw.services.mesh_preview_material_source import preview_core_material_contract
            material_graph = _composite_preview_core_material_graph(
                self.root, prepared_material_mesh, textures, material_presentations, "full", self.root_identity,
                lambda: stop_event is not None and stop_event.is_set(),
            )
            material_contract = preview_core_material_contract(prepared_material_mesh)
            # Both routes count: a set's pieces and Browse's native materials reach
            # the editor as Preview Core layers, with no DDS payload of their own.
            coverage = _session_texture_coverage(prepared_material_mesh, textures, material_graph)
            # Where an open's time goes (P4 V3), recorded with the launch.
            self.open_stage_ms.update(
                texture_payloads_ms=round((textures_done - stage_started) * 1000.0, 1),
                material_graph_ms=round((time.perf_counter() - textures_done) * 1000.0, 1),
                texture_count=len(textures),
            )
            self.material_synthesis_budget_parts = (
                len(material_synthesis.budget_skipped),
                sum(
                    1
                    for level in _mesh_lods(prepared_material_mesh)
                    for part in level
                    if _submesh_has_material_synthesis_inputs(part)
                ),
            )
        self.texture_resource_count = len(textures)
        material_key = getattr(self.shadow_service._session(self.shadow_session_id).archive_refit_context, "context_id", "base")
        self.archive_refit_material_cache[material_key] = {
            "key": material_key, "textures": textures, "material_presentations": material_presentations,
            "preview_core_material_graph": material_graph, "material_contract": material_contract,
            "reason": self.texture_unavailable_reason,
        }
        material_warning = ""
        if self.shadow_service._session(self.shadow_session_id).archive_refit_context is not None:
            from cdmw.services.mesh_archive_refit import archive_refit_material_warning
            material_warning = archive_refit_material_warning(mesh)
        self.texture_coverage = coverage
        self.active_material_key = str(material_key)
        if material_warning:
            self.texture_unavailable_reason = material_warning
        elif textures or self.texture_coverage["textured_part_count"]:
            self.texture_unavailable_reason = ""
        elif not self.texture_unavailable_reason:
            self.texture_unavailable_reason = (
                "Resolved Archive Browser material bindings did not contain readable DDS texture payloads."
                if self.preview_material_binding_count > 0
                else "No readable DDS preview textures were supplied by CDMW."
            )
        self.archive_refit_material_cache[material_key]["reason"] = self.texture_unavailable_reason
        waited = time.perf_counter()
        files_mark("materials")
        view = self.shadow_service.session_view(self.shadow_session_id)
        self.open_stage_ms["session_view_ms"] = round((time.perf_counter() - waited) * 1000.0, 1)
        manifest = {
            "schema": RUST_MESH_AUTHORING_PACKAGE,
            "protocol": RUST_MESH_EDITOR_PROTOCOL,
            "session_id": self.session_id,
            "process_generation": self.process_generation,
            "base_revision": self.base_revision,
            "shadow_revision": view.revision,
            "renderer": RUST_MESH_RENDERER,
            "edit_backend": RUST_MESH_EDIT_BACKEND,
            "document": document,
            "channels": channels,
            "textures": textures,
            "material_presentations": material_presentations,
            "preview_core_material_graph": material_graph,
            "material_contract": material_contract,
            "texture_status": {
                "available": bool(textures or coverage["textured_part_count"]),
                "resource_count": len(textures),
                "reason": self.texture_unavailable_reason,
                "coverage": coverage,
                "material_synthesis": {
                    "attempted": material_synthesis.attempted,
                    "generated_binding_count": (
                        material_synthesis.generated_binding_count
                    ),
                    "degraded": bool(material_synthesis.diagnostics),
                    "fallback_count": len(material_synthesis.diagnostics)
                    + material_synthesis.dropped_diagnostic_count,
                    "warnings": list(material_synthesis.diagnostics),
                    "dropped_warning_count": material_synthesis.dropped_diagnostic_count,
                    "budget_skipped_part_count": len(material_synthesis.budget_skipped),
                    "base_luminance_guard": {
                        "applied": bool(material_synthesis.luminance_guard_count),
                        "adjusted_owner_count": material_synthesis.luminance_guard_count,
                        "adjustments": list(
                            material_synthesis.luminance_guard_adjustments
                        ),
                        "dropped_adjustment_count": (
                            material_synthesis.dropped_luminance_guard_count
                        ),
                    },
                },
            },
            "source": {
                "path": str(mesh.path or ""),
                "format": str(mesh.format or ""),
                "sha256": _source_hash(mesh),
                "lod_index": int(view.lod_index),
                # A preview of the file must not draw an edit held in other coordinates
                # (a refit's or a replacement's neutral space) as if it were its own (P5).
                "coordinates": self._shadow_coordinates(),
            },
            "output_policy": {
                "policy": view.output_policy,
                "destination": view.output_destination,
                "destination_ready": view.output_destination_ready,
                "authoring_enabled": view.authoring_enabled,
                "exact_write_status": view.exact_write_status,
                "reason": view.output_policy_reason,
            },
            "theme": _json_safe(self.theme),
            "state": self.state_payload(include_document=False),
        }
        if self.item_set_contexts:
            from cdmw.services.mesh_item_set_references import prepare_item_set_references
            manifest["reference_pieces"] = prepare_item_set_references(
                self, self.item_set_contexts, stop_event, progress)
            manifest["item_set_files"] = [context.selected_entry.basename
                                          for context in self.item_set_contexts]
        companion = self._native_companion_reference_piece(
            len(manifest.get("reference_pieces", ())) + 1, stop_event)
        if companion is not None:
            manifest.setdefault("reference_pieces", []).append(companion)
        shadow = self.shadow_service._session(self.shadow_session_id)
        reopened_context = (shadow.replacement_state is None and shadow.archive_refit_context is not None
                            and "archive_refit_materials" in manifest["state"])
        if shadow.replacement_state is not None or reopened_context:
            # Reopened replacements, and a reopened archive context (a set whose pieces
            # carry colour or Glow edits), already have material snapshots before the
            # helper starts. Declare their exact files for its initial allowlist: for a
            # context, its own original state and the edited one (2026-11-24: undeclared,
            # the editor refused them and closed).
            # The helper takes two: the original and the active one (a replacement's
            # Compare and Undo, and its Glow or colour edits, stage more).
            active = manifest["state"]["archive_refit_materials"]["key"]
            own = getattr(shadow.archive_refit_context, "context_id", "base") if reopened_context else "base"
            references = {key: self.archive_refit_material_references[key] for key in dict.fromkeys((own, active))
                          if key in self.archive_refit_material_references}
            manifest["replacement_material_states"] = list(references.values())
            material_key = manifest["state"]["archive_refit_materials"]["key"]
            active_materials = self.archive_refit_material_cache[material_key]
            manifest["textures"] = active_materials["textures"]
            manifest["material_presentations"] = active_materials["material_presentations"]
            manifest["preview_core_material_graph"] = active_materials.get("preview_core_material_graph")
            manifest["material_contract"] = active_materials.get("material_contract", {})
            self.texture_resource_count = len(active_materials["textures"])
            self.active_material_key = str(material_key)
            self.texture_coverage = _session_texture_coverage(
                mesh, active_materials["textures"], active_materials.get("preview_core_material_graph"))
            self.texture_unavailable_reason = material_warning or (
                "" if self.texture_coverage["textured_part_count"] else active_materials["reason"]
            )
            manifest["texture_status"].update(
                available=bool(self.texture_coverage["textured_part_count"]),
                resource_count=self.texture_resource_count,
                reason=self.texture_unavailable_reason,
                coverage=self.texture_coverage,
            )
        _atomic_write_payload(
            self.root,
            self.manifest_path.name,
            manifest,
            expected_root_identity=self.root_identity,
        )

    def validate_message_identity(self, payload: Mapping[str, object]) -> None:
        if str(payload.get("protocol", "") or "") != RUST_MESH_EDITOR_PROTOCOL:
            raise RustMeshProtocolError("Mesh protocol version does not match")
        if str(payload.get("session_id", "") or "") != self.session_id:
            raise RustMeshProtocolError("Mesh session id does not match")
        try:
            generation = int(payload.get("process_generation", 0))
        except (TypeError, ValueError, OverflowError) as exc:
            raise RustMeshProtocolError("Mesh process generation is invalid") from exc
        if generation != self.process_generation:
            raise RustMeshProtocolError("Mesh process generation is stale")

    def _require_shadow_revision(self, payload: Mapping[str, object]) -> int:
        try:
            expected = int(payload.get("base_revision", -1))
        except (TypeError, ValueError, OverflowError) as exc:
            raise RustMeshProtocolError("Mesh base revision is invalid") from exc
        current = self.shadow_service.session_view(self.shadow_session_id).revision
        if expected != current:
            raise RustMeshProtocolError(
                f"Mesh request is stale: expected shadow revision {current}, received {expected}."
            )
        return current

    def _require_acknowledged_profile_tree(self) -> None:
        profile_root = self.root / "mesh_slider_profiles"
        with mesh_morph_profile_lock(profile_root):
            current = _directory_fingerprint(profile_root)
        if current == self.acknowledged_morph_profile_fingerprint:
            return
        session = self.shadow_service._session(self.shadow_session_id)
        with session.export_lock:
            if not self._profile_tree_tainted:
                session.revision += 1
                self._profile_tree_tainted = True
        raise RustMeshProtocolError(
            "Morph profiles changed outside an acknowledged CDMW command."
        )

    def _weight_edit_capability(self, session: object) -> _RustSkinWeightCapability:
        self.state_cache.observe(session)
        key = (self.state_cache.weight_revision, source_skin_identity(session),
               session.output_policy, session.lod_index)
        cached = self.state_cache.capability
        if cached is None or cached[0] != key:
            capability = _rust_skin_weight_capability(session, cache=self.state_cache)
            self.state_cache.capability = key, capability
            return capability
        return cached[1]

    @_with_protocol_lock
    @_with_pinned_session_root
    def _native_companion_reference_piece(self, index, stop_event):
        """Read-only prefab companions of a plain archive edit, as Browse shows them."""
        if self.shadow_service._session(self.shadow_session_id).archive_refit_context is not None:
            return None
        from cdmw.services.mesh_preview_material_source import native_companion_reference_mesh
        from cdmw.services.mesh_rust_preview_package import _composite_preview_core_material_graph
        stop_event = stop_event or threading.Event()
        try:
            return self._build_native_companion_reference_piece(index, stop_event)
        except RunCancelled:
            raise
        except Exception:
            # Companions are read-only context; they must never stop the
            # editable session from opening.
            _LOGGER.warning("Mesh Editor companion parts were skipped", exc_info=True)
            return None

    def _build_native_companion_reference_piece(self, index, stop_event):
        from cdmw.services.mesh_preview_material_source import native_companion_reference_mesh
        from cdmw.services.mesh_rust_preview_package import _composite_preview_core_material_graph
        source = self.authoritative_service._session(self.authoritative_session_id)
        mesh = native_companion_reference_mesh(source.base_mesh, self.material_package_path,
                                               cancelled=stop_event.is_set)
        if mesh is None:
            return None
        document = _atomic_write_payload(
            self.root, f"companion-{index:02d}.bin",
            PreparedMeshDocument(encode_mesh_document(
                _mesh_document_arrays(mesh), max_payload_bytes=RUST_MESH_MAX_PAYLOAD_BYTES)),
            data_type=BINARY_MESH_DOCUMENT_TYPE,
            element_count=sum(len(level) for level in _mesh_lods(mesh)),
            expected_root_identity=self.root_identity,
        )
        synthesis = _RustMaterialSynthesisState()
        # The native graph composes these parts; Python synthesis would only
        # repeat that work for maps the helper then replaces.
        textures = _mesh_texture_payloads(self.root, mesh, expected_root_identity=self.root_identity,
                                          stop_event=stop_event, synthesis_state=synthesis,
                                          enable_material_synthesis=False)
        presentations = _mesh_material_presentations(mesh, generated_overrides=synthesis.presentation_overrides)
        row = {"index": index, "name": "Companions of " + Path(str(source.base_mesh.path)).name,
               "role": "companion", "document": document, "textures": textures,
               "material_presentations": presentations}
        graph = _composite_preview_core_material_graph(
            self.root, mesh, textures, presentations, "full", self.root_identity, stop_event.is_set)
        if graph is not None:
            row["preview_core_material_graph"] = graph
        return row

    def history_fields(self, view) -> dict[str, object]:
        """The history every state sent to the editor carries: the mesh history merged with
        the document's texture edits when the tab keeps one history for both (B item 4)."""

        shared = getattr(self, "shared_history", None)
        if shared is not None:
            return shared.merged(view.history_entries)
        return {"undo_count": view.undo_count, "redo_count": view.redo_count,
                "history_cursor": view.history_cursor, "history_entries": _json_safe(view.history_entries)}

    def _archive_refit_assets_state(self, shadow_session) -> list[dict[str, object]]:
        assets = getattr(shadow_session.archive_refit_context, "assets", ())
        if not assets:
            return []
        resolver = None
        try:
            from cdmw.services.blender_bridge.item_names import resolver_for_workspace

            ws = getattr(self.blender_bridge, "workspace", None) if self.blender_bridge is not None else None
            resolver = resolver_for_workspace(ws)
        except Exception:  # noqa: BLE001 - display names are optional UI enrichment
            resolver = None
        rows: list[dict[str, object]] = []
        for asset in assets:
            row: dict[str, object] = {
                "path": asset.entry.path,
                "role": asset.role,
                "part_indices": list(asset.part_indices),
            }
            if resolver is not None:
                try:
                    disp = resolver.display_name_for(str(asset.entry.path or ""))
                    if disp:
                        row["display_name"] = disp
                except Exception:  # noqa: BLE001
                    pass
            rows.append(row)
        return rows

    def state_payload(self, *, include_document: bool = True) -> dict[str, object]:
        self._require_open()
        view = self.shadow_service.session_view(self.shadow_session_id)
        shadow_session = self.shadow_service._session(self.shadow_session_id)
        waited = time.perf_counter()
        with shadow_session.export_lock:
            self.open_stage_ms.setdefault("state_lock_wait_ms", round((time.perf_counter() - waited) * 1000.0, 1))
            weight_edit_capability = self._weight_edit_capability(shadow_session)
        try:
            prefetch = self.morph_state_prefetch
            if self.defer_morph_state and not self.deferred_morph_ready:
                # Said once the query is done, in a morph_state message.
                morph_state: object = deferred_morph_placeholder()
            elif prefetch is not None:
                self.morph_state_prefetch = None
                waited = time.perf_counter()
                prefetch[0].join()
                self.open_stage_ms["morph_join_ms"] = round((time.perf_counter() - waited) * 1000.0, 1)
                if "error" in prefetch[1]:
                    raise prefetch[1]["error"]
                morph_state = prefetch[1]["state"]
            else:
                morph_state = self.shadow_service.cached_morph_state_from_runtime(
                    self.shadow_session_id
                )
        except (KeyError, RuntimeError, TypeError, ValueError) as exc:
            morph_state = {"available": False, "reason": str(exc)}
        morph_payload = _json_safe(morph_state)
        if len(_canonical_json_bytes(morph_payload)) > _MORPH_STATE_MAX_BYTES:
            raise RustMeshProtocolError(
                "Mesh Morph state exceeds the 16 MiB inline protocol limit"
            )
        layer_paste = geometry_layer_authoring_capability(
            "paste",
            mesh_format=view.mesh_format,
            lod_index=view.lod_index,
            output_policy=view.output_policy,
            free_edit_destination_ready=view.output_destination_ready,
            rebuilds_parts=session_rebuilds_parts(shadow_session),
        )
        state: dict[str, object] = {
            "vertex_parameters": {"capability": RUST_VERTEX_PARAMETERS_CAPABILITY, "max_page_size": 128},
            "morph_preset_directory": str(
                self.authoritative_morph_root.parent / "mesh_presets"
                if self.authoritative_morph_root is not None else self.root / "mesh_presets"
            ),
            "session_id": self.session_id,
            "base_revision": view.revision,
            "authoritative_base_revision": self.base_revision,
            "authoritative_base_morph_revision": self.base_morph_session_revision,
            "mode": view.mode,
            "selection": _selection_payload(view.selection),
            "submesh_count": view.submesh_count,
            "vertex_count": view.vertex_count,
            "face_count": view.face_count,
            **self.history_fields(view),
            "mesh_format": view.mesh_format,
            "lod_index": view.lod_index,
            "output_policy": view.output_policy,
            "output_destination": view.output_destination,
            "output_destination_ready": view.output_destination_ready,
            "authoring_enabled": view.authoring_enabled,
            "exact_write_status": view.exact_write_status,
            "output_policy_reason": view.output_policy_reason,
            "handoff_target": self.handoff_target,
            "selection_revision": view.selection_revision,
            "topology_generation": view.topology_generation,
            "geometry_layers": {
                **_json_safe(self.shadow_service.geometry_layer_state(self.shadow_session_id)),
                "paste_available": layer_paste.authorable,
                "paste_reason": layer_paste.reason,
            },
            "morph_refit": morph_payload,
            "refit_reference_reason": shadow_session.refit_reference_reason,
            "loaded_mesh": Path(str(self.shadow_service._session(self.shadow_session_id).working_mesh.path)).name,
            "archive_refit_assets": self._archive_refit_assets_state(shadow_session),
            "renderer": RUST_MESH_RENDERER,
            "edit_backend": RUST_MESH_EDIT_BACKEND,
            # The editor seeds its Parts list View ticks from this when it opens.
            "viewport": {"hidden_parts": list(self.viewport_hidden_parts)},
        }
        if self.neutral_appearance is not None:
            state["loaded_mesh"] += " (neutral appearance)"
        from cdmw.services.mesh_rust_replacement import replacement_ui_state
        state["replacement"] = replacement_ui_state(self)
        from cdmw.services.mesh_island_authoring import island_ui_state
        state["mesh_islands"] = island_ui_state(self, state["replacement"])
        from cdmw.services.mesh_translucency import translucency_ui_state
        state["translucency"] = translucency_ui_state(self, state["replacement"])
        from cdmw.services.mesh_emission import emission_ui_state
        state["emission"] = emission_ui_state(self, state["replacement"])
        from cdmw.services.mesh_shader_controls import shader_controls_ui_state
        state["shader_controls"] = shader_controls_ui_state(self, state["replacement"])
        from cdmw.services.mesh_material_colours import material_colours_ui_state
        state["material_colours"] = material_colours_ui_state(self, state["replacement"], state["shader_controls"])
        from cdmw.services.mesh_rust_cloth import cloth_ui_state, physics_detection_ui_state
        state["cloth"] = cloth_ui_state(self, state["replacement"])
        from cdmw.services.mesh_rust_cloth_guides import guide_authoring_ui_state
        state["cloth_guides"] = guide_authoring_ui_state(self, state["replacement"])
        from cdmw.services.mesh_rust_weapon_collisions import weapon_collision_ui_state
        state["weapon_collisions"] = weapon_collision_ui_state(self, state["replacement"])
        from cdmw.services.mesh_collision_volumes import collision_volume_ui_state
        state["collision_volumes"] = collision_volume_ui_state(self, state["replacement"])
        from cdmw.services.mesh_rust_physics_profiles import physics_profiles_ui_state
        state["physics_profiles"] = physics_profiles_ui_state(self, state["replacement"])
        from cdmw.services.mesh_rust_jiggle import jiggle_ui_state
        state["jiggle"] = jiggle_ui_state(self, state["replacement"])
        from cdmw.services.mesh_rust_refit_extensions import jiggle_refit_overlay, refit_extensions_ui_state
        state["morph_refit_extensions"] = refit_extensions_ui_state(self, morph_state)
        if state["jiggle"].get("blocked_by") == "morph_refit":
            # Show jiggle regions and Jiggle motion preview follow the transfer's live preview.
            state["jiggle"]["refit_transfer"] = jiggle_refit_overlay(self)
        state["physics"] = physics_detection_ui_state(
            state["replacement"], state["cloth"], state["jiggle"], state["physics_profiles"])
        from cdmw.services.mesh_rust_hair import hair_ui_state
        state["hair"] = hair_ui_state(self)
        # How many parts the file has, where commands that add or remove geometry save in it.
        state["file_parts_only"] = replacement_rebuilds_parts(shadow_session)
        state["rebuilt_file_parts"] = (
            len(shadow_session.base_mesh.submeshes)
            if state["file_parts_only"] or session_rebuilds_parts(shadow_session) else None)
        if self.replacement_comparison != "edit":
            state["authoring_enabled"] = False
        if include_document:
            state["document"] = self._write_mesh_document(
                f"state-{view.revision}-{uuid4().hex[:10]}.bin"
            )
        material_key = getattr(shadow_session.archive_refit_context, "context_id", "base")
        if shadow_session.replacement_state is not None:
            from cdmw.services.mesh_rust_replacement_materials import stage_replacement_materials
            material_key = stage_replacement_materials(self, shadow_session.working_mesh, shadow_session.replacement_state)
            if self.replacement_comparison == "original":
                material_key = "base"
        else:
            from cdmw.services.mesh_asset_context import is_item_set
            if is_item_set(shadow_session.archive_refit_context) and (
                    shadow_session.archive_refit_context.material_colours or shadow_session.archive_refit_context.emissions
                    or material_key in self.archive_refit_material_references):
                from cdmw.services.mesh_material_colours import stage_item_set_colour_preview
                material_key = stage_item_set_colour_preview(
                    self, shadow_session.working_mesh, shadow_session.archive_refit_context, material_key)
        if material_key in self.archive_refit_material_references:
            state["archive_refit_materials"] = {"key": material_key, "file": self.archive_refit_material_references[material_key]}
        if material_key in self.archive_refit_material_cache:
            self.active_material_key = str(material_key)  # what live_texture_coverage reads
        try:
            from cdmw.services.mesh_rust_rig import cached_skeleton_summary, cached_selected_bone_influence
            with shadow_session.export_lock:
                skeleton_summary = cached_skeleton_summary(
                    shadow_session, self.state_cache,
                    lambda: self.shadow_service.skeleton_summary(self.shadow_session_id),
                )
            pose = getattr(skeleton_summary, "pose", None)
            selected_bone_index = int(
                getattr(pose, "selected_bone_index", -1)
                if pose is not None
                else -1
            )
            selected_palette_slot = weight_edit_capability.skeleton_bone_to_palette_slot.get(
                selected_bone_index
            )
            palette_slot_to_bone_index = {
                slot: bone_index
                for bone_index, slot in weight_edit_capability.skeleton_bone_to_palette_slot.items()
            }
            state["skeleton"] = _skeleton_state_payload(
                skeleton_summary,
                source_weights_available=self.source_weights_available,
                weight_edit_capability=weight_edit_capability.payload(),
                palette_slot_to_bone_index=palette_slot_to_bone_index,
                selected_palette_slot=selected_palette_slot,
            )
            if self.neutral_appearance is not None:
                for bone in state["skeleton"]["bones"]:
                    bone["position"] = list(self.neutral_appearance.bone_position(
                        bone["index"], bone["position"],
                    ))
            with shadow_session.export_lock:
                from cdmw.services.mesh_asset_context import is_item_set
                if is_item_set(shadow_session.archive_refit_context):
                    from cdmw.services.mesh_item_set_weights import item_set_weight_display
                    state["rig_influence"] = item_set_weight_display(shadow_session, state["skeleton"], selected_bone_index)
                else:
                    state["rig_influence"] = cached_selected_bone_influence(
                        shadow_session, selected_bone_index, weight_edit_capability.palette, self.state_cache,
                    )
                from cdmw.services.mesh_rust_rig_tools import (
                    annotate_bone_palette, rig_diagnostics_state, rig_pose_state,
                )
                annotate_bone_palette(self, shadow_session, state["skeleton"], weight_edit_capability)
                state["rig_diagnostics"] = rig_diagnostics_state(self, shadow_session, weight_edit_capability)
                state["rig_pose"] = rig_pose_state(self, shadow_session, weight_edit_capability, skeleton_summary)
        except (KeyError, RuntimeError, TypeError, ValueError) as exc:
            state["skeleton"] = {
                "available": False,
                "source_weights_available": self.source_weights_available,
                "weight_edit_capability": weight_edit_capability.payload(),
                "reason": _bounded_text(exc),
            }
        from cdmw.services.mesh_rust_cloth_paint import cloth_paint_state
        with shadow_session.export_lock:
            state["cloth_paint"] = cloth_paint_state(shadow_session, self.state_cache)
        return state

    @_with_protocol_lock
    @_with_pinned_session_root
    def stage_control_payload(self, payload: dict[str, object]) -> dict[str, object]:
        """Publish a large host reply on the command worker, outside the control pipe.

        Only one command is in flight. Its immutable bytes are consumed before
        the next request can replace this file; the reference verifies that fact.
        Keep the full payload in memory for the owning Qt completion handler.
        """
        self._require_open()
        if len(_canonical_json_bytes(payload)) > 16 * 1024 * 1024:
            raise RustMeshProtocolError("Mesh control payload exceeds the 16 MiB state limit")
        reference = _atomic_write_payload(
            self.root, "host-control.json", payload,
            data_type="host_control_json", expected_root_identity=self.root_identity,
        )
        return {**payload, "payload_file": reference}

    @staticmethod
    def _shadow_protocol_signature_locked(session: object) -> tuple[object, ...]:
        return (
            int(getattr(session, "selection_revision", 0)),
            int(getattr(session, "geometry_layer_revision", 0)),
            int(getattr(session, "morph_session_revision", 0)),
            str(getattr(session, "output_policy", "")),
            str(getattr(session, "output_destination", "")),
            bool(getattr(session, "output_destination_ready", False)),
            bool(getattr(session, "native_clipboard_ready", False)),
            str(getattr(session, "active_geometry_layer_id", "")),
            tuple(getattr(session, "geometry_layers", ()) or ()),
            getattr(session, "object_transform", None),
            int(getattr(session, "selected_bone_index", -1)),
        )

    def _advance_shadow_protocol_revision(
        self,
        *,
        before_revision: int,
        before_signature: tuple[object, ...],
        mesh_change: str = "all",
    ) -> int:
        session = self.shadow_service._session(self.shadow_session_id)
        with session.export_lock:
            after_signature = self._shadow_protocol_signature_locked(session)
            if (
                session.revision == int(before_revision)
                and after_signature != before_signature
            ):
                session.revision += 1
                # Only this protocol-only step can advance an import. A real edit
                # (or a gap since preparation) must still reject Apply, even if a
                # later selection changes the revision again.
                pending = self.pending_replacement
                if mesh_change == "none" and pending is not None and pending.apply_revision == before_revision:
                    self.pending_replacement = replace(pending, apply_revision=session.revision)
                # The same for a previewed fitting shape: every command it allows
                # leaves the geometry alone, and a preview that changed nothing is
                # advanced here too. Left behind, it could not be applied or
                # cancelled, and it refuses every edit until it is.
                shape = getattr(self.shadow_service, "_refit_shape_recoveries", {}).get(self.shadow_session_id)
                if shape is not None and shape.preview_revision == before_revision:
                    shape.preview_revision = session.revision
            if mesh_change != "none" and session.revision != int(before_revision):
                self.mesh_change_generation += 1
            self.state_cache.transition(session, before_revision=before_revision, change=mesh_change)
            if (mesh_change != "none" and session.revision != int(before_revision)
                    and session.history_recovery_target is not None):
                # The unfinished state goes beside the draft on autosave's delay (P14).
                self.shadow_service._schedule_mesh_layer_autosave(session)
            return int(session.revision)

    def _apply_candidate_geometry(self, candidate, raw_submeshes, operations, active_lod_index):
        changed = False
        changed_submesh_indices: set[int] = set()
        invalidated_tangents: tuple[int, ...] = ()
        for submesh_index, (raw, target) in enumerate(zip(raw_submeshes, candidate.submeshes)):
            if not isinstance(raw, Mapping):
                raise RustMeshProtocolError("Mesh candidate submesh is malformed")
            positions = _finite_rows(raw.get("positions"), 3, "positions")
            normals = _finite_rows(raw.get("normals"), 3, "normals")
            uvs = _finite_rows(raw.get("uvs"), 2, "uvs")
            indices = _integer_values(raw.get("indices"), "indices")
            sparse = "vertex_indices" in raw
            vertex_indices = None
            if sparse:
                raw_vertices = raw["vertex_indices"]
                if not isinstance(raw_vertices, list) or any(type(index) is not int for index in raw_vertices):
                    raise RustMeshProtocolError("Mesh candidate vertex indices must be integers")
                vertex_indices = _integer_values(raw_vertices, "vertex indices")
                if (vertex_indices != sorted(set(vertex_indices))
                        or any(index >= len(target.vertices) for index in vertex_indices)):
                    raise RustMeshProtocolError("Mesh candidate vertex indices are duplicate, unordered or out of range")
                if indices or raw.get("source_vertices") is not None:
                    raise RustMeshProtocolError("Sparse mesh candidate cannot change topology")
                if len(positions) != len(vertex_indices):
                    raise RustMeshProtocolError("Sparse mesh candidate vertex count does not match positions")
            elif len(positions) != len(target.vertices):
                raise RustMeshProtocolError("Mesh candidate changed vertex count outside CDMW topology")
            if normals and len(normals) != len(positions):
                raise RustMeshProtocolError("Mesh candidate normal count does not match positions")
            if uvs and len(uvs) != len(positions):
                raise RustMeshProtocolError("Mesh candidate UV count does not match positions")
            if not sparse and indices != _submesh_indices(target):
                raise RustMeshProtocolError("Mesh candidate changed topology outside CDMW topology")
            channel_values = (
                ("replace_positions_same_count", "vertices", positions),
                ("replace_normals_same_count", "normals", normals),
                ("replace_uv0_same_count", "uvs", uvs),
            )
            for operation_name, attribute, values in channel_values:
                if not values:
                    continue
                original = getattr(target, attribute, ()) or ()
                if vertex_indices is not None:
                    if len(original) != len(target.vertices):
                        raise RustMeshProtocolError("Sparse mesh candidate cannot create missing attribute channels")
                    before = [original[index] for index in vertex_indices]
                else:
                    before = list(original)
                values = _preserve_unchanged_rust_channel(before, values)
                if before == values:
                    continue
                if vertex_indices is not None:
                    patched = list(original)
                    for index, value in zip(vertex_indices, values):
                        patched[index] = value
                    values = patched
                setattr(target, attribute, values)
                operations.append(
                    {
                        "operation": operation_name,
                        "lod_index": active_lod_index,
                        "submesh_index": submesh_index,
                        "vertex_count": len(target.vertices),
                        "source": RUST_MESH_EDIT_BACKEND,
                        "created_by": "CDMW Edit Mesh",
                    }
                )
                changed = True
                changed_submesh_indices.add(submesh_index)
        return changed, changed_submesh_indices, invalidated_tangents


    @_with_protocol_lock
    @_with_pinned_session_root
    def apply_candidate(self, request: Mapping[str, object], *, stop_event: threading.Event | None = None) -> dict[str, object]:
        self._require_open()
        if self.replacement_comparison != "edit":
            raise RustMeshValidationError("Return to Edit before changing replacement geometry.")
        self._ensure_correction_comparison_resolved()
        self.validate_message_identity(request)
        self._require_shadow_revision(request)
        _validate_owned_session_tree(self.root, self.root_identity)
        self._require_acknowledged_profile_tree()
        shadow_session = self.shadow_service._session(self.shadow_session_id)
        with shadow_session.export_lock:
            self.state_cache.observe(shadow_session)
            before_revision = int(shadow_session.revision)
            before_signature = self._shadow_protocol_signature_locked(
                shadow_session
            )
        reference = request.get("candidate")
        if not isinstance(reference, Mapping):
            raise RustMeshProtocolError("Mesh transaction omitted its candidate reference")
        try:
            payload = read_owned_payload_reference(
                self.root,
                reference,
                candidate_only=True,
                expected_root_identity=self.root_identity,
            )
        finally:
            _discard_candidate_reference(
                self.root,
                reference,
                expected_root_identity=self.root_identity,
            )
        if str(payload.get("schema", "") or "") != RUST_MESH_CANDIDATE:
            raise RustMeshProtocolError("Mesh candidate schema does not match")
        if str(payload.get("session_id", "") or "") != self.session_id:
            raise RustMeshProtocolError("Mesh candidate belongs to another session")
        if "hair" in payload:
            from cdmw.services.mesh_rust_hair import apply_hair_candidate
            apply_hair_candidate(self, payload, str(request.get("label") or "Groom hair"), stop_event)
            self._advance_shadow_protocol_revision(before_revision=before_revision, before_signature=before_signature)
            if payload.get("hair_update") is not None:
                view = self.shadow_service.session_view(self.shadow_session_id)
                return {"session_id": self.session_id, "base_revision": int(view.revision),
                        "hair_ack": self.shadow_service._session(self.shadow_session_id).hair_state.revision,
                        **self.history_fields(view)}
            return self.state_payload(include_document=True)
        if shadow_session.hair_state is not None and not shadow_session.hair_state.payload["converted"]:
            raise RustMeshValidationError("Use Hair grooming, or explicitly convert guides before editing ordinary mesh geometry.")
        candidate = self.shadow_service.working_mesh(self.shadow_session_id, clone=True)
        active_lod_index = self.shadow_service.session_view(
            self.shadow_session_id
        ).lod_index
        selection = _selection_from_payload(payload.get("selection"))
        raw_submeshes = payload.get("submeshes")
        if not isinstance(raw_submeshes, list) or len(raw_submeshes) != len(candidate.submeshes):
            raise RustMeshProtocolError("Mesh candidate submesh count changed outside CDMW topology")
        with shadow_session.export_lock:
            operations = list(tuple(shadow_session.edit_operations))
            shadow_object_transform = copy.deepcopy(shadow_session.object_transform)
        (
            changed, changed_submesh_indices, invalidated_tangents,
        ) = self._apply_candidate_geometry(
            candidate, raw_submeshes, operations, active_lod_index,
        )
        if changed:
            self._require_authoring_enabled("apply geometry edits")
            invalidated_tangents = _invalidate_tangents_after_edit(
                candidate,
                "transform",
                changed_submesh_indices,
                {},
                topology_changed=False,
            )
            candidate.total_vertices = sum(len(item.vertices) for item in candidate.submeshes)
            candidate.total_faces = sum(len(item.faces) for item in candidate.submeshes)
            candidate.has_uvs = any(bool(item.uvs) for item in candidate.submeshes)
            candidate.has_bones = any(
                bool(item.bone_indices or item.bone_weights) for item in candidate.submeshes
            )
            setattr(candidate, "_cdmw_edit_operations", tuple(operations))
            setattr(candidate, "_cdmw_requires_edit_operations", True)
            prepared = self.shadow_service.prepare_working_mesh_replacement(
                self.shadow_session_id,
                candidate,
                editor_candidate=editor_keeps_whole_mesh(shadow_session),
            )
            blockers = _validation_blockers(prepared.validation_report)
            if blockers:
                raise RustMeshValidationError(blockers[0])
            admitted_document_bytes = self._preflight_mesh_document_capacity(
                prepared.working_mesh
            )
            pruned_selection = _prune_selection_to_mesh(
                prepared.working_mesh,
                selection,
            )
            if pruned_selection != selection:
                raise RustMeshProtocolError(
                    "Mesh transaction selection contains invalid mesh elements"
                )
            prepared = replace(prepared, selection=selection)
            self._commit_morph_preserving_replacement(
                prepared,
                history_action="rust_transaction",
                history_label=str(request.get("label", "") or "Edit Gesture"),
                object_transform=shadow_object_transform,
            )
            self.max_state_document_bytes = max(
                self.max_state_document_bytes,
                admitted_document_bytes,
            )
        elif not selection.is_empty() or not self.shadow_service.session_view(
            self.shadow_session_id
        ).selection.is_empty():
            self.shadow_service.apply_command(
                self.shadow_session_id,
                MeshEditCommand(
                    "select",
                    selection=selection,
                    params={"operation": "replace"},
                    mode="edit",
                ),
            )
        self._advance_shadow_protocol_revision(
            before_revision=before_revision,
            before_signature=before_signature,
            mesh_change="geometry" if changed else "none",
        )
        state = self.state_payload(include_document=False)
        if changed and invalidated_tangents:
            state["operation_feedback"] = {
                "status": "ok",
                "diagnostics": [
                    "Invalidated tangents for "
                    f"{len(invalidated_tangents)} part(s); run Generate Tangents before export."
                ],
            }
        return state

    def _load_refit_mesh_command(self, args, stop_event):
        from cdmw.services.mesh_service_state import _MeshGeometryLayer

        service = self.shadow_service
        session_id = self.shadow_session_id
        session = service._session(session_id)
        with session.export_lock:
            if session.output_policy != MeshOutputPolicy.FREE_EDIT.value:
                raise RustMeshValidationError("Adding body or armor Parts requires Free Edit")
            service._require_baked_morph_definition_edit(session)
            morph_state = service.cached_morph_state_from_runtime(session_id)
            if morph_state.refit.garment_submesh_indices:
                raise RustMeshValidationError("Clear Refit before adding body or armor Parts")
            current = service.working_mesh(session_id, clone=True)
            role = str(args.get("role", ""))
            try:
                combined, indices = append_refit_mesh(
                    current, str(args.get("path", "")), role, stop_event=stop_event,
                )
            except RunCancelled as exc:
                raise RustMeshCancellationError("Mesh loading was cancelled before the scene changed") from exc
            self._raise_if_cancelled(stop_event)
            prepared = service.prepare_working_mesh_replacement(session_id, combined)
            blockers = _validation_blockers(prepared.validation_report)
            if blockers:
                raise RustMeshValidationError(f"Cannot add {role} mesh: {blockers[0]}")
            prepared = replace(prepared, selection=MeshEditSelection(source_indices=indices))
            admitted = self._preflight_mesh_document_capacity(prepared.working_mesh)
            morph = stage_refit_morph_runtime(service, session_id, prepared.working_mesh)
            try:
                layers = (*session.geometry_layers, _MeshGeometryLayer(
                    layer_id=f"refit-{uuid4().hex[:12]}",
                    name=f"{role.title()} / {Path(str(args.get('path', ''))).stem}",
                    submesh_indices=indices,
                ))
                self._raise_if_cancelled(stop_event)
                view = service.commit_prepared_working_mesh_replacement(
                    prepared, history_action="refit_load_mesh", history_label=f"Load Refit {role.title()}",
                    geometry_layers=layers, active_geometry_layer_id=layers[-1].layer_id,
                    morph_session_state=morph, require_reversible_history=True,
                )
                self.state_cache.adopt_prepared_document(session, prepared)
            finally:
                try:
                    service.dispose_morph_session_state(morph)
                except RuntimeError:
                    service.defer_morph_session_state_disposal(morph)
            self.max_state_document_bytes = max(self.max_state_document_bytes, admitted)
            return {"session_id": view.session_id, "loaded_parts": indices, "role": role}

    def _commit_morph_preserving_replacement(self, prepared, *, imported_target=False, **options):
        """Transfer compatible fitting state across a sculpt or edited-package import."""
        from cdmw.domain.mesh import validate_morph_target_identity

        service = self.shadow_service
        session = service._session(self.shadow_session_id)
        def commit(**kwargs):
            view = service.commit_prepared_working_mesh_replacement(prepared, **kwargs)
            self.state_cache.adopt_prepared_document(session, prepared)
            return view

        with session.export_lock:
            cached = service.cached_morph_state_from_runtime(self.shadow_session_id)
            pending = bool(cached.authoring_baseline_ready or cached.correction_definition_id)
            if not (cached.profile_id or pending or cached.refit.garment_submesh_indices):
                return commit(**options)
            original = service.working_mesh(self.shadow_session_id, clone=False)
            try:
                validate_morph_target_identity(
                    original, prepared.working_mesh,
                    submesh_indices=tuple(range(len(original.submeshes))),
                    require_source_mapping=pending and imported_target,
                )
            except (TypeError, ValueError) as exc:
                if pending:
                    raise RustMeshValidationError(
                        "A sculpted slider or outfit correction requires unchanged topology and source mapping. "
                        "Undo the incompatible edit, or save/discard the pending work before replacing the mesh."
                    ) from exc
                return commit(**options)
            captured = service.capture_morph_session_state(self.shadow_session_id)
            try:
                return commit(**{**options, "morph_session_state": captured, "require_reversible_history": True})
            finally:
                try:
                    service.dispose_morph_session_state(captured)
                except Exception as exc:
                    # Disposal cannot turn an accepted geometry publication into
                    # a reported rollback. Retain owned cleanup for a later retry.
                    try:
                        service.defer_morph_session_state_disposal(captured)
                    except Exception:
                        session.mesh_layer_autosave_error = f"{type(exc).__name__}: {exc}"

    def _import_editable_package_command(self, args, stop_event):
        raw_package_path = str(args.get("path", "") or "").strip()
        if not raw_package_path:
            raise RustMeshProtocolError("Editable package path is required")
        package_path = Path(raw_package_path).expanduser()
        mesh_path = _editable_package_mesh_path(package_path)
        if mesh_path.suffix.lower() not in {".glb", ".fbx", ".obj"}:
            raise RustMeshValidationError(
                "Edit Mesh can import editable GLB, FBX, or OBJ packages."
            )
        self._raise_if_cancelled(stop_event)
        if mesh_path.suffix.lower() == ".fbx":
            from cdmw.modding.scene_importer import import_fbx
            if _editable_package_sidecar_path(mesh_path) is None:
                raise RustMeshValidationError("FBX sidecar is required for editable mesh package import.")
            imported_mesh = import_fbx(mesh_path, stop_event=stop_event)
        else:
            imported_mesh = import_glb_with_sidecar(mesh_path) if mesh_path.suffix.lower() == ".glb" else import_obj(
                str(mesh_path),
                sidecar_path=_editable_package_sidecar_path(mesh_path),
            )
        self._raise_if_cancelled(stop_event)
        if self.neutral_appearance is not None:
            from cdmw.services.mesh_displayed_space import to_session_space
            session = self.shadow_service._session(self.shadow_session_id)
            if len(imported_mesh.submeshes) == len(session.working_mesh.submeshes):
                imported_mesh = to_session_space(session, imported_mesh, session.working_mesh)
        imported_prepared = self.shadow_service.prepare_working_mesh_replacement(
            self.shadow_session_id,
            imported_mesh,
        )
        admitted_document_bytes = self._preflight_mesh_document_capacity(
            imported_prepared.working_mesh
        )
        view = self._commit_morph_preserving_replacement(
            imported_prepared, imported_target=True,
        )
        self.max_state_document_bytes = max(
            self.max_state_document_bytes,
            admitted_document_bytes,
        )
        validation = self.shadow_service.validate_export(self.shadow_session_id)
        result = {
            "session_id": view.session_id,
            "mesh_revision": view.revision,
            "validation": validation,
        }
        return result


    def _undo_shadow_command(self):
        result = self._run_history_command("undo")
        return result


    def _execute_shadow_command(self, command, args, stop_event, before_revision, before_signature):
        if command != "refit_diagnostics" and command.startswith(("morph_", "refit_")):
            self._ensure_morph_authoring_resolved(command)
        if command == "refit_fit_to_body" and "_reference_archive" in args:
            from cdmw.services.mesh_refit_reference_lookup import PreparedRefitReferenceArchive

            # The GUI lists the authored bodies through the archive worker; wait here, not there.
            prepared = args["_reference_archive"]
            if isinstance(prepared, PreparedRefitReferenceArchive):
                args = {**args, "_reference_archive": prepared.wait(lambda: self._raise_if_cancelled(stop_event))}
        if command == "refit_diagnostics":
            result = self._run_morph_command(command, args)
        elif command == "cloth_collision_input":
            from cdmw.services.mesh_rust_jiggle import set_cloth_collision_input
            result = set_cloth_collision_input(self, args, stop_event)
        elif command == "vertex_edit":
            from cdmw.services.mesh_vertex_parameters import edit_vertices
            result = edit_vertices(self, args, lambda: self._raise_if_cancelled(stop_event))
        elif command == "hair_begin":
            from cdmw.services.mesh_rust_hair import setup_hair
            result = setup_hair(self, args, stop_event)
        elif command in {"hair_texture", "hair_texture_export"}:
            from cdmw.services.mesh_rust_hair import hair_texture_command
            result = hair_texture_command(self, args, stop_event, export=command == "hair_texture_export")
        elif command == "hair_color":
            from cdmw.services.mesh_rust_hair import hair_color_command
            result = hair_color_command(self, args, stop_event)
        elif command == "hair_import_custom":
            from cdmw.services.mesh_rust_hair import hair_import_custom_command
            result = hair_import_custom_command(self, args, stop_event)
        elif command == "undo":
            result = self._run_history_command("undo")
        elif command == "redo":
            result = self._run_history_command("redo")
        elif command == "select":
            result = self.shadow_service.apply_command(
                self.shadow_session_id,
                MeshEditCommand(
                    "select",
                    selection=_selection_from_payload(args.get("selection")),
                    params={"operation": str(args.get("operation", "replace") or "replace")},
                    mode="edit",
                ),
            )
        elif command == "topology":
            topology_command = self._topology_command(args)
            admitted_document_bytes = self._preflight_topology_command(
                topology_command
            )
            result = self._apply_geometry_command(topology_command)
            self.max_state_document_bytes = max(
                self.max_state_document_bytes,
                admitted_document_bytes,
            )
        elif command == "mesh_action":
            mesh_command = self._mesh_action_command(args)
            if _mesh_action_requires_result_preflight(mesh_command):
                admitted_document_bytes = self._preflight_topology_command(mesh_command)
            else:
                current_mesh = self.shadow_service.working_mesh(
                    self.shadow_session_id,
                    clone=False,
                )
                admitted_document_bytes = self._preflight_mesh_document_capacity(
                    current_mesh,
                    expansion_factor=_mesh_action_capacity_factor(mesh_command),
                )
            result = self._apply_geometry_command(mesh_command)
            self.max_state_document_bytes = max(
                self.max_state_document_bytes,
                admitted_document_bytes,
            )
        elif command == "rig_select_bone":
            _require_argument_keys(
                args,
                _RUST_RIG_SELECT_BONE_ARGUMENTS,
                command,
            )
            self.shadow_service._select_bone_index(
                self.shadow_session_id,
                _strict_command_index(args.get("bone_index"), "bone index"),
            )
            from cdmw.services.mesh_rust_rig import cached_skeleton_summary
            session = self.shadow_service._session(self.shadow_session_id)
            with session.export_lock:
                result = cached_skeleton_summary(session, self.state_cache,
                    lambda: self.shadow_service.skeleton_summary(self.shadow_session_id))
        elif command in {
            "rig_adjust_weight",
            "rig_normalize_weights",
            "rig_transfer_weights",
            *_RIG_ROW_COMMANDS,
        }:
            result = self._run_rig_weight_command(command, args)
        elif command in _RIG_POSE_COMMANDS:
            from cdmw.services.mesh_rust_rig_tools import run_rig_pose_command
            result = run_rig_pose_command(self, command, args)
        elif command == "cloth_paint_set":
            from cdmw.services.mesh_rust_cloth_paint import run_cloth_paint_command
            result = run_cloth_paint_command(self, args)
        elif command == "cloth_pin_set":
            from cdmw.services.mesh_rust_cloth_paint import run_cloth_pin_command
            result = run_cloth_pin_command(self, args)
        elif command.startswith("replacement_"):
            from cdmw.services.mesh_rust_replacement import run_replacement_command
            if (command == "replacement_apply" and getattr(self.blender_bridge, "handoff_textures", None)
                    and self.blender_bridge.handoff_token == args.get("token")):
                from cdmw.services.blender_bridge.texture_batch import prepare_texture_batch
                batch = prepare_texture_batch(self.blender_bridge.handoff_textures, args.get("_texture_context"), stop_event)
                args = {**args, "_bridge_texture_batch": batch}
            result = run_replacement_command(self, command, args, stop_event)
            if command == "replacement_apply" and self.blender_bridge is not None:
                from cdmw.services.blender_bridge.controller import after_replacement_apply
                result = after_replacement_apply(self, result, stop_event)
        elif command == "configure_output_policy":
            destination = str(args.get("destination", "") or "")
            # The editor asks for the same name inside the chosen folder every time.
            result = self.shadow_service.configure_output_policy(
                self.shadow_session_id,
                str(args.get("policy", "") or ""),
                output_destination=str(unused_free_edit_destination(destination)) if destination else "",
            )
        elif command == "export_mesh":
            from cdmw.services.mesh_export_materials import (
                attach_session_game_material_provenance,
                resolve_session_layered_materials,
            )
            from cdmw.services.mesh_interchange_export import export_editable_mesh
            _require_argument_keys(args, frozenset({"path", "format", "_archive_source", "texture_max_dimension"}), command)
            format_name = str(args.get("format", "") or "").lower()
            path = Path(str(args.get("path", "") or "")).expanduser()
            if format_name not in {"glb", "fbx", "obj"} or path.suffix.lower() != f".{format_name}":
                raise RustMeshValidationError("Choose a GLB, FBX or OBJ filename matching the export format.")
            archive_source = args.get("_archive_source")
            shadow_session = self.shadow_service._session(self.shadow_session_id)
            authoritative = self.authoritative_service._session(self.authoritative_session_id)
            working_path = str(getattr(getattr(authoritative, "base_mesh", None), "path", "") or "")

            def _resolve_layered(snapshot_mesh) -> None:
                resolve_session_layered_materials(
                    snapshot_mesh,
                    archive_source=archive_source,
                    session=shadow_session,
                    working_path=working_path,
                    work_dir=self.root / "export_layered_work",
                    tex_dir=self.root / "export_layered_textures",
                    include_textures=True,
                    stop_event=stop_event,
                )

            def _resolve_provenance(snapshot_mesh) -> None:
                attach_session_game_material_provenance(
                    snapshot_mesh,
                    working_path=working_path,
                    archive_source=archive_source,
                    session=shadow_session,
                )

            exported = export_editable_mesh(
                self.shadow_service, self.shadow_session_id, path.parent,
                name=path.stem, formats=(format_name,),
                expected_mesh_revision=before_revision, stop_event=stop_event,
                texture_fallback_resolver=_resolve_layered,
                provenance_resolver=_resolve_provenance,
                texture_max_dimension=args.get("texture_max_dimension", 0),
            )
            result = {key: exported[key] for key in ("mesh_path", "metadata_path", "report_path")}
        elif command == "export_free_edit":
            result = self.shadow_service.export_free_edit_output(
                self.shadow_session_id,
                stop_event=stop_event,
                texture_max_dimension=args.get("texture_max_dimension", 0),
            )
        elif command == "import_editable_package":
            result = self._import_editable_package_command(args, stop_event)
        elif command.startswith("blender_bridge_"):
            from cdmw.services.blender_bridge.controller import run_command as run_blender_bridge_command
            result = run_blender_bridge_command(self, command, args, stop_event)
        elif command in _REFIT_EXTENSION_COMMANDS:
            from cdmw.services.mesh_rust_refit_extensions import run_command as run_refit_extension_command
            result = run_refit_extension_command(self, command, args, stop_event)
        elif command == "refit_load_mesh":
            result = self._load_refit_mesh_command(args, stop_event)
        elif command == "refit_choose_archive":
            from cdmw.services.mesh_rust_archive_refit import load_archive_refit
            result = load_archive_refit(self, args, stop_event)
        elif command == "layer_activate":
            result = self.shadow_service.activate_geometry_layer(
                self.shadow_session_id,
                str(args.get("layer_id", "") or ""),
            )
        elif command == "layer_rename":
            result = self.shadow_service.rename_geometry_layer(
                self.shadow_session_id,
                str(args.get("layer_id", "") or ""),
                str(args.get("name", "") or ""),
            )
        elif command == "layer_visibility":
            result = self.shadow_service.set_geometry_layer_visibility(
                self.shadow_session_id,
                str(args.get("layer_id", "") or ""),
                bool(args.get("visible", True)),
            )
        elif command == "layer_move":
            result = self.shadow_service.move_geometry_layer(
                self.shadow_session_id,
                str(args.get("layer_id", "") or ""),
                int(args.get("direction", 0) or 0),
            )
        elif command == "layer_delete":
            result = self.shadow_service.delete_geometry_layer(
                self.shadow_session_id,
                str(args.get("layer_id", "") or ""),
            )
        elif command == "layer_copy":
            # The Layers list's Copy sends its selection and domain. A copy sent by name (an AI
            # connection's) carries neither: it copies the session's selection, as Copy would.
            given = args.get("selection")
            selection = _selection_from_payload(given) if isinstance(given, Mapping) else None
            target = str(args.get("target", "") or "")
            if not target:
                target = _COPY_TARGETS[0] if selection is not None else _selection_domain(
                    self.shadow_service.session_view(self.shadow_session_id).selection)
            result = self.shadow_service.copy_selection(self.shadow_session_id, target=str(target), selection=selection)
        elif command == "layer_paste":
            result = self.shadow_service.paste_selection(self.shadow_session_id)
        elif command.startswith("morph_") or command.startswith("refit_"):
            try:
                if command == "refit_restore_shape_preview":
                    _require_argument_keys(args, {"path", "submesh_indices", "islands"}, command)
                    result = self.shadow_service.preview_refit_shape_restore(self.shadow_session_id, args.get("path"),
                        tuple(args.get("submesh_indices", ()) or ()), islands=tuple(args.get("islands", ()) or ()),
                        stop_event=stop_event, _neutral_appearance=self.neutral_appearance)
                else:
                    result = self._run_bounded_morph_command(command, args)
            except Exception:
                self._advance_shadow_protocol_revision(
                    before_revision=before_revision,
                    before_signature=before_signature,
                )
                raise
        elif command == "state":
            result = {"status": "ok"}
        else:
            raise RustMeshProtocolError(f"Unsupported Mesh command: {command or '(empty)'}")
        return result


    @_with_protocol_lock
    def vertex_inspect(self, request, *, stop_event=None):
        """Read-only replies never enter state publication or revision/history paths."""
        from cdmw.services.mesh_vertex_parameters import inspect_vertices
        self._require_open()
        self.validate_message_identity(request)
        self._require_shadow_revision(request)
        self._raise_if_cancelled(stop_event)
        arguments = request.get("arguments")
        if not isinstance(arguments, Mapping):
            raise RustMeshProtocolError("Vertex inspection requires arguments.")
        session = self.shadow_service._session(self.shadow_session_id)
        with session.export_lock:
            return inspect_vertices(self, dict(arguments), lambda: self._raise_if_cancelled(stop_event))

    @_with_protocol_lock
    @_with_pinned_session_root
    def run_command(
        self,
        request: Mapping[str, object],
        *,
        stop_event: threading.Event | None = None,
    ) -> dict[str, object]:
        self._require_open()
        self.validate_message_identity(request)
        self._require_shadow_revision(request)
        self._raise_if_cancelled(stop_event)
        _validate_owned_session_tree(self.root, self.root_identity)
        self._require_acknowledged_profile_tree()
        command = str(request.get("command", "") or "").strip().lower()
        arguments = request.get("arguments")
        args = dict(arguments) if isinstance(arguments, Mapping) else {}
        shadow_session = self.shadow_service._session(self.shadow_session_id)
        if command not in {"state", "select", "rig_select_bone", "refit_diagnostics",
                            "refit_restore_shape_apply", "refit_restore_shape_cancel", *_RIG_POSE_COMMANDS}:
            self.shadow_service._require_no_pending_refit_shape_restore_locked(shadow_session)
        if command == "refit_diagnostics":
            # Keep the common session/root/revision checks above, but do not
            # enter mutation guards, document preflight, or revision publication.
            # Hold the same geometry lock through the native query and host state
            # read. The host's UI refresh watermark differs from native revision.
            with shadow_session.export_lock:
                result = self._run_morph_command(command, args)
                self._raise_if_cancelled(stop_event)
                state = self.state_payload(include_document=False)
                diagnostics = result.get("refit_diagnostics") if isinstance(result, Mapping) else None
                morph_state = state.get("morph_refit")
                host_revision = morph_state.get("state_revision") if isinstance(morph_state, Mapping) else None
                if not isinstance(diagnostics, dict) or type(host_revision) is not int:
                    raise RustMeshProtocolError("Refit diagnostics could not identify the current Morph state.")
                diagnostics["host_morph_revision"] = host_revision
                return {"result": _json_safe(result), "state": state}
        if command not in {"state", "select", "undo", "redo", "morph_set_corrections_enabled"}:
            self._ensure_correction_comparison_resolved()
        if (shadow_session.hair_state is not None and not shadow_session.hair_state.payload["converted"]
                and (command in {"topology", "mesh_action", "import_editable_package", "layer_delete", "layer_paste",
                                 "blender_bridge_review", "blender_bridge_apply", "blender_bridge_edit"}
                     or command.startswith(("morph_", "refit_"))
                     or command.startswith("replacement_") and command not in {"replacement_compare", "replacement_cancel", "replacement_include"}
                     and not (command == "replacement_apply" and self._hair_import_pending()))):
            raise RustMeshValidationError("Convert hair guides to ordinary geometry before using these mesh operations.")
        if self.replacement_comparison != "edit" and command not in {"state", "replacement_compare", "replacement_cancel"}:
            raise RustMeshValidationError("Return to Edit comparison before changing the mesh.")
        if shadow_session.replacement_state is not None and (
            command in {"layer_copy", "layer_delete", "layer_paste"}
            and shadow_session.output_policy == MeshOutputPolicy.REPLACEMENT_GAME_ASSET.value
            or command in {"import_editable_package", "layer_delete", "layer_paste", "blender_bridge_apply",
                           "blender_bridge_edit"}
            and shadow_session.replacement_state.has_mesh_replacement()
        ):
            raise RustMeshValidationError("Undo replacement operations before adding geometry layers.")
        if self.neutral_appearance is not None and command == "refit_load_mesh":
            raise RustMeshValidationError(
                "Finish or cancel neutral face editing before loading a different source mesh."
            )
        from cdmw.services.mesh_asset_context import is_item_set
        if is_item_set(shadow_session.archive_refit_context) and command in {"import_editable_package", "refit_load_mesh"}:
            if command == "refit_load_mesh":
                raise RustMeshValidationError("Open one piece separately before loading a Refit source")
            raise RustMeshValidationError("Open one piece separately before importing a replacement")
        if (shadow_session.archive_refit_context is not None and not is_item_set(shadow_session.archive_refit_context)
                and command in {"blender_bridge_apply", "blender_bridge_edit"}):
            raise RustMeshValidationError("Finish this refit first, then edit the result in Blender.")
        if shadow_session.archive_refit_context is not None and not is_item_set(shadow_session.archive_refit_context) and command in {
            "topology", "layer_delete", "layer_paste", "import_editable_package", "refit_load_mesh",
        }:
            raise RustMeshValidationError("Archive Refit preserves each source Part and topology; finish this refit before changing topology")
        layer_action = {"layer_copy": "copy", "layer_paste": "paste", "layer_delete": "layer_delete"}.get(command)
        if layer_action is not None:
            # The panel disables these where no writer can publish them; refuse
            # before any mutation too.
            capability = self._geometry_layer_capability(layer_action)
            if capability is not None and not capability.authorable:
                raise RustMeshValidationError(capability.reason or f"Edit Mesh cannot run {command}.")
        with shadow_session.export_lock:
            self.state_cache.observe(shadow_session)
            before_revision = int(shadow_session.revision)
            before_signature = self._shadow_protocol_signature_locked(
                shadow_session
            )
        result: object
        if command not in {
            "select",
            "state",
            "configure_output_policy",
            "rig_select_bone",
            "export_mesh",
            "blender_bridge_install",
            "blender_bridge_fast_apply",
            "blender_bridge_close",
            "blender_bridge_discard",
            *_RIG_POSE_COMMANDS,
        }:
            self._require_authoring_enabled(f"run {command or 'this command'}")
        if command in {
            "undo",
            "redo",
            "layer_delete",
            "layer_paste",
            "rig_adjust_weight",
            "rig_normalize_weights",
            "rig_transfer_weights",
            *_RIG_ROW_COMMANDS,
            "cloth_paint_set",
            "cloth_pin_set",
        } or command.startswith("morph_") or command.startswith("refit_"):
            self._preflight_current_command_document(command)
        result = self._execute_shadow_command(command, args, stop_event, before_revision, before_signature)
        if command == "export_mesh":
            # Export reads the live shadow without changing its revision,
            # Undo history or authoritative mesh. Publication already completed.
            return {"result": _json_safe(result), "state": self.state_payload(include_document=False)}
        # Preview inputs publish their prepared file and state together after
        # the handler's final cancellation check. Do not interrupt that commit.
        if command not in {"cloth_collision_input", "refit_restore_shape_preview",
                            "refit_restore_shape_apply", "refit_restore_shape_cancel"}:
            self._raise_if_cancelled(stop_event)
        # These commands change selection/presentation, not the resident mesh.
        # Protocol revisions still advance so stale requests remain rejected.
        state_only = command in {
            "cloth_collision_input",
            "select",
            "rig_select_bone",
            "configure_output_policy",
            "layer_activate",
            "layer_rename",
            "layer_visibility",
            "layer_move",
            "layer_copy",
            *_REFIT_EXTENSION_COMMANDS,
            *_RIG_POSE_COMMANDS,
        }
        after_revision = self._advance_shadow_protocol_revision(
            before_revision=before_revision,
            before_signature=before_signature,
            mesh_change=("none" if state_only or command == "state" else
                         "weights" if command in {"rig_adjust_weight", "rig_normalize_weights", "rig_transfer_weights",
                                                  *_RIG_ROW_COMMANDS, "cloth_paint_set", "cloth_pin_set"}
                         else "all"),
        )
        state = self.state_payload(
            include_document=(
                command in {"state", "replacement_compare"} or (after_revision != before_revision and not state_only)
            )
        )
        return {"result": _json_safe(result), "state": state}

    def _run_history_command(self, command: str) -> object:
        service = self.shadow_service
        session = service._session(self.shadow_session_id)
        with session.export_lock:
            stack = session.undo_stack if command == "undo" else session.redo_stack
            changes_profiles = bool(stack and stack[-1].morph_profile_root is not None)
        if not changes_profiles:
            return service.undo(self.shadow_session_id) if command == "undo" else service.redo(
                self.shadow_session_id
            )
        profile_root = self.root / "mesh_slider_profiles"
        with mesh_morph_profile_lock(profile_root):
            result = (
                service.undo(self.shadow_session_id)
                if command == "undo"
                else service.redo(self.shadow_session_id)
            )
            self.acknowledged_morph_profile_fingerprint = _directory_fingerprint(
                profile_root
            )
            self._profile_tree_tainted = False
            return result

    def _run_bounded_morph_command(
        self,
        command: str,
        args: Mapping[str, object],
    ) -> object:
        file_commands = {
            "morph_import_preset",
            "morph_import_recipe",
            "morph_save_setup",
            "morph_apply_setup",
            "morph_save_profile",
            "morph_delete_profile",
            "morph_save_preset",
            "morph_delete_preset",
        }
        if command not in file_commands:
            return self._run_morph_command(command, args)

        service = self.shadow_service
        session = service._session(self.shadow_session_id)
        profile_root = self.root / "mesh_slider_profiles"
        with session.export_lock, mesh_morph_profile_lock(profile_root):
            before_revision = int(session.revision)
            before_undo = {id(snapshot) for snapshot in session.undo_stack}
            before_redo = {id(snapshot) for snapshot in session.redo_stack}
            before_fingerprint = _directory_fingerprint(profile_root)
            result = self._run_morph_command(command, args)
            try:
                after_fingerprint = _directory_fingerprint(profile_root)
            except Exception as validation_error:
                new_undo = [
                    snapshot
                    for snapshot in session.undo_stack
                    if id(snapshot) not in before_undo
                ]
                if session.revision == before_revision or not new_undo:
                    raise RuntimeError(
                        "Morph profile limits were exceeded and the shadow transaction "
                        "could not be rolled back safely."
                    ) from validation_error
                service.undo(self.shadow_session_id)
                rejected_redo = [
                    snapshot
                    for snapshot in session.redo_stack
                    if id(snapshot) not in before_redo
                ]
                if rejected_redo:
                    rejected_ids = {id(snapshot) for snapshot in rejected_redo}
                    session.redo_stack[:] = [
                        snapshot
                        for snapshot in session.redo_stack
                        if id(snapshot) not in rejected_ids
                    ]
                    for snapshot in rejected_redo:
                        try:
                            _dispose_history_snapshot(snapshot)
                        except Exception:
                            pass
                try:
                    restored_fingerprint = _directory_fingerprint(profile_root)
                except Exception as rollback_error:
                    raise RuntimeError(
                        "Morph profile limits were exceeded and rollback validation failed."
                    ) from rollback_error
                if restored_fingerprint != before_fingerprint:
                    raise RuntimeError(
                        "Morph profile limits were exceeded and rollback did not restore "
                        "the prior shadow profile tree."
                    ) from validation_error
                raise validation_error
            if after_fingerprint != _directory_fingerprint(profile_root):
                raise RustMeshValidationError(
                    "Morph profiles changed while the command result was being finalized."
                )
            self.acknowledged_morph_profile_fingerprint = after_fingerprint
            self._profile_tree_tainted = False
            return result

    def _ensure_correction_comparison_resolved(self) -> None:
        data = getattr(self.shadow_service, "_morph_sessions", {}).get(self.shadow_session_id)
        if data is not None and not getattr(data, "corrections_enabled", True):
            raise RustMeshValidationError("Turn outfit corrections back on before editing or finishing.")

    def _ensure_morph_authoring_resolved(self, command: str = "") -> None:
        if command != "morph_set_corrections_enabled":
            self._ensure_correction_comparison_resolved()
        cached = getattr(self.shadow_service, "cached_morph_state_from_runtime", None)
        if not callable(cached):
            return
        state = cached(self.shadow_session_id)
        if getattr(state, "shape_restore_source", "") and command not in {"refit_restore_shape_apply", "refit_restore_shape_cancel"}:
            raise RustMeshValidationError("Apply or Cancel Restore fitting shape before editing or finishing.")
        if getattr(state, "correction_definition_id", ""):
            if command not in {"morph_save_correction", "morph_cancel_correction"}:
                raise RustMeshValidationError(
                    "Save or cancel the outfit correction before changing Morph & Refit or finishing."
                )
        if getattr(state, "authoring_baseline_ready", False):
            if command not in {"morph_capture_authored", "morph_capture_baseline", "morph_cancel_baseline"}:
                raise RustMeshValidationError(
                    "Save the sculpted slider or discard its captured base before changing Morph & Refit or finishing."
                )

    def _run_morph_command(self, command: str, args: Mapping[str, object]) -> object:
        service = self.shadow_service
        session_id = self.shadow_session_id
        if command == "refit_diagnostics":
            _require_argument_keys(args, {"submesh_indices", "sample_limit", "detail_limit"}, command)
            return {
                "status": "ok",
                "refit_diagnostics": service.refit_diagnostics(
                    session_id,
                    tuple(args.get("submesh_indices", ()) or ()),
                    sample_limit=args.get("sample_limit", 2048),
                    detail_limit=args.get("detail_limit", 24),
                ),
            }
        self._ensure_morph_authoring_resolved(command)
        if command == "morph_generate_body_controls":
            return service.generate_body_morph_controls(session_id)
        if command == "morph_set_macro":
            return service.set_morph_macro(session_id, args.get("macro_id"), args.get("value"), phase=args.get("phase", "end"))
        if command == "morph_reset_macros":
            return service.reset_morph_macros(session_id)
        if command == "morph_set_symmetry":
            return service.set_morph_symmetry(session_id, args.get("enabled"))
        if command == "morph_set_side_value":
            return service.set_morph_side_value(session_id, args.get("pair_id"), args.get("value"), side=args.get("side", "both"), phase=args.get("phase", "end"))
        if command == "morph_set_corrections_enabled":
            return service.set_morph_corrections_enabled(session_id, args.get("enabled"))
        if command == "morph_reset_correction":
            return service.reset_morph_correction(session_id, str(args.get("definition_id", "")), _morph_target_indices(args))
        if command == "morph_save_setup":
            return service.save_refit_setup(session_id, args.get("name"))
        if command == "morph_apply_setup":
            return service.apply_refit_setup(session_id, args.get("recipe_id"), _morph_target_indices(args))
        if command == "morph_capture_baseline":
            return service.capture_morph_baseline(
                session_id, _morph_target_indices(args, "submesh_indices"), selection=None,
            )
        if command == "morph_cancel_baseline":
            return service.cancel_morph_baseline(session_id)
        if command == "morph_capture_authored":
            definition = args.get("definition")
            if not isinstance(definition, Mapping):
                raise RustMeshValidationError("A sculpted slider definition is required.")
            allowed = {
                "profile_id", "profile_name", "definition_id", "label", "category",
                "min_percent", "max_percent", "default_percent",
            }
            if set(definition) - allowed:
                raise RustMeshValidationError("The sculpted slider contains unsupported metadata.")
            return service.capture_authored_morph_definition(session_id, **dict(definition))
        if command == "morph_begin_correction":
            return service.begin_morph_correction(
                session_id, str(args.get("definition_id", "")), _morph_target_indices(args),
            )
        if command == "morph_save_correction":
            return service.save_morph_correction(session_id)
        if command == "morph_cancel_correction":
            return service.cancel_morph_correction(session_id)
        if command == "morph_set_influence":
            return service.set_refit_vertex_influence(
                session_id, selection=None, weight=args.get("weight", 0.0),
                garment_submesh_indices=_morph_target_indices(args),
            )
        if command == "morph_clear_influence":
            return service.clear_refit_vertex_influence(
                session_id, _morph_target_indices(args), selection=None,
            )
        if command == "morph_set_driver_region":
            return service.set_refit_driver_region(
                session_id, _morph_target_indices(args), selection=None,
            )
        if command == "morph_clear_driver_region":
            return service.clear_refit_driver_region(session_id, _morph_target_indices(args))
        if command == "morph_import_recipe":
            return service.import_refit_recipe(
                session_id, str(args.get("path", "")), _morph_target_indices(args),
            )
        if command == "morph_export_recipe":
            path = Path(str(args.get("path", ""))).expanduser().resolve()
            if path.is_relative_to(self.root) or (
                self.authoritative_morph_root is not None and path.is_relative_to(self.authoritative_morph_root)
            ):
                raise RustMeshValidationError("Save fitting setups outside the internal profile and edit-session folders")
            return service.export_refit_recipe(session_id, str(path), str(args.get("name", "")))
        if command == "morph_import_preset":
            return service.import_morph_preset(session_id, str(args.get("path", "")))
        if command == "morph_export_preset":
            path = Path(str(args.get("path", ""))).expanduser().resolve()
            if path.is_relative_to(self.root) or (
                self.authoritative_morph_root is not None and path.is_relative_to(self.authoritative_morph_root)
            ):
                raise RustMeshValidationError("Export presets outside the internal profile and edit-session folders")
            return service.export_morph_preset(session_id, str(path), str(args.get("name", "")))
        if command == "morph_activate":
            return service.activate_cached_morph_profile(
                session_id,
                args.get("profile_id"),
            )
        if command == "morph_create":
            definition = args.get("definition")
            profile, activation = service.author_morph_definition(
                session_id,
                **(dict(definition) if isinstance(definition, Mapping) else {}),
            )
            return {"profile": profile, "activation": activation}
        if command == "morph_save_profile":
            return service.save_active_morph_profile(session_id)
        if command == "morph_delete_profile":
            return service.delete_morph_profile(session_id, args.get("profile_id"))
        if command == "morph_delete_definition":
            return service.delete_morph_definition(
                session_id,
                args.get("definition_id"),
            )
        if command == "morph_set_value":
            return service.set_morph_value(
                session_id,
                args.get("definition_id"),
                args.get("value"),
                phase=args.get("phase", "end"),
                change_id=args.get("change_id", ""),
            )
        if command == "morph_apply_preset":
            return service.apply_cached_morph_preset(
                session_id,
                args.get("preset_id"),
            )
        if command == "morph_save_preset":
            return service.save_morph_preset(
                session_id,
                args.get("preset_id"),
                args.get("name"),
            )
        if command == "morph_delete_preset":
            return service.delete_morph_preset(session_id, args.get("preset_id"))
        if command in {"refit_set_driver", "refit_use_loaded_body"}:
            from cdmw.services.mesh_rust_archive_refit import run_refit_driver_command
            return run_refit_driver_command(self, command, args)
        if command == "refit_bind":
            return service.bind_refit(session_id, tuple(args.get("submesh_indices", ()) or ()))
        if command == "refit_configure":
            return service.configure_refit(
                session_id,
                tuple(args.get("submesh_indices", ()) or ()),
                **{key: args[key] for key in (
                    "enabled", "intensity_percent", "mode", "clearance_percent", "tightness_percent", "skin_pull_percent",
                ) if key in args},
            )
        if command == "refit_island_configure":
            return service.configure_refit_islands(
                session_id, tuple(args.get("islands", ()) or ()), inherit=args.get("inherit", False),
                **{key: args[key] for key in (
                    "enabled", "intensity_percent", "mode", "clearance_percent", "tightness_percent", "skin_pull_percent",
                ) if key in args},
            )
        if command == "refit_fit_to_body":
            from cdmw.services.mesh_refit_reference_lookup import RefitReferenceArchive

            _require_argument_keys(args, frozenset({"reference_body", "body_weights", "_reference_archive"}), command)
            use_reference = args.get("reference_body", True)
            use_weights = args.get("body_weights", True)
            if type(use_reference) is not bool or type(use_weights) is not bool:
                raise RustMeshProtocolError("Mesh refit_fit_to_body reference_body and body_weights must be boolean")
            # Only the host supplies archive files; JSON cannot produce this type.
            archive = args.get("_reference_archive")
            if archive is not None and not isinstance(archive, RefitReferenceArchive):
                raise RustMeshProtocolError("Mesh refit_fit_to_body received an invalid archive context")
            return service.fit_refit_to_body(
                session_id, reference_body=use_reference, body_weights=use_weights, reference_archive=archive)
        if command == "refit_restore_shape_apply":
            _require_argument_keys(args, set(), command)
            return service.apply_refit_shape_restore(session_id)
        if command == "refit_restore_shape_cancel":
            _require_argument_keys(args, set(), command)
            return service.cancel_refit_shape_restore(session_id)
        if command == "refit_clear":
            return service.clear_refit(session_id)
        if command == "morph_reset":
            return service.reset_morph(session_id)
        if command == "morph_bake":
            return service.bake_morph(session_id)
        raise RustMeshProtocolError(f"Unsupported Mesh morph command: {command}")

    def _source_coordinate_mesh(self, mesh: ParsedMesh) -> ParsedMesh:
        state = self.shadow_service._session(self.shadow_session_id).replacement_state
        if state is not None and state.neutral_appearance is not None:
            from cdmw.services.mesh_replacement_output import replacement_source_mesh
            from cdmw.modding.mesh_parser import parse_mesh
            original = parse_mesh(self.shadow_service._session(self.shadow_session_id).original_data, state.target_path)
            return replacement_source_mesh(mesh, state, original)
        context = self.shadow_service._session(self.shadow_session_id).archive_refit_context
        if context is not None and context.neutral_coordinates:
            from cdmw.services.mesh_archive_refit import transform_archive_refit_mesh
            candidate = transform_archive_refit_mesh(mesh, context, to_neutral=False)
            from cdmw.services.mesh_asset_context import is_item_set, ORIGIN_ATTRIBUTE
            if is_item_set(context):
                sources = {asset.source_part_id(i): part for asset in context.assets
                           for i, part in enumerate(asset.source.mesh.submeshes)}
                source_lods = [[sources[getattr(part, ORIGIN_ATTRIBUTE)] for part in candidate.submeshes]]
            else:
                source_lods = [
                    [part for asset in context.assets for part in asset.source.mesh.submeshes],
                    *_mesh_lods(context.assets[0].source.mesh)[1:],
                ]
        elif context is not None or self.neutral_appearance is None or self.neutral_source_mesh is None:
            return mesh
        else:
            candidate = self.neutral_appearance.to_source(mesh, self.neutral_source_mesh)
            source_lods = _mesh_lods(self.neutral_source_mesh)
        operations = list(tuple(getattr(candidate, "_cdmw_edit_operations", ()) or ()))
        for lod_index, (parts, source_parts) in enumerate(zip(
            _mesh_lods(candidate), source_lods,
        )):
            for submesh_index, (part, source) in enumerate(zip(parts, source_parts)):
                if len(part.vertices) != len(source.vertices):
                    continue
                for attribute, operation in (
                    ("vertices", "replace_positions_same_count"),
                    ("normals", "replace_normals_same_count"),
                ):
                    if getattr(part, attribute) == getattr(source, attribute):
                        continue
                    if not any(
                        row.get("operation") == operation
                        and row.get("lod_index", 0) == lod_index
                        and row.get("submesh_index") == submesh_index
                        for row in operations if isinstance(row, Mapping)
                    ):
                        operations.append({
                            "operation": operation, "lod_index": lod_index,
                            "submesh_index": submesh_index, "vertex_count": len(part.vertices),
                            "source": RUST_MESH_EDIT_BACKEND, "created_by": "CDMW Edit Mesh",
                        })
        setattr(candidate, "_cdmw_edit_operations", tuple(operations))
        return candidate

    def _source_coordinate_snapshot(self, snapshot):
        context = snapshot.archive_refit_context
        if context is None and self.neutral_appearance is None:
            authoritative = self.authoritative_service._session(self.authoritative_session_id)
            # Reopen seeds the shadow from the accepted, possibly topology-edited
            # mesh. Its opening base is not the original PAC described by the
            # retained provenance. Validate against the authoritative source base.
            return replace(snapshot, base_mesh=(
                authoritative.base_mesh if authoritative.base_mesh_is_original_parse else None
            ))
        setattr(snapshot.mesh, "_cdmw_edit_operations", tuple(snapshot.edit_operations))
        source_mesh = self._source_coordinate_mesh(snapshot.mesh)
        return replace(
            snapshot, mesh=source_mesh,
            base_mesh=(snapshot.base_mesh if context is not None else
                       self.authoritative_service._session(self.authoritative_session_id).base_mesh),
            edit_operations=tuple(getattr(source_mesh, "_cdmw_edit_operations", ()) or ()),
            archive_refit_context=replace(context, neutral_coordinates=False) if context is not None else None,
            replacement_state=(replace(snapshot.replacement_state, neutral_coordinates=False)
                               if snapshot.replacement_state is not None else None),
        )

    def _validate_exact_output_writer(
        self,
        *,
        shadow_revision: int,
        stop_event: threading.Event | None,
        snapshot=None,
    ) -> dict[str, object]:
        """Prove the current shadow mesh through the existing exact writer.

        ``rebuild_result_from_snapshot`` produces bytes in memory and therefore
        cannot publish either the source asset or the authoritative edit
        session.  Running it before preparing the authoritative replacement
        makes the existing validator/writer the admission boundary for Exact
        Game Asset Finish, without a developer override or a free-edit path.
        """

        try:
            if snapshot is None:
                snapshot = self._source_coordinate_snapshot(self.shadow_service.capture_export_snapshot(
                    self.shadow_session_id,
                    stop_event=stop_event,
                    expected_mesh_revision=shadow_revision,
                ))
            if snapshot.archive_refit_context is not None:
                from cdmw.services.mesh_archive_refit import archive_refit_snapshots
                assets = []
                for entry, component in archive_refit_snapshots(snapshot):
                    evidence = self._validate_exact_output_writer(
                        shadow_revision=shadow_revision, stop_event=stop_event, snapshot=component,
                    )
                    assets.append({"path": entry.path, **evidence})
                return {"status": "passed", "assets": assets,
                        "fallback_used": any(asset["fallback_used"] for asset in assets)}
            result, report = self.shadow_service.rebuild_result_from_snapshot(snapshot)
        except Exception as exc:
            self._raise_if_cancelled(stop_event)
            raise RustMeshValidationError(
                f"The game file could not be written: {exc}"
            ) from exc
        self._raise_if_cancelled(stop_event)

        validation_status = str(getattr(report, "validation_status", "") or "")
        if validation_status != "passed":
            raise RustMeshValidationError(
                "Exact game-asset writer did not return a passing validation report."
            )
        if tuple(getattr(report, "developer_overrides", ()) or ()):
            raise RustMeshValidationError(
                "Exact game-asset writer attempted to use a developer override."
            )
        topology_report = dict(getattr(report, "topology_rebuild", {}) or {})
        # An item set file may rebuild the parts its report names; nothing else may.
        rebuilt_parts = (tuple(topology_report.get("rebuilt_part_names") or ())
                         if snapshot.rebuild_refused_parts else ())
        if topology_report and topology_report.get("fallback_used") is not False and not rebuilt_parts:
            raise RustMeshValidationError(
                "Exact game-asset topology writer did not prove that fallback was disabled."
            )

        rebuilt_data = bytes(getattr(result, "data", b"") or b"")
        rebuilt_hash = _sha256_bytes(rebuilt_data)
        source_hash = _sha256_bytes(snapshot.original_data)
        if not rebuilt_data:
            raise RustMeshValidationError("Exact game-asset writer returned no rebuilt bytes.")
        if int(getattr(report, "source_size", -1)) != len(snapshot.original_data):
            raise RustMeshValidationError(
                "Exact game-asset writer source-size evidence does not match the session snapshot."
            )
        if str(getattr(report, "source_asset_hash", "") or "").upper() != source_hash:
            raise RustMeshValidationError(
                "Exact game-asset writer source hash does not match the session snapshot."
            )
        if int(getattr(report, "rebuilt_size", -1)) != len(rebuilt_data):
            raise RustMeshValidationError(
                "Exact game-asset writer rebuilt-size evidence does not match its output."
            )
        if str(getattr(report, "rebuilt_asset_hash", "") or "").upper() != rebuilt_hash:
            raise RustMeshValidationError(
                "Exact game-asset writer rebuilt hash does not match its output."
            )

        return {
            "status": "passed",
            "mesh_format": str(getattr(report, "mesh_format", "") or ""),
            "source_asset_hash": source_hash,
            "rebuilt_asset_hash": rebuilt_hash,
            "source_size": len(snapshot.original_data),
            "rebuilt_size": len(rebuilt_data),
            "byte_identical": bool(getattr(report, "byte_identical", False)),
            "changed_range_count": int(getattr(report, "changed_range_count", 0)),
            "writer": str(topology_report.get("serializer") or "exact_same_count"),
            "fallback_used": bool(rebuilt_parts),
            "rebuilt_parts": list(rebuilt_parts),
        }

    def _validate_free_edit_output_writer(
        self,
        *,
        shadow_revision: int,
        stop_event: threading.Event | None,
    ) -> dict[str, object]:
        """Prove the complete shadow through the existing non-exact writer."""

        try:
            snapshot = self.shadow_service.capture_export_snapshot(
                self.shadow_session_id,
                stop_event=stop_event,
                expected_mesh_revision=shadow_revision,
            )
            source_path = str(
                getattr(snapshot.base_mesh, "path", "")
                or getattr(snapshot.mesh, "path", "")
                or ""
            )
            with tempfile.TemporaryDirectory(prefix="cdmw-rust-free-edit-proof-") as proof_root:
                result = publish_free_edit_output(
                    snapshot,
                    Path(proof_root) / "validated-output",
                    source_path=source_path,
                    stop_event=stop_event,
                )
                validation = {
                    "status": "passed",
                    "writer": "free_edit_obj_reparse",
                    "vertex_count": result.vertex_count,
                    "face_count": result.face_count,
                    "exact_archive_writeback": False,
                    "fallback_used": False,
                }
        except Exception as exc:
            self._raise_if_cancelled(stop_event)
            raise RustMeshValidationError(
                f"The Free Edit package could not be written: {exc}"
            ) from exc
        self._raise_if_cancelled(stop_event)
        return validation

    def _validate_free_edit_destination_at_finish(
        self,
        *,
        output_destination: str,
        output_destination_ready: bool,
    ) -> Path:
        """Revalidate the selected external destination at the Finish boundary."""

        raw_destination = str(output_destination or "").strip()
        if not output_destination_ready or not raw_destination:
            raise RustMeshValidationError(
                "Free Edit requires a valid new output folder before Finish."
            )
        target = Path(raw_destination).expanduser().resolve(strict=False)
        shadow_session = self.shadow_service._session(self.shadow_session_id)
        with shadow_session.export_lock:
            source_text = str(
                getattr(shadow_session.base_mesh, "path", "")
                or getattr(shadow_session.working_mesh, "path", "")
                or ""
            ).strip()
        source = (
            Path(source_text).expanduser().resolve(strict=False)
            if source_text
            else None
        )
        if source is not None and target == source:
            raise RustMeshValidationError(
                "Free Edit output must not overwrite the source asset."
            )
        if not target.parent.is_dir():
            raise RustMeshValidationError(
                f"Free Edit output parent folder no longer exists: {target.parent}"
            )
        if os.path.lexists(target):
            raise RustMeshValidationError(
                f"Free Edit output folder must still be new; the selected destination now exists: {target}"
            )
        return target

    def unfinished_steps(self) -> int:
        """Editor steps since the editor opened that no Finish has taken (section 8.8).

        Edits restored from a recovery point count as one step until a Finish.
        """

        with self._lifecycle_lock:
            if self._finish_accepted or self.closed:
                return 0
        steps = 1 if self.recovered_edits_at > 0.0 else 0
        if self.shadow_base_revision >= 0:
            try:
                current = int(self.shadow_service.session_view(self.shadow_session_id).revision)
            except Exception:
                return max(steps, 1)  # unreadable: count it, so nothing is closed unasked
            steps += max(0, current - self.shadow_base_revision)
        return steps

    def _shadow_marks(self) -> tuple[int, int, int]:
        shadow = self.shadow_service._session(self.shadow_session_id)
        return int(shadow.revision), int(shadow.geometry_layer_revision), int(shadow.morph_session_revision)

    def has_unfinished_changes(self) -> bool:
        """Whether this editor holds a change no Finish has taken yet (the tab's ``*``).

        Opening the editor, its set preparation and its seeded layers are not
        changes: they happen before the marks are taken. A step moves the shadow's
        revision; a layer rename, visibility or activation only its layer revision;
        a Morph & Refit slider, definition or preset change its morph revision.
        Read without the session lock, which a worker holds through a native job,
        since every tab label asks this (see adcf12455).
        """

        if self._finish_accepted or self.closed:
            return False
        if self.recovered_edits_at > 0.0:
            return True  # restored from a recovery point: not finished yet
        if self.shadow_base_marks is None:
            return False
        try:
            return self._shadow_marks() != self.shadow_base_marks
        except Exception:
            return True  # unreadable: mark it, as unfinished_steps counts it

    def live_texture_coverage(self, parts: Sequence[object], lod_index: int = 0) -> dict[str, object]:
        """rust_texture_coverage of ``parts`` from the materials the editor draws now.

        A set's Load Archive, a replacement or Undo across them changes which
        materials the editor draws; the coverage written at open would be stale.
        """

        payload = self.archive_refit_material_cache.get(self.active_material_key) or {}
        return rust_texture_coverage(
            parts, payload.get("textures", ()) or (), payload.get("preview_core_material_graph"), lod_index,
        )

    def holds_recovery_point(self) -> bool:
        """Whether unfinished edits of this editor are kept on disk for a crash."""

        root = self.recovery_project_root
        try:
            return bool(root is not None and (Path(root) / "editor_recovery.json").is_file())
        except OSError:
            return False

    def _complete_accepted_finish(
        self, cleanup_warnings, committed, validation_payload, shadow_morph_state, morph_publication,
        exact_output_validation, free_edit_output_validation,
    ):
        with self._lifecycle_lock:
            self._finish_accepted = True
            self._commit_started = False
        try:
            self.authoritative_service.set_morph_profile_cache_frozen(
                self.authoritative_session_id,
                False,
            )
        except Exception as exc:
            cleanup_warnings.append(str(exc))
        if shadow_morph_state is not None:
            try:
                self.shadow_service.dispose_morph_session_state(
                    shadow_morph_state
                )
            except Exception as exc:
                try:
                    self.shadow_service.defer_morph_session_state_disposal(
                        shadow_morph_state
                    )
                except Exception as defer_exc:
                    cleanup_warnings.append(
                        "Morph runtime cleanup is pending: "
                        f"{type(exc).__name__}: {exc}; defer failed: "
                        f"{type(defer_exc).__name__}: {defer_exc}"
                    )
                else:
                    cleanup_warnings.append(str(exc))
        if morph_publication is not None:
            try:
                morph_publication.finalize()
            except Exception as exc:
                cleanup_warnings.append(
                    f"Morph profile staging cleanup is pending: {exc}"
                )
        try:
            shadow_cleanup_warning = self._dispose_shadow()
        except Exception as exc:
            self.closed = True
            shadow_cleanup_warning = (
                f"shadow-session cleanup is pending: {type(exc).__name__}: {exc}"
            )
        if shadow_cleanup_warning:
            cleanup_warnings.append(shadow_cleanup_warning)
        result = {
            "status": "accepted",
            "authoritative_revision": committed.revision,
            "validation": validation_payload,
            "renderer": RUST_MESH_RENDERER,
            "edit_backend": RUST_MESH_EDIT_BACKEND,
        }
        if cleanup_warnings:
            result["warnings"] = tuple(dict.fromkeys(cleanup_warnings))
        if exact_output_validation is not None:
            result["exact_output_validation"] = exact_output_validation
        if free_edit_output_validation is not None:
            result["free_edit_output_validation"] = free_edit_output_validation
        return result


    def _prepare_finish_profile_publication(self, prepared, output_policy, output_destination, output_destination_ready, stop_event):
        shadow_morph_root = self.root / "mesh_slider_profiles"
        with mesh_morph_profile_lock(shadow_morph_root):
            shadow_morph_profile_state = _capture_owned_profile_tree(
                shadow_morph_root
            )
        shadow_morph_fingerprint = shadow_morph_profile_state[2]
        if shadow_morph_fingerprint != self.acknowledged_morph_profile_fingerprint:
            raise RustMeshProtocolError(
                "Morph profiles changed outside an acknowledged CDMW command."
            )
        morph_publication: _MorphProfilePublication | None = None
        morph_profile_previous_state: tuple[
            bool,
            tuple[tuple[str, ProfileFileData], ...],
            str,
        ] | None = None
        if shadow_morph_fingerprint != self.morph_profile_base_fingerprint:
            if self.authoritative_morph_root is None:
                raise RustMeshValidationError(
                    "Morph profile changes cannot be published because CDMW settings are unavailable."
                )
            with mesh_morph_profile_lock(self.authoritative_morph_root):
                morph_profile_previous_state = _mesh_morph_profile_directory_state(
                    self.authoritative_morph_root
                )
                if (
                    morph_profile_previous_state[2]
                    != self.morph_profile_base_fingerprint
                ):
                    raise RustMeshValidationError(
                        "Morph profiles changed outside Edit Mesh; Finish was rejected."
                    )
                morph_publication = _MorphProfilePublication(
                    source=self.authoritative_morph_root,
                    shadow=shadow_morph_root,
                    expected_fingerprint=self.morph_profile_base_fingerprint,
                    shadow_expected_fingerprint=shadow_morph_fingerprint,
                )
                morph_publication.prepare()
        cleanup_warnings: list[str] = []
        validation_payload = _finish_validation_payload(prepared.validation_report)
        try:
            self._raise_if_cancelled(stop_event)
            if output_policy == MeshOutputPolicy.FREE_EDIT.value:
                self._validate_free_edit_destination_at_finish(
                    output_destination=output_destination,
                    output_destination_ready=output_destination_ready,
                )
            with self._lifecycle_lock:
                self._raise_if_cancelled(stop_event)
                if self.closed:
                    raise RustMeshCancellationError(
                        "Edit Mesh closed before authoritative publication."
                    )
                self._commit_started = True
        except Exception:
            if morph_publication is not None:
                try:
                    morph_publication.finalize()
                except Exception:
                    pass
            raise
        return morph_publication, morph_profile_previous_state, shadow_morph_profile_state, cleanup_warnings, validation_payload


    def _prepare_finish_mesh(self, stop_event):
        authoritative_session = self.authoritative_service._session(
            self.authoritative_session_id
        )
        with authoritative_session.export_lock:
            if authoritative_session.revision != self.base_revision:
                raise RustMeshValidationError(
                    "The CDMW mesh changed while Edit Mesh was open; Finish was rejected."
                )
            if (
                authoritative_session.geometry_layer_revision
                != self.base_geometry_layer_revision
            ):
                raise RustMeshValidationError(
                    "The CDMW geometry layers changed while Edit Mesh was open; "
                    "Finish was rejected."
                )
            if (
                authoritative_session.morph_session_revision
                != self.base_morph_session_revision
            ):
                raise RustMeshValidationError(
                    "The CDMW Morph & Refit state changed while Edit Mesh was open; "
                    "Finish was rejected."
                )
        shadow_view = self.shadow_service.session_view(self.shadow_session_id)
        exact_output_validation: dict[str, object] | None = None
        free_edit_output_validation: dict[str, object] | None = None
        if shadow_view.output_policy == MeshOutputPolicy.EXACT_GAME_ASSET.value:
            source_base = None
            if authoritative_session.archive_refit_context is None and authoritative_session.base_mesh_is_original_parse:
                source_base = authoritative_session.base_mesh
                if self.neutral_appearance is not None:
                    # The editor's own base is the edit it was opened on; a part that gained or
                    # lost vertices before that is judged against the file's part.
                    shadow = self.shadow_service._session(self.shadow_session_id)
                    source_base = (displayed_file_mesh(shadow) if parts_differ(source_base, shadow.base_mesh) else None)
            shadow_report = self.shadow_service.validate_export(self.shadow_session_id, original_mesh=source_base)
            self._raise_if_cancelled(stop_event)
            blockers = _validation_blockers(shadow_report)
            if blockers:
                raise RustMeshValidationError(blockers[0])
            exact_output_validation = self._validate_exact_output_writer(
                shadow_revision=shadow_view.revision,
                stop_event=stop_event,
            )
        elif shadow_view.output_policy == MeshOutputPolicy.FREE_EDIT.value:
            self._validate_free_edit_destination_at_finish(
                output_destination=shadow_view.output_destination,
                output_destination_ready=shadow_view.output_destination_ready,
            )
            free_edit_output_validation = self._validate_free_edit_output_writer(
                shadow_revision=shadow_view.revision,
                stop_event=stop_event,
            )
        elif shadow_view.output_policy == MeshOutputPolicy.REPLACEMENT_GAME_ASSET.value:
            replacement_snapshot = self.shadow_service.capture_export_snapshot(self.shadow_session_id, stop_event=stop_event)
            if replacement_snapshot.hair_state is not None:
                from cdmw.services.mesh_hair_output import validate_hair_output
                validate_hair_output(replacement_snapshot)
            self.shadow_service._replacement_output_for_snapshot(replacement_snapshot)
        shadow_session = self.shadow_service._session(self.shadow_session_id)
        with shadow_session.export_lock:
            shadow_edit_operations = tuple(copy.deepcopy(shadow_session.edit_operations))
            shadow_requires_edit_operations = bool(shadow_session.requires_edit_operations)
            geometry_layers = copy.deepcopy(shadow_session.geometry_layers)
            active_geometry_layer_id = shadow_session.active_geometry_layer_id
            geometry_layer_copy_counter = shadow_session.geometry_layer_copy_counter
            object_transform = copy.deepcopy(shadow_session.object_transform)
            output_policy = shadow_session.output_policy
            output_destination = shadow_session.output_destination
            output_destination_ready = shadow_session.output_destination_ready
        candidate = self.shadow_service.working_mesh(self.shadow_session_id, clone=True)
        setattr(candidate, "_cdmw_edit_operations", shadow_edit_operations)
        setattr(candidate, "_cdmw_requires_edit_operations", shadow_requires_edit_operations)
        candidate = self._source_coordinate_mesh(candidate)
        authoritative_mesh = self.authoritative_service.working_mesh(
            self.authoritative_session_id,
            clone=True,
        )
        _restore_authoritative_metadata(candidate, authoritative_mesh)
        prepared = self.authoritative_service.prepare_working_mesh_replacement(
            self.authoritative_session_id,
            candidate,
            validation_output_policy=shadow_view.output_policy,
            validation_output_destination=shadow_view.output_destination,
            validation_output_destination_ready=shadow_view.output_destination_ready,
            archive_refit_context=(replace(shadow_session.archive_refit_context, neutral_coordinates=False)
                                   if shadow_session.archive_refit_context is not None else None),
            replacement_state=(replace(shadow_session.replacement_state, neutral_coordinates=False)
                               if shadow_session.replacement_state is not None else None),
            hair_state=shadow_session.hair_state,
            replace_hair_state=True,
            replace_output_state=True,
            editor_candidate=editor_keeps_whole_mesh(shadow_session),
        )
        if prepared.expected_revision != self.base_revision:
            raise RustMeshValidationError(
                "The CDMW mesh changed while Edit Mesh was open; Finish was rejected."
            )
        self._raise_if_cancelled(stop_event)
        blockers = _validation_blockers(prepared.validation_report)
        if blockers:
            raise RustMeshValidationError(blockers[0])
        return authoritative_session, prepared, geometry_layers, active_geometry_layer_id, geometry_layer_copy_counter, object_transform, output_policy, output_destination, output_destination_ready, exact_output_validation, free_edit_output_validation


    @_with_protocol_lock
    @_with_pinned_session_root
    def finish(
        self,
        request: Mapping[str, object],
        *,
        stop_event: threading.Event | None = None,
    ) -> dict[str, object]:
        self._require_open()
        self.validate_message_identity(request)
        self._require_shadow_revision(request)
        self._raise_if_cancelled(stop_event)
        _validate_owned_session_tree(self.root, self.root_identity)
        self._require_acknowledged_profile_tree()
        self._require_authoring_enabled("finish this session")
        self._ensure_morph_authoring_resolved()
        hidden_parts = _finish_viewport_hidden_parts(request)
        (
            authoritative_session, prepared, geometry_layers, active_geometry_layer_id,
            geometry_layer_copy_counter, object_transform, output_policy, output_destination,
            output_destination_ready, exact_output_validation, free_edit_output_validation,
        ) = self._prepare_finish_mesh(
            stop_event,
        )
        (
            morph_publication, morph_profile_previous_state, shadow_morph_profile_state, cleanup_warnings,
            validation_payload,
        ) = self._prepare_finish_profile_publication(
            prepared, output_policy, output_destination, output_destination_ready, stop_event,
        )
        shadow_morph_state = None
        rollback_error: Exception | None = None
        try:
            shadow_morph_state = self.shadow_service.capture_morph_session_state(
                self.shadow_session_id
            )
            profile_lock_context = (
                mesh_morph_profile_lock(self.authoritative_morph_root)
                if morph_publication is not None
                and self.authoritative_morph_root is not None
                else nullcontext()
            )
            with authoritative_session.export_lock:
                with profile_lock_context:
                    try:
                        if morph_publication is not None:
                            morph_publication.publish()
                        committed = self.authoritative_service.commit_prepared_working_mesh_replacement(
                            prepared,
                            history_action="rust_edit_session",
                            history_label="Edit Session",
                            geometry_layers=geometry_layers,
                            active_geometry_layer_id=active_geometry_layer_id,
                            geometry_layer_copy_counter=geometry_layer_copy_counter,
                            object_transform=object_transform,
                            output_policy=output_policy,
                            output_destination=output_destination,
                            output_destination_ready=output_destination_ready,
                            expected_geometry_layer_revision=self.base_geometry_layer_revision,
                            expected_morph_session_revision=self.base_morph_session_revision,
                            morph_session_state=shadow_morph_state,
                            morph_profile_root=(
                                str(self.authoritative_morph_root)
                                if morph_profile_previous_state is not None
                                else None
                            ),
                            morph_profile_root_existed=(
                                morph_profile_previous_state[0]
                                if morph_profile_previous_state is not None
                                else None
                            ),
                            morph_profile_files=(
                                morph_profile_previous_state[1]
                                if morph_profile_previous_state is not None
                                else None
                            ),
                            morph_profile_after_root_existed=(
                                shadow_morph_profile_state[0]
                                if morph_profile_previous_state is not None
                                else None
                            ),
                            morph_profile_after_files=(
                                shadow_morph_profile_state[1]
                                if morph_profile_previous_state is not None
                                else None
                            ),
                            morph_profile_expected_fingerprint=(
                                morph_publication.published_fingerprint
                                if morph_publication is not None
                                else None
                            ),
                            require_reversible_history=True,
                        )
                        if hidden_parts is not None:
                            self._accept_viewport_hidden_parts(authoritative_session, hidden_parts)
                    except Exception:
                        if morph_publication is not None:
                            try:
                                morph_publication.rollback()
                            except Exception as exc:  # pragma: no cover - catastrophic filesystem rollback
                                rollback_error = exc
                        raise
        except Exception as commit_error:
            try:
                if shadow_morph_state is not None:
                    try:
                        self.shadow_service.dispose_morph_session_state(
                            shadow_morph_state
                        )
                    except Exception:
                        try:
                            self.shadow_service.defer_morph_session_state_disposal(
                                shadow_morph_state
                            )
                        except Exception:
                            pass
            finally:
                with self._lifecycle_lock:
                    self._commit_started = False
            if rollback_error is not None:
                raise RuntimeError(
                    "Edit Mesh Finish was rejected and Morph profile rollback also failed: "
                    f"{type(rollback_error).__name__}: {rollback_error}"
                ) from commit_error
            raise
        result = self._complete_accepted_finish(cleanup_warnings, committed, validation_payload, shadow_morph_state, morph_publication, exact_output_validation, free_edit_output_validation)
        # The draft holds these edits once its next save lands; until then the
        # recovery point stays, so a crash in between loses nothing (8.7 A1).
        self._end_editor_recovery(after_draft_save=True)
        try:
            self.authoritative_service.mark_history_clean(self.authoritative_session_id)
        except Exception:
            pass  # a clean mark is a hint for prompts, never a reason to fail Finish
        # Keep the typed host report with the revision actually committed. The
        # control payload may be staged on disk and describes a disposed shadow;
        # neither the Rust reply nor an old UI report is export authority.
        self.accepted_export_validation = (committed.revision, prepared.validation_report)
        return result

    def _accept_viewport_hidden_parts(self, session: object, hidden_parts: tuple[int, ...]) -> None:
        """Keep the editor's View ticks with the accepted mesh and its draft."""

        count = len(session.working_mesh.submeshes)
        accepted = tuple(index for index in hidden_parts if index < count)
        if accepted == session.viewport_hidden_parts:
            return
        session.viewport_hidden_parts = accepted
        self.viewport_hidden_parts = accepted
        # A View-only change does not move the mesh revision, so save it here.
        self.authoritative_service._schedule_mesh_layer_autosave(session)

    def cancel(self) -> None:
        """Discard: the user chose to drop the unfinished edits, recovery point too."""

        self.close(discard=True)

    def close(self, *, discard: bool = False) -> None:
        """End the session. Only a Discard the user chose ends the recovery point; any
        other close (a tab or CDMW closing, a superseded or failed open) keeps it, so
        the unfinished edits come back next time (section 8.9, review of 8b14e1b4)."""

        if self.closed:
            return
        if not self.request_cancel():
            return
        if discard or self.discard_requested:
            self._end_editor_recovery()  # discarded (P14)
        with self._protocol_lock:
            if not self.closed:
                self._dispose_shadow()

    def _dispose_shadow(self) -> str:
        warning = ""
        self._keep_tattoos()
        prefetch, self.morph_state_prefetch = self.morph_state_prefetch, None
        if prefetch is not None:
            prefetch[0].join()  # never close the session under a running morph query
        try:
            self.shadow_service.close_edit_session(
                self.shadow_session_id,
                force_without_saving=True,
            )
        except Exception as exc:  # semantic Finish/Cancel already owns the outcome
            warning = f"shadow-session cleanup is pending: {type(exc).__name__}: {exc}"
        finally:
            self.state_cache.clear()
            self.mesh_island_cache.clear()
            self.closed = True
        return warning


def _synthesis_max_dimension() -> int:
    """Largest side of a texture the editor synthesises (P4 V3).

    It follows the shared preview texture quality, as every viewport's textures
    do: a lower setting lowers it. 2048 stays the ceiling, since synthesis runs
    while the editor opens and is budgeted for that size.
    """

    from cdmw.core import archive_model_texture_config

    value = int(getattr(archive_model_texture_config, "MODEL_TEXTURE_DISPLAY_PREVIEW_MAX_DIMENSION", 2048) or 2048)
    return max(256, min(2048, value))


def deferred_morph_placeholder() -> dict[str, object]:
    """The morph state of an open whose morph query has not answered yet."""

    return {"available": False, "preparing": True, "reason": "Morph data is still being prepared."}


def _preserve_unchanged_rust_channel(
    original: list[tuple[float, ...]],
    candidate: list[tuple[float, ...]],
) -> list[tuple[float, ...]]:
    """Keep source precision where the editor's f32 value has not changed.

    Rust serializes f32 with its shortest round-tripping decimal. Comparing
    that JSON number to a Python double directly invents edits. Compare the
    actual f32 representations instead; even a one-ULP Rust edit remains real.
    """
    if len(original) != len(candidate):
        return candidate
    restored: list[tuple[float, ...]] = []
    try:
        for before, after in zip(original, candidate):
            if len(before) != len(after):
                raise RustMeshProtocolError("Mesh channel row width changed")
            if before == after:
                restored.append(before)
            else:
                restored.append(
                    tuple(
                        old
                        if old == new or struct.pack("<f", old) == struct.pack("<f", new)
                        else new
                        for old, new in zip(before, after)
                    )
                )
    except (OverflowError, struct.error) as exc:
        raise RustMeshProtocolError("Mesh channel exceeds finite f32 range") from exc
    return restored


def _finite_rows(value: object, width: int, label: str) -> list[tuple[float, ...]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise RustMeshProtocolError(f"Mesh candidate {label} must be an array")
    rows: list[tuple[float, ...]] = []
    for raw in value:
        if not isinstance(raw, list) or len(raw) != width:
            raise RustMeshProtocolError(
                f"Mesh candidate {label} rows must contain {width} values"
            )
        try:
            row = tuple(float(item) for item in raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise RustMeshProtocolError(f"Mesh candidate {label} is not numeric") from exc
        if any(not math.isfinite(item) for item in row):
            raise RustMeshProtocolError(f"Mesh candidate {label} contains non-finite values")
        rows.append(row)
    return rows


def _integer_values(value: object, label: str) -> list[int]:
    if not isinstance(value, list):
        raise RustMeshProtocolError(f"Mesh candidate {label} must be an array")
    result: list[int] = []
    for raw in value:
        if isinstance(raw, bool):
            raise RustMeshProtocolError(f"Mesh candidate {label} contains a boolean")
        try:
            integer = int(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise RustMeshProtocolError(f"Mesh candidate {label} is not integral") from exc
        if integer < 0 or integer != raw:
            raise RustMeshProtocolError(f"Mesh candidate {label} contains an invalid index")
        result.append(integer)
    return result


__all__ = [
    "RUST_MESH_AUTHORING_PACKAGE",
    "RUST_MESH_CANDIDATE",
    "RUST_MESH_EDIT_BACKEND",
    "RUST_MESH_EDITOR_BINARY",
    "RUST_MESH_EDITOR_PROTOCOL",
    "RUST_MESH_MAX_PAYLOAD_BYTES",
    "RUST_MESH_RENDERER",
    "RustMeshAuthoringError",
    "RustMeshAuthoringSession",
    "RustMeshCancellationError",
    "RustMeshExecutableResolution",
    "RustMeshProtocolError",
    "RustMeshValidationError",
    "prime_rust_mesh_preview_context",
    "read_owned_payload_reference",
    "resolve_rust_mesh_editor",
    "rust_mesh_editor_candidate_paths",
]
