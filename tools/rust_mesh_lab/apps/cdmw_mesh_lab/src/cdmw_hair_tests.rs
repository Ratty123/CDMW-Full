use super::*;
use cdmw_formats::{MeshFormat, MeshLod, SourceRange, Submesh};
use cdmw_render_wgpu::*;

#[test]
fn hair_source_hydration_invalidates_pending_lod_and_keeps_captured_document_immutable() {
    let (mut state, mut document) = fixture();
    let mut other_lod = document.lods[0].clone();
    other_lod.level = 1;
    document.lods.push(other_lod);
    document.lod_count_reported = 2;
    let root = tempfile::tempdir().unwrap();
    let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "hair-lod-source", 1, 0);
    let mut app = LabApplication::new_cdmw(bridge, document, None).unwrap();
    let captured = app.document.as_ref().unwrap().clone();
    let before_indices = captured.lods[0].submeshes[0].source_vertex_indices.clone();
    let indices = vec![-1; captured.lods[0].submeshes[0].positions.len()];
    assert_ne!(before_indices, indices);
    state.vertex_sources.insert(0, indices.clone());
    app.switch_lod(1);
    let pending = app.pending_lod.unwrap();
    app.hydrate_hair(Some(state));
    assert!(app.pending_lod.is_none());
    assert!(app.lod_document_generation > pending.document_generation);
    assert_eq!(
        captured.lods[0].submeshes[0].source_vertex_indices,
        before_indices
    );
    assert_eq!(
        app.document.as_ref().unwrap().lods[0].submeshes[0].source_vertex_indices,
        indices
    );
    assert!(!Arc::ptr_eq(&captured, app.document.as_ref().unwrap()));
    assert!(!app.accept_prepared_lod(
        pending.generation,
        1,
        Ok(WorkingMesh::from_document_lod(&captured, 1).unwrap())
    ));
    assert_eq!(app.active_lod_index, 0);
}

pub(crate) fn fixture() -> (HairState, MeshDocument) {
    let mut positions = vec![];
    let mut triangles = vec![];
    for z in 0..17 {
        for x in 0..17 {
            positions.push([(x as f32 - 8.0) * 0.02, 0.2, (z as f32 - 8.0) * 0.02]);
        }
    }
    for z in 0..16 {
        for x in 0..16 {
            let i = z * 17 + x;
            triangles.extend([[i, i + 17, i + 1], [i + 1, i + 17, i + 18]]);
        }
    }
    let state = HairState {
        vertex_sources: Default::default(),
        prepared_parts: vec![],
        locks: vec![],
        next_lock_id: 1,
        style_name: "Test style".into(),
        version: cdmw_mesh::hair::HAIR_VERSION,
        revision: 1,
        scalp: hair::Scalp {
            identity: "owned-head".into(),
            positions,
            triangles,
        },
        bound_reference: "owned-head".into(),
        references: vec![],
        reference_parts: vec![],
        converted: false,
        template: hair::Template {
            path: "hair.pac".into(),
            sha256: "a".repeat(64),
            target_stem: "hair-new".into(),
            character: "Damiane".into(),
            physics_profile: "Hair".into(),
        },
        groups: vec![HairGroup {
            id: 0,
            name: "Hair".into(),
            part: 0,
            mode: GroupMode::Generated,
            width: 0.012,
            cards_per_guide: 6,
            uv_rect: [0.0, 0.0, 1.0, 1.0],
            tip_at_v_min: false,
            starter_strips: vec![],
        }],
        guides: vec![],
        bindings: vec![],
        collisions: vec![hair::Capsule {
            a: [0.0, -0.1, 0.0],
            b: [0.0, 0.1, 0.0],
            radius: 0.10,
            follows_head: true,
        }],
    };
    let part = Submesh {
        name: "Hair".into(),
        material: "Hair".into(),
        positions: vec![[0.0, 0.2, 0.0], [0.03, 0.2, 0.0], [0.0, 0.25, 0.0]],
        normals: vec![[0.0, 0.0, 1.0]; 3],
        uvs: vec![[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]],
        indices: vec![0, 1, 2],
        shader_masks: Vec::new(),
        tangents: Vec::new(),
        source_vertex_indices: vec![0, 1, 2],
        source_range: SourceRange {
            offset: 0,
            length: 0,
        },
        vertex_stride: 0,
        layout: "owned".into(),
    };
    let document = MeshDocument {
        format: MeshFormat::Pac,
        parser: "owned".into(),
        source_sha256: "a".repeat(64),
        lod_count_reported: 1,
        lods: vec![MeshLod {
            level: 0,
            submeshes: vec![part],
        }],
        warnings: vec![],
        structural_fingerprint: "owned".into(),
    };
    (state, document)
}

fn add_test_guide(state: &mut HairState, triangle: u32) {
    let root = Attachment {
        triangle,
        barycentric: [1.0 / 3.0; 3],
    };
    let p = state.scalp.point(&root).unwrap();
    let points = (0..16)
        .map(|i| {
            let t = i as f32 / 15.0;
            (p + Vec3::new(0.03 * t * t, 0.12 * t, 0.16 * t * t)).to_array()
        })
        .collect();
    state.guides.push(hair::Guide {
        root,
        group: 0,
        points,
        pinned: vec![],
    });
    state.revision += 1;
}

// A dense grid of curves exercises the PAC vertex budget without using game assets.
fn drawn_fixture() -> (HairState, MeshDocument) {
    let (mut state, doc) = fixture();
    for i in 0..256 {
        add_test_guide(&mut state, i * 2);
    }
    (state, doc)
}

#[test]
fn hair_drawn_guides_keep_references_outside_output() {
    let (state, doc) = drawn_fixture();
    let result = prepare(
        state.clone(),
        doc,
        "Draw".into(),
        Preparation::Generate,
        &AtomicBool::new(false),
    )
    .unwrap();
    assert_eq!(result.state.guides, state.guides);
    // 256 guides x 16 points x 6 cards fit one PAC material part.
    assert_eq!(result.document.lods[0].submeshes[0].positions.len(), 49_152);
    let scene = build_scene(&result.document, &result.state, true, None, 1);
    assert_eq!(
        scene.frame.positions.len(),
        49_152 + state.scalp.positions.len()
    );
    assert_eq!(result.document.lods[0].submeshes.len(), 1);
}

#[cfg(windows)]
#[test]
#[ignore = "explicit synthetic hidden-window D3D12 bust visibility regression"]
fn hair_bust_toggle_renders_empty_and_populated_scenes() {
    use winit::application::ApplicationHandler;
    use winit::event::WindowEvent;
    use winit::event_loop::{ActiveEventLoop, EventLoop};
    use winit::platform::windows::EventLoopBuilderExtWindows;
    use winit::window::{Window, WindowId};

    #[derive(Default)]
    struct Probe(Option<anyhow::Result<()>>);

    impl ApplicationHandler for Probe {
        fn resumed(&mut self, event_loop: &ActiveEventLoop) {
            self.0 = Some(run(event_loop));
            event_loop.exit();
        }

        fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
    }

    fn run(event_loop: &ActiveEventLoop) -> anyhow::Result<()> {
        let window = std::sync::Arc::new(
            event_loop.create_window(
                Window::default_attributes()
                    .with_visible(false)
                    .with_inner_size(winit::dpi::PhysicalSize::new(96, 96)),
            )?,
        );
        let mut renderer = pollster::block_on(WindowRenderer::new(window))?;
        // A fixed camera keeps the bust visible even when the hair scene becomes empty.
        renderer.set_camera(
            glam::Mat4::orthographic_rh(-0.3, 0.3, -0.3, 0.3, 0.1, 3.0)
                * glam::Mat4::look_at_rh(Vec3::new(0.0, 0.8, 1.0), Vec3::ZERO, Vec3::Y),
        );
        renderer.set_clear_colour([0.0, 0.0, 0.0, 1.0]);
        let modes = [
            ViewMode::TexturedSolid,
            ViewMode::GameOutdoor,
            ViewMode::BaseColor,
            ViewMode::NormalMap,
            ViewMode::UvChecker,
            ViewMode::BaseAlpha,
            ViewMode::PartId,
            ViewMode::MaterialResponse,
            ViewMode::LayerMask,
            ViewMode::Solid,
            ViewMode::SolidWire,
            ViewMode::Wireframe,
            ViewMode::Vertices,
            ViewMode::WireVertices,
            ViewMode::XRay,
        ];
        for existing in [false, true] {
            let (mut state, document) = fixture();
            if existing {
                state.groups[0].mode = GroupMode::Existing;
            }
            let mut app = LabApplication::new(None, None);
            app.document = Some(Arc::new(document.clone()));
            app.cdmw_state = json!({
                "hair": {"available": true, "materials_ready": true},
                "replacement": {"comparison": "edit"},
            });
            app.hydrate_hair(Some(state.clone()));
            app.hair.pending_setup = false;
            app.renderer = Some(renderer);
            let mut baseline = None;
            for show_reference in [true, false, true, false] {
                app.hair.show_reference = show_reference;
                app.render_hair();
                let snapshot = &app.hair.scene.as_ref().unwrap().frame;
                assert_eq!(snapshot.positions.is_empty(), !existing && !show_reference);
                let renderer = app.renderer.as_mut().unwrap();
                for mode in modes {
                    renderer.set_view_mode(mode);
                    let pixels = renderer.capture_frame(96, 96, None)?.read_rgba()?;
                    assert_eq!(pixels.len(), 96 * 96 * 4);
                    if !existing && !show_reference {
                        assert!(pixels.chunks_exact(4).all(|p| p[..3] == [0, 0, 0]));
                    }
                    if mode == ViewMode::TexturedSolid && (show_reference || existing) {
                        assert!(pixels.chunks_exact(4).any(|p| p[..3] != [0, 0, 0]));
                    }
                    if mode == ViewMode::TexturedSolid && show_reference {
                        if let Some(expected) = &baseline {
                            assert_eq!(&pixels, expected, "showing the bust restores its pixels");
                        } else {
                            baseline = Some(pixels);
                        }
                    }
                }
            }
            assert_eq!(app.hair.state.as_ref(), Some(&state));
            assert_eq!(app.document.as_deref(), Some(&document));
            renderer = app.renderer.take().unwrap();
        }

        let (state, document) = fixture();
        let empty = build_scene(&document, &state, false, None, 1).frame;
        renderer.set_snapshot(&empty)?;
        renderer.set_overlays(true, true);
        renderer.set_preview_lines(&[
            EffectLineVertex {
                position: [-0.2, 0.0, 0.0],
                colour: [0.0, 1.0, 0.0, 1.0],
            },
            EffectLineVertex {
                position: [0.2, 0.0, 0.0],
                colour: [0.0, 1.0, 0.0, 1.0],
            },
        ])?;
        for mode in modes {
            renderer.set_view_mode(mode);
            let pixels = renderer.capture_frame(96, 96, None)?.read_rgba()?;
            assert!(
                pixels.chunks_exact(4).any(|p| p[1] > 0),
                "guides remain visible"
            );
        }
        renderer.set_preview_lines(&[])?;
        // A collision inside a solid garment must be visible in inspection,
        // while ordinary preview guides retain their depth-tested behavior.
        let mut occluder = empty.clone();
        occluder.draw_revision = occluder.draw_revision.wrapping_add(1);
        occluder.positions = vec![
            [-0.5, -0.5, 0.],
            [0.5, -0.5, 0.],
            [0.5, 0.5, 0.],
            [-0.5, 0.5, 0.],
        ];
        occluder.normals = vec![[0., 0., 1.]; 4];
        occluder.uvs = vec![[0., 0.]; 4];
        occluder.shader_masks = vec![[0.; 3]; 4];
        occluder.indices = vec![0, 1, 2, 0, 2, 3];
        occluder.triangle_materials = vec![0; 2];
        renderer.set_snapshot(&occluder)?;
        renderer.set_overlays(false, false);
        renderer.set_view_mode(ViewMode::TexturedSolid);
        renderer.set_camera(
            glam::Mat4::orthographic_rh(-1., 1., -1., 1., 0.1, 3.)
                * glam::Mat4::look_at_rh(Vec3::new(0., 0., 2.), Vec3::ZERO, Vec3::Y),
        );
        let hidden_line = [
            EffectLineVertex {
                position: [-0.2, 0., -0.5],
                colour: [0., 1., 0., 1.],
            },
            EffectLineVertex {
                position: [0.2, 0., -0.5],
                colour: [0., 1., 0., 1.],
            },
        ];
        // Thin lines share multisample pixels with the solid surface beneath.
        let green = |pixels: &[u8]| {
            pixels
                .chunks_exact(4)
                .filter(|p| {
                    u16::from(p[1]) > u16::from(p[0]) + 40 && u16::from(p[1]) > u16::from(p[2]) + 40
                })
                .count()
        };
        renderer.set_preview_lines(&hidden_line)?;
        assert_eq!(
            green(&renderer.capture_frame(96, 96, None)?.read_rgba()?),
            0
        );
        renderer.set_collision_lines(&hidden_line)?;
        assert!(green(&renderer.capture_frame(96, 96, None)?.read_rgba()?) > 0);
        renderer.set_preview_lines(&hidden_line)?;
        assert_eq!(
            green(&renderer.capture_frame(96, 96, None)?.read_rgba()?),
            0
        );
        renderer.set_preview_lines(&[])?;
        renderer.set_snapshot(&empty)?;
        // A retained highlight must not bind the empty mesh for its depth pass.
        renderer.set_face_selection(&document.lods[0].submeshes[0].positions, [1.0; 4])?;
        renderer.set_view_mode(ViewMode::Wireframe);
        renderer.capture_frame(96, 96, None)?.read_rgba()?;
        renderer.set_face_selection(&[], [1.0; 4])?;

        // Erasing all faces can also leave a resident vertex buffer without indices.
        let mut points = build_scene(&document, &state, true, None, 1).frame;
        points.indices.clear();
        points.triangle_materials.clear();
        renderer.set_snapshot(&points)?;
        for mode in modes {
            renderer.set_view_mode(mode);
            renderer.capture_frame(96, 96, None)?.read_rgba()?;
        }
        Ok(())
    }

    let event_loop = EventLoop::builder().with_any_thread(true).build().unwrap();
    let mut probe = Probe::default();
    event_loop.run_app(&mut probe).unwrap();
    probe
        .0
        .expect("probe ran")
        .expect("bust toggle renders safely");
}

#[test]
fn hair_existing_bind_groom_retains_uv_and_conversion_preserves_current_geometry() {
    let (mut state, doc) = fixture();
    state.groups[0].mode = GroupMode::Existing;
    add_test_guide(&mut state, 200);
    let before = doc.clone();
    let mut bound = prepare(
        state,
        doc,
        "bind".into(),
        Preparation::Bind(0),
        &AtomicBool::new(false),
    )
    .unwrap();
    hair::groom(
        &mut bound.state,
        &[0],
        Groom::Comb,
        0.8,
        [0.1, 0.02, 0.03],
        false,
    )
    .unwrap();
    let mut groomed = prepare(
        bound.state,
        bound.document,
        "comb".into(),
        Preparation::Generate,
        &AtomicBool::new(false),
    )
    .unwrap();
    assert_ne!(
        groomed.document.lods[0].submeshes[0].positions,
        before.lods[0].submeshes[0].positions
    );
    assert_eq!(
        groomed.document.lods[0].submeshes[0].uvs,
        before.lods[0].submeshes[0].uvs
    );
    assert_eq!(
        groomed.document.lods[0].submeshes[0].indices,
        before.lods[0].submeshes[0].indices
    );
    groomed.state.converted = true;
    let converted = prepare(
        groomed.state,
        groomed.document.clone(),
        "convert".into(),
        Preparation::Metadata,
        &AtomicBool::new(false),
    )
    .unwrap();
    assert_eq!(converted.document, groomed.document);
}

#[test]
fn hair_cancelled_generation_and_rebind_leave_input_unchanged() {
    let (state, doc) = fixture();
    assert!(
        prepare(
            state.clone(),
            doc,
            "Draw".into(),
            Preparation::Generate,
            &AtomicBool::new(true)
        )
        .is_err()
    );
    let mut state = state;
    add_test_guide(&mut state, 200);
    let before = state.clone();
    assert!(
        state
            .rebind_cancellable(state.scalp.clone(), &AtomicBool::new(true))
            .is_err()
    );
    assert_eq!(state, before);
}

#[test]
fn hair_finish_waits_for_generation_and_cancel_restores_last_scene() {
    let (state, document) = drawn_fixture();
    let mut app = LabApplication::new(None, None);
    app.document = Some(Arc::new(document));
    app.hair.state = Some(state.clone());
    app.queue_hair(state.clone(), "Draw", Preparation::Generate);
    assert!(app.hair.preparing());
    app.submit_cdmw_finish();
    assert!(app.status.contains("hair generation"));
    app.hair
        .job
        .as_ref()
        .unwrap()
        .cancel
        .store(true, Ordering::Relaxed);
    app.hair.generation += 1;
    while app
        .hair
        .job
        .as_ref()
        .is_some_and(|job| !job.handle.is_finished())
    {
        std::thread::yield_now();
    }
    app.poll_hair();
    assert!(!app.hair.preparing());
    assert_eq!(app.hair.state, Some(state));
    assert!(app.hair.preview.is_none());
}

