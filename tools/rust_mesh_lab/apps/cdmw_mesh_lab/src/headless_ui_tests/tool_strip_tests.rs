//! The tool rail, the strip with the active tool's options, and the panel beside the
//! rail for the tools with more settings than a strip holds.

use super::side_panel_widths::language;
use super::*;
use crate::cdmw_layout;

const TOOLS: [(&str, CdmwRailPage); 13] = [
    ("Select", CdmwRailPage::Select),
    ("Move", CdmwRailPage::Move),
    ("Rotate", CdmwRailPage::Rotate),
    ("Scale", CdmwRailPage::Scale),
    ("Grab", CdmwRailPage::Grab),
    ("Bend", CdmwRailPage::Bend),
    ("Smooth", CdmwRailPage::Smooth),
    ("Inflate", CdmwRailPage::Inflate),
    ("Pinch", CdmwRailPage::Pinch),
    ("Cloth", CdmwRailPage::Cloth),
    ("Jiggle", CdmwRailPage::Jiggle),
    ("Rig & Weights", CdmwRailPage::RigWeights),
    ("Morph & Refit", CdmwRailPage::MorphRefit),
];
const TRANSFORM_NOTE: &str = "Select vertices, edges, faces, or parts before transforming.";

fn has_panel(tool: &str) -> bool {
    ["Cloth", "Jiggle", "Rig & Weights", "Morph & Refit"].contains(&tool)
}

fn tool_ui(size: egui::Vec2, theme: Value) -> Result<HeadlessUi, Box<dyn std::error::Error>> {
    let mut ui = HeadlessUi::new_integrated_cdmw(triangle_application()?, size);
    ui.application.apply_cdmw_theme_payload(&theme);
    ui.settle_layout();
    Ok(ui)
}

/// Every text painted inside `area`: what it says, where, and what it is cut to.
fn texts_in(ui: &HeadlessUi, area: Rect) -> Vec<(String, Rect, Rect)> {
    ui.output
        .shapes
        .iter()
        .filter_map(|clipped| match &clipped.shape {
            egui::Shape::Text(text) => {
                let rect = text.visual_bounding_rect();
                (rect.is_positive() && area.contains(rect.center())).then(|| {
                    let text = text.galley.text().to_owned();
                    (text, rect, clipped.clip_rect)
                })
            }
            _ => None,
        })
        .collect()
}

pub(super) fn strip_says(ui: &HeadlessUi, label: &str) -> bool {
    texts_in(ui, ui.tool_strip_rect())
        .iter()
        .any(|(text, _, _)| text == label)
}

#[test]
fn a_click_picks_a_tool_and_a_second_click_returns_to_orbit() -> TestResult {
    let mut ui = tool_ui(egui::vec2(1440.0, 900.0), json!({}))?;
    let view = ui.application.viewport_rect.ok_or("viewport")?;
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    let before = (mesh.structural_fingerprint(), mesh.selection.clone());
    let history = ui.application.history.undo_len();
    assert!(strip_says(&ui, "Orbit"));
    for (label, page) in TOOLS {
        ui.click_sidebar(label)?;
        assert_eq!(ui.application.cdmw_rail_page, Some(page));
        assert!(strip_says(&ui, label), "the strip does not name {label}");
        assert_eq!(ui.tool_panel_rect().is_some(), has_panel(label), "{label}");
        if !has_panel(label) {
            // The view keeps its place when the tool changes.
            assert_eq!(ui.application.viewport_rect, Some(view), "{label}");
        }
        ui.click_sidebar(label)?;
        assert_eq!(ui.application.cdmw_rail_page, None, "{label}");
        assert!(ui.application.cdmw_orbit_mode, "{label}");
        assert_eq!(ui.application.viewport_rect, Some(view), "{label} closed");
    }
    // From one tool straight to the next, and out of a panel by its own button.
    ui.click_sidebar("Morph & Refit")?;
    ui.click_sidebar("Rotate")?;
    assert_eq!(ui.application.viewport_tool, ViewportTool::Rotate);
    assert!(ui.tool_panel_rect().is_none());
    ui.click_sidebar("Cloth")?;
    ui.click_sidebar("Close Cloth settings")?;
    assert_eq!(ui.application.cdmw_rail_page, None);
    assert_eq!(ui.application.viewport_rect, Some(view));
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    assert_eq!(
        (mesh.structural_fingerprint(), mesh.selection.clone()),
        before
    );
    assert_eq!(ui.application.history.undo_len(), history);
    assert_eq!(ui.application.cdmw_transaction_attempts, 0);
    Ok(())
}

