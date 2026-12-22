use super::*;

#[test]
fn editable_item_set_groups_keep_view_and_include_independent() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1080.0),
    );
    ui.application.cdmw_state["archive_refit_assets"] = json!([
        {"path": "upper.pac", "part_indices": [0]}, {"path": "lower.pac", "part_indices": [1]}]);
    ui.application.cdmw_state["replacement"] = json!({
        "available": false, "item_set": true, "comparison": "edit",
        "groups": [{"id": "upper", "name": "upper.pac"}, {"id": "lower", "name": "lower.pac"}],
        "parts": [{"id": "upper:0", "index": 0, "asset_id": "upper", "included": true},
                  {"id": "lower:0", "index": 1, "asset_id": "lower", "included": true}]
    });
    ui.settle_layout();
    ui.reveal("upper.pac")?;
    ui.reveal("lower.pac")?;
    assert!(!ui.application.cdmw_has_archive_refit());
    let before = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    let view = ui.list_checkbox_rect("lower.pac", "View")?;
    ui.click_at(view.center());
    assert!(ui.application.cdmw_hidden_parts.contains(&1));
    assert!(!has_host_command(&ui.last_actions, "replacement_include"));
    ui.click_at(view.center());
    let include = ui.list_checkbox_rect("lower.pac", "Include")?;
    ui.click_at(include.center());
    assert!(ui.last_actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_include", arguments, .. }
        if arguments["part_ids"] == json!(["lower:0"]) && arguments["included"] == false)));
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        before
    );
    Ok(())
}

#[test]
fn reference_pieces_inspector_switch_and_view_do_not_edit_geometry() -> TestResult {
    let root = tempdir()?;
    let mut application = triangle_application()?;
    let snapshot = application.mesh.as_ref().ok_or("mesh")?.draw_snapshot();
    application.cdmw_reference_pieces = vec![crate::cdmw_session::LoadedReferencePiece {
        index: 1,
        name: "lower.pac".into(),
        visible: true,
        part_count: 1,
        snapshot: snapshot.clone(),
        textures: Vec::new(),
        layers: Vec::new(),
        material_presentations: Vec::new(),
    }];
    let mut bridge = CdmwBridge::for_test(root.path().to_owned(), "set", 1, 0);
    bridge.set_reference_files_for_test(vec!["upper.pac".into(), "lower.pac".into()]);
    let messages = bridge.capture_messages_for_test();
    application.cdmw_bridge = Some(bridge);
    let mut ui = HeadlessUi::new_integrated_cdmw(application, egui::vec2(1440.0, 1080.0));
    ui.settle_layout();
    ui.click("Reference pieces")?;
    ui.reveal("lower.pac")?;
    ui.click("View")?;
    assert!(!ui.application.cdmw_reference_pieces[0].visible);
    ui.click("View")?;
    assert!(ui.application.cdmw_reference_pieces[0].visible);
    assert_eq!(
        ui.application.mesh.as_ref().ok_or("mesh")?.draw_snapshot(),
        snapshot
    );
    // No edit went to CDMW; the editor's command list (P12) is the only message.
    assert!(
        messages
            .try_iter()
            .all(|message| message["event"] == "commands_state")
    );
    ui.click("Switch editable piece")?;
    ui.click("lower.pac")?;
    assert!(
        ui.last_actions
            .iter()
            .any(|action| matches!(action, UiAction::SwitchItemPiece(1)))
    );
    // The UI harness records actions; the application's handler sends the owned index.
    ui.application
        .handle_actions(vec![UiAction::SwitchItemPiece(1)]);
    // The command list may be published again first (its availability follows the
    // selection); the switch is the first other message.
    let mut message = messages.recv_timeout(std::time::Duration::from_secs(1))?;
    while message["event"] == "commands_state" {
        message = messages.recv_timeout(std::time::Duration::from_secs(1))?;
    }
    assert_eq!(message["event"], "switch_item_piece");
    assert_eq!(message["index"], 1);
    assert_eq!(message["session_id"], "set");
    Ok(())
}

