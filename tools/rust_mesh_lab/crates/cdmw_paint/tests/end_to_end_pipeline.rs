use cdmw_mesh::DrawSnapshot;
use cdmw_paint::{
    MaskGeneratorSpec, PAINT_PROTOCOL_VERSION, PaintBrush, PaintCamera, PaintCommand,
    PaintResponse, PaintSession,
};
use cdmw_render_wgpu::tile_upload::{DirtyTilePixelRect, run_headless_dirty_tile_upload_on_image};
use cdmw_texel::{
    BlendMode, ChannelId, LayerKind, NoiseParams, ProjectionMode, TextureSetStack, f32_to_u16,
    u16_to_f32,
};
use std::collections::BTreeMap;

fn make_disjoint_seam_snapshot() -> DrawSnapshot {
    // Two coplanar quads meeting along 3D edge x=0 (y in [-0.5..0.5], z=0, normal +Z).
    // Left quad UVs sit in top-left tile (0, 0): u in [0.05..0.20], v in [0.05..0.20].
    // Right quad UVs sit in bottom-right tile (3, 3): u in [0.80..0.95], v in [0.80..0.95].
    let positions = vec![
        // Left quad (x in [-1..0])
        [-1.0, -0.5, 0.0],
        [0.0, -0.5, 0.0],
        [0.0, 0.5, 0.0],
        [-1.0, 0.5, 0.0],
        // Right quad (x in [0..1])
        [0.0, -0.5, 0.0],
        [1.0, -0.5, 0.0],
        [1.0, 0.5, 0.0],
        [0.0, 0.5, 0.0],
    ];
    let normals = vec![[0.0, 0.0, 1.0]; 8];
    let uvs = vec![
        // Left quad seam edge (x=0) is at u=0.20
        [0.05, 0.05],
        [0.20, 0.05],
        [0.20, 0.20],
        [0.05, 0.20],
        // Right quad seam edge (x=0) is at u=0.80
        [0.80, 0.80],
        [0.95, 0.80],
        [0.95, 0.95],
        [0.80, 0.95],
    ];
    let indices = vec![0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7];
    DrawSnapshot {
        mesh_identity: 10,
        draw_revision: 1,
        topology_generation: 1,
        positions,
        normals,
        uvs,
        shader_masks: Vec::new(),
        tangents: Vec::new(),
        indices,
        triangle_materials: vec![0; 4],
        selected_vertices: Vec::new(),
        fingerprint: "seam-crossing-snapshot".to_owned(),
    }
}

fn front_facing_camera() -> PaintCamera {
    PaintCamera {
        eye: [0.0, 0.0, 3.0],
        target: [0.0, 0.0, 0.0],
        up: [0.0, 1.0, 0.0],
        fov_y_radians: 45.0_f32.to_radians(),
        near: 0.1,
        far: 50.0,
        viewport_width: 256,
        viewport_height: 256,
    }
}

#[test]
fn seam_crossing_3d_stroke_paints_both_uv_islands_across_multiple_pbr_channels() {
    let snapshot = make_disjoint_seam_snapshot();
    let albedo = vec![50_u8; 256 * 256 * 4];
    let material = vec![200_u8; 256 * 256 * 4];
    let stack =
        TextureSetStack::from_crimson_desert_maps(256, 256, Some(&albedo), None, Some(&material))
            .expect("stack");
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");

    let brush = PaintBrush {
        world_radius: 0.30,
        uv_radius_px: 12.0,
        hardness: 0.8,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: true,
        occlusion_cull: true,
        channels: BTreeMap::from([
            (ChannelId::BaseColor, [0.9, 0.2, 0.1, 1.0]),
            (ChannelId::Roughness, [0.1, 0.1, 0.1, 1.0]),
            (ChannelId::Metalness, [0.95, 0.95, 0.95, 1.0]),
        ]),
        target_layer_id: "paint_0".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };

    // Center of viewport hits x=0, y=0 directly on the 3D seam between both disjoint UV islands.
    let outcome = session
        .stroke_3d(&front_facing_camera(), &brush, &[[128.0, 128.0]])
        .expect("stroke 3d");
    assert_eq!(outcome.stamps_applied, 1);
    assert!(outcome.texels_touched > 20);
    // Only tiles touching the two disjoint islands (tx=0,ty=0 and tx=3,ty=3) should be dirty.
    assert!(outcome.dirty_tiles.len() <= 2);
    assert!(outcome.dirty_tiles.iter().any(|r| r.tx == 0 && r.ty == 0));
    assert!(outcome.dirty_tiles.iter().any(|r| r.tx == 3 && r.ty == 3));

    let comp = session.cached_composite();
    // Sample left island near seam: u=0.19, v=0.125 => px=48, py=32.
    let left_color = comp[&ChannelId::BaseColor].get_pixel(48, 32);
    let left_rough = u16_to_f32(comp[&ChannelId::Roughness].get_pixel(48, 32)[0]);
    let left_metal = u16_to_f32(comp[&ChannelId::Metalness].get_pixel(48, 32)[0]);
    assert!(u16_to_f32(left_color[0]) > 0.8);
    assert!(left_rough < 0.2);
    assert!(left_metal > 0.85);

    // Sample right island near seam: u=0.81, v=0.875 => px=207, py=224.
    let right_color = comp[&ChannelId::BaseColor].get_pixel(207, 224);
    let right_rough = u16_to_f32(comp[&ChannelId::Roughness].get_pixel(207, 224)[0]);
    let right_metal = u16_to_f32(comp[&ChannelId::Metalness].get_pixel(207, 224)[0]);
    assert!(u16_to_f32(right_color[0]) > 0.8);
    assert!(right_rough < 0.2);
    assert!(right_metal > 0.85);
}

