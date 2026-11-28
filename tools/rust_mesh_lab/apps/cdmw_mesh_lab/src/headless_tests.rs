use super::*;

#[cfg(target_os = "windows")]
mod authoring_capture;
mod camera_clipping_tests;
mod delete_feedback_tests;
mod history_navigation_tests;
mod lighting_depth_tests;
use cdmw_formats::{MeshDocument, MeshFormat, MeshLod, SourceRange, Submesh, decode_mesh};
use cdmw_interaction::{OperatorState, ProjectedHandle};
use sha2::{Digest, Sha256};
use tempfile::tempdir;

pub(super) type TestResult = Result<(), Box<dyn std::error::Error>>;

#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_sliced_dds_upload_matches_immediate_pixels() -> TestResult {
    let pixels = (0..128 * 65)
        .flat_map(|index| {
            [
                (index % 251) as u8,
                (index / 7 % 255) as u8,
                (index / 17 % 255) as u8,
                255,
            ]
        })
        .collect::<Vec<_>>();
    let rgba = cdmw_texture::encode_rgba8_mipmapped_dds(
        128,
        65,
        &pixels,
        cdmw_texture::TextureRole::BaseColor,
    )?;
    let mut sources = vec![rgba];
    for (dxgi, block_size) in [(71_u32, 8), (83, 16), (98, 16)] {
        let mut bytes = cdmw_texture::synthetic::rgba8_checker_dds();
        bytes.truncate(148);
        for (offset, value) in [(12, 64_u32), (16, 128), (28, 8), (128, dxgi)] {
            bytes[offset..offset + 4].copy_from_slice(&value.to_le_bytes());
        }
        for mip in 0..8 {
            let blocks =
                (128_usize >> mip).max(1).div_ceil(4) * (64_usize >> mip).max(1).div_ceil(4);
            for block in 0..blocks {
                let pattern = [
                    64,
                    (block % 251) as u8,
                    0,
                    255,
                    255,
                    0,
                    0,
                    255,
                    128,
                    128,
                    128,
                    128,
                    255,
                    255,
                    255,
                    255,
                ];
                bytes.extend_from_slice(&pattern[..block_size]);
            }
        }
        sources.push(bytes);
    }
    let compared = pollster::block_on(cdmw_render_wgpu::run_headless_texture_upload_comparison(
        &sources,
    ))?;
    assert_eq!(compared, 32);
    Ok(())
}

#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_layered_quad_matches_linear_reference() -> TestResult {
    use cdmw_render_wgpu::{LayerEntryUniform, LayerTexture, LayerUniform, MaterialLayerSet};
    use cdmw_texture::{TextureRole, encode_rgba8_dds};
    let mut snapshot = triangle_application()?
        .mesh
        .as_ref()
        .unwrap()
        .draw_snapshot();
    snapshot.positions = vec![
        [-1.0, -1.0, 0.0],
        [1.0, -1.0, 0.0],
        [1.0, 1.0, 0.0],
        [-1.0, 1.0, 0.0],
    ];
    snapshot.normals = vec![[0.0, 0.0, 1.0]; 4];
    snapshot.uvs = vec![[0.5, 0.5]; 4];
    snapshot.shader_masks = vec![[1.0, 1.0, 0.0]; 4];
    snapshot.indices = vec![0, 1, 2, 0, 2, 3];
    snapshot.triangle_materials = vec![0, 0];
    let texture =
        |pixels: &[u8], width, role| -> Result<LayerTexture, cdmw_texture::TextureError> {
            let bytes = encode_rgba8_dds(width, 1, pixels, role)?;
            let sha = cdmw_texture::inspect_dds(&bytes, role)?.source_sha256;
            Ok(LayerTexture {
                bytes: Arc::from(bytes),
                role,
                source_sha256: sha,
            })
        };
    let source = texture(&[255, 0, 0, 255, 0, 0, 255, 255], 2, TextureRole::BaseColor)?;
    let ownership = vec![vec![0]];
    let base = encode_rgba8_dds(1, 1, &[0, 255, 0, 255], TextureRole::BaseColor)?;
    let textures = [HeadlessMaterialTexture {
        bytes: &base,
        role: TextureRole::BaseColor,
        material_indices_by_lod: &ownership,
    }];
    let temporary = tempdir()?;
    for (name, mode, flags, mask, second, tint, affine, expected) in [
        (
            // One colour layer per pixel, as the game draws: the largest mask
            // channel. A tie goes to the first.
            "two layers, red and green tie",
            1,
            15,
            [128, 128, 0, 255],
            true,
            [1.0, 1.0, 1.0, 0.0],
            [0.0; 4],
            [1.0, 0.0, 0.0],
        ),
        (
            "two layers, green largest",
            1,
            15,
            [100, 150, 0, 255],
            true,
            [1.0, 1.0, 1.0, 0.0],
            [0.0; 4],
            [0.0, 0.0, 1.0],
        ),
        (
            "zero mask",
            1,
            15,
            [0, 0, 0, 255],
            true,
            [1.0, 1.0, 1.0, 0.0],
            [0.0; 4],
            [1.0, 0.0, 0.0],
        ),
        (
            "white dye",
            1,
            15,
            [255, 0, 0, 255],
            false,
            [1.0, 1.0, 1.0, 1.0],
            [0.0; 4],
            [1.0, 1.0, 1.0],
        ),
        (
            // The game's rule: desaturate, overlay the sRGB dye, mix by its alpha.
            // Pure red desaturates to (0.439, 0.239, 0.239) linear, (0.694, 0.527,
            // 0.527) in sRGB; overlaid with #806040 that is (0.441, 0.139, 0.069)
            // in linear light.
            "overlay dye",
            1,
            15,
            [255, 0, 0, 255],
            false,
            [128.0 / 255.0, 96.0 / 255.0, 64.0 / 255.0, 1.0],
            [0.0; 4],
            [0.4409, 0.1395, 0.0686],
        ),
        (
            "rotated repeat",
            1,
            15,
            [255, 0, 0, 255],
            false,
            [1.0, 1.0, 1.0, 0.0],
            [0.0, 1.0, -1.0, 0.0],
            [0.0, 0.0, 1.0],
        ),
        (
            // Green is largest and has no layer: the base (green) shows there.
            "absent channel",
            1,
            15,
            [100, 150, 0, 255],
            false,
            [1.0, 1.0, 1.0, 0.0],
            [0.0; 4],
            [0.0, 1.0, 0.0],
        ),
        (
            "normal only",
            2,
            10,
            [255, 0, 0, 255],
            false,
            [1.0, 1.0, 1.0, 0.0],
            [0.0; 4],
            [0.0, 1.0, 0.0],
        ),
        (
            "sequential colour",
            2,
            1,
            [128, 0, 0, 255],
            false,
            [1.0, 1.0, 1.0, 0.0],
            [0.0; 4],
            [128.0 / 255.0, 127.0 / 255.0, 0.0],
        ),
        (
            "eye alpha overlays",
            3,
            0,
            [255; 4],
            true,
            [1.0, 1.0, 1.0, 0.0],
            [0.0; 4],
            // The eye mode samples iris and pupil at the eye's own UV (layer
            // offsets do not apply): at the centre that is the mean of the two
            // texels, rgb (0.5, 0, 0.5) and alpha a = 96/255, over the green base
            // texture as sclera, times twice the neutral brightness (1): iris then
            // pupil gives 0.5 a (2 - a) in red and blue and (1 - a)^2 in green.
            [
                0.5 * (96.0 / 255.0) * (2.0 - 96.0 / 255.0),
                (1.0 - 96.0 / 255.0) * (1.0 - 96.0 / 255.0),
                0.5 * (96.0 / 255.0) * (2.0 - 96.0 / 255.0),
            ],
        ),
        (
            "eye without pupil map",
            3,
            0,
            [255; 4],
            false,
            [1.0, 1.0, 1.0, 0.0],
            [0.0; 4],
            [
                0.5 * (96.0 / 255.0),
                1.0 - 96.0 / 255.0,
                0.5 * (96.0 / 255.0),
            ],
        ),
    ] {
        let mut layer = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [mode, 0, 0, 0],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        if mode == 3 {
            // The eye mode reads `_irisBrightness` from slot B's properties, which
            // the package step always fills (0.5, the game's neutral value).
            layer.uniform.layers[2].properties[0] = 0.5;
        }
        layer.textures[0] = Some(texture(&mask, 1, TextureRole::LayerMask)?);
        let color = if mode == 3 {
            texture(&[255, 0, 0, 128, 0, 0, 255, 64], 2, TextureRole::BaseColor)?
        } else {
            source.clone()
        };
        layer.textures[1] = Some(color.clone());
        layer.uniform.layers[0] = LayerEntryUniform {
            dye: tint,
            affine,
            offset: [0.25, 0.5, flags as f32, 0.0],
            properties: [1.0, 0.2126, 1.0, 0.0],
            ..Default::default()
        };
        if second {
            layer.textures[4] = Some(color);
            layer.uniform.layers[1] = LayerEntryUniform {
                dye: [1.0, 1.0, 1.0, 0.0],
                affine: [0.0; 4],
                offset: [0.75, 0.5, 0.0, 0.0],
                properties: [1.0, 0.0722, 1.0, 0.0],
                ..Default::default()
            };
        }
        let path = temporary.path().join(format!("{name}.bmp"));
        pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
            &snapshot,
            &textures,
            &[],
            &[layer],
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                ..Default::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &temporary.path().join(format!("{name}-lit.bmp")),
                base_color_bmp: &path,
                part_id_bmp: &temporary.path().join(format!("{name}-parts.bmp")),
                normal_map: None,
                material_response: None,
                layer_mask: None,
            },
        ))?;
        let bytes = std::fs::read(path)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
        for (channel, expected) in expected.into_iter().enumerate() {
            let srgb = f32::from(pixel[2 - channel]) / 255.0;
            let linear = if srgb <= 0.04045 {
                srgb / 12.92
            } else {
                ((srgb + 0.055) / 1.055).powf(2.4)
            };
            assert!(
                (linear - expected).abs() <= 0.01,
                "{name}: channel {channel}, {linear} != {expected}"
            );
        }
    }
    // Roughness and metal are not picked: they start from layer R times its
    // opacity and move to G by the green mask channel times G's opacity, when
    // the layer's flag bit 2 allows its response at all.
    for (name, opacity_r, flags_g, expected) in [
        ("response lerp", 1.0_f32, 15.0_f32, [150.4_f32, 99.6]),
        ("response of G switched off", 1.0, 11.0, [50.0, 200.0]),
        ("half opacity on R", 0.5, 15.0, [137.9, 49.8]),
    ] {
        let mut layer = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [1, 0, 0, 0],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        layer.textures[0] = Some(texture(&[255, 128, 0, 255], 1, TextureRole::LayerMask)?);
        layer.textures[1] = Some(source.clone());
        layer.textures[3] = Some(texture(&[255, 50, 200, 255], 1, TextureRole::Material)?);
        layer.textures[4] = Some(source.clone());
        layer.textures[6] = Some(texture(&[255, 250, 0, 255], 1, TextureRole::Material)?);
        layer.uniform.layers[0] = LayerEntryUniform {
            affine: [0.0; 4],
            offset: [0.25, 0.5, 15.0, 0.0],
            properties: [opacity_r, 1.0, 1.0, 0.0],
            ..Default::default()
        };
        layer.uniform.layers[1] = LayerEntryUniform {
            affine: [0.0; 4],
            offset: [0.75, 0.5, flags_g, 0.0],
            properties: [1.0, 1.0, 1.0, 0.0],
            ..Default::default()
        };
        let response = temporary.path().join(format!("{name}-response.bmp"));
        pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
            &snapshot,
            &textures,
            &[],
            &[layer],
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                ..Default::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &temporary.path().join(format!("{name}-lit.bmp")),
                base_color_bmp: &temporary.path().join(format!("{name}-base.bmp")),
                part_id_bmp: &temporary.path().join(format!("{name}-parts.bmp")),
                normal_map: None,
                material_response: Some(&response),
                layer_mask: None,
            },
        ))?;
        let bytes = std::fs::read(response)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
        assert!(
            (f32::from(pixel[1]) - expected[0]).abs() <= 3.0,
            "{name}: roughness {} != {}",
            pixel[1],
            expected[0]
        );
        assert!(
            (f32::from(pixel[2]) - expected[1]).abs() <= 3.0,
            "{name}: metal {} != {}",
            pixel[2],
            expected[1]
        );
    }
    let mut skin_lit = Vec::new();
    for red in [0, 196] {
        let mut layer = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [1, 1, 0, 0],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        layer.textures[0] = Some(texture(&[255, 0, 0, 255], 1, TextureRole::LayerMask)?);
        layer.textures[1] = Some(source.clone());
        layer.textures[3] = Some(texture(&[red, 140, 254, 255], 1, TextureRole::Material)?);
        layer.uniform.layers[0] = LayerEntryUniform {
            dye: [0.0; 4],
            affine: [0.0; 4],
            offset: [0.25, 0.5, 15.0, 0.0],
            properties: [1.0, 1.0, 1.0, 0.0],
            ..Default::default()
        };
        let lit = temporary.path().join(format!("skin-{red}-lit.bmp"));
        let response = temporary.path().join(format!("skin-{red}-response.bmp"));
        pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
            &snapshot,
            &textures,
            &[],
            &[layer],
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                ..Default::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &lit,
                base_color_bmp: &temporary.path().join(format!("skin-{red}-base.bmp")),
                part_id_bmp: &temporary.path().join(format!("skin-{red}-parts.bmp")),
                normal_map: None,
                material_response: Some(&response),
                layer_mask: None,
            },
        ))?;
        let bytes = std::fs::read(response)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
        assert!(pixel[2] <= 1, "skin must ignore metal B=254");
        assert!(
            pixel[1].abs_diff(140) <= 1,
            "skin roughness must be the authored G channel"
        );
        skin_lit.push(std::fs::read(lit)?);
    }
    assert_eq!(
        skin_lit[0], skin_lit[1],
        "skin occlusion stays one regardless of packed R"
    );
    Ok(())
}

/// The game's Ver2 grime rule on the plate of `cd_phm_00_vest_0047_04`: rust
/// (roughness 0.96, metal 0) over polished steel (roughness 0.18, metal 1) where
/// `_detailMaskTexture` green passes the layer's ramp (0.576 to 1.0, intensity
/// byte 0x8E), not at one constant weight.
#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_ver2_grime_follows_the_detail_mask_ramp() -> TestResult {
    use cdmw_render_wgpu::{
        DETAIL_MASK_SLOT, GRIME_SLOT, LayerEntryUniform, LayerTexture, LayerUniform,
        MaterialLayerSet,
    };
    use cdmw_texture::{TextureRole, encode_rgba8_dds};
    let mut snapshot = triangle_application()?
        .mesh
        .as_ref()
        .unwrap()
        .draw_snapshot();
    snapshot.positions = vec![
        [-1.0, -1.0, 0.0],
        [1.0, -1.0, 0.0],
        [1.0, 1.0, 0.0],
        [-1.0, 1.0, 0.0],
    ];
    snapshot.normals = vec![[0.0, 0.0, 1.0]; 4];
    snapshot.uvs = vec![[0.5, 0.5]; 4];
    snapshot.shader_masks = vec![[1.0, 1.0, 0.0]; 4];
    snapshot.indices = vec![0, 1, 2, 0, 2, 3];
    snapshot.triangle_materials = vec![0, 0];
    let texture = |pixel: [u8; 4], role| -> Result<LayerTexture, cdmw_texture::TextureError> {
        let bytes = encode_rgba8_dds(1, 1, &pixel, role)?;
        let sha = cdmw_texture::inspect_dds(&bytes, role)?.source_sha256;
        Ok(LayerTexture {
            bytes: Arc::from(bytes),
            role,
            source_sha256: sha,
        })
    };
    let linear = |value: f32| {
        if value <= 0.04045 {
            value / 12.92
        } else {
            ((value + 0.055) / 1.055).powf(2.4)
        }
    };
    let srgb = |value: f32| {
        if value <= 0.003_130_8 {
            value * 12.92
        } else {
            1.055 * value.powf(1.0 / 2.4) - 0.055
        }
    };
    let steel = [128_u8, 128, 128];
    let rust = [200_u8, 100, 50];
    let ownership = vec![vec![0]];
    let base = encode_rgba8_dds(1, 1, &[0, 255, 0, 255], TextureRole::BaseColor)?;
    let textures = [HeadlessMaterialTexture {
        bytes: &base,
        role: TextureRole::BaseColor,
        material_indices_by_lod: &ownership,
    }];
    let temporary = tempdir()?;
    let intensity = 142.0 * 2.0 / 255.0;
    // (name, detail mask green, grime tint, expected grime weight)
    for (name, green, tint, weight) in [
        ("below the ramp", 100_u8, [1.0, 1.0, 1.0, 0.0], 0.0_f32),
        ("half way", 201, [1.0, 1.0, 1.0, 0.0], 0.5 * intensity),
        ("full", 255, [1.0, 1.0, 1.0, 0.0], 1.0),
        ("full and tinted", 255, [0.698, 0.643, 0.643, 1.0], 1.0),
    ] {
        let mut layer = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [1, 0, 0, 0],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        layer.textures[0] = Some(texture([255, 0, 0, 255], TextureRole::LayerMask)?);
        layer.textures[1] = Some(texture(
            [steel[0], steel[1], steel[2], 255],
            TextureRole::BaseColor,
        )?);
        layer.textures[3] = Some(texture([255, 46, 255, 255], TextureRole::Material)?);
        layer.textures[DETAIL_MASK_SLOT] =
            Some(texture([0, green, 0, 255], TextureRole::LayerMask)?);
        layer.textures[GRIME_SLOT] = Some(texture(
            [rust[0], rust[1], rust[2], 255],
            TextureRole::BaseColor,
        )?);
        layer.textures[GRIME_SLOT + 2] = Some(texture([255, 245, 0, 255], TextureRole::Material)?);
        layer.uniform.layers[0] = LayerEntryUniform {
            dye: [1.0, 1.0, 1.0, 0.0],
            affine: [1.0, 0.0, 0.0, 1.0],
            // Flags 15: the layer's colour, normal and response all count.
            offset: [0.0, 0.0, 15.0, 0.0],
            properties: [1.0, 0.2158, 1.0, 0.0],
            grime_affine: [1.0, 0.0, 0.0, 1.0],
            grime_offset: [0.0, 0.0, 147.0 / 255.0, 1.0],
            grime_tint: tint,
            grime: [intensity, 1.0, 0.0, 0.0],
            ..Default::default()
        };
        let colour = temporary.path().join(format!("{name}-base.bmp"));
        let response = temporary.path().join(format!("{name}-response.bmp"));
        pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
            &snapshot,
            &textures,
            &[],
            &[layer],
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                ..Default::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &temporary.path().join(format!("{name}-lit.bmp")),
                base_color_bmp: &colour,
                part_id_bmp: &temporary.path().join(format!("{name}-parts.bmp")),
                normal_map: None,
                material_response: Some(&response),
                layer_mask: None,
            },
        ))?;
        let grime: [f32; 3] = std::array::from_fn(|k| linear(f32::from(rust[k]) / 255.0));
        let luma = 0.299 * grime[0] + 0.587 * grime[1] + 0.114 * grime[2];
        let bytes = std::fs::read(colour)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
        for channel in 0..3 {
            let grey = srgb(grime[channel] + (luma - grime[channel]) * 0.8);
            let blend = tint[channel];
            let overlaid = if grey < 0.5 {
                2.0 * grey * blend
            } else {
                1.0 - 2.0 * (1.0 - grey) * (1.0 - blend)
            };
            let soiled = grime[channel] + (linear(overlaid) - grime[channel]) * tint[3];
            let clean = linear(f32::from(steel[channel]) / 255.0);
            let expected = clean + (soiled - clean) * weight;
            let drawn = linear(f32::from(pixel[2 - channel]) / 255.0);
            assert!(
                (drawn - expected).abs() <= 0.012,
                "{name}: channel {channel}, {drawn} != {expected}"
            );
        }
        let bytes = std::fs::read(response)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
        let roughness = 46.0 + (245.0 - 46.0) * weight;
        let metal = 255.0 * (1.0 - weight);
        assert!(
            (f32::from(pixel[1]) - roughness).abs() <= 3.0,
            "{name}: roughness {} != {roughness}",
            pixel[1]
        );
        assert!(
            (f32::from(pixel[2]) - metal).abs() <= 3.0,
            "{name}: metal {} != {metal}",
            pixel[2]
        );
    }
    Ok(())
}

