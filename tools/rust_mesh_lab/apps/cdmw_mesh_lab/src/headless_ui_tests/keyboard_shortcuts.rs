use super::*;
use crate::shortcuts::{Binding, NumpadKey, ShortcutAction};

/// egui-winit on Windows reports Ctrl as both `ctrl` and `command`.
const CTRL: egui::Modifiers = egui::Modifiers {
    alt: false,
    ctrl: true,
    shift: false,
    mac_cmd: false,
    command: true,
};

fn key(key: egui::Key, pressed: bool, modifiers: egui::Modifiers) -> Event {
    Event::Key {
        key,
        physical_key: None,
        pressed,
        repeat: false,
        modifiers,
    }
}

fn press(ui: &mut HeadlessUi, pressed: egui::Key, modifiers: egui::Modifiers) {
    ui.frame(vec![key(pressed, true, modifiers)]);
    ui.frame(vec![key(pressed, false, modifiers)]);
}

/// The window loop records numpad presses beside the top-row key egui reports.
fn press_numpad(ui: &mut HeadlessUi, digit: u8, modifiers: egui::Modifiers) {
    let reported = egui::Key::from_name(&digit.to_string()).expect("digit key");
    ui.application
        .shortcut_numpad_presses
        .push((reported, NumpadKey::Digit(digit)));
    press(ui, reported, modifiers);
}

fn integrated_triangle() -> Result<HeadlessUi, Box<dyn std::error::Error>> {
    Ok(HeadlessUi::new_integrated_cdmw(
        triangle_application()?,
        egui::vec2(1_440.0, 900.0),
    ))
}

#[test]
fn tool_keys_open_the_tool_a_click_opens_and_escape_returns_to_orbit() -> TestResult {
    let mut ui = integrated_triangle()?;
    for (pressed, modifiers, page, tool) in [
        (
            egui::Key::Q,
            egui::Modifiers::NONE,
            CdmwRailPage::Select,
            ViewportTool::Select,
        ),
        (
            egui::Key::G,
            egui::Modifiers::NONE,
            CdmwRailPage::Move,
            ViewportTool::Move,
        ),
        (
            egui::Key::R,
            egui::Modifiers::NONE,
            CdmwRailPage::Rotate,
            ViewportTool::Rotate,
        ),
        (
            egui::Key::S,
            egui::Modifiers::NONE,
            CdmwRailPage::Scale,
            ViewportTool::Scale,
        ),
        (
            egui::Key::G,
            egui::Modifiers::SHIFT,
            CdmwRailPage::Grab,
            ViewportTool::Grab,
        ),
        (
            egui::Key::W,
            egui::Modifiers::SHIFT,
            CdmwRailPage::Bend,
            ViewportTool::Bend,
        ),
        (
            egui::Key::S,
            egui::Modifiers::SHIFT,
            CdmwRailPage::Smooth,
            ViewportTool::Smooth,
        ),
        (
            egui::Key::I,
            egui::Modifiers::NONE,
            CdmwRailPage::Inflate,
            ViewportTool::Inflate,
        ),
        (
            egui::Key::P,
            egui::Modifiers::NONE,
            CdmwRailPage::Pinch,
            ViewportTool::Pinch,
        ),
    ] {
        press(&mut ui, pressed, modifiers);
        assert_eq!(
            ui.application.cdmw_rail_page,
            Some(page),
            "{pressed:?} {modifiers:?}"
        );
        assert_eq!(
            ui.application.viewport_tool, tool,
            "{pressed:?} {modifiers:?}"
        );
        assert!(!ui.application.cdmw_orbit_mode);
    }
    // A collapsed rail opens a floating panel first; Escape closes that before Orbit.
    for _ in 0..3 {
        if ui.application.cdmw_rail_page.is_none() {
            break;
        }
        press(&mut ui, egui::Key::Escape, egui::Modifiers::NONE);
    }
    assert_eq!(ui.application.cdmw_rail_page, None);
    assert!(ui.application.cdmw_orbit_mode);
    Ok(())
}

#[test]
fn shortcuts_wait_while_a_text_field_has_focus() -> TestResult {
    let mut ui = integrated_triangle()?;
    ui.application.shortcut_editor.open = true;
    ui.frame(Vec::new());
    ui.application
        .egui_context
        .memory_mut(|memory| memory.request_focus(egui::Id::new("cdmw-shortcut-search")));
    ui.frame(Vec::new());
    press(&mut ui, egui::Key::G, egui::Modifiers::NONE);
    assert_ne!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Move));
    ui.application
        .egui_context
        .memory_mut(|memory| memory.surrender_focus(egui::Id::new("cdmw-shortcut-search")));
    ui.frame(Vec::new());
    press(&mut ui, egui::Key::G, egui::Modifiers::NONE);
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Move));
    Ok(())
}