#[test]
fn camera_occlusion_and_backface_culling_prevent_paint_bleed() {
    // Quad 0: Front quad at z=1.0 facing +Z, UV in [0.05..0.35] x [0.1..0.9] (left side).
    // Quad 1: Occluded quad at z=0.85 (inside world_radius=0.40!), facing +Z, UV in [0.55..0.85].
    // Quad 2: Back-facing unoccluded quad at x=0.9, z=0.0 facing -Z, UV in [0.55..0.85] x [0.1..0.4].
    let positions = vec![
        // Front quad
        [-0.4, -0.4, 1.0],
        [0.4, -0.4, 1.0],
        [0.4, 0.4, 1.0],
        [-0.4, 0.4, 1.0],
        // Occluded quad directly behind front quad
        [-0.4, -0.4, 0.85],
        [0.4, -0.4, 0.85],
        [0.4, 0.4, 0.85],
        [-0.4, 0.4, 0.85],
        // Back-facing quad placed beside front quad (not occluded, but normal points -Z)
        [-0.1, -0.1, 0.99],
        [0.1, -0.1, 0.99],
        [0.1, 0.1, 0.99],
        [-0.1, 0.1, 0.99],
    ];
    let normals = vec![
        [0.0, 0.0, 1.0],
        [0.0, 0.0, 1.0],
        [0.0, 0.0, 1.0],
        [0.0, 0.0, 1.0],
        [0.0, 0.0, 1.0],
        [0.0, 0.0, 1.0],
        [0.0, 0.0, 1.0],
        [0.0, 0.0, 1.0],
        [0.0, 0.0, -1.0],
        [0.0, 0.0, -1.0],
        [0.0, 0.0, -1.0],
        [0.0, 0.0, -1.0],
    ];
    let uvs = vec![
        [0.05, 0.1],
        [0.35, 0.1],
        [0.35, 0.9],
        [0.05, 0.9],
        [0.55, 0.1],
        [0.85, 0.1],
        [0.85, 0.4],
        [0.55, 0.4],
        [0.55, 0.6],
        [0.85, 0.6],
        [0.85, 0.9],
        [0.55, 0.9],
    ];
    // Wait: back-facing quad overlaps front quad in XY at z=0.99 so let's place back-facing at x=[0.45..0.65] (unoccluded!).
    let mut positions = positions;
    positions[8] = [0.45, -0.1, 1.0];
    positions[9] = [0.65, -0.1, 1.0];
    positions[10] = [0.65, 0.1, 1.0];
    positions[11] = [0.45, 0.1, 1.0];

    let snapshot = DrawSnapshot {
        mesh_identity: 11,
        draw_revision: 1,
        topology_generation: 1,
        positions,
        normals,
        uvs,
        shader_masks: Vec::new(),
        tangents: Vec::new(),
        indices: vec![0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7, 8, 9, 10, 8, 10, 11],
        triangle_materials: vec![0; 6],
        selected_vertices: Vec::new(),
        fingerprint: "occlusion-backface-snapshot".to_owned(),
    };

    let mut stack = TextureSetStack::new(128, 128).expect("stack");
    stack.base_channels.insert(
        ChannelId::BaseColor,
        cdmw_texel::Rgba16TileImage::new_filled(128, 128, [0, 0, 0, 65_535]).expect("base"),
    );
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");

    let brush = PaintBrush {
        world_radius: 0.60,
        uv_radius_px: 10.0,
        hardness: 1.0,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: true,
        occlusion_cull: true,
        channels: BTreeMap::from([(ChannelId::BaseColor, [1.0, 1.0, 1.0, 1.0])]),
        target_layer_id: "paint_0".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };

    let outcome = session
        .stroke_3d(&front_facing_camera(), &brush, &[[128.0, 128.0]])
        .expect("stroke");
    assert!(outcome.texels_touched > 0);

    let base = session
        .cached_composite()
        .get(&ChannelId::BaseColor)
        .expect("base");
    // Front quad center (u=0.20, v=0.50 -> px=25, py=64) is painted white.
    assert!(base.get_pixel(25, 64)[0] > 60_000);
    // Occluded quad center (u=0.70, v=0.25 -> px=89, py=32) stays strictly black.
    assert_eq!(base.get_pixel(89, 32), [0, 0, 0, 65_535]);
    // Unoccluded back-facing quad center (u=0.70, v=0.75 -> px=89, py=96) stays strictly black.
    assert_eq!(base.get_pixel(89, 96), [0, 0, 0, 65_535]);
}

fn make_l_bracket_snapshot() -> DrawSnapshot {
    let positions = vec![
        // Floor y=0 (x in [0..2], z in [-1..1]), normal +Y -> UV [0.05..0.24, 0.1..0.9]
        [0.0, 0.0, -1.0],
        [2.0, 0.0, -1.0],
        [2.0, 0.0, 1.0],
        [0.0, 0.0, 1.0],
        // Wall x=0 (y in [0..2], z in [-1..1]), normal +X -> UV [0.26..0.45, 0.1..0.9]
        [0.0, 0.0, -1.0],
        [0.0, 0.0, 1.0],
        [0.0, 2.0, 1.0],
        [0.0, 2.0, -1.0],
        // Convex top y=1 (x in [3..4], z in [-1..1]), normal +Y -> UV [0.55..0.74, 0.1..0.9]
        [3.0, 1.0, -1.0],
        [4.0, 1.0, -1.0],
        [4.0, 1.0, 1.0],
        [3.0, 1.0, 1.0],
        // Convex side x=4 (y in [0..1], z in [-1..1]), normal +X -> UV [0.76..0.95, 0.1..0.9]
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
        [0.05, 0.1],
        [0.24, 0.1],
        [0.24, 0.9],
        [0.05, 0.9],
        [0.26, 0.1],
        [0.26, 0.9],
        [0.45, 0.9],
        [0.45, 0.1],
        [0.55, 0.1],
        [0.74, 0.1],
        [0.74, 0.9],
        [0.55, 0.9],
        [0.76, 0.1],
        [0.95, 0.1],
        [0.95, 0.9],
        [0.76, 0.9],
    ];
    let indices = vec![
        0, 2, 1, 0, 3, 2, 4, 6, 5, 4, 7, 6, 8, 10, 9, 8, 11, 10, 12, 14, 13, 12, 15, 14,
    ];
    DrawSnapshot {
        mesh_identity: 12,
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
        fingerprint: "l-bracket-smart-masks".to_owned(),
    }
}

#[test]
fn baked_maps_drive_smart_masks_and_triplanar_fills() {
    let snapshot = make_l_bracket_snapshot();
    let mut stack = TextureSetStack::new(64, 64).expect("stack");
    stack.base_channels.insert(
        ChannelId::BaseColor,
        cdmw_texel::Rgba16TileImage::new_filled(
            64,
            64,
            [f32_to_u16(0.2), f32_to_u16(0.2), f32_to_u16(0.2), 65_535],
        )
        .expect("base"),
    );
    stack.base_channels.insert(
        ChannelId::Roughness,
        cdmw_texel::Rgba16TileImage::new_filled(64, 64, [f32_to_u16(0.5); 4]).expect("rough"),
    );
    stack.base_channels.insert(
        ChannelId::Metalness,
        cdmw_texel::Rgba16TileImage::new_filled(64, 64, [0, 0, 0, 65_535]).expect("metal"),
    );

    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .bake_maps(cdmw_bake::BakeConfig {
            width: 64,
            height: 64,
            ao_samples: 32,
            ao_max_distance: 2.0,
            dilation_radius: 2,
            v_flip: false,
        })
        .expect("bake");

    // 1) Triplanar fill with procedural 3D noise across disjoint UVs sharing world seam x=0.
    session
        .add_fill_layer(
            "triplanar_base".to_owned(),
            "Triplanar".to_owned(),
            BTreeMap::from([(ChannelId::BaseColor, [0.4, 0.4, 0.4, 1.0])]),
            ProjectionMode::Triplanar {
                scale: 1.0,
                sharpness: 4.0,
            },
            Some(NoiseParams {
                scale: 1.5,
                octaves: 3,
                amplitude: 0.4,
                seed: 9,
            }),
            BTreeMap::new(),
            1.0,
            None,
        )
        .expect("triplanar");

    // 2) Curvature edge-wear mask (bright metal on convex ridge x=4, u=0.73 -> px=46, py=32).
    session
        .add_fill_layer(
            "edge_wear".to_owned(),
            "Edge Wear".to_owned(),
            BTreeMap::from([
                (ChannelId::BaseColor, [0.95, 0.85, 0.5, 1.0]),
                (ChannelId::Metalness, [1.0, 1.0, 1.0, 1.0]),
            ]),
            ProjectionMode::Uv,
            None,
            BTreeMap::new(),
            1.0,
            Some(
                MaskGeneratorSpec::CurvatureEdgeWear {
                    intensity: 1.5,
                    contrast: 2.0,
                    invert: false,
                }
                .into(),
            ),
        )
        .expect("edge wear");

    // 3) AO cavity mask (raises roughness in concave corner px=4, py=32).
    session
        .add_fill_layer(
            "ao_grime".to_owned(),
            "AO Grime".to_owned(),
            BTreeMap::from([(ChannelId::Roughness, [0.95, 0.95, 0.95, 1.0])]),
            ProjectionMode::Uv,
            None,
            BTreeMap::new(),
            1.0,
            Some(
                MaskGeneratorSpec::AmbientOcclusionCavity {
                    intensity: 1.5,
                    threshold: 0.8,
                    invert: false,
                }
                .into(),
            ),
        )
        .expect("ao grime");

    // 4) World-normal +Y snow/dust mask (adds brightness onto +Y faces px=14, py=32, not +X wall px=24, py=32).
    session
        .add_fill_layer(
            "top_dust".to_owned(),
            "Top Dust".to_owned(),
            BTreeMap::from([(ChannelId::BaseColor, [0.9, 0.92, 0.98, 1.0])]),
            ProjectionMode::Uv,
            None,
            BTreeMap::new(),
            0.5,
            Some(
                MaskGeneratorSpec::WorldNormalDirection {
                    axis: [0.0, 1.0, 0.0],
                    sharpness: 4.0,
                    bias: 0.0,
                }
                .into(),
            ),
        )
        .expect("top dust");

    let comp = session.cached_composite();
    // Convex edge px=46, py=32 receives high metalness from CurvatureEdgeWear, while flat px=14 does not.
    let metal_edge = u16_to_f32(comp[&ChannelId::Metalness].get_pixel(46, 32)[0]);
    let metal_flat = u16_to_f32(comp[&ChannelId::Metalness].get_pixel(14, 32)[0]);
    assert!(metal_edge > 0.7, "metal_edge={metal_edge}");
    assert!(metal_flat < 0.1, "metal_flat={metal_flat}");

    // Concave corner px=4, py=32 has higher roughness from AO cavity grime than open floor px=14, py=32.
    let rough_corner = u16_to_f32(comp[&ChannelId::Roughness].get_pixel(4, 32)[0]);
    let rough_open = u16_to_f32(comp[&ChannelId::Roughness].get_pixel(14, 32)[0]);
    assert!(
        rough_corner > rough_open + 0.15,
        "rough_corner={rough_corner} rough_open={rough_open}"
    );

    // Top-facing floor px=14, py=32 gets world-up dust boost compared to vertical wall px=24, py=32.
    let color_top = u16_to_f32(comp[&ChannelId::BaseColor].get_pixel(14, 32)[2]);
    let color_wall = u16_to_f32(comp[&ChannelId::BaseColor].get_pixel(24, 32)[2]);
    assert!(
        color_top > color_wall + 0.15,
        "color_top={color_top} color_wall={color_wall}"
    );
}

