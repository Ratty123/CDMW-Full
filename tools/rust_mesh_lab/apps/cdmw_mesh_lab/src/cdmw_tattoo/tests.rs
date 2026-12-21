use super::*;
use crate::cdmw_tattoo_bake::GAME_INK_RGB;
use cdmw_formats::{MeshDocument, MeshFormat, MeshLod, SourceRange, Submesh};

const RADIUS: f32 = 0.04;
const RINGS: usize = 21;
const SIDES: usize = 48;

/// One end of a limb: a tube along Y from `low` to `high`, unrolled into `chart`
/// (u, v, width, height) of the tattoo sheet, turned a quarter when `turned`.
fn tube(
    name: &str,
    x: f32,
    low: f32,
    high: f32,
    chart: [f32; 4],
    turned: bool,
) -> (Submesh, Vec<[f32; 2]>) {
    let (mut positions, mut normals, mut uvs, mut sheet) = (vec![], vec![], vec![], vec![]);
    for ring in 0..RINGS {
        for side in 0..=SIDES {
            let along = ring as f32 / (RINGS - 1) as f32;
            let around = side as f32 / SIDES as f32;
            // The tube is cut open at the back, away from +Z.
            let (sin, cos) = ((around - 0.5) * std::f32::consts::TAU).sin_cos();
            normals.push([sin, 0.0, cos]);
            positions.push([x + sin * RADIUS, low + (high - low) * along, cos * RADIUS]);
            uvs.push([around, 1.0 - along]);
            let (s, t) = if turned {
                (along, around)
            } else {
                (around, along)
            };
            sheet.push([chart[0] + chart[2] * s, chart[1] + chart[3] * t]);
        }
    }
    let mut indices = Vec::new();
    let row = (SIDES + 1) as u32;
    for ring in 0..(RINGS - 1) as u32 {
        for side in 0..SIDES as u32 {
            let a = ring * row + side;
            indices.extend([a, a + 1, a + row, a + 1, a + row + 1, a + row]);
        }
    }
    let count = positions.len();
    let submesh = Submesh {
        name: name.to_owned(),
        material: name.to_owned(),
        positions,
        normals,
        uvs,
        indices,
        source_vertex_indices: (0..count as i32).collect(),
        shader_masks: Vec::new(),
        tangents: Vec::new(),
        source_range: SourceRange {
            offset: 0,
            length: 0,
        },
        vertex_stride: 40,
        layout: "test".to_owned(),
    };
    (submesh, sheet)
}

/// Two arms at x = ±0.3, each cut at y = 0.2 into an arm and a hand part whose charts lie
/// apart and turned on the sheet, as the game's body and hands do.
fn two_arms() -> (Vec<Submesh>, TattooLayout) {
    let made = [
        tube("arm_left", 0.3, 0.0, 0.2, [0.02, 0.02, 0.4, 0.3], false),
        tube("hand_left", 0.3, 0.2, 0.4, [0.5, 0.02, 0.3, 0.4], true),
        tube("arm_right", -0.3, 0.0, 0.2, [0.02, 0.5, 0.4, 0.3], false),
        tube("hand_right", -0.3, 0.2, 0.4, [0.5, 0.5, 0.3, 0.4], true),
    ];
    let mut submeshes = Vec::new();
    let mut parts = Vec::new();
    for (index, (submesh, sheet_uvs)) in made.into_iter().enumerate() {
        submeshes.push(submesh);
        parts.push(crate::cdmw_tattoo_bake::TattooLayoutPart {
            submesh: index as u32,
            sheet_uvs,
        });
    }
    let kind = TattooKind::Body;
    (submeshes, TattooLayout { kind, parts })
}

fn layout_bytes(layout: &TattooLayout) -> Vec<u8> {
    let mut bytes = b"CDTA".to_vec();
    let kind = u32::from(layout.kind == TattooKind::Face);
    for word in [1, kind, layout.parts.len() as u32] {
        bytes.extend(word.to_le_bytes());
    }
    for part in &layout.parts {
        bytes.extend(part.submesh.to_le_bytes());
        bytes.extend((part.sheet_uvs.len() as u32).to_le_bytes());
        for value in part.sheet_uvs.iter().flatten() {
            bytes.extend(value.to_le_bytes());
        }
    }
    bytes
}

