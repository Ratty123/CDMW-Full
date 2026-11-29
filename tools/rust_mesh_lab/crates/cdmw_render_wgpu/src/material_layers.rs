//! Source-resolution layered materials; group zero remains ABI-compatible.
use super::*;

pub(super) const FLAG: u32 = 1 << 27;
/// `LayerUniform::control[3]` bit: the surface beneath the layers has no base colour map.
pub const LAYER_CONTROL_NO_BASE: u32 = 1;
/// `LayerUniform::control[3]` bit: the binding only recolours the base (the
/// legacy dye of a part without colour layers); normal and response stay with
/// the surface shader's own maps.
pub const LAYER_CONTROL_COLOUR_ONLY: u32 = 2;
/// `LayerUniform::control[3]` bit: the Ver2 overlay step runs with the wrapper's
/// map in `OVERLAY_SLOT`. The game runs the step on every Ver2 pixel; without a
/// map of the wrapper's own it reads the engine's neutral grey, which changes
/// nothing, so the step is then left out.
pub const LAYER_CONTROL_OVERLAY: u32 = 4;
/// `LayerUniform::control[3]`, shifted left by the layer's channel (0 R, 1 G, 2
/// B): that layer overlays the map's luma (`_dyeingCustomPropertyMask* & 0x10000`).
pub const LAYER_CONTROL_OVERLAY_LUMA: u32 = 16;
/// `LayerUniform::control[0]` of the legacy families' rule.
pub const LAYER_MODE_LEGACY: u32 = 4;
/// `LayerUniform::control[0]` of the BlendHeight families' rule (fix 14): layers
/// chosen by height against the base, no dye. Their height maps ride on slots
/// the rule has no other use for: the base `_heightTexture` on
/// `DETAIL_MASK_SLOT`, layer k's `_detailHeightMask*` on `GRIME_SLOT + 3 * k`.
pub const LAYER_MODE_BLEND_HEIGHT: u32 = 5;
/// `LayerUniform::blend_height[2]` bits: the base height map is bound (1), and
/// layer k's height map (2 << k). A missing height map reads zero in the game.
pub const BLEND_HEIGHT_BASE: u32 = 1;
/// Layer textures: the blend mask; colour, normal and response for R, G, B; the
/// detail mask; grime colour, normal and response for R, G, B; the overlay
/// colour map; then the blend layer's colour, normal and material maps.
pub const LAYER_TEXTURE_SLOTS: usize = 24;
/// Slot of `_detailMaskTexture` (red marks scratches, green grime).
pub const DETAIL_MASK_SLOT: usize = 10;
/// First grime slot; grime of channel k starts at `GRIME_SLOT + 3 * k`.
pub const GRIME_SLOT: usize = 11;
/// Slot of `_overlayColorTexture` (Ver2), sampled at the mesh UV as linear data.
pub const OVERLAY_SLOT: usize = 20;
/// Slot of `_detailDiffuseBlend` (Ver2): the blend layer the game calls the
/// symbol, placed once on the mesh UV, not tiled.
pub const BLEND_SLOT: usize = 21;
/// Slot of `_detailNormalBlend` (Ver2): the symbol's normal, placed as its colour.
pub const BLEND_NORMAL_SLOT: usize = 22;
/// Slot of `_detailMaterialBlend` (Ver2): the symbol's roughness (G) and metal (B).
pub const BLEND_MATERIAL_SLOT: usize = 23;
/// Sampled textures of one fragment stage with layers bound: 16 material maps,
/// 24 layer slots, the shadow map, and the prefiltered HDRI environment array
/// (42 total, fitting cleanly inside the device limit).
const REQUIRED_SAMPLED_TEXTURES: u32 = 42;