#[test]
fn synchronized_3d_and_2d_strokes_with_cow_undo_redo_and_jsonl_protocol() {
    let snapshot = make_disjoint_seam_snapshot();
    let mut material = vec![0_u8; 256 * 256 * 4];
    for (i, px) in material.chunks_exact_mut(4).enumerate() {
        px.copy_from_slice(&[((i * 3) % 251) as u8, 128, 10, ((i * 7) % 241) as u8]);
    }
    let albedo = vec![80_u8; 256 * 256 * 4];
    let stack =
        TextureSetStack::from_crimson_desert_maps(256, 256, Some(&albedo), None, Some(&material))
            .expect("stack");
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");

    let send = |sess: &mut PaintSession, cmd: PaintCommand| -> PaintResponse {
        let req = serde_json::to_string(&cmd).expect("serialize cmd");
        let raw_resp = sess.handle_jsonl_line(&req);
        let resp: PaintResponse = serde_json::from_str(&raw_resp).expect("parse resp");
        assert_eq!(resp.protocol, PAINT_PROTOCOL_VERSION);
        assert!(resp.ok, "command failed: {:?}", resp.error);
        resp
    };

    let r_bake = send(&mut session, PaintCommand::BakeMaps { config: None });
    assert!(r_bake.baked);

    send(
        &mut session,
        PaintCommand::AddFillLayer {
            id: "fill_tint".to_owned(),
            name: "Base Tint".to_owned(),
            values: BTreeMap::from([(ChannelId::BaseColor, [0.5, 0.5, 0.5, 0.5])]),
            projection: ProjectionMode::Uv,
            noise: None,
            channel_blends: BTreeMap::from([(ChannelId::BaseColor, BlendMode::Multiply)]),
            opacity: 1.0,
            mask: None,
        },
    );

    send(
        &mut session,
        PaintCommand::AddPaintLayer {
            id: "paint_strokes".to_owned(),
            name: "Strokes".to_owned(),
            channel_blends: BTreeMap::new(),
            opacity: 1.0,
        },
    );

    let brush_3d = PaintBrush {
        world_radius: 0.25,
        uv_radius_px: 8.0,
        hardness: 0.8,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: true,
        occlusion_cull: true,
        channels: BTreeMap::from([(ChannelId::BaseColor, [0.9, 0.1, 0.1, 1.0])]),
        target_layer_id: "paint_strokes".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };
    let r_3d = send(
        &mut session,
        PaintCommand::Stroke3d {
            camera: front_facing_camera(),
            brush: brush_3d,
            screen_points: vec![[128.0, 128.0]],
        },
    );
    assert!(r_3d.texels_touched > 0);
    let fp_after_3d = r_3d.channel_fingerprints.clone();

    let brush_2d = PaintBrush {
        world_radius: 0.25,
        uv_radius_px: 10.0,
        hardness: 1.0,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: false,
        occlusion_cull: false,
        channels: BTreeMap::from([
            (ChannelId::BaseColor, [0.1, 0.9, 0.2, 1.0]),
            (ChannelId::Roughness, [0.2, 0.2, 0.2, 1.0]),
        ]),
        target_layer_id: "paint_strokes".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };
    // Paint directly inside tile (2, 1) -> x~160, y~96 -> u~0.625, v~0.375.
    let r_2d = send(
        &mut session,
        PaintCommand::Stroke2d {
            brush: brush_2d,
            uv_points: vec![[0.625, 0.375]],
        },
    );
    assert_eq!(r_2d.dirty_tiles.len(), 1);
    assert_eq!((r_2d.dirty_tiles[0].tx, r_2d.dirty_tiles[0].ty), (2, 1));
    let fp_after_2d = r_2d.channel_fingerprints.clone();
    assert_ne!(fp_after_3d, fp_after_2d);

    let r_compose = send(
        &mut session,
        PaintCommand::ComposeDirty {
            dirty_tiles: Some(r_2d.dirty_tiles.clone()),
        },
    );
    assert_eq!(r_compose.channel_fingerprints, fp_after_2d);

    // Undo restores exact pre-2d fingerprint while returning only tile (2, 1) as dirty.
    let r_undo = send(&mut session, PaintCommand::Undo);
    assert_eq!(r_undo.channel_fingerprints, fp_after_3d);
    assert_eq!(r_undo.dirty_tiles.len(), 1);
    assert_eq!((r_undo.dirty_tiles[0].tx, r_undo.dirty_tiles[0].ty), (2, 1));

    // CoW check: layers across history snapshots still share untouched tiles!
    let prev_stack = &session.history().current();
    let base_a = prev_stack.base_channels.get(&ChannelId::BaseColor).unwrap();
    let base_b = session
        .stack()
        .base_channels
        .get(&ChannelId::BaseColor)
        .unwrap();
    assert_eq!(base_a.shared_tile_count_with(base_b), 16);
    if let LayerKind::Paint { channels: ch_cur } = &session.stack().layers[1].kind {
        let img = &ch_cur[&ChannelId::BaseColor];
        // At least untouched tiles on paint layer stay unallocated (< 16).
        assert!(img.allocated_tile_count() < 16);
    }

    // Redo restores exact post-2d fingerprint.
    let r_redo = send(&mut session, PaintCommand::Redo);
    assert_eq!(r_redo.channel_fingerprints, fp_after_2d);

    // Export packed maps preserves R/A of _materialTexture byte-exact and writes G/B.
    let r_export = send(
        &mut session,
        PaintCommand::ExportPackedMaps { dilation_radius: 4 },
    );
    assert!(r_export.packed_material_sha256.is_some());
    let exported = session.export_packed_maps(4).expect("export");
    let mat_out = exported.material_rgba8.expect("material out");
    for (src, dst) in material.chunks_exact(4).zip(mat_out.chunks_exact(4)) {
        assert_eq!(dst[0], src[0]);
        assert_eq!(dst[3], src[3]);
    }
    // Check painted 2D center texel (160, 96) kept roughness=51 in G channel.
    let off = (96 * 256 + 160) * 4;
    assert_eq!(mat_out[off + 1], 51);
}

