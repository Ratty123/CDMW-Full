#![forbid(unsafe_code)]

use cdmw_formats::{MeshDocument, MeshFormat, MeshLod, SourceRange, Submesh};
use cdmw_mesh::hair::HairState;
use cdmw_mesh::{Provenance, VertexHandle, WorkingMesh};
use cdmw_texture::{DdsMetadata, TextureRole, inspect_dds, inspect_dds_with_verified_sha256};
use crossbeam_channel::{Receiver, Sender, TryRecvError, bounded};
use serde::{Deserialize, Serialize, de::IgnoredAny};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread;
use std::time::{Duration, SystemTime};
use thiserror::Error;

mod mesh_document_binary;
mod translation_transfer;

pub const PROTOCOL: &str = "cdmw_rust_mesh_editor_protocol_v1";
pub const PACKAGE_SCHEMA: &str = "cdmw_rust_mesh_authoring_package_v1";
pub const PREVIEW_PROTOCOL: &str = "cdmw_rust_preview_protocol_v1";
pub const PREVIEW_PACKAGE_SCHEMA: &str = "cdmw_rust_preview_package_v1";
pub const PREVIEW_BACKEND: &str = "cdmw_rust_preview_0.1";
pub const CANDIDATE_SCHEMA: &str = "cdmw_rust_mesh_candidate_v1";
pub const RENDERER: &str = "wgpu_d3d12_rust";
pub const EDIT_BACKEND: &str = "cdmw_rust_mesh_0.1";
const MAX_PAYLOAD_BYTES: u64 = 512 * 1024 * 1024;
const MAX_MANIFEST_BYTES: u64 = 16 * 1024 * 1024;
/// A cancel's reason stays far below the host's control-line limit.
const MAX_CANCEL_REASON_CHARS: usize = 1_000;
const MAX_CONTROL_LINE_BYTES: usize = 256 * 1024;
const CONTROL_QUEUE_BOUND: usize = 256;
const OUTBOUND_QUEUE_BOUND: usize = 64;
// The slider profile library CDMW copies into every session. CDMW supports large
// libraries (5e9a23559) and copies the same bounds (PROFILE_MAX_FILE_BYTES and
// PROFILE_MAX_TOTAL_BYTES in mesh_rust_authoring.py, compared by a test); the editor only
// checks this folder, it does not read it. At 8 and 64 MiB a large library stopped every
// open (2026-11-24).
const MAX_PROFILE_FILE_BYTES: u64 = 256 * 1024 * 1024;
const MAX_PROFILE_TOTAL_BYTES: u64 = 1024 * 1024 * 1024;
const MAX_PROFILE_ENTRIES: usize = 4_096;
const MAX_PROFILE_DEPTH: usize = 4;
const MAX_TEXTURE_RESOURCES: usize = 4_096;
pub(crate) const MAX_TEXTURE_TOTAL_BYTES: u64 = 512 * 1024 * 1024;
const MAX_EFFECT_TEXTURE_RESOURCES: usize = 128;
const MAX_EFFECT_TEXTURE_FILE_BYTES: u64 = 64 * 1024 * 1024;
const MAX_EFFECT_TEXTURE_TOTAL_BYTES: u64 = 512 * 1024 * 1024;
const MAX_EFFECT_OVERLAY_BYTES: u64 = 256 * 1024 * 1024;
const MAX_MATERIAL_PRESENTATIONS: usize = 2_048;
const MAX_PREVIEW_CORE_BATCHES: usize = 4_096;
const MAX_PREVIEW_CORE_VERTICES: usize = 2_000_000;
const PREVIEW_CORE_VERTEX_BYTES: usize = 23 * std::mem::size_of::<f32>();
const PREVIEW_CORE_IDENTITY_BYTES: usize = 2 * std::mem::size_of::<i32>();
const PREVIEW_CORE_MATERIAL_GRAPH_VERSION: u64 = 5;
const PREVIEW_CORE_MATERIAL_SEMANTICS_VERSION: u64 = 10;
const PREVIEW_CORE_TRANSPORT_GRAPH_SCHEMA: u64 = 1;
const MAX_PREVIEW_CORE_MATERIAL_LAYERS: usize = 64;

#[derive(Debug, Error)]
pub enum SessionError {
    #[error("CDMW session manifest is invalid: {0}")]
    InvalidManifest(String),
    #[error("CDMW session payload is invalid: {0}")]
    InvalidPayload(String),
    #[error("CDMW session protocol failed: {0}")]
    Protocol(String),
    #[error("CDMW session IO failed: {0}")]
    Io(#[from] std::io::Error),
    #[error("CDMW session JSON failed: {0}")]
    Json(#[from] serde_json::Error),
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq)]
pub struct FileReference {
    pub path: String,
    pub data_type: String,
    pub count: u64,
    pub byte_length: u64,
    pub sha256: String,
    pub content_type: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct SessionTextureReference {
    pub label: String,
    pub role: TextureRole,
    pub file: FileReference,
    pub material_indices_by_lod: Vec<Vec<u32>>,
}

#[derive(Debug, Clone)]
pub struct CdmwTextureResource {
    pub label: String,
    pub role: TextureRole,
    pub metadata: DdsMetadata,
    pub bytes: Arc<[u8]>,
    pub material_indices_by_lod: Vec<Vec<u32>>,
}

#[derive(Debug)]
pub struct CdmwMaterialUpdate {
    pub key: String,
    pub textures: Vec<CdmwTextureResource>,
    pub material_presentations: Vec<SessionMaterialPresentation>,
    pub reason: String,
    pub layers: Vec<cdmw_render_wgpu::MaterialLayerSet>,
}

#[derive(Deserialize)]
struct MaterialStatePayload {
    key: String,
    textures: Vec<SessionTextureReference>,
    material_presentations: Vec<SessionMaterialPresentation>,
    reason: String,
    #[serde(default)]
    preview_core_material_graph: Option<PreviewCoreMaterialGraph>,
    #[serde(default)]
    material_contract: Value,
}

#[derive(Debug, Clone, Deserialize)]
pub struct EffectTextureReference {
    pub archive_path: String,
    pub file: FileReference,
}

#[derive(Debug, Clone)]
pub struct CdmwEffectTextureResource {
    pub archive_path: String,
    pub _metadata: DdsMetadata,
    pub bytes: Arc<[u8]>,
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq)]
pub struct SessionSurfaceProfileFallbacks {
    pub roughness: f32,
    pub metalness: f32,
    pub specular: f32,
    pub height_scale: f32,
    pub anisotropy: f32,
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq)]
pub struct SessionSurfaceProfileAuthored {
    pub roughness: bool,
    pub metalness: bool,
    pub specular: bool,
    pub height_scale: bool,
    #[serde(default)]
    pub anisotropy: bool,
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq)]
pub struct SessionSurfaceProfileFallbackApplied {
    pub roughness: bool,
    pub metalness: bool,
    pub specular: bool,
    pub height_scale: bool,
    pub anisotropy: bool,
}

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq)]
pub struct SessionSurfaceProfile {
    pub family: String,
    pub family_code: u32,
    pub finish: String,
    pub structure: String,
    pub coating: String,
    pub confidence: f32,
    pub evidence: String,
    pub fallbacks: SessionSurfaceProfileFallbacks,
    pub authored: SessionSurfaceProfileAuthored,
    pub fallback_applied: SessionSurfaceProfileFallbackApplied,
}

