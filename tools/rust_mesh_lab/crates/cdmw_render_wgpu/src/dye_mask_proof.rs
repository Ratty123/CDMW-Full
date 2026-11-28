//! Synthetic pixel checks for the Dyes studio: the RGB mask channel highlight in
//! the Layer Mask view and the viewport-only test dye swatches, through the
//! production surface pipelines. No files, windows or game data.
use super::*;

const SIZE: u32 = 64;

/// Run the dye mask proofs on a headless device.
pub async fn run_headless_dye_mask_proof() -> Result<String, RenderError> {
    let SharedGpu { device, queue, .. } = material_capture_device().await?;
    let format = wgpu::TextureFormat::Bgra8UnormSrgb;
    let texture_layout = create_texture_bind_group_layout(&device);
    let camera_layout = create_camera_bind_group_layout(&device);
    let default_textures = create_default_material_textures(&device, &queue);
    let sampler = create_material_sampler(&device, 1);
    let default_binding = create_material_bind_group(
        &device,
        &texture_layout,
        &sampler,
        &default_textures,
        &[],
        MaterialTextureIndices::default(),
        MaterialPreviewFactors::default(),
    );
    let mut camera = CameraUniform::new(format.is_srgb());
    let camera_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("dye mask proof camera"),
        contents: bytemuck::bytes_of(&camera),
        usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
    });
    let camera_binding = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("dye mask proof camera"),
        layout: &camera_layout,
        entries: &[wgpu::BindGroupEntry {
            binding: 0,
            resource: camera_buffer.as_entire_binding(),
        }],
    });
    let pipelines = create_pipelines_with_sample_count(
        &device,
        &queue,
        format,
        &texture_layout,
        &camera_layout,
        1,
    );
    let snapshot = DrawSnapshot {
        shader_masks: Vec::new(),
        tangents: Vec::new(),
        mesh_identity: u64::MAX - 47,
        draw_revision: 1,
        topology_generation: 1,
        positions: vec![
            [-0.8, -0.8, 0.5],
            [0.8, -0.8, 0.5],
            [0.8, 0.8, 0.5],
            [-0.8, 0.8, 0.5],
        ],
        normals: vec![[0.0, 0.0, -1.0]; 4],
        uvs: vec![[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
        indices: vec![0, 1, 2, 0, 2, 3],
        triangle_materials: vec![0; 2],
        selected_vertices: Vec::new(),
        fingerprint: "dye-mask-proof".to_owned(),
    };
    let mesh = GpuMeshBuffers::upload(&device, &snapshot)?;
    // A 2x2 mask: one texel each of R, G, B and none. White base colour.
    let mut mask = cdmw_texture::synthetic::rgba8_checker_dds();
    mask[148..164].copy_from_slice(&[255, 0, 0, 255, 0, 255, 0, 255, 0, 0, 255, 255, 0, 0, 0, 255]);
    let mut white = cdmw_texture::synthetic::rgba8_checker_dds();
    white[148..164].fill(255);
    let mut textures = Vec::new();
    for (bytes, role) in [
        (&white, TextureRole::BaseColor),
        (&mask, TextureRole::LayerMask),
    ] {
        let uploaded = upload_dds_texture(&device, &queue, bytes, role)?;
        textures.push(GpuMaterialTexture {
            texture: uploaded.texture,
            view_format: uploaded.view_format,
            role,
            single_channel: uploaded.single_channel,
            signed_normal: uploaded.signed_normal,
            material_indices_by_lod: vec![vec![0]],
        });
    }
    let binding = create_material_bind_group(
        &device,
        &texture_layout,
        &sampler,
        &default_textures,
        &textures,
        MaterialTextureIndices {
            base_color: Some(0),
            layer_mask: Some(1),
            ..Default::default()
        },
        MaterialPreviewFactors {
            layer_mask_channel: Some(0),
            specular: Some(0.0),
            roughness: Some(1.0),
            ..Default::default()
        },
    );
    let bindings = BTreeMap::from([(0, binding)]);
    let mut render =
        |mode: ViewMode, highlight: f32, dye: [[f32; 4]; 3]| -> Result<[[u8; 3]; 4], RenderError> {
            camera.preview_settings[2] = highlight;
            camera.dye_test = dye;
            let (buffer, width, height) = render_headless_readback_at(
                &device,
                &queue,
                format,
                &mesh,
                &default_binding,
                &bindings,
                &camera_binding,
                &pipelines,
                &mut camera,
                &camera_buffer,
                mode,
                SIZE,
                SIZE,
                Mat4::IDENTITY,
                None,
                false,
                None,
            );
            let pixels = read_headless_pixels(&device, &buffer, width, height)?;
            // Quadrant centres, each sampling one mask texel.
            Ok([(16, 16), (48, 16), (16, 48), (48, 48)].map(|(x, y)| {
                let offset = ((y * SIZE + x) * 4) as usize;
                [pixels[offset + 2], pixels[offset + 1], pixels[offset]]
            }))
        };
    let require = |ok: bool, message: String| -> Result<(), RenderError> {
        if ok {
            Ok(())
        } else {
            Err(RenderError::Device(format!(
                "dye mask proof failed: {message}"
            )))
        }
    };
    let dominant = |rgb: [u8; 3]| -> Option<usize> {
        let (index, value) = rgb.iter().enumerate().max_by_key(|(_, v)| **v)?;
        let others = rgb
            .iter()
            .enumerate()
            .filter(|(i, _)| *i != index)
            .all(|(_, v)| value.saturating_sub(*v) > 120);
        others.then_some(index)
    };
    let off = [[0.0; 4]; 3];
    let rgb = render(ViewMode::LayerMask, 1.0, off)?;
    // One quadrant per mask channel, and one with none.
    let mut owner = [usize::MAX; 3];
    for (quadrant, pixel) in rgb.iter().enumerate() {
        if let Some(channel) = dominant(*pixel) {
            owner[channel] = quadrant;
        }
    }
    // Bilinear filtering of the 2x2 mask bleeds a little into the empty texel.
    let dark = rgb.iter().filter(|p| p.iter().all(|v| *v < 60)).count();
    require(
        owner.iter().all(|q| *q < 4) && dark == 1,
        format!("RGB highlight did not separate the mask channels: {rgb:?}"),
    )?;
    for (channel, &lit_quadrant) in owner.iter().enumerate() {
        let isolated = render(ViewMode::LayerMask, 2.0 + channel as f32, off)?;
        for (quadrant, pixel) in isolated.iter().enumerate() {
            let expected_lit = quadrant == lit_quadrant;
            let lit = dominant(*pixel) == Some(channel);
            // Grey apart from bilinear bleed from the neighbouring texel.
            let grey = dominant(*pixel).is_none()
                && pixel
                    .iter()
                    .max()
                    .unwrap()
                    .abs_diff(*pixel.iter().min().unwrap())
                    <= 40;
            require(
                if expected_lit { lit } else { grey },
                format!(
                    "isolating channel {channel} leaked into quadrant {quadrant}: {isolated:?}"
                ),
            )?;
        }
    }
    let legacy = render(ViewMode::LayerMask, 0.0, off)?;
    require(
        legacy[owner[0]].iter().all(|v| *v > 180) && legacy[owner[1]].iter().all(|v| *v < 110),
        format!("the material's own single-channel Layer Mask view changed: {legacy:?}"),
    )?;
    let plain = render(ViewMode::TexturedSolid, 0.0, off)?;
    let blue_on_red = render(
        ViewMode::TexturedSolid,
        0.0,
        [[0.0, 0.0, 1.0, 1.0], [0.0; 4], [0.0; 4]],
    )?;
    for quadrant in 0..4 {
        let pixel = blue_on_red[quadrant];
        if quadrant == owner[0] {
            require(
                pixel[2] > pixel[0].saturating_add(60) && pixel[2] > pixel[1].saturating_add(60),
                format!(
                    "the R-slot test dye did not recolour the red mask region: {blue_on_red:?}"
                ),
            )?;
        } else {
            require(
                pixel
                    .iter()
                    .zip(plain[quadrant])
                    // Bilinear bleed of the 2x2 mask reaches the neighbours slightly.
                    .all(|(a, b)| a.abs_diff(b) <= 12),
                format!(
                    "the R-slot test dye leaked into quadrant {quadrant}: {blue_on_red:?} vs {plain:?}"
                ),
            )?;
        }
    }
    let after = render(ViewMode::TexturedSolid, 0.0, off)?;
    require(
        after == plain,
        format!("turning test dyes off did not restore the surface: {after:?} vs {plain:?}"),
    )?;
    Ok(format!(
        "RGB highlight {rgb:?}; R-slot blue dye {:?} (plain {:?})",
        blue_on_red[owner[0]], plain[owner[0]]
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_dye_uniform_packs_enabled_slots_and_rejects_bad_colours() {
        assert_eq!(
            dye_test_uniform([Some([1.5, 0.5, -1.0]), None, Some([f32::NAN, 0.0, 0.0])]),
            [[1.0, 0.5, 0.0, 1.0], [0.0; 4], [0.0; 4]]
        );
    }
}
