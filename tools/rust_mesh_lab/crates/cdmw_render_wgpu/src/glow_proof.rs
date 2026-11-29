//! Synthetic pixel checks for emission animation through the production shader.
use super::*;

#[allow(clippy::too_many_arguments)]
pub(super) fn verify(
    device: &wgpu::Device,
    queue: &wgpu::Queue,
    format: wgpu::TextureFormat,
    pipelines: &Pipelines,
    camera_binding: &wgpu::BindGroup,
    camera: &mut CameraUniform,
    camera_buffer: &wgpu::Buffer,
    default_binding: &GpuMaterialBinding,
    make_binding: impl Fn(
        &[u8],
        Option<&[u8]>,
        MaterialPreviewFactors,
    ) -> Result<GpuMaterialBinding, RenderError>,
) -> Result<(), RenderError> {
    let saved_camera = *camera;
    let snapshot = DrawSnapshot {
        shader_masks: Vec::new(),
        tangents: Vec::new(),
        mesh_identity: u64::MAX - 31,
        draw_revision: 1,
        topology_generation: 1,
        positions: vec![
            [-0.8, -0.8, 0.5],
            [0.8, -0.8, 0.5],
            [0.8, 0.8, 0.5],
            [-0.8, 0.8, 0.5],
        ],
        normals: vec![[0.0, 0.0, -1.0]; 4],
        uvs: vec![[0.125, 0.125]; 4],
        indices: vec![0, 1, 2, 0, 2, 3],
        triangle_materials: vec![0; 2],
        selected_vertices: Vec::new(),
        fingerprint: "emission-animation-proof".to_owned(),
    };
    let mesh = GpuMeshBuffers::upload(device, &snapshot)?;
    let mut samples = BTreeMap::new();
    let mut halos = BTreeMap::new();
    for (case, time, flow, frequency, floor, reveal, inverse, alpha) in [
        ("static", 0.75, 0.0, 0.0, 0.0, -1.0, 0.0, 255),
        ("pulse peak", 0.25, 0.0, 2.0, 0.0, -1.0, 0.0, 255),
        ("pulse trough", 0.75, 0.0, 2.0, 0.0, -1.0, 0.0, 255),
        ("pulse floor", 0.75, 0.0, 2.0, 0.2, -1.0, 0.0, 255),
        ("static floor", 0.75, 0.0, 0.0, 0.0, -1.0, 0.0, 255),
        ("scroll start", 0.0, 0.5, 0.0, 0.0, -1.0, 0.0, 255),
        ("scroll moved", 1.0, 0.5, 0.0, 0.0, -1.0, 0.0, 255),
        ("RGB off", 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 255),
        ("RGB full", 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 255),
        ("RGB reveal", 0.0, 0.0, 0.0, 0.0, 0.5, 0.0, 255),
        ("RGB inverse", 0.0, 0.0, 0.0, 0.0, 0.5, 1.0, 255),
        ("RGB zero alpha", 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0),
        ("no glow", 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 255),
        ("bright glow", 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 255),
        ("lit surface", 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 255),
        ("dark surface", 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 255),
        ("dark glow", 0.75, 0.0, 0.0, 0.0, -1.0, 0.0, 255),
    ] {
        let mut dds = cdmw_texture::synthetic::rgba8_checker_dds();
        let width = u32::from_le_bytes(dds[16..20].try_into().unwrap()) as usize;
        for (i, pixel) in dds[148..].chunks_exact_mut(4).enumerate() {
            let color = if flow > 0.0 && i % width >= width / 2 {
                [10, 200, 40, alpha]
            } else {
                [200, 40, 10, alpha]
            };
            pixel.copy_from_slice(&color);
        }
        let factors = MaterialPreviewFactors {
            texture_tint: Some([if case.ends_with("surface") { 0.65 } else { 0.0 }; 3]),
            base_tint_strength: Some(0.0),
            emissive_color: Some([1.0; 3]),
            emissive_intensity: Some(match case {
                "no glow" | "lit surface" | "dark surface" => 0.0,
                "bright glow" => 10.0,
                "static floor" => 0.2,
                _ => 1.0,
            }),
            emission_animation: Some([flow, 0.0, frequency, floor]),
            emission_reveal: (reveal >= 0.0).then_some([reveal, 0.1, inverse, 1.0]),
            specular: Some(0.0),
            roughness: Some(1.0),
            ..Default::default()
        };
        camera.material_time = time;
        camera.lighting_preset = if case.starts_with("dark") {
            2
        } else {
            saved_camera.lighting_preset
        };
        camera.scene_model = Mat4::IDENTITY.to_cols_array_2d();
        let bindings = BTreeMap::from([(0, make_binding(&dds, None, factors)?)]);
        let (buffer, width, height) = render_headless_readback_at(
            device,
            queue,
            format,
            &mesh,
            default_binding,
            &bindings,
            camera_binding,
            pipelines,
            camera,
            camera_buffer,
            ViewMode::TexturedSolid,
            64,
            64,
            Mat4::IDENTITY,
            None,
            false,
            None,
        );
        let pixels = read_headless_pixels(device, &buffer, width, height)?;
        let center = ((height / 2 * width + width / 2) * 4) as usize;
        samples.insert(
            case,
            <[u8; 4]>::try_from(&pixels[center..center + 4]).unwrap(),
        );
        // Outside the square: a coloured surface alone cannot light this pixel.
        let outside = ((height / 2 * width + width - 2) * 4) as usize;
        halos.insert(
            case,
            <[u8; 4]>::try_from(&pixels[outside..outside + 4]).unwrap(),
        );
    }
    let luma = |name| {
        samples[name][..3]
            .iter()
            .map(|v| u32::from(*v))
            .sum::<u32>()
    };
    let close = |a, b| {
        samples[a]
            .iter()
            .zip(samples[b])
            .all(|(a, b)| a.abs_diff(b) <= 2)
    };
    if !close("static", "pulse peak")
        || luma("pulse peak") <= luma("pulse trough") + 30
        || luma("pulse floor") <= luma("pulse trough") + 10
        || !close("pulse floor", "static floor")
        || samples["scroll start"][2] <= samples["scroll start"][1]
        || samples["scroll moved"][1] <= samples["scroll moved"][2]
        || luma("RGB full") <= luma("RGB off") + 30
        || !close("RGB full", "RGB reveal")
        || !close("RGB off", "RGB inverse")
        || !close("RGB off", "RGB zero alpha")
    {
        return Err(RenderError::Device(format!(
            "Emission animation/reveal pixel mismatch: {samples:?}"
        )));
    }
    if halos["static"][2] <= halos["no glow"][2] + 5
        || halos["bright glow"][2] <= halos["static"][2] + 10
        || halos["lit surface"] != halos["no glow"]
        || halos["RGB zero alpha"] != halos["no glow"]
        || halos["pulse trough"] != halos["no glow"]
        || luma("dark surface") * 2 >= luma("lit surface")
        // Residual reflected light dims in the other channels; the dominant
        // emissive channel keeps its brightness even with restrained bloom.
        || samples["dark glow"][2].abs_diff(samples["static"][2]) > 2
    {
        return Err(RenderError::Device(format!(
            "Bloom/dark lighting mismatch: centres={samples:?}, halos={halos:?}"
        )));
    }
    // Reproduce New Item's solid white glow over a textured material. Coloured
    // emission on a black surface did not catch 1x and 4x both clipping to white.
    let mut textured = snapshot.clone();
    textured.uvs = vec![[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]];
    let textured_mesh = GpuMeshBuffers::upload(device, &textured)?;
    let mut white = cdmw_texture::synthetic::rgba8_checker_dds();
    white[148..].fill(255);
    let mut base = white.clone();
    for (index, pixel) in base[148..].chunks_exact_mut(4).enumerate() {
        let value = if index % 2 == 0 { 48 } else { 220 };
        pixel.copy_from_slice(&[value, value, value, 255]);
    }
    for lighting in [0, 2] {
        let mut strengths = Vec::new();
        for strength in [0.0, 0.1, 1.0, 4.0] {
            *camera = saved_camera;
            camera.scene_model = Mat4::IDENTITY.to_cols_array_2d();
            camera.lighting_preset = lighting;
            let bindings = BTreeMap::from([(
                0,
                make_binding(
                    &white,
                    Some(&base),
                    MaterialPreviewFactors {
                        emissive_color: Some([1.0; 3]),
                        emissive_intensity: Some(strength),
                        specular: Some(0.0),
                        roughness: Some(1.0),
                        ..Default::default()
                    },
                )?,
            )]);
            let (buffer, width, height) = render_headless_readback_at(
                device,
                queue,
                format,
                &textured_mesh,
                default_binding,
                &bindings,
                camera_binding,
                pipelines,
                camera,
                camera_buffer,
                ViewMode::TexturedSolid,
                64,
                64,
                Mat4::IDENTITY,
                None,
                false,
                None,
            );
            let pixels = read_headless_pixels(device, &buffer, width, height)?;
            let sample = |x| pixels[((height / 2 * width + x) * 4) as usize];
            strengths.push([sample(19), sample(45)]);
        }
        let unit = strengths[2];
        let strong = strengths[3];
        if strengths
            .windows(2)
            .any(|pair| (0..2).any(|i| pair[1][i] <= pair[0][i]))
            || unit.iter().any(|value| *value >= 240)
            || strong.iter().any(|value| *value >= 254)
            || (0..2).any(|i| u16::from(strong[i]) < u16::from(unit[i]) + 12)
            || unit[0].abs_diff(unit[1]) < if lighting == 0 { 6 } else { 5 }
        {
            return Err(RenderError::Device(format!(
                "White glow clips, loses texture detail or ignores strength (lighting {lighting}): {strengths:?}"
            )));
        }
        eprintln!(
            "White glow strength 0/0.1/1/4, textured dark/light samples (lighting {lighting}): {strengths:?}"
        );
    }
    // StudioFixed (lighting_preset == 3): colored glow preserves hue without
    // clipping to flat white at 4.0 and radiates a wide outer halo.
    let mut studio_samples = BTreeMap::new();
    let mut studio_halos = BTreeMap::new();
    for (label, intensity) in [("off", 0.0), ("strong", 4.0)] {
        *camera = saved_camera;
        camera.scene_model = Mat4::IDENTITY.to_cols_array_2d();
        camera.lighting_preset = 3;
        let bindings = BTreeMap::from([(
            0,
            make_binding(
                &white,
                None,
                MaterialPreviewFactors {
                    texture_tint: Some([0.0; 3]),
                    base_tint_strength: Some(0.0),
                    emissive_color: Some([1.0, 0.25, 0.05]),
                    emissive_intensity: Some(intensity),
                    specular: Some(0.0),
                    roughness: Some(1.0),
                    ..Default::default()
                },
            )?,
        )]);
        let (buffer, width, height) = render_headless_readback_at(
            device,
            queue,
            format,
            &mesh,
            default_binding,
            &bindings,
            camera_binding,
            pipelines,
            camera,
            camera_buffer,
            ViewMode::TexturedSolid,
            64,
            64,
            Mat4::IDENTITY,
            None,
            false,
            None,
        );
        let pixels = read_headless_pixels(device, &buffer, width, height)?;
        let center = ((height / 2 * width + width / 2) * 4) as usize;
        let outside = ((height / 2 * width + width - 2) * 4) as usize;
        studio_samples.insert(label, <[u8; 4]>::try_from(&pixels[center..center + 4]).unwrap());
        studio_halos.insert(label, <[u8; 4]>::try_from(&pixels[outside..outside + 4]).unwrap());
    }
    let sc = studio_samples["strong"];
    let sh = studio_halos["strong"];
    let s0h = studio_halos["off"];
    if sc[2] <= sc[1].saturating_add(20)
        || sc[1] <= sc[0].saturating_add(10)
        || sc[0] >= 240
        || sh[2] <= s0h[2].saturating_add(5)
    {
        return Err(RenderError::Device(format!(
            "StudioFixed colored glow clipped to white or lost outer halo: centre={sc:?}, halo={sh:?}, off_halo={s0h:?}"
        )));
    }
    // A hidden emitter must not bleed through an opaque foreground surface.
    // Transparent and cutout foregrounds must retain the visible source behind.
    let mut overlap = snapshot.clone();
    overlap
        .positions
        .extend(snapshot.positions.iter().map(|p| [p[0], p[1], 0.25]));
    overlap.normals.extend(snapshot.normals.iter().copied());
    overlap.uvs.extend(snapshot.uvs.iter().copied());
    overlap
        .indices
        .extend(snapshot.indices.iter().map(|index| index + 4));
    overlap.triangle_materials.extend([1; 2]);
    let overlap_mesh = GpuMeshBuffers::upload(device, &overlap)?;
    let dds = cdmw_texture::synthetic::rgba8_checker_dds();
    *camera = saved_camera;
    camera.scene_model = Mat4::IDENTITY.to_cols_array_2d();
    for (label, opacity, alpha_blend, alpha_cutoff) in [
        ("opaque occluder", 1.0, false, None),
        ("transparent foreground", 0.0, true, None),
        ("cutout foreground", 0.0, false, Some(0.5)),
    ] {
        let bindings = BTreeMap::from([
            (
                0,
                make_binding(
                    &dds,
                    None,
                    MaterialPreviewFactors {
                        emissive_color: Some([1.0, 0.0, 0.0]),
                        emissive_intensity: Some(10.0),
                        ..Default::default()
                    },
                )?,
            ),
            (
                1,
                make_binding(
                    &dds,
                    None,
                    MaterialPreviewFactors {
                        emissive_intensity: Some(0.0),
                        opacity: Some(opacity),
                        alpha_blend: Some(alpha_blend),
                        alpha_cutoff,
                        ..Default::default()
                    },
                )?,
            ),
        ]);
        let (buffer, width, height) = render_headless_readback_at(
            device,
            queue,
            format,
            &overlap_mesh,
            default_binding,
            &bindings,
            camera_binding,
            pipelines,
            camera,
            camera_buffer,
            ViewMode::TexturedSolid,
            64,
            64,
            Mat4::IDENTITY,
            None,
            false,
            None,
        );
        let pixels = read_headless_pixels(device, &buffer, width, height)?;
        let outside = ((height / 2 * width + width - 2) * 4) as usize;
        let halo = <[u8; 4]>::try_from(&pixels[outside..outside + 4]).unwrap();
        let visible = halo[2] > halos["no glow"][2] + 5;
        if visible != (label != "opaque occluder") {
            return Err(RenderError::Device(format!(
                "Bloom visibility mismatch for {label}: {halo:?}"
            )));
        }
    }
    // Visual Effects stage emitter light: a red point light in front of a white,
    // non-emissive card lights it; out of range it changes nothing.
    let mut white_card = cdmw_texture::synthetic::rgba8_checker_dds();
    white_card[148..].fill(255);
    let card = BTreeMap::from([(
        0,
        make_binding(
            &white_card,
            None,
            MaterialPreviewFactors {
                emissive_intensity: Some(0.0),
                specular: Some(0.0),
                roughness: Some(1.0),
                ..Default::default()
            },
        )?,
    )]);
    let mut lit = BTreeMap::new();
    for (case, light) in [
        ("off", None),
        (
            "near",
            Some(EffectPointLight {
                position: [0.0, 0.0, 0.0],
                radius: 4.0,
                colour: [1.0, 0.0, 0.0],
                intensity: 3.0,
            }),
        ),
        (
            "out of range",
            Some(EffectPointLight {
                position: [0.0, 0.0, 0.0],
                radius: 0.05,
                colour: [1.0, 0.0, 0.0],
                intensity: 3.0,
            }),
        ),
    ] {
        *camera = saved_camera;
        camera.scene_model = Mat4::IDENTITY.to_cols_array_2d();
        (camera.effect_light_position, camera.effect_light_colour) =
            EffectPointLight::uniform(light);
        let (buffer, width, height) = render_headless_readback_at(
            device,
            queue,
            format,
            &mesh,
            default_binding,
            &card,
            camera_binding,
            pipelines,
            camera,
            camera_buffer,
            ViewMode::TexturedSolid,
            64,
            64,
            Mat4::IDENTITY,
            None,
            false,
            None,
        );
        let pixels = read_headless_pixels(device, &buffer, width, height)?;
        let center = ((height / 2 * width + width / 2) * 4) as usize;
        lit.insert(
            case,
            <[u8; 4]>::try_from(&pixels[center..center + 4]).unwrap(),
        );
    }
    // BGRA readback: index 2 is red.
    if lit["near"][2] <= lit["off"][2].saturating_add(15)
        || lit["near"][1].abs_diff(lit["off"][1]) > 3
        || lit["out of range"]
            .iter()
            .zip(lit["off"])
            .any(|(a, b)| a.abs_diff(b) > 1)
    {
        return Err(RenderError::Device(format!(
            "Effect emitter light mismatch: {lit:?}"
        )));
    }
    // Multi-emitter light: slot 0 red + slot 1 blue together add blue alongside red.
    *camera = saved_camera;
    camera.scene_model = Mat4::IDENTITY.to_cols_array_2d();
    (camera.effect_light_position, camera.effect_light_colour) =
        EffectPointLight::uniform(Some(EffectPointLight {
            position: [0.0, 0.0, 0.0],
            radius: 4.0,
            colour: [1.0, 0.0, 0.0],
            intensity: 3.0,
        }));
    (
        camera.effect_extra_lights_position[0],
        camera.effect_extra_lights_colour[0],
    ) = EffectPointLight::uniform(Some(EffectPointLight {
        position: [0.0, 0.0, 0.0],
        radius: 4.0,
        colour: [0.0, 0.0, 1.0],
        intensity: 3.0,
    }));
    let (multi_buf, mw, mh) = render_headless_readback_at(
        device,
        queue,
        format,
        &mesh,
        default_binding,
        &card,
        camera_binding,
        pipelines,
        camera,
        camera_buffer,
        ViewMode::TexturedSolid,
        64,
        64,
        Mat4::IDENTITY,
        None,
        false,
        None,
    );
    let multi_px = read_headless_pixels(device, &multi_buf, mw, mh)?;
    let mc = ((mh / 2 * mw + mw / 2) * 4) as usize;
    if multi_px[mc + 2] <= lit["off"][2].saturating_add(15)
        || multi_px[mc] <= lit["off"][0].saturating_add(15)
    {
        return Err(RenderError::Device(format!(
            "Multi-emitter light mismatch: {:?} vs off {:?}",
            &multi_px[mc..mc + 4],
            lit["off"]
        )));
    }
    *camera = saved_camera;
    queue.write_buffer(camera_buffer, 0, bytemuck::bytes_of(camera));
    eprintln!(
        "Verified glow animation, RGB masks, HDR bloom beyond the mesh, strength, non-emissive exclusion, dark lighting and the effect emitter light."
    );
    Ok(())
}
