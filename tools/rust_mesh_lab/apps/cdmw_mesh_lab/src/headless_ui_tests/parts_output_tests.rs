use super::*;

#[test]
fn parts_layout_keeps_names_clear_and_view_include_independent() -> TestResult {
    let name = "CD_PHM_00_Mask_Belt_0105_01_01_01";
    let title = format!("0: {name}");
    for (size, font, density) in [
        (egui::vec2(1440.0, 1080.0), 11.0, "normal"),
        // The largest text size since P11 step 2 (6 to 16 pt).
        (egui::vec2(1000.0, 900.0), 16.0, "comfortable"),
    ] {
        let mut application = two_part_application()?;
        Arc::make_mut(application.document.as_mut().ok_or("document")?).lods[0].submeshes[0].name =
            name.into();
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(application, size);
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size": font, "density": density}));
        ui.application.cdmw_state["replacement"] = json!({
            "available": true, "comparison": "edit", "parts": [
                {"index": 0, "id": "owned:0", "included": true},
                {"index": 1, "id": "owned:1", "included": true}
            ]
        });
        ui.application.cdmw_state["physics"] = json!({"parts": [
            {"index": 0, "name": name, "kind": "cloth", "guide_counts": [3],
                "vertex_counts": [3], "jiggle_counts": [1]},
            {"index": 1, "name": "Part B", "kind": "jiggle", "vertex_counts": [3],
                "jiggle_counts": [2]}
        ]});
        ui.settle_layout();
        let before = ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint();
        let view = ui.list_checkbox_rect(&title, "View")?;
        let include = ui.list_checkbox_rect(&title, "Include")?;
        let first = ui.reveal(&title)?;
        let second = ui.reveal("1: Part B")?;
        assert!(view.right() < include.left());
        // The name's own height varies with its letters and the font, the row's middle does not.
        assert!(first.y_range().contains(view.center().y));
        assert!(
            second.top() - first.top() <= if font > 11.0 { 48.0 } else { 32.0 },
            "rows are no longer compact at {font}: {first:?}, {second:?}"
        );
        let badge = ui.label_rect("Cloth + jiggle").ok_or("physics badge")?;
        assert!(badge.left() > first.right(), "physics overlapped the name");
        assert!(badge.right() < view.left(), "physics overlapped View");
        ui.click(&title)?;
        assert_eq!(ui.application.selected_part_indices(), vec![0]);
        ui.last_actions.clear();
        // Selecting can move the list at large text (the selection line wraps).
        let view = ui.list_checkbox_rect(&title, "View")?;
        let include = ui.list_checkbox_rect(&title, "Include")?;
        ui.click_at(view.center());
        assert!(ui.application.cdmw_hidden_parts.contains(&0));
        assert!(!has_host_command(&ui.last_actions, "replacement_include"));
        let view = ui.list_checkbox_rect(&title, "View")?;
        ui.click_at(view.center());
        assert!(ui.application.cdmw_hidden_parts.is_empty());
        ui.last_actions.clear();
        let include = ui.list_checkbox_rect(&title, "Include").unwrap_or(include);
        ui.click_at(include.center());
        assert!(ui.last_actions.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_include", arguments, .. }
            if arguments == &json!({"part_ids": ["owned:0"], "included": false}))));
        assert!(ui.application.cdmw_hidden_parts.is_empty());
        ui.click(&title)?;
        ui.click("1: Part B")?;
        assert_eq!(ui.application.selected_part_indices(), vec![0, 1]);
        let physics = ui.reveal("Detected physics")?;
        let islands = ui
            .label_rect("Mesh islands")
            .ok_or("islands before physics")?;
        assert!(physics.top() > islands.bottom());
        assert!(ui.label_rect("Physics: Cloth + jiggle").is_none());
        ui.click("Detected physics")?;
        ui.reveal("Physics: Cloth + jiggle")?;
        ui.reveal("Physics: Jiggle contribution")?;
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            before
        );
        assert_eq!(ui.application.selected_part_indices(), vec![0, 1]);
    }
    Ok(())
}

