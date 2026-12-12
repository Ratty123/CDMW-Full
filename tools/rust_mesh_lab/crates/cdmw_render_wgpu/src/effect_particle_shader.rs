// Dedicated particle bindings; kept in Rust source so build provenance includes the shader.
pub(super) const SHADER: &str = r#"struct CameraUniform {
    view_projection: mat4x4<f32>,
    view_mode: u32,
    output_is_srgb: u32,
    lighting_preset: u32,
    material_time: f32,
    wire_colour: vec4<f32>,
    point_colour: vec4<f32>,
    view_direction: vec4<f32>,
    camera_right: vec4<f32>,
    camera_up: vec4<f32>,
    scene_model: mat4x4<f32>,
    scene_normal: mat4x4<f32>,
    preview_light: vec4<f32>,
    preview_settings: vec4<f32>,
    effect_light_position: vec4<f32>,
    effect_light_colour: vec4<f32>,
    dye_test: array<vec4<f32>, 3>,
    effect_extra_lights_position: array<vec4<f32>, 3>,
    effect_extra_lights_colour: array<vec4<f32>, 3>,
    stage_lighting: vec4<f32>,
};


@group(0) @binding(0) var<uniform> camera: CameraUniform;
@group(1) @binding(0) var effect_sprite: texture_2d<f32>;
@group(1) @binding(1) var effect_sampler: sampler;
// Secondary .paem texture (noise, distortion or dissolve mask).
@group(1) @binding(2) var effect_secondary: texture_2d<f32>;
@group(1) @binding(3) var effect_mask: texture_2d<f32>;
@group(1) @binding(4) var effect_companion: texture_2d<f32>;
@group(1) @binding(5) var effect_repeat_sampler: sampler;
@group(1) @binding(6) var effect_optical_flow: texture_2d<f32>;
@group(1) @binding(7) var effect_depth_temp: texture_2d<f32>;
@group(1) @binding(8) var effect_temp_lut: texture_2d<f32>;
struct EffectDepth {
    inverse_view_projection: mat4x4<f32>,
    viewport: vec4<f32>,
};
@group(2) @binding(0) var effect_scene_depth: texture_depth_2d;
@group(2) @binding(1) var<uniform> effect_depth: EffectDepth;

fn linear_to_srgb(value: vec3<f32>) -> vec3<f32> {
    let bounded = max(value, vec3<f32>(0.0));
    let lower = bounded * 12.92;
    let upper = 1.055 * pow(bounded, vec3<f32>(1.0 / 2.4)) - vec3<f32>(0.055);
    return select(upper, lower, bounded <= vec3<f32>(0.0031308));
}

fn srgb_to_linear(value: vec3<f32>) -> vec3<f32> {
    let bounded = clamp(value, vec3<f32>(0.0), vec3<f32>(1.0));
    let lower = bounded / 12.92;
    let upper = pow((bounded + vec3<f32>(0.055)) / 1.055, vec3<f32>(2.4));
    return select(upper, lower, bounded <= vec3<f32>(0.04045));
}

fn linear_to_srgb_scalar(value: f32) -> f32 {
    let bounded = max(value, 0.0);
    return select(1.055 * pow(bounded, 1.0 / 2.4) - 0.055, bounded * 12.92, bounded <= 0.0031308);
}

fn srgb_to_linear_scalar(value: f32) -> f32 {
    let bounded = clamp(value, 0.0, 1.0);
    return select(pow((bounded + 0.055) / 1.055, 2.4), bounded / 12.92, bounded <= 0.04045);
}

fn present(linear_rgb: vec3<f32>, alpha: f32) -> vec4<f32> {
    let bounded = max(linear_rgb, vec3<f32>(0.0));
    let rgb = select(linear_to_srgb(bounded), bounded, camera.output_is_srgb != 0u);
    return vec4<f32>(clamp(rgb, vec3<f32>(0.0), vec3<f32>(1.0)), alpha);
}

fn present_srgb(display_rgb: vec3<f32>, alpha: f32) -> vec4<f32> {
    return present(srgb_to_linear(display_rgb), alpha);
}

// Replaced with `true` for the shared Rgba16Float VFX pass: fragments then write
// premultiplied linear light and the composite applies ACES once, after blending.
const EFFECT_HDR_OUTPUT: bool = false;
// Replaced with `true` for additive HDR pipelines so soft-edged sprites retain
// full unclamped energy before blending instead of being crushed by aces_inverse.
const EFFECT_HDR_ADDITIVE: bool = false;