#[test]
fn every_tool_is_in_view_without_scrolling_down_to_a_small_window() -> TestResult {
    for (size, font, density) in [
        (egui::vec2(1800.0, 1100.0), 10.0, "compact"),
        (egui::vec2(900.0, 560.0), 9.0, "compact"),
        (egui::vec2(1000.0, 650.0), 14.0, "comfortable"),
    ] {
        let theme = json!({"font_point_size": font, "density": density});
        let mut ui = tool_ui(size, theme)?;
        for names in [false, true] {
            ui.show_tool_names(names)?;
            let view = ui.application.viewport_rect.ok_or("viewport")?;
            for (label, _) in TOOLS {
                let button = ui.sidebar_button(label).ok_or(label)?;
                assert_eq!(
                    button.rect, button.interact_rect,
                    "{label} at {size:?} is cut"
                );
                assert!(
                    button.rect.right() <= view.left() && button.rect.bottom() <= view.bottom(),
                    "{label} at {size:?} leaves the rail: {:?}, view {view:?}",
                    button.rect
                );
                assert!(
                    button.rect.height() >= 24.0,
                    "{label} at {size:?} is too small"
                );
            }
        }
    }
    Ok(())
}

#[test]
fn the_rail_shows_the_names_whole_in_every_language_and_remembers_the_choice() -> TestResult {
    let mut ui = tool_ui(egui::vec2(1440.0, 1000.0), json!({"font_point_size": 10.0}))?;
    // A first start shows them.
    assert!(cdmw_layout::tool_names(&ui.application.egui_context));
    ui.show_tool_names(false)?;
    cdmw_layout::changed(&ui.application.egui_context);
    let slim = ui.application.viewport_rect.ok_or("viewport")?;
    ui.click_sidebar("Show tool names")?;
    let context = ui.application.egui_context.clone();
    let saved = cdmw_layout::changed(&context);
    // The editor saves a changed layout in the same frame.
    assert!(cdmw_layout::tool_names(&context), "{saved:?}");
    for code in [
        "de", "es-ES", "es-419", "fr", "it", "pt-BR", "pl", "tr", "ja", "ko", "zh-Hans", "zh-Hant",
        "en",
    ] {
        let theme = language(code, 15.0)?;
        ui.application.apply_cdmw_theme_payload(&theme);
        ui.settle_layout();
        for (label, _) in TOOLS {
            let button = ui.sidebar_button(label).ok_or(label)?.rect;
            let name = theme["translations"][label].as_str().unwrap_or(label);
            let painted = texts_in(&ui, button);
            let [(text, rect, clip)] = painted.as_slice() else {
                return Err(format!("{code}: {label} shows {painted:?}").into());
            };
            assert_eq!(text, name);
            assert!(
                button.contains_rect(*rect) && clip.contains_rect(*rect),
                "{code}: {name:?} at {rect:?} does not fit {button:?}"
            );
        }
    }
    ui.application
        .apply_cdmw_theme_payload(&json!({"font_point_size": 10.0}));
    ui.settle_layout();
    ui.click_sidebar("Hide tool names")?;
    let hidden = ui.application.viewport_rect.ok_or("viewport")?;
    assert_eq!(hidden.left(), slim.left());

    // A new window opens the way this one was left.
    let mut reopened = tool_ui(egui::vec2(1440.0, 1000.0), json!({}))?;
    let context = reopened.application.egui_context.clone();
    cdmw_layout::restore(&context, &json!({"tool_names": true}));
    reopened.settle_layout();
    assert!(reopened.sidebar_button("Hide tool names").is_some());
    assert!(reopened.label_rect("Rig & Weights").is_some());
    Ok(())
}

