use super::*;

fn bridge_ui(state: Value) -> Result<HeadlessUi, Box<dyn std::error::Error>> {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 1_100.0),
    );
    ui.application.cdmw_state["authoring_enabled"] = json!(true);
    ui.application
        .handle_cdmw_host_event(HostEvent::BlenderBridge(state));
    ui.settle_layout();
    ui.open_menu(CdmwTopMenu::Blender);
    ui.reveal("Edit in Blender")?;
    Ok(ui)
}

fn connected() -> Value {
    json!({"link": "connected", "link_label": "Connected", "sync": "in_sync", "sync_label": "In sync",
           "blender": "5.1.1", "version_note": "", "message": "Blender 5.1.1 connected.",
           "fast_apply": false, "return_waiting": null, "review": null, "pending_cloth_drop": false})
}

fn command_arguments(actions: &[UiAction], expected: &str) -> Option<Value> {
    actions.iter().find_map(|action| match action {
        UiAction::CdmwCommand {
            command, arguments, ..
        } if *command == expected => Some(arguments.clone()),
        _ => None,
    })
}

#[test]
fn the_helper_announces_and_decodes_the_blender_bridge_event() {
    let root = tempfile::tempdir().expect("temporary directory");
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "bridge", 1, 0);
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
            .any(|value| value == cdmw_session::HOST_BLENDER_BRIDGE_CAPABILITY)
    );
    let event = bridge.decode_host_event_for_test(json!({
        "event": "blender_bridge", "protocol": cdmw_session::PROTOCOL, "session_id": "bridge",
        "process_generation": 1, "state": {"link": "connected", "sync": "in_sync"}}));
    let HostEvent::BlenderBridge(state) = event else {
        panic!("blender_bridge was not decoded: {event:?}");
    };
    assert_eq!(state["link"], "connected");
}

#[test]
fn the_blender_menu_shows_the_link_and_starts_edit_in_blender() -> TestResult {
    let mut ui = bridge_ui(connected())?;
    ui.reveal("Blender Bridge")?;
    ui.reveal("Experimental: test edited meshes in game.")?;
    ui.reveal("Connected · In sync")?;
    ui.reveal("Blender 5.1.1")?;
    let actions = ui.actions_from_click("Edit in Blender")?;
    assert!(
        has_host_command(&actions, "blender_bridge_edit"),
        "{actions:?}"
    );
    let actions = ui.actions_from_click("Install / Update Bridge in Blender")?;
    assert!(has_host_command(&actions, "blender_bridge_install"));
    let actions = ui.actions_from_click("Fast Apply (clean edits)")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_fast_apply"),
        Some(json!({"enabled": true}))
    );
    Ok(())
}

#[test]
fn edit_in_blender_is_disabled_during_an_archive_refit() -> TestResult {
    let mut ui = bridge_ui(connected())?;
    ui.application.cdmw_state["archive_refit_assets"] = json!([{"path": "body.pac"}]);
    ui.settle_layout();
    let actions = ui.actions_from_click("Edit in Blender")?;
    assert!(!has_host_command(&actions, "blender_bridge_edit"));
    Ok(())
}

#[test]
fn a_waiting_return_is_reviewed_and_applied_by_token() -> TestResult {
    let mut state = connected();
    state["return_waiting"] = json!({"seq": 3, "route": "edit"});
    let mut ui = bridge_ui(state.clone())?;
    let actions = ui.actions_from_click("Review Blender's return")?;
    assert!(has_host_command(&actions, "blender_bridge_review"));
    state["review"] = json!({"token": "abc123", "route": "edit", "pauses": [], "fit_baked": false,
        "parts": [{"index": 0, "name": "Body", "vertices": 4, "moved": 3, "largest_move": 0.1,
                   "normals": 1, "uv0": 0, "weights": 2, "cloth": true}],
        "warnings": [{"code": "CLOTH_DISPLACED", "text": "Cloth-bound Parts moved a long way: Body."}]});
    ui.application
        .handle_cdmw_host_event(HostEvent::BlenderBridge(state));
    ui.settle_layout();
    ui.reveal("Body: 3 moved, 1 normals, 0 UV0, 2 weights · cloth")?;
    ui.reveal("Cloth-bound Parts moved a long way: Body.")?;
    let actions = ui.actions_from_click("Apply")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_apply"),
        Some(json!({"token": "abc123"}))
    );
    let actions = ui.actions_from_click("Discard")?;
    assert!(has_host_command(&actions, "blender_bridge_discard"));
    Ok(())
}

