//! Deterministic multi-core mesh-map baking (AO, curvature, world normal, position).

use crate::BakeError;
use crate::bvh::MeshBvh;
use crate::uv_gbuffer::UvGBuffer;
use cdmw_mesh::DrawSnapshot;
use cdmw_texel::{
    BakedMeshMaps, Mask16TileImage, Rgba16TileImage, TILE_PIXELS, TILE_SIZE, dilate_rgba16,
    f32_to_u16, u16_to_f32,
};
use glam::Vec3;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::f32::consts::TAU;
use std::sync::Arc;

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct BakeConfig {
    pub width: u32,
    pub height: u32,
    pub ao_samples: u32,
    pub ao_max_distance: f32,
    pub dilation_radius: u32,
    pub v_flip: bool,
}

impl Default for BakeConfig {
    fn default() -> Self {
        Self {
            width: 512,
            height: 512,
            ao_samples: 16,
            ao_max_distance: 1.5,
            dilation_radius: 8,
            v_flip: false,
        }
    }
}

pub fn bake_mesh_maps(
    snapshot: &DrawSnapshot,
    config: &BakeConfig,
) -> Result<(UvGBuffer, MeshBvh, BakedMeshMaps), BakeError> {
    let bvh = MeshBvh::build(snapshot)?;
    let gbuffer = UvGBuffer::build(&bvh, config.width, config.height, config.v_flip)?;
    let (bmin, bmax) = bvh.bounds();
    let extent = (bmax - bmin).max(Vec3::splat(1e-5));
    let ray_bias = extent.length() * 1e-4 + 1e-5;
    let vertex_curvature = compute_vertex_curvature(snapshot);

    let mut ao = Mask16TileImage::new_filled(config.width, config.height, [65_535])?;
    let mut curvature = Mask16TileImage::new_filled(config.width, config.height, [32_768])?;
    let mut world_normal = Rgba16TileImage::new_filled(
        config.width,
        config.height,
        [32_768, 32_768, 65_535, 65_535],
    )?;
    let mut position = Rgba16TileImage::new_filled(config.width, config.height, [0, 0, 0, 65_535])?;

    let coords = world_normal.all_tile_coords();
    let workers = std::thread::available_parallelism()
        .map_or(1, |n| n.get())
        .min(coords.len())
        .max(1);
    let chunk_size = coords.len().div_ceil(workers);

    struct BakedTileChunk {
        tx: u32,
        ty: u32,
        ao: Vec<[u16; 1]>,
        curvature: Vec<[u16; 1]>,
        world_normal: Vec<[u16; 4]>,
        position: Vec<[u16; 4]>,
    }

    let baked_chunks: Vec<Vec<BakedTileChunk>> = std::thread::scope(|scope| {
        let mut handles = Vec::with_capacity(workers);
        for chunk in coords.chunks(chunk_size) {
            let bvh_ref = &bvh;
            let gb_ref = &gbuffer;
            let curv_ref = &vertex_curvature;
            handles.push(scope.spawn(move || {
                let mut local = Vec::with_capacity(chunk.len());
                for &(tx, ty) in chunk {
                    let mut ao_tile = vec![[65_535_u16]; TILE_PIXELS];
                    let mut curv_tile = vec![[32_768_u16]; TILE_PIXELS];
                    let mut wn_tile = vec![[32_768_u16, 32_768, 65_535, 65_535]; TILE_PIXELS];
                    let mut pos_tile = vec![[0_u16, 0, 0, 65_535]; TILE_PIXELS];

                    let x0 = tx * TILE_SIZE;
                    let y0 = ty * TILE_SIZE;
                    let tile_w = (config.width.saturating_sub(x0)).min(TILE_SIZE);
                    let tile_h = (config.height.saturating_sub(y0)).min(TILE_SIZE);
                    let mut any_covered = false;

                    for row in 0..tile_h {
                        for col in 0..tile_w {
                            let px = x0 + col;
                            let py = y0 + row;
                            let Some(sample) = gb_ref.sample_at(px, py) else {
                                continue;
                            };
                            if !sample.covered {
                                continue;
                            }
                            any_covered = true;
                            let tidx = (row * TILE_SIZE + col) as usize;
                            let wp = Vec3::from_array(sample.world_pos);
                            let wn = Vec3::from_array(sample.world_normal).normalize_or_zero();

                            let p_norm = ((wp - bmin) / extent).clamp(Vec3::ZERO, Vec3::ONE);
                            pos_tile[tidx] = [
                                f32_to_u16(p_norm.x),
                                f32_to_u16(p_norm.y),
                                f32_to_u16(p_norm.z),
                                65_535,
                            ];

                            let wn_01 = (wn * 0.5 + Vec3::splat(0.5)).clamp(Vec3::ZERO, Vec3::ONE);
                            wn_tile[tidx] = [
                                f32_to_u16(wn_01.x),
                                f32_to_u16(wn_01.y),
                                f32_to_u16(wn_01.z),
                                65_535,
                            ];

                            let tri_off = sample.triangle_index as usize * 3;
                            let c0 = curv_ref[snapshot.indices[tri_off] as usize];
                            let c1 = curv_ref[snapshot.indices[tri_off + 1] as usize];
                            let c2 = curv_ref[snapshot.indices[tri_off + 2] as usize];
                            let b = sample.barycentric;
                            let curv = c0 * b[0] + c1 * b[1] + c2 * b[2];
                            let curv_01 = (0.5 + 0.5 * (curv * 1.5).tanh()).clamp(0.0, 1.0);
                            curv_tile[tidx] = [f32_to_u16(curv_01)];

                            let ao_val = compute_texel_ao(
                                bvh_ref,
                                wp,
                                wn,
                                sample.triangle_index,
                                px,
                                py,
                                config.ao_samples,
                                config.ao_max_distance,
                                ray_bias,
                            );
                            ao_tile[tidx] = [f32_to_u16(ao_val)];
                        }
                    }

                    if any_covered {
                        local.push(BakedTileChunk {
                            tx,
                            ty,
                            ao: ao_tile,
                            curvature: curv_tile,
                            world_normal: wn_tile,
                            position: pos_tile,
                        });
                    }
                }
                local
            }));
        }
        handles
            .into_iter()
            .map(|h| h.join().expect("bake worker panicked"))
            .collect()
    });

    for entries in baked_chunks {
        for tile in entries {
            ao.set_tile_arc(tile.tx, tile.ty, Some(Arc::new(tile.ao)));
            curvature.set_tile_arc(tile.tx, tile.ty, Some(Arc::new(tile.curvature)));
            world_normal.set_tile_arc(tile.tx, tile.ty, Some(Arc::new(tile.world_normal)));
            position.set_tile_arc(tile.tx, tile.ty, Some(Arc::new(tile.position)));
        }
    }

    if config.dilation_radius > 0 {
        world_normal = dilate_rgba16(
            &world_normal,
            &gbuffer.coverage_mask,
            config.dilation_radius,
            false,
        )?;
        position = dilate_rgba16(
            &position,
            &gbuffer.coverage_mask,
            config.dilation_radius,
            false,
        )?;
        ao = dilate_mask16(&ao, &gbuffer.coverage_mask, config.dilation_radius)?;
        curvature = dilate_mask16(&curvature, &gbuffer.coverage_mask, config.dilation_radius)?;
    }

    let maps = BakedMeshMaps {
        width: config.width,
        height: config.height,
        ao,
        curvature,
        world_normal,
        position,
        bounds_min: bmin.to_array(),
        bounds_max: bmax.to_array(),
        coverage_mask: gbuffer.coverage_mask.clone(),
    };
    Ok((gbuffer, bvh, maps))
}

