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
            for shape in &ui.output.shapes {
                let drawn = shape.shape.visual_bounding_rect();
                let own = area.expand(1.0).contains_rect(shape.clip_rect);
                assert!(
                    !own || !drawn.is_finite() || drawn.right() <= area.right() + 1.0,
                    "{menu:?} is cut off at {size:?}: {drawn:?} in {area:?}"
                );
            }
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
        // 3D PBR Paint names its part the same way, below the tabs.
        ui.label_rect_where("1: Part B", |part| part.bottom() < place.top())
            .ok_or_else(|| format!("the Parts list above {tab:?} at {place:?}"))?;
    }
    Ok(())
}

#[test]
fn the_parts_divider_is_dragged_saved_and_keeps_its_share_in_another_window() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(many_part_application()?, egui::vec2(1440.0, 980.0));
    ui.settle_layout();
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
        HeadlessUi::new_integrated_cdmw(many_part_application()?, egui::vec2(1200.0, 700.0));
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

#[test]
fn a_few_parts_take_no_more_room_than_they_fill() -> TestResult {
    let mut ui = menu_ui()?;
    let row = ui
        .application
        .egui_context
        .global_style()
        .spacing
        .interact_size
        .y;
    let last = |ui: &HeadlessUi| ui.label_rect("1: Part B").map(|label| label.bottom());
    let commands = ui.label_rect("Duplicate").ok_or("the commands")?;
    let list = last(&ui).ok_or("the last part")?;
    // The commands follow the last part, and the tabs follow the commands.
    assert!(commands.top() - list < row, "{list} and {commands:?}");
    assert!(ui.parts_bottom() - commands.bottom() < row * 1.5);
    ui.actions_from_click("Mesh islands")?;
    ui.settle_layout();
    assert!(ui.parts_bottom() < ui.size.y * 0.25);

    // More parts get their share of the panel, and scroll in it.
    let mut many =
        HeadlessUi::new_integrated_cdmw(many_part_application()?, egui::vec2(1440.0, 980.0));
    many.settle_layout();
    assert!(many.parts_bottom() > many.size.y * 0.4);
    Ok(())
}

/// Every colour `shape` is painted with.
fn painted_colours(shape: &egui::Shape, colours: &mut Vec<Color32>) {
    use egui::Shape;
    use egui::epaint::ColorMode;
    let path = |mode: &ColorMode, colours: &mut Vec<Color32>| {
        if let ColorMode::Solid(colour) = mode {
            colours.push(*colour);
        }
    };
    match shape {
        Shape::Vec(shapes) => shapes
            .iter()
            .for_each(|shape| painted_colours(shape, colours)),
        Shape::Rect(rect) => colours.extend([rect.fill, rect.stroke.color]),
        Shape::Circle(circle) => colours.extend([circle.fill, circle.stroke.color]),
        Shape::Ellipse(ellipse) => colours.extend([ellipse.fill, ellipse.stroke.color]),
        Shape::LineSegment { stroke, .. } => colours.push(stroke.color),
        Shape::Path(line) => {
            colours.push(line.fill);
            path(&line.stroke.color, colours);
        }
        Shape::Text(text) => colours.extend(
            text.galley
                .rows
                .iter()
                .flat_map(|row| &row.visuals.mesh.vertices)
                .map(|vertex| match text.override_text_color {
                    Some(colour) => colour,
                    None if vertex.color == Color32::PLACEHOLDER => text.fallback_color,
                    None => vertex.color,
                }),
        ),
        Shape::Mesh(mesh) => colours.extend(mesh.vertices.iter().map(|vertex| vertex.color)),
        _ => {}
    }
}

/// A theme of greys, so anything that is not grey did not come from the theme.
pub(super) fn grey_theme() -> Result<Value, Error> {
    let palettes: serde_json::Map<String, Value> = serde_json::from_str(include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/ui-theme-palettes.json"
    )))?;
    let mut palette = palettes["graphite"].clone();
    for colour in palette.as_object_mut().ok_or("palette")?.values_mut() {
        let rgb =
            u32::from_str_radix(colour.as_str().ok_or("colour")?.trim_start_matches('#'), 16)?;
        let [_, r, g, b] = rgb.to_be_bytes().map(u32::from);
        let grey = (r + g + b) / 3;
        *colour = json!(format!("#{grey:02x}{grey:02x}{grey:02x}"));
    }
    Ok(json!({"theme": "graphite", "palette": palette}))
}

/// Fails on a colour in `shape` that `grey_theme` does not have.
pub(super) fn assert_theme_colours(shape: &egui::Shape, place: &str) {
    let mut colours = Vec::new();
    painted_colours(shape, &mut colours);
    for colour in colours {
        let [r, g, b, _] = colour.to_array();
        assert!(
            r.abs_diff(g) <= 1 && g.abs_diff(b) <= 1,
            "{place}: {colour:?} at {:?} is not a colour of the theme",
            shape.visual_bounding_rect()
        );
    }
}

#[test]
fn the_panels_and_menus_have_no_colour_of_their_own() -> TestResult {
    let theme = grey_theme()?;
    let mut ui = menu_ui()?;
    ui.application.cdmw_state["replacement"]["groups"] = json!([{"id": "a", "name": "a.pac"}]);
    ui.application.cdmw_state["replacement"]["parts"] =
        json!([{"index": 0, "asset_id": "a"}, {"index": 1, "asset_id": "a"}]);
    ui.application.cdmw_state["replacement"]["pending"] = json!({
        "token": "a", "source": "a.glb", "targets": [{"id": "a", "name": "A"}],
        "sources": [{"name": "A", "target": ""}],
        "materials": {"can_apply_existing": true, "default_mode": "existing"},
        "weights": {"rigged": true, "default": "", "options": [{"policy": "transfer", "enabled": true}]}
    });
    ui.application.apply_cdmw_theme_payload(&theme);
    ui.open_tab(CdmwInspectorTab::Import);
    // The overlay colours are the user's own, and the View menu shows them.
    for overlay in [
        &mut ui.application.overlay_wire_colour,
        &mut ui.application.overlay_vertex_colour,
        &mut ui.application.overlay_selection_colour,
        &mut ui.application.overlay_live_selection_colour,
        &mut ui.application.viewport_background_colour,
        &mut ui.application.viewport_grid_colour,
    ] {
        *overlay = Color32::GRAY;
    }
    ui.settle_layout();
    ui.show_tool_names(true)?;
    ui.click_tool_button("Smooth")?;
    let view = ui.application.viewport_rect.ok_or("viewport")?;
    for menu in CdmwTopMenu::ALL {
        press_button(&mut ui, menu)?;
        let area = ui.menu_rect(menu).ok_or_else(|| menu.label().to_owned())?;
        for clipped in &ui.output.shapes {
            let drawn = clipped
                .shape
                .visual_bounding_rect()
                .intersect(clipped.clip_rect);
            // The gizmo and the shading previews over the model have colours of their own.
            let in_menu = area.expand(1.0).contains_rect(clipped.clip_rect);
            if !drawn.is_positive() || (view.contains_rect(drawn) && !in_menu) {
                continue;
            }
            assert_theme_colours(&clipped.shape, &format!("{menu:?} open"));
        }
        ui.close_menu();
    }
    Ok(())
}
