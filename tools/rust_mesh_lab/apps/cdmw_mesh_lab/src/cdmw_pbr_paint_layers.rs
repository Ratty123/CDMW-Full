#![forbid(unsafe_code)]

//! Exact CPU material-layer baker matching `material_layers.wgsl` so 3D PBR Paint
//! sees full tiled detail layers, dyes, grime, scratches, overlays, symbols, and
//! blend-height surfaces when bypassing GPU layered evaluation on a painted slot.

use cdmw_render_wgpu::{
    BLEND_HEIGHT_BASE, BLEND_MATERIAL_SLOT, BLEND_NORMAL_SLOT, BLEND_SLOT, DETAIL_MASK_SLOT,
    GRIME_SLOT, LAYER_CONTROL_COLOUR_ONLY, LAYER_CONTROL_NO_BASE, LAYER_CONTROL_OVERLAY,
    LAYER_MODE_BLEND_HEIGHT, LAYER_MODE_LEGACY, LAYER_TEXTURE_SLOTS, LayerEntryUniform,
    LayerUniform, MaterialLayerSet, OVERLAY_SLOT,
};
use cdmw_texture::{ColorSpace, decode_dds_rgba8, inspect_dds};
use glam::{Vec2, Vec3, Vec4};
use std::sync::OnceLock;

pub(super) struct BakedLayerMaps {
    pub albedo_rgba: Vec<u8>,
    pub material_rgba: Vec<u8>,
    pub normal_rgba: Option<Vec<u8>>,
}

#[derive(Clone)]
struct DecodedImage {
    width: u32,
    height: u32,
    pixels: Vec<u8>,
    is_srgb: bool,
}

fn srgb_lut() -> &'static [f32; 256] {
    static LUT: OnceLock<[f32; 256]> = OnceLock::new();
    LUT.get_or_init(|| {
        std::array::from_fn(|i| {
            let c = i as f32 / 255.0;
            if c <= 0.04045 {
                c / 12.92
            } else {
                ((c + 0.055) / 1.055).powf(2.4)
            }
        })
    })
}

#[inline]
fn srgb_to_linear_vec3(v: Vec3) -> Vec3 {
    let f = |x: f32| {
        let b = x.clamp(0.0, 1.0);
        if b <= 0.04045 {
            b / 12.92
        } else {
            ((b + 0.055) / 1.055).powf(2.4)
        }
    };
    Vec3::new(f(v.x), f(v.y), f(v.z))
}

#[inline]
fn linear_to_srgb_vec3(v: Vec3) -> Vec3 {
    let f = |x: f32| {
        let b = x.max(0.0);
        if b <= 0.0031308 {
            b * 12.92
        } else {
            1.055 * b.powf(1.0 / 2.4) - 0.055
        }
    };
    Vec3::new(f(v.x), f(v.y), f(v.z))
}

#[inline]
fn float_to_u8(v: f32) -> u8 {
    (v.clamp(0.0, 1.0) * 255.0).round() as u8
}

#[inline]
fn safe_normalize(v: Vec3, fallback: Vec3) -> Vec3 {
    let len_sq = v.length_squared();
    if len_sq > 1e-12 && len_sq.is_finite() {
        v / len_sq.sqrt()
    } else {
        fallback
    }
}

fn decode_layer_slots(set: &MaterialLayerSet) -> [Option<DecodedImage>; LAYER_TEXTURE_SLOTS] {
    std::array::from_fn(|slot| {
        let tex = set.textures[slot].as_ref()?;
        let is_srgb = inspect_dds(&tex.bytes, tex.role)
            .map(|m| m.color_space == ColorSpace::Srgb)
            .unwrap_or(false);
        let decoded = decode_dds_rgba8(&tex.bytes, tex.role).ok()?;
        if decoded.width == 0 || decoded.height == 0 {
            return None;
        }
        Some(DecodedImage {
            width: decoded.width,
            height: decoded.height,
            pixels: decoded.pixels,
            is_srgb,
        })
    })
}

fn sample_rgba8_slice(slice: &[u8], width: u32, height: u32, u: f32, v: f32, srgb: bool) -> Vec4 {
    let w = width as isize;
    let h = height as isize;
    if w <= 0 || h <= 0 || slice.len() < (w * h * 4) as usize {
        return Vec4::ZERO;
    }
    let fx = u.rem_euclid(1.0) * (w as f32) - 0.5;
    let fy = v.rem_euclid(1.0) * (h as f32) - 0.5;
    let x0 = fx.floor() as isize;
    let y0 = fy.floor() as isize;
    let wx = fx - x0 as f32;
    let wy = fy - y0 as f32;
    let ix0 = x0.rem_euclid(w) as usize;
    let ix1 = (x0 + 1).rem_euclid(w) as usize;
    let iy0 = y0.rem_euclid(h) as usize;
    let iy1 = (y0 + 1).rem_euclid(h) as usize;
    let stride = w as usize;
    let lut = srgb_lut();
    let fetch = |x: usize, y: usize| -> Vec4 {
        let off = (y * stride + x) * 4;
        let r = slice[off];
        let g = slice[off + 1];
        let b = slice[off + 2];
        let a = f32::from(slice[off + 3]) / 255.0;
        if srgb {
            Vec4::new(lut[r as usize], lut[g as usize], lut[b as usize], a)
        } else {
            Vec4::new(
                f32::from(r) / 255.0,
                f32::from(g) / 255.0,
                f32::from(b) / 255.0,
                a,
            )
        }
    };
    let top = fetch(ix0, iy0).lerp(fetch(ix1, iy0), wx);
    let bot = fetch(ix0, iy1).lerp(fetch(ix1, iy1), wx);
    top.lerp(bot, wy)
}

fn sample_image(img: Option<&DecodedImage>, u: f32, v: f32, fallback: Vec4, srgb: bool) -> Vec4 {
    let Some(img) = img else {
        return fallback;
    };
    if img.width == 0 || img.height == 0 || img.pixels.len() < (img.width * img.height * 4) as usize
    {
        return fallback;
    }
    sample_rgba8_slice(
        &img.pixels,
        img.width,
        img.height,
        u,
        v,
        srgb && img.is_srgb,
    )
}

#[inline]
fn layer_uv(layer: &LayerEntryUniform, uv: Vec2) -> Vec2 {
    Vec2::new(
        layer.affine[0] * uv.x + layer.affine[2] * uv.y,
        layer.affine[1] * uv.x + layer.affine[3] * uv.y,
    ) + Vec2::new(layer.offset[0], layer.offset[1])
}

