//! Safe Radiance RGBE (`.hdr`) environment map decoder.

use crate::environment_ibl::{ENV_HEIGHT, ENV_WIDTH};
use glam::Vec3;
use std::path::Path;

const MAX_HDR_BYTES: usize = 64 * 1024 * 1024;
const MAX_HDR_WIDTH: u32 = 8192;
const MAX_HDR_HEIGHT: u32 = 4096;
const MAX_RADIANCE: f32 = 64.0;

#[derive(Debug, Clone)]
pub(crate) struct DecodedHdrImage {
    pub(crate) source_width: u32,
    pub(crate) source_height: u32,
    /// Resampled to `ENV_WIDTH x ENV_HEIGHT` in equirectangular layout (top-to-bottom).
    pub(crate) texels: Vec<Vec3>,
}

pub(crate) fn read_hdr_bytes_checked(path: &Path) -> Result<Vec<u8>, String> {
    let metadata = std::fs::metadata(path)
        .map_err(|err| format!("Failed to read HDRI metadata '{}': {err}", path.display()))?;
    if metadata.len() > MAX_HDR_BYTES as u64 {
        return Err(format!(
            "HDRI file '{}' exceeds the {} MiB safety limit.",
            path.display(),
            MAX_HDR_BYTES / (1024 * 1024)
        ));
    }
    std::fs::read(path)
        .map_err(|err| format!("Failed to read HDRI file '{}': {err}", path.display()))
}

#[allow(dead_code)]
pub(crate) fn load_hdr_from_path(path: &Path) -> Result<DecodedHdrImage, String> {
    let bytes = read_hdr_bytes_checked(path)?;
    decode_hdr_bytes(&bytes)
}

pub(crate) fn decode_hdr_bytes(bytes: &[u8]) -> Result<DecodedHdrImage, String> {
    if bytes.is_empty() {
        return Err("HDRI file is empty.".to_owned());
    }
    if bytes.len() > MAX_HDR_BYTES {
        return Err(format!(
            "HDRI data exceeds the {} MiB safety limit.",
            MAX_HDR_BYTES / (1024 * 1024)
        ));
    }

    let (header_end, mut pos) = parse_header_lines(bytes)?;
    let header_text = std::str::from_utf8(&bytes[..header_end])
        .map_err(|_| "HDRI header is not valid UTF-8.".to_owned())?;
    let mut lines = header_text.lines();
    let magic = lines.next().unwrap_or("").trim();
    if magic != "#?RADIANCE" && magic != "#?RGBE" {
        return Err("File is not a Radiance RGBE (.hdr) image.".to_owned());
    }

    let mut format_seen = false;
    let mut exposure = 1.0_f32;
    for raw_line in lines {
        let line = raw_line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some(rest) = line.strip_prefix("FORMAT=") {
            let fmt = rest.trim();
            if fmt != "32-bit_rle_rgbe" {
                return Err(format!(
                    "Unsupported HDRI format '{fmt}'. Expected 32-bit_rle_rgbe."
                ));
            }
            format_seen = true;
        } else if let Some(rest) = line.strip_prefix("EXPOSURE=")
            && let Ok(val) = rest.trim().parse::<f32>()
            && val.is_finite()
            && val > 1e-4
        {
            exposure *= val;
        }
    }
    if !format_seen {
        return Err("HDRI header is missing FORMAT=32-bit_rle_rgbe.".to_owned());
    }

    let res_line_end = bytes[pos..]
        .iter()
        .position(|&b| b == b'\n')
        .map(|offset| pos + offset)
        .ok_or_else(|| "HDRI file ended before the resolution line.".to_owned())?;
    let res_line = std::str::from_utf8(&bytes[pos..res_line_end])
        .map_err(|_| "HDRI resolution line is not valid UTF-8.".to_owned())?
        .trim();
    pos = res_line_end + 1;

    let (width, height, flip_y, flip_x) = parse_resolution_line(res_line)?;
    let pixel_count = (width as usize)
        .checked_mul(height as usize)
        .ok_or_else(|| "HDRI dimensions overflowed.".to_owned())?;
    let mut source = vec![Vec3::ZERO; pixel_count];
    let mut scanline = vec![0_u8; (width as usize) * 4];

    for row in 0..height {
        pos = decode_scanline(bytes, pos, width as usize, &mut scanline)?;
        let dst_y = if flip_y { height - 1 - row } else { row } as usize;
        for col in 0..width as usize {
            let dst_x = if flip_x {
                width as usize - 1 - col
            } else {
                col
            };
            let r = scanline[col];
            let g = scanline[width as usize + col];
            let b = scanline[width as usize * 2 + col];
            let e = scanline[width as usize * 3 + col];
            source[dst_y * width as usize + dst_x] = rgbe_to_linear(r, g, b, e, exposure);
        }
    }

    let texels = resample_equirectangular(&source, width, height, ENV_WIDTH, ENV_HEIGHT);
    Ok(DecodedHdrImage {
        source_width: width,
        source_height: height,
        texels,
    })
}