#[test]
fn numpad_keys_turn_the_view_while_top_row_digits_choose_the_target() -> TestResult {
    let mut ui = integrated_triangle()?;
    press(&mut ui, egui::Key::Num2, egui::Modifiers::NONE);
    assert_eq!(ui.application.selection_domain, SelectionDomain::Edge);
    press(&mut ui, egui::Key::Num3, egui::Modifiers::NONE);
    assert_eq!(ui.application.selection_domain, SelectionDomain::Face);
    for (digit, modifiers) in [
        (1, egui::Modifiers::NONE),
        (7, CTRL),
        (3, egui::Modifiers::NONE),
    ] {
        let before = ui.application.camera.revision();
        press_numpad(&mut ui, digit, modifiers);
        assert!(
            ui.application.camera.revision() > before,
            "Num{digit} {modifiers:?}"
        );
        assert_eq!(
            ui.application.selection_domain,
            SelectionDomain::Face,
            "Num{digit}"
        );
    }
    assert!(ui.application.selection_visible_only);
    press(&mut ui, egui::Key::Z, egui::Modifiers::SHIFT);
    assert!(
        !ui.application.selection_visible_only,
        "Shift+Z switches to X-Ray"
    );
    press(&mut ui, egui::Key::Z, egui::Modifiers::SHIFT);
    assert!(ui.application.selection_visible_only);
    let before = ui.application.camera.revision();
    press(&mut ui, egui::Key::F, egui::Modifiers::NONE);
    assert!(
        ui.application.camera.revision() > before,
        "F frames the mesh"
    );
    Ok(())
}

#[test]
fn history_keys_follow_the_undo_and_redo_buttons() -> TestResult {
    let mut ui = integrated_triangle()?;
    press(&mut ui, egui::Key::Z, CTRL);
    assert_eq!(ui.application.status, "No Mesh Editor action to undo");
    ui.application.cdmw_state["undo_count"] = json!(1);
    ui.application.cdmw_state["redo_count"] = json!(1);
    for (pressed, modifiers, undo) in [
        (egui::Key::Z, CTRL, true),
        (egui::Key::Z, CTRL | egui::Modifiers::SHIFT, false),
        (egui::Key::Y, CTRL, false),
    ] {
        ui.last_actions.clear();
        press(&mut ui, pressed, modifiers);
        assert!(
            ui.last_actions.iter().any(|action| if undo {
                matches!(action, UiAction::Undo)
            } else {
                matches!(action, UiAction::Redo)
            }),
            "{pressed:?} {modifiers:?}: {:?}",
            ui.last_actions
        );
    }
    Ok(())
}

#[test]
fn shift_click_toggles_and_ctrl_drag_subtracts_without_changing_the_dropdown() -> TestResult {
    let mut ui = integrated_triangle()?;
    press(&mut ui, egui::Key::Q, egui::Modifiers::NONE);
    press(&mut ui, egui::Key::Num1, egui::Modifiers::NONE);
    ui.application.selection_tool = SelectionTool::Click;
    ui.application.brush_radius = 6.0;
    ui.projected_point(SelectionDomain::Vertex)?;
    let points = ui
        .application
        .projection
        .as_ref()
        .ok_or("projection")?
        .interaction
        .elements
        .iter()
        .filter(|element| matches!(element.handle, ProjectedHandle::Vertex(_)))
        .map(|element| element.position)
        .collect::<Vec<_>>();
    assert_eq!(points.len(), 3);
    // The modifier is released in the same frame as the click, as when a frame on a
    // dense mesh runs only after the user has let go of Shift: the press-time set counts.
    let click = |ui: &mut HeadlessUi, point: Vec2, modifiers: egui::Modifiers| {
        let position = egui::pos2(point.x, point.y);
        ui.frame(vec![
            Event::ModifiersChanged(modifiers),
            Event::PointerMoved(position),
            Event::PointerButton {
                pos: position,
                button: PointerButton::Primary,
                pressed: true,
                modifiers,
            },
            Event::PointerButton {
                pos: position,
                button: PointerButton::Primary,
                pressed: false,
                modifiers,
            },
            Event::ModifiersChanged(egui::Modifiers::NONE),
        ]);
        ui.frame(Vec::new());
    };
    let selected = |ui: &HeadlessUi| {
        ui.application
            .mesh
            .as_ref()
            .map_or(0, |mesh| mesh.selection.vertices.len())
    };
    click(&mut ui, points[0], egui::Modifiers::NONE);
    assert_eq!(selected(&ui), 1);
    click(&mut ui, points[1], egui::Modifiers::SHIFT);
    assert_eq!(selected(&ui), 2, "{}", ui.application.status);
    click(&mut ui, points[0], egui::Modifiers::SHIFT);
    assert_eq!(
        selected(&ui),
        1,
        "Shift+click on a selected vertex removes it"
    );
    assert_eq!(
        ui.application.selection_operation,
        SelectionOperation::Replace
    );

    press(&mut ui, egui::Key::B, egui::Modifiers::NONE);
    assert_eq!(ui.application.selection_tool, SelectionTool::Rectangle);
    let minimum = points
        .iter()
        .fold(Vec2::splat(f32::MAX), |low, point| low.min(*point))
        - Vec2::splat(20.0);
    let maximum = points
        .iter()
        .fold(Vec2::splat(f32::MIN), |high, point| high.max(*point))
        + Vec2::splat(20.0);
    let start = egui::pos2(minimum.x, minimum.y);
    let end = egui::pos2(maximum.x, maximum.y);
    ui.frame(vec![
        Event::ModifiersChanged(CTRL),
        Event::PointerMoved(start),
        Event::PointerButton {
            pos: start,
            button: PointerButton::Primary,
            pressed: true,
            modifiers: CTRL,
        },
        Event::PointerMoved(end),
        Event::PointerButton {
            pos: end,
            button: PointerButton::Primary,
            pressed: false,
            modifiers: CTRL,
        },
        Event::ModifiersChanged(egui::Modifiers::NONE),
    ]);
    ui.frame(Vec::new());
    assert_eq!(
        selected(&ui),
        0,
        "Ctrl+drag subtracts: {}",
        ui.application.status
    );
    assert_eq!(
        ui.application.selection_operation,
        SelectionOperation::Replace
    );
    Ok(())
}

