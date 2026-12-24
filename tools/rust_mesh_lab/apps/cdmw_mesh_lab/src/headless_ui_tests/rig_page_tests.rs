//! Rig page: palette-filtered bone list, viewport bone picking, weight diagnostics,
//! the inline weight table and the live pose / clip controls.

use super::*;

fn command_arguments<'a>(actions: &'a [UiAction], expected: &str) -> Option<&'a Value> {
    actions.iter().find_map(|action| match action {
        UiAction::CdmwCommand {
            command, arguments, ..
        } if *command == expected => Some(arguments),
        _ => None,
    })
}

fn rig_state() -> Value {
    json!({
        "available": true, "skinned": true, "weighted_vertex_count": 3,
        "source_weights_available": true, "selected_bone_index": 0,
        "weight_edit_capability": {"enabled": true, "reason": "", "palette_size": 2, "eligible_submesh_indices": [0]},
        "bones": [
            {"index": 0, "name": "Root", "parent_index": -1, "position": [0.0, 0.0, 0.0],
             "in_palette": true, "palette_slot": 0, "influence_count": 3, "palette_reason": ""},
            {"index": 1, "name": "Spine", "parent_index": 0, "position": [0.5, 0.5, 0.0],
             "in_palette": true, "palette_slot": 1, "influence_count": 0, "palette_reason": ""},
            {"index": 2, "name": "Tail", "parent_index": 0, "position": [1.0, 0.0, 0.0],
             "in_palette": false, "palette_slot": -1, "influence_count": 0,
             "palette_reason": "Not in this PAC's 2-bone palette."}
        ],
        "selected_vertex_weights": [{
            "submesh_index": 0, "vertex_index": 1, "influences": [[0, 0.75], [1, 0.25]],
            "influences_resolved": true, "influence_slots": [[0, 0.75], [1, 0.25]],
            "influence_labels": [], "selected_bone_weight": 0.75, "total_weight": 1.0,
            "invalid": false, "capacity": 4
        }]
    })
}

fn rig_ui() -> Result<HeadlessUi, Box<dyn std::error::Error>> {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 1400.0),
    );
    ui.application.cdmw_state["authoring_enabled"] = json!(true);
    ui.application.cdmw_state["skeleton"] = rig_state();
    ui.application.cdmw_state["rig_diagnostics"] = json!({
        "available": true, "truncated": false,
        "kinds": {
            "zero_weight": {"count": 1, "parts": [{"submesh_index": 0, "vertices": [1]}]},
            "unnormalized": {"count": 0, "parts": []},
            "over_cap": {"count": 0, "parts": []},
            "cloth_4slot": {"count": 2, "parts": [{"submesh_index": 0, "vertices": [0, 2]}]}
        }
    });
    ui.application.cdmw_state["rig_pose"] = json!({
        "available": true, "enabled": false, "selected_rotation": [0.0, 0.0, 0.0],
        "posed_bone_count": 0, "poses": ["Rest", "Crouch"], "active_pose": "",
        "clip": {"loaded": true, "ready": true, "playing": false, "time_seconds": 0.0,
                 "duration_seconds": 2.0, "source": "walk.paa", "blockers": []}
    });
    ui.application.refresh_cdmw_skeleton_overlay();
    ui.click("Select All")?;
    ui.open_rig_page();
    Ok(ui)
}

#[test]
fn rig_bone_list_filters_by_palette_all_and_weighted() -> TestResult {
    let mut ui = rig_ui()?;
    ui.click("0: Root")?;
    ui.reveal("1: Spine")?;
    assert!(
        ui.label_rect("2: Tail").is_none(),
        "Editable lists only palette bones"
    );
    ui.click("Search bones")?;
    ui.frame(vec![Event::Text("tail".to_owned())]);
    assert!(
        ui.label_rect("2: Tail").is_none(),
        "Tail is outside the PAC palette"
    );
    ui.click("All .pab Bones")?;
    ui.reveal("2: Tail")?;
    ui.reveal("not in PAC")?;
    ui.last_actions.clear();
    ui.click("2: Tail")?;
    assert_eq!(
        command_arguments(&ui.last_actions, "rig_select_bone").map(|a| a["bone_index"].clone()),
        Some(json!(2))
    );
    ui.application.cdmw_rig.search.clear();
    ui.application.cdmw_rig.filter = cdmw_rig::RigBoneFilter::Weighted;
    ui.click("0: Root")?;
    ui.reveal("0: Root")?;
    assert!(ui.label_rect("1: Spine").is_none(), "Spine moves no vertex");
    Ok(())
}

