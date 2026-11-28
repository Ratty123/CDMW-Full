//! Layered multi-channel PBR stack, CoW history, and multi-core tile compositor.

use crate::TexelError;
use crate::height_normal::{
    HeightToNormal, apply_height_to_normal_tiles, tiles_with_neighbours, unpack_tangent_normal_01,
    widen_dirty_rects,
};
use crate::noise::fbm_3d;
use crate::tile::{
    DirtyTileRect, Mask16TileImage, Rgba16TileImage, TILE_PIXELS, TILE_SIZE, f32_to_u16, u8_to_u16,
    u16_to_f32, u16_to_u8,
};
use glam::Vec3;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ChannelId {
    BaseColor,
    Normal,
    Roughness,
    Metalness,
    Occlusion,
    Emissive,
    Opacity,
    Height,
    LayerMask,
}

impl ChannelId {
    #[must_use]
    pub fn all() -> &'static [Self] {
        &[
            Self::BaseColor,
            Self::Normal,
            Self::Roughness,
            Self::Metalness,
            Self::Occlusion,
            Self::Emissive,
            Self::Opacity,
            Self::Height,
            Self::LayerMask,
        ]
    }

    #[must_use]
    pub fn default_pixel_f32(self) -> [f32; 4] {
        match self {
            Self::BaseColor => [0.0, 0.0, 0.0, 0.0],
            Self::Normal => [0.5, 0.5, 1.0, 1.0],
            Self::Roughness => [0.5, 0.5, 0.5, 1.0],
            Self::Metalness => [0.0, 0.0, 0.0, 1.0],
            Self::Occlusion => [1.0, 1.0, 1.0, 1.0],
            Self::Emissive => [0.0, 0.0, 0.0, 1.0],
            Self::Opacity => [1.0, 1.0, 1.0, 1.0],
            Self::Height => [0.5, 0.5, 0.5, 1.0],
            Self::LayerMask => [0.0, 0.0, 0.0, 1.0],
        }
    }

    #[must_use]
    pub fn default_pixel_u16(self) -> [u16; 4] {
        self.default_pixel_f32().map(f32_to_u16)
    }

    #[must_use]
    pub fn is_scalar(self) -> bool {
        matches!(
            self,
            Self::Roughness | Self::Metalness | Self::Occlusion | Self::Opacity | Self::Height
        )
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BlendMode {
    #[default]
    Normal,
    Multiply,
    Screen,
    Overlay,
    Darken,
    Lighten,
    SoftLight,
    HardLight,
    ColorDodge,
    ColorBurn,
    LinearDodge,
    Difference,
    Exclusion,
    ReorientedNormal,
}

#[derive(Debug, Clone, Copy, PartialEq, Default, Serialize, Deserialize)]
#[serde(tag = "mode", rename_all = "snake_case")]
pub enum ProjectionMode {
    #[default]
    Uv,
    Triplanar {
        scale: f32,
        sharpness: f32,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct NoiseParams {
    pub scale: f32,
    pub octaves: u32,
    pub amplitude: f32,
    pub seed: u32,
}

#[derive(Debug, Clone, PartialEq)]
pub enum MaskGenerator {
    CurvatureEdgeWear {
        intensity: f32,
        contrast: f32,
        invert: bool,
    },
    AmbientOcclusionCavity {
        intensity: f32,
        threshold: f32,
        invert: bool,
    },
    WorldNormalDirection {
        axis: [f32; 3],
        sharpness: f32,
        bias: f32,
    },
    PaintMask(Mask16TileImage),
}

#[derive(Debug, Clone, PartialEq)]
pub struct BakedMeshMaps {
    pub width: u32,
    pub height: u32,
    pub ao: Mask16TileImage,
    pub curvature: Mask16TileImage,
    pub world_normal: Rgba16TileImage,
    pub position: Rgba16TileImage,
    pub bounds_min: [f32; 3],
    pub bounds_max: [f32; 3],
    pub coverage_mask: Vec<bool>,
}

#[derive(Debug, Clone, PartialEq)]
pub enum LayerKind {
    Fill {
        values: BTreeMap<ChannelId, [f32; 4]>,
        projection: ProjectionMode,
        noise: Option<NoiseParams>,
    },
    Paint {
        channels: BTreeMap<ChannelId, Rgba16TileImage>,
    },
}

#[derive(Debug, Clone, PartialEq)]
pub struct Layer {
    pub id: String,
    pub name: String,
    pub visible: bool,
    pub opacity: f32,
    pub kind: LayerKind,
    pub channel_blends: BTreeMap<ChannelId, BlendMode>,
    pub mask: Option<MaskGenerator>,
    pub mask_enabled: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct TextureSetStack {
    pub width: u32,
    pub height: u32,
    pub base_channels: BTreeMap<ChannelId, Rgba16TileImage>,
    pub source_material_rgba8: Option<Vec<u8>>,
    pub layers: Vec<Layer>,
    /// Turn painted height into normal detail over the Normal channel (None: off).
    pub height_to_normal: Option<HeightToNormal>,
}

impl TextureSetStack {
    pub fn new(width: u32, height: u32) -> Result<Self, TexelError> {
        let _ = Rgba16TileImage::new_empty(width, height)?;
        Ok(Self {
            width,
            height,
            base_channels: BTreeMap::new(),
            source_material_rgba8: None,
            layers: Vec::new(),
            height_to_normal: None,
        })
    }

    pub fn from_crimson_desert_maps(
        width: u32,
        height: u32,
        albedo_rgba8: Option<&[u8]>,
        normal_rgba8: Option<&[u8]>,
        material_rgba8: Option<&[u8]>,
    ) -> Result<Self, TexelError> {
        let mut stack = Self::new(width, height)?;
        if let Some(albedo) = albedo_rgba8 {
            stack.base_channels.insert(
                ChannelId::BaseColor,
                Rgba16TileImage::from_rgba8(width, height, albedo)?,
            );
        }
        if let Some(normal) = normal_rgba8 {
            let expected = (width as usize) * (height as usize) * 4;
            if normal.len() != expected {
                return Err(TexelError::BufferLengthMismatch {
                    expected,
                    actual: normal.len(),
                });
            }
            if normal.chunks_exact(4).any(|px| px[2] == 0) {
                let mut fixed = normal.to_vec();
                for px in fixed.chunks_exact_mut(4) {
                    if px[2] == 0 {
                        let nx = (f32::from(px[0]) / 255.0) * 2.0 - 1.0;
                        let ny = (f32::from(px[1]) / 255.0) * 2.0 - 1.0;
                        let nz = (1.0 - nx * nx - ny * ny).max(0.0).sqrt();
                        px[2] = ((nz * 0.5 + 0.5) * 255.0).round().clamp(0.0, 255.0) as u8;
                    }
                }
                stack.base_channels.insert(
                    ChannelId::Normal,
                    Rgba16TileImage::from_rgba8(width, height, &fixed)?,
                );
            } else {
                stack.base_channels.insert(
                    ChannelId::Normal,
                    Rgba16TileImage::from_rgba8(width, height, normal)?,
                );
            }
        }
        if let Some(material) = material_rgba8 {
            let expected = (width as usize) * (height as usize) * 4;
            if material.len() != expected {
                return Err(TexelError::BufferLengthMismatch {
                    expected,
                    actual: material.len(),
                });
            }
            let mut rough = Rgba16TileImage::new_filled(
                width,
                height,
                ChannelId::Roughness.default_pixel_u16(),
            )?;
            let mut metal = Rgba16TileImage::new_filled(
                width,
                height,
                ChannelId::Metalness.default_pixel_u16(),
            )?;
            for y in 0..height {
                for x in 0..width {
                    let off = ((y * width + x) * 4) as usize;
                    let r = u8_to_u16(material[off + 1]);
                    let m = u8_to_u16(material[off + 2]);
                    let alpha = u8_to_u16(255);
                    rough.set_pixel(x, y, [r, r, r, alpha]);
                    metal.set_pixel(x, y, [m, m, m, alpha]);
                }
            }
            stack.base_channels.insert(ChannelId::Roughness, rough);
            stack.base_channels.insert(ChannelId::Metalness, metal);
            stack.source_material_rgba8 = Some(material.to_vec());
        }
        Ok(stack)
    }

    #[must_use]
    pub fn active_channels(&self) -> Vec<ChannelId> {
        let mut present = BTreeSet::new();
        for ch in self.base_channels.keys() {
            present.insert(*ch);
        }
        for layer in &self.layers {
            if !layer.visible {
                continue;
            }
            match &layer.kind {
                LayerKind::Fill { values, .. } => {
                    for ch in values.keys() {
                        present.insert(*ch);
                    }
                }
                LayerKind::Paint { channels } => {
                    for ch in channels.keys() {
                        present.insert(*ch);
                    }
                }
            }
        }
        if self.height_to_normal.is_some() && present.contains(&ChannelId::Height) {
            present.insert(ChannelId::Normal);
        }
        present.into_iter().collect()
    }

    /// Whether any visible layer (or the base) holds height for normal synthesis.
    #[must_use]
    pub fn paints_height(&self) -> bool {
        self.base_channels.contains_key(&ChannelId::Height)
            || self.layers.iter().any(|layer| {
                layer.visible
                    && match &layer.kind {
                        LayerKind::Fill { values, .. } => values.contains_key(&ChannelId::Height),
                        LayerKind::Paint { channels } => channels.contains_key(&ChannelId::Height),
                    }
            })
    }

    pub fn synthesizes_normal(&self) -> bool {
        self.height_to_normal.is_some() && self.paints_height()
    }

    /// The tiles a change in `rects` recomposes: with height-to-normal on, a height
    /// change also moves the normals one texel into the neighbouring tiles.
    #[must_use]
    pub fn widen_dirty_tiles(&self, rects: &[DirtyTileRect]) -> Vec<DirtyTileRect> {
        if self.synthesizes_normal() {
            widen_dirty_rects(rects, self.width, self.height)
        } else {
            rects.to_vec()
        }
    }

    fn apply_height_to_normal(
        &self,
        out: &mut BTreeMap<ChannelId, Rgba16TileImage>,
        coords: &[(u32, u32)],
        baked: Option<&BakedMeshMaps>,
        max_threads: usize,
    ) -> Result<(), TexelError> {
        let Some(params) = self.height_to_normal else {
            return Ok(());
        };
        if !self.paints_height() {
            return Ok(());
        }
        let Some((tiles_x, tiles_y)) = out
            .get(&ChannelId::Normal)
            .map(|normal| (normal.tiles_x(), normal.tiles_y()))
        else {
            return Ok(());
        };
        // Height for the tiles and a one-tile apron, so Sobel reads across tile edges.
        let apron = tiles_with_neighbours(coords, tiles_x, tiles_y);
        let height_map = self.compose_tiles_with_threads(
            &[ChannelId::Height],
            Some(&apron),
            baked,
            max_threads,
        )?;
        if let (Some(height), Some(normal)) = (
            height_map.get(&ChannelId::Height),
            out.get_mut(&ChannelId::Normal),
        ) {
            apply_height_to_normal_tiles(height, normal, coords, params);
        }
        Ok(())
    }

    pub fn compose_all(
        &self,
        baked: Option<&BakedMeshMaps>,
    ) -> Result<BTreeMap<ChannelId, Rgba16TileImage>, TexelError> {
        let channels = self.active_channels();
        self.compose_tiles(&channels, None, baked)
    }

    pub fn compose_tiles(
        &self,
        channels: &[ChannelId],
        tile_coords: Option<&[(u32, u32)]>,
        baked: Option<&BakedMeshMaps>,
    ) -> Result<BTreeMap<ChannelId, Rgba16TileImage>, TexelError> {
        let thread_count = std::thread::available_parallelism().map_or(1, |n| n.get());
        self.compose_tiles_with_threads(channels, tile_coords, baked, thread_count)
    }

    pub fn compose_tiles_with_threads(
        &self,
        channels: &[ChannelId],
        tile_coords: Option<&[(u32, u32)]>,
        baked: Option<&BakedMeshMaps>,
        max_threads: usize,
    ) -> Result<BTreeMap<ChannelId, Rgba16TileImage>, TexelError> {
        let mut out: BTreeMap<ChannelId, Rgba16TileImage> = BTreeMap::new();
        for &ch in channels {
            out.insert(
                ch,
                Rgba16TileImage::new_filled(self.width, self.height, ch.default_pixel_u16())?,
            );
        }
        if channels.is_empty() {
            return Ok(out);
        }
        let coords: Vec<(u32, u32)> = match tile_coords {
            Some(list) => list.to_vec(),
            None => {
                let template = out.values().next().expect("non-empty channels");
                template.all_tile_coords()
            }
        };
        if coords.is_empty() {
            return Ok(out);
        }
        type TileBatch = Vec<((u32, u32), BTreeMap<ChannelId, Vec<[u16; 4]>>)>;
        let workers = max_threads.max(1).min(coords.len());
        let chunk_size = coords.len().div_ceil(workers);
        let rendered_chunks: Vec<TileBatch> = std::thread::scope(|scope| {
            let mut handles = Vec::with_capacity(workers);
            for chunk in coords.chunks(chunk_size) {
                handles.push(scope.spawn(move || {
                    let mut local = Vec::with_capacity(chunk.len());
                    for &(tx, ty) in chunk {
                        let tile_map = self.compose_single_tile(tx, ty, channels, baked);
                        local.push(((tx, ty), tile_map));
                    }
                    local
                }));
            }
            handles
                .into_iter()
                .map(|h| h.join().expect("compositor worker panicked"))
                .collect()
        });

        for chunk_entries in rendered_chunks {
            for ((tx, ty), tile_map) in chunk_entries {
                for (ch, pixels) in tile_map {
                    if let Some(target) = out.get_mut(&ch) {
                        target.set_tile_arc(tx, ty, Some(Arc::new(pixels)));
                    }
                }
            }
        }
        self.apply_height_to_normal(&mut out, &coords, baked, max_threads)?;
        Ok(out)
    }

    pub fn compose_dirty_into(
        &self,
        target: &mut BTreeMap<ChannelId, Rgba16TileImage>,
        channels: &[ChannelId],
        dirty_tiles: &[DirtyTileRect],
        baked: Option<&BakedMeshMaps>,
    ) -> Result<(), TexelError> {
        for &ch in channels {
            if let std::collections::btree_map::Entry::Vacant(entry) = target.entry(ch) {
                entry.insert(Rgba16TileImage::new_filled(
                    self.width,
                    self.height,
                    ch.default_pixel_u16(),
                )?);
            }
        }
        let widened = self.widen_dirty_tiles(dirty_tiles);
        let coords: Vec<(u32, u32)> = widened.iter().map(|r| (r.tx, r.ty)).collect();
        if coords.is_empty() {
            return Ok(());
        }
        let rendered = self.compose_tiles(channels, Some(&coords), baked)?;
        for &ch in channels {
            if let (Some(dst), Some(src)) = (target.get_mut(&ch), rendered.get(&ch)) {
                for &(tx, ty) in &coords {
                    if let Some(arc) = src.tile_arc(tx, ty) {
                        dst.set_tile_arc(tx, ty, Some(Arc::clone(arc)));
                    }
                }
            }
        }
        Ok(())
    }

    fn compose_single_tile(
        &self,
        tx: u32,
        ty: u32,
        channels: &[ChannelId],
        baked: Option<&BakedMeshMaps>,
    ) -> BTreeMap<ChannelId, Vec<[u16; 4]>> {
        let mut results = BTreeMap::new();
        let x0 = tx * TILE_SIZE;
        let y0 = ty * TILE_SIZE;
        let tile_w = (self.width.saturating_sub(x0)).min(TILE_SIZE);
        let tile_h = (self.height.saturating_sub(y0)).min(TILE_SIZE);

        for &ch in channels {
            let mut tile_buf = vec![ch.default_pixel_f32(); TILE_PIXELS];
            if let Some(base) = self.base_channels.get(&ch) {
                for row in 0..tile_h {
                    for col in 0..tile_w {
                        let px = base.get_pixel(x0 + col, y0 + row);
                        tile_buf[(row * TILE_SIZE + col) as usize] = px.map(u16_to_f32);
                    }
                }
            }

            for layer in &self.layers {
                if !layer.visible || layer.opacity <= 0.0 {
                    continue;
                }
                let Some(src_tile) = sample_layer_tile(
                    layer,
                    ch,
                    x0,
                    y0,
                    tile_w,
                    tile_h,
                    self.width,
                    self.height,
                    baked,
                ) else {
                    continue;
                };
                let blend_mode = layer
                    .channel_blends
                    .get(&ch)
                    .copied()
                    .unwrap_or(BlendMode::Normal);
                let opacity = layer.opacity.clamp(0.0, 1.0);
                let preserve_hidden = ch == ChannelId::BaseColor;
                let is_normal = ch == ChannelId::Normal;

                for row in 0..tile_h {
                    for col in 0..tile_w {
                        let idx = (row * TILE_SIZE + col) as usize;
                        let mask_weight = evaluate_layer_mask(layer, x0 + col, y0 + row, baked);
                        let src = src_tile[idx];
                        let dst = tile_buf[idx];
                        tile_buf[idx] = blend_pixel_f32(
                            dst,
                            src,
                            opacity * mask_weight,
                            blend_mode,
                            preserve_hidden,
                            is_normal,
                        );
                    }
                }
            }

            let out_u16: Vec<[u16; 4]> =
                tile_buf.into_iter().map(|px| px.map(f32_to_u16)).collect();
            results.insert(ch, out_u16);
        }
        results
    }
}

#[allow(clippy::too_many_arguments)]
fn sample_layer_tile(
    layer: &Layer,
    ch: ChannelId,
    x0: u32,
    y0: u32,
    tile_w: u32,
    tile_h: u32,
    image_width: u32,
    image_height: u32,
    baked: Option<&BakedMeshMaps>,
) -> Option<Vec<[f32; 4]>> {
    match &layer.kind {
        LayerKind::Paint { channels } => {
            let paint = channels.get(&ch)?;
            let mut buf = vec![[0.0_f32; 4]; TILE_PIXELS];
            for row in 0..tile_h {
                for col in 0..tile_w {
                    let px = paint.get_pixel(x0 + col, y0 + row);
                    buf[(row * TILE_SIZE + col) as usize] = px.map(u16_to_f32);
                }
            }
            Some(buf)
        }
        LayerKind::Fill {
            values,
            projection,
            noise,
        } => {
            let base = *values.get(&ch)?;
            let mut buf = vec![base; TILE_PIXELS];
            if noise.is_some() || matches!(projection, ProjectionMode::Triplanar { .. }) {
                for row in 0..tile_h {
                    for col in 0..tile_w {
                        let px = x0 + col;
                        let py = y0 + row;
                        let mut val = base;
                        if let Some(noise_cfg) = noise {
                            let sample_val = match (projection, baked) {
                                (ProjectionMode::Triplanar { scale, sharpness }, Some(maps)) => {
                                    sample_triplanar_noise(
                                        maps, px, py, *scale, *sharpness, noise_cfg,
                                    )
                                }
                                _ => {
                                    let u =
                                        (px as f32 / image_width.max(1) as f32) * noise_cfg.scale;
                                    let v =
                                        (py as f32 / image_height.max(1) as f32) * noise_cfg.scale;
                                    fbm_3d(
                                        Vec3::new(u, v, 0.0),
                                        noise_cfg.octaves,
                                        2.0,
                                        0.5,
                                        noise_cfg.seed,
                                    )
                                }
                            };
                            let delta = (sample_val - 0.5) * noise_cfg.amplitude;
                            for ch_val in val.iter_mut().take(3) {
                                *ch_val = (*ch_val + delta).clamp(0.0, 1.0);
                            }
                        }
                        buf[(row * TILE_SIZE + col) as usize] = val;
                    }
                }
            }
            Some(buf)
        }
    }
}

fn sample_triplanar_noise(
    maps: &BakedMeshMaps,
    x: u32,
    y: u32,
    scale: f32,
    sharpness: f32,
    noise_cfg: &NoiseParams,
) -> f32 {
    let pos_px = maps.position.get_pixel(x, y);
    let pos_01 = Vec3::new(
        u16_to_f32(pos_px[0]),
        u16_to_f32(pos_px[1]),
        u16_to_f32(pos_px[2]),
    );
    let bmin = Vec3::from_array(maps.bounds_min);
    let bmax = Vec3::from_array(maps.bounds_max);
    let world_pos = bmin + pos_01 * (bmax - bmin);

    let wn_px = maps.world_normal.get_pixel(x, y);
    let wn = (Vec3::new(
        u16_to_f32(wn_px[0]),
        u16_to_f32(wn_px[1]),
        u16_to_f32(wn_px[2]),
    ) * 2.0
        - Vec3::ONE)
        .normalize_or_zero();

    let power = sharpness.max(0.1);
    let mut weights = Vec3::new(
        wn.x.abs().powf(power),
        wn.y.abs().powf(power),
        wn.z.abs().powf(power),
    );
    let weight_sum = weights.x + weights.y + weights.z;
    if weight_sum > 1e-5 {
        weights /= weight_sum;
    } else {
        weights = Vec3::Y;
    }

    let eff_scale = scale * noise_cfg.scale;
    let nx = fbm_3d(
        Vec3::new(world_pos.y, world_pos.z, 0.0) * eff_scale,
        noise_cfg.octaves,
        2.0,
        0.5,
        noise_cfg.seed,
    );
    let ny = fbm_3d(
        Vec3::new(world_pos.x, world_pos.z, 17.3) * eff_scale,
        noise_cfg.octaves,
        2.0,
        0.5,
        noise_cfg.seed.wrapping_add(13),
    );
    let nz = fbm_3d(
        Vec3::new(world_pos.x, world_pos.y, 31.7) * eff_scale,
        noise_cfg.octaves,
        2.0,
        0.5,
        noise_cfg.seed.wrapping_add(29),
    );
    (weights.x * nx + weights.y * ny + weights.z * nz).clamp(0.0, 1.0)
}

fn evaluate_layer_mask(layer: &Layer, x: u32, y: u32, baked: Option<&BakedMeshMaps>) -> f32 {
    if !layer.mask_enabled {
        return 1.0;
    }
    let Some(mask) = &layer.mask else {
        return 1.0;
    };
    match mask {
        MaskGenerator::PaintMask(tile_img) => u16_to_f32(tile_img.get_pixel(x, y)[0]),
        MaskGenerator::CurvatureEdgeWear {
            intensity,
            contrast,
            invert,
        } => {
            let Some(maps) = baked else {
                return 1.0;
            };
            let curv = u16_to_f32(maps.curvature.get_pixel(x, y)[0]);
            let signed = if *invert { 0.5 - curv } else { curv - 0.5 };
            ((signed * 2.0 * contrast.max(0.0)).clamp(0.0, 1.0) * intensity.clamp(0.0, 4.0))
                .clamp(0.0, 1.0)
        }
        MaskGenerator::AmbientOcclusionCavity {
            intensity,
            threshold,
            invert,
        } => {
            let Some(maps) = baked else {
                return 1.0;
            };
            let ao = u16_to_f32(maps.ao.get_pixel(x, y)[0]);
            let mut dirt = ((threshold - ao) / threshold.max(1e-4)).clamp(0.0, 1.0);
            if *invert {
                dirt = 1.0 - dirt;
            }
            (dirt * intensity.clamp(0.0, 4.0)).clamp(0.0, 1.0)
        }
        MaskGenerator::WorldNormalDirection {
            axis,
            sharpness,
            bias,
        } => {
            let Some(maps) = baked else {
                return 1.0;
            };
            let wn_px = maps.world_normal.get_pixel(x, y);
            let wn = (Vec3::new(
                u16_to_f32(wn_px[0]),
                u16_to_f32(wn_px[1]),
                u16_to_f32(wn_px[2]),
            ) * 2.0
                - Vec3::ONE)
                .normalize_or_zero();
            let axis_n = Vec3::from_array(*axis).normalize_or_zero();
            let aligned = (wn.dot(axis_n) + bias).clamp(0.0, 1.0);
            aligned.powf(sharpness.max(0.01)).clamp(0.0, 1.0)
        }
    }
}

#[inline]
fn blend_scalar(dst: f32, src: f32, mode: BlendMode) -> f32 {
    match mode {
        BlendMode::Normal | BlendMode::ReorientedNormal => src,
        BlendMode::Multiply => dst * src,
        BlendMode::Screen => 1.0 - (1.0 - dst) * (1.0 - src),
        BlendMode::Overlay => {
            if dst <= 0.5 {
                2.0 * dst * src
            } else {
                1.0 - 2.0 * (1.0 - dst) * (1.0 - src)
            }
        }
        BlendMode::Darken => dst.min(src),
        BlendMode::Lighten => dst.max(src),
        BlendMode::SoftLight => {
            if src <= 0.5 {
                dst - (1.0 - 2.0 * src) * dst * (1.0 - dst)
            } else {
                let d = if dst <= 0.25 {
                    ((16.0 * dst - 12.0) * dst + 4.0) * dst
                } else {
                    dst.max(0.0).sqrt()
                };
                dst + (2.0 * src - 1.0) * (d - dst)
            }
        }
        BlendMode::HardLight => {
            if src <= 0.5 {
                2.0 * dst * src
            } else {
                1.0 - 2.0 * (1.0 - dst) * (1.0 - src)
            }
        }
        BlendMode::ColorDodge => {
            if dst <= 0.0 {
                0.0
            } else if src >= 1.0 {
                1.0
            } else {
                (dst / (1.0 - src).max(1e-6)).min(1.0)
            }
        }
        BlendMode::ColorBurn => {
            if dst >= 1.0 {
                1.0
            } else if src <= 0.0 {
                0.0
            } else {
                1.0 - ((1.0 - dst) / src.max(1e-6)).min(1.0)
            }
        }
        BlendMode::LinearDodge => (dst + src).min(1.0),
        BlendMode::Difference => (dst - src).abs(),
        BlendMode::Exclusion => dst + src - 2.0 * dst * src,
    }
}

fn reoriented_normal_rgb(dst: [f32; 3], src: [f32; 3]) -> [f32; 3] {
    let n1 = unpack_tangent_normal_01([dst[0], dst[1], dst[2], 1.0]);
    let n2 = unpack_tangent_normal_01([src[0], src[1], src[2], 1.0]);
    let t = n1 + Vec3::Z;
    let u = Vec3::new(-n2.x, -n2.y, n2.z);
    let r = t * t.dot(u) - u * t.z;
    let blended = if t.z > 1e-6 && r.length_squared() > 1e-12 {
        r.normalize()
    } else {
        n2.normalize_or_zero()
    };
    [
        (blended.x * 0.5 + 0.5).clamp(0.0, 1.0),
        (blended.y * 0.5 + 0.5).clamp(0.0, 1.0),
        (blended.z * 0.5 + 0.5).clamp(0.0, 1.0),
    ]
}

fn normalize_normal_01(rgb: [f32; 3]) -> [f32; 3] {
    let unit = unpack_tangent_normal_01([rgb[0], rgb[1], rgb[2], 1.0]);
    [
        (unit.x * 0.5 + 0.5).clamp(0.0, 1.0),
        (unit.y * 0.5 + 0.5).clamp(0.0, 1.0),
        (unit.z * 0.5 + 0.5).clamp(0.0, 1.0),
    ]
}

fn blend_pixel_f32(
    dst: [f32; 4],
    src: [f32; 4],
    effective_opacity: f32,
    mode: BlendMode,
    preserve_hidden_rgb: bool,
    is_normal: bool,
) -> [f32; 4] {
    let dst = if is_normal && dst[2] < 0.5 {
        let u = unpack_tangent_normal_01(dst);
        [dst[0], dst[1], (u.z * 0.5 + 0.5).clamp(0.0, 1.0), dst[3]]
    } else {
        dst
    };
    let src = if is_normal && src[2] < 0.5 {
        let u = unpack_tangent_normal_01(src);
        [src[0], src[1], (u.z * 0.5 + 0.5).clamp(0.0, 1.0), src[3]]
    } else {
        src
    };
    let src_alpha = (src[3] * effective_opacity).clamp(0.0, 1.0);
    let dst_alpha = dst[3].clamp(0.0, 1.0);
    let mode_rgb = if mode == BlendMode::ReorientedNormal {
        reoriented_normal_rgb([dst[0], dst[1], dst[2]], [src[0], src[1], src[2]])
    } else {
        [
            blend_scalar(dst[0], src[0], mode),
            blend_scalar(dst[1], src[1], mode),
            blend_scalar(dst[2], src[2], mode),
        ]
    };
    let mut blended_rgb = [
        src[0] * (1.0 - dst_alpha) + mode_rgb[0] * dst_alpha,
        src[1] * (1.0 - dst_alpha) + mode_rgb[1] * dst_alpha,
        src[2] * (1.0 - dst_alpha) + mode_rgb[2] * dst_alpha,
    ];
    if is_normal {
        blended_rgb = normalize_normal_01(blended_rgb);
    }

    let out_alpha = src_alpha + dst_alpha * (1.0 - src_alpha);
    if out_alpha <= 1e-6 {
        let backdrop_empty = dst[0] == 0.0 && dst[1] == 0.0 && dst[2] == 0.0 && dst[3] == 0.0;
        let hidden = if preserve_hidden_rgb && backdrop_empty {
            [src[0], src[1], src[2]]
        } else {
            [dst[0], dst[1], dst[2]]
        };
        return [hidden[0], hidden[1], hidden[2], 0.0];
    }
    let mut out_rgb = [
        ((blended_rgb[0] * src_alpha + dst[0] * dst_alpha * (1.0 - src_alpha)) / out_alpha)
            .clamp(0.0, 1.0),
        ((blended_rgb[1] * src_alpha + dst[1] * dst_alpha * (1.0 - src_alpha)) / out_alpha)
            .clamp(0.0, 1.0),
        ((blended_rgb[2] * src_alpha + dst[2] * dst_alpha * (1.0 - src_alpha)) / out_alpha)
            .clamp(0.0, 1.0),
    ];
    if is_normal {
        out_rgb = normalize_normal_01(out_rgb);
    }
    [out_rgb[0], out_rgb[1], out_rgb[2], out_alpha]
}

/// Pack logical Roughness and Metalness back into Crimson Desert `_materialTexture` RGBA8,
/// writing G = roughness and B = metalness while keeping R and A byte-exact.
pub fn pack_crimson_desert_material_rgba8(
    width: u32,
    height: u32,
    roughness: &Rgba16TileImage,
    metalness: &Rgba16TileImage,
    base_material_rgba8: Option<&[u8]>,
) -> Result<Vec<u8>, TexelError> {
    let expected = (width as usize) * (height as usize) * 4;
    let mut out = match base_material_rgba8 {
        Some(base) => {
            if base.len() != expected {
                return Err(TexelError::BufferLengthMismatch {
                    expected,
                    actual: base.len(),
                });
            }
            base.to_vec()
        }
        None => {
            let mut buf = vec![0_u8; expected];
            for px in buf.chunks_exact_mut(4) {
                px[0] = 255;
                px[3] = 255;
            }
            buf
        }
    };
    for y in 0..height {
        for x in 0..width {
            let off = ((y * width + x) * 4) as usize;
            out[off + 1] = u16_to_u8(roughness.get_pixel(x, y)[0]);
            out[off + 2] = u16_to_u8(metalness.get_pixel(x, y)[0]);
        }
    }
    Ok(out)
}

/// Bounded copy-on-write history over `TextureSetStack` snapshots.
#[derive(Debug, Clone)]
pub struct TexelHistory {
    entries: Vec<TextureSetStack>,
    cursor: usize,
    max_entries: usize,
}

impl TexelHistory {
    #[must_use]
    pub fn new(initial: TextureSetStack, max_entries: usize) -> Self {
        Self {
            entries: vec![initial],
            cursor: 0,
            max_entries: max_entries.max(1),
        }
    }

    pub fn push(&mut self, next: TextureSetStack) {
        self.entries.truncate(self.cursor + 1);
        self.entries.push(next);
        if self.entries.len() > self.max_entries {
            let drop_count = self.entries.len() - self.max_entries;
            self.entries.drain(0..drop_count);
        }
        self.cursor = self.entries.len() - 1;
    }

    #[must_use]
    pub fn can_undo(&self) -> bool {
        self.cursor > 0
    }

    #[must_use]
    pub fn can_redo(&self) -> bool {
        self.cursor + 1 < self.entries.len()
    }

    pub fn undo(&mut self) -> Option<&TextureSetStack> {
        if !self.can_undo() {
            return None;
        }
        self.cursor -= 1;
        self.entries.get(self.cursor)
    }

    pub fn redo(&mut self) -> Option<&TextureSetStack> {
        if !self.can_redo() {
            return None;
        }
        self.cursor += 1;
        self.entries.get(self.cursor)
    }

    #[must_use]
    pub fn current(&self) -> &TextureSetStack {
        &self.entries[self.cursor]
    }

    #[must_use]
    pub fn index(&self) -> usize {
        self.cursor
    }

    #[must_use]
    pub fn len(&self) -> usize {
        self.entries.len()
    }

    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }
}

#[cfg(test)]
mod wave5a_tests {
    use super::*;

    #[test]
    fn bc5_zero_blue_normal_map_is_reconstructed_on_load() {
        // Flat normal with B=0 (raw two-channel decode) gets Z = 255 in ChannelId::Normal.
        let mut norm = [128_u8, 128, 0, 255].repeat(4 * 4);
        // Tilted normal (nx = 0.5 -> r = 191, ny = 0 -> g = 128, b = 0)
        norm[0] = 191;
        let stack =
            TextureSetStack::from_crimson_desert_maps(4, 4, None, Some(&norm), None).expect("ok");
        let img = stack.base_channels.get(&ChannelId::Normal).expect("norm");
        assert_eq!(u16_to_u8(img.get_pixel(1, 0)[2]), 255);
        let tilted_z = u16_to_u8(img.get_pixel(0, 0)[2]);
        assert!(tilted_z > 220 && tilted_z < 250, "tilted_z={tilted_z}");
    }

    #[test]
    fn uv_noise_fill_varies_smoothly_across_pixels_with_default_integer_scale() {
        let mut stack = TextureSetStack::new(16, 16).expect("stack");
        stack.layers.push(Layer {
            id: "fill_1".to_owned(),
            name: "Noise".to_owned(),
            visible: true,
            opacity: 1.0,
            kind: LayerKind::Fill {
                values: BTreeMap::from([(ChannelId::Roughness, [0.5, 0.5, 0.5, 1.0])]),
                projection: ProjectionMode::Uv,
                noise: Some(NoiseParams {
                    scale: 3.0,
                    octaves: 3,
                    amplitude: 0.8,
                    seed: 42,
                }),
            },
            channel_blends: BTreeMap::new(),
            mask: None,
            mask_enabled: true,
        });
        let comp = stack.compose_all(None).expect("compose");
        let rough = comp.get(&ChannelId::Roughness).expect("roughness");
        let mut values = BTreeSet::new();
        for y in 0..16 {
            for x in 0..16 {
                values.insert(rough.get_pixel(x, y)[0]);
            }
        }
        assert!(
            values.len() > 8,
            "UV noise must produce smooth variation, got {values:?}"
        );
    }
}
