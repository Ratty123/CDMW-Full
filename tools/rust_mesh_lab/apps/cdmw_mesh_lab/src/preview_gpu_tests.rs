//! Explicit synthetic GPU verification; never part of the default unit run.
use crate::camera::OrbitCamera;
use cdmw_formats::{MeshFormat, decode_mesh};
use cdmw_mesh::WorkingMesh;
use cdmw_render_wgpu::{EffectLineVertex, ViewMode, WindowRenderer};
use cdmw_texture::TextureRole;
use glam::{Mat4, Vec3};
use std::sync::Arc;
use winit::application::ApplicationHandler;
use winit::event::WindowEvent;
use winit::event_loop::{ActiveEventLoop, EventLoop};
use winit::platform::windows::EventLoopBuilderExtWindows;
use winit::window::{Window, WindowId};

#[test]
#[ignore = "requires a local Direct3D 12 adapter"]
fn offscreen_neutral_studio_reveals_normal_relief_without_recolouring_albedo()
-> Result<(), Box<dyn std::error::Error>> {
    use cdmw_render_wgpu::{
        HeadlessMaterialCaptureCamera, HeadlessMaterialCaptureOptions,
        HeadlessMaterialCaptureOutput, HeadlessMaterialFactors, HeadlessMaterialTexture,
        MaterialPreviewFactors, run_headless_material_capture,
    };
    use cdmw_texture::encode_rgba8_mipmapped_dds;

    let document = decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("relief.dds"),
        MeshFormat::Pam,
    )?;
    let mut snapshot = WorkingMesh::from_document(&document)?.draw_snapshot();
    snapshot.positions = vec![[-1.0, -1.0, 0.0], [1.0, -1.0, 0.0], [0.0, 1.0, 0.0]];
    snapshot.normals = vec![[0.0, 0.0, 1.0]; 3];
    snapshot.uvs = vec![[0.0, 0.0], [1.0, 0.0], [0.5, 1.0]];
    snapshot.indices = vec![0, 1, 2];
    let root = tempfile::tempdir()?;
    let owners = vec![vec![0]];
    let base = encode_rgba8_mipmapped_dds(1, 1, &[160, 148, 132, 255], TextureRole::BaseColor)?;

    // Monster materials can be classified as skin from their PAC names. Both
    // categories must retain the directional response of the authored normals.
    for category_code in [5, 9] {
        let factors = [HeadlessMaterialFactors {
            factors: MaterialPreviewFactors {
                category_code: Some(category_code),
                category_confidence: Some(0.95),
                roughness: Some(0.8),
                metalness: Some(0.0),
                ..MaterialPreviewFactors::default()
            },
            material_indices_by_lod: &owners,
        }];
        let mut luminances = Vec::new();
        let mut unlit = None;
        for red in [45, 128, 211] {
            let normal =
                encode_rgba8_mipmapped_dds(1, 1, &[red, 128, 224, 255], TextureRole::Normal)?;
            let textures = [
                HeadlessMaterialTexture {
                    bytes: &base,
                    role: TextureRole::BaseColor,
                    material_indices_by_lod: &owners,
                },
                HeadlessMaterialTexture {
                    bytes: &normal,
                    role: TextureRole::Normal,
                    material_indices_by_lod: &owners,
                },
            ];
            let base_path = root.path().join("base.bmp");
            let report = pollster::block_on(run_headless_material_capture(
                &snapshot,
                &textures,
                &factors,
                HeadlessMaterialCaptureOptions {
                    width: 96,
                    height: 96,
                    lod_index: 0,
                    camera: Some(HeadlessMaterialCaptureCamera {
                        yaw_degrees: 0.0,
                        pitch_degrees: 0.0,
                    }),
                    isolated_material_index: None,
                },
                HeadlessMaterialCaptureOutput {
                    textured_bmp: &root.path().join("lit.bmp"),
                    base_color_bmp: &base_path,
                    part_id_bmp: &root.path().join("parts.bmp"),
                    normal_map: None,
                    material_response: None,
                    layer_mask: None,
                },
            ))?;
            assert_eq!(report.adapter.backend, "Dx12");
            assert!(report.textured.non_background_pixels > 0);
            luminances.push(report.textured.p50_luma_255);
            let pixels = std::fs::read(base_path)?;
            if let Some(expected) = &unlit {
                assert_eq!(
                    &pixels, expected,
                    "lighting must preserve the base-colour view"
                );
            } else {
                unlit = Some(pixels);
            }
        }
        assert!(
            luminances[0] > luminances[2] + 12.0,
            "normal relief was flattened for category {category_code}: {luminances:?}"
        );
        assert!(
            luminances[1] > luminances[2],
            "the away-facing slope must stay in shadow"
        );
        assert!(
            luminances[2] > 60.0,
            "studio fill must keep shadow detail readable"
        );
        println!("category {category_code}: toward/flat/away luminance {luminances:?}");
    }
    Ok(())
}

#[derive(Default)]
struct CaptureProbe {
    result: Option<Result<(), String>>,
}

