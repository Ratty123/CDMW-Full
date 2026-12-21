//! The top bar's menus and the divider between the Parts list and its tabs.

use super::*;
use crate::cdmw_layout;
use crate::cdmw_ui::inspector::CDMW_PARTS_SPLIT;

type Error = Box<dyn std::error::Error>;

fn menu_ui() -> Result<HeadlessUi, Error> {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(two_part_application()?, egui::vec2(1440.0, 980.0));
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.application
        .handle_actions(vec![UiAction::SetPartSelection(vec![0])]);
    ui.settle_layout();
    Ok(ui)
}

fn button(ui: &HeadlessUi, menu: CdmwTopMenu) -> Result<Rect, Error> {
    ui.application
        .egui_context
        .data(|data| data.get_temp::<Rect>(menu.button_id()))
        .ok_or_else(|| format!("missing the {} button", menu.label()).into())
}

fn press_button(ui: &mut HeadlessUi, menu: CdmwTopMenu) -> TestResult {
    let button = button(ui, menu)?;
    ui.click_at(button.center());
    ui.settle_layout();
    Ok(())
}

fn empty_view_point(ui: &HeadlessUi) -> Result<Pos2, Error> {
    let view = ui.application.viewport_rect.ok_or("viewport")?;
    Ok(view.left_bottom() + egui::vec2(24.0, -24.0))
}

#[test]
fn a_menu_hangs_from_its_button_and_an_outside_click_only_closes_it() -> TestResult {
    let mut ui = menu_ui()?;
    let empty = empty_view_point(&ui)?;
    for menu in CdmwTopMenu::ALL {
        press_button(&mut ui, menu)?;
        let area = ui.menu_rect(menu).ok_or_else(|| menu.label().to_owned())?;
        let button = button(&ui, menu)?;
        assert!(
            area.top() >= button.bottom() && area.top() < button.bottom() + 12.0,
            "{menu:?} does not hang from its button: {area:?}, {button:?}"
        );
        assert!(
            (area.left() - button.left()).abs() < 2.0
                || (area.right() - button.right()).abs() < 2.0,
            "{menu:?} is not lined up with its button: {area:?}, {button:?}"
        );
        assert!(!area.contains(empty));
        // A click on empty space clears the selection, but not this one.
        ui.click_at(empty);
        ui.settle_layout();
        assert!(ui.menu_rect(menu).is_none(), "{menu:?} stayed open");
        assert_eq!(
            ui.application.selected_part_indices(),
            vec![0],
            "the click that closed {menu:?} reached the mesh"
        );
    }
    ui.click_at(empty);
    ui.settle_layout();
    assert!(ui.application.selected_part_indices().is_empty());
    Ok(())
}

#[test]
fn a_menu_button_switches_menus_and_closes_its_own() -> TestResult {
    let mut ui = menu_ui()?;
    press_button(&mut ui, CdmwTopMenu::Mesh)?;
    press_button(&mut ui, CdmwTopMenu::View)?;
    assert!(ui.menu_rect(CdmwTopMenu::Mesh).is_none());
    assert!(ui.menu_rect(CdmwTopMenu::View).is_some());
    press_button(&mut ui, CdmwTopMenu::View)?;
    assert!(ui.menu_rect(CdmwTopMenu::View).is_none());
    Ok(())
}

#[test]
fn escape_closes_a_list_then_its_menu_and_then_clears_the_selection() -> TestResult {
    let mut ui = menu_ui()?;
    press_button(&mut ui, CdmwTopMenu::Mesh)?;
    let menu = ui.menu_rect(CdmwTopMenu::Mesh).ok_or("Mesh")?;
    let row = ui.label_rect("Extrude Faces").ok_or("Extrude Faces")?;
    let axis = ui
        .label_rect_where("Z", |rect| {
            menu.contains(rect.center()) && (rect.center().y - row.center().y).abs() < 8.0
        })
        .ok_or("the extrude axis")?;
    ui.click_at(axis.center());
    assert!(egui::Popup::is_any_open(&ui.application.egui_context));
    ui.press_escape();
    assert!(!egui::Popup::is_any_open(&ui.application.egui_context));
    assert!(ui.menu_rect(CdmwTopMenu::Mesh).is_some());
    ui.press_escape();
    assert!(ui.menu_rect(CdmwTopMenu::Mesh).is_none());
    assert_eq!(ui.application.selected_part_indices(), vec![0]);
    ui.press_escape();
    assert!(ui.application.selected_part_indices().is_empty());
    Ok(())
}

#[test]
fn a_pinned_menu_stays_open_beside_the_others_until_it_is_closed() -> TestResult {
    let mut ui = menu_ui()?;
    press_button(&mut ui, CdmwTopMenu::View)?;
    ui.click_sidebar("Pin View menu")?;
    let empty = empty_view_point(&ui)?;
    ui.click_at(empty);
    ui.settle_layout();
    assert!(ui.menu_rect(CdmwTopMenu::View).is_some());
    assert!(
        ui.application.selected_part_indices().is_empty(),
        "a pinned menu must not take the next click in the viewport"
    );
    ui.press_escape();
    ui.click("Front")?;
    assert!(
        ui.menu_rect(CdmwTopMenu::View).is_some(),
        "a command must leave a pinned menu open"
    );
    press_button(&mut ui, CdmwTopMenu::Output)?;
    assert!(ui.menu_rect(CdmwTopMenu::View).is_some());
    assert!(ui.menu_rect(CdmwTopMenu::Output).is_some());
    ui.press_escape();
    assert!(ui.menu_rect(CdmwTopMenu::Output).is_none());
    ui.click_sidebar("Close View menu")?;
    assert!(ui.menu_rect(CdmwTopMenu::View).is_none());
    Ok(())
}

