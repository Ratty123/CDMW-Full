#![forbid(unsafe_code)]

//! Live 3D PBR Texture-Set painting, mesh-map baking, smart masks, and 2D UV canvas
//! integrated inside `cdmw_mesh_lab`.

use super::*;
use crate::cdmw_pbr_paint_apply::{
    BakedPbrApplyInputs, PbrPaintDirectFileSpec, build_baked_pbr_apply_payload,
    build_direct_textures_apply_payload, extract_channel_preview_rgba8, has_non_black_emissive,
    has_non_opaque_alpha, pack_single_channel_into_rgba8,
};
use crate::cdmw_ui::PartHoverTarget;
use cdmw_bake::{BakeConfig, MeshBvh, UvGBuffer, bake_mesh_maps};
use cdmw_paint::{
    DecalImage, DecalMode, DecalPlacement, MOUSE_PRESSURE, PaintBrush, PaintCamera, PaintSession,
    PenPressureCurve, normalize_pen_pressure,
};
use cdmw_render_wgpu::tile_upload::DirtyTilePixelRect;
use cdmw_render_wgpu::{DETAIL_MASK_SLOT, OVERLAY_SLOT};
use cdmw_texel::{
    BakedMeshMaps, BlendMode, ChannelId, DirtyTileRgba8, LayerKind, MaskGenerator, NoiseParams,
    ProjectionMode, Rgba16TileImage, TextureSetStack, pack_crimson_desert_material_rgba8,
    u16_to_u8,
};
use cdmw_texture::{TextureRole, decode_dds_rgba8, encode_rgba8_dds};
use crossbeam_channel::{Receiver, bounded};
use std::collections::BTreeMap;
use std::path::Path;
use std::time::{Duration, Instant};

const LIVE_SYNC_INTERVAL: Duration = Duration::from_millis(50);

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub(super) enum PbrViewChannel {
    #[default]
    PbrResult,
    BaseColor,
    Roughness,
    Metalness,
    BakedAo,
    BakedCurvature,
    WorldNormal,
    Position,
    UvOverlap,
}

impl PbrViewChannel {
    const ALL: [Self; 9] = [
        Self::PbrResult,
        Self::BaseColor,
        Self::Roughness,
        Self::Metalness,
        Self::BakedAo,
        Self::BakedCurvature,
        Self::WorldNormal,
        Self::Position,
        Self::UvOverlap,
    ];

