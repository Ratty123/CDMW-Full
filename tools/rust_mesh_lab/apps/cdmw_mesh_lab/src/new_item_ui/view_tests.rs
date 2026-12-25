use super::*;
use crate::new_item_ui::model::PROTOCOL;

fn control(id: &str, kind: &str, label: &str, props: Value) -> Node {
    Node {
        id: id.into(),
        revision: 1,
        kind: kind.into(),
        label: label.into(),
        enabled: true,
        props,
        ..Default::default()
    }
}

fn state(root: Node) -> State {
    serde_json::from_value(json!({"protocol":PROTOCOL,"session":"owned-headless-ui",
        "generation":1,"root":root,"theme":{"font_pixels":14,"language":"en"}}))
    .unwrap()
}

fn frame(
    context: &egui::Context,
    view: &mut PresentationView,
    state: &State,
    size: Vec2,
    events: Vec<egui::Event>,
) {
    let input = egui::RawInput {
        screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
        events,
        ..Default::default()
    };
    let mut output = context.run_ui(input, |ui| view.draw(ui, state));
    output.textures_delta.clear();
}

fn click(context: &egui::Context, view: &mut PresentationView, state: &State, point: egui::Pos2) {
    for pressed in [true, false] {
        frame(
            context,
            view,
            state,
            egui::vec2(960.0, 720.0),
            vec![
                egui::Event::PointerMoved(point),
                egui::Event::PointerButton {
                    pos: point,
                    button: egui::PointerButton::Primary,
                    pressed,
                    modifiers: egui::Modifiers::NONE,
                },
            ],
        );
    }
}

#[test]
fn host_font_and_button_colors_are_used_without_hover_expansion() {
    let context = egui::Context::default();
    for font in [11.0, 13.0, 22.0] {
        for dark in [false, true] {
            apply_theme(
                &context,
                &json!({"dark":dark,"font_pixels":font,
                "button":"#234567","button_hover":"#345678","button_pressed":"#123456",
                "border":"#456789","border_strong":"#789abc"}),
            );
            let style = context.style_of(if dark {
                egui::Theme::Dark
            } else {
                egui::Theme::Light
            });
            assert_eq!(style.text_styles[&TextStyle::Body].size, font as f32);
            assert_eq!(style.text_styles[&TextStyle::Button].size, font as f32);
            for (visuals, expected, border) in [
                (&style.visuals.widgets.inactive, "#234567", "#456789"),
                (&style.visuals.widgets.hovered, "#345678", "#789abc"),
                (&style.visuals.widgets.active, "#123456", "#789abc"),
                (&style.visuals.widgets.open, "#123456", "#789abc"),
            ] {
                assert_eq!(visuals.bg_fill, Color32::from_hex(expected).unwrap());
                assert_eq!(visuals.weak_bg_fill, visuals.bg_fill);
                assert_eq!(visuals.expansion, 0.0);
                assert_eq!(
                    visuals.bg_stroke,
                    egui::Stroke::new(1.0, Color32::from_hex(border).unwrap())
                );
            }
            let mut view = PresentationView::default();
            let state = state(control("button", "button", "Continue", json!({})));
            for _ in 0..3 {
                frame(
                    &context,
                    &mut view,
                    &state,
                    egui::vec2(960.0, 720.0),
                    vec![],
                );
            }
            let rect = view.rects[0].rect;
            frame(
                &context,
                &mut view,
                &state,
                egui::vec2(960.0, 720.0),
                vec![egui::Event::PointerMoved(egui::pos2(
                    rect[0] + 5.0,
                    rect[1] + 5.0,
                ))],
            );
            assert_eq!(view.rects[0].rect, rect);
        }
    }
}

#[test]
fn actual_egui_button_click_preserves_identity_and_disabled_state() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut state = state(control(
        "button",
        "button",
        "Build plan",
        json!({"primary":true}),
    ));
    apply_theme(&context, &state.theme);
    for _ in 0..3 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![],
        );
    }
    let rect = view
        .rects
        .iter()
        .find(|rect| rect.id == "button")
        .unwrap()
        .rect;
    let point = egui::pos2(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0);
    click(&context, &mut view, &state, point);
    assert_eq!(view.inputs.len(), 1);
    assert_eq!(
        (
            &*view.inputs[0].control,
            view.inputs[0].revision,
            view.inputs[0].action
        ),
        ("button", 1, "activate")
    );
    state.root.enabled = false;
    click(&context, &mut view, &state, point);
    assert!(view.inputs.is_empty());
}

#[test]
fn acknowledged_text_does_not_erase_newer_typing_and_external_edits_replace_it() {
    let mut view = PresentationView::default();
    assert_eq!(view.edit_text("name", 1, ""), "");
    view.edits.get_mut("name").unwrap().value = "ABC".into();
    view.acknowledge(&Input::new(
        &control("name", "text", "", json!({})),
        "text",
        json!("A"),
    ));
    assert_eq!(view.edit_text("name", 2, "A"), "ABC");
    // A selection/model metadata revision with identical authority is harmless.
    assert_eq!(view.edit_text("name", 3, "A"), "ABC");
    assert_eq!(
        view.edit_text("name", 4, "Externally changed"),
        "Externally changed"
    );
    view.reject_edits();
    assert!(view.edits.is_empty());
}

#[test]
fn a_cell_shows_the_number_the_host_put_back_once_its_last_key_is_answered() {
    let mut view = PresentationView::default();
    let table = control("grid", "table", "", json!({}));
    let typed = |text: &str| {
        Input::new(
            &table,
            "cell",
            json!({"path": [0], "column": 1, "text": text}),
        )
    };
    let key = typed("").edit_key();
    assert_eq!(view.edit_text(&key, 1, "15000"), "15000");
    view.edits.get_mut(&key).unwrap().value = String::new();
    assert!(!view.take_back_text(&key), "The host has not answered yet");
    view.acknowledge(&typed("150"));
    assert!(!view.take_back_text(&key), "An earlier key was answered");
    view.acknowledge(&typed(""));
    assert_eq!(view.edit_text(&key, 2, "15000"), "");
    assert!(view.take_back_text(&key));
    assert_eq!(view.edit_text(&key, 2, "15000"), "15000");
    view.edits.get_mut(&key).unwrap().value = "9".into();
    view.acknowledge(&typed("9"));
    assert_eq!(view.edit_text(&key, 3, "9"), "9");
    assert!(!view.take_back_text(&key));
}

#[test]
fn typing_into_a_clicked_field_survives_idle_frames_and_host_acknowledgements() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut state = state(control(
        "name",
        "text",
        "Name",
        json!({"text":"", "maximum":32767}),
    ));
    apply_theme(&context, &state.theme);
    for _ in 0..3 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![],
        );
    }
    let rect = view
        .rects
        .iter()
        .find(|rect| rect.id == "name")
        .unwrap()
        .rect;
    click(
        &context,
        &mut view,
        &state,
        egui::pos2(rect[0] + 30.0, rect[1] + rect[3] / 2.0),
    );
    let mut expected = String::new();
    for character in ["N", "a", "m", "e"] {
        expected.push_str(character);
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![egui::Event::Text(character.into())],
        );
        let input = view
            .inputs
            .iter()
            .find(|input| input.action == "text")
            .expect("Click then keyboard text must emit an edit");
        assert_eq!(input.value, json!(expected));
        view.acknowledge(&input.clone());
        state.root.revision += 1;
        state.root.props["text"] = json!(expected);
        for _ in 0..3 {
            frame(
                &context,
                &mut view,
                &state,
                egui::vec2(960.0, 720.0),
                vec![],
            );
        }
    }
}

#[test]
fn typing_keeps_focus_when_async_status_changes_the_field_layout() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut root = control("root", "column", "", json!({}));
    root.children
        .push(control("query", "text", "Find", json!({"text":""})));
    let mut state = state(root);
    apply_theme(&context, &state.theme);
    let size = egui::vec2(960.0, 720.0);
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    let rect = view
        .rects
        .iter()
        .find(|rect| rect.id == "query")
        .unwrap()
        .rect;
    click(
        &context,
        &mut view,
        &state,
        egui::pos2(rect[0] + 20.0, rect[1] + rect[3] / 2.0),
    );
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![egui::Event::Text("b".into())],
    );
    let input = view
        .inputs
        .iter()
        .find(|input| input.action == "text")
        .unwrap()
        .clone();
    view.acknowledge(&input);
    state.root.children[0].revision += 1;
    state.root.children[0].props["text"] = json!("b");
    state
        .root
        .children
        .insert(0, control("status", "label", "Searching…", json!({})));
    frame(&context, &mut view, &state, size, vec![]);
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![egui::Event::Text("lade".into())],
    );
    assert!(
        view.inputs.iter().any(|input| input.control == "query"
            && input.action == "text"
            && input.value == json!("blade")),
        "An asynchronous status update must not interrupt typing"
    );
}

#[test]
fn navigation_finishes_the_focused_field_before_hiding_its_page() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut root = control("root", "column", "", json!({}));
    root.children = vec![
        control(
            "steps",
            "steps",
            "",
            json!({"selected":1,"steps":[{"text":"Template"},{"text":"Identity"}]}),
        ),
        control("name", "text", "Name", json!({"text":""})),
    ];
    let state = state(root);
    apply_theme(&context, &state.theme);
    for _ in 0..3 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![],
        );
    }
    let rect = view
        .rects
        .iter()
        .find(|rect| rect.id == "name")
        .unwrap()
        .rect;
    click(
        &context,
        &mut view,
        &state,
        egui::pos2(rect[0] + 20.0, rect[1] + rect[3] / 2.0),
    );
    let rect = view
        .rects
        .iter()
        .find(|rect| rect.id == "steps")
        .unwrap()
        .rect;
    let point = egui::pos2(rect[0] + 20.0, rect[1] + rect[3] / 2.0);
    frame(
        &context,
        &mut view,
        &state,
        egui::vec2(960.0, 720.0),
        vec![
            egui::Event::PointerMoved(point),
            egui::Event::PointerButton {
                pos: point,
                button: egui::PointerButton::Primary,
                pressed: true,
                modifiers: egui::Modifiers::NONE,
            },
            egui::Event::PointerButton {
                pos: point,
                button: egui::PointerButton::Primary,
                pressed: false,
                modifiers: egui::Modifiers::NONE,
            },
        ],
    );
    assert_eq!(
        view.inputs
            .iter()
            .map(|input| input.action)
            .collect::<Vec<_>>(),
        vec!["finish_edit", "tab"]
    );
    assert_eq!(view.inputs[0].control, "name");
    assert_eq!(view.inputs[1].value, json!(0));
}

#[test]
fn footer_stays_visible_and_grid_preserves_columns_at_small_and_large_sizes() {
    let mut grid = control("grid", "grid", "", json!({}));
    for row in 0..30 {
        for column in 0..3 {
            let mut value = control(
                &format!("field-{row}-{column}"),
                "number",
                "Position",
                json!({"value":0,"minimum":-100,"maximum":100}),
            );
            value.cell = Some([row, column, 1, 1]);
            grid.children.push(value);
        }
    }
    let mut root = control("workspace", "workspace", "", json!({}));
    grid.slot = "body".into();
    let mut back = control("back", "button", "Back", json!({}));
    back.slot = "back".into();
    let mut next = control("next", "button", "Continue", json!({"primary":true}));
    next.slot = "next".into();
    root.children = vec![grid, back, next];
    let state = state(root);
    for size in [egui::vec2(720.0, 480.0), egui::vec2(1440.0, 960.0)] {
        let context = egui::Context::default();
        let mut view = PresentationView::default();
        apply_theme(&context, &state.theme);
        for _ in 0..3 {
            frame(&context, &mut view, &state, size, vec![]);
        }
        for id in ["back", "next"] {
            let rect = view.rects.iter().find(|rect| rect.id == id).unwrap().rect;
            assert!(
                rect[1] > size.y - 80.0 && rect[1] + rect[3] <= size.y,
                "{id}: {rect:?}, {size:?}"
            );
        }
        let xs: Vec<_> = (0..3)
            .map(|column| {
                view.rects
                    .iter()
                    .find(|rect| rect.id == format!("field-0-{column}"))
                    .unwrap()
                    .rect[0]
            })
            .collect();
        assert!(xs[1] > xs[0] + 100.0 && xs[2] > xs[1] + 100.0, "{xs:?}");
        assert!(view.errors.is_empty());
    }
}

#[test]
fn model_validation_and_revision_lookup_reach_embedded_controls() {
    let mut root = control(
        "tabs",
        "tabs",
        "",
        json!({"corners":[control("corner","button","Library",json!({}))]}),
    );
    assert_eq!(root.find_revision("corner"), Some(1));
    let mut nested = control("leaf", "button", "", json!({}));
    for _ in 0..65 {
        let mut parent = control("", "column", "", json!({}));
        parent.children.push(nested);
        nested = parent;
    }
    root.props["corners"] = json!([nested]);
    assert!(state(root).validate("owned-headless-ui").is_err());
}

#[cfg(windows)]
#[test]
fn windows_ui_fonts_cover_latin_cyrillic_and_cjk_item_names() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let state = state(control(
        "name",
        "text",
        "Name",
        json!({"text":"刀剣 中文 한국어 Кириллица Ö"}),
    ));
    apply_theme(&context, &state.theme);
    frame(
        &context,
        &mut view,
        &state,
        egui::vec2(960.0, 720.0),
        vec![],
    );
    assert!(context.fonts_mut(|fonts| {
        fonts.has_glyphs(&FontId::proportional(14.0), "刀剣中文한국어КириллицаÖ")
    }));
}

#[test]
fn confirmation_enter_uses_its_original_default_and_escape_closes_only_top_dialog() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut state = state(control("workspace", "column", "", json!({})));
    let mut dialog = control("confirmation", "dialog", "Apply owned fixture?", json!({}));
    dialog.children = vec![
        control("yes", "button", "Yes", json!({})),
        control("no", "button", "No", json!({"default":true})),
    ];
    state.dialogs.push(dialog);
    apply_theme(&context, &state.theme);
    for _ in 0..3 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![],
        );
    }
    let event = |key| egui::Event::Key {
        key,
        physical_key: None,
        pressed: true,
        repeat: false,
        modifiers: egui::Modifiers::NONE,
    };
    frame(
        &context,
        &mut view,
        &state,
        egui::vec2(960.0, 720.0),
        vec![event(egui::Key::Enter)],
    );
    assert_eq!(view.inputs.len(), 1);
    assert_eq!(view.inputs[0].control, "no");
    assert_eq!(view.inputs[0].action, "activate");
    frame(
        &context,
        &mut view,
        &state,
        egui::vec2(960.0, 720.0),
        vec![event(egui::Key::Escape)],
    );
    assert_eq!(view.inputs.len(), 1);
    assert_eq!(view.inputs[0].control, "confirmation");
    assert_eq!(view.inputs[0].action, "close_dialog");
}

#[test]
fn table_pointer_selection_and_keyboard_navigation_reach_the_original_view() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let state = state(control(
        "items",
        "table",
        "",
        json!({
        "columns":[{"index":0,"width":240}],"total":2,"offset":0,
        "rows":[{"path":[0],"cells":[{"text":"First","enabled":true,"selectable":true}]},
                {"path":[1],"cells":[{"text":"Second","enabled":true,"selectable":true}]}]}),
    ));
    apply_theme(&context, &state.theme);
    for _ in 0..3 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![],
        );
    }
    click(&context, &mut view, &state, egui::pos2(100.0, 15.0));
    assert!(
        view.inputs
            .iter()
            .any(|input| input.action == "select" && input.value["path"] == json!([0]))
    );
    frame(
        &context,
        &mut view,
        &state,
        egui::vec2(960.0, 720.0),
        vec![egui::Event::Key {
            key: egui::Key::ArrowDown,
            physical_key: None,
            pressed: true,
            repeat: false,
            modifiers: egui::Modifiers::NONE,
        }],
    );
    assert!(
        view.inputs
            .iter()
            .any(|input| input.action == "key" && input.value["key"] == "Down")
    );
}

#[test]
fn checkable_table_names_select_rename_and_keep_visibility_independent() {
    for (editable, enabled) in [(true, true), (false, true), (true, false)] {
        let context = egui::Context::default();
        let mut view = PresentationView::default();
        let state = state(control(
            "layers",
            "table",
            "",
            json!({
                "columns":[{"index":0,"width":240}],"total":2,"offset":0,
                "rows":[{"path":[0],"cells":[{"text":"First","check":2,
                         "editable":editable,"enabled":enabled,"selectable":true,"selected":true}]},
                        {"path":[1],"cells":[{"text":"Second","check":2,
                         "editable":editable,"enabled":enabled,"selectable":true,"selected":false}]}]
            }),
        ));
        apply_theme(&context, &state.theme);
        let size = egui::vec2(960.0, 720.0);
        for _ in 0..3 {
            frame(&context, &mut view, &state, size, vec![]);
        }
        let output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
                ..Default::default()
            },
            |ui| view.draw(ui, &state),
        );
        let text = output
            .shapes
            .iter()
            .find_map(|shape| match &shape.shape {
                egui::epaint::Shape::Text(text) if text.galley.job.text == "Second" => Some(text),
                _ => None,
            })
            .expect("the layer name remains visible beside its checkbox");
        let y = text.pos.y + text.galley.size().y / 2.0;
        click(
            &context,
            &mut view,
            &state,
            egui::pos2(text.pos.x + 80.0, y),
        );
        if enabled {
            assert!(
                view.inputs
                    .iter()
                    .any(|input| input.action == "select" && input.value["path"] == json!([1]))
            );
            assert!(!view.inputs.iter().any(|input| input.action == "check_cell"));
        } else {
            assert!(view.inputs.is_empty());
        }
        if editable {
            frame(
                &context,
                &mut view,
                &state,
                size,
                vec![egui::Event::Text(" renamed".into())],
            );
            if enabled {
                assert!(view.inputs.iter().any(|input| {
                    input.action == "cell"
                        && input.value["path"] == json!([1])
                        && input.value["text"]
                            .as_str()
                            .unwrap_or("")
                            .contains("renamed")
                }));
            } else {
                assert!(view.inputs.is_empty());
            }
        }
        click(&context, &mut view, &state, egui::pos2(16.0, y));
        if enabled {
            assert!(view.inputs.iter().any(|input| input.action == "check_cell"
                && input.value["path"] == json!([1])
                && input.value["check"] == 0));
            assert!(!view.inputs.iter().any(|input| input.action == "select"));
        } else {
            assert!(view.inputs.is_empty());
        }
    }
}