/// Real resident picker/loader handoff, production pointer dispatcher and draw
/// snapshots, followed by DX12 capture. Desktop presentation remains a separate gate.
#[test]
#[ignore = "requires authorized installed assets and a DX12 GPU"]
fn hair_production_render_and_benchmark() {
    let root =
        PathBuf::from(std::env::var("CDMW_HAIR_PROBE_OUTPUT").expect("temporary evidence output"));
    std::fs::create_dir_all(&root).unwrap();
    let input: Value = serde_json::from_slice(
        &std::fs::read(std::env::var("CDMW_HAIR_PROBE_INPUT").expect("real workflow input"))
            .unwrap(),
    )
    .unwrap();
    let source: HairState = serde_json::from_value(input["hair"].clone()).unwrap();
    let document: MeshDocument = serde_json::from_value(input["document"].clone()).unwrap();
    let package = PathBuf::from(input["session_root"].as_str().unwrap());
    let material: Value = serde_json::from_slice(
        &std::fs::read(
            package.join(
                input["host"]["archive_refit_materials"]["file"]["path"]
                    .as_str()
                    .unwrap(),
            ),
        )
        .unwrap(),
    )
    .unwrap();
    let rows = material["textures"].as_array().unwrap();
    let bytes: Vec<_> = rows
        .iter()
        .map(|r| std::fs::read(package.join(r["file"]["path"].as_str().unwrap())).unwrap())
        .collect();
    let ownership: Vec<Vec<Vec<u32>>> = rows
        .iter()
        .map(|r| serde_json::from_value(r["material_indices_by_lod"].clone()).unwrap())
        .collect();
    let textures: Vec<_> = rows
        .iter()
        .enumerate()
        .map(|(i, r)| HeadlessMaterialTexture {
            bytes: &bytes[i],
            role: serde_json::from_value(r["role"].clone()).unwrap(),
            material_indices_by_lod: &ownership[i],
        })
        .collect();
    let presentations: Vec<SessionMaterialPresentation> =
        serde_json::from_value(material["material_presentations"].clone()).unwrap();
    let factor_owners: Vec<_> = presentations
        .iter()
        .map(|p| cdmw_material_ownership(p, 1))
        .collect();
    let factors: Vec<_> = presentations
        .iter()
        .zip(&factor_owners)
        .map(|(p, o)| HeadlessMaterialFactors {
            factors: cdmw_material_preview_factors(p),
            material_indices_by_lod: o,
        })
        .collect();
    assert!(
        !textures.is_empty() && !factors.is_empty(),
        "materials must come from the real loader"
    );
    let generated = source.groups.iter().any(|g| g.mode == GroupMode::Generated);
    let mut app = LabApplication::new(None, None);
    app.cdmw_state = input["host"].clone();
    let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1920.0, 1080.0));
    app.viewport_rect = Some(rect);
    let mut preparation_ms = vec![];
    let reference_only = (generated && source.guides.is_empty())
        || std::env::var("CDMW_HAIR_PROBE_OPERATION").ok().as_deref() == Some("mannequin");
    {
        let name = if reference_only {
            "mannequin"
        } else if generated {
            "drawn"
        } else {
            "existing"
        };
        let started = Instant::now();
        let prepared = prepare(
            source.clone(),
            document.clone(),
            name.into(),
            if reference_only {
                Preparation::Empty
            } else if generated {
                Preparation::Generate
            } else {
                Preparation::Analyze
            },
            &AtomicBool::new(false),
        )
        .unwrap();
        preparation_ms.push(started.elapsed().as_secs_f64() * 1000.0);
        app.document = Some(Arc::new(prepared.document));
        app.hydrate_hair(Some(prepared.state));
        app.hair.pending_setup = false;
        app.render_hair();
        let frame = &app.hair.scene.as_ref().unwrap().frame;
        for (view, yaw) in [("front", 180.0), ("side", 90.0), ("rear", 0.0)] {
            let textured = root.join(format!("{name}-{view}.bmp"));
            let base = root.join(format!("{name}-{view}-base.bmp"));
            let ids = root.join(format!("{name}-{view}-ids.bmp"));
            let report = pollster::block_on(run_headless_material_capture(
                frame,
                &textures,
                &factors,
                HeadlessMaterialCaptureOptions {
                    width: 1920,
                    height: 1080,
                    camera: Some(HeadlessMaterialCaptureCamera {
                        yaw_degrees: yaw,
                        pitch_degrees: 0.0,
                    }),
                    ..Default::default()
                },
                HeadlessMaterialCaptureOutput {
                    textured_bmp: &textured,
                    base_color_bmp: &base,
                    part_id_bmp: &ids,
                    normal_map: None,
                    material_response: None,
                    layer_mask: None,
                },
            ))
            .unwrap();
            assert!(
                (reference_only || report.dds_textures_uploaded > 0)
                    && report.textured.non_background_pixels > 1000
            );
            assert!(
                reference_only
                    || report.owner_coverage.iter().any(|o| o.material_index
                        < document.lods[0].submeshes.len() as u32
                        && o.pixel_count > 10),
                "hair must appear in the captured image"
            );
        }
    }
    if reference_only {
        return;
    }
    let topology_probe =
        std::env::var("CDMW_HAIR_PROBE_OPERATION").ok().as_deref() == Some("cut_delete");
    if topology_probe && !generated {
        let groups = app.hair.state.as_ref().unwrap().groups.clone();
        for group in groups {
            let ids: HashSet<_> = app
                .hair
                .state
                .as_ref()
                .unwrap()
                .locks
                .iter()
                .filter(|l| l.part == group.part && l.kind == LockKind::Unresolved)
                .map(|l| l.id as usize)
                .collect();
            if ids.is_empty() {
                continue;
            }
            app.hair.selected = ids;
            app.hair.tool = Some(HairTool::Root);
            let state = app.hair.state.as_ref().unwrap();
            let root = state
                .scalp
                .triangles
                .iter()
                .map(|f| {
                    f.iter()
                        .map(|i| Vec3::from(state.scalp.positions[*i as usize]))
                        .sum::<Vec3>()
                        / 3.0
                })
                .max_by(|a, b| a.y.total_cmp(&b.y))
                .unwrap();
            let point = app.camera.project(root, rect).unwrap().screen;
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryPressed(point),
                rect,
                false,
                false,
                false,
            );
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryReleased(point),
                rect,
                false,
                false,
                false,
            );
            await_hair(&mut app);
        }
        if let Err(reason) = app.hair_motion_reason() {
            assert!(reason.contains("too wide for stable motion"), "{reason}");
        }
    }
    if topology_probe {
        let (point, id) = visible_lock(&app, rect);
        app.hair.tool = Some(HairTool::Cut);
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryPressed(point),
            rect,
            false,
            false,
            false,
        );
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryReleased(point),
            rect,
            false,
            false,
            false,
        );
        await_hair(&mut app);
        let (_, other) = visible_lock(&app, rect);
        app.hair.selected = HashSet::from([other as usize]);
        app.run_hair_action(HairAction::DeleteGuides);
        await_hair(&mut app);
        assert!(
            !app.hair
                .state
                .as_ref()
                .unwrap()
                .locks
                .iter()
                .any(|l| l.id == other)
        );
        if let Err(reason) = app.hair_motion_reason() {
            assert!(
                !generated && reason.contains("too wide for stable motion"),
                "Cut/deletion bindings failed for {id}: {reason}"
            );
        }
    }
    let bounds = app.hair.scene.as_ref().unwrap().frame.positions.clone();
    app.camera
        .frame_positions_in_viewport(bounds.iter().copied().map(Vec3::from), rect);
    let (point, id) = visible_lock(&app, rect);
    let mut picking = vec![];
    for _ in 0..120 {
        let stamp = Instant::now();
        assert!(app.lock_at(point, rect).is_some());
        picking.push(stamp.elapsed().as_secs_f64() * 1000.0);
    }
    app.hair.tool = Some(HairTool::Move);
    app.hair.selected = HashSet::from([id as usize]);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    let mut grooming = vec![];
    for i in 1..=120 {
        let stamp = Instant::now();
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryMoved(point + Vec2::new(i as f32 * 0.5, 0.0)),
            rect,
            false,
            false,
            false,
        );
        app.render_hair();
        grooming.push(stamp.elapsed().as_secs_f64() * 1000.0);
    }
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point + Vec2::new(60.0, 0.0)),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    let authored = app.hair.state.clone().unwrap();
    let final_doc = app
        .hair
        .preview
        .as_ref()
        .or(app.document.as_deref())
        .unwrap();
    let mut candidate = json!({"hair":authored,"submeshes":final_doc.lods[0].submeshes});
    for part in candidate["submeshes"].as_array_mut().unwrap() {
        part["source_vertices"] = part["source_vertex_indices"].clone();
    }
    std::fs::write(
        root.join("candidate.json"),
        serde_json::to_vec(&candidate).unwrap(),
    )
    .unwrap();
    let reason = app.hair_motion_reason().err();
    let kinds = app.hair.state.as_ref().unwrap().locks.iter().fold(
        std::collections::BTreeMap::<String, usize>::new(),
        |mut counts, l| {
            *counts.entry(format!("{:?}", l.kind)).or_default() += 1;
            counts
        },
    );
    let rest = app.hair.scene.as_ref().unwrap().frame.clone();
    let mut timings = vec![];
    let mut hair_motion = 0.0_f32;
    if reason.is_none() {
        app.hair.playing = true;
        app.hair.head_test = 3;
        let mut callback = |frame: &mut DrawSnapshot| {
            app.hair.last_tick = Instant::now() - std::time::Duration::from_secs_f64(1.0 / 60.0);
            app.render_hair();
            assert!(app.hair.playing, "{}", app.hair.feedback);
            *frame = app.hair.scene.as_ref().unwrap().frame.clone();
            hair_motion = hair_motion.max(
                frame.positions[..app.hair.scene.as_ref().unwrap().reference_start]
                    .iter()
                    .zip(&rest.positions)
                    .map(|(a, b)| Vec3::from(*a).distance(Vec3::from(*b)))
                    .fold(0.0_f32, f32::max),
            );
            Ok(())
        };
        let textured = root.join("motion.bmp");
        let base = root.join("motion-base.bmp");
        let ids = root.join("motion-ids.bmp");
        let (_, frames) = pollster::block_on(run_headless_motion_capture(
            &rest,
            &textures,
            &factors,
            HeadlessMaterialCaptureRequest {
                options: HeadlessMaterialCaptureOptions {
                    width: 1920,
                    height: 1080,
                    ..Default::default()
                },
                output: HeadlessMaterialCaptureOutput {
                    textured_bmp: &textured,
                    base_color_bmp: &base,
                    part_id_bmp: &ids,
                    normal_map: None,
                    material_response: None,
                    layer_mask: None,
                },
            },
            180,
            &mut callback,
        ))
        .unwrap();
        timings = frames;
        assert!(hair_motion > 0.005);
        assert_eq!(app.hair.state.as_ref().unwrap(), &authored);
    }
    fn p95(mut values: Vec<f64>) -> f64 {
        if values.is_empty() {
            return 0.0;
        }
        values.sort_by(f64::total_cmp);
        values[(values.len() * 95 / 100).min(values.len() - 1)]
    }
    let mean = timings.iter().map(|v| v[1]).sum::<f64>() / timings.len().max(1) as f64;
    let mut contacts = vec![];
    if reason.is_none() {
        let surface = hair::surface::SurfaceIndex::new(
            &authored.scalp.positions,
            &authored
                .scalp
                .triangles
                .iter()
                .flatten()
                .copied()
                .collect::<Vec<_>>(),
        );
        let indices: Vec<_> = authored.scalp.triangles.iter().flatten().copied().collect();
        for movement in 0..6 {
            app.run_hair_action(HairAction::Reset);
            app.hair.head_test = movement;
            app.hair.playing = true;
            for _ in 0..120 {
                app.hair.last_tick =
                    Instant::now() - std::time::Duration::from_secs_f64(1.0 / 60.0);
                app.render_hair();
            }
            app.hair.playing = false;
            let scene = app.hair.scene.as_ref().unwrap();
            let sim = app.hair.simulation.as_ref().unwrap();
            let mut penetration = 0.0_f32;
            for binding in &authored.bindings {
                if binding.segment == 0 && binding.t == 0.0 {
                    continue;
                }
                let first = scene.parts.iter().find(|p| p.0 == binding.part).unwrap().1;
                let world = Vec3::from(scene.frame.positions[first + binding.vertex as usize]);
                let local =
                    sim.pivot + app.hair.rotation.inverse() * (world - sim.pivot - sim.translation);
                penetration = penetration.max(
                    surface
                        .contact(&authored.scalp.positions, &indices, local, 0.0)
                        .distance(local),
                );
            }
            let textured = root.join(format!("movement-{movement}.bmp"));
            let base = root.join(format!("movement-{movement}-base.bmp"));
            let ids = root.join(format!("movement-{movement}-ids.bmp"));
            pollster::block_on(run_headless_material_capture(
                &scene.frame,
                &textures,
                &factors,
                HeadlessMaterialCaptureOptions {
                    width: 1920,
                    height: 1080,
                    ..Default::default()
                },
                HeadlessMaterialCaptureOutput {
                    textured_bmp: &textured,
                    base_color_bmp: &base,
                    part_id_bmp: &ids,
                    normal_map: None,
                    material_response: None,
                    layer_mask: None,
                },
            ))
            .unwrap();
            let paused = scene.frame.positions.clone();
            app.render_hair();
            assert_eq!(paused, app.hair.scene.as_ref().unwrap().frame.positions);
            assert_eq!(app.hair.state.as_ref().unwrap(), &authored);
            app.run_hair_action(HairAction::Reset);
            app.render_hair();
            let reset = app.hair.scene.as_ref().unwrap().frame.positions.clone();
            app.run_hair_action(HairAction::Reset);
            app.render_hair();
            assert_eq!(reset, app.hair.scene.as_ref().unwrap().frame.positions);
            contacts.push(json!({"movement":movement,"max_card_penetration_m":penetration,"pause_reset":true,"transient":true}));
        }
        std::fs::write(
            root.join("motion-contacts.json"),
            serde_json::to_vec_pretty(&contacts).unwrap(),
        )
        .unwrap();
    }
    let report = json!({"proof":"production pointer dispatcher and draw snapshots; DX12 offscreen capture; desktop presentation unmeasured",
        "guides":authored.guides.len(),"hair_vertices":rest.positions.len()-app.hair.state.as_ref().unwrap().scalp.positions.len()-app.hair.state.as_ref().unwrap().references.iter().map(|r|r.positions.len()).sum::<usize>(),
        "locks":kinds,"preparation_ms":preparation_ms,"selection_cpu_p95_ms":p95(picking),"input_to_draw_snapshot_p95_ms":p95(grooming),
        "offscreen_frame_ms":mean,"offscreen_fps":if mean>0.0{1000.0/mean}else{0.0},"hair_motion_distance":hair_motion,"motion_blocker":reason,
        "material_overrides":false,"explicit_root_correction":topology_probe&&!generated,"cut_delete":topology_probe,"game_verified":false});
    std::fs::write(
        root.join("benchmark.json"),
        serde_json::to_vec_pretty(&report).unwrap(),
    )
    .unwrap();
    println!("{report}");
    if generated {
        assert!(reason.is_none());
        assert!(mean <= 1000.0 / 30.0, "offscreen frame budget exceeded");
        assert!(
            contacts
                .iter()
                .all(|v| v["max_card_penetration_m"].as_f64().unwrap() <= 0.002),
            "Visible card penetration: {contacts:?}"
        );
    }
}

#[test]
#[ignore = "requires an authorized real hairstyle state and temporary evidence directory"]
fn hair_production_settle_regression() {
    let input = std::env::var("CDMW_HAIR_PROBE_INPUT").unwrap();
    let root = std::path::PathBuf::from(std::env::var("CDMW_HAIR_PROBE_OUTPUT").unwrap());
    std::fs::create_dir_all(&root).unwrap();
    let state: HairState = serde_json::from_slice(&std::fs::read(input).unwrap()).unwrap();
    let (min, max) = hair_bounds(&state);
    let mut cases = vec![];
    for extra in [0.0, 0.0001, 0.0005] {
        for movement in 0..6 {
            let mut simulation = Simulation::new(&state).unwrap();
            for frame in 0..120 {
                let pose = simulation
                    .advance_test(
                        1.0 / 60.0 + extra,
                        hair::MotionSettings::default(),
                        &state.collisions,
                        movement,
                        max.y - min.y,
                    )
                    .unwrap();
                simulation
                    .settled_state(&state, pose.head)
                    .unwrap_or_else(|e| {
                        panic!("Settling movement {movement}, frame {frame}, jitter {extra}: {e}")
                    });
            }
            cases.push(json!({"movement":movement,"frame_jitter_seconds":extra,"valid_settled_frames":120}));
        }
    }
    std::fs::write(
        root.join("settle-regression.json"),
        serde_json::to_vec_pretty(&cases).unwrap(),
    )
    .unwrap();
}

#[test]
#[ignore = "requires a real prepared hair candidate and a temporary evidence directory"]
fn hair_production_contact_regression() {
    let input = std::env::var("CDMW_HAIR_PROBE_INPUT").unwrap();
    let root = std::path::PathBuf::from(std::env::var("CDMW_HAIR_PROBE_OUTPUT").unwrap());
    std::fs::create_dir_all(&root).unwrap();
    let candidate: Value = serde_json::from_slice(&std::fs::read(input).unwrap()).unwrap();
    let state: HairState = serde_json::from_value(candidate["hair"].clone()).unwrap();
    let (min, max) = hair_bounds(&state);
    let indices: Vec<_> = state.scalp.triangles.iter().flatten().copied().collect();
    let surface = hair::surface::SurfaceIndex::new(&state.scalp.positions, &indices);
    let parts: Vec<(u32, Vec<[f32; 3]>)> = candidate["submeshes"]
        .as_array()
        .unwrap()
        .iter()
        .enumerate()
        .map(|(i, part)| {
            (
                i as u32,
                serde_json::from_value(part["positions"].clone()).unwrap(),
            )
        })
        .collect();
    let mut report = vec![];
    for movement in 0..6 {
        let mut simulation = Simulation::new(&state).unwrap();
        let mut worst = 0.0_f32;
        let mut detail = Value::Null;
        let mut elapsed = 0.0;
        for frame in 0..120 {
            let start = Instant::now();
            let pose = simulation
                .advance_test(
                    1.0 / 60.0,
                    hair::MotionSettings::default(),
                    &state.collisions,
                    movement,
                    max.y - min.y,
                )
                .unwrap();
            elapsed += start.elapsed().as_secs_f64();
            if frame % 10 != 9 {
                continue;
            }
            for (part, rest) in &parts {
                let mut positions = rest.clone();
                hair::deform(&state.bindings, &simulation.points, *part, &mut positions).unwrap();
                for binding in state
                    .bindings
                    .iter()
                    .filter(|b| b.part == *part && !(b.segment == 0 && b.t == 0.0))
                {
                    let local = simulation.pivot
                        + pose.head.inverse()
                            * (Vec3::from(positions[binding.vertex as usize])
                                - simulation.pivot
                                - simulation.translation);
                    let penetration = surface
                        .contact(&state.scalp.positions, &indices, local, 0.0)
                        .distance(local);
                    if penetration > worst {
                        worst = penetration;
                        detail = json!({"frame":frame,"binding":binding,"point":local.to_array(),"guide":simulation.points[binding.guide as usize]});
                    }
                }
            }
        }
        report.push(json!({"movement":movement,"max_card_penetration_m":worst,"simulation_frame_ms":elapsed*1000.0/120.0,"worst":detail}));
    }
    std::fs::write(
        root.join("contact-regression.json"),
        serde_json::to_vec_pretty(&report).unwrap(),
    )
    .unwrap();
    println!("{}", serde_json::to_string(&report).unwrap());
    assert!(
        report
            .iter()
            .all(|v| v["max_card_penetration_m"].as_f64().unwrap() <= 0.002)
    );
}

pub(crate) fn ready_hair_app() -> (LabApplication, egui::Rect) {
    let (state, document) = drawn_fixture();
    let result = prepare(
        state,
        document,
        "Draw".into(),
        Preparation::Generate,
        &AtomicBool::new(false),
    )
    .unwrap();
    let mut app = LabApplication::new(None, None);
    app.document = Some(Arc::new(result.document.clone()));
    app.cdmw_state = json!({"hair":{"available":true,"materials_ready":true},"replacement":{"comparison":"edit"}});
    app.hydrate_hair(Some(result.state));
    app.hair.pending_setup = false;
    let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1920.0, 1080.0));
    app.viewport_rect = Some(rect);
    app.camera.frame_positions_in_viewport(
        result.document.lods[0].submeshes[0]
            .positions
            .iter()
            .copied()
            .map(Vec3::from),
        rect,
    );
    app.render_hair();
    (app, rect)
}

#[test]
fn hair_toolbar_selection_and_unchanged_host_state_preserve_generated_geometry() {
    for existing in [false, true] {
        let (mut app, _) = ready_hair_app();
        if existing {
            app.hair.state.as_mut().unwrap().groups[0].mode = GroupMode::Existing;
        }
        let before = app.hair.state.clone();
        let authored = app.document.as_deref().cloned().unwrap();
        app.hair.preview = Some(authored.clone());
        // The generic document is the retained template until a full host mesh
        // update arrives. Selection-only notifications do not carry that mesh.
        app.document = Some(Arc::new(fixture().1));
        let generation = app.hair.generation;
        app.handle_actions(vec![UiAction::SelectAllVertices]);
        assert_eq!(
            app.hair.selected.len(),
            before.as_ref().unwrap().locks.len()
        );
        app.handle_actions(vec![UiAction::InvertSelection(SelectionDomain::Vertex)]);
        assert!(app.hair.selected.is_empty());
        app.handle_actions(vec![UiAction::SelectAllFaces, UiAction::ClearSelection]);
        assert!(app.hair.selected.is_empty());
        app.hydrate_hair(before.clone());
        assert_eq!(app.hair.state, before);
        assert_eq!(app.hair.preview, Some(authored));
        assert_eq!(app.hair.generation, generation);
        assert!(!app.hair.preparing() && !app.cdmw_busy());
    }
}

#[test]
fn hair_long_draw_keeps_tip_at_pointer_and_balanced_segments() {
    let (mut app, rect) = ready_hair_app();
    app.run_hair_action(HairAction::Empty);
    await_hair(&mut app);
    app.camera
        .set_standard_view(crate::camera::StandardView::Top);
    app.camera.frame_positions_in_viewport(
        app.hair
            .state
            .as_ref()
            .unwrap()
            .scalp
            .positions
            .iter()
            .copied()
            .map(Vec3::from),
        rect,
    );
    app.hair.tool = Some(HairTool::Guide);
    let start = app
        .camera
        .project(Vec3::new(-0.1, 0.2, 0.0), rect)
        .unwrap()
        .screen;
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(start),
        rect,
        false,
        false,
        false,
    );
    let mut tip = start;
    for i in 1..=480 {
        tip = start + Vec2::new(i as f32 * 2.0, (i as f32 * 0.01).sin() * 50.0);
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryMoved(tip),
            rect,
            false,
            false,
            false,
        );
    }
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(tip),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    let state = app.hair.state.as_ref().unwrap();
    let guide = &state.guides[0];
    // A long stroke keeps detail, but fewer points than the old fixed 64 so
    // drawn locks do not exhaust the PAC part's vertex budget.
    assert!(
        (32..hair::MAX_POINTS).contains(&guide.points.len()),
        "{}",
        guide.points.len()
    );
    assert!(Vec3::from(guide.points[0]).distance(state.scalp.point(&guide.root).unwrap()) < 1e-6);
    let projected_tip = app
        .camera
        .project(Vec3::from(*guide.points.last().unwrap()), rect)
        .unwrap()
        .screen;
    assert!(
        projected_tip.distance(tip) < 2.0,
        "tip drifted from pointer: {projected_tip:?} / {tip:?}"
    );
    let lengths: Vec<_> = guide
        .points
        .windows(2)
        .map(|p| Vec3::from(p[0]).distance(Vec3::from(p[1])))
        .collect();
    let mean = lengths.iter().sum::<f32>() / lengths.len() as f32;
    assert!(lengths.iter().all(|length| *length < mean * 3.0));
    assert_eq!(state.locks.len(), 1);
}

#[test]
fn hair_draw_uses_current_width_and_cards_without_changing_existing_locks() {
    let (mut app, rect) = ready_hair_app();
    app.camera
        .set_standard_view(crate::camera::StandardView::Top);
    app.camera.frame_positions_in_viewport(
        app.hair
            .state
            .as_ref()
            .unwrap()
            .scalp
            .positions
            .iter()
            .copied()
            .map(Vec3::from),
        rect,
    );
    let before = app.hair.state.as_ref().unwrap().locks.clone();
    let width = app.hair.state.as_ref().unwrap().groups[0].width;
    app.hair.width = width * 0.4;
    app.hair.density = 2;
    app.hair.tool = Some(HairTool::Guide);
    let start = app
        .camera
        .project(Vec3::new(-0.12, 0.2, -0.1), rect)
        .unwrap()
        .screen;
    let end = start + Vec2::new(50.0, 20.0);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(start),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryMoved(end),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(end),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    let state = app.hair.state.as_ref().unwrap();
    assert_eq!(state.locks.len(), before.len() + 1, "{}", app.hair.feedback);
    let drawn = state.locks.last().unwrap();
    assert_eq!(drawn.cards, 2);
    assert!((drawn.width_scale - 0.4).abs() < 1e-6);
    for old in before {
        let now = state.locks.iter().find(|l| l.id == old.id).unwrap();
        assert_eq!((now.cards, now.width_scale), (old.cards, old.width_scale));
    }
}