#[derive(Debug, Clone, Deserialize, PartialEq)]
pub struct SessionMaterialPresentation {
    pub lod_index: u32,
    pub material_index: u32,
    pub material_slot_index: u32,
    pub material_category: String,
    pub category_code: u32,
    pub category_confidence: f32,
    #[serde(default)]
    pub surface_profile: Option<SessionSurfaceProfile>,
    pub shader_family: String,
    pub normal_y_policy: String,
    pub normal_y_inverted: bool,
    #[serde(default)]
    pub texture_flip_vertical: bool,
    pub alpha_mode: String,
    pub alpha_cutoff: Option<f32>,
    pub opacity: Option<f32>,
    #[serde(default)]
    pub translucency: Option<[f32; 2]>,
    #[serde(default)]
    pub translucency_surface: Option<[Option<f32>; 2]>,
    #[serde(default)]
    pub gltf_metallic_roughness: bool,
    pub double_sided: bool,
    pub roughness: Option<f32>,
    pub metalness: Option<f32>,
    pub specular: Option<f32>,
    pub emissive_color: Option<[f32; 3]>,
    pub emissive_intensity: Option<f32>,
    pub emission_animation: Option<[f32; 4]>,
    pub emission_reveal: Option<[f32; 4]>,
    pub shader_controls: Option<[f32; 32]>,
    pub height_scale: Option<f32>,
    pub texture_tint: Option<[f32; 3]>,
    pub base_tint_strength: Option<f32>,
    pub glow_surface_color: Option<[f32; 3]>,
    pub hair_anisotropy: bool,
    pub skin_detail_scale: Option<f32>,
    pub skin_detail_opacity: Option<f32>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct PreviewCoreGeometryBatch {
    pub index: u32,
    pub name: String,
    pub material: String,
    pub vertex_count: u64,
    pub vertices: FileReference,
    pub identity: Option<FileReference>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct PreviewCoreGeometry {
    pub schema_version: u64,
    pub material_graph_version: u64,
    pub material_semantics_version: u64,
    pub format: String,
    #[serde(default)]
    pub source_sha256: String,
    pub normalization_center: [f32; 3],
    pub normalization_scale: f32,
    pub batches: Vec<PreviewCoreGeometryBatch>,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct PreviewCoreMaterialLayer {
    pub owner_wrapper_item_id: String,
    pub material_wrapper_index: u32,
    pub layer_role: String,
    pub mask_channel: String,
    pub shader_family: String,
    pub shader_rule: String,
    pub evidence_grade: String,
    pub source_parameter: String,
    pub mask_parameter: String,
    pub weight: f32,
    pub detail_scale: f32,
    pub roughness_hint: f32,
    pub metalness_hint: f32,
    pub specular_hint: f32,
    pub height_scale_hint: f32,
    pub tint: [f32; 4],
    #[serde(default)]
    pub uv_transform: Option<[f32; 6]>,
    #[serde(default)]
    pub blend_flags: Option<u32>,
    #[serde(default)]
    pub blend_opacity: Option<f32>,
    /// The Ver2 blend layer's roughness and metal steps (each -1 to 1) and its
    /// angle in radians; its `blend_flags` hold `_colorBlendingFlag` bits 12 to
    /// 14 and option bit 6 (see `pac_blend_layer_surface`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub blend_surface: Option<[f32; 3]>,
    /// False when the wrapper declares no colour map for this layer: its
    /// `diffuse` is then a file Preview Core found by name beside the layer's
    /// normal map (often its height map), and the game draws no colour from it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub colour_authored: Option<bool>,
    pub diffuse_declared: bool,
    pub diffuse_archive_path: String,
    pub diffuse: Option<FileReference>,
    pub normal_declared: bool,
    pub normal_archive_path: String,
    pub normal: Option<FileReference>,
    pub material_declared: bool,
    pub material_archive_path: String,
    pub material: Option<FileReference>,
    pub height_declared: bool,
    pub height_archive_path: String,
    pub height: Option<FileReference>,
    pub mask_declared: bool,
    pub mask_archive_path: String,
    pub mask: Option<FileReference>,
    /// A Ver2 grime layer's ramp over `_detailMaskTexture` green: low byte, high
    /// byte and intensity byte (255 is 2.0), as the game's shader reads them.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub grime_blend: Option<[u32; 3]>,
    /// A Ver2 colour layer's scratch bytes for roughness and metal: where
    /// `_detailMaskTexture` red is set the game moves each by `byte * 2 / 255 - 1`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub scratch: Option<[u32; 2]>,
    /// `_scratchTintColor` of the layer: sRGB colour and strength.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub scratch_tint: Option<[f32; 4]>,
    /// `_detailMaskTexture` of the layer's wrapper: red marks scratches, green grime.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub detail_mask_declared: bool,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub detail_mask_archive_path: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub detail_mask: Option<FileReference>,
    /// A BlendHeight colour layer's blend width (`_detailScreenSpaceDisplacementScale`,
    /// at least 0.01) and the base height scale (`_screenSpaceDisplacementScale`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub blend_height: Option<[f32; 2]>,
    /// An eye's base row: `_eyeProperty0/1/2` as the game's packed words
    /// (defaults filled in), which place the iris and pupil and switch the
    /// iris roughness on.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub eye_properties: Option<[u32; 3]>,
    /// An eye's base row: `_irisBrightness` (0.5 is neutral; the colour is
    /// scaled by twice it).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub iris_brightness: Option<f32>,
}

/// The bytes of a packed `Byte4` parameter, byte 0 first.
pub fn byte4(word: u32) -> [f32; 4] {
    std::array::from_fn(|k| ((word >> (8 * k)) & 255) as f32)
}

/// SkinnedMeshEye's UVs (permutation a4b73dd211913bc3, parallax left out):
/// returns (uvP for `_baseColorTexture`, uvI for `_irisDiffuseTexture`,
/// uvPu for the pupil, normal and material maps, r). `p0` and `p1` are the
/// bytes of `_eyeProperty0` and `_eyeProperty1`.
pub fn eye_uvs(uv: [f32; 2], p0: [f32; 4], p1: [f32; 4]) -> ([f32; 2], [f32; 2], [f32; 2], f32) {
    // EyeImageScale: byte 255 leaves the mesh UV.
    let image = 1.0 - p1[3] / 510.0;
    let uvp = uv.map(|v| (2.0 * v - 1.0) * image + 0.5);
    let r = ((2.0 * uvp[0].abs() - 1.0).powi(2) + (2.0 * uvp[1].abs() - 1.0).powi(2)).sqrt();
    let pupil = p0[0] / 255.0;
    let pw = if r < 0.5 {
        let stretch =
            (2.0 * (p0[1] / 255.0 + 0.05 + (p0[2] - p0[1]).abs() / 255.0 * pupil)).clamp(0.0, 1.0);
        (2.0 * r).powf(1.0 - 2.0 * stretch)
    } else {
        1.0
    };
    // IrisSize: byte 128 leaves the UV (to 0.4%).
    let iris = 1.0 - p0[3] / 255.0;
    let uvi = uvp.map(|v| (2.0 * v - 1.0) * iris + 0.5);
    let mut uvpu = uvi;
    if p1[0] > 0.0 && p1[1] > 0.0 {
        let weight = p1[0] / 255.0;
        for k in 0..2 {
            let a = p1[k] * 2.0 / 255.0;
            let s = a.min(a + (1.0 - a) * weight);
            uvpu[k] = (uvi[k] - 0.5) * s / pw.max(1e-6) + 0.5;
        }
    }
    (uvp, uvi, uvpu, r)
}

impl PreviewCoreMaterialLayer {
    pub fn sampling_transform(&self) -> [f32; 6] {
        self.uv_transform.unwrap_or([1.0, 0.0, 0.0, 1.0, 0.0, 0.0])
    }

    /// Whether this is a grime layer the game's Ver2 rule can draw: its ramp is
    /// stated and the detail mask it reads is present.
    pub fn is_ver2_grime(&self) -> bool {
        self.layer_role == "grime"
            && self.mask_parameter == "_colorBlendingMaskTexture"
            && self.grime_blend.is_some_and(|blend| blend[2] > 0)
            && self.detail_mask.is_some()
            && self.diffuse.is_some()
    }

    /// Whether this is a colour layer whose scratches the game's Ver2 rule draws.
    pub fn is_ver2_scratch(&self) -> bool {
        self.layer_role == "detail"
            && self.mask_parameter == "_colorBlendingMaskTexture"
            && (self.scratch.is_some() || self.scratch_tint.is_some())
            && self.detail_mask.is_some()
    }

    /// Whether this row is one `_dyeingColorMaskR/G/B` colour of a legacy
    /// family, selected by its channel of `_maskTexture`.
    pub fn is_legacy_dye(&self) -> bool {
        self.layer_role == "color_seed"
            && self.mask_parameter == "_maskTexture"
            && self.mask.is_some()
            && matches!(self.mask_channel.as_str(), "r" | "g" | "b")
    }

    /// Whether this row is the Ver2 overlay step: `_overlayColorTexture` in
    /// `diffuse`, and in `blend_flags` one bit per colour layer (1 R, 2 G, 4 B)
    /// that overlays the map's luma.
    pub fn is_ver2_overlay(&self) -> bool {
        self.layer_role == "overlay"
            && self.source_parameter == "_overlayColorTexture"
            && self.diffuse.is_some()
    }

    /// Whether this row is the Ver2 blend layer (the game's "symbol"):
    /// `_detailDiffuseBlend` in `diffuse`, its dye in `tint`, its placement on the
    /// mesh UV in `uv_transform` and its opacity byte in `blend_opacity`. It is
    /// placed once: it draws where its own UV lies in 0.005 to 0.995.
    pub fn is_ver2_blend(&self) -> bool {
        self.layer_role == "overlay"
            && self.source_parameter == "_detailDiffuseBlend"
            && self.diffuse.is_some()
    }

    /// The signed roughness and metal steps of a scratch, each in -1 to 1.
    pub fn scratch_steps(&self) -> [f32; 2] {
        self.scratch.map_or([0.0; 2], |bytes| {
            bytes.map(|byte| byte as f32 * 2.0 / 255.0 - 1.0)
        })
    }

    fn resources(&self) -> [(&str, bool, &str, Option<&FileReference>); 6] {
        [
            (
                "diffuse",
                self.diffuse_declared,
                self.diffuse_archive_path.as_str(),
                self.diffuse.as_ref(),
            ),
            (
                "normal",
                self.normal_declared,
                self.normal_archive_path.as_str(),
                self.normal.as_ref(),
            ),
            (
                "material",
                self.material_declared,
                self.material_archive_path.as_str(),
                self.material.as_ref(),
            ),
            (
                "height",
                self.height_declared,
                self.height_archive_path.as_str(),
                self.height.as_ref(),
            ),
            (
                "mask",
                self.mask_declared,
                self.mask_archive_path.as_str(),
                self.mask.as_ref(),
            ),
            (
                "detail_mask",
                self.detail_mask_declared,
                self.detail_mask_archive_path.as_str(),
                self.detail_mask.as_ref(),
            ),
        ]
    }
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct PreviewCoreMaterial {
    pub lod_index: u32,
    pub material_index: u32,
    pub material_slot_index: u32,
    pub material_name: String,
    pub base_color: [f32; 3],
    pub layers: Vec<PreviewCoreMaterialLayer>,
    /// Explicit lossless authoring overrides: bit 0 base alpha, bit 1 material red.
    /// Zero preserves the original graph composition for all older packages.
    #[serde(default)]
    pub authoring_channels: u8,
}

/// The game's shader families that dye the base colour through `_maskTexture`
/// with `_dyeingColorMaskR/G/B` (the non-Ver2 Standard group).
pub const LEGACY_DYE_FAMILIES: [&str; 7] = [
    "SkinnedMeshStandard",
    "SkinnedMeshCloth",
    "SkinnedMeshFur",
    "SkinnedMeshEmissive",
    "SkinnedMeshAmplifiedGlare",
    "SkinnedMeshWing",
    "SkinnedMeshPoster",
];

/// The game's height-blended layer families (fix 14).
pub const BLEND_HEIGHT_FAMILIES: [&str; 2] =
    ["SkinnedMeshBlendHeight", "SkinnedMeshStaticBlendHeight"];

impl PreviewCoreMaterial {
    /// Whether the material is drawn by the game's BlendHeight or
    /// StaticBlendHeight shader: layers chosen by height, no dye.
    pub fn is_blend_height(&self) -> bool {
        self.layers.first().is_some_and(|base| {
            BLEND_HEIGHT_FAMILIES
                .iter()
                .any(|family| base.shader_family.eq_ignore_ascii_case(family))
        })
    }

    pub fn is_legacy_dye_family(&self) -> bool {
        self.layers.first().is_some_and(|base| {
            LEGACY_DYE_FAMILIES
                .iter()
                .any(|family| base.shader_family.eq_ignore_ascii_case(family))
        })
    }

    /// The legacy dye of this material: `_dyeingColorMaskR/G/B` as authored
    /// sRGB colour and alpha (zero where the wrapper has none) and the
    /// `_maskTexture` that selects them. None when no colour would show.
    pub fn legacy_dye(&self) -> Option<([[f32; 4]; 3], &FileReference)> {
        if !self.is_legacy_dye_family() {
            return None;
        }
        let mut seeds = [[0.0_f32; 4]; 3];
        let mut mask: Option<&FileReference> = None;
        for layer in self.layers.iter().skip(1).filter(|l| l.is_legacy_dye()) {
            let reference = layer.mask.as_ref()?;
            if mask.is_some_and(|known| !known.sha256.eq_ignore_ascii_case(&reference.sha256)) {
                return None;
            }
            mask = Some(reference);
            let channel = match layer.mask_channel.as_str() {
                "r" => 0,
                "g" => 1,
                _ => 2,
            };
            seeds[channel] = layer.tint;
        }
        let mask = mask?;
        seeds
            .iter()
            .any(|seed| seed[3] > 0.0)
            .then_some((seeds, mask))
    }
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct PreviewCoreMaterialGraph {
    pub schema_version: u64,
    pub graph_version: u64,
    pub semantics_version: u64,
    pub quality: String,
    pub resources_included: bool,
    pub source_edge_count: u64,
    pub unique_resource_count: u64,
    pub copied_resource_count: u64,
    pub unique_resource_bytes: u64,
    pub materials: Vec<PreviewCoreMaterial>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ReferencePieceManifest {
    pub index: usize,
    pub name: String,
    pub role: String,
    pub document: FileReference,
    pub textures: Vec<SessionTextureReference>,
    pub material_presentations: Vec<SessionMaterialPresentation>,
    /// The piece's own native material graph, when its source PAC has one.
    /// Composed with the same layer rule as the editable document and Browse.
    #[serde(default)]
    pub preview_core_material_graph: Option<PreviewCoreMaterialGraph>,
}

#[derive(Debug)]
pub struct LoadedReferencePiece {
    pub index: usize,
    pub name: String,
    pub visible: bool,
    pub snapshot: cdmw_mesh::DrawSnapshot,
    pub part_count: u32,
    pub textures: Vec<CdmwTextureResource>,
    pub layers: Vec<cdmw_render_wgpu::MaterialLayerSet>,
    pub material_presentations: Vec<SessionMaterialPresentation>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct SessionManifest {
    pub schema: String,
    pub protocol: String,
    pub session_id: String,
    pub process_generation: u64,
    pub base_revision: u64,
    pub shadow_revision: u64,
    pub renderer: String,
    pub edit_backend: String,
    pub document: FileReference,
    pub channels: FileReference,
    #[serde(default)]
    pub preview_core_geometry: Option<PreviewCoreGeometry>,
    #[serde(default)]
    pub material_contract: Value,
    #[serde(default)]
    pub preview_core_material_graph: Option<PreviewCoreMaterialGraph>,
    #[serde(default)]
    pub textures: Vec<SessionTextureReference>,
    #[serde(default)]
    pub effect_textures: Vec<EffectTextureReference>,
    #[serde(default)]
    pub effects_overlay_file: Option<FileReference>,
    #[serde(default)]
    pub material_presentations: Vec<SessionMaterialPresentation>,
    #[serde(default)]
    pub replacement_material_states: Vec<FileReference>,
    #[serde(default)]
    pub texture_status: Value,
    #[serde(default)]
    pub source: Value,
    #[serde(default)]
    pub output_policy: Value,
    #[serde(default)]
    pub theme: Value,
    #[serde(default)]
    pub state: Value,
    #[serde(default)]
    pub interaction_profile: String,
    #[serde(default)]
    pub reference_pieces: Vec<ReferencePieceManifest>,
    #[serde(default)]
    pub item_set_files: Vec<String>,
    /// A preview package's parts: each batch's `editor_identity` names the file a part
    /// comes from and its index there (P5: a follower maps an edit's parts by them).
    #[serde(default)]
    pub batches: Vec<Value>,
}

#[derive(Debug, Clone)]
enum Incoming {
    Message(Value),
    LocalError(String),
}

#[derive(Debug, Clone)]
enum Outbound {
    Message(Value),
    VertexTransaction {
        request_id: u64,
        base_revision: u64,
        label: String,
        candidate: Candidate,
    },
    HairTransaction {
        request_id: u64,
        base_revision: u64,
        label: String,
        candidate: Candidate,
    },
    Transaction {
        request_id: u64,
        base_revision: u64,
        lod_index: usize,
        label: String,
        document: MeshDocument,
        mesh: Box<WorkingMesh>,
    },
}

#[derive(Debug, Clone)]
pub enum HostEvent {
    Hello,
    Ready,
    Theme(Value),
    RendererRetry,
    Focus,
    HairStartEmpty,
    /// Browse Archives is shown around this edit (P15 step 5a): only the view is
    /// drawn and clicks orbit; false gives the editor back (`browse_presentation`).
    BrowsePresentation(bool),
    /// Run one of the editor's own commands by its shortcut id (CDMW's palette).
    RunCommand(String),
    /// Show an edited texture in place of the one first loaded with this source
    /// hash (step 8); ``path`` is a DDS inside the session folder.
    TextureUpdate {
        source_sha256: String,
        path: PathBuf,
        revision: u64,
    },
    /// Select these whole parts, as a click on their rows in the Parts list does
    /// (CDMW's automated test runs use it to edit two files of a set).
    SelectParts(Vec<u32>),
    /// Light this whole part up in the 3D view, as pointing at its row in the Parts
    /// list does; `None` ends it. CDMW's Textures panel sends it while the pointer is
    /// over a part's row or one of its textures. The selection is not touched.
    HighlightPart(Option<u32>),
    /// Set the 3D view's camera by numbers (`set_camera`, `HOST_CAMERA_CAPABILITY`): each
    /// value that is given replaces the camera's own; none given only reports it. The
    /// helper answers with a `camera` event either way.
    SetCamera {
        yaw: Option<f32>,
        pitch: Option<f32>,
        distance: Option<f32>,
        target: Option<[f32; 3]>,
        frame: bool,
    },
    /// Change how the editor shows and selects (`set_view_state`,
    /// `HOST_VIEW_STATE_CAPABILITY`): nothing in the document changes. The helper answers
    /// with a `view_state` event either way.
    SetViewState(ViewStateChange),
    /// Use one of the editor's own controls by name (`editor_control`,
    /// `HOST_EDITOR_CONTROLS_CAPABILITY`), as its button or checkbox does. Only the
    /// controls of [`HOST_EDITOR_CONTROLS`] are taken; the helper answers every one with
    /// an `editor_control` event carrying the same `token`.
    EditorControl {
        control: &'static str,
        token: u64,
        arguments: Value,
    },
    /// Send one of the CDMW commands a panel button sends, as that button does
    /// (`cdmw_command`). Only the commands of `host_cdmw_command` are taken:
    /// CDMW's automated test runs drive Import Replacement and Export Mesh File.
    CdmwCommand {
        command: &'static str,
        label: &'static str,
        arguments: Value,
    },
    VertexInspection {
        request_id: u64,
        ok: bool,
        payload: Value,
        error: String,
    },
    Result {
        event: String,
        request_id: u64,
        base_revision: u64,
        ok: bool,
        payload: Value,
        error: String,
    },
    StateSnapshot(Value),
    /// The history after a texture edit made in CDMW's texture tools (B item 4).
    HistoryUpdate(Value),
    /// The morph data of an editor that opened before its query answered (P4 V3).
    MorphState(Value),
    /// Which tool groups are still preparing (P4 V4).
    ToolGroups(Value),
    /// Why the draft's last autosave failed, or "" once a save succeeds again.
    SaveStatus(String),
    /// CDMW's Blender Bridge state for this session (counts and labels only).
    BlenderBridge(Value),
    /// Morph & Refit's Batch Queue progress, run by CDMW (statuses and paths only).
    RefitBatch(Value),
    /// The session for an editor that was showing Browse's model (P4 V4): its
    /// manifest and the `open_session` line itself.
    OpenSession(PathBuf, Value),
    /// A line a view-only editor does not act on.
    Ignored,
    Cancel(String),
    Fatal(String),
}

/// Hello capability: the helper takes `set_camera` (`HostEvent::SetCamera`) and answers it
/// with a `camera` event.
pub const HOST_CAMERA_CAPABILITY: &str = "host_camera_v1";

/// Hello capability: the helper takes `set_view_state` (`HostEvent::SetViewState`) and
/// answers it with a `view_state` event.
pub const HOST_VIEW_STATE_CAPABILITY: &str = "host_view_state_v1";

/// Hello capability: `set_view_state` also takes the lighting preset and the Studio
/// look (Wetness, Exposure, Light rotation), and `view_state` reports them.
pub const HOST_VIEW_LOOK_CAPABILITY: &str = "host_view_look_v1";

/// Hello capability: the helper takes `editor_control` (`HostEvent::EditorControl`) for
/// the controls its hello lists under `editor_controls`, and answers each with an
/// `editor_control` event. It also means `cdmw_command` takes `hair_import_custom`.
pub const HOST_EDITOR_CONTROLS_CAPABILITY: &str = "host_editor_controls_v1";

/// The editor's own controls CDMW may use by name, each with its own actions in
/// `arguments.action`. Hair is Hair Tools' panel (its local edits, motion preview and
/// display); islands is the Mesh islands list's view and selection; document is the
/// History list's cursor and the Reference pieces' View boxes; overlays is the view's
/// diagnostic overlays, rig helpers and material inspection aids; capture draws the 3D
/// view to a PNG in the session folder; tattoo is the Tattoos panel. The helper checks each action as its button
/// checks it.
pub const HOST_EDITOR_CONTROLS: [&str; 7] = [
    "hair", "islands", "document", "overlays", "capture", "sculpt", "tattoo",
];

/// The name of a control CDMW may send in `editor_control`, as the helper knows it.
pub fn host_editor_control(name: &str) -> Option<&'static str> {
    HOST_EDITOR_CONTROLS
        .iter()
        .copied()
        .find(|control| *control == name)
}

/// The overlay colours `set_view_state` takes under `colours`, by the names the
/// `view_state` event reports them with.
pub const VIEW_STATE_COLOURS: [&str; 5] = ["wire", "vertex", "selection", "live_selection", "grid"];

/// What one `set_view_state` changes. A field that is `None` (or empty) stays as it is;
/// `reset` runs before the rest, as the Reset button would before the user changes more.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct ViewStateChange {
    /// `overlay` (the four overlay colours), `colours` (background and screen grid) or
    /// `look` (Wetness, Exposure and Light rotation back to their defaults).
    pub reset: Option<&'static str>,
    /// `click`, `brush`, `rectangle` or `lasso`.
    pub selection_shape: Option<&'static str>,
    /// `replace`, `add`, `subtract` or `toggle`.
    pub selection_operation: Option<&'static str>,
    /// X-ray selection: also select what is behind the front surface.
    pub selection_xray: Option<bool>,
    /// Pixels, 4 to 240; also the Grab panel's radius.
    pub brush_radius: Option<f32>,
    /// -1 to 1; only Inflate takes a negative strength.
    pub brush_strength: Option<f32>,
    /// `smooth`, `linear` or `constant`.
    pub brush_falloff: Option<&'static str>,
    /// Overlay colours from [`VIEW_STATE_COLOURS`], each `#RRGGBB`.
    pub colours: Vec<(&'static str, [u8; 3])>,
    /// Pixels, 0.5 to 6.
    pub wire_width: Option<f32>,
    /// Pixels, 0.5 to 10.
    pub vertex_size: Option<f32>,
    /// Parts to show and to hide in the 3D view, by number.
    pub show_parts: Vec<u32>,
    pub hide_parts: Vec<u32>,
    /// A lighting preset id from the View panel's menu (`LightingPreset::MENU`).
    pub lighting_preset: Option<&'static str>,
    /// The Studio look: Wetness 0 to 1, Exposure 0.5 to 2, Light rotation in degrees,
    /// -180 to 180, Environment preset id, World Opacity 0 to 1, Blur 0 to 1, and optional
    /// custom Radiance .hdr file path. The view uses them under the Studio (fixed lights) preset.
    pub environment: Option<&'static str>,
    pub wetness: Option<f32>,
    pub exposure: Option<f32>,
    pub light_rotation: Option<f32>,
    pub world_opacity: Option<f32>,
    pub world_blur: Option<f32>,
    pub custom_hdri_path: Option<String>,
}

/// Hello capability: the helper takes `highlight_part` (`HostEvent::HighlightPart`).
pub const HOST_HIGHLIGHT_PART_CAPABILITY: &str = "host_highlight_part_v1";

/// Hello capability: the helper draws the Blender Bridge panel and takes
/// `blender_bridge` (`HostEvent::BlenderBridge`).
pub const HOST_BLENDER_BRIDGE_CAPABILITY: &str = "host_blender_bridge_v1";

/// Hello capability: the helper draws Morph & Refit's Batch Queue drawer and takes
/// `refit_batch` (`HostEvent::RefitBatch`).
pub const HOST_REFIT_BATCH_CAPABILITY: &str = "host_refit_batch_v1";
/// Hello capability: the Rig page's explicit-row weight edits and pose / clip preview
/// commands (`rig_set_weight`, `rig_paint_stroke`, `rig_pose_*`, `rig_clip_*`, ...).
pub const HOST_RIG_TOOLS_CAPABILITY: &str = "host_rig_tools_v1";

/// Hello capability: the helper takes `cdmw_command` (`HostEvent::CdmwCommand`).
pub const HOST_CDMW_COMMAND_CAPABILITY: &str = "host_cdmw_command_v1";

/// Hello capability: `cdmw_command` also takes the editing commands of
/// [`host_cdmw_edit_command`] (CDMW's AI connections edit by numbers through them).
pub const HOST_EDIT_COMMANDS_CAPABILITY: &str = "host_edit_commands_v1";

/// The commands `cdmw_command` may send, with the label their own button gives them:
/// Import Replacement's two steps (choose a model, then apply its mapping), its Cancel
/// Import, and Export Mesh File, then the editing commands. Each still goes through
/// `submit_cdmw_command`, so it is one request, one History entry and one reply, as the
/// button's own; CDMW's authoring session checks it as it checks the button's.
pub fn host_cdmw_command(name: &str) -> Option<(&'static str, &'static str)> {
    match name {
        "replacement_choose" => Some(("replacement_choose", "Import replacement")),
        "replacement_apply" => Some(("replacement_apply", "Apply replacement")),
        "replacement_cancel" => Some(("replacement_cancel", "Cancel replacement import")),
        "export_mesh" => Some(("export_mesh", "Export mesh")),
        _ => host_cdmw_edit_command(name),
    }
}

/// The editing commands CDMW may send by name (`HOST_EDIT_COMMANDS_CAPABILITY`). A
/// selection comes with `select` itself; `topology` and `mesh_action` always act on the
/// editor's own selection, which the helper puts in as its buttons do.
pub fn host_cdmw_edit_command(name: &str) -> Option<(&'static str, &'static str)> {
    match name {
        "select" => Some(("select", "Select")),
        "topology" => Some(("topology", "Topology")),
        "mesh_action" => Some(("mesh_action", "Mesh action")),
        "configure_output_policy" => Some(("configure_output_policy", "Configure output")),
        _ => host_cdmw_panel_command(name),
    }
}

/// Hello capability: `cdmw_command` also takes the panel commands of
/// [`host_cdmw_panel_command`]: weights, morphs, refit, cloth, layers, hair and Import
/// Replacement's mapping options, by the names their panels send.
pub const HOST_PANEL_COMMANDS_CAPABILITY: &str = "host_panel_commands_v1";

/// The Rig, Morph & Refit, Cloth, Layers, Hair and Import Replacement panels' commands
/// CDMW may send by name. Commands that write files (exports) are not among them.
pub fn host_cdmw_panel_command(name: &str) -> Option<(&'static str, &'static str)> {
    match name {
        "cloth_collision_input" => Some(("cloth_collision_input", "Cloth")),
        "cloth_paint_set" => Some(("cloth_paint_set", "Cloth")),
        "cloth_pin_set" => Some(("cloth_pin_set", "Cloth")),
        "hair_color" => Some(("hair_color", "Hair")),
        "hair_texture" => Some(("hair_texture", "Hair")),
        "layer_activate" => Some(("layer_activate", "Layer")),
        "layer_copy" => Some(("layer_copy", "Layer")),
        "layer_delete" => Some(("layer_delete", "Layer")),
        "layer_move" => Some(("layer_move", "Layer")),
        "layer_paste" => Some(("layer_paste", "Layer")),
        "layer_rename" => Some(("layer_rename", "Layer")),
        "layer_visibility" => Some(("layer_visibility", "Layer")),
        "morph_activate" => Some(("morph_activate", "Morph")),
        "morph_apply_preset" => Some(("morph_apply_preset", "Morph")),
        "morph_apply_setup" => Some(("morph_apply_setup", "Morph")),
        "morph_bake" => Some(("morph_bake", "Morph")),
        "morph_begin_correction" => Some(("morph_begin_correction", "Morph")),
        "morph_cancel_baseline" => Some(("morph_cancel_baseline", "Morph")),
        "morph_cancel_correction" => Some(("morph_cancel_correction", "Morph")),
        "morph_capture_authored" => Some(("morph_capture_authored", "Morph")),
        "morph_capture_baseline" => Some(("morph_capture_baseline", "Morph")),
        "morph_clear_driver_region" => Some(("morph_clear_driver_region", "Morph")),
        "morph_clear_influence" => Some(("morph_clear_influence", "Morph")),
        "morph_create" => Some(("morph_create", "Morph")),
        "morph_delete_definition" => Some(("morph_delete_definition", "Morph")),
        "morph_delete_preset" => Some(("morph_delete_preset", "Morph")),
        "morph_delete_profile" => Some(("morph_delete_profile", "Morph")),
        "morph_generate_body_controls" => Some(("morph_generate_body_controls", "Morph")),
        "morph_import_preset" => Some(("morph_import_preset", "Morph")),
        "morph_import_recipe" => Some(("morph_import_recipe", "Morph")),
        "morph_reset" => Some(("morph_reset", "Morph")),
        "morph_reset_correction" => Some(("morph_reset_correction", "Morph")),
        "morph_reset_macros" => Some(("morph_reset_macros", "Morph")),
        "morph_save_correction" => Some(("morph_save_correction", "Morph")),
        "morph_save_preset" => Some(("morph_save_preset", "Morph")),
        "morph_save_profile" => Some(("morph_save_profile", "Morph")),
        "morph_save_setup" => Some(("morph_save_setup", "Morph")),
        "morph_set_corrections_enabled" => Some(("morph_set_corrections_enabled", "Morph")),
        "morph_set_driver_region" => Some(("morph_set_driver_region", "Morph")),
        "morph_set_influence" => Some(("morph_set_influence", "Morph")),
        "morph_set_macro" => Some(("morph_set_macro", "Morph")),
        "morph_set_side_value" => Some(("morph_set_side_value", "Morph")),
        "morph_set_symmetry" => Some(("morph_set_symmetry", "Morph")),
        "morph_set_value" => Some(("morph_set_value", "Morph")),
        "refit_batch" => Some(("refit_batch", "Refit")),
        "refit_bind" => Some(("refit_bind", "Refit")),
        "refit_body_hiding" => Some(("refit_body_hiding", "Refit")),
        "refit_choose_archive" => Some(("refit_choose_archive", "Refit")),
        "refit_clear" => Some(("refit_clear", "Refit")),
        "refit_configure" => Some(("refit_configure", "Refit")),
        "refit_diagnostics" => Some(("refit_diagnostics", "Refit")),
        "refit_fit_to_body" => Some(("refit_fit_to_body", "Refit")),
        "refit_island_configure" => Some(("refit_island_configure", "Refit")),
        "refit_jiggle_transfer" => Some(("refit_jiggle_transfer", "Refit")),
        "refit_load_mesh" => Some(("refit_load_mesh", "Refit")),
        "refit_port_outfit" => Some(("refit_port_outfit", "Refit")),
        "refit_restore_shape_apply" => Some(("refit_restore_shape_apply", "Refit")),
        "refit_restore_shape_cancel" => Some(("refit_restore_shape_cancel", "Refit")),
        "refit_restore_shape_preview" => Some(("refit_restore_shape_preview", "Refit")),
        "refit_set_driver" => Some(("refit_set_driver", "Refit")),
        "refit_use_loaded_body" => Some(("refit_use_loaded_body", "Refit")),
        "replacement_clear_existing_material" => Some(("replacement_clear_existing_material", "Replacement")),
        "replacement_cloth" => Some(("replacement_cloth", "Replacement")),
        "replacement_collision_volumes" => Some(("replacement_collision_volumes", "Replacement")),
        "replacement_combine" => Some(("replacement_combine", "Replacement")),
        "replacement_compare" => Some(("replacement_compare", "Replacement")),
        "replacement_emission" => Some(("replacement_emission", "Replacement")),
        "replacement_fit" => Some(("replacement_fit", "Replacement")),
        "replacement_guides" => Some(("replacement_guides", "Replacement")),
        "replacement_include" => Some(("replacement_include", "Replacement")),
        "replacement_islands" => Some(("replacement_islands", "Replacement")),
        "replacement_jiggle" => Some(("replacement_jiggle", "Replacement")),
        "replacement_material_colours" => Some(("replacement_material_colours", "Replacement")),
        "replacement_physics_profile" => Some(("replacement_physics_profile", "Replacement")),
        "replacement_pick_existing_material" => Some(("replacement_pick_existing_material", "Replacement")),
        "replacement_reset" => Some(("replacement_reset", "Replacement")),
        "replacement_shader_controls" => Some(("replacement_shader_controls", "Replacement")),
        "replacement_translucency" => Some(("replacement_translucency", "Replacement")),
        "replacement_weapon_collisions" => Some(("replacement_weapon_collisions", "Replacement")),
        "rig_adjust_weight" => Some(("rig_adjust_weight", "Weights")),
        "rig_clip_clear" => Some(("rig_clip_clear", "Pose")),
        "rig_clip_load" => Some(("rig_clip_load", "Pose")),
        "rig_clip_playback" => Some(("rig_clip_playback", "Pose")),
        "rig_clip_scrub" => Some(("rig_clip_scrub", "Pose")),
        "rig_clip_step" => Some(("rig_clip_step", "Pose")),
        "rig_mirror_weights" => Some(("rig_mirror_weights", "Weights")),
        "rig_normalize_weights" => Some(("rig_normalize_weights", "Weights")),
        "rig_paint_stroke" => Some(("rig_paint_stroke", "Weights")),
        "rig_pose_apply_preset" => Some(("rig_pose_apply_preset", "Pose")),
        "rig_pose_preview" => Some(("rig_pose_preview", "Pose")),
        "rig_pose_reset" => Some(("rig_pose_reset", "Pose")),
        "rig_pose_set_rotation" => Some(("rig_pose_set_rotation", "Pose")),
        "rig_prune_weights" => Some(("rig_prune_weights", "Weights")),
        "rig_select_bone" => Some(("rig_select_bone", "Weights")),
        "rig_set_weight" => Some(("rig_set_weight", "Weights")),
        "rig_smooth_weights" => Some(("rig_smooth_weights", "Weights")),
        "rig_transfer_reference_weights" => Some(("rig_transfer_reference_weights", "Weights")),
        "rig_transfer_weights" => Some(("rig_transfer_weights", "Weights")),
        _ => host_cdmw_output_command(name),
    }
}

/// The lighting presets `set_view_state` takes: the View panel's menu.
const VIEW_STATE_LIGHTING_PRESETS: [&str; 4] = [
    cdmw_render_wgpu::LightingPreset::MENU[0].id(),
    cdmw_render_wgpu::LightingPreset::MENU[1].id(),
    cdmw_render_wgpu::LightingPreset::MENU[2].id(),
    cdmw_render_wgpu::LightingPreset::MENU[3].id(),
];

const VIEW_STATE_ENVIRONMENTS: [&str; 7] = [
    cdmw_render_wgpu::EnvironmentPreset::ALL[0].id(),
    cdmw_render_wgpu::EnvironmentPreset::ALL[1].id(),
    cdmw_render_wgpu::EnvironmentPreset::ALL[2].id(),
    cdmw_render_wgpu::EnvironmentPreset::ALL[3].id(),
    cdmw_render_wgpu::EnvironmentPreset::ALL[4].id(),
    cdmw_render_wgpu::EnvironmentPreset::ALL[5].id(),
    cdmw_render_wgpu::EnvironmentPreset::ALL[6].id(),
];

/// `set_view_state`: each key is optional; a name outside its list, a number outside its
/// range or a colour that is not `#RRGGBB` refuses the whole message.
fn decode_set_view_state(value: &Value) -> Result<ViewStateChange, SessionError> {
    let bad = |what: String| SessionError::Protocol(format!("set_view_state needs {what}"));
    let given = |key: &str| value.get(key).filter(|item| !item.is_null());
    let name = |key: &str, names: &[&'static str]| -> Result<Option<&'static str>, SessionError> {
        match given(key) {
            None => Ok(None),
            Some(item) => item
                .as_str()
                .and_then(|text| names.iter().copied().find(|name| *name == text))
                .map(Some)
                .ok_or_else(|| bad(format!("{key} to be one of {}", names.join(", ")))),
        }
    };
    let number = |key: &str, low: f32, high: f32| -> Result<Option<f32>, SessionError> {
        match given(key) {
            None => Ok(None),
            Some(item) => item
                .as_f64()
                .map(|number| number as f32)
                .filter(|number| number.is_finite() && (low..=high).contains(number))
                .map(Some)
                .ok_or_else(|| bad(format!("{key} from {low} to {high}"))),
        }
    };
    let parts = |key: &str| -> Result<Vec<u32>, SessionError> {
        match given(key) {
            None => Ok(Vec::new()),
            Some(Value::Array(items)) => items
                .iter()
                .map(|item| {
                    item.as_u64()
                        .and_then(|index| u32::try_from(index).ok())
                        .ok_or_else(|| bad(format!("{key} to be part numbers")))
                })
                .collect(),
            Some(_) => Err(bad(format!("{key} to be part numbers"))),
        }
    };
    let mut colours = Vec::new();
    match given("colours") {
        None => {}
        Some(Value::Object(map)) => {
            for (key, item) in map {
                let name = VIEW_STATE_COLOURS
                    .iter()
                    .copied()
                    .find(|name| name == key)
                    .ok_or_else(|| {
                        bad(format!("colours named {}", VIEW_STATE_COLOURS.join(", ")))
                    })?;
                let colour = item
                    .as_str()
                    .and_then(crate::view_modes::parse_hex_colour)
                    .ok_or_else(|| bad(format!("colours.{key} as #RRGGBB")))?;
                colours.push((name, colour));
            }
        }
        Some(_) => return Err(bad("colours as an object".to_owned())),
    }
    let selection_xray = match given("selection_xray") {
        None => None,
        Some(item) => Some(
            item.as_bool()
                .ok_or_else(|| bad("selection_xray as true or false".to_owned()))?,
        ),
    };
    let custom_hdri_path = match given("custom_hdri_path") {
        None => None,
        Some(item) => Some(
            item.as_str()
                .map(|text| text.trim().to_owned())
                .ok_or_else(|| bad("custom_hdri_path as a string".to_owned()))?,
        ),
    };
    let change = ViewStateChange {
        reset: name("reset", &["overlay", "colours", "look"])?,
        selection_shape: name("selection_shape", &["click", "brush", "rectangle", "lasso"])?,
        selection_operation: name(
            "selection_operation",
            &["replace", "add", "subtract", "toggle"],
        )?,
        selection_xray,
        brush_radius: number("brush_radius", 4.0, 240.0)?,
        brush_strength: number("brush_strength", -1.0, 1.0)?,
        brush_falloff: name("brush_falloff", &["smooth", "linear", "constant"])?,
        colours,
        wire_width: number("wire_width", 0.5, 6.0)?,
        vertex_size: number("vertex_size", 0.5, 10.0)?,
        show_parts: parts("show_parts")?,
        hide_parts: parts("hide_parts")?,
        lighting_preset: name("lighting_preset", &VIEW_STATE_LIGHTING_PRESETS)?,
        environment: name("environment", &VIEW_STATE_ENVIRONMENTS)?,
        wetness: number("wetness", 0.0, 1.0)?,
        exposure: number("exposure", 0.5, 2.0)?,
        light_rotation: number("light_rotation", -180.0, 180.0)?,
        world_opacity: number("world_opacity", 0.0, 1.0)?,
        world_blur: number("world_blur", 0.0, 1.0)?,
        custom_hdri_path,
    };
    if change
        .show_parts
        .iter()
        .any(|part| change.hide_parts.contains(part))
    {
        return Err(bad(
            "a part to be in show_parts or hide_parts, not both".to_owned()
        ));
    }
    Ok(change)
}

/// `set_camera`: angles in radians, a distance above zero and a target of three finite
/// numbers, each optional; `frame` frames the whole model first.
fn decode_set_camera(value: &Value) -> Result<HostEvent, SessionError> {
    let bad = |what: &str| SessionError::Protocol(format!("set_camera needs {what}"));
    let number = |key: &str| -> Result<Option<f32>, SessionError> {
        match value.get(key) {
            None | Some(Value::Null) => Ok(None),
            Some(item) => item
                .as_f64()
                .map(|number| number as f32)
                .filter(|number| number.is_finite())
                .map(Some)
                .ok_or_else(|| bad(&format!("a finite number for {key}"))),
        }
    };
    let distance = number("distance")?;
    if distance.is_some_and(|distance| distance <= 0.0) {
        return Err(bad("a distance above zero"));
    }
    let target = match value.get("target") {
        None | Some(Value::Null) => None,
        Some(Value::Array(items)) if items.len() == 3 => {
            let mut point = [0.0_f32; 3];
            for (slot, item) in point.iter_mut().zip(items) {
                *slot = item
                    .as_f64()
                    .map(|number| number as f32)
                    .filter(|number| number.is_finite())
                    .ok_or_else(|| bad("a target of three finite numbers"))?;
            }
            Some(point)
        }
        Some(_) => return Err(bad("a target of three finite numbers")),
    };
    Ok(HostEvent::SetCamera {
        yaw: number("yaw")?,
        pitch: number("pitch")?,
        distance,
        target,
        frame: value.get("frame").and_then(Value::as_bool).unwrap_or(false),
    })
}

/// Hello capability: `cdmw_command` also takes the commands of
/// [`host_cdmw_output_command`]: the vertex inspector's edit, Hair setup, and the buttons
/// that write or read files, with the paths CDMW checked first.
pub const HOST_OUTPUT_COMMANDS_CAPABILITY: &str = "host_output_commands_v1";

/// The reason a cancel gives when the editor closes because of a protocol
/// failure; CDMW shows the text after the prefix.
#[must_use]
pub fn protocol_failure_reason(message: &str) -> String {
    format!(
        "protocol failure: {}",
        message.split_whitespace().collect::<Vec<_>>().join(" ")
    )
}

/// The commands the editor's own buttons send after their file dialog, or the vertex
/// inspector's Apply and Hair's setup, with the label those buttons give them. CDMW sends
/// the path the dialog would have returned; its authoring session checks it as for the
/// button.
pub fn host_cdmw_output_command(name: &str) -> Option<(&'static str, &'static str)> {
    match name {
        "vertex_edit" => Some(("vertex_edit", "Edit Vertex Parameters")),
        "hair_begin" => Some(("hair_begin", "Change hair references")),
        "hair_texture_export" => Some(("hair_texture_export", "Hair texture")),
        // Hair Tools' Import custom hair mesh…, with the file its chooser would give
        // (HOST_EDITOR_CONTROLS_CAPABILITY).
        "hair_import_custom" => Some(("hair_import_custom", "Import custom hair mesh")),
        "export_free_edit" => Some(("export_free_edit", "Export Free Edit OBJ")),
        "import_editable_package" => Some(("import_editable_package", "Import editable package")),
        "morph_export_recipe" => Some(("morph_export_recipe", "Save fitting setup")),
        "morph_export_preset" => Some(("morph_export_preset", "Export morph preset")),
        "replacement_export_rig" => Some(("replacement_export_rig", "Export rig GLB")),
        // The Blender Bridge panel's buttons (HOST_BLENDER_BRIDGE_CAPABILITY). Install /
        // Update Bridge in Blender changes the user's Blender profile and stays a click.
        "blender_bridge_edit" => Some(("blender_bridge_edit", "Edit in Blender")),
        "blender_bridge_review" => Some(("blender_bridge_review", "Review Blender return")),
        "blender_bridge_apply" => Some(("blender_bridge_apply", "Apply Blender Edit")),
        "blender_bridge_discard" => Some(("blender_bridge_discard", "Discard Blender return")),
        "blender_bridge_update_blender" => {
            Some(("blender_bridge_update_blender", "Update Blender"))
        }
        "blender_bridge_fast_apply" => Some(("blender_bridge_fast_apply", "Fast Apply")),
        _ => None,
    }
}

#[derive(Debug, Clone, Copy)]
pub struct PreparedRevision {
    previous_revision: u64,
    accepted_revision: u64,
    request_id: u64,
    state_snapshot: bool,
}

#[derive(Debug)]
pub struct PreparedHostResult {
    revision: PreparedRevision,
    state: Option<Value>,
    document: Option<MeshDocument>,
}

impl PreparedHostResult {
    #[must_use]
    pub fn into_parts(self) -> (PreparedRevision, Option<Value>, Option<MeshDocument>) {
        (self.revision, self.state, self.document)
    }
}

#[derive(Debug)]
pub struct LoadedCdmwSessionPackage {
    root: PathBuf,
    manifest: SessionManifest,
    document: MeshDocument,
    source_lod_index: usize,
    textures: Vec<CdmwTextureResource>,
    reference_pieces: Vec<LoadedReferencePiece>,
    layers: Vec<cdmw_render_wgpu::MaterialLayerSet>,
    effect_textures: Vec<CdmwEffectTextureResource>,
    material_composition_metrics:
        crate::preview_core_material::PreviewCoreMaterialCompositionMetrics,
}

impl LoadedCdmwSessionPackage {
    pub fn load(manifest_path: &Path) -> Result<Self, SessionError> {
        Self::load_with_resident_textures(manifest_path, &HashMap::new())
    }

    pub fn load_with_resident_textures(
        manifest_path: &Path,
        resident_textures: &HashMap<String, Arc<[u8]>>,
    ) -> Result<Self, SessionError> {
        Self::load_for(
            manifest_path,
            PACKAGE_SCHEMA,
            PROTOCOL,
            EDIT_BACKEND,
            &|| false,
            resident_textures,
        )
    }

    pub fn load_preview(manifest_path: &Path) -> Result<Self, SessionError> {
        Self::load_preview_cancellable(manifest_path, &|| false)
    }

    pub fn load_preview_cancellable(
        manifest_path: &Path,
        cancelled: &dyn Fn() -> bool,
    ) -> Result<Self, SessionError> {
        Self::load_for(
            manifest_path,
            PREVIEW_PACKAGE_SCHEMA,
            PREVIEW_PROTOCOL,
            PREVIEW_BACKEND,
            cancelled,
            &HashMap::new(),
        )
    }

    fn load_for(
        manifest_path: &Path,
        expected_schema: &str,
        expected_protocol: &str,
        expected_backend: &str,
        cancelled: &dyn Fn() -> bool,
        resident_textures: &HashMap<String, Arc<[u8]>>,
    ) -> Result<Self, SessionError> {
        let manifest_path = fs::canonicalize(manifest_path)?;
        if manifest_path.file_name().and_then(|name| name.to_str()) != Some("manifest.json") {
            return Err(SessionError::InvalidManifest(
                "the manifest must be named manifest.json".to_owned(),
            ));
        }
        let root = manifest_path
            .parent()
            .ok_or_else(|| SessionError::InvalidManifest("manifest has no parent".to_owned()))?
            .to_path_buf();
        let manifest_bytes = read_limited(&manifest_path, MAX_MANIFEST_BYTES)?;
        let mut manifest: SessionManifest = serde_json::from_slice(&manifest_bytes)?;
        validate_manifest_for(
            &manifest,
            expected_schema,
            expected_protocol,
            expected_backend,
        )?;
        if expected_schema == PACKAGE_SCHEMA {
            translation_transfer::validate_manifest_theme(&manifest.theme)?;
        }
        check_preview_cancelled(cancelled)?;
        // Channels are integrity-checked authoring provenance. The renderer
        // consumes geometry from the document, so validate the JSON stream
        // without allocating a second full serde Value tree during startup.
        let _: IgnoredAny =
            serde_json::from_slice(&read_channels_reference(&root, &manifest.channels)?)?;
        let document: MeshDocument = if expected_schema == PREVIEW_PACKAGE_SCHEMA {
            let document_bytes = read_json_reference(&root, &manifest.document)?;
            if let Some(geometry) = &manifest.preview_core_geometry {
                let _: IgnoredAny = serde_json::from_slice(&document_bytes)?;
                decode_preview_core_document(&root, geometry)?
            } else {
                serde_json::from_slice(&document_bytes)?
            }
        } else {
            read_document_reference(&root, &manifest.document)?
        };
        check_preview_cancelled(cancelled)?;
        if expected_schema == PREVIEW_PACKAGE_SCHEMA {
            validate_document(&document)?;
        }
        validate_document_material_graph(&manifest, &document)?;
        reject_unexpected_initial_files(&root, &manifest, &document)?;
        validate_material_presentations(&manifest, &document)?;
        check_preview_cancelled(cancelled)?;
        // One immutable snapshot per exact file reference for this package load.
        // Different lengths, digests or types never reuse the same verification.
        let mut texture_sources =
            prefetch_texture_sources(&root, &manifest, cancelled, resident_textures, true)?;
        let mut source_bytes: u64 = texture_sources
            .values()
            .fold(0_u64, |acc, bytes| acc.saturating_add(bytes.len() as u64));
        let mut read_texture = |reference: &FileReference| -> Result<Arc<[u8]>, SessionError> {
            let key = serde_json::to_vec(reference)?;
            if let Some(bytes) = texture_sources.get(&key) {
                return Ok(Arc::clone(bytes));
            }
            let bytes = read_binary_reference_with_resident(&root, reference, resident_textures)?;
            source_bytes = source_bytes.saturating_add(bytes.len() as u64);
            if source_bytes > MAX_TEXTURE_TOTAL_BYTES {
                return Err(SessionError::InvalidPayload(
                    "verified texture sources exceed the 512 MiB limit".into(),
                ));
            }
            texture_sources.insert(key, Arc::clone(&bytes));
            Ok(bytes)
        };
        let mut textures = read_texture_resources_with(&manifest, &document, &mut read_texture)?;
        let mut reference_pieces = Vec::with_capacity(manifest.reference_pieces.len());
        if !manifest.reference_pieces.is_empty() {
            let mut piece_manifest = manifest.clone();
            piece_manifest.reference_pieces.clear();
            piece_manifest.preview_core_geometry = None;
            for piece in &manifest.reference_pieces {
                check_preview_cancelled(cancelled)?;
                let bytes = read_mesh_document_binary_reference(&root, &piece.document, true)?;
                let reference_document =
                    mesh_document_binary::decode(&bytes, piece.document.count)?;
                let mesh = WorkingMesh::from_document_lod(&reference_document, 0)
                    .map_err(|error| SessionError::InvalidPayload(error.to_string()))?;
                piece_manifest.textures = piece.textures.clone();
                piece_manifest.material_presentations = piece.material_presentations.clone();
                piece_manifest.preview_core_material_graph =
                    piece.preview_core_material_graph.clone();
                validate_material_presentations(&piece_manifest, &reference_document)?;
                validate_document_material_graph(&piece_manifest, &reference_document)?;
                let mut textures = read_texture_resources_with(
                    &piece_manifest,
                    &reference_document,
                    &mut read_texture,
                )?;
                let layers = if let Some(graph) = piece.preview_core_material_graph.as_ref() {
                    let (_, layers) = crate::preview_gpu_layers::prepare_arc(
                        graph,
                        &piece.material_presentations,
                        &reference_document,
                        &mut textures,
                        graph.quality == "full" && crate::preview_gpu_layers::supported(),
                        std::env::var("CDMW_PREVIEW_DRAW_GRIME").is_ok_and(|value| value == "1"),
                        &mut read_texture,
                        cancelled,
                    )?;
                    layers
                } else {
                    Vec::new()
                };
                reference_pieces.push(LoadedReferencePiece {
                    index: piece.index,
                    name: piece.name.clone(),
                    visible: true,
                    snapshot: mesh.draw_snapshot(),
                    part_count: reference_document.lods[0].submeshes.len() as u32,
                    textures,
                    layers,
                    material_presentations: piece.material_presentations.clone(),
                });
            }
        }
        let effect_textures = read_effect_texture_resources(&root, &manifest)?;
        if let Some(reference) = manifest.effects_overlay_file.clone() {
            check_preview_cancelled(cancelled)?;
            let overlay = read_effects_overlay_reference(&root, &reference)?;
            check_preview_cancelled(cancelled)?;
            let Some(scene) = manifest
                .state
                .get_mut("preview_scene")
                .and_then(Value::as_object_mut)
            else {
                return Err(SessionError::InvalidManifest(
                    "effects overlay file requires preview_scene state".to_owned(),
                ));
            };
            scene.insert("effects_overlay".to_owned(), overlay);
        }
        let (material_composition_metrics, layers) =
            if let Some(graph) = manifest.preview_core_material_graph.as_ref() {
                crate::preview_gpu_layers::prepare_arc(
                    graph,
                    &manifest.material_presentations,
                    &document,
                    &mut textures,
                    graph.quality == "full" && crate::preview_gpu_layers::supported(),
                    std::env::var("CDMW_PREVIEW_DRAW_GRIME").is_ok_and(|value| value == "1"),
                    &mut read_texture,
                    cancelled,
                )?
            } else {
                (
                    crate::preview_core_material::PreviewCoreMaterialCompositionMetrics::default(),
                    Vec::new(),
                )
            };
        let source_lod_index = manifest_source_lod_index(&manifest)?;
        if source_lod_index >= document.lods.len() {
            return Err(SessionError::InvalidManifest(format!(
                "source LOD {source_lod_index} is not present in the authoring document"
            )));
        }
        Ok(Self {
            root,
            manifest,
            document,
            source_lod_index,
            textures,
            reference_pieces,
            layers,
            effect_textures,
            material_composition_metrics,
        })
    }

    #[must_use]
    pub fn root(&self) -> &Path {
        &self.root
    }

    #[must_use]
    pub fn manifest(&self) -> &SessionManifest {
        &self.manifest
    }

    #[must_use]
    pub const fn source_lod_index(&self) -> usize {
        self.source_lod_index
    }

    #[must_use]
    pub fn document(&self) -> &MeshDocument {
        &self.document
    }

    pub fn take_textures(&mut self) -> Vec<CdmwTextureResource> {
        std::mem::take(&mut self.textures)
    }

    pub fn take_layers(&mut self) -> Vec<cdmw_render_wgpu::MaterialLayerSet> {
        std::mem::take(&mut self.layers)
    }

    pub fn take_reference_pieces(&mut self) -> Vec<LoadedReferencePiece> {
        std::mem::take(&mut self.reference_pieces)
    }

    pub fn take_effect_textures(&mut self) -> Vec<CdmwEffectTextureResource> {
        std::mem::take(&mut self.effect_textures)
    }

    #[must_use]
    pub const fn material_composition_metrics(
        &self,
    ) -> &crate::preview_core_material::PreviewCoreMaterialCompositionMetrics {
        &self.material_composition_metrics
    }

    pub fn take_material_presentations(&mut self) -> Vec<SessionMaterialPresentation> {
        std::mem::take(&mut self.manifest.material_presentations)
    }
}

#[derive(Debug)]
pub struct CdmwBridge {
    root: PathBuf,
    manifest: SessionManifest,
    incoming: Receiver<Incoming>,
    outbound: Sender<Outbound>,
    next_request_id: u64,
    shadow_revision: u64,
    source_lod_index: usize,
    textures: Vec<CdmwTextureResource>,
    layers: Vec<cdmw_render_wgpu::MaterialLayerSet>,
    reference_pieces: Vec<LoadedReferencePiece>,
    last_result_request_id: u64,
    state_snapshot_accepted: bool,
    translations: translation_transfer::TranslationTransfers,
    /// Set while the editor shows Browse's resident model before its session
    /// exists (P4 V4): the routed input, kept to hand back with `open_session`.
    view_input: Option<Sender<Incoming>>,
}

#[derive(Clone, Debug)]
pub(super) struct JiggleSource {
    root: PathBuf,
    reference: FileReference,
}

impl JiggleSource {
    fn new(root: PathBuf, reference: FileReference) -> Result<Self, SessionError> {
        if reference.path != "jiggle-rig.json"
            || reference.data_type != "jiggle_rig_json"
            || reference.byte_length > 32 * 1024 * 1024
            || reference.count == 0
            || reference.count > 4096
        {
            return Err(SessionError::InvalidPayload(
                "invalid decoded jiggle snapshot reference".into(),
            ));
        }
        Ok(Self { root, reference })
    }

    pub fn read(&self) -> Result<Vec<u8>, SessionError> {
        read_json_reference(&self.root, &self.reference)
    }
}

impl CdmwBridge {
    /// The Rig page's posed preview positions (`rig-pose.json`). Display only.
    pub(super) fn read_rig_pose(&self, state: &Value) -> Result<Vec<u8>, SessionError> {
        let reference: FileReference =
            serde_json::from_value(state["rig_pose"].get("file").cloned().ok_or_else(|| {
                SessionError::InvalidPayload("pose preview file is unavailable".into())
            })?)?;
        if reference.path != "rig-pose.json"
            || reference.data_type != "rig_pose_json"
            || reference.byte_length > 64 * 1024 * 1024
        {
            return Err(SessionError::InvalidPayload(
                "invalid pose preview reference".into(),
            ));
        }
        read_json_reference(&self.root, &reference)
    }

    /// Capture a reference only; the loader performs file I/O and decoding.
    pub(super) fn jiggle_source(&self, state: &Value) -> Result<JiggleSource, SessionError> {
        let reference = state["jiggle"]["decoded"].get("file").ok_or_else(|| {
            SessionError::InvalidPayload("decoded jiggle snapshot is unavailable".into())
        })?;
        JiggleSource::new(
            self.root.clone(),
            serde_json::from_value(reference.clone())?,
        )
    }

    #[cfg_attr(not(test), allow(dead_code))]
    pub fn open(manifest_path: &Path) -> Result<(Self, MeshDocument), SessionError> {
        Self::open_with_wake(manifest_path, None)
    }

    pub fn open_with_wake(
        manifest_path: &Path,
        waker: Option<HostWake>,
    ) -> Result<(Self, MeshDocument), SessionError> {
        let (incoming_tx, incoming_rx) = bounded(CONTROL_QUEUE_BOUND);
        spawn_input_reader(incoming_tx.clone(), waker);
        Self::open_with_input(manifest_path, incoming_tx, incoming_rx, &HashMap::new())
    }

    /// Open a pending session while reusing already-verified resident DDS bytes
    /// (for example from Browse's `keep_view` preview) after validating each
    /// session file's ownership, length, and DDS header on disk.
    pub fn open_pending_with_resident_textures(
        manifest_path: &Path,
        input: PendingSessionInput,
        resident_textures: &HashMap<String, Arc<[u8]>>,
    ) -> Result<(Self, MeshDocument), SessionError> {
        Self::open_with_input(
            manifest_path,
            input.sender,
            input.receiver,
            resident_textures,
        )
    }

    fn open_with_input(
        manifest_path: &Path,
        incoming_tx: Sender<Incoming>,
        incoming_rx: Receiver<Incoming>,
        resident_textures: &HashMap<String, Arc<[u8]>>,
    ) -> Result<(Self, MeshDocument), SessionError> {
        let package = LoadedCdmwSessionPackage::load_with_resident_textures(
            manifest_path,
            resident_textures,
        )?;
        let LoadedCdmwSessionPackage {
            root,
            manifest,
            document,
            source_lod_index,
            textures,
            reference_pieces,
            effect_textures: _,
            material_composition_metrics: _,
            layers,
        } = package;
        let (outbound_tx, outbound_rx) = bounded(OUTBOUND_QUEUE_BOUND);
        spawn_output_writer(
            root.clone(),
            manifest.session_id.clone(),
            manifest.process_generation,
            incoming_tx,
            outbound_rx,
        );
        let shadow_revision = manifest.shadow_revision;
        Ok((
            Self {
                root,
                manifest,
                incoming: incoming_rx,
                outbound: outbound_tx,
                next_request_id: 0,
                shadow_revision,
                source_lod_index,
                textures,
                layers,
                reference_pieces,
                last_result_request_id: 0,
                state_snapshot_accepted: false,
                translations: translation_transfer::TranslationTransfers::default(),
                view_input: None,
            },
            document,
        ))
    }

    /// A bridge for the editor showing Browse's resident model before the
    /// session exists (P4 V4). It has no session: authoring is off, nothing it
    /// would send reaches CDMW, and the one host line it acts on is
    /// `open_session`, which gives its input back for the real session.
    pub fn view_only(
        root: PathBuf,
        mut manifest: SessionManifest,
        source_lod_index: usize,
        textures: Vec<CdmwTextureResource>,
        layers: Vec<cdmw_render_wgpu::MaterialLayerSet>,
        input: PendingSessionInput,
    ) -> Self {
        let (outbound, outbound_rx) = bounded::<Outbound>(OUTBOUND_QUEUE_BOUND);
        drop(thread::spawn(move || while outbound_rx.recv().is_ok() {}));
        manifest.state = Value::Null;
        manifest.output_policy = Value::Null;
        manifest.reference_pieces = Vec::new();
        Self {
            root,
            manifest,
            incoming: input.receiver,
            outbound,
            next_request_id: 0,
            shadow_revision: 0,
            source_lod_index,
            textures,
            layers,
            reference_pieces: Vec::new(),
            last_result_request_id: 0,
            state_snapshot_accepted: false,
            translations: translation_transfer::TranslationTransfers::default(),
            view_input: Some(input.sender),
        }
    }

    #[must_use]
    pub fn is_view_only(&self) -> bool {
        self.view_input.is_some()
    }

    /// The routed input of a view-only bridge, for the session that replaces it.
    pub fn into_pending_input(self) -> Option<PendingSessionInput> {
        let sender = self.view_input?;
        Some(PendingSessionInput {
            sender,
            receiver: self.incoming,
        })
    }

    #[must_use]
    pub fn manifest(&self) -> &SessionManifest {
        &self.manifest
    }

    /// The session folder CDMW gave this editor; files the editor writes for CDMW go here.
    #[must_use]
    pub fn session_root(&self) -> &Path {
        &self.root
    }

    #[must_use]
    pub const fn shadow_revision(&self) -> u64 {
        self.shadow_revision
    }

    #[must_use]
    pub const fn source_lod_index(&self) -> usize {
        self.source_lod_index
    }

    pub fn take_textures(&mut self) -> Vec<CdmwTextureResource> {
        std::mem::take(&mut self.textures)
    }

    pub fn take_layers(&mut self) -> Vec<cdmw_render_wgpu::MaterialLayerSet> {
        std::mem::take(&mut self.layers)
    }

    pub fn take_material_presentations(&mut self) -> Vec<SessionMaterialPresentation> {
        std::mem::take(&mut self.manifest.material_presentations)
    }

    pub fn prepare_host_result(
        &self,
        expected_event: &str,
        expected_request_id: u64,
        event: &str,
        request_id: u64,
        base_revision: u64,
        ok: bool,
        payload: &Value,
    ) -> Result<PreparedHostResult, SessionError> {
        if request_id == 0
            || request_id != expected_request_id
            || event != expected_event
            || !matches!(
                event,
                "transaction_result" | "command_result" | "finish_result"
            )
        {
            return Err(SessionError::Protocol(format!(
                "host result is out of order: expected {expected_event} for request \
                 {expected_request_id}, received {event} for request {request_id}"
            )));
        }
        if request_id <= self.last_result_request_id {
            return Err(SessionError::Protocol(format!(
                "host replayed result request {request_id}; last accepted request is {}",
                self.last_result_request_id
            )));
        }
        if base_revision < self.shadow_revision {
            return Err(SessionError::Protocol(format!(
                "host shadow revision moved backwards: current={}, received={base_revision}",
                self.shadow_revision
            )));
        }
        let state = result_state(event, ok, payload)?;
        let document = match &state {
            Some(state) => {
                validate_state_identity(state, &self.manifest, base_revision)?;
                self.document_from_state(state)?
            }
            None => None,
        };
        Ok(PreparedHostResult {
            revision: PreparedRevision {
                previous_revision: self.shadow_revision,
                accepted_revision: base_revision,
                request_id,
                state_snapshot: false,
            },
            state,
            document,
        })
    }

    pub fn prepare_state_snapshot(&self, state: Value) -> Result<PreparedHostResult, SessionError> {
        if self.state_snapshot_accepted || self.last_result_request_id != 0 {
            return Err(SessionError::Protocol(
                "host state snapshot was replayed or arrived after a result".to_owned(),
            ));
        }
        let base_revision = required_u64(&state, "base_revision")?;
        if base_revision < self.shadow_revision {
            return Err(SessionError::Protocol(format!(
                "host state snapshot is stale: current={}, received={base_revision}",
                self.shadow_revision
            )));
        }
        validate_state_identity(&state, &self.manifest, base_revision)?;
        let document = self.document_from_state(&state)?;
        Ok(PreparedHostResult {
            revision: PreparedRevision {
                previous_revision: self.shadow_revision,
                accepted_revision: base_revision,
                request_id: self.last_result_request_id,
                state_snapshot: true,
            },
            state: Some(state),
            document,
        })
    }

    pub fn accept_prepared_revision(
        &mut self,
        prepared: PreparedRevision,
    ) -> Result<(), SessionError> {
        if self.shadow_revision != prepared.previous_revision
            || prepared.accepted_revision < self.shadow_revision
            || prepared.request_id < self.last_result_request_id
            || (prepared.state_snapshot && self.state_snapshot_accepted)
        {
            return Err(SessionError::Protocol(
                "prepared host result became stale before publication".to_owned(),
            ));
        }
        self.shadow_revision = prepared.accepted_revision;
        if prepared.state_snapshot {
            self.state_snapshot_accepted = true;
        } else {
            self.last_result_request_id = self.last_result_request_id.max(prepared.request_id);
        }
        Ok(())
    }

    pub fn announce_hello(
        &self,
        child_hwnd: u64,
        embedded_parent_hwnd: u64,
    ) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "hello",
            "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "request_id": 0,
            "base_revision": self.shadow_revision,
            "process_generation": self.manifest.process_generation,
            "renderer": RENDERER,
            "edit_backend": EDIT_BACKEND,
            "child_hwnd": child_hwnd,
            "embedded_parent_hwnd": embedded_parent_hwnd,
            "capabilities": [
                "embedded_child_window_v1",
                "host_focus_v1",
                "local_selection_v1",
                "local_sculpt_v1",
                "host_topology_v1",
                "host_layers_v1",
                "host_morph_refit_v1",
                "hair_authoring_v2",
                "vertex_parameters_v1",
                "mesh_document_binary_v1",
                "empty_authoring_parts_v1",
                "control_contract_v2",
                HOST_CDMW_COMMAND_CAPABILITY,
                HOST_EDIT_COMMANDS_CAPABILITY,
                HOST_PANEL_COMMANDS_CAPABILITY,
                HOST_OUTPUT_COMMANDS_CAPABILITY,
                HOST_CAMERA_CAPABILITY,
                HOST_VIEW_STATE_CAPABILITY,
                HOST_VIEW_LOOK_CAPABILITY,
                HOST_HIGHLIGHT_PART_CAPABILITY,
                HOST_BLENDER_BRIDGE_CAPABILITY,
                HOST_REFIT_BATCH_CAPABILITY,
                HOST_RIG_TOOLS_CAPABILITY,
                HOST_EDITOR_CONTROLS_CAPABILITY,
                translation_transfer::CAPABILITY
            ],
            "editor_controls": HOST_EDITOR_CONTROLS
        }))
    }

    /// The editor's commands with their keys and whether they can run (CDMW mirrors them).
    pub fn announce_commands_state(&self, commands: &[Value]) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "commands_state",
            "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "request_id": 0,
            "base_revision": self.shadow_revision,
            "process_generation": self.manifest.process_generation,
            "commands": commands
        }))
    }

    /// A chord that belongs to CDMW (the command palette) was pressed in this window.
    pub fn announce_app_shortcut(&self, command: &str) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "app_shortcut",
            "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "request_id": 0,
            "base_revision": self.shadow_revision,
            "process_generation": self.manifest.process_generation,
            "command": command
        }))
    }

    pub fn announce_ready(&self) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "ready",
            "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "request_id": 0,
            "base_revision": self.shadow_revision,
            "process_generation": self.manifest.process_generation,
            "renderer": RENDERER,
            "edit_backend": EDIT_BACKEND
        }))
    }

    pub fn submit_transaction(
        &mut self,
        document: &MeshDocument,
        mesh: &WorkingMesh,
        label: impl Into<String>,
    ) -> Result<u64, SessionError> {
        let request_id = self.take_request_id();
        self.outbound
            .try_send(Outbound::Transaction {
                request_id,
                base_revision: self.shadow_revision,
                lod_index: self.source_lod_index,
                label: label.into(),
                document: document.clone(),
                mesh: Box::new(mesh.clone()),
            })
            .map_err(|error| SessionError::Protocol(format!("outbound queue is busy: {error}")))?;
        Ok(request_id)
    }

    pub fn submit_vertex_transaction(
        &mut self,
        document: &MeshDocument,
        mesh: &WorkingMesh,
        handles: &[VertexHandle],
        label: &str,
    ) -> Result<u64, SessionError> {
        let candidate = build_vertex_candidate(
            &self.manifest.session_id,
            document,
            mesh,
            self.source_lod_index,
            handles,
        )?;
        let request_id = self.take_request_id();
        self.outbound
            .try_send(Outbound::VertexTransaction {
                request_id,
                base_revision: self.shadow_revision,
                label: label.to_owned(),
                candidate,
            })
            .map_err(|error| SessionError::Protocol(format!("outbound queue is busy: {error}")))?;
        Ok(request_id)
    }

    pub fn submit_hair_transaction(
        &mut self,
        document: &MeshDocument,
        hair: &HairState,
        label: &str,
    ) -> Result<u64, SessionError> {
        hair.validate()
            .map_err(|e| SessionError::InvalidPayload(e.to_string()))?;
        let lod = document
            .lods
            .get(self.source_lod_index)
            .ok_or_else(|| SessionError::InvalidPayload("missing hair LOD".into()))?;
        let candidate = Candidate {
            schema: CANDIDATE_SCHEMA,
            session_id: self.manifest.session_id.clone(),
            hair_update: None,
            hair: Some(hair.clone()),
            selection: CandidateSelection::default(),
            submeshes: lod
                .submeshes
                .iter()
                .map(|part| CandidateSubmesh {
                    vertex_indices: None,
                    positions: part.positions.clone(),
                    normals: part.normals.clone(),
                    uvs: part.uvs.clone(),
                    indices: part.indices.clone(),
                    source_vertices: Some(part.source_vertex_indices.clone()),
                })
                .collect(),
        };
        let request_id = self.take_request_id();
        self.outbound
            .try_send(Outbound::HairTransaction {
                request_id,
                base_revision: self.shadow_revision,
                label: label.to_owned(),
                candidate,
            })
            .map_err(|e| SessionError::Protocol(format!("outbound queue is busy: {e}")))?;
        Ok(request_id)
    }

    pub fn submit_hair_update(
        &mut self,
        document: &MeshDocument,
        hair: &HairState,
        before: &MeshDocument,
        before_hair: Option<&HairState>,
        label: &str,
    ) -> Result<u64, SessionError> {
        let lod = document
            .lods
            .get(self.source_lod_index)
            .ok_or_else(|| SessionError::InvalidPayload("missing hair LOD".into()))?;
        let previous = before
            .lods
            .get(self.source_lod_index)
            .ok_or_else(|| SessionError::InvalidPayload("missing previous hair LOD".into()))?;
        let mut changed = Vec::new();
        let mut vertex_updates = Vec::new();
        for (i, part) in lod.submeshes.iter().enumerate() {
            let old = previous.submeshes.get(i);
            if old.is_some_and(|b| {
                part.positions == b.positions
                    && part.normals == b.normals
                    && part.indices == b.indices
                    && part.uvs == b.uvs
                    && part.shader_masks == b.shader_masks
            }) {
                continue;
            }
            if let Some(old) = old.filter(|b| {
                part.positions.len() == b.positions.len()
                    && part.normals.len() == b.normals.len()
                    && part.indices == b.indices
                    && part.uvs == b.uvs
                    && part.shader_masks == b.shader_masks
            }) {
                let vertices: Vec<_> = (0..part.positions.len())
                    .filter(|v| {
                        part.positions[*v] != old.positions[*v]
                            || part.normals[*v] != old.normals[*v]
                    })
                    .collect();
                vertex_updates.push(json!({"part":i,"indices":vertices,
                    "positions":vertices.iter().map(|v|part.positions[*v]).collect::<Vec<_>>(),
                    "normals":vertices.iter().map(|v|part.normals[*v]).collect::<Vec<_>>() }));
            } else {
                changed.push((i, part));
            }
        }
        let mut reuse = Vec::new();
        if let Some(old) = before_hair {
            if old.bindings == hair.bindings {
                reuse.push("bindings");
            }
            if old.locks == hair.locks {
                reuse.push("locks");
            }
            if old.guides == hair.guides {
                reuse.push("guides");
            }
            if old.groups == hair.groups {
                reuse.push("groups");
            }
            if old.vertex_sources == hair.vertex_sources {
                reuse.push("vertex_sources");
            }
            if old.prepared_parts == hair.prepared_parts {
                reuse.push("prepared_parts");
            }
        }
        let candidate = Candidate {
            schema: CANDIDATE_SCHEMA,
            session_id: self.manifest.session_id.clone(),
            selection: CandidateSelection::default(),
            hair: Some(hair.clone()),
            hair_update: Some(
                json!({"version":2,"reference":hair.scalp.identity,"parts":changed.iter().map(|(i,_)|*i).collect::<Vec<_>>(),"vertex_updates":vertex_updates,"base_hair_revision":before_hair.map(|h|h.revision),"reuse":reuse}),
            ),
            submeshes: changed
                .iter()
                .map(|(_, p)| CandidateSubmesh {
                    vertex_indices: None,
                    positions: p.positions.clone(),
                    normals: p.normals.clone(),
                    indices: p.indices.clone(),
                    uvs: p.uvs.clone(),
                    source_vertices: Some(p.source_vertex_indices.clone()),
                })
                .collect(),
        };
        let request_id = self.take_request_id();
        self.outbound
            .try_send(Outbound::HairTransaction {
                request_id,
                base_revision: self.shadow_revision,
                label: label.into(),
                candidate,
            })
            .map_err(|e| SessionError::Protocol(format!("hair publication queue is full: {e}")))?;
        Ok(request_id)
    }

    pub fn hair_from_state(&self, state: &Value) -> Result<Option<HairState>, SessionError> {
        let Some(reference) = state.get("hair").and_then(|h| h.get("file")) else {
            return Ok(None);
        };
        let reference: FileReference = serde_json::from_value(reference.clone())?;
        if reference.data_type != "hair_authoring_json" || reference.byte_length > 64 * 1024 * 1024
        {
            return Err(SessionError::InvalidPayload(
                "invalid hair rest-state reference".into(),
            ));
        }
        let data = read_json_reference(&self.root, &reference)?;
        let hair: HairState = serde_json::from_slice(&data)?;
        if hair.version != cdmw_mesh::hair::HAIR_VERSION {
            return Err(SessionError::InvalidPayload(
                "unsupported hair rest-state version".into(),
            ));
        }
        if hair.bound_reference == hair.scalp.identity {
            hair.validate()
                .map_err(|e| SessionError::InvalidPayload(e.to_string()))?;
        } else {
            hair.scalp
                .validate()
                .map_err(|e| SessionError::InvalidPayload(e.to_string()))?;
        }
        Ok(Some(hair))
    }

    pub fn publish_layout(&self, layout: Value) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "layout_changed", "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "process_generation": self.manifest.process_generation,
            "layout": layout
        }))
    }

    pub fn publish_dropped_file(&self, path: &Path) -> Result<(), SessionError> {
        self.send_message(dropped_file_message(&self.manifest, path))
    }

    /// The 3D view's camera, after a `set_camera` (`HOST_CAMERA_CAPABILITY`).
    pub fn publish_camera(&self, camera: Value) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "camera", "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "process_generation": self.manifest.process_generation,
            "camera": camera,
        }))
    }

    /// How the editor shows and selects, after a `set_view_state` (`HOST_VIEW_STATE_CAPABILITY`).
    pub fn publish_view_state(&self, state: Value) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "view_state", "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "process_generation": self.manifest.process_generation,
            "view_state": state,
        }))
    }

    /// The answer to one `editor_control` (`HOST_EDITOR_CONTROLS_CAPABILITY`): whether the
    /// control took it, the editor's reason when it did not, and the control's state after.
    pub fn publish_editor_control(
        &self,
        token: u64,
        control: &str,
        ok: bool,
        message: &str,
        state: Value,
    ) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "editor_control", "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "process_generation": self.manifest.process_generation,
            "token": token, "control": control, "ok": ok, "message": message,
            "state": state,
        }))
    }

    /// A refusal the editor explained to the user: CDMW shows it in its status line and
    /// activity log, so a test run sees it too.
    pub fn publish_notice(&self, kind: &str, message: &str) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "notice", "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "process_generation": self.manifest.process_generation,
            "kind": kind, "message": message,
        }))
    }

    pub fn take_reference_pieces(&mut self) -> Vec<LoadedReferencePiece> {
        std::mem::take(&mut self.reference_pieces)
    }

    pub fn switch_item_piece(&self, index: usize) -> Result<(), SessionError> {
        if index == 0 || index >= self.manifest.item_set_files.len() {
            return Err(SessionError::Protocol("invalid editable piece".into()));
        }
        self.send_message(json!({
            "event": "switch_item_piece", "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "process_generation": self.manifest.process_generation, "index": index,
        }))
    }

    /// Preview settings the user changed in the editor; the host stores them
    /// as the shared Preview settings every viewport follows.
    /// Tell CDMW an edited texture is shown, or why it is not (step 8).
    pub fn publish_texture_updated(
        &self,
        source_sha256: &str,
        revision: u64,
        error: Option<&str>,
    ) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "texture_updated", "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "process_generation": self.manifest.process_generation,
            "source_sha256": source_sha256, "revision": revision,
            "ok": error.is_none(), "error": error.unwrap_or_default(),
        }))
    }

    /// Tell CDMW which textures an edit shows on the model: each source hash the
    /// renderer samples, with the LOD 0 parts that sample it (B item 6).
    pub fn publish_live_textures(
        &self,
        shown: &BTreeMap<String, BTreeSet<u32>>,
    ) -> Result<(), SessionError> {
        self.send_message(live_textures_message(&self.manifest, shown))
    }

    /// Tell CDMW which textures a 3D paint session writes and how its UVs overlap.
    pub fn publish_pbr_paint_session(&self, payload: Value) -> Result<(), SessionError> {
        self.publish_pbr_paint_event("pbr_paint_session", payload)
    }

    /// Send 3D PBR Paint / Mask results back to CDMW for live Undo sync and Build Mod.
    pub fn publish_pbr_paint_apply(&self, payload: Value) -> Result<(), SessionError> {
        self.publish_pbr_paint_event("pbr_paint_apply", payload)
    }

    /// Tell CDMW the paint layers (or the baked map cache) were saved in the session
    /// folder, for it to keep them in the document's draft.
    pub fn publish_pbr_paint_edit_saved(&self, payload: Value) -> Result<(), SessionError> {
        self.publish_pbr_paint_event("pbr_paint_edit_saved", payload)
    }

    /// Tattoos' own events: what is placed, and a sheet to build a mod from.
    pub fn publish_tattoo_event(&self, event: &str, payload: Value) -> Result<(), SessionError> {
        self.publish_pbr_paint_event(event, payload)
    }

    fn publish_pbr_paint_event(&self, event: &str, payload: Value) -> Result<(), SessionError> {
        let mut msg = json!({
            "event": event,
            "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "process_generation": self.manifest.process_generation,
        });
        if let (Some(dst), Some(src)) = (msg.as_object_mut(), payload.as_object()) {
            for (key, value) in src {
                dst.insert(key.clone(), value.clone());
            }
        }
        self.send_message(msg)
    }

    #[must_use]
    pub fn root(&self) -> &Path {
        &self.root
    }

    fn decode_texture_update(&self, value: &Value) -> Result<HostEvent, SessionError> {
        let invalid = |what: &str| SessionError::Protocol(format!("texture_update {what}"));
        let source_sha256 = value
            .get("source_sha256")
            .and_then(Value::as_str)
            .filter(|sha| sha.len() == 64 && sha.bytes().all(|byte| byte.is_ascii_hexdigit()))
            .ok_or_else(|| invalid("needs the texture's source_sha256"))?
            .to_ascii_lowercase();
        let file = value
            .get("file")
            .and_then(Value::as_str)
            .filter(|file| !file.trim().is_empty())
            .ok_or_else(|| invalid("needs a file inside the session folder"))?;
        let relative = Path::new(file);
        // Only plain names below the session folder: no absolute path, no "..".
        if !relative
            .components()
            .all(|component| matches!(component, std::path::Component::Normal(_)))
        {
            return Err(invalid("file must stay inside the session folder"));
        }
        let revision = value
            .get("revision")
            .and_then(Value::as_u64)
            .ok_or_else(|| invalid("needs a revision"))?;
        Ok(HostEvent::TextureUpdate {
            source_sha256,
            path: self.root.join(relative),
            revision,
        })
    }

    pub fn publish_preview_settings(&self, settings: Value) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "preview_settings_changed", "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "process_generation": self.manifest.process_generation,
            "settings": settings
        }))
    }

    /// Shortcut overrides of the defaults; the host saves them for later sessions.
    pub fn publish_shortcuts(&self, shortcuts: Value) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": "shortcuts_changed", "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "process_generation": self.manifest.process_generation,
            "shortcuts": shortcuts
        }))
    }

    pub fn submit_command(&mut self, command: &str, arguments: Value) -> Result<u64, SessionError> {
        let request_id = self.take_request_id();
        self.send_message(json!({
            "event": "command_request",
            "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "request_id": request_id,
            "base_revision": self.shadow_revision,
            "process_generation": self.manifest.process_generation,
            "command": command,
            "arguments": arguments
        }))?;
        Ok(request_id)
    }

    pub fn submit_vertex_inspect(
        &mut self,
        arguments: Value,
        cancel_only: bool,
    ) -> Result<u64, SessionError> {
        let request_id = self.take_request_id();
        self.send_message(json!({"event":"vertex_inspect", "protocol":PROTOCOL,
            "session_id":self.manifest.session_id,"request_id":request_id,
            "base_revision":self.shadow_revision,"process_generation":self.manifest.process_generation,
            "arguments":arguments,"cancel_only":cancel_only}))?;
        Ok(request_id)
    }

    /// `hidden_parts` are the Parts hidden with View; CDMW keeps them with the
    /// accepted mesh and its draft and returns them when the editor reopens.
    pub fn submit_finish(&mut self, hidden_parts: &[u32]) -> Result<u64, SessionError> {
        let request_id = self.take_request_id();
        self.send_message(json!({
            "event": "finish_request",
            "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "request_id": request_id,
            "base_revision": self.shadow_revision,
            "process_generation": self.manifest.process_generation,
            "viewport_hidden_parts": hidden_parts
        }))?;
        Ok(request_id)
    }

    pub fn cancel(&mut self, reason: &str) -> Result<(), SessionError> {
        let reason: String = reason.chars().take(MAX_CANCEL_REASON_CHARS).collect();
        let request_id = self.take_request_id();
        self.send_message(json!({
            "event": "cancel",
            "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "request_id": request_id,
            "base_revision": self.shadow_revision,
            "process_generation": self.manifest.process_generation,
            "reason": reason
        }))
    }

    pub fn poll(&mut self) -> Vec<HostEvent> {
        let mut events = Vec::new();
        loop {
            match self.incoming.try_recv() {
                Ok(Incoming::Message(value)) => events.extend(self.decode_host_message(value)),
                Ok(Incoming::LocalError(message)) => events.push(HostEvent::Fatal(message)),
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    events.push(HostEvent::Fatal(
                        "CDMW control input disconnected".to_owned(),
                    ));
                    break;
                }
            }
        }
        events
    }

    pub fn document_from_state(&self, state: &Value) -> Result<Option<MeshDocument>, SessionError> {
        let Some(reference_value) = state.get("document") else {
            return Ok(None);
        };
        let reference: FileReference = serde_json::from_value(reference_value.clone())?;
        let document = read_document_reference(&self.root, &reference)?;
        Ok(Some(document))
    }

    pub fn materials_from_state(
        &self,
        state: &Value,
        current_key: &str,
        document: Option<&MeshDocument>,
    ) -> Result<Option<CdmwMaterialUpdate>, SessionError> {
        let Some(update) = state.get("archive_refit_materials") else {
            return Ok(None);
        };
        let key = update
            .get("key")
            .and_then(Value::as_str)
            .unwrap_or_default();
        if key != "base" && (key.len() != 32 || !key.bytes().all(|byte| byte.is_ascii_hexdigit())) {
            return Err(SessionError::InvalidPayload(
                "archive Refit material identity is invalid".to_owned(),
            ));
        }
        if key == current_key {
            return Ok(None);
        }
        let document = document.ok_or_else(|| {
            SessionError::InvalidPayload(
                "archive Refit materials require a mesh document".to_owned(),
            )
        })?;
        let reference: FileReference =
            serde_json::from_value(update.get("file").cloned().unwrap_or(Value::Null))?;
        if reference.data_type != "mesh_materials_json"
            || reference.count != 1
            || reference.byte_length > MAX_MANIFEST_BYTES
        {
            return Err(SessionError::InvalidPayload(
                "archive Refit material reference is invalid".to_owned(),
            ));
        }
        let bytes = read_json_reference(&self.root, &reference)?;
        let payload: MaterialStatePayload = serde_json::from_slice(&bytes)?;
        if payload.key != key {
            return Err(SessionError::InvalidPayload(
                "archive Refit material identity does not match its payload".to_owned(),
            ));
        }
        let mut manifest = self.manifest.clone();
        manifest.textures = payload.textures;
        manifest.material_presentations = payload.material_presentations;
        manifest.preview_core_material_graph = payload.preview_core_material_graph;
        manifest.material_contract = payload.material_contract;
        validate_material_presentations(&manifest, document)?;
        let (textures, layers) = read_updated_materials(&self.root, &manifest, document)?;
        Ok(Some(CdmwMaterialUpdate {
            key: key.to_owned(),
            textures,
            material_presentations: manifest.material_presentations,
            reason: payload.reason,
            layers,
        }))
    }

    fn take_request_id(&mut self) -> u64 {
        self.next_request_id = self.next_request_id.saturating_add(1).max(1);
        self.next_request_id
    }

    pub fn report_renderer_state(
        &self,
        recovered: bool,
        message: &str,
    ) -> Result<(), SessionError> {
        self.send_message(json!({
            "event": if recovered { "renderer_recovered" } else { "renderer_failed" },
            "protocol": PROTOCOL,
            "session_id": self.manifest.session_id,
            "request_id": 0,
            "base_revision": self.shadow_revision,
            "process_generation": self.manifest.process_generation,
            "message": message,
        }))
    }

    fn send_message(&self, value: Value) -> Result<(), SessionError> {
        self.outbound
            .try_send(Outbound::Message(value))
            .map_err(|error| SessionError::Protocol(format!("outbound queue is busy: {error}")))
    }

    #[cfg(test)]
    pub(crate) fn for_test(
        root: PathBuf,
        session_id: &str,
        process_generation: u64,
        shadow_revision: u64,
    ) -> Self {
        let root = fs::canonicalize(&root).unwrap_or(root);
        let (_incoming_tx, incoming) = bounded(CONTROL_QUEUE_BOUND);
        let (outbound, outbound_rx) = bounded(OUTBOUND_QUEUE_BOUND);
        // Production drains this queue through the JSONL writer. Keep the test queue connected
        // so UI tests prove successful submission instead of a disconnected-channel path.
        drop(std::thread::spawn(
            move || {
                while outbound_rx.recv().is_ok() {}
            },
        ));
        let empty_reference = FileReference {
            path: "unused.json".to_owned(),
            data_type: "mesh_document_json".to_owned(),
            count: 1,
            byte_length: 0,
            sha256: String::new(),
            content_type: "application/json".to_owned(),
        };
        Self {
            root,
            manifest: SessionManifest {
                schema: PACKAGE_SCHEMA.to_owned(),
                protocol: PROTOCOL.to_owned(),
                session_id: session_id.to_owned(),
                process_generation,
                base_revision: shadow_revision,
                shadow_revision,
                renderer: RENDERER.to_owned(),
                edit_backend: EDIT_BACKEND.to_owned(),
                document: empty_reference.clone(),
                channels: empty_reference,
                preview_core_geometry: None,
                material_contract: Value::Null,
                preview_core_material_graph: None,
                textures: Vec::new(),
                effect_textures: Vec::new(),
                effects_overlay_file: None,
                material_presentations: Vec::new(),
                replacement_material_states: Vec::new(),
                texture_status: Value::Null,
                source: Value::Null,
                output_policy: Value::Null,
                theme: Value::Null,
                state: Value::Null,
                interaction_profile: String::new(),
                reference_pieces: Vec::new(),
                item_set_files: Vec::new(),
                batches: Vec::new(),
            },
            incoming,
            outbound,
            next_request_id: 0,
            shadow_revision,
            source_lod_index: 0,
            textures: Vec::new(),
            layers: Vec::new(),
            reference_pieces: Vec::new(),
            last_result_request_id: 0,
            state_snapshot_accepted: false,
            translations: translation_transfer::TranslationTransfers::default(),
            view_input: None,
        }
    }

    #[cfg(test)]
    pub(crate) fn set_state_for_test(&mut self, state: Value) {
        self.manifest.state = state;
    }

    #[cfg(test)]
    pub(crate) fn set_theme_for_test(&mut self, theme: Value) {
        self.manifest.theme = theme;
    }

    #[cfg(test)]
    pub(crate) fn set_reference_files_for_test(&mut self, files: Vec<String>) {
        self.manifest.item_set_files = files;
    }

    #[cfg(test)]
    pub(crate) fn decode_host_event_for_test(&mut self, value: Value) -> HostEvent {
        self.decode_host_event(value)
    }

    /// Route this bridge's outgoing JSON messages to the returned receiver.
    #[cfg(test)]
    pub(crate) fn capture_messages_for_test(&mut self) -> Receiver<Value> {
        let (outbound, outbound_rx) = bounded(OUTBOUND_QUEUE_BOUND);
        let (messages, received) = bounded(OUTBOUND_QUEUE_BOUND);
        self.outbound = outbound;
        drop(thread::spawn(move || {
            while let Ok(item) = outbound_rx.recv() {
                if let Outbound::Message(value) = item {
                    let _ = messages.send(value);
                }
            }
        }));
        received
    }

    #[cfg(test)]
    pub(crate) fn for_test_with_source_lod(
        root: PathBuf,
        session_id: &str,
        process_generation: u64,
        shadow_revision: u64,
        source_lod_index: usize,
    ) -> Self {
        let mut bridge = Self::for_test(root, session_id, process_generation, shadow_revision);
        bridge.source_lod_index = source_lod_index;
        bridge.manifest.source = json!({"lod_index": source_lod_index});
        bridge
    }

    /// Real host round trips for the authorized, read-only hair workflow probe.
    /// Uses the production candidate serializer and identity-checked receiver.
    #[cfg(test)]
    pub(crate) fn for_hair_probe(
        root: PathBuf,
        session_id: &str,
        revision: u64,
        mailbox: PathBuf,
    ) -> Self {
        let mut bridge = Self::for_test(root.clone(), session_id, 1, revision);
        let (outbound, receiver) = bounded(OUTBOUND_QUEUE_BOUND);
        let (sender, incoming) = bounded(CONTROL_QUEUE_BOUND);
        bridge.outbound = outbound;
        bridge.incoming = incoming;
        let session_id = session_id.to_owned();
        thread::spawn(move || {
            for request in receiver {
                let mut wire = Vec::new();
                let request_id = match request {
                    Outbound::HairTransaction {
                        request_id,
                        base_revision,
                        label,
                        candidate,
                    } => {
                        write_candidate(
                            &root,
                            &session_id,
                            1,
                            request_id,
                            base_revision,
                            &label,
                            &candidate,
                            &mut wire,
                        )
                        .unwrap();
                        request_id
                    }
                    Outbound::Message(value) => {
                        write_control_message(&mut wire, &value).unwrap();
                        value["request_id"].as_u64().unwrap()
                    }
                    _ => panic!("unsupported hair probe transaction"),
                };
                let temporary = mailbox.join(format!("request-{request_id}.tmp"));
                fs::write(&temporary, wire).unwrap();
                fs::rename(
                    temporary,
                    mailbox.join(format!("request-{request_id}.json")),
                )
                .unwrap();
                let response = mailbox.join(format!("response-{request_id}.json"));
                let deadline = std::time::Instant::now() + std::time::Duration::from_secs(120);
                while !response.is_file() {
                    if std::time::Instant::now() >= deadline {
                        let _ =
                            sender.send(Incoming::LocalError("Hair host probe timed out".into()));
                        return;
                    }
                    thread::sleep(std::time::Duration::from_millis(10));
                }
                let value = serde_json::from_slice(&fs::read(response).unwrap()).unwrap();
                if sender.send(Incoming::Message(value)).is_err() {
                    return;
                }
            }
        });
        bridge
    }

    #[cfg(test)]
    pub(crate) fn for_test_with_textures(
        root: PathBuf,
        session_id: &str,
        process_generation: u64,
        shadow_revision: u64,
        textures: Vec<CdmwTextureResource>,
    ) -> Self {
        let mut bridge = Self::for_test(root, session_id, process_generation, shadow_revision);
        bridge.textures = textures;
        bridge
    }

    /// Translation parts raise no event of their own; the theme update that
    /// completes their transfer does.
    fn decode_host_message(&mut self, value: Value) -> Option<HostEvent> {
        if value.get("event").and_then(Value::as_str) != Some(translation_transfer::PART_EVENT) {
            return Some(self.decode_host_event(value));
        }
        validate_identity(&value, &self.manifest)
            .and_then(|()| self.translations.accept_part(&value))
            .err()
            .map(|error| HostEvent::Fatal(error.to_string()))
    }

    fn decode_host_event(&mut self, mut value: Value) -> HostEvent {
        if self.view_input.is_some() {
            // The editor shows Browse's model and has no session yet (P4 V4).
            return match value.get("event").and_then(Value::as_str) {
                Some("open_session") => value
                    .get("manifest")
                    .and_then(Value::as_str)
                    .filter(|path| !path.trim().is_empty())
                    .map_or_else(
                        || HostEvent::Fatal("open_session needs a manifest path".to_owned()),
                        |path| HostEvent::OpenSession(PathBuf::from(path), value.clone()),
                    ),
                Some("cancel" | "close_request") => {
                    HostEvent::Cancel("CDMW closed the edit".to_owned())
                }
                // Theme and other updates wait for the session, which repeats them.
                _ => HostEvent::Ignored,
            };
        }
        let result = (|| {
            validate_identity(&value, &self.manifest)?;
            if let Some(reference) = value.get("payload").and_then(|p| p.get("payload_file")) {
                let reference: FileReference = serde_json::from_value(reference.clone())?;
                if reference.path != "host-control.json"
                    || reference.data_type != "host_control_json"
                    || reference.count != 1
                    || reference.byte_length > MAX_MANIFEST_BYTES
                    || value["payload"]
                        .as_object()
                        .is_none_or(|body| body.len() != 1)
                {
                    return Err(SessionError::InvalidPayload(
                        "invalid host control reference".into(),
                    ));
                }
                let payload: Value =
                    serde_json::from_slice(&read_json_reference(&self.root, &reference)?)?;
                if !payload.is_object() || payload.get("payload_file").is_some() {
                    return Err(SessionError::InvalidPayload(
                        "invalid host control payload".into(),
                    ));
                }
                value["payload"] = payload;
            }
            let event = value
                .get("event")
                .and_then(Value::as_str)
                .ok_or_else(|| SessionError::Protocol("host event is missing".to_owned()))?;
            match event {
                "hello" => Ok(HostEvent::Hello),
                "ready" => Ok(HostEvent::Ready),
                "renderer_retry" => Ok(HostEvent::RendererRetry),
                "focus_request" => Ok(HostEvent::Focus),
                "browse_presentation" => Ok(HostEvent::BrowsePresentation(
                    value
                        .get("browsing")
                        .and_then(Value::as_bool)
                        .unwrap_or(false),
                )),
                "texture_update" => self.decode_texture_update(&value),
                "run_command" => value
                    .get("command")
                    .and_then(Value::as_str)
                    .filter(|command| {
                        // Finish has no key of its own; CDMW's end-edit prompt asks for it.
                        *command == "session.finish"
                            || crate::shortcuts::spec_for_id(command).is_some()
                    })
                    .map(|command| HostEvent::RunCommand(command.to_owned()))
                    .ok_or_else(|| {
                        SessionError::Protocol("run_command names no editor command".to_owned())
                    }),
                "select_parts" => value
                    .get("indices")
                    .and_then(Value::as_array)
                    .and_then(|indices| {
                        indices
                            .iter()
                            .map(|index| index.as_u64().and_then(|index| u32::try_from(index).ok()))
                            .collect::<Option<Vec<u32>>>()
                    })
                    .map(HostEvent::SelectParts)
                    .ok_or_else(|| {
                        SessionError::Protocol("select_parts needs part numbers".to_owned())
                    }),
                "highlight_part" => match value.get("index") {
                    None | Some(Value::Null) => Ok(HostEvent::HighlightPart(None)),
                    Some(index) => index
                        .as_u64()
                        .and_then(|index| u32::try_from(index).ok())
                        .map(|index| HostEvent::HighlightPart(Some(index)))
                        .ok_or_else(|| {
                            SessionError::Protocol(
                                "highlight_part needs a part number or null".to_owned(),
                            )
                        }),
                },
                "hair_start_empty" => Ok(HostEvent::HairStartEmpty),
                "set_camera" => decode_set_camera(&value),
                "set_view_state" => decode_set_view_state(&value).map(HostEvent::SetViewState),
                "editor_control" => {
                    let name = value.get("control").and_then(Value::as_str).unwrap_or("");
                    let control = host_editor_control(name).ok_or_else(|| {
                        SessionError::Protocol(
                            "editor_control names no control CDMW may use".to_owned(),
                        )
                    })?;
                    let token = required_u64(&value, "token")?;
                    let arguments = value.get("arguments").cloned().unwrap_or_else(|| json!({}));
                    if !arguments.is_object() {
                        return Err(SessionError::Protocol(
                            "editor_control arguments must be an object".to_owned(),
                        ));
                    }
                    Ok(HostEvent::EditorControl {
                        control,
                        token,
                        arguments,
                    })
                }
                "cdmw_command" => {
                    let name = value.get("command").and_then(Value::as_str).unwrap_or("");
                    let (command, label) = host_cdmw_command(name).ok_or_else(|| {
                        SessionError::Protocol(
                            "cdmw_command names no command CDMW may send".to_owned(),
                        )
                    })?;
                    let arguments = value.get("arguments").cloned().unwrap_or_else(|| json!({}));
                    if !arguments.is_object() {
                        return Err(SessionError::Protocol(
                            "cdmw_command arguments must be an object".to_owned(),
                        ));
                    }
                    Ok(HostEvent::CdmwCommand {
                        command,
                        label,
                        arguments,
                    })
                }
                "tool_groups" => Ok(HostEvent::ToolGroups(value.clone())),
                "blender_bridge" => Ok(HostEvent::BlenderBridge(
                    value.get("state").cloned().unwrap_or(Value::Null),
                )),
                "refit_batch" => Ok(HostEvent::RefitBatch(
                    value.get("state").cloned().unwrap_or(Value::Null),
                )),
                "save_status" => Ok(HostEvent::SaveStatus(
                    value
                        .get("error")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_owned(),
                )),
                // The morph data of an editor that opened before it (P4 V3).
                "morph_state" => value
                    .get("payload")
                    .filter(|payload| payload.is_object())
                    .cloned()
                    .map(HostEvent::MorphState)
                    .ok_or_else(|| {
                        SessionError::Protocol("morph_state needs an object payload".to_owned())
                    }),
                "state_snapshot" => Ok(HostEvent::StateSnapshot(
                    value.get("payload").cloned().unwrap_or(Value::Null),
                )),
                "history_update" => Ok(HostEvent::HistoryUpdate(
                    value.get("payload").cloned().unwrap_or(Value::Null),
                )),
                "theme_update" => {
                    self.translations.resolve_update(&mut value)?;
                    Ok(HostEvent::Theme(
                        value.get("payload").cloned().unwrap_or(Value::Null),
                    ))
                }
                "vertex_inspect_result" => Ok(HostEvent::VertexInspection {
                    request_id: required_u64(&value, "request_id")?,
                    ok: value.get("ok").and_then(Value::as_bool).unwrap_or(false),
                    payload: value.get("payload").cloned().unwrap_or(Value::Null),
                    error: value
                        .get("error")
                        .and_then(Value::as_str)
                        .unwrap_or_default()
                        .to_owned(),
                }),
                "transaction_result" | "command_result" | "finish_result" => {
                    let request_id = required_u64(&value, "request_id")?;
                    let base_revision = required_u64(&value, "base_revision")?;
                    let ok = value.get("ok").and_then(Value::as_bool).unwrap_or(false);
                    Ok(HostEvent::Result {
                        event: event.to_owned(),
                        request_id,
                        base_revision,
                        ok,
                        payload: value.get("payload").cloned().unwrap_or(Value::Null),
                        error: value
                            .get("error")
                            .and_then(Value::as_str)
                            .unwrap_or_default()
                            .to_owned(),
                    })
                }
                "cancel" | "cancelled" => Ok(HostEvent::Cancel(
                    value
                        .get("reason")
                        .and_then(Value::as_str)
                        .unwrap_or("CDMW cancelled the Rust session")
                        .to_owned(),
                )),
                "error" => Ok(HostEvent::Fatal(
                    value
                        .get("error")
                        .or_else(|| value.get("message"))
                        .and_then(Value::as_str)
                        .unwrap_or("CDMW reported a protocol error")
                        .to_owned(),
                )),
                "open_session" => Ok(HostEvent::Fatal(
                    "This Mesh Editor helper already has a session; each helper opens one."
                        .to_owned(),
                )),
                _ => Err(SessionError::Protocol(format!(
                    "host sent unsupported event {event}"
                ))),
            }
        })();
        result.unwrap_or_else(|error| HostEvent::Fatal(error.to_string()))
    }
}