/// A picture whose left half is dark and right half clear, so a mirror shows.
fn half_png(width: u32, height: u32) -> Vec<u8> {
    let rgba = (0..height)
        .flat_map(|_| (0..width).flat_map(|x| [200, 20, 20, if x < width / 2 { 255 } else { 0 }]))
        .collect::<Vec<u8>>();
    encode_png_rgba8(width, height, &rgba).unwrap()
}

fn solid_png(width: u32, height: u32) -> Vec<u8> {
    encode_png_rgba8(
        width,
        height,
        &[0, 0, 0, 255].repeat((width * height) as usize),
    )
    .unwrap()
}

fn skin() -> Arc<Vec<SkinPart>> {
    let (submeshes, layout) = two_arms();
    skin_parts(&layout, &submeshes).unwrap()
}

fn view(png: Vec<u8>) -> TattooView {
    let mut view = TattooView {
        skin: Some(skin()),
        ..TattooView::default()
    };
    view.add_design("test.png".to_owned(), png, Some(false))
        .unwrap();
    view
}

fn front(x: f32, y: f32) -> SurfaceHit {
    SurfaceHit {
        position: Vec3::new(x, y, RADIUS),
        normal: Vec3::Z,
        distance: 0.0,
    }
}

fn put(view: &mut TattooView, hit: SurfaceHit, width: f32, wrap: bool, mirror: bool) {
    let placement = view.placement_at(hit, width, wrap, Vec3::Y);
    let (id, design) = (view.take_id(), view.designs[0].id);
    view.change(None, |tattoos| {
        tattoos.push(Tattoo {
            id,
            design,
            placement,
            mirror,
            visible: true,
        });
    });
}

/// Ink strength on the sheet at a point of the tube: `around` from the front, in turns.
fn ink_at(view: &TattooView, part: usize, around: f32, along: f32, size: u32, sheet: &[u8]) -> u8 {
    let (_, layout) = two_arms();
    let row = SIDES + 1;
    let side = ((around + 0.5) * SIDES as f32).round() as usize;
    let ring = (along * (RINGS - 1) as f32).round() as usize;
    let uv = layout.parts[part].sheet_uvs[ring * row + side];
    let texel = |value: f32| ((value * size as f32) as u32).min(size - 1);
    assert!(view.is_on());
    sheet[((texel(uv[1]) * size + texel(uv[0])) * 4 + 3) as usize]
}

#[test]
fn a_design_over_a_seam_is_the_same_on_both_sides_of_it() {
    let mut view = view(half_png(64, 64));
    put(&mut view, front(0.3, 0.2), 0.05, false, false);
    let size = 1024;
    let sheet = view.sheet_rgba8(size).unwrap();
    let mut dark = 0;
    for step in -5..=5 {
        let around = step as f32 / SIDES as f32;
        let arm = ink_at(&view, 0, around, 1.0, size, &sheet);
        let hand = ink_at(&view, 1, around, 0.0, size, &sheet);
        assert!(arm.abs_diff(hand) <= 40, "at {around}: {arm} and {hand}");
        dark += usize::from(arm > 200);
    }
    assert!(
        (3..=6).contains(&dark),
        "{dark} of the seam's points are inked"
    );
    // The back of the arm, and the other arm, stay clean.
    assert_eq!(ink_at(&view, 0, 0.45, 0.95, size, &sheet), 0);
    assert_eq!(ink_at(&view, 2, -0.05, 1.0, size, &sheet), 0);
    // The picture's left half shows on the viewer's left, which is -X from the front.
    assert!(ink_at(&view, 0, -0.06, 1.0, size, &sheet) > 200);
    assert_eq!(ink_at(&view, 0, 0.06, 1.0, size, &sheet), 0);
}