#[test]
fn rig_diagnostic_selectors_select_the_listed_vertices() -> TestResult {
    let mut ui = rig_ui()?;
    ui.click("Check weights")?;
    let actions = ui.actions_from_click("Zero-Weight (1)")?;
    assert!(
        actions
            .iter()
            .any(|a| matches!(a, UiAction::SelectRigDiagnostic("zero_weight")))
    );
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .vertices
            .len(),
        1
    );
    ui.click("Cloth 4-Slot (2)")?;
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .vertices
            .len(),
        2
    );
    Ok(())
}

#[test]
fn rig_pose_and_clip_controls_dispatch_preview_only_commands() -> TestResult {
    let mut ui = rig_ui()?;
    ui.click("Pose test")?;
    let actions = ui.actions_from_click("Pose preview")?;
    assert_eq!(
        command_arguments(&actions, "rig_pose_preview"),
        Some(&json!({"enabled": true}))
    );
    let actions = ui.actions_from_click("Crouch")?;
    assert_eq!(
        command_arguments(&actions, "rig_pose_apply_preset"),
        Some(&json!({"pose": "Crouch"}))
    );
    let actions = ui.actions_from_click("Reset all poses")?;
    assert_eq!(
        command_arguments(&actions, "rig_pose_reset"),
        Some(&json!({"scope": "all"}))
    );
    let actions = ui.actions_from_click("Reset bone")?;
    assert_eq!(
        command_arguments(&actions, "rig_pose_reset"),
        Some(&json!({"scope": "bone"}))
    );
    let actions = ui.actions_from_click("Play")?;
    assert_eq!(
        command_arguments(&actions, "rig_clip_playback"),
        Some(&json!({"playing": true}))
    );
    let actions = ui.actions_from_click("Load .paa clip...")?;
    assert!(
        actions
            .iter()
            .any(|a| matches!(a, UiAction::ChooseCdmwRigClip))
    );
    let actions = ui.actions_from_click("Clear clip")?;
    assert!(command_arguments(&actions, "rig_clip_clear").is_some());
    ui.reveal("walk.paa · 0.00 / 2.00 s")?;
    Ok(())
}

#[test]
fn rig_weight_table_shows_capacity_and_routes_inline_edits_with_the_selection() -> TestResult {
    let mut ui = rig_ui()?;
    ui.click("Vertex weights")?;
    ui.reveal("SM 0 · V 1 · Root 0.750, Spine 0.250 · Σ 1.000")?;
    ui.reveal("cap 4")?;
    let routed = ui
        .application
        .cdmw_command_arguments(
            "rig_set_weight",
            json!({"weight": 0.5, "bone_index": 0, "vertex": [0, 1]}),
        )
        .map_err(|error| format!("routing failed: {error}"))?;
    assert_eq!(routed["vertex"], json!([0, 1]));
    assert!(routed["selection"]["vertices_by_submesh"]["0"].is_array());
    Ok(())
}

#[test]
fn rig_bone_picking_finds_the_nearest_projected_bone_and_takes_the_click() -> TestResult {
    let mut ui = rig_ui()?;
    ui.click("Pick bones in viewport")?;
    assert!(ui.application.cdmw_rig.pick_bones);
    let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
    let spine = ui
        .application
        .camera
        .project(Vec3::new(0.5, 0.5, 0.0), rectangle)
        .ok_or("projection")?;
    let point = Vec2::new(spine.screen.x, spine.screen.y);
    assert_eq!(ui.application.rig_bone_at(point, rectangle), Some(1));
    assert_eq!(
        ui.application
            .rig_bone_at(point + Vec2::new(200.0, 200.0), rectangle),
        None
    );
    // In Weighted Only, Spine (no influence) is not pickable.
    ui.application.cdmw_rig.filter = cdmw_rig::RigBoneFilter::Weighted;
    assert_ne!(ui.application.rig_bone_at(point, rectangle), Some(1));
    ui.application.cdmw_rig.filter = cdmw_rig::RigBoneFilter::Editable;
    let selection = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .selection
        .clone();
    assert!(
        ui.application
            .handle_rig_pick_pointer(&ViewportPointerEvent::PrimaryPressed(point), rectangle)
    );
    assert!(
        ui.application
            .handle_rig_pick_pointer(&ViewportPointerEvent::PrimaryReleased(point), rectangle)
    );
    assert_eq!(
        ui.application.mesh.as_ref().ok_or("mesh")?.selection,
        selection
    );
    ui.application.cdmw_rig.pick_bones = false;
    assert!(
        !ui.application
            .handle_rig_pick_pointer(&ViewportPointerEvent::PrimaryPressed(point), rectangle)
    );
    Ok(())
}