#[test]
fn both_changed_offers_the_two_stated_choices() -> TestResult {
    let mut state = connected();
    state["return_waiting"] = json!({"seq": 4, "route": "edit"});
    state["review"] = json!({"token": "t", "route": "edit", "pauses": ["BOTH_CHANGED"], "parts": [],
                             "warnings": [], "fit_baked": false});
    let mut ui = bridge_ui(state)?;
    assert!(ui.label_rect("Apply").is_none());
    let actions = ui.actions_from_click("Apply Blender's version")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_apply"),
        Some(json!({"token": "t", "choice": "apply_blender"}))
    );
    let actions = ui.actions_from_click("Update Blender instead")?;
    assert!(has_host_command(&actions, "blender_bridge_update_blender"));
    Ok(())
}

#[test]
fn a_return_with_textures_can_be_applied_without_them() -> TestResult {
    let mut state = connected();
    state["return_waiting"] = json!({"seq": 4, "route": "edit"});
    state["review"] = json!({"token": "t", "route": "edit", "pauses": [], "parts": [],
                             "warnings": [], "textures": []});
    let mut ui = bridge_ui(state.clone())?;
    ui.reveal("Apply")?;
    assert!(ui.label_rect("Apply without Textures").is_none());

    state["review"]["textures"] = json!([{"part_index": 0, "role": "base_color"}]);
    let mut ui = bridge_ui(state.clone())?;
    let actions = ui.actions_from_click("Apply without Textures")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_apply"),
        Some(json!({"token": "t", "skip_textures": true}))
    );

    state["review"]["pauses"] = json!(["BOTH_CHANGED"]);
    let mut ui = bridge_ui(state)?;
    let actions = ui.actions_from_click("Apply without Textures")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_apply"),
        Some(json!({"token": "t", "skip_textures": true, "choice": "apply_blender"}))
    );
    Ok(())
}

#[test]
fn a_replacement_return_continues_in_import_replacement() -> TestResult {
    let mut state = connected();
    state["return_waiting"] = json!({"seq": 5, "route": "replacement"});
    state["review"] = json!({"token": "r", "route": "replacement", "pauses": ["TOPOLOGY"],
        "parts": [{"index": 0, "name": "Skirt", "vertices": 9}], "fit_baked": false,
        "warnings": [{"code": "CLOTH_TRANSFER", "text": "CDMW will transfer and verify cloth bindings for Skirt. If the transfer fails, Apply leaves the mesh unchanged."}]});
    let mut ui = bridge_ui(state.clone())?;
    ui.reveal("Skirt: 9 vertices")?;
    assert!(ui.label_rect("Apply").is_none());
    let actions = ui.actions_from_click("Continue in Import Replacement")?;
    assert_eq!(
        command_arguments(&actions, "replacement_choose"),
        Some(json!({"scope": "entire", "blender_bridge_token": "r"}))
    );
    state["review"] = Value::Null;
    state["return_waiting"] = Value::Null;
    state["pending_cloth_drop"] = json!(true);
    ui.application
        .handle_cdmw_host_event(HostEvent::BlenderBridge(state));
    ui.settle_layout();
    let actions = ui.actions_from_click("Drop old cloth binding")?;
    assert!(has_host_command(&actions, "blender_bridge_drop_cloth"));
    Ok(())
}

#[test]
fn mapped_topology_keeps_manual_import_and_requires_a_choice_on_conflict() -> TestResult {
    let mut state = connected();
    state["return_waiting"] = json!({"seq": 7, "route": "replacement"});
    state["review"] = json!({
        "token": "mapped", "route": "replacement", "direct_topology": true,
        "pauses": ["TOPOLOGY", "CLOTH_TRANSFER"],
        "parts": [{"index": 0, "name": "Skirt", "vertices": 9}],
        "warnings": [], "live_link": false,
    });
    let mut ui = bridge_ui(state.clone())?;
    let actions = ui.actions_from_click("Apply")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_apply"),
        Some(json!({"token": "mapped"}))
    );
    assert!(ui.label_rect("Drop old cloth binding").is_none());
    let actions = ui.actions_from_click("Continue in Import Replacement")?;
    assert_eq!(
        command_arguments(&actions, "replacement_choose"),
        Some(json!({"scope": "entire", "blender_bridge_token": "mapped"}))
    );

    state["review"]["pauses"] = json!(["TOPOLOGY", "BOTH_CHANGED"]);
    let mut ui = bridge_ui(state)?;
    assert!(ui.label_rect("Apply").is_none());
    let actions = ui.actions_from_click("Apply Blender's version")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_apply"),
        Some(json!({"token": "mapped", "choice": "apply_blender"}))
    );
    let actions = ui.actions_from_click("Update Blender instead")?;
    assert!(has_host_command(&actions, "blender_bridge_update_blender"));
    Ok(())
}