impl ApplicationHandler for CaptureProbe {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        self.result = Some((|| -> Result<(), String> {
            let window = Arc::new(
                event_loop
                    .create_window(
                        Window::default_attributes()
                            .with_title("CDMW synthetic capture verification")
                            .with_visible(false)
                            .with_inner_size(winit::dpi::PhysicalSize::new(256, 256)),
                    )
                    .map_err(|e| e.to_string())?,
            );
            let mut renderer = pollster::block_on(WindowRenderer::new(window.clone()))
                .map_err(|e| e.to_string())?;
            let document = decode_mesh(
                &cdmw_formats::synthetic::triangle_pam("synthetic.dds"),
                MeshFormat::Pam,
            )
            .map_err(|e| e.to_string())?;
            let mesh = WorkingMesh::from_document(&document).map_err(|e| e.to_string())?;
            let snapshot = mesh.draw_snapshot();
            let mut camera = OrbitCamera::default();
            let viewport = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(256., 256.));
            camera.frame_all_in_viewport(&mesh, viewport);
            renderer
                .set_snapshot_with_scene_roles(&snapshot, &vec![1; snapshot.positions.len()])
                .map_err(|e| e.to_string())?;
            renderer.set_view_mode(ViewMode::TexturedSolid);
            renderer.set_camera_with_basis(
                camera.view_projection(viewport),
                camera.right(),
                camera.up(),
            );
            renderer.set_clear_colour([0.02, 0.02, 0.02, 1.]);
            let dds = cdmw_texture::synthetic::rgba8_checker_dds();
            let metadata = cdmw_texture::inspect_dds(&dds, TextureRole::BaseColor)
                .map_err(|e| e.to_string())?;
            let upper_hash = metadata.source_sha256.to_ascii_uppercase();
            renderer.begin_texture_uploads();
            let budget = metadata.width as usize * 4;
            let (complete, _) = renderer
                .stage_verified_dds_texture(&dds, TextureRole::BaseColor, &upper_hash, budget)
                .map_err(|e| e.to_string())?;
            if complete {
                return Err("Fixture did not exercise a partially uploaded texture".into());
            }
            loop {
                let (complete, _) = renderer
                    .stage_verified_dds_texture(&dds, TextureRole::BaseColor, &upper_hash, budget)
                    .map_err(|e| e.to_string())?;
                if complete {
                    break;
                }
            }
            for hash in [&upper_hash, &metadata.source_sha256] {
                let reused = renderer
                    .stage_verified_dds_texture(&dds, TextureRole::BaseColor, hash, budget)
                    .map_err(|e| e.to_string())?;
                if reused != (true, 0) {
                    return Err("Hash capitalisation duplicated a completed DDS upload".into());
                }
            }
            renderer
                .add_dds_texture(&dds, TextureRole::BaseColor, &[vec![0]])
                .map_err(|e| e.to_string())?;
            renderer.finish_texture_uploads();
            renderer.set_material_lod(0).map_err(|e| e.to_string())?;
            let directory = tempfile::tempdir().map_err(|e| e.to_string())?;
            let capture = |renderer: &mut WindowRenderer, name: &str| -> Result<Vec<u8>, String> {
                let path = directory.path().join(name);
                renderer
                    .capture_frame(256, 256, None)
                    .map_err(|e| e.to_string())?
                    .write(&path)
                    .map_err(|e| e.to_string())?;
                std::fs::read(path).map_err(|e| e.to_string())
            };
            let baseline = capture(&mut renderer, "baseline.png")?;
            if !baseline.starts_with(b"\x89PNG") || baseline.len() < 512 {
                return Err("Baseline capture is not a rendered PNG".into());
            }
            renderer
                .replace_preview_scene(|candidate| {
                    candidate.add_dds_texture(&dds, TextureRole::BaseColor, &[vec![0]])?;
                    candidate.set_material_lod(0)?;
                    candidate.set_snapshot_with_scene_roles(
                        &snapshot,
                        &vec![1; snapshot.positions.len()],
                    )?;
                    Ok(())
                })
                .map_err(|e| e.to_string())?;
            if renderer.texture_upload_count() != 1
                || capture(&mut renderer, "reused.png")? != baseline
            {
                return Err(
                    "Scene replacement duplicated its texture or changed its pixels".into(),
                );
            }
            // The same release/recreate operation used for hidden previews and
            // device recovery must restore the CPU-owned scene exactly.
            drop(renderer);
            renderer =
                pollster::block_on(WindowRenderer::new(window)).map_err(|e| e.to_string())?;
            renderer
                .set_snapshot_with_scene_roles(&snapshot, &vec![1; snapshot.positions.len()])
                .map_err(|e| e.to_string())?;
            renderer
                .add_dds_texture(&dds, TextureRole::BaseColor, &[vec![0]])
                .map_err(|e| e.to_string())?;
            renderer.set_material_lod(0).map_err(|e| e.to_string())?;
            renderer.set_view_mode(ViewMode::TexturedSolid);
            renderer.set_camera_with_basis(
                camera.view_projection(viewport),
                camera.right(),
                camera.up(),
            );
            renderer.set_clear_colour([0.02, 0.02, 0.02, 1.]);
            if capture(&mut renderer, "restored.png")? != baseline {
                return Err("Restoring a released renderer changed the scene".into());
            }
            renderer
                .set_scene_transform(Mat4::from_translation(Vec3::X * 0.6))
                .map_err(|e| e.to_string())?;
            let resident_particles = crate::preview_effects::effect_emitter_billboards(
                &serde_json::json!({"loop":false,"alpha_over_life":[1.0],"color_over_life":[[1.0,0.0,0.0]],"scale":[[0.1,0.3,0.1],[0.1,0.3,0.1]],"spread":[0.,0.,0.]}),
                0,
                0.,
                0.,
                0,
                Mat4::IDENTITY,
                Vec3::X,
                Vec3::Y,
                Vec3::Z,
            );
            renderer
                .set_effect_particles(&resident_particles)
                .map_err(|e| e.to_string())?;
            let moved = capture(&mut renderer, "moved.png")?;
            if moved == baseline {
                return Err("Capture ignored live placement".into());
            }
            let failure = renderer.replace_preview_scene(|candidate| {
                candidate.set_snapshot(&snapshot)?;
                candidate.set_scene_transform(Mat4::IDENTITY)?;
                let mut changed = resident_particles.clone();
                changed[0].center = [100., 0., 0.];
                candidate.set_effect_particles(&changed)?;
                candidate.add_dds_texture(b"invalid DDS", TextureRole::BaseColor, &[vec![0]])?;
                Ok(())
            });
            if failure.is_ok() {
                return Err("Invalid replacement was accepted".into());
            }
            if capture(&mut renderer, "rollback.png")? != moved {
                return Err("Failed replacement changed the resident frame".into());
            }
            renderer
                .set_effect_lines(&[
                    EffectLineVertex {
                        position: [-0.5, 0., 0.],
                        colour: [1., 0., 0., 1.],
                    },
                    EffectLineVertex {
                        position: [0.5, 0., 0.],
                        colour: [1., 0., 0., 1.],
                    },
                ])
                .map_err(|e| e.to_string())?;
            if capture(&mut renderer, "effects.png")? == moved {
                return Err("Capture omitted live effect lines".into());
            }
            Ok(())
        })());
        event_loop.exit();
    }
    fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
}

