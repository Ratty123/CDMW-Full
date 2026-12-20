from __future__ import annotations

from dataclasses import dataclass, field, fields
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Literal, NamedTuple, Optional, Tuple

from cdmw.domain.cancellation import RunCancelled
from cdmw.domain.model_preview_materials import (
    PreviewMaterialParameterInput,
    PreviewMaterialTextureInput,
)

if TYPE_CHECKING:
    from cdmw.core.mod_package import ModPackageExportOptions
    from cdmw.domain.textures.semantics import TextureUpscaleDecision

from cdmw.constants import (
    ALLOW_UNIQUE_BASENAME_FALLBACK,
    ARCHIVE_EXTRACT_ROOT,
    ARCHIVE_EXTENSION_FILTER,
    ARCHIVE_EXCLUDE_COMMON_TECHNICAL_SUFFIXES,
    ARCHIVE_EXCLUDE_FILTER_TEXT,
    ARCHIVE_FILTER_TEXT,
    ARCHIVE_MIN_SIZE_KB,
    ARCHIVE_PACKAGE_FILTER_TEXT,
    ARCHIVE_PACKAGE_ROOT,
    ARCHIVE_PREVIEWABLE_ONLY,
    ARCHIVE_BROWSER_VIEW_MODE,
    ARCHIVE_ROLE_FILTER,
    ARCHIVE_STRUCTURE_FILTER,
    CHAINNER_CHAIN_PATH,
    CHAINNER_EXE_PATH,
    CHAINNER_OVERRIDE_JSON,
    DEFAULT_UPSCALE_BACKEND,
    DEFAULT_UPSCALE_TEXTURE_PRESET,
    DDS_STAGING_ROOT,
    DEFAULT_DDS_CUSTOM_FORMAT,
    DEFAULT_DDS_CUSTOM_HEIGHT,
    DEFAULT_DDS_CUSTOM_MIP_COUNT,
    DEFAULT_DDS_CUSTOM_WIDTH,
    DEFAULT_DDS_FORMAT_MODE,
    DEFAULT_DDS_MIP_MODE,
    DEFAULT_DDS_SIZE_MODE,
    DRY_RUN,
    ENABLE_CHAINNER,
    ENABLE_AUTOMATIC_TEXTURE_RULES,
    ENABLE_UNSAFE_TECHNICAL_OVERRIDE,
    ENABLE_DDS_STAGING,
    ENABLE_INCREMENTAL_RESUME,
    ENABLE_MOD_READY_LOOSE_EXPORT,
    INCLUDE_FILTERS,
    LOG_CSV,
    MOD_READY_CREATE_NO_ENCRYPT,
    MOD_READY_EXPORT_ROOT,
    MOD_READY_PACKAGE_AUTHOR,
    MOD_READY_PACKAGE_DESCRIPTION,
    MOD_READY_PACKAGE_NEXUS_URL,
    MOD_READY_PACKAGE_TITLE,
    MOD_READY_PACKAGE_VERSION,
    ORIGINAL_DDS_ROOT,
    OUTPUT_ROOT,
    OVERWRITE_EXISTING_DDS,
    PNG_ROOT,
    TEXTURE_EDITOR_PNG_ROOT,
    REALESRGAN_NCNN_EXE_PATH,
    REALESRGAN_NCNN_MODEL_DIR,
    REALESRGAN_NCNN_MODEL_NAME,
    REALESRGAN_NCNN_SCALE,
    REALESRGAN_NCNN_TILE_SIZE,
    REALESRGAN_NCNN_EXTRA_ARGS,
    DEFAULT_UPSCALE_POST_CORRECTION,
    RETRY_SMALLER_TILE_ON_FAILURE,
    TEXTURE_RULES_TEXT,
)


IntermediateKind = Literal[
    "visible_color_png_path",
    "technical_preserve_path",
    "technical_high_precision_path",
]


AlphaPolicy = Literal[
    "none",
    "straight",
    "cutout_coverage",
    "channel_data",
    "premultiplied",
]


@dataclass(slots=True)
class TextureSemanticEvidence:
    items: Tuple[str, ...] = ()


@dataclass(slots=True)
class ChainnerChainAnalysis:
    node_count: int = 0
    schema_ids: List[str] = field(default_factory=list)
    load_image_dirs: List[Path] = field(default_factory=list)
    load_image_globs: List[str] = field(default_factory=list)
    load_image_recursive: List[bool] = field(default_factory=list)
    save_image_dirs: List[Path] = field(default_factory=list)
    save_image_formats: List[str] = field(default_factory=list)
    model_files: List[Path] = field(default_factory=list)
    upscaler_nodes: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    blocking_warnings: List[str] = field(default_factory=list)
    planner_compatible: bool = True


@dataclass(slots=True)
class TextureRule:
    pattern: str
    action: str = "process"
    format_value: Optional[str] = None
    size_value: Optional[str] = None
    mip_value: Optional[str] = None
    semantic_value: Optional[str] = None
    profile_value: Optional[str] = None
    colorspace_value: Optional[str] = None
    alpha_policy_value: Optional[str] = None
    intermediate_value: Optional[str] = None
    enabled: bool = True
    match_mode: str = "glob"
    workflow_profile_id: str = ""
    source_line: str = ""


@dataclass(slots=True)
class TextureWorkflowProfile:
    profile_id: str
    label: str
    action_mode: str = ""
    format_value: Optional[str] = None
    size_value: Optional[str] = None
    mip_value: Optional[str] = None
    ncnn_model_name: str = ""
    ncnn_scale: Optional[int] = None
    ncnn_tile_size: Optional[int] = None
    ncnn_extra_args: str = ""
    post_correction_mode: str = ""


@dataclass(slots=True)
class AppConfig:
    original_dds_root: str = ORIGINAL_DDS_ROOT
    png_root: str = PNG_ROOT
    texture_editor_png_root: str = TEXTURE_EDITOR_PNG_ROOT
    output_root: str = OUTPUT_ROOT
    dds_staging_root: str = DDS_STAGING_ROOT
    dds_format_mode: str = DEFAULT_DDS_FORMAT_MODE
    dds_custom_format: str = DEFAULT_DDS_CUSTOM_FORMAT
    dds_size_mode: str = DEFAULT_DDS_SIZE_MODE
    dds_custom_width: int = DEFAULT_DDS_CUSTOM_WIDTH
    dds_custom_height: int = DEFAULT_DDS_CUSTOM_HEIGHT
    dds_mip_mode: str = DEFAULT_DDS_MIP_MODE
    dds_custom_mip_count: int = DEFAULT_DDS_CUSTOM_MIP_COUNT
    enable_dds_staging: bool = ENABLE_DDS_STAGING
    enable_incremental_resume: bool = ENABLE_INCREMENTAL_RESUME
    texture_rules_text: str = TEXTURE_RULES_TEXT
    texture_rules: Tuple[TextureRule, ...] = field(default_factory=tuple)
    workflow_profiles: Tuple[TextureWorkflowProfile, ...] = field(default_factory=tuple)
    dry_run: bool = DRY_RUN
    csv_log_enabled: bool = bool(LOG_CSV.strip())
    csv_log_path: str = LOG_CSV
    allow_unique_basename_fallback: bool = ALLOW_UNIQUE_BASENAME_FALLBACK
    overwrite_existing_dds: bool = OVERWRITE_EXISTING_DDS
    include_filters: str = INCLUDE_FILTERS
    upscale_backend: str = DEFAULT_UPSCALE_BACKEND
    enable_chainner: bool = ENABLE_CHAINNER
    chainner_exe_path: str = CHAINNER_EXE_PATH
    chainner_chain_path: str = CHAINNER_CHAIN_PATH
    chainner_override_json: str = CHAINNER_OVERRIDE_JSON
    ncnn_exe_path: str = REALESRGAN_NCNN_EXE_PATH
    ncnn_model_dir: str = REALESRGAN_NCNN_MODEL_DIR
    ncnn_model_name: str = REALESRGAN_NCNN_MODEL_NAME
    ncnn_scale: int = REALESRGAN_NCNN_SCALE
    ncnn_tile_size: int = REALESRGAN_NCNN_TILE_SIZE
    ncnn_extra_args: str = REALESRGAN_NCNN_EXTRA_ARGS
    upscale_post_correction_mode: str = DEFAULT_UPSCALE_POST_CORRECTION
    upscale_texture_preset: str = DEFAULT_UPSCALE_TEXTURE_PRESET
    enable_automatic_texture_rules: bool = ENABLE_AUTOMATIC_TEXTURE_RULES
    enable_unsafe_technical_override: bool = ENABLE_UNSAFE_TECHNICAL_OVERRIDE
    retry_smaller_tile_on_failure: bool = RETRY_SMALLER_TILE_ON_FAILURE
    enable_mod_ready_loose_export: bool = ENABLE_MOD_READY_LOOSE_EXPORT
    mod_ready_export_root: str = MOD_READY_EXPORT_ROOT
    mod_ready_create_no_encrypt_file: bool = MOD_READY_CREATE_NO_ENCRYPT
    mod_ready_package_title: str = MOD_READY_PACKAGE_TITLE
    mod_ready_package_version: str = MOD_READY_PACKAGE_VERSION
    mod_ready_package_author: str = MOD_READY_PACKAGE_AUTHOR
    mod_ready_package_description: str = MOD_READY_PACKAGE_DESCRIPTION
    mod_ready_package_nexus_url: str = MOD_READY_PACKAGE_NEXUS_URL
    mod_ready_manager_profile: str = "dmm"
    mod_ready_manager_profiles: Tuple[str, ...] = field(default_factory=tuple)
    mod_ready_package_structure: str = ""
    mod_ready_create_manifest_json: bool = True
    mod_ready_create_mod_json: bool = False
    mod_ready_create_modinfo_json: bool = False
    mod_ready_create_info_json: bool = False
    mod_ready_create_zip: bool = False
    mod_ready_conflict_mode: str = ""
    mod_ready_target_language: str = ""
    archive_package_root: str = ARCHIVE_PACKAGE_ROOT
    archive_extract_root: str = ARCHIVE_EXTRACT_ROOT
    archive_filter_text: str = ARCHIVE_FILTER_TEXT
    archive_exclude_filter_text: str = ARCHIVE_EXCLUDE_FILTER_TEXT
    archive_extension_filter: str = ARCHIVE_EXTENSION_FILTER
    archive_package_filter_text: str = ARCHIVE_PACKAGE_FILTER_TEXT
    archive_structure_filter: str = ARCHIVE_STRUCTURE_FILTER
    archive_role_filter: str = ARCHIVE_ROLE_FILTER
    archive_exclude_common_technical_suffixes: bool = ARCHIVE_EXCLUDE_COMMON_TECHNICAL_SUFFIXES
    archive_min_size_kb: int = ARCHIVE_MIN_SIZE_KB
    archive_previewable_only: bool = ARCHIVE_PREVIEWABLE_ONLY
    archive_browser_view_mode: str = ARCHIVE_BROWSER_VIEW_MODE