pub(crate) fn check_preview_cancelled(cancelled: &dyn Fn() -> bool) -> Result<(), SessionError> {
    if cancelled() {
        Err(SessionError::InvalidPayload(
            "Preview load cancelled".into(),
        ))
    } else {
        Ok(())
    }
}

fn validate_manifest_for(
    manifest: &SessionManifest,
    expected_schema: &str,
    expected_protocol: &str,
    expected_backend: &str,
) -> Result<(), SessionError> {
    if manifest.schema != expected_schema
        || manifest.protocol != expected_protocol
        || manifest.renderer != RENDERER
        || manifest.edit_backend != expected_backend
    {
        return Err(SessionError::InvalidManifest(
            "schema, protocol, renderer, or edit backend does not match".to_owned(),
        ));
    }
    if manifest.session_id.trim().is_empty() || manifest.process_generation == 0 {
        return Err(SessionError::InvalidManifest(
            "session id and process generation are required".to_owned(),
        ));
    }
    if manifest.preview_core_geometry.is_some() || manifest.preview_core_material_graph.is_some() {
        if manifest.preview_core_geometry.is_some() && expected_schema != PREVIEW_PACKAGE_SCHEMA {
            return Err(SessionError::InvalidManifest(
                "Preview Core geometry is allowed only in read-only preview packages".to_owned(),
            ));
        }
        let graph_version = manifest
            .material_contract
            .get("graph_version")
            .and_then(Value::as_u64);
        if !graph_version
            .is_some_and(|version| (4..=PREVIEW_CORE_MATERIAL_GRAPH_VERSION).contains(&version))
            || manifest
                .preview_core_geometry
                .as_ref()
                .is_some_and(|geometry| {
                    Some(geometry.material_graph_version) != graph_version
                        || geometry.material_semantics_version
                            != PREVIEW_CORE_MATERIAL_SEMANTICS_VERSION
                })
            || manifest
                .material_contract
                .get("semantics_version")
                .and_then(Value::as_u64)
                != Some(PREVIEW_CORE_MATERIAL_SEMANTICS_VERSION)
        {
            return Err(SessionError::InvalidManifest(
                "Preview Core material contract must be graph v4 or v5 and semantics v10"
                    .to_owned(),
            ));
        }
        let conservation = manifest
            .material_contract
            .get("conservation")
            .ok_or_else(|| {
                SessionError::InvalidManifest(
                    "Preview Core material conservation report is missing".to_owned(),
                )
            })?;
        let declared = conservation
            .get("declared_parameter_count")
            .and_then(Value::as_u64);
        let transported = conservation
            .get("transported_parameter_count")
            .and_then(Value::as_u64);
        if conservation.get("conserved").and_then(Value::as_bool) != Some(true)
            || declared.is_none()
            || declared != transported
        {
            return Err(SessionError::InvalidManifest(
                "Preview Core material graph failed conservation".to_owned(),
            ));
        }
        let graph = manifest
            .preview_core_material_graph
            .as_ref()
            .ok_or_else(|| {
                SessionError::InvalidManifest(
                    "Preview Core material transport graph is missing".to_owned(),
                )
            })?;
        if let Some(geometry) = &manifest.preview_core_geometry {
            let owners = geometry
                .batches
                .iter()
                .enumerate()
                .map(|(index, batch)| ((0, index as u32), (batch.index, batch.material.as_str())))
                .collect();
            validate_preview_core_material_graph(manifest, graph, &owners, true)?;
        }
    }
    if let Some(reference) = manifest.effects_overlay_file.as_ref() {
        if expected_schema != PREVIEW_PACKAGE_SCHEMA {
            return Err(SessionError::InvalidManifest(
                "effects overlay file is allowed only in read-only preview packages".to_owned(),
            ));
        }
        validate_effects_overlay_reference(reference)?;
        let Some(scene) = manifest.state.get("preview_scene").and_then(Value::as_object) else {
            return Err(SessionError::InvalidManifest(
                "effects overlay file requires preview_scene state".to_owned(),
            ));
        };
        if scene.contains_key("effects_overlay") {
            return Err(SessionError::InvalidManifest(
                "effects overlay cannot be both inline and external".to_owned(),
            ));
        }
    }
    Ok(())
}

fn validate_effects_overlay_reference(reference: &FileReference) -> Result<(), SessionError> {
    if reference.path != "effects_overlay.json"
        || reference.data_type != "effects_overlay_json"
        || reference.content_type != "application/json"
        || reference.count != 1
        || reference.byte_length == 0
        || reference.byte_length > MAX_EFFECT_OVERLAY_BYTES
    {
        return Err(SessionError::InvalidManifest(
            "effects overlay file reference is invalid".to_owned(),
        ));
    }
    Ok(())
}

fn validate_document_material_graph(
    manifest: &SessionManifest,
    document: &MeshDocument,
) -> Result<(), SessionError> {
    if manifest.preview_core_geometry.is_none()
        && let Some(graph) = manifest.preview_core_material_graph.as_ref()
    {
        let mut owners = BTreeMap::new();
        let slots: BTreeMap<_, _> = manifest
            .material_presentations
            .iter()
            .map(|row| ((row.lod_index, row.material_index), row.material_slot_index))
            .collect();
        for (lod_index, lod) in document.lods.iter().enumerate() {
            for (material_index, submesh) in lod.submeshes.iter().enumerate() {
                let key = (lod_index as u32, material_index as u32);
                owners.insert(
                    key,
                    (
                        slots.get(&key).copied().unwrap_or(key.1),
                        submesh.material.as_str(),
                    ),
                );
            }
        }
        validate_preview_core_material_graph(manifest, graph, &owners, false)?;
    }
    Ok(())
}

/// The `live_textures` event: `textures` lists each shown source hash (lower case)
/// with the LOD 0 parts (material indices) that sample it.
pub(crate) fn live_textures_message(
    manifest: &SessionManifest,
    shown: &BTreeMap<String, BTreeSet<u32>>,
) -> Value {
    let textures = shown
        .iter()
        .map(|(source_sha256, parts)| json!({"source_sha256": source_sha256, "parts": parts}))
        .collect::<Vec<_>>();
    json!({
        "event": "live_textures", "protocol": PROTOCOL,
        "session_id": manifest.session_id,
        "process_generation": manifest.process_generation,
        "textures": textures,
    })
}

fn read_updated_materials(
    root: &Path,
    manifest: &SessionManifest,
    document: &MeshDocument,
) -> Result<
    (
        Vec<CdmwTextureResource>,
        Vec<cdmw_render_wgpu::MaterialLayerSet>,
    ),
    SessionError,