#[test]
fn rebinding_moves_a_used_key_and_applies_at_once() -> TestResult {
    let mut ui = integrated_triangle()?;
    ui.application.shortcut_editor.open = true;
    ui.application.shortcut_editor.capture = Some((ShortcutAction::ToolScale, 0));
    press(&mut ui, egui::Key::G, egui::Modifiers::NONE);
    assert_eq!(ui.application.shortcut_editor.capture, None);
    assert!(
        ui.application
            .shortcut_editor
            .notice
            .as_deref()
            .is_some_and(|notice| notice.contains("Move"))
    );
    assert_eq!(
        ui.application.cdmw_rail_page, None,
        "a captured key does not also run"
    );
    press(&mut ui, egui::Key::G, egui::Modifiers::NONE);
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Scale));
    let saved = ui.application.shortcut_keymap.overrides_value();
    assert_eq!(saved["tool.scale"], json!(["G"]));
    assert_eq!(saved["tool.move"], json!([]));

    // Reserved keys are refused with a reason; Escape cancels; Backspace clears.
    ui.application.shortcut_editor.capture = Some((ShortcutAction::ToolRotate, 0));
    press(&mut ui, egui::Key::C, CTRL);
    assert!(ui.application.shortcut_editor.notice.is_some());
    assert_eq!(
        ui.application
            .shortcut_keymap
            .hint(ShortcutAction::ToolRotate)
            .as_deref(),
        Some("R")
    );
    ui.application.shortcut_editor.capture = Some((ShortcutAction::ToolRotate, 0));
    press(&mut ui, egui::Key::Escape, egui::Modifiers::NONE);
    assert_eq!(
        ui.application
            .shortcut_keymap
            .hint(ShortcutAction::ToolRotate)
            .as_deref(),
        Some("R")
    );
    ui.application.shortcut_editor.capture = Some((ShortcutAction::ToolRotate, 0));
    press(&mut ui, egui::Key::Backspace, egui::Modifiers::NONE);
    assert_eq!(
        ui.application
            .shortcut_keymap
            .hint(ShortcutAction::ToolRotate),
        None
    );

    // A changed selection modifier takes over at once.
    ui.application.shortcut_keymap.assign(
        ShortcutAction::ExtendModifier,
        0,
        Binding::parse("Alt").ok_or("Alt")?,
    );
    ui.application.shortcut_editor.open = false;
    press(&mut ui, egui::Key::Q, egui::Modifiers::NONE);
    ui.application.primary_press_modifiers = egui::Modifiers::ALT;
    assert_eq!(
        ui.application.held_selection_operation(),
        SelectionOperation::Toggle
    );
    ui.application.primary_press_modifiers = egui::Modifiers::SHIFT;
    assert_eq!(
        ui.application.held_selection_operation(),
        SelectionOperation::Replace
    );
    Ok(())
}

#[test]
fn read_only_sessions_keep_view_keys_and_refuse_edit_tools() -> TestResult {
    let mut ui = integrated_triangle()?;
    ui.application.cdmw_state["authoring_enabled"] = json!(false);
    ui.application.cdmw_state["output_policy_reason"] = json!("Choose an output route first.");
    ui.frame(Vec::new());
    press(&mut ui, egui::Key::G, egui::Modifiers::NONE);
    assert_ne!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Move));
    assert_eq!(ui.application.status, "Choose an output route first.");
    press(&mut ui, egui::Key::Q, egui::Modifiers::NONE);
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Select));
    let before = ui.application.camera.revision();
    press(&mut ui, egui::Key::Home, egui::Modifiers::NONE);
    assert!(ui.application.camera.revision() > before);
    Ok(())
}

