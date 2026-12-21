use super::*;

fn command_arguments(actions: &[UiAction], expected: &str) -> Option<Value> {
    actions.iter().find_map(|action| match action {
        UiAction::CdmwCommand {
            command, arguments, ..
        } if *command == expected => Some(arguments.clone()),
        _ => None,
    })
}

fn extensions() -> Value {
    json!({
        "available": true, "reason": "", "experimental": true,
        "body": "character/model/1_pc/2_phw/nude/phw_00_nude_0001.pac",
        "outfits": ["character/model/1_pc/1_phm/armor/phm_00_upperbody_0001.pac"],
        "cross_body": {"settings": null, "label": "", "detected": {
            "source_rig": "character/model/1_pc/1_phm", "target_rig": "character/model/1_pc/2_phw",
            "source_label": "Kliff (1_phm)", "target_label": "Damiane (2_phw)"}},
        "jiggle_transfer": {"settings": null, "can_undo": false, "can_redo": false,
                            "part_names": ["Sleeve", "Plate"], "summary": "", "error": "", "notes": [],
                            "stale": false},
        "body_hiding": {"choice": null, "tags": null, "conflict_warning": "Ships the shared descriptor.",
                        "tags_error": ""},
        "batch": {"outfits": []},
    })
}

fn refit_ui(state: Value) -> Result<HeadlessUi, Box<dyn std::error::Error>> {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 1_400.0),
    );
    ui.application.cdmw_state["authoring_enabled"] = json!(true);
    ui.application.cdmw_state["morph_refit"] = json!({
        "profile_id": "owned-profile",
        "state_revision": 7,
        "available_profiles": [["owned-profile", "Owned Profile"]],
        "values": [],
        "definitions": [],
        "driver_submesh_indices": [0],
        "refit": {"garment_submesh_indices": [1, 2], "garment_settings": []}
    });
    ui.application.cdmw_state["morph_refit_extensions"] = state;
    ui.click("Morph & Refit")?;
    ui.click("Fit")?;
    // Collapsed until the user opens it, so the Fit tab stays short.
    assert!(ui.label_rect("Cross-Body Port").is_none());
    ui.click("Port & build options (Experimental)")?;
    Ok(ui)
}

#[test]
fn the_helper_announces_and_decodes_the_refit_batch_event() {
    let root = tempfile::tempdir().expect("temporary directory");
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "refit", 1, 0);
    let messages = bridge.capture_messages_for_test();
    bridge.announce_hello(0, 0).expect("hello");
    let hello = messages
        .recv_timeout(std::time::Duration::from_secs(5))
        .expect("hello sent");
    assert!(
        hello["capabilities"]
            .as_array()
            .expect("capabilities")
            .iter()
            .any(|value| value == cdmw_session::HOST_REFIT_BATCH_CAPABILITY)
    );
    let event = bridge.decode_host_event_for_test(json!({
        "event": "refit_batch", "protocol": cdmw_session::PROTOCOL, "session_id": "refit",
        "process_generation": 1, "state": {"busy": true, "finished": []}}));
    let HostEvent::RefitBatch(state) = event else {
        panic!("refit_batch was not decoded: {event:?}");
    };
    assert_eq!(state["busy"], true);
    for command in [
        "refit_jiggle_transfer",
        "refit_body_hiding",
        "refit_port_outfit",
        "refit_batch",
    ] {
        assert!(
            cdmw_session::host_cdmw_panel_command(command).is_some(),
            "{command} is not a host panel command"
        );
    }
}