#[test]
fn hair_local_erase_retains_connected_shell_and_hidden_faces_and_can_cancel() {
    for cancel in [false, true] {
        let (mut state, mut document) = fixture();
        state.groups[0].mode = GroupMode::Existing;
        let part = &mut document.lods[0].submeshes[0];
        part.positions.clear();
        part.indices.clear();
        for z in [0.1, -0.1] {
            let first = part.positions.len() as u32;
            for y in 0..9 {
                for x in 0..9 {
                    part.positions.push([x as f32 * 0.02, y as f32 * 0.02, z]);
                }
            }
            for y in 0..8 {
                for x in 0..8 {
                    let i = first + y * 9 + x;
                    part.indices.extend([i, i + 1, i + 9, i + 1, i + 10, i + 9]);
                }
            }
        }
        part.normals = vec![[0.0, 0.0, 1.0]; part.positions.len()];
        part.uvs = vec![[0.0; 2]; part.positions.len()];
        part.source_vertex_indices = (0..part.positions.len() as i32).collect();
        state.locks.push(locks::HairLock {
            id: 1,
            part: 0,
            guide: None,
            vertices: (0..part.positions.len() as u32).collect(),
            kind: LockKind::Unresolved,
            mirrored: None,
            width_scale: 1.0,
            cards: 0,
            uv_rect: None,
        });
        state.next_lock_id = 2;
        state.prepared_parts = vec![0];
        let original = part.clone();
        let mut app = LabApplication::new(None, None);
        app.document = Some(Arc::new(document.clone()));
        app.cdmw_state = json!({"hair":{"available":true,"materials_ready":true}});
        let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1200.0, 800.0));
        app.viewport_rect = Some(rect);
        app.hydrate_hair(Some(state));
        app.hair.pending_setup = false;
        app.hair.show_reference = false;
        app.camera
            .set_standard_view(crate::camera::StandardView::Front);
        app.camera
            .frame_positions_in_viewport(original.positions.iter().copied().map(Vec3::from), rect);
        app.render_hair();
        app.hair.tool = Some(HairTool::Erase);
        app.hair.radius = 12.0;
        let point = app
            .camera
            .project(Vec3::new(0.047, 0.047, 0.1), rect)
            .unwrap()
            .screen;
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryPressed(point),
            rect,
            false,
            false,
            false,
        );
        assert!(!app.hair.erased_faces.is_empty(), "{}", app.hair.feedback);
        assert!(
            app.hair.selected.is_empty(),
            "A local erase must not delete the shell's lock"
        );
        if cancel {
            assert!(app.cancel_hair_stroke());
            assert!(app.hair.erased_faces.is_empty());
            assert_eq!(app.document.as_deref().unwrap(), &document);
        } else {
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryReleased(point),
                rect,
                false,
                false,
                false,
            );
            await_hair(&mut app);
            let part = &app.hair.preview.as_ref().unwrap().lods[0].submeshes[0];
            assert!(part.indices.len() < original.indices.len());
            assert!(part.indices.len() > original.indices.len() * 9 / 10);
            assert_eq!(
                part.indices
                    .chunks_exact(3)
                    .filter(|f| f.iter().all(|v| part.positions[*v as usize][2] > 0.0))
                    .count(),
                128
            );
            assert_eq!(app.hair.state.as_ref().unwrap().locks.len(), 1);
            for (i, source) in part.source_vertex_indices.iter().enumerate() {
                assert_eq!(part.positions[i], original.positions[*source as usize]);
                assert_eq!(part.uvs[i], original.uvs[*source as usize]);
            }
        }
    }
}

fn visible_lock(app: &LabApplication, rect: egui::Rect) -> (Vec2, u64) {
    let scene = app.hair.scene.as_ref().unwrap();
    for face in scene.frame.indices.chunks_exact(3).step_by(17) {
        let position = face
            .iter()
            .map(|i| Vec3::from(scene.frame.positions[*i as usize]))
            .sum::<Vec3>()
            / 3.0;
        if let Some(p) = app.camera.project(position, rect)
            && let Some((id, _, _)) = app.lock_at(p.screen, rect)
            && app
                .hair
                .state
                .as_ref()
                .is_some_and(|s| s.locks.iter().any(|l| l.id == id && l.guide.is_some()))
        {
            return (p.screen, id);
        }
    }
    panic!("No visible selectable hair lock");
}

fn await_hair(app: &mut LabApplication) {
    let deadline = Instant::now() + std::time::Duration::from_secs(10);
    while app.hair.job.is_some() || !app.hair.queued.is_empty() {
        assert!(Instant::now() < deadline, "Hair preparation timed out");
        std::thread::sleep(std::time::Duration::from_millis(1));
        app.poll_hair();
    }
    app.render_hair();
}

fn await_hair_host(app: &mut LabApplication) {
    let deadline = Instant::now() + std::time::Duration::from_secs(120);
    loop {
        app.poll_cdmw();
        app.poll_hair();
        assert!(!app.cdmw_exit_requested, "{}", app.status);
        if !app.hair.preparing() && !app.cdmw_busy() {
            break;
        }
        assert!(
            Instant::now() < deadline,
            "Host acknowledgement timed out: {} / {}",
            app.status,
            app.hair.feedback
        );
        std::thread::sleep(std::time::Duration::from_millis(5));
    }
    assert!(!app.status.contains("rejected"), "{}", app.status);
    app.render_hair();
}

fn capture_hair_workflow_step(
    app: &LabApplication,
    input: &Value,
    root: &std::path::Path,
    name: &str,
) {
    capture_hair_workflow_view(app, input, root, name, 180.0);
}

fn capture_hair_workflow_view(
    app: &LabApplication,
    input: &Value,
    root: &std::path::Path,
    name: &str,
    yaw: f32,
) {
    capture_hair_workflow_camera(app, input, root, name, yaw, 0.0);
}

fn capture_hair_workflow_camera(
    app: &LabApplication,
    input: &Value,
    root: &std::path::Path,
    name: &str,
    yaw: f32,
    pitch: f32,
) {
    if std::env::var_os("CDMW_HAIR_PROBE_CAPTURE_STEPS").is_none() {
        return;
    }
    let package = PathBuf::from(input["session_root"].as_str().unwrap());
    let material: Value = serde_json::from_slice(
        &std::fs::read(
            package.join(
                input["host"]["archive_refit_materials"]["file"]["path"]
                    .as_str()
                    .unwrap(),
            ),
        )
        .unwrap(),
    )
    .unwrap();
    let rows = material["textures"].as_array().unwrap();
    let bytes: Vec<_> = rows
        .iter()
        .map(|r| std::fs::read(package.join(r["file"]["path"].as_str().unwrap())).unwrap())
        .collect();
    let ownership: Vec<Vec<Vec<u32>>> = rows
        .iter()
        .map(|r| serde_json::from_value(r["material_indices_by_lod"].clone()).unwrap())
        .collect();
    let textures: Vec<_> = rows
        .iter()
        .enumerate()
        .map(|(i, r)| HeadlessMaterialTexture {
            bytes: &bytes[i],
            role: serde_json::from_value(r["role"].clone()).unwrap(),
            material_indices_by_lod: &ownership[i],
        })
        .collect();
    let presentations: Vec<SessionMaterialPresentation> =
        serde_json::from_value(material["material_presentations"].clone()).unwrap();
    let factor_owners: Vec<_> = presentations
        .iter()
        .map(|p| cdmw_material_ownership(p, 1))
        .collect();
    let factors: Vec<_> = presentations
        .iter()
        .zip(&factor_owners)
        .map(|(p, o)| HeadlessMaterialFactors {
            factors: cdmw_material_preview_factors(p),
            material_indices_by_lod: o,
        })
        .collect();
    assert!(
        !textures.is_empty() && !factors.is_empty(),
        "materials must come from the real loader"
    );
    let textured = root.join(format!("tool-{name}.bmp"));
    let base = root.join(format!("tool-{name}-base.bmp"));
    let ids = root.join(format!("tool-{name}-ids.bmp"));
    let report = pollster::block_on(run_headless_material_capture(
        &app.hair.scene.as_ref().unwrap().frame,
        &textures,
        &factors,
        HeadlessMaterialCaptureOptions {
            width: 1280,
            height: 900,
            camera: Some(HeadlessMaterialCaptureCamera {
                yaw_degrees: yaw,
                pitch_degrees: pitch,
            }),
            ..Default::default()
        },
        HeadlessMaterialCaptureOutput {
            textured_bmp: &textured,
            base_color_bmp: &base,
            part_id_bmp: &ids,
            normal_map: None,
            material_response: None,
            layer_mask: None,
        },
    ))
    .unwrap();
    assert!(report.textured.non_background_pixels > 1000);
    if app.hair.scene.as_ref().unwrap().reference_start > 0 {
        assert!(report.dds_textures_uploaded > 0);
    }
}

#[test]
#[ignore = "requires authorized installed assets and the Python production host"]
fn hair_production_workflow_matrix() {
    let input: Value = serde_json::from_slice(
        &std::fs::read(std::env::var("CDMW_HAIR_PROBE_INPUT").unwrap()).unwrap(),
    )
    .unwrap();
    let mailbox = PathBuf::from(std::env::var("CDMW_HAIR_PROBE_MAILBOX").unwrap());
    let state: HairState = serde_json::from_value(input["hair"].clone()).unwrap();
    let generated = state.groups.iter().any(|g| g.mode == GroupMode::Generated);
    let long_draw = std::env::var_os("CDMW_HAIR_PROBE_LONG_DRAW").is_some();
    let shape_draw = std::env::var_os("CDMW_HAIR_PROBE_SHAPES").is_some();
    let mut app = LabApplication::new(None, None);
    app.cdmw_state = input["host"].clone();
    app.install_cdmw_document(serde_json::from_value(input["document"].clone()).unwrap())
        .unwrap();
    let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1280.0, 900.0));
    app.viewport_rect = Some(rect);
    app.hydrate_hair(Some(state));
    app.hair.pending_setup = false;
    app.cdmw_bridge = Some(crate::cdmw_session::CdmwBridge::for_hair_probe(
        PathBuf::from(input["session_root"].as_str().unwrap()),
        input["session_id"].as_str().unwrap(),
        input["host"]["base_revision"].as_u64().unwrap(),
        mailbox.clone(),
    ));
    app.render_hair();
    let mut results = vec![];
    if generated {
        app.hair.start_empty_requested = true;
        app.poll_hair();
    } else {
        app.run_hair_action(HairAction::Prepare);
    }
    await_hair_host(&mut app);
    if generated {
        let state = app.hair.state.as_ref().unwrap();
        assert!(state.guides.is_empty());
        assert_eq!(app.hair.tool, Some(HairTool::Guide));
        for group in state
            .groups
            .iter()
            .filter(|g| g.mode == GroupMode::Generated)
        {
            assert!(
                app.hair
                    .preview
                    .as_ref()
                    .or(app.document.as_deref())
                    .unwrap()
                    .lods[0]
                    .submeshes[group.part as usize]
                    .positions
                    .is_empty()
            );
        }
    }
    results.push(json!({"tool":"setup","revision":app.hair.state.as_ref().unwrap().revision,"blank_start":generated}));
    capture_hair_workflow_step(&app, &input, &mailbox, "setup");
    if generated {
        for stroke in 0..if shape_draw { 4 } else { 2 } {
            app.camera.set_standard_view(if long_draw {
                crate::camera::StandardView::Front
            } else {
                crate::camera::StandardView::Top
            });
            let scalp = &app.hair.state.as_ref().unwrap().scalp;
            app.camera
                .frame_positions_in_viewport(scalp.positions.iter().copied().map(Vec3::from), rect);
            let root = scalp
                .triangles
                .iter()
                .map(|face| {
                    face.iter()
                        .map(|i| Vec3::from(scalp.positions[*i as usize]))
                        .sum::<Vec3>()
                        / 3.0
                })
                .max_by(|a, b| a.y.total_cmp(&b.y))
                .unwrap();
            let point =
                app.camera.project(root, rect).unwrap().screen + Vec2::X * stroke as f32 * 12.0;
            app.hair.tool = Some(HairTool::Guide);
            app.hair.symmetry = stroke == 1;
            if shape_draw {
                app.hair.draw_shape = [
                    DrawShape::Straight,
                    DrawShape::Arc,
                    DrawShape::Circle,
                    DrawShape::Freehand,
                ][stroke];
                app.hair.draw_follow_scalp = app.hair.draw_shape == DrawShape::Freehand;
            }
            let count = app.hair.state.as_ref().unwrap().locks.len();
            let point = point
                + if long_draw {
                    Vec2::new(60.0, 65.0)
                } else {
                    Vec2::ZERO
                };
            let steps = if long_draw { 240 } else { 1 };
            let path: Vec<_> = (1..=steps)
                .map(|i| {
                    let t = i as f32 / steps as f32;
                    point
                        + if long_draw {
                            Vec2::new(90.0 * (t * 4.0).sin(), 600.0 * t)
                        } else {
                            Vec2::new(25.0, 40.0) * if shape_draw { 4.0 * t } else { 1.0 }
                        }
                })
                .collect();
            for (step, event) in std::iter::once(ViewportPointerEvent::PrimaryPressed(point))
                .chain(path.iter().copied().map(ViewportPointerEvent::PrimaryMoved))
                .chain(std::iter::once(ViewportPointerEvent::PrimaryReleased(
                    *path.last().unwrap(),
                )))
                .enumerate()
            {
                app.dispatch_hair_pointer(event, rect, false, false, false);
                if long_draw && step > 0 && step <= steps && step % 80 == 0 {
                    app.render_hair();
                    capture_hair_workflow_step(
                        &app,
                        &input,
                        &mailbox,
                        &format!("stroke-{}-{step}", stroke + 1),
                    );
                }
            }
            await_hair_host(&mut app);
            assert!(
                app.hair.state.as_ref().unwrap().locks.len() > count,
                "Draw {stroke}: {}",
                app.hair.feedback
            );
            capture_hair_workflow_step(&app, &input, &mailbox, &format!("draw-{}", stroke + 1));
            if !long_draw {
                capture_hair_workflow_camera(
                    &app,
                    &input,
                    &mailbox,
                    &format!("draw-{}-top", stroke + 1),
                    0.0,
                    -89.0,
                );
            }
            results.push(json!({"tool":format!("Draw {}",stroke+1),"symmetry":stroke==1,"geometry_changed":true,"acknowledged":true}));
            if long_draw {
                std::fs::write(
                    mailbox.join(format!("long-draw-{}.json", stroke + 1)),
                    serde_json::to_vec(&app.hair.state).unwrap(),
                )
                .unwrap();
                let hair = app.hair.state.clone();
                let frame = app.hair.scene.as_ref().unwrap().frame.positions.clone();
                app.handle_actions(vec![UiAction::ClearSelection]);
                await_hair_host(&mut app);
                capture_hair_workflow_step(
                    &app,
                    &input,
                    &mailbox,
                    &format!("clear-{}", stroke + 1),
                );
                assert!(
                    app.hair.selected.is_empty(),
                    "Clear Selection did not clear hair locks"
                );
                assert_eq!(app.hair.state, hair);
                assert_eq!(app.hair.scene.as_ref().unwrap().frame.positions, frame);
                // Also exercise a generic host notification without a changed
                // hair document, which previously discarded the generated view.
                app.submit_cdmw_command(
                    "select",
                    json!({"selection": {}, "operation": "replace"}),
                    "Selection refresh",
                );
                await_hair_host(&mut app);
                assert_eq!(app.hair.scene.as_ref().unwrap().frame.positions, frame);
                for guide in &app.hair.state.as_ref().unwrap().guides {
                    let lengths: Vec<_> = guide
                        .points
                        .windows(2)
                        .map(|p| Vec3::from(p[0]).distance(Vec3::from(p[1])))
                        .collect();
                    let mean = lengths.iter().sum::<f32>() / lengths.len() as f32;
                    assert!(
                        lengths.iter().all(|length| *length < mean * 3.0),
                        "long stroke collapsed into an oversized segment"
                    );
                }
                results.push(json!({"tool":"Clear Selection and host refresh","selection_only":true,"geometry_unchanged":true,"pointer_samples":steps}));
            }
        }
    } else {
        let unresolved = app
            .hair
            .state
            .as_ref()
            .unwrap()
            .locks
            .iter()
            .filter(|l| l.kind == LockKind::Unresolved)
            .count();
        if unresolved > 0 {
            assert!(app.hair_motion_reason().is_err());
            results.push(
                json!({"tool":"existing preparation","unresolved":unresolved,"motion_gated":true}),
            );
        }
        app.camera
            .set_standard_view(crate::camera::StandardView::Top);
        let groups = app.hair.state.as_ref().unwrap().groups.clone();
        for group in groups {
            let ids: HashSet<_> = app
                .hair
                .state
                .as_ref()
                .unwrap()
                .locks
                .iter()
                .filter(|l| l.part == group.part && l.kind == LockKind::Unresolved)
                .map(|l| l.id as usize)
                .collect();
            if ids.is_empty() {
                continue;
            }
            app.hair.selected = ids.clone();
            app.run_hair_action(HairAction::Rigid);
            await_hair_host(&mut app);
            app.submit_cdmw_command("undo", json!({}), "Undo rigid attachment");
            await_hair_host(&mut app);
            app.hair.selected = ids;
            app.hair.group = group.id;
            app.hair.tool = Some(HairTool::Root);
            let scalp = &app.hair.state.as_ref().unwrap().scalp;
            app.camera
                .frame_positions_in_viewport(scalp.positions.iter().copied().map(Vec3::from), rect);
            let root = scalp
                .triangles
                .iter()
                .map(|f| {
                    f.iter()
                        .map(|i| Vec3::from(scalp.positions[*i as usize]))
                        .sum::<Vec3>()
                        / 3.0
                })
                .max_by(|a, b| a.y.total_cmp(&b.y))
                .unwrap();
            let point = app.camera.project(root, rect).unwrap().screen;
            for event in [
                ViewportPointerEvent::PrimaryPressed(point),
                ViewportPointerEvent::PrimaryReleased(point),
            ] {
                app.dispatch_hair_pointer(event, rect, false, false, false);
            }
            await_hair_host(&mut app);
        }
        let motion_blocker = app.hair_motion_reason().err();
        if let Some(reason) = &motion_blocker {
            assert!(reason.contains("too wide for stable motion"), "{reason}");
        }
        results.push(json!({"tool":"root/group and rigid attachment","acknowledged":true,"motion_blocker":motion_blocker}));
    }
    capture_hair_workflow_step(&app, &input, &mailbox, "prepared");
    app.camera.set_standard_view(if generated && !long_draw {
        // Short crown strokes are visible from their drawing view; the
        // head can correctly occlude them from the front.
        crate::camera::StandardView::Top
    } else {
        crate::camera::StandardView::Front
    });
    app.camera.frame_positions_in_viewport(
        app.hair
            .scene
            .as_ref()
            .unwrap()
            .frame
            .positions
            .iter()
            .copied()
            .map(Vec3::from),
        rect,
    );
    let (point, id) = visible_lock(&app, rect);
    app.hair.tool = Some(HairTool::Select);
    let selection_state = app.hair.state.clone();
    for ctrl in [false, true, false] {
        for event in [
            ViewportPointerEvent::PrimaryPressed(point),
            ViewportPointerEvent::PrimaryReleased(point),
        ] {
            app.dispatch_hair_pointer(event, rect, ctrl, false, false);
        }
        assert_eq!(app.hair.selected.contains(&(id as usize)), !ctrl);
    }
    for event in [
        ViewportPointerEvent::PrimaryPressed(Vec2::splat(1.0)),
        ViewportPointerEvent::PrimaryMoved(Vec2::new(1278.0, 898.0)),
        ViewportPointerEvent::PrimaryReleased(Vec2::new(1278.0, 898.0)),
    ] {
        app.dispatch_hair_pointer(event, rect, false, false, false);
    }
    assert!(!app.hair.selected.is_empty());
    assert_eq!(app.hair.state, selection_state);
    results.push(json!({"tool":"Select, Ctrl-select, marquee","selection_only":true}));
    for tool in [
        HairTool::Lengthen,
        HairTool::Move,
        HairTool::Comb,
        HairTool::Smooth,
        HairTool::Curl,
        HairTool::Clump,
    ] {
        let (point, id) = visible_lock(&app, rect);
        app.hair.selected.clear();
        app.hair.tool = Some(tool);
        app.hair.radius = 100.0;
        let before = app.hair.state.clone().unwrap();
        let frame = app.hair.scene.as_ref().unwrap().frame.positions.clone();
        for event in [
            ViewportPointerEvent::PrimaryPressed(point),
            ViewportPointerEvent::PrimaryMoved(point + Vec2::new(8.0, 4.0)),
            ViewportPointerEvent::PrimaryReleased(point + Vec2::new(8.0, 4.0)),
        ] {
            app.dispatch_hair_pointer(event, rect, false, false, false);
        }
        await_hair_host(&mut app);
        assert_ne!(
            frame,
            app.hair.scene.as_ref().unwrap().frame.positions,
            "{tool:?}: {}",
            app.hair.feedback
        );
        let after = app.hair.state.clone().unwrap();
        assert!(
            after
                .guides
                .iter()
                .zip(&before.guides)
                .all(|(a, b)| a.points[0] == b.points[0])
        );
        capture_hair_workflow_step(&app, &input, &mailbox, &format!("{tool:?}"));
        results.push(json!({"tool":format!("{tool:?}"),"lock":id,"geometry_changed":true,"roots_fixed":true,"acknowledged":true}));
        if tool == HairTool::Lengthen || (shape_draw && tool == HairTool::Move) {
            app.submit_cdmw_command("undo", json!({}), "Undo");
            await_hair_host(&mut app);
            assert_eq!(app.hair.state.as_ref().unwrap().guides, before.guides);
            app.submit_cdmw_command("redo", json!({}), "Redo");
            await_hair_host(&mut app);
            assert_eq!(app.hair.state.as_ref().unwrap().guides, after.guides);
            if generated && (!shape_draw || tool == HairTool::Move) {
                results.push(json!({"tool":format!("{tool:?} Undo/Redo"),"acknowledged":true}));
                std::fs::write(
                    mailbox.join("tools.json"),
                    serde_json::to_vec_pretty(&results).unwrap(),
                )
                .unwrap();
                return;
            }
        }
    }
    for action in [HairAction::Settings, HairAction::DeleteGuides] {
        let (_, id) = visible_lock(&app, rect);
        app.hair.selected = HashSet::from([id as usize]);
        app.hair.width *= 1.2;
        app.hair.density = 3;
        let before = app.hair.scene.as_ref().unwrap().frame.positions.clone();
        app.run_hair_action(action.clone());
        await_hair_host(&mut app);
        assert_ne!(
            before,
            app.hair.scene.as_ref().unwrap().frame.positions,
            "{action:?}: {}",
            app.hair.feedback
        );
        capture_hair_workflow_step(&app, &input, &mailbox, &format!("{action:?}"));
        results.push(
            json!({"tool":format!("{action:?}"),"geometry_changed":true,"acknowledged":true}),
        );
    }
    for tool in [HairTool::Cut, HairTool::Erase] {
        let (point, _) = visible_lock(&app, rect);
        app.hair.tool = Some(tool);
        let before = app.hair.scene.as_ref().unwrap().frame.positions.clone();
        for event in [
            ViewportPointerEvent::PrimaryPressed(point),
            ViewportPointerEvent::PrimaryReleased(point),
        ] {
            app.dispatch_hair_pointer(event, rect, false, false, false);
        }
        await_hair_host(&mut app);
        assert_ne!(
            before,
            app.hair.scene.as_ref().unwrap().frame.positions,
            "{tool:?}: {}",
            app.hair.feedback
        );
        capture_hair_workflow_step(&app, &input, &mailbox, &format!("{tool:?}"));
        results
            .push(json!({"tool":format!("{tool:?}"),"geometry_changed":true,"acknowledged":true}));
    }
    if let Err(reason) = app.hair_motion_reason() {
        assert!(
            !generated && reason.contains("too wide for stable motion"),
            "{reason}"
        );
        let before = app.hair.state.clone();
        app.hair.playing = true;
        app.render_hair();
        assert!(!app.hair.playing);
        app.run_hair_action(HairAction::Settle);
        assert_eq!(app.hair.feedback, reason);
        assert_eq!(app.hair.state, before);
        assert!(!app.hair.preparing());
        results.push(
            json!({"tool":"Motion / settled shape","unavailable":reason,"state_unchanged":true}),
        );
    } else {
        app.hair.playing = true;
        for _ in 0..30 {
            app.hair.last_tick = Instant::now() - std::time::Duration::from_secs_f64(1.0 / 60.0);
            app.render_hair();
        }
        let before_settle = app.hair.state.as_ref().unwrap().guides.clone();
        std::fs::write(
            mailbox.join("before-settle.json"),
            serde_json::to_vec(app.hair.state.as_ref().unwrap()).unwrap(),
        )
        .unwrap();
        app.run_hair_action(HairAction::Settle);
        await_hair_host(&mut app);
        let settled = app.hair.state.as_ref().unwrap().guides.clone();
        assert!(
            settled != before_settle,
            "Settled shape was not published: {}",
            app.hair.feedback
        );
        app.submit_cdmw_command("undo", json!({}), "Undo settled shape");
        await_hair_host(&mut app);
        assert!(
            app.hair.state.as_ref().unwrap().guides == before_settle,
            "Undo did not restore the pre-settled guides"
        );
        app.submit_cdmw_command("redo", json!({}), "Redo settled shape");
        await_hair_host(&mut app);
        assert!(
            app.hair.state.as_ref().unwrap().guides == settled,
            "Redo did not restore the settled guides"
        );
        capture_hair_workflow_step(&app, &input, &mailbox, "settled");
        results.push(json!({"tool":"Settle and Undo/Redo","acknowledged":true}));
    }
    app.run_hair_action(HairAction::Convert);
    await_hair_host(&mut app);
    assert!(app.hair.state.as_ref().unwrap().converted);
    app.submit_cdmw_command("undo", json!({}), "Undo conversion");
    await_hair_host(&mut app);
    assert!(!app.hair.state.as_ref().unwrap().converted);
    results.push(json!({"tool":"Convert and Undo","acknowledged":true}));
    std::fs::write(
        mailbox.join("tools.json"),
        serde_json::to_vec_pretty(&results).unwrap(),
    )
    .unwrap();
}

