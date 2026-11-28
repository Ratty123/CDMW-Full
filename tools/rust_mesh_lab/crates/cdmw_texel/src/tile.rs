//! Sparse 64x64 copy-on-write 16-bit tile storage and UV dilation.

use crate::TexelError;
use cdmw_evidence::sha256_bytes;
use serde::{Deserialize, Serialize};
use std::sync::Arc;

pub const TILE_SIZE: u32 = 64;
pub const TILE_PIXELS: usize = (TILE_SIZE as usize) * (TILE_SIZE as usize);
pub const MAX_TEXEL_DIMENSION: u32 = 16_384;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub struct DirtyTileRect {
    pub tx: u32,
    pub ty: u32,
    pub x: u32,
    pub y: u32,
    pub width: u32,
    pub height: u32,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DirtyTileRgba8 {
    pub rect: DirtyTileRect,
    pub pixels: Vec<u8>,
}

#[inline]
#[must_use]
pub fn u8_to_u16(value: u8) -> u16 {
    u16::from(value) * 257
}

#[inline]
#[must_use]
pub fn u16_to_u8(value: u16) -> u8 {
    (((u32::from(value) * 255) + 32_768) >> 16) as u8
}

#[inline]
#[must_use]
pub fn f32_to_u16(value: f32) -> u16 {
    (value.clamp(0.0, 1.0) * 65_535.0).round() as u16
}

#[inline]
#[must_use]
pub fn u16_to_f32(value: u16) -> f32 {
    f32::from(value) / 65_535.0
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TileImage<const N: usize> {
    width: u32,
    height: u32,
    tiles_x: u32,
    tiles_y: u32,
    default_pixel: [u16; N],
    tiles: Vec<Option<Arc<Vec<[u16; N]>>>>,
}

pub type Rgba16TileImage = TileImage<4>;
pub type Mask16TileImage = TileImage<1>;

impl<const N: usize> TileImage<N> {
    pub fn new_filled(
        width: u32,
        height: u32,
        default_pixel: [u16; N],
    ) -> Result<Self, TexelError> {
        if width == 0 || height == 0 || width > MAX_TEXEL_DIMENSION || height > MAX_TEXEL_DIMENSION
        {
            return Err(TexelError::InvalidDimensions { width, height });
        }
        let tiles_x = width.div_ceil(TILE_SIZE);
        let tiles_y = height.div_ceil(TILE_SIZE);
        let tile_count = usize::try_from(tiles_x)
            .ok()
            .and_then(|x| usize::try_from(tiles_y).ok().and_then(|y| x.checked_mul(y)))
            .ok_or(TexelError::InvalidDimensions { width, height })?;
        Ok(Self {
            width,
            height,
            tiles_x,
            tiles_y,
            default_pixel,
            tiles: vec![None; tile_count],
        })
    }

    pub fn new_empty(width: u32, height: u32) -> Result<Self, TexelError> {
        Self::new_filled(width, height, [0; N])
    }

    #[must_use]
    pub fn width(&self) -> u32 {
        self.width
    }

    #[must_use]
    pub fn height(&self) -> u32 {
        self.height
    }

    #[must_use]
    pub fn tiles_x(&self) -> u32 {
        self.tiles_x
    }

    #[must_use]
    pub fn tiles_y(&self) -> u32 {
        self.tiles_y
    }

    #[must_use]
    pub fn default_pixel(&self) -> [u16; N] {
        self.default_pixel
    }

    #[must_use]
    pub fn tile_rect(&self, tx: u32, ty: u32) -> DirtyTileRect {
        let x = tx.saturating_mul(TILE_SIZE).min(self.width);
        let y = ty.saturating_mul(TILE_SIZE).min(self.height);
        let width = (self.width - x).min(TILE_SIZE);
        let height = (self.height - y).min(TILE_SIZE);
        DirtyTileRect {
            tx,
            ty,
            x,
            y,
            width,
            height,
        }
    }

    #[must_use]
    pub fn all_tile_coords(&self) -> Vec<(u32, u32)> {
        let mut coords = Vec::with_capacity((self.tiles_x * self.tiles_y) as usize);
        for ty in 0..self.tiles_y {
            for tx in 0..self.tiles_x {
                coords.push((tx, ty));
            }
        }
        coords
    }

    #[must_use]
    pub fn allocated_tile_count(&self) -> usize {
        self.tiles.iter().filter(|slot| slot.is_some()).count()
    }

    #[must_use]
    pub fn shared_tile_count_with(&self, other: &Self) -> usize {
        if self.width != other.width || self.height != other.height {
            return 0;
        }
        self.tiles
            .iter()
            .zip(other.tiles.iter())
            .filter(|(a, b)| match (a, b) {
                (Some(arc_a), Some(arc_b)) => Arc::ptr_eq(arc_a, arc_b),
                _ => false,
            })
            .count()
    }

    #[must_use]
    pub fn tile_arc(&self, tx: u32, ty: u32) -> Option<&Arc<Vec<[u16; N]>>> {
        let idx = self.tile_index(tx, ty)?;
        self.tiles.get(idx).and_then(|slot| slot.as_ref())
    }

    pub fn set_tile_arc(&mut self, tx: u32, ty: u32, tile: Option<Arc<Vec<[u16; N]>>>) {
        if let Some(idx) = self.tile_index(tx, ty) {
            self.tiles[idx] = tile;
        }
    }

    #[must_use]
    pub fn get_pixel(&self, x: u32, y: u32) -> [u16; N] {
        if x >= self.width || y >= self.height {
            return self.default_pixel;
        }
        let tx = x / TILE_SIZE;
        let ty = y / TILE_SIZE;
        let lx = (x % TILE_SIZE) as usize;
        let ly = (y % TILE_SIZE) as usize;
        let idx = (ty * self.tiles_x + tx) as usize;
        match &self.tiles[idx] {
            Some(tile) => tile[ly * (TILE_SIZE as usize) + lx],
            None => self.default_pixel,
        }
    }

    pub fn set_pixel(&mut self, x: u32, y: u32, pixel: [u16; N]) {
        if x >= self.width || y >= self.height {
            return;
        }
        let tx = x / TILE_SIZE;
        let ty = y / TILE_SIZE;
        let lx = (x % TILE_SIZE) as usize;
        let ly = (y % TILE_SIZE) as usize;
        let idx = (ty * self.tiles_x + tx) as usize;
        if self.tiles[idx].is_none() && pixel == self.default_pixel {
            return;
        }
        let default_pixel = self.default_pixel;
        let arc = self.tiles[idx].get_or_insert_with(|| Arc::new(vec![default_pixel; TILE_PIXELS]));
        let slice = Arc::make_mut(arc);
        slice[ly * (TILE_SIZE as usize) + lx] = pixel;
    }

    /// Compare two same-sized images using `Arc::ptr_eq` fast paths to return dirty tile rects.
    #[must_use]
    pub fn diff_dirty_tiles(&self, other: &Self) -> Vec<DirtyTileRect> {
        if self.width != other.width || self.height != other.height {
            return self
                .all_tile_coords()
                .into_iter()
                .map(|(tx, ty)| self.tile_rect(tx, ty))
                .collect();
        }
        let mut dirty = Vec::new();
        for ty in 0..self.tiles_y {
            for tx in 0..self.tiles_x {
                let idx = (ty * self.tiles_x + tx) as usize;
                let differs = match (&self.tiles[idx], &other.tiles[idx]) {
                    (None, None) => self.default_pixel != other.default_pixel,
                    (Some(a), Some(b)) if Arc::ptr_eq(a, b) => false,
                    _ => self.tile_pixels_differ(other, tx, ty, idx),
                };
                if differs {
                    dirty.push(self.tile_rect(tx, ty));
                }
            }
        }
        dirty
    }

    fn tile_pixels_differ(&self, other: &Self, tx: u32, ty: u32, idx: usize) -> bool {
        let rect = self.tile_rect(tx, ty);
        let a_slice = self.tiles[idx].as_deref();
        let b_slice = other.tiles[idx].as_deref();
        for row in 0..rect.height as usize {
            let base = row * (TILE_SIZE as usize);
            for col in 0..rect.width as usize {
                let pa = a_slice.map_or(self.default_pixel, |t| t[base + col]);
                let pb = b_slice.map_or(other.default_pixel, |t| t[base + col]);
                if pa != pb {
                    return true;
                }
            }
        }
        false
    }

    fn tile_index(&self, tx: u32, ty: u32) -> Option<usize> {
        if tx < self.tiles_x && ty < self.tiles_y {
            Some((ty * self.tiles_x + tx) as usize)
        } else {
            None
        }
    }
}

impl Rgba16TileImage {
    pub fn from_rgba8(width: u32, height: u32, rgba8: &[u8]) -> Result<Self, TexelError> {
        let mut image = Self::new_empty(width, height)?;
        let expected = (width as usize)
            .checked_mul(height as usize)
            .and_then(|px| px.checked_mul(4))
            .ok_or(TexelError::InvalidDimensions { width, height })?;
        if rgba8.len() != expected {
            return Err(TexelError::BufferLengthMismatch {
                expected,
                actual: rgba8.len(),
            });
        }
        for ty in 0..image.tiles_y {
            for tx in 0..image.tiles_x {
                let rect = image.tile_rect(tx, ty);
                let mut tile = vec![[0_u16; 4]; TILE_PIXELS];
                let mut non_zero = false;
                for row in 0..rect.height {
                    let sy = (rect.y + row) as usize;
                    for col in 0..rect.width {
                        let sx = (rect.x + col) as usize;
                        let off = (sy * width as usize + sx) * 4;
                        let px = [
                            u8_to_u16(rgba8[off]),
                            u8_to_u16(rgba8[off + 1]),
                            u8_to_u16(rgba8[off + 2]),
                            u8_to_u16(rgba8[off + 3]),
                        ];
                        if px != [0, 0, 0, 0] {
                            non_zero = true;
                        }
                        tile[(row as usize) * (TILE_SIZE as usize) + (col as usize)] = px;
                    }
                }
                if non_zero {
                    image.set_tile_arc(tx, ty, Some(Arc::new(tile)));
                }
            }
        }
        Ok(image)
    }

    #[must_use]
    pub fn extract_tile_rgba8(&self, tx: u32, ty: u32) -> DirtyTileRgba8 {
        let rect = self.tile_rect(tx, ty);
        let mut pixels = Vec::with_capacity((rect.width * rect.height * 4) as usize);
        let tile = self.tile_arc(tx, ty).map(|arc| arc.as_slice());
        for row in 0..rect.height as usize {
            let base = row * (TILE_SIZE as usize);
            for col in 0..rect.width as usize {
                let px = tile.map_or(self.default_pixel, |t| t[base + col]);
                pixels.push(u16_to_u8(px[0]));
                pixels.push(u16_to_u8(px[1]));
                pixels.push(u16_to_u8(px[2]));
                pixels.push(u16_to_u8(px[3]));
            }
        }
        DirtyTileRgba8 { rect, pixels }
    }

    #[must_use]
    pub fn to_rgba8(&self) -> Vec<u8> {
        let mut out = vec![0_u8; (self.width * self.height * 4) as usize];
        for y in 0..self.height {
            for x in 0..self.width {
                let px = self.get_pixel(x, y);
                let off = ((y * self.width + x) * 4) as usize;
                out[off] = u16_to_u8(px[0]);
                out[off + 1] = u16_to_u8(px[1]);
                out[off + 2] = u16_to_u8(px[2]);
                out[off + 3] = u16_to_u8(px[3]);
            }
        }
        out
    }

    #[must_use]
    pub fn sha256(&self) -> String {
        let mut bytes = Vec::with_capacity(8 + (self.width * self.height * 8) as usize);
        bytes.extend_from_slice(&self.width.to_le_bytes());
        bytes.extend_from_slice(&self.height.to_le_bytes());
        for y in 0..self.height {
            for x in 0..self.width {
                let px = self.get_pixel(x, y);
                for ch in px {
                    bytes.extend_from_slice(&ch.to_le_bytes());
                }
            }
        }
        sha256_bytes(&bytes)
    }
}

impl Mask16TileImage {
    #[must_use]
    pub fn to_u8_scalar(&self) -> Vec<u8> {
        let mut out = Vec::with_capacity((self.width * self.height) as usize);
        for y in 0..self.height {
            for x in 0..self.width {
                out.push(u16_to_u8(self.get_pixel(x, y)[0]));
            }
        }
        out
    }
}

/// Bleed covered UV-island pixels outward into gutter pixels up to `radius` steps.
/// Covered texels remain strictly identical.
pub fn dilate_rgba16(
    image: &Rgba16TileImage,
    coverage_mask: &[bool],
    radius: u32,
    preserve_alpha: bool,
) -> Result<Rgba16TileImage, TexelError> {
    dilate_rgba16_impl(image, coverage_mask, radius, preserve_alpha, false)
}

/// Bleed covered UV-island normal texels outward into gutter pixels, renormalizing
/// each dilated tangent-space vector to unit length in the `+Z` hemisphere.
pub fn dilate_normal_rgba16(
    image: &Rgba16TileImage,
    coverage_mask: &[bool],
    radius: u32,
) -> Result<Rgba16TileImage, TexelError> {
    dilate_rgba16_impl(image, coverage_mask, radius, false, true)
}

fn dilate_rgba16_impl(
    image: &Rgba16TileImage,
    coverage_mask: &[bool],
    radius: u32,
    preserve_alpha: bool,
    renormalize_normals: bool,
) -> Result<Rgba16TileImage, TexelError> {
    let w = image.width();
    let h = image.height();
    let expected = (w as usize) * (h as usize);
    if coverage_mask.len() != expected {
        return Err(TexelError::BufferLengthMismatch {
            expected,
            actual: coverage_mask.len(),
        });
    }
    if radius == 0 || !coverage_mask.iter().any(|&c| c) {
        return Ok(image.clone());
    }

    let mut known = coverage_mask.to_vec();
    let mut work = vec![[0_u16; 4]; expected];
    let mut orig_alpha = if preserve_alpha {
        Vec::with_capacity(expected)
    } else {
        Vec::new()
    };
    for y in 0..h {
        for x in 0..w {
            let px = image.get_pixel(x, y);
            let idx = (y * w + x) as usize;
            work[idx] = px;
            if preserve_alpha {
                orig_alpha.push(px[3]);
            }
        }
    }

    const OFFSETS: [(i32, i32); 8] = [
        (-1, -1),
        (0, -1),
        (1, -1),
        (-1, 0),
        (1, 0),
        (-1, 1),
        (0, 1),
        (1, 1),
    ];

    for _ in 0..radius {
        let mut next_known = known.clone();
        let mut next_work = work.clone();
        let mut changed = false;
        for y in 0..h as i32 {
            for x in 0..w as i32 {
                let idx = (y as u32 * w + x as u32) as usize;
                if known[idx] {
                    continue;
                }
                let mut sum = [0_u32; 4];
                let mut count = 0_u32;
                for (dx, dy) in OFFSETS {
                    let nx = x + dx;
                    let ny = y + dy;
                    if nx >= 0 && ny >= 0 && nx < w as i32 && ny < h as i32 {
                        let nidx = (ny as u32 * w + nx as u32) as usize;
                        if known[nidx] {
                            let npx = work[nidx];
                            for c in 0..4 {
                                sum[c] += u32::from(npx[c]);
                            }
                            count += 1;
                        }
                    }
                }
                if let Some(nz) = std::num::NonZeroU32::new(count) {
                    let mut r = (sum[0] / nz.get()) as u16;
                    let mut g = (sum[1] / nz.get()) as u16;
                    let mut b = (sum[2] / nz.get()) as u16;
                    if renormalize_normals {
                        let nx = u16_to_f32(r) * 2.0 - 1.0;
                        let ny = u16_to_f32(g) * 2.0 - 1.0;
                        let nz_comp = (u16_to_f32(b) * 2.0 - 1.0).max(0.0);
                        let len = (nx * nx + ny * ny + nz_comp * nz_comp).sqrt();
                        if len > 1e-6 {
                            r = f32_to_u16((nx / len) * 0.5 + 0.5);
                            g = f32_to_u16((ny / len) * 0.5 + 0.5);
                            b = f32_to_u16((nz_comp / len) * 0.5 + 0.5);
                        } else {
                            r = f32_to_u16(0.5);
                            g = f32_to_u16(0.5);
                            b = u16::MAX;
                        }
                    }
                    next_work[idx] = [
                        r,
                        g,
                        b,
                        if preserve_alpha {
                            orig_alpha[idx]
                        } else {
                            (sum[3] / nz.get()) as u16
                        },
                    ];
                    next_known[idx] = true;
                    changed = true;
                }
            }
        }
        known = next_known;
        work = next_work;
        if !changed {
            break;
        }
    }

    let mut out = Rgba16TileImage::new_filled(w, h, image.default_pixel())?;
    for y in 0..h {
        for x in 0..w {
            let idx = (y * w + x) as usize;
            let px = if coverage_mask[idx] {
                image.get_pixel(x, y)
            } else {
                work[idx]
            };
            out.set_pixel(x, y, px);
        }
    }
    Ok(out)
}
