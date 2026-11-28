//! Shared `Rgba16Float` HDR pass for effect particles and lightning meshes,
//! plus optional screen-space refraction (`_sceneDistortionIntensity`).
//!
//! Effects accumulate premultiplied linear light without clamping, so
//! overlapping additive cores keep their energy. One composite then applies ACES
//! after blending and lays the result over the finished scene as
//! `scene * (1 - coverage) + tonemap(light)`. Alpha particles still occlude
//! because their coverage accumulates in alpha; additive batches leave alpha
//! untouched. A multi-mip bloom chain reads the same accumulation and adds a
//! halo where effect light exceeds the display range.
//!
//! The pass reuses the scene's depth attachment read-only, so its colour target
//! matches the scene's sample count and is resolved before the post passes.
use super::*;
use std::cell::{Cell, RefCell};
use wgpu::util::DeviceExt;

pub(super) const HDR_FORMAT: wgpu::TextureFormat = wgpu::TextureFormat::Rgba16Float;
pub(super) const DISTORTION_FORMAT: wgpu::TextureFormat = wgpu::TextureFormat::Rgba16Float;
/// Number of bloom mips below the half-resolution prefilter target.
const BLOOM_LEVELS: usize = 5;
/// Effect light above this luminance feeds the soft-knee bloom chain.
pub(super) const BLOOM_THRESHOLD: f32 = 0.85;
/// Soft-knee transition half-width around the bloom threshold.
const BLOOM_KNEE: f32 = 0.30;
/// Default fraction of the accumulated halo laid over the scene.
pub(super) const DEFAULT_BLOOM_STRENGTH: f32 = 0.75;

const POST_SHADER: &str = r#"
@group(0) @binding(0) var source: texture_2d<f32>;
@group(0) @binding(1) var linear_sampler: sampler;
struct Quad { @builtin(position) position: vec4<f32>, @location(0) uv: vec2<f32> };
@vertex fn vs(@builtin(vertex_index) index: u32) -> Quad {
    let uv = vec2<f32>(f32((index << 1u) & 2u), f32(index & 2u));
    var out: Quad;
    out.position = vec4<f32>(uv * vec2<f32>(2.0, -2.0) + vec2<f32>(-1.0, 1.0), 0.0, 1.0);
    out.uv = uv;
    return out;
}
fn aces(value: vec3<f32>) -> vec3<f32> {
    let x = max(value, vec3<f32>(0.0));
    return clamp((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), vec3<f32>(0.0), vec3<f32>(1.0));
}
fn encode(linear: vec3<f32>) -> vec3<f32> {
    if OUTPUT_IS_SRGB { return linear; }
    return select(1.055 * pow(linear, vec3<f32>(1.0 / 2.4)) - 0.055,
        linear * 12.92, linear <= vec3<f32>(0.0031308));
}
fn luminance(rgb: vec3<f32>) -> f32 { return dot(rgb, vec3<f32>(0.2126, 0.7152, 0.0722)); }

// Premultiplied composite with a single tone map after all effects blended.
@fragment fn composite(input: Quad) -> @location(0) vec4<f32> {
    let hdr = textureSampleLevel(source, linear_sampler, input.uv, 0.0);
    return vec4<f32>(encode(aces(hdr.rgb)), clamp(hdr.a, 0.0, 1.0));
}

// Soft-knee bloom prefilter: catches mid-bright emissive rims smoothly without triggering on dim sprites.
@fragment fn prefilter(input: Quad) -> @location(0) vec4<f32> {
    let texel = 1.0 / vec2<f32>(textureDimensions(source));
    var light = vec3<f32>(0.0);
    for (var y = -1; y <= 1; y += 2) {
        for (var x = -1; x <= 1; x += 2) {
            light += textureSampleLevel(source, linear_sampler, input.uv + vec2<f32>(f32(x), f32(y)) * texel * 0.5, 0.0).rgb;
        }
    }
    light *= 0.25;
    let level = luminance(light);
    let rq = clamp(level - BLOOM_THRESHOLD + BLOOM_KNEE, 0.0, 2.0 * BLOOM_KNEE);
    let soft = (rq * rq) / max(4.0 * BLOOM_KNEE, 0.0001);
    let bright = max(max(level - BLOOM_THRESHOLD, 0.0), soft);
    return vec4<f32>(light * (bright / max(level, 0.0001)), 0.0);
}