#[test]
fn rig_pose_overlay_replaces_draw_positions_only_while_shown() -> TestResult {
    let mut ui = rig_ui()?;
    let bytes =
        br#"{"version": 1, "parts": [{"submesh_index": 0, "positions": [[1, 9.0, 8.0, 7.0]]}]}"#;
    let overlay = cdmw_rig::parse_rig_pose(bytes, "abc").ok_or("parse")?;
    assert_eq!(overlay.positions.get(&(0, 1)), Some(&[9.0, 8.0, 7.0]));
    assert!(cdmw_rig::parse_rig_pose(br#"{"version": 2, "parts": []}"#, "x").is_none());
    assert!(
        cdmw_rig::parse_rig_pose(
            br#"{"version": 1, "parts": [{"submesh_index": 0, "positions": [[1, 1.0, 2.0]]}]}"#,
            "x"
        )
        .is_none()
    );
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    let bind = mesh.draw_snapshot();
    let bind_positions = mesh.vertices().map(|(_, v)| v.position).collect::<Vec<_>>();
    ui.application.cdmw_rig.pose = Some(overlay);
    ui.application.cdmw_rig.pose_displayed = false;
    let hidden = ui.application.cdmw_rig_posed_snapshot(bind.clone(), None);
    assert_eq!(hidden.positions, bind.positions);
    ui.application.cdmw_rig.pose_displayed = true;
    let posed = ui.application.cdmw_rig_posed_snapshot(bind.clone(), None);
    assert!(posed.positions.contains(&[9.0, 8.0, 7.0]));
    assert_ne!(posed.draw_revision, bind.draw_revision);
    // The working mesh keeps the bind pose.
    let after = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .vertices()
        .map(|(_, v)| v.position)
        .collect::<Vec<_>>();
    assert_eq!(after, bind_positions);
    // Display-only pose updates recompute smooth normals and suppress the persistent-edit red heatmap.
    assert_ne!(posed.normals, bind.normals);
    ui.application.ensure_deformation_reference();
    ui.application.deformation_heatmap_enabled = true;
    ui.application.cdmw_rig.pose_displayed = true;
    assert!(
        cdmw_ui::cdmw_pose_display_deformation_reference(
            ui.application.cdmw_rig.pose_displayed,
            ui.application.deformation_heatmap_enabled,
            ui.application.deformation_reference.as_mut(),
            None,
            None,
            Some(&posed),
        )
        .is_none()
    );
    ui.application.cdmw_rig.pose_displayed = false;
    assert!(
        cdmw_ui::cdmw_pose_display_deformation_reference(
            ui.application.cdmw_rig.pose_displayed,
            ui.application.deformation_heatmap_enabled,
            ui.application.deformation_reference.as_mut(),
            None,
            None,
            Some(&bind),
        )
        .is_some()
    );
    Ok(())
}

#[test]
fn rig_touch_up_brush_strokes_carry_mode_strength_and_symmetry() -> TestResult {
    let mut ui = rig_ui()?;
    assert_eq!(ui.application.rig_brush_stroke(), None);
    ui.click("Add weight")?;
    let stroke = ui.application.rig_brush_stroke().ok_or("brush")?;
    assert_eq!(stroke["mode"], json!("add"));
    assert_eq!(stroke["normalize"], json!(true));
    assert_eq!(stroke["symmetry"], json!(false));
    assert_eq!(ui.application.selection_tool, SelectionTool::Brush);
    assert!(!ui.application.cdmw_rig.pick_bones);
    ui.click("L ↔ R symmetry")?;
    ui.click("Smooth weights")?;
    let stroke = ui.application.rig_brush_stroke().ok_or("brush")?;
    assert_eq!(
        (stroke["mode"].clone(), stroke["symmetry"].clone()),
        (json!("smooth"), json!(true))
    );
    // Leaving the Rig page, or another selection mode, ends the brush.
    ui.application.cdmw_rail_page = None;
    assert_eq!(ui.application.rig_brush_stroke(), None);
    ui.open_rig_page();
    ui.application.selection_tool = SelectionTool::Lasso;
    ui.frame(Vec::new());
    assert_eq!(ui.application.rig_brush_stroke(), None);
    assert!(ui.application.cdmw_rig.brush.is_none());
    Ok(())
}

#[test]
fn rig_cleanup_buttons_dispatch_selection_commands() -> TestResult {
    let mut ui = rig_ui()?;
    ui.application.cdmw_state["skeleton"]["parts"] = json!([
        {"index": 0, "name": "Body", "vertex_count": 3, "weighted_vertex_count": 3},
        {"index": 1, "name": "Cape", "vertex_count": 3, "weighted_vertex_count": 3}]);
    ui.frame(Vec::new());
    for (label, command) in [
        ("Smooth Selected", "rig_smooth_weights"),
        ("Set / Flood", "rig_set_weight"),
        ("Prune Tiny", "rig_prune_weights"),
        ("Mirror L → R", "rig_mirror_weights"),
        ("Mirror R → L", "rig_mirror_weights"),
    ] {
        let actions = ui.actions_from_click(label)?;
        let arguments =
            command_arguments(&actions, command).ok_or(format!("{label} sent no {command}"))?;
        assert!(
            arguments.get("selection").is_none(),
            "the shared router adds the live selection"
        );
    }
    let actions = ui.actions_from_click("Mirror R → L")?;
    assert_eq!(
        command_arguments(&actions, "rig_mirror_weights"),
        Some(&json!({"direction": "r_to_l"}))
    );
    ui.click("Copy weights")?;
    ui.click("Choose a Part")?;
    ui.click("Cape")?;
    let actions = ui.actions_from_click("Transfer from Reference")?;
    assert_eq!(
        command_arguments(&actions, "rig_transfer_reference_weights"),
        Some(&json!({"source_part": 1}))
    );
    for command in [
        "rig_paint_stroke",
        "rig_smooth_weights",
        "rig_prune_weights",
        "rig_mirror_weights",
        "rig_transfer_reference_weights",
    ] {
        let routed = ui
            .application
            .cdmw_command_arguments(command, json!({}))
            .map_err(|error| format!("routing failed: {error}"))?;
        assert!(
            routed["selection"]["vertices_by_submesh"]["0"].is_array(),
            "{command}"
        );
    }
    Ok(())
}

#[test]
fn a_finished_weight_brush_stroke_is_one_host_request_not_a_local_edit() -> TestResult {
    let mut ui = rig_ui()?;
    let root = tempdir()?;
    ui.application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "rig-brush",
        1,
        0,
    ));
    ui.application
        .mesh
        .as_mut()
        .ok_or("mesh")?
        .set_selection(Selection::default())?;
    ui.click("Set weight")?;
    let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
    ui.application.brush_radius = 24.0;
    // The open panel leaves the view narrower than it was when the model was framed.
    ui.application
        .camera
        .frame_all_in_viewport(ui.application.mesh.as_ref().ok_or("mesh")?, rectangle);
    assert!(ui.application.ensure_projection(rectangle));
    let centre = ui
        .application
        .projection
        .as_ref()
        .ok_or("projection")?
        .interaction
        .elements
        .iter()
        .find_map(|element| {
            matches!(element.handle, ProjectedHandle::Vertex(_)).then_some(element.position)
        })
        .ok_or("projected vertex")?;
    let points = (0..5)
        .map(|i| centre + Vec2::new(i as f32 * 4.0 - 8.0, 0.0))
        .collect::<Vec<_>>();
    ui.drag(&points, PointerButton::Primary);
    let pending = ui
        .application
        .cdmw_pending_request
        .as_ref()
        .ok_or("no host request")?;
    assert_eq!(pending.label, "Paint weights");
    assert!(
        !ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .vertices
            .is_empty()
    );
    Ok(())
}