fn dilate_mask16(
    mask_img: &Mask16TileImage,
    coverage_mask: &[bool],
    radius: u32,
) -> Result<Mask16TileImage, BakeError> {
    let w = mask_img.width();
    let h = mask_img.height();
    let mut temp = Rgba16TileImage::new_filled(w, h, [mask_img.default_pixel()[0], 0, 0, 65_535])?;
    for y in 0..h {
        for x in 0..w {
            let v = mask_img.get_pixel(x, y)[0];
            temp.set_pixel(x, y, [v, v, v, 65_535]);
        }
    }
    let dilated = dilate_rgba16(&temp, coverage_mask, radius, false)?;
    let mut out = Mask16TileImage::new_filled(w, h, mask_img.default_pixel())?;
    for y in 0..h {
        for x in 0..w {
            let v = dilated.get_pixel(x, y)[0];
            out.set_pixel(x, y, [v]);
        }
    }
    Ok(out)
}

fn compute_texel_ao(
    bvh: &MeshBvh,
    world_pos: Vec3,
    world_normal: Vec3,
    triangle_index: u32,
    px: u32,
    py: u32,
    sample_count: u32,
    max_distance: f32,
    ray_bias: f32,
) -> f32 {
    if sample_count == 0 || max_distance <= 0.0 || world_normal.length_squared() <= 1e-12 {
        return 1.0;
    }
    let n = world_normal.normalize();
    let (tangent, bitangent) = orthonormal_basis(n);
    let origin = world_pos + n * ray_bias;
    let rot = texel_hash_angle(px, py);
    let golden_angle = 2.399_963_2_f32;
    let mut occluded = 0_u32;

    for i in 0..sample_count {
        let u1 = (i as f32 + 0.5) / sample_count as f32;
        let r = u1.sqrt();
        let phi = rot + i as f32 * golden_angle;
        let lx = r * phi.cos();
        let ly = r * phi.sin();
        let lz = (1.0 - u1).max(0.0).sqrt();
        let dir = (tangent * lx + bitangent * ly + n * lz).normalize();
        if bvh.occluded_ignoring(
            origin,
            dir,
            ray_bias * 0.25,
            max_distance,
            Some(triangle_index),
        ) {
            occluded += 1;
        }
    }
    1.0 - (occluded as f32 / sample_count as f32)
}