#[test]
fn game_ink_has_one_colour_and_kept_colours_are_the_pictures_own() {
    let mut view = view(half_png(64, 64));
    put(&mut view, front(0.3, 0.1), 0.05, false, false);
    let sheet = view.sheet_rgba8(256).unwrap();
    assert!(
        sheet
            .chunks_exact(4)
            .all(|pixel| pixel[..3] == GAME_INK_RGB)
    );
    assert!(sheet.chunks_exact(4).any(|pixel| pixel[3] == 255));
    view.keep_colours = true;
    let sheet = view.sheet_rgba8(256).unwrap();
    let solid = sheet.chunks_exact(4).find(|pixel| pixel[3] == 255).unwrap();
    assert_eq!(solid[..3], [200, 20, 20]);
}

#[test]
fn a_wrapped_design_goes_round_the_limb_and_a_flat_one_stops_at_its_side() {
    let size = 512;
    let limb = find_limb(&skin(), Vec3::new(0.3, 0.1, RADIUS), Vec3::Z).unwrap();
    assert!(limb.axis.y.abs() > 0.99, "{limb:?}");
    assert!((limb.radius - RADIUS).abs() < 0.003, "{limb:?}");
    // 20 cm around a 25 cm limb: 0.4 of a turn each way.
    for (wrap, side_inked) in [(true, true), (false, false)] {
        let mut view = view(solid_png(200, 50));
        put(&mut view, front(0.3, 0.1), 0.20, wrap, false);
        let sheet = view.sheet_rgba8(size).unwrap();
        assert!(ink_at(&view, 0, 0.0, 0.5, size, &sheet) > 200);
        assert_eq!(ink_at(&view, 0, 0.35, 0.5, size, &sheet) > 200, side_inked);
        assert_eq!(ink_at(&view, 0, 0.47, 0.5, size, &sheet), 0);
        assert_eq!(ink_at(&view, 2, 0.0, 0.5, size, &sheet), 0);
    }
}

#[test]
fn a_mirrored_design_is_reflected_on_the_other_arm() {
    let mut view = view(half_png(64, 64));
    put(&mut view, front(0.3, 0.1), 0.05, false, true);
    let size = 512;
    let sheet = view.sheet_rgba8(size).unwrap();
    assert!(ink_at(&view, 0, -0.06, 0.5, size, &sheet) > 200);
    assert_eq!(ink_at(&view, 0, 0.06, 0.5, size, &sheet), 0);
    assert_eq!(ink_at(&view, 2, -0.06, 0.5, size, &sheet), 0);
    assert!(ink_at(&view, 2, 0.06, 0.5, size, &sheet) > 200);
    let on_right = front(-0.3 + 0.01, 0.1);
    assert_eq!(
        view.tattoo_at(on_right).map(|(_, mirrored)| mirrored),
        Some(true)
    );
}

#[test]
fn ink_runs_a_few_texels_past_an_island_so_no_edge_shows() {
    let mut view = view(solid_png(16, 16));
    put(&mut view, front(0.3, 0.2), 0.04, false, false);
    let size = 2048_u32;
    let sheet = view.sheet_rgba8(size).unwrap();
    // The arm's chart ends at v = 0.32; its front is at u = 0.22.
    let alpha = |x: f32, y: u32| sheet[((y * size + (x * size as f32) as u32) * 4 + 3) as usize];
    let edge = (0.32 * size as f32) as u32;
    assert!(alpha(0.22, edge - 3) > 250);
    assert!(alpha(0.22, edge + 5) > 250);
    assert_eq!(alpha(0.22, edge + 14), 0);
    let map = SheetMap::build(&skin(), 256);
    assert_eq!(map.shared_texels, 0);
    assert!(map.covered_texels() > 10_000);
}