#[test]
fn parts_delete_guidance_offers_free_edit_without_deleting_the_selection() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1080.0),
    );
    ui.click("0: Part A")?;
    let before = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    let actions = parts_actions_from_click(&mut ui, "Delete")?;
    assert!(!has_host_command(&actions, "topology"));
    ui.settle_layout();
    ui.reveal("Delete unavailable")?;
    ui.reveal("Deleting whole parts requires Free Edit. To remove a part from the exported PAC, untick Include instead.")?;
    // An output-mode refusal keeps its Free Edit advice.
    ui.reveal("Free Edit creates an OBJ package without the game rig or physics. Supported vertex and face deletion can stay in Exact output.")?;
    assert_eq!(ui.application.selected_part_indices(), vec![0]);
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        before
    );
    let actions = ui.actions_from_click("Choose Free Edit...")?;
    assert!(
        actions
            .iter()
            .any(|action| matches!(action, UiAction::ChooseCdmwFreeEdit))
    );
    assert!(!has_host_command(&actions, "topology"));
    assert!(ui.label_rect("Delete unavailable").is_none());
    Ok(())
}

#[test]
fn parts_delete_shortcut_explains_exact_and_routes_explicit_free_edit_part_deletion() -> TestResult
{
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1080.0),
    );
    ui.click("0: Part A")?;
    ui.frame(vec![key_event(egui::Key::Delete, true)]);
    ui.frame(vec![key_event(egui::Key::Delete, false)]);
    ui.settle_layout();
    ui.reveal("Delete unavailable")?;
    ui.click("Close")?;
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.last_actions.clear();
    ui.frame(vec![key_event(egui::Key::Delete, true)]);
    ui.frame(vec![key_event(egui::Key::Delete, false)]);
    assert!(ui.last_actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "topology", arguments, .. }
        if arguments["action"] == "delete" && arguments["params"]["delete_parts"] == true
            && arguments["selection"]["source_indices"] == json!([0])
            && arguments["selection"]["faces_by_submesh"] == json!({}))));
    Ok(())
}

#[test]
fn parts_delete_shortcut_keeps_supported_vertex_deletion_in_exact_output() -> TestResult {
    let mut application = triangle_application()?;
    let mesh = application.mesh.as_mut().ok_or("mesh")?;
    let vertex = mesh.vertices().next().ok_or("vertex")?.0;
    mesh.set_selection(Selection {
        vertices: HashSet::from([vertex]),
        ..Selection::default()
    })?;
    let mut ui =
        HeadlessUi::new_integrated_cdmw_for_controls(application, egui::vec2(1440.0, 1080.0));
    ui.frame(vec![key_event(egui::Key::Delete, true)]);
    ui.frame(vec![key_event(egui::Key::Delete, false)]);
    assert!(has_topology_action(&ui.last_actions, "delete"));
    assert!(ui.label_rect("Delete unavailable").is_none());
    assert_eq!(
        ui.application.cdmw_state["output_policy"],
        "exact_game_asset"
    );
    Ok(())
}

#[test]
fn under_automation_a_refused_delete_opens_no_dialog_and_says_why() -> TestResult {
    // Fredric (2026-11-17): driven runs left "Delete unavailable" open for good,
    // since nobody is there to close it.
    let mut application = triangle_application()?;
    let mesh = application.mesh.as_mut().ok_or("mesh")?;
    let vertex = mesh.vertices().next().ok_or("vertex")?.0;
    mesh.set_selection(Selection {
        vertices: HashSet::from([vertex]),
        ..Selection::default()
    })?;
    let mut ui =
        HeadlessUi::new_integrated_cdmw_for_controls(application, egui::vec2(1440.0, 1080.0));
    ui.application.cdmw_driven_by_automation = true;
    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 7,
        event: "command_result",
        label: "Select All".to_owned(),
        origin: None,
    });
    ui.frame(vec![key_event(egui::Key::Delete, true)]);
    ui.frame(vec![key_event(egui::Key::Delete, false)]);
    ui.settle_layout();
    assert!(!has_topology_action(&ui.last_actions, "delete"));
    assert!(ui.label_rect("Delete unavailable").is_none());
    assert!(ui.label_rect("Close").is_none());
    assert_eq!(
        ui.application.status,
        "Still running: Select All. Delete again when it has finished."
    );
    // Nothing is left to close: the same Delete goes through once the request is done.
    ui.application.cdmw_pending_request = None;
    ui.last_actions.clear();
    ui.frame(vec![key_event(egui::Key::Delete, true)]);
    ui.frame(vec![key_event(egui::Key::Delete, false)]);
    assert!(has_topology_action(&ui.last_actions, "delete"));
    Ok(())
}