#[inline]
fn texel_hash_angle(px: u32, py: u32) -> f32 {
    let mut h = px.wrapping_mul(374_761_393) ^ py.wrapping_mul(668_265_263);
    h ^= h >> 13;
    h = h.wrapping_mul(1_274_126_177);
    h ^= h >> 16;
    (h & 0xffff) as f32 / 65_536.0 * TAU
}

#[inline]
fn orthonormal_basis(n: Vec3) -> (Vec3, Vec3) {
    let up = if n.z.abs() < 0.999 { Vec3::Z } else { Vec3::X };
    let tangent = up.cross(n).normalize();
    let bitangent = n.cross(tangent);
    (tangent, bitangent)
}

#[inline]
fn quantize_pos(p: [f32; 3]) -> [i64; 3] {
    [
        (f64::from(p[0]) * 100_000.0).round() as i64,
        (f64::from(p[1]) * 100_000.0).round() as i64,
        (f64::from(p[2]) * 100_000.0).round() as i64,
    ]
}

fn compute_vertex_curvature(snapshot: &DrawSnapshot) -> Vec<f32> {
    let vcount = snapshot.positions.len();
    let mut spatial_map: HashMap<[i64; 3], usize> = HashMap::new();
    let mut vertex_to_spatial = Vec::with_capacity(vcount);
    let mut spatial_positions: Vec<Vec3> = Vec::new();
    for pos in &snapshot.positions {
        let key = quantize_pos(*pos);
        let sid = *spatial_map.entry(key).or_insert_with(|| {
            let id = spatial_positions.len();
            spatial_positions.push(Vec3::from_array(*pos));
            id
        });
        vertex_to_spatial.push(sid);
    }

    struct TriInfo {
        centroid: Vec3,
        normal: Vec3,
    }
    let tri_count = snapshot.indices.len() / 3;
    let mut tri_infos = Vec::with_capacity(tri_count);
    let mut edges: HashMap<(usize, usize), Vec<usize>> = HashMap::new();

    for (ti, chunk) in snapshot.indices.chunks_exact(3).enumerate() {
        let s0 = vertex_to_spatial[chunk[0] as usize];
        let s1 = vertex_to_spatial[chunk[1] as usize];
        let s2 = vertex_to_spatial[chunk[2] as usize];
        let p0 = spatial_positions[s0];
        let p1 = spatial_positions[s1];
        let p2 = spatial_positions[s2];
        let mut normal = (p1 - p0).cross(p2 - p0).normalize_or_zero();
        if snapshot.normals.len() == vcount {
            let avg_vn = Vec3::from_array(snapshot.normals[chunk[0] as usize])
                + Vec3::from_array(snapshot.normals[chunk[1] as usize])
                + Vec3::from_array(snapshot.normals[chunk[2] as usize]);
            if avg_vn.length_squared() > 1e-12 && normal.dot(avg_vn) < 0.0 {
                normal = -normal;
            }
        }
        tri_infos.push(TriInfo {
            centroid: (p0 + p1 + p2) / 3.0,
            normal,
        });
        for (a, b) in [(s0, s1), (s1, s2), (s2, s0)] {
            if a == b {
                continue;
            }
            let key = if a < b { (a, b) } else { (b, a) };
            edges.entry(key).or_default().push(ti);
        }
    }

    let mut curv_sum = vec![0.0_f32; spatial_positions.len()];
    let mut curv_count = vec![0_u32; spatial_positions.len()];

    for ((sa, sb), tris) in &edges {
        if tris.len() != 2 {
            continue;
        }
        let t0 = &tri_infos[tris[0]];
        let t1 = &tri_infos[tris[1]];
        if t0.normal.length_squared() <= 1e-12 || t1.normal.length_squared() <= 1e-12 {
            continue;
        }
        let angle = t0.normal.dot(t1.normal).clamp(-1.0, 1.0).acos();
        if angle <= 1e-4 {
            curv_count[*sa] += 1;
            curv_count[*sb] += 1;
            continue;
        }
        let midpoint = (spatial_positions[*sa] + spatial_positions[*sb]) * 0.5;
        let concavity_test =
            t1.normal.dot(t0.centroid - midpoint) + t0.normal.dot(t1.centroid - midpoint);
        let signed = if concavity_test < 0.0 {
            angle
        } else if concavity_test > 0.0 {
            -angle
        } else {
            0.0
        };
        curv_sum[*sa] += signed;
        curv_count[*sa] += 1;
        curv_sum[*sb] += signed;
        curv_count[*sb] += 1;
    }

    let mut out = vec![0.0_f32; vcount];
    for (vi, &sid) in vertex_to_spatial.iter().enumerate() {
        let count = curv_count[sid];
        if count > 0 {
            out[vi] = curv_sum[sid] / count as f32;
        }
    }
    out
}

#[must_use]
pub fn baked_curvature_at(maps: &BakedMeshMaps, x: u32, y: u32) -> f32 {
    u16_to_f32(maps.curvature.get_pixel(x, y)[0])
}