#[test]
fn template_selection_can_transfer_focus_to_search_without_deadlocking() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let state = template_results_state(900, 0, false);
    apply_theme(&context, &state.theme);
    let size = egui::vec2(960.0, 720.0);
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    let rect = view
        .rects
        .iter()
        .find(|rect| rect.id == "matches")
        .unwrap()
        .rect;
    let row = egui::pos2(rect[0] + 100.0, rect[1] + 40.0);
    click(&context, &mut view, &state, row);
    assert!(view.inputs.iter().any(|input| input.action == "select"));
    frame(&context, &mut view, &state, size, vec![]);
    let focus = view.table_focus["matches"];
    assert!(context.memory(|memory| memory.has_focus(focus)));

    // Pressing Find transfers focus before the table is drawn. Reading input
    // inside the table's memory transaction used to deadlock this frame.
    let rect = view
        .rects
        .iter()
        .find(|rect| rect.id == "find")
        .unwrap()
        .rect;
    click(
        &context,
        &mut view,
        &state,
        egui::pos2(rect[0] + 50.0, rect[1] + rect[3] / 2.0),
    );
    assert!(!context.memory(|memory| memory.has_focus(focus)));
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![egui::Event::Text("Dragon".into())],
    );
    assert!(
        view.inputs.iter().any(|input| input.control == "find"
            && input.action == "text"
            && input.value == "Dragon")
    );
    click(&context, &mut view, &state, row);
    assert!(view.inputs.iter().any(|input| input.action == "select"));
}

#[test]
fn persistent_model_split_uses_user_sizes_instead_of_native_default() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut split = control(
        "model",
        "split",
        "",
        json!({"horizontal": true,
        "sizes": [1000, 280], "indices": [0, 1], "user_sized": true}),
    );
    split.name = "new_item_model_workspace_splitter".into();
    split.children = vec![
        control("preview", "viewport", "", json!({})),
        control("inspector", "label", "Inspector", json!({})),
    ];
    let state = state(split);
    for _ in 0..3 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(1440.0, 960.0),
            vec![],
        );
    }
    assert_eq!(view.split_sizes["model"].1, vec![1000.0, 280.0]);
}

#[test]
fn persistent_dialog_drag_restores_in_a_fresh_presentation() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut state = state(control("root", "label", "Workspace", json!({})));
    let mut dialog = control(
        "dialog",
        "dialog",
        "Preview options",
        json!({"saved_rect": [90, 70, 460, 260]}),
    );
    dialog.children = vec![control("body", "viewport", "", json!({}))];
    state.dialogs.push(dialog);
    let size = egui::vec2(1280.0, 960.0);
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    let before = view.dialog_rects["dialog"];
    assert!((before.left() - 90.0).abs() <= 1.0);
    let start = before.left_top() + egui::vec2(170.0, 12.0);
    let end = start + egui::vec2(80.0, 55.0);
    let button = |pos, pressed| egui::Event::PointerButton {
        pos,
        button: egui::PointerButton::Primary,
        pressed,
        modifiers: egui::Modifiers::NONE,
    };
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![egui::Event::PointerMoved(start)],
    );
    frame(&context, &mut view, &state, size, vec![button(start, true)]);
    let mut saved = None;
    for events in [
        vec![egui::Event::PointerMoved(end)],
        vec![button(end, false)],
        vec![],
    ] {
        frame(&context, &mut view, &state, size, events);
        if let Some(input) = view
            .inputs
            .iter()
            .find(|input| input.action == "resize_dialog")
        {
            saved = Some(input.value.clone());
        }
    }
    let saved = saved.expect("moving the native dialog publishes its bounds");
    assert!(saved[0].as_f64().unwrap() > 140.0, "{saved}");
    state.dialogs[0].props["saved_rect"] = saved.clone();
    let reopened = egui::Context::default();
    let mut view = PresentationView::default();
    for _ in 0..3 {
        frame(&reopened, &mut view, &state, size, vec![]);
    }
    let after = view.dialog_rects["dialog"];
    assert!((after.left() - saved[0].as_f64().unwrap() as f32).abs() <= 1.0);
    assert!((after.top() - saved[1].as_f64().unwrap() as f32).abs() <= 1.0);
    assert!(
        (after.width() - before.width()).abs() <= 2.0,
        "before={before:?}, after={after:?}, saved={saved}"
    );
    assert!(
        (after.height() - before.height()).abs() <= 2.0,
        "before={before:?}, after={after:?}, saved={saved}"
    );
}

#[test]
fn reopened_effect_library_recovers_zero_size_without_resetting_dragged_panes() {
    let mut split = control(
        "effects-split",
        "split",
        "",
        json!({
        "horizontal":true,"sizes":[0,900],"indices":[0,1]}),
    );
    split.children = vec![
        control("library", "viewport", "", json!({})),
        control("effect-view", "viewport", "", json!({})),
    ];
    let mut state = state(split);
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    apply_theme(&context, &state.theme);
    let size = egui::vec2(1440.0, 900.0);
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    assert!(view.portals[0].rect[2] > 300.0, "{:?}", view.portals);
    view.split_sizes
        .insert("effects-split".into(), (1, vec![350.0, 1000.0]));
    let library = state.root.children.remove(0);
    state.root.props["indices"] = json!([1]);
    state.root.props["sizes"] = json!([0, 900]);
    frame(&context, &mut view, &state, size, vec![]);
    state.root.children.insert(0, library);
    state.root.props["indices"] = json!([0, 1]);
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    let width = view.portals[0].rect[2];
    assert!(
        width > 300.0 && width < 450.0,
        "dragged ratio was lost: {width}"
    );
}

#[test]
fn checked_and_empty_cells_keep_editors_aligned_with_their_column() {
    let mut table = control(
        "emitters",
        "table",
        "",
        json!({"headers":true,"total":2,
        "columns":[{"index":0,"text":"Use","width":60},
                   {"index":1,"text":"Property","width":200},
                   {"index":2,"text":"Value","width":180}]}),
    );
    table.props["rows"] = json!((0..2).map(|row| json!({"path":[row],"cells":[
        if row == 0 {json!({"text":"","check":0,"enabled":true})} else {json!({"text":"","enabled":false})},
        {"text":"Spawn maximum","enabled":true},
        {"control":control(&format!("value-{row}"),"number","",json!({"value":8,"minimum":0,"maximum":10000}))}
    ]})).collect::<Vec<_>>());
    let state = state(table);
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    apply_theme(&context, &state.theme);
    for _ in 0..3 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![],
        );
    }
    let first = view.rects.iter().find(|item| item.id == "value-0").unwrap();
    let second = view.rects.iter().find(|item| item.id == "value-1").unwrap();
    assert!(
        (first.rect[0] - second.rect[0]).abs() < 1.0,
        "{first:?} {second:?}"
    );
}

#[test]
fn column_drag_keeps_the_full_distance_on_release_and_after_row_updates() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut state = state(control(
        "table",
        "table",
        "",
        json!({
            "headers": true, "sortable": true, "columns": [
                {"index":0,"width":100,"text":"Internal name","resizable":true},
                {"index":1,"width":100,"text":"Name","resizable":true}],
            "total":1,"rows":[{"path":[0],"cells":[
                {"control":control("first-column", "progress", "", json!({"value":50}))}, {"text":"Name"}]}]
        }),
    ));
    apply_theme(&context, &state.theme);
    let size = egui::vec2(960.0, 720.0);
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    let column = view
        .rects
        .iter()
        .find(|item| item.id == "first-column")
        .unwrap();
    let initial_width = column.rect[2];
    let edge = column.rect[0] + initial_width;
    for (x, pressed) in [
        (edge, Some(true)),
        (edge + 40.0, None),
        (edge + 80.0, None),
        (edge + 80.0, Some(false)),
    ] {
        let point = egui::pos2(x, 13.0);
        let mut events = vec![egui::Event::PointerMoved(point)];
        if let Some(pressed) = pressed {
            events.push(egui::Event::PointerButton {
                pos: point,
                button: egui::PointerButton::Primary,
                pressed,
                modifiers: egui::Modifiers::NONE,
            });
        }
        frame(&context, &mut view, &state, size, events);
    }
    let resize = view
        .inputs
        .iter()
        .find(|input| input.action == "resize_column")
        .expect("header drag");
    assert_eq!(resize.value["column"], 0);
    assert_eq!(resize.value["width"], (initial_width + 80.0).round() as u64);
    state.root.revision += 1;
    state.root.props["columns"][0]["width"] = resize.value["width"].clone();
    frame(&context, &mut view, &state, size, vec![]);
    assert_eq!(
        view.column_widths[&("table".into(), 0)],
        initial_width + 80.0
    );

    // Windows can deliver the final move and release before the next paint.
    let start = egui::pos2(edge + 80.0, 13.0);
    let end = egui::pos2(edge + 140.0, 13.0);
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![
            egui::Event::PointerMoved(start),
            egui::Event::PointerButton {
                pos: start,
                button: egui::PointerButton::Primary,
                pressed: true,
                modifiers: egui::Modifiers::NONE,
            },
        ],
    );
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![
            egui::Event::PointerMoved(end),
            egui::Event::PointerButton {
                pos: end,
                button: egui::PointerButton::Primary,
                pressed: false,
                modifiers: egui::Modifiers::NONE,
            },
        ],
    );
    let resize = view
        .inputs
        .iter()
        .find(|input| input.action == "resize_column")
        .expect("coalesced header drag");
    assert_eq!(
        resize.value["width"],
        (initial_width + 140.0).round() as u64
    );

    frame(&context, &mut view, &state, size, vec![]);
    let start = egui::pos2(edge + 140.0, 13.0);
    let end = egui::pos2(edge + 60.0, 13.0);
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![
            egui::Event::PointerMoved(start),
            egui::Event::PointerButton {
                pos: start,
                button: egui::PointerButton::Primary,
                pressed: true,
                modifiers: egui::Modifiers::NONE,
            },
            egui::Event::PointerMoved(end),
        ],
    );
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![egui::Event::PointerButton {
            pos: end,
            button: egui::PointerButton::Primary,
            pressed: false,
            modifiers: egui::Modifiers::NONE,
        }],
    );
    let resize = view
        .inputs
        .iter()
        .find(|input| input.action == "resize_column")
        .expect("press and first move in one frame");
    assert_eq!(resize.value["width"], (initial_width + 60.0).round() as u64);

    frame(&context, &mut view, &state, size, vec![]);
    let start = egui::pos2(edge + 60.0, 13.0);
    let end = egui::pos2(edge + 100.0, 13.0);
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![
            egui::Event::PointerMoved(start),
            egui::Event::PointerButton {
                pos: start,
                button: egui::PointerButton::Primary,
                pressed: true,
                modifiers: egui::Modifiers::NONE,
            },
            egui::Event::PointerMoved(end),
            egui::Event::PointerButton {
                pos: end,
                button: egui::PointerButton::Primary,
                pressed: false,
                modifiers: egui::Modifiers::NONE,
            },
        ],
    );
    assert_eq!(view.inputs.len(), 1);
    assert_eq!(view.inputs[0].action, "resize_column");
    assert_eq!(
        view.inputs[0].value["width"],
        (initial_width + 100.0).round() as u64
    );

    state.root.enabled = false;
    frame(&context, &mut view, &state, size, vec![]);
    let start = egui::pos2(edge + 100.0, 13.0);
    let end = egui::pos2(edge + 20.0, 13.0);
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![
            egui::Event::PointerMoved(start),
            egui::Event::PointerButton {
                pos: start,
                button: egui::PointerButton::Primary,
                pressed: true,
                modifiers: egui::Modifiers::NONE,
            },
            egui::Event::PointerMoved(end),
            egui::Event::PointerButton {
                pos: end,
                button: egui::PointerButton::Primary,
                pressed: false,
                modifiers: egui::Modifiers::NONE,
            },
        ],
    );
    assert!(view.inputs.is_empty());
    assert_eq!(
        view.column_widths[&("table".into(), 0)],
        initial_width + 100.0
    );
}

#[test]
fn table_headers_and_rows_align_left_and_stretch_columns_leave_room_for_editors() {
    for font in [14.0, 22.0] {
        for width in [520.0, 1100.0] {
            for (heading, value) in [
                ("Money item", "Money_Copper"),
                ("Inherent bonus", "BuffLevel_HPRegen"),
            ] {
                let context = egui::Context::default();
                let mut view = PresentationView::default();
                let mut state = state(control(
                    "table",
                    "table",
                    "",
                    json!({
                        "headers":true,"row_headers":true,"total":2,"grow_y":true,
                        "columns":[{"index":0,"text":heading,"width":2400,"stretch":true},
                                   {"index":1,"text":"Parameter level","width":100}],
                        "rows":[{"path":[0],"label":"1","cells":[{"text":value},
                                 {"text":"98765","editable":true,"enabled":true}]},
                                {"path":[1],"label":"2","cells":[{"text":"Another item"},
                                 {"control":control("last-editor","number","",json!({"value":99}))}]}]
                    }),
                ));
                state.theme["font_pixels"] = json!(font);
                apply_theme(&context, &state.theme);
                let size = egui::vec2(width, 600.0);
                for _ in 0..3 {
                    frame(&context, &mut view, &state, size, vec![]);
                }
                let output = context.run_ui(
                    egui::RawInput {
                        screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
                        ..Default::default()
                    },
                    |ui| view.draw(ui, &state),
                );
                let texts: Vec<_> = output
                    .shapes
                    .iter()
                    .filter_map(|shape| match &shape.shape {
                        egui::epaint::Shape::Text(text) => Some(text),
                        _ => None,
                    })
                    .collect();
                let heading_text = texts
                    .iter()
                    .find(|text| text.galley.job.text == heading)
                    .expect("full heading");
                let value_text = texts
                    .iter()
                    .find(|text| text.galley.job.text == value)
                    .expect("full name");
                assert!(
                    (value_text.pos.x - heading_text.pos.x).abs() <= 1.0,
                    "header={} row={} width={width} font={font}",
                    heading_text.pos.x,
                    value_text.pos.x
                );
                assert!(
                    value_text.pos.x < 60.0,
                    "row must start at the left of its column"
                );
                let field = texts
                    .iter()
                    .find(|text| text.galley.job.text == "98765")
                    .expect("editable price");
                assert!(field.pos.x + field.galley.size().x < width);
                let editor = view
                    .rects
                    .iter()
                    .find(|item| item.id == "last-editor")
                    .unwrap();
                assert!(editor.rect[0] + editor.rect[2] <= width, "{editor:?}");
            }
        }
    }
}

#[test]
fn the_cells_of_a_tree_stand_under_their_headings_and_its_arrow_opens_a_row() {
    let row = |path: Value, name: &str, winner: &str| json!({"path":path,"cells":[{"text":name},{"text":winner}]});
    let mut parent = row(json!([0]), "armor.pac", "Knight Armor");
    parent["children"] = json!(true);
    parent["expanded"] = json!(true);
    parent["nested"] = json!({"total":1,"rows":[row(json!([0, 0]), "submesh", "Grey Wolf")]});
    let state = state(control(
        "files",
        "table",
        "",
        json!({
            "headers":true,"tree":true,"total":1,"grow_y":true,
            "columns":[{"index":0,"text":"Game file","width":300,"stretch":true},
                       {"index":1,"text":"Mod that wins","width":160}],
            "rows":[parent]
        }),
    ));
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    apply_theme(&context, &state.theme);
    let size = egui::vec2(700.0, 400.0);
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    let output = context.run_ui(
        egui::RawInput {
            screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
            ..Default::default()
        },
        |ui| view.draw(ui, &state),
    );
    let place = |wanted: &str| {
        output
            .shapes
            .iter()
            .find_map(|shape| match &shape.shape {
                egui::epaint::Shape::Text(text) if text.galley.job.text == wanted => Some(text.pos),
                _ => None,
            })
            .unwrap_or_else(|| panic!("{wanted} is not shown"))
    };
    let heading = place("Mod that wins").x;
    assert!((place("Knight Armor").x - heading).abs() <= 1.0);
    assert!((place("Grey Wolf").x - heading).abs() <= 1.0);
    assert!(place("submesh").x > place("armor.pac").x + 8.0);

    let arrow = egui::pos2(place("Game file").x + 4.0, place("armor.pac").y + 6.0);
    view.inputs.clear();
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![egui::Event::PointerMoved(arrow)],
    );
    for pressed in [true, false] {
        frame(
            &context,
            &mut view,
            &state,
            size,
            vec![egui::Event::PointerButton {
                pos: arrow,
                button: egui::PointerButton::Primary,
                pressed,
                modifiers: egui::Modifiers::NONE,
            }],
        );
    }
    assert!(
        view.inputs
            .iter()
            .any(|input| input.action == "expand"
                && input.value == json!({"path":[0],"expanded":false})),
        "{:?}",
        view.inputs
            .iter()
            .map(|input| &input.action)
            .collect::<Vec<_>>()
    );
}

#[test]
fn content_columns_keep_effect_headings_and_values_readable() {
    for (width, font) in [(560.0, 14.0), (820.0, 22.0)] {
        let context = egui::Context::default();
        let mut view = PresentationView::default();
        let mut state = state(control(
            "effects",
            "table",
            "",
            json!({
                "headers":true,"sortable":true,"sort_column":0,"total":1,
                "columns":[{"index":0,"text":"Category","width":1000,"size_to_contents":true},
                           {"index":1,"text":"Effect","width":2400,"stretch":true},
                           {"index":2,"text":"Type","width":1000,"size_to_contents":true},
                           {"index":3,"text":"Size","width":1000,"size_to_contents":true}],
                "rows":[{"path":[0],"cells":[{"text":"Lightning"},{"text":"Cast 1 · Lightning"},
                        {"text":"Unknown"},{"text":"31×41.5×3"}]}]
            }),
        ));
        state.theme["font_pixels"] = json!(font);
        apply_theme(&context, &state.theme);
        let size = egui::vec2(width, 600.0);
        for _ in 0..3 {
            frame(&context, &mut view, &state, size, vec![]);
        }
        let output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
                ..Default::default()
            },
            |ui| view.draw(ui, &state),
        );
        for expected in [
            "Category ▴",
            "Lightning",
            "Effect",
            "Cast 1 · Lightning",
            "Type",
            "Unknown",
            "Size",
            "31×41.5×3",
        ] {
            let (clip, text) = output
                .shapes
                .iter()
                .find_map(|shape| match &shape.shape {
                    egui::epaint::Shape::Text(text) if text.galley.job.text == expected => {
                        Some((shape.clip_rect, text))
                    }
                    _ => None,
                })
                .unwrap_or_else(|| panic!("missing {expected}"));
            assert!(!text.galley.elided, "{expected} is truncated at {width}px");
            assert!(
                text.pos.x + text.galley.size().x <= clip.right() + 1.0,
                "{expected} is clipped"
            );
        }
    }
}

