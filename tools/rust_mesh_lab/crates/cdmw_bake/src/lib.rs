#![forbid(unsafe_code)]

pub mod baker;
pub mod bvh;
pub mod uv_gbuffer;

pub use baker::{BakeConfig, bake_mesh_maps, baked_curvature_at};
pub use bvh::{MeshBvh, MeshTriangle, RayHit};
pub use uv_gbuffer::{
    TexelSpatialIndex, UV_OVERLAP_EMPTY_RGBA, UV_OVERLAP_MIRRORED_RGBA, UV_OVERLAP_SINGLE_RGBA,
    UV_OVERLAP_STACKED_RGBA, UV_WINDING_FRONT, UV_WINDING_MIRRORED, UvGBuffer, UvMaterialOverlap,
    UvOverlapStats, UvSurfaceSample, UvTexelSample,
};

use cdmw_texel::TexelError;
use thiserror::Error;

#[derive(Debug, Error)]
pub enum BakeError {
    #[error("invalid mesh geometry: {0}")]
    InvalidMesh(String),
    #[error("invalid bake dimensions: {width}x{height}")]
    InvalidDimensions { width: u32, height: u32 },
    #[error("texel error: {0}")]
    Texel(#[from] TexelError),
}

#[cfg(test)]
mod tests {
    use super::*;
    use cdmw_mesh::DrawSnapshot;
    use cdmw_texel::u16_to_f32;
    use glam::Vec3;