/// The game's legacy dye on the GPU: `_dyeingColorMaskR/G/B` through
/// `_maskTexture`, whose alpha shades the dye (0.5 neutral). The tunic of
/// `cd_m0001_00_no_phm_ub_43007` (cream base, R `#4a4639ff`, G `#a35835d4`) drew
/// undyed. A colour-only binding recolours the base and leaves the response
/// maps to the surface shader; mode 4 lays one detail layer over the dyed base.
#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_legacy_dye_follows_the_mask_and_its_alpha() -> TestResult {
    use cdmw_render_wgpu::{
        LAYER_CONTROL_COLOUR_ONLY, LAYER_MODE_LEGACY, LayerEntryUniform, LayerTexture,
        LayerUniform, MaterialLayerSet,
    };
    use cdmw_texture::{TextureRole, encode_rgba8_dds};
    let mut snapshot = triangle_application()?
        .mesh
        .as_ref()
        .unwrap()
        .draw_snapshot();
    snapshot.positions = vec![
        [-1.0, -1.0, 0.0],
        [1.0, -1.0, 0.0],
        [1.0, 1.0, 0.0],
        [-1.0, 1.0, 0.0],
    ];
    snapshot.normals = vec![[0.0, 0.0, 1.0]; 4];
    snapshot.uvs = vec![[0.5, 0.5]; 4];
    snapshot.shader_masks = vec![[1.0, 1.0, 0.0]; 4];
    snapshot.indices = vec![0, 1, 2, 0, 2, 3];
    snapshot.triangle_materials = vec![0, 0];
    let texture = |pixel: [u8; 4], role| -> Result<LayerTexture, cdmw_texture::TextureError> {
        let bytes = encode_rgba8_dds(1, 1, &pixel, role)?;
        let sha = cdmw_texture::inspect_dds(&bytes, role)?.source_sha256;
        Ok(LayerTexture {
            bytes: Arc::from(bytes),
            role,
            source_sha256: sha,
        })
    };
    let linear = |value: f32| {
        if value <= 0.04045 {
            value / 12.92
        } else {
            ((value + 0.055) / 1.055).powf(2.4)
        }
    };
    let srgb = |value: f32| {
        if value <= 0.003_130_8 {
            value * 12.92
        } else {
            1.055 * value.powf(1.0 / 2.4) - 0.055
        }
    };
    let overlay = |base: f32, blend: f32| {
        if base < 0.5 {
            2.0 * base * blend
        } else {
            1.0 - 2.0 * (1.0 - base) * (1.0 - blend)
        }
    };
    let cream = [179_u8, 163, 141];
    let weave = [120_u8, 90, 60, 153];
    let layer_dye = [0.2_f32, 0.4, 0.8, 0.5];
    let dyes = [
        [74.0 / 255.0, 70.0 / 255.0, 57.0 / 255.0, 1.0_f32],
        [163.0 / 255.0, 88.0 / 255.0, 53.0 / 255.0, 212.0 / 255.0],
        [0.0, 0.0, 0.0, 0.0],
    ];
    let ownership = vec![vec![0]];
    let base = encode_rgba8_dds(
        1,
        1,
        &[cream[0], cream[1], cream[2], 255],
        TextureRole::BaseColor,
    )?;
    let surface = encode_rgba8_dds(1, 1, &[255, 200, 40, 255], TextureRole::Material)?;
    let textures = [
        HeadlessMaterialTexture {
            bytes: &base,
            role: TextureRole::BaseColor,
            material_indices_by_lod: &ownership,
        },
        HeadlessMaterialTexture {
            bytes: &surface,
            role: TextureRole::Material,
            material_indices_by_lod: &ownership,
        },
    ];
    let temporary = tempdir()?;
    let capture = |name: &str,
                   layers: &[MaterialLayerSet]|
     -> Result<([u8; 3], [u8; 3]), Box<dyn std::error::Error>> {
        let colour = temporary.path().join(format!("{name}-base.bmp"));
        let response = temporary.path().join(format!("{name}-response.bmp"));
        pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
            &snapshot,
            &textures,
            &[],
            layers,
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                ..Default::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &temporary.path().join(format!("{name}-lit.bmp")),
                base_color_bmp: &colour,
                part_id_bmp: &temporary.path().join(format!("{name}-parts.bmp")),
                normal_map: None,
                material_response: Some(&response),
                layer_mask: None,
            },
        ))?;
        let read = |path: &std::path::Path| -> Result<[u8; 3], Box<dyn std::error::Error>> {
            let bytes = std::fs::read(path)?;
            let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
            Ok([pixel[2], pixel[1], pixel[0]])
        };
        Ok((read(&colour)?, read(&response)?))
    };
    let (plain_colour, plain_response) = capture("plain", &[])?;
    for channel in 0..3 {
        assert!(
            plain_colour[channel].abs_diff(cream[channel]) <= 2,
            "undyed base"
        );
    }
    // (name, mask texel, with a detail layer on G)
    for (name, mask, layered) in [
        ("dye R at neutral shade", [255_u8, 0, 0, 128], false),
        ("dye G by its alpha", [0, 255, 0, 128], false),
        ("no dye where the mask is empty", [0, 0, 0, 128], false),
        ("the mask's alpha darkens the dye", [255, 0, 0, 64], false),
        ("the alpha is the overlay's base", [0, 255, 0, 64], false),
        ("the mask's alpha lightens the dye", [255, 0, 0, 220], false),
        ("layer G over the dyed base", [64, 255, 0, 128], true),
    ] {
        let mut layer = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                seeds: dyes,
                base_color: [1.0; 4],
                control: [
                    LAYER_MODE_LEGACY,
                    0,
                    0,
                    if layered {
                        0
                    } else {
                        LAYER_CONTROL_COLOUR_ONLY
                    },
                ],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        layer.textures[0] = Some(texture(mask, TextureRole::LayerMask)?);
        if layered {
            layer.textures[4] = Some(texture(weave, TextureRole::BaseColor)?);
            layer.uniform.layers[1] = LayerEntryUniform {
                dye: layer_dye,
                affine: [1.0, 0.0, 0.0, 1.0],
                // Flags 1: colour only, so the response stays the base's.
                offset: [0.0, 0.0, 1.0, 0.0],
                properties: [0.5, 0.2, 1.0, 0.0],
                ..Default::default()
            };
        }
        let (colour, response) = capture(name, &[layer])?;
        let m: [f32; 4] = std::array::from_fn(|k| f32::from(mask[k]) / 255.0);
        let mut c: [f32; 4] = std::array::from_fn(|k| dyes[0][k] * m[0]);
        c = std::array::from_fn(|k| c[k] + (dyes[1][k] - c[k]) * m[1]);
        c = std::array::from_fn(|k| c[k] + (dyes[2][k] - c[k]) * m[2]);
        let texel: [f32; 3] = std::array::from_fn(|k| linear(f32::from(weave[k]) / 255.0));
        let luma = 0.299 * texel[0] + 0.587 * texel[1] + 0.114 * texel[2];
        for channel in 0..3 {
            let base = linear(f32::from(cream[channel]) / 255.0);
            let mut expected = base + (linear(overlay(m[3], c[channel])) - base) * c[3];
            if layered {
                let grey = srgb(texel[channel] + (luma - texel[channel]) * 0.8);
                let tinted = texel[channel]
                    + (linear(overlay(grey, layer_dye[channel])) - texel[channel]) * layer_dye[3];
                expected += (tinted - expected) * (f32::from(weave[3]) / 255.0 * 0.5);
            }
            let drawn = linear(f32::from(colour[channel]) / 255.0);
            assert!(
                (drawn - expected).abs() <= 0.012,
                "{name}: channel {channel}, {drawn} != {expected}"
            );
        }
        if !layered {
            // The response picture is metal, roughness and specular colour; the
            // last follows the albedo, so only the first two must stay.
            assert_eq!(
                response[..2],
                plain_response[..2],
                "{name}: a colour-only binding leaves metal and roughness alone"
            );
        }
    }
    Ok(())
}

/// The game's Ver2 overlay step on the GPU: after grime and scratch every pixel
/// becomes overlay(base = `_overlayColorTexture`, blend = albedo) on display
/// values, with the map's luma for a layer that asks. Without the step bit (a
/// wrapper without the map) the layer draws as before.
#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_ver2_overlay_colour_map_follows_the_game() -> TestResult {
    use cdmw_render_wgpu::{
        LAYER_CONTROL_OVERLAY, LAYER_CONTROL_OVERLAY_LUMA, LayerEntryUniform, LayerTexture,
        LayerUniform, MaterialLayerSet, OVERLAY_SLOT,
    };
    use cdmw_texture::{TextureRole, encode_rgba8_dds};
    let mut snapshot = triangle_application()?
        .mesh
        .as_ref()
        .unwrap()
        .draw_snapshot();
    snapshot.positions = vec![
        [-1.0, -1.0, 0.0],
        [1.0, -1.0, 0.0],
        [1.0, 1.0, 0.0],
        [-1.0, 1.0, 0.0],
    ];
    snapshot.normals = vec![[0.0, 0.0, 1.0]; 4];
    snapshot.uvs = vec![[0.5, 0.5]; 4];
    snapshot.shader_masks = vec![[1.0, 1.0, 0.0]; 4];
    snapshot.indices = vec![0, 1, 2, 0, 2, 3];
    snapshot.triangle_materials = vec![0, 0];
    let texture = |pixel: [u8; 4], role| -> Result<LayerTexture, cdmw_texture::TextureError> {
        let bytes = encode_rgba8_dds(1, 1, &pixel, role)?;
        let sha = cdmw_texture::inspect_dds(&bytes, role)?.source_sha256;
        Ok(LayerTexture {
            bytes: Arc::from(bytes),
            role,
            source_sha256: sha,
        })
    };
    let linear = |value: f32| {
        if value <= 0.04045 {
            value / 12.92
        } else {
            ((value + 0.055) / 1.055).powf(2.4)
        }
    };
    let cloth = [40_u8, 110, 60];
    let lace = [230_u8, 190, 90];
    let ownership = vec![vec![0]];
    let base = encode_rgba8_dds(1, 1, &[0, 255, 0, 255], TextureRole::BaseColor)?;
    let textures = [HeadlessMaterialTexture {
        bytes: &base,
        role: TextureRole::BaseColor,
        material_indices_by_lod: &ownership,
    }];
    let temporary = tempdir()?;
    // (name, control bits, the wrapper's map, expected O; None: no overlay step)
    for (name, bits, map, over) in [
        ("no step", 0, None, None),
        (
            "the map's colour",
            LAYER_CONTROL_OVERLAY,
            Some(lace),
            Some([230.0 / 255.0, 190.0 / 255.0, 90.0 / 255.0]),
        ),
        (
            "a neutral map",
            LAYER_CONTROL_OVERLAY,
            Some([128, 128, 128]),
            Some([128.0 / 255.0; 3]),
        ),
        (
            "the map's luma for layer R",
            LAYER_CONTROL_OVERLAY | LAYER_CONTROL_OVERLAY_LUMA,
            Some(lace),
            Some([(0.299 * 230.0 + 0.587 * 190.0 + 0.114 * 90.0) / 255.0; 3]),
        ),
        (
            "luma asked by layer G only",
            LAYER_CONTROL_OVERLAY | (LAYER_CONTROL_OVERLAY_LUMA * 2),
            Some(lace),
            Some([230.0 / 255.0, 190.0 / 255.0, 90.0 / 255.0]),
        ),
    ] {
        let mut layer = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [1, 0, 0, bits],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        layer.textures[0] = Some(texture([255, 0, 0, 255], TextureRole::LayerMask)?);
        layer.textures[1] = Some(texture(
            [cloth[0], cloth[1], cloth[2], 255],
            TextureRole::BaseColor,
        )?);
        if let Some(map) = map {
            layer.textures[OVERLAY_SLOT] = Some(texture(
                [map[0], map[1], map[2], 255],
                TextureRole::LayerMask,
            )?);
        }
        layer.uniform.layers[0] = LayerEntryUniform {
            dye: [1.0, 1.0, 1.0, 0.0],
            affine: [1.0, 0.0, 0.0, 1.0],
            offset: [0.0, 0.0, 15.0, 0.0],
            properties: [1.0, 0.2, 1.0, 0.0],
            ..Default::default()
        };
        let colour = temporary.path().join(format!("{name}-base.bmp"));
        pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
            &snapshot,
            &textures,
            &[],
            &[layer],
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                ..Default::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &temporary.path().join(format!("{name}-lit.bmp")),
                base_color_bmp: &colour,
                part_id_bmp: &temporary.path().join(format!("{name}-parts.bmp")),
                normal_map: None,
                material_response: None,
                layer_mask: None,
            },
        ))?;
        let bytes = std::fs::read(colour)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
        for channel in 0..3 {
            let albedo = f32::from(cloth[channel]) / 255.0;
            let expected = linear(match over {
                None => albedo,
                Some(over) if over[channel] < 0.5 => 2.0 * over[channel] * albedo,
                Some(over) => 1.0 - 2.0 * (1.0 - over[channel]) * (1.0 - albedo),
            });
            let drawn = linear(f32::from(pixel[2 - channel]) / 255.0);
            assert!(
                (drawn - expected).abs() <= 0.012,
                "{name}: channel {channel}, {drawn} != {expected}"
            );
        }
    }
    Ok(())
}

/// The game's Ver2 blend layer on the GPU (its "symbol", the griffin on a great
/// helm): `_detailDiffuseBlend` dyed as a colour layer and laid over the finished
/// colour by its alpha times its opacity byte, at one place of the mesh UV. It
/// is not tiled: outside 0.005 to 0.995 of its own UV nothing is drawn.
#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_ver2_blend_layer_is_placed_once() -> TestResult {
    use cdmw_render_wgpu::{
        BLEND_SLOT, LayerEntryUniform, LayerTexture, LayerUniform, MaterialLayerSet,
    };
    use cdmw_texture::{TextureRole, encode_rgba8_dds};
    let mut snapshot = triangle_application()?
        .mesh
        .as_ref()
        .unwrap()
        .draw_snapshot();
    snapshot.positions = vec![
        [-1.0, -1.0, 0.0],
        [1.0, -1.0, 0.0],
        [1.0, 1.0, 0.0],
        [-1.0, 1.0, 0.0],
    ];
    snapshot.normals = vec![[0.0, 0.0, 1.0]; 4];
    snapshot.uvs = vec![[0.5, 0.5]; 4];
    snapshot.shader_masks = vec![[1.0, 1.0, 0.0]; 4];
    snapshot.indices = vec![0, 1, 2, 0, 2, 3];
    snapshot.triangle_materials = vec![0, 0];
    let texture = |pixel: [u8; 4], role| -> Result<LayerTexture, cdmw_texture::TextureError> {
        let bytes = encode_rgba8_dds(1, 1, &pixel, role)?;
        let sha = cdmw_texture::inspect_dds(&bytes, role)?.source_sha256;
        Ok(LayerTexture {
            bytes: Arc::from(bytes),
            role,
            source_sha256: sha,
        })
    };
    let linear = |value: f32| {
        if value <= 0.04045 {
            value / 12.92
        } else {
            ((value + 0.055) / 1.055).powf(2.4)
        }
    };
    let srgb = |value: f32| {
        if value <= 0.003_130_8 {
            value * 12.92
        } else {
            1.055 * value.powf(1.0 / 2.4) - 0.055
        }
    };
    let canvas = [200_u8, 190, 170];
    let emblem = [150_u8, 40, 30, 204];
    let ownership = vec![vec![0]];
    let base = encode_rgba8_dds(1, 1, &[0, 255, 0, 255], TextureRole::BaseColor)?;
    let textures = [HeadlessMaterialTexture {
        bytes: &base,
        role: TextureRole::BaseColor,
        material_indices_by_lod: &ownership,
    }];
    let temporary = tempdir()?;
    // (name, UV offset, dye, opacity, presence, whether it draws)
    for (name, offset, dye, opacity, presence, draws) in [
        ("absent", 0.0, [1.0, 1.0, 1.0, 0.0], 1.0, 0.0, false),
        ("its own colour", 0.0, [1.0, 1.0, 1.0, 0.0], 1.0, 1.0, true),
        (
            "half the opacity byte",
            0.0,
            [1.0, 1.0, 1.0, 0.0],
            0.5,
            1.0,
            true,
        ),
        ("dyed", 0.0, [0.302, 0.102, 0.102, 1.0], 1.0, 1.0, true),
        ("not tiled", 2.0, [1.0, 1.0, 1.0, 0.0], 1.0, 1.0, false),
    ] {
        let mut layer = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [1, 0, 0, 0],
                blend_dye: dye,
                blend_affine: [1.0, 0.0, 0.0, 1.0],
                blend_offset: [offset, 0.0, opacity, presence],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        layer.textures[0] = Some(texture([255, 0, 0, 255], TextureRole::LayerMask)?);
        layer.textures[1] = Some(texture(
            [canvas[0], canvas[1], canvas[2], 255],
            TextureRole::BaseColor,
        )?);
        layer.textures[BLEND_SLOT] = Some(texture(emblem, TextureRole::BaseColor)?);
        layer.uniform.layers[0] = LayerEntryUniform {
            dye: [1.0, 1.0, 1.0, 0.0],
            affine: [1.0, 0.0, 0.0, 1.0],
            offset: [0.0, 0.0, 15.0, 0.0],
            properties: [1.0, 0.2, 1.0, 0.0],
            ..Default::default()
        };
        let colour = temporary.path().join(format!("{name}-base.bmp"));
        pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
            &snapshot,
            &textures,
            &[],
            &[layer],
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                ..Default::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &temporary.path().join(format!("{name}-lit.bmp")),
                base_color_bmp: &colour,
                part_id_bmp: &temporary.path().join(format!("{name}-parts.bmp")),
                normal_map: None,
                material_response: None,
                layer_mask: None,
            },
        ))?;
        let bytes = std::fs::read(colour)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
        let texel: [f32; 3] = std::array::from_fn(|k| linear(f32::from(emblem[k]) / 255.0));
        let luma = 0.299 * texel[0] + 0.587 * texel[1] + 0.114 * texel[2];
        let amount = if draws {
            f32::from(emblem[3]) / 255.0 * opacity
        } else {
            0.0
        };
        for channel in 0..3 {
            let under = linear(f32::from(canvas[channel]) / 255.0);
            let grey = srgb(texel[channel] + (luma - texel[channel]) * 0.8);
            let overlaid = if grey < 0.5 {
                2.0 * grey * dye[channel]
            } else {
                1.0 - 2.0 * (1.0 - grey) * (1.0 - dye[channel])
            };
            let dyed = texel[channel] + (linear(overlaid) - texel[channel]) * dye[3];
            let expected = under + (dyed - under) * amount;
            let drawn = linear(f32::from(pixel[2 - channel]) / 255.0);
            assert!(
                (drawn - expected).abs() <= 0.012,
                "{name}: channel {channel}, {drawn} != {expected}"
            );
        }
    }
    Ok(())
}

/// The Ver2 symbol's roughness and metal on the GPU (fix 16a; permutation
/// d4ae32939fa23e46, %1884-%1908): where the symbol is drawn, each moves by
/// wn times its step and, with flag bit 14, to `_detailMaterialBlend` .g and .b
/// by wn, with wn = (bit 12 ? colour alpha : 1) times the opacity byte. Outside
/// its one placement nothing moves.
#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_ver2_symbol_moves_roughness_and_metal() -> TestResult {
    use cdmw_render_wgpu::{
        BLEND_MATERIAL_SLOT, BLEND_SLOT, LayerEntryUniform, LayerTexture, LayerUniform,
        MaterialLayerSet,
    };
    use cdmw_texture::{TextureRole, encode_rgba8_dds};
    let mut snapshot = triangle_application()?
        .mesh
        .as_ref()
        .unwrap()
        .draw_snapshot();
    snapshot.positions = vec![
        [-1.0, -1.0, 0.0],
        [1.0, -1.0, 0.0],
        [1.0, 1.0, 0.0],
        [-1.0, 1.0, 0.0],
    ];
    snapshot.normals = vec![[0.0, 0.0, 1.0]; 4];
    snapshot.uvs = vec![[0.5, 0.5]; 4];
    snapshot.shader_masks = vec![[1.0, 1.0, 0.0]; 4];
    snapshot.indices = vec![0, 1, 2, 0, 2, 3];
    snapshot.triangle_materials = vec![0, 0];
    let texture = |pixel: [u8; 4], role| -> Result<LayerTexture, cdmw_texture::TextureError> {
        let bytes = encode_rgba8_dds(1, 1, &pixel, role)?;
        let sha = cdmw_texture::inspect_dds(&bytes, role)?.source_sha256;
        Ok(LayerTexture {
            bytes: Arc::from(bytes),
            role,
            source_sha256: sha,
        })
    };
    let ownership = vec![vec![0]];
    let base = encode_rgba8_dds(1, 1, &[0, 255, 0, 255], TextureRole::BaseColor)?;
    let textures = [HeadlessMaterialTexture {
        bytes: &base,
        role: TextureRole::BaseColor,
        material_indices_by_lod: &ownership,
    }];
    let temporary = tempdir()?;
    let emblem_alpha = 204_u8;
    let symbol_material = [0_u8, 30, 220, 255];
    // (name, UV offset, steps, alpha weighs, material map, whether it draws)
    for (name, offset, steps, alpha, map, draws) in [
        ("steps", 0.0, [0.25_f32, 0.5], 0.0, 0.0, true),
        (
            "alpha weighs, material map",
            0.0,
            [0.0, 0.0],
            1.0,
            1.0,
            true,
        ),
        ("both", 0.0, [-0.25, 0.25], 1.0, 1.0, true),
        ("not tiled", 2.0, [0.25, 0.5], 0.0, 1.0, false),
    ] {
        let mut layer = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [1, 0, 0, 0],
                blend_dye: [1.0, 1.0, 1.0, 0.0],
                blend_affine: [1.0, 0.0, 0.0, 1.0],
                blend_offset: [offset, 0.0, 1.0, 1.0],
                blend_surface: [1.0, 0.0, steps[0], steps[1]],
                blend_switches: [alpha, 0.0, map, 0.0],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        layer.textures[0] = Some(texture([255, 0, 0, 255], TextureRole::LayerMask)?);
        layer.textures[1] = Some(texture([128, 128, 128, 255], TextureRole::BaseColor)?);
        layer.textures[3] = Some(texture([255, 128, 100, 255], TextureRole::Material)?);
        layer.textures[BLEND_SLOT] = Some(texture(
            [150, 40, 30, emblem_alpha],
            TextureRole::BaseColor,
        )?);
        layer.textures[BLEND_MATERIAL_SLOT] =
            Some(texture(symbol_material, TextureRole::Material)?);
        layer.uniform.layers[0] = LayerEntryUniform {
            dye: [1.0, 1.0, 1.0, 0.0],
            affine: [1.0, 0.0, 0.0, 1.0],
            offset: [0.0, 0.0, 15.0, 0.0],
            properties: [1.0, 0.2158, 1.0, 0.0],
            ..Default::default()
        };
        let response = temporary.path().join(format!("{name}-response.bmp"));
        pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
            &snapshot,
            &textures,
            &[],
            &[layer],
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                ..Default::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &temporary.path().join(format!("{name}-lit.bmp")),
                base_color_bmp: &temporary.path().join(format!("{name}-base.bmp")),
                part_id_bmp: &temporary.path().join(format!("{name}-parts.bmp")),
                normal_map: None,
                material_response: Some(&response),
                layer_mask: None,
            },
        ))?;
        let bytes = std::fs::read(response)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
        let weight = if !draws {
            0.0
        } else if alpha > 0.5 {
            f32::from(emblem_alpha) / 255.0
        } else {
            1.0
        };
        let take = weight * map;
        let rough = 128.0 / 255.0;
        let metal = 100.0 / 255.0;
        let roughness =
            (rough + weight * steps[0] + take * (30.0 / 255.0 - rough)).clamp(0.045, 1.0);
        let metalness =
            (metal + weight * steps[1] + take * (220.0 / 255.0 - metal)).clamp(0.0, 1.0);
        assert!(
            (f32::from(pixel[1]) - roughness * 255.0).abs() <= 3.0,
            "{name}: roughness {} != {}",
            pixel[1],
            roughness * 255.0
        );
        assert!(
            (f32::from(pixel[2]) - metalness * 255.0).abs() <= 3.0,
            "{name}: metal {} != {}",
            pixel[2],
            metalness * 255.0
        );
    }
    Ok(())
}