#[test]
fn independent_item_columns_keep_ids_and_status_readable() {
    for (width, font) in [(560.0, 14.0), (820.0, 22.0), (1024.0, 28.0)] {
        let context = egui::Context::default();
        let mut view = PresentationView::default();
        let mut table = control(
            "packages",
            "table",
            "",
            json!({
                "headers":true,"sortable":true,"sort_column":0,"total":1,
                "columns":[{"index":0,"text":"Item","width":240,"resizable":true},
                           {"index":1,"text":"Game ID","width":50,"resizable":true},
                           {"index":2,"text":"Status","width":600,"resizable":true}],
                "rows":[{"path":[0],"cells":[{"text":"Starfall Bastion Plate"},
                        {"text":"1990001"},{"text":"Removed / reserved"}]}]
            }),
        );
        table.name = "independent_item_packages".into();
        let mut state = state(table);
        state.theme["font_pixels"] = json!(font);
        apply_theme(&context, &state.theme);
        let size = egui::vec2(width, 600.0);
        for _ in 0..3 {
            frame(&context, &mut view, &state, size, vec![]);
        }
        let output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
                ..Default::default()
            },
            |ui| view.draw(ui, &state),
        );
        for expected in [
            "Item ▴",
            "Game ID",
            "Status",
            "1990001",
            "Removed / reserved",
        ] {
            let (clip, text) = output
                .shapes
                .iter()
                .find_map(|shape| match &shape.shape {
                    egui::epaint::Shape::Text(text) if text.galley.job.text == expected => {
                        Some((shape.clip_rect, text))
                    }
                    _ => None,
                })
                .unwrap_or_else(|| panic!("missing {expected}"));
            assert!(
                !text.galley.elided,
                "{expected} is truncated at {width}/{font}"
            );
            assert!(
                text.pos.x + text.galley.size().x <= clip.right() + 1.0,
                "{expected} is clipped at {width}/{font}"
            );
        }
        assert!(view.errors.is_empty());
    }
}

#[test]
fn compact_choice_popup_fits_category_names_and_preserves_selection() {
    for font in [14.0, 22.0] {
        for width in [320.0, 960.0] {
            let context = egui::Context::default();
            let mut root = control("filters", "row", "", json!({}));
            let options: Vec<_> = [
                "All",
                "Explosion",
                "Projectile",
                "Distortion",
                "Environment",
                "Fire",
                "Smoke",
                "Dust",
                "Water",
                "Blood",
                "Debris",
                "Beam",
                "Decal",
                "Portal",
                "Dark",
                "Wildlife",
                "Impact",
                "Other",
            ]
            .iter()
            .enumerate()
            .map(|(index, label)| json!({"index":index,"text":label}))
            .collect();
            root.children = vec![
                control(
                    "category",
                    "choice",
                    "",
                    json!({"text":"All", "selected":0,"options":options}),
                ),
                control("search", "text", "", json!({"grow_x":true})),
            ];
            let mut state = state(root);
            state.theme["font_pixels"] = json!(font);
            apply_theme(&context, &state.theme);
            let mut view = PresentationView::default();
            let size = egui::vec2(width, 720.0);
            for _ in 0..4 {
                frame(&context, &mut view, &state, size, vec![]);
            }
            let field = view
                .rects
                .iter()
                .find(|rect| rect.id == "category")
                .unwrap()
                .rect;
            let point = egui::pos2(field[0] + 20.0, field[1] + field[3] / 2.0);
            for pressed in [true, false] {
                frame(
                    &context,
                    &mut view,
                    &state,
                    size,
                    vec![
                        egui::Event::PointerMoved(point),
                        egui::Event::PointerButton {
                            pos: point,
                            button: egui::PointerButton::Primary,
                            pressed,
                            modifiers: egui::Modifiers::NONE,
                        },
                    ],
                );
            }
            for _ in 0..4 {
                frame(&context, &mut view, &state, size, vec![]);
            }
            let output = context.run_ui(
                egui::RawInput {
                    screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
                    ..Default::default()
                },
                |ui| view.draw(ui, &state),
            );
            let mut select = None;
            for expected in ["Explosion", "Projectile", "Distortion", "Environment"] {
                let (clip, text) = output
                    .shapes
                    .iter()
                    .find_map(|shape| match &shape.shape {
                        egui::epaint::Shape::Text(text) if text.galley.job.text == expected => {
                            Some((shape.clip_rect, text))
                        }
                        _ => None,
                    })
                    .unwrap_or_else(|| panic!("missing {expected}"));
                assert!(
                    !text.galley.elided,
                    "{expected} is truncated at width={width}, font={font}"
                );
                assert!(
                    text.pos.x + text.galley.size().x <= clip.right() + 1.0,
                    "{expected} is clipped at width={width}, font={font}"
                );
                if expected == "Explosion" {
                    select = Some(text.pos + text.galley.size() / 2.0);
                }
            }
            let point = select.unwrap();
            for pressed in [true, false] {
                frame(
                    &context,
                    &mut view,
                    &state,
                    size,
                    vec![
                        egui::Event::PointerMoved(point),
                        egui::Event::PointerButton {
                            pos: point,
                            button: egui::PointerButton::Primary,
                            pressed,
                            modifiers: egui::Modifiers::NONE,
                        },
                    ],
                );
            }
            assert!(view.inputs.iter().any(|input| input.control == "category"
                && input.action == "choose"
                && input.value == 1));
        }
    }
}

#[test]
fn editable_choice_uses_one_row_and_preserves_typing_and_selection() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let state = state(control(
        "part",
        "choice",
        "",
        json!({"editable":true,"text":"Blade",
        "selected":0,"options":[{"index":0,"text":"Blade"},{"index":1,"text":"Handle"}]}),
    ));
    apply_theme(&context, &state.theme);
    let size = egui::vec2(960.0, 720.0);
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    assert_eq!(view.rects.len(), 2);
    let field = view.rects[0].rect;
    let arrow = view.rects[1].rect;
    assert!((field[1] - arrow[1]).abs() < 2.0);
    assert!(field[0] + field[2] <= arrow[0]);
    click(
        &context,
        &mut view,
        &state,
        egui::pos2(field[0] + 20.0, field[1] + 10.0),
    );
    frame(
        &context,
        &mut view,
        &state,
        size,
        vec![egui::Event::Text("Custom".into())],
    );
    assert!(view.inputs.iter().any(|input| input.action == "text" && input.value.as_str().unwrap().contains("Custom")));
    click(
        &context,
        &mut view,
        &state,
        egui::pos2(arrow[0] + 10.0, arrow[1] + 10.0),
    );
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    let popup = context
        .memory(|memory| {
            memory
                .areas()
                .visible_layer_ids()
                .into_iter()
                .filter(|layer| layer.order == egui::Order::Foreground)
                .find_map(|layer| memory.area_rect(layer.id))
        })
        .unwrap();
    assert!(
        popup.width() >= field[2],
        "editable choices must span their field: {popup:?}"
    );
    click(
        &context,
        &mut view,
        &state,
        popup.min + egui::vec2(24.0, 40.0),
    );
    assert!(
        view.inputs
            .iter()
            .any(|input| input.action == "choose" && input.value == 1)
    );
}

#[test]
fn open_choice_menus_stop_growing_after_hover_rests() {
    // The menu used to size itself from its own width last frame, so each rest
    // on an item (hover state and tooltip) left it a little wider, without end.
    let options: Vec<_> = ["ub", "lb", "ub_acc", "sho_under"]
        .iter()
        .enumerate()
        .map(|(index, stem)| {
            json!({"index":index,
            "text":format!("cd_phw_00_ub_00_0151_u · cd_phw_00_{stem}_00_0151.pac · template")})
        })
        .collect();
    for editable in [false, true] {
        let context = egui::Context::default();
        let mut view = PresentationView::default();
        let mut root = control("preview", "row", "", json!({}));
        root.children = vec![
            control("search", "text", "", json!({"grow_x":true})),
            control(
                "variant",
                "choice",
                "",
                json!({"editable":editable,
                "text":"cd_phw_00_ub_00_0151_u","selected":0,"options":options}),
            ),
        ];
        let state = state(root);
        apply_theme(&context, &state.theme);
        let size = egui::vec2(960.0, 720.0);
        let mut time = 100.0;
        let mut step =
            |context: &egui::Context, view: &mut PresentationView, events: Vec<egui::Event>| {
                time += 0.1;
                let input = egui::RawInput {
                    screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
                    time: Some(time),
                    events,
                    ..Default::default()
                };
                let mut output = context.run_ui(input, |ui| view.draw(ui, &state));
                output.textures_delta.clear();
            };
        for _ in 0..3 {
            step(&context, &mut view, vec![]);
        }
        let opener = view.rects.last().unwrap().rect;
        let at = egui::pos2(opener[0] + 10.0, opener[1] + 10.0);
        for pressed in [true, false] {
            step(
                &context,
                &mut view,
                vec![
                    egui::Event::PointerMoved(at),
                    egui::Event::PointerButton {
                        pos: at,
                        button: egui::PointerButton::Primary,
                        pressed,
                        modifiers: egui::Modifiers::NONE,
                    },
                ],
            );
        }
        let popup = |context: &egui::Context| {
            context
                .memory(|memory| {
                    memory
                        .areas()
                        .visible_layer_ids()
                        .into_iter()
                        .filter(|layer| layer.order == egui::Order::Foreground)
                        .find_map(|layer| memory.area_rect(layer.id))
                })
                .unwrap()
        };
        for _ in 0..3 {
            step(&context, &mut view, vec![]);
        }
        let mut widths = Vec::new();
        for round in 0..6 {
            // Rest on an item long enough for its tooltip, then leave the menu.
            let item =
                popup(&context).center_top() + egui::vec2(0.0, 14.0 + 22.0 * (round % 3) as f32);
            step(&context, &mut view, vec![egui::Event::PointerMoved(item)]);
            for _ in 0..15 {
                step(&context, &mut view, vec![]);
            }
            step(
                &context,
                &mut view,
                vec![egui::Event::PointerMoved(egui::pos2(5.0, size.y - 5.0))],
            );
            for _ in 0..3 {
                step(&context, &mut view, vec![]);
            }
            widths.push(popup(&context).width());
        }
        // The first rest may settle the menu once; after that it must hold its width.
        assert!(
            widths[1..]
                .iter()
                .all(|width| (width - widths[1]).abs() < 0.5),
            "editable={editable}: the open menu kept growing: {widths:?}"
        );
    }
}

#[test]
fn empty_lists_and_nested_action_rows_do_not_reserve_dead_space() {
    let context = egui::Context::default();
    let mut list = control(
        "empty",
        "table",
        "",
        json!({"total":0,"columns":[{"index":0,"width":100}],"rows":[]}),
    );
    list.stretch = 1;
    let mut root = control("inspector", "scroll", "", json!({}));
    root.children = vec![list, control("add", "button", "Add", json!({}))];
    let state = state(root);
    apply_theme(&context, &state.theme);
    let mut view = PresentationView::default();
    for _ in 0..3 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(320.0, 600.0),
            vec![],
        );
    }
    let button = view.rects.iter().find(|rect| rect.id == "add").unwrap();
    assert!(button.rect[1] < 40.0, "empty list gap: {:?}", button.rect);
}

#[test]
fn short_tables_fit_their_actual_font_height_without_clipping_the_last_row() {
    for font in [14.0, 20.0, 22.0] {
        let context = egui::Context::default();
        let mut table = control(
            "list",
            "table",
            "",
            json!({"total":3,"headers":true,
            "columns":[{"index":0,"text":"A long heading that should stay on one line","width":100}]}),
        );
        table.props["rows"] = json!(
            (0..3)
                .map(|index| json!({"path":[index],
            "cells":[{"text":format!("Part {index}"),"enabled":true}]}))
                .collect::<Vec<_>>()
        );
        let mut root = control("inspector", "scroll", "", json!({}));
        root.children = vec![table, control("add", "button", "Add", json!({}))];
        let mut state = state(root);
        state.theme["font_pixels"] = json!(font);
        apply_theme(&context, &state.theme);
        let mut view = PresentationView::default();
        for _ in 0..4 {
            frame(
                &context,
                &mut view,
                &state,
                egui::vec2(320.0, 600.0),
                vec![],
            );
        }
        let table = view.rects.iter().find(|rect| rect.id == "list").unwrap();
        let button = view.rects.iter().find(|rect| rect.id == "add").unwrap();
        assert!(
            table.rect[3] + 1.0 >= 4.0 * button.rect[3] + HEADER_GAP,
            "font {font}: {table:?}, {button:?}"
        );
        assert!(table.rect[1] + table.rect[3] <= button.rect[1]);
    }
}

#[test]
fn emitter_properties_expand_inside_the_inspector_and_keep_actions_visible() {
    for font in [14, 22] {
        let mut parameters = control(
            "parameters",
            "table",
            "",
            json!({"total":30,"headers":true,
            "columns":[{"index":0,"text":"Use","width":50,"size_to_contents":true},
                       {"index":1,"text":"Property","width":200},
                       {"index":2,"text":"Value","width":140,"stretch":true}]}),
        );
        parameters.stretch = 1;
        parameters.props["rows"] = json!((0..30).map(|index| json!({"path":[index],"cells":[
            {"text":"","check":0,"enabled":true}, {"text":format!("Emitter property {index}")},
            {"control":control(&format!("value-{index}"), "number", "", json!({"value":1}))}
        ]})).collect::<Vec<_>>());
        let mut contents = control("emitter-page", "column", "", json!({}));
        contents.children = vec![
            control("emitter", "choice", "", json!({"text":"White Dome Glow"})),
            control("enabled", "check", "Enabled", json!({})),
            parameters,
        ];
        for id in ["Colour curve", "Size curve", "Opacity curve"] {
            let mut curve = control(id, "row", "", json!({}));
            curve.children = vec![
                control(&format!("{id}-enabled"), "check", id, json!({})),
                control(&format!("{id}-value"), "number", "", json!({"value":1})),
            ];
            contents.children.push(curve);
        }
        contents.children.extend([
            control(
                "texture",
                "text",
                "",
                json!({"placeholder":"Sprite DDS archive path"}),
            ),
            control(
                "status",
                "label",
                "",
                json!({"text":"Editing this emitter's exported data."}),
            ),
            control("reset", "button", "Reset emitter", json!({})),
        ]);
        let mut scroll = control("inspector", "scroll", "", json!({}));
        scroll.children.push(contents);
        let mut tabs = control(
            "tabs",
            "tabs",
            "",
            json!({"selected":0,"tabs":[{"text":"Emitters"}]}),
        );
        tabs.children.push(scroll);
        let mut root = control("root", "column", "", json!({}));
        root.children = vec![
            tabs,
            control("apply", "button", "Apply placement", json!({})),
        ];
        let mut state = state(root);
        state.theme["font_pixels"] = json!(font);
        let context = egui::Context::default();
        apply_theme(&context, &state.theme);
        let mut view = PresentationView::default();
        let mut previous_height = None;
        for height in [720.0, 1080.0] {
            for _ in 0..4 {
                frame(
                    &context,
                    &mut view,
                    &state,
                    egui::vec2(560.0, height),
                    vec![],
                );
            }
            let rect = |id| view.rects.iter().find(|rect| rect.id == id).unwrap().rect;
            let table = rect("parameters");
            let curve = rect("Colour curve-enabled");
            let reset = rect("reset");
            let apply = rect("apply");
            assert!(table[1] + table[3] <= curve[1] + 1.0);
            assert!(reset[1] + reset[3] <= apply[1]);
            assert!(apply[1] + apply[3] <= height);
            assert!(
                apply[1] - reset[1] - reset[3] < 32.0,
                "Unused inspector height: font={font}, height={height}, reset={reset:?}, apply={apply:?}"
            );
            if let Some(previous) = previous_height {
                assert!(
                    table[3] >= previous + 300.0,
                    "Emitter properties must use the taller pane: {previous} -> {}",
                    table[3]
                );
            }
            previous_height = Some(table[3]);
        }
    }
}

#[test]
fn output_columns_keep_long_review_and_activity_inside_the_workspace() {
    let mut summary = control(
        "summary",
        "text",
        "",
        json!({
        "multiline":true,"readonly":true,"text":"Warning and file details\n".repeat(500)}),
    );
    summary.stretch = 1;
    let mut tabs = control(
        "review-tabs",
        "tabs",
        "",
        json!({"selected":1,
        "tabs":[{"text":"File changes","enabled":true},{"text":"Details and warnings","enabled":true}]}),
    );
    tabs.children.push(summary);
    let mut review = control("review", "column", "", json!({}));
    review.children = vec![
        control("build", "button", "Build plan", json!({})),
        tabs,
        control(
            "checklist",
            "button",
            "After installing, check in game",
            json!({}),
        ),
    ];
    let mut review_scroll = control("review-scroll", "scroll", "", json!({}));
    review_scroll.children.push(review);
    let mut log = control(
        "log",
        "text",
        "",
        json!({"multiline":true,"readonly":true,
        "follow_tail":true,"text":"Activity event\n".repeat(500)}),
    );
    log.stretch = 1;
    let mut activity = control("activity", "group", "Activity log", json!({}));
    activity.children.push(log);
    let mut destination = control("destination", "group", "Destination", json!({}));
    destination.children = vec![
        control("folder", "text", "", json!({"text":"C:/Mods"})),
        control("export", "button", "Write mod folder", json!({})),
    ];
    let mut split = control(
        "output",
        "split",
        "",
        json!({"horizontal":true,"sizes":[460,460,320]}),
    );
    split.children = vec![review_scroll, activity, destination];
    let mut root = control("root", "column", "", json!({}));
    root.children = vec![split, control("back", "button", "Back", json!({}))];
    let state = state(root);
    for font in [14, 22, 28] {
        for (width, height) in [
            (1280.0, 720.0),
            (1920.0, 1080.0),
            (2560.0, 1440.0),
            (3440.0, 1440.0),
            (3840.0, 2160.0),
        ] {
            let context = egui::Context::default();
            apply_theme(&context, &json!({"font_pixels":font}));
            let mut view = PresentationView::default();
            for _ in 0..4 {
                frame(
                    &context,
                    &mut view,
                    &state,
                    egui::vec2(width, height),
                    vec![],
                );
            }
            let rect = |id| view.rects.iter().find(|rect| rect.id == id).unwrap().rect;
            let summary = rect("summary");
            let log = rect("log");
            let folder = rect("folder");
            assert!(summary[0] + summary[2] < log[0], "{summary:?}, {log:?}");
            assert!(log[0] + log[2] < folder[0], "{log:?}, {folder:?}");
            for id in ["summary", "log", "checklist", "export", "back"] {
                let item = view.rects.iter().find(|rect| rect.id == id).unwrap();
                assert!(
                    item.rect[1] >= item.clip[1] - 1.0
                        && item.rect[1] + item.rect[3] <= item.clip[1] + item.clip[3] + 1.0
                        && item.rect[1] + item.rect[3] <= height,
                    "font={font}, size={width}x{height}, {item:?}"
                );
            }
            assert!(summary[3] > height * 0.6 && log[3] > height * 0.6);
        }
    }
}

