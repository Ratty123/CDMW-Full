//! UV-space G-buffer mapping texel coordinates to 3D surface samples and spatial lookup.

use crate::BakeError;
use crate::bvh::MeshBvh;
use cdmw_texel::MAX_TEXEL_DIMENSION;
use glam::{Vec2, Vec3};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct UvTexelSample {
    pub triangle_index: u32,
    pub material_index: u32,
    pub barycentric: [f32; 3],
    pub world_pos: [f32; 3],
    pub world_normal: [f32; 3],
    pub covered: bool,
}

impl Default for UvTexelSample {
    fn default() -> Self {
        Self {
            triangle_index: 0,
            material_index: 0,
            barycentric: [0.0; 3],
            world_pos: [0.0; 3],
            world_normal: [0.0, 0.0, 1.0],
            covered: false,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct UvSurfaceSample {
    pub texel_index: u32,
    pub triangle_index: u32,
    pub world_pos: [f32; 3],
    pub world_normal: [f32; 3],
}

#[derive(Debug, Clone)]
pub struct TexelSpatialIndex {
    cell_size: f32,
    buckets: HashMap<(i32, i32, i32), Vec<u32>>,
    covered_texels: Vec<u32>,
}

impl TexelSpatialIndex {
    #[must_use]
    pub fn build(samples: &[UvTexelSample], cell_size: f32) -> Self {
        Self::build_with_extras(samples, &[], cell_size)
    }

    #[must_use]
    pub fn build_with_extras(
        samples: &[UvTexelSample],
        extra_samples: &[UvSurfaceSample],
        cell_size: f32,
    ) -> Self {
        let cell = cell_size.max(1e-3);
        let mut buckets: HashMap<(i32, i32, i32), Vec<u32>> = HashMap::new();
        let mut covered_texels = Vec::new();
        for (idx, sample) in samples.iter().enumerate() {
            if !sample.covered {
                continue;
            }
            let pos = Vec3::from_array(sample.world_pos);
            if !pos.is_finite() {
                continue;
            }
            let sidx = idx as u32;
            covered_texels.push(sidx);
            let key = cell_key(pos, cell);
            buckets.entry(key).or_default().push(sidx);
        }
        let base_offset = samples.len();
        for (extra_idx, sample) in extra_samples.iter().enumerate() {
            let pos = Vec3::from_array(sample.world_pos);
            if !pos.is_finite() {
                continue;
            }
            let Some(sidx) = u32::try_from(base_offset.saturating_add(extra_idx)).ok() else {
                break;
            };
            covered_texels.push(sidx);
            let key = cell_key(pos, cell);
            buckets.entry(key).or_default().push(sidx);
        }
        Self {
            cell_size: cell,
            buckets,
            covered_texels,
        }
    }

    pub fn query_radius(&self, center: Vec3, radius: f32, out: &mut Vec<u32>) {
        out.clear();
        if radius <= 0.0 || self.covered_texels.is_empty() {
            return;
        }
        let r = Vec3::splat(radius);
        let min_c = cell_key(center - r, self.cell_size);
        let max_c = cell_key(center + r, self.cell_size);
        let dx = i64::from(max_c.0) - i64::from(min_c.0) + 1;
        let dy = i64::from(max_c.1) - i64::from(min_c.1) + 1;
        let dz = i64::from(max_c.2) - i64::from(min_c.2) + 1;
        let cell_count = dx.saturating_mul(dy).saturating_mul(dz);
        if cell_count > (self.buckets.len() as i64 * 2).max(4096) {
            out.extend_from_slice(&self.covered_texels);
            return;
        }
        for cz in min_c.2..=max_c.2 {
            for cy in min_c.1..=max_c.1 {
                for cx in min_c.0..=max_c.0 {
                    if let Some(list) = self.buckets.get(&(cx, cy, cz)) {
                        out.extend_from_slice(list);
                    }
                }
            }
        }
    }
}

#[inline]
fn cell_key(pos: Vec3, cell_size: f32) -> (i32, i32, i32) {
    (
        (pos.x / cell_size).floor() as i32,
        (pos.y / cell_size).floor() as i32,
        (pos.z / cell_size).floor() as i32,
    )
}

use crate::bvh::MeshTriangle;

#[derive(Debug, Clone)]
pub struct UvGBuffer {
    pub width: u32,
    pub height: u32,
    pub v_flip: bool,
    pub samples: Vec<UvTexelSample>,
    pub coverage_mask: Vec<bool>,
    pub extra_samples: Vec<UvSurfaceSample>,
    pub spatial_index: TexelSpatialIndex,
}

struct UvSampleAccumulator {
    width: u32,
    height: u32,
    samples: Vec<UvTexelSample>,
    coverage_mask: Vec<bool>,
    extra_samples: Vec<UvSurfaceSample>,
    dup_eps_sq: f32,
    max_extra: usize,
}

impl UvSampleAccumulator {
    fn record(&mut self, px: i32, py: i32, tri: &MeshTriangle, barycentric: [f32; 3]) {
        let pos = tri.v[0] * barycentric[0] + tri.v[1] * barycentric[1] + tri.v[2] * barycentric[2];
        if !pos.is_finite() {
            return;
        }
        let mut normal =
            tri.n[0] * barycentric[0] + tri.n[1] * barycentric[1] + tri.n[2] * barycentric[2];
        if normal.length_squared() <= 1e-12 {
            normal = tri.face_normal;
        } else {
            normal = normal.normalize();
        }
        let wx = px.rem_euclid(self.width as i32) as u32;
        let wy = py.rem_euclid(self.height as i32) as u32;
        let idx = (wy * self.width + wx) as usize;
        if !self.coverage_mask[idx] {
            self.coverage_mask[idx] = true;
            self.samples[idx] = UvTexelSample {
                triangle_index: tri.index,
                material_index: tri.material,
                barycentric,
                world_pos: pos.to_array(),
                world_normal: normal.to_array(),
                covered: true,
            };
            return;
        }
        let existing = &self.samples[idx];
        let existing_pos = Vec3::from_array(existing.world_pos);
        let existing_norm = Vec3::from_array(existing.world_normal);
        let distinct_surface = (pos - existing_pos).length_squared() > self.dup_eps_sq
            || normal.dot(existing_norm) < 0.7;
        if distinct_surface && self.extra_samples.len() < self.max_extra {
            self.extra_samples.push(UvSurfaceSample {
                texel_index: idx as u32,
                triangle_index: tri.index,
                world_pos: pos.to_array(),
                world_normal: normal.to_array(),
            });
        }
    }
}

impl UvGBuffer {
    pub fn build(bvh: &MeshBvh, width: u32, height: u32, v_flip: bool) -> Result<Self, BakeError> {
        if width == 0 || height == 0 || width > MAX_TEXEL_DIMENSION || height > MAX_TEXEL_DIMENSION
        {
            return Err(BakeError::InvalidDimensions { width, height });
        }
        let texel_count = (width as usize) * (height as usize);
        let (bmin, bmax) = bvh.bounds();
        let diag = (bmax - bmin).length().max(1e-3);
        let dup_eps = (diag * 1e-4).max(1e-5);
        let mut accum = UvSampleAccumulator {
            width,
            height,
            samples: vec![UvTexelSample::default(); texel_count],
            coverage_mask: vec![false; texel_count],
            extra_samples: Vec::new(),
            dup_eps_sq: dup_eps * dup_eps,
            max_extra: texel_count.saturating_mul(8),
        };

        let w_i = width as i32;
        let h_i = height as i32;
        for tri in bvh.triangles() {
            let centroid = (tri.uv[0] + tri.uv[1] + tri.uv[2]) / 3.0;
            let tile = Vec2::new(centroid.x.floor(), centroid.y.floor());
            let p0 = uv_to_pixel(tri.uv[0] - tile, width, height, v_flip);
            let p1 = uv_to_pixel(tri.uv[1] - tile, width, height, v_flip);
            let p2 = uv_to_pixel(tri.uv[2] - tile, width, height, v_flip);
            if !p0.is_finite() || !p1.is_finite() || !p2.is_finite() {
                continue;
            }
            let signed_area = edge_fn(p0, p1, p2);
            if signed_area.abs() <= 1e-6 {
                continue;
            }
            let min_x = (p0.x.min(p1.x).min(p2.x).floor() as i32).max(-w_i);
            let max_x = (p0.x.max(p1.x).max(p2.x).ceil() as i32).min(w_i.saturating_mul(2) - 1);
            let min_y = (p0.y.min(p1.y).min(p2.y).floor() as i32).max(-h_i);
            let max_y = (p0.y.max(p1.y).max(p2.y).ceil() as i32).min(h_i.saturating_mul(2) - 1);
            if min_x > max_x || min_y > max_y {
                continue;
            }

            let inv_area = 1.0 / signed_area;
            let mut rasterized_any = false;
            for py in min_y..=max_y {
                for px in min_x..=max_x {
                    let pt = Vec2::new(px as f32, py as f32);
                    let w0 = edge_fn(p1, p2, pt) * inv_area;
                    let w1 = edge_fn(p2, p0, pt) * inv_area;
                    let w2 = edge_fn(p0, p1, pt) * inv_area;
                    if w0 < -1e-4 || w1 < -1e-4 || w2 < -1e-4 {
                        continue;
                    }
                    let b0 = w0.max(0.0);
                    let b1 = w1.max(0.0);
                    let b2 = w2.max(0.0);
                    let sum = (b0 + b1 + b2).max(1e-8);
                    let bary = [b0 / sum, b1 / sum, b2 / sum];
                    accum.record(px, py, tri, bary);
                    rasterized_any = true;
                }
            }
            if !rasterized_any {
                let cpx = ((p0.x + p1.x + p2.x) / 3.0).round() as i32;
                let cpy = ((p0.y + p1.y + p2.y) / 3.0).round() as i32;
                accum.record(cpx, cpy, tri, [1.0 / 3.0; 3]);
            }
        }

        let spatial_index = TexelSpatialIndex::build_with_extras(
            &accum.samples,
            &accum.extra_samples,
            (diag / 16.0).max(1e-3),
        );

        Ok(Self {
            width,
            height,
            v_flip,
            samples: accum.samples,
            coverage_mask: accum.coverage_mask,
            extra_samples: accum.extra_samples,
            spatial_index,
        })
    }

    #[must_use]
    pub fn sample_at(&self, x: u32, y: u32) -> Option<&UvTexelSample> {
        if x < self.width && y < self.height {
            Some(&self.samples[(y * self.width + x) as usize])
        } else {
            None
        }
    }

    #[inline]
    #[must_use]
    pub fn surface_sample(&self, spatial_idx: u32) -> Option<UvSurfaceSample> {
        let idx = spatial_idx as usize;
        if idx < self.samples.len() {
            let s = &self.samples[idx];
            if s.covered {
                return Some(UvSurfaceSample {
                    texel_index: spatial_idx,
                    triangle_index: s.triangle_index,
                    world_pos: s.world_pos,
                    world_normal: s.world_normal,
                });
            }
            None
        } else {
            self.extra_samples.get(idx - self.samples.len()).copied()
        }
    }

    #[must_use]
    pub fn covered_texel_count(&self) -> usize {
        self.coverage_mask.iter().filter(|&&c| c).count()
    }
}

#[inline]
fn uv_to_pixel(uv: Vec2, width: u32, height: u32, v_flip: bool) -> Vec2 {
    let v = if v_flip { 1.0 - uv.y } else { uv.y };
    Vec2::new(uv.x * width as f32 - 0.5, v * height as f32 - 0.5)
}

#[inline]
fn edge_fn(a: Vec2, b: Vec2, p: Vec2) -> f32 {
    (p.x - a.x) * (b.y - a.y) - (p.y - a.y) * (b.x - a.x)
}
