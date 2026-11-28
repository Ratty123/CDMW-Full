//! Deterministic, bounded simulation of decoded preview effects.
use crate::preview_effect_lightning::{LightningMaterial, LightningParticle, LightningView};
use crate::preview_effect_spawn::{
    BirthSamples, Surface, half_precision, mesh_birth_rotation, preview_random_seed,
};
use cdmw_render_wgpu::{
    EffectBillboardInstance, EffectBlendMode, EffectLineVertex, EffectParticleMaterial,
};
use glam::{EulerRot, Mat4, Quat, Vec3};
use serde_json::Value;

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
        // Studio keeps the viewport's own colour.
        _ => None,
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

/// One approximate point light standing in for the visible additive light:
/// placed at the luminance-weighted centre of those particles, coloured by
/// their mean hue. `None` when the stage light is off or nothing glows.
pub(crate) fn emitter_point_light(
    display: Option<&Value>,
    particles: &[EffectBillboardInstance],
    framing_extent: f32,
) -> Option<cdmw_render_wgpu::EffectPointLight> {
    let settings = display.and_then(|value| value.get("effect_emitter_light"))?;
    if !settings
        .get("enabled")
        .and_then(Value::as_bool)
        .unwrap_or(false)
    {
        return None;
    }
    let number = |key: &str, fallback: f32| {
        settings
            .get(key)
            .and_then(Value::as_f64)
            .map(|value| value as f32)
            .filter(|value| value.is_finite())
            .unwrap_or(fallback)
    };
    let mut weight_sum = 0.0f32;
    let mut position = Vec3::ZERO;
    let mut colour = Vec3::ZERO;
    for particle in particles
        .iter()
        .filter(|particle| particle.blend == EffectBlendMode::Additive)
    {
        let rgb =
            Vec3::new(particle.colour[0], particle.colour[1], particle.colour[2]).max(Vec3::ZERO);
        let weight =
            (rgb.dot(Vec3::new(0.2126, 0.7152, 0.0722)) * particle.colour[3].max(0.0)).min(64.0);
        if weight.is_nan() || weight <= 0.0 || !Vec3::from_array(particle.center).is_finite() {
            continue;
        }
        weight_sum += weight;
        position += Vec3::from_array(particle.center) * weight;
        colour += rgb * weight;
    }
    if weight_sum <= 1.0e-6 {
        return None;
    }
    let mean = colour / weight_sum;
    let peak = mean.max_element().max(1.0e-6);
    let extent = framing_extent.abs().max(0.01);
    Some(cdmw_render_wgpu::EffectPointLight {
        position: (position / weight_sum).to_array(),
        radius: number("radius", extent * 1.5).clamp(extent * 0.05, extent * 20.0),
        colour: (mean / peak).to_array(),
        intensity: number("intensity", 1.5).clamp(0.0, 16.0),
    })
}