#[test]
fn activity_scroll_follows_new_events_and_allows_reading_history_between_events() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let text = "Earlier activity\n".repeat(500) + "Latest event";
    let mut log = control(
        "log",
        "text",
        "",
        json!({"multiline":true,"readonly":true,
        "follow_tail":true,"text":text,"total":text.len()}),
    );
    let mut tick = 0;
    let mut draw = |view: &mut PresentationView, node: &Node, events: Vec<egui::Event>| {
        tick += 1;
        let mut scroll_id = egui::Id::NULL;
        let mut rect = egui::Rect::NOTHING;
        let mut output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(
                    egui::Pos2::ZERO,
                    egui::vec2(480.0, 320.0),
                )),
                time: Some(tick as f64),
                events,
                ..Default::default()
            },
            |ui| {
                scroll_id = ui.make_persistent_id(egui::IdSalt::new("text-scroll"));
                rect = view.text(ui, node).rect;
                assert!(
                    ui.min_rect().bottom() <= 320.0,
                    "Text must not grow the page"
                );
            },
        );
        output.textures_delta.clear();
        (scroll_id, rect, output)
    };
    for _ in 0..4 {
        draw(&mut view, &log, vec![]);
    }
    let (scroll_id, rect, output) = draw(&mut view, &log, vec![]);
    let tail_offset = egui::scroll_area::State::load(&context, scroll_id)
        .unwrap()
        .offset
        .y;
    assert!(tail_offset > 1000.0);
    let latest_is_visible = |output: &egui::FullOutput, marker: &str, rect: egui::Rect| {
        output.shapes.iter().any(|shape| match &shape.shape {
            egui::epaint::Shape::Text(text) if text.galley.job.text.ends_with(marker) => {
                let bottom = text.pos.y + text.galley.rect.bottom();
                bottom > rect.top() && bottom <= rect.bottom() + 1.0
            }
            _ => false,
        })
    };
    assert!(latest_is_visible(&output, "Latest event", rect));
    draw(
        &mut view,
        &log,
        vec![
            egui::Event::PointerMoved(rect.center()),
            egui::Event::MouseWheel {
                unit: egui::MouseWheelUnit::Point,
                delta: egui::vec2(0.0, 500.0),
                modifiers: egui::Modifiers::NONE,
                phase: egui::TouchPhase::Move,
            },
        ],
    );
    for _ in 0..3 {
        draw(&mut view, &log, vec![]);
    }
    assert!(
        egui::scroll_area::State::load(&context, scroll_id)
            .unwrap()
            .offset
            .y
            < tail_offset
    );
    log.props["text"] = json!(text + "\nNew event after reading history");
    log.props["total"] = json!(log.text("text").len());
    log.revision += 1;
    for _ in 0..4 {
        draw(&mut view, &log, vec![]);
    }
    let (_, rect, output) = draw(&mut view, &log, vec![]);
    assert!(
        latest_is_visible(&output, "New event after reading history", rect),
        "tail={tail_offset}, scroll={:?}, rect={rect:?}, text={:?}",
        egui::scroll_area::State::load(&context, scroll_id)
            .unwrap()
            .offset,
        output
            .shapes
            .iter()
            .filter_map(|shape| match &shape.shape {
                egui::epaint::Shape::Text(text) =>
                    Some((text.pos, text.galley.rect, text.galley.job.text.len())),
                _ => None,
            })
            .collect::<Vec<_>>()
    );
    assert!(
        egui::scroll_area::State::load(&context, scroll_id)
            .unwrap()
            .offset
            .y
            > tail_offset
    );
}

#[test]
fn stats_and_price_tables_fill_their_panes_even_with_few_rows() {
    for rows in [2, 16] {
        for font in [14, 22] {
            let context = egui::Context::default();
            let mut panes = control(
                "stats-split",
                "split",
                "",
                json!({"horizontal":true,"sizes":[900,350]}),
            );
            for (id, title, count) in [
                ("ladder", "Enhancement ladder", rows),
                ("prices", "Shop price and stack size", 2),
            ] {
                let mut table = control(
                    id,
                    "table",
                    "",
                    json!({"total":count,"headers":true,
                    "columns":[{"index":0,"text":"Value","width":200}]}),
                );
                table.stretch = 1;
                table.props["rows"] = json!(
                    (0..count)
                        .map(|index| json!({"path":[index],
                    "cells":[{"text":format!("{}", index + 100),"editable":true,"enabled":true}]}))
                        .collect::<Vec<_>>()
                );
                let mut contents = control("", "column", "", json!({}));
                contents.children = vec![
                    table,
                    control(&format!("{id}-action"), "button", "Restore", json!({})),
                ];
                let mut group = control(&format!("{id}-group"), "group", title, json!({}));
                group.children.push(contents);
                panes.children.push(group);
            }
            let mut page = control("page", "scroll", "", json!({}));
            page.slot = "body".into();
            page.children = vec![
                control("summary", "label", "", json!({"text":"Template stats"})),
                panes,
            ];
            let mut next = control("continue", "button", "Continue", json!({}));
            next.slot = "next".into();
            let mut root = control("workspace", "workspace", "", json!({}));
            root.children = vec![page, next];
            let mut state = state(root);
            state.theme["font_pixels"] = json!(font);
            apply_theme(&context, &state.theme);
            let mut view = PresentationView::default();
            for size in [egui::vec2(1280.0, 720.0), egui::vec2(1920.0, 1080.0)] {
                for _ in 0..4 {
                    frame(&context, &mut view, &state, size, vec![]);
                }
                let footer = view
                    .rects
                    .iter()
                    .find(|rect| rect.id == "continue")
                    .unwrap()
                    .rect;
                for id in ["ladder", "prices"] {
                    let table = view.rects.iter().find(|rect| rect.id == id).unwrap();
                    let action = view
                        .rects
                        .iter()
                        .find(|rect| rect.id == format!("{id}-action"))
                        .unwrap()
                        .rect;
                    assert!(
                        table.rect[3] > size.y * 0.65,
                        "rows {rows}, font {font}: {table:?}"
                    );
                    assert!(table.clip[3] >= table.rect[3]);
                    assert!(table.rect[1] + table.rect[3] <= action[1] + 1.0);
                    assert!(
                        action[1] + action[3] <= footer[1],
                        "actions must remain above navigation"
                    );
                    assert!(
                        footer[1] - action[1] - action[3] < 32.0,
                        "unused pane height: {action:?}"
                    );
                }
                assert!(view.errors.is_empty());
            }
        }
    }
}

fn template_results_state(total: u64, offset: u64, preview: bool) -> State {
    let end = (offset + 128).min(total);
    let mut table = control(
        "matches",
        "table",
        "",
        json!({"total":total,"offset":offset,"end":end,
        "model":[1,1],"headers":true,"columns":[{"index":0,"text":"Item name","width":400}]}),
    );
    table.stretch = 1;
    table.props["rows"] = json!(
        (offset..end)
            .map(|index| json!({"path":[index],
        "cells":[{"text":format!("Template {index}"),"enabled":true}]}))
            .collect::<Vec<_>>()
    );
    let mut selection = control("selection", "column", "", json!({}));
    selection.children = vec![
        control("find", "text", "", json!({"text":""})),
        control(
            "summary",
            "label",
            "",
            json!({"text":"Current item tables"}),
        ),
        table,
    ];
    let mut split = control(
        "template-split",
        "split",
        "",
        json!({"horizontal":true,"sizes":[800,400]}),
    );
    split.children.push(selection);
    if preview {
        split
            .children
            .push(control("preview", "viewport", "", json!({})));
    }
    let mut page = control("page", "scroll", "", json!({}));
    page.slot = "body".into();
    page.children.push(split);
    let mut root = control("workspace", "workspace", "", json!({}));
    let mut next = control("continue", "button", "Continue", json!({}));
    next.slot = "next".into();
    root.children = vec![page, next];
    state(root)
}

#[test]
fn template_results_fill_the_page_and_keep_their_height_on_the_last_page() {
    for preview in [false, true] {
        for font in [14, 22] {
            let context = egui::Context::default();
            let mut state = template_results_state(900, 0, preview);
            state.theme["font_pixels"] = json!(font);
            apply_theme(&context, &state.theme);
            let mut view = PresentationView::default();
            let size = egui::vec2(1440.0, 1000.0);
            for _ in 0..4 {
                frame(&context, &mut view, &state, size, vec![]);
            }
            let before = view
                .rects
                .iter()
                .find(|rect| rect.id == "matches")
                .unwrap()
                .rect;
            let footer = view
                .rects
                .iter()
                .find(|rect| rect.id == "continue")
                .unwrap()
                .rect;
            assert!(
                before[3] > 800.0,
                "Template list must fill the browser, not an eight-row slot: {before:?}"
            );
            assert!(
                footer[1] - before[1] - before[3] < 60.0,
                "Unused space before the footer: {before:?}, {footer:?}"
            );
            let mut last = template_results_state(900, 896, preview);
            last.theme = state.theme.clone();
            for _ in 0..4 {
                frame(&context, &mut view, &last, size, vec![]);
            }
            let after = view
                .rects
                .iter()
                .find(|rect| rect.id == "matches")
                .unwrap()
                .rect;
            assert_eq!(
                before, after,
                "The final four rows must not collapse the browser"
            );
        }
    }
}

#[test]
fn template_scrolling_requests_more_only_once_at_the_end_of_loaded_results() {
    let context = egui::Context::default();
    let mut state = template_results_state(900, 0, false);
    apply_theme(&context, &state.theme);
    let mut view = PresentationView::default();
    let size = egui::vec2(1440.0, 1000.0);
    for _ in 0..4 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    let mut requests = Vec::new();
    let scroll_to_end = |view: &mut PresentationView, state: &State, requests: &mut Vec<Value>| {
        for _ in 0..24 {
            frame(
                &context,
                view,
                state,
                size,
                vec![
                    egui::Event::PointerMoved(egui::pos2(300.0, 200.0)),
                    egui::Event::MouseWheel {
                        unit: egui::MouseWheelUnit::Point,
                        delta: egui::vec2(0.0, -400.0),
                        phase: egui::TouchPhase::Move,
                        modifiers: egui::Modifiers::NONE,
                    },
                ],
            );
            requests.extend(
                view.inputs
                    .iter()
                    .filter(|input| input.action == "range" && input.value["end"] == true)
                    .map(|input| input.value.clone()),
            );
        }
    };
    scroll_to_end(&mut view, &state, &mut requests);
    assert!(
        requests.is_empty(),
        "Scrolling the first 128 of 900 rows must not fetch more Qt rows: {requests:?}"
    );

    state = template_results_state(900, 768, false);
    scroll_to_end(&mut view, &state, &mut requests);
    assert!(
        requests.is_empty(),
        "The loaded results still have another page"
    );

    state = template_results_state(896, 768, false);
    scroll_to_end(&mut view, &state, &mut requests);
    assert_eq!(
        requests.len(),
        1,
        "The last loaded page must request more once, not on every frame"
    );
    let rectangle = view
        .rects
        .iter()
        .find(|rect| rect.id == "matches")
        .unwrap()
        .rect;
    for _ in 0..30 {
        state.generation += 1;
        frame(&context, &mut view, &state, size, vec![]);
        assert!(
            !view
                .inputs
                .iter()
                .any(|input| input.action == "range" && input.value["end"] == true)
        );
        assert_eq!(
            view.rects
                .iter()
                .find(|rect| rect.id == "matches")
                .unwrap()
                .rect,
            rectangle
        );
    }
    state = template_results_state(900, 896, false);
    scroll_to_end(&mut view, &state, &mut requests);
    assert_eq!(
        requests.len(),
        2,
        "A short final page must still be able to fetch more rows"
    );
    assert_eq!(requests[1]["offset"], 896);
}

#[test]
fn narrow_split_keeps_the_stacked_inspector_reachable_by_scrolling() {
    let context = egui::Context::default();
    let mut viewport = control("view", "column", "", json!({}));
    viewport.children = vec![
        control("tools", "button", "Frame", json!({})),
        control("preview", "viewport", "", json!({})),
    ];
    let mut inspector = control("inspector", "scroll", "", json!({}));
    inspector.children = vec![control("apply", "button", "Apply placement", json!({}))];
    let mut split = control(
        "split",
        "split",
        "",
        json!({"horizontal":true,"sizes":[650,380]}),
    );
    split.children = vec![viewport, inspector];
    let state = state(split);
    apply_theme(&context, &state.theme);
    let mut view = PresentationView::default();
    let size = egui::vec2(640.0, 400.0);
    for _ in 0..4 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    for _ in 0..8 {
        frame(
            &context,
            &mut view,
            &state,
            size,
            vec![
                egui::Event::PointerMoved(egui::pos2(620.0, 200.0)),
                egui::Event::MouseWheel {
                    unit: egui::MouseWheelUnit::Point,
                    delta: egui::vec2(0.0, -160.0),
                    phase: egui::TouchPhase::Move,
                    modifiers: egui::Modifiers::NONE,
                },
            ],
        );
    }
    let button = view.rects.iter().find(|rect| rect.id == "apply").unwrap();
    assert!(
        button.rect[1] >= button.clip[1]
            && button.rect[1] + button.rect[3] <= button.clip[1] + button.clip[3],
        "{button:?}"
    );
}

#[test]
fn compact_input_dialog_keeps_buttons_below_the_field_at_each_font_size() {
    for font in [11.0, 14.0, 22.0] {
        let context = egui::Context::default();
        let mut state = state(control(
            "background",
            "label",
            "",
            json!({"text":"Workspace"}),
        ));
        state.theme["font_pixels"] = json!(font);
        let mut actions = control("actions", "row", "", json!({"dialog_actions":true}));
        actions.children = vec![
            control("ok", "button", "OK", json!({"default":true})),
            control("cancel", "button", "Cancel", json!({})),
        ];
        let mut dialog = control("save", "dialog", "Save effect", json!({}));
        dialog.children = vec![
            control("label", "label", "", json!({"text":"Name:"})),
            control("name", "text", "", json!({"text":"Owned fixture effect"})),
            actions,
        ];
        state.dialogs.push(dialog);
        apply_theme(&context, &state.theme);
        let mut view = PresentationView::default();
        for _ in 0..5 {
            frame(
                &context,
                &mut view,
                &state,
                egui::vec2(640.0, 480.0),
                vec![],
            );
        }
        let field = view
            .rects
            .iter()
            .find(|rect| rect.id == "name")
            .unwrap()
            .rect;
        for id in ["ok", "cancel"] {
            let action = view.rects.iter().find(|rect| rect.id == id).unwrap();
            assert!(
                action.rect[1] >= field[1] + field[3],
                "{font}: {:?}, {field:?}",
                action.rect
            );
            assert!(action.rect[1] + action.rect[3] <= action.clip[1] + action.clip[3] + 1.0);
        }
    }
}

