//! UV-space G-buffer mapping texel coordinates to 3D surface samples and spatial lookup.

use crate::BakeError;
use crate::bvh::MeshBvh;
use cdmw_texel::MAX_TEXEL_DIMENSION;
use glam::{Vec2, Vec3};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap};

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

/// Sub-texel precision of the overlap fill rule: vertices snap to 1/256 texel.
pub const UV_OVERLAP_SUBTEXEL_BITS: u32 = 8;
/// Winding bit of a texel claimed by a triangle laid out counter-clockwise in texel space.
pub const UV_WINDING_FRONT: u8 = 1;
/// Winding bit of a texel claimed by a mirrored (clockwise) triangle.
pub const UV_WINDING_MIRRORED: u8 = 2;

/// Overlap highlight colours (see `UvGBuffer::overlap_highlight_rgba8`).
pub const UV_OVERLAP_EMPTY_RGBA: [u8; 4] = [24, 26, 30, 255];
pub const UV_OVERLAP_SINGLE_RGBA: [u8; 4] = [104, 108, 116, 255];
pub const UV_OVERLAP_STACKED_RGBA: [u8; 4] = [255, 86, 48, 255];
pub const UV_OVERLAP_MIRRORED_RGBA: [u8; 4] = [236, 72, 236, 255];

/// Overlap totals for the texels the triangles of one material claim.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct UvMaterialOverlap {
    pub claimed_texels: u64,
    pub overlap_texels: u64,
}

impl UvMaterialOverlap {
    /// Share of this material's texels that more than one triangle claims (0..=1).
    #[must_use]
    pub fn overlap_fraction(&self) -> f32 {
        if self.claimed_texels == 0 {
            0.0
        } else {
            self.overlap_texels as f32 / self.claimed_texels as f32
        }
    }
}

/// Where the UV layout lays triangles over each other.
///
/// Every texel centre is claimed by the triangles that contain it under an exact
/// top-left fill rule, so triangles that only share an edge or a vertex never both
/// claim a texel. A texel claimed twice or more is an overlap: painting it paints
/// every surface that uses it. A mirrored overlap has claims of both windings, the
/// usual mirrored-island layout. Per-material totals follow the first two distinct
/// materials claiming a texel; a third material on the same texel is not counted.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct UvOverlapStats {
    pub claimed_texels: u64,
    pub overlap_texels: u64,
    pub mirrored_texels: u64,
    pub max_claims: u8,
    pub per_material: BTreeMap<u32, UvMaterialOverlap>,
}

impl UvOverlapStats {
    /// Share of claimed texels that more than one triangle claims (0..=1).
    #[must_use]
    pub fn overlap_fraction(&self) -> f32 {
        if self.claimed_texels == 0 {
            0.0
        } else {
            self.overlap_texels as f32 / self.claimed_texels as f32
        }
    }

    #[must_use]
    pub fn has_overlap(&self) -> bool {
        self.overlap_texels > 0
    }
}

#[derive(Debug, Clone)]
pub struct UvGBuffer {
    pub width: u32,
    pub height: u32,
    pub v_flip: bool,
    pub samples: Vec<UvTexelSample>,
    pub coverage_mask: Vec<bool>,
    pub extra_samples: Vec<UvSurfaceSample>,
    pub spatial_index: TexelSpatialIndex,
    /// Triangles claiming each texel centre under the exact fill rule (saturating).
    pub overlap_counts: Vec<u8>,
    /// `UV_WINDING_FRONT` / `UV_WINDING_MIRRORED` bits of the claims on each texel.
    pub overlap_windings: Vec<u8>,
    pub overlap: UvOverlapStats,
}

const NO_MATERIAL: u32 = u32::MAX;

/// Per-texel claim bookkeeping filled during the coverage raster.
struct UvClaimAccumulator {
    counts: Vec<u8>,
    windings: Vec<u8>,
    first_material: Vec<u32>,
    second_material: Vec<u32>,
}

impl UvClaimAccumulator {
    fn new(texel_count: usize) -> Self {
        Self {
            counts: vec![0; texel_count],
            windings: vec![0; texel_count],
            first_material: vec![NO_MATERIAL; texel_count],
            second_material: vec![NO_MATERIAL; texel_count],
        }
    }