/// The game reads green and blue of `_detailMaterialMask*` only (roughness and
/// metal; `shader_inputs.json`, every family and permutation). CDMW summed the
/// red channel as occlusion on the layer path, so a layer's `_sp` red darkened
/// the lit picture. Now it changes nothing, on the Ver2 rule (mode 1) and the
/// masked overlays (mode 2) alike.
#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_layer_sp_red_is_no_occlusion() -> TestResult {
    use cdmw_render_wgpu::{LayerEntryUniform, LayerTexture, LayerUniform, MaterialLayerSet};
    use cdmw_texture::{TextureRole, encode_rgba8_dds};
    let mut snapshot = triangle_application()?
        .mesh
        .as_ref()
        .unwrap()
        .draw_snapshot();
    snapshot.positions = vec![
        [-1.0, -1.0, 0.0],
        [1.0, -1.0, 0.0],
        [1.0, 1.0, 0.0],
        [-1.0, 1.0, 0.0],
    ];
    snapshot.normals = vec![[0.0, 0.0, 1.0]; 4];
    snapshot.uvs = vec![[0.0, 1.0], [1.0, 1.0], [1.0, 0.0], [0.0, 0.0]];
    snapshot.shader_masks = vec![[1.0, 1.0, 0.0]; 4];
    snapshot.indices = vec![0, 1, 2, 0, 2, 3];
    snapshot.triangle_materials = vec![0, 0];
    let texture = |pixel: [u8; 4], role| -> Result<LayerTexture, cdmw_texture::TextureError> {
        let bytes = encode_rgba8_dds(1, 1, &pixel, role)?;
        let sha = cdmw_texture::inspect_dds(&bytes, role)?.source_sha256;
        Ok(LayerTexture {
            bytes: Arc::from(bytes),
            role,
            source_sha256: sha,
        })
    };
    let ownership = vec![vec![0]];
    let base = encode_rgba8_dds(1, 1, &[0, 255, 0, 255], TextureRole::BaseColor)?;
    let textures = [HeadlessMaterialTexture {
        bytes: &base,
        role: TextureRole::BaseColor,
        material_indices_by_lod: &ownership,
    }];
    let temporary = tempdir()?;
    for mode in [1_u32, 2] {
        let mut lit = Vec::new();
        for red in [255_u8, 0] {
            let mut layer = MaterialLayerSet {
                lod_index: 0,
                material_index: 0,
                uniform: LayerUniform {
                    base_color: [1.0; 4],
                    control: [mode, 0, 0, 0],
                    ..Default::default()
                },
                textures: std::array::from_fn(|_| None),
            };
            layer.textures[0] = Some(texture([255, 0, 0, 255], TextureRole::LayerMask)?);
            layer.textures[1] = Some(texture([128, 128, 128, 255], TextureRole::BaseColor)?);
            layer.textures[3] = Some(texture([red, 128, 40, 255], TextureRole::Material)?);
            layer.uniform.layers[0] = LayerEntryUniform {
                dye: [1.0, 1.0, 1.0, 0.0],
                affine: [1.0, 0.0, 0.0, 1.0],
                offset: [0.0, 0.0, 15.0, 0.0],
                properties: [1.0, 0.2158, 1.0, 0.0],
                ..Default::default()
            };
            let name = format!("mode{mode}-red{red}");
            let path = temporary.path().join(format!("{name}-lit.bmp"));
            pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
                &snapshot,
                &textures,
                &[],
                &[layer],
                HeadlessMaterialCaptureOptions {
                    width: 96,
                    height: 96,
                    ..Default::default()
                },
                HeadlessMaterialCaptureOutput {
                    textured_bmp: &path,
                    base_color_bmp: &temporary.path().join(format!("{name}-base.bmp")),
                    part_id_bmp: &temporary.path().join(format!("{name}-parts.bmp")),
                    normal_map: None,
                    material_response: None,
                    layer_mask: None,
                },
            ))?;
            let bytes = std::fs::read(path)?;
            lit.push(bytes[54 + (48 * 96 + 48) * 4..][..3].to_vec());
        }
        assert!(
            lit[0].iter().zip(&lit[1]).all(|(a, b)| a.abs_diff(*b) <= 1),
            "mode {mode}: `_sp` red 255 lit {:?}, red 0 lit {:?}",
            lit[0],
            lit[1]
        );
    }
    Ok(())
}

/// The Ver2 layer normal (permutation d4ae32939fa23e46, %655-%732): the drawn
/// layer's normal d is laid over the surface's, N = normalize(lerp(N,
/// layering(N, d), w)) with w = opacity byte * (flag bit 4k ? alpha : 1) *
/// ceil(mask[k]). No constant scales it. CDMW blended d towards flat by w and
/// then took 70% of its slope.
#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_ver2_layer_normal_has_no_fixed_share() -> TestResult {
    use cdmw_render_wgpu::{LayerEntryUniform, LayerTexture, LayerUniform, MaterialLayerSet};
    use cdmw_texture::{TextureRole, encode_rgba8_dds};
    let mut snapshot = triangle_application()?
        .mesh
        .as_ref()
        .unwrap()
        .draw_snapshot();
    snapshot.positions = vec![
        [-1.0, -1.0, 0.0],
        [1.0, -1.0, 0.0],
        [1.0, 1.0, 0.0],
        [-1.0, 1.0, 0.0],
    ];
    snapshot.normals = vec![[0.0, 0.0, 1.0]; 4];
    snapshot.uvs = vec![[0.0, 1.0], [1.0, 1.0], [1.0, 0.0], [0.0, 0.0]];
    snapshot.shader_masks = vec![[1.0, 1.0, 0.0]; 4];
    snapshot.indices = vec![0, 1, 2, 0, 2, 3];
    snapshot.triangle_materials = vec![0, 0];
    let texture = |pixel: [u8; 4], role| -> Result<LayerTexture, cdmw_texture::TextureError> {
        let bytes = encode_rgba8_dds(1, 1, &pixel, role)?;
        let sha = cdmw_texture::inspect_dds(&bytes, role)?.source_sha256;
        Ok(LayerTexture {
            bytes: Arc::from(bytes),
            role,
            source_sha256: sha,
        })
    };
    let ownership = vec![vec![0]];
    let base = encode_rgba8_dds(1, 1, &[0, 255, 0, 255], TextureRole::BaseColor)?;
    let textures = [HeadlessMaterialTexture {
        bytes: &base,
        role: TextureRole::BaseColor,
        material_indices_by_lod: &ownership,
    }];
    let temporary = tempdir()?;
    // A steep layer normal: x = 250 / 255 * 2 - 1, y = 0, z rebuilt.
    let x = 250.0_f32 / 255.0 * 2.0 - 1.0;
    let z = (1.0 - x * x).max(0.0).sqrt();
    for opacity in [1.0_f32, 0.5] {
        let mut layer = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [1, 0, 0, 0],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        layer.textures[0] = Some(texture([255, 0, 0, 255], TextureRole::LayerMask)?);
        layer.textures[1] = Some(texture([128, 128, 128, 255], TextureRole::BaseColor)?);
        layer.textures[2] = Some(texture([250, 128, 0, 255], TextureRole::Normal)?);
        layer.textures[3] = Some(texture([255, 128, 40, 255], TextureRole::Material)?);
        layer.uniform.layers[0] = LayerEntryUniform {
            dye: [1.0, 1.0, 1.0, 0.0],
            affine: [1.0, 0.0, 0.0, 1.0],
            offset: [0.0, 0.0, 15.0, 0.0],
            // Encoding 1: red and green, z rebuilt.
            properties: [opacity, 0.2158, 1.0, 1.0],
            ..Default::default()
        };
        let name = format!("opacity{opacity}");
        let path = temporary.path().join(format!("{name}-normal.bmp"));
        pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
            &snapshot,
            &textures,
            &[],
            &[layer],
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                ..Default::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &temporary.path().join(format!("{name}-lit.bmp")),
                base_color_bmp: &temporary.path().join(format!("{name}-base.bmp")),
                part_id_bmp: &temporary.path().join(format!("{name}-parts.bmp")),
                normal_map: Some(&path),
                material_response: None,
                layer_mask: None,
            },
        ))?;
        let bytes = std::fs::read(path)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
        // Over a flat surface the layering returns d, so N = normalize(lerp((0,0,1), d, w)).
        let v = [opacity * x, 1.0 - opacity + opacity * z];
        let expected = v[1] / (v[0] * v[0] + v[1] * v[1]).sqrt();
        let drawn = (f32::from(pixel[0]) / 255.0 * 2.0 - 1.0).abs();
        assert!(
            (drawn - expected).abs() <= 0.02,
            "opacity {opacity}: the normal's z {drawn} != {expected}"
        );
    }
    Ok(())
}

/// The layer path states roughness and metal per texel from the layers' own
/// `_sp` maps, as the game reads them. The surface shader did not count them as
/// source maps: a metal texel of a part classed cloth (the brass buttons of the
/// leather suit cd_phm_00_ub_00_0501) got no metal reflection and drew flat and
/// pale, and every texel of a part classed metal reflected as metal whatever its
/// map said. Now the texel's metal decides, whatever the class.
#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_layer_metal_decides_the_reflection_whatever_the_class() -> TestResult {
    use cdmw_render_wgpu::{LayerEntryUniform, LayerTexture, LayerUniform, MaterialLayerSet};
    use cdmw_texture::{TextureRole, encode_rgba8_dds};
    let mut snapshot = triangle_application()?
        .mesh
        .as_ref()
        .unwrap()
        .draw_snapshot();
    snapshot.positions = vec![
        [-1.0, -1.0, 0.0],
        [1.0, -1.0, 0.0],
        [1.0, 1.0, 0.0],
        [-1.0, 1.0, 0.0],
    ];
    snapshot.normals = vec![[0.0, 0.0, 1.0]; 4];
    snapshot.uvs = vec![[0.0, 1.0], [1.0, 1.0], [1.0, 0.0], [0.0, 0.0]];
    snapshot.shader_masks = vec![[1.0, 1.0, 0.0]; 4];
    snapshot.indices = vec![0, 1, 2, 0, 2, 3];
    snapshot.triangle_materials = vec![0, 0];
    let texture = |pixel: [u8; 4], role| -> Result<LayerTexture, cdmw_texture::TextureError> {
        let bytes = encode_rgba8_dds(1, 1, &pixel, role)?;
        let sha = cdmw_texture::inspect_dds(&bytes, role)?.source_sha256;
        Ok(LayerTexture {
            bytes: Arc::from(bytes),
            role,
            source_sha256: sha,
        })
    };
    let ownership = vec![vec![0]];
    let base = encode_rgba8_dds(1, 1, &[0, 255, 0, 255], TextureRole::BaseColor)?;
    let textures = [HeadlessMaterialTexture {
        bytes: &base,
        role: TextureRole::BaseColor,
        material_indices_by_lod: &ownership,
    }];
    let temporary = tempdir()?;
    let mut lit = std::collections::BTreeMap::new();
    const METAL: u32 = 1;
    const CLOTH: u32 = 4;
    for (class, metal) in [(METAL, 255_u8), (CLOTH, 255), (METAL, 0), (CLOTH, 0)] {
        let factors = [HeadlessMaterialFactors {
            factors: MaterialPreviewFactors {
                category_code: Some(class),
                category_confidence: Some(1.0),
                ..MaterialPreviewFactors::default()
            },
            material_indices_by_lod: &ownership,
        }];
        let mut layer = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [1, 0, 0, 0],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        layer.textures[0] = Some(texture([255, 0, 0, 255], TextureRole::LayerMask)?);
        layer.textures[1] = Some(texture([200, 170, 110, 255], TextureRole::BaseColor)?);
        layer.textures[3] = Some(texture([255, 70, metal, 255], TextureRole::Material)?);
        layer.uniform.layers[0] = LayerEntryUniform {
            dye: [1.0, 1.0, 1.0, 0.0],
            affine: [1.0, 0.0, 0.0, 1.0],
            offset: [0.0, 0.0, 15.0, 0.0],
            properties: [1.0, 0.2158, 1.0, 0.0],
            ..Default::default()
        };
        let name = format!("class{class}-metal{metal}");
        let path = temporary.path().join(format!("{name}-lit.bmp"));
        pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
            &snapshot,
            &textures,
            &factors,
            &[layer],
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                ..Default::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &path,
                base_color_bmp: &temporary.path().join(format!("{name}-base.bmp")),
                part_id_bmp: &temporary.path().join(format!("{name}-parts.bmp")),
                normal_map: None,
                material_response: None,
                layer_mask: None,
            },
        ))?;
        let bytes = std::fs::read(path)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..3];
        lit.insert(
            (class, metal),
            pixel.iter().map(|v| f32::from(*v)).sum::<f32>(),
        );
    }
    // The texel's metal decides: a metal texel and a non-metal texel each draw
    // alike on a part classed metal and on one classed cloth (neutral studio;
    // before, the metal texel drew 363 against 302).
    for metal in [255_u8, 0] {
        let (metal_class, cloth_class) = (lit[&(METAL, metal)], lit[&(CLOTH, metal)]);
        assert!(
            (metal_class - cloth_class).abs() <= 0.05 * metal_class.max(cloth_class),
            "layer metal {metal}: a metal part drew {metal_class}, a cloth part {cloth_class}"
        );
    }
    Ok(())
}

/// The game's Ver2 scratch rule: where `_detailMaskTexture` red marks a scratch,
/// the drawn layer's roughness moves through its remaining range and its metal by
/// the plain step, and the scratch tint is overlaid on the colour.
#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_ver2_scratch_moves_roughness_and_metal_where_the_detail_mask_marks_it() -> TestResult {
    use cdmw_render_wgpu::{
        DETAIL_MASK_SLOT, LayerEntryUniform, LayerTexture, LayerUniform, MaterialLayerSet,
    };
    use cdmw_texture::{TextureRole, encode_rgba8_dds};
    let mut snapshot = triangle_application()?
        .mesh
        .as_ref()
        .unwrap()
        .draw_snapshot();
    snapshot.positions = vec![
        [-1.0, -1.0, 0.0],
        [1.0, -1.0, 0.0],
        [1.0, 1.0, 0.0],
        [-1.0, 1.0, 0.0],
    ];
    snapshot.normals = vec![[0.0, 0.0, 1.0]; 4];
    snapshot.uvs = vec![[0.5, 0.5]; 4];
    snapshot.shader_masks = vec![[1.0, 1.0, 0.0]; 4];
    snapshot.indices = vec![0, 1, 2, 0, 2, 3];
    snapshot.triangle_materials = vec![0, 0];
    let texture = |pixel: [u8; 4], role| -> Result<LayerTexture, cdmw_texture::TextureError> {
        let bytes = encode_rgba8_dds(1, 1, &pixel, role)?;
        let sha = cdmw_texture::inspect_dds(&bytes, role)?.source_sha256;
        Ok(LayerTexture {
            bytes: Arc::from(bytes),
            role,
            source_sha256: sha,
        })
    };
    let linear = |value: f32| {
        if value <= 0.04045 {
            value / 12.92
        } else {
            ((value + 0.055) / 1.055).powf(2.4)
        }
    };
    let ownership = vec![vec![0]];
    let base = encode_rgba8_dds(1, 1, &[0, 255, 0, 255], TextureRole::BaseColor)?;
    let textures = [HeadlessMaterialTexture {
        bytes: &base,
        role: TextureRole::BaseColor,
        material_indices_by_lod: &ownership,
    }];
    let temporary = tempdir()?;
    let tint = [200.0 / 255.0, 185.0 / 255.0, 180.0 / 255.0, 45.0 / 255.0];
    // (name, detail mask red, roughness byte, metal byte)
    for (name, red, rough_byte, metal_byte) in [
        ("no scratch", 0_u8, 0x9B_u8, 0xFF_u8),
        ("plate layer R", 255, 0x9B, 0xFF),
        ("half a scratch", 128, 0x9B, 0xFF),
        ("plate layer B", 255, 0x59, 0x7F),
    ] {
        let wear = f32::from(red) / 255.0;
        let steps = [rough_byte, metal_byte].map(|byte| f32::from(byte) * 2.0 / 255.0 - 1.0);
        let mut layer = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [1, 0, 0, 0],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        layer.textures[0] = Some(texture([255, 0, 0, 255], TextureRole::LayerMask)?);
        layer.textures[1] = Some(texture([128, 128, 128, 255], TextureRole::BaseColor)?);
        layer.textures[3] = Some(texture([255, 128, 100, 255], TextureRole::Material)?);
        layer.textures[DETAIL_MASK_SLOT] = Some(texture([red, 0, 0, 255], TextureRole::LayerMask)?);
        layer.uniform.layers[0] = LayerEntryUniform {
            dye: [1.0, 1.0, 1.0, 0.0],
            affine: [1.0, 0.0, 0.0, 1.0],
            // Flags 15: the layer's colour, normal and response all count.
            offset: [0.0, 0.0, 15.0, 0.0],
            properties: [1.0, 0.2158, 1.0, 0.0],
            scratch: [steps[0], steps[1], 1.0, 0.0],
            scratch_tint: tint,
            ..Default::default()
        };
        let colour = temporary.path().join(format!("{name}-base.bmp"));
        let response = temporary.path().join(format!("{name}-response.bmp"));
        pollster::block_on(cdmw_render_wgpu::run_headless_layered_material_capture(
            &snapshot,
            &textures,
            &[],
            &[layer],
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                ..Default::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &temporary.path().join(format!("{name}-lit.bmp")),
                base_color_bmp: &colour,
                part_id_bmp: &temporary.path().join(format!("{name}-parts.bmp")),
                normal_map: None,
                material_response: Some(&response),
                layer_mask: None,
            },
        ))?;
        let bytes = std::fs::read(colour)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
        let clean = linear(128.0 / 255.0);
        for channel in 0..3 {
            let overlaid = if wear < 0.5 {
                2.0 * wear * tint[channel]
            } else {
                1.0 - 2.0 * (1.0 - wear) * (1.0 - tint[channel])
            };
            let expected = clean + (linear(overlaid) - clean) * tint[3] * wear;
            let drawn = linear(f32::from(pixel[2 - channel]) / 255.0);
            assert!(
                (drawn - expected).abs() <= 0.012,
                "{name}: channel {channel}, {drawn} != {expected}"
            );
        }
        let bytes = std::fs::read(response)?;
        let pixel = &bytes[54 + (48 * 96 + 48) * 4..][..4];
        let rough = 128.0 / 255.0;
        let roughness = (rough + (1.0 - rough) * steps[0] * wear) * 255.0;
        let metal = ((100.0 / 255.0 + steps[1] * wear).clamp(0.0, 1.0)) * 255.0;
        assert!(
            (f32::from(pixel[1]) - roughness).abs() <= 3.0,
            "{name}: roughness {} != {roughness}",
            pixel[1]
        );
        assert!(
            (f32::from(pixel[2]) - metal).abs() <= 3.0,
            "{name}: metal {} != {metal}",
            pixel[2]
        );
    }
    Ok(())
}

#[test]
fn shader_controls_legacy_documents_have_unknown_vertex_masks() -> TestResult {
    let document = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("synthetic.dds"),
        MeshFormat::Pam,
    )?;
    let mut payload = serde_json::to_value(&document)?;
    payload["lods"][0]["submeshes"][0]
        .as_object_mut()
        .unwrap()
        .remove("shader_masks");
    let restored: MeshDocument = serde_json::from_value(payload)?;
    assert!(restored.lods[0].submeshes[0].shader_masks.is_empty());
    let mesh = WorkingMesh::from_document(&restored)?;
    assert!(
        mesh.draw_snapshot()
            .shader_masks
            .iter()
            .all(|mask| *mask == [1.0, 1.0, 0.0])
    );
    Ok(())
}

#[test]
#[ignore = "requires a D3D12 adapter"]
fn offscreen_face_selection_obeys_depth_xray_and_clear() -> TestResult {
    pollster::block_on(cdmw_render_wgpu::verify_face_selection_depth())?;
    Ok(())
}

pub(super) fn viewport() -> egui::Rect {
    egui::Rect::from_min_size(egui::pos2(0.0, 0.0), egui::vec2(800.0, 600.0))
}

pub(super) fn triangle_application() -> Result<LabApplication, Box<dyn std::error::Error>> {
    let document = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("synthetic.dds"),
        MeshFormat::Pam,
    )?;
    let mesh = WorkingMesh::from_document(&document)?;
    let mut application = LabApplication::new(None, None);
    application.document = Some(Arc::new(document));
    application.mesh = Some(mesh);
    application.source_label = "headless synthetic triangle".to_owned();
    application.update_viewport_rect(viewport());
    application
        .camera
        .frame_all(application.mesh.as_ref().ok_or("missing working mesh")?);
    Ok(application)
}