#[test]
fn dirty_tiles_bridge_to_wgpu_upload_contract() {
    let snapshot = make_disjoint_seam_snapshot();
    let albedo = vec![60_u8; 256 * 256 * 4];
    let stack =
        TextureSetStack::from_crimson_desert_maps(256, 256, Some(&albedo), None, None).expect("s");
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");

    let initial_rgba8 = session.cached_composite()[&ChannelId::BaseColor].to_rgba8();

    let brush = PaintBrush {
        world_radius: 0.2,
        uv_radius_px: 12.0,
        hardness: 1.0,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: false,
        occlusion_cull: false,
        channels: BTreeMap::from([(ChannelId::BaseColor, [0.1, 0.85, 0.4, 1.0])]),
        target_layer_id: "paint_0".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };
    let outcome = session
        .stroke_2d(&brush, &[[0.625, 0.375]])
        .expect("2d stroke");
    assert_eq!(outcome.dirty_tiles.len(), 1);

    let extracted = session.extract_dirty_tile_pixels(ChannelId::BaseColor, &outcome.dirty_tiles);
    assert_eq!(extracted.len(), 1);
    let gpu_rects: Vec<DirtyTilePixelRect> = extracted
        .into_iter()
        .map(|tile| DirtyTilePixelRect {
            x: tile.rect.x,
            y: tile.rect.y,
            width: tile.rect.width,
            height: tile.rect.height,
            rgba8: tile.pixels,
        })
        .collect();
    for rect in &gpu_rects {
        rect.validate_for_surface(256, 256)
            .expect("valid dirty tile rect for wgpu surface");
    }

    // Upload the real PaintSession dirty tiles into a headless D3D12 DirtyTileGpuTexture and read back.
    let expected_rgba8 = session.cached_composite()[&ChannelId::BaseColor].to_rgba8();
    let (readback, delta) = pollster::block_on(run_headless_dirty_tile_upload_on_image(
        256,
        256,
        &initial_rgba8,
        &gpu_rects,
    ))
    .expect("D3D12 dirty tile upload");
    assert_eq!(delta.tiles_uploaded, 1);
    assert_eq!(delta.bytes_uploaded, 64 * 64 * 4);
    assert_eq!(readback, expected_rgba8);
}

#[test]
fn cm_scale_mesh_and_wrapped_uvs_receive_paint_with_occlusion_cull() {
    let snapshot = DrawSnapshot {
        mesh_identity: 19,
        draw_revision: 1,
        topology_generation: 1,
        positions: vec![
            [-100.0, -100.0, 0.0],
            [100.0, -100.0, 0.0],
            [100.0, 100.0, 0.0],
            [-100.0, 100.0, 0.0],
        ],
        normals: vec![[0.0, 0.0, 1.0]; 4],
        uvs: vec![[1.1, -0.9], [1.9, -0.9], [1.9, -0.1], [1.1, -0.1]],
        shader_masks: Vec::new(),
        tangents: Vec::new(),
        indices: vec![0, 1, 2, 0, 2, 3],
        triangle_materials: vec![0, 0],
        selected_vertices: Vec::new(),
        fingerprint: "cm-scale-wrapped-uvs".to_owned(),
    };
    let albedo = vec![80_u8; 128 * 128 * 4];
    let stack =
        TextureSetStack::from_crimson_desert_maps(128, 128, Some(&albedo), None, None).expect("s");
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");

    let cam = PaintCamera {
        eye: [0.0, 0.0, 250.0],
        target: [0.0, 0.0, 0.0],
        up: [0.0, 1.0, 0.0],
        fov_y_radians: 45.0_f32.to_radians(),
        near: 0.25,
        far: 4000.0,
        viewport_width: 400,
        viewport_height: 400,
    };
    let brush = PaintBrush {
        world_radius: 25.0,
        uv_radius_px: 12.0,
        hardness: 0.8,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: false,
        occlusion_cull: true,
        channels: BTreeMap::from([(ChannelId::BaseColor, [0.95, 0.15, 0.10, 1.0])]),
        target_layer_id: "paint_0".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };
    let out = session
        .stroke_3d(&cam, &brush, &[[200.0, 200.0]])
        .expect("stroke");
    assert_eq!(out.stamps_applied, 1);
    assert!(out.texels_touched > 50);
}

#[test]
fn eraser_attenuates_layer_alpha_and_leaves_rgb_intact() {
    let snapshot = make_disjoint_seam_snapshot();
    let albedo = vec![40_u8; 256 * 256 * 4];
    let stack =
        TextureSetStack::from_crimson_desert_maps(256, 256, Some(&albedo), None, None).expect("s");
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");

    let paint_brush = PaintBrush {
        world_radius: 0.3,
        uv_radius_px: 12.0,
        hardness: 1.0,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: false,
        occlusion_cull: false,
        channels: BTreeMap::from([(ChannelId::BaseColor, [0.95, 0.2, 0.1, 1.0])]),
        target_layer_id: "paint_0".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };
    session
        .stroke_2d(&paint_brush, &[[0.5, 0.5]])
        .expect("paint");

    let erase_brush = PaintBrush {
        erase: true,
        ..paint_brush
    };
    let erase_out = session
        .stroke_2d(&erase_brush, &[[0.5, 0.5]])
        .expect("erase");
    assert!(erase_out.texels_touched > 0);
    if let LayerKind::Paint { channels } = &session.stack().layers[0].kind {
        let img = &channels[&ChannelId::BaseColor];
        let px = img.get_pixel(128, 128);
        assert_eq!(px[3], 0);
        assert!(px[0] > 50_000, "RGB stays intact at zero alpha: {px:?}");
    } else {
        panic!("expected paint layer");
    }
    let comp_px = session.cached_composite()[&ChannelId::BaseColor].get_pixel(128, 128);
    assert!(
        comp_px[0] < 12_000,
        "composite fell back to base color: {comp_px:?}"
    );
}