#[test]
fn overlay_install_message_dialogs_fit_body_and_footer() {
    let paths = (0..14)
        .map(|index| format!("- gamedata/binarystaticinfo__/bin/item{index}.staticinfobody"))
        .collect::<Vec<_>>()
        .join("\n");
    let confirmation = format!(
        "Install Owned_Overlay_Item (item 1990129) as an archive directory of its own?\n\n\
         45 file(s) go into the new directory:\n{paths}\n- ... 31 more\n\n\
         The archives the game shipped are not written to. The mount list and the texture registry are backed \
         up first, and the game must not be running.\n\n\
         If a previous CDMW overlay set is no longer mounted, installation automatically archives its history \
         and starts a fresh set. The old overlay files stay on disk for recovery."
    );
    let completion = "Installed as the archive directory 0041: 45 file(s), 187,804,096 bytes, mounted ahead of \
        the shipped archives.\n\nThe archives the game shipped were not written to.\n\n\
        Backup: C:\\Users\\Fixture\\AppData\\Local\\Temp\\CrimsonDesertModWorkbench\\archive_patch_backups\\20260924_152534\n\n\
        Start the game and go through the checklist.\n\nAutomatically retired 1 unmounted old overlay(s) and \
        installed a fresh set. The old files remain on disk. Saved history: \
        C:\\games\\Crimson Desert\\.cdmw\\retired-overlays\\9658a45044a84c42b88c1f7a78e64ac2.json";
    for (message, buttons) in [
        (confirmation.as_str(), vec![("yes", "Yes"), ("no", "No")]),
        (completion, vec![("ok", "OK")]),
    ] {
        for font in [11.0, 14.0, 22.0] {
            for size in [
                egui::vec2(1280.0, 720.0),
                egui::vec2(1920.0, 1080.0),
                egui::vec2(2560.0, 1440.0),
                egui::vec2(3440.0, 1440.0),
                egui::vec2(3840.0, 2160.0),
            ] {
                let context = egui::Context::default();
                let mut state = state(control("background", "column", "", json!({})));
                state.theme["font_pixels"] = json!(font);
                // Match the real QMessageBox projection: an icon, an empty spacer
                // column, wrapped text, and a button box extracted into the footer.
                let mut icon = control(
                    "icon",
                    "label",
                    "",
                    json!({"text":"", "image":"message-icon"}),
                );
                icon.cell = Some([0, 0, 2, 1]);
                let mut text =
                    control("message", "label", "", json!({"text":message, "wrap":true}));
                text.cell = Some([0, 2, 1, 1]);
                let mut row = control("button-row", "row", "", json!({}));
                row.children = buttons
                    .iter()
                    .map(|(id, label)| {
                        control(id, "button", label, json!({"default": *id != "yes"}))
                    })
                    .collect();
                let mut actions = control("actions", "column", "", json!({"dialog_actions":true}));
                actions.cell = Some([2, 0, 1, 3]);
                actions.children.push(row);
                let mut grid = control("message-grid", "grid", "", json!({}));
                grid.children = vec![icon, text, actions];
                let mut dialog = control("overlay", "dialog", "Install as an overlay", json!({}));
                dialog.children.push(grid);
                state.dialogs.push(dialog);
                apply_theme(&context, &state.theme);
                let mut view = PresentationView::default();
                view.textures.insert(
                    "message-icon".into(),
                    context.load_texture(
                        "message-icon",
                        egui::ColorImage::filled([32, 32], Color32::BLUE),
                        egui::TextureOptions::LINEAR,
                    ),
                );
                for _ in 0..5 {
                    frame(&context, &mut view, &state, size, vec![]);
                }
                assert!(view.errors.is_empty(), "{:?}", view.errors);
                let text = view.rects.iter().find(|rect| rect.id == "message").unwrap();
                let visible_bottom = (text.rect[1] + text.rect[3]).min(text.clip[1] + text.clip[3]);
                let dialog_rect = context
                    .memory(|memory| memory.area_rect(egui::Id::new(("overlay", "dialog"))))
                    .unwrap();
                for (id, _) in &buttons {
                    let button = view.rects.iter().find(|rect| &rect.id == id).unwrap();
                    let gap = button.rect[1] - visible_bottom;
                    assert!(
                        (0.0..=font * 2.0 + 16.0).contains(&gap),
                        "{font}px at {size:?}: {gap}px gap above {id}"
                    );
                    assert!(
                        button.rect[1] + button.rect[3] <= button.clip[1] + button.clip[3] + 1.0,
                        "{font}px at {size:?}: clipped {button:?}"
                    );
                    let bottom_gap = dialog_rect.bottom() - button.rect[1] - button.rect[3];
                    assert!(
                        bottom_gap <= 20.0,
                        "{font}px at {size:?}: {bottom_gap}px below {id}"
                    );
                }
            }
        }
    }
}

#[test]
fn context_menu_is_compact_and_outside_click_closes_only_the_menu() {
    let context = egui::Context::default();
    let mut state = state(control("background", "button", "Continue", json!({})));
    let mut menu = control("menu", "menu", "", json!({}));
    menu.children = vec![
        control("copy", "action", "Copy Filename", json!({})),
        control("open", "action", "Open In Archive Browser", json!({})),
    ];
    state.dialogs.push(menu);
    apply_theme(&context, &state.theme);
    let mut view = PresentationView::default();
    for _ in 0..4 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![egui::Event::PointerMoved(egui::pos2(450.0, 300.0))],
        );
    }
    let action = view.rects.iter().find(|rect| rect.id == "copy").unwrap();
    assert!(action.rect[2] < 300.0);
    assert!(action.rect[0] >= 440.0 && action.rect[1] >= 290.0);
    click(&context, &mut view, &state, egui::pos2(10.0, 10.0));
    assert!(
        view.inputs
            .iter()
            .any(|input| input.control == "menu" && input.action == "close_dialog")
    );
    assert!(
        !view
            .inputs
            .iter()
            .any(|input| input.control == "background")
    );
}

#[test]
fn context_menu_items_show_their_whole_label() {
    let context = egui::Context::default();
    let mut state = state(control("background", "button", "Continue", json!({})));
    let mut menu = control("menu", "menu", "", json!({}));
    menu.children = vec![
        control("details", "action", "Details…", json!({})),
        control("remove", "action", "Remove selected", json!({})),
        control("send", "action", "Send to DMM…", json!({})),
    ];
    state.dialogs.push(menu);
    apply_theme(&context, &state.theme);
    let mut view = PresentationView::default();
    for _ in 0..4 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![egui::Event::PointerMoved(egui::pos2(450.0, 300.0))],
        );
    }
    for (id, label) in [("remove", "Remove selected"), ("send", "Send to DMM…")] {
        let rect = view.rects.iter().find(|rect| rect.id == id).unwrap().rect;
        let font = context.global_style().text_styles[&egui::TextStyle::Button].clone();
        let text = context
            .fonts_mut(|fonts| fonts.layout_no_wrap(label.to_owned(), font, egui::Color32::WHITE))
            .size()
            .x;
        let padding = context.global_style().spacing.button_padding.x * 2.0;
        assert!(
            rect[2] >= text + padding,
            "{id}: {} wide for {text} of text",
            rect[2]
        );
    }
}

/// Optional rendered audit over documents from new_item_rust_ui_harness.py.
/// No game data or live workflow actions are involved: only renderer input.
#[test]
#[ignore = "requires owned documents in CDMW_UI_AUDIT_ROOT; writes GPU captures beside them"]
fn render_owned_ui_popups_and_scrolled_panels() {
    use std::path::{Path, PathBuf};
    fn documents(root: &Path, found: &mut Vec<PathBuf>) {
        for entry in std::fs::read_dir(root).unwrap() {
            let path = entry.unwrap().path();
            if path.is_dir() {
                if path.file_name().unwrap() != "interactions" {
                    documents(&path, found);
                }
            } else if path.extension().is_some_and(|ext| ext == "json")
                && !path.to_string_lossy().ends_with(".layout.json")
            {
                found.push(path);
            }
        }
    }
    fn nodes(node: &Node, found: &mut Vec<Node>) {
        found.push(node.clone());
        for child in node.children.iter().chain(node.embedded_nodes().iter()) {
            nodes(child, found);
        }
    }
    fn draw(
        context: &egui::Context,
        view: &mut PresentationView,
        state: &State,
        size: Vec2,
        tick: &mut f64,
        textures: &mut egui::TexturesDelta,
        events: Vec<egui::Event>,
    ) -> egui::FullOutput {
        *tick += 0.25;
        let mut output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
                time: Some(*tick),
                events,
                ..Default::default()
            },
            |ui| view.draw(ui, state),
        );
        textures.append(std::mem::take(&mut output.textures_delta));
        output
    }
    fn capture(
        path: &Path,
        context: &egui::Context,
        output: egui::FullOutput,
        size: Vec2,
        textures: &egui::TexturesDelta,
    ) {
        let jobs = context.tessellate(output.shapes, output.pixels_per_point);
        pollster::block_on(super::super::capture::write_png(
            path,
            [size.x as u32, size.y as u32],
            output.pixels_per_point,
            &jobs,
            textures,
        ))
        .unwrap();
    }
    let root =
        PathBuf::from(std::env::var("CDMW_UI_AUDIT_ROOT").expect("owned document directory"));
    let mut paths = Vec::new();
    documents(&root, &mut paths);
    paths.sort();
    let mut seen = std::collections::HashSet::new();
    let mut evidence = Vec::new();
    for path in paths {
        let Ok(state) = serde_json::from_slice::<State>(&std::fs::read(&path).unwrap()) else {
            continue;
        };
        let layout_path = path.with_extension("layout.json");
        let Ok(layout) = std::fs::read(&layout_path) else {
            continue;
        };
        let layout: Value = serde_json::from_slice(&layout).unwrap();
        let size = egui::vec2(
            layout["size"][0].as_f64().unwrap() as f32,
            layout["size"][1].as_f64().unwrap() as f32,
        );
        let output_dir = path.parent().unwrap().join("interactions");
        std::fs::create_dir_all(&output_dir).unwrap();
        let stem = path.file_stem().unwrap().to_str().unwrap();
        let context = egui::Context::default();
        apply_theme(&context, &state.theme);
        let mut view = PresentationView::default();
        super::super::load_images(&context, &mut view, &state).unwrap();
        let mut tick = 0.0;
        let mut textures = egui::TexturesDelta::default();
        for _ in 0..4 {
            draw(
                &context,
                &mut view,
                &state,
                size,
                &mut tick,
                &mut textures,
                vec![],
            );
        }
        let mut controls = Vec::new();
        nodes(state.dialogs.last().unwrap_or(&state.root), &mut controls);
        // Inspect both panes after each scroll; this reaches controls below the
        // initial fold without assuming a fixed inspector height or font size.
        for scroll in 0..12 {
            for node in controls
                .iter()
                .filter(|node| node.kind == "choice" || node.flag("instant_menu"))
            {
                let key = format!(
                    "{size:?}:{:?}:{}:{}:{}:{}",
                    state.theme, node.kind, node.name, node.label, node.props
                );
                if seen.contains(&key) {
                    continue;
                }
                let rect = view.rects.iter().rev().find(|rect| {
                    rect.id == node.id
                        && rect.enabled
                        && rect.rect[0] >= rect.clip[0]
                        && rect.rect[1] >= rect.clip[1]
                        && rect.rect[0] + rect.rect[2] <= rect.clip[0] + rect.clip[2] + 1.0
                        && rect.rect[1] + rect.rect[3] <= rect.clip[1] + rect.clip[3] + 1.0
                });
                let Some(rect) = rect else {
                    continue;
                };
                seen.insert(key);
                let point = egui::pos2(
                    rect.rect[0] + rect.rect[2] / 2.0,
                    rect.rect[1] + rect.rect[3] / 2.0,
                );
                for pressed in [true, false] {
                    draw(
                        &context,
                        &mut view,
                        &state,
                        size,
                        &mut tick,
                        &mut textures,
                        vec![
                            egui::Event::PointerMoved(point),
                            egui::Event::PointerButton {
                                pos: point,
                                button: egui::PointerButton::Primary,
                                pressed,
                                modifiers: egui::Modifiers::NONE,
                            },
                        ],
                    );
                }
                for _ in 0..3 {
                    draw(
                        &context,
                        &mut view,
                        &state,
                        size,
                        &mut tick,
                        &mut textures,
                        vec![],
                    );
                }
                let output = draw(
                    &context,
                    &mut view,
                    &state,
                    size,
                    &mut tick,
                    &mut textures,
                    vec![],
                );
                let areas = context.memory(|memory| {
                    memory
                        .areas()
                        .visible_layer_ids()
                        .into_iter()
                        .filter(|layer| layer.order == egui::Order::Foreground)
                        .filter_map(|layer| memory.area_rect(layer.id))
                        .collect::<Vec<_>>()
                });
                assert!(
                    !areas.is_empty(),
                    "popup did not open: {path:?} {}",
                    node.id
                );
                for area in &areas {
                    assert!(
                        area.min.x >= -1.0
                            && area.min.y >= -1.0
                            && area.max.x <= size.x + 1.0
                            && area.max.y <= size.y + 1.0,
                        "popup outside window: {path:?} {} {area:?}",
                        node.id
                    );
                }
                let file = output_dir.join(format!("{stem}-{}-popup.png", node.id));
                capture(&file, &context, output, size, &textures);
                evidence.push(json!({"document":path,"control":node.id,"name":node.name,"label":node.label,"capture":file}));
                draw(
                    &context,
                    &mut view,
                    &state,
                    size,
                    &mut tick,
                    &mut textures,
                    vec![egui::Event::Key {
                        key: egui::Key::Escape,
                        physical_key: None,
                        pressed: true,
                        repeat: false,
                        modifiers: egui::Modifiers::NONE,
                    }],
                );
                for _ in 0..2 {
                    draw(
                        &context,
                        &mut view,
                        &state,
                        size,
                        &mut tick,
                        &mut textures,
                        vec![],
                    );
                }
            }
            if !state.dialogs.is_empty() {
                break;
            }
            for x in [0.25, 0.9] {
                draw(
                    &context,
                    &mut view,
                    &state,
                    size,
                    &mut tick,
                    &mut textures,
                    vec![
                        egui::Event::PointerMoved(egui::pos2(size.x * x, size.y * 0.65)),
                        egui::Event::MouseWheel {
                            unit: egui::MouseWheelUnit::Point,
                            delta: egui::vec2(0.0, -320.0),
                            phase: egui::TouchPhase::Move,
                            modifiers: egui::Modifiers::NONE,
                        },
                    ],
                );
                for _ in 0..3 {
                    draw(
                        &context,
                        &mut view,
                        &state,
                        size,
                        &mut tick,
                        &mut textures,
                        vec![],
                    );
                }
            }
            if scroll == 11 {
                let output = draw(
                    &context,
                    &mut view,
                    &state,
                    size,
                    &mut tick,
                    &mut textures,
                    vec![],
                );
                capture(
                    &output_dir.join(format!("{stem}-scrolled.png")),
                    &context,
                    output,
                    size,
                    &textures,
                );
            }
        }
        textures.clear();
        println!("Audited {}", path.display());
    }
    assert!(!evidence.is_empty());
    std::fs::write(
        root.join("popup-evidence.json"),
        serde_json::to_vec_pretty(&evidence).unwrap(),
    )
    .unwrap();
    println!("Captured {} popup states", evidence.len());
}

#[test]
fn compact_material_checklist_has_no_horizontal_overflow() {
    for font in [14.0, 22.0] {
        for width in [300.0, 300.5, 560.0, 560.5] {
            let context = egui::Context::default();
            let mut view = PresentationView {
                compact_depth: 1,
                ..PresentationView::default()
            };
            let mut table = control(
                "glow-parts",
                "table",
                "",
                json!({"total":12,
                "columns":[{"index":0,"width":160}], "rows":[]}),
            );
            table.props["rows"] = json!((0..12).map(|index| json!({"path":[index],
                "cells":[{"text":(["lambert1","Gem_outside","Gem_inside","Very_Long_Material_Name_With_Multiple_Surface_And_Shader_Identifiers"][index % 4]),
                    "enabled":true,"check":if index == 0 {0} else {2}}]})).collect::<Vec<_>>());
            apply_theme(&context, &json!({"font_pixels":font}));
            let size = egui::vec2(width, 480.0);
            let mut scroll_id = egui::Id::NULL;
            for tick in 0..8 {
                let mut output = context.run_ui(
                    egui::RawInput {
                        screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
                        time: Some(tick as f64),
                        ..Default::default()
                    },
                    |ui| {
                        scroll_id = ui.make_persistent_id(egui::IdSalt::new("table-columns"));
                        view.table(ui, &table);
                    },
                );
                output.textures_delta.clear();
            }
            let mut scroll = egui::scroll_area::State::load(&context, scroll_id).unwrap();
            scroll.offset.x = 1000.0;
            scroll.store(&context, scroll_id);
            let mut output = context.run_ui(
                egui::RawInput {
                    screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
                    time: Some(9.0),
                    ..Default::default()
                },
                |ui| view.table(ui, &table),
            );
            output.textures_delta.clear();
            let scroll = egui::scroll_area::State::load(&context, scroll_id).unwrap();
            assert_eq!(
                scroll.offset.x, 0.0,
                "Material names must fit without horizontal scrolling: width={width}, font={font}"
            );
        }
    }
}

#[test]
fn inspector_expansion_does_not_resize_the_viewport_and_short_lists_are_compact() {
    let mut table = control(
        "parts",
        "table",
        "",
        json!({"total":3,
        "columns":[{"index":0,"width":120}], "rows":[]}),
    );
    table.props["rows"] = json!(
        (0..3)
            .map(|index| json!({"path":[index],
        "cells":[{"text":format!("Part {index}"),"enabled":true,"check":0}]}))
            .collect::<Vec<_>>()
    );
    let mut group = control("appearance", "group", "Appearance", json!({}));
    group.children = vec![table, control("quick", "button", "Quick turn", json!({}))];
    let mut inspector = control("inspector", "scroll", "", json!({}));
    inspector.children.push(group);
    let mut split = control(
        "split",
        "split",
        "",
        json!({"horizontal":true,"sizes":[640,320]}),
    );
    split.name = "new_item_model_workspace_splitter".into();
    split.children = vec![control("preview", "viewport", "", json!({})), inspector];
    split.slot = "body".into();
    let mut root = control("workspace", "workspace", "", json!({}));
    root.children.push(split);
    let mut state = state(root);
    let context = egui::Context::default();
    apply_theme(&context, &state.theme);
    let mut view = PresentationView::default();
    let size = egui::vec2(960.0, 720.0);
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    let before = view.portals[0].rect;
    assert!(before[3] > 640.0, "{before:?}");
    let list = view
        .rects
        .iter()
        .find(|control| control.id == "parts")
        .unwrap();
    assert!(
        list.rect[3] < 100.0,
        "Three parts must not reserve an empty panel: {list:?}"
    );
    let split = &mut state.root.children[0];
    split.revision += 1;
    split.props["sizes"] = json!([580, 380]); // hidden Qt layout changed its size hint
    split.props["horizontal"] = json!(false);
    for index in 0..30 {
        split.children[1].children[0].children.push(control(
            &format!("turn-{index}"),
            "button",
            "Turn",
            json!({}),
        ));
    }
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    assert_eq!(view.portals[0].rect, before);
}

#[test]
fn combo_popup_masks_the_native_portal_and_survives_a_state_refresh() {
    let mut root = control("root", "column", "", json!({}));
    root.children = vec![
        control(
            "shader",
            "choice",
            "",
            json!({"text":"Blade","selected":0,
        "options":[{"index":0,"text":"Blade","enabled":true},
                   {"index":1,"text":"Handle","enabled":true}]}),
        ),
        control("preview", "viewport", "", json!({})),
    ];
    let mut state = state(root);
    let context = egui::Context::default();
    apply_theme(&context, &state.theme);
    let mut view = PresentationView::default();
    let size = egui::vec2(960.0, 720.0);
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    let field = view
        .rects
        .iter()
        .find(|item| item.id == "shader")
        .unwrap()
        .rect;
    click(
        &context,
        &mut view,
        &state,
        egui::pos2(field[0] + 20.0, field[1] + field[3] / 2.0),
    );
    state.root.children[0].revision += 1;
    frame(&context, &mut view, &state, size, vec![]);
    let portal = &view.portals[0];
    let popup = portal
        .occlusions
        .first()
        .expect("Combo must occlude the native viewport");
    assert!(popup[1] + popup[3] > portal.rect[1]);
    let style = context.style_of(egui::Theme::Dark);
    let y = popup[1]
        + egui::Frame::popup(&style).total_margin().top
        + style.spacing.interact_size.y * 1.5
        + style.spacing.item_spacing.y;
    let point = egui::pos2(popup[0] + 20.0, y);
    click(&context, &mut view, &state, point);
    assert!(
        view.inputs
            .iter()
            .any(|input| input.control == "shader" && input.action == "choose" && input.value == 1),
        "{:?}",
        view.inputs
    );
}