> {
    validate_manifest_for(manifest, PACKAGE_SCHEMA, PROTOCOL, EDIT_BACKEND)?;
    validate_document_material_graph(manifest, document)?;
    let no_resident = HashMap::new();
    let mut sources = prefetch_texture_sources(root, manifest, &|| false, &no_resident, false)?;
    let mut total: u64 = sources
        .values()
        .fold(0_u64, |acc, bytes| acc.saturating_add(bytes.len() as u64));
    let mut read = |reference: &FileReference| -> Result<Arc<[u8]>, SessionError> {
        let key = serde_json::to_vec(reference)?;
        if let Some(bytes) = sources.get(&key) {
            return Ok(Arc::clone(bytes));
        }
        let bytes: Arc<[u8]> = Arc::from(read_binary_reference(root, reference)?);
        total = total.saturating_add(bytes.len() as u64);
        if total > MAX_TEXTURE_TOTAL_BYTES {
            return Err(SessionError::InvalidPayload(
                "verified texture sources exceed the 512 MiB limit".into(),
            ));
        }
        sources.insert(key, Arc::clone(&bytes));
        Ok(bytes)
    };
    let mut textures = read_texture_resources_with(manifest, document, &mut read)?;
    let layers = if let Some(graph) = &manifest.preview_core_material_graph {
        crate::preview_gpu_layers::prepare_arc(
            graph,
            &manifest.material_presentations,
            document,
            &mut textures,
            graph.quality == "full" && crate::preview_gpu_layers::supported(),
            std::env::var("CDMW_PREVIEW_DRAW_GRIME").is_ok_and(|value| value == "1"),
            &mut read,
            &|| false,
        )?
        .1
    } else {
        Vec::new()
    };
    Ok((textures, layers))
}

fn validate_preview_core_material_graph(
    manifest: &SessionManifest,
    graph: &PreviewCoreMaterialGraph,
    owners: &BTreeMap<(u32, u32), (u32, &str)>,
    require_complete: bool,
) -> Result<(), SessionError> {
    let quality_is_full = graph.quality == "full";
    if graph.schema_version != PREVIEW_CORE_TRANSPORT_GRAPH_SCHEMA
        || !(4..=PREVIEW_CORE_MATERIAL_GRAPH_VERSION).contains(&graph.graph_version)
        || manifest
            .material_contract
            .get("graph_version")
            .and_then(Value::as_u64)
            != Some(graph.graph_version)
        || graph.semantics_version != PREVIEW_CORE_MATERIAL_SEMANTICS_VERSION
        || !matches!(graph.quality.as_str(), "direct" | "full")
        || graph.resources_included != quality_is_full
        || graph.materials.is_empty()
        || graph.materials.len() > MAX_PREVIEW_CORE_BATCHES
        || (require_complete && graph.materials.len() != owners.len())
        || graph.materials.len() > owners.len()
        || graph.copied_resource_count > graph.unique_resource_count
    {
        return Err(SessionError::InvalidManifest(
            "Preview Core material transport graph contract does not match".to_owned(),
        ));
    }

    let mut resource_shas = BTreeMap::<String, u64>::new();
    let mut resource_paths = BTreeMap::<String, String>::new();
    for texture in &manifest.textures {
        validate_material_graph_file_reference(
            &texture.file,
            &mut resource_shas,
            &mut resource_paths,
        )?;
    }
    let mut material_indices = BTreeSet::new();
    let mut source_edges = 0_u64;
    for material in &graph.materials {
        let owner = (material.lod_index, material.material_index);
        let Some((slot, name)) = owners.get(&owner) else {
            return Err(SessionError::InvalidManifest(
                "Preview Core material graph index is outside the geometry".to_owned(),
            ));
        };
        if !material_indices.insert(owner)
            || material.material_slot_index != *slot
            || material.material_name != *name
            || material.material_name.trim().is_empty()
            || material.material_name.len() > 256
            || material.authoring_channels > 3
            || material.layers.is_empty()
            || material.layers.len() > MAX_PREVIEW_CORE_MATERIAL_LAYERS
            || material.layers[0].layer_role != "base"
            || material
                .base_color
                .iter()
                .any(|value| !value.is_finite() || !(0.0..=1.0).contains(value))
        {
            return Err(SessionError::InvalidManifest(
                "Preview Core material graph ownership or base contract is invalid".to_owned(),
            ));
        }
        let mut base_count = 0_usize;
        for layer in &material.layers {
            if layer.layer_role == "base" {
                base_count += 1;
            }
            if !matches!(
                layer.layer_role.as_str(),
                "base"
                    | "detail"
                    | "grime"
                    | "damage"
                    | "layer"
                    | "dye"
                    | "overlay"
                    | "skin_detail"
                    | "cloth_detail"
                    | "color_seed"
            ) || !matches!(layer.mask_channel.as_str(), "" | "r" | "g" | "b" | "a")
                || layer.owner_wrapper_item_id.len() > 64
                || usize::try_from(layer.material_wrapper_index)
                    .map_or(true, |index| index >= MAX_PREVIEW_CORE_BATCHES)
                || layer.source_parameter.len() > 128
                || layer.mask_parameter.len() > 128
                || layer.shader_family.len() > 128
                || layer.shader_rule.len() > 128
                || layer.evidence_grade.len() > 64
                || layer
                    .sampling_transform()
                    .iter()
                    .any(|value| !value.is_finite() || value.abs() > 1_000_000.0)
                || layer.blend_flags.is_some_and(|value| value > 15)
                || layer.blend_surface.is_some_and(|values| {
                    values
                        .iter()
                        .any(|value| !value.is_finite() || value.abs() > 4.0)
                })
                || layer
                    .grime_blend
                    .is_some_and(|bytes| bytes.iter().any(|value| *value > 255))
                || layer
                    .scratch
                    .is_some_and(|bytes| bytes.iter().any(|value| *value > 255))
                || layer.scratch_tint.is_some_and(|tint| {
                    tint.iter()
                        .any(|value| !value.is_finite() || !(0.0..=1.0).contains(value))
                })
                || layer
                    .blend_opacity
                    .is_some_and(|value| !value.is_finite() || !(0.0..=1.0).contains(&value))
                || [
                    layer.weight,
                    layer.detail_scale,
                    layer.roughness_hint,
                    layer.metalness_hint,
                    layer.specular_hint,
                    layer.height_scale_hint,
                ]
                .iter()
                .chain(layer.tint.iter())
                .any(|value| !value.is_finite() || !(0.0..=1.0).contains(value))
            {
                return Err(SessionError::InvalidManifest(
                    "Preview Core material layer semantics are invalid".to_owned(),
                ));
            }
            let mut layer_has_source = false;
            for (role, declared, archive_path, reference) in layer.resources() {
                if declared {
                    source_edges = source_edges.saturating_add(1);
                    layer_has_source = true;
                    if archive_path.trim().is_empty()
                        || archive_path.contains('\\')
                        || archive_path.split('/').any(|part| part == "..")
                        || (quality_is_full && reference.is_none())
                        || (!quality_is_full && reference.is_some())
                    {
                        return Err(SessionError::InvalidManifest(format!(
                            "Preview Core {role} layer resource identity is invalid"
                        )));
                    }
                } else if reference.is_some() {
                    return Err(SessionError::InvalidManifest(format!(
                        "Preview Core {role} layer resource was not declared"
                    )));
                }
                if let Some(reference) = reference {
                    validate_material_graph_file_reference(
                        reference,
                        &mut resource_shas,
                        &mut resource_paths,
                    )?;
                }
            }
            if layer_has_source && layer.owner_wrapper_item_id.trim().is_empty() {
                return Err(SessionError::InvalidManifest(
                    "Preview Core material layer lost its wrapper owner".to_owned(),
                ));
            }
            if layer.layer_role != "base"
                && layer.diffuse_declared
                && layer.source_parameter.trim().is_empty()
            {
                return Err(SessionError::InvalidManifest(
                    "Preview Core visible material layer lost its source parameter".to_owned(),
                ));
            }
        }
        if base_count != 1 {
            return Err(SessionError::InvalidManifest(
                "Preview Core material graph must contain exactly one neutral/base layer"
                    .to_owned(),
            ));
        }
    }
    let unique_bytes = resource_shas
        .values()
        .try_fold(0_u64, |total, length| total.checked_add(*length))
        .ok_or_else(|| {
            SessionError::InvalidManifest(
                "Preview Core material resource byte count overflowed".to_owned(),
            )
        })?;
    if source_edges != graph.source_edge_count
        || u64::try_from(resource_shas.len()).ok() != Some(graph.unique_resource_count)
        || unique_bytes != graph.unique_resource_bytes
        || unique_bytes > MAX_TEXTURE_TOTAL_BYTES
    {
        return Err(SessionError::InvalidManifest(
            "Preview Core material resource conservation does not match".to_owned(),
        ));
    }
    Ok(())
}

fn validate_material_graph_file_reference(
    reference: &FileReference,
    shas: &mut BTreeMap<String, u64>,
    paths: &mut BTreeMap<String, String>,
) -> Result<(), SessionError> {
    let sha = reference.sha256.trim().to_ascii_uppercase();
    if reference.data_type != "dds_texture"
        || reference.content_type != "image/vnd-ms.dds"
        || reference.count != 1
        || reference.byte_length == 0
        || sha.len() != 64
        || !sha.bytes().all(|byte| byte.is_ascii_hexdigit())
        || !is_owned_texture_filename(&reference.path)
    {
        return Err(SessionError::InvalidManifest(
            "Preview Core material DDS reference is invalid".to_owned(),
        ));
    }
    if shas
        .insert(sha.clone(), reference.byte_length)
        .is_some_and(|length| length != reference.byte_length)
        || paths
            .insert(reference.path.clone(), sha.clone())
            .is_some_and(|existing| existing != sha)
    {
        return Err(SessionError::InvalidManifest(
            "Preview Core material DDS reference identity conflicts".to_owned(),
        ));
    }
    Ok(())
}

fn manifest_source_lod_index(manifest: &SessionManifest) -> Result<usize, SessionError> {
    let Some(value) = manifest.source.get("lod_index") else {
        return Ok(0);
    };
    let raw = value.as_u64().ok_or_else(|| {
        SessionError::InvalidManifest("source.lod_index must be a non-negative integer".to_owned())
    })?;
    usize::try_from(raw).map_err(|_| {
        SessionError::InvalidManifest("source.lod_index exceeds this platform".to_owned())
    })
}

fn validate_document(document: &MeshDocument) -> Result<(), SessionError> {
    if document.lods.is_empty() || document.lods.iter().all(|lod| lod.submeshes.is_empty()) {
        return Err(SessionError::InvalidPayload(
            "mesh document is empty".to_owned(),
        ));
    }
    for submesh in document.lods.iter().flat_map(|lod| &lod.submeshes) {
        // A deleted authoring Part remains a slot so Undo/Redo, materials and
        // source mappings do not shift. Asset parsing/export keep their guards.
        if document.parser == PACKAGE_SCHEMA
            && submesh.positions.is_empty()
            && submesh.indices.is_empty()
            && submesh.normals.is_empty()
            && submesh.uvs.is_empty()
            && submesh.source_vertex_indices.is_empty()
            && submesh.shader_masks.is_empty()
        {
            continue;
        }
        submesh
            .validate()
            .map_err(|error| SessionError::InvalidPayload(error.to_string()))?;
    }
    Ok(())
}

fn material_category_code(category: &str) -> Option<u32> {
    match category {
        "generic" => Some(0),
        "metal" => Some(1),
        "leather" => Some(2),
        "wood" => Some(3),
        "cloth" => Some(4),
        "skin" => Some(5),
        "hair" => Some(6),
        "glass" => Some(7),
        "gem" => Some(8),
        "stone" => Some(9),
        "eye" => Some(10),
        "tooth" => Some(11),
        "bone" => Some(12),
        "organic" => Some(13),
        "foliage" => Some(14),
        _ => None,
    }
}

fn validate_optional_factor(
    value: Option<f32>,
    minimum: f32,
    maximum: f32,
    label: &str,
) -> Result<(), SessionError> {
    if value.is_some_and(|number| !number.is_finite() || number < minimum || number > maximum) {
        return Err(SessionError::InvalidManifest(format!(
            "material {label} is outside {minimum}..={maximum}"
        )));
    }
    Ok(())
}

fn validate_surface_profile(
    profile: &SessionSurfaceProfile,
    row: &SessionMaterialPresentation,
) -> Result<(), SessionError> {
    if profile.family != row.material_category || profile.family_code != row.category_code {
        return Err(SessionError::InvalidManifest(
            "surface-profile family does not match its material category".to_owned(),
        ));
    }
    if !profile.confidence.is_finite()
        || !(0.0..=1.0).contains(&profile.confidence)
        || (profile.confidence - row.category_confidence).abs() > f32::EPSILON
    {
        return Err(SessionError::InvalidManifest(
            "surface-profile confidence does not match its category".to_owned(),
        ));
    }
    if !matches!(
        profile.finish.as_str(),
        "unspecified" | "polished" | "satin" | "matte" | "rough"
    ) {
        return Err(SessionError::InvalidManifest(
            "surface-profile finish is invalid".to_owned(),
        ));
    }
    if !matches!(
        profile.structure.as_str(),
        "unspecified"
            | "smooth"
            | "woven"
            | "fibrous"
            | "grained"
            | "porous"
            | "crystalline"
            | "shell"
    ) {
        return Err(SessionError::InvalidManifest(
            "surface-profile structure is invalid".to_owned(),
        ));
    }
    if !matches!(
        profile.coating.as_str(),
        "none" | "painted" | "lacquered" | "clearcoat"
    ) {
        return Err(SessionError::InvalidManifest(
            "surface-profile coating is invalid".to_owned(),
        ));
    }
    if profile.evidence.trim().is_empty()
        || profile.evidence.len() > 1024
        || profile.evidence.chars().any(char::is_control)
    {
        return Err(SessionError::InvalidManifest(
            "surface-profile evidence is missing or invalid".to_owned(),
        ));
    }
    for (name, value) in [
        ("roughness", profile.fallbacks.roughness),
        ("metalness", profile.fallbacks.metalness),
        ("specular", profile.fallbacks.specular),
        ("height scale", profile.fallbacks.height_scale),
        ("anisotropy", profile.fallbacks.anisotropy),
    ] {
        validate_optional_factor(Some(value), 0.0, 1.0, &format!("surface-profile {name}"))?;
    }
    for (name, authored, fallback_applied) in [
        (
            "roughness",
            profile.authored.roughness,
            profile.fallback_applied.roughness,
        ),
        (
            "metalness",
            profile.authored.metalness,
            profile.fallback_applied.metalness,
        ),
        (
            "specular",
            profile.authored.specular,
            profile.fallback_applied.specular,
        ),
        (
            "height scale",
            profile.authored.height_scale,
            profile.fallback_applied.height_scale,
        ),
        (
            "anisotropy",
            profile.authored.anisotropy,
            profile.fallback_applied.anisotropy,
        ),
    ] {
        if authored && fallback_applied {
            return Err(SessionError::InvalidManifest(format!(
                "surface-profile fallback {name} overrides authored data"
            )));
        }
    }
    if profile.fallbacks.height_scale != 0.0 || profile.fallback_applied.height_scale {
        return Err(SessionError::InvalidManifest(
            "surface-profile height scale exceeds profile fallback authority".to_owned(),
        ));
    }
    if profile.fallback_applied.anisotropy
        && profile.fallbacks.anisotropy > 0.0
        && !row.hair_anisotropy
    {
        return Err(SessionError::InvalidManifest(
            "surface-profile anisotropy was not enabled for rendering".to_owned(),
        ));
    }
    Ok(())
}

fn validate_material_presentations(
    manifest: &SessionManifest,
    document: &MeshDocument,
) -> Result<(), SessionError> {
    let maximum_owned_rows = document
        .lods
        .iter()
        .try_fold(0_usize, |total, lod| total.checked_add(lod.submeshes.len()))
        .ok_or_else(|| {
            SessionError::InvalidManifest(
                "material presentation ownership exceeds this platform".to_owned(),
            )
        })?
        .min(MAX_MATERIAL_PRESENTATIONS);
    if manifest.material_presentations.len() > maximum_owned_rows {
        return Err(SessionError::InvalidManifest(
            "the session contains too many material presentation rows".to_owned(),
        ));
    }
    let mut owners = BTreeSet::new();
    for row in &manifest.material_presentations {
        let lod_index = usize::try_from(row.lod_index).map_err(|_| {
            SessionError::InvalidManifest(
                "material presentation LOD index exceeds this platform".to_owned(),
            )
        })?;
        let material_index = usize::try_from(row.material_index).map_err(|_| {
            SessionError::InvalidManifest(
                "material presentation index exceeds this platform".to_owned(),
            )
        })?;
        if document
            .lods
            .get(lod_index)
            .is_none_or(|lod| material_index >= lod.submeshes.len())
        {
            return Err(SessionError::InvalidManifest(format!(
                "LOD{} material presentation contains invalid material {}",
                row.lod_index, row.material_index
            )));
        }
        if !owners.insert((row.lod_index, row.material_index)) {
            return Err(SessionError::InvalidManifest(format!(
                "LOD{} material {} has duplicate presentation rows",
                row.lod_index, row.material_index
            )));
        }
        let Some(expected_category_code) = material_category_code(&row.material_category) else {
            return Err(SessionError::InvalidManifest(format!(
                "material category {:?} is not canonical",
                row.material_category
            )));
        };
        if row.category_code != expected_category_code {
            return Err(SessionError::InvalidManifest(format!(
                "material category {} does not match code {}",
                row.material_category, row.category_code
            )));
        }
        if !row.category_confidence.is_finite() || !(0.0..=1.0).contains(&row.category_confidence) {
            return Err(SessionError::InvalidManifest(
                "material category confidence is outside 0..=1".to_owned(),
            ));
        }
        if let Some(profile) = &row.surface_profile {
            validate_surface_profile(profile, row)?;
        }
        let shader_family = row.shader_family.trim();
        if shader_family.is_empty()
            || shader_family.len() > 64
            || shader_family.chars().any(char::is_control)
        {
            return Err(SessionError::InvalidManifest(
                "material shader family is missing or invalid".to_owned(),
            ));
        }
        let expected_normal_y_inverted = match row.normal_y_policy.as_str() {
            "preserve" => false,
            "invert_green_for_directx" => true,
            _ => {
                return Err(SessionError::InvalidManifest(format!(
                    "material normal-Y policy {:?} is invalid",
                    row.normal_y_policy
                )));
            }
        };
        if row.normal_y_inverted != expected_normal_y_inverted {
            return Err(SessionError::InvalidManifest(
                "material normal-Y flag does not match its policy".to_owned(),
            ));
        }
        if !matches!(row.alpha_mode.as_str(), "opaque" | "cutout" | "blend") {
            return Err(SessionError::InvalidManifest(format!(
                "material alpha mode {:?} is invalid",
                row.alpha_mode
            )));
        }
        validate_optional_factor(row.alpha_cutoff, 0.0, 1.0, "alpha cutoff")?;
        validate_optional_factor(row.opacity, 0.0, 1.0, "opacity")?;
        if let Some(values) = row.translucency {
            validate_optional_factor(Some(values[0]), 0.0, 1.0, "translucency thickness")?;
            validate_optional_factor(Some(values[1]), 0.0, 1.0, "translucency extinction")?;
        }
        if let Some(values) = row.translucency_surface {
            validate_optional_factor(values[0], 0.0, 1.0, "translucent surface roughness")?;
            validate_optional_factor(values[1], 0.0, 1.0, "translucent surface metallic")?;
        }
        validate_optional_factor(row.roughness, 0.0, 1.0, "roughness")?;
        validate_optional_factor(row.metalness, 0.0, 1.0, "metalness")?;
        validate_optional_factor(row.specular, 0.0, 1.0, "specular")?;
        validate_optional_factor(row.emissive_intensity, 0.0, 32.0, "emissive intensity")?;
        if let Some(v) = row.emission_reveal {
            validate_optional_factor(Some(v[0]), 0.0, 1.0, "RGB glow reveal")?;
            validate_optional_factor(Some(v[1]), 0.001, 1.0, "RGB glow softness")?;
            if !(v[2] == 0.0 || v[2] == 1.0) || !(v[3] == -1.0 || (0.0..=1.0).contains(&v[3])) {
                return Err(SessionError::InvalidManifest(
                    "Invalid RGB glow reveal".to_owned(),
                ));
            }
        }
        if let Some(values) = row.emission_animation {
            for (value, max) in values.into_iter().zip([10.0, 10.0, 10.0, 1.0]) {
                validate_optional_factor(Some(value), 0.0, max, "emission animation")?;
            }
        }
        validate_optional_factor(row.height_scale, 0.0, 1.0, "height scale")?;
        validate_optional_factor(row.base_tint_strength, 0.0, 1.0, "base tint strength")?;
        if let Some(color) = row.glow_surface_color {
            for component in color {
                validate_optional_factor(Some(component), 0.0, 1.0, "glow surface color")?;
            }
        }
        validate_optional_factor(row.skin_detail_scale, 0.001, 1.0, "skin detail scale")?;
        validate_optional_factor(row.skin_detail_opacity, 0.0, 1.0, "skin detail opacity")?;
        if row.emissive_color.is_some_and(|color| {
            color
                .into_iter()
                .any(|component| !component.is_finite() || !(0.0..=2.0).contains(&component))
        }) {
            return Err(SessionError::InvalidManifest(
                "material emissive color is outside 0..=2".to_owned(),
            ));
        }
        if row.texture_tint.is_some_and(|color| {
            color
                .into_iter()
                .any(|component| !component.is_finite() || !(0.0..=2.0).contains(&component))
        }) {
            return Err(SessionError::InvalidManifest(
                "material texture tint is outside 0..=2".to_owned(),
            ));
        }
    }
    Ok(())
}

fn preview_core_f32(record: &[u8], offset: usize) -> f32 {
    let mut bytes = [0_u8; std::mem::size_of::<f32>()];
    bytes.copy_from_slice(&record[offset..offset + std::mem::size_of::<f32>()]);
    f32::from_le_bytes(bytes)
}

fn preview_core_i32(record: &[u8], offset: usize) -> i32 {
    let mut bytes = [0_u8; std::mem::size_of::<i32>()];
    bytes.copy_from_slice(&record[offset..offset + std::mem::size_of::<i32>()]);
    i32::from_le_bytes(bytes)
}

fn is_owned_preview_core_filename(value: &str, role: &str) -> bool {
    let Some(stem) = value.strip_suffix(".bin") else {
        return false;
    };
    let mut parts = stem.split('-');
    matches!(parts.next(), Some("preview"))
        && parts.next() == Some(role)
        && parts.next().is_some_and(|index| {
            index.len() == 4 && index.bytes().all(|byte| byte.is_ascii_digit())
        })
        && parts.next().is_some_and(|hash| {
            hash.len() == 12 && hash.bytes().all(|byte| byte.is_ascii_hexdigit())
        })
        && parts.next().is_none()
}

fn read_preview_core_reference(
    root: &Path,
    reference: &FileReference,
    role: &str,
    data_type: &str,
    element_count: u64,
    element_bytes: usize,
) -> Result<Vec<u8>, SessionError> {
    let expected_length = element_count
        .checked_mul(u64::try_from(element_bytes).map_err(|_| {
            SessionError::InvalidPayload(
                "Preview Core element size exceeds this platform".to_owned(),
            )
        })?)
        .ok_or_else(|| {
            SessionError::InvalidPayload("Preview Core payload size overflowed".to_owned())
        })?;
    if reference.content_type != "application/octet-stream"
        || reference.data_type != data_type
        || reference.count != element_count
        || reference.byte_length != expected_length
        || !is_owned_preview_core_filename(&reference.path, role)
    {
        return Err(SessionError::InvalidPayload(format!(
            "Preview Core {role} reference does not match its binary contract"
        )));
    }
    let relative = Path::new(&reference.path);
    let mut components = relative.components();
    if !matches!(components.next(), Some(Component::Normal(_))) || components.next().is_some() {
        return Err(SessionError::InvalidPayload(format!(
            "Preview Core {role} path must be one owned filename"
        )));
    }
    let candidate = fs::canonicalize(root.join(relative))?;
    if candidate.parent() != Some(root) || !candidate.is_file() {
        return Err(SessionError::InvalidPayload(format!(
            "Preview Core {role} path escaped the session root"
        )));
    }
    let metadata = candidate.metadata()?;
    if metadata.len() != expected_length || metadata.len() > MAX_PAYLOAD_BYTES {
        return Err(SessionError::InvalidPayload(format!(
            "Preview Core {role} size does not match"
        )));
    }
    let bytes = read_limited(&candidate, MAX_PAYLOAD_BYTES)?;
    if !sha256_matches_once(&candidate, &metadata, &bytes, &reference.sha256) {
        return Err(SessionError::InvalidPayload(format!(
            "Preview Core {role} SHA-256 does not match"
        )));
    }
    Ok(bytes)
}

fn decode_preview_core_document(
    root: &Path,
    geometry: &PreviewCoreGeometry,
) -> Result<MeshDocument, SessionError> {
    if geometry.schema_version < 8
        || geometry.batches.is_empty()
        || geometry.batches.len() > MAX_PREVIEW_CORE_BATCHES
        || geometry
            .normalization_center
            .into_iter()
            .any(|component| !component.is_finite())
        || !geometry.normalization_scale.is_finite()
        || geometry.normalization_scale.abs() <= 1.0e-12
    {
        return Err(SessionError::InvalidManifest(
            "Preview Core geometry metadata is invalid".to_owned(),
        ));
    }
    let format = match geometry.format.trim().to_ascii_lowercase().as_str() {
        "pac" => MeshFormat::Pac,
        "pam" => MeshFormat::Pam,
        "pamlod" => MeshFormat::Pamlod,
        _ => {
            return Err(SessionError::InvalidManifest(
                "Preview Core geometry format is unsupported".to_owned(),
            ));
        }
    };
    let mut total_vertices = 0_usize;
    let mut owned_paths = BTreeSet::new();
    let mut batch_indices = BTreeSet::new();
    let mut fingerprint = Sha256::new();
    for batch in &geometry.batches {
        let vertex_count = usize::try_from(batch.vertex_count).map_err(|_| {
            SessionError::InvalidPayload(
                "Preview Core vertex count exceeds this platform".to_owned(),
            )
        })?;
        total_vertices = total_vertices.checked_add(vertex_count).ok_or_else(|| {
            SessionError::InvalidPayload("Preview Core vertex count overflowed".to_owned())
        })?;
        if vertex_count == 0
            || !vertex_count.is_multiple_of(3)
            || total_vertices > MAX_PREVIEW_CORE_VERTICES
            || !batch_indices.insert(batch.index)
            || !owned_paths.insert(batch.vertices.path.as_str())
        {
            return Err(SessionError::InvalidPayload(
                "Preview Core batch geometry is invalid or duplicated".to_owned(),
            ));
        }
        if let Some(reference) = &batch.identity
            && !owned_paths.insert(reference.path.as_str())
        {
            return Err(SessionError::InvalidPayload(
                "Preview Core identity payload is duplicated".to_owned(),
            ));
        }
        fingerprint.update(batch.vertices.sha256.trim().to_ascii_uppercase().as_bytes());
        if let Some(reference) = &batch.identity {
            fingerprint.update(reference.sha256.trim().to_ascii_uppercase().as_bytes());
        }
    }
    let decode_batch = |batch: &PreviewCoreGeometryBatch| -> Result<Submesh, SessionError> {
        let vertex_count = usize::try_from(batch.vertex_count).map_err(|_| {
            SessionError::InvalidPayload(
                "Preview Core vertex count exceeds this platform".to_owned(),
            )
        })?;
        let vertices = read_preview_core_reference(
            root,
            &batch.vertices,
            "geometry",
            "preview_core_vertices_f32x23_le",
            batch.vertex_count,
            PREVIEW_CORE_VERTEX_BYTES,
        )?;
        let identities = if let Some(reference) = &batch.identity {
            Some(read_preview_core_reference(
                root,
                reference,
                "identity",
                "preview_core_identity_i32x2_le",
                batch.vertex_count,
                PREVIEW_CORE_IDENTITY_BYTES,
            )?)
        } else {
            None
        };
        let mut positions = Vec::with_capacity(vertex_count);
        let mut normals = Vec::with_capacity(vertex_count);
        let mut uvs = Vec::with_capacity(vertex_count);
        let mut tangents = Vec::with_capacity(vertex_count);
        let mut has_authored_tangents = false;
        let mut indices = Vec::with_capacity(vertex_count);
        let mut source_vertex_indices = Vec::with_capacity(vertex_count);
        for (index, record) in vertices.chunks_exact(PREVIEW_CORE_VERTEX_BYTES).enumerate() {
            positions.push([
                preview_core_f32(record, 0) / geometry.normalization_scale
                    + geometry.normalization_center[0],
                preview_core_f32(record, 4) / geometry.normalization_scale
                    + geometry.normalization_center[1],
                preview_core_f32(record, 8) / geometry.normalization_scale
                    + geometry.normalization_center[2],
            ]);
            let normal_arr = [
                preview_core_f32(record, 12),
                preview_core_f32(record, 16),
                preview_core_f32(record, 20),
            ];
            normals.push(normal_arr);
            uvs.push([preview_core_f32(record, 36), preview_core_f32(record, 40)]);
            let tangent_vec = glam::Vec3::new(
                preview_core_f32(record, 44),
                preview_core_f32(record, 48),
                preview_core_f32(record, 52),
            );
            let bitangent_vec = glam::Vec3::new(
                preview_core_f32(record, 56),
                preview_core_f32(record, 60),
                preview_core_f32(record, 64),
            );
            let normal_vec = glam::Vec3::from_array(normal_arr).normalize_or(glam::Vec3::Y);
            if tangent_vec.is_finite()
                && bitangent_vec.is_finite()
                && tangent_vec.length_squared() > 1.0e-8
                && bitangent_vec.length_squared() > 1.0e-8
            {
                let handedness = if normal_vec.cross(tangent_vec).dot(bitangent_vec) < 0.0 {
                    -1.0
                } else {
                    1.0
                };
                has_authored_tangents = true;
                tangents.push([tangent_vec.x, tangent_vec.y, tangent_vec.z, handedness]);
            } else {
                tangents.push([0.0; 4]);
            }
            indices.push(u32::try_from(index).map_err(|_| {
                SessionError::InvalidPayload(
                    "Preview Core local vertex index exceeds u32".to_owned(),
                )
            })?);
            let source_index = if let Some(identity_bytes) = &identities {
                let offset = index * PREVIEW_CORE_IDENTITY_BYTES;
                preview_core_i32(
                    &identity_bytes[offset..offset + PREVIEW_CORE_IDENTITY_BYTES],
                    std::mem::size_of::<i32>(),
                )
            } else {
                i32::try_from(index).map_err(|_| {
                    SessionError::InvalidPayload(
                        "Preview Core source vertex index exceeds i32".to_owned(),
                    )
                })?
            };
            source_vertex_indices.push(source_index);
        }
        if !has_authored_tangents {
            tangents.clear();
        }
        Ok(Submesh {
            name: batch.name.clone(),
            material: batch.material.clone(),
            positions,
            normals,
            uvs,
            indices,
            shader_masks: Vec::new(),
            tangents,
            source_vertex_indices,
            source_range: SourceRange {
                offset: 0,
                length: batch.vertices.byte_length,
            },
            vertex_stride: u32::try_from(PREVIEW_CORE_VERTEX_BYTES).map_err(|_| {
                SessionError::InvalidPayload("Preview Core vertex stride exceeds u32".to_owned())
            })?,
            layout: "preview_core_f32x23_le".to_owned(),
        })
    };
    let submeshes: Vec<Submesh> = if geometry.batches.len() <= 1 {
        geometry
            .batches
            .iter()
            .map(decode_batch)
            .collect::<Result<Vec<_>, _>>()?
    } else {
        let worker_count = geometry.batches.len().min(4);
        let next_index = std::sync::atomic::AtomicUsize::new(0);
        let results: Vec<Mutex<Option<Result<Submesh, SessionError>>>> =
            (0..geometry.batches.len())
                .map(|_| Mutex::new(None))
                .collect();
        thread::scope(|scope| {
            for _ in 0..worker_count {
                scope.spawn(|| {
                    loop {
                        let idx = next_index.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                        if idx >= geometry.batches.len() {
                            break;
                        }
                        let decoded = decode_batch(&geometry.batches[idx]);
                        if let Ok(mut slot) = results[idx].lock() {
                            *slot = Some(decoded);
                        }
                    }
                });
            }
        });
        let mut out = Vec::with_capacity(geometry.batches.len());
        for slot in results {
            let item = slot
                .into_inner()
                .ok()
                .and_then(|value| value)
                .ok_or_else(|| {
                    SessionError::InvalidPayload(
                        "Preview Core batch decode worker failed".to_owned(),
                    )
                })??;
            out.push(item);
        }
        out
    };
    let structural_fingerprint = format!("{:X}", fingerprint.finalize());
    Ok(MeshDocument {
        format,
        source_sha256: geometry.source_sha256.trim().to_ascii_uppercase(),
        parser: "cdmw_preview_core_direct_v1".to_owned(),
        lod_count_reported: 1,
        lods: vec![MeshLod {
            level: 0,
            submeshes,
        }],
        warnings: Vec::new(),
        structural_fingerprint,
    })
}

fn read_document_reference(
    root: &Path,
    reference: &FileReference,
) -> Result<MeshDocument, SessionError> {
    if reference.data_type == mesh_document_binary::DATA_TYPE {
        let bytes = read_mesh_document_binary_reference(root, reference, false)?;
        mesh_document_binary::decode(&bytes, reference.count)
    } else {
        let document = serde_json::from_slice(&read_json_reference(root, reference)?)?;
        validate_document(&document)?;
        Ok(document)
    }
}

fn is_owned_mesh_document_binary_filename(name: &str) -> bool {
    if name == "document.bin" {
        return true;
    }
    let Some(stem) = name.strip_suffix(".bin") else {
        return false;
    };
    let mut parts = stem.split('-');
    matches!(parts.next(), Some("state"))
        && parts.next().is_some_and(|revision| {
            !revision.is_empty() && revision.bytes().all(|byte| byte.is_ascii_digit())
        })
        && parts.next().is_some_and(|token| {
            token.len() == 10
                && token
                    .bytes()
                    .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        })
        && parts.next().is_none()
}