#[test]
#[ignore = "explicit hidden-window D3D12 capture and rollback verification"]
fn resident_capture_keeps_live_transform_effects_and_failed_upload_state() {
    let event_loop = EventLoop::builder()
        .with_any_thread(true)
        .build()
        .expect("event loop");
    let mut probe = CaptureProbe::default();
    event_loop.run_app(&mut probe).expect("probe event loop");
    probe
        .result
        .expect("probe ran")
        .expect("resident GPU capture contract");
}

#[derive(Default)]
struct AuthoringRefreshProbe {
    result: Option<anyhow::Result<()>>,
}

impl ApplicationHandler for AuthoringRefreshProbe {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        self.result = Some((|| -> anyhow::Result<()> {
            let window = Arc::new(
                event_loop.create_window(
                    Window::default_attributes()
                        .with_visible(false)
                        .with_inner_size(winit::dpi::PhysicalSize::new(256, 256)),
                )?,
            );
            let root = tempfile::tempdir()?;
            let mut document = decode_mesh(
                &cdmw_formats::synthetic::triangle_pam("owned.dds"),
                MeshFormat::Pam,
            )?;
            document.lods[0].submeshes[0].name = "Part A".to_owned();
            let mut second = document.lods[0].submeshes[0].clone();
            second.name = "Part B".to_owned();
            for position in &mut second.positions {
                position[0] += 2.0;
            }
            document.lods[0].submeshes.push(second);
            let bytes = cdmw_texture::synthetic::rgba8_checker_dds();
            let bridge = crate::cdmw_session::CdmwBridge::for_test_with_textures(
                root.path().to_path_buf(),
                "gpu-authoring-refresh",
                1,
                0,
                vec![crate::cdmw_session::CdmwTextureResource {
                    label: "owned.dds".to_owned(),
                    role: TextureRole::BaseColor,
                    metadata: cdmw_texture::inspect_dds(&bytes, TextureRole::BaseColor)?,
                    bytes: bytes.into(),
                    material_indices_by_lod: vec![vec![0]],
                }],
            );
            let mut app = crate::LabApplication::new_cdmw(bridge, document.clone(), None)?;
            let viewport = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(256.0, 256.0));
            app.update_viewport_rect(viewport);
            app.renderer = Some(pollster::block_on(WindowRenderer::new(window))?);
            app.install_cdmw_document(document.clone())?;
            let capture = |app: &mut crate::LabApplication| -> anyhow::Result<Vec<u8>> {
                let camera = app.camera.view_projection(viewport);
                let renderer = app.renderer.as_mut().expect("renderer");
                renderer.set_camera(camera);
                renderer.set_view_mode(ViewMode::TexturedSolid);
                Ok(renderer.capture_frame(256, 256, None)?.read_rgba()?)
            };
            let baseline = capture(&mut app)?;
            anyhow::ensure!(
                app.cdmw_textured_mode_available,
                "initial texture did not bind"
            );
            anyhow::ensure!(
                app.material_reload_count == 1,
                "initial materials not uploaded once"
            );
            anyhow::ensure!(
                baseline
                    .chunks_exact(4)
                    .any(|pixel| pixel != &baseline[..4]),
                "blank capture"
            );

            let selection_revision = app.mesh.as_ref().expect("mesh").selection_revision;
            app.install_validated_cdmw_state(serde_json::json!({"selection": {}}), None)?;
            anyhow::ensure!(
                app.mesh.as_ref().expect("mesh").selection_revision == selection_revision,
                "state-only result rewrote selection"
            );
            anyhow::ensure!(
                capture(&mut app)? == baseline,
                "state-only result changed pixels"
            );

            app.install_cdmw_document(document.clone())?;
            anyhow::ensure!(
                capture(&mut app)? == baseline,
                "same document changed pixels"
            );
            let mut edited = document.clone();
            edited.lods[0].submeshes[0].positions[0][0] += 0.4;
            app.install_cdmw_document(edited)?;
            anyhow::ensure!(
                capture(&mut app)? != baseline,
                "edited mesh did not reach GPU"
            );
            app.install_cdmw_document(document.clone())?;
            anyhow::ensure!(
                capture(&mut app)? == baseline,
                "undo did not restore pixels"
            );
            anyhow::ensure!(
                app.material_reload_count == 1,
                "unchanged textures were re-uploaded"
            );

            document.lods[0].submeshes.swap(0, 1);
            app.install_cdmw_document(document)?;
            anyhow::ensure!(
                app.material_reload_count == 2,
                "ownership change did not refresh bindings"
            );
            anyhow::ensure!(
                app.cdmw_texture_resources[0].material_indices_by_lod == vec![vec![1]],
                "texture remained on the old part"
            );
            anyhow::ensure!(
                app.cdmw_textured_mode_available,
                "remapped texture did not bind"
            );
            Ok(())
        })());
        event_loop.exit();
    }
    fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
}

#[test]
#[ignore = "explicit hidden-window D3D12 authoring texture reuse verification"]
fn authoring_refresh_reuses_textures_and_updates_geometry_pixels() {
    let event_loop = EventLoop::builder()
        .with_any_thread(true)
        .build()
        .expect("event loop");
    let mut probe = AuthoringRefreshProbe::default();
    event_loop.run_app(&mut probe).expect("probe event loop");
    probe
        .result
        .expect("probe ran")
        .expect("authoring GPU refresh contract");
}