#[test]
fn delete_while_a_request_runs_names_it_and_gives_no_free_edit_advice() -> TestResult {
    // Fredric saw "Wait for the current operation before deleting." followed by the
    // Free Edit advice, which has nothing to do with waiting (2026-11-15).
    let mut application = triangle_application()?;
    let mesh = application.mesh.as_mut().ok_or("mesh")?;
    let vertex = mesh.vertices().next().ok_or("vertex")?.0;
    mesh.set_selection(Selection {
        vertices: HashSet::from([vertex]),
        ..Selection::default()
    })?;
    let mut ui =
        HeadlessUi::new_integrated_cdmw_for_controls(application, egui::vec2(1440.0, 1080.0));
    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 7,
        event: "command_result",
        label: "Select All".to_owned(),
        origin: None,
    });
    ui.frame(vec![key_event(egui::Key::Delete, true)]);
    ui.frame(vec![key_event(egui::Key::Delete, false)]);
    assert!(!has_topology_action(&ui.last_actions, "delete"));
    ui.settle_layout();
    ui.reveal("Delete unavailable")?;
    ui.reveal("Still running: Select All. Delete again when it has finished.")?;
    assert!(ui
        .label_rect("Free Edit creates an OBJ package without the game rig or physics. Supported vertex and face deletion can stay in Exact output.")
        .is_none());
    assert!(ui.label_rect("Choose Free Edit...").is_none());
    ui.click("Close")?;
    // Once the request is done, the same Delete goes through in Exact output.
    ui.application.cdmw_pending_request = None;
    ui.last_actions.clear();
    ui.frame(vec![key_event(egui::Key::Delete, true)]);
    ui.frame(vec![key_event(egui::Key::Delete, false)]);
    assert!(has_topology_action(&ui.last_actions, "delete"));
    Ok(())
}

#[test]
fn a_finish_asked_for_while_a_request_is_in_flight_waits_and_is_sent_after_it() -> TestResult {
    // The set pass on the built app (2026-11-15): Finish arrived while a selection was
    // still being recorded, the action guard dropped it, and CDMW waited for ever.
    let root = tempfile::tempdir()?;
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1400.0, 1000.0));
    ui.settle_layout();
    ui.application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "finish-wait",
        1,
        0,
    ));
    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 1,
        event: "command_result",
        label: "Select all faces".to_owned(),
        origin: None,
    });
    ui.application.handle_actions(vec![UiAction::FinishCdmw]);
    assert!(
        ui.application.cdmw_finish_waiting,
        "the Finish was dropped while a request was in flight: {}",
        ui.application.status
    );
    // The request's result arrives; the waiting Finish is sent.
    ui.application.cdmw_pending_request = None;
    assert!(ui.application.send_waiting_cdmw_finish());
    assert!(!ui.application.cdmw_finish_waiting);
    assert!(matches!(&ui.application.cdmw_pending_request,
        Some(request) if request.label == "Finish Edit Mesh"));
    Ok(())
}