#[inline]
fn grime_uv(layer: &LayerEntryUniform, uv: Vec2) -> Vec2 {
    Vec2::new(
        layer.grime_affine[0] * uv.x + layer.grime_affine[2] * uv.y,
        layer.grime_affine[1] * uv.x + layer.grime_affine[3] * uv.y,
    ) + Vec2::new(layer.grime_offset[0], layer.grime_offset[1])
}

#[inline]
fn layer_overlay_vec3(base: Vec3, blend: Vec3) -> Vec3 {
    let ch = |b: f32, s: f32| -> f32 {
        if b < 0.5 {
            2.0 * b * s
        } else {
            1.0 - 2.0 * (1.0 - b) * (1.0 - s)
        }
    };
    Vec3::new(
        ch(base.x, blend.x),
        ch(base.y, blend.y),
        ch(base.z, blend.z),
    )
}

#[inline]
fn layer_tint(color_lin: Vec3, tint: [f32; 4]) -> Vec3 {
    let lum = color_lin.dot(Vec3::new(0.299, 0.587, 0.114));
    let grey = color_lin.lerp(Vec3::splat(lum), 0.8);
    let srgb = linear_to_srgb_vec3(grey.clamp(Vec3::ZERO, Vec3::ONE));
    let tinted = srgb_to_linear_vec3(layer_overlay_vec3(
        srgb,
        Vec3::new(tint[0], tint[1], tint[2]),
    ));
    color_lin.lerp(tinted, tint[3].clamp(0.0, 1.0))
}

#[inline]
fn layer_dye(color: Vec3, dye: [f32; 4], mean: f32, opacity: f32) -> Vec3 {
    let luminance = color.dot(Vec3::new(0.2126, 0.7152, 0.0722));
    let dyed = (Vec3::new(dye[0], dye[1], dye[2]) * luminance / mean.max(1e-4))
        .clamp(Vec3::ZERO, Vec3::ONE);
    color.lerp(dyed, (dye[3] * opacity).clamp(0.0, 1.0))
}

#[inline]
fn legacy_dye(base_lin: Vec3, u: &LayerUniform, m: Vec4) -> Vec3 {
    let s0 = Vec4::from_array(u.seeds[0]);
    let s1 = Vec4::from_array(u.seeds[1]);
    let s2 = Vec4::from_array(u.seeds[2]);
    let mut c = s0 * m.x;
    c = c.lerp(s1, m.y);
    c = c.lerp(s2, m.z);
    let overlay = layer_overlay_vec3(Vec3::splat(m.w), c.truncate().clamp(Vec3::ZERO, Vec3::ONE));
    let dyed = srgb_to_linear_vec3(overlay);
    base_lin.lerp(dyed, c.w.clamp(0.0, 1.0))
}

#[inline]
fn decode_normal_xy_z(sampled: Vec3, encoding: f32, normal_y_inverted: bool) -> Vec3 {
    // `decode_dds_rgba8` already shifts Bc5Snorm into unsigned [0..1] (0.5 == 0.0).
    let mut xy = sampled.truncate() * 2.0 - Vec2::ONE;
    if normal_y_inverted {
        xy.y = -xy.y;
    }
    let z = if encoding > 0.0 {
        (1.0 - xy.length_squared()).max(0.0).sqrt()
    } else {
        sampled.z * 2.0 - 1.0
    };
    Vec3::new(xy.x, xy.y, z)
}

#[inline]
fn layer_normal(sampled: Vec3, layer: &LayerEntryUniform, normal_y_inverted: bool) -> Vec3 {
    let n = decode_normal_xy_z(sampled, layer.properties[3], normal_y_inverted);
    let ax = Vec2::new(layer.affine[0], layer.affine[1]);
    let ay = Vec2::new(layer.affine[2], layer.affine[3]);
    let rotated = Vec2::new(
        ax.dot(n.truncate()) / ax.length().max(1e-5),
        ay.dot(n.truncate()) / ay.length().max(1e-5),
    );
    safe_normalize(Vec3::new(rotated.x, rotated.y, n.z), Vec3::Z)
}

#[inline]
fn grime_normal(sampled: Vec3, layer: &LayerEntryUniform, normal_y_inverted: bool) -> Vec3 {
    let n = decode_normal_xy_z(sampled, layer.grime[2], normal_y_inverted);
    let ax = Vec2::new(layer.grime_affine[0], layer.grime_affine[1]);
    let ay = Vec2::new(layer.grime_affine[2], layer.grime_affine[3]);
    let rotated = Vec2::new(
        ax.dot(n.truncate()) / ax.length().max(1e-5),
        ay.dot(n.truncate()) / ay.length().max(1e-5),
    );
    safe_normalize(Vec3::new(rotated.x, rotated.y, n.z), Vec3::Z)
}

#[inline]
fn ver2_layer_normal(n: Vec3, d: Vec3) -> Vec3 {
    safe_normalize(
        Vec3::new(
            (d.y + d.z) * n.x + d.x * n.z,
            (d.x + d.z) * n.y + d.y * n.z,
            d.z * n.z - d.x * n.x - d.y * n.y,
        ),
        n,
    )
}

#[inline]
fn layer_rnm(base: Vec3, detail: Vec3) -> Vec3 {
    let t = base + Vec3::Z;
    let u = detail * Vec3::new(-1.0, -1.0, 1.0);
    safe_normalize(t * (t.dot(u) / t.z.max(1e-5)) - u, base)
}

#[inline]
fn blend_layer_normal(sampled: Vec3, u: &LayerUniform, normal_y_inverted: bool) -> Vec3 {
    let mut xy = sampled.truncate() * 2.0 - Vec2::ONE;
    if normal_y_inverted {
        xy.y = -xy.y;
    }
    let z = (1.0 - xy.length_squared()).clamp(0.0, 1.0).sqrt();
    let c = u.blend_surface[0];
    let s = u.blend_surface[1];
    Vec3::new(xy.x * c + xy.y * s, -xy.x * s + xy.y * c, z)
}

#[inline]
fn grime_weight(layer: &LayerEntryUniform, detail_green: f32) -> f32 {
    if layer.grime[1] < 0.5 {
        return 0.0;
    }
    let low = layer.grime_offset[2];
    let high = layer.grime_offset[3].max(low + 0.005).min(1.0);
    let x = ((detail_green - low) / (high - low)).clamp(0.0, 1.0);
    (x * x * (3.0 - 2.0 * x) * layer.grime[0]).clamp(0.0, 1.0)
}