/// Everything in the strip lies inside it, apart from the next thing, and the strip
/// lies between the window's edge and the Inspector.
fn assert_strip_fits(ui: &HeadlessUi, case: &str) -> TestResult {
    let strip = ui.tool_strip_rect();
    let view = ui.application.viewport_rect.ok_or("viewport")?;
    assert!(
        strip.left() >= 0.0 && strip.right() <= view.right() + 1.0,
        "{case}: {strip:?}"
    );
    assert!(
        strip.bottom() <= view.top() + 1.0,
        "{case}: {strip:?} over {view:?}"
    );
    let texts = texts_in(
        ui,
        strip
            .expand(200.0)
            .intersect(Rect::everything_below(strip.top())),
    )
    .into_iter()
    .filter(|(_, _, clip)| strip.expand(4.0).contains_rect(*clip))
    .collect::<Vec<_>>();
    assert!(texts.len() > 1, "{case}: {texts:?}");
    for (index, (text, rect, clip)) in texts.iter().enumerate() {
        assert!(
            strip.contains_rect(*rect) && clip.expand(1.0).contains_rect(*rect),
            "{case}: {text:?} at {rect:?} leaves the strip {strip:?}"
        );
        for (other, beside, _) in &texts[index + 1..] {
            assert!(
                !rect.shrink(0.5).intersects(beside.shrink(0.5)),
                "{case}: {text:?} at {rect:?} covers {other:?} at {beside:?}"
            );
        }
    }
    Ok(())
}

#[test]
fn the_options_of_every_tool_fit_every_window_text_size_and_language() -> TestResult {
    let mut cases = vec![
        (egui::vec2(1800.0, 1100.0), json!({"font_point_size": 10.0})),
        (
            egui::vec2(900.0, 560.0),
            json!({"font_point_size": 9.0, "density": "compact"}),
        ),
        (egui::vec2(800.0, 1200.0), json!({"font_point_size": 10.0})),
        (
            egui::vec2(1000.0, 650.0),
            json!({"font_point_size": 18.0, "density": "comfortable"}),
        ),
    ];
    for code in ["de", "fr", "pl", "tr", "ja", "zh-Hans"] {
        cases.push((egui::vec2(1100.0, 700.0), language(code, 11.0)?));
    }
    for (size, theme) in cases {
        let mut ui = tool_ui(size, theme.clone())?;
        ui.application.selection_tool = SelectionTool::Brush;
        for selected in [false, true] {
            for (label, _) in TOOLS {
                ui.click_sidebar(label)?;
                let case = format!("{label} at {size:?} in {}", theme["language"]);
                assert_strip_fits(&ui, &case)?;
                let view = ui.application.viewport_rect.ok_or("viewport")?;
                assert!(
                    view.width() >= 100.0 && view.height() >= 100.0,
                    "{case} leaves the view {view:?}"
                );
            }
            ui.click_sidebar("Morph & Refit")?;
            if !selected {
                ui.application
                    .handle_actions(vec![UiAction::SelectAllVertices]);
            }
        }
    }
    Ok(())
}

#[test]
fn the_strip_sets_what_the_selection_tool_picks_and_how() -> TestResult {
    // Buttons where they fit, lists where they do not.
    for (size, buttons) in [
        (egui::vec2(1600.0, 900.0), true),
        (egui::vec2(800.0, 900.0), false),
    ] {
        let mut ui = tool_ui(size, json!({"font_point_size": 10.0}))?;
        ui.click_tool_button("Select")?;
        assert_eq!(strip_says(&ui, "Lasso"), buttons, "{size:?}");
        let mut pick = |current: &str, next: &str| -> Result<(), Box<dyn std::error::Error>> {
            if !strip_says(&ui, next) {
                ui.click_in_strip(current)?;
                assert!(egui::Popup::is_any_open(&ui.application.egui_context));
                ui.click_where(next, |_| true)?;
                ui.settle_layout();
            } else {
                ui.click_in_strip(next)?;
            }
            assert!(strip_says(&ui, next), "{next} is not shown at {size:?}");
            Ok(())
        };
        pick("Vertex", "Edge")?;
        pick("Edge", "Face")?;
        pick("Click", "Lasso")?;
        pick("Lasso", "Rectangle")?;
        pick("Replace", "Toggle")?;
        pick("Toggle", "Subtract")?;
        pick("Visible", "X-Ray")?;
        let app = &ui.application;
        assert_eq!(app.selection_domain, SelectionDomain::Face);
        assert_eq!(app.selection_tool, SelectionTool::Rectangle);
        assert_eq!(app.selection_operation, SelectionOperation::Subtract);
        assert!(!app.selection_visible_only);
        assert!(!strip_says(&ui, "Radius px"));
        ui.application.selection_tool = SelectionTool::Brush;
        ui.settle_layout();
        assert!(strip_says(&ui, "Radius px"), "{size:?}");
        // The rig works on vertices, so it offers no other kind.
        ui.click_tool_button("Rig & Weights")?;
        assert!(strip_says(&ui, "Rig & Weights"));
        assert!(!strip_says(&ui, "Face"), "{size:?}");
        assert_eq!(ui.application.selection_domain, SelectionDomain::Vertex);
    }
    Ok(())
}