#[test]
fn moving_turns_the_design_with_the_skin_and_undo_brings_it_back() {
    let mut view = view(solid_png(8, 8));
    put(&mut view, front(0.3, 0.1), 0.03, false, false);
    let first = view.tattoos.clone();
    let side = SurfaceHit {
        position: Vec3::new(0.3 + RADIUS, 0.1, 0.0),
        normal: Vec3::X,
        distance: 0.0,
    };
    let mut placement = first[0].placement.clone();
    view.move_placement(&mut placement, side);
    assert!(placement.normal.dot(Vec3::X) > 0.99);
    assert!(
        placement.frame().1.dot(Vec3::Y) > 0.99,
        "it still stands upright"
    );
    view.change(Some((1, "width")), |tattoos| {
        tattoos[0].placement = placement
    });
    view.change(Some((1, "width")), |tattoos| {
        tattoos[0].placement.width = 0.06
    });
    assert_eq!(view.undo.len(), 2, "one drag of a slider is one step");
    assert!(view.step_history(false));
    assert_eq!(view.tattoos, first);
    assert!(view.step_history(true) && view.tattoos != first);
    assert!(view.step_history(false) && view.step_history(false) && view.tattoos.is_empty());
    assert!(!view.step_history(false));
}

#[test]
fn a_project_brings_back_the_same_sheet_and_refuses_other_files() {
    let mut view = view(half_png(32, 48));
    put(&mut view, front(0.3, 0.2), 0.05, true, true);
    put(&mut view, front(0.3, 0.05), 0.03, false, false);
    view.tattoos[1].placement.angle = 0.7;
    let sheet = view.sheet_rgba8(256).unwrap();
    let text = view.project_json().unwrap();
    let mut other = TattooView {
        skin: Some(skin()),
        ..TattooView::default()
    };
    other.read_project(&text).unwrap();
    assert_eq!(other.tattoos, view.tattoos);
    assert_eq!(other.sheet_rgba8(256).unwrap(), sheet);
    assert!(other.next_id > other.tattoos.iter().map(|t| t.id).max().unwrap());
    for broken in [
        "{}",
        "nonsense",
        &text.replace("project_v1", "project_v9"),
        &text.replace("\"design\":1", "\"design\":77"),
    ] {
        assert!(other.read_project(broken).is_err());
        assert_eq!(
            other.tattoos, view.tattoos,
            "a refused file changes nothing"
        );
    }
}

#[test]
fn white_paper_becomes_clear_and_a_clear_png_keeps_its_light_colours() {
    let rgba = [[255, 255, 255, 255], [0, 0, 0, 255]].concat();
    let design = TattooDesign::new(
        1,
        "scan".to_owned(),
        encode_png_rgba8(2, 1, &rgba).unwrap(),
        None,
    )
    .unwrap();
    assert!(
        design.paper,
        "a solid picture is taken for a drawing on paper"
    );
    let clear = [[255, 255, 255, 255], [0, 0, 0, 0]].concat();
    let design = TattooDesign::new(
        1,
        "art".to_owned(),
        encode_png_rgba8(2, 1, &clear).unwrap(),
        None,
    )
    .unwrap();
    assert!(!design.paper);
}

#[test]
fn a_damaged_layout_is_refused() {
    let (_, layout) = two_arms();
    let bytes = layout_bytes(&layout);
    assert_eq!(parse_layout(&bytes).as_ref(), Ok(&layout));
    assert!(parse_layout(&bytes[..bytes.len() - 1]).is_err());
    assert!(parse_layout(&[bytes.clone(), vec![0]].concat()).is_err());
    assert!(parse_layout(b"CDTA").is_err());
    let mut wrong = bytes;
    wrong[16..20].copy_from_slice(&f32::NAN.to_le_bytes());
    wrong[20..24].copy_from_slice(&u32::MAX.to_le_bytes());
    assert!(parse_layout(&wrong).is_err());
}

#[test]
fn only_this_tools_files_may_lie_in_its_folder() {
    for name in [
        "layout.bin",
        "project.json",
        "project.json.tmp",
        "sheet-1.png",
        "sheet-204.png",
        "icon-3.png",
    ] {
        assert!(is_tattoo_file(name), "{name}");
    }
    for name in [
        "sheet-.png",
        "icon-x.png",
        "sheet-1.dds",
        "sheet-1a.png",
        "other.bin",
        "sheet-1234567890.png",
    ] {
        assert!(!is_tattoo_file(name), "{name}");
    }
}