#[derive(Default)]
struct EffectProbe {
    result: Option<anyhow::Result<()>>,
}

impl ApplicationHandler for EffectProbe {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        self.result = Some((|| -> anyhow::Result<()> {
            let root = std::path::PathBuf::from(std::env::var("CDMW_EFFECT_PROBE_DIR")?);
            let label = std::env::var("CDMW_EFFECT_PROBE_LABEL")?;
            anyhow::ensure!(
                matches!(label.as_str(), "before" | "after"),
                "invalid capture label"
            );
            let window = Arc::new(
                event_loop.create_window(
                    Window::default_attributes()
                        .with_title("CDMW effect capture verification")
                        .with_visible(false)
                        .with_inner_size(winit::dpi::PhysicalSize::new(640, 480)),
                )?,
            );
            let mut renderer = pollster::block_on(WindowRenderer::new(window))?;
            // The production preview has a resident item mesh. Keep a fixture
            // mesh outside the view so captures exercise the same scene path.
            let document = decode_mesh(
                &cdmw_formats::synthetic::triangle_pam("synthetic.dds"),
                MeshFormat::Pam,
            )?;
            let mut snapshot = WorkingMesh::from_document(&document)?.draw_snapshot();
            for p in &mut snapshot.positions {
                *p = [10000.0, 10000.0, 10000.0];
            }
            renderer.set_snapshot(&snapshot)?;
            renderer.set_scene_transform(Mat4::from_translation(Vec3::splat(10_000.0)))?;
            renderer.set_camera_with_basis(
                Mat4::orthographic_rh(-1., 1., -1., 1., 0.1, 10.)
                    * Mat4::look_at_rh(Vec3::Z * 2., Vec3::ZERO, Vec3::Y),
                Vec3::X,
                Vec3::Y,
            );
            let sentinel = crate::preview_effects::effect_emitter_billboards(
                &serde_json::json!({"loop":false,"alpha_over_life":[1.0],"color_over_life":[[1.0,0.0,0.0]],"scale":[[0.5,0.5,0.5],[0.5,0.5,0.5]],"spread":[0.0,0.0,0.0]}),
                0,
                0.0,
                0.01,
                0,
                Mat4::IDENTITY,
                Vec3::X,
                Vec3::Y,
                -Vec3::Z,
            );
            renderer.set_effect_particles(&sentinel)?;
            renderer
                .capture_frame(640, 480, None)?
                .write(&root.join("sentinel.png"))?;
            for entry in std::fs::read_dir(&root)? {
                let dir = entry?.path();
                if !dir.join("effect.json").is_file() {
                    continue;
                }
                let effect: serde_json::Value =
                    serde_json::from_slice(&std::fs::read(dir.join("effect.json"))?)?;
                let inputs: serde_json::Value =
                    serde_json::from_slice(&std::fs::read(dir.join("inputs.json"))?)?;
                let effect_surfaces = crate::preview_effect_spawn::EffectSurfaces::read(
                    &serde_json::json!({"effects_overlay": &effect}),
                    &|| false,
                )
                .map_err(anyhow::Error::msg)?;
                let offset = inputs["offset"]
                    .as_array()
                    .map(|v| {
                        Vec3::new(
                            v[0].as_f64().unwrap() as f32,
                            v[1].as_f64().unwrap() as f32,
                            v[2].as_f64().unwrap() as f32,
                        )
                    })
                    .unwrap_or(Vec3::ZERO);
                let model = Mat4::from_translation(offset);
                renderer.reset_effect_textures();
                let effect_meshes = crate::preview_effect_mesh::EffectMeshes::read(
                    &serde_json::json!({"effects_overlay": &effect}),
                    &|| false,
                )
                .map_err(anyhow::Error::msg)?;
                let mesh_indices = effect_meshes
                    .0
                    .iter()
                    .map(|asset| {
                        asset
                            .as_ref()
                            .map(|asset| renderer.add_effect_mesh(asset))
                            .transpose()
                    })
                    .collect::<Result<Vec<_>, _>>()?;
                let mut textures = std::collections::HashMap::new();
                for (name, path) in inputs["textures"].as_object().expect("texture map") {
                    textures.insert(
                        name.as_str(),
                        renderer.add_effect_dds_texture(&std::fs::read(
                            path.as_str().expect("path"),
                        )?)?,
                    );
                }
                let mut low = Vec3::splat(f32::MAX);
                let mut high = Vec3::splat(f32::MIN);
                for time in [0.15, 0.5, 1.0, 2.5] {
                    for (index, emitter) in effect["emitters"]
                        .as_array()
                        .expect("emitters")
                        .iter()
                        .enumerate()
                    {
                        let emission = crate::preview_effects::effect_emitter_particles(
                            emitter,
                            index,
                            time,
                            0.001,
                            0,
                            model,
                            Vec3::X,
                            Vec3::Y,
                            -Vec3::Z,
                            256,
                            crate::preview_effect_lightning::LightningView {
                                eye: Vec3::Z * 5.,
                                vertical_fov: 45_f32.to_radians(),
                                height: 480.,
                            },
                            effect_surfaces.select(
                                index,
                                emitter["spawn_volume_type"].as_u64().unwrap_or(0),
                                inputs["surface_target"].as_i64().unwrap_or(0),
                            ),
                            mesh_indices[index],
                        );
                        for p in emission.billboards {
                            let center = Vec3::from_array(p.center);
                            let radius = Vec3::from_array(p.axis_right).abs()
                                + Vec3::from_array(p.axis_up).abs();
                            low = low.min(center - radius);
                            high = high.max(center + radius);
                        }
                        if let Some(asset) = &effect_meshes.0[index] {
                            let material =
                                crate::preview_effect_lightning::LightningMaterial::read(emitter)
                                    .unwrap();
                            for instance in emission.meshes {
                                let p = instance.particle;
                                let transform = Mat4::from_cols_array_2d(&p.transform);
                                let particle = crate::preview_effect_lightning::LightningParticle {
                                    age: p.scale_age[3],
                                    seed: p.seed[0],
                                    scale: Vec3::new(
                                        p.scale_age[0],
                                        p.scale_age[1],
                                        p.scale_age[2],
                                    ),
                                    parent: model,
                                    transform,
                                    view: crate::preview_effect_lightning::LightningView {
                                        eye: Vec3::Z * 5.,
                                        vertical_fov: 45_f32.to_radians(),
                                        height: 480.,
                                    },
                                };
                                for v in &asset.vertices {
                                    let position =
                                        transform.transform_point3(material.deform_vertex(
                                            Vec3::from_array(v.position),
                                            Vec3::from_array(v.normal),
                                            glam::Vec2::from_array(v.uv),
                                            Vec3::new(v.controls[0], v.controls[1], v.controls[2]),
                                            particle,
                                        ));
                                    low = low.min(position);
                                    high = high.max(position);
                                }
                            }
                        }
                    }
                }
                anyhow::ensure!(
                    low.is_finite() && high.is_finite() && low.cmple(high).all(),
                    "effect has no finite particle bounds"
                );
                let target = (low + high) * 0.5;
                let extent = (high - low).max_element().clamp(0.5, 100.);
                let eye = target + Vec3::Z * extent * 1.5;
                renderer.set_camera_with_basis(
                    Mat4::perspective_rh(45_f32.to_radians(), 640. / 480., 0.01, 1000.)
                        * Mat4::look_at_rh(eye, target, Vec3::Y),
                    Vec3::X,
                    Vec3::Y,
                );
                renderer.set_clear_colour([0.18, 0.20, 0.23, 1.]);
                let clear = renderer.capture_frame(1, 1, None)?.read_rgba()?;
                let mut report = Vec::new();
                let mut total_visible = 0;
                for time in [0.15, 0.5, 1.0, 2.5] {
                    let mut particles = Vec::new();
                    let mut meshes = Vec::new();
                    let frame_start = std::time::Instant::now();
                    for (index, emitter) in effect["emitters"]
                        .as_array()
                        .expect("emitters")
                        .iter()
                        .enumerate()
                    {
                        if emitter["kind"] == "mesh"
                            && emitter["particle_faces"]
                                .as_array()
                                .is_none_or(|v| v.is_empty())
                        {
                            continue;
                        }
                        let texture = textures
                            .get(emitter["texture"].as_str().unwrap_or(""))
                            .copied()
                            .unwrap_or(0);
                        let emission = crate::preview_effects::effect_emitter_particles(
                            emitter,
                            index,
                            time,
                            extent * 0.006,
                            texture,
                            model,
                            Vec3::X,
                            Vec3::Y,
                            -Vec3::Z,
                            256,
                            crate::preview_effect_lightning::LightningView {
                                eye,
                                vertical_fov: 45_f32.to_radians(),
                                height: 480.,
                            },
                            effect_surfaces.select(
                                index,
                                emitter["spawn_volume_type"].as_u64().unwrap_or(0),
                                inputs["surface_target"].as_i64().unwrap_or(0),
                            ),
                            mesh_indices[index],
                        );
                        particles.extend(emission.billboards);
                        meshes.extend(emission.meshes);
                    }
                    for p in &mut particles {
                        p.depth = (Vec3::from_array(p.center) - eye).dot(-Vec3::Z);
                    }
                    renderer.set_effect_particles(&particles)?;
                    renderer.set_effect_mesh_particles(
                        &meshes,
                        cdmw_render_wgpu::EffectMeshView {
                            eye_height: [eye.x, eye.y, eye.z, 480.],
                            fov_padding: [45_f32.to_radians(), 0., 0., 0.],
                        },
                    )?;
                    let prepare_ms = frame_start.elapsed().as_secs_f64() * 1000.;
                    renderer
                        .capture_frame(640, 480, None)?
                        .write(&dir.join(format!("{label}-{time}.png")))?;
                    let pixels = renderer.capture_frame(640, 480, None)?.read_rgba()?;
                    let visible = pixels
                        .chunks_exact(4)
                        .filter(|p| {
                            p[..3]
                                .iter()
                                .zip(&clear[..3])
                                .any(|(a, b)| a.abs_diff(*b) > 3)
                        })
                        .count();
                    total_visible += visible;
                    report.push(serde_json::json!({"time":time,"instances":particles.len(),
                        "mesh_particles":meshes.len(),"prepare_ms":prepare_ms,"visible_pixels":visible}));
                }
                anyhow::ensure!(
                    label == "before" || total_visible > 0,
                    "no visible particles in {}",
                    dir.display()
                );
                std::fs::write(
                    dir.join(format!("{label}-report.json")),
                    serde_json::to_vec_pretty(&report)?,
                )?;
            }
            Ok(())
        })());
        event_loop.exit();
    }
    fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
}