fn aces_tone_map(value: f32) -> f32 {
    let x = max(value, 0.0);
    return clamp((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0);
}

// The input that `aces_tone_map` maps to `value` (the positive root of its rational
// fit). The HDR alpha pass stores a translucent fragment as the light whose tone map
// is the LDR result, so alpha 0.5 is not brightened by the concave curve after blending.
fn aces_inverse(value: f32) -> f32 {
    let y = clamp(value, 0.0, 0.999);
    let a = 2.51 - 2.43 * y;
    let b = 0.03 - 0.59 * y;
    return max((-b + sqrt(b * b + 0.56 * a * y)) / (2.0 * a), 0.0);
}

struct EffectParticleOut {
    @builtin(position) position: vec4<f32>,
    @location(0) uv: vec2<f32>,
    @location(1) colour: vec4<f32>,
    @location(2) @interpolate(flat) uv_rect: vec4<f32>,
    @location(3) @interpolate(flat) sprite_options: vec3<f32>,
    @location(4) world: vec3<f32>,
    @location(5) @interpolate(flat) soft_range: f32,
    // x,y: secondary UV offset (scroll x age), z: dissolve threshold, w: signed Fresnel power.
    @location(6) @interpolate(flat) material: vec4<f32>,
    // x: distortion strength, y: dissolve edge width (negative: erode the sprite's own
    // coverage, the shipped alpha test, instead of the secondary value), z: secondary
    // scale, w: packed flags (bit0: secondary tex, bit1: mask tex, bit2..3: companion mode).
    @location(7) @interpolate(flat) material_extra: vec4<f32>,
    // Triangle facing for Fresnel: |dot(normal, view)| for mesh triangles, -1 for
    // camera-facing quads, which have no surface normal and are never masked.
    @location(8) facing: f32,
    // x,y: mask UV offset, z,w: mask UV scale.
    @location(9) @interpolate(flat) material_mask: vec4<f32>,
    // x: emissive exponent, y: fresnel emissive, z: soft depth bias, w: lit smoke strength.
    @location(10) @interpolate(flat) material_shading: vec4<f32>,
    // xy: primary UV tiling, zw: primary UV offset.
    @location(11) @interpolate(flat) material_uv: vec4<f32>,
    // World-space normal for lit particles/meshes when facing >= 0.
    @location(12) world_normal: vec3<f32>,
    // [logical_cols, logical_rows, frame_a, frame_b] when x > 0.
    @location(13) @interpolate(flat) sequence_info: vec4<f32>,
    // x: optical_flow_strength, y: temperature_brightness, z: depth_offset, w: extra2_flags
    // Bits 10, 11 and 12 mark packed opacity, an sRGB opacity view and beam geometry.
    @location(14) @interpolate(flat) material_extra2: vec4<f32>,
};

@vertex
fn vs_effect_particle(
    @location(0) corner: vec2<f32>,
    @location(1) uv: vec2<f32>,
    @location(2) center: vec3<f32>,
    @location(3) axis_right: vec3<f32>,
    @location(4) axis_up: vec3<f32>,
    @location(5) colour: vec4<f32>,
    @location(6) uv_rect: vec4<f32>,
    @location(7) sprite_options: vec4<f32>,
    @location(8) third_uv: vec2<f32>,
    @location(9) material: vec4<f32>,
    @location(10) material_extra: vec4<f32>,
    @location(11) material_mask: vec4<f32>,
    @location(12) material_shading: vec4<f32>,
    @location(13) material_uv: vec4<f32>,
    @location(14) sequence_info: vec4<f32>,
    @location(15) material_extra2: vec4<f32>,
) -> EffectParticleOut {
    var out: EffectParticleOut;
    var world = center + axis_right * corner.x + axis_up * corner.y;
    out.position = camera.view_projection * vec4<f32>(world, 1.0);
    out.uv = uv;
    out.colour = colour;
    out.uv_rect = uv_rect;
    out.sprite_options = sprite_options.xyw;
    out.sequence_info = sequence_info;
    let extra2_flags = u32(round(max(material_extra2.w, 0.0)));
    if sprite_options.z > 0.5 {
        // Quad vertices 0,1,2 become triangle vertices 0,1,2. The fourth
        // vertex coincides with vertex 2, so the second triangle is degenerate.
        let weights = vec2<f32>(uv.x * uv.y, 1.0 - uv.y);
        world = center + axis_right * weights.x + axis_up * weights.y;
        out.position = camera.view_projection * vec4<f32>(world, 1.0);
        out.uv = uv_rect.xy * (1.0 - weights.x - weights.y) + uv_rect.zw * weights.x + third_uv * weights.y;
        if (extra2_flags & 32u) == 0u {
            out.uv_rect = vec4<f32>(0.0, 0.0, 1.0, 1.0);
            out.sprite_options.y = 0.0;
            out.sequence_info = vec4<f32>(0.0);
        }
    }
    out.world = world;
    out.soft_range = max(min(length(axis_right), length(axis_up)) * 0.25, 0.0001);
    out.material = material;
    out.material_extra = material_extra;
    out.material_mask = material_mask;
    out.material_shading = material_shading;
    out.material_uv = material_uv;
    out.material_extra2 = material_extra2;
    out.facing = -1.0;
    out.world_normal = -normalize(camera.view_direction.xyz);
    if sprite_options.z > 0.5 {
        let face = cross(axis_right, axis_up);
        let face_length = length(face);
        if face_length > 1e-12 {
            let n = face / face_length;
            out.world_normal = n;
            out.facing = abs(dot(n, normalize(camera.view_direction.xyz)));
        }
    }
    return out;
}

fn effect_hash(cell: vec2<f32>) -> f32 {
    let wrapped = cell - floor(cell / 64.0) * 64.0;
    return fract(sin(dot(wrapped, vec2<f32>(127.1, 311.7))) * 43758.5453);
}

// Tiling value noise used when no secondary texture was decoded.
fn effect_value_noise(uv: vec2<f32>) -> f32 {
    let cell = floor(uv);
    let blend = fract(uv);
    let smooth_blend = blend * blend * (3.0 - 2.0 * blend);
    let a = effect_hash(cell);
    let b = effect_hash(cell + vec2<f32>(1.0, 0.0));
    let c = effect_hash(cell + vec2<f32>(0.0, 1.0));
    let d = effect_hash(cell + vec2<f32>(1.0, 1.0));
    return mix(mix(a, b, smooth_blend.x), mix(c, d, smooth_blend.x), smooth_blend.y);
}

fn effect_secondary_sample(uv: vec2<f32>, material: vec4<f32>, extra: vec4<f32>) -> vec4<f32> {
    let flags = u32(round(max(extra.w, 0.0)));
    let scale = select(4.0, extra.z, extra.z > 0.0);
    let secondary_uv = uv * scale + material.xy;
    if (flags & 1u) != 0u {
        return textureSampleLevel(effect_secondary, effect_repeat_sampler, secondary_uv, 0.0);
    }
    let v = effect_value_noise(secondary_uv);
    return vec4<f32>(v, v, v, 1.0);
}

fn emitter_light_contribution(world_pos: vec3<f32>, normal: vec3<f32>, pos_rad: vec4<f32>, col_int: vec4<f32>) -> vec3<f32> {
    if col_int.w <= 0.0 {
        return vec3<f32>(0.0);
    }
    let to_light = pos_rad.xyz - world_pos;
    let dist = length(to_light);
    let radius = max(pos_rad.w, 0.0001);
    let falloff = clamp(1.0 - dist / radius, 0.0, 1.0);
    if falloff <= 0.0 {
        return vec3<f32>(0.0);
    }
    let ndotl = max(dot(normal, to_light / max(dist, 0.0001)), 0.0);
    // Wrap + forward scattering for volumetric smoke/dust plus directional normal term.
    let scatter = mix(0.35, 1.0, ndotl);
    return col_int.rgb * col_int.w * scatter * falloff * falloff;
}

fn sample_cell_grad(
    atlas: texture_2d<f32>,
    local_uv: vec2<f32>,
    origin: vec2<f32>,
    cell: vec2<f32>,
    uv_dx: vec2<f32>,
    uv_dy: vec2<f32>,
) -> vec4<f32> {
    let dims = max(vec2<f32>(textureDimensions(atlas)), vec2<f32>(1.0));
    let cell_dx = uv_dx * cell;
    let cell_dy = uv_dy * cell;
    let cell_texels = dims * cell;
    let num_mips = max(f32(textureNumLevels(atlas)) - 1.0, 0.0);
    let cell_max_lod = max(0.0, floor(log2(max(min(cell_texels.x, cell_texels.y), 1.0))) - 2.0);
    let max_lod = min(num_mips, cell_max_lod);
    let max_scale = exp2(max_lod);
    let rho = max(length(cell_dx * dims), length(cell_dy * dims));
    let grad_scale = min(1.0, max_scale / max(rho, 1.0));
    let clamped_dx = cell_dx * grad_scale;
    let clamped_dy = cell_dy * grad_scale;
    // The coarser of the two trilinear samples must also stay inside the cell.
    let lod_texel = exp2(ceil(log2(clamp(rho, 1.0, max_scale))));
    let inset = min(0.5 * lod_texel / dims, cell * 0.49);
    let inner = clamp(local_uv * cell, inset, cell - inset);
    return textureSampleGrad(atlas, effect_sampler, origin + inner, clamped_dx, clamped_dy);
}

fn sample_4pack_frame(
    atlas: texture_2d<f32>, local_uv: vec2<f32>, frame_idx: f32,
    cols: f32, rows: f32, is_srgb: bool, uv_dx: vec2<f32>, uv_dy: vec2<f32>,
) -> f32 {
    let safe_cols = max(cols, 1.0);
    let safe_rows = max(rows, 1.0);
    let phys_cols = max(1.0, ceil(safe_cols * 0.5));
    let phys_rows = max(1.0, ceil(safe_rows * 0.5));
    let idx = floor(max(frame_idx, 0.0));
    let col = idx % safe_cols;
    let row = floor(idx / safe_cols);
    let qx = clamp(floor(col / phys_cols), 0.0, 1.0);
    let qy = clamp(floor(row / phys_rows), 0.0, 1.0);
    let pcol = col - qx * phys_cols;
    let prow = row - qy * phys_rows;
    let pcell = 1.0 / vec2<f32>(phys_cols, phys_rows);
    let raw = sample_cell_grad(atlas, local_uv, vec2<f32>(pcol, prow) * pcell, pcell, uv_dx, uv_dy);
    let masks = select(raw, vec4<f32>(linear_to_srgb(raw.rgb), raw.a), is_srgb);
    let ch = u32(clamp(qy * 2.0 + qx, 0.0, 3.0));
    return masks[ch];
}

// Resolve animated UVs once. Colour, opacity, normals, depth and refraction
// must agree on both frames, even when the frames occupy different channels.
struct SpriteFrames {
    uv_a: vec2<f32>,
    uv_b: vec2<f32>,
    dx: vec2<f32>,
    dy: vec2<f32>,
    origin_a: vec2<f32>,
    origin_b: vec2<f32>,
    cell: vec2<f32>,
    blend: f32,
};

fn sprite_frames(input: EffectParticleOut, distorted_uv: vec2<f32>) -> SpriteFrames {
    var f: SpriteFrames;
    f.dx = dpdx(input.uv) * input.material_uv.xy;
    f.dy = dpdy(input.uv) * input.material_uv.xy;
    f.blend = clamp(input.sprite_options.y, 0.0, 1.0);
    let raw_uv = distorted_uv * input.material_uv.xy + input.material_uv.zw;
    let is_tiled = any(abs(input.material_uv - vec4<f32>(1.0, 1.0, 0.0, 0.0)) > vec4<f32>(1e-4));
    let uv = select(clamp(raw_uv, vec2<f32>(0.0), vec2<f32>(1.0)), fract(raw_uv), is_tiled);
    f.uv_a = uv;
    f.uv_b = uv;
    let seq = input.sequence_info;
    if seq.x > 0.5 {
        let grid = max(seq.xy, vec2<f32>(1.0));
        f.cell = 1.0 / grid;
        f.origin_a = vec2<f32>(seq.z % grid.x, floor(seq.z / grid.x)) * f.cell;
        f.origin_b = vec2<f32>(seq.w % grid.x, floor(seq.w / grid.x)) * f.cell;
        let flags = u32(round(max(input.material_extra2.w, 0.0)));
        if (flags & 1u) != 0u && f.blend > 0.0 && input.material_extra2.x > 0.0 {
            let flow_a = sample_cell_grad(effect_optical_flow, uv, f.origin_a, f.cell, f.dx, f.dy).rg;
            let flow_b = sample_cell_grad(effect_optical_flow, uv, f.origin_b, f.cell, f.dx, f.dy).rg;
            let scale = min(input.material_extra2.x * 0.035, 0.025);
            let bias = vec2<f32>(254.0 / 255.0);
            f.uv_a = uv - (flow_a * 2.0 - bias) * scale * f.blend;
            f.uv_b = uv + (flow_b * 2.0 - bias) * scale * (1.0 - f.blend);
        }
    } else {
        // Older descriptors encode the current cell as a UV rectangle.
        f.cell = input.uv_rect.zw;
        f.origin_a = input.uv_rect.xy;
        let grid = max(vec2<f32>(1.0), round(1.0 / f.cell));
        let frame = round(f.origin_a.y / f.cell.y) * grid.x + round(f.origin_a.x / f.cell.x);
        let next = min(frame + 1.0, grid.x * grid.y - 1.0);
        f.origin_b = vec2<f32>(next % grid.x, floor(next / grid.x)) * f.cell;
    }
    return f;
}

fn sample_frames(atlas: texture_2d<f32>, f: SpriteFrames) -> vec4<f32> {
    let a = sample_cell_grad(atlas, f.uv_a, f.origin_a, f.cell, f.dx, f.dy);
    if f.blend <= 0.0 { return a; }
    let b = sample_cell_grad(atlas, f.uv_b, f.origin_b, f.cell, f.dx, f.dy);
    return mix(a, b, f.blend);
}

fn sample_packed_frames(atlas: texture_2d<f32>, f: SpriteFrames, seq: vec4<f32>, srgb: bool) -> f32 {
    let a = sample_4pack_frame(atlas, f.uv_a, seq.z, seq.x, seq.y, srgb, f.dx, f.dy);
    if f.blend <= 0.0 { return a; }
    let b = sample_4pack_frame(atlas, f.uv_b, seq.w, seq.x, seq.y, srgb, f.dx, f.dy);
    return mix(a, b, f.blend);
}

fn sprite_texel(input: EffectParticleOut, f: SpriteFrames, flags: u32) -> vec4<f32> {
    if input.sprite_options.x < -1.5 { return vec4<f32>(1.0); }
    let srgb = input.sprite_options.z < 0.5;
    if (flags & 16u) != 0u && input.sequence_info.x > 0.5 {
        let value = sample_packed_frames(effect_sprite, f, input.sequence_info, srgb);
        return vec4<f32>(1.0, 1.0, 1.0, value);
    }
    var sprite = sample_frames(effect_sprite, f);
    if input.sprite_options.x >= 0.0 {
        let masks = select(sprite, vec4<f32>(linear_to_srgb(sprite.rgb), sprite.a), srgb);
        let ch = u32(round(input.sprite_options.x));
        let value = select(masks[min(ch, 3u)], min(masks.r, masks.a), ch == 4u);
        return vec4<f32>(1.0, 1.0, 1.0, value);
    }
    if (flags & 64u) != 0u { return vec4<f32>(1.0, 1.0, 1.0, sprite.r); }
    if (flags & 128u) != 0u && !EFFECT_HDR_ADDITIVE {
        sprite.a = max(sprite.r, max(sprite.g, sprite.b));
    }
    let exponent = input.material_shading.x;
    if exponent > 0.0 && abs(exponent - 1.0) > 1e-4 {
        let rgb = pow(clamp(sprite.rgb, vec3<f32>(0.0), vec3<f32>(1.0)), vec3<f32>(exponent));
        sprite = vec4<f32>(rgb, sprite.a);
    }
    if EFFECT_HDR_ADDITIVE && (flags & 4096u) != 0u && input.sequence_info.x > 0.5 {
        // Thin beam lines carry intensity in both RGB and alpha. Multiplying
        // the two filtered values squares the falloff at small preview sizes.
        // Keep the weaker intensity and the original hue, including black gaps.
        let peak = max(sprite.r, max(sprite.g, sprite.b));
        sprite = vec4<f32>(sprite.rgb / max(max(peak, sprite.a), 1e-5), sprite.a);
    }
    return sprite;
}

fn sprite_coverage(input: EffectParticleOut, uv: vec2<f32>, f: SpriteFrames, flags: u32, alpha: f32) -> f32 {
    if (u32(round(input.material_extra.w)) & 2u) == 0u { return alpha; }
    let srgb = (flags & 2048u) != 0u;
    let scale = input.material_mask.zw;
    if (flags & 1024u) != 0u && input.sequence_info.x > 0.5 {
        var mask = f;
        mask.uv_a = f.uv_a * scale + input.material_mask.xy;
        mask.uv_b = f.uv_b * scale + input.material_mask.xy;
        mask.dx *= scale;
        mask.dy *= scale;
        let opacity = sample_packed_frames(effect_mask, mask, input.sequence_info, srgb);
        // With a packed temperature sheet, the primary channel measures heat.
        let packed_heat = (flags & 16u) != 0u && (flags & 4u) != 0u;
        return select(alpha * opacity, opacity, packed_heat);
    }
    let texel = textureSampleGrad(effect_mask, effect_repeat_sampler, uv * scale + input.material_mask.xy,
        dpdx(input.uv) * scale, dpdy(input.uv) * scale);
    return alpha * min(select(texel.r, linear_to_srgb_scalar(texel.r), srgb), texel.a);
}

fn shade_lit_smoke(
    rgb: vec3<f32>,
    world_pos: vec3<f32>,
    uv: vec2<f32>,
    frames: SpriteFrames,
    base_normal: vec3<f32>,
    facing: f32,
    companion_mode: u32,
    lit_strength: f32,
    has_smoke_depth: bool,
    smoke_depth: f32,
    smoke_gx: f32,
    smoke_gy: f32,
) -> vec3<f32> {
    if lit_strength <= 0.0 {
        return rgb;
    }
    var n = base_normal;
    if companion_mode == 2u {
        let raw_n = sample_frames(effect_companion, frames);
        let right = camera.camera_right.xyz;
        let up = camera.camera_up.xyz;
        let fwd = -camera.view_direction.xyz;
        let nxy = raw_n.xy * 2.0 - vec2<f32>(1.0);
        let nz = sqrt(max(0.01, 1.0 - min(dot(nxy, nxy), 0.99)));
        n = normalize(right * nxy.x - up * nxy.y + fwd * nz);
    } else if facing < 0.0 {
        // Soft spherical normal across the billboard quad for billowy smoke shading.
        let p = uv * 2.0 - vec2<f32>(1.0);
        let z = sqrt(max(0.08, 1.0 - min(dot(p, p), 0.92)));
        let sphere_n = normalize(camera.camera_right.xyz * p.x - camera.camera_up.xyz * p.y - camera.view_direction.xyz * z);
        if has_smoke_depth {
            let depth_n = normalize(
                camera.camera_right.xyz * clamp(-smoke_gx * 16.0, -1.0, 1.0)
                - camera.camera_up.xyz * clamp(-smoke_gy * 16.0, -1.0, 1.0)
                - camera.view_direction.xyz * 0.65
            );
            n = normalize(mix(sphere_n, depth_n, 0.65));
        } else {
            n = sphere_n;
        }
    }
    let env_scale = clamp(camera.stage_lighting.x, 0.08, 1.5);
    let key_dir = normalize(vec3<f32>(0.45, 0.80, 0.35));
    let hemi = mix(
        select(0.38, 0.48, companion_mode == 2u),
        select(1.0, 1.35, companion_mode == 2u),
        clamp(dot(n, key_dir) * 0.5 + 0.5, 0.0, 1.0),
    ) * env_scale;
    var scatter = vec3<f32>(hemi);
    var local_emit = emitter_light_contribution(world_pos, n, camera.effect_light_position, camera.effect_light_colour);
    local_emit += emitter_light_contribution(world_pos, n, camera.effect_extra_lights_position[0], camera.effect_extra_lights_colour[0]);
    local_emit += emitter_light_contribution(world_pos, n, camera.effect_extra_lights_position[1], camera.effect_extra_lights_colour[1]);
    local_emit += emitter_light_contribution(world_pos, n, camera.effect_extra_lights_position[2], camera.effect_extra_lights_colour[2]);
    scatter += local_emit * 0.22;
    let occ = select(1.0, mix(0.68, 1.15, clamp(smoke_depth * 1.4, 0.0, 1.0)), has_smoke_depth);
    var spec = vec3<f32>(0.0);
    if companion_mode == 2u {
        let view_len = length(camera.view_direction.xyz);
        let view_dir = select(
            vec3<f32>(0.0, 0.0, 1.0),
            -camera.view_direction.xyz / max(view_len, 1e-6),
            view_len > 1e-6,
        );
        let half_vec = normalize(key_dir + view_dir);
        spec = vec3<f32>(pow(max(dot(n, half_vec), 0.0), 28.0) * 0.22 * env_scale);
    }
    let lit = rgb * max(scatter * occ, vec3<f32>(0.22 * env_scale)) + spec;
    return mix(rgb, lit, clamp(lit_strength, 0.0, 1.0));
}

fn scene_depth_fade(input: EffectParticleOut, sample_index: u32) -> f32 {
    let pixel = vec2<i32>(input.position.xy);
    let scene_depth = textureLoad(effect_scene_depth, pixel, 0);
    if scene_depth >= 0.999999 {
        return 1.0;
    }
    let uv = (input.position.xy - effect_depth.viewport.xy) / effect_depth.viewport.zw;
    let ndc = vec2<f32>(uv.x * 2.0 - 1.0, 1.0 - uv.y * 2.0);
    let scene = effect_depth.inverse_view_projection * vec4<f32>(ndc, scene_depth, 1.0);
    let distance = length(scene.xyz / scene.w - input.world);
    if input.material_shading.z > 0.0 {
        let min_bias = 0.125 / max(input.soft_range, 0.001);
        let bias = max(input.material_shading.z, min_bias);
        return 1.0 - clamp(exp(-distance * bias), 0.0, 1.0);
    }
    return smoothstep(0.0, input.soft_range, distance);
}

fn shade_effect_particle(input: EffectParticleOut, sample_index: u32) -> vec4<f32> {
    let flags = u32(round(max(input.material_extra.w, 0.0)));
    let has_secondary = (flags & 1u) != 0u;
    let companion_mode = (flags >> 2u) & 3u;
    let extra2_flags = u32(round(max(input.material_extra2.w, 0.0)));
    let has_depth_temp = (extra2_flags & 2u) != 0u;
    let has_temp_lut = (extra2_flags & 4u) != 0u;
    let depth_is_temp = (extra2_flags & 8u) != 0u;
    let is_fourpack_quad = (extra2_flags & 16u) != 0u;
    let uses_secondary = input.material_extra.x != 0.0 || input.material.z > 0.0 || has_secondary;
    var secondary_texel = vec4<f32>(0.5, 0.5, 0.5, 1.0);
    if uses_secondary {
        secondary_texel = effect_secondary_sample(input.uv, input.material, input.material_extra);
    }
    let noise = secondary_texel.r;
    var distorted_uv = input.uv;
    if input.material_extra.x != 0.0 {
        if has_secondary {
            // DXIL RenderGPUParticles_PS (c424fdfd_ps L1997-2007): 2D RG warp scaled by distortion alpha.
            let warp = (secondary_texel.rg * 2.0 - vec2<f32>(254.0 / 255.0)) * secondary_texel.a * input.material_extra.x;
            distorted_uv = input.uv - warp;
        } else {
            distorted_uv = input.uv + vec2<f32>(noise - 0.5) * input.material_extra.x;
        }
    }
    let frames = sprite_frames(input, distorted_uv);
    var sprite = sprite_texel(input, frames, extra2_flags);
    // A separate opacity sheet controls coverage. It must not also cool
    // the emissive texture before the temperature ramp is evaluated.
    let primary_scalar = select(max(sprite.r, max(sprite.g, sprite.b)), sprite.a,
        is_fourpack_quad || input.sprite_options.x >= 0.0);
    var depth_temp_val = 0.0;
    if has_depth_temp {
        depth_temp_val = sample_frames(effect_depth_temp, frames).r;
    }
    var base_rgb = vec3<f32>(0.0);
    if companion_mode == 1u {
        let base_sample = sample_frames(effect_companion, frames);
        var base_a = base_sample.a;
        if (extra2_flags & 256u) != 0u {
            base_rgb = vec3<f32>(0.0);
            base_a = base_sample.r;
        } else {
            base_rgb = base_sample.rgb;
            if (extra2_flags & 512u) != 0u {
                base_a = max(base_sample.r, max(base_sample.g, base_sample.b));
            }
        }
        sprite.a = max(sprite.a, base_a);
    }
    var rgb: vec3<f32>;
    if has_temp_lut {
        let lifted_primary = pow(clamp(primary_scalar, 0.0, 1.0), 0.58);
        let heat = select(
            lifted_primary,
            clamp(max(lifted_primary, depth_temp_val), 0.0, 1.0),
            has_depth_temp && depth_is_temp,
        );
        let lut = textureSampleLevel(effect_temp_lut, effect_sampler, vec2<f32>(clamp(heat, 0.0, 1.0), 0.5), 0.0);
        let energy = max(input.colour.r, max(input.colour.g, input.colour.b));
        let lut_i = max(lut.a, 0.0) * max(input.material_extra2.y, 0.05);
        rgb = max(base_rgb + lut.rgb * lut_i * energy, vec3<f32>(0.0));
        if has_depth_temp && depth_is_temp {
            sprite.a = clamp(max(sprite.a, depth_temp_val * 0.65), 0.0, 1.0);
        }
    } else {
        rgb = max(base_rgb + sprite.rgb * input.colour.rgb, vec3<f32>(0.0));
    }
    sprite.a = sprite_coverage(input, distorted_uv, frames, extra2_flags, sprite.a);
    let smoke_gx = dpdx(depth_temp_val);
    let smoke_gy = dpdy(depth_temp_val);
    if input.material_shading.w > 0.0 && !EFFECT_HDR_ADDITIVE {
        rgb = shade_lit_smoke(
            rgb,
            input.world,
            distorted_uv,
            frames,
            input.world_normal,
            input.facing,
            companion_mode,
            input.material_shading.w,
            has_depth_temp && !depth_is_temp,
            depth_temp_val,
            smoke_gx,
            smoke_gy,
        );
    }
    // Alpha erosion: texels whose secondary value is below the threshold vanish;
    // the band just above it keeps an emissive edge of the particle colour. The
    // shipped alpha test (negative edge) erodes the sprite's own coverage, hard.
    var dissolve = 1.0;
    if input.material.z > 0.0 {
        let by_coverage = input.material_extra.y < 0.0;
        let width = max(abs(input.material_extra.y), 0.001);
        let source = select(noise, sprite.a, by_coverage);
        dissolve = smoothstep(input.material.z, input.material.z + width, source);
        if input.material.z >= 1.0 { dissolve = 0.0; }
        if !by_coverage {
            let edge = 1.0 - smoothstep(0.0, width, abs(noise - input.material.z - width * 0.5));
            rgb = rgb * (1.0 + edge * 2.0 * dissolve);
        }
    }
    // DXIL RenderGPUParticles_PS (c424fdfd_ps L3218-3231):
    //   _fresnelAlpha > 0 -> pow(|N.V|,  power)  (fade grazing edges)
    //   _fresnelAlpha < 0 -> pow(1 - |N.V|, |power|) (glowing rim / hollow shockwave)
    // Camera-facing quads (facing < 0) have no surface normal and stay unmasked.
    var fresnel = 1.0;
    if abs(input.material.w) > 0.0 && input.facing >= 0.0 {
        let base_term = select(
            clamp(input.facing, 0.0, 1.0),
            clamp(1.0 - input.facing, 0.0, 1.0),
            input.material.w < 0.0,
        );
        fresnel = pow(max(base_term, 1.0e-5), abs(input.material.w));
    }
    if input.material_shading.y > 0.0 && input.facing >= 0.0 {
        let rim = pow(clamp(1.0 - input.facing, 0.0, 1.0), 2.0);
        rgb = rgb * (1.0 + rim * input.material_shading.y);
    }
    let fade = scene_depth_fade(input, sample_index);
    let coverage = clamp(sprite.a * input.colour.a * fade * dissolve * fresnel, 0.0, 1.0);
    if EFFECT_HDR_OUTPUT {
        if EFFECT_HDR_ADDITIVE {
            // Additive light preserves full unclamped linear energy even when
            // coverage < 0.95 (soft radial sprites, Fresnel rims, depth fades).
            return vec4<f32>(rgb * coverage, coverage);
        }
        // Translucent alpha fragments store the light whose tone map equals
        // tonemap(rgb) * coverage, preserving LDR alpha-0.5 parity while allowing
        // near-opaque hot cores to retain raw HDR bloom energy.
        let mapped = vec3<f32>(aces_tone_map(rgb.r), aces_tone_map(rgb.g), aces_tone_map(rgb.b));
        let lone = vec3<f32>(aces_inverse(mapped.r * coverage), aces_inverse(mapped.g * coverage),
            aces_inverse(mapped.b * coverage));
        let light = mix(lone, rgb * coverage, smoothstep(0.95, 1.0, coverage));
        return vec4<f32>(light, coverage);
    }
    let mapped = vec3<f32>(aces_tone_map(rgb.r), aces_tone_map(rgb.g), aces_tone_map(rgb.b));
    return present(mapped, coverage);
}

@fragment
fn fs_effect_particle(input: EffectParticleOut, @builtin(sample_index) sample_index: u32) -> @location(0) vec4<f32> {
    return shade_effect_particle(input, sample_index);
}

// Screen-space scene refraction offset writer (`Rgba16Float` additive buffer).
@fragment
fn fs_effect_distortion(input: EffectParticleOut, @builtin(sample_index) sample_index: u32) -> @location(0) vec4<f32> {
    let flags = u32(round(max(input.material_extra.w, 0.0)));
    let extra2_flags = u32(round(max(input.material_extra2.w, 0.0)));
    let has_secondary = (flags & 1u) != 0u;
    let d = effect_secondary_sample(input.uv, input.material, input.material_extra);
    let fade = scene_depth_fade(input, sample_index);
    let frames = sprite_frames(input, input.uv);
    var sprite_alpha = sprite_texel(input, frames, extra2_flags).a;
    if input.sprite_options.x < -1.5 {
        sprite_alpha = 1.0 - smoothstep(0.25, 1.0, length(input.uv * 2.0 - vec2<f32>(1.0)));
    }
    sprite_alpha = sprite_coverage(input, input.uv, frames, extra2_flags, sprite_alpha);
    let mask_alpha = input.colour.a * fade * sprite_alpha * select(1.0, d.a, has_secondary);
    let offset = (d.rg * 2.0 - vec2<f32>(254.0 / 255.0)) * input.material_extra.x * mask_alpha;
    return vec4<f32>(offset, 0.0, mask_alpha);
}

"#;
