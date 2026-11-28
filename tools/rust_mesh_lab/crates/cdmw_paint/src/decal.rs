//! Custom PNG decals and stencils projected onto the mesh from the view.
//!
//! A decal is an RGBA image placed where the cursor ray hits the surface, facing the
//! camera (a screen-aligned box projector), with a world size, a rotation about the
//! view axis and an optional aspect-ratio lock. Only texels the camera sees on front
//! faces receive it, so a stamp never prints through to the back of the mesh, and the
//! projector's depth is limited to the decal's own size.
//!
//! - **Decal** paints the image's colours into Base Color, with its alpha; the brush's
//!   other enabled channels (roughness, metalness, ...) take the same alpha as a mask.
//! - **Stencil** uses the image (luminance times alpha) only as a mask for the brush's
//!   own channels, layer mask or eraser.

use crate::PaintError;
use crate::brush::{PaintBrush, StrokeOutcome, commit_stroke_coverage, source_over};
use crate::camera::{PaintCamera, is_point_visible_from_camera};
use cdmw_bake::{MeshBvh, UvGBuffer};
use cdmw_texel::Layer;
use cdmw_texel::{
    ChannelId, DirtyTileRect, LayerKind, Rgba16TileImage, TILE_SIZE, f32_to_u16, u16_to_f32,
};
use glam::{Quat, Vec3};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeSet, HashMap};

/// Largest decal image side accepted (pixels).
pub const MAX_DECAL_DIMENSION: u32 = 4096;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DecalMode {
    #[default]
    Decal,
    Stencil,
}

/// A straight-alpha RGBA8 decal or stencil image.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DecalImage {
    width: u32,
    height: u32,
    rgba: Vec<u8>,
}

impl DecalImage {
    pub fn new(width: u32, height: u32, rgba: Vec<u8>) -> Result<Self, PaintError> {
        if width == 0 || height == 0 || width > MAX_DECAL_DIMENSION || height > MAX_DECAL_DIMENSION
        {
            return Err(PaintError::InvalidBrush(format!(
                "decal must be 1 to {MAX_DECAL_DIMENSION} pixels a side, got {width}x{height}"
            )));
        }
        let expected = (width as usize) * (height as usize) * 4;
        if rgba.len() != expected {
            return Err(PaintError::InvalidBrush(format!(
                "decal pixels: expected {expected} bytes, got {}",
                rgba.len()
            )));
        }
        Ok(Self {
            width,
            height,
            rgba,
        })
    }

    #[must_use]
    pub fn width(&self) -> u32 {
        self.width
    }

    #[must_use]
    pub fn height(&self) -> u32 {
        self.height
    }

    /// Height over width of the image.
    #[must_use]
    pub fn aspect(&self) -> f32 {
        self.height as f32 / self.width as f32
    }

    fn texel(&self, x: u32, y: u32) -> [f32; 4] {
        let off = ((y * self.width + x) * 4) as usize;
        [
            f32::from(self.rgba[off]) / 255.0,
            f32::from(self.rgba[off + 1]) / 255.0,
            f32::from(self.rgba[off + 2]) / 255.0,
            f32::from(self.rgba[off + 3]) / 255.0,
        ]
    }

    /// Bilinear sample at (u, v) in 0..=1, v down the image; colour is weighted by alpha
    /// so transparent pixels do not bleed their colour into the edge.
    #[must_use]
    pub fn sample(&self, u: f32, v: f32) -> [f32; 4] {
        let fx = (u * self.width as f32 - 0.5).clamp(0.0, (self.width - 1) as f32);
        let fy = (v * self.height as f32 - 0.5).clamp(0.0, (self.height - 1) as f32);
        let x0 = fx.floor() as u32;
        let y0 = fy.floor() as u32;
        let x1 = (x0 + 1).min(self.width - 1);
        let y1 = (y0 + 1).min(self.height - 1);
        let tx = fx - x0 as f32;
        let ty = fy - y0 as f32;
        let mut premul = [0.0_f32; 4];
        for (x, y, w) in [
            (x0, y0, (1.0 - tx) * (1.0 - ty)),
            (x1, y0, tx * (1.0 - ty)),
            (x0, y1, (1.0 - tx) * ty),
            (x1, y1, tx * ty),
        ] {
            let p = self.texel(x, y);
            premul[0] += p[0] * p[3] * w;
            premul[1] += p[1] * p[3] * w;
            premul[2] += p[2] * p[3] * w;
            premul[3] += p[3] * w;
        }
        if premul[3] <= 1e-6 {
            return [0.0; 4];
        }
        [
            premul[0] / premul[3],
            premul[1] / premul[3],
            premul[2] / premul[3],
            premul[3],
        ]
    }
}

