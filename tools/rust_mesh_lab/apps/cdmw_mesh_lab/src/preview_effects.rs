//! Deterministic, bounded simulation of decoded preview effects.
use crate::preview_effect_lightning::{LightningMaterial, LightningParticle, LightningView};
use crate::preview_effect_ribbon::{
    RibbonGeometryParams, RibbonNode, append_arched_beam, append_ribbons,
};
use crate::preview_effect_spawn::{
    BirthSamples, Surface, half_precision, mesh_birth_rotation, preview_random_seed,
};
use cdmw_render_wgpu::{
    EffectBillboardInstance, EffectBlendMode, EffectLineVertex, EffectMeshInstance,
    EffectParticleMaterial,
};
use glam::{EulerRot, Mat4, Quat, Vec3};
use serde_json::Value;
use std::collections::HashMap;

fn vec3_value(value: Option<&Value>, fallback: Vec3) -> Vec3 {
    let Some(values) = value.and_then(Value::as_array) else {
        return fallback;
    };
    if values.len() < 3 {
        return fallback;
    }
    let result = Vec3::new(
        values[0].as_f64().unwrap_or(f64::from(fallback.x)) as f32,
        values[1].as_f64().unwrap_or(f64::from(fallback.y)) as f32,
        values[2].as_f64().unwrap_or(f64::from(fallback.z)) as f32,
    );
    if result.is_finite() { result } else { fallback }
}

fn value_pair(value: Option<&Value>, fallback: (f32, f32)) -> (f32, f32) {
    let Some(values) = value.and_then(Value::as_array) else {
        return fallback;
    };
    let first = values
        .first()
        .and_then(Value::as_f64)
        .map(|value| value as f32)
        .filter(|value| value.is_finite())
        .unwrap_or(fallback.0);
    let second = values
        .get(1)
        .and_then(Value::as_f64)
        .map(|value| value as f32)
        .filter(|value| value.is_finite())
        .unwrap_or(fallback.1);
    (first.min(second), first.max(second))
}

fn seed_unit(seed: f32) -> f32 {
    (seed.sin() * 43_758.547).fract().abs()
}

fn seed_signed(seed: f32) -> f32 {
    seed_unit(seed) * 2.0 - 1.0
}

fn curve_sample(value: Option<&Value>, progress: f32, fallback: f32) -> f32 {
    let Some(samples) = value
        .and_then(Value::as_array)
        .filter(|samples| !samples.is_empty())
    else {
        return fallback;
    };
    let scaled = progress.clamp(0.0, 1.0) * (samples.len().saturating_sub(1)) as f32;
    let lower = scaled.floor() as usize;
    let upper = (lower + 1).min(samples.len() - 1);
    let read = |index: usize| {
        samples[index]
            .as_f64()
            .map(|value| value as f32)
            .filter(|value| value.is_finite())
            .unwrap_or(fallback)
    };
    read(lower) + (read(upper) - read(lower)) * scaled.fract()
}

/// The Dyes studio's viewport-only display: the Layer Mask view's RGB channel
/// highlight (0 off, 1 RGB, 2/3/4 isolate R/G/B) and a test swatch per mask
/// channel (`dye_test_swatches`: three `[r, g, b]` sRGB triples or null).
pub(crate) fn dye_display(display: Option<&Value>) -> (u32, [Option<[f32; 3]>; 3]) {
    let highlight = display
        .and_then(|value| value.get("dye_mask_highlight"))
        .and_then(Value::as_u64)
        .map_or(0, |value| value.min(4) as u32);
    let swatches = display
        .and_then(|value| value.get("dye_test_swatches"))
        .and_then(Value::as_array);
    let swatch = |slot: usize| -> Option<[f32; 3]> {
        let values = swatches?.get(slot)?.as_array()?;
        if values.len() != 3 {
            return None;
        }
        let mut rgb = [0.0f32; 3];
        for (out, value) in rgb.iter_mut().zip(values) {
            *out = value.as_f64().filter(|v| v.is_finite())? as f32;
        }
        Some(rgb)
    };
    (highlight, [swatch(0), swatch(1), swatch(2)])
}

/// Visual Effects stage backdrops. Viewport-only clear colours: an additive
/// effect competes with what is behind it, so the stage offers darker rooms.
pub(crate) fn effect_backdrop_colour(name: &str) -> Option<&'static str> {
    match name.trim().to_ascii_lowercase().as_str() {
        "dark_arena" | "dark arena" | "arena" => Some("#0B0B10"),
        "dusk" => Some("#2B2233"),
        "night_torch" | "night torch" => Some("#07080D"),
        // Studio keeps the viewport's own colour.
        _ => None,
    }
}

/// Environment lighting multiplier for the chosen stage backdrop.
pub(crate) fn stage_env_scale(display: Option<&Value>) -> f32 {
    let name = display
        .and_then(|v| v.get("effect_backdrop"))
        .and_then(Value::as_str)
        .unwrap_or("studio");
    match name.trim().to_ascii_lowercase().as_str() {
        "dusk" => 0.45,
        "dark_arena" | "dark arena" | "arena" => 0.18,
        "night_torch" | "night torch" => 0.08,
        _ => 1.0,
    }
}

/// Transform delta applied by Stage Motion at `time` seconds (`static`, `idle_sway`, `weapon_swing`, `orbit_path`).
pub(crate) fn stage_motion_matrix(motion: &str, time: f32, extent: f32) -> Mat4 {
    let t = if time.is_finite() { time } else { 0.0 };
    let r = extent.abs().clamp(0.25, 4.0);
    match motion.trim().to_ascii_lowercase().as_str() {
        "idle_sway" => {
            let yaw = (t * 1.4).sin() * 0.08;
            let pitch = (t * 2.1).cos() * 0.05;
            let lift = (t * 2.8).sin() * 0.025 * r;
            Mat4::from_translation(Vec3::Y * lift)
                * Mat4::from_euler(EulerRot::YXZ, yaw, pitch, 0.0)
        }
        "weapon_swing" => {
            let yaw = (t * 2.2).sin() * 0.85;
            let pitch = (t * 4.4).cos() * 0.35;
            let roll = (t * 2.2).cos() * 0.30;
            let shift = Vec3::new((t * 2.2).sin() * 0.18 * r, (t * 4.4).sin() * 0.08 * r, 0.0);
            Mat4::from_translation(shift) * Mat4::from_euler(EulerRot::YXZ, yaw, pitch, roll)
        }
        "orbit_path" => {
            let angle = t * 1.8;
            let orbit_r = (r * 0.45).max(0.35);
            let pos = Vec3::new(
                angle.cos() * orbit_r,
                (t * 2.4).sin() * 0.10 * r,
                angle.sin() * orbit_r,
            );
            Mat4::from_translation(pos) * Mat4::from_rotation_y(-angle)
        }
        _ => Mat4::IDENTITY,
    }
}

/// Emitters the stage has muted: integers name a source emitter in the active
/// layer, `[layer, source]` pairs name one in any layer.
pub(crate) fn muted_emitters(display: Option<&Value>, active_layer: i64) -> Vec<(i64, i64)> {
    display
        .and_then(|value| value.get("effect_muted_emitters"))
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .take(512)
        .filter_map(|entry| match entry {
            Value::Number(number) => number.as_i64().map(|source| (active_layer, source)),
            Value::Array(pair) if pair.len() == 2 => Some((pair[0].as_i64()?, pair[1].as_i64()?)),
            _ => None,
        })
        .collect()
}

/// Cluster glowing billboard and GPU mesh particles into up to `max_lights` point lights.
pub(crate) fn emitter_point_lights(
    display: Option<&Value>,
    particles: &[EffectBillboardInstance],
    mesh_particles: &[EffectMeshInstance],
    framing_extent: f32,
    max_lights: usize,
) -> Vec<cdmw_render_wgpu::EffectPointLight> {
    let Some(settings) = display.and_then(|value| value.get("effect_emitter_light")) else {
        return Vec::new();
    };
    if !settings
        .get("enabled")
        .and_then(Value::as_bool)
        .unwrap_or(false)
    {
        return Vec::new();
    }
    let number = |key: &str, fallback: f32| {
        settings
            .get(key)
            .and_then(Value::as_f64)
            .map(|value| value as f32)
            .filter(|value| value.is_finite())
            .unwrap_or(fallback)
    };
    let extent = framing_extent.abs().max(0.01);
    let radius = number("radius", extent * 1.5).clamp(extent * 0.05, extent * 20.0);
    let intensity = number("intensity", 1.5).clamp(0.0, 16.0);
    let limit = max_lights.clamp(1, 4);
    let cluster_radius = (extent * 0.45).max(0.25);
    let cluster_r2 = cluster_radius * cluster_radius;

    #[derive(Default)]
    struct Cluster {
        weight: f32,
        pos_sum: Vec3,
        col_sum: Vec3,
    }
    let mut clusters: Vec<Cluster> = Vec::new();
    let mut push_sample = |pos: Vec3, rgb_in: [f32; 4]| {
        if !pos.is_finite() {
            return;
        }
        let rgb = Vec3::new(rgb_in[0], rgb_in[1], rgb_in[2]).max(Vec3::ZERO);
        let weight =
            (rgb.dot(Vec3::new(0.2126, 0.7152, 0.0722)) * rgb_in[3].max(0.0)).min(64.0);
        if !weight.is_finite() || weight <= 0.0 {
            return;
        }
        if limit == 1 {
            if clusters.is_empty() {
                clusters.push(Cluster::default());
            }
            let c = &mut clusters[0];
            c.weight += weight;
            c.pos_sum += pos * weight;
            c.col_sum += rgb * weight;
            return;
        }
        let mut best_idx = None;
        let mut best_d2 = cluster_r2;
        for (idx, c) in clusters.iter().enumerate() {
            let center = c.pos_sum / c.weight.max(1.0e-6);
            let d2 = center.distance_squared(pos);
            if d2 <= best_d2 {
                best_d2 = d2;
                best_idx = Some(idx);
            }
        }
        if let Some(idx) = best_idx {
            let c = &mut clusters[idx];
            c.weight += weight;
            c.pos_sum += pos * weight;
            c.col_sum += rgb * weight;
        } else if clusters.len() < limit {
            clusters.push(Cluster {
                weight,
                pos_sum: pos * weight,
                col_sum: rgb * weight,
            });
        } else if let Some((min_idx, min_c)) = clusters
            .iter()
            .enumerate()
            .min_by(|a, b| a.1.weight.total_cmp(&b.1.weight))
            && weight > min_c.weight
        {
            clusters[min_idx] = Cluster {
                weight,
                pos_sum: pos * weight,
                col_sum: rgb * weight,
            };
        }
    };

    for particle in particles
        .iter()
        .filter(|particle| particle.blend == EffectBlendMode::Additive)
    {
        push_sample(Vec3::from_array(particle.center), particle.colour);
    }
    for mesh in mesh_particles
        .iter()
        .filter(|m| m.blend == EffectBlendMode::Additive)
    {
        let pos = Vec3::new(
            mesh.particle.transform[3][0],
            mesh.particle.transform[3][1],
            mesh.particle.transform[3][2],
        );
        push_sample(pos, mesh.particle.colour);
    }
    clusters.sort_by(|a, b| b.weight.total_cmp(&a.weight));
    clusters
        .into_iter()
        .filter(|c| c.weight > 1.0e-6)
        .take(limit)
        .map(|c| {
            let mean = c.col_sum / c.weight;
            let peak = mean.max_element().max(1.0e-6);
            cdmw_render_wgpu::EffectPointLight {
                position: (c.pos_sum / c.weight).to_array(),
                radius,
                colour: (mean / peak).to_array(),
                intensity,
            }
        })
        .collect()
}

#[cfg(test)]
pub(crate) fn emitter_point_light(
    display: Option<&Value>,
    particles: &[EffectBillboardInstance],
    framing_extent: f32,
) -> Option<cdmw_render_wgpu::EffectPointLight> {
    emitter_point_lights(display, particles, &[], framing_extent, 1)
        .into_iter()
        .next()
}

/// The emitter's secondary `.paem` layer at one particle's age.
pub(crate) fn particle_material(
    emitter: &Value,
    age: f32,
    progress: f32,
) -> EffectParticleMaterial {
    let mut mat = EffectParticleMaterial::default();
    if let Some(uv) = emitter.get("uv_tiling_offset").and_then(Value::as_array)
        && uv.len() == 4
    {
        let parsed = [
            uv[0].as_f64().unwrap_or(1.0) as f32,
            uv[1].as_f64().unwrap_or(1.0) as f32,
            uv[2].as_f64().unwrap_or(0.0) as f32,
            uv[3].as_f64().unwrap_or(0.0) as f32,
        ];
        if parsed.iter().all(|v| v.is_finite()) {
            mat.uv_tiling_offset = parsed;
        }
    }
    if emitter.get("lit_smoke").and_then(Value::as_bool) == Some(true) {
        mat.lit_strength = 0.85;
    }
    if let Some(op_strength) = emitter.get("optical_flow_strength").and_then(Value::as_f64) {
        let s = op_strength as f32;
        if s.is_finite() && s >= 0.0 {
            mat.optical_flow_strength = s.clamp(0.0, 4.0);
        }
    }
    if let Some(tb) = emitter.get("temperature_brightness").and_then(Value::as_f64) {
        let b = tb as f32;
        if b.is_finite() && b >= 0.0 {
            mat.temperature_brightness = b.clamp(0.0, 16.0);
        }
    }
    if let Some(depth_off) = emitter.get("depth_offset").and_then(Value::as_f64) {
        let d = depth_off as f32;
        if d.is_finite() && d >= 0.0 {
            mat.depth_offset = d.clamp(0.0, 8.0);
        }
    }
    mat.depth_offset_is_temp = emitter
        .get("depth_offset_is_temp")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    mat.beam = emitter["kind"].as_str() == Some("beam");
    let Some(secondary) = emitter.get("secondary").filter(|value| value.is_object()) else {
        return mat;
    };
    let number = |key: &str| {
        secondary
            .get(key)
            .and_then(Value::as_f64)
            .map(|value| value as f32)
            .filter(|value| value.is_finite())
            .unwrap_or(0.0)
    };
    // A UV velocity, not a range: keep the authored axis order and signs.
    let scroll_axis = |axis: usize| {
        secondary
            .get("scroll")
            .and_then(Value::as_array)
            .and_then(|values| values.get(axis))
            .and_then(Value::as_f64)
            .map(|value| value as f32)
            .filter(|value| value.is_finite())
            .unwrap_or(0.0)
    };
    let (scroll_u, scroll_v) = (scroll_axis(0), scroll_axis(1));
    let age = if age.is_finite() { age.max(0.0) } else { 0.0 };
    let wrap = |value: f32| value.rem_euclid(1.0);
    // A number, or a curve over the particle's life (the shipped `_alphaTest` times
    // `_alphaTestSpline`, `_fresnelAlpha` times `_fresnelAlphaSpline`).
    let over_life = |key: &str| match secondary.get(key) {
        Some(Value::Array(_)) => curve_sample(secondary.get(key), progress, 0.0),
        Some(value) => value.as_f64().map_or(0.0, |v| v as f32),
        None => 0.0,
    };
    let dissolve = over_life("dissolve");
    let fresnel = over_life("fresnel_power");
    let distortion = over_life("distortion");
    mat.secondary_offset = [wrap(scroll_u * age), wrap(scroll_v * age)];
    mat.secondary_scale = number("scale").clamp(0.0, 64.0);
    mat.distortion = if distortion.is_finite() {
        distortion.clamp(-1.0, 1.0)
    } else {
        0.0
    };
    mat.dissolve = if dissolve.is_finite() {
        dissolve.clamp(0.0, 1.0)
    } else {
        0.0
    };
    mat.dissolve_edge = number("dissolve_edge").clamp(0.0, 1.0);
    mat.fresnel_power = if fresnel.is_finite() {
        fresnel.clamp(-16.0, 16.0)
    } else {
        0.0
    };
    // The shipped alpha test cuts the sprite's own coverage, not a noise field.
    mat.dissolve_by_coverage =
        secondary.get("dissolve_source").and_then(Value::as_str) == Some("alpha_test");
    mat.mask_fourpack = secondary["mask_fourpack"].as_bool().unwrap_or(false);
    if let Some(offset) = secondary.get("mask_offset").and_then(Value::as_array)
        && offset.len() >= 2
    {
        mat.mask_offset = [
            offset[0].as_f64().unwrap_or(0.0) as f32,
            offset[1].as_f64().unwrap_or(0.0) as f32,
        ];
    }
    if let Some(scale) = secondary.get("mask_scale").and_then(Value::as_array)
        && scale.len() >= 2
    {
        mat.mask_scale = [
            scale[0].as_f64().unwrap_or(1.0) as f32,
            scale[1].as_f64().unwrap_or(1.0) as f32,
        ];
    }
    if let Some(exp_v) = secondary.get("emissive_exponent").and_then(Value::as_f64) {
        let e = exp_v as f32;
        if e.is_finite() && e > 0.0 {
            mat.emissive_exponent = e.clamp(0.05, 16.0);
        }
    }
    if let Some(fe) = secondary.get("fresnel_emissive").and_then(Value::as_f64) {
        let f = fe as f32;
        if f.is_finite() && f >= 0.0 {
            mat.fresnel_emissive = f.clamp(0.0, 16.0);
        }
    }
    if let Some(bias) = secondary.get("depth_bias_alpha").and_then(Value::as_f64) {
        let b = bias as f32;
        if b.is_finite() && b > 0.0 {
            mat.soft_depth_bias = b.clamp(0.001, 200.0);
        }
    }
    mat
}

fn scene_distortion_at(emitter: &Value, progress: f32) -> f32 {
    let Some(secondary) = emitter.get("secondary").filter(|v| v.is_object()) else {
        return 0.0;
    };
    let val = match secondary.get("scene_distortion") {
        Some(Value::Array(_)) => curve_sample(secondary.get("scene_distortion"), progress, 0.0),
        Some(v) => v.as_f64().map_or(0.0, |x| x as f32),
        None => 0.0,
    };
    if val.is_finite() && val > 1.0e-4 {
        val.clamp(0.0, 4.0)
    } else {
        0.0
    }
}

fn color_curve_sample(value: Option<&Value>, progress: f32) -> Vec3 {
    let Some(samples) = value
        .and_then(Value::as_array)
        .filter(|samples| !samples.is_empty())
    else {
        return Vec3::ONE;
    };
    let scaled = progress.clamp(0.0, 1.0) * (samples.len().saturating_sub(1)) as f32;
    let lower = scaled.floor() as usize;
    let upper = (lower + 1).min(samples.len() - 1);
    vec3_value(samples.get(lower), Vec3::ONE)
        .lerp(vec3_value(samples.get(upper), Vec3::ONE), scaled.fract())
        .max(Vec3::ZERO)
}