// 13-tap-equivalent box downsample from four bilinear taps.
@fragment fn downsample(input: Quad) -> @location(0) vec4<f32> {
    let texel = 1.0 / vec2<f32>(textureDimensions(source));
    var light = vec3<f32>(0.0);
    for (var y = -1; y <= 1; y += 2) {
        for (var x = -1; x <= 1; x += 2) {
            light += textureSampleLevel(source, linear_sampler, input.uv + vec2<f32>(f32(x), f32(y)) * texel, 0.0).rgb;
        }
    }
    return vec4<f32>(light * 0.25, 0.0);
}

// Tent upsample; blended additively into the next larger mip.
@fragment fn upsample(input: Quad) -> @location(0) vec4<f32> {
    let texel = 1.0 / vec2<f32>(textureDimensions(source));
    var light = textureSampleLevel(source, linear_sampler, input.uv, 0.0).rgb * 4.0;
    light += textureSampleLevel(source, linear_sampler, input.uv + vec2<f32>(texel.x, 0.0), 0.0).rgb * 2.0;
    light += textureSampleLevel(source, linear_sampler, input.uv - vec2<f32>(texel.x, 0.0), 0.0).rgb * 2.0;
    light += textureSampleLevel(source, linear_sampler, input.uv + vec2<f32>(0.0, texel.y), 0.0).rgb * 2.0;
    light += textureSampleLevel(source, linear_sampler, input.uv - vec2<f32>(0.0, texel.y), 0.0).rgb * 2.0;
    light += textureSampleLevel(source, linear_sampler, input.uv + texel, 0.0).rgb;
    light += textureSampleLevel(source, linear_sampler, input.uv - texel, 0.0).rgb;
    light += textureSampleLevel(source, linear_sampler, input.uv + vec2<f32>(texel.x, -texel.y), 0.0).rgb;
    light += textureSampleLevel(source, linear_sampler, input.uv + vec2<f32>(-texel.x, texel.y), 0.0).rgb;
    return vec4<f32>(light / 16.0, 0.0);
}
"#;

const HALO_SHADER: &str = r#"
@group(0) @binding(0) var source: texture_2d<f32>;
@group(0) @binding(1) var linear_sampler: sampler;
@group(1) @binding(0) var<uniform> bloom_params: vec4<f32>;
struct Quad { @builtin(position) position: vec4<f32>, @location(0) uv: vec2<f32> };
@vertex fn vs(@builtin(vertex_index) index: u32) -> Quad {
    let uv = vec2<f32>(f32((index << 1u) & 2u), f32(index & 2u));
    var out: Quad;
    out.position = vec4<f32>(uv * vec2<f32>(2.0, -2.0) + vec2<f32>(-1.0, 1.0), 0.0, 1.0);
    out.uv = uv;
    return out;
}
fn encode(linear: vec3<f32>) -> vec3<f32> {
    if OUTPUT_IS_SRGB { return linear; }
    return select(1.055 * pow(linear, vec3<f32>(1.0 / 2.4)) - 0.055,
        linear * 12.92, linear <= vec3<f32>(0.0031308));
}
@fragment fn halo(input: Quad) -> @location(0) vec4<f32> {
    let light = textureSampleLevel(source, linear_sampler, input.uv, 0.0).rgb * clamp(bloom_params.x, 0.0, 2.0);
    let compressed = light / (1.0 + max(light.r, max(light.g, light.b)));
    return vec4<f32>(encode(compressed), 0.0);
}
"#;

pub(super) const REFRACT_SHADER: &str = r#"
@group(0) @binding(0) var scene_tex: texture_2d<f32>;
@group(0) @binding(1) var linear_sampler: sampler;
@group(1) @binding(0) var distortion_tex: texture_2d<f32>;
@group(1) @binding(1) var distortion_sampler: sampler;
struct Quad { @builtin(position) position: vec4<f32>, @location(0) uv: vec2<f32> };
@vertex fn vs(@builtin(vertex_index) index: u32) -> Quad {
    let uv = vec2<f32>(f32((index << 1u) & 2u), f32(index & 2u));
    var out: Quad;
    out.position = vec4<f32>(uv * vec2<f32>(2.0, -2.0) + vec2<f32>(-1.0, 1.0), 0.0, 1.0);
    out.uv = uv;
    return out;
}
@fragment fn refract(input: Quad) -> @location(0) vec4<f32> {
    let d = textureSampleLevel(distortion_tex, distortion_sampler, input.uv, 0.0);
    let refracted_uv = clamp(input.uv + d.xy * 0.035, vec2<f32>(0.0005), vec2<f32>(0.9995));
    return textureSampleLevel(scene_tex, linear_sampler, refracted_uv, 0.0);
}
"#;