/// Where and how a decal lands.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct DecalPlacement {
    /// The decal's width on the surface, in world units.
    pub world_size: f32,
    /// Turn about the view axis, in radians (counter-clockwise on screen).
    pub rotation: f32,
    /// Keep the image's height-to-width ratio; off, the decal is square.
    pub aspect_lock: bool,
    pub opacity: f32,
    pub mode: DecalMode,
}

impl Default for DecalPlacement {
    fn default() -> Self {
        Self {
            world_size: 0.25,
            rotation: 0.0,
            aspect_lock: true,
            opacity: 1.0,
            mode: DecalMode::Decal,
        }
    }
}

/// The projector frame of a decal: centre, half extents and screen-aligned axes.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct DecalFrame {
    pub center: Vec3,
    pub right: Vec3,
    pub up: Vec3,
    pub forward: Vec3,
    pub half_width: f32,
    pub half_height: f32,
}

impl DecalFrame {
    #[must_use]
    pub fn new(
        camera: &PaintCamera,
        center: Vec3,
        placement: &DecalPlacement,
        aspect: f32,
    ) -> Self {
        let eye = Vec3::from_array(camera.eye);
        let target = Vec3::from_array(camera.target);
        let forward = (target - eye).normalize_or(Vec3::NEG_Z);
        let up_hint = Vec3::from_array(camera.up).normalize_or(Vec3::Y);
        let right = forward.cross(up_hint).normalize_or(Vec3::X);
        let cam_up = right.cross(forward).normalize_or(Vec3::Y);
        // Counter-clockwise on screen: the view looks down `forward`, so turn about -forward.
        let turn = Quat::from_axis_angle(-forward, placement.rotation);
        let half_width = (placement.world_size * 0.5).max(1e-6);
        let ratio = if placement.aspect_lock {
            aspect.max(1e-3)
        } else {
            1.0
        };
        Self {
            center,
            right: turn * right,
            up: turn * cam_up,
            forward,
            half_width,
            half_height: half_width * ratio,
        }
    }

    /// The image (u, v) a surface point maps to, or None outside the decal's box.
    #[must_use]
    pub fn image_uv(&self, point: Vec3) -> Option<(f32, f32)> {
        let local = point - self.center;
        let depth = local.dot(self.forward).abs();
        if depth > self.half_width.max(self.half_height) {
            return None;
        }
        let u = local.dot(self.right) / (2.0 * self.half_width) + 0.5;
        let v = 0.5 - local.dot(self.up) / (2.0 * self.half_height);
        ((0.0..=1.0).contains(&u) && (0.0..=1.0).contains(&v)).then_some((u, v))
    }

    #[must_use]
    pub fn reach(&self) -> f32 {
        let half_diag =
            (self.half_width * self.half_width + self.half_height * self.half_height).sqrt();
        (half_diag * half_diag + self.half_width.max(self.half_height).powi(2)).sqrt()
    }
}

fn srgb_to_linear_u8(c: f32) -> f32 {
    if c <= 0.04045 {
        c / 12.92
    } else {
        ((c + 0.055) / 1.055).powf(2.4)
    }
}

fn luminance(rgb: [f32; 3]) -> f32 {
    0.2126 * srgb_to_linear_u8(rgb[0])
        + 0.7152 * srgb_to_linear_u8(rgb[1])
        + 0.0722 * srgb_to_linear_u8(rgb[2])
}