#[test]
fn the_command_palette_chord_goes_to_cdmw_even_while_typing() -> TestResult {
    let mut ui = integrated_triangle()?;
    let root = tempfile::tempdir()?;
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "palette", 1, 0);
    let messages = bridge.capture_messages_for_test();
    ui.application.cdmw_bridge = Some(bridge);
    let ctrl_shift = egui::Modifiers {
        shift: true,
        ..CTRL
    };
    ui.application.shortcut_editor.open = true;
    ui.frame(Vec::new());
    ui.application
        .egui_context
        .memory_mut(|memory| memory.request_focus(egui::Id::new("cdmw-shortcut-search")));
    ui.frame(Vec::new());
    press(&mut ui, egui::Key::P, ctrl_shift);
    let sent = std::iter::from_fn(|| {
        messages
            .recv_timeout(std::time::Duration::from_secs(5))
            .ok()
    })
    .find(|message| message["event"] == "app_shortcut")
    .expect("app_shortcut sent to CDMW");
    assert_eq!(sent["command"], "command_palette");
    assert_eq!(sent["protocol"], cdmw_session::PROTOCOL);
    Ok(())
}

/// Review of ddc81f5d: a palette key on the numpad never reached CDMW, since the
/// palette check was given no numpad presses.
#[test]
fn a_numpad_palette_key_goes_to_cdmw() -> TestResult {
    let mut ui = integrated_triangle()?;
    let root = tempfile::tempdir()?;
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "palette-numpad", 1, 0);
    let messages = bridge.capture_messages_for_test();
    ui.application.cdmw_bridge = Some(bridge);
    // Ctrl+Shift+P stays in the set: other tests in this process use it. The set
    // is global and tests run in parallel, so the numpad key is one no other test
    // presses (Ctrl+Num7 turns the view in numpad_keys_turn_the_view...).
    crate::shortcuts::apply_app_command_chords(&serde_json::json!({
        "app_commands": {"command_palette": ["Ctrl+Shift+P", "Ctrl+Alt+Num9"]}
    }));
    ui.frame(Vec::new());
    press_numpad(&mut ui, 9, egui::Modifiers::CTRL | egui::Modifiers::ALT);
    let sent = std::iter::from_fn(|| {
        messages
            .recv_timeout(std::time::Duration::from_secs(5))
            .ok()
    })
    .find(|message| message["event"] == "app_shortcut");
    crate::shortcuts::apply_app_command_chords(&serde_json::json!({
        "app_commands": {"command_palette": ["Ctrl+Shift+P"]}
    }));
    let sent = sent.expect("the numpad palette key reached CDMW");
    assert_eq!(sent["command"], "command_palette");
    Ok(())
}

#[test]
fn cdmw_mirrors_the_editor_s_commands_and_can_run_one() -> TestResult {
    let mut ui = integrated_triangle()?;
    let root = tempfile::tempdir()?;
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "commands", 1, 0);
    let messages = bridge.capture_messages_for_test();
    ui.application.cdmw_bridge = Some(bridge);
    ui.frame(Vec::new());
    let state = std::iter::from_fn(|| {
        messages
            .recv_timeout(std::time::Duration::from_secs(5))
            .ok()
    })
    .find(|message| message["event"] == "commands_state")
    .expect("commands_state sent to CDMW");
    let commands = state["commands"].as_array().expect("command list");
    let grab = commands
        .iter()
        .find(|command| command["id"] == "tool.move")
        .expect("tool.move listed");
    assert_eq!(grab["keys"], json!(["G"]));
    assert_eq!(grab["label"], "Move");
    assert_eq!(commands.len(), crate::shortcuts::SHORTCUTS.len());
    // An unchanged state is not sent again.
    ui.frame(Vec::new());
    assert!(
        messages
            .recv_timeout(std::time::Duration::from_millis(200))
            .map_or(true, |message| message["event"] != "commands_state")
    );
    // The palette's request runs the command as its key press does.
    ui.application
        .pending_host_commands
        .push("tool.move".to_owned());
    ui.frame(Vec::new());
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Move));
    Ok(())
}

#[test]
fn run_command_must_name_an_editor_command() {
    let root = tempfile::tempdir().expect("temporary directory");
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "commands", 1, 0);
    let message = |command: &str| {
        json!({"event": "run_command", "protocol": cdmw_session::PROTOCOL, "session_id": "commands",
               "process_generation": 1, "command": command})
    };
    assert!(matches!(
        bridge.decode_host_event_for_test(message("tool.move")),
        HostEvent::RunCommand(command) if command == "tool.move"
    ));
    assert!(matches!(
        bridge.decode_host_event_for_test(message("delete.everything")),
        HostEvent::Fatal(_)
    ));
}

