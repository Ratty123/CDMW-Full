//! Optional blurred HDRI world backdrop pass rendered behind the scene.

use crate::DEPTH_FORMAT;
use crate::environment_ibl::GpuEnvironmentIbl;
use bytemuck::{Pod, Zeroable};
use glam::Mat4;
use wgpu::util::DeviceExt;

const BACKDROP_WGSL: &str = r#"
struct BackdropUniform {
    inv_view_projection: mat4x4<f32>,
    // x: opacity (0..1), y: blur (0..1), z: layer (0..6), w: exposure (0.4..2.5)
    params: vec4<f32>,
    // x: sin(rot), y: cos(rot), z: output_is_srgb (0 or 1), w: unused
    rot_and_srgb: vec4<f32>,
};

@group(0) @binding(0) var<uniform> backdrop: BackdropUniform;
@group(0) @binding(1) var env_map: texture_2d_array<f32>;
@group(0) @binding(2) var env_sampler: sampler;

struct BackdropOut {
    @builtin(position) position: vec4<f32>,
    @location(0) ndc: vec2<f32>,
};

@vertex
fn vs_backdrop(@builtin(vertex_index) idx: u32) -> BackdropOut {
    let pos = vec2<f32>(
        f32((idx << 1u) & 2u) * 2.0 - 1.0,
        f32(idx & 2u) * 2.0 - 1.0,
    );
    var out: BackdropOut;
    out.position = vec4<f32>(pos, 0.99999, 1.0);
    out.ndc = pos;
    return out;
}

fn backdrop_srgb_to_linear(value: vec3<f32>) -> vec3<f32> {
    let bounded = clamp(value, vec3<f32>(0.0), vec3<f32>(1.0));
    let lower = bounded / 12.92;
    let upper = pow((bounded + vec3<f32>(0.055)) / 1.055, vec3<f32>(2.4));
    return select(upper, lower, bounded <= vec3<f32>(0.04045));
}

fn backdrop_agx_contrast(x: vec3<f32>) -> vec3<f32> {
    let x2 = x * x;
    let x4 = x2 * x2;
    return 15.5 * x4 * x2
        - 40.14 * x4 * x
        + 31.96 * x4
        - 6.868 * x2 * x
        + 0.4298 * x2
        + 0.1191 * x
        - vec3<f32>(0.00232);
}

fn backdrop_tone(colour: vec3<f32>, exposure: f32, output_is_srgb: bool) -> vec3<f32> {
    let agx_inset = mat3x3<f32>(
        vec3<f32>(0.842479062253094, 0.0423282422610123, 0.0423756549057051),
        vec3<f32>(0.0784335999999992, 0.878468636469772, 0.0784336),
        vec3<f32>(0.0792237451477643, 0.0791661274605434, 0.879142973793104),
    );
    let agx_outset = mat3x3<f32>(
        vec3<f32>(1.19687900512017, -0.0528968517574562, -0.0529716355144438),
        vec3<f32>(-0.0980208811401368, 1.15190312990417, -0.0980434501171241),
        vec3<f32>(-0.0990297440797205, -0.0989611768448433, 1.15107367264116),
    );
    let min_ev = -12.47393;
    let max_ev = 4.026069;
    let exposed = max(colour, vec3<f32>(0.0)) * (0.85 * clamp(exposure, 0.4, 2.5));
    var val = agx_inset * max(exposed, vec3<f32>(1e-10));
    val = clamp((log2(max(val, vec3<f32>(1e-10))) - vec3<f32>(min_ev)) / (max_ev - min_ev), vec3<f32>(0.0), vec3<f32>(1.0));
    val = backdrop_agx_contrast(val);
    val = clamp(agx_outset * val, vec3<f32>(0.0), vec3<f32>(1.0));
    return select(val, backdrop_srgb_to_linear(val), output_is_srgb);
}

@fragment
fn fs_backdrop(input: BackdropOut) -> @location(0) vec4<f32> {
    let near_h = backdrop.inv_view_projection * vec4<f32>(input.ndc, 0.0, 1.0);
    let far_h = backdrop.inv_view_projection * vec4<f32>(input.ndc, 1.0, 1.0);
    let near_w = near_h.xyz / near_h.w;
    let far_w = far_h.xyz / far_h.w;
    let delta = far_w - near_w;
    let len = length(delta);
    let dir = select(vec3<f32>(0.0, 0.0, -1.0), delta / max(len, 1e-6), len > 1e-6);

    let sc = backdrop.rot_and_srgb.xy;
    let local_r = vec3<f32>(dir.x * sc.y - dir.z * sc.x, dir.y, dir.x * sc.x + dir.z * sc.y);
    let d = normalize(local_r);
    let u = atan2(d.z, d.x) * 0.15915494309 + 0.5;
    let v = acos(clamp(d.y, -1.0, 1.0)) * 0.31830988618;

    let layer = i32(round(clamp(backdrop.params.z, 0.0, 6.0)));
    let lod = clamp(backdrop.params.y, 0.0, 1.0) * 6.0;
    let hdr = max(textureSampleLevel(env_map, env_sampler, vec2<f32>(u, v), layer, lod).rgb, vec3<f32>(0.015));
    let rgb = backdrop_tone(hdr, backdrop.params.w, backdrop.rot_and_srgb.z > 0.5);
    return vec4<f32>(rgb, clamp(backdrop.params.x, 0.0, 1.0));
}
"#;