/// Fredric's report on a set's Parts list: the Physics column read "Unknown p..." on
/// every row, and the file rows' tick boxes sat left of the part rows'. Header, file
/// rows and part rows share one grid at every width and density; a long physics badge
/// is shown whole; a part that was not inspected leaves its cell empty.
#[test]
fn item_set_parts_list_shares_one_column_grid_and_shows_physics_whole() -> TestResult {
    let long_badge = "Cloth + jiggle (source)";
    for (panel, font, density) in [
        (300.0, 10.0, "compact"),
        (380.0, 10.0, "normal"),
        (640.0, 10.0, "normal"),
        (380.0, 15.0, "comfortable"),
        (640.0, 15.0, "comfortable"),
    ] {
        let case = format!("panel {panel}, font {font}, {density}");
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
            two_part_application()?,
            egui::vec2(1600.0, 1080.0),
        );
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size": font, "density": density}));
        crate::cdmw_layout::restore(
            &ui.application.egui_context,
            &json!({"cdmw_right_panels": panel}),
        );
        ui.application.cdmw_state["archive_refit_assets"] = json!([
            {"path": "upper.pac", "part_indices": [0]}, {"path": "lower.pac", "part_indices": [1]}]);
        ui.application.cdmw_state["replacement"] = json!({
            "available": false, "item_set": true, "comparison": "edit",
            "groups": [{"id": "upper", "name": "upper.pac"}, {"id": "lower", "name": "lower.pac"}],
            "parts": [{"id": "upper:0", "index": 0, "asset_id": "upper", "included": true},
                      {"id": "lower:0", "index": 1, "asset_id": "lower", "included": true}]
        });
        ui.application.cdmw_state["physics"] = json!({"parts": [
            {"index": 0, "kind": "cloth", "source_only": true, "jiggle_counts": [2]},
            {"index": 1, "kind": "unknown"}]});
        ui.settle_layout();
        ui.reveal("upper.pac")?;
        let right = ui.application.viewport_rect.ok_or("viewport")?.right();
        for column in ["View", "Include"] {
            let header = ui
                .label_rect_where(column, |rect| rect.left() > right)
                .ok_or_else(|| format!("{case}: {column} header"))?;
            for row in ["upper.pac", "0: Part A", "lower.pac", "1: Part B"] {
                // The box nearest the header on the row's line. A text's visual box
                // includes descenders, so "on the line" allows half a row height.
                let label = ui.reveal(row)?;
                let rect = ui
                    .output
                    .shapes
                    .iter()
                    .filter_map(|clipped| match &clipped.shape {
                        egui::Shape::Rect(shape)
                            if (8.0..=40.0).contains(&shape.rect.width())
                                && (shape.rect.width() - shape.rect.height()).abs() < 1.0
                                && (shape.rect.center().y - label.center().y).abs()
                                    < label.height().max(shape.rect.height()) * 0.5
                                && clipped.clip_rect.contains_rect(shape.rect) =>
                        {
                            Some(shape.rect)
                        }
                        _ => None,
                    })
                    .min_by(|a, b| {
                        (a.center().x - header.center().x)
                            .abs()
                            .total_cmp(&(b.center().x - header.center().x).abs())
                    })
                    .ok_or_else(|| format!("{case}: no {column} box beside {row}"))?;
                assert!(
                    (rect.center().x - header.center().x).abs() <= 1.0,
                    "{case}: {row} {column} box at {} but header at {}",
                    rect.center().x,
                    header.center().x
                );
            }
        }
        let painted = |label: &str| {
            ui.output
                .shapes
                .iter()
                .find_map(|clipped| match &clipped.shape {
                    egui::Shape::Text(text)
                        if text.galley.job.text == label
                            && text.visual_bounding_rect().left() > right =>
                    {
                        Some(text.galley.elided)
                    }
                    _ => None,
                })
        };
        // At the default width and wider the whole badge shows; narrower, the name keeps
        // its share and the badge truncates (its tooltip has the whole text).
        if panel >= 640.0 || (panel >= 380.0 && font <= 10.0) {
            assert_eq!(
                painted(long_badge),
                Some(false),
                "{case}: the badge is cut off"
            );
        } else {
            assert!(
                painted(long_badge).is_some(),
                "{case}: the badge is missing"
            );
        }
        assert_eq!(
            painted("Physics"),
            Some(false),
            "{case}: the header is cut off"
        );
        assert_eq!(
            painted("0: Part A"),
            Some(false),
            "{case}: the part name is cut off"
        );
        assert_eq!(
            painted("Unknown physics"),
            None,
            "{case}: an uninspected part shows a badge"
        );
    }
    Ok(())
}