pub(super) fn symmetry_application() -> Result<LabApplication, Box<dyn std::error::Error>> {
    let positions = vec![
        [-1.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [2.0, 2.0, 0.0],
    ];
    let document = MeshDocument {
        format: MeshFormat::Pam,
        source_sha256: String::new(),
        parser: "headless-symmetry".to_owned(),
        lod_count_reported: 1,
        lods: vec![MeshLod {
            level: 0,
            submeshes: vec![Submesh {
                name: "symmetric".to_owned(),
                material: "symmetric-material".to_owned(),
                normals: vec![[0.0, 0.0, 1.0]; positions.len()],
                uvs: vec![[0.0, 0.0]; positions.len()],
                shader_masks: Vec::new(),
                tangents: Vec::new(),
                source_vertex_indices: vec![0, 1, 2, 3],
                positions,
                indices: vec![0, 1, 2],
                source_range: SourceRange {
                    offset: 0,
                    length: 0,
                },
                vertex_stride: 0,
                layout: "headless-symmetry".to_owned(),
            }],
        }],
        warnings: Vec::new(),
        structural_fingerprint: String::new(),
    };
    let mesh = WorkingMesh::from_document(&document)?;
    let mut application = LabApplication::new(None, None);
    application.document = Some(Arc::new(document));
    application.mesh = Some(mesh);
    application.source_label = "headless symmetric mesh".to_owned();
    application.update_viewport_rect(viewport());
    application
        .camera
        .frame_all(application.mesh.as_ref().ok_or("missing symmetric mesh")?);
    Ok(application)
}

pub(super) fn two_lod_application() -> Result<LabApplication, Box<dyn std::error::Error>> {
    let document = decode_mesh(&cdmw_formats::synthetic::two_lod_pac(), MeshFormat::Pac)?;
    let cancellation = cdmw_archive::CancellationToken::default();
    let mut meshes = crate::loader::build_lod_meshes(&document, &cancellation)?.into_iter();
    let mesh = meshes.next().ok_or("missing LOD0 working mesh")?;
    let mut application = LabApplication::new(None, None);
    application.install_loaded_mesh(LoadedMesh {
        path: PathBuf::from("headless-two-lod.pac"),
        document,
        mesh,
        other_lod_meshes: meshes.collect(),
        textures: Vec::new(),
        material_parameters: Vec::new(),
        material_factors: Vec::new(),
        skeleton: None,
    });
    application.update_viewport_rect(viewport());
    Ok(application)
}

fn cdmw_state_with_document(
    root: &Path,
    session_id: &str,
    revision: u64,
    document: &MeshDocument,
) -> Result<Value, Box<dyn std::error::Error>> {
    let name = format!("state-{revision}.json");
    let bytes = serde_json::to_vec(document)?;
    fs::write(root.join(&name), &bytes)?;
    Ok(json!({
        "session_id": session_id,
        "base_revision": revision,
        "selection": {
            "vertices_by_submesh": {},
            "edges_by_submesh": {},
            "faces_by_submesh": {},
            "source_indices": []
        },
        "document": {
            "path": name,
            "data_type": "mesh_document_json",
            "count": 1,
            "byte_length": bytes.len(),
            "sha256": format!("{:X}", Sha256::digest(&bytes)),
            "content_type": "application/json"
        }
    }))
}

pub(super) fn projected_domain_point(
    application: &mut LabApplication,
    domain: SelectionDomain,
) -> Result<Vec2, Box<dyn std::error::Error>> {
    if !application.ensure_projection(viewport()) {
        return Err("projection was not built".into());
    }
    application
        .projection
        .as_ref()
        .ok_or("missing projection")?
        .interaction
        .elements
        .iter()
        .find_map(|element| {
            let matches = matches!(
                (domain, element.handle),
                (SelectionDomain::Vertex, ProjectedHandle::Vertex(_))
                    | (SelectionDomain::Edge, ProjectedHandle::Edge(_))
                    | (SelectionDomain::Face, ProjectedHandle::Face(_))
            );
            matches.then_some(element.position)
        })
        .ok_or_else(|| "missing projected element for selection domain".into())
}

#[test]
fn capture_cli_is_isolated_and_derives_all_machine_readable_outputs() -> TestResult {
    let options = parse_startup_options_from(
        [
            "--capture-cdmw-session",
            "owned/session/manifest.json",
            "--capture-output",
            "proof/sword.bmp",
        ]
        .into_iter()
        .map(str::to_owned),
    )?;
    assert_eq!(
        options.capture_cdmw_session,
        Some(PathBuf::from("owned/session/manifest.json"))
    );
    assert_eq!(
        options.capture_output,
        Some(PathBuf::from("proof/sword.bmp"))
    );
    let paths = cdmw_capture_paths(
        options.capture_output.as_deref().ok_or("capture output")?,
        None,
    )?;
    assert_eq!(paths.textured, PathBuf::from("proof/sword.bmp"));
    assert_eq!(
        paths.base_color,
        PathBuf::from("proof/sword-base-color.bmp")
    );
    assert_eq!(paths.part_id, PathBuf::from("proof/sword-part-id.bmp"));
    assert_eq!(paths.report, PathBuf::from("proof/sword-report.json"));

    assert!(
        parse_startup_options_from(
            ["--capture-cdmw-session", "manifest.json"]
                .into_iter()
                .map(str::to_owned)
        )
        .is_err()
    );
    assert!(
        parse_startup_options_from(
            [
                "--capture-cdmw-session",
                "manifest.json",
                "--capture-output",
                "proof.bmp",
                "--mesh",
                "other.pac",
            ]
            .into_iter()
            .map(str::to_owned)
        )
        .is_err()
    );
    assert!(
        cdmw_capture_paths(Path::new("proof.bmp"), Some(Path::new("proof-report.bmp"))).is_err()
    );
    Ok(())
}

#[test]
fn capture_outputs_are_distinct_external_noclobber_publications() -> TestResult {
    let root = tempdir()?;
    let session_root = root.path().join("session");
    fs::create_dir(&session_root)?;

    let inside = cdmw_capture_paths(&session_root.join("inside.bmp"), None)?;
    assert!(validated_cdmw_capture_paths(&inside, &session_root).is_err());

    let requested = cdmw_capture_paths(&root.path().join("proof/sword.bmp"), None)?;
    let mut aliased = requested.clone();
    aliased.report = aliased.textured.clone();
    assert!(validated_cdmw_capture_paths(&aliased, &session_root).is_err());

    let validated = validated_cdmw_capture_paths(&requested, &session_root)?;
    let canonical_session = fs::canonicalize(&session_root)?;
    assert!(
        validated
            .iter()
            .all(|path| !path.starts_with(&canonical_session))
    );
    let publication = CdmwCapturePublication::reserve(validated.clone())?;
    for (index, temporary) in publication.temporary_paths.iter().enumerate() {
        fs::write(temporary, format!("owned-{index}"))?;
    }
    let published = publication.publish()?;
    for (index, path) in published.iter().enumerate() {
        assert_eq!(fs::read_to_string(path)?, format!("owned-{index}"));
    }
    assert!(CdmwCapturePublication::reserve(validated).is_err());
    Ok(())
}

fn run_selection_gesture(
    application: &mut LabApplication,
    domain: SelectionDomain,
    tool: SelectionTool,
) -> TestResult {
    application.viewport_tool = ViewportTool::Select;
    application.selection_domain = domain;
    application.selection_tool = tool;
    application.selection_operation = SelectionOperation::Replace;
    application.selection_visible_only = false;
    application.brush_radius = 24.0;
    let center = projected_domain_point(application, domain)?;
    let start = center + Vec2::new(-12.0, -12.0);
    match tool {
        SelectionTool::Click => application.begin_primary_gesture(viewport(), center),
        SelectionTool::Brush => {
            application.begin_primary_gesture(viewport(), center);
            application.update_primary_gesture(viewport(), center + Vec2::new(2.0, 0.0), true);
        }
        SelectionTool::Rectangle => {
            application.begin_primary_gesture(viewport(), start);
            application.update_primary_gesture(viewport(), center + Vec2::new(12.0, 12.0), true);
        }
        SelectionTool::Lasso => {
            application.begin_primary_gesture(viewport(), start);
            for point in [
                center + Vec2::new(12.0, -12.0),
                center + Vec2::new(12.0, 12.0),
                center + Vec2::new(-12.0, 12.0),
            ] {
                application.update_primary_gesture(viewport(), point, false);
            }
            application.update_primary_gesture(viewport(), start, true);
        }
    }
    if application.selection_gesture.is_none() {
        return Err(format!("{domain:?} {tool:?} did not start").into());
    }
    application.finish_primary_gesture();
    let selection = &application.mesh.as_ref().ok_or("missing mesh")?.selection;
    let selected = match domain {
        SelectionDomain::Vertex => selection.vertices.len(),
        SelectionDomain::Edge => selection.edges.len(),
        SelectionDomain::Face => selection.faces.len(),
    };
    if selected == 0 {
        return Err(format!("{domain:?} {tool:?} selected nothing").into());
    }
    if application.history.undo_len() != 1 {
        return Err(format!("{domain:?} {tool:?} did not create one history entry").into());
    }
    application
        .mesh
        .as_ref()
        .ok_or("missing mesh")?
        .validate()?;
    Ok(())
}

#[test]
fn integrated_layer_state_filters_render_snapshot_and_selection_projection() -> TestResult {
    let root = tempdir()?;
    let mut document = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("visible.dds"),
        MeshFormat::Pam,
    )?;
    let mut hidden = document.lods[0].submeshes[0].clone();
    hidden.name = "hidden".to_owned();
    for position in &mut hidden.positions {
        position[0] += 10.0;
    }
    document.lods[0].submeshes.push(hidden);
    let mesh = WorkingMesh::from_document(&document)?;
    let mut application = LabApplication::new(None, None);
    application.document = Some(Arc::new(document));
    application.mesh = Some(mesh);
    application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "layer-mask-session",
        1,
        0,
    ));
    application.cdmw_state = json!({
        "geometry_layers": {
            "revision": 3,
            "active_layer_id": "base",
            "layers": [
                {"layer_id": "base", "submesh_indices": [0], "visible": true, "base": true},
                {"layer_id": "detail", "submesh_indices": [1], "visible": false, "base": false}
            ]
        }
    });
    application.update_viewport_rect(viewport());
    application
        .camera
        .frame_all(application.mesh.as_ref().ok_or("mesh")?);

    let visible = application
        .cdmw_visible_submeshes()
        .ok_or("validated layer mask")?;
    assert_eq!(visible, HashSet::from([0]));
    let mesh = application.mesh.as_ref().ok_or("mesh")?;
    let allowed = mesh.element_handles_for_submeshes(&visible);
    let snapshot = mesh.draw_snapshot_for_submeshes(&visible);
    assert_eq!(snapshot.positions.len(), 3);
    assert_eq!(snapshot.indices.len(), 3);

    assert!(application.ensure_projection(viewport()));
    let projection = application.projection.as_ref().ok_or("projection")?;
    assert_eq!(projection.vertices.len(), 3);
    assert!(
        projection
            .interaction
            .elements
            .iter()
            .all(|element| match element.handle {
                ProjectedHandle::Vertex(handle) => allowed.vertices.contains(&handle),
                ProjectedHandle::Edge(handle) => allowed.edges.contains(&handle),
                ProjectedHandle::Face(handle) => allowed.faces.contains(&handle),
            })
    );
    application.run_selection_command(
        "Select visible faces",
        SelectionDomain::Face,
        SelectionCommand::SelectAll,
    );
    let selected = &application.mesh.as_ref().ok_or("mesh")?.selection.faces;
    assert_eq!(selected, &allowed.faces);
    Ok(())
}

#[test]
fn integrated_bone_overlay_parser_rejects_truncation_and_parent_cycles() -> TestResult {
    let mut state = json!({
        "skeleton": {
            "available": true,
            "bone_count": 2,
            "skeleton_bone_count": 2,
            "bones_truncated": false,
            "skeleton_parse_warning": "",
            "bones": [
                {"index": 0, "parent_index": -1, "position": [0.0, 0.0, 0.0]},
                {"index": 1, "parent_index": 0, "position": [0.0, 1.0, 0.0]}
            ]
        }
    });
    let overlay = parse_cdmw_skeleton_overlay(&state).map_err(std::io::Error::other)?;
    assert_eq!(overlay.bone_count, 2);
    assert_eq!(overlay.lines, vec![[0.0, 0.0, 0.0], [0.0, 1.0, 0.0]]);

    state["skeleton"]["bones_truncated"] = json!(true);
    assert!(parse_cdmw_skeleton_overlay(&state).is_err_and(|reason| reason.contains("truncated")));
    state["skeleton"]["bones_truncated"] = json!(false);
    state["skeleton"]["bones"][0]["parent_index"] = json!(1);
    state["skeleton"]["bones"][1]["parent_index"] = json!(0);
    assert!(
        parse_cdmw_skeleton_overlay(&state)
            .is_err_and(|reason| reason.contains("cycle") || reason.contains("root"))
    );
    Ok(())
}

#[test]
fn pending_cdmw_result_blocks_edit_actions_but_keeps_camera_navigation_available() -> TestResult {
    let root = tempdir()?;
    let mut application = triangle_application()?;
    application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "pending-session",
        1,
        0,
    ));
    application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 3,
        event: "command_result",
        label: "Slow topology".to_owned(),
        origin: None,
    });
    let baseline = application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    application.handle_actions(vec![UiAction::SelectAllVertices, UiAction::Nudge(Vec3::X)]);
    let mesh = application.mesh.as_ref().ok_or("mesh")?;
    assert_eq!(mesh.structural_fingerprint(), baseline);
    assert!(mesh.selection.vertices.is_empty());
    assert!(application.cdmw_pending_request.is_some());

    let camera_revision = application.camera.revision();
    application.handle_actions(vec![UiAction::OrbitYaw(15.0)]);
    assert!(application.camera.revision() > camera_revision);
    assert!(application.cdmw_pending_request.is_some());
    Ok(())
}

#[test]
fn integrated_selection_uses_commands_without_geometry_candidates() -> TestResult {
    for action in [
        UiAction::SelectAllVertices,
        UiAction::SetPartSelection(vec![0]),
    ] {
        let root = tempdir()?;
        let mut application = triangle_application()?;
        application.cdmw_bridge = Some(CdmwBridge::for_test(
            root.path().to_path_buf(),
            "selection-only",
            1,
            0,
        ));
        let before = application.mesh.as_ref().ok_or("mesh")?.geometry_revision;
        application.handle_actions(vec![action]);
        assert_eq!(application.cdmw_transaction_attempts, 0);
        assert_eq!(
            application.mesh.as_ref().ok_or("mesh")?.geometry_revision,
            before
        );
        let pending = application
            .cdmw_pending_request
            .as_ref()
            .ok_or("missing selection request")?;
        assert_eq!(pending.event, "command_result");
        let selection = cdmw_session::selection_payload(application.mesh.as_ref().ok_or("mesh")?)?;
        application.handle_cdmw_result("command_result", pending.request_id, 1, true, json!({
            "state": {"session_id": "selection-only", "base_revision": 1, "selection": selection}
        }), "");
        assert!(!application.cdmw_exit_requested, "{}", application.status);
        assert!(application.cdmw_pending_request.is_none());
    }
    Ok(())
}

#[test]
fn integrated_selection_gesture_does_not_submit_mesh_channels() -> TestResult {
    let root = tempdir()?;
    let mut application = triangle_application()?;
    application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "selection-gesture",
        1,
        0,
    ));
    application.viewport_tool = ViewportTool::Select;
    application.selection_domain = SelectionDomain::Vertex;
    let handle = application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .vertices()
        .next()
        .ok_or("vertex")?
        .0;
    let point = projected_vertex(&application, handle)?;
    application.begin_primary_gesture(viewport(), point);
    application.finish_primary_gesture();
    assert_eq!(application.cdmw_transaction_attempts, 0);
    assert_eq!(
        application
            .cdmw_pending_request
            .as_ref()
            .ok_or("selection request")?
            .event,
        "command_result"
    );
    Ok(())
}

#[test]
fn matched_rejection_restores_host_document_before_clearing_pending_request() -> TestResult {
    let root = tempdir()?;
    let root_path = root.path().to_path_buf();
    let mut application = triangle_application()?;
    let authoritative = application.document.as_deref().cloned().ok_or("document")?;
    let mut local_edit = authoritative.clone();
    local_edit.lods[0].submeshes[0].positions[0] = [42.0, 0.0, 0.0];
    application.install_cdmw_document(local_edit)?;
    assert_eq!(
        application.document.as_ref().ok_or("local document")?.lods[0].submeshes[0].positions[0],
        [42.0, 0.0, 0.0]
    );
    application.cdmw_bridge = Some(CdmwBridge::for_test(
        root_path.clone(),
        "recovery-session",
        4,
        0,
    ));
    application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 7,
        event: "transaction_result",
        label: "Rust Inflate".to_owned(),
        origin: None,
    });
    let state = cdmw_state_with_document(&root_path, "recovery-session", 0, &authoritative)?;

    application.handle_cdmw_result(
        "transaction_result",
        7,
        0,
        false,
        json!({"state": state}),
        "exact output validation failed",
    );

    assert_eq!(
        application
            .document
            .as_ref()
            .ok_or("recovered document")?
            .lods[0]
            .submeshes[0]
            .positions[0],
        authoritative.lods[0].submeshes[0].positions[0]
    );
    assert!(application.cdmw_pending_request.is_none());
    assert_eq!(
        application
            .cdmw_bridge
            .as_ref()
            .ok_or("bridge")?
            .shadow_revision(),
        0
    );
    assert_eq!(
        application.status,
        "Rust Inflate rejected: exact output validation failed"
    );
    assert!(!application.cdmw_exit_requested);
    Ok(())
}

#[test]
fn successful_noop_result_surfaces_the_host_diagnostic_instead_of_claiming_completion() -> TestResult
{
    let root = tempdir()?;
    let mut application = triangle_application()?;
    let document = application.document.as_deref().cloned().ok_or("document")?;
    application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "noop-session",
        2,
        0,
    ));
    application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 8,
        event: "command_result",
        label: "Generate Tangents".to_owned(),
        origin: Some(CdmwRequestOrigin::Normals),
    });
    let state = cdmw_state_with_document(root.path(), "noop-session", 0, &document)?;

    application.handle_cdmw_result(
        "command_result",
        8,
        0,
        true,
        json!({
            "result": {
                "status": "noop",
                "diagnostics": ["Complete UV0 rows are required."]
            },
            "state": state
        }),
        "",
    );

    assert_eq!(
        application.status,
        "Generate Tangents made no change: Complete UV0 rows are required."
    );
    assert_eq!(
        application.cdmw_normals_feedback.as_deref(),
        Some("Generate Tangents made no change: Complete UV0 rows are required.")
    );
    assert!(application.cdmw_pending_request.is_none());
    Ok(())
}

#[test]
fn page_feedback_uses_the_typed_request_origin_instead_of_status_words() -> TestResult {
    for (index, label, origin, normal_feedback) in [
        (0, "Sharpen Edges", CdmwRequestOrigin::Normals, true),
        (1, "Flip U", CdmwRequestOrigin::Uv, false),
        (2, "Planar Project", CdmwRequestOrigin::Uv, false),
    ] {
        let root = tempdir()?;
        let mut application = triangle_application()?;
        let document = application.document.as_deref().cloned().ok_or("document")?;
        let session_id = format!("page-feedback-{index}");
        application.cdmw_bridge = Some(CdmwBridge::for_test(
            root.path().to_path_buf(),
            &session_id,
            2,
            0,
        ));
        application.cdmw_pending_request = Some(CdmwPendingRequest {
            request_id: 40 + index,
            event: "command_result",
            label: label.to_owned(),
            origin: Some(origin),
        });
        let state = cdmw_state_with_document(root.path(), &session_id, 0, &document)?;
        application.handle_cdmw_result(
            "command_result",
            40 + index,
            0,
            true,
            json!({"state": state}),
            "",
        );

        let expected = format!("{label} completed · shadow revision 0");
        if normal_feedback {
            assert_eq!(
                application.cdmw_normals_feedback.as_deref(),
                Some(expected.as_str())
            );
            assert!(application.cdmw_uv_feedback.is_none());
        } else {
            assert_eq!(
                application.cdmw_uv_feedback.as_deref(),
                Some(expected.as_str())
            );
            assert!(application.cdmw_normals_feedback.is_none());
        }
    }
    Ok(())
}

#[test]
fn refit_fit_result_rehydrates_settings_only_after_success() -> TestResult {
    for (label, ok) in [
        ("Fit to body", false),
        ("Fit to body", true),
        ("Apply garment refit settings", false),
        ("Apply garment refit settings", true),
    ] {
        let root = tempdir()?;
        let mut application = triangle_application()?;
        let document = application.document.as_deref().cloned().ok_or("document")?;
        application.cdmw_bridge = Some(CdmwBridge::for_test(
            root.path().to_path_buf(),
            "fit-result",
            2,
            0,
        ));
        application
            .cdmw_refit_settings_dirty
            .mark("tightness_percent");
        application.cdmw_refit_hydration_key = "draft".to_owned();
        application.cdmw_refit_tightness = 25.0;
        application.cdmw_pending_request = Some(CdmwPendingRequest {
            request_id: 1,
            event: "command_result",
            label: label.to_owned(),
            origin: None,
        });
        let state = cdmw_state_with_document(root.path(), "fit-result", 0, &document)?;
        application.handle_cdmw_result(
            "command_result",
            1,
            0,
            ok,
            json!({"state": state}),
            if ok {
                ""
            } else {
                "Part 1 cannot clear the body"
            },
        );
        assert!(application.cdmw_pending_request.is_none());
        assert_eq!(application.cdmw_refit_settings_dirty.is_dirty(), !ok);
        assert_eq!(application.cdmw_refit_hydration_key.is_empty(), ok);
        assert_eq!(application.cdmw_refit_tightness, 25.0);
    }
    Ok(())
}

#[test]
fn request_origin_comes_from_the_typed_tool_identifier() {
    assert_eq!(
        cdmw_request_origin(
            "mesh_action",
            &json!({"action": "sharpen_normals", "label": "Sharpen Edges"})
        ),
        Some(CdmwRequestOrigin::Normals)
    );
    assert_eq!(
        cdmw_request_origin(
            "mesh_action",
            &json!({"action": "uv_transform", "label": "Planar Project"})
        ),
        Some(CdmwRequestOrigin::Uv)
    );
}

