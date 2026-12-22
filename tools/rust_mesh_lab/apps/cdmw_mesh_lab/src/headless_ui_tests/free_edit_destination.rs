use super::*;

#[test]
fn integrated_mesh_export_offers_glb_fbx_obj_and_routes_the_selected_format() -> TestResult {
    for (label, format) in [
        ("GLB (.glb)", "glb"),
        ("FBX (.fbx)", "fbx"),
        ("OBJ (.obj)", "obj"),
    ] {
        let mut ui =
            HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 980.0));
        ui.click("Output: Exact")?;
        ui.click("Export…")?;
        for available in ["GLB (.glb)", "FBX (.fbx)", "OBJ (.obj)"] {
            ui.reveal(available)?;
        }
        assert!(ui.label_rect("glTF (.gltf)").is_none());
        let actions = ui.actions_from_click(label)?;
        assert!(actions.iter().any(|action| matches!(action,
            UiAction::ChooseCdmwExport(selected) if *selected == format)));
        assert!(!has_host_command(&actions, "export_free_edit"));
    }
    Ok(())
}

#[test]
fn integrated_free_edit_destination_can_be_chosen_for_an_imported_mesh() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.application.cdmw_state["output_destination"] = json!("");
    ui.application.cdmw_state["output_destination_ready"] = json!(false);
    ui.application.cdmw_state["output_policy_reason"] =
        json!("Choose a writable output folder before editing this imported mesh.");
    ui.open_menu(CdmwTopMenu::Output);
    ui.reveal("Choose a writable output folder before editing this imported mesh.")?;

    let actions = ui.actions_from_click("Choose output folder...")?;
    assert!(
        actions
            .iter()
            .any(|action| matches!(action, UiAction::ChooseCdmwFreeEdit))
    );
    assert!(!has_host_command(&actions, "export_free_edit"));
    assert_eq!(ui.application.cdmw_state["output_destination"], json!(""));
    assert!(!has_host_command(
        &ui.actions_from_click("Export Free Edit Package")?,
        "export_free_edit"
    ));
    Ok(())
}

#[test]
fn integrated_free_edit_destination_can_be_changed_without_switching_output_mode() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    let destination = "C:/mods/helmet-package";
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.application.cdmw_state["output_destination"] = json!(destination);
    ui.application.cdmw_state["output_destination_ready"] = json!(true);
    ui.open_menu(CdmwTopMenu::Output);
    ui.reveal(destination)?;

    let actions = ui.actions_from_click("Change output folder...")?;
    assert!(
        actions
            .iter()
            .any(|action| matches!(action, UiAction::ChooseCdmwFreeEdit))
    );
    assert!(!has_host_command(&actions, "configure_output_policy"));
    assert!(!has_host_command(&actions, "export_free_edit"));
    assert_eq!(
        ui.application.cdmw_state["output_policy"],
        json!("free_edit_rebuild")
    );
    assert_eq!(
        ui.application.cdmw_state["output_destination"],
        json!(destination)
    );
    assert!(has_host_command(
        &ui.actions_from_click("Export Free Edit Package")?,
        "export_free_edit"
    ));
    Ok(())
}

#[test]
fn output_omits_inapplicable_obj_export_and_replacement_has_its_own_reason() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 980.0));
    ui.click("Output: Exact")?;
    ui.reveal("Free Edit")?;
    assert!(ui.label_rect("Export Free Edit Package").is_none());
    ui.application.cdmw_state["output_policy"] = json!("replacement_game_asset");
    ui.settle_layout();
    assert!(ui.actions_from_click("Free Edit")?.is_empty());
    assert!(!ui.application.free_edit_refusal().unwrap().contains("Archive Refit"));
    Ok(())
}

#[test]
fn output_button_names_the_route_and_opens_its_own_menu() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 980.0));
    // View keeps display settings only.
    ui.open_menu(CdmwTopMenu::View);
    ui.reveal("Display")?;
    assert!(ui.label_rect("Free Edit").is_none());
    assert!(ui.label_rect("Open Package in CDMW...").is_none());
    ui.click("Output: Exact")?;
    let menu = ui
        .menu_rect(CdmwTopMenu::Output)
        .ok_or("the button opens the Output menu")?;
    assert!(ui.menu_rect(CdmwTopMenu::View).is_none());
    for label in [
        "Protected game-asset output",
        "Free Edit",
        "Open Package in CDMW...",
    ] {
        assert!(menu.contains_rect(ui.label_rect(label).ok_or(label)?));
    }

    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.frame(Vec::new());
    ui.click("Output: Free Edit")?;
    assert!(ui.menu_rect(CdmwTopMenu::Output).is_none());
    // It is in the same place while both side panels are collapsed.
    ui.click_sidebar("Collapse Tools")?;
    ui.click_sidebar("Collapse Inspector")?;
    ui.click("Output: Free Edit")?;
    let menu = ui.menu_rect(CdmwTopMenu::Output).ok_or("Output menu")?;
    let status = ui.reveal("Choose a writable package folder")?;
    assert!(menu.contains_rect(status));
    assert!(
        ui.last_actions
            .iter()
            .all(|action| !matches!(action, UiAction::CdmwCommand { .. })),
        "opening Output must not change the route: {:?}",
        ui.last_actions
    );
    Ok(())
}

#[test]
fn output_stays_reachable_in_a_read_only_session() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 980.0));
    ui.application.cdmw_state["authoring_enabled"] = json!(false);
    ui.application.cdmw_state["output_policy"] = json!("unavailable");
    ui.frame(Vec::new());
    ui.click_sidebar("Collapse Tools")?;
    ui.open_menu(CdmwTopMenu::Output);
    ui.reveal("Read-only until an authoring output is selected")?;
    let actions = ui.actions_from_click("Exact")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "configure_output_policy", arguments, .. }
            if arguments["policy"] == "exact_game_asset")));
    // Importing a package still waits for an authoring route.
    assert!(ui.actions_from_click("Open Package in CDMW...")?.is_empty());
    Ok(())
}