fn nit_hdr_gain(emitter: &Value) -> f32 {
    let pre = vec3_value(emitter.get("precomputed_emissive"), Vec3::ZERO).max(Vec3::ZERO);
    let nits = emitter
        .get("emissive_preset_nits")
        .and_then(Value::as_f64)
        .map(|v| v as f32)
        .filter(|v| v.is_finite())
        .unwrap_or(0.0)
        .max(0.0);
    let raw_energy = pre.max_element().max(nits);
    if raw_energy <= 1.0e-4 {
        return 1.0;
    }
    (1.0 + (1.0 + raw_energy / 350.0).ln() * 1.15).clamp(1.0, 12.0)
}

fn effect_billboard_colour(
    emitter: &Value,
    progress: f32,
    alpha: f32,
    brightness: f32,
) -> [f32; 4] {
    let is_additive = emitter
        .get("blend")
        .and_then(Value::as_str)
        .is_some_and(|b| b.eq_ignore_ascii_case("additive"));
    let nits = emitter
        .get("emissive_preset_nits")
        .and_then(Value::as_f64)
        .map(|v| v as f32)
        .filter(|v| v.is_finite())
        .unwrap_or(0.0)
        .max(0.0);
    let hdr_gain = if is_additive {
        nit_hdr_gain(emitter)
    } else {
        1.0
    };
    let has_temp_lut = emitter
        .get("temperature_lut")
        .and_then(Value::as_array)
        .is_some_and(|arr| !arr.is_empty());
    let colour = if has_temp_lut {
        // The fragment shader multiplies by the 128-stop temperature LUT and
        // `temperature_brightness`; keep vertex chromaticity neutral here.
        let scalar = if nits > 1.0 {
            (nits / 95.0).clamp(4.0, 48.0) * brightness.max(0.05).powf(0.35)
        } else {
            brightness.max(0.0) * hdr_gain
        };
        Vec3::splat(scalar).clamp(Vec3::ZERO, Vec3::splat(64.0))
    } else {
        let life_colour = if emitter.get("color_over_life").is_some() {
            color_curve_sample(emitter.get("color_over_life"), progress)
        } else {
            vec3_value(emitter.get("emissive_color"), Vec3::ONE)
        };
        let pre = vec3_value(emitter.get("precomputed_emissive"), Vec3::ZERO).max(Vec3::ZERO);
        let pre_max = pre.max_element();
        let pre_min = pre.min_element();
        let life_max = life_colour.max_element().max(1.0e-5);
        let life_min = life_colour.min_element();
        let achromatic_curve = life_min / life_max > 0.92 && pre_min / pre_max < 0.75;
        let quantized_tiny_curve =
            life_max < 0.02 && life_min <= 1.0e-5 && pre_min / pre_max > 0.01;
        let base_colour = if is_additive
            && pre_max > 1.0e-3
            && (achromatic_curve || quantized_tiny_curve)
        {
            (pre / pre_max) * life_max
        } else {
            life_colour
        };
        let scale = if is_additive && nits > 1.0 {
            (nits / 12.0).max(1.0)
        } else {
            hdr_gain
        };
        let raw = (base_colour * (brightness.max(0.0) * scale)).max(Vec3::ZERO);
        let peak = raw.max_element();
        // Chromaticity-preserving soft knee prevents channel clipping from desaturating bright arcs to white.
        if peak > 16.0 {
            let target = (16.0 + (peak - 16.0).ln_1p() * 2.5).min(32.0);
            raw * (target / peak)
        } else {
            raw
        }
    };
    [colour.x, colour.y, colour.z, alpha.clamp(0.0, 1.0)]
}

pub(crate) fn push_effect_line(
    lines: &mut Vec<EffectLineVertex>,
    start: Vec3,
    end: Vec3,
    colour: [f32; 4],
) {
    lines.extend_from_slice(&[
        EffectLineVertex {
            position: start.to_array(),
            colour,
        },
        EffectLineVertex {
            position: end.to_array(),
            colour,
        },
    ]);
}

fn volume_transform_matrix(emitter: &Value) -> Option<Mat4> {
    let values = emitter
        .get("spawn_volume_transform")
        .and_then(Value::as_array)?;
    if values.len() != 16 {
        return None;
    }
    let mut cols = [0.0_f32; 16];
    for (out, item) in cols.iter_mut().zip(values) {
        let v = item.as_f64()? as f32;
        if !v.is_finite() {
            return None;
        }
        *out = v;
    }
    Some(Mat4::from_cols_array(&cols))
}

fn fold_spawn_axes(emitter: &Value, mut v: Vec3) -> Vec3 {
    let axes = emitter["spawn_volume_abs_axis"].as_u64().unwrap_or(0);
    for axis in 0..3 {
        if axes & (1 << axis) != 0 {
            v[axis] = v[axis].abs();
        }
    }
    v
}

fn sphere_direction(seed: f32) -> Vec3 {
    let y = seed_signed(seed + 1.37);
    let theta = seed_unit(seed + 4.11) * std::f32::consts::TAU;
    let radial = (1.0 - y * y).max(0.0).sqrt();
    Vec3::new(radial * theta.cos(), y, radial * theta.sin())
}

fn effect_spawn_position(emitter: &Value, volume: Mat4, seed: f32) -> Vec3 {
    let spawn_type = emitter["spawn_volume_type"].as_u64();
    if spawn_type == Some(0) {
        // Explicit point mode must not keep an inherited surface point cloud.
        return volume.w_axis.truncate();
    }
    if let Some(kind @ 1..=8) = spawn_type {
        let values = emitter.get("spawn_volume_data").and_then(Value::as_array);
        let read_at = |i: usize| -> f32 {
            values
                .and_then(|arr| arr.get(i))
                .and_then(Value::as_f64)
                .map(|v| v as f32)
                .filter(|v| v.is_finite())
                .unwrap_or(0.0)
                .abs()
        };
        let (d0, d1, d2) = (read_at(0), read_at(1), read_at(2));
        if matches!(kind, 7 | 8) || (values.is_some_and(|v| v.len() >= 3) && (d0 > 1.0e-6 || d1 > 1.0e-6 || d2 > 1.0e-6)) {
            let tau = std::f32::consts::TAU;
            let local = match kind {
                // 1: Box half-extents (x, y, z)
                1 => Vec3::new(
                    seed_signed(seed + 1.37) * d0,
                    seed_signed(seed + 4.11) * d1,
                    seed_signed(seed + 7.93) * d2,
                ),
                // Sample uniformly by volume. Equal radii describe a shell.
                2 => {
                    let inner = d1.min(d0).powi(3);
                    let radius = (inner + (d0.powi(3) - inner) * seed_unit(seed + 7.93)).cbrt();
                    sphere_direction(seed) * radius
                }
                // 3: Cylinder / ring (radius=d0, height=d1, inner=d2)
                3 => {
                    let outer = d0.max(1.0e-4);
                    let inner = d2.clamp(0.0, outer);
                    let theta = seed_unit(seed + 4.11) * tau;
                    let radius = (inner * inner
                        + (outer * outer - inner * inner) * seed_unit(seed + 7.93))
                    .sqrt();
                    let y = seed_signed(seed + 1.37) * (d1 * 0.5);
                    Vec3::new(radius * theta.cos(), y, radius * theta.sin())
                }
                // 4: BlackSpace Cylinder / annulus (`d0` = outer radius, `d1` = inner radius, `d2` = height)
                4 => {
                    let outer = d0.max(1.0e-4);
                    let inner = d1.min(outer);
                    let theta = seed_unit(seed + 4.11) * tau;
                    let radius = (inner * inner
                        + (outer * outer - inner * inner) * seed_unit(seed + 7.93))
                    .sqrt();
                    let y = seed_signed(seed + 1.37) * (d2 * 0.5);
                    Vec3::new(radius * theta.cos(), y, radius * theta.sin())
                }
                // 7 | 8: Radial disk / ring emitter around local origin
                7 | 8 => {
                    let outer = if d0 > 1.0e-6 { d0.clamp(0.02, 2.0) } else { 0.05 };
                    let radius = outer * seed_unit(seed + 7.93).sqrt();
                    let theta = seed_unit(seed + 4.11) * tau;
                    Vec3::new(radius * theta.cos(), 0.0, radius * theta.sin())
                }
                _ => Vec3::ZERO,
            };
            let local = fold_spawn_axes(emitter, local);
            return volume.transform_point3(local);
        }
    }
    if emitter.get("spawn").and_then(Value::as_str) == Some("points")
        && let Some(points) = emitter.get("points").and_then(Value::as_array)
        && !points.is_empty()
    {
        let index = (seed_unit(seed) * points.len() as f32).floor() as usize % points.len();
        return vec3_value(points.get(index), Vec3::ZERO);
    }
    let spread = vec3_value(emitter.get("spread"), Vec3::ZERO).abs();
    let offset = Vec3::new(
        seed_signed(seed + 1.37) * spread.x,
        seed_signed(seed + 4.11) * spread.y,
        seed_signed(seed + 7.93) * spread.z,
    );
    // A zero-size volume can still be translated away from the effect origin.
    volume.transform_point3(offset)
}

fn initial_particle_velocity(
    emitter: &Value,
    volume: Mat4,
    origin: Vec3,
    surface_normal: Option<Vec3>,
    seed: f32,
) -> Vec3 {
    let speed = effect_range(emitter.get("velocity"), seed + 11.1, Vec3::ZERO);
    // Types 2/3 are approximated as normal/radial speeds. A per-axis
    // Cartesian interpretation sends every spark to the same octant.
    // Legacy manifests and explicitly directional emitters keep XYZ velocity.
    let mode = emitter["velocity_type"].as_u64();
    if speed == Vec3::ZERO || !matches!(mode, Some(2 | 3)) {
        return speed;
    }
    if mode == Some(2)
        && let Some(normal) = surface_normal
    {
        return normal * speed;
    }
    let radial = origin - volume.w_axis.truncate();
    let direction = radial.try_normalize().unwrap_or_else(|| {
        let fallback = fold_spawn_axes(emitter, sphere_direction(seed));
        volume.transform_vector3(fallback).normalize_or(fallback)
    });
    direction * speed
}

fn effect_force(emitter: &Value, seed: f32) -> Vec3 {
    // Standard GPUParticleUpdateCS treats the authored force range as
    // acceleration. Mass affects external forces, not this range.
    let Some(values) = emitter.get("force").and_then(Value::as_array) else {
        return Vec3::ZERO;
    };
    let low = vec3_value(values.first(), Vec3::ZERO);
    let high = vec3_value(values.get(1), low);
    Vec3::new(
        low.x + (high.x - low.x) * seed_unit(seed + 2.03),
        low.y + (high.y - low.y) * seed_unit(seed + 5.17),
        low.z + (high.z - low.z) * seed_unit(seed + 8.29),
    )
}

pub(crate) fn particle_kinematics(
    origin: Vec3,
    initial_velocity: Vec3,
    acceleration: Vec3,
    damping: f32,
    age: f32,
) -> (Vec3, Vec3) {
    if damping > 1.0e-5 {
        let terminal_velocity = acceleration / damping;
        let attenuation = (-damping * age).exp();
        let transient = initial_velocity - terminal_velocity;
        let velocity = terminal_velocity + transient * attenuation;
        let position =
            origin + terminal_velocity * age + transient * ((1.0 - attenuation) / damping);
        (position, velocity)
    } else {
        let velocity = initial_velocity + acceleration * age;
        let position = origin + initial_velocity * age + acceleration * (0.5 * age * age);
        (position, velocity)
    }
}

fn logical_sequence_grid(emitter: &Value) -> (u32, u32) {
    let values = emitter
        .get("logical_sequence")
        .or_else(|| emitter.get("sequence"))
        .and_then(Value::as_array);
    let cols = values
        .and_then(|items| items.first())
        .and_then(Value::as_u64)
        .unwrap_or(1)
        .clamp(1, 64) as u32;
    let rows = values
        .and_then(|items| items.get(1))
        .and_then(Value::as_u64)
        .unwrap_or(1)
        .clamp(1, 64) as u32;
    (cols, rows)
}

fn flipbook_progress(
    emitter: &Value,
    age: f32,
    life: f32,
    progress: f32,
    continuous: bool,
    sequence_play_speed: Option<f32>,
) -> f32 {
    if continuous {
        let (cols, rows) = logical_sequence_grid(emitter);
        let cell_count = cols * rows;
        // Infinite-life ribbons/sprites advance across their full flipbook at up to 30 FPS
        // base rate instead of replaying a 128-cell atlas in a short particle lifetime.
        let effective_cycle = life.max(cell_count as f32 / 30.0).max(0.01);
        let rate = sequence_play_speed.unwrap_or(1.0);
        return (age.max(0.0) * rate / effective_cycle).fract();
    }
    // Keep the cycle number until we know whether the next frame may wrap.
    progress.clamp(0.0, 1.0) * sequence_play_speed.unwrap_or(1.0)
}

fn effect_sequence_frames(
    emitter: &Value,
    progress: f32,
    finite_cycles: Option<f32>,
) -> ([f32; 4], [f32; 4], f32, bool) {
    let (logical_cols, logical_rows) = logical_sequence_grid(emitter);
    let is_fourpack = emitter.get("texture_channels").and_then(Value::as_u64) == Some(4)
        && (logical_cols > 1 || logical_rows > 1);
    let cell_count = logical_cols.saturating_mul(logical_rows).max(1);
    if cell_count <= 1 {
        return ([0., 0., 1., 1.], [0.0; 4], 0.0, false);
    }
    let first = (emitter["initial_sequence_index"].as_u64().unwrap_or(0) % u64::from(cell_count)) as f32;
    // A looping emitter may spawn one-shot particles. Do not crossfade a
    // dissipating puff back into its ignition frame just before it dies.
    let count = cell_count as f32;
    let position = if let Some(rate) = finite_cycles {
        let cycles = rate.ceil().max(1.0);
        let frames = cycles * count - first;
        first + (progress * frames / cycles).min(frames - 1.0)
    } else {
        first + progress * count
    };
    let frame_a = position.floor() as u32 % cell_count;
    let frame_b = position.ceil() as u32 % cell_count;
    let frame_blend = position.fract();
    let uv_rect = effect_sequence_uv(emitter, frame_a, logical_cols);
    (
        uv_rect,
        [
            logical_cols as f32,
            logical_rows as f32,
            frame_a as f32,
            frame_b as f32,
        ],
        frame_blend,
        is_fourpack,
    )
}

fn effect_sequence_uv(emitter: &Value, logical_frame: u32, logical_cols: u32) -> [f32; 4] {
    let values = emitter.get("sequence").and_then(Value::as_array);
    let columns = values
        .and_then(|items| items.first())
        .and_then(Value::as_u64)
        .unwrap_or(1)
        .clamp(1, 64) as u32;
    let rows = values
        .and_then(|items| items.get(1))
        .and_then(Value::as_u64)
        .unwrap_or(1)
        .clamp(1, 64) as u32;
    // Packed sequences reuse each physical cell once per RGBA quadrant.
    let column = (logical_frame % logical_cols) % columns;
    let row = (logical_frame / logical_cols) % rows;
    [
        column as f32 / columns as f32,
        row as f32 / rows as f32,
        1.0 / columns as f32,
        1.0 / rows as f32,
    ]
}

#[cfg(test)]
#[allow(clippy::too_many_arguments)]
pub(crate) fn effect_emitter_billboards(
    emitter: &Value,
    emitter_index: usize,
    time: f32,
    minimum_radius: f32,
    texture_index: usize,
    model_matrix: Mat4,
    camera_right: Vec3,
    camera_up: Vec3,
    camera_forward: Vec3,
) -> Vec<EffectBillboardInstance> {
    effect_emitter_billboards_with_limit(
        emitter,
        emitter_index,
        time,
        minimum_radius,
        texture_index,
        model_matrix,
        camera_right,
        camera_up,
        camera_forward,
        256,
        LightningView {
            eye: Vec3::Z * 5.,
            vertical_fov: 45_f32.to_radians(),
            height: 512.,
        },
        None,
    )
}

#[cfg(test)]
pub(crate) fn effect_emitter_billboards_with_limit(
    emitter: &Value,
    emitter_index: usize,
    time: f32,
    minimum_radius: f32,
    texture_index: usize,
    model_matrix: Mat4,
    camera_right: Vec3,
    camera_up: Vec3,
    camera_forward: Vec3,
    particle_limit: usize,
    lightning_view: LightningView,
    spawn_surface: Option<(&Surface, bool)>,
) -> Vec<EffectBillboardInstance> {
    effect_emitter_particles(
        emitter,
        emitter_index,
        time,
        minimum_radius,
        texture_index,
        model_matrix,
        camera_right,
        camera_up,
        camera_forward,
        particle_limit,
        lightning_view,
        spawn_surface,
        None,
    )
    .billboards
}

#[derive(Clone, Copy)]
pub(crate) struct CarrierAnchor {
    pub position: Vec3,
    pub velocity: Vec3,
    _age: f32,
}

// Source indices restart at zero in every effect layer.
type CarrierAnchors = HashMap<(i64, i64), Vec<CarrierAnchor>>;

pub(crate) fn effect_layer(value: &Value) -> i64 {
    value
        .get("layer_index")
        .and_then(Value::as_i64)
        .unwrap_or(0)
}

pub(crate) struct EffectSimContext<'a> {
    pub overlay: Option<&'a Value>,
    pub carriers: &'a CarrierAnchors,
    pub motion_transform_at: &'a dyn Fn(f32) -> Mat4,
    pub world_time: f32,
    pub base_matrix: Mat4,
    #[allow(dead_code)]
    pub editable_matrix: Mat4,
}

fn identity_motion(_time: f32) -> Mat4 {
    Mat4::IDENTITY
}

impl<'a> Default for EffectSimContext<'a> {
    fn default() -> Self {
        Self {
            overlay: None,
            carriers: empty_carriers(),
            motion_transform_at: &identity_motion,
            world_time: 0.0,
            base_matrix: Mat4::IDENTITY,
            editable_matrix: Mat4::IDENTITY,
        }
    }
}

fn empty_carriers() -> &'static CarrierAnchors {
    static EMPTY: std::sync::OnceLock<CarrierAnchors> = std::sync::OnceLock::new();
    EMPTY.get_or_init(HashMap::new)
}