#[repr(C)]
#[derive(Debug, Clone, Copy, Pod, Zeroable, Default)]
pub struct LayerEntryUniform {
    /// The layer's dye. Colour-blend layers (mode 1) carry the authored sRGB
    /// colour, which the game overlays in display space; the sequential
    /// overlays (mode 2) carry it linear.
    pub dye: [f32; 4],
    pub affine: [f32; 4],
    /// UV offset, the layer's blend flags, and 1 when the wrapper declares no
    /// colour map for the layer (the legacy rule then draws none).
    pub offset: [f32; 4],
    /// Opacity, mean linear luminance, presence, normal encoding (0 RGB, 1 RG, 2 signed RG).
    pub properties: [f32; 4],
    /// The grime layer's own tiling, as `affine`.
    pub grime_affine: [f32; 4],
    /// Grime UV offset, then the ramp's low and high edge over the detail mask's green.
    pub grime_offset: [f32; 4],
    /// `_tintColor` of the grime: sRGB colour and strength.
    pub grime_tint: [f32; 4],
    /// Grime intensity (0 to 2), presence, normal encoding, reserved.
    pub grime: [f32; 4],
    /// Scratch steps of roughness and metal (each -1 to 1), presence, reserved.
    pub scratch: [f32; 4],
    /// `_scratchTintColor`: sRGB colour and strength.
    pub scratch_tint: [f32; 4],
}

#[repr(C)]
#[derive(Debug, Clone, Copy, Pod, Zeroable, Default)]
pub struct LayerUniform {
    pub layers: [LayerEntryUniform; 3],
    /// `_dyeingColorMaskR/G/B` of a legacy family (mode 4): authored sRGB
    /// colour and alpha, zero where the wrapper has none. No Ver2 shader of the
    /// game reads them, so the other modes leave them zero.
    pub seeds: [[f32; 4]; 3],
    pub base_color: [f32; 4],
    /// Mode (1 normalized mask, 2 masked overlays, 3 eye alpha overlays, 4 the
    /// legacy families' dye and one detail layer per pixel, 5 BlendHeight), skin flag, eye
    /// flag, bits (`LAYER_CONTROL_*`: no base colour map, colour only, the Ver2
    /// overlay step and its options).
    pub control: [u32; 4],
    /// `_dyeingDetailLayerColorBlend`: the blend layer's sRGB dye and strength.
    pub blend_dye: [f32; 4],
    /// The blend layer's placement on the mesh UV, as a layer's `affine`.
    pub blend_affine: [f32; 4],
    /// Its UV offset, its opacity (`_dyeingGlobalOpacity` byte 3), presence.
    pub blend_offset: [f32; 4],
    /// Fix 16a (Ver2 symbol surface): cosine and sine of the symbol's angle
    /// (its normal turns with it), then its roughness and metal steps (bytes 2
    /// and 3 of `_dyeingTransformProperty4` as `byte * 2 / 255 - 1`).
    pub blend_surface: [f32; 4],
    /// Fix 16a (Ver2 symbol surface): 1 when the texture alpha weighs normal
    /// and material (`_colorBlendingFlag` bit 12); normal mode (0 none, 1 laid
    /// over, 2 replacing: bit 13 and option bit 6); 1 when roughness and metal
    /// move to `_detailMaterialBlend` (bit 14); the normal map's encoding.
    pub blend_switches: [f32; 4],
    /// Fix 14, mode 5 (BlendHeight): blend width, base height scale, the
    /// `BLEND_HEIGHT_*` presence bits (as a float), unused.
    pub blend_height: [f32; 4],
}

#[derive(Debug, Clone)]
pub struct LayerTexture {
    pub bytes: Arc<[u8]>,
    pub role: TextureRole,
    pub source_sha256: String,
}

#[derive(Debug, Clone)]
pub struct MaterialLayerSet {
    pub lod_index: usize,
    pub material_index: u32,
    pub uniform: LayerUniform,
    /// Mask followed by colour, normal, packed response for R, G, B; then the
    /// detail mask and grime colour, normal, packed response for R, G, B.
    pub textures: [Option<LayerTexture>; LAYER_TEXTURE_SLOTS],
}

impl MaterialLayerSet {
    /// Whether `evaluate_material_layers` leaves the base colour map's colour off the
    /// surface. Outside the masked-overlay (2), eye (3) and legacy (4) modes a pixel's colour is the
    /// layer of its largest mask channel, and the base only where that channel has none;
    /// with a layer on R, G and B the base colour never shows. Its alpha and the base
    /// normal map still do.
    #[must_use]
    pub fn hides_base_colour(&self) -> bool {
        !matches!(
            self.uniform.control[0],
            2 | 3 | LAYER_MODE_LEGACY | LAYER_MODE_BLEND_HEIGHT
        ) && self
            .uniform
            .layers
            .iter()
            .all(|layer| layer.properties[2] > 0.5)
    }
}