/// A set of two files: Part A is upper.pac's, Part B is lower.pac's.
fn two_file_set(selected: Vec<u32>) -> Result<HeadlessUi, Box<dyn std::error::Error>> {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1080.0),
    );
    let state = &mut ui.application.cdmw_state;
    state["output_policy"] = json!("exact_game_asset");
    state["mesh_format"] = json!("pac");
    state["lod_index"] = json!(0);
    state["archive_refit_assets"] = json!([
        {"path": "upper.pac", "part_indices": [0]}, {"path": "lower.pac", "part_indices": [1]}]);
    state["replacement"] = json!({
        "available": false, "item_set": true, "comparison": "edit",
        "groups": [{"id": "upper", "name": "upper.pac"}, {"id": "lower", "name": "lower.pac"}],
        "parts": [{"id": "upper:0", "index": 0, "asset_id": "upper", "included": true},
                  {"id": "lower:0", "index": 1, "asset_id": "lower", "included": true}]
    });
    ui.application
        .handle_actions(vec![UiAction::SetPartSelection(selected)]);
    ui.settle_layout();
    Ok(ui)
}

const ONE_FILE: &str =
    "Select parts from one .pac file. In a set, these commands change one file at a time.";

/// What one click on `label` sent.
fn press(ui: &mut HeadlessUi, label: &str) -> Result<Vec<UiAction>, Box<dyn std::error::Error>> {
    ui.last_actions.clear();
    ui.click(label)?;
    Ok(std::mem::take(&mut ui.last_actions))
}

/// Fredric's report: opening a set greyed almost every mesh command.
#[test]
fn a_part_of_a_set_takes_the_mesh_commands() -> TestResult {
    let mut ui = two_file_set(vec![1])?;
    for (label, action) in [
        ("Subdivide", "subdivide"),
        ("Refine Smooth", "refine_smooth"),
        ("Extrude Faces", "extrude"),
        ("Inset", "inset"),
        ("Duplicate Selection", "duplicate"),
        ("Weld", "weld"),
        ("Delete Selection", "delete"),
    ] {
        let sent = press(&mut ui, label)?;
        assert!(
            sent.iter().any(|sent| matches!(sent,
                UiAction::CdmwTopology { action: name, .. } if *name == action)),
            "{label} did not run"
        );
    }
    for (label, action) in [
        ("Remove Doubles", "remove_doubles"),
        ("Fill Holes", "fill_holes"),
        ("Repair Winding", "fix_winding"),
        ("Flip Normals", "flip_normals"),
        ("Auto Unwrap", "uv_transform"),
    ] {
        let sent = press(&mut ui, label)?;
        assert!(
            sent.iter().any(|sent| matches!(sent,
                UiAction::CdmwMeshAction { action: name, .. } if *name == action)),
            "{label} did not run"
        );
    }
    // These would collapse or empty the whole Part, so they wait for picked elements.
    for label in ["Merge", "Dissolve", "Split"] {
        let sent = press(&mut ui, label)?;
        assert!(
            !sent
                .iter()
                .any(|sent| matches!(sent, UiAction::CdmwTopology { .. })),
            "{label} ran on a whole part"
        );
    }
    Ok(())
}

#[test]
fn picked_faces_of_a_set_belong_to_one_file() -> TestResult {
    let mut ui = two_file_set(Vec::new())?;
    let faces = |ui: &HeadlessUi, part: Option<u32>| -> std::collections::HashSet<_> {
        ui.application
            .mesh
            .iter()
            .flat_map(|mesh| mesh.faces())
            .filter(|(_, face)| part.is_none_or(|part| face.submesh == part))
            .map(|(handle, _)| handle)
            .collect()
    };
    for (part, runs) in [(Some(0), true), (Some(1), true), (None, false)] {
        let chosen = faces(&ui, part);
        let mesh = ui.application.mesh.as_mut().ok_or("mesh")?;
        let mut selection = mesh.selection.clone();
        selection.faces = chosen;
        mesh.set_selection(selection)?;
        ui.settle_layout();
        let sent = press(&mut ui, "Separate")?;
        assert_eq!(
            sent.iter().any(|sent| matches!(
                sent,
                UiAction::CdmwTopology {
                    action: "separate",
                    ..
                }
            )),
            runs,
            "{part:?}"
        );
    }
    Ok(())
}