fn sample_vector_field(field: &Value, local_pos: Vec3, scale: Vec3) -> Option<Vec3> {
    let dims = field.get("dimensions")?.as_array()?;
    if dims.len() < 3 {
        return None;
    }
    let nx = usize::try_from(dims[0].as_u64()?).ok()?.max(1);
    let ny = usize::try_from(dims[1].as_u64()?).ok()?.max(1);
    let nz = usize::try_from(dims[2].as_u64()?).ok()?.max(1);
    let vectors = field.get("vectors")?.as_array()?;
    if vectors.len() < nx * ny * nz * 3 {
        return None;
    }
    let safe_scale = Vec3::new(
        if scale.x.abs() > 1e-4 { scale.x } else { 1.0 },
        if scale.y.abs() > 1e-4 { scale.y } else { 1.0 },
        if scale.z.abs() > 1e-4 { scale.z } else { 1.0 },
    );
    let uvw = (local_pos / safe_scale + Vec3::splat(0.5)).clamp(Vec3::ZERO, Vec3::ONE);
    let gx = uvw.x * (nx - 1) as f32;
    let gy = uvw.y * (ny - 1) as f32;
    let gz = uvw.z * (nz - 1) as f32;
    let x0 = (gx.floor() as usize).min(nx - 1);
    let y0 = (gy.floor() as usize).min(ny - 1);
    let z0 = (gz.floor() as usize).min(nz - 1);
    let x1 = (x0 + 1).min(nx - 1);
    let y1 = (y0 + 1).min(ny - 1);
    let z1 = (z0 + 1).min(nz - 1);
    let fx = gx - x0 as f32;
    let fy = gy - y0 as f32;
    let fz = gz - z0 as f32;
    let at = |x: usize, y: usize, z: usize| -> Vec3 {
        let base = ((z * ny + y) * nx + x) * 3;
        Vec3::new(
            vectors[base].as_f64().unwrap_or(0.0) as f32,
            vectors[base + 1].as_f64().unwrap_or(0.0) as f32,
            vectors[base + 2].as_f64().unwrap_or(0.0) as f32,
        )
    };
    let c00 = at(x0, y0, z0).lerp(at(x1, y0, z0), fx);
    let c10 = at(x0, y1, z0).lerp(at(x1, y1, z0), fx);
    let c01 = at(x0, y0, z1).lerp(at(x1, y0, z1), fx);
    let c11 = at(x0, y1, z1).lerp(at(x1, y1, z1), fx);
    let c0 = c00.lerp(c10, fy);
    let c1 = c01.lerp(c11, fy);
    Some(c0.lerp(c1, fz))
}

fn integrate_vector_field(
    emitter: &Value,
    overlay: Option<&Value>,
    pos: Vec3,
    vel: Vec3,
    age: f32,
) -> (Vec3, Vec3) {
    let Some(vf_desc) = emitter.get("vector_field").filter(|v| v.is_object()) else {
        return (pos, vel);
    };
    let Some(path) = vf_desc.get("path").and_then(Value::as_str) else {
        return (pos, vel);
    };
    let Some(field) = overlay
        .and_then(|o| o.get("vector_fields"))
        .and_then(|map| map.get(path))
    else {
        return (pos, vel);
    };
    let strength = vf_desc
        .get("strength")
        .and_then(Value::as_f64)
        .or_else(|| vf_desc.get("strength_max").and_then(Value::as_f64))
        .unwrap_or(0.0) as f32;
    if !strength.is_finite() || strength.abs() <= 1.0e-5 || age <= 0.0 {
        return (pos, vel);
    }
    let scale = vec3_value(vf_desc.get("scale"), Vec3::ONE);
    let center = vec3_value(vf_desc.get("position"), Vec3::ZERO);
    let tightness = vf_desc
        .get("tightness")
        .and_then(Value::as_f64)
        .unwrap_or(0.5) as f32;
    let steps = 4usize;
    let dt = age / steps as f32;
    let mut p = pos;
    let mut v = vel;
    for _ in 0..steps {
        if let Some(dir) = sample_vector_field(field, p - center, scale) {
            let target_v = dir * strength;
            let next_v = v.lerp(target_v, (tightness.clamp(0.0, 1.0) * dt * 4.0).clamp(0.0, 1.0))
                + dir * (strength * dt * 0.5);
            // `limited_particle_kinematics` already integrated base velocity; add only vector-field delta.
            p += (next_v - v) * dt;
            v = next_v;
        }
    }
    (p, v)
}