#[test]
fn hair_production_dispatch_select_move_delete_and_restore() {
    let (mut app, rect) = ready_hair_app();
    let (point, id) = visible_lock(&app, rect);
    let before = app.hair.state.clone().unwrap();
    let original = app.document.as_deref().cloned().unwrap();
    app.hair.tool = Some(HairTool::Select);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point),
        rect,
        false,
        false,
        false,
    );
    assert_eq!(app.hair.selected, HashSet::from([id as usize]));
    assert_eq!(
        app.hair.state.as_ref().unwrap(),
        &before,
        "selection must not edit state"
    );
    assert!(!app.hair.preparing());
    app.hair.tool = Some(HairTool::Move);
    let old_frame = app.hair.scene.as_ref().unwrap().frame.positions.clone();
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryMoved(point + Vec2::new(48.0, -16.0)),
        rect,
        false,
        false,
        false,
    );
    app.render_hair();
    assert_ne!(
        old_frame,
        app.hair.scene.as_ref().unwrap().frame.positions,
        "the rendered hair must move during the drag"
    );
    let gi = before
        .locks
        .iter()
        .find(|l| l.id == id)
        .unwrap()
        .guide
        .unwrap() as usize;
    let stroke = app.hair.stroke.as_ref().unwrap();
    assert_eq!(stroke.guides[gi].points[0], before.guides[gi].points[0]);
    for (index, guide) in before.guides.iter().enumerate() {
        if index != gi {
            assert_eq!(&stroke.guides[index], guide);
        }
    }
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point + Vec2::new(48.0, -16.0)),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    assert_eq!(
        app.hair.state.as_ref().unwrap().revision,
        before.revision + 1,
        "one stroke is one edit"
    );
    assert_eq!(
        app.hair.preview.as_ref().unwrap().lods[0].submeshes[0].uvs,
        original.lods[0].submeshes[0].uvs
    );
    let saved_state = app.hair.state.clone().unwrap();
    let saved_doc = app.hair.preview.clone().unwrap();
    app.run_hair_action(HairAction::DeleteGuides);
    await_hair(&mut app);
    assert!(
        !app.hair
            .state
            .as_ref()
            .unwrap()
            .locks
            .iter()
            .any(|l| l.id == id)
    );
    assert!(
        app.hair.preview.as_ref().unwrap().lods[0].submeshes[0]
            .positions
            .len()
            < saved_doc.lods[0].submeshes[0].positions.len()
    );
    app.document = Some(Arc::new(saved_doc.clone()));
    app.hydrate_hair(Some(saved_state.clone()));
    app.render_hair();
    assert_eq!(
        app.hair.state.as_ref().unwrap(),
        &saved_state,
        "host Undo restores all hair state"
    );
    assert_eq!(app.document.as_deref().unwrap(), &saved_doc);
}

#[test]
fn hair_production_motion_deforms_hair_not_only_reference_and_reset_is_neutral() {
    let (mut app, _) = ready_hair_app();
    let before = app.hair.state.clone().unwrap();
    let original = app.document.as_deref().cloned().unwrap();
    let rest = app.hair.scene.as_ref().unwrap().frame.positions.clone();
    app.hair.playing = true;
    app.hair.head_test = 3;
    for _ in 0..60 {
        app.hair.last_tick = Instant::now() - std::time::Duration::from_secs_f64(1.0 / 60.0);
        app.render_hair();
    }
    assert!(app.hair.playing, "{}", app.hair.feedback);
    let scene = app.hair.scene.as_ref().unwrap();
    let hair_moved = scene.frame.positions[..scene.reference_start]
        .iter()
        .zip(&rest)
        .any(|(a, b)| Vec3::from(*a).distance(Vec3::from(*b)) > 0.005);
    assert!(hair_moved, "moving only the bust must fail");
    let sim = app.hair.simulation.as_ref().unwrap();
    let (min, max) = hair_bounds(&before);
    let pose = hair::PreviewPose::at(sim.pivot, (max.y - min.y).max(0.01), sim.elapsed as f32, 3);
    assert!(
        sim.points
            .iter()
            .zip(&before.guides)
            .any(|(g, rest)| Vec3::from(*g.last().unwrap())
                .distance(pose.head_point(Vec3::from(*rest.points.last().unwrap())))
                > 0.005),
        "strands must deform beyond rigid head motion"
    );
    assert_eq!(
        app.hair.state.as_ref().unwrap(),
        &before,
        "simulation must not change authored hair"
    );
    assert_eq!(app.document.as_deref().unwrap(), &original);
    app.run_hair_action(HairAction::Reset);
    app.render_hair();
    assert_eq!(app.hair.scene.as_ref().unwrap().frame.positions, rest);
    app.run_hair_action(HairAction::Settle);
    assert_eq!(app.hair.feedback, "Play motion first");
    assert_eq!(app.hair.state.as_ref().unwrap(), &before);
    assert!(!app.hair.preparing());
}

#[test]
fn hair_original_sections_are_preserved_without_missing_root_warnings() {
    let (mut state, mut document) = fixture();
    state.groups[0].mode = GroupMode::Existing;
    for point in &mut document.lods[0].submeshes[0].positions {
        point[1] -= 0.15;
    }
    let prepared = prepare(
        state,
        document.clone(),
        "Prepare existing hair".into(),
        Preparation::Analyze,
        &AtomicBool::new(false),
    )
    .unwrap();
    assert_eq!(
        prepared.document, document,
        "preparation must not reshape stock hair"
    );
    assert!(prepared.state.guides.is_empty());
    assert_eq!(prepared.state.locks.len(), 1);
    assert_eq!(prepared.state.locks[0].kind, LockKind::Unresolved);
    let mut app = LabApplication::new(None, None);
    app.document = Some(Arc::new(document.clone()));
    app.cdmw_state = json!({"hair":{"available":true,"materials_ready":true},"replacement":{"comparison":"edit"}});
    app.hydrate_hair(Some(prepared.state));
    app.hair.pending_setup = false;
    app.hair.show_reference = false;
    let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1200.0, 1500.0));
    app.viewport_rect = Some(rect);
    app.camera
        .set_standard_view(crate::camera::StandardView::Front);
    app.camera.frame_positions_in_viewport(
        document.lods[0].submeshes[0]
            .positions
            .iter()
            .copied()
            .map(Vec3::from),
        rect,
    );
    app.render_hair();
    let original = app.hair.scene.as_ref().unwrap().frame.positions.clone();
    let reason = app.hair_motion_reason().unwrap_err();
    assert!(reason.contains("Motion preview needs grooming guides"));
    assert!(reason.contains("original hair can still be exported"));
    app.hair.playing = true;
    app.render_hair();
    assert!(!app.hair.playing);
    assert_eq!(app.hair.scene.as_ref().unwrap().frame.positions, original);

    let ctx = egui::Context::default();
    let mut output = ctx.run_ui(
        egui::RawInput {
            screen_rect: Some(rect),
            ..Default::default()
        },
        |ui| {
            app.draw_hair_controls(ui, &mut vec![]);
        },
    );
    output.textures_delta.clear();
    let labels: Vec<_> = output
        .shapes
        .iter()
        .filter_map(|shape| match &shape.shape {
            egui::Shape::Text(text) => Some(text.galley.job.text.as_str()),
            _ => None,
        })
        .collect();
    assert!(
        labels
            .iter()
            .any(|text| text.contains("1 original sections have no grooming guides"))
    );
    // Export guidance is hover help on the unresolved-section label.
    assert!(
        !labels
            .iter()
            .any(|text| text.contains("need a root or rigid attachment"))
    );
    assert!(
        !labels
            .iter()
            .any(|text| text.contains("Mark selected scalp sections as rigid")),
        "preparation is collapsed initially"
    );
    for selected in [false, true] {
        if selected {
            app.hair.selected.insert(1);
        }
        let mut output = ctx.run_ui(
            egui::RawInput {
                screen_rect: Some(rect),
                ..Default::default()
            },
            |ui| {
                app.paint_hair_guides(ui, rect);
            },
        );
        output.textures_delta.clear();
        let dots = output
            .shapes
            .iter()
            .filter(|shape| matches!(&shape.shape, egui::Shape::Circle(_)))
            .count();
        assert_eq!(
            dots > 0,
            selected,
            "unprepared sections only highlight on selection/hover"
        );
    }
    app.hair.tool = Some(HairTool::Lengthen);
    let point = app
        .camera
        .project(
            Vec3::from(document.lods[0].submeshes[0].positions[0]) + Vec3::new(0.004, 0.004, 0.0),
            rect,
        )
        .unwrap()
        .screen;
    for event in [
        ViewportPointerEvent::PrimaryPressed(point),
        ViewportPointerEvent::PrimaryMoved(point + Vec2::new(10.0, 0.0)),
        ViewportPointerEvent::PrimaryReleased(point + Vec2::new(10.0, 0.0)),
    ] {
        app.dispatch_hair_pointer(event, rect, false, false, false);
    }
    assert!(
        app.hair.feedback.contains("no grooming guide"),
        "{}",
        app.hair.feedback
    );
    assert!(!app.hair.preparing());
    assert_eq!(app.document.as_deref().unwrap(), &document);
}

#[test]
fn hair_existing_motion_rejects_wide_bindings_and_allows_rigid_correction() {
    let (mut app, _) = ready_hair_app();
    let state = app.hair.state.as_mut().unwrap();
    state.groups[0].mode = GroupMode::Existing;
    for lock in &mut state.locks {
        lock.kind = LockKind::Bound;
    }
    state.revision += 1;
    assert!(
        app.hair_motion_reason().is_ok(),
        "Narrow existing cards can simulate"
    );
    let state = app.hair.state.as_mut().unwrap();
    let guide = state.bindings[0].guide;
    state.bindings[0].offset[0] = 0.10;
    state.revision += 1;
    let id = state
        .locks
        .iter()
        .find(|l| l.guide == Some(guide))
        .unwrap()
        .id;
    let before = state.clone();
    let reason = app.hair_motion_reason().unwrap_err();
    assert!(reason.contains("too wide for stable motion"));
    app.hair.playing = true;
    app.render_hair();
    assert!(!app.hair.playing);
    app.run_hair_action(HairAction::Settle);
    assert_eq!(app.hair.feedback, reason);
    assert_eq!(app.hair.state.as_ref().unwrap(), &before);
    assert!(!app.hair.preparing());
    app.hair.selected = HashSet::from([id as usize]);
    app.run_hair_action(HairAction::Rigid);
    await_hair(&mut app);
    assert!(app.hair_motion_reason().is_ok(), "{}", app.hair.feedback);
    assert_eq!(
        app.hair
            .state
            .as_ref()
            .unwrap()
            .locks
            .iter()
            .find(|l| l.id == id)
            .unwrap()
            .kind,
        LockKind::Rigid
    );
}

#[test]
fn hair_facial_references_follow_the_head_below_the_neck_blend() {
    let (mut app, _) = ready_hair_app();
    let detail = hair::Scalp {
        identity: "head:facial-details".into(),
        positions: vec![[0.02, 0.16, 0.0], [0.03, 0.16, 0.0], [0.02, 0.17, 0.0]],
        triangles: vec![[0, 1, 2]],
    };
    app.hair
        .state
        .as_mut()
        .unwrap()
        .references
        .push(detail.clone());
    app.hair.scene = None;
    app.hair.playing = true;
    app.hair.head_test = 3;
    for _ in 0..30 {
        app.hair.last_tick = Instant::now() - std::time::Duration::from_secs_f64(1.0 / 60.0);
        app.render_hair();
    }
    let state = app.hair.state.as_ref().unwrap();
    let scene = app.hair.scene.as_ref().unwrap();
    let sim = app.hair.simulation.as_ref().unwrap();
    let (min, max) = hair_bounds(state);
    let pose = hair::PreviewPose::at(sim.pivot, (max.y - min.y).max(0.01), sim.elapsed as f32, 3);
    let first = scene.frame.positions.len() - detail.positions.len();
    for (rest, actual) in detail.positions.iter().zip(&scene.frame.positions[first..]) {
        assert!(
            pose.head_point(Vec3::from(*rest))
                .distance(Vec3::from(*actual))
                < 1e-6
        );
    }
    assert_eq!(
        state.scalp.positions.len(),
        fixture().0.scalp.positions.len()
    );
}

#[test]
fn hair_empty_clicks_do_not_change_existing_hair() {
    let (mut app, rect) = ready_hair_app();
    let before = app.hair.state.clone().unwrap();
    assert_eq!(app.hair.state.as_ref().unwrap().guides.len(), 256);
    assert_eq!(app.hair.state.as_ref().unwrap().locks.len(), 256);
    let revision = app.hair.state.as_ref().unwrap().revision;
    app.hair.tool = Some(HairTool::Move);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(Vec2::new(-100.0, -100.0)),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(Vec2::new(-100.0, -100.0)),
        rect,
        false,
        false,
        false,
    );
    assert_eq!(app.hair.state.as_ref().unwrap().revision, revision);
    assert!(!app.hair.preparing());
    assert_eq!(app.hair.state.as_ref(), Some(&before));
}

#[test]
fn hair_legacy_hydration_preserves_existing_geometry_until_explicit_preparation() {
    let (mut app, _) = ready_hair_app();
    let original = app.document.clone();
    let mut old = app.hair.state.clone().unwrap();
    old.locks.clear();
    old.prepared_parts.clear();
    old.revision = 9;
    old.groups[0].mode = GroupMode::Existing;
    app.hair = HairEditor::default();
    app.hydrate_hair(Some(old.clone()));
    app.poll_hair();
    assert_eq!(app.document, original);
    assert_eq!(app.hair.state, Some(old));
    assert!(!app.hair.preparing());
    assert!(app.hair_motion_reason().is_err());
}

#[test]
fn hair_draw_is_visible_during_stroke_and_symmetry_cut_erase_remove_geometry() {
    let (mut app, rect) = ready_hair_app();
    app.run_hair_action(HairAction::Empty);
    await_hair(&mut app);
    app.hair.tool = Some(HairTool::Guide);
    app.hair.symmetry = true;
    // This fixture is a horizontal plane; frame its surface directly instead
    // of inheriting a nearly edge-on view of the preceding hairstyle.
    app.camera
        .set_standard_view(crate::camera::StandardView::Top);
    app.camera.frame_positions_in_viewport(
        app.hair
            .state
            .as_ref()
            .unwrap()
            .scalp
            .positions
            .iter()
            .copied()
            .map(Vec3::from),
        rect,
    );
    let point = app
        .camera
        .project(Vec3::new(0.08, 0.2, 0.0), rect)
        .unwrap()
        .screen;
    let vertices = app.hair.scene.as_ref().unwrap().frame.positions.len();
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryMoved(point + Vec2::new(50.0, 90.0)),
        rect,
        false,
        false,
        false,
    );
    app.render_hair();
    assert_eq!(app.hair.stroke.as_ref().unwrap().locks.len(), 2);
    assert!(
        app.hair.scene.as_ref().unwrap().frame.positions.len() > vertices,
        "Draw must show cards before release"
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point + Vec2::new(50.0, 90.0)),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    let state = app.hair.state.clone().unwrap();
    assert_eq!(state.locks[0].mirrored, Some(state.locks[1].id));
    app.camera
        .set_standard_view(crate::camera::StandardView::Top);
    let (point, id) = visible_lock(&app, rect);
    app.hair.tool = Some(HairTool::Cut);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    let cut = app.hair.state.as_ref().unwrap();
    for lock in &cut.locks {
        let g = lock.guide.unwrap() as usize;
        assert_eq!(cut.guides[g].points[0], state.guides[g].points[0]);
        assert!(
            Vec3::from(*cut.guides[g].points.last().unwrap())
                .distance(Vec3::from(cut.guides[g].points[0]))
                < Vec3::from(*state.guides[g].points.last().unwrap())
                    .distance(Vec3::from(state.guides[g].points[0])),
            "Cut must affect each mirrored tip"
        );
    }
    assert!(cut.locks.iter().any(|l| l.id == id));
    let (point, _) = visible_lock(&app, rect);
    app.hair.tool = Some(HairTool::Erase);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.render_hair();
    assert_eq!(
        app.hair.selected.len(),
        2,
        "Erase highlights the explicit mirror too"
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    assert!(app.hair.state.as_ref().unwrap().locks.is_empty());
    assert!(
        app.hair.preview.as_ref().unwrap().lods[0].submeshes[0]
            .indices
            .is_empty()
    );
}

#[test]
fn hair_draw_follows_curved_scalp_and_ctrl_lifts_away_without_entering_it() {
    for free in [false, true] {
        let (mut state, doc) = fixture();
        for p in &mut state.scalp.positions {
            p[1] = (0.25_f32.powi(2) - p[0] * p[0] - p[2] * p[2]).sqrt();
        }
        state.collisions.clear();
        let mut app = LabApplication::new(None, None);
        app.document = Some(Arc::new(doc));
        app.cdmw_state = json!({"hair":{"available":true,"materials_ready":true},"replacement":{"comparison":"edit"}});
        app.hydrate_hair(Some(state.clone()));
        app.hair.pending_setup = false;
        let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1920.0, 1080.0));
        app.viewport_rect = Some(rect);
        app.camera
            .set_standard_view(crate::camera::StandardView::Top);
        app.camera.frame_positions_in_viewport(
            state.scalp.positions.iter().copied().map(Vec3::from),
            rect,
        );
        app.run_hair_action(HairAction::Empty);
        await_hair(&mut app);
        app.hair.tool = Some(HairTool::Guide);
        let mut screen = Vec2::ZERO;
        for step in 0..17 {
            let x = if free {
                step as f32 * 0.008
            } else {
                -0.128 + step as f32 * 0.016
            };
            let p = Vec3::new(x, (0.25_f32.powi(2) - x * x).sqrt(), 0.0);
            screen = app.camera.project(p, rect).unwrap().screen;
            let event = if step == 0 {
                ViewportPointerEvent::PrimaryPressed(screen)
            } else {
                ViewportPointerEvent::PrimaryMoved(screen)
            };
            app.dispatch_hair_pointer(event, rect, free, false, false);
        }
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryReleased(screen),
            rect,
            free,
            false,
            false,
        );
        await_hair(&mut app);
        let after = app.hair.state.as_ref().unwrap();
        assert_eq!(after.guides.len(), 1, "{}", app.hair.feedback);
        let guide = &after.guides[0];
        assert!(guide.points.len() > 8);
        assert!(
            Vec3::from(guide.points[0]).distance(after.scalp.point(&guide.root).unwrap()) < 1e-6
        );
        let scene = app.hair.scene.as_ref().unwrap();
        for p in guide.points.iter().skip(1).copied().map(Vec3::from) {
            let (surface, normal) = scene
                .scalp_picking
                .nearest(&after.scalp.positions, &scene.scalp_indices, p)
                .unwrap();
            assert!((p - surface).dot(normal) >= -0.0003, "stroke entered scalp");
        }
        let tip = Vec3::from(*guide.points.last().unwrap());
        let (surface, _) = scene
            .scalp_picking
            .nearest(&after.scalp.positions, &scene.scalp_indices, tip)
            .unwrap();
        if free {
            assert!(tip.distance(surface) > 0.025, "Ctrl did not lift the tip");
        } else {
            assert!(
                tip.distance(surface) < 0.012,
                "Draw did not follow the scalp"
            );
        }
        for p in &app.hair.preview.as_ref().unwrap().lods[0].submeshes[0].positions {
            let p = Vec3::from(*p);
            assert!(
                scene
                    .scalp_picking
                    .contact(&after.scalp.positions, &scene.scalp_indices, p, 0.0)
                    .distance(p)
                    < 0.0003,
                "generated follower card entered scalp: {p:?}"
            );
        }
    }
}