@dataclass(slots=True)
class NormalizedConfig:
    original_dds_root: Path
    png_root: Path
    texture_editor_png_root: Optional[Path]
    output_root: Path
    dds_staging_root: Optional[Path]
    dds_format_mode: str
    dds_custom_format: str
    dds_size_mode: str
    dds_custom_width: int
    dds_custom_height: int
    dds_mip_mode: str
    dds_custom_mip_count: int
    enable_dds_staging: bool
    enable_incremental_resume: bool
    texture_rules_text: str
    texture_rules: Tuple[TextureRule, ...]
    workflow_profiles: Tuple[TextureWorkflowProfile, ...]
    dry_run: bool
    csv_log_path: Optional[Path]
    allow_unique_basename_fallback: bool
    overwrite_existing_dds: bool
    include_filter_patterns: Tuple[str, ...]
    upscale_backend: str
    enable_chainner: bool
    chainner_exe_path: Optional[Path]
    chainner_chain_path: Optional[Path]
    chainner_override_json: str
    ncnn_exe_path: Optional[Path]
    ncnn_model_dir: Optional[Path]
    ncnn_model_name: str
    ncnn_scale: int
    ncnn_tile_size: int
    ncnn_extra_args: str
    upscale_post_correction_mode: str
    upscale_texture_preset: str
    enable_automatic_texture_rules: bool
    enable_unsafe_technical_override: bool
    retry_smaller_tile_on_failure: bool
    enable_mod_ready_loose_export: bool
    mod_ready_export_root: Optional[Path]
    mod_ready_create_no_encrypt_file: bool
    mod_ready_package_info: ModPackageInfo
    mod_ready_export_options: "ModPackageExportOptions"


@dataclass(slots=True)
class DdsInfo:
    width: int
    height: int
    mip_count: int
    dds_format: str
    source_path: Path
    has_alpha: bool = False
    colorspace_intent: str = "unknown"
    precision_sensitive: bool = False
    packed_channel_risk: bool = False
    preserve_only_source: bool = False
    is_dx10: bool = False
    dx10_alpha_mode: str = "unknown"
    layout_kind: str = ""


@dataclass(frozen=True, slots=True)
class CrimsonDdsFinding:
    severity: Literal["fatal", "warning", "info"]
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class CrimsonDdsInfo:
    source_path: Optional[Path] = None
    vpath: str = ""
    width: int = 0
    height: int = 0
    mip_count: int = 0
    raw_mip_count: int = 0
    depth: int = 0
    dds_format: str = ""
    is_dx10: bool = False
    dxgi_format: int = 0
    fourcc: str = ""
    block_bytes: Optional[int] = None
    crimson_last4_header: Optional[int] = None
    last4_pathc: Optional[int] = None
    last4_path_class: Optional[int] = None
    last4_format_derived: Optional[int] = None
    effective_last4: Optional[int] = None
    requires_pathc: bool = False
    reserved1: Tuple[int, ...] = ()
    findings: Tuple[CrimsonDdsFinding, ...] = ()

    @property
    def has_fatal_findings(self) -> bool:
        return any(finding.severity == "fatal" for finding in self.findings)


@dataclass(slots=True)
class DdsOutputSettings:
    dds_format: str
    mip_count: int
    width: int
    height: int
    resize_to_dimensions: bool
    notes: List[str] = field(default_factory=list)
    source_color_policy: str = "auto"
    mip_alpha_policy: str = "default"
    alpha_coverage_reference: float = 0.5
    dds_alpha_mode: str = "unknown"


@dataclass(slots=True)
class TextureProcessingProfile:
    key: str
    label: str
    allowed_intermediate_kinds: Tuple[IntermediateKind, ...]
    preferred_dds_format: str
    colorspace_policy: str
    alpha_policy: AlphaPolicy
    mip_policy_hint: str
    preserve_only: bool = False


@dataclass(slots=True)
class TextureWorkflowDdsOverride:
    format_value: Optional[str] = None
    size_value: Optional[str] = None
    mip_value: Optional[str] = None


@dataclass(slots=True)
class EffectiveNcnnSettings:
    model_name: str = ""
    scale: int = 0
    tile_size: int = 0
    extra_args: str = ""
    post_correction_mode: str = ""


@dataclass(slots=True)
class BackendCapabilityDecision:
    backend: str
    path_kind: IntermediateKind | str
    compatible: bool
    execution_mode: str
    reason: str


@dataclass(slots=True)
class BackendCapabilityMatrix:
    backend: str
    decisions_by_path_kind: Dict[str, BackendCapabilityDecision] = field(default_factory=dict)
    planner_notes: Tuple[str, ...] = ()

    def decision_for(self, path_kind: str) -> BackendCapabilityDecision:
        return self.decisions_by_path_kind.get(
            path_kind,
            BackendCapabilityDecision(
                backend=self.backend,
                path_kind=path_kind,
                compatible=False,
                execution_mode="preserve_original",
                reason=f"Unsupported planner path kind: {path_kind}",
            ),
        )


@dataclass(slots=True)
class TextureProcessingPlan:
    dds_path: Path
    relative_path: Path
    dds_info: DdsInfo
    decision: "TextureUpscaleDecision"
    action: str
    action_reason: str
    path_kind: IntermediateKind | str
    intermediate_kind: IntermediateKind | str
    profile: TextureProcessingProfile
    alpha_policy: AlphaPolicy | str
    backend_capability: BackendCapabilityDecision
    requires_png_processing: bool
    preserve_reason: str = ""
    lossy_intermediate_warning: str = ""
    matched_rule: Optional[TextureRule] = None
    workflow_profile: Optional[TextureWorkflowProfile] = None
    effective_output_override: TextureWorkflowDdsOverride = field(default_factory=TextureWorkflowDdsOverride)
    effective_ncnn_settings: EffectiveNcnnSettings = field(default_factory=EffectiveNcnnSettings)
    semantic_evidence: TextureSemanticEvidence = field(default_factory=TextureSemanticEvidence)


ArchiveEntryIdentity = NamedTuple("ArchiveEntryIdentity", [("normalized_path", str), ("source_pamt", str), ("paz_index", int), ("entry_offset", int)])


def archive_package_folder(pamt_path) -> str:
    """Package folder of a ``.pamt`` path, keeping ``dlc/<name>/`` for DLC packages."""

    parts = [part for part in str(pamt_path).replace("\\", "/").split("/")[:-1] if part]
    if not parts:
        return "package"
    if len(parts) >= 3 and parts[-3].casefold() == "dlc":
        return "/".join(parts[-3:])
    return parts[-1].strip() or "package"


@dataclass(slots=True)
class ArchiveEntry:
    path: str
    pamt_path: Path
    paz_file: Path
    offset: int
    comp_size: int
    orig_size: int
    flags: int
    paz_index: int
    prepared_path: Optional[Path] = None
    prepared_sha256: str = ""
    prepared_note: str = ""
    content_analysis_json_path: Optional[Path] = None
    content_analysis_text_path: Optional[Path] = None
    content_analysis_version: str = ""
    prepared_size: Optional[int] = None
    # Stable provenance survives temporary prepared copies and draft round trips.
    local_source_path: Optional[Path] = None
    reference_only: bool = False
    result_lease: object | None = field(default=None, repr=False, compare=False)

    @property
    def identity(self) -> ArchiveEntryIdentity:
        return ArchiveEntryIdentity(
            normalized_path=str(self.path or "").replace("\\", "/").strip().strip("/").casefold(),
            source_pamt=str(self.pamt_path or "").replace("\\", "/").strip().casefold(),
            paz_index=int(self.paz_index or 0),
            entry_offset=int(self.offset or 0),
        )

    @property
    def extension(self) -> str:
        path = self.path
        slash_index = max(path.rfind("/"), path.rfind("\\"))
        dot_index = path.rfind(".")
        if dot_index <= slash_index:
            return ""
        return path[dot_index:].lower()

    @property
    def basename(self) -> str:
        path = self.path
        slash_index = max(path.rfind("/"), path.rfind("\\"))
        return path[slash_index + 1 :]

    @property
    def compressed(self) -> bool:
        return self.comp_size != self.orig_size

    @property
    def compression_type(self) -> int:
        return self.flags & 0x0F

    @property
    def compression_label(self) -> str:
        return {
            0: "None",
            1: "Partial",
            2: "LZ4",
            3: "Zlib",
            4: "QuickLZ",
        }.get(self.compression_type, str(self.compression_type))

    @property
    def encrypted(self) -> bool:
        return self.encryption_type != 0

    @property
    def encryption_type(self) -> int:
        return (self.flags >> 4) & 0x0F

    @property
    def encryption_label(self) -> str:
        return {
            0: "None",
            1: "ICE",
            2: "AES",
            3: "ChaCha20",
        }.get(self.encryption_type, str(self.encryption_type))

    @property
    def package_folder(self) -> str:
        """The package folder, with the DLC folders in front for a DLC package.

        The base game and a DLC both have a package folder named ``0015``; only the
        path from ``dlc`` tells them apart (``dlc/dlc_01/0015``).
        """
        return archive_package_folder(self.pamt_path)

    @property
    def package_label(self) -> str:
        return f"{self.package_folder}/{self.pamt_path.name}"