#[test]
#[ignore = "explicit local DDS corpus capture; requires CDMW_EFFECT_PROBE_DIR and CDMW_EFFECT_PROBE_LABEL"]
fn capture_effect_corpus() {
    let event_loop = EventLoop::builder()
        .with_any_thread(true)
        .build()
        .expect("event loop");
    let mut probe = EffectProbe::default();
    event_loop.run_app(&mut probe).expect("event loop");
    probe.result.expect("probe ran").expect("effect captures");
}

/// P4 V3: Browse's renderer is lent to the edit and given back. Every texture
/// the resident scene uploaded is found by digest on both switches.
#[derive(Default)]
struct EnterEditTextureProbe {
    result: Option<anyhow::Result<()>>,
}

impl ApplicationHandler for EnterEditTextureProbe {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        self.result = Some((|| -> anyhow::Result<()> {
            let window = Arc::new(
                event_loop.create_window(
                    Window::default_attributes()
                        .with_visible(false)
                        .with_inner_size(winit::dpi::PhysicalSize::new(128, 128)),
                )?,
            );
            let mut renderer = pollster::block_on(WindowRenderer::new(window))?;
            let bytes = cdmw_texture::synthetic::rgba8_checker_dds();
            let digest = cdmw_texture::inspect_dds(&bytes, TextureRole::BaseColor)?.source_sha256;
            let owners = vec![vec![0_u32]];
            // The Preview's resident scene: the sliced path.
            renderer.begin_texture_uploads();
            let (complete, _) = renderer.stage_verified_dds_texture(
                &bytes,
                TextureRole::BaseColor,
                &digest,
                1 << 20,
            )?;
            anyhow::ensure!(complete, "a small texture stages in one slice");
            renderer.add_verified_dds_texture(&bytes, TextureRole::BaseColor, &owners, &digest)?;
            renderer.finish_texture_uploads();
            anyhow::ensure!(renderer.texture_upload_count() == 1, "resident upload");
            // enter_edit: the edit state replaces the scene's textures.
            renderer.reset_texture();
            renderer.add_dds_texture(&bytes, TextureRole::BaseColor, &owners)?;
            anyhow::ensure!(
                renderer.texture_upload_count() == 1,
                "the edit uploaded a texture the resident scene already had"
            );
            // leave_edit: the Preview binds its scene again through the sliced path.
            renderer.reset_texture();
            renderer.begin_texture_uploads();
            let (complete, used) = renderer.stage_verified_dds_texture(
                &bytes,
                TextureRole::BaseColor,
                &digest,
                1 << 20,
            )?;
            anyhow::ensure!(complete && used == 0, "the return staged bytes again");
            renderer.add_verified_dds_texture(&bytes, TextureRole::BaseColor, &owners, &digest)?;
            renderer.finish_texture_uploads();
            anyhow::ensure!(
                renderer.texture_upload_count() == 1,
                "the return uploaded again"
            );
            renderer.clear_editor_overlays()?;
            // With no scene binding it, the texture is still kept, unpinned.
            renderer.reset_texture();
            let report = renderer.retained_texture_report();
            anyhow::ensure!(
                report.entries == 1 && report.pinned_entries == 0 && report.unpinned_bytes > 0,
                "unexpected retained textures {report:?}"
            );
            renderer.release_unbound_textures();
            anyhow::ensure!(
                renderer.retained_texture_report().entries == 0,
                "release kept it"
            );
            renderer.add_dds_texture(&bytes, TextureRole::BaseColor, &owners)?;
            anyhow::ensure!(
                renderer.texture_upload_count() == 2,
                "a released texture is uploaded again"
            );
            Ok(())
        })());
        event_loop.exit();
    }
    fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
}