#[test]
fn hair_shaping_tools_change_rendered_hair_keep_roots_and_lengthen_with_a_smooth_tail() {
    for tool in [
        HairTool::Lengthen,
        HairTool::Smooth,
        HairTool::Comb,
        HairTool::Curl,
        HairTool::Clump,
    ] {
        let (mut app, rect) = ready_hair_app();
        let (point, id) = visible_lock(&app, rect);
        app.hair.tool = Some(tool);
        app.hair.radius = 100.0;
        assert!(
            app.hair.selected.is_empty(),
            "tools must work without a prior selection"
        );
        let before = app.hair.state.clone().unwrap();
        let frame = app.hair.scene.as_ref().unwrap().frame.positions.clone();
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryPressed(point),
            rect,
            false,
            false,
            false,
        );
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryMoved(point + Vec2::new(4.0, 2.0)),
            rect,
            false,
            false,
            false,
        );
        assert!(
            app.hair.selected.is_empty(),
            "brushes do not acquire a selection"
        );
        app.render_hair();
        assert_ne!(
            app.hair.scene.as_ref().unwrap().frame.positions,
            frame,
            "{tool:?} must affect production buffers"
        );
        let stroke = app.hair.stroke.as_ref().unwrap();
        for (a, b) in stroke.guides.iter().zip(&before.guides) {
            assert_eq!(a.points[0], b.points[0]);
        }
        if tool == HairTool::Lengthen {
            let gi = before
                .locks
                .iter()
                .find(|l| l.id == id)
                .unwrap()
                .guide
                .unwrap() as usize;
            let count = before.guides[gi].points.len();
            let total: f32 = before.guides[gi]
                .points
                .windows(2)
                .map(|p| Vec3::from(p[0]).distance(Vec3::from(p[1])))
                .sum();
            let mut along = 0.0;
            for i in 1..count {
                along += Vec3::from(before.guides[gi].points[i - 1])
                    .distance(Vec3::from(before.guides[gi].points[i]));
                if along <= total * 0.5 {
                    assert_eq!(stroke.guides[gi].points[i], before.guides[gi].points[i]);
                }
            }
            assert!(
                stroke.guides[gi].points[..count - 1]
                    .iter()
                    .zip(&before.guides[gi].points)
                    .any(|(p, q)| p != q),
                "extension must be shared by the tail, not one terminal segment"
            );
            assert_ne!(
                stroke.guides[gi].points[count - 1],
                before.guides[gi].points[count - 1]
            );
        }
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryReleased(point + Vec2::new(4.0, 2.0)),
            rect,
            false,
            false,
            false,
        );
        await_hair(&mut app);
        assert_eq!(
            app.hair.state.as_ref().unwrap().revision,
            before.revision + 1
        );
    }
}

#[test]
fn hair_physics_brush_paints_and_restores_without_selecting_target_locks() {
    for selection in ["none", "other lock", "all"] {
        let (mut app, rect) = ready_hair_app();
        let before = app.hair.state.clone().unwrap();
        let scene = app.hair.scene.as_ref().unwrap();
        let (point, id, guide_index) = scene
            .frame
            .indices
            .chunks_exact(3)
            .find_map(|face| {
                let center = face
                    .iter()
                    .map(|i| Vec3::from(scene.frame.positions[*i as usize]))
                    .sum::<Vec3>()
                    / 3.0;
                let screen = app.camera.project(center, rect)?.screen;
                let (id, segment, _) = app.lock_at(screen, rect)?;
                let gi = before.locks.iter().find(|l| l.id == id)?.guide? as usize;
                (4..=9).contains(&segment).then_some((screen, id, gi))
            })
            .expect("visible interior hair row");
        app.hair.tool = Some(HairTool::Physics);
        app.hair.radius = 12.0;
        app.hair.selected = match selection {
            "other lock" => {
                HashSet::from([before.locks.iter().find(|lock| lock.id != id).unwrap().id as usize])
            }
            "all" => before.locks.iter().map(|lock| lock.id as usize).collect(),
            _ => HashSet::new(),
        };
        let selected = app.hair.selected.clone();
        let end = point + Vec2::X * 8.0;
        for paint_static in [true, false] {
            let revision = app.hair.state.as_ref().unwrap().revision;
            app.hair.paint_static = paint_static;
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryPressed(point),
                rect,
                false,
                false,
                false,
            );
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryMoved(end),
                rect,
                false,
                false,
                false,
            );
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryReleased(end),
                rect,
                false,
                false,
                false,
            );
            await_hair(&mut app);
            let painted = app.hair.state.as_ref().unwrap();
            assert_eq!(
                painted.revision,
                revision + 1,
                "physics brush did nothing with {selection} selected, static={paint_static}"
            );
            assert_eq!(
                painted.guides[guide_index].pinned.iter().any(|p| *p),
                paint_static
            );
            for (guide, original) in painted.guides.iter().zip(&before.guides) {
                assert_eq!(guide.points, original.points);
                assert!(guide.is_pinned(0), "the root must remain fixed");
                if !paint_static {
                    assert!(
                        guide.pinned.iter().all(|p| !p),
                        "Physical must undo Static over the same stroke"
                    );
                }
            }
            assert_eq!(
                app.hair.selected, selected,
                "painting must preserve the grooming selection"
            );
            painted.validate().unwrap();
        }
    }
}

#[test]
fn hair_physics_brush_selected_only_with_no_selection_leaves_hair_unchanged() {
    let (mut app, rect) = ready_hair_app();
    let (point, _) = visible_lock(&app, rect);
    app.hair.tool = Some(HairTool::Physics);
    app.hair.physics_selected_only = true;
    app.hair.selected.clear();
    app.hair.radius = 120.0;
    let before = app.hair.state.clone();
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryMoved(point + Vec2::X * 10.0),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point + Vec2::X * 10.0),
        rect,
        false,
        false,
        false,
    );
    assert!(
        !app.hair.preparing(),
        "an empty selection must not publish an edit"
    );
    assert_eq!(app.hair.state, before);
}

#[test]
fn hair_physics_brush_paints_partial_rows_and_keeps_fixed_cards_still() {
    let (mut app, rect) = ready_hair_app();
    let before = app.hair.state.clone().unwrap();
    let scene = app.hair.scene.as_ref().unwrap();
    let (point, id, guide_index) = scene
        .frame
        .indices
        .chunks_exact(3)
        .find_map(|face| {
            let center = face
                .iter()
                .map(|i| Vec3::from(scene.frame.positions[*i as usize]))
                .sum::<Vec3>()
                / 3.0;
            let screen = app.camera.project(center, rect)?.screen;
            let (id, segment, _) = app.lock_at(screen, rect)?;
            let gi = before.locks.iter().find(|l| l.id == id)?.guide? as usize;
            (4..=9).contains(&segment).then_some((screen, id, gi))
        })
        .expect("visible interior hair row");
    app.hair.tool = Some(HairTool::Physics);
    app.hair.physics_selected_only = true;
    app.hair.radius = 12.0;
    app.hair.selected = HashSet::from([id as usize]);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    let painted = app.hair.state.clone().unwrap();
    let guide = &painted.guides[guide_index];
    assert!(guide.pinned.iter().any(|p| *p));
    assert!(guide.pinned.iter().skip(1).any(|p| !p));
    assert_eq!(guide.points, before.guides[guide_index].points);
    for (i, g) in painted.guides.iter().enumerate() {
        if i != guide_index {
            assert_eq!(g, &before.guides[i]);
        }
    }
    let decoded: HairState =
        serde_json::from_str(&serde_json::to_string(&painted).unwrap()).unwrap();
    assert_eq!(decoded, painted);
    // Static is a motion mask, not an editing lock. Groomed fixed rows must
    // remain visible throughout an unfinished stroke.
    let binding = painted
        .bindings
        .iter()
        .find(|b| {
            b.guide as usize == guide_index
                && guide.pinned[b.segment as usize + usize::from(b.t >= 0.5)]
        })
        .unwrap();
    let vertex = app
        .hair
        .scene
        .as_ref()
        .unwrap()
        .parts
        .iter()
        .find(|p| p.0 == binding.part)
        .unwrap()
        .1
        + binding.vertex as usize;
    let original = app.hair.scene.as_ref().unwrap().frame.positions[vertex];
    app.hair.stroke = Some(painted.clone());
    for point in app.hair.stroke.as_mut().unwrap().guides[guide_index]
        .points
        .iter_mut()
        .skip(1)
    {
        point[0] += 0.02;
    }
    app.hair.scene.as_mut().unwrap().applied = false;
    app.render_hair();
    assert!(
        Vec3::from(app.hair.scene.as_ref().unwrap().frame.positions[vertex])
            .distance(Vec3::from(original))
            > 0.001
    );
    app.hair.stroke = None;
    app.hair.scene = None;
    app.hair.playing = true;
    app.hair.motion.bend_compliance = 0.005;
    for _ in 0..4 {
        app.hair.last_tick = Instant::now() - std::time::Duration::from_secs_f64(1.0 / 60.0);
        app.render_hair();
    }
    let sim = app.hair.simulation.as_ref().unwrap();
    let (min, max) = hair_bounds(&painted);
    let pose = hair::PreviewPose::at(
        sim.pivot,
        (max.y - min.y).max(0.01),
        sim.elapsed as f32,
        app.hair.head_test,
    );
    let scene = app.hair.scene.as_ref().unwrap();
    let mut fixed = 0;
    for binding in painted
        .bindings
        .iter()
        .filter(|b| b.guide as usize == guide_index)
    {
        let row = binding.segment as usize + usize::from(binding.t >= 0.5);
        if guide.is_pinned(row) {
            fixed += 1;
            let first = scene.parts.iter().find(|p| p.0 == binding.part).unwrap().1;
            let i = first + binding.vertex as usize;
            assert!(
                Vec3::from(scene.frame.positions[i])
                    .distance(pose.head_point(Vec3::from(scene.rest.positions[i])))
                    < 1e-6
            );
        }
    }
    assert!(fixed > 0);
    app.run_hair_action(HairAction::Reset);
    app.render_hair();
    app.hair.paint_static = false;
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    assert!(
        app.hair.state.as_ref().unwrap().guides[guide_index]
            .pinned
            .iter()
            .all(|p| !p)
    );
    let cut = prepare(
        painted.clone(),
        app.hair.preview.clone().unwrap(),
        "Cut painted lock".into(),
        Preparation::Cut(vec![(id, 6, 0.5)], false),
        &AtomicBool::new(false),
    )
    .unwrap();
    let cut_guide = cut
        .state
        .locks
        .iter()
        .find(|lock| lock.id == id)
        .unwrap()
        .guide
        .unwrap() as usize;
    assert_eq!(cut.state.guides[cut_guide].pinned, guide.pinned[..8]);
    assert_eq!(cut.state.guides[cut_guide].points.len(), 8);
    assert_eq!(
        *cut.state.guides[cut_guide].points.last().unwrap(),
        locks::curve_point(&guide.points, 6, 0.5)
    );
    cut.state.validate().unwrap();
}

#[test]
fn hair_new_styles_start_empty_and_collision_body_is_not_a_visible_reference() {
    let (mut state, document) = fixture();
    state.revision = 0;
    let mut body = state.scalp.clone();
    body.identity = "collision:body:test".into();
    for p in &mut body.positions {
        p[1] -= 10.0;
    }
    state.references.push(body);
    let mut app = LabApplication::new(None, None);
    app.document = Some(Arc::new(document));
    app.cdmw_state = json!({"hair":{"available":true,"materials_ready":true}, "replacement":{"comparison":"edit"}});
    app.hydrate_hair(Some(state.clone()));
    app.poll_hair();
    await_hair(&mut app);
    assert!(app.hair.state.as_ref().unwrap().guides.is_empty());
    assert_eq!(app.hair.tool, Some(HairTool::Guide));
    assert_eq!(
        app.hair.scene.as_ref().unwrap().frame.positions,
        state.scalp.positions
    );
}

#[test]
fn hair_groom_brush_reaches_drawn_locks_inside_its_radius() {
    for follow_scalp in [true, false] {
        for tool in [
            HairTool::Lengthen,
            HairTool::Comb,
            HairTool::Smooth,
            HairTool::Curl,
            HairTool::Clump,
        ] {
            let (mut state, document) = fixture();
            for p in &mut state.scalp.positions {
                p[1] = (0.25_f32.powi(2) - p[0] * p[0] - p[2] * p[2]).sqrt();
            }
            state.collisions.clear();
            let mut app = LabApplication::new(None, None);
            app.document = Some(Arc::new(document));
            app.cdmw_state = json!({"hair":{"available":true,"materials_ready":true},
                "replacement":{"comparison":"edit"}});
            app.hydrate_hair(Some(state));
            app.hair.pending_setup = false;
            let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1200.0, 900.0));
            app.viewport_rect = Some(rect);
            app.camera
                .set_standard_view(crate::camera::StandardView::Top);
            app.camera.frame_positions_in_viewport(
                app.hair
                    .state
                    .as_ref()
                    .unwrap()
                    .scalp
                    .positions
                    .iter()
                    .copied()
                    .map(Vec3::from),
                rect,
            );
            app.run_hair_action(HairAction::Empty);
            await_hair(&mut app);
            app.hair.tool = Some(HairTool::Guide);
            app.hair.draw_shape = DrawShape::Arc;
            app.hair.draw_follow_scalp = follow_scalp;
            let start = app
                .camera
                .project(Vec3::new(-0.06, 0.24, 0.0), rect)
                .unwrap()
                .screen;
            let end = start + Vec2::X * 30.0;
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryPressed(start),
                rect,
                false,
                false,
                false,
            );
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryMoved(end),
                rect,
                false,
                false,
                false,
            );
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryReleased(end),
                rect,
                false,
                false,
                false,
            );
            await_hair(&mut app);
            let before = app.hair.state.clone().unwrap();
            assert_eq!(before.locks.len(), 1);
            let (visible, id) = visible_lock(&app, rect);
            let frame = app.hair.scene.as_ref().unwrap().frame.positions.clone();
            app.hair.tool = Some(tool);
            app.hair.radius = 100.0;
            let brush = visible + Vec2::Y * 50.0;
            assert!(
                app.lock_at(brush, rect).is_none(),
                "the brush centre misses the lock"
            );
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryPressed(brush),
                rect,
                false,
                false,
                false,
            );
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryMoved(brush + Vec2::X * 4.0),
                rect,
                false,
                false,
                false,
            );
            let stroke = app.hair.stroke.as_ref().unwrap();
            assert!(
                stroke.guides != before.guides,
                "{tool:?} ignored a visible lock inside the brush, Follow scalp={follow_scalp}"
            );
            assert_eq!(stroke.guides[0].points[0], before.guides[0].points[0]);
            assert_eq!(app.hair.selected, HashSet::from([id as usize]));
            app.render_hair();
            assert_ne!(app.hair.scene.as_ref().unwrap().frame.positions, frame);
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryReleased(brush + Vec2::X * 4.0),
                rect,
                false,
                false,
                false,
            );
            await_hair(&mut app);
            let after = app.hair.state.as_ref().unwrap();
            assert_eq!(after.revision, before.revision + 1);
            assert_ne!(after.guides, before.guides);
            after.validate().unwrap();

            // Enlarging the brush must not turn visible-only grooming into
            // selection through the character reference.
            let mut covered = after.clone();
            let mut occluder = covered.scalp.clone();
            occluder.identity = "head:owned-occluder".into();
            for p in &mut occluder.positions {
                p[1] += 0.15;
            }
            covered.references.push(occluder);
            let document = app.hair.preview.clone().unwrap();
            app.document = Some(Arc::new(document));
            app.hydrate_hair(Some(covered.clone()));
            app.hair.pending_setup = false;
            app.render_hair();
            app.hair.tool = Some(tool);
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryPressed(brush),
                rect,
                false,
                false,
                false,
            );
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryMoved(brush + Vec2::X * 4.0),
                rect,
                false,
                false,
                false,
            );
            assert!(
                app.hair.stroke.as_ref().unwrap().guides == covered.guides,
                "{tool:?} groomed hair through the bust"
            );
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryReleased(brush + Vec2::X * 4.0),
                rect,
                false,
                false,
                false,
            );
            assert!(!app.hair.preparing());
            assert_eq!(app.hair.state.as_ref().unwrap().revision, covered.revision);
        }
    }
}

fn drawn_brush_app() -> (LabApplication, egui::Rect, Vec2) {
    let (mut state, document) = fixture();
    state.collisions.clear();
    let mut app = LabApplication::new(None, None);
    app.document = Some(Arc::new(document));
    app.cdmw_state = json!({"hair":{"available":true,"materials_ready":true},
        "replacement":{"comparison":"edit"}});
    app.hydrate_hair(Some(state));
    app.hair.pending_setup = false;
    let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1200.0, 900.0));
    app.viewport_rect = Some(rect);
    app.camera
        .set_standard_view(crate::camera::StandardView::Top);
    app.camera.frame_positions_in_viewport(
        app.hair
            .state
            .as_ref()
            .unwrap()
            .scalp
            .positions
            .iter()
            .copied()
            .map(Vec3::from),
        rect,
    );
    app.run_hair_action(HairAction::Empty);
    await_hair(&mut app);
    app.hair.tool = Some(HairTool::Guide);
    app.hair.draw_shape = DrawShape::Arc;
    app.hair.draw_follow_scalp = false;
    let origin = app
        .camera
        .project(Vec3::new(-0.04, 0.2, -0.04), rect)
        .unwrap()
        .screen;
    for x in [-28.0, 28.0, 220.0] {
        let start = origin + Vec2::X * x;
        let end = start + Vec2::Y * 90.0;
        for event in [
            ViewportPointerEvent::PrimaryPressed(start),
            ViewportPointerEvent::PrimaryMoved(end),
            ViewportPointerEvent::PrimaryReleased(end),
        ] {
            app.dispatch_hair_pointer(event, rect, false, false, false);
        }
        await_hair(&mut app);
    }
    assert_eq!(app.hair.state.as_ref().unwrap().locks.len(), 3);
    app.hair.radius = 70.0;
    (app, rect, origin + Vec2::Y * 45.0)
}

#[test]
fn hair_area_brush_grooms_every_drawn_lock_under_circle_despite_selection() {
    for tool in [
        HairTool::Lengthen,
        HairTool::Comb,
        HairTool::Smooth,
        HairTool::Curl,
        HairTool::Clump,
    ] {
        let (mut app, rect, point) = drawn_brush_app();
        let before = app.hair.state.clone().unwrap();
        let selected = app.hair.selected.clone();
        assert_eq!(selected, HashSet::from([before.locks[2].id as usize]));
        assert!(
            app.lock_at(point, rect).is_none(),
            "the centre falls between the drawn locks"
        );
        app.hair.tool = Some(tool);
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryPressed(point),
            rect,
            false,
            false,
            false,
        );
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryMoved(point + Vec2::X * 4.0),
            rect,
            false,
            false,
            false,
        );
        let stroke = app
            .hair
            .stroke
            .as_ref()
            .expect("area brushes can start between locks");
        for (i, lock) in before.locks.iter().enumerate() {
            let gi = lock.guide.unwrap() as usize;
            if i < 2 {
                assert_ne!(
                    stroke.guides[gi], before.guides[gi],
                    "{tool:?} missed covered lock {i}"
                );
                assert_eq!(stroke.guides[gi].points[0], before.guides[gi].points[0]);
            } else {
                assert_eq!(
                    stroke.guides[gi], before.guides[gi],
                    "{tool:?} changed a lock outside the brush"
                );
            }
        }
        assert_eq!(app.hair.selected, selected);
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryReleased(point + Vec2::X * 4.0),
            rect,
            false,
            false,
            false,
        );
        await_hair(&mut app);
        assert_eq!(
            app.hair.state.as_ref().unwrap().revision,
            before.revision + 1
        );
        app.hair.state.as_ref().unwrap().validate().unwrap();
    }
}

#[test]
fn hair_area_brush_cuts_every_drawn_lock_under_circle_as_one_edit() {
    let (mut app, rect, point) = drawn_brush_app();
    let before = app.hair.state.clone().unwrap();
    app.hair.tool = Some(HairTool::Cut);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    let after = app.hair.state.as_ref().unwrap();
    for (i, lock) in before.locks.iter().enumerate() {
        let gi = lock.guide.unwrap() as usize;
        if i < 2 {
            assert!(
                after.guides[gi].points.len() < before.guides[gi].points.len(),
                "Cut missed covered lock {i}"
            );
            assert_eq!(after.guides[gi].points[0], before.guides[gi].points[0]);
        } else {
            assert_eq!(after.guides[gi], before.guides[gi]);
        }
    }
    assert_eq!(after.revision, before.revision + 1);
    after.validate().unwrap();
}