@dataclass(slots=True)
class JobResult:
    original_dds: str
    png: str
    output_dir: str
    width: int
    height: int
    original_mips: int
    used_mips: int
    dds_format: str
    status: str
    note: str


@dataclass(slots=True)
class ScanResult:
    total_files: int
    files: List[Path]


@dataclass(slots=True)
class RunSummary:
    total_files: int
    converted: int
    skipped: int
    failed: int
    cancelled: bool = False
    log_csv_path: Optional[Path] = None
    results: List[JobResult] = field(default_factory=list)


@dataclass(slots=True)
class MatchedOriginalTexture:
    package_root: str
    archive_relative_path: str
    loose_relative_path: Path
    original_dds_path: Optional[Path] = None
    archive_entry: Optional["ArchiveEntry"] = None
    match_reason: str = ""
    archive_session_id: str = ""
    archive_entry_id: Optional[int] = None
    archive_fingerprint: str = ""


@dataclass(slots=True)
class ReplaceAssistantItem:
    source_path: Path
    source_kind: str
    detected_relative_path: str = ""
    detected_package_root: str = ""
    matched_original: Optional[MatchedOriginalTexture] = None
    warning: str = ""
    status: str = "pending"
    status_detail: str = ""


@dataclass(slots=True)
class ModPackageInfo:
    title: str = MOD_READY_PACKAGE_TITLE
    version: str = MOD_READY_PACKAGE_VERSION
    author: str = MOD_READY_PACKAGE_AUTHOR
    description: str = MOD_READY_PACKAGE_DESCRIPTION
    nexus_url: str = MOD_READY_PACKAGE_NEXUS_URL


@dataclass(slots=True)
class ReplaceAssistantBuildOptions:
    package_output_root: Path
    overwrite_existing_package_files: bool
    create_no_encrypt_file: bool
    build_mode: str
    size_mode: str
    ncnn_exe_path: Optional[Path]
    ncnn_model_dir: Optional[Path]
    ncnn_model_name: str
    ncnn_scale: int
    ncnn_tile_size: int
    ncnn_extra_args: str
    retry_smaller_tile_on_failure: bool
    upscale_post_correction_mode: str
    upscale_texture_preset: str
    enable_automatic_texture_rules: bool
    enable_unsafe_technical_override: bool
    package_info: ModPackageInfo
    export_options: Optional["ModPackageExportOptions"] = None


@dataclass(slots=True)
class ReplaceAssistantReviewItem:
    source_path: Path
    relative_path: Path
    output_dds_path: Path
    original_dds_path: Optional[Path] = None
    build_mode: str = ""
    size_mode: str = ""


@dataclass(slots=True)
class ReplaceAssistantBuildSummary:
    total_items: int
    built_items: int
    skipped_items: int
    unresolved_items: int
    failed_items: int
    cancelled: bool = False
    output_root: Optional[Path] = None
    review_items: Tuple[ReplaceAssistantReviewItem, ...] = ()


@dataclass(slots=True)
class TextureEditorSourceBinding:
    launch_origin: str = ""
    display_name: str = ""
    source_path: str = ""
    source_identity_path: str = ""
    relative_path: str = ""
    package_root: str = ""
    archive_relative_path: str = ""
    original_dds_path: str = ""
    original_dds_format: str = ""
    texture_type: str = "unknown"
    semantic_subtype: str = "unknown"
    technical_warning: str = ""
    semantic_sidecar_texts: Tuple[str, ...] = ()
    mesh_session_id: str = ""
    mesh_resource_id: str = ""
    mesh_submesh_indices: Tuple[int, ...] = ()
    mesh_channel: str = ""
    mesh_commit_mode: str = ""


@dataclass(slots=True)
class TextureEditorLayer:
    layer_id: str
    name: str
    relative_png_path: str
    visible: bool = True
    opacity: int = 100
    blend_mode: str = "normal"
    offset_x: int = 0
    offset_y: int = 0
    locked: bool = False
    alpha_locked: bool = False
    mask_layer_id: str = ""
    mask_enabled: bool = True
    revision: int = 0
    thumbnail_cache_key: str = ""


@dataclass(slots=True)
class TextureEditorSelection:
    mode: str = "none"
    rect: Optional[Tuple[int, int, int, int]] = None
    polygon_points: Tuple[Tuple[float, float], ...] = ()
    mask_polygons: Tuple[Tuple[Tuple[float, float], ...], ...] = ()
    mask_png_blob: bytes = b""
    inverted: bool = False
    feather_radius: int = 0


@dataclass(slots=True)
class TextureEditorFloatingSelection:
    source_layer_id: str = ""
    label: str = ""
    bounds: Tuple[int, int, int, int] = (0, 0, 0, 0)
    offset_x: int = 0
    offset_y: int = 0
    scale_x: float = 1.0
    scale_y: float = 1.0
    rotation_degrees: float = 0.0
    flip_x: bool = False
    flip_y: bool = False
    paste_mode: str = "in_place"
    committed: bool = True


@dataclass(slots=True)
class TextureEditorToolSettings:
    tool: str = "paint"
    color_hex: str = "#C85A30"
    secondary_color_hex: str = "#FFFFFF"
    brush_preset: str = "custom"
    brush_tip: str = "round"
    brush_pattern: str = "solid"
    custom_brush_tip_path: str = ""
    symmetry_mode: str = "off"
    size_step_mode: str = "normal"
    paint_blend_mode: str = "normal"
    size: float = 32.0
    hardness: int = 80
    opacity: int = 100
    flow: int = 100
    spacing: int = 20
    roundness: int = 100
    angle_degrees: int = 0
    smoothing: int = 0
    strength: int = 50
    sharpen_mode: str = "unsharp_mask"
    soften_mode: str = "gaussian"
    smudge_strength: int = 45
    dodge_burn_mode: str = "dodge_midtones"
    dodge_burn_exposure: int = 20
    patch_blend: int = 70
    gradient_type: str = "linear"
    sample_visible_layers: bool = True
    clone_aligned: bool = True
    fill_tolerance: int = 24
    fill_contiguous: bool = True
    clone_source_point: Optional[Tuple[int, int]] = None
    selection_combine_mode: str = "replace"
    lasso_snap_to_edges: bool = False
    lasso_snap_radius: int = 10
    lasso_edge_sensitivity: int = 55
    recolor_mode: str = "tint"
    recolor_source_hex: str = "#808080"
    recolor_target_hex: str = "#C85A30"
    recolor_tolerance: int = 48
    recolor_strength: int = 100
    recolor_preserve_luminance: bool = True
    #: Pen pressure (0 to 1) for strokes that bring no per-point pressure. 1.0 paints at
    #: full strength, as before pressure existed; strokes from a tablet pass their own.
    pressure: float = 1.0


@dataclass(slots=True)
class TextureEditorHistoryEntry:
    label: str
    timestamp: float = 0.0


@dataclass(slots=True)
class TextureEditorCommand:
    kind: str
    label: str
    timestamp: float = 0.0
    dirty_bounds: Optional[Tuple[int, int, int, int]] = None
    checkpoint: bool = False


@dataclass(slots=True)
class TextureEditorAdjustmentLayer:
    layer_id: str
    name: str
    adjustment_type: str
    enabled: bool = True
    opacity: int = 100
    parameters: Dict[str, float] = field(default_factory=dict)
    mask_layer_id: str = ""
    revision: int = 0


@dataclass(slots=True)
class TextureEditorDocument:
    title: str
    width: int
    height: int
    project_path: Optional[Path] = None
    workspace_root: Optional[Path] = None
    active_layer_id: str = ""
    layers: Tuple[TextureEditorLayer, ...] = ()
    source_binding: TextureEditorSourceBinding = field(default_factory=TextureEditorSourceBinding)
    selection: TextureEditorSelection = field(default_factory=TextureEditorSelection)
    floating_selection: Optional[TextureEditorFloatingSelection] = None
    adjustment_layers: Tuple[TextureEditorAdjustmentLayer, ...] = ()
    technical_warning: str = ""
    last_flattened_png_path: str = ""
    composite_revision: int = 0
    quick_mask_enabled: bool = False
    edit_red_channel: bool = True
    edit_green_channel: bool = True
    edit_blue_channel: bool = True
    edit_alpha_channel: bool = True


@dataclass(slots=True)
class TextureEditorWorkspace:
    open_document_ids: Tuple[str, ...] = ()
    active_document_id: str = ""
    clipboard_kind: str = ""
    document_view_state: Dict[str, Dict[str, object]] = field(default_factory=dict)


@dataclass(slots=True)
class ComparePreviewPaneResult:
    status: str
    title: str = ""
    message: str = ""
    preview_png_path: str = ""
    preview_image: object = None
    metadata_summary: str = ""


class RelationKind(str, Enum):
    MESH = "mesh"
    LOD = "lod"
    MATERIAL_SIDECAR = "material_sidecar"
    TEXTURE = "texture"
    SKELETON = "skeleton"
    ANIMATION = "animation"
    METADATA = "metadata"


class RelationConfidence(str, Enum):
    AUTHORITATIVE = "authoritative"
    EXACT_PATH = "exact_path"
    PATH_NORMALIZED = "path_normalized"
    CROSS_PACKAGE = "cross_package"
    DERIVED_SAME_STEM = "derived_same_stem"
    DERIVED_FAMILY_HEURISTIC = "derived_family_heuristic"