    fn claim(&mut self, idx: usize, material: u32, winding: u8) {
        self.counts[idx] = self.counts[idx].saturating_add(1);
        self.windings[idx] |= winding;
        let first = self.first_material[idx];
        if first == NO_MATERIAL {
            self.first_material[idx] = material;
        } else if first != material && self.second_material[idx] == NO_MATERIAL {
            self.second_material[idx] = material;
        }
    }

    fn finish(self) -> (Vec<u8>, Vec<u8>, UvOverlapStats) {
        let mut stats = UvOverlapStats::default();
        for idx in 0..self.counts.len() {
            let count = self.counts[idx];
            if count == 0 {
                continue;
            }
            let overlapped = count >= 2;
            stats.claimed_texels += 1;
            stats.max_claims = stats.max_claims.max(count);
            if overlapped {
                stats.overlap_texels += 1;
                if self.windings[idx] == UV_WINDING_FRONT | UV_WINDING_MIRRORED {
                    stats.mirrored_texels += 1;
                }
            }
            for material in [self.first_material[idx], self.second_material[idx]] {
                if material == NO_MATERIAL {
                    continue;
                }
                let entry = stats.per_material.entry(material).or_default();
                entry.claimed_texels += 1;
                if overlapped {
                    entry.overlap_texels += 1;
                }
            }
        }
        (self.counts, self.windings, stats)
    }
}

/// A texel-space vertex snapped to the overlap fill rule's fixed-point grid.
#[inline]
fn snap_subtexel(p: Vec2) -> (i64, i64) {
    let scale = (1_u32 << UV_OVERLAP_SUBTEXEL_BITS) as f32;
    ((p.x * scale).round() as i64, (p.y * scale).round() as i64)
}

#[inline]
fn edge_fixed(a: (i64, i64), b: (i64, i64), p: (i64, i64)) -> i64 {
    (p.0 - a.0) * (b.1 - a.1) - (p.1 - a.1) * (b.0 - a.0)
}

/// Whether a texel centre lying exactly on edge `a -> b` belongs to the triangle on its
/// positive side. Equivalent to nudging the point by (-1, -epsilon), so of the triangles
/// sharing an edge or a vertex exactly one takes the point.
#[inline]
fn edge_owns_boundary(a: (i64, i64), b: (i64, i64)) -> bool {
    let dx = b.0 - a.0;
    let dy = b.1 - a.1;
    dy < 0 || (dy == 0 && dx > 0)
}