struct Target {
    texture: wgpu::Texture,
    view: wgpu::TextureView,
    binding: wgpu::BindGroup,
}

struct RefractionTargets {
    size: [u32; 2],
    scene_multisample: Option<wgpu::TextureView>,
    scene: Target,
    distortion_multisample: Option<wgpu::TextureView>,
    distortion: Target,
}

struct Targets {
    size: [u32; 2],
    multisample: Option<wgpu::TextureView>,
    resolved: Target,
    mips: Vec<Target>,
}

/// Owns the HDR accumulation, its composite, the effect bloom chain, and
/// optional screen-space refraction buffers.
pub(super) struct EffectHdr {
    output_format: wgpu::TextureFormat,
    sample_count: u32,
    composite: wgpu::RenderPipeline,
    prefilter: wgpu::RenderPipeline,
    downsample: wgpu::RenderPipeline,
    upsample: wgpu::RenderPipeline,
    halo: wgpu::RenderPipeline,
    refract_resolve: wgpu::RenderPipeline,
    layout: wgpu::BindGroupLayout,
    sampler: wgpu::Sampler,
    bloom_buffer: wgpu::Buffer,
    bloom_bind_group: wgpu::BindGroup,
    bloom_strength: Cell<f32>,
    targets: RefCell<Option<Targets>>,
    refraction_targets: RefCell<Option<RefractionTargets>>,
}

/// Blend states for the two effect kinds when they write into the HDR target.
pub(super) fn particle_blend(additive: bool) -> wgpu::BlendState {
    if additive {
        wgpu::BlendState {
            color: wgpu::BlendComponent {
                src_factor: wgpu::BlendFactor::One,
                dst_factor: wgpu::BlendFactor::One,
                operation: wgpu::BlendOperation::Add,
            },
            // Additive light adds no coverage: the scene stays visible beneath it.
            alpha: wgpu::BlendComponent {
                src_factor: wgpu::BlendFactor::Zero,
                dst_factor: wgpu::BlendFactor::One,
                operation: wgpu::BlendOperation::Add,
            },
        }
    } else {
        wgpu::BlendState::PREMULTIPLIED_ALPHA_BLENDING
    }
}