#[test]
fn select_parts_from_the_host_selects_whole_parts_as_a_row_click_does() -> TestResult {
    let root = tempfile::tempdir()?;
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "parts", 1, 0);
    let message = |indices: Value| {
        json!({"event": "select_parts", "protocol": cdmw_session::PROTOCOL, "session_id": "parts",
               "process_generation": 1, "indices": indices})
    };
    assert!(matches!(
        bridge.decode_host_event_for_test(message(json!([1, 0]))),
        HostEvent::SelectParts(indices) if indices == vec![1, 0]
    ));
    assert!(matches!(
        bridge.decode_host_event_for_test(message(json!(["one"]))),
        HostEvent::Fatal(_)
    ));
    let mut ui =
        HeadlessUi::new_integrated_cdmw(two_part_application()?, egui::vec2(1440.0, 980.0));
    // Out-of-range numbers are dropped; the rest are selected as whole parts.
    ui.application
        .handle_cdmw_host_event(HostEvent::SelectParts(vec![1, 9, 1]));
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    assert_eq!(
        mesh.selection.submeshes.iter().copied().collect::<Vec<_>>(),
        vec![1]
    );
    // The rows are in the Parts list, so it is shown.
    assert!(ui.application.egui_context.data_mut(|data| {
        data.get_temp::<bool>(egui::Id::new("cdmw_parts_panel_open"))
            .unwrap_or(false)
    }));
    Ok(())
}

#[test]
fn escape_clears_the_selection_when_there_is_nothing_to_cancel() -> TestResult {
    // Fredric (2026-11-15): nothing stays selected unless clicked; Esc clears it.
    let mut ui =
        HeadlessUi::new_integrated_cdmw(two_part_application()?, egui::vec2(1440.0, 980.0));
    ui.application
        .handle_actions(vec![UiAction::SetPartSelection(vec![0, 1])]);
    ui.settle_layout();
    assert_eq!(ui.application.selected_part_indices(), vec![0, 1]);
    let centre = ui.application.viewport_rect.ok_or("viewport")?.center();
    ui.frame(vec![
        Event::PointerMoved(centre),
        key_event(egui::Key::Escape, true),
    ]);
    ui.frame(vec![key_event(egui::Key::Escape, false)]);
    ui.frame(Vec::new());
    assert!(ui.application.selected_part_indices().is_empty());
    Ok(())
}

#[test]
fn a_click_on_empty_space_in_the_view_clears_a_part_selection() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(two_part_application()?, egui::vec2(1440.0, 980.0));
    ui.application
        .handle_actions(vec![UiAction::SetPartSelection(vec![0])]);
    ui.settle_layout();
    assert_eq!(ui.application.selected_part_indices(), vec![0]);
    let view = ui.application.viewport_rect.ok_or("viewport")?;
    ui.click_at(view.left_top() + egui::vec2(24.0, 24.0));
    ui.settle_layout();
    assert!(ui.application.selected_part_indices().is_empty());
    Ok(())
}

#[test]
fn finish_and_late_morph_data_come_from_the_host() {
    // P4 V3: the Finish, Discard, Keep editing prompt finishes as the button does,
    // and an editor that opened before its morph query gets the data afterwards.
    let root = tempfile::tempdir().expect("temporary directory");
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "late", 1, 0);
    let identity = |event: &str| {
        json!({"event": event, "protocol": cdmw_session::PROTOCOL, "session_id": "late",
               "process_generation": 1})
    };
    let mut finish = identity("run_command");
    finish["command"] = json!("session.finish");
    assert!(matches!(
        bridge.decode_host_event_for_test(finish),
        HostEvent::RunCommand(command) if command == "session.finish"
    ));
    let mut morph = identity("morph_state");
    morph["payload"] = json!({"available": true, "profile_id": "body"});
    assert!(matches!(
        bridge.decode_host_event_for_test(morph),
        HostEvent::MorphState(state) if state["profile_id"] == "body"
    ));
    let mut empty = identity("morph_state");
    empty["payload"] = json!("not an object");
    assert!(matches!(
        bridge.decode_host_event_for_test(empty),
        HostEvent::Fatal(_)
    ));
}

#[test]
fn compact_tools_honor_preparation_and_preserve_read_only_rig_inspection() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw(
        triangle_application()?, egui::vec2(1440.0, 980.0),
    );
    ui.click_sidebar("Collapse Tools")?;
    ui.application.handle_cdmw_host_event(HostEvent::ToolGroups(json!({
        "groups": {"transform": {"ready": false, "reason": "Preparing the edit session."}}
    })));
    ui.settle_layout();
    ui.click_sidebar("Rotate")?;
    assert_ne!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Rotate));
    assert_eq!(ui.application.status, "Preparing the edit session.");
    assert!(ui.tool_window_rect("Rotate").is_err());
    ui.application.handle_cdmw_host_event(HostEvent::ToolGroups(json!({"groups": {}})));
    ui.application.cdmw_state["authoring_enabled"] = json!(false);
    ui.application.cdmw_state["output_policy_reason"] = json!("");
    ui.settle_layout();
    assert!(ui.application.rail_page_refusal(CdmwRailPage::Rotate).is_some_and(|s| !s.is_empty()));
    assert!(ui.application.rail_page_refusal(CdmwRailPage::RigWeights).is_none());
    ui.click_sidebar("Rig & Weights")?;
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::RigWeights));
    ui.tool_window_rect("Rig & Weights")?;
    Ok(())
}