#[test]
fn a_command_closes_its_menu_and_a_repeated_step_keeps_it() -> TestResult {
    let mut ui = menu_ui()?;
    press_button(&mut ui, CdmwTopMenu::Select)?;
    ui.click("Select All")?;
    assert!(ui.menu_rect(CdmwTopMenu::Select).is_none());
    press_button(&mut ui, CdmwTopMenu::View)?;
    for label in ["Yaw +15°", "Bounds", "Wire + Vertices"] {
        ui.click(label)?;
        assert!(
            ui.menu_rect(CdmwTopMenu::View).is_some(),
            "{label} closed the menu"
        );
    }
    assert_eq!(ui.application.view_mode, ViewMode::WireVertices);
    ui.click("Fit")?;
    assert!(ui.menu_rect(CdmwTopMenu::View).is_none());
    Ok(())
}

#[test]
fn every_menu_stays_inside_a_small_window_and_scrolls_to_its_last_control() -> TestResult {
    for (size, font) in [
        (egui::vec2(900.0, 560.0), 10.0),
        (egui::vec2(800.0, 600.0), 16.0),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw(two_part_application()?, size);
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size": font, "density": "comfortable"}));
        ui.settle_layout();
        for (menu, last) in [
            (CdmwTopMenu::Select, "Create Part"),
            (CdmwTopMenu::Mesh, "Switch to Free Edit"),
            (CdmwTopMenu::Uv, "Show UV Checker"),
            (CdmwTopMenu::View, "Viewport Shading"),
            (CdmwTopMenu::Blender, "Edit in Blender"),
            (CdmwTopMenu::Output, "Open Package in CDMW..."),
        ] {
            press_button(&mut ui, menu)?;
            let area = ui.menu_rect(menu).ok_or_else(|| menu.label().to_owned())?;
            assert!(
                Rect::from_min_size(Pos2::ZERO, size).contains_rect(area),
                "{menu:?} leaves the window at {size:?}: {area:?}"
            );
            let last = ui.reveal(last)?;
            assert!(area.contains_rect(last), "{menu:?}: {last:?} in {area:?}");
            ui.close_menu();
        }
    }
    Ok(())
}

#[test]
fn the_parts_list_is_above_every_tab() -> TestResult {
    let mut ui = menu_ui()?;
    for tab in [
        CdmwInspectorTab::Material,
        CdmwInspectorTab::Vertex,
        CdmwInspectorTab::Layers,
        CdmwInspectorTab::History,
        CdmwInspectorTab::Paint,
    ] {
        let place = ui
            .application
            .egui_context
            .data(|data| data.get_temp::<Rect>(tab.button_id()))
            .ok_or("tab button")?;
        ui.click_at(place.center());
        ui.settle_layout();
        let part = ui.label_rect("1: Part B").ok_or("the Parts list")?;
        assert!(part.bottom() < place.top(), "{tab:?}: {part:?}, {place:?}");
    }
    Ok(())
}

#[test]
fn the_parts_divider_is_dragged_saved_and_keeps_its_share_in_another_window() -> TestResult {
    let mut ui = menu_ui()?;
    let divider = |ui: &HeadlessUi| -> Result<Rect, Error> {
        Ok(ui
            .application
            .egui_context
            .read_response(egui::Id::new(CDMW_PARTS_SPLIT))
            .ok_or("divider")?
            .rect)
    };
    let drag = |ui: &mut HeadlessUi, to: f32| -> TestResult {
        let start = divider(ui)?.center();
        let end = egui::pos2(start.x, to);
        ui.frame(vec![Event::PointerMoved(start)]);
        ui.frame(vec![pointer_button(start, PointerButton::Primary, true)]);
        ui.frame(vec![Event::PointerMoved(start.lerp(end, 0.5))]);
        ui.frame(vec![Event::PointerMoved(end)]);
        ui.frame(vec![pointer_button(end, PointerButton::Primary, false)]);
        ui.settle_layout();
        Ok(())
    };
    let before = divider(&ui)?.center().y;
    cdmw_layout::changed(&ui.application.egui_context);
    drag(&mut ui, before + 180.0)?;
    let after = divider(&ui)?.center().y;
    assert!((after - before - 180.0).abs() < 3.0, "{before} to {after}");
    let share = cdmw_layout::parts_share(&ui.application.egui_context);

    // Both halves keep some rows, however far the divider is dragged.
    drag(&mut ui, 0.0)?;
    let top = divider(&ui)?.center().y;
    assert!(ui.label_rect("0: Part A").is_some(), "no rows left: {top}");
    let floor = ui.size.y;
    drag(&mut ui, floor)?;
    assert!(divider(&ui)?.center().y < floor - 80.0);

    let mut other =
        HeadlessUi::new_integrated_cdmw(two_part_application()?, egui::vec2(1200.0, 700.0));
    cdmw_layout::restore(
        &other.application.egui_context,
        &json!({"parts_share": share}),
    );
    other.settle_layout();
    let view = other.application.viewport_rect.ok_or("viewport")?;
    let place = (divider(&other)?.center().y - view.top()) / view.height();
    assert!(
        (place - share).abs() < 0.05,
        "{place} for a share of {share}"
    );
    Ok(())
}