fn read_mesh_document_binary_reference(
    root: &Path,
    reference: &FileReference,
    reference_piece: bool,
) -> Result<Vec<u8>, SessionError> {
    use std::io::Read;
    if reference.content_type != "application/octet-stream"
        || reference.data_type != mesh_document_binary::DATA_TYPE
        || reference.count == 0
        || reference.byte_length > MAX_PAYLOAD_BYTES
        || reference.byte_length < 17
    {
        return Err(SessionError::InvalidPayload(
            "binary mesh reference type, count, or size is invalid".into(),
        ));
    }
    let relative = Path::new(&reference.path);
    let mut components = relative.components();
    if !matches!(components.next(), Some(Component::Normal(_)))
        || components.next().is_some()
        || !(is_owned_mesh_document_binary_filename(&reference.path)
            || (reference_piece
                && ((1..=32).any(|index| reference.path == format!("reference-{index:02}.bin"))
                    || (1..=33)
                        .any(|index| reference.path == format!("companion-{index:02}.bin")))))
    {
        return Err(SessionError::InvalidPayload(
            "binary mesh path must be one owned document filename".into(),
        ));
    }
    let candidate = fs::canonicalize(root.join(relative))?;
    if candidate.parent() != Some(root) || !candidate.is_file() {
        return Err(SessionError::InvalidPayload(
            "binary mesh path escaped the session root".into(),
        ));
    }
    let file = fs::File::open(&candidate)?;
    let metadata = file.metadata()?;
    if metadata.len() != reference.byte_length {
        return Err(SessionError::InvalidPayload(
            "binary mesh reference size does not match".into(),
        ));
    }
    // Bound the read itself as well as the pre-read metadata check.
    let mut bytes = Vec::new();
    bytes
        .try_reserve_exact(reference.byte_length as usize)
        .map_err(|_| {
            SessionError::InvalidPayload("binary mesh payload exceeds available memory".into())
        })?;
    file.take(reference.byte_length + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() as u64 != reference.byte_length
        || !sha256_matches_once(&candidate, &metadata, &bytes, &reference.sha256)
    {
        return Err(SessionError::InvalidPayload(
            "binary mesh reference size or SHA-256 does not match".into(),
        ));
    }
    Ok(bytes)
}

fn read_effects_overlay_reference(
    root: &Path,
    reference: &FileReference,
) -> Result<Value, SessionError> {
    validate_effects_overlay_reference(reference)?;
    let bytes = read_json_reference(root, reference)?;
    if bytes.len() as u64 > MAX_EFFECT_OVERLAY_BYTES {
        return Err(SessionError::InvalidPayload(
            "effects overlay exceeds its size limit".to_owned(),
        ));
    }
    let overlay: Value = serde_json::from_slice(&bytes)?;
    if !overlay.is_object() {
        return Err(SessionError::InvalidPayload(
            "effects overlay must be a JSON object".to_owned(),
        ));
    }
    Ok(overlay)
}

fn read_json_reference(root: &Path, reference: &FileReference) -> Result<Vec<u8>, SessionError> {
    read_json_reference_counting(root, reference, false)
}

/// The manifest's channels reference counts vertices. An edit that deleted every
/// face keeps each Part as an empty slot (see `validate_document`), so its next
/// open declares zero; the payload still lists every Part.
fn read_channels_reference(
    root: &Path,
    reference: &FileReference,
) -> Result<Vec<u8>, SessionError> {
    read_json_reference_counting(root, reference, true)
}

fn read_json_reference_counting(
    root: &Path,
    reference: &FileReference,
    allow_zero_count: bool,
) -> Result<Vec<u8>, SessionError> {
    if reference.content_type != "application/json"
        || !reference.data_type.ends_with("_json")
        || (reference.count == 0 && !allow_zero_count)
    {
        return Err(SessionError::InvalidPayload(
            "file reference type or count is invalid".to_owned(),
        ));
    }
    let path = simple_owned_path(root, &reference.path)?;
    let metadata = path.metadata()?;
    if metadata.len() != reference.byte_length || metadata.len() > MAX_PAYLOAD_BYTES {
        return Err(SessionError::InvalidPayload(
            "file reference size does not match".to_owned(),
        ));
    }
    let bytes = read_limited(&path, MAX_PAYLOAD_BYTES)?;
    if !sha256_matches_once(&path, &metadata, &bytes, &reference.sha256) {
        return Err(SessionError::InvalidPayload(
            "file reference SHA-256 does not match".to_owned(),
        ));
    }
    Ok(bytes)
}

fn validate_owned_dds_reference(
    root: &Path,
    reference: &FileReference,
) -> Result<(PathBuf, fs::Metadata), SessionError> {
    if reference.content_type != "image/vnd-ms.dds"
        || reference.data_type != "dds_texture"
        || reference.count != 1
    {
        return Err(SessionError::InvalidPayload(
            "texture reference type or count is invalid".to_owned(),
        ));
    }
    let relative = Path::new(&reference.path);
    let mut components = relative.components();
    if !matches!(components.next(), Some(Component::Normal(_)))
        || components.next().is_some()
        || relative.extension().and_then(|value| value.to_str()) != Some("dds")
        || !is_owned_texture_filename(&reference.path)
    {
        return Err(SessionError::InvalidPayload(
            "texture path must be one owned DDS filename".to_owned(),
        ));
    }
    let candidate = fs::canonicalize(root.join(relative))?;
    if candidate.parent() != Some(root) || !candidate.is_file() {
        return Err(SessionError::InvalidPayload(
            "texture path escaped the session root".to_owned(),
        ));
    }
    let metadata = candidate.metadata()?;
    if metadata.len() != reference.byte_length || metadata.len() > MAX_PAYLOAD_BYTES {
        return Err(SessionError::InvalidPayload(
            "texture reference size does not match".to_owned(),
        ));
    }
    Ok((candidate, metadata))
}

fn try_reuse_resident_binary_reference(
    root: &Path,
    reference: &FileReference,
    resident_textures: &HashMap<String, Arc<[u8]>>,
) -> Result<Option<Arc<[u8]>>, SessionError> {
    if resident_textures.is_empty() {
        return Ok(None);
    }
    let expected = reference.sha256.trim().to_ascii_uppercase();
    let Some(resident) = resident_textures.get(&expected) else {
        return Ok(None);
    };
    if resident.len() as u64 != reference.byte_length {
        return Ok(None);
    }
    let (candidate, _metadata) = validate_owned_dds_reference(root, reference)?;
    let header_len = resident.len().min(128);
    let mut header = [0_u8; 128];
    let mut file = fs::File::open(&candidate)?;
    file.read_exact(&mut header[..header_len])?;
    if header[..header_len] == resident[..header_len] {
        return Ok(Some(Arc::clone(resident)));
    }
    Ok(None)
}

fn read_binary_reference_with_resident(
    root: &Path,
    reference: &FileReference,
    resident_textures: &HashMap<String, Arc<[u8]>>,
) -> Result<Arc<[u8]>, SessionError> {
    if let Some(resident) = try_reuse_resident_binary_reference(root, reference, resident_textures)?
    {
        return Ok(resident);
    }
    read_binary_reference(root, reference).map(Arc::from)
}

fn read_binary_reference(root: &Path, reference: &FileReference) -> Result<Vec<u8>, SessionError> {
    let (candidate, metadata) = validate_owned_dds_reference(root, reference)?;
    let bytes = read_limited(&candidate, MAX_PAYLOAD_BYTES)?;
    if !sha256_matches_once(&candidate, &metadata, &bytes, &reference.sha256) {
        return Err(SessionError::InvalidPayload(
            "texture reference SHA-256 does not match".to_owned(),
        ));
    }
    Ok(bytes)
}

fn is_owned_texture_filename(value: &str) -> bool {
    let Some(stem) = value.strip_suffix(".dds") else {
        return false;
    };
    let mut parts = stem.split('-');
    matches!(parts.next(), Some("texture"))
        && parts.next().is_some_and(|index| {
            index.len() == 4 && index.bytes().all(|byte| byte.is_ascii_digit())
        })
        && parts.next().is_some_and(|hash| {
            hash.len() == 12 && hash.bytes().all(|byte| byte.is_ascii_hexdigit())
        })
        && parts.next().is_none()
}

/// `include_reference_pieces`: also read the reference pieces' textures, which only a
/// package load draws; a material reload rebuilds the main document's alone.
fn prefetch_texture_sources<'a>(
    root: &Path,
    manifest: &'a SessionManifest,
    cancelled: &dyn Fn() -> bool,
    resident_textures: &HashMap<String, Arc<[u8]>>,
    include_reference_pieces: bool,
) -> Result<BTreeMap<Vec<u8>, Arc<[u8]>>, SessionError> {
    let mut loaded = BTreeMap::<Vec<u8>, Arc<[u8]>>::new();
    let mut unique = Vec::<(Vec<u8>, &'a FileReference)>::new();
    let mut seen = BTreeSet::<Vec<u8>>::new();
    let mut planned_bytes = 0_u64;
    let mut collect = |reference: &'a FileReference| {
        if let Ok(key) = serde_json::to_vec(reference)
            && seen.insert(key.clone())
        {
            let next_total = planned_bytes.saturating_add(reference.byte_length);
            if next_total <= MAX_TEXTURE_TOTAL_BYTES {
                planned_bytes = next_total;
                if let Ok(Some(resident)) =
                    try_reuse_resident_binary_reference(root, reference, resident_textures)
                {
                    loaded.insert(key, resident);
                } else {
                    unique.push((key, reference));
                }
            }
        }
    };
    for texture in &manifest.textures {
        collect(&texture.file);
    }
    if let Some(graph) = &manifest.preview_core_material_graph
        && graph.quality == "full"
    {
        for layer in graph.materials.iter().flat_map(|material| &material.layers) {
            for reference in [
                &layer.diffuse,
                &layer.normal,
                &layer.material,
                &layer.height,
                &layer.mask,
                &layer.detail_mask,
            ]
            .into_iter()
            .flatten()
            {
                collect(reference);
            }
        }
    }
    let pieces: &[_] = if include_reference_pieces {
        &manifest.reference_pieces
    } else {
        &[]
    };
    for piece in pieces {
        for texture in &piece.textures {
            collect(&texture.file);
        }
        if let Some(graph) = &piece.preview_core_material_graph
            && graph.quality == "full"
        {
            for layer in graph.materials.iter().flat_map(|material| &material.layers) {
                for reference in [
                    &layer.diffuse,
                    &layer.normal,
                    &layer.material,
                    &layer.height,
                    &layer.mask,
                    &layer.detail_mask,
                ]
                .into_iter()
                .flatten()
                {
                    collect(reference);
                }
            }
        }
    }
    if unique.len() < 2 {
        return Ok(loaded);
    }
    for chunk in unique.chunks(4) {
        check_preview_cancelled(cancelled)?;
        type DecodedBatchSlot = Option<(Vec<u8>, Arc<[u8]>)>;
        let batch_results: Vec<DecodedBatchSlot> = thread::scope(|scope| {
            let handles: Vec<_> = chunk
                .iter()
                .map(|(key, reference)| {
                    scope.spawn(move || {
                        read_binary_reference(root, reference)
                            .ok()
                            .map(|bytes| (key.clone(), Arc::<[u8]>::from(bytes)))
                    })
                })
                .collect();
            handles
                .into_iter()
                .map(|handle| handle.join().ok().flatten())
                .collect()
        });
        for item in batch_results.into_iter().flatten() {
            loaded.insert(item.0, item.1);
        }
    }
    Ok(loaded)
}

#[cfg(test)]
fn read_texture_resources(
    root: &Path,
    manifest: &SessionManifest,
    document: &MeshDocument,
) -> Result<Vec<CdmwTextureResource>, SessionError> {
    read_texture_resources_with(manifest, document, &mut |reference| {
        read_binary_reference(root, reference).map(Arc::from)
    })
}

type FileRefReader<'a> = &'a mut dyn FnMut(&FileReference) -> Result<Arc<[u8]>, SessionError>;

fn read_texture_resources_with(
    manifest: &SessionManifest,
    document: &MeshDocument,
    read: FileRefReader<'_>,
) -> Result<Vec<CdmwTextureResource>, SessionError> {
    if manifest.textures.len() > MAX_TEXTURE_RESOURCES {
        return Err(SessionError::InvalidManifest(
            "the session contains too many texture resources".to_owned(),
        ));
    }
    let mut total_bytes = 0_u64;
    let mut owners = BTreeSet::new();
    let mut resources = Vec::with_capacity(manifest.textures.len());
    for texture in &manifest.textures {
        if texture.label.trim().is_empty()
            || texture.material_indices_by_lod.len() != document.lods.len()
        {
            return Err(SessionError::InvalidManifest(
                "texture label and one ownership list per LOD are required".to_owned(),
            ));
        }
        total_bytes = total_bytes.saturating_add(texture.file.byte_length);
        if total_bytes > MAX_TEXTURE_TOTAL_BYTES {
            return Err(SessionError::InvalidManifest(
                "session texture resources exceed the 512 MiB aggregate limit".to_owned(),
            ));
        }
        for (lod_index, material_indices) in texture.material_indices_by_lod.iter().enumerate() {
            for material_index in material_indices {
                if usize::try_from(*material_index).map_or(true, |index| {
                    index >= document.lods[lod_index].submeshes.len()
                }) {
                    return Err(SessionError::InvalidManifest(format!(
                        "LOD{lod_index} texture ownership contains invalid material {material_index}"
                    )));
                }
                if !owners.insert((lod_index, *material_index, texture.role)) {
                    return Err(SessionError::InvalidManifest(format!(
                        "LOD{lod_index} material {material_index} has duplicate {:?} texture ownership",
                        texture.role
                    )));
                }
            }
        }
        let bytes = read(&texture.file)?;
        let metadata = inspect_dds_with_verified_sha256(&bytes, texture.role, &texture.file.sha256)
            .map_err(|error| SessionError::InvalidPayload(error.to_string()))?;
        resources.push(CdmwTextureResource {
            label: texture.label.clone(),
            role: texture.role,
            metadata,
            bytes,
            material_indices_by_lod: texture.material_indices_by_lod.clone(),
        });
    }
    Ok(resources)
}

fn is_owned_effect_texture_path(value: &str, expected_sha256: &str) -> bool {
    let relative = Path::new(value);
    let mut components = relative.components();
    let directory_ok =
        matches!(components.next(), Some(Component::Normal(value)) if value == "effect_textures");
    let Some(Component::Normal(filename)) = components.next() else {
        return false;
    };
    if components.next().is_some() {
        return false;
    }
    let Some(filename) = filename.to_str() else {
        return false;
    };
    let Some(stem) = filename.strip_suffix(".dds") else {
        return false;
    };
    directory_ok
        && stem.len() == 64
        && stem.bytes().all(|byte| byte.is_ascii_hexdigit())
        && stem.eq_ignore_ascii_case(expected_sha256.trim())
}

fn read_effect_texture_reference(
    root: &Path,
    reference: &FileReference,
) -> Result<Vec<u8>, SessionError> {
    if reference.content_type != "image/vnd-ms.dds"
        || reference.data_type != "effect_sprite_dds"
        || reference.count != 1
        || reference.byte_length < 128
        || reference.byte_length > MAX_EFFECT_TEXTURE_FILE_BYTES
        || !is_owned_effect_texture_path(&reference.path, &reference.sha256)
    {
        return Err(SessionError::InvalidPayload(
            "effect sprite reference does not match its DDS contract".to_owned(),
        ));
    }
    let candidate = fs::canonicalize(root.join(&reference.path))?;
    let directory = fs::canonicalize(root.join("effect_textures"))?;
    if candidate.parent() != Some(directory.as_path())
        || !candidate.is_file()
        || fs::symlink_metadata(&candidate)?.file_type().is_symlink()
    {
        return Err(SessionError::InvalidPayload(
            "effect sprite path escaped the package texture directory".to_owned(),
        ));
    }
    let bytes = read_limited(&candidate, MAX_EFFECT_TEXTURE_FILE_BYTES)?;
    if u64::try_from(bytes.len()).ok() != Some(reference.byte_length)
        || sha256_upper(&bytes) != reference.sha256.trim().to_ascii_uppercase()
    {
        return Err(SessionError::InvalidPayload(
            "effect sprite size or SHA-256 does not match".to_owned(),
        ));
    }
    Ok(bytes)
}

fn read_effect_texture_resources(
    root: &Path,
    manifest: &SessionManifest,
) -> Result<Vec<CdmwEffectTextureResource>, SessionError> {
    if manifest.effect_textures.len() > MAX_EFFECT_TEXTURE_RESOURCES {
        return Err(SessionError::InvalidManifest(
            "the session contains too many effect sprite textures".to_owned(),
        ));
    }
    let mut aggregate = 0_u64;
    let mut archive_paths = BTreeSet::new();
    let mut content_by_hash: BTreeMap<String, (FileReference, Arc<[u8]>)> = BTreeMap::new();
    let mut resources = Vec::with_capacity(manifest.effect_textures.len());
    for texture in &manifest.effect_textures {
        let archive_path = texture.archive_path.trim().replace('\\', "/");
        if archive_path.is_empty()
            || archive_path.len() > 1_024
            || Path::new(&archive_path).is_absolute()
            || archive_path.split('/').any(|component| {
                component.is_empty() || matches!(component, "." | "..") || component.contains(':')
            })
            || !archive_paths.insert(archive_path.clone())
        {
            return Err(SessionError::InvalidManifest(
                "effect sprite archive identity is invalid or duplicated".to_owned(),
            ));
        }
        let hash = texture.file.sha256.trim().to_ascii_uppercase();
        let bytes = if let Some((validated_reference, bytes)) = content_by_hash.get(&hash) {
            if &texture.file != validated_reference {
                // A matching hash must not bypass an alias's path/size/type checks.
                read_effect_texture_reference(root, &texture.file)?;
            }
            Arc::clone(bytes)
        } else {
            aggregate = aggregate.saturating_add(texture.file.byte_length);
            if aggregate > MAX_EFFECT_TEXTURE_TOTAL_BYTES {
                return Err(SessionError::InvalidManifest(
                    "effect sprite textures exceed the aggregate limit".to_owned(),
                ));
            }
            let bytes: Arc<[u8]> = read_effect_texture_reference(root, &texture.file)?.into();
            content_by_hash.insert(hash, (texture.file.clone(), Arc::clone(&bytes)));
            bytes
        };
        let metadata = inspect_dds(&bytes, TextureRole::BaseColor)
            .map_err(|error| SessionError::InvalidPayload(error.to_string()))?;
        resources.push(CdmwEffectTextureResource {
            archive_path,
            _metadata: metadata,
            bytes,
        });
    }
    Ok(resources)
}

fn simple_owned_path(root: &Path, name: &str) -> Result<PathBuf, SessionError> {
    let relative = Path::new(name);
    let mut components = relative.components();
    if !matches!(components.next(), Some(Component::Normal(_)))
        || components.next().is_some()
        || relative.extension().and_then(|value| value.to_str()) != Some("json")
    {
        return Err(SessionError::InvalidPayload(
            "payload path must be one owned JSON filename".to_owned(),
        ));
    }
    let candidate = fs::canonicalize(root.join(relative))?;
    if candidate.parent() != Some(root) || !candidate.is_file() {
        return Err(SessionError::InvalidPayload(
            "payload path escaped the session root".to_owned(),
        ));
    }
    Ok(candidate)
}

fn read_limited(path: &Path, maximum: u64) -> Result<Vec<u8>, SessionError> {
    let metadata = path.metadata()?;
    if metadata.len() > maximum {
        return Err(SessionError::InvalidPayload(format!(
            "{} exceeds the payload limit",
            path.display()
        )));
    }
    Ok(fs::read(path)?)
}

fn reject_unexpected_initial_files(
    root: &Path,
    manifest: &SessionManifest,
    document: &MeshDocument,
) -> Result<(), SessionError> {
    let mut allowed = [
        "manifest.json",
        manifest.document.path.as_str(),
        manifest.channels.path.as_str(),
        "shadow-mesh-layers.json",
    ]
    .into_iter()
    .chain(
        manifest
            .textures
            .iter()
            .map(|texture| texture.file.path.as_str()),
    )
    .chain(manifest.preview_core_geometry.iter().flat_map(|geometry| {
        geometry.batches.iter().flat_map(|batch| {
            std::iter::once(batch.vertices.path.as_str())
                .chain(batch.identity.iter().map(|identity| identity.path.as_str()))
        })
    }))
    .chain(
        manifest
            .preview_core_material_graph
            .iter()
            .flat_map(|graph| &graph.materials)
            .flat_map(|material| &material.layers)
            .flat_map(PreviewCoreMaterialLayer::resources)
            .filter_map(|(_role, _declared, _archive, reference)| {
                reference.map(|resource| resource.path.as_str())
            }),
    )
    .map(str::to_owned)
    .collect::<BTreeSet<_>>();
    // Item-set references come first and are the set's other files; read-only
    // companions of the editable PAC (prefab eyes, teeth, scabbards) follow.
    let set_references = manifest
        .reference_pieces
        .iter()
        .filter(|piece| piece.role == "reference")
        .count();
    if manifest.reference_pieces.len() > 33
        || set_references > 32
        || manifest.item_set_files.len() > 33
        || (!manifest.item_set_files.is_empty()
            && manifest.item_set_files.len() != set_references + 1)
        || (!manifest.reference_pieces.is_empty() && manifest.schema != PACKAGE_SCHEMA)
    {
        return Err(SessionError::InvalidManifest(
            "invalid item set reference membership".into(),
        ));
    }
    for (position, piece) in manifest.reference_pieces.iter().enumerate() {
        let identity_valid = match piece.role.as_str() {
            "reference" => {
                position < set_references
                    && manifest.item_set_files.get(piece.index) == Some(&piece.name)
                    && piece.document.path == format!("reference-{:02}.bin", piece.index)
            }
            "companion" => {
                position >= set_references
                    && piece.document.path == format!("companion-{:02}.bin", piece.index)
            }
            _ => false,
        };
        if piece.index != position + 1
            || !identity_valid
            || piece.name.is_empty()
            || piece.name.len() > 512
        {
            return Err(SessionError::InvalidManifest(
                "invalid item set reference identity".into(),
            ));
        }
        allowed.insert(piece.document.path.clone());
        allowed.extend(
            piece
                .textures
                .iter()
                .map(|texture| texture.file.path.clone()),
        );
        allowed.extend(
            piece
                .preview_core_material_graph
                .iter()
                .flat_map(|graph| &graph.materials)
                .flat_map(|material| &material.layers)
                .flat_map(PreviewCoreMaterialLayer::resources)
                .filter_map(|(_role, _declared, _archive, reference)| {
                    reference.map(|resource| resource.path.clone())
                }),
        );
    }
    if let Some(reference) = manifest.effects_overlay_file.as_ref() {
        validate_effects_overlay_reference(reference)?;
        allowed.insert(reference.path.clone());
    }
    if let Some(reference) = manifest.state.get("hair").and_then(|h| h.get("file")) {
        let reference: FileReference = serde_json::from_value(reference.clone())?;
        if reference.path != "hair-state.json" || reference.data_type != "hair_authoring_json" {
            return Err(SessionError::InvalidManifest(
                "invalid initial hair state reference".into(),
            ));
        }
        let _: HairState = serde_json::from_slice(&read_json_reference(root, &reference)?)?;
        allowed.insert(reference.path);
    }
    if let Some(reference) = manifest
        .state
        .get("jiggle")
        .and_then(|j| j.get("decoded"))
        .and_then(|d| d.get("file"))
    {
        let source = JiggleSource::new(
            root.to_path_buf(),
            serde_json::from_value(reference.clone())?,
        )?;
        let _: IgnoredAny = serde_json::from_slice(&source.read()?)?;
        allowed.insert(source.reference.path);
    }
    if !manifest.replacement_material_states.is_empty() {
        let active_key = manifest.state["archive_refit_materials"]["key"]
            .as_str()
            .unwrap_or_default();
        // A reopened replacement (keys "base" and its edit), or a reopened archive
        // context, such as a set whose pieces carry colour or Glow edits, whose keys
        // are its own and never "base" (2026-11-24: undeclared, the files were refused).
        let replacement = manifest.state["replacement"]["active"] == true;
        let archive_context =
            !replacement && manifest.state.get("archive_refit_materials").is_some();
        if manifest.schema != PACKAGE_SCHEMA
            || (!replacement && !archive_context)
            || manifest.replacement_material_states.len() > 2
            || (active_key != "base"
                && (active_key.len() != 32
                    || !active_key.bytes().all(|byte| byte.is_ascii_hexdigit())))
        {
            return Err(SessionError::InvalidManifest(
                "initial replacement material states are invalid".to_owned(),
            ));
        }
        let mut keys = BTreeSet::new();
        for reference in &manifest.replacement_material_states {
            if reference.data_type != "mesh_materials_json"
                || reference.count != 1
                || reference.byte_length > MAX_MANIFEST_BYTES
            {
                return Err(SessionError::InvalidManifest(
                    "initial replacement material reference is invalid".to_owned(),
                ));
            }
            let bytes = read_json_reference(root, reference)?;
            let payload: MaterialStatePayload = serde_json::from_slice(&bytes)?;
            let own_key = if replacement {
                payload.key == "base"
            } else {
                payload.key.len() == 32 && payload.key.bytes().all(|byte| byte.is_ascii_hexdigit())
            };
            if (!own_key && payload.key != active_key)
                || reference.path != format!("material-state-{}.json", payload.key)
                || !keys.insert(payload.key.clone())
            {
                return Err(SessionError::InvalidManifest(
                    "initial replacement material identity does not match".to_owned(),
                ));
            }
            let mut material_manifest = manifest.clone();
            material_manifest.textures = payload.textures;
            material_manifest.material_presentations = payload.material_presentations;
            material_manifest.preview_core_material_graph = payload.preview_core_material_graph;
            material_manifest.material_contract = payload.material_contract;
            validate_material_presentations(&material_manifest, document)?;
            read_updated_materials(root, &material_manifest, document)?;
            allowed.insert(reference.path.clone());
            allowed.extend(
                material_manifest
                    .preview_core_material_graph
                    .iter()
                    .flat_map(|graph| &graph.materials)
                    .flat_map(|material| &material.layers)
                    .flat_map(PreviewCoreMaterialLayer::resources)
                    .filter_map(|(_, _, _, reference)| {
                        reference.map(|resource| resource.path.clone())
                    }),
            );
            allowed.extend(
                material_manifest
                    .textures
                    .iter()
                    .map(|texture| texture.file.path.clone()),
            );
        }
        if !keys.contains(active_key)
            || (replacement && !keys.contains("base"))
            || (archive_context && keys.contains("base"))
        {
            return Err(SessionError::InvalidManifest(
                "initial replacement materials omitted the original or active state".to_owned(),
            ));
        }
    }
    let mut total_bytes = 0_u64;
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        let file_type = entry.file_type()?;
        if file_type.is_file() && allowed.contains(name.as_str()) {
            total_bytes = total_bytes.saturating_add(entry.metadata()?.len());
            if total_bytes > 768 * 1024 * 1024 {
                return Err(SessionError::InvalidManifest(
                    "session exceeds 768 MiB".into(),
                ));
            }
            continue;
        }
        if name == "mesh_slider_profiles" && file_type.is_dir() {
            validate_owned_profile_directory(&entry.path())?;
            continue;
        }
        if name == "effect_textures" && file_type.is_dir() && !manifest.effect_textures.is_empty() {
            validate_owned_effect_texture_directory(&entry.path(), manifest)?;
            continue;
        }
        if name == LIVE_TEXTURE_EDITS_DIR && file_type.is_dir() {
            // Texture edits CDMW keeps in a draft are written here before the editor
            // starts when the draft is resumed (B pass 5, 2026-11-16).
            validate_live_texture_edits_directory(&entry.path())?;
            continue;
        }
        if name == crate::cdmw_tattoo::TATTOO_DIR && file_type.is_dir() {
            // The tattoo layout CDMW writes, and the project and sheets Tattoos keeps.
            plain_files(
                &entry.path(),
                4096,
                1 << 30,
                crate::cdmw_tattoo::is_tattoo_file,
            )?;
            continue;
        }
        if file_type.is_dir() && validate_pbr_paint_directory(&name, &entry.path())? {
            // 3D PBR Paint's Apply files, kept layers and baked map cache: a restart
            // over a session that painted opens it again instead of refusing it.
            continue;
        }
        return Err(SessionError::InvalidManifest(format!(
            "unexpected session entry {name}"
        )));
    }
    Ok(())
}

/// Live texture edits CDMW writes in the session (`live_texture_updates.EDITS_DIRNAME`).
const LIVE_TEXTURE_EDITS_DIR: &str = "texture_edits";

fn plain_files(
    directory: &Path,
    limit: usize,
    max_bytes: u64,
    accept: impl Fn(&str) -> bool,
) -> Result<(), SessionError> {
    if fs::symlink_metadata(directory)?.file_type().is_symlink() {
        return Err(SessionError::InvalidManifest(
            "3D PBR Paint directory must not be a link".to_owned(),
        ));
    }
    let mut count = 0_usize;
    for entry in fs::read_dir(directory)? {
        let entry = entry?;
        count += 1;
        let name = entry.file_name().to_string_lossy().into_owned();
        let file_type = entry.file_type()?;
        if count > limit
            || !file_type.is_file()
            || file_type.is_symlink()
            || !accept(&name)
            || entry.metadata()?.len() > max_bytes
        {
            return Err(SessionError::InvalidManifest(format!(
                "unexpected 3D PBR Paint entry {name}"
            )));
        }
    }
    Ok(())
}

/// The folders 3D PBR Paint writes in the session (`cdmw_pbr_paint_persist`), with only
/// the names it writes: false for any other folder name.
pub(crate) fn validate_pbr_paint_directory(
    name: &str,
    directory: &Path,
) -> Result<bool, SessionError> {
    use crate::cdmw_pbr_paint_persist as kept;

    if name == kept::APPLY_DIR {
        plain_files(
            directory,
            kept::MAX_APPLY_FILES,
            1 << 30,
            kept::is_apply_file,
        )?;
        return Ok(true);
    }
    if name == kept::CACHE_DIR {
        plain_files(
            directory,
            kept::MAX_KEPT_PARTS * 2,
            kept::MAX_CACHE_FILE_BYTES,
            kept::is_cache_file,
        )?;
        return Ok(true);
    }
    if name != kept::EDIT_DIR {
        return Ok(false);
    }
    if fs::symlink_metadata(directory)?.file_type().is_symlink() {
        return Err(SessionError::InvalidManifest(
            "3D PBR Paint directory must not be a link".to_owned(),
        ));
    }
    let mut count = 0_usize;
    for entry in fs::read_dir(directory)? {
        let entry = entry?;
        count += 1;
        let entry_name = entry.file_name().to_string_lossy().into_owned();
        let file_type = entry.file_type()?;
        if file_type.is_dir() && !file_type.is_symlink() && entry_name == kept::TILES_DIR {
            plain_files(
                &entry.path(),
                kept::MAX_KEPT_TILES,
                kept::MAX_TILE_FILE_BYTES,
                kept::is_tile_file,
            )?;
            continue;
        }
        if count > kept::MAX_KEPT_PARTS * 2 + 1
            || !file_type.is_file()
            || file_type.is_symlink()
            || !kept::is_part_edit_file(&entry_name)
            || entry.metadata()?.len() > 16 * 1024 * 1024
        {
            return Err(SessionError::InvalidManifest(format!(
                "unexpected 3D PBR Paint entry {entry_name}"
            )));
        }
    }
    Ok(true)
}

/// One plain file per edited texture, named `<16 hex>-r<revision>.dds` (or `.partial`
/// while it is written), and nothing else: no links, no folders, no other names.
pub(crate) fn validate_live_texture_edits_directory(directory: &Path) -> Result<(), SessionError> {
    if fs::symlink_metadata(directory)?.file_type().is_symlink() {
        return Err(SessionError::InvalidManifest(
            "texture edit directory must not be a link".to_owned(),
        ));
    }
    let mut count = 0_usize;
    for entry in fs::read_dir(directory)? {
        let entry = entry?;
        count += 1;
        let name = entry.file_name().to_string_lossy().into_owned();
        let file_type = entry.file_type()?;
        if count > 512
            || !file_type.is_file()
            || file_type.is_symlink()
            || !live_texture_edit_name(&name)
        {
            return Err(SessionError::InvalidManifest(format!(
                "unexpected texture edit entry {name}"
            )));
        }
    }
    Ok(())
}

fn live_texture_edit_name(name: &str) -> bool {
    let Some((stem, extension)) = name.rsplit_once('.') else {
        return false;
    };
    let Some((key, revision)) = stem.split_once("-r") else {
        return false;
    };
    matches!(extension, "dds" | "partial")
        && key.len() == 16
        && key
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        && !revision.is_empty()
        && revision.len() <= 9
        && revision.bytes().all(|byte| byte.is_ascii_digit())
}

fn validate_owned_effect_texture_directory(
    directory: &Path,
    manifest: &SessionManifest,
) -> Result<(), SessionError> {
    if fs::symlink_metadata(directory)?.file_type().is_symlink() {
        return Err(SessionError::InvalidManifest(
            "effect texture directory must not be a link".to_owned(),
        ));
    }
    let allowed = manifest
        .effect_textures
        .iter()
        .filter_map(|texture| Path::new(&texture.file.path).file_name())
        .map(|name| name.to_string_lossy().into_owned())
        .collect::<BTreeSet<_>>();
    for entry in fs::read_dir(directory)? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        let file_type = entry.file_type()?;
        if !file_type.is_file() || file_type.is_symlink() || !allowed.contains(&name) {
            return Err(SessionError::InvalidManifest(format!(
                "unexpected effect texture entry {name}"
            )));
        }
    }
    if allowed.len() != fs::read_dir(directory)?.count() {
        return Err(SessionError::InvalidManifest(
            "effect texture directory does not conserve declared resources".to_owned(),
        ));
    }
    Ok(())
}

fn validate_owned_profile_directory(root: &Path) -> Result<(), SessionError> {
    let mut stack = vec![(root.to_path_buf(), 0_usize)];
    let mut entry_count = 0_usize;
    let mut total_bytes = 0_u64;
    while let Some((directory, depth)) = stack.pop() {
        for entry in fs::read_dir(&directory)? {
            let entry = entry?;
            entry_count = entry_count.saturating_add(1);
            if entry_count > MAX_PROFILE_ENTRIES {
                return Err(SessionError::InvalidManifest(
                    "mesh_slider_profiles contains too many entries".to_owned(),
                ));
            }
            let path = entry.path();
            let file_type = entry.file_type()?;
            if file_type.is_symlink() {
                return Err(SessionError::InvalidManifest(format!(
                    "mesh_slider_profiles contains a link at {}",
                    path.display()
                )));
            }
            if file_type.is_dir() {
                if depth >= MAX_PROFILE_DEPTH {
                    return Err(SessionError::InvalidManifest(format!(
                        "mesh_slider_profiles exceeds the directory-depth limit at {}",
                        path.display()
                    )));
                }
                stack.push((path, depth + 1));
                continue;
            }
            if !file_type.is_file()
                || path.extension().and_then(|value| value.to_str()) != Some("json")
            {
                return Err(SessionError::InvalidManifest(format!(
                    "mesh_slider_profiles contains an unexpected entry at {}",
                    path.display()
                )));
            }
            let length = entry.metadata()?.len();
            if length > MAX_PROFILE_FILE_BYTES {
                return Err(SessionError::InvalidManifest(format!(
                    "mesh_slider_profiles file exceeds the size limit at {}",
                    path.display()
                )));
            }
            total_bytes = total_bytes.saturating_add(length);
            if total_bytes > MAX_PROFILE_TOTAL_BYTES {
                return Err(SessionError::InvalidManifest(
                    "mesh_slider_profiles exceeds the total size limit".to_owned(),
                ));
            }
        }
    }
    Ok(())
}

fn validate_identity(value: &Value, manifest: &SessionManifest) -> Result<(), SessionError> {
    if value.get("protocol").and_then(Value::as_str) != Some(PROTOCOL)
        || value.get("session_id").and_then(Value::as_str) != Some(manifest.session_id.as_str())
        || required_u64(value, "process_generation")? != manifest.process_generation
    {
        return Err(SessionError::Protocol(
            "host message identity does not match".to_owned(),
        ));
    }
    Ok(())
}

fn result_state(event: &str, ok: bool, payload: &Value) -> Result<Option<Value>, SessionError> {
    if ok && event == "finish_result" {
        return Ok(None);
    }
    let state = if !ok || event == "command_result" {
        payload.get("state").cloned()
    } else {
        Some(payload.clone())
    };
    let state = state.filter(|value| !value.is_null()).ok_or_else(|| {
        SessionError::Protocol(if ok {
            format!("host {event} omitted its authoritative state")
        } else {
            format!("host rejected {event} without a recovery state")
        })
    })?;
    Ok(Some(state))
}

fn validate_state_identity(
    state: &Value,
    manifest: &SessionManifest,
    expected_revision: u64,
) -> Result<(), SessionError> {
    if state.get("session_id").and_then(Value::as_str) != Some(manifest.session_id.as_str()) {
        return Err(SessionError::Protocol(
            "host state session identity does not match".to_owned(),
        ));
    }
    let revision = required_u64(state, "base_revision")?;
    if revision != expected_revision {
        return Err(SessionError::Protocol(format!(
            "host result revision {expected_revision} does not match state revision {revision}"
        )));
    }
    Ok(())
}

fn required_u64(value: &Value, key: &str) -> Result<u64, SessionError> {
    value
        .get(key)
        .and_then(Value::as_u64)
        .ok_or_else(|| SessionError::Protocol(format!("host message {key} is invalid")))
}

/// Wakes the event loop when a host line arrives (the session reader had none).
pub type HostWake = Box<dyn Fn() + Send>;

/// The stdin reader of a helper started with `--cdmw-session-pending`: it has a
/// window and a device but no session until the host sends `open_session`.
pub struct PendingSessionInput {
    sender: Sender<Incoming>,
    receiver: Receiver<Incoming>,
}

/// Where the engine's stdin reader puts the edit state's lines.
#[derive(Clone, Debug)]
pub struct EditorRoute(Sender<Incoming>);

impl EditorRoute {
    /// False when the edit's queue is full or gone.
    pub fn message(&self, value: Value) -> bool {
        self.0.try_send(Incoming::Message(value)).is_ok()
    }

    pub fn error(&self, message: String) {
        let _ = self.0.try_send(Incoming::LocalError(message));
    }
}

/// What a pending helper heard from the host.
#[derive(Debug, PartialEq, Eq)]
pub enum PendingRequest {
    Open(PathBuf),
    Close,
}

impl PendingSessionInput {
    #[must_use]
    pub fn start(wake: Option<HostWake>) -> Self {
        let (sender, receiver) = bounded(CONTROL_QUEUE_BOUND);
        spawn_input_reader(sender.clone(), wake);
        Self { sender, receiver }
    }

    /// An input fed by the engine's one stdin reader instead of a reader of its own
    /// (P4 V3): Browse's process routes the editor's lines here when it edits.
    #[must_use]
    pub fn routed() -> (Self, EditorRoute) {
        let (sender, receiver) = bounded(CONTROL_QUEUE_BOUND);
        (
            Self {
                sender: sender.clone(),
                receiver,
            },
            EditorRoute(sender),
        )
    }

    /// Put a line back at the end of the queue (the `open_session` a view-only
    /// editor received, for the pending open that follows).
    pub fn requeue(&self, line: Value) {
        let _ = self.sender.try_send(Incoming::Message(line));
    }

    #[cfg(test)]
    fn for_test() -> (Self, Sender<Incoming>) {
        let (sender, receiver) = bounded(CONTROL_QUEUE_BOUND);
        (
            Self {
                sender: sender.clone(),
                receiver,
            },
            sender,
        )
    }

    /// The first request the host sent, if any. A pending helper accepts exactly one
    /// `open_session` (or a close); any other line refuses the helper.
    pub fn poll(&self) -> Result<Option<PendingRequest>, SessionError> {
        let value = match self.receiver.try_recv() {
            Ok(Incoming::Message(value)) => value,
            Ok(Incoming::LocalError(message)) => return Err(SessionError::Protocol(message)),
            Err(TryRecvError::Empty) => return Ok(None),
            Err(TryRecvError::Disconnected) => return Ok(Some(PendingRequest::Close)),
        };
        if value.get("protocol").and_then(Value::as_str) != Some(PROTOCOL) {
            return Err(SessionError::Protocol(
                "a pending Mesh Editor helper accepts only its own protocol".to_owned(),
            ));
        }
        match value
            .get("event")
            .and_then(Value::as_str)
            .unwrap_or_default()
        {
            "open_session" => value
                .get("manifest")
                .and_then(Value::as_str)
                .filter(|path| !path.trim().is_empty())
                .map(|path| Some(PendingRequest::Open(PathBuf::from(path))))
                .ok_or_else(|| {
                    SessionError::Protocol("open_session needs a manifest path".to_owned())
                }),
            "cancel" | "close_request" => Ok(Some(PendingRequest::Close)),
            event => Err(SessionError::Protocol(format!(
                "a pending Mesh Editor helper cannot handle {event} before open_session"
            ))),
        }
    }
}

/// The one line a pending helper writes before it has a session: its window and
/// renderer exist, so the host can embed it while it waits.
pub fn announce_pending_ready(
    child_hwnd: u64,
    embedded_parent_hwnd: u64,
    error: Option<&str>,
) -> Result<(), SessionError> {
    let mut message = json!({
        "event": "pending_ready",
        "protocol": PROTOCOL,
        "process_id": std::process::id(),
        "renderer": RENDERER,
        "edit_backend": EDIT_BACKEND,
        "child_hwnd": child_hwnd,
        "embedded_parent_hwnd": embedded_parent_hwnd,
    });
    if let Some(error) = error {
        message["event"] = json!("pending_failed");
        message["error"] = json!(error);
    }
    let mut stdout = std::io::stdout().lock();
    serde_json::to_writer(&mut stdout, &message)?;
    stdout.write_all(b"\n")?;
    stdout.flush()?;
    Ok(())
}

fn spawn_input_reader(sender: Sender<Incoming>, waker: Option<HostWake>) {
    thread::Builder::new()
        .name("cdmw-rust-control-input".to_owned())
        .spawn(move || {
            let wake = || {
                if let Some(waker) = &waker {
                    waker();
                }
            };
            let stdin = std::io::stdin();
            let mut reader = BufReader::new(stdin.lock());
            loop {
                let mut line = Vec::new();
                match reader.read_until(b'\n', &mut line) {
                    Ok(0) => {
                        let _ = sender.send(Incoming::LocalError(
                            "CDMW closed the control input".to_owned(),
                        ));
                        wake();
                        break;
                    }
                    Ok(_) if line.len() > MAX_CONTROL_LINE_BYTES => {
                        let _ = sender.send(Incoming::LocalError(
                            "CDMW control line exceeded 256 KiB".to_owned(),
                        ));
                        wake();
                        break;
                    }
                    Ok(_) => {
                        while matches!(line.last(), Some(b'\n' | b'\r')) {
                            line.pop();
                        }
                        if line.is_empty() {
                            continue;
                        }
                        match serde_json::from_slice::<Value>(&line) {
                            Ok(value) => {
                                if sender.try_send(Incoming::Message(value)).is_err() {
                                    let _ = sender.send(Incoming::LocalError(
                                        "CDMW control queue overflowed".to_owned(),
                                    ));
                                    break;
                                }
                                wake();
                            }
                            Err(error) => {
                                let _ = sender.send(Incoming::LocalError(format!(
                                    "CDMW sent invalid JSON: {error}"
                                )));
                                break;
                            }
                        }
                    }
                    Err(error) => {
                        let _ = sender.send(Incoming::LocalError(format!(
                            "CDMW control input failed: {error}"
                        )));
                        break;
                    }
                }
            }
            wake();
        })
        .expect("control input thread creation must succeed");
}