pub(super) struct GpuLayers {
    pub bind_group: wgpu::BindGroup,
    pub colour_only: bool,
    _uniform: wgpu::Buffer,
    _textures: Vec<Arc<wgpu::Texture>>,
}

pub(super) fn supported(device: &wgpu::Device) -> bool {
    device.limits().max_sampled_textures_per_shader_stage >= REQUIRED_SAMPLED_TEXTURES
}

pub(super) fn limits(adapter: &wgpu::Adapter) -> wgpu::Limits {
    let mut limits = wgpu::Limits::default();
    let max = adapter.limits().max_sampled_textures_per_shader_stage;
    if max >= REQUIRED_SAMPLED_TEXTURES {
        limits.max_sampled_textures_per_shader_stage = REQUIRED_SAMPLED_TEXTURES;
    } else if max >= 18 {
        limits.max_sampled_textures_per_shader_stage = 18;
    } else if max >= 17 {
        limits.max_sampled_textures_per_shader_stage = 17;
    }
    limits
}

static CACHED_DEVICE_SUPPORT: std::sync::OnceLock<bool> = std::sync::OnceLock::new();

pub(super) fn record_device_support(device: &wgpu::Device) {
    let _ = CACHED_DEVICE_SUPPORT.set(supported(device));
}

/// Read-only capability query for the package loader, before it selects CPU work.
pub async fn material_layers_supported() -> bool {
    if let Some(&cached) = CACHED_DEVICE_SUPPORT.get() {
        return cached;
    }
    let mut descriptor = wgpu::InstanceDescriptor::new_without_display_handle();
    descriptor.backends = wgpu::Backends::DX12;
    let instance = wgpu::Instance::new(descriptor);
    let value = instance
        .request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::HighPerformance,
            force_fallback_adapter: false,
            compatible_surface: None,
            apply_limit_buckets: false,
        })
        .await
        .is_ok_and(|adapter| {
            adapter.limits().max_sampled_textures_per_shader_stage >= REQUIRED_SAMPLED_TEXTURES
        });
    let _ = CACHED_DEVICE_SUPPORT.set(value);
    value
}

pub(super) fn layout(device: &wgpu::Device) -> Option<wgpu::BindGroupLayout> {
    if !supported(device) {
        return None;
    }
    // Binding 10 is the uniform; texture slots from 10 up sit one binding higher.
    let mut entries: Vec<_> = (0..LAYER_TEXTURE_SLOTS as u32)
        .map(|slot| wgpu::BindGroupLayoutEntry {
            binding: texture_binding(slot as usize),
            visibility: wgpu::ShaderStages::FRAGMENT,
            ty: wgpu::BindingType::Texture {
                sample_type: wgpu::TextureSampleType::Float { filterable: true },
                view_dimension: wgpu::TextureViewDimension::D2,
                multisampled: false,
            },
            count: None,
        })
        .collect();
    entries.push(wgpu::BindGroupLayoutEntry {
        binding: 10,
        visibility: wgpu::ShaderStages::FRAGMENT,
        ty: wgpu::BindingType::Buffer {
            ty: wgpu::BufferBindingType::Uniform,
            has_dynamic_offset: false,
            min_binding_size: wgpu::BufferSize::new(std::mem::size_of::<LayerUniform>() as u64),
        },
        count: None,
    });
    Some(
        device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("material layers"),
            entries: &entries,
        }),
    )
}

/// The bind group binding of a texture slot.
fn texture_binding(slot: usize) -> u32 {
    if slot < 10 {
        slot as u32
    } else {
        slot as u32 + 1
    }
}

pub(super) fn binding(
    device: &wgpu::Device,
    defaults: &DefaultMaterialTextures,
    uniform: &LayerUniform,
    uploaded: &[Option<UploadedDdsTexture>; LAYER_TEXTURE_SLOTS],
) -> Option<Arc<GpuLayers>> {
    let layout = layout(device)?;
    Some(binding_with_layout(
        device, &layout, defaults, uniform, uploaded,
    ))
}