#[test]
fn symmetry_x_mirrors_3d_stroke_and_eyedropper_samples_channels() {
    let snapshot = make_disjoint_seam_snapshot();
    let albedo = vec![50_u8; 256 * 256 * 4];
    let stack =
        TextureSetStack::from_crimson_desert_maps(256, 256, Some(&albedo), None, None).expect("s");
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");

    // Take initial full-dirty marker so subsequent live stroke tracks exact dirty tiles.
    assert!(session.take_dirty_tiles().is_none());

    let brush = PaintBrush {
        world_radius: 0.2,
        uv_radius_px: 10.0,
        hardness: 1.0,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: true,
        occlusion_cull: true,
        channels: BTreeMap::from([
            (ChannelId::BaseColor, [0.9, 0.15, 0.2, 1.0]),
            (ChannelId::Roughness, [0.2, 0.2, 0.2, 1.0]),
        ]),
        target_layer_id: "paint_0".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: true,
    };

    // Left quad spans x in [-1..0]; at z=3, fov_y=45deg, screen (80, 128) hits left quad (-0.47, 0, 0).
    session.begin_live_stroke();
    let out = session
        .continue_live_stroke_3d(&front_facing_camera(), &brush, [80.0, 128.0])
        .expect("sym stroke");
    assert!(out.texels_touched > 10);
    assert!(session.end_live_stroke());

    let dirty = session.take_dirty_tiles().expect("incremental dirty tiles");
    // Tile (0,0) = left quad; tile (3,3) = mirrored right quad.
    assert!(dirty.iter().any(|r| r.tx == 0 && r.ty == 0));
    assert!(dirty.iter().any(|r| r.tx == 3 && r.ty == 3));

    // Eyedropper on mirrored side (right quad center x=+0.47 -> screen x ~ 176, y=128).
    let sampled = session
        .sample_3d_channels(&front_facing_camera(), [176.0, 128.0])
        .expect("eyedropper hit");
    assert!(sampled[&ChannelId::BaseColor][0] > 0.8);
    assert!((sampled[&ChannelId::Roughness][0] - 0.2).abs() < 0.02);
}

#[test]
fn dirty_tile_packed_material_and_opacity_emissive_export_work() {
    let snapshot = make_disjoint_seam_snapshot();
    let albedo = [120_u8, 130, 140, 255].repeat(256 * 256);
    let mut material = vec![0_u8; 256 * 256 * 4];
    for (i, px) in material.chunks_exact_mut(4).enumerate() {
        px.copy_from_slice(&[((i * 3) % 241) as u8, 200, 10, ((i * 7) % 239) as u8]);
    }
    let stack =
        TextureSetStack::from_crimson_desert_maps(256, 256, Some(&albedo), None, Some(&material))
            .expect("stack");
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");
    let _ = session.take_dirty_tiles();

    let brush = PaintBrush {
        world_radius: 0.2,
        uv_radius_px: 10.0,
        hardness: 1.0,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: false,
        occlusion_cull: false,
        channels: BTreeMap::from([
            (ChannelId::Roughness, [0.3, 0.3, 0.3, 1.0]),
            (ChannelId::Metalness, [0.9, 0.9, 0.9, 1.0]),
            (ChannelId::Emissive, [1.0, 0.4, 0.1, 1.0]),
            (ChannelId::Opacity, [0.5, 0.5, 0.5, 1.0]),
        ]),
        target_layer_id: "paint_0".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };
    let out = session
        .stroke_2d(&brush, &[[0.125, 0.125]])
        .expect("stroke");
    let dirty = session.take_dirty_tiles().expect("dirty tiles");
    assert_eq!(dirty, out.dirty_tiles);

    let tiles = session.extract_dirty_packed_material_tiles(&dirty);
    let full = session.export_packed_maps(0).expect("export");
    let full_mat = full.material_rgba8.expect("full material");
    for tile in &tiles {
        for row in 0..tile.rect.height {
            for col in 0..tile.rect.width {
                let gx = (tile.rect.x + col) as usize;
                let gy = (tile.rect.y + row) as usize;
                let dst = (gy * 256 + gx) * 4;
                let src = ((row * tile.rect.width + col) * 4) as usize;
                assert_eq!(&tile.pixels[src..src + 4], &full_mat[dst..dst + 4]);
            }
        }
    }
    let alb = full.albedo_rgba8.expect("albedo");
    let center = (32 * 256 + 32) * 4;
    assert!((alb[center + 3] as i32 - 128).abs() <= 2);
    let em = full.emissive_rgba8.expect("emissive");
    assert!(em[center] > 230);
}