fn parse_header_lines(bytes: &[u8]) -> Result<(usize, usize), String> {
    let mut pos = 0_usize;
    let limit = bytes.len().min(64 * 1024);
    while pos < limit {
        let Some(rel_end) = bytes[pos..limit].iter().position(|&b| b == b'\n') else {
            break;
        };
        let line_end = pos + rel_end;
        let line = &bytes[pos..line_end];
        let trimmed = if line.ends_with(b"\r") {
            &line[..line.len() - 1]
        } else {
            line
        };
        if trimmed.is_empty() && pos > 0 {
            return Ok((pos, line_end + 1));
        }
        pos = line_end + 1;
    }
    Err("HDRI header is missing the terminating blank line.".to_owned())
}

fn parse_resolution_line(line: &str) -> Result<(u32, u32, bool, bool), String> {
    let tokens: Vec<&str> = line.split_whitespace().collect();
    if tokens.len() != 4 {
        return Err(format!("Unsupported HDRI resolution string '{line}'."));
    }
    let (y_axis, y_val, x_axis, x_val) = (tokens[0], tokens[1], tokens[2], tokens[3]);
    let flip_y = match y_axis {
        "-Y" => false,
        "+Y" => true,
        _ => return Err(format!("Unsupported HDRI Y orientation '{y_axis}'.")),
    };
    let flip_x = match x_axis {
        "+X" => false,
        "-X" => true,
        _ => return Err(format!("Unsupported HDRI X orientation '{x_axis}'.")),
    };
    let height: u32 = y_val
        .parse()
        .map_err(|_| format!("Invalid HDRI height '{y_val}'."))?;
    let width: u32 = x_val
        .parse()
        .map_err(|_| format!("Invalid HDRI width '{x_val}'."))?;
    if width == 0 || height == 0 || width > MAX_HDR_WIDTH || height > MAX_HDR_HEIGHT {
        return Err(format!(
            "HDRI dimensions {width}x{height} are outside supported bounds (1..={MAX_HDR_WIDTH} x 1..={MAX_HDR_HEIGHT})."
        ));
    }
    Ok((width, height, flip_y, flip_x))
}

fn decode_scanline(
    bytes: &[u8],
    mut pos: usize,
    width: usize,
    out_planar: &mut [u8],
) -> Result<usize, String> {
    if pos + 4 > bytes.len() {
        return Err("HDRI scanline data is truncated.".to_owned());
    }
    let is_new_rle = (8..=32_767).contains(&width)
        && bytes[pos] == 2
        && bytes[pos + 1] == 2
        && (bytes[pos + 2] & 0x80) == 0
        && (((bytes[pos + 2] as usize) << 8) | bytes[pos + 3] as usize) == width;

    if is_new_rle {
        pos += 4;
        for channel in 0..4 {
            let dst = &mut out_planar[channel * width..(channel + 1) * width];
            let mut x = 0_usize;
            while x < width {
                if pos >= bytes.len() {
                    return Err("HDRI RLE scanline ended unexpectedly.".to_owned());
                }
                let code = bytes[pos];
                pos += 1;
                if code > 128 {
                    let count = (code - 128) as usize;
                    if count == 0 || x + count > width || pos >= bytes.len() {
                        return Err("HDRI RLE run extends past scanline width.".to_owned());
                    }
                    let val = bytes[pos];
                    pos += 1;
                    dst[x..x + count].fill(val);
                    x += count;
                } else {
                    let count = code as usize;
                    if count == 0 || x + count > width || pos + count > bytes.len() {
                        return Err("HDRI RLE literal extends past scanline width.".to_owned());
                    }
                    dst[x..x + count].copy_from_slice(&bytes[pos..pos + count]);
                    pos += count;
                    x += count;
                }
            }
        }
        return Ok(pos);
    }

    // Uncompressed or old-style RLE RGBE scanline.
    let mut x = 0_usize;
    let mut rshift = 0_u32;
    while x < width {
        if pos + 4 > bytes.len() {
            return Err("HDRI scanline data is truncated.".to_owned());
        }
        let r = bytes[pos];
        let g = bytes[pos + 1];
        let b = bytes[pos + 2];
        let e = bytes[pos + 3];
        pos += 4;
        if r == 1 && g == 1 && b == 1 {
            if x == 0 {
                return Err("Invalid old-style HDRI RLE repeat at start of scanline.".to_owned());
            }
            let count = (e as usize) << rshift;
            if x + count > width {
                return Err("HDRI old-style RLE repeat extends past scanline width.".to_owned());
            }
            let prev_r = out_planar[x - 1];
            let prev_g = out_planar[width + x - 1];
            let prev_b = out_planar[width * 2 + x - 1];
            let prev_e = out_planar[width * 3 + x - 1];
            for idx in x..x + count {
                out_planar[idx] = prev_r;
                out_planar[width + idx] = prev_g;
                out_planar[width * 2 + idx] = prev_b;
                out_planar[width * 3 + idx] = prev_e;
            }
            x += count;
            rshift = rshift.saturating_add(8);
        } else {
            out_planar[x] = r;
            out_planar[width + x] = g;
            out_planar[width * 2 + x] = b;
            out_planar[width * 3 + x] = e;
            x += 1;
            rshift = 0;
        }
    }
    Ok(pos)
}

