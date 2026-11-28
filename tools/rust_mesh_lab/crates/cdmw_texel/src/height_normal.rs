//! Height (bump) to tangent-space normal synthesis.
//!
//! A 3x3 Sobel filter turns the composited Height channel into a detail normal in the
//! **DirectX convention** (green points down the image, `+Y` = `-v`): a height that
//! rises towards the right tilts the normal left (red below 0.5), and one that rises
//! towards the bottom of the image tilts it up (green below 0.5). The detail is laid
//! over the composited Normal channel with reoriented normal mapping. Where the height
//! is flat the base normal is kept bit-exact, so baked or shipped normals are never
//! re-encoded outside painted bumps.

use crate::tile::{DirtyTileRect, Rgba16TileImage, TILE_SIZE, f32_to_u16, u16_to_f32};
use glam::Vec3;
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;

/// How painted height becomes normal detail.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct HeightToNormal {
    /// Bump depth: the slope of one full height step (0 to 1) across one texel is
    /// multiplied by this before it tilts the normal.
    pub strength: f32,
    /// Store green the other way up, for a material whose shader reads normal Y
    /// inverted; the bump then still looks raised. False is the DirectX convention.
    pub invert_green: bool,
}

impl Default for HeightToNormal {
    fn default() -> Self {
        Self {
            strength: 8.0,
            invert_green: false,
        }
    }
}

/// Sobel gradient of the height image at (x, y), in height units per texel, with the
/// image's own axes (x right, y down). Samples beyond the edge clamp to it.
#[must_use]
pub fn sobel_height_gradient(height: &Rgba16TileImage, x: u32, y: u32) -> (f32, f32) {
    let w = height.width();
    let h = height.height();
    let sample = |dx: i32, dy: i32| -> f32 {
        let sx = (x as i32 + dx).clamp(0, w as i32 - 1) as u32;
        let sy = (y as i32 + dy).clamp(0, h as i32 - 1) as u32;
        u16_to_f32(height.get_pixel(sx, sy)[0])
    };
    let tl = sample(-1, -1);
    let t = sample(0, -1);
    let tr = sample(1, -1);
    let l = sample(-1, 0);
    let r = sample(1, 0);
    let bl = sample(-1, 1);
    let b = sample(0, 1);
    let br = sample(1, 1);
    let gx = ((tr + 2.0 * r + br) - (tl + 2.0 * l + bl)) / 8.0;
    let gy = ((bl + 2.0 * b + br) - (tl + 2.0 * t + tr)) / 8.0;
    (gx, gy)
}

/// The DirectX-convention detail normal for a height gradient, as a unit vector.
#[must_use]
pub fn detail_normal_directx(gx: f32, gy: f32, strength: f32) -> Vec3 {
    Vec3::new(-gx * strength, -gy * strength, 1.0).normalize_or(Vec3::Z)
}

fn encode01(n: Vec3) -> [f32; 3] {
    [
        (n.x * 0.5 + 0.5).clamp(0.0, 1.0),
        (n.y * 0.5 + 0.5).clamp(0.0, 1.0),
        (n.z * 0.5 + 0.5).clamp(0.0, 1.0),
    ]
}

/// Reoriented normal mapping of `detail` over `base`, both as unit vectors.
#[must_use]
pub fn reorient_detail_over_base(base: Vec3, detail: Vec3) -> Vec3 {
    let t = base + Vec3::Z;
    let u = Vec3::new(-detail.x, -detail.y, detail.z);
    let r = t * t.dot(u) - u * t.z;
    if t.z > 1e-6 && r.length_squared() > 1e-12 {
        r.normalize()
    } else {
        detail
    }
}

/// Reconstruct tangent-space unit normal from `[0, 1]` RGBA channels, recovering
/// missing `Z` when a two-channel BC5/RG8 source leaves blue at `0.0`.
#[must_use]
pub fn unpack_tangent_normal_01(px: [f32; 4]) -> Vec3 {
    let nx = px[0] * 2.0 - 1.0;
    let ny = px[1] * 2.0 - 1.0;
    let nz = if px[2] < 0.5 {
        (1.0 - nx * nx - ny * ny).max(0.0).sqrt()
    } else {
        (px[2] * 2.0 - 1.0).max(0.0)
    };
    Vec3::new(nx, ny, nz).normalize_or(Vec3::Z)
}