#[test]
fn mirrored_overlapping_uv_islands_paint_both_3d_halves() {
    let snapshot = DrawSnapshot {
        mesh_identity: 20,
        draw_revision: 1,
        topology_generation: 1,
        positions: vec![
            // Left quad (rasterized first) at x in [-2.0..-1.0]
            [-2.0, -0.5, 0.0],
            [-1.0, -0.5, 0.0],
            [-1.0, 0.5, 0.0],
            [-2.0, 0.5, 0.0],
            // Right quad (rasterized second) at x in [1.0..2.0], sharing identical UVs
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
        fingerprint: "mirrored-overlapping-uvs".to_owned(),
    };
    let albedo = [50_u8, 50, 50, 255].repeat(256 * 256);
    let material = [200_u8, 200, 10, 255].repeat(256 * 256);
    let stack =
        TextureSetStack::from_crimson_desert_maps(256, 256, Some(&albedo), None, Some(&material))
            .expect("stack");
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");

    let camera = PaintCamera {
        eye: [0.0, 0.0, 6.0],
        target: [0.0, 0.0, 0.0],
        up: [0.0, 1.0, 0.0],
        fov_y_radians: 45.0_f32.to_radians(),
        near: 0.1,
        far: 50.0,
        viewport_width: 256,
        viewport_height: 256,
    };
    let left_pt = camera
        .project_world_to_screen(glam::Vec3::new(-1.5, 0.0, 0.0))
        .expect("left projected");
    let right_pt = camera
        .project_world_to_screen(glam::Vec3::new(1.5, 0.0, 0.0))
        .expect("right projected");

    // 1) Paint the first-rasterized left quad (previously lost all texels to right-quad overwrite).
    let left_brush = PaintBrush {
        world_radius: 0.25,
        uv_radius_px: 12.0,
        hardness: 1.0,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: false,
        occlusion_cull: true,
        channels: BTreeMap::from([(ChannelId::BaseColor, [0.9, 0.1, 0.1, 1.0])]),
        target_layer_id: "paint_0".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };
    let left_out = session
        .stroke_3d(&camera, &left_brush, &[left_pt])
        .expect("left stroke");
    assert_eq!(left_out.stamps_applied, 1);
    assert!(
        left_out.texels_touched > 20,
        "left_out.texels_touched={}",
        left_out.texels_touched
    );
    let comp = session.cached_composite()[&ChannelId::BaseColor].get_pixel(128, 128);
    assert!(u16_to_f32(comp[0]) > 0.8);
    assert!(u16_to_f32(comp[2]) < 0.2);

    // 2) Paint the second-rasterized right quad with blue and confirm UV center updates again.
    let right_brush = PaintBrush {
        channels: BTreeMap::from([(ChannelId::BaseColor, [0.1, 0.2, 0.95, 1.0])]),
        ..left_brush
    };
    let right_out = session
        .stroke_3d(&camera, &right_brush, &[right_pt])
        .expect("right stroke");
    assert_eq!(right_out.stamps_applied, 1);
    assert!(
        right_out.texels_touched > 20,
        "right_out.texels_touched={}",
        right_out.texels_touched
    );
    let comp2 = session.cached_composite()[&ChannelId::BaseColor].get_pixel(128, 128);
    assert!(u16_to_f32(comp2[2]) > 0.85);
}

#[test]
fn double_sided_shell_outer_face_paints_when_inner_face_rasterized_last() {
    let snapshot = DrawSnapshot {
        mesh_identity: 21,
        draw_revision: 1,
        topology_generation: 1,
        positions: vec![
            // Outer armor plate at z=0.0 facing +Z
            [-1.0, -0.5, 0.0],
            [1.0, -0.5, 0.0],
            [1.0, 0.5, 0.0],
            [-1.0, 0.5, 0.0],
            // Inner lining shell at z=-0.05 facing -Z, rasterized after outer plate with identical UVs
            [-1.0, -0.5, -0.05],
            [-1.0, 0.5, -0.05],
            [1.0, 0.5, -0.05],
            [1.0, -0.5, -0.05],
        ],
        normals: vec![
            [0.0, 0.0, 1.0],
            [0.0, 0.0, 1.0],
            [0.0, 0.0, 1.0],
            [0.0, 0.0, 1.0],
            [0.0, 0.0, -1.0],
            [0.0, 0.0, -1.0],
            [0.0, 0.0, -1.0],
            [0.0, 0.0, -1.0],
        ],
        uvs: vec![
            [0.1, 0.1],
            [0.9, 0.1],
            [0.9, 0.9],
            [0.1, 0.9],
            [0.1, 0.1],
            [0.1, 0.9],
            [0.9, 0.9],
            [0.9, 0.1],
        ],
        shader_masks: Vec::new(),
        tangents: Vec::new(),
        indices: vec![0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7],
        triangle_materials: vec![0; 4],
        selected_vertices: Vec::new(),
        fingerprint: "double-sided-shell".to_owned(),
    };
    let albedo = [60_u8, 60, 60, 255].repeat(256 * 256);
    let stack =
        TextureSetStack::from_crimson_desert_maps(256, 256, Some(&albedo), None, None).expect("s");
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");

    for backface_cull in [false, true] {
        let brush = PaintBrush {
            world_radius: 0.30,
            uv_radius_px: 12.0,
            hardness: 1.0,
            opacity: 1.0,
            flow: 1.0,
            spacing: 0.25,
            backface_cull,
            occlusion_cull: true,
            channels: BTreeMap::from([(ChannelId::BaseColor, [0.1, 0.95, 0.2, 1.0])]),
            target_layer_id: "paint_0".to_owned(),
            paint_mask: false,
            erase: false,
            symmetry_x: false,
        };
        let out = session
            .stroke_3d(&front_facing_camera(), &brush, &[[128.0, 128.0]])
            .expect("outer stroke");
        assert_eq!(out.stamps_applied, 1);
        assert!(
            out.texels_touched > 20,
            "backface_cull={backface_cull} touched={}",
            out.texels_touched
        );
    }
    let comp = session.cached_composite()[&ChannelId::BaseColor].get_pixel(128, 128);
    assert!(u16_to_f32(comp[1]) > 0.85);
}

#[test]
fn tiny_brush_radius_still_stamps_direct_ray_hit_texel() {
    let snapshot = DrawSnapshot {
        mesh_identity: 22,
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
        triangle_materials: vec![0; 2],
        selected_vertices: Vec::new(),
        fingerprint: "tiny-radius-hit".to_owned(),
    };
    let albedo = [40_u8, 40, 40, 255].repeat(64 * 64);
    let stack =
        TextureSetStack::from_crimson_desert_maps(64, 64, Some(&albedo), None, None).expect("s");
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");

    let brush = PaintBrush {
        world_radius: 1e-4,
        uv_radius_px: 1.0,
        hardness: 1.0,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: false,
        occlusion_cull: true,
        channels: BTreeMap::from([(ChannelId::BaseColor, [0.95, 0.85, 0.1, 1.0])]),
        target_layer_id: "paint_0".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };
    let out = session
        .stroke_3d(&front_facing_camera(), &brush, &[[128.0, 128.0]])
        .expect("tiny brush stroke");
    assert_eq!(out.stamps_applied, 1);
    assert!(out.texels_touched >= 1);
    let comp = session.cached_composite()[&ChannelId::BaseColor].get_pixel(32, 32);
    assert!(u16_to_f32(comp[0]) > 0.85);
}

#[test]
fn painted_height_becomes_normal_detail_and_survives_undo() {
    let snapshot = make_disjoint_seam_snapshot();
    let normal = [128_u8, 128, 255, 255].repeat(256 * 256);
    let stack = TextureSetStack::from_crimson_desert_maps(256, 256, None, Some(&normal), None)
        .expect("stack");
    let base_px = stack.base_channels[&ChannelId::Normal].get_pixel(10, 10);
    let mut session = PaintSession::new(snapshot, stack, false).expect("session");
    session
        .add_paint_layer("bump".to_owned(), "Bump".to_owned(), BTreeMap::new(), 1.0)
        .expect("layer");
    session
        .set_height_to_normal(Some(cdmw_texel::HeightToNormal::default()))
        .expect("height to normal");
    let _ = session.take_dirty_tiles();

    let brush = PaintBrush {
        world_radius: 0.2,
        uv_radius_px: 10.0,
        hardness: 0.3,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: false,
        occlusion_cull: false,
        channels: BTreeMap::from([(ChannelId::Height, [1.0, 1.0, 1.0, 1.0])]),
        target_layer_id: "bump".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };
    // Centred on the edge between tiles 0 and 1 (texel 64 of 256).
    let out = session.stroke_2d(&brush, &[[0.25, 0.375]]).expect("stroke");
    assert!(out.texels_touched > 0);
    let dirty = session.take_dirty_tiles().expect("dirty tiles");
    assert!(dirty.len() >= out.dirty_tiles.len());

    let comp = &session.cached_composite()[&ChannelId::Normal];
    assert_eq!(
        comp.get_pixel(200, 200),
        base_px,
        "unpainted texels keep the base normal"
    );
    let changed = (40..90)
        .flat_map(|x| (70..120).map(move |y| (x, y)))
        .filter(|&(x, y)| comp.get_pixel(x, y) != base_px)
        .count();
    assert!(
        changed > 50,
        "the bump tilts the normals around it ({changed})"
    );
    let export = session.export_packed_maps(0).expect("export");
    assert!(export.normal_rgba8.is_some());

    session.undo().expect("undo");
    assert!(
        session.height_to_normal().is_some(),
        "undo keeps the session setting"
    );
    let comp = &session.cached_composite()[&ChannelId::Normal];
    for (x, y) in [(64, 96), (60, 90), (70, 100)] {
        assert_eq!(comp.get_pixel(x, y), base_px, "undo restores ({x}, {y})");
    }
    session.set_height_to_normal(None).expect("off");
    assert!(session.height_to_normal().is_none());
}

#[test]
fn pen_pressure_scales_opacity_and_size_and_mouse_paints_as_before() {
    use cdmw_paint::{MOUSE_PRESSURE, PenPressureCurve, normalize_pen_pressure};

    assert_eq!(normalize_pen_pressure(None), MOUSE_PRESSURE);
    assert_eq!(normalize_pen_pressure(Some(f32::NAN)), MOUSE_PRESSURE);
    assert_eq!(normalize_pen_pressure(Some(1.7)), 1.0);
    assert_eq!(normalize_pen_pressure(Some(-0.2)), 0.0);
    assert_eq!(normalize_pen_pressure(Some(0.25)), 0.25);

    let brush = PaintBrush {
        world_radius: 0.2,
        uv_radius_px: 12.0,
        hardness: 1.0,
        opacity: 0.8,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: false,
        occlusion_cull: false,
        channels: BTreeMap::from([(ChannelId::BaseColor, [1.0, 0.0, 0.0, 1.0])]),
        target_layer_id: "paint_0".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };
    let curve = PenPressureCurve::default();
    assert_eq!(brush.with_pressure(MOUSE_PRESSURE, &curve), brush);
    let half = brush.with_pressure(0.5, &curve);
    assert!((half.opacity - 0.4).abs() < 1e-6);
    assert_eq!(
        half.uv_radius_px, brush.uv_radius_px,
        "size follows pressure only when asked"
    );
    let sized = brush.with_pressure(
        0.0,
        &PenPressureCurve {
            opacity: false,
            size: true,
            min_size: 0.25,
        },
    );
    assert_eq!(sized.opacity, brush.opacity);
    assert!((sized.uv_radius_px - 3.0).abs() < 1e-5);
    assert!((sized.world_radius - 0.05).abs() < 1e-6);

    // Painted through a session: light pressure leaves a fainter, and with the size
    // curve a smaller, stamp; full pressure matches the brush without pressure.
    let paint = |b: &PaintBrush| {
        let stack = TextureSetStack::new(256, 256).expect("stack");
        let mut session =
            PaintSession::new(make_disjoint_seam_snapshot(), stack, false).expect("session");
        session
            .add_paint_layer(
                "paint_0".to_owned(),
                "Paint".to_owned(),
                BTreeMap::new(),
                1.0,
            )
            .expect("layer");
        let out = session.stroke_2d(b, &[[0.5, 0.5]]).expect("stroke");
        let px = session.cached_composite()[&ChannelId::BaseColor].get_pixel(128, 128);
        (out.texels_touched, u16_to_f32(px[3]))
    };
    let (full_texels, full_alpha) = paint(&brush);
    let (mouse_texels, mouse_alpha) =
        paint(&brush.with_pressure(normalize_pen_pressure(None), &curve));
    assert_eq!((full_texels, full_alpha), (mouse_texels, mouse_alpha));
    let (light_texels, light_alpha) = paint(&brush.with_pressure(0.25, &curve));
    assert_eq!(light_texels, full_texels);
    assert!(
        light_alpha < full_alpha * 0.5,
        "{light_alpha} vs {full_alpha}"
    );
    let (small_texels, _) = paint(&brush.with_pressure(
        0.25,
        &PenPressureCurve {
            opacity: true,
            size: true,
            min_size: 0.2,
        },
    ));
    assert!(
        small_texels < full_texels / 2,
        "{small_texels} vs {full_texels}"
    );
}

/// A front quad (z = 0, facing the camera, UV u in 0..0.5) with a back quad behind it
/// (z = -0.5, facing away, UV u in 0.5..1).
fn front_and_back_quads() -> DrawSnapshot {
    let mut positions = Vec::new();
    let mut normals = Vec::new();
    let mut uvs = Vec::new();
    for (z, nz, u0) in [(0.0_f32, 1.0_f32, 0.0_f32), (-0.5, -1.0, 0.5)] {
        for (x, y) in [(-1.0_f32, -1.0_f32), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)] {
            positions.push([x, y, z]);
            normals.push([0.0, 0.0, nz]);
            uvs.push([u0 + (x + 1.0) / 4.0, (y + 1.0) / 2.0]);
        }
    }
    DrawSnapshot {
        mesh_identity: 41,
        draw_revision: 1,
        topology_generation: 1,
        positions,
        normals,
        uvs,
        shader_masks: Vec::new(),
        tangents: Vec::new(),
        indices: vec![0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6],
        triangle_materials: vec![0; 4],
        selected_vertices: Vec::new(),
        fingerprint: "decal-quads".to_owned(),
    }
}