#[test]
fn paint_weights_in_blender_hands_the_active_bone_to_blender_bridge() -> TestResult {
    let mut ui = rig_ui()?;
    let actions = ui.actions_from_click("Paint Weights in Blender (Experimental)...")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_edit"),
        Some(&json!({"start_in": "weight_paint", "bone": "Root"}))
    );
    Ok(())
}

#[test]
fn a_playing_clip_steps_on_frames_alone_and_pause_waits_for_the_frame_in_flight() -> TestResult {
    let mut ui = rig_ui()?;
    let root = tempdir()?;
    ui.application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "rig-clip",
        1,
        0,
    ));
    ui.click("Pose test")?;
    ui.application.cdmw_state["rig_pose"]["clip"]["playing"] = json!(true);
    ui.application.tick_rig_clip();
    assert!(
        ui.application.cdmw_pending_request.is_none(),
        "the first tick only starts the clock"
    );
    std::thread::sleep(std::time::Duration::from_millis(200));
    ui.frame(Vec::new());
    let pending = ui
        .application
        .cdmw_pending_request
        .as_ref()
        .ok_or("no frame request")?;
    assert_eq!(pending.label, "Play clip");
    // Pause while that frame is in flight: no second request now, Pause once it lands.
    ui.click("Pause")?;
    assert!(ui.application.cdmw_rig.clip_pause_pending);
    assert_eq!(
        ui.application
            .cdmw_pending_request
            .as_ref()
            .map(|p| p.label.as_str()),
        Some("Play clip")
    );
    ui.application.cdmw_pending_request = None;
    ui.application.tick_rig_clip();
    assert_eq!(
        ui.application
            .cdmw_pending_request
            .as_ref()
            .map(|p| p.label.as_str()),
        Some("Clip playback")
    );
    assert!(!ui.application.cdmw_rig.clip_pause_pending);
    Ok(())
}