pub(super) fn binding_with_layout(
    device: &wgpu::Device,
    layout: &wgpu::BindGroupLayout,
    defaults: &DefaultMaterialTextures,
    uniform: &LayerUniform,
    uploaded: &[Option<UploadedDdsTexture>; LAYER_TEXTURE_SLOTS],
) -> Arc<GpuLayers> {
    let views: Vec<_> = uploaded
        .iter()
        .enumerate()
        .map(|(index, uploaded)| {
            if let Some(uploaded) = uploaded {
                uploaded.texture.create_view(&wgpu::TextureViewDescriptor {
                    format: Some(uploaded.view_format),
                    ..Default::default()
                })
            } else {
                let texture = if index == 0 || index == DETAIL_MASK_SLOT || index >= OVERLAY_SLOT {
                    &defaults.layer_mask
                } else {
                    let set = if index < DETAIL_MASK_SLOT {
                        index - 1
                    } else {
                        index - GRIME_SLOT
                    };
                    match set % 3 {
                        0 => &defaults.base_color,
                        1 => &defaults.normal,
                        _ => &defaults.surface,
                    }
                };
                texture.create_view(&Default::default())
            }
        })
        .collect();
    let buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("material layer uniform"),
        contents: bytemuck::bytes_of(uniform),
        usage: wgpu::BufferUsages::UNIFORM,
    });
    let mut entries: Vec<_> = views
        .iter()
        .enumerate()
        .map(|(index, view)| wgpu::BindGroupEntry {
            binding: texture_binding(index),
            resource: wgpu::BindingResource::TextureView(view),
        })
        .collect();
    entries.push(wgpu::BindGroupEntry {
        binding: 10,
        resource: buffer.as_entire_binding(),
    });
    Arc::new(GpuLayers {
        bind_group: device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("material layer binding"),
            layout,
            entries: &entries,
        }),
        colour_only: (uniform.control[3] & LAYER_CONTROL_COLOUR_ONLY) != 0,
        _uniform: buffer,
        _textures: uploaded
            .iter()
            .flatten()
            .map(|texture| Arc::clone(&texture.texture))
            .collect(),
    })
}

pub(super) fn shader(device: &wgpu::Device, include_depth: bool) -> String {
    let depth = include_depth && lighting_depth::shadow_supported(device);
    let ibl = depth && lighting_depth::env_ibl_supported(device);
    assembled_shader_with_ibl(supported(device), depth, ibl)
}