#[repr(C)]
#[derive(Debug, Clone, Copy, Pod, Zeroable)]
struct BackdropUniform {
    inv_view_projection: [[f32; 4]; 4],
    params: [f32; 4],
    rot_and_srgb: [f32; 4],
}

pub(super) struct EnvBackdrop {
    pipeline: wgpu::RenderPipeline,
    uniform_buffer: wgpu::Buffer,
    bind_group: wgpu::BindGroup,
}

impl EnvBackdrop {
    pub(super) fn new(
        device: &wgpu::Device,
        format: wgpu::TextureFormat,
        sample_count: u32,
        env_ibl: &GpuEnvironmentIbl,
    ) -> Self {
        let shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("CDMW HDRI backdrop shader"),
            source: wgpu::ShaderSource::Wgsl(BACKDROP_WGSL.into()),
        });
        let layout = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("CDMW HDRI backdrop bind group layout"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2Array,
                        multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                    count: None,
                },
            ],
        });
        let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("CDMW HDRI backdrop pipeline layout"),
            bind_group_layouts: &[Some(&layout)],
            immediate_size: 0,
        });
        let pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("CDMW HDRI backdrop pipeline"),
            layout: Some(&pipeline_layout),
            vertex: wgpu::VertexState {
                module: &shader,
                entry_point: Some("vs_backdrop"),
                compilation_options: Default::default(),
                buffers: &[],
            },
            fragment: Some(wgpu::FragmentState {
                module: &shader,
                entry_point: Some("fs_backdrop"),
                compilation_options: Default::default(),
                targets: &[Some(wgpu::ColorTargetState {
                    format,
                    blend: Some(wgpu::BlendState::ALPHA_BLENDING),
                    write_mask: wgpu::ColorWrites::ALL,
                })],
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList,
                cull_mode: None,
                ..Default::default()
            },
            depth_stencil: Some(wgpu::DepthStencilState {
                format: DEPTH_FORMAT,
                depth_write_enabled: Some(false),
                depth_compare: Some(wgpu::CompareFunction::Always),
                stencil: Default::default(),
                bias: Default::default(),
            }),
            multisample: wgpu::MultisampleState {
                count: sample_count,
                mask: !0,
                alpha_to_coverage_enabled: false,
            },
            multiview_mask: None,
            cache: None,
        });
        let initial = BackdropUniform {
            inv_view_projection: Mat4::IDENTITY.to_cols_array_2d(),
            params: [0.0, 0.5, 0.0, 1.0],
            rot_and_srgb: [0.0, 1.0, f32::from(format.is_srgb()), 0.0],
        };
        let uniform_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("CDMW HDRI backdrop uniform"),
            contents: bytemuck::bytes_of(&initial),
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
        });
        let bind_group = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("CDMW HDRI backdrop bind group"),
            layout: &layout,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: uniform_buffer.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: wgpu::BindingResource::TextureView(&env_ibl.view),
                },
                wgpu::BindGroupEntry {
                    binding: 2,
                    resource: wgpu::BindingResource::Sampler(&env_ibl.sampler),
                },
            ],
        });
        Self {
            pipeline,
            uniform_buffer,
            bind_group,
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn draw<'a>(
        &'a self,
        queue: &wgpu::Queue,
        pass: &mut wgpu::RenderPass<'a>,
        view_projection: [[f32; 4]; 4],
        opacity: f32,
        blur: f32,
        layer: u32,
        exposure: f32,
        rot_sin_cos: [f32; 2],
        output_is_srgb: bool,
    ) {
        let inv_vp = Mat4::from_cols_array_2d(&view_projection)
            .inverse()
            .to_cols_array_2d();
        let uniform = BackdropUniform {
            inv_view_projection: inv_vp,
            params: [
                opacity.clamp(0.0, 1.0),
                blur.clamp(0.0, 1.0),
                layer as f32,
                exposure.clamp(0.4, 2.5),
            ],
            rot_and_srgb: [
                rot_sin_cos[0],
                rot_sin_cos[1],
                if output_is_srgb { 1.0 } else { 0.0 },
                0.0,
            ],
        };
        queue.write_buffer(&self.uniform_buffer, 0, bytemuck::bytes_of(&uniform));
        pass.set_pipeline(&self.pipeline);
        pass.set_bind_group(0, &self.bind_group, &[]);
        pass.draw(0..3, 0..1);
    }
}