    fn label(self) -> &'static str {
        match self {
            Self::PbrResult => "PBR Result",
            Self::BaseColor => "Base Color",
            Self::Roughness => "Roughness",
            Self::Metalness => "Metalness",
            Self::BakedAo => "Baked AO",
            Self::BakedCurvature => "Baked Curvature",
            Self::WorldNormal => "World Normal",
            Self::Position => "Position",
            Self::UvOverlap => "UV Overlap",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub(super) enum PbrPaintMode {
    #[default]
    FullPbr,
    LiveVer2DetailMask,
    LiveDyeLayerMask,
    LiveVer2Overlay,
    CutoutAlphaMask,
    EyeCoverMask,
}

impl PbrPaintMode {
    fn label(self) -> &'static str {
        match self {
            Self::FullPbr => "Full PBR (Bake Layers)",
            Self::LiveVer2DetailMask => "Detail Mask (Scratches/Grime)",
            Self::LiveDyeLayerMask => "Dye / Layer Mask (RGBA)",
            Self::LiveVer2Overlay => "Ver2 Color Overlay",
            Self::CutoutAlphaMask => "Cutout Alpha Mask",
            Self::EyeCoverMask => "EyeCover / Surface Mask",
        }
    }

    fn is_scalar_mask(self) -> bool {
        matches!(
            self,
            Self::LiveVer2DetailMask
                | Self::LiveDyeLayerMask
                | Self::CutoutAlphaMask
                | Self::EyeCoverMask
        )
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub(super) enum DetailMaskChannel {
    #[default]
    ScratchesRed,
    GrimeGreen,
}

impl DetailMaskChannel {
    fn label(self) -> &'static str {
        match self {
            Self::ScratchesRed => "Scratches (R)",
            Self::GrimeGreen => "Grime (G)",
        }
    }

    fn index(self) -> usize {
        match self {
            Self::ScratchesRed => 0,
            Self::GrimeGreen => 1,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub(super) enum DyeMaskChannel {
    #[default]
    Red,
    Green,
    Blue,
    Alpha,
}

impl DyeMaskChannel {
    fn label(self) -> &'static str {
        match self {
            Self::Red => "Layer R",
            Self::Green => "Layer G",
            Self::Blue => "Layer B",
            Self::Alpha => "Mask Alpha",
        }
    }

    fn index(self) -> usize {
        match self {
            Self::Red => 0,
            Self::Green => 1,
            Self::Blue => 2,
            Self::Alpha => 3,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub(super) enum PbrBrushTool {
    #[default]
    Paint,
    Erase,
    LayerMask,
    Eyedropper,
    Decal,
}

impl PbrBrushTool {
    fn label(self) -> &'static str {
        match self {
            Self::Paint => "Paint",
            Self::Erase => "Erase",
            Self::LayerMask => "Layer Mask",
            Self::Eyedropper => "Eyedropper",
            Self::Decal => "Decal",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
enum BakeStatus {
    #[default]
    Idle,
    Baking,
    Ready,
}

type BakeThreadOutput = Result<(UvGBuffer, MeshBvh, BakedMeshMaps), String>;

pub(super) struct PbrPaintView {
    pub active: bool,
    pub show_2d_uv_window: bool,
    pub show_uv_wireframe: bool,
    /// Tint texels that overlapping or mirrored UVs share in the 2D UV canvas.
    pub show_uv_overlap: bool,
    /// Why painting this part may land on more than one surface (shown before painting).
    pub overlap_warning: Option<PbrOverlapWarning>,
    pub resolution: u32,
    pub target_material: u32,
    pub paint_mode: PbrPaintMode,
    pub detail_mask_channel: DetailMaskChannel,
    pub dye_mask_channel: DyeMaskChannel,
    pub tool: PbrBrushTool,
    pub layer_mask_reveal: bool,
    pub mask_value: f32,
    pub symmetry_x: bool,
    pub sync_strokes_to_undo: bool,
    pub alt_eyedropper: bool,
    pub view_channel: PbrViewChannel,
    pub brush_color: [u8; 3],
    pub brush_roughness: f32,
    pub brush_metalness: f32,
    pub brush_normal_dir: [f32; 2],
    pub brush_emissive: [u8; 3],
    pub brush_opacity: f32,
    pub paint_base_color: bool,
    pub paint_roughness: bool,
    pub paint_metalness: bool,
    pub paint_normal: bool,
    /// Paint the Height channel (bumps), which height-to-normal turns into normal detail.
    pub paint_height: bool,
    pub brush_height: f32,
    pub height_to_normal: bool,
    pub height_strength: f32,
    pub paint_emissive: bool,
    pub paint_opacity: bool,
    pub world_radius: f32,
    pub uv_radius_px: f32,
    pub hardness: f32,
    pub opacity: f32,
    pub flow: f32,
    /// Pen pressure of the stroke's latest pointer sample (`MOUSE_PRESSURE` for a mouse).
    pub pen_pressure: f32,
    /// Whether the current stroke has had a pen sample with pressure.
    pub pen_seen: bool,
    pub pressure_curve: PenPressureCurve,
    /// The PNG the Decal tool stamps, with its file name.
    pub decal_image: Option<DecalImage>,
    pub decal_name: String,
    pub decal_placement: DecalPlacement,
    pub backface_cull: bool,
    pub occlusion_cull: bool,
    pub active_layer_id: String,
    pub session: Option<PaintSession>,
    pub base_color_source: Option<String>,
    pub material_source: Option<String>,
    pub normal_source: Option<String>,
    pub orig_base_color_sha: Option<String>,
    pub orig_material_sha: Option<String>,
    pub orig_normal_sha: Option<String>,
    pub orig_layer_mask_sha: Option<String>,
    pub orig_detail_mask_sha: Option<String>,
    pub orig_overlay_sha: Option<String>,
    pub orig_target_rgba: Option<Vec<u8>>,
    pub session_has_layer_set: bool,
    pub session_normal_y_inverted: bool,
    pub session_had_cutout_alpha: bool,
    pub orig_emissive_single_channel: bool,
    pub saved_view_mode_before_diagnostic: Option<ViewMode>,
    pub session_part_name: String,
    pub session_material_name: String,
    pub base_color_slot: Option<usize>,
    pub material_slot: Option<usize>,
    pub normal_slot: Option<usize>,
    pub emissive_slot: Option<usize>,
    pub writable_slots_ready: bool,
    pub mesh_diag: f32,
    pub session_material: Option<u32>,
    pub material_auto_picked: bool,
    pub last_missed_material: Option<u32>,
    bake_rx: Option<(u64, String, Receiver<BakeThreadOutput>)>,
    bake_status: BakeStatus,
    uv_preview_texture: Option<egui::TextureHandle>,
    uv_preview_revision: u64,
    uv_preview_channel: PbrViewChannel,
    uv_preview_wireframe: bool,
    uv_preview_overlap: bool,
    uv_wireframe_rgba: Vec<u8>,
    last_live_sync: Option<Instant>,
    pub(super) stroke_in_flight: bool,
    stroke_stamps_total: usize,
    stroke_texels_total: usize,
    pub(super) uv_drag_active: bool,
    layer_counter: u64,
    apply_sequence: u64,
    pub browsing_saved_active: bool,
    pub finish_waiting: bool,
    pub session_generation: u64,
    pub synced_geometry_revision: u64,
    pub synced_topology_generation: u64,
    opacity_drag_layer: Option<(String, f32)>,
    /// The part's kept layers in the session folder (CDMW keeps them in the draft).
    pub persist: crate::cdmw_pbr_paint_persist::PbrPaintPersist,
    pub last_message: String,
}

impl Default for PbrPaintView {
    fn default() -> Self {
        Self {
            active: false,
            browsing_saved_active: false,
            finish_waiting: false,
            session_generation: 0,
            synced_geometry_revision: 0,
            synced_topology_generation: 0,
            opacity_drag_layer: None,
            show_2d_uv_window: false,
            show_uv_wireframe: true,
            show_uv_overlap: false,
            overlap_warning: None,
            resolution: 512,
            target_material: 0,
            paint_mode: PbrPaintMode::FullPbr,
            detail_mask_channel: DetailMaskChannel::ScratchesRed,
            dye_mask_channel: DyeMaskChannel::Red,
            tool: PbrBrushTool::Paint,
            layer_mask_reveal: true,
            mask_value: 1.0,
            symmetry_x: false,
            sync_strokes_to_undo: true,
            alt_eyedropper: false,
            view_channel: PbrViewChannel::PbrResult,
            brush_color: [200, 90, 48],
            brush_roughness: 0.35,
            brush_metalness: 0.85,
            brush_normal_dir: [0.0, 0.35],
            brush_emissive: [255, 160, 48],
            brush_opacity: 0.5,
            paint_base_color: true,
            paint_roughness: true,
            paint_metalness: true,
            paint_normal: false,
            paint_height: false,
            brush_height: 1.0,
            height_to_normal: true,
            height_strength: cdmw_texel::HeightToNormal::default().strength,
            paint_emissive: false,
            paint_opacity: false,
            world_radius: 0.15,
            uv_radius_px: 14.0,
            hardness: 0.8,
            opacity: 1.0,
            flow: 1.0,
            pen_pressure: MOUSE_PRESSURE,
            pen_seen: false,
            pressure_curve: PenPressureCurve::default(),
            decal_image: None,
            decal_name: String::new(),
            decal_placement: DecalPlacement::default(),
            backface_cull: false,
            occlusion_cull: true,
            active_layer_id: "paint_1".to_owned(),
            session: None,
            base_color_source: None,
            material_source: None,
            normal_source: None,
            orig_base_color_sha: None,
            orig_material_sha: None,
            orig_normal_sha: None,
            orig_layer_mask_sha: None,
            orig_detail_mask_sha: None,
            orig_overlay_sha: None,
            orig_target_rgba: None,
            session_has_layer_set: false,
            session_normal_y_inverted: false,
            session_had_cutout_alpha: false,
            orig_emissive_single_channel: false,
            saved_view_mode_before_diagnostic: None,
            session_part_name: String::new(),
            session_material_name: String::new(),
            base_color_slot: None,
            material_slot: None,
            normal_slot: None,
            emissive_slot: None,
            writable_slots_ready: false,
            mesh_diag: 2.0,
            session_material: None,
            material_auto_picked: false,
            last_missed_material: None,
            bake_rx: None,
            bake_status: BakeStatus::Idle,
            uv_preview_texture: None,
            uv_preview_revision: 0,
            uv_preview_channel: PbrViewChannel::PbrResult,
            uv_preview_wireframe: true,
            uv_preview_overlap: false,
            uv_wireframe_rgba: Vec::new(),
            last_live_sync: None,
            stroke_in_flight: false,
            stroke_stamps_total: 0,
            stroke_texels_total: 0,
            uv_drag_active: false,
            layer_counter: 1,
            apply_sequence: 0,
            persist: crate::cdmw_pbr_paint_persist::PbrPaintPersist::default(),
            last_message: String::new(),
        }
    }
}

impl PbrPaintView {
    pub fn reset(&mut self) {
        self.session_generation = self.session_generation.wrapping_add(1);
        self.active = false;
        self.browsing_saved_active = false;
        self.finish_waiting = false;
        self.synced_geometry_revision = 0;
        self.synced_topology_generation = 0;
        self.opacity_drag_layer = None;
        self.session = None;
        self.paint_mode = PbrPaintMode::FullPbr;
        self.tool = PbrBrushTool::Paint;
        self.base_color_source = None;
        self.material_source = None;
        self.normal_source = None;
        self.orig_base_color_sha = None;
        self.orig_material_sha = None;
        self.orig_normal_sha = None;
        self.orig_layer_mask_sha = None;
        self.orig_detail_mask_sha = None;
        self.orig_overlay_sha = None;
        self.orig_target_rgba = None;
        self.session_has_layer_set = false;
        self.session_normal_y_inverted = false;
        self.session_had_cutout_alpha = false;
        self.orig_emissive_single_channel = false;
        self.saved_view_mode_before_diagnostic = None;
        self.session_part_name.clear();
        self.session_material_name.clear();
        self.base_color_slot = None;
        self.material_slot = None;
        self.normal_slot = None;
        self.emissive_slot = None;
        self.writable_slots_ready = false;
        self.mesh_diag = 2.0;
        self.session_material = None;
        self.material_auto_picked = false;
        self.last_missed_material = None;
        self.bake_rx = None;
        self.bake_status = BakeStatus::Idle;
        self.uv_preview_texture = None;
        self.uv_preview_revision = 0;
        self.uv_wireframe_rgba.clear();
        self.overlap_warning = None;
        self.stroke_in_flight = false;
        self.stroke_stamps_total = 0;
        self.stroke_texels_total = 0;
        self.uv_drag_active = false;
        self.apply_sequence = 0;
        // A save already running still arrives and is reported.
        self.persist.forget_part();
        self.last_message.clear();
    }

    #[must_use]
    pub fn is_painting_active(&self) -> bool {
        self.active && self.session.is_some()
    }

    pub(super) fn gesture_active(&self) -> bool {
        self.stroke_in_flight || self.uv_drag_active
    }

    /// The history targeted by Undo while the 3D paint tool is active.
    pub(super) fn active_history_counts(&self) -> Option<(u64, u64)> {
        if !self.active {
            return None;
        }
        let history = self.session.as_ref()?.history();
        let cursor = history.index();
        Some((cursor as u64, history.len().saturating_sub(cursor + 1) as u64))
    }

    fn next_layer_id(&mut self, prefix: &str) -> String {
        self.layer_counter += 1;
        format!("{prefix}_{}", self.layer_counter)
    }

    fn current_brush(&self) -> PaintBrush {
        let mut channels = BTreeMap::new();
        let paint_mask = self.tool == PbrBrushTool::LayerMask;
        let erase = self.tool == PbrBrushTool::Erase;

        if paint_mask {
            let v = if self.layer_mask_reveal { 1.0 } else { 0.0 };
            channels.insert(ChannelId::BaseColor, [v, v, v, 1.0]);
        } else if self.paint_mode.is_scalar_mask() {
            let v = self.mask_value.clamp(0.0, 1.0);
            channels.insert(ChannelId::BaseColor, [v, v, v, 1.0]);
        } else if self.paint_mode == PbrPaintMode::LiveVer2Overlay {
            channels.insert(
                ChannelId::BaseColor,
                [
                    f32::from(self.brush_color[0]) / 255.0,
                    f32::from(self.brush_color[1]) / 255.0,
                    f32::from(self.brush_color[2]) / 255.0,
                    1.0,
                ],
            );
        } else {
            if self.paint_base_color {
                channels.insert(
                    ChannelId::BaseColor,
                    [
                        f32::from(self.brush_color[0]) / 255.0,
                        f32::from(self.brush_color[1]) / 255.0,
                        f32::from(self.brush_color[2]) / 255.0,
                        1.0,
                    ],
                );
            }
            if self.paint_roughness {
                let r = self.brush_roughness.clamp(0.0, 1.0);
                channels.insert(ChannelId::Roughness, [r, r, r, 1.0]);
            }
            if self.paint_metalness {
                let m = self.brush_metalness.clamp(0.0, 1.0);
                channels.insert(ChannelId::Metalness, [m, m, m, 1.0]);
            }
            if self.paint_normal {
                let nx = self.brush_normal_dir[0].clamp(-0.95, 0.95);
                let raw_y = self.brush_normal_dir[1].clamp(-0.95, 0.95);
                let ny = if self.session_normal_y_inverted {
                    -raw_y
                } else {
                    raw_y
                };
                let n = Vec3::new(nx, ny, (1.0 - nx * nx - ny * ny).max(0.01).sqrt()).normalize();
                channels.insert(
                    ChannelId::Normal,
                    [n.x * 0.5 + 0.5, n.y * 0.5 + 0.5, n.z * 0.5 + 0.5, 1.0],
                );
            }
            if self.paint_height {
                let h = self.brush_height.clamp(0.0, 1.0);
                channels.insert(ChannelId::Height, [h, h, h, 1.0]);
            }
            if self.paint_emissive {
                channels.insert(
                    ChannelId::Emissive,
                    [
                        f32::from(self.brush_emissive[0]) / 255.0,
                        f32::from(self.brush_emissive[1]) / 255.0,
                        f32::from(self.brush_emissive[2]) / 255.0,
                        1.0,
                    ],
                );
            }
            if self.paint_opacity {
                let op = self.brush_opacity.clamp(0.0, 1.0);
                channels.insert(ChannelId::Opacity, [op, op, op, 1.0]);
            }
        }
        PaintBrush {
            world_radius: self.world_radius.max(1e-4),
            uv_radius_px: self.uv_radius_px.max(1.0),
            hardness: self.hardness.clamp(0.0, 1.0),
            opacity: self.opacity.clamp(0.0, 1.0),
            flow: self.flow.clamp(0.0, 1.0),
            spacing: 0.25,
            backface_cull: self.backface_cull,
            occlusion_cull: self.occlusion_cull,
            channels,
            target_layer_id: self.active_layer_id.clone(),
            paint_mask,
            erase,
            symmetry_x: self.symmetry_x,
        }
    }

    /// The brush at the stroke's current pen pressure.
    fn pressure_brush(&self) -> PaintBrush {
        self.current_brush()
            .with_pressure(self.pen_pressure, &self.pressure_curve)
    }

    /// Take the pen pressure from this frame's pointer samples. winit reads it with
    /// `GetPointerPenInfo` on `WM_POINTERDOWN`/`WM_POINTERUPDATE` and egui hands it on as a
    /// touch force; a mouse sends none, so a stroke starts at `MOUSE_PRESSURE`.
    pub(super) fn take_pen_pressure(&mut self, events: &[egui::Event], stroke_starts: bool) {
        if stroke_starts {
            self.pen_pressure = MOUSE_PRESSURE;
            self.pen_seen = false;
        }
        if let Some(force) = latest_pen_force(events) {
            self.pen_pressure = normalize_pen_pressure(force);
            self.pen_seen = force.is_some();
        }
    }

    fn apply_sampled_channels(&mut self, sampled: &BTreeMap<ChannelId, [f32; 4]>) {
        if let Some(bc) = sampled.get(&ChannelId::BaseColor) {
            if self.paint_mode.is_scalar_mask() {
                self.mask_value = bc[0].clamp(0.0, 1.0);
            } else {
                self.brush_color = [
                    (bc[0].clamp(0.0, 1.0) * 255.0).round() as u8,
                    (bc[1].clamp(0.0, 1.0) * 255.0).round() as u8,
                    (bc[2].clamp(0.0, 1.0) * 255.0).round() as u8,
                ];
            }
        }
        if !self.paint_mode.is_scalar_mask() {
            if let Some(r) = sampled.get(&ChannelId::Roughness) {
                self.brush_roughness = r[0].clamp(0.0, 1.0);
            }
            if let Some(m) = sampled.get(&ChannelId::Metalness) {
                self.brush_metalness = m[0].clamp(0.0, 1.0);
            }
            if let Some(em) = sampled.get(&ChannelId::Emissive) {
                self.brush_emissive = [
                    (em[0].clamp(0.0, 1.0) * 255.0).round() as u8,
                    (em[1].clamp(0.0, 1.0) * 255.0).round() as u8,
                    (em[2].clamp(0.0, 1.0) * 255.0).round() as u8,
                ];
            }
        }
    }
}

pub(super) fn orbit_camera_to_paint_camera(
    camera: &OrbitCamera,
    rectangle: egui::Rect,
) -> PaintCamera {
    // Paint turns Tattoos off, and only Tattoos mirrors the view.
    debug_assert!(!camera.mirrored());
    let eye = camera.eye();
    let target = camera.target();
    let distance = (eye - target).length().max(1e-3);
    let near = (distance * 0.001).max(1e-4);
    let far = (distance * 16.0).max(near + 100.0);
    PaintCamera {
        eye: eye.to_array(),
        target: target.to_array(),
        up: camera.up().to_array(),
        fov_y_radians: camera.vertical_field_of_view(),
        near,
        far,
        viewport_width: rectangle.width().round().max(1.0) as u32,
        viewport_height: rectangle.height().round().max(1.0) as u32,
    }
}

pub(super) fn resize_rgba8_bilinear(
    src: &[u8],
    src_w: u32,
    src_h: u32,
    dst_w: u32,
    dst_h: u32,
) -> Vec<u8> {
    if src_w == dst_w && src_h == dst_h && src.len() == (src_w * src_h * 4) as usize {
        return src.to_vec();
    }
    if src_w == 0 || src_h == 0 || dst_w == 0 || dst_h == 0 || src.is_empty() {
        return vec![0; (dst_w * dst_h * 4) as usize];
    }
    let mut out = vec![0_u8; (dst_w * dst_h * 4) as usize];
    let sx_scale = src_w as f32 / dst_w as f32;
    let sy_scale = src_h as f32 / dst_h as f32;
    for y in 0..dst_h {
        let fy = ((y as f32 + 0.5) * sy_scale - 0.5).clamp(0.0, (src_h - 1) as f32);
        let y0 = fy.floor() as u32;
        let y1 = (y0 + 1).min(src_h - 1);
        let wy = fy - y0 as f32;
        for x in 0..dst_w {
            let fx = ((x as f32 + 0.5) * sx_scale - 0.5).clamp(0.0, (src_w - 1) as f32);
            let x0 = fx.floor() as u32;
            let x1 = (x0 + 1).min(src_w - 1);
            let wx = fx - x0 as f32;

            let p00 = ((y0 * src_w + x0) * 4) as usize;
            let p10 = ((y0 * src_w + x1) * 4) as usize;
            let p01 = ((y1 * src_w + x0) * 4) as usize;
            let p11 = ((y1 * src_w + x1) * 4) as usize;
            let dst_off = ((y * dst_w + x) * 4) as usize;
            for c in 0..4 {
                let top = f32::from(src[p00 + c]) * (1.0 - wx) + f32::from(src[p10 + c]) * wx;
                let bot = f32::from(src[p01 + c]) * (1.0 - wx) + f32::from(src[p11 + c]) * wx;
                let val = top * (1.0 - wy) + bot * wy;
                out[dst_off + c] = val.round().clamp(0.0, 255.0) as u8;
            }
        }
    }
    out
}

pub(super) fn rasterize_uv_wireframe_rgba8(
    snapshot: &DrawSnapshot,
    width: u32,
    height: u32,
    v_flip: bool,
) -> Vec<u8> {
    let mut overlay = vec![0_u8; (width * height * 4) as usize];
    for chunk in snapshot.indices.chunks_exact(3) {
        let i0 = chunk[0] as usize;
        let i1 = chunk[1] as usize;
        let i2 = chunk[2] as usize;
        let (Some(u0), Some(u1), Some(u2)) = (
            snapshot.uvs.get(i0),
            snapshot.uvs.get(i1),
            snapshot.uvs.get(i2),
        ) else {
            continue;
        };
        if !u0[0].is_finite()
            || !u0[1].is_finite()
            || !u1[0].is_finite()
            || !u1[1].is_finite()
            || !u2[0].is_finite()
            || !u2[1].is_finite()
        {
            continue;
        }
        let cx = (u0[0] + u1[0] + u2[0]) / 3.0;
        let cy = (u0[1] + u1[1] + u2[1]) / 3.0;
        let tx = cx.floor();
        let ty = cy.floor();
        let to_px = |uv: &[f32; 2]| -> Option<(i32, i32)> {
            let su = uv[0] - tx;
            let sv_raw = uv[1] - ty;
            let sv = if v_flip { 1.0 - sv_raw } else { sv_raw };
            let px = (su * width as f32 - 0.5).round();
            let py = (sv * height as f32 - 0.5).round();
            if px.abs() > (width as f32 * 4.0) || py.abs() > (height as f32 * 4.0) {
                return None;
            }
            Some((px as i32, py as i32))
        };
        if let (Some(a), Some(b), Some(c)) = (to_px(u0), to_px(u1), to_px(u2)) {
            draw_line_rgba8(&mut overlay, width, height, a, b, [255, 255, 255, 190]);
            draw_line_rgba8(&mut overlay, width, height, b, c, [255, 255, 255, 190]);
            draw_line_rgba8(&mut overlay, width, height, c, a, [255, 255, 255, 190]);
        }
    }
    overlay
}

fn draw_line_rgba8(
    buf: &mut [u8],
    width: u32,
    height: u32,
    start: (i32, i32),
    end: (i32, i32),
    rgba: [u8; 4],
) {
    let mut x0 = start.0;
    let mut y0 = start.1;
    let x1 = end.0;
    let y1 = end.1;
    let dx = (x1 - x0).abs();
    let dy = -(y1 - y0).abs();
    let sx = if x0 < x1 { 1 } else { -1 };
    let sy = if y0 < y1 { 1 } else { -1 };
    let mut err = dx + dy;
    let w_i = width as i32;
    let h_i = height as i32;
    loop {
        if w_i > 0 && h_i > 0 {
            let wx = x0.rem_euclid(w_i) as u32;
            let wy = y0.rem_euclid(h_i) as u32;
            let off = ((wy * width + wx) * 4) as usize;
            buf[off..off + 4].copy_from_slice(&rgba);
        }
        if x0 == x1 && y0 == y1 {
            break;
        }
        let e2 = 2 * err;
        if e2 >= dy {
            err += dy;
            x0 += sx;
        }
        if e2 <= dx {
            err += dx;
            y0 += sy;
        }
    }
}

fn filter_snapshot_for_material(snapshot: &DrawSnapshot, target_material: u32) -> DrawSnapshot {
    if snapshot.triangle_materials.is_empty()
        || snapshot
            .triangle_materials
            .iter()
            .all(|&m| m == target_material)
    {
        return snapshot.clone();
    }
    let mut indices = Vec::new();
    let mut triangle_materials = Vec::new();
    for (tri_idx, chunk) in snapshot.indices.chunks_exact(3).enumerate() {
        if snapshot.triangle_materials.get(tri_idx).copied() == Some(target_material) {
            indices.extend_from_slice(chunk);
            triangle_materials.push(target_material);
        }
    }
    if indices.is_empty() {
        let mut empty = snapshot.clone();
        empty.indices.clear();
        empty.triangle_materials.clear();
        return empty;
    }
    let mut filtered = snapshot.clone();
    filtered.indices = indices;
    filtered.triangle_materials = triangle_materials;
    filtered
}

fn write_rgba8_png(path: &Path, width: u32, height: u32, pixels: &[u8]) -> Result<(), String> {
    let file = std::fs::File::create(path)
        .map_err(|err| format!("failed creating {}: {err}", path.display()))?;
    let mut encoder = png::Encoder::new(file, width, height);
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    encoder
        .write_header()
        .map_err(|err| err.to_string())?
        .write_image_data(pixels)
        .map_err(|err| err.to_string())
}

fn mask16_to_rgba8(mask: &cdmw_texel::Mask16TileImage) -> Vec<u8> {
    let w = mask.width();
    let h = mask.height();
    let mut out = Vec::with_capacity((w * h * 4) as usize);
    for y in 0..h {
        for x in 0..w {
            let v = u16_to_u8(mask.get_pixel(x, y)[0]);
            out.extend_from_slice(&[v, v, v, 255]);
        }
    }
    out
}

fn collect_material_slots_with_counts(snapshot: Option<&DrawSnapshot>) -> Vec<(u32, usize)> {
    let Some(snap) = snapshot else {
        return vec![(0, 0)];
    };
    let mut counts = BTreeMap::<u32, usize>::new();
    for &m in &snap.triangle_materials {
        *counts.entry(m).or_insert(0) += 1;
    }
    if counts.is_empty() {
        counts.insert(0, snap.indices.len() / 3);
    }
    counts.into_iter().collect()
}

fn find_hit_material_on_snapshot(
    snapshot: &DrawSnapshot,
    origin: Vec3,
    dir: Vec3,
    t_min: f32,
    t_max: f32,
) -> Option<u32> {
    let mut best_t = t_max;
    let mut best_mat = None;
    for (tri_idx, chunk) in snapshot.indices.chunks_exact(3).enumerate() {
        let (Some(&a), Some(&b), Some(&c)) = (
            snapshot.positions.get(chunk[0] as usize),
            snapshot.positions.get(chunk[1] as usize),
            snapshot.positions.get(chunk[2] as usize),
        ) else {
            continue;
        };
        let v0 = Vec3::from_array(a);
        let v1 = Vec3::from_array(b);
        let v2 = Vec3::from_array(c);
        let e1 = v1 - v0;
        let e2 = v2 - v0;
        let pvec = dir.cross(e2);
        let det = e1.dot(pvec);
        if det.abs() <= 1e-9 {
            continue;
        }
        let inv_det = 1.0 / det;
        let tvec = origin - v0;
        let u = tvec.dot(pvec) * inv_det;
        if !(0.0..=1.0).contains(&u) {
            continue;
        }
        let qvec = tvec.cross(e1);
        let v = dir.dot(qvec) * inv_det;
        if v < 0.0 || u + v > 1.0 {
            continue;
        }
        let t = e2.dot(qvec) * inv_det;
        if t >= t_min && t < best_t {
            best_t = t;
            best_mat = Some(
                snapshot
                    .triangle_materials
                    .get(tri_idx)
                    .copied()
                    .unwrap_or(0),
            );
        }
    }
    best_mat
}

pub(super) fn find_texture_for_role(
    textures: &[crate::loader::LoadedTexture],
    role: TextureRole,
    lod_index: usize,
    material: u32,
) -> Option<&crate::loader::LoadedTexture> {
    textures.iter().find(|t| {
        t.role == role
            && (t
                .material_indices_by_lod
                .get(lod_index)
                .is_some_and(|list| list.contains(&material))
                || (t.material_indices_by_lod.is_empty() && material == 0))
    })
}

pub(super) fn record_slot_sha(sources: &mut Vec<String>, slot: usize, sha: String) {
    if sources.len() <= slot {
        sources.resize(slot + 1, String::new());
    }
    sources[slot] = sha;
}

fn push_rgba8_dds_to_renderer(
    renderer: &mut WindowRenderer,
    sources: &[String],
    layers: &mut [cdmw_render_wgpu::MaterialLayerSet],
    edits: &mut cdmw_live_textures::LayerTextureEdits,
    source_sha256: Option<&str>,
    width: u32,
    height: u32,
    rgba8: &[u8],
    role: TextureRole,
) -> Result<(), String> {
    let Some(source_key) = source_sha256 else {
        return Ok(());
    };
    let source = source_key.to_ascii_lowercase();
    let dds_bytes = encode_rgba8_dds(width, height, rgba8, role).map_err(|err| err.to_string())?;
    let direct: Vec<usize> = sources
        .iter()
        .enumerate()
        .filter(|(_, s)| **s == source)
        .map(|(i, _)| i)
        .collect();
    if !direct.is_empty() {
        renderer
            .replace_material_textures(&direct, &dds_bytes)
            .map_err(|err| err.to_string())?;
        edits.record_direct(&source, &dds_bytes);
    }
    if edits.uses(layers, &source) {
        let changed = edits.record(layers, &source, dds_bytes);
        renderer
            .refresh_material_layers(changed.iter().map(|&idx| &layers[idx]))
            .map_err(|err| err.to_string())?;
    }
    Ok(())
}

fn linear_byte_to_srgb_byte(v: u8) -> u8 {
    let x = f32::from(v) / 255.0;
    let srgb = if x <= 0.003_130_8 {
        x * 12.92
    } else {
        1.055 * x.powf(1.0 / 2.4) - 0.055
    };
    (srgb.clamp(0.0, 1.0) * 255.0).round() as u8
}

fn linear_rgba8_to_srgb_display(mut rgba: Vec<u8>) -> Vec<u8> {
    for px in rgba.chunks_exact_mut(4) {
        px[0] = linear_byte_to_srgb_byte(px[0]);
        px[1] = linear_byte_to_srgb_byte(px[1]);
        px[2] = linear_byte_to_srgb_byte(px[2]);
    }
    rgba
}

fn has_rgb_emissive_color(rgba8: &[u8]) -> bool {
    rgba8.chunks_exact(4).any(|px| {
        (px[0] > 2 || px[1] > 2 || px[2] > 2)
            && (px[0].abs_diff(px[1]) > 2 || px[1].abs_diff(px[2]) > 2)
    })
}

fn apply_opacity_to_base_color_rgba8(base_rgba8: &mut [u8], opacity_rgba8: &[u8]) {
    for (apx, opx) in base_rgba8
        .chunks_exact_mut(4)
        .zip(opacity_rgba8.chunks_exact(4))
    {
        apx[3] = ((u16::from(apx[3]) * u16::from(opx[0]) + 127) / 255) as u8;
    }
}

fn dirty_tile_to_pixel_rect(tile: DirtyTileRgba8) -> DirtyTilePixelRect {
    DirtyTilePixelRect {
        x: tile.rect.x,
        y: tile.rect.y,
        width: tile.rect.width,
        height: tile.rect.height,
        rgba8: tile.pixels,
    }
}

fn resolve_eye_cover_source<'a>(
    textures: &'a [crate::loader::LoadedTexture],
    edits: &cdmw_live_textures::LayerTextureEdits,
    layer_set: Option<&'a cdmw_render_wgpu::MaterialLayerSet>,
    lod: usize,
    target_mat: u32,
) -> Option<(String, TextureRole, &'static str, &'a [u8])> {
    if let Some(tex) = find_texture_for_role(textures, TextureRole::Opacity, lod, target_mat) {
        return Some((
            tex.metadata.source_sha256.to_ascii_lowercase(),
            TextureRole::Opacity,
            "opacity",
            &tex.bytes,
        ));
    }
    if let Some(tex) = find_texture_for_role(textures, TextureRole::Material, lod, target_mat) {
        return Some((
            tex.metadata.source_sha256.to_ascii_lowercase(),
            TextureRole::Material,
            "material",
            &tex.bytes,
        ));
    }
    if let Some(tex) = layer_set.and_then(|s| s.textures[0].as_ref()) {
        return Some((
            edits.source_of(&tex.source_sha256),
            TextureRole::LayerMask,
            "layer_mask",
            &tex.bytes,
        ));
    }
    None
}

/// Decode a PNG file into straight-alpha RGBA8 for a decal or stencil.
pub(super) fn decode_png_rgba8(bytes: &[u8]) -> Result<(u32, u32, Vec<u8>), String> {
    let mut decoder = png::Decoder::new(std::io::Cursor::new(bytes));
    decoder.set_transformations(png::Transformations::EXPAND | png::Transformations::STRIP_16);
    let mut reader = decoder.read_info().map_err(|err| err.to_string())?;
    let size = reader
        .output_buffer_size()
        .ok_or_else(|| "the PNG is too large".to_owned())?;
    let mut buffer = vec![0; size];
    let info = reader
        .next_frame(&mut buffer)
        .map_err(|err| err.to_string())?;
    let data = &buffer[..info.buffer_size()];
    let rgba: Vec<u8> = match info.color_type {
        png::ColorType::Rgba => data.to_vec(),
        png::ColorType::Rgb => data
            .chunks_exact(3)
            .flat_map(|px| [px[0], px[1], px[2], 255])
            .collect(),
        png::ColorType::Grayscale => data.iter().flat_map(|&v| [v, v, v, 255]).collect(),
        png::ColorType::GrayscaleAlpha => data
            .chunks_exact(2)
            .flat_map(|px| [px[0], px[0], px[0], px[1]])
            .collect(),
        png::ColorType::Indexed => return Err("indexed PNG was not expanded".to_owned()),
    };
    Ok((info.width, info.height, rgba))
}

/// The decal footprint's corners on screen, centred on `centre`, for a preview outline.
/// Screen y points down, so a counter-clockwise turn on screen is a negative angle here.
pub(super) fn decal_footprint_corners(
    centre: egui::Pos2,
    half_width_px: f32,
    half_height_px: f32,
    rotation: f32,
) -> [egui::Pos2; 4] {
    let (sin, cos) = (-rotation).sin_cos();
    let turn = |x: f32, y: f32| centre + egui::vec2(x * cos - y * sin, x * sin + y * cos);
    [
        turn(-half_width_px, -half_height_px),
        turn(half_width_px, -half_height_px),
        turn(half_width_px, half_height_px),
        turn(-half_width_px, half_height_px),
    ]
}

/// The force of the latest pen or touch sample still in contact this frame: `Some(None)`
/// for a touch without pressure, `None` when the frame had no such sample.
pub(super) fn latest_pen_force(events: &[egui::Event]) -> Option<Option<f32>> {
    events.iter().rev().find_map(|event| match event {
        egui::Event::Touch {
            phase: egui::TouchPhase::Start | egui::TouchPhase::Move,
            force,
            ..
        } => Some(*force),
        _ => None,
    })
}

/// What the painter says before the first stroke when the part's UVs overlap.
#[derive(Clone, Debug, PartialEq)]
pub(super) struct PbrOverlapWarning {
    pub text: String,
    /// The mode writes a whole texture (full PBR) or a cutout/eye mask, where a shared
    /// texel always changes every surface that uses it.
    pub blocks_clean_paint: bool,
}

pub(super) fn pbr_overlap_warning(
    stats: &cdmw_bake::UvOverlapStats,
    mode: PbrPaintMode,
) -> Option<PbrOverlapWarning> {
    if !stats.has_overlap() {
        return None;
    }
    let percent = stats.overlap_fraction() * 100.0;
    if percent < 0.05 {
        // A few texels along a seam: worth a line, not a red warning about "0.0%".
        return Some(PbrOverlapWarning {
            text: "Less than 0.1% of this part's texels are shared by overlapping UVs".to_owned(),
            blocks_clean_paint: false,
        });
    }
    let shared = if stats.mirrored_texels > 0 {
        format!(
            "{percent:.1}% of this part's texels are shared by overlapping UVs ({} by a mirrored island)",
            stats.mirrored_texels
        )
    } else {
        format!("{percent:.1}% of this part's texels are shared by overlapping UVs")
    };
    let blocks_clean_paint = matches!(
        mode,
        PbrPaintMode::FullPbr | PbrPaintMode::CutoutAlphaMask | PbrPaintMode::EyeCoverMask
    );
    let text = if blocks_clean_paint {
        format!("Warning: {shared}. A stroke there paints every surface that uses them.")
    } else {
        format!("{shared}. A stroke there paints every surface that uses them.")
    };
    Some(PbrOverlapWarning {
        text,
        blocks_clean_paint,
    })
}

/// Blend the overlap colours over a UV-space RGBA8 image of the G-buffer's size.
pub(super) fn tint_uv_overlap_rgba8(rgba: &mut [u8], gbuffer: &UvGBuffer) {
    if rgba.len() != gbuffer.overlap_counts.len() * 4 {
        return;
    }
    for (idx, px) in rgba.chunks_exact_mut(4).enumerate() {
        if gbuffer.overlap_counts[idx] < 2 {
            continue;
        }
        let mirrored = gbuffer.overlap_windings[idx]
            == cdmw_bake::UV_WINDING_FRONT | cdmw_bake::UV_WINDING_MIRRORED;
        let tint = if mirrored {
            cdmw_bake::UV_OVERLAP_MIRRORED_RGBA
        } else {
            cdmw_bake::UV_OVERLAP_STACKED_RGBA
        };
        for c in 0..3 {
            px[c] = (f32::from(px[c]) * 0.4 + f32::from(tint[c]) * 0.6).round() as u8;
        }
    }
}

/// Why kept layers were not put back on a part, as one sentence the catalogue translates.
fn restore_refusal_message(
    reason: crate::cdmw_pbr_paint_persist::RestoreRefusal,
    part: &str,
) -> String {
    use crate::cdmw_pbr_paint_persist::RestoreRefusal;
    match reason {
        RestoreRefusal::OtherPart => format!(
            "Kept paint layers for {part} were not put back: they belong to another part or paint mode. They stay kept until you paint here."
        ),
        RestoreRefusal::Resolution { kept, now } => format!(
            "Kept paint layers for {part} were not put back: they were painted at {kept} pixels, this session paints at {now}. They stay kept until you paint here."
        ),
        RestoreRefusal::FlippedUvs => format!(
            "Kept paint layers for {part} were not put back: its texture now reads the UVs upside down. They stay kept until you paint here."
        ),
        RestoreRefusal::BaseChanged => format!(
            "Kept paint layers for {part} were not put back: the texture under them changed since they were painted (it was replaced, or already holds this paint). They stay kept until you paint here."
        ),
    }
}

/// What `start_pbr_paint_session` needs from the layers it put back.
struct RestoredPbrLayers {
    active_layer_id: String,
    layer_counter: u64,
    needs_baked_maps: bool,
}

/// The paint mode's name in kept-edit keys.
fn pbr_mode_slug(mode: PbrPaintMode) -> &'static str {
    match mode {
        PbrPaintMode::FullPbr => "full-pbr",
        PbrPaintMode::LiveVer2DetailMask => "detail-mask",
        PbrPaintMode::LiveDyeLayerMask => "dye-mask",
        PbrPaintMode::LiveVer2Overlay => "color-overlay",
        PbrPaintMode::CutoutAlphaMask => "cutout-alpha",
        PbrPaintMode::EyeCoverMask => "eye-cover",
    }
}

/// The mesh-map bake settings of a session (also part of the cache name).
fn pbr_bake_config(session: &PaintSession) -> BakeConfig {
    let (bmin, bmax) = session.bvh().bounds();
    let diag = (bmax - bmin).length().max(0.1);
    BakeConfig {
        width: session.stack().width,
        height: session.stack().height,
        ao_samples: 16,
        ao_max_distance: diag * 0.35,
        dilation_radius: 4,
        v_flip: session.uv_gbuffer().v_flip,
    }
}

fn is_paint_mode_available(
    mode: PbrPaintMode,
    textures: &[crate::loader::LoadedTexture],
    layer_set: Option<&cdmw_render_wgpu::MaterialLayerSet>,
    lod: usize,
    target_mat: u32,
) -> bool {
    match mode {
        PbrPaintMode::FullPbr => true,
        PbrPaintMode::LiveVer2DetailMask => layer_set
            .and_then(|s| s.textures[DETAIL_MASK_SLOT].as_ref())
            .is_some(),
        PbrPaintMode::LiveDyeLayerMask => layer_set.and_then(|s| s.textures[0].as_ref()).is_some(),
        PbrPaintMode::LiveVer2Overlay => layer_set
            .and_then(|s| s.textures[OVERLAY_SLOT].as_ref())
            .is_some(),
        PbrPaintMode::CutoutAlphaMask => {
            find_texture_for_role(textures, TextureRole::BaseColor, lod, target_mat).is_some()
        }
        PbrPaintMode::EyeCoverMask => {
            find_texture_for_role(textures, TextureRole::Opacity, lod, target_mat).is_some()
                || find_texture_for_role(textures, TextureRole::Material, lod, target_mat).is_some()
                || layer_set.and_then(|s| s.textures[0].as_ref()).is_some()
        }
    }
}

impl LabApplication {
    pub(super) fn poll_pbr_paint(&mut self) -> bool {
        let kept = self.poll_pbr_paint_persist();
        kept | self.poll_pbr_paint_bake()
    }

    fn poll_pbr_paint_bake(&mut self) -> bool {
        let Some((session_gen, key, rx)) = &self.cdmw_pbr_paint.bake_rx else {
            return false;
        };
        let Ok(result) = rx.try_recv() else {
            return false;
        };
        let session_gen = *session_gen;
        let key = key.clone();
        self.cdmw_pbr_paint.bake_rx = None;
        if session_gen != self.cdmw_pbr_paint.session_generation
            || self.cdmw_pbr_paint.persist.key.as_deref() != Some(key.as_str())
        {
            self.cdmw_pbr_paint.bake_status = BakeStatus::Idle;
            return false;
        }
        match result {
            Ok((gbuffer, bvh, maps)) => {
                if let Some(session) = &mut self.cdmw_pbr_paint.session {
                    let cached = maps.clone();
                    match session.install_baked_maps(gbuffer, bvh, maps) {
                        Ok(()) => {
                            self.keep_pbr_baked_maps(cached);
                            self.cdmw_pbr_paint.bake_status = BakeStatus::Ready;
                            self.cdmw_pbr_paint.last_message =
                                "Mesh maps baked (AO, Curvature, World Normal, Position)"
                                    .to_owned();
                            self.status = self.cdmw_pbr_paint.last_message.clone();
                            self.sync_pbr_paint_to_renderer();
                        }
                        Err(err) => {
                            self.cdmw_pbr_paint.bake_status = BakeStatus::Idle;
                            self.cdmw_pbr_paint.last_message =
                                format!("Bake install failed: {err}");
                        }
                    }
                }
            }
            Err(err) => {
                self.cdmw_pbr_paint.bake_status = BakeStatus::Idle;
                self.cdmw_pbr_paint.last_message = format!("Bake failed: {err}");
            }
        }
        true
    }

    fn part_display_info(&self, slot: u32, tri_count: usize) -> (String, String) {
        let submesh = self
            .document
            .as_ref()
            .and_then(|doc| doc.lods.get(self.active_lod_index))
            .and_then(|lod| lod.submeshes.get(slot as usize));
        let layered = self
            .cdmw_material_layers
            .iter()
            .any(|s| s.lod_index == self.active_lod_index && s.material_index == slot);
        let short_label = match submesh {
            // The same number and name as in the Parts list and on the 3D view.
            Some(s) if !s.name.is_empty() => format!("{slot}: {}", s.name),
            Some(s) if !s.material.is_empty() => format!("{slot}: {}", s.material),
            _ => format!("Part {slot}"),
        };
        let mut details = vec![short_label.clone()];
        if let Some(s) = submesh
            && !s.material.is_empty()
            && !s.name.is_empty()
            && s.material != s.name
        {
            details.push(format!("Material: {}", s.material));
        }
        details.push(format!("{tri_count} triangles"));
        if layered {
            details.push("Layered shader (auto-baked on start)".to_owned());
        }
        (short_label, details.join("\n"))
    }

    fn part_short_label(&self, slot: u32) -> String {
        self.part_display_info(slot, 0).0
    }

    fn restore_renderer_materials_for_pbr(&mut self) {
        let lod = self.active_lod_index;
        let prev_mat = self.cdmw_pbr_paint.session_material;
        let slots_to_restore = [
            (self.cdmw_pbr_paint.base_color_slot, TextureRole::BaseColor),
            (self.cdmw_pbr_paint.material_slot, TextureRole::Material),
            (self.cdmw_pbr_paint.normal_slot, TextureRole::Normal),
            (self.cdmw_pbr_paint.emissive_slot, TextureRole::Emissive),
        ];
        if self.cdmw_mode() {
            self.cdmw_configured_materials_sig = None;
            if let Some(mut renderer) = self.renderer.take() {
                let _ = renderer.clear_material_layers_bypass();
                let _ = self.configure_renderer_scene(&mut renderer);
                self.renderer = Some(renderer);
            }
        } else if let Some(renderer) = &mut self.renderer {
            let _ = renderer.clear_material_layers_bypass();
            if let Some(mat) = prev_mat {
                for (maybe_slot, role) in slots_to_restore {
                    if let Some(slot) = maybe_slot
                        && let Some(orig) =
                            find_texture_for_role(&self.cdmw_texture_resources, role, lod, mat)
                    {
                        let _ = renderer.replace_material_texture(slot, &orig.bytes);
                    }
                }
            }
        }
        self.cdmw_pbr_paint.session_material = None;
        self.cdmw_pbr_paint.base_color_slot = None;
        self.cdmw_pbr_paint.material_slot = None;
        self.cdmw_pbr_paint.normal_slot = None;
        self.cdmw_pbr_paint.emissive_slot = None;
        self.cdmw_pbr_paint.writable_slots_ready = false;
        self.cdmw_pbr_paint.orig_target_rgba = None;
        self.cdmw_pbr_paint.orig_base_color_sha = None;
        self.cdmw_pbr_paint.orig_material_sha = None;
        self.cdmw_pbr_paint.orig_normal_sha = None;
        self.cdmw_pbr_paint.orig_layer_mask_sha = None;
        self.cdmw_pbr_paint.orig_detail_mask_sha = None;
        self.cdmw_pbr_paint.orig_overlay_sha = None;
        self.cdmw_pbr_paint.session_has_layer_set = false;
        self.cdmw_pbr_paint.session_had_cutout_alpha = false;
        self.cdmw_pbr_paint.orig_emissive_single_channel = false;
        if let Some(prev_view) = self.cdmw_pbr_paint.saved_view_mode_before_diagnostic.take() {
            self.view_mode = prev_view;
            if let Some(renderer) = &mut self.renderer {
                renderer.set_view_mode(prev_view);
            }
        }
        self.cdmw_pbr_paint.session_part_name.clear();
        self.cdmw_pbr_paint.session_material_name.clear();
    }

    pub(super) fn start_pbr_paint_session(&mut self) {
        // Selecting another part or mask changes the destination immediately.
        // A failed switch must never leave the old paint stack writable there.
        if self.cdmw_pbr_paint.session.is_some() {
            self.end_pbr_paint_session();
        }
        // Both draw on the same skin textures in the view.
        self.end_cdmw_tattoos();
        self.initialize_pbr_paint_session();
        if self.cdmw_pbr_paint.session.is_none() {
            self.restore_renderer_materials_for_pbr();
            self.status = self.cdmw_pbr_paint.last_message.clone();
        }
    }

    fn initialize_pbr_paint_session(&mut self) {
        if self.mesh.is_none() {
            self.cdmw_pbr_paint.last_message = "Load a mesh first.".to_owned();
            return;
        }
        self.cdmw_pbr_paint.session_generation =
            self.cdmw_pbr_paint.session_generation.wrapping_add(1);
        self.cdmw_pbr_paint.persist.cache_rx = None;
        self.cdmw_pbr_paint.finish_waiting = false;
        self.cdmw_pbr_paint.browsing_saved_active = false;
        self.cdmw_pbr_paint.opacity_drag_layer = None;
        // Layers kept for this part were painted at their own size: paint at it again.
        if let Some(kept) = self.kept_pbr_part_edit() {
            self.cdmw_pbr_paint.resolution = kept.identity.resolution;
        }
        let Some(mesh) = &self.mesh else {
            return;
        };
        let full_snap = mesh.draw_snapshot();
        self.cdmw_pbr_paint.synced_geometry_revision = full_snap.draw_revision;
        self.cdmw_pbr_paint.synced_topology_generation = full_snap.topology_generation;
        let target_mat = self.cdmw_pbr_paint.target_material;
        let part_label = self.part_short_label(target_mat);
        let filtered = filter_snapshot_for_material(&full_snap, target_mat);
        if filtered.indices.is_empty() {
            self.cdmw_pbr_paint.last_message = format!("{part_label} has no triangles.");
            return;
        }
        let res = self.cdmw_pbr_paint.resolution.clamp(128, 2048);
        let lod = self.active_lod_index;
        let submesh_meta = self
            .document
            .as_ref()
            .and_then(|doc| doc.lods.get(lod))
            .and_then(|lod_doc| lod_doc.submeshes.get(target_mat as usize));
        let part_name = submesh_meta.map_or_else(String::new, |s| s.name.clone());
        let material_name = submesh_meta.map_or_else(String::new, |s| s.material.clone());

        let decode_resized = |bytes: &[u8], role: TextureRole| -> Option<Vec<u8>> {
            let decoded = decode_dds_rgba8(bytes, role).ok()?;
            Some(resize_rgba8_bilinear(
                &decoded.pixels,
                decoded.width,
                decoded.height,
                res,
                res,
            ))
        };

        let base_tex = find_texture_for_role(
            &self.cdmw_texture_resources,
            TextureRole::BaseColor,
            lod,
            target_mat,
        );
        let mat_tex = find_texture_for_role(
            &self.cdmw_texture_resources,
            TextureRole::Material,
            lod,
            target_mat,
        );
        let norm_tex = find_texture_for_role(
            &self.cdmw_texture_resources,
            TextureRole::Normal,
            lod,
            target_mat,
        );
        let emissive_tex = find_texture_for_role(
            &self.cdmw_texture_resources,
            TextureRole::Emissive,
            lod,
            target_mat,
        );

        let orig_base_sha = base_tex.map(|t| t.metadata.source_sha256.to_ascii_lowercase());
        let orig_mat_sha = mat_tex.map(|t| t.metadata.source_sha256.to_ascii_lowercase());
        let orig_norm_sha = norm_tex.map(|t| t.metadata.source_sha256.to_ascii_lowercase());
        let orig_emissive_single_channel = emissive_tex.is_some_and(|t| {
            matches!(
                t.metadata.format,
                cdmw_texture::DdsFormat::Bc4Unorm
                    | cdmw_texture::DdsFormat::Bc4Snorm
                    | cdmw_texture::DdsFormat::R8Unorm
                    | cdmw_texture::DdsFormat::R8Snorm
            )
        });
        let session_had_cutout_alpha = self
            .renderer
            .as_ref()
            .is_some_and(|r| r.material_has_cutout_alpha(lod, target_mat));

        let normal_y_inverted = self
            .renderer
            .as_ref()
            .is_some_and(|r| r.material_normal_y_inverted(lod, target_mat));
        let layer_set = self
            .cdmw_material_layers
            .iter()
            .find(|s| s.lod_index == lod && s.material_index == target_mat);
        let has_layer_set = layer_set.is_some();

        let orig_layer_mask_sha = layer_set
            .and_then(|s| s.textures[0].as_ref())
            .map(|t| self.cdmw_layer_texture_edits.source_of(&t.source_sha256));
        let orig_detail_mask_sha = layer_set
            .and_then(|s| s.textures[DETAIL_MASK_SLOT].as_ref())
            .map(|t| self.cdmw_layer_texture_edits.source_of(&t.source_sha256));
        let orig_overlay_sha = layer_set
            .and_then(|s| s.textures[OVERLAY_SLOT].as_ref())
            .map(|t| self.cdmw_layer_texture_edits.source_of(&t.source_sha256));

        if !is_paint_mode_available(
            self.cdmw_pbr_paint.paint_mode,
            &self.cdmw_texture_resources,
            layer_set,
            lod,
            target_mat,
        ) {
            self.cdmw_pbr_paint.paint_mode = PbrPaintMode::FullPbr;
        }
        let paint_mode = self.cdmw_pbr_paint.paint_mode;

        let lod_count = self
            .document
            .as_ref()
            .map_or(1, |doc| doc.lods.len().max(1));
        let v_flip = self
            .renderer
            .as_ref()
            .is_some_and(|r| r.material_flips_v(lod, target_mat));

        let mut base_color_slot = None;
        let mut material_slot = None;
        let mut normal_slot = None;
        let mut emissive_slot = None;
        let mut writable_slots_ready = false;
        let mut base_sha = None;
        let mut mat_sha = None;
        let mut norm_sha = None;
        let mut orig_target_rgba = None;
        let mut baked_from_layers = false;
        let mut layered_bypassed = false;
        let mut bind_warning: Option<String> = None;

        let stack = if paint_mode == PbrPaintMode::FullPbr {
            let direct_albedo_rgba =
                base_tex.and_then(|t| decode_resized(&t.bytes, TextureRole::BaseColor));
            let direct_material_rgba =
                mat_tex.and_then(|t| decode_resized(&t.bytes, TextureRole::Material));
            let direct_normal_rgba =
                norm_tex.and_then(|t| decode_resized(&t.bytes, TextureRole::Normal));
            let direct_emissive_rgba =
                emissive_tex.and_then(|t| decode_resized(&t.bytes, TextureRole::Emissive));

            let (albedo_rgba, material_rgba, normal_rgba, is_baked) = if let Some(set) = layer_set {
                let baked = cdmw_pbr_paint_layers::bake_material_layer_set_to_pbr(
                    set,
                    direct_albedo_rgba.as_deref(),
                    direct_material_rgba.as_deref(),
                    direct_normal_rgba.as_deref(),
                    res,
                    res,
                    normal_y_inverted,
                );
                (
                    baked.albedo_rgba,
                    baked.material_rgba,
                    baked.normal_rgba.or(direct_normal_rgba),
                    true,
                )
            } else {
                (
                    direct_albedo_rgba
                        .unwrap_or_else(|| [170_u8, 170, 170, 255].repeat((res * res) as usize)),
                    direct_material_rgba
                        .unwrap_or_else(|| [255_u8, 153, 0, 255].repeat((res * res) as usize)),
                    direct_normal_rgba,
                    false,
                )
            };
            baked_from_layers = is_baked;

            if let Some(renderer) = &mut self.renderer {
                let _ = renderer.clear_material_layers_bypass();
                if renderer.material_layers_bound(lod, target_mat) {
                    if let Err(err) = renderer.set_material_layers_bypass(lod, target_mat, true) {
                        bind_warning = Some(err.to_string());
                    } else {
                        layered_bypassed = true;
                    }
                }
                if self.cdmw_island_colours {
                    self.cdmw_island_colours = false;
                }
                if !matches!(
                    self.view_mode,
                    ViewMode::TexturedSolid
                        | ViewMode::GameOutdoor
                        | ViewMode::BaseColor
                        | ViewMode::NormalMap
                ) {
                    self.view_mode = ViewMode::TexturedSolid;
                }
                self.cdmw_textured_mode_available = true;
                renderer.set_view_mode(self.view_mode);

                match renderer.ensure_writable_rgba8_material_slot(
                    lod,
                    target_mat,
                    lod_count,
                    TextureRole::BaseColor,
                    res,
                    res,
                    &albedo_rgba,
                ) {
                    Ok(slot) => {
                        let key =
                            format!("writable:{lod}:{target_mat}:{:?}", TextureRole::BaseColor);
                        record_slot_sha(&mut self.cdmw_texture_sources, slot, key);
                        base_color_slot = Some(slot);
                        base_sha = orig_base_sha.clone();
                    }
                    Err(err) => {
                        bind_warning.get_or_insert_with(|| err.to_string());
                    }
                }
                match renderer.ensure_writable_rgba8_material_slot(
                    lod,
                    target_mat,
                    lod_count,
                    TextureRole::Material,
                    res,
                    res,
                    &material_rgba,
                ) {
                    Ok(slot) => {
                        let key =
                            format!("writable:{lod}:{target_mat}:{:?}", TextureRole::Material);
                        record_slot_sha(&mut self.cdmw_texture_sources, slot, key);
                        material_slot = Some(slot);
                        mat_sha = orig_mat_sha.clone();
                    }
                    Err(err) => {
                        bind_warning.get_or_insert_with(|| err.to_string());
                    }
                }
                if let Some(norm) = &normal_rgba {
                    match renderer.ensure_writable_rgba8_material_slot(
                        lod,
                        target_mat,
                        lod_count,
                        TextureRole::Normal,
                        res,
                        res,
                        norm,
                    ) {
                        Ok(slot) => {
                            let key =
                                format!("writable:{lod}:{target_mat}:{:?}", TextureRole::Normal);
                            record_slot_sha(&mut self.cdmw_texture_sources, slot, key);
                            normal_slot = Some(slot);
                            norm_sha = orig_norm_sha.clone();
                        }
                        Err(err) => {
                            bind_warning.get_or_insert_with(|| err.to_string());
                        }
                    }
                }
                if let Some(em) = &direct_emissive_rgba {
                    match renderer.ensure_writable_rgba8_material_slot(
                        lod,
                        target_mat,
                        lod_count,
                        TextureRole::Emissive,
                        res,
                        res,
                        em,
                    ) {
                        Ok(slot) => {
                            let key =
                                format!("writable:{lod}:{target_mat}:{:?}", TextureRole::Emissive);
                            record_slot_sha(&mut self.cdmw_texture_sources, slot, key);
                            emissive_slot = Some(slot);
                        }
                        Err(err) => {
                            bind_warning.get_or_insert_with(|| err.to_string());
                        }
                    }
                }
                writable_slots_ready = base_color_slot.is_some() && material_slot.is_some();
            }

            let mut stack = match TextureSetStack::from_crimson_desert_maps(
                res,
                res,
                Some(&albedo_rgba),
                normal_rgba.as_deref(),
                Some(&material_rgba),
            ) {
                Ok(stack) => stack,
                Err(err) => {
                    self.cdmw_pbr_paint.last_message = format!("Stack init failed: {err}");
                    return;
                }
            };
            if let Some(em) = &direct_emissive_rgba
                && let Ok(img) = Rgba16TileImage::from_rgba8(res, res, em)
            {
                stack.base_channels.insert(ChannelId::Emissive, img);
            }
            stack
        } else {
            if let Some(renderer) = &mut self.renderer {
                let _ = renderer.clear_material_layers_bypass();
                if self.cdmw_island_colours {
                    self.cdmw_island_colours = false;
                }
                if !matches!(
                    self.view_mode,
                    ViewMode::TexturedSolid
                        | ViewMode::GameOutdoor
                        | ViewMode::BaseColor
                        | ViewMode::NormalMap
                ) {
                    self.view_mode = ViewMode::TexturedSolid;
                }
                self.cdmw_textured_mode_available = true;
                renderer.set_view_mode(self.view_mode);
            }

            let (raw_rgba_opt, channel_opt) = match paint_mode {
                PbrPaintMode::LiveVer2DetailMask => (
                    layer_set
                        .and_then(|s| s.textures[DETAIL_MASK_SLOT].as_ref())
                        .and_then(|t| decode_resized(&t.bytes, TextureRole::LayerMask)),
                    Some(self.cdmw_pbr_paint.detail_mask_channel.index()),
                ),
                PbrPaintMode::LiveDyeLayerMask => (
                    layer_set
                        .and_then(|s| s.textures[0].as_ref())
                        .and_then(|t| decode_resized(&t.bytes, TextureRole::LayerMask)),
                    Some(self.cdmw_pbr_paint.dye_mask_channel.index()),
                ),
                PbrPaintMode::LiveVer2Overlay => (
                    layer_set
                        .and_then(|s| s.textures[OVERLAY_SLOT].as_ref())
                        .and_then(|t| decode_resized(&t.bytes, TextureRole::LayerMask)),
                    None,
                ),
                PbrPaintMode::CutoutAlphaMask => (
                    base_tex.and_then(|t| decode_resized(&t.bytes, TextureRole::BaseColor)),
                    Some(3),
                ),
                PbrPaintMode::EyeCoverMask => {
                    let eye_src = resolve_eye_cover_source(
                        &self.cdmw_texture_resources,
                        &self.cdmw_layer_texture_edits,
                        layer_set,
                        lod,
                        target_mat,
                    );
                    (
                        eye_src.and_then(|(_, role, _, bytes)| decode_resized(bytes, role)),
                        Some(0),
                    )
                }
                PbrPaintMode::FullPbr => unreachable!(),
            };
            let Some(full_orig) = raw_rgba_opt else {
                self.cdmw_pbr_paint.last_message = format!(
                    "Missing or unreadable texture for {} on {part_label}.",
                    paint_mode.label()
                );
                return;
            };
            let base_seed = match channel_opt {
                Some(ch) => extract_channel_preview_rgba8(&full_orig, ch),
                None => full_orig.clone(),
            };
            orig_target_rgba = Some(full_orig);
            let mut stack = match TextureSetStack::from_crimson_desert_maps(
                res,
                res,
                Some(&base_seed),
                None,
                None,
            ) {
                Ok(stack) => stack,
                Err(err) => {
                    self.cdmw_pbr_paint.last_message = format!("Stack init failed: {err}");
                    return;
                }
            };
            // Kept layers were painted over the mask as the session loaded it. The
            // draft's texture edits, put back since, may already hold their paint:
            // paint over the loaded mask again so it is not painted twice.
            let layer_source = match paint_mode {
                PbrPaintMode::LiveVer2DetailMask => orig_detail_mask_sha.clone(),
                PbrPaintMode::LiveDyeLayerMask => orig_layer_mask_sha.clone(),
                PbrPaintMode::LiveVer2Overlay => orig_overlay_sha.clone(),
                PbrPaintMode::EyeCoverMask => resolve_eye_cover_source(
                    &self.cdmw_texture_resources,
                    &self.cdmw_layer_texture_edits,
                    layer_set,
                    lod,
                    target_mat,
                )
                .filter(|(_, role, _, _)| *role == TextureRole::LayerMask)
                .map(|(sha, _, _, _)| sha),
                _ => None,
            };
            let role = TextureRole::LayerMask;
            if let (Some(kept), Some(source)) = (self.kept_pbr_part_edit(), layer_source)
                && crate::cdmw_pbr_paint_persist::base_channel_hashes(&stack)
                    != kept.identity.base_sha256
                && let Some(loaded) = self
                    .cdmw_layer_texture_edits
                    .original_bytes(&source)
                    .and_then(|bytes| decode_resized(bytes, role))
            {
                let seed = match channel_opt {
                    Some(ch) => extract_channel_preview_rgba8(&loaded, ch),
                    None => loaded.clone(),
                };
                if let Ok(candidate) =
                    TextureSetStack::from_crimson_desert_maps(res, res, Some(&seed), None, None)
                    && crate::cdmw_pbr_paint_persist::base_channel_hashes(&candidate)
                        == kept.identity.base_sha256
                {
                    stack = candidate;
                    if channel_opt.is_none() {
                        orig_target_rgba = Some(loaded);
                    }
                }
            }
            stack
        };

        let mut session = match PaintSession::new(filtered.clone(), stack, v_flip) {
            Ok(session) => session,
            Err(err) => {
                self.cdmw_pbr_paint.last_message = format!("PaintSession init failed: {err}");
                return;
            }
        };
        let (key, mask_channel) = self.pbr_part_key(lod, target_mat);
        let identity = crate::cdmw_pbr_paint_persist::PartIdentity {
            lod,
            part_index: target_mat,
            part_name: part_name.clone(),
            material_name: material_name.clone(),
            paint_mode: pbr_mode_slug(paint_mode).to_owned(),
            mask_channel,
            resolution: res,
            v_flip,
            uv_layout_sha256: crate::cdmw_pbr_paint_persist::uv_layout_sha256(
                &filtered, res, v_flip,
            ),
            base_sha256: crate::cdmw_pbr_paint_persist::base_channel_hashes(session.stack()),
            sources: [
                ("base_color", &orig_base_sha),
                ("material", &orig_mat_sha),
                ("normal", &orig_norm_sha),
            ]
            .into_iter()
            .filter_map(|(role, sha)| sha.clone().map(|sha| (role.to_owned(), sha)))
            .collect(),
        };
        let restored = self.restore_kept_pbr_layers(&mut session, &key, &identity, &part_label);
        if restored.is_none()
            && let Err(err) = session.add_paint_layer(
                "paint_1".to_owned(),
                crate::localization::tr(format!("Paint {}", 1)),
                BTreeMap::new(),
                1.0,
            )
        {
            self.cdmw_pbr_paint.last_message = format!("Layer init failed: {err}");
            return;
        }
        if restored.is_some() {
            // The kept layers change what the part shows: upload every tile.
            session.mark_all_dirty();
        } else if paint_mode != PbrPaintMode::FullPbr
            || (writable_slots_ready
                && self.cdmw_pbr_paint.view_channel == PbrViewChannel::PbrResult)
        {
            let _ = session.take_dirty_tiles();
        } else {
            session.mark_all_dirty();
        }

        let covered = session.uv_gbuffer().covered_texel_count();
        let (bmin, bmax) = session.bvh().bounds();
        let diag = (bmax - bmin).length().max(0.05);
        self.cdmw_pbr_paint.mesh_diag = diag;
        self.cdmw_pbr_paint.world_radius = (diag * 0.04).max(1e-3);
        self.cdmw_pbr_paint.uv_wireframe_rgba =
            rasterize_uv_wireframe_rgba8(&filtered, res, res, v_flip);
        let overlap_stats = session.uv_gbuffer().overlap.clone();
        self.cdmw_pbr_paint.overlap_warning = pbr_overlap_warning(&overlap_stats, paint_mode);
        self.cdmw_pbr_paint.base_color_source = base_sha;
        self.cdmw_pbr_paint.material_source = mat_sha;
        self.cdmw_pbr_paint.normal_source = norm_sha;
        self.cdmw_pbr_paint.orig_base_color_sha = orig_base_sha;
        self.cdmw_pbr_paint.orig_material_sha = orig_mat_sha;
        self.cdmw_pbr_paint.orig_normal_sha = orig_norm_sha;
        self.cdmw_pbr_paint.orig_layer_mask_sha = orig_layer_mask_sha;
        self.cdmw_pbr_paint.orig_detail_mask_sha = orig_detail_mask_sha;
        self.cdmw_pbr_paint.orig_overlay_sha = orig_overlay_sha;
        self.cdmw_pbr_paint.orig_target_rgba = orig_target_rgba;
        self.cdmw_pbr_paint.session_has_layer_set = has_layer_set;
        self.cdmw_pbr_paint.session_normal_y_inverted = normal_y_inverted;
        self.cdmw_pbr_paint.session_had_cutout_alpha = session_had_cutout_alpha;
        self.cdmw_pbr_paint.orig_emissive_single_channel = orig_emissive_single_channel;
        self.cdmw_pbr_paint.saved_view_mode_before_diagnostic = None;
        self.cdmw_pbr_paint.session_part_name = part_name;
        self.cdmw_pbr_paint.session_material_name = material_name;
        self.cdmw_pbr_paint.sync_strokes_to_undo =
            !(paint_mode == PbrPaintMode::FullPbr && has_layer_set);
        self.cdmw_pbr_paint.base_color_slot = base_color_slot;
        self.cdmw_pbr_paint.material_slot = material_slot;
        self.cdmw_pbr_paint.normal_slot = normal_slot;
        self.cdmw_pbr_paint.emissive_slot = emissive_slot;
        self.cdmw_pbr_paint.writable_slots_ready = writable_slots_ready;
        self.cdmw_pbr_paint.session_material = Some(target_mat);
        self.cdmw_pbr_paint.last_missed_material = None;
        match &restored {
            Some(kept) => {
                self.cdmw_pbr_paint.active_layer_id = kept.active_layer_id.clone();
                self.cdmw_pbr_paint.layer_counter = kept.layer_counter;
            }
            None => {
                self.cdmw_pbr_paint.active_layer_id = "paint_1".to_owned();
                self.cdmw_pbr_paint.layer_counter = 1;
            }
        }
        self.cdmw_pbr_paint.tool = PbrBrushTool::Paint;
        self.cdmw_pbr_paint.bake_status = BakeStatus::Idle;
        self.cdmw_pbr_paint.bake_rx = None;
        let needs_bake = restored.as_ref().is_some_and(|kept| kept.needs_baked_maps);
        self.cdmw_pbr_paint.session = Some(session);
        self.cdmw_pbr_paint.active = true;
        self.cdmw_pbr_paint.persist.key = Some(key);
        self.cdmw_pbr_paint.persist.identity = Some(identity);
        self.cdmw_pbr_paint.persist.changed = None;
        self.apply_pbr_height_to_normal();
        let cache_hit = self.install_kept_pbr_baked_maps();
        if let Some(session) = &self.cdmw_pbr_paint.session {
            // What the folder holds now: only a later change is saved.
            self.cdmw_pbr_paint.persist.saved_revision = session.revision();
        }
        let mode_note = if paint_mode != PbrPaintMode::FullPbr {
            format!(" · {}", paint_mode.label())
        } else if baked_from_layers && layered_bypassed {
            " · layers baked".to_owned()
        } else if layered_bypassed {
            " · layers bypassed".to_owned()
        } else {
            String::new()
        };
        self.publish_pbr_paint_session(&overlap_stats);
        self.cdmw_pbr_paint.last_message = if let Some(err) = bind_warning {
            format!("{part_label} warning: {err}")
        } else if covered == 0 {
            format!("Warning: 0 UV texels covered on {part_label} (check UVs)")
        } else if let Some(note) = &self.cdmw_pbr_paint.persist.restore_note {
            note.clone()
        } else {
            format!(
                "Ready · {part_label} ({res}x{res}, {covered} texels{mode_note}) — LMB paints, RMB orbits"
            )
        };
        self.status = self.cdmw_pbr_paint.last_message.clone();
        if needs_bake && !cache_hit {
            // The kept layers' smart masks read the mesh maps: bake them again.
            self.start_pbr_mesh_bake();
        }
        if restored.is_some()
            || (paint_mode == PbrPaintMode::FullPbr
                && self.cdmw_pbr_paint.view_channel != PbrViewChannel::PbrResult)
        {
            self.sync_pbr_paint_to_renderer();
        } else if let Some(window) = &self.window {
            window.request_redraw();
        }
    }

    pub(super) fn end_pbr_paint_session(&mut self) {
        self.cancel_pbr_paint_live_stroke();
        self.cdmw_pbr_paint.session_generation =
            self.cdmw_pbr_paint.session_generation.wrapping_add(1);
        self.cdmw_pbr_paint.browsing_saved_active = false;
        self.cdmw_pbr_paint.finish_waiting = false;
        self.cdmw_pbr_paint.stroke_in_flight = false;
        self.cdmw_pbr_paint.uv_drag_active = false;
        self.cdmw_pbr_paint.bake_rx = None;
        self.cdmw_pbr_paint.bake_status = BakeStatus::Idle;
        self.cdmw_pbr_paint.uv_preview_texture = None;
        self.cdmw_pbr_paint.opacity_drag_layer = None;
        self.flush_pbr_paint_save();
        self.cdmw_pbr_paint.persist.forget_part();
        self.cdmw_pbr_paint.active = false;
        self.cdmw_pbr_paint.session = None;
        self.cdmw_pbr_paint.last_missed_material = None;
        self.restore_renderer_materials_for_pbr();
        self.cdmw_pbr_paint.last_message = "Ended 3D PBR Paint and restored materials.".to_owned();
        self.status = self.cdmw_pbr_paint.last_message.clone();
        if let Some(window) = &self.window {
            window.request_redraw();
        }
    }

    /// Tell CDMW which textures this 3D paint session writes and how its UVs overlap, so
    /// it can check, before the first stroke, whether other game files share them.
    fn publish_pbr_paint_session(&mut self, overlap: &cdmw_bake::UvOverlapStats) {
        let Some(bridge) = self.cdmw_bridge.as_ref() else {
            return;
        };
        let p = &self.cdmw_pbr_paint;
        let mut textures: Vec<(String, &'static str)> = Vec::new();
        match p.paint_mode {
            PbrPaintMode::FullPbr => {
                for (sha, role) in [
                    (&p.orig_base_color_sha, "base_color"),
                    (&p.orig_material_sha, "material"),
                    (&p.orig_normal_sha, "normal"),
                ] {
                    if let Some(sha) = sha {
                        textures.push((sha.clone(), role));
                    }
                }
            }
            PbrPaintMode::LiveVer2DetailMask => {
                textures.extend(p.orig_detail_mask_sha.clone().map(|s| (s, "detail_mask")));
            }
            PbrPaintMode::LiveDyeLayerMask => {
                textures.extend(p.orig_layer_mask_sha.clone().map(|s| (s, "layer_mask")));
            }
            PbrPaintMode::LiveVer2Overlay => {
                textures.extend(p.orig_overlay_sha.clone().map(|s| (s, "overlay")));
            }
            PbrPaintMode::CutoutAlphaMask => {
                textures.extend(p.orig_base_color_sha.clone().map(|s| (s, "base_color")));
            }
            PbrPaintMode::EyeCoverMask => {
                let lod = self.active_lod_index;
                let target_mat = p.target_material;
                let layer_set = self
                    .cdmw_material_layers
                    .iter()
                    .find(|s| s.lod_index == lod && s.material_index == target_mat);
                if let Some((sha, _, role, _)) = resolve_eye_cover_source(
                    &self.cdmw_texture_resources,
                    &self.cdmw_layer_texture_edits,
                    layer_set,
                    lod,
                    target_mat,
                ) {
                    textures.push((sha, role));
                }
            }
        }
        let payload = serde_json::json!({
            "part_index": p.target_material,
            "part_name": p.session_part_name,
            "material_name": p.session_material_name,
            "paint_mode": p.paint_mode.label(),
            "textures": textures
                .iter()
                .map(|(sha, role)| serde_json::json!({"source_sha256": sha, "role": role}))
                .collect::<Vec<_>>(),
            "uv_overlap": {
                "claimed_texels": overlap.claimed_texels,
                "overlap_texels": overlap.overlap_texels,
                "mirrored_texels": overlap.mirrored_texels,
                "overlap_fraction": overlap.overlap_fraction(),
            },
        });
        if let Err(err) = bridge.publish_pbr_paint_session(payload) {
            self.cdmw_pbr_paint.last_message =
                format!("Could not tell CDMW about the paint session: {err}");
        }
    }

    /// The height-to-normal setting the brush controls ask for, scaled to resolution
    /// around 512px so identical world-space bumps maintain consistent relief across sizes.
    fn wanted_height_to_normal(&self) -> Option<cdmw_texel::HeightToNormal> {
        let p = &self.cdmw_pbr_paint;
        (p.height_to_normal && p.paint_mode == PbrPaintMode::FullPbr).then(|| {
            let active_res = p
                .session
                .as_ref()
                .map_or(p.resolution, |s| s.stack().width.max(s.stack().height));
            let res_scale = (active_res.max(128) as f32 / 512.0).clamp(0.25, 4.0);
            cdmw_texel::HeightToNormal {
                strength: p.height_strength.clamp(0.5, 32.0) * res_scale,
                // Materials whose shader reads normal Y inverted store green the other way.
                invert_green: p.session_normal_y_inverted,
            }
        })
    }

    /// Give the paint session the height-to-normal setting and show the result.
    pub(super) fn apply_pbr_height_to_normal(&mut self) {
        let wanted = self.wanted_height_to_normal();
        let Some(session) = &mut self.cdmw_pbr_paint.session else {
            return;
        };
        if session.height_to_normal() == wanted {
            return;
        }
        match session.set_height_to_normal(wanted) {
            Ok(true) => self.sync_pbr_paint_to_renderer(),
            Ok(false) => {}
            Err(err) => {
                self.cdmw_pbr_paint.last_message = format!("Height to Normal failed: {err}");
            }
        }
    }

    /// The kept-edit key and mask channel of `part` in the current paint mode.
    fn pbr_part_key(&self, lod: usize, part: u32) -> (String, Option<usize>) {
        let p = &self.cdmw_pbr_paint;
        let channel = match p.paint_mode {
            PbrPaintMode::LiveVer2DetailMask => Some(p.detail_mask_channel.index()),
            PbrPaintMode::LiveDyeLayerMask => Some(p.dye_mask_channel.index()),
            _ => None,
        };
        (
            crate::cdmw_pbr_paint_persist::part_key(
                lod,
                part,
                pbr_mode_slug(p.paint_mode),
                channel,
            ),
            channel,
        )
    }

    fn pbr_session_root(&self) -> Option<std::path::PathBuf> {
        self.cdmw_bridge
            .as_ref()
            .map(|bridge| bridge.root().to_path_buf())
    }

    /// The kept edit of the target part in the current mode, if the session holds one.
    fn kept_pbr_part_edit(&self) -> Option<crate::cdmw_pbr_paint_persist::PartEdit> {
        let root = self.pbr_session_root()?;
        let (key, _) =
            self.pbr_part_key(self.active_lod_index, self.cdmw_pbr_paint.target_material);
        crate::cdmw_pbr_paint_persist::read_part_edit(&root, &key)
            .ok()
            .flatten()
            .filter(|kept| (128..=2048).contains(&kept.identity.resolution))
    }

    /// Put back the layers kept for this part (None: there are none, or they do not fit
    /// it, and `persist.restore_note` says why; painting then replaces them).
    fn restore_kept_pbr_layers(
        &mut self,
        session: &mut PaintSession,
        key: &str,
        identity: &crate::cdmw_pbr_paint_persist::PartIdentity,
        part_label: &str,
    ) -> Option<RestoredPbrLayers> {
        use crate::cdmw_pbr_paint_persist::{decode_part_edit, read_part_edit, restore_refusal};

        self.cdmw_pbr_paint.persist.restore_note = None;
        self.cdmw_pbr_paint.persist.restored_layers = 0;
        let root = self.pbr_session_root()?;
        let unreadable = |err: &str| {
            format!(
                "Kept paint layers for {part_label} could not be read ({err}). They stay kept until you paint here."
            )
        };
        let kept = match read_part_edit(&root, key) {
            Ok(Some(kept)) => kept,
            Ok(None) => return None,
            Err(err) => {
                self.cdmw_pbr_paint.persist.restore_note = Some(unreadable(&err));
                return None;
            }
        };
        if let Some(reason) = restore_refusal(&kept.identity, identity) {
            self.cdmw_pbr_paint.persist.restore_note =
                Some(restore_refusal_message(reason, part_label));
            return None;
        }
        let (width, height) = (session.stack().width, session.stack().height);
        let (layers, height_to_normal) = match decode_part_edit(&root, &kept, width, height) {
            Ok(decoded) => decoded,
            Err(err) => {
                self.cdmw_pbr_paint.persist.restore_note = Some(unreadable(&err.to_string()));
                return None;
            }
        };
        let count = layers.len();
        let active = layers
            .iter()
            .find(|layer| layer.id == kept.active_layer_id)
            .or_else(|| layers.last())
            .map(|layer| layer.id.clone());
        if let Err(err) = session.restore_layers(layers, height_to_normal) {
            self.cdmw_pbr_paint.persist.restore_note = Some(unreadable(&err.to_string()));
            return None;
        }
        // The height brush settings follow what the kept layers were painted with.
        self.cdmw_pbr_paint.height_to_normal = height_to_normal.is_some();
        if let Some(h2n) = height_to_normal {
            self.cdmw_pbr_paint.height_strength = h2n.strength;
        }
        self.cdmw_pbr_paint.persist.restored_layers = count;
        self.cdmw_pbr_paint.persist.restore_note = Some(
            if kept.identity.base_sha256 != identity.base_sha256 {
                format!(
                    "Restored {count} kept paint layer(s) on {part_label}. Its textures changed since they were painted: check the result."
                )
            } else if kept.identity.uv_layout_sha256 == identity.uv_layout_sha256 {
                format!("Restored {count} kept paint layer(s) on {part_label}.")
            } else {
                format!(
                    "Restored {count} kept paint layer(s) on {part_label}. Its UVs changed since they were painted: check where the paint lands."
                )
            },
        );
        Some(RestoredPbrLayers {
            active_layer_id: active.unwrap_or_else(|| "paint_1".to_owned()),
            layer_counter: kept.layer_counter.max(count as u64),
            needs_baked_maps: kept.layers.needs_baked_maps(),
        })
    }

    /// Install the mesh maps kept in the local cache for this part and mesh.
    fn install_kept_pbr_baked_maps(&mut self) -> bool {
        use crate::cdmw_pbr_paint_persist::{baked_cache_name, read_baked_cache};

        let Some(root) = self.pbr_session_root() else {
            return false;
        };
        let p = &mut self.cdmw_pbr_paint;
        let (Some(session), Some(key)) = (p.session.as_mut(), p.persist.key.clone()) else {
            return false;
        };
        let name = baked_cache_name(&key, session.snapshot(), &pbr_bake_config(session));
        p.persist.cache_name = Some(name.clone());
        let Some(bytes) = read_baked_cache(&root, &name) else {
            return false;
        };
        let installed = cdmw_texel::decode_baked_maps_cache(&bytes, &name)
            .map_err(|err| err.to_string())
            .and_then(|maps| {
                session
                    .install_cached_baked_maps(maps)
                    .map_err(|err| err.to_string())
            });
        match installed {
            Ok(()) => {
                p.bake_status = BakeStatus::Ready;
                true
            }
            Err(_) => false, // a stale or damaged cache: bake again
        }
    }

    /// Keep freshly baked maps in the local cache, on a worker.
    fn keep_pbr_baked_maps(&mut self, maps: BakedMeshMaps) {
        use crate::cdmw_pbr_paint_persist::{baked_cache_name, write_baked_cache};

        let Some(root) = self.pbr_session_root() else {
            return;
        };
        let p = &mut self.cdmw_pbr_paint;
        let (Some(session), Some(key)) = (p.session.as_ref(), p.persist.key.clone()) else {
            return;
        };
        if p.persist.cache_rx.is_some() {
            return;
        }
        let session_gen = p.session_generation;
        let name = baked_cache_name(&key, session.snapshot(), &pbr_bake_config(session));
        p.persist.cache_name = Some(name.clone());
        let (tx, rx) = bounded(1);
        p.persist.cache_rx = Some((session_gen, key, rx));
        std::thread::spawn(move || {
            let bytes = cdmw_texel::encode_baked_maps_cache(&maps, &name);
            let _ = tx.send(write_baked_cache(&root, &name, &bytes));
        });
    }

    /// Reset Paint: forget the part's kept layers, here and (through CDMW) in the draft.
    fn discard_kept_pbr_part(&mut self) {
        if let Some(rx) = self.cdmw_pbr_paint.persist.cancel_and_take_save_rx()
            && let Ok((_, memo)) = rx.recv_timeout(Duration::from_secs(10))
        {
            self.cdmw_pbr_paint.persist.memo = Some(memo);
        }
        self.cdmw_pbr_paint.persist.cache_rx = None;
        if let Some(session) = &self.cdmw_pbr_paint.session {
            // Nothing painted since the last save is saved now.
            self.cdmw_pbr_paint.persist.saved_revision = session.revision();
        }
        self.cdmw_pbr_paint.persist.changed = None;
        let (Some(root), Some(key)) = (
            self.pbr_session_root(),
            self.cdmw_pbr_paint.persist.key.clone(),
        ) else {
            return;
        };
        let textures: Vec<String> = {
            let p = &self.cdmw_pbr_paint;
            [
                &p.orig_base_color_sha,
                &p.orig_material_sha,
                &p.orig_normal_sha,
                &p.orig_detail_mask_sha,
                &p.orig_layer_mask_sha,
                &p.orig_overlay_sha,
            ]
            .into_iter()
            .filter_map(|opt| opt.as_ref().cloned())
            .collect()
        };
        let part_index = self.cdmw_pbr_paint.session_material;
        match crate::cdmw_pbr_paint_persist::remove_part_edit(&root, &key) {
            Ok(_) => self.publish_pbr_paint_edit_saved(json!({
                "what": "removed",
                "key": key,
                "part_index": part_index,
                "textures": textures,
            })),
            Err(err) => {
                self.cdmw_pbr_paint.last_message =
                    format!("Could not discard the kept paint layers: {err}");
            }
        }
    }

    /// Save the layers now if they changed (a running save is waited for first).
    fn flush_pbr_paint_save(&mut self) {
        if let Some(rx) = self.cdmw_pbr_paint.persist.save_rx.take()
            && let Ok(outcome) = rx.recv_timeout(Duration::from_secs(10))
        {
            self.finish_pbr_paint_save(outcome);
        }
        if self.start_pbr_paint_save_if_changed(true)
            && let Some(rx) = self.cdmw_pbr_paint.persist.save_rx.take()
            && let Ok(outcome) = rx.recv_timeout(Duration::from_secs(10))
        {
            self.finish_pbr_paint_save(outcome);
        }
    }

    pub(super) fn start_pbr_paint_save_if_changed(&mut self, now: bool) -> bool {
        let Some(root) = self.pbr_session_root() else {
            return false;
        };
        let p = &mut self.cdmw_pbr_paint;
        let Some(session) = p.session.as_ref() else {
            return false;
        };
        if p.persist.key.is_none() || p.stroke_in_flight || p.uv_drag_active {
            return false;
        }
        let revision = session.revision();
        if revision == p.persist.saved_revision {
            p.persist.changed = None;
            return false;
        }
        let settled = match p.persist.changed {
            Some((seen, at)) if seen == revision => {
                at.elapsed() >= crate::cdmw_pbr_paint_persist::SAVE_DELAY
            }
            _ => {
                p.persist.changed = Some((revision, Instant::now()));
                false
            }
        };
        if !(now || settled) || p.persist.save_rx.is_some() {
            return false;
        }
        let stack = session.stack().clone();
        let active = p.active_layer_id.clone();
        let counter = p.layer_counter;
        p.persist.start_save(root, stack, revision, active, counter)
    }

    fn finish_pbr_paint_save(&mut self, outcome: crate::cdmw_pbr_paint_persist::SaveOutcome) {
        let (result, memo) = outcome;
        self.cdmw_pbr_paint.persist.memo = Some(memo);
        match result {
            Ok(report) => {
                self.cdmw_pbr_paint.persist.restore_note = None;
                self.publish_pbr_paint_edit_saved(json!({
                    "what": "layers",
                    "key": report.key,
                    "file": report.file,
                    "layer_count": report.layer_count,
                    "tile_count": report.tile_count,
                    "new_tiles": report.new_tiles,
                    "removed_tiles": report.removed_tiles,
                    "needs_baked_maps": report.needs_baked_maps,
                }));
                self.cdmw_pbr_paint.persist.last_report = Some(report);
            }
            Err(ref err) if err == "save cancelled" => {}
            Err(err) => {
                self.cdmw_pbr_paint.last_message =
                    format!("Could not keep the paint layers: {err}");
                self.status = self.cdmw_pbr_paint.last_message.clone();
            }
        }
    }

    fn publish_pbr_paint_edit_saved(&mut self, payload: Value) {
        let Some(bridge) = self.cdmw_bridge.as_ref() else {
            return;
        };
        if let Err(err) = bridge.publish_pbr_paint_edit_saved(payload) {
            self.cdmw_pbr_paint.last_message =
                format!("Could not tell CDMW about the kept paint layers: {err}");
        }
    }

    /// Collect finished saves and start one once the layers stop changing.
    fn poll_pbr_paint_persist(&mut self) -> bool {
        let mut changed = false;
        if let Some(rx) = &self.cdmw_pbr_paint.persist.save_rx
            && let Ok(outcome) = rx.try_recv()
        {
            self.cdmw_pbr_paint.persist.save_rx = None;
            self.finish_pbr_paint_save(outcome);
            changed = true;
        }
        if let Some((session_gen, key, rx)) = &self.cdmw_pbr_paint.persist.cache_rx
            && let Ok(result) = rx.try_recv()
        {
            let session_gen = *session_gen;
            let key = key.clone();
            self.cdmw_pbr_paint.persist.cache_rx = None;
            if session_gen == self.cdmw_pbr_paint.session_generation
                && self.cdmw_pbr_paint.persist.key.as_deref() == Some(key.as_str())
                && let Ok(file) = result
            {
                self.publish_pbr_paint_edit_saved(json!({
                    "what": "baked_cache",
                    "key": key,
                    "file": file,
                }));
            }
            changed = true;
        }
        self.start_pbr_paint_save_if_changed(false);
        changed
    }

    pub(super) fn invalidate_pbr_paint_renderer_resources(&mut self) {
        self.cdmw_pbr_paint.base_color_slot = None;
        self.cdmw_pbr_paint.material_slot = None;
        self.cdmw_pbr_paint.normal_slot = None;
        self.cdmw_pbr_paint.emissive_slot = None;
        self.cdmw_pbr_paint.writable_slots_ready = false;
        self.cdmw_pbr_paint.uv_preview_texture = None;
    }

    pub(super) fn rebuild_pbr_paint_renderer_slots_and_sync(&mut self) {
        let had_session = self.cdmw_pbr_paint.session.is_some();
        if !had_session {
            self.invalidate_pbr_paint_renderer_resources();
            return;
        }
        self.invalidate_pbr_paint_renderer_resources();
        let lod = self.active_lod_index;
        let target_mat = self.cdmw_pbr_paint.target_material;
        let paint_mode = self.cdmw_pbr_paint.paint_mode;
        let lod_count = self
            .document
            .as_ref()
            .map_or(1, |doc| doc.lods.len().max(1));
        if paint_mode == PbrPaintMode::FullPbr
            && let Some(session) = &self.cdmw_pbr_paint.session
            && let Some(renderer) = &mut self.renderer
        {
            if self.cdmw_pbr_paint.session_has_layer_set {
                let _ = renderer.set_material_layers_bypass(lod, target_mat, true);
            }
            let w = session.stack().width;
            let h = session.stack().height;
            let comp = session.cached_composite();
            if let Some(base_img) = comp.get(&ChannelId::BaseColor) {
                let mut albedo = base_img.to_rgba8();
                if let Some(op) = comp.get(&ChannelId::Opacity) {
                    apply_opacity_to_base_color_rgba8(&mut albedo, &op.to_rgba8());
                }
                if let Ok(slot) = renderer.ensure_writable_rgba8_material_slot(
                    lod,
                    target_mat,
                    lod_count,
                    TextureRole::BaseColor,
                    w,
                    h,
                    &albedo,
                ) {
                    let key = format!("writable:{lod}:{target_mat}:{:?}", TextureRole::BaseColor);
                    record_slot_sha(&mut self.cdmw_texture_sources, slot, key);
                    self.cdmw_pbr_paint.base_color_slot = Some(slot);
                }
            }
            if let (Some(rough), Some(metal)) = (
                comp.get(&ChannelId::Roughness),
                comp.get(&ChannelId::Metalness),
            ) && let Ok(mat_rgba) = pack_crimson_desert_material_rgba8(
                w,
                h,
                rough,
                metal,
                session.stack().source_material_rgba8.as_deref(),
            ) && let Ok(slot) = renderer.ensure_writable_rgba8_material_slot(
                lod,
                target_mat,
                lod_count,
                TextureRole::Material,
                w,
                h,
                &mat_rgba,
            ) {
                let key = format!("writable:{lod}:{target_mat}:{:?}", TextureRole::Material);
                record_slot_sha(&mut self.cdmw_texture_sources, slot, key);
                self.cdmw_pbr_paint.material_slot = Some(slot);
            }
            self.cdmw_pbr_paint.writable_slots_ready =
                self.cdmw_pbr_paint.base_color_slot.is_some()
                    && self.cdmw_pbr_paint.material_slot.is_some();
        }
        if let Some(session) = &mut self.cdmw_pbr_paint.session {
            session.mark_all_dirty();
        }
        self.sync_pbr_paint_to_renderer();
    }

    pub(super) fn sync_pbr_paint_mesh_geometry(&mut self) {
        let Some(mesh) = &self.mesh else {
            return;
        };
        if self.cdmw_pbr_paint.session.is_none() {
            return;
        }
        let target_mat = self.cdmw_pbr_paint.target_material;
        let full_snap = mesh.draw_snapshot();
        if self.cdmw_pbr_paint.synced_geometry_revision == full_snap.draw_revision
            && self.cdmw_pbr_paint.synced_topology_generation == full_snap.topology_generation
        {
            return;
        }
        let filtered = filter_snapshot_for_material(&full_snap, target_mat);
        if filtered.indices.is_empty() {
            self.cdmw_pbr_paint.last_message =
                format!("Part #{target_mat} no longer has painted geometry after mesh update.");
            self.end_pbr_paint_session();
            return;
        }
        if let Some(session) = &mut self.cdmw_pbr_paint.session {
            if let Err(err) = session.refresh_geometry_preserving_stack(filtered) {
                self.cdmw_pbr_paint.last_message = format!("Paint geometry refresh failed: {err}");
                return;
            }
            let w = session.stack().width;
            let h = session.stack().height;
            let v_flip = session.uv_gbuffer().v_flip;
            self.cdmw_pbr_paint.uv_wireframe_rgba =
                rasterize_uv_wireframe_rgba8(session.snapshot(), w, h, v_flip);
        }
        self.cdmw_pbr_paint.synced_geometry_revision = full_snap.draw_revision;
        self.cdmw_pbr_paint.synced_topology_generation = full_snap.topology_generation;
        self.cdmw_pbr_paint.bake_rx = None;
        self.cdmw_pbr_paint.bake_status = BakeStatus::Idle;
        self.cdmw_pbr_paint.uv_preview_texture = None;
        self.cdmw_pbr_paint.stroke_in_flight = false;
        self.cdmw_pbr_paint.uv_drag_active = false;
        self.sync_pbr_paint_to_renderer();
    }

    pub(super) fn disarm_cdmw_pbr_paint(&mut self) {
        self.disarm_cdmw_tattoos();
        self.cancel_pbr_paint_live_stroke();
        self.cdmw_pbr_paint.active = false;
        self.cdmw_pbr_paint.last_missed_material = None;
    }

    pub(super) fn cancel_pbr_paint_live_stroke(&mut self) {
        let mut changed = false;
        if self.cdmw_pbr_paint.stroke_in_flight || self.cdmw_pbr_paint.uv_drag_active {
            if let Some(session) = &mut self.cdmw_pbr_paint.session {
                let _ = session.cancel_live_stroke();
            }
            self.cdmw_pbr_paint.stroke_in_flight = false;
            self.cdmw_pbr_paint.uv_drag_active = false;
            changed = true;
        }
        if changed {
            self.sync_pbr_paint_to_renderer();
        }
    }

    fn start_pbr_mesh_bake(&mut self) {
        let Some(session) = &self.cdmw_pbr_paint.session else {
            return;
        };
        let snapshot = session.snapshot().clone();
        let config = pbr_bake_config(session);
        let session_gen = self.cdmw_pbr_paint.session_generation;
        let key = self.cdmw_pbr_paint.persist.key.clone().unwrap_or_default();
        let (tx, rx) = bounded(1);
        self.cdmw_pbr_paint.bake_rx = Some((session_gen, key, rx));
        self.cdmw_pbr_paint.bake_status = BakeStatus::Baking;
        self.cdmw_pbr_paint.last_message =
            "Baking AO, Curvature, World Normal & Position...".to_owned();
        std::thread::spawn(move || {
            let outcome = bake_mesh_maps(&snapshot, &config).map_err(|err| err.to_string());
            let _ = tx.send(outcome);
        });
    }

    pub(super) fn sync_pbr_paint_to_renderer(&mut self) {
        let Some(session) = &mut self.cdmw_pbr_paint.session else {
            return;
        };
        let w = session.stack().width;
        let h = session.stack().height;
        let paint_mode = self.cdmw_pbr_paint.paint_mode;
        let view = self.cdmw_pbr_paint.view_channel;
        let dirty_opt = session.take_dirty_tiles();
        if (paint_mode != PbrPaintMode::FullPbr
            || (view == PbrViewChannel::PbrResult && self.cdmw_pbr_paint.writable_slots_ready))
            && matches!(dirty_opt.as_ref(), Some(rects) if rects.is_empty())
        {
            return;
        }

        let lod = self.active_lod_index;
        let target_mat = self.cdmw_pbr_paint.target_material;
        let lod_count = self
            .document
            .as_ref()
            .map_or(1, |doc| doc.lods.len().max(1));

        if paint_mode != PbrPaintMode::FullPbr {
            let base_rgba = session
                .cached_composite()
                .get(&ChannelId::BaseColor)
                .map(|img| img.to_rgba8());
            let Some(scalar_or_overlay_rgba) = base_rgba else {
                return;
            };
            let layer_set = self
                .cdmw_material_layers
                .iter()
                .find(|s| s.lod_index == lod && s.material_index == target_mat);
            let live_spec: Option<(Vec<u8>, TextureRole, String)> = match paint_mode {
                PbrPaintMode::LiveVer2Overlay => self
                    .cdmw_pbr_paint
                    .orig_overlay_sha
                    .clone()
                    .map(|sha| (scalar_or_overlay_rgba, TextureRole::LayerMask, sha)),
                PbrPaintMode::LiveVer2DetailMask => self
                    .cdmw_pbr_paint
                    .orig_detail_mask_sha
                    .clone()
                    .zip(self.cdmw_pbr_paint.orig_target_rgba.as_deref())
                    .and_then(|(sha, orig)| {
                        let ch = self.cdmw_pbr_paint.detail_mask_channel.index();
                        pack_single_channel_into_rgba8(orig, ch, &scalar_or_overlay_rgba)
                            .ok()
                            .map(|packed| (packed, TextureRole::LayerMask, sha))
                    }),
                PbrPaintMode::LiveDyeLayerMask => self
                    .cdmw_pbr_paint
                    .orig_layer_mask_sha
                    .clone()
                    .zip(self.cdmw_pbr_paint.orig_target_rgba.as_deref())
                    .and_then(|(sha, orig)| {
                        let ch = self.cdmw_pbr_paint.dye_mask_channel.index();
                        pack_single_channel_into_rgba8(orig, ch, &scalar_or_overlay_rgba)
                            .ok()
                            .map(|packed| (packed, TextureRole::LayerMask, sha))
                    }),
                PbrPaintMode::CutoutAlphaMask => self
                    .cdmw_pbr_paint
                    .orig_base_color_sha
                    .clone()
                    .zip(self.cdmw_pbr_paint.orig_target_rgba.as_deref())
                    .and_then(|(sha, orig)| {
                        pack_single_channel_into_rgba8(orig, 3, &scalar_or_overlay_rgba)
                            .ok()
                            .map(|packed| (packed, TextureRole::BaseColor, sha))
                    }),
                PbrPaintMode::EyeCoverMask => resolve_eye_cover_source(
                    &self.cdmw_texture_resources,
                    &self.cdmw_layer_texture_edits,
                    layer_set,
                    lod,
                    target_mat,
                )
                .zip(self.cdmw_pbr_paint.orig_target_rgba.as_deref())
                .and_then(|((sha, role, _, _), orig)| {
                    pack_single_channel_into_rgba8(orig, 0, &scalar_or_overlay_rgba)
                        .ok()
                        .map(|packed| (packed, role, sha))
                }),
                PbrPaintMode::FullPbr => None,
            };

            let Some((rgba, role, source_sha)) = live_spec else {
                return;
            };
            let Some(renderer) = &mut self.renderer else {
                return;
            };
            if let Err(err) = push_rgba8_dds_to_renderer(
                renderer,
                &self.cdmw_texture_sources,
                &mut self.cdmw_material_layers,
                &mut self.cdmw_layer_texture_edits,
                Some(source_sha.as_str()),
                w,
                h,
                &rgba,
                role,
            ) {
                self.cdmw_pbr_paint.last_message = format!("GPU live shader warning: {err}");
            }
            self.cdmw_pbr_paint.last_live_sync = Some(Instant::now());
            if let Some(window) = &self.window {
                window.request_redraw();
            }
            return;
        }

        enum UploadMode {
            DirtyTiles {
                base: Vec<DirtyTilePixelRect>,
                mat: Vec<DirtyTilePixelRect>,
                norm_tiles: Option<Vec<DirtyTilePixelRect>>,
                norm_init: Option<Vec<u8>>,
                emissive_tiles: Option<Vec<DirtyTilePixelRect>>,
                emissive_init: Option<Vec<u8>>,
            },
            FullWritable {
                base: Option<Vec<u8>>,
                mat: Option<Vec<u8>>,
                norm: Option<Vec<u8>>,
                emissive: Option<Vec<u8>>,
            },
            DdsFallback {
                display: Option<Vec<u8>>,
                mat: Option<Vec<u8>>,
                norm: Option<Vec<u8>>,
                emissive: Option<Vec<u8>>,
            },
        }

        let comp = session.cached_composite();
        let preview_emissive =
            comp.contains_key(&ChannelId::Emissive) || self.cdmw_pbr_paint.emissive_slot.is_some();
        let preview_cutout = self.cdmw_pbr_paint.session_had_cutout_alpha
            || comp.contains_key(&ChannelId::Opacity)
            || comp
                .get(&ChannelId::BaseColor)
                .is_some_and(|img| has_non_opaque_alpha(&img.to_rgba8()));
        let diagnostic_display_rgba = |view: PbrViewChannel| -> Option<Vec<u8>> {
            match view {
                PbrViewChannel::PbrResult | PbrViewChannel::BaseColor => {
                    comp.get(&ChannelId::BaseColor).map(|img| img.to_rgba8())
                }
                PbrViewChannel::Roughness => comp
                    .get(&ChannelId::Roughness)
                    .map(|img| linear_rgba8_to_srgb_display(img.to_rgba8())),
                PbrViewChannel::Metalness => comp
                    .get(&ChannelId::Metalness)
                    .map(|img| linear_rgba8_to_srgb_display(img.to_rgba8())),
                PbrViewChannel::BakedAo => session
                    .baked()
                    .map(|b| linear_rgba8_to_srgb_display(mask16_to_rgba8(&b.ao))),
                PbrViewChannel::BakedCurvature => session
                    .baked()
                    .map(|b| linear_rgba8_to_srgb_display(mask16_to_rgba8(&b.curvature))),
                PbrViewChannel::WorldNormal => session.baked().map(|b| b.world_normal.to_rgba8()),
                PbrViewChannel::Position => session
                    .baked()
                    .map(|b| linear_rgba8_to_srgb_display(b.position.to_rgba8())),
                PbrViewChannel::UvOverlap => Some(session.uv_gbuffer().overlap_highlight_rgba8()),
            }
        };
        let upload_mode = if self.cdmw_pbr_paint.writable_slots_ready {
            if view == PbrViewChannel::PbrResult {
                match dirty_opt {
                    Some(rects) => {
                        let mut base_tiles =
                            session.extract_dirty_rgba8_tiles(ChannelId::BaseColor, &rects);
                        if comp.contains_key(&ChannelId::Opacity) {
                            let op_tiles =
                                session.extract_dirty_rgba8_tiles(ChannelId::Opacity, &rects);
                            for (bt, ot) in base_tiles.iter_mut().zip(op_tiles.iter()) {
                                apply_opacity_to_base_color_rgba8(&mut bt.pixels, &ot.pixels);
                            }
                        }
                        let base = base_tiles
                            .into_iter()
                            .map(dirty_tile_to_pixel_rect)
                            .collect();
                        let mat = session
                            .extract_dirty_packed_material_tiles(&rects)
                            .into_iter()
                            .map(dirty_tile_to_pixel_rect)
                            .collect();
                        let (norm_tiles, norm_init) = if let Some(nimg) =
                            comp.get(&ChannelId::Normal)
                        {
                            if self.cdmw_pbr_paint.normal_slot.is_some() {
                                (
                                    Some(
                                        session
                                            .extract_dirty_rgba8_tiles(ChannelId::Normal, &rects)
                                            .into_iter()
                                            .map(dirty_tile_to_pixel_rect)
                                            .collect(),
                                    ),
                                    None,
                                )
                            } else {
                                (None, Some(nimg.to_rgba8()))
                            }
                        } else {
                            (None, None)
                        };
                        let (emissive_tiles, emissive_init) = if let Some(eimg) =
                            comp.get(&ChannelId::Emissive)
                        {
                            if self.cdmw_pbr_paint.emissive_slot.is_some() {
                                (
                                    Some(
                                        session
                                            .extract_dirty_rgba8_tiles(ChannelId::Emissive, &rects)
                                            .into_iter()
                                            .map(dirty_tile_to_pixel_rect)
                                            .collect(),
                                    ),
                                    None,
                                )
                            } else {
                                (None, Some(eimg.to_rgba8()))
                            }
                        } else {
                            (None, None)
                        };
                        UploadMode::DirtyTiles {
                            base,
                            mat,
                            norm_tiles,
                            norm_init,
                            emissive_tiles,
                            emissive_init,
                        }
                    }
                    None => {
                        let base = comp.get(&ChannelId::BaseColor).map(|img| {
                            let mut rgba = img.to_rgba8();
                            if let Some(op) = comp.get(&ChannelId::Opacity) {
                                apply_opacity_to_base_color_rgba8(&mut rgba, &op.to_rgba8());
                            }
                            rgba
                        });
                        let mat = match (
                            comp.get(&ChannelId::Roughness),
                            comp.get(&ChannelId::Metalness),
                        ) {
                            (Some(rough), Some(metal)) => pack_crimson_desert_material_rgba8(
                                w,
                                h,
                                rough,
                                metal,
                                session.stack().source_material_rgba8.as_deref(),
                            )
                            .ok(),
                            _ => None,
                        };
                        let norm = comp
                            .get(&ChannelId::Normal)
                            .map(|img| img.to_rgba8())
                            .or_else(|| {
                                self.cdmw_pbr_paint.normal_slot.map(|_| {
                                    [128u8, 128, 255, 255].repeat((w as usize) * (h as usize))
                                })
                            });
                        let emissive = comp
                            .get(&ChannelId::Emissive)
                            .map(|img| img.to_rgba8())
                            .or_else(|| {
                                self.cdmw_pbr_paint
                                    .emissive_slot
                                    .map(|_| [0u8, 0, 0, 255].repeat((w as usize) * (h as usize)))
                            });
                        UploadMode::FullWritable {
                            base,
                            mat,
                            norm,
                            emissive,
                        }
                    }
                }
            } else {
                UploadMode::FullWritable {
                    base: diagnostic_display_rgba(view),
                    mat: None,
                    norm: None,
                    emissive: None,
                }
            }
        } else {
            let display = if view == PbrViewChannel::PbrResult {
                comp.get(&ChannelId::BaseColor).map(|img| {
                    let mut rgba = img.to_rgba8();
                    if let Some(op) = comp.get(&ChannelId::Opacity) {
                        apply_opacity_to_base_color_rgba8(&mut rgba, &op.to_rgba8());
                    }
                    rgba
                })
            } else {
                diagnostic_display_rgba(view)
            };
            let mat = if view == PbrViewChannel::PbrResult {
                match (
                    comp.get(&ChannelId::Roughness),
                    comp.get(&ChannelId::Metalness),
                ) {
                    (Some(rough), Some(metal)) => pack_crimson_desert_material_rgba8(
                        w,
                        h,
                        rough,
                        metal,
                        session.stack().source_material_rgba8.as_deref(),
                    )
                    .ok(),
                    _ => None,
                }
            } else {
                None
            };
            let norm = if view == PbrViewChannel::PbrResult {
                comp.get(&ChannelId::Normal)
                    .map(|img| img.to_rgba8())
                    .or_else(|| {
                        self.cdmw_pbr_paint
                            .normal_slot
                            .map(|_| [128u8, 128, 255, 255].repeat((w as usize) * (h as usize)))
                    })
            } else {
                None
            };
            let emissive = if view == PbrViewChannel::PbrResult {
                comp.get(&ChannelId::Emissive)
                    .map(|img| img.to_rgba8())
                    .or_else(|| {
                        self.cdmw_pbr_paint
                            .emissive_slot
                            .map(|_| [0u8, 0, 0, 255].repeat((w as usize) * (h as usize)))
                    })
            } else {
                None
            };
            UploadMode::DdsFallback {
                display,
                mat,
                norm,
                emissive,
            }
        };

        let Some(renderer) = &mut self.renderer else {
            return;
        };
        if paint_mode == PbrPaintMode::FullPbr && view != PbrViewChannel::PbrResult {
            if self
                .cdmw_pbr_paint
                .saved_view_mode_before_diagnostic
                .is_none()
            {
                self.cdmw_pbr_paint.saved_view_mode_before_diagnostic = Some(self.view_mode);
            }
            self.view_mode = ViewMode::BaseColor;
            renderer.set_view_mode(ViewMode::BaseColor);
        } else if let Some(prev_view) = self.cdmw_pbr_paint.saved_view_mode_before_diagnostic.take()
        {
            self.view_mode = prev_view;
            renderer.set_view_mode(prev_view);
        }
        if paint_mode == PbrPaintMode::FullPbr
            && view == PbrViewChannel::PbrResult
            && (preview_emissive || preview_cutout)
        {
            let _ = renderer.enable_pbr_paint_preview_overrides(
                lod,
                target_mat,
                preview_emissive,
                preview_cutout,
            );
        }
        let mut warn: Option<String> = None;

        let upload_single_or_init = |renderer: &mut WindowRenderer,
                                     slot_ref: &mut Option<usize>,
                                     sources: &mut Vec<String>,
                                     role: TextureRole,
                                     tiles: Vec<DirtyTilePixelRect>,
                                     init_rgba: Option<Vec<u8>>|
         -> Result<(), String> {
            if let Some(slot) = *slot_ref {
                renderer
                    .upload_material_texture_tiles(slot, &tiles)
                    .map(|_| ())
                    .map_err(|err| err.to_string())
            } else if let Some(rgba) = init_rgba {
                let slot = renderer
                    .ensure_writable_rgba8_material_slot(
                        lod, target_mat, lod_count, role, w, h, &rgba,
                    )
                    .map_err(|err| err.to_string())?;
                record_slot_sha(
                    sources,
                    slot,
                    format!("writable:{lod}:{target_mat}:{role:?}"),
                );
                *slot_ref = Some(slot);
                Ok(())
            } else {
                Ok(())
            }
        };

        match upload_mode {
            UploadMode::DirtyTiles {
                base,
                mat,
                norm_tiles,
                norm_init,
                emissive_tiles,
                emissive_init,
            } => {
                if let Some(slot) = self.cdmw_pbr_paint.base_color_slot
                    && let Err(err) = renderer.upload_material_texture_tiles(slot, &base)
                {
                    warn = Some(err.to_string());
                }
                if let Some(slot) = self.cdmw_pbr_paint.material_slot
                    && let Err(err) = renderer.upload_material_texture_tiles(slot, &mat)
                {
                    warn = warn.or_else(|| Some(err.to_string()));
                }
                if (norm_tiles.is_some() || norm_init.is_some())
                    && let Err(err) = upload_single_or_init(
                        renderer,
                        &mut self.cdmw_pbr_paint.normal_slot,
                        &mut self.cdmw_texture_sources,
                        TextureRole::Normal,
                        norm_tiles.unwrap_or_default(),
                        norm_init,
                    )
                {
                    warn = warn.or(Some(err));
                }
                if (emissive_tiles.is_some() || emissive_init.is_some())
                    && let Err(err) = upload_single_or_init(
                        renderer,
                        &mut self.cdmw_pbr_paint.emissive_slot,
                        &mut self.cdmw_texture_sources,
                        TextureRole::Emissive,
                        emissive_tiles.unwrap_or_default(),
                        emissive_init,
                    )
                {
                    warn = warn.or(Some(err));
                }
            }
            UploadMode::FullWritable {
                base,
                mat,
                norm,
                emissive,
            } => {
                if let Some(rgba) = base
                    && let Some(slot) = self.cdmw_pbr_paint.base_color_slot
                {
                    let rect = DirtyTilePixelRect {
                        x: 0,
                        y: 0,
                        width: w,
                        height: h,
                        rgba8: rgba,
                    };
                    if let Err(err) = renderer.upload_material_texture_tiles(slot, &[rect]) {
                        warn = Some(err.to_string());
                    }
                }
                if let Some(rgba) = mat
                    && let Some(slot) = self.cdmw_pbr_paint.material_slot
                {
                    let rect = DirtyTilePixelRect {
                        x: 0,
                        y: 0,
                        width: w,
                        height: h,
                        rgba8: rgba,
                    };
                    if let Err(err) = renderer.upload_material_texture_tiles(slot, &[rect]) {
                        warn = warn.or_else(|| Some(err.to_string()));
                    }
                }
                if let Some(rgba) = norm {
                    let tiles = vec![DirtyTilePixelRect {
                        x: 0,
                        y: 0,
                        width: w,
                        height: h,
                        rgba8: rgba.clone(),
                    }];
                    if let Err(err) = upload_single_or_init(
                        renderer,
                        &mut self.cdmw_pbr_paint.normal_slot,
                        &mut self.cdmw_texture_sources,
                        TextureRole::Normal,
                        tiles,
                        Some(rgba),
                    ) {
                        warn = warn.or(Some(err));
                    }
                }
                if let Some(rgba) = emissive {
                    let tiles = vec![DirtyTilePixelRect {
                        x: 0,
                        y: 0,
                        width: w,
                        height: h,
                        rgba8: rgba.clone(),
                    }];
                    if let Err(err) = upload_single_or_init(
                        renderer,
                        &mut self.cdmw_pbr_paint.emissive_slot,
                        &mut self.cdmw_texture_sources,
                        TextureRole::Emissive,
                        tiles,
                        Some(rgba),
                    ) {
                        warn = warn.or(Some(err));
                    }
                }
            }
            UploadMode::DdsFallback {
                display,
                mat,
                norm,
                emissive,
            } => {
                if let Some(rgba) = &display {
                    let res = if let Some(slot) = self.cdmw_pbr_paint.base_color_slot {
                        encode_rgba8_dds(w, h, rgba, TextureRole::BaseColor)
                            .map_err(|err| err.to_string())
                            .and_then(|dds| {
                                renderer
                                    .replace_material_texture(slot, &dds)
                                    .map_err(|err| err.to_string())
                            })
                    } else {
                        push_rgba8_dds_to_renderer(
                            renderer,
                            &self.cdmw_texture_sources,
                            &mut self.cdmw_material_layers,
                            &mut self.cdmw_layer_texture_edits,
                            self.cdmw_pbr_paint.base_color_source.as_deref(),
                            w,
                            h,
                            rgba,
                            TextureRole::BaseColor,
                        )
                    };
                    if let Err(err) = res {
                        warn = Some(err);
                    }
                }
                if let Some(packed_mat) = &mat {
                    let res = if let Some(slot) = self.cdmw_pbr_paint.material_slot {
                        encode_rgba8_dds(w, h, packed_mat, TextureRole::Material)
                            .map_err(|err| err.to_string())
                            .and_then(|dds| {
                                renderer
                                    .replace_material_texture(slot, &dds)
                                    .map_err(|err| err.to_string())
                            })
                    } else {
                        push_rgba8_dds_to_renderer(
                            renderer,
                            &self.cdmw_texture_sources,
                            &mut self.cdmw_material_layers,
                            &mut self.cdmw_layer_texture_edits,
                            self.cdmw_pbr_paint.material_source.as_deref(),
                            w,
                            h,
                            packed_mat,
                            TextureRole::Material,
                        )
                    };
                    if let Err(err) = res {
                        warn = warn.or(Some(err));
                    }
                }
                if let Some(normal_rgba) = &norm {
                    let res = if let Some(slot) = self.cdmw_pbr_paint.normal_slot {
                        encode_rgba8_dds(w, h, normal_rgba, TextureRole::Normal)
                            .map_err(|err| err.to_string())
                            .and_then(|dds| {
                                renderer
                                    .replace_material_texture(slot, &dds)
                                    .map_err(|err| err.to_string())
                            })
                    } else {
                        push_rgba8_dds_to_renderer(
                            renderer,
                            &self.cdmw_texture_sources,
                            &mut self.cdmw_material_layers,
                            &mut self.cdmw_layer_texture_edits,
                            self.cdmw_pbr_paint.normal_source.as_deref(),
                            w,
                            h,
                            normal_rgba,
                            TextureRole::Normal,
                        )
                    };
                    if let Err(err) = res {
                        warn = warn.or(Some(err));
                    }
                }
                if let Some(emissive_rgba) = &emissive {
                    let res = if let Some(slot) = self.cdmw_pbr_paint.emissive_slot {
                        encode_rgba8_dds(w, h, emissive_rgba, TextureRole::Emissive)
                            .map_err(|err| err.to_string())
                            .and_then(|dds| {
                                renderer
                                    .replace_material_texture(slot, &dds)
                                    .map_err(|err| err.to_string())
                            })
                    } else {
                        upload_single_or_init(
                            renderer,
                            &mut self.cdmw_pbr_paint.emissive_slot,
                            &mut self.cdmw_texture_sources,
                            TextureRole::Emissive,
                            Vec::new(),
                            Some(emissive_rgba.clone()),
                        )
                    };
                    if let Err(err) = res {
                        warn = warn.or(Some(err));
                    }
                }
            }
        }
        if let Some(err) = warn {
            self.cdmw_pbr_paint.last_message = format!("GPU texture sync warning: {err}");
        }
        self.cdmw_pbr_paint.last_live_sync = Some(Instant::now());
        if let Some(window) = &self.window {
            window.request_redraw();
        }
    }

    pub(super) fn apply_pbr_paint_to_mesh(&mut self, open_build_mod: bool, auto_sync: bool) {
        if !self.cdmw_mode() {
            return;
        }
        let Some(bridge_root) = self.cdmw_bridge.as_ref().map(|b| b.root().to_path_buf()) else {
            return;
        };
        let Some(session) = &self.cdmw_pbr_paint.session else {
            return;
        };
        let paint_mode = self.cdmw_pbr_paint.paint_mode;
        let lod = self.active_lod_index;
        let part_index = self.cdmw_pbr_paint.target_material;
        let part_label = self.part_short_label(part_index);
        let part_name = self.cdmw_pbr_paint.session_part_name.clone();
        let material_name = self.cdmw_pbr_paint.session_material_name.clone();
        let w = session.stack().width;
        let h = session.stack().height;
        self.cdmw_pbr_paint.apply_sequence += 1;
        let sequence = self.cdmw_pbr_paint.apply_sequence;

        let payload_res: Result<Option<serde_json::Value>, String> = if paint_mode
            != PbrPaintMode::FullPbr
        {
            let scalar_rgba = session
                .cached_composite()
                .get(&ChannelId::BaseColor)
                .map(|img| img.to_rgba8())
                .ok_or_else(|| "missing painted composite".to_owned());
            scalar_rgba.and_then(|scalar| {
                let layer_set = self
                    .cdmw_material_layers
                    .iter()
                    .find(|s| s.lod_index == lod && s.material_index == part_index);
                let target: Option<(&str, String, Vec<u8>)> = match paint_mode {
                    PbrPaintMode::LiveVer2Overlay => self
                        .cdmw_pbr_paint
                        .orig_overlay_sha
                        .clone()
                        .map(|sha| ("layer_mask", sha, scalar)),
                    PbrPaintMode::LiveVer2DetailMask => self
                        .cdmw_pbr_paint
                        .orig_detail_mask_sha
                        .clone()
                        .zip(self.cdmw_pbr_paint.orig_target_rgba.as_deref())
                        .map(|(sha, orig)| {
                            let ch = self.cdmw_pbr_paint.detail_mask_channel.index();
                            pack_single_channel_into_rgba8(orig, ch, &scalar)
                                .map(|packed| ("layer_mask", sha, packed))
                        })
                        .transpose()?,
                    PbrPaintMode::LiveDyeLayerMask => self
                        .cdmw_pbr_paint
                        .orig_layer_mask_sha
                        .clone()
                        .zip(self.cdmw_pbr_paint.orig_target_rgba.as_deref())
                        .map(|(sha, orig)| {
                            let ch = self.cdmw_pbr_paint.dye_mask_channel.index();
                            pack_single_channel_into_rgba8(orig, ch, &scalar)
                                .map(|packed| ("layer_mask", sha, packed))
                        })
                        .transpose()?,
                    PbrPaintMode::CutoutAlphaMask => self
                        .cdmw_pbr_paint
                        .orig_base_color_sha
                        .clone()
                        .zip(self.cdmw_pbr_paint.orig_target_rgba.as_deref())
                        .map(|(sha, orig)| {
                            pack_single_channel_into_rgba8(orig, 3, &scalar)
                                .map(|packed| ("base_color", sha, packed))
                        })
                        .transpose()?,
                    PbrPaintMode::EyeCoverMask => resolve_eye_cover_source(
                        &self.cdmw_texture_resources,
                        &self.cdmw_layer_texture_edits,
                        layer_set,
                        lod,
                        part_index,
                    )
                    .zip(self.cdmw_pbr_paint.orig_target_rgba.as_deref())
                    .map(|((sha, _, role_name, _), orig)| {
                        pack_single_channel_into_rgba8(orig, 0, &scalar)
                            .map(|packed| (role_name, sha, packed))
                    })
                    .transpose()?,
                    PbrPaintMode::FullPbr => None,
                };
                if let Some((role_name, sha, pixels)) = target {
                    let specs = [PbrPaintDirectFileSpec {
                        role: role_name,
                        source_sha256: &sha,
                        pixels: &pixels,
                    }];
                    build_direct_textures_apply_payload(
                        &bridge_root,
                        sequence,
                        part_index,
                        &part_name,
                        &material_name,
                        &format!("3D Paint: {}", paint_mode.label()),
                        w,
                        h,
                        open_build_mod,
                        auto_sync,
                        &specs,
                    )
                    .map(Some)
                } else {
                    Err("Missing source texture hash for Apply to Mesh.".to_owned())
                }
            })
        } else {
            let orig_emissive_sha = find_texture_for_role(
                &self.cdmw_texture_resources,
                TextureRole::Emissive,
                lod,
                part_index,
            )
            .map(|t| t.metadata.source_sha256.to_ascii_lowercase());
            let has_layered_or_unlinked = self.cdmw_pbr_paint.session_has_layer_set
                || self.cdmw_pbr_paint.orig_base_color_sha.is_none();
            if has_layered_or_unlinked && auto_sync {
                Ok(None)
            } else {
                let dilation = if auto_sync && !has_layered_or_unlinked {
                    2
                } else {
                    8
                };
                session
                    .export_packed_maps(dilation)
                    .map_err(|err| err.to_string())
                    .and_then(|packed| {
                        let new_emissive = packed
                            .emissive_rgba8
                            .as_ref()
                            .is_some_and(|p| has_non_black_emissive(p))
                            && orig_emissive_sha.is_none();
                        let new_cutout_opacity = packed
                            .albedo_rgba8
                            .as_deref()
                            .is_some_and(has_non_opaque_alpha)
                            && !self.cdmw_pbr_paint.session_had_cutout_alpha;
                        let rgb_emissive_on_single_channel =
                            self.cdmw_pbr_paint.orig_emissive_single_channel
                                && packed
                                    .emissive_rgba8
                                    .as_deref()
                                    .is_some_and(has_rgb_emissive_color);
                        if has_layered_or_unlinked
                            || new_emissive
                            || new_cutout_opacity
                            || rgb_emissive_on_single_channel
                        {
                            if auto_sync {
                                return Ok(None);
                            }
                            let albedo = packed
                                .albedo_rgba8
                                .as_deref()
                                .ok_or_else(|| "missing baked albedo map".to_owned())?;
                            let material = packed
                                .material_rgba8
                                .as_deref()
                                .ok_or_else(|| "missing baked material map".to_owned())?;
                            build_baked_pbr_apply_payload(
                                &bridge_root,
                                sequence,
                                &BakedPbrApplyInputs {
                                    part_index,
                                    part_name: &part_name,
                                    material_name: &material_name,
                                    width: packed.width,
                                    height: packed.height,
                                    normal_y_inverted: self
                                        .cdmw_pbr_paint
                                        .session_normal_y_inverted,
                                    open_build_mod,
                                    auto_sync,
                                    albedo_rgba8: albedo,
                                    material_rgba8: material,
                                    normal_rgba8: packed.normal_rgba8.as_deref(),
                                    emissive_rgba8: packed.emissive_rgba8.as_deref(),
                                },
                            )
                            .map(Some)
                        } else {
                            let mut specs: Vec<PbrPaintDirectFileSpec<'_>> = Vec::new();
                            if let (Some(sha), Some(px)) = (
                                self.cdmw_pbr_paint.orig_base_color_sha.as_deref(),
                                packed.albedo_rgba8.as_deref(),
                            ) {
                                specs.push(PbrPaintDirectFileSpec {
                                    role: "base_color",
                                    source_sha256: sha,
                                    pixels: px,
                                });
                            }
                            if let (Some(sha), Some(px)) = (
                                self.cdmw_pbr_paint.orig_material_sha.as_deref(),
                                packed.material_rgba8.as_deref(),
                            ) {
                                specs.push(PbrPaintDirectFileSpec {
                                    role: "material",
                                    source_sha256: sha,
                                    pixels: px,
                                });
                            }
                            if let (Some(sha), Some(px)) = (
                                self.cdmw_pbr_paint.orig_normal_sha.as_deref(),
                                packed.normal_rgba8.as_deref(),
                            ) {
                                specs.push(PbrPaintDirectFileSpec {
                                    role: "normal",
                                    source_sha256: sha,
                                    pixels: px,
                                });
                            }
                            if let (Some(sha), Some(px)) = (
                                orig_emissive_sha.as_deref(),
                                packed.emissive_rgba8.as_deref(),
                            ) {
                                specs.push(PbrPaintDirectFileSpec {
                                    role: "emissive",
                                    source_sha256: sha,
                                    pixels: px,
                                });
                            }
                            if specs.is_empty() {
                                return Err("No editable direct texture hashes found.".to_owned());
                            }
                            build_direct_textures_apply_payload(
                                &bridge_root,
                                sequence,
                                part_index,
                                &part_name,
                                &material_name,
                                "3D Paint: Full PBR",
                                packed.width,
                                packed.height,
                                open_build_mod,
                                auto_sync,
                                &specs,
                            )
                            .map(Some)
                        }
                    })
            }
        };

        match payload_res {
            Ok(Some(payload)) => {
                let publish_res = self
                    .cdmw_bridge
                    .as_ref()
                    .ok_or_else(|| "missing CDMW bridge".to_owned())
                    .and_then(|bridge| {
                        bridge
                            .publish_pbr_paint_apply(payload)
                            .map_err(|err| err.to_string())
                    });
                match publish_res {
                    Ok(()) => {
                        if !auto_sync {
                            self.cdmw_pbr_paint.last_message = if open_build_mod {
                                format!("Applied {part_label} — opening Build Mod...")
                            } else {
                                format!("Applied {part_label} to mesh session.")
                            };
                            self.status = self.cdmw_pbr_paint.last_message.clone();
                        }
                    }
                    Err(err) => {
                        self.cdmw_pbr_paint.last_message = format!("Apply publish failed: {err}");
                        self.status = self.cdmw_pbr_paint.last_message.clone();
                    }
                }
            }
            Ok(None) => {}
            Err(err) => {
                if !auto_sync {
                    self.cdmw_pbr_paint.last_message = format!("Apply failed: {err}");
                    self.status = self.cdmw_pbr_paint.last_message.clone();
                }
            }
        }
    }

    fn ensure_active_paint_layer(&mut self) {
        let Some(session) = &self.cdmw_pbr_paint.session else {
            return;
        };
        if self.cdmw_pbr_paint.tool == PbrBrushTool::LayerMask {
            let exists = session
                .stack()
                .layers
                .iter()
                .any(|l| l.id == self.cdmw_pbr_paint.active_layer_id);
            if !exists && let Some(layer) = session.stack().layers.last() {
                self.cdmw_pbr_paint.active_layer_id = layer.id.clone();
            }
            return;
        }
        let valid = session.stack().layers.iter().any(|l| {
            l.id == self.cdmw_pbr_paint.active_layer_id && matches!(l.kind, LayerKind::Paint { .. })
        });
        if !valid
            && let Some(layer) = session
                .stack()
                .layers
                .iter()
                .rev()
                .find(|l| matches!(l.kind, LayerKind::Paint { .. }))
        {
            self.cdmw_pbr_paint.active_layer_id = layer.id.clone();
        }
    }

    pub(super) fn handle_pbr_paint_pointer(
        &mut self,
        event: &ViewportPointerEvent,
        rectangle: egui::Rect,
    ) -> bool {
        if !self.cdmw_pbr_paint.is_painting_active()
            || self.cdmw_browsing()
            || self.cdmw_morph_comparison_active()
        {
            return false;
        }
        match event {
            ViewportPointerEvent::Orbit(_) | ViewportPointerEvent::Pan(_) => {
                if self.cdmw_pbr_paint.stroke_in_flight {
                    self.finish_pbr_paint_stroke();
                }
                false
            }
            ViewportPointerEvent::PrimaryPressed(point) => {
                if self.cdmw_busy() {
                    self.cdmw_pbr_paint.last_message =
                        "Wait for the pending CDMW operation to finish before painting.".to_owned();
                    self.status = self.cdmw_pbr_paint.last_message.clone();
                    return true;
                }
                let rel = [point.x - rectangle.left(), point.y - rectangle.top()];
                let paint_cam = orbit_camera_to_paint_camera(&self.camera, rectangle);
                if self.cdmw_pbr_paint.tool == PbrBrushTool::Eyedropper
                    || self.cdmw_pbr_paint.alt_eyedropper
                {
                    if let Some(sampled) = self
                        .cdmw_pbr_paint
                        .session
                        .as_ref()
                        .and_then(|session| session.sample_3d_channels(&paint_cam, rel))
                    {
                        self.cdmw_pbr_paint.apply_sampled_channels(&sampled);
                        self.cdmw_pbr_paint.last_message =
                            if self.cdmw_pbr_paint.paint_mode.is_scalar_mask() {
                                format!("Sampled mask value: {:.2}", self.cdmw_pbr_paint.mask_value)
                            } else {
                                let [r, g, b] = self.cdmw_pbr_paint.brush_color;
                                format!(
                                    "Sampled RGB({r}, {g}, {b}) R={:.2} M={:.2}",
                                    self.cdmw_pbr_paint.brush_roughness,
                                    self.cdmw_pbr_paint.brush_metalness,
                                )
                            };
                        if self.cdmw_pbr_paint.tool == PbrBrushTool::Eyedropper
                            && !self.cdmw_pbr_paint.alt_eyedropper
                        {
                            self.cdmw_pbr_paint.tool = PbrBrushTool::Paint;
                        }
                    } else {
                        self.cdmw_pbr_paint.last_message =
                            "No surface hit to sample under cursor".to_owned();
                    }
                    self.status = self.cdmw_pbr_paint.last_message.clone();
                    return true;
                }

                if self.cdmw_pbr_paint.tool == PbrBrushTool::Decal {
                    self.stamp_pbr_decal(&paint_cam, rel);
                    return true;
                }
                self.ensure_active_paint_layer();
                let events = self.egui_context.input(|input| input.events.clone());
                self.cdmw_pbr_paint.take_pen_pressure(&events, true);
                let brush = self.cdmw_pbr_paint.pressure_brush();
                let target_mat = self.cdmw_pbr_paint.target_material;
                let target_label = self.part_short_label(target_mat);
                self.cdmw_pbr_paint.stroke_stamps_total = 0;
                self.cdmw_pbr_paint.stroke_texels_total = 0;

                let stroke_res = self.cdmw_pbr_paint.session.as_mut().map(|session| {
                    session.begin_live_stroke();
                    session.continue_live_stroke_3d(&paint_cam, &brush, rel)
                });
                match stroke_res {
                    Some(Ok(out)) => {
                        self.cdmw_pbr_paint.stroke_in_flight = true;
                        self.cdmw_pbr_paint.stroke_stamps_total += out.stamps_applied;
                        self.cdmw_pbr_paint.stroke_texels_total += out.texels_touched;
                        if out.stamps_applied == 0 {
                            let (ray_o, ray_d) = paint_cam.screen_to_ray(rel[0], rel[1]);
                            let hit_other = self.mesh.as_ref().and_then(|mesh| {
                                let full_snap = mesh.draw_snapshot();
                                find_hit_material_on_snapshot(
                                    &full_snap,
                                    ray_o,
                                    ray_d,
                                    paint_cam.near,
                                    paint_cam.far,
                                )
                            });
                            if let Some(other) = hit_other.filter(|&m| m != target_mat) {
                                let other_label = self.part_short_label(other);
                                self.cdmw_pbr_paint.last_missed_material = Some(other);
                                self.cdmw_pbr_paint.last_message = format!(
                                    "Clicked {other_label}, active target is {target_label}"
                                );
                            } else {
                                self.cdmw_pbr_paint.last_message =
                                    format!("No hit on {target_label} under cursor");
                            }
                        } else if out.texels_touched > 0 {
                            self.cdmw_pbr_paint.last_missed_material = None;
                            self.cdmw_pbr_paint.last_message = format!(
                                "Painting {target_label} ({} texels)...",
                                out.texels_touched
                            );
                        } else {
                            self.cdmw_pbr_paint.last_missed_material = None;
                            self.cdmw_pbr_paint.last_message = format!(
                                "Hit {target_label}, 0 texels in radius (increase 3D Radius)"
                            );
                        }
                    }
                    Some(Err(err)) => {
                        self.cdmw_pbr_paint.stroke_in_flight = true;
                        self.cdmw_pbr_paint.last_message = format!("3D Paint error: {err}");
                    }
                    None => {}
                }
                self.sync_pbr_paint_to_renderer();
                true
            }
            ViewportPointerEvent::PrimaryMoved(point) => {
                if !self.cdmw_pbr_paint.stroke_in_flight {
                    return false;
                }
                let rel = [point.x - rectangle.left(), point.y - rectangle.top()];
                let paint_cam = orbit_camera_to_paint_camera(&self.camera, rectangle);
                let events = self.egui_context.input(|input| input.events.clone());
                self.cdmw_pbr_paint.take_pen_pressure(&events, false);
                let brush = self.cdmw_pbr_paint.pressure_brush();
                let mut touched = false;
                if let Some(session) = &mut self.cdmw_pbr_paint.session {
                    match session.continue_live_stroke_3d(&paint_cam, &brush, rel) {
                        Ok(out) => {
                            self.cdmw_pbr_paint.stroke_stamps_total += out.stamps_applied;
                            self.cdmw_pbr_paint.stroke_texels_total += out.texels_touched;
                            touched = out.texels_touched > 0;
                        }
                        Err(err) => {
                            self.cdmw_pbr_paint.last_message = format!("3D Paint error: {err}");
                        }
                    }
                }
                if touched
                    && self
                        .cdmw_pbr_paint
                        .last_live_sync
                        .is_none_or(|t| t.elapsed() >= LIVE_SYNC_INTERVAL)
                {
                    self.sync_pbr_paint_to_renderer();
                }
                true
            }
            ViewportPointerEvent::PrimaryReleased(point) => {
                if !self.cdmw_pbr_paint.stroke_in_flight {
                    return false;
                }
                let rel = [point.x - rectangle.left(), point.y - rectangle.top()];
                let paint_cam = orbit_camera_to_paint_camera(&self.camera, rectangle);
                let brush = self.cdmw_pbr_paint.pressure_brush();
                if let Some(session) = &mut self.cdmw_pbr_paint.session
                    && let Ok(out) = session.continue_live_stroke_3d(&paint_cam, &brush, rel)
                {
                    self.cdmw_pbr_paint.stroke_stamps_total += out.stamps_applied;
                    self.cdmw_pbr_paint.stroke_texels_total += out.texels_touched;
                }
                self.finish_pbr_paint_stroke();
                true
            }
        }
    }

    /// Stamp the loaded PNG decal or stencil where the cursor ray meets the part.
    fn stamp_pbr_decal(&mut self, paint_cam: &PaintCamera, rel: [f32; 2]) {
        let Some(decal) = self.cdmw_pbr_paint.decal_image.clone() else {
            self.cdmw_pbr_paint.last_message = "Load a PNG decal or stencil first.".to_owned();
            self.status = self.cdmw_pbr_paint.last_message.clone();
            return;
        };
        self.ensure_active_paint_layer();
        let brush = self.cdmw_pbr_paint.current_brush();
        let placement = self.cdmw_pbr_paint.decal_placement;
        let target_label = self.part_short_label(self.cdmw_pbr_paint.target_material);
        let result = self
            .cdmw_pbr_paint
            .session
            .as_mut()
            .map(|session| session.stamp_decal_3d(paint_cam, &brush, &decal, &placement, rel));
        let texels = match result {
            Some(Ok(out)) => {
                self.cdmw_pbr_paint.last_message = if out.texels_touched > 0 {
                    format!(
                        "Stamped {} on {target_label} ({} texels)",
                        self.cdmw_pbr_paint.decal_name, out.texels_touched
                    )
                } else if out.stamps_applied > 0 {
                    format!("Hit {target_label}, but the decal covered no visible texels")
                } else {
                    format!("No hit on {target_label} under cursor")
                };
                out.texels_touched
            }
            Some(Err(err)) => {
                self.cdmw_pbr_paint.last_message = format!("Decal error: {err}");
                0
            }
            None => 0,
        };
        self.status = self.cdmw_pbr_paint.last_message.clone();
        self.sync_pbr_paint_to_renderer();
        if texels > 0 && self.cdmw_mode() && self.cdmw_pbr_paint.sync_strokes_to_undo {
            self.apply_pbr_paint_to_mesh(false, true);
        }
    }

    fn load_pbr_decal_png(&mut self) {
        let Some(path) = rfd::FileDialog::new()
            .add_filter(crate::localization::tr("PNG image"), &["png"])
            .pick_file()
        else {
            return;
        };
        let name = path
            .file_name()
            .map_or_else(String::new, |n| n.to_string_lossy().into_owned());
        let loaded = std::fs::read(&path)
            .map_err(|err| err.to_string())
            .and_then(|bytes| decode_png_rgba8(&bytes))
            .and_then(|(w, h, rgba)| DecalImage::new(w, h, rgba).map_err(|err| err.to_string()));
        match loaded {
            Ok(image) => {
                self.cdmw_pbr_paint.last_message =
                    format!("Loaded decal {name} ({}x{})", image.width(), image.height());
                self.cdmw_pbr_paint.decal_image = Some(image);
                self.cdmw_pbr_paint.decal_name = name;
                self.cdmw_pbr_paint.tool = PbrBrushTool::Decal;
            }
            Err(err) => {
                self.cdmw_pbr_paint.last_message = format!("Could not load {name}: {err}");
            }
        }
        self.status = self.cdmw_pbr_paint.last_message.clone();
    }

    fn finish_pbr_paint_stroke(&mut self) {
        self.cdmw_pbr_paint.stroke_in_flight = false;
        let committed = self
            .cdmw_pbr_paint
            .session
            .as_mut()
            .is_some_and(PaintSession::end_live_stroke);
        let target_mat = self.cdmw_pbr_paint.target_material;
        let target_label = self.part_short_label(target_mat);
        let texels = self.cdmw_pbr_paint.stroke_texels_total;
        let stamps = self.cdmw_pbr_paint.stroke_stamps_total;
        if texels > 0 {
            self.cdmw_pbr_paint.last_missed_material = None;
            self.cdmw_pbr_paint.last_message =
                format!("Painted {texels} texel(s) on {target_label}");
        } else if stamps > 0 {
            self.cdmw_pbr_paint.last_message = format!(
                "Hit {target_label}, 0 UV texels touched (try larger 3D Radius or disable Occlusion Cull)"
            );
        }
        self.status = self.cdmw_pbr_paint.last_message.clone();
        self.sync_pbr_paint_to_renderer();
        if committed && texels > 0 && self.cdmw_mode() && self.cdmw_pbr_paint.sync_strokes_to_undo {
            self.apply_pbr_paint_to_mesh(false, true);
        }
    }

    pub(super) fn draw_pbr_paint_viewport_overlay(&self, ui: &egui::Ui, rectangle: egui::Rect) {
        if !self.cdmw_pbr_paint.is_painting_active()
            || self.cdmw_browsing()
            || self.cdmw_morph_comparison_active()
        {
            return;
        }
        let painter = ui.painter().with_clip_rect(rectangle);
        // Under the view's own first line: the view buttons take the right corner.
        let corner = rectangle.left_top() + egui::vec2(12.0, 36.0);
        painter.text(
            corner,
            egui::Align2::LEFT_TOP,
            crate::localization::tr("3D Paint Active · LMB Paint · Alt Eyedropper · RMB Orbit"),
            egui::TextStyle::Monospace.resolve(ui.style()),
            Color32::from_rgb(255, 210, 120),
        );
        if !self.cdmw_pbr_paint.last_message.is_empty() {
            painter.text(
                corner + egui::vec2(0.0, 18.0),
                egui::Align2::LEFT_TOP,
                crate::localization::tr(&self.cdmw_pbr_paint.last_message),
                egui::TextStyle::Monospace.resolve(ui.style()),
                Color32::from_gray(225),
            );
        }
        if !ui.ctx().any_popup_open()
            && let Some(pos) = ui.ctx().pointer_hover_pos()
            && rectangle.contains(pos)
        {
            let px_radius = (self.cdmw_pbr_paint.world_radius
                / self.camera.world_units_per_pixel(rectangle).max(1e-6))
            .clamp(6.0, 180.0);
            if self.cdmw_pbr_paint.tool == PbrBrushTool::Decal {
                let units_per_px = self.camera.world_units_per_pixel(rectangle).max(1e-6);
                let placement = &self.cdmw_pbr_paint.decal_placement;
                let half_w = (placement.world_size * 0.5 / units_per_px).clamp(3.0, 2_000.0);
                let ratio = match (&self.cdmw_pbr_paint.decal_image, placement.aspect_lock) {
                    (Some(image), true) => image.aspect(),
                    _ => 1.0,
                };
                let corners =
                    decal_footprint_corners(pos, half_w, half_w * ratio, placement.rotation);
                painter.add(egui::Shape::closed_line(
                    corners.to_vec(),
                    egui::Stroke::new(1.5, Color32::from_rgba_unmultiplied(130, 220, 255, 220)),
                ));
            } else {
                painter.circle_stroke(
                    pos,
                    px_radius,
                    egui::Stroke::new(1.5, Color32::from_rgba_unmultiplied(255, 220, 130, 210)),
                );
            }
        }
    }

    pub(super) fn draw_pbr_2d_uv_window(&mut self, ctx: &egui::Context) {
        if !self.cdmw_pbr_paint.show_2d_uv_window || self.cdmw_pbr_paint.session.is_none() {
            return;
        }
        let mut open = self.cdmw_pbr_paint.show_2d_uv_window;
        let mut stroke_finished = false;
        let mut needs_sync = false;

        if let Some(session) = &self.cdmw_pbr_paint.session {
            let rev = session.revision();
            let view = self.cdmw_pbr_paint.view_channel;
            let wf = self.cdmw_pbr_paint.show_uv_wireframe;
            let show_overlap = self.cdmw_pbr_paint.show_uv_overlap;
            if self.cdmw_pbr_paint.uv_preview_texture.is_none()
                || self.cdmw_pbr_paint.uv_preview_revision != rev
                || self.cdmw_pbr_paint.uv_preview_channel != view
                || self.cdmw_pbr_paint.uv_preview_wireframe != wf
                || self.cdmw_pbr_paint.uv_preview_overlap != show_overlap
            {
                let w = session.stack().width as usize;
                let h = session.stack().height as usize;
                let comp = session.cached_composite();
                let mut rgba = match view {
                    PbrViewChannel::PbrResult | PbrViewChannel::BaseColor => comp
                        .get(&ChannelId::BaseColor)
                        .map_or_else(|| vec![128; w * h * 4], |i| i.to_rgba8()),
                    PbrViewChannel::Roughness => comp
                        .get(&ChannelId::Roughness)
                        .map_or_else(|| vec![128; w * h * 4], |i| i.to_rgba8()),
                    PbrViewChannel::Metalness => comp
                        .get(&ChannelId::Metalness)
                        .map_or_else(|| vec![0; w * h * 4], |i| i.to_rgba8()),
                    PbrViewChannel::BakedAo => session
                        .baked()
                        .map_or_else(|| vec![255; w * h * 4], |b| mask16_to_rgba8(&b.ao)),
                    PbrViewChannel::BakedCurvature => session
                        .baked()
                        .map_or_else(|| vec![128; w * h * 4], |b| mask16_to_rgba8(&b.curvature)),
                    PbrViewChannel::WorldNormal => session
                        .baked()
                        .map_or_else(|| vec![128; w * h * 4], |b| b.world_normal.to_rgba8()),
                    PbrViewChannel::Position => session
                        .baked()
                        .map_or_else(|| vec![0; w * h * 4], |b| b.position.to_rgba8()),
                    PbrViewChannel::UvOverlap => session.uv_gbuffer().overlap_highlight_rgba8(),
                };
                if show_overlap {
                    tint_uv_overlap_rgba8(&mut rgba, session.uv_gbuffer());
                }
                if wf && self.cdmw_pbr_paint.uv_wireframe_rgba.len() == rgba.len() {
                    for (dst, wf_px) in rgba
                        .chunks_exact_mut(4)
                        .zip(self.cdmw_pbr_paint.uv_wireframe_rgba.chunks_exact(4))
                    {
                        if wf_px[3] > 0 {
                            let a = f32::from(wf_px[3]) / 255.0;
                            for c in 0..3 {
                                dst[c] = (f32::from(dst[c]) * (1.0 - a) + f32::from(wf_px[c]) * a)
                                    .round() as u8;
                            }
                        }
                    }
                }
                let color_image = egui::ColorImage::from_rgba_unmultiplied([w, h], &rgba);
                let handle = ctx.load_texture(
                    "pbr_2d_uv_canvas",
                    color_image,
                    egui::TextureOptions::LINEAR,
                );
                self.cdmw_pbr_paint.uv_preview_texture = Some(handle);
                self.cdmw_pbr_paint.uv_preview_revision = rev;
                self.cdmw_pbr_paint.uv_preview_channel = view;
                self.cdmw_pbr_paint.uv_preview_wireframe = wf;
                self.cdmw_pbr_paint.uv_preview_overlap = show_overlap;
            }
        }

        egui::Window::new(crate::localization::tr("2D UV Paint Canvas"))
            .order(egui::Order::Foreground)
            .open(&mut open)
            .default_size([360.0, 390.0])
            .resizable(true)
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.show_uv_wireframe,
                        crate::localization::tr("UV Wireframe"),
                    );
                    crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.show_uv_overlap,
                        crate::localization::tr("UV Overlap"),
                    )
                    .on_hover_text(crate::localization::tr(
                        "Tint texels that overlapping UVs share: orange where triangles stack, magenta where a mirrored island shares them.",
                    ));
                    ui.label(crate::localization::tr("Drag on canvas to paint UVs"));
                });
                if let Some(tex) = &self.cdmw_pbr_paint.uv_preview_texture {
                    let side = ui
                        .available_width()
                        .min(ui.available_height())
                        .clamp(180.0, 512.0);
                    let (rect, response) = ui
                        .allocate_exact_size(egui::vec2(side, side), egui::Sense::click_and_drag());
                    ui.painter().image(
                        tex.id(),
                        rect,
                        egui::Rect::from_min_max(egui::pos2(0.0, 0.0), egui::pos2(1.0, 1.0)),
                        Color32::WHITE,
                    );
                    let v_flip = self
                        .cdmw_pbr_paint
                        .session
                        .as_ref()
                        .is_some_and(|s| s.uv_gbuffer().v_flip);
                    if response.drag_started()
                        && let Some(pos) = response.interact_pointer_pos()
                    {
                        self.ensure_active_paint_layer();
                        let u = ((pos.x - rect.left()) / rect.width()).clamp(0.0, 1.0);
                        let raw_v = ((pos.y - rect.top()) / rect.height()).clamp(0.0, 1.0);
                        let v = if v_flip { 1.0 - raw_v } else { raw_v };
                        let events = ui.input(|input| input.events.clone());
                        self.cdmw_pbr_paint.take_pen_pressure(&events, true);
                        let brush = self.cdmw_pbr_paint.pressure_brush();
                        if let Some(session) = &mut self.cdmw_pbr_paint.session {
                            session.begin_live_stroke();
                            let _ = session.continue_live_stroke_2d(&brush, [u, v]);
                            self.cdmw_pbr_paint.uv_drag_active = true;
                            needs_sync = true;
                        }
                    } else if response.dragged()
                        && self.cdmw_pbr_paint.uv_drag_active
                        && let Some(pos) = response.interact_pointer_pos()
                    {
                        let u = ((pos.x - rect.left()) / rect.width()).clamp(0.0, 1.0);
                        let raw_v = ((pos.y - rect.top()) / rect.height()).clamp(0.0, 1.0);
                        let v = if v_flip { 1.0 - raw_v } else { raw_v };
                        let events = ui.input(|input| input.events.clone());
                        self.cdmw_pbr_paint.take_pen_pressure(&events, false);
                        let brush = self.cdmw_pbr_paint.pressure_brush();
                        if let Some(session) = &mut self.cdmw_pbr_paint.session
                            && let Ok(out) = session.continue_live_stroke_2d(&brush, [u, v])
                            && out.texels_touched > 0
                            && self
                                .cdmw_pbr_paint
                                .last_live_sync
                                .is_none_or(|t| t.elapsed() >= LIVE_SYNC_INTERVAL)
                        {
                            needs_sync = true;
                        }
                    }
                    if response.drag_stopped() && self.cdmw_pbr_paint.uv_drag_active {
                        self.cdmw_pbr_paint.uv_drag_active = false;
                        stroke_finished = true;
                    }
                }
            });

        self.cdmw_pbr_paint.show_2d_uv_window = open;
        if stroke_finished {
            let committed = self
                .cdmw_pbr_paint
                .session
                .as_mut()
                .is_some_and(PaintSession::end_live_stroke);
            self.sync_pbr_paint_to_renderer();
            if committed && self.cdmw_mode() && self.cdmw_pbr_paint.sync_strokes_to_undo {
                self.apply_pbr_paint_to_mesh(false, true);
            }
        } else if needs_sync {
            self.sync_pbr_paint_to_renderer();
        }
    }

    pub(super) fn draw_cdmw_pbr_paint_section(&mut self, ui: &mut egui::Ui) {
        let has_mesh = self.mesh.is_some();
        let slots = collect_material_slots_with_counts(
            self.mesh.as_ref().map(|m| m.draw_snapshot()).as_ref(),
        );
        if has_mesh
            && !self.cdmw_pbr_paint.material_auto_picked
            && self.cdmw_pbr_paint.session.is_none()
        {
            if let Some(&(best_slot, _)) = slots.iter().max_by_key(|&&(_, count)| count) {
                self.cdmw_pbr_paint.target_material = best_slot;
            }
            self.cdmw_pbr_paint.material_auto_picked = true;
        }
        if !slots
            .iter()
            .any(|&(s, _)| s == self.cdmw_pbr_paint.target_material)
        {
            if self.cdmw_pbr_paint.session.is_some() {
                self.end_pbr_paint_session();
            }
            self.cdmw_pbr_paint.target_material = slots[0].0;
        }
        let selected_count = slots
            .iter()
            .find(|&&(s, _)| s == self.cdmw_pbr_paint.target_material)
            .map_or(0, |&(_, c)| c);

        ui.horizontal(|ui| {
            ui.label(crate::localization::tr("Resolution"));
            let can_resize = self.cdmw_pbr_paint.session.is_none();
            for res in [512_u32, 1024, 2048] {
                ui.add_enabled_ui(can_resize, |ui| {
                    ui.selectable_value(&mut self.cdmw_pbr_paint.resolution, res, format!("{res}"))
                })
                .inner
                .on_disabled_hover_text(crate::localization::tr(
                    "Choose the resolution before starting a new paint stack.",
                ));
            }
        });

        let prev_material = self.cdmw_pbr_paint.target_material;
        let selected_slot = self.cdmw_pbr_paint.target_material;
        let (selected_short, selected_tip) = self.part_display_info(selected_slot, selected_count);
        let part_entries: Vec<(u32, String, String)> = slots
            .iter()
            .map(|&(slot, count)| {
                let (label, tip) = self.part_display_info(slot, count);
                (slot, label, tip)
            })
            .collect();
        let has_pointer = ui.ctx().input(|input| input.pointer.hover_pos().is_some());
        let mut hovered_part: Option<u32> = None;
        let mut chosen_material = self.cdmw_pbr_paint.target_material;

        ui.horizontal(|ui| {
            ui.label(crate::localization::tr("Part"));
            let combo_w = (ui.available_width() - 4.0).clamp(110.0, 230.0);
            let combo_resp = ui
                .scope(|ui| {
                    ui.style_mut().wrap_mode = Some(egui::TextWrapMode::Truncate);
                    crate::look::DropDown::new("pbr_target_material")
                        .width(combo_w)
                        .selected_text(&selected_short)
                        .show_ui(ui, |ui| {
                            ui.style_mut().wrap_mode = Some(egui::TextWrapMode::Truncate);
                            for (slot, label, tip) in &part_entries {
                                let row = ui
                                    .selectable_value(
                                        &mut chosen_material,
                                        *slot,
                                        self.cdmw_part_name_atoms(*slot, label),
                                    )
                                    .on_hover_text(tip);
                                if has_pointer && row.hovered() {
                                    hovered_part = Some(*slot);
                                }
                            }
                        })
                })
                .inner;
            if has_pointer && combo_resp.response.on_hover_text(&selected_tip).hovered() {
                hovered_part = Some(selected_slot);
            }
        });
        self.cdmw_pbr_paint.target_material = chosen_material;

        let lod = self.active_lod_index;
        let layer_set = self
            .cdmw_material_layers
            .iter()
            .find(|s| s.lod_index == lod && s.material_index == chosen_material);
        let prev_mode = self.cdmw_pbr_paint.paint_mode;
        let prev_detail = self.cdmw_pbr_paint.detail_mask_channel;
        let prev_dye = self.cdmw_pbr_paint.dye_mask_channel;

        ui.horizontal(|ui| {
            ui.label(crate::localization::tr("Mode"));
            let mode_w = (ui.available_width() - 4.0).clamp(120.0, 230.0);
            crate::look::DropDown::new("pbr_paint_mode")
                .width(mode_w)
                .selected_text(crate::localization::tr(
                    self.cdmw_pbr_paint.paint_mode.label(),
                ))
                .show_ui(ui, |ui| {
                    for mode in [
                        PbrPaintMode::FullPbr,
                        PbrPaintMode::LiveVer2DetailMask,
                        PbrPaintMode::LiveDyeLayerMask,
                        PbrPaintMode::LiveVer2Overlay,
                        PbrPaintMode::CutoutAlphaMask,
                        PbrPaintMode::EyeCoverMask,
                    ] {
                        let avail = has_mesh
                            && is_paint_mode_available(
                                mode,
                                &self.cdmw_texture_resources,
                                layer_set,
                                lod,
                                chosen_material,
                            );
                        ui.add_enabled_ui(avail, |ui| {
                            let resp = ui.selectable_value(
                                &mut self.cdmw_pbr_paint.paint_mode,
                                mode,
                                crate::localization::tr(mode.label()),
                            );
                            if !avail {
                                resp.on_disabled_hover_text(crate::localization::tr(
                                    "Not bound on this part",
                                ));
                            }
                        });
                    }
                });
        });

        if self.cdmw_pbr_paint.paint_mode == PbrPaintMode::LiveVer2DetailMask {
            ui.horizontal(|ui| {
                ui.label(crate::localization::tr("Detail"));
                for ch in [
                    DetailMaskChannel::ScratchesRed,
                    DetailMaskChannel::GrimeGreen,
                ] {
                    ui.selectable_value(
                        &mut self.cdmw_pbr_paint.detail_mask_channel,
                        ch,
                        crate::localization::tr(ch.label()),
                    );
                }
            });
        } else if self.cdmw_pbr_paint.paint_mode == PbrPaintMode::LiveDyeLayerMask {
            ui.horizontal(|ui| {
                ui.label(crate::localization::tr("Mask Ch"));
                for ch in [
                    DyeMaskChannel::Red,
                    DyeMaskChannel::Green,
                    DyeMaskChannel::Blue,
                    DyeMaskChannel::Alpha,
                ] {
                    ui.selectable_value(
                        &mut self.cdmw_pbr_paint.dye_mask_channel,
                        ch,
                        crate::localization::tr(ch.label()),
                    );
                }
            });
        }

        if (self.cdmw_pbr_paint.target_material != prev_material
            || self.cdmw_pbr_paint.paint_mode != prev_mode
            || self.cdmw_pbr_paint.detail_mask_channel != prev_detail
            || self.cdmw_pbr_paint.dye_mask_channel != prev_dye)
            && self.cdmw_pbr_paint.session.is_some()
        {
            self.start_pbr_paint_session();
        }

        if let Some(other) = self.cdmw_pbr_paint.last_missed_material {
            let other_label = self.part_short_label(other);
            let switch_resp = ui
                .scope(|ui| {
                    ui.style_mut().wrap_mode = Some(egui::TextWrapMode::Truncate);
                    ui.button(crate::localization::tr(format!("Switch to {other_label}")))
                })
                .inner;
            if has_pointer && switch_resp.hovered() {
                hovered_part = Some(other);
            }
            if switch_resp.clicked() {
                self.cdmw_pbr_paint.target_material = other;
                self.start_pbr_paint_session();
            }
        }
        if let Some(part) = hovered_part {
            self.cdmw_hovered_part = Some(PartHoverTarget {
                part,
                island_faces: None,
            });
        }

        let mut start_clicked = false;
        let mut end_clicked = false;
        let mut bake_clicked = false;

        ui.horizontal_wrapped(|ui| {
            let start_label = if self.cdmw_pbr_paint.session.is_some() {
                "Reset Paint"
            } else {
                "Start 3D Paint"
            };
            if ui
                .add_enabled(
                    has_mesh,
                    egui::Button::new(crate::localization::tr(start_label)),
                )
                .clicked()
            {
                start_clicked = true;
            }
            if let Some(session) = &self.cdmw_pbr_paint.session {
                let arm = ui.selectable_label(
                    self.cdmw_pbr_paint.active,
                    crate::localization::tr("Brush Active"),
                );
                if arm.clicked() {
                    self.cdmw_pbr_paint.active = !self.cdmw_pbr_paint.active;
                }
                if ui
                    .button(crate::localization::tr("End & Restore"))
                    .clicked()
                {
                    end_clicked = true;
                }
                crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.show_2d_uv_window,
                    crate::localization::tr("2D UV Canvas"),
                );
                let baking = self.cdmw_pbr_paint.bake_status == BakeStatus::Baking;
                if ui
                    .add_enabled(
                        !baking,
                        egui::Button::new(crate::localization::tr(if baking {
                            "Baking..."
                        } else {
                            "Bake Mesh Maps"
                        })),
                    )
                    .clicked()
                {
                    bake_clicked = true;
                }
                if baking {
                    ui.spinner();
                }
                let _ = session;
            }
        });

        if start_clicked {
            if self.cdmw_pbr_paint.session.is_some() {
                self.discard_kept_pbr_part();
            }
            self.start_pbr_paint_session();
        }
        if end_clicked {
            self.end_pbr_paint_session();
        }
        if bake_clicked {
            self.start_pbr_mesh_bake();
        }

        if self.cdmw_pbr_paint.session.is_none() {
            ui.small(crate::localization::tr(
                "Starts a non-destructive 16-bit PBR layer stack or live BlackSpace shader mask.",
            ));
            return;
        }
        self.draw_pbr_paint_actions(ui);
        if self.cdmw_pbr_paint.session.is_none() {
            return;
        }

        if let Some(warning) = self.cdmw_pbr_paint.overlap_warning.clone() {
            let colour = if warning.blocks_clean_paint {
                crate::cdmw_ui::cdmw_error_colour(ui)
            } else {
                crate::cdmw_ui::cdmw_warning_colour(ui)
            };
            ui.label(egui::RichText::new(crate::localization::tr(&warning.text)).color(colour))
                .on_hover_text(crate::localization::tr(
                    "Overlapping or mirrored UVs share texels: a stroke on one surface also lands on every surface that uses the same texels.",
                ));
            ui.horizontal_wrapped(|ui| {
                if self.cdmw_pbr_paint.paint_mode == PbrPaintMode::FullPbr
                    && ui
                        .button(crate::localization::tr("Show UV Overlap"))
                        .clicked()
                {
                    self.cdmw_pbr_paint.view_channel = PbrViewChannel::UvOverlap;
                    if let Some(session) = &mut self.cdmw_pbr_paint.session {
                        session.mark_all_dirty();
                    }
                    self.sync_pbr_paint_to_renderer();
                }
                if ui
                    .button(crate::localization::tr("Overlap in 2D Canvas"))
                    .clicked()
                {
                    self.cdmw_pbr_paint.show_2d_uv_window = true;
                    self.cdmw_pbr_paint.show_uv_overlap = true;
                }
            });
        }

        if self.cdmw_pbr_paint.paint_mode == PbrPaintMode::FullPbr {
            let prev_view = self.cdmw_pbr_paint.view_channel;
            ui.horizontal(|ui| {
                ui.label(crate::localization::tr("View"));
                crate::look::DropDown::new("pbr_view_channel")
                    .selected_text(crate::localization::tr(
                        self.cdmw_pbr_paint.view_channel.label(),
                    ))
                    .show_ui(ui, |ui| {
                        for mode in PbrViewChannel::ALL {
                            let enabled = !matches!(
                                mode,
                                PbrViewChannel::BakedAo
                                    | PbrViewChannel::BakedCurvature
                                    | PbrViewChannel::WorldNormal
                                    | PbrViewChannel::Position
                            ) || self
                                .cdmw_pbr_paint
                                .session
                                .as_ref()
                                .is_some_and(|s| s.baked().is_some());
                            ui.add_enabled_ui(enabled, |ui| {
                                ui.selectable_value(
                                    &mut self.cdmw_pbr_paint.view_channel,
                                    mode,
                                    crate::localization::tr(mode.label()),
                                );
                            });
                        }
                    });
            });
            if prev_view != self.cdmw_pbr_paint.view_channel {
                if let Some(session) = &mut self.cdmw_pbr_paint.session {
                    session.mark_all_dirty();
                }
                self.sync_pbr_paint_to_renderer();
            }
        }

        ui.separator();
        ui.label(egui::RichText::new(crate::localization::tr("Brush")).strong());
        ui.horizontal_wrapped(|ui| {
            for tool in [
                PbrBrushTool::Paint,
                PbrBrushTool::Erase,
                PbrBrushTool::LayerMask,
                PbrBrushTool::Eyedropper,
                PbrBrushTool::Decal,
            ] {
                ui.selectable_value(
                    &mut self.cdmw_pbr_paint.tool,
                    tool,
                    crate::localization::tr(tool.label()),
                );
            }
            crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.symmetry_x,
                crate::localization::tr("X Sym"),
            );
        });

        if self.cdmw_pbr_paint.tool == PbrBrushTool::LayerMask {
            ui.horizontal(|ui| {
                ui.label(crate::localization::tr("Mask"));
                ui.selectable_value(
                    &mut self.cdmw_pbr_paint.layer_mask_reveal,
                    true,
                    crate::localization::tr("Reveal (1)"),
                );
                ui.selectable_value(
                    &mut self.cdmw_pbr_paint.layer_mask_reveal,
                    false,
                    crate::localization::tr("Hide (0)"),
                );
            });
        } else if self.cdmw_pbr_paint.paint_mode.is_scalar_mask() {
            ui.horizontal(|ui| {
                ui.add(
                    egui::Slider::new(&mut self.cdmw_pbr_paint.mask_value, 0.0..=1.0)
                        .text(crate::localization::tr("Mask Value")),
                );
                if ui
                    .small_button(crate::localization::tr("0 (Hide)"))
                    .clicked()
                {
                    self.cdmw_pbr_paint.mask_value = 0.0;
                }
                if ui
                    .small_button(crate::localization::tr("1 (Reveal)"))
                    .clicked()
                {
                    self.cdmw_pbr_paint.mask_value = 1.0;
                }
            });
        } else if self.cdmw_pbr_paint.paint_mode == PbrPaintMode::LiveVer2Overlay {
            ui.horizontal(|ui| {
                ui.label(crate::localization::tr("Color"));
                ui.color_edit_button_srgb(&mut self.cdmw_pbr_paint.brush_color);
            });
        } else {
            ui.horizontal(|ui| {
                crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.paint_base_color,
                    crate::localization::tr("Color"),
                );
                ui.color_edit_button_srgb(&mut self.cdmw_pbr_paint.brush_color);
            });
            ui.horizontal(|ui| {
                crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.paint_roughness,
                    crate::localization::tr("Rough"),
                );
                ui.add(egui::Slider::new(
                    &mut self.cdmw_pbr_paint.brush_roughness,
                    0.0..=1.0,
                ));
            });
            ui.horizontal(|ui| {
                crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.paint_metalness,
                    crate::localization::tr("Metal"),
                );
                ui.add(egui::Slider::new(
                    &mut self.cdmw_pbr_paint.brush_metalness,
                    0.0..=1.0,
                ));
            });
            ui.horizontal(|ui| {
                crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.paint_normal,
                    crate::localization::tr("Normal"),
                );
                ui.add(
                    egui::DragValue::new(&mut self.cdmw_pbr_paint.brush_normal_dir[0])
                        .range(-0.95..=0.95)
                        .speed(0.02)
                        .prefix("X "),
                );
                ui.add(
                    egui::DragValue::new(&mut self.cdmw_pbr_paint.brush_normal_dir[1])
                        .range(-0.95..=0.95)
                        .speed(0.02)
                        .prefix("Y "),
                );
            });
            ui.horizontal(|ui| {
                crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.paint_height,
                    crate::localization::tr("Height"),
                )
                .on_hover_text(crate::localization::tr(
                    "Paint bumps: 1 raises, 0 sinks, 0.5 is flat.",
                ));
                ui.add(egui::Slider::new(
                    &mut self.cdmw_pbr_paint.brush_height,
                    0.0..=1.0,
                ));
            });
            let mut height_settled = false;
            ui.horizontal(|ui| {
                let toggle = crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.height_to_normal,
                        crate::localization::tr("Height to Normal"),
                    )
                    .on_hover_text(crate::localization::tr(
                        "Turn painted height into normal detail (DirectX, green down) over the part's normal map. Unpainted texels keep the original normals.",
                    ));
                let strength = ui.add(
                    egui::Slider::new(&mut self.cdmw_pbr_paint.height_strength, 0.5..=32.0)
                        .logarithmic(true)
                        .text(crate::localization::tr("Bump")),
                );
                height_settled = toggle.changed()
                    || strength.drag_stopped()
                    || (strength.changed() && !strength.dragged());
            });
            if height_settled {
                self.apply_pbr_height_to_normal();
            }
            ui.horizontal(|ui| {
                crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.paint_emissive,
                    crate::localization::tr("Emissive"),
                );
                ui.color_edit_button_srgb(&mut self.cdmw_pbr_paint.brush_emissive);
            });
            ui.horizontal(|ui| {
                crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.paint_opacity,
                    crate::localization::tr("Opacity"),
                );
                ui.add(egui::Slider::new(
                    &mut self.cdmw_pbr_paint.brush_opacity,
                    0.0..=1.0,
                ));
            });
        }

        let min_r = (self.cdmw_pbr_paint.mesh_diag * 0.002).max(1e-4);
        let max_r = (self.cdmw_pbr_paint.mesh_diag * 0.25).max(0.1);
        ui.add(
            egui::Slider::new(&mut self.cdmw_pbr_paint.world_radius, min_r..=max_r)
                .logarithmic(true)
                .text(crate::localization::tr("3D Radius")),
        );
        ui.add(
            egui::Slider::new(&mut self.cdmw_pbr_paint.uv_radius_px, 1.0..=128.0)
                .text(crate::localization::tr("2D Px")),
        );
        ui.add(
            egui::Slider::new(&mut self.cdmw_pbr_paint.hardness, 0.0..=1.0)
                .text(crate::localization::tr("Hardness")),
        );
        ui.add(
            egui::Slider::new(&mut self.cdmw_pbr_paint.opacity, 0.0..=1.0)
                .text(crate::localization::tr("Opacity")),
        );
        ui.add(
            egui::Slider::new(&mut self.cdmw_pbr_paint.flow, 0.05..=1.0)
                .text(crate::localization::tr("Flow")),
        );
        ui.horizontal_wrapped(|ui| {
            ui.label(crate::localization::tr("Pen pressure"))
                .on_hover_text(crate::localization::tr(
                    "A tablet pen's pressure shapes each stamp. A mouse always paints at full pressure.",
                ));
            crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.pressure_curve.opacity,
                crate::localization::tr("Opacity"),
            );
            crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.pressure_curve.size,
                crate::localization::tr("Size"),
            );
            if self.cdmw_pbr_paint.stroke_in_flight && self.cdmw_pbr_paint.pen_seen {
                ui.small(format!("{:.0}%", self.cdmw_pbr_paint.pen_pressure * 100.0));
            }
        });
        if self.cdmw_pbr_paint.tool == PbrBrushTool::Decal {
            ui.separator();
            ui.label(egui::RichText::new(crate::localization::tr("Decal / Stencil")).strong());
            let mut load_clicked = false;
            ui.horizontal_wrapped(|ui| {
                load_clicked = ui.button(crate::localization::tr("Load PNG...")).clicked();
                if self.cdmw_pbr_paint.decal_image.is_some() {
                    ui.small(&self.cdmw_pbr_paint.decal_name);
                } else {
                    ui.small(crate::localization::tr("No image loaded"));
                }
            });
            if load_clicked {
                self.load_pbr_decal_png();
            }
            let placement = &mut self.cdmw_pbr_paint.decal_placement;
            ui.horizontal(|ui| {
                ui.selectable_value(&mut placement.mode, DecalMode::Decal, crate::localization::tr("Decal"))
                    .on_hover_text(crate::localization::tr(
                        "Paint the image's colours into Base Color; the other brush channels follow its alpha.",
                    ));
                ui.selectable_value(&mut placement.mode, DecalMode::Stencil, crate::localization::tr("Stencil"))
                    .on_hover_text(crate::localization::tr(
                        "Use the image (brightness times alpha) as a mask for the brush channels.",
                    ));
            });
            let min_size = (self.cdmw_pbr_paint.mesh_diag * 0.005).max(1e-4);
            let max_size = (self.cdmw_pbr_paint.mesh_diag * 0.6).max(0.2);
            placement.world_size = placement.world_size.clamp(min_size, max_size);
            ui.add(
                egui::Slider::new(&mut placement.world_size, min_size..=max_size)
                    .logarithmic(true)
                    .text(crate::localization::tr("Decal Size")),
            );
            let mut degrees = placement.rotation.to_degrees();
            if ui
                .add(
                    egui::Slider::new(&mut degrees, -180.0..=180.0)
                        .text(crate::localization::tr("Rotation")),
                )
                .changed()
            {
                placement.rotation = degrees.to_radians();
            }
            ui.add(
                egui::Slider::new(&mut placement.opacity, 0.0..=1.0)
                    .text(crate::localization::tr("Decal Opacity")),
            );
            crate::look::checkbox(ui, &mut placement.aspect_lock,
                crate::localization::tr("Keep aspect ratio"),
            );
            ui.small(crate::localization::tr(
                "Click the part to stamp. The decal faces the view and lands only on front faces the camera sees.",
            ));
        }
        ui.horizontal(|ui| {
            crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.backface_cull,
                crate::localization::tr("Backface Cull"),
            );
            crate::look::checkbox(ui, &mut self.cdmw_pbr_paint.occlusion_cull,
                crate::localization::tr("Occlusion Cull"),
            );
        });

        ui.separator();
        ui.label(egui::RichText::new(crate::localization::tr("Layers & Smart Masks")).strong());
        let mut add_paint = false;
        let mut add_fill_uv = false;
        let mut add_fill_triplanar = false;
        let mut add_smart_mask: Option<&'static str> = None;
        let is_baked = self
            .cdmw_pbr_paint
            .session
            .as_ref()
            .is_some_and(|s| s.baked().is_some());

        ui.horizontal_wrapped(|ui| {
            if ui
                .small_button(crate::localization::tr("+ Paint"))
                .clicked()
            {
                add_paint = true;
            }
            if self.cdmw_pbr_paint.paint_mode == PbrPaintMode::FullPbr {
                if ui
                    .small_button(crate::localization::tr("+ Fill (UV)"))
                    .clicked()
                {
                    add_fill_uv = true;
                }
                if ui
                    .add_enabled(
                        is_baked,
                        egui::Button::new(crate::localization::tr("+ Triplanar Noise")).small(),
                    )
                    .on_disabled_hover_text(crate::localization::tr("Bake Mesh Maps first"))
                    .clicked()
                {
                    add_fill_triplanar = true;
                }
            }
        });
        if self.cdmw_pbr_paint.paint_mode == PbrPaintMode::FullPbr {
            ui.horizontal_wrapped(|ui| {
                if ui
                    .add_enabled(
                        is_baked,
                        egui::Button::new(crate::localization::tr("+ Edge Wear")).small(),
                    )
                    .on_disabled_hover_text(crate::localization::tr("Bake Mesh Maps first"))
                    .clicked()
                {
                    add_smart_mask = Some("edge_wear");
                }
                if ui
                    .add_enabled(
                        is_baked,
                        egui::Button::new(crate::localization::tr("+ Cavity Grime")).small(),
                    )
                    .on_disabled_hover_text(crate::localization::tr("Bake Mesh Maps first"))
                    .clicked()
                {
                    add_smart_mask = Some("cavity_grime");
                }
                if ui
                    .add_enabled(
                        is_baked,
                        egui::Button::new(crate::localization::tr("+ Top Dust")).small(),
                    )
                    .on_disabled_hover_text(crate::localization::tr("Bake Mesh Maps first"))
                    .clicked()
                {
                    add_smart_mask = Some("top_dust");
                }
            });
        }

        let mut layer_changed = false;
        if add_paint {
            let id = self.cdmw_pbr_paint.next_layer_id("paint");
            let name =
                crate::localization::tr(format!("Paint {}", self.cdmw_pbr_paint.layer_counter));
            if let Some(session) = &mut self.cdmw_pbr_paint.session
                && session
                    .add_paint_layer(id.clone(), name, BTreeMap::new(), 1.0)
                    .is_ok()
            {
                self.cdmw_pbr_paint.active_layer_id = id;
                layer_changed = true;
            }
        }
        if add_fill_uv || add_fill_triplanar || add_smart_mask.is_some() {
            let id = self.cdmw_pbr_paint.next_layer_id("fill");
            let (name, values, proj, noise, mask) = match add_smart_mask {
                Some("edge_wear") => (
                    crate::localization::tr("Edge Wear"),
                    BTreeMap::from([
                        (ChannelId::BaseColor, [0.85, 0.84, 0.80, 1.0]),
                        (ChannelId::Roughness, [0.22, 0.22, 0.22, 1.0]),
                        (ChannelId::Metalness, [1.0, 1.0, 1.0, 1.0]),
                    ]),
                    ProjectionMode::Uv,
                    None,
                    Some(MaskGenerator::CurvatureEdgeWear {
                        intensity: 1.5,
                        contrast: 2.0,
                        invert: false,
                    }),
                ),
                Some("cavity_grime") => (
                    crate::localization::tr("Cavity Grime"),
                    BTreeMap::from([
                        (ChannelId::BaseColor, [0.10, 0.08, 0.06, 1.0]),
                        (ChannelId::Roughness, [0.92, 0.92, 0.92, 1.0]),
                    ]),
                    ProjectionMode::Uv,
                    None,
                    Some(MaskGenerator::AmbientOcclusionCavity {
                        intensity: 1.4,
                        threshold: 0.78,
                        invert: false,
                    }),
                ),
                Some("top_dust") => (
                    crate::localization::tr("Top Dust"),
                    BTreeMap::from([
                        (ChannelId::BaseColor, [0.78, 0.78, 0.80, 1.0]),
                        (ChannelId::Roughness, [0.85, 0.85, 0.85, 1.0]),
                    ]),
                    ProjectionMode::Uv,
                    None,
                    Some(MaskGenerator::WorldNormalDirection {
                        axis: [0.0, 1.0, 0.0],
                        sharpness: 3.5,
                        bias: 0.0,
                    }),
                ),
                _ if add_fill_triplanar => (
                    crate::localization::tr(format!(
                        "Triplanar {}",
                        self.cdmw_pbr_paint.layer_counter
                    )),
                    BTreeMap::from([(
                        ChannelId::BaseColor,
                        [
                            f32::from(self.cdmw_pbr_paint.brush_color[0]) / 255.0,
                            f32::from(self.cdmw_pbr_paint.brush_color[1]) / 255.0,
                            f32::from(self.cdmw_pbr_paint.brush_color[2]) / 255.0,
                            1.0,
                        ],
                    )]),
                    ProjectionMode::Triplanar {
                        scale: 1.0,
                        sharpness: 4.0,
                    },
                    Some(NoiseParams {
                        scale: 3.0,
                        octaves: 3,
                        amplitude: 0.4,
                        seed: self.cdmw_pbr_paint.layer_counter as u32,
                    }),
                    None,
                ),
                _ => {
                    let r = self.cdmw_pbr_paint.brush_roughness.clamp(0.0, 1.0);
                    let m = self.cdmw_pbr_paint.brush_metalness.clamp(0.0, 1.0);
                    (
                        crate::localization::tr(format!(
                            "Fill {}",
                            self.cdmw_pbr_paint.layer_counter
                        )),
                        BTreeMap::from([
                            (
                                ChannelId::BaseColor,
                                [
                                    f32::from(self.cdmw_pbr_paint.brush_color[0]) / 255.0,
                                    f32::from(self.cdmw_pbr_paint.brush_color[1]) / 255.0,
                                    f32::from(self.cdmw_pbr_paint.brush_color[2]) / 255.0,
                                    1.0,
                                ],
                            ),
                            (ChannelId::Roughness, [r, r, r, 1.0]),
                            (ChannelId::Metalness, [m, m, m, 1.0]),
                        ]),
                        ProjectionMode::Uv,
                        None,
                        None,
                    )
                }
            };
            if let Some(session) = &mut self.cdmw_pbr_paint.session
                && session
                    .add_fill_layer(
                        id.clone(),
                        name,
                        values,
                        proj,
                        noise,
                        BTreeMap::new(),
                        1.0,
                        mask,
                    )
                    .is_ok()
            {
                if self.cdmw_pbr_paint.tool == PbrBrushTool::LayerMask {
                    self.cdmw_pbr_paint.active_layer_id = id;
                }
                layer_changed = true;
            }
        }

        // Layer stack list (top-most first).
        let mut toggle_vis: Option<(String, bool)> = None;
        let mut remove_id: Option<String> = None;
        let mut set_op: Option<(String, f32)> = None;
        let mut set_blend: Option<(String, BlendMode)> = None;
        let mut next_opacity_drag: Option<(String, f32)> = None;
        let mut finish_opacity_drag = false;

        if let Some(session) = &self.cdmw_pbr_paint.session {
            for layer in session.stack().layers.iter().rev() {
                let is_active = self.cdmw_pbr_paint.active_layer_id == layer.id;
                let mut vis = layer.visible;
                let mut opacity = self
                    .cdmw_pbr_paint
                    .opacity_drag_layer
                    .as_ref()
                    .filter(|(id, _)| id == &layer.id)
                    .map_or(layer.opacity, |(_, val)| *val);
                let current_blend = layer
                    .channel_blends
                    .get(&ChannelId::BaseColor)
                    .copied()
                    .unwrap_or(BlendMode::Normal);
                let mut next_blend = current_blend;

                ui.horizontal(|ui| {
                    if crate::look::checkbox(ui, &mut vis, "").changed() {
                        toggle_vis = Some((layer.id.clone(), vis));
                    }
                    if ui.selectable_label(is_active, &layer.name).clicked() {
                        self.cdmw_pbr_paint.active_layer_id = layer.id.clone();
                    }
                    if ui.small_button(crate::localization::tr("×")).clicked() {
                        remove_id = Some(layer.id.clone());
                    }
                });
                ui.horizontal(|ui| {
                    let op_resp = ui.add(
                        egui::Slider::new(&mut opacity, 0.0..=1.0)
                            .text(crate::localization::tr("Opacity")),
                    );
                    if op_resp.dragged() {
                        next_opacity_drag = Some((layer.id.clone(), opacity));
                    } else if op_resp.drag_stopped() || (op_resp.changed() && !op_resp.dragged()) {
                        set_op = Some((layer.id.clone(), opacity));
                        finish_opacity_drag = true;
                    } else if let Some((_, draft)) = self
                        .cdmw_pbr_paint
                        .opacity_drag_layer
                        .as_ref()
                        .filter(|(id, _)| id == &layer.id)
                    {
                        set_op = Some((layer.id.clone(), *draft));
                        finish_opacity_drag = true;
                    }
                    crate::look::DropDown::new(("pbr_blend", &layer.id))
                        .width(96.0)
                        .selected_text(format!("{next_blend:?}"))
                        .show_ui(ui, |ui| {
                            for mode in [
                                BlendMode::Normal,
                                BlendMode::Multiply,
                                BlendMode::Screen,
                                BlendMode::Overlay,
                                BlendMode::Darken,
                                BlendMode::Lighten,
                                BlendMode::SoftLight,
                                BlendMode::HardLight,
                                BlendMode::LinearDodge,
                                BlendMode::Difference,
                            ] {
                                ui.selectable_value(&mut next_blend, mode, format!("{mode:?}"));
                            }
                        });
                    if next_blend != current_blend {
                        set_blend = Some((layer.id.clone(), next_blend));
                    }
                });
            }
        }
        if let Some(drag) = next_opacity_drag {
            self.cdmw_pbr_paint.opacity_drag_layer = Some(drag);
        } else if finish_opacity_drag {
            self.cdmw_pbr_paint.opacity_drag_layer = None;
        }

        if let Some((id, vis)) = toggle_vis
            && let Some(session) = &mut self.cdmw_pbr_paint.session
        {
            layer_changed |= session.set_layer_visibility(&id, vis).is_ok();
        }
        if let Some((id, op)) = set_op
            && let Some(session) = &mut self.cdmw_pbr_paint.session
        {
            layer_changed |= session.set_layer_opacity(&id, op).is_ok();
        }
        if let Some((id, mode)) = set_blend
            && let Some(session) = &mut self.cdmw_pbr_paint.session
        {
            layer_changed |= session
                .set_layer_blend(&id, ChannelId::BaseColor, mode)
                .is_ok();
        }
        if let Some(id) = remove_id
            && let Some(session) = &mut self.cdmw_pbr_paint.session
            && session.remove_layer(&id).is_ok()
        {
            if self.cdmw_pbr_paint.active_layer_id == id
                && let Some(fallback) = session
                    .stack()
                    .layers
                    .iter()
                    .rev()
                    .find(|l| matches!(l.kind, LayerKind::Paint { .. }))
            {
                self.cdmw_pbr_paint.active_layer_id = fallback.id.clone();
            }
            layer_changed = true;
        }
        if layer_changed {
            self.sync_pbr_paint_to_renderer();
        }
    }

    /// Undo, and what puts the painting on the model: in reach without scrolling past
    /// the brush and the layers.
    fn draw_pbr_paint_actions(&mut self, ui: &mut egui::Ui) {
        let mut undo_clicked = false;
        let mut redo_clicked = false;
        let mut apply_clicked = false;
        let mut build_mod_clicked = false;
        let mut export_clicked = false;

        let (can_undo, can_redo) = self
            .cdmw_pbr_paint
            .session
            .as_ref()
            .map_or((false, false), |s| {
                (s.history().can_undo(), s.history().can_redo())
            });
        if self.cdmw_mode() {
            ui.horizontal_wrapped(|ui| {
                let apply = crate::localization::tr("Apply to Mesh");
                if ui
                    .add(crate::cdmw_ui::cdmw_primary_button(ui, apply, true))
                    .clicked()
                {
                    apply_clicked = true;
                }
                if ui
                    .button(crate::localization::tr("Apply & Build DMM Mod..."))
                    .clicked()
                {
                    build_mod_clicked = true;
                }
            });
        }
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(
                    can_undo && !self.cdmw_pbr_paint.gesture_active(),
                    egui::Button::new(crate::localization::tr("Undo Paint")),
                )
                .clicked()
            {
                undo_clicked = true;
            }
            if ui
                .add_enabled(
                    can_redo && !self.cdmw_pbr_paint.gesture_active(),
                    egui::Button::new(crate::localization::tr("Redo Paint")),
                )
                .clicked()
            {
                redo_clicked = true;
            }
            if ui
                .button(crate::localization::tr("Export PNG + DDS..."))
                .clicked()
            {
                export_clicked = true;
            }
        });
        if self.cdmw_mode() {
            let sync_allowed = !(self.cdmw_pbr_paint.paint_mode == PbrPaintMode::FullPbr
                && self.cdmw_pbr_paint.session_has_layer_set);
            ui.add_enabled(
                sync_allowed,
                crate::look::tick(
                    &mut self.cdmw_pbr_paint.sync_strokes_to_undo,
                    crate::localization::tr("Sync strokes to Undo"),
                ),
            )
            .on_disabled_hover_text(crate::localization::tr(
                "Layered Full PBR uses Apply to Mesh to bake into a mod",
            ));
        }

        if undo_clicked
            && let Some(session) = &mut self.cdmw_pbr_paint.session
            && session.undo().is_ok()
        {
            self.sync_pbr_paint_to_renderer();
            if self.cdmw_mode() && self.cdmw_pbr_paint.sync_strokes_to_undo {
                self.apply_pbr_paint_to_mesh(false, true);
            }
        }
        if redo_clicked
            && let Some(session) = &mut self.cdmw_pbr_paint.session
            && session.redo().is_ok()
        {
            self.sync_pbr_paint_to_renderer();
            if self.cdmw_mode() && self.cdmw_pbr_paint.sync_strokes_to_undo {
                self.apply_pbr_paint_to_mesh(false, true);
            }
        }
        if apply_clicked {
            self.apply_pbr_paint_to_mesh(false, false);
        }
        if build_mod_clicked {
            self.apply_pbr_paint_to_mesh(true, false);
        }
        if export_clicked && let Some(folder) = rfd::FileDialog::new().pick_folder() {
            self.export_pbr_paint_maps(&folder);
        }
        if !self.cdmw_pbr_paint.last_message.is_empty() {
            ui.small(&self.cdmw_pbr_paint.last_message);
        }
    }

    fn export_pbr_paint_maps(&mut self, folder: &Path) {
        let Some(session) = &self.cdmw_pbr_paint.session else {
            return;
        };
        let packed = match session.export_packed_maps(8) {
            Ok(p) => p,
            Err(err) => {
                self.cdmw_pbr_paint.last_message = format!("Export failed: {err}");
                return;
            }
        };
        let mut written = 0_usize;
        let mut save_role =
            |stem: &str, role: TextureRole, rgba: Option<&Vec<u8>>| -> Result<(), String> {
                let Some(pixels) = rgba else {
                    return Ok(());
                };
                write_rgba8_png(
                    &folder.join(format!("{stem}.png")),
                    packed.width,
                    packed.height,
                    pixels,
                )?;
                let dds = encode_rgba8_dds(packed.width, packed.height, pixels, role)
                    .map_err(|err| err.to_string())?;
                std::fs::write(folder.join(format!("{stem}.dds")), dds)
                    .map_err(|e| e.to_string())?;
                written += 1;
                Ok(())
            };

        let emissive = packed
            .emissive_rgba8
            .as_ref()
            .filter(|px| has_non_black_emissive(px));
        let result = save_role(
            "albedo",
            TextureRole::BaseColor,
            packed.albedo_rgba8.as_ref(),
        )
        .and_then(|()| {
            save_role(
                "material",
                TextureRole::Material,
                packed.material_rgba8.as_ref(),
            )
        })
        .and_then(|()| save_role("normal", TextureRole::Normal, packed.normal_rgba8.as_ref()))
        .and_then(|()| save_role("emissive", TextureRole::Emissive, emissive))
        .and_then(|()| {
            if let Some(baked) = session.baked() {
                write_rgba8_png(
                    &folder.join("baked_ao.png"),
                    baked.width,
                    baked.height,
                    &mask16_to_rgba8(&baked.ao),
                )?;
                write_rgba8_png(
                    &folder.join("baked_curvature.png"),
                    baked.width,
                    baked.height,
                    &mask16_to_rgba8(&baked.curvature),
                )?;
            }
            Ok(())
        });

        self.cdmw_pbr_paint.last_message = match result {
            Ok(()) => format!(
                "Exported {written} dilated map pair(s) to {}",
                folder.display()
            ),
            Err(err) => format!("Export error: {err}"),
        };
        self.status = self.cdmw_pbr_paint.last_message.clone();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn orbit_camera_to_paint_camera_casts_matching_center_ray() {
        let mut cam = OrbitCamera::default();
        let rect = egui::Rect::from_min_size(egui::pos2(100.0, 50.0), egui::vec2(400.0, 300.0));
        let center = Vec2::new(rect.center().x, rect.center().y);
        let (o_orbit, d_orbit, _) = cam.screen_ray(center, rect).expect("orbit ray");
        let paint_cam = orbit_camera_to_paint_camera(&cam, rect);
        let (o_paint, d_paint) = paint_cam.screen_to_ray(200.0, 150.0);
        assert!((o_paint - cam.eye()).length() < 1e-4);
        assert!(d_orbit.dot(d_paint) > 0.9999);
        let _ = o_orbit;
        cam.orbit(Vec2::new(20.0, 10.0));
        let (_, d_orbit_2, _) = cam.screen_ray(center, rect).expect("orbit ray 2");
        let paint_cam_2 = orbit_camera_to_paint_camera(&cam, rect);
        let (_, d_paint_2) = paint_cam_2.screen_to_ray(200.0, 150.0);
        assert!(d_orbit_2.dot(d_paint_2) > 0.9999);
    }

    #[test]
    fn resize_and_wireframe_rasterize_produce_valid_rgba8() {
        let src = [10_u8, 20, 30, 255].repeat(4 * 4);
        let dst = resize_rgba8_bilinear(&src, 4, 4, 8, 8);
        assert_eq!(dst.len(), 8 * 8 * 4);
        assert_eq!(&dst[0..4], &[10, 20, 30, 255]);

        let snap = DrawSnapshot {
            mesh_identity: 1,
            draw_revision: 1,
            topology_generation: 1,
            positions: vec![[-1.0, -1.0, 0.0], [1.0, -1.0, 0.0], [1.0, 1.0, 0.0]],
            normals: vec![[0.0, 0.0, 1.0]; 3],
            uvs: vec![[0.2, 0.2], [0.8, 0.2], [0.8, 0.8]],
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            indices: vec![0, 1, 2],
            triangle_materials: vec![0],
            selected_vertices: Vec::new(),
            fingerprint: "wf".to_owned(),
        };
        let wf = rasterize_uv_wireframe_rgba8(&snap, 32, 32, false);
        assert_eq!(wf.len(), 32 * 32 * 4);
        assert!(wf.chunks_exact(4).any(|px| px[3] > 0));
    }

    #[test]
    fn pbr_paint_view_live_stroke_undo_and_export_roundtrip()
    -> Result<(), Box<dyn std::error::Error>> {
        let snap = DrawSnapshot {
            mesh_identity: 2,
            draw_revision: 1,
            topology_generation: 1,
            positions: vec![
                [-1.0, -1.0, 0.0],
                [1.0, -1.0, 0.0],
                [1.0, 1.0, 0.0],
                [-1.0, 1.0, 0.0],
            ],
            normals: vec![[0.0, 0.0, 1.0]; 4],
            uvs: vec![[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            indices: vec![0, 1, 2, 0, 2, 3],
            triangle_materials: vec![0, 0],
            selected_vertices: Vec::new(),
            fingerprint: "pbr-view-test".to_owned(),
        };
        let mat = [222_u8, 128, 10, 177].repeat(64 * 64);
        let alb = [50_u8, 50, 50, 255].repeat(64 * 64);
        let stack =
            TextureSetStack::from_crimson_desert_maps(64, 64, Some(&alb), None, Some(&mat))?;
        let mut session = PaintSession::new(snap, stack, false)?;
        session.add_paint_layer(
            "paint_1".to_owned(),
            "Paint 1".to_owned(),
            BTreeMap::new(),
            1.0,
        )?;

        let view = PbrPaintView::default();
        let brush = view.current_brush();
        let cam = PaintCamera {
            eye: [0.0, 0.0, 3.0],
            target: [0.0, 0.0, 0.0],
            up: [0.0, 1.0, 0.0],
            fov_y_radians: 45.0_f32.to_radians(),
            near: 0.1,
            far: 50.0,
            viewport_width: 200,
            viewport_height: 200,
        };

        let fp_before = session.cached_composite()[&ChannelId::BaseColor].sha256();
        session.begin_live_stroke();
        let out = session.continue_live_stroke_3d(&cam, &brush, [100.0, 100.0])?;
        assert!(out.texels_touched > 0);
        assert!(session.end_live_stroke());
        let fp_after = session.cached_composite()[&ChannelId::BaseColor].sha256();
        assert_ne!(fp_before, fp_after);

        session.undo()?;
        assert_eq!(
            session.cached_composite()[&ChannelId::BaseColor].sha256(),
            fp_before
        );
        session.redo()?;
        assert_eq!(
            session.cached_composite()[&ChannelId::BaseColor].sha256(),
            fp_after
        );

        let packed = session.export_packed_maps(2)?;
        let mat_out = packed.material_rgba8.expect("material out");
        assert_eq!(mat_out[0], 222);
        assert_eq!(mat_out[3], 177);
        Ok(())
    }

    #[test]
    fn slot_counts_hit_detection_and_wrapped_wireframe_work() {
        let snap = DrawSnapshot {
            mesh_identity: 3,
            draw_revision: 1,
            topology_generation: 1,
            positions: vec![
                [-10.0, -10.0, 0.0],
                [10.0, -10.0, 0.0],
                [10.0, 10.0, 0.0],
                [-10.0, 10.0, 0.0],
                [30.0, -10.0, 0.0],
                [50.0, -10.0, 0.0],
                [50.0, 10.0, 0.0],
            ],
            normals: vec![[0.0, 0.0, 1.0]; 7],
            uvs: vec![
                [1.2, -0.8],
                [1.8, -0.8],
                [1.8, -0.2],
                [1.2, -0.2],
                [0.1, 0.1],
                [0.9, 0.1],
                [0.5, 0.9],
            ],
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            indices: vec![0, 1, 2, 0, 2, 3, 4, 5, 6],
            triangle_materials: vec![0, 0, 2],
            selected_vertices: Vec::new(),
            fingerprint: "multi-slot".to_owned(),
        };
        let slots = collect_material_slots_with_counts(Some(&snap));
        assert_eq!(slots, vec![(0, 2), (2, 1)]);
        assert_eq!(
            find_hit_material_on_snapshot(&snap, Vec3::new(0.0, 0.0, 10.0), Vec3::NEG_Z, 0.1, 50.0),
            Some(0)
        );
        assert_eq!(
            find_hit_material_on_snapshot(
                &snap,
                Vec3::new(40.0, 0.0, 10.0),
                Vec3::NEG_Z,
                0.1,
                50.0
            ),
            Some(2)
        );
        let wf = rasterize_uv_wireframe_rgba8(&snap, 32, 32, false);
        assert!(wf.chunks_exact(4).any(|px| px[3] > 0));
    }

    #[test]
    fn cutout_alpha_mask_preserves_rgb_and_updates_alpha() {
        let orig = [120_u8, 45, 200, 255].repeat(4);
        let scalar = [
            12_u8, 12, 12, 255, 240, 240, 240, 255, 0, 0, 0, 255, 128, 128, 128, 255,
        ];
        let packed = pack_single_channel_into_rgba8(&orig, 3, &scalar).expect("pack alpha");
        for (i, expected_a) in [12_u8, 240, 0, 128].into_iter().enumerate() {
            assert_eq!(&packed[i * 4..i * 4 + 3], &[120, 45, 200]);
            assert_eq!(packed[i * 4 + 3], expected_a);
        }
    }

    #[test]
    fn eyecover_mask_preserves_material_gba_and_updates_red() {
        let orig = [255_u8, 140, 20, 190].repeat(4);
        let scalar = [
            0_u8, 0, 0, 255, 64, 64, 64, 255, 192, 192, 192, 255, 255, 255, 255, 255,
        ];
        let packed = pack_single_channel_into_rgba8(&orig, 0, &scalar).expect("pack red");
        for (i, expected_r) in [0_u8, 64, 192, 255].into_iter().enumerate() {
            assert_eq!(packed[i * 4], expected_r);
            assert_eq!(&packed[i * 4 + 1..i * 4 + 4], &[140, 20, 190]);
        }
    }

    #[test]
    fn live_ver2_detail_mask_updates_only_selected_channel() {
        let orig = [30_u8, 90, 150, 210].repeat(4);
        let scratches = [220_u8, 220, 220, 255].repeat(4);
        let with_scratches = pack_single_channel_into_rgba8(
            &orig,
            DetailMaskChannel::ScratchesRed.index(),
            &scratches,
        )
        .expect("scratches");
        assert_eq!(&with_scratches[0..4], &[220, 90, 150, 210]);

        let grime = [15_u8, 15, 15, 255].repeat(4);
        let with_grime = pack_single_channel_into_rgba8(
            &with_scratches,
            DetailMaskChannel::GrimeGreen.index(),
            &grime,
        )
        .expect("grime");
        assert_eq!(&with_grime[0..4], &[220, 15, 150, 210]);
    }

    #[test]
    fn pbr_paint_apply_payload_formats_direct_and_baked_modes()
    -> Result<(), Box<dyn std::error::Error>> {
        let temp = tempfile::tempdir()?;
        let base_px = [200_u8, 100, 50, 255].repeat(4 * 4);
        let mat_px = [255_u8, 128, 0, 255].repeat(4 * 4);

        let direct = build_direct_textures_apply_payload(
            temp.path(),
            1,
            2,
            "Part_Jacket",
            "Mat_Jacket",
            "3D Paint: Detail Mask",
            4,
            4,
            false,
            true,
            &[PbrPaintDirectFileSpec {
                role: "layer_mask",
                source_sha256: "ABCD1234",
                pixels: &base_px,
            }],
        )?;
        assert_eq!(direct["apply_mode"], "direct_textures");
        assert_eq!(direct["auto_sync"], true);
        assert_eq!(direct["textures"][0]["source_sha256"], "abcd1234");
        let direct_rel = direct["textures"][0]["file"].as_str().expect("file rel");
        assert!(temp.path().join(direct_rel).is_file());

        let cutout_base = [200_u8, 100, 50, 0].repeat(4 * 4);
        let emissive_px = [10_u8, 250, 40, 255].repeat(4 * 4);
        let baked = build_baked_pbr_apply_payload(
            temp.path(),
            2,
            &BakedPbrApplyInputs {
                part_index: 1,
                part_name: "Part_Cloak",
                material_name: "Mat_Cloak",
                width: 4,
                height: 4,
                normal_y_inverted: true,
                open_build_mod: true,
                auto_sync: false,
                albedo_rgba8: &cutout_base,
                material_rgba8: &mat_px,
                normal_rgba8: None,
                emissive_rgba8: Some(&emissive_px),
            },
        )?;
        assert_eq!(baked["apply_mode"], "baked_plain_pbr");
        assert_eq!(baked["has_cutout_alpha"], true);
        assert_eq!(baked["normal_y_inverted"], true);
        assert_eq!(baked["open_build_mod"], true);
        assert!(
            temp.path()
                .join(baked["files"]["base_color"].as_str().unwrap())
                .is_file()
        );
        assert!(
            temp.path()
                .join(baked["files"]["material"].as_str().unwrap())
                .is_file()
        );
        assert!(
            temp.path()
                .join(baked["files"]["emissive"].as_str().unwrap())
                .is_file()
        );
        Ok(())
    }

    fn mirrored_quads_snapshot() -> DrawSnapshot {
        let lo = 2.5 / 16.0;
        let hi = 13.5 / 16.0;
        let quad = [[lo, lo], [hi, lo], [hi, hi], [lo, hi]];
        DrawSnapshot {
            mesh_identity: 11,
            draw_revision: 1,
            topology_generation: 1,
            positions: vec![
                [0.0, 0.0, 0.0],
                [1.0, 0.0, 0.0],
                [1.0, 1.0, 0.0],
                [0.0, 1.0, 0.0],
                [3.0, 0.0, 0.0],
                [4.0, 0.0, 0.0],
                [4.0, 1.0, 0.0],
                [3.0, 1.0, 0.0],
            ],
            normals: vec![[0.0, 0.0, 1.0]; 8],
            uvs: quad.iter().chain(quad.iter()).copied().collect(),
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            // The second quad is wound the other way in UV space: a mirrored island.
            indices: vec![0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6],
            triangle_materials: vec![0; 4],
            selected_vertices: Vec::new(),
            fingerprint: "mirrored-quads".to_owned(),
        }
    }

    fn kept_layers_quad() -> DrawSnapshot {
        DrawSnapshot {
            mesh_identity: 3,
            draw_revision: 1,
            topology_generation: 1,
            positions: vec![
                [-1.0, -1.0, 0.0],
                [1.0, -1.0, 0.0],
                [1.0, 1.0, 0.0],
                [-1.0, 1.0, 0.0],
            ],
            normals: vec![[0.0, 0.0, 1.0]; 4],
            uvs: vec![[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            indices: vec![0, 1, 2, 0, 2, 3],
            triangle_materials: vec![0, 0],
            selected_vertices: Vec::new(),
            fingerprint: "kept-layers".to_owned(),
        }
    }

    fn kept_layers_session(albedo: [u8; 4]) -> PaintSession {
        let mat = [222_u8, 128, 10, 177].repeat(128 * 128);
        let alb = albedo.repeat(128 * 128);
        let stack =
            TextureSetStack::from_crimson_desert_maps(128, 128, Some(&alb), None, Some(&mat))
                .expect("stack");
        PaintSession::new(kept_layers_quad(), stack, false).expect("session")
    }

    fn kept_identity(session: &PaintSession) -> crate::cdmw_pbr_paint_persist::PartIdentity {
        crate::cdmw_pbr_paint_persist::PartIdentity {
            lod: 0,
            part_index: 0,
            part_name: "Quad".into(),
            material_name: "quad_mat".into(),
            paint_mode: pbr_mode_slug(PbrPaintMode::FullPbr).into(),
            mask_channel: None,
            resolution: 128,
            v_flip: false,
            uv_layout_sha256: crate::cdmw_pbr_paint_persist::uv_layout_sha256(
                session.snapshot(),
                128,
                false,
            ),
            base_sha256: crate::cdmw_pbr_paint_persist::base_channel_hashes(session.stack()),
            sources: BTreeMap::new(),
        }
    }

    #[test]
    fn kept_layers_save_in_the_session_folder_and_come_back_in_a_new_session() {
        use crate::cdmw_pbr_paint_persist::{
            PbrPaintPersist, decode_part_edit, part_key, read_part_edit, restore_refusal,
        };

        let dir = tempfile::tempdir().expect("dir");
        let root = dir.path().to_path_buf();
        let mut first = kept_layers_session([50, 50, 50, 255]);
        first
            .add_paint_layer("paint_1".into(), "Paint 1".into(), BTreeMap::new(), 1.0)
            .expect("layer");
        let identity = kept_identity(&first);
        let view = PbrPaintView::default();
        let brush = view.current_brush();
        let cam = PaintCamera {
            eye: [0.0, 0.0, 3.0],
            target: [0.0, 0.0, 0.0],
            up: [0.0, 1.0, 0.0],
            fov_y_radians: 45.0_f32.to_radians(),
            near: 0.1,
            far: 50.0,
            viewport_width: 200,
            viewport_height: 200,
        };
        first.begin_live_stroke();
        assert!(
            first
                .continue_live_stroke_3d(&cam, &brush, [100.0, 100.0])
                .expect("stroke")
                .texels_touched
                > 0
        );
        assert!(first.end_live_stroke());
        let painted = first.cached_composite()[&ChannelId::BaseColor].sha256();

        let key = part_key(0, 0, pbr_mode_slug(PbrPaintMode::FullPbr), None);
        let mut persist = PbrPaintPersist {
            key: Some(key.clone()),
            identity: Some(identity.clone()),
            ..PbrPaintPersist::default()
        };
        assert!(persist.start_save(
            root.clone(),
            first.stack().clone(),
            first.revision(),
            "paint_1".into(),
            1
        ));
        let (report, _memo) = persist
            .save_rx
            .take()
            .expect("save running")
            .recv_timeout(Duration::from_secs(20))
            .expect("save finished");
        let report = report.expect("saved");
        assert_eq!(report.file, format!("pbr_paint_edit/edit-{key}.json"));
        assert!(
            report.tile_count > 0 && report.tile_count < 16,
            "only painted tiles are kept"
        );
        // The editor's own guard accepts what it wrote there, and only that.
        assert!(
            crate::cdmw_session::validate_pbr_paint_directory(
                "pbr_paint_edit",
                &root.join("pbr_paint_edit")
            )
            .expect("valid")
        );
        std::fs::write(root.join("pbr_paint_edit").join("notes.txt"), b"x").expect("write");
        assert!(
            crate::cdmw_session::validate_pbr_paint_directory(
                "pbr_paint_edit",
                &root.join("pbr_paint_edit")
            )
            .is_err()
        );
        std::fs::remove_file(root.join("pbr_paint_edit").join("notes.txt")).expect("remove");

        // Reopened: the same base comes back from the game files, the layers from the folder.
        let mut second = kept_layers_session([50, 50, 50, 255]);
        let kept = read_part_edit(&root, &key).expect("read").expect("kept");
        assert_eq!(
            restore_refusal(&kept.identity, &kept_identity(&second)),
            None
        );
        let (layers, h2n) = decode_part_edit(&root, &kept, 128, 128).expect("decode");
        second.restore_layers(layers, h2n).expect("restore");
        assert_eq!(
            second.cached_composite()[&ChannelId::BaseColor].sha256(),
            painted
        );
        assert!(
            !second.history().can_undo(),
            "the kept layers start the history"
        );

        // Full PBR starts from the game's textures: a replaced one takes the layers back
        // over it (with a warning). The paint itself is never in that base.
        let changed = kept_layers_session([90, 10, 10, 255]);
        assert_eq!(
            restore_refusal(&kept.identity, &kept_identity(&changed)),
            None
        );
        let (layers, h2n) = decode_part_edit(&root, &kept, 128, 128).expect("decode");
        let mut over_new = changed;
        over_new.restore_layers(layers, h2n).expect("restore");
        assert_ne!(
            over_new.cached_composite()[&ChannelId::BaseColor].sha256(),
            painted
        );

        // A mask mode paints over a texture its own Apply edits: a changed base may
        // already hold the paint, so the layers are refused rather than painted twice.
        let mut mask_kept = kept.identity.clone();
        mask_kept.paint_mode = pbr_mode_slug(PbrPaintMode::LiveVer2DetailMask).into();
        let mut mask_now = kept_identity(&kept_layers_session([90, 10, 10, 255]));
        mask_now.paint_mode = mask_kept.paint_mode.clone();
        let refusal = restore_refusal(&mask_kept, &mask_now).expect("refused");
        assert_eq!(
            refusal,
            crate::cdmw_pbr_paint_persist::RestoreRefusal::BaseChanged
        );
        assert!(restore_refusal_message(refusal, "Quad").contains("texture under them changed"));
    }

    #[test]
    fn baked_maps_come_back_from_the_local_cache_for_the_same_mesh_only() {
        use crate::cdmw_pbr_paint_persist::{
            baked_cache_name, read_baked_cache, write_baked_cache,
        };

        let dir = tempfile::tempdir().expect("dir");
        let mut session = kept_layers_session([50, 50, 50, 255]);
        let config = pbr_bake_config(&session);
        let (_gb, _bvh, maps) = bake_mesh_maps(session.snapshot(), &config).expect("bake");
        let name = baked_cache_name("l0-p0-full-pbr", session.snapshot(), &config);
        let bytes = cdmw_texel::encode_baked_maps_cache(&maps, &name);
        write_baked_cache(dir.path(), &name, &bytes).expect("cache");
        let read = read_baked_cache(dir.path(), &name).expect("cached");
        let cached = cdmw_texel::decode_baked_maps_cache(&read, &name).expect("decode");
        assert_eq!(cached.ao.to_u8_scalar(), maps.ao.to_u8_scalar());
        assert_eq!(cached.world_normal.sha256(), maps.world_normal.sha256());
        session.install_cached_baked_maps(cached).expect("install");
        assert!(session.baked().is_some());
        // Another mesh names another cache file.
        let mut moved = kept_layers_quad();
        moved.positions[2] = [1.0, 2.0, 0.5];
        assert_ne!(baked_cache_name("l0-p0-full-pbr", &moved, &config), name);
    }

    #[test]
    fn overlap_warning_names_shared_texels_before_painting() {
        let bvh = MeshBvh::build(&mirrored_quads_snapshot()).expect("bvh");
        let gbuffer = UvGBuffer::build(&bvh, 16, 16, false).expect("gbuffer");
        let warning =
            pbr_overlap_warning(&gbuffer.overlap, PbrPaintMode::FullPbr).expect("overlap warning");
        assert!(warning.blocks_clean_paint);
        assert!(
            warning.text.starts_with("Warning: 100.0%"),
            "{}",
            warning.text
        );
        assert!(
            warning.text.contains("121 by a mirrored island"),
            "{}",
            warning.text
        );
        for mode in [PbrPaintMode::CutoutAlphaMask, PbrPaintMode::EyeCoverMask] {
            assert!(
                pbr_overlap_warning(&gbuffer.overlap, mode).is_some_and(|w| w.blocks_clean_paint)
            );
        }
        let mild = pbr_overlap_warning(&gbuffer.overlap, PbrPaintMode::LiveVer2Overlay)
            .expect("informational warning");
        assert!(!mild.blocks_clean_paint);
        assert!(!mild.text.starts_with("Warning"));
        assert_eq!(
            pbr_overlap_warning(&cdmw_bake::UvOverlapStats::default(), PbrPaintMode::FullPbr),
            None
        );
        let few = cdmw_bake::UvOverlapStats {
            claimed_texels: 100_000,
            overlap_texels: 20,
            ..Default::default()
        };
        let few = pbr_overlap_warning(&few, PbrPaintMode::FullPbr).expect("a line about it");
        assert!(!few.blocks_clean_paint && few.text.starts_with("Less than 0.1%"), "{few:?}");
    }

    #[test]
    fn overlap_tint_and_view_channel_mark_only_shared_texels() {
        let bvh = MeshBvh::build(&mirrored_quads_snapshot()).expect("bvh");
        let gbuffer = UvGBuffer::build(&bvh, 16, 16, false).expect("gbuffer");
        let mut rgba = vec![100_u8; 16 * 16 * 4];
        tint_uv_overlap_rgba8(&mut rgba, &gbuffer);
        let mask = gbuffer.overlap_mask();
        for (idx, px) in rgba.chunks_exact(4).enumerate() {
            assert_eq!(px[..3] != [100, 100, 100], mask[idx], "texel {idx}");
            assert_eq!(px[3], 100);
        }
        // A buffer of the wrong size is left alone.
        let mut wrong = vec![7_u8; 8];
        tint_uv_overlap_rgba8(&mut wrong, &gbuffer);
        assert_eq!(wrong, vec![7_u8; 8]);
        assert!(PbrViewChannel::ALL.contains(&PbrViewChannel::UvOverlap));
        assert_eq!(PbrViewChannel::UvOverlap.label(), "UV Overlap");
    }

    fn touch(phase: egui::TouchPhase, force: Option<f32>) -> egui::Event {
        egui::Event::Touch {
            device_id: egui::TouchDeviceId(1),
            id: egui::TouchId(7),
            phase,
            pos: egui::pos2(10.0, 10.0),
            force,
        }
    }

    #[test]
    fn pen_pressure_comes_from_touch_force_and_a_mouse_paints_at_full_pressure() {
        let mut view = PbrPaintView::default();
        let base = view.current_brush();
        // A mouse stroke: no touch samples at all.
        view.take_pen_pressure(&[egui::Event::PointerMoved(egui::pos2(1.0, 1.0))], true);
        assert_eq!(view.pen_pressure, MOUSE_PRESSURE);
        assert!(!view.pen_seen);
        assert_eq!(view.pressure_brush(), base);
        // A pen stroke: the latest in-contact sample wins.
        view.take_pen_pressure(
            &[
                touch(egui::TouchPhase::Start, Some(0.9)),
                touch(egui::TouchPhase::Move, Some(0.3)),
            ],
            true,
        );
        assert!((view.pen_pressure - 0.3).abs() < 1e-6);
        assert!(view.pen_seen);
        assert!((view.pressure_brush().opacity - base.opacity * 0.3).abs() < 1e-6);
        // A frame without samples keeps the stroke's pressure; lifting the pen is no sample.
        view.take_pen_pressure(&[touch(egui::TouchPhase::End, Some(0.0))], false);
        assert!((view.pen_pressure - 0.3).abs() < 1e-6);
        // A touch without pressure paints at full pressure.
        view.take_pen_pressure(&[touch(egui::TouchPhase::Move, None)], false);
        assert_eq!(view.pen_pressure, MOUSE_PRESSURE);
        // A new stroke starts from the mouse value again.
        view.take_pen_pressure(&[], true);
        assert_eq!(view.pen_pressure, MOUSE_PRESSURE);
        assert_eq!(latest_pen_force(&[]), None);
    }

    fn png_bytes(width: u32, height: u32, color: png::ColorType, data: &[u8]) -> Vec<u8> {
        let mut out = Vec::new();
        {
            let mut encoder = png::Encoder::new(&mut out, width, height);
            encoder.set_color(color);
            encoder.set_depth(png::BitDepth::Eight);
            encoder
                .write_header()
                .expect("png header")
                .write_image_data(data)
                .expect("png data");
        }
        out
    }

    #[test]
    fn decal_png_decodes_every_colour_type_to_straight_rgba() {
        let rgba = [10_u8, 20, 30, 40, 50, 60, 70, 80];
        assert_eq!(
            decode_png_rgba8(&png_bytes(2, 1, png::ColorType::Rgba, &rgba)).expect("rgba"),
            (2, 1, rgba.to_vec())
        );
        assert_eq!(
            decode_png_rgba8(&png_bytes(1, 1, png::ColorType::Rgb, &[1, 2, 3]))
                .expect("rgb")
                .2,
            vec![1, 2, 3, 255]
        );
        assert_eq!(
            decode_png_rgba8(&png_bytes(1, 1, png::ColorType::Grayscale, &[9]))
                .expect("grey")
                .2,
            vec![9, 9, 9, 255]
        );
        assert_eq!(
            decode_png_rgba8(&png_bytes(1, 1, png::ColorType::GrayscaleAlpha, &[9, 99]))
                .expect("grey alpha")
                .2,
            vec![9, 9, 9, 99]
        );
        assert!(decode_png_rgba8(b"not a png").is_err());
        assert_eq!(PbrBrushTool::Decal.label(), "Decal");
    }

    #[test]
    fn decal_footprint_preview_turns_counter_clockwise_on_screen() {
        let centre = egui::pos2(100.0, 100.0);
        let flat = decal_footprint_corners(centre, 20.0, 5.0, 0.0);
        assert_eq!(flat[1], egui::pos2(120.0, 95.0));
        let turned = decal_footprint_corners(centre, 20.0, 5.0, std::f32::consts::FRAC_PI_2);
        // A quarter turn counter-clockwise takes the right-hand edge to the top.
        let top_right = turned[1];
        assert!(
            (top_right.x - 95.0).abs() < 1e-3 && (top_right.y - 80.0).abs() < 1e-3,
            "{top_right:?}"
        );
    }

    /// Two quads facing the camera on the same UV square; the second is mirrored in u,
    /// so its UV triangles run the other way: a mirrored island.
    fn mirrored_island_front_facing() -> DrawSnapshot {
        let lo = 2.5 / 16.0;
        let hi = 13.5 / 16.0;
        let quad = [[lo, lo], [hi, lo], [hi, hi], [lo, hi]];
        let mirrored: Vec<[f32; 2]> = quad.iter().map(|uv| [lo + hi - uv[0], uv[1]]).collect();
        DrawSnapshot {
            mesh_identity: 12,
            draw_revision: 1,
            topology_generation: 1,
            positions: vec![
                [-2.2, -1.0, 0.0],
                [-0.2, -1.0, 0.0],
                [-0.2, 1.0, 0.0],
                [-2.2, 1.0, 0.0],
                [0.2, -1.0, 0.0],
                [2.2, -1.0, 0.0],
                [2.2, 1.0, 0.0],
                [0.2, 1.0, 0.0],
            ],
            normals: vec![[0.0, 0.0, 1.0]; 8],
            uvs: quad.iter().copied().chain(mirrored).collect(),
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            indices: vec![0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7],
            triangle_materials: vec![0; 4],
            selected_vertices: Vec::new(),
            fingerprint: "mirrored-island-front".to_owned(),
        }
    }

    /// Top-down 32-bit BGRA BMP as the headless capture writes it, back to RGBA rows.
    fn read_capture_bmp(path: &Path) -> (u32, u32, Vec<[u8; 4]>) {
        let bytes = std::fs::read(path).expect("capture bmp");
        assert_eq!(&bytes[..2], b"BM");
        let width = u32::from_le_bytes(bytes[18..22].try_into().expect("width"));
        let height = i32::from_le_bytes(bytes[22..26].try_into().expect("height")).unsigned_abs();
        let pixels = bytes[54..]
            .chunks_exact(4)
            .map(|px| [px[2], px[1], px[0], px[3]])
            .collect();
        (width, height, pixels)
    }

    #[test]
    #[ignore = "requires a local Direct3D 12 adapter"]
    fn offscreen_d3d12_render_shows_the_uv_overlap_view_on_the_mesh() {
        use cdmw_render_wgpu::{
            HeadlessMaterialCaptureOptions, HeadlessMaterialCaptureOutput, HeadlessMaterialFactors,
            HeadlessMaterialTexture, run_headless_material_capture,
        };
        use cdmw_texture::{TextureRole, encode_rgba8_dds};

        let snapshot = mirrored_island_front_facing();
        let bvh = MeshBvh::build(&snapshot).expect("bvh");
        let gbuffer = UvGBuffer::build(&bvh, 16, 16, false).expect("gbuffer");
        assert_eq!(
            gbuffer.overlap.mirrored_texels,
            gbuffer.overlap.overlap_texels
        );
        assert!(gbuffer.overlap.overlap_texels > 0);
        // What the UV Overlap view channel uploads as the part's base colour.
        let picture = gbuffer.overlap_highlight_rgba8();
        let dds = encode_rgba8_dds(16, 16, &picture, TextureRole::BaseColor).expect("dds");
        let ownership = vec![vec![0_u32]];
        let textures = [HeadlessMaterialTexture {
            bytes: &dds,
            role: TextureRole::BaseColor,
            material_indices_by_lod: &ownership,
        }];
        let factors: [HeadlessMaterialFactors<'_>; 0] = [];
        let root = tempfile::tempdir().expect("temp dir");
        let base_bmp = root.path().join("base-color.bmp");
        let report = pollster::block_on(run_headless_material_capture(
            &snapshot,
            &textures,
            &factors,
            HeadlessMaterialCaptureOptions {
                width: 160,
                height: 96,
                lod_index: 0,
                ..HeadlessMaterialCaptureOptions::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &root.path().join("textured.bmp"),
                base_color_bmp: &base_bmp,
                part_id_bmp: &root.path().join("part-id.bmp"),
                normal_map: None,
                material_response: None,
                layer_mask: None,
            },
        ))
        .expect("D3D12 capture");
        assert!(report.base_color.non_background_pixels > 0);
        let (_w, _h, pixels) = read_capture_bmp(&base_bmp);
        let magenta = pixels
            .iter()
            .filter(|px| px[0] > 150 && px[2] > 150 && px[1] < 140)
            .count();
        let stacked = pixels
            .iter()
            .filter(|px| px[0] > 200 && px[1] < 140 && px[2] < 100)
            .count();
        assert!(
            magenta * 2 > report.base_color.non_background_pixels,
            "mirrored overlap shows on the mesh: {magenta} of {}",
            report.base_color.non_background_pixels
        );
        assert_eq!(
            stacked, 0,
            "no stacked-overlap colour on a purely mirrored island"
        );
    }

    #[test]
    fn filter_snapshot_for_material_returns_empty_when_no_triangles_match() {
        let snap = mirrored_island_front_facing();
        let filtered = filter_snapshot_for_material(&snap, 999);
        assert!(filtered.indices.is_empty());
        assert!(filtered.triangle_materials.is_empty());
    }

    #[test]
    fn linear_rgba8_to_srgb_display_brightens_mid_grey_for_unlit_srgb_preview() {
        let linear_mid = vec![128u8, 128, 128, 255];
        let srgb = linear_rgba8_to_srgb_display(linear_mid);
        // 0.502^(1/2.2) ~ 0.73 -> ~186..188 in sRGB byte encoding.
        assert!(srgb[0] >= 184 && srgb[0] <= 190, "got {}", srgb[0]);
        assert_eq!(srgb[3], 255);
    }

    #[test]
    fn has_rgb_emissive_color_distinguishes_tinted_from_grayscale_emission() {
        assert!(!has_rgb_emissive_color(&[180, 180, 180, 255]));
        assert!(has_rgb_emissive_color(&[255, 80, 10, 255]));
    }
}