    fn make_l_bracket_and_box_snapshot() -> DrawSnapshot {
        // Two disjoint meshes in one snapshot for clear BVH/AO/curvature/normal tests:
        // Island 1 (UV [0.05..0.45]): L-bracket recessed 90-degree concave corner along x=0,
        //   Floor quad on y=0 (x in [0..2], z in [-1..1]), normal +Y -> UV [0.05..0.25, 0.1..0.9]
        //   Vertical wall on x=0 (y in [0..2], z in [-1..1]), normal +X -> UV [0.25..0.45, 0.1..0.9]
        // Island 2 (UV [0.55..0.95]): Convex 90-degree step corner along x=4:
        //   Top quad y=1 (x in [3..4], z in [-1..1]), normal +Y -> UV [0.55..0.75, 0.1..0.9]
        //   Side quad x=4 (y in [0..1], z in [-1..1]), normal +X -> UV [0.75..0.95, 0.1..0.9]
        let positions = vec![
            // Floor (0..3)
            [0.0, 0.0, -1.0],
            [2.0, 0.0, -1.0],
            [2.0, 0.0, 1.0],
            [0.0, 0.0, 1.0],
            // Wall (4..7)
            [0.0, 0.0, -1.0],
            [0.0, 0.0, 1.0],
            [0.0, 2.0, 1.0],
            [0.0, 2.0, -1.0],
            // Convex top (8..11)
            [3.0, 1.0, -1.0],
            [4.0, 1.0, -1.0],
            [4.0, 1.0, 1.0],
            [3.0, 1.0, 1.0],
            // Convex side (12..15)
            [4.0, 1.0, -1.0],
            [4.0, 0.0, -1.0],
            [4.0, 0.0, 1.0],
            [4.0, 1.0, 1.0],
        ];
        let normals = vec![
            [0.0, 1.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 1.0, 0.0],
            [1.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 1.0, 0.0],
            [1.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
        ];
        let uvs = vec![
            // Floor
            [0.05, 0.1],
            [0.24, 0.1],
            [0.24, 0.9],
            [0.05, 0.9],
            // Wall
            [0.26, 0.1],
            [0.26, 0.9],
            [0.45, 0.9],
            [0.45, 0.1],
            // Convex top
            [0.55, 0.1],
            [0.74, 0.1],
            [0.74, 0.9],
            [0.55, 0.9],
            // Convex side
            [0.76, 0.1],
            [0.95, 0.1],
            [0.95, 0.9],
            [0.76, 0.9],
        ];
        let indices = vec![
            0, 2, 1, 0, 3, 2, // floor
            4, 6, 5, 4, 7, 6, // wall (+X outward normal)
            8, 10, 9, 8, 11, 10, // convex top
            12, 14, 13, 12, 15, 14, // convex side
        ];
        DrawSnapshot {
            mesh_identity: 1,
            draw_revision: 1,
            topology_generation: 1,
            positions,
            normals,
            uvs,
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            indices,
            triangle_materials: vec![0; 8],
            selected_vertices: Vec::new(),
            fingerprint: "bake-test-l-bracket".to_owned(),
        }
    }

    #[test]
    fn bvh_raycast_and_occlusion_work() -> Result<(), BakeError> {
        let snap = make_l_bracket_and_box_snapshot();
        let bvh = MeshBvh::build(&snap)?;
        let hit = bvh
            .raycast(Vec3::new(1.0, 2.0, 0.0), Vec3::NEG_Y, 0.01, 10.0)
            .expect("should hit floor");
        assert!((hit.position.y).abs() < 1e-4);
        assert!((hit.normal.y - 1.0).abs() < 1e-4);

        assert!(bvh.occluded(Vec3::new(0.2, 0.2, 0.0), Vec3::NEG_X, 0.01, 1.0));
        assert!(!bvh.occluded(Vec3::new(1.0, 0.2, 0.0), Vec3::Y, 0.01, 2.0));
        Ok(())
    }

    #[test]
    fn baked_ao_curvature_and_world_normal_distinguish_geometry() -> Result<(), BakeError> {
        let snap = make_l_bracket_and_box_snapshot();
        let config = BakeConfig {
            width: 64,
            height: 64,
            ao_samples: 32,
            ao_max_distance: 2.0,
            dilation_radius: 2,
            v_flip: false,
        };
        let (gbuffer, _bvh, maps) = bake_mesh_maps(&snap, &config)?;
        assert!(gbuffer.covered_texel_count() > 200);

        // Recessed L-bracket corner near x=0.05 (u~0.06 -> px=4, py=32) vs open floor near u~0.22 (px=14, py=32).
        let ao_corner = u16_to_f32(maps.ao.get_pixel(4, 32)[0]);
        let ao_open = u16_to_f32(maps.ao.get_pixel(14, 32)[0]);
        assert!(
            ao_corner < ao_open - 0.1,
            "ao_corner={ao_corner} ao_open={ao_open}"
        );

        // Concave crease along L-bracket x=0 (px=4, py=32) should have curvature < 0.45.
        let curv_concave = u16_to_f32(maps.curvature.get_pixel(4, 32)[0]);
        // Flat edge away from crease (px=14, py=32) should be ~0.50.
        let curv_flat = u16_to_f32(maps.curvature.get_pixel(14, 32)[0]);
        // Convex corner along x=4 (u~0.73 -> px=46, py=32) should have curvature > 0.55.
        let curv_convex = u16_to_f32(maps.curvature.get_pixel(46, 32)[0]);
        assert!(curv_concave < 0.45, "curv_concave={curv_concave}");
        assert!((curv_flat - 0.5).abs() < 0.05, "curv_flat={curv_flat}");
        assert!(curv_convex > 0.55, "curv_convex={curv_convex}");

        // World normal on floor (px=14, py=32) points +Y => (0.5, 1.0, 0.5).
        let wn = maps.world_normal.get_pixel(14, 32);
        assert!((u16_to_f32(wn[0]) - 0.5).abs() < 0.02);
        assert!((u16_to_f32(wn[1]) - 1.0).abs() < 0.02);
        assert!((u16_to_f32(wn[2]) - 0.5).abs() < 0.02);
        Ok(())
    }

    #[test]
    fn wrapped_outside_unit_uvs_populate_gbuffer() -> Result<(), BakeError> {
        let snap = DrawSnapshot {
            mesh_identity: 2,
            draw_revision: 1,
            topology_generation: 1,
            positions: vec![
                [0.0, 0.0, 0.0],
                [100.0, 0.0, 0.0],
                [100.0, 100.0, 0.0],
                [0.0, 100.0, 0.0],
            ],
            normals: vec![[0.0, 0.0, 1.0]; 4],
            uvs: vec![[1.1, -0.9], [1.9, -0.9], [1.9, -0.1], [1.1, -0.1]],
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            indices: vec![0, 1, 2, 0, 2, 3],
            triangle_materials: vec![0, 0],
            selected_vertices: Vec::new(),
            fingerprint: "wrapped-uvs".to_owned(),
        };
        let bvh = MeshBvh::build(&snap)?;
        let gbuffer = UvGBuffer::build(&bvh, 64, 64, false)?;
        assert!(gbuffer.covered_texel_count() > 500);
        assert!(gbuffer.sample_at(32, 32).is_some_and(|s| s.covered));
        Ok(())
    }

    #[test]
    fn overlapping_mirrored_uvs_retain_both_3d_surfaces_in_spatial_index() -> Result<(), BakeError>
    {
        let snap = DrawSnapshot {
            mesh_identity: 3,
            draw_revision: 1,
            topology_generation: 1,
            positions: vec![
                // Left quad at x in [-2.0..-1.0]
                [-2.0, -0.5, 0.0],
                [-1.0, -0.5, 0.0],
                [-1.0, 0.5, 0.0],
                [-2.0, 0.5, 0.0],
                // Right quad at x in [1.0..2.0] sharing the exact same UVs
                [1.0, -0.5, 0.0],
                [2.0, -0.5, 0.0],
                [2.0, 0.5, 0.0],
                [1.0, 0.5, 0.0],
            ],
            normals: vec![[0.0, 0.0, 1.0]; 8],
            uvs: vec![
                [0.1, 0.1],
                [0.9, 0.1],
                [0.9, 0.9],
                [0.1, 0.9],
                [0.1, 0.1],
                [0.9, 0.1],
                [0.9, 0.9],
                [0.1, 0.9],
            ],
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            indices: vec![0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7],
            triangle_materials: vec![0; 4],
            selected_vertices: Vec::new(),
            fingerprint: "overlapping-mirrored-uvs".to_owned(),
        };
        let bvh = MeshBvh::build(&snap)?;
        let gbuffer = UvGBuffer::build(&bvh, 64, 64, false)?;
        assert!(!gbuffer.extra_samples.is_empty());

        let mut left_hits = Vec::new();
        gbuffer
            .spatial_index
            .query_radius(Vec3::new(-1.5, 0.0, 0.0), 0.25, &mut left_hits);
        assert!(
            left_hits.iter().any(|&sidx| {
                gbuffer
                    .surface_sample(sidx)
                    .is_some_and(|s| s.world_pos[0] < -1.0)
            }),
            "left quad spatial query must find left surface samples"
        );

        let mut right_hits = Vec::new();
        gbuffer
            .spatial_index
            .query_radius(Vec3::new(1.5, 0.0, 0.0), 0.25, &mut right_hits);
        assert!(
            right_hits.iter().any(|&sidx| {
                gbuffer
                    .surface_sample(sidx)
                    .is_some_and(|s| s.world_pos[0] > 1.0)
            }),
            "right quad spatial query must find right surface samples"
        );
        Ok(())
    }
}