#[allow(clippy::too_many_arguments)]
fn evaluate_pixel(
    slots: &[Option<DecodedImage>; LAYER_TEXTURE_SLOTS],
    u_buf: &LayerUniform,
    uv: Vec2,
    sampled_base_srgb: Vec4,
    base_normal_in: Option<Vec3>,
    base_sp_in: Option<Vec3>,
    base_albedo_slice: Option<&[u8]>,
    base_material_slice: Option<&[u8]>,
    base_normal_slice: Option<&[u8]>,
    image_size: (u32, u32),
    normal_y_inverted: bool,
) -> (Vec3, f32, Vec3, Vec3) {
    let sampled_base = Vec4::new(
        srgb_to_linear_vec3(sampled_base_srgb.truncate()).x,
        srgb_to_linear_vec3(sampled_base_srgb.truncate()).y,
        srgb_to_linear_vec3(sampled_base_srgb.truncate()).z,
        sampled_base_srgb.w,
    );
    let base_rgb = if (u_buf.control[3] & LAYER_CONTROL_NO_BASE) != 0 {
        Vec3::ONE
    } else {
        sampled_base.truncate()
    };

    let mask_texel = sample_image(slots[0].as_ref(), uv.x, uv.y, Vec4::ZERO, false);
    let mut mask = mask_texel.truncate();
    let raw_mask = mask;

    let base_normal = base_normal_in.unwrap_or(Vec3::Z);
    let base_sp = base_sp_in.unwrap_or(Vec3::new(1.0, 0.66, 0.0));

    if (u_buf.control[3] & LAYER_CONTROL_COLOUR_ONLY) != 0 {
        let color = legacy_dye(base_rgb, u_buf, mask_texel);
        return (color, sampled_base.w, base_normal, base_sp);
    }

    if u_buf.control[0] == 1 {
        let sum = mask.x + mask.y + mask.z;
        mask = if sum < 1e-5 {
            Vec3::new(1.0, 0.0, 0.0)
        } else {
            mask / sum
        };
    }

    if u_buf.control[0] == 3 {
        // Eye material evaluation matching `evaluate_eye` in `material_layers.wgsl` sans dynamic parallax.
        let p0 = Vec4::from_array(u_buf.layers[2].dye);
        let p1 = Vec4::from_array(u_buf.layers[2].affine);
        let info = Vec4::from_array(u_buf.layers[2].properties);
        let uvp = (uv * 2.0 - Vec2::ONE) * (1.0 - p1.w / 510.0) + Vec2::splat(0.5);
        let r = (Vec2::new(uvp.x.abs(), uvp.y.abs()) * 2.0 - Vec2::ONE).length();
        let mut pw = 1.0_f32;
        if r < 0.5 {
            let stretch = (2.0
                * (p0.y / 255.0 + 0.05 + (p0.z - p0.y).abs() / 255.0 * (p0.x / 255.0)))
                .clamp(0.0, 1.0);
            pw = (2.0 * r).powf(1.0 - 2.0 * stretch);
        }
        let uvi = (uvp * 2.0 - Vec2::ONE) * (1.0 - p0.w / 255.0) + Vec2::splat(0.5);
        let mut uvpu = uvi;
        if p1.x > 0.0 && p1.y > 0.0 {
            let a = Vec2::new(p1.x, p1.y) * (2.0 / 255.0);
            let s = a.min(a.lerp(Vec2::ONE, p1.x / 255.0));
            uvpu = (uvi - Vec2::splat(0.5)) * s / pw.max(1e-6) + Vec2::splat(0.5);
        }
        let (sw, sh) = image_size;
        let sclera_sample = if (u_buf.control[3] & LAYER_CONTROL_NO_BASE) != 0 {
            Vec4::new(1.0, 1.0, 1.0, sampled_base.w)
        } else if let Some(slice) = base_albedo_slice {
            sample_rgba8_slice(slice, sw, sh, uvp.x, uvp.y, true)
        } else {
            Vec4::new(base_rgb.x, base_rgb.y, base_rgb.z, sampled_base.w)
        };
        let iris = if u_buf.layers[0].properties[2] > 0.5 {
            sample_image(slots[1].as_ref(), uvi.x, uvi.y, Vec4::ZERO, true)
        } else {
            Vec4::ZERO
        };
        let pupil = if u_buf.layers[1].properties[2] > 0.5 {
            sample_image(slots[4].as_ref(), uvpu.x, uvpu.y, Vec4::ZERO, true)
        } else {
            Vec4::ZERO
        };
        let limbus =
            1.0 - 0.16 * ((r - 0.36) / (0.50 - 0.36)).clamp(0.0, 1.0) * iris.w.clamp(0.0, 1.0);
        let mut color = sclera_sample
            .truncate()
            .lerp(iris.truncate() * limbus, iris.w.clamp(0.0, 1.0))
            .lerp(pupil.truncate(), pupil.w.clamp(0.0, 1.0));
        color = (color * info.x * 2.0).min(Vec3::ONE);
        let sclera_sp_y = if let Some(slice) = base_material_slice {
            sample_rgba8_slice(slice, sw, sh, uvpu.x, uvpu.y, false).y
        } else {
            base_sp.y
        };
        let rough = if p1.z > 0.0 {
            let iris_sp = if info.z > 0.5 {
                sample_image(slots[3].as_ref(), uvpu.x, uvpu.y, Vec4::splat(0.5), false).y
            } else {
                0.5
            };
            sclera_sp_y * (1.0 - iris.w.clamp(0.0, 1.0)) + iris_sp * iris.w.clamp(0.0, 1.0)
        } else {
            (1.0 - pupil.w.clamp(0.0, 1.0)) * if r < 0.5 { 0.0 } else { 0.1 }
        }
        .max(0.08);
        let sclera_n = if let Some(slice) = base_normal_slice {
            let sampled_n = sample_rgba8_slice(slice, sw, sh, uvpu.x, uvpu.y, false).truncate();
            safe_normalize(
                decode_normal_xy_z(sampled_n, 0.0, normal_y_inverted),
                Vec3::Z,
            )
        } else {
            base_normal
        };
        let iris_n = if info.y > 0.5 {
            let sampled_in = sample_image(
                slots[2].as_ref(),
                uvpu.x,
                uvpu.y,
                Vec4::new(0.5, 0.5, 1.0, 1.0),
                false,
            )
            .truncate();
            safe_normalize(
                decode_normal_xy_z(sampled_in, info.w, normal_y_inverted),
                Vec3::Z,
            )
        } else {
            Vec3::Z
        };
        let eye_normal = safe_normalize(sclera_n.lerp(iris_n, iris.w.clamp(0.0, 1.0)), Vec3::Z);
        return (
            color,
            sclera_sample.w,
            eye_normal,
            Vec3::new(1.0, rough, 0.0),
        );
    }

    let mut colors = [Vec3::ONE; 3];
    let mut alphas = [1.0_f32; 3];
    let mut normals = [Vec3::new(0.5, 0.5, 1.0); 3];
    let mut responses = [Vec3::new(1.0, 0.66, 0.0); 3];
    for k in 0..3 {
        let luv = layer_uv(&u_buf.layers[k], uv);
        let c_slot = 1 + k * 3;
        let n_slot = 2 + k * 3;
        let r_slot = 3 + k * 3;
        let c = sample_image(slots[c_slot].as_ref(), luv.x, luv.y, Vec4::ONE, true);
        colors[k] = c.truncate();
        alphas[k] = c.w;
        normals[k] = sample_image(
            slots[n_slot].as_ref(),
            luv.x,
            luv.y,
            Vec4::new(0.5, 0.5, 1.0, 1.0),
            false,
        )
        .truncate();
        responses[k] = sample_image(
            slots[r_slot].as_ref(),
            luv.x,
            luv.y,
            Vec4::new(1.0, 0.66, 0.0, 1.0),
            false,
        )
        .truncate();
    }

    if u_buf.control[0] == LAYER_MODE_BLEND_HEIGHT {
        let present = (u_buf.blend_height[2] + 0.5).floor().max(0.0) as u32;
        let width_cut = u_buf.blend_height[0].max(0.01);
        let base_h = sample_image(
            slots[DETAIL_MASK_SLOT].as_ref(),
            uv.x,
            uv.y,
            Vec4::ZERO,
            false,
        )
        .x;
        let hb = if (present & BLEND_HEIGHT_BASE) != 0 {
            base_h * u_buf.blend_height[1]
        } else {
            0.0
        };
        let mut h = [0.0_f32; 3];
        let mut tnormals = [Vec3::Z; 3];
        for k in 0..3 {
            let luv = layer_uv(&u_buf.layers[k], uv);
            let h_raw = sample_image(
                slots[GRIME_SLOT + k * 3].as_ref(),
                luv.x,
                luv.y,
                Vec4::ZERO,
                false,
            )
            .x;
            let hk = if (present & (2_u32 << k)) != 0 {
                h_raw
            } else {
                0.0
            };
            let layer = &u_buf.layers[k];
            h[k] = if layer.properties[2] > 0.5 {
                hk * mask[k] * layer.properties[0].clamp(0.0, 1.0)
            } else {
                0.0
            };
            tnormals[k] = layer_normal(normals[k], layer, normal_y_inverted);
        }
        let (first, h1) = if h[0] < h[1] { (1, h[1]) } else { (0, h[0]) };
        let (top, ht, second, hs) = if h1 < h[2] {
            (2, h[2], first, h1)
        } else {
            (first, h1, 0, h[0])
        };
        let mut layer_color = colors[top];
        let mut layer_normal_ts = tnormals[top];
        let mut layer_gb = Vec2::new(responses[top].y, responses[top].z);
        if hs > 0.0 {
            let cut = (ht.max(hs) - width_cut).max(0.0);
            let a_t = (ht - cut).max(0.0);
            let a_s = (hs - cut).max(0.0);
            let t = (2.0 * a_s / (a_t + a_s).max(1e-6)).clamp(0.0, 1.0);
            layer_color = colors[top].lerp(colors[second], t);
            layer_normal_ts = safe_normalize(tnormals[top].lerp(tnormals[second], t), Vec3::Z);
            layer_gb = layer_gb.lerp(Vec2::new(responses[second].y, responses[second].z), t);
        }
        let mut color = base_rgb;
        let mut normal = base_normal;
        let mut orm = Vec3::new(1.0, base_sp.y, base_sp.z);
        if ht > 0.0 {
            let cut = (hb.max(ht) - width_cut).max(0.0);
            let wb = (hb - cut).max(0.0);
            let wl = (ht - cut).max(0.0);
            let den = (wb + wl).max(1e-6);
            color = (base_rgb * wb + layer_color * wl) / den;
            normal = safe_normalize((base_normal * wb + layer_normal_ts * wl) / den, Vec3::Z);
            let gb = (Vec2::new(base_sp.y, base_sp.z) * wb + layer_gb * wl) / den;
            orm = Vec3::new(1.0, gb.x.clamp(0.045, 1.0), gb.y.clamp(0.0, 1.0));
        }
        if u_buf.control[1] != 0 {
            orm.x = 1.0;
            orm.z = 0.0;
        }
        if u_buf.control[2] != 0 {
            orm.z = 0.0;
        }
        return (color, sampled_base.w, normal, orm);
    }

    let detail_texel = sample_image(
        slots[DETAIL_MASK_SLOT].as_ref(),
        uv.x,
        uv.y,
        Vec4::ZERO,
        false,
    )
    .truncate();
    let legacy = u_buf.control[0] == LAYER_MODE_LEGACY;
    let mode2_or_legacy = u_buf.control[0] == 2 || legacy;

    if mode2_or_legacy {
        let base_tint = Vec3::new(
            u_buf.base_color[0],
            u_buf.base_color[1],
            u_buf.base_color[2],
        );
        let mut color = if legacy {
            legacy_dye(base_rgb, u_buf, mask_texel)
        } else {
            base_rgb * base_tint
        };
        let mut normal = base_normal;
        let mut orm = base_sp;
        if legacy {
            let slot = if mask.x >= mask.y && mask.x >= mask.z {
                0
            } else if mask.y >= mask.z {
                1
            } else {
                2
            };
            let chosen = &u_buf.layers[slot];
            if chosen.properties[2] > 0.5 && chosen.offset[3] < 0.5 {
                let weight = (alphas[slot] * chosen.properties[0]).clamp(0.0, 1.0);
                color = color.lerp(layer_tint(colors[slot], chosen.dye), weight);
            }
        }
        for k in 0..3 {
            let layer = &u_buf.layers[k];
            if layer.properties[2] <= 0.5 {
                continue;
            }
            let weight = (mask[k] * layer.properties[0]).clamp(0.0, 1.0);
            let flags = layer.offset[2] as u32;
            if !legacy {
                if (flags & 1) != 0 {
                    let dyed =
                        layer_dye(colors[k], layer.dye, layer.properties[1], 1.0) * base_tint;
                    color = color.lerp(dyed, weight);
                } else {
                    color = color.lerp(
                        layer_dye(color, layer.dye, u_buf.base_color[3], 1.0),
                        weight,
                    );
                }
            }
            if (flags & 2) != 0 {
                let detail = safe_normalize(
                    Vec3::Z.lerp(layer_normal(normals[k], layer, normal_y_inverted), weight),
                    Vec3::Z,
                );
                normal = layer_rnm(normal, detail);
            }
            if (flags & 4) != 0 {
                orm.y = orm.y * (1.0 - weight) + responses[k].y * weight;
                orm.z = orm.z * (1.0 - weight) + responses[k].z * weight;
            }
        }
        orm = Vec3::new(
            orm.x.clamp(0.0, 1.0),
            orm.y.clamp(0.045, 1.0),
            orm.z.clamp(0.0, 1.0),
        );
        if u_buf.control[1] != 0 {
            orm.x = 1.0;
            orm.z = 0.0;
        }
        if u_buf.control[2] != 0 {
            orm.z = 0.0;
        }
        return (color, sampled_base.w, normal, orm);
    }

    // Mode 1 (Ver2 primary PBR layer rule)
    let mut layer_colors = [base_rgb; 3];
    let mut layer_normals = [Vec3::Z; 3];
    let mut layer_responses = [base_sp; 3];
    let mut normal_weights = [0.0_f32; 3];
    let mut response_opacity = [1.0_f32; 3];

    for k in 0..3 {
        let layer = &u_buf.layers[k];
        if layer.properties[2] > 0.5 {
            layer_colors[k] = layer_tint(colors[k], layer.dye);
            layer_normals[k] = layer_normal(normals[k], layer, normal_y_inverted);
            layer_responses[k] = responses[k];
            let flags = layer.offset[2] as u32;
            let opacity = layer.properties[0].clamp(0.0, 1.0);
            let alpha_factor = if (flags & 1) != 0 { alphas[k] } else { 1.0 };
            let normal_flag = if (flags & 2) != 0 { 1.0 } else { 0.0 };
            let mask_nonzero = if raw_mask[k] > 0.0 { 1.0 } else { 0.0 };
            normal_weights[k] = opacity * alpha_factor * normal_flag * mask_nonzero;
            response_opacity[k] = opacity * if (flags & 4) != 0 { 1.0 } else { 0.0 };
        }
    }

    let slot = if mask.x >= mask.y && mask.x >= mask.z {
        0
    } else if mask.y >= mask.z {
        1
    } else {
        2
    };
    let layer = &u_buf.layers[slot];
    let mut color = layer_colors[slot];
    let mut normal = base_normal;
    if normal_weights[slot] > 0.0 {
        let blended = ver2_layer_normal(base_normal, layer_normals[slot]);
        normal = safe_normalize(base_normal.lerp(blended, normal_weights[slot]), base_normal);
    }

    let mut resp_gb = Vec2::new(layer_responses[0].y, layer_responses[0].z) * response_opacity[0];
    let wg = (raw_mask.y * response_opacity[1]).clamp(0.0, 1.0);
    resp_gb = resp_gb.lerp(Vec2::new(layer_responses[1].y, layer_responses[1].z), wg);
    let wb = (raw_mask.z * response_opacity[2]).clamp(0.0, 1.0);
    resp_gb = resp_gb.lerp(Vec2::new(layer_responses[2].y, layer_responses[2].z), wb);
    let mut orm = Vec3::new(1.0, resp_gb.x, resp_gb.y);

    let g_weight = grime_weight(layer, detail_texel.y) * if mask[slot] >= 1e-5 { 1.0 } else { 0.0 };
    if g_weight > 0.0 {
        let guv = grime_uv(layer, uv);
        let grime_col = sample_image(
            slots[GRIME_SLOT + slot * 3].as_ref(),
            guv.x,
            guv.y,
            Vec4::ONE,
            true,
        )
        .truncate();
        let grime_n = sample_image(
            slots[GRIME_SLOT + slot * 3 + 1].as_ref(),
            guv.x,
            guv.y,
            Vec4::new(0.5, 0.5, 1.0, 1.0),
            false,
        )
        .truncate();
        let grime_sp = sample_image(
            slots[GRIME_SLOT + slot * 3 + 2].as_ref(),
            guv.x,
            guv.y,
            Vec4::new(1.0, 0.66, 0.0, 1.0),
            false,
        )
        .truncate();
        color = color.lerp(layer_tint(grime_col, layer.grime_tint), g_weight);
        orm.y = orm.y * (1.0 - g_weight) + grime_sp.y * g_weight;
        orm.z = orm.z * (1.0 - g_weight) + grime_sp.z * g_weight;
        if g_weight > 1e-5 {
            let soiled = safe_normalize(
                Vec3::Z.lerp(grime_normal(grime_n, layer, normal_y_inverted), g_weight),
                Vec3::Z,
            );
            normal = layer_rnm(safe_normalize(normal, Vec3::Z), soiled);
        }
    }

    let wear = detail_texel.x * if layer.scratch[2] >= 0.5 { 1.0 } else { 0.0 };
    if wear > 0.0 {
        orm.y += (1.0 - orm.y) * layer.scratch[0] * wear;
        orm.z += layer.scratch[1] * wear;
        let sc_overlay = layer_overlay_vec3(
            Vec3::splat(detail_texel.x),
            Vec3::new(
                layer.scratch_tint[0],
                layer.scratch_tint[1],
                layer.scratch_tint[2],
            ),
        );
        color = color.lerp(
            srgb_to_linear_vec3(sc_overlay),
            (layer.scratch_tint[3] * wear).clamp(0.0, 1.0),
        );
    }

    if (u_buf.control[3] & LAYER_CONTROL_OVERLAY) != 0 {
        let mut over = sample_image(
            slots[OVERLAY_SLOT].as_ref(),
            uv.x,
            uv.y,
            Vec4::new(0.5, 0.5, 0.5, 1.0),
            false,
        )
        .truncate();
        if (u_buf.control[3] & (16_u32 << slot)) != 0 {
            over = Vec3::splat(over.dot(Vec3::new(0.299, 0.587, 0.114)));
        }
        let srgb_col = linear_to_srgb_vec3(color.clamp(Vec3::ZERO, Vec3::ONE));
        color = srgb_to_linear_vec3(layer_overlay_vec3(over, srgb_col));
    }

    if u_buf.blend_offset[3] > 0.5 {
        let blend_uv = Vec2::new(
            u_buf.blend_affine[0] * uv.x + u_buf.blend_affine[2] * uv.y,
            u_buf.blend_affine[1] * uv.x + u_buf.blend_affine[3] * uv.y,
        ) + Vec2::new(u_buf.blend_offset[0], u_buf.blend_offset[1]);
        if blend_uv.x >= 0.005 && blend_uv.y >= 0.005 && blend_uv.x <= 0.995 && blend_uv.y <= 0.995
        {
            let clamped = blend_uv.clamp(Vec2::splat(0.005), Vec2::splat(0.995));
            let btex = sample_image(
                slots[BLEND_SLOT].as_ref(),
                clamped.x,
                clamped.y,
                Vec4::ZERO,
                true,
            );
            let amount = (btex.w * u_buf.blend_offset[2]).clamp(0.0, 1.0);
            color = color.lerp(layer_tint(btex.truncate(), u_buf.blend_dye), amount);
            let symbol_weight = (if u_buf.blend_switches[0] > 0.5 {
                btex.w
            } else {
                1.0
            }) * u_buf.blend_offset[2];
            let bmat = sample_image(
                slots[BLEND_MATERIAL_SLOT].as_ref(),
                clamped.x,
                clamped.y,
                Vec4::ZERO,
                false,
            );
            let take = symbol_weight * u_buf.blend_switches[2];
            orm.y += symbol_weight * u_buf.blend_surface[2] + take * (bmat.y - orm.y);
            orm.z += symbol_weight * u_buf.blend_surface[3] + take * (bmat.z - orm.z);
            if symbol_weight > 0.0 && u_buf.blend_switches[1] > 0.5 {
                let bnorm = sample_image(
                    slots[BLEND_NORMAL_SLOT].as_ref(),
                    clamped.x,
                    clamped.y,
                    Vec4::new(0.5, 0.5, 1.0, 1.0),
                    false,
                )
                .truncate();
                let d = blend_layer_normal(bnorm, u_buf, normal_y_inverted);
                normal = if u_buf.blend_switches[1] > 1.5 {
                    d
                } else {
                    safe_normalize(
                        normal.lerp(ver2_layer_normal(normal, d), symbol_weight),
                        normal,
                    )
                };
            }
        }
    }

    color *= Vec3::new(
        u_buf.base_color[0],
        u_buf.base_color[1],
        u_buf.base_color[2],
    );
    orm = Vec3::new(
        orm.x.clamp(0.0, 1.0),
        orm.y.clamp(0.045, 1.0),
        orm.z.clamp(0.0, 1.0),
    );
    if u_buf.control[1] != 0 {
        orm.x = 1.0;
        orm.z = 0.0;
    }
    if u_buf.control[2] != 0 {
        orm.z = 0.0;
    }
    (color, sampled_base.w, normal, orm)
}

