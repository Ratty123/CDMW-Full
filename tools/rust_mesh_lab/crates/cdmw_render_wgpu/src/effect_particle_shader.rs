// Dedicated particle bindings; kept in Rust source so build provenance includes the shader.
pub(super) const SHADER: &str = r#"struct CameraUniform {
    view_projection: mat4x4<f32>,
    view_mode: u32,
    output_is_srgb: u32,
    lighting_preset: u32,
    _padding_2: u32,
    wire_colour: vec4<f32>,
    point_colour: vec4<f32>,
    view_direction: vec4<f32>,
    camera_right: vec4<f32>,
    camera_up: vec4<f32>,
    scene_model: mat4x4<f32>,
    scene_normal: mat4x4<f32>,
};


@group(0) @binding(0) var<uniform> camera: CameraUniform;
@group(1) @binding(0) var effect_sprite: texture_2d<f32>;
@group(1) @binding(1) var effect_sampler: sampler;
// Secondary .paem texture (noise, distortion or dissolve mask). Bindings without
// a decoded companion repeat the sprite and select the procedural field instead.
@group(1) @binding(2) var effect_secondary: texture_2d<f32>;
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

fn aces_tone_map(value: f32) -> f32 {
    let x = max(value, 0.0);
    return clamp((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0);
}

// The input that `aces_tone_map` maps to `value` (the positive root of its rational
// fit). The HDR pass stores a translucent fragment as the light whose tone map is the
// LDR result, so alpha 0.5 is not brightened by the concave curve after blending.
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
    // x,y: secondary UV offset (scroll x age), z: dissolve threshold, w: Fresnel power.
    @location(6) @interpolate(flat) material: vec4<f32>,
    // x: distortion strength, y: dissolve edge width (negative: erode the sprite's own
    // coverage, the shipped alpha test, instead of the secondary value), z: secondary
    // scale, w: 1 when a decoded secondary texture is bound, 0 for the procedural field.
    @location(7) @interpolate(flat) material_extra: vec4<f32>,
    // Triangle facing for Fresnel: |dot(normal, view)| for mesh triangles, -1 for
    // camera-facing quads, which have no surface normal and are never masked.
    @location(8) facing: f32,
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
) -> EffectParticleOut {
    var out: EffectParticleOut;
    var world = center + axis_right * corner.x + axis_up * corner.y;
    out.position = camera.view_projection * vec4<f32>(world, 1.0);
    out.uv = uv;
    out.colour = colour;
    out.uv_rect = uv_rect;
    out.sprite_options = sprite_options.xyw;
    if sprite_options.z > 0.5 {
        // Quad vertices 0,1,2 become triangle vertices 0,1,2. The fourth
        // vertex coincides with vertex 2, so the second triangle is degenerate.
        let weights = vec2<f32>(uv.x * uv.y, 1.0 - uv.y);
        world = center + axis_right * weights.x + axis_up * weights.y;
        out.position = camera.view_projection * vec4<f32>(world, 1.0);
        out.uv = uv_rect.xy * (1.0 - weights.x - weights.y) + uv_rect.zw * weights.x + third_uv * weights.y;
        out.uv_rect = vec4<f32>(0.0,0.0,1.0,1.0);
        out.sprite_options.y = 0.0;
    }
    out.world = world;
    out.soft_range = max(min(length(axis_right), length(axis_up)) * 0.25, 0.0001);
    out.material = material;
    out.material_extra = material_extra;
    out.facing = -1.0;
    if sprite_options.z > 0.5 {
        let face = cross(axis_right, axis_up);
        let face_length = length(face);
        if face_length > 1e-12 {
            out.facing = abs(dot(face / face_length, normalize(camera.view_direction.xyz)));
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

fn effect_secondary_value(uv: vec2<f32>, material: vec4<f32>, extra: vec4<f32>) -> f32 {
    let scale = select(4.0, extra.z, extra.z > 0.0);
    let secondary_uv = uv * scale + material.xy;
    if extra.w > 0.5 {
        let wrapped = fract(secondary_uv);
        return textureSampleLevel(effect_secondary, effect_sampler, wrapped, 0.0).r;
    }
    return effect_value_noise(secondary_uv);
}

fn shade_effect_particle(input: EffectParticleOut, sample_index: u32) -> vec4<f32> {
    let uses_secondary = input.material_extra.x != 0.0 || input.material.z > 0.0;
    var noise = 0.5;
    if uses_secondary {
        noise = effect_secondary_value(input.uv, input.material, input.material_extra);
    }
    var distorted = input;
    distorted.uv = input.uv + vec2<f32>(noise - 0.5) * input.material_extra.x;
    let cell = distorted.uv_rect.zw;
    let origin = input.uv_rect.xy;
    // Stay inside a flipbook cell: filtering must not pull in adjacent frames.
    let inset = min(0.5 / vec2<f32>(textureDimensions(effect_sprite)), cell * 0.49);
    let local_uv = clamp(distorted.uv * cell, inset, cell - inset);
    let columns = max(1.0, round(1.0 / cell.x));
    let rows = max(1.0, round(1.0 / cell.y));
    let frame = round(origin.y / cell.y) * columns + round(origin.x / cell.x);
    let next_frame = min(frame + 1.0, columns * rows - 1.0);
    let next_origin = vec2<f32>(next_frame % columns, floor(next_frame / columns)) * cell;
    var sprite = mix(textureSample(effect_sprite, effect_sampler, origin + local_uv),
        textureSample(effect_sprite, effect_sampler, next_origin + local_uv), input.sprite_options.y);
    if input.sprite_options.x < -1.5 {
        // Mesh-only materials have no sprite coverage. Sampling the procedural
        // fallback at their UVs used to erase otherwise valid lightning triangles.
        sprite = vec4<f32>(1.0);
    }
    if input.sprite_options.x >= 0.0 {
        // Only colour views applied an sRGB conversion. Scalar BC4/R8 masks
        // already contain linear coverage, as does the alpha channel.
        var masks = sprite;
        if input.sprite_options.z < 0.5 {
            masks = vec4<f32>(linear_to_srgb(sprite.rgb), sprite.a);
        }
        sprite = vec4<f32>(1.0, 1.0, 1.0, masks[u32(input.sprite_options.x)]);
    }
    var rgb = max(sprite.rgb * input.colour.rgb, vec3<f32>(0.0));
    // Alpha erosion: texels whose secondary value is below the threshold vanish;
    // the band just above it keeps an emissive edge of the particle colour. The
    // shipped alpha test (negative edge) erodes the sprite's own coverage, hard.
    var dissolve = 1.0;
    if input.material.z > 0.0 {
        let by_coverage = input.material_extra.y < 0.0;
        let width = max(abs(input.material_extra.y), 0.001);
        let source = select(noise, sprite.a * input.colour.a, by_coverage);
        dissolve = smoothstep(input.material.z, input.material.z + width, source);
        if input.material.z >= 1.0 { dissolve = 0.0; }
        if !by_coverage {
            let edge = 1.0 - smoothstep(0.0, width, abs(noise - input.material.z - width * 0.5));
            rgb = rgb * (1.0 + edge * 2.0 * dissolve);
        }
    }
    // Mesh triangles fade toward the camera-facing centre; quads (facing -1) keep 1.
    var fresnel = 1.0;
    if input.material.w > 0.0 && input.facing >= 0.0 {
        fresnel = pow(clamp(1.0 - input.facing, 0.0, 1.0), input.material.w);
    }
    let mapped = vec3<f32>(aces_tone_map(rgb.r), aces_tone_map(rgb.g), aces_tone_map(rgb.b));
    let pixel = vec2<i32>(input.position.xy);
    let scene_depth = textureLoad(effect_scene_depth, pixel, 0);
    let uv = (input.position.xy - effect_depth.viewport.xy) / effect_depth.viewport.zw;
    let ndc = vec2<f32>(uv.x * 2.0 - 1.0, 1.0 - uv.y * 2.0);
    let scene = effect_depth.inverse_view_projection * vec4<f32>(ndc, scene_depth, 1.0);
    let distance = length(scene.xyz / scene.w - input.world);
    let fade = select(smoothstep(0.0, input.soft_range, distance), 1.0, scene_depth >= 0.999999);
    let coverage = clamp(sprite.a * input.colour.a * fade * dissolve * fresnel, 0.0, 1.0);
    if EFFECT_HDR_OUTPUT {
        // Linear, unclamped and premultiplied: overlapping additive cores keep
        // their energy until the composite's single tone map. A translucent
        // fragment is stored as the light whose tone map equals the LDR result
        // (tonemap(rgb) * coverage); premultiplying first and tone mapping later
        // brightened alpha 0.5 by the curve's shoulder. Near-opaque fragments
        // blend back to their raw HDR energy, so hot cores still bloom.
        let lone = vec3<f32>(aces_inverse(mapped.r * coverage), aces_inverse(mapped.g * coverage),
            aces_inverse(mapped.b * coverage));
        let light = mix(lone, rgb * coverage, smoothstep(0.95, 1.0, coverage));
        return vec4<f32>(light, coverage);
    }
    return present(mapped, coverage);
}

@fragment
fn fs_effect_particle(input: EffectParticleOut, @builtin(sample_index) sample_index: u32) -> @location(0) vec4<f32> {
    return shade_effect_particle(input, sample_index);
}

"#;