#[test]
fn a_finish_from_cdmw_runs_while_the_delete_guidance_is_open() -> TestResult {
    // The set pass on the built app (2026-11-15): Delete pressed while a selection ran
    // opened the guidance, and CDMW's Finish then never ran.
    let mut application = triangle_application()?;
    let mesh = application.mesh.as_mut().ok_or("mesh")?;
    let vertex = mesh.vertices().next().ok_or("vertex")?.0;
    mesh.set_selection(Selection {
        vertices: HashSet::from([vertex]),
        ..Selection::default()
    })?;
    let mut ui =
        HeadlessUi::new_integrated_cdmw_for_controls(application, egui::vec2(1440.0, 1080.0));
    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 7,
        event: "command_result",
        label: "Select All".to_owned(),
        origin: None,
    });
    ui.frame(vec![key_event(egui::Key::Delete, true)]);
    ui.frame(vec![key_event(egui::Key::Delete, false)]);
    ui.settle_layout();
    ui.reveal("Delete unavailable")?;
    ui.application.cdmw_pending_request = None; // the selection's result arrived
    ui.application
        .pending_host_commands
        .push("session.finish".to_owned());
    ui.last_actions.clear();
    ui.frame(Vec::new());
    assert!(
        ui.application.pending_host_commands.is_empty(),
        "CDMW's Finish stayed queued behind the Delete guidance"
    );
    assert!(
        ui.last_actions
            .iter()
            .any(|action| matches!(action, UiAction::FinishCdmw)),
        "CDMW's Finish did not run while the Delete guidance was open: {:?}",
        ui.last_actions
    );
    Ok(())
}

#[test]
fn parts_delete_guidance_keeps_last_part_and_preserves_modal_keyboard_ownership() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1080.0),
    );
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.click("All")?;
    assert!(!has_host_command(
        &parts_actions_from_click(&mut ui, "Delete")?,
        "topology"
    ));
    ui.settle_layout();
    ui.reveal("Keep at least one part when deleting")?;
    ui.last_actions.clear();
    ui.frame(vec![key_event(egui::Key::Delete, true)]);
    ui.frame(vec![key_event(egui::Key::Delete, false)]);
    assert!(!has_host_command(&ui.last_actions, "topology"));
    ui.frame(vec![key_event(egui::Key::Escape, true)]);
    ui.frame(vec![key_event(egui::Key::Escape, false)]);
    ui.settle_layout();
    assert!(ui.label_rect("Delete unavailable").is_none());
    assert_eq!(ui.application.selected_part_indices(), vec![0, 1]);
    Ok(())
}

#[test]
fn parts_delete_shortcut_leaves_focused_text_editing_in_charge() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 1080.0),
    );
    let context = ui.application.egui_context.clone();
    let mut text = "abc".to_owned();
    let mut actions = Vec::new();
    for frame in 0..3 {
        let events = match frame {
            1 => vec![key_event(egui::Key::Delete, true)],
            2 => vec![key_event(egui::Key::Delete, false)],
            _ => vec![],
        };
        let mut output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, ui.size)),
                events,
                ..Default::default()
            },
            |root| {
                let response = root.add(
                    egui::TextEdit::singleline(&mut text)
                        .id(egui::Id::new("owned-delete-text"))
                        .cursor_at_end(false),
                );
                if frame == 0 {
                    response.request_focus();
                }
                actions.extend(ui.application.draw_cdmw_ui(root));
            },
        );
        output.textures_delta.clear();
    }
    assert_eq!(text, "bc");
    assert!(!has_topology_action(&actions, "delete"));
    assert!(!has_host_command(&actions, "topology"));
    ui.settle_layout();
    assert!(ui.label_rect("Delete unavailable").is_none());
    Ok(())
}

#[test]
fn parts_delete_guidance_keeps_refit_and_replacement_outputs_protected() -> TestResult {
    for (policy, refit_assets) in [
        ("exact_game_asset", json!([{"label": "Owned armor PAC"}])),
        ("replacement_game_asset", json!([])),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
            two_part_application()?,
            egui::vec2(1440.0, 1080.0),
        );
        ui.application.cdmw_state["output_policy"] = json!(policy);
        ui.application.cdmw_state["archive_refit_assets"] = refit_assets;
        ui.click("0: Part A")?;
        assert!(!has_host_command(
            &parts_actions_from_click(&mut ui, "Delete")?,
            "topology"
        ));
        ui.settle_layout();
        ui.reveal("Finish Mesh, then choose Continue editing modified mesh before deleting whole parts. Use Include in the new session to remove parts from game output.")?;
        assert!(ui.label_rect("Choose Free Edit...").is_none());
        assert_eq!(ui.application.cdmw_state["output_policy"], policy);
        assert_eq!(ui.application.selected_part_indices(), vec![0]);
    }
    Ok(())
}