#[test]
fn hair_area_brush_sweeps_between_pointer_events() {
    for tool in [HairTool::Comb, HairTool::Cut, HairTool::Erase] {
        let (mut app, rect, point) = drawn_brush_app();
        let before = app.hair.state.clone().unwrap();
        app.hair.radius = 18.0;
        app.hair.tool = Some(tool);
        let start = point - Vec2::X * 120.0;
        let end = point + Vec2::X * 120.0;
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryPressed(start),
            rect,
            false,
            false,
            false,
        );
        // The only move event jumps past both locks; neither endpoint covers them.
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryMoved(end),
            rect,
            false,
            false,
            false,
        );
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryReleased(end),
            rect,
            false,
            false,
            false,
        );
        await_hair(&mut app);
        let after = app.hair.state.as_ref().unwrap();
        for (i, old) in before.locks.iter().enumerate() {
            let current = after.locks.iter().find(|l| l.id == old.id);
            if tool == HairTool::Erase && i < 2 {
                assert!(
                    current.is_none(),
                    "Erase skipped a lock between pointer events"
                );
                continue;
            }
            let guide = &after.guides[current.unwrap().guide.unwrap() as usize];
            let original = &before.guides[old.guide.unwrap() as usize];
            if i < 2 {
                assert_ne!(guide, original, "{tool:?} skipped covered lock {i}");
            } else {
                assert_eq!(guide, original, "{tool:?} escaped the swept brush");
            }
        }
        assert_eq!(after.revision, before.revision + 1);
        after.validate().unwrap();
    }
}

#[test]
fn hair_area_brush_entering_lock_does_not_reset_existing_groom_strength() {
    for tool in [HairTool::Smooth, HairTool::Curl] {
        let (mut app, rect, point) = drawn_brush_app();
        app.hair.radius = 35.0;
        app.hair.tool = Some(tool);
        let before = app.hair.state.clone().unwrap();
        let first = before.locks[0].guide.unwrap() as usize;
        let second = before.locks[1].guide.unwrap() as usize;
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryPressed(point - Vec2::X * 50.0),
            rect,
            false,
            false,
            false,
        );
        for i in 0..12 {
            let x = if i % 2 == 0 { 40.0 } else { 50.0 };
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryMoved(point - Vec2::X * x),
                rect,
                false,
                false,
                false,
            );
        }
        let stroke = app.hair.stroke.as_ref().unwrap();
        assert_eq!(stroke.guides[second], before.guides[second]);
        let offset = |guide: &hair::Guide| {
            guide
                .points
                .iter()
                .zip(&before.guides[first].points)
                .map(|(p, q)| Vec3::from(*p).distance(Vec3::from(*q)))
                .sum::<f32>()
        };
        let previous_offset = offset(&stroke.guides[first]);
        assert!(previous_offset > 1e-6);
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryMoved(point),
            rect,
            false,
            false,
            false,
        );
        let stroke = app.hair.stroke.as_ref().unwrap();
        assert_ne!(stroke.guides[second], before.guides[second]);
        assert!(
            offset(&stroke.guides[first]) >= previous_offset - 1e-6,
            "{tool:?} snapped an already groomed lock back when another entered the brush"
        );
        assert!(app.cancel_hair_stroke());
    }
}

#[test]
fn hair_area_brush_cut_cancel_preserves_scene_and_publishes_nothing() {
    let (mut app, rect, point) = drawn_brush_app();
    let before = app.hair.state.clone();
    let document = app.hair.preview.clone();
    app.hair.tool = Some(HairTool::Cut);
    app.hair.playing = true;
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    assert_eq!(app.hair.cuts.len(), 2);
    assert!(!app.hair.playing);
    assert!(app.cancel_hair_stroke());
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point),
        rect,
        false,
        false,
        false,
    );
    assert!(app.hair.cuts.is_empty());
    assert!(app.hair.playing);
    assert!(!app.hair.preparing());
    assert_eq!(app.hair.state, before);
    assert_eq!(app.hair.preview, document);
}

#[test]
fn hair_area_brush_cut_resolves_symmetry_before_shortening_locks() {
    let (app, _, _) = drawn_brush_app();
    let mut before = app.hair.state.clone().unwrap();
    let a = before.locks[0].id;
    let b = before.locks[1].id;
    before.locks[0].mirrored = Some(b);
    before.locks[1].mirrored = Some(a);
    // Drawn locks carry 32-64 points depending on length; cut inside both.
    let points = |id: u64| {
        let lock = before.locks.iter().find(|l| l.id == id).unwrap();
        before.guides[lock.guide.unwrap() as usize].points.len() as u32
    };
    let cuts = vec![(a, points(a) * 2 / 3, 0.5), (b, points(b) / 2, 0.25)];
    let after = prepare(
        before.clone(),
        app.hair.preview.clone().unwrap(),
        "Cut hair".into(),
        Preparation::Cut(cuts.clone(), true),
        &AtomicBool::new(false),
    )
    .unwrap();
    for (id, segment, t) in cuts {
        let gi = before
            .locks
            .iter()
            .find(|l| l.id == id)
            .unwrap()
            .guide
            .unwrap() as usize;
        assert_eq!(after.state.guides[gi].points.len(), segment as usize + 2);
        assert_eq!(
            *after.state.guides[gi].points.last().unwrap(),
            locks::curve_point(&before.guides[gi].points, segment as usize, t)
        );
    }
    after.state.validate().unwrap();
}

#[test]
fn hair_area_brush_cut_controls_show_radius_and_circle() {
    let (mut app, rect, point) = drawn_brush_app();
    app.hair.tool = Some(HairTool::Cut);
    let ctx = egui::Context::default();
    let mut output = ctx.run_ui(
        egui::RawInput {
            screen_rect: Some(rect),
            events: vec![egui::Event::PointerMoved(egui::pos2(point.x, point.y))],
            ..Default::default()
        },
        |ui| {
            app.draw_hair_controls(ui, &mut vec![]);
            app.paint_hair_guides(ui, rect);
        },
    );
    output.textures_delta.clear();
    assert!(
        output
            .shapes
            .iter()
            .any(|s| matches!(&s.shape, egui::Shape::Text(t)
        if t.galley.job.text == "Brush size"))
    );
    assert!(
        !output
            .shapes
            .iter()
            .any(|s| matches!(&s.shape, egui::Shape::Text(t)
        if t.galley.job.text == "Strength"))
    );
    assert!(
        output
            .shapes
            .iter()
            .any(|s| matches!(&s.shape, egui::Shape::Circle(c)
        if (c.radius - app.hair.radius).abs() < 0.001))
    );
}

#[test]
fn hair_area_brush_cut_and_erase_do_not_reach_through_reference() {
    for tool in [HairTool::Cut, HairTool::Erase] {
        let (mut app, rect, point) = drawn_brush_app();
        let mut state = app.hair.state.clone().unwrap();
        let mut cover = state.scalp.clone();
        cover.identity = "head:brush-occluder".into();
        for p in &mut cover.positions {
            p[1] += 0.05;
        }
        state.references.push(cover);
        app.document = app.hair.preview.clone().map(Arc::new);
        app.hydrate_hair(Some(state.clone()));
        app.hair.pending_setup = false;
        app.render_hair();
        app.hair.tool = Some(tool);
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryPressed(point),
            rect,
            false,
            false,
            false,
        );
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryReleased(point),
            rect,
            false,
            false,
            false,
        );
        assert_eq!(app.hair.state.as_ref().unwrap(), &state);
        assert!(!app.hair.preparing());
    }
}

#[test]
fn hair_focus_or_resize_cancellation_clears_busy_stroke_without_publishing() {
    let (mut app, rect) = ready_hair_app();
    app.hair.tool = Some(HairTool::Physics);
    let (point, id) = visible_lock(&app, rect);
    app.hair.selected = HashSet::from([id as usize]);
    let before = app.hair.state.clone();
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    assert!(app.hair.preparing());
    app.cancel_active_gesture("Focus lost");
    assert!(!app.hair.preparing());
    assert_eq!(app.hair.state, before);
    assert!(app.hair_input_ready());
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point),
        rect,
        false,
        false,
        false,
    );
    assert!(!app.hair.preparing());
    assert_eq!(app.hair.state, before);
}

#[test]
fn hair_stroke_escape_cancels_without_history_and_playback_resumes_same_pose() {
    let (mut app, rect) = ready_hair_app();
    app.hair.playing = true;
    for _ in 0..12 {
        app.hair.last_tick = Instant::now() - std::time::Duration::from_secs_f64(1.0 / 60.0);
        app.render_hair();
    }
    let elapsed = app.hair.simulation.as_ref().unwrap().elapsed;
    let (point, _) = visible_lock(&app, rect);
    app.hair.tool = Some(HairTool::Move);
    let before = app.hair.state.clone().unwrap();
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryMoved(point + Vec2::X * 12.0),
        rect,
        false,
        false,
        false,
    );
    app.render_hair();
    assert!(!app.hair.playing);
    let context = app.egui_context.clone();
    let mut output = context.run_ui(
        egui::RawInput {
            events: vec![egui::Event::Key {
                key: egui::Key::Escape,
                physical_key: None,
                pressed: true,
                repeat: false,
                modifiers: Default::default(),
            }],
            ..Default::default()
        },
        |ui| {
            app.handle_hair_input(ui, rect);
        },
    );
    output.textures_delta.clear();
    assert_eq!(app.hair.state.as_ref().unwrap(), &before);
    assert!(app.hair.stroke.is_none());
    assert!(!app.hair.preparing());
    app.render_hair();
    let (point, _) = visible_lock(&app, rect);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryMoved(point + Vec2::X * 12.0),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point + Vec2::X * 12.0),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    assert!(app.hair.playing, "{}", app.hair.feedback);
    assert!(
        app.hair.simulation.as_ref().unwrap().elapsed >= elapsed,
        "Editing must not reset head/shoulder motion"
    );
}

#[test]
fn hair_acknowledgement_does_not_reset_selection_camera_or_newer_edits() {
    let (mut app, rect) = ready_hair_app();
    let (point, id) = visible_lock(&app, rect);
    let before = app.hair.state.clone().unwrap();
    let document = app.document.as_deref().cloned().unwrap();
    app.hair.selected.insert(id as usize);
    app.hair.inflight = Some(PreparedHair {
        state: before.clone(),
        document: document.clone(),
        label: "first".into(),
        milliseconds: 1.0,
    });
    app.hair.state.as_mut().unwrap().revision += 1;
    assert!(app.accept_hair_ack(before.revision + 9).is_err());
    assert!(app.hair.inflight.is_some());
    app.accept_hair_ack(before.revision).unwrap();
    assert_eq!(
        app.hair.state.as_ref().unwrap().revision,
        before.revision + 1
    );
    assert!(app.hair.selected.contains(&(id as usize)));
    assert_eq!(app.lock_at(point, rect).unwrap().0, id);
    assert_eq!(app.hair.acknowledged, Some((before, document)));
}

fn rapid_draw_app() -> (LabApplication, egui::Rect) {
    let (state, document) = fixture();
    let empty = prepare(
        state,
        document,
        "Empty".into(),
        Preparation::Empty,
        &AtomicBool::new(false),
    )
    .unwrap();
    let mut app = LabApplication::new(None, None);
    app.document = Some(Arc::new(empty.document));
    app.cdmw_state = json!({"hair":{"available":true,"materials_ready":true},"replacement":{"comparison":"edit"}});
    app.hydrate_hair(Some(empty.state));
    app.hair.pending_setup = false;
    app.hair.tool = Some(HairTool::Guide);
    app.hair.draw_shape = DrawShape::Circle;
    app.hair.draw_follow_scalp = false;
    let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(960.0, 720.0));
    app.viewport_rect = Some(rect);
    app.camera
        .set_standard_view(crate::camera::StandardView::Top);
    app.camera.frame_positions_in_viewport(
        app.hair
            .state
            .as_ref()
            .unwrap()
            .scalp
            .positions
            .iter()
            .copied()
            .map(Vec3::from),
        rect,
    );
    app.render_hair();
    (app, rect)
}

fn rapid_draw_stroke(
    app: &mut LabApplication,
    rect: egui::Rect,
    index: usize,
    release: bool,
) -> Vec2 {
    let root = Vec3::new(
        -0.10 + (index % 8) as f32 * 0.025,
        0.2,
        -0.06 + (index / 8) as f32 * 0.025,
    );
    let start = app.camera.project(root, rect).unwrap().screen;
    let end = start + Vec2::new(38.0, 24.0);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(start),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryMoved(end),
        rect,
        false,
        false,
        false,
    );
    if release {
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryReleased(end),
            rect,
            false,
            false,
            false,
        );
    }
    app.render_hair();
    end
}

#[test]
fn hair_rapid_draw_preserves_every_stroke_until_ordered_acknowledgements_and_clears_busy() {
    let (mut app, rect) = rapid_draw_app();
    let root = tempfile::tempdir().unwrap();
    app.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "rapid-hair",
        1,
        0,
    ));
    let mut expected = vec![];
    // Deliberately withhold worker polling and host replies during the burst.
    for i in 0..MAX_PENDING_HAIR_EDITS {
        assert!(
            app.hair_draw_input_ready(),
            "stroke {i}: {}",
            app.hair.feedback
        );
        rapid_draw_stroke(&mut app, rect, i, true);
        let state = app.hair.state.as_ref().unwrap();
        assert_eq!(state.guides.len(), i + 1);
        expected.push(state.guides.clone());
        let owners: HashSet<_> = app
            .hair
            .scene
            .as_ref()
            .unwrap()
            .vertex_locks
            .iter()
            .flatten()
            .copied()
            .collect();
        assert_eq!(
            owners.len(),
            i + 1,
            "completed strokes must remain visible while queued"
        );
    }
    assert!(!app.hair_draw_input_ready(), "backlog must remain bounded");
    rapid_draw_stroke(&mut app, rect, 0, true);
    assert_eq!(
        app.hair.state.as_ref().unwrap().guides.len(),
        expected.len()
    );
    let deadline = Instant::now() + std::time::Duration::from_secs(60);
    let mut accepted = 0;
    while app.hair.preparing() || app.cdmw_busy() {
        assert!(
            Instant::now() < deadline,
            "{} / {}",
            app.status,
            app.hair.feedback
        );
        app.poll_hair();
        app.render_hair();
        if let Some(prepared) = &app.hair.inflight {
            assert_eq!(prepared.state.guides, expected[accepted]);
            let hair_revision = prepared.state.revision;
            let request_id = app.cdmw_pending_request.as_ref().unwrap().request_id;
            accepted += 1;
            let revision = accepted as u64;
            app.handle_cdmw_result("transaction_result", request_id, revision, true,
                json!({"session_id":"rapid-hair", "base_revision":revision, "hair_ack":hair_revision,
                    "undo_count":accepted, "redo_count":0, "history_cursor":accepted}), "");
            assert!(!app.cdmw_exit_requested, "{}", app.status);
        }
        std::thread::sleep(std::time::Duration::from_millis(1));
    }
    assert_eq!(accepted, expected.len());
    assert_eq!(
        app.hair.state.as_ref().unwrap().guides,
        *expected.last().unwrap()
    );
    assert_eq!(app.cdmw_state["undo_count"], expected.len());
    assert!(app.hair_draw_input_ready());
    assert!(!app.hair.saving() && !app.hair.preparing() && !app.cdmw_busy());
}

#[test]
fn hair_rapid_draw_worker_completion_keeps_the_next_active_stroke_and_vertex_ownership() {
    let (mut app, rect) = rapid_draw_app();
    rapid_draw_stroke(&mut app, rect, 0, true);
    let end = rapid_draw_stroke(&mut app, rect, 1, false);
    let guides = app.hair.stroke.as_ref().unwrap().guides.clone();
    await_hair(&mut app);
    assert_eq!(app.hair.stroke.as_ref().unwrap().guides, guides);
    assert!(
        !app.hair.stroke.as_ref().unwrap().locks[0]
            .vertices
            .is_empty()
    );
    assert!(
        app.hair.stroke.as_ref().unwrap().locks[1]
            .vertices
            .is_empty()
    );
    let owners: HashSet<_> = app
        .hair
        .scene
        .as_ref()
        .unwrap()
        .vertex_locks
        .iter()
        .flatten()
        .copied()
        .collect();
    assert_eq!(owners.len(), 2);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(end),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    assert_eq!(app.hair.state.as_ref().unwrap().guides, guides);
    assert!(
        app.hair
            .state
            .as_ref()
            .unwrap()
            .locks
            .iter()
            .all(|l| !l.vertices.is_empty())
    );
    assert!(!app.hair.preparing());
}

#[test]
fn hair_rapid_draw_lost_release_cancels_local_stroke_without_showing_save_progress() {
    let (mut app, rect) = rapid_draw_app();
    let before = app.hair.state.clone();
    rapid_draw_stroke(&mut app, rect, 0, false);
    assert!(app.hair.preparing());
    assert!(!app.hair.saving(), "a local drag is not a background save");
    app.raw_primary_captured = true;
    let ctx = egui::Context::default();
    let mut output = ctx.run_ui(
        egui::RawInput {
            screen_rect: Some(rect),
            ..Default::default()
        },
        |ui| {
            app.handle_hair_input(ui, rect);
        },
    );
    output.textures_delta.clear();
    assert!(!app.hair.preparing());
    assert_eq!(app.hair.state, before);
    assert!(app.hair.stroke_start.is_none());
    assert!(!app.raw_primary_captured);
}

#[test]
fn hair_rapid_draw_switching_to_select_clears_an_abandoned_stroke_on_release() {
    let (mut app, rect) = rapid_draw_app();
    let before = app.hair.state.clone();
    let end = rapid_draw_stroke(&mut app, rect, 0, false);
    app.hair.tool = Some(HairTool::Select);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(end),
        rect,
        false,
        false,
        false,
    );
    assert!(app.hair.stroke_start.is_none());
    let ctx = egui::Context::default();
    let mut output = ctx.run_ui(
        egui::RawInput {
            screen_rect: Some(rect),
            ..Default::default()
        },
        |ui| {
            app.handle_hair_input(ui, rect);
        },
    );
    output.textures_delta.clear();
    assert!(!app.hair.preparing());
    assert_eq!(app.hair.state, before);
}

#[test]
fn hair_rapid_draw_resumes_motion_after_consecutive_strokes() {
    let (mut app, rect) = rapid_draw_app();
    // This models a paused procedural pose carried into a burst of Draws.
    app.hair.playing = true;
    rapid_draw_stroke(&mut app, rect, 0, true);
    assert!(app.hair.restart_after_stroke);
    rapid_draw_stroke(&mut app, rect, 1, true);
    assert!(app.hair.restart_after_stroke);
    await_hair(&mut app);
    assert!(app.hair.playing, "{}", app.hair.feedback);
    assert!(!app.hair.restart_after_stroke);
}

#[test]
fn hair_rapid_draw_respects_memory_history_and_finish_barriers() {
    let (mut app, rect) = rapid_draw_app();
    rapid_draw_stroke(&mut app, rect, 0, true);
    assert!(app.hair_draw_input_ready());
    let bytes = app.hair.job.as_ref().unwrap().retained_bytes;
    app.hair.job.as_mut().unwrap().retained_bytes = MAX_PENDING_HAIR_BYTES;
    assert!(
        !app.hair_draw_input_ready(),
        "large pending snapshots must bound memory"
    );
    app.hair.job.as_mut().unwrap().retained_bytes = bytes;
    app.hair.pending_finish = true;
    assert!(!app.hair_draw_input_ready());
    app.hair.pending_finish = false;
    assert!(app.defer_hair_history(false));
    assert!(!app.hair_draw_input_ready());
    await_hair(&mut app);
    assert!(app.hair_draw_input_ready());
    assert!(!app.hair.preparing());
}

#[test]
fn hair_rapid_draw_failed_preparation_cancels_newer_stroke_and_restores_acknowledged_scene() {
    let (mut app, rect) = rapid_draw_app();
    let before = app.hair.state.clone();
    let (sender, receiver) = std::sync::mpsc::sync_channel(1);
    let handle = std::thread::spawn(move || {
        sender
            .send(Err("Owned preparation failure".into()))
            .unwrap();
    });
    app.hair.job = Some(HairJob {
        revision: app.hair.generation,
        drawing: true,
        retained_bytes: 0,
        cancel: Arc::new(AtomicBool::new(false)),
        receiver,
        handle,
    });
    app.hair.topology_busy = true;
    rapid_draw_stroke(&mut app, rect, 0, false);
    assert!(app.hair.stroke.is_some());
    await_hair(&mut app);
    assert_eq!(app.hair.state, before);
    assert!(!app.hair.preparing());
    assert!(app.hair.stroke_start.is_none());
    assert_eq!(app.hair.feedback, "Owned preparation failure");
}