fn spawn_output_writer(
    root: PathBuf,
    session_id: String,
    process_generation: u64,
    error_sender: Sender<Incoming>,
    receiver: Receiver<Outbound>,
) {
    thread::Builder::new()
        .name("cdmw-rust-control-output".to_owned())
        .spawn(move || {
            // Lock stdout per message, not for the thread's life: in one engine
            // process the Preview's writer shares the stream, and each line stays whole.
            let stdout = std::io::stdout();
            for outbound in receiver {
                let mut writer = Vec::with_capacity(4096);
                let result = match outbound {
                    Outbound::Message(value) => {
                        write_control_message(&mut writer, &with_session_id(value, &session_id))
                    }
                    Outbound::HairTransaction {
                        request_id,
                        base_revision,
                        label,
                        candidate,
                    }
                    | Outbound::VertexTransaction {
                        request_id,
                        base_revision,
                        label,
                        candidate,
                    } => write_candidate(
                        &root,
                        &session_id,
                        process_generation,
                        request_id,
                        base_revision,
                        &label,
                        &candidate,
                        &mut writer,
                    ),
                    Outbound::Transaction {
                        request_id,
                        base_revision,
                        lod_index,
                        label,
                        document,
                        mesh,
                    } => write_transaction(
                        &root,
                        &session_id,
                        process_generation,
                        request_id,
                        base_revision,
                        lod_index,
                        &label,
                        &document,
                        &mesh,
                        &mut writer,
                    ),
                };
                let result = result.and_then(|()| {
                    let mut output = stdout.lock();
                    output.write_all(&writer)?;
                    output.flush()?;
                    Ok(())
                });
                if let Err(error) = result {
                    let _ = error_sender.send(Incoming::LocalError(error.to_string()));
                    break;
                }
            }
        })
        .expect("control output thread creation must succeed");
}

/// Every line an edit writes names its session, so the host never routes one by
/// count (section 8.8 cause 1).
fn with_session_id(mut value: Value, session_id: &str) -> Value {
    if !session_id.is_empty()
        && let Some(object) = value.as_object_mut()
    {
        object
            .entry("session_id")
            .or_insert_with(|| json!(session_id));
    }
    value
}

fn write_control_message(writer: &mut impl Write, value: &Value) -> Result<(), SessionError> {
    serde_json::to_writer(&mut *writer, value)?;
    writer.write_all(b"\n")?;
    writer.flush()?;
    Ok(())
}

#[derive(Debug, Clone, Serialize)]
struct Candidate {
    schema: &'static str,
    session_id: String,
    submeshes: Vec<CandidateSubmesh>,
    selection: CandidateSelection,
    #[serde(skip_serializing_if = "Option::is_none")]
    hair: Option<HairState>,
    #[serde(skip_serializing_if = "Option::is_none")]
    hair_update: Option<Value>,
}

#[derive(Debug, Clone, Serialize)]
struct CandidateSubmesh {
    #[serde(skip_serializing_if = "Option::is_none")]
    vertex_indices: Option<Vec<u32>>,
    positions: Vec<[f32; 3]>,
    normals: Vec<[f32; 3]>,
    uvs: Vec<[f32; 2]>,
    indices: Vec<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    source_vertices: Option<Vec<i32>>,
}

#[derive(Debug, Clone, Default, Serialize)]
struct CandidateSelection {
    vertices_by_submesh: BTreeMap<String, Vec<u32>>,
    edges_by_submesh: BTreeMap<String, Vec<[u32; 2]>>,
    faces_by_submesh: BTreeMap<String, Vec<u32>>,
    source_indices: Vec<u32>,
}

fn write_transaction(
    root: &Path,
    session_id: &str,
    process_generation: u64,
    request_id: u64,
    base_revision: u64,
    lod_index: usize,
    label: &str,
    document: &MeshDocument,
    mesh: &WorkingMesh,
    writer: &mut impl Write,
) -> Result<(), SessionError> {
    let candidate = build_candidate(session_id, document, mesh, lod_index)?;
    write_candidate(
        root,
        session_id,
        process_generation,
        request_id,
        base_revision,
        label,
        &candidate,
        writer,
    )
}

fn write_candidate(
    root: &Path,
    session_id: &str,
    process_generation: u64,
    request_id: u64,
    base_revision: u64,
    label: &str,
    candidate: &Candidate,
    writer: &mut impl Write,
) -> Result<(), SessionError> {
    let bytes = if candidate.hair_update.is_some() {
        let mut value = serde_json::to_value(candidate)?;
        if let Some(hair) = value.get_mut("hair").and_then(Value::as_object_mut) {
            for field in ["scalp", "references", "collisions"] {
                hair.remove(field);
            }
            if let Some(fields) = candidate
                .hair_update
                .as_ref()
                .and_then(|u| u["reuse"].as_array())
            {
                for field in fields.iter().filter_map(Value::as_str) {
                    hair.remove(field);
                }
            }
        }
        serde_json::to_vec(&value)?
    } else {
        serde_json::to_vec(candidate)?
    };
    if bytes.len() as u64 > MAX_PAYLOAD_BYTES {
        return Err(SessionError::InvalidPayload(
            "candidate exceeds 512 MiB".to_owned(),
        ));
    }
    let name = format!("candidate-{request_id}-rust{}.json", std::process::id());
    let destination = root.join(&name);
    let temporary = root.join(format!(".{name}.tmp"));
    let mut file = OpenOptions::new()
        .create_new(true)
        .write(true)
        .open(&temporary)?;
    file.write_all(&bytes)?;
    file.sync_all()?;
    drop(file);
    fs::rename(&temporary, &destination)?;
    write_control_message(
        writer,
        &json!({
            "event": "transaction_request",
            "protocol": PROTOCOL,
            "session_id": session_id,
            "request_id": request_id,
            "base_revision": base_revision,
            "process_generation": process_generation,
            "label": label,
            "candidate": {
                "path": name,
                "data_type": "mesh_candidate_json",
                "count": candidate.submeshes.len(),
                "byte_length": bytes.len(),
                "sha256": sha256_upper(&bytes),
                "content_type": "application/json"
            }
        }),
    )
}

fn build_candidate(
    session_id: &str,
    document: &MeshDocument,
    mesh: &WorkingMesh,
    lod_index: usize,
) -> Result<Candidate, SessionError> {
    let lod = document.lods.get(lod_index).ok_or_else(|| {
        SessionError::InvalidPayload(format!("document has no source LOD {lod_index}"))
    })?;
    let mut submeshes = lod
        .submeshes
        .iter()
        .map(|submesh| CandidateSubmesh {
            vertex_indices: None,
            source_vertices: None,
            positions: submesh.positions.clone(),
            normals: submesh.normals.clone(),
            uvs: submesh.uvs.clone(),
            indices: submesh.indices.clone(),
        })
        .collect::<Vec<_>>();
    for (_, vertex) in mesh.vertices() {
        let Provenance::Source { submesh, element } = vertex.provenance else {
            return Err(SessionError::InvalidPayload(
                "native topology must be committed through CDMW before export".to_owned(),
            ));
        };
        let target = submeshes
            .get_mut(submesh as usize)
            .ok_or_else(|| SessionError::InvalidPayload("vertex submesh is invalid".to_owned()))?;
        let index = element as usize;
        *target.positions.get_mut(index).ok_or_else(|| {
            SessionError::InvalidPayload("vertex source index is invalid".to_owned())
        })? = vertex.position;
        if let Some(normal) = target.normals.get_mut(index) {
            *normal = vertex.normal;
        }
        if let Some(uv) = target.uvs.get_mut(index) {
            *uv = vertex.uv;
        }
    }
    Ok(Candidate {
        schema: CANDIDATE_SCHEMA,
        session_id: session_id.to_owned(),
        submeshes,
        selection: candidate_selection(mesh)?,
        hair: None,
        hair_update: None,
    })
}

fn build_vertex_candidate(
    session_id: &str,
    document: &MeshDocument,
    mesh: &WorkingMesh,
    lod_index: usize,
    handles: &[VertexHandle],
) -> Result<Candidate, SessionError> {
    let lod = document.lods.get(lod_index).ok_or_else(|| {
        SessionError::InvalidPayload(format!("document has no source LOD {lod_index}"))
    })?;
    let mut candidate = Candidate {
        schema: CANDIDATE_SCHEMA,
        session_id: session_id.to_owned(),
        submeshes: lod
            .submeshes
            .iter()
            .map(|_| CandidateSubmesh {
                vertex_indices: Some(Vec::new()),
                positions: Vec::new(),
                normals: Vec::new(),
                uvs: Vec::new(),
                indices: Vec::new(),
                source_vertices: None,
            })
            .collect(),
        selection: candidate_selection(mesh)?,
        hair: None,
        hair_update: None,
    };
    let mut ordered = BTreeMap::new();
    for handle in handles {
        let vertex = mesh
            .vertex(*handle)
            .ok_or_else(|| SessionError::InvalidPayload("stale changed vertex".into()))?;
        let Provenance::Source { submesh, element } = vertex.provenance else {
            return Err(SessionError::InvalidPayload(
                "native topology must be committed through CDMW before export".into(),
            ));
        };
        ordered.insert((submesh, element), vertex);
    }
    for ((part, index), vertex) in ordered {
        let source = lod
            .submeshes
            .get(part as usize)
            .ok_or_else(|| SessionError::InvalidPayload("vertex submesh is invalid".into()))?;
        if index as usize >= source.positions.len() {
            return Err(SessionError::InvalidPayload(
                "vertex source index is invalid".into(),
            ));
        }
        let target = &mut candidate.submeshes[part as usize];
        target
            .vertex_indices
            .as_mut()
            .expect("sparse candidate")
            .push(index);
        target.positions.push(vertex.position);
        if !source.normals.is_empty() {
            target.normals.push(vertex.normal);
        }
        if !source.uvs.is_empty() {
            target.uvs.push(vertex.uv);
        }
    }
    Ok(candidate)
}

fn candidate_selection(mesh: &WorkingMesh) -> Result<CandidateSelection, SessionError> {
    let mut selection = CandidateSelection::default();
    for handle in &mesh.selection.vertices {
        let vertex = mesh
            .vertex(*handle)
            .ok_or_else(|| SessionError::InvalidPayload("selected vertex is stale".to_owned()))?;
        let Provenance::Source { submesh, element } = vertex.provenance else {
            continue;
        };
        selection
            .vertices_by_submesh
            .entry(submesh.to_string())
            .or_default()
            .push(element);
    }
    for handle in &mesh.selection.faces {
        let face = mesh
            .face(*handle)
            .ok_or_else(|| SessionError::InvalidPayload("selected face is stale".to_owned()))?;
        let Provenance::Source { element, .. } = face.provenance else {
            continue;
        };
        selection
            .faces_by_submesh
            .entry(face.submesh.to_string())
            .or_default()
            .push(element);
    }
    for handle in &mesh.selection.edges {
        let edge = mesh
            .edge(*handle)
            .ok_or_else(|| SessionError::InvalidPayload("selected edge is stale".to_owned()))?;
        let mut endpoints = [(0_u32, 0_u32); 2];
        for (index, vertex_handle) in edge.vertices.iter().enumerate() {
            let vertex = mesh.vertex(*vertex_handle).ok_or_else(|| {
                SessionError::InvalidPayload("selected edge vertex is stale".to_owned())
            })?;
            let Provenance::Source { submesh, element } = vertex.provenance else {
                continue;
            };
            endpoints[index] = (submesh, element);
        }
        if endpoints[0].0 == endpoints[1].0 {
            let submesh = endpoints[0].0;
            selection
                .edges_by_submesh
                .entry(submesh.to_string())
                .or_default()
                .push([endpoints[0].1, endpoints[1].1]);
        }
    }
    selection.source_indices = mesh.selection.submeshes.iter().copied().collect();
    selection.source_indices.sort_unstable();
    for values in selection.vertices_by_submesh.values_mut() {
        values.sort_unstable();
        values.dedup();
    }
    for values in selection.faces_by_submesh.values_mut() {
        values.sort_unstable();
        values.dedup();
    }
    for values in selection.edges_by_submesh.values_mut() {
        values.sort_unstable();
        values.dedup();
    }
    Ok(selection)
}

pub fn selection_payload(mesh: &WorkingMesh) -> Result<Value, SessionError> {
    Ok(serde_json::to_value(candidate_selection(mesh)?)?)
}

fn sha256_upper(bytes: &[u8]) -> String {
    format!("{:X}", Sha256::digest(bytes))
}

/// Files this process already verified, keyed by path and the metadata a
/// rewrite changes. Package files are immutable once published, so a file is
/// hashed when it is first loaded and trusted again while it is unchanged.
const VERIFIED_FILE_LIMIT: usize = 16_384;
/// A verification is remembered only this long after the file's last write:
/// a same-size rewrite inside one timestamp tick would keep its time.
const VERIFIED_FILE_MIN_AGE: Duration = Duration::from_millis(100);

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
struct VerifiedFileKey {
    path: PathBuf,
    len: u64,
    modified: SystemTime,
    created: Option<SystemTime>,
}

fn verified_files() -> &'static Mutex<HashMap<VerifiedFileKey, String>> {
    static VERIFIED: OnceLock<Mutex<HashMap<VerifiedFileKey, String>>> = OnceLock::new();
    VERIFIED.get_or_init(Default::default)
}

fn verified_file_key(path: &Path, metadata: &fs::Metadata) -> Option<VerifiedFileKey> {
    Some(VerifiedFileKey {
        path: path.to_path_buf(),
        len: metadata.len(),
        modified: metadata.modified().ok()?,
        created: metadata.created().ok(),
    })
}

fn file_unchanged_since(path: &Path, key: &VerifiedFileKey) -> bool {
    fs::metadata(path)
        .ok()
        .and_then(|now| verified_file_key(path, &now))
        .is_some_and(|now| &now == key)
}

