#![forbid(unsafe_code)]

pub mod height_normal;
pub mod noise;
pub mod persist;
pub mod stack;
pub mod tile;

pub use height_normal::HeightToNormal;
pub use noise::{fbm_3d, value_noise_3d};
pub use persist::{
    EncodedLayerStack, LAYER_STACK_SCHEMA, LayerContent, LayerRecord, LayerStackManifest,
    MaskRecord, PersistError, SparseImageRecord, TILE_FILE_EXTENSION, TileNameMemo, TileRecord,
    decode_baked_maps_cache, decode_layer_stack, encode_baked_maps_cache, encode_layer_stack,
};
pub use stack::{
    BakedMeshMaps, BlendMode, ChannelId, Layer, LayerKind, MaskGenerator, NoiseParams,
    ProjectionMode, TexelHistory, TextureSetStack, pack_crimson_desert_material_rgba8,
};
pub use tile::{
    DirtyTileRect, DirtyTileRgba8, MAX_TEXEL_DIMENSION, Mask16TileImage, Rgba16TileImage,
    TILE_PIXELS, TILE_SIZE, TileImage, dilate_rgba16, f32_to_u16, u8_to_u16, u16_to_f32, u16_to_u8,
};

use thiserror::Error;

#[derive(Debug, Error)]
pub enum TexelError {
    #[error("invalid texel dimensions: {width}x{height}")]
    InvalidDimensions { width: u32, height: u32 },
    #[error("buffer length mismatch: expected {expected}, got {actual}")]
    BufferLengthMismatch { expected: usize, actual: usize },
    #[error("missing channel {0:?}")]
    MissingChannel(ChannelId),
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    #[test]
    fn u8_u16_roundtrip_is_lossless_for_all_256_values() {
        for v in 0..=255_u8 {
            assert_eq!(u16_to_u8(u8_to_u16(v)), v);
        }
    }

    #[test]
    fn cow_tile_sharing_and_single_tile_dirty_diff() -> Result<(), TexelError> {
        let mut rgba = vec![0_u8; 256 * 256 * 4];
        for px in rgba.chunks_exact_mut(4) {
            px.copy_from_slice(&[30, 60, 90, 255]);
        }
        let img_a = Rgba16TileImage::from_rgba8(256, 256, &rgba)?;
        assert_eq!(img_a.allocated_tile_count(), 16);

        let mut img_b = img_a.clone();
        assert_eq!(img_a.shared_tile_count_with(&img_b), 16);

        // Mutate one pixel inside tile (1, 2) -> x=70, y=140.
        img_b.set_pixel(70, 140, [65_535, 0, 0, 65_535]);
        assert_eq!(img_a.shared_tile_count_with(&img_b), 15);
        let dirty = img_a.diff_dirty_tiles(&img_b);
        assert_eq!(dirty.len(), 1);
        assert_eq!((dirty[0].tx, dirty[0].ty), (1, 2));
        assert_eq!(
            (dirty[0].x, dirty[0].y, dirty[0].width, dirty[0].height),
            (64, 128, 64, 64)
        );
        Ok(())
    }

    #[test]
    fn multicore_compositor_matches_single_thread_deterministically() -> Result<(), TexelError> {
        let mut base_rgba = vec![0_u8; 192 * 192 * 4];
        for (idx, px) in base_rgba.chunks_exact_mut(4).enumerate() {
            px.copy_from_slice(&[((idx * 7) % 255) as u8, 80, 140, 255]);
        }
        let mut stack =
            TextureSetStack::from_crimson_desert_maps(192, 192, Some(&base_rgba), None, None)?;
        stack.layers.push(Layer {
            id: "noise_fill".to_owned(),
            name: "Noise Fill".to_owned(),
            visible: true,
            opacity: 0.65,
            kind: LayerKind::Fill {
                values: BTreeMap::from([
                    (ChannelId::BaseColor, [0.8, 0.3, 0.2, 1.0]),
                    (ChannelId::Roughness, [0.25, 0.25, 0.25, 1.0]),
                ]),
                projection: ProjectionMode::Uv,
                noise: Some(NoiseParams {
                    scale: 0.05,
                    octaves: 3,
                    amplitude: 0.4,
                    seed: 42,
                }),
            },
            channel_blends: BTreeMap::from([(ChannelId::BaseColor, BlendMode::Overlay)]),
            mask: None,
            mask_enabled: true,
        });

        let channels = [ChannelId::BaseColor, ChannelId::Roughness];
        let single = stack.compose_tiles_with_threads(&channels, None, None, 1)?;
        let multi = stack.compose_tiles_with_threads(&channels, None, None, 4)?;
        assert_eq!(
            single[&ChannelId::BaseColor].sha256(),
            multi[&ChannelId::BaseColor].sha256()
        );
        assert_eq!(
            single[&ChannelId::Roughness].sha256(),
            multi[&ChannelId::Roughness].sha256()
        );
        Ok(())
    }