#[test]
fn hair_legacy_generated_cards_refine_on_groom_while_imported_topology_stays_intact() {
    let (mut state, document) = fixture();
    let root = Attachment {
        triangle: 0,
        barycentric: [1.0, 0.0, 0.0],
    };
    let start = state.scalp.point(&root).unwrap();
    state.guides.push(hair::Guide {
        root,
        group: 0,
        points: [
            [0.0, 0.0, 0.0],
            [0.0, 0.03, 0.0],
            [0.02, 0.05, 0.0],
            [0.06, 0.05, 0.0],
        ]
        .map(|p| (start + Vec3::from(p)).to_array())
        .to_vec(),
        pinned: vec![true, true, false, false],
    });
    state.groups[0].mode = GroupMode::Existing;
    hair::bind_existing(
        &mut state,
        0,
        &document.lods[0].submeshes[0].positions,
        &AtomicBool::new(false),
    )
    .unwrap();
    let existing = prepare(
        state.clone(),
        document.clone(),
        "Groom imported hair".into(),
        Preparation::Deform,
        &AtomicBool::new(false),
    )
    .unwrap();
    assert_eq!(
        existing.document.lods[0].submeshes[0].indices,
        document.lods[0].submeshes[0].indices
    );
    assert_eq!(
        existing.document.lods[0].submeshes[0].uvs,
        document.lods[0].submeshes[0].uvs
    );
    assert!(existing.state.bindings.iter().all(|b| !b.smooth));
    state.groups[0].mode = GroupMode::Generated;
    locks::synchronize_generated(&mut state);
    let untouched = prepare(
        state.clone(),
        document.clone(),
        "Paint physics".into(),
        Preparation::Metadata,
        &AtomicBool::new(false),
    )
    .unwrap();
    assert_eq!(untouched.document, document);
    let refined = prepare(
        state.clone(),
        document.clone(),
        "Groom drawn hair".into(),
        Preparation::Deform,
        &AtomicBool::new(false),
    )
    .unwrap();
    assert_eq!(
        refined.state.guides, state.guides,
        "refinement must preserve shape and physics paint"
    );
    assert!(refined.state.bindings.iter().all(|b| b.smooth));
    assert!(
        refined.document.lods[0].submeshes[0].positions.len()
            > document.lods[0].submeshes[0].positions.len()
    );
    refined.state.validate().unwrap();
}

#[test]
fn hair_generated_legacy_locks_upgrade_without_regeneration_or_geometry_changes() {
    let (mut app, _) = ready_hair_app();
    let original = app.document.clone();
    let mut old = app.hair.state.clone().unwrap();
    old.locks.clear();
    old.prepared_parts.clear();
    old.revision = 9;
    app.hair = HairEditor::default();
    app.hydrate_hair(Some(old.clone()));
    app.poll_hair();
    assert_eq!(app.document, original);
    assert!(!app.hair.preparing());
    assert_eq!(app.hair.state.as_ref().unwrap().guides, old.guides);
    assert_eq!(
        app.hair.state.as_ref().unwrap().locks.len(),
        old.guides.len()
    );
    assert!(app.hair_motion_reason().is_ok());
}

#[test]
fn hair_conversion_full_snapshot_completes_its_matching_publication() {
    let (mut app, _) = ready_hair_app();
    app.run_hair_action(HairAction::Convert);
    await_hair(&mut app);
    let converted = app.hair.state.clone().unwrap();
    assert!(converted.converted);
    let document = app.hair.preview.clone().unwrap();
    app.hair.inflight = Some(PreparedHair {
        state: converted.clone(),
        document: document.clone(),
        label: "Convert hair to ordinary mesh".into(),
        milliseconds: 1.0,
    });
    assert!(app.hair.preparing());
    app.hydrate_hair(Some(converted.clone()));
    assert!(
        !app.hair.preparing(),
        "An accepted conversion must release Finish and history"
    );
    assert_eq!(
        app.hair.acknowledged,
        Some((converted.clone(), document.clone()))
    );

    // A repeated notification for the current preview cannot acknowledge a
    // different revision still in flight.
    let mut newer = converted.clone();
    newer.revision += 1;
    app.hair.inflight = Some(PreparedHair {
        state: newer,
        document,
        label: "Later edit".into(),
        milliseconds: 1.0,
    });
    app.hydrate_hair(Some(converted));
    assert!(app.hair.inflight.is_some());
}

#[test]
fn hair_history_requests_queue_behind_completed_strokes_without_merging_steps() {
    let (mut app, rect) = ready_hair_app();
    let (point, _) = visible_lock(&app, rect);
    app.hair.tool = Some(HairTool::Move);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryMoved(point + Vec2::X * 5.0),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point + Vec2::X * 5.0),
        rect,
        false,
        false,
        false,
    );
    assert!(app.defer_hair_history(false));
    assert!(app.defer_hair_history(false));
    assert!(app.defer_hair_history(true));
    assert_eq!(
        app.hair.pending_history,
        VecDeque::from([false, false, true])
    );
    assert!(!app.hair_input_ready());
}

#[test]
fn hair_width_and_density_change_only_selected_visible_locks() {
    for existing in [false, true] {
        let (mut app, rect) = ready_hair_app();
        if existing {
            let state = app.hair.state.as_mut().unwrap();
            state.groups[0].mode = GroupMode::Existing;
            for lock in &mut state.locks {
                lock.kind = LockKind::Bound;
            }
        }
        let (_, id) = visible_lock(&app, rect);
        app.hair.selected = HashSet::from([id as usize]);
        let before = app.hair.state.clone().unwrap();
        let geometry = app.hair.scene.as_ref().unwrap().frame.positions.clone();
        app.hair.width = before.groups[0].width * 1.7;
        app.hair.density = 3;
        app.run_hair_action(HairAction::Settings);
        await_hair(&mut app);
        let after = app.hair.state.as_ref().unwrap();
        assert_eq!(
            after.guides, before.guides,
            "Width never moves roots or guides"
        );
        for lock in &after.locks {
            let old = before.locks.iter().find(|l| l.id == lock.id).unwrap();
            if lock.id == id {
                assert!((lock.width_scale - 1.7).abs() < 0.001);
                assert_eq!(lock.cards, if existing { old.cards } else { 3 });
            } else {
                assert_eq!(lock.width_scale, old.width_scale);
                assert_eq!(lock.cards, old.cards);
            }
        }
        assert_ne!(app.hair.scene.as_ref().unwrap().frame.positions, geometry);
    }
}

#[test]
fn hair_brush_strength_depends_on_stroke_distance_not_event_count() {
    for tool in [
        HairTool::Smooth,
        HairTool::Curl,
        HairTool::Clump,
        HairTool::Lengthen,
    ] {
        let stroke = |steps: u32| {
            let (mut app, rect) = ready_hair_app();
            let (point, id) = visible_lock(&app, rect);
            app.hair.selected = HashSet::from([id as usize]);
            app.hair.radius = 160.0;
            app.hair.tool = Some(tool);
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryPressed(point),
                rect,
                false,
                false,
                false,
            );
            for step in 1..=steps {
                app.dispatch_hair_pointer(
                    ViewportPointerEvent::PrimaryMoved(
                        point + Vec2::new(3.0 * step as f32 / steps as f32, 0.0),
                    ),
                    rect,
                    false,
                    false,
                    false,
                );
            }
            app.hair.stroke.clone().unwrap().guides
        };
        let one = stroke(1);
        let many = stroke(12);
        let error = one
            .iter()
            .zip(many)
            .flat_map(|(a, b)| {
                a.points
                    .iter()
                    .zip(b.points)
                    .map(|(p, q)| Vec3::from(*p).distance(Vec3::from(q)))
                    .collect::<Vec<_>>()
            })
            .fold(0.0_f32, f32::max);
        assert!(
            error < 1.0e-5,
            "{tool:?} event frequency changed the stroke by {error}"
        );
    }
}

#[test]
fn hair_draw_subpixel_pointer_events_accumulate_into_a_continuous_stroke() {
    let (mut app, rect, _) = drawn_brush_app();
    app.run_hair_action(HairAction::Empty);
    await_hair(&mut app);
    app.hair.tool = Some(HairTool::Guide);
    app.hair.draw_shape = DrawShape::Freehand;
    let start = app
        .camera
        .project(Vec3::new(-0.06, 0.2, 0.0), rect)
        .unwrap()
        .screen;
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(start),
        rect,
        false,
        false,
        false,
    );
    for i in 1..=400 {
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryMoved(start + Vec2::X * (i as f32 * 0.2)),
            rect,
            false,
            false,
            false,
        );
    }
    let end = start + Vec2::X * 80.0;
    app.render_hair();
    let stroke = app.hair.stroke.as_ref().unwrap();
    assert!((32..=hair::MAX_POINTS).contains(&stroke.guides[0].points.len()));
    let tip = app
        .camera
        .project(Vec3::from(*stroke.guides[0].points.last().unwrap()), rect)
        .unwrap()
        .screen;
    assert!(
        tip.distance(end) < 1.0,
        "slow drawing stalled: {tip:?} versus {end:?}"
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(end),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);
    app.hair.state.as_ref().unwrap().validate().unwrap();
    assert_eq!(app.hair.state.as_ref().unwrap().guides.len(), 1);
}

#[cfg(windows)]
#[test]
#[ignore = "synthetic D3D12 hair drawing and grooming capture; no game assets"]
fn hair_smooth_drawing_and_editing_render_capture() {
    use winit::application::ApplicationHandler;
    use winit::event::WindowEvent;
    use winit::event_loop::{ActiveEventLoop, EventLoop};
    use winit::platform::windows::EventLoopBuilderExtWindows;
    use winit::window::{Window, WindowId};
    #[derive(Default)]
    struct Probe(Option<anyhow::Result<()>>);
    impl ApplicationHandler for Probe {
        fn resumed(&mut self, event_loop: &ActiveEventLoop) {
            self.0 = Some(run(event_loop));
            event_loop.exit();
        }
        fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
    }
    fn capture(
        renderer: &mut WindowRenderer,
        app: &LabApplication,
        name: &str,
    ) -> anyhow::Result<()> {
        renderer.set_snapshot(&app.hair.scene.as_ref().unwrap().frame)?;
        let pixels = renderer.capture_frame(1024, 512, None)?.read_rgba()?;
        assert!(
            pixels
                .chunks_exact(4)
                .filter(|p| p[..3] != [0, 0, 0])
                .count()
                > 1000,
            "the authored hair must actually render"
        );
        if let Ok(root) = std::env::var("CDMW_HAIR_PROBE_OUTPUT") {
            std::fs::create_dir_all(&root)?;
            let file =
                std::fs::File::create(std::path::Path::new(&root).join(format!("{name}.png")))?;
            let mut encoder = png::Encoder::new(file, 1024, 512);
            encoder.set_color(png::ColorType::Rgba);
            encoder.set_depth(png::BitDepth::Eight);
            encoder.write_header()?.write_image_data(&pixels)?;
        }
        Ok(())
    }
    fn run(event_loop: &ActiveEventLoop) -> anyhow::Result<()> {
        let window = std::sync::Arc::new(
            event_loop.create_window(
                Window::default_attributes()
                    .with_visible(false)
                    .with_inner_size(winit::dpi::PhysicalSize::new(1024, 512)),
            )?,
        );
        let mut renderer = pollster::block_on(WindowRenderer::new(window))?;
        renderer.set_clear_colour([0.0, 0.0, 0.0, 1.0]);
        renderer.set_view_mode(ViewMode::Solid);
        let mut view = None;
        for smoothing in [0.0, 0.8] {
            let (mut app, rect, _) = drawn_brush_app();
            app.run_hair_action(HairAction::Empty);
            await_hair(&mut app);
            app.hair.tool = Some(HairTool::Guide);
            app.hair.draw_shape = DrawShape::Freehand;
            app.hair.draw_smoothing = smoothing;
            app.hair.show_reference = false;
            app.render_hair();
            let start = app
                .camera
                .project(Vec3::new(-0.06, 0.2, 0.0), rect)
                .unwrap()
                .screen;
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryPressed(start),
                rect,
                false,
                false,
                false,
            );
            let mut end = start;
            for i in 1..=60 {
                end = start + Vec2::new(i as f32 * 4.0, (i as f32 * 1.7).sin() * 5.0);
                app.dispatch_hair_pointer(
                    ViewportPointerEvent::PrimaryMoved(end),
                    rect,
                    false,
                    false,
                    false,
                );
            }
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryReleased(end),
                rect,
                false,
                false,
                false,
            );
            await_hair(&mut app);
            let points = &app.hair.state.as_ref().unwrap().guides[0].points;
            let root = Vec3::from(points[0]);
            let tip = Vec3::from(*points.last().unwrap());
            let centre = (root + tip) * 0.5;
            let span = root.distance(tip) * 0.65;
            let camera = *view.get_or_insert_with(|| {
                glam::Mat4::orthographic_rh(-span, span, -span * 0.5, span * 0.5, 0.01, 4.0)
                    * glam::Mat4::look_at_rh(centre + Vec3::Y, centre, Vec3::NEG_Z)
            });
            renderer.set_camera(camera);
            capture(
                &mut renderer,
                &app,
                if smoothing == 0.0 {
                    "raw-draw"
                } else {
                    "smooth-draw"
                },
            )?;
            if smoothing == 0.0 {
                app.hair.tool = Some(HairTool::Smooth);
                app.hair.strength = 1.0;
                let point = start.lerp(end, 0.5);
                app.dispatch_hair_pointer(
                    ViewportPointerEvent::PrimaryPressed(point),
                    rect,
                    false,
                    false,
                    false,
                );
                for i in 0..8 {
                    app.dispatch_hair_pointer(
                        ViewportPointerEvent::PrimaryMoved(
                            point + Vec2::X * if i % 2 == 0 { 15.0 } else { 0.0 },
                        ),
                        rect,
                        false,
                        false,
                        false,
                    );
                }
                app.dispatch_hair_pointer(
                    ViewportPointerEvent::PrimaryReleased(point),
                    rect,
                    false,
                    false,
                    false,
                );
                await_hair(&mut app);
                capture(&mut renderer, &app, "smooth-edit")?;
            }
        }
        Ok(())
    }
    let event_loop = EventLoop::builder().with_any_thread(true).build().unwrap();
    let mut probe = Probe::default();
    event_loop.run_app(&mut probe).unwrap();
    probe
        .0
        .expect("probe ran")
        .expect("drawn and groomed cards render");
}

#[test]
fn hair_draw_shape_controls_make_smooth_roots_and_exact_templates() {
    for shape in [
        DrawShape::Freehand,
        DrawShape::Straight,
        DrawShape::Arc,
        DrawShape::Circle,
    ] {
        let (mut app, rect) = ready_hair_app();
        app.run_hair_action(HairAction::Empty);
        await_hair(&mut app);
        app.camera
            .set_standard_view(crate::camera::StandardView::Top);
        app.camera.frame_positions_in_viewport(
            app.hair
                .state
                .as_ref()
                .unwrap()
                .scalp
                .positions
                .iter()
                .copied()
                .map(Vec3::from),
            rect,
        );
        app.hair.tool = Some(HairTool::Guide);
        app.hair.draw_shape = shape;
        let start = app
            .camera
            .project(Vec3::new(-0.06, 0.2, 0.0), rect)
            .unwrap()
            .screen;
        let end = app
            .camera
            .project(Vec3::new(0.06, 0.2, 0.0), rect)
            .unwrap()
            .screen;
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryPressed(start),
            rect,
            false,
            false,
            false,
        );
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryMoved(end),
            rect,
            false,
            false,
            false,
        );
        app.render_hair();
        let frame = app.hair.draw_revision;
        app.render_hair();
        assert_eq!(
            frame, app.hair.draw_revision,
            "idle stroke regenerated geometry"
        );
        let guide = &app.hair.stroke.as_ref().unwrap().guides[0];
        let tangent = (Vec3::from(guide.points[1]) - Vec3::from(guide.points[0])).normalize();
        assert!(
            tangent.y.abs() < 0.2,
            "{shape:?} lifted a root stem: {tangent:?}"
        );
        let screen: Vec<_> = guide
            .points
            .iter()
            .map(|p| app.camera.project(Vec3::from(*p), rect).unwrap().screen)
            .collect();
        assert!((32..=hair::MAX_POINTS).contains(&screen.len()), "{shape:?}");
        match shape {
            DrawShape::Straight | DrawShape::Freehand => {
                assert!(screen.iter().all(|p| (p.y - start.y).abs() < 0.2));
                assert!(
                    screen.last().unwrap().distance(end) < 2.0,
                    "{shape:?} tip drift: {}",
                    screen.last().unwrap().distance(end)
                );
            }
            DrawShape::Arc => {
                assert!(
                    screen
                        .iter()
                        .map(|p| (p.y - start.y).abs())
                        .fold(0.0_f32, f32::max)
                        > 20.0
                );
                assert!(
                    screen.last().unwrap().distance(end) < 2.0,
                    "{shape:?} tip drift: {}",
                    screen.last().unwrap().distance(end)
                );
            }
            DrawShape::Circle => {
                let centre = (start + end) * 0.5;
                let radius = start.distance(end) * 0.5;
                assert!(
                    screen
                        .iter()
                        .all(|p| (p.distance(centre) - radius).abs() < 2.0)
                );
                assert!(screen.last().unwrap().distance(start) < 2.0);
            }
        }
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryReleased(end),
            rect,
            false,
            false,
            false,
        );
        await_hair(&mut app);
        assert_eq!(
            app.hair.state.as_ref().unwrap().guides.len(),
            1,
            "{}",
            app.hair.feedback
        );
        app.hair.state.as_ref().unwrap().validate().unwrap();
        let state = app.hair.state.as_ref().unwrap();
        assert!((32..=hair::MAX_POINTS).contains(&state.guides[0].points.len()));
        assert!(state.bindings.iter().all(|b| b.smooth));
        assert!(
            state.bindings.iter().any(|b| b.t > 0.0 && b.t < 1.0),
            "cards need rows between physics points"
        );
        let restored: HairState =
            serde_json::from_value(serde_json::to_value(state).unwrap()).unwrap();
        assert_eq!(restored, *state);
        let mut legacy = serde_json::to_value(&state.bindings[0]).unwrap();
        legacy.as_object_mut().unwrap().remove("smooth");
        assert!(
            !serde_json::from_value::<hair::VertexBinding>(legacy)
                .unwrap()
                .smooth
        );
    }
}

#[test]
fn hair_move_grab_falloff_is_smooth_pinned_and_independent_of_event_count() {
    let mut outcomes = vec![];
    for events in [1, 30] {
        let (mut app, rect) = ready_hair_app();
        let (screen, id) = visible_lock(&app, rect);
        app.hair.tool = Some(HairTool::Move);
        app.hair.move_reach = 0.35;
        let before = app.hair.state.as_ref().unwrap().clone();
        app.dispatch_hair_pointer(
            ViewportPointerEvent::PrimaryPressed(screen),
            rect,
            false,
            false,
            false,
        );
        for i in 1..=events {
            app.dispatch_hair_pointer(
                ViewportPointerEvent::PrimaryMoved(
                    screen + Vec2::new(45.0, -20.0) * (i as f32 / events as f32),
                ),
                rect,
                false,
                false,
                false,
            );
        }
        let after = app.hair.stroke.as_ref().unwrap();
        let gi = after
            .locks
            .iter()
            .find(|l| l.id == id)
            .unwrap()
            .guide
            .unwrap() as usize;
        assert_eq!(before.guides[gi].points[0], after.guides[gi].points[0]);
        assert_ne!(before.guides[gi].points, after.guides[gi].points);
        for (i, guide) in after.guides.iter().enumerate().filter(|(i, _)| *i != gi) {
            assert_eq!(guide.points, before.guides[i].points);
        }
        outcomes.push(after.guides[gi].points.clone());
    }
    assert_eq!(
        outcomes[0], outcomes[1],
        "Move depends on mouse event frequency"
    );
}

#[path = "cdmw_hair_shape_probe.rs"]
mod shape_probe;

#[test]
fn hair_shape_picker_and_follow_scalp_checkbox_drive_the_live_tool() {
    let (mut app, _) = ready_hair_app();
    app.hair.tool = Some(HairTool::Guide);
    let ctx = egui::Context::default();
    let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(500.0, 1800.0));
    let frame = |app: &mut LabApplication, events| {
        let mut output = ctx.run_ui(
            egui::RawInput {
                screen_rect: Some(rect),
                events,
                ..Default::default()
            },
            |ui| {
                app.draw_hair_controls(ui, &mut vec![]);
            },
        );
        output.textures_delta.clear();
        output
    };
    for (name, expected) in [
        ("Straight", DrawShape::Straight),
        ("Arc", DrawShape::Arc),
        ("Circle", DrawShape::Circle),
        ("Freehand", DrawShape::Freehand),
    ] {
        let output = frame(&mut app, vec![]);
        let point = output
            .shapes
            .iter()
            .find_map(|s| match &s.shape {
                egui::Shape::Text(text) if text.galley.job.text == name => {
                    Some(text.pos + text.galley.rect.center().to_vec2())
                }
                _ => None,
            })
            .unwrap();
        for pressed in [true, false] {
            frame(
                &mut app,
                vec![
                    egui::Event::PointerMoved(point),
                    egui::Event::PointerButton {
                        pos: point,
                        button: egui::PointerButton::Primary,
                        pressed,
                        modifiers: egui::Modifiers::NONE,
                    },
                ],
            );
        }
        assert_eq!(app.hair.draw_shape, expected);
        assert_eq!(app.hair.draw_follow_scalp, expected == DrawShape::Freehand);
    }
    let output = frame(&mut app, vec![]);
    let point = output
        .shapes
        .iter()
        .find_map(|s| match &s.shape {
            egui::Shape::Text(text) if text.galley.job.text == "Follow scalp" => {
                Some(text.pos + text.galley.rect.center().to_vec2())
            }
            _ => None,
        })
        .unwrap();
    for pressed in [true, false] {
        frame(
            &mut app,
            vec![
                egui::Event::PointerMoved(point),
                egui::Event::PointerButton {
                    pos: point,
                    button: egui::PointerButton::Primary,
                    pressed,
                    modifiers: egui::Modifiers::NONE,
                },
            ],
        );
    }
    assert!(!app.hair.draw_follow_scalp);
}