pub(crate) fn tattoo_application(root: &Path) -> LabApplication {
    let (submeshes, layout) = two_arms();
    let folder = root.join(TATTOO_DIR);
    fs::create_dir_all(&folder).unwrap();
    fs::write(folder.join(LAYOUT_FILE), layout_bytes(&layout)).unwrap();
    let document = MeshDocument {
        format: MeshFormat::Pac,
        source_sha256: String::new(),
        parser: "test".to_owned(),
        lod_count_reported: 1,
        lods: vec![MeshLod {
            level: 0,
            submeshes,
        }],
        warnings: Vec::new(),
        structural_fingerprint: "arms".to_owned(),
    };
    let bridge = CdmwBridge::for_test(root.to_path_buf(), "tattoo", 1, 0);
    let mut application = LabApplication::new(None, None);
    application.cdmw_bridge = Some(bridge);
    application.mesh = Some(WorkingMesh::from_document(&document).unwrap());
    application.document = Some(Arc::new(document));
    application
}

#[test]
fn an_ai_connection_places_changes_and_hands_over_a_tattoo() {
    let folder = tempfile::tempdir().unwrap();
    let mut app = tattoo_application(folder.path());
    let picture = folder.path().join("design.png");
    fs::write(&picture, solid_png(20, 20)).unwrap();
    let early = app.apply_editor_control("tattoo", &json!({"action": "sheet"}));
    assert!(
        !early.ok && early.message.contains("Place a tattoo first"),
        "{}",
        early.message
    );
    let added = app.apply_editor_control(
        "tattoo",
        &json!({"action": "add_design", "path": picture.to_string_lossy(), "white_is_clear": false}),
    );
    assert!(added.ok, "{}", added.message);
    let design = added.state["designs"][0]["design_id"].clone();
    let refused = app.apply_editor_control(
        "tattoo",
        &json!({"action": "place", "design_id": design, "point": [0.3, 0.2, 0.05], "strength": 7}),
    );
    assert!(
        !refused.ok && refused.state["tattoos"] == json!([]),
        "{}",
        refused.message
    );
    let placed = app.apply_editor_control(
        "tattoo",
        &json!({"action": "place", "design_id": design, "point": [0.3, 0.2, 0.05],
                "width_cm": 5, "turn_degrees": 45, "mirror": true}),
    );
    assert!(placed.ok, "{}", placed.message);
    assert_eq!(placed.state["undo_count"], 1, "placing is one undo step");
    let tattoo = placed.state["tattoos"][0].clone();
    assert!(tattoo["mirror"] == true && tattoo["turn_degrees"].as_f64().unwrap().round() == 45.0);
    let moved = app.apply_editor_control(
        "tattoo",
        &json!({"action": "update", "tattoo_id": tattoo["tattoo_id"], "point": [0.3, 0.05, 0.05], "wrap": true}),
    );
    assert!(
        moved.ok && moved.state["tattoos"][0]["wrap"] == true,
        "{}",
        moved.message
    );
    let sheet = app.apply_editor_control("tattoo", &json!({"action": "sheet"}));
    assert!(sheet.ok, "{}", sheet.message);
    let file = folder
        .path()
        .join(sheet.state["sheet"]["file"].as_str().unwrap());
    let (width, height, rgba) = decode_png_rgba8(&fs::read(file).unwrap()).unwrap();
    assert_eq!((width, height), (SHEET_SIZE, SHEET_SIZE));
    assert!(rgba.chunks_exact(4).any(|pixel| pixel[3] > 250));
    // Ending keeps everything, and an editor started again on the session has it.
    assert!(
        app.apply_editor_control("tattoo", &json!({"action": "end"}))
            .ok
    );
    let mut again = tattoo_application(folder.path());
    let state = again.apply_editor_control("tattoo", &json!({"action": "start"}));
    assert_eq!(state.state["tattoos"].as_array().unwrap().len(), 1);
    let unknown = app.apply_editor_control("tattoo", &json!({"action": "explode"}));
    assert!(unknown.message.contains("no action explode"));
}