impl EffectHdr {
    pub(super) fn new(
        device: &wgpu::Device,
        output: wgpu::TextureFormat,
        sample_count: u32,
    ) -> Self {
        let layout = create_post_texture_bind_group_layout(device);
        let sampler = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("effect HDR sampler"),
            address_mode_u: wgpu::AddressMode::ClampToEdge,
            address_mode_v: wgpu::AddressMode::ClampToEdge,
            mag_filter: wgpu::FilterMode::Linear,
            min_filter: wgpu::FilterMode::Linear,
            ..Default::default()
        });
        let source = POST_SHADER
            .replace(
                "OUTPUT_IS_SRGB",
                if output.is_srgb() { "true" } else { "false" },
            )
            .replace("BLOOM_THRESHOLD", &format!("{BLOOM_THRESHOLD:.4}"))
            .replace("BLOOM_KNEE", &format!("{BLOOM_KNEE:.4}"));
        let module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("effect HDR post"),
            source: wgpu::ShaderSource::Wgsl(source.into()),
        });
        let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("effect HDR post layout"),
            bind_group_layouts: &[Some(&layout)],
            immediate_size: 0,
        });
        let bloom_params_layout =
            device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                label: Some("effect bloom params layout"),
                entries: &[wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                }],
            });
        let initial_bloom = [DEFAULT_BLOOM_STRENGTH, 0.0_f32, 0.0, 0.0];
        let bloom_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("effect bloom params"),
            contents: bytemuck::cast_slice(&initial_bloom),
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
        });
        let bloom_bind_group = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("effect bloom params bind group"),
            layout: &bloom_params_layout,
            entries: &[wgpu::BindGroupEntry {
                binding: 0,
                resource: bloom_buffer.as_entire_binding(),
            }],
        });
        let halo_source = HALO_SHADER.replace(
            "OUTPUT_IS_SRGB",
            if output.is_srgb() { "true" } else { "false" },
        );
        let halo_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("effect HDR halo"),
            source: wgpu::ShaderSource::Wgsl(halo_source.into()),
        });
        let halo_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("effect HDR halo layout"),
            bind_group_layouts: &[Some(&layout), Some(&bloom_params_layout)],
            immediate_size: 0,
        });
        let refract_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("effect refraction resolve"),
            source: wgpu::ShaderSource::Wgsl(REFRACT_SHADER.into()),
        });
        let refract_pipeline_layout =
            device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
                label: Some("effect refraction resolve layout"),
                bind_group_layouts: &[Some(&layout), Some(&layout)],
                immediate_size: 0,
            });
        let make_pipeline = |entry: &str,
                             pipe_layout: &wgpu::PipelineLayout,
                             shader_mod: &wgpu::ShaderModule,
                             format,
                             blend: Option<wgpu::BlendState>| {
            device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
                label: Some(entry),
                layout: Some(pipe_layout),
                vertex: wgpu::VertexState {
                    module: shader_mod,
                    entry_point: Some("vs"),
                    compilation_options: Default::default(),
                    buffers: &[],
                },
                primitive: Default::default(),
                depth_stencil: None,
                multisample: Default::default(),
                fragment: Some(wgpu::FragmentState {
                    module: shader_mod,
                    entry_point: Some(entry),
                    compilation_options: Default::default(),
                    targets: &[Some(wgpu::ColorTargetState {
                        format,
                        blend,
                        write_mask: wgpu::ColorWrites::ALL,
                    })],
                }),
                multiview_mask: None,
                cache: None,
            })
        };
        let pipeline = |entry: &str, format, blend: Option<wgpu::BlendState>| {
            make_pipeline(entry, &pipeline_layout, &module, format, blend)
        };
        let additive = wgpu::BlendState {
            color: wgpu::BlendComponent {
                src_factor: wgpu::BlendFactor::One,
                dst_factor: wgpu::BlendFactor::One,
                operation: wgpu::BlendOperation::Add,
            },
            alpha: wgpu::BlendComponent::OVER,
        };
        let screen = wgpu::BlendState {
            color: wgpu::BlendComponent {
                src_factor: wgpu::BlendFactor::OneMinusDst,
                dst_factor: wgpu::BlendFactor::One,
                operation: wgpu::BlendOperation::Add,
            },
            alpha: wgpu::BlendComponent {
                src_factor: wgpu::BlendFactor::Zero,
                dst_factor: wgpu::BlendFactor::One,
                operation: wgpu::BlendOperation::Add,
            },
        };
        Self {
            output_format: output,
            sample_count,
            composite: pipeline(
                "composite",
                output,
                Some(wgpu::BlendState::PREMULTIPLIED_ALPHA_BLENDING),
            ),
            prefilter: pipeline("prefilter", HDR_FORMAT, None),
            downsample: pipeline("downsample", HDR_FORMAT, None),
            upsample: pipeline("upsample", HDR_FORMAT, Some(additive)),
            halo: make_pipeline(
                "halo",
                &halo_pipeline_layout,
                &halo_module,
                output,
                Some(screen),
            ),
            refract_resolve: device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
                label: Some("refract"),
                layout: Some(&refract_pipeline_layout),
                vertex: wgpu::VertexState {
                    module: &refract_module,
                    entry_point: Some("vs"),
                    compilation_options: Default::default(),
                    buffers: &[],
                },
                primitive: Default::default(),
                depth_stencil: None,
                multisample: wgpu::MultisampleState {
                    count: sample_count,
                    ..Default::default()
                },
                fragment: Some(wgpu::FragmentState {
                    module: &refract_module,
                    entry_point: Some("refract"),
                    compilation_options: Default::default(),
                    targets: &[Some(wgpu::ColorTargetState {
                        format: output,
                        blend: None,
                        write_mask: wgpu::ColorWrites::ALL,
                    })],
                }),
                multiview_mask: None,
                cache: None,
            }),
            layout,
            sampler,
            bloom_buffer,
            bloom_bind_group,
            bloom_strength: Cell::new(DEFAULT_BLOOM_STRENGTH),
            targets: RefCell::new(None),
            refraction_targets: RefCell::new(None),
        }
    }

    pub(super) fn set_bloom_strength(&self, queue: &wgpu::Queue, strength: f32) {
        let clamped = if strength.is_finite() {
            strength.clamp(0.0, 2.0)
        } else {
            DEFAULT_BLOOM_STRENGTH
        };
        if (clamped - self.bloom_strength.get()).abs() > 1.0e-4 {
            self.bloom_strength.set(clamped);
            queue.write_buffer(
                &self.bloom_buffer,
                0,
                bytemuck::cast_slice(&[clamped, 0.0_f32, 0.0, 0.0]),
            );
        }
    }

    fn target_with_format(
        &self,
        device: &wgpu::Device,
        size: [u32; 2],
        format: wgpu::TextureFormat,
        label: &str,
    ) -> Target {
        let texture = device.create_texture(&wgpu::TextureDescriptor {
            label: Some(label),
            size: wgpu::Extent3d {
                width: size[0],
                height: size[1],
                depth_or_array_layers: 1,
            },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT
                | wgpu::TextureUsages::TEXTURE_BINDING
                | wgpu::TextureUsages::COPY_SRC,
            view_formats: &[],
        });
        let view = texture.create_view(&Default::default());
        let binding = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some(label),
            layout: &self.layout,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: wgpu::BindingResource::TextureView(&view),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: wgpu::BindingResource::Sampler(&self.sampler),
                },
            ],
        });
        Target {
            texture,
            view,
            binding,
        }
    }

    fn target(&self, device: &wgpu::Device, size: [u32; 2], label: &str) -> Target {
        self.target_with_format(device, size, HDR_FORMAT, label)
    }

    fn ensure_targets(&self, device: &wgpu::Device, size: [u32; 2]) {
        let mut storage = self.targets.borrow_mut();
        if storage.as_ref().is_some_and(|targets| targets.size == size) {
            return;
        }
        let multisample = (self.sample_count > 1).then(|| {
            device
                .create_texture(&wgpu::TextureDescriptor {
                    label: Some("effect HDR multisample"),
                    size: wgpu::Extent3d {
                        width: size[0],
                        height: size[1],
                        depth_or_array_layers: 1,
                    },
                    mip_level_count: 1,
                    sample_count: self.sample_count,
                    dimension: wgpu::TextureDimension::D2,
                    format: HDR_FORMAT,
                    usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
                    view_formats: &[],
                })
                .create_view(&Default::default())
        });
        let resolved = self.target(device, size, "effect HDR accumulation");
        let mut mips = Vec::with_capacity(BLOOM_LEVELS);
        let mut mip = [size[0].div_ceil(2).max(1), size[1].div_ceil(2).max(1)];
        for _ in 0..BLOOM_LEVELS {
            mips.push(self.target(device, mip, "effect bloom mip"));
            if mip == [1, 1] {
                break;
            }
            mip = [mip[0].div_ceil(2).max(1), mip[1].div_ceil(2).max(1)];
        }
        *storage = Some(Targets {
            size,
            multisample,
            resolved,
            mips,
        });
    }

    fn ensure_refraction_targets(&self, device: &wgpu::Device, size: [u32; 2]) {
        let mut storage = self.refraction_targets.borrow_mut();
        if storage.as_ref().is_some_and(|targets| targets.size == size) {
            return;
        }
        let ms_view = |format, label| {
            (self.sample_count > 1).then(|| {
                device
                    .create_texture(&wgpu::TextureDescriptor {
                        label: Some(label),
                        size: wgpu::Extent3d {
                            width: size[0],
                            height: size[1],
                            depth_or_array_layers: 1,
                        },
                        mip_level_count: 1,
                        sample_count: self.sample_count,
                        dimension: wgpu::TextureDimension::D2,
                        format,
                        usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
                        view_formats: &[],
                    })
                    .create_view(&Default::default())
            })
        };
        let scene_multisample = ms_view(self.output_format, "effect refraction scene MS");
        let scene =
            self.target_with_format(device, size, self.output_format, "effect refraction scene");
        let distortion_multisample = ms_view(DISTORTION_FORMAT, "effect distortion offset MS");
        let distortion =
            self.target_with_format(device, size, DISTORTION_FORMAT, "effect distortion offset");
        *storage = Some(RefractionTargets {
            size,
            scene_multisample,
            scene,
            distortion_multisample,
            distortion,
        });
    }

    /// Render the opaque scene into a sampled offscreen target when refraction
    /// particles are active so `resolve_refraction` can sample it without
    /// requiring `COPY_SRC` on the presentation swapchain.
    pub(super) fn prepare_refraction_scene(
        &self,
        device: &wgpu::Device,
        size: [u32; 2],
        draw_scene: impl FnOnce(&wgpu::TextureView, Option<&wgpu::TextureView>),
    ) {
        self.ensure_refraction_targets(device, size);
        let storage = self.refraction_targets.borrow();
        let targets = storage.as_ref().expect("refraction targets");
        draw_scene(&targets.scene.view, targets.scene_multisample.as_ref());
    }

    /// Draw distortion offset batches depth-tested against `depth`, then
    /// sample the captured opaque scene with refracted UVs onto `output` (and optional `resolve_target`).
    #[allow(clippy::too_many_arguments)]
    pub(super) fn resolve_refraction(
        &self,
        device: &wgpu::Device,
        encoder: &mut wgpu::CommandEncoder,
        output: &wgpu::TextureView,
        resolve_target: Option<&wgpu::TextureView>,
        depth: &wgpu::TextureView,
        size: [u32; 2],
        viewport: [f32; 4],
        draw_distortion: impl FnOnce(&mut wgpu::RenderPass<'_>),
    ) {
        self.ensure_refraction_targets(device, size);
        let storage = self.refraction_targets.borrow();
        let targets = storage.as_ref().expect("refraction targets");
        let [x, y, w, h] = viewport;
        let scissor = clamp_scissor(size, [x, y, w, h]);
        {
            let (colour, resolve) = match &targets.distortion_multisample {
                Some(view) => (view, Some(&targets.distortion.view)),
                None => (&targets.distortion.view, None),
            };
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("CDMW effect distortion offsets"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: colour,
                    resolve_target: resolve,
                    depth_slice: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color::TRANSPARENT),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: depth,
                    depth_ops: None,
                    stencil_ops: None,
                }),
                timestamp_writes: None,
                occlusion_query_set: None,
                multiview_mask: None,
            });
            pass.set_viewport(x, y, w, h, 0.0, 1.0);
            pass.set_scissor_rect(scissor[0], scissor[1], scissor[2], scissor[3]);
            draw_distortion(&mut pass);
        }
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("CDMW effect refraction resolve"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: output,
                resolve_target,
                depth_slice: None,
                ops: wgpu::Operations {
                    load: wgpu::LoadOp::Load,
                    store: wgpu::StoreOp::Store,
                },
            })],
            depth_stencil_attachment: None,
            timestamp_writes: None,
            occlusion_query_set: None,
            multiview_mask: None,
        });
        pass.set_scissor_rect(scissor[0], scissor[1], scissor[2], scissor[3]);
        pass.set_pipeline(&self.refract_resolve);
        pass.set_bind_group(0, &targets.scene.binding, &[]);
        pass.set_bind_group(1, &targets.distortion.binding, &[]);
        pass.draw(0..3, 0..1);
    }

    /// The resolved accumulation of the last `record`, for proofs.
    pub(super) fn accumulation_texture(&self) -> Option<std::cell::Ref<'_, wgpu::Texture>> {
        std::cell::Ref::filter_map(self.targets.borrow(), |targets| {
            targets.as_ref().map(|targets| &targets.resolved.texture)
        })
        .ok()
    }

    /// Draw effects into the HDR target with `draw`, then tone map them over
    /// `output` and add their bloom. `depth` is the scene depth, read-only.
    #[allow(clippy::too_many_arguments)]
    pub(super) fn record(
        &self,
        device: &wgpu::Device,
        encoder: &mut wgpu::CommandEncoder,
        output: &wgpu::TextureView,
        depth: &wgpu::TextureView,
        size: [u32; 2],
        viewport: [f32; 4],
        draw: impl FnOnce(&mut wgpu::RenderPass<'_>),
    ) {
        self.ensure_targets(device, size);
        let storage = self.targets.borrow();
        let targets = storage.as_ref().expect("effect HDR targets");
        let [x, y, w, h] = viewport;
        let scissor = clamp_scissor(size, [x, y, w, h]);
        {
            let (colour, resolve) = match &targets.multisample {
                Some(view) => (view, Some(&targets.resolved.view)),
                None => (&targets.resolved.view, None),
            };
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("CDMW HDR effects"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: colour,
                    resolve_target: resolve,
                    depth_slice: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color::TRANSPARENT),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                // Read-only: soft particles sample this same attachment.
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: depth,
                    depth_ops: None,
                    stencil_ops: None,
                }),
                timestamp_writes: None,
                occlusion_query_set: None,
                multiview_mask: None,
            });
            pass.set_viewport(x, y, w, h, 0.0, 1.0);
            pass.set_scissor_rect(scissor[0], scissor[1], scissor[2], scissor[3]);
            draw(&mut pass);
        }
        let post = |encoder: &mut wgpu::CommandEncoder,
                    pipeline: &wgpu::RenderPipeline,
                    source: &wgpu::BindGroup,
                    target: &wgpu::TextureView,
                    clear: bool,
                    rect: Option<[u32; 4]>| {
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("CDMW HDR effect post"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: target,
                    resolve_target: None,
                    depth_slice: None,
                    ops: wgpu::Operations {
                        load: if clear {
                            wgpu::LoadOp::Clear(wgpu::Color::TRANSPARENT)
                        } else {
                            wgpu::LoadOp::Load
                        },
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: None,
                timestamp_writes: None,
                occlusion_query_set: None,
                multiview_mask: None,
            });
            if let Some([x, y, w, h]) = rect {
                pass.set_scissor_rect(x, y, w, h);
            }
            pass.set_pipeline(pipeline);
            pass.set_bind_group(0, source, &[]);
            pass.draw(0..3, 0..1);
        };
        post(
            encoder,
            &self.composite,
            &targets.resolved.binding,
            output,
            false,
            Some(scissor),
        );
        // Multi-mip bloom: prefilter at half size, walk down, then add back up.
        let mips = &targets.mips;
        post(
            encoder,
            &self.prefilter,
            &targets.resolved.binding,
            &mips[0].view,
            true,
            None,
        );
        for level in 1..mips.len() {
            post(
                encoder,
                &self.downsample,
                &mips[level - 1].binding,
                &mips[level].view,
                true,
                None,
            );
        }
        for level in (1..mips.len()).rev() {
            post(
                encoder,
                &self.upsample,
                &mips[level].binding,
                &mips[level - 1].view,
                false,
                None,
            );
        }
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("CDMW HDR effect halo"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: output,
                resolve_target: None,
                depth_slice: None,
                ops: wgpu::Operations {
                    load: wgpu::LoadOp::Load,
                    store: wgpu::StoreOp::Store,
                },
            })],
            depth_stencil_attachment: None,
            timestamp_writes: None,
            occlusion_query_set: None,
            multiview_mask: None,
        });
        pass.set_scissor_rect(scissor[0], scissor[1], scissor[2], scissor[3]);
        pass.set_pipeline(&self.halo);
        pass.set_bind_group(0, &mips[0].binding, &[]);
        pass.set_bind_group(1, &self.bloom_bind_group, &[]);
        pass.draw(0..3, 0..1);
    }
}

fn clamp_scissor(size: [u32; 2], viewport: [f32; 4]) -> [u32; 4] {
    let [x, y, w, h] = viewport;
    let scissor = [
        x.floor().max(0.0) as u32,
        y.floor().max(0.0) as u32,
        ((x + w).ceil() - x.floor()).max(1.0) as u32,
        ((y + h).ceil() - y.floor()).max(1.0) as u32,
    ];
    [
        scissor[0].min(size[0].saturating_sub(1)),
        scissor[1].min(size[1].saturating_sub(1)),
        scissor[2].min(size[0] - scissor[0].min(size[0].saturating_sub(1))),
        scissor[3].min(size[1] - scissor[1].min(size[1].saturating_sub(1))),
    ]
}