#[test]
#[ignore = "explicit hidden-window D3D12 texture reuse across enter_edit and leave_edit"]
fn enter_and_leave_edit_upload_no_texture_twice() {
    let event_loop = EventLoop::builder()
        .with_any_thread(true)
        .build()
        .expect("event loop");
    let mut probe = EnterEditTextureProbe::default();
    event_loop.run_app(&mut probe).expect("probe event loop");
    probe
        .result
        .expect("probe ran")
        .expect("texture reuse across the mode switch");
}

/// P2's floor, asserted on pixels (left over from P2, done with P4 V3): with the
/// ground on, pixels around and below the model show the floor; with it off the
/// same pixels are the background.
#[derive(Default)]
struct FloorProbe {
    result: Option<anyhow::Result<()>>,
}

impl ApplicationHandler for FloorProbe {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        self.result = Some((|| -> anyhow::Result<()> {
            let window = Arc::new(
                event_loop.create_window(
                    Window::default_attributes()
                        .with_visible(false)
                        .with_inner_size(winit::dpi::PhysicalSize::new(192, 192)),
                )?,
            );
            let mut renderer = pollster::block_on(WindowRenderer::new(window))?;
            let document = decode_mesh(
                &cdmw_formats::synthetic::triangle_pam("floor.dds"),
                MeshFormat::Pam,
            )?;
            let mesh = WorkingMesh::from_document(&document)?;
            renderer.set_snapshot(&mesh.draw_snapshot())?;
            renderer.set_view_mode(ViewMode::TexturedSolid);
            let background = [0.02_f32, 0.02, 0.02, 1.0];
            renderer.set_clear_colour(background);
            let viewport = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(192., 192.));
            let mut best = 0_usize;
            for pitch in [0.6_f32, -0.6] {
                let mut camera = OrbitCamera::default();
                camera.frame_all_in_viewport(&mesh, viewport);
                camera.set_orbit_state_with_roll(0.4, pitch, 0.0, None, Some(0.5));
                renderer.set_camera_with_basis(
                    camera.view_projection(viewport),
                    camera.right(),
                    camera.up(),
                );
                renderer.set_ground(true, true);
                let with_floor = renderer.capture_frame(192, 192, None)?.read_rgba()?;
                renderer.set_ground(false, false);
                let without = renderer.capture_frame(192, 192, None)?.read_rgba()?;
                let corner = &without[..4];
                let floor_pixels = with_floor
                    .chunks_exact(4)
                    .zip(without.chunks_exact(4))
                    .filter(|(on, off)| on != off && *off == corner)
                    .count();
                best = best.max(floor_pixels);
            }
            let total = 192 * 192;
            anyhow::ensure!(
                best * 20 > total,
                "the floor covered only {best} of {total} pixels where the background was"
            );
            Ok(())
        })());
        event_loop.exit();
    }
    fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
}