/// Whether `bytes`, read from `path` after `metadata` was taken, have the
/// digest `expected`. Hashes only a file this process has not verified yet.
fn sha256_matches_once(path: &Path, metadata: &fs::Metadata, bytes: &[u8], expected: &str) -> bool {
    let expected = expected.trim().to_ascii_uppercase();
    let key = verified_file_key(path, metadata);
    if let Some(key) = &key {
        let known = verified_files()
            .lock()
            .ok()
            .and_then(|files| files.get(key).cloned());
        // Re-read the metadata: the bytes were read after `metadata`.
        if let Some(known) = known
            && file_unchanged_since(path, key)
        {
            return known == expected;
        }
    }
    if sha256_upper(bytes) != expected {
        return false;
    }
    if let Some(key) = key {
        let old_enough = SystemTime::now()
            .duration_since(key.modified)
            .is_ok_and(|age| age >= VERIFIED_FILE_MIN_AGE);
        if old_enough
            && file_unchanged_since(path, &key)
            && let Ok(mut files) = verified_files().lock()
        {
            if files.len() >= VERIFIED_FILE_LIMIT {
                files.clear();
            }
            files.insert(key, expected);
        }
    }
    true
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use cdmw_formats::{MeshFormat, MeshLod, SourceRange, Submesh};
    use tempfile::tempdir;

    fn aged_file(path: &Path, bytes: &[u8]) -> fs::Metadata {
        fs::write(path, bytes).expect("write");
        let file = OpenOptions::new().write(true).open(path).expect("open");
        file.set_modified(SystemTime::now() - Duration::from_secs(60))
            .expect("age");
        drop(file);
        fs::metadata(path).expect("metadata")
    }

    fn remembered(path: &Path, metadata: &fs::Metadata) -> bool {
        let key = verified_file_key(path, metadata).expect("key");
        verified_files().lock().unwrap().contains_key(&key)
    }

    #[test]
    fn an_unchanged_verified_file_is_trusted_and_a_changed_one_is_hashed() {
        let root = tempdir().expect("temp");
        let path = root.path().join("texture-0000-000000000000.dds");
        let metadata = aged_file(&path, b"first bytes");
        let digest = sha256_upper(b"first bytes");
        assert!(sha256_matches_once(
            &path,
            &metadata,
            b"first bytes",
            &digest
        ));
        assert!(remembered(&path, &metadata));
        // Trusted: the remembered digest answers without these bytes.
        assert!(sha256_matches_once(
            &path,
            &metadata,
            b"other bytes",
            &digest
        ));
        assert!(!sha256_matches_once(
            &path,
            &metadata,
            b"first bytes",
            &"0".repeat(64)
        ));

        // A rewrite of the same size gets a new time and is hashed again.
        fs::write(&path, b"second byte").expect("rewrite");
        let changed = fs::metadata(&path).expect("metadata");
        assert!(!sha256_matches_once(
            &path,
            &changed,
            b"second byte",
            &digest
        ));
        assert!(sha256_matches_once(
            &path,
            &changed,
            b"second byte",
            &sha256_upper(b"second byte")
        ));
        // Moments after its write, a verification is not remembered.
        assert!(!remembered(&path, &changed));
        // Stale metadata from before the rewrite never reuses the old answer.
        assert!(!sha256_matches_once(
            &path,
            &metadata,
            b"second byte",
            &digest
        ));
    }

    pub(super) fn document() -> MeshDocument {
        MeshDocument {
            format: MeshFormat::Pac,
            source_sha256: String::new(),
            parser: PACKAGE_SCHEMA.to_owned(),
            lod_count_reported: 1,
            lods: vec![MeshLod {
                level: 0,
                submeshes: vec![Submesh {
                    name: "triangle".to_owned(),
                    material: "mat".to_owned(),
                    positions: vec![[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
                    normals: vec![[0.0, 0.0, 1.0]; 3],
                    uvs: vec![[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]],
                    indices: vec![0, 1, 2],
                    shader_masks: Vec::new(),
                    tangents: Vec::new(),
                    source_vertex_indices: vec![0, 1, 2],
                    source_range: SourceRange {
                        offset: 0,
                        length: 0,
                    },
                    vertex_stride: 0,
                    layout: "test".to_owned(),
                }],
            }],
            warnings: Vec::new(),
            structural_fingerprint: String::new(),
        }
    }

    fn material_presentation() -> SessionMaterialPresentation {
        SessionMaterialPresentation {
            shader_controls: None,
            lod_index: 0,
            material_index: 0,
            material_slot_index: 0,
            material_category: "metal".to_owned(),
            category_code: 1,
            category_confidence: 0.92,
            surface_profile: Some(SessionSurfaceProfile {
                family: "metal".to_owned(),
                family_code: 1,
                finish: "polished".to_owned(),
                structure: "smooth".to_owned(),
                coating: "none".to_owned(),
                confidence: 0.92,
                evidence: "shader=standard_v2;surface_profile=source_parameter_or_shader_token"
                    .to_owned(),
                fallbacks: SessionSurfaceProfileFallbacks {
                    roughness: 0.18,
                    metalness: 0.92,
                    specular: 0.82,
                    height_scale: 0.0,
                    anisotropy: 0.0,
                },
                authored: SessionSurfaceProfileAuthored {
                    roughness: true,
                    metalness: true,
                    specular: true,
                    height_scale: true,
                    anisotropy: false,
                },
                fallback_applied: SessionSurfaceProfileFallbackApplied {
                    roughness: false,
                    metalness: false,
                    specular: false,
                    height_scale: false,
                    anisotropy: false,
                },
            }),
            shader_family: "standard_v2".to_owned(),
            normal_y_policy: "invert_green_for_directx".to_owned(),
            normal_y_inverted: true,
            texture_flip_vertical: true,
            alpha_mode: "cutout".to_owned(),
            alpha_cutoff: Some(0.17),
            opacity: None,
            translucency: None,
            translucency_surface: None,
            gltf_metallic_roughness: false,
            double_sided: false,
            roughness: Some(0.22),
            metalness: Some(0.81),
            specular: Some(0.73),
            emissive_color: Some([0.1, 0.2, 0.3]),
            emissive_intensity: Some(2.5),
            emission_animation: None,
            emission_reveal: None,
            height_scale: Some(0.08),
            texture_tint: Some([0.73, 0.44, 0.24]),
            base_tint_strength: Some(0.85),
            glow_surface_color: Some([1.0, 0.0, 0.0]),
            hair_anisotropy: false,
            skin_detail_scale: None,
            skin_detail_opacity: None,
        }
    }

    fn write_loaded_package_fixture(root: &Path) -> PathBuf {
        let document_bytes = serde_json::to_vec(&document()).expect("document bytes");
        let channels_bytes = serde_json::to_vec(&json!({"uv0": true})).expect("channel bytes");
        let texture_bytes = cdmw_texture::synthetic::rgba8_checker_dds();
        let texture_sha256 = sha256_upper(&texture_bytes);
        let texture_name = format!(
            "texture-0000-{}.dds",
            texture_sha256[..12].to_ascii_lowercase()
        );
        fs::write(root.join("document.json"), &document_bytes).expect("document");
        fs::write(root.join("channels.json"), &channels_bytes).expect("channels");
        fs::write(root.join(&texture_name), &texture_bytes).expect("texture");
        let reference = |path: &str, data_type: &str, bytes: &[u8]| {
            json!({
                "path": path,
                "data_type": data_type,
                "count": 1,
                "byte_length": bytes.len(),
                "sha256": sha256_upper(bytes),
                "content_type": "application/json"
            })
        };
        let presentation = material_presentation();
        let manifest = json!({
            "schema": PACKAGE_SCHEMA,
            "protocol": PROTOCOL,
            "session_id": "capture-session",
            "process_generation": 4,
            "base_revision": 0,
            "shadow_revision": 0,
            "renderer": RENDERER,
            "edit_backend": EDIT_BACKEND,
            "document": reference("document.json", "mesh_document_json", &document_bytes),
            "channels": reference("channels.json", "mesh_channels_json", &channels_bytes),
            "textures": [{
                "label": "body-base.dds",
                "role": "base_color",
                "file": {
                    "path": texture_name,
                    "data_type": "dds_texture",
                    "count": 1,
                    "byte_length": texture_bytes.len(),
                    "sha256": texture_sha256,
                    "content_type": "image/vnd-ms.dds"
                },
                "material_indices_by_lod": [[0]]
            }],
            "material_presentations": [{
                "lod_index": presentation.lod_index,
                "material_index": presentation.material_index,
                "material_slot_index": presentation.material_slot_index,
                "material_category": presentation.material_category,
                "category_code": presentation.category_code,
                "category_confidence": presentation.category_confidence,
                "surface_profile": presentation.surface_profile,
                "shader_family": presentation.shader_family,
                "normal_y_policy": presentation.normal_y_policy,
                "normal_y_inverted": presentation.normal_y_inverted,
                "texture_flip_vertical": presentation.texture_flip_vertical,
                "alpha_mode": presentation.alpha_mode,
                "alpha_cutoff": presentation.alpha_cutoff,
                "double_sided": presentation.double_sided,
                "roughness": presentation.roughness,
                "metalness": presentation.metalness,
                "specular": presentation.specular,
                "emissive_color": presentation.emissive_color,
                "emissive_intensity": presentation.emissive_intensity,
                "height_scale": presentation.height_scale,
                "texture_tint": presentation.texture_tint,
                "base_tint_strength": presentation.base_tint_strength,
                "glow_surface_color": presentation.glow_surface_color,
                "hair_anisotropy": presentation.hair_anisotropy
            }],
            "texture_status": {"available": true},
            "source": {"path": "capture.pac", "lod_index": 0},
            "output_policy": {"policy": "exact_game_asset"},
            "theme": {},
            "state": {}
        });
        let manifest_path = root.join("manifest.json");
        fs::write(
            &manifest_path,
            serde_json::to_vec(&manifest).expect("manifest bytes"),
        )
        .expect("manifest");
        manifest_path
    }

    fn mesh_binary_reference(name: &str, bytes: &[u8]) -> Value {
        json!({"path": name, "data_type": mesh_document_binary::DATA_TYPE,
            "content_type": "application/octet-stream", "count": 1,
            "byte_length": bytes.len(), "sha256": sha256_upper(bytes)})
    }

    #[test]
    fn native_localization_manifest_theme_is_checked_when_the_package_loads() {
        let root = tempdir().unwrap();
        let manifest_path = write_loaded_package_fixture(root.path());
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).unwrap()).unwrap();
        let translations = (0..6_000)
            .map(|index| {
                (
                    format!("Label {index}"),
                    json!("Редактор сетки «{value_0}» ".repeat(8)),
                )
            })
            .collect::<serde_json::Map<_, _>>();
        manifest["theme"] = json!({"language": "de", "translations": translations});
        assert!(serde_json::to_vec(&manifest["theme"]).unwrap().len() > 1 << 20);
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        let package = LoadedCdmwSessionPackage::load(&manifest_path).unwrap();
        assert_eq!(
            package.manifest().theme["translations"]["Label 7"],
            manifest["theme"]["translations"]["Label 7"]
        );
        manifest["theme"]["translations"]["Label 7"] = json!(7);
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
    }

    #[test]
    fn reference_pieces_load_materials_but_never_enter_the_editable_document() {
        let root = tempdir().unwrap();
        let manifest_path = write_loaded_package_fixture(root.path());
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).unwrap()).unwrap();
        let bytes = mesh_document_binary::encode_test_document(&document());
        let reference = mesh_binary_reference("reference-01.bin", &bytes);
        fs::write(root.path().join("reference-01.bin"), &bytes).unwrap();
        manifest["item_set_files"] = json!(["upper.pac", "lower.pac"]);
        manifest["reference_pieces"] = json!([{
            "index": 1, "name": "lower.pac", "role": "reference", "document": reference,
            "textures": manifest["textures"], "material_presentations": manifest["material_presentations"],
        }]);
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        let mut package = LoadedCdmwSessionPackage::load(&manifest_path).unwrap();
        assert_eq!(package.document(), &document());
        assert_eq!(package.reference_pieces.len(), 1);
        assert_eq!(
            package.reference_pieces[0].textures[0].bytes,
            package.textures[0].bytes
        );
        let editable = WorkingMesh::from_document(package.document()).unwrap();
        let mut scene = editable.draw_snapshot();
        let editable_snapshot = scene.clone();
        let roles =
            crate::cdmw_references::append_to_snapshot(&mut scene, &package.reference_pieces, 1);
        assert_eq!(scene.positions.len(), editable_snapshot.positions.len() * 2);
        assert_eq!(scene.triangle_materials, vec![0, 1]);
        assert!(
            roles[..editable_snapshot.positions.len()]
                .iter()
                .all(|role| *role == 1)
        );
        assert!(
            roles[editable_snapshot.positions.len()..]
                .iter()
                .all(|role| *role == 0)
        );
        assert_eq!(editable.draw_snapshot(), editable_snapshot);
        assert_eq!(scene.selected_vertices, editable_snapshot.selected_vertices);
        package.reference_pieces[0].visible = false;
        let mut hidden = editable.draw_snapshot();
        crate::cdmw_references::append_to_snapshot(&mut hidden, &package.reference_pieces, 1);
        assert_eq!(hidden, editable_snapshot);
        let reference: FileReference = serde_json::from_value(reference).unwrap();
        // Even the host state reader cannot substitute a reference as editable geometry.
        assert!(read_document_reference(root.path(), &reference).is_err());
        manifest["reference_pieces"][0]["role"] = json!("editable");
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
        manifest["reference_pieces"][0]["role"] = json!("reference");
        manifest["reference_pieces"][0]["document"]["sha256"] = json!("0".repeat(64));
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
    }

    #[test]
    fn companion_pieces_of_a_single_file_load_without_set_membership() {
        // A head's eyes and teeth arrive as read-only companions; a session
        // with one once failed: "binary mesh path must be one owned document
        // filename".
        let root = tempdir().unwrap();
        let manifest_path = write_loaded_package_fixture(root.path());
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).unwrap()).unwrap();
        let bytes = mesh_document_binary::encode_test_document(&document());
        let companion = mesh_binary_reference("companion-01.bin", &bytes);
        fs::write(root.path().join("companion-01.bin"), &bytes).unwrap();
        manifest["reference_pieces"] = json!([{
            "index": 1, "name": "Companions of head.pac", "role": "companion",
            "document": companion, "textures": manifest["textures"],
            "material_presentations": manifest["material_presentations"],
        }]);
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        let package = LoadedCdmwSessionPackage::load(&manifest_path).unwrap();
        assert_eq!(package.reference_pieces.len(), 1);
        assert!(package.manifest().item_set_files.is_empty());
        // A companion never poses as an item-set member.
        manifest["item_set_files"] = json!(["head.pac", "Companions of head.pac"]);
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
    }

    #[test]
    fn a_finished_edit_that_emptied_every_part_opens_again() {
        // Deleting every face keeps each Part as an empty slot; Finish accepts it and
        // the next open writes channels for zero vertices. That open was refused:
        // "file reference type or count is invalid" (review-warm-a0862).
        let root = tempdir().unwrap();
        let manifest_path = write_loaded_package_fixture(root.path());
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).unwrap()).unwrap();
        let mut emptied = document();
        let part = &mut emptied.lods[0].submeshes[0];
        part.positions.clear();
        part.normals.clear();
        part.uvs.clear();
        part.indices.clear();
        part.source_vertex_indices.clear();
        let bytes = mesh_document_binary::encode_test_document(&emptied);
        fs::write(root.path().join("document.bin"), &bytes).unwrap();
        fs::remove_file(root.path().join("document.json")).unwrap();
        manifest["document"] = mesh_binary_reference("document.bin", &bytes);
        let channels = serde_json::to_vec(&json!({"lods": [{"lod_index": 0,
            "submeshes": [{"submesh_index": 0, "bone_indices": []}]}]}))
        .unwrap();
        fs::write(root.path().join("channels.json"), &channels).unwrap();
        manifest["channels"] = json!({"path": "channels.json",
            "data_type": "mesh_channels_compact_json", "content_type": "application/json",
            "count": 0, "byte_length": channels.len(), "sha256": sha256_upper(&channels)});
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();

        let package = LoadedCdmwSessionPackage::load(&manifest_path).unwrap();
        assert!(package.document().lods[0].submeshes[0].positions.is_empty());
        let mesh = WorkingMesh::from_document_lod(package.document(), 0).unwrap();
        assert_eq!(mesh.draw_snapshot().positions.len(), 0);

        // Only the channels reference counts vertices; other JSON references keep
        // their at-least-one-element rule.
        let empty_document: FileReference = serde_json::from_value(json!({
            "path": "channels.json", "data_type": "mesh_document_json",
            "content_type": "application/json", "count": 0,
            "byte_length": channels.len(), "sha256": sha256_upper(&channels)}))
        .unwrap();
        assert!(read_json_reference(root.path(), &empty_document).is_err());
        manifest["channels"]["data_type"] = json!("mesh_channels");
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
    }

    #[test]
    fn binary_mesh_document_loads_initial_and_state_documents_with_legacy_fallback() {
        let root = tempdir().unwrap();
        let manifest_path = write_loaded_package_fixture(root.path());
        let legacy = LoadedCdmwSessionPackage::load(&manifest_path).unwrap();
        let bytes = mesh_document_binary::encode_test_document(legacy.document());
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).unwrap()).unwrap();
        manifest["document"] = mesh_binary_reference("document.bin", &bytes);
        fs::write(root.path().join("document.bin"), &bytes).unwrap();
        fs::remove_file(root.path().join("document.json")).unwrap();
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        let typed = LoadedCdmwSessionPackage::load(&manifest_path).unwrap();
        let mut expected = legacy.document().clone();
        expected
            .structural_fingerprint
            .clone_from(&typed.document().structural_fingerprint);
        assert_eq!(typed.document(), &expected);
        assert_eq!(typed.source_lod_index(), legacy.source_lod_index());
        assert_eq!(typed.textures[0].bytes, legacy.textures[0].bytes);

        let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "binary-session", 1, 4);
        let state_name = "state-5-0123456789.bin";
        fs::write(root.path().join(state_name), &bytes).unwrap();
        let state = json!({"document": mesh_binary_reference(state_name, &bytes)});
        assert_eq!(bridge.document_from_state(&state).unwrap(), Some(expected));
        let legacy_bytes = serde_json::to_vec(legacy.document()).unwrap();
        fs::write(root.path().join("state-6-abcdef1234.json"), &legacy_bytes).unwrap();
        let state = json!({"document": {"path": "state-6-abcdef1234.json",
            "data_type": "mesh_document_json", "content_type": "application/json",
            "count": 1, "byte_length": legacy_bytes.len(), "sha256": sha256_upper(&legacy_bytes)}});
        assert_eq!(
            bridge.document_from_state(&state).unwrap().as_ref(),
            Some(legacy.document())
        );
    }

    #[test]
    fn binary_mesh_document_references_enforce_owned_names_hashes_sizes_and_types() {
        let directory = tempdir().unwrap();
        let root = fs::canonicalize(directory.path()).unwrap();
        let bytes = mesh_document_binary::encode_test_document(&document());
        fs::write(root.join("document.bin"), &bytes).unwrap();
        let reference = mesh_binary_reference("document.bin", &bytes);
        assert!(
            read_document_reference(&root, &serde_json::from_value(reference.clone()).unwrap())
                .is_ok()
        );
        for (field, value) in [
            ("path", json!("../document.bin")),
            ("path", json!("payload.bin")),
            ("path", json!("state-4-ABCDEF1234.bin")),
            ("path", json!("state-x-abcdef1234.bin")),
            ("path", json!("nested/document.bin")),
            ("data_type", json!("mesh_document_binary_v2")),
            ("content_type", json!("application/json")),
            ("count", json!(0)),
            ("count", json!(2)),
            ("byte_length", json!(bytes.len() - 1)),
            ("byte_length", json!(MAX_PAYLOAD_BYTES + 1)),
            ("sha256", json!("0".repeat(64))),
        ] {
            let mut changed = reference.clone();
            changed[field] = value;
            assert!(
                read_document_reference(&root, &serde_json::from_value(changed).unwrap()).is_err(),
                "{field}"
            );
        }
        let mut changed = bytes;
        let last = changed.len() - 1;
        changed[last] ^= 1;
        fs::write(root.join("document.bin"), &changed).unwrap();
        assert!(
            read_document_reference(&root, &serde_json::from_value(reference).unwrap()).is_err()
        );
    }

    pub(crate) fn write_preview_core_package_fixture(root: &Path) -> PathBuf {
        let manifest_path = write_loaded_package_fixture(root);
        let mut vertex_bytes = Vec::new();
        for (position, uv) in [
            ([2.0_f32, 0.0, 0.0], [0.0_f32, 0.0]),
            ([0.0_f32, 2.0, 0.0], [1.0_f32, 0.0]),
            ([0.0_f32, 0.0, 2.0], [0.0_f32, 1.0]),
        ] {
            let mut record = [0.0_f32; 23];
            record[..3].copy_from_slice(&position);
            record[3..6].copy_from_slice(&[0.0, 0.0, 1.0]);
            record[9..11].copy_from_slice(&uv);
            for value in record {
                vertex_bytes.extend_from_slice(&value.to_le_bytes());
            }
        }
        let mut identity_bytes = Vec::new();
        for source_index in [7_i32, 8, 9] {
            identity_bytes.extend_from_slice(&4_i32.to_le_bytes());
            identity_bytes.extend_from_slice(&source_index.to_le_bytes());
        }
        let vertex_sha = sha256_upper(&vertex_bytes);
        let identity_sha = sha256_upper(&identity_bytes);
        let vertex_name = format!(
            "preview-geometry-0000-{}.bin",
            vertex_sha[..12].to_ascii_lowercase()
        );
        let identity_name = format!(
            "preview-identity-0000-{}.bin",
            identity_sha[..12].to_ascii_lowercase()
        );
        fs::write(root.join(&vertex_name), &vertex_bytes).expect("preview vertices");
        fs::write(root.join(&identity_name), &identity_bytes).expect("preview identities");

        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).expect("manifest bytes"))
                .expect("manifest JSON");
        manifest["schema"] = json!(PREVIEW_PACKAGE_SCHEMA);
        manifest["protocol"] = json!(PREVIEW_PROTOCOL);
        manifest["edit_backend"] = json!(PREVIEW_BACKEND);
        manifest["preview_core_geometry"] = json!({
            "schema_version": 8,
            "material_graph_version": PREVIEW_CORE_MATERIAL_GRAPH_VERSION,
            "material_semantics_version": PREVIEW_CORE_MATERIAL_SEMANTICS_VERSION,
            "format": "pac",
            "source_sha256": "SOURCE",
            "normalization_center": [10.0, 20.0, 30.0],
            "normalization_scale": 2.0,
            "batches": [{
                "index": 4,
                "name": "helmet",
                "material": "mat",
                "vertex_count": 3,
                "vertices": {
                    "path": vertex_name,
                    "data_type": "preview_core_vertices_f32x23_le",
                    "count": 3,
                    "byte_length": vertex_bytes.len(),
                    "sha256": vertex_sha,
                    "content_type": "application/octet-stream"
                },
                "identity": {
                    "path": identity_name,
                    "data_type": "preview_core_identity_i32x2_le",
                    "count": 3,
                    "byte_length": identity_bytes.len(),
                    "sha256": identity_sha,
                    "content_type": "application/octet-stream"
                }
            }]
        });
        manifest["material_contract"] = json!({
            "graph_version": PREVIEW_CORE_MATERIAL_GRAPH_VERSION,
            "semantics_version": PREVIEW_CORE_MATERIAL_SEMANTICS_VERSION,
            "conservation": {
                "schema_version": 1,
                "declared_parameter_count": 0,
                "transported_parameter_count": 0,
                "resolved_texture_count": 0,
                "unresolved_texture_count": 0,
                "conserved": true,
                "findings": [],
                "parameters": []
            }
        });
        let texture_length = manifest["textures"][0]["file"]["byte_length"]
            .as_u64()
            .expect("texture byte length");
        manifest["preview_core_material_graph"] = json!({
            "schema_version": PREVIEW_CORE_TRANSPORT_GRAPH_SCHEMA,
            "graph_version": PREVIEW_CORE_MATERIAL_GRAPH_VERSION,
            "semantics_version": PREVIEW_CORE_MATERIAL_SEMANTICS_VERSION,
            "quality": "direct",
            "resources_included": false,
            "source_edge_count": 1,
            "unique_resource_count": 1,
            "copied_resource_count": 0,
            "unique_resource_bytes": texture_length,
            "materials": [{
                "lod_index": 0,
                "material_index": 0,
                "material_slot_index": 4,
                "material_name": "mat",
                "base_color": [0.62, 0.62, 0.62],
                "layers": [{
                    "owner_wrapper_item_id": "fixture-wrapper-1",
                    "material_wrapper_index": 0,
                    "layer_role": "base",
                    "mask_channel": "r",
                    "shader_family": "standard_v2",
                    "shader_rule": "standard_v2",
                    "evidence_grade": "exact",
                    "source_parameter": "_baseColorTexture",
                    "mask_parameter": "",
                    "weight": 1.0,
                    "detail_scale": 0.0,
                    "roughness_hint": 0.4,
                    "metalness_hint": 0.8,
                    "specular_hint": 0.5,
                    "height_scale_hint": 0.0,
                    "tint": [1.0, 1.0, 1.0, 1.0],
                    "diffuse_declared": true,
                    "diffuse_archive_path": "character/texture/helmet_base.dds",
                    "diffuse": null,
                    "normal_declared": false,
                    "normal_archive_path": "",
                    "normal": null,
                    "material_declared": false,
                    "material_archive_path": "",
                    "material": null,
                    "height_declared": false,
                    "height_archive_path": "",
                    "height": null,
                    "mask_declared": false,
                    "mask_archive_path": "",
                    "mask": null
                }]
            }]
        });
        fs::write(
            &manifest_path,
            serde_json::to_vec(&manifest).expect("direct manifest bytes"),
        )
        .expect("direct manifest");
        manifest_path
    }

    fn state_with_document(
        root: &Path,
        session_id: &str,
        revision: u64,
        document: &MeshDocument,
    ) -> Value {
        let name = format!("state-{revision}.json");
        let bytes = serde_json::to_vec(document).expect("serialize state document");
        fs::write(root.join(&name), &bytes).expect("write state document");
        json!({
            "session_id": session_id,
            "base_revision": revision,
            "selection": {
                "vertices_by_submesh": {},
                "edges_by_submesh": {},
                "faces_by_submesh": {},
                "source_indices": []
            },
            "document": {
                "path": name,
                "data_type": "mesh_document_json",
                "count": 1,
                "byte_length": bytes.len(),
                "sha256": sha256_upper(&bytes),
                "content_type": "application/json"
            }
        })
    }

    #[test]
    fn candidate_preserves_submesh_shape_and_maps_selected_source_vertex() {
        let document = document();
        let mut mesh = WorkingMesh::from_document(&document).expect("mesh");
        let selected = mesh
            .vertices()
            .next()
            .map(|(handle, _)| handle)
            .expect("vertex");
        let mut selection = cdmw_mesh::Selection::default();
        selection.vertices.insert(selected);
        mesh.set_selection(selection).expect("selection");
        let candidate = build_candidate("session", &document, &mesh, 0).expect("candidate");
        assert_eq!(candidate.submeshes.len(), 1);
        assert_eq!(candidate.submeshes[0].indices, vec![0, 1, 2]);
        assert_eq!(candidate.selection.vertices_by_submesh["0"], vec![0]);
        assert!(candidate.selection.source_indices.is_empty());
    }

    #[test]
    fn sparse_vertex_candidate_contains_only_the_committed_gesture_changes() {
        let mut document = document();
        let source = &mut document.lods[0].submeshes[0];
        source.positions.resize(50_000, [10.0, 0.0, 0.0]);
        source.normals.resize(50_000, [0.0, 1.0, 0.0]);
        source.uvs.resize(50_000, [0.0, 0.0]);
        let other = source.clone();
        document.lods[0].submeshes.extend([other.clone(), other]);
        let mut mesh = WorkingMesh::from_document(&document).expect("mesh");
        let handle = mesh.vertices().next().expect("vertex").0;
        let mut operator = cdmw_interaction::OperatorController::default();
        let gesture = operator.begin(&mesh, "Grab").expect("begin");
        mesh.apply_positions(&std::collections::HashMap::from([(
            handle,
            [0.5, 0.0, 0.0],
        )]))
        .expect("edit");
        let changes = operator.changed_vertices(&mesh, gesture).expect("changes");
        let candidate =
            build_vertex_candidate("session", &document, &mesh, 0, &changes).expect("candidate");
        let part = &candidate.submeshes[0];
        assert!(
            part.positions.len() <= 3,
            "include changed normals, never unrelated vertices"
        );
        assert_eq!(
            part.vertex_indices.as_ref().unwrap().len(),
            part.positions.len()
        );
        assert!(part.indices.is_empty());
        let bytes = serde_json::to_vec(&candidate).expect("serialize");
        assert!(
            bytes.len() < 2_000,
            "small stroke encoded {} bytes",
            bytes.len()
        );
        let full = serde_json::to_vec(
            &build_candidate("session", &document, &mesh, 0).expect("legacy candidate"),
        )
        .expect("full serialize");
        println!(
            "150000-vertex geometry candidate: full {} bytes, sparse {} bytes",
            full.len(),
            bytes.len()
        );
        let root = tempdir().expect("root");
        let mut wire = Vec::new();
        write_candidate(
            root.path(),
            "session",
            1,
            1,
            0,
            "Grab",
            &candidate,
            &mut wire,
        )
        .expect("write candidate");
        let request: Value = serde_json::from_slice(&wire).expect("control request");
        assert_eq!(request["candidate"]["count"], 3);
        assert_eq!(request["candidate"]["byte_length"], bytes.len());
        assert_eq!(request["candidate"]["sha256"], sha256_upper(&bytes));
        // A second stroke returning to the source must still emit the vertex.
        operator
            .confirm(
                &mut mesh,
                &mut cdmw_mesh::History::new(64 * 1024 * 1024),
                gesture,
            )
            .expect("commit");
        let gesture = operator.begin(&mesh, "Grab").expect("second begin");
        mesh.apply_positions(&std::collections::HashMap::from([(
            handle,
            document.lods[0].submeshes[0].positions[0],
        )]))
        .expect("restore");
        let changes = operator
            .changed_vertices(&mesh, gesture)
            .expect("second changes");
        let candidate = build_vertex_candidate("session", &document, &mesh, 0, &changes)
            .expect("second candidate");
        assert!(
            candidate.submeshes[0]
                .vertex_indices
                .as_ref()
                .unwrap()
                .contains(&0)
        );
    }

    #[test]
    fn pure_package_loader_validates_and_returns_capture_resources_without_protocol_threads() {
        let root = tempdir().expect("root");
        let manifest_path = write_loaded_package_fixture(root.path());

        let mut package = LoadedCdmwSessionPackage::load(&manifest_path).expect("loaded package");

        assert_eq!(package.manifest().session_id, "capture-session");
        assert_eq!(package.source_lod_index(), 0);
        assert_eq!(package.document().lods[0].submeshes.len(), 1);
        let textures = package.take_textures();
        assert_eq!(textures.len(), 1);
        assert_eq!(textures[0].role, TextureRole::BaseColor);
        assert_eq!(textures[0].material_indices_by_lod, vec![vec![0]]);
        assert_eq!(
            package.take_material_presentations(),
            vec![material_presentation()]
        );
    }

    #[test]
    fn replacement_package_reopens_only_declared_and_verified_material_states() {
        let root = tempdir().expect("root");
        let manifest_path = write_loaded_package_fixture(root.path());
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).expect("manifest bytes"))
                .expect("manifest JSON");
        let key = "0123456789abcdef0123456789abcdef";
        let mut imported = manifest["textures"].clone();
        let original_name = imported[0]["file"]["path"].as_str().expect("texture name");
        let imported_name = original_name.replace("0000", "0001");
        let texture_bytes = fs::read(root.path().join(original_name)).expect("texture bytes");
        fs::write(root.path().join(&imported_name), &texture_bytes).expect("imported texture");
        imported[0]["file"]["path"] = json!(imported_name);
        let mut references = Vec::new();
        for (material_key, textures) in [("base", manifest["textures"].clone()), (key, imported)] {
            let payload = json!({
                "key": material_key, "textures": textures,
                "material_presentations": manifest["material_presentations"], "reason": ""
            });
            let bytes = serde_json::to_vec(&payload).expect("material state bytes");
            let name = format!("material-state-{material_key}.json");
            fs::write(root.path().join(&name), &bytes).expect("material state");
            references.push(json!({
                "path": name, "data_type": "mesh_materials_json", "count": 1,
                "byte_length": bytes.len(), "sha256": sha256_upper(&bytes),
                "content_type": "application/json"
            }));
        }
        manifest["state"] = json!({
            "replacement": {"active": true},
            "archive_refit_materials": {"key": key, "file": references[1]}
        });
        manifest["replacement_material_states"] = json!(references);
        let publish = |value: &Value| {
            fs::write(
                &manifest_path,
                serde_json::to_vec(value).expect("manifest bytes"),
            )
            .expect("manifest");
        };
        publish(&manifest);
        let loaded = LoadedCdmwSessionPackage::load(&manifest_path).expect("reopened replacement");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 1, 0);
        bridge.manifest = loaded.manifest().clone();
        let materials = bridge
            .materials_from_state(&manifest["state"], "base", Some(loaded.document()))
            .expect("active materials")
            .expect("material update");
        assert_eq!(materials.key, key);
        assert_eq!(materials.textures.len(), 1);

        manifest["replacement_material_states"] = json!([references[0]]);
        publish(&manifest);
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
        manifest["replacement_material_states"] = json!(references);
        manifest["state"]["replacement"]["active"] = json!(false);
        publish(&manifest);
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
        manifest["state"]["replacement"]["active"] = json!(true);
        publish(&manifest);
        fs::write(root.path().join("unowned.json"), b"{}").expect("unowned state");
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
        fs::remove_file(root.path().join("unowned.json")).expect("remove unowned state");
        fs::write(root.path().join(imported_name), b"changed DDS").expect("tampered DDS");
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
    }

    #[test]
    fn a_reopened_archive_context_declares_its_own_material_states_and_nothing_else_reopens_them() {
        // A set's colour or Glow edits restored from a draft: its keys are the set's own
        // (no "base"), and the editor refused the undeclared files (2026-11-24).
        let root = tempdir().expect("root");
        let manifest_path = write_loaded_package_fixture(root.path());
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).expect("manifest bytes"))
                .expect("manifest JSON");
        let (set_key, key) = (
            "fedcba9876543210fedcba9876543210",
            "0123456789abcdef0123456789abcdef",
        );
        let mut references = Vec::new();
        for material_key in [set_key, key] {
            let payload = json!({
                "key": material_key, "textures": manifest["textures"].clone(),
                "material_presentations": manifest["material_presentations"], "reason": ""
            });
            let bytes = serde_json::to_vec(&payload).expect("material state bytes");
            let name = format!("material-state-{material_key}.json");
            fs::write(root.path().join(&name), &bytes).expect("material state");
            references.push(json!({
                "path": name, "data_type": "mesh_materials_json", "count": 1,
                "byte_length": bytes.len(), "sha256": sha256_upper(&bytes),
                "content_type": "application/json"
            }));
        }
        manifest["state"] = json!({
            "replacement": {"active": false},
            "archive_refit_materials": {"key": key, "file": references[1]}
        });
        manifest["replacement_material_states"] = json!(references);
        let publish = |value: &Value| {
            fs::write(
                &manifest_path,
                serde_json::to_vec(value).expect("manifest bytes"),
            )
            .expect("manifest");
        };
        publish(&manifest);
        let loaded = LoadedCdmwSessionPackage::load(&manifest_path).expect("reopened set");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 1, 0);
        bridge.manifest = loaded.manifest().clone();
        let materials = bridge
            .materials_from_state(&manifest["state"], "base", Some(loaded.document()))
            .expect("active materials")
            .expect("material update");
        assert_eq!(materials.key, key);
        // Undeclared, it is still refused.
        manifest["replacement_material_states"] = json!([references[0]]);
        publish(&manifest);
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
    }

    #[test]
    fn pure_preview_loader_accepts_predecoded_external_geometry() {
        let root = tempdir().expect("root");
        let manifest_path = write_loaded_package_fixture(root.path());
        let mut external_document = document();
        external_document.format = MeshFormat::Preview;
        let document_bytes = serde_json::to_vec(&external_document).expect("external document");
        fs::write(root.path().join("document.json"), &document_bytes).expect("document");
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).expect("manifest bytes"))
                .expect("manifest JSON");
        manifest["schema"] = json!(PREVIEW_PACKAGE_SCHEMA);
        manifest["protocol"] = json!(PREVIEW_PROTOCOL);
        manifest["edit_backend"] = json!(PREVIEW_BACKEND);
        manifest["interaction_profile"] = json!("read_only");
        manifest["output_policy"] = json!({"policy": "read_only_preview", "archive_writes": false});
        manifest["source"] = json!({"path": "scene.gltf", "format": "gltf", "lod_index": 0});
        manifest["document"]["byte_length"] = json!(document_bytes.len());
        manifest["document"]["sha256"] = json!(sha256_upper(&document_bytes));
        fs::write(
            &manifest_path,
            serde_json::to_vec(&manifest).expect("preview manifest bytes"),
        )
        .expect("preview manifest");

        let package = LoadedCdmwSessionPackage::load_preview(&manifest_path)
            .expect("external preview package");

        assert_eq!(package.document().format, MeshFormat::Preview);
        assert_eq!(package.document().lods[0].submeshes.len(), 1);
    }

    #[test]
    fn pure_preview_loader_decodes_preview_core_geometry_and_identity_directly() {
        let root = tempdir().expect("root");
        let manifest_path = write_preview_core_package_fixture(root.path());

        let package =
            LoadedCdmwSessionPackage::load_preview(&manifest_path).expect("direct preview package");
        let submesh = &package.document().lods[0].submeshes[0];

        assert_eq!(package.document().parser, "cdmw_preview_core_direct_v1");
        assert_eq!(submesh.name, "helmet");
        assert_eq!(submesh.material, "mat");
        assert_eq!(
            submesh.positions,
            vec![[11.0, 20.0, 30.0], [10.0, 21.0, 30.0], [10.0, 20.0, 31.0]]
        );
        assert_eq!(submesh.indices, vec![0, 1, 2]);
        assert_eq!(submesh.source_vertex_indices, vec![7, 8, 9]);
        assert_eq!(submesh.vertex_stride, 92);
        assert_eq!(submesh.layout, "preview_core_f32x23_le");
    }

    #[test]
    fn layer_uv_roundtrip_and_legacy_identity() {
        let root = tempdir().unwrap();
        let path = write_preview_core_package_fixture(root.path());
        let mut manifest: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        let affine = [19.0, 2.0, -2.0, 19.0, -8.0, -10.0];
        manifest["preview_core_material_graph"]["materials"][0]["layers"][0]["uv_transform"] =
            json!(affine);
        let graph: PreviewCoreMaterialGraph =
            serde_json::from_value(manifest["preview_core_material_graph"].clone()).unwrap();
        let roundtrip: PreviewCoreMaterialGraph =
            serde_json::from_slice(&serde_json::to_vec(&graph).unwrap()).unwrap();
        assert_eq!(
            roundtrip.materials[0].layers[0].sampling_transform(),
            affine
        );
        for (field, value) in [("blend_flags", json!(16)), ("blend_opacity", json!(-0.1))] {
            manifest["preview_core_material_graph"]["materials"][0]["layers"][0][field] = value;
            fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
            assert!(LoadedCdmwSessionPackage::load_preview(&path).is_err());
            manifest["preview_core_material_graph"]["materials"][0]["layers"][0]
                .as_object_mut()
                .unwrap()
                .remove(field);
        }
        fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        LoadedCdmwSessionPackage::load_preview(&path).expect("v5 transform");
        for bad in [json!([1e7, 0, 0, 1, 0, 0]), json!([1, 0, 0, 1, 0])] {
            manifest["preview_core_material_graph"]["materials"][0]["layers"][0]["uv_transform"] =
                bad;
            fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
            assert!(LoadedCdmwSessionPackage::load_preview(&path).is_err());
        }
        manifest["preview_core_geometry"]["material_graph_version"] = json!(4);
        manifest["material_contract"]["graph_version"] = json!(4);
        manifest["preview_core_material_graph"]["graph_version"] = json!(4);
        manifest["preview_core_material_graph"]["materials"][0]["layers"][0]
            .as_object_mut()
            .unwrap()
            .remove("uv_transform");
        let graph: PreviewCoreMaterialGraph =
            serde_json::from_value(manifest["preview_core_material_graph"].clone()).unwrap();
        assert_eq!(
            graph.materials[0].layers[0].sampling_transform(),
            [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        );
        fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        LoadedCdmwSessionPackage::load_preview(&path).expect("legacy v4 without transform");
        manifest["preview_core_geometry"]["material_graph_version"] = json!(5);
        fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        assert!(
            LoadedCdmwSessionPackage::load_preview(&path).is_err(),
            "mixed versions"
        );
    }

    #[test]
    fn pure_preview_loader_rejects_changed_preview_core_geometry() {
        let root = tempdir().expect("root");
        let manifest_path = write_preview_core_package_fixture(root.path());
        let manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).expect("manifest bytes"))
                .expect("manifest JSON");
        let geometry_name = manifest["preview_core_geometry"]["batches"][0]["vertices"]["path"]
            .as_str()
            .expect("geometry path");
        fs::write(
            root.path().join(geometry_name),
            vec![0_u8; PREVIEW_CORE_VERTEX_BYTES * 3],
        )
        .expect("replace geometry");

        let error = LoadedCdmwSessionPackage::load_preview(&manifest_path)
            .expect_err("geometry hash mismatch");

        assert!(error.to_string().contains("SHA-256 does not match"));
    }

    fn write_composite_material_fixture(root: &Path) -> PathBuf {
        let path = write_preview_core_package_fixture(root);
        let mut manifest: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        let geometry = manifest
            .as_object_mut()
            .unwrap()
            .remove("preview_core_geometry")
            .unwrap();
        for batch in geometry["batches"].as_array().unwrap() {
            for role in ["vertices", "identity"] {
                fs::remove_file(root.join(batch[role]["path"].as_str().unwrap())).unwrap();
            }
        }
        let mut document = document();
        let mut anchor = document.lods[0].submeshes[0].clone();
        anchor.name = "anchor".into();
        anchor.material = "anchor".into();
        document.lods[0].submeshes.insert(0, anchor);
        let bytes = serde_json::to_vec(&document).unwrap();
        fs::write(root.join("document.json"), &bytes).unwrap();
        manifest["document"]["byte_length"] = json!(bytes.len());
        manifest["document"]["sha256"] = json!(sha256_upper(&bytes));
        manifest["textures"][0]["material_indices_by_lod"] = json!([[1]]);
        manifest["material_presentations"][0]["material_index"] = json!(1);
        manifest["preview_core_material_graph"]["materials"][0]["material_index"] = json!(1);
        manifest["preview_core_material_graph"]["materials"][0]["material_slot_index"] = json!(0);
        manifest["preview_core_material_graph"]["quality"] = json!("full");
        manifest["preview_core_material_graph"]["resources_included"] = json!(true);
        manifest["preview_core_material_graph"]["materials"][0]["layers"][0]["diffuse"] =
            manifest["textures"][0]["file"].clone();
        fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        path
    }

    #[test]
    fn pure_preview_loader_composes_native_layers_with_document_placement_geometry() {
        let root = tempdir().unwrap();
        let path = write_composite_material_fixture(root.path());
        let package =
            LoadedCdmwSessionPackage::load_preview(&path).expect("combined material graph");
        assert_eq!(package.document().lods[0].submeshes.len(), 2);
        assert_eq!(package.document().lods[0].submeshes[0].material, "anchor");
        assert_eq!(
            package
                .manifest()
                .preview_core_material_graph
                .as_ref()
                .unwrap()
                .materials[0]
                .material_index,
            1
        );
        assert_eq!(
            package
                .manifest()
                .preview_core_material_graph
                .as_ref()
                .unwrap()
                .materials[0]
                .authoring_channels,
            0
        );
        assert!(!package.textures.is_empty());

        let mut manifest: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        manifest["preview_core_material_graph"]["materials"][0]["authoring_channels"] = json!(1);
        fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        let painted = LoadedCdmwSessionPackage::load_preview(&path).expect("owned alpha channel");
        assert_eq!(
            painted
                .manifest()
                .preview_core_material_graph
                .as_ref()
                .unwrap()
                .materials[0]
                .authoring_channels,
            1
        );
        assert_eq!(painted.document(), package.document());
    }

    #[test]
    fn pure_preview_loader_rejects_wrong_composite_material_ownership() {
        for (field, value) in [
            ("material_index", json!(0)),
            ("material_slot_index", json!(999)),
            ("material_name", json!("other")),
            ("authoring_channels", json!(4)),
        ] {
            let root = tempdir().unwrap();
            let path = write_composite_material_fixture(root.path());
            let mut manifest: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
            manifest["preview_core_material_graph"]["materials"][0][field] = value;
            fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
            let error =
                LoadedCdmwSessionPackage::load_preview(&path).expect_err("wrong material owner");
            assert!(error.to_string().contains("ownership"));
        }
    }

    #[test]
    fn authoring_layers_load_and_material_updates_revalidate_ownership() {
        let root = tempdir().unwrap();
        let path = write_composite_material_fixture(root.path());
        let mut manifest: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        manifest["schema"] = json!(PACKAGE_SCHEMA);
        manifest["protocol"] = json!(PROTOCOL);
        manifest["edit_backend"] = json!(EDIT_BACKEND);
        fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        let package = LoadedCdmwSessionPackage::load(&path).expect("owned authoring layers");
        assert!(package.manifest.preview_core_geometry.is_none());
        assert!(!package.textures.is_empty());
        assert_eq!(
            package
                .manifest
                .preview_core_material_graph
                .as_ref()
                .unwrap()
                .materials[0]
                .material_index,
            1
        );
        read_updated_materials(&package.root, &package.manifest, package.document())
            .expect("Undo rehydrates original layers");
        for (field, value) in [
            ("material_index", json!(0)),
            ("material_slot_index", json!(999)),
            ("material_name", json!("other")),
            ("authoring_channels", json!(4)),
        ] {
            let mut changed = manifest.clone();
            changed["preview_core_material_graph"]["materials"][0][field] = value;
            let changed: SessionManifest = serde_json::from_value(changed).unwrap();
            assert!(
                read_updated_materials(&package.root, &changed, package.document())
                    .unwrap_err()
                    .to_string()
                    .contains("ownership")
            );
        }
        let mut edited = package.manifest.clone();
        edited.preview_core_material_graph = None;
        edited.material_contract = Value::Null;
        let (textures, layers) =
            read_updated_materials(&package.root, &edited, package.document()).unwrap();
        assert!(!textures.is_empty());
        assert!(
            layers.is_empty(),
            "edited material state clears native layers"
        );
    }

    #[test]
    fn a_material_reload_does_not_read_reference_piece_textures() {
        let root = tempdir().unwrap();
        let path = write_composite_material_fixture(root.path());
        let mut manifest: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        manifest["schema"] = json!(PACKAGE_SCHEMA);
        manifest["protocol"] = json!(PROTOCOL);
        manifest["edit_backend"] = json!(EDIT_BACKEND);
        fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        let package = LoadedCdmwSessionPackage::load(&path).expect("package");
        let mut with_piece = package.manifest.clone();
        // The piece's texture: a copy of the main one under its own name.
        let mut piece_texture = with_piece.textures[0].clone();
        // An owned texture name: texture-<index>-<12 hex>.dds, in the package folder.
        let piece_path = "texture-0099-0123456789ab.dds".to_owned();
        fs::copy(
            package.root.join(&piece_texture.file.path),
            package.root.join(&piece_path),
        )
        .unwrap();
        piece_texture.file.path = piece_path;
        let piece_key = serde_json::to_vec(&piece_texture.file).unwrap();
        with_piece.reference_pieces.push(ReferencePieceManifest {
            index: 1,
            name: "piece".to_owned(),
            role: "reference".to_owned(),
            document: piece_texture.file.clone(),
            textures: vec![piece_texture],
            material_presentations: Vec::new(),
            preview_core_material_graph: None,
        });
        let none = HashMap::new();
        let loaded =
            prefetch_texture_sources(&package.root, &with_piece, &|| false, &none, true).unwrap();
        assert!(
            loaded.contains_key(&piece_key),
            "a package load reads the piece's textures"
        );
        let reload =
            prefetch_texture_sources(&package.root, &with_piece, &|| false, &none, false).unwrap();
        assert!(
            !reload.contains_key(&piece_key),
            "a material reload leaves them alone"
        );
        read_updated_materials(&package.root, &with_piece, package.document())
            .expect("the reload still builds the main document's materials");
    }

    #[test]
    fn authoring_still_refuses_preview_core_geometry() {
        let root = tempdir().unwrap();
        let path = write_preview_core_package_fixture(root.path());
        let mut manifest: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        manifest["schema"] = json!(PACKAGE_SCHEMA);
        manifest["protocol"] = json!(PROTOCOL);
        manifest["edit_backend"] = json!(EDIT_BACKEND);
        fs::write(&path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        assert!(
            LoadedCdmwSessionPackage::load(&path)
                .unwrap_err()
                .to_string()
                .contains("read-only preview")
        );
    }

    #[test]
    fn preview_manifest_accepts_realistic_overlay_payload_above_the_protocol_line_limit() {
        let root = tempdir().expect("root");
        let manifest_path = write_loaded_package_fixture(root.path());
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).expect("read manifest"))
                .expect("parse manifest");
        manifest["state"]["preview_overlays"] =
            Value::String("x".repeat(MAX_CONTROL_LINE_BYTES * 9));
        fs::write(
            &manifest_path,
            serde_json::to_vec(&manifest).expect("manifest bytes"),
        )
        .expect("expanded manifest");
        assert!(
            manifest_path.metadata().expect("manifest metadata").len()
                > MAX_CONTROL_LINE_BYTES as u64 * 8
        );

        let package = LoadedCdmwSessionPackage::load(&manifest_path)
            .expect("large preview manifest remains bounded and loadable");

        assert_eq!(package.manifest().session_id, "capture-session");
    }

    #[test]
    fn pure_package_loader_rejects_a_texture_changed_after_manifest_publication() {
        let root = tempdir().expect("root");
        let manifest_path = write_loaded_package_fixture(root.path());
        let manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).expect("read manifest"))
                .expect("parse manifest");
        let texture_name = manifest["textures"][0]["file"]["path"]
            .as_str()
            .expect("texture path");
        fs::write(root.path().join(texture_name), b"changed").expect("replace texture");

        let error = LoadedCdmwSessionPackage::load(&manifest_path).expect_err("hash mismatch");

        assert!(error.to_string().contains("size does not match"));
    }

    #[test]
    fn element_selection_never_promotes_to_a_whole_part_selection() {
        let document = document();

        let mut face_mesh = WorkingMesh::from_document(&document).expect("face mesh");
        let face = face_mesh
            .faces()
            .next()
            .map(|(handle, _)| handle)
            .expect("face");
        let mut face_selection = cdmw_mesh::Selection::default();
        face_selection.faces.insert(face);
        face_mesh
            .set_selection(face_selection)
            .expect("face selection");
        let face_payload = candidate_selection(&face_mesh).expect("face payload");
        assert_eq!(face_payload.faces_by_submesh["0"], vec![0]);
        assert!(face_payload.source_indices.is_empty());

        let mut edge_mesh = WorkingMesh::from_document(&document).expect("edge mesh");
        let edge = edge_mesh
            .edges()
            .next()
            .map(|(handle, _)| handle)
            .expect("edge");
        let mut edge_selection = cdmw_mesh::Selection::default();
        edge_selection.edges.insert(edge);
        edge_mesh
            .set_selection(edge_selection)
            .expect("edge selection");
        let edge_payload = candidate_selection(&edge_mesh).expect("edge payload");
        assert_eq!(edge_payload.edges_by_submesh["0"].len(), 1);
        assert!(edge_payload.source_indices.is_empty());

        let mut part_mesh = WorkingMesh::from_document(&document).expect("part mesh");
        let mut part_selection = cdmw_mesh::Selection::default();
        part_selection.submeshes.insert(0);
        part_mesh
            .set_selection(part_selection)
            .expect("part selection");
        let part_payload = candidate_selection(&part_mesh).expect("part payload");
        assert_eq!(part_payload.source_indices, vec![0]);
    }

    #[test]
    fn candidate_edits_the_manifest_source_lod_in_a_multi_lod_document() {
        let document =
            cdmw_formats::decode_mesh(&cdmw_formats::synthetic::two_lod_pac(), MeshFormat::Pac)
                .expect("two LOD document");
        let mut mesh = WorkingMesh::from_document_lod(&document, 1).expect("LOD1 mesh");
        let (handle, source_element, position) = mesh
            .vertices()
            .next()
            .map(|(handle, vertex)| {
                let Provenance::Source { element, .. } = vertex.provenance else {
                    panic!("source provenance");
                };
                (handle, element as usize, vertex.position)
            })
            .expect("LOD1 vertex");
        let edited = [position[0] + 3.0, position[1], position[2]];
        mesh.apply_positions(&std::collections::HashMap::from([(handle, edited)]))
            .expect("edit LOD1");

        let candidate = build_candidate("session", &document, &mesh, 1).expect("LOD1 candidate");

        assert_eq!(candidate.submeshes.len(), document.lods[1].submeshes.len());
        assert_eq!(candidate.submeshes[0].positions[source_element], edited);
        assert_ne!(
            candidate.submeshes[0].positions, document.lods[0].submeshes[0].positions,
            "candidate was built from LOD0"
        );
    }

    #[test]
    fn owned_mesh_slider_profiles_are_allowed_but_remain_bounded_and_isolated() {
        let root = tempdir().expect("root");
        fs::write(root.path().join("manifest.json"), b"{}").expect("manifest");
        fs::write(root.path().join("unused.json"), b"{}").expect("payload");
        let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 1, 0);
        let presets = root
            .path()
            .join("mesh_slider_profiles")
            .join("presets")
            .join("body");
        fs::create_dir_all(&presets).expect("profile directories");
        fs::write(presets.join("standing.json"), b"{\"values\":{}}").expect("profile payload");

        reject_unexpected_initial_files(root.path(), bridge.manifest(), &document())
            .expect("owned profiles");

        fs::create_dir(root.path().join("unowned-directory")).expect("unowned directory");
        assert!(
            reject_unexpected_initial_files(root.path(), bridge.manifest(), &document()).is_err()
        );
        fs::remove_dir(root.path().join("unowned-directory")).expect("remove unowned directory");

        let oversized = presets.join("oversized.json");
        OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(&oversized)
            .expect("oversized file")
            .set_len(MAX_PROFILE_FILE_BYTES + 1)
            .expect("size oversized file");
        assert!(
            reject_unexpected_initial_files(root.path(), bridge.manifest(), &document()).is_err()
        );
    }

    #[test]
    fn jiggle_reference_is_bounded_owned_and_validated_at_initial_load() {
        let root = tempdir().unwrap();
        let manifest_path = write_loaded_package_fixture(root.path());
        let bytes = b"{\"version\":1}";
        fs::write(root.path().join("jiggle-rig.json"), bytes).unwrap();
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).unwrap()).unwrap();
        let reference = json!({"path": "jiggle-rig.json", "data_type": "jiggle_rig_json",
            "count": 1, "byte_length": bytes.len(), "sha256": sha256_upper(bytes), "content_type": "application/json"});
        manifest["state"]["jiggle"] = json!({"decoded": {"available": true, "file": reference}});
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        LoadedCdmwSessionPackage::load(&manifest_path)
            .expect("owned jiggle snapshot in initial package");
        let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "jiggle", 1, 0);
        assert_eq!(
            bridge
                .jiggle_source(&manifest["state"])
                .unwrap()
                .read()
                .unwrap(),
            bytes
        );
        for (key, bad) in [
            ("path", json!("../jiggle-rig.json")),
            ("count", json!(4097)),
            ("byte_length", json!(32 * 1024 * 1024 + 1)),
            ("data_type", json!("other_json")),
        ] {
            let mut state = manifest["state"].clone();
            state["jiggle"]["decoded"]["file"][key] = bad;
            assert!(bridge.jiggle_source(&state).is_err());
        }
        fs::write(root.path().join("jiggle-rig.json"), b"{\"version\":2}").unwrap();
        assert!(
            bridge
                .jiggle_source(&manifest["state"])
                .unwrap()
                .read()
                .is_err()
        );
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
    }

    #[test]
    fn a_pending_helper_accepts_one_manifest_and_a_session_refuses_a_second() {
        let (pending, host) = PendingSessionInput::for_test();
        assert_eq!(pending.poll().unwrap(), None);
        let open = |manifest: Value| json!({"protocol": PROTOCOL, "event": "open_session", "manifest": manifest});
        for refused in [
            json!({"protocol": "cdmw_rust_preview_protocol_v1", "event": "open_session", "manifest": "m.json"}),
            json!({"protocol": PROTOCOL, "event": "theme_update", "payload": {}}),
            open(json!("")),
            open(json!(7)),
        ] {
            host.send(Incoming::Message(refused.clone())).unwrap();
            assert!(pending.poll().is_err(), "{refused}");
        }
        host.send(Incoming::Message(open(json!("session/manifest.json"))))
            .unwrap();
        assert_eq!(
            pending.poll().unwrap(),
            Some(PendingRequest::Open(PathBuf::from("session/manifest.json")))
        );
        host.send(Incoming::Message(
            json!({"protocol": PROTOCOL, "event": "cancel"}),
        ))
        .unwrap();
        assert_eq!(pending.poll().unwrap(), Some(PendingRequest::Close));
        host.send(Incoming::LocalError("CDMW closed the control input".into()))
            .unwrap();
        assert!(pending.poll().is_err());

        let root = tempdir().unwrap();
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "pending", 3, 0);
        let mut second = open(json!("other/manifest.json"));
        second["session_id"] = json!("pending");
        second["process_generation"] = json!(3);
        let HostEvent::Fatal(reason) = bridge.decode_host_event(second) else {
            panic!("a second open_session must be refused");
        };
        assert!(reason.contains("already has a session"), "{reason}");
    }

    #[test]
    fn large_host_control_payload_is_verified_before_selection_state_is_applied() {
        let root = tempdir().unwrap();
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "selection", 1, 0);
        let payload = json!({"state": {"session_id": "selection", "base_revision": 1,
            "selection": {"source_indices": [0]}, "jiggle": {"bytes": vec![249; 80_000]}}});
        let bytes = serde_json::to_vec(&payload).unwrap();
        assert!(bytes.len() > MAX_CONTROL_LINE_BYTES);
        fs::write(root.path().join("host-control.json"), &bytes).unwrap();
        let reference = json!({"path": "host-control.json", "data_type": "host_control_json",
            "count": 1, "byte_length": bytes.len(), "sha256": sha256_upper(&bytes),
            "content_type": "application/json"});
        let message = json!({"protocol": PROTOCOL, "session_id": "selection", "process_generation": 1,
            "event": "command_result", "request_id": 1, "base_revision": 1, "ok": true,
            "payload": {"payload_file": reference}});
        assert!(serde_json::to_vec(&message).unwrap().len() < MAX_CONTROL_LINE_BYTES);
        let HostEvent::Result {
            payload: received, ..
        } = bridge.decode_host_event(message.clone())
        else {
            panic!("owned selection response was rejected");
        };
        let prepared = bridge
            .prepare_host_result("command_result", 1, "command_result", 1, 1, true, &received)
            .unwrap();
        assert_eq!(prepared.into_parts().1.unwrap(), payload["state"]);
        for (key, bad) in [
            ("path", json!("../host-control.json")),
            ("count", json!(2)),
            ("byte_length", json!(MAX_MANIFEST_BYTES + 1)),
            ("data_type", json!("other_json")),
            ("sha256", json!("0".repeat(64))),
        ] {
            let mut invalid = message.clone();
            invalid["payload"]["payload_file"][key] = bad;
            assert!(matches!(
                bridge.decode_host_event(invalid),
                HostEvent::Fatal(_)
            ));
        }
        fs::write(root.path().join("host-control.json"), b"{}").unwrap();
        assert!(matches!(
            bridge.decode_host_event(message),
            HostEvent::Fatal(_)
        ));
    }

    #[test]
    fn references_reject_path_escape_and_hash_mismatch() {
        let root = tempdir().expect("root");
        let file = root.path().join("document.json");
        fs::write(&file, b"{}").expect("write");
        let reference = FileReference {
            path: "../document.json".to_owned(),
            data_type: "mesh_document_json".to_owned(),
            count: 1,
            byte_length: 2,
            sha256: sha256_upper(b"{}"),
            content_type: "application/json".to_owned(),
        };
        assert!(read_json_reference(root.path(), &reference).is_err());
        let invalid_hash = FileReference {
            path: "document.json".to_owned(),
            sha256: "0".repeat(64),
            ..reference
        };
        assert!(read_json_reference(root.path(), &invalid_hash).is_err());
    }

    #[test]
    fn cdmw_textures_are_hash_checked_parsed_and_bound_to_owned_materials() {
        let root = tempdir().expect("root");
        let bytes = cdmw_texture::synthetic::rgba8_checker_dds();
        let sha256 = sha256_upper(&bytes);
        let name = format!("texture-0000-{}.dds", sha256[..12].to_ascii_lowercase());
        fs::write(root.path().join(&name), &bytes).expect("texture");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 1, 0);
        bridge.manifest.textures = vec![SessionTextureReference {
            label: "body_base.dds".to_owned(),
            role: TextureRole::BaseColor,
            file: FileReference {
                path: name,
                data_type: "dds_texture".to_owned(),
                count: 1,
                byte_length: u64::try_from(bytes.len()).expect("length"),
                sha256,
                content_type: "image/vnd-ms.dds".to_owned(),
            },
            material_indices_by_lod: vec![vec![0]],
        }];

        let resources = read_texture_resources(&bridge.root, bridge.manifest(), &document())
            .expect("validated texture resources");
        assert_eq!(resources.len(), 1);
        assert_eq!(resources[0].role, TextureRole::BaseColor);
        assert_eq!(resources[0].material_indices_by_lod, vec![vec![0]]);
        assert_eq!(
            resources[0].metadata.source_sha256.to_ascii_uppercase(),
            sha256_upper(&resources[0].bytes)
        );
    }

    #[test]
    fn effect_textures_are_hash_checked_deduplicated_files_with_bounded_identities() {
        let root = tempdir().expect("root");
        let manifest_path = write_loaded_package_fixture(root.path());
        let bytes = cdmw_texture::synthetic::rgba8_checker_dds();
        let sha256 = sha256_upper(&bytes);
        let relative = format!("effect_textures/{}.dds", sha256.to_ascii_lowercase());
        fs::create_dir(root.path().join("effect_textures")).expect("effect texture directory");
        fs::write(root.path().join(&relative), &bytes).expect("effect texture");
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).expect("manifest bytes"))
                .expect("manifest JSON");
        let file = json!({
            "path": relative,
            "data_type": "effect_sprite_dds",
            "count": 1,
            "byte_length": bytes.len(),
            "sha256": sha256,
            "content_type": "image/vnd-ms.dds"
        });
        manifest["effect_textures"] = json!([
            {"archive_path": "effect/texture/fire.dds", "file": file.clone()},
            {"archive_path": "effect/texture/fire_alias.dds", "file": file}
        ]);
        fs::write(
            &manifest_path,
            serde_json::to_vec(&manifest).expect("effect manifest bytes"),
        )
        .expect("effect manifest");

        let mut package =
            LoadedCdmwSessionPackage::load(&manifest_path).expect("valid effect texture package");
        let resources = package.take_effect_textures();
        assert_eq!(resources.len(), 2);
        assert_eq!(resources[0].bytes.as_ref(), bytes.as_slice());
        assert_eq!(resources[1].bytes.as_ref(), bytes.as_slice());
        assert!(
            Arc::ptr_eq(&resources[0].bytes, &resources[1].bytes),
            "aliases share one resident allocation as well as one package file"
        );
        assert_eq!(
            fs::read_dir(root.path().join("effect_textures"))
                .expect("effect directory")
                .count(),
            1,
            "aliases share one immutable package resource"
        );

        // A resumed draft's kept texture edits are in the session before the editor starts.
        let edits = root.path().join("texture_edits");
        fs::create_dir(&edits).expect("texture edits directory");
        fs::write(edits.join("4092a553b170619f-r3.dds"), b"DDS ").expect("kept edit");
        fs::write(edits.join("4092a553b170619f-r4.partial"), b"DDS ").expect("edit being written");
        LoadedCdmwSessionPackage::load(&manifest_path)
            .expect("a session with kept texture edits loads");
        fs::write(edits.join("notes.txt"), b"x").expect("stray file");
        assert!(LoadedCdmwSessionPackage::load(&manifest_path).is_err());
        fs::remove_dir_all(&edits).expect("remove texture edits");

        for (field, invalid) in [
            ("path", json!("../escape.dds")),
            ("byte_length", json!(bytes.len() + 1)),
            ("count", json!(2)),
            ("content_type", json!("application/octet-stream")),
        ] {
            let mut invalid_alias = manifest.clone();
            invalid_alias["effect_textures"][1]["file"][field] = invalid;
            fs::write(&manifest_path, serde_json::to_vec(&invalid_alias).unwrap()).unwrap();
            assert!(
                LoadedCdmwSessionPackage::load(&manifest_path).is_err(),
                "a reused hash must still validate alias field {field}"
            );
        }

        let mut normalized_alias = manifest.clone();
        normalized_alias["effect_textures"][1]["file"]["sha256"] =
            json!(sha256.to_ascii_lowercase());
        fs::write(
            &manifest_path,
            serde_json::to_vec(&normalized_alias).unwrap(),
        )
        .unwrap();
        let resources = LoadedCdmwSessionPackage::load(&manifest_path)
            .expect("case-normalized hash alias")
            .take_effect_textures();
        assert!(Arc::ptr_eq(&resources[0].bytes, &resources[1].bytes));

        manifest["effect_textures"][0]["archive_path"] = json!("../escape.dds");
        fs::write(
            &manifest_path,
            serde_json::to_vec(&manifest).expect("invalid effect manifest bytes"),
        )
        .expect("invalid effect manifest");
        let error =
            LoadedCdmwSessionPackage::load(&manifest_path).expect_err("escaped archive identity");
        assert!(error.to_string().contains("archive identity"));
    }

    #[test]
    fn cdmw_material_presentations_are_validated_and_roundtrip_to_the_application() {
        let root = tempdir().expect("root");
        fs::write(root.path().join("unused.json"), b"{}").expect("payload");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 1, 0);
        bridge.manifest.material_presentations = vec![material_presentation()];

        validate_material_presentations(bridge.manifest(), &document())
            .expect("canonical material presentation");
        let presentations = bridge.take_material_presentations();
        assert_eq!(presentations, vec![material_presentation()]);
        assert!(bridge.manifest.material_presentations.is_empty());
    }

    #[test]
    fn cdmw_material_presentations_preserve_opacity_and_select_the_draw_alpha_mode() {
        for mode in ["opaque", "cutout", "blend"] {
            for opacity in [0.0, 0.5, 1.0] {
                let mut row = material_presentation();
                row.alpha_mode = mode.to_owned();
                row.opacity = Some(opacity);
                row.gltf_metallic_roughness = true;
                let factors = crate::cdmw_material_preview_factors(&row);
                let loaded = crate::loaded_cdmw_material_factor(&row, 1);
                assert_eq!(factors.glow_surface_color, Some([1.0, 0.0, 0.0]));
                assert_eq!(loaded.glow_surface_color, factors.glow_surface_color);
                assert_eq!(factors.opacity, Some(opacity));
                assert_eq!(factors.gltf_metallic_roughness, Some(true));
                assert_eq!(
                    loaded.gltf_metallic_roughness,
                    factors.gltf_metallic_roughness
                );
                assert_eq!(factors.alpha_blend, Some(mode == "blend"));
                assert_eq!(
                    factors.alpha_cutoff,
                    if mode == "cutout" {
                        row.alpha_cutoff
                    } else {
                        None
                    }
                );
                assert_eq!(loaded.opacity, factors.opacity);
                assert_eq!(loaded.alpha_blend, factors.alpha_blend);
                assert_eq!(loaded.alpha_cutoff, factors.alpha_cutoff);
            }
        }
    }

    #[test]
    fn cdmw_material_presentations_reject_invalid_category_range_and_index() {
        let mut manifest = CdmwBridge::for_test(
            tempdir().expect("root").path().to_path_buf(),
            "session",
            1,
            0,
        )
        .manifest
        .clone();

        let mut invalid_category = material_presentation();
        invalid_category.material_category = "painted_metal".to_owned();
        manifest.material_presentations = vec![invalid_category];
        assert!(validate_material_presentations(&manifest, &document()).is_err());

        let mut invalid_range = material_presentation();
        invalid_range.roughness = Some(1.01);
        manifest.material_presentations = vec![invalid_range];
        assert!(validate_material_presentations(&manifest, &document()).is_err());

        for opacity in [f32::NAN, -0.01, 1.01] {
            let mut invalid_opacity = material_presentation();
            invalid_opacity.opacity = Some(opacity);
            manifest.material_presentations = vec![invalid_opacity];
            assert!(validate_material_presentations(&manifest, &document()).is_err());
        }

        let mut invalid_tint = material_presentation();
        invalid_tint.texture_tint = Some([0.5, f32::NAN, 0.5]);
        manifest.material_presentations = vec![invalid_tint];
        assert!(validate_material_presentations(&manifest, &document()).is_err());

        let mut invalid_tint_strength = material_presentation();
        invalid_tint_strength.base_tint_strength = Some(1.01);
        manifest.material_presentations = vec![invalid_tint_strength];
        assert!(validate_material_presentations(&manifest, &document()).is_err());

        for color in [[0.5, f32::NAN, 0.5], [1.01, 0.0, 0.0]] {
            let mut invalid_glow = material_presentation();
            invalid_glow.glow_surface_color = Some(color);
            manifest.material_presentations = vec![invalid_glow];
            assert!(validate_material_presentations(&manifest, &document()).is_err());
        }

        let mut invalid_index = material_presentation();
        invalid_index.material_index = 1;
        manifest.material_presentations = vec![invalid_index];
        assert!(validate_material_presentations(&manifest, &document()).is_err());

        let mut valid_skin_detail = material_presentation();
        valid_skin_detail.material_category = "skin".to_owned();
        valid_skin_detail.category_code = 5;
        if let Some(profile) = &mut valid_skin_detail.surface_profile {
            profile.family = "skin".to_owned();
            profile.family_code = 5;
        }
        valid_skin_detail.skin_detail_scale = Some(0.02);
        valid_skin_detail.skin_detail_opacity = Some(1.0);
        manifest.material_presentations = vec![valid_skin_detail.clone()];
        validate_material_presentations(&manifest, &document())
            .expect("real body skin detail factors");

        let mut invalid_skin_scale = valid_skin_detail.clone();
        invalid_skin_scale.skin_detail_scale = Some(0.0);
        manifest.material_presentations = vec![invalid_skin_scale];
        assert!(validate_material_presentations(&manifest, &document()).is_err());

        let mut invalid_skin_opacity = valid_skin_detail;
        invalid_skin_opacity.skin_detail_opacity = Some(1.01);
        manifest.material_presentations = vec![invalid_skin_opacity];
        assert!(validate_material_presentations(&manifest, &document()).is_err());

        manifest.material_presentations = vec![material_presentation(), material_presentation()];
        assert!(validate_material_presentations(&manifest, &document()).is_err());
    }

    #[test]
    fn vertex_inspection_replies_do_not_publish_state_or_advance_revision() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        for ok in [true, false] {
            let decoded = bridge.decode_host_event(json!({
                "event": "vertex_inspect_result", "protocol": PROTOCOL,
                "session_id": "session", "process_generation": 3,
                "request_id": 7, "base_revision": 99, "ok": ok,
                "payload": {"rows": [], "state": {"base_revision": 99}},
                "error": "Inspection unavailable"
            }));
            assert!(
                matches!(decoded, HostEvent::VertexInspection { request_id: 7, ok: actual, .. } if actual == ok)
            );
            assert_eq!(bridge.shadow_revision(), 4);
        }
    }

    #[test]
    fn unmatched_stale_out_of_order_and_replayed_results_cannot_advance_revision() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let state = json!({"session_id": "session", "base_revision": 5});
        let payload = json!({"state": state});

        let decoded = bridge.decode_host_event(json!({
            "event": "command_result",
            "protocol": PROTOCOL,
            "session_id": "session",
            "request_id": 99,
            "base_revision": 99,
            "process_generation": 3,
            "ok": true,
            "payload": {"state": {"session_id": "session", "base_revision": 99}}
        }));
        assert!(matches!(decoded, HostEvent::Result { request_id: 99, .. }));
        assert_eq!(bridge.shadow_revision(), 4);

        assert!(
            bridge
                .prepare_host_result("command_result", 10, "command_result", 9, 5, true, &payload)
                .is_err()
        );
        assert!(
            bridge
                .prepare_host_result(
                    "command_result",
                    10,
                    "transaction_result",
                    10,
                    5,
                    true,
                    &payload,
                )
                .is_err()
        );
        let stale_payload = json!({
            "state": {"session_id": "session", "base_revision": 3}
        });
        assert!(
            bridge
                .prepare_host_result(
                    "command_result",
                    10,
                    "command_result",
                    10,
                    3,
                    true,
                    &stale_payload,
                )
                .is_err()
        );
        assert_eq!(bridge.shadow_revision(), 4);

        let prepared = bridge
            .prepare_host_result(
                "command_result",
                10,
                "command_result",
                10,
                5,
                true,
                &payload,
            )
            .expect("matched result");
        assert_eq!(bridge.shadow_revision(), 4, "prepare must not publish");
        let (revision, _, _) = prepared.into_parts();
        bridge
            .accept_prepared_revision(revision)
            .expect("accept matched result");
        assert_eq!(bridge.shadow_revision(), 5);
        assert!(
            bridge
                .prepare_host_result(
                    "command_result",
                    10,
                    "command_result",
                    10,
                    5,
                    true,
                    &payload,
                )
                .is_err(),
            "accepted request replay was not rejected"
        );
        assert_eq!(bridge.shadow_revision(), 5);
    }

    #[test]
    fn hair_start_empty_checks_identity_and_rejects_retired_styles() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let mut value = json!({"event":"hair_start_empty", "protocol":PROTOCOL, "session_id":"session",
            "request_id":0, "base_revision":4, "process_generation":3});
        assert!(matches!(
            bridge.decode_host_event(value.clone()),
            HostEvent::HairStartEmpty
        ));
        assert_eq!(bridge.shadow_revision(), 4);
        let mut retired = value.clone();
        retired["event"] = json!("hair_preset");
        retired["preset"] = json!("bob");
        assert!(matches!(
            bridge.decode_host_event(retired),
            HostEvent::Fatal(_)
        ));
        assert_eq!(bridge.shadow_revision(), 4);
        value["process_generation"] = json!(2);
        assert!(matches!(
            bridge.decode_host_event(value),
            HostEvent::Fatal(_)
        ));
    }

    #[test]
    fn a_protocol_failure_cancel_names_its_error_on_one_bounded_line() {
        let root = tempdir().expect("session root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 7);
        let messages = bridge.capture_messages_for_test();
        let error = "Preview Core material resource conservation\ndoes not match";
        bridge
            .cancel(&protocol_failure_reason(error))
            .expect("cancel");
        let message = messages
            .recv_timeout(std::time::Duration::from_secs(5))
            .expect("cancel message");
        assert_eq!(message["event"], "cancel");
        assert_eq!(
            message["reason"],
            "protocol failure: Preview Core material resource conservation does not match"
        );
        bridge.cancel(&"x".repeat(5_000)).expect("long cancel");
        let message = messages
            .recv_timeout(std::time::Duration::from_secs(5))
            .expect("long cancel message");
        assert_eq!(
            message["reason"].as_str().map(str::len),
            Some(MAX_CANCEL_REASON_CHARS)
        );
    }

    #[test]
    fn set_camera_takes_finite_numbers_and_reports_only_when_none_are_given() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let base = json!({"event":"set_camera", "protocol":PROTOCOL, "session_id":"session",
            "request_id":0, "base_revision":4, "process_generation":3});
        let mut value = base.clone();
        value["yaw"] = json!(1.5);
        value["distance"] = json!(2.0);
        value["target"] = json!([0.0, 1.0, -2.0]);
        assert!(matches!(
            bridge.decode_host_event(value),
            HostEvent::SetCamera { yaw: Some(yaw), pitch: None, distance: Some(distance),
                target: Some([0.0, 1.0, -2.0]), frame: false }
                if (yaw - 1.5).abs() < 1e-6 && (distance - 2.0).abs() < 1e-6
        ));
        assert!(matches!(
            bridge.decode_host_event(base.clone()),
            HostEvent::SetCamera {
                yaw: None,
                pitch: None,
                distance: None,
                target: None,
                frame: false
            }
        ));
        for (key, bad) in [
            ("distance", json!(0.0)),
            ("distance", json!(-1.0)),
            ("yaw", json!("left")),
            ("target", json!([1.0, 2.0])),
            ("target", json!([1.0, "x", 2.0])),
        ] {
            let mut value = base.clone();
            value[key] = bad;
            assert!(
                matches!(bridge.decode_host_event(value), HostEvent::Fatal(_)),
                "{key}"
            );
        }
    }

    #[test]
    fn set_view_state_takes_only_listed_names_ranges_and_colours() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let base = json!({"event":"set_view_state", "protocol":PROTOCOL, "session_id":"session",
            "request_id":0, "base_revision":4, "process_generation":3});
        let mut value = base.clone();
        value["selection_shape"] = json!("lasso");
        value["selection_xray"] = json!(true);
        value["brush_strength"] = json!(-0.5);
        value["colours"] = json!({"wire": "#102030"});
        value["hide_parts"] = json!([2, 0]);
        value["reset"] = json!("overlay");
        value["lighting_preset"] = json!("studio_fixed");
        value["environment"] = json!("sunset");
        value["wetness"] = json!(0.25);
        value["exposure"] = json!(1.5);
        value["light_rotation"] = json!(-90.0);
        value["world_opacity"] = json!(0.75);
        value["world_blur"] = json!(0.44);
        value["custom_hdri_path"] = json!("C:/tmp/sky.hdr");
        let HostEvent::SetViewState(change) = bridge.decode_host_event(value) else {
            panic!("set_view_state was not taken");
        };
        assert_eq!(change.selection_shape, Some("lasso"));
        assert_eq!(change.selection_xray, Some(true));
        assert_eq!(change.brush_strength, Some(-0.5));
        assert_eq!(change.colours, vec![("wire", [0x10, 0x20, 0x30])]);
        assert_eq!(change.hide_parts, vec![2, 0]);
        assert_eq!(change.reset, Some("overlay"));
        assert_eq!(change.lighting_preset, Some("studio_fixed"));
        assert_eq!(change.environment, Some("sunset"));
        assert_eq!(change.wetness, Some(0.25));
        assert_eq!(change.exposure, Some(1.5));
        assert_eq!(change.light_rotation, Some(-90.0));
        assert_eq!(change.world_opacity, Some(0.75));
        assert_eq!(change.world_blur, Some(0.44));
        assert_eq!(change.custom_hdri_path.as_deref(), Some("C:/tmp/sky.hdr"));
        assert!(matches!(
            bridge.decode_host_event(base.clone()),
            HostEvent::SetViewState(change) if change == ViewStateChange::default()
        ));
        for (key, bad) in [
            ("selection_shape", json!("circle")),
            ("brush_radius", json!(2.0)),
            ("brush_strength", json!(1.5)),
            ("wire_width", json!("thick")),
            ("colours", json!({"wire": "blue"})),
            ("colours", json!({"floor": "#000000"})),
            ("hide_parts", json!([-1])),
            ("selection_xray", json!("yes")),
            ("reset", json!("everything")),
            ("lighting_preset", json!("icon_studio")),
            ("environment", json!("mars")),
            ("wetness", json!(1.5)),
            ("exposure", json!(0.1)),
            ("light_rotation", json!(270.0)),
            ("world_opacity", json!(1.2)),
            ("world_blur", json!(-0.1)),
            ("custom_hdri_path", json!(42)),
        ] {
            let mut value = base.clone();
            value[key] = bad;
            assert!(
                matches!(bridge.decode_host_event(value), HostEvent::Fatal(_)),
                "{key}"
            );
        }
        let mut value = base;
        value["show_parts"] = json!([1]);
        value["hide_parts"] = json!([1]);
        assert!(matches!(
            bridge.decode_host_event(value),
            HostEvent::Fatal(_)
        ));
    }

    #[test]
    fn live_link_bind_pose_cdmw_command_decodes_as_the_pose_preview_checkbox() {
        // The exact message cdmw/ui/live_link/studio_previews.py sends before staging.
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let value = json!({"event":"cdmw_command", "protocol":PROTOCOL, "session_id":"session",
            "request_id":0, "base_revision":4, "process_generation":3,
            "command":"rig_pose_preview", "arguments":{"enabled": false}});
        assert!(matches!(
            bridge.decode_host_event(value),
            HostEvent::CdmwCommand { command: "rig_pose_preview", arguments, .. }
                if arguments == json!({"enabled": false})
        ));
    }

    #[test]
    fn cdmw_command_event_takes_only_the_listed_commands_with_object_arguments() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let mut value = json!({"event":"cdmw_command", "protocol":PROTOCOL, "session_id":"session",
            "request_id":0, "base_revision":4, "process_generation":3,
            "command":"replacement_choose", "arguments":{"scope":"entire", "part_ids":[]}});
        for (name, label) in [
            ("replacement_choose", "Import replacement"),
            ("replacement_apply", "Apply replacement"),
            ("replacement_cancel", "Cancel replacement import"),
            ("export_mesh", "Export mesh"),
        ] {
            value["command"] = json!(name);
            assert!(matches!(
                bridge.decode_host_event(value.clone()),
                HostEvent::CdmwCommand { command, label: l, arguments }
                    if command == name && l == label && arguments["scope"] == "entire"
            ));
            assert_eq!(bridge.shadow_revision(), 4);
        }
        // The editing commands CDMW's AI connections send by name, with their labels.
        for (name, label) in [
            ("select", "Select"),
            ("topology", "Topology"),
            ("mesh_action", "Mesh action"),
            ("configure_output_policy", "Configure output"),
        ] {
            value["command"] = json!(name);
            assert!(matches!(
                bridge.decode_host_event(value.clone()),
                HostEvent::CdmwCommand { command, label: l, .. } if command == name && l == label
            ));
        }
        // The panels' commands, each with its family's label.
        for (name, label) in [
            ("morph_bake", "Morph"),
            ("refit_fit_to_body", "Refit"),
            ("rig_adjust_weight", "Weights"),
            ("rig_set_weight", "Weights"),
            ("rig_pose_apply_preset", "Pose"),
            ("rig_clip_scrub", "Pose"),
            ("rig_paint_stroke", "Weights"),
            ("rig_transfer_reference_weights", "Weights"),
            ("cloth_pin_set", "Cloth"),
            ("layer_rename", "Layer"),
            ("replacement_jiggle", "Replacement"),
        ] {
            value["command"] = json!(name);
            assert!(matches!(
                bridge.decode_host_event(value.clone()),
                HostEvent::CdmwCommand { command, label: l, .. } if command == name && l == label
            ));
        }
        // The output commands (host_output_commands_v1) come with their buttons' labels.
        for (name, label) in [
            ("vertex_edit", "Edit Vertex Parameters"),
            ("hair_begin", "Change hair references"),
            ("hair_texture_export", "Hair texture"),
            ("export_free_edit", "Export Free Edit OBJ"),
            ("import_editable_package", "Import editable package"),
            ("morph_export_recipe", "Save fitting setup"),
            ("morph_export_preset", "Export morph preset"),
            ("replacement_export_rig", "Export rig GLB"),
            ("hair_import_custom", "Import custom hair mesh"),
        ] {
            value["command"] = json!(name);
            assert!(matches!(
                bridge.decode_host_event(value.clone()),
                HostEvent::CdmwCommand { command, label: l, .. } if command == name && l == label
            ));
        }
        // Any other command (session setup, saving), or arguments that are not an
        // object: refused.
        for name in ["finish", "save", "morph_import_preset_dialog", ""] {
            value["command"] = json!(name);
            assert!(matches!(
                bridge.decode_host_event(value.clone()),
                HostEvent::Fatal(_)
            ));
        }
        value["command"] = json!("replacement_cancel");
        value["arguments"] = json!([1, 2]);
        assert!(matches!(
            bridge.decode_host_event(value.clone()),
            HostEvent::Fatal(_)
        ));
        value.as_object_mut().expect("object").remove("arguments");
        assert!(matches!(
            bridge.decode_host_event(value.clone()),
            HostEvent::CdmwCommand { command: "replacement_cancel", arguments, .. } if arguments == json!({})
        ));
        value["process_generation"] = json!(2);
        assert!(matches!(
            bridge.decode_host_event(value),
            HostEvent::Fatal(_)
        ));
    }

    #[test]
    fn editor_control_event_takes_listed_controls_with_a_token_and_object_arguments() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let mut value = json!({"event":"editor_control", "protocol":PROTOCOL, "session_id":"session",
            "request_id":0, "base_revision":4, "process_generation":3,
            "control":"hair", "token":7, "arguments":{"action":"state"}});
        for control in HOST_EDITOR_CONTROLS {
            value["control"] = json!(control);
            assert!(matches!(
                bridge.decode_host_event(value.clone()),
                HostEvent::EditorControl { control: c, token: 7, arguments }
                    if c == control && arguments["action"] == "state"
            ));
            assert_eq!(bridge.shadow_revision(), 4);
        }
        // Without arguments the control gets an empty object.
        let mut bare = value.clone();
        bare.as_object_mut().expect("object").remove("arguments");
        assert!(matches!(
            bridge.decode_host_event(bare),
            HostEvent::EditorControl { arguments, .. } if arguments == json!({})
        ));
        // A control not listed, a missing token or arguments that are not an object: refused.
        for (key, bad) in [
            ("control", json!("session")),
            ("control", json!("")),
            ("token", json!(null)),
            ("token", json!("7")),
            ("arguments", json!([1])),
        ] {
            let mut wrong = value.clone();
            wrong[key] = bad;
            assert!(matches!(
                bridge.decode_host_event(wrong),
                HostEvent::Fatal(_)
            ));
        }
        assert_eq!(host_editor_control("hair"), Some("hair"));
        assert_eq!(host_editor_control("Hair"), None);
    }

    #[test]
    fn hello_lists_the_editor_controls_with_their_capability() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let (sender, receiver) = bounded(4);
        bridge.outbound = sender;
        bridge.announce_hello(1, 2).expect("hello");
        let Outbound::Message(hello) = receiver.recv().expect("hello line") else {
            panic!("missing hello");
        };
        assert!(
            hello["capabilities"]
                .as_array()
                .expect("capabilities")
                .iter()
                .any(|value| value == HOST_EDITOR_CONTROLS_CAPABILITY)
        );
        assert_eq!(hello["editor_controls"], json!(HOST_EDITOR_CONTROLS));
        bridge
            .publish_editor_control(
                7,
                "hair",
                false,
                "Open Hair first",
                json!({"active": false}),
            )
            .expect("answer");
        let Outbound::Message(answer) = receiver.recv().expect("answer line") else {
            panic!("missing answer");
        };
        validate_identity(&answer, bridge.manifest()).unwrap();
        assert_eq!(answer["event"], "editor_control");
        assert_eq!(answer["token"], 7);
        assert_eq!(answer["ok"], false);
        assert_eq!(answer["message"], "Open Hair first");
        assert_eq!(answer["state"]["active"], false);
    }

    #[test]
    fn renderer_recovery_messages_keep_identity_and_shadow_revision() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let (sender, receiver) = bounded(4);
        bridge.outbound = sender;
        for recovered in [false, true] {
            bridge
                .report_renderer_state(recovered, "GPU status")
                .unwrap();
            let Outbound::Message(value) = receiver.recv().unwrap() else {
                panic!("missing renderer state");
            };
            validate_identity(&value, bridge.manifest()).unwrap();
            assert_eq!(value["base_revision"], 4);
            assert_eq!(
                value["event"],
                if recovered {
                    "renderer_recovered"
                } else {
                    "renderer_failed"
                }
            );
        }
        let mut value = json!({"event":"renderer_retry", "protocol":PROTOCOL, "session_id":"session",
            "request_id":0, "base_revision":4, "process_generation":3});
        assert!(matches!(
            bridge.decode_host_event(value.clone()),
            HostEvent::RendererRetry
        ));
        assert_eq!(bridge.shadow_revision(), 4);
        value["process_generation"] = json!(2);
        assert!(matches!(
            bridge.decode_host_event(value),
            HostEvent::Fatal(_)
        ));
    }

    #[test]
    fn focus_request_is_correlated_without_changing_the_authoring_revision() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let mut request = json!({"event":"focus_request", "protocol":PROTOCOL,
            "session_id":"session", "request_id":0, "base_revision":4, "process_generation":3});
        assert!(matches!(
            bridge.decode_host_event(request.clone()),
            HostEvent::Focus
        ));
        assert_eq!(bridge.shadow_revision(), 4);
        request["process_generation"] = json!(2);
        assert!(matches!(
            bridge.decode_host_event(request),
            HostEvent::Fatal(_)
        ));
    }

    #[test]
    fn correlated_theme_update_is_a_non_authoring_host_event() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let decoded = bridge.decode_host_event(json!({
            "event": "theme_update",
            "protocol": PROTOCOL,
            "session_id": "session",
            "request_id": 7,
            "base_revision": 4,
            "process_generation": 3,
            "payload": {"theme": "nord", "variant": "dark"}
        }));
        assert!(matches!(
            decoded,
            HostEvent::Theme(theme)
                if theme.get("theme").and_then(Value::as_str) == Some("nord")
        ));
        assert_eq!(bridge.shadow_revision(), 4);
    }

    #[test]
    fn matched_rejection_prepares_validated_authoritative_recovery_document() {
        let root = tempdir().expect("root");
        let mut authoritative = document();
        authoritative.lods[0].submeshes[0].positions[0] = [7.0, 8.0, 9.0];
        let state = state_with_document(root.path(), "session", 7, &authoritative);
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 2, 6);

        let prepared = bridge
            .prepare_host_result(
                "transaction_result",
                41,
                "transaction_result",
                41,
                7,
                false,
                &json!({"state": state}),
            )
            .expect("validated recovery");
        assert_eq!(bridge.shadow_revision(), 6, "prepare advanced revision");
        let (revision, recovered_state, recovered_document) = prepared.into_parts();
        assert_eq!(recovered_state.expect("state")["base_revision"], 7);
        assert_eq!(
            recovered_document.expect("document").lods[0].submeshes[0].positions[0],
            [7.0, 8.0, 9.0]
        );
        bridge
            .accept_prepared_revision(revision)
            .expect("publish recovery revision");
        assert_eq!(bridge.shadow_revision(), 7);
    }

    #[test]
    fn rejection_without_matching_recovery_identity_is_refused() {
        let root = tempdir().expect("root");
        let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 2, 6);
        for payload in [
            json!({}),
            json!({"state": {"session_id": "other", "base_revision": 6}}),
            json!({"state": {"session_id": "session", "base_revision": 5}}),
        ] {
            assert!(
                bridge
                    .prepare_host_result(
                        "command_result",
                        5,
                        "command_result",
                        5,
                        6,
                        false,
                        &payload,
                    )
                    .is_err()
            );
            assert_eq!(bridge.shadow_revision(), 6);
        }
    }

    #[test]
    fn state_snapshot_is_single_use_and_cannot_replay_after_publication() {
        let root = tempdir().expect("root");
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 2, 4);
        let state = json!({"session_id": "session", "base_revision": 4});
        let prepared = bridge
            .prepare_state_snapshot(state.clone())
            .expect("initial state snapshot");
        assert_eq!(bridge.shadow_revision(), 4);
        let (revision, _, _) = prepared.into_parts();
        bridge
            .accept_prepared_revision(revision)
            .expect("publish initial state snapshot");
        assert!(bridge.prepare_state_snapshot(state).is_err());
        assert_eq!(bridge.shadow_revision(), 4);
    }
    #[test]
    fn hair_incremental_wire_reuses_references_and_publishes_only_changed_vertices() {
        let root = tempdir().unwrap();
        let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "hair-wire", 1, 1);
        let (tx, rx) = bounded(8);
        bridge.outbound = tx;
        let old:HairState=serde_json::from_value(json!({"version":2,"revision":1,"scalp":{"identity":"head","positions":[[0,0,0],[1,0,0],[0,1,0]],"triangles":[[0,1,2]]},
            "bound_reference":"head","reference_parts":[],"converted":false,"template":{"path":"hair.pac","sha256":"a".repeat(64),"target_stem":"hair-test","character":"Damiane","physics_profile":"Hair"},
            "groups":[{"id":0,"name":"Hair","part":0,"mode":"generated","width":0.01,"cards_per_guide":1,"uv_rect":[0,0,1,1]}],"guides":[],"bindings":[],"collisions":[]})).unwrap();
        let mut hair = old.clone();
        hair.revision += 1;
        let original = document();
        let mut edited = original.clone();
        edited.lods[0].submeshes[0].positions[1][0] += 0.02;
        edited.lods[0].submeshes[0].normals[1] = [0.0, 1.0, 0.0];
        bridge
            .submit_hair_update(&edited, &hair, &original, Some(&old), "Move lock")
            .unwrap();
        let Outbound::HairTransaction {
            request_id,
            base_revision,
            label,
            candidate,
        } = rx.recv().unwrap()
        else {
            panic!("Missing Hair transaction")
        };
        let mut output = Vec::new();
        write_candidate(
            root.path(),
            "hair-wire",
            1,
            request_id,
            base_revision,
            &label,
            &candidate,
            &mut output,
        )
        .unwrap();
        let envelope: Value = serde_json::from_slice(&output).unwrap();
        let wire: Value = serde_json::from_slice(
            &fs::read(
                root.path()
                    .join(envelope["candidate"]["path"].as_str().unwrap()),
            )
            .unwrap(),
        )
        .unwrap();
        assert_eq!(wire["hair_update"]["parts"], json!([]));
        assert_eq!(
            wire["hair_update"]["vertex_updates"][0]["indices"],
            json!([1])
        );
        assert_eq!(
            wire["hair_update"]["vertex_updates"][0]["normals"],
            json!([[0.0, 1.0, 0.0]])
        );
        assert_eq!(wire["hair_update"]["base_hair_revision"], 1);
        assert_eq!(wire["submeshes"], json!([]));
        assert!(wire["hair"].get("scalp").is_none());
        assert!(wire["hair"].get("bindings").is_none());
        assert!(wire["hair"].get("guides").is_none());
    }
    #[test]
    fn resident_textures_reuse_verified_bytes_and_reject_tampered_files() {
        let dir = tempdir().expect("tempdir");
        let manifest_path = write_loaded_package_fixture(dir.path());
        let first = LoadedCdmwSessionPackage::load(&manifest_path).expect("cold load");
        assert_eq!(first.textures.len(), 1);
        let sha_upper = sha256_upper(&first.textures[0].bytes);
        let resident_arc = Arc::clone(&first.textures[0].bytes);
        let resident = HashMap::from([(sha_upper, Arc::clone(&resident_arc))]);

        let reused =
            LoadedCdmwSessionPackage::load_with_resident_textures(&manifest_path, &resident)
                .expect("resident reuse load");
        assert_eq!(reused.textures.len(), 1);
        assert!(
            Arc::ptr_eq(&resident_arc, &reused.textures[0].bytes),
            "expected resident Arc<[u8]> to be reused without copying"
        );

        // Tampering with the DDS header on disk must fail integrity verification even when
        // the manifest SHA-256 is present in the resident map.
        let manifest_json: Value =
            serde_json::from_slice(&fs::read(&manifest_path).expect("manifest")).expect("json");
        let tex_rel = manifest_json["textures"][0]["file"]["path"]
            .as_str()
            .expect("texture path");
        let tex_path = dir.path().join(tex_rel);
        let mut tampered = fs::read(&tex_path).expect("read dds");
        tampered[4] ^= 0xFF;
        fs::write(&tex_path, &tampered).expect("write tampered dds");
        assert!(
            LoadedCdmwSessionPackage::load_with_resident_textures(&manifest_path, &resident)
                .is_err(),
            "tampered DDS header must be rejected even with resident map entry"
        );
    }

    #[test]
    fn external_effects_overlay_file_is_verified_and_hydrated_for_preview_packages() {
        let root = tempdir().expect("root");
        let manifest_path = write_preview_core_package_fixture(root.path());
        let overlay = json!({
            "schema": 1,
            "emitters": [{"name": "flame", "spawn_volume_type": 5}],
            "spawn_surfaces": {
                "item": {
                    "vertices": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
                    "normals": [[0.0, 0.0, 1.0], [0.0, 0.0, 1.0], [0.0, 0.0, 1.0]],
                    "faces": [[0, 1, 2]],
                    "areas": [0.5]
                }
            }
        });
        let overlay_bytes = serde_json::to_vec(&overlay).expect("overlay bytes");
        let overlay_path = root.path().join("effects_overlay.json");
        fs::write(&overlay_path, &overlay_bytes).expect("write overlay file");
        let mut manifest: Value =
            serde_json::from_slice(&fs::read(&manifest_path).expect("manifest bytes"))
                .expect("manifest JSON");
        manifest["state"] = json!({
            "preview_scene": {
                "renderer_authority": "rust_wgpu_resident_scene",
                "session_id": manifest["session_id"].clone()
            }
        });
        let valid_ref = json!({
            "path": "effects_overlay.json",
            "data_type": "effects_overlay_json",
            "count": 1,
            "byte_length": overlay_bytes.len(),
            "sha256": sha256_upper(&overlay_bytes),
            "content_type": "application/json"
        });
        manifest["effects_overlay_file"] = valid_ref.clone();
        fs::write(&manifest_path, serde_json::to_vec(&manifest).expect("manifest")).unwrap();

        let package =
            LoadedCdmwSessionPackage::load_preview(&manifest_path).expect("external overlay loads");
        let scene = &package.manifest().state["preview_scene"];
        assert_eq!(scene["effects_overlay"], overlay);
        crate::preview_effect_spawn::EffectSurfaces::read(scene, &|| false)
            .expect("hydrated effect surfaces decode");

        // Conflicting inline + external effects_overlay must be rejected.
        let mut conflicting = manifest.clone();
        conflicting["state"]["preview_scene"]["effects_overlay"] = json!({"schema": 1});
        fs::write(&manifest_path, serde_json::to_vec(&conflicting).unwrap()).unwrap();
        assert!(LoadedCdmwSessionPackage::load_preview(&manifest_path).is_err());

        // Non-object payload must be rejected even with a matching hash.
        let bad_json = b"[]";
        let mut non_object = manifest.clone();
        non_object["effects_overlay_file"]["byte_length"] = json!(bad_json.len());
        non_object["effects_overlay_file"]["sha256"] = json!(sha256_upper(bad_json));
        fs::write(&overlay_path, bad_json).unwrap();
        fs::write(&manifest_path, serde_json::to_vec(&non_object).unwrap()).unwrap();
        assert!(LoadedCdmwSessionPackage::load_preview(&manifest_path).is_err());
        fs::write(&overlay_path, &overlay_bytes).unwrap();

        // Invalid reference fields or oversized declarations must be rejected.
        for (field, value) in [
            ("path", json!("../effects_overlay.json")),
            ("data_type", json!("mesh_document_json")),
            ("content_type", json!("application/octet-stream")),
            ("count", json!(0)),
            ("count", json!(2)),
            ("byte_length", json!(0)),
            ("byte_length", json!(MAX_EFFECT_OVERLAY_BYTES + 1)),
            ("sha256", json!("0".repeat(64))),
        ] {
            let mut invalid = manifest.clone();
            invalid["effects_overlay_file"][field] = value;
            fs::write(&manifest_path, serde_json::to_vec(&invalid).unwrap()).unwrap();
            assert!(
                LoadedCdmwSessionPackage::load_preview(&manifest_path).is_err(),
                "invalid field {field}"
            );
        }

        // Authoring packages must reject effects_overlay_file.
        let authoring_root = tempdir().expect("authoring root");
        let authoring_manifest_path = write_loaded_package_fixture(authoring_root.path());
        fs::write(authoring_root.path().join("effects_overlay.json"), &overlay_bytes).unwrap();
        let mut authoring_manifest: Value = serde_json::from_slice(
            &fs::read(&authoring_manifest_path).expect("authoring manifest bytes"),
        )
        .unwrap();
        authoring_manifest["state"] = manifest["state"].clone();
        authoring_manifest["effects_overlay_file"] = valid_ref;
        fs::write(
            &authoring_manifest_path,
            serde_json::to_vec(&authoring_manifest).unwrap(),
        )
        .unwrap();
        assert!(LoadedCdmwSessionPackage::load(&authoring_manifest_path).is_err());

        // Tampered file bytes must fail SHA-256 verification.
        fs::write(&manifest_path, serde_json::to_vec(&manifest).unwrap()).unwrap();
        let mut tampered = overlay_bytes.clone();
        tampered[0] ^= b' ';
        fs::write(&overlay_path, &tampered).unwrap();
        assert!(LoadedCdmwSessionPackage::load_preview(&manifest_path).is_err());
    }
}