#[test]
fn compact_action_buttons_stay_together_at_different_font_and_window_sizes() {
    for font in [11.0, 14.0, 22.0] {
        for width in [320.0, 960.0] {
            let context = egui::Context::default();
            let mut root = control("actions", "row", "", json!({}));
            root.children = vec![
                control("fit", "button", "Fit", json!({"grow_x":true})),
                control("reset", "button", "Reset", json!({"grow_x":true})),
            ];
            let mut state = state(root);
            state.theme["font_pixels"] = json!(font);
            apply_theme(&context, &state.theme);
            let mut view = PresentationView::default();
            for _ in 0..3 {
                frame(
                    &context,
                    &mut view,
                    &state,
                    egui::vec2(width, 720.0),
                    vec![],
                );
            }
            let a = &view.rects[0].rect;
            let b = &view.rects[1].rect;
            assert!(a[2] < 100.0 && b[2] < 120.0, "{a:?} {b:?}");
            let gap = b[0] - a[0] - a[2];
            assert!(
                (0.0..=8.0).contains(&gap),
                "Related actions must stay together: {gap}"
            );
            assert_eq!(a[1], b[1]);
        }
    }
}

#[test]
fn choice_and_section_help_appears_on_hover_including_disabled_controls() {
    for kind in ["choice", "group"] {
        for enabled in [true, false] {
            let context = egui::Context::default();
            let mut help = control(
                "help",
                kind,
                "Shader experiments",
                json!({"text":"Keep source"}),
            );
            help.tooltip = "These are the source material requirements.".into();
            help.enabled = enabled;
            if kind == "group" {
                let text = json!({"text":"Choose a part first."});
                help.children = vec![control("inside", "label", "", text)];
            }
            let mut root = control("root", "column", "", json!({}));
            root.children = vec![help, control("preview", "viewport", "", json!({}))];
            let state = state(root);
            apply_theme(&context, &state.theme);
            let mut style = (*context.style_of(egui::Theme::Dark)).clone();
            style.interaction.tooltip_delay = 0.0;
            style.interaction.show_tooltips_only_when_still = false;
            context.set_style_of(egui::Theme::Dark, style);
            let mut view = PresentationView::default();
            let size = egui::vec2(960.0, 720.0);
            for _ in 0..3 {
                frame(&context, &mut view, &state, size, vec![]);
            }
            let rect = view
                .rects
                .iter()
                .find(|item| item.id == "help")
                .unwrap()
                .rect;
            let point = egui::pos2(rect[0] + 10.0, rect[1] + rect[3] / 2.0);
            for _ in 0..4 {
                frame(
                    &context,
                    &mut view,
                    &state,
                    size,
                    vec![egui::Event::PointerMoved(point)],
                );
            }
            assert!(
                !view.portals[0].occlusions.is_empty(),
                "Missing help: {kind} enabled={enabled}"
            );
            assert!(view.inputs.is_empty());
        }
    }
}

#[test]
fn numeric_text_filters_invalid_keys_and_accepts_a_leading_zero_folder_number() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut state = state(control(
        "folder",
        "text",
        "",
        json!({"text":"","placeholder":"Auto","maximum":4,"digits_only":true}),
    ));
    apply_theme(&context, &state.theme);
    let size = egui::vec2(960.0, 720.0);
    for _ in 0..3 {
        frame(&context, &mut view, &state, size, vec![]);
    }
    let rect = view.rects[0].rect;
    click(
        &context,
        &mut view,
        &state,
        egui::pos2(rect[0] + 12.0, rect[1] + rect[3] / 2.0),
    );
    for (key, expected) in [
        ("a", ""),
        ("0", "0"),
        ("0", "00"),
        ("x", "00"),
        ("3", "003"),
        ("6", "0036"),
    ] {
        frame(
            &context,
            &mut view,
            &state,
            size,
            vec![egui::Event::Text(key.into())],
        );
        if key == "a" || key == "x" {
            assert!(!view.inputs.iter().any(|input| input.action == "text"));
        } else {
            let input = view
                .inputs
                .iter()
                .find(|input| input.action == "text")
                .unwrap()
                .clone();
            assert_eq!(input.value, json!(expected));
            view.acknowledge(&input);
        }
        state.root.revision += 1;
        state.root.props["text"] = json!(expected);
        frame(&context, &mut view, &state, size, vec![]);
    }
}

#[test]
fn icon_crop_drag_maps_back_to_source_pixels_and_obeys_disabled_state() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut state = state(control(
        "crop",
        "image_crop",
        "",
        json!({"width":800,"height":600,"selection":[0,0,800,600]}),
    ));
    apply_theme(&context, &state.theme);
    for _ in 0..3 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![],
        );
    }
    let rect = view
        .rects
        .iter()
        .find(|rect| rect.id == "crop")
        .unwrap()
        .rect;
    let point =
        |x: f32, y: f32| egui::pos2(rect[0] + x * rect[2] / 800.0, rect[1] + y * rect[3] / 600.0);
    let start = point(100.0, 80.0);
    let end = point(400.0, 360.0);
    let drag = |view: &mut PresentationView, state: &State| {
        for (position, button) in [(start, Some(true)), (end, None), (end, Some(false))] {
            let mut events = vec![egui::Event::PointerMoved(position)];
            if let Some(pressed) = button {
                events.push(egui::Event::PointerButton {
                    pos: position,
                    button: egui::PointerButton::Primary,
                    pressed,
                    modifiers: egui::Modifiers::NONE,
                });
            }
            frame(&context, view, state, egui::vec2(960.0, 720.0), events);
        }
    };
    drag(&mut view, &state);
    assert_eq!(view.inputs.len(), 1);
    let input = &view.inputs[0];
    assert_eq!((&*input.control, input.action), ("crop", "crop"));
    for (value, expected) in input
        .value
        .as_array()
        .unwrap()
        .iter()
        .zip([100, 80, 301, 281])
    {
        assert!(
            (value.as_i64().unwrap() - expected).abs() <= 1,
            "{}",
            input.value
        );
    }
    state.root.enabled = false;
    drag(&mut view, &state);
    assert!(view.inputs.is_empty());
}

#[test]
fn crop_dialog_shows_its_actions_at_large_font_size() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut state = state(control("workspace", "column", "", json!({})));
    state.theme["font_pixels"] = json!(18);
    let mut dialog = control("dialog", "dialog", "Symbolbereich auswählen", json!({}));
    let mut contents = control("contents", "column", "", json!({}));
    let mut actions = control("actions", "row", "", json!({"dialog_actions":true}));
    actions.children = vec![
        control("reset", "button", "Auf Vollbild zurücksetzen", json!({})),
        control(
            "use",
            "button",
            "Auswahl verwenden",
            json!({"default":true}),
        ),
        control("cancel", "button", "Abbrechen", json!({})),
    ];
    contents.children = vec![
        control(
            "instructions",
            "label",
            "",
            json!({"text":
        "Ziehen Sie ein Rechteck um den zu verwendenden Bereich. Die Auswahl wird in das Symbol eingepasst, wobei das Seitenverhältnis erhalten bleibt.", "wrap":true}),
        ),
        control(
            "crop",
            "image_crop",
            "",
            json!({"width":384,"height":384,"selection":[96,96,192,192]}),
        ),
        control(
            "status",
            "label",
            "",
            json!({"text":"Ausgewählter Quellbereich: 192 x 192 Pixel"}),
        ),
        actions,
    ];
    dialog.children.push(contents);
    state.dialogs.push(dialog);
    apply_theme(&context, &state.theme);
    for _ in 0..4 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![],
        );
    }
    for id in ["reset", "use", "cancel"] {
        let control = view.rects.iter().find(|rect| rect.id == id).unwrap();
        assert!(
            control.rect[1] >= control.clip[1]
                && control.rect[1] + control.rect[3] <= control.clip[1] + control.clip[3],
            "{id}: {:?}, {:?}",
            control.rect,
            control.clip
        );
    }
}

#[test]
fn label_contents_margins_inset_the_text_from_its_pane_edge() {
    let mut split = control(
        "split",
        "split",
        "",
        json!({"horizontal":true,"sizes":[650,380]}),
    );
    let mut panel = control("panel", "column", "", json!({}));
    panel.children = vec![
        control("view", "viewport", "", json!({})),
        control(
            "status",
            "label",
            "",
            json!({"text":"Preparing the placement preview","wrap":true,
            "margins":[6,3,6,3]}),
        ),
    ];
    split.children = vec![
        panel,
        control("inspector", "label", "", json!({"text":"Inspector"})),
    ];
    let state = state(split);
    let context = egui::Context::default();
    context.set_pixels_per_point(1.5);
    let mut view = PresentationView::default();
    apply_theme(&context, &state.theme);
    let mut shapes = Vec::new();
    for _ in 0..3 {
        let mut output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(
                    egui::Pos2::ZERO,
                    egui::vec2(1200.0, 800.0),
                )),
                ..Default::default()
            },
            |ui| view.draw(ui, &state),
        );
        output.textures_delta.clear();
        shapes = output.shapes;
    }
    let portal = view.portals[0].rect;
    let (clip, text) = shapes
        .iter()
        .find_map(|shape| match &shape.shape {
            egui::epaint::Shape::Text(text) if text.galley.job.text.starts_with("Preparing") => {
                Some((shape.clip_rect, text))
            }
            _ => None,
        })
        .unwrap();
    assert!(
        (text.pos.x - (portal[0] + 6.0)).abs() < 0.5,
        "text {:?}, viewport {portal:?}",
        text.pos
    );
    assert!(
        text.pos.x - clip.min.x >= 5.5,
        "text {:?} clip {clip:?}",
        text.pos
    );
    assert!(
        text.pos.y >= portal[1] + portal[3] + 2.5,
        "the top margin is kept: {:?}",
        text.pos
    );
}

#[test]
fn wrapping_banner_label_in_row_grows_and_keeps_left_margin_inside_split_pane() {
    let mut split = control(
        "split",
        "split",
        "",
        json!({"horizontal":true,"sizes":[650,380]}),
    );
    let mut banner_label = control(
        "banner_label",
        "label",
        "",
        json!({
            "text": "Surface: Test Shell active (4.50 m, 1.50 m) for 2 surface emitter(s). Synthetic preview stand-in only; never exported and does not verify game target binding.",
            "wrap": true,
            "grow_x": true,
            "margins": [6, 2, 6, 2]
        }),
    );
    banner_label.stretch = 1;
    let mut banner_row = control("banner_row", "row", "", json!({"spacing": 6}));
    banner_row.children = vec![
        banner_label,
        control("use_shell", "button", "Use Test Shell", json!({})),
        control("spawn_shells", "button", "Spawn shells", json!({})),
    ];
    let mut viewport = control("view", "viewport", "", json!({}));
    viewport.stretch = 1;
    let mut panel = control("panel", "column", "", json!({}));
    panel.children = vec![banner_row, viewport];
    split.children = vec![
        panel,
        control("inspector", "label", "", json!({"text":"Inspector"})),
    ];
    let state = state(split);
    let context = egui::Context::default();
    context.set_pixels_per_point(1.5);
    let mut view = PresentationView::default();
    apply_theme(&context, &state.theme);
    let mut shapes = Vec::new();
    for _ in 0..3 {
        let mut output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(
                    egui::Pos2::ZERO,
                    egui::vec2(1200.0, 800.0),
                )),
                ..Default::default()
            },
            |ui| view.draw(ui, &state),
        );
        output.textures_delta.clear();
        shapes = output.shapes;
    }
    let portal = view.portals[0].rect;
    let (clip, text) = shapes
        .iter()
        .find_map(|shape| match &shape.shape {
            egui::epaint::Shape::Text(text)
                if text.galley.job.text.starts_with("Surface: Test Shell") =>
            {
                Some((shape.clip_rect, text))
            }
            _ => None,
        })
        .unwrap();
    assert!(
        text.pos.x - clip.min.x >= 5.5,
        "banner label should stay inset from clip edge: pos={:?}, clip={clip:?}",
        text.pos
    );
    assert!(
        text.galley.rect.width() > 300.0,
        "wrapping grow_x label should use available width beside buttons instead of 200px clamp: width={}",
        text.galley.rect.width()
    );
    assert!(
        text.pos.y + text.galley.rect.height() <= portal[1] + 1.0,
        "banner label should stay above the viewport: text_bottom={}, portal_top={}",
        text.pos.y + text.galley.rect.height(),
        portal[1]
    );
}

#[test]
fn custom_painted_pictures_fill_their_slot_and_keep_their_hint_over_them() {
    // New painting's Front view (2026-11-17): Qt draws the frame in paintEvent, so the
    // page gets that drawing as a picture with the view's hint label laid over it.
    let context = egui::Context::default();
    let hint = control(
        "hint",
        "label",
        "",
        json!({"text":"Choose the frame; it decides the painting's size.","wrap":true}),
    );
    let mut layout = control("", "column", "", json!({}));
    layout.children.push(hint);
    let mut picture = control(
        "front",
        "picture",
        "",
        json!({"image":"front-image","width":300,"height":400,"natural":[640,520],"min_width":280,"min_height":220,"grow_y":true}),
    );
    picture.children.push(layout);
    picture.stretch = 1;
    let mut tabs = control(
        "views",
        "tabs",
        "",
        json!({"selected":0,"tabs":[{"text":"Front view"},{"text":"3D view"}]}),
    );
    tabs.children.push(picture);
    let mut root = control("page", "column", "", json!({}));
    root.children = vec![
        tabs,
        control(
            "info",
            "label",
            "",
            json!({"text":"Picture area 0.86 x 1.38 m."}),
        ),
    ];
    let state = state(root);
    apply_theme(&context, &state.theme);
    let mut view = PresentationView::default();
    view.textures.insert(
        "front-image".into(),
        context.load_texture(
            "front-image",
            egui::ColorImage::filled([300, 400], Color32::BROWN),
            egui::TextureOptions::LINEAR,
        ),
    );
    for _ in 0..4 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(960.0, 720.0),
            vec![],
        );
    }
    assert!(view.errors.is_empty(), "{:?}", view.errors);
    let front = view.rects.iter().find(|rect| rect.id == "front").unwrap();
    let hint = view.rects.iter().find(|rect| rect.id == "hint").unwrap();
    let info = view.rects.iter().find(|rect| rect.id == "info").unwrap();
    assert!(
        front.rect[3] >= 500.0,
        "the picture fills its tab: {front:?}"
    );
    assert!(
        front.rect[2] >= 900.0,
        "the picture fills its tab: {front:?}"
    );
    assert!(
        front.rect[1] + front.rect[3] <= info.rect[1] + 1.0,
        "{front:?} {info:?}"
    );
    let hint_middle = hint.rect[1] + hint.rect[3] / 2.0;
    let front_middle = front.rect[1] + front.rect[3] / 2.0;
    assert!(
        (hint_middle - front_middle).abs() < 40.0,
        "the hint sits over the picture's middle: {hint:?} {front:?}"
    );
}

#[test]
fn a_picture_that_does_not_grow_keeps_its_qt_height() {
    let context = egui::Context::default();
    let mut root = control("page", "column", "", json!({}));
    root.children = vec![
        control(
            "badge",
            "picture",
            "",
            json!({"image":"badge-image","width":40,"height":40,"natural":[60,48],"min_height":20,"grow_y":false}),
        ),
        control("after", "button", "Next", json!({})),
    ];
    let state = state(root);
    apply_theme(&context, &state.theme);
    let mut view = PresentationView::default();
    for _ in 0..3 {
        frame(
            &context,
            &mut view,
            &state,
            egui::vec2(640.0, 480.0),
            vec![],
        );
    }
    assert!(view.errors.is_empty(), "{:?}", view.errors);
    let badge = view.rects.iter().find(|rect| rect.id == "badge").unwrap();
    assert_eq!(badge.rect[3], 48.0, "{badge:?}");
}

#[test]
fn icon_rows_are_as_tall_as_their_icons_and_their_wrapped_text() {
    // New painting's frame list: 72 px thumbnails beside two lines of sizes. Rows with
    // small icons stay one line, as before.
    let mut heights = Vec::new();
    for (icon, font, window) in [
        (None, 14.0, 480.0),
        (Some(20), 14.0, 480.0),
        (Some(72), 14.0, 480.0),
        (Some(72), 22.0, 250.0),
    ] {
        let context = egui::Context::default();
        let mut props = json!({"total":3,
            "columns":[{"index":0,"text":"","width":200,"stretch":true}]});
        if let Some(icon) = icon {
            props["icon_size"] = json!([icon, icon]);
        }
        let mut table = control("frames", "table", "", props);
        table.props["rows"] = json!(
            (0..3)
                .map(|index| json!({"path":[index], "cells":[{
                    "text":format!("0.86 x 1.38 m\npicture 0.70 x 1.2{index} m"),
                    "enabled":true,"selectable":true,"image":"thumb"}]}))
                .collect::<Vec<_>>()
        );
        let mut root = control("page", "column", "", json!({}));
        root.children = vec![table, control("after", "button", "Add", json!({}))];
        let mut state = state(root);
        state.theme["font_pixels"] = json!(font);
        apply_theme(&context, &state.theme);
        let mut view = PresentationView::default();
        view.textures.insert(
            "thumb".into(),
            context.load_texture(
                "thumb",
                egui::ColorImage::filled([72, 72], Color32::BROWN),
                egui::TextureOptions::LINEAR,
            ),
        );
        for _ in 0..4 {
            frame(
                &context,
                &mut view,
                &state,
                egui::vec2(window, 900.0),
                vec![],
            );
        }
        assert!(view.errors.is_empty(), "{:?}", view.errors);
        let table = view.rects.iter().find(|rect| rect.id == "frames").unwrap();
        let after = view.rects.iter().find(|rect| rect.id == "after").unwrap();
        assert!(
            table.rect[1] + table.rect[3] <= after.rect[1] + 1.0,
            "{table:?} {after:?}"
        );
        heights.push(table.rect[3]);
    }
    assert!(
        heights[0] < 3.0 * 76.0,
        "rows without icons stay one control tall: {heights:?}"
    );
    assert_eq!(
        heights[1], heights[0],
        "rows with small icons stay one control tall: {heights:?}"
    );
    assert!(
        heights[2] >= 3.0 * 76.0,
        "icon rows fit their 72 px icons: {heights:?}"
    );
    assert!(
        heights[3] > heights[2] + 3.0 * 8.0,
        "a narrow list with a large font grows its rows to the wrapped text: {heights:?}"
    );
}

