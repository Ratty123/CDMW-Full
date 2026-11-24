//! Deterministic 3D value/gradient noise and fBM for procedural fills.

use glam::Vec3;

#[inline]
fn hash_u32(mut x: u32) -> u32 {
    x ^= x >> 16;
    x = x.wrapping_mul(0x7feb_352d);
    x ^= x >> 15;
    x = x.wrapping_mul(0x846c_a68b);
    x ^= x >> 16;
    x
}

#[inline]
fn lattice_hash(ix: i32, iy: i32, iz: i32, seed: u32) -> f32 {
    let h = hash_u32(
        ((ix as u32)
            .wrapping_mul(374_761_393)
            .wrapping_add((iy as u32).wrapping_mul(668_265_263))
            .wrapping_add((iz as u32).wrapping_mul(2_147_483_647)))
            ^ seed.wrapping_mul(1_597_334_677),
    );
    (h & 0x00ff_ffff) as f32 / 16_777_215.0
}

#[inline]
fn smoothstep(t: f32) -> f32 {
    t * t * (3.0 - 2.0 * t)
}

#[inline]
fn lerp(a: f32, b: f32, t: f32) -> f32 {
    a + (b - a) * t
}

/// Deterministic trilinear value noise in `[0.0, 1.0]`.
#[must_use]
pub fn value_noise_3d(pos: Vec3, seed: u32) -> f32 {
    let fx = pos.x.floor();
    let fy = pos.y.floor();
    let fz = pos.z.floor();
    let ix = fx as i32;
    let iy = fy as i32;
    let iz = fz as i32;

    let ux = smoothstep(pos.x - fx);
    let uy = smoothstep(pos.y - fy);
    let uz = smoothstep(pos.z - fz);

    let c000 = lattice_hash(ix, iy, iz, seed);
    let c100 = lattice_hash(ix + 1, iy, iz, seed);
    let c010 = lattice_hash(ix, iy + 1, iz, seed);
    let c110 = lattice_hash(ix + 1, iy + 1, iz, seed);
    let c001 = lattice_hash(ix, iy, iz + 1, seed);
    let c101 = lattice_hash(ix + 1, iy, iz + 1, seed);
    let c011 = lattice_hash(ix, iy + 1, iz + 1, seed);
    let c111 = lattice_hash(ix + 1, iy + 1, iz + 1, seed);

    let x00 = lerp(c000, c100, ux);
    let x10 = lerp(c010, c110, ux);
    let x01 = lerp(c001, c101, ux);
    let x11 = lerp(c011, c111, ux);
    let y0 = lerp(x00, x10, uy);
    let y1 = lerp(x01, x11, uy);
    lerp(y0, y1, uz)
}

/// Deterministic multi-octave fractal Brownian motion in `[0.0, 1.0]`.
#[must_use]
pub fn fbm_3d(pos: Vec3, octaves: u32, lacunarity: f32, gain: f32, seed: u32) -> f32 {
    let count = octaves.clamp(1, 8);
    let mut sum = 0.0_f32;
    let mut norm = 0.0_f32;
    let mut amplitude = 1.0_f32;
    let mut frequency = 1.0_f32;
    for octave in 0..count {
        sum += amplitude * value_noise_3d(pos * frequency, seed.wrapping_add(octave * 101));
        norm += amplitude;
        amplitude *= gain;
        frequency *= lacunarity;
    }
    if norm > 0.0 {
        (sum / norm).clamp(0.0, 1.0)
    } else {
        0.5
    }
}
