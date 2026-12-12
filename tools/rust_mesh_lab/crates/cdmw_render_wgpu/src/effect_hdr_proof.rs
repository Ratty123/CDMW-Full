//! Pixel assertions for the shared HDR VFX pass: energy kept until one post-blend
//! tone map, alpha occlusion, multi-mip bloom, secondary dissolve/scroll,
//! a decoded secondary texture and the Fresnel mask. Synthetic data only, through
//! the production pipelines, at 1x and 4x MSAA.
use super::*;

const SIZE: u32 = 64;

/// Run the HDR effect proofs on a headless DX12 device.
pub async fn run_headless_effect_hdr_proof() -> Result<String, RenderError> {
    let mut descriptor = wgpu::InstanceDescriptor::new_without_display_handle();
    descriptor.backends = wgpu::Backends::DX12;
    let instance = wgpu::Instance::new(descriptor);
    let adapter = instance
        .request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::HighPerformance,
            force_fallback_adapter: false,
            compatible_surface: None,
            apply_limit_buckets: false,
        })
        .await
        .map_err(|_| RenderError::NoAdapter)?;
    let (device, queue) = adapter
        .request_device(&wgpu::DeviceDescriptor {
            label: Some("effect HDR proof"),
            required_features: wgpu::Features::empty(),
            required_limits: wgpu::Limits::default(),
            experimental_features: wgpu::ExperimentalFeatures::disabled(),
            memory_hints: wgpu::MemoryHints::Performance,
            trace: wgpu::Trace::Off,
        })
        .await
        .map_err(|error| RenderError::Device(error.to_string()))?;
    let mut report = String::new();
    for samples in [1, 4] {
        report.push_str(&verify(&device, &queue, samples)?);
        report.push('\n');
    }
    Ok(report)
}

fn f16_to_f32(bits: u16) -> f32 {
    let sign = if bits & 0x8000 != 0 { -1.0 } else { 1.0 };
    let exponent = i32::from((bits >> 10) & 0x1f);
    let mantissa = f32::from(bits & 0x3ff);
    sign * match exponent {
        0 => mantissa * 2f32.powi(-24),
        31 => f32::INFINITY,
        _ => (1.0 + mantissa / 1024.0) * 2f32.powi(exponent - 15),
    }
}

struct Frame {
    /// BGRA display pixels after the composite and bloom.
    display: Vec<u8>,
    /// Linear RGBA of the HDR accumulation before tone mapping.
    hdr: Vec<[f32; 4]>,
}

impl Frame {
    fn at(&self, x: u32, y: u32) -> [u8; 3] {
        let offset = ((y * SIZE + x) * 4) as usize;
        [
            self.display[offset + 2],
            self.display[offset + 1],
            self.display[offset],
        ]
    }

    fn center(&self) -> [u8; 3] {
        self.at(SIZE / 2, SIZE / 2)
    }

    fn hdr_center(&self) -> [f32; 4] {
        self.hdr[(SIZE / 2 * SIZE + SIZE / 2) as usize]
    }

    /// Pixels the effect covers, from the accumulation's alpha (bloom-free).
    fn covered(&self) -> usize {
        self.hdr.iter().filter(|texel| texel[3] > 0.05).count()
    }

    fn visible_over(&self, background: [u8; 3]) -> usize {
        self.display
            .chunks_exact(4)
            .filter(|p| {
                [p[2], p[1], p[0]]
                    .iter()
                    .zip(background)
                    .any(|(a, b)| a.abs_diff(b) > 8)
            })
            .count()
    }
}