#[test]
fn morph_slider_coalesces_drag_samples_and_submits_the_release_value() {
    let mut drafts = HashMap::new();
    assert_eq!(
        stage_cdmw_morph_value(&mut drafts, "waist", 10.0, true, true, false),
        None
    );
    assert_eq!(
        stage_cdmw_morph_value(&mut drafts, "waist", 55.0, true, true, false),
        None
    );
    assert_eq!(drafts.get("waist"), Some(&55.0));
    assert_eq!(
        stage_cdmw_morph_value(&mut drafts, "waist", 55.0, false, false, true),
        Some(55.0)
    );
    assert_eq!(
        stage_cdmw_morph_value(&mut drafts, "height", 12.0, true, false, false),
        Some(12.0),
        "non-interactive value changes commit immediately"
    );
    assert_eq!(
        stage_cdmw_morph_value(&mut drafts, "height", 30.0, true, true, false),
        None,
        "focused text edits must wait for their final value"
    );
    assert_eq!(
        stage_cdmw_morph_value(&mut drafts, "height", 30.0, false, false, true),
        Some(30.0),
        "losing focus submits the final text-edited value"
    );
}

#[test]
fn successful_transaction_surfaces_post_edit_channel_guidance() -> TestResult {
    let root = tempdir()?;
    let mut application = triangle_application()?;
    let document = application.document.as_deref().cloned().ok_or("document")?;
    application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "feedback-session",
        3,
        0,
    ));
    application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 9,
        event: "transaction_result",
        label: "Rust Inflate".to_owned(),
        origin: None,
    });
    let mut state = cdmw_state_with_document(root.path(), "feedback-session", 1, &document)?;
    state["operation_feedback"] = json!({
        "status": "ok",
        "diagnostics": ["Invalidated tangents; run Generate Tangents before export."]
    });

    application.handle_cdmw_result("transaction_result", 9, 1, true, state, "");

    assert_eq!(
        application.status,
        "Rust Inflate completed · Invalidated tangents; run Generate Tangents before export. · shadow revision 1"
    );
    assert_eq!(
        application
            .cdmw_bridge
            .as_ref()
            .ok_or("bridge")?
            .shadow_revision(),
        1
    );
    Ok(())
}

#[test]
fn mismatched_result_leaves_local_document_pending_and_revision_unchanged() -> TestResult {
    let root = tempdir()?;
    let root_path = root.path().to_path_buf();
    let mut application = triangle_application()?;
    let authoritative = application.document.as_deref().cloned().ok_or("document")?;
    let mut local_edit = authoritative.clone();
    local_edit.lods[0].submeshes[0].positions[0] = [13.0, 0.0, 0.0];
    application.install_cdmw_document(local_edit)?;
    application.cdmw_bridge = Some(CdmwBridge::for_test(
        root_path.clone(),
        "mismatch-session",
        8,
        0,
    ));
    application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 20,
        event: "command_result",
        label: "Undo".to_owned(),
        origin: None,
    });
    let state = cdmw_state_with_document(&root_path, "mismatch-session", 1, &authoritative)?;

    application.handle_cdmw_result(
        "command_result",
        21,
        1,
        false,
        json!({"state": state}),
        "stale response",
    );

    assert_eq!(
        application.document.as_ref().ok_or("local document")?.lods[0].submeshes[0].positions[0],
        [13.0, 0.0, 0.0]
    );
    assert_eq!(
        application
            .cdmw_bridge
            .as_ref()
            .ok_or("bridge")?
            .shadow_revision(),
        0
    );
    assert_eq!(
        application
            .cdmw_pending_request
            .as_ref()
            .ok_or("pending")?
            .request_id,
        20
    );
    assert!(application.cdmw_exit_requested);
    Ok(())
}

#[test]
fn unsolicited_state_snapshot_cannot_overtake_a_pending_request() -> TestResult {
    let root = tempdir()?;
    let mut application = triangle_application()?;
    application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "snapshot-session",
        2,
        0,
    ));
    application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 2,
        event: "command_result",
        label: "Undo".to_owned(),
        origin: None,
    });

    application.handle_cdmw_host_event(HostEvent::StateSnapshot(json!({
        "session_id": "snapshot-session",
        "base_revision": 1
    })));

    assert_eq!(
        application
            .cdmw_bridge
            .as_ref()
            .ok_or("bridge")?
            .shadow_revision(),
        0
    );
    assert!(application.cdmw_pending_request.is_some());
    assert!(application.cdmw_exit_requested);
    Ok(())
}

#[test]
fn headless_ui_frame_builds_the_complete_app_without_a_window() -> TestResult {
    let mut application = triangle_application()?;
    let context = application.egui_context.clone();
    let input = egui::RawInput {
        screen_rect: Some(egui::Rect::from_min_size(
            egui::Pos2::ZERO,
            egui::vec2(1_440.0, 900.0),
        )),
        ..Default::default()
    };
    let mut output = context.run_ui(input, |ui| {
        let actions = application.draw_ui(ui);
        application.handle_actions(actions);
    });
    assert!(!output.shapes.is_empty());
    assert!(application.viewport_rect.is_some());
    assert!(application.window.is_none());
    assert!(application.renderer.is_none());
    output.textures_delta.clear();
    Ok(())
}

#[test]
fn decoded_lods_switch_headlessly_and_preserve_independent_edit_history() -> TestResult {
    let mut application = two_lod_application()?;
    assert_eq!(application.active_lod_index, 0);
    assert_eq!(application.lod_sessions.len(), 2);
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("missing active LOD0")?
            .vertices()
            .count(),
        3
    );
    let total_history_budget = application.history.budget_bytes()
        + application
            .lod_sessions
            .iter()
            .flatten()
            .map(|session| session.history.budget_bytes())
            .sum::<usize>();
    assert_eq!(total_history_budget, HISTORY_BUDGET_BYTES);

    application.handle_actions(vec![UiAction::SelectAllFaces, UiAction::DuplicateFaces]);
    let lod_zero_edited = application
        .mesh
        .as_ref()
        .ok_or("missing edited LOD0")?
        .structural_fingerprint();
    assert_eq!(application.history.undo_len(), 2);

    application.handle_actions(vec![UiAction::SwitchLod(1)]);
    assert_eq!(application.active_lod_index, 1);
    let lod_one = application.mesh.as_ref().ok_or("missing active LOD1")?;
    assert_eq!(lod_one.vertices().count(), 4);
    assert_eq!(lod_one.faces().count(), 2);
    assert_eq!(application.history.undo_len(), 0);
    application.handle_actions(vec![UiAction::SelectAllFaces, UiAction::DuplicateFaces]);
    let lod_one_edited = application
        .mesh
        .as_ref()
        .ok_or("missing edited LOD1")?
        .structural_fingerprint();
    assert_eq!(application.history.undo_len(), 2);

    application.handle_actions(vec![UiAction::SwitchLod(0)]);
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("missing restored LOD0")?
            .structural_fingerprint(),
        lod_zero_edited
    );
    assert_eq!(application.history.undo_len(), 2);
    application.handle_actions(vec![UiAction::Undo]);
    assert_ne!(
        application
            .mesh
            .as_ref()
            .ok_or("missing undone LOD0")?
            .structural_fingerprint(),
        lod_zero_edited
    );
    application.handle_actions(vec![UiAction::Redo]);
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("missing redone LOD0")?
            .structural_fingerprint(),
        lod_zero_edited
    );

    application.handle_actions(vec![UiAction::SwitchLod(1)]);
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("missing restored LOD1")?
            .structural_fingerprint(),
        lod_one_edited
    );
    assert_eq!(application.history.undo_len(), 2);

    let context = application.egui_context.clone();
    let mut output = context.run_ui(
        egui::RawInput {
            screen_rect: Some(egui::Rect::from_min_size(
                egui::Pos2::ZERO,
                egui::vec2(1_440.0, 900.0),
            )),
            ..Default::default()
        },
        |ui| {
            let actions = application.draw_ui(ui);
            application.handle_actions(actions);
        },
    );
    assert!(!output.shapes.is_empty());
    assert!(application.window.is_none());
    assert!(application.renderer.is_none());
    output.textures_delta.clear();
    Ok(())
}

#[test]
fn deformation_reference_survives_geometry_and_resets_for_topology_and_lod() -> TestResult {
    let mut application = two_lod_application()?;
    let initial_reference = application
        .deformation_reference
        .as_ref()
        .ok_or("missing initial deformation reference")?
        .mesh
        .draw_snapshot();

    application.handle_actions(vec![
        UiAction::SelectAllVertices,
        UiAction::Nudge(Vec3::new(0.1, 0.0, 0.0)),
    ]);
    application.publish_mesh_snapshot();
    let moved = application
        .mesh
        .as_ref()
        .ok_or("missing moved LOD0")?
        .draw_snapshot();
    let preserved = application
        .deformation_reference
        .as_ref()
        .ok_or("missing preserved deformation reference")?
        .mesh
        .draw_snapshot();
    assert_ne!(moved.positions, initial_reference.positions);
    assert_eq!(preserved.positions, initial_reference.positions);
    assert_eq!(preserved.indices, initial_reference.indices);

    application.handle_actions(vec![UiAction::SelectAllFaces, UiAction::DuplicateFaces]);
    let topology_current = application
        .mesh
        .as_ref()
        .ok_or("missing duplicated LOD0")?
        .draw_snapshot();
    let topology_reference = application
        .deformation_reference
        .as_ref()
        .ok_or("missing reset topology reference")?
        .mesh
        .draw_snapshot();
    assert_eq!(topology_reference.positions, topology_current.positions);
    assert_eq!(topology_reference.indices, topology_current.indices);
    assert_eq!(
        topology_reference.topology_generation,
        topology_current.topology_generation
    );
    assert_eq!(
        topology_reference.mesh_identity,
        topology_current.mesh_identity
    );
    let lod_zero_identity = topology_current.mesh_identity;

    application.handle_actions(vec![UiAction::SwitchLod(1)]);
    assert_eq!(application.active_lod_index, 1);
    let lod_current = application
        .mesh
        .as_ref()
        .ok_or("missing active LOD1")?
        .draw_snapshot();
    let lod_reference = application
        .deformation_reference
        .as_ref()
        .ok_or("missing LOD1 deformation reference")?
        .mesh
        .draw_snapshot();
    assert_ne!(lod_current.mesh_identity, lod_zero_identity);
    assert_eq!(lod_reference.positions, lod_current.positions);
    assert_eq!(lod_reference.indices, lod_current.indices);
    assert_eq!(
        lod_reference.topology_generation,
        lod_current.topology_generation
    );
    assert_eq!(lod_reference.mesh_identity, lod_current.mesh_identity);
    Ok(())
}

#[test]
fn integrated_session_activates_and_preserves_the_manifest_source_lod() -> TestResult {
    let root = tempdir()?;
    let document = decode_mesh(&cdmw_formats::synthetic::two_lod_pac(), MeshFormat::Pac)?;
    let expected_lod_one_vertices = document.lods[1].submeshes[0].positions.len();
    let bridge = CdmwBridge::for_test_with_source_lod(
        root.path().to_path_buf(),
        "source-lod-session",
        1,
        0,
        1,
    );
    let mut application = LabApplication::new_cdmw(bridge, document.clone(), None)?;

    assert_eq!(application.active_lod_index, 1);
    assert!(application.lod_sessions.iter().all(Option::is_none));
    let initial_identity = application
        .mesh
        .as_ref()
        .ok_or("source LOD mesh")?
        .draw_snapshot()
        .mesh_identity;
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("missing source LOD mesh")?
            .vertices()
            .count(),
        expected_lod_one_vertices
    );

    let mut recovered = document;
    recovered.lods[1].submeshes[0].positions[0][0] += 5.0;
    let expected_position = recovered.lods[1].submeshes[0].positions[0];
    application.install_cdmw_document(recovered)?;

    assert_eq!(application.active_lod_index, 1);
    assert!(application.lod_sessions.iter().all(Option::is_none));
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("refreshed LOD mesh")?
            .draw_snapshot()
            .mesh_identity,
        initial_identity
    );
    assert!(
        application
            .mesh
            .as_ref()
            .ok_or("recovered LOD1")?
            .vertices()
            .any(|(_, vertex)| vertex.position == expected_position)
    );
    Ok(())
}

#[test]
fn accepted_geometry_revisions_keep_the_deformation_session_baseline() -> TestResult {
    let root = tempdir()?;
    let document = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("body_base.dds"),
        MeshFormat::Pam,
    )?;
    let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "deformation-session", 1, 0);
    let mut application = LabApplication::new_cdmw(bridge, document.clone(), None)?;
    let baseline = application
        .deformation_reference
        .as_ref()
        .ok_or("missing deformation baseline")?
        .mesh
        .draw_snapshot();

    for delta in [0.25, 0.75] {
        let mut accepted = document.clone();
        accepted.lods[0].submeshes[0].positions[0][2] += delta;
        application.install_cdmw_document(accepted)?;
        let current = application
            .mesh
            .as_ref()
            .ok_or("missing accepted mesh")?
            .draw_snapshot();
        let reference = application
            .deformation_reference
            .as_ref()
            .ok_or("missing retained deformation baseline")?
            .mesh
            .draw_snapshot();
        assert_ne!(current.positions, baseline.positions);
        assert_eq!(reference.positions, baseline.positions);
        assert_eq!(reference.indices, baseline.indices);
    }
    Ok(())
}

#[test]
fn integrated_archive_refit_replaces_textures_atomically_with_the_loaded_assets() -> TestResult {
    use sha2::{Digest, Sha256};
    let root = tempdir()?;
    let original = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("body.dds"),
        MeshFormat::Pam,
    )?;
    let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "refit-textures", 1, 0);
    let mut application = LabApplication::new_cdmw(bridge, original.clone(), None)?;
    let mut combined = original.clone();
    combined.lods[0]
        .submeshes
        .push(original.lods[0].submeshes[0].clone());
    let bytes = cdmw_texture::synthetic::rgba8_checker_dds();
    let hash = format!("{:X}", Sha256::digest(&bytes));
    let texture_name = format!("texture-0000-{}.dds", hash[..12].to_ascii_lowercase());
    std::fs::write(root.path().join(&texture_name), &bytes)?;
    let key = "a".repeat(32);
    let payload = json!({"key": key, "reason": "", "material_presentations": [], "textures": [
        {"label": "body", "role": "base_color", "material_indices_by_lod": [[0]], "file": {
            "path": texture_name, "data_type": "dds_texture", "count": 1, "byte_length": bytes.len(),
            "sha256": hash, "content_type": "image/vnd-ms.dds"
        }},
        {"label": "armor", "role": "base_color", "material_indices_by_lod": [[1]], "file": {
            "path": texture_name, "data_type": "dds_texture", "count": 1, "byte_length": bytes.len(),
            "sha256": hash, "content_type": "image/vnd-ms.dds"
        }}
    ]});
    let encoded = serde_json::to_vec(&payload)?;
    std::fs::write(root.path().join("materials.json"), &encoded)?;
    let state = json!({"archive_refit_materials": {"key": key, "file": {
        "path": "materials.json", "data_type": "mesh_materials_json", "count": 1,
        "byte_length": encoded.len(), "sha256": format!("{:X}", Sha256::digest(&encoded)),
        "content_type": "application/json"
    }}});
    application.install_validated_cdmw_state(state.clone(), Some(combined.clone()))?;
    assert_eq!(application.cdmw_texture_resources.len(), 2);
    assert_eq!(application.texture_entries.len(), 2);
    assert_eq!(
        application.cdmw_texture_resources[1].material_indices_by_lod,
        vec![vec![1]]
    );
    // A later shape update reuses this immutable bundle without reading DDS again.
    std::fs::remove_file(root.path().join(&texture_name))?;
    application.install_validated_cdmw_state(state.clone(), Some(combined))?;
    assert_eq!(application.cdmw_texture_resources.len(), 2);
    let mut invalid = state;
    invalid["archive_refit_materials"]["key"] = json!("b".repeat(32));
    assert!(
        application
            .install_validated_cdmw_state(invalid, Some(original))
            .is_err()
    );
    assert_eq!(
        application.document.as_ref().unwrap().lods[0]
            .submeshes
            .len(),
        2
    );
    assert_eq!(application.cdmw_texture_resources.len(), 2);
    Ok(())
}

#[test]
fn integrated_session_retains_textures_when_a_shadow_revision_reloads_geometry() -> TestResult {
    let root = tempdir()?;
    let document = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("body_base.dds"),
        MeshFormat::Pam,
    )?;
    let bytes = cdmw_texture::synthetic::rgba8_checker_dds();
    let metadata = cdmw_texture::inspect_dds(&bytes, cdmw_texture::TextureRole::BaseColor)?;
    let bridge = CdmwBridge::for_test_with_textures(
        root.path().to_path_buf(),
        "texture-session",
        1,
        0,
        vec![crate::cdmw_session::CdmwTextureResource {
            label: "body_base.dds".to_owned(),
            role: cdmw_texture::TextureRole::BaseColor,
            metadata,
            bytes: bytes.clone().into(),
            material_indices_by_lod: vec![vec![0]],
        }],
    );
    let mut application = LabApplication::new_cdmw(bridge, document.clone(), None)?;

    assert_eq!(application.cdmw_texture_resources.len(), 1);
    assert_eq!(application.texture_entries.len(), 1);
    let retained_bytes = application.cdmw_texture_resources[0].bytes.clone();

    application.install_cdmw_document(document)?;

    assert_eq!(application.cdmw_texture_resources.len(), 1);
    assert_eq!(
        application.cdmw_texture_resources[0].bytes.as_ref(),
        bytes.as_slice()
    );
    assert!(Arc::ptr_eq(
        &retained_bytes,
        &application.cdmw_texture_resources[0].bytes
    ));
    assert_eq!(application.texture_entries.len(), 1);
    assert_eq!(application.texture_entries[0].label, "body_base.dds");
    Ok(())
}

#[test]
fn integrated_replacement_comparison_rebinds_original_materials_after_layout_change() -> TestResult
{
    use sha2::{Digest, Sha256};
    let root = tempdir()?;
    let original = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("body.dds"),
        MeshFormat::Pam,
    )?;
    let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "replacement-textures", 1, 0);
    let mut application = LabApplication::new_cdmw(bridge, original.clone(), None)?;
    let bytes = cdmw_texture::synthetic::rgba8_checker_dds();
    let hash = format!("{:X}", Sha256::digest(&bytes));
    let texture_name = format!("texture-0000-{}.dds", hash[..12].to_ascii_lowercase());
    std::fs::write(root.path().join(&texture_name), &bytes)?;
    let encoded = serde_json::to_vec(
        &json!({"key": "base", "reason": "", "material_presentations": [], "textures": [
            {"label": "original", "role": "base_color", "material_indices_by_lod": [[0]], "file": {
                "path": texture_name, "data_type": "dds_texture", "count": 1, "byte_length": bytes.len(),
                "sha256": hash, "content_type": "image/vnd-ms.dds"
            }}
        ]}),
    )?;
    std::fs::write(root.path().join("materials.json"), &encoded)?;
    let state = json!({"replacement": {"active": true}, "archive_refit_materials": {"key": "base", "file": {
        "path": "materials.json", "data_type": "mesh_materials_json", "count": 1,
        "byte_length": encoded.len(), "sha256": format!("{:X}", Sha256::digest(&encoded)),
        "content_type": "application/json"
    }}});
    let mut imported = original.clone();
    imported.lods[0].submeshes[0].vertex_stride = 0;
    application.install_validated_cdmw_state(state.clone(), Some(imported.clone()))?;
    application.cdmw_hidden_parts.insert(0);
    for document in [original.clone(), imported, original] {
        application.install_validated_cdmw_state(state.clone(), Some(document))?;
        assert_eq!(
            application.cdmw_texture_resources[0].material_indices_by_lod,
            vec![vec![0]]
        );
        assert_eq!(application.texture_entries.len(), 1);
        assert!(application.cdmw_hidden_parts.contains(&0));
    }
    Ok(())
}

#[test]
fn integrated_session_remaps_texture_ownership_after_part_reorder_and_invalidates_ambiguity()
-> TestResult {
    let root = tempdir()?;
    let mut document = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("body_base.dds"),
        MeshFormat::Pam,
    )?;
    let first = document.lods[0].submeshes.first_mut().ok_or("first part")?;
    first.name = "Part A".to_owned();
    first.material = "Material A".to_owned();
    let mut second = first.clone();
    second.name = "Part B".to_owned();
    second.material = "Material B".to_owned();
    for position in &mut second.positions {
        position[0] += 3.0;
    }
    document.lods[0].submeshes.push(second);

    let bytes = cdmw_texture::synthetic::rgba8_checker_dds();
    let metadata = cdmw_texture::inspect_dds(&bytes, cdmw_texture::TextureRole::BaseColor)?;
    let bridge = CdmwBridge::for_test_with_textures(
        root.path().to_path_buf(),
        "texture-remap-session",
        1,
        0,
        vec![crate::cdmw_session::CdmwTextureResource {
            label: "body_base.dds".to_owned(),
            role: cdmw_texture::TextureRole::BaseColor,
            metadata,
            bytes: bytes.into(),
            material_indices_by_lod: vec![vec![0]],
        }],
    );
    let mut application = LabApplication::new_cdmw(bridge, document.clone(), None)?;
    let original_texture = application.cdmw_texture_resources[0].clone();
    application
        .cdmw_material_layers
        .push(cdmw_render_wgpu::MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: cdmw_render_wgpu::LayerUniform::default(),
            textures: std::array::from_fn(|_| None),
        });
    let payload_lifetime = Arc::downgrade(&original_texture.bytes);

    let mut reordered = document;
    reordered.lods[0].submeshes.swap(0, 1);
    application.install_cdmw_document(reordered.clone())?;
    assert_eq!(application.cdmw_material_layers[0].material_index, 1);
    assert_eq!(
        application.cdmw_texture_resources[0].material_indices_by_lod,
        vec![vec![1]],
        "ownership must follow Part A instead of its previous numeric slot"
    );
    assert!(Arc::ptr_eq(
        &original_texture.bytes,
        &application.cdmw_texture_resources[0].bytes
    ));
    assert_eq!(
        original_texture.material_indices_by_lod,
        vec![vec![0]],
        "ownership views must remain independent"
    );

    let duplicate = reordered.lods[0].submeshes[1].clone();
    reordered.lods[0].submeshes.push(duplicate);
    application.install_cdmw_document(reordered)?;
    assert!(application.cdmw_material_layers.is_empty());
    assert_eq!(
        application.cdmw_texture_resources[0].material_indices_by_lod,
        vec![Vec::<u32>::new()],
        "ambiguous source identities must invalidate ownership instead of guessing"
    );
    assert!(Arc::ptr_eq(
        &original_texture.bytes,
        &application.cdmw_texture_resources[0].bytes
    ));
    drop(application);
    assert!(
        payload_lifetime.upgrade().is_some(),
        "retained view owns the payload after the session closes"
    );
    drop(original_texture);
    assert!(
        payload_lifetime.upgrade().is_none(),
        "the last owner releases the payload"
    );
    Ok(())
}