#[test]
fn a_tool_group_cdmw_is_preparing_says_why_and_does_nothing() {
    // P4 V4: tools unlock as their back end becomes ready; nothing is queued.
    let root = tempfile::tempdir().expect("temporary directory");
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "groups", 1, 0);
    let message = json!({"event": "tool_groups", "protocol": cdmw_session::PROTOCOL, "session_id": "groups",
        "process_generation": 1, "groups": {"transform": {"ready": false, "reason": "Preparing the edit session."}}});
    let event = bridge.decode_host_event_for_test(message);
    assert!(matches!(event, HostEvent::ToolGroups(_)));
    let mut application = LabApplication::new(None, None);
    application.cdmw_state["authoring_enabled"] = json!(true);
    application.handle_cdmw_host_event(event);
    assert_eq!(
        application
            .rail_page_refusal(CdmwRailPage::Rotate)
            .as_deref(),
        Some("Preparing the edit session.")
    );
    assert_eq!(application.rail_page_refusal(CdmwRailPage::Select), None);
    let ready = json!({"event": "tool_groups", "protocol": cdmw_session::PROTOCOL, "session_id": "groups",
        "process_generation": 1, "groups": {}});
    let event = bridge.decode_host_event_for_test(ready);
    application.handle_cdmw_host_event(event);
    assert_eq!(application.rail_page_refusal(CdmwRailPage::Rotate), None);
}

#[test]
fn a_failed_draft_autosave_is_shown_until_a_save_succeeds() {
    // 2026-11-13: the draft saves after each change, off the change's own reply.
    let root = tempfile::tempdir().expect("temporary directory");
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "saves", 1, 0);
    let failed = json!({"event": "save_status", "protocol": cdmw_session::PROTOCOL, "session_id": "saves",
        "process_generation": 1, "error": "OSError: [WinError 206] The filename or extension is too long"});
    let event = bridge.decode_host_event_for_test(failed);
    assert!(matches!(&event, HostEvent::SaveStatus(error) if error.contains("too long")));
    let mut application = LabApplication::new(None, None);
    application.handle_cdmw_host_event(event);
    assert!(
        application.cdmw_state["geometry_layers"]["autosave_error"]
            .as_str()
            .unwrap_or("")
            .contains("too long")
    );
    let saved = json!({"event": "save_status", "protocol": cdmw_session::PROTOCOL, "session_id": "saves",
        "process_generation": 1, "error": ""});
    let event = bridge.decode_host_event_for_test(saved);
    application.handle_cdmw_host_event(event);
    assert_eq!(
        application.cdmw_state["geometry_layers"]["autosave_error"],
        json!("")
    );
}

#[test]
fn a_view_only_editor_waits_for_its_session_and_then_opens_it() {
    // P4 V4: the editor shows Browse's model first; open_session is the one line it acts on.
    let root = tempfile::tempdir().expect("temporary directory");
    let (input, route) = cdmw_session::PendingSessionInput::routed();
    let template = CdmwBridge::for_test(root.path().to_path_buf(), "view", 1, 0);
    let mut bridge = CdmwBridge::view_only(
        root.path().to_path_buf(),
        template.manifest().clone(),
        0,
        Vec::new(),
        Vec::new(),
        input,
    );
    assert!(bridge.is_view_only());
    let theme = json!({"event": "theme_update", "protocol": cdmw_session::PROTOCOL});
    assert!(matches!(
        bridge.decode_host_event_for_test(theme),
        HostEvent::Ignored
    ));
    let open = json!({"event": "open_session", "protocol": cdmw_session::PROTOCOL,
                      "manifest": "session/manifest.json", "keep_view": true});
    let event = bridge.decode_host_event_for_test(open.clone());
    assert!(matches!(&event, HostEvent::OpenSession(path, _) if path.ends_with("manifest.json")));
    let mut application = LabApplication::new(None, None);
    application.cdmw_bridge = Some(bridge);
    application.cdmw_hidden_parts.insert(2);
    application.handle_cdmw_host_event(event);
    // The editor is a pending helper again, its open_session queued, camera and parts kept.
    assert!(application.cdmw_bridge.is_none());
    let pending = application.cdmw_pending.as_ref().expect("pending again");
    assert_eq!(
        pending.poll().expect("one request"),
        Some(cdmw_session::PendingRequest::Open(
            std::path::PathBuf::from("session/manifest.json")
        ))
    );
    assert!(application.kept_camera.is_some());
    assert_eq!(
        application
            .kept_hidden_parts
            .as_ref()
            .map(|parts| parts.contains(&2)),
        Some(true)
    );
    drop(route);
}

/// CDMW's Shortcuts page lists the editor's commands from this file when no
/// editor runs. Set CDMW_WRITE_MESH_COMMANDS=1 to rewrite it after changing the keymap.
#[test]
fn the_committed_command_list_matches_the_editor_s_keymap() {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../../cdmw/resources/mesh_editor_commands.json");
    let expected = crate::cdmw_ui::keyboard::mesh_editor_commands_resource();
    let text = serde_json::to_string_pretty(&expected).expect("json") + "\n";
    if std::env::var("CDMW_WRITE_MESH_COMMANDS").as_deref() == Ok("1") {
        std::fs::write(&path, &text).expect("write the command list");
    }
    let committed: Value =
        serde_json::from_str(&std::fs::read_to_string(&path).expect("read the command list"))
            .expect("valid json");
    assert_eq!(
        committed, expected,
        "cdmw/resources/mesh_editor_commands.json is stale; rerun with CDMW_WRITE_MESH_COMMANDS=1"
    );
}