pub(super) fn assembled_shader_with_ibl(layers_supported: bool, depth: bool, ibl: bool) -> String {
    let source = if layers_supported {
        include_str!("material_layers.wgsl")
    } else {
        "fn material_layers_colour_only() -> bool { return false; }
fn evaluate_material_layers(uv: vec2<f32>, base: vec4<f32>, view_ts: vec3<f32>) -> LayerSurface { return LayerSurface(base.rgb, vec3<f32>(0.0,0.0,1.0), vec3<f32>(1.0,0.66,0.0), vec3<f32>(0.0)); }"
    };
    let main = SHADER.replace("// MATERIAL_LAYER_FUNCTIONS", source);
    let shadows = if depth {
        include_str!("shadows.wgsl")
    } else {
        "fn shadow_visibility(world:vec3<f32>, normal:vec3<f32>) -> f32 { return 1.0; }\nfn shadow_visibility_screen(world:vec3<f32>, normal:vec3<f32>, pixel:vec2<f32>, light_dir:vec3<f32>) -> f32 { return 1.0; }"
    };
    let ambient = if depth {
        include_str!("ambient_occlusion.wgsl")
            .replace(
                "// AMBIENT_BINDINGS",
                "@group(3) @binding(4) var<uniform> ambient: AmbientParameters;",
            )
            .replace("LOAD_DEPTH", "textureLoad(shadow_depth,p,1,0)")
    } else {
        "fn studio_ambient_visibility(pixel:vec2<f32>) -> f32 { return 1.0; }\nfn studio_view_direction(world:vec3<f32>) -> vec3<f32> { return safe_normalize(camera.view_direction.xyz,vec3(0.0,0.0,-1.0)); }".to_owned()
    };
    let env_ibl = if ibl {
        r#"
struct StudioEnvUniform {
    sh: array<vec4<f32>, 9>,
    key_dir_layer: vec4<f32>,
    key_color_diff: vec4<f32>,
    fill_dir_spec: vec4<f32>,
    fill_color: vec4<f32>,
    rim_dir: vec4<f32>,
    rim_color: vec4<f32>,
    look: vec4<f32>,
};
@group(3) @binding(5) var studio_env_map: texture_2d_array<f32>;
@group(3) @binding(6) var studio_env_sampler: sampler;
@group(3) @binding(7) var<uniform> studio_env_uniform: StudioEnvUniform;

fn studio_wetness() -> f32 {
    return clamp(studio_env_uniform.look.x, 0.0, 1.0);
}

fn studio_exposure() -> f32 {
    return clamp(studio_env_uniform.look.y, 0.4, 2.5);
}

fn studio_env_rotation() -> vec2<f32> {
    return studio_env_uniform.look.zw;
}

fn studio_key_dir() -> vec3<f32> {
    return safe_normalize(studio_env_uniform.key_dir_layer.xyz, vec3<f32>(-0.45, 0.8, -0.55));
}

fn studio_key_colour() -> vec3<f32> {
    return studio_env_uniform.key_color_diff.rgb;
}

fn studio_fill_dir() -> vec3<f32> {
    return safe_normalize(studio_env_uniform.fill_dir_spec.xyz, vec3<f32>(0.70, 0.26, 0.44));
}

fn studio_fill_colour() -> vec3<f32> {
    return studio_env_uniform.fill_color.rgb;
}

fn studio_rim_dir() -> vec3<f32> {
    return safe_normalize(studio_env_uniform.rim_dir.xyz, vec3<f32>(0.22, 0.60, 0.76));
}

fn studio_rim_colour() -> vec3<f32> {
    return studio_env_uniform.rim_color.rgb;
}

fn studio_env_diff_gain() -> f32 {
    return studio_env_uniform.key_color_diff.w;
}

fn studio_env_spec_gain() -> f32 {
    return studio_env_uniform.fill_dir_spec.w;
}

fn studio_rotate_env_lookup(d: vec3<f32>) -> vec3<f32> {
    let sc = studio_env_rotation();
    return vec3<f32>(d.x * sc.y - d.z * sc.x, d.y, d.x * sc.x + d.z * sc.y);
}

fn studio_equirect_uv(dir: vec3<f32>) -> vec2<f32> {
    let d = safe_normalize(dir, vec3<f32>(0.0, 1.0, 0.0));
    let u = atan2(d.z, d.x) * 0.15915494309 + 0.5;
    let v = acos(clamp(d.y, -1.0, 1.0)) * 0.31830988618;
    return vec2<f32>(u, v);
}

fn studio_env_radiance(R: vec3<f32>, rough: f32, outdoor: bool) -> vec3<f32> {
    let local_r = studio_rotate_env_lookup(R);
    let uv = studio_equirect_uv(local_r);
    let layer = i32(round(clamp(studio_env_uniform.key_dir_layer.w, 0.0, 6.0)));
    let lod = clamp(rough, 0.0, 1.0) * 6.0;
    return max(textureSampleLevel(studio_env_map, studio_env_sampler, uv, layer, lod).rgb, vec3<f32>(0.015));
}

fn studio_env_irradiance(N: vec3<f32>, outdoor: bool) -> vec3<f32> {
    let n = studio_rotate_env_lookup(safe_normalize(N, vec3<f32>(0.0, 1.0, 0.0)));
    let basis = array<f32, 9>(
        0.28209479,
        0.48860251 * n.y,
        0.48860251 * n.z,
        0.48860251 * n.x,
        1.09254843 * n.x * n.y,
        1.09254843 * n.y * n.z,
        0.31539157 * (3.0 * n.z * n.z - 1.0),
        1.09254843 * n.x * n.z,
        0.54627422 * (n.x * n.x - n.y * n.y),
    );
    var sum = vec3<f32>(0.0);
    for (var i = 0u; i < 9u; i++) {
        sum += studio_env_uniform.sh[i].rgb * basis[i];
    }
    return max(sum, vec3<f32>(0.02));
}
"#
    } else {
        r#"
fn studio_wetness() -> f32 { return 0.0; }
fn studio_exposure() -> f32 { return 1.0; }
fn studio_env_rotation() -> vec2<f32> { return vec2<f32>(0.0, 1.0); }
fn studio_key_dir() -> vec3<f32> { return normalize(vec3<f32>(-0.45, 0.8, -0.55)); }
fn studio_key_colour() -> vec3<f32> {
    return select(vec3<f32>(1.00, 0.95, 0.88) * 2.85, vec3<f32>(1.00, 0.94, 0.84) * 3.45, camera.view_mode == 9u);
}
fn studio_fill_dir() -> vec3<f32> { return normalize(vec3<f32>(0.70, 0.26, 0.44)); }
fn studio_fill_colour() -> vec3<f32> {
    return select(vec3<f32>(0.64, 0.76, 0.94) * 0.78, vec3<f32>(0.54, 0.70, 0.96) * 0.68, camera.view_mode == 9u);
}
fn studio_rim_dir() -> vec3<f32> { return normalize(vec3<f32>(0.22, 0.60, 0.76)); }
fn studio_rim_colour() -> vec3<f32> {
    return select(vec3<f32>(0.96, 0.85, 0.74) * 0.62, vec3<f32>(0.84, 0.88, 0.94) * 0.42, camera.view_mode == 9u);
}
fn studio_env_diff_gain() -> f32 { return select(0.84, 0.92, camera.view_mode == 9u); }
fn studio_env_spec_gain() -> f32 { return select(0.88, 0.94, camera.view_mode == 9u); }
fn studio_env_radiance(R: vec3<f32>, rough: f32, outdoor: bool) -> vec3<f32> {
    return studio_hdr_environment(R, rough, outdoor);
}
fn studio_env_irradiance(N: vec3<f32>, outdoor: bool) -> vec3<f32> {
    return studio_hdr_irradiance(N, outdoor);
}
"#
    };
    format!(
        "{main}\n{shadows}\n{ambient}\n{env_ibl}\n{}\n{}\n{}",
        include_str!("studio_lighting.wgsl"),
        icon_studio::wgsl(),
        lighting_depth::SHADOW_FRAGMENT
    )
}