#[test]
fn the_fit_tab_offers_the_port_and_applies_a_jiggle_transfer() -> TestResult {
    let mut ui = refit_ui(extensions())?;
    ui.reveal("This outfit is made for Kliff (1_phm); the body is Damiane (2_phw).")?;
    let actions = ui.actions_from_click("Cross-Body Port…")?;
    assert_eq!(
        command_arguments(&actions, "refit_port_outfit"),
        Some(json!({"action": "choose"}))
    );
    ui.application.cdmw_refit_extensions.strength_percent = 40.0;
    ui.application.cdmw_refit_extensions.max_distance_mm = 25.0;
    let actions = ui.actions_from_click("Apply jiggle transfer")?;
    assert_eq!(
        command_arguments(&actions, "refit_jiggle_transfer"),
        Some(json!({"action": "apply", "settings": {
            "strength": 0.4, "max_distance": 0.025, "region": "all", "selected_parts": [],
            "exclude_rigid": true, "blend_bone_weights": true}}))
    );
    // Undo and Refresh preview follow CDMW's history and preview state.
    ui.click_in_rail("Undo")?;
    assert!(ui.last_actions.is_empty());
    let mut state = extensions();
    state["cross_body"]["settings"] = json!({"strict_palette": true});
    state["cross_body"]["label"] = json!("Kliff (1_phm) to Damiane (2_phw)");
    state["jiggle_transfer"]["settings"] = json!({
        "version": 1, "strength": 0.4, "max_distance": 0.025, "region": "selected",
        "selected_parts": ["Plate"], "exclude_rigid": true, "blend_bone_weights": false});
    state["jiggle_transfer"]["can_undo"] = json!(true);
    state["jiggle_transfer"]["stale"] = json!(true);
    state["jiggle_transfer"]["summary"] =
        json!("Preview: 12 of 40 garment vertices take the body's jiggle (LOD 0).");
    ui.application.cdmw_state["morph_refit_extensions"] = state;
    ui.settle_layout();
    ui.reveal("Porting Kliff (1_phm) to Damiane (2_phw)")?;
    ui.reveal("Preview: 12 of 40 garment vertices take the body's jiggle (LOD 0).")?;
    // A changed record replaces the edited copy.
    assert_eq!(ui.application.cdmw_refit_extensions.region, "selected");
    assert!(!ui.application.cdmw_refit_extensions.blend_weights);
    ui.last_actions.clear();
    ui.click_in_rail("Undo")?;
    assert_eq!(
        command_arguments(&ui.last_actions, "refit_jiggle_transfer"),
        Some(json!({"action": "undo"}))
    );
    assert_eq!(
        command_arguments(
            &ui.actions_from_click("Refresh preview")?,
            "refit_jiggle_transfer"
        ),
        Some(json!({"action": "preview"}))
    );
    assert_eq!(
        command_arguments(&ui.actions_from_click("Stop porting")?, "refit_port_outfit"),
        Some(json!({"action": "clear"}))
    );
    Ok(())
}

#[test]
fn body_hiding_loads_shipped_tags_and_chooses_one() -> TestResult {
    let mut ui = refit_ui(extensions())?;
    assert_eq!(
        command_arguments(
            &ui.actions_from_click("Load shipped shrink tags")?,
            "refit_body_hiding"
        ),
        Some(json!({"action": "load_tags"}))
    );
    let mut state = extensions();
    state["body_hiding"]["tags"] = json!([
        {"group": "Upper body", "tags": [{"tag": "Upperbody", "hides": ["Nude", "Underwear"]}]},
        {"group": "Feet", "tags": [{"tag": "Foot", "hides": ["Nude"]}]},
    ]);
    ui.application.cdmw_state["morph_refit_extensions"] = state.clone();
    ui.settle_layout();
    ui.choose(
        "Shrink tag",
        "Unchanged (the outfit's own tag)",
        "Upperbody",
    )?;
    let actions = ui.last_actions.clone();
    assert_eq!(
        command_arguments(&actions, "refit_body_hiding"),
        Some(json!({"action": "set", "choice": {"tag": "Upperbody"}}))
    );
    state["body_hiding"]["choice"] = json!({"version": 1, "tag": "Upperbody"});
    ui.application.cdmw_state["morph_refit_extensions"] = state;
    ui.settle_layout();
    ui.reveal("Hides: Nude, Underwear")?;
    ui.click("Custom rule (Advanced)")?;
    ui.reveal("Ships the shared descriptor.")?;
    ui.application.cdmw_refit_extensions.remove_receivers = "Underwear".to_owned();
    assert_eq!(
        command_arguments(
            &ui.actions_from_click("Use custom rule")?,
            "refit_body_hiding"
        ),
        Some(json!({"action": "set", "choice": {
            "tag": "Upperbody", "custom": true, "add": [], "remove": ["Underwear"]}}))
    );
    assert_eq!(
        command_arguments(
            &ui.actions_from_click("Clear body hiding")?,
            "refit_body_hiding"
        ),
        Some(json!({"action": "clear"}))
    );
    Ok(())
}