#[test]
fn a_texture_update_names_a_file_inside_the_session_and_waits_for_the_textures() {
    // Step 8: CDMW shows an edited texture live; the file must stay in the session folder.
    let root = tempfile::tempdir().expect("temporary directory");
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "textures", 1, 0);
    let sha = "ab".repeat(32);
    let message = |file: &str| {
        json!({"event": "texture_update", "protocol": cdmw_session::PROTOCOL, "session_id": "textures",
               "process_generation": 1, "source_sha256": sha.to_ascii_uppercase(), "file": file,
               "revision": 3})
    };
    let event = bridge.decode_host_event_for_test(message("texture_edits/base-3.dds"));
    let HostEvent::TextureUpdate {
        source_sha256,
        path,
        revision,
    } = event
    else {
        panic!("texture_update was not decoded");
    };
    assert_eq!(source_sha256, sha);
    assert_eq!(revision, 3);
    assert!(
        path.starts_with(root.path())
            || path.starts_with(std::fs::canonicalize(root.path()).unwrap())
    );
    for outside in ["../elsewhere.dds", "C:/elsewhere.dds", "/elsewhere.dds"] {
        assert!(
            matches!(
                bridge.decode_host_event_for_test(message(outside)),
                HostEvent::Fatal(_)
            ),
            "{outside} was accepted"
        );
    }
    // No renderer and no textures yet: the edit waits, latest per texture.
    let mut application = LabApplication::new(None, None);
    application.handle_cdmw_host_event(HostEvent::TextureUpdate {
        source_sha256: sha.clone(),
        path: root.path().join("one.dds"),
        revision: 1,
    });
    application.handle_cdmw_host_event(HostEvent::TextureUpdate {
        source_sha256: sha.clone(),
        path: root.path().join("two.dds"),
        revision: 2,
    });
    assert_eq!(
        application.cdmw_pending_texture_updates.get(&sha),
        Some(&(root.path().join("two.dds"), 2))
    );
}

#[test]
fn highlight_part_from_the_host_lights_a_part_without_selecting_it() -> TestResult {
    let root = tempfile::tempdir()?;
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "parts", 1, 0);
    let message = |index: Value| {
        json!({"event": "highlight_part", "protocol": cdmw_session::PROTOCOL, "session_id": "parts",
               "process_generation": 1, "index": index})
    };
    assert!(matches!(
        bridge.decode_host_event_for_test(message(json!(1))),
        HostEvent::HighlightPart(Some(1))
    ));
    assert!(matches!(
        bridge.decode_host_event_for_test(message(Value::Null)),
        HostEvent::HighlightPart(None)
    ));
    assert!(matches!(
        bridge.decode_host_event_for_test(message(json!("one"))),
        HostEvent::Fatal(_)
    ));
    let mut ui =
        HeadlessUi::new_integrated_cdmw(two_part_application()?, egui::vec2(1440.0, 980.0));
    ui.application.cdmw_bridge = Some(bridge);
    // Both parts are in the shown layer.
    ui.application.cdmw_state["geometry_layers"]["layers"][0]["submesh_indices"] = json!([0, 1]);
    ui.frame(Vec::new());
    assert!(ui.application.cdmw_part_hover_overlay.is_none());
    let selection = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .selection
        .clone();
    let parts_open = |ui: &HeadlessUi| {
        ui.application.egui_context.data_mut(|data| {
            data.get_temp::<bool>(egui::Id::new("cdmw_parts_panel_open"))
                .unwrap_or(false)
        })
    };
    let parts_were_open = parts_open(&ui);
    // The second part is lit as its row under the pointer would light it, with no
    // pointer in the editor at all.
    ui.application
        .handle_cdmw_host_event(HostEvent::HighlightPart(Some(1)));
    ui.frame(Vec::new());
    let (target, overlay) = ui
        .application
        .cdmw_part_hover_overlay
        .as_ref()
        .ok_or("host highlight")?;
    assert_eq!(target.part, 1);
    assert!(!overlay.positions.is_empty());
    let lit = overlay.positions.clone();
    // It stays over the frames that follow, and nothing is selected or opened.
    ui.frame(Vec::new());
    assert_eq!(
        ui.application
            .cdmw_part_hover_overlay
            .as_ref()
            .ok_or("still lit")?
            .1
            .positions,
        lit
    );
    assert_eq!(
        ui.application.mesh.as_ref().ok_or("mesh")?.selection,
        selection
    );
    assert_eq!(parts_open(&ui), parts_were_open);
    // Another part replaces it; a number past the parts and null both end it.
    ui.application
        .handle_cdmw_host_event(HostEvent::HighlightPart(Some(0)));
    ui.frame(Vec::new());
    assert_eq!(
        ui.application
            .cdmw_part_hover_overlay
            .as_ref()
            .ok_or("first part")?
            .0
            .part,
        0
    );
    ui.application
        .handle_cdmw_host_event(HostEvent::HighlightPart(Some(9)));
    ui.frame(Vec::new());
    assert!(ui.application.cdmw_part_hover_overlay.is_none());
    ui.application
        .handle_cdmw_host_event(HostEvent::HighlightPart(Some(1)));
    ui.frame(Vec::new());
    assert!(ui.application.cdmw_part_hover_overlay.is_some());
    ui.application
        .handle_cdmw_host_event(HostEvent::HighlightPart(None));
    ui.frame(Vec::new());
    assert!(ui.application.cdmw_part_hover_overlay.is_none());
    assert_eq!(
        ui.application.mesh.as_ref().ok_or("mesh")?.selection,
        selection
    );
    Ok(())
}