#[test]
fn hair_prepared_sections_keep_root_and_rigid_correction_controls() {
    let (mut app, _) = ready_hair_app();
    let state = app.hair.state.as_mut().unwrap();
    state.groups[0].mode = GroupMode::Existing;
    for lock in &mut state.locks {
        lock.kind = LockKind::Bound;
    }
    let selected = state.locks[0].id;
    app.hair.selected = HashSet::from([selected as usize]);
    let ctx = egui::Context::default();
    ctx.all_styles_mut(|style| style.animation_time = 0.0);
    let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(600.0, 1800.0));
    let frame = |app: &mut LabApplication, events| {
        let mut actions = vec![];
        let mut output = ctx.run_ui(
            egui::RawInput {
                screen_rect: Some(rect),
                events,
                ..Default::default()
            },
            |ui| app.draw_hair_controls(ui, &mut actions),
        );
        output.textures_delta.clear();
        (output, actions)
    };
    let click = |app: &mut LabApplication, label: &str| {
        let (output, _) = frame(app, vec![]);
        let point = output
            .shapes
            .iter()
            .find_map(|shape| match &shape.shape {
                egui::Shape::Text(text) if text.galley.job.text == label => {
                    Some(text.pos + text.galley.rect.center().to_vec2())
                }
                _ => None,
            })
            .unwrap_or_else(|| panic!("Missing hair control: {label}"));
        let mut actions = vec![];
        for pressed in [true, false] {
            actions.extend(
                frame(
                    app,
                    vec![
                        egui::Event::PointerMoved(point),
                        egui::Event::PointerButton {
                            pos: point,
                            button: egui::PointerButton::Primary,
                            pressed,
                            modifiers: egui::Modifiers::NONE,
                        },
                    ],
                )
                .1,
            );
        }
        actions
    };
    click(&mut app, "Prepare sections for grooming");
    click(&mut app, "Set root / group selected sections");
    assert_eq!(app.hair.tool, Some(HairTool::Root));
    let actions = click(&mut app, "Mark selected scalp sections as rigid");
    assert!(
        actions
            .iter()
            .any(|action| matches!(action, UiAction::Hair(HairAction::Rigid)))
    );
    app.run_hair_action(HairAction::Rigid);
    await_hair(&mut app);
    assert_eq!(
        app.hair
            .state
            .as_ref()
            .unwrap()
            .locks
            .iter()
            .find(|l| l.id == selected)
            .unwrap()
            .kind,
        LockKind::Rigid
    );
    app.hair.tool = Some(HairTool::Select);
    click(&mut app, "Set root / group selected sections");
    assert_eq!(app.hair.tool, Some(HairTool::Root));
}

fn press_hair_shortcut(
    app: &mut LabApplication,
    key: egui::Key,
    modifiers: egui::Modifiers,
) -> Vec<UiAction> {
    let context = app.egui_context.clone();
    let mut actions = Vec::new();
    let event = egui::Event::Key {
        key,
        physical_key: None,
        pressed: true,
        repeat: false,
        modifiers,
    };
    let mut output = context.run_ui(
        egui::RawInput {
            events: vec![event],
            ..Default::default()
        },
        |_| {
            app.dispatch_cdmw_shortcuts(&context, &mut actions);
        },
    );
    output.textures_delta.clear();
    actions
}

#[test]
fn hair_shortcuts_choose_tools_undo_and_delete_through_the_keymap() {
    use crate::shortcuts::{Binding, ShortcutAction};
    let (mut app, _rect, _point) = drawn_brush_app();
    assert!(app.hair.active());
    app.cdmw_state["authoring_enabled"] = json!(true);
    app.cdmw_state["undo_count"] = json!(1);
    app.shortcut_keymap
        .assign(ShortcutAction::HairComb, 0, Binding::parse("K").unwrap());
    press_hair_shortcut(&mut app, egui::Key::K, egui::Modifiers::NONE);
    assert_eq!(app.hair.tool, Some(HairTool::Comb));
    // Mesh tool keys are not live in the hair editor.
    press_hair_shortcut(&mut app, egui::Key::G, egui::Modifiers::NONE);
    assert_eq!(app.hair.tool, Some(HairTool::Comb));
    let ctrl = egui::Modifiers {
        ctrl: true,
        command: true,
        ..Default::default()
    };
    let actions = press_hair_shortcut(&mut app, egui::Key::Z, ctrl);
    assert!(
        actions
            .iter()
            .any(|action| matches!(action, UiAction::Undo)),
        "{actions:?}"
    );
    app.hair.selected = app
        .hair
        .state
        .as_ref()
        .unwrap()
        .locks
        .iter()
        .map(|lock| lock.id as usize)
        .collect();
    let actions = press_hair_shortcut(&mut app, egui::Key::Delete, egui::Modifiers::NONE);
    assert!(
        actions
            .iter()
            .any(|action| matches!(action, UiAction::Hair(HairAction::DeleteGuides))),
        "{actions:?}"
    );
}

fn hair_click(app: &mut LabApplication, rect: egui::Rect, point: Vec2) {
    for event in [
        ViewportPointerEvent::PrimaryPressed(point),
        ViewportPointerEvent::PrimaryReleased(point),
    ] {
        app.dispatch_hair_pointer(event, rect, false, false, false);
    }
}

#[test]
fn hair_select_click_keeps_the_motion_preview_playing() {
    let (mut app, rect) = ready_hair_app();
    let (point, id) = visible_lock(&app, rect);
    app.hair.tool = Some(HairTool::Select);
    app.hair.playing = true;
    hair_click(&mut app, rect, point);
    assert_eq!(app.hair.selected, HashSet::from([id as usize]));
    assert!(
        app.hair.playing,
        "selecting edits nothing and must not pause the preview"
    );
}

#[test]
fn hair_erase_leaves_no_erased_lock_selected() {
    let (mut app, rect) = ready_hair_app();
    let (point, id) = visible_lock(&app, rect);
    app.hair.tool = Some(HairTool::Erase);
    app.hair.erase_whole_locks = true;
    hair_click(&mut app, rect, point);
    assert!(app.hair.preparing(), "{}", app.hair.feedback);
    assert!(
        app.hair.selected.is_empty(),
        "an erased lock must not stay selected for Delete or Apply to selected locks"
    );
    await_hair(&mut app);
    let state = app.hair.state.as_ref().unwrap();
    assert!(state.locks.iter().all(|lock| lock.id != id));
    assert!(app.hair.selected.is_empty());
}

#[test]
fn hair_root_click_beside_the_head_keeps_the_selection() {
    let (mut app, rect) = ready_hair_app();
    let ids: HashSet<usize> = app
        .hair
        .state
        .as_ref()
        .unwrap()
        .locks
        .iter()
        .take(2)
        .map(|lock| lock.id as usize)
        .collect();
    assert_eq!(ids.len(), 2);
    app.hair.selected = ids.clone();
    app.hair.tool = Some(HairTool::Root);
    hair_click(&mut app, rect, Vec2::new(3.0, 3.0));
    assert_eq!(app.hair.selected, ids, "{}", app.hair.feedback);
    assert_eq!(app.hair.feedback, "Click the scalp to place the root");
    assert!(!app.hair.preparing());
}

#[test]
fn hair_command_waits_for_the_edit_being_prepared() {
    let (mut app, _) = ready_hair_app();
    // A stroke is in progress: the host's hair does not have it yet.
    app.hair.stroke = app.hair.state.clone();
    app.handle_actions(vec![UiAction::CdmwCommand {
        command: "hair_color",
        arguments: json!({"color": [120, 80, 40]}),
        label: "Hair color",
    }]);
    assert_eq!(
        app.hair.feedback,
        "Wait for the current hair edit to finish, then try again."
    );
    assert!(app.hair.stroke.is_some() && !app.cdmw_busy());
    // The editor's own request for the character at the start of a session is never held back.
    app.hair.feedback.clear();
    app.handle_actions(vec![UiAction::CdmwCommand {
        command: "hair_begin",
        arguments: json!({"mode": "generated"}),
        label: "Loading character",
    }]);
    assert!(app.hair.feedback.is_empty());
}

#[test]
fn hair_draw_beside_the_head_says_where_to_start() {
    let (mut app, rect) = ready_hair_app();
    app.hair.tool = Some(HairTool::Guide);
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(Vec2::new(3.0, 3.0)),
        rect,
        false,
        false,
        false,
    );
    assert_eq!(app.hair.feedback, "Start the stroke on the scalp");
    assert!(app.hair.drawing.is_empty());
    assert!(app.cancel_hair_stroke());
}

#[test]
fn hair_lock_uv_rect_overrides_group_atlas() {
    let (mut app, _) = ready_hair_app();
    let target_lock_id = app.hair.state.as_ref().unwrap().locks[0].id;
    let custom_rect = [0.25_f32, 0.5, 0.5, 0.75];
    app.hair.selected = HashSet::from([target_lock_id as usize]);
    app.run_hair_action(HairAction::LockUv(Some(custom_rect)));
    await_hair(&mut app);

    let state = app.hair.state.as_ref().unwrap();
    let updated = state.locks.iter().find(|l| l.id == target_lock_id).unwrap();
    assert_eq!(updated.uv_rect, Some(custom_rect));
    let submesh = &app.hair.preview.as_ref().unwrap().lods[0].submeshes[updated.part as usize];
    assert!(!updated.vertices.is_empty());
    for &vertex in &updated.vertices {
        let [u, v] = submesh.uvs[vertex as usize];
        assert!(
            (0.249..=0.501).contains(&u) && (0.499..=0.751).contains(&v),
            "expected custom UV rect for lock {target_lock_id}, got [{u}, {v}]"
        );
    }
}

#[test]
fn hair_hybrid_draw_on_existing_preserves_donor_and_simulates() {
    let (mut state, mut document) = fixture();
    let part = &mut document.lods[0].submeshes[0];
    part.positions = vec![
        [-0.02, 0.19, 0.0],
        [0.02, 0.19, 0.0],
        [0.02, 0.15, 0.02],
        [-0.02, 0.15, 0.02],
    ];
    part.normals = vec![[0.0, 0.0, 1.0]; 4];
    part.uvs = vec![[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]];
    part.indices = vec![0, 1, 2, 0, 2, 3];
    part.source_vertex_indices = vec![0, 1, 2, 3];
    state.groups[0].mode = GroupMode::Existing;
    state.locks.push(locks::HairLock {
        id: 1,
        part: 0,
        guide: None,
        vertices: vec![0, 1, 2, 3],
        kind: LockKind::Rigid,
        mirrored: None,
        width_scale: 1.0,
        cards: 0,
        uv_rect: None,
    });
    state.next_lock_id = 2;
    state.prepared_parts = vec![0];
    state.vertex_sources.insert(0, vec![0, 1, 2, 3]);

    let mut app = LabApplication::new(None, None);
    app.document = Some(Arc::new(document));
    app.cdmw_state = json!({"hair":{"available":true,"materials_ready":true},"replacement":{"comparison":"edit"}});
    app.hydrate_hair(Some(state));
    app.hair.pending_setup = false;
    let rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1920.0, 1080.0));
    app.viewport_rect = Some(rect);
    app.camera
        .set_standard_view(crate::camera::StandardView::Top);
    app.camera.frame_positions_in_viewport(
        app.hair
            .state
            .as_ref()
            .unwrap()
            .scalp
            .positions
            .iter()
            .copied()
            .map(Vec3::from),
        rect,
    );
    app.render_hair();

    app.hair.tool = Some(HairTool::Guide);
    let center = {
        let scalp = &app.hair.state.as_ref().unwrap().scalp;
        let face = scalp.triangles[scalp.triangles.len() / 2];
        (Vec3::from(scalp.positions[face[0] as usize])
            + Vec3::from(scalp.positions[face[1] as usize])
            + Vec3::from(scalp.positions[face[2] as usize]))
            / 3.0
    };
    let point = app.camera.project(center, rect).unwrap().screen;
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryPressed(point),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryMoved(point + Vec2::new(40.0, 80.0)),
        rect,
        false,
        false,
        false,
    );
    app.dispatch_hair_pointer(
        ViewportPointerEvent::PrimaryReleased(point + Vec2::new(40.0, 80.0)),
        rect,
        false,
        false,
        false,
    );
    await_hair(&mut app);

    let after = app.hair.state.as_ref().unwrap();
    assert!(
        after
            .locks
            .iter()
            .any(|l| l.kind == LockKind::Rigid && l.vertices == vec![0, 1, 2, 3]),
        "feedback: {}",
        app.hair.feedback
    );
    let drawn = after
        .locks
        .iter()
        .find(|l| l.kind == LockKind::Generated)
        .unwrap_or_else(|| {
            panic!(
                "missing drawn hybrid lock (feedback: {}, drawing_len: {}, guides: {})",
                app.hair.feedback,
                app.hair.drawing.len(),
                after.guides.len()
            )
        });
    assert!(!drawn.vertices.is_empty() && drawn.vertices.iter().all(|&v| v >= 4));
    let submesh = &app.hair.preview.as_ref().unwrap().lods[0].submeshes[0];
    assert_eq!(&submesh.source_vertex_indices[..4], &[0, 1, 2, 3]);
    assert!(
        submesh.source_vertex_indices[4..]
            .iter()
            .all(|&src| src == -1)
    );
    assert_eq!(
        after.vertex_sources.get(&0),
        Some(&submesh.source_vertex_indices)
    );
    assert!(Simulation::new(after).is_ok());
    assert!(app.hair_motion_reason().is_ok());
}

#[test]
fn hair_drawing_a_lock_keeps_the_donor_scalp_cap() {
    let (mut state, mut document) = fixture();
    let mut scalp_cap = document.lods[0].submeshes[0].clone();
    scalp_cap.name = "phm_00_Hair_Base_01".into();
    scalp_cap.positions = vec![[0.0, 0.2, 0.0], [0.02, 0.2, 0.0], [0.0, 0.2, 0.02]];
    scalp_cap.normals = vec![[0.0, 1.0, 0.0]; 3];
    scalp_cap.uvs = vec![[0.1, 0.1]; 3];
    scalp_cap.indices = vec![0, 1, 2];
    scalp_cap.source_vertex_indices = vec![0, 1, 2];
    document.lods[0].submeshes.push(scalp_cap);
    state.groups.push(HairGroup {
        id: 1,
        name: "phm_00_Hair_Base_01".into(),
        part: 1,
        mode: GroupMode::Existing,
        width: 0.02,
        cards_per_guide: 6,
        uv_rect: [0.0, 0.0, 1.0, 1.0],
        tip_at_v_min: false,
        starter_strips: vec![],
    });
    state.locks.push(locks::HairLock {
        id: 1,
        part: 1,
        guide: None,
        vertices: vec![0, 1, 2],
        kind: LockKind::Rigid,
        mirrored: None,
        width_scale: 1.0,
        cards: 0,
        uv_rect: None,
    });
    state.next_lock_id = 2;
    state.prepared_parts = vec![1];
    state.vertex_sources.insert(1, vec![0, 1, 2]);

    let mut app = LabApplication::new(None, None);
    app.document = Some(Arc::new(document));
    app.cdmw_state = json!({"hair":{"available":true,"materials_ready":true},"replacement":{"comparison":"edit"}});
    state.revision = 0;
    app.hydrate_hair(Some(state));
    app.poll_hair();
    await_hair(&mut app);
    assert_eq!(app.hair.tool, Some(HairTool::Guide));
    assert!(app.hair.state.as_ref().unwrap().guides.is_empty());
    let mut drawn = app.hair.state.clone().unwrap();
    add_test_guide(&mut drawn, 200);
    app.queue_hair(drawn, "Draw", Preparation::Draw);
    await_hair(&mut app);

    let after = app.hair.state.as_ref().unwrap();
    assert!(!after.guides.is_empty());
    assert!(
        after
            .locks
            .iter()
            .any(|l| l.part == 0 && l.kind == LockKind::Generated && !l.vertices.is_empty())
    );
    assert!(
        after
            .locks
            .iter()
            .any(|l| l.part == 1 && l.kind == LockKind::Rigid && l.vertices == vec![0, 1, 2])
    );
    let doc = app.hair.preview.as_ref().unwrap();
    assert!(!doc.lods[0].submeshes[0].positions.is_empty());
    assert_eq!(doc.lods[0].submeshes[1].positions.len(), 3);

    // Reusing the same target must clear only the hand-drawn cards.
    let saved = after.clone();
    let saved_mesh = doc.clone();
    app.hair.start_empty_requested = true;
    app.poll_hair();
    await_hair(&mut app);
    let cleared = app.hair.state.as_ref().unwrap();
    assert!(cleared.guides.is_empty());
    assert_eq!(cleared.locks.len(), 1);
    assert_eq!(cleared.locks[0].kind, LockKind::Rigid);
    let parts = &app.hair.preview.as_ref().unwrap().lods[0].submeshes;
    assert!(parts[0].positions.is_empty());
    assert_eq!(parts[1].positions.len(), 3);
    assert_eq!(app.hair.scene.as_ref().unwrap().reference_start, 3);
    app.document = Some(Arc::new(saved_mesh));
    app.hydrate_hair(Some(saved.clone()));
    app.poll_hair();
    assert_eq!(app.hair.state.as_ref(), Some(&saved));
    assert!(!app.hair.preparing());
}

#[test]
fn hair_draw_point_count_follows_stroke_length_within_budget() {
    let line = |length: f32| -> Vec<[f32; 3]> {
        (0..=100)
            .map(|i| [0.0, length * i as f32 / 100.0, 0.0])
            .collect()
    };
    // Short and medium locks no longer cost the full 64-point budget.
    assert_eq!(input::draw_point_count(&line(0.05), 0.01), 32);
    assert_eq!(input::draw_point_count(&line(0.3), 0.01), 32);
    assert!((50..=53).contains(&input::draw_point_count(&line(0.5), 0.01)));
    assert_eq!(input::draw_point_count(&line(2.0), 0.01), hair::MAX_POINTS);
    // A 32-point lock with six cards at three sections per segment, the
    // default Draw, leaves room for dozens of locks in one PAC part.
    let cost = hair::lock_vertices(32, 6, 3);
    assert_eq!(cost, 1_128);
    assert!(hair::MAX_PART_VERTICES / cost >= 58);
}

#[test]
fn converted_hair_keeps_bust_reference_and_appearance_controls() {
    let (mut state, document) = fixture();
    let mut app = LabApplication::new(None, None);
    app.document = Some(Arc::new(document));
    app.cdmw_state = json!({"hair":{"available":true,"materials_ready":true,
        "texture_slots":[{"role":"base_color","path":"a.dds"}],"textures":["a.dds"]},
        "replacement":{"comparison":"edit"}});
    app.hydrate_hair(Some(state.clone()));
    assert!(
        !app.cdmw_reference_pieces
            .iter()
            .any(|p| p.index == HAIR_REFERENCE_PIECE)
    );
    state.converted = true;
    state.revision += 1;
    app.hydrate_hair(Some(state.clone()));
    let piece = app
        .cdmw_reference_pieces
        .iter_mut()
        .find(|p| p.index == HAIR_REFERENCE_PIECE)
        .expect("converted hair shows the fitting bust");
    assert!(piece.visible);
    assert_eq!(piece.snapshot.positions.len(), state.scalp.positions.len());
    // The viewer's choice survives the next host publication.
    piece.visible = false;
    state.revision += 1;
    app.hydrate_hair(Some(state.clone()));
    assert!(
        app.cdmw_reference_pieces
            .iter()
            .any(|p| p.index == HAIR_REFERENCE_PIECE && !p.visible)
    );
    // Hair colour and DDS editing stay available after conversion.
    let ctx = egui::Context::default();
    let mut actions = vec![];
    let mut output = ctx.run_ui(
        egui::RawInput {
            screen_rect: Some(egui::Rect::from_min_size(
                egui::Pos2::ZERO,
                egui::vec2(400.0, 900.0),
            )),
            ..Default::default()
        },
        |ui| app.draw_hair_controls(ui, &mut actions),
    );
    output.textures_delta.clear();
    assert!(actions.is_empty());
    let labels: Vec<_> = output
        .shapes
        .iter()
        .filter_map(|shape| match &shape.shape {
            egui::Shape::Text(text) => Some(text.galley.job.text.clone()),
            _ => None,
        })
        .collect();
    assert!(
        labels
            .iter()
            .any(|l| l.contains("Converted to ordinary mesh")),
        "{labels:?}"
    );
    assert!(labels.iter().any(|l| l == "Appearance"), "{labels:?}");
    // Undo back to editable hair removes the piece; the hair scene draws the bust.
    state.converted = false;
    state.revision += 1;
    app.hydrate_hair(Some(state));
    assert!(
        !app.cdmw_reference_pieces
            .iter()
            .any(|p| p.index == HAIR_REFERENCE_PIECE)
    );
}

#[test]
fn hybrid_budget_counts_only_surviving_original_vertices() {
    let (mut state, mut document) = fixture();
    state.groups[0].mode = GroupMode::Existing;
    document.lods[0].submeshes[0].source_vertex_indices = vec![0, 1, -1];
    let reserved = geometry::reserved_original_vertices(&state, &document);
    assert_eq!(reserved.get(&0), Some(&2));
}

#[test]
fn failed_hair_job_preserves_previous_acknowledged_revision() {
    let (mut state, document) = fixture();
    let root = tempfile::tempdir().unwrap();
    let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "hair-fail-ack", 1, 0);
    let mut app = LabApplication::new_cdmw(bridge, document.clone(), None).unwrap();
    state.revision = 7;
    app.hair.state = Some(state.clone());
    app.hair.acknowledged = Some((state.clone(), document.clone()));
    app.hair.generation = 8;

    let mut candidate = state;
    candidate.revision = 8;
    app.hair.inflight = Some(PreparedHair {
        state: candidate,
        document,
        label: "Edit".to_owned(),
        milliseconds: 0.0,
    });
    let (tx, rx) = std::sync::mpsc::channel();
    tx.send(Err("failed build".to_owned())).unwrap();
    let handle = std::thread::spawn(|| {});
    while !handle.is_finished() {
        std::thread::yield_now();
    }
    app.hair.job = Some(HairJob {
        revision: 8,
        drawing: false,
        retained_bytes: 0,
        cancel: Arc::new(AtomicBool::new(false)),
        receiver: rx,
        handle,
    });

    app.poll_hair();
    assert_eq!(
        app.hair.acknowledged.as_ref().map(|(s, _)| s.revision),
        Some(7),
        "failed hair job must not advance acknowledged state"
    );
    assert_eq!(app.hair.state.as_ref().map(|s| s.revision), Some(7));
}