pub(super) fn apply(
    queue: &wgpu::Queue,
    material: &mut GpuMaterialBinding,
    layers: &Arc<GpuLayers>,
) {
    material.layers = Some(Arc::clone(layers));
    material.flags |= FLAG;
    queue.write_buffer(
        &material._uniform_buffer,
        0,
        bytemuck::bytes_of(&material.flags),
    );
}

pub(super) fn bind<'a>(pass: &mut wgpu::RenderPass<'a>, material: &'a GpuMaterialBinding) {
    pass.set_bind_group(0, &material.bind_group, &[]);
    if let Some(layers) = &material.layers {
        pass.set_bind_group(2, &layers.bind_group, &[]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn layer_uniform_preserves_group_zero_abi() {
        assert_eq!(std::mem::size_of::<LayerEntryUniform>(), 160);
        assert_eq!(std::mem::size_of::<LayerUniform>(), 656);
        assert_eq!(std::mem::size_of::<MaterialUniform>(), 288);
        let shader = include_str!("material_layers.wgsl");
        for binding in 0..=LAYER_TEXTURE_SLOTS {
            assert!(shader.contains(&format!("@group(2) @binding({binding})")));
        }
        assert!(shader.contains("textureSampleBias"));
    }

    #[test]
    fn the_base_colour_is_hidden_only_under_three_summed_layers() {
        let mut set = MaterialLayerSet {
            lod_index: 0,
            material_index: 0,
            uniform: LayerUniform {
                control: [1, 0, 0, 0],
                ..Default::default()
            },
            textures: std::array::from_fn(|_| None),
        };
        for layer in &mut set.uniform.layers {
            layer.properties[2] = 1.0;
        }
        assert!(set.hides_base_colour(), "layers on R, G and B");
        set.uniform.control[0] = 2;
        assert!(
            !set.hides_base_colour(),
            "masked overlays start from the base"
        );
        set.uniform.control[0] = 3;
        assert!(!set.hides_base_colour(), "the eye starts from the base");
        set.uniform.control[0] = 1;
        set.uniform.layers[2].properties[2] = 0.0;
        assert!(!set.hides_base_colour(), "channel B shows the base");
    }
}