#[test]
fn model_placement_preview_status_is_not_clipped_above_footer() {
    fn render_shapes(
        context: &egui::Context,
        view: &mut PresentationView,
        state: &State,
        size: Vec2,
    ) -> Vec<egui::epaint::ClippedShape> {
        let mut output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(egui::Pos2::ZERO, size)),
                ..Default::default()
            },
            |ui| view.draw(ui, state),
        );
        output.textures_delta.clear();
        output.shapes
    }

    fn build_state(status_text: &str, with_reference: bool, font_pixels: f32) -> State {
        let mut header = control(
            "header",
            "steps",
            "",
            json!({
                "selected": 2,
                "steps": [
                    {"text": "Template", "state": "completed"},
                    {"text": "Identity", "state": "completed"},
                    {"text": "Model & Placement", "state": "active"},
                    {"text": "Stats, Perks & Prices", "state": "pending"},
                    {"text": "Visual Effects", "state": "pending"},
                    {"text": "Placement", "state": "pending"},
                    {"text": "Output", "state": "pending"}
                ]
            }),
        );
        header.slot = "header".into();

        let mut gizmo_row = control("", "row", "", json!({}));
        for (id, label, checked) in [
            ("move", "Move", true),
            ("rotate", "Rotate", false),
            ("scale", "Scale", false),
            ("frame", "Frame", false),
        ] {
            gizmo_row.children.push(control(
                id,
                "button",
                label,
                json!({"checkable": label != "Frame", "checked": checked, "image": "tool-icon"}),
            ));
        }
        gizmo_row.children.push(control(
            "show-gizmo",
            "check",
            "Show gizmo",
            json!({"checkable": true, "checked": true}),
        ));
        let mut gizmo_toolbar = control("", "column", "", json!({}));
        gizmo_toolbar.children.push(gizmo_row);

        let mut viewport = control("viewport", "viewport", "", json!({"min_height": 260}));
        viewport.props["grow_x"] = json!(true);
        viewport.props["grow_y"] = json!(true);
        let mut scene_split = control(
            "",
            "split",
            "",
            json!({"horizontal": true, "grow_x": true, "sizes": [720]}),
        );
        scene_split.name = "ScenePanelRow".into();
        scene_split.stretch = 1;
        scene_split.children.push(viewport);

        let mut preview_inner = control("", "column", "", json!({}));
        preview_inner.stretch = 1;
        preview_inner.children = vec![gizmo_toolbar, scene_split];

        let mut preview_group =
            control("", "group", "", json!({"plain": true, "checkable": false}));
        preview_group.stretch = 1;
        preview_group.children.push(preview_inner);

        let mut view_choice = control(
            "view-mode",
            "choice",
            "",
            json!({
                "text": "Overlay with template (not exported)",
                "selected": 0,
                "grow_x": true,
                "options": [
                    {"index": 0, "text": "Overlay with template (not exported)", "enabled": true}
                ]
            }),
        );
        view_choice.props["grow_x"] = json!(true);

        let mut view_row = control("", "row", "", json!({}));
        view_row.children = vec![
            control("", "label", "", json!({"text": "View:"})),
            view_choice,
            control(
                "grid",
                "check",
                "Grid",
                json!({"checkable": true, "checked": true}),
            ),
            control(
                "dark",
                "check",
                "Dark mode",
                json!({"checkable": true, "checked": false}),
            ),
        ];
        let mut view_toolbar = control("", "column", "", json!({}));
        view_toolbar.children.push(view_row);

        let mut actions_row = control("", "row", "", json!({}));
        actions_row.children = vec![
            control("refresh", "button", "Refresh preview", json!({})),
            control("capture", "button", "Capture icon…", json!({})),
        ];

        let mut preview_controls = control(
            "preview-controls",
            "group",
            "Preview",
            json!({"plain": false}),
        );
        preview_controls.stretch = 3;
        preview_controls.children = vec![
            control(
                "show-character",
                "check",
                "Show the character",
                json!({"checkable": true, "checked": false}),
            ),
            view_toolbar,
            actions_row,
            control(
                "preview-status",
                "label",
                "",
                json!({"text": status_text, "wrap": true}),
            ),
        ];

        let mut preview_options = control("", "column", "", json!({}));
        preview_options.name = "new_item_preview_options".into();
        preview_options.children.push(preview_controls);

        if with_reference {
            let mut ref_row_1 = control("", "row", "", json!({}));
            ref_row_1.children.push(control(
                "browse-ref",
                "button",
                "Browse installed models…",
                json!({}),
            ));
            let mut ref_row_2 = control("", "row", "", json!({}));
            ref_row_2.children = vec![
                control(
                    "show-ref",
                    "check",
                    "Show fitting reference",
                    json!({"checkable": true}),
                ),
                control("clear-ref", "button", "Clear reference", json!({})),
            ];
            let mut ref_group = control(
                "ref-group",
                "group",
                "Fitting reference — preview only",
                json!({"plain": false}),
            );
            ref_group.stretch = 2;
            ref_group.children = vec![ref_row_1, ref_row_2];
            preview_options.children.push(ref_group);
        }

        let mut preview_column = control("", "column", "", json!({}));
        preview_column.children = vec![preview_group, preview_options];

        let mut inspector = control("inspector", "scroll", "", json!({}));
        inspector.children.push(control(
            "inspector-group",
            "group",
            "Model",
            json!({"plain": false}),
        ));

        let mut split = control(
            "split",
            "split",
            "",
            json!({"horizontal": true, "sizes": [800, 470]}),
        );
        split.name = "new_item_model_workspace_splitter".into();
        split.slot = "body".into();
        split.children = vec![preview_column, inspector];

        let mut back = control("back", "button", "Back", json!({}));
        back.slot = "back".into();
        let mut hint = control("hint", "label", "", json!({"text": "Step 3 of 7"}));
        hint.slot = "hint".into();
        let mut next = control("next", "button", "Continue", json!({"primary": true}));
        next.slot = "next".into();

        let mut root = control("workspace", "workspace", "", json!({}));
        root.children = vec![header, split, back, hint, next];

        let mut s = state(root);
        s.theme["font_pixels"] = json!(font_pixels);
        s
    }

    let cases = [
        (
            "Full textures loaded.",
            false,
            12.0,
            egui::vec2(1280.0, 720.0),
        ),
        (
            "Full textures loaded.",
            false,
            12.0,
            egui::vec2(1600.0, 900.0),
        ),
        (
            "Full textures loaded.",
            false,
            14.0,
            egui::vec2(1440.0, 900.0),
        ),
        (
            "Full textures loaded.",
            false,
            14.0,
            egui::vec2(1280.0, 600.0),
        ),
        (
            "Full textures loaded.",
            false,
            18.0,
            egui::vec2(1440.0, 900.0),
        ),
        (
            "Icon taken from the view: 512 x 512. Fast textures are visible; loading full textures for every selected part.",
            false,
            14.0,
            egui::vec2(1280.0, 720.0),
        ),
        (
            "Full textures loaded.",
            true,
            12.0,
            egui::vec2(1440.0, 900.0),
        ),
        (
            "Full textures loaded.",
            true,
            14.0,
            egui::vec2(1280.0, 720.0),
        ),
    ];

    for (status_text, with_reference, font_pixels, size) in cases {
        let context = egui::Context::default();
        let s = build_state(status_text, with_reference, font_pixels);
        apply_theme(&context, &s.theme);
        let mut view = PresentationView::default();
        view.textures.insert(
            "tool-icon".into(),
            context.load_texture(
                "tool-icon",
                egui::ColorImage::filled([20, 20], Color32::WHITE),
                egui::TextureOptions::LINEAR,
            ),
        );

        let prefix = &status_text[..status_text.len().min(12)];
        for frame_index in 0..4 {
            let shapes = render_shapes(&context, &mut view, &s, size);
            assert!(view.errors.is_empty(), "{:?}", view.errors);
            if frame_index == 0 || frame_index == 3 {
                let status_rect = view
                    .rects
                    .iter()
                    .find(|rect| rect.id == "preview-status")
                    .expect("preview-status must be laid out");
                assert!(
                    status_rect.rect[1] + status_rect.rect[3]
                        <= status_rect.clip[1] + status_rect.clip[3] + 0.5,
                    "frame {frame_index} ({size:?}, {font_pixels}px, ref={with_reference}): preview-status clipped by clip rect: rect={:?} clip={:?}",
                    status_rect.rect,
                    status_rect.clip
                );

                let (clip, text) = shapes
                    .iter()
                    .find_map(|shape| match &shape.shape {
                        egui::epaint::Shape::Text(text)
                            if text.galley.job.text.starts_with(prefix) =>
                        {
                            Some((shape.clip_rect, text))
                        }
                        _ => None,
                    })
                    .expect("preview-status text shape must be painted");
                assert!(
                    text.pos.y + text.galley.size().y <= clip.max.y + 0.5,
                    "frame {frame_index} ({size:?}, {font_pixels}px, ref={with_reference}): text bottom {} exceeds clip.max.y {} (pos={:?}, galley={:?})",
                    text.pos.y + text.galley.size().y,
                    clip.max.y,
                    text.pos,
                    text.galley.size()
                );

                let portal = view.portals[0].rect;
                assert!(
                    portal[1] + portal[3] <= status_rect.rect[1] + 0.5,
                    "viewport {portal:?} overlaps preview-status {:?}",
                    status_rect.rect
                );
                // The step counter shows only when the buttons stand under the page.
                let Some(hint) = view.rects.iter().find(|rect| rect.id == "hint") else {
                    let bottom = status_rect.rect[1] + status_rect.rect[3];
                    assert!(bottom <= size.y + 0.5, "{bottom} is below {size:?}");
                    continue;
                };
                assert!(
                    status_rect.rect[1] + status_rect.rect[3] <= hint.rect[1] + 0.5,
                    "preview-status {:?} overlaps footer hint {:?}",
                    status_rect.rect,
                    hint.rect
                );
                assert!(
                    hint.rect[1] + hint.rect[3] <= size.y + 0.5,
                    "footer hint {:?} must stay inside window {size:?}",
                    hint.rect
                );
            }
        }
    }
}

#[test]
fn progress_bar_omits_zero_percent_fill_and_hidden_text() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut root = control("root", "column", "", json!({}));
    root.children = vec![
        control(
            "thin-zero",
            "progress",
            "",
            json!({"value": 0, "minimum": 0, "maximum": 4, "text": "", "text_visible": false, "height": 6, "indeterminate": false}),
        ),
        control(
            "text-zero",
            "progress",
            "",
            json!({"value": 0, "minimum": 0, "maximum": 100, "text": "0%", "text_visible": true, "indeterminate": false}),
        ),
        control(
            "half",
            "progress",
            "",
            json!({"value": 50, "minimum": 0, "maximum": 100, "text": "50%", "text_visible": true, "indeterminate": false}),
        ),
        control(
            "busy",
            "progress",
            "",
            json!({"text": "", "indeterminate": true}),
        ),
    ];
    let mut state = state(root);
    state.theme["accent"] = json!("#3daee9");
    apply_theme(&context, &state.theme);
    let accent = Color32::from_hex("#3daee9").unwrap();
    let mut shapes = Vec::new();
    for _ in 0..2 {
        let mut output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(
                    egui::Pos2::ZERO,
                    egui::vec2(400.0, 260.0),
                )),
                ..Default::default()
            },
            |ui| view.draw(ui, &state),
        );
        output.textures_delta.clear();
        shapes = output.shapes;
    }
    assert!(view.errors.is_empty(), "{:?}", view.errors);

    let thin = view.rects.iter().find(|r| r.id == "thin-zero").unwrap();
    assert!(
        (thin.rect[3] - 6.0).abs() <= 0.5,
        "expected ~6px height, got {:?}",
        thin.rect
    );
    let thin_rect = egui::Rect::from_min_size(
        egui::pos2(thin.rect[0], thin.rect[1]),
        egui::vec2(thin.rect[2], thin.rect[3]),
    );

    let text_zero = view.rects.iter().find(|r| r.id == "text-zero").unwrap();
    let text_zero_rect = egui::Rect::from_min_size(
        egui::pos2(text_zero.rect[0], text_zero.rect[1]),
        egui::vec2(text_zero.rect[2], text_zero.rect[3]),
    );

    let half = view.rects.iter().find(|r| r.id == "half").unwrap();
    let half_rect = egui::Rect::from_min_size(
        egui::pos2(half.rect[0], half.rect[1]),
        egui::vec2(half.rect[2], half.rect[3]),
    );

    let has_accent_rect_in = |bounds: egui::Rect| {
        shapes.iter().any(|clipped| match &clipped.shape {
            egui::epaint::Shape::Rect(rect) => rect.fill == accent && bounds.intersects(rect.rect),
            _ => false,
        })
    };
    assert!(
        !has_accent_rect_in(thin_rect),
        "0% thin bar must not paint an accent dot"
    );
    assert!(
        !has_accent_rect_in(text_zero_rect),
        "0% text bar must not paint an accent dot"
    );
    assert!(
        has_accent_rect_in(half_rect),
        "50% bar must paint accent fill"
    );

    let texts_in = |bounds: egui::Rect| -> Vec<String> {
        shapes
            .iter()
            .filter_map(|clipped| match &clipped.shape {
                egui::epaint::Shape::Text(text) if bounds.contains(text.pos) => {
                    Some(text.galley.job.text.clone())
                }
                _ => None,
            })
            .collect()
    };
    assert!(
        texts_in(thin_rect).is_empty(),
        "hidden-text progress bar must not draw 0%"
    );
    assert!(texts_in(text_zero_rect).iter().any(|t| t == "0%"));
    assert!(texts_in(half_rect).iter().any(|t| t == "50%"));
}

/// A page like Create New Item: numbered steps, and Back and Continue.
fn stepped_page(body: Node) -> State {
    let steps: Vec<_> = ["Template", "Identity", "Model & Placement", "Output"]
        .map(|text| json!({"text":text,"state":"completed"}))
        .into();
    let mut header = control("steps", "steps", "", json!({"selected":1,"steps":steps}));
    let mut back = control("back", "button", "Back", json!({}));
    let mut next = control("next", "button", "Continue", json!({"primary":true}));
    let mut body = body;
    for (node, slot) in [
        (&mut header, "header"),
        (&mut back, "back"),
        (&mut next, "next"),
        (&mut body, "body"),
    ] {
        node.slot = slot.into();
    }
    let mut root = control("workspace", "workspace", "", json!({}));
    root.children = vec![header, body, back, next];
    state(root)
}

fn shown(view: &PresentationView, id: &str) -> [f32; 4] {
    view.rects
        .iter()
        .find(|rect| rect.id == id)
        .unwrap_or_else(|| panic!("{id} is not drawn"))
        .rect
}

#[test]
fn back_and_continue_stand_beside_the_steps_and_go_below_when_there_is_no_room() {
    let page = stepped_page(control("text", "label", "", json!({"text":"Body"})));
    for (width, beside) in [(1155.0, true), (330.0, false)] {
        let context = egui::Context::default();
        apply_theme(&context, &page.theme);
        let mut view = PresentationView::default();
        let size = egui::vec2(width, 600.0);
        for _ in 0..3 {
            frame(&context, &mut view, &page, size, vec![]);
        }
        let (steps, next) = (shown(&view, "steps"), shown(&view, "next"));
        let level = (steps[1] - next[1]).abs() < 1.0;
        assert_eq!(level, beside, "{width}: {steps:?} {next:?}");
        assert!(next[0] + next[2] <= width && next[1] + next[3] <= 600.0);
        assert_eq!(steps[3], next[3], "the steps are as tall as the buttons");
    }
}

#[test]
fn every_button_and_field_has_the_height_the_host_sends() {
    let mut root = control("column", "column", "", json!({}));
    root.children = vec![
        control("button", "button", "Build", json!({})),
        control("text", "text", "", json!({"text":"Name"})),
        control("number", "number", "", json!({"value":1,"maximum":9})),
        control("choice", "choice", "", json!({"text":"All"})),
        control("check", "check", "Show", json!({})),
    ];
    let mut page = state(root);
    page.theme["font_pixels"] = json!(12);
    page.theme["layout_metrics"] = json!({"control_height":24,"frame_pad":[8,2]});
    let context = egui::Context::default();
    apply_theme(&context, &page.theme);
    let mut view = PresentationView::default();
    for _ in 0..3 {
        frame(&context, &mut view, &page, egui::vec2(600.0, 400.0), vec![]);
    }
    for id in ["button", "text", "number", "choice", "check"] {
        assert_eq!(shown(&view, id)[3], 24.0, "{id}");
    }
}

#[test]
fn a_side_pane_is_wide_enough_for_its_fields_until_the_user_drags_it() {
    let mut fields = control("fields", "column", "", json!({}));
    fields.children = vec![control(
        "wide",
        "button",
        "Update the preview of this item",
        json!({}),
    )];
    let list = control("list", "column", "", json!({}));
    let mut split = control(
        "split",
        "split",
        "",
        json!({"horizontal":true,"sizes":[900,40],"indices":[0,1]}),
    );
    split.children = vec![list, fields];
    let page = state(split);
    let context = egui::Context::default();
    apply_theme(&context, &page.theme);
    let mut view = PresentationView::default();
    for _ in 0..3 {
        frame(
            &context,
            &mut view,
            &page,
            egui::vec2(1000.0, 600.0),
            vec![],
        );
    }
    let button = shown(&view, "wide");
    assert!(button[0] + button[2] <= 1000.0, "{button:?}");
    assert!(button[3] <= 30.0, "the label is on one line: {button:?}");
}

/// Draws `root` until it has settled and gives the view back.
fn settled(root: Node, size: Vec2) -> PresentationView {
    let page = state(root);
    let context = egui::Context::default();
    apply_theme(&context, &page.theme);
    let mut view = PresentationView::default();
    for _ in 0..5 {
        frame(&context, &mut view, &page, size, vec![]);
    }
    view
}

