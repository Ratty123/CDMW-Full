//! The Tattoos tab: when it is there, what it looks like, and Undo while it is used.

use super::keyboard_shortcuts::{CTRL, press};
use super::tool_strip_tests::strip_says;
use super::top_menus_tests::{assert_theme_colours, grey_theme};
use super::*;
use crate::cdmw_tattoo::tests::{application_with_arms, solid_png, tattoo_application};

fn control(ui: &mut HeadlessUi, arguments: Value) -> Result<Value, Box<dyn std::error::Error>> {
    let outcome = ui.application.apply_editor_control("tattoo", &arguments);
    if !outcome.ok {
        return Err(outcome.message.into());
    }
    ui.settle_layout();
    Ok(outcome.state)
}

/// The editor on two arms with one tattoo placed.
fn tattoo_ui(root: &std::path::Path) -> Result<HeadlessUi, Box<dyn std::error::Error>> {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(tattoo_application(root), egui::vec2(1440.0, 1400.0));
    control(&mut ui, json!({"action": "start"}))?;
    let picture = root.join("design.png");
    fs::write(&picture, solid_png(20, 20))?;
    let added = control(
        &mut ui,
        json!({"action": "add_design", "path": picture.to_string_lossy()}),
    )?;
    let design = added["designs"][0]["design_id"].clone();
    control(
        &mut ui,
        json!({"action": "place", "design_id": design, "point": [0.3, 0.2, 0.05], "width_cm": 5}),
    )?;
    Ok(ui)
}

fn tattoos(ui: &HeadlessUi) -> usize {
    ui.application.cdmw_tattoo.tattoos.len()
}

#[test]
fn only_a_body_has_the_tab_and_starting_the_tool_shows_it() -> TestResult {
    let tab = |ui: &HeadlessUi| {
        ui.application
            .egui_context
            .data(|data| data.get_temp::<Rect>(CdmwInspectorTab::Tattoos.button_id()))
    };
    let mut plain =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 980.0));
    plain.settle_layout();
    assert!(tab(&plain).is_none());

    let folder = tempfile::tempdir()?;
    let mut ui = HeadlessUi::new_integrated_cdmw(
        tattoo_application(folder.path()),
        egui::vec2(1440.0, 980.0),
    );
    ui.settle_layout();
    let place = tab(&ui).ok_or("the Tattoos tab")?;
    assert!(ui.label_rect("Start Tattoos").is_none());
    ui.click_at(place.center());
    ui.settle_layout();
    assert!(ui.label_rect("Start Tattoos").is_some());

    ui.open_tab(CdmwInspectorTab::Material);
    control(&mut ui, json!({"action": "start"}))?;
    assert!(ui.label_rect("Edit Tattoos").is_some());
    Ok(())
}

#[test]
fn one_button_takes_the_arms_out_of_the_view_and_brings_them_back() -> TestResult {
    let hidden = |ui: &HeadlessUi| {
        let mesh = ui.application.mesh.as_ref().expect("a body");
        mesh.viewport_hidden_faces().len()
    };
    let folder = tempfile::tempdir()?;
    let mut ui = HeadlessUi::new_integrated_cdmw(
        application_with_arms(folder.path()),
        egui::vec2(1440.0, 980.0),
    );
    control(&mut ui, json!({"action": "start"}))?;
    assert_eq!(hidden(&ui), 0);
    for taken_out in [true, false] {
        let button = ui.label_rect("Hide Arms").ok_or("the Hide Arms button")?;
        ui.click_at(button.center());
        ui.settle_layout();
        assert_eq!(hidden(&ui) > 0, taken_out);
    }

    // A body whose arms are not found says so, and stays as it is.
    let folder = tempfile::tempdir()?;
    let mut ui = tattoo_ui(folder.path())?;
    let button = ui.label_rect("Hide Arms").ok_or("the Hide Arms button")?;
    ui.click_at(button.center());
    ui.settle_layout();
    assert_eq!(hidden(&ui), 0);
    let message = "The arms of this body could not be found.";
    assert_eq!(ui.application.status, message);
    Ok(())
}