#[test]
fn a_changed_body_turns_the_tool_off_and_a_mesh_without_a_layout_never_offers_it() {
    let folder = tempfile::tempdir().unwrap();
    let mut app = tattoo_application(folder.path());
    app.start_cdmw_tattoos().unwrap();
    let mut document = app.document.as_deref().unwrap().clone();
    document.lods[0].submeshes[1].positions.pop();
    app.document = Some(Arc::new(document));
    app.refresh_cdmw_tattoos(false);
    assert!(!app.cdmw_tattoo.is_on() && app.status.contains("tattoo layout no longer fits"));
    let mut plain = LabApplication::new(None, None);
    assert!(!plain.cdmw_tattoos_available());
    assert!(
        plain
            .start_cdmw_tattoos()
            .unwrap_err()
            .contains("body or head")
    );
}

#[test]
fn the_pointer_places_moves_resizes_and_turns_on_the_body() {
    let folder = tempfile::tempdir().unwrap();
    let mut app = tattoo_application(folder.path());
    app.start_cdmw_tattoos().unwrap();
    app.cdmw_tattoo
        .add_design("a.png".to_owned(), solid_png(10, 10), Some(false))
        .unwrap();
    app.cdmw_tattoo.fresh.width = 0.03;
    let rectangle = egui::Rect::from_min_size(egui::pos2(100.0, 50.0), egui::vec2(800.0, 800.0));
    let mesh = app.mesh.clone().unwrap();
    app.camera.frame_all_in_viewport(&mesh, rectangle);
    let camera = orbit_camera_to_paint_camera(&app.camera, rectangle);
    let at = |point: Vec3| {
        let [x, y] = camera.project_world_to_screen(point).unwrap();
        Vec2::new(x + rectangle.left(), y + rectangle.top())
    };
    let eye = Vec3::from_array(camera.eye);
    let facing = |x: f32, y: f32| {
        let axis = Vec3::new(x, y, 0.0);
        let toward = eye - axis;
        axis + Vec3::new(toward.x, 0.0, toward.z).normalize() * RADIUS
    };
    let start = at(facing(0.3, 0.2));
    app.cdmw_tattoo.placing = true;
    assert!(
        app.handle_cdmw_tattoo_pointer(&ViewportPointerEvent::PrimaryPressed(start), rectangle)
    );
    app.handle_cdmw_tattoo_pointer(&ViewportPointerEvent::PrimaryReleased(start), rectangle);
    assert_eq!(app.cdmw_tattoo.tattoos.len(), 1, "{}", app.status);
    assert!(!app.cdmw_tattoo.placing && app.cdmw_tattoo.drag.is_none());
    assert_eq!(
        app.cdmw_tattoo.undo.len(),
        1,
        "a click without a drag is one step"
    );
    let end = at(facing(0.3, 0.3));
    app.handle_cdmw_tattoo_pointer(&ViewportPointerEvent::PrimaryPressed(start), rectangle);
    app.handle_cdmw_tattoo_pointer(&ViewportPointerEvent::PrimaryMoved(end), rectangle);
    assert!(app.cdmw_tattoo.gesture_active());
    app.handle_cdmw_tattoo_pointer(&ViewportPointerEvent::PrimaryReleased(end), rectangle);
    let center = app.cdmw_tattoo.tattoos[0].placement.center;
    assert!((center.y - 0.3).abs() < 0.01, "{center}");
    app.step_cdmw_tattoo_history(false);
    assert!((app.cdmw_tattoo.tattoos[0].placement.center.y - 0.2).abs() < 0.01);
    // Escape in the middle of a drag puts it back.
    app.handle_cdmw_tattoo_pointer(&ViewportPointerEvent::PrimaryPressed(start), rectangle);
    app.handle_cdmw_tattoo_pointer(&ViewportPointerEvent::PrimaryMoved(end), rectangle);
    assert!(app.cancel_active_gesture("test"));
    assert!((app.cdmw_tattoo.tattoos[0].placement.center.y - 0.2).abs() < 0.01);
    app.disarm_cdmw_pbr_paint();
    assert!(!app.cdmw_tattoo.is_active() && app.cdmw_tattoo.is_on());
}