#[test]
fn the_batch_queue_drawer_adds_starts_and_reports_outfits() -> TestResult {
    let mut ui = refit_ui(extensions())?;
    ui.click("Batch Queue")?;
    assert!(ui.actions_from_click("Start batch")?.is_empty());
    assert_eq!(
        command_arguments(&ui.actions_from_click("Add outfit…")?, "refit_batch"),
        Some(json!({"action": "add_outfit"}))
    );
    let mut state = extensions();
    state["batch"]["outfits"] = json!(["character/model/1_pc/1_phm/armor/phm_00_foot_0001.pac"]);
    ui.application.cdmw_state["morph_refit_extensions"] = state;
    ui.settle_layout();
    ui.reveal("phm_00_foot_0001.pac")?;
    let start = ui.actions_from_click("Start batch")?;
    assert_eq!(
        command_arguments(&start, "refit_batch"),
        Some(
            json!({"action": "start", "bundle": false, "bundle_name": "Refit outfits",
                    "reference_body": true, "body_weights": true})
        )
    );
    ui.application
        .handle_cdmw_host_event(HostEvent::RefitBatch(json!({
            "busy": true, "outfits": ["character/model/1_pc/1_phm/armor/phm_00_foot_0001.pac"],
            "progress": {"0": "Fitting phm_00_foot_0001.pac..."}, "finished": [], "report": null,
            "message": "", "failure": ""})));
    ui.settle_layout();
    ui.reveal("Fitting phm_00_foot_0001.pac...")?;
    assert_eq!(
        command_arguments(&ui.actions_from_click("Cancel batch")?, "refit_batch"),
        Some(json!({"action": "cancel"}))
    );
    ui.application
        .handle_cdmw_host_event(HostEvent::RefitBatch(json!({
            "busy": false, "outfits": [], "progress": {},
            "finished": [{"index": 0, "outfit": "character/model/1_pc/1_phm/armor/phm_00_foot_0001.pac",
                          "status": "needs_manual_touch_up", "label": "Needs manual touch-up",
                          "reason": "A sample lies behind the skin."}],
            "report": {"counts": {}, "cancelled": false, "bundle_path": "", "bundle_note": "",
                       "flagged": ["character/model/1_pc/1_phm/armor/phm_00_foot_0001.pac"]},
            "message": "Batch finished.", "failure": ""})));
    ui.settle_layout();
    ui.reveal("phm_00_foot_0001.pac: Needs manual touch-up")?;
    assert_eq!(
        command_arguments(&ui.actions_from_click("Show in Browse")?, "refit_batch"),
        Some(json!({"action": "show_flagged",
                    "outfit": "character/model/1_pc/1_phm/armor/phm_00_foot_0001.pac"}))
    );
    Ok(())
}

#[test]
fn jiggle_regions_and_motion_preview_follow_the_refit_transfer() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 1_100.0),
    );
    ui.application.cdmw_state["jiggle"] = json!({
        "available": false, "blocked_by": "morph_refit",
        "reason": "Physics inspection is blocked by Morph & Refit. Existing physics data is unchanged.",
        "parts": [], "overlay_parts": [],
        "refit_transfer": {"available": false, "stale": true, "reason": "", "overlay_parts": []}
    });
    ui.click_tool_button("Jiggle")?;
    ui.reveal("Apply Transfer body jiggle in Morph & Refit > Fit to preview it here.")?;
    assert!(ui.label_rect("Show jiggle regions").is_none());
    ui.application.cdmw_state["jiggle"]["refit_transfer"] = json!({
        "available": true, "stale": false, "experimental": true, "reason": "",
        "summary": "Preview: 1 of 3 garment vertices take the body's jiggle (LOD 0).",
        "overlay_parts": [{"index": 0, "name": "Sleeve", "preview": {
            "available": true, "vertex_count": 3, "original_bytes": [255, 255, 255],
            "current_bytes": [15, 9, 255], "original_vertices": [], "current_vertices": [1]}}]
    });
    ui.settle_layout();
    ui.reveal("Morph & Refit jiggle transfer (Experimental)")?;
    ui.reveal("Preview: 1 of 3 garment vertices take the body's jiggle (LOD 0).")?;
    ui.click("Show jiggle regions")?;
    let colours = ui.application.cdmw_jiggle.region_colours.clone().unwrap();
    assert_eq!(colours[0], colours[2]);
    assert_ne!(colours[0], colours[1]);
    // Vertex motion only: a refit session has no single decoded rig.
    ui.reveal("Play preview")?;
    assert!(ui.label_rect("Decoded bones").is_none());
    assert!(ui.application.cdmw_jiggle.approximate_only);
    // A stale preview leaves the viewport untinted until it is refreshed.
    ui.application.cdmw_state["jiggle"]["refit_transfer"]["available"] = json!(false);
    ui.application.publish_mesh_snapshot();
    assert!(ui.application.cdmw_jiggle.region_colours.is_none());
    Ok(())
}

#[test]
fn a_ported_outfit_opens_the_rig_pose_test() -> TestResult {
    let mut state = extensions();
    state["cross_body"]["settings"] = json!({"strict_palette": true});
    state["cross_body"]["label"] = json!("Kliff (1_phm) to Damiane (2_phw)");
    let mut ui = refit_ui(state)?;
    let actions = ui.actions_from_click("Pose-test in Rig")?;
    assert!(
        actions
            .iter()
            .any(|action| matches!(action, UiAction::OpenRigPoseTest))
    );
    assert_eq!(
        ui.application.cdmw_rail_page,
        Some(CdmwRailPage::RigWeights)
    );
    Ok(())
}