#[test]
fn direct_numpad_chords_work_for_commands_capture_and_palette() -> TestResult {
    assert_eq!(
        crate::shortcuts::numpad_egui_key(
            NumpadKey::Multiply,
            &winit::keyboard::Key::Character("*".into()),
        ),
        None
    );
    let mut ui = integrated_triangle()?;
    let root = tempfile::tempdir()?;
    let mut bridge = CdmwBridge::for_test(root.path().to_path_buf(), "numpad-mul", 1, 0);
    let messages = bridge.capture_messages_for_test();
    ui.application.cdmw_bridge = Some(bridge);

    let mul = crate::shortcuts::KeyChord::new(
        crate::shortcuts::ShortcutKey::Numpad(NumpadKey::Multiply),
        egui::Modifiers::NONE,
    );
    ui.application.shortcut_editor.open = true;
    ui.application.shortcut_editor.capture = Some((ShortcutAction::ToolScale, 0));
    ui.application.shortcut_direct_chords.push(mul);
    ui.frame(Vec::new());
    assert_eq!(ui.application.shortcut_editor.capture, None);
    assert_eq!(
        ui.application
            .shortcut_keymap
            .hint(ShortcutAction::ToolScale)
            .as_deref(),
        Some("NumMultiply")
    );
    ui.application.shortcut_editor.open = false;

    ui.application.shortcut_direct_chords.push(mul);
    ui.frame(Vec::new());
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Scale));

    let ctrl_mul = crate::shortcuts::KeyChord::new(
        crate::shortcuts::ShortcutKey::Numpad(NumpadKey::Multiply),
        CTRL,
    );
    crate::shortcuts::apply_app_command_chords(&serde_json::json!({
        "app_commands": {"command_palette": ["Ctrl+Shift+P", "Ctrl+NumMultiply"]}
    }));
    ui.application.shortcut_direct_chords.push(ctrl_mul);
    ui.frame(Vec::new());
    let sent = std::iter::from_fn(|| {
        messages
            .recv_timeout(std::time::Duration::from_secs(5))
            .ok()
    })
    .find(|message| message["event"] == "app_shortcut");
    crate::shortcuts::apply_app_command_chords(&serde_json::json!({
        "app_commands": {"command_palette": ["Ctrl+Shift+P"]}
    }));
    let sent = sent.expect("Ctrl+NumMultiply reached CDMW as command_palette");
    assert_eq!(sent["command"], "command_palette");
    Ok(())
}

#[test]
fn browsing_drains_queued_numpad_and_direct_shortcut_presses() -> TestResult {
    let mut ui = integrated_triangle()?;
    ui.application.set_cdmw_browsing(true);
    ui.application
        .shortcut_numpad_presses
        .push((egui::Key::Num1, NumpadKey::Digit(1)));
    ui.application
        .shortcut_direct_chords
        .push(crate::shortcuts::KeyChord::new(
            crate::shortcuts::ShortcutKey::Numpad(NumpadKey::Multiply),
            egui::Modifiers::NONE,
        ));
    ui.frame(Vec::new());
    assert!(ui.application.shortcut_numpad_presses.is_empty());
    assert!(ui.application.shortcut_direct_chords.is_empty());
    ui.application.set_cdmw_browsing(false);
    Ok(())
}

#[test]
fn selection_expand_shortcuts_wait_when_busy() -> TestResult {
    let mut ui = integrated_triangle()?;
    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 1,
        event: "command_result",
        label: "Move".to_owned(),
        origin: None,
    });
    for (pressed, modifiers) in [
        (egui::Key::L, egui::Modifiers::NONE),
        (egui::Key::Plus, CTRL),
        (egui::Key::Minus, CTRL),
    ] {
        ui.application.status.clear();
        if pressed != egui::Key::L {
            let numpad = if pressed == egui::Key::Plus {
                NumpadKey::Plus
            } else {
                NumpadKey::Minus
            };
            ui.application
                .shortcut_numpad_presses
                .push((pressed, numpad));
        }
        press(&mut ui, pressed, modifiers);
        assert_eq!(
            ui.application.status,
            "Wait for the edit to finish."
        );
    }
    Ok(())
}
