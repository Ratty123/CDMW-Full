use super::*;

#[test]
fn failed_paint_part_switch_cannot_reuse_the_previous_stack() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw(
        triangle_application()?, egui::vec2(1440.0, 980.0),
    );
    let app = &mut ui.application;
    app.cdmw_pbr_paint.resolution = 128;
    app.start_pbr_paint_session();
    assert!(app.cdmw_pbr_paint.session.is_some(), "{}", app.status);
    app.cdmw_pbr_paint.target_material = 42;
    app.start_pbr_paint_session();
    assert!(app.status.contains("no triangles"), "{}", app.status);
    assert!(app.cdmw_pbr_paint.session.is_none());
    assert!(app.cdmw_pbr_paint.session_material.is_none());
    assert!(!app.cdmw_pbr_paint.active);
    assert!(app.cdmw_pbr_paint.active_history_counts().is_none());
    Ok(())
}

#[test]
fn session_bar_uses_paint_history_and_blocks_geometry_undo_mid_stroke() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw(
        triangle_application()?, egui::vec2(1440.0, 980.0),
    );
    let snap = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    let stack = cdmw_texel::TextureSetStack::from_crimson_desert_maps(
        16, 16, Some(&[128u8; 16 * 16 * 4]), None, None,
    )?;
    let mut session = cdmw_paint::PaintSession::new(snap, stack, false)?;
    session.add_paint_layer("layer".into(), "Brush".into(), Default::default(), 1.0)?;
    ui.application.cdmw_pbr_paint.session = Some(session);
    ui.application.cdmw_pbr_paint.active = true;
    ui.application.cdmw_pbr_paint.sync_strokes_to_undo = false;
    ui.application.cdmw_state["undo_count"] = json!(0);
    ui.settle_layout();
    assert!(ui.hover_text("Undo")?.contains("Undo Paint"));
    assert!(
        ui.actions_from_click("Undo")?
            .iter()
            .any(|a| matches!(a, UiAction::Undo))
    );
    assert_eq!(
        ui.application.cdmw_pbr_paint.active_history_counts(),
        Some((0, 1))
    );
    assert!(ui.hover_text("Redo")?.contains("Redo Paint"));
    assert!(
        ui.actions_from_click("Redo")?
            .iter()
            .any(|a| matches!(a, UiAction::Redo))
    );
    assert_eq!(
        ui.application.cdmw_pbr_paint.active_history_counts(),
        Some((1, 0))
    );
    ui.application.cdmw_state["undo_count"] = json!(2);
    for in_viewport in [true, false] {
        ui.application.cdmw_pbr_paint.stroke_in_flight = in_viewport;
        ui.application.cdmw_pbr_paint.uv_drag_active = !in_viewport;
        ui.application.handle_actions(vec![UiAction::Undo]);
        assert!(ui.application.status.contains("stroke to finish"));
        assert_eq!(ui.application.cdmw_pbr_paint.active_history_counts(), Some((1, 0)));
    }
    ui.application.cdmw_pbr_paint.uv_drag_active = false;
    ui.application.cdmw_pbr_paint.active = false;
    ui.settle_layout();
    let tooltip = ui.hover_text("Undo")?;
    assert!(
        tooltip.contains("Undo") && !tooltip.contains("Undo Paint"),
        "{tooltip}"
    );
    Ok(())
}

fn history_ui(cursor: usize) -> Result<HeadlessUi, Box<dyn std::error::Error>> {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1400.0, 1000.0));
    ui.application.cdmw_state["history_entries"] = json!([
        {"action":"jiggle", "label":"Set jiggle contribution"},
        {"action":"jiggle", "label":"Set jiggle contribution"},
        {"action":"select", "label":"Select"}
    ]);
    ui.application.cdmw_state["history_cursor"] = json!(cursor);
    ui.application.cdmw_state["undo_count"] = json!(cursor);
    ui.application.cdmw_state["redo_count"] = json!(3 - cursor);
    ui.open_tab(CdmwInspectorTab::History);
    Ok(ui)
}