fn sample_spline_track(
    emitter: &Value,
    overlay: Option<&Value>,
    progress: f32,
    age: f32,
    slot: u32,
) -> Option<(Vec3, Vec3)> {
    let sp = emitter.get("spline_track").filter(|v| v.is_object())?;
    let path = sp.get("path").and_then(Value::as_str)?;
    let samples = overlay
        .and_then(|o| o.get("spline_tracks"))
        .and_then(|m| m.get(path))
        .and_then(|t| t.get("samples"))
        .and_then(Value::as_array)?;
    if samples.is_empty() {
        return None;
    }
    let move_type = sp.get("move_type").and_then(Value::as_u64).unwrap_or(0);
    let speed = sp.get("speed").and_then(Value::as_f64).unwrap_or(1.0) as f32;
    let u = match move_type {
        2 => (age * speed.max(0.05)).fract(),
        3 => ((slot as f32 * 0.137).fract() + age * speed * 0.25).fract(),
        _ => progress.clamp(0.0, 1.0),
    };
    let max_idx = samples.len() - 1;
    let scaled = u * max_idx as f32;
    let i0 = (scaled.floor() as usize).min(max_idx);
    let i1 = (i0 + 1).min(max_idx);
    let frac = scaled - i0 as f32;
    let p0 = vec3_value(samples.get(i0), Vec3::ZERO);
    let p1 = vec3_value(samples.get(i1), p0);
    let pos = p0.lerp(p1, frac);
    let tangent = if i1 > i0 {
        (p1 - p0).normalize_or(Vec3::Y)
    } else if i0 > 0 {
        (p0 - vec3_value(samples.get(i0 - 1), p0)).normalize_or(Vec3::Y)
    } else {
        Vec3::Y
    };
    Some((pos, tangent))
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn collect_carrier_anchors(
    overlay: Option<&Value>,
    time: f32,
    matrix_for: &dyn Fn(&Value) -> Mat4,
    camera_right: Vec3,
    camera_up: Vec3,
    camera_forward: Vec3,
    lightning_view: LightningView,
    motion_transform_at: &dyn Fn(f32) -> Mat4,
) -> CarrierAnchors {
    let mut map = CarrierAnchors::new();
    let Some(overlay_val) = overlay else {
        return map;
    };
    let Some(links) = overlay_val
        .get("sub_emitter_links")
        .and_then(Value::as_array)
    else {
        return map;
    };
    if links.is_empty() {
        return map;
    }
    let ctx = EffectSimContext {
        overlay: Some(overlay_val),
        carriers: empty_carriers(),
        motion_transform_at,
        world_time: time,
        ..EffectSimContext::default()
    };
    let mut run_carrier = |source_idx: i64, emitter: &Value| {
        let key = (effect_layer(emitter), source_idx);
        if map.contains_key(&key) {
            return;
        }
        let emission = effect_emitter_particles_with_context(
            emitter,
            source_idx.max(0) as usize,
            time,
            0.005,
            0,
            matrix_for(emitter),
            camera_right,
            camera_up,
            camera_forward,
            64,
            lightning_view,
            None,
            None,
            &ctx,
        );
        if !emission.carrier_anchors.is_empty() {
            map.insert(key, emission.carrier_anchors);
        }
    };
    if let Some(carriers) = overlay_val.get("carriers").and_then(Value::as_array) {
        for c in carriers {
            if let Some(idx) = c.get("source_index").and_then(Value::as_i64) {
                run_carrier(idx, c);
            }
        }
    }
    if let Some(emitters) = overlay_val.get("emitters").and_then(Value::as_array) {
        for e in emitters {
            if let Some(idx) = e.get("source_index").and_then(Value::as_i64)
                && links.iter().any(|link| {
                    effect_layer(link) == effect_layer(e)
                        && link.get("parent_source_index").and_then(Value::as_i64) == Some(idx)
                })
            {
                run_carrier(idx, e);
            }
        }
    }
    map
}

#[derive(Default)]
pub(crate) struct EffectEmission {
    pub billboards: Vec<EffectBillboardInstance>,
    pub meshes: Vec<cdmw_render_wgpu::EffectMeshInstance>,
    pub carrier_anchors: Vec<CarrierAnchor>,
}

#[cfg(test)]
#[allow(clippy::too_many_arguments)]
pub(crate) fn effect_emitter_particles(
    emitter: &Value,
    emitter_index: usize,
    time: f32,
    minimum_radius: f32,
    texture_index: usize,
    model_matrix: Mat4,
    camera_right: Vec3,
    camera_up: Vec3,
    camera_forward: Vec3,
    particle_limit: usize,
    lightning_view: LightningView,
    spawn_surface: Option<(&Surface, bool)>,
    mesh_index: Option<usize>,
) -> EffectEmission {
    let ctx = EffectSimContext {
        world_time: time,
        ..EffectSimContext::default()
    };
    effect_emitter_particles_with_context(
        emitter,
        emitter_index,
        time,
        minimum_radius,
        texture_index,
        model_matrix,
        camera_right,
        camera_up,
        camera_forward,
        particle_limit,
        lightning_view,
        spawn_surface,
        mesh_index,
        &ctx,
    )
}

#[allow(clippy::too_many_arguments, clippy::too_many_lines)]
pub(crate) fn effect_emitter_particles_with_context(
    emitter: &Value,
    emitter_index: usize,
    time: f32,
    minimum_radius: f32,
    texture_index: usize,
    model_matrix: Mat4,
    camera_right: Vec3,
    camera_up: Vec3,
    camera_forward: Vec3,
    particle_limit: usize,
    lightning_view: LightningView,
    spawn_surface: Option<(&Surface, bool)>,
    mesh_index: Option<usize>,
    ctx: &EffectSimContext<'_>,
) -> EffectEmission {
    let max_particles_per_emitter = particle_limit.clamp(64, 2048);
    let surface_spawn = matches!(emitter["spawn_volume_type"].as_u64(), Some(5 | 6));
    if surface_spawn && spawn_surface.is_none() {
        return EffectEmission::default();
    }
    let kind = emitter
        .get("kind")
        .and_then(Value::as_str)
        .unwrap_or("billboard");
    let native_surface_birth = surface_spawn && kind == "mesh";
    let native_seed = preview_random_seed(emitter, emitter_index);
    let faces = if kind == "mesh" {
        emitter
            .get("particle_faces")
            .and_then(Value::as_array)
            .map_or(0, Vec::len)
    } else {
        1
    };
    let max_faces = if mesh_index.is_some() { 131_072 } else { 8192 };
    // Never substitute crosses or sprites for unavailable mesh geometry. A
    // complete shipped lightning pack must fit even at the lowest quality.
    if faces == 0 || faces > max_faces {
        return EffectEmission::default();
    }
    let max_instances_per_emitter = if mesh_index.is_some() {
        usize::MAX
    } else {
        (max_particles_per_emitter * 8).max(faces)
    };
    let simulation_speed = emitter
        .get("simulation_speed")
        .and_then(Value::as_f64)
        .map(|value| value as f32)
        .filter(|value| value.is_finite())
        .unwrap_or(1.0)
        .clamp(0.0, 20.0);
    let (delay_low, delay_high) = value_pair(emitter.get("start_delay"), (0.0, 0.0));
    let particle_delay_span = if native_surface_birth {
        (delay_high - delay_low).max(0.)
    } else {
        0.
    };
    let delay = if native_surface_birth {
        delay_low
    } else {
        delay_low + (delay_high - delay_low) * seed_unit(emitter_index as f32 + 17.3)
    };
    let simulation_time = time.max(0.0) * simulation_speed - delay.max(0.0);
    if simulation_time < 0.0 || emitter.get("burst").and_then(Value::as_u64) == Some(0) {
        return EffectEmission::default();
    }
    let burst = emitter
        .get("burst")
        .and_then(Value::as_u64)
        .and_then(|value| usize::try_from(value).ok())
        .unwrap_or(1)
        .clamp(
            1,
            if surface_spawn || mesh_index.is_some() {
                10000
            } else {
                max_particles_per_emitter.max(64)
            },
        );
    let authored_maximum = emitter
        .get("max_particles")
        .and_then(Value::as_u64)
        .and_then(|value| usize::try_from(value).ok())
        .unwrap_or(burst)
        .clamp(1, 10000);
    let maximum = authored_maximum.min(max_particles_per_emitter);
    let bursts_per_second = emitter
        .get("bursts_per_second")
        .and_then(Value::as_f64)
        .map(|value| value as f32)
        .filter(|value| value.is_finite())
        .unwrap_or(1.0)
        .clamp(0.0, 120.0);
    let interval = if bursts_per_second > 0.0 {
        bursts_per_second.recip()
    } else {
        f32::MAX
    };
    let (life_low, life_high) = value_pair(emitter.get("life"), (1.0, 1.0));
    let longest_life = life_high.clamp(0.01, 120.0);
    let infinite_life = emitter
        .get("infinite_life")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let repeat_curves = emitter
        .get("repeat_curves")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let looping = emitter.get("loop").and_then(Value::as_bool).unwrap_or(true);
    let spawn_time = emitter
        .get("spawn_time")
        .and_then(Value::as_f64)
        .map(|value| value as f32)
        .filter(|value| value.is_finite())
        .unwrap_or(0.0)
        .max(0.0);
    let plays = emitter
        .get("loop_count")
        .and_then(Value::as_i64)
        .unwrap_or(1)
        .clamp(1, 1000);
    let spawn_time = spawn_time * plays as f32;
    let last_birth = if looping {
        simulation_time
    } else {
        simulation_time.min(spawn_time)
    };
    // A short puff that fills its pool before any particle can expire keeps
    // the first births. Re-sampling it resets one-particle flipbooks to frame zero.
    let fill_once = infinite_life
        || (!looping && spawn_time < life_low && authored_maximum <= max_particles_per_emitter);
    let minimum_burst = emitter
        .get("burst_min")
        .and_then(Value::as_u64)
        .unwrap_or(burst as u64)
        .min(burst as u64) as usize;
    let mut newest_burst = (last_birth / interval).floor() as i64;
    let burst_history = if fill_once {
        // A variable burst can leave slots free. Include enough history to
        // fill them, even if the first burst happens to be empty.
        let limit = if native_surface_birth {
            authored_maximum.div_ceil(burst)
        } else if minimum_burst > 0 {
            maximum.div_ceil(minimum_burst)
        } else {
            max_particles_per_emitter
        };
        newest_burst = newest_burst.min(limit as i64 - 1);
        newest_burst as usize + 1
    } else {
        (((longest_life + particle_delay_span) / interval).ceil() as usize + 1)
            .min(max_particles_per_emitter)
    };
    let damping = emitter
        .get("damping")
        .and_then(Value::as_f64)
        .map(|value| value as f32)
        .filter(|value| value.is_finite())
        .unwrap_or(0.0)
        .clamp(0.0, 100.0);
    let speed_limit = emitter
        .get("speed_limit")
        .and_then(Value::as_f64)
        .map(|value| value as f32)
        .filter(|value| value.is_finite())
        .unwrap_or(0.0)
        .max(0.0);
    let (rotation_low, rotation_high) = value_pair(emitter.get("rotation"), (0.0, 0.0));
    let alignment_mode = emitter
        .get("alignment_mode")
        .and_then(Value::as_u64)
        .unwrap_or(1);
    let use_local_space = emitter
        .get("use_local_space")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let spawn_normal_alignment = emitter
        .get("spawn_normal_alignment")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let sequence_play_speed = emitter
        .get("sequence_play_speed")
        .and_then(Value::as_f64)
        .map(|v| v as f32)
        .filter(|v| v.is_finite() && *v > 1.0e-4);
    let finite_cycles = (!infinite_life).then_some(sequence_play_speed.unwrap_or(1.0));
    let gpu_rendering_flags = emitter
        .get("gpu_rendering_flags")
        .and_then(Value::as_u64)
        .unwrap_or(0);
    let segment_count = emitter
        .get("segment_count")
        .and_then(Value::as_u64)
        .unwrap_or(1)
        .clamp(1, 16) as usize;
    let average_distance = vec3_value(emitter.get("particle_average_distance"), Vec3::ZERO);
    let source_index = emitter.get("source_index").and_then(Value::as_i64);
    let carrier_link = source_index.and_then(|cid| {
        let layer = effect_layer(emitter);
        ctx.overlay
            .and_then(|o| o.get("sub_emitter_links"))
            .and_then(Value::as_array)
            .and_then(|links| {
                links.iter().find_map(|link| {
                    if effect_layer(link) == layer
                        && link.get("child_source_index").and_then(Value::as_i64) == Some(cid)
                    {
                        let parent_idx = link.get("parent_source_index").and_then(Value::as_i64)?;
                        let anchors = ctx.carriers.get(&(layer, parent_idx))?;
                        if anchors.is_empty() {
                            return None;
                        }
                        let inherit_vel = link
                            .get("inherit_velocity")
                            .and_then(Value::as_f64)
                            .unwrap_or(0.0) as f32;
                        Some((anchors, inherit_vel))
                    } else {
                        None
                    }
                })
            })
    });
    let velocity_stretch = emitter
        .get("velocity_stretch")
        .and_then(Value::as_f64)
        .map(|value| value as f32)
        .filter(|value| value.is_finite())
        .unwrap_or(0.0)
        .clamp(0.0, 20.0);
    let brightness = emitter
        .get("brightness")
        .and_then(Value::as_f64)
        .map(|value| value as f32)
        .filter(|value| value.is_finite())
        .unwrap_or(1.0)
        .max(0.0);
    let blend_name = emitter
        .get("blend")
        .and_then(Value::as_str)
        .unwrap_or("alpha");
    let blend = if blend_name.eq_ignore_ascii_case("additive") {
        EffectBlendMode::Additive
    } else {
        EffectBlendMode::Alpha
    };
    let current_motion = (ctx.motion_transform_at)(ctx.world_time);
    let local_model = current_motion * model_matrix;
    let base_tilts_y = ctx.base_matrix.determinant().abs() > 1.0e-6
        && ctx
            .base_matrix
            .transform_vector3(Vec3::Y)
            .normalize_or(Vec3::Y)
            .dot(Vec3::Y)
            < 0.98;
    let base_inv = if base_tilts_y {
        ctx.base_matrix.inverse()
    } else {
        Mat4::IDENTITY
    };
    let upright_particles = !surface_spawn && matches!(kind, "billboard" | "ribbon");
    let upright_local_model = if upright_particles && base_tilts_y {
        local_model * base_inv
    } else {
        local_model
    };
    let force_type = emitter
        .get("force_type")
        .and_then(Value::as_u64)
        .unwrap_or(0);
    let gravity = emitter["gravity"]
        .as_f64()
        .map(|v| v as f32)
        .filter(|v| v.is_finite())
        .unwrap_or(0.);
    let uniform_scale = emitter["use_uniform_scale_random"].as_bool().unwrap_or(true);
    let external_force = emitter
        .get("external_force")
        .and_then(Value::as_f64)
        .map(|v| v as f32)
        .filter(|v| v.is_finite())
        .unwrap_or(0.0)
        .max(0.0);
    let scene_scale = (upright_local_model.transform_vector3(Vec3::X).length()
        + upright_local_model.transform_vector3(Vec3::Y).length()
        + upright_local_model.transform_vector3(Vec3::Z).length())
        / 3.0;
    let scene_scale = scene_scale.max(1.0e-6);
    let lightning = LightningMaterial::read(emitter);
    let mut instances = Vec::new();
    let mut mesh_instances = Vec::new();
    let mut ribbon_nodes = Vec::new();
    let mut carrier_anchors = Vec::new();
    let volume = volume_transform_matrix(emitter).unwrap_or(Mat4::IDENTITY);
    let anchored_infinite_ribbon = kind == "ribbon" && infinite_life && !surface_spawn;
    if anchored_infinite_ribbon {
        let node_count = burst.clamp(2, 64);
        let sim_base_model = if upright_particles && base_tilts_y {
            model_matrix * base_inv
        } else {
            model_matrix
        };
        let base_offset = volume.w_axis.truncate();
        let step_len = if average_distance.length() > 1.0e-4 {
            average_distance.length()
        } else {
            0.055
        } * scene_scale;
        let total_h = step_len * (node_count - 1) as f32;
        let sample_acc = effect_force(emitter, emitter_index as f32);
        let up_dir = if force_type == 1 || base_tilts_y || sample_acc.y > 0.05 {
            Vec3::Y
        } else {
            upright_local_model
                .transform_vector3(average_distance.normalize_or(Vec3::Y))
                .normalize_or(Vec3::Y)
        };
        let ref_axis = if up_dir.y.abs() < 0.9 {
            Vec3::Y
        } else {
            Vec3::X
        };
        let side_a = up_dir.cross(ref_axis).normalize_or(Vec3::X);
        let side_b = up_dir.cross(side_a).normalize_or(Vec3::Z);
        let rep_life = ((life_low + life_high) * 0.5).max(0.1);
        let scales = emitter.get("scale").and_then(Value::as_array);
        let scale_low = vec3_value(scales.and_then(|v| v.first()), Vec3::splat(0.45)).abs();
        let scale_high = vec3_value(scales.and_then(|v| v.get(1)), scale_low).abs();
        let base_scale = (scale_low + scale_high) * 0.5;
        let has_scale_axes = emitter
            .get("scale_axes_over_life")
            .and_then(Value::as_array)
            .is_some_and(|v| !v.is_empty());
        for i in 0..node_count {
            let u = i as f32 / (node_count - 1) as f32;
            let lag_t = (ctx.world_time - u * (longest_life * 0.22).min(0.35)).max(0.0);
            let node_motion = (ctx.motion_transform_at)(lag_t);
            let anchor_world = (node_motion * sim_base_model).transform_point3(base_offset);
            let phase = ctx.world_time * simulation_speed * 2.8 - u * 3.0 + emitter_index as f32 * 1.9;
            let sway_amp = total_h * 0.032 * u * u;
            let sway =
                (side_a * phase.sin() + side_b * (phase * 0.77 + 1.1).cos()) * sway_amp;
            let pos = anchor_world + up_dir * (step_len * i as f32) + sway;
            if carrier_anchors.len() < 64 {
                carrier_anchors.push(CarrierAnchor {
                    position: pos,
                    velocity: up_dir * step_len,
                    _age: u * rep_life,
                });
            }
            let alpha = curve_sample(emitter.get("alpha_over_life"), u, 1.0).clamp(0.0, 1.0);
            let scale_curve = curve_sample(emitter.get("scale_over_life"), u, 1.0).max(0.0);
            let axes_curve = if has_scale_axes {
                color_curve_sample(emitter.get("scale_axes_over_life"), u)
            } else {
                Vec3::splat(scale_curve)
            };
            let size = base_scale * axes_curve;
            let colour = effect_billboard_colour(emitter, u, alpha, brightness);
            let material = particle_material(emitter, ctx.world_time, u);
            ribbon_nodes.push(RibbonNode {
                position: pos,
                radius: (size.x.max(size.y) * scene_scale).max(minimum_radius),
                colour,
                spawn_group: 0,
                age: ctx.world_time,
                material,
            });
        }
        let rep_seq_progress = flipbook_progress(
            emitter,
            simulation_time,
            rep_life,
            0.0,
            true,
            sequence_play_speed,
        );
        let (ribbon_uv_rect, ribbon_seq_info, ribbon_frame_blend, ribbon_fourpack) =
            effect_sequence_frames(emitter, rep_seq_progress, None);
        let (ribbon_channel, ribbon_fourpack) = resolve_texture_channel(
            emitter,
            texture_index,
            ribbon_fourpack,
            emitter_index as f32 * 173.17 + 37.1,
            false,
        );
        let is_flipbook = ribbon_seq_info[0] > 1.5
            || ribbon_seq_info[1] > 1.5
            || ribbon_uv_rect[2] < 0.999
            || ribbon_uv_rect[3] < 0.999;
        let params = RibbonGeometryParams {
            texture_index,
            texture_channel: ribbon_channel,
            blend,
            uv_rect: ribbon_uv_rect,
            sequence_info: ribbon_seq_info,
            fourpack_quad: ribbon_fourpack,
            triangle_flipbook: is_flipbook,
            frame_blend: ribbon_frame_blend,
            gpu_rendering_flags,
            segment_count,
            average_distance,
            camera_forward,
            camera_right,
            camera_up,
            model_matrix: upright_local_model,
            max_instances: max_instances_per_emitter,
            flipbook_vertical: is_flipbook,
        };
        append_ribbons(&mut instances, &ribbon_nodes, params);
        return EffectEmission {
            billboards: instances,
            meshes: mesh_instances,
            carrier_anchors,
        };
    }
    let mut emitted = 0usize;
    let live_burst = |history: usize| -> Option<(i64, f32)> {
        let burst_index = newest_burst - history as i64;
        if burst_index < 0 {
            return None;
        }
        let birth = burst_index as f32 * interval;
        if !looping
            && ((spawn_time <= 0.0 && burst_index > 0) || (spawn_time > 0.0 && birth > spawn_time))
        {
            return None;
        }
        let age = simulation_time - birth;
        (age >= 0.0 && (fill_once || age <= longest_life + particle_delay_span))
            .then_some((burst_index, age))
    };
    let burst_count = |index: i64| {
        let range = burst - minimum_burst;
        if range == 0 {
            return burst;
        }
        let random = seed_unit(emitter_index as f32 * 173.17 + index as f32 * 19.91);
        minimum_burst + ((random * (range + 1) as f32) as usize).min(range)
    };
    let candidates = if surface_spawn || fill_once {
        0
    } else {
        (0..burst_history)
            .filter_map(live_burst)
            .map(|(index, _)| burst_count(index))
            .sum::<usize>()
    };
    // Thin actual births, never empty slots between variable-sized bursts.
    // Use integer arithmetic so a pool of one always gets a sample.
    let mut rank = None;
    let mut free_slots = maximum;
    'bursts: for history in (0..burst_history).rev() {
        if free_slots == 0 {
            break;
        }
        let Some((burst_index, age)) = live_burst(history) else {
            continue;
        };
        let mut actual_burst = burst_count(burst_index);
        if fill_once && !native_surface_birth {
            actual_burst = actual_burst.min(free_slots);
            free_slots -= actual_burst;
            if age > longest_life && !infinite_life {
                continue;
            }
        }
        for particle in 0..actual_burst {
            if emitted >= maximum || instances.len() >= max_instances_per_emitter {
                break 'bursts;
            }
            if faces > max_instances_per_emitter.saturating_sub(instances.len()) {
                break 'bursts;
            }
            let seed =
                emitter_index as f32 * 173.17 + burst_index as f32 * 19.91 + particle as f32 * 7.13;
            let slot = (burst_index as u32)
                .wrapping_mul(burst as u32)
                .wrapping_add(particle as u32);
            if native_surface_birth && infinite_life && slot as usize >= authored_maximum {
                break 'bursts;
            }
            let birth_samples =
                native_surface_birth.then(|| BirthSamples::new(emitter, slot, native_seed));
            if candidates > maximum {
                let order = rank.get_or_insert(u64::from(slot) % candidates as u64);
                let keep = (*order * maximum as u64) % (candidates as u64) < maximum as u64;
                *order += 1;
                if !keep {
                    continue;
                }
            }
            let life = (life_low
                + (life_high - life_low)
                    * birth_samples
                        .as_ref()
                        .map_or_else(|| seed_unit(seed + 3.73), |v| v.life))
            .clamp(0.01, 120.0);
            let life = if native_surface_birth {
                half_precision(life)
            } else {
                life
            };
            let age = age
                - birth_samples
                    .as_ref()
                    .map_or(0., |v| v.delay * particle_delay_span);
            if age < 0. || (!infinite_life && age > life) {
                continue;
            }
            let progress = if infinite_life && repeat_curves {
                (age / life).fract()
            } else {
                (age / life).clamp(0.0, 1.0)
            };
            let material = particle_material(emitter, age, progress);
            let birth_world_time =
                (ctx.world_time - age / simulation_speed.max(0.01)).max(0.0);
            let base_particle_model = if use_local_space {
                local_model
            } else {
                (ctx.motion_transform_at)(birth_world_time) * model_matrix
            };
            let particle_model = if upright_particles && base_tilts_y {
                base_particle_model * base_inv
            } else {
                base_particle_model
            };
            let (origin, surface_scale, local_normal) = if surface_spawn {
                let (surface, world_space) = spawn_surface.expect("surface admitted above");
                let Some(sample) = surface.sample(
                    emitter,
                    particle_model,
                    world_space,
                    slot,
                    native_seed,
                    birth_samples.as_ref(),
                ) else {
                    continue;
                };
                (sample.position, sample.scale, Some(sample.normal))
            } else {
                (effect_spawn_position(emitter, volume, seed), 1., None)
            };
            let spawn_normal = local_normal.map(|n| particle_model.transform_vector3(n).normalize_or(Vec3::Y));
            let mut acceleration = effect_force(emitter, seed);
            let world_force = force_type == 1 && !surface_spawn;
            if (world_force || gravity != 0.) && particle_model.determinant().abs() > 1.0e-6 {
                let inverse = particle_model.inverse();
                if world_force {
                    acceleration = inverse.transform_vector3(acceleration);
                }
                // Gravity stays vertical when the item (or the effect layer) turns.
                acceleration -= inverse.transform_vector3(Vec3::Y).normalize_or(Vec3::Y) * gravity;
            }
            let initial_velocity =
                initial_particle_velocity(emitter, volume, origin, local_normal, seed);
            let held = infinite_life && !repeat_curves && age > life;
            let sim_age = if held { life } else { age };
            let (local_center, mut velocity) = limited_particle_kinematics(
                origin,
                initial_velocity,
                acceleration,
                damping,
                sim_age,
                speed_limit,
            );
            let (local_center, next_vel) =
                integrate_vector_field(emitter, ctx.overlay, local_center, velocity, sim_age);
            velocity = if held { Vec3::ZERO } else { next_vel };
            let turbulence = emitter
                .get("turbulence")
                .or_else(|| emitter.get("curl_strength"))
                .and_then(Value::as_f64)
                .map(|v| v as f32)
                .filter(|v| v.is_finite())
                .unwrap_or(0.0)
                .max(0.0);
            let curl_base = if turbulence > 1.0e-5 {
                turbulence.max(external_force.clamp(0.0, 5.0) * 0.035)
            } else if external_force > 1.0e-5 {
                external_force.clamp(0.0, 5.0) * 0.035
            } else {
                0.0
            };
            let mut local_center =
                if !held && !surface_spawn && curl_base > 1.0e-5 && age > 0.0 {
                    let amp = curl_base * (age / life.max(0.05)).clamp(0.0, 1.5);
                    local_center
                        + Vec3::new(
                            (age * 2.1 + seed * 1.7).sin()
                                + 0.5 * (age * 1.1 + seed * 4.1).cos(),
                            (age * 1.7 + seed * 2.9).cos() * 0.65,
                            (age * 2.4 + seed * 3.3).cos()
                                + 0.5 * (age * 1.3 + seed * 5.3).sin(),
                        ) * amp
                } else {
                    local_center
                };
            let mut spline_tangent = None;
            if let Some((sp_offset, sp_tan)) =
                sample_spline_track(emitter, ctx.overlay, progress, sim_age, slot)
            {
                local_center += sp_offset;
                spline_tangent = Some(particle_model.transform_vector3(sp_tan).normalize_or(Vec3::Y));
            }
            let (mut center, world_velocity) = if let Some((anchors, inherit_vel)) = carrier_link {
                let anchor = anchors[slot as usize % anchors.len()];
                let world_off = particle_model.transform_vector3(local_center);
                let base_vel = particle_model.transform_vector3(velocity);
                (
                    anchor.position + world_off + anchor.velocity * (sim_age * inherit_vel),
                    base_vel + anchor.velocity * inherit_vel,
                )
            } else {
                (
                    particle_model.transform_point3(local_center),
                    particle_model.transform_vector3(velocity),
                )
            };
            if carrier_anchors.len() < 64 {
                carrier_anchors.push(CarrierAnchor {
                    position: center,
                    velocity: world_velocity,
                    _age: age,
                });
            }
            let alpha = curve_sample(emitter.get("alpha_over_life"), progress, 1.0).clamp(0.0, 1.0);
            if alpha <= 0.001 {
                continue;
            }
            let scale_curve = curve_sample(emitter.get("scale_over_life"), progress, 1.0).max(0.0);
            let axes_curve = if emitter
                .get("scale_axes_over_life")
                .and_then(Value::as_array)
                .is_some_and(|v| !v.is_empty())
            {
                color_curve_sample(emitter.get("scale_axes_over_life"), progress)
            } else {
                Vec3::splat(scale_curve)
            };
            let scales = emitter.get("scale").and_then(Value::as_array);
            let scale_low = vec3_value(scales.and_then(|v| v.first()), Vec3::splat(0.04)).abs();
            let scale_high = vec3_value(scales.and_then(|v| v.get(1)), scale_low).abs();
            let scale_sample = if let Some(samples) = &birth_samples {
                samples.scale
            } else if uniform_scale {
                Vec3::splat(seed_unit(seed + 0.91))
            } else {
                Vec3::new(seed_unit(seed + 0.91), seed_unit(seed + 2.71), seed_unit(seed + 6.37))
            };
            let initial_scale = (scale_low + (scale_high - scale_low) * scale_sample) * surface_scale;
            let size = if native_surface_birth {
                Vec3::from_array(initial_scale.to_array().map(half_precision)) * axes_curve
            } else {
                initial_scale * axes_curve
            };
            if size.x <= 1.0e-6 || size.y <= 1.0e-6 || (mesh_index.is_some() && size.z <= 1.0e-6) {
                continue;
            }
            let radius = size.max_element();
            let colour = effect_billboard_colour(emitter, progress, alpha, brightness);
            let sequence_progress = flipbook_progress(
                emitter, age, life, progress, infinite_life && !repeat_curves, sequence_play_speed,
            );
            let (uv_rect, sequence_info, frame_blend, fourpack_quad) =
                effect_sequence_frames(emitter, sequence_progress, finite_cycles);
            let is_mesh_untextured = kind == "mesh"
                && emitter
                    .get("texture")
                    .and_then(Value::as_str)
                    .is_none_or(str::is_empty);
            let (texture_channel, fourpack_quad) = resolve_texture_channel(
                emitter,
                texture_index,
                fourpack_quad,
                seed + 37.1,
                is_mesh_untextured,
            );
            if kind == "mesh"
                && emitter
                    .get("particle_faces")
                    .and_then(Value::as_array)
                    .is_some_and(|v| !v.is_empty())
            {
                let angles = if let Some(samples) = &birth_samples {
                    let low = vec3_value(emitter["rotation_3d"].get(0), Vec3::ZERO)
                        * (std::f32::consts::PI / 180.0);
                    let high = vec3_value(emitter["rotation_3d"].get(1), Vec3::ZERO)
                        * (std::f32::consts::PI / 180.0);
                    Vec3::from_array(
                        (low + (high - low) * samples.rotation)
                            .to_array()
                            .map(half_precision),
                    )
                } else {
                    effect_range(emitter.get("rotation_3d"), seed + 23.3, Vec3::ZERO)
                        * (std::f32::consts::PI / 180.0)
                };
                let base_rot = if native_surface_birth {
                    mesh_birth_rotation(angles)
                } else {
                    Quat::from_euler(EulerRot::XYZ, angles.x, angles.y, angles.z)
                };
                let align_quat = if spawn_normal_alignment
                    && let Some(n) = spawn_normal
                {
                    let local_n = particle_model.inverse().transform_vector3(n).normalize_or(Vec3::Y);
                    Quat::from_rotation_arc(Vec3::Y, local_n)
                } else if let Some(tan) = spline_tangent {
                    let local_t = particle_model
                        .inverse()
                        .transform_vector3(tan)
                        .normalize_or(Vec3::Y);
                    Quat::from_rotation_arc(Vec3::Y, local_t)
                } else {
                    Quat::IDENTITY
                };
                let rotation = align_quat * base_rot;
                let transform = particle_model
                    * Mat4::from_scale_rotation_translation(size, rotation, local_center)
                    * Mat4::from_translation(vec3_value(emitter.get("pivot_offset"), Vec3::ZERO));
                if let Some(mesh_index) = mesh_index {
                    let mat_pair = material.gpu_with_flags(false, false, 0);
                    let mat_ext = material.gpu_extended();
                    let extra2_flags = material.gpu_frame_flags(fourpack_quad);
                    mesh_instances.push(cdmw_render_wgpu::EffectMeshInstance {
                        mesh_index,
                        texture_index,
                        blend,
                        depth: (center - lightning_view.eye).dot(camera_forward),
                        particle: cdmw_render_wgpu::EffectMeshParticle {
                            transform: transform.to_cols_array_2d(),
                            colour,
                            scale_age: [size.x, size.y, size.z, progress],
                            seed: [slot, 0, 0, 0],
                            parent_scale: [
                                particle_model.x_axis.length(),
                                particle_model.y_axis.length(),
                                particle_model.z_axis.length(),
                                0.,
                            ],
                            parent_origin: particle_model.w_axis.to_array(),
                            material: mat_pair.0,
                            material_extra: mat_pair.1,
                            material_mask: mat_ext.0,
                            material_shading: mat_ext.1,
                            material_uv: mat_ext.2,
                            sprite_options: [texture_channel as f32, frame_blend, 1.0, 1.0],
                            uv_rect,
                            sequence_info,
                            material_extra2: [
                                material.optical_flow_strength,
                                material.temperature_brightness,
                                material.depth_offset,
                                extra2_flags as f32,
                            ],
                        },
                    });
                } else {
                    append_particle_mesh(
                        &mut instances,
                        emitter,
                        transform,
                        colour,
                        texture_index,
                        texture_channel,
                        blend,
                        material,
                        max_instances_per_emitter,
                        lightning.as_ref().map(|material| {
                            (
                                material,
                                LightningParticle {
                                    age: progress,
                                    seed: slot,
                                    scale: size,
                                    parent: particle_model,
                                    transform,
                                    view: lightning_view,
                                },
                            )
                        }),
                    );
                }
            } else if kind == "ribbon" {
                ribbon_nodes.push(RibbonNode {
                    position: center,
                    radius: (size.x.max(size.y) * scene_scale).max(minimum_radius),
                    colour,
                    spawn_group: burst_index.max(0) as u32,
                    age,
                    material,
                });
            } else if kind == "beam" {
                let local_axis =
                    vec3_value(emitter.get("beam_axis"), Vec3::Y).normalize_or(Vec3::Y);
                let length = emitter
                    .get("beam_length")
                    .and_then(Value::as_f64)
                    .map(|value| value as f32)
                    .filter(|value| value.is_finite())
                    .unwrap_or(0.0)
                    .abs()
                    .max(radius * 2.0);
                let width = emitter
                    .get("beam_width")
                    .and_then(Value::as_f64)
                    .map(|value| value as f32)
                    .filter(|value| value.is_finite())
                    .unwrap_or(radius)
                    .abs()
                    .max(minimum_radius * 0.5);
                let jitter = emitter
                    .get("beam_jitter")
                    .and_then(Value::as_f64)
                    .map(|value| value as f32)
                    .filter(|value| value.is_finite())
                    .unwrap_or(0.0)
                    .abs();
                let beam_curve_height = emitter
                    .get("beam_curve_height")
                    .and_then(Value::as_f64)
                    .map(|value| value as f32)
                    .filter(|value| value.is_finite())
                    .unwrap_or(0.0)
                    .max(0.0);
                let beam_curve_power = emitter
                    .get("beam_curve_power")
                    .and_then(Value::as_f64)
                    .map(|value| value as f32)
                    .filter(|value| value.is_finite())
                    .unwrap_or(1.0)
                    .clamp(0.1, 4.0);
                let scale_ref = scale_high.x.max(scale_high.y).max(1.0e-4);
                let width_scale = (size.x.max(size.y) / scale_ref).clamp(0.05, 1.5);
                let effective_width = (width * width_scale * scene_scale).max(minimum_radius * 0.5);
                let (beam_origin, beam_delta, beam_arch) = if surface_spawn
                    && beam_curve_height > 1.0e-4
                    && let Some(normal) = spawn_normal
                {
                    let ref_v = if normal.y.abs() < 0.9 { Vec3::Y } else { Vec3::X };
                    let t0 = normal.cross(ref_v).normalize_or(Vec3::X);
                    let t1 = normal.cross(t0).normalize_or(Vec3::Z);
                    let angle = seed_unit(seed + 41.3) * std::f32::consts::TAU;
                    let tangent = (t0 * angle.cos() + t1 * angle.sin()).normalize_or(t0);
                    let span = length * (0.75 + 0.5 * seed_unit(seed + 53.7)) * scene_scale;
                    let arch = normal
                        * (beam_curve_height * (0.75 + 0.5 * seed_unit(seed + 67.1)) * scene_scale);
                    (center - tangent * (span * 0.5), tangent * span, arch)
                } else {
                    (
                        center,
                        particle_model.transform_vector3(local_axis * length),
                        Vec3::ZERO,
                    )
                };
                let is_flipbook = sequence_info[0] > 1.5
                    || sequence_info[1] > 1.5
                    || uv_rect[2] < 0.999
                    || uv_rect[3] < 0.999;
                let params = RibbonGeometryParams {
                    texture_index,
                    texture_channel,
                    blend,
                    uv_rect,
                    sequence_info,
                    fourpack_quad,
                    triangle_flipbook: is_flipbook,
                    frame_blend,
                    gpu_rendering_flags,
                    segment_count,
                    average_distance,
                    camera_forward,
                    camera_right,
                    camera_up,
                    model_matrix: particle_model,
                    max_instances: max_instances_per_emitter,
                    flipbook_vertical: true,
                };
                append_arched_beam(
                    &mut instances,
                    beam_origin,
                    beam_delta,
                    beam_arch,
                    beam_curve_power,
                    effective_width,
                    jitter,
                    seed,
                    colour,
                    material,
                    params,
                );
                if blend == EffectBlendMode::Additive
                    && !(is_flipbook && texture_index != 0)
                    && instances.len() < max_instances_per_emitter
                {
                    let hot_colour = [
                        (colour[0] * 1.65).min(64.0),
                        (colour[1] * 1.65).min(64.0),
                        (colour[2] * 1.65).min(64.0),
                        colour[3],
                    ];
                    append_arched_beam(
                        &mut instances,
                        beam_origin,
                        beam_delta,
                        beam_arch,
                        beam_curve_power,
                        effective_width * 0.42,
                        jitter,
                        seed,
                        hot_colour,
                        material,
                        params,
                    );
                }
            } else {
                let angle = (rotation_low
                    + (rotation_high - rotation_low) * seed_unit(seed + 23.3))
                .to_radians();
                let is_decal = kind == "decal";
                let (mut right_axis, mut up_axis) = if is_decal {
                    let n = spawn_normal.unwrap_or(Vec3::Y);
                    center += n * 0.004;
                    let ref_dir = if n.y.abs() < 0.9 { Vec3::Y } else { Vec3::Z };
                    let r = n.cross(ref_dir).normalize_or(Vec3::X) * scene_scale;
                    let u = r.cross(n).normalize_or(Vec3::Z) * scene_scale;
                    (
                        r * angle.cos() + u * angle.sin(),
                        -r * angle.sin() + u * angle.cos(),
                    )
                } else if alignment_mode == 0 {
                    let angles = effect_range(
                        emitter.get("rotation_3d"),
                        seed + 23.3,
                        Vec3::new(0.0, 0.0, angle.to_degrees()),
                    ) * (std::f32::consts::PI / 180.0);
                    let rotation = Quat::from_euler(EulerRot::XYZ, angles.x, angles.y, angles.z);
                    let r = particle_model.transform_vector3(rotation * Vec3::X);
                    let u = particle_model.transform_vector3(rotation * Vec3::Y);
                    if spawn_normal_alignment
                        && let Some(n) = spawn_normal
                    {
                        let q = Quat::from_rotation_arc(
                            u.cross(r).normalize_or(Vec3::Z),
                            n,
                        );
                        (q * r, q * u)
                    } else {
                        (r, u)
                    }
                } else if alignment_mode == 5 {
                    let u = Vec3::Y * scene_scale;
                    let r = camera_forward
                        .cross(Vec3::Y)
                        .normalize_or(camera_right)
                        * scene_scale;
                    (r, u)
                } else if alignment_mode == 6 {
                    (
                        particle_model.transform_vector3(Vec3::X),
                        particle_model.transform_vector3(Vec3::Z),
                    )
                } else if alignment_mode == 7 {
                    let dir = spline_tangent
                        .or(spawn_normal)
                        .unwrap_or_else(|| world_velocity.normalize_or(Vec3::Y));
                    let u = dir.normalize_or(Vec3::Y) * scene_scale;
                    let r = dir.cross(camera_forward).normalize_or(camera_right) * scene_scale;
                    (r, u)
                } else {
                    (
                        (camera_right * angle.cos() + camera_up * angle.sin()) * scene_scale,
                        (-camera_right * angle.sin() + camera_up * angle.cos()) * scene_scale,
                    )
                };
                let projected_velocity =
                    world_velocity - camera_forward * world_velocity.dot(camera_forward);
                let stretch = 1.0 + projected_velocity.length() * velocity_stretch;
                if (alignment_mode == 3 || ((alignment_mode == 1 || alignment_mode == 4) && velocity_stretch > 0.0))
                    && projected_velocity.length_squared() > 1.0e-8
                {
                    let up_direction = projected_velocity.normalize();
                    right_axis = up_direction
                        .cross(camera_forward)
                        .normalize_or(right_axis.normalize_or(camera_right))
                        * scene_scale;
                    up_axis = up_direction * scene_scale;
                }
                let final_right = (right_axis * size.x * 0.5).to_array();
                let final_up = (up_axis * size.y * stretch.clamp(1.0, 20.0) * 0.5).to_array();
                let distortion_only = emitter
                    .get("distortion_only")
                    .and_then(Value::as_bool)
                    .unwrap_or(false);
                if !distortion_only {
                    instances.push(EffectBillboardInstance {
                        center: center.to_array(),
                        axis_right: final_right,
                        axis_up: final_up,
                        colour,
                        uv_rect,
                        texture_channel,
                        frame_blend,
                        triangle_uvs: None,
                        texture_index,
                        blend,
                        depth: 0.0,
                        material,
                        sequence_info,
                        fourpack_quad,
                        triangle_flipbook: false,
                    });
                }
                let scene_dist = scene_distortion_at(emitter, progress);
                let dist_strength = if distortion_only {
                    scene_dist.max(0.25)
                } else {
                    scene_dist
                };
                if dist_strength > 1.0e-4 && instances.len() < max_instances_per_emitter {
                    let mut dist_mat = material;
                    dist_mat.distortion = dist_strength;
                    instances.push(EffectBillboardInstance {
                        center: center.to_array(),
                        axis_right: final_right,
                        axis_up: final_up,
                        colour: [1.0, 1.0, 1.0, alpha],
                        uv_rect,
                        texture_channel,
                        frame_blend,
                        triangle_uvs: None,
                        texture_index,
                        blend: EffectBlendMode::Distortion,
                        depth: 0.0,
                        material: dist_mat,
                        sequence_info,
                        fourpack_quad,
                        triangle_flipbook: false,
                    });
                }
            }
            emitted += 1;
        }
    }
    if kind == "ribbon" && !ribbon_nodes.is_empty() {
        let rep_age = ribbon_nodes.first().map_or(0.0, |node| node.age);
        let rep_life = ((life_low + life_high) * 0.5).max(0.01);
        let rep_seq_progress = flipbook_progress(
            emitter,
            rep_age,
            rep_life,
            (rep_age / rep_life).clamp(0.0, 1.0),
            infinite_life && !repeat_curves,
            sequence_play_speed,
        );
        let (ribbon_uv_rect, ribbon_seq_info, ribbon_frame_blend, ribbon_fourpack) =
            effect_sequence_frames(emitter, rep_seq_progress, finite_cycles);
        let (ribbon_channel, ribbon_fourpack) = resolve_texture_channel(
            emitter,
            texture_index,
            ribbon_fourpack,
            emitter_index as f32 * 173.17 + 37.1,
            false,
        );
        let is_flipbook = ribbon_seq_info[0] > 1.5
            || ribbon_seq_info[1] > 1.5
            || ribbon_uv_rect[2] < 0.999
            || ribbon_uv_rect[3] < 0.999;
        let params = RibbonGeometryParams {
            texture_index,
            texture_channel: ribbon_channel,
            blend,
            uv_rect: ribbon_uv_rect,
            sequence_info: ribbon_seq_info,
            fourpack_quad: ribbon_fourpack,
            triangle_flipbook: is_flipbook,
            frame_blend: ribbon_frame_blend,
            gpu_rendering_flags,
            segment_count,
            average_distance,
            camera_forward,
            camera_right,
            camera_up,
            model_matrix: upright_local_model,
            max_instances: max_instances_per_emitter,
            flipbook_vertical: is_flipbook,
        };
        append_ribbons(&mut instances, &ribbon_nodes, params);
    }
    EffectEmission {
        billboards: instances,
        meshes: mesh_instances,
        carrier_anchors,
    }
}

