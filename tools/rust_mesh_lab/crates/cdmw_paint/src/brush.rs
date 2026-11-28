//! 3D surface strokes across UV seams and synchronized 2D UV strokes.

use crate::PaintError;
use crate::camera::{PaintCamera, is_point_visible_from_camera};
use cdmw_bake::{MeshBvh, UvGBuffer};
use cdmw_texel::{
    ChannelId, DirtyTileRect, Layer, LayerKind, Mask16TileImage, MaskGenerator, Rgba16TileImage,
    TILE_SIZE, f32_to_u16, u16_to_f32,
};
use glam::{Vec2, Vec3};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet, HashMap};

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PaintBrush {
    pub world_radius: f32,
    pub uv_radius_px: f32,
    pub hardness: f32,
    pub opacity: f32,
    pub flow: f32,
    pub spacing: f32,
    pub backface_cull: bool,
    pub occlusion_cull: bool,
    pub channels: BTreeMap<ChannelId, [f32; 4]>,
    pub target_layer_id: String,
    #[serde(default)]
    pub paint_mask: bool,
    #[serde(default)]
    pub erase: bool,
    #[serde(default)]
    pub symmetry_x: bool,
}

/// The pressure a mouse (or a pen that reports none) paints with: the brush as set.
pub const MOUSE_PRESSURE: f32 = 1.0;

/// How pen pressure shapes a stamp, as the 2D Texture Editor does: pressure scales the
/// stamp's opacity, and can also shrink it towards `min_size` of its radius.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct PenPressureCurve {
    pub opacity: bool,
    pub size: bool,
    /// Radius fraction at zero pressure when `size` is on (0..=1).
    pub min_size: f32,
}

impl Default for PenPressureCurve {
    fn default() -> Self {
        Self {
            opacity: true,
            size: false,
            min_size: 0.2,
        }
    }
}

/// A pointer sample's pressure in 0..=1: the pen's normalised force, or
/// `MOUSE_PRESSURE` when the pointer reports none or a value that is not a number.
#[must_use]
pub fn normalize_pen_pressure(force: Option<f32>) -> f32 {
    match force {
        Some(value) if value.is_finite() => value.clamp(0.0, 1.0),
        _ => MOUSE_PRESSURE,
    }
}