#[test]
fn the_strip_sets_every_brush_option() -> TestResult {
    let mut ui = tool_ui(egui::vec2(1800.0, 900.0), json!({"font_point_size": 10.0}))?;
    for tool in ["Grab", "Smooth", "Inflate", "Pinch"] {
        ui.click_tool_button(tool)?;
        assert!(
            strip_says(&ui, "Radius px") && strip_says(&ui, "Symmetry"),
            "{tool}"
        );
        assert_eq!(strip_says(&ui, "Strength"), tool != "Grab", "{tool}");
        assert_eq!(strip_says(&ui, "Passes"), tool == "Smooth", "{tool}");
    }
    ui.click_in_strip("Constant")?;
    assert_eq!(ui.application.brush_falloff, BrushFalloff::Constant);
    ui.click_in_strip("X")?;
    assert_eq!(ui.application.sculpt_symmetry, SculptSymmetry::X);
    ui.click_tool_button("Smooth")?;
    ui.click_in_strip("1 pass")?;
    ui.click_where("4 passes", |_| true)?;
    assert_eq!(ui.application.smooth_iterations, 4);

    // Only Inflate goes below zero, and the next tool does not inherit that.
    ui.click_tool_button("Inflate")?;
    ui.application.brush_strength = -0.6;
    ui.settle_layout();
    assert_eq!(ui.application.brush_strength, -0.6);
    ui.click_tool_button("Smooth")?;
    assert_eq!(ui.application.brush_strength, 0.01);

    // Dragging a slider in the strip sets the value and nothing in the view.
    let camera = ui.application.camera.revision();
    let radius = ui.application.brush_radius;
    let caption = texts_in(&ui, ui.tool_strip_rect())
        .into_iter()
        .find_map(|(text, rect, _)| (text == "Radius px").then_some(rect))
        .ok_or("Radius px")?;
    let start = egui::pos2(caption.right() + 90.0, caption.center().y);
    ui.frame(vec![Event::PointerMoved(start)]);
    ui.frame(vec![pointer_button(start, PointerButton::Primary, true)]);
    let end = start + egui::vec2(30.0, 0.0);
    ui.frame(vec![Event::PointerMoved(end)]);
    ui.frame(vec![pointer_button(end, PointerButton::Primary, false)]);
    ui.settle_layout();
    assert_ne!(ui.application.brush_radius, radius);
    assert_eq!(ui.application.camera.revision(), camera);
    assert_eq!(ui.application.history.undo_len(), 0);
    Ok(())
}