fn list(id: &str, names: &[&str], props: Value) -> Node {
    let rows: Vec<_> = names
        .iter()
        .enumerate()
        .map(|(row, name)| json!({"path":[row],"cells":[{"text":name},{"text":"1"}]}))
        .collect();
    let mut table = control(
        id,
        "table",
        "",
        json!({"rows":rows,"offset":0,"end":names.len(),"total":names.len(),
            "columns":[{"index":0,"text":"Name","width":100},{"index":1,"text":"Parts","width":40}]}),
    );
    for (key, value) in props.as_object().unwrap() {
        table.props[key] = value.clone();
    }
    table.stretch = 1;
    table
}

#[test]
fn a_scroll_area_filled_to_the_pixel_does_not_shake() {
    // At 150 % the shop list was a third of a pixel taller than its room: its scroll bar came,
    // the list got shorter beside it, the bar went, and everything under the list jumped.
    let area = 400.0;
    for scale in [1.0, 1.25, 1.5, 1.75, 2.0] {
        for (free, beside_bar) in [
            (area + 0.33, area - 4.0),
            (area + 1.5, area + 1.5),
            (area + 30.0, area - 30.0),
            (area - 30.0, area + 30.0),
            (area + 60.0, area + 90.0),
        ] {
            let context = egui::Context::default();
            // The page's own style: a scroll bar takes room from the contents.
            apply_theme(&context, &json!({"font_pixels":12}));
            context.set_pixels_per_point(scale);
            let mut widths = vec![];
            for _ in 0..80 {
                let input = egui::RawInput {
                    screen_rect: Some(egui::Rect::from_min_size(
                        egui::Pos2::ZERO,
                        egui::vec2(600.0, 500.0),
                    )),
                    ..Default::default()
                };
                let mut output = context.run_ui(input, |ui| {
                    let whole = ui.available_width();
                    let scroll = egui::ScrollArea::vertical()
                        .auto_shrink([false, false])
                        .max_height(area);
                    widths.push(steady_scroll(ui, "shake", scroll, |ui| {
                        let width = ui.available_width();
                        let height = if width < whole { beside_bar } else { free };
                        ui.allocate_space(Vec2::new(width, height));
                        width
                    }));
                });
                output.textures_delta.clear();
            }
            let last = widths[79];
            assert!(
                widths[20..].iter().all(|width| *width == last),
                "{scale} {free} {beside_bar}: {:?}",
                &widths[60..]
            );
        }
    }
}

#[test]
fn a_kept_pane_keeps_its_width_and_the_view_beside_it_gets_the_rest() {
    let page = |props: Value| {
        let mut form = control("form", "column", "", json!({}));
        form.children = vec![control("name", "text", "", json!({"text":"Wolf"}))];
        let mut split = control(
            "split",
            "split",
            "",
            json!({"horizontal":true,"sizes":[700,500],"indices":[0,1],"keep":[[0,400]]}),
        );
        for (key, value) in props.as_object().unwrap() {
            split.props[key] = value.clone();
        }
        split.children = vec![form, control("view", "viewport", "", json!({}))];
        split
    };
    let width = |props: Value, window: f32| {
        let view = settled(page(props), egui::vec2(window, 800.0));
        (shown(&view, "name")[2], shown(&view, "view"))
    };
    let (small, _) = width(json!({}), 1100.0);
    let (large, view) = width(json!({}), 2270.0);
    assert_eq!(small, large, "a wider window gives the form nothing");
    assert!(view[2] > 1800.0, "the view gets it: {view:?}");
    assert!(view[3] > 700.0, "in the full height: {view:?}");
    let (tight, _) = width(json!({}), 720.0);
    assert!(
        tight < small && tight > 250.0,
        "both shrink in a small window: {tight}"
    );
    let (dragged, _) = width(json!({"user_sized":true,"sizes":[900,1370]}), 2270.0);
    assert!(
        dragged > 700.0,
        "the width the user dragged it to stays: {dragged}"
    );
}

#[test]
fn the_list_of_a_view_stands_where_it_leaves_the_view_the_larger_room() {
    let page = |names: &[&str]| {
        let mut parts = control("parts", "column", "", json!({}));
        parts.children = vec![
            list("list", names, json!({"fit_rows":true})),
            control("all", "button", "Show all", json!({})),
        ];
        let mut split = control(
            "row",
            "split",
            "",
            json!({"horizontal":true,"sizes":[600,280],"indices":[0,1],"beside_view":true}),
        );
        split.children = vec![control("view", "viewport", "", json!({})), parts];
        split
    };
    let names = ["cd_phw_02_sword_blade_0110", "cd_phw_02_sword_handle_0110"];
    let wide = settled(page(&names), egui::vec2(1500.0, 800.0));
    let (view, list_rect) = (shown(&wide, "view"), shown(&wide, "list"));
    assert!(list_rect[0] >= view[0] + view[2], "{view:?} {list_rect:?}");
    assert!(view[2] > 1050.0 && view[3] > 750.0, "{view:?}");
    let high = settled(page(&names), egui::vec2(500.0, 800.0));
    let (view, list_rect, all) = (
        shown(&high, "view"),
        shown(&high, "list"),
        shown(&high, "all"),
    );
    assert!(list_rect[1] >= view[1] + view[3], "{view:?} {list_rect:?}");
    assert!(
        view[3] > 620.0,
        "two rows take the view little height: {view:?}"
    );
    assert!(all[1] + all[3] <= 800.0, "{all:?}");
    let many: Vec<String> = (0..60).map(|part| format!("part_{part}")).collect();
    let many: Vec<&str> = many.iter().map(String::as_str).collect();
    let full = settled(page(&many), egui::vec2(500.0, 800.0));
    assert!(shown(&full, "view")[3] > 440.0, "a long list scrolls");
}

#[test]
fn what_follows_a_short_table_stands_right_under_its_rows() {
    for (fit, near) in [(true, true), (false, false)] {
        let mut column = control("column", "column", "", json!({}));
        let props = json!({"fit_rows":fit,"headers":true});
        column.children = vec![
            list("values", &["Bounty", "Fine"], props),
            control("set", "button", "Set value", json!({})),
        ];
        let view = settled(column, egui::vec2(900.0, 800.0));
        let (table, button) = (shown(&view, "values"), shown(&view, "set"));
        assert_eq!(button[1] < 160.0, near, "{table:?} {button:?}");
        assert!(button[1] >= table[1] + table[3], "{table:?} {button:?}");
    }
}

#[test]
fn fields_stop_at_a_readable_width_on_a_wide_page() {
    let mut row = control("row", "row", "", json!({}));
    let mut searched = control("search", "text", "", json!({"text":"","grow_x":true}));
    searched.stretch = 1;
    row.children = vec![searched, control("go", "button", "Go", json!({}))];
    let mut column = control("column", "column", "", json!({}));
    column.children = vec![
        control("choice", "choice", "", json!({"text":"Template"})),
        control("text", "text", "", json!({"text":"Name"})),
        row,
    ];
    let view = settled(column, egui::vec2(2270.0, 800.0));
    assert!(shown(&view, "choice")[2] <= 600.0);
    assert!(shown(&view, "text")[2] <= 760.0);
    let (search, go) = (shown(&view, "search"), shown(&view, "go"));
    assert!(search[2] > 500.0 && search[2] <= 760.0, "{search:?}");
    assert!(
        go[0] - (search[0] + search[2]) < 20.0,
        "the button stays beside its field: {search:?} {go:?}"
    );
}

#[test]
fn a_long_name_is_shortened_before_a_short_word_beside_it() {
    let context = egui::Context::default();
    let long = "a_name_that_is_much_longer_than_the_room_this_narrow_list_has_for_it";
    let page = state(list("effects", &[long], json!({"headers":true})));
    apply_theme(&context, &page.theme);
    let mut view = PresentationView::default();
    let input = || egui::RawInput {
        screen_rect: Some(egui::Rect::from_min_size(
            egui::Pos2::ZERO,
            egui::vec2(300.0, 300.0),
        )),
        ..Default::default()
    };
    let mut page = page;
    page.root.props["rows"][0]["cells"][1]["text"] = json!("Unknown");
    let mut texts = vec![];
    for _ in 0..3 {
        let mut output = context.run_ui(input(), |ui| view.draw(ui, &page));
        output.textures_delta.clear();
        texts = output
            .shapes
            .iter()
            .filter_map(|shape| match &shape.shape {
                egui::Shape::Text(text) => {
                    let shown: String = text
                        .galley
                        .rows
                        .iter()
                        .flat_map(|row| row.glyphs.iter().map(|glyph| glyph.chr))
                        .collect();
                    Some(shown)
                }
                _ => None,
            })
            .collect();
    }
    assert!(texts.iter().any(|text| text == "Unknown"), "{texts:?}");
    assert!(texts.iter().any(|text| text.ends_with('…')), "{texts:?}");
}

/// Tabs of two pages, the first open, over `children`.
fn two_pages(children: Vec<Node>, props: Value) -> Node {
    let mut tabs = control(
        "tabs",
        "tabs",
        "",
        json!({"selected":0,"tabs":[{"text":"Shops"},{"text":"Recipes"}]}),
    );
    for (key, value) in props.as_object().unwrap() {
        tabs.props[key] = value.clone();
    }
    tabs.children = children;
    tabs
}

#[test]
fn the_names_of_pages_stay_in_their_place_from_one_page_to_the_next() {
    let place = |page: Node| {
        let mut split = control(
            "split",
            "split",
            "",
            json!({"horizontal":true,"sizes":[900,300],"indices":[0,1]}),
        );
        split.children = vec![
            two_pages(vec![page], json!({})),
            control("summary", "label", "", json!({"text":"Summary"})),
        ];
        shown(&settled(split, egui::vec2(1200.0, 800.0)), "tabs")
    };
    let field = || control("name", "text", "", json!({"text":"Wolf"}));
    // One page is a plain form, the other brings a panel, the third has two beside each other.
    let mut group = control("group", "group", "Shop", json!({}));
    group.children = vec![field()];
    let mut panes = control(
        "panes",
        "split",
        "",
        json!({"horizontal":true,"sizes":[400,400],"indices":[0,1]}),
    );
    panes.children = vec![field(), control("view", "viewport", "", json!({}))];
    let form = place(field());
    assert_eq!(form, place(group));
    assert_eq!(form, place(panes));
}

#[test]
fn open_pages_beside_each_other_keep_their_widths_and_need_no_names_above() {
    let field = |id: &str| control(id, "text", "", json!({"text":"Wolf"}));
    let open = |pages: usize| {
        let mut panes = control(
            "pages",
            "split",
            "",
            json!({"horizontal":true,"still":true,"sizes":[790,610,330],"indices":[0,1,2],
                "keep":[[0,790],[1,610]]}),
        );
        panes.children = vec![field("shops"), field("recipes"), field("groups")];
        settled(
            two_pages(vec![panes], json!({"open_pages":pages})),
            egui::vec2(1780.0, 800.0),
        )
    };
    let view = open(2);
    let (recipes, groups) = (shown(&view, "recipes")[0], shown(&view, "groups")[0]);
    assert!(
        (recipes - shown(&view, "shops")[0] - 798.0).abs() < 12.0,
        "{recipes}"
    );
    assert!(
        (groups - recipes - 618.0).abs() < 12.0,
        "{recipes} {groups}"
    );
    let named = |view: &PresentationView| view.rects.iter().any(|rect| rect.id == "tabs");
    assert!(!named(&view), "both pages are open");
    assert!(named(&open(1)));
}

#[test]
fn a_long_choice_ends_in_dots_until_someone_types_in_it() {
    let context = egui::Context::default();
    let mut view = PresentationView::default();
    let mut material = control(
        "material",
        "choice",
        "",
        json!({"text": "Copper (Money_Copper) with a very long description", "editable": true}),
    );
    material.revision = 1;
    let mut shown = Vec::new();
    for _ in 0..2 {
        let mut output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(egui::Rect::from_min_size(
                    egui::Pos2::ZERO,
                    Vec2::new(200.0, 60.0),
                )),
                ..Default::default()
            },
            |ui| view.choice(ui, &material),
        );
        output.textures_delta.clear();
        shown = output
            .shapes
            .iter()
            .filter_map(|shape| match &shape.shape {
                egui::Shape::Text(text) => Some(text.galley.text().to_owned()),
                _ => None,
            })
            .collect();
    }
    assert!(
        shown
            .iter()
            .any(|text| text.starts_with("Copper (") && text.ends_with('…')),
        "{shown:?}"
    );
    assert!(view.inputs.is_empty());
    assert_eq!(
        view.edit_text("material", 1, material.text("text")),
        material.text("text")
    );
}

#[test]
fn the_chosen_row_of_a_list_stays_in_view_when_the_list_gets_shorter() {
    let context = egui::Context::default();
    let page = |chosen: usize| {
        let mut table = control(
            "list",
            "table",
            "",
            json!({"total":60,"headers":true,"columns":[{"index":0,"text":"Name","width":200}]}),
        );
        table.stretch = 1;
        table.props["rows"] = json!(
            (0..60)
                .map(|index| json!({"path":[index],"cells":[
                    {"text":format!("Sword {index}"),"enabled":true,"selected":index == chosen}]}))
                .collect::<Vec<_>>()
        );
        table
    };
    let mut view = PresentationView::default();
    let mut place = |table: &Node, height: f32| {
        let page = state(table.clone());
        apply_theme(&context, &page.theme);
        for _ in 0..3 {
            frame(
                &context,
                &mut view,
                &page,
                egui::vec2(400.0, height),
                vec![],
            );
        }
        let row = context.data(|data| data.get_temp::<egui::Rangef>(chosen_row_id(table)));
        (row.unwrap(), height)
    };
    let seen = |(row, height): (egui::Rangef, f32)| row.min > 0.0 && row.max <= height;
    // The row that was clicked at the lower end is still there once details take room under it.
    let clicked = place(&page(20), 700.0);
    assert!(seen(clicked), "{clicked:?}");
    let shorter = place(&page(20), 300.0);
    assert!(seen(shorter), "{shorter:?}");
    // A row chosen from elsewhere is brought into view, and taller lists move nothing.
    let elsewhere = place(&page(55), 300.0);
    assert!(seen(elsewhere), "{elsewhere:?}");
}

#[test]
fn pages_behind_the_advanced_fold_stay_inside_a_narrow_pane() {
    let page = |open: bool, width: f32| {
        let tab = |text: &str, advanced: bool| json!({"text":text,"advanced":advanced,"visible":open || !advanced});
        let mut fold = control(
            "fold",
            "button",
            if open { "▾ Advanced" } else { "▸ Advanced" },
            json!({}),
        );
        fold.name = "cdmw_advanced_tabs".into();
        let field = control("name", "text", "", json!({"text":"Wolf"}));
        let mut tabs = two_pages(vec![field], json!({"trailing":[fold]}));
        tabs.props["tabs"] = json!([
            tab("Placement", false),
            tab("Look", false),
            tab("Layers", true),
            tab("Emitters", true),
            tab("Saved", false),
            tab("Stage", true)
        ]);
        tabs.props["selected"] = json!(4);
        settled(tabs, egui::vec2(width, 600.0))
    };
    let names = |view: &PresentationView| -> Vec<[f32; 4]> {
        view.rects
            .iter()
            .filter(|rect| rect.id == "tabs")
            .map(|rect| rect.rect)
            .collect()
    };
    for width in [260.0, 330.0, 380.0, 420.0, 480.0, 1200.0] {
        let (closed, open) = (page(false, width), page(true, width));
        assert_eq!(names(&closed).len(), 3);
        assert_eq!(names(&open).len(), 6);
        for view in [&closed, &open] {
            for rect in &view.rects {
                let [x, _, wide, _] = rect.rect;
                assert!(
                    x >= 0.0 && x + wide <= width + 0.5,
                    "{width}: {} {:?} ends outside",
                    rect.id,
                    rect.rect
                );
            }
        }
        let (before, after) = (shown(&closed, "fold"), shown(&open, "fold"));
        assert_eq!(
            before[..2],
            after[..2],
            "{width}: the fold stays under the pointer"
        );
        // The names behind the fold stand on one line, where they have the room for it.
        let folded: Vec<f32> = names(&open)[3..].iter().map(|rect| rect[1]).collect();
        assert!(
            folded.iter().all(|top| *top == folded[0]),
            "{width}: {folded:?}"
        );
    }
}

#[test]
fn numbers_under_each_other_in_a_cell_stay_inside_their_column() {
    let number = |id: &str| {
        control(
            id,
            "number",
            "",
            json!({"value":0.0,"minimum":-1000.0,"maximum":1000.0,"decimals":3,"prefix":"X "}),
        )
    };
    let mut stack = control("stack", "column", "", json!({}));
    stack.children = vec![number("x"), number("y"), number("z"), number("w")];
    let row = |place: usize, name: &str, field: &Node| {
        json!({"path":[place],"cells":[{"text":name},
            {"text":"","control":serde_json::to_value(field).unwrap()}]})
    };
    let table = control(
        "table",
        "table",
        "",
        json!({"rows":[row(0, "Initial velocity minimum", &stack), row(1, "Mass", &number("mass"))],
            "offset":0,"end":2,"total":2,"headers":true,
            "columns":[{"index":0,"text":"Property","width":200},
                {"index":1,"text":"Value","width":117,"stretch":true}]}),
    );
    let view = settled(table, egui::vec2(364.0, 500.0));
    let places: Vec<[f32; 4]> = ["x", "y", "z", "w", "mass"]
        .iter()
        .map(|id| shown(&view, id))
        .collect();
    for pair in places.windows(2) {
        assert_eq!(pair[0][0], pair[1][0], "all values start on one line");
        assert!(pair[1][1] >= pair[0][1] + pair[0][3], "{places:?}");
    }
    assert!(places.iter().all(|place| place[0] + place[2] <= 364.0));
}

/// The page beside this one refuses a rectangle with a negative size, and then shows an error in
/// place of the whole step.
#[test]
fn a_preview_scrolled_out_of_sight_has_an_empty_clip() {
    let below = egui::Rect::from_min_max(egui::pos2(8.0, 370.0), egui::pos2(670.0, 300.0));
    assert_eq!(rect_array(below), [8.0, 370.0, 662.0, 0.0]);
}