    #[test]
    fn hidden_rgb_and_crimson_desert_material_ra_channels_stay_byte_exact() -> Result<(), TexelError>
    {
        let mut albedo = vec![0_u8; 64 * 64 * 4];
        albedo[0..4].copy_from_slice(&[111, 222, 77, 0]);
        albedo[4..8].copy_from_slice(&[50, 100, 150, 255]);

        let mut material = vec![0_u8; 64 * 64 * 4];
        for (i, px) in material.chunks_exact_mut(4).enumerate() {
            px.copy_from_slice(&[((i * 11) % 251) as u8, 200, 10, ((i * 19) % 253) as u8]);
        }

        let mut stack = TextureSetStack::from_crimson_desert_maps(
            64,
            64,
            Some(&albedo),
            None,
            Some(&material),
        )?;
        stack.layers.push(Layer {
            id: "rough_edit".to_owned(),
            name: "Rough Edit".to_owned(),
            visible: true,
            opacity: 1.0,
            kind: LayerKind::Fill {
                values: BTreeMap::from([(ChannelId::Roughness, [0.2, 0.2, 0.2, 1.0])]),
                projection: ProjectionMode::Uv,
                noise: None,
            },
            channel_blends: BTreeMap::new(),
            mask: None,
            mask_enabled: true,
        });

        let comp = stack.compose_all(None)?;
        let out_albedo = comp[&ChannelId::BaseColor].to_rgba8();
        assert_eq!(&out_albedo[0..4], &[111, 222, 77, 0]);
        assert_eq!(&out_albedo[4..8], &[50, 100, 150, 255]);

        let packed_mat = pack_crimson_desert_material_rgba8(
            64,
            64,
            &comp[&ChannelId::Roughness],
            &comp[&ChannelId::Metalness],
            stack.source_material_rgba8.as_deref(),
        )?;
        for (src, dst) in material.chunks_exact(4).zip(packed_mat.chunks_exact(4)) {
            assert_eq!(dst[0], src[0]);
            assert_eq!(dst[1], 51);
            assert_eq!(dst[2], 10);
            assert_eq!(dst[3], src[3]);
        }
        Ok(())
    }

    #[test]
    fn reoriented_normal_blend_and_dilation_work_correctly() -> Result<(), TexelError> {
        let nx = u8_to_u16(((0.6_f32 * 0.5 + 0.5) * 255.0).round() as u8);
        let ny = u8_to_u16(128);
        let nz = u8_to_u16(((0.8_f32 * 0.5 + 0.5) * 255.0).round() as u8);
        let mut base_norm = Rgba16TileImage::new_filled(16, 16, [nx, ny, nz, 65_535])?;
        let mut detail_norm = Rgba16TileImage::new_filled(16, 16, [nx, ny, nz, 65_535])?;
        base_norm.set_pixel(0, 0, [nx, ny, nz, 65_535]);
        detail_norm.set_pixel(0, 0, [nx, ny, nz, 65_535]);

        let mut stack = TextureSetStack::new(16, 16)?;
        stack.base_channels.insert(ChannelId::Normal, base_norm);
        stack.layers.push(Layer {
            id: "detail_n".to_owned(),
            name: "Detail Normal".to_owned(),
            visible: true,
            opacity: 1.0,
            kind: LayerKind::Paint {
                channels: BTreeMap::from([(ChannelId::Normal, detail_norm)]),
            },
            channel_blends: BTreeMap::from([(ChannelId::Normal, BlendMode::ReorientedNormal)]),
            mask: None,
            mask_enabled: true,
        });
        let comp = stack.compose_all(None)?;
        let px = comp[&ChannelId::Normal].get_pixel(2, 2);
        let vx = u16_to_f32(px[0]) * 2.0 - 1.0;
        let vz = u16_to_f32(px[2]) * 2.0 - 1.0;
        assert!((vx - 0.96).abs() < 0.03);
        assert!((vz - 0.28).abs() < 0.03);

        let mut img = Rgba16TileImage::new_empty(16, 16)?;
        let mut mask = vec![false; 16 * 16];
        for y in 4..12 {
            for x in 4..12 {
                mask[y * 16 + x] = true;
                img.set_pixel(x as u32, y as u32, [50_000, 20_000, 10_000, 65_535]);
            }
        }
        let dilated = dilate_rgba16(&img, &mask, 2, false)?;
        assert_eq!(dilated.get_pixel(2, 4), [50_000, 20_000, 10_000, 65_535]);
        assert_eq!(dilated.get_pixel(1, 4), [0, 0, 0, 0]);

        // M12: dilating opposing sharp normals renormalizes each gutter vector to unit length.
        let mut nimg = Rgba16TileImage::new_empty(4, 4)?;
        let mut nmask = vec![false; 16];
        // (+0.707, 0, +0.707) and (-0.707, 0, +0.707) average to neutral +Z.
        nimg.set_pixel(0, 0, [55_924, 32_768, 55_924, 65_535]);
        nimg.set_pixel(2, 0, [9_611, 32_768, 55_924, 65_535]);
        nmask[0] = true;
        nmask[2] = true;
        let ndilated = tile::dilate_normal_rgba16(&nimg, &nmask, 1)?;
        let gap = ndilated.get_pixel(1, 0);
        let nx = u16_to_f32(gap[0]) * 2.0 - 1.0;
        let ny = u16_to_f32(gap[1]) * 2.0 - 1.0;
        let nz = u16_to_f32(gap[2]) * 2.0 - 1.0;
        let len = (nx * nx + ny * ny + nz * nz).sqrt();
        assert!(
            (len - 1.0).abs() < 1e-3,
            "renormalized gutter normal length={len}"
        );
        assert!(
            nz > 0.9,
            "neutral +Z when opposing X normals meet, got {nz}"
        );
        Ok(())
    }
}