#[test]
fn the_transform_tools_say_what_they_are_waiting_for() -> TestResult {
    let mut ui = tool_ui(egui::vec2(1600.0, 900.0), json!({"font_point_size": 10.0}))?;
    for (tool, command) in [("Move", "+X"), ("Rotate", "Rotate X"), ("Scale", "Scale X")] {
        ui.click_tool_button(tool)?;
        assert!(strip_says(&ui, TRANSFORM_NOTE), "{tool}");
        assert!(ui.actions_from_strip(command)?.is_empty(), "{tool}");
    }
    ui.application
        .handle_actions(vec![UiAction::SelectAllVertices]);
    ui.settle_layout();
    ui.application.transform_scale_factor = 2.0;
    ui.application.transform_rotate_step = 30.0;
    ui.application.transform_translate_step = 0.5;
    ui.click_tool_button("Move")?;
    assert!(!strip_says(&ui, TRANSFORM_NOTE));
    assert!(ui.actions_from_strip("-Y")?.iter().any(
        |action| matches!(action, UiAction::Nudge(step) if *step == Vec3::new(0.0, -0.5, 0.0))
    ));
    ui.click_tool_button("Rotate")?;
    assert!(
        ui.actions_from_strip("Rotate Z")?
            .iter()
            .any(|action| matches!(
                action,
                UiAction::RotateStep { axis, degrees } if *axis == Vec3::Z && *degrees == 30.0
            ))
    );
    ui.click_tool_button("Scale")?;
    for (command, expected) in [
        ("Scale Y", Vec3::new(1.0, 2.0, 1.0)),
        ("Scale Uniform", Vec3::splat(2.0)),
    ] {
        assert!(
            ui.actions_from_strip(command)?
                .iter()
                .any(|action| matches!(action, UiAction::ScaleStep(scale) if *scale == expected)),
            "{command}"
        );
    }
    Ok(())
}

#[test]
fn the_strip_and_the_panel_keep_the_pointer_from_the_model() -> TestResult {
    let mut ui = tool_ui(egui::vec2(800.0, 900.0), json!({"font_point_size": 10.0}))?;
    ui.click_tool_button("Cloth")?;
    let camera = ui.application.camera.revision();
    let geometry = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .geometry_revision;
    let strip = ui.tool_strip_rect();
    let panel = ui.tool_panel_rect().ok_or("panel")?;
    for area in [strip, panel] {
        let point = area.right_bottom() - egui::vec2(20.0, 6.0);
        for button in [
            PointerButton::Primary,
            PointerButton::Secondary,
            PointerButton::Middle,
        ] {
            ui.frame(vec![
                Event::PointerMoved(point),
                pointer_button(point, button, true),
            ]);
            let app = &ui.application;
            assert!(!app.raw_primary_captured && !app.raw_orbit_captured && !app.raw_pan_captured);
            ui.frame(vec![
                Event::PointerMoved(point + egui::vec2(2.0, 1.0)),
                pointer_button(point, button, false),
            ]);
        }
        ui.frame(vec![Event::PointerMoved(point), wheel_event(-120.0)]);
        ui.settle_layout();
    }
    assert_eq!(ui.application.camera.revision(), camera);
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    assert_eq!(mesh.geometry_revision, geometry);

    // Escape closes an open list, then ends the tool; what was chosen stays.
    ui.application.selection_tool = SelectionTool::Lasso;
    ui.click_tool_button("Select")?;
    ui.click_in_strip("Lasso")?;
    assert!(egui::Popup::is_any_open(&ui.application.egui_context));
    ui.press_escape();
    assert!(!egui::Popup::is_any_open(&ui.application.egui_context));
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Select));
    ui.press_escape();
    assert_eq!(ui.application.cdmw_rail_page, None);
    assert!(strip_says(&ui, "Orbit"));
    assert_eq!(ui.application.selection_tool, SelectionTool::Lasso);
    Ok(())
}