/// Stamp `decal` where the ray through `screen_point` hits the mesh.
pub fn apply_3d_decal(
    camera: &PaintCamera,
    bvh: &MeshBvh,
    gbuffer: &UvGBuffer,
    layer: &mut Layer,
    brush: &PaintBrush,
    decal: &DecalImage,
    placement: &DecalPlacement,
    screen_point: [f32; 2],
) -> Result<StrokeOutcome, PaintError> {
    let nothing = || StrokeOutcome {
        stamps_applied: 0,
        texels_touched: 0,
        dirty_tiles: Vec::new(),
    };
    if placement.world_size.is_nan() || placement.world_size <= 0.0 {
        return Err(PaintError::InvalidBrush(
            "decal size must be positive".to_owned(),
        ));
    }
    let (origin, dir) = camera.screen_to_ray(screen_point[0], screen_point[1]);
    if dir.length_squared() <= 1e-12 {
        return Ok(nothing());
    }
    let Some(hit) = bvh.raycast(origin, dir, camera.near.max(1e-4), camera.far) else {
        return Ok(nothing());
    };
    let frame = DecalFrame::new(camera, hit.position, placement, decal.aspect());
    let opacity = placement.opacity.clamp(0.0, 1.0);

    let mut candidates = Vec::new();
    gbuffer
        .spatial_index
        .query_radius(frame.center, frame.reach(), &mut candidates);
    // Per texel: the decal's colour and coverage (the strongest sample wins when several
    // surfaces share a texel).
    let mut texels: HashMap<u32, [f32; 4]> = HashMap::new();
    for &sidx in &candidates {
        let Some(sample) = gbuffer.surface_sample(sidx) else {
            continue;
        };
        let pos = Vec3::from_array(sample.world_pos);
        let Some((u, v)) = frame.image_uv(pos) else {
            continue;
        };
        // Always front faces only: a decal must not print through to the back.
        if !is_point_visible_from_camera(
            camera,
            bvh,
            pos,
            Vec3::from_array(sample.world_normal),
            sample.triangle_index,
            true,
            brush.occlusion_cull,
        ) {
            continue;
        }
        let px = decal.sample(u, v);
        let weight = match placement.mode {
            DecalMode::Decal => px[3],
            DecalMode::Stencil => luminance([px[0], px[1], px[2]]) * px[3],
        } * opacity;
        if weight <= 0.0 {
            continue;
        }
        let entry = texels.entry(sample.texel_index).or_insert([0.0; 4]);
        if weight > entry[3] {
            *entry = [px[0], px[1], px[2], weight];
        }
    }
    if texels.is_empty() {
        return Ok(StrokeOutcome {
            stamps_applied: 1,
            texels_touched: 0,
            dirty_tiles: Vec::new(),
        });
    }

    let coverage: HashMap<u32, f32> = texels.iter().map(|(&t, px)| (t, px[3])).collect();
    let colour_decal = placement.mode == DecalMode::Decal && !brush.paint_mask && !brush.erase;
    let mut dirty: BTreeSet<(u32, u32)> = BTreeSet::new();
    if colour_decal {
        // The brush's other channels take the decal's alpha as their mask.
        let mut others = brush.clone();
        others.channels.remove(&ChannelId::BaseColor);
        if !others.channels.is_empty() {
            for rect in
                commit_stroke_coverage(gbuffer.width, gbuffer.height, layer, &others, &coverage)?
            {
                dirty.insert((rect.tx, rect.ty));
            }
        }
        let LayerKind::Paint { channels } = &mut layer.kind else {
            return Err(PaintError::InvalidLayer(
                "target layer is not a paint layer".to_owned(),
            ));
        };
        let image = match channels.get_mut(&ChannelId::BaseColor) {
            Some(existing) => existing,
            None => {
                channels.insert(
                    ChannelId::BaseColor,
                    Rgba16TileImage::new_empty(gbuffer.width, gbuffer.height)?,
                );
                channels
                    .get_mut(&ChannelId::BaseColor)
                    .expect("inserted channel")
            }
        };
        for (&tidx, px) in &texels {
            let x = tidx % gbuffer.width;
            let y = tidx / gbuffer.width;
            let dst = image.get_pixel(x, y).map(u16_to_f32);
            let out = source_over(dst, [px[0], px[1], px[2], 1.0], px[3]);
            image.set_pixel(x, y, out.map(f32_to_u16));
            dirty.insert((x / TILE_SIZE, y / TILE_SIZE));
        }
    } else {
        for rect in commit_stroke_coverage(gbuffer.width, gbuffer.height, layer, brush, &coverage)?
        {
            dirty.insert((rect.tx, rect.ty));
        }
    }

    let dirty_tiles = dirty
        .into_iter()
        .map(|(tx, ty)| {
            let x = tx * TILE_SIZE;
            let y = ty * TILE_SIZE;
            DirtyTileRect {
                tx,
                ty,
                x,
                y,
                width: gbuffer.width.saturating_sub(x).min(TILE_SIZE),
                height: gbuffer.height.saturating_sub(y).min(TILE_SIZE),
            }
        })
        .collect();
    Ok(StrokeOutcome {
        stamps_applied: 1,
        texels_touched: texels.len(),
        dirty_tiles,
    })
}

#[cfg(test)]
mod tests {
    use super::luminance;

    #[test]
    fn decal_luminance_linearizes_srgb_midtones() {
        // Mid-grey sRGB ~0.5 has ~0.214 linear luminance, NOT 0.5.
        let lum = luminance([0.5, 0.5, 0.5]);
        assert!((lum - 0.214_041_14).abs() < 1e-4, "lum={lum}");
        assert!((luminance([1.0, 1.0, 1.0]) - 1.0).abs() < 1e-5);
        assert_eq!(luminance([0.0, 0.0, 0.0]), 0.0);
    }
}