#[test]
fn fast_apply_reviews_each_waiting_return_once() {
    let mut application = LabApplication::new(None, None);
    let mut state = connected();
    state["fast_apply"] = json!(true);
    state["return_waiting"] = json!({"seq": 7, "route": "edit"});
    let first = application.apply_cdmw_blender_bridge_state(state.clone());
    assert!(matches!(
        first,
        Some(UiAction::CdmwCommand {
            command: "blender_bridge_review",
            ..
        })
    ));
    assert!(
        application
            .apply_cdmw_blender_bridge_state(state.clone())
            .is_none()
    );
    state["return_waiting"]["seq"] = json!(8);
    assert!(
        application
            .apply_cdmw_blender_bridge_state(state.clone())
            .is_some()
    );
    state["fast_apply"] = json!(false);
    state["return_waiting"]["seq"] = json!(9);
    assert!(application.apply_cdmw_blender_bridge_state(state).is_none());
}

#[test]
fn cdmw_may_send_the_bridge_commands_but_not_install() {
    let root = tempfile::tempdir().expect("temporary directory");
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "bridge", 1, 0);
    let message = |command: &str| {
        json!({"event": "cdmw_command", "protocol": cdmw_session::PROTOCOL, "session_id": "bridge",
               "request_id": 0, "base_revision": 0, "process_generation": 1, "command": command,
               "arguments": {"token": "t"}})
    };
    for (name, label) in [
        ("blender_bridge_edit", "Edit in Blender"),
        ("blender_bridge_review", "Review Blender return"),
        ("blender_bridge_apply", "Apply Blender Edit"),
        ("blender_bridge_discard", "Discard Blender return"),
        ("blender_bridge_update_blender", "Update Blender"),
        ("blender_bridge_fast_apply", "Fast Apply"),
    ] {
        assert!(matches!(
            bridge.decode_host_event_for_test(message(name)),
            HostEvent::CdmwCommand { command, label: l, .. } if command == name && l == label
        ));
    }
    assert!(matches!(
        bridge.decode_host_event_for_test(message("blender_bridge_install")),
        HostEvent::Fatal(_)
    ));
}

#[test]
fn also_preview_in_live_edit_appears_only_with_live_link() -> TestResult {
    let mut state = connected();
    state["return_waiting"] = json!({"seq": 6, "route": "edit"});
    state["review"] = json!({"token": "lv", "route": "edit", "pauses": [], "parts": [], "warnings": [],
                             "fit_active": false, "live_link": false});
    let mut ui = bridge_ui(state.clone())?;
    assert!(ui.label_rect("Apply + Also Preview in Live Edit").is_none());
    state["review"]["live_link"] = json!(true);
    ui.application
        .handle_cdmw_host_event(HostEvent::BlenderBridge(state));
    ui.settle_layout();
    let actions = ui.actions_from_click("Apply + Also Preview in Live Edit")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_apply"),
        Some(json!({"token": "lv", "live_edit": true}))
    );
    Ok(())
}

#[test]
fn send_options_presets_and_rig_display_shape_edit_in_blender_arguments() -> TestResult {
    let mut ui = bridge_ui(connected())?;
    ui.reveal("Send options")?;
    ui.actions_from_click("Mesh only")?;
    ui.settle_layout();
    let actions = ui.actions_from_click("Edit in Blender")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_edit"),
        Some(json!({
            "include_textures": false,
            "include_rig": false,
            "include_poses": false,
            "rig_display": "connected",
            "material_preview": false,
        }))
    );

    ui.actions_from_click("Full")?;
    ui.settle_layout();
    ui.actions_from_click("Hidden")?;
    ui.settle_layout();
    let actions = ui.actions_from_click("Edit in Blender")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_edit"),
        Some(json!({
            "include_textures": true,
            "include_rig": true,
            "include_poses": true,
            "rig_display": "hidden",
            "material_preview": true,
        }))
    );
    Ok(())
}

#[test]
fn item_set_piece_checkboxes_filter_or_disable_edit_in_blender() -> TestResult {
    let mut ui = bridge_ui(connected())?;
    ui.application.cdmw_state["replacement"] = json!({"item_set": true, "available": false});
    ui.application.cdmw_state["archive_refit_assets"] = json!([
        {"path": "character/model/upper_armor.pac", "role": "primary", "part_indices": [0]},
        {"path": "character/model/lower_armor.pac", "role": "piece", "part_indices": [1]},
    ]);
    ui.settle_layout();
    ui.reveal("lower_armor")?;
    ui.actions_from_click("First only")?;
    ui.settle_layout();
    let actions = ui.actions_from_click("Edit in Blender")?;
    let args = command_arguments(&actions, "blender_bridge_edit").expect("edit args");
    assert_eq!(args["pieces"], json!(["piece0"]));

    ui.actions_from_click("upper_armor")?;
    ui.settle_layout();
    let actions = ui.actions_from_click("Edit in Blender")?;
    assert!(!has_host_command(&actions, "blender_bridge_edit"));
    Ok(())
}