fn resolve_texture_channel(
    emitter: &Value,
    texture_index: usize,
    fourpack_quad: bool,
    seed: f32,
    is_mesh_untextured: bool,
) -> (i32, bool) {
    if is_mesh_untextured {
        (-2, false)
    } else if texture_index == 0 {
        (-1, false)
    } else if fourpack_quad {
        (0, true)
    } else if emitter.get("texture_channels").and_then(Value::as_u64) == Some(4) {
        ((seed_unit(seed) * 4.0).floor().min(3.0) as i32, false)
    } else if emitter.get("texture_is_mask").and_then(Value::as_bool) == Some(true) {
        (4, false)
    } else {
        (-1, false)
    }
}

fn effect_range(value: Option<&Value>, seed: f32, fallback: Vec3) -> Vec3 {
    let values = value.and_then(Value::as_array);
    let low = vec3_value(values.and_then(|v| v.first()), fallback);
    let high = vec3_value(values.and_then(|v| v.get(1)), low);
    low + (high - low)
        * Vec3::new(
            seed_unit(seed + 2.03),
            seed_unit(seed + 5.17),
            seed_unit(seed + 8.29),
        )
}

#[allow(clippy::too_many_arguments)]
fn append_particle_mesh(
    instances: &mut Vec<EffectBillboardInstance>,
    emitter: &Value,
    transform: Mat4,
    colour: [f32; 4],
    texture_index: usize,
    texture_channel: i32,
    blend: EffectBlendMode,
    material: EffectParticleMaterial,
    limit: usize,
    lightning: Option<(&LightningMaterial, LightningParticle)>,
) {
    let Some(vertices) = emitter.get("particle_vertices").and_then(Value::as_array) else {
        return;
    };
    let Some(faces) = emitter.get("particle_faces").and_then(Value::as_array) else {
        return;
    };
    let uvs = emitter.get("particle_uvs").and_then(Value::as_array);
    // A particle is either complete or omitted when its geometry exceeds the
    // frame budget. Never leave a half-drawn shard in the viewport.
    if faces.len() > limit.saturating_sub(instances.len()) {
        return;
    }
    let read_uv = |i: usize| -> [f32; 2] {
        let value = uvs.and_then(|v| v.get(i)).and_then(Value::as_array);
        [0, 1].map(|axis| {
            value
                .and_then(|v| v.get(axis))
                .and_then(Value::as_f64)
                .filter(|v| v.is_finite())
                .unwrap_or(0.0) as f32
        })
    };
    let normals = emitter.get("particle_normals").and_then(Value::as_array);
    let controls = emitter.get("particle_colors").and_then(Value::as_array);
    let lightning = lightning.filter(|_| {
        normals.is_some_and(|v| v.len() == vertices.len())
            && controls.is_some_and(|v| v.len() == vertices.len())
    });
    // Deform shared vertices once, not once per triangle corner.
    let transformed = vertices
        .iter()
        .enumerate()
        .map(|(i, vertex)| {
            let mut position = vec3_value(Some(vertex), Vec3::ZERO);
            if let Some((material, particle)) = lightning {
                position = material.deform_vertex(
                    position,
                    vec3_value(normals.and_then(|v| v.get(i)), Vec3::ZERO),
                    glam::Vec2::from_array(read_uv(i)),
                    vec3_value(controls.and_then(|v| v.get(i)), Vec3::ZERO),
                    particle,
                );
            }
            transform.transform_point3(position)
        })
        .collect::<Vec<_>>();
    for face in faces {
        let Some(indices) = face.as_array().filter(|v| v.len() == 3) else {
            continue;
        };
        let indices = indices
            .iter()
            .filter_map(Value::as_u64)
            .filter_map(|i| usize::try_from(i).ok())
            .collect::<Vec<_>>();
        if indices.len() != 3 || indices.iter().any(|i| *i >= vertices.len()) {
            continue;
        }
        let points = indices.iter().map(|i| transformed[*i]).collect::<Vec<_>>();
        let edge1 = points[1] - points[0];
        let edge2 = points[2] - points[0];

        instances.push(EffectBillboardInstance {
            center: points[0].to_array(),
            axis_right: edge1.to_array(),
            axis_up: edge2.to_array(),
            colour,
            uv_rect: [0., 0., 1., 1.],
            texture_index,
            texture_channel,
            frame_blend: 0.0,
            triangle_uvs: Some([
                read_uv(indices[0]),
                read_uv(indices[1]),
                read_uv(indices[2]),
            ]),
            blend,
            depth: 0.0,
            material,
            ..Default::default()
        });
    }
}