#[test]
fn a_band_fitted_around_a_limb_stands_along_it_and_its_ends_meet() {
    let mut view = view(solid_png(40, 10));
    put(&mut view, front(0.3, 0.1), 0.02, true, false);
    let placement = &mut view.tattoos[0].placement;
    // However the view was turned when it was placed, the band goes straight around.
    placement.up = Vec3::new(0.6, 0.7, 0.0).normalize();
    let limb = placement.wrap.expect("an arm is a limb");
    let (_, up) = placement.frame();
    assert!(up.dot(Vec3::Y) > 0.999, "{up}");
    assert!((limb.once_around() - RADIUS * std::f32::consts::TAU).abs() < 0.01);
    placement.width = limb.once_around();
    let size = SHEET_SIZE;
    let skin = view.skin.clone().unwrap();
    let sheet =
        SheetMap::build(&skin, size).draw(&TattooView::sources(&view.designs, &view.tattoos), None);
    let sheet = sheet_to_rgba8(&sheet, false);
    for around in [-0.5, -0.25, 0.0, 0.25, 0.5] {
        let ink = ink_at(&view, 0, around, 0.5, size, &sheet);
        assert!(ink > 240, "no gap at {around}: {ink}");
    }
}

#[test]
fn a_design_lies_over_a_curve_instead_of_being_seen_from_above() {
    let straight = laid_over_curve(Vec3::new(0.03, 0.0, 0.0), Vec3::Z);
    assert!((straight - Vec3::new(0.03, 0.0, 0.0)).length() < 1e-6);
    // Skin that has fallen as far as it went across is further along the design.
    let fallen = laid_over_curve(Vec3::new(0.03, 0.0, -0.03), Vec3::Z);
    assert!((fallen.x - 0.03 * 2.0_f32.sqrt()).abs() < 1e-6 && fallen.z.abs() < 1e-6);
    assert_eq!(
        laid_over_curve(Vec3::new(0.0, 0.0, 0.02), Vec3::Z),
        Vec3::ZERO
    );
}

#[test]
fn the_sheet_comes_with_a_barbershop_picture_of_the_largest_design() {
    let folder = tempfile::tempdir().unwrap();
    let mut app = tattoo_application(folder.path());
    app.start_cdmw_tattoos().unwrap();
    app.cdmw_tattoo
        .add_design("wide.png".to_owned(), solid_png(40, 10), Some(false))
        .unwrap();
    put(&mut app.cdmw_tattoo, front(0.3, 0.1), 0.03, false, false);
    let state = app
        .apply_editor_control("tattoo", &json!({"action": "sheet"}))
        .state;
    let icon = folder.path().join(state["sheet"]["icon"].as_str().unwrap());
    let (width, height, pixels) = decode_png_rgba8(&fs::read(icon).unwrap()).unwrap();
    assert_eq!((width, height), (ICON_SIZE, ICON_SIZE));
    let alpha = |x: u32, y: u32| pixels[((y * ICON_SIZE + x) * 4 + 3) as usize];
    let middle = ICON_SIZE / 2;
    assert!(alpha(middle, middle) > 250 && alpha(middle - 80, middle) > 250);
    assert!(alpha(middle, middle - 40) == 0 && alpha(10, middle) == 0);
    // Everything off again is one step, and Undo brings it back.
    assert!(
        app.apply_editor_control("tattoo", &json!({"action": "remove_all"}))
            .ok
    );
    assert!(app.cdmw_tattoo.tattoos.is_empty() && app.cdmw_tattoo.designs.len() == 1);
    app.step_cdmw_tattoo_history(false);
    assert_eq!(app.cdmw_tattoo.tattoos.len(), 1);
}