class ImportIssueStatus(str, Enum):
    AUTO_FIXED = "auto-fixed"
    WARNING = "warning"
    REQUIRES_MANUAL_REVIEW = "requires-manual-review"


@dataclass(slots=True)
class AssetRelation:
    source_path: str = ""
    target_path: str = ""
    relation_kind: str = RelationKind.METADATA.value
    confidence: str = RelationConfidence.DERIVED_SAME_STEM.value
    role_label: str = ""
    status: str = "resolved"
    source_evidence: str = ""
    include_policy: str = "manual"
    warning: str = ""
    reason: str = ""
    source_entry: Optional["ArchiveEntry"] = None
    target_entry: Optional["ArchiveEntry"] = None
    semantic_label: str = ""
    semantic_hint: str = ""
    sidecar_parameter_name: str = ""
    material_name: str = ""
    package_label: str = ""
    source_table: str = ""
    source_field: str = ""


@dataclass(slots=True)
class AssetFamilyMember:
    group: str = "Other"
    role: str = ""
    display_name: str = ""
    path: str = ""
    status: str = "Missing"
    confidence: str = "Hint"
    source_evidence: str = ""
    include_policy: str = "manual"
    reason: str = ""
    warning: str = ""
    resolved_entry: Optional["ArchiveEntry"] = None
    source_table: str = ""
    source_field: str = ""


@dataclass(slots=True)
class AttachmentSocketInfo:
    name: str = ""
    parent: str = ""
    rotation: Tuple[float, ...] = ()
    translation: Tuple[float, ...] = ()
    ui_view: str = ""
    source_path: str = ""


@dataclass(slots=True)
class AttachmentStackEquipInfo:
    equip_type_name: str = ""
    socket_names: Tuple[str, ...] = ()
    origin_bone_name: str = ""
    axis: str = ""
    inner_part_names: str = ""
    push_origin_bone: str = ""
    source_path: str = ""


@dataclass(slots=True)
class AttachmentSocketDocument:
    source_path: str = ""
    sockets: Tuple[AttachmentSocketInfo, ...] = ()
    stack_equip_infos: Tuple[AttachmentStackEquipInfo, ...] = ()


@dataclass(slots=True)
class AttachmentBodyLocationChoice:
    label: str = ""
    group_name: str = ""
    socket_name: str = ""
    child_socket_name: str = ""
    parent: str = ""
    translation: Tuple[float, ...] = ()
    rotation: Tuple[float, ...] = ()
    source_path: str = ""
    source: str = ""
    note: str = ""
    used_by_part_names: Tuple[str, ...] = ()


@dataclass(slots=True)
class AttachmentPartInOutSocketInfo:
    part_name: str = ""
    in_socket_bone: str = ""
    out_socket_bone: str = ""
    in_child_socket_bone: str = ""
    out_child_socket_bone: str = ""
    bag_socket_bone: str = ""
    vehicle_bag_socket_bone: str = ""
    weapon_case_part: str = ""
    visible: str = ""
    source_path: str = ""
    attributes: Dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class AttachmentPartInOutDocument:
    source_path: str = ""
    rows: Tuple[AttachmentPartInOutSocketInfo, ...] = ()


@dataclass(slots=True)
class AttachmentPartInOutPatchDiff:
    part_name: str = ""
    field_name: str = ""
    old_value: str = ""
    new_value: str = ""


@dataclass(slots=True)
class AttachmentPartInOutPatchResult:
    text: str = ""
    diffs: Tuple[AttachmentPartInOutPatchDiff, ...] = ()
    patched_part_names: Tuple[str, ...] = ()


@dataclass(slots=True)
class AttachmentStackEquipTypePatchResult:
    text: str = ""
    old_equip_type: str = ""
    new_equip_type: str = ""
    changed: bool = False


@dataclass(slots=True)
class AttachmentEquipTypeRecord:
    name: str = ""
    row_id: int = 0
    row_index: int = 0
    row_offset: int = 0


@dataclass(slots=True)
class AttachmentItemInfoBehaviorRecord:
    item_id: int = 0
    internal_name: str = ""
    row_index: int = 0
    row_offset: int = 0
    row_end: int = 0
    model_hashes: Tuple[int, ...] = ()
    matched_model_hashes: Tuple[int, ...] = ()
    equip_type_hash: int = 0
    equip_type_name: str = ""
    equip_type_offset: int = 0


@dataclass(slots=True)
class AttachmentItemInfoBehaviorPatchResult:
    data: bytes = b""
    target_record: Optional[AttachmentItemInfoBehaviorRecord] = None
    source_record: Optional[AttachmentItemInfoBehaviorRecord] = None
    old_equip_type_name: str = ""
    new_equip_type_name: str = ""
    old_equip_type_hash: int = 0
    new_equip_type_hash: int = 0
    patch_offset: int = 0
    changed: bool = False
    proof_lines: Tuple[str, ...] = ()
    blocking_reason: str = ""


@dataclass(slots=True)
class AttachmentUniversalItemInfoBehaviorPatchResult:
    data: bytes = b""
    target_equip_type_name: str = ""
    target_equip_type_hash: int = 0
    source_equip_type_names: Tuple[str, ...] = ()
    changed_count: int = 0
    changed_counts_by_source: Tuple[Tuple[str, int], ...] = ()
    changed_offsets: Tuple[int, ...] = ()
    proof_lines: Tuple[str, ...] = ()
    changed: bool = False
    blocking_reason: str = ""


@dataclass(slots=True)
class AttachmentAnimationAliasPair:
    target_path: str = ""
    source_path: str = ""
    reason: str = ""


@dataclass(slots=True)
class AttachmentAnimationAliasPlanResult:
    pairs: Tuple[AttachmentAnimationAliasPair, ...] = ()
    skipped_paths: Tuple[str, ...] = ()
    proof_lines: Tuple[str, ...] = ()
    blocking_reason: str = ""


@dataclass(slots=True)
class AttachmentPlacementEvidence:
    source_path: str = ""
    source_kind: str = ""
    prefab_path: str = ""
    character_socket_name: str = ""
    character_socket_parent: str = ""
    character_socket_translation: Tuple[float, ...] = ()
    character_socket_rotation: Tuple[float, ...] = ()
    weapon_socket_name: str = ""
    weapon_socket_parent: str = ""
    weapon_socket_translation: Tuple[float, ...] = ()
    weapon_socket_rotation: Tuple[float, ...] = ()
    model_path: str = ""
    socket_file_path: str = ""
    skeleton_path: str = ""
    transform_fields: Tuple[str, ...] = ()
    confidence: str = "No placement chain"
    evidence: str = "No placement chain"
    reason: str = ""
    placement_modes: Tuple[str, ...] = ("Raw Model Origin",)


@dataclass(slots=True)
class AssetFamilyGraph:
    root_path: str = ""
    family_key: str = ""
    members: Tuple[str, ...] = ()
    member_rows: Tuple[AssetFamilyMember, ...] = ()
    relations: Tuple[AssetRelation, ...] = ()
    attachment_evidence: Tuple[AttachmentPlacementEvidence, ...] = ()
    grouped_paths: Dict[str, Tuple[str, ...]] = field(default_factory=dict)
    summary: str = ""


@dataclass(slots=True, frozen=True)
class ArchivePreviewTrack:
    """One playable sound inside a container that holds several.

    A Wwise sound bank is the case that needs this: the bank is one archive entry
    but embeds many sounds, and the decoder selects between them by subsong.
    """

    index: int
    """The one-based position the decoder uses to select this sound."""

    name: str
    """The sound's own identity, which for a bank is its Wwise source id."""

    size: int = 0


@dataclass(slots=True)
class ArchivePreviewResult:
    status: str
    title: str = ""
    metadata_summary: str = ""
    detail_text: str = ""
    quality_tier: str = "full"
    timings: Dict[str, float] = field(default_factory=dict)
    timing_summary: str = ""
    sidecar_generation: int = 0
    preview_image_path: str = ""
    preview_image: object = None
    preview_media_path: str = ""
    preview_media_kind: str = ""
    preview_tracks: Tuple["ArchivePreviewTrack", ...] = ()
    preview_track_index: int = 0
    preview_text: str = ""
    preview_model: object = None
    static_preview_image: object = None
    prepared_preview_model: Optional["PreparedModelPreviewData"] = None
    dotnet_preview_package_path: str = ""
    # Non-rendering compatibility field for cached results created before the
    # single-renderer migration. Production preview code must use the field above.
    native_preview_package_path: str = ""
    native_preview_diagnostics: Dict[str, object] = field(default_factory=dict)
    model_texture_references: Tuple["ArchiveModelTextureReference", ...] = ()
    asset_family_graph: Optional[AssetFamilyGraph] = None
    preferred_view: str = "info"
    warning_badge: str = ""
    warning_text: str = ""
    loose_file_path: str = ""
    loose_preview_image_path: str = ""
    loose_preview_image: object = None
    loose_preview_media_path: str = ""
    loose_preview_media_kind: str = ""
    loose_preview_title: str = ""
    loose_preview_metadata_summary: str = ""
    loose_preview_detail_text: str = ""
    # Optional direct DDS handoff; appended to retain positional construction compatibility.
    preview_texture_path: str = ""