fn decal_session() -> PaintSession {
    let stack = TextureSetStack::new(256, 256).expect("stack");
    let mut session = PaintSession::new(front_and_back_quads(), stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");
    session
}

/// The texel a front-quad world point (x, y) paints at 256 x 256.
fn front_texel(x: f32, y: f32) -> (u32, u32) {
    (
        ((x + 1.0) / 4.0 * 256.0) as u32,
        ((y + 1.0) / 2.0 * 256.0) as u32,
    )
}

fn decal_brush(channels: BTreeMap<ChannelId, [f32; 4]>) -> PaintBrush {
    PaintBrush {
        world_radius: 0.1,
        uv_radius_px: 8.0,
        hardness: 1.0,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: false,
        occlusion_cull: true,
        channels,
        target_layer_id: "paint_0".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    }
}

#[test]
fn png_decal_projects_its_colours_inside_its_box_and_only_on_front_faces() {
    use cdmw_paint::{DecalImage, DecalMode, DecalPlacement};

    // 4 x 4: opaque red, with a transparent right-hand column.
    let mut rgba = Vec::new();
    for _y in 0..4 {
        for x in 0..4 {
            rgba.extend_from_slice(if x == 3 {
                &[0, 255, 0, 0]
            } else {
                &[255, 0, 0, 255]
            });
        }
    }
    let decal = DecalImage::new(4, 4, rgba).expect("decal");
    assert!(DecalImage::new(4, 4, vec![0; 3]).is_err());
    assert!(DecalImage::new(0, 4, Vec::new()).is_err());
    let placement = DecalPlacement {
        world_size: 0.5,
        rotation: 0.0,
        aspect_lock: false,
        opacity: 1.0,
        mode: DecalMode::Decal,
    };
    let mut session = decal_session();
    let camera = front_facing_camera();
    let out = session
        .stamp_decal_3d(
            &camera,
            &decal_brush(BTreeMap::new()),
            &decal,
            &placement,
            [128.0, 128.0],
        )
        .expect("decal");
    assert!(out.texels_touched > 0);
    let base = &session.cached_composite()[&ChannelId::BaseColor];
    let at = |x: f32, y: f32| {
        let (px, py) = front_texel(x, y);
        base.get_pixel(px, py).map(u16_to_f32)
    };
    let centre = at(0.0, 0.0);
    assert!(
        centre[0] > 0.95 && centre[1] < 0.05 && centre[3] > 0.95,
        "{centre:?}"
    );
    assert!(at(0.4, 0.0)[3] < 1e-3, "outside the decal box");
    assert!(at(0.0, 0.4)[3] < 1e-3, "outside the decal box");
    assert!(
        at(0.22, 0.0)[3] < 0.05,
        "the transparent column stays clear"
    );
    // Nothing reaches the back quad behind it.
    for x in 128..256 {
        for y in 0..256 {
            assert_eq!(base.get_pixel(x, y)[3], 0, "back quad texel ({x}, {y})");
        }
    }
    session.undo().expect("undo");
    assert!(session.cached_composite()[&ChannelId::BaseColor].get_pixel(64, 128)[3] == 0);

    // A miss stamps nothing.
    let miss = session
        .stamp_decal_3d(
            &camera,
            &decal_brush(BTreeMap::new()),
            &decal,
            &placement,
            [2.0, 2.0],
        )
        .expect("miss");
    assert_eq!(miss.texels_touched, 0);
}

#[test]
fn decal_rotation_and_aspect_lock_turn_its_footprint() {
    use cdmw_paint::{DecalImage, DecalMode, DecalPlacement};

    // A wide strip: 8 x 2 (height is a quarter of the width).
    let decal = DecalImage::new(8, 2, [255_u8, 255, 255, 255].repeat(16)).expect("decal");
    let camera = front_facing_camera();
    let painted = |rotation: f32, aspect_lock: bool, x: f32, y: f32| {
        let mut session = decal_session();
        let placement = DecalPlacement {
            world_size: 0.8,
            rotation,
            aspect_lock,
            opacity: 1.0,
            mode: DecalMode::Decal,
        };
        session
            .stamp_decal_3d(
                &camera,
                &decal_brush(BTreeMap::new()),
                &decal,
                &placement,
                [128.0, 128.0],
            )
            .expect("decal");
        let (px, py) = front_texel(x, y);
        session.cached_composite()[&ChannelId::BaseColor].get_pixel(px, py)[3] > 0
    };
    assert!(painted(0.0, true, 0.3, 0.0));
    assert!(!painted(0.0, true, 0.0, 0.3));
    let quarter = std::f32::consts::FRAC_PI_2;
    assert!(!painted(quarter, true, 0.3, 0.0));
    assert!(painted(quarter, true, 0.0, 0.3));
    // Without the aspect lock the strip is stretched to a square.
    assert!(painted(0.0, false, 0.0, 0.3));
}

#[test]
fn stencil_masks_the_brush_channels_and_leaves_base_colour_alone() {
    use cdmw_paint::{DecalImage, DecalMode, DecalPlacement};

    // White on the left half, black on the right: only the left half lets paint through.
    let mut rgba = Vec::new();
    for _y in 0..4 {
        for x in 0..4 {
            let v = if x < 2 { 255 } else { 0 };
            rgba.extend_from_slice(&[v, v, v, 255]);
        }
    }
    let stencil = DecalImage::new(4, 4, rgba).expect("stencil");
    let placement = DecalPlacement {
        world_size: 0.8,
        rotation: 0.0,
        aspect_lock: true,
        opacity: 1.0,
        mode: DecalMode::Stencil,
    };
    let mut session = decal_session();
    let brush = decal_brush(BTreeMap::from([(
        ChannelId::Roughness,
        [0.1, 0.1, 0.1, 1.0],
    )]));
    session
        .stamp_decal_3d(
            &front_facing_camera(),
            &brush,
            &stencil,
            &placement,
            [128.0, 128.0],
        )
        .expect("stencil");
    let comp = session.cached_composite();
    let rough = |x: f32| {
        let (px, py) = front_texel(x, 0.0);
        u16_to_f32(comp[&ChannelId::Roughness].get_pixel(px, py)[0])
    };
    assert!(
        rough(-0.2) < 0.15,
        "white part of the stencil paints: {}",
        rough(-0.2)
    );
    assert!(
        (rough(0.25) - 0.5).abs() < 0.02,
        "black part keeps the default: {}",
        rough(0.25)
    );
    assert!(
        !comp.contains_key(&ChannelId::BaseColor) || {
            let (px, py) = front_texel(-0.2, 0.0);
            comp[&ChannelId::BaseColor].get_pixel(px, py)[3] == 0
        }
    );
}

/// Upload the session's pending dirty tiles of `channel` over `initial` on a headless
/// D3D12 texture and return the readback.
fn gpu_readback_after_dirty_tiles(
    session: &PaintSession,
    channel: ChannelId,
    initial: &[u8],
    dirty: &[cdmw_texel::DirtyTileRect],
) -> Vec<u8> {
    let rects: Vec<DirtyTilePixelRect> = session
        .extract_dirty_tile_pixels(channel, dirty)
        .into_iter()
        .map(|tile| DirtyTilePixelRect {
            x: tile.rect.x,
            y: tile.rect.y,
            width: tile.rect.width,
            height: tile.rect.height,
            rgba8: tile.pixels,
        })
        .collect();
    let (readback, delta) = pollster::block_on(run_headless_dirty_tile_upload_on_image(
        256, 256, initial, &rects,
    ))
    .expect("D3D12 dirty tile upload");
    assert_eq!(delta.tiles_uploaded as usize, rects.len());
    readback
}

#[test]
fn height_normal_and_decal_tiles_reach_the_gpu_texture_whole() {
    use cdmw_paint::{DecalImage, DecalMode, DecalPlacement};

    // Height to normal: the bump on a tile edge also moves the neighbour tile's normals,
    // and those tiles are uploaded too.
    let normal = [128_u8, 128, 255, 255].repeat(256 * 256);
    let stack = TextureSetStack::from_crimson_desert_maps(256, 256, None, Some(&normal), None)
        .expect("stack");
    let mut session =
        PaintSession::new(make_disjoint_seam_snapshot(), stack, false).expect("session");
    session
        .add_paint_layer("bump".to_owned(), "Bump".to_owned(), BTreeMap::new(), 1.0)
        .expect("layer");
    session
        .set_height_to_normal(Some(cdmw_texel::HeightToNormal::default()))
        .expect("height to normal");
    let initial = session.cached_composite()[&ChannelId::Normal].to_rgba8();
    let _ = session.take_dirty_tiles();
    let brush = PaintBrush {
        world_radius: 0.2,
        uv_radius_px: 10.0,
        hardness: 0.3,
        opacity: 1.0,
        flow: 1.0,
        spacing: 0.25,
        backface_cull: false,
        occlusion_cull: false,
        channels: BTreeMap::from([(ChannelId::Height, [1.0, 1.0, 1.0, 1.0])]),
        target_layer_id: "bump".to_owned(),
        paint_mask: false,
        erase: false,
        symmetry_x: false,
    };
    let out = session.stroke_2d(&brush, &[[0.25, 0.375]]).expect("stroke");
    let dirty = session.take_dirty_tiles().expect("dirty");
    assert!(
        dirty.len() > out.dirty_tiles.len(),
        "neighbour tiles are uploaded too"
    );
    let readback = gpu_readback_after_dirty_tiles(&session, ChannelId::Normal, &initial, &dirty);
    assert_eq!(
        readback,
        session.cached_composite()[&ChannelId::Normal].to_rgba8()
    );
    assert_ne!(readback, initial);

    // A stamped decal's Base Color tiles.
    let mut session = decal_session();
    let initial = vec![0_u8; 256 * 256 * 4];
    let _ = session.take_dirty_tiles();
    let decal = DecalImage::new(2, 2, [40_u8, 200, 90, 255].repeat(4)).expect("decal");
    let placement = DecalPlacement {
        world_size: 0.6,
        mode: DecalMode::Decal,
        ..DecalPlacement::default()
    };
    session
        .stamp_decal_3d(
            &front_facing_camera(),
            &decal_brush(BTreeMap::new()),
            &decal,
            &placement,
            [128.0, 128.0],
        )
        .expect("decal");
    let dirty = session.take_dirty_tiles().expect("dirty");
    let readback = gpu_readback_after_dirty_tiles(&session, ChannelId::BaseColor, &initial, &dirty);
    assert_eq!(
        readback,
        session.cached_composite()[&ChannelId::BaseColor].to_rgba8()
    );
    let (px, py) = front_texel(0.0, 0.0);
    let off = ((py * 256 + px) * 4) as usize;
    assert_eq!(&readback[off..off + 4], &[40, 200, 90, 255]);
}

#[test]
fn height_to_normal_without_height_changes_nothing_at_session_start() {
    let normal = [128_u8, 128, 255, 255].repeat(256 * 256);
    let stack = TextureSetStack::from_crimson_desert_maps(256, 256, None, Some(&normal), None)
        .expect("stack");
    let mut session =
        PaintSession::new(make_disjoint_seam_snapshot(), stack, false).expect("session");
    session
        .add_paint_layer(
            "paint_0".to_owned(),
            "Paint".to_owned(),
            BTreeMap::new(),
            1.0,
        )
        .expect("layer");
    let _ = session.take_dirty_tiles();
    let revision = session.revision();
    let recomposed = session
        .set_height_to_normal(Some(cdmw_texel::HeightToNormal::default()))
        .expect("height to normal");
    assert!(!recomposed);
    assert_eq!(session.revision(), revision);
    assert_eq!(session.take_dirty_tiles(), Some(Vec::new()));
    assert!(
        session.height_to_normal().is_some(),
        "the setting is still kept"
    );
}