/// The emitter's secondary `.paem` layer at one particle's age.
///
/// `emitter["secondary"]` is written by the Python effect model from material
/// parameters whose names identify a noise, distortion, dissolve or Fresnel
/// input. Everything here is an approximation of the game's material graph:
/// scroll is linear in age, dissolve follows its sampled curve over life, and
/// a missing block draws the sprite alone.
pub(crate) fn particle_material(
    emitter: &Value,
    age: f32,
    progress: f32,
) -> EffectParticleMaterial {
    let Some(secondary) = emitter.get("secondary").filter(|value| value.is_object()) else {
        return EffectParticleMaterial::default();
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
    EffectParticleMaterial {
        secondary_offset: [wrap(scroll_u * age), wrap(scroll_v * age)],
        secondary_scale: number("scale").clamp(0.0, 64.0),
        distortion: number("distortion").clamp(-1.0, 1.0),
        dissolve: if dissolve.is_finite() {
            dissolve.clamp(0.0, 1.0)
        } else {
            0.0
        },
        dissolve_edge: number("dissolve_edge").clamp(0.0, 1.0),
        fresnel_power: if fresnel.is_finite() {
            fresnel.clamp(0.0, 16.0)
        } else {
            0.0
        },
        // The shipped alpha test cuts the sprite's own coverage, not a noise field.
        dissolve_by_coverage: secondary.get("dissolve_source").and_then(Value::as_str)
            == Some("alpha_test"),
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

fn effect_billboard_colour(
    emitter: &Value,
    progress: f32,
    alpha: f32,
    brightness: f32,
) -> [f32; 4] {
    let life_colour = if emitter.get("color_over_life").is_some() {
        color_curve_sample(emitter.get("color_over_life"), progress)
    } else {
        vec3_value(emitter.get("emissive_color"), Vec3::ONE)
    };
    let colour = (life_colour * brightness.max(0.0)).clamp(Vec3::ZERO, Vec3::splat(64.0));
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

fn effect_spawn_position(emitter: &Value, seed: f32) -> Vec3 {
    let spawn_type = emitter["spawn_volume_type"].as_u64();
    if spawn_type == Some(0) {
        // Explicit point mode must not keep an inherited surface point cloud.
        let transform = emitter["spawn_volume_transform"].as_array();
        return transform
            .filter(|v| v.len() == 16)
            .map(|v| {
                Vec3::new(
                    v[12].as_f64().unwrap_or(0.) as f32,
                    v[13].as_f64().unwrap_or(0.) as f32,
                    v[14].as_f64().unwrap_or(0.) as f32,
                )
            })
            .filter(|v| v.is_finite())
            .unwrap_or(Vec3::ZERO);
    }
    if let Some(kind @ 1..=4) = spawn_type
        && let Some(values) = emitter.get("spawn_volume_data").and_then(Value::as_array)
        && values.len() >= 3
    {
        let read_at = |i: usize| -> f32 {
            values
                .get(i)
                .and_then(Value::as_f64)
                .map(|v| v as f32)
                .filter(|v| v.is_finite())
                .unwrap_or(0.0)
                .abs()
        };
        let (d0, d1, d2) = (read_at(0), read_at(1), read_at(2));
        if d0 > 1.0e-6 || d1 > 1.0e-6 || d2 > 1.0e-6 {
            let tau = std::f32::consts::TAU;
            let local = match kind {
                // 1: Box half-extents (x, y, z)
                1 => Vec3::new(
                    seed_signed(seed + 1.37) * d0,
                    seed_signed(seed + 4.11) * d1,
                    seed_signed(seed + 7.93) * d2,
                ),
                // 2: Sphere / shell (outer=max(d0, d1), inner=min(d2, outer))
                2 => {
                    let outer = d0.max(d1);
                    let inner = d2.clamp(0.0, outer);
                    let z = seed_signed(seed + 1.37).clamp(-1.0, 1.0);
                    let theta = seed_unit(seed + 4.11) * tau;
                    let xy = (1.0 - z * z).max(0.0).sqrt();
                    let radius = inner + (outer - inner) * seed_unit(seed + 7.93).cbrt();
                    Vec3::new(xy * theta.cos(), z, xy * theta.sin()) * radius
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
                // 4: Cone (half-angle deg=d0, height=max(d1, d2))
                _ => {
                    let half_angle = d0.clamp(1.0, 89.0).to_radians();
                    let height = d1.max(d2).max(0.05);
                    let h_frac = seed_unit(seed + 1.37).cbrt();
                    let max_r = height * h_frac * half_angle.tan();
                    let radius = max_r * seed_unit(seed + 7.93).sqrt();
                    let theta = seed_unit(seed + 4.11) * tau;
                    Vec3::new(radius * theta.cos(), height * h_frac, radius * theta.sin())
                }
            };
            return volume_transform_matrix(emitter).map_or(local, |m| m.transform_point3(local));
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
    Vec3::new(
        seed_signed(seed + 1.37) * spread.x,
        seed_signed(seed + 4.11) * spread.y,
        seed_signed(seed + 7.93) * spread.z,
    )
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

fn effect_sequence_uv(emitter: &Value, progress: f32) -> [f32; 4] {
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
    let cell_count = columns.saturating_mul(rows).max(1);
    let frame =
        ((progress.clamp(0.0, 0.999_999) * cell_count as f32).floor() as u32).min(cell_count - 1);
    let column = frame % columns;
    let row = frame / columns;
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

#[derive(Default)]
pub(crate) struct EffectEmission {
    pub billboards: Vec<EffectBillboardInstance>,
    pub meshes: Vec<cdmw_render_wgpu::EffectMeshInstance>,
}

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
    // Never substitute crosses or sprites for unavailable mesh geometry. A
    // complete shipped lightning pack must fit even at the lowest quality.
    if faces == 0 || faces > 8192 {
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
                64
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
    let repeats = emitter
        .get("loop_count")
        .and_then(Value::as_i64)
        .unwrap_or(0)
        .clamp(0, 1000);
    let spawn_time = spawn_time * (repeats + 1) as f32;
    let last_birth = if looping {
        simulation_time
    } else {
        simulation_time.min(spawn_time)
    };
    let mut newest_burst = (last_birth / interval).floor() as i64;
    let burst_history = if infinite_life {
        // Infinite particles retain their original births and random seeds;
        // they do not continuously respawn when their curve period expires.
        // Rejected native surface births retain their slots when life is
        // infinite (GPUParticleUpdateCS %25411..25446). Draw quality must not
        // shrink that reservation or change which births were attempted.
        let capacity = if native_surface_birth {
            authored_maximum
        } else {
            maximum
        };
        let capacity_bursts = capacity.div_ceil(burst).max(1);
        newest_burst = newest_burst.min(capacity_bursts.saturating_sub(1) as i64);
        capacity_bursts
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
    // Older preview descriptors omit this field and retain camera-facing sprites.
    let follows_placement = emitter.get("alignment_mode").and_then(Value::as_u64) == Some(0);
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
    let scene_scale = (model_matrix.transform_vector3(Vec3::X).length()
        + model_matrix.transform_vector3(Vec3::Y).length()
        + model_matrix.transform_vector3(Vec3::Z).length())
        / 3.0;
    let scene_scale = scene_scale.max(1.0e-6);
    let lightning = LightningMaterial::read(emitter);
    let mut instances = Vec::new();
    let mut mesh_instances = Vec::new();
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
        (age >= 0.0 && (infinite_life || age <= longest_life + particle_delay_span))
            .then_some((burst_index, age))
    };
    // Thin over the bursts still alive. Counting expired ones too halved a
    // one-particle pool (1.5 s life every 1.6 s) and blinked it off for seconds.
    let candidates = burst
        .saturating_mul(
            (0..burst_history)
                .filter(|history| live_burst(*history).is_some())
                .count(),
        )
        .max(1);
    let keep_fraction = (maximum as f64 / candidates as f64).min(1.0);
    'bursts: for history in (0..burst_history).rev() {
        let Some((burst_index, age)) = live_burst(history) else {
            continue;
        };
        let minimum_burst = emitter
            .get("burst_min")
            .and_then(Value::as_u64)
            .unwrap_or(burst as u64)
            .min(burst as u64) as usize;
        let actual_burst = minimum_burst
            + (seed_unit(emitter_index as f32 * 173.17 + burst_index as f32 * 19.91)
                * (burst - minimum_burst + 1) as f32)
                .floor() as usize;
        for particle in 0..actual_burst.min(burst) {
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
            // Every 1/keep_fraction-th spawn, not a random subset: kept ages stay evenly
            // spread, and a pool smaller than its live spawns shows exactly its size
            // (alternate bursts for a 10 s life every 5 s) instead of sometimes none.
            let order = burst_index as f64 * burst as f64 + particle as f64;
            if !surface_spawn
                && ((order + 1.0) * keep_fraction).floor() <= (order * keep_fraction).floor()
            {
                continue;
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
            let (origin, surface_scale) = if surface_spawn {
                let (surface, world_space) = spawn_surface.expect("surface admitted above");
                let Some(sample) = surface.sample(
                    emitter,
                    model_matrix,
                    world_space,
                    slot,
                    native_seed,
                    birth_samples.as_ref(),
                ) else {
                    continue;
                };
                (sample.position, sample.scale)
            } else {
                (effect_spawn_position(emitter, seed), 1.)
            };
            let acceleration = effect_force(emitter, seed);
            let initial_velocity = effect_range(emitter.get("velocity"), seed + 11.1, Vec3::ZERO);
            // Without curve repeat an infinite particle's curves stop at the end of
            // its authored life. Its motion is held there too: nothing decoded
            // continues the drift, and continuing it carried shipped torch flames
            // (16 sprites, 0.32 s life, 2.5 m/s^2 lift) out of frame within a second.
            let held = infinite_life && !repeat_curves && age > life;
            let (local_center, velocity) = limited_particle_kinematics(
                origin,
                initial_velocity,
                acceleration,
                damping,
                if held { life } else { age },
                speed_limit,
            );
            let velocity = if held { Vec3::ZERO } else { velocity };
            let turbulence = emitter
                .get("turbulence")
                .or_else(|| emitter.get("curl_strength"))
                .and_then(Value::as_f64)
                .map(|v| v as f32)
                .filter(|v| v.is_finite())
                .unwrap_or(0.0)
                .max(0.0);
            let local_center = if !held && !surface_spawn && turbulence > 1.0e-5 && age > 0.0 {
                let amp = turbulence * (age / life.max(0.05)).clamp(0.0, 1.5);
                local_center
                    + Vec3::new(
                        (age * 5.1 + seed * 1.7).sin(),
                        (age * 4.3 + seed * 2.9).cos() * 0.65,
                        (age * 5.7 + seed * 3.3).cos(),
                    ) * amp
            } else {
                local_center
            };
            let center = model_matrix.transform_point3(local_center);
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
            let initial_scale = (scale_low
                + (scale_high - scale_low)
                    * birth_samples
                        .as_ref()
                        .map_or_else(|| Vec3::splat(seed_unit(seed + 0.91)), |v| v.scale))
                * surface_scale;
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
            // A held particle keeps playing its flipbook once per authored life. Its
            // frame rule is not decoded; shipped looping sequences such as the torch
            // flame have no fade-out cell, so a frozen last frame read as a still image.
            let sequence_progress = if held { (age / life).fract() } else { progress };
            let uv_rect = effect_sequence_uv(emitter, sequence_progress);
            let cells = (uv_rect[2] * uv_rect[3]).recip();
            let frame_blend = (sequence_progress.clamp(0.0, 0.999_999) * cells).fract();
            let texture_channel =
                if emitter.get("texture_channels").and_then(Value::as_u64) == Some(4) {
                    (seed_unit(seed + 37.1) * 4.0).floor().min(3.0) as i32
                } else if emitter.get("texture_is_mask").and_then(Value::as_bool) == Some(true) {
                    0
                } else if kind == "mesh"
                    && emitter
                        .get("texture")
                        .and_then(Value::as_str)
                        .is_none_or(str::is_empty)
                {
                    -2 // An untextured mesh is opaque white, not a soft sprite.
                } else {
                    -1
                };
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
                let rotation = if native_surface_birth {
                    mesh_birth_rotation(angles)
                } else {
                    Quat::from_euler(EulerRot::XYZ, angles.x, angles.y, angles.z)
                };
                let transform = model_matrix
                    * Mat4::from_scale_rotation_translation(size, rotation, local_center)
                    * Mat4::from_translation(vec3_value(emitter.get("pivot_offset"), Vec3::ZERO));
                if let Some(mesh_index) = mesh_index {
                    mesh_instances.push(cdmw_render_wgpu::EffectMeshInstance {
                        mesh_index,
                        depth: (center - lightning_view.eye).dot(camera_forward),
                        particle: cdmw_render_wgpu::EffectMeshParticle {
                            transform: transform.to_cols_array_2d(),
                            colour,
                            scale_age: [size.x, size.y, size.z, progress],
                            // The native VS reads _particleID at byte 108,
                            // not the birth generator's evolving random state.
                            seed: [slot, 0, 0, 0],
                            parent_scale: [
                                model_matrix.x_axis.length(),
                                model_matrix.y_axis.length(),
                                model_matrix.z_axis.length(),
                                0.,
                            ],
                            parent_origin: model_matrix.w_axis.to_array(),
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
                                    parent: model_matrix,
                                    transform,
                                    view: lightning_view,
                                },
                            )
                        }),
                    );
                }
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
                let beam_delta = model_matrix.transform_vector3(local_axis * length);
                let world_length = beam_delta.length().max(radius * scene_scale * 2.0);
                let side = beam_delta
                    .normalize_or(Vec3::Y)
                    .cross(camera_forward)
                    .normalize_or(camera_right);
                let segments = 12usize;
                let mut previous = center;
                for segment in 1..=segments {
                    if instances.len() >= max_instances_per_emitter {
                        break;
                    }
                    let fraction = segment as f32 / segments as f32;
                    let mid_fraction = (segment as f32 - 0.5) / segments as f32;
                    let current = center
                        + beam_delta * fraction
                        + side
                            * seed_signed(seed + segment as f32 * 5.19)
                            * world_length
                            * jitter
                            * (std::f32::consts::PI * fraction).sin();
                    let segment_axis = current - previous;
                    let taper = 0.25
                        + 0.90
                            * (std::f32::consts::PI * mid_fraction)
                                .sin()
                                .max(0.0)
                                .powf(0.5);
                    let ribbon_up = camera_forward.cross(segment_axis).normalize_or(camera_up)
                        * (width * taper)
                        * scene_scale;
                    let uv_u0 = uv_rect[0] + uv_rect[2] * (segment - 1) as f32 / segments as f32;
                    let uv_du = uv_rect[2] / segments as f32;
                    instances.push(EffectBillboardInstance {
                        center: ((previous + current) * 0.5).to_array(),
                        axis_right: (segment_axis * 0.5).to_array(),
                        axis_up: ribbon_up.to_array(),
                        colour,
                        uv_rect: [uv_u0, uv_rect[1], uv_du, uv_rect[3]],
                        texture_channel,
                        frame_blend: 0.0,
                        triangle_uvs: None,
                        texture_index,
                        blend,
                        depth: 0.0,
                        material,
                    });
                    if blend == EffectBlendMode::Additive
                        && instances.len() < max_instances_per_emitter
                    {
                        let hot_colour = [
                            (colour[0] * 1.65).min(64.0),
                            (colour[1] * 1.65).min(64.0),
                            (colour[2] * 1.65).min(64.0),
                            colour[3],
                        ];
                        instances.push(EffectBillboardInstance {
                            center: ((previous + current) * 0.5).to_array(),
                            axis_right: (segment_axis * 0.5).to_array(),
                            axis_up: (ribbon_up * 0.42).to_array(),
                            colour: hot_colour,
                            uv_rect: [uv_u0, uv_rect[1], uv_du, uv_rect[3]],
                            texture_channel,
                            frame_blend: 0.0,
                            triangle_uvs: None,
                            texture_index,
                            blend,
                            depth: 0.0,
                            material,
                        });
                    }
                    previous = current;
                }
            } else {
                let angle = (rotation_low
                    + (rotation_high - rotation_low) * seed_unit(seed + 23.3))
                .to_radians();
                let (mut right_axis, mut up_axis) = if follows_placement {
                    // Native ParticleAlignMode 0 keeps the particle basis; mode 1
                    // removes the emitter basis to face the view. Keep placement
                    // and authored XYZ rotation together, including scale once.
                    let angles = effect_range(
                        emitter.get("rotation_3d"),
                        seed + 23.3,
                        Vec3::new(0.0, 0.0, angle.to_degrees()),
                    ) * (std::f32::consts::PI / 180.0);
                    let rotation = Quat::from_euler(EulerRot::XYZ, angles.x, angles.y, angles.z);
                    (
                        model_matrix.transform_vector3(rotation * Vec3::X),
                        model_matrix.transform_vector3(rotation * Vec3::Y),
                    )
                } else {
                    (
                        (camera_right * angle.cos() + camera_up * angle.sin()) * scene_scale,
                        (-camera_right * angle.sin() + camera_up * angle.cos()) * scene_scale,
                    )
                };
                let world_velocity = model_matrix.transform_vector3(velocity);
                let projected_velocity =
                    world_velocity - camera_forward * world_velocity.dot(camera_forward);
                let stretch = 1.0 + projected_velocity.length() * velocity_stretch;
                if !follows_placement
                    && velocity_stretch > 0.0
                    && projected_velocity.length_squared() > 1.0e-8
                {
                    let up_direction = projected_velocity.normalize();
                    right_axis = up_direction
                        .cross(camera_forward)
                        .normalize_or(right_axis.normalize_or(camera_right))
                        * scene_scale;
                    up_axis = up_direction * scene_scale;
                }
                instances.push(EffectBillboardInstance {
                    center: center.to_array(),
                    // Authored particle scale is the full quad size. The draw
                    // shader expands these axes with corners at -1 and +1.
                    axis_right: (right_axis * size.x * 0.5).to_array(),
                    axis_up: (up_axis * size.y * stretch.clamp(1.0, 20.0) * 0.5).to_array(),
                    colour,
                    uv_rect,
                    texture_channel,
                    frame_blend,
                    triangle_uvs: None,
                    texture_index,
                    blend,
                    depth: 0.0,
                    material,
                });
            }
            emitted += 1;
        }
    }
    EffectEmission {
        billboards: instances,
        meshes: mesh_instances,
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
            let p1 = effect_spawn_position(&e, 1.25);
            let p2 = effect_spawn_position(&e, 7.75);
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
        assert_eq!(ribbon.len(), 24);
        let tip_up = Vec3::from_array(ribbon[0].axis_up).length();
        let mid_up = Vec3::from_array(ribbon[10].axis_up).length();
        assert!(
            mid_up > tip_up,
            "tapered beam should be wider at mid-span ({mid_up} vs {tip_up})"
        );
        assert!(
            ribbon[1].colour[0] > ribbon[0].colour[0],
            "hot core should glow brighter than outer ribbon"
        );
    }
}