#[test]
#[ignore = "explicit hidden-window D3D12 floor pixels"]
fn the_floor_draws_where_the_background_was() {
    let event_loop = EventLoop::builder()
        .with_any_thread(true)
        .build()
        .expect("event loop");
    let mut probe = FloorProbe::default();
    event_loop.run_app(&mut probe).expect("probe event loop");
    probe.result.expect("probe ran").expect("floor pixels");
}

/// Section 8.8 cause 2: Browse's idle release drops its renderer, never the
/// process's device. Its next renderer is on the same device and uploads nothing
/// the device's retained list still holds, and a document window opened after the
/// release draws on that device too.
#[test]
#[ignore = "explicit hidden-window D3D12 engine device across an idle release"]
fn the_engine_device_outlives_browse_s_idle_release() {
    let event_loop = EventLoop::builder()
        .with_any_thread(true)
        .build()
        .expect("event loop");
    let mut probe = EngineDeviceProbe::default();
    event_loop.run_app(&mut probe).expect("probe event loop");
    probe
        .result
        .expect("probe ran")
        .expect("one device across the release");
}

#[derive(Default)]
struct EngineDeviceProbe {
    result: Option<anyhow::Result<()>>,
}

impl ApplicationHandler for EngineDeviceProbe {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        self.result = Some((|| -> anyhow::Result<()> {
            use crate::cdmw_preview::{EngineDevice, engine_renderer};

            let hidden = |size: u32| {
                event_loop.create_window(
                    Window::default_attributes()
                        .with_visible(false)
                        .with_inner_size(winit::dpi::PhysicalSize::new(size, size)),
                )
            };
            let browse_window = Arc::new(hidden(128)?);
            let device = EngineDevice::default();
            let bytes = cdmw_texture::synthetic::rgba8_checker_dds();
            let digest = cdmw_texture::inspect_dds(&bytes, TextureRole::BaseColor)?.source_sha256;
            let owners = vec![vec![0_u32]];
            let mut browse = engine_renderer(&device, browse_window.clone())?;
            let first = device
                .get()
                .ok_or_else(|| anyhow::anyhow!("the first renderer made no device"))?;
            browse.begin_texture_uploads();
            let (complete, _) = browse.stage_verified_dds_texture(
                &bytes,
                TextureRole::BaseColor,
                &digest,
                1 << 20,
            )?;
            anyhow::ensure!(complete, "a small texture stages in one slice");
            browse.add_verified_dds_texture(&bytes, TextureRole::BaseColor, &owners, &digest)?;
            browse.finish_texture_uploads();
            anyhow::ensure!(browse.texture_upload_count() == 1, "the resident upload");
            // The idle release: the surface and scene go, the device stays and is trimmed.
            drop(browse);
            first.trim_retained();
            let kept = device
                .get()
                .ok_or_else(|| anyhow::anyhow!("the release dropped the device"))?;
            anyhow::ensure!(kept.same_device(&first), "the release replaced the device");
            // Reactivation: a renderer on the same device binds the retained texture.
            let mut again = engine_renderer(&device, browse_window)?;
            anyhow::ensure!(
                again.shared_gpu().same_device(&first),
                "reactivation made a second device"
            );
            again.begin_texture_uploads();
            let (complete, used) = again.stage_verified_dds_texture(
                &bytes,
                TextureRole::BaseColor,
                &digest,
                1 << 20,
            )?;
            again.finish_texture_uploads();
            anyhow::ensure!(complete && used == 0, "the texture was staged again");
            anyhow::ensure!(
                again.texture_upload_count() == 0,
                "reactivation uploaded again"
            );
            // A document window opened after the release draws on that device.
            let document = engine_renderer(&device, Arc::new(hidden(96)?))?;
            anyhow::ensure!(
                document.shared_gpu().same_device(&first),
                "the document window made its own device"
            );
            Ok(())
        })());
        event_loop.exit();
    }
    fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
}

/// Section 8.7 C1: Browse's scene set aside while an edit draws its own comes back
/// whole, with its textures bound and nothing uploaded again.
#[test]
#[ignore = "explicit hidden-window D3D12 scene set aside and restored"]
fn a_scene_set_aside_comes_back_without_an_upload() {
    let event_loop = EventLoop::builder()
        .with_any_thread(true)
        .build()
        .expect("event loop");
    let mut probe = KeptSceneProbe::default();
    event_loop.run_app(&mut probe).expect("probe event loop");
    probe
        .result
        .expect("probe ran")
        .expect("the kept scene comes back");
}

#[derive(Default)]
struct KeptSceneProbe {
    result: Option<anyhow::Result<()>>,
}

impl ApplicationHandler for KeptSceneProbe {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        self.result = Some((|| -> anyhow::Result<()> {
            let window = Arc::new(
                event_loop.create_window(
                    Window::default_attributes()
                        .with_visible(false)
                        .with_inner_size(winit::dpi::PhysicalSize::new(128, 128)),
                )?,
            );
            let mut renderer = pollster::block_on(WindowRenderer::new(window))?;
            let document = decode_mesh(
                &cdmw_formats::synthetic::triangle_pam("kept.dds"),
                MeshFormat::Pam,
            )?;
            let mesh = WorkingMesh::from_document(&document)?;
            renderer.set_snapshot(&mesh.draw_snapshot())?;
            renderer.set_view_mode(ViewMode::TexturedSolid);
            renderer.set_clear_colour([0.02, 0.02, 0.02, 1.0]);
            let viewport = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(128., 128.));
            let mut camera = OrbitCamera::default();
            camera.frame_all_in_viewport(&mesh, viewport);
            renderer.set_camera_with_basis(
                camera.view_projection(viewport),
                camera.right(),
                camera.up(),
            );
            let owners = vec![vec![0_u32]];
            let browse_texture = cdmw_texture::synthetic::rgba8_checker_dds();
            renderer.add_dds_texture(&browse_texture, TextureRole::BaseColor, &owners)?;
            anyhow::ensure!(renderer.texture_upload_count() == 1, "Browse's upload");
            let browse_frame = renderer.capture_frame(128, 128, None)?.read_rgba()?;
            // The edit: Browse's scene aside, an empty scene drawn meanwhile.
            let kept = renderer.set_scene_aside();
            let edit_frame = renderer.capture_frame(128, 128, None)?.read_rgba()?;
            anyhow::ensure!(edit_frame != browse_frame, "the scene did not go aside");
            // Back to Browse: the same picture, and no texture uploaded again.
            renderer.restore_scene(kept);
            let back = renderer.capture_frame(128, 128, None)?.read_rgba()?;
            anyhow::ensure!(back == browse_frame, "the restored scene draws differently");
            anyhow::ensure!(
                renderer.texture_upload_count() == 1,
                "the return uploaded again"
            );
            Ok(())
        })());
        event_loop.exit();
    }
    fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
}