#[inline]
fn fill_rule_inside(e: i64, a: (i64, i64), b: (i64, i64)) -> bool {
    e > 0 || (e == 0 && edge_owns_boundary(a, b))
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
        let mut claims = UvClaimAccumulator::new(texel_count);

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

            // The overlap claim uses exact fixed-point edges in the same pass, oriented
            // counter-clockwise; a clockwise triangle is a mirrored claim.
            let q0 = snap_subtexel(p0);
            let (mut q1, mut q2) = (snap_subtexel(p1), snap_subtexel(p2));
            let fixed_area = edge_fixed(q0, q1, q2);
            let winding = if fixed_area < 0 {
                std::mem::swap(&mut q1, &mut q2);
                UV_WINDING_MIRRORED
            } else {
                UV_WINDING_FRONT
            };
            let claims_texels = fixed_area != 0;

            let inv_area = 1.0 / signed_area;
            let mut rasterized_any = false;
            for py in min_y..=max_y {
                for px in min_x..=max_x {
                    if claims_texels {
                        let pq = (
                            i64::from(px) << UV_OVERLAP_SUBTEXEL_BITS,
                            i64::from(py) << UV_OVERLAP_SUBTEXEL_BITS,
                        );
                        if fill_rule_inside(edge_fixed(q1, q2, pq), q1, q2)
                            && fill_rule_inside(edge_fixed(q2, q0, pq), q2, q0)
                            && fill_rule_inside(edge_fixed(q0, q1, pq), q0, q1)
                        {
                            let wx = px.rem_euclid(w_i) as usize;
                            let wy = py.rem_euclid(h_i) as usize;
                            claims.claim(wy * width as usize + wx, tri.material, winding);
                        }
                    }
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

        let (overlap_counts, overlap_windings, overlap) = claims.finish();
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
            overlap_counts,
            overlap_windings,
            overlap,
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

    /// Triangles claiming texel (x, y) under the overlap fill rule.
    #[must_use]
    pub fn overlap_count(&self, x: u32, y: u32) -> u8 {
        if x < self.width && y < self.height {
            self.overlap_counts[(y * self.width + x) as usize]
        } else {
            0
        }
    }

    /// Texels more than one triangle claims, row-major.
    #[must_use]
    pub fn overlap_mask(&self) -> Vec<bool> {
        self.overlap_counts.iter().map(|&c| c >= 2).collect()
    }

    /// An RGBA8 picture of the overlap: dark where no triangle claims the texel,
    /// grey where one does, orange-red where triangles stack and magenta where a
    /// mirrored triangle shares the texel.
    #[must_use]
    pub fn overlap_highlight_rgba8(&self) -> Vec<u8> {
        let mut out = Vec::with_capacity(self.overlap_counts.len() * 4);
        for (idx, &count) in self.overlap_counts.iter().enumerate() {
            let rgba = if count >= 2 {
                if self.overlap_windings[idx] == UV_WINDING_FRONT | UV_WINDING_MIRRORED {
                    UV_OVERLAP_MIRRORED_RGBA
                } else {
                    UV_OVERLAP_STACKED_RGBA
                }
            } else if count == 1 || self.coverage_mask[idx] {
                UV_OVERLAP_SINGLE_RGBA
            } else {
                UV_OVERLAP_EMPTY_RGBA
            };
            out.extend_from_slice(&rgba);
        }
        out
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

#[cfg(test)]
mod overlap_tests {
    //! The fixtures here are mirrored in `tests/test_uv_overlap.py`: both sides must
    //! report the same numbers for the same layouts.
    use super::*;
    use cdmw_mesh::DrawSnapshot;

    /// One island per entry: (uvs, triangle indices into those uvs, material).
    type Island = (Vec<[f32; 2]>, Vec<[u32; 3]>, u32);

    fn snapshot(islands: &[Island]) -> DrawSnapshot {
        let mut positions = Vec::new();
        let mut uvs = Vec::new();
        let mut indices = Vec::new();
        let mut materials = Vec::new();
        for (island_index, (island_uvs, tris, material)) in islands.iter().enumerate() {
            let base = positions.len() as u32;
            let offset = island_index as f32 * 3.0;
            for uv in island_uvs {
                positions.push([uv[0] + offset, uv[1], 0.0]);
                uvs.push(*uv);
            }
            for tri in tris {
                indices.extend(tri.iter().map(|i| base + i));
                materials.push(*material);
            }
        }
        DrawSnapshot {
            mesh_identity: 9,
            draw_revision: 1,
            topology_generation: 1,
            normals: vec![[0.0, 0.0, 1.0]; positions.len()],
            positions,
            uvs,
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            indices,
            triangle_materials: materials,
            selected_vertices: Vec::new(),
            fingerprint: "uv-overlap".to_owned(),
        }
    }

    fn build(islands: &[Island], size: u32) -> UvGBuffer {
        let bvh = MeshBvh::build(&snapshot(islands)).expect("bvh");
        UvGBuffer::build(&bvh, size, size, false).expect("gbuffer")
    }

    /// A quad whose corners and diagonal fall exactly on texel centres at 16x16.
    fn quad(lo: f32, hi: f32, material: u32, mirrored: bool) -> Island {
        let uvs = vec![[lo, lo], [hi, lo], [hi, hi], [lo, hi]];
        let tris = if mirrored {
            vec![[0, 2, 1], [0, 3, 2]]
        } else {
            vec![[0, 1, 2], [0, 2, 3]]
        };
        (uvs, tris, material)
    }

    /// Four triangles fanned around a centre vertex that sits on a texel centre.
    fn fan() -> Island {
        let c = 8.5 / 16.0;
        let lo = 2.5 / 16.0;
        let hi = 13.5 / 16.0;
        let uvs = vec![[c, c], [lo, lo], [hi, lo], [hi, hi], [lo, hi]];
        (uvs, vec![[0, 1, 2], [0, 2, 3], [0, 3, 4], [0, 4, 1]], 0)
    }

    /// A quad across the u = 1 seam: its two triangles land in different UV tiles.
    fn seam_quad() -> Island {
        let uvs = vec![[0.75, 0.25], [1.25, 0.25], [1.25, 0.75], [0.75, 0.75]];
        (uvs, vec![[0, 1, 2], [0, 2, 3]], 0)
    }

    const LO: f32 = 2.5 / 16.0;
    const HI: f32 = 13.5 / 16.0;

    #[test]
    fn triangles_sharing_edges_and_vertices_never_overlap() {
        for (name, island) in [
            ("quad", quad(LO, HI, 0, false)),
            ("fan", fan()),
            ("seam", seam_quad()),
        ] {
            let g = build(&[island], 16);
            assert!(g.overlap.claimed_texels > 0, "{name}");
            assert_eq!(g.overlap.overlap_texels, 0, "{name}: {:?}", g.overlap);
            assert_eq!(g.overlap.max_claims, 1, "{name}");
        }
        // The quad spans texel centres 2..13 half-open (the fill rule leaves the far
        // edges to a neighbour), so 11 x 11 texels, each claimed once.
        let g = build(&[quad(LO, HI, 0, false)], 16);
        assert_eq!(g.overlap.claimed_texels, 11 * 11);
    }

    #[test]
    fn mirrored_island_overlaps_with_both_windings() {
        let g = build(&[quad(LO, HI, 0, false), quad(LO, HI, 0, true)], 16);
        assert_eq!(g.overlap.claimed_texels, 121);
        assert_eq!(g.overlap.overlap_texels, 121);
        assert_eq!(g.overlap.mirrored_texels, 121);
        assert_eq!(g.overlap.max_claims, 2);
        assert!((g.overlap.overlap_fraction() - 1.0).abs() < 1e-6);
        assert_eq!(g.overlap_count(5, 5), 2);
        let rgba = g.overlap_highlight_rgba8();
        let at = |x: usize, y: usize| &rgba[(y * 16 + x) * 4..(y * 16 + x) * 4 + 4];
        assert_eq!(at(5, 5), UV_OVERLAP_MIRRORED_RGBA);
        assert_eq!(at(0, 0), UV_OVERLAP_EMPTY_RGBA);
    }

    #[test]
    fn stacked_island_overlaps_without_mirroring_and_counts_per_material() {
        let inner_hi = 7.5 / 16.0;
        let g = build(&[quad(LO, HI, 0, false), quad(LO, inner_hi, 1, false)], 16);
        // The second quad claims texel centres 2..7: 5 x 5 texels, all on the first quad.
        assert_eq!(g.overlap.claimed_texels, 121);
        assert_eq!(g.overlap.overlap_texels, 25);
        assert_eq!(g.overlap.mirrored_texels, 0);
        let m0 = g.overlap.per_material[&0];
        let m1 = g.overlap.per_material[&1];
        assert_eq!((m0.claimed_texels, m0.overlap_texels), (121, 25));
        assert_eq!((m1.claimed_texels, m1.overlap_texels), (25, 25));
        assert!((m1.overlap_fraction() - 1.0).abs() < 1e-6);
        let rgba = g.overlap_highlight_rgba8();
        let at = |x: usize, y: usize| &rgba[(y * 16 + x) * 4..(y * 16 + x) * 4 + 4];
        assert_eq!(at(3, 3), UV_OVERLAP_STACKED_RGBA);
        assert_eq!(at(10, 10), UV_OVERLAP_SINGLE_RGBA);
        assert_eq!(g.overlap_mask().iter().filter(|&&m| m).count(), 25);
    }

    #[test]
    fn disjoint_islands_report_no_overlap_at_higher_resolution() {
        let g = build(
            &[quad(0.05, 0.45, 0, false), quad(0.55, 0.95, 0, false)],
            64,
        );
        assert!(g.overlap.claimed_texels > 0);
        assert_eq!(g.overlap.overlap_texels, 0);
    }
}