@dataclass(slots=True)
class ModelPreviewMesh:
    material_name: str = ""
    texture_name: str = ""
    preview_color: Tuple[float, float, float] = ()
    positions: List[Tuple[float, float, float]] = field(default_factory=list)
    texture_coordinates: List[Tuple[float, float]] = field(default_factory=list)
    normals: List[Tuple[float, float, float]] = field(default_factory=list)
    indices: List[int] = field(default_factory=list)
    positions_binary: Dict[str, object] = field(default_factory=dict)
    texture_coordinates_binary: Dict[str, object] = field(default_factory=dict)
    normals_binary: Dict[str, object] = field(default_factory=dict)
    indices_binary: Dict[str, object] = field(default_factory=dict)
    source_submesh_index: int = -1
    source_vertex_indices: List[int] = field(default_factory=list)
    source_face_indices: List[int] = field(default_factory=list)
    source_vertex_indices_binary: Dict[str, object] = field(default_factory=dict)
    source_face_indices_binary: Dict[str, object] = field(default_factory=dict)
    source_vertex_range_start: int = -1
    source_vertex_range_count: int = 0
    source_face_range_start: int = -1
    source_face_range_count: int = 0
    preview_texture_path: str = ""
    preview_texture_dds_path: str = ""
    preview_texture_image: object = None
    preview_normal_texture_path: str = ""
    preview_normal_texture_dds_path: str = ""
    preview_normal_texture_image: object = None
    preview_normal_texture_name: str = ""
    preview_normal_texture_strength: float = 0.0
    preview_material_texture_path: str = ""
    preview_material_texture_dds_path: str = ""
    preview_material_texture_image: object = None
    preview_material_texture_name: str = ""
    preview_material_texture_type: str = ""
    preview_material_texture_subtype: str = ""
    preview_material_texture_packed_channels: Tuple[str, ...] = ()
    preview_height_texture_path: str = ""
    preview_height_texture_dds_path: str = ""
    preview_height_texture_image: object = None
    preview_height_texture_name: str = ""
    preview_emissive_texture_path: str = ""
    preview_emissive_texture_dds_path: str = ""
    preview_emissive_texture_image: object = None
    preview_emissive_texture_name: str = ""
    preview_base_texture_default_path: str = ""
    preview_base_texture_default_name: str = ""
    preview_normal_texture_default_path: str = ""
    preview_normal_texture_default_name: str = ""
    preview_normal_texture_default_strength: float = 0.0
    preview_material_texture_default_path: str = ""
    preview_material_texture_default_name: str = ""
    preview_material_texture_default_type: str = ""
    preview_material_texture_default_subtype: str = ""
    preview_material_texture_default_packed_channels: Tuple[str, ...] = ()
    preview_height_texture_default_path: str = ""
    preview_height_texture_default_name: str = ""
    preview_emissive_texture_default_path: str = ""
    preview_emissive_texture_default_name: str = ""
    preview_texture_flip_vertical: Optional[bool] = None
    preview_base_texture_source: str = ""
    preview_base_texture_quality: str = ""
    preview_sidecar_material_primitive: str = ""
    preview_sidecar_shader_family: str = ""
    preview_texture_brightness: float = 1.0
    preview_texture_tint: Tuple[float, float, float] = ()
    preview_texture_uv_scale: Tuple[float, float] = ()
    preview_vertex_color_mean: Tuple[float, float, float] = ()
    preview_vertex_alpha_mean: Optional[float] = None
    preview_vertex_alpha_min: Optional[float] = None
    preview_vertex_color_count: int = 0
    preview_texture_approximation_note: str = ""
    preview_material_texture_inputs: Tuple[PreviewMaterialTextureInput, ...] = ()
    preview_material_parameters: Tuple[PreviewMaterialParameterInput, ...] = ()
    preview_native_material_overrides: Dict[str, object] = field(default_factory=dict)
    preview_alpha_mode: str = ""
    preview_double_sided: bool = False
    preview_debug_flip_base_v: bool = False
    preview_debug_disable_support_maps: bool = False
    preview_role: str = ""


# Derived from the dataclass rather than written out, so a new decoded-image
# field cannot be added here and then silently missed by the clone helpers that
# drop images when handing a preview across a thread or cache boundary.
PREVIEW_MESH_IMAGE_FIELD_NAMES: Tuple[str, ...] = tuple(
    field_info.name
    for field_info in fields(ModelPreviewMesh)
    if field_info.name.endswith("_texture_image")
)


@dataclass(frozen=True, slots=True)
class PbdProfileDocument:
    path: str
    identity: ArchiveEntryIdentity
    data: bytes
    sha256: str
    archive_location: Tuple[str, str, int, int, int, int, int] | None = None


@dataclass(frozen=True, slots=True)
class PbdProfileBinding:
    profile_name: str
    submesh_name: str
    material_name: str
    variant_index: str
    profile_path: str = ""
    problem: str = ""


@dataclass(frozen=True, slots=True)
class PbdProfileContext:
    """Exact archive inputs for physics editing, separate from preview defaults."""

    source_identity: ArchiveEntryIdentity
    sidecar: Optional[PbdProfileDocument] = None
    catalogue: Optional[PbdProfileDocument] = None
    profiles: Tuple[PbdProfileDocument, ...] = ()
    bindings: Tuple[PbdProfileBinding, ...] = ()
    problem: str = ""


@dataclass(slots=True)
class PbdMaterialSettings:
    material_name: str = ""
    material_path: str = ""
    simulation_kind: str = "cloth"
    stretching_stiffness: float = 0.30
    bending_stiffness: float = 0.18
    damping: float = 0.65
    gravity: float = -10.0
    air_resistance: float = 1.0
    wind_response: float = 0.40
    solver_iterations: int = 30
    collision_enabled: bool = True
    is_cloak: bool = False
    collision_mode: str = "Normal"
    # Decoded guide defaults in build 1.0.0.2944, separate from preview heuristics.
    mass: float = 1.0
    use_vertex_alpha_position_blending: bool = True
    use_rotation_correction: bool = False
    underwater_guide_mesh_vertex_weight_coefficient: float = 1.0
    auto_weighting_exponential_base: float = 0.4
    auto_weighting_input_ratio_shift: float = 0.0
    shrink_when_shield_is_in_socket: bool = False
    use_input_position_collision: bool = False


@dataclass(slots=True)
class ClothPreviewConstraint:
    kind: str = "structural"
    a: int = 0
    b: int = 0
    rest_length: float = 0.0
    stiffness: float = 0.3


@dataclass(slots=True)
class ClothPreviewBatch:
    mesh_index: int = -1
    source_submesh_index: int = -1
    mesh_name: str = ""
    material_name: str = ""
    simulation_material_name: str = ""
    simulation_kind: str = "cloth"
    material_settings: PbdMaterialSettings = field(default_factory=PbdMaterialSettings)
    positions: Tuple[Tuple[float, float, float], ...] = ()
    triangles: Tuple[Tuple[int, int, int], ...] = ()
    pin_weights: Tuple[float, ...] = ()
    constraints: Tuple[ClothPreviewConstraint, ...] = ()
    bone_indices: Tuple[Tuple[int, ...], ...] = ()
    bone_weights: Tuple[Tuple[float, ...], ...] = ()
    notes: Tuple[str, ...] = ()


@dataclass(slots=True)
class ClothPreviewData:
    schema_version: int = 1
    source_path: str = ""
    summary: str = ""
    batches: Tuple[ClothPreviewBatch, ...] = ()
    limitations: Tuple[str, ...] = ()


@dataclass(slots=True)
class HkxPhysicsOverlayShape:
    shape_type: str = ""
    label: str = ""
    source_path: str = ""
    source_shape_index: int = -1
    simulation_role: str = ""
    simulation_role_description: str = ""
    body_name: str = ""
    socket_name: str = ""
    fixed_socket_name: str = ""
    physics_material_name: str = ""
    confidence: str = "experimental"
    read_only_reason: str = ""
    bounds_min: Tuple[float, float, float] = ()
    bounds_max: Tuple[float, float, float] = ()
    center: Tuple[float, float, float] = ()
    radius: float = 0.0
    capsule_start: Tuple[float, float, float] = ()
    capsule_end: Tuple[float, float, float] = ()
    vertices: Tuple[Tuple[float, float, float], ...] = ()
    faces: Tuple[Tuple[int, ...], ...] = ()
    placement_source: str = ""
    placement_target: str = ""
    placement_delta: Tuple[float, float, float] = ()


@dataclass(slots=True)
class HkxPhysicsOverlayAnchor:
    label: str = ""
    source_path: str = ""
    simulation_role: str = ""
    simulation_role_description: str = ""
    body_name: str = ""
    socket_name: str = ""
    fixed_socket_name: str = ""
    physics_material_name: str = ""
    skeleton_bone_name: str = ""
    skeleton_bone_index: int = -1
    skeleton_source_path: str = ""
    confidence: str = "experimental"
    position: Tuple[float, float, float] = ()
    shape_indices: Tuple[int, ...] = ()
    tuning_hints: Tuple[str, ...] = ()


@dataclass(slots=True)
class HkxPhysicsOverlayConstraint:
    label: str = ""
    source_path: str = ""
    constraint_type: str = ""
    simulation_role: str = ""
    simulation_role_description: str = ""
    body_name: str = ""
    socket_name: str = ""
    fixed_socket_name: str = ""
    confidence: str = "experimental"
    start: Tuple[float, float, float] = ()
    end: Tuple[float, float, float] = ()
    motor_hints: Tuple[str, ...] = ()
    limit_hints: Tuple[str, ...] = ()


@dataclass(slots=True)
class HkxPhysicsOverlayBone:
    name: str = ""
    source_path: str = ""
    index: int = -1
    parent_index: int = -1
    parent_name: str = ""
    position: Tuple[float, float, float] = ()
    parent_position: Tuple[float, float, float] = ()
    confidence: str = "skeleton_context"


@dataclass(slots=True)
class HkxPhysicsOverlayData:
    summary: str = ""
    source_paths: Tuple[str, ...] = ()
    simulation_role_counts: Tuple[Tuple[str, int], ...] = ()
    shapes: Tuple[HkxPhysicsOverlayShape, ...] = ()
    anchors: Tuple[HkxPhysicsOverlayAnchor, ...] = ()
    constraints: Tuple[HkxPhysicsOverlayConstraint, ...] = ()
    bones: Tuple[HkxPhysicsOverlayBone, ...] = ()
    skeleton_pose_enabled: bool = False
    skeleton_selected_bone_index: int = -1
    skeleton_pose_rotations: Tuple[Tuple[int, Tuple[float, float, float]], ...] = ()
    body_count: int = 0
    constraint_count: int = 0
    limitations: Tuple[str, ...] = ()