#[test]
fn rig_game_archive_clip_and_donor_pac_buttons_name_their_source() -> TestResult {
    let mut ui = rig_ui()?;
    ui.application.cdmw_state["skeleton"]["parts"] = json!([
        {"index": 0, "name": "Body", "vertex_count": 3, "weighted_vertex_count": 3}]);
    ui.frame(Vec::new());
    ui.click("Pose test")?;
    let actions = ui.actions_from_click("From Game Archives...")?;
    assert_eq!(
        command_arguments(&actions, "rig_clip_load"),
        Some(&json!({"source": "archive"}))
    );
    // One weighted Part has no other open Part to copy from, but an outside donor still works.
    ui.click("Copy weights")?;
    ui.reveal("Donor PAC File...")?;
    let actions = ui.actions_from_click("Donor PAC from Game Archives...")?;
    assert_eq!(
        command_arguments(&actions, "rig_transfer_reference_weights"),
        Some(&json!({"source": "archive"}))
    );
    let actions = ui.actions_from_click("Donor PAC File...")?;
    assert!(
        actions
            .iter()
            .any(|a| matches!(a, UiAction::ChooseCdmwRigDonor))
    );
    Ok(())
}

#[test]
fn cdmw_asking_for_the_bind_pose_during_a_clip_frame_switches_the_preview_off_after_it()
-> TestResult {
    let mut ui = rig_ui()?;
    let root = tempdir()?;
    ui.application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "rig-bind",
        1,
        0,
    ));
    ui.application.cdmw_state["rig_pose"]["clip"]["playing"] = json!(true);
    ui.application.cdmw_rail_page = Some(CdmwRailPage::RigWeights);
    ui.application
        .submit_cdmw_command("rig_clip_step", json!({"seconds": 0.2}), "Play clip");
    let bind_pose = || HostEvent::CdmwCommand {
        command: "rig_pose_preview",
        label: "Pose preview",
        arguments: json!({"enabled": false}),
    };
    // Live Link staging while a clip frame is in flight: not refused, deferred.
    ui.application.handle_cdmw_host_event(bind_pose());
    assert!(ui.application.cdmw_rig.pose_off_pending);
    assert_eq!(
        ui.application
            .cdmw_pending_request
            .as_ref()
            .map(|p| p.label.as_str()),
        Some("Play clip")
    );
    ui.application.cdmw_pending_request = None;
    ui.application.tick_rig_clip();
    let pending = ui
        .application
        .cdmw_pending_request
        .as_ref()
        .ok_or("no pose request")?;
    assert_eq!(pending.label, "Pose preview");
    assert!(!ui.application.cdmw_rig.pose_off_pending);
    // Idle, it goes at once, as the checkbox sends it.
    ui.application.cdmw_pending_request = None;
    ui.application.handle_cdmw_host_event(bind_pose());
    assert!(!ui.application.cdmw_rig.pose_off_pending);
    assert_eq!(
        ui.application
            .cdmw_pending_request
            .as_ref()
            .map(|p| p.label.as_str()),
        Some("Pose preview")
    );
    Ok(())
}