fn limited_particle_kinematics(
    origin: Vec3,
    initial_velocity: Vec3,
    acceleration: Vec3,
    damping: f32,
    age: f32,
    limit: f32,
) -> (Vec3, Vec3) {
    if limit <= 0.0 {
        return particle_kinematics(origin, initial_velocity, acceleration, damping, age);
    }
    // Integrate the capped velocity, not an uncapped displacement. Fixed work per
    // particle keeps scrubbing deterministic and independent of frame rate.
    let step = age / 32.0;
    let mut position = origin;
    let mut velocity = initial_velocity.clamp_length_max(limit);
    for _ in 0..32 {
        let next = particle_kinematics(Vec3::ZERO, velocity, acceleration, damping, step)
            .1
            .clamp_length_max(limit);
        position += (velocity + next) * (0.5 * step);
        velocity = next;
    }
    (position, velocity)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn draw(emitter: &Value, time: f32) -> Vec<EffectBillboardInstance> {
        effect_emitter_billboards(
            emitter,
            0,
            time,
            1.0,
            0,
            Mat4::IDENTITY,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
        )
    }
    fn emitter() -> Value {
        json!({"loop":false,"bursts_per_second":0.,"life":[2.,2.],"alpha_over_life":[1.],"scale":[[0.1,0.4,0.1],[0.1,0.4,0.1]],"color_over_life":[[1.,0.3,0.1]],"emissive_color":[0.1,0.1,0.1]})
    }
    #[test]
    fn secondary_layer_is_evaluated_at_the_particle_age() {
        let mut e = emitter();
        assert_eq!(
            particle_material(&e, 1.0, 0.5),
            EffectParticleMaterial::default(),
            "no secondary block draws the sprite alone"
        );
        e["secondary"] = json!({
            "scroll": [0.25, -0.5],
            "scale": 3.0,
            "distortion": 0.2,
            "dissolve": [0.0, 1.0],
            "dissolve_edge": 0.05,
            "fresnel_power": 2.0,
        });
        let early = particle_material(&e, 1.0, 0.25);
        assert_eq!(early.secondary_offset, [0.25, 0.5]);
        assert!((early.dissolve - 0.25).abs() < 1e-6);
        assert_eq!(early.secondary_scale, 3.0);
        assert_eq!(early.fresnel_power, 2.0);
        let late = particle_material(&e, 3.0, 1.0);
        assert_eq!(late.secondary_offset, [0.75, 0.5]);
        assert_eq!(late.dissolve, 1.0);
        e["secondary"]["dissolve"] = json!(f64::NAN.to_string());
        e["secondary"]["distortion"] = json!(9.0);
        let bounded = particle_material(&e, f32::NAN, 0.0);
        assert_eq!(bounded.dissolve, 0.0);
        assert_eq!(bounded.distortion, 1.0);
        assert_eq!(bounded.secondary_offset, [0.0, 0.0]);
    }

    #[test]
    fn shipped_alpha_test_and_fresnel_curves_reach_the_material() {
        // The shape `effect_secondary_layer` writes for a shipped emitter such as
        // cdem_foot_water_splash_001a: `_alphaTest` x `_alphaTestSpline` over life,
        // `_fresnelAlpha` x `_fresnelAlphaSpline` and the temperature ramp elsewhere.
        let mut e = emitter();
        e["secondary"] = json!({
            "dissolve": [0.0, 0.2, 0.9],
            "dissolve_source": "alpha_test",
            "fresnel_power": [0.5, 1.5],
        });
        let start = particle_material(&e, 0.0, 0.0);
        assert!(start.dissolve_by_coverage);
        assert_eq!((start.dissolve, start.fresnel_power), (0.0, 0.5));
        let end = particle_material(&e, 2.0, 1.0);
        assert!((end.dissolve - 0.9).abs() < 1e-6 && (end.fresnel_power - 1.5).abs() < 1e-6);
        e["secondary"]["dissolve_source"] = json!("noise");
        assert!(!particle_material(&e, 0.0, 0.0).dissolve_by_coverage);
    }

    #[test]
    fn dye_display_reads_the_highlight_and_three_swatches() {
        let display = json!({"dye_mask_highlight": 9, "dye_test_swatches": [[1.0, 0.5, 0.0], null, [0.1, "x", 0.2]]});
        assert_eq!(
            dye_display(Some(&display)),
            (4, [Some([1.0, 0.5, 0.0]), None, None])
        );
        assert_eq!(dye_display(None), (0, [None, None, None]));
    }

    #[test]
    fn stage_controls_mute_emitters_light_the_mesh_and_pick_backdrops() {
        let display = json!({
            "effect_muted_emitters": [3, [2, 5], "x", [1]],
            "effect_emitter_light": {"enabled": true, "intensity": 2.0},
        });
        assert_eq!(muted_emitters(Some(&display), 1), vec![(1, 3), (2, 5)]);
        assert!(muted_emitters(None, 0).is_empty());
        let mut e = emitter();
        e["blend"] = json!("additive");
        let mut particles = draw(&e, 0.5);
        for particle in &mut particles {
            particle.blend = EffectBlendMode::Additive;
            particle.colour = [2.0, 1.0, 0.0, 1.0];
            particle.center = [1.0, 2.0, 3.0];
        }
        let light =
            emitter_point_light(Some(&display), &particles, 2.0).expect("glowing particles");
        assert_eq!(light.position, [1.0, 2.0, 3.0]);
        assert_eq!(light.colour, [1.0, 0.5, 0.0]);
        assert_eq!(light.intensity, 2.0);
        assert!((light.radius - 3.0).abs() < 1e-6);
        let off = json!({"effect_emitter_light": {"enabled": false}});
        assert!(emitter_point_light(Some(&off), &particles, 2.0).is_none());
        for particle in &mut particles {
            particle.blend = EffectBlendMode::Alpha;
        }
        assert!(
            emitter_point_light(Some(&display), &particles, 2.0).is_none(),
            "smoke casts no light"
        );
        assert_eq!(effect_backdrop_colour("Dark Arena"), Some("#0B0B10"));
        assert_eq!(effect_backdrop_colour("dusk"), Some("#2B2233"));
        assert_eq!(effect_backdrop_colour("studio"), None);
    }

    #[test]
    fn particles_carry_their_secondary_layer_into_the_instance_stream() {
        let mut e = emitter();
        e["secondary"] = json!({"dissolve": 0.4, "scroll": [1.0, 0.0]});
        let particles = draw(&e, 0.5);
        assert!(!particles.is_empty());
        assert!(
            particles
                .iter()
                .all(|p| (p.material.dissolve - 0.4).abs() < 1e-6)
        );
    }

    #[test]
    fn delay_zero_bursts_and_finite_repeats_control_emission() {
        let mut e = emitter();
        e["start_delay"] = json!([2., 2.]);
        assert!(draw(&e, 1.).is_empty());
        assert!(!draw(&e, 2.5).is_empty());
        e["burst"] = json!(0);
        assert!(draw(&e, 2.5).is_empty());
        e["burst"] = json!(1);
        e["start_delay"] = json!([0., 0.]);
        e["life"] = json!([0.1, 0.1]);
        e["bursts_per_second"] = json!(30.);
        e["spawn_time"] = json!(1.);
        assert!(draw(&e, 1.5).is_empty());
        e["loop_count"] = json!(2);
        assert!(!draw(&e, 1.5).is_empty());
    }

    #[test]
    fn short_variable_bursts_keep_the_first_birth_until_it_expires() {
        let mut e = emitter();
        e["burst_min"] = json!(1);
        e["burst"] = json!(2);
        e["max_particles"] = json!(1);
        e["bursts_per_second"] = json!(60.);
        e["spawn_time"] = json!(0.100002);
        e["velocity"] = json!([[1., 0., 0.], [1., 0., 0.]]);
        for time in [0.08, 0.21, 0.44] {
            let particles = draw(&e, time);
            assert_eq!(particles.len(), 1);
            assert!((particles[0].center[0] - time).abs() < 1e-5);
        }
        assert!(draw(&e, 2.05).is_empty());

        e["burst_min"] = json!(0);
        e["burst"] = json!(1);
        e["loop"] = json!(true);
        e["infinite_life"] = json!(true);
        assert!(draw(&e, 0.).is_empty());
        assert_eq!(draw(&e, 0.5).len(), 1);
    }

    #[test]
    fn radial_sparks_follow_the_translated_shell_and_gravity() {
        let mut e = emitter();
        e["burst"] = json!(32);
        e["spawn_volume_type"] = json!(2);
        e["spawn_volume_data"] = json!([0.5, 0.5, 1., 1.]);
        e["spawn_volume_abs_axis"] = json!(2);
        e["spawn_volume_transform"] = json!(Mat4::from_translation(Vec3::X).to_cols_array());
        e["velocity_type"] = json!(2);
        e["velocity"] = json!([[2., 2., 2.], [2., 2., 2.]]);
        e["gravity"] = json!(2.);
        let particles = draw(&e, 0.5);
        assert_eq!(particles.len(), 32);
        assert!(particles.iter().any(|p| p.center[0] < 1.));
        assert!(particles.iter().any(|p| p.center[0] > 1.));
        for p in particles {
            let offset = Vec3::from_array(p.center) - Vec3::X + Vec3::Y * 0.25;
            assert!(offset.y >= 0.);
            assert!((offset.length() - 1.5).abs() < 1e-5);
        }
        e["spawn_volume_data"] = json!([0., 0., 0., 0.]);
        assert_eq!(draw(&e, 0.)[0].center, [1., 0., 0.]);
        e["velocity_type"] = json!(3);
        e["velocity"] = json!([[-2., -2., -2.], [-2., -2., -2.]]);
        let volume = volume_transform_matrix(&e).unwrap();
        let inward = initial_particle_velocity(&e, volume, Vec3::X + Vec3::Z, None, 0.);
        assert_eq!(inward, -2. * Vec3::Z);
    }

    #[test]
    fn quality_is_bounded_and_seeded_particle_comparisons_are_repeatable() {
        let e = json!({"loop":true,"burst":32,"bursts_per_second":30.,"life":[10.,10.],"max_particles":10000,"spread":[1.,1.,1.],"scale":[[0.1,0.1,0.1],[0.1,0.1,0.1]],"alpha_over_life":[1.]});
        let render = |budget, seed| {
            effect_emitter_billboards_with_limit(
                &e,
                seed,
                5.,
                1.,
                0,
                Mat4::IDENTITY,
                Vec3::X,
                Vec3::Y,
                -Vec3::Z,
                budget,
                LightningView {
                    eye: Vec3::Z * 5.,
                    vertical_fov: 45_f32.to_radians(),
                    height: 512.,
                },
                None,
            )
        };
        let draft = render(64, 0);
        let high = render(1024, 0);
        assert!(!draft.is_empty() && draft.len() <= 64);
        assert!(high.len() > draft.len() && high.len() <= 1024);
        assert_eq!(high[0].center, render(1024, 0)[0].center);
        assert_ne!(high[0].center, render(1024, 1)[0].center);
    }
    #[test]
    fn authored_velocity_colour_and_rectangular_shape_survive_without_invented_spin() {
        let mut e = emitter();
        e["velocity"] = json!([[2., 0., 0.], [2., 0., 0.]]);
        let p = draw(&e, 0.5);
        assert_eq!(p.len(), 1);
        assert_eq!(p[0].center, [1., 0., 0.]);
        assert_eq!(p[0].axis_right, [0.05, 0., 0.]);
        assert_eq!(p[0].axis_up, [0., 0.2, 0.]);
        assert_eq!(p[0].colour, [1., 0.3, 0.1, 1.]);
    }
    #[test]
    fn invisible_particles_do_not_receive_a_minimum_visible_size() {
        let mut e = emitter();
        e["scale_over_life"] = json!([0.]);
        assert!(draw(&e, 0.5).is_empty());
        e["scale_over_life"] = json!([1.]);
        e["alpha_over_life"] = json!([0.]);
        assert!(draw(&e, 0.5).is_empty());
    }
    #[test]
    fn billboard_full_extent_includes_placement_scale_once() {
        let p = effect_emitter_billboards(
            &emitter(),
            0,
            0.5,
            0.15,
            0,
            Mat4::from_scale(Vec3::splat(0.15)),
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
        );
        assert!((2.0 * Vec3::from(p[0].axis_right).length() - 0.015).abs() < 1.0e-6);
        assert!((2.0 * Vec3::from(p[0].axis_up).length() - 0.06).abs() < 1.0e-6);
    }
    #[test]
    fn placement_aligned_flame_rotates_its_axes_and_scales_once() {
        let mut e = emitter();
        e["alignment_mode"] = json!(0);
        // Particle pitch turns its up axis into Z; placement roll turns X into Y.
        e["rotation_3d"] = json!([[90., 0., 0.], [90., 0., 0.]]);
        let transform = Mat4::from_scale_rotation_translation(
            Vec3::splat(0.2),
            Quat::from_rotation_z(std::f32::consts::FRAC_PI_2),
            Vec3::new(4., 5., 6.),
        );
        for (right, up, forward) in [(Vec3::X, Vec3::Y, -Vec3::Z), (Vec3::Z, Vec3::Y, Vec3::X)] {
            let p = effect_emitter_billboards(&e, 0, 0.5, 1., 0, transform, right, up, forward);
            assert_eq!(p.len(), 1);
            assert_eq!(p[0].center, [4., 5., 6.]);
            assert!(Vec3::from(p[0].axis_right).abs_diff_eq(Vec3::Y * 0.01, 1.0e-6));
            assert!(Vec3::from(p[0].axis_up).abs_diff_eq(Vec3::Z * 0.04, 1.0e-6));
        }
    }
    #[test]
    fn camera_facing_and_legacy_flames_keep_the_camera_basis() {
        for mode in [None, Some(1)] {
            let mut e = emitter();
            if let Some(mode) = mode {
                e["alignment_mode"] = json!(mode);
            }
            let transform = Mat4::from_rotation_z(std::f32::consts::FRAC_PI_2);
            let p =
                effect_emitter_billboards(&e, 0, 0.5, 1., 0, transform, Vec3::Z, Vec3::Y, Vec3::X);
            assert!(Vec3::from(p[0].axis_right).abs_diff_eq(Vec3::Z * 0.05, 1.0e-6));
            assert!(Vec3::from(p[0].axis_up).abs_diff_eq(Vec3::Y * 0.2, 1.0e-6));
        }
    }
    #[test]
    fn authored_force_does_not_accelerate_low_mass_torch_particles_faster() {
        let mut e = emitter();
        e["force"] = json!([[0., 0.5, 0.], [0., 0.5, 0.]]);
        e["life"] = json!([1.4, 1.4]);
        e["mass"] = json!(1.);
        for mass in [0.011, 0.041, 1., 8.] {
            e["mass"] = json!(mass);
            let p = draw(&e, 0.7);
            assert_eq!(p.len(), 1);
            // The game's standard updater adds force * dt to velocity;
            // 0.5 m/s^2 travels 0.1225 m after 0.7 s, whatever the mass.
            assert!((p[0].center[1] - 0.1225).abs() < 1.0e-6, "mass {mass}");
        }
    }
    #[test]
    fn speed_limit_bounds_displacement_as_well_as_reported_velocity() {
        let (p, v) =
            limited_particle_kinematics(Vec3::ZERO, Vec3::ZERO, Vec3::Y * 1000., 0., 2., 2.);
        assert!(p.length() <= 4.0001 && p.y > 3.);
        assert!((v.length() - 2.).abs() < 0.001);
    }
    #[test]
    fn zero_interval_is_one_burst_and_expired_particles_disappear() {
        let e = emitter();
        assert_eq!(draw(&e, 1.).len(), 1);
        assert!(draw(&e, 2.01).is_empty());
    }
    #[test]
    fn infinite_particles_keep_their_birth_and_repeat_only_their_curves() {
        let mut e = emitter();
        e["infinite_life"] = json!(true);
        e["velocity"] = json!([[1., 0., 0.], [1., 0., 0.]]);
        e["alpha_over_life"] = json!([0., 1., 0.]);
        assert!(draw(&e, 5.).is_empty());
        e["repeat_curves"] = json!(true);
        let p = draw(&e, 5.);
        assert_eq!(p.len(), 1);
        assert_eq!(p[0].center, [5., 0., 0.]);
        assert_eq!(p[0].colour[3], 1.);
    }
    #[test]
    fn a_small_particle_pool_stays_visible_while_its_particles_live() {
        let mut e = emitter();
        e["loop"] = json!(true);
        e["max_particles"] = json!(1);
        // one particle every 1.6 s living 1.5 s: never two at once, so never thinned
        e["bursts_per_second"] = json!(1. / 1.6);
        e["life"] = json!([1.5, 1.5]);
        for step in 0..60 {
            let time = 5.0 + step as f32 * 0.25;
            let phase = time % 1.6;
            if (0.05..1.45).contains(&phase) {
                assert_eq!(draw(&e, time).len(), 1, "t={time}");
            } else if (1.52..1.58).contains(&phase) {
                assert!(draw(&e, time).is_empty(), "t={time}");
            }
        }
        // a 10 s life every 5 s in a pool of one: always exactly one, from alternate bursts
        e["bursts_per_second"] = json!(0.2);
        e["life"] = json!([10., 10.]);
        for step in 0..80 {
            let time = 10.25 + step as f32 * 0.5;
            assert_eq!(draw(&e, time).len(), 1, "t={time}");
        }
    }
    #[test]
    fn infinite_particles_without_curve_repeat_hold_their_end_of_life_pose() {
        let mut e = emitter();
        e["infinite_life"] = json!(true);
        e["life"] = json!([0.32, 0.32]);
        e["force"] = json!([[0., 2.5, 0.], [0., 2.5, 0.]]);
        let rising = draw(&e, 0.2);
        assert!(
            (rising[0].center[1] - 0.05).abs() < 1.0e-5,
            "{:?}",
            rising[0].center
        );
        // 2.5 m/s^2 for the 0.32 s life is 0.128 m, and the flame stays there.
        for time in [0.32, 5., 60.] {
            let p = draw(&e, time);
            assert_eq!(p.len(), 1, "t={time}");
            assert!(
                (p[0].center[1] - 0.128).abs() < 1.0e-5,
                "t={time}: {:?}",
                p[0].center
            );
        }
        // while its flipbook keeps playing once per life instead of stopping on a frame
        e["sequence"] = json!([4, 1]);
        let frames: Vec<f32> = [5.0, 5.08, 5.16, 5.24]
            .iter()
            .map(|time| draw(&e, *time)[0].uv_rect[0])
            .collect();
        assert_eq!(frames.len(), 4);
        assert!(
            frames.windows(2).any(|pair| pair[0] != pair[1]),
            "{frames:?}"
        );
        assert_eq!(
            draw(&e, 5.0)[0].uv_rect,
            draw(&e, 5.0 + 0.32 * 3.0)[0].uv_rect
        );
    }

    #[test]
    fn lightning_mesh_budget_keeps_complete_coloured_geometry() {
        let mut e = emitter();
        e["kind"] = json!("mesh");
        assert!(draw(&e, 0.5).is_empty());
        e["particle_vertices"] = json!([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]]);
        e["particle_faces"] = json!(vec![[0, 1, 2]; 3338]);
        e["color_over_life"] = json!([[0.02, 0., 0.]]);
        let p = draw(&e, 0.5);
        assert_eq!(p.len(), 3338);
        assert!(p.iter().all(|p| p.triangle_uvs.is_some()
            && p.colour == [0.02, 0., 0., 1.]
            && p.texture_channel == -2));
        assert!(draw(&e, 3.).is_empty());
    }
    #[test]
    fn particle_budget_keeps_a_range_of_ages_and_is_deterministic() {
        let mut e = emitter();
        e["loop"] = json!(true);
        e["burst"] = json!(16);
        e["max_particles"] = json!(256);
        e["bursts_per_second"] = json!(120.);
        e["velocity"] = json!([[1., 0., 0.], [1., 0., 0.]]);
        let p = draw(&e, 3.);
        assert!(p.len() <= 256 && !p.is_empty());
        assert!(p.iter().any(|p| p.center[0] < 0.5));
        assert!(p.iter().any(|p| p.center[0] > 1.5));
        assert_eq!(p, draw(&e, 3.));
    }
    #[test]
    fn mesh_particles_use_authored_triangles_and_uvs() {
        let mut e = emitter();
        e["kind"] = json!("mesh");
        e["particle_vertices"] = json!([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]]);
        e["particle_faces"] = json!([[0, 1, 2]]);
        e["particle_uvs"] = json!([[0., 0.], [1., 0.], [0., 1.]]);
        let p = draw(&e, 0.5);
        assert_eq!(p.len(), 1);
        assert_eq!(p[0].axis_right, [0.1, 0., 0.]);
        assert_eq!(p[0].axis_up, [0., 0.4, 0.]);
        assert_eq!(p[0].triangle_uvs, Some([[0., 0.], [1., 0.], [0., 1.]]));
    }

    #[test]
    fn indexed_meshes_keep_particle_counts_and_apply_the_pivot_before_scale() {
        let mut e = emitter();
        e["kind"] = json!("mesh");
        e["burst"] = json!(256);
        e["max_particles"] = json!(256);
        e["particle_vertices"] = json!([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]]);
        e["particle_faces"] = json!(vec![[0, 1, 2]; 3338]);
        e["scale"] = json!([[2., 2., 2.], [2., 2., 2.]]);
        e["pivot_offset"] = json!([0., 0., -5.]);
        let emission = effect_emitter_particles(
            &e,
            0,
            0.5,
            0.001,
            0,
            Mat4::from_translation(Vec3::X),
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            256,
            LightningView {
                eye: Vec3::Z * 5.,
                vertical_fov: 0.5,
                height: 512.,
            },
            None,
            Some(7),
        );
        assert!(emission.billboards.is_empty());
        assert_eq!(emission.meshes.len(), 256); // 854,528 triangles, 256 records.
        assert!(emission.meshes.iter().all(|p| p.mesh_index == 7));
        let transform = Mat4::from_cols_array_2d(&emission.meshes[0].particle.transform);
        assert_eq!(
            transform.transform_point3(Vec3::ZERO),
            Vec3::new(1., 0., -10.)
        );
        let cpu = draw(&e, 0.5);
        assert_eq!(cpu[0].center, [0., 0., -10.]);
    }

    #[test]
    fn mesh_lightning_playback_uses_packed_controls_and_material_deformation() {
        let mut e = emitter();
        e["kind"] = json!("mesh");
        e["particle_vertices"] = json!([[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]]);
        e["particle_faces"] = json!([[0, 1, 2]]);
        e["particle_uvs"] = json!([[0., 0.], [1., 0.], [0., 1.]]);
        e["particle_normals"] = json!(vec![[0., 1., 0.]; 3]);
        e["particle_colors"] = json!(vec![[1., 1., 1., 1.]; 3]);
        e["material"] = json!({"name": "EffectTest_Lightning", "values": {
            "_materialFlags": 16384, "_deformRatioAmplitude": 1., "_deformTimeAmplitude": 1.,
            "_deformRatioFrequency": 6., "_deformRatioSpeed": 2., "_deformSubBranchAmplitude": 1.
        }});
        let early = draw(&e, 0.4);
        let late = draw(&e, 1.4);
        assert_eq!(early.len(), 1);
        assert_eq!(late.len(), 1);
        assert_ne!(early[0].center, late[0].center);
        assert_eq!(early[0].triangle_uvs, late[0].triangle_uvs);
        assert_eq!(early[0].colour, late[0].colour);
        e["particle_normals"] = json!([]);
        assert_eq!(draw(&e, 0.4)[0].center, draw(&e, 1.4)[0].center);
    }

    #[test]
    fn procedural_spawn_volumes_turbulence_and_tapered_beams_enrich_simulation() {
        for (kind, data) in [
            (1u64, json!([0.5, 0.25, 0.5, 0.0])),
            (2u64, json!([0.6, 0.6, 0.2, 0.0])),
            (3u64, json!([0.5, 1.0, 0.25, 0.0])),
            (4u64, json!([25.0, 1.0, 1.0, 0.0])),
        ] {
            let mut e = emitter();
            e["spawn_volume_type"] = json!(kind);
            e["spawn_volume_data"] = data;
            let p1 = effect_spawn_position(&e, Mat4::IDENTITY, 1.25);
            let p2 = effect_spawn_position(&e, Mat4::IDENTITY, 7.75);
            assert!(
                p1.length() > 1.0e-4 && p1 != p2,
                "kind {kind} should distribute particles"
            );
        }

        let mut turb = emitter();
        turb["turbulence"] = json!(0.25);
        let drifted = draw(&turb, 0.8);
        assert_eq!(drifted.len(), 1);
        assert!(Vec3::from_array(drifted[0].center).length() > 1.0e-3);

        let mut beam = emitter();
        beam["kind"] = json!("beam");
        beam["blend"] = json!("additive");
        beam["beam_width"] = json!(0.08);
        beam["beam_length"] = json!(1.2);
        let ribbon = draw(&beam, 0.5);
        // 2 crossed cards * 6 segments * 2 triangles * 2 (outer + hot additive core) = 48 triangles.
        assert_eq!(ribbon.len(), 48);
        assert!(ribbon.iter().any(|tri| tri.colour[0] > ribbon[0].colour[0]));
        assert!(ribbon.iter().any(|tri| tri.triangle_uvs.is_some()));
    }

    #[test]
    fn stage_backdrops_env_scale_and_motion_trails_behave_as_expected() {
        assert_eq!(effect_backdrop_colour("night_torch"), Some("#07080D"));
        assert!((stage_env_scale(Some(&json!({"effect_backdrop": "night_torch"}))) - 0.08).abs() < 1e-5);
        assert!((stage_env_scale(Some(&json!({"effect_backdrop": "dusk"}))) - 0.45).abs() < 1e-5);
        let m0 = stage_motion_matrix("orbit_path", 0.0, 1.0);
        let m1 = stage_motion_matrix("orbit_path", 1.0, 1.0);
        assert!(m0.w_axis.truncate().distance(m1.w_axis.truncate()) > 0.3);

        let mut world_trail = emitter();
        world_trail["loop"] = json!(true);
        world_trail["max_particles"] = json!(8);
        world_trail["bursts_per_second"] = json!(2.0);
        world_trail["use_local_space"] = json!(false);
        let motion_fn = |t: f32| Mat4::from_translation(Vec3::new(t * 2.0, 0.0, 0.0));
        let ctx = EffectSimContext {
            overlay: None,
            carriers: empty_carriers(),
            motion_transform_at: &motion_fn,
            world_time: 1.0,
            ..EffectSimContext::default()
        };
        let emitted = effect_emitter_particles_with_context(
            &world_trail,
            0,
            1.0,
            0.01,
            0,
            Mat4::IDENTITY,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            64,
            LightningView {
                eye: Vec3::Z * 5.0,
                vertical_fov: 0.8,
                height: 480.0,
            },
            None,
            None,
            &ctx,
        );
        // Bursts born at t=0, 0.5, 1.0 lie spread along world X rather than stacked on the moving origin!
        assert!(emitted.billboards.len() >= 2);
        let min_x = emitted.billboards.iter().map(|p| p.center[0]).fold(f32::INFINITY, f32::min);
        let max_x = emitted.billboards.iter().map(|p| p.center[0]).fold(f32::NEG_INFINITY, f32::max);
        assert!(max_x - min_x > 0.8, "world-space particles must keep birth transforms: {min_x}..{max_x}");
    }

    #[test]
    fn parent_anchors_and_children_are_local_to_each_layer() {
        let overlay = json!({
            "carriers": [
                {"layer_index": 0, "source_index": 0, "life": [2.0, 2.0], "burst": 1},
                {"layer_index": 1, "source_index": 0, "life": [2.0, 2.0], "burst": 1}
            ],
            "sub_emitter_links": [
                {"layer_index": 0, "parent_source_index": 0, "child_source_index": 1},
                {"layer_index": 1, "parent_source_index": 0, "child_source_index": 1}
            ]
        });
        let view = LightningView {
            eye: Vec3::Z * 5.0,
            vertical_fov: 0.8,
            height: 480.0,
        };
        let matrix_for =
            |value: &Value| Mat4::from_translation(Vec3::X * (1.0 + effect_layer(value) as f32));
        let anchors = collect_carrier_anchors(
            Some(&overlay),
            1.0,
            &matrix_for,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            view,
            &identity_motion,
        );
        assert_eq!(anchors.len(), 2);
        let ctx = EffectSimContext {
            overlay: Some(&overlay),
            carriers: &anchors,
            world_time: 1.0,
            ..EffectSimContext::default()
        };
        // A third, autonomous emitter shares the child slot but has no parent.
        for (layer, expected_x) in [(0, 1.0), (1, 2.0), (2, 0.0)] {
            let mut child = emitter();
            child["layer_index"] = json!(layer);
            child["source_index"] = json!(1);
            let result = effect_emitter_particles_with_context(
                &child,
                1,
                1.0,
                0.01,
                0,
                Mat4::IDENTITY,
                Vec3::X,
                Vec3::Y,
                -Vec3::Z,
                64,
                view,
                None,
                None,
                &ctx,
            );
            assert!((result.billboards[0].center[0] - expected_x).abs() < 1e-5);
        }
    }

    #[test]
    fn multi_light_clustering_vector_fields_splines_carriers_and_distortion_work() {
        let p_left = EffectBillboardInstance {
            center: [-3.0, 0.0, 0.0],
            axis_right: [0.1, 0.0, 0.0],
            axis_up: [0.0, 0.1, 0.0],
            colour: [1.0, 0.2, 0.1, 1.0],
            uv_rect: [0.0, 0.0, 1.0, 1.0],
            texture_channel: -1,
            frame_blend: 0.0,
            triangle_uvs: None,
            texture_index: 0,
            blend: EffectBlendMode::Additive,
            depth: 0.0,
            material: EffectParticleMaterial::default(),
            ..Default::default()
        };
        let mut p_right = p_left;
        p_right.center = [3.0, 0.0, 0.0];
        p_right.colour = [0.1, 0.4, 1.0, 1.0];
        let display = json!({"effect_emitter_light": {"enabled": true, "intensity": 2.0}});
        let lights = emitter_point_lights(Some(&display), &[p_left, p_right], &[], 1.0, 4);
        assert_eq!(lights.len(), 2);

        // Vector field + Spline track + Carrier spawning + Scene refraction + _alignMode 6 decal/ground.
        let overlay = json!({
            "vector_fields": {
                "effect/vectorfield/test.dds": {
                    "dimensions": [2, 2, 2],
                    "vectors": [1.0, 0.0, 0.0,  1.0, 0.0, 0.0,  1.0, 0.0, 0.0,  1.0, 0.0, 0.0,
                                1.0, 0.0, 0.0,  1.0, 0.0, 0.0,  1.0, 0.0, 0.0,  1.0, 0.0, 0.0]
                }
            },
            "spline_tracks": {
                "splinedata/test": {
                    "samples": [[0.0, 0.0, 0.0], [0.0, 4.0, 0.0]]
                }
            },
            "carriers": [{
                "source_index": 0,
                "burst": 1, "bursts_per_second": 0.0, "loop": false, "life": [2.0, 2.0],
                "alpha_over_life": [1.0], "scale": [[0.1,0.1,0.1],[0.1,0.1,0.1]],
                "color_over_life": [[1.0,1.0,1.0]], "emissive_color": [1.0,1.0,1.0],
                "velocity": [[0.0, 3.0, 0.0], [0.0, 3.0, 0.0]]
            }],
            "sub_emitter_links": [{
                "parent_source_index": 0,
                "child_source_index": 1,
                "trigger": 0,
                "inherit_velocity": 0.5
            }]
        });
        let view = LightningView {
            eye: Vec3::Z * 5.0,
            vertical_fov: 0.8,
            height: 480.0,
        };
        let motion_fn = |_: f32| Mat4::IDENTITY;
        let anchors = collect_carrier_anchors(
            Some(&overlay),
            1.0,
            &|_| Mat4::IDENTITY,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            view,
            &motion_fn,
        );
        assert_eq!(anchors.get(&(0, 0)).map(Vec::len), Some(1));
        let mut child = emitter();
        child["source_index"] = json!(1);
        child["vector_field"] = json!({"path": "effect/vectorfield/test.dds", "strength": 2.0, "scale": [2.0, 2.0, 2.0], "tightness": 1.0});
        child["spline_track"] = json!({"path": "splinedata/test", "move_type": 1, "speed": 1.0});
        child["alignment_mode"] = json!(6);
        child["sequence"] = json!([2, 2]);
        child["sequence_play_speed"] = json!(2.0);
        child["secondary"] = json!({"scene_distortion": 0.5});
        let ctx = EffectSimContext {
            overlay: Some(&overlay),
            carriers: &anchors,
            motion_transform_at: &motion_fn,
            world_time: 1.0,
            ..EffectSimContext::default()
        };
        let result = effect_emitter_particles_with_context(
            &child,
            1,
            1.0,
            0.01,
            0,
            Mat4::IDENTITY,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            64,
            view,
            None,
            None,
            &ctx,
        );
        // 1 colour particle + 1 Distortion particle emitted together!
        assert_eq!(result.billboards.len(), 2);
        assert!(result.billboards.iter().any(|b| b.blend == EffectBlendMode::Distortion));
        assert!(result.billboards[0].center[1] > 4.0, "carrier (y=3) + spline (y=2) must combine");
        assert!(result.billboards[0].center[0] > 0.2, "vector field +X must push particle right");
    }

    #[test]
    fn stationary_torch_ribbon_expands_vertically_uses_4pack_and_align4_stays_camera_facing() {
        let motion_fn = |_: f32| Mat4::IDENTITY;
        let view = LightningView {
            eye: Vec3::Z * 5.0,
            vertical_fov: 0.8,
            height: 480.0,
        };
        let ctx = EffectSimContext {
            overlay: None,
            carriers: empty_carriers(),
            motion_transform_at: &motion_fn,
            world_time: 1.5,
            ..EffectSimContext::default()
        };
        let mut torch_flame = emitter();
        torch_flame["kind"] = json!("ribbon");
        torch_flame["infinite_life"] = json!(true);
        torch_flame["burst"] = json!(16);
        torch_flame["life"] = json!([0.32, 0.32]);
        torch_flame["scale"] = json!([[0.45, 0.45, 0.45], [0.45, 0.45, 0.45]]);
        torch_flame["particle_average_distance"] = json!([0.0, 0.0565, 0.0]);
        torch_flame["gpu_rendering_flags"] = json!(3_584_098);
        torch_flame["texture_channels"] = json!(4);
        torch_flame["sequence"] = json!([4, 4]);
        let flame_res = effect_emitter_particles_with_context(
            &torch_flame,
            0,
            1.5,
            0.005,
            1,
            Mat4::IDENTITY,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            64,
            view,
            None,
            None,
            &ctx,
        );
        assert!(flame_res.billboards.len() >= 10);
        let min_y = flame_res.billboards.iter().map(|b| b.center[1]).fold(f32::INFINITY, f32::min);
        let max_y = flame_res.billboards.iter().map(|b| b.center[1] + b.axis_up[1]).fold(f32::NEG_INFINITY, f32::max);
        assert!(max_y - min_y > 0.7, "16-node torch flame must span ~0.85m vertically: {min_y}..{max_y}");
        assert!(flame_res.billboards[0].texture_channel >= 0, "4pack ribbon must select a channel index >= 0");
        let tri_uvs = flame_res.billboards[0].triangle_uvs.expect("ribbon triangles carry explicit UVs");
        assert!(tri_uvs.iter().all(|uv| uv[0] >= 0.0 && uv[0] <= 1.0 && uv[1] >= 0.0 && uv[1] <= 1.0));
        // Even with gpu_rendering_flags & 0x40 set, camera viewing along -Z must produce non-zero X width.
        let width_x = flame_res.billboards.iter().map(|b| b.axis_right[0].abs()).fold(0.0f32, f32::max);
        assert!(width_x > 0.1, "ribbon must remain camera-facing along camera_right: {width_x}");

        // `_alignMode == 4` camera-facing spark/ember with 3D rotation must stay camera-facing (non-zero dot with camera_right/up).
        let mut ember = emitter();
        ember["alignment_mode"] = json!(4);
        ember["rotation_3d"] = json!([[90.0, 90.0, 0.0], [90.0, 90.0, 0.0]]);
        let ember_res = effect_emitter_particles_with_context(
            &ember,
            1,
            0.5,
            0.005,
            0,
            Mat4::IDENTITY,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            64,
            view,
            None,
            None,
            &ctx,
        );
        assert!(!ember_res.billboards.is_empty());
        let right = Vec3::from_array(ember_res.billboards[0].axis_right);
        assert!(right.dot(Vec3::Z).abs() < 1e-4, "_alignMode 4 must face camera instead of rotating into depth");
    }

    #[test]
    fn volume_type_4_cylinder_and_upright_buoyancy_respect_rotated_base_matrix() {
        let mut cyl = emitter();
        cyl["spawn_volume_type"] = json!(4);
        cyl["spawn_volume_data"] = json!([0.1, 0.0, 0.01, 1.0]);
        cyl["spawn_volume_transform"] = json!([
            1.0, 0.0, 0.0, 0.0,
            0.0, 1.0, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0,
            0.0, 0.2, 0.0, 1.0
        ]);
        let volume = volume_transform_matrix(&cyl).unwrap();
        for i in 0..16 {
            let p = effect_spawn_position(&cyl, volume, i as f32 * 13.7 + 1.0);
            let radial = (p.x * p.x + p.z * p.z).sqrt();
            assert!(radial <= 0.1001, "cylinder radius must fit d0=0.1: {radial}");
            assert!((p.y - 0.2).abs() <= 0.0051, "cylinder height must fit d2=0.01 around y=0.2: {}", p.y);
        }

        let motion_fn = |_: f32| Mat4::IDENTITY;
        let base_rot = Mat4::from_rotation_z(std::f32::consts::FRAC_PI_2);
        let edit_tx = Mat4::from_translation(Vec3::new(0.4, 0.8, 0.0));
        let ctx = EffectSimContext {
            base_matrix: base_rot,
            editable_matrix: edit_tx,
            motion_transform_at: &motion_fn,
            world_time: 1.0,
            ..EffectSimContext::default()
        };
        let mut fire_ember = emitter();
        fire_ember["force_type"] = json!(1);
        fire_ember["force"] = json!([[0.0, 1.3, 0.0], [0.0, 1.3, 0.0]]);
        fire_ember["velocity"] = json!([[0.0, 0.4, 0.0], [0.0, 0.4, 0.0]]);
        fire_ember["life"] = json!([1.0, 1.0]);
        let res = effect_emitter_particles_with_context(
            &fire_ember,
            0,
            0.8,
            0.005,
            0,
            edit_tx * base_rot,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            64,
            LightningView { eye: Vec3::Z * 5.0, vertical_fov: 0.8, height: 480.0 },
            None,
            None,
            &ctx,
        );
        assert!(!res.billboards.is_empty());
        let c = Vec3::from_array(res.billboards[0].center);
        assert!((c.x - 0.4).abs() < 0.15, "buoyant ember must stay near hand x=0.4 despite 90deg blade rotation: {c:?}");
        assert!(c.y > 0.8 + 0.5, "buoyant ember must rise in world +Y: {c:?}");
    }

    #[test]
    fn infinite_torch5b_ribbon_stays_anchored_uses_logical_8x8_4pack_and_nit_hdr_gain() {
        let motion_fn = |_: f32| Mat4::IDENTITY;
        let base_rot = Mat4::from_rotation_z(std::f32::consts::FRAC_PI_2);
        let ctx = EffectSimContext {
            base_matrix: base_rot,
            motion_transform_at: &motion_fn,
            world_time: 2.5,
            ..EffectSimContext::default()
        };
        let view = LightningView {
            eye: Vec3::Z * 5.0,
            vertical_fov: 0.8,
            height: 480.0,
        };
        let mut torch5b = emitter();
        torch5b["kind"] = json!("ribbon");
        torch5b["infinite_life"] = json!(true);
        torch5b["burst"] = json!(16);
        torch5b["life"] = json!([1.7, 1.7]);
        torch5b["scale"] = json!([[0.65, 0.65, 0.65], [0.65, 0.65, 0.65]]);
        torch5b["particle_average_distance"] = json!([0.0028, 0.0759, 0.0043]);
        torch5b["force_type"] = json!(1);
        torch5b["force"] = json!([[0.0, 1.3, 0.0], [0.0, 1.3, 0.0]]);
        torch5b["texture_channels"] = json!(4);
        torch5b["sequence"] = json!([4, 4]);
        torch5b["logical_sequence"] = json!([8, 8]);
        torch5b["emissive_preset_nits"] = json!(3500.0);
        torch5b["precomputed_emissive"] = json!([3.08, 0.39, 0.011]);
        torch5b["temperature_lut"] = json!([[1.0, 0.1, 0.0, 0.5], [1.0, 0.8, 0.3, 1.0]]);
        torch5b["temperature_brightness"] = json!(2.4);
        torch5b["optical_flow_strength"] = json!(1.0);
        torch5b["depth_offset"] = json!(0.35);
        torch5b["depth_offset_is_temp"] = json!(true);

        let res = effect_emitter_particles_with_context(
            &torch5b, 0, 2.5, 0.005, 1, base_rot, Vec3::X, Vec3::Y, -Vec3::Z, 64, view, None, None, &ctx,
        );
        assert!(res.billboards.len() >= 10);
        let min_y = res.billboards.iter().map(|b| b.center[1]).fold(f32::INFINITY, f32::min);
        let max_y = res.billboards.iter().map(|b| b.center[1] + b.axis_up[1]).fold(f32::NEG_INFINITY, f32::max);
        let max_x = res.billboards.iter().map(|b| b.center[0].abs()).fold(0.0f32, f32::max);
        assert!(min_y.abs() < 0.1, "flame base must stay anchored near y=0 at t=2.5s: {min_y}");
        assert!(max_y - min_y > 0.9, "16-node flame must rise vertically ~1.14m: {min_y}..{max_y}");
        assert!(max_x < 0.35, "flame must not teleport laterally along rotated weapon axis: {max_x}");
        let b0 = &res.billboards[0];
        assert_eq!(b0.sequence_info[0], 8.0);
        assert_eq!(b0.sequence_info[1], 8.0);
        assert!(b0.fourpack_quad);
        assert!(b0.triangle_flipbook);
        assert!((b0.material.optical_flow_strength - 1.0).abs() < 1e-4);
        assert!((b0.material.temperature_brightness - 2.4).abs() < 1e-4);
        assert!(b0.material.depth_offset_is_temp);
        assert!(b0.colour[0] > 2.5 && (b0.colour[0] - b0.colour[2]).abs() < 1e-3,
            "LUT emitters emit neutral HDR scalar for per-pixel LUT tinting: {:?}", b0.colour);

        let mut firefly = emitter();
        firefly["blend"] = json!("additive");
        firefly["emissive_preset_nits"] = json!(4500.0);
        firefly["precomputed_emissive"] = json!([3296.8, 237.5, 5.3]);
        firefly["color_over_life"] = json!([[1.0, 1.0, 1.0], [1.0, 1.0, 1.0]]);
        let c = effect_billboard_colour(&firefly, 0.5, 1.0, 1.0);
        assert!(c[0] > 3.5, "Nit preset should boost HDR energy > 3.5: {c:?}");
        assert!(c[0] > c[1] * 8.0 && c[1] > c[2] * 10.0,
            "achromatic ramp should inherit warm chromaticity from precomputed_emissive: {c:?}");

        let mut smoke = emitter();
        smoke["blend"] = json!("alpha");
        smoke["emissive_preset_nits"] = json!(5000.0);
        smoke["color_over_life"] = json!([[0.6, 0.6, 0.6], [0.6, 0.6, 0.6]]);
        let sc = effect_billboard_colour(&smoke, 0.5, 1.0, 1.0);
        assert!(sc[0] <= 1.0, "alpha smoke must not be boosted by Nit emission preset: {sc:?}");

        let mut lightning = emitter();
        lightning["blend"] = json!("additive");
        lightning["emissive_preset_nits"] = json!(1000.0);
        lightning["color_over_life"] = json!([[0.0006, 0.0116, 0.0467], [0.0006, 0.0116, 0.0467]]);
        let lc = effect_billboard_colour(&lightning, 0.5, 1.0, 1.0);
        assert!(lc[2] > 2.5, "1000-nit lightning arc must scale into HDR glow > 2.5: {lc:?}");
        assert!(lc[2] > lc[1] * 3.0 && lc[1] > lc[0] * 10.0, "soft-knee HDR scaling must preserve blue hue: {lc:?}");
    }

    #[test]
    fn only_a_continuing_flipbook_blends_the_last_frame_into_the_first() {
        let mut e = emitter();
        e["sequence"] = json!([4, 1]);
        e["loop"] = json!(true);
        let last = draw(&e, 1.75)[0];
        assert_eq!(last.sequence_info, [4., 1., 3., 3.]);
        assert_eq!(last.frame_blend, 0.);
        e["sequence_play_speed"] = json!(2.);
        let midway = draw(&e, 0.875)[0];
        assert_eq!(midway.sequence_info, [4., 1., 3., 0.]);
        assert_eq!(midway.frame_blend, 0.5);
        assert_eq!(draw(&e, 1.875)[0].sequence_info, last.sequence_info);
        e["infinite_life"] = json!(true);
        assert_eq!(draw(&e, 1.875)[0].sequence_info, midway.sequence_info);
        e["initial_sequence_index"] = json!(2);
        assert_eq!(draw(&e, 0.)[0].sequence_info[2], 2.);
        e["logical_sequence"] = json!([4, 4]);
        e["sequence"] = json!([2, 2]);
        e["texture_channels"] = json!(4);
        assert_eq!(draw(&e, 0.)[0].uv_rect, [0., 0., 0.5, 0.5]);
    }

    #[test]
    fn flipbook_progress_uses_lifetime_cycles_and_caps_infinite_ribbon_rate_at_30fps() {
        let mut finite = emitter();
        finite["sequence"] = json!([8, 8]);
        finite["logical_sequence"] = json!([8, 8]);
        // `_sequencePlaySpeed = 1.0` means 1 cycle over the 4.0s particle life, not 1 cycle/sec.
        let p_quarter = flipbook_progress(&finite, 1.0, 4.0, 0.25, false, Some(1.0));
        assert!((p_quarter - 0.25).abs() < 1e-5, "expected 0.25 at 1s/4s life, got {p_quarter}");
        let p_double = flipbook_progress(&finite, 1.0, 4.0, 0.25, false, Some(2.0));
        assert!((p_double - 0.50).abs() < 1e-5, "expected 0.50 with speed 2.0, got {p_double}");

        let mut ribbon = emitter();
        ribbon["sequence"] = json!([8, 4]);
        ribbon["logical_sequence"] = json!([16, 8]);
        // 128-frame atlas with 0.32s authored life must pace across ~4.27s (30 FPS) rather than 400 FPS.
        let r1 = flipbook_progress(&ribbon, 1.0, 0.32, 0.0, true, None);
        assert!(
            (r1 - (1.0 / (128.0 / 30.0))).abs() < 1e-4,
            "128-frame infinite ribbon at t=1s should be ~7/30 through atlas (~0.234), got {r1}"
        );
    }

    #[test]
    fn vfx_fixes_mask_min_ra_distortion_only_loop_count_burst_and_fallback_guard() {
        let view = LightningView {
            eye: Vec3::Z * 5.0,
            vertical_fov: 0.8,
            height: 480.0,
        };
        let motion_fn = |_: f32| Mat4::IDENTITY;
        let ctx = EffectSimContext {
            motion_transform_at: &motion_fn,
            world_time: 0.5,
            ..EffectSimContext::default()
        };

        // 1. texture_is_mask == true with uploaded texture_index != 0 uses MASK_MIN_RA (channel 4).
        let mut mask_em = emitter();
        mask_em["texture_is_mask"] = json!(true);
        let mask_res = effect_emitter_particles_with_context(
            &mask_em, 0, 0.5, 0.01, 2, Mat4::IDENTITY, Vec3::X, Vec3::Y, -Vec3::Z, 64, view, None, None, &ctx,
        );
        assert_eq!(mask_res.billboards.len(), 1);
        assert_eq!(mask_res.billboards[0].texture_channel, 4);
        assert!(!mask_res.billboards[0].fourpack_quad);

        // 2. texture_index == 0 guard forces texture_channel = -1 and fourpack_quad = false.
        let mut fallback_em = emitter();
        fallback_em["texture_is_mask"] = json!(true);
        fallback_em["texture_channels"] = json!(4);
        fallback_em["sequence"] = json!([4, 4]);
        let fallback_res = effect_emitter_particles_with_context(
            &fallback_em, 0, 0.5, 0.01, 0, Mat4::IDENTITY, Vec3::X, Vec3::Y, -Vec3::Z, 64, view, None, None, &ctx,
        );
        assert_eq!(fallback_res.billboards.len(), 1);
        assert_eq!(fallback_res.billboards[0].texture_channel, -1);
        assert!(!fallback_res.billboards[0].fourpack_quad);

        // 3. distortion_only emits ONLY EffectBlendMode::Distortion (no Alpha quad) with strength >= 0.25.
        let mut dist_em = emitter();
        dist_em["distortion_only"] = json!(true);
        let dist_res = effect_emitter_particles_with_context(
            &dist_em, 0, 0.5, 0.01, 1, Mat4::IDENTITY, Vec3::X, Vec3::Y, -Vec3::Z, 64, view, None, None, &ctx,
        );
        assert_eq!(dist_res.billboards.len(), 1);
        assert_eq!(dist_res.billboards[0].blend, EffectBlendMode::Distortion);
        assert!(dist_res.billboards[0].material.distortion >= 0.25);

        // 4. loop_count == 1 plays once (spawn_time * 1), not twice; loop_count == 0 keeps 1 play.
        let mut loop_em = emitter();
        loop_em["loop"] = json!(false);
        loop_em["burst"] = json!(1);
        loop_em["life"] = json!([0.1, 0.1]);
        loop_em["bursts_per_second"] = json!(30.0);
        loop_em["spawn_time"] = json!(1.0);
        loop_em["loop_count"] = json!(1);
        assert!(draw(&loop_em, 1.5).is_empty());
        loop_em["loop_count"] = json!(0);
        assert!(draw(&loop_em, 1.5).is_empty());

        // 5. Normal quality (particle_limit = 256) allows burst > 64 (e.g. 128 Blood burst).
        let mut burst_em = emitter();
        burst_em["burst"] = json!(128);
        burst_em["max_particles"] = json!(256);
        let burst_res = effect_emitter_particles_with_context(
            &burst_em, 0, 0.5, 0.01, 1, Mat4::IDENTITY, Vec3::X, Vec3::Y, -Vec3::Z, 256, view, None, None, &ctx,
        );
        assert_eq!(burst_res.billboards.len(), 128);

        // 6. Mesh particle forwards flipbook sequence_info, uv_rect, frame_blend, and fourpack_quad.
        let mut mesh_em = emitter();
        mesh_em["kind"] = json!("mesh");
        mesh_em["texture"] = json!("effect/blood_atlas.dds");
        mesh_em["texture_channels"] = json!(4);
        mesh_em["sequence"] = json!([4, 4]);
        mesh_em["logical_sequence"] = json!([8, 8]);
        mesh_em["particle_vertices"] = json!([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]);
        mesh_em["particle_faces"] = json!([[0, 1, 2]]);
        let mesh_res = effect_emitter_particles_with_context(
            &mesh_em, 0, 0.5, 0.01, 1, Mat4::IDENTITY, Vec3::X, Vec3::Y, -Vec3::Z, 256, view, None, Some(0), &ctx,
        );
        assert_eq!(mesh_res.meshes.len(), 1);
        let p = &mesh_res.meshes[0].particle;
        assert_eq!(p.sequence_info[0], 8.0);
        assert_eq!(p.sequence_info[1], 8.0);
        assert!(p.sequence_info[2] > 0.0);
        assert_eq!((p.material_extra2[3] as u32) & 16u32, 16u32);

        // 7. Shock-style flipbook beam sets triangle_flipbook, preserves 0..1 vertical UVs, and boosts 60k nit blue.
        let mut shock_beam = emitter();
        shock_beam["kind"] = json!("beam");
        shock_beam["blend"] = json!("additive");
        shock_beam["sequence"] = json!([8, 1]);
        shock_beam["logical_sequence"] = json!([8, 1]);
        shock_beam["sequence_play_speed"] = json!(4.0);
        shock_beam["beam_length"] = json!(3.27);
        shock_beam["beam_width"] = json!(0.05);
        shock_beam["brightness"] = json!(0.5);
        shock_beam["emissive_preset_nits"] = json!(60000.0);
        shock_beam["color_over_life"] = json!([[0.0, 0.0, 0.00226], [0.0, 0.0, 0.00226]]);
        let beam_res = effect_emitter_particles_with_context(
            &shock_beam,
            0,
            0.25,
            0.01,
            1,
            Mat4::IDENTITY,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            256,
            view,
            None,
            None,
            &ctx,
        );
        assert!(!beam_res.billboards.is_empty());
        let tri = &beam_res.billboards[0];
        assert!(tri.triangle_flipbook);
        assert!(tri.material.beam);
        assert_eq!(tri.sequence_info[0], 8.0);
        assert!(
            tri.colour[2] > 2.0,
            "60k-nit beam blue should boost into HDR > 2.0: {:?}",
            tri.colour
        );
        let tri_uvs = tri.triangle_uvs.expect("beam triangle UVs");
        assert!((tri_uvs[0][0] - 0.0).abs() < 1e-5);
        assert!((tri_uvs[2][0] - 1.0).abs() < 1e-5);
        assert!((tri_uvs[0][1] - 1.0).abs() < 1e-5);

        // 8. Shock-style beam with spawn_volume_type == 6 and 3..6m band emits 0 on a 1m item and >0 on Test Shell.
        let mut shock_surface_beam = shock_beam.clone();
        shock_surface_beam["spawn_volume_type"] = json!(6);
        shock_surface_beam["spawn_volume_data"] = json!([0.0, 1.0, 6.0, 3.0]);
        shock_surface_beam["burst"] = json!(15);
        let item_scene = json!({
            "effects_overlay": {
                "spawn_surfaces": {
                    "item": {
                        "vertices": [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.5, 0.0]],
                        "normals": [[0.0, 0.0, 1.0], [0.0, 0.0, 1.0], [0.0, 0.0, 1.0]],
                        "faces": [[0, 1, 2]],
                        "areas": [0.25],
                    }
                },
                "emitters": [shock_surface_beam]
            }
        });
        let surfaces =
            crate::preview_effect_spawn::EffectSurfaces::read(&item_scene, &|| false).unwrap();
        let on_item = effect_emitter_particles_with_context(
            &item_scene["effects_overlay"]["emitters"][0],
            0,
            0.25,
            0.01,
            1,
            Mat4::IDENTITY,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            256,
            view,
            surfaces.select(0, 6, 0),
            None,
            &ctx,
        );
        assert!(
            on_item.billboards.is_empty(),
            "1m item cannot satisfy 3m inner radius"
        );
        let on_shell = effect_emitter_particles_with_context(
            &item_scene["effects_overlay"]["emitters"][0],
            0,
            0.25,
            0.01,
            1,
            Mat4::IDENTITY,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            256,
            view,
            surfaces.select(0, 6, 3),
            None,
            &ctx,
        );
        assert!(
            !on_shell.billboards.is_empty(),
            "Test Shell should produce beam triangles for 3..6m band"
        );

        // 9. Quantized float16-underflowed beam colour recovers cyan-blue chromaticity and
        // surface BeamExtension emits tangent-distributed curved arcs without a ghost pass.
        let mut shock_arc = shock_surface_beam.clone();
        shock_arc["burst"] = json!(8);
        shock_arc["burst_min"] = json!(8);
        shock_arc["segment_count"] = json!(2);
        shock_arc["beam_length"] = json!(1.5);
        shock_arc["beam_width"] = json!(0.6);
        shock_arc["beam_curve_height"] = json!(0.75);
        shock_arc["beam_curve_power"] = json!(0.5);
        shock_arc["precomputed_emissive"] = json!([1.61, 6.97, 25.65]);
        let arc_scene = json!({
            "effects_overlay": {
                "emitters": [shock_arc]
            }
        });
        let arc_surfaces =
            crate::preview_effect_spawn::EffectSurfaces::read(&arc_scene, &|| false).unwrap();
        let arc_res = effect_emitter_particles_with_context(
            &arc_scene["effects_overlay"]["emitters"][0],
            0,
            0.25,
            0.01,
            1,
            Mat4::IDENTITY,
            Vec3::X,
            Vec3::Y,
            -Vec3::Z,
            256,
            view,
            arc_surfaces.select(0, 6, 3),
            None,
            &ctx,
        );
        assert!(
            !arc_res.billboards.is_empty(),
            "curved BeamExtension arcs should emit on Test Shell"
        );
        // segment_count 2 clamps to 6 segments * 2 crossed cards * 2 triangles = 24 triangles per beam (no 2nd ghost pass).
        assert_eq!(arc_res.billboards.len() % 24, 0);
        let first_col = arc_res.billboards[0].colour;
        assert!(
            first_col[0] > 0.05 && first_col[1] > 0.5 && first_col[2] > 2.0,
            "tiny underflowed blue curve should recover cyan-blue chromaticity from precomputed_emissive: {first_col:?}"
        );
        let has_horizontal_spread = arc_res
            .billboards
            .iter()
            .any(|tri| tri.axis_right[0].abs() > 0.05 || tri.axis_right[2].abs() > 0.05);
        assert!(
            has_horizontal_spread,
            "surface BeamExtension arcs should orient along surface tangents rather than a single +Y stick"
        );
    }
}