#[test]
#[ignore = "reports immutable texture remapping copy and allocation savings"]
fn shared_texture_ownership_benchmark() -> TestResult {
    use std::hint::black_box;
    use std::time::Instant;
    let document = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("base.dds"),
        MeshFormat::Pam,
    )?;
    let dds = cdmw_texture::synthetic::rgba8_checker_dds();
    let metadata = cdmw_texture::inspect_dds(&dds, cdmw_texture::TextureRole::BaseColor)?;
    let bytes: Arc<[u8]> = vec![7_u8; 32 * 1024 * 1024].into();
    let textures = vec![LoadedTexture {
        label: "synthetic large texture payload".to_owned(),
        metadata,
        bytes,
        role: cdmw_texture::TextureRole::BaseColor,
        requested_reference: "base.dds".to_owned(),
        parameter_name: None,
        sidecar_label: None,
        resolution_method: cdmw_asset_graph::ResolutionMethod::ExplicitVirtualPath,
        archive_compression: None,
        material_indices_by_lod: vec![vec![0]],
    }];
    let iterations = 20;
    let started = Instant::now();
    for _ in 0..iterations {
        black_box(textures[0].bytes.as_ref().to_vec());
    }
    let copied = started.elapsed();
    let started = Instant::now();
    for _ in 0..iterations {
        let remapped = remap_texture_ownership(&textures, &document, &document);
        assert!(Arc::ptr_eq(&textures[0].bytes, &remapped[0].bytes));
        black_box(remapped);
    }
    let shared = started.elapsed();
    eprintln!(
        "texture_bytes={} iterations={} old_copy_ms={:.3} shared_remap_ms={:.3} payload_bytes_copied_after=0",
        textures[0].bytes.len(),
        iterations,
        copied.as_secs_f64() * 1000.0,
        shared.as_secs_f64() * 1000.0
    );
    Ok(())
}

#[test]
fn lod_working_mesh_preparation_honors_cancellation() -> TestResult {
    let document = decode_mesh(&cdmw_formats::synthetic::two_lod_pac(), MeshFormat::Pac)?;
    let cancellation = cdmw_archive::CancellationToken::default();
    cancellation.cancel();
    assert!(crate::loader::build_lod_meshes(&document, &cancellation).is_err());
    Ok(())
}

#[test]
fn lazy_authoring_lod_prepares_on_worker_and_preserves_parked_history() -> TestResult {
    let root = tempdir()?;
    let document = decode_mesh(&cdmw_formats::synthetic::two_lod_pac(), MeshFormat::Pac)?;
    let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "lazy-lod", 1, 0);
    let mut application = LabApplication::new_cdmw(bridge, document.clone(), None)?;
    assert!(application.lod_sessions.iter().all(Option::is_none));
    let original = application
        .mesh
        .as_ref()
        .ok_or("initial mesh")?
        .draw_snapshot();
    application.switch_lod(1);
    assert!(application.pending_lod.is_some());
    assert_eq!(application.active_lod_index, 0);
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("preserved mesh")?
            .draw_snapshot(),
        original
    );
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
    while application.pending_lod.is_some() && std::time::Instant::now() < deadline {
        application.poll_loader();
        std::thread::sleep(std::time::Duration::from_millis(1));
    }
    assert!(
        application.pending_lod.is_none(),
        "LOD worker did not complete: {}",
        application.status
    );
    assert_eq!(application.active_lod_index, 1);
    let expected = WorkingMesh::from_document_lod(&document, 1)?.draw_snapshot();
    let actual = application
        .mesh
        .as_ref()
        .ok_or("loaded LOD")?
        .draw_snapshot();
    assert_eq!(actual.positions, expected.positions);
    assert_eq!(actual.indices, expected.indices);
    let mesh = application.mesh.as_mut().ok_or("editable LOD")?;
    let before_edit = mesh.clone();
    let handles = mesh.vertices().map(|(handle, _)| handle).collect();
    mesh.translate_vertices(&handles, Vec3::Z)?;
    application
        .history
        .commit("LOD1 translation", before_edit, mesh)?;
    let edited = mesh.draw_snapshot();
    application.switch_lod(0);
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("parked LOD0")?
            .draw_snapshot(),
        original
    );
    application.switch_lod(1);
    assert!(
        application.pending_lod.is_none(),
        "resident LOD should not be rebuilt"
    );
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("resident LOD1")?
            .draw_snapshot(),
        edited
    );
    assert_eq!(application.history.undo_len(), 1);
    application
        .history
        .undo(application.mesh.as_mut().ok_or("undo LOD1")?)?;
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("undo result")?
            .draw_snapshot()
            .positions,
        expected.positions
    );
    Ok(())
}

#[test]
fn lazy_authoring_lod_rejects_cancelled_or_replaced_document_results() -> TestResult {
    let root = tempdir()?;
    let mut document = decode_mesh(&cdmw_formats::synthetic::two_lod_pac(), MeshFormat::Pac)?;
    let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "stale-lod", 1, 0);
    let mut application = LabApplication::new_cdmw(bridge, document.clone(), None)?;
    application.switch_lod(1);
    let cancelled = application.pending_lod.ok_or("pending LOD")?;
    application.switch_lod(0);
    assert!(!application.accept_prepared_lod(
        cancelled.generation,
        1,
        Ok(WorkingMesh::from_document_lod(&document, 1)?)
    ));
    assert_eq!(application.active_lod_index, 0);
    application.switch_lod(1);
    let stale = application.pending_lod.ok_or("replacement pending LOD")?;
    document.lods[0].submeshes[0].positions[0][2] += 2.0;
    application.install_cdmw_document(document.clone())?;
    let replacement = application
        .mesh
        .as_ref()
        .ok_or("replacement mesh")?
        .draw_snapshot();
    assert!(!application.accept_prepared_lod(
        stale.generation,
        1,
        Ok(WorkingMesh::from_document_lod(&document, 1)?)
    ));
    application.poll_loader();
    assert_eq!(application.active_lod_index, 0);
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("retained replacement")?
            .draw_snapshot(),
        replacement
    );
    assert!(application.pending_lod.is_none());
    Ok(())
}

#[test]
fn lazy_authoring_lod_failure_retains_current_scene_and_can_retry() -> TestResult {
    let root = tempdir()?;
    let document = decode_mesh(&cdmw_formats::synthetic::two_lod_pac(), MeshFormat::Pac)?;
    let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "failed-lod", 1, 0);
    let mut application = LabApplication::new_cdmw(bridge, document.clone(), None)?;
    let before = application
        .mesh
        .as_ref()
        .ok_or("initial mesh")?
        .draw_snapshot();
    application.switch_lod(1);
    let failed = application.pending_lod.ok_or("pending LOD")?;
    assert!(application.accept_prepared_lod(
        failed.generation,
        1,
        Err("fixture failure".to_owned())
    ));
    assert!(application.status.contains("fixture failure"));
    assert_eq!(application.active_lod_index, 0);
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("retained mesh")?
            .draw_snapshot(),
        before
    );
    application.switch_lod(1);
    let retry = application.pending_lod.ok_or("retry LOD")?;
    assert_ne!(retry.generation, failed.generation);
    assert!(application.accept_prepared_lod(
        retry.generation,
        1,
        Ok(WorkingMesh::from_document_lod(&document, 1)?)
    ));
    assert_eq!(application.active_lod_index, 1);
    Ok(())
}

#[test]
#[ignore = "requires an explicitly authorized read-only PAC corpus manifest"]
fn authoring_empty_parts_real_pac_corpus() -> TestResult {
    let path = std::env::var_os("CDMW_EMPTY_PARTS_CORPUS")
        .ok_or("set CDMW_EMPTY_PARTS_CORPUS to the verified corpus manifest")?;
    let corpus: Value = serde_json::from_slice(&fs::read(path)?)?;
    let cases = corpus["cases"].as_array().ok_or("missing corpus cases")?;
    assert!(corpus["source_archives_unchanged"].as_bool() == Some(true));
    assert!(corpus["file_count"].as_u64().unwrap_or(0) >= 3);
    for case in cases {
        let original: MeshDocument = serde_json::from_slice(&fs::read(
            case["original"].as_str().ok_or("original document")?,
        )?)?;
        let root = tempdir()?;
        let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "real-empty-parts", 1, 0);
        let mut application = LabApplication::new_cdmw(bridge, original, None)?;
        for (index, path) in case["states"]
            .as_array()
            .ok_or("case states")?
            .iter()
            .enumerate()
        {
            let revision = index as u64 + 1;
            let document: MeshDocument =
                serde_json::from_slice(&fs::read(path.as_str().ok_or("state document")?)?)?;
            let state =
                cdmw_state_with_document(root.path(), "real-empty-parts", revision, &document)?;
            application.cdmw_pending_request = Some(CdmwPendingRequest {
                request_id: revision,
                event: "command_result",
                label: "PAC deletion/history".to_owned(),
                origin: None,
            });
            application.handle_cdmw_result(
                "command_result",
                revision,
                revision,
                true,
                json!({"state":state}),
                "",
            );
            assert!(
                !application.cdmw_exit_requested,
                "{} Part {}: {}",
                case["source_path"], case["part_index"], application.status
            );
            assert!(application.cdmw_pending_request.is_none());
            assert_eq!(
                application
                    .document
                    .as_deref()
                    .ok_or("resident document")?
                    .lods,
                document.lods
            );
            let actual = application
                .mesh
                .as_ref()
                .ok_or("resident graph")?
                .draw_snapshot();
            let expected = WorkingMesh::from_document(&document)?.draw_snapshot();
            assert_eq!(actual.positions, expected.positions);
            assert_eq!(actual.triangle_materials, expected.triangle_materials);
        }
        println!("PASS {} Part {}", case["source_path"], case["part_index"]);
    }
    println!(
        "Verified {} PAC files and {} Part histories through the Rust result/refresh path",
        corpus["file_count"],
        cases.len()
    );
    Ok(())
}

#[test]
fn authoring_empty_parts_keep_session_and_source_slots_through_history() -> TestResult {
    let root = tempdir()?;
    let mut original = decode_mesh(&cdmw_formats::synthetic::two_lod_pac(), MeshFormat::Pac)?;
    original.parser = cdmw_session::PACKAGE_SCHEMA.to_owned();
    let part = original.lods[0].submeshes[0].clone();
    original.lods[0].submeshes = (0..3)
        .map(|index| {
            let mut part = part.clone();
            part.name = format!("Part {index}");
            part.material = format!("Material {index}");
            part
        })
        .collect();
    let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "empty-parts", 1, 0);
    let mut application = LabApplication::new_cdmw(bridge, original.clone(), None)?;
    let mut revision = 0;
    // Delete/Undo/Redo each of the first, middle and final slots, then delete
    // all geometry. Even an empty viewport must retain the editor and history.
    for removed in [vec![0], vec![1], vec![2], vec![0, 1, 2]] {
        for deleting in [true, false, true, false] {
            revision += 1;
            let mut document = original.clone();
            if deleting {
                for &index in &removed {
                    let part = &mut document.lods[0].submeshes[index];
                    part.positions.clear();
                    part.indices.clear();
                    part.normals.clear();
                    part.uvs.clear();
                    part.source_vertex_indices.clear();
                    part.shader_masks.clear();
                }
            }
            let state = cdmw_state_with_document(root.path(), "empty-parts", revision, &document)?;
            application.cdmw_pending_request = Some(CdmwPendingRequest {
                request_id: revision,
                event: "command_result",
                label: if deleting { "Delete Selection" } else { "Undo" }.to_owned(),
                origin: None,
            });
            application.handle_cdmw_result(
                "command_result",
                revision,
                revision,
                true,
                json!({"state": state}),
                "",
            );
            assert!(!application.cdmw_exit_requested, "{}", application.status);
            assert!(application.cdmw_pending_request.is_none());
            assert_eq!(
                application.cdmw_bridge.as_ref().unwrap().shadow_revision(),
                revision
            );
            assert_eq!(application.document.as_deref().unwrap().lods, document.lods);
            let snapshot = application
                .mesh
                .as_ref()
                .ok_or("resident graph")?
                .draw_snapshot();
            let expected = WorkingMesh::from_document(&document)?.draw_snapshot();
            assert_eq!(snapshot.positions, expected.positions);
            assert_eq!(snapshot.triangle_materials, expected.triangle_materials);
        }
    }
    Ok(())
}

#[test]
fn authoring_graph_refresh_reuses_attributes_and_rebuilds_changed_topology() -> TestResult {
    let root = tempdir()?;
    let mut document = decode_mesh(&cdmw_formats::synthetic::two_lod_pac(), MeshFormat::Pac)?;
    let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "graph-refresh", 1, 0);
    let mut application = LabApplication::new_cdmw(bridge, document.clone(), None)?;
    let initial = application
        .mesh
        .as_ref()
        .ok_or("initial graph")?
        .draw_snapshot();
    let part = &mut document.lods[0].submeshes[0];
    part.positions[0] = [2.0, 3.0, 4.0];
    part.normals[0] = [0.2, 0.3, 0.4];
    part.uvs[0] = [0.6, 0.7];
    part.shader_masks = vec![[0.2, 0.5, 0.8]; part.positions.len()];
    application.install_cdmw_document(document.clone())?;
    let refreshed = application
        .mesh
        .as_ref()
        .ok_or("refreshed graph")?
        .draw_snapshot();
    let expected = WorkingMesh::from_document(&document)?.draw_snapshot();
    assert_eq!(refreshed.mesh_identity, initial.mesh_identity);
    assert_eq!(refreshed.topology_generation, initial.topology_generation);
    assert_eq!(refreshed.positions, expected.positions);
    assert_eq!(refreshed.normals, expected.normals);
    assert_eq!(refreshed.uvs, expected.uvs);
    assert_eq!(refreshed.shader_masks, expected.shader_masks);
    document.lods[0].submeshes[0].indices.swap(0, 1);
    application.install_cdmw_document(document.clone())?;
    let rebuilt = application
        .mesh
        .as_ref()
        .ok_or("rebuilt graph")?
        .draw_snapshot();
    assert_ne!(rebuilt.mesh_identity, refreshed.mesh_identity);
    assert_eq!(
        rebuilt.indices,
        WorkingMesh::from_document(&document)?
            .draw_snapshot()
            .indices
    );
    assert!(application.lod_sessions.iter().all(Option::is_none));
    Ok(())
}

#[test]
#[ignore = "reports selected-LOD construction, resident refresh and first deferred-LOD completion timing"]
fn authoring_lod_graph_reuse_benchmark() -> TestResult {
    use std::hint::black_box;
    use std::time::Instant;
    let mut document = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("base.dds"),
        MeshFormat::Pam,
    )?;
    let vertex_count = 99_999_usize;
    let part = &mut document.lods[0].submeshes[0];
    part.positions = (0..vertex_count)
        .map(|index| {
            let base = (index / 3) as f32;
            match index % 3 {
                0 => [base, 0.0, 0.0],
                1 => [base + 0.5, 0.0, 0.0],
                _ => [base, 0.5, 0.0],
            }
        })
        .collect();
    part.normals = vec![[0.0, 0.0, 1.0]; vertex_count];
    part.uvs = vec![[0.0, 0.0]; vertex_count];
    part.shader_masks = vec![[0.2, 0.5, 0.8]; vertex_count];
    part.indices = (0..vertex_count as u32).collect();
    part.source_vertex_indices = (0..vertex_count as i32).collect();
    let lod = document.lods[0].clone();
    document.lods = (0..4)
        .map(|level| {
            let mut value = lod.clone();
            value.level = level;
            value
        })
        .collect();
    document.lod_count_reported = 4;
    let cancellation = cdmw_archive::CancellationToken::default();
    let started = Instant::now();
    let all = crate::loader::build_lod_meshes(black_box(&document), &cancellation)?;
    let all_time = started.elapsed();
    let expected = all[2].draw_snapshot();
    drop(all);
    let started = Instant::now();
    let mut selected = WorkingMesh::from_document_lod(black_box(&document), 2)?;
    let selected_time = started.elapsed();
    assert_eq!(selected.draw_snapshot().fingerprint, expected.fingerprint);
    document.lods[2].submeshes[0].positions[0][2] += 0.25;
    let started = Instant::now();
    assert!(selected.refresh_from_document_lod(black_box(&document), 2)?);
    let refresh_time = started.elapsed();
    let fresh = WorkingMesh::from_document_lod(&document, 2)?.draw_snapshot();
    assert_eq!(selected.draw_snapshot().fingerprint, fresh.fingerprint);
    let expected_deferred_fingerprint = fresh.fingerprint.clone();
    drop(fresh);
    drop(selected);
    drop(expected);
    let root = tempdir()?;
    let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "deferred-lod-benchmark", 1, 0);
    let mut application = LabApplication::new_cdmw(bridge, document, None)?;
    assert_eq!(application.active_lod_index, 0);
    assert!(application.lod_sessions.iter().all(Option::is_none));
    // Include the real bounded worker, result polling and headless scene
    // installation. This excludes startup, GPU upload and visible frame time.
    let started = Instant::now();
    application.switch_lod(2);
    let request_time = started.elapsed();
    let pending = application
        .pending_lod
        .ok_or("missing deferred LOD request")?;
    assert_eq!(application.active_lod_index, 0);
    let deadline = started + std::time::Duration::from_secs(10);
    while application.pending_lod.is_some() && Instant::now() < deadline {
        application.poll_loader();
        if application.pending_lod.is_some() {
            std::thread::sleep(std::time::Duration::from_millis(1));
        }
    }
    let deferred_time = started.elapsed();
    assert!(
        application.pending_lod.is_none(),
        "deferred LOD worker did not complete: {}",
        application.status
    );
    assert_eq!(application.active_lod_index, 2, "{}", application.status);
    assert_eq!(application.current_generation, pending.generation);
    assert_eq!(
        application.lod_document_generation,
        pending.document_generation
    );
    assert!(
        application.lod_sessions[0].is_some(),
        "the previous LOD must be parked"
    );
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("deferred LOD mesh")?
            .draw_snapshot()
            .fingerprint,
        expected_deferred_fingerprint
    );
    eprintln!(
        "lods=4 vertices_per_lod={vertex_count} eager_graphs_ms={:.3} selected_graph_ms={:.3} resident_refresh_ms={:.3} startup_graphs_before=4 startup_graphs_after=1",
        all_time.as_secs_f64() * 1000.0,
        selected_time.as_secs_f64() * 1000.0,
        refresh_time.as_secs_f64() * 1000.0
    );
    eprintln!(
        "first_deferred_lod=2 request_ms={:.3} request_to_headless_acceptance_ms={:.3} polling_interval_ms=1 gpu_upload_included=false visible_frame_included=false",
        request_time.as_secs_f64() * 1000.0,
        deferred_time.as_secs_f64() * 1000.0
    );
    Ok(())
}

#[test]
fn lod_switch_rolls_back_an_active_edit_before_parking_the_session() -> TestResult {
    let mut application = two_lod_application()?;
    application.select_all_vertices();
    application.viewport_tool = ViewportTool::Move;
    let mesh = application.mesh.as_ref().ok_or("missing LOD0")?;
    let before = mesh.structural_fingerprint();
    let selection_before = mesh.selection.clone();
    let pivot = OrbitCamera::selected_center(mesh).ok_or("missing selection pivot")?;
    let center = application
        .camera
        .project(pivot, viewport())
        .ok_or("missing projected pivot")?
        .screen;
    application.begin_primary_gesture(viewport(), center);
    application.update_primary_gesture(viewport(), center + Vec2::new(25.0, 0.0), false);
    assert_ne!(
        application
            .mesh
            .as_ref()
            .ok_or("missing edited LOD0")?
            .structural_fingerprint(),
        before
    );
    application.handle_actions(vec![UiAction::SwitchLod(1), UiAction::SwitchLod(0)]);
    let restored = application.mesh.as_ref().ok_or("missing restored LOD0")?;
    assert_eq!(restored.structural_fingerprint(), before);
    assert_eq!(restored.selection, selection_before);
    assert_eq!(application.history.undo_len(), 0);
    assert_eq!(application.operator.state(), OperatorState::Idle);
    assert!(application.edit_gesture.is_none());
    assert!(application.selection_gesture.is_none());
    assert!(!application.raw_primary_captured);
    Ok(())
}

#[test]
fn every_selection_domain_and_shape_runs_through_the_app_headlessly() -> TestResult {
    for domain in [
        SelectionDomain::Vertex,
        SelectionDomain::Edge,
        SelectionDomain::Face,
    ] {
        for tool in [
            SelectionTool::Click,
            SelectionTool::Brush,
            SelectionTool::Rectangle,
            SelectionTool::Lasso,
        ] {
            run_selection_gesture(&mut triangle_application()?, domain, tool)?;
        }
    }
    Ok(())
}