@dataclass(slots=True)
class ArchiveModelTextureReference:
    reference_name: str = ""
    material_name: str = ""
    semantic_label: str = ""
    semantic_hint: str = ""
    sidecar_parameter_name: str = ""
    sidecar_kind: str = ""
    linked_mesh_path: str = ""
    part_name: str = ""
    shader_family: str = ""
    texture_role: str = ""
    visualization_state: str = ""
    sidecar_texts: Tuple[str, ...] = ()
    resolution_status: str = "missing"
    resolved_archive_path: str = ""
    resolved_package_label: str = ""
    resolved_entry: Optional["ArchiveEntry"] = None
    preview_texture_path: str = ""
    usage_count: int = 0
    reference_kind: str = "texture"
    relation_group: str = "Textures"
    relation_reason: str = ""
    relation_confidence: str = RelationConfidence.DERIVED_SAME_STEM.value
    source_table: str = ""
    source_field: str = ""


@dataclass(slots=True)
class ModelPreviewData:
    path: str = ""
    format: str = ""
    summary: str = ""
    mesh_count: int = 0
    vertex_count: int = 0
    face_count: int = 0
    lod_index: int = -1
    lod_count: int = 0
    normalization_center: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    normalization_scale: float = 1.0
    preview_frame_kind: str = ""
    preview_frame_source_path: str = ""
    preview_grid_origin: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    preview_grid_normal_axis: str = "y"
    preview_grid_y: float = 0.0
    preview_grid_mode: str = ""
    preview_material_parity_mode: str = ""
    preview_original_materials_preserved: bool = False
    preview_reference_tint_mode: str = ""
    meshes: List[ModelPreviewMesh] = field(default_factory=list)
    physics_overlay: Optional[HkxPhysicsOverlayData] = None
    cloth_preview: Optional[ClothPreviewData] = None


@dataclass(slots=True)
class PreparedModelPreviewBatch:
    material_name: str = ""
    texture_name: str = ""
    vertex_blob: bytes = b""
    index_count: int = 0
    preview_texture_path: str = ""
    preview_texture_dds_path: str = ""
    preview_normal_texture_path: str = ""
    preview_normal_texture_dds_path: str = ""
    preview_material_texture_path: str = ""
    preview_material_texture_dds_path: str = ""
    preview_height_texture_path: str = ""
    preview_height_texture_dds_path: str = ""
    preview_emissive_texture_path: str = ""
    preview_emissive_texture_dds_path: str = ""
    preview_texture_flip_vertical: Optional[bool] = None
    preview_base_texture_quality: str = ""
    preview_texture_brightness: float = 1.0
    preview_texture_tint: Tuple[float, float, float] = ()
    preview_texture_uv_scale: Tuple[float, float] = ()
    preview_vertex_color_mean: Tuple[float, float, float] = ()
    preview_base_color: Tuple[float, float, float] = ()
    preview_bounds_min: Tuple[float, float, float] = ()
    preview_bounds_max: Tuple[float, float, float] = ()
    preview_vertex_alpha_mean: Optional[float] = None
    preview_vertex_alpha_min: Optional[float] = None
    preview_vertex_color_count: int = 0
    preview_normal_texture_strength: float = 0.0
    preview_material_texture_type: str = ""
    preview_material_texture_subtype: str = ""
    preview_material_texture_packed_channels: Tuple[str, ...] = ()
    preview_material_texture_inputs: Tuple[PreviewMaterialTextureInput, ...] = ()
    preview_native_material_overrides: Dict[str, object] = field(default_factory=dict)
    preview_alpha_mode: str = ""
    preview_double_sided: bool = False
    has_texture_coordinates: bool = False
    texture_wrap_repeat: bool = False
    tangents_usable: Optional[bool] = None
    preview_debug_flip_base_v: bool = False
    preview_debug_disable_support_maps: bool = False
    position_y_min: float = 0.0
    position_y_max: float = 0.0
    source_submesh_index: int = -1
    source_vertex_indices: Tuple[int, ...] = ()
    source_face_indices: Tuple[int, ...] = ()
    source_vertex_indices_binary: Dict[str, object] = field(default_factory=dict)
    source_face_indices_binary: Dict[str, object] = field(default_factory=dict)
    source_vertex_range_start: int = -1
    source_vertex_range_count: int = 0
    source_face_range_start: int = -1
    source_face_range_count: int = 0
    editor_identity_blob: bytes = b""
    editor_role: str = ""
    editor_part_name: str = ""
    editor_editable: bool = True
    cloth_preview: Optional[ClothPreviewBatch] = None


@dataclass(slots=True)
class PreparedModelPreviewData:
    source_path: str = ""
    format: str = ""
    summary: str = ""
    mesh_count: int = 0
    vertex_count: int = 0
    face_count: int = 0
    lod_index: int = -1
    lod_count: int = 0
    normalization_center: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    normalization_scale: float = 1.0
    preview_frame_kind: str = ""
    preview_frame_source_path: str = ""
    preview_grid_origin: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    preview_grid_normal_axis: str = "y"
    preview_grid_y: float = 0.0
    preview_grid_mode: str = ""
    preview_material_parity_mode: str = ""
    preview_original_materials_preserved: bool = False
    preview_reference_tint_mode: str = ""
    batches: Tuple[PreparedModelPreviewBatch, ...] = ()
    cloth_preview: Optional[ClothPreviewData] = None
    load_trace: Dict[str, float] = field(default_factory=dict)


@dataclass(slots=True)
class MeshImportDiff:
    field_name: str = ""
    original_value: str = ""
    imported_value: str = ""
    severity: str = ""
    safe_to_auto_fix: bool = False
    detail: str = ""


@dataclass(slots=True)
class ImportIssue:
    code: str = ""
    title: str = ""
    status: str = ImportIssueStatus.WARNING.value
    detail: str = ""
    diffs: Tuple[MeshImportDiff, ...] = ()


@dataclass(slots=True)
class ImportAutoFixResult:
    applied_fields: Tuple[str, ...] = ()
    warning_fields: Tuple[str, ...] = ()
    manual_review_fields: Tuple[str, ...] = ()
    issues: Tuple[ImportIssue, ...] = ()


MODEL_PREVIEW_RENDER_LIMITS: Dict[str, Tuple[float, float]] = {
    "preview_texture_max_dimension": (1024.0, 16384.0),
    "low_quality_texture_max_dimension": (128.0, 4096.0),
    "max_anisotropy": (1.0, 16.0),
    "d3d11_mip_lod_bias": (-2.0, 1.0),
    "d3d11_grid_spacing_scale": (0.1, 10.0),
    "d3d11_grid_line_count": (4.0, 40.0),
    "ambient_strength": (0.35, 1.0),
    "diffuse_wrap_bias": (0.20, 1.0),
    "diffuse_light_scale": (0.05, 1.5),
    "d3d11_light_azimuth_degrees": (-180.0, 180.0),
    "d3d11_light_elevation_degrees": (-80.0, 80.0),
    "d3d11_ao_strength": (0.0, 2.0),
    "d3d11_roughness_bias": (-0.5, 0.5),
    "d3d11_metalness_scale": (0.0, 2.0),
    "d3d11_environment_strength": (0.0, 2.0),
    "d3d11_emissive_gain": (0.0, 4.0),
    "d3d11_tone_exposure": (0.25, 2.0),
    "d3d11_tone_contrast": (0.50, 1.75),
    "d3d11_tone_gamma": (0.50, 2.20),
    "orbit_sensitivity": (0.05, 1.0),
    "pan_sensitivity": (0.05, 3.0),
    "gizmo_line_thickness_pixels": (1.0, 6.0),
    "gizmo_size_scale": (0.5, 3.0),
    "gizmo_label_size_pixels": (8.0, 32.0),
    "gizmo_handle_size_pixels": (4.0, 24.0),
    "normal_strength_cap": (0.0, 1.0),
    "normal_strength_floor": (0.0, 1.0),
    "height_effect_max": (0.0, 1.0),
    "cavity_clamp_min": (0.70, 1.0),
    "cavity_clamp_max": (1.0, 2.0),
    "specular_base": (0.0, 0.5),
    "specular_min": (0.0, 0.5),
    "specular_max": (0.0, 1.0),
    "shininess_base": (1.0, 128.0),
    "shininess_min": (1.0, 128.0),
    "shininess_max": (1.0, 256.0),
    "height_shininess_boost": (0.0, 64.0),
    "tool_pbd_cloth_wind_strength": (0.0, 2.0),
    "tool_pbd_cloth_wind_direction_degrees": (-180.0, 180.0),
}

MODEL_PREVIEW_VISIBLE_TEXTURE_MODES: Tuple[str, ...] = (
    "mesh_base_first",
    "layer_aware_visible",
    "sidecar_visible_first",
)

MODEL_PREVIEW_VISIBLE_TEXTURE_MODE_LABELS: Dict[str, str] = {
    "mesh_base_first": "Mesh Base First",
    "layer_aware_visible": "Layer-Aware Visible",
    "sidecar_visible_first": "Sidecar Visible First",
}

MODEL_PREVIEW_RENDER_DIAGNOSTIC_MODES: Tuple[str, ...] = (
    "lit",
    "rich_lit",
    "matcap",
    "wireframe",
    "vertex_normals",
    "uv_checker",
    "white_uniform",
    "shader_marker",
    "fragcoord_checker",
    "vertex_color",
    "normal",
    "uv",
    "cpu_average",
    "albedo_base_only",
    "base_direct",
    "base_no_tint",
    "base_alpha",
    "masked_layer_contribution",
    "normal_raw",
    "metalness",
    "roughness",
    "specular_gloss",
    "material_raw",
    "height_raw",
    "height_calibrated",
    "relief_control_test",
    "sampler_swap_base_on_unit2",
    "sampler_swap_material_on_unit0",
    "base_color",
    "texture_probe",
    "height_depth",
    "material_response",
    "metal_shine",
    "roughness_response",
    "final_lit",
    "source_pbr_preview",
    "cd_runtime_approx",
)