pub(super) fn bake_material_layer_set_to_pbr(
    set: &MaterialLayerSet,
    base_albedo_rgba: Option<&[u8]>,
    base_material_rgba: Option<&[u8]>,
    base_normal_rgba: Option<&[u8]>,
    width: u32,
    height: u32,
    normal_y_inverted: bool,
) -> BakedLayerMaps {
    let w = width.max(1);
    let h = height.max(1);
    let expected_len = (w as usize) * (h as usize) * 4;
    let slots = decode_layer_slots(set);
    let u_buf = &set.uniform;
    let colour_only = (u_buf.control[3] & LAYER_CONTROL_COLOUR_ONLY) != 0;

    let mut albedo_rgba = vec![0_u8; expected_len];
    let mut material_rgba = vec![0_u8; expected_len];
    let mut normal_rgba = if colour_only && base_normal_rgba.is_none() {
        None
    } else {
        Some(vec![0_u8; expected_len])
    };

    let threads = std::thread::available_parallelism()
        .map_or(4, |n| n.get())
        .clamp(1, 16);
    let rows_per_band = (h as usize).div_ceil(threads).max(1);

    let base_albedo_slice = base_albedo_rgba.filter(|b| b.len() >= expected_len);
    let base_material_slice = base_material_rgba.filter(|b| b.len() >= expected_len);
    let base_normal_slice = base_normal_rgba.filter(|b| b.len() >= expected_len);

    let slots_ref = &slots;
    std::thread::scope(|scope| {
        let mut alb_rest = albedo_rgba.as_mut_slice();
        let mut mat_rest = material_rgba.as_mut_slice();
        let mut norm_rest = normal_rgba.as_deref_mut();
        let row_bytes = (w as usize) * 4;

        for band in 0..threads {
            let y_start = band * rows_per_band;
            if y_start >= h as usize {
                break;
            }
            let band_rows = ((h as usize) - y_start).min(rows_per_band);
            let split_bytes = band_rows * row_bytes;
            let (alb_band, alb_next) = alb_rest.split_at_mut(split_bytes);
            let (mat_band, mat_next) = mat_rest.split_at_mut(split_bytes);
            alb_rest = alb_next;
            mat_rest = mat_next;
            let (mut norm_band, norm_next) = match norm_rest {
                Some(slice) => {
                    let (b, n) = slice.split_at_mut(split_bytes);
                    (Some(b), Some(n))
                }
                None => (None, None),
            };
            norm_rest = norm_next;

            scope.spawn(move || {
                for local_y in 0..band_rows {
                    let y = y_start + local_y;
                    let v = (y as f32 + 0.5) / h as f32;
                    let row_off = local_y * row_bytes;
                    let global_row_off = y * row_bytes;
                    for x in 0..w as usize {
                        let u = (x as f32 + 0.5) / w as f32;
                        let px_off = row_off + x * 4;
                        let gpx = global_row_off + x * 4;

                        let sampled_base_srgb = match base_albedo_slice {
                            Some(src) => Vec4::new(
                                f32::from(src[gpx]) / 255.0,
                                f32::from(src[gpx + 1]) / 255.0,
                                f32::from(src[gpx + 2]) / 255.0,
                                f32::from(src[gpx + 3]) / 255.0,
                            ),
                            None => Vec4::new(170.0 / 255.0, 170.0 / 255.0, 170.0 / 255.0, 1.0),
                        };
                        let (base_mat_r, base_sp, base_mat_a) = match base_material_slice {
                            Some(src) => (
                                src[gpx],
                                Some(Vec3::new(
                                    f32::from(src[gpx]) / 255.0,
                                    f32::from(src[gpx + 1]) / 255.0,
                                    f32::from(src[gpx + 2]) / 255.0,
                                )),
                                src[gpx + 3],
                            ),
                            None => (255_u8, None, 255_u8),
                        };
                        let base_norm = base_normal_slice.map(|src| {
                            let mut xy = Vec2::new(
                                f32::from(src[gpx]) / 127.5 - 1.0,
                                f32::from(src[gpx + 1]) / 127.5 - 1.0,
                            );
                            if normal_y_inverted {
                                xy.y = -xy.y;
                            }
                            let z = (1.0 - xy.length_squared()).max(0.0).sqrt();
                            safe_normalize(Vec3::new(xy.x, xy.y, z), Vec3::Z)
                        });

                        let (col_lin, alpha, norm_ts, orm) = evaluate_pixel(
                            slots_ref,
                            u_buf,
                            Vec2::new(u, v),
                            sampled_base_srgb,
                            base_norm,
                            base_sp,
                            base_albedo_slice,
                            base_material_slice,
                            base_normal_slice,
                            (w, h),
                            normal_y_inverted,
                        );
                        let col_srgb = linear_to_srgb_vec3(col_lin);
                        alb_band[px_off] = float_to_u8(col_srgb.x);
                        alb_band[px_off + 1] = float_to_u8(col_srgb.y);
                        alb_band[px_off + 2] = float_to_u8(col_srgb.z);
                        alb_band[px_off + 3] =
                            base_albedo_slice.map_or(float_to_u8(alpha), |s| s[gpx + 3]);

                        mat_band[px_off] = base_mat_r;
                        mat_band[px_off + 1] = float_to_u8(orm.y);
                        mat_band[px_off + 2] = float_to_u8(orm.z);
                        mat_band[px_off + 3] = base_mat_a;

                        if let Some(nb) = norm_band.as_deref_mut() {
                            let ny = if normal_y_inverted {
                                -norm_ts.y
                            } else {
                                norm_ts.y
                            };
                            nb[px_off] = float_to_u8(norm_ts.x * 0.5 + 0.5);
                            nb[px_off + 1] = float_to_u8(ny * 0.5 + 0.5);
                            nb[px_off + 2] = float_to_u8(norm_ts.z * 0.5 + 0.5);
                            nb[px_off + 3] = 255;
                        }
                    }
                }
            });
        }
    });

    BakedLayerMaps {
        albedo_rgba,
        material_rgba,
        normal_rgba,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use cdmw_render_wgpu::{LayerEntryUniform, LayerTexture};
    use cdmw_texture::{TextureRole, encode_rgba8_dds};
    use std::sync::Arc;

    fn solid_dds(w: u32, h: u32, rgba: [u8; 4], role: TextureRole) -> LayerTexture {
        let pixels = rgba.repeat((w * h) as usize);
        let bytes = encode_rgba8_dds(w, h, &pixels, role).expect("encode dds");
        LayerTexture {
            bytes: Arc::from(bytes),
            role,
            source_sha256: "test".to_owned(),
        }
    }

    fn split_half_x_mask_dds(w: u32, h: u32) -> LayerTexture {
        let mut pixels = vec![0_u8; (w * h * 4) as usize];
        for y in 0..h {
            for x in 0..w {
                let off = ((y * w + x) * 4) as usize;
                if x < w / 2 {
                    pixels[off] = 255;
                } else {
                    pixels[off + 1] = 255;
                }
                pixels[off + 3] = 255;
            }
        }
        let bytes = encode_rgba8_dds(w, h, &pixels, TextureRole::LayerMask).expect("mask dds");
        LayerTexture {
            bytes: Arc::from(bytes),
            role: TextureRole::LayerMask,
            source_sha256: "mask".to_owned(),
        }
    }

    #[test]
    fn mode1_baked_layer_set_tiles_dyes_and_preserves_alpha_cutout() {
        let mut set = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0, 1.0, 1.0, 1.0],
                control: [1, 0, 0, LAYER_CONTROL_NO_BASE],
                layers: [
                    LayerEntryUniform {
                        dye: [0.9, 0.2, 0.1, 1.0],
                        affine: [4.0, 0.0, 0.0, 4.0],
                        offset: [0.0, 0.0, 7.0, 0.0],
                        properties: [1.0, 0.5, 1.0, 1.0],
                        ..LayerEntryUniform::default()
                    },
                    LayerEntryUniform {
                        dye: [0.1, 0.3, 0.9, 1.0],
                        affine: [2.0, 0.0, 0.0, 2.0],
                        offset: [0.0, 0.0, 7.0, 0.0],
                        properties: [1.0, 0.5, 1.0, 1.0],
                        ..LayerEntryUniform::default()
                    },
                    LayerEntryUniform::default(),
                ],
                ..LayerUniform::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        set.textures[0] = Some(split_half_x_mask_dds(16, 16));
        set.textures[1] = Some(solid_dds(
            8,
            8,
            [180, 180, 180, 255],
            TextureRole::BaseColor,
        ));
        set.textures[3] = Some(solid_dds(8, 8, [255, 64, 220, 255], TextureRole::Material));
        set.textures[4] = Some(solid_dds(
            8,
            8,
            [180, 180, 180, 255],
            TextureRole::BaseColor,
        ));
        set.textures[6] = Some(solid_dds(8, 8, [255, 210, 10, 255], TextureRole::Material));

        // Base albedo has cutout alpha 0 on bottom row, 255 on top row
        let mut base_alb = [128_u8, 128, 128, 255].repeat(16 * 16);
        for x in 0..16 {
            base_alb[(15 * 16 + x) * 4 + 3] = 0;
        }
        let mut base_mat = [199_u8, 128, 30, 144].repeat(16 * 16);
        base_mat[0] = 177;
        base_mat[3] = 211;

        let baked = bake_material_layer_set_to_pbr(
            &set,
            Some(&base_alb),
            Some(&base_mat),
            None,
            16,
            16,
            false,
        );
        // Left side (layer R: red dye, low roughness 64, high metal 220)
        assert!(baked.albedo_rgba[0] > baked.albedo_rgba[2] + 60);
        assert!(baked.material_rgba[1] < 90);
        assert!(baked.material_rgba[2] > 180);
        // Preserves R and A channels of material map byte-exact
        assert_eq!(baked.material_rgba[0], 177);
        assert_eq!(baked.material_rgba[3], 211);
        // Right side (layer G: blue dye, high roughness 210, low metal 10)
        let right = (2 * 16 + 12) * 4;
        assert!(baked.albedo_rgba[right + 2] > baked.albedo_rgba[right] + 60);
        assert!(baked.material_rgba[right + 1] > 180);
        assert!(baked.material_rgba[right + 2] < 40);
        // Cutout alpha preserved on bottom row
        assert_eq!(baked.albedo_rgba[(15 * 16 + 4) * 4 + 3], 0);
        assert_eq!(baked.albedo_rgba[3], 255);
        assert!(baked.normal_rgba.is_some());
    }

    #[test]
    fn mode4_legacy_dye_and_colour_only_preserve_base_response() {
        let mut set = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                control: [LAYER_MODE_LEGACY, 0, 0, LAYER_CONTROL_COLOUR_ONLY],
                seeds: [[0.2, 0.85, 0.3, 1.0], [0.0; 4], [0.0; 4]],
                ..LayerUniform::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        set.textures[0] = Some(solid_dds(8, 8, [255, 0, 0, 128], TextureRole::LayerMask));
        let base_alb = [200_u8, 200, 200, 255].repeat(8 * 8);
        let base_mat = [150_u8, 95, 42, 230].repeat(8 * 8);

        let baked = bake_material_layer_set_to_pbr(
            &set,
            Some(&base_alb),
            Some(&base_mat),
            None,
            8,
            8,
            false,
        );
        // Green channel dyed stronger than red
        assert!(baked.albedo_rgba[1] > baked.albedo_rgba[0] + 40);
        // Base material channels preserved untouched
        assert_eq!(&baked.material_rgba[0..4], &[150, 95, 42, 230]);
        assert!(baked.normal_rgba.is_none());
    }

    #[test]
    fn linear_layer_diffuse_and_eye_normal_and_nonuniform_grime_match_wgsl() {
        // M6: linear-only R8_UNORM detail diffuse in BaseColor slot skips sRGB darken (~128 stays ~128 -> ~187 after linear->sRGB? Wait: linear 0.502 -> encoded back as sRGB ~188, whereas accidental sRGB LUT would yield 0.214 -> ~128!).
        let r8_pixels = vec![128_u8; 4 * 4];
        let mut r8_dds = vec![0_u8; 148 + 16];
        r8_dds[..4].copy_from_slice(b"DDS ");
        r8_dds[4..8].copy_from_slice(&124_u32.to_le_bytes());
        r8_dds[12..16].copy_from_slice(&4_u32.to_le_bytes());
        r8_dds[16..20].copy_from_slice(&4_u32.to_le_bytes());
        r8_dds[28..32].copy_from_slice(&1_u32.to_le_bytes());
        r8_dds[76..80].copy_from_slice(&32_u32.to_le_bytes());
        r8_dds[80..84].copy_from_slice(&4_u32.to_le_bytes());
        r8_dds[84..88].copy_from_slice(b"DX10");
        r8_dds[128..132].copy_from_slice(&61_u32.to_le_bytes()); // DXGI_FORMAT_R8_UNORM
        r8_dds[132..136].copy_from_slice(&3_u32.to_le_bytes());
        r8_dds[140..144].copy_from_slice(&1_u32.to_le_bytes());
        r8_dds[148..].copy_from_slice(&r8_pixels);
        let mut linear_set = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [1, 0, 0, 0],
                layers: [
                    LayerEntryUniform {
                        dye: [1.0, 1.0, 1.0, 0.0],
                        affine: [1.0, 0.0, 0.0, 1.0],
                        offset: [0.0, 0.0, 7.0, 0.0],
                        properties: [1.0, 0.5, 1.0, 0.0],
                        ..LayerEntryUniform::default()
                    },
                    LayerEntryUniform::default(),
                    LayerEntryUniform::default(),
                ],
                ..LayerUniform::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        linear_set.textures[0] = Some(solid_dds(4, 4, [255, 0, 0, 255], TextureRole::LayerMask));
        linear_set.textures[1] = Some(LayerTexture {
            bytes: Arc::from(r8_dds),
            role: TextureRole::BaseColor,
            source_sha256: "r8".to_owned(),
        });
        let baked_lin = bake_material_layer_set_to_pbr(&linear_set, None, None, None, 4, 4, false);
        assert!(
            baked_lin.albedo_rgba[0] > 165,
            "R8 linear 0.502 baked to sRGB must not double-darken to 128, got {}",
            baked_lin.albedo_rgba[0]
        );

        // M4: grime_normal with non-uniform scale (sx=0.25, sy=2.0) preserves unit slope without Y distortion.
        let g_layer = LayerEntryUniform {
            grime_affine: [0.25, 0.0, 0.0, 2.0],
            grime: [1.0, 1.0, 0.0, 0.0],
            ..LayerEntryUniform::default()
        };
        let gn = grime_normal(Vec3::new(0.5, 0.75, 1.0), &g_layer, false);
        assert!(
            (gn.y - 0.447_213_6).abs() < 1e-3,
            "expected isotropic normalized Y ~0.447, got {gn:?}"
        );

        // M5: Eye Mode 3 blends slots[2] (iris_n) into output normal.
        let mut eye_set = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                base_color: [1.0; 4],
                control: [3, 0, 0, LAYER_CONTROL_NO_BASE],
                ..LayerUniform::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        eye_set.uniform.layers[0].properties[2] = 1.0;
        eye_set.uniform.layers[2].affine = [0.0, 0.0, 1.0, 0.0];
        eye_set.uniform.layers[2].properties = [0.5, 1.0, 0.0, 1.0];
        eye_set.textures[1] = Some(solid_dds(4, 4, [60, 120, 220, 255], TextureRole::BaseColor));
        eye_set.textures[2] = Some(solid_dds(4, 4, [200, 128, 230, 255], TextureRole::Normal));
        let baked_eye = bake_material_layer_set_to_pbr(&eye_set, None, None, None, 4, 4, false);
        let en = baked_eye.normal_rgba.expect("eye normal");
        assert!(
            en[0] > 180,
            "expected iris_n tilted X preserved, got {:?}",
            &en[..4]
        );
    }
}