#[test]
fn parts_panel_uses_available_height_and_keeps_scroll_and_selection_across_tabs() -> TestResult {
    fn visible_rows(ui: &HeadlessUi) -> Vec<(String, Rect)> {
        ui.output
            .shapes
            .iter()
            .filter_map(|clipped| match &clipped.shape {
                egui::Shape::Text(text)
                    // A long name is cut in its middle: "0: Co…onent 00".
                    if text.galley.job.text.contains("onent ")
                        && clipped.clip_rect.contains_rect(text.visual_bounding_rect())
                        && text.visual_bounding_rect().bottom() <= ui.size.y =>
                {
                    Some((text.galley.job.text.clone(), text.visual_bounding_rect()))
                }
                _ => None,
            })
            .collect()
    }
    for (size, font, density) in [
        (egui::vec2(1440.0, 1080.0), 11.0, "normal"),
        // The largest text size since P11 step 2 (6 to 16 pt).
        (egui::vec2(1000.0, 900.0), 16.0, "comfortable"),
        (egui::vec2(800.0, 1200.0), 11.0, "normal"),
    ] {
        let mut application = two_part_application()?;
        let document = Arc::make_mut(application.document.as_mut().ok_or("document")?);
        let template = document.lods[0].submeshes[0].clone();
        document.lods[0].submeshes = (0..80)
            .map(|index| {
                let mut part = template.clone();
                part.name = format!("Component {index:02}");
                part
            })
            .collect();
        application.mesh = Some(WorkingMesh::from_document(document)?);
        let mut ui = HeadlessUi::new_integrated_cdmw(application, size);
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size": font, "density": density}));
        ui.settle_layout();
        ui.click("0: Component 00")?;
        let tabs = ui.label_rect("Mesh islands").ok_or("tabs")?;
        let import = ui.label_rect("Import Replacement…");
        let before = visible_rows(&ui);
        // The list has nearly half of the panel, above the tabs.
        assert!(
            before.len() >= if font > 11.0 { 4 } else { 8 },
            "too few rows at {size:?}: {}",
            before.len()
        );
        let bottom = before.last().ok_or("rows")?.1.bottom();
        assert!(
            bottom > ui.parts_bottom() - 130.0 && bottom < ui.parts_bottom(),
            "list does not use available height: bottom {bottom}, size {size:?}"
        );
        ui.scroll_parts(-350.0);
        ui.settle_layout();
        let scrolled = visible_rows(&ui);
        assert_ne!(before[0].0, scrolled[0].0, "list did not scroll");
        assert_eq!(ui.label_rect("Mesh islands"), Some(tabs));
        assert_eq!(ui.label_rect("Import Replacement…"), import);
        ui.click("Mesh islands")?;
        ui.reveal("Select a part, then an island to move, scale or edit it.")?;
        ui.click("Parts")?;
        assert_eq!(
            visible_rows(&ui),
            scrolled,
            "Parts scroll changed between tabs"
        );
        assert_eq!(ui.application.selected_part_indices(), vec![0]);
        for tab in [
            CdmwInspectorTab::Layers,
            CdmwInspectorTab::History,
            CdmwInspectorTab::Material,
        ] {
            ui.open_tab(tab);
            assert_eq!(
                visible_rows(&ui),
                scrolled,
                "Parts scroll changed with the {tab:?} tab under it"
            );
        }
        let collapse = ui.sidebar_button("Collapse Inspector").ok_or("collapse")?;
        ui.click_at(collapse.rect.center());
        ui.settle_layout();
        let expand = ui.sidebar_button("Expand Inspector").ok_or("expand")?;
        ui.click_at(expand.rect.center());
        ui.settle_layout();
        assert_eq!(
            visible_rows(&ui),
            scrolled,
            "Parts scroll changed after collapsing the panel"
        );
        assert_eq!(ui.application.selected_part_indices(), vec![0]);
        assert!(ui.application.viewport_rect.ok_or("viewport")?.width() >= 100.0);
    }
    Ok(())
}