MODEL_PREVIEW_RENDER_DIAGNOSTIC_MODE_LABELS: Dict[str, str] = {
    "lit": "Lit",
    "rich_lit": "Enhanced Relief Preview",
    "matcap": "Matcap",
    "wireframe": "Wireframe",
    "vertex_normals": "Vertex Normals",
    "uv_checker": "UV Checker",
    "white_uniform": "White Uniform",
    "shader_marker": "Shader Marker",
    "fragcoord_checker": "FragCoord Checker",
    "vertex_color": "Vertex Color",
    "normal": "Geometry Normal",
    "uv": "UV",
    "cpu_average": "CPU Average Color",
    "albedo_base_only": "Albedo Base Only",
    "base_direct": "Base Texture Raw",
    "base_no_tint": "Base Texture No Tint",
    "base_alpha": "Base Alpha",
    "masked_layer_contribution": "Masked Layer Contribution",
    "normal_raw": "Normal Texture Raw",
    "metalness": "Metalness",
    "roughness": "Roughness",
    "specular_gloss": "Specular / Gloss",
    "material_raw": "Material Raw",
    "height_raw": "Height Raw",
    "height_calibrated": "Height Calibrated",
    "relief_control_test": "Relief Control Test",
    "sampler_swap_base_on_unit2": "Base On Unit 2",
    "sampler_swap_material_on_unit0": "Material On Unit 0",
    "base_color": "Base Color Guarded",
    "texture_probe": "Selected Texture Probe",
    "height_depth": "Height / Depth Response",
    "material_response": "Material Mask Response",
    "metal_shine": "Metal / Shine Response",
    "roughness_response": "Roughness Response",
    "final_lit": "Final Lit",
    "source_pbr_preview": "Source PBR Preview",
    "cd_runtime_approx": "CD Runtime Approx Preview",
}

MODEL_PREVIEW_ALPHA_HANDLING_MODES: Tuple[str, ...] = (
    "default",
    "ignore_discard",
    "force_opaque",
    "show_alpha",
)

MODEL_PREVIEW_ALPHA_HANDLING_LABELS: Dict[str, str] = {
    "default": "Default Discard",
    "ignore_discard": "Ignore Alpha Discard",
    "force_opaque": "Force Opaque",
    "show_alpha": "Show Alpha",
}

MODEL_PREVIEW_TEXTURE_PROBE_SOURCES: Tuple[str, ...] = (
    "base",
    "normal",
    "material",
    "height",
)

MODEL_PREVIEW_TEXTURE_PROBE_SOURCE_LABELS: Dict[str, str] = {
    "base": "Base",
    "normal": "Normal",
    "material": "Material",
    "height": "Height",
}

MODEL_PREVIEW_SAMPLER_PROBE_MODES: Tuple[str, ...] = (
    "normal",
    "force_unit0",
    "force_unit1",
    "force_unit2",
    "force_unit3",
    "force_unit4",
)

MODEL_PREVIEW_SAMPLER_PROBE_LABELS: Dict[str, str] = {
    "normal": "Normal Bindings",
    "force_unit0": "Force Unit 0",
    "force_unit1": "Force Unit 1",
    "force_unit2": "Force Unit 2",
    "force_unit3": "Force Unit 3",
    "force_unit4": "Force Unit 4",
}

MODEL_PREVIEW_DIFFUSE_SWIZZLE_MODES: Tuple[str, ...] = (
    "rgba",
    "bgra",
    "rrr",
    "ggg",
    "bbb",
    "aaa",
    "alpha_forced_opaque",
)

MODEL_PREVIEW_DIFFUSE_SWIZZLE_LABELS: Dict[str, str] = {
    "rgba": "RGBA",
    "bgra": "BGRA",
    "rrr": "RRR",
    "ggg": "GGG",
    "bbb": "BBB",
    "aaa": "AAA",
    "alpha_forced_opaque": "Alpha Forced Opaque",
}

# One list for every 3D viewport (P4 V3); see cdmw/domain/preview_view_modes.py.
from cdmw.domain.preview_view_modes import SHARED_VIEW_MODE_IDS as D3D11_PREVIEW_VIEW_MODES  # noqa: E402
from cdmw.domain.preview_view_modes import SHARED_VIEW_MODE_LABELS as D3D11_PREVIEW_VIEW_MODE_LABELS  # noqa: E402

D3D11_NORMAL_Y_MODES: Tuple[str, ...] = (
    "asset",
    "force_flip",
    "force_no_flip",
)

D3D11_NORMAL_Y_MODE_LABELS: Dict[str, str] = {
    "asset": "Asset default",
    "force_flip": "Force flip Y",
    "force_no_flip": "Force no flip Y",
}

D3D11_TEXTURE_ADDRESS_MODES: Tuple[str, ...] = (
    "wrap",
    "clamp",
)

D3D11_TEXTURE_ADDRESS_MODE_LABELS: Dict[str, str] = {
    "wrap": "Wrap",
    "clamp": "Clamp",
}


@dataclass(slots=True)
class ModelPreviewRenderSettings:
    # On by default since P3; stored profiles are moved once by
    # cdmw/ui/archive_browser/preview_settings_migration.py.
    use_textures_by_default: bool = True
    high_quality_by_default: bool = True
    preview_shadows: bool = True
    preview_ambient_occlusion: bool = True
    preview_lighting_preset: str = "studio_fixed"
    # Studio floor under the model (P2): on by default in every viewport.
    preview_ground_visible: bool = True
    preview_ground_grid_visible: bool = True
    alignment_use_final_output_preview: bool = False
    visible_texture_mode: str = "mesh_base_first"
    render_diagnostic_mode: str = "lit"
    alpha_handling_mode: str = "default"
    texture_probe_source: str = "base"
    sampler_probe_mode: str = "normal"
    diffuse_swizzle_mode: str = "rgba"
    disable_tint: bool = False
    disable_brightness: bool = True
    disable_uv_scale: bool = True
    force_nearest_no_mipmaps: bool = False
    disable_normal_map: bool = False
    disable_material_map: bool = False
    disable_height_map: bool = False
    disable_all_support_maps: bool = False
    flip_texture_v: bool = False
    disable_lighting: bool = False
    disable_depth_test: bool = False
    show_texture_debug_strip: bool = False
    show_physics_overlay: bool = True
    show_physics_simulation_preview: bool = False
    enable_tool_pbd_cloth_preview: bool = False
    pause_tool_pbd_cloth_preview: bool = False
    tool_pbd_cloth_wind_strength: float = 0.0
    tool_pbd_cloth_wind_direction_degrees: float = 35.0
    show_tool_pbd_cloth_pins: bool = False
    show_tool_pbd_cloth_colliders: bool = False
    solo_batch_index: int = -1
    preview_texture_max_dimension: int = 16384
    low_quality_texture_max_dimension: int = 2048
    max_anisotropy: int = 16
    d3d11_mip_lod_bias: float = -2.0
    # "#RRGGBB" viewport background for the resident .NET preview. The default
    # matches the renderer's built-in dark clear colour.
    d3d11_background_color: str = "#3B3B3B"
    # Resident viewport grid appearance: minor-line colour (major lines draw a
    # lightened variant), a multiplier on the scene grid spacing, and lines
    # each side of the origin. Defaults reproduce the fixed grid exactly.
    d3d11_grid_color: str = "#5A6978"
    # Topology overlay colours for the resident viewport. These are what makes a
    # solid+wire display readable: the untextured solid renders blue-grey, so a
    # wire close to it melts into the surface. Defaults match the renderer's own
    # MeshOverlayColors.Default so an unset preference changes nothing. The Edit
    # Mesh colour buttons still override these for the session, the same way the
    # in-viewport background choice outranks this payload.
    d3d11_wire_color: str = "#000000"
    d3d11_vertex_color: str = "#FFAE28"
    d3d11_grid_spacing_scale: float = 1.0
    d3d11_grid_line_count: int = 10
    d3d11_view_mode: str = "textured"
    d3d11_cull_back_faces: bool = False
    d3d11_light_azimuth_degrees: float = -10.0
    d3d11_light_elevation_degrees: float = 0.0
    d3d11_normal_y_mode: str = "asset"
    d3d11_ao_strength: float = 0.45
    d3d11_roughness_bias: float = -0.04
    d3d11_metalness_scale: float = 1.45
    d3d11_environment_strength: float = 0.62
    d3d11_emissive_gain: float = 2.2
    d3d11_tone_exposure: float = 1.00
    d3d11_tone_contrast: float = 1.08
    d3d11_tone_gamma: float = 0.92
    d3d11_texture_address_mode: str = "wrap"
    ambient_strength: float = 0.84
    diffuse_wrap_bias: float = 0.58
    diffuse_light_scale: float = 0.62
    orbit_sensitivity: float = 0.22
    pan_sensitivity: float = 0.60
    invert_orbit_x: bool = False
    invert_orbit_y: bool = False
    invert_pan_x: bool = False
    invert_pan_y: bool = False
    # Held modifiers that hand the left button to the camera while an edit tool
    # owns it. cdmw.domain.camera_bindings owns the legal values and resolves a
    # colliding pair; these two are only the stored choice.
    camera_orbit_modifier: str = "alt_or_ctrl"
    camera_pan_modifier: str = "shift"
    # What dragging with the middle button (the held scroll wheel) or the right
    # button does: "pan" or "orbit". cdmw.domain.camera_bindings owns the legal
    # values; these cannot collide with anything.
    camera_middle_drag: str = "pan"
    camera_right_drag: str = "pan"
    gizmo_x_axis_color: str = "#EB4B4B"
    gizmo_y_axis_color: str = "#50DC69"
    gizmo_z_axis_color: str = "#4B91FF"
    gizmo_highlight_color: str = "#FFE15F"
    gizmo_label_color: str = "#F5F8FC"
    gizmo_line_thickness_pixels: float = 1.0
    gizmo_size_scale: float = 1.0
    gizmo_label_size_pixels: float = 12.0
    gizmo_handle_size_pixels: float = 8.0
    normal_strength_cap: float = 1.00
    normal_strength_floor: float = 0.50
    height_effect_max: float = 1.00
    cavity_clamp_min: float = 0.75
    cavity_clamp_max: float = 1.25
    specular_base: float = 0.055
    specular_min: float = 0.055
    specular_max: float = 0.52
    shininess_base: float = 36.0
    shininess_min: float = 28.0
    shininess_max: float = 152.0
    height_shininess_boost: float = 16.0