#[test]
fn item_set_piece_checkboxes_use_and_disambiguate_display_names() -> TestResult {
    let mut ui = bridge_ui(connected())?;
    ui.application.cdmw_state["replacement"] = json!({"item_set": true, "available": false});
    ui.application.cdmw_state["archive_refit_assets"] = json!([
        {"path": "character/model/ub_32013.pac", "display_name": "Amanas Chain Mail (+2)", "role": "primary", "part_indices": [0]},
        {"path": "character/model/lb_32013.pac", "display_name": "Amanas Chain Mail (+2)", "role": "piece", "part_indices": [1]},
        {"path": "character/model/cloak_0001.pac", "display_name": "Crimson Cloak", "role": "piece", "part_indices": [2]},
    ]);
    ui.settle_layout();
    ui.reveal("Amanas Chain Mail (+2) (ub_32013)")?;
    ui.reveal("Amanas Chain Mail (+2) (lb_32013)")?;
    ui.reveal("Crimson Cloak")?;
    ui.actions_from_click("Crimson Cloak")?;
    ui.settle_layout();
    let actions = ui.actions_from_click("Edit in Blender")?;
    let args = command_arguments(&actions, "blender_bridge_edit").expect("edit args");
    assert_eq!(args["pieces"], json!(["piece0", "piece1"]));
    Ok(())
}

#[test]
fn textures_default_to_off_and_can_be_opted_in() -> TestResult {
    let mut ui = bridge_ui(connected())?;
    let actions = ui.actions_from_click("Edit in Blender")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_edit"),
        Some(json!({
            "include_textures": false,
            "include_rig": true,
            "include_poses": true,
            "rig_display": "connected",
            "material_preview": false,
        }))
    );

    ui.reveal("Send options")?;
    ui.actions_from_click("Include textures")?;
    ui.settle_layout();
    let actions = ui.actions_from_click("Edit in Blender")?;
    assert_eq!(
        command_arguments(&actions, "blender_bridge_edit"),
        Some(json!({
            "include_textures": true,
            "include_rig": true,
            "include_poses": true,
            "rig_display": "connected",
            "material_preview": true,
        }))
    );
    Ok(())
}

#[test]
fn pending_return_opens_the_blender_menu_and_shows_top_banner() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 1_100.0),
    );
    ui.application.cdmw_state["authoring_enabled"] = json!(true);
    let mut state = connected();
    state["return_waiting"] = json!({"seq": 10, "route": "replacement"});
    state["review"] = json!({
        "token": "rep10",
        "route": "replacement",
        "pauses": ["TOPOLOGY"],
        "parts": [{"index": 0, "name": "Blade", "vertices": 545}],
        "warnings": [],
        "fit_active": false,
    });
    ui.application
        .handle_cdmw_host_event(HostEvent::BlenderBridge(state));
    ui.settle_layout();

    // Nothing was clicked: the banner, the menu's button and the menu itself all show the return.
    assert!(ui.label_rect("Blender Bridge · Return waiting").is_some());
    assert!(ui.label_rect("Blender · Return waiting").is_some());
    assert!(ui.menu_rect(CdmwTopMenu::Blender).is_some());
    let actions = ui.actions_from_click("Continue in Import Replacement")?;
    assert_eq!(
        command_arguments(&actions, "replacement_choose"),
        Some(json!({"scope": "entire", "blender_bridge_token": "rep10"}))
    );
    Ok(())
}

#[test]
fn pending_replacement_opens_the_import_tab_under_the_parts_list() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 1_100.0),
    );
    let mut state = ui.application.cdmw_state.clone();
    state["authoring_enabled"] = json!(true);
    state["replacement"]["pending"] = json!({
        "token": "pending_tok_1",
        "source": "edited_sword.glb",
        "targets": [{"id": "part_0", "name": "Blade"}],
        "sources": [{"index": 0, "name": "Blade", "vertices": 545}],
        "mapping": [0],
    });
    ui.application.install_validated_cdmw_state(state, None)?;
    ui.settle_layout();

    assert!(cdmw_ui::cdmw_sidebar_visible(
        &ui.application.egui_context,
        cdmw_ui::CDMW_INSPECTOR_SIDEBAR
    ));
    assert!(ui.label_rect("Apply Replacement").is_some());
    assert!(ui.label_rect("Include").is_some());
    Ok(())
}