#[cfg(test)]
mod live_texture_edit_directory_tests {
    use super::*;

    #[test]
    fn live_texture_edit_names_are_exact() {
        for good in [
            "4092a553b170619f-r3.dds",
            "0123456789abcdef-r123456789.partial",
        ] {
            assert!(live_texture_edit_name(good), "{good}");
        }
        for bad in [
            "4092A553B170619F-r3.dds",
            "4092a553b170619f-r.dds",
            "4092a553b170619f-r1234567890.dds",
            "4092a553b170619-r3.dds",
            "4092a553b170619f-r3.png",
            "4092a553b170619f.dds",
            "../4092a553b170619f-r3.dds",
        ] {
            assert!(!live_texture_edit_name(bad), "{bad}");
        }
    }

    #[test]
    fn the_texture_edits_directory_refuses_folders_and_other_names() {
        let root = tempfile::tempdir().expect("temp dir");
        let edits = root.path().join("texture_edits");
        fs::create_dir(&edits).expect("edits");
        fs::write(edits.join("4092a553b170619f-r3.dds"), b"DDS ").expect("edit");
        validate_live_texture_edits_directory(&edits).expect("plain edit files pass");
        fs::create_dir(edits.join("nested")).expect("nested");
        assert!(validate_live_texture_edits_directory(&edits).is_err());
    }

    #[test]
    fn publish_dropped_file_emits_expected_event_json() {
        let root = tempfile::tempdir().expect("root");
        let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "session", 3, 4);
        let sample = root.path().join("custom.pac");
        let parsed = dropped_file_message(&bridge.manifest, &sample);
        assert_eq!(parsed["event"], "dropped_file");
        assert_eq!(parsed["protocol"], PROTOCOL);
        assert_eq!(parsed["session_id"], "session");
        assert_eq!(parsed["process_generation"], 3);
        assert_eq!(parsed["path"], sample.to_string_lossy().as_ref());
        bridge
            .publish_dropped_file(&sample)
            .expect("publish dropped file");
    }
}

fn dropped_file_message(manifest: &SessionManifest, path: &Path) -> Value {
    json!({
        "event": "dropped_file",
        "protocol": PROTOCOL,
        "session_id": manifest.session_id,
        "process_generation": manifest.process_generation,
        "path": path.to_string_lossy()
    })
}