#[allow(clippy::too_many_lines)]
fn verify(device: &wgpu::Device, queue: &wgpu::Queue, samples: u32) -> Result<String, RenderError> {
    let format = wgpu::TextureFormat::Bgra8UnormSrgb;
    let camera_layout = create_camera_bind_group_layout(device);
    let effect_layout = create_effect_texture_bind_group_layout(device);
    let depth_layout = effect_depth::layout(device, samples);
    let mut camera = CameraUniform::new(true);
    camera.view_projection = (Mat4::orthographic_rh(-1., 1., -1., 1., 0.1, 10.)
        * Mat4::look_at_rh(Vec3::Z * 2., Vec3::ZERO, Vec3::Y))
    .to_cols_array_2d();
    camera.view_direction = [0.0, 0.0, -1.0, 0.0];
    let camera_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("effect HDR proof camera"),
        contents: bytemuck::bytes_of(&camera),
        usage: wgpu::BufferUsages::UNIFORM,
    });
    let camera_binding = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("effect HDR proof camera"),
        layout: &camera_layout,
        entries: &[wgpu::BindGroupEntry {
            binding: 0,
            resource: camera_buffer.as_entire_binding(),
        }],
    });
    let alpha_pipeline = create_effect_particle_pipeline_hdr(
        device,
        &camera_layout,
        &effect_layout,
        &depth_layout,
        samples,
        false,
    );
    let additive_pipeline = create_effect_particle_pipeline_hdr(
        device,
        &camera_layout,
        &effect_layout,
        &depth_layout,
        samples,
        true,
    );
    let hdr = effect_hdr::EffectHdr::new(device, format, samples);
    let quad = [
        ([-1., -1.], [0., 1.]),
        ([1., -1.], [1., 1.]),
        ([1., 1.], [1., 0.]),
        ([-1., -1.], [0., 1.]),
        ([1., 1.], [1., 0.]),
        ([-1., 1.], [0., 0.]),
    ]
    .map(|(corner, uv)| EffectQuadVertex { corner, uv });
    let quad_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("effect HDR proof quad"),
        contents: bytemuck::cast_slice(&quad),
        usage: wgpu::BufferUsages::VERTEX,
    });
    let sampler = create_effect_sampler(device);
    let repeat_sampler = create_effect_repeat_sampler(device);
    let upload = |value: u8| -> Result<(Arc<wgpu::Texture>, wgpu::TextureFormat), RenderError> {
        let mut dds = cdmw_texture::synthetic::rgba8_checker_dds();
        dds[148..164].fill(value);
        let uploaded = upload_dds_texture(device, queue, &dds, TextureRole::BaseColor)?;
        Ok((uploaded.texture, uploaded.view_format))
    };
    let upload_quadrants =
        |tl: [u8; 4], tr: [u8; 4], bl: [u8; 4], br: [u8; 4]| -> Result<(Arc<wgpu::Texture>, wgpu::TextureFormat), RenderError> {
            let mut dds = cdmw_texture::synthetic::rgba8_checker_dds();
            dds[148..152].copy_from_slice(&tl);
            dds[152..156].copy_from_slice(&tr);
            dds[156..160].copy_from_slice(&bl);
            dds[160..164].copy_from_slice(&br);
            let uploaded = upload_dds_texture(device, queue, &dds, TextureRole::BaseColor)?;
            Ok((uploaded.texture, uploaded.view_format))
        };
    let (white, white_format) = upload(255)?;
    let (half_gray, half_gray_format) = upload(128)?;
    let (black, black_format) = upload(0)?;
    // RG = (0, 127) -> warp.x < 0 (pulls sample from left), full alpha = 255.
    let (rg_warp, rg_format) = upload_quadrants(
        [0, 127, 0, 255],
        [0, 127, 0, 255],
        [0, 127, 0, 255],
        [0, 127, 0, 255],
    )?;
    // Left half red, right half blue in R8G8B8A8 byte order.
    let (split_rb, split_format) = upload_quadrants(
        [255, 0, 0, 255],
        [0, 0, 255, 255],
        [255, 0, 0, 255],
        [0, 0, 255, 255],
    )?;
    let (fourpack_g, fp_format) = upload_quadrants(
        [0, 255, 0, 0],
        [0, 255, 0, 0],
        [0, 255, 0, 0],
        [0, 255, 0, 0],
    )?;
    let (mask_g, mask_format) = upload_quadrants([0, 128, 0, 0], [0; 4], [0; 4], [0; 4])?;
    let lut_tex = Arc::new(device.create_texture(&wgpu::TextureDescriptor {
        label: Some("proof temp LUT"),
        size: wgpu::Extent3d {
            width: 128,
            height: 1,
            depth_or_array_layers: 1,
        },
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Rgba16Float,
        usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
        view_formats: &[],
    }));
    let mut lut_half = [0u16; 128 * 4];
    for i in 0..128 {
        let t = i as f32 / 127.0;
        lut_half[i * 4] = f32_to_f16_bits(t);
        lut_half[i * 4 + 1] = f32_to_f16_bits(0.5 * t);
        lut_half[i * 4 + 2] = 0;
        lut_half[i * 4 + 3] = f32_to_f16_bits(2.0 * t);
    }
    queue.write_texture(
        wgpu::TexelCopyTextureInfo {
            texture: &lut_tex,
            mip_level: 0,
            origin: wgpu::Origin3d::ZERO,
            aspect: wgpu::TextureAspect::All,
        },
        bytemuck::cast_slice(&lut_half),
        wgpu::TexelCopyBufferLayout {
            offset: 0,
            bytes_per_row: Some(128 * 8),
            rows_per_image: Some(1),
        },
        wgpu::Extent3d {
            width: 128,
            height: 1,
            depth_or_array_layers: 1,
        },
    );
    let textures = [
        effect_texture_binding(
            device,
            &effect_layout,
            &sampler,
            &repeat_sampler,
            Arc::clone(&white),
            white_format,
            "white".to_owned(),
        ),
        // A white sprite whose decoded secondary layer is all zero.
        effect_texture_pair_binding(
            device,
            &effect_layout,
            &sampler,
            &repeat_sampler,
            Arc::clone(&white),
            white_format,
            "white+black".to_owned(),
            Some((Arc::clone(&black), black_format)),
        ),
        // A white sprite whose decoded secondary layer is all one.
        effect_texture_pair_binding(
            device,
            &effect_layout,
            &sampler,
            &repeat_sampler,
            Arc::clone(&white),
            white_format,
            "white+white".to_owned(),
            Some((Arc::clone(&white), white_format)),
        ),
        // Split left-red / right-blue sprite with 2D RG warp secondary layer.
        effect_texture_pair_binding(
            device,
            &effect_layout,
            &sampler,
            &repeat_sampler,
            Arc::clone(&split_rb),
            split_format,
            "split+rg".to_owned(),
            Some((Arc::clone(&rg_warp), rg_format)),
        ),
        // White sprite gated by an all-black _textureMask (binding 3).
        effect_texture_set_binding(
            device,
            &effect_layout,
            &sampler,
            &repeat_sampler,
            Arc::clone(&white),
            white_format,
            "white+black_mask".to_owned(),
            None,
            Some((Arc::clone(&black), black_format)),
            None,
            0,
        ),
        // Mid-grey sprite (R=128) for 4pack single-channel mask + emissive_exponent test.
        effect_texture_binding(
            device,
            &effect_layout,
            &sampler,
            &repeat_sampler,
            Arc::clone(&half_gray),
            half_gray_format,
            "half_gray".to_owned(),
        ),
        // Index 6: G-only 4pack sprite + 1D temperature LUT for step 17.
        effect_texture_set_binding_ext(
            device,
            &effect_layout,
            &sampler,
            &repeat_sampler,
            Arc::clone(&fourpack_g),
            fp_format,
            "fourpack+temp_lut".to_owned(),
            None,
            None,
            None,
            0,
            None,
            None,
            Some((lut_tex, wgpu::TextureFormat::Rgba16Float)),
        ),
        // The separate opacity sheet has a half-strength frame only at G, top left.
        effect_texture_set_binding(
            device,
            &effect_layout,
            &sampler,
            &repeat_sampler,
            Arc::clone(&white),
            white_format,
            "white+packed_mask".to_owned(),
            None,
            Some((mask_g, mask_format)),
            None,
            0,
        ),
    ];
    let srgb_flag = if textures[0].srgb { 0.0 } else { 1.0 };
    let base = GpuEffectBillboardInstance {
        center: [0., 0., 0.],
        axis_right: [0.5, 0., 0.],
        axis_up: [0., 0.5, 0.],
        colour: [1., 0., 0., 1.],
        uv_rect: [0., 0., 1., 1.],
        sprite_options: [-1., 0., 0., srgb_flag],
        third_uv: [0.; 2],
        material: [0.; 4],
        material_extra: [0.; 4],
        material_mask: [0., 0., 1., 1.],
        material_shading: [1., 0., 0., 0.],
        material_uv: [1., 1., 0., 0.],
        ..Default::default()
    };
    let plane_depth = |z: f32| {
        let clip =
            Mat4::from_cols_array_2d(&camera.view_projection) * Vec3::new(0., 0., z).extend(1.);
        clip.z / clip.w
    };
    // (instances, blend, texture) per batch, drawn in order over `background`.
    let render = |batches: &[(&[GpuEffectBillboardInstance], EffectBlendMode, usize)],
                  background: [f64; 3],
                  opaque_depth: f32|
     -> Result<Frame, RenderError> {
        let mut gpu_batches = Vec::new();
        for (instances, blend, texture_index) in batches {
            let buffer = Arc::new(
                device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("effect HDR proof instances"),
                    contents: bytemuck::cast_slice(instances),
                    usage: wgpu::BufferUsages::VERTEX,
                }),
            );
            gpu_batches.push(GpuEffectBatch {
                depths: vec![0.; instances.len()],
                texture_index: *texture_index,
                blend: *blend,
                instances: buffer,
                first_instance: 0,
                instance_count: instances.len() as u32,
            });
        }
        let target = create_headless_color_target(device, format, SIZE, SIZE);
        let view = target.create_view(&wgpu::TextureViewDescriptor::default());
        let depth = create_depth_target_with_sample_count(device, SIZE, SIZE, samples);
        let multisample = create_multisample_target(device, format, SIZE, SIZE, samples);
        let depth_binding = effect_depth::binding(
            device,
            &depth_layout,
            &depth.view,
            &camera,
            [0., 0., SIZE as f32, SIZE as f32],
        );
        let mut encoder = device.create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        {
            let colour = multisample.as_ref().map_or(&view, |target| &target.view);
            let pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("effect HDR proof scene"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: colour,
                    resolve_target: multisample.as_ref().map(|_| &view),
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color {
                            r: background[0],
                            g: background[1],
                            b: background[2],
                            a: 1.0,
                        }),
                        store: wgpu::StoreOp::Store,
                    },
                    depth_slice: None,
                })],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: &depth.view,
                    depth_ops: Some(wgpu::Operations {
                        load: wgpu::LoadOp::Clear(opaque_depth),
                        store: wgpu::StoreOp::Store,
                    }),
                    stencil_ops: None,
                }),
                timestamp_writes: None,
                occlusion_query_set: None,
                multiview_mask: None,
            });
            drop(pass);
        }
        hdr.record(
            device,
            &mut encoder,
            &view,
            &depth.view,
            [SIZE, SIZE],
            [0., 0., SIZE as f32, SIZE as f32],
            |pass| {
                draw_effect_particles(
                    pass,
                    &quad_buffer,
                    &gpu_batches,
                    &textures,
                    &camera_binding,
                    &depth_binding,
                    &alpha_pipeline,
                    &additive_pipeline,
                    false,
                );
            },
        );
        let display_readback = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("effect HDR proof display readback"),
            size: u64::from(padded_headless_bytes_per_row(SIZE) * SIZE),
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });
        // Rgba16Float rows are 8 bytes a texel: read them as twice-wide RGBA8.
        let hdr_readback = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("effect HDR proof accumulation readback"),
            size: u64::from(padded_headless_bytes_per_row(SIZE * 2) * SIZE),
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });
        let extent = wgpu::Extent3d {
            width: SIZE,
            height: SIZE,
            depth_or_array_layers: 1,
        };
        encoder.copy_texture_to_buffer(
            wgpu::TexelCopyTextureInfo {
                texture: &target,
                mip_level: 0,
                origin: wgpu::Origin3d::ZERO,
                aspect: wgpu::TextureAspect::All,
            },
            wgpu::TexelCopyBufferInfo {
                buffer: &display_readback,
                layout: wgpu::TexelCopyBufferLayout {
                    offset: 0,
                    bytes_per_row: Some(padded_headless_bytes_per_row(SIZE)),
                    rows_per_image: Some(SIZE),
                },
            },
            extent,
        );
        {
            let accumulation = hdr
                .accumulation_texture()
                .ok_or_else(|| RenderError::Device("effect HDR target missing".to_owned()))?;
            encoder.copy_texture_to_buffer(
                wgpu::TexelCopyTextureInfo {
                    texture: &accumulation,
                    mip_level: 0,
                    origin: wgpu::Origin3d::ZERO,
                    aspect: wgpu::TextureAspect::All,
                },
                wgpu::TexelCopyBufferInfo {
                    buffer: &hdr_readback,
                    layout: wgpu::TexelCopyBufferLayout {
                        offset: 0,
                        bytes_per_row: Some(padded_headless_bytes_per_row(SIZE * 2)),
                        rows_per_image: Some(SIZE),
                    },
                },
                extent,
            );
        }
        queue.submit([encoder.finish()]);
        let display = read_headless_pixels(device, &display_readback, SIZE, SIZE)?;
        let raw = read_headless_pixels(device, &hdr_readback, SIZE * 2, SIZE)?;
        let hdr_pixels = raw
            .chunks_exact(8)
            .map(|texel| {
                std::array::from_fn(|channel| {
                    f16_to_f32(u16::from_le_bytes([
                        texel[channel * 2],
                        texel[channel * 2 + 1],
                    ]))
                })
            })
            .collect();
        Ok(Frame {
            display,
            hdr: hdr_pixels,
        })
    };
    let require = |ok: bool, message: String| -> Result<(), RenderError> {
        if ok {
            Ok(())
        } else {
            Err(RenderError::Device(format!(
                "effect HDR proof failed ({samples}x): {message}"
            )))
        }
    };
    let black = [0.0; 3];
    let grey = [0.2; 3];
    let alpha = EffectBlendMode::Alpha;
    let additive = EffectBlendMode::Additive;

    // 1. An opaque alpha particle replaces the scene with one tone map.
    let red = render(&[(&[base], alpha, 0)], grey, 1.)?;
    // The sRGB target encodes the tone-mapped linear value on write.
    let expected_red = (linear_to_srgb(aces(1.0)) * 255.0).round() as i32;
    require(
        (i32::from(red.center()[0]) - expected_red).abs() <= 4
            && red.center()[1] < 4
            && red.center()[2] < 4,
        format!(
            "opaque alpha particle did not cover the scene once tone mapped: {:?}, expected red {expected_red}",
            red.center()
        ),
    )?;
    // 2. Scene depth in front hides the particle entirely.
    let occluded = render(&[(&[base], alpha, 0)], grey, plane_depth(0.05))?;
    let background = render(&[], grey, 1.)?;
    require(
        occluded.visible_over(background.center()) == 0,
        "particles behind scene depth were visible".to_owned(),
    )?;
    // 3. HDR energy survives accumulation unclamped.
    let hot = GpuEffectBillboardInstance {
        colour: [3., 3., 3., 1.],
        ..base
    };
    let energy = render(&[(&[hot], additive, 0)], black, 1.)?;
    require(
        energy.hdr_center()[0] > 2.8 && energy.hdr_center()[3].abs() < 0.01,
        format!(
            "additive HDR light was clamped or added coverage: {:?}",
            energy.hdr_center()
        ),
    )?;
    // 4. Overlapping additive cores add before the tone map: brighter, unclipped.
    let warm = GpuEffectBillboardInstance {
        colour: [0.6, 0., 0., 1.],
        ..base
    };
    let one = render(&[(&[warm], additive, 0)], black, 1.)?;
    let two = render(&[(&[warm, warm], additive, 0)], black, 1.)?;
    require(
        two.center()[0] >= one.center()[0].saturating_add(10) && two.center()[0] < 250,
        format!(
            "overlap was not tone mapped after blending: one={:?} two={:?}",
            one.center(),
            two.center()
        ),
    )?;
    require(
        (two.hdr_center()[0] - 1.2).abs() < 0.05,
        format!(
            "overlap energy is not the sum of both particles: {:?}",
            two.hdr_center()
        ),
    )?;
    // 5. Multi-mip bloom: bright light haloes beyond the quad, dim light does not.
    let small = |colour: [f32; 4]| GpuEffectBillboardInstance {
        axis_right: [0.08, 0., 0.],
        axis_up: [0., 0.08, 0.],
        colour,
        ..base
    };
    let bright = render(&[(&[small([8., 8., 8., 1.])], additive, 0)], black, 1.)?;
    let dim = render(&[(&[small([0.5, 0.5, 0.5, 1.])], additive, 0)], black, 1.)?;
    let halo_bright = bright.at(SIZE / 2 + 9, SIZE / 2);
    let halo_dim = dim.at(SIZE / 2 + 9, SIZE / 2);
    require(
        halo_bright[0] > 10 && halo_dim.iter().all(|c| *c <= 1),
        format!("bloom halo mismatch: bright={halo_bright:?} dim={halo_dim:?}"),
    )?;
    // 6. Dissolve: threshold 1 hides, 0 shows, 0.5 erodes part of the sprite.
    let white_particle = GpuEffectBillboardInstance {
        colour: [1., 1., 1., 1.],
        ..base
    };
    let full = render(&[(&[white_particle], alpha, 0)], black, 1.)?.covered();
    let erode = |threshold: f32, offset: [f32; 2], texture: usize| {
        render(
            &[(
                &[GpuEffectBillboardInstance {
                    material: [offset[0], offset[1], threshold, 0.],
                    material_extra: [0., 0.05, 4., if texture > 0 { 1. } else { 0. }],
                    ..white_particle
                }],
                alpha,
                texture,
            )],
            black,
            1.,
        )
    };
    let hidden = erode(1.0, [0.; 2], 0)?.covered();
    let half = erode(0.5, [0.; 2], 0)?;
    let half_count = half.covered();
    require(
        hidden == 0 && half_count > full / 10 && half_count < full * 9 / 10,
        format!("dissolve mismatch: full={full} hidden={hidden} half={half_count}"),
    )?;
    // 7. Secondary UV scroll moves the eroded pattern.
    let scrolled = erode(0.5, [0.37, 0.21], 0)?;
    let moved = half
        .hdr
        .iter()
        .zip(&scrolled.hdr)
        .filter(|(a, b)| (a[3] - b[3]).abs() > 0.3)
        .count();
    require(
        moved > full / 20,
        format!("secondary scroll offset did not move the pattern: {moved} pixels changed"),
    )?;
    // 8. A decoded secondary texture drives the same threshold.
    let zero_layer = erode(0.5, [0.; 2], 1)?.covered();
    let one_layer = erode(0.5, [0.; 2], 2)?.covered();
    require(
        zero_layer == 0 && one_layer + full / 50 >= full,
        format!("secondary texture was not sampled: zero={zero_layer} one={one_layer} full={full}"),
    )?;
    // 9. Signed Fresnel (DXIL RenderGPUParticles_PS):
    //    positive `_fresnelAlpha` (`+2.0`) keeps camera-facing geometry and fades oblique triangles;
    //    negative `_fresnelAlpha` (`-2.0`) hides camera-facing geometry (`1 - |N.V| ≈ 0`) and keeps rims.
    let facing_triangle = GpuEffectBillboardInstance {
        center: [-0.5, -0.5, 0.],
        axis_right: [1., 0., 0.],
        axis_up: [0., 1., 0.],
        colour: [1., 1., 1., 1.],
        sprite_options: [-2., 0., 1., srgb_flag],
        uv_rect: [0., 0., 1., 0.],
        third_uv: [0., 1.],
        ..base
    };
    // Nearly edge-on triangle (|N.V| ≈ 0.05) covering center pixels.
    let oblique_triangle = GpuEffectBillboardInstance {
        center: [-0.5, -0.5, 0.2],
        axis_right: [1., 0., 0.],
        axis_up: [0., 0.05, -0.998],
        ..facing_triangle
    };
    let facing = render(&[(&[facing_triangle], alpha, 0)], black, 1.)?.covered();
    let kept_positive = render(
        &[(
            &[GpuEffectBillboardInstance {
                material: [0., 0., 0., 2.],
                ..facing_triangle
            }],
            alpha,
            0,
        )],
        black,
        1.,
    )?
    .covered();
    let masked_negative = render(
        &[(
            &[GpuEffectBillboardInstance {
                material: [0., 0., 0., -2.],
                ..facing_triangle
            }],
            alpha,
            0,
        )],
        black,
        1.,
    )?
    .covered();
    let rim_negative = render(
        &[(
            &[GpuEffectBillboardInstance {
                material: [0., 0., 0., -2.],
                ..oblique_triangle
            }],
            alpha,
            0,
        )],
        black,
        1.,
    )?
    .covered();
    require(
        facing > 100 && kept_positive == facing && masked_negative == 0 && rim_negative > 0,
        format!(
            "Signed Fresnel mismatch: facing={facing} pos={kept_positive} neg_facing={masked_negative} neg_rim={rim_negative}"
        ),
    )?;
    // 10. Alpha 0.5 matches the LDR path (tonemap(rgb) * alpha), while Additive
    //     at alpha < 0.95 preserves raw HDR energy > BLOOM_THRESHOLD without aces_inverse clipping.
    let mut parity = Vec::new();
    for (level, blend, background) in [
        (0.8_f32, alpha, black),
        (3.0, alpha, black),
        (3.0, alpha, grey),
    ] {
        let half = GpuEffectBillboardInstance {
            colour: [level, level, level, 0.5],
            ..base
        };
        let frame = render(&[(&[half], blend, 0)], background, 1.)?;
        let scene = background[0] as f32 * 0.5;
        let expected = (linear_to_srgb(aces(level) * 0.5 + scene) * 255.0).round() as i32;
        let got = i32::from(frame.center()[0]);
        parity.push(got);
        require(
            (got - expected).abs() <= 3,
            format!(
                "alpha 0.5 particle of {level} ({blend:?}) was {got}, expected {expected}"
            ),
        )?;
    }
    let add_half_hot = render(
        &[(
            &[GpuEffectBillboardInstance {
                colour: [3.0, 3.0, 3.0, 0.5],
                ..small([3.0, 3.0, 3.0, 0.5])
            }],
            additive,
            0,
        )],
        black,
        1.,
    )?;
    require(
        add_half_hot.hdr_center()[0] >= 1.45 && add_half_hot.at(SIZE / 2 + 9, SIZE / 2)[0] > 0,
        format!(
            "additive alpha=0.5 HDR energy was clipped: hdr={:?} halo={:?}",
            add_half_hot.hdr_center(),
            add_half_hot.at(SIZE / 2 + 9, SIZE / 2)
        ),
    )?;
    // 11. The shipped alpha test erodes the sprite's own texture coverage
    // (`sprite.a`) without double-eroding against `colour.a` (half_gray alpha ~0.502).
    let test_alpha = |threshold: f32, coverage_mode: bool| {
        let edge = if coverage_mode { -0.02 } else { 0.02 };
        render(
            &[(
                &[GpuEffectBillboardInstance {
                    colour: [1., 1., 1., 0.6],
                    material: [0., 0., threshold, 4.],
                    material_extra: [0., edge, 0., 0.],
                    ..base
                }],
                alpha,
                5,
            )],
            black,
            1.,
        )
        .map(|frame| frame.covered())
    };
    let kept = test_alpha(0.4, true)?;
    let cut = test_alpha(0.6, true)?;
    require(
        kept + full / 50 >= full && cut == 0,
        format!("alpha test did not erode coverage: kept={kept} cut={cut} full={full}"),
    )?;
    // 12. 2D RG distortion shifts UV horizontally across the split red/blue sprite.
    let unwarped = render(
        &[(
            &[GpuEffectBillboardInstance {
                colour: [1., 1., 1., 1.],
                axis_right: [0.8, 0., 0.],
                axis_up: [0., 0.8, 0.],
                material_extra: [0., 0., 1., 1.],
                ..base
            }],
            alpha,
            3,
        )],
        black,
        1.,
    )?;
    let warped = render(
        &[(
            &[GpuEffectBillboardInstance {
                colour: [1., 1., 1., 1.],
                axis_right: [0.8, 0., 0.],
                axis_up: [0., 0.8, 0.],
                material_extra: [0.4, 0., 1., 1.],
                ..base
            }],
            alpha,
            3,
        )],
        black,
        1.,
    )?;
    // At x = SIZE/2 - 2 (left of center, mostly red): negative r warp shifts UVs right into blue.
    let uw_sample = unwarped.at(SIZE / 2 - 2, SIZE / 2);
    let w_sample = warped.at(SIZE / 2 - 2, SIZE / 2);
    require(
        uw_sample[0] > 100 && w_sample[2] > 100 && w_sample[0] < 50,
        format!("2D RG distortion did not shift split sprite: unwarped={uw_sample:?} warped={w_sample:?}"),
    )?;
    // 13. Dedicated `_textureMask` gates coverage independently of secondary dissolve.
    let masked_out = render(
        &[(
            &[GpuEffectBillboardInstance {
                colour: [1., 1., 1., 1.],
                material_extra: [0., 0., 1., 2.],
                ..base
            }],
            alpha,
            4,
        )],
        black,
        1.,
    )?
    .covered();
    require(
        masked_out == 0,
        format!("dedicated _textureMask did not gate sprite: covered={masked_out}"),
    )?;
    // 14. Screen-space scene refraction (`prepare_refraction_scene` + `resolve_refraction`)
    //     warps an already-rendered opaque backdrop through a Distortion batch.
    {
        let ldr_bg_pipeline = create_effect_particle_pipeline(
            device,
            format,
            &camera_layout,
            &effect_layout,
            &depth_layout,
            samples,
            wgpu::BlendState::ALPHA_BLENDING,
            "refract proof bg",
        );
        let distortion_pipeline = create_effect_particle_distortion_pipeline(
            device,
            &camera_layout,
            &effect_layout,
            &depth_layout,
            samples,
        );
        let bg_instance = GpuEffectBillboardInstance {
            colour: [1., 1., 1., 1.],
            axis_right: [1., 0., 0.],
            axis_up: [0., 1., 0.],
            sprite_options: [-1., 0., 0., srgb_flag],
            ..base
        };
        let dist_instance = GpuEffectBillboardInstance {
            axis_right: [0.8, 0., 0.],
            axis_up: [0., 0.8, 0.],
            colour: [1., 1., 1., 1.],
            sprite_options: [-2., 0., 0., srgb_flag],
            material_extra: [8.0, 0., 1., 1.],
            ..base
        };
        let bg_buf = Arc::new(device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("refract bg inst"),
            contents: bytemuck::bytes_of(&bg_instance),
            usage: wgpu::BufferUsages::VERTEX,
        }));
        let dist_buf = Arc::new(device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("refract dist inst"),
            contents: bytemuck::bytes_of(&dist_instance),
            usage: wgpu::BufferUsages::VERTEX,
        }));
        let bg_batch = [GpuEffectBatch {
            depths: vec![0.],
            texture_index: 3,
            blend: EffectBlendMode::Alpha,
            instances: bg_buf,
            first_instance: 0,
            instance_count: 1,
        }];
        let dist_batch = [GpuEffectBatch {
            depths: vec![0.],
            texture_index: 3,
            blend: EffectBlendMode::Distortion,
            instances: dist_buf,
            first_instance: 0,
            instance_count: 1,
        }];
        let target = create_headless_color_target(device, format, SIZE, SIZE);
        let view = target.create_view(&wgpu::TextureViewDescriptor::default());
        let depth = create_depth_target_with_sample_count(device, SIZE, SIZE, samples);
        let multisample = create_multisample_target(device, format, SIZE, SIZE, samples);
        let depth_binding = effect_depth::binding(
            device,
            &depth_layout,
            &depth.view,
            &camera,
            [0., 0., SIZE as f32, SIZE as f32],
        );
        let readback = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("refract readback"),
            size: u64::from(padded_headless_bytes_per_row(SIZE) * SIZE),
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });
        let mut encoder = device.create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        hdr.prepare_refraction_scene(device, [SIZE, SIZE], |scene_view, scene_ms| {
            let colour = scene_ms.unwrap_or(scene_view);
            let resolve = scene_ms.map(|_| scene_view);
            {
                let clear_pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                    label: Some("refract clear"),
                    color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                        view: colour,
                        resolve_target: None,
                        ops: wgpu::Operations {
                            load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                            store: wgpu::StoreOp::Store,
                        },
                        depth_slice: None,
                    })],
                    depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                        view: &depth.view,
                        depth_ops: Some(wgpu::Operations {
                            load: wgpu::LoadOp::Clear(1.0),
                            store: wgpu::StoreOp::Store,
                        }),
                        stencil_ops: None,
                    }),
                    timestamp_writes: None,
                    occlusion_query_set: None,
                    multiview_mask: None,
                });
                drop(clear_pass);
            }
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("refract backdrop"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: colour,
                    resolve_target: resolve,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Load,
                        store: wgpu::StoreOp::Store,
                    },
                    depth_slice: None,
                })],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: &depth.view,
                    depth_ops: None,
                    stencil_ops: None,
                }),
                timestamp_writes: None,
                occlusion_query_set: None,
                multiview_mask: None,
            });
            draw_effect_particles(
                &mut pass,
                &quad_buffer,
                &bg_batch,
                &textures,
                &camera_binding,
                &depth_binding,
                &ldr_bg_pipeline,
                &ldr_bg_pipeline,
                false,
            );
        });
        let (colour, resolve) = multisample
            .as_ref()
            .map_or((&view, None), |ms| (&ms.view, Some(&view)));
        hdr.resolve_refraction(
            device,
            &mut encoder,
            colour,
            resolve,
            &depth.view,
            [SIZE, SIZE],
            [0., 0., SIZE as f32, SIZE as f32],
            |pass| {
                draw_effect_particles(
                    pass,
                    &quad_buffer,
                    &dist_batch,
                    &textures,
                    &camera_binding,
                    &depth_binding,
                    &distortion_pipeline,
                    &distortion_pipeline,
                    true,
                );
            },
        );
        encoder.copy_texture_to_buffer(
            wgpu::TexelCopyTextureInfo {
                texture: &target,
                mip_level: 0,
                origin: wgpu::Origin3d::ZERO,
                aspect: wgpu::TextureAspect::All,
            },
            wgpu::TexelCopyBufferInfo {
                buffer: &readback,
                layout: wgpu::TexelCopyBufferLayout {
                    offset: 0,
                    bytes_per_row: Some(padded_headless_bytes_per_row(SIZE)),
                    rows_per_image: Some(SIZE),
                },
            },
            wgpu::Extent3d {
                width: SIZE,
                height: SIZE,
                depth_or_array_layers: 1,
            },
        );
        queue.submit([encoder.finish()]);
        let refracted = read_headless_pixels(device, &readback, SIZE, SIZE)?;
        let right_of_center = ((SIZE / 2 * SIZE + SIZE / 2 + 2) * 4) as usize;
        let sample_rgb = [
            refracted[right_of_center + 2],
            refracted[right_of_center + 1],
            refracted[right_of_center],
        ];
        // Unrefracted x = SIZE/2 + 2 (u = 0.539) is mostly blue; negative d.rg warp shifts u <= 0.26 into red.
        require(
            sample_rgb[0] > 200 && sample_rgb[2] < 90,
            format!("screen refraction did not shift backdrop sample: got {sample_rgb:?}"),
        )?;
    }
    // 15. Standard GPU-instanced mesh particle (parameters[10][2] = 1.0) renders textured.
    {
        let mut meshes = effect_mesh::MeshParticles::new(
            device,
            format,
            &camera_layout,
            &effect_layout,
            &depth_layout,
            samples,
        );
        let mut lightning = EffectLightningMaterial {
            parameters: [[0.0; 4]; 11],
            curves: [[0.0; 128]; 13],
        };
        lightning.parameters[10][2] = 1.0;
        let asset = EffectMeshAsset {
            vertices: vec![
                EffectMeshVertex {
                    position: [-0.5, -0.5, 0.0],
                    normal: [0.0, 0.0, 1.0],
                    uv: [0.0, 1.0],
                    controls: [1.0, 1.0, 1.0, 1.0],
                },
                EffectMeshVertex {
                    position: [0.5, -0.5, 0.0],
                    normal: [0.0, 0.0, 1.0],
                    uv: [1.0, 1.0],
                    controls: [1.0, 1.0, 1.0, 1.0],
                },
                EffectMeshVertex {
                    position: [0.0, 0.5, 0.0],
                    normal: [0.0, 0.0, 1.0],
                    uv: [0.5, 0.0],
                    controls: [1.0, 1.0, 1.0, 1.0],
                },
            ],
            indices: vec![0, 1, 2],
            lightning,
        };
        meshes.add(device, &asset)?;
        meshes.set(
            device,
            queue,
            &[EffectMeshInstance {
                mesh_index: 0,
                texture_index: 0,
                blend: EffectBlendMode::Alpha,
                depth: 0.0,
                particle: EffectMeshParticle {
                    transform: Mat4::IDENTITY.to_cols_array_2d(),
                    colour: [0.0, 1.0, 0.0, 1.0],
                    scale_age: [1.0, 1.0, 1.0, 0.5],
                    seed: [1, 0, 0, 0],
                    parent_scale: [1.0; 4],
                    parent_origin: [0.0; 4],
                    material: [0.0; 4],
                    material_extra: [0.0; 4],
                    material_mask: [0.0, 0.0, 1.0, 1.0],
                    material_shading: [1.0, 0.0, 0.0, 0.0],
                    material_uv: [1.0, 1.0, 0.0, 0.0],
                    sprite_options: [-1.0, 0.0, 0.0, srgb_flag],
                    uv_rect: [0.0, 0.0, 1.0, 1.0],
                    sequence_info: [0.0; 4],
                    material_extra2: [0.0, 1.0, 0.0, 0.0],
                },
            }],
            EffectMeshView {
                eye_height: [0.0, 0.0, 2.0, SIZE as f32],
                fov_padding: [0.5, 0.0, 0.0, 0.0],
            },
            textures.len(),
        )?;
        let target = create_headless_color_target(device, format, SIZE, SIZE);
        let view = target.create_view(&wgpu::TextureViewDescriptor::default());
        let depth = create_depth_target_with_sample_count(device, SIZE, SIZE, samples);
        let multisample = create_multisample_target(device, format, SIZE, SIZE, samples);
        let depth_binding = effect_depth::binding(
            device,
            &depth_layout,
            &depth.view,
            &camera,
            [0., 0., SIZE as f32, SIZE as f32],
        );
        let readback = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("standard mesh readback"),
            size: u64::from(padded_headless_bytes_per_row(SIZE) * SIZE),
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });
        let mut encoder = device.create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        {
            let colour = multisample.as_ref().map_or(&view, |m| &m.view);
            let resolve = multisample.as_ref().map(|_| &view);
            {
                let clear_pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                    label: Some("standard mesh clear"),
                    color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                        view: colour,
                        resolve_target: None,
                        ops: wgpu::Operations {
                            load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                            store: wgpu::StoreOp::Store,
                        },
                        depth_slice: None,
                    })],
                    depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                        view: &depth.view,
                        depth_ops: Some(wgpu::Operations {
                            load: wgpu::LoadOp::Clear(1.0),
                            store: wgpu::StoreOp::Store,
                        }),
                        stencil_ops: None,
                    }),
                    timestamp_writes: None,
                    occlusion_query_set: None,
                    multiview_mask: None,
                });
                drop(clear_pass);
            }
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("standard mesh draw"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: colour,
                    resolve_target: resolve,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Load,
                        store: wgpu::StoreOp::Store,
                    },
                    depth_slice: None,
                })],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: &depth.view,
                    depth_ops: None,
                    stencil_ops: None,
                }),
                timestamp_writes: None,
                occlusion_query_set: None,
                multiview_mask: None,
            });
            pass.set_viewport(0., 0., SIZE as f32, SIZE as f32, 0., 1.);
            meshes.draw_with(
                &mut pass,
                0,
                EffectBlendMode::Alpha,
                0,
                1,
                &camera_binding,
                &textures[0].bind_group,
                &depth_binding,
                false,
            );
        }
        encoder.copy_texture_to_buffer(
            wgpu::TexelCopyTextureInfo {
                texture: &target,
                mip_level: 0,
                origin: wgpu::Origin3d::ZERO,
                aspect: wgpu::TextureAspect::All,
            },
            wgpu::TexelCopyBufferInfo {
                buffer: &readback,
                layout: wgpu::TexelCopyBufferLayout {
                    offset: 0,
                    bytes_per_row: Some(padded_headless_bytes_per_row(SIZE)),
                    rows_per_image: Some(SIZE),
                },
            },
            wgpu::Extent3d {
                width: SIZE,
                height: SIZE,
                depth_or_array_layers: 1,
            },
        );
        queue.submit([encoder.finish()]);
        let mesh_px = read_headless_pixels(device, &readback, SIZE, SIZE)?;
        let c = ((SIZE / 2 * SIZE + SIZE / 2) * 4) as usize;
        require(
            mesh_px[c + 1] > 180 && mesh_px[c + 2] < 10,
            format!("standard GPU instanced mesh failed to render green: {:?}", &mesh_px[c..c + 3]),
        )?;
        // Growing the particle storage buffer must invalidate cached mesh bind groups
        // so subsequent draws sample the reallocated buffer rather than the old one.
        let red_instances = vec![
            EffectMeshInstance {
                mesh_index: 0,
                texture_index: 0,
                blend: EffectBlendMode::Alpha,
                depth: 0.0,
                particle: EffectMeshParticle {
                    transform: Mat4::IDENTITY.to_cols_array_2d(),
                    colour: [1.0, 0.0, 0.0, 1.0],
                    scale_age: [1.0, 1.0, 1.0, 0.5],
                    seed: [2, 0, 0, 0],
                    parent_scale: [1.0; 4],
                    parent_origin: [0.0; 4],
                    material: [0.0; 4],
                    material_extra: [0.0; 4],
                    material_mask: [0.0, 0.0, 1.0, 1.0],
                    material_shading: [1.0, 0.0, 0.0, 0.0],
                    material_uv: [1.0, 1.0, 0.0, 0.0],
                    sprite_options: [-1.0, 0.0, 0.0, srgb_flag],
                    uv_rect: [0.0, 0.0, 1.0, 1.0],
                    sequence_info: [0.0; 4],
                    material_extra2: [0.0, 1.0, 0.0, 0.0],
                },
            };
            8
        ];
        meshes.set(
            device,
            queue,
            &red_instances,
            EffectMeshView {
                eye_height: [0.0, 0.0, 2.0, SIZE as f32],
                fov_padding: [0.5, 0.0, 0.0, 0.0],
            },
            textures.len(),
        )?;
        let mut encoder2 = device.create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        {
            let colour = multisample.as_ref().map_or(&view, |m| &m.view);
            let resolve = multisample.as_ref().map(|_| &view);
            {
                let clear_pass = encoder2.begin_render_pass(&wgpu::RenderPassDescriptor {
                    label: Some("standard mesh grow clear"),
                    color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                        view: colour,
                        resolve_target: None,
                        ops: wgpu::Operations {
                            load: wgpu::LoadOp::Clear(wgpu::Color::BLACK),
                            store: wgpu::StoreOp::Store,
                        },
                        depth_slice: None,
                    })],
                    depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                        view: &depth.view,
                        depth_ops: Some(wgpu::Operations {
                            load: wgpu::LoadOp::Clear(1.0),
                            store: wgpu::StoreOp::Store,
                        }),
                        stencil_ops: None,
                    }),
                    timestamp_writes: None,
                    occlusion_query_set: None,
                    multiview_mask: None,
                });
                drop(clear_pass);
            }
            let mut pass = encoder2.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("standard mesh grow draw"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: colour,
                    resolve_target: resolve,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Load,
                        store: wgpu::StoreOp::Store,
                    },
                    depth_slice: None,
                })],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: &depth.view,
                    depth_ops: None,
                    stencil_ops: None,
                }),
                timestamp_writes: None,
                occlusion_query_set: None,
                multiview_mask: None,
            });
            pass.set_viewport(0., 0., SIZE as f32, SIZE as f32, 0., 1.);
            meshes.draw_with(
                &mut pass,
                0,
                EffectBlendMode::Alpha,
                0,
                8,
                &camera_binding,
                &textures[0].bind_group,
                &depth_binding,
                false,
            );
        }
        encoder2.copy_texture_to_buffer(
            wgpu::TexelCopyTextureInfo {
                texture: &target,
                mip_level: 0,
                origin: wgpu::Origin3d::ZERO,
                aspect: wgpu::TextureAspect::All,
            },
            wgpu::TexelCopyBufferInfo {
                buffer: &readback,
                layout: wgpu::TexelCopyBufferLayout {
                    offset: 0,
                    bytes_per_row: Some(padded_headless_bytes_per_row(SIZE)),
                    rows_per_image: Some(SIZE),
                },
            },
            wgpu::Extent3d {
                width: SIZE,
                height: SIZE,
                depth_or_array_layers: 1,
            },
        );
        queue.submit([encoder2.finish()]);
        let grown_px = read_headless_pixels(device, &readback, SIZE, SIZE)?;
        let (r_idx, b_idx) = if matches!(
            format,
            wgpu::TextureFormat::Bgra8Unorm | wgpu::TextureFormat::Bgra8UnormSrgb
        ) {
            (2, 0)
        } else {
            (0, 2)
        };
        require(
            grown_px[c + r_idx] > 180 && grown_px[c + 1] < 10 && grown_px[c + b_idx] < 10,
            format!("mesh particle buffer growth kept stale bind group: {:?}", &grown_px[c..c + 3]),
        )?;
    }
    // 16. DXIL soft_depth_bias exponential curve keeps near-plane sprites bright,
    //     and emissive_exponent does not crush 4pack channel masks.
    {
        let soft_near = render(
            &[(
                &[GpuEffectBillboardInstance {
                    colour: [1., 0., 0., 1.],
                    material_shading: [1., 0., 10.0, 0.],
                    ..base
                }],
                additive,
                0,
            )],
            black,
            plane_depth(-0.25),
        )?;
        require(
            soft_near.center()[0] > 180,
            format!("DXIL soft_depth_bias=10 attenuated sprite too harshly: {:?}", soft_near.center()),
        )?;
        let fourpack_exp = render(
            &[(
                &[GpuEffectBillboardInstance {
                    colour: [1., 0., 0., 1.],
                    sprite_options: [0., 0., 0., srgb_flag],
                    material_shading: [5.0, 0., 0., 0.],
                    ..base
                }],
                additive,
                5,
            )],
            black,
            1.,
        )?;
        require(
            fourpack_exp.hdr_center()[0] > 0.35,
            format!("emissive_exponent=5 crushed 4pack channel mask: {:?}", fourpack_exp.hdr_center()),
        )?;
    }
    // 17. 2x2 quadrant 4pack frame decoding + 1D temperature LUT HDR shading.
    {
        let frame0 = render(
            &[(
                &[GpuEffectBillboardInstance {
                    colour: [5.0, 5.0, 5.0, 1.0],
                    sequence_info: [4.0, 4.0, 0.0, 0.0],
                    material_extra2: [0.0, 1.0, 0.0, (4u32 | 16u32) as f32],
                    ..base
                }],
                additive,
                6,
            )],
            black,
            1.,
        )?;
        let frame2 = render(
            &[(
                &[GpuEffectBillboardInstance {
                    colour: [5.0, 5.0, 5.0, 1.0],
                    sequence_info: [4.0, 4.0, 2.0, 2.0],
                    material_extra2: [0.0, 1.0, 0.0, (4u32 | 16u32) as f32],
                    ..base
                }],
                additive,
                6,
            )],
            black,
            1.,
        )?;
        require(
            frame0.hdr_center()[0] < 0.05
                && frame2.hdr_center()[0] > 8.0
                && frame2.hdr_center()[1] > 3.5
                && frame2.hdr_center()[2] < 0.1,
            format!(
                "4pack quad + temp LUT mismatch: frame0={:?} frame2={:?}",
                frame0.hdr_center(),
                frame2.hdr_center()
            ),
        )?;
    }
    // Cross the R/G quadrant boundary. Sampling the whole mask, using the
    // physical frame number or forgetting sRGB conversion each fails this.
    let packed = EffectParticleMaterial {
        mask_fourpack: true,
        ..Default::default()
    };
    let flags = effect_texture_extra2_flags(&textures[7]) | packed.gpu_frame_flags(true);
    for blend in [0., 0.5, 1.] {
        let instance = GpuEffectBillboardInstance {
            sequence_info: [4., 4., 1., 2.],
            sprite_options: [0., blend, 0., srgb_flag],
            material_extra: packed.gpu_with_flags(false, true, 0).1,
            material_extra2: [0., 1., 0., flags as f32],
            ..base
        };
        let frame = render(&[(&[instance], additive, 7)], black, 1.)?;
        let red = frame.hdr_center()[0];
        require(
            (red - blend * 0.5).abs() < 0.025,
            format!("packed opacity at blend {blend} gave red {red}"),
        )?;
    }
    // Equal RGB/alpha on a filtered additive beam must attenuate only once.
    let beam = EffectParticleMaterial {
        beam: true,
        ..Default::default()
    };
    let instance = GpuEffectBillboardInstance {
        sequence_info: [2., 1., 0., 0.],
        material_extra2: [0., 1., 0., beam.gpu_frame_flags(false) as f32],
        ..base
    };
    let frame = render(&[(&[instance], additive, 5)], black, 1.)?;
    let beam_red = frame.hdr_center()[0];
    let expected = if textures[5].srgb { 0.216 } else { 0.502 };
    require(
        (beam_red - expected).abs() < 0.015,
        format!("filtered beam intensity {beam_red}, expected {expected}"),
    )?;
    Ok(format!(
        "{samples}x: tone-mapped red {:?}, HDR core {:.2}, overlap {:?}/{:?}, bloom {halo_bright:?}, dissolve {half_count}/{full}, scroll moved {moved}, Fresnel {facing}->{masked_negative}/{rim_negative}, alpha 0.5 {parity:?}, alpha test {kept}/{cut}, 2D warp {w_sample:?}",
        red.center(),
        energy.hdr_center()[0],
        one.center(),
        two.center(),
    ))
}