fn right_click(ui: &mut HeadlessUi, label: &str) -> TestResult {
    let position = ui.reveal(label)?.center();
    ui.frame(vec![Event::PointerMoved(position)]);
    ui.frame(vec![pointer_button(
        position,
        PointerButton::Secondary,
        true,
    )]);
    ui.frame(vec![pointer_button(
        position,
        PointerButton::Secondary,
        false,
    )]);
    ui.settle_layout();
    Ok(())
}

#[test]
fn action_history_selects_duplicate_labels_without_editing_and_undoes_from_context_menu()
-> TestResult {
    let mut ui = history_ui(3)?;
    let geometry = ui.application.mesh.as_ref().unwrap().geometry_revision;
    let selection = ui.application.mesh.as_ref().unwrap().selection.clone();
    assert!(
        ui.actions_from_click("● 2. Set jiggle contribution")?
            .is_empty()
    );
    assert_eq!(ui.application.cdmw_history.selected, Some(1));
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().geometry_revision,
        geometry
    );
    assert_eq!(ui.application.mesh.as_ref().unwrap().selection, selection);
    right_click(&mut ui, "● 1. Set jiggle contribution")?;
    assert_eq!(ui.application.cdmw_history.selected, Some(0));
    assert!(ui.label_rect("Restore through here").is_none());
    let actions = ui.actions_from_click("Undo from here")?;
    assert!(matches!(
        actions.as_slice(),
        [UiAction::CdmwHistoryCursor {
            cursor: 0,
            revision: 0
        }]
    ));
    Ok(())
}

#[test]
fn texture_entries_name_their_texture_and_arrive_while_a_request_is_pending() -> TestResult {
    let mut ui = history_ui(3)?;
    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 4,
        event: "command_result",
        label: "Select".into(),
        origin: Some(CdmwRequestOrigin::Selection),
    });
    ui.application
        .handle_cdmw_host_event(HostEvent::HistoryUpdate(json!({
            "history_entries": [
                {"action": "transform", "label": "Move", "state": "applied"},
                {"action": "texture_edit", "label": "Texture edit", "state": "applied",
                 "texture": "cd_phm_00_ub_00_0374_d.dds"},
                {"action": "transform", "label": "Scale", "state": "undone"}
            ],
            "history_cursor": 2,
            "undo_count": 2,
            "redo_count": 1,
            "history_revision": 7
        })));
    // The pending request is untouched and the editor stays open.
    assert!(ui.application.cdmw_pending_request.is_some());
    assert!(!ui.application.cdmw_exit_requested);
    ui.settle_layout();
    assert!(
        ui.label_rect("● 2. Texture edit · cd_phm_00_ub_00_0374_d.dds")
            .is_some()
    );
    assert!(ui.label_rect("○ 3. Scale").is_some());
    // A malformed update changes nothing.
    ui.application
        .handle_cdmw_host_event(HostEvent::HistoryUpdate(json!({
            "history_entries": [], "history_cursor": 5
        })));
    assert_eq!(ui.application.cdmw_state["history_cursor"], json!(2));
    Ok(())
}

#[test]
fn action_history_restores_through_undone_entry_and_blocks_unconfirmed_requests() -> TestResult {
    let mut ui = history_ui(1)?;
    right_click(&mut ui, "○ 3. Select")?;
    assert!(ui.label_rect("Undo from here").is_none());
    let actions = ui.actions_from_click("Restore through here")?;
    assert!(matches!(
        actions.as_slice(),
        [UiAction::CdmwHistoryCursor {
            cursor: 3,
            revision: 0
        }]
    ));

    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 2,
        event: "command_result",
        label: "Select".into(),
        origin: Some(CdmwRequestOrigin::Selection),
    });
    right_click(&mut ui, "○ 2. Set jiggle contribution")?;
    assert!(ui.actions_from_click("Restore through here")?.is_empty());
    Ok(())
}