#[test]
fn a_selection_across_two_files_of_a_set_says_why_the_commands_wait() -> TestResult {
    for selected in [vec![0, 1], Vec::new()] {
        let mut ui = two_file_set(selected.clone())?;
        for label in ["Subdivide", "Remove Doubles", "Delete Selection"] {
            let sent = press(&mut ui, label)?;
            assert!(
                !sent.iter().any(|sent| matches!(
                    sent,
                    UiAction::CdmwTopology { .. } | UiAction::CdmwMeshAction { .. }
                )),
                "{label} ran on {selected:?}"
            );
        }
        ui.open_menu(CdmwTopMenu::Mesh);
        assert!(ui.label_rect(ONE_FILE).is_some(), "{selected:?}");
        assert!(ui.label_rect("Switch to Free Edit").is_none());
    }
    // The Parts list's own buttons give the same reason instead of a refusal later.
    let mut ui = two_file_set(vec![0, 1])?;
    let sent = press(&mut ui, "Duplicate")?;
    assert!(!has_host_command(&sent, "topology"));
    Ok(())
}

/// Fredric's report: a set's file rows looked like the parts under them.
#[test]
fn a_set_file_row_heads_its_parts() -> TestResult {
    let mut ui = two_file_set(Vec::new())?;
    let file = ui.reveal("upper.pac")?;
    let part = ui.reveal("0: Part A")?;
    assert!(
        ui.label_rect_where("Parts: 1", |rect| {
            (rect.center().y - file.center().y).abs() < 4.0 && rect.left() > file.right()
        })
        .is_some(),
        "the number of parts is not on the file's row"
    );
    let bar = ui
        .output
        .shapes
        .iter()
        .find_map(|clipped| match &clipped.shape {
            egui::Shape::Rect(shape)
                if shape.rect.contains_rect(file) && shape.rect.height() < 40.0 =>
            {
                Some(shape.clone())
            }
            _ => None,
        })
        .ok_or("the file row has no bar")?;
    assert_ne!(
        bar.fill,
        ui.application
            .egui_context
            .global_style()
            .visuals
            .panel_fill
    );
    assert!(!bar.rect.intersects(part), "{:?} covers {part:?}", bar.rect);

    // The name takes the file's Parts, and gives them back.
    ui.click_at(file.center());
    ui.settle_layout();
    assert_eq!(ui.application.selected_part_indices(), vec![0]);
    ui.click_at(file.center());
    ui.settle_layout();
    assert!(ui.application.selected_part_indices().is_empty());

    // The arrow at the start of the bar folds the Parts away.
    let arrow = egui::pos2(bar.rect.left() + 10.0, file.center().y);
    ui.click_at(arrow);
    ui.settle_layout();
    assert!(ui.label_rect("0: Part A").is_none());
    assert!(ui.label_rect("1: Part B").is_some());
    ui.click_at(arrow);
    ui.settle_layout();
    assert!(ui.label_rect("0: Part A").is_some());
    Ok(())
}

#[test]
fn a_long_file_name_keeps_the_end_that_tells_it_from_the_others() -> TestResult {
    let mut ui = two_file_set(Vec::new())?;
    crate::cdmw_layout::restore(
        &ui.application.egui_context,
        &json!({"cdmw_right_panels": 300.0}),
    );
    let name = "cd_m0001_00_deliverance_phm_hand_24003_long.pac";
    ui.application.cdmw_state["replacement"]["groups"][0]["name"] = json!(name);
    ui.settle_layout();
    let shown = ui
        .output
        .shapes
        .iter()
        .find_map(|clipped| match &clipped.shape {
            egui::Shape::Text(text) if text.galley.job.text.starts_with("cd_m") => {
                Some((text.galley.job.text.clone(), text.galley.elided))
            }
            _ => None,
        })
        .ok_or("the file row")?;
    assert!(
        shown.0.contains('…') && shown.0.ends_with(".pac"),
        "{shown:?}"
    );
    assert!(!shown.1, "{shown:?} is cut again");
    Ok(())
}