#[inline]
fn rgbe_to_linear(r: u8, g: u8, b: u8, e: u8, exposure: f32) -> Vec3 {
    if e == 0 {
        return Vec3::ZERO;
    }
    let scale = 2.0_f32.powi(i32::from(e) - 128 - 8) / exposure;
    let conv = |c: u8| -> f32 {
        let val = f32::from(c) * scale;
        if val.is_finite() {
            val.clamp(0.0, MAX_RADIANCE)
        } else {
            MAX_RADIANCE
        }
    };
    Vec3::new(conv(r), conv(g), conv(b))
}

fn resample_equirectangular(
    src: &[Vec3],
    src_w: u32,
    src_h: u32,
    dst_w: u32,
    dst_h: u32,
) -> Vec<Vec3> {
    if src_w == dst_w && src_h == dst_h {
        return src.to_vec();
    }
    let mut out = Vec::with_capacity((dst_w * dst_h) as usize);
    let sw = src_w as usize;
    let sh = src_h as usize;
    for dy in 0..dst_h {
        let y0_f = (dy as f32 / dst_h as f32) * src_h as f32;
        let y1_f = ((dy + 1) as f32 / dst_h as f32) * src_h as f32;
        for dx in 0..dst_w {
            let x0_f = (dx as f32 / dst_w as f32) * src_w as f32;
            let x1_f = ((dx + 1) as f32 / dst_w as f32) * src_w as f32;
            if src_w >= dst_w && src_h >= dst_h {
                // Area / box downsample to preserve energy of small solar peaks.
                let ix0 = (x0_f.floor() as usize).min(sw - 1);
                let ix1 = (x1_f.ceil() as usize).clamp(ix0 + 1, sw);
                let iy0 = (y0_f.floor() as usize).min(sh - 1);
                let iy1 = (y1_f.ceil() as usize).clamp(iy0 + 1, sh);
                let mut sum = Vec3::ZERO;
                let mut count = 0_u32;
                for sy in iy0..iy1 {
                    for sx in ix0..ix1 {
                        sum += src[sy * sw + sx];
                        count += 1;
                    }
                }
                out.push(sum / count.max(1) as f32);
            } else {
                // Bilinear sample when upsampling smaller HDRIs.
                let u = (dx as f32 + 0.5) / dst_w as f32;
                let v = (dy as f32 + 0.5) / dst_h as f32;
                let fx = u * src_w as f32 - 0.5;
                let fy = (v * src_h as f32 - 0.5).clamp(0.0, (src_h - 1) as f32);
                let x0 = (fx.floor() as i32).rem_euclid(src_w as i32) as usize;
                let x1 = (x0 + 1) % sw;
                let y0 = (fy.floor() as usize).min(sh - 1);
                let y1 = (y0 + 1).min(sh - 1);
                let tx = fx - fx.floor();
                let ty = fy - fy.floor();
                let c0 = src[y0 * sw + x0].lerp(src[y0 * sw + x1], tx);
                let c1 = src[y1 * sw + x0].lerp(src[y1 * sw + x1], tx);
                out.push(c0.lerp(c1, ty));
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn linear_to_rgbe(col: Vec3) -> [u8; 4] {
        let max_c = col.x.max(col.y).max(col.z);
        if max_c < 1e-32 {
            return [0, 0, 0, 0];
        }
        let exp = max_c.log2().floor() as i32 + 1;
        let scale = 256.0 / 2.0_f32.powi(exp);
        [
            (col.x * scale).round().clamp(0.0, 255.0) as u8,
            (col.y * scale).round().clamp(0.0, 255.0) as u8,
            (col.z * scale).round().clamp(0.0, 255.0) as u8,
            (exp + 128).clamp(0, 255) as u8,
        ]
    }

    fn encode_uncompressed_hdr(
        width: u32,
        height: u32,
        orientation: &str,
        pixels: &[Vec3],
    ) -> Vec<u8> {
        let mut out = format!("#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n{orientation}\n").into_bytes();
        for p in pixels {
            out.extend_from_slice(&linear_to_rgbe(*p));
        }
        assert_eq!(pixels.len(), (width * height) as usize);
        out
    }

    fn encode_rle_hdr(width: u32, height: u32, pixels: &[Vec3]) -> Vec<u8> {
        let mut out =
            format!("#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y {height} +X {width}\n").into_bytes();
        let w = width as usize;
        for y in 0..height as usize {
            out.extend_from_slice(&[2, 2, (w >> 8) as u8, (w & 0xff) as u8]);
            let mut planar = vec![vec![0_u8; w]; 4];
            for x in 0..w {
                let rgbe = linear_to_rgbe(pixels[y * w + x]);
                for c in 0..4 {
                    planar[c][x] = rgbe[c];
                }
            }
            for ch in planar {
                let mut x = 0;
                while x < w {
                    let val = ch[x];
                    let mut run = 1;
                    while x + run < w && ch[x + run] == val && run < 127 {
                        run += 1;
                    }
                    if run >= 3 {
                        out.push(128 + run as u8);
                        out.push(val);
                        x += run;
                    } else {
                        let start = x;
                        while x < w && (x - start) < 128 {
                            let v = ch[x];
                            let mut same = 1;
                            while x + same < w && ch[x + same] == v && same < 3 {
                                same += 1;
                            }
                            if same >= 3 && x > start {
                                break;
                            }
                            x += 1;
                        }
                        let len = x - start;
                        out.push(len as u8);
                        out.extend_from_slice(&ch[start..x]);
                    }
                }
            }
        }
        out
    }

    #[test]
    fn decodes_uncompressed_and_rle_rgbe_and_resamples() {
        let w = 16;
        let h = 8;
        let pixels = vec![Vec3::new(1.0, 0.5, 0.25); (w * h) as usize];
        let raw = encode_uncompressed_hdr(w, h, "-Y 8 +X 16", &pixels);
        let decoded = decode_hdr_bytes(&raw).expect("uncompressed decode");
        assert_eq!(decoded.source_width, 16);
        assert_eq!(decoded.source_height, 8);
        assert_eq!(decoded.texels.len(), (ENV_WIDTH * ENV_HEIGHT) as usize);
        assert!((decoded.texels[0] - Vec3::new(1.0, 0.5, 0.25)).length() < 0.03);

        let mut gradient = Vec::with_capacity((w * h) as usize);
        for y in 0..h {
            for x in 0..w {
                let t = x as f32 / w as f32;
                gradient.push(Vec3::new(0.25 + t, 0.5, 0.1 + y as f32 * 0.05));
            }
        }
        let rle = encode_rle_hdr(w, h, &gradient);
        let decoded_rle = decode_hdr_bytes(&rle).expect("rle decode");
        assert_eq!(decoded_rle.texels.len(), (ENV_WIDTH * ENV_HEIGHT) as usize);
        assert!(
            decoded_rle
                .texels
                .iter()
                .all(|c| c.is_finite() && c.min_element() >= 0.0)
        );
    }

    #[test]
    fn respects_orientation_flips_and_clamps_extreme_radiance() {
        let mut pixels = vec![Vec3::ZERO; 4];
        pixels[0] = Vec3::new(500.0, 1.0, 0.5);
        let bytes = encode_uncompressed_hdr(2, 2, "+Y 2 -X 2", &pixels);
        let decoded = decode_hdr_bytes(&bytes).expect("flipped decode");
        let last = *decoded.texels.last().unwrap();
        assert!(last.x <= MAX_RADIANCE + 1e-4 && last.x > 10.0);
        assert!(decoded.texels[0].length() < 0.1);
    }

    #[test]
    fn rejects_invalid_or_truncated_hdr() {
        assert!(decode_hdr_bytes(b"").is_err());
        assert!(
            decode_hdr_bytes(b"NOT_HDR\nFORMAT=32-bit_rle_rgbe\n\n-Y 1 +X 1\n\x00\x00\x00\x00")
                .is_err()
        );
        assert!(decode_hdr_bytes(b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y 0 +X 4\n").is_err());
        assert!(
            decode_hdr_bytes(b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y 99999 +X 1\n").is_err()
        );
        assert!(
            decode_hdr_bytes(b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y 2 +X 2\n\x00\x00").is_err()
        );
    }
}
