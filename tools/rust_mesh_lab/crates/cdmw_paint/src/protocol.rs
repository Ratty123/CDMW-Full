//! JSONL / MCP command schemas for driving `PaintSession`.

use crate::brush::PaintBrush;
use crate::camera::PaintCamera;
use cdmw_bake::BakeConfig;
use cdmw_texel::{BlendMode, ChannelId, DirtyTileRect, MaskGenerator, NoiseParams, ProjectionMode};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub const PAINT_PROTOCOL_VERSION: &str = "cdmw_paint_prototype_v1";

fn default_opacity() -> f32 {
    1.0
}

fn default_dilation() -> u32 {
    8
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "generator", rename_all = "snake_case")]
pub enum MaskGeneratorSpec {
    CurvatureEdgeWear {
        intensity: f32,
        contrast: f32,
        #[serde(default)]
        invert: bool,
    },
    AmbientOcclusionCavity {
        intensity: f32,
        threshold: f32,
        #[serde(default)]
        invert: bool,
    },
    WorldNormalDirection {
        axis: [f32; 3],
        sharpness: f32,
        #[serde(default)]
        bias: f32,
    },
}

impl From<MaskGeneratorSpec> for MaskGenerator {
    fn from(spec: MaskGeneratorSpec) -> Self {
        match spec {
            MaskGeneratorSpec::CurvatureEdgeWear {
                intensity,
                contrast,
                invert,
            } => Self::CurvatureEdgeWear {
                intensity,
                contrast,
                invert,
            },
            MaskGeneratorSpec::AmbientOcclusionCavity {
                intensity,
                threshold,
                invert,
            } => Self::AmbientOcclusionCavity {
                intensity,
                threshold,
                invert,
            },
            MaskGeneratorSpec::WorldNormalDirection {
                axis,
                sharpness,
                bias,
            } => Self::WorldNormalDirection {
                axis,
                sharpness,
                bias,
            },
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "command", rename_all = "snake_case")]
pub enum PaintCommand {
    GetState,
    BakeMaps {
        #[serde(default)]
        config: Option<BakeConfig>,
    },
    AddFillLayer {
        id: String,
        name: String,
        values: BTreeMap<ChannelId, [f32; 4]>,
        #[serde(default)]
        projection: ProjectionMode,
        #[serde(default)]
        noise: Option<NoiseParams>,
        #[serde(default)]
        channel_blends: BTreeMap<ChannelId, BlendMode>,
        #[serde(default = "default_opacity")]
        opacity: f32,
        #[serde(default)]
        mask: Option<MaskGeneratorSpec>,
    },
    AddPaintLayer {
        id: String,
        name: String,
        #[serde(default)]
        channel_blends: BTreeMap<ChannelId, BlendMode>,
        #[serde(default = "default_opacity")]
        opacity: f32,
    },
    SetLayerVisibility {
        layer_id: String,
        visible: bool,
    },
    Stroke3d {
        camera: PaintCamera,
        brush: PaintBrush,
        screen_points: Vec<[f32; 2]>,
    },
    Stroke2d {
        brush: PaintBrush,
        uv_points: Vec<[f32; 2]>,
    },
    Undo,
    Redo,
    ComposeDirty {
        #[serde(default)]
        dirty_tiles: Option<Vec<DirtyTileRect>>,
    },
    ExportPackedMaps {
        #[serde(default = "default_dilation")]
        dilation_radius: u32,
    },
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PaintResponse {
    pub protocol: String,
    pub ok: bool,
    pub revision: u64,
    pub history_index: usize,
    pub history_len: usize,
    pub baked: bool,
    pub stamps_applied: usize,
    pub texels_touched: usize,
    pub dirty_tiles: Vec<DirtyTileRect>,
    pub channel_fingerprints: BTreeMap<ChannelId, String>,
    pub packed_material_sha256: Option<String>,
    pub error: Option<String>,
}