/// One output texel: the base normal pixel kept bit-exact where the height is flat,
/// otherwise the Sobel detail reoriented over it (alpha kept).
#[must_use]
pub fn synthesize_normal_texel(
    height: &Rgba16TileImage,
    base_pixel: [u16; 4],
    x: u32,
    y: u32,
    params: HeightToNormal,
) -> [u16; 4] {
    let (gx, gy) = sobel_height_gradient(height, x, y);
    if gx == 0.0 && gy == 0.0 {
        return base_pixel;
    }
    let base = unpack_tangent_normal_01(base_pixel.map(u16_to_f32));
    let mut detail = detail_normal_directx(gx, gy, params.strength);
    if params.invert_green {
        detail.y = -detail.y;
    }
    let rgb = encode01(reorient_detail_over_base(base, detail));
    [
        f32_to_u16(rgb[0]),
        f32_to_u16(rgb[1]),
        f32_to_u16(rgb[2]),
        base_pixel[3],
    ]
}

/// Rewrite the listed tiles of `normal` with height detail. `height` must hold valid
/// texels for those tiles and a one-texel apron around them.
pub fn apply_height_to_normal_tiles(
    height: &Rgba16TileImage,
    normal: &mut Rgba16TileImage,
    tiles: &[(u32, u32)],
    params: HeightToNormal,
) {
    let w = normal.width().min(height.width());
    let h = normal.height().min(height.height());
    for &(tx, ty) in tiles {
        let x0 = tx * TILE_SIZE;
        let y0 = ty * TILE_SIZE;
        for y in y0..(y0 + TILE_SIZE).min(h) {
            for x in x0..(x0 + TILE_SIZE).min(w) {
                let base = normal.get_pixel(x, y);
                let out = synthesize_normal_texel(height, base, x, y, params);
                if out != base {
                    normal.set_pixel(x, y, out);
                }
            }
        }
    }
}

/// The tiles and their eight neighbours (inside the image): a height change in a tile
/// moves the normals one texel into each neighbour.
#[must_use]
pub fn tiles_with_neighbours(tiles: &[(u32, u32)], tiles_x: u32, tiles_y: u32) -> Vec<(u32, u32)> {
    let mut out = BTreeSet::new();
    for &(tx, ty) in tiles {
        for dy in -1_i64..=1 {
            for dx in -1_i64..=1 {
                let nx = i64::from(tx) + dx;
                let ny = i64::from(ty) + dy;
                if nx >= 0 && ny >= 0 && nx < i64::from(tiles_x) && ny < i64::from(tiles_y) {
                    out.insert((nx as u32, ny as u32));
                }
            }
        }
    }
    out.into_iter().collect()
}