#[test]
fn visible_and_xray_selection_use_their_distinct_query_paths() -> TestResult {
    let mut visible = triangle_application()?;
    visible.selection_domain = SelectionDomain::Face;
    visible.selection_tool = SelectionTool::Click;
    visible.selection_visible_only = true;
    let point = projected_domain_point(&mut visible, SelectionDomain::Face)?;
    visible.begin_primary_gesture(viewport(), point);
    visible.finish_primary_gesture();
    let visible_stats = visible
        .last_selection_stats
        .ok_or("missing visible stats")?;
    assert!(visible_stats.depth_triangles_inspected > 0);

    let mut xray = triangle_application()?;
    xray.selection_domain = SelectionDomain::Face;
    xray.selection_tool = SelectionTool::Click;
    xray.selection_visible_only = false;
    let point = projected_domain_point(&mut xray, SelectionDomain::Face)?;
    xray.begin_primary_gesture(viewport(), point);
    xray.finish_primary_gesture();
    let xray_stats = xray.last_selection_stats.ok_or("missing X-Ray stats")?;
    assert_eq!(xray_stats.depth_triangles_inspected, 0);
    Ok(())
}

#[test]
fn camera_modes_and_resize_are_headless_and_aspect_safe() -> TestResult {
    let mut application = triangle_application()?;
    for view in [
        StandardView::Front,
        StandardView::Back,
        StandardView::Left,
        StandardView::Right,
        StandardView::Top,
        StandardView::Bottom,
    ] {
        let before = application.camera.revision();
        application.handle_actions(vec![UiAction::StandardView(view)]);
        assert!(application.camera.revision() > before);
    }
    let before = application.camera.revision();
    application.camera.orbit(Vec2::new(18.0, -9.0));
    application.camera.pan(Vec2::new(7.0, 5.0), viewport());
    application.camera.zoom(120.0);
    assert!(application.camera.revision() >= before + 3);

    application.handle_actions(vec![UiAction::FrameAll]);
    let camera = application.camera.clone();
    for rectangle in [
        egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1_200.0, 400.0)),
        egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(400.0, 1_200.0)),
    ] {
        let target = camera.target();
        let origin = camera
            .project(target, rectangle)
            .ok_or("origin projection")?;
        let x = camera
            .project(target + camera.right() * 0.25, rectangle)
            .ok_or("X projection")?;
        let y = camera
            .project(target + camera.up() * 0.25, rectangle)
            .ok_or("Y projection")?;
        let x_pixels = x.screen.distance(origin.screen);
        let y_pixels = y.screen.distance(origin.screen);
        assert!((x_pixels - y_pixels).abs() <= x_pixels.max(y_pixels) * 0.001);
        application.update_viewport_rect(rectangle);
        assert!(application.ensure_projection(rectangle));
        assert_eq!(
            application
                .projection
                .as_ref()
                .ok_or("projection")?
                .rectangle,
            rectangle
        );
    }

    for mode in [
        ViewMode::TexturedSolid,
        ViewMode::GameOutdoor,
        ViewMode::BaseColor,
        ViewMode::NormalMap,
        ViewMode::UvChecker,
        ViewMode::BaseAlpha,
        ViewMode::PartId,
        ViewMode::MaterialResponse,
        ViewMode::LayerMask,
        ViewMode::Solid,
        ViewMode::SolidWire,
        ViewMode::Wireframe,
        ViewMode::Vertices,
        ViewMode::WireVertices,
        ViewMode::XRay,
    ] {
        application.view_mode = mode;
        assert!(!application.view_mode.label().is_empty());
    }
    application.show_normals = true;
    application.show_bounds = true;
    assert!(application.show_normals && application.show_bounds);
    Ok(())
}

fn run_edit_tool(tool: ViewportTool) -> TestResult {
    let mut application = triangle_application()?;
    application.select_all_vertices();
    application.viewport_tool = tool;
    application.brush_radius = 2_000.0;
    let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
    let before = mesh.structural_fingerprint();
    let selection_before = mesh.selection.clone();
    let pivot = OrbitCamera::selected_center(mesh).ok_or("missing selection pivot")?;
    let center = application
        .camera
        .project(pivot, viewport())
        .ok_or("missing projected pivot")?
        .screen;
    let (start, end) = if tool == ViewportTool::Rotate {
        let ring = rotation_ring(&application.camera, pivot, GizmoAxis::Z, viewport());
        (
            *ring.first().ok_or("missing rotation ring")?,
            *ring.get(ring.len() / 4).ok_or("short rotation ring")?,
        )
    } else if tool.sculpt_tool().is_some() {
        let point = projected_domain_point(&mut application, SelectionDomain::Vertex)?;
        (point, point + Vec2::new(20.0, -8.0))
    } else {
        (center, center + Vec2::new(20.0, -8.0))
    };
    application.begin_primary_gesture(viewport(), start);
    if application.edit_gesture.is_none() {
        return Err(format!("{tool:?} did not start").into());
    }
    application.update_primary_gesture(viewport(), end, true);
    application.finish_primary_gesture();
    let changed = application
        .mesh
        .as_ref()
        .ok_or("missing mesh")?
        .structural_fingerprint();
    if changed == before {
        return Err(format!("{tool:?} did not change the mesh").into());
    }
    assert_eq!(application.history.undo_len(), 1);
    assert_eq!(
        application.mesh.as_ref().ok_or("missing mesh")?.selection,
        selection_before
    );
    application.handle_actions(vec![UiAction::Undo]);
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("missing mesh")?
            .structural_fingerprint(),
        before
    );
    application.handle_actions(vec![UiAction::Redo]);
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("missing mesh")?
            .structural_fingerprint(),
        changed
    );
    application
        .mesh
        .as_ref()
        .ok_or("missing mesh")?
        .validate()?;
    Ok(())
}

#[test]
fn every_transform_and_sculpt_tool_round_trips_headlessly() -> TestResult {
    for tool in [
        ViewportTool::Move,
        ViewportTool::Rotate,
        ViewportTool::Scale,
        ViewportTool::Grab,
        ViewportTool::Smooth,
        ViewportTool::Inflate,
        ViewportTool::Pinch,
    ] {
        run_edit_tool(tool)?;
    }
    Ok(())
}

fn symmetry_handles(
    application: &LabApplication,
) -> Result<(VertexHandle, VertexHandle, VertexHandle), Box<dyn std::error::Error>> {
    let mesh = application.mesh.as_ref().ok_or("missing symmetry mesh")?;
    let find = |position: [f32; 3]| {
        mesh.vertices()
            .find_map(|(handle, vertex)| (vertex.position == position).then_some(handle))
            .ok_or_else(|| -> Box<dyn std::error::Error> {
                format!("missing symmetry vertex {position:?}").into()
            })
    };
    Ok((
        find([-1.0, 0.0, 0.0])?,
        find([1.0, 0.0, 0.0])?,
        find([2.0, 2.0, 0.0])?,
    ))
}

fn projected_vertex(
    application: &LabApplication,
    handle: VertexHandle,
) -> Result<Vec2, Box<dyn std::error::Error>> {
    let position = Vec3::from_array(
        application
            .mesh
            .as_ref()
            .and_then(|mesh| mesh.vertex(handle))
            .ok_or("missing symmetry vertex")?
            .position,
    );
    application
        .camera
        .project(position, viewport())
        .map(|point| point.screen)
        .ok_or_else(|| "symmetry vertex is outside the camera".into())
}

#[test]
fn grab_symmetry_reflects_axis_delta_and_off_preserves_the_existing_stroke() -> TestResult {
    let mut off = symmetry_application()?;
    let (off_left, off_right, _) = symmetry_handles(&off)?;
    let off_right_before = off
        .mesh
        .as_ref()
        .and_then(|mesh| mesh.vertex(off_right))
        .ok_or("right vertex")?
        .position;
    let off_point = projected_vertex(&off, off_left)?;
    off.viewport_tool = ViewportTool::Grab;
    off.brush_radius = 32.0;
    off.begin_primary_gesture(viewport(), off_point);
    off.update_primary_gesture(viewport(), off_point + Vec2::new(18.0, -7.0), true);
    off.finish_primary_gesture();
    assert_eq!(off.history.undo_len(), 1);
    assert_eq!(
        off.mesh
            .as_ref()
            .and_then(|mesh| mesh.vertex(off_right))
            .ok_or("right vertex")?
            .position,
        off_right_before,
        "Off must retain the pre-symmetry brush behavior"
    );

    let mut mirrored = symmetry_application()?;
    let (left, right, unmatched) = symmetry_handles(&mirrored)?;
    let before = mirrored
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .vertices()
        .map(|(handle, vertex)| (handle, Vec3::from_array(vertex.position)))
        .collect::<HashMap<_, _>>();
    let point = projected_vertex(&mirrored, left)?;
    mirrored.viewport_tool = ViewportTool::Grab;
    mirrored.sculpt_symmetry = SculptSymmetry::X;
    mirrored.brush_radius = 32.0;
    mirrored.begin_primary_gesture(viewport(), point);
    assert!(mirrored.status.contains("unmatched untouched"));
    mirrored.update_primary_gesture(viewport(), point + Vec2::new(18.0, -7.0), true);
    mirrored.finish_primary_gesture();
    let mesh = mirrored.mesh.as_ref().ok_or("mesh")?;
    let left_delta = Vec3::from_array(mesh.vertex(left).ok_or("left")?.position) - before[&left];
    let right_delta =
        Vec3::from_array(mesh.vertex(right).ok_or("right")?.position) - before[&right];
    assert!((right_delta.x + left_delta.x).abs() < 1.0e-5);
    assert!((right_delta.y - left_delta.y).abs() < 1.0e-5);
    assert!((right_delta.z - left_delta.z).abs() < 1.0e-5);
    assert_eq!(
        Vec3::from_array(mesh.vertex(unmatched).ok_or("unmatched")?.position),
        before[&unmatched]
    );
    assert_eq!(mirrored.history.undo_len(), 1);
    Ok(())
}

#[test]
fn pinch_smooth_and_inflate_keep_mirror_partners_symmetric_in_one_history_entry() -> TestResult {
    for tool in [
        ViewportTool::Pinch,
        ViewportTool::Smooth,
        ViewportTool::Inflate,
    ] {
        let mut application = symmetry_application()?;
        let (left, right, unmatched) = symmetry_handles(&application)?;
        let unmatched_before = application
            .mesh
            .as_ref()
            .and_then(|mesh| mesh.vertex(unmatched))
            .ok_or("unmatched")?
            .position;
        let point = projected_vertex(&application, left)? + Vec2::new(8.0, -4.0);
        application.viewport_tool = tool;
        application.sculpt_symmetry = SculptSymmetry::X;
        application.brush_radius = 48.0;
        application.brush_strength = 0.3;
        application.begin_primary_gesture(viewport(), point);
        assert!(application.edit_gesture.is_some(), "{tool:?} did not start");
        application.finish_primary_gesture();
        let mesh = application.mesh.as_ref().ok_or("mesh")?;
        let left_position = Vec3::from_array(mesh.vertex(left).ok_or("left")?.position);
        let right_position = Vec3::from_array(mesh.vertex(right).ok_or("right")?.position);
        assert!(
            (right_position.x + left_position.x).abs() < 1.0e-4
                && (right_position.y - left_position.y).abs() < 1.0e-4
                && (right_position.z - left_position.z).abs() < 1.0e-4,
            "{tool:?} did not preserve reflected positions: left={left_position:?}, right={right_position:?}"
        );
        assert_eq!(
            mesh.vertex(unmatched).ok_or("unmatched")?.position,
            unmatched_before
        );
        assert_eq!(application.history.undo_len(), 1);
    }
    Ok(())
}

#[test]
fn the_sculpt_control_strokes_through_the_view_like_the_brush_and_puts_the_panel_back() -> TestResult
{
    let mut application = symmetry_application()?;
    let (left, right, unmatched) = symmetry_handles(&application)?;
    application.viewport_rect = Some(viewport());
    let mesh = application.mesh.as_ref().ok_or("mesh")?;
    let target = mesh.vertex(left).ok_or("left")?.position;
    let unmatched_before = mesh.vertex(unmatched).ok_or("unmatched")?.position;
    let left_before = Vec3::from_array(target);
    let radius = 48.0 * application.camera.world_units_per_pixel(viewport());
    let panel = (
        application.viewport_tool,
        application.brush_radius,
        application.brush_strength,
    );
    let outcome = application.apply_editor_control(
        "sculpt",
        &serde_json::json!({"tool": "inflate", "points": [target], "radius": radius, "strength": 0.3,
                            "symmetry": "x", "dabs": 3}),
    );
    assert!(outcome.ok, "{}", outcome.message);
    assert_eq!(outcome.state["dabs"], 3);
    assert!(
        outcome.state["vertices_reached"].as_u64().unwrap_or(0) > 0,
        "{}",
        outcome.state
    );
    let mesh = application.mesh.as_ref().ok_or("mesh")?;
    let left_position = Vec3::from_array(mesh.vertex(left).ok_or("left")?.position);
    let right_position = Vec3::from_array(mesh.vertex(right).ok_or("right")?.position);
    assert!(
        left_position.distance(left_before) > 1.0e-5,
        "the stroke did not move the surface"
    );
    assert!(
        (right_position.x + left_position.x).abs() < 1.0e-4
            && (right_position.y - left_position.y).abs() < 1.0e-4
            && (right_position.z - left_position.z).abs() < 1.0e-4,
        "symmetry was not kept: left={left_position:?}, right={right_position:?}"
    );
    assert_eq!(
        mesh.vertex(unmatched).ok_or("unmatched")?.position,
        unmatched_before
    );
    assert_eq!(
        application.history.undo_len(),
        1,
        "one stroke is one Undo step"
    );
    assert_eq!(
        (
            application.viewport_tool,
            application.brush_radius,
            application.brush_strength
        ),
        panel
    );

    let off_screen = application.apply_editor_control(
        "sculpt",
        &serde_json::json!({"tool": "smooth", "points": [[1.0e4, 0.0, 0.0]], "radius": radius}),
    );
    assert!(
        !off_screen.ok && off_screen.message.contains("not in the 3D view"),
        "{}",
        off_screen.message
    );
    // A point on the same line of sight, far in front of the surface the brush would reach:
    // the camera looks at another side than the point, so nothing is sculpted.
    let ray = (left_position - application.camera.eye()).normalize();
    let toward_eye = left_position - ray * radius * 6.0;
    let wrong_side = application.apply_editor_control(
        "sculpt",
        &serde_json::json!({"tool": "inflate", "points": [toward_eye.to_array()], "radius": radius}),
    );
    assert!(
        !wrong_side.ok && wrong_side.message.contains("another side"),
        "{}",
        wrong_side.message
    );
    let too_long = application.apply_editor_control(
        "sculpt",
        &serde_json::json!({"tool": "smooth", "points": vec![left_position.to_array(); 32], "radius": radius, "dabs": 32}),
    );
    assert!(
        !too_long.ok && too_long.message.contains("at most"),
        "{}",
        too_long.message
    );
    assert_eq!(application.history.undo_len(), 1);
    Ok(())
}

#[test]
fn mirrored_sculpt_commit_attempts_one_cdmw_candidate_transaction() -> TestResult {
    let root = tempdir()?;
    let mut application = symmetry_application()?;
    application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "symmetry-transaction-session",
        1,
        0,
    ));
    let (left, _, _) = symmetry_handles(&application)?;
    let point = projected_vertex(&application, left)?;
    application.viewport_tool = ViewportTool::Inflate;
    application.sculpt_symmetry = SculptSymmetry::X;
    application.brush_radius = 40.0;
    application.begin_primary_gesture(viewport(), point);
    application.finish_primary_gesture();
    assert_eq!(application.history.undo_len(), 1);
    assert_eq!(application.cdmw_transaction_attempts, 1);
    assert!(application.edit_gesture.is_none());
    Ok(())
}

#[test]
fn symmetry_plane_vertex_is_applied_once_and_cannot_leave_the_plane() -> TestResult {
    let mut application = symmetry_application()?;
    let plane = application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .vertices()
        .find_map(|(handle, vertex)| (vertex.position == [0.0, 1.0, 0.0]).then_some(handle))
        .ok_or("plane vertex")?;
    let before = Vec3::from_array(
        application
            .mesh
            .as_ref()
            .and_then(|mesh| mesh.vertex(plane))
            .ok_or("plane vertex")?
            .position,
    );
    let point = projected_vertex(&application, plane)?;
    let screen_delta = Vec2::new(16.0, -6.0);
    let expected_delta = SculptSymmetry::X.plane_vector(
        application
            .camera
            .screen_delta_to_world(screen_delta, viewport()),
    );
    application.viewport_tool = ViewportTool::Grab;
    application.sculpt_symmetry = SculptSymmetry::X;
    application.brush_radius = 3.0;
    application.begin_primary_gesture(viewport(), point);
    application.update_primary_gesture(viewport(), point + screen_delta, true);
    application.finish_primary_gesture();
    let after = Vec3::from_array(
        application
            .mesh
            .as_ref()
            .and_then(|mesh| mesh.vertex(plane))
            .ok_or("plane vertex")?
            .position,
    );
    let actual_delta = after - before;
    assert!(after.x.abs() < 1.0e-7);
    assert!(actual_delta.distance(expected_delta) < 1.0e-5);
    assert_eq!(application.history.undo_len(), 1);
    Ok(())
}

#[test]
fn app_cancellation_restores_the_exact_working_state() -> TestResult {
    let mut application = triangle_application()?;
    application.select_all_vertices();
    application.viewport_tool = ViewportTool::Move;
    let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
    let before = mesh.structural_fingerprint();
    let selection_before = mesh.selection.clone();
    let pivot = OrbitCamera::selected_center(mesh).ok_or("missing selection pivot")?;
    let center = application
        .camera
        .project(pivot, viewport())
        .ok_or("missing projected pivot")?
        .screen;
    application.begin_primary_gesture(viewport(), center);
    application.update_primary_gesture(viewport(), center + Vec2::new(25.0, 0.0), false);
    assert_ne!(
        application
            .mesh
            .as_ref()
            .ok_or("missing mesh")?
            .structural_fingerprint(),
        before
    );
    application.cancel_active_gesture("headless cancellation");
    let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
    assert_eq!(mesh.structural_fingerprint(), before);
    assert_eq!(mesh.selection, selection_before);
    assert_eq!(application.history.undo_len(), 0);
    assert_eq!(application.operator.state(), OperatorState::Idle);
    Ok(())
}

#[test]
fn every_topology_action_round_trips_geometry_and_selection() -> TestResult {
    for action in [
        UiAction::DuplicateFaces,
        UiAction::DuplicateFacesToNewSubmesh,
        UiAction::SubdivideFaces,
        UiAction::ExtrudeFaces,
        UiAction::InsetFaces,
        UiAction::DeleteFaces,
    ] {
        let expects_new_submesh = matches!(action, UiAction::DuplicateFacesToNewSubmesh);
        let mut application = triangle_application()?;
        application.select_all_faces();
        let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
        let before = mesh.structural_fingerprint();
        let selection_before = mesh.selection.clone();
        application.handle_actions(vec![action]);
        let changed = application
            .mesh
            .as_ref()
            .ok_or("missing mesh")?
            .structural_fingerprint();
        assert_ne!(changed, before);
        if expects_new_submesh {
            let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
            assert!(mesh.selection.faces.iter().all(|handle| {
                mesh.face(*handle)
                    .is_some_and(|face| face.submesh == 1 && face.material == 0)
            }));
        }
        assert_eq!(application.history.undo_len(), 1);
        application.handle_actions(vec![UiAction::Undo]);
        let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
        assert_eq!(mesh.structural_fingerprint(), before);
        assert_eq!(mesh.selection, selection_before);
        application.handle_actions(vec![UiAction::Redo]);
        let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
        assert_eq!(mesh.structural_fingerprint(), changed);
        if expects_new_submesh {
            assert!(mesh.selection.faces.iter().all(|handle| {
                mesh.face(*handle)
                    .is_some_and(|face| face.submesh == 1 && face.material == 0)
            }));
        }
        mesh.validate()?;
    }

    let mut application = triangle_application()?;
    application.handle_actions(vec![UiAction::SelectAllEdges]);
    let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
    let before = mesh.structural_fingerprint();
    let selection_before = mesh.selection.clone();
    assert_eq!(selection_before.edges.len(), 3);
    application.handle_actions(vec![UiAction::SubdivideEdges]);
    let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
    let changed = mesh.structural_fingerprint();
    assert_ne!(changed, before);
    assert_eq!(mesh.faces().count(), 4);
    assert_eq!(mesh.selection.edges.len(), 6);
    assert_eq!(application.history.undo_len(), 2);
    application.handle_actions(vec![UiAction::Undo]);
    let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
    assert_eq!(mesh.structural_fingerprint(), before);
    assert_eq!(mesh.selection, selection_before);
    application.handle_actions(vec![UiAction::Redo]);
    let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
    assert_eq!(mesh.structural_fingerprint(), changed);
    assert_eq!(mesh.selection.edges.len(), 6);
    mesh.validate()?;
    Ok(())
}