/// Section 8.9 (review of b585ee0c): after a fault the engine's device is handed
/// to no new window; the next renderer is made on a device of its own, and that
/// device becomes the process's for every window opened after it.
#[test]
#[ignore = "explicit hidden-window D3D12 engine device after a fault"]
fn a_faulted_engine_device_is_replaced_by_the_next_one() {
    let event_loop = EventLoop::builder()
        .with_any_thread(true)
        .build()
        .expect("event loop");
    let mut probe = FaultedDeviceProbe::default();
    event_loop.run_app(&mut probe).expect("probe event loop");
    probe
        .result
        .expect("probe ran")
        .expect("a new device after the fault");
}

#[derive(Default)]
struct FaultedDeviceProbe {
    result: Option<anyhow::Result<()>>,
}

impl ApplicationHandler for FaultedDeviceProbe {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        self.result = Some((|| -> anyhow::Result<()> {
            use crate::cdmw_preview::{EngineDevice, engine_renderer};

            let hidden = || {
                event_loop.create_window(
                    Window::default_attributes()
                        .with_visible(false)
                        .with_inner_size(winit::dpi::PhysicalSize::new(96, 96)),
                )
            };
            let device = EngineDevice::default();
            let first = engine_renderer(&device, Arc::new(hidden()?))?;
            let faulted = first.shared_gpu();
            faulted.record_fault("a simulated device loss");
            anyhow::ensure!(device.get().is_none(), "a faulted device was handed out");
            // An editor window opened after the fault (editor_window_under's path).
            let editor = engine_renderer(&device, Arc::new(hidden()?))?;
            anyhow::ensure!(
                !editor.shared_gpu().same_device(&faulted),
                "the editor drew on the faulted device"
            );
            let current = device
                .get()
                .ok_or_else(|| anyhow::anyhow!("no device after the fault"))?;
            anyhow::ensure!(
                current.same_device(&editor.shared_gpu()),
                "the new device was not adopted"
            );
            let page = engine_renderer(&device, Arc::new(hidden()?))?;
            anyhow::ensure!(
                page.shared_gpu().same_device(&current),
                "a later window made yet another device"
            );
            Ok(())
        })());
        event_loop.exit();
    }
    fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
}

#[test]
#[ignore = "explicit hidden-window D3D12 offscreen render of staged effect package"]
fn offscreen_render_effect_package_from_env() {
    let manifest_path = std::path::PathBuf::from(
        std::env::var("CDMW_EFFECT_CAPTURE_PKG")
            .expect("CDMW_EFFECT_CAPTURE_PKG env var must point to manifest.json"),
    );
    let out_path = std::path::PathBuf::from(
        std::env::var("CDMW_EFFECT_CAPTURE_OUT")
            .expect("CDMW_EFFECT_CAPTURE_OUT env var must point to output PNG path"),
    );
    let time: f32 = std::env::var("CDMW_EFFECT_CAPTURE_TIME")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(1.5);
    let backdrop = std::env::var("CDMW_EFFECT_CAPTURE_BACKDROP")
        .unwrap_or_else(|_| "studio".to_owned());
    let size: u32 = std::env::var("CDMW_EFFECT_CAPTURE_SIZE")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(768)
        .clamp(64, 2048);

    let event_loop = EventLoop::builder()
        .with_any_thread(true)
        .build()
        .expect("event loop");
    let mut probe = EffectPackageCaptureProbe {
        proxy: event_loop.create_proxy(),
        manifest_path,
        out_path,
        time,
        backdrop,
        size,
        result: None,
    };
    event_loop.run_app(&mut probe).expect("probe event loop");
    probe
        .result
        .expect("capture probe ran")
        .expect("offscreen effect capture succeeded");
}

struct EffectPackageCaptureProbe {
    proxy: winit::event_loop::EventLoopProxy<()>,
    manifest_path: std::path::PathBuf,
    out_path: std::path::PathBuf,
    time: f32,
    backdrop: String,
    size: u32,
    result: Option<anyhow::Result<()>>,
}

impl ApplicationHandler for EffectPackageCaptureProbe {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        self.result = Some((|| -> anyhow::Result<()> {
            use crate::cdmw_preview::PreviewApplication;

            let parent = event_loop.create_window(
                Window::default_attributes()
                    .with_visible(false)
                    .with_inner_size(winit::dpi::PhysicalSize::new(self.size, self.size)),
            )?;
            let parent_hwnd = cdmw_win32_embed::window_hwnd(&parent)?;
            let (mut preview, _route) =
                PreviewApplication::open_routed(&self.manifest_path, parent_hwnd, self.proxy.clone())?;
            ApplicationHandler::resumed(&mut preview, event_loop);
            preview.render_effect_capture_for_test(
                self.time,
                &self.backdrop,
                self.size,
                self.size,
                &self.out_path,
            )?;
            Ok(())
        })());
        event_loop.exit();
    }
    fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
}