fn linear_to_srgb(x: f32) -> f32 {
    if x <= 0.003_130_8 {
        x * 12.92
    } else {
        1.055 * x.powf(1.0 / 2.4) - 0.055
    }
}

fn aces(x: f32) -> f32 {
    let x = x.max(0.0);
    ((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14)).clamp(0.0, 1.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn half_floats_decode_the_values_the_proof_reads() {
        assert_eq!(f16_to_f32(0x3c00), 1.0);
        assert_eq!(f16_to_f32(0x4200), 3.0);
        assert!((f16_to_f32(0x3ccd) - 1.2).abs() < 0.001);
        assert_eq!(f16_to_f32(0x0000), 0.0);
    }

    #[test]
    fn particle_material_controls_reach_the_gpu_attributes() {
        let material = EffectParticleMaterial {
            secondary_offset: [0.25, -0.5],
            secondary_scale: 3.0,
            distortion: 0.1,
            dissolve: 0.4,
            dissolve_edge: 0.05,
            fresnel_power: -2.5,
            dissolve_by_coverage: false,
            ..EffectParticleMaterial::default()
        };
        assert_eq!(
            material.gpu_with_flags(true, true, 1),
            ([0.25, -0.5, 0.4, -2.5], [0.1, 0.05, 3.0, 7.0])
        );
        let clamped = EffectParticleMaterial {
            dissolve: 4.0,
            fresnel_power: 99.0,
            ..material
        };
        assert_eq!(clamped.gpu(false).0[2..], [1.0, 16.0]);
        assert_eq!(clamped.gpu(false).1[3], 0.0);
        let clamped_neg = EffectParticleMaterial {
            fresnel_power: -99.0,
            ..material
        };
        assert_eq!(clamped_neg.gpu(false).0[3], -16.0);
        let alpha_test = EffectParticleMaterial {
            dissolve_by_coverage: true,
            dissolve_edge: 0.0,
            ..material
        };
        assert_eq!(alpha_test.gpu(false).1[1], -0.001);
        let ext = EffectParticleMaterial {
            mask_offset: [0.1, 0.2],
            mask_scale: [2.0, 3.0],
            emissive_exponent: 2.2,
            fresnel_emissive: 1.5,
            soft_depth_bias: 0.35,
            lit_strength: 0.8,
            uv_tiling_offset: [2.0, 2.0, 0.5, 0.25],
            ..material
        }
        .gpu_extended();
        assert_eq!(ext.0, [0.1, 0.2, 2.0, 3.0]);
        assert_eq!(ext.1, [2.2, 1.5, 0.35, 0.8]);
        assert_eq!(ext.2, [2.0, 2.0, 0.5, 0.25]);
        assert!(
            !EffectParticleMaterial {
                dissolve: f32::NAN,
                ..material
            }
            .is_finite()
        );
    }

    #[test]
    fn point_light_uniform_rejects_non_finite_lights() {
        let off = EffectPointLight::uniform(None);
        assert_eq!(off.1[3], 0.0);
        let bad = EffectPointLight::uniform(Some(EffectPointLight {
            position: [f32::NAN, 0.0, 0.0],
            radius: 1.0,
            colour: [1.0; 3],
            intensity: 1.0,
        }));
        assert_eq!(bad, off);
        let on = EffectPointLight::uniform(Some(EffectPointLight {
            position: [1.0, 2.0, 3.0],
            radius: 0.0,
            colour: [-1.0, 0.5, 2.0],
            intensity: 100.0,
        }));
        assert_eq!(on.0, [1.0, 2.0, 3.0, 0.0001]);
        assert_eq!(on.1, [0.0, 0.5, 2.0, 64.0]);
    }
}