#[test]
#[ignore = "requires CDMW_RUST_MESH_PATH to name a caller-supplied mesh"]
fn caller_selected_mesh_select_linked_is_selection_only_and_undoable() -> TestResult {
    let path = std::path::PathBuf::from(std::env::var("CDMW_RUST_MESH_PATH")?);
    let bytes = std::fs::read(&path)?;
    let format = MeshFormat::from_path(&path)?;
    let document = decode_mesh(&bytes, format)?;
    let baseline = WorkingMesh::from_document(&document)?;
    let geometry_fingerprint = baseline.structural_fingerprint();

    for domain in [
        SelectionDomain::Vertex,
        SelectionDomain::Edge,
        SelectionDomain::Face,
    ] {
        let mut mesh = baseline.clone();
        let (seed, total) = match domain {
            SelectionDomain::Vertex => {
                let handle = mesh
                    .vertices()
                    .next()
                    .map(|(handle, _)| handle)
                    .ok_or("missing vertex")?;
                (
                    Selection {
                        vertices: [handle].into_iter().collect(),
                        ..Selection::default()
                    },
                    mesh.vertices().count(),
                )
            }
            SelectionDomain::Edge => {
                let handle = mesh
                    .edges()
                    .next()
                    .map(|(handle, _)| handle)
                    .ok_or("missing edge")?;
                (
                    Selection {
                        edges: [handle].into_iter().collect(),
                        ..Selection::default()
                    },
                    mesh.edges().count(),
                )
            }
            SelectionDomain::Face => {
                let handle = mesh
                    .faces()
                    .next()
                    .map(|(handle, _)| handle)
                    .ok_or("missing face")?;
                (
                    Selection {
                        faces: [handle].into_iter().collect(),
                        ..Selection::default()
                    },
                    mesh.faces().count(),
                )
            }
        };
        mesh.set_selection(seed.clone())?;
        let before = mesh.clone();
        let started = std::time::Instant::now();
        let linked = selection_after_command(&mesh, domain, SelectionCommand::SelectLinked);
        let elapsed_ms = started.elapsed().as_secs_f64() * 1_000.0;
        let linked_count = match domain {
            SelectionDomain::Vertex => linked.vertices.len(),
            SelectionDomain::Edge => linked.edges.len(),
            SelectionDomain::Face => linked.faces.len(),
        };
        assert!((1..=total).contains(&linked_count));
        mesh.set_selection(linked.clone())?;
        let mut history = History::new(HISTORY_BUDGET_BYTES);
        history.commit("select linked", before, &mesh)?;
        history.undo(&mut mesh)?;
        assert_eq!(mesh.selection, seed);
        assert_eq!(mesh.structural_fingerprint(), geometry_fingerprint);
        history.redo(&mut mesh)?;
        assert_eq!(mesh.selection, linked);
        assert_eq!(mesh.structural_fingerprint(), geometry_fingerprint);
        mesh.validate()?;
        eprintln!(
            "caller-selected {domain:?} Linked: {linked_count}/{total} elements in {elapsed_ms:.2} ms"
        );
    }
    Ok(())
}

#[test]
#[ignore = "requires a local Direct3D 12 adapter"]
fn offscreen_dye_mask_highlight_and_test_swatches() -> TestResult {
    // RGB mask channel separation and isolation in the Layer Mask view, and a
    // viewport-only test dye that recolours only its channel and turns off cleanly.
    let report = pollster::block_on(cdmw_render_wgpu::run_headless_dye_mask_proof())?;
    eprintln!("{report}");
    Ok(())
}

#[test]
#[ignore = "requires a local Direct3D 12 adapter"]
fn offscreen_effect_hdr_bloom_and_secondary_layers() -> TestResult {
    // The shared Rgba16Float VFX pass: post-blend ACES, multi-mip bloom,
    // dissolve, secondary scroll and texture, Fresnel; 1x and 4x MSAA.
    let report = pollster::block_on(cdmw_render_wgpu::run_headless_effect_hdr_proof())?;
    eprintln!("{report}");
    Ok(())
}

#[test]
#[ignore = "requires a local Direct3D 12 adapter"]
fn offscreen_d3d12_renders_every_mode_without_a_window() -> TestResult {
    let application = triangle_application()?;
    let snapshot = application
        .mesh
        .as_ref()
        .ok_or("missing mesh")?
        .draw_snapshot();
    let proof_path = std::env::var_os("CDMW_RUST_MATERIAL_PROOF_BMP").map(std::path::PathBuf::from);
    let report = if let Some(proof_path) = proof_path.as_deref() {
        pollster::block_on(
            cdmw_render_wgpu::run_headless_render_smoke_with_material_proof(&snapshot, proof_path),
        )?
    } else {
        pollster::block_on(cdmw_render_wgpu::run_headless_render_smoke(&snapshot))?
    };
    assert_eq!(report.adapter.backend, "Dx12");
    assert_eq!(report.modes_rendered, 15);
    assert_eq!(report.viewport_sizes_rendered, 3);
    assert_eq!(report.frames_rendered, 86);
    assert_eq!(report.dds_textures_uploaded, 16);
    assert_eq!(report.sampled_material_roles, 13);
    assert_eq!(report.material_ranges_rendered, 2);
    assert!(report.composed_material_pixels_changed > 0);
    assert!(report.emissive_factor_pixels_changed > 0);
    assert!(report.roughness_factor_pixels_changed > 0);
    assert!(report.metalness_factor_pixels_changed > 0);
    assert!(report.specular_factor_pixels_changed > 0);
    assert!(report.specular_texture_pixels_changed > 0);
    assert_eq!(report.dielectric_specular_pixels_changed, 0);
    assert!(report.glossiness_texture_pixels_changed > 0);
    // Glossiness also changes dielectric roughness. Its small contribution
    // used to quantize away in this lighting; shadows can expose it. The
    // metalness-matched comparison above proves that the channel is sampled.
    assert!(report.height_texture_pixels_changed > 0);
    assert_eq!(report.disabled_height_pixels_changed, 0);
    assert!(report.hair_flow_pixels_changed > 0);
    assert_eq!(report.non_hair_flow_pixels_changed, 0);
    assert!(report.layer_mask_pixels_changed > 0);
    assert!(report.layer_mask_channel_pixels_changed > 0);
    assert_eq!(report.part_id_colors_rendered, 2);
    assert!(report.outdoor_lighting_pixels_changed > 0);
    assert!(report.bone_overlay_pixels_changed > 0);
    assert!(report.effect_overlay_pixels_changed > 0);
    assert!(report.opacity_cutout_pixels_removed > 0);
    assert_eq!(report.opaque_opacity_pixels_changed, 0);
    assert!(report.non_background_pixels > 0);
    assert!(report.base_color_round_trip_pixels > 0);
    assert!((35..=175).contains(&report.front_lighting_luma_percent));
    assert_eq!(report.category_materials_distinguished, 5);
    Ok(())
}

#[test]
#[ignore = "requires a local Direct3D 12 adapter"]
fn offscreen_d3d12_capture_pads_odd_rows_and_matches_alpha_cutout_owners() -> TestResult {
    let application = triangle_application()?;
    let snapshot = application
        .mesh
        .as_ref()
        .ok_or("missing mesh")?
        .draw_snapshot();
    let mut base_color = cdmw_texture::synthetic::rgba8_checker_dds();
    base_color[151] = 0;
    base_color[155] = 255;
    base_color[159] = 0;
    base_color[163] = 255;
    let ownership = vec![vec![0_u32]];
    let textures = [HeadlessMaterialTexture {
        bytes: &base_color,
        role: cdmw_texture::TextureRole::BaseColor,
        material_indices_by_lod: &ownership,
    }];
    let factors = [HeadlessMaterialFactors {
        factors: MaterialPreviewFactors {
            alpha_cutoff: Some(0.5),
            ..MaterialPreviewFactors::default()
        },
        material_indices_by_lod: &ownership,
    }];
    let root = tempdir()?;
    let report = pollster::block_on(cdmw_render_wgpu::run_headless_material_capture(
        &snapshot,
        &textures,
        &factors,
        HeadlessMaterialCaptureOptions {
            width: 65,
            height: 73,
            lod_index: 0,
            ..HeadlessMaterialCaptureOptions::default()
        },
        HeadlessMaterialCaptureOutput {
            textured_bmp: &root.path().join("textured.bmp"),
            base_color_bmp: &root.path().join("base-color.bmp"),
            part_id_bmp: &root.path().join("part-id.bmp"),
            normal_map: None,
            material_response: None,
            layer_mask: None,
        },
    ))?;
    assert!(report.textured.non_background_pixels > 0);
    assert_eq!(
        report.part_id.non_background_pixels,
        report.textured.non_background_pixels
    );
    assert_eq!(
        report.part_id.non_background_pixels,
        report.base_color.non_background_pixels
    );
    assert_eq!(report.owner_coverage.len(), 1);
    assert!(report.owner_coverage[0].pixel_count > 0);
    assert!(report.owner_coverage[0].pixel_count <= report.part_id.non_background_pixels);
    Ok(())
}

#[test]
#[ignore = "requires a local Direct3D 12 adapter"]
fn offscreen_d3d12_translucency_responds_to_absorption_and_texture_alpha() -> TestResult {
    let mut document = triangle_application()?
        .document
        .as_deref()
        .cloned()
        .ok_or("missing document")?;
    let mut reference = document.lods[0].submeshes[0].clone();
    reference.name = "opaque reference".to_owned();
    reference.material = "reference material".to_owned();
    for position in &mut reference.positions {
        position[0] += 3.0;
    }
    document.lods[0].submeshes.push(reference);
    let snapshot = WorkingMesh::from_document(&document)?.draw_snapshot();
    let temporary = tempdir()?;
    let root = std::env::var_os("CDMW_RUST_MATERIAL_PROOF_BMP")
        .map(std::path::PathBuf::from)
        .and_then(|path| path.parent().map(|parent| parent.join("translucency")))
        .unwrap_or_else(|| temporary.path().join("translucency"));
    std::fs::create_dir_all(&root)?;
    let ownership = vec![vec![0_u32]];
    let mut captures = Vec::new();
    let mut reference_luma = Vec::new();
    let mut material_luma = Vec::new();
    for (name, translucency, alpha, gltf_opaque) in [
        ("opaque", None, 255_u8, false),
        ("clear", Some([0.5, 0.0]), 255, false),
        // The old almost-clear pair is below one output code on this dark
        // background once glass stops painting opaque diffuse colour over it.
        ("thin", Some([0.1, 0.3]), 255, false),
        ("dense", Some([0.5, 1.0]), 255, false),
        ("zero-alpha", Some([0.5, 1.0]), 0, false),
        ("gltf-opaque-alpha", Some([0.5, 1.0]), 0, true),
        ("glowing-dense", Some([0.5, 1.0]), 255, false),
        ("masked-glow", Some([0.5, 1.0]), 255, false),
        ("clear-glow", Some([0.1, 0.0]), 255, false),
    ] {
        let mut base = cdmw_texture::synthetic::rgba8_checker_dds();
        for pixel in base[148..].chunks_exact_mut(4) {
            pixel.copy_from_slice(&[180, 160, 140, alpha]);
        }
        let mut emissive = cdmw_texture::synthetic::rgba8_checker_dds();
        for pixel in emissive[148..].chunks_exact_mut(4) {
            let mask = if name == "masked-glow" { 0 } else { 255 };
            pixel.copy_from_slice(&[mask, mask, mask, 255]);
        }
        let textures = [
            HeadlessMaterialTexture {
                bytes: &base,
                role: cdmw_texture::TextureRole::BaseColor,
                material_indices_by_lod: &ownership,
            },
            HeadlessMaterialTexture {
                bytes: &emissive,
                role: cdmw_texture::TextureRole::Emissive,
                material_indices_by_lod: &ownership,
            },
        ];
        let factors = [HeadlessMaterialFactors {
            factors: MaterialPreviewFactors {
                translucency,
                alpha_blend: Some(false),
                gltf_metallic_roughness: Some(gltf_opaque),
                emissive_color: Some([0.1, 0.8, 0.3]),
                emissive_intensity: Some(
                    if matches!(name, "glowing-dense" | "masked-glow" | "clear-glow") {
                        4.0
                    } else {
                        0.0
                    },
                ),
                opacity: Some(if gltf_opaque { 0.0 } else { 1.0 }),
                ..MaterialPreviewFactors::default()
            },
            material_indices_by_lod: &ownership,
        }];
        let base_path = root.join(format!("{name}-base.bmp"));
        let report = pollster::block_on(cdmw_render_wgpu::run_headless_material_capture(
            &snapshot,
            &textures,
            &factors,
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                lod_index: 0,
                ..HeadlessMaterialCaptureOptions::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &root.join(format!("{name}.bmp")),
                base_color_bmp: &base_path,
                part_id_bmp: &root.join(format!("{name}-parts.bmp")),
                normal_map: None,
                material_response: None,
                layer_mask: None,
            },
        ))?;
        reference_luma.push(
            report
                .owner_coverage
                .iter()
                .find(|owner| owner.material_index == 1)
                .ok_or("reference material missing")?
                .textured_mean_luma_255,
        );
        material_luma.push(
            report
                .owner_coverage
                .iter()
                .find(|owner| owner.material_index == 0)
                .ok_or("translucent material missing")?
                .textured_mean_luma_255,
        );
        captures.push(std::fs::read(base_path)?);
    }
    let difference = |pixels: &[u8]| -> u64 {
        pixels[54..]
            .chunks_exact(4)
            .zip(captures[1][54..].chunks_exact(4))
            .map(|(pixel, clear)| {
                (0..3)
                    .map(|i| u64::from(pixel[i].abs_diff(clear[i])))
                    .sum::<u64>()
            })
            .sum()
    };
    let opaque = difference(&captures[0]);
    let thin = difference(&captures[2]);
    let dense = difference(&captures[3]);
    assert!(
        opaque > dense && dense > thin && thin > 0,
        "opaque={opaque}, dense={dense}, thin={thin}"
    );
    assert_eq!(
        difference(&captures[4]),
        0,
        "zero texture alpha must transmit the background"
    );
    assert_eq!(
        &captures[5][54..],
        &captures[3][54..],
        "glTF OPAQUE ignores texture and factor alpha, matching export"
    );
    // Game translucency does not read glow inputs. Keep this separate from
    // opaque authoring, whose positive emission test is below.
    assert_eq!(
        captures[6], captures[3],
        "translucency unexpectedly drew emission"
    );
    assert_eq!(
        captures[7], captures[3],
        "translucency unexpectedly drew masked emission"
    );
    assert_eq!(
        captures[8], captures[1],
        "clear glass unexpectedly drew emission"
    );
    assert!(
        reference_luma
            .iter()
            .all(|value| *value == reference_luma[0]),
        "unselected reference appearance changed"
    );
    println!(
        "D3D12 translucency pixels: opaque={opaque}, dense={dense}, thin={thin}; captures={}",
        root.display()
    );
    Ok(())
}

#[test]
#[ignore = "requires a local Direct3D 12 adapter"]
fn offscreen_d3d12_translucency_surface_matches_exported_channels() -> TestResult {
    surface_matches_exported_channels(Some([0.4, 0.6]))
}

#[test]
#[ignore = "requires a local Direct3D 12 adapter"]
fn offscreen_d3d12_opaque_surface_matches_exported_channels() -> TestResult {
    surface_matches_exported_channels(None)
}

fn surface_matches_exported_channels(translucency: Option<[f32; 2]>) -> TestResult {
    let mut document = triangle_application()?
        .document
        .as_deref()
        .cloned()
        .ok_or("missing document")?;
    let mut reference = document.lods[0].submeshes[0].clone();
    reference.material = "unselected reference".to_owned();
    for position in &mut reference.positions {
        position[0] += 3.0;
    }
    document.lods[0].submeshes.push(reference);
    let snapshot = WorkingMesh::from_document(&document)?.draw_snapshot();
    let temporary = tempdir()?;
    let ownership = vec![vec![0_u32]];
    let mut base = cdmw_texture::synthetic::rgba8_checker_dds();
    for pixel in base[148..].chunks_exact_mut(4) {
        pixel.copy_from_slice(&[180, 160, 140, 255]);
    }
    let mut captures = Vec::new();
    let mut base_captures = Vec::new();
    let mut lumas = Vec::new();
    let mut references = Vec::new();
    for (name, surface, baked, glow) in [
        ("source", None, false, false),
        ("override", Some([Some(0.9), Some(0.0)]), false, false),
        ("export", None, true, false),
        ("override_glow", Some([Some(0.9), Some(0.0)]), false, true),
        ("export_glow", None, true, true),
    ] {
        let mut packed = cdmw_texture::synthetic::rgba8_checker_dds();
        for pixel in packed[148..].chunks_exact_mut(4) {
            pixel.copy_from_slice(if baked {
                &[255, 230, 0, 255]
            } else {
                &[255, 8, 255, 255]
            });
        }
        let textures = [
            HeadlessMaterialTexture {
                bytes: &base,
                role: cdmw_texture::TextureRole::BaseColor,
                material_indices_by_lod: &ownership,
            },
            HeadlessMaterialTexture {
                bytes: &packed,
                role: cdmw_texture::TextureRole::Material,
                material_indices_by_lod: &ownership,
            },
        ];
        let factors = [HeadlessMaterialFactors {
            factors: MaterialPreviewFactors {
                translucency,
                translucency_surface: surface,
                category_code: Some(7),
                category_confidence: Some(1.0),
                emissive_color: Some([0.1, 0.8, 0.3]),
                emissive_intensity: Some(if glow { 4.0 } else { 0.0 }),
                ..MaterialPreviewFactors::default()
            },
            material_indices_by_lod: &ownership,
        }];
        let textured = temporary.path().join(format!("{name}.bmp"));
        let base_path = temporary.path().join(format!("{name}_base.bmp"));
        let report = pollster::block_on(cdmw_render_wgpu::run_headless_material_capture(
            &snapshot,
            &textures,
            &factors,
            HeadlessMaterialCaptureOptions {
                width: 96,
                height: 96,
                lod_index: 0,
                ..HeadlessMaterialCaptureOptions::default()
            },
            HeadlessMaterialCaptureOutput {
                textured_bmp: &textured,
                base_color_bmp: &base_path,
                part_id_bmp: &temporary.path().join(format!("{name}_parts.bmp")),
                normal_map: None,
                material_response: None,
                layer_mask: None,
            },
        ))?;
        captures.push(std::fs::read(textured)?);
        base_captures.push(std::fs::read(base_path)?);
        lumas.push(
            report
                .owner_coverage
                .iter()
                .find(|row| row.material_index == 0)
                .ok_or("edited part missing")?
                .textured_mean_luma_255,
        );
        references.push(
            report
                .owner_coverage
                .iter()
                .find(|row| row.material_index == 1)
                .ok_or("reference missing")?
                .textured_mean_luma_255,
        );
    }
    assert_ne!(
        captures[0], captures[1],
        "surface controls did not affect pixels"
    );
    assert_eq!(
        captures[1], captures[2],
        "live surface must match exported G/B channels"
    );
    assert_eq!(
        captures[3], captures[4],
        "surface edits must retain emission"
    );
    if translucency.is_some() {
        assert!(
            lumas[1] < lumas[0],
            "low-shine glass should reduce reflected light: {lumas:?}"
        );
        assert_eq!(
            captures[3], captures[1],
            "game translucency unexpectedly drew emission"
        );
    } else {
        assert!(
            lumas[3] > lumas[1] + 5.0,
            "opaque emission disappeared: {lumas:?}"
        );
    }
    assert!(
        base_captures
            .iter()
            .all(|pixels| *pixels == base_captures[0]),
        "surface edits changed absorption"
    );
    assert!(
        references.iter().all(|value| *value == references[0]),
        "unselected part changed"
    );
    Ok(())
}

#[test]
#[ignore = "requires a local Direct3D 12 adapter and an owned CDMW session package"]
fn offscreen_d3d12_captures_the_exact_cdmw_material_package_without_a_window() -> TestResult {
    let manifest = std::env::var_os("CDMW_RUST_REAL_SESSION_MANIFEST")
        .map(PathBuf::from)
        .ok_or("CDMW_RUST_REAL_SESSION_MANIFEST is required")?;
    let output = std::env::var_os("CDMW_RUST_REAL_CAPTURE_BMP")
        .map(PathBuf::from)
        .ok_or("CDMW_RUST_REAL_CAPTURE_BMP is required")?;
    let report_path = std::env::var_os("CDMW_RUST_REAL_CAPTURE_REPORT_JSON").map(PathBuf::from);

    capture_cdmw_session(
        &manifest,
        &output,
        report_path.as_deref(),
        false,
        None,
        None,
        1_024,
        None,
    )?;

    let paths = cdmw_capture_paths(&output, report_path.as_deref())?;
    let report: Value = serde_json::from_slice(&fs::read(paths.report)?)?;
    let uploaded = report["dds_textures_uploaded"]
        .as_u64()
        .ok_or("upload count")?;
    let range_count = report["material_ranges_rendered"]
        .as_u64()
        .ok_or("material range count")?;
    let owner_coverage = report["owner_coverage"]
        .as_array()
        .ok_or("owner coverage")?;
    assert!(uploaded > 0);
    assert!(range_count > 0);
    assert_eq!(owner_coverage.len() as u64, range_count);
    assert!(owner_coverage.iter().all(|owner| {
        owner["pixel_count"]
            .as_u64()
            .is_some_and(|pixel_count| pixel_count > 0)
    }));
    assert!(paths.textured.is_file());
    assert!(paths.base_color.is_file());
    assert!(paths.part_id.is_file());
    Ok(())
}

#[test]
fn view_ticks_reopen_from_cdmw_state_and_return_with_finish() -> TestResult {
    let root = tempdir()?;
    let mut document = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("body.dds"),
        MeshFormat::Pam,
    )?;
    let mut second = document.lods[0].submeshes[0].clone();
    second.name = "Part B".to_owned();
    for position in &mut second.positions {
        position[0] += 3.0;
    }
    document.lods[0].submeshes.push(second);
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "view-ticks", 1, 0);
    // Part 7 does not exist in this mesh and must be ignored.
    bridge.set_state_for_test(json!({"viewport": {"hidden_parts": [1, 7]}}));
    let messages = bridge.capture_messages_for_test();
    let mut application = LabApplication::new_cdmw(bridge, document, None)?;
    assert_eq!(application.cdmw_hidden_parts, HashSet::from([1]));
    assert_eq!(
        application.cdmw_visible_submeshes(),
        Some(HashSet::from([0]))
    );

    application.submit_cdmw_finish();
    // Messages reach the receiver through a forwarding thread.
    let finish = std::iter::from_fn(|| {
        messages
            .recv_timeout(std::time::Duration::from_secs(5))
            .ok()
    })
    .find(|message| message["event"] == "finish_request")
    .ok_or_else(|| format!("no finish request was sent: {}", application.status))?;
    assert_eq!(finish["viewport_hidden_parts"], json!([1]));
    Ok(())
}