#[test]
fn material_sections_ask_for_a_part_and_apply_to_the_one_chosen_above() -> TestResult {
    const HINT: &str = "Select one or more parts in the list above.";
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1100.0),
    );
    ui.application.cdmw_state["translucency"] = json!({"available": true, "parts": [
        {"index": 0, "id": "a", "translucency": null},
        {"index": 1, "id": "b", "translucency": null}
    ]});
    ui.settle_layout();
    ui.click("Translucency (experimental)")?;
    ui.reveal(HINT)?;
    assert!(ui.actions_from_click("Apply translucency")?.is_empty());
    // The list stays above the material controls, so both show while choosing.
    ui.click("1: Part B")?;
    assert!(ui.label_rect("Apply translucency").is_some());
    assert!(
        ui.label_rect(HINT).is_none(),
        "the hint stays after a part was selected"
    );
    let actions = ui.actions_from_click("Apply translucency")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_translucency", arguments, .. }
        if arguments["part_ids"] == json!(["b"]))));
    Ok(())
}

#[test]
fn a_hidden_part_s_row_still_opens_its_menu_and_shows_it_again() -> TestResult {
    // Review of P5's third part: a hidden part's row sits in a disabled scope, and a
    // disabled row takes no right-click, so its menu (and Show All) never opened.
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1080.0),
    );
    ui.settle_layout();
    let view = ui.list_checkbox_rect("1: Part B", "View")?;
    ui.click_at(view.center());
    assert!(ui.application.cdmw_hidden_parts.contains(&1));
    let row = ui.reveal("1: Part B")?.center();
    ui.frame(vec![Event::PointerMoved(row)]);
    ui.frame(vec![pointer_button(row, PointerButton::Secondary, true)]);
    ui.frame(vec![pointer_button(row, PointerButton::Secondary, false)]);
    ui.settle_layout();
    ui.last_actions.clear();
    ui.click("Show All")?;
    assert!(ui.last_actions.iter().any(|action| matches!(action,
        UiAction::SetPartVisibility { indices, visible: true } if indices.contains(&1))));
    assert!(ui.application.cdmw_hidden_parts.is_empty());
    // A shown row's left click still selects it.
    ui.click("1: Part B")?;
    assert_eq!(ui.application.selected_part_indices(), vec![1]);
    Ok(())
}

#[test]
fn parts_list_menu_isolates_and_hides_like_the_scene_panel() {
    use crate::cdmw_ui::cdmw_part_visibility_actions;

    let [(isolate_label, isolate), (hide_label, hide)] =
        cdmw_part_visibility_actions(&[1, 2], &[0, 1, 2, 3]);
    assert_eq!((isolate_label, hide_label), ("Isolate", "Hide"));
    let visibility = |actions: &[UiAction]| -> Vec<(Vec<u32>, bool)> {
        actions
            .iter()
            .filter_map(|action| match action {
                UiAction::SetPartVisibility { indices, visible } => {
                    Some((indices.clone(), *visible))
                }
                _ => None,
            })
            .collect()
    };
    // Isolate hides every other part and shows the chosen ones; Include is never touched.
    assert_eq!(
        visibility(&isolate),
        vec![(vec![0, 3], false), (vec![1, 2], true)]
    );
    assert_eq!(visibility(&hide), vec![(vec![1, 2], false)]);
    assert!(
        isolate
            .iter()
            .chain(&hide)
            .all(|action| matches!(action, UiAction::SetPartVisibility { .. }))
    );
}