impl PaintBrush {
    /// This brush at one pen pressure. Full pressure (and so a mouse) returns the brush
    /// unchanged, so strokes without a pen paint exactly as before.
    #[must_use]
    pub fn with_pressure(&self, pressure: f32, curve: &PenPressureCurve) -> Self {
        let pressure = normalize_pen_pressure(Some(pressure));
        let mut brush = self.clone();
        if pressure >= MOUSE_PRESSURE {
            return brush;
        }
        if curve.opacity {
            brush.opacity = (self.opacity * pressure).clamp(0.0, 1.0);
        }
        if curve.size {
            let min_size = curve.min_size.clamp(0.0, 1.0);
            let scale = min_size + (1.0 - min_size) * pressure;
            brush.world_radius = (self.world_radius * scale).max(1e-6);
            brush.uv_radius_px = (self.uv_radius_px * scale).max(0.5);
        }
        brush
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StrokeOutcome {
    pub stamps_applied: usize,
    pub texels_touched: usize,
    pub dirty_tiles: Vec<DirtyTileRect>,
}

#[inline]
fn brush_falloff(norm_dist: f32, hardness: f32) -> f32 {
    if norm_dist >= 1.0 {
        return 0.0;
    }
    let h = hardness.clamp(0.0, 1.0);
    if h >= 0.999 || norm_dist <= h {
        return 1.0;
    }
    let t = ((norm_dist - h) / (1.0 - h)).clamp(0.0, 1.0);
    1.0 - (t * t * (3.0 - 2.0 * t))
}

struct StampPass<'a> {
    camera: &'a PaintCamera,
    bvh: &'a MeshBvh,
    gbuffer: &'a UvGBuffer,
    brush: &'a PaintBrush,
    opacity: f32,
    flow: f32,
}

impl<'a> StampPass<'a> {
    fn accumulate(&self, centers: &[Vec3], mirror_x: bool, coverage: &mut HashMap<u32, f32>) {
        let mut visibility_cache: HashMap<u32, bool> = HashMap::new();
        let mut candidates = Vec::new();
        let mut stamp_falloff: HashMap<u32, f32> = HashMap::new();

        for &raw_center in centers {
            let center = if mirror_x {
                Vec3::new(-raw_center.x, raw_center.y, raw_center.z)
            } else {
                raw_center
            };
            self.gbuffer.spatial_index.query_radius(
                center,
                self.brush.world_radius,
                &mut candidates,
            );
            stamp_falloff.clear();
            for &sidx in &candidates {
                let Some(sample) = self.gbuffer.surface_sample(sidx) else {
                    continue;
                };
                let pos = Vec3::from_array(sample.world_pos);
                let dist = (pos - center).length();
                if dist > self.brush.world_radius {
                    continue;
                }
                let visible = *visibility_cache.entry(sidx).or_insert_with(|| {
                    is_point_visible_from_camera(
                        self.camera,
                        self.bvh,
                        pos,
                        Vec3::from_array(sample.world_normal),
                        sample.triangle_index,
                        self.brush.backface_cull,
                        self.brush.occlusion_cull,
                    )
                });
                if !visible {
                    continue;
                }
                let falloff = brush_falloff(dist / self.brush.world_radius, self.brush.hardness);
                if falloff <= 0.0 {
                    continue;
                }
                let entry = stamp_falloff.entry(sample.texel_index).or_insert(0.0);
                *entry = (*entry).max(falloff);
            }
            for (tidx, max_falloff) in stamp_falloff.drain() {
                let stamp_alpha = self.flow * max_falloff;
                let entry = coverage.entry(tidx).or_insert(0.0);
                *entry = (*entry + (1.0 - *entry) * stamp_alpha).min(self.opacity);
            }
        }
    }
}

pub fn apply_3d_stroke(
    camera: &PaintCamera,
    bvh: &MeshBvh,
    gbuffer: &UvGBuffer,
    layer: &mut Layer,
    brush: &PaintBrush,
    screen_points: &[[f32; 2]],
) -> Result<StrokeOutcome, PaintError> {
    if screen_points.is_empty() {
        return Ok(StrokeOutcome {
            stamps_applied: 0,
            texels_touched: 0,
            dirty_tiles: Vec::new(),
        });
    }
    if brush.world_radius <= 0.0 {
        return Err(PaintError::InvalidBrush(
            "world_radius must be positive".to_owned(),
        ));
    }

    let mut hit_records = Vec::new();
    let mut hit_points = Vec::new();
    for &[px, py] in screen_points {
        let (origin, dir) = camera.screen_to_ray(px, py);
        if dir.length_squared() <= 1e-12 {
            continue;
        }
        if let Some(hit) = bvh.raycast(origin, dir, camera.near.max(1e-4), camera.far) {
            hit_points.push(hit.position);
            hit_records.push(hit);
        }
    }
    if hit_points.is_empty() {
        return Ok(StrokeOutcome {
            stamps_applied: 0,
            texels_touched: 0,
            dirty_tiles: Vec::new(),
        });
    }

    let step = (brush.spacing.max(0.05) * brush.world_radius).max(1e-4);
    let stamp_centers = resample_polyline_3d(&hit_points, step);
    let opacity = brush.opacity.clamp(0.0, 1.0);
    let flow = brush.flow.clamp(0.0, 1.0);

    let mut coverage: HashMap<u32, f32> = HashMap::new();
    let pass = StampPass {
        camera,
        bvh,
        gbuffer,
        brush,
        opacity,
        flow,
    };
    pass.accumulate(&stamp_centers, false, &mut coverage);

    if coverage.is_empty() && flow > 0.0 && opacity > 0.0 && gbuffer.width > 0 && gbuffer.height > 0
    {
        let eye = Vec3::from_array(camera.eye);
        for hit in &hit_records {
            if !hit.uv.x.is_finite() || !hit.uv.y.is_finite() {
                continue;
            }
            let to_eye = (eye - hit.position).normalize_or_zero();
            if brush.backface_cull && hit.normal.dot(to_eye) <= 0.0 {
                continue;
            }
            let u = hit.uv.x.rem_euclid(1.0);
            let raw_v = if gbuffer.v_flip {
                1.0 - hit.uv.y
            } else {
                hit.uv.y
            };
            let v = raw_v.rem_euclid(1.0);
            let px = ((u * gbuffer.width as f32).floor() as u32).min(gbuffer.width - 1);
            let py = ((v * gbuffer.height as f32).floor() as u32).min(gbuffer.height - 1);
            let tidx = py * gbuffer.width + px;
            let entry = coverage.entry(tidx).or_insert(0.0);
            *entry = (*entry + (1.0 - *entry) * flow).min(opacity);
        }
    }

    if brush.symmetry_x {
        let mirrored_camera = PaintCamera {
            eye: [-camera.eye[0], camera.eye[1], camera.eye[2]],
            target: [-camera.target[0], camera.target[1], camera.target[2]],
            ..*camera
        };
        let mirrored_pass = StampPass {
            camera: &mirrored_camera,
            ..pass
        };
        let mut sym_coverage: HashMap<u32, f32> = HashMap::new();
        mirrored_pass.accumulate(&stamp_centers, true, &mut sym_coverage);
        if sym_coverage.is_empty()
            && flow > 0.0
            && opacity > 0.0
            && gbuffer.width > 0
            && gbuffer.height > 0
        {
            for p in &stamp_centers {
                let mirrored_pos = glam::Vec3::new(-p.x, p.y, p.z);
                if let Some((u, v, _)) = mirrored_pass
                    .camera
                    .project_world_to_screen(mirrored_pos)
                    .and_then(|[sx, sy]| {
                        let (orig, dir) = mirrored_pass.camera.screen_to_ray(sx, sy);
                        bvh.raycast(orig, dir, camera.near.max(1e-4), camera.far)
                    })
                    .map(|hit| {
                        let u = hit.uv.x.rem_euclid(1.0);
                        let raw_v = if gbuffer.v_flip {
                            1.0 - hit.uv.y
                        } else {
                            hit.uv.y
                        };
                        (u, raw_v.rem_euclid(1.0), hit.normal)
                    })
                {
                    let px = ((u * gbuffer.width as f32).floor() as u32).min(gbuffer.width - 1);
                    let py = ((v * gbuffer.height as f32).floor() as u32).min(gbuffer.height - 1);
                    let tidx = py * gbuffer.width + px;
                    let entry = sym_coverage.entry(tidx).or_insert(0.0);
                    *entry = (*entry + (1.0 - *entry) * flow).min(opacity);
                }
            }
        }
        for (tidx, w) in sym_coverage {
            let entry = coverage.entry(tidx).or_insert(0.0);
            *entry = (*entry).max(w);
        }
    }

    let dirty_tiles =
        commit_stroke_coverage(gbuffer.width, gbuffer.height, layer, brush, &coverage)?;

    Ok(StrokeOutcome {
        stamps_applied: stamp_centers.len(),
        texels_touched: coverage.len(),
        dirty_tiles,
    })
}

pub fn apply_2d_uv_stroke(
    width: u32,
    height: u32,
    v_flip: bool,
    layer: &mut Layer,
    brush: &PaintBrush,
    uv_points: &[[f32; 2]],
) -> Result<StrokeOutcome, PaintError> {
    if uv_points.is_empty() {
        return Ok(StrokeOutcome {
            stamps_applied: 0,
            texels_touched: 0,
            dirty_tiles: Vec::new(),
        });
    }
    if brush.uv_radius_px <= 0.0 {
        return Err(PaintError::InvalidBrush(
            "uv_radius_px must be positive".to_owned(),
        ));
    }

    let px_points: Vec<Vec2> = uv_points
        .iter()
        .map(|&[u, v]| {
            let vv = if v_flip { 1.0 - v } else { v };
            Vec2::new(u * width as f32 - 0.5, vv * height as f32 - 0.5)
        })
        .collect();
    let step = (brush.spacing.max(0.05) * brush.uv_radius_px).max(0.5);
    let stamp_centers = resample_polyline_2d(&px_points, step);

    let radius = brush.uv_radius_px;
    let r_ceil = radius.ceil() as i32;
    let opacity = brush.opacity.clamp(0.0, 1.0);
    let flow = brush.flow.clamp(0.0, 1.0);
    let mut coverage: HashMap<u32, f32> = HashMap::new();

    for center in &stamp_centers {
        let min_x = (center.x.floor() as i32 - r_ceil).max(0);
        let max_x = (center.x.ceil() as i32 + r_ceil).min(width as i32 - 1);
        let min_y = (center.y.floor() as i32 - r_ceil).max(0);
        let max_y = (center.y.ceil() as i32 + r_ceil).min(height as i32 - 1);
        for py in min_y..=max_y {
            for px in min_x..=max_x {
                let dist = (Vec2::new(px as f32, py as f32) - *center).length();
                if dist > radius {
                    continue;
                }
                let falloff = brush_falloff(dist / radius, brush.hardness);
                if falloff <= 0.0 {
                    continue;
                }
                let tidx = (py as u32) * width + (px as u32);
                let stamp_alpha = flow * falloff;
                let entry = coverage.entry(tidx).or_insert(0.0);
                *entry = (*entry + (1.0 - *entry) * stamp_alpha).min(opacity);
            }
        }
    }

    let dirty_tiles = commit_stroke_coverage(width, height, layer, brush, &coverage)?;
    Ok(StrokeOutcome {
        stamps_applied: stamp_centers.len(),
        texels_touched: coverage.len(),
        dirty_tiles,
    })
}

pub(crate) fn step_live_3d_stroke(
    camera: &PaintCamera,
    bvh: &MeshBvh,
    gbuffer: &UvGBuffer,
    pre_layer: &Layer,
    dst_layer: &mut Layer,
    brush: &PaintBrush,
    prev_world: &mut Option<Vec3>,
    spacing_remainder: &mut f32,
    stroke_coverage: &mut HashMap<u32, f32>,
    screen_point: [f32; 2],
) -> Result<StrokeOutcome, PaintError> {
    if brush.world_radius <= 0.0 {
        return Err(PaintError::InvalidBrush(
            "world_radius must be positive".to_owned(),
        ));
    }
    let (origin, dir) = camera.screen_to_ray(screen_point[0], screen_point[1]);
    let hit = if dir.length_squared() <= 1e-12 {
        None
    } else {
        bvh.raycast(origin, dir, camera.near.max(1e-4), camera.far)
    };
    let Some(hit) = hit else {
        *prev_world = None;
        *spacing_remainder = 0.0;
        return Ok(StrokeOutcome {
            stamps_applied: 0,
            texels_touched: 0,
            dirty_tiles: Vec::new(),
        });
    };

    let step = (brush.spacing.max(0.05) * brush.world_radius).max(1e-4);
    let mut stamp_centers = Vec::new();
    if let Some(prev) = *prev_world {
        let delta = hit.position - prev;
        let len = delta.length();
        if len > 1e-6 {
            let mut d = if *spacing_remainder > 1e-6 {
                *spacing_remainder
            } else {
                step
            };
            while d <= len {
                stamp_centers.push(prev + delta * (d / len));
                d += step;
            }
            *spacing_remainder = (d - len).max(0.0);
        }
    } else {
        stamp_centers.push(hit.position);
        *spacing_remainder = step;
    }
    *prev_world = Some(hit.position);

    let opacity = brush.opacity.clamp(0.0, 1.0);
    let flow = brush.flow.clamp(0.0, 1.0);
    let mut step_cov: HashMap<u32, f32> = HashMap::new();
    let pass = StampPass {
        camera,
        bvh,
        gbuffer,
        brush,
        opacity,
        flow,
    };
    pass.accumulate(&stamp_centers, false, &mut step_cov);

    if step_cov.is_empty()
        && !stamp_centers.is_empty()
        && stroke_coverage.is_empty()
        && flow > 0.0
        && opacity > 0.0
        && gbuffer.width > 0
        && gbuffer.height > 0
        && hit.uv.x.is_finite()
        && hit.uv.y.is_finite()
    {
        let eye = Vec3::from_array(camera.eye);
        let to_eye = (eye - hit.position).normalize_or_zero();
        if !brush.backface_cull || hit.normal.dot(to_eye) > 0.0 {
            let u = hit.uv.x.rem_euclid(1.0);
            let raw_v = if gbuffer.v_flip {
                1.0 - hit.uv.y
            } else {
                hit.uv.y
            };
            let v = raw_v.rem_euclid(1.0);
            let px = ((u * gbuffer.width as f32).floor() as u32).min(gbuffer.width - 1);
            let py = ((v * gbuffer.height as f32).floor() as u32).min(gbuffer.height - 1);
            step_cov.insert(py * gbuffer.width + px, flow.min(opacity));
        }
    }

    if brush.symmetry_x && !stamp_centers.is_empty() {
        let mirrored_camera = PaintCamera {
            eye: [-camera.eye[0], camera.eye[1], camera.eye[2]],
            target: [-camera.target[0], camera.target[1], camera.target[2]],
            ..*camera
        };
        let mirrored_pass = StampPass {
            camera: &mirrored_camera,
            ..pass
        };
        let mut sym_cov: HashMap<u32, f32> = HashMap::new();
        mirrored_pass.accumulate(&stamp_centers, true, &mut sym_cov);
        for (tidx, w) in sym_cov {
            let entry = step_cov.entry(tidx).or_insert(0.0);
            *entry = (*entry).max(w);
        }
    }

    let mut changed_cov: HashMap<u32, f32> = HashMap::new();
    for (tidx, w) in step_cov {
        if w <= 0.0 {
            continue;
        }
        let entry = stroke_coverage.entry(tidx).or_insert(0.0);
        let next = (*entry).max((*entry + (1.0 - *entry) * w).min(opacity));
        if (next - *entry).abs() > 1e-6 || (*entry == 0.0 && next > 0.0) {
            *entry = next;
            changed_cov.insert(tidx, next);
        }
    }

    let dirty_tiles = commit_stroke_coverage_from_base(
        gbuffer.width,
        gbuffer.height,
        pre_layer,
        dst_layer,
        brush,
        &changed_cov,
    )?;
    Ok(StrokeOutcome {
        stamps_applied: stamp_centers.len(),
        texels_touched: changed_cov.len(),
        dirty_tiles,
    })
}

pub(crate) fn step_live_2d_stroke(
    width: u32,
    height: u32,
    v_flip: bool,
    pre_layer: &Layer,
    dst_layer: &mut Layer,
    brush: &PaintBrush,
    prev_px: &mut Option<Vec2>,
    spacing_remainder: &mut f32,
    stroke_coverage: &mut HashMap<u32, f32>,
    uv_point: [f32; 2],
) -> Result<StrokeOutcome, PaintError> {
    if brush.uv_radius_px <= 0.0 {
        return Err(PaintError::InvalidBrush(
            "uv_radius_px must be positive".to_owned(),
        ));
    }
    let vv = if v_flip {
        1.0 - uv_point[1]
    } else {
        uv_point[1]
    };
    let cur = Vec2::new(uv_point[0] * width as f32 - 0.5, vv * height as f32 - 0.5);
    let step = (brush.spacing.max(0.05) * brush.uv_radius_px).max(0.5);
    let mut stamp_centers = Vec::new();
    if let Some(prev) = *prev_px {
        let delta = cur - prev;
        let len = delta.length();
        if len > 1e-6 {
            let mut d = if *spacing_remainder > 1e-6 {
                *spacing_remainder
            } else {
                step
            };
            while d <= len {
                stamp_centers.push(prev + delta * (d / len));
                d += step;
            }
            *spacing_remainder = (d - len).max(0.0);
        }
    } else {
        stamp_centers.push(cur);
        *spacing_remainder = step;
    }
    *prev_px = Some(cur);

    let radius = brush.uv_radius_px;
    let r_ceil = radius.ceil() as i32;
    let opacity = brush.opacity.clamp(0.0, 1.0);
    let flow = brush.flow.clamp(0.0, 1.0);
    let mut changed_cov: HashMap<u32, f32> = HashMap::new();

    for center in &stamp_centers {
        let min_x = (center.x.floor() as i32 - r_ceil).max(0);
        let max_x = (center.x.ceil() as i32 + r_ceil).min(width as i32 - 1);
        let min_y = (center.y.floor() as i32 - r_ceil).max(0);
        let max_y = (center.y.ceil() as i32 + r_ceil).min(height as i32 - 1);
        for py in min_y..=max_y {
            for px in min_x..=max_x {
                let dist = (Vec2::new(px as f32, py as f32) - *center).length();
                if dist > radius {
                    continue;
                }
                let falloff = brush_falloff(dist / radius, brush.hardness);
                if falloff <= 0.0 {
                    continue;
                }
                let tidx = (py as u32) * width + (px as u32);
                let stamp_alpha = flow * falloff;
                let entry = stroke_coverage.entry(tidx).or_insert(0.0);
                let next = (*entry).max((*entry + (1.0 - *entry) * stamp_alpha).min(opacity));
                if (next - *entry).abs() > 1e-6 || (*entry == 0.0 && next > 0.0) {
                    *entry = next;
                    changed_cov.insert(tidx, next);
                }
            }
        }
    }

    let dirty_tiles =
        commit_stroke_coverage_from_base(width, height, pre_layer, dst_layer, brush, &changed_cov)?;
    Ok(StrokeOutcome {
        stamps_applied: stamp_centers.len(),
        texels_touched: changed_cov.len(),
        dirty_tiles,
    })
}

pub(crate) fn commit_stroke_coverage_from_base(
    width: u32,
    height: u32,
    pre_layer: &Layer,
    dst_layer: &mut Layer,
    brush: &PaintBrush,
    coverage: &HashMap<u32, f32>,
) -> Result<Vec<DirtyTileRect>, PaintError> {
    if coverage.is_empty() {
        return Ok(Vec::new());
    }
    let mut dirty_coords: BTreeSet<(u32, u32)> = BTreeSet::new();

    if brush.paint_mask {
        let mask_val = if brush.erase {
            0.0_f32
        } else {
            brush
                .channels
                .values()
                .next()
                .map_or(1.0_f32, |v| v[0].clamp(0.0, 1.0))
        };
        let pre_mask = match &pre_layer.mask {
            Some(MaskGenerator::PaintMask(img)) => Some(img),
            _ => None,
        };
        let mask_img = match &mut dst_layer.mask {
            Some(MaskGenerator::PaintMask(existing)) => existing,
            _ => {
                dst_layer.mask = Some(MaskGenerator::PaintMask(Mask16TileImage::new_filled(
                    width,
                    height,
                    [65_535],
                )?));
                match dst_layer.mask.as_mut() {
                    Some(MaskGenerator::PaintMask(img)) => img,
                    _ => unreachable!(),
                }
            }
        };
        for (&tidx, &weight) in coverage {
            if weight <= 0.0 {
                continue;
            }
            let x = tidx % width;
            let y = tidx / width;
            let dst = pre_mask.map_or(1.0_f32, |img| u16_to_f32(img.get_pixel(x, y)[0]));
            let blended = dst * (1.0 - weight) + mask_val * weight;
            mask_img.set_pixel(x, y, [f32_to_u16(blended)]);
            dirty_coords.insert((x / TILE_SIZE, y / TILE_SIZE));
        }
    } else {
        let LayerKind::Paint {
            channels: pre_channels,
        } = &pre_layer.kind
        else {
            return Err(PaintError::InvalidLayer(
                "pre-stroke layer is not a paint layer".to_owned(),
            ));
        };
        let LayerKind::Paint { channels } = &mut dst_layer.kind else {
            return Err(PaintError::InvalidLayer(
                "target layer is not a paint layer".to_owned(),
            ));
        };
        if brush.erase {
            let erase_all = brush.channels.is_empty();
            for (ch, tile_img) in channels.iter_mut() {
                if !erase_all && !brush.channels.contains_key(ch) {
                    continue;
                }
                let Some(pre_img) = pre_channels.get(ch) else {
                    continue;
                };
                for (&tidx, &weight) in coverage {
                    if weight <= 0.0 {
                        continue;
                    }
                    let x = tidx % width;
                    let y = tidx / width;
                    let dst = pre_img.get_pixel(x, y).map(u16_to_f32);
                    if dst[3] <= 0.0 {
                        continue;
                    }
                    let out_a = (dst[3] * (1.0 - weight.clamp(0.0, 1.0))).clamp(0.0, 1.0);
                    tile_img.set_pixel(x, y, [dst[0], dst[1], dst[2], out_a].map(f32_to_u16));
                    dirty_coords.insert((x / TILE_SIZE, y / TILE_SIZE));
                }
            }
        } else {
            for (&ch, &color) in &brush.channels {
                let pre_img = pre_channels.get(&ch);
                let tile_img = match channels.get_mut(&ch) {
                    Some(existing) => existing,
                    None => {
                        channels.insert(ch, Rgba16TileImage::new_empty(width, height)?);
                        channels.get_mut(&ch).expect("inserted channel")
                    }
                };
                for (&tidx, &weight) in coverage {
                    if weight <= 0.0 {
                        continue;
                    }
                    let x = tidx % width;
                    let y = tidx / width;
                    let dst = pre_img.map_or([0.0; 4], |img| img.get_pixel(x, y).map(u16_to_f32));
                    let out_px = source_over(dst, color, weight);
                    tile_img.set_pixel(x, y, out_px.map(f32_to_u16));
                    dirty_coords.insert((x / TILE_SIZE, y / TILE_SIZE));
                }
            }
        }
    }

    let dirty_rects = dirty_coords
        .into_iter()
        .map(|(tx, ty)| {
            let x = tx * TILE_SIZE;
            let y = ty * TILE_SIZE;
            DirtyTileRect {
                tx,
                ty,
                x,
                y,
                width: (width.saturating_sub(x)).min(TILE_SIZE),
                height: (height.saturating_sub(y)).min(TILE_SIZE),
            }
        })
        .collect();
    Ok(dirty_rects)
}

/// Straight-alpha source-over of `color` at `weight` coverage onto `dst`.
pub(crate) fn source_over(dst: [f32; 4], color: [f32; 4], weight: f32) -> [f32; 4] {
    let src_a = (color[3] * weight).clamp(0.0, 1.0);
    let dst_a = dst[3].clamp(0.0, 1.0);
    let out_a = src_a + dst_a * (1.0 - src_a);
    if out_a <= 1e-6 {
        [dst[0], dst[1], dst[2], 0.0]
    } else {
        [
            ((color[0] * src_a + dst[0] * dst_a * (1.0 - src_a)) / out_a).clamp(0.0, 1.0),
            ((color[1] * src_a + dst[1] * dst_a * (1.0 - src_a)) / out_a).clamp(0.0, 1.0),
            ((color[2] * src_a + dst[2] * dst_a * (1.0 - src_a)) / out_a).clamp(0.0, 1.0),
            out_a,
        ]
    }
}

pub(crate) fn commit_stroke_coverage(
    width: u32,
    height: u32,
    layer: &mut Layer,
    brush: &PaintBrush,
    coverage: &HashMap<u32, f32>,
) -> Result<Vec<DirtyTileRect>, PaintError> {
    if coverage.is_empty() {
        return Ok(Vec::new());
    }

    let mut dirty_coords: BTreeSet<(u32, u32)> = BTreeSet::new();

    if brush.paint_mask {
        let mask_val = if brush.erase {
            0.0_f32
        } else {
            brush
                .channels
                .values()
                .next()
                .map_or(1.0_f32, |v| v[0].clamp(0.0, 1.0))
        };
        let mask_img = match &mut layer.mask {
            Some(MaskGenerator::PaintMask(existing)) => existing,
            _ => {
                layer.mask = Some(MaskGenerator::PaintMask(Mask16TileImage::new_filled(
                    width,
                    height,
                    [65_535],
                )?));
                match layer.mask.as_mut() {
                    Some(MaskGenerator::PaintMask(img)) => img,
                    _ => unreachable!(),
                }
            }
        };
        for (&tidx, &weight) in coverage {
            if weight <= 0.0 {
                continue;
            }
            let x = tidx % width;
            let y = tidx / width;
            let dst = u16_to_f32(mask_img.get_pixel(x, y)[0]);
            let blended = dst * (1.0 - weight) + mask_val * weight;
            mask_img.set_pixel(x, y, [f32_to_u16(blended)]);
            dirty_coords.insert((x / TILE_SIZE, y / TILE_SIZE));
        }
    } else {
        let LayerKind::Paint { channels } = &mut layer.kind else {
            return Err(PaintError::InvalidLayer(
                "target layer is not a paint layer".to_owned(),
            ));
        };
        if brush.erase {
            let erase_all = brush.channels.is_empty();
            for (ch, tile_img) in channels.iter_mut() {
                if !erase_all && !brush.channels.contains_key(ch) {
                    continue;
                }
                for (&tidx, &weight) in coverage {
                    if weight <= 0.0 {
                        continue;
                    }
                    let x = tidx % width;
                    let y = tidx / width;
                    let dst = tile_img.get_pixel(x, y).map(u16_to_f32);
                    if dst[3] <= 0.0 {
                        continue;
                    }
                    let out_a = (dst[3] * (1.0 - weight.clamp(0.0, 1.0))).clamp(0.0, 1.0);
                    tile_img.set_pixel(x, y, [dst[0], dst[1], dst[2], out_a].map(f32_to_u16));
                    dirty_coords.insert((x / TILE_SIZE, y / TILE_SIZE));
                }
            }
        } else {
            for (&ch, &color) in &brush.channels {
                let tile_img = match channels.get_mut(&ch) {
                    Some(existing) => existing,
                    None => {
                        channels.insert(ch, Rgba16TileImage::new_empty(width, height)?);
                        channels.get_mut(&ch).expect("inserted channel")
                    }
                };
                for (&tidx, &weight) in coverage {
                    if weight <= 0.0 {
                        continue;
                    }
                    let x = tidx % width;
                    let y = tidx / width;
                    let dst = tile_img.get_pixel(x, y).map(u16_to_f32);
                    let out_px = source_over(dst, color, weight);
                    tile_img.set_pixel(x, y, out_px.map(f32_to_u16));
                    dirty_coords.insert((x / TILE_SIZE, y / TILE_SIZE));
                }
            }
        }
    }

    let dirty_rects = dirty_coords
        .into_iter()
        .map(|(tx, ty)| {
            let x = tx * TILE_SIZE;
            let y = ty * TILE_SIZE;
            DirtyTileRect {
                tx,
                ty,
                x,
                y,
                width: (width.saturating_sub(x)).min(TILE_SIZE),
                height: (height.saturating_sub(y)).min(TILE_SIZE),
            }
        })
        .collect();
    Ok(dirty_rects)
}

fn resample_polyline_3d(points: &[Vec3], step: f32) -> Vec<Vec3> {
    let mut out = Vec::new();
    if points.is_empty() {
        return out;
    }
    out.push(points[0]);
    for pair in points.windows(2) {
        let a = pair[0];
        let b = pair[1];
        let delta = b - a;
        let len = delta.length();
        if len <= 1e-6 {
            continue;
        }
        let steps = (len / step).floor() as usize;
        for i in 1..=steps {
            let t = (i as f32 * step) / len;
            out.push(a + delta * t);
        }
        if (steps as f32 * step) < len - 1e-4 {
            out.push(b);
        }
    }
    out
}

fn resample_polyline_2d(points: &[Vec2], step: f32) -> Vec<Vec2> {
    let mut out = Vec::new();
    if points.is_empty() {
        return out;
    }
    out.push(points[0]);
    for pair in points.windows(2) {
        let a = pair[0];
        let b = pair[1];
        let delta = b - a;
        let len = delta.length();
        if len <= 1e-6 {
            continue;
        }
        let steps = (len / step).floor() as usize;
        for i in 1..=steps {
            let t = (i as f32 * step) / len;
            out.push(a + delta * t);
        }
        if (steps as f32 * step) < len - 1e-4 {
            out.push(b);
        }
    }
    out
}