@dataclass(slots=True)
class ArchivePerformanceSettings:
    resource_profile: str = "balanced_60fps"
    archive_fetch_batch_size: int = 0
    native_archive_acceleration: bool = True
    enable_sidecar_indexing: bool = False
    sidecar_worker_count: int = 0
    preview_cache_limit: int = 64
    native_preview_cache_mode: str = "balanced"
    quick_then_full_preview: bool = True
    maximum_indexing_priority: bool = False
    durable_exports: bool = True


def clamp_archive_performance_settings(
    settings: Optional[ArchivePerformanceSettings] = None,
) -> ArchivePerformanceSettings:
    current = settings if isinstance(settings, ArchivePerformanceSettings) else ArchivePerformanceSettings()
    try:
        sidecar_worker_count = int(current.sidecar_worker_count)
    except (TypeError, ValueError):
        sidecar_worker_count = 0
    try:
        preview_cache_limit = int(current.preview_cache_limit)
    except (TypeError, ValueError):
        preview_cache_limit = 64
    resource_profile = str(getattr(current, "resource_profile", "balanced_60fps") or "balanced_60fps")
    if resource_profile not in {"balanced_60fps", "maximum_throughput", "quiet_laptop"}:
        resource_profile = "balanced_60fps"
    native_preview_cache_mode = str(getattr(current, "native_preview_cache_mode", "balanced") or "balanced").strip().lower()
    if native_preview_cache_mode not in {"off", "balanced", "aggressive"}:
        native_preview_cache_mode = "balanced"
    try:
        archive_fetch_batch_size = int(getattr(current, "archive_fetch_batch_size", 0))
    except (TypeError, ValueError):
        archive_fetch_batch_size = 0
    return ArchivePerformanceSettings(
        resource_profile=resource_profile,
        archive_fetch_batch_size=max(0, min(5000, archive_fetch_batch_size)),
        native_archive_acceleration=bool(getattr(current, "native_archive_acceleration", True)),
        enable_sidecar_indexing=bool(current.enable_sidecar_indexing),
        sidecar_worker_count=max(0, min(16, sidecar_worker_count)),
        preview_cache_limit=max(12, min(256, preview_cache_limit)),
        native_preview_cache_mode=native_preview_cache_mode,
        quick_then_full_preview=bool(current.quick_then_full_preview),
        maximum_indexing_priority=bool(current.maximum_indexing_priority),
        durable_exports=bool(getattr(current, "durable_exports", True)),
    )


#: The lighting presets the previews offer. "icon_studio" (Game icon studio) is
#: retired: a stored choice of it reads as Studio (fixed lights), the default.
LIGHTING_PRESET_IDS = ("neutral_studio", "showcase", "dark", "studio_fixed")
DEFAULT_LIGHTING_PRESET = "studio_fixed"


def normalize_lighting_preset(value: object) -> str:
    text = str(value or "").strip().lower()
    if text == "icon_studio":
        return DEFAULT_LIGHTING_PRESET
    return text if text in LIGHTING_PRESET_IDS else DEFAULT_LIGHTING_PRESET


def clamp_model_preview_render_settings(
    settings: Optional[ModelPreviewRenderSettings] = None,
) -> ModelPreviewRenderSettings:
    defaults = ModelPreviewRenderSettings()
    if settings is None:
        value = ModelPreviewRenderSettings()
    else:
        value = ModelPreviewRenderSettings(
            **{
                field_info.name: getattr(settings, field_info.name, getattr(defaults, field_info.name))
                for field_info in fields(ModelPreviewRenderSettings)
            }
        )

    value.preview_lighting_preset = normalize_lighting_preset(value.preview_lighting_preset)

    int_fields = {
        "preview_texture_max_dimension",
        "low_quality_texture_max_dimension",
        "max_anisotropy",
        "d3d11_grid_line_count",
    }
    for field_name, (minimum, maximum) in MODEL_PREVIEW_RENDER_LIMITS.items():
        raw_value = getattr(value, field_name)
        try:
            numeric_value = float(raw_value)
        except (TypeError, ValueError):
            numeric_value = float(getattr(ModelPreviewRenderSettings(), field_name))
        clamped_value = max(minimum, min(maximum, numeric_value))
        if field_name in int_fields:
            setattr(value, field_name, int(round(clamped_value)))
        else:
            setattr(value, field_name, float(clamped_value))

    for field_name in (
        "gizmo_x_axis_color",
        "gizmo_y_axis_color",
        "gizmo_z_axis_color",
        "gizmo_highlight_color",
        "gizmo_label_color",
        "d3d11_background_color",
        "d3d11_grid_color",
        "d3d11_wire_color",
        "d3d11_vertex_color",
    ):
        fallback = str(getattr(defaults, field_name))
        candidate = str(getattr(value, field_name, fallback) or "").strip()
        try:
            valid = len(candidate) == 7 and candidate[0] == "#" and int(candidate[1:], 16) >= 0
        except ValueError:
            valid = False
        setattr(value, field_name, candidate.upper() if valid else fallback)

    value.normal_strength_floor = min(value.normal_strength_floor, value.normal_strength_cap)
    value.cavity_clamp_min = min(value.cavity_clamp_min, value.cavity_clamp_max)
    value.specular_min = min(value.specular_min, value.specular_max)
    value.shininess_min = min(value.shininess_min, value.shininess_max)
    normalized_visible_texture_mode = str(getattr(value, "visible_texture_mode", "") or "").strip().lower()
    if normalized_visible_texture_mode not in MODEL_PREVIEW_VISIBLE_TEXTURE_MODES:
        normalized_visible_texture_mode = ModelPreviewRenderSettings().visible_texture_mode
    value.visible_texture_mode = normalized_visible_texture_mode
    normalized_render_diagnostic_mode = str(getattr(value, "render_diagnostic_mode", "") or "").strip().lower()
    if normalized_render_diagnostic_mode not in MODEL_PREVIEW_RENDER_DIAGNOSTIC_MODES:
        normalized_render_diagnostic_mode = ModelPreviewRenderSettings().render_diagnostic_mode
    value.render_diagnostic_mode = normalized_render_diagnostic_mode
    normalized_alpha_mode = str(getattr(value, "alpha_handling_mode", "") or "").strip().lower()
    if normalized_alpha_mode not in MODEL_PREVIEW_ALPHA_HANDLING_MODES:
        normalized_alpha_mode = ModelPreviewRenderSettings().alpha_handling_mode
    value.alpha_handling_mode = normalized_alpha_mode
    normalized_probe_source = str(getattr(value, "texture_probe_source", "") or "").strip().lower()
    if normalized_probe_source not in MODEL_PREVIEW_TEXTURE_PROBE_SOURCES:
        normalized_probe_source = ModelPreviewRenderSettings().texture_probe_source
    value.texture_probe_source = normalized_probe_source
    normalized_sampler_probe = str(getattr(value, "sampler_probe_mode", "") or "").strip().lower()
    if normalized_sampler_probe not in MODEL_PREVIEW_SAMPLER_PROBE_MODES:
        normalized_sampler_probe = ModelPreviewRenderSettings().sampler_probe_mode
    value.sampler_probe_mode = normalized_sampler_probe
    normalized_swizzle = str(getattr(value, "diffuse_swizzle_mode", "") or "").strip().lower()
    if normalized_swizzle not in MODEL_PREVIEW_DIFFUSE_SWIZZLE_MODES:
        normalized_swizzle = ModelPreviewRenderSettings().diffuse_swizzle_mode
    value.diffuse_swizzle_mode = normalized_swizzle
    from cdmw.domain.preview_view_modes import shared_view_mode

    value.d3d11_view_mode = shared_view_mode(getattr(value, "d3d11_view_mode", ""))
    normalized_d3d11_normal_y_mode = str(getattr(value, "d3d11_normal_y_mode", "") or "").strip().lower()
    if normalized_d3d11_normal_y_mode not in D3D11_NORMAL_Y_MODES:
        normalized_d3d11_normal_y_mode = ModelPreviewRenderSettings().d3d11_normal_y_mode
    value.d3d11_normal_y_mode = normalized_d3d11_normal_y_mode
    normalized_d3d11_texture_address_mode = str(
        getattr(value, "d3d11_texture_address_mode", "") or ""
    ).strip().lower()
    if normalized_d3d11_texture_address_mode not in D3D11_TEXTURE_ADDRESS_MODES:
        normalized_d3d11_texture_address_mode = ModelPreviewRenderSettings().d3d11_texture_address_mode
    value.d3d11_texture_address_mode = normalized_d3d11_texture_address_mode
    try:
        value.solo_batch_index = max(-1, min(4096, int(value.solo_batch_index)))
    except (TypeError, ValueError):
        value.solo_batch_index = ModelPreviewRenderSettings().solo_batch_index
    return value


@dataclass
class PathcEntry:
    texture_header_index: int
    collision_start_index: int
    collision_end_index: int
    compressed_block_infos: bytes
    checksum: int = 0


from cdmw.models_pathc import PathcCollisionEntry, PathcLookupResult

def default_config() -> AppConfig:
    return AppConfig()
