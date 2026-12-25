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
    (submesh(name, positions, normals, uvs, indices), sheet)
}

fn submesh(
    name: &str,
    positions: Vec<[f32; 3]>,
    normals: Vec<[f32; 3]>,
    uvs: Vec<[f32; 2]>,
    indices: Vec<u32>,
) -> Submesh {
    let count = positions.len();
    Submesh {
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
    }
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

pub(crate) fn solid_png(width: u32, height: u32) -> Vec<u8> {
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
    // The picture's left half shows on the left in the game. It shows its models mirrored,
    // so from the front that is +X.
    assert!(ink_at(&view, 0, 0.06, 1.0, size, &sheet) > 200);
    assert_eq!(ink_at(&view, 0, -0.06, 1.0, size, &sheet), 0);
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
fn the_sheet_in_the_tab_is_the_saved_one_made_small() {
    let mut view = view(half_png(40, 40));
    put(&mut view, front(0.3, 0.0), 0.06, false, false);
    let map = SheetMap::build(&skin(), 1024);
    let sheet = map.draw(&TattooView::sources(&view.designs, &view.tattoos), None);
    let inked = sheet.iter().map(|texel| f64::from(texel[3])).sum::<f64>() / 4.0;
    for own_colours in [false, true] {
        let small = picture::small_ink(&sheet, 1024, own_colours);
        assert_eq!(small.size, [512, 512]);
        let alpha = |pixel: &Color32| f64::from(pixel.a()) / 255.0;
        let shown = small.pixels.iter().map(alpha).sum::<f64>();
        assert!(inked > 100.0 && (shown - inked).abs() < inked * 0.02);
        let white = |pixel: &Color32| pixel.r() == pixel.a() && pixel.g() == pixel.a();
        assert_eq!(small.pixels.iter().all(white), !own_colours);
    }
    let shares = map.skin_shares(512);
    let covered = shares.iter().sum::<f32>() * 4.0;
    assert!((covered - map.covered_texels() as f32).abs() < 1.0);
    assert!(shares.iter().all(|share| (0.0..=1.0).contains(share)));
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
    assert!(ink_at(&view, 0, 0.06, 0.5, size, &sheet) > 200);
    assert_eq!(ink_at(&view, 0, -0.06, 0.5, size, &sheet), 0);
    assert_eq!(ink_at(&view, 2, 0.06, 0.5, size, &sheet), 0);
    assert!(ink_at(&view, 2, -0.06, 0.5, size, &sheet) > 200);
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
    view.tattoos[1].placement.stay_on_part = false;
    let sheet = view.sheet_rgba8(256).unwrap();
    let text = view.project_json().unwrap();
    let mut other = TattooView {
        skin: Some(skin()),
        ..TattooView::default()
    };
    other.read_project(&text).unwrap();
    assert_eq!(other.tattoos, view.tattoos);
    assert_eq!(other.sheet_rgba8(256).unwrap(), sheet);
    // A project from before designs stayed on their part.
    let older = text
        .replace(",\"stay_on_part\":true", "")
        .replace(",\"stay_on_part\":false", "");
    assert!(!older.contains("stay_on_part"));
    let mut from_before = TattooView {
        skin: Some(skin()),
        ..TattooView::default()
    };
    from_before.read_project(&older).unwrap();
    assert!(from_before.tattoos.iter().all(|t| t.placement.stay_on_part));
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
        "design-7.png",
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
    application_with(root, two_arms())
}

fn application_with(
    root: &Path,
    (submeshes, layout): (Vec<Submesh>, TattooLayout),
) -> LabApplication {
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
    assert!(plain.cdmw_tattoo_layout().is_none());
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
    let camera = app.camera.clone();
    let at = |point: Vec3| camera.project(point, rectangle).unwrap().screen;
    let eye = camera.eye();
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

/// The game's meshes read back to front: seen in the game, a triangle whose corners run
/// one way in the file runs the other way. The view and the ink both have to allow for it,
/// or writing comes out as in a mirror.
#[test]
fn writing_reads_the_right_way_round_in_the_view_and_in_the_game() {
    let folder = tempfile::tempdir().unwrap();
    let mut app = tattoo_application(folder.path());
    let rectangle = egui::Rect::from_min_size(egui::pos2(0.0, 0.0), egui::vec2(800.0, 800.0));
    let on_screen =
        |app: &LabApplication, point: Vec3| app.camera.project(point, rectangle).unwrap().screen;
    // Which side of the screen the character's right hand (-X) is on, seen from the front.
    let right_hand = Vec3::new(-0.5, 0.0, 0.0);
    app.camera
        .set_standard_view(crate::camera::StandardView::Front);
    assert!(on_screen(&app, right_hand).x > 400.0, "the plain editor");
    app.start_cdmw_tattoos().unwrap();
    assert!(on_screen(&app, right_hand).x < 400.0, "as in the game");

    app.camera
        .set_standard_view(crate::camera::StandardView::Back);
    app.cdmw_tattoo
        .add_design("half.png".to_owned(), half_png(64, 64), Some(false))
        .unwrap();
    put(&mut app.cdmw_tattoo, front(0.3, 0.1), 0.05, false, false);
    let placement = app.cdmw_tattoo.tattoos[0].placement.clone();
    let (right, up) = placement.frame();
    let middle = on_screen(&app, placement.center);
    let to_right = on_screen(&app, placement.center + right * 0.02) - middle;
    let to_top = on_screen(&app, placement.center + up * 0.02) - middle;
    assert!(to_right.x > 1.0 && to_right.y.abs() < 0.1, "{to_right}");
    assert!(to_top.y < -1.0 && to_top.x.abs() < 0.1, "{to_top}");
    // A turn goes the same way as the pointer that makes it: anticlockwise.
    let mut turned = placement;
    turned.angle = 0.5;
    let turned = on_screen(&app, turned.center + turned.frame().0 * 0.02) - middle;
    assert!(turned.x > 1.0 && turned.y < -0.5, "{turned}");

    app.end_cdmw_tattoos();
    assert!(!app.camera.mirrored());
}

#[test]
fn a_place_by_numbers_lies_on_the_skin_itself_and_level_skin_reads_from_the_front() {
    let skin = skin();
    // Between two vertices, and off the skin.
    let asked = Vec3::new(0.3 + 0.003, 0.105, 0.06);
    let hit = nearest_on_skin(&skin, asked).unwrap();
    assert!((hit.position.y - 0.105).abs() < 1e-4 && hit.normal.z > 0.99);
    assert!((hit.position - Vec3::new(0.302, 0.105, 0.0397)).length() < 1e-3);
    for corner in [[0.3, 0.9, 0.0], [5.0, -3.0, 2.0]] {
        let hit = nearest_on_skin(&skin, Vec3::from_array(corner)).unwrap();
        let nearest = skin
            .iter()
            .flat_map(|part| &part.positions)
            .map(|p| Vec3::from_array(*p).distance(Vec3::from_array(corner)))
            .fold(f32::INFINITY, f32::min);
        assert!(hit.distance <= nearest + 1e-6);
    }

    let folder = tempfile::tempdir().unwrap();
    let mut app = tattoo_application(folder.path());
    app.start_cdmw_tattoos().unwrap();
    let design = app
        .cdmw_tattoo
        .add_design("a.png".to_owned(), solid_png(4, 4), Some(false))
        .unwrap();
    let top = SurfaceHit {
        position: Vec3::new(0.3, 0.4, 0.0),
        normal: Vec3::Y,
        distance: 0.0,
    };
    app.place_tattoo(Some(design), top, Vec3::Z).unwrap();
    let (right, up) = app.cdmw_tattoo.tattoos[0].placement.frame();
    // Seen from in front (-Z), in the game: right is the character's left hand (+X).
    assert!(
        up.dot(Vec3::Z) > 0.99 && right.dot(Vec3::X) > 0.99,
        "{right} {up}"
    );
}

#[test]
fn an_ai_connection_changes_designs_copies_and_orders_what_it_placed() {
    let folder = tempfile::tempdir().unwrap();
    let mut app = tattoo_application(folder.path());
    let square = folder.path().join("square.png");
    fs::write(&square, solid_png(20, 20)).unwrap();
    let wide = folder.path().join("wide.png");
    fs::write(&wide, half_png(40, 10)).unwrap();
    let mut act = |arguments: Value| app.apply_editor_control("tattoo", &arguments);
    let added = act(
        json!({"action": "add_design", "path": square.to_string_lossy(),
        "name": "Band", "white_is_clear": false}),
    );
    assert_eq!(
        added.state["designs"][0]["name"], "Band",
        "{}",
        added.message
    );
    let design = added.state["designs"][0]["design_id"].clone();
    let other = act(json!({"action": "add_design", "path": wide.to_string_lossy()}));
    let other = other.state["designs"][1]["design_id"].clone();
    let placed = act(
        json!({"action": "place", "design_id": design, "point": [0.3, 0.1, 0.05],
        "width_cm": 4}),
    );
    let first = placed.state["tattoos"][0].clone();
    assert!((first["height_cm"].as_f64().unwrap() - 4.0).abs() < 1e-3);
    assert!(first["normal"][2].as_f64().unwrap() > 0.99);
    assert_eq!(
        placed.state["drawn"], false,
        "nothing is drawn before a frame"
    );

    let copied = act(
        json!({"action": "duplicate", "tattoo_id": first["tattoo_id"],
        "point": [-0.3, 0.3, 0.05], "width_cm": 2}),
    );
    assert!(copied.ok, "{}", copied.message);
    assert_eq!(copied.state["undo_count"], 2, "a copy is one undo step");
    let copy = copied.state["tattoos"][1].clone();
    assert!((copy["point"][1].as_f64().unwrap() - 0.3).abs() < 1e-3);
    assert_eq!(
        copied.state["tattoos"][0], first,
        "the first one stays as it was"
    );

    let ordered = act(json!({"action": "update", "tattoo_id": copy["tattoo_id"],
        "layer": "back", "design_id": other}));
    assert!(ordered.ok, "{}", ordered.message);
    assert_eq!(ordered.state["tattoos"][0]["tattoo_id"], copy["tattoo_id"]);
    assert_eq!(ordered.state["tattoos"][0]["design_id"], other);
    for wrong in [json!({"layer": "sideways"}), json!({"design_id": 999})] {
        let mut arguments = json!({"action": "update", "tattoo_id": copy["tattoo_id"]});
        for (key, value) in wrong.as_object().unwrap() {
            arguments[key] = value.clone();
        }
        assert!(!act(arguments).ok);
    }

    // Another picture for a design keeps everything placed with it.
    let replaced = act(json!({"action": "update_design", "design_id": design,
        "path": wide.to_string_lossy(), "name": "New band"}));
    assert!(replaced.ok, "{}", replaced.message);
    assert_eq!(replaced.state["designs"][0]["width_px"], 40);
    assert_eq!(replaced.state["designs"][0]["name"], "New band");
    assert_eq!(replaced.state["tattoos"][1]["point"], first["point"]);
    assert!((replaced.state["tattoos"][1]["height_cm"].as_f64().unwrap() - 1.0).abs() < 1e-3);
    assert!(!act(json!({"action": "update_design", "design_id": 999, "name": "x"})).ok);
    assert!(!act(json!({"action": "update_design", "design_id": design, "name": "a\nb"})).ok);

    let picture = act(json!({"action": "design_picture", "design_id": design}));
    let file = picture.state["picture"]["file"]
        .as_str()
        .unwrap()
        .to_owned();
    let (width, height, rgba) =
        decode_png_rgba8(&fs::read(folder.path().join(&file)).unwrap()).unwrap();
    assert_eq!((width, height), (40, 10));
    assert_eq!(rgba[..4], [200, 20, 20, 255]);
    assert_eq!(rgba[39 * 4 + 3], 0);
    assert!(is_tattoo_file(file.strip_prefix("tattoo/").unwrap()));
}

#[test]
fn an_ai_connection_moves_over_the_skin_and_looks_at_what_it_placed() {
    let folder = tempfile::tempdir().unwrap();
    let mut app = tattoo_application(folder.path());
    let rectangle = egui::Rect::from_min_size(egui::pos2(0.0, 0.0), egui::vec2(600.0, 800.0));
    app.viewport_rect = Some(rectangle);
    let picture = folder.path().join("a.png");
    fs::write(&picture, solid_png(20, 20)).unwrap();
    app.apply_editor_control(
        "tattoo",
        &json!({"action": "add_design", "path": picture.to_string_lossy()}),
    );
    let design = app.cdmw_tattoo.designs[0].id;
    let placed = app.apply_editor_control(
        "tattoo",
        &json!({"action": "place", "design_id": design, "point": [0.3, 0.1, 0.05],
                "width_cm": 3, "move_cm": [0, 5]}),
    );
    assert!(placed.ok, "{}", placed.message);
    let id = app.cdmw_tattoo.tattoos[0].id;
    let center = app.cdmw_tattoo.tattoos[0].placement.center;
    assert!(
        (center - Vec3::new(0.3, 0.15, RADIUS)).length() < 1e-3,
        "{center}"
    );
    // A quarter of the way around the arm, to the right as seen from in front of that skin.
    let quarter = RADIUS * std::f32::consts::FRAC_PI_2 * 100.0;
    let moved = app.apply_editor_control(
        "tattoo",
        &json!({"action": "update", "tattoo_id": id, "move_cm": [quarter, 0]}),
    );
    assert!(moved.ok, "{}", moved.message);
    let placement = app.cdmw_tattoo.tattoos[0].placement.clone();
    let expected = Vec3::new(0.3 - RADIUS, 0.15, 0.0);
    assert!(
        (placement.center - expected).length() < 0.004,
        "{placement:?}"
    );
    app.step_cdmw_tattoo_history(false);

    for (arguments, x) in [
        (json!({"tattoo_id": id}), 0.3),
        (json!({"tattoo_id": id, "other_side": true}), -0.3),
        (json!({"point": [0.3, 0.15, 0.05], "size_cm": 10}), 0.3),
    ] {
        let mut look = json!({"action": "look"});
        for (key, value) in arguments.as_object().unwrap() {
            look[key] = value.clone();
        }
        let looked = app.apply_editor_control("tattoo", &look);
        assert!(looked.ok, "{}", looked.message);
        assert_eq!(looked.state["drawn"], true);
        let shown = app
            .camera
            .project(Vec3::new(x, 0.15, RADIUS), rectangle)
            .unwrap();
        assert!((shown.screen - Vec2::new(300.0, 400.0)).length() < 2.0);
        assert!(app.camera.eye().z > RADIUS, "from in front of that skin");
        // All of the tattoo is in the picture, and it is not lost in it.
        let edge = app
            .camera
            .project(Vec3::new(x + 0.015, 0.165, RADIUS), rectangle)
            .unwrap()
            .screen
            - shown.screen;
        assert!((40.0..300.0).contains(&edge.x.abs()), "{edge}");
        assert!((40.0..400.0).contains(&edge.y.abs()), "{edge}");
    }
    let behind = app.apply_editor_control(
        "tattoo",
        &json!({"action": "look", "tattoo_id": id, "around_degrees": 180}),
    );
    assert!(behind.ok && app.camera.eye().z < 0.0);
    let whole = app.apply_editor_control("tattoo", &json!({"action": "look", "whole": "left"}));
    assert!(whole.ok && app.camera.eye().x > 0.5, "{}", whole.message);
    for wrong in [
        json!({"action": "look"}),
        json!({"action": "look", "whole": "above"}),
        json!({"action": "look", "tattoo_id": 99}),
        json!({"action": "place", "design_id": design, "spot": "left_wing"}),
    ] {
        assert!(!app.apply_editor_control("tattoo", &wrong).ok, "{wrong}");
    }
    let spots = app.apply_editor_control("tattoo", &json!({"action": "spots"}));
    let spots = spots.state["spots"].as_array().unwrap().clone();
    assert!(spots.len() > 40 && spots[0]["point"].as_array().unwrap().len() == 3);
    let by_name = app.apply_editor_control(
        "tattoo",
        &json!({"action": "place", "design_id": design, "spot": spots[0]["spot"]}),
    );
    assert!(by_name.ok, "{}", by_name.message);
}

#[test]
fn a_tattoo_stands_upright_at_a_new_place_and_keeps_its_way_when_it_is_slid() {
    let folder = tempfile::tempdir().unwrap();
    let mut app = tattoo_application(folder.path());
    for action in ["spots", "look", "design_picture"] {
        let off = app.apply_editor_control("tattoo", &json!({"action": action, "whole": "front"}));
        assert!(
            !off.ok && !app.cdmw_tattoo.is_on(),
            "looking turns nothing on"
        );
    }
    app.cdmw_textured_mode_available = true;
    app.view_mode = ViewMode::Solid;
    app.start_cdmw_tattoos().unwrap();
    assert_eq!(app.view_mode, ViewMode::TexturedSolid, "the ink shows");
    app.cdmw_tattoo
        .add_design("wide.png".to_owned(), solid_png(40, 10), Some(false))
        .unwrap();
    put(&mut app.cdmw_tattoo, front(0.3, 0.1), 0.03, false, false);
    let id = app.cdmw_tattoo.tattoos[0].id;
    // As it lies after it was dragged around by hand.
    let leaning = Vec3::new(0.6, 0.8, 0.0);
    app.cdmw_tattoo.tattoos[0].placement.up = leaning;
    let slid = json!({"action": "update", "tattoo_id": id, "move_cm": [0, 1]});
    assert!(app.apply_editor_control("tattoo", &slid).ok);
    let up = app.cdmw_tattoo.tattoos[0].placement.up;
    assert!(up.dot(leaning) > 0.999, "{up}");
    let side = [0.3 + RADIUS, 0.3, 0.0];
    for action in ["duplicate", "update"] {
        let moved = json!({"action": action, "tattoo_id": id, "point": side});
        assert!(app.apply_editor_control("tattoo", &moved).ok);
        let placed = &app.cdmw_tattoo.tattoos[usize::from(action == "duplicate")].placement;
        assert!(
            placed.up == Vec3::Y && placed.normal.x > 0.99,
            "{action} {}",
            placed.up
        );
    }
    let unknown = json!({"action": "place", "design_id": 99, "point": side});
    let refused = app.apply_editor_control("tattoo", &unknown);
    assert_eq!(refused.message, "There is no design 99.");
    // A copy that has nowhere to go is not left behind.
    let nowhere = json!({"action": "duplicate", "tattoo_id": id, "spot": "left_wing"});
    assert!(!app.apply_editor_control("tattoo", &nowhere).ok);
    assert_eq!(app.cdmw_tattoo.tattoos.len(), 2);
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

#[test]
fn a_removed_design_leaves_the_list_and_undo_brings_it_back() {
    let folder = tempfile::tempdir().unwrap();
    let mut app = application_with_arms(folder.path());
    let listed = |app: &LabApplication| app.cdmw_tattoo.listed_designs().count();
    let first = |app: &mut LabApplication, name: &str| {
        let png = solid_png(8, 8);
        app.cdmw_tattoo
            .add_design(name.to_owned(), png, Some(false))
            .unwrap()
    };
    let design = first(&mut app, "wolf.png");
    let tattoo = front(0.1, 0.1);
    put(&mut app.cdmw_tattoo, tattoo, 0.03, false, false);
    app.remove_tattoo_design(design);
    assert_eq!((listed(&app), app.cdmw_tattoo.tattoos.len()), (0, 0));
    assert!(
        app.cdmw_tattoo
            .message
            .starts_with("Removed wolf.png and the tattoo")
    );
    app.start_cdmw_tattoos().unwrap();
    assert!(app.cdmw_tattoo.message.contains("Add a design"));
    app.step_cdmw_tattoo_history(false);
    assert_eq!((listed(&app), app.cdmw_tattoo.tattoos.len()), (1, 1));
    app.step_cdmw_tattoo_history(true);
    assert_eq!((listed(&app), app.cdmw_tattoo.tattoos.len()), (0, 0));
    // Working on with what came back keeps the design, whatever happens to the tattoo.
    app.step_cdmw_tattoo_history(false);
    app.cdmw_tattoo.change(None, Vec::clear);
    assert_eq!((listed(&app), app.cdmw_tattoo.tattoos.len()), (1, 0));
    // Nothing is chosen, so the message does not say that something is.
    app.cdmw_tattoo.placing = false;
    app.start_cdmw_tattoos().unwrap();
    assert!(app.cdmw_tattoo.message.contains("Choose a design"));
    // Nothing on the body goes with it this time, so the next step is all there is to say.
    app.remove_tattoo_design(design);
    assert!(app.cdmw_tattoo.message.contains("Add a design"));
}

/// A limb bent like a U on each side of the body: two stretches of it hang side by side,
/// 4 cm apart, as an arm hangs beside a hip. They run along x = ±0.1 and x = ±0.22, and the
/// outer ones have the arms' places on the tattoo sheet.
fn bent_limbs() -> (Vec<Submesh>, TattooLayout) {
    const RINGS: usize = 61;
    let made = [1.0_f32, -1.0].map(|side| {
        let (mut positions, mut normals, mut sheet) = (vec![], vec![], vec![]);
        for ring in 0..RINGS {
            // 20 rings up, 20 around the bend, 20 down again.
            let along = ring as f32 / 20.0;
            let turn = (along - 1.0).clamp(0.0, 1.0) * std::f32::consts::PI;
            let straight = if along < 1.0 { along } else { 3.0 - along };
            let middle = Vec3::new(
                (0.16 - 0.06 * turn.cos()) * side,
                0.3 * straight.clamp(0.0, 1.0) + 0.06 * turn.sin(),
                0.0,
            );
            let out = Vec3::new(-turn.cos() * side, turn.sin(), 0.0);
            for step in 0..=SIDES {
                let around = step as f32 / SIDES as f32;
                let (sin, cos) = ((around - 0.5) * std::f32::consts::TAU).sin_cos();
                let normal = out * sin + Vec3::Z * cos;
                positions.push((middle + normal * RADIUS).to_array());
                normals.push(normal.to_array());
                let out = 0.5 + 0.075 * along + 0.225 * (along - 2.0).max(0.0);
                let u = if side > 0.0 { out } else { 1.0 - out };
                sheet.push([u, 0.3 + 0.4 * around]);
            }
        }
        let row = (SIDES + 1) as u32;
        let indices = (0..(RINGS - 1) as u32)
            .flat_map(|ring| (0..SIDES as u32).map(move |step| ring * row + step))
            .flat_map(|a| [a, a + 1, a + row, a + 1, a + row + 1, a + row])
            .collect();
        (
            submesh("bent", positions, normals, sheet.clone(), indices),
            sheet,
        )
    });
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

/// The editor on a body whose arms are where the tattoo sheet says.
pub(crate) fn application_with_arms(root: &Path) -> LabApplication {
    application_with(root, bent_limbs())
}

fn bent_skin() -> Arc<Vec<SkinPart>> {
    let (submeshes, layout) = bent_limbs();
    skin_parts(&layout, &submeshes).unwrap()
}

/// The strength of the ink on the front of a bent limb, at a place of the body.
fn ink_on_front(view: &TattooView, x: f32, y: f32) -> u8 {
    const SIZE: u32 = 1024;
    let sheet = view.sheet_rgba8(SIZE).unwrap();
    let skin = view.skin.as_ref().unwrap();
    let part = &skin[usize::from(x < 0.0)];
    let wanted = front(x, y).position;
    let nearest = (0..part.positions.len())
        .min_by(|a, b| {
            let away = |at: &usize| Vec3::from_array(part.positions[*at]).distance(wanted);
            away(a).total_cmp(&away(b))
        })
        .unwrap();
    let [u, v] = part.sheet_uvs[nearest].map(|value| (value * SIZE as f32) as u32);
    sheet[((v * SIZE + u) * 4 + 3) as usize]
}

#[test]
fn a_large_design_stays_on_the_limb_it_lies_on() {
    let mut view = view(solid_png(8, 8));
    view.skin = Some(bent_skin());
    // Far wider than the limb, and right in front of the other stretch too.
    put(&mut view, front(0.1, 0.1), 0.3, false, true);
    for side in [1.0, -1.0] {
        assert!(ink_on_front(&view, 0.1 * side, 0.1) > 240);
        assert!(ink_on_front(&view, 0.1 * side, 0.2) > 240);
        for y in [0.02, 0.1, 0.2] {
            assert_eq!(ink_on_front(&view, 0.22 * side, y), 0, "{side} {y}");
        }
    }
    // A click on the other stretch does not take hold of it either.
    assert_eq!(view.tattoo_at(front(0.1, 0.2)).map(|(_, m)| m), Some(false));
    assert_eq!(view.tattoo_at(front(-0.1, 0.2)).map(|(_, m)| m), Some(true));
    assert!(view.tattoo_at(front(0.22, 0.1)).is_none());
    assert!(view.tattoo_at(front(-0.22, 0.1)).is_none());

    // Told to, it covers whatever lies within its reach.
    view.tattoos[0].placement.stay_on_part = false;
    view.touched();
    for x in [0.22, -0.22] {
        assert!(ink_on_front(&view, x, 0.1) > 240);
        assert!(view.tattoo_at(front(x, 0.1)).is_some());
    }
}

#[test]
fn a_design_wrapped_around_a_limb_leaves_the_next_one_clear() {
    let mut view = view(solid_png(8, 8));
    view.skin = Some(bent_skin());
    put(&mut view, front(0.1, 0.1), 0.25, true, false);
    let limb = view.tattoos[0].placement.wrap.unwrap();
    // Thick enough to take the other stretch for a part of itself.
    view.tattoos[0].placement.wrap = Some(LimbWrap {
        radius: 0.09,
        ..limb
    });
    assert!(ink_on_front(&view, 0.1, 0.1) > 240);
    assert_eq!(ink_on_front(&view, 0.22, 0.1), 0);
    view.tattoos[0].placement.stay_on_part = false;
    assert!(ink_on_front(&view, 0.1, 0.1) > 240);
}

#[test]
fn a_design_still_covers_a_loose_piece_of_skin() {
    // As the small pieces on some faces: they hang on nothing, and lie in the middle of it.
    let mut view = view(solid_png(8, 8));
    let mut skin = skin().as_ref().clone();
    for position in &mut skin[1].positions {
        position[1] += 0.001;
    }
    view.skin = Some(Arc::new(skin));
    put(&mut view, front(0.3, 0.19), 0.06, false, false);
    let sheet = view.sheet_rgba8(1024).unwrap();
    assert!(ink_at(&view, 0, 0.0, 0.95, 1024, &sheet) > 240);
    assert!(ink_at(&view, 1, 0.0, 0.05, 1024, &sheet) > 240);
}

#[test]
fn hidden_arms_leave_the_view_and_the_pointer_and_nothing_else() {
    let folder = tempfile::tempdir().unwrap();
    let mut application = application_with_arms(folder.path());
    let mut control = |value: Value| {
        let outcome = application.apply_editor_control("tattoo", &value);
        (outcome.ok, outcome.message, outcome.state)
    };
    let picture = folder.path().join("own.png");
    fs::write(&picture, solid_png(8, 8)).unwrap();
    let path = picture.to_string_lossy();
    let (_, _, state) = control(json!({"action": "add_design", "path": path}));
    let design = state["designs"][0]["design_id"].clone();
    let (ok, message, state) = control(json!({
        "action": "place", "design_id": design, "point": [0.22, 0.1, 0.04], "width_cm": 5}));
    assert!(ok, "{message}");
    assert_eq!(state["tattoos"][0]["stay_on_part"], json!(true));
    assert_eq!(state["arms_shown"], json!(true));
    assert!(!control(json!({"action": "show_arms"})).0);
    let faces = application.mesh.as_ref().unwrap().faces().count();
    let sheet = application.cdmw_tattoo.sheet_rgba8(256);
    let from_outside = |application: &LabApplication| {
        let skin = application.cdmw_tattoo.skin_in_view().unwrap();
        let hit = raycast_skin(skin, Vec3::new(1.0, 0.1, 0.0), Vec3::NEG_X, false);
        hit.unwrap().position.x
    };
    assert!((from_outside(&application) - 0.26).abs() < 1e-3);

    application.show_tattoo_arms(false).unwrap();
    let mesh = application.mesh.as_ref().unwrap();
    let hidden = mesh.viewport_hidden_faces();
    assert!(!hidden.is_empty() && mesh.faces().count() == faces);
    for (handle, face) in mesh.faces() {
        let corners = face
            .vertices
            .map(|vertex| mesh.vertex(vertex).unwrap().position);
        let middle = corners.map(Vec3::from_array).iter().sum::<Vec3>() / 3.0;
        // The cut runs across the outer stretch at y = 0.25.
        let arm = middle.x.abs() > 0.16 && middle.y < 0.25;
        if (middle.y - 0.25).abs() > 0.01 {
            assert_eq!(hidden.contains(&handle), arm, "{middle}");
        }
    }
    let visible = application.cdmw_visible_submeshes().unwrap();
    let drawn = mesh.draw_snapshot_for_submeshes(&visible).indices.len() / 3;
    assert_eq!(drawn, faces - hidden.len());
    // No frame around the tattoo on the arm, which would hang in the air.
    let tattoo = Vec3::new(0.22, 0.1, 0.04);
    assert!(!application.cdmw_tattoo.skin_shown_at(tattoo));
    assert!(
        application
            .cdmw_tattoo
            .skin_shown_at(Vec3::new(0.1, 0.1, 0.04))
    );
    // The skin behind is what a click reaches, and the tattoo on the arm is still there.
    assert!((from_outside(&application) - 0.14).abs() < 1e-3);
    assert_eq!(application.cdmw_tattoo.sheet_rgba8(256), sheet);
    let state = application.apply_editor_control("tattoo", &json!({"action": "state"}));
    assert_eq!(state.state["arms_shown"], json!(false));

    // They come back with the plain skin.
    application.end_cdmw_tattoos();
    assert!(
        application
            .mesh
            .as_ref()
            .unwrap()
            .viewport_hidden_faces()
            .is_empty()
    );
    assert!(application.cdmw_visible_submeshes().is_none());
}

#[test]
fn a_body_whose_arms_are_not_found_keeps_them_in_view() {
    let folder = tempfile::tempdir().unwrap();
    let (submeshes, mut layout) = bent_limbs();
    // The whole sheet moved: the arms' places on it hold no skin.
    for part in &mut layout.parts {
        part.sheet_uvs.iter_mut().for_each(|uv| uv[1] *= 0.3);
    }
    let mut application = application_with(folder.path(), (submeshes, layout));
    let hide = json!({"action": "show_arms", "visible": false});
    let outcome = application.apply_editor_control("tattoo", &hide);
    assert!(!outcome.ok && outcome.message.contains("could not be found"));
    assert_eq!(outcome.state["arms_shown"], json!(true));

    let (submeshes, mut layout) = bent_limbs();
    layout.kind = TattooKind::Face;
    let folder = tempfile::tempdir().unwrap();
    let mut application = application_with(folder.path(), (submeshes, layout));
    let outcome = application.apply_editor_control("tattoo", &hide);
    assert!(!outcome.ok && outcome.message.contains("no arms"));
}