/// `tiles_with_neighbours` for dirty rectangles of an image of `width` x `height`.
#[must_use]
pub fn widen_dirty_rects(rects: &[DirtyTileRect], width: u32, height: u32) -> Vec<DirtyTileRect> {
    let tiles_x = width.div_ceil(TILE_SIZE);
    let tiles_y = height.div_ceil(TILE_SIZE);
    let coords: Vec<(u32, u32)> = rects.iter().map(|r| (r.tx, r.ty)).collect();
    tiles_with_neighbours(&coords, tiles_x, tiles_y)
        .into_iter()
        .map(|(tx, ty)| {
            let x = tx * TILE_SIZE;
            let y = ty * TILE_SIZE;
            DirtyTileRect {
                tx,
                ty,
                x,
                y,
                width: width.saturating_sub(x).min(TILE_SIZE),
                height: height.saturating_sub(y).min(TILE_SIZE),
            }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::stack::{ChannelId, Layer, LayerKind, TextureSetStack};
    use crate::tile::f32_to_u16;
    use std::collections::BTreeMap;

    const W: u32 = 128;
    const H: u32 = 64;

    fn height_layer(height: Rgba16TileImage) -> Layer {
        Layer {
            id: "bump".to_owned(),
            name: "Bump".to_owned(),
            visible: true,
            opacity: 1.0,
            kind: LayerKind::Paint {
                channels: BTreeMap::from([(ChannelId::Height, height)]),
            },
            channel_blends: BTreeMap::new(),
            mask: None,
            mask_enabled: false,
        }
    }

    fn height_image(f: impl Fn(u32, u32) -> f32) -> Rgba16TileImage {
        let mut img = Rgba16TileImage::new_filled(W, H, [0, 0, 0, 65_535]).expect("image");
        for y in 0..H {
            for x in 0..W {
                let v = f32_to_u16(f(x, y));
                img.set_pixel(x, y, [v, v, v, 65_535]);
            }
        }
        img
    }

    /// A shipped normal map that is not quite unit length, to prove it is not re-encoded.
    fn base_normal() -> Rgba16TileImage {
        let mut rgba = vec![0_u8; (W * H * 4) as usize];
        for (i, px) in rgba.chunks_exact_mut(4).enumerate() {
            px.copy_from_slice(&[120 + (i % 7) as u8, 131, 250, 255]);
        }
        Rgba16TileImage::from_rgba8(W, H, &rgba).expect("normal")
    }

    fn stack(height: Rgba16TileImage, with_base: bool) -> TextureSetStack {
        let mut stack = TextureSetStack::new(W, H).expect("stack");
        if with_base {
            stack.base_channels.insert(ChannelId::Normal, base_normal());
        }
        stack.layers.push(height_layer(height));
        stack.height_to_normal = Some(HeightToNormal::default());
        stack
    }

    fn normal_of(stack: &TextureSetStack) -> Rgba16TileImage {
        stack.compose_all(None).expect("compose")[&ChannelId::Normal].clone()
    }

    fn decode(px: [u16; 4]) -> Vec3 {
        Vec3::new(
            u16_to_f32(px[0]) * 2.0 - 1.0,
            u16_to_f32(px[1]) * 2.0 - 1.0,
            u16_to_f32(px[2]) * 2.0 - 1.0,
        )
    }

    #[test]
    fn flat_height_keeps_the_base_normal_bit_exact() {
        let stack = stack(height_image(|_, _| 0.5), true);
        let composed = normal_of(&stack);
        let base = base_normal();
        for y in 0..H {
            for x in 0..W {
                assert_eq!(composed.get_pixel(x, y), base.get_pixel(x, y), "({x}, {y})");
            }
        }
        // Off, height never reaches the normal channel either.
        let mut off = stack.clone();
        off.height_to_normal = None;
        assert_eq!(normal_of(&off).get_pixel(5, 5), base.get_pixel(5, 5));
    }

    #[test]
    fn analytic_ramps_pin_the_directx_signs_and_slope() {
        let strength = HeightToNormal::default().strength;
        // Height rising to the right: the normal tilts left (red below 0.5).
        let right = normal_of(&stack(
            height_image(|x, _| x as f32 / (W - 1) as f32),
            false,
        ));
        let n = decode(right.get_pixel(40, 30));
        let expected = detail_normal_directx(1.0 / (W - 1) as f32, 0.0, strength);
        assert!(n.x < -0.01, "{n:?}");
        assert!((n - expected).length() < 2e-3, "{n:?} vs {expected:?}");
        assert!(n.y.abs() < 1e-3, "{n:?}");
        // Height rising towards the bottom of the image: DirectX green goes below 0.5.
        let down = normal_of(&stack(
            height_image(|_, y| y as f32 / (H - 1) as f32),
            false,
        ));
        let n = decode(down.get_pixel(40, 30));
        assert!(n.y < -0.01, "DirectX Y-down: {n:?}");
        assert!(n.x.abs() < 1e-3, "{n:?}");
        assert!(u16_to_f32(down.get_pixel(40, 30)[1]) < 0.5);
    }

    #[test]
    fn inverted_green_flips_only_the_green_tilt() {
        let mut flipped = stack(height_image(|x, y| (x + y) as f32 / (W + H) as f32), false);
        let plain = decode(normal_of(&flipped).get_pixel(40, 30));
        flipped.height_to_normal = Some(HeightToNormal {
            invert_green: true,
            ..HeightToNormal::default()
        });
        let inverted = decode(normal_of(&flipped).get_pixel(40, 30));
        assert!(
            plain.y < -0.01 && inverted.y > 0.01,
            "{plain:?} {inverted:?}"
        );
        assert!((plain.x - inverted.x).abs() < 1e-3 && (plain.z - inverted.z).abs() < 1e-3);
    }

    #[test]
    fn ramp_across_a_tile_edge_gives_continuous_normals() {
        let composed = normal_of(&stack(
            height_image(|x, _| x as f32 / (W - 1) as f32),
            false,
        ));
        // TILE_SIZE is 64: texels 63 and 64 sit in different tiles.
        let a = decode(composed.get_pixel(TILE_SIZE - 1, 20));
        let b = decode(composed.get_pixel(TILE_SIZE, 20));
        assert!((a - b).length() < 1e-3, "{a:?} vs {b:?}");
    }

    #[test]
    fn a_dirty_tile_recomposes_the_normals_it_moves_in_its_neighbour() {
        let flat = stack(height_image(|_, _| 0.5), true);
        let mut cache = flat.compose_all(None).expect("compose");
        // A bump on the last column of tile (0, 0) tilts texel 64 in tile (1, 0) too.
        let mut bumped = flat.clone();
        if let LayerKind::Paint { channels } = &mut bumped.layers[0].kind {
            let v = f32_to_u16(1.0);
            channels
                .get_mut(&ChannelId::Height)
                .expect("height")
                .set_pixel(TILE_SIZE - 1, 10, [v, v, v, 65_535]);
        }
        let dirty = [DirtyTileRect {
            tx: 0,
            ty: 0,
            x: 0,
            y: 0,
            width: TILE_SIZE,
            height: TILE_SIZE,
        }];
        assert_eq!(bumped.widen_dirty_tiles(&dirty).len(), 2);
        let channels = bumped.active_channels();
        bumped
            .compose_dirty_into(&mut cache, &channels, &dirty, None)
            .expect("dirty compose");
        let full = normal_of(&bumped);
        let incremental = &cache[&ChannelId::Normal];
        assert_ne!(
            full.get_pixel(TILE_SIZE, 10),
            base_normal().get_pixel(TILE_SIZE, 10)
        );
        for y in 0..H {
            for x in 0..W {
                assert_eq!(
                    incremental.get_pixel(x, y),
                    full.get_pixel(x, y),
                    "({x}, {y})"
                );
            }
        }
    }

    #[test]
    fn neighbour_tiles_stay_inside_the_image() {
        assert_eq!(tiles_with_neighbours(&[(0, 0)], 2, 1), vec![(0, 0), (1, 0)]);
        assert_eq!(tiles_with_neighbours(&[(1, 1)], 3, 3).len(), 9);
    }

    #[test]
    fn bc5_zero_blue_base_normal_reconstructs_unit_z() {
        // Two-channel BC5-decoded flat normal `[128, 128, 0, 255]` must treat Z as +1, not -1.
        let flat = f32_to_u16(0.5);
        let bc5_zero_b = [flat, flat, 0, 65_535];
        let u = unpack_tangent_normal_01(bc5_zero_b.map(crate::tile::u16_to_f32));
        assert!(u.z > 0.99, "expected reconstructed +Z, got {u:?}");

        let tilted = [f32_to_u16(0.75), f32_to_u16(0.5), 0, 65_535];
        let img = height_image(|x, _| if x > 8 { 0.8 } else { 0.2 });
        let out = synthesize_normal_texel(&img, tilted, 8, 8, HeightToNormal::default());
        assert!(
            crate::tile::u16_to_f32(out[2]) > 0.5,
            "synthesized normal must stay in +Z hemisphere"
        );
    }
}