#[test]
fn a_drag_in_the_view_keeps_the_tool_and_waits_with_its_options_for_the_reply() -> TestResult {
    let root = tempdir()?;
    let mut ui = tool_ui(egui::vec2(1440.0, 900.0), json!({}))?;
    ui.application
        .handle_actions(vec![UiAction::SelectAllVertices]);
    let folder = root.path().to_path_buf();
    ui.application.cdmw_bridge = Some(CdmwBridge::for_test(folder, "strip-move", 1, 0));
    ui.click_sidebar("Move")?;
    let view = ui.application.viewport_rect.ok_or("viewport")?;
    let shape = |ui: &HeadlessUi| {
        let mesh = ui.application.mesh.as_ref().expect("mesh");
        mesh.structural_fingerprint()
    };
    let baseline = shape(&ui);
    let pivot = OrbitCamera::selected_center(ui.application.mesh.as_ref().ok_or("mesh")?);
    let camera = &ui.application.camera;
    let centre = camera
        .project(pivot.ok_or("pivot")?, view)
        .ok_or("centre")?
        .screen;
    let start = egui::pos2(centre.x, centre.y);
    let end = start + egui::vec2(20.0, -8.0);
    ui.frame(vec![
        Event::PointerMoved(start),
        pointer_button(start, PointerButton::Primary, true),
    ]);
    ui.frame(vec![Event::PointerMoved(end)]);
    assert!(ui.application.edit_gesture.is_some());
    assert_ne!(shape(&ui), baseline);
    // Escape takes the drag back and leaves the tool.
    ui.frame(vec![
        key_event(egui::Key::Escape, true),
        key_event(egui::Key::Escape, false),
    ]);
    ui.frame(vec![pointer_button(end, PointerButton::Primary, false)]);
    ui.settle_layout();
    assert!(ui.application.edit_gesture.is_none());
    assert_eq!(shape(&ui), baseline);
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Move));
    assert!(strip_says(&ui, "Axis step"));
    assert_eq!(ui.application.cdmw_transaction_attempts, 0);

    ui.drag(
        &[centre, centre + Vec2::new(20.0, -8.0)],
        PointerButton::Primary,
    );
    ui.settle_layout();
    assert_ne!(shape(&ui), baseline);
    assert_eq!(ui.application.cdmw_transaction_attempts, 1);
    assert!(ui.application.cdmw_pending_request.is_some());
    assert!(!ui.sidebar_button("Rotate").ok_or("Rotate")?.enabled());
    assert!(strip_says(&ui, "Axis step"));
    assert!(ui.actions_from_strip("+X")?.is_empty());
    assert_eq!(ui.application.viewport_rect, Some(view));
    assert_eq!(ui.application.cdmw_transaction_attempts, 1);
    Ok(())
}

#[test]
fn a_read_only_mesh_and_a_running_command_say_why_the_tools_wait() -> TestResult {
    let theme = json!({"font_point_size": 18.0, "density": "comfortable"});
    let mut ui = tool_ui(egui::vec2(1000.0, 650.0), theme)?;
    ui.click_sidebar("Morph & Refit")?;
    let panel = ui.tool_panel_rect().ok_or("panel")?;
    let view = ui.application.viewport_rect.ok_or("viewport")?;
    assert!(panel.right() <= view.left() + 1.0 && panel.bottom() <= view.bottom() + 1.0);
    ui.application.cdmw_state["authoring_enabled"] = json!(false);
    ui.application.cdmw_state["output_policy_reason"] = json!("Read-only inspection");
    ui.settle_layout();
    assert!(!ui.sidebar_button("Move").ok_or("Move")?.enabled());
    assert!(ui.sidebar_button("Select").ok_or("Select")?.enabled());
    // Its own panel can still be closed.
    ui.click_sidebar("Close Morph & Refit settings")?;
    assert_eq!(ui.application.cdmw_rail_page, None);
    ui.choose_display("Wire")?;
    assert_eq!(ui.application.view_mode, ViewMode::Wireframe);
    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 10,
        event: "command_result",
        label: "Slow topology".to_owned(),
        origin: None,
    });
    ui.settle_layout();
    assert!(!ui.sidebar_button("Select").ok_or("Select")?.enabled());
    // What only arranges the window keeps working.
    ui.click_sidebar("Hide tool names")?;
    assert!(ui.sidebar_button("Show tool names").is_some());
    Ok(())
}

#[test]
fn hair_tools_take_the_place_of_the_rail_and_the_strip() -> TestResult {
    let mut ui = tool_ui(egui::vec2(1280.0, 900.0), json!({}))?;
    ui.click_sidebar("Move")?;
    let (state, _) = cdmw_hair::tests::fixture();
    ui.application.hair.state = Some(state);
    ui.settle_layout();
    assert!(ui.sidebar_button("Hide tool names").is_none());
    assert!(ui.sidebar_button("Move").is_none());
    assert!(ui.label_rect("Axis step").is_none());
    ui.click_sidebar("Collapse Inspector")?;
    ui.click_sidebar("Expand Inspector")?;
    assert!(ui.label_rect("Parts").is_some());
    ui.application.hair.state = None;
    ui.settle_layout();
    assert!(ui.sidebar_button("Hide tool names").is_some());
    assert!(strip_says(&ui, "Axis step"));
    assert_eq!(ui.application.viewport_tool, ViewportTool::Move);
    Ok(())
}