#[test]
fn the_strip_names_the_tattoos_until_a_tool_is_picked() -> TestResult {
    let settings = "Its settings are in the Tattoos tab on the right.";
    let folder = tempfile::tempdir()?;
    let mut ui = tattoo_ui(folder.path())?;
    assert!(strip_says(&ui, "Tattoos") && strip_says(&ui, settings));
    ui.click_sidebar("Select")?;
    assert!(!ui.application.cdmw_tattoo.is_active());
    assert!(strip_says(&ui, "Select") && !strip_says(&ui, settings));
    // The tool waits in the rail while the tattoos have the mouse, and one click takes
    // it back.
    ui.application.start_cdmw_tattoos()?;
    ui.settle_layout();
    assert!(strip_says(&ui, "Tattoos"));
    ui.click_sidebar("Select")?;
    assert!(!ui.application.cdmw_tattoo.is_active());
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Select));
    assert!(strip_says(&ui, "Select"));
    assert_eq!(tattoos(&ui), 1);
    Ok(())
}

#[test]
fn undo_and_redo_step_the_tattoos_from_the_keyboard_and_the_top_bar() -> TestResult {
    let folder = tempfile::tempdir()?;
    let mut ui = tattoo_ui(folder.path())?;
    assert_eq!(tattoos(&ui), 1);
    assert!(!ui.hover_text("Undo")?.contains("Paint"));
    press(&mut ui, egui::Key::Z, CTRL);
    assert_eq!(tattoos(&ui), 0, "{}", ui.application.status);
    press(&mut ui, egui::Key::Z, CTRL);
    assert_eq!(ui.application.status, "No tattoo step to undo");
    press(&mut ui, egui::Key::Y, CTRL);
    assert_eq!(tattoos(&ui), 1, "{}", ui.application.status);
    ui.settle_layout();
    ui.actions_from_click("Undo")?;
    assert_eq!(tattoos(&ui), 0);
    Ok(())
}

/// Where the layers of the sheet's picture are painted, and the page's clip there.
fn sheet_layers(ui: &HeadlessUi) -> Vec<(Rect, Rect)> {
    let textures = ui.application.egui_context.tex_manager();
    let textures = textures.read();
    let is_layer = |id| {
        textures
            .meta(id)
            .is_some_and(|texture| texture.name.starts_with("cdmw-tattoo-sheet"))
    };
    ui.output
        .shapes
        .iter()
        .filter(|clipped| is_layer(clipped.shape.texture_id()))
        .map(|clipped| (clipped.shape.visual_bounding_rect(), clipped.clip_rect))
        .collect()
}

#[test]
fn the_sheet_is_shown_in_the_room_under_its_commands() -> TestResult {
    let folder = tempfile::tempdir()?;
    let mut ui = HeadlessUi::new_integrated_cdmw(
        tattoo_application(folder.path()),
        egui::vec2(1440.0, 900.0),
    );
    control(&mut ui, json!({"action": "start"}))?;
    assert!(sheet_layers(&ui).is_empty());
    ui.application.poll_cdmw_tattoos();
    ui.settle_layout();
    let [(picture, page), _] = sheet_layers(&ui)[..] else {
        return Err("the skin and the ink".into());
    };
    let commands = ui.label_rect("Open Tattoo Project…").ok_or("commands")?;
    assert!(picture.top() > commands.bottom() && page.contains_rect(picture));
    let filled = picture
        .width()
        .max(picture.height() + commands.bottom() - page.top());
    assert!(
        picture.width() > 200.0 && filled > page.width() * 0.85,
        "{picture:?} in {page:?}"
    );
    // In a low window it gets smaller, but never too small to read.
    ui.size.y = 640.0;
    ui.settle_layout();
    let [(low, _), _] = sheet_layers(&ui)[..] else {
        return Err("the skin and the ink".into());
    };
    assert!(
        low.width() < picture.width() && low.width() >= 119.0,
        "{low:?}"
    );
    ui.application.end_cdmw_tattoos();
    ui.settle_layout();
    assert!(sheet_layers(&ui).is_empty());
    Ok(())
}

#[test]
fn the_tab_has_only_the_colours_of_the_theme() -> TestResult {
    let folder = tempfile::tempdir()?;
    let mut ui = tattoo_ui(folder.path())?;
    ui.application.apply_cdmw_theme_payload(&grey_theme()?);
    ui.application.poll_cdmw_tattoos();
    ui.settle_layout();
    assert_eq!(sheet_layers(&ui).len(), 2);
    let view = ui.application.viewport_rect.ok_or("viewport")?;
    for control in ["Edit Tattoos", "Duplicate", "Open Tattoo Project…"] {
        ui.reveal(control)?;
        for clipped in &ui.output.shapes {
            if clipped.clip_rect.left() >= view.right() - 1.0 {
                assert_theme_colours(&clipped.shape, control);
            }
        }
    }
    Ok(())
}
