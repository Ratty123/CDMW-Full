//! No-window tests of the painted controls and the live pointer-capture route.
//!
//! Widget coordinates come from egui's clipped text shapes, not a duplicate UI
//! layout. Actions are collected during the frame and applied afterwards, just
//! like `LabApplication::redraw`. This does not exercise the OS event loop or GPU.

use super::*;
use crate::cdmw_ui::inspector::{CdmwInspectorTab, open_cdmw_inspector_tab};
use crate::cdmw_ui::top_menus::{CdmwTopMenu, open_cdmw_top_menu};
use crate::headless_tests::{
    TestResult, symmetry_application, triangle_application, two_lod_application,
};
use cdmw_interaction::ProjectedHandle;
use egui::{Event, FullOutput, PointerButton, Pos2, Rect};
use std::collections::{HashMap, HashSet};
use tempfile::tempdir;
use winit::event::DeviceId;

mod bend;
mod blender_bridge;
mod cloth_preview_tests;
mod free_edit_destination;
mod free_edit_replacement_tests;
mod history_controls_tests;
mod host_scale_tests;
mod island_controls_tests;
mod item_set_references;
mod keyboard_shortcuts;
mod morph_authoring;
mod morph_body_controls;
mod morph_outfit_workflows;
mod morph_workflow;
mod new_item_handoff;
mod parts_output_tests;
mod refit_diagnostics;
mod refit_extensions;
mod replacement_weights_tests;
mod rig_page_tests;
mod side_panel_widths;
mod tattoo_tab_tests;
mod top_menus_tests;
mod viewport_shading_tests;
mod precision_controls {
    use super::*;
    use crate::cdmw_ui::numeric;

    #[test]
    fn slider_rails_align_and_share_style_at_different_widths_and_scales() {
        for width in [180.0, 280.0, 440.0] {
            for scale in [1.0, 1.5, 2.0] {
                let context = egui::Context::default();
                for _ in 0..2 {
                    let mut input = egui::RawInput {
                        screen_rect: Some(Rect::from_min_size(
                            Pos2::ZERO,
                            egui::vec2(width, 800.0),
                        )),
                        ..Default::default()
                    };
                    input
                        .viewports
                        .get_mut(&egui::ViewportId::ROOT)
                        .unwrap()
                        .native_pixels_per_point = Some(scale);
                    let mut output = context.run_ui(input, |root| {
                        egui::CentralPanel::default().show(root, |ui| {
                            for (label, mut value) in [
                                ("Strength", 4.0),
                                ("Scroll V", 0.173205),
                                ("Angular offset limit (radians)", 400.1234567),
                            ] {
                                ui.add(numeric::slider(&mut value, 0.0..=5000.0).text(label));
                            }
                        });
                    });
                    output.textures_delta.clear();
                    let bars = output
                        .shapes
                        .iter()
                        .filter_map(|shape| match &shape.shape {
                            egui::Shape::Rect(shape)
                                if shape.rect.width() > 30.0 && shape.rect.height() <= 8.0 =>
                            {
                                Some(shape)
                            }
                            _ => None,
                        })
                        .collect::<Vec<_>>();
                    // Each rail also carries a shorter fill up to its value.
                    let full = bars.iter().map(|bar| bar.rect.width()).fold(0.0, f32::max);
                    let rails = bars
                        .iter()
                        .copied()
                        .filter(|bar| bar.rect.width() == full)
                        .collect::<Vec<_>>();
                    assert_eq!(rails.len(), 3, "one full rail per control");
                    for fill in bars.iter().filter(|bar| bar.rect.width() < full) {
                        assert_eq!(
                            fill.rect.left(),
                            rails[0].rect.left(),
                            "fills start at the rail"
                        );
                        assert_ne!(fill.fill, rails[0].fill, "fills stand out from the rail");
                    }
                    for rail in &rails {
                        assert_eq!(
                            rail.rect.x_range(),
                            rails[0].rect.x_range(),
                            "width {width}, scale {scale}"
                        );
                        assert_eq!(rail.fill, rails[0].fill);
                        assert_eq!(rail.rect.height(), rails[0].rect.height());
                        assert!(
                            rail.rect.left() >= 0.0 && rail.rect.right() <= width,
                            "width {width}, scale {scale}, rail {:?}",
                            rail.rect
                        );
                    }
                }
            }
        }
    }

    struct Controls {
        context: egui::Context,
        output: FullOutput,
        value: f64,
        count: u32,
        text: String,
        kind: u8,
        enabled: bool,
        changed: bool,
        time: f64,
    }

    impl Controls {
        fn new(kind: u8) -> Self {
            let mut result = Self {
                context: egui::Context::default(),
                output: FullOutput::default(),
                value: 0.25,
                count: 3,
                text: String::new(),
                kind,
                enabled: true,
                changed: false,
                time: 0.0,
            };
            result.frame(vec![]);
            result.frame(vec![]);
            result
        }

        fn frame(&mut self, events: Vec<Event>) {
            self.time += 1.0 / 60.0;
            let input = egui::RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, egui::vec2(500.0, 600.0))),
                time: Some(self.time),
                events,
                ..Default::default()
            };
            self.output = self.context.run_ui(input, |root| {
                egui::CentralPanel::default().show(root, |ui| {
                    ui.set_max_width(240.0);
                    self.changed = ui
                        .add_enabled_ui(self.enabled, |ui| match self.kind {
                            0 => {
                                ui.add(numeric::slider(&mut self.value, -10.0..=10.0).text("Value"))
                            }
                            1 => ui.add(
                                numeric::value(&mut self.value)
                                    .range(-10.0..=10.0)
                                    .speed(0.01),
                            ),
                            2 => ui.add(numeric::slider(&mut self.count, 1..=8).text("Count")),
                            4 => ui.add(
                                numeric::value(&mut self.value)
                                    .range(-10.0..=10.0)
                                    .compact_width(52.0),
                            ),
                            _ => numeric::text(
                                ui,
                                &mut self.text,
                                Some(1.25),
                                egui::Id::new("draft"),
                                136.0,
                                -10.0..=10.0,
                                "Unchanged",
                            ),
                        })
                        .inner
                        .changed();
                });
            });
            self.output.textures_delta.clear();
        }

        fn rect(&self, label: &str) -> Rect {
            self.output
                .shapes
                .iter()
                .rev()
                .find_map(|shape| {
                    if let egui::Shape::Text(text) = &shape.shape
                        && text.galley.job.text == label
                    {
                        Some(text.visual_bounding_rect())
                    } else {
                        None
                    }
                })
                .unwrap_or_else(|| panic!("Missing painted label {label:?}"))
        }

        fn number(&self, value: f64) -> Pos2 {
            self.output
                .shapes
                .iter()
                .find_map(|shape| {
                    if let egui::Shape::Text(text) = &shape.shape
                        && text.galley.job.text.replace('−', "-").parse::<f64>() == Ok(value)
                    {
                        Some(text.visual_bounding_rect().center())
                    } else {
                        None
                    }
                })
                .unwrap_or_else(|| {
                    panic!(
                        "Missing numeric value {value}: {:?}",
                        self.output
                            .shapes
                            .iter()
                            .filter_map(|shape| match &shape.shape {
                                egui::Shape::Text(text) => Some(&text.galley.job.text),
                                _ => None,
                            })
                            .collect::<Vec<_>>()
                    )
                })
        }

        fn click_at(&mut self, position: Pos2) {
            self.frame(vec![Event::PointerMoved(position)]);
            self.frame(vec![pointer_button(position, PointerButton::Primary, true)]);
            self.frame(vec![pointer_button(
                position,
                PointerButton::Primary,
                false,
            )]);
            self.frame(vec![]);
        }

        fn step(&mut self, step: &str) {
            self.click_at(self.rect("⋮").center());
            self.click_at(self.rect(step).center());
        }

        fn type_value(&mut self, value: &str) {
            let current = if self.kind == 2 {
                f64::from(self.count)
            } else {
                self.value
            };
            self.click_at(self.number(current));
            self.frame(vec![Event::Text(value.into())]);
            self.frame(vec![key_event(egui::Key::Enter, true)]);
            self.frame(vec![key_event(egui::Key::Enter, false)]);
        }

        fn scroll(&mut self, position: Pos2, up: bool) {
            self.frame(vec![
                Event::PointerMoved(position),
                Event::MouseWheel {
                    unit: egui::MouseWheelUnit::Line,
                    delta: egui::vec2(0.0, if up { 1.0 } else { -1.0 }),
                    phase: egui::TouchPhase::Move,
                    modifiers: egui::Modifiers::NONE,
                },
            ]);
        }
    }

    #[test]
    fn exact_entry_is_independent_of_increment_and_clamped_on_commit() {
        for kind in [0, 1] {
            let mut ui = Controls::new(kind);
            ui.step("0.5");
            assert_eq!(
                ui.value, 0.25,
                "changing the step must not change the value"
            );
            ui.type_value("-0.1234567");
            assert_eq!(ui.value, -0.1234567);
            ui.type_value("80");
            assert_eq!(ui.value, 10.0);
            ui.type_value("NaN");
            assert_eq!(ui.value, 10.0);
            ui.type_value("inf");
            assert_eq!(ui.value, 10.0);
        }
    }

    #[test]
    fn compact_numbers_keep_exact_text_entry_cancel_and_increment_behavior() {
        let mut ui = Controls::new(4);
        let position = ui.number(ui.value);
        ui.step("0.5");
        ui.type_value("-0.123456789");
        assert_eq!(ui.value, -0.123456789);
        let menu = ui.rect("⋮");
        ui.click_at(position);
        ui.frame(vec![key_event(egui::Key::Enter, true)]);
        ui.frame(vec![key_event(egui::Key::Enter, false)]);
        assert_eq!(
            ui.value, -0.123456789,
            "reopening a compact value must not round it"
        );
        ui.click_at(position);
        ui.scroll(position, true);
        assert!((ui.value - 0.376543211).abs() < 1e-12);
        ui.frame(vec![key_event(egui::Key::Enter, true)]);
        ui.frame(vec![key_event(egui::Key::Enter, false)]);
        assert!((ui.value - 0.376543211).abs() < 1e-12);
        ui.click_at(position);
        ui.frame(vec![Event::Text("9.87654321".into())]);
        assert!((ui.value - 0.376543211).abs() < 1e-12);
        ui.frame(vec![key_event(egui::Key::Escape, true)]);
        ui.frame(vec![key_event(egui::Key::Escape, false)]);
        assert!((ui.value - 0.376543211).abs() < 1e-12);
        assert_eq!(ui.rect("⋮"), menu);
    }

    #[test]
    fn focused_wheel_and_arrows_use_selected_steps_without_smoothed_repeats() {
        for step in [0.1, 0.5, 1.0] {
            let mut ui = Controls::new(0);
            ui.step(&step.to_string());
            let position = ui.number(ui.value);
            ui.scroll(position, true);
            assert_eq!(ui.value, 0.25, "unfocused page scroll must not edit values");
            ui.click_at(position);
            ui.scroll(position, true);
            assert!((ui.value - (0.25 + step)).abs() < 1e-12);
            assert!(ui.changed);
            for _ in 0..8 {
                ui.frame(vec![]);
            }
            assert!((ui.value - (0.25 + step)).abs() < 1e-12);
            ui.frame(vec![key_event(egui::Key::ArrowDown, true)]);
            assert!((ui.value - 0.25).abs() < 1e-12);
        }
    }

    #[test]
    fn integer_controls_offer_only_whole_steps_and_keep_limits() {
        let mut ui = Controls::new(2);
        ui.click_at(ui.rect("⋮").center());
        assert!(!ui.output.shapes.iter().any(|shape| matches!(&shape.shape,
            egui::Shape::Text(text) if text.galley.job.text == "0.5")));
        ui.click_at(ui.rect("5").center());
        ui.click_at(ui.number(3.0));
        ui.scroll(ui.number(3.0), true);
        assert_eq!(ui.count, 8);
        ui.frame(vec![key_event(egui::Key::ArrowUp, true)]);
        assert_eq!(ui.count, 8);
        ui.frame(vec![key_event(egui::Key::ArrowUp, false)]);
        assert_eq!(ui.count, 8);
        ui.type_value("2.8");
        assert_eq!(ui.count, 3);
    }

    #[test]
    fn disabled_controls_cannot_scroll_or_type() {
        let mut ui = Controls::new(0);
        ui.enabled = false;
        ui.frame(vec![]);
        ui.click_at(ui.number(0.25));
        ui.scroll(ui.number(0.25), true);
        ui.frame(vec![
            Event::Text("5".into()),
            key_event(egui::Key::Enter, true),
        ]);
        assert_eq!(ui.value, 0.25);
    }

    #[test]
    fn draft_text_preserves_unchanged_and_invalid_values_with_optional_stepping() {
        let mut ui = Controls::new(3);
        ui.step("0.5");
        assert!(ui.text.is_empty());
        let position = ui.rect("Unchanged").center();
        ui.click_at(position);
        ui.scroll(position, true);
        assert_eq!(ui.text, "1.75");
        ui.text = "invalid".into();
        ui.frame(vec![]);
        ui.scroll(position, true);
        assert_eq!(ui.text, "invalid");
    }

    #[test]
    fn dragging_number_uses_step_without_requantizing_an_idle_value() {
        let mut ui = Controls::new(1);
        ui.step("0.5");
        let start = ui.number(0.25);
        ui.frame(vec![
            Event::PointerMoved(start),
            pointer_button(start, PointerButton::Primary, true),
        ]);
        for offset in [5.0, 8.3, 10.7] {
            ui.frame(vec![Event::PointerMoved(start + egui::vec2(offset, 0.0))]);
            let ticks = (ui.value - 0.25) / 0.5;
            assert!((ticks - ticks.round()).abs() < 1e-9);
        }
        assert_ne!(ui.value, 0.25);
    }

    #[test]
    fn slider_dragging_snaps_to_the_selected_increment() {
        let mut ui = Controls::new(0);
        ui.step("0.5");
        let start = ui
            .output
            .shapes
            .iter()
            .find_map(|shape| match &shape.shape {
                egui::Shape::Rect(shape)
                    if shape.rect.width() > 30.0 && shape.rect.height() <= 8.0 =>
                {
                    Some(shape.rect.center())
                }
                _ => None,
            })
            .expect("painted slider rail");
        ui.frame(vec![
            Event::PointerMoved(start),
            pointer_button(start, PointerButton::Primary, true),
        ]);
        ui.frame(vec![Event::PointerMoved(start + egui::vec2(10.3, 0.0))]);
        assert_ne!(ui.value, 0.25);
        assert!((ui.value / 0.5 - (ui.value / 0.5).round()).abs() < 1e-9);
    }

    #[test]
    fn custom_increment_is_editable_and_enter_does_not_revert_a_wheel_step() {
        let mut ui = Controls::new(1);
        ui.click_at(ui.rect("⋮").center());
        let custom_label = ui.rect("Custom increment");
        let custom = ui
            .output
            .shapes
            .iter()
            .find_map(|shape| match &shape.shape {
                egui::Shape::Text(text)
                    if text.galley.job.text.parse::<f64>() == Ok(0.01)
                        && text.visual_bounding_rect().top() > custom_label.bottom() =>
                {
                    Some(text.visual_bounding_rect().center())
                }
                _ => None,
            })
            .expect("custom increment field");
        ui.click_at(custom);
        ui.frame(vec![Event::Text("0.125".into())]);
        ui.frame(vec![key_event(egui::Key::Enter, true)]);
        ui.frame(vec![key_event(egui::Key::Enter, false)]);
        ui.click_at(egui::pos2(450.0, 550.0));
        assert_eq!(ui.value, 0.25);
        let value = ui.number(0.25);
        ui.click_at(value);
        ui.scroll(value, true);
        ui.frame(vec![key_event(egui::Key::Enter, true)]);
        ui.frame(vec![key_event(egui::Key::Enter, false)]);
        assert_eq!(ui.value, 0.375);
    }

    #[test]
    fn fractional_wheel_events_accumulate_and_text_commit_and_cancel_are_explicit() {
        let mut ui = Controls::new(1);
        let value = ui.number(0.25);
        ui.click_at(value);
        ui.frame(vec![Event::Text("0.75".into())]);
        assert_eq!(ui.value, 0.25);
        assert!(!ui.changed);
        ui.frame(vec![key_event(egui::Key::Escape, true)]);
        ui.frame(vec![key_event(egui::Key::Escape, false)]);
        assert_eq!(ui.value, 0.25);
        ui.click_at(ui.number(0.25));
        for _ in 0..3 {
            ui.frame(vec![Event::MouseWheel {
                unit: egui::MouseWheelUnit::Point,
                delta: egui::vec2(0.0, 10.0),
                phase: egui::TouchPhase::Move,
                modifiers: egui::Modifiers::NONE,
            }]);
            assert_eq!(ui.value, 0.25);
        }
        ui.frame(vec![Event::MouseWheel {
            unit: egui::MouseWheelUnit::Point,
            delta: egui::vec2(0.0, 10.0),
            phase: egui::TouchPhase::Move,
            modifiers: egui::Modifiers::NONE,
        }]);
        assert_eq!(ui.value, 0.26);
    }
}

mod localization_tests;
mod guide_authoring_tests {
    use super::*;

    fn guide_ui() -> Result<HeadlessUi, Box<dyn std::error::Error>> {
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
            triangle_application()?,
            egui::vec2(1440.0, 1200.0),
        );
        ui.application.cdmw_state["cloth"] =
            json!({"available": false, "reason": "No existing bindings", "parts": []});
        ui.application.cdmw_state["cloth_guides"] = json!({"available": true, "reason": "", "lod_count": 4,
            "parts": [{"id": "guides:0", "index": 0, "included": true, "name": "cloth", "min_y": 0.0,
                       "max_y": 2.0, "lod_vertices": [1200, 800, 500, 200], "rule": null}]});
        ui.click_tool_button("Cloth")?;
        ui.click("Experimental features")?;
        ui.click("Create cloth guides")?;
        ui.settle_layout();
        Ok(ui)
    }

    #[test]
    fn guide_authoring_creation_uses_explicit_lod_height_and_part_identity() -> TestResult {
        let mut ui = guide_ui()?;
        ui.application.cdmw_cloth.guides.source_lod = 2;
        ui.application.cdmw_cloth.guides.height = 1.25;
        let actions = ui.actions_from_click("Create / update guides")?;
        assert!(actions.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_guides", arguments, .. }
            if arguments == &json!({"part_ids": ["guides:0"], "source_lod": 2, "fixed_above": 1.25,
                                    "use_pins": false, "reduce_skinning": false}))));
        ui.click("Reduce skinning to four bones")?;
        let actions = ui.actions_from_click("Create / update guides")?;
        assert!(actions.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_guides", arguments, .. }
            if arguments["reduce_skinning"] == json!(true))));
        ui.application.cdmw_state["cloth_guides"]["parts"][0]["rule"] =
            json!({"source_lod": 1, "fixed_above": 0.75});
        let actions = ui.actions_from_click("Restore source guides")?;
        assert_eq!(ui.application.cdmw_cloth.guides.source_lod, 1);
        assert!(actions.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_guides", arguments, .. }
            if arguments == &json!({"part_ids": ["guides:0"], "reset": true}))));
        Ok(())
    }

    #[test]
    fn painted_pins_can_hold_the_guides_without_a_height() -> TestResult {
        let mut ui = guide_ui()?;
        // Without painted pins the option is off and cannot be turned on.
        assert!(!ui.application.cdmw_cloth.guides.use_pins);
        ui.application.cdmw_state["cloth_guides"]["parts"][0]["pinned_count"] = json!(12);
        ui.application.cdmw_state["cloth_guides"]["parts"][0]["rule"] =
            json!({"source_lod": 0, "fixed_above": null, "reduce_skinning": false, "pins": true});
        ui.frame(Vec::new());
        assert!(ui.application.cdmw_cloth.guides.use_pins);
        assert!(!ui.application.cdmw_cloth.guides.use_height);
        let actions = ui.actions_from_click("Create / update guides")?;
        assert!(actions.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_guides", arguments, .. }
            if arguments["fixed_above"].is_null() && arguments["use_pins"] == json!(true))));
        // Neither anchor: creating is refused in the view.
        ui.application.cdmw_cloth.guides.use_pins = false;
        ui.frame(Vec::new());
        assert!(
            ui.label_rect("Pin the guides by height or with painted pins.")
                .is_some()
        );
        Ok(())
    }

    #[test]
    fn guide_authoring_selection_and_unavailable_source_do_not_offer_creation() -> TestResult {
        let mut ui = guide_ui()?;
        ui.click("Create guides for selected parts only")?;
        ui.settle_layout();
        assert!(ui.label_rect("Create / update guides").is_none());
        ui.reveal("Select an included part to create guides.")?;
        ui.application.cdmw_state["cloth_guides"]["available"] = json!(false);
        ui.application.cdmw_state["cloth_guides"]["reason"] =
            json!("Attach the matching skeleton.");
        ui.settle_layout();
        ui.reveal("Attach the matching skeleton.")?;
        assert!(ui.label_rect("Create / update guides").is_none());
        Ok(())
    }
}

struct HeadlessUi {
    application: LabApplication,
    size: egui::Vec2,
    scale_factor: f64,
    output: FullOutput,
    integrated_cdmw: bool,
    last_actions: Vec<UiAction>,
}

#[test]
fn lighting_depth_controls_toggle_without_editing_mesh() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1400.0, 1000.0));
    let original = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    assert!(
        ui.application.lighting_depth.shadows && ui.application.lighting_depth.ambient_occlusion
    );
    ui.click("Viewport Shading")?;
    // Studio (fixed lights) is the default; the list offers the others.
    ui.click("Studio (fixed lights)")?;
    ui.click("Showcase")?;
    assert_eq!(
        ui.application.lighting_preset,
        cdmw_render_wgpu::LightingPreset::Showcase
    );
    ui.click("Shadows")?;
    assert!(!ui.application.lighting_depth.shadows);
    assert!(ui.application.lighting_depth.ambient_occlusion);
    ui.click("Ambient occlusion")?;
    assert!(!ui.application.lighting_depth.ambient_occlusion);
    ui.click("Shadows")?;
    ui.click("Ambient occlusion")?;
    assert!(
        ui.application.lighting_depth.shadows && ui.application.lighting_depth.ambient_occlusion
    );
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        original
    );
    Ok(())
}

fn seed_vertex_inspection(ui: &mut HeadlessUi, count: u64) {
    ui.application.cdmw_state["vertex_parameters"] = json!({"capability":"vertex_parameters_v1"});
    ui.application.cdmw_state["session_id"] = json!("vertex-ui-test");
    ui.application.cdmw_state["selection_revision"] = json!(1);
    ui.application.cdmw_state["topology_generation"] = json!(1);
    ui.application.tick_vertex_inspector(false);
    ui.application.vertex_inspector.data = json!({
        "token":{"session_id":"vertex-ui-test","mesh_revision":0,"selection_revision":1,"topology_generation":1},
        "count":count,"page":0,"page_size":128,"lod":0,"space":"Model editing space",
        "summaries":{
            "position":{"available_count":count,"selection_count":count,"values":[null,0,0],"mixed":[true,false,false],"min":[0,0,0],"max":[1,0,0]},
            "uv0":{"available_count":count,"selection_count":count,"values":[0,0],"mixed":[false,false]},
            "normal":{"available_count":count,"selection_count":count,"values":[0,0,1],"mixed":[false,false,false]}
        },
        "capabilities":{"position":{"editable":true},"uv0":{"editable":true},"normal":{"editable":true},"weights":{"editable":false,"reason":"No resolved palette."}},
        "rows":[{"part":0,"part_name":"Dress","vertex":0,"position":[0,0,0],"uv0":[0,0],"normal":[0,0,1],"source":{"kind":"source","original_index":0},"cloth":{"available":false,"reason":"Cloth unavailable."}}]
    });
    ui.frame(Vec::new());
}

#[test]
fn vertex_inspector_tab_keeps_the_viewport_tool_active_and_stops_when_hidden() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1400.0, 1000.0));
    assert!(!ui.application.vertex_inspector.open);
    ui.click_tool_button("Transform")?;
    ui.click_tool_button("Move")?;
    ui.open_tab(CdmwInspectorTab::Vertex);
    assert!(ui.application.vertex_inspector.open);
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Move));
    assert_eq!(ui.application.viewport_tool, ViewportTool::Move);
    assert!(!ui.application.cdmw_orbit_mode);
    assert!(
        ui.label_rect("Vertex Parameters is unavailable with this host/helper combination.")
            .is_some()
    );
    // Nothing is asked of the host for a tab that is not on screen.
    ui.click_sidebar("Collapse Inspector")?;
    assert!(!ui.application.vertex_inspector.open);
    ui.click_sidebar("Expand Inspector")?;
    assert!(ui.application.vertex_inspector.open);
    ui.open_tab(CdmwInspectorTab::Layers);
    assert!(!ui.application.vertex_inspector.open);
    assert_eq!(ui.application.viewport_tool, ViewportTool::Move);
    Ok(())
}

#[test]
fn vertex_inspector_apply_discard_pagination_and_selection_invalidation() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 1100.0));
    ui.open_tab(CdmwInspectorTab::Vertex);
    seed_vertex_inspection(&mut ui, 257);
    ui.click("Position")?;
    ui.reveal("Mixed")?;
    ui.click("Unchanged")?;
    ui.frame(vec![Event::Text("0.25".into())]);
    let actions = ui.actions_from_click("Apply to 257 vertices")?;
    assert!(actions.iter().any(|action| matches!(action, UiAction::CdmwCommand{command:"vertex_edit",arguments,..} if arguments["edits"]["position"]["values"] == json!([null,null,0.25]))), "actions={actions:?}");
    ui.click("Discard")?;
    assert!(
        ui.application
            .vertex_inspector
            .draft
            .position
            .iter()
            .all(String::is_empty)
    );
    ui.application.vertex_inspector.draft.position[0] = "2".into();
    let selection = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .selection
        .clone();
    ui.click("Inspect one vertex")?;
    ui.click("Next vertices")?;
    ui.reveal("Page 2 / 3")?;
    assert_eq!(
        ui.application.mesh.as_ref().ok_or("mesh")?.selection,
        selection
    );
    assert_eq!(ui.application.vertex_inspector.draft.position[0], "2");
    ui.application
        .mesh
        .as_mut()
        .ok_or("mesh")?
        .selection_revision += 1;
    ui.frame(Vec::new());
    assert!(ui.application.vertex_inspector.draft.position[0].is_empty());
    ui.reveal("Selection or mesh changed. Pending inputs were discarded.")?;
    Ok(())
}

#[test]
fn vertex_inspector_compact_large_font_controls_remain_reachable() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1000.0, 650.0));
    ui.application
        .apply_cdmw_theme_payload(&json!({"font_point_size":18.0,"density":"comfortable"}));
    ui.open_tab(CdmwInspectorTab::Vertex);
    seed_vertex_inspection(&mut ui, 2);
    ui.application.vertex_inspector.draft.position[0] = "1".into();
    ui.click("Position")?;
    ui.reveal("Current")?;
    ui.reveal("New value")?;
    ui.reveal("Unchanged")?;
    ui.reveal("Apply to 2 vertices")?;
    ui.reveal("Discard")?;
    ui.click("Cloth & other data")?;
    ui.reveal("Open Cloth Controls")?;
    Ok(())
}

#[test]
fn vertex_inspector_is_only_in_its_tab_with_compact_values() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 1000.0));
    assert!(ui.label_rect("Inspect one vertex").is_none());
    ui.open_tab(CdmwInspectorTab::Vertex);
    seed_vertex_inspection(&mut ui, 156);
    for label in [
        "Position",
        "UV Coordinates",
        "Normals",
        "Skin Weights",
        "Inspect one vertex",
        "Cloth & other data",
    ] {
        assert!(
            ui.label_rect(label).is_some(),
            "{label} should fit in the collapsed overview"
        );
    }
    assert!(ui.label_rect("Unchanged").is_none());
    ui.application.vertex_inspector.data["summaries"]["position"]["values"][1] =
        json!(0.123456789012345);
    ui.click("Position")?;
    assert!(ui.label_rect("Mixed").is_some());
    let value = ui.label_rect("0.123457").ok_or("rounded current value")?;
    ui.frame(vec![Event::PointerMoved(value.center())]);
    for _ in 0..50 {
        ui.frame(Vec::new());
    }
    assert!(
        ui.label_rect("Y: 0.123456789012345").is_some(),
        "full precision should remain available on hover"
    );
    ui.click("Skin Weights")?;
    ui.reveal("No resolved palette.")?;
    assert!(
        ui.label_rect("Stage weight change").is_none(),
        "unavailable channels should show the reason without an unusable form"
    );
    Ok(())
}

#[test]
fn vertex_inspector_weight_form_tracks_the_operation_and_preserves_dispatch() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 1000.0));
    ui.open_tab(CdmwInspectorTab::Vertex);
    seed_vertex_inspection(&mut ui, 2);
    ui.application.vertex_inspector.data["capabilities"]["weights"] = json!({"editable":true});
    ui.application.vertex_inspector.data["bones"] = json!([{"bone":3,"name":"Spine"}]);
    ui.click("Skin Weights")?;
    ui.click("Stage weight change")?;
    ui.click("Choose bone")?;
    ui.click("Spine")?;
    ui.click("Value")?;
    ui.frame(vec![Event::Text("0.5".into())]);
    let actions = ui.actions_from_click("Apply to 2 vertices")?;
    assert!(actions.iter().any(|action| matches!(action, UiAction::CdmwCommand {command:"vertex_edit", arguments,..} if arguments["edits"]["weights"] == json!({"mode":"set","bone":3,"value":0.5}))));
    ui.click("Set")?;
    ui.click("Normalize")?;
    ui.settle_layout();
    assert!(ui.label_rect("Bone").is_none());
    assert!(ui.label_rect("Influence (0–1)").is_none());
    let actions = ui.actions_from_click("Apply to 2 vertices")?;
    assert!(actions.iter().any(|action| matches!(action, UiAction::CdmwCommand {command:"vertex_edit", arguments,..} if arguments["edits"]["weights"]["mode"] == "normalize" && arguments["edits"]["weights"]["value"].is_null())));
    Ok(())
}

#[test]
fn vertex_inspector_tab_preserves_draft_and_sections_across_layouts() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 1100.0));
    ui.click_tool_button("Transform")?;
    ui.click_tool_button("Move")?;
    ui.open_tab(CdmwInspectorTab::Vertex);
    seed_vertex_inspection(&mut ui, 2);
    ui.click("Position")?;
    ui.application.vertex_inspector.draft.position[0] = "0.25".into();
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    let fingerprint = mesh.structural_fingerprint();
    let selection = mesh.selection.clone();
    let history = ui.application.history.undo_len();
    let data = ui.application.vertex_inspector.data.clone();
    ui.click_sidebar("Collapse Inspector")?;
    assert!(!ui.application.vertex_inspector.open);
    ui.click_sidebar("Expand Inspector")?;
    assert!(ui.application.vertex_inspector.open);
    ui.reveal("Current")?;
    ui.open_tab(CdmwInspectorTab::History);
    ui.open_tab(CdmwInspectorTab::Vertex);
    ui.reveal("Current")?;
    assert_eq!(ui.application.vertex_inspector.draft.position[0], "0.25");
    assert_eq!(ui.application.viewport_tool, ViewportTool::Move);
    assert!(!ui.application.cdmw_orbit_mode);

    ui.click_tool_button("Rotate")?;
    assert!(
        ui.application.vertex_inspector.open,
        "another tool must not hide the inspection"
    );
    ui.click("Cloth & other data")?;
    ui.click("Open Cloth Controls")?;
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Cloth));
    assert!(ui.application.vertex_inspector.open);
    ui.reveal("Current")?;
    assert_eq!(ui.application.vertex_inspector.data, data);
    assert_eq!(ui.application.vertex_inspector.draft.position[0], "0.25");
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    assert_eq!(mesh.structural_fingerprint(), fingerprint);
    assert_eq!(mesh.selection, selection);
    assert_eq!(ui.application.history.undo_len(), history);
    Ok(())
}

#[test]
fn vertex_inspector_read_only_page_still_opens_but_cannot_dispatch_edits() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 1000.0));
    seed_vertex_inspection(&mut ui, 2);
    ui.application.cdmw_state["authoring_enabled"] = json!(false);
    ui.application.cdmw_state["output_policy_reason"] = json!("Read-only inspection");
    ui.open_tab(CdmwInspectorTab::Vertex);
    assert!(ui.application.vertex_inspector.open);
    ui.application.vertex_inspector.draft.position[0] = "0.25".into();
    ui.click("Position")?;
    ui.reveal("Read-only inspection")?;
    ui.click("Unchanged")?;
    ui.frame(vec![Event::Text("0.5".into())]);
    assert!(ui.application.vertex_inspector.draft.position[2].is_empty());
    assert!(!has_host_command(
        &ui.actions_from_click("Apply to 2 vertices")?,
        "vertex_edit"
    ));
    Ok(())
}

#[test]
fn integrated_expanded_tool_tabs_fit_labels_and_keep_navigation_above_settings() -> TestResult {
    for (size, font, density) in [
        (egui::vec2(1800.0, 1100.0), 10.0, "compact"),
        (egui::vec2(1000.0, 650.0), 18.0, "comfortable"),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw(triangle_application()?, size);
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size":font,"density":density}));
        ui.settle_layout();
        for group in ["Transform", "Sculpt", "Physics"] {
            ui.click_tool_button(group)?;
        }
        let style = ui
            .application
            .egui_context
            .style_of(ui.application.egui_context.theme());
        let line_height = ui
            .application
            .egui_context
            .fonts_mut(|fonts| fonts.row_height(&style.text_styles[&egui::TextStyle::Button]));
        for label in [
            "Move", "Rotate", "Scale", "Grab", "Smooth", "Inflate", "Pinch", "Cloth", "Jiggle",
        ] {
            let text = ui.reveal(label)?;
            let button = ui
                .output
                .shapes
                .iter()
                .filter_map(|clipped| match &clipped.shape {
                    egui::Shape::Rect(shape)
                        if shape.rect.contains_rect(text) && shape.stroke.width > 0.0 =>
                    {
                        Some(shape.rect)
                    }
                    _ => None,
                })
                .min_by(|a, b| a.area().total_cmp(&b.area()))
                .ok_or("tool button")?;
            // Buttons fill their grid column, so they may be wider than their
            // name, but never wider than the rail.
            let rail = ui.application.viewport_rect.ok_or("viewport")?.left();
            assert!(
                button.width() >= text.width() && button.right() <= rail,
                "{label} does not fit its column in the rail: {button:?} vs {text:?}, rail {rail}"
            );
            // In the narrow rail a long name wraps between its words onto a
            // second line, never more.
            assert!(
                button.height()
                    <= style
                        .spacing
                        .interact_size
                        .y
                        .max(line_height * 2.0 + style.spacing.button_padding.y * 2.0)
                        + 2.0,
                "{label} should stay a compact tab of at most two lines: {button:?}"
            );
        }
        ui.click_tool_button("Move")?;
        ui.reveal("Transform")?;
        let settings_top = ui.reveal("Axis step")?.top();
        for label in ["Move", "Rotate", "Scale"] {
            assert!(
                ui.label_rect(label).ok_or(label)?.bottom() < settings_top,
                "{label} must stay above the open settings"
            );
        }
    }
    Ok(())
}

#[test]
fn integrated_tool_pages_keep_compact_widths_in_all_presentations() -> TestResult {
    for (size, font, density) in [
        (egui::vec2(1440.0, 1000.0), 10.0, "compact"),
        (egui::vec2(1000.0, 650.0), 18.0, "comfortable"),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw(triangle_application()?, size);
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size":font,"density":density}));
        ui.settle_layout();
        for section in ["Transform", "Sculpt", "Physics"] {
            ui.click_tool_button(section)?;
        }
        for presentation in ["expanded", "flyout", "pinned"] {
            let compact = presentation != "expanded";
            if presentation == "flyout" {
                ui.click_sidebar("Collapse Tools")?;
            }
            for label in [
                "Select",
                "Move",
                "Rotate",
                "Scale",
                "Grab",
                "Smooth",
                "Inflate",
                "Pinch",
                "Cloth",
                "Jiggle",
                "Morph & Refit",
            ] {
                if compact {
                    ui.click_sidebar(label)?;
                    if presentation == "pinned" {
                        ui.click_sidebar(&format!("Pin {label} settings"))?;
                    }
                } else {
                    ui.click_tool_button(if label == "Select" {
                        "Selection"
                    } else {
                        label
                    })?;
                }
                let viewport = ui.application.viewport_rect.ok_or("viewport")?;
                let rail = if compact {
                    ui.sidebar_button("Expand Tools")
                        .ok_or("rail")?
                        .rect
                        .right()
                        + 6.0
                } else {
                    0.0
                };
                let mut flyout_bounds = None;
                let panel_right = if presentation == "flyout" {
                    let area = egui::AreaState::load(
                        &ui.application.egui_context,
                        egui::Id::new(("cdmw-tool-window", label)),
                    )
                    .ok_or("flyout")?
                    .rect();
                    assert!(
                        viewport.expand(1.0).contains_rect(area),
                        "{label} must stay in the content area: {area:?} vs {viewport:?}"
                    );
                    flyout_bounds = Some(area);
                    area.right()
                } else {
                    viewport.left()
                };
                let max_panel_width = if presentation == "expanded" && font >= 18.0 {
                    480.0
                } else {
                    340.0
                };
                assert!(
                    panel_right - rail <= max_panel_width,
                    "{label} expanded beyond a compact width at font {font}, presentation={presentation}: flyout={flyout_bounds:?}, rail={rail}, viewport={viewport:?}"
                );
                for clipped in &ui.output.shapes {
                    if let egui::Shape::Text(text) = &clipped.shape {
                        let rect = text.visual_bounding_rect();
                        if clipped.clip_rect.left() >= rail - 2.0
                            && clipped.clip_rect.right() <= panel_right + 6.0
                            && clipped.clip_rect.width() > 100.0
                            && rect.intersects(clipped.clip_rect)
                        {
                            assert!(
                                rect.right() <= clipped.clip_rect.right() + 1.0,
                                "{label} has horizontally clipped text {:?} at font {font}, presentation={presentation}: {rect:?} vs {:?}",
                                text.galley.job.text,
                                clipped.clip_rect
                            );
                        }
                    }
                }
                if compact {
                    ui.click_sidebar(&format!("Close {label} settings"))?;
                }
            }
        }
    }
    Ok(())
}

fn painted_label_contrast(ui: &HeadlessUi, label: &str) -> Result<f32, Box<dyn std::error::Error>> {
    let text = ui
        .output
        .shapes
        .iter()
        .find_map(|clipped| {
            let egui::Shape::Text(text) = &clipped.shape else {
                return None;
            };
            (text.galley.job.text == label).then_some(text)
        })
        .ok_or_else(|| format!("missing painted label {label}"))?;
    let fills = ui.rectangle_fills_at(text.visual_bounding_rect().center());
    if fills.is_empty() {
        return Err("missing button background".into());
    }
    // Disabled controls are faded, so their fills are translucent. Composite the
    // premultiplied fills in paint order, as the screen does.
    let bg = fills.iter().fold([0.0_f32; 3], |below, fill| {
        let alpha = f32::from(fill.a()) / 255.0;
        let rgb = [fill.r(), fill.g(), fill.b()].map(|v| f32::from(v) / 255.0);
        std::array::from_fn(|i| rgb[i] + below[i] * (1.0 - alpha))
    });
    let mut foreground = text
        .override_text_color
        .unwrap_or(text.galley.job.sections[0].format.color);
    if foreground == Color32::PLACEHOLDER {
        foreground = text.fallback_color;
    }
    // Colour32 is premultiplied: a faded label's RGB already carries its alpha.
    let alpha = text.opacity_factor * f32::from(foreground.a()) / 255.0;
    let fg = [foreground.r(), foreground.g(), foreground.b()]
        .map(|v| f32::from(v) / 255.0 * text.opacity_factor);
    let blended = std::array::from_fn(|i| fg[i] + bg[i] * (1.0 - alpha));
    let luminance = |values: [f32; 3]| {
        values
            .into_iter()
            .zip([0.2126, 0.7152, 0.0722])
            .map(|(v, weight)| {
                weight
                    * if v <= 0.04045 {
                        v / 12.92
                    } else {
                        ((v + 0.055) / 1.055).powf(2.4)
                    }
            })
            .sum::<f32>()
    };
    let (a, b) = (luminance(blended), luminance(bg));
    Ok((a.max(b) + 0.05) / (a.min(b) + 0.05))
}

#[test]
#[ignore = "requires current application palettes exported to CDMW_THEME_PALETTES_FILE"]
fn integrated_theme_button_readability_for_supplied_palettes() -> TestResult {
    let palettes: serde_json::Map<String, Value> =
        serde_json::from_slice(&std::fs::read(std::env::var("CDMW_THEME_PALETTES_FILE")?)?)?;
    assert!(!palettes.is_empty(), "no application palettes supplied");
    let mut results = Vec::new();
    for (key, palette) in palettes {
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
            triangle_application()?,
            egui::vec2(1480.0, 1050.0),
        );
        ui.application
            .apply_cdmw_theme_payload(&json!({"theme": key, "palette": palette}));
        ui.frame(Vec::new());
        ui.frame(Vec::new());
        ui.click_tool_button("Selection")?;
        ui.click("Face")?;
        ui.frame(vec![Event::PointerMoved(egui::pos2(0.0, 0.0))]);
        for label in [
            "Exact",
            "Face",
            "Visible",
            "Free Edit",
            "Clear Selection",
            "Invert",
        ] {
            let contrast = painted_label_contrast(&ui, label)?;
            assert!(
                contrast >= 4.5,
                "{key}: {label} contrast is {contrast:.2}:1"
            );
            results.push(
                json!({"theme": key, "control": label, "state": "rest", "contrast": contrast}),
            );
        }
        for label in ["Clear Selection", "Face"] {
            let center = ui.reveal(label)?.center();
            for (state, events) in [
                ("hover", vec![Event::PointerMoved(center)]),
                (
                    "pressed",
                    vec![pointer_button(center, PointerButton::Primary, true)],
                ),
            ] {
                ui.frame(events);
                let contrast = painted_label_contrast(&ui, label)?;
                assert!(
                    contrast >= 4.5,
                    "{key}: {label} {state} contrast is {contrast:.2}:1"
                );
                results.push(
                    json!({"theme": key, "control": label, "state": state, "contrast": contrast}),
                );
            }
            ui.frame(vec![pointer_button(center, PointerButton::Primary, false)]);
        }
    }
    let report = std::env::var("CDMW_THEME_READABILITY_REPORT")?;
    std::fs::write(
        report,
        serde_json::to_vec_pretty(&json!({"ok": true, "cases": results}))?,
    )?;
    Ok(())
}

#[test]
#[ignore = "requires an explicitly supplied local mesh and evidence path"]
fn measure_authoring_selection_frames_on_supplied_mesh() -> TestResult {
    let input = std::path::PathBuf::from(std::env::var("CDMW_SELECTION_PROBE_MESH")?);
    let output = std::path::PathBuf::from(std::env::var("CDMW_SELECTION_PROBE_REPORT")?);
    let bytes = std::fs::read(&input)?;
    let document = if input.extension().is_some_and(|ext| ext == "json") {
        serde_json::from_slice(&bytes)?
    } else {
        cdmw_formats::decode_mesh(&bytes, cdmw_formats::MeshFormat::Pac)?
    };
    let mesh = WorkingMesh::from_document(&document)?;
    let faces = mesh.faces().count();
    let vertices = mesh.vertices().count();
    let mut application = LabApplication::new(None, None);
    application.document = Some(Arc::new(document));
    application.mesh = Some(mesh);
    let mut ui =
        HeadlessUi::new_integrated_cdmw_for_controls(application, egui::vec2(1440.0, 900.0));
    let mut results = Vec::new();
    for selected in [false, true] {
        let mesh = ui.application.mesh.as_mut().ok_or("mesh")?;
        mesh.set_selection(Selection {
            faces: if selected {
                mesh.faces().map(|(handle, _)| handle).collect()
            } else {
                HashSet::new()
            },
            ..Selection::default()
        })?;
        for orbit in [false, true] {
            let mut samples = Vec::new();
            for _ in 0..20 {
                if orbit {
                    ui.application.camera.orbit(Vec2::new(1.0, 0.0));
                }
                let started = Instant::now();
                ui.frame(Vec::new());
                let _ = ui
                    .application
                    .egui_context
                    .tessellate(ui.output.shapes.clone(), 1.0);
                samples.push(started.elapsed().as_secs_f64() * 1000.0);
            }
            samples.sort_by(f64::total_cmp);
            results.push(json!({"selected": selected, "orbit": orbit, "median_ms": samples[10], "p95_ms": samples[18]}));
        }
    }
    assert_eq!(std::fs::read(&input)?, bytes);
    let report = json!({"input": input, "faces": faces, "vertices": vertices, "cpu_ui_frames": results, "input_unchanged": true, "gpu_measured": false});
    std::fs::write(output, serde_json::to_vec_pretty(&report)?)?;
    println!("{report}");
    Ok(())
}

/// Which top bar menu holds a command, for tests that only name the command.
const MENU_LABELS: [(CdmwTopMenu, &[&str]); 6] = [
    (
        CdmwTopMenu::Select,
        &[
            "Select All",
            "Clear Selection",
            "Linked",
            "Grow",
            "Shrink",
            "Create Part",
        ],
    ),
    (
        CdmwTopMenu::Mesh,
        &[
            "Delete Selection",
            "Duplicate Selection",
            "Extrude Faces",
            "Extrude Edges",
            "Inset",
            "Bridge",
            "Fill",
            "Split",
            "Edge Split",
            "Separate",
            "Dissolve",
            "Subdivide",
            "Refine Smooth",
            "Loop Cut",
            "Merge",
            "Weld",
            "Remove Doubles",
            "Delete Loose Vertices",
            "Compact Orphans",
            "Repair Winding",
            "Fill Holes",
            "Mirror Copy",
            "Recalculate Normals",
            "Generate Tangents",
            "Flip Normals",
            "Sharpen Normals",
            "Soften Normals",
            "Weighted Normals",
            "Copy Source Normals",
            "Switch to Free Edit",
        ],
    ),
    (
        CdmwTopMenu::Uv,
        &[
            "Scale UV",
            "Flip U",
            "Flip V",
            "Rotate 90°",
            "Move step",
            "Normalize Island",
            "Normalize to 0-1",
            "Align U",
            "Align V",
            "Pack Islands",
            "Auto Unwrap",
            "Planar Project",
            "Box Project",
            "Cylindrical Project",
            "Snap to Grid",
            "Snap Pixels",
            "Show UV Checker",
        ],
    ),
    (
        CdmwTopMenu::View,
        &[
            "Frame Selected",
            "Orbit",
            "Front",
            "Back",
            "Top",
            "Bottom",
            "Yaw -15°",
            "Yaw +15°",
            "Bounds",
            "Bones",
            "Persistent edit colours",
            "Screen grid (overlay)",
            "Hide selection highlight",
            "Overlay appearance",
            "Wire width",
            "Keyboard Shortcuts...",
            "Viewport Shading",
        ],
    ),
    (
        CdmwTopMenu::Output,
        &[
            "Choose Free Edit...",
            "Export Free Edit Package",
            "Export Rig GLB…",
            "Open Package in CDMW...",
        ],
    ),
    (
        CdmwTopMenu::Blender,
        &[
            "Send options",
            "Edit in Blender",
            "Fast Apply (clean edits)",
        ],
    ),
];

const TAB_LABELS: [(CdmwInspectorTab, &[&str]); 5] = [
    (
        CdmwInspectorTab::Material,
        &[
            "Translucency (experimental)",
            "Material colours",
            "Glow (experimental)",
            "Shader experiments",
        ],
    ),
    (
        CdmwInspectorTab::Import,
        &["Apply Replacement", "Imported Materials & Textures"],
    ),
    (
        CdmwInspectorTab::Layers,
        &["Copy Selection", "Paste New Layer"],
    ),
    (CdmwInspectorTab::History, &["Restore through here"]),
    (CdmwInspectorTab::Paint, &["Start batch"]),
];

const PARTS_MENU_LABELS: [&str; 8] = [
    "All",
    "None",
    "Hide Selected",
    "Show All",
    "Show all islands",
    "Part colors",
    "Island colors",
    "Open Parts on hover",
];

impl HeadlessUi {
    fn new(application: LabApplication, size: egui::Vec2) -> Self {
        let mut ui = Self {
            application,
            size,
            scale_factor: 1.0,
            output: FullOutput::default(),
            integrated_cdmw: false,
            last_actions: Vec::new(),
        };
        // egui resolves panel widths and font layout on the first frames.
        ui.frame(Vec::new());
        ui.frame(Vec::new());
        ui
    }

    fn new_integrated_cdmw(mut application: LabApplication, size: egui::Vec2) -> Self {
        application.cdmw_orbit_mode = true;
        application.cdmw_state = json!({
            "base_revision": 0,
            "undo_count": 0,
            "redo_count": 0,
            "history_cursor": 0,
            "history_entries": [],
            "output_policy": "exact_game_asset",
            "output_destination_ready": false,
            "authoring_enabled": true,
            "output_policy_reason": "",
            "geometry_layers": {
                "active_layer_id": "base",
                "clipboard_ready": false,
                "layers": [{"layer_id": "base", "name": "Base", "submesh_indices": [0], "visible": true, "base": true}]
            },
            "morph_refit": {"available_profiles": [], "values": []}
        });
        let mut ui = Self {
            application,
            size,
            scale_factor: 1.0,
            output: FullOutput::default(),
            integrated_cdmw: true,
            last_actions: Vec::new(),
        };
        ui.frame(Vec::new());
        ui.frame(Vec::new());
        ui
    }

    // Control behavior tests explicitly open the surrounding sections. Startup
    // and persistence tests use new_integrated_cdmw to exercise closed defaults.
    fn new_integrated_cdmw_for_controls(application: LabApplication, size: egui::Vec2) -> Self {
        let mut ui = Self::new_integrated_cdmw(application, size);
        for label in ["Transform", "Sculpt", "Physics"] {
            ui.click_tool_button(label).expect("open tool section");
        }
        ui.scroll_tool_rail(2_000.0);
        ui.scroll_inspector(2_000.0);
        ui
    }

    fn frame(&mut self, events: Vec<Event>) {
        for event in &events {
            let window_event = match event {
                // The window loop records raw modifier changes in arrival order.
                Event::ModifiersChanged(modifiers) => {
                    self.application.raw_modifiers = *modifiers;
                    None
                }
                Event::PointerMoved(position) => Some(WindowEvent::CursorMoved {
                    device_id: DeviceId::dummy(),
                    position: winit::dpi::PhysicalPosition::new(
                        f64::from(position.x) * self.scale_factor,
                        f64::from(position.y) * self.scale_factor,
                    ),
                }),
                Event::PointerButton {
                    button, pressed, ..
                } => Some(WindowEvent::MouseInput {
                    device_id: DeviceId::dummy(),
                    state: if *pressed {
                        ElementState::Pressed
                    } else {
                        ElementState::Released
                    },
                    button: match button {
                        PointerButton::Primary => MouseButton::Left,
                        PointerButton::Secondary => MouseButton::Right,
                        PointerButton::Middle => MouseButton::Middle,
                        _ => panic!("unsupported test pointer button"),
                    },
                }),
                _ => None,
            };
            if let Some(window_event) = window_event {
                self.application
                    .capture_viewport_pointer_event(&window_event, self.scale_factor);
            }
        }
        let context = self.application.egui_context.clone();
        let mut actions = Vec::new();
        self.output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, self.size)),
                events,
                ..Default::default()
            },
            |ui| {
                actions.extend(if self.integrated_cdmw {
                    self.application.draw_cdmw_ui(ui)
                } else {
                    self.application.draw_ui(ui)
                })
            },
        );
        if !actions.is_empty() {
            self.last_actions.clone_from(&actions);
        }
        self.application.handle_actions(
            actions
                .into_iter()
                .filter(|action| {
                    !matches!(
                        action,
                        UiAction::ChooseCdmwFreeEdit
                            | UiAction::ChooseCdmwExport(_)
                            | UiAction::ChooseCdmwRigExport
                            | UiAction::ChooseCdmwRigClip
                            | UiAction::ChooseCdmwRigDonor
                            | UiAction::ChooseCdmwMorphPreset { .. }
                            | UiAction::ChooseCdmwRefitMesh { .. }
                            | UiAction::ChooseCdmwRefitRecipe { .. }
                            | UiAction::ChooseCdmwRefitShape { .. }
                            | UiAction::ChooseClothCollisionInput { .. }
                    )
                })
                .collect(),
        );
        self.output.textures_delta.clear();
        assert!(self.application.window.is_none());
        assert!(self.application.renderer.is_none());
    }

    fn open_rig_page(&mut self) {
        self.application.cancel_active_gesture("Rig test");
        self.application.cdmw_rail_page = Some(CdmwRailPage::RigWeights);
        self.application.viewport_tool = ViewportTool::Select;
        self.application.selection_domain = SelectionDomain::Vertex;
        self.application.cdmw_orbit_mode = false;
        self.frame(Vec::new());
        self.frame(Vec::new());
    }

    fn click_tool_button(&mut self, label: &str) -> TestResult {
        self.scroll_tool_rail(2_000.0);
        for _ in 0..32 {
            if let Some(row) = self.tool_row(label) {
                self.click_at(row.center());
                self.settle_layout();
                return Ok(());
            }
            self.scroll_tool_rail(-120.0);
        }
        Err(format!("missing tool row {label:?}").into())
    }

    fn tool_row(&self, label: &str) -> Option<Rect> {
        let left = self.application.viewport_rect?.left();
        // A tool name can also be a dropdown value (for example Smooth falloff).
        self.output
            .shapes
            .iter()
            .filter_map(|clipped| {
                let egui::Shape::Text(text) = &clipped.shape else {
                    return None;
                };
                let rect = text.visual_bounding_rect();
                (text.galley.job.text == label
                    && rect.right() < left
                    && clipped.clip_rect.right() <= left + 5.0
                    && clipped.clip_rect.contains_rect(rect))
                .then_some(rect)
            })
            .min_by(|a, b| a.top().total_cmp(&b.top()))
    }

    fn label_rect(&self, label: &str) -> Option<Rect> {
        self.label_rect_where(label, |_| true)
    }

    fn rectangle_fills_at(&self, point: Pos2) -> Vec<Color32> {
        self.output
            .shapes
            .iter()
            .filter_map(|clipped| match &clipped.shape {
                egui::Shape::Rect(shape)
                    if shape.rect.contains(point) && shape.fill != Color32::TRANSPARENT =>
                {
                    Some(shape.fill)
                }
                _ => None,
            })
            .collect()
    }

    fn label_rect_where(&self, label: &str, accepts: impl Fn(Rect) -> bool) -> Option<Rect> {
        let screen = Rect::from_min_size(Pos2::ZERO, self.size);
        self.output.shapes.iter().rev().find_map(|clipped| {
            let egui::Shape::Text(text) = &clipped.shape else {
                return None;
            };
            let rectangle = text.visual_bounding_rect();
            (text.galley.job.text == label
                && clipped.clip_rect.contains_rect(rectangle)
                && screen.contains_rect(rectangle)
                && accepts(rectangle))
            .then_some(rectangle)
        })
    }

    fn list_checkbox_rect(
        &mut self,
        row: &str,
        column: &str,
    ) -> Result<Rect, Box<dyn std::error::Error>> {
        let header = self.reveal(column)?;
        let row = self.reveal(row)?;
        self.output
            .shapes
            .iter()
            .filter_map(|clipped| match &clipped.shape {
                egui::Shape::Rect(shape)
                    if (8.0..=40.0).contains(&shape.rect.width())
                        && (8.0..=40.0).contains(&shape.rect.height())
                        && (shape.rect.center().y - row.center().y).abs() < 3.0
                        && clipped.clip_rect.contains_rect(shape.rect) =>
                {
                    Some(shape.rect)
                }
                _ => None,
            })
            .min_by(|a, b| {
                (a.center().x - header.center().x)
                    .abs()
                    .total_cmp(&(b.center().x - header.center().x).abs())
            })
            .filter(|rect| (rect.center().x - header.center().x).abs() < header.width() * 0.5 + 8.0)
            .ok_or_else(|| format!("painted {column} checkbox beside {row:?}").into())
    }

    fn actions_from_part_checkbox(
        &mut self,
        index: usize,
        column: &str,
    ) -> Result<Vec<UiAction>, Box<dyn std::error::Error>> {
        let name = self.application.document.as_ref().ok_or("document")?.lods
            [self.application.active_lod_index]
            .submeshes[index]
            .name
            .clone();
        let rect = self.list_checkbox_rect(&format!("{index}: {name}"), column)?;
        self.last_actions.clear();
        self.click_at(rect.center());
        Ok(std::mem::take(&mut self.last_actions))
    }

    fn scroll_inspector(&mut self, distance: f32) {
        let viewport = self.application.viewport_rect.expect("viewport");
        // The tab under the Parts list reaches the bottom of the window.
        let position = egui::pos2(
            (viewport.right() + self.size.x) * 0.5,
            viewport.bottom() - 60.0,
        );
        self.frame(vec![Event::PointerMoved(position), wheel_event(distance)]);
        for _ in 0..8 {
            self.frame(Vec::new());
        }
    }

    fn scroll_parts(&mut self, distance: f32) {
        let viewport = self.application.viewport_rect.expect("viewport");
        // Below the Parts row and the list's column titles.
        let position = egui::pos2(
            (viewport.right() + self.size.x) * 0.5,
            viewport.top() + 80.0,
        );
        self.frame(vec![Event::PointerMoved(position), wheel_event(distance)]);
        for _ in 0..8 {
            self.frame(Vec::new());
        }
    }

    fn scroll_tool_rail(&mut self, distance: f32) {
        let viewport = self.application.viewport_rect.expect("viewport");
        let position = egui::pos2(viewport.left() * 0.5, self.size.y * 0.5);
        self.frame(vec![Event::PointerMoved(position), wheel_event(distance)]);
        for _ in 0..8 {
            self.frame(Vec::new());
        }
    }

    /// Drops a top bar menu down, as a click on its button does.
    fn open_menu(&mut self, menu: CdmwTopMenu) {
        open_cdmw_top_menu(&self.application.egui_context, menu);
        self.settle_layout();
    }

    fn menu_rect(&self, menu: CdmwTopMenu) -> Option<Rect> {
        let context = &self.application.egui_context;
        crate::cdmw_ui::top_menus::cdmw_top_menu_shown(context, menu)
            .then(|| egui::AreaState::load(context, menu.area_id()))
            .flatten()
            .map(|area| area.rect())
    }

    fn close_menu(&mut self) {
        crate::cdmw_ui::top_menus::close_cdmw_top_menu(&self.application.egui_context);
        self.settle_layout();
    }

    /// Where the Parts list ends and the Inspector's tabs begin.
    fn parts_bottom(&self) -> f32 {
        self.application
            .egui_context
            .read_response(egui::Id::new(crate::cdmw_ui::inspector::CDMW_PARTS_SPLIT))
            .map_or(0.0, |divider| divider.rect.center().y)
    }

    fn open_tab(&mut self, tab: CdmwInspectorTab) {
        open_cdmw_inspector_tab(&self.application.egui_context, tab);
        self.settle_layout();
    }

    /// Clicks a control under one heading of a menu, for a name that two of its
    /// columns share.
    fn click_in_menu_column(&mut self, heading: &str, label: &str) -> TestResult {
        self.reveal(heading)?;
        // In a short window the control may be further down than its heading.
        for _ in 0..12 {
            if let Some(target) = self.label_rect_in_menu_column(heading, label) {
                self.click_at(target.center());
                self.settle_layout();
                return Ok(());
            }
            self.scroll_menu(CdmwTopMenu::View, -40.0);
        }
        Err(format!("missing {label:?} under {heading:?}").into())
    }

    fn label_rect_in_menu_column(&self, heading: &str, label: &str) -> Option<Rect> {
        let top = self.uncovered_label_rect(heading)?;
        let next = ["Camera", "Show", "Display", "Overlay appearance"]
            .into_iter()
            .filter_map(|other| self.uncovered_label_rect(other))
            .filter(|other| {
                (other.center().y - top.center().y).abs() < 4.0 && other.left() > top.left() + 4.0
            })
            .map(|other| other.left())
            .fold(f32::INFINITY, f32::min);
        self.label_rect_where(label, |rect| {
            rect.top() > top.bottom()
                && rect.left() > top.left() - 12.0
                && rect.right() < next - 4.0
        })
    }

    fn choose_display(&mut self, mode: &str) -> TestResult {
        self.open_menu(CdmwTopMenu::View);
        self.click_in_menu_column("Display", mode)?;
        self.close_menu();
        Ok(())
    }

    /// Clicks a control in the tool rail, for a name the Inspector also uses.
    fn click_in_rail(&mut self, label: &str) -> TestResult {
        let left = self.application.viewport_rect.ok_or("viewport")?.left();
        self.click_where(label, |rect| rect.right() < left)?;
        self.settle_layout();
        Ok(())
    }

    /// The button that opens the less used Parts commands.
    fn open_parts_menu(&mut self) -> TestResult {
        self.close_menu();
        if self.label_rect("Open Parts on hover").is_none() {
            self.click_sidebar("Parts menu")?;
        }
        Ok(())
    }

    /// Ticks a control in the Parts menu and closes the menu, so that it does not
    /// take the next pointer moves.
    fn choose_in_parts_menu(&mut self, label: &str) -> TestResult {
        self.open_parts_menu()?;
        self.click(label)?;
        if egui::Popup::is_any_open(&self.application.egui_context) {
            self.press_escape();
        }
        Ok(())
    }

    /// Opens the menu or tab that holds a control which is not on screen.
    fn open_home_of(&mut self, label: &str) -> TestResult {
        if PARTS_MENU_LABELS.contains(&label) {
            return self.open_parts_menu();
        }
        if let Some((menu, _)) = MENU_LABELS
            .iter()
            .find(|(_, labels)| labels.contains(&label))
        {
            self.open_menu(*menu);
            return Ok(());
        }
        let context = &self.application.egui_context;
        if !crate::cdmw_ui::top_menus::cdmw_top_menu_open(context) {
            return self.open_tab_of(label);
        }
        // What is left lies under the open menu.
        self.close_menu();
        self.open_tab_of(label)
    }

    fn open_tab_of(&mut self, label: &str) -> TestResult {
        if let Some((tab, _)) = TAB_LABELS
            .iter()
            .find(|(_, labels)| labels.contains(&label))
        {
            self.open_tab(*tab);
        }
        Ok(())
    }

    /// The control's place, unless an open menu covers it.
    fn uncovered_label_rect(&self, label: &str) -> Option<Rect> {
        let menu = CdmwTopMenu::ALL
            .into_iter()
            .filter_map(|menu| self.menu_rect(menu))
            .next();
        match menu {
            Some(menu) if self.integrated_cdmw => self
                .label_rect_where(label, |rect| menu.contains(rect.center()))
                .or_else(|| self.label_rect_where(label, |rect| !menu.intersects(rect))),
            _ => self.label_rect(label),
        }
    }

    fn scroll_menu(&mut self, menu: CdmwTopMenu, distance: f32) {
        let Some(rect) = self.menu_rect(menu) else {
            return;
        };
        self.frame(vec![
            Event::PointerMoved(rect.center()),
            wheel_event(distance),
        ]);
        for _ in 0..8 {
            self.frame(Vec::new());
        }
    }

    fn reveal(&mut self, label: &str) -> Result<Rect, Box<dyn std::error::Error>> {
        self.frame(Vec::new());
        if self.integrated_cdmw
            && ["Undo", "Redo"].contains(&label)
            && let Some(button) = self.sidebar_button(label)
        {
            return Ok(button.rect);
        }
        if let Some(rectangle) = self.uncovered_label_rect(label) {
            return Ok(rectangle);
        }
        if self.integrated_cdmw {
            self.open_home_of(label)?;
            if let Some(rectangle) = self.uncovered_label_rect(label) {
                return Ok(rectangle);
            }
            for menu in CdmwTopMenu::ALL {
                // In a short window a menu scrolls.
                if self.menu_rect(menu).is_some() {
                    self.scroll_menu(menu, 2_000.0);
                    for _ in 0..24 {
                        if let Some(rectangle) = self.uncovered_label_rect(label) {
                            return Ok(rectangle);
                        }
                        self.scroll_menu(menu, -60.0);
                    }
                }
            }
            self.scroll_tool_rail(2_000.0);
            for _ in 0..32 {
                if let Some(rectangle) = self.label_rect(label) {
                    return Ok(rectangle);
                }
                self.scroll_tool_rail(-120.0);
            }
            self.scroll_parts(2_000.0);
            for _ in 0..24 {
                if let Some(rectangle) = self.label_rect(label) {
                    return Ok(rectangle);
                }
                self.scroll_parts(-60.0);
            }
        }
        self.scroll_inspector(2_000.0);
        // Step by less than the shortest list window (about 110 px with large
        // text in a small window) so a row cannot be skipped over.
        for _ in 0..48 {
            if let Some(rectangle) = self.label_rect(label) {
                return Ok(rectangle);
            }
            self.scroll_inspector(-60.0);
        }
        Err(format!(
            "inspector control {label:?} is unreachable at {:?}",
            self.size
        )
        .into())
    }

    fn click_at(&mut self, position: Pos2) {
        self.frame(vec![Event::PointerMoved(position)]);
        self.frame(vec![pointer_button(position, PointerButton::Primary, true)]);
        self.frame(vec![pointer_button(
            position,
            PointerButton::Primary,
            false,
        )]);
        self.frame(Vec::new());
    }

    fn click(&mut self, label: &str) -> TestResult {
        let position = self.reveal(label)?.center();
        self.click_at(position);
        self.settle_layout();
        Ok(())
    }

    fn click_morph_tab(&mut self, label: &str) -> TestResult {
        let setup = self.reveal("Setup")?;
        let tab = self
            .label_rect_where(label, |rect| {
                (rect.center().y - setup.center().y).abs() < 8.0
                    && rect.left() >= setup.left() - 2.0
            })
            .ok_or_else(|| format!("morph tab {label:?} beside Setup"))?;
        self.click_at(tab.center());
        self.settle_layout();
        Ok(())
    }

    fn type_number_in_row(&mut self, label: &str, old: f64, new: &str) -> TestResult {
        let caption = label;
        let label = self.reveal(label)?;
        let position = self
            .output
            .shapes
            .iter()
            .filter_map(|shape| match &shape.shape {
                egui::Shape::Text(text)
                    if text.galley.job.text.replace('−', "-").parse::<f64>() == Ok(old)
                        && (-20.0..40.0).contains(
                            &(text.visual_bounding_rect().center().y - label.center().y),
                        ) =>
                {
                    Some(text.visual_bounding_rect().center())
                }
                _ => None,
            })
            .min_by(|a, b| {
                (a.y - label.center().y)
                    .abs()
                    .total_cmp(&(b.y - label.center().y).abs())
            })
            .ok_or_else(|| format!("editable number {old} beside or below {caption}"))?;
        self.click_at(position);
        self.frame(vec![Event::Text(new.into())]);
        self.frame(vec![key_event(egui::Key::Enter, true)]);
        self.frame(vec![key_event(egui::Key::Enter, false)]);
        Ok(())
    }

    fn sidebar_button(&self, label: &str) -> Option<egui::Response> {
        self.application
            .egui_context
            .read_response(egui::Id::new(("cdmw-sidebar-button", label)))
    }

    fn tool_window_rect(&self, label: &str) -> Result<Rect, Box<dyn std::error::Error>> {
        egui::AreaState::load(
            &self.application.egui_context,
            egui::Id::new(("cdmw-tool-window", label)),
        )
        .map(|area| area.rect())
        .ok_or_else(|| format!("missing {label} window").into())
    }

    fn drag_tool_window(&mut self, label: &str, delta: egui::Vec2) -> TestResult {
        let start = self.tool_window_rect(label)?.left_top() + egui::vec2(20.0, 16.0);
        let end = start + delta;
        self.frame(vec![Event::PointerMoved(start)]);
        self.frame(vec![pointer_button(start, PointerButton::Primary, true)]);
        self.frame(vec![Event::PointerMoved(start + delta * 0.5)]);
        self.frame(vec![Event::PointerMoved(end)]);
        self.frame(vec![pointer_button(end, PointerButton::Primary, false)]);
        self.settle_layout();
        Ok(())
    }

    fn click_sidebar(&mut self, label: &str) -> TestResult {
        for _ in 0..24 {
            if let Some(response) = self.sidebar_button(label)
                && response.interact_rect.contains(response.rect.center())
                && Rect::from_min_size(Pos2::ZERO, self.size).contains(response.rect.center())
            {
                self.click_at(response.rect.center());
                self.settle_layout();
                return Ok(());
            }
            let rail_header = self.sidebar_button("Expand Tools").ok_or("icon rail")?.rect;
            let distance = if self
                .sidebar_button(label)
                .is_some_and(|response| response.rect.top() < rail_header.bottom())
            {
                120.0
            } else {
                -120.0
            };
            let position = egui::pos2(rail_header.center().x, self.size.y * 0.5);
            self.frame(vec![Event::PointerMoved(position), wheel_event(distance)]);
            self.settle_layout();
        }
        Err(format!("sidebar button {label:?} is unreachable at {:?}", self.size).into())
    }

    /// Everything on screen once the pointer rests on a control, so its tooltip too.
    fn hover_text(&mut self, label: &str) -> Result<String, Box<dyn std::error::Error>> {
        let shown = |ui: &Self| {
            ui.output
                .shapes
                .iter()
                .filter_map(|clipped| match &clipped.shape {
                    egui::Shape::Text(text) => Some(text.galley.job.text.clone()),
                    _ => None,
                })
                .collect::<Vec<_>>()
        };
        let point = self.reveal(label)?.center();
        let before = shown(self);
        self.frame(vec![Event::PointerMoved(point)]);
        for _ in 0..50 {
            self.frame(Vec::new());
        }
        Ok(shown(self)
            .into_iter()
            .filter(|text| !before.contains(text))
            .collect::<Vec<_>>()
            .join("\n"))
    }

    fn press_escape(&mut self) {
        self.frame(vec![
            key_event(egui::Key::Escape, true),
            key_event(egui::Key::Escape, false),
        ]);
        self.settle_layout();
    }

    fn settle_layout(&mut self) {
        if self.integrated_cdmw {
            for _ in 0..16 {
                self.frame(Vec::new());
            }
        }
    }

    fn click_where(&mut self, label: &str, accepts: impl Fn(Rect) -> bool) -> TestResult {
        self.frame(Vec::new());
        let rectangle = self
            .label_rect_where(label, accepts)
            .ok_or_else(|| format!("missing scoped control {label:?}"))?;
        self.click_at(rectangle.center());
        Ok(())
    }

    fn actions_from_click(
        &mut self,
        label: &str,
    ) -> Result<Vec<UiAction>, Box<dyn std::error::Error>> {
        self.last_actions.clear();
        self.click(label)?;
        Ok(std::mem::take(&mut self.last_actions))
    }

    fn actions_from_button_edge(
        &mut self,
        label: &str,
        right_edge: bool,
    ) -> Result<Vec<UiAction>, Box<dyn std::error::Error>> {
        self.settle_layout();
        let text = self.reveal(label)?;
        self.actions_from_edge_around(text, right_edge)
    }

    fn actions_from_edge_around(
        &mut self,
        text: Rect,
        right_edge: bool,
    ) -> Result<Vec<UiAction>, Box<dyn std::error::Error>> {
        // Use the painted button, including its padding. A partially overlapping
        // viewport can steal edge clicks while the label's center still works.
        let button = self
            .output
            .shapes
            .iter()
            .filter_map(|clipped| {
                let egui::Shape::Rect(shape) = &clipped.shape else {
                    return None;
                };
                (shape.fill != Color32::TRANSPARENT && shape.rect.contains_rect(text))
                    .then_some(shape.rect)
            })
            .min_by(|a, b| a.area().total_cmp(&b.area()))
            .ok_or_else(|| format!("missing painted button around {text:?}"))?;
        let x = if right_edge {
            button.right() - 2.0
        } else {
            button.left() + 2.0
        };
        self.last_actions.clear();
        self.click_at(egui::pos2(x, button.center().y));
        self.settle_layout();
        Ok(std::mem::take(&mut self.last_actions))
    }

    fn choose(&mut self, label: &str, current: &str, next: &str) -> TestResult {
        let row = self.reveal(label)?;
        // A control with the same text can share the row's height in the other
        // sidebar, such as Part colors in Parts beside Viewport's Display.
        let viewport = self.application.viewport_rect;
        let same_side = |rectangle: Rect| {
            viewport.is_none_or(|viewport| {
                (rectangle.center().x < viewport.center().x)
                    == (row.center().x < viewport.center().x)
            })
        };
        let selected = self
            .label_rect_where(current, |rectangle| {
                same_side(rectangle) && (rectangle.center().y - row.center().y).abs() < row.height()
                    || (rectangle.top() >= row.bottom()
                        && rectangle.top() - row.bottom()
                            < row.height()
                                + self
                                    .application
                                    .egui_context
                                    .style_of(self.application.egui_context.theme())
                                    .spacing
                                    .item_spacing
                                    .y
                        && (rectangle.left() - row.left()).abs() < 16.0)
            })
            .ok_or_else(|| format!("missing current value {current:?} near {label:?}"))?;
        self.click_at(selected.center());
        let option = self
            .label_rect(next)
            .ok_or_else(|| format!("missing open-menu option {next:?}"))?;
        self.click_at(option.center());
        Ok(())
    }

    fn projected_point(
        &mut self,
        domain: SelectionDomain,
    ) -> Result<Vec2, Box<dyn std::error::Error>> {
        self.frame(Vec::new());
        let rectangle = self.application.viewport_rect.ok_or("viewport")?;
        assert!(self.application.ensure_projection(rectangle));
        self.application
            .projection
            .as_ref()
            .ok_or("projection")?
            .interaction
            .elements
            .iter()
            .find_map(|element| {
                matches!(
                    (domain, element.handle),
                    (SelectionDomain::Vertex, ProjectedHandle::Vertex(_))
                        | (SelectionDomain::Edge, ProjectedHandle::Edge(_))
                        | (SelectionDomain::Face, ProjectedHandle::Face(_))
                )
                .then_some(element.position)
            })
            .ok_or_else(|| "missing projected selection candidate".into())
    }

    fn drag(&mut self, points: &[Vec2], button: PointerButton) {
        let start = egui::pos2(points[0].x, points[0].y);
        let end = points.last().expect("drag points");
        let mut events = vec![
            Event::PointerMoved(start),
            pointer_button(start, button, true),
        ];
        events.extend(
            points[1..]
                .iter()
                .map(|point| Event::PointerMoved(egui::pos2(point.x, point.y))),
        );
        events.push(pointer_button(egui::pos2(end.x, end.y), button, false));
        // A complete fast drag may arrive before one redraw. The live bounded
        // queue must retain both endpoints and all meaningful intermediate input.
        self.frame(events);
        self.frame(Vec::new());
    }
}

fn pointer_button(position: Pos2, button: PointerButton, pressed: bool) -> Event {
    Event::PointerButton {
        pos: position,
        button,
        pressed,
        modifiers: egui::Modifiers::NONE,
    }
}

fn lod_one_application() -> Result<LabApplication, Box<dyn std::error::Error>> {
    let mut application = two_lod_application()?;
    application.handle_actions(vec![UiAction::SwitchLod(1)]);
    Ok(application)
}

fn two_part_application() -> Result<LabApplication, Box<dyn std::error::Error>> {
    let mut application = triangle_application()?;
    let mut document = Arc::unwrap_or_clone(application.document.take().ok_or("document")?);
    let first = document
        .lods
        .first_mut()
        .and_then(|lod| lod.submeshes.first_mut())
        .ok_or("first part")?;
    first.name = "Part A".to_owned();
    first.material = "Material A".to_owned();
    let mut second = first.clone();
    second.name = "Part B".to_owned();
    second.material = "Material B".to_owned();
    for position in &mut second.positions {
        position[0] += 3.0;
    }
    document.lods[0].submeshes.push(second);
    let mesh = WorkingMesh::from_document(&document)?;
    application.camera.frame_all(&mesh);
    application.mesh = Some(mesh);
    application.document = Some(Arc::new(document));
    application.projection = None;
    Ok(application)
}

/// More parts than the Parts list has room for.
fn many_part_application() -> Result<LabApplication, Box<dyn std::error::Error>> {
    let mut application = two_part_application()?;
    let document = Arc::make_mut(application.document.as_mut().ok_or("document")?);
    let parts = &mut document.lods[0].submeshes;
    for index in 2..60 {
        let mut part = parts[0].clone();
        part.name = format!("Part {index}");
        parts.push(part);
    }
    application.mesh = Some(WorkingMesh::from_document(document)?);
    Ok(application)
}

fn overlapping_parts_application() -> Result<LabApplication, Box<dyn std::error::Error>> {
    let mut application = triangle_application()?;
    let mut document = Arc::unwrap_or_clone(application.document.take().ok_or("document")?);
    let first = document
        .lods
        .first_mut()
        .and_then(|lod| lod.submeshes.first_mut())
        .ok_or("front part")?;
    for position in &mut first.positions {
        position[2] = 0.25;
    }
    let mut second = first.clone();
    second.name = "Back".to_owned();
    for position in &mut second.positions {
        position[2] = -0.25;
    }
    document.lods[0].submeshes.push(second);
    let mesh = WorkingMesh::from_document(&document)?;
    application.camera.frame_all(&mesh);
    application.mesh = Some(mesh);
    application.document = Some(Arc::new(document));
    application.projection = None;
    Ok(application)
}

fn selected_count(
    ui: &HeadlessUi,
    domain: SelectionDomain,
) -> Result<usize, Box<dyn std::error::Error>> {
    let selection = &ui.application.mesh.as_ref().ok_or("mesh")?.selection;
    Ok(match domain {
        SelectionDomain::Vertex => selection.vertices.len(),
        SelectionDomain::Edge => selection.edges.len(),
        SelectionDomain::Face => selection.faces.len(),
    })
}

fn has_mesh_action(actions: &[UiAction], expected: &str) -> bool {
    actions.iter().any(
        |action| matches!(action, UiAction::CdmwMeshAction { action, .. } if *action == expected),
    )
}

fn has_topology_action(actions: &[UiAction], expected: &str) -> bool {
    actions.iter().any(
        |action| matches!(action, UiAction::CdmwTopology { action, .. } if *action == expected),
    )
}

fn has_host_command(actions: &[UiAction], expected: &str) -> bool {
    actions.iter().any(
        |action| matches!(action, UiAction::CdmwCommand { command, .. } if *command == expected),
    )
}

fn parts_actions_from_click(
    ui: &mut HeadlessUi,
    label: &str,
) -> Result<Vec<UiAction>, Box<dyn std::error::Error>> {
    let row = ui.reveal("Duplicate")?;
    ui.last_actions.clear();
    ui.click_where(label, |rect| {
        (rect.center().y - row.center().y).abs() < row.height()
    })?;
    Ok(std::mem::take(&mut ui.last_actions))
}

#[test]
fn integrated_parts_selection_and_actions_use_the_painted_controls() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        overlapping_parts_application()?,
        egui::vec2(1280.0, 900.0),
    );
    let name = ui.application.document.as_ref().ok_or("document")?.lods[0].submeshes[0]
        .name
        .clone();
    ui.application
        .ensure_projection(ui.application.viewport_rect.ok_or("viewport")?);
    assert!(ui.application.projection.is_some());
    ui.click(&format!("0: {name}"))?;
    assert_eq!(ui.application.selected_part_indices(), vec![0]);
    assert!(
        ui.application.projection.is_none(),
        "part selection did not refresh the viewport"
    );
    ui.click("All")?;
    assert_eq!(ui.application.selected_part_indices(), vec![0, 1]);
    ui.click("None")?;
    assert!(ui.application.selected_part_indices().is_empty());
    ui.open_parts_menu()?;
    ui.click_where("Invert", |rect| rect.center().x > 900.0)?;
    assert_eq!(ui.application.selected_part_indices(), vec![0, 1]);
    ui.click(&format!("0: {name}"))?;
    assert_eq!(ui.application.selected_part_indices(), vec![1]);
    // Exact output exposes an actionable route to the supported output policy.
    assert!(!has_host_command(
        &parts_actions_from_click(&mut ui, "Delete")?,
        "topology"
    ));
    ui.settle_layout();
    ui.reveal("Delete unavailable")?;
    ui.click("Close")?;
    ui.open_menu(CdmwTopMenu::Output);
    ui.reveal("Free Edit")?;
    ui.press_escape();
    assert!(ui.menu_rect(CdmwTopMenu::Output).is_none());
    assert_eq!(ui.application.selected_part_indices(), vec![1]);
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 1,
        event: "command_result",
        label: "Select parts".to_owned(),
        origin: Some(CdmwRequestOrigin::Selection),
    });
    assert!(!has_host_command(
        &parts_actions_from_click(&mut ui, "Delete")?,
        "topology"
    ));
    ui.application.cdmw_pending_request = None;
    let mesh = ui.application.mesh.as_mut().ok_or("mesh")?;
    let mut mixed = mesh.selection.clone();
    mixed.faces.insert(mesh.faces().next().ok_or("face")?.0);
    mesh.set_selection(mixed)?;
    for (label, expected) in [("Duplicate", "duplicate"), ("Delete", "delete")] {
        let actions = parts_actions_from_click(&mut ui, label)?;
        assert!(actions.iter().any(|action| matches!(
            action, UiAction::CdmwCommand { command: "topology", arguments, .. } if arguments["action"] == expected
                && arguments["selection"]["source_indices"] == json!([1])
                && arguments["selection"]["faces_by_submesh"] == json!({}))),
            "{label}: {actions:?}; selected {:?}; busy {}; status {}",
            ui.application.selected_part_indices(), ui.application.cdmw_busy(), ui.application.status);
    }
    ui.click("All")?;
    assert!(!has_host_command(
        &parts_actions_from_click(&mut ui, "Delete")?,
        "topology"
    ));
    ui.reveal("Keep at least one part when deleting")?;
    ui.click("Close")?;
    ui.click("None")?;
    for label in ["Delete", "Duplicate"] {
        assert!(!has_host_command(
            &parts_actions_from_click(&mut ui, label)?,
            "topology"
        ));
    }
    Ok(())
}

#[test]
fn integrated_parts_visibility_filters_drawing_and_selection_without_changing_geometry()
-> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        overlapping_parts_application()?,
        egui::vec2(1280.0, 900.0),
    );
    let original = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    ui.click("1: Back")?;
    ui.click("Hide Selected")?;
    assert!(ui.application.selected_part_indices().is_empty());
    assert_eq!(
        ui.application.cdmw_visible_submeshes(),
        Some(HashSet::from([0]))
    );
    let snapshot = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .draw_snapshot_for_submeshes(&HashSet::from([0]));
    assert_eq!(snapshot.indices.len(), 3);
    ui.click("All")?;
    assert_eq!(ui.application.selected_part_indices(), vec![0]);
    ui.open_parts_menu()?;
    ui.click_where("Invert", |rect| rect.center().x > 900.0)?;
    assert!(ui.application.selected_part_indices().is_empty());
    ui.click("1: Back")?;
    assert!(
        ui.application.selected_part_indices().is_empty(),
        "hidden part was selectable"
    );
    let checkbox = ui.list_checkbox_rect("1: Back", "View")?;
    ui.click_at(checkbox.center());
    assert!(ui.application.cdmw_hidden_parts.is_empty());
    ui.click("1: Back")?;
    ui.click("Hide Selected")?;
    ui.click("Show All")?;
    assert!(ui.application.cdmw_hidden_parts.is_empty());
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        original
    );
    assert_eq!(ui.application.cdmw_transaction_attempts, 0);
    Ok(())
}

#[test]
fn integrated_parts_rows_stay_compact_with_long_names_and_materials() -> TestResult {
    let mut application = overlapping_parts_application()?;
    for (index, part) in Arc::make_mut(application.document.as_mut().ok_or("document")?).lods[0]
        .submeshes
        .iter_mut()
        .enumerate()
    {
        part.name = format!("cd_phm_00_long_part_name_{index}_{}", "damian_".repeat(8));
        part.material = "CD_PHW_00_Long_Material_Name".repeat(4);
    }
    let mut ui =
        HeadlessUi::new_integrated_cdmw_for_controls(application, egui::vec2(1000.0, 650.0));
    ui.frame(Vec::new());
    let rows = ui
        .output
        .shapes
        .iter()
        .filter_map(|clipped| match &clipped.shape {
            egui::Shape::Text(text)
                if text.galley.job.text.starts_with("0: cd_phm_")
                    || text.galley.job.text.starts_with("1: cd_phm_") =>
            {
                assert_eq!(
                    text.galley.rows.len(),
                    1,
                    "part name wrapped into multiple rows"
                );
                assert!(text.visual_bounding_rect().right() <= ui.size.x);
                Some(text.visual_bounding_rect())
            }
            _ => None,
        })
        .collect::<Vec<_>>();
    assert_eq!(rows.len(), 2);
    assert!((rows[1].left() - rows[0].left()).abs() <= 2.0, "{rows:?}");
    assert!((rows[1].center().y - rows[0].center().y).abs() <= 72.0);
    Ok(())
}

#[test]
fn integrated_parts_visibility_follows_surviving_parts_and_respects_layers() -> TestResult {
    let root = tempdir()?;
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        overlapping_parts_application()?,
        egui::vec2(1280.0, 900.0),
    );
    ui.application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "parts",
        1,
        0,
    ));
    let original = ui
        .application
        .document
        .as_deref()
        .cloned()
        .ok_or("document")?;
    ui.application.cdmw_state["geometry_layers"]["layers"] = json!([
        {"submesh_indices": [0], "base": true, "visible": true},
        {"submesh_indices": [1], "base": false, "visible": false},
    ]);
    ui.application.set_cdmw_part_visibility(vec![0], false);
    assert_eq!(
        ui.application.cdmw_visible_submeshes(),
        Some(HashSet::new())
    );
    ui.application.set_cdmw_part_visibility(vec![0], true);
    assert_eq!(
        ui.application.cdmw_visible_submeshes(),
        Some(HashSet::from([0]))
    );
    ui.application.cdmw_state["geometry_layers"]["layers"][1]["visible"] = json!(true);
    ui.application.set_cdmw_part_visibility(vec![1], false);
    let mut changed = original.clone();
    changed.lods[0].submeshes.remove(0);
    ui.application.install_cdmw_document(changed)?;
    assert_eq!(ui.application.cdmw_hidden_parts, HashSet::from([0]));
    ui.application.install_cdmw_document(original)?;
    assert_eq!(ui.application.cdmw_hidden_parts, HashSet::from([1]));
    assert_eq!(ui.application.cdmw_transaction_attempts, 0);
    Ok(())
}

#[test]
fn integrated_cdmw_status_details_show_and_copy_complete_error() -> TestResult {
    let message = format!(
        "Import rejected: Missing imported material library: C:\\{}legacy_material.mtl",
        "a-long-folder-name\\".repeat(80)
    );
    for size in [egui::vec2(1440.0, 900.0), egui::vec2(1000.0, 650.0)] {
        let mut ui = HeadlessUi::new_integrated_cdmw(triangle_application()?, size);
        ui.application
            .egui_context
            .style_mut_of(ui.application.egui_context.theme(), |style| {
                style.interaction.tooltip_delay = 0.0
            });
        ui.application.status.clone_from(&message);
        ui.frame(Vec::new());
        ui.frame(Vec::new());
        let summary = ui.label_rect(&message).ok_or("status summary is clipped")?;
        assert!(ui.output.shapes.iter().any(|clipped| {
            matches!(&clipped.shape, egui::Shape::Text(text)
                if text.galley.job.text == message && text.galley.elided)
        }));
        ui.frame(vec![Event::PointerMoved(summary.center())]);
        ui.frame(Vec::new());
        ui.frame(Vec::new());
        assert!(
            ui.output.shapes.iter().any(|clipped| {
                matches!(&clipped.shape, egui::Shape::Text(text)
                if text.galley.job.text == message && !text.galley.elided)
            }),
            "hover must show the complete message"
        );
        ui.click("Details")?;
        assert!(
            ui.output.shapes.iter().any(|clipped| {
                matches!(&clipped.shape, egui::Shape::Text(text)
                if text.galley.job.text == message && !text.galley.elided
                    && text.galley.rows.len() > 1
                    && text.visual_bounding_rect().height() > clipped.clip_rect.height())
            }),
            "the complete message must wrap inside a bounded scroll area"
        );
        let (scroll_rect, text_top) = ui
            .output
            .shapes
            .iter()
            .find_map(|clipped| {
                let egui::Shape::Text(text) = &clipped.shape else {
                    return None;
                };
                (text.galley.job.text == message && !text.galley.elided)
                    .then_some((clipped.clip_rect, text.visual_bounding_rect().top()))
            })
            .ok_or("scrollable details text")?;
        let camera_revision = ui.application.camera.revision();
        ui.frame(vec![
            Event::PointerMoved(scroll_rect.center()),
            wheel_event(-240.0),
        ]);
        ui.settle_layout();
        assert!(
            ui.output.shapes.iter().any(|clipped| {
                matches!(&clipped.shape, egui::Shape::Text(text)
                if text.galley.job.text == message && !text.galley.elided
                    && text.visual_bounding_rect().top() < text_top)
            }),
            "Details must remain open and scroll to hidden text"
        );
        assert_eq!(ui.application.camera.revision(), camera_revision);
        let copy = ui.label_rect("Copy").ok_or("details copy button")?.center();
        ui.frame(vec![Event::PointerMoved(copy)]);
        assert!(
            ui.label_rect("Copy").is_some(),
            "Copy disappeared on move at {size:?}"
        );
        ui.frame(vec![pointer_button(copy, PointerButton::Primary, true)]);
        assert!(
            ui.label_rect("Copy").is_some(),
            "Copy disappeared on press at {size:?}"
        );
        ui.frame(vec![pointer_button(copy, PointerButton::Primary, false)]);
        assert_eq!(ui.application.status, message, "details changed the status");
        assert!(
            ui.output.platform_output.commands.iter().any(|command| {
                matches!(command, egui::OutputCommand::CopyText(text) if text == &message)
            }),
            "Copy must retain the entire message, including its hidden tail"
        );
    }
    Ok(())
}

#[test]
fn integrated_cdmw_layout_keeps_product_surfaces_reachable_across_sizes() -> TestResult {
    for size in [
        egui::vec2(1_440.0, 900.0),
        egui::vec2(1_000.0, 650.0),
        egui::vec2(800.0, 1_200.0),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(triangle_application()?, size);
        assert!(
            ui.label_rect("Mesh Editor").is_none(),
            "redundant Mesh Editor heading should stay out of cdmw_session_bar at {size:?}"
        );
        for label in [
            "Finish Edit Mesh",
            "Select",
            "Mesh",
            "UV",
            "View",
            "Blender",
            "Output: Exact",
            "Tools",
            "Selection",
            "Transform",
            "Sculpt",
            "Physics",
            "Rig",
            "Move",
            "Rotate",
            "Scale",
            "Grab",
            "Smooth",
            "Inflate",
            "Pinch",
            "Morph & Refit",
            "Cloth",
            "Jiggle",
            "Parts",
            "Mesh islands",
            "Material",
            "Vertex",
            "Layers",
            "History",
            "Paint",
            // One control from each menu, down to its last row.
            "Create Part",
            "Weld",
            "Copy Source Normals",
            "Show UV Checker",
            "Orbit",
            "Wire width",
            "Keyboard Shortcuts...",
            "Edit in Blender",
            "Open Package in CDMW...",
        ] {
            assert!(ui.reveal(label).is_ok(), "missing {label:?} at {size:?}");
        }
        let viewport = ui.application.viewport_rect.ok_or("viewport")?;
        assert!(
            viewport.width() > 100.0,
            "viewport too narrow at {size:?}: {viewport:?}"
        );
        assert!(
            viewport.height() > 100.0,
            "viewport too short at {size:?}: {viewport:?}"
        );
    }
    Ok(())
}

#[test]
fn integrated_wide_layout_compacts_chrome_and_groups_tool_rows() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 900.0),
    );

    assert!(ui.label_rect("Game / Mod output").is_none());
    assert!(ui.label_rect("Mesh Editor").is_none());

    // The menus' buttons, then Finish.
    let header = |ui: &HeadlessUi| -> Result<Vec<Rect>, Box<dyn std::error::Error>> {
        let context = &ui.application.egui_context;
        let mut buttons = CdmwTopMenu::ALL
            .into_iter()
            .map(|menu| context.data(|data| data.get_temp::<Rect>(menu.button_id())))
            .collect::<Option<Vec<_>>>()
            .ok_or("a menu is not in the header")?;
        buttons.push(ui.label_rect("Finish Edit Mesh").ok_or("Finish")?);
        Ok(buttons)
    };
    let compact = header(&ui)?;
    for rect in &compact {
        assert!(rect.top() >= 2.0, "{rect:?} crowds the top border");
        assert!(
            (rect.center().y - compact[0].center().y).abs() < 6.0,
            "{rect:?} is not in the compact header"
        );
    }

    let ready = ui.label_rect("Ready").ok_or("Ready")?;
    assert!(
        ready.top() > ui.size.y - 40.0,
        "the status is not in the compact footer: {ready:?}"
    );

    for labels in [
        ["Move", "Rotate", "Scale"],
        ["Grab", "Bend", "Smooth"],
        ["Inflate", "Pinch", ""],
    ] {
        ui.reveal(labels[0])?;
        ui.settle_layout();
        let first_y = ui.tool_row(labels[0]).ok_or(labels[0])?.center().y;
        for label in labels.into_iter().filter(|label| !label.is_empty()) {
            let y = ui.tool_row(label).ok_or(label)?.center().y;
            assert!(
                (y - first_y).abs() < 2.0,
                "{label} at {y} is not grouped with its tool row at {first_y}"
            );
        }
    }

    let collapsed =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1_440.0, 900.0));
    assert!(
        collapsed.label_rect("Morph & Refit").is_some(),
        "the complete collapsed tool index should be visible without scrolling at 900 points"
    );
    let viewport = ui.application.viewport_rect.ok_or("viewport")?;
    assert!(
        viewport.height() > 800.0,
        "wide chrome leaves too little viewport height: {viewport:?}"
    );

    // Large text no longer fits on one line, so Output and Finish take a second one.
    ui.size.x = 700.0;
    ui.application.apply_cdmw_theme_payload(&json!({
        "variant": "dark",
        "density": "comfortable",
        "font_point_size": 18.0,
        "data_font_point_size": 16.0,
        "palette": {}
    }));
    ui.settle_layout();
    let themed = header(&ui)?;
    let (menus, routes) = themed.split_at(4);
    for rect in menus {
        assert!(rect.top() >= 1.0, "a themed menu is clipped: {rect:?}");
        assert!((rect.center().y - menus[0].center().y).abs() < 8.0);
    }
    for rect in routes {
        assert!(rect.right() <= ui.size.x, "{rect:?} leaves the window");
        assert!(
            rect.center().y > menus[0].center().y + 8.0,
            "large themed controls should use the readable two-row fallback"
        );
    }
    Ok(())
}

#[test]
fn integrated_sidebar_toggles_reclaim_space_without_changing_the_edit_session() -> TestResult {
    for (size, font_size, density) in [
        (egui::vec2(1440.0, 900.0), 10.0, "compact"),
        (egui::vec2(1000.0, 650.0), 18.0, "comfortable"),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(triangle_application()?, size);
        ui.application.apply_cdmw_theme_payload(&json!({
            "font_point_size": font_size, "density": density,
        }));
        ui.settle_layout();
        ui.click("Select All")?;
        ui.click_tool_button("Move")?;
        ui.application.cdmw_state["replacement"] = json!({
            "comparison": "edit",
            "parts": [{"index": 0, "id": "stable:0", "name": "Triangle", "included": false}],
        });
        ui.settle_layout();
        let viewport = ui.application.viewport_rect.ok_or("viewport")?;
        let mesh_before = format!("{:?}", ui.application.mesh);
        let document_before = format!("{:?}", ui.application.document);
        let state_before = ui.application.cdmw_state.clone();
        let hidden_parts_before = ui.application.cdmw_hidden_parts.clone();
        let history_before = ui.application.history.undo_len();
        let transactions_before = ui.application.cdmw_transaction_attempts;
        let tool_before = ui.application.cdmw_rail_page;
        ui.last_actions.clear();

        ui.click_sidebar("Collapse Tools")?;
        let tools_hidden = ui.application.viewport_rect.ok_or("viewport")?;
        assert!(tools_hidden.width() > viewport.width() + 200.0);
        assert!(ui.sidebar_button("Expand Tools").is_some());
        assert!(ui.label_rect("Tools").is_none());
        assert!(ui.label_rect("Parts").is_some());

        ui.click_sidebar("Collapse Inspector")?;
        let both_hidden = ui.application.viewport_rect.ok_or("viewport")?;
        assert!(both_hidden.width() > tools_hidden.width() + 230.0);
        assert!(both_hidden.width() > size.x - 110.0);
        assert!(ui.sidebar_button("Expand Inspector").is_some());
        assert!(ui.label_rect("Parts").is_none());
        assert!(ui.label_rect("Finish Edit Mesh").is_some());

        ui.click_sidebar("Expand Tools")?;
        ui.click_sidebar("Expand Inspector")?;
        let restored = ui.application.viewport_rect.ok_or("viewport")?;
        assert!((restored.width() - viewport.width()).abs() < 1.0);
        assert!(ui.label_rect("Parts").is_some());
        assert!(
            ui.label_rect("Move").is_some(),
            "expanded sections must survive hiding"
        );

        ui.click_sidebar("Collapse Tools")?;
        ui.click_sidebar("Collapse Inspector")?;
        ui.click_sidebar("Expand Tools")?;
        ui.click_sidebar("Expand Inspector")?;
        assert_eq!(format!("{:?}", ui.application.mesh), mesh_before);
        assert_eq!(format!("{:?}", ui.application.document), document_before);
        assert_eq!(ui.application.cdmw_state, state_before);
        assert_eq!(ui.application.cdmw_hidden_parts, hidden_parts_before);
        assert_eq!(ui.application.history.undo_len(), history_before);
        assert_eq!(
            ui.application.cdmw_transaction_attempts,
            transactions_before
        );
        assert_eq!(ui.application.cdmw_rail_page, tool_before);
        assert!(
            ui.last_actions.is_empty(),
            "sidebar toggles must not dispatch edit actions"
        );
    }
    Ok(())
}

#[test]
fn integrated_sidebar_flyouts_use_available_height_and_full_content_width() -> TestResult {
    for (size, font, density) in [
        (egui::vec2(1440.0, 900.0), 10.0, "compact"),
        (egui::vec2(1000.0, 650.0), 18.0, "comfortable"),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw(triangle_application()?, size);
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size":font,"density":density}));
        ui.settle_layout();
        ui.click_sidebar("Collapse Tools")?;
        ui.click_sidebar("Select")?;
        let area = egui::AreaState::load(
            &ui.application.egui_context,
            egui::Id::new(("cdmw-tool-window", "Select")),
        )
        .ok_or("flyout")?
        .rect();
        assert!(
            ui.label_rect("Operation").is_some(),
            "Select's last setting should fit without scrolling: {area:?}"
        );
        let clip = ui
            .output
            .shapes
            .iter()
            .find_map(|shape| match &shape.shape {
                egui::Shape::Text(text) if text.galley.job.text == "Shape" => Some(shape.clip_rect),
                _ => None,
            })
            .ok_or("Shape clip")?;
        assert!(
            area.right() - clip.right() < 16.0,
            "content must use the flyout width: area={area:?}, clip={clip:?}"
        );
        ui.click_sidebar("Move")?;
        ui.click_sidebar("Select")?;
        assert!(
            ui.label_rect("Operation").is_some(),
            "a previous short tool must not limit the next tool's height"
        );
        ui.click_sidebar("Close Select settings")?;
        ui.click_sidebar("Close Move settings")?;
        ui.click_sidebar("Morph & Refit")?;
        ui.click("Setup")?;
        for _ in 0..12 {
            if ui.label_rect("Choose Parts").is_some() {
                break;
            }
            ui.scroll_tool_window("Morph & Refit", -100.0)?;
        }
        ui.click("Choose Parts")?;
        for _ in 0..12 {
            if ui.label_rect("Open Selection tool").is_some() {
                break;
            }
            ui.scroll_tool_window("Morph & Refit", -100.0)?;
        }
        ui.reveal("Open Selection tool")?;
        assert!(
            ui.label_rect("Reset").is_some(),
            "scrolling Setup must retain its actions"
        );
        ui.click("Open Selection tool")?;
        assert_eq!(ui.application.viewport_tool, ViewportTool::Select);
        assert!(ui.sidebar_button("Close Select settings").is_some());
        assert!(ui.sidebar_button("Close Morph & Refit settings").is_some());
    }
    Ok(())
}

#[test]
fn integrated_sidebar_icons_open_switch_close_and_pin_existing_tools() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.click_sidebar("Collapse Tools")?;
    let viewport = ui.application.viewport_rect.ok_or("viewport")?;
    for (label, page) in [
        ("Select", CdmwRailPage::Select),
        ("Move", CdmwRailPage::Move),
        ("Rotate", CdmwRailPage::Rotate),
        ("Scale", CdmwRailPage::Scale),
        ("Grab", CdmwRailPage::Grab),
        ("Smooth", CdmwRailPage::Smooth),
        ("Inflate", CdmwRailPage::Inflate),
        ("Pinch", CdmwRailPage::Pinch),
        ("Cloth", CdmwRailPage::Cloth),
        ("Jiggle", CdmwRailPage::Jiggle),
        ("Morph & Refit", CdmwRailPage::MorphRefit),
    ] {
        ui.click_sidebar(label)?;
        assert_eq!(ui.application.cdmw_rail_page, Some(page));
        assert!(
            ui.sidebar_button(&format!("Close {label} settings"))
                .is_some(),
            "{label}"
        );
        assert_eq!(ui.application.viewport_rect, Some(viewport));
        ui.click_sidebar(label)?;
        assert!(
            ui.sidebar_button(&format!("Close {label} settings"))
                .is_none(),
            "{label} should close on a second click"
        );
        assert_eq!(ui.application.cdmw_rail_page, Some(page));
    }
    ui.click_sidebar("Rig & Weights")?;
    assert_eq!(
        ui.application.cdmw_rail_page,
        Some(CdmwRailPage::RigWeights)
    );
    assert!(ui.label_rect("Sidebars").is_none());
    ui.click_sidebar("Move")?;
    ui.click_sidebar("Rotate")?;
    assert_eq!(ui.application.viewport_tool, ViewportTool::Rotate);
    ui.click_sidebar("Pin Rotate settings")?;
    assert!(
        ui.application
            .viewport_rect
            .ok_or("pinned viewport")?
            .width()
            < viewport.width() - 240.0
    );
    ui.click_sidebar("Unpin Rotate settings")?;
    assert_eq!(ui.application.viewport_rect, Some(viewport));
    ui.click_sidebar("Close Rotate settings")?;
    assert_eq!(ui.application.viewport_tool, ViewportTool::Rotate);
    assert!(!ui.application.cdmw_orbit_mode);
    ui.choose_display("Faces + Wire")?;
    ui.click_sidebar("Move")?;
    ui.click_sidebar("Rotate")?;
    ui.click_sidebar("Pin Rotate settings")?;
    ui.click_sidebar("Close Rotate settings")?;
    ui.click_sidebar("Close Move settings")?;
    assert_eq!(ui.application.viewport_rect, Some(viewport));
    assert_eq!(ui.application.viewport_tool, ViewportTool::Rotate);
    ui.click_sidebar("Move")?;
    assert_eq!(
        ui.application.viewport_rect,
        Some(viewport),
        "reopening closed settings starts with a flyout"
    );
    assert!(ui.sidebar_button("Pin Move settings").is_some());
    Ok(())
}

#[test]
fn integrated_sidebar_floating_panels_move_independently_and_keep_their_positions() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 980.0));
    ui.click_sidebar("Collapse Tools")?;
    let viewport = ui.application.viewport_rect.ok_or("viewport")?;
    let baseline = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    let selection = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .selection
        .clone();
    let history = ui.application.history.undo_len();
    let camera = ui.application.camera.revision();
    ui.click_sidebar("Move")?;
    let original = ui.tool_window_rect("Move")?;
    ui.drag_tool_window("Move", egui::vec2(320.0, 110.0))?;
    let moved = ui.tool_window_rect("Move")?;
    assert!(
        (moved.left() - original.left() - 320.0).abs() < 1.0,
        "{original:?} -> {moved:?}"
    );
    assert!(
        (moved.top() - original.top() - 110.0).abs() < 1.0,
        "{original:?} -> {moved:?}"
    );
    // Dragging a numeric setting belongs to its widget, not the window or mesh.
    let value = ui.label_rect("0.020").ok_or("Axis step value")?.center();
    let step = ui.application.transform_translate_step;
    ui.frame(vec![Event::PointerMoved(value)]);
    ui.frame(vec![pointer_button(value, PointerButton::Primary, true)]);
    ui.frame(vec![Event::PointerMoved(value + egui::vec2(30.0, 0.0))]);
    ui.frame(vec![pointer_button(
        value + egui::vec2(30.0, 0.0),
        PointerButton::Primary,
        false,
    )]);
    ui.settle_layout();
    assert_ne!(ui.application.transform_translate_step, step);
    assert_eq!(ui.tool_window_rect("Move")?, moved);
    ui.click_sidebar("Rotate")?;
    assert!(ui.sidebar_button("Close Move settings").is_some());
    assert!(ui.sidebar_button("Close Rotate settings").is_some());
    assert_eq!(ui.application.viewport_rect, Some(viewport));
    assert_eq!(ui.application.viewport_tool, ViewportTool::Rotate);
    let rotate = ui.tool_window_rect("Rotate")?;
    ui.drag_tool_window("Rotate", egui::vec2(0.0, 240.0))?;
    assert!(ui.tool_window_rect("Rotate")?.top() > rotate.top() + 239.0);
    assert_eq!(ui.tool_window_rect("Move")?, moved);

    // An open tool's icon brings its settings forward and activates the tool.
    // The next click closes just that panel, retaining the active tool.
    ui.click_sidebar("Move")?;
    assert_eq!(ui.application.viewport_tool, ViewportTool::Move);
    assert!(ui.sidebar_button("Close Move settings").is_some());
    ui.click_sidebar("Move")?;
    assert!(ui.sidebar_button("Close Move settings").is_none());
    assert!(ui.sidebar_button("Close Rotate settings").is_some());
    assert_eq!(ui.application.viewport_tool, ViewportTool::Move);
    ui.click_sidebar("Move")?;
    assert_eq!(ui.tool_window_rect("Move")?, moved);

    ui.click_sidebar("Pin Move settings")?;
    let docked_viewport = ui.application.viewport_rect.ok_or("docked viewport")?;
    assert!(docked_viewport.width() < viewport.width() - 240.0);
    assert!(ui.sidebar_button("Close Rotate settings").is_some());
    ui.click_sidebar("Pin Rotate settings")?;
    assert!(ui.sidebar_button("Unpin Rotate settings").is_some());
    assert!(ui.sidebar_button("Pin Move settings").is_some());
    assert_eq!(ui.application.viewport_rect, Some(docked_viewport));
    assert_eq!(ui.tool_window_rect("Move")?, moved);
    ui.click_sidebar("Unpin Rotate settings")?;
    assert_eq!(ui.application.viewport_rect, Some(viewport));
    // Focusing the background window changes Escape's target, not the tool.
    ui.click_at(moved.left_top() + egui::vec2(20.0, 16.0));
    ui.frame(vec![
        key_event(egui::Key::Escape, true),
        key_event(egui::Key::Escape, false),
    ]);
    ui.settle_layout();
    assert!(ui.sidebar_button("Close Move settings").is_none());
    assert!(ui.sidebar_button("Close Rotate settings").is_some());
    assert_eq!(ui.application.viewport_tool, ViewportTool::Move);
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        baseline
    );
    assert_eq!(
        ui.application.mesh.as_ref().ok_or("mesh")?.selection,
        selection
    );
    assert_eq!(ui.application.history.undo_len(), history);
    assert_eq!(ui.application.camera.revision(), camera);
    assert_eq!(ui.application.cdmw_transaction_attempts, 0);
    Ok(())
}

#[test]
fn integrated_sidebar_floating_move_survives_viewport_edits_and_gesture_cancellation() -> TestResult
{
    let root = tempdir()?;
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 900.0));
    ui.application
        .handle_actions(vec![UiAction::SelectAllVertices]);
    ui.application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "floating-move",
        1,
        0,
    ));
    ui.click_sidebar("Collapse Tools")?;
    ui.click_sidebar("Move")?;
    ui.click_sidebar("Cloth")?;
    ui.click_sidebar("Move")?;
    let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    let baseline = mesh.structural_fingerprint();
    let pivot = OrbitCamera::selected_center(mesh).ok_or("pivot")?;
    let center = ui
        .application
        .camera
        .project(pivot, rectangle)
        .ok_or("center")?
        .screen;
    let start = egui::pos2(center.x, center.y);
    let end = start + egui::vec2(20.0, -8.0);
    for label in ["Move", "Cloth"] {
        assert!(
            !ui.tool_window_rect(label)?.contains(start),
            "gizmo must be exposed"
        );
    }
    ui.frame(vec![
        Event::PointerMoved(start),
        pointer_button(start, PointerButton::Primary, true),
    ]);
    ui.frame(vec![Event::PointerMoved(end)]);
    assert!(ui.application.edit_gesture.is_some());
    assert_ne!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        baseline
    );
    ui.frame(vec![
        key_event(egui::Key::Escape, true),
        key_event(egui::Key::Escape, false),
    ]);
    ui.frame(vec![pointer_button(end, PointerButton::Primary, false)]);
    ui.settle_layout();
    assert!(ui.application.edit_gesture.is_none());
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        baseline
    );
    assert!(ui.sidebar_button("Close Move settings").is_some());
    assert!(ui.sidebar_button("Close Cloth settings").is_some());
    assert_eq!(ui.application.cdmw_transaction_attempts, 0);

    ui.drag(
        &[center, center + Vec2::new(20.0, -8.0)],
        PointerButton::Primary,
    );
    ui.settle_layout();
    assert_ne!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        baseline
    );
    assert_eq!(ui.application.history.undo_len(), 2);
    assert_eq!(ui.application.cdmw_transaction_attempts, 1);
    assert!(ui.application.cdmw_pending_request.is_some());
    assert!(
        ui.sidebar_button("Close Move settings")
            .ok_or("Move panel")?
            .enabled()
    );
    assert!(ui.sidebar_button("Close Cloth settings").is_some());
    assert!(!ui.sidebar_button("Move").ok_or("Move tool")?.enabled());
    ui.click_sidebar("Close Move settings")?;
    assert!(ui.sidebar_button("Close Move settings").is_none());
    assert!(ui.sidebar_button("Close Cloth settings").is_some());
    assert_eq!(ui.application.viewport_tool, ViewportTool::Move);
    assert_eq!(ui.application.cdmw_transaction_attempts, 1);
    Ok(())
}

#[test]
fn integrated_sidebar_inactive_brush_panels_do_not_clamp_the_active_tool() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 980.0));
    ui.click_sidebar("Collapse Tools")?;
    ui.click_sidebar("Smooth")?;
    ui.click_sidebar("Pinch")?;
    ui.click_sidebar("Inflate")?;
    ui.application.brush_strength = -0.6;
    ui.settle_layout();
    assert_eq!(ui.application.brush_strength, -0.6);
    for label in ["Smooth", "Pinch", "Inflate"] {
        assert!(
            ui.sidebar_button(&format!("Close {label} settings"))
                .is_some()
        );
    }
    ui.click_sidebar("Smooth")?;
    assert_eq!(ui.application.viewport_tool, ViewportTool::Smooth);
    assert_eq!(ui.application.brush_strength, 0.01);
    assert!(ui.sidebar_button("Close Inflate settings").is_some());
    Ok(())
}

#[test]
fn integrated_sidebar_moved_panels_stay_reachable_after_resize_and_font_changes() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 980.0));
    ui.click_sidebar("Collapse Tools")?;
    ui.click_sidebar("Move")?;
    ui.drag_tool_window("Move", egui::vec2(620.0, 480.0))?;
    ui.size = egui::vec2(1000.0, 650.0);
    ui.application
        .apply_cdmw_theme_payload(&json!({"font_point_size":18.0,"density":"comfortable"}));
    ui.settle_layout();
    ui.click_sidebar("Cloth")?;
    for label in ["Move", "Cloth"] {
        let viewport = ui.application.viewport_rect.ok_or("viewport")?;
        let area = ui.tool_window_rect(label)?;
        assert!(
            viewport.expand(1.0).contains_rect(area),
            "{label}: {area:?} vs {viewport:?}"
        );
        let close = ui
            .sidebar_button(&format!("Close {label} settings"))
            .ok_or("close")?;
        assert!(close.interact_rect.contains(close.rect.center()));
    }
    ui.drag_tool_window("Cloth", egui::vec2(-800.0, -800.0))?;
    let viewport = ui.application.viewport_rect.ok_or("viewport")?;
    assert!(
        viewport
            .expand(1.0)
            .contains_rect(ui.tool_window_rect("Cloth")?)
    );
    // Pinning one page leaves the other floating within the reduced viewport.
    ui.click_sidebar("Pin Cloth settings")?;
    let viewport = ui.application.viewport_rect.ok_or("pinned viewport")?;
    assert!(
        viewport
            .expand(1.0)
            .contains_rect(ui.tool_window_rect("Move")?),
        "Move after pinning: {:?} vs {viewport:?}",
        ui.tool_window_rect("Move")?
    );
    ui.click_sidebar("Close Move settings")?;
    assert!(ui.sidebar_button("Close Cloth settings").is_some());
    Ok(())
}

#[test]
fn integrated_transform_fields_fit_the_viewport_beside_a_docked_panel() -> TestResult {
    for tool in ["Move", "Rotate", "Scale"] {
        let mut ui =
            HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1000.0, 650.0));
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size": 18.0, "density": "comfortable"}));
        ui.settle_layout();
        ui.click_sidebar("Collapse Tools")?;
        ui.click_sidebar(tool)?;
        ui.click_sidebar("Cloth")?;
        ui.click_sidebar("Pin Cloth settings")?;
        let viewport = ui.application.viewport_rect.ok_or("viewport")?;
        let area = ui.tool_window_rect(tool)?;
        assert!(
            viewport.expand(1.0).contains_rect(area),
            "{tool}: {area:?} vs {viewport:?}"
        );
        let close = ui
            .sidebar_button(&format!("Close {tool} settings"))
            .ok_or("close")?;
        assert!(close.interact_rect.contains(close.rect.center()));
    }
    Ok(())
}

#[test]
fn integrated_sidebar_flyout_owns_pointer_scroll_and_nested_popups() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 900.0));
    ui.click_sidebar("Collapse Tools")?;
    ui.click_sidebar("Select")?;
    let camera = ui.application.camera.revision();
    let geometry = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .geometry_revision;
    let flyout = egui::AreaState::load(
        &ui.application.egui_context,
        egui::Id::new(("cdmw-tool-window", "Select")),
    )
    .ok_or("flyout")?
    .rect();
    let point = flyout.left_top() + egui::vec2(10.0, 10.0);
    for button in [
        PointerButton::Primary,
        PointerButton::Secondary,
        PointerButton::Middle,
    ] {
        ui.frame(vec![
            Event::PointerMoved(point),
            pointer_button(point, button, true),
        ]);
        assert!(
            !ui.application.raw_primary_captured
                && !ui.application.raw_orbit_captured
                && !ui.application.raw_pan_captured
        );
        ui.frame(vec![
            Event::PointerMoved(point + egui::vec2(2.0, 2.0)),
            pointer_button(point, button, false),
        ]);
    }
    ui.frame(vec![
        Event::PointerMoved(flyout.center()),
        wheel_event(-120.0),
    ]);
    assert_eq!(ui.application.camera.revision(), camera);
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .geometry_revision,
        geometry
    );
    assert!(ui.sidebar_button("Close Select settings").is_some());
    ui.click("Click")?;
    assert!(egui::Popup::is_any_open(&ui.application.egui_context));
    ui.click("Rectangle")?;
    assert_eq!(ui.application.selection_tool, SelectionTool::Rectangle);
    assert!(ui.sidebar_button("Close Select settings").is_some());
    ui.choose("Shape", "Rectangle", "Click")?;
    ui.click_sidebar("Cloth")?;
    ui.click_sidebar("Select")?;
    let vertex = ui.projected_point(SelectionDomain::Vertex)?;
    assert!(
        !flyout.contains(egui::pos2(vertex.x, vertex.y)),
        "fixture must expose the picked vertex beside the flyout"
    );
    ui.click_at(egui::pos2(vertex.x, vertex.y));
    ui.settle_layout();
    assert!(ui.sidebar_button("Close Select settings").is_some());
    assert!(ui.sidebar_button("Close Cloth settings").is_some());
    assert!(
        !ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .vertices
            .is_empty()
    );
    assert_eq!(ui.application.viewport_tool, ViewportTool::Select);
    assert_eq!(ui.application.camera.revision(), camera);
    Ok(())
}

#[test]
fn integrated_sidebar_compact_controls_fit_small_windows_and_respect_availability() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1000.0, 650.0),
    );
    ui.application
        .apply_cdmw_theme_payload(&json!({"font_point_size": 18.0, "density": "comfortable"}));
    ui.settle_layout();
    ui.click_sidebar("Collapse Tools")?;
    ui.click_sidebar("Morph & Refit")?;
    let area = egui::AreaState::load(
        &ui.application.egui_context,
        egui::Id::new(("cdmw-tool-window", "Morph & Refit")),
    )
    .ok_or("flyout")?
    .rect();
    let viewport = ui.application.viewport_rect.ok_or("viewport")?;
    assert!(
        area.left() >= viewport.left() - 1.0 && area.right() <= viewport.right() + 1.0,
        "{area:?} outside {viewport:?}"
    );
    assert!(
        area.top() >= viewport.top() - 1.0 && area.bottom() <= viewport.bottom() + 1.0,
        "{area:?} outside {viewport:?}"
    );
    ui.application.cdmw_state["authoring_enabled"] = json!(false);
    ui.settle_layout();
    assert!(!ui.sidebar_button("Move").ok_or("Move")?.enabled());
    ui.click_sidebar("Close Morph & Refit settings")?;
    ui.click_sidebar("Expand Tools")?;
    ui.click_sidebar("Collapse Tools")?;
    assert!(ui.sidebar_button("Select").ok_or("Select")?.enabled());
    // The View menu stays there for a read-only mesh.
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
    ui.click_sidebar("Collapse Inspector")?;
    ui.click_sidebar("Expand Inspector")?;
    ui.click_sidebar("Expand Tools")?;
    assert!(ui.label_rect("Tools").is_some());
    Ok(())
}

#[test]
fn integrated_sidebar_preserves_settings_and_escape_respects_nested_settings() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 980.0));
    ui.click_tool_button("Selection")?;
    ui.choose("Shape", "Click", "Brush")?;
    ui.click_sidebar("Collapse Tools")?;
    ui.click_sidebar("Select")?;
    assert!(ui.label_rect("Brush").is_some());
    ui.click_sidebar("Pin Select settings")?;
    assert!(ui.label_rect("Brush").is_some());
    ui.click_sidebar("Unpin Select settings")?;
    ui.click("Brush")?;
    assert!(egui::Popup::is_any_open(&ui.application.egui_context));
    ui.press_escape();
    assert!(!egui::Popup::is_any_open(&ui.application.egui_context));
    assert!(ui.sidebar_button("Close Select settings").is_some());
    ui.press_escape();
    assert!(ui.sidebar_button("Close Select settings").is_none());
    ui.click_sidebar("Expand Tools")?;
    ui.reveal("Brush")?;
    assert_eq!(ui.application.selection_tool, SelectionTool::Brush);
    Ok(())
}

#[test]
fn integrated_sidebar_hair_inspector_reopens_and_restores_mesh_rail_preference() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1280.0, 900.0));
    ui.click_sidebar("Collapse Tools")?;
    ui.click_sidebar("Move")?;
    let (state, _) = cdmw_hair::tests::fixture();
    ui.application.hair.state = Some(state);
    ui.settle_layout();
    assert!(ui.sidebar_button("Expand Tools").is_none());
    assert!(ui.sidebar_button("Close Move settings").is_none());
    ui.click_sidebar("Collapse Inspector")?;
    assert!(ui.sidebar_button("Expand Inspector").is_some());
    ui.click_sidebar("Expand Inspector")?;
    assert!(ui.label_rect("Parts").is_some());
    ui.application.hair.state = None;
    ui.settle_layout();
    assert!(ui.sidebar_button("Expand Tools").is_some());
    assert!(ui.sidebar_button("Close Move settings").is_none());
    assert_eq!(ui.application.viewport_tool, ViewportTool::Move);
    Ok(())
}

#[test]
fn integrated_selection_display_camera_history_and_output_controls_change_real_state_or_route()
-> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 980.0),
    );
    ui.click_tool_button("Selection")?;

    for (label, expected) in [
        ("Edge", SelectionDomain::Edge),
        ("Face", SelectionDomain::Face),
        ("Vertex", SelectionDomain::Vertex),
    ] {
        ui.click_in_rail(label)?;
        assert_eq!(ui.application.selection_domain, expected);
    }
    for (current, next, expected) in [
        ("Click", "Brush", SelectionTool::Brush),
        ("Brush", "Rectangle", SelectionTool::Rectangle),
        ("Rectangle", "Lasso", SelectionTool::Lasso),
        ("Lasso", "Click", SelectionTool::Click),
    ] {
        ui.choose("Shape", current, next)?;
        assert_eq!(ui.application.selection_tool, expected);
    }
    for (current, next, expected) in [
        ("Replace", "Add", SelectionOperation::Add),
        ("Add", "Subtract", SelectionOperation::Subtract),
        ("Subtract", "Toggle", SelectionOperation::Toggle),
        ("Toggle", "Replace", SelectionOperation::Replace),
    ] {
        ui.choose("Operation", current, next)?;
        assert_eq!(ui.application.selection_operation, expected);
    }
    ui.click_in_rail("X-Ray")?;
    assert!(!ui.application.selection_visible_only);
    let viewport = ui.application.viewport_rect.ok_or("viewport")?;
    ui.click_where("Visible", |rectangle| {
        rectangle.center().x < viewport.left()
    })?;
    assert!(ui.application.selection_visible_only);

    // Without textures the session drew Faces in place of Solid (Textured); once
    // they are there it goes back to the mode that was asked for.
    ui.open_menu(CdmwTopMenu::View);
    assert_eq!(ui.application.view_mode, ViewMode::Solid);
    ui.application.cdmw_textured_mode_available = true;
    ui.application.cdmw_textured_mode_reason.clear();
    ui.frame(Vec::new());
    assert_eq!(ui.application.view_mode, ViewMode::TexturedSolid);
    ui.close_menu();
    for (next, expected) in [
        ("Faces (No Textures)", ViewMode::Solid),
        ("Faces + Wire", ViewMode::SolidWire),
        ("Wire", ViewMode::Wireframe),
        ("Vertices", ViewMode::Vertices),
        ("Wire + Vertices", ViewMode::WireVertices),
        ("X-Ray", ViewMode::XRay),
        ("Solid (Textured)", ViewMode::TexturedSolid),
        ("Base Color", ViewMode::BaseColor),
        ("Part colors", ViewMode::PartId),
        ("Solid (Textured)", ViewMode::TexturedSolid),
    ] {
        ui.choose_display(next)?;
        assert_eq!(ui.application.view_mode, expected);
    }
    ui.open_menu(CdmwTopMenu::View);
    ui.click_in_menu_column("Show", "Normals")?;
    ui.click("Bounds")?;
    ui.click("Screen grid (overlay)")?;
    assert!(ui.application.show_normals);
    assert!(ui.application.show_bounds);
    assert!(ui.application.egui_context.data_mut(|data| {
        data.get_temp::<bool>(egui::Id::new("cdmw_screen_grid_visible"))
            .unwrap_or(false)
    }));

    ui.application.overlay_wire_width = 5.0;
    ui.application.overlay_vertex_size = 8.0;
    ui.application.deformation_heatmap_enabled = false;
    ui.click("Reset appearance")?;
    assert_eq!(ui.application.overlay_wire_width, 1.2);
    assert_eq!(ui.application.overlay_vertex_size, 2.5);
    assert!(ui.application.deformation_heatmap_enabled);

    let mut camera_revision = ui.application.camera.revision();
    for label in ["Front", "Back", "Top", "Left", "Right", "Bottom"] {
        ui.open_menu(CdmwTopMenu::View);
        ui.click(label)?;
        assert!(
            ui.application.camera.revision() > camera_revision,
            "{label}"
        );
        camera_revision = ui.application.camera.revision();
    }
    for label in ["Yaw -15°", "Yaw +15°", "Fit"] {
        ui.open_menu(CdmwTopMenu::View);
        ui.click(label)?;
        assert!(
            ui.application.camera.revision() > camera_revision,
            "{label}"
        );
        camera_revision = ui.application.camera.revision();
    }
    ui.click("Orbit")?;
    assert!(ui.application.cdmw_orbit_mode);
    assert!(ui.application.cdmw_rail_page.is_none());

    ui.application.cdmw_state["undo_count"] = json!(1);
    ui.application.cdmw_state["redo_count"] = json!(1);
    ui.application.cdmw_state["history_cursor"] = json!(1);
    ui.application.cdmw_state["history_entries"] = json!(["Move", "Inflate"]);
    ui.frame(Vec::new());
    assert!(
        ui.actions_from_click("Undo")?
            .iter()
            .any(|action| matches!(action, UiAction::Undo))
    );
    assert!(
        ui.actions_from_click("Redo")?
            .iter()
            .any(|action| matches!(action, UiAction::Redo))
    );
    ui.open_tab(CdmwInspectorTab::History);
    assert!(ui.reveal("● 1. Move").is_ok());
    assert!(ui.reveal("○ 2. Inflate").is_ok());

    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.application.cdmw_state["output_destination_ready"] = json!(true);
    ui.frame(Vec::new());
    assert!(has_host_command(
        &ui.actions_from_click("Export Free Edit Package")?,
        "export_free_edit"
    ));
    assert!(has_host_command(
        &{
            ui.open_menu(CdmwTopMenu::Output);
            ui.actions_from_click("Exact")?
        },
        "configure_output_policy"
    ));

    ui.application.cdmw_host_connected = true;
    ui.frame(Vec::new());
    let finish = ui.actions_from_click("Finish Edit Mesh")?;
    assert!(
        finish
            .iter()
            .any(|action| matches!(action, UiAction::FinishCdmw))
    );
    Ok(())
}

#[test]
fn integrated_overlay_colours_normal_preview_and_uv_checker_have_perceptible_state() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_360.0, 940.0),
    );

    ui.application.overlay_wire_colour = Color32::from_rgb(255, 220, 0);
    ui.application.overlay_vertex_colour = Color32::from_rgb(12, 34, 56);
    assert_eq!(
        renderer_colour(ui.application.overlay_wire_colour),
        [1.0, 220.0 / 255.0, 0.0, 1.0]
    );
    assert_eq!(
        renderer_colour(ui.application.overlay_vertex_colour),
        [12.0 / 255.0, 34.0 / 255.0, 56.0 / 255.0, 1.0]
    );

    ui.click("Select All")?;
    ui.application.show_normals = false;
    ui.click("Recalculate Normals")?;
    assert!(ui.application.show_normals);
    ui.application.cdmw_normals_feedback =
        Some("Recalculate Normals made no change: normals already match".to_owned());
    ui.frame(Vec::new());
    ui.open_menu(CdmwTopMenu::Mesh);
    ui.reveal("Result: Recalculate Normals made no change: normals already match")?;

    ui.click("Show UV Checker")?;
    assert_eq!(ui.application.view_mode, ViewMode::UvChecker);
    ui.application.cdmw_uv_feedback = Some("Move UV completed · shadow revision 3".to_owned());
    ui.frame(Vec::new());
    ui.open_menu(CdmwTopMenu::Uv);
    ui.reveal("Result: Move UV completed · shadow revision 3")?;
    Ok(())
}

#[test]
fn integrated_rotate_scale_and_numeric_controls_are_real_undoable_edits() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_280.0, 900.0),
    );
    ui.click("Select All")?;
    let baseline = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();

    ui.click("Rotate")?;
    assert_eq!(ui.application.viewport_tool, ViewportTool::Rotate);
    ui.click("Rotate X")?;
    let rotated = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    assert_ne!(baseline, rotated);

    ui.click("Scale")?;
    assert_eq!(ui.application.viewport_tool, ViewportTool::Scale);
    ui.click("Scale Uniform")?;
    let scaled = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    assert_ne!(rotated, scaled);
    assert_eq!(ui.application.history.undo_len(), 3);
    ui.application.mesh.as_ref().ok_or("mesh")?.validate()?;
    Ok(())
}

#[test]
fn integrated_blender_lite_pages_dispatch_typed_mesh_and_weight_commands() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_360.0, 940.0),
    );
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.application.cdmw_state["skeleton"] = json!({
        "skinned": true,
        "source_weights_available": true,
        "weighted_vertex_count": 3,
        "unnormalized_vertex_count": 1,
        "selected_bone_index": 0,
        "weight_edit_capability": {"enabled": true, "reason": "", "exact_pac_only": true, "eligible_submesh_indices": [0], "palette_size": 1},
        "bones": [{"index": 0, "name": "Root", "parent_index": -1}]
    });
    ui.click("Select All")?;

    ui.click("Remove Doubles")?;
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwMeshAction {
            action: "remove_doubles",
            ..
        }
    )));

    ui.click("Recalculate Normals")?;
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwMeshAction {
            action: "recalculate_normals",
            ..
        }
    )));

    ui.click("Planar Project")?;
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwMeshAction {
            action: "uv_transform",
            params,
            ..
        } if params.get("projection").and_then(Value::as_str) == Some("planar")
    )));

    ui.open_rig_page();
    ui.click("Weight +")?;
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "rig_adjust_weight",
            arguments,
            ..
        } if arguments.get("delta").and_then(Value::as_f64).is_some_and(|value| value > 0.0)
    )));
    Ok(())
}

#[test]
fn integrated_cleanup_normals_and_uv_controls_all_dispatch_their_typed_actions() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 980.0),
    );
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.click("Select All")?;

    for (label, expected) in [
        ("Remove Doubles", "remove_doubles"),
        ("Delete Loose Vertices", "delete_loose_vertices"),
        ("Compact Orphans", "compact_orphans"),
        ("Repair Winding", "fix_winding"),
        ("Fill Holes", "fill_holes"),
        ("X", "mirror"),
        ("Y", "mirror"),
        ("Z", "mirror"),
    ] {
        if expected == "mirror" {
            ui.open_menu(CdmwTopMenu::Mesh);
        }
        let actions = ui.actions_from_click(label)?;
        assert!(
            has_mesh_action(&actions, expected),
            "{label} did not dispatch {expected}: {actions:?}"
        );
    }

    for (label, expected) in [
        ("Recalculate Normals", "recalculate_normals"),
        ("Generate Tangents", "generate_tangents"),
        ("Flip Normals", "flip_normals"),
        ("Sharpen Normals", "sharpen_normals"),
        ("Soften Normals", "soften_normals"),
        ("Weighted Normals", "weighted_normals"),
        ("Copy Source Normals", "copy_normals"),
    ] {
        let actions = ui.actions_from_click(label)?;
        assert!(
            has_mesh_action(&actions, expected),
            "{label} did not dispatch {expected}: {actions:?}"
        );
    }

    for label in [
        "U-",
        "U+",
        "V-",
        "V+",
        "Scale UV",
        "Flip U",
        "Flip V",
        "Rotate 90°",
        "Normalize Island",
        "Normalize to 0-1",
        "Align U",
        "Align V",
        "Planar Project",
        "Box Project",
        "Cylindrical Project",
        "Auto Unwrap",
        "Pack Islands",
        "Snap to Grid",
    ] {
        ui.open_menu(CdmwTopMenu::Uv);
        let actions = ui.actions_from_click(label)?;
        assert!(
            has_mesh_action(&actions, "uv_transform"),
            "{label} did not dispatch uv_transform: {actions:?}"
        );
    }
    ui.application.cdmw_uv_pixel_width = 2_048;
    ui.application.cdmw_uv_pixel_height = 1_024;
    let pixel_snap = ui.actions_from_click("Snap Pixels")?;
    assert!(pixel_snap.iter().any(|action| matches!(
        action,
        UiAction::CdmwMeshAction {
            action: "uv_transform",
            params,
            ..
        } if params.get("texture_size") == Some(&json!([2048, 1024]))
    )));
    Ok(())
}

#[test]
fn integrated_every_topology_button_dispatches_a_supported_typed_action() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 980.0),
    );
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");

    for (domain, controls) in [
        (
            SelectionDomain::Vertex,
            vec![
                ("Delete Selection", "delete"),
                ("Duplicate Selection", "duplicate"),
                ("Split", "split"),
                ("Dissolve", "dissolve"),
                ("Merge", "merge"),
                ("Weld", "weld"),
            ],
        ),
        (
            SelectionDomain::Edge,
            vec![
                ("Loop Cut", "loop_cut"),
                ("Edge Split", "edge_split"),
                ("Bridge", "bridge"),
                ("Fill", "fill"),
                ("Extrude Edges", "extrude"),
            ],
        ),
        (
            SelectionDomain::Face,
            vec![
                ("Subdivide", "subdivide"),
                ("Refine Smooth", "refine_smooth"),
                ("Separate", "separate"),
                ("Extrude Faces", "extrude"),
                ("Inset", "inset"),
            ],
        ),
    ] {
        ui.application.selection_domain = domain;
        ui.application.handle_actions(vec![match domain {
            SelectionDomain::Vertex => UiAction::SelectAllVertices,
            SelectionDomain::Edge => UiAction::SelectAllEdges,
            SelectionDomain::Face => UiAction::SelectAllFaces,
        }]);
        ui.frame(Vec::new());
        for (label, expected) in controls {
            let actions = ui.actions_from_click(label)?;
            assert!(
                has_topology_action(&actions, expected),
                "{label} did not dispatch {expected}: {actions:?}"
            );
        }
    }

    ui.application.selection_domain = SelectionDomain::Face;
    ui.application
        .handle_actions(vec![UiAction::SelectAllFaces]);
    let actions = ui.actions_from_click("Create Part")?;
    assert!(has_topology_action(&actions, "separate"));
    Ok(())
}

#[test]
fn integrated_rig_weight_commands_bind_the_live_vertex_selection() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_280.0, 900.0),
    );
    ui.click("Select All")?;
    let arguments = ui
        .application
        .cdmw_command_arguments("rig_adjust_weight", json!({"delta": 0.1}))
        .map_err(|_| "rig command arguments")?;
    let selected = arguments
        .get("selection")
        .and_then(|selection| selection.get("vertices_by_submesh"))
        .and_then(|vertices| vertices.get("0"))
        .and_then(Value::as_array)
        .ok_or("rig selection")?;
    assert_eq!(selected.len(), 3);
    assert_eq!(arguments["delta"], json!(0.1));
    Ok(())
}

#[test]
fn integrated_topology_controls_dispatch_the_painted_parameter_values() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_360.0, 940.0),
    );
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.application.selection_domain = SelectionDomain::Face;
    ui.application.extrude_distance = 0.375;
    ui.application.cdmw_extrude_axis = "x".to_owned();
    ui.click("Select All")?;
    ui.click("Extrude Faces")?;
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwTopology {
            action: "extrude",
            label: "Extrude faces",
            params,
        } if params.get("offset") == Some(&json!([0.375, 0.0, 0.0]))
    )));

    ui.application.selection_domain = SelectionDomain::Edge;
    ui.application.cdmw_loop_cut_count = 3;
    ui.application.cdmw_loop_cut_factor = 0.25;
    ui.click("Select All")?;
    ui.click("Extrude Edges")?;
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwTopology {
            action: "extrude",
            label: "Extrude edges",
            params,
        } if params.get("offset") == Some(&json!([0.375, 0.0, 0.0]))
    )));
    ui.click("Loop Cut")?;
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwTopology {
            action: "loop_cut",
            params,
            ..
        } if params.get("cuts") == Some(&json!(3))
            && params.get("factor") == Some(&json!(0.25))
    )));
    Ok(())
}

#[test]
fn integrated_rig_controls_require_explicit_vertices_and_can_restore_source_weights() -> TestResult
{
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_360.0, 940.0),
    );
    ui.application.cdmw_state["skeleton"] = json!({
        "skinned": true,
        "source_weights_available": true,
        "weighted_vertex_count": 3,
        "selected_bone_index": 0,
        "weight_edit_capability": {"enabled": true, "reason": "", "exact_pac_only": true, "eligible_submesh_indices": [0], "palette_size": 1},
        "bones": [{"index": 0, "name": "Root", "parent_index": -1}]
    });
    ui.application.selection_domain = SelectionDomain::Edge;
    ui.click("Select All")?;
    assert!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .vertices
            .is_empty()
    );
    ui.open_rig_page();
    ui.last_actions.clear();
    ui.click("Weight +")?;
    assert!(!ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "rig_adjust_weight",
            ..
        }
    )));

    ui.application.cdmw_state["skeleton"]["skinned"] = json!(false);
    ui.application.selection_domain = SelectionDomain::Vertex;
    ui.click("Select All")?;
    ui.last_actions.clear();
    ui.click("Transfer from Original")?;
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "rig_transfer_weights",
            ..
        }
    )));
    Ok(())
}

#[test]
fn integrated_weight_controls_follow_the_host_output_capability() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_360.0, 940.0),
    );
    ui.application.cdmw_state["skeleton"] = json!({
        "skinned": true,
        "source_weights_available": true,
        "weighted_vertex_count": 3,
        "selected_bone_index": 0,
        "weight_edit_capability": {
            "enabled": false,
            "reason": "Skin weights require an exact PAC LOD0 output route.",
            "exact_pac_only": true,
            "eligible_submesh_indices": [],
            "palette_size": 0
        },
        "bones": [{"index": 0, "name": "Root", "parent_index": -1}]
    });
    ui.click("Select All")?;
    ui.open_rig_page();
    ui.reveal("No named rig attached")?;
    ui.reveal("Skin weights require an exact PAC LOD0 output route.")?;
    ui.last_actions.clear();
    ui.click("Weight +")?;
    assert!(ui.last_actions.is_empty());

    ui.application.cdmw_state["skeleton"]["weight_edit_capability"] = json!({
        "enabled": true,
        "reason": "",
        "exact_pac_only": true,
        "eligible_submesh_indices": [1],
        "palette_size": 2
    });
    ui.frame(Vec::new());
    ui.reveal(
        "The explicit selection includes vertices or Parts outside the exact-safe skin-weight subset",
    )?;
    ui.last_actions.clear();
    ui.click("Weight +")?;
    assert!(ui.last_actions.is_empty());

    ui.application.cdmw_state["skeleton"]["weight_edit_capability"] = json!({
        "enabled": true,
        "reason": "",
        "exact_pac_only": true,
        "eligible_submesh_indices": [0],
        "palette_size": 2
    });
    ui.frame(Vec::new());
    ui.reveal("Weight editing ready")?;
    ui.last_actions.clear();
    ui.click("Weight +")?;
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "rig_adjust_weight",
            ..
        }
    )));
    Ok(())
}

#[test]
fn integrated_bone_overlay_requires_complete_hierarchy_and_paints_selected_weights() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_360.0, 940.0),
    );
    ui.application.cdmw_state["skeleton"] = json!({
        "available": true,
        "skinned": true,
        "source_weights_available": true,
        "weighted_vertex_count": 3,
        "unnormalized_vertex_count": 0,
        "selected_bone_index": 0,
        "bone_count": 2,
        "skeleton_bone_count": 2,
        "bones_truncated": false,
        "skeleton_parse_warning": "",
        "bones": [
            {"index": 0, "name": "Root", "parent_index": -1, "position": [0.0, 0.0, 0.0]},
            {"index": 1, "name": "Spine", "parent_index": 0, "position": [0.0, 1.0, 0.0]}
        ],
        "selected_weights_truncated": false,
        "selected_vertex_weights": [{
            "submesh_index": 0,
            "vertex_index": 2,
            "influences": [[0, 0.75], [1, 0.25]],
            "selected_bone_weight": 0.75,
            "total_weight": 1.0,
            "invalid": false
        }]
    });
    ui.application.refresh_cdmw_skeleton_overlay();
    assert_eq!(ui.application.skeleton_overlay_lines.len(), 2);
    ui.click("Bones")?;
    assert!(ui.application.show_bones);
    let state = ui.application.cdmw_state.clone();
    let mut document = ui
        .application
        .document
        .as_deref()
        .cloned()
        .ok_or("document")?;
    document.lods[0].submeshes[0].positions[0][0] += 0.2;
    ui.application
        .install_validated_cdmw_state(state, Some(document))?;
    assert!(
        ui.application.show_bones,
        "a geometry result must preserve the Bones toggle"
    );
    assert_eq!(ui.application.skeleton_overlay_lines.len(), 2);
    let selection_revision = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .selection_revision;
    let mut state = ui.application.cdmw_state.clone();
    state["skeleton"]["selected_bone_index"] = json!(1);
    ui.application.install_validated_cdmw_state(state, None)?;
    assert!(ui.application.show_bones);
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection_revision,
        selection_revision
    );
    ui.open_rig_page();
    ui.click("Selected vertex weights")?;
    ui.reveal("SM 0 · V 2 · Root 0.750, Spine 0.250 · Σ 1.000")?;

    ui.application.cdmw_state["skeleton"]["selected_vertex_weights"] = json!([{
        "submesh_index": 0,
        "vertex_index": 2,
        "influences": [],
        "influences_resolved": false,
        "influence_slots": [[3, 0.75], [7, 0.25]],
        "influence_labels": [["Slot 3", 0.75], ["Slot 7", 0.25]],
        "selected_bone_weight": 0.0,
        "total_weight": 1.0,
        "invalid": false
    }]);
    ui.frame(Vec::new());
    ui.reveal("SM 0 · V 2 · Slot 3 0.750, Slot 7 0.250 · Σ 1.000")?;
    assert!(
        ui.label_rect("SM 0 · V 2 · Bone 3 0.750, Bone 7 0.250 · Σ 1.000")
            .is_none()
    );

    ui.application.cdmw_state["skeleton"]["bones_truncated"] = json!(true);
    ui.application.refresh_cdmw_skeleton_overlay();
    ui.frame(Vec::new());
    assert!(ui.application.skeleton_overlay_lines.is_empty());
    assert!(!ui.application.show_bones);
    assert!(
        ui.application
            .cdmw_skeleton_overlay_reason
            .contains("truncated")
    );
    Ok(())
}

#[test]
fn integrated_geometry_layer_visibility_dispatches_the_typed_host_command() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_360.0, 940.0),
    );
    ui.open_tab(CdmwInspectorTab::Layers);
    ui.application.cdmw_state["geometry_layers"] = json!({
        "revision": 4,
        "active_layer_id": "detail",
        "clipboard_ready": false,
        "layers": [
            {"layer_id": "base", "name": "Base", "submesh_indices": [0], "visible": true, "base": true},
            {"layer_id": "detail", "name": "Detail", "submesh_indices": [], "visible": true, "base": false}
        ]
    });
    ui.frame(Vec::new());
    let viewport = ui.application.viewport_rect.ok_or("viewport")?;
    let visibility = ui
        .label_rect_where("Visible", |rectangle| {
            rectangle.center().x > viewport.right()
        })
        .ok_or("geometry layer visibility control")?;
    ui.click_at(visibility.center());
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "layer_visibility",
            arguments,
            label: "Hide geometry layer",
        } if arguments == &json!({"layer_id": "detail", "visible": false})
    )));
    Ok(())
}

#[test]
fn integrated_inspector_long_layer_names_keep_button_edges_clickable() -> TestResult {
    let name = "CD_PHW_00_Head_Base_Youth_0010_Eyecover_Replacement_Layer";
    for (size, font, density) in [
        (egui::vec2(1440.0, 980.0), 11.0, "normal"),
        (egui::vec2(1000.0, 720.0), 18.0, "comfortable"),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(two_part_application()?, size);
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size":font,"density":density}));
        ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
        ui.application.cdmw_layer_name = "Renamed layer".into();
        ui.application.cdmw_state["geometry_layers"] = json!({
            "active_layer_id":"copy", "clipboard_ready":true, "paste_available":true,
            "layers":[
                {"layer_id":"base","name":"Base","submesh_indices":[0],"visible":true,"base":true},
                {"layer_id":"copy","name":name,"submesh_indices":[1],"visible":true,"base":false}
            ]
        });
        ui.settle_layout();
        for right_edge in [false, true] {
            for (label, expected) in [
                ("All", vec![0, 1]),
                ("None", vec![]),
                ("Invert", vec![0, 1]),
            ] {
                ui.open_parts_menu()?;
                let actions = ui.actions_from_click(label)?;
                assert!(
                    actions.iter().any(|action| matches!(action,
                        UiAction::SetPartSelection(indices) if indices == &expected
                    )),
                    "{label} ignored at {size:?}, {font}: {actions:?}"
                );
            }
            ui.open_tab(CdmwInspectorTab::Layers);
            for (label, command) in [
                (name, "layer_activate"),
                ("Visible", "layer_visibility"),
                ("Paste New Layer", "layer_paste"),
                ("Rename", "layer_rename"),
            ] {
                let actions = ui.actions_from_button_edge(label, right_edge)?;
                assert!(
                    has_host_command(&actions, command),
                    "{label} edge ignored at {size:?}, {font}: {actions:?}"
                );
            }
        }
    }
    Ok(())
}

fn integrated_hair_inspector(size: egui::Vec2, font: f64, density: &str) -> HeadlessUi {
    let (application, _) = crate::cdmw_hair::tests::ready_hair_app();
    let mut ui = HeadlessUi::new_integrated_cdmw(application, size);
    ui.application.cdmw_state["hair"] =
        json!({"available":true,"materials_ready":true,"textures":["hair.dds"]});
    ui.application
        .apply_cdmw_theme_payload(&json!({"font_point_size":font,"density":density}));
    ui.settle_layout();
    ui
}

#[test]
fn integrated_inspector_long_hair_part_names_keep_button_edges_clickable() -> TestResult {
    use crate::cdmw_hair::HairTool;
    for (size, font, density) in [
        (egui::vec2(1440.0, 980.0), 11.0, "normal"),
        (egui::vec2(1000.0, 720.0), 18.0, "comfortable"),
    ] {
        let mut ui = integrated_hair_inspector(size, font, density);
        ui.application.hair.head_test = 0;
        ui.click("Parts")?;
        let state = ui.application.hair.state.as_mut().ok_or("hair state")?;
        state.groups[0].name =
            "CD_PHW_00_Hair_Base_Youth_0010_Long_Imported_Replacement_Section".into();
        let ids: std::collections::HashSet<_> = state
            .locks
            .iter()
            .filter(|lock| lock.part == state.groups[0].part)
            .map(|lock| lock.id as usize)
            .collect();
        assert!(!ids.is_empty());
        let label = format!("{} · {} locks", state.groups[0].name, ids.len());
        ui.settle_layout();
        for right_edge in [false, true] {
            ui.application.hair.selected.clear();
            ui.application.hair.tool = Some(HairTool::Move);
            ui.actions_from_button_edge(&label, right_edge)?;
            assert_eq!(
                ui.application.hair.selected, ids,
                "section edge ignored at {size:?}, {font}"
            );
            assert_eq!(ui.application.hair.tool, Some(HairTool::Select));
            ui.actions_from_button_edge("Move", right_edge)?;
            assert_eq!(ui.application.hair.tool, Some(HairTool::Move));
        }
    }
    Ok(())
}

#[test]
fn integrated_inspector_hair_physics_brush_exposes_static_and_physical_modes() -> TestResult {
    use crate::cdmw_hair::HairTool;
    let mut ui = integrated_hair_inspector(egui::vec2(1440.0, 980.0), 11.0, "normal");
    ui.click("Physics")?;
    assert_eq!(ui.application.hair.tool, Some(HairTool::Physics));
    assert!(!ui.application.hair.physics_selected_only);
    ui.click("Physical")?;
    assert!(!ui.application.hair.paint_static);
    ui.click("Static")?;
    assert!(ui.application.hair.paint_static);
    ui.click("Selected locks only")?;
    assert!(ui.application.hair.physics_selected_only);
    ui.click("Selected locks only")?;
    assert!(!ui.application.hair.physics_selected_only);
    Ok(())
}

#[test]
fn integrated_inspector_hair_color_background_draw_and_erase_controls_are_wired() -> TestResult {
    let mut ui = integrated_hair_inspector(egui::vec2(1440.0, 980.0), 11.0, "normal");
    ui.click("Erase")?;
    ui.click("Whole locks")?;
    ui.click("Whole locks")?;
    ui.click("Draw hair")?;
    assert!(ui.label_rect("Draw width").is_some());
    assert!(ui.label_rect("Draw cards").is_some());
    ui.application.cdmw_state["hair"]["materials_ready"] = json!(true);
    ui.application.cdmw_state["hair"]["texture_slots"] = json!([
        {"path":"hair.dds","role":"base_color","parameter":"_baseColorTexture","available":true},
        {"path":"hair_f.dds","role":"flow","parameter":"_flowTexture","available":true}]);
    ui.application.cdmw_state["hair"]["textures"] = json!(["hair.dds", "hair_f.dds"]);
    ui.click("Appearance")?;
    ui.reveal("Background color")?;
    ui.reveal("Hair color")?;
    let actions = ui.actions_from_button_edge("Apply hair color", false)?;
    assert!(actions.iter().any(|action| matches!(action, UiAction::CdmwCommand { command: "hair_color", arguments, .. }
        if arguments["color"].as_array().is_some_and(|v| v.len() == 3 && v.iter().all(|c| c.as_f64().is_some_and(|c| (0.0..=1.0).contains(&c)))))));
    ui.reveal("Texture to edit")?;
    ui.reveal("All material DDS files are used together.")?;
    Ok(())
}

#[test]
fn persistent_editor_panels_restore_in_the_real_ui_across_display_sizes() -> TestResult {
    use egui::containers::panel::PanelState;
    for (width, height, font) in [
        (1920.0, 1080.0, 10.0),
        (2560.0, 1440.0, 12.0),
        (3440.0, 1440.0, 14.0),
        (3840.0, 2160.0, 18.0),
    ] {
        let mut ui =
            HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(width, height));
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size": font}));
        crate::cdmw_layout::restore(
            &ui.application.egui_context,
            &json!({"cdmw_tool_rail": 319.0, "cdmw_right_panels": 507.0}),
        );
        ui.settle_layout();
        for (key, expected) in [("cdmw_tool_rail", 319.0), ("cdmw_right_panels", 507.0)] {
            let panel =
                PanelState::load(&ui.application.egui_context, egui::Id::new(key)).ok_or(key)?;
            assert!(
                (panel.size().x - expected).abs() <= 1.0,
                "{width}x{height} {key}: {panel:?}"
            );
        }
        assert!(ui.application.viewport_rect.ok_or("viewport")?.width() > 500.0);
    }
    Ok(())
}

#[test]
fn integrated_inspector_long_hair_textures_keep_button_edges_clickable() -> TestResult {
    use crate::cdmw_hair::HairTool;
    let texture = "cd_phw_00_hair_base_youth_0010_haircard_alpha_diffuse_original_texture.dds";
    let path = format!("textures/{texture}");
    for (size, font, density) in [
        (egui::vec2(1440.0, 980.0), 11.0, "normal"),
        (egui::vec2(1000.0, 720.0), 18.0, "comfortable"),
    ] {
        let mut ui = integrated_hair_inspector(size, font, density);
        ui.application.hair.head_test = 0;
        ui.click("Appearance")?;
        ui.application.cdmw_state["hair"]["textures"] = json!([path, "hair.dds"]);
        ui.settle_layout();
        for right_edge in [false, true] {
            ui.application.hair.tool = Some(HairTool::Move);
            // Not the top bar's Select menu.
            ui.scroll_inspector(2_000.0);
            let inspector = ui.application.viewport_rect.ok_or("viewport")?.right();
            let select = ui
                .label_rect_where("Select", |rect| rect.left() > inspector)
                .ok_or("the Select hair tool")?;
            ui.actions_from_edge_around(select, right_edge)?;
            assert_eq!(
                ui.application.hair.tool,
                Some(HairTool::Select),
                "Select edge ignored at {size:?}, {font}"
            );
            for (label, command) in [
                ("Open in Texture Editor", "hair_texture_export"),
                ("Apply edited DDS…", "hair_texture"),
            ] {
                let actions = ui.actions_from_button_edge(label, right_edge)?;
                assert!(
                    actions.iter().any(|action| matches!(action,
                        UiAction::CdmwCommand { command: actual, arguments, .. }
                            if *actual == command && arguments["texture_path"] == path
                    )),
                    "{label} edge ignored at {size:?}, {font}: {actions:?}"
                );
            }
        }
        ui.click(texture)?;
        ui.click("hair.dds")?;
        assert_eq!(ui.application.hair.texture_index, 1);
    }
    Ok(())
}

#[test]
fn integrated_inspector_hair_movement_keeps_button_edges_clickable() -> TestResult {
    use crate::cdmw_hair::{HairAction, HairTool};
    let mut ui = integrated_hair_inspector(egui::vec2(1000.0, 720.0), 18.0, "comfortable");
    assert_eq!(ui.application.hair.head_test, 3);
    for right_edge in [false, true] {
        ui.application.hair.tool = Some(HairTool::Move);
        ui.actions_from_button_edge("Select", right_edge)?;
        assert_eq!(
            ui.application.hair.tool,
            Some(HairTool::Select),
            "Select edge ignored"
        );
        ui.actions_from_button_edge("Play", right_edge)?;
        assert!(ui.application.hair.playing);
        ui.actions_from_button_edge("Pause", right_edge)?;
        assert!(!ui.application.hair.playing);
        assert!(
            ui.actions_from_button_edge("Reset", right_edge)?
                .iter()
                .any(|action| matches!(action, UiAction::Hair(HairAction::Reset)))
        );
    }
    ui.click("Head and shoulders")?;
    ui.click("Wind")?;
    assert_eq!(ui.application.hair.head_test, 5);
    Ok(())
}

#[test]
fn integrated_exact_pac_cleanup_enables_remove_doubles_and_keeps_other_repairs_locked() -> TestResult
{
    for (format, lod, enabled) in [
        ("pac", 0, true),
        ("pam", 0, false),
        ("pamlod", 0, false),
        ("pac", 1, false),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
            triangle_application()?,
            egui::vec2(1_440.0, 980.0),
        );
        ui.application.cdmw_state["mesh_format"] = json!(format);
        ui.application.cdmw_state["lod_index"] = json!(lod);
        assert_eq!(
            has_mesh_action(&ui.actions_from_click("Remove Doubles")?, "remove_doubles"),
            enabled
        );
        for label in [
            "Delete Loose Vertices",
            "Compact Orphans",
            "Repair Winding",
            "Fill Holes",
        ] {
            assert!(
                !ui.actions_from_click(label)?
                    .iter()
                    .any(|action| matches!(action, UiAction::CdmwMeshAction { .. }))
            );
        }
        if enabled {
            ui.application.cdmw_state["authoring_enabled"] = json!(false);
            assert!(!has_mesh_action(
                &ui.actions_from_click("Remove Doubles")?,
                "remove_doubles"
            ));
        }
    }
    Ok(())
}

#[test]
fn integrated_exact_cleanup_and_layer_locks_show_actionable_reasons_then_enable_in_free_edit()
-> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 980.0),
    );

    ui.open_menu(CdmwTopMenu::Mesh);
    ui.reveal("Greyed commands change the vertex count, so they need Free Edit output.")?;
    ui.reveal("Switch to Free Edit")?;
    assert!(!has_mesh_action(
        &ui.actions_from_click("Remove Doubles")?,
        "remove_doubles"
    ));

    ui.application
        .handle_actions(vec![UiAction::SetPartSelection(vec![0])]);
    ui.open_tab(CdmwInspectorTab::Layers);
    ui.reveal("Adding geometry needs Free Edit: export a new OBJ package to a folder.")?;
    assert!(!has_host_command(
        &ui.actions_from_click("Copy Selection")?,
        "layer_copy"
    ));

    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.frame(Vec::new());
    // A Free Edit session without its folder still has no writer.
    ui.reveal("Choose an output folder under Output before adding or removing geometry.")?;
    ui.application.cdmw_state["geometry_layers"]["paste_available"] = json!(true);
    ui.frame(Vec::new());
    ui.reveal("Ready to copy · 0 selected element(s) · 1 selected Part(s)")?;
    assert!(has_host_command(
        &ui.actions_from_click("Copy Selection")?,
        "layer_copy"
    ));

    ui.application.cdmw_state["geometry_layers"]["clipboard_ready"] = json!(true);
    ui.frame(Vec::new());
    assert!(has_host_command(
        &ui.actions_from_click("Paste New Layer")?,
        "layer_paste"
    ));
    Ok(())
}

#[test]
fn integrated_exact_layers_paste_into_game_parts_when_the_host_has_a_writer() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 980.0),
    );
    ui.open_tab(CdmwInspectorTab::Layers);
    ui.application.cdmw_state["output_policy"] = json!("exact_game_asset");
    ui.application.cdmw_state["geometry_layers"] = json!({
        "active_layer_id": "copy",
        "clipboard_ready": true,
        "paste_available": true,
        "layers": [
            {"layer_id": "base", "name": "Base", "submesh_indices": [0], "visible": true, "base": true},
            {"layer_id": "copy", "name": "Copy", "submesh_indices": [], "visible": true, "base": false}
        ]
    });
    ui.frame(Vec::new());
    ui.reveal("Pasted copies are written into the game Part they came from, at full detail only.")?;
    let viewport = ui.application.viewport_rect.ok_or("viewport")?;
    for (label, command) in [
        ("Paste New Layer", "layer_paste"),
        ("Delete", "layer_delete"),
    ] {
        ui.last_actions.clear();
        let split = ui.parts_bottom();
        ui.click_where(label, |rectangle| {
            rectangle.center().x > viewport.right() && rectangle.top() > split
        })?;
        assert!(
            has_host_command(&ui.last_actions, command),
            "{label}: {:?}",
            ui.last_actions
        );
    }

    // PAM, higher LODs and Archive Refit have no exact route for new geometry.
    ui.application.cdmw_state["geometry_layers"]["paste_available"] = json!(false);
    ui.frame(Vec::new());
    ui.reveal("Adding geometry needs Free Edit: export a new OBJ package to a folder.")?;
    ui.last_actions.clear();
    ui.click_where("Paste New Layer", |rectangle| {
        rectangle.center().x > viewport.right()
    })?;
    assert!(ui.last_actions.is_empty(), "{:?}", ui.last_actions);
    Ok(())
}

#[test]
fn integrated_geometry_layer_name_follows_the_active_layer() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 980.0),
    );
    ui.open_tab(CdmwInspectorTab::Layers);
    ui.application.cdmw_state["geometry_layers"] = json!({
        "active_layer_id": "detail",
        "layers": [
            {"layer_id": "base", "name": "Base", "submesh_indices": [0], "visible": true, "base": true},
            {"layer_id": "detail", "name": "Detail", "submesh_indices": [], "visible": true, "base": false},
            {"layer_id": "detail-2", "name": "Detail Two", "submesh_indices": [], "visible": true, "base": false}
        ]
    });
    ui.frame(Vec::new());
    assert_eq!("Detail", ui.application.cdmw_layer_name);

    // Typing a new name survives redraws of the same active layer.
    ui.application.cdmw_layer_name = "Draft name".into();
    ui.frame(Vec::new());
    assert_eq!("Draft name", ui.application.cdmw_layer_name);

    ui.application.cdmw_state["geometry_layers"]["active_layer_id"] = json!("detail-2");
    ui.frame(Vec::new());
    assert_eq!("Detail Two", ui.application.cdmw_layer_name);
    Ok(())
}

#[test]
fn integrated_geometry_layer_controls_dispatch_and_invalid_empty_copy_or_rename_stay_disabled()
-> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 980.0),
    );
    ui.open_tab(CdmwInspectorTab::Layers);
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.application.cdmw_state["geometry_layers"] = json!({
        "revision": 4,
        "active_layer_id": "detail",
        "clipboard_ready": true,
        "paste_available": true,
        "layers": [
            {"layer_id": "base", "name": "Base", "submesh_indices": [0], "visible": true, "base": true},
            {"layer_id": "detail", "name": "Detail", "submesh_indices": [0], "visible": true, "base": false},
            {"layer_id": "detail-2", "name": "Detail Two", "submesh_indices": [], "visible": true, "base": false}
        ]
    });
    ui.frame(Vec::new());
    // The name field starts as "Detail"; keep the row label the only match.
    ui.application.cdmw_layer_name = "Renamed detail".into();
    ui.frame(Vec::new());
    let viewport = ui.application.viewport_rect.ok_or("viewport")?;

    ui.last_actions.clear();
    ui.click_where("Detail Two", |rectangle| {
        rectangle.center().x > viewport.right()
    })?;
    assert!(has_host_command(&ui.last_actions, "layer_activate"));

    ui.last_actions.clear();
    let detail = ui
        .label_rect_where("Detail", |rectangle| {
            rectangle.center().x > viewport.right()
        })
        .ok_or("detail layer row")?;
    ui.click_where("Visible", |rectangle| {
        rectangle.center().x > viewport.right()
            && (rectangle.center().y - detail.center().y).abs() < detail.height()
    })?;
    assert!(has_host_command(&ui.last_actions, "layer_visibility"));

    ui.last_actions.clear();
    ui.click_where("Paste New Layer", |rectangle| {
        rectangle.center().x > viewport.right()
    })?;
    assert!(has_host_command(&ui.last_actions, "layer_paste"));

    for (label, command) in [
        ("Rename", "layer_rename"),
        ("Up", "layer_move"),
        ("Down", "layer_move"),
        ("Delete", "layer_delete"),
    ] {
        ui.last_actions.clear();
        let split = ui.parts_bottom();
        ui.click_where(label, |rectangle| {
            rectangle.center().x > viewport.right() && rectangle.top() > split
        })?;
        assert!(
            has_host_command(&ui.last_actions, command),
            "{label} did not dispatch {command}: {:?}",
            ui.last_actions
        );
    }

    ui.last_actions.clear();
    ui.click_where("Copy Selection", |rectangle| {
        rectangle.center().x > viewport.right()
    })?;
    assert!(
        ui.last_actions.is_empty(),
        "Copy must stay disabled until an explicit mesh or Part selection exists"
    );

    ui.application.selection_domain = SelectionDomain::Face;
    ui.application
        .handle_actions(vec![UiAction::SelectAllFaces]);
    ui.frame(Vec::new());
    ui.last_actions.clear();
    ui.click_where("Copy Selection", |rectangle| {
        rectangle.center().x > viewport.right()
    })?;
    assert!(has_host_command(&ui.last_actions, "layer_copy"));

    ui.application.cdmw_layer_name.clear();
    ui.frame(Vec::new());
    ui.last_actions.clear();
    ui.click_where("Rename", |rectangle| {
        rectangle.center().x > viewport.right()
    })?;
    assert!(
        ui.last_actions.is_empty(),
        "Rename must stay disabled until the new name is non-empty"
    );
    Ok(())
}

#[test]
fn integrated_morph_part_picker_shows_all_rows_without_nested_scrolling() -> TestResult {
    let mut app = triangle_application()?;
    let document = Arc::make_mut(app.document.as_mut().ok_or("document")?);
    let part = document.lods[0].submeshes[0].clone();
    document.lods[0].submeshes = (0..6)
        .map(|index| {
            let mut part = part.clone();
            part.name =
                format!("cd_phm_00_body_part_{index:02}_a_very_long_mesh_and_material_identifier");
            part
        })
        .collect();
    let names = document.lods[0]
        .submeshes
        .iter()
        .enumerate()
        .map(|(index, part)| format!("{} · {}", index + 1, part.name))
        .collect::<Vec<_>>();
    app.mesh = Some(WorkingMesh::from_document(document)?);
    let mut ui = HeadlessUi::new_integrated_cdmw(app, egui::vec2(1440.0, 980.0));
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.application.cdmw_state["geometry_layers"]["layers"][0]["submesh_indices"] =
        json!([0, 1, 2, 3, 4, 5]);
    ui.click("Morph & Refit")?;
    ui.click("Setup")?;
    ui.click("Choose Parts")?;
    for _ in 0..16 {
        ui.frame(Vec::new());
    }
    let right = ui.application.viewport_rect.ok_or("viewport")?.left();
    for name in &names {
        let row = ui
            .label_rect(name)
            .ok_or_else(|| format!("Part row needs scrolling: {name}"))?;
        assert!(row.right() <= right, "Part row exceeds the rail: {row:?}");
        assert!(
            row.height()
                <= ui
                    .application
                    .egui_context
                    .style_of(ui.application.egui_context.theme())
                    .spacing
                    .interact_size
                    .y
                    + 4.0,
            "Part row wraps to multiple lines: {row:?}"
        );
    }
    ui.click(&names[5])?;
    assert_eq!(ui.application.selected_part_indices(), vec![5]);
    Ok(())
}

#[test]
fn integrated_sections_start_closed_and_morph_selection_returns_to_saved_sections() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(two_part_application()?, egui::vec2(1440.0, 980.0));
    for hidden in [
        "Display",
        "Shape",
        "Move",
        "Visibility",
        "Load body...",
        "Deform",
        "Game / Mod output",
    ] {
        assert!(
            ui.label_rect(hidden).is_none(),
            "initial section exposed {hidden}"
        );
    }
    ui.click("Morph & Refit")?;
    for tab in ["Setup", "Fit", "Shape", "Saved"] {
        ui.reveal(tab)?;
    }
    assert!(ui.label_rect("Load body...").is_some());
    assert!(ui.label_rect("Enable Free Edit...").is_none());
    ui.click("Use loaded parts")?;
    assert!(has_host_command(
        &ui.actions_from_click("Set as body")?,
        "refit_set_driver"
    ));
    ui.click("Choose Parts")?;
    ui.click("2 · Part B")?;
    assert_eq!(ui.application.selected_part_indices(), vec![1]);
    ui.frame(Vec::new());
    ui.reveal("2 · Part B")?;
    assert!(ui.label_rect("Adding meshes requires Free Edit.").is_none());
    assert!(ui.actions_from_click("Load garments...")?.iter().any(
        |action| matches!(action, UiAction::ChooseCdmwRefitMesh { role } if *role == "armor")
    ));
    ui.click("Open Selection tool")?;
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Select));
    assert_eq!(ui.application.viewport_tool, ViewportTool::Select);
    assert!(!ui.application.cdmw_orbit_mode);
    ui.reveal("Shape")?;
    ui.click_tool_button("Morph & Refit")?;
    ui.reveal("Load garments...")?;
    ui.reveal("2 · Part B")?;
    assert!(
        ui.label_rect("Load Preset...").is_none(),
        "closed preset section reopened"
    );
    assert!(ui.label_rect("Pick region").is_none());
    assert!(ui.label_rect("Frame scope").is_none());
    assert_eq!(ui.application.selected_part_indices(), vec![1]);
    ui.click_tool_button("Morph & Refit")?;
    ui.click_tool_button("Morph & Refit")?;
    ui.reveal("2 · Part B")?;
    Ok(())
}

#[test]
fn integrated_selection_heading_opens_controls_and_activates_viewport_selection() -> TestResult {
    for (size, authoring) in [
        (egui::vec2(1440.0, 980.0), true),
        (egui::vec2(1000.0, 650.0), false),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw(triangle_application()?, size);
        ui.application.cdmw_state["authoring_enabled"] = json!(authoring);
        ui.frame(Vec::new());
        assert!(ui.label_rect("Shape").is_none());
        ui.click_tool_button("Selection")?;
        assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Select));
        assert_eq!(ui.application.viewport_tool, ViewportTool::Select);
        assert!(!ui.application.cdmw_orbit_mode);
        assert!(
            ui.tool_row("Select").is_none(),
            "redundant Select button remains"
        );
        for label in [
            "Vertex",
            "Edge",
            "Face",
            "Shape",
            "Operation",
            "Visible",
            "X-Ray",
        ] {
            ui.reveal(label)?;
        }
        ui.click("Face")?;
        ui.click("X-Ray")?;
        let point = ui.projected_point(SelectionDomain::Face)?;
        ui.click_at(egui::pos2(point.x, point.y));
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .selection
                .faces
                .len(),
            1
        );

        ui.click_tool_button("Selection")?;
        assert_eq!(ui.application.cdmw_rail_page, None);
        assert!(ui.application.cdmw_orbit_mode);
        assert!(ui.label_rect("Shape").is_none());
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .selection
                .faces
                .len(),
            1
        );
        ui.click_tool_button("Selection")?;
        assert_eq!(ui.application.selection_domain, SelectionDomain::Face);
        assert!(!ui.application.selection_visible_only);
        ui.reveal("Shape")?;

        if authoring {
            ui.click_tool_button("Transform")?;
            ui.click_tool_button("Move")?;
            assert_eq!(ui.application.viewport_tool, ViewportTool::Move);
            assert!(ui.label_rect("Shape").is_none());
            ui.click_tool_button("Selection")?;
            assert_eq!(ui.application.viewport_tool, ViewportTool::Select);
            ui.reveal("Shape")?;
        }
    }
    Ok(())
}

#[test]
fn integrated_tool_buttons_toggle_and_sections_collapse_without_geometry_changes() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    let before = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .vertices()
        .map(|(_, v)| v.position)
        .collect::<Vec<_>>();
    ui.reveal("Rig")?;
    for (label, page) in [
        ("Selection", CdmwRailPage::Select),
        ("Move", CdmwRailPage::Move),
        ("Rotate", CdmwRailPage::Rotate),
        ("Scale", CdmwRailPage::Scale),
        ("Grab", CdmwRailPage::Grab),
        ("Smooth", CdmwRailPage::Smooth),
        ("Inflate", CdmwRailPage::Inflate),
        ("Pinch", CdmwRailPage::Pinch),
        ("Cloth", CdmwRailPage::Cloth),
        ("Jiggle", CdmwRailPage::Jiggle),
        ("Morph & Refit", CdmwRailPage::MorphRefit),
    ] {
        ui.click_tool_button(label)?;
        assert_eq!(ui.application.cdmw_rail_page, Some(page));
        ui.click_tool_button(label)?;
        assert_eq!(ui.application.cdmw_rail_page, None, "{label}");
        assert!(ui.application.cdmw_orbit_mode);
    }
    for (heading, child) in [
        ("Transform", "Move"),
        ("Sculpt", "Grab"),
        ("Physics", "Cloth"),
    ] {
        ui.click_tool_button(heading)?;
        for _ in 0..16 {
            ui.frame(Vec::new());
        }
        assert!(
            ui.label_rect(child).is_none(),
            "{heading} did not collapse {child}"
        );
        ui.click_tool_button(heading)?;
        ui.reveal(child)?;
    }
    assert_eq!(
        before,
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .vertices()
            .map(|(_, v)| v.position)
            .collect::<Vec<_>>()
    );
    Ok(())
}

#[test]
fn integrated_morph_loaders_selection_and_sections_have_real_actions() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.click("Morph & Refit")?;
    ui.click("Setup")?;
    ui.click("Choose Parts")?;
    assert!(ui.label_rect("Enable Free Edit...").is_none());
    ui.frame(Vec::new());
    assert!(
        ui.actions_from_click("Load body...")?
            .iter()
            .any(|a| matches!(a, UiAction::ChooseCdmwRefitMesh { role: "body" }))
    );
    assert!(
        ui.actions_from_click("Load garments...")?
            .iter()
            .any(|a| matches!(a, UiAction::ChooseCdmwRefitMesh { role: "armor" }))
    );
    ui.open_morph_saved("Presets")?;
    assert!(
        ui.actions_from_click("Load Preset...")?
            .iter()
            .any(|a| matches!(a, UiAction::ChooseCdmwMorphPreset { save: false }))
    );
    ui.click("Setup")?;
    ui.click("1 · Part A")?;
    assert_eq!(ui.application.selected_part_indices(), vec![0]);
    ui.click("Open Selection tool")?;
    assert_eq!(ui.application.viewport_tool, ViewportTool::Select);
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Select));
    ui.click_tool_button("Morph & Refit")?;
    ui.application.cdmw_state["morph_refit"]["profile_id"] = json!("body");
    ui.application.cdmw_state["morph_refit"]["unbaked"] = json!(true);
    ui.application.cdmw_state["morph_refit"]["topology_blocked"] = json!(true);
    ui.frame(Vec::new());
    ui.reveal("Preview active")?;
    assert!(ui.actions_from_click("Load garments...")?.is_empty());
    ui.open_morph_saved("Presets")?;
    assert!(
        ui.actions_from_click("Export Preset...")?
            .iter()
            .any(|a| matches!(a, UiAction::ChooseCdmwMorphPreset { save: true }))
    );
    ui.click("Setup")?;
    ui.click("Use loaded parts")?;
    assert!(!has_host_command(
        &ui.actions_from_click("Set body from selection")?,
        "refit_set_driver"
    ));
    ui.application.cdmw_state["morph_refit"]["unbaked"] = json!(false);
    ui.application.cdmw_state["morph_refit"]["driver_submesh_indices"] = json!([0]);
    ui.frame(Vec::new());
    assert!(!has_host_command(
        &ui.actions_from_click("Bind selected garments")?,
        "refit_bind"
    ));
    for tab in ["Setup", "Fit", "Shape", "Saved"] {
        ui.click(tab)?;
    }
    assert_eq!(
        ui.application.cdmw_rail_page,
        Some(CdmwRailPage::MorphRefit)
    );
    Ok(())
}

#[test]
fn integrated_refit_controls_hydrate_existing_garment_settings_before_apply() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 980.0),
    );
    ui.application.cdmw_state["morph_refit"] = json!({
        "profile_id": "owned-profile",
        "state_revision": 7,
        "available_profiles": [["owned-profile", "Owned Profile"]],
        "values": [],
        "driver_submesh_indices": [0],
        "refit": {
            "driver_submesh_indices": [0],
            "garment_submesh_indices": [0],
            "garment_settings": [{
                "submesh_index": 0,
                "enabled": false,
                "intensity_percent": 50.0,
                "mode": "rigid",
                "clearance_percent": 1.25,
                "tightness_percent": 63.0
            }]
        }
    });
    ui.application
        .mesh
        .as_mut()
        .ok_or("mesh")?
        .selection
        .submeshes
        .insert(0);

    ui.click("Morph & Refit")?;
    ui.click_morph_tab("Fit")?;
    ui.frame(Vec::new());
    assert!(!ui.application.cdmw_refit_enabled);
    assert_eq!(ui.application.cdmw_refit_intensity, 50.0);
    assert_eq!(ui.application.cdmw_refit_mode, "rigid");
    assert_eq!(ui.application.cdmw_refit_clearance, 1.25);
    assert_eq!(ui.application.cdmw_refit_tightness, 63.0);
    assert!(!ui.application.cdmw_refit_hydration_key.is_empty());

    ui.last_actions.clear();
    ui.click("Apply to Selected Garments")?;
    assert!(!has_host_command(&ui.last_actions, "refit_configure"));
    ui.type_number_in_row("Clearance %", 1.25, "1.5")?;
    ui.last_actions.clear();
    ui.click("Apply to Selected Garments")?;
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "refit_configure",
            arguments,
            ..
        } if arguments == &json!({"submesh_indices": [0], "clearance_percent": 1.5})
    )));
    Ok(())
}

#[test]
fn integrated_refit_fit_to_body_dispatches_without_body_sliders_or_part_selection() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 980.0),
    );
    ui.application.cdmw_state["morph_refit"] = json!({
        "profile_id": "owned-profile",
        "state_revision": 7,
        "available_profiles": [["owned-profile", "Owned Profile"]],
        "values": [],
        "definitions": [],
        "driver_submesh_indices": [0],
        "refit": {"garment_submesh_indices": [1, 2], "garment_settings": []}
    });
    ui.click("Morph & Refit")?;
    ui.click_morph_tab("Fit")?;
    for clearance in [0.0, 1.25] {
        ui.application.cdmw_refit_clearance = clearance;
        ui.application.cdmw_refit_intensity = 0.0;
        ui.application.cdmw_refit_mode = "rigid".to_owned();
        ui.application.cdmw_refit_enabled = false;
        for key in ["enabled", "intensity_percent", "mode", "clearance_percent"] {
            ui.application.cdmw_refit_settings_dirty.mark(key);
        }
        assert!(
            ui.actions_from_click("Fit all enabled garments")?
                .is_empty()
        );
        ui.application.cdmw_refit_settings_dirty = Default::default();
        ui.frame(Vec::new());
        let before = (
            ui.application.cdmw_refit_clearance,
            ui.application.cdmw_refit_intensity,
            ui.application.cdmw_refit_mode.clone(),
            ui.application.cdmw_refit_enabled,
        );
        let actions = ui.actions_from_click("Fit all enabled garments")?;
        assert!(actions.iter().any(|action| matches!(
            action,
            UiAction::CdmwCommand { command: "refit_fit_to_body", arguments, .. }
                if arguments == &json!({})
        )));
        assert_eq!(
            (
                ui.application.cdmw_refit_clearance,
                ui.application.cdmw_refit_intensity,
                ui.application.cdmw_refit_mode.clone(),
                ui.application.cdmw_refit_enabled
            ),
            before
        );
    }
    Ok(())
}

#[test]
fn integrated_cloth_controls_apply_boundary_disable_and_restore() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 1100.0),
    );
    ui.application.cdmw_state["cloth"] = json!({
        "available": true, "reason": "", "lod_count": 4,
        "parts": [{"index": 0, "id": "cloth:0", "included": true,
            "min_y": 0.0, "max_y": 2.0, "rule": null}]
    });
    ui.click_tool_button("Cloth")?;
    ui.settle_layout();
    ui.application.cdmw_cloth.amount_percent = 75.0;
    ui.application.cdmw_cloth.use_height = true;
    ui.application.cdmw_cloth.height = 1.25;
    ui.application.cdmw_cloth.fade = 0.2;
    let actions = ui.actions_from_click("Apply cloth settings")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_cloth", arguments, .. }
        if arguments == &json!({"part_ids": ["cloth:0"], "rule": {"amount": 0.75, "fixed_above": 1.25, "fade": 0.2}})
    )));
    let actions = ui.actions_from_click("Disable cloth")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_cloth", arguments, .. }
        if arguments["rule"] == json!({"amount": 0.0, "fixed_above": null, "fade": 0.0})
    )));
    ui.application.cdmw_state["cloth"]["parts"][0]["rule"] =
        json!({"amount": 0.0, "fixed_above": null, "fade": 0.0});
    let actions = ui.actions_from_click("Restore cloth")?;
    assert_eq!(ui.application.cdmw_cloth.amount_percent, 0.0);
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_cloth", arguments, .. }
        if arguments == &json!({"part_ids": ["cloth:0"], "reset": true})
    )));
    ui.click("Selected parts only")?;
    ui.settle_layout();
    assert!(
        ui.label_rect("Select an included part with cloth bindings.")
            .is_some()
    );
    assert!(ui.label_rect("Apply cloth settings").is_none());
    Ok(())
}

#[test]
fn integrated_jiggle_independent_regions_reuse_contribution_and_solver_controls() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 1800.0),
    );
    ui.application.cdmw_state["jiggle"] = json!({
        "available": true, "reason": "", "lod_count": 4,
        "bone_regions": [{"bone": 3, "name": "Chest_L", "slots": [0, 2]},
                         {"bone": 7, "name": "Chest_R", "slots": [1, 3]}],
        "parts": [{"index": 0, "id": "body:0", "included": true, "relative_available": true,
            "min_y": 0.0, "max_y": 2.0, "rule": {"below_y": null, "retained": 1.0,
                "bone_retained": [[0, 0.25], [2, 0.25], [1, 0.75], [3, 0.75]]}}]
    });
    ui.click_tool_button("Jiggle")?;
    ui.click("Selected parts")?;
    ui.click("Whole selected parts")?;
    ui.click("Chest_L")?;
    ui.settle_layout();
    assert_eq!(ui.application.cdmw_jiggle.retained_percent, 25.0);
    assert!(ui.label_rect("Only below height").is_none());
    let actions = ui.actions_from_click("Apply contribution")?;
    assert!(actions.iter().any(|a| matches!(a, UiAction::CdmwCommand { command: "replacement_jiggle", arguments, .. }
        if arguments == &json!({"part_ids": ["body:0"], "bone_slots": [0, 2], "rule": {"below_y": null, "retained": 0.25}}))));
    let actions = ui.actions_from_click("Use whole-part contribution")?;
    assert!(actions.iter().any(
        |a| matches!(a, UiAction::CdmwCommand { command: "replacement_jiggle", arguments, .. }
        if arguments == &json!({"part_ids": ["body:0"], "bone_slots": [0, 2], "reset": true}))
    ));
    ui.click("Bone solver settings")?;
    ui.type_number_in_row("Linear response", 680.0, "30")?;
    assert_eq!(
        ui.application.cdmw_jiggle.preview.native_bone_settings[&3][0],
        30.0
    );
    ui.click("Chest_L")?;
    ui.click("Chest_R")?;
    ui.settle_layout();
    assert_eq!(ui.application.cdmw_jiggle.retained_percent, 75.0);
    ui.type_number_in_row("Linear response", 680.0, "50")?;
    assert_eq!(
        ui.application.cdmw_jiggle.preview.native_bone_settings[&7][0],
        50.0
    );
    ui.click("Reset bone settings")?;
    assert!(
        !ui.application
            .cdmw_jiggle
            .preview
            .native_bone_settings
            .contains_key(&7)
    );
    assert_eq!(
        ui.application.cdmw_jiggle.preview.native_bone_settings[&3][0],
        30.0
    );
    Ok(())
}

#[test]
fn integrated_jiggle_controls_limit_height_disable_and_restore_without_cloth() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 1100.0),
    );
    ui.application.cdmw_state["cloth"] = json!({"available": false,
        "reason": "This PAC has no existing cloth bindings.", "parts": []});
    ui.application.cdmw_state["jiggle"] = json!({
        "available": true, "reason": "", "lod_count": 4,
        "parts": [{"index": 0, "id": "body:0", "included": true, "relative_available": true,
            "min_y": 0.0, "max_y": 2.0, "rule": null},
            {"index": 1, "id": "excluded:1", "included": false,
            "min_y": 0.0, "max_y": 2.0, "rule": null}]
    });
    ui.click_tool_button("Jiggle")?;
    ui.settle_layout();
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Jiggle));
    assert!(
        ui.label_rect("This PAC has no existing cloth bindings.")
            .is_none()
    );
    ui.reveal("Select an included part with editable jiggle data.")?;
    assert!(ui.label_rect("Disable jiggle").is_none());
    ui.click("Selected parts")?;
    ui.settle_layout();
    assert!(ui.application.cdmw_jiggle.use_height);
    ui.application.cdmw_jiggle.height = 1.2;
    ui.application.cdmw_jiggle.retained_percent = 50.0;
    let actions = ui.actions_from_click("Apply contribution")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_jiggle", arguments, .. }
        if arguments == &json!({"part_ids": ["body:0"], "rule": {"below_y": 1.2, "retained": 0.5}})
    )));
    let actions = ui.actions_from_click("Disable jiggle")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_jiggle", arguments, .. }
        if arguments == &json!({"part_ids": ["body:0"], "rule": {"below_y": 1.2}})
    )));
    ui.click("Only below height")?;
    let actions = ui.actions_from_click("Disable jiggle")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_jiggle", arguments, .. }
        if arguments == &json!({"part_ids": ["body:0"], "rule": {"below_y": null}})
    )));
    ui.application.cdmw_state["jiggle"]["parts"][0]["rule"] = json!({"below_y": 1.2});
    let actions = ui.actions_from_click("Restore original jiggle")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_jiggle", arguments, .. }
        if arguments == &json!({"part_ids": ["body:0"], "reset": true})
    )));
    Ok(())
}

#[test]
fn integrated_jiggle_unavailable_has_no_mutation_buttons() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["jiggle"] = json!({"available": false,
        "reason": "Jiggle editing requires an original PAC mesh.", "parts": []});
    ui.click_tool_button("Jiggle")?;
    ui.settle_layout();
    ui.reveal("Jiggle editing requires an original PAC mesh.")?;
    assert!(ui.label_rect("Disable jiggle").is_none());
    assert!(ui.label_rect("Restore original jiggle").is_none());
    Ok(())
}

#[test]
fn jiggle_preview_hover_keeps_wrapped_controls_stationary() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1024.0, 1400.0));
    for (font, density) in [(10.0, "compact"), (11.0, "normal"), (18.0, "comfortable")] {
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size": font, "density": density}));
        for width in [240.0, 280.0, 320.0, 340.0] {
            let draw = |ui: &mut HeadlessUi, events| {
                let context = ui.application.egui_context.clone();
                ui.output = context.run_ui(
                    egui::RawInput {
                        screen_rect: Some(Rect::from_min_size(Pos2::ZERO, ui.size)),
                        events,
                        ..Default::default()
                    },
                    |root| {
                        egui::Panel::left("jiggle-preview-hover-test")
                            .exact_size(width)
                            .show(root, |panel| {
                                ui.application.draw_jiggle_preview_controls(panel, &[]);
                            });
                    },
                );
                ui.output.textures_delta.clear();
            };
            for label in [
                "All disabled",
                "Original flags",
                "Turning",
                "Current flags",
                "Start / stop",
                "Freehand",
            ] {
                draw(&mut ui, vec![Event::PointerGone]);
                for _ in 0..3 {
                    draw(&mut ui, Vec::new());
                }
                let before = ui.label_rect(label).ok_or("preview choice")?;
                let play = ui.label_rect("Play preview").ok_or("play preview")?;
                // Keep the pointer fixed so a wrap cannot be hidden by following the button.
                for frame in 0..12 {
                    draw(&mut ui, vec![Event::PointerMoved(before.center())]);
                    assert_eq!(
                        ui.label_rect(label),
                        Some(before),
                        "{density}, width {width}, {label}, hover frame {frame}"
                    );
                    assert_eq!(
                        ui.label_rect("Play preview"),
                        Some(play),
                        "hovering {label} moved the following controls at width {width}"
                    );
                }
            }
        }
    }
    Ok(())
}

#[test]
fn integrated_jiggle_regions_distinguish_disabled_and_unknown_without_edits() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 1100.0),
    );
    let authored = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    ui.application.cdmw_state["jiggle"] = json!({
        "available": false, "reason": "No editable jiggle parts.", "parts": [],
        "overlay_parts": [{"index": 0, "preview": {
            "available": true, "vertex_count": 3, "current_bytes": [15, 9, 255]}}]
    });
    ui.click_tool_button("Jiggle")?;
    assert!(!ui.application.cdmw_jiggle.show_regions);
    assert!(ui.application.cdmw_jiggle.region_colours.is_none());
    ui.click("Show jiggle regions")?;
    let colours = ui.application.cdmw_jiggle.region_colours.as_ref().unwrap();
    assert_eq!(colours[0], colours[2]);
    assert_ne!(colours[0], colours[1]);
    let disabled = colours[0];
    let low_nibble = colours[1];
    for label in [
        "Low weight",
        "High weight",
        "Zero weight",
        "Unknown",
        "Region tint",
    ] {
        ui.reveal(label)?;
    }
    assert!(ui.label_rect("8-bit mode").is_none());
    assert!(ui.label_rect("4-bit mode").is_none());
    ui.application.cdmw_state["jiggle"]["overlay_parts"][0]["preview"]["current_bytes"] =
        json!([15, 249, 255]);
    ui.application.publish_mesh_snapshot();
    assert_eq!(
        low_nibble,
        ui.application.cdmw_jiggle.region_colours.as_ref().unwrap()[1]
    );
    ui.application.refresh_face_selection_overlay();
    assert!(ui.application.face_selection_overlay.is_none());
    ui.application.cdmw_state["jiggle"]["overlay_parts"][0]["preview"]["current_bytes"] =
        json!([255, 255, 255]);
    ui.application.publish_mesh_snapshot();
    assert_eq!(
        ui.application.cdmw_jiggle.region_colours.as_ref().unwrap(),
        &vec![disabled; 3]
    );
    ui.application.cdmw_state["jiggle"]["overlay_parts"][0]["preview"]["available"] = json!(false);
    ui.application.publish_mesh_snapshot();
    let unknown = ui.application.cdmw_jiggle.region_colours.as_ref().unwrap()[0];
    assert_ne!(unknown, disabled);
    assert_eq!(
        ui.application.cdmw_jiggle.region_colours.as_ref().unwrap(),
        &vec![unknown; 3]
    );
    ui.application.cdmw_state["jiggle"]["overlay_parts"][0]["preview"]["available"] = json!(true);
    ui.application.active_lod_index = 1;
    ui.application.publish_mesh_snapshot();
    assert_eq!(
        ui.application.cdmw_jiggle.region_colours.as_ref().unwrap(),
        &vec![unknown; 3]
    );
    ui.application.active_lod_index = 0;
    ui.application.cdmw_state["replacement"]["comparison"] = json!("original");
    ui.application.publish_mesh_snapshot();
    assert_eq!(
        ui.application.cdmw_jiggle.region_colours.as_ref().unwrap(),
        &vec![unknown; 3]
    );
    ui.click("Show jiggle regions")?;
    assert!(ui.application.cdmw_jiggle.region_colours.is_none());
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        authored
    );
    Ok(())
}

fn decoded_jiggle_ui()
-> Result<(tempfile::TempDir, HeadlessUi, Vec<u8>), Box<dyn std::error::Error>> {
    use sha2::{Digest, Sha256};
    let root = tempdir()?;
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 1400.0),
    );
    ui.application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "jiggle",
        1,
        0,
    ));
    let identity = [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ];
    let mut record = [0_u8; 40];
    record[28] = 255;
    record[39] = 63;
    let hex = record
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    let payload = serde_json::to_vec(&json!({"version": 1,
        "rig": {"bone_palette": [0], "parents": [-1], "inverse_bind_matrices": [identity],
            "neutral_global_matrices": [identity], "neutral_local_matrices": [identity]},
        "parts": [{"index": 0, "records": [hex, hex, hex]}]}))?;
    let path = root.path().join("jiggle-rig.json");
    std::fs::write(&path, &payload)?;
    ui.application.cdmw_state["jiggle"] = json!({"available": true, "lod_count": 4,
        "decoded": {"available": true, "file": {"path": "jiggle-rig.json", "data_type": "jiggle_rig_json",
            "count": 1, "byte_length": payload.len(), "sha256": format!("{:X}", Sha256::digest(&payload)),
            "content_type": "application/json"}},
        "parts": [{"index": 0, "id": "body:0", "included": true, "min_y": 0.0, "max_y": 1.0,
            "preview": {"available": true, "vertex_count": 3,
                "original_bytes": [240, 240, 255], "current_bytes": [255, 240, 255]}}]});
    Ok((root, ui, payload))
}

fn wait_for_jiggle(ui: &mut HeadlessUi) -> TestResult {
    let deadline = Instant::now() + std::time::Duration::from_secs(5);
    while ui.application.cdmw_jiggle.preview.pending.is_some() {
        assert!(Instant::now() < deadline, "decoded jiggle loader timed out");
        ui.application.poll_loader();
        std::thread::sleep(std::time::Duration::from_millis(1));
    }
    ui.frame(Vec::new());
    Ok(())
}

#[test]
fn decoded_jiggle_controls_change_each_setting_live_and_show_examples() -> TestResult {
    for (label, old, new, angular, example) in [
        ("Linear response", 680.0, "30", false, "catch up faster"),
        ("Linear damping", 0.82, "0.25", false, "90%"),
        ("Linear speed limit", 3.0, "0.01", false, "catch up slowly"),
        (
            "Linear offset limit",
            0.055,
            "0.001",
            false,
            "closer to the body",
        ),
        ("Angular response", 400.0, "30", true, "straighten faster"),
        ("Angular damping", 0.7, "0.25", true, "more spin"),
        (
            "Angular speed limit",
            200.0,
            "0.01",
            true,
            "turn back slowly",
        ),
        (
            "Angular offset limit (radians)",
            0.7,
            "0.001",
            true,
            "6 degrees",
        ),
    ] {
        let (_root, mut ui, _) = decoded_jiggle_ui()?;
        let authored = ui.application.mesh.as_ref().unwrap().draw_snapshot();
        ui.application
            .egui_context
            .style_mut_of(ui.application.egui_context.theme(), |style| {
                style.interaction.tooltip_delay = 0.0
            });
        ui.click_tool_button("Jiggle")?;
        ui.click("Selected parts")?;
        if angular {
            ui.click("Turning")?;
        }
        ui.click("Play preview")?;
        wait_for_jiggle(&mut ui)?;
        for _ in 0..10 {
            ui.application.advance_jiggle_preview(1.0 / 60.0)?;
        }
        ui.click("Pause preview")?;
        ui.click("Bone solver settings")?;
        ui.reveal(label)?;
        ui.settle_layout();
        // egui suppresses tooltips immediately after clicks/scrolling. Move
        // onto the label after that grace period, as a new deliberate hover.
        for _ in 0..12 {
            ui.frame(vec![Event::PointerGone]);
        }
        let position = ui.label_rect(label).ok_or("solver label")?.center();
        ui.frame(vec![Event::PointerMoved(position)]);
        for _ in 0..3 {
            ui.frame(Vec::new());
        }
        assert!(
            ui.output.shapes.iter().any(|shape| matches!(&shape.shape,
            egui::Shape::Text(text) if text.galley.job.text.contains("For example")
                && text.galley.job.text.contains(example))),
            "missing example for {label}: {:?}",
            ui.output
                .shapes
                .iter()
                .filter_map(|shape| match &shape.shape {
                    egui::Shape::Text(text) if text.galley.job.text.contains("example") =>
                        Some(&text.galley.job.text),
                    _ => None,
                })
                .collect::<Vec<_>>()
        );
        ui.type_number_in_row(label, old, new)?;
        // Continue the existing simulation: settings must not require reloading.
        ui.click("Resume preview")?;
        for _ in 0..30 {
            ui.application.advance_jiggle_preview(1.0 / 60.0)?;
        }
        let changed = ui
            .application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame
            .positions
            .clone();
        ui.click("Reset preview")?;
        ui.click("Reset bone settings")?;
        ui.click("Play preview")?;
        wait_for_jiggle(&mut ui)?;
        for _ in 0..40 {
            ui.application.advance_jiggle_preview(1.0 / 60.0)?;
        }
        let baseline = &ui
            .application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame
            .positions;
        assert!(
            Vec3::from(changed[1]).distance(Vec3::from(baseline[1])) > 1e-5,
            "{label} did not reach playback"
        );
        assert!(Vec3::from(changed[0]).distance(Vec3::from(authored.positions[0])) < 1e-5);
        assert_eq!(
            ui.application.mesh.as_ref().unwrap().draw_snapshot(),
            authored
        );
    }
    Ok(())
}

fn check_centred_motion_preview(ui: &mut HeadlessUi) -> TestResult {
    let authored = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    for motion in ["Up / down", "Start / stop", "Turning", "Freehand"] {
        ui.click(motion)?;
        ui.click("All disabled")?;
        ui.click("Reset preview")?;
        ui.click("Play preview")?;
        wait_for_jiggle(ui)?;
        if motion == "Freehand" {
            let centre = ui.application.viewport_rect.unwrap().center();
            let centre = Vec2::new(centre.x, centre.y);
            ui.drag(
                &[centre, centre + Vec2::new(35.0, -20.0)],
                PointerButton::Primary,
            );
            // A display frame can arrive before the next fixed physics step.
            ui.application.advance_jiggle_preview(0.0)?;
            let pending = &ui
                .application
                .cdmw_jiggle
                .preview
                .scene
                .as_ref()
                .unwrap()
                .frame;
            for (actual, expected) in pending.positions.iter().zip(&authored.positions) {
                assert!(
                    Vec3::from(*actual).distance(Vec3::from(*expected)) < 1e-5,
                    "unintegrated pointer motion moved the centred body"
                );
            }
        }
        for _ in 0..20 {
            ui.application.advance_jiggle_preview(1.0 / 60.0)?;
        }
        ui.click("Pause preview")?;
        let centred = ui
            .application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame
            .clone();
        for (actual, expected) in centred.positions.iter().zip(&authored.positions) {
            assert!(
                Vec3::from(*actual).distance(Vec3::from(*expected)) < 1e-5,
                "{motion} moved the rigid body"
            );
        }
        let camera_revision = ui.application.camera.revision();
        ui.click("Keep model centred")?;
        ui.application.advance_jiggle_preview(0.0)?;
        let full_motion = ui
            .application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame
            .clone();
        assert!(
            full_motion
                .positions
                .iter()
                .zip(&authored.positions)
                .any(|(a, b)| Vec3::from(*a).distance(Vec3::from(*b)) > 1e-4),
            "{motion} lost its simulation motion"
        );
        ui.click("Keep model centred")?;
        ui.application.advance_jiggle_preview(0.0)?;
        let restored = &ui
            .application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame;
        assert_eq!(restored.positions, centred.positions);
        assert_eq!(restored.normals, centred.normals);
        assert_ne!(restored.draw_revision, full_motion.draw_revision);
        assert_eq!(ui.application.camera.revision(), camera_revision);
        ui.click("Reset preview")?;
    }
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        authored
    );
    Ok(())
}

#[test]
fn jiggle_centred_motion_preserves_all_disabled_and_paused_views_for_both_solvers() -> TestResult {
    for approximate in [false, true] {
        let (_root, mut ui, _) = decoded_jiggle_ui()?;
        ui.click_tool_button("Jiggle")?;
        ui.click("Selected parts")?;
        if approximate {
            ui.click("Approximate vertices")?;
        }
        check_centred_motion_preview(&mut ui)?;
    }
    Ok(())
}

#[test]
fn integrated_decoded_jiggle_prepares_compares_cancels_and_preserves_the_previous_scene()
-> TestResult {
    let (root, mut ui, payload) = decoded_jiggle_ui()?;
    let path = root.path().join("jiggle-rig.json");
    let authored = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    let wait = wait_for_jiggle;
    ui.click_tool_button("Jiggle")?;
    ui.click("Selected parts")?;
    ui.click("Play preview")?;
    assert!(ui.application.cdmw_jiggle.preview.pending.is_some());
    wait(&mut ui)?;
    assert!(ui.application.cdmw_jiggle.preview.playing);
    for _ in 0..20 {
        ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    }
    let current = ui
        .application
        .cdmw_jiggle
        .preview
        .scene
        .as_ref()
        .unwrap()
        .frame
        .clone();
    ui.click("Original flags")?;
    // The previous usable frame stays visible until preparation succeeds.
    assert_eq!(
        ui.application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame,
        current
    );
    wait(&mut ui)?;
    for _ in 0..20 {
        ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    }
    let original = ui
        .application
        .cdmw_jiggle
        .preview
        .scene
        .as_ref()
        .unwrap()
        .frame
        .clone();
    assert_ne!(original.positions, current.positions);
    assert_eq!(original.positions[1], current.positions[1]);
    assert!(original.normals.iter().flatten().all(|v| v.is_finite()));

    assert!(ui.label_rect("Wind preview").is_none());
    assert!(ui.label_rect("Enable wind").is_none());
    ui.click("Reset preview")?;
    ui.click("Play preview")?;
    wait(&mut ui)?;
    for _ in 0..20 {
        ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    }
    assert_eq!(
        ui.application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame,
        original
    );

    // Invalid file delivery keeps the original frame paused; Play retries the
    // newly selected comparison, rather than resuming that obsolete simulation.
    std::fs::write(&path, vec![b' '; payload.len()])?;
    ui.click("All disabled")?;
    wait(&mut ui)?;
    assert!(!ui.application.cdmw_jiggle.preview.playing);
    assert_eq!(
        ui.application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame,
        original
    );
    std::fs::write(&path, &payload)?;
    ui.click("Play preview")?;
    wait(&mut ui)?;
    assert!(ui.application.cdmw_jiggle.preview.playing);
    for _ in 0..20 {
        ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    }
    let disabled = &ui
        .application
        .cdmw_jiggle
        .preview
        .scene
        .as_ref()
        .unwrap()
        .frame;
    assert_eq!(disabled.positions[0], current.positions[0]);
    assert_ne!(disabled.positions[1], current.positions[1]);
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        authored
    );

    ui.click("Current flags")?;
    let cancelled = ui.application.cdmw_jiggle.preview.pending.unwrap();
    ui.click("Reset preview")?;
    assert!(ui.application.cdmw_jiggle.preview.pending.is_none());
    ui.application
        .accept_prepared_jiggle(cancelled, Err("stale failure".into()));
    ui.application.poll_loader();
    assert!(ui.application.cdmw_jiggle.preview.scene.is_none());
    assert!(!ui.application.cdmw_jiggle.preview.playing);

    ui.click("Play preview")?;
    ui.application.mesh.as_mut().unwrap().geometry_revision += 1;
    wait(&mut ui)?;
    assert!(!ui.application.cdmw_jiggle.preview.playing);
    assert!(ui.application.cdmw_jiggle.preview.scene.is_none());
    Ok(())
}

#[test]
fn integrated_freehand_motion_keeps_the_body_centred_without_mesh_edits() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        overlapping_parts_application()?,
        egui::vec2(1440.0, 1400.0),
    );
    ui.application.cdmw_state["jiggle"] = json!({"available": true, "lod_count": 1,
        "parts": [{"index": 0, "id": "body:0", "included": true, "min_y": 0.0, "max_y": 1.0,
            "preview": {"available": true, "vertex_count": 3,
                "original_bytes": [255, 240, 255], "current_bytes": [255, 240, 255]}}]});
    let authored = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    ui.click_tool_button("Jiggle")?;
    ui.click("Selected parts")?;
    ui.click("Approximate vertices")?;
    ui.click("Freehand")?;
    ui.click("Play preview")?;
    ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    assert_eq!(
        ui.application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame
            .positions,
        authored.positions
    );
    let center = ui.application.viewport_rect.unwrap().center();
    let center = Vec2::new(center.x, center.y);
    let delta = Vec2::new(40.0, -30.0);
    ui.drag(&[center, center + delta], PointerButton::Primary);
    ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    assert!(ui.application.cdmw_jiggle.preview.manual_drag.is_none());
    let frame = &ui
        .application
        .cdmw_jiggle
        .preview
        .scene
        .as_ref()
        .unwrap()
        .frame;
    for index in [0, 2, 3, 4, 5] {
        assert!(
            Vec3::from(frame.positions[index]).distance(Vec3::from(authored.positions[index]))
                < 1e-5,
            "non-simulated vertex {index} did not stay centred"
        );
    }
    let target = Vec3::from(authored.positions[1]);
    let lag = Vec3::from(frame.positions[1]).distance(target);
    assert!(lag > 1e-5);
    for _ in 0..180 {
        ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    }
    assert!(
        Vec3::from(
            ui.application
                .cdmw_jiggle
                .preview
                .scene
                .as_ref()
                .unwrap()
                .frame
                .positions[1]
        )
        .distance(target)
            < lag
    );
    ui.click("Pause preview")?;
    let paused = ui
        .application
        .cdmw_jiggle
        .preview
        .scene
        .as_ref()
        .unwrap()
        .frame
        .clone();
    ui.drag(&[center, center - delta], PointerButton::Primary);
    ui.application.advance_jiggle_preview(0.1)?;
    assert_eq!(
        ui.application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame,
        paused
    );
    ui.click("Resume preview")?;
    ui.application
        .pointer_events
        .push(ViewportPointerEvent::PrimaryPressed(center));
    ui.frame(Vec::new());
    assert!(ui.application.cdmw_jiggle.preview.manual_drag.is_some());
    ui.application.cancel_active_gesture("Focus loss");
    assert!(ui.application.cdmw_jiggle.preview.manual_drag.is_none());
    ui.click("Reset preview")?;
    ui.click("Play preview")?;
    ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    assert_eq!(
        ui.application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame
            .positions,
        authored.positions
    );
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        authored
    );
    assert!(
        ui.application.history.undo_len() == 0 && ui.application.cdmw_transaction_attempts == 0
    );
    Ok(())
}

#[test]
fn integrated_jiggle_preview_deforms_draw_frame_only_and_resets() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 1400.0),
    );
    ui.application.cdmw_state["cloth"] = json!({"available": false, "parts": []});
    ui.application.cdmw_state["jiggle"] = json!({
        "available": true, "lod_count": 4,
        "parts": [{"index": 0, "id": "body:0", "included": true,
            "min_y": 0.0, "max_y": 1.0, "rule": null,
            "preview": {"available": true, "vertex_count": 3,
                "original_bytes": [240, 240, 255], "current_bytes": [255, 240, 255]}}]
    });
    let authored = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    ui.click_tool_button("Jiggle")?;
    ui.click("Selected parts")?;
    ui.click("Approximate vertices")?;
    ui.click("Play preview")?;
    assert!(ui.application.cdmw_jiggle.preview.playing);
    ui.click("Show jiggle regions")?;
    assert!(ui.application.cdmw_jiggle.region_colours.is_some());
    assert!(ui.application.cdmw_jiggle.preview.playing);
    ui.click("Show jiggle regions")?;
    assert!(ui.application.cdmw_jiggle.region_colours.is_none());
    assert!(ui.application.cdmw_jiggle.preview.playing);
    for _ in 0..40 {
        ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    }
    let moving = ui
        .application
        .cdmw_jiggle
        .preview
        .scene
        .as_ref()
        .unwrap()
        .frame
        .clone();
    assert_ne!(moving.positions, authored.positions);
    assert_eq!(moving.positions[0][0], authored.positions[0][0]);
    assert_eq!(moving.positions[0][2], authored.positions[0][2]);
    assert!((moving.positions[0][1] - authored.positions[0][1]).abs() < 1e-5);
    assert_eq!(moving.indices, authored.indices);
    assert_eq!(moving.uvs, authored.uvs);
    assert!(moving.normals.iter().flatten().all(|n| n.is_finite()));
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        authored
    );
    ui.application
        .begin_primary_gesture(crate::headless_tests::viewport(), Vec2::ZERO);
    assert!(ui.application.selection_gesture.is_none() && ui.application.edit_gesture.is_none());
    ui.click("Pause preview")?;
    ui.application.advance_jiggle_preview(1.0)?;
    assert_eq!(
        ui.application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame
            .positions,
        moving.positions
    );
    ui.click("Original flags")?;
    ui.click("Play preview")?;
    for _ in 0..40 {
        ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    }
    let original = ui
        .application
        .cdmw_jiggle
        .preview
        .scene
        .as_ref()
        .unwrap()
        .frame
        .positions
        .clone();
    assert_ne!(original, moving.positions);
    ui.click("All disabled")?;
    for _ in 0..40 {
        ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    }
    let disabled = &ui
        .application
        .cdmw_jiggle
        .preview
        .scene
        .as_ref()
        .unwrap()
        .frame
        .positions;
    assert_ne!(*disabled, original);
    for i in 1..3 {
        let distance = Vec3::from(disabled[i]).distance(Vec3::from(disabled[0]));
        let rest_distance =
            Vec3::from(authored.positions[i]).distance(Vec3::from(authored.positions[0]));
        assert!((distance - rest_distance).abs() < 1e-5);
    }
    let normals = &ui
        .application
        .cdmw_jiggle
        .preview
        .scene
        .as_ref()
        .unwrap()
        .frame
        .normals;
    for (actual, expected) in normals.iter().zip(&authored.normals) {
        assert!(Vec3::from(*actual).distance(Vec3::from(*expected)) < 1e-5);
    }
    let vertical = disabled.clone();
    ui.click("Turning")?;
    for _ in 0..40 {
        ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    }
    assert_ne!(
        ui.application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame
            .positions,
        vertical
    );
    ui.click("Up / down")?;
    for _ in 0..40 {
        ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    }
    assert_eq!(
        ui.application
            .cdmw_jiggle
            .preview
            .scene
            .as_ref()
            .unwrap()
            .frame
            .positions,
        vertical
    );
    ui.click("Start / stop")?;
    for _ in 0..40 {
        ui.application.advance_jiggle_preview(1.0 / 60.0)?;
    }
    let stopped = &ui
        .application
        .cdmw_jiggle
        .preview
        .scene
        .as_ref()
        .unwrap()
        .frame
        .positions;
    assert_eq!(stopped[0][1], authored.positions[0][1]);
    assert!((stopped[0][2] - authored.positions[0][2]).abs() < 1e-5);
    ui.application.handle_actions(vec![UiAction::FrameAll]);
    assert!(ui.application.cdmw_jiggle.preview.playing);
    ui.click("Reset preview")?;
    assert!(!ui.application.cdmw_jiggle.preview.playing);
    assert!(ui.application.cdmw_jiggle.preview.scene.is_none());
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        authored
    );
    ui.click("Play preview")?;
    ui.application.publish_mesh_snapshot();
    assert!(ui.application.cdmw_jiggle.preview.scene.is_none());
    ui.click("Play preview")?;
    ui.click("Selected parts")?;
    assert!(ui.application.cdmw_jiggle.preview.scene.is_none());
    assert!(!ui.application.cdmw_jiggle.preview.playing);
    Ok(())
}

#[test]
fn integrated_cloth_unavailable_shows_reason_and_no_mutation_buttons() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["cloth"] = json!({"available": false,
        "reason": "This PAC has no existing cloth bindings.", "parts": []});
    ui.click_tool_button("Cloth")?;
    ui.settle_layout();
    ui.reveal("This PAC has no existing cloth bindings.")?;
    assert!(ui.label_rect("Apply cloth settings").is_none());
    Ok(())
}

#[test]
fn integrated_replacement_experimental_notice_keeps_import_and_inclusion_available() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["replacement"] = json!({
        "available": true, "active": false, "comparison": "edit",
        "experimental": true, "reason": "",
        "parts": [{"index": 0, "id": "stable:0", "name": "Triangle", "included": true}]
    });
    ui.settle_layout();
    assert!(ui.label_rect("Try Experimental Replacement").is_none());
    let notice = "Experimental: positioning, scale or animation may be wrong in game. Compatible glTF/GLB weights are retained on the matching game rig; unskinned imports use weights from the original part. Export reverses the original part's neutral display transform.";
    assert!(ui.label_rect(notice).is_none());
    assert_eq!(
        ui.hover_text("Import Replacement…")?,
        notice,
        "the import button keeps the full warning on hover"
    );
    let actions = ui.actions_from_part_checkbox(0, "Include")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_include", arguments, .. }
            if arguments["included"] == false && arguments["part_ids"] == json!(["stable:0"])
    )));
    ui.click("Import Replacement…")?;
    assert!(ui.label_rect("Experimental").is_some());
    assert!(ui.label_rect("Entire Mesh").is_some());
    Ok(())
}

#[test]
fn integrated_replacement_import_menu_opens_from_the_painted_button() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["replacement"] = json!({
        "available": true, "active": false, "comparison": "edit",
        "parts": [{"index": 0, "id": "stable:0", "name": "Triangle", "included": true}]
    });
    ui.click("Import Replacement…")?;
    assert!(
        ui.label_rect("Entire Mesh").is_some(),
        "replacement scope menu did not open"
    );
    let actions = ui.actions_from_click("Entire Mesh")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_choose", arguments, .. }
            if arguments["scope"] == "entire"
    )));
    Ok(())
}

#[test]
fn integrated_replacement_view_checkbox_toggles_from_its_painted_square() -> TestResult {
    for available in [true, false] {
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
            triangle_application()?,
            egui::vec2(1440.0, 980.0),
        );
        ui.application.cdmw_state["replacement"] = json!({
            "available": available, "active": false, "comparison": "edit",
            "reason": if available { "" } else { "Replacement coordinate conversion is not proven for this neutral appearance mesh." },
            "parts": [{"index": 0, "id": "stable:0", "name": "Triangle", "included": true}]
        });
        ui.settle_layout();
        let name = ui.application.document.as_ref().ok_or("document")?.lods[0].submeshes[0]
            .name
            .clone();
        let checkbox = ui.list_checkbox_rect(&format!("0: {name}"), "View")?;
        ui.last_actions.clear();
        ui.click_at(checkbox.center());
        assert!(
            ui.application.cdmw_hidden_parts.contains(&0),
            "view checkbox ignored the click (replacement available: {available})"
        );
        assert!(!has_host_command(&ui.last_actions, "replacement_include"));
        ui.click_at(checkbox.center());
        assert!(ui.application.cdmw_hidden_parts.is_empty());
        if !available {
            assert!(ui.actions_from_part_checkbox(0, "Include")?.is_empty());
            assert!(ui.actions_from_click("Import Replacement…")?.is_empty());
            assert!(ui.label_rect("Entire Mesh").is_none());
        }
    }
    Ok(())
}

#[test]
fn integrated_replacement_controls_keep_visibility_independent() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["replacement"] = json!({
        "available": true, "active": true, "has_import": true, "comparison": "edit",
        "parts": [{"index": 0, "id": "stable:0", "name": "Triangle", "included": true}]
    });
    assert!(
        ui.actions_from_part_checkbox(0, "Include")?
            .iter()
            .any(|action| matches!(action,
                UiAction::CdmwCommand { command: "replacement_include", arguments, .. }
                if arguments["part_ids"] == json!(["stable:0"]) && arguments["included"] == false
            ))
    );
    assert!(ui.application.cdmw_hidden_parts.is_empty());
    ui.application.cdmw_hidden_parts.insert(0);
    assert!(
        ui.actions_from_click("Output Preview")?
            .iter()
            .any(|action| matches!(action,
                UiAction::CdmwCommand { command: "replacement_compare", arguments, .. }
                if arguments["mode"] == "output"
            ))
    );
    ui.application.cdmw_state["replacement"]["comparison"] = json!("output");
    ui.frame(Vec::new());
    assert!(ui.application.cdmw_visible_submeshes().is_none());
    assert!(ui.actions_from_part_checkbox(0, "Include")?.is_empty());
    assert!(ui.application.cdmw_hidden_parts.contains(&0));
    Ok(())
}

#[test]
fn integrated_replacement_mapping_defaults_to_original_materials() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["replacement"] = json!({
        "available": true, "active": false, "comparison": "edit",
        "parts": [{"index": 0, "id": "stable:0", "name": "Triangle", "included": true}],
        "pending": {"token": "one", "source": "off-origin.obj",
            "targets": [{"id": "stable:0", "name": "Triangle"}],
            "sources": [{"name": "Imported", "target": "stable:0"}]}
    });
    assert!(ui.actions_from_click("Apply Replacement")?.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
        if arguments["targets"] == json!(["stable:0"]) && arguments["materials"] == "original"
    )));
    assert!(
        ui.actions_from_click("Cancel Import")?
            .iter()
            .any(|action| matches!(
                action,
                UiAction::CdmwCommand {
                    command: "replacement_cancel",
                    ..
                }
            ))
    );
    Ok(())
}

const REPLACEMENT_MISSING_MATERIALS_WARNING: &str = "This model's own materials or textures are missing, so only Keep Original Materials is available. The game's textures will be drawn on this model's UVs and will look mixed up unless its UVs match the original layout. Put the model's MTL and textures next to it, then import again.";
const REPLACEMENT_OWN_TEXTURES_HINT: &str = "This model has its own textures. Keep Original Materials draws the game's textures on its UVs instead, which only lines up if its UVs match the original layout. Choose Imported Materials & Textures to use its own.";

fn replacement_pending_with_materials(materials: serde_json::Value) -> serde_json::Value {
    json!({
        "available": true, "active": false, "comparison": "edit",
        "parts": [{"index": 0, "id": "stable:0", "name": "Triangle", "included": true}],
        "pending": {"token": "materials", "source": "helm.obj",
            "targets": [{"id": "stable:0", "name": "Triangle"}],
            "sources": [{"name": "Helm", "target": "stable:0"}],
            "materials": materials}
    })
}

#[test]
fn integrated_replacement_mapping_warns_when_imported_materials_are_missing() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["replacement"] = replacement_pending_with_materials(json!({
        "error": "Missing imported material library: C:/models/helm.mtl", "textures": 0,
    }));
    ui.open_tab(CdmwInspectorTab::Import);
    ui.reveal(REPLACEMENT_MISSING_MATERIALS_WARNING)?;
    // The disabled imported choice cannot be picked; Apply stays geometry-only.
    ui.click("Imported Materials & Textures")?;
    assert!(
        ui.actions_from_click("Apply Replacement")?
            .iter()
            .any(|action| matches!(action,
                UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                if arguments["materials"] == "original"
            ))
    );
    assert!(ui.label_rect(REPLACEMENT_OWN_TEXTURES_HINT).is_none());
    Ok(())
}

#[test]
fn integrated_replacement_mapping_points_out_the_models_own_textures() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["replacement"] = replacement_pending_with_materials(json!({
        "error": "", "textures": 2,
    }));
    ui.open_tab(CdmwInspectorTab::Import);
    ui.reveal(REPLACEMENT_OWN_TEXTURES_HINT)?;
    assert!(
        ui.label_rect(REPLACEMENT_MISSING_MATERIALS_WARNING)
            .is_none()
    );
    ui.click("Imported Materials & Textures")?;
    assert!(ui.label_rect(REPLACEMENT_OWN_TEXTURES_HINT).is_none());
    assert!(
        ui.actions_from_click("Apply Replacement")?
            .iter()
            .any(|action| matches!(action,
                UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                if arguments["materials"] == "imported"
            ))
    );
    Ok(())
}

#[test]
fn integrated_replacement_mapping_defaults_to_existing_and_warns_on_baked_preview() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    let baked_warn = "Baked Blender preview textures cannot reproduce crimson layers or in-game dyeing. Choose Existing Game Materials to keep native shaders and dye masks.";
    ui.application.cdmw_state["replacement"] = replacement_pending_with_materials(json!({
        "error": "",
        "textures": 1,
        "default_mode": "existing",
        "can_apply_existing": true,
        "has_existing_provenance": true,
        "has_foreign_provenance": true,
        "has_baked_preview": true,
        "baked_preview_warning": baked_warn,
        "existing_parts": [{
            "source_index": 0,
            "label": "donor · CD_Donor_Vest",
            "wrapper_name": "CD_Donor_Vest",
            "sidecar_path": "character/modelproperty/1_pc/phm_00/arm/donor.pac_xml",
            "shader": "SkinnedMeshStandard_Ver2",
            "custom_selected": true,
            "auto_detected": false,
            "dye_status": "dyeable",
            "dye_message": "Layered shader carries dye mask wiring.",
        }],
    }));
    ui.reveal("Apply Replacement")?;
    assert!(ui.label_rect(baked_warn).is_none());
    let apply_existing = ui.actions_from_click("Apply Replacement")?;
    assert!(
        apply_existing.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
            if arguments["materials"] == "existing"
        )),
        "Expected Existing Game Materials default apply, got {apply_existing:?}"
    );

    assert!(
        ui.actions_from_click("Select Existing Material...")?.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_pick_existing_material", arguments, .. }
            if arguments["token"] == "materials" && arguments.get("source_index").is_none()
        ))
    );
    assert!(
        ui.actions_from_click("Select Material...")?.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_pick_existing_material", arguments, .. }
            if arguments["token"] == "materials" && arguments["source_index"] == 0
        ))
    );
    assert!(
        ui.actions_from_click("Reset")?.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_clear_existing_material", arguments, .. }
            if arguments["token"] == "materials" && arguments["source_index"] == 0
        ))
    );

    ui.click("Imported Materials & Textures")?;
    ui.reveal(baked_warn)?;
    Ok(())
}

#[test]
fn integrated_replacement_existing_warns_and_blocks_conflicting_donors_on_one_target() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    let mut state = replacement_pending_with_materials(json!({
        "error": "",
        "textures": 0,
        "default_mode": "existing",
        "can_apply_existing": true,
        "has_existing_provenance": true,
        "has_foreign_provenance": true,
        "existing_parts": [
            {
                "source_index": 0,
                "label": "armor_a · CD_Mat_A",
                "wrapper_name": "CD_Mat_A",
                "sidecar_path": "character/modelproperty/1_pc/phm_00/arm/a.pac_xml",
                "shader": "SkinnedMeshStandard_Ver2",
                "custom_selected": false,
                "auto_detected": true,
                "dye_status": "dyeable",
                "dye_message": "Layered",
            },
            {
                "source_index": 1,
                "label": "armor_b · CD_Mat_B",
                "wrapper_name": "CD_Mat_B",
                "sidecar_path": "character/modelproperty/1_pc/phm_00/arm/b.pac_xml",
                "shader": "SkinnedMeshStandard_Ver2",
                "custom_selected": false,
                "auto_detected": true,
                "dye_status": "dyeable",
                "dye_message": "Layered",
            },
        ],
    }));
    state["parts"] = json!([
        {"index": 0, "id": "stable:0", "name": "Body", "included": true},
    ]);
    state["pending"]["targets"] = json!([{"id": "stable:0", "name": "Body"}]);
    state["pending"]["sources"] = json!([
        {"name": "Vest", "target": "stable:0"},
        {"name": "Pauldron", "target": "stable:0"},
    ]);
    ui.application.cdmw_state["replacement"] = state;
    ui.open_tab(CdmwInspectorTab::Import);
    let conflict = "Body has multiple imported parts with different Existing Game Materials. Each game part holds one shader; map them to separate parts or select one shared material.";
    ui.reveal(conflict)?;
    assert!(ui.actions_from_click("Apply Replacement")?.is_empty());

    // Two distinct part IDs can still refer to the same XML wrapper.
    let pending = &mut ui.application.cdmw_state["replacement"]["pending"];
    pending["token"] = json!("shared-slot");
    pending["targets"] =
        json!([{"id": "stable:0", "name": "Body"}, {"id": "stable:1", "name": "Trim"}]);
    pending["sources"][1]["target"] = json!("stable:1");
    pending["materials"]["target_slots"] = json!({"stable:0": "body", "stable:1": "body"});
    ui.settle_layout();
    ui.reveal(conflict)?;
    assert!(ui.actions_from_click("Apply Replacement")?.is_empty());
    ui.application.cdmw_state["replacement"]["pending"]["materials"]["target_slots"]["stable:1"] =
        json!("trim");
    ui.settle_layout();
    assert!(
        ui.actions_from_click("Apply Replacement")?
            .iter()
            .any(|action| matches!(action,
                UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                    if arguments["targets"] == json!(["stable:0", "stable:1"])
            ))
    );
    Ok(())
}

#[test]
fn integrated_replacement_mapping_warns_about_helper_material_targets() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    // A helmet's `_inside` wrapper keeps the game's material (a user report
    // reached Apply and got only "no proven target binding").
    let warning = "Helm_inside is a helper material for the inside of the model and cannot take imported textures. Map Visor to a main part, join it with one before exporting, or choose Keep Original Materials.";
    let mut state = replacement_pending_with_materials(json!({
        "error": "", "textures": 1, "helper_targets": ["stable:1"],
    }));
    state["parts"] = json!([
        {"index": 0, "id": "stable:0", "name": "Helm", "included": true},
        {"index": 1, "id": "stable:1", "name": "Helm_inside", "included": true},
    ]);
    state["pending"]["targets"] =
        json!([{"id": "stable:0", "name": "Helm"}, {"id": "stable:1", "name": "Helm_inside"}]);
    state["pending"]["sources"] =
        json!([{"name": "Shell", "target": "stable:0"}, {"name": "Visor", "target": "stable:1"}]);
    ui.application.cdmw_state["replacement"] = state;
    ui.settle_layout();
    // Keep Original Materials leaves the helper wrapper as it is: no warning.
    assert!(ui.label_rect(warning).is_none());
    ui.click("Imported Materials & Textures")?;
    ui.reveal(warning)?;
    Ok(())
}

#[test]
fn integrated_replacement_mapping_warns_about_targets_without_textures() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    // Helmet 0468's `mold` is drawn by a material with no texture at all; a
    // valid import mapped there reached Apply and got only "no proven target
    // binding".
    let warning = "mold has no textures in the game's material, so it cannot take imported textures. Map Visor to another part, join it with one before exporting, or choose Keep Original Materials.";
    let mut state = replacement_pending_with_materials(json!({
        "error": "", "textures": 1, "helper_targets": [], "untextured_targets": ["stable:1"],
    }));
    state["parts"] = json!([
        {"index": 0, "id": "stable:0", "name": "Helm", "included": true},
        {"index": 1, "id": "stable:1", "name": "mold", "included": true},
    ]);
    state["pending"]["targets"] =
        json!([{"id": "stable:0", "name": "Helm"}, {"id": "stable:1", "name": "mold"}]);
    state["pending"]["sources"] =
        json!([{"name": "Visor", "material": "VisorMat", "target": "stable:1"}]);
    ui.application.cdmw_state["replacement"] = state;
    ui.settle_layout();
    // Keep Original Materials leaves the part's material as it is: no warning.
    assert!(ui.label_rect(warning).is_none());
    ui.click("Imported Materials & Textures")?;
    ui.reveal(warning)?;
    // A textured part replaced in the same import lends its texture format: Apply accepts that.
    ui.application.cdmw_state["replacement"]["pending"]["sources"] = json!([
        {"name": "Shell", "material": "HelmMat", "target": "stable:0"},
        {"name": "Visor", "material": "VisorMat", "target": "stable:1"},
    ]);
    ui.settle_layout();
    assert!(ui.reveal(warning).is_err());
    Ok(())
}

#[test]
fn integrated_replacement_mapping_skips_helper_warning_when_material_also_reaches_main_part()
-> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    // Apply only refuses a helper-mapped part whose material has no main
    // target; Visor shares Shell's material, so Apply accepts it.
    let warning = "Helm_inside is a helper material for the inside of the model and cannot take imported textures. Map Visor to a main part, join it with one before exporting, or choose Keep Original Materials.";
    let mut state = replacement_pending_with_materials(json!({
        "error": "", "textures": 1, "helper_targets": ["stable:1"],
    }));
    state["parts"] = json!([
        {"index": 0, "id": "stable:0", "name": "Helm", "included": true},
        {"index": 1, "id": "stable:1", "name": "Helm_inside", "included": true},
    ]);
    state["pending"]["targets"] =
        json!([{"id": "stable:0", "name": "Helm"}, {"id": "stable:1", "name": "Helm_inside"}]);
    state["pending"]["sources"] = json!([
        {"name": "Shell", "material": "HelmMat", "target": "stable:0"},
        {"name": "Visor", "material": "helmmat", "target": "stable:1"},
    ]);
    ui.application.cdmw_state["replacement"] = state;
    ui.settle_layout();
    ui.click("Imported Materials & Textures")?;
    ui.settle_layout();
    assert!(ui.reveal(warning).is_err());
    // A material of its own has nowhere to go, so the warning comes back.
    ui.application.cdmw_state["replacement"]["pending"]["sources"][1]["material"] =
        json!("VisorMat");
    ui.settle_layout();
    ui.reveal(warning)?;
    Ok(())
}
const REPLACEMENT_SURFACE_HINT: &str = "Roughness and Metallic start from the imported model's own maps or values, or from the game part's surface. Move one to set a single surface for the whole import.";

#[test]
fn integrated_replacement_plain_pbr_follows_mapped_materials() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["replacement"] = replacement_pending_with_materials(json!({
        "error": "", "textures": 3,
        "surface": {"roughness": 0.3, "metallic": 0.85, "reason": "",
                    "plain_pbr_sources": [true], "plain_pbr_targets": ["stable:0"]},
    }));
    ui.settle_layout();
    assert!(ui.label_rect("Plain PBR materials").is_none());
    ui.click("Imported Materials & Textures")?;
    for enabled in [true, false] {
        if !enabled {
            ui.click("Plain PBR materials")?;
        }
        let apply = ui.actions_from_click("Apply Replacement")?;
        assert!(apply.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                if arguments["plain_pbr"] == json!(enabled) && arguments.get("roughness").is_none()
        )), "{apply:?}");
    }
    ui.click("Keep Original Materials")?;
    assert!(ui.actions_from_click("Apply Replacement")?.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
            if arguments.get("plain_pbr").is_none()
    )));
    Ok(())
}

#[test]
fn integrated_replacement_imported_materials_send_roughness_and_metallic() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["replacement"] = replacement_pending_with_materials(json!({
        "error": "", "textures": 1,
        "surface": {"roughness": 0.62, "metallic": 0.22, "reason": ""},
    }));
    ui.settle_layout();
    // Only Imported Materials & Textures owns the surface of the import.
    assert!(ui.label_rect("Roughness").is_none());
    ui.click("Imported Materials & Textures")?;
    ui.reveal(REPLACEMENT_SURFACE_HINT)?;
    // Untouched sliders send nothing: Apply keeps the import's own maps, or the
    // game part's surface, instead of flattening them to their mean.
    let untouched = ui.actions_from_click("Apply Replacement")?;
    assert!(
        untouched.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                if arguments["materials"] == "imported" && arguments.get("roughness").is_none()
                    && arguments.get("metallic").is_none()
        )),
        "{untouched:?}"
    );
    // A moved slider sends both as one surface; they start where Apply's default is.
    ui.type_number_in_row("Metallic", 22.0, "40")?;
    let apply = ui.actions_from_click("Apply Replacement")?;
    assert!(
        apply.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                if arguments["materials"] == "imported"
                    && arguments["roughness"] == json!(0.62)
                    && arguments["metallic"] == json!(0.4)
        )),
        "{apply:?}"
    );
    ui.click("Keep Original Materials")?;
    let original = ui.actions_from_click("Apply Replacement")?;
    assert!(
        original.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                if arguments["materials"] == "original" && arguments.get("roughness").is_none()
        )),
        "{original:?}"
    );
    Ok(())
}

#[test]
fn integrated_replacement_surface_warns_when_one_texture_is_both_maps() -> TestResult {
    // Blender's OBJ export of a DD2 helm named its mask for map_Pr and map_Pm,
    // so both sliders started from the mask's red channel: a dark mirror.
    let warning = "Iron_mat uses the same texture for roughness and metallic, so both start from its red channel. That is usually a packed or mask texture; set Roughness and Metallic yourself before applying.";
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["replacement"] = replacement_pending_with_materials(json!({
        "error": "", "textures": 1,
        "surface": {"roughness": 0.26, "metallic": 0.26, "reason": "", "shared_maps": ["Iron_mat"]},
    }));
    ui.settle_layout();
    assert!(ui.label_rect(warning).is_none());
    ui.click("Imported Materials & Textures")?;
    ui.reveal(warning)?;
    ui.application.cdmw_state["replacement"]["pending"]["materials"]["surface"]["shared_maps"] =
        json!([]);
    ui.settle_layout();
    assert!(ui.reveal(warning).is_err());
    Ok(())
}

#[test]
fn integrated_replacement_surface_is_disabled_for_unsupported_materials() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["replacement"] = replacement_pending_with_materials(json!({
        "error": "", "textures": 1,
        "surface": {"roughness": 0.5, "metallic": 0.5,
            "reason": "Roughness and Metallic need a Ver2 equipment material, which this item does not use."},
    }));
    ui.click("Imported Materials & Textures")?;
    ui.reveal("Roughness")?;
    assert!(ui.label_rect(REPLACEMENT_SURFACE_HINT).is_none());
    let apply = ui.actions_from_click("Apply Replacement")?;
    assert!(
        apply.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                if arguments["materials"] == "imported" && arguments.get("roughness").is_none()
        )),
        "{apply:?}"
    );
    Ok(())
}

#[test]
fn integrated_replacement_surface_skips_only_the_parts_whose_shader_keeps_its_own() -> TestResult {
    // A whole-wyvern import includes the eye (SkinnedMeshEye), which greyed the
    // sliders out for the body too. They now apply to the body and name the eye.
    let note =
        "Roughness and Metallic do not apply to Eye, whose material shader keeps its own surface.";
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    let mut state = replacement_pending_with_materials(json!({
        "error": "", "textures": 1,
        "surface": {"roughness": 0.47, "metallic": 0.22, "reason": "", "unsupported": ["stable:1"]},
    }));
    state["parts"] = json!([
        {"index": 0, "id": "stable:0", "name": "Body", "included": true},
        {"index": 1, "id": "stable:1", "name": "Eye", "included": true},
    ]);
    state["pending"]["targets"] =
        json!([{"id": "stable:0", "name": "Body"}, {"id": "stable:1", "name": "Eye"}]);
    state["pending"]["sources"] =
        json!([{"name": "Wyvern", "target": "stable:0"}, {"name": "Eyes", "target": "stable:1"}]);
    ui.application.cdmw_state["replacement"] = state.clone();
    ui.settle_layout();
    ui.click("Imported Materials & Textures")?;
    ui.reveal(REPLACEMENT_SURFACE_HINT)?;
    ui.reveal(note)?;
    ui.type_number_in_row("Roughness", 47.0, "60")?;
    let apply = ui.actions_from_click("Apply Replacement")?;
    assert!(
        apply.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                if arguments["roughness"] == json!(0.6) && arguments["metallic"] == json!(0.22)
        )),
        "{apply:?}"
    );

    // Mapped only onto the eye, there is nothing for the sliders to set.
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    state["pending"]["sources"] = json!([{"name": "Eyes", "target": "stable:1"}]);
    ui.application.cdmw_state["replacement"] = state;
    ui.settle_layout();
    ui.click("Imported Materials & Textures")?;
    ui.reveal("Roughness")?;
    assert!(ui.label_rect(REPLACEMENT_SURFACE_HINT).is_none());
    assert!(ui.label_rect(note).is_none());
    Ok(())
}

#[test]
fn integrated_replacement_eighteen_existing_materials_survive_retry() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 980.0),
    );
    let mut parts = Vec::new();
    let mut sources = Vec::new();
    let mut materials = Vec::new();
    let mut expected = Vec::new();
    for index in 0..18 {
        let id = format!("chest:{index}");
        let name = format!("CD_PHW_00_Armor_00_0010_{index:02}");
        parts.push(
            json!({"index": index, "id": id, "name": name, "included": true, "cloth": index == 1}),
        );
        sources.push(json!({"name": name, "target": id}));
        materials.push(json!({
            "source_index": index, "wrapper_name": name, "sidecar_path": "chest.pac_xml",
            "label": format!("chest · {name}"), "auto_detected": true, "dye_status": "dyeable"
        }));
        expected.push(id);
    }
    let mut state = ui.application.cdmw_state.clone();
    state["replacement"] = json!({
        "available": true, "active": false, "comparison": "edit", "parts": parts,
        "pending": {"token": "first", "mapping_id": "first", "source": "chest.obj",
            "targets": parts, "sources": sources,
            "materials": {"can_apply_existing": true, "existing_parts": materials}}
    });
    ui.application
        .install_validated_cdmw_state(state.clone(), None)?;
    ui.settle_layout();
    ui.click("Transfer original cloth bindings")?;
    ui.click("Existing Game Materials")?;
    state["replacement"]["pending"]["token"] = json!("retry");
    ui.application.install_validated_cdmw_state(state, None)?;
    ui.settle_layout();
    let actions = ui.actions_from_click("Apply Replacement")?;
    assert!(
        actions.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                if arguments["targets"] == json!(expected) && arguments["token"] == "retry"
                    && arguments["materials"] == "existing" && arguments["preserve_cloth"] == true
        )),
        "{actions:?}"
    );
    Ok(())
}

#[test]
fn integrated_replacement_swaps_targets_and_keeps_settings_on_retry() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 980.0),
    );
    let parts = json!([
        {"index": 0, "id": "a", "name": "Plate", "included": true},
        {"index": 1, "id": "b", "name": "Trim", "included": true, "cloth": true}
    ]);
    ui.application.cdmw_state["replacement"] = json!({
        "available": true, "active": false, "comparison": "edit", "parts": parts,
        "pending": {"token": "first", "mapping_id": "first", "source": "chest.obj",
            "targets": parts, "sources": [
                {"name": "Skirt", "target": "a"}, {"name": "Armour", "target": "b"}
            ], "materials": {"error": "", "textures": 1}}
    });
    ui.settle_layout();
    let initial = ui.actions_from_click("Apply Replacement")?;
    assert!(initial.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
            if arguments["targets"] == json!(["a", "b"]) && arguments.get("preserve_cloth").is_none()
    )));
    ui.click("Plate")?;
    ui.click("[Cloth] Trim")?;
    ui.click("Transfer original cloth bindings")?;
    ui.click("Imported Materials & Textures")?;
    ui.application.cdmw_state["replacement"]["pending"]["token"] = json!("retry");
    let retry = ui.actions_from_click("Apply Replacement")?;
    assert!(
        retry.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                if arguments["targets"] == json!(["b", "a"]) && arguments["token"] == "retry"
                    && arguments["materials"] == "imported" && arguments["preserve_cloth"] == true
        )),
        "{retry:?}"
    );

    ui.click("Keep Original Materials")?;
    ui.click("Swap assigned targets")?;
    ui.click("[Cloth] Trim")?;
    ui.click("Plate")?;
    let merge = ui.actions_from_click("Apply Replacement")?;
    assert!(merge.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
            if arguments["targets"] == json!(["a", "a"]) && arguments.get("preserve_cloth").is_none()
    )), "{merge:?}");
    ui.application.cdmw_state["replacement"]["pending"]["mapping_id"] = json!("new");
    let fresh = ui.actions_from_click("Apply Replacement")?;
    assert!(fresh.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
            if arguments["targets"] == json!(["a", "b"]) && arguments.get("preserve_cloth").is_none()
    )));
    Ok(())
}

#[test]
fn integrated_replacement_mapping_explains_scope_and_part_destinations() -> TestResult {
    for entire_mesh in [true, false] {
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
            two_part_application()?,
            egui::vec2(1440.0, 980.0),
        );
        let parts = json!([
            {"index": 0, "id": "stable:0", "name": "Outer helmet", "included": true},
            {"index": 1, "id": "stable:1", "name": "Inner helmet", "included": true}
        ]);
        let targets = if entire_mesh {
            parts.clone()
        } else {
            json!([parts[0].clone()])
        };
        ui.application.cdmw_state["replacement"] = json!({
            "available": true, "active": false, "comparison": "edit", "parts": parts,
            "pending": {"token": "scope", "source": "helmet.glb", "targets": targets,
                "sources": [{"name": "Imported helmet", "target": "stable:0"}]}
        });
        let (title, explanation) = if entire_mesh {
            (
                "Replacing entire mesh",
                "Map each imported part below. Original parts without a replacement will be excluded.",
            )
        } else {
            (
                "Replacing selected parts",
                "Map each imported part below. Unmapped selected parts are excluded; other original parts stay unchanged.",
            )
        };
        ui.open_tab(CdmwInspectorTab::Import);
        ui.reveal(title)?;
        ui.reveal(explanation)?;
        ui.reveal("Imported part")?;
        ui.reveal("Replaces game part")?;
        let actions = ui.actions_from_click("Apply Replacement")?;
        assert!(actions.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                if arguments["targets"] == json!(["stable:0"])
                    && arguments["materials"] == "original"
        )));
    }
    Ok(())
}

#[test]
fn integrated_replacement_long_names_keep_controls_clickable() -> TestResult {
    for (size, font, density) in [
        (egui::vec2(1440.0, 980.0), 11.0, "normal"),
        (egui::vec2(1000.0, 720.0), 18.0, "comfortable"),
    ] {
        let names = [
            "CD_PHW_00_Head_Base_Youth_0010",
            "CD_PHW_00_Head_Youth_0010_Eyecover",
        ];
        let mut application = two_part_application()?;
        for (part, name) in Arc::make_mut(application.document.as_mut().ok_or("document")?).lods[0]
            .submeshes
            .iter_mut()
            .zip(names)
        {
            part.name = name.to_owned();
        }
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(application, size);
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size": font, "density": density}));
        ui.application.cdmw_state["replacement"] = json!({
            "available": true, "active": false, "comparison": "edit", "experimental": true,
            "parts": [
                {"index": 0, "id": "stable:0", "name": names[0], "included": true},
                {"index": 1, "id": "stable:1", "name": names[1], "included": true}
            ],
            "pending": {"token": "long-names", "source": "test.obj",
                "targets": [{"id": "stable:0", "name": names[0]}, {"id": "stable:1", "name": names[1]}],
                "sources": [{"name": names[0], "target": "stable:0"}, {"name": names[1], "target": "stable:1"}]}
        });
        ui.settle_layout();
        for (label, expected) in [
            ("All", vec![0, 1]),
            ("None", vec![]),
            ("Invert", vec![0, 1]),
        ] {
            ui.open_parts_menu()?;
            let actions = ui.actions_from_click(label)?;
            assert!(
                actions.iter().any(|action| matches!(action,
                    UiAction::SetPartSelection(indices) if indices == &expected
                )),
                "{label} ignored its painted position at {size:?}, {font}: {actions:?}"
            );
        }
        ui.open_tab(CdmwInspectorTab::Import);
        let material_id = egui::Id::new(("replacement_materials", "long-names"));
        for (label, expected) in [
            ("Imported Materials & Textures", true),
            ("Keep Original Materials", false),
        ] {
            ui.click(label)?;
            assert_eq!(
                ui.application
                    .egui_context
                    .data_mut(|data| data.get_temp::<bool>(material_id)),
                Some(expected),
                "{label} ignored its painted position at {size:?}, {font}"
            );
        }
        let actions = ui.actions_from_click("Apply Replacement")?;
        assert!(
            actions.iter().any(|action| matches!(action,
                UiAction::CdmwCommand { command: "replacement_apply", arguments, .. }
                    if arguments["targets"] == json!(["stable:0", "stable:1"])
                        && arguments["materials"] == "original"
            )),
            "Apply Replacement ignored its painted position at {size:?}, {font}: {actions:?}"
        );
        assert!(has_host_command(
            &ui.actions_from_click("Cancel Import")?,
            "replacement_cancel"
        ));
    }
    Ok(())
}

#[test]
fn integrated_refit_selects_loaded_garments_before_they_are_bound() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["morph_refit"] = json!({
        "profile_id": "body", "driver_submesh_indices": [0],
        "refit": {"garment_submesh_indices": []},
    });
    ui.click("Morph & Refit")?;
    ui.click("Setup")?;
    assert!(ui.label_rect("Use loaded mesh as body").is_none());
    assert!(ui.reveal("1 of 2 Parts").is_ok());
    ui.click("Setup")?;
    ui.click("Setup")?;
    ui.click("Select garments")?;
    assert_eq!(ui.application.selected_part_indices(), vec![1]);
    assert!(has_host_command(
        &ui.actions_from_click("Bind selected garments")?,
        "refit_bind",
    ));
    ui.click("Select body")?;
    assert_eq!(ui.application.selected_part_indices(), vec![0]);
    assert!(!has_host_command(
        &ui.actions_from_click("Bind selected garments")?,
        "refit_bind",
    ));
    Ok(())
}

#[test]
fn integrated_refit_offers_loading_when_only_the_body_is_present() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["morph_refit"] = json!({
        "profile_id": "body", "driver_submesh_indices": [0],
        "refit": {"garment_submesh_indices": []},
    });
    ui.click("Morph & Refit")?;
    ui.click("Setup")?;
    assert!(ui.actions_from_click("Select garments")?.is_empty());
    assert!(ui.actions_from_click("Load garments...")?.iter().any(
        |action| matches!(action, UiAction::ChooseCdmwRefitMesh { role } if *role == "armor")
    ));
    ui.application.cdmw_state["morph_refit"]["unbaked"] = json!(true);
    ui.frame(Vec::new());
    assert!(ui.actions_from_click("Load garments...")?.is_empty());
    Ok(())
}

#[test]
fn integrated_refit_unassigned_body_does_not_select_every_part_or_show_inert_settings() -> TestResult
{
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["morph_refit"] = json!({
        "profile_id": "existing", "driver_submesh_indices": [],
        "refit": {"garment_submesh_indices": []},
    });
    ui.application.cdmw_state["archive_refit_assets"] = json!([
        {"path": "body.pac", "role": "loaded", "part_indices": [0]},
        {"path": "coat.pac", "role": "armor", "part_indices": [1]},
    ]);
    ui.click("Morph & Refit")?;
    ui.click("Setup")?;
    let selection = ui.application.selected_part_indices();
    ui.click("Select garments")?;
    assert_eq!(ui.application.selected_part_indices(), selection);
    assert!(ui.label_rect("Refit enabled").is_none());
    ui.reveal("Assign a body in step 1 first.")?;
    ui.click("Setup")?;
    ui.click("Use loaded parts")?;
    let garments_header = ui.reveal("2 · Garments")?;
    let body_name = ui
        .label_rect_where("body.pac", |rect| rect.bottom() < garments_header.top())
        .ok_or("missing body asset")?;
    let button = ui
        .label_rect_where("Set as body", |rect| {
            rect.top() >= body_name.bottom() && rect.top() - body_name.bottom() < 32.0
        })
        .ok_or("missing body asset assignment")?;
    ui.click_at(button.center());
    assert!(ui.last_actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand {command: "refit_set_driver", arguments, ..}
        if arguments.get("submesh_indices") == Some(&json!([0]))
    )));
    Ok(())
}

#[test]
fn integrated_archive_refit_free_edit_is_blocked_before_the_folder_picker() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["archive_refit_assets"] = json!([
        {"path": "body.pac", "role": "loaded", "part_indices": [0]},
        {"path": "coat.pac", "role": "armor", "part_indices": [1]},
    ]);
    ui.open_menu(CdmwTopMenu::Output);
    assert!(
        !ui.actions_from_click("Free Edit")?
            .iter()
            .any(|action| matches!(action, UiAction::ChooseCdmwFreeEdit))
    );
    // A direct action route also returns before opening a native folder dialog.
    ui.application.choose_cdmw_free_edit();
    assert!(ui.application.status.contains("Archive Refit"));
    ui.open_tab(CdmwInspectorTab::Layers);
    ui.reveal("Archive Refit · fixed geometry")?;
    assert!(ui.actions_from_click("Copy Selection")?.is_empty());
    Ok(())
}

#[test]
fn integrated_refit_create_body_slider_selects_the_driver_and_opens_the_creator() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.cdmw_state["morph_refit"] = json!({
        "profile_id": "body", "driver_submesh_indices": [0], "definitions": [],
        "refit": {"garment_submesh_indices": [1]},
    });
    ui.application
        .handle_actions(vec![UiAction::SetPartSelection(vec![1])]);
    ui.click("Morph & Refit")?;
    ui.click("Shape")?;
    // Let the wheel scroll that brings the button into view come to rest, so
    // only the creator's own reveal moves the rail afterwards.
    ui.reveal("Create body slider")?;
    ui.settle_layout();
    ui.click("Create body slider")?;
    assert_eq!(ui.application.selected_part_indices(), vec![0]);
    assert!(
        ui.label_rect("Slider label").is_some(),
        "The creator must scroll into view without manual navigation"
    );
    Ok(())
}

#[test]
fn integrated_refit_apply_never_broadens_an_empty_selection_to_all_garments() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 980.0),
    );
    ui.application.cdmw_state["morph_refit"] = json!({
        "profile_id": "owned-profile",
        "state_revision": 7,
        "available_profiles": [["owned-profile", "Owned Profile"]],
        "values": [],
        "driver_submesh_indices": [0],
        "refit": {
            "driver_submesh_indices": [0],
            "garment_submesh_indices": [0],
            "garment_settings": []
        }
    });
    ui.click("Morph & Refit")?;
    ui.click_morph_tab("Fit")?;
    ui.refit_scope(false)?;

    ui.last_actions.clear();
    ui.click("Apply to Selected Garments")?;
    assert!(
        !has_host_command(&ui.last_actions, "refit_configure"),
        "an empty selection must not silently target every bound garment"
    );

    ui.refit_scope(true)?;
    ui.type_number_in_row("Clearance %", 0.0, "0.5")?;
    let all = ui.actions_from_click("Apply to All Bound Garments")?;
    assert!(all.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "refit_configure",
            arguments,
            ..
        } if arguments == &json!({"submesh_indices": [0], "clearance_percent": 0.5})
    )));
    Ok(())
}

#[test]
fn integrated_morph_header_has_a_collapse_arrow_and_remembers_its_sections() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1440.0, 1000.0));
    let title = ui.reveal("Morph & Refit")?;
    let arrow = ui
        .output
        .shapes
        .iter()
        .find_map(|clipped| {
            let egui::Shape::Path(path) = &clipped.shape else {
                return None;
            };
            let bounds = Rect::from_points(&path.points);
            (path.closed
                && path.points.len() == 3
                && bounds.right() < title.left()
                && title.left() - bounds.right() < 20.0
                && (bounds.center().y - title.center().y).abs() < title.height() * 0.5)
                .then_some(bounds)
        })
        .ok_or("Morph & Refit collapse arrow")?;
    ui.click_at(arrow.center());
    ui.settle_layout();
    assert_eq!(
        ui.application.cdmw_rail_page,
        Some(CdmwRailPage::MorphRefit)
    );
    ui.open_morph_creator(false)?;
    ui.application.cdmw_morph_definition_label = "My slider".into();
    ui.click_tool_button("Morph & Refit")?;
    assert_eq!(ui.application.cdmw_rail_page, None);
    assert!(ui.label_rect("Back to sliders").is_none());
    ui.click_tool_button("Morph & Refit")?;
    ui.reveal("Mirror")?;
    assert_eq!(ui.application.cdmw_morph_definition_label, "My slider");
    assert!(ui.application.cdmw_orbit_mode);
    Ok(())
}

#[test]
fn integrated_morph_slider_definition_stays_inside_each_panel() -> TestResult {
    for (presentation, size, font) in [
        ("expanded", egui::vec2(1000.0, 650.0), 18.0),
        ("pinned", egui::vec2(1000.0, 650.0), 18.0),
        ("floating", egui::vec2(1440.0, 1400.0), 18.0),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw(triangle_application()?, size);
        ui.application
            .apply_cdmw_theme_payload(&json!({"font_point_size":font,"density":"comfortable"}));
        ui.settle_layout();
        if presentation == "expanded" {
            ui.click_tool_button("Morph & Refit")?;
        } else {
            ui.click_sidebar("Collapse Tools")?;
            ui.click_sidebar("Morph & Refit")?;
            if presentation == "pinned" {
                ui.click_sidebar("Pin Morph & Refit settings")?;
            }
        }
        ui.open_morph_creator(false)?;
        for label in [
            "Profile name",
            "Slider label",
            "Rule",
            "Axis",
            "100% strength",
            "Feather rings",
            "Falloff",
            "Mirror",
            "Add Slider",
        ] {
            let text = if presentation == "floating" {
                ui.reveal_in_tool_window("Morph & Refit", label)?
            } else {
                ui.reveal(label)?
            };
            let right = if presentation == "floating" {
                ui.tool_window_rect("Morph & Refit")?.right()
            } else {
                ui.application.viewport_rect.ok_or("viewport")?.left()
            };
            assert!(
                text.right() <= right,
                "{presentation}: {label} spills into the viewport"
            );
            for clipped in &ui.output.shapes {
                if let egui::Shape::Text(text) = &clipped.shape {
                    let rect = text.visual_bounding_rect();
                    if clipped.clip_rect.width() > 100.0
                        && clipped.clip_rect.right() <= right + 5.0
                        && rect.intersects(clipped.clip_rect)
                    {
                        assert!(
                            rect.right() <= clipped.clip_rect.right() + 1.0,
                            "{presentation}: {:?} is horizontally clipped: {rect:?} vs {:?}",
                            text.galley.job.text,
                            clipped.clip_rect
                        );
                    }
                }
            }
        }
        ui.click("Volume")?;
        let menu = ui.label_rect("Volume").ok_or("open Rule menu")?.center();
        ui.frame(vec![Event::PointerMoved(menu), wheel_event(-250.0)]);
        ui.settle_layout();
        ui.click("Twist")?;
        ui.reveal("100% rotation (degrees)")?;
        assert_eq!(ui.application.cdmw_morph_rule, "twist");
    }
    Ok(())
}

#[test]
fn integrated_morph_refit_controls_all_dispatch_typed_host_commands() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 2_000.0),
    );
    ui.application.cdmw_state["morph_refit"] = json!({
        "profile_id": "profile-1",
        "preset_id": "preset-1",
        "state_revision": 7,
        "available_profiles": [
            ["profile-1", "Profile One"],
            ["profile-2", "Profile Two"]
        ],
        "available_presets": [
            ["preset-1", "Preset One"],
            ["preset-2", "Preset Two"]
        ],
        "definitions": [{
            "definition_id": "morph-a",
            "label": "Waist Width",
            "category": "Body",
            "min_percent": -25.0,
            "max_percent": 75.0,
            "default_percent": 10.0,
            "rule": {"kind": "radius", "axis": "x", "amount": 0.25}
        }],
        "values": [["morph-a", 25.0]],
        "unbaked": false,
        "driver_submesh_indices": [0],
        "refit": {
            "driver_submesh_indices": [0],
            "garment_submesh_indices": [0],
            "garment_settings": [{
                "submesh_index": 0,
                "enabled": true,
                "intensity_percent": 100.0,
                "mode": "surface",
                "clearance_percent": 0.0
            }]
        }
    });
    ui.application
        .mesh
        .as_mut()
        .ok_or("mesh")?
        .selection
        .submeshes
        .insert(0);
    ui.click("Morph & Refit")?;
    ui.click("Fit")?;
    ui.reveal("Body · 1 Part")?;
    ui.reveal("Bound · 1 Part")?;
    ui.open_morph_sliders()?;
    ui.reveal("Waist Width")?;

    ui.open_morph_creator(false)?;
    ui.application.cdmw_morph_rule = "twist".to_owned();
    ui.application.cdmw_morph_axis = "z".to_owned();
    ui.application.cdmw_morph_amount = 0.35;
    ui.application.cdmw_morph_feather = 4;
    ui.application.cdmw_morph_falloff = "linear".to_owned();
    ui.application.cdmw_morph_mirror_mode = "x".to_owned();
    let create = ui.actions_from_click("Add Slider")?;
    assert!(create.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "morph_create",
            arguments,
            ..
        } if arguments["definition"]["rule"] == json!("twist")
            && arguments["definition"]["axis"] == json!("z")
            && arguments["definition"]["amount"]
                .as_f64()
                .is_some_and(|value| (value - 0.35).abs() < 1.0e-5)
            && arguments["definition"]["feather"] == json!(4)
            && arguments["definition"]["falloff"] == json!("linear")
            && arguments["definition"]["mirror_mode"] == json!("x")
    )));

    ui.click("Back to sliders")?;
    assert!(ui.label_rect("Add Slider").is_none());
    ui.click("Edit slider")?;
    assert_eq!(ui.application.cdmw_morph_definition_edit_id, "morph-a");
    assert_eq!(ui.application.cdmw_morph_definition_label, "Waist Width");
    assert_eq!(ui.application.cdmw_morph_rule, "radius");
    assert_eq!(ui.application.cdmw_morph_axis, "x");
    let update = ui.actions_from_click("Update Slider")?;
    assert!(update.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "morph_create",
            arguments,
            ..
        } if arguments["definition"]["source_definition_id"] == json!("morph-a")
            && arguments["definition"]["preserve_selection"] == json!(true)
            && arguments["definition"]["category"] == json!("Body")
            && arguments["definition"]["min_percent"] == json!(-25.0)
            && arguments["definition"]["max_percent"] == json!(75.0)
            && arguments["definition"]["default_percent"] == json!(10.0)
    )));
    ui.click("Replace scope with current selection")?;
    let replace_scope = ui.actions_from_click("Update Slider")?;
    assert!(replace_scope.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "morph_create",
            arguments,
            ..
        } if arguments["definition"]["source_definition_id"] == json!("morph-a")
            && arguments["definition"]["preserve_selection"] == json!(false)
    )));
    ui.click("Back to sliders")?;
    let delete = ui.actions_from_click("Delete slider")?;
    assert!(delete.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "morph_delete_definition",
            arguments,
            ..
        } if arguments.get("definition_id") == Some(&json!("morph-a"))
    )));

    ui.application.cdmw_state["morph_refit"]["unbaked"] = json!(true);
    ui.frame(Vec::new());

    for (label, command) in [
        ("Save Profile", "morph_save_profile"),
        ("Delete Profile", "morph_delete_profile"),
        ("Save Preset", "morph_save_preset"),
        ("Delete Preset", "morph_delete_preset"),
        ("Reset", "morph_reset"),
        ("Bake", "morph_bake"),
        ("Clear Refit", "refit_clear"),
        ("Apply to Selected Garments", "refit_configure"),
        ("Apply to All Bound Garments", "refit_configure"),
    ] {
        match label {
            "Save Profile" | "Delete Profile" => ui.open_morph_saved("Profiles")?,
            "Save Preset" | "Delete Preset" => ui.open_morph_saved("Presets")?,
            "Clear Refit" => ui.click("Setup")?,
            "Apply to Selected Garments" | "Apply to All Bound Garments" => {
                ui.click("Fit")?;
                ui.refit_scope(label == "Apply to All Bound Garments")?;
                ui.application
                    .cdmw_refit_settings_dirty
                    .mark("clearance_percent");
            }
            _ => (),
        }
        let actions = ui.actions_from_click(label)?;
        assert!(
            has_host_command(&actions, command),
            "{label} did not dispatch {command}: {actions:?}"
        );
    }

    ui.last_actions.clear();
    ui.open_morph_saved("Profiles")?;
    ui.choose("Profile", "Profile One", "Profile Two")?;
    assert!(has_host_command(&ui.last_actions, "morph_activate"));

    ui.last_actions.clear();
    ui.open_morph_saved("Presets")?;
    ui.choose("Saved preset", "Preset One", "Preset Two")?;
    assert!(has_host_command(&ui.last_actions, "morph_apply_preset"));

    ui.last_actions.clear();
    assert!(ui.label_rect("Current values").is_none());

    ui.application.cdmw_state["morph_refit"]["unbaked"] = json!(false);
    ui.application.cdmw_state["morph_refit"]["driver_submesh_indices"] = json!([1]);
    ui.application.cdmw_state["morph_refit"]["refit"]["garment_submesh_indices"] = json!([]);
    ui.frame(Vec::new());
    ui.click("Setup")?;
    ui.click("Use loaded parts")?;
    assert!(has_host_command(
        &ui.actions_from_click("Set body from selection")?,
        "refit_set_driver"
    ));
    assert!(has_host_command(
        &ui.actions_from_click("Bind selected garments")?,
        "refit_bind"
    ));
    ui.application.cdmw_morph_preset_name.clear();
    ui.frame(Vec::new());
    ui.open_morph_saved("Presets")?;
    let actions = ui.actions_from_click("Save Preset")?;
    assert!(
        actions.is_empty(),
        "Save Preset must stay disabled until its name is non-empty"
    );
    Ok(())
}

#[test]
fn integrated_rig_controls_all_dispatch_and_bind_the_explicit_vertex_selection() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_440.0, 980.0),
    );
    ui.application.cdmw_state["skeleton"] = json!({
        "skinned": true,
        "source_weights_available": true,
        "weighted_vertex_count": 3,
        "selected_bone_index": 0,
        "weight_edit_capability": {
            "enabled": true,
            "reason": "",
            "exact_pac_only": true,
            "eligible_submesh_indices": [0],
            "palette_size": 2
        },
        "bones": [
            {"index": 0, "name": "Root", "parent_index": -1},
            {"index": 1, "name": "Spine", "parent_index": 0}
        ]
    });
    ui.click("Select All")?;
    ui.open_rig_page();

    ui.last_actions.clear();
    ui.choose("Active bone", "0: Root", "1: Spine")?;
    assert!(has_host_command(&ui.last_actions, "rig_select_bone"));

    for (label, command) in [
        ("Weight -", "rig_adjust_weight"),
        ("Weight +", "rig_adjust_weight"),
        ("Normalize Weights", "rig_normalize_weights"),
        ("Transfer from Original", "rig_transfer_weights"),
    ] {
        let actions = ui.actions_from_click(label)?;
        assert!(
            has_host_command(&actions, command),
            "{label} did not dispatch {command}: {actions:?}"
        );
        let arguments = actions.iter().find_map(|action| match action {
            UiAction::CdmwCommand { arguments, .. } => Some(arguments),
            _ => None,
        });
        if command != "rig_select_bone" {
            assert!(
                arguments.is_some_and(|value| value.get("selection").is_none()),
                "the UI action must leave live-selection injection to the shared command router"
            );
        }
    }

    let routed = ui
        .application
        .cdmw_command_arguments("rig_normalize_weights", json!({}))
        .map_err(|error| format!("rig selection routing failed: {error}"))?;
    assert_eq!(
        routed["selection"]["vertices_by_submesh"]["0"]
            .as_array()
            .map(Vec::len),
        Some(3)
    );
    Ok(())
}

#[test]
fn integrated_rig_inspection_links_names_search_frame_weights_and_selection() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 980.0),
    );
    ui.application.source_label = "character/model/character_body.pac".to_owned();
    ui.application.cdmw_state["skeleton"] = json!({
        "available": true, "skinned": true, "weighted_vertex_count": 3,
        "source_weights_available": true,
        "weight_edit_capability": {"enabled": true, "reason": "", "palette_size": 3, "eligible_submesh_indices": [0]},
        "skeleton_source": "character/rig/character.pab", "selected_bone_index": 0,
        "bone_count": 3, "skeleton_bone_count": 3, "bones_truncated": false,
        "bones": [
            {"index": 0, "name": "Hip", "parent_index": -1, "position": [0.0, 0.0, 0.0], "child_count": 1},
            {"index": 1, "name": "Thigh", "parent_name": "Hip", "parent_index": 0, "position": [0.5, 0.5, 0.0], "child_count": 1},
            {"index": 2, "name": "Knee", "parent_name": "Thigh", "parent_index": 1, "position": [1.0, 0.0, 0.0], "child_count": 0}
        ],
        "parts": [{"index": 0, "name": "Body", "vertex_count": 3, "weighted_vertex_count": 3, "skinned": true}]
    });
    ui.application.cdmw_state["rig_influence"] = json!({
        "bone_index": 0, "available": true, "reason": "", "vertex_count": 2,
        "parts": [{"submesh_index": 0, "weights": [[0, 0.25], [1, 1.0]]}]
    });
    ui.application.refresh_cdmw_skeleton_overlay();
    let geometry = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .geometry_revision;
    let selection = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .selection
        .clone();
    ui.open_rig_page();
    ui.reveal("character_body.pac")?;
    ui.reveal("Rig loaded")?;
    ui.reveal("character.pab")?;
    ui.reveal("2 influenced vertices · 1 part")?;
    assert_eq!(ui.application.cdmw_rig.positions.len(), 3);
    assert_ne!(
        ui.application.cdmw_rig.colours[0],
        ui.application.cdmw_rig.colours[1]
    );
    assert_eq!(
        ui.application.mesh.as_ref().ok_or("mesh")?.selection,
        selection
    );
    ui.click("Frame influence")?;
    assert_eq!(
        ui.application.mesh.as_ref().ok_or("mesh")?.selection,
        selection
    );
    ui.click("Weight colours")?;
    assert!(ui.application.cdmw_rig.positions.is_empty());
    ui.click("Weight colours")?;
    assert_eq!(ui.application.cdmw_rig.positions.len(), 3);
    ui.click("Skeleton")?;
    assert!(ui.application.show_bones);

    ui.click("0: Hip")?;
    ui.click("Search bones")?;
    ui.frame(vec![Event::Text("knee".to_owned())]);
    assert!(ui.label_rect("1: Thigh").is_none());
    ui.last_actions.clear();
    ui.click("2: Knee")?;
    assert!(has_host_command(&ui.last_actions, "rig_select_bone"));
    ui.application.cdmw_state["skeleton"]["selected_bone_index"] = json!(2);
    ui.application.cdmw_state["rig_influence"]["bone_index"] = json!(2);
    ui.application.refresh_cdmw_skeleton_overlay();
    ui.frame(Vec::new());
    ui.click("Frame bone")?;
    ui.reveal("Knee · Bone 2")?;
    assert_eq!(
        ui.application.mesh.as_ref().ok_or("mesh")?.selection,
        selection
    );
    let button = ui.reveal("Select influenced vertices")?.center();
    ui.frame(vec![Event::PointerMoved(egui::pos2(1.0, 1.0))]);
    let normal = ui.rectangle_fills_at(button);
    ui.frame(vec![Event::PointerMoved(button)]);
    let hovered = ui.rectangle_fills_at(button);
    ui.frame(vec![pointer_button(button, PointerButton::Primary, true)]);
    let pressed = ui.rectangle_fills_at(button);
    assert_ne!(normal, hovered, "influence selection needs hover feedback");
    assert_ne!(
        hovered, pressed,
        "influence selection needs pressed feedback"
    );
    ui.frame(vec![
        Event::PointerMoved(egui::pos2(1.0, 1.0)),
        pointer_button(egui::pos2(1.0, 1.0), PointerButton::Primary, false),
    ]);
    ui.click("Select influenced vertices")?;
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    assert_eq!(mesh.selection.vertices.len(), 2);
    assert!(mesh.selection.submeshes.is_empty());
    assert_eq!(mesh.geometry_revision, geometry);
    assert_eq!(ui.application.selection_domain, SelectionDomain::Vertex);

    let root = tempdir()?;
    ui.application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "rig-hidden-parts",
        1,
        0,
    ));
    ui.application.cdmw_state["geometry_layers"]["layers"][0]["base"] = json!(false);
    ui.application.cdmw_state["geometry_layers"]["layers"][0]["visible"] = json!(false);
    ui.frame(Vec::new());
    assert!(ui.application.cdmw_rig.positions.is_empty());
    assert!(ui.application.rig_influenced_vertices().is_empty());
    ui.reveal("2 influenced vertices are in hidden Parts")?;
    assert!(
        ui.actions_from_click("Select influenced vertices")?
            .is_empty()
    );
    ui.application.cdmw_state["skeleton"]["bones"][2]["position"] = json!([1000.0, 0.0, 0.0]);
    ui.application.refresh_cdmw_skeleton_overlay();
    ui.reveal("Knee · outside view · Frame bone")?;
    Ok(())
}

#[test]
fn integrated_read_only_session_disables_import_and_morph_creation_without_selection() -> TestResult
{
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_360.0, 940.0),
    );
    ui.application.cdmw_state["authoring_enabled"] = json!(false);
    ui.last_actions.clear();
    ui.click("Open Package in CDMW...")?;
    assert!(
        !ui.last_actions
            .iter()
            .any(|action| matches!(action, UiAction::ChooseCdmwImportPackage))
    );

    ui.application.cdmw_state["authoring_enabled"] = json!(true);
    ui.click("Morph & Refit")?;
    ui.open_morph_creator(false)?;
    ui.last_actions.clear();
    ui.click("Add Slider")?;
    assert!(!ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand {
            command: "morph_create",
            ..
        }
    )));
    Ok(())
}

#[test]
fn integrated_parts_delete_routes_explicit_part_deletion_and_import_has_a_typed_route() -> TestResult
{
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        overlapping_parts_application()?,
        egui::vec2(1_440.0, 900.0),
    );
    ui.application.cdmw_state["output_policy"] = json!("free_edit_rebuild");
    ui.open_menu(CdmwTopMenu::Output);
    assert!(ui.reveal("Open Package in CDMW...").is_ok());
    ui.close_menu();

    ui.click("1: Back")?;
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .submeshes,
        HashSet::from([1])
    );
    let duplicate = ui.reveal("Duplicate")?;
    let part_delete = ui
        .label_rect_where("Delete", |rectangle| {
            (rectangle.center().y - duplicate.center().y).abs() < duplicate.height()
        })
        .ok_or("parts Delete button")?;
    ui.click_at(part_delete.center());
    assert!(ui.last_actions.iter().any(|action| matches!(
        action,
        UiAction::CdmwCommand { command: "topology", arguments, .. }
            if arguments["action"] == "delete"
                && arguments["params"]["delete_parts"] == true
                && arguments["selection"]["source_indices"] == json!([1])
    )));

    let package = Path::new(r"C:\owned\editable-package");
    match cdmw_import_editable_package_action(package) {
        UiAction::CdmwCommand {
            command,
            arguments,
            label,
        } => {
            assert_eq!(command, "import_editable_package");
            assert_eq!(arguments["path"], package.to_string_lossy().as_ref());
            assert_eq!(label, "Import editable package");
        }
        action => panic!("unexpected import action: {action:?}"),
    }
    Ok(())
}

#[test]
fn integrated_part_row_highlights_and_move_changes_only_that_part() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1_440.0, 900.0),
    );
    let stale_part_b_vertex = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .vertices()
        .find_map(|(handle, vertex)| {
            matches!(vertex.provenance, Provenance::Source { submesh: 1, .. }).then_some(handle)
        })
        .ok_or("Part B vertex")?;
    ui.application
        .mesh
        .as_mut()
        .ok_or("mesh")?
        .selection
        .vertices
        .insert(stale_part_b_vertex);

    ui.click("0: Part A")?;
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    assert_eq!(mesh.selection.submeshes, HashSet::from([0]));
    assert!(mesh.selection.vertices.is_empty());
    assert!(mesh.selection.edges.is_empty());
    assert!(mesh.selection.faces.is_empty());
    assert_eq!(ui.application.history.undo_len(), 0);

    let highlighted = &ui
        .application
        .face_selection_overlay
        .as_ref()
        .ok_or("face highlight")?
        .positions;
    let expected = mesh
        .faces()
        .filter(|(_, face)| face.submesh == 0)
        .flat_map(|(_, face)| face.vertices.iter())
        .map(|handle| mesh.vertex(*handle).expect("face vertex").position)
        .collect::<Vec<_>>();
    assert_eq!(
        highlighted, &expected,
        "the selected Part must send only its own faces to the GPU"
    );

    let baseline = mesh
        .vertices()
        .map(|(handle, vertex)| (handle, vertex.position))
        .collect::<HashMap<_, _>>();
    ui.click("Move")?;
    let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
    let pivot = OrbitCamera::selected_center(ui.application.mesh.as_ref().ok_or("mesh")?)
        .ok_or("selected Part pivot")?;
    let center = ui
        .application
        .camera
        .project(pivot, rectangle)
        .ok_or("projected Part pivot")?
        .screen;
    ui.drag(
        &[center, center + Vec2::new(24.0, -9.0)],
        PointerButton::Primary,
    );

    let mesh = ui.application.mesh.as_ref().ok_or("moved mesh")?;
    let mut moved_part_vertices = 0;
    for (handle, vertex) in mesh.vertices() {
        let before = baseline.get(&handle).ok_or("baseline vertex")?;
        match vertex.provenance {
            Provenance::Source { submesh: 0, .. } => {
                assert_ne!(&vertex.position, before);
                moved_part_vertices += 1;
            }
            Provenance::Source { submesh: 1, .. } => assert_eq!(&vertex.position, before),
            Provenance::Source { submesh, .. } => {
                return Err(format!("unexpected part {submesh}").into());
            }
            Provenance::Generated { .. } => return Err("unexpected generated vertex".into()),
        }
    }
    assert_eq!(moved_part_vertices, 3);
    assert_eq!(ui.application.history.undo_len(), 1);
    assert!(!ui.application.status.contains("rolled back"));
    Ok(())
}

#[test]
fn integrated_face_brush_keeps_a_bent_pointer_path_within_one_frame() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 900.0),
    );
    ui.application.cdmw_orbit_mode = false;
    ui.application.viewport_tool = ViewportTool::Select;
    ui.application.selection_tool = SelectionTool::Brush;
    ui.application.selection_domain = SelectionDomain::Face;
    ui.application.brush_radius = 4.0;
    let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
    assert!(ui.application.ensure_projection(rectangle));
    let center = ui
        .application
        .projection
        .as_ref()
        .ok_or("projection")?
        .interaction
        .elements
        .iter()
        .find_map(|element| {
            matches!(element.handle, ProjectedHandle::Face(_)).then_some(element.position)
        })
        .ok_or("projected face")?;
    let start = egui::pos2(center.x - 30.0, center.y - 30.0);
    let end = egui::pos2(center.x + 30.0, center.y - 30.0);
    ui.frame(vec![
        Event::PointerMoved(start),
        Event::PointerButton {
            pos: start,
            button: PointerButton::Primary,
            pressed: true,
            modifiers: Default::default(),
        },
        Event::PointerMoved(egui::pos2(center.x, center.y)),
        Event::PointerMoved(end),
        Event::PointerButton {
            pos: end,
            button: PointerButton::Primary,
            pressed: false,
            modifiers: Default::default(),
        },
    ]);
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .faces
            .len(),
        1
    );
    assert_eq!(ui.application.history.undo_len(), 1);
    assert_eq!(
        ui.application
            .face_selection_overlay
            .as_ref()
            .ok_or("highlight")?
            .positions
            .len(),
        3
    );
    Ok(())
}

#[test]
fn integrated_face_highlights_reuse_geometry_when_the_camera_moves() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1440.0, 900.0),
    );
    assert!(
        ui.application.projection.is_none(),
        "navigation must not build a picking index"
    );
    let mesh = ui.application.mesh.as_mut().ok_or("mesh")?;
    mesh.set_selection(Selection {
        faces: mesh.faces().map(|(handle, _)| handle).collect(),
        ..Default::default()
    })?;
    ui.frame(Vec::new());
    let positions = &ui
        .application
        .face_selection_overlay
        .as_ref()
        .ok_or("highlight")?
        .positions;
    assert_eq!(positions.len(), 3);
    let buffer = positions.as_ptr();
    ui.application.camera.orbit(Vec2::new(25.0, 5.0));
    ui.frame(Vec::new());
    assert!(ui.application.projection.is_none());
    assert_eq!(
        ui.application
            .face_selection_overlay
            .as_ref()
            .ok_or("highlight")?
            .positions
            .as_ptr(),
        buffer
    );
    ui.application
        .mesh
        .as_mut()
        .ok_or("mesh")?
        .set_selection(Selection::default())?;
    ui.frame(Vec::new());
    assert!(
        ui.application
            .face_selection_overlay
            .as_ref()
            .ok_or("highlight")?
            .positions
            .is_empty()
    );
    Ok(())
}

#[test]
fn integrated_textured_mode_paints_its_disabled_reason_until_an_owned_upload_succeeds() -> TestResult
{
    let mut missing = triangle_application()?;
    missing.cdmw_texture_package_reason =
        "Archive Browser preview package no longer contains its DDS payload".to_owned();
    missing.record_cdmw_texture_uploads(0, 0, 0, None);
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(missing, egui::vec2(1_440.0, 900.0));
    ui.open_menu(CdmwTopMenu::View);
    assert!(
        ui.application
            .cdmw_textured_mode_reason
            .contains("Archive Browser preview package")
    );
    assert!(
        ui.label_rect(&ui.application.cdmw_textured_mode_reason)
            .is_some(),
        "the package-specific texture reason was not painted"
    );

    let mut unavailable = triangle_application()?;
    unavailable.view_mode = ViewMode::TexturedSolid;
    unavailable.record_cdmw_texture_uploads(1, 0, 0, Some("DDS upload validation failed"));
    let mut ui =
        HeadlessUi::new_integrated_cdmw_for_controls(unavailable, egui::vec2(1_440.0, 900.0));
    ui.open_menu(CdmwTopMenu::View);
    assert_eq!(ui.application.view_mode, ViewMode::Solid);
    assert!(
        ui.label_rect(&ui.application.cdmw_textured_mode_reason)
            .is_some(),
        "the unavailable Textured mode reason was not painted"
    );

    let mut available = triangle_application()?;
    available.view_mode = ViewMode::TexturedSolid;
    available.record_cdmw_texture_uploads(1, 1, 1, None);
    let ui = HeadlessUi::new_integrated_cdmw_for_controls(available, egui::vec2(1_440.0, 900.0));
    assert!(ui.application.cdmw_textured_mode_available);
    assert_eq!(ui.application.view_mode, ViewMode::TexturedSolid);
    assert!(ui.application.cdmw_textured_mode_reason.is_empty());
    Ok(())
}

#[test]
fn integrated_deformation_colours_are_enabled_and_user_toggleable() -> TestResult {
    let application = triangle_application()?;
    let mut ui =
        HeadlessUi::new_integrated_cdmw_for_controls(application, egui::vec2(1_440.0, 900.0));
    assert!(ui.application.deformation_heatmap_enabled);
    ui.click("Persistent edit colours")?;
    assert!(!ui.application.deformation_heatmap_enabled);
    ui.click("Persistent edit colours")?;
    assert!(ui.application.deformation_heatmap_enabled);
    Ok(())
}

#[test]
fn integrated_deformation_colours_keep_the_loaded_baseline_across_strokes_and_toggle() -> TestResult
{
    let application = triangle_application()?;
    let baseline_positions = application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .draw_snapshot()
        .positions;
    let mut ui =
        HeadlessUi::new_integrated_cdmw_for_controls(application, egui::vec2(1_280.0, 900.0));
    ui.click("Inflate")?;
    let point = ui.projected_point(SelectionDomain::Vertex)?;
    let mut previous_fingerprint = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();

    for (stroke_index, offset) in [Vec2::new(14.0, -7.0), Vec2::new(20.0, -10.0)]
        .into_iter()
        .enumerate()
    {
        ui.drag(
            &[point + Vec2::new(5.0, -3.0), point + offset],
            PointerButton::Primary,
        );
        let current_fingerprint = ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint();
        assert_ne!(
            current_fingerprint,
            previous_fingerprint,
            "brush stroke {} did not produce a new edit",
            stroke_index + 1
        );
        assert_eq!(ui.application.history.undo_len(), stroke_index + 1);
        previous_fingerprint = current_fingerprint;
        assert_eq!(
            ui.application
                .deformation_reference
                .as_ref()
                .ok_or("deformation reference")?
                .mesh
                .draw_snapshot()
                .positions,
            baseline_positions,
            "a later brush stroke replaced the loaded deformation baseline"
        );
    }

    ui.click("Persistent edit colours")?;
    ui.click("Persistent edit colours")?;
    assert_eq!(
        ui.application
            .deformation_reference
            .as_ref()
            .ok_or("deformation reference")?
            .mesh
            .draw_snapshot()
            .positions,
        baseline_positions,
        "hiding and restoring edit colours replaced the loaded deformation baseline"
    );
    Ok(())
}

#[test]
fn viewport_selection_overlay_is_depth_filtered_until_xray_is_explicit() -> TestResult {
    let mut ui = HeadlessUi::new(overlapping_parts_application()?, egui::vec2(1_280.0, 900.0));
    let base_vertex_colour = ui.application.overlay_vertex_colour;
    assert_eq!(
        ui.output
            .shapes
            .iter()
            .filter(
                |clipped| matches!(&clipped.shape, egui::Shape::Circle(circle)
                if circle.fill == base_vertex_colour)
            )
            .count(),
        0,
        "wgpu point display was duplicated by an egui all-vertex overlay"
    );

    let vertices = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .vertices()
        .map(|(handle, _)| handle)
        .collect();
    ui.application
        .mesh
        .as_mut()
        .ok_or("mesh")?
        .set_selection(Selection {
            vertices,
            ..Selection::default()
        })?;
    let selected_circle_count = |ui: &HeadlessUi| {
        let colour = ui.application.overlay_selection_colour;
        ui.output
            .shapes
            .iter()
            .filter(|clipped| {
                matches!(&clipped.shape, egui::Shape::Circle(circle)
                if circle.fill == colour
                    && (circle.radius - (ui.application.overlay_vertex_size + 1.5).max(2.0)).abs()
                        < 0.01)
            })
            .count()
    };

    ui.application.selection_visible_only = true;
    ui.application.view_mode = ViewMode::Solid;
    ui.frame(Vec::new());
    assert_eq!(selected_circle_count(&ui), 3);

    ui.application.selection_visible_only = false;
    ui.frame(Vec::new());
    assert_eq!(selected_circle_count(&ui), 6);

    ui.application.selection_visible_only = true;
    ui.application.view_mode = ViewMode::XRay;
    ui.frame(Vec::new());
    assert_eq!(selected_circle_count(&ui), 6);
    Ok(())
}

#[test]
fn integrated_panel_scroll_cannot_zoom_or_interrupt_the_next_selection_click() -> TestResult {
    for tool_rail in [true, false] {
        let mut ui =
            HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1_280.0, 900.0));
        ui.click("Selection")?;
        let viewport = ui.application.viewport_rect.ok_or("viewport")?;
        let point = ui.projected_point(SelectionDomain::Vertex)?;
        let camera_revision = ui.application.camera.revision();
        let panel_x = if tool_rail {
            viewport.left() * 0.5
        } else {
            (viewport.right() + ui.size.x) * 0.5
        };
        ui.frame(vec![
            Event::PointerMoved(egui::pos2(panel_x, ui.size.y * 0.5)),
            wheel_event(-240.0),
        ]);
        // Move into the viewport before the panel's scroll smoothing finishes.
        ui.click_at(egui::pos2(point.x, point.y));
        assert_eq!(ui.application.camera.revision(), camera_revision);
        assert!(
            !ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .selection
                .vertices
                .is_empty()
        );
    }
    Ok(())
}

#[test]
fn integrated_selection_release_keeps_side_text_stable_and_blocks_pending_edits() -> TestResult {
    let root = tempdir()?;
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_280.0, 900.0),
    );
    ui.application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "selection-paint-session",
        1,
        0,
    ));
    ui.click_tool_button("Selection")?;
    // Keep the Selection heading on screen after scrolling down to its settings.
    ui.scroll_tool_rail(2_000.0);
    let side_text = |ui: &HeadlessUi| {
        ["Selection", "Parts"].map(|label| {
            ui.output.shapes.iter().find_map(|clipped| {
                let egui::Shape::Text(text) = &clipped.shape else {
                    return None;
                };
                (text.galley.job.text == label).then_some((
                    text.fallback_color,
                    text.override_text_color,
                    text.opacity_factor,
                ))
            })
        })
    };
    let before = side_text(&ui);
    assert!(before.iter().all(Option::is_some));
    let point = ui.projected_point(SelectionDomain::Vertex)?;
    ui.click_at(egui::pos2(point.x, point.y));
    ui.frame(Vec::new());
    assert!(ui.application.cdmw_busy());
    assert_eq!(
        side_text(&ui),
        before,
        "selection release dimmed the side text"
    );

    let selected = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .selection
        .vertices
        .clone();
    assert!(!selected.is_empty());
    ui.click("Clear Selection")?;
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .vertices,
        selected
    );
    let fingerprint = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    ui.click("Inflate")?;
    ui.drag(
        &[point, point + Vec2::new(18.0, -8.0)],
        PointerButton::Primary,
    );
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        fingerprint,
        "a new gesture edited the mesh before the selection acknowledgement"
    );
    assert!(ui.application.cdmw_busy());
    ui.application.cdmw_pending_request = None;
    // `ui.click("Inflate")` scrolled `"Selection"` off the top of the tool rail;
    // scroll back so both rail and inspector labels are verified after busy clears.
    ui.scroll_tool_rail(2_000.0);
    ui.frame(Vec::new());
    assert_eq!(side_text(&ui), before);
    Ok(())
}

#[test]
fn integrated_selection_settles_to_selected_and_inflate_needs_no_selection() -> TestResult {
    let mut selection_ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_280.0, 900.0),
    );
    selection_ui.click_tool_button("Selection")?;
    let point = selection_ui.projected_point(SelectionDomain::Vertex)?;
    selection_ui.click_at(egui::pos2(point.x, point.y));
    assert!(
        !selection_ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .vertices
            .is_empty()
    );
    selection_ui.frame(Vec::new());
    assert!(selection_ui.label_rect("Selected").is_some());
    assert!(selection_ui.application.selection_gesture.is_none());

    let mut inflate_ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_280.0, 900.0),
    );
    let selection = &inflate_ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .selection;
    assert!(
        selection.vertices.is_empty()
            && selection.edges.is_empty()
            && selection.faces.is_empty()
            && selection.submeshes.is_empty()
    );
    inflate_ui.click("Inflate")?;
    let point = inflate_ui.projected_point(SelectionDomain::Vertex)?;
    let baseline = inflate_ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    inflate_ui.drag(
        &[point + Vec2::new(5.0, -3.0), point + Vec2::new(14.0, -7.0)],
        PointerButton::Primary,
    );
    assert_ne!(
        inflate_ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        baseline,
        "Inflate without a selection did not edit the painted brush area: {}",
        inflate_ui.application.status
    );
    Ok(())
}

#[test]
fn integrated_every_transform_and_sculpt_tool_edits_and_queues_one_shadow_transaction() -> TestResult
{
    for tool in [
        ViewportTool::Move,
        ViewportTool::Rotate,
        ViewportTool::Scale,
        ViewportTool::Grab,
        ViewportTool::Smooth,
        ViewportTool::Inflate,
        ViewportTool::Pinch,
    ] {
        let root = tempdir()?;
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
            triangle_application()?,
            egui::vec2(1_280.0, 900.0),
        );
        let needs_selection = tool.sculpt_tool().is_none();
        if needs_selection {
            ui.click("Select All")?;
        }
        ui.application.cdmw_bridge = Some(CdmwBridge::for_test(
            root.path().to_path_buf(),
            &format!("integrated-{tool:?}"),
            1,
            0,
        ));
        ui.click(tool.label())?;
        assert_eq!(ui.application.viewport_tool, tool);
        assert!(!ui.application.cdmw_orbit_mode);

        let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
        let baseline = ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint();
        let (start, end) = if tool == ViewportTool::Rotate {
            let pivot = OrbitCamera::selected_center(ui.application.mesh.as_ref().ok_or("mesh")?)
                .ok_or("pivot")?;
            let ring = rotation_ring(&ui.application.camera, pivot, GizmoAxis::Z, rectangle);
            (ring[0], ring[ring.len() / 4])
        } else if tool.sculpt_tool().is_some() {
            let point = ui.projected_point(SelectionDomain::Vertex)?;
            (point + Vec2::new(6.0, -3.0), point + Vec2::new(18.0, -9.0))
        } else {
            let pivot = OrbitCamera::selected_center(ui.application.mesh.as_ref().ok_or("mesh")?)
                .ok_or("pivot")?;
            let center = ui
                .application
                .camera
                .project(pivot, rectangle)
                .ok_or("projected pivot")?
                .screen;
            (center, center + Vec2::new(20.0, -8.0))
        };
        ui.drag(&[start, end], PointerButton::Primary);

        assert_ne!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            baseline,
            "{tool:?} did not edit: {}",
            ui.application.status
        );
        assert_eq!(
            ui.application.history.undo_len(),
            usize::from(needs_selection) + 1,
            "{tool:?}"
        );
        assert_eq!(ui.application.cdmw_transaction_attempts, 1, "{tool:?}");
        assert!(matches!(
            ui.application.cdmw_pending_request,
            Some(CdmwPendingRequest {
                event: "transaction_result",
                ..
            })
        ));
        assert!(
            !ui.application.status.contains("rolled back"),
            "{tool:?}: {}",
            ui.application.status
        );
        ui.application.mesh.as_ref().ok_or("mesh")?.validate()?;
    }
    Ok(())
}

#[test]
fn resampling_brushes_keep_prior_edits_when_the_pointer_leaves_the_surface() -> TestResult {
    for tool in [
        ViewportTool::Smooth,
        ViewportTool::Inflate,
        ViewportTool::Pinch,
    ] {
        let mut ui = HeadlessUi::new(triangle_application()?, egui::vec2(1_280.0, 900.0));
        ui.click(tool.label())?;
        ui.application.brush_radius = 18.0;
        ui.frame(Vec::new());
        let surface = ui.projected_point(SelectionDomain::Vertex)? + Vec2::new(8.0, -4.0);
        let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
        let off_surface = Vec2::new(rectangle.left() + 4.0, rectangle.top() + 4.0);
        assert!(
            ui.application
                .projection
                .as_ref()
                .ok_or("projection")?
                .vertices
                .values()
                .all(|vertex| vertex.screen.distance(off_surface) > ui.application.brush_radius)
        );
        let baseline = ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint();
        let start = egui::pos2(surface.x, surface.y);
        ui.frame(vec![
            Event::PointerMoved(start),
            pointer_button(start, PointerButton::Primary, true),
        ]);
        let valid_edit = ui
            .application
            .mesh
            .as_ref()
            .ok_or("edited mesh")?
            .structural_fingerprint();
        assert_ne!(
            valid_edit, baseline,
            "{tool:?} did not apply its valid sample"
        );

        ui.frame(vec![Event::PointerMoved(egui::pos2(
            off_surface.x,
            off_surface.y,
        ))]);
        assert!(
            ui.application.edit_gesture.is_some(),
            "{tool:?} rolled back"
        );
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            valid_edit,
            "{tool:?} changed or discarded the prior valid sample"
        );
        assert!(!ui.application.status.contains("invalid coordinates"));
        assert!(!ui.application.status.contains("rolled back"));

        ui.frame(vec![pointer_button(
            egui::pos2(off_surface.x, off_surface.y),
            PointerButton::Primary,
            false,
        )]);
        assert!(ui.application.edit_gesture.is_none());
        assert_eq!(ui.application.history.undo_len(), 1, "{tool:?}");
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            valid_edit,
            "{tool:?} did not commit the prior samples"
        );
    }
    Ok(())
}

#[test]
fn integrated_painted_symmetry_control_drives_one_mirrored_grab_stroke() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        symmetry_application()?,
        egui::vec2(1_280.0, 900.0),
    );
    ui.click("Grab")?;
    ui.choose("Symmetry", "Off", "X")?;
    assert_eq!(ui.application.sculpt_symmetry, SculptSymmetry::X);
    ui.application.brush_radius = 40.0;
    ui.frame(Vec::new());
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    let left = mesh
        .vertices()
        .find_map(|(handle, vertex)| (vertex.position == [-1.0, 0.0, 0.0]).then_some(handle))
        .ok_or("left")?;
    let right = mesh
        .vertices()
        .find_map(|(handle, vertex)| (vertex.position == [1.0, 0.0, 0.0]).then_some(handle))
        .ok_or("right")?;
    let unmatched = mesh
        .vertices()
        .find_map(|(handle, vertex)| (vertex.position == [2.0, 2.0, 0.0]).then_some(handle))
        .ok_or("unmatched")?;
    let before = mesh
        .vertices()
        .map(|(handle, vertex)| (handle, Vec3::from_array(vertex.position)))
        .collect::<HashMap<_, _>>();
    let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
    let point = ui
        .application
        .camera
        .project(before[&left], rectangle)
        .ok_or("projected left")?
        .screen;
    ui.drag(
        &[point, point + Vec2::new(18.0, -7.0)],
        PointerButton::Primary,
    );
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    let left_delta = Vec3::from_array(mesh.vertex(left).ok_or("left")?.position) - before[&left];
    let right_delta =
        Vec3::from_array(mesh.vertex(right).ok_or("right")?.position) - before[&right];
    assert!((right_delta.x + left_delta.x).abs() < 1.0e-5);
    assert!((right_delta.y - left_delta.y).abs() < 1.0e-5);
    assert!((right_delta.z - left_delta.z).abs() < 1.0e-5);
    assert_eq!(
        Vec3::from_array(mesh.vertex(unmatched).ok_or("unmatched")?.position),
        before[&unmatched]
    );
    assert_eq!(ui.application.history.undo_len(), 1);
    assert!(ui.label_rect("Symmetry").is_some());
    Ok(())
}

#[test]
fn integrated_controls_paint_hover_pressed_selected_disabled_progress_and_failure() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_280.0, 900.0),
    );
    let inflate = ui.reveal("Inflate")?;
    let center = inflate.center();
    ui.frame(vec![Event::PointerMoved(center)]);
    let hovered = ui.rectangle_fills_at(center);
    ui.frame(vec![pointer_button(center, PointerButton::Primary, true)]);
    let pressed = ui.rectangle_fills_at(center);
    assert_ne!(
        hovered, pressed,
        "Inflate hover and pressed feedback are identical"
    );
    ui.frame(vec![pointer_button(center, PointerButton::Primary, false)]);
    ui.frame(Vec::new());
    assert_eq!(ui.application.cdmw_rail_page, Some(CdmwRailPage::Inflate));
    assert_eq!(ui.application.viewport_tool, ViewportTool::Inflate);
    assert!(!ui.application.cdmw_orbit_mode);

    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 10,
        event: "command_result",
        label: "Slow topology".to_owned(),
        origin: None,
    });
    ui.application.status = "Slow topology in progress".to_owned();
    ui.frame(Vec::new());
    assert!(ui.label_rect("Slow topology in progress").is_some());
    let select = ui.reveal("Selection")?;
    ui.click_at(select.center());
    assert_eq!(
        ui.application.cdmw_rail_page,
        Some(CdmwRailPage::Inflate),
        "dependent tool changed while progress disabled it"
    );

    ui.application.cdmw_pending_request = None;
    ui.application.status = "Finish rejected: exact protected bytes changed".to_owned();
    ui.frame(Vec::new());
    assert!(
        ui.label_rect("Finish rejected: exact protected bytes changed")
            .is_some(),
        "failure reason is not visibly painted"
    );
    assert!(!ui.application.cdmw_host_connected);
    let finish = ui.reveal("Finish Edit Mesh")?;
    ui.click_at(finish.center());
    assert!(ui.application.cdmw_pending_request.is_none());
    Ok(())
}

#[test]
fn pending_integrated_viewport_blocks_primary_edits_but_keeps_pointer_camera_live() -> TestResult {
    let root = tempdir()?;
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        triangle_application()?,
        egui::vec2(1_280.0, 900.0),
    );
    ui.application.cdmw_bridge = Some(CdmwBridge::for_test(
        root.path().to_path_buf(),
        "pointer-camera-session",
        1,
        0,
    ));
    ui.application.cdmw_orbit_mode = false;
    ui.application.viewport_tool = ViewportTool::Inflate;
    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 12,
        event: "command_result",
        label: "Slow topology".to_owned(),
        origin: None,
    });
    ui.frame(Vec::new());
    let point = ui.projected_point(SelectionDomain::Vertex)?;
    let baseline = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();

    ui.drag(
        &[point, point + Vec2::new(18.0, -8.0)],
        PointerButton::Primary,
    );
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        baseline
    );
    assert!(ui.application.selection_gesture.is_none());
    assert!(ui.application.edit_gesture.is_none());

    let camera_revision = ui.application.camera.revision();
    ui.drag(
        &[point, point + Vec2::new(24.0, 6.0)],
        PointerButton::Secondary,
    );
    assert!(ui.application.camera.revision() > camera_revision);
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        baseline
    );
    assert!(ui.application.cdmw_pending_request.is_some());
    Ok(())
}

#[test]
fn inspector_edit_controls_remain_reachable_in_short_windows() -> TestResult {
    for size in [egui::vec2(1_280.0, 720.0), egui::vec2(1_000.0, 600.0)] {
        let mut ui = HeadlessUi::new(two_lod_application()?, size);
        ui.click("All Faces")?;
        let baseline = ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint();
        ui.click("Pinch")?;
        assert_eq!(ui.application.viewport_tool, ViewportTool::Pinch);
        ui.click("Duplicate")?;
        let edited = ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint();
        assert_ne!(edited, baseline);
        ui.click("Undo")?;
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            baseline
        );
        ui.click("Redo")?;
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            edited
        );
        ui.reveal("Export Neutral OBJ…")?;
        assert_eq!(ui.application.history.undo_len(), 2);
        assert!(!ui.application.raw_primary_captured);
        assert!(ui.application.selection_gesture.is_none());
        assert!(ui.application.edit_gesture.is_none());
    }
    Ok(())
}

#[test]
fn painted_menus_route_preview_camera_selection_and_lod_controls() -> TestResult {
    let mut ui = HeadlessUi::new(two_lod_application()?, egui::vec2(1_440.0, 900.0));
    for mode in [
        ViewMode::Wireframe,
        ViewMode::Vertices,
        ViewMode::WireVertices,
        ViewMode::XRay,
        ViewMode::TexturedSolid,
        ViewMode::GameOutdoor,
        ViewMode::BaseColor,
        ViewMode::NormalMap,
        ViewMode::UvChecker,
        ViewMode::BaseAlpha,
        ViewMode::PartId,
        ViewMode::MaterialResponse,
        ViewMode::LayerMask,
        ViewMode::Solid,
        ViewMode::SolidWire,
    ] {
        let current = ui.application.view_mode.label();
        ui.choose("Preview mode", current, mode.label())?;
        assert_eq!(ui.application.view_mode, mode);
    }
    ui.click("Normals")?;
    ui.click("Bounds")?;
    assert!(ui.application.show_normals && ui.application.show_bounds);
    ui.click("Normals")?;
    ui.click("Bounds")?;
    assert!(!ui.application.show_normals && !ui.application.show_bounds);

    for label in [
        "Front",
        "Back",
        "Left",
        "Right",
        "Top",
        "Bottom",
        "Frame All",
    ] {
        let before = ui.application.camera.revision();
        ui.click(label)?;
        assert!(ui.application.camera.revision() > before, "{label}");
    }
    ui.click("All Vertices")?;
    let before = ui.application.camera.revision();
    ui.click("Frame Selected")?;
    assert!(ui.application.camera.revision() > before);
    for (label, domain) in [
        ("Vertex", SelectionDomain::Vertex),
        ("Edge", SelectionDomain::Edge),
        ("Face", SelectionDomain::Face),
    ] {
        ui.click(label)?;
        assert_eq!(ui.application.selection_domain, domain);
    }
    for tool in [
        SelectionTool::Brush,
        SelectionTool::Rectangle,
        SelectionTool::Lasso,
        SelectionTool::Click,
    ] {
        ui.click(tool.label())?;
        assert_eq!(ui.application.viewport_tool, ViewportTool::Select);
        assert_eq!(ui.application.selection_tool, tool);
    }
    for operation in [
        SelectionOperation::Add,
        SelectionOperation::Subtract,
        SelectionOperation::Toggle,
        SelectionOperation::Replace,
    ] {
        let current = format!("{:?}", ui.application.selection_operation);
        ui.choose("Click operation", &current, &format!("{operation:?}"))?;
        assert_eq!(ui.application.selection_operation, operation);
    }
    ui.click("X-Ray")?;
    assert!(!ui.application.selection_visible_only);
    ui.click("Visible")?;
    assert!(ui.application.selection_visible_only);
    ui.click("Clear")?;
    assert!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selected_vertex_scope()
            .is_empty()
    );

    ui.choose("Editable LOD", "LOD 0", "LOD 1 · 4 vertices · 2 faces")?;
    assert_eq!(ui.application.active_lod_index, 1);
    assert_eq!(
        ui.application.mesh.as_ref().ok_or("mesh")?.faces().count(),
        2
    );
    ui.choose("Editable LOD", "LOD 1", "LOD 0 · 3 vertices · 1 faces")?;
    assert_eq!(ui.application.active_lod_index, 0);
    assert_eq!(
        ui.application.mesh.as_ref().ok_or("mesh")?.faces().count(),
        1
    );
    assert!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selected_vertex_scope()
            .is_empty()
    );
    assert!(!ui.application.raw_primary_captured);
    Ok(())
}

#[test]
fn painted_bones_toggle_and_inspector_require_a_decoded_pab_hierarchy() -> TestResult {
    let document = cdmw_formats::decode_mesh(
        &cdmw_formats::synthetic::two_lod_pac(),
        cdmw_formats::MeshFormat::Pac,
    )?;
    let cancellation = cdmw_archive::CancellationToken::default();
    let mut meshes = crate::loader::build_lod_meshes(&document, &cancellation)?.into_iter();
    let mesh = meshes.next().ok_or("missing LOD0 working mesh")?;
    let skeleton = cdmw_formats::decode_pab(&cdmw_formats::synthetic::two_bone_pab())?;
    let mut application = LabApplication::new(None, None);
    application.install_loaded_mesh(crate::loader::LoadedMesh {
        path: PathBuf::from("character/model/cd_phw_00_body.pac"),
        document,
        mesh,
        other_lod_meshes: meshes.collect(),
        textures: Vec::new(),
        material_parameters: Vec::new(),
        material_factors: Vec::new(),
        skeleton: Some(crate::loader::LoadedSkeleton {
            label: "character/model/cd_phw_00.pab".to_owned(),
            document: skeleton,
            resolution_method: cdmw_asset_graph::ResolutionMethod::ProvenFamilyRule,
            archive_compression: Some(cdmw_archive::CompressionOutcome::Stored),
        }),
    });

    let mut ui = HeadlessUi::new(application, egui::vec2(1_280.0, 900.0));
    assert!(ui.reveal("Resolved skeleton context").is_ok());
    assert!(ui.reveal("character/model/cd_phw_00.pab").is_ok());
    assert!(
        ui.reveal("2 bones · 1 roots · depth 1 · 1 overlay segments")
            .is_ok()
    );
    ui.click("Bone hierarchy (2)")?;
    assert!(
        ui.reveal("#1 Spine · hash 11111112 · parent #0 Root · bind 0.0000, 1.0000, 0.0000")
            .is_ok()
    );
    assert!(!ui.application.show_bones);
    ui.click("Bones")?;
    assert!(ui.application.show_bones);
    ui.click("Bones")?;
    assert!(!ui.application.show_bones);
    Ok(())
}

#[test]
fn painted_topology_selection_commands_are_exact_and_undoable() -> TestResult {
    let mut vertex_application = lod_one_application()?;
    let corner = {
        let mesh = vertex_application.mesh.as_ref().ok_or("vertex mesh")?;
        mesh.vertices()
            .map(|(handle, _)| handle)
            .find(|handle| {
                mesh.vertex_neighbors(*handle)
                    .is_some_and(|neighbors| neighbors.len() == 2)
            })
            .ok_or("quad corner")?
    };
    vertex_application
        .mesh
        .as_mut()
        .ok_or("vertex mesh")?
        .set_selection(Selection {
            vertices: [corner].into_iter().collect(),
            ..Selection::default()
        })?;
    let vertex_baseline = vertex_application
        .mesh
        .as_ref()
        .ok_or("vertex mesh")?
        .structural_fingerprint();
    let mut vertex_ui = HeadlessUi::new(vertex_application, egui::vec2(1_280.0, 720.0));
    vertex_ui.click("Grow")?;
    assert_eq!(selected_count(&vertex_ui, SelectionDomain::Vertex)?, 3);
    assert_eq!(vertex_ui.application.history.undo_len(), 1);
    vertex_ui.click("Undo")?;
    let vertex_mesh = vertex_ui.application.mesh.as_ref().ok_or("vertex mesh")?;
    assert_eq!(vertex_mesh.selection.vertices.len(), 1);
    assert!(vertex_mesh.selection.vertices.contains(&corner));
    vertex_ui.click("Redo")?;
    vertex_ui.click("Shrink")?;
    let vertex_mesh = vertex_ui.application.mesh.as_ref().ok_or("vertex mesh")?;
    assert_eq!(vertex_mesh.selection.vertices.len(), 1);
    assert!(vertex_mesh.selection.vertices.contains(&corner));
    vertex_ui.click("Invert")?;
    let vertex_mesh = vertex_ui.application.mesh.as_ref().ok_or("vertex mesh")?;
    assert_eq!(vertex_mesh.selection.vertices.len(), 3);
    assert!(!vertex_mesh.selection.vertices.contains(&corner));
    assert_eq!(vertex_mesh.structural_fingerprint(), vertex_baseline);
    assert_eq!(vertex_ui.application.history.undo_len(), 3);

    let mut edge_ui = HeadlessUi::new(lod_one_application()?, egui::vec2(1_280.0, 720.0));
    edge_ui.click("All Edges")?;
    assert_eq!(edge_ui.application.selection_domain, SelectionDomain::Edge);
    let edge_mesh = edge_ui.application.mesh.as_ref().ok_or("edge mesh")?;
    assert_eq!(selected_count(&edge_ui, SelectionDomain::Edge)?, 5);
    assert!(edge_mesh.selection.vertices.is_empty() && edge_mesh.selection.faces.is_empty());
    assert_eq!(edge_ui.application.history.undo_len(), 1);
    edge_ui.click("Invert")?;
    assert_eq!(selected_count(&edge_ui, SelectionDomain::Edge)?, 0);
    edge_ui.click("Undo")?;
    assert_eq!(selected_count(&edge_ui, SelectionDomain::Edge)?, 5);
    edge_ui.click("Clear")?;
    assert_eq!(selected_count(&edge_ui, SelectionDomain::Edge)?, 0);
    assert_eq!(edge_ui.application.history.undo_len(), 2);
    edge_ui.click("Undo")?;
    assert_eq!(selected_count(&edge_ui, SelectionDomain::Edge)?, 5);

    let mut face_application = lod_one_application()?;
    let face = face_application
        .mesh
        .as_ref()
        .ok_or("face mesh")?
        .faces()
        .next()
        .map(|(handle, _)| handle)
        .ok_or("face")?;
    face_application
        .mesh
        .as_mut()
        .ok_or("face mesh")?
        .set_selection(Selection {
            faces: [face].into_iter().collect(),
            ..Selection::default()
        })?;
    let mut face_ui = HeadlessUi::new(face_application, egui::vec2(1_280.0, 720.0));
    face_ui.click("Face")?;
    face_ui.click("Grow")?;
    assert_eq!(selected_count(&face_ui, SelectionDomain::Face)?, 2);
    face_ui.click("Grow")?;
    assert_eq!(face_ui.application.history.undo_len(), 1);
    face_ui.click("Undo")?;
    face_ui.click("Shrink")?;
    assert_eq!(selected_count(&face_ui, SelectionDomain::Face)?, 0);
    assert_eq!(face_ui.application.history.undo_len(), 1);
    Ok(())
}

#[test]
fn painted_select_linked_stays_inside_the_seeded_component_and_is_undoable() -> TestResult {
    for (label, domain, expected_count) in [
        ("Vertex", SelectionDomain::Vertex, 4),
        ("Edge", SelectionDomain::Edge, 5),
        ("Face", SelectionDomain::Face, 2),
    ] {
        let mut application = lod_one_application()?;
        let mesh = application.mesh.as_mut().ok_or("mesh")?;
        let source_vertices = mesh
            .vertices()
            .map(|(handle, _)| handle)
            .collect::<HashSet<_>>();
        let source_faces = mesh
            .faces()
            .map(|(handle, _)| handle)
            .collect::<HashSet<_>>();
        mesh.duplicate_faces(&source_faces)?;
        let seed = match domain {
            SelectionDomain::Vertex => Selection {
                vertices: HashSet::from([*source_vertices.iter().next().ok_or("source vertex")?]),
                ..Selection::default()
            },
            SelectionDomain::Edge => {
                let edge = mesh
                    .edges()
                    .find(|(_, edge)| {
                        edge.vertices
                            .iter()
                            .all(|vertex| source_vertices.contains(vertex))
                    })
                    .map(|(handle, _)| handle)
                    .ok_or("source edge")?;
                Selection {
                    edges: HashSet::from([edge]),
                    ..Selection::default()
                }
            }
            SelectionDomain::Face => Selection {
                faces: HashSet::from([*source_faces.iter().next().ok_or("source face")?]),
                ..Selection::default()
            },
        };
        mesh.set_selection(seed.clone())?;
        let baseline = mesh.structural_fingerprint();
        let mut ui = HeadlessUi::new(application, egui::vec2(1_280.0, 720.0));
        ui.click(label)?;
        ui.click("Linked")?;
        assert_eq!(selected_count(&ui, domain)?, expected_count);
        assert_eq!(ui.application.history.undo_len(), 1);
        let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
        assert_eq!(mesh.structural_fingerprint(), baseline);
        match domain {
            SelectionDomain::Vertex => assert_eq!(mesh.selection.vertices, source_vertices),
            SelectionDomain::Edge => assert!(mesh.selection.edges.iter().all(|handle| {
                mesh.edge(*handle).is_some_and(|edge| {
                    edge.vertices
                        .iter()
                        .all(|vertex| source_vertices.contains(vertex))
                })
            })),
            SelectionDomain::Face => assert_eq!(mesh.selection.faces, source_faces),
        }
        ui.click("Undo")?;
        assert_eq!(ui.application.mesh.as_ref().ok_or("mesh")?.selection, seed);
        ui.click("Redo")?;
        assert_eq!(selected_count(&ui, domain)?, expected_count);
        ui.click("Linked")?;
        assert_eq!(ui.application.history.undo_len(), 1);
        assert!(ui.application.status.contains("made no change"));
    }
    Ok(())
}

#[test]
fn control_selected_shapes_and_domains_receive_coalesced_pointer_drags() -> TestResult {
    for (label, domain) in [
        ("Vertex", SelectionDomain::Vertex),
        ("Edge", SelectionDomain::Edge),
        ("Face", SelectionDomain::Face),
    ] {
        for tool in [
            SelectionTool::Click,
            SelectionTool::Brush,
            SelectionTool::Rectangle,
            SelectionTool::Lasso,
        ] {
            for visible in [true, false] {
                let mut ui = HeadlessUi::new(triangle_application()?, egui::vec2(1_280.0, 900.0));
                ui.scale_factor = 1.5;
                ui.click(label)?;
                ui.click(tool.label())?;
                ui.click(if visible { "Visible" } else { "X-Ray" })?;
                let center = ui.projected_point(domain)?;
                let points = match tool {
                    SelectionTool::Click => vec![center, center],
                    SelectionTool::Brush => {
                        vec![center + Vec2::new(-8.0, 0.0), center + Vec2::new(8.0, 0.0)]
                    }
                    SelectionTool::Rectangle => {
                        vec![center - Vec2::splat(12.0), center + Vec2::splat(12.0)]
                    }
                    SelectionTool::Lasso => vec![
                        center - Vec2::splat(12.0),
                        center + Vec2::new(12.0, -12.0),
                        center + Vec2::splat(12.0),
                        center + Vec2::new(-12.0, 12.0),
                        center - Vec2::splat(12.0),
                    ],
                };
                ui.drag(&points, PointerButton::Primary);
                let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
                let count = match domain {
                    SelectionDomain::Vertex => mesh.selection.vertices.len(),
                    SelectionDomain::Edge => mesh.selection.edges.len(),
                    SelectionDomain::Face => mesh.selection.faces.len(),
                };
                assert!(
                    count > 0,
                    "{domain:?} {tool:?} visible={visible}: {}",
                    ui.application.status
                );
                assert_eq!(ui.application.history.undo_len(), 1);
                assert!(!ui.application.raw_primary_captured);
                assert!(ui.application.selection_gesture.is_none());
                mesh.validate()?;
            }
        }
    }
    Ok(())
}

#[test]
fn topology_buttons_round_trip_the_painted_selection() -> TestResult {
    for (label, expected_faces, expected_new_submesh) in [
        ("Delete", 0, None),
        ("Subdivide", 4, None),
        ("Duplicate", 2, None),
        ("Duplicate as New Part", 2, Some(1)),
        ("Extrude", 7, None),
        ("Inset Individual", 7, None),
    ] {
        let mut ui = HeadlessUi::new(triangle_application()?, egui::vec2(1_280.0, 720.0));
        if label == "Extrude" {
            ui.application.extrude_distance = 0.25;
        } else if label == "Inset Individual" {
            ui.application.inset_amount = 0.25;
        }
        ui.click("All Faces")?;
        let source_vertices = ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .vertices()
            .map(|(handle, vertex)| (handle, vertex.clone()))
            .collect::<HashMap<_, _>>();
        let baseline = ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint();
        let selection = ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .clone();
        let source_face = if matches!(label, "Extrude" | "Inset Individual") {
            let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
            let handle = *selection.faces.iter().next().ok_or("selected face")?;
            Some(mesh.face(handle).cloned().ok_or("selected face")?)
        } else {
            None
        };
        ui.click(label)?;
        assert_eq!(
            ui.application.mesh.as_ref().ok_or("mesh")?.faces().count(),
            expected_faces
        );
        if let Some(expected_submesh) = expected_new_submesh {
            let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
            assert!(mesh.selection.faces.iter().all(|handle| {
                mesh.face(*handle)
                    .is_some_and(|face| face.submesh == expected_submesh && face.material == 0)
            }));
        }
        if matches!(label, "Extrude" | "Inset Individual") {
            let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
            for (handle, source) in &source_vertices {
                assert_eq!(mesh.vertex(*handle), Some(source));
            }
            assert_eq!(mesh.selection.faces.len(), 1);
        }
        if label == "Extrude" {
            let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
            let cap = mesh
                .face(*mesh.selection.faces.iter().next().ok_or("cap")?)
                .ok_or("cap")?;
            for (source_handle, cap_handle) in source_face
                .as_ref()
                .ok_or("source face")?
                .vertices
                .into_iter()
                .zip(cap.vertices)
            {
                let source = source_vertices.get(&source_handle).ok_or("source vertex")?;
                let direction = Vec3::from_array(source.normal)
                    .try_normalize()
                    .ok_or("source normal")?;
                let cap_vertex = mesh.vertex(cap_handle).ok_or("cap vertex")?;
                assert_eq!(
                    Vec3::from_array(cap_vertex.position),
                    Vec3::from_array(source.position) + direction * 0.25
                );
            }
        }
        if label == "Inset Individual" {
            let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
            let source_face = source_face.as_ref().ok_or("source face")?;
            let centroid = source_face
                .vertices
                .iter()
                .map(|handle| {
                    source_vertices
                        .get(handle)
                        .map(|vertex| Vec3::from_array(vertex.position))
                        .ok_or("source vertex")
                })
                .collect::<Result<Vec<_>, _>>()?
                .into_iter()
                .sum::<Vec3>()
                / 3.0;
            let cap = mesh
                .face(*mesh.selection.faces.iter().next().ok_or("cap")?)
                .ok_or("cap")?;
            for (source_handle, cap_handle) in source_face.vertices.into_iter().zip(cap.vertices) {
                let source = source_vertices.get(&source_handle).ok_or("source vertex")?;
                let cap_vertex = mesh.vertex(cap_handle).ok_or("cap vertex")?;
                assert_eq!(
                    Vec3::from_array(cap_vertex.position),
                    Vec3::from_array(source.position).lerp(centroid, 0.25)
                );
            }
        }
        let edited = ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint();
        assert_ne!(baseline, edited);
        ui.click("Undo")?;
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            baseline
        );
        assert_eq!(
            ui.application.mesh.as_ref().ok_or("mesh")?.selection,
            selection
        );
        ui.click("Redo")?;
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            edited
        );
        if let Some(expected_submesh) = expected_new_submesh {
            let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
            assert!(mesh.selection.faces.iter().all(|handle| {
                mesh.face(*handle)
                    .is_some_and(|face| face.submesh == expected_submesh && face.material == 0)
            }));
        }
        ui.application.mesh.as_ref().ok_or("mesh")?.validate()?;
    }

    let mut ui = HeadlessUi::new(triangle_application()?, egui::vec2(1_280.0, 720.0));
    ui.click("All Edges")?;
    let baseline = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    let selection = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .selection
        .clone();
    assert_eq!(selection.edges.len(), 3);
    ui.click("Subdivide Edges")?;
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    let edited = mesh.structural_fingerprint();
    assert_ne!(baseline, edited);
    assert_eq!(mesh.faces().count(), 4);
    assert_eq!(mesh.selection.edges.len(), 6);
    assert_eq!(ui.application.selection_domain, SelectionDomain::Edge);
    ui.click("Undo")?;
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    assert_eq!(mesh.structural_fingerprint(), baseline);
    assert_eq!(mesh.selection, selection);
    ui.click("Redo")?;
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    assert_eq!(mesh.structural_fingerprint(), edited);
    assert_eq!(mesh.selection.edges.len(), 6);
    mesh.validate()?;
    Ok(())
}

#[test]
fn camera_input_and_inspector_scrolling_keep_distinct_pointer_ownership() -> TestResult {
    for scale in [1.0, 1.5, 2.0] {
        let mut ui = HeadlessUi::new(two_lod_application()?, egui::vec2(1_280.0, 720.0));
        ui.scale_factor = scale;
        let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
        let center = Vec2::new(rectangle.center().x, rectangle.center().y);
        for button in [PointerButton::Secondary, PointerButton::Middle] {
            let before = ui.application.camera.revision();
            ui.drag(&[center, center + Vec2::new(30.0, -15.0)], button);
            assert!(ui.application.camera.revision() > before);
            assert!(!ui.application.raw_orbit_captured);
            assert!(!ui.application.raw_pan_captured);
        }
        let before = ui.application.camera.eye();
        ui.frame(vec![Event::PointerMoved(rectangle.center())]);
        ui.frame(vec![wheel_event(120.0)]);
        for _ in 0..16 {
            ui.frame(Vec::new());
        }
        assert_ne!(ui.application.camera.eye(), before);
        let before = ui.application.camera.revision();
        ui.frame(vec![
            key_event(egui::Key::F, true),
            key_event(egui::Key::F, false),
        ]);
        assert!(ui.application.camera.revision() > before);

        // Scrolling the tools must not zoom or start a mesh gesture underneath.
        let before = ui.application.camera.view_projection(rectangle);
        ui.scroll_inspector(-240.0);
        ui.scroll_inspector(240.0);
        assert_eq!(ui.application.camera.view_projection(rectangle), before);
        assert_eq!(ui.application.history.undo_len(), 0);
        assert!(ui.application.selection_gesture.is_none());
        assert!(ui.application.edit_gesture.is_none());
    }
    Ok(())
}

#[test]
fn resized_ui_frames_keep_projection_and_controls_inside_the_window() -> TestResult {
    let mut ui = HeadlessUi::new(two_lod_application()?, egui::vec2(1_440.0, 900.0));
    for size in [
        egui::vec2(1_920.0, 600.0),
        egui::vec2(800.0, 1_200.0),
        egui::vec2(1_000.0, 600.0),
    ] {
        ui.size = size;
        ui.frame(Vec::new());
        ui.frame(Vec::new());
        let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
        assert!(Rect::from_min_size(Pos2::ZERO, size).contains_rect(rectangle));
        assert!(rectangle.width() > 0.0 && rectangle.height() > 0.0);
        // Interaction builds the projection lazily for the current viewport.
        assert!(ui.application.ensure_projection(rectangle));
        let camera = &ui.application.camera;
        let center = camera.project(camera.target(), rectangle).ok_or("center")?;
        let right = camera
            .project(camera.target() + camera.right() * 0.25, rectangle)
            .ok_or("right")?;
        let up = camera
            .project(camera.target() + camera.up() * 0.25, rectangle)
            .ok_or("up")?;
        let x_pixels = right.screen.distance(center.screen);
        let y_pixels = up.screen.distance(center.screen);
        assert!((x_pixels - y_pixels).abs() < x_pixels.max(y_pixels) * 0.001);
        assert_eq!(
            ui.application
                .projection
                .as_ref()
                .ok_or("projection")?
                .rectangle,
            rectangle
        );
        ui.click("Grab")?;
        assert_eq!(ui.application.viewport_tool, ViewportTool::Grab);
        ui.reveal("Export Neutral OBJ…")?;
    }
    Ok(())
}

#[test]
fn tool_buttons_and_pointer_drags_produce_edits_and_exact_history() -> TestResult {
    for tool in [
        ViewportTool::Move,
        ViewportTool::Rotate,
        ViewportTool::Scale,
        ViewportTool::Grab,
        ViewportTool::Smooth,
        ViewportTool::Inflate,
        ViewportTool::Pinch,
    ] {
        let mut ui = HeadlessUi::new(triangle_application()?, egui::vec2(1_280.0, 900.0));
        ui.click("All Vertices")?;
        ui.click(tool.label())?;
        assert_eq!(ui.application.viewport_tool, tool);
        let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
        let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
        let baseline = mesh.structural_fingerprint();
        let selection = mesh.selection.clone();
        let pivot = OrbitCamera::selected_center(mesh).ok_or("pivot")?;
        let center = ui
            .application
            .camera
            .project(pivot, rectangle)
            .ok_or("center")?
            .screen;
        if tool.sculpt_tool().is_none() {
            assert!(
                ui.output.shapes.iter().any(|clipped| {
                    matches!(&clipped.shape, egui::Shape::Circle(circle)
                    if circle.fill == Color32::WHITE
                        && circle.center.distance(egui::pos2(center.x, center.y)) < 0.1)
                }),
                "{tool:?} did not paint its center gizmo"
            );
        }
        let (start, end) = if tool == ViewportTool::Rotate {
            let ring = rotation_ring(&ui.application.camera, pivot, GizmoAxis::Z, rectangle);
            (ring[0], ring[ring.len() / 4])
        } else if tool.sculpt_tool().is_some() {
            let point = ui.projected_point(SelectionDomain::Vertex)?;
            (point + Vec2::new(8.0, -4.0), point + Vec2::new(18.0, -9.0))
        } else {
            (center, center + Vec2::new(20.0, -8.0))
        };
        ui.drag(&[start, end], PointerButton::Primary);
        let edited = ui
            .application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint();
        assert_ne!(
            edited, baseline,
            "{tool:?} did not edit: {}",
            ui.application.status
        );
        assert_eq!(ui.application.history.undo_len(), 2, "{tool:?}");
        assert!(ui.application.edit_gesture.is_none());
        assert!(
            ui.application.deformation_reference.is_some(),
            "{tool:?} did not retain its preview-only deformation reference"
        );
        assert_eq!(
            ui.application
                .deformation_reference
                .as_ref()
                .map(|reference| reference.mesh.topology_generation),
            ui.application
                .mesh
                .as_ref()
                .map(|mesh| mesh.topology_generation),
            "{tool:?} retained a reference from another topology"
        );
        ui.click("Undo")?;
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            baseline
        );
        assert_eq!(
            ui.application.mesh.as_ref().ok_or("mesh")?.selection,
            selection
        );
        ui.click("Redo")?;
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            edited
        );
        ui.application.mesh.as_ref().ok_or("mesh")?.validate()?;
    }
    Ok(())
}

#[test]
fn escape_and_layout_resize_cancel_input_driven_edits_exactly() -> TestResult {
    for resize in [false, true] {
        let mut ui = HeadlessUi::new(triangle_application()?, egui::vec2(1_280.0, 900.0));
        ui.click("All Vertices")?;
        ui.click("Move")?;
        let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
        let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
        let baseline = mesh.structural_fingerprint();
        let selection = mesh.selection.clone();
        let pivot = OrbitCamera::selected_center(mesh).ok_or("pivot")?;
        let point = ui
            .application
            .camera
            .project(pivot, rectangle)
            .ok_or("projected pivot")?
            .screen;
        let start = egui::pos2(point.x, point.y);
        let end = start + egui::vec2(20.0, -8.0);
        ui.frame(vec![
            Event::PointerMoved(start),
            pointer_button(start, PointerButton::Primary, true),
        ]);
        ui.frame(vec![Event::PointerMoved(end)]);
        assert!(ui.application.edit_gesture.is_some());
        assert_ne!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            baseline
        );
        if resize {
            ui.size = egui::vec2(1_000.0, 600.0);
            ui.frame(Vec::new());
        } else {
            ui.frame(vec![
                key_event(egui::Key::Escape, true),
                key_event(egui::Key::Escape, false),
            ]);
        }
        ui.frame(vec![pointer_button(end, PointerButton::Primary, false)]);
        assert!(ui.application.edit_gesture.is_none());
        assert_eq!(ui.application.history.undo_len(), 1);
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            baseline
        );
        assert_eq!(
            ui.application.mesh.as_ref().ok_or("mesh")?.selection,
            selection
        );
        assert!(!ui.application.raw_primary_captured);
    }
    Ok(())
}

#[test]
fn pinch_moves_only_the_selected_vertex_toward_the_painted_brush_center() -> TestResult {
    let mut ui = HeadlessUi::new(triangle_application()?, egui::vec2(1_280.0, 900.0));
    ui.click("Vertex")?;
    ui.click("Click")?;
    let point = ui.projected_point(SelectionDomain::Vertex)?;
    ui.drag(&[point, point], PointerButton::Primary);
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    assert_eq!(mesh.selection.vertices.len(), 1);
    let selected = *mesh
        .selection
        .vertices
        .iter()
        .next()
        .ok_or("selected vertex")?;
    let baseline = mesh.structural_fingerprint();
    let positions = mesh
        .vertices()
        .map(|(handle, vertex)| (handle, vertex.position))
        .collect::<Vec<_>>();
    ui.click("Pinch")?;
    let center = point + Vec2::new(12.0, -6.0);
    let pointer = egui::pos2(center.x, center.y);
    ui.frame(vec![
        Event::PointerMoved(pointer),
        pointer_button(pointer, PointerButton::Primary, true),
    ]);
    assert!(ui.application.edit_gesture.is_some());
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    let edited = mesh.structural_fingerprint();
    assert_ne!(edited, baseline);
    for (handle, position) in positions {
        if handle != selected {
            assert_eq!(mesh.vertex(handle).ok_or("vertex")?.position, position);
        }
    }
    let rectangle = ui.application.viewport_rect.ok_or("viewport")?;
    let edited_point = ui
        .application
        .camera
        .project(
            Vec3::from_array(mesh.vertex(selected).ok_or("selected vertex")?.position),
            rectangle,
        )
        .ok_or("edited projection")?
        .screen;
    assert!(edited_point.distance(center) < point.distance(center));
    assert!(
        ui.output.shapes.iter().any(|clipped| {
            matches!(&clipped.shape, egui::Shape::Circle(circle)
            if (circle.radius - ui.application.brush_radius).abs() < 0.01
                && circle.center.distance(pointer) < 0.01
                && circle.stroke.color == Color32::from_rgb(80, 190, 255))
        }),
        "the brush circle is missing from the egui draw output"
    );
    // Releasing at the already-sampled point must not apply Pinch a second time.
    ui.frame(vec![pointer_button(pointer, PointerButton::Primary, false)]);
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        edited
    );
    assert_eq!(ui.application.history.undo_len(), 2); // selection, then Pinch
    ui.click("Undo")?;
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        baseline
    );
    Ok(())
}

fn total_edge_length(mesh: &WorkingMesh) -> Result<f32, Box<dyn std::error::Error>> {
    mesh.edges().try_fold(0.0, |total, (_, edge)| {
        let first = Vec3::from_array(
            mesh.vertex(edge.vertices[0])
                .ok_or("missing first edge vertex")?
                .position,
        );
        let second = Vec3::from_array(
            mesh.vertex(edge.vertices[1])
                .ok_or("missing second edge vertex")?
                .position,
        );
        Ok(total + first.distance(second))
    })
}

fn run_painted_smooth(passes: u32) -> Result<(f32, f32), Box<dyn std::error::Error>> {
    let mut ui = HeadlessUi::new(triangle_application()?, egui::vec2(1_280.0, 900.0));
    ui.click("Smooth")?;
    ui.choose("Falloff", "Smooth", "Linear")?;
    if passes != 1 {
        ui.choose("Smooth passes", "1 pass", &format_pass_count(passes))?;
    }
    assert_eq!(ui.application.brush_falloff, BrushFalloff::Linear);
    assert_eq!(ui.application.smooth_iterations, passes);
    ui.application.camera.zoom(-1_000.0);
    ui.application.projection = None;
    ui.application.brush_radius = 200.0;
    ui.frame(Vec::new());
    let point = ui.projected_point(SelectionDomain::Vertex)?;
    let pointer = egui::pos2(point.x, point.y);
    let baseline = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    let baseline_length = total_edge_length(ui.application.mesh.as_ref().ok_or("mesh")?)?;
    ui.frame(vec![
        Event::PointerMoved(pointer),
        pointer_button(pointer, PointerButton::Primary, true),
    ]);
    let gesture = ui
        .application
        .edit_gesture
        .as_ref()
        .ok_or("smooth gesture")?;
    assert!(gesture.sculpt_weights.len() > 1);
    assert!(
        gesture
            .sculpt_weights
            .values()
            .any(|weight| *weight > 0.0 && *weight < 1.0)
    );
    assert!(
        gesture
            .sculpt_weights
            .values()
            .any(|weight| (*weight - 1.0).abs() < f32::EPSILON)
    );
    ui.frame(vec![pointer_button(pointer, PointerButton::Primary, false)]);
    let edited = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    assert_ne!(edited, baseline);
    assert_eq!(ui.application.history.undo_len(), 1);
    let edited_length = total_edge_length(ui.application.mesh.as_ref().ok_or("mesh")?)?;
    ui.click("Undo")?;
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        baseline
    );
    ui.click("Redo")?;
    assert_eq!(
        ui.application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .structural_fingerprint(),
        edited
    );
    Ok((baseline_length, edited_length))
}

#[test]
fn sculpt_falloff_and_smooth_passes_are_painted_weighted_and_undoable() -> TestResult {
    let (baseline_length, one_pass_length) = run_painted_smooth(1)?;
    let (four_pass_baseline, four_pass_length) = run_painted_smooth(4)?;
    assert!((four_pass_baseline - baseline_length).abs() < 1.0e-6);
    assert!(one_pass_length < baseline_length);
    assert!(four_pass_length < one_pass_length);
    Ok(())
}

#[test]
fn disabled_edit_controls_do_not_activate_or_change_the_mesh() -> TestResult {
    let mut ui = HeadlessUi::new(triangle_application()?, egui::vec2(1_280.0, 720.0));
    let baseline = ui
        .application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .structural_fingerprint();
    for label in [
        "Move",
        "Rotate",
        "Scale",
        "Linked",
        "Subdivide Edges",
        "Duplicate as New Part",
        "Extrude",
        "Inset Individual",
        "Delete",
        "Subdivide",
        "Duplicate",
    ] {
        ui.click(label)?;
        assert_eq!(ui.application.viewport_tool, ViewportTool::Select);
        assert_eq!(
            ui.application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .structural_fingerprint(),
            baseline
        );
        assert_eq!(ui.application.history.undo_len(), 0);
    }
    Ok(())
}

fn wheel_event(distance: f32) -> Event {
    Event::MouseWheel {
        unit: egui::MouseWheelUnit::Point,
        delta: egui::vec2(0.0, distance),
        phase: egui::TouchPhase::Move,
        modifiers: egui::Modifiers::NONE,
    }
}

fn key_event(key: egui::Key, pressed: bool) -> Event {
    Event::Key {
        key,
        physical_key: None,
        pressed,
        repeat: false,
        modifiers: egui::Modifiers::NONE,
    }
}

#[test]
fn dense_face_selection_uses_a_fill_without_radiating_triangle_outlines() -> TestResult {
    let mut application = triangle_application()?;
    for _ in 0..6 {
        let selected = if application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .faces
            .is_empty()
        {
            application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .faces()
                .map(|(handle, _)| handle)
                .collect()
        } else {
            application
                .mesh
                .as_ref()
                .ok_or("mesh")?
                .selection
                .faces
                .clone()
        };
        application
            .mesh
            .as_mut()
            .ok_or("mesh")?
            .subdivide_faces(&selected)?;
    }
    assert_eq!(
        application
            .mesh
            .as_ref()
            .ok_or("mesh")?
            .selection
            .faces
            .len(),
        4096
    );
    let ui = HeadlessUi::new(application, egui::vec2(1_280.0, 720.0));
    let selection_colour = ui.application.overlay_selection_colour;
    let face_fill = Color32::from_rgba_unmultiplied(
        selection_colour.r(),
        selection_colour.g(),
        selection_colour.b(),
        72,
    );
    let face_meshes = ui
        .output
        .shapes
        .iter()
        .filter_map(|clipped| match &clipped.shape {
            egui::Shape::Mesh(mesh)
                if !mesh.vertices.is_empty()
                    && mesh.vertices.iter().all(|vertex| vertex.color == face_fill) =>
            {
                Some(mesh)
            }
            _ => None,
        })
        .collect::<Vec<_>>();
    assert!(
        face_meshes.is_empty(),
        "faces must not bypass mesh depth through egui"
    );
    let positions = &ui
        .application
        .face_selection_overlay
        .as_ref()
        .ok_or("face highlight")?
        .positions;
    assert_eq!(
        positions.len(),
        4096 * 3,
        "large selections must retain every filled face"
    );
    assert!(positions.iter().flatten().all(|value| value.is_finite()));
    assert!(ui.output.shapes.iter().all(|clipped| {
        !matches!(&clipped.shape, egui::Shape::LineSegment { stroke, .. }
            if stroke.color == selection_colour)
    }));
    assert!(ui.output.shapes.iter().all(|clipped| {
        !matches!(&clipped.shape, egui::Shape::Path(path)
            if path.closed
                && (path.fill == face_fill
                    || path.stroke.color
                        == egui::epaint::ColorMode::Solid(selection_colour)))
    }));
    Ok(())
}

#[test]
fn sparse_face_selection_uses_depth_geometry_without_mitered_screen_edges() -> TestResult {
    let mut application = triangle_application()?;
    let face = application
        .mesh
        .as_ref()
        .ok_or("mesh")?
        .faces()
        .next()
        .map(|(handle, _)| handle)
        .ok_or("face")?;
    application
        .mesh
        .as_mut()
        .ok_or("mesh")?
        .set_selection(Selection {
            faces: HashSet::from([face]),
            ..Selection::default()
        })?;
    let ui = HeadlessUi::new(application, egui::vec2(1_280.0, 720.0));
    let selection_colour = ui.application.overlay_selection_colour;
    let face_fill = Color32::from_rgba_unmultiplied(
        selection_colour.r(),
        selection_colour.g(),
        selection_colour.b(),
        72,
    );
    let fill_triangles = ui
        .output
        .shapes
        .iter()
        .filter_map(|clipped| match &clipped.shape {
            egui::Shape::Mesh(mesh)
                if !mesh.vertices.is_empty()
                    && mesh.vertices.iter().all(|vertex| vertex.color == face_fill) =>
            {
                Some(mesh.triangles().count())
            }
            _ => None,
        })
        .sum::<usize>();
    let independent_edges = ui
        .output
        .shapes
        .iter()
        .filter(|clipped| {
            matches!(&clipped.shape, egui::Shape::LineSegment { stroke, .. }
                if stroke.color == selection_colour
                    && (stroke.width - ui.application.overlay_wire_width).abs() < 0.01)
        })
        .count();
    assert_eq!(fill_triangles, 0);
    assert_eq!(independent_edges, 0);
    let mesh = ui.application.mesh.as_ref().ok_or("mesh")?;
    let expected = mesh
        .face(face)
        .ok_or("selected face")?
        .vertices
        .iter()
        .map(|handle| mesh.vertex(*handle).expect("face vertex").position)
        .collect::<Vec<_>>();
    assert_eq!(
        ui.application
            .face_selection_overlay
            .as_ref()
            .ok_or("face highlight")?
            .positions,
        expected
    );
    assert!(ui.output.shapes.iter().all(|clipped| {
        !matches!(&clipped.shape, egui::Shape::Path(path)
            if path.closed
                && (path.fill == face_fill
                    || path.stroke.color
                        == egui::epaint::ColorMode::Solid(selection_colour)))
    }));
    Ok(())
}

#[test]
fn inspector_paints_loaded_texture_relationship_provenance() -> TestResult {
    let document = cdmw_formats::decode_mesh(
        &cdmw_formats::synthetic::triangle_pam("fallback.dds"),
        cdmw_formats::MeshFormat::Pam,
    )?;
    let mesh = WorkingMesh::from_document(&document)?;
    let base_bytes = cdmw_texture::synthetic::rgba8_checker_dds();
    let base_metadata =
        cdmw_texture::inspect_dds(&base_bytes, cdmw_texture::TextureRole::BaseColor)?;
    let glossiness_bytes = cdmw_texture::synthetic::rgba8_checker_dds();
    let glossiness_metadata =
        cdmw_texture::inspect_dds(&glossiness_bytes, cdmw_texture::TextureRole::Glossiness)?;
    let flow_bytes = cdmw_texture::synthetic::rgba8_checker_dds();
    let flow_metadata = cdmw_texture::inspect_dds(&flow_bytes, cdmw_texture::TextureRole::Flow)?;
    let layer_mask_bytes = cdmw_texture::synthetic::rgba8_checker_dds();
    let layer_mask_metadata =
        cdmw_texture::inspect_dds(&layer_mask_bytes, cdmw_texture::TextureRole::LayerMask)?;
    let mut application = LabApplication::new(None, None);
    application.install_loaded_mesh(crate::loader::LoadedMesh {
        path: PathBuf::from("character/model/body.pam"),
        document,
        mesh,
        other_lod_meshes: Vec::new(),
        textures: vec![
            crate::loader::LoadedTexture {
                label: "character/texture/body.dds".to_owned(),
                metadata: base_metadata,
                bytes: base_bytes.into(),
                role: cdmw_texture::TextureRole::BaseColor,
                requested_reference: "character/texture/body.dds".to_owned(),
                parameter_name: Some("_baseColorTexture".to_owned()),
                sidecar_label: Some("character/modelproperty/body.pam_xml".to_owned()),
                resolution_method: cdmw_asset_graph::ResolutionMethod::ExplicitVirtualPath,
                archive_compression: Some(cdmw_archive::CompressionOutcome::PartialDds),
                material_indices_by_lod: vec![vec![0]],
            },
            crate::loader::LoadedTexture {
                label: "character/texture/body_gloss.dds".to_owned(),
                metadata: glossiness_metadata,
                bytes: glossiness_bytes.into(),
                role: cdmw_texture::TextureRole::Glossiness,
                requested_reference: "character/texture/body_gloss.dds".to_owned(),
                parameter_name: Some("_glossinessTexture".to_owned()),
                sidecar_label: Some("character/modelproperty/body.pam_xml".to_owned()),
                resolution_method: cdmw_asset_graph::ResolutionMethod::ExplicitVirtualPath,
                archive_compression: Some(cdmw_archive::CompressionOutcome::Stored),
                material_indices_by_lod: vec![vec![0]],
            },
            crate::loader::LoadedTexture {
                label: "character/texture/body_f.dds".to_owned(),
                metadata: flow_metadata,
                bytes: flow_bytes.into(),
                role: cdmw_texture::TextureRole::Flow,
                requested_reference: "character/texture/body_f.dds".to_owned(),
                parameter_name: Some("_flowTexture".to_owned()),
                sidecar_label: Some("character/modelproperty/body.pam_xml".to_owned()),
                resolution_method: cdmw_asset_graph::ResolutionMethod::ExplicitVirtualPath,
                archive_compression: Some(cdmw_archive::CompressionOutcome::Stored),
                material_indices_by_lod: vec![vec![0]],
            },
            crate::loader::LoadedTexture {
                label: "character/texture/body_mg.dds".to_owned(),
                metadata: layer_mask_metadata,
                bytes: layer_mask_bytes.into(),
                role: cdmw_texture::TextureRole::LayerMask,
                requested_reference: "character/texture/body_mg.dds".to_owned(),
                parameter_name: Some("_detailMaskTexture".to_owned()),
                sidecar_label: Some("character/modelproperty/body.pam_xml".to_owned()),
                resolution_method: cdmw_asset_graph::ResolutionMethod::ExplicitVirtualPath,
                archive_compression: Some(cdmw_archive::CompressionOutcome::Stored),
                material_indices_by_lod: vec![vec![0]],
            },
        ],
        material_parameters: vec![
            crate::loader::LoadedMaterialParameter {
                sidecar_label: "character/modelproperty/body.pam_xml".to_owned(),
                parameter: cdmw_texture::MaterialParameter {
                    wrapper_type: "SkinnedMeshMaterialWrapper".to_owned(),
                    submesh_name: "triangle".to_owned(),
                    material_name: "material".to_owned(),
                    parameter_type: "MaterialParameterFloat".to_owned(),
                    parameter_name: "_screenSpaceDisplacementScale".to_owned(),
                    raw_value: Some("0.09".to_owned()),
                    attributes: vec![("_value".to_owned(), "0.09".to_owned())],
                    kind: cdmw_texture::MaterialParameterKind::Float,
                    confidence: cdmw_texture::MaterialParameterConfidence::Explicit,
                },
                material_indices_by_lod: vec![vec![0]],
                preview_semantic: Some("Height scale"),
            },
            crate::loader::LoadedMaterialParameter {
                sidecar_label: "character/modelproperty/body.pam_xml".to_owned(),
                parameter: cdmw_texture::MaterialParameter {
                    wrapper_type: "SkinnedMeshMaterialWrapper".to_owned(),
                    submesh_name: "triangle".to_owned(),
                    material_name: "material".to_owned(),
                    parameter_type: "MaterialParameterColor".to_owned(),
                    parameter_name: "_emissiveColor".to_owned(),
                    raw_value: Some("#204060ff".to_owned()),
                    attributes: vec![("_value".to_owned(), "#204060ff".to_owned())],
                    kind: cdmw_texture::MaterialParameterKind::Color,
                    confidence: cdmw_texture::MaterialParameterConfidence::Explicit,
                },
                material_indices_by_lod: vec![vec![0]],
                preview_semantic: Some("Emissive color"),
            },
            crate::loader::LoadedMaterialParameter {
                sidecar_label: "character/modelproperty/body.pam_xml".to_owned(),
                parameter: cdmw_texture::MaterialParameter {
                    wrapper_type: "SkinnedMeshMaterialWrapper".to_owned(),
                    submesh_name: "triangle".to_owned(),
                    material_name: "material".to_owned(),
                    parameter_type: "MaterialParameterFloat".to_owned(),
                    parameter_name: "_roughness".to_owned(),
                    raw_value: Some("0.75".to_owned()),
                    attributes: vec![("_value".to_owned(), "0.75".to_owned())],
                    kind: cdmw_texture::MaterialParameterKind::Float,
                    confidence: cdmw_texture::MaterialParameterConfidence::Explicit,
                },
                material_indices_by_lod: vec![vec![0]],
                preview_semantic: Some("Roughness factor"),
            },
            crate::loader::LoadedMaterialParameter {
                sidecar_label: "character/modelproperty/body.pam_xml".to_owned(),
                parameter: cdmw_texture::MaterialParameter {
                    wrapper_type: "SkinnedMeshMaterialWrapper".to_owned(),
                    submesh_name: "triangle".to_owned(),
                    material_name: "material".to_owned(),
                    parameter_type: "MaterialParameterBoolean".to_owned(),
                    parameter_name: "_alphaTest".to_owned(),
                    raw_value: Some("true".to_owned()),
                    attributes: vec![("_value".to_owned(), "true".to_owned())],
                    kind: cdmw_texture::MaterialParameterKind::Boolean,
                    confidence: cdmw_texture::MaterialParameterConfidence::Explicit,
                },
                material_indices_by_lod: vec![vec![0]],
                preview_semantic: Some("Alpha cutout"),
            },
        ],
        material_factors: vec![crate::loader::LoadedMaterialFactors {
            shader_controls: None,
            sidecar_label: "character/modelproperty/body.pam_xml".to_owned(),
            emissive_color: Some([32.0 / 255.0, 64.0 / 255.0, 96.0 / 255.0]),
            emissive_intensity: Some(2.5),
            emission_animation: None,
            emission_reveal: None,
            roughness: Some(0.75),
            metalness: Some(0.5),
            specular: Some(0.9),
            height_scale: Some(0.09),
            texture_tint: None,
            base_tint_strength: None,
            glow_surface_color: None,
            alpha_cutoff: Some(0.08),
            alpha_blend: None,
            opacity: None,
            translucency: None,
            translucency_surface: None,
            gltf_metallic_roughness: None,
            hair_anisotropy: Some(true),
            layer_mask_channel: Some(2),
            skin_detail_scale: None,
            skin_detail_opacity: None,
            material_indices_by_lod: vec![vec![0]],
        }],
        skeleton: None,
    });
    let mut ui = HeadlessUi::new(application, egui::vec2(1_280.0, 900.0));
    assert!(ui.reveal("Resolved material textures").is_ok());
    assert!(ui.reveal("character/texture/body.dds").is_ok());
    assert!(
        ui.reveal(
            "Role BaseColor · Reference character/texture/body.dds · Resolved via ExplicitVirtualPath · Parameter _baseColorTexture · Sidecar character/modelproperty/body.pam_xml · Archive decode Partial DDS"
        )
        .is_ok()
    );
    assert!(ui.reveal("Material ranges LOD0: 0").is_ok());
    assert!(ui.reveal("character/texture/body_gloss.dds").is_ok());
    assert!(
        ui.reveal(
            "Role Glossiness · Reference character/texture/body_gloss.dds · Resolved via ExplicitVirtualPath · Parameter _glossinessTexture · Sidecar character/modelproperty/body.pam_xml · Archive decode Stored"
        )
        .is_ok()
    );
    assert!(ui.reveal("character/texture/body_f.dds").is_ok());
    assert!(
        ui.reveal(
            "Role Flow · Reference character/texture/body_f.dds · Resolved via ExplicitVirtualPath · Parameter _flowTexture · Sidecar character/modelproperty/body.pam_xml · Archive decode Stored"
        )
        .is_ok()
    );
    assert!(
        ui.reveal("Renderer: approximate material preview (not Crimson Desert shader parity)")
            .is_ok()
    );
    assert!(ui.reveal("character/texture/body_mg.dds").is_ok());
    assert!(
        ui.reveal(
            "Role LayerMask · Reference character/texture/body_mg.dds · Resolved via ExplicitVirtualPath · Parameter _detailMaskTexture · Sidecar character/modelproperty/body.pam_xml · Archive decode Stored"
        )
        .is_ok()
    );
    assert!(ui.reveal("Prepared material factors").is_ok());
    assert!(
        ui.reveal(
            "emissive color 0.125, 0.251, 0.376 · emissive intensity 2.500 · roughness 0.750 · metalness 0.500 · specular 0.900 · height scale 0.090 · alpha cutout enabled · cutoff 0.080 · hair Flow family qualified · layer mask channel B"
        )
            .is_ok()
    );
    assert!(ui.reveal("Preserved material parameters (4)").is_ok());
    ui.click("Preserved material parameters (4)")?;
    assert!(ui.reveal("_emissiveColor · Color").is_ok());
    assert!(ui.reveal("Value #204060ff").is_ok());
    assert!(
        ui.reveal(
            "Emissive color candidate; sampled only for non-conflicting ownership with a bound emissive texture"
        )
        .is_ok()
    );
    assert!(ui.reveal("_roughness · Float").is_ok());
    assert!(
        ui.reveal(
            "Roughness factor candidate; sampled only for non-conflicting material ownership"
        )
        .is_ok()
    );
    assert!(ui.reveal("_screenSpaceDisplacementScale · Float").is_ok());
    assert!(
        ui.reveal("Height scale candidate; sampled only for non-conflicting material ownership")
            .is_ok()
    );
    assert!(ui.reveal("_alphaTest · Boolean").is_ok());
    assert!(
        ui.reveal("Alpha cutout candidate; sampled only for non-conflicting material ownership")
            .is_ok()
    );
    Ok(())
}

#[test]
fn translucency_controls_send_selected_parts_and_restore_without_changing_geometry() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1100.0),
    );
    let before = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    ui.application.cdmw_state["translucency"] = json!({
        "available": true, "parts": [
            {"index": 0, "id": "a", "translucency": null},
            {"index": 1, "id": "b", "translucency": [0.25, 0.75]}
        ]
    });
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Translucency (experimental)")?;
    ui.settle_layout();
    let actions = ui.actions_from_click("Apply translucency")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_translucency", arguments, .. }
        if arguments == &json!({"part_ids": ["b"], "translucency": [0.25, 0.75], "translucency_surface": null})
    )));
    ui.application.cdmw_pending_request = None;
    ui.click("Advanced")?;
    ui.type_number_in_row("Thickness", 0.25, "0.625")?;
    let actions = ui.actions_from_click("Apply translucency")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_translucency", arguments, .. }
        if arguments["translucency"][0] == json!(0.625)
    )));
    ui.application.cdmw_pending_request = None;
    ui.click("Custom")?;
    ui.click("Dense absorption")?;
    let actions = ui.actions_from_click("Apply translucency")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_translucency", arguments, .. }
        if arguments == &json!({"part_ids": ["b"], "translucency": [1.0, 1.0], "translucency_surface": null})
    )));
    ui.application.cdmw_pending_request = None;
    ui.click("Source surface")?;
    ui.click("Low-shine translucent")?;
    let actions = ui.actions_from_click("Apply translucency")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_translucency", arguments, .. }
        if arguments["part_ids"] == json!(["b"])
            && arguments["translucency"] == json!([1.0, 1.0])
            && (arguments["translucency_surface"][0].as_f64().unwrap() - 0.9).abs() < 1e-6
            && arguments["translucency_surface"][1] == json!(0.0)
    )));
    ui.application.cdmw_pending_request = None;
    let actions = ui.actions_from_click("Restore material")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_translucency", arguments, .. }
        if arguments == &json!({"part_ids": ["b"], "reset": true})
    )));
    ui.application.cdmw_pending_request = None;
    ui.click("Parts")?;
    ui.click("None")?;
    assert!(!has_host_command(
        &ui.actions_from_click("Apply translucency")?,
        "replacement_translucency"
    ));
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        before
    );
    Ok(())
}

#[test]
fn translucency_controls_start_from_authored_source_values() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1100.0),
    );
    ui.application.cdmw_state["translucency"] = json!({
        "available": true, "parts": [
            {"index": 0, "id": "a", "translucency": null, "authored_translucency": [0.125, 0.75]},
            {"index": 1, "id": "b", "translucency": null, "authored_translucency": null}
        ]
    });
    ui.settle_layout();
    ui.click("0: Part A")?;
    ui.click("Translucency (experimental)")?;
    ui.settle_layout();
    let actions = ui.actions_from_click("Apply translucency")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_translucency", arguments, .. }
        if arguments == &json!({"part_ids": ["a"], "translucency": [0.125, 0.75], "translucency_surface": null})
    )));
    Ok(())
}

#[test]
fn emission_controls_send_selected_parts_and_restore() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1600.0),
    );
    let before = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    let emission = json!({"color": [1.0, 0.5, 0.25], "intensity": 6.125,
        "animation": {"flow_u": 0.5, "flow_v": 0.25, "pulse_frequency": 2.0, "pulse_minimum": 0.25},
        "rgb": null});
    ui.application.cdmw_state["emission"] = json!({"available": true, "parts": [
        {"index": 0, "id": "a", "emission": null}, {"index": 1, "id": "b", "emission": emission}]});
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Glow (experimental)")?;
    ui.settle_layout();
    let actions = ui.actions_from_click("Apply glow")?;
    let actual = actions.iter().find_map(|action| match action {
        UiAction::CdmwCommand {
            command: "replacement_emission",
            arguments,
            ..
        } => Some(arguments.clone()),
        _ => None,
    });
    assert_eq!(
        actual,
        Some(json!({"part_ids": ["b"], "emission": emission}))
    );
    ui.application.cdmw_pending_request = None;
    ui.click("RGB")?;
    ui.type_number_in_row("R", 1.0, "0.375")?;
    // Clicking outside commits the colour field before applying the material.
    ui.click("Glow colour")?;
    ui.type_number_in_row("Strength", 6.125, "7.375")?;
    let actions = ui.actions_from_click("Apply glow")?;
    assert!(
        actions.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_emission", arguments, .. }
            if arguments["emission"]["intensity"] == json!(7.375)
                && arguments["emission"]["color"] == json!([0.375, 0.5, 0.25])
        )),
        "{:?}",
        actions
            .iter()
            .filter_map(|action| match action {
                UiAction::CdmwCommand { arguments, .. } => Some(arguments),
                _ => None,
            })
            .collect::<Vec<_>>()
    );
    ui.application.cdmw_pending_request = None;
    ui.click("Use RGB glow map")?;
    let actions = ui.actions_from_click("Apply glow")?;
    assert!(actions.iter().any(|action| matches!(action, UiAction::CdmwCommand { command: "replacement_emission", arguments, .. }
        if arguments["emission"]["rgb"]["reveal"] == json!(1.0) && arguments["part_ids"] == json!(["b"]))));
    ui.application.cdmw_pending_request = None;
    let actions = ui.actions_from_click("Restore glow")?;
    assert!(actions.iter().any(|action| matches!(action, UiAction::CdmwCommand { command: "replacement_emission", arguments, .. }
        if arguments == &json!({"part_ids": ["b"], "reset": true}))));
    ui.application.cdmw_pending_request = None;
    ui.click("Parts")?;
    ui.click("None")?;
    assert!(!has_host_command(
        &ui.actions_from_click("Apply glow")?,
        "replacement_emission"
    ));
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        before
    );
    Ok(())
}

#[test]
fn material_colour_controls_send_selected_parts_restore_rows_and_refuse_mixed_materials()
-> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1600.0),
    );
    let before = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    let rows = json!([
        {"name": "_tintColorR", "label": "Tint (red mask)", "original": "#F7C6AC", "alpha": 255},
        {"name": "_tintColorG", "label": "Tint (green mask)", "original": "#EAD2AB", "alpha": 235}]);
    ui.application.cdmw_state["material_colours"] = json!({"available": true, "parts": [
        {"index": 0, "id": "a", "name": "Part A", "material": "cloth", "shared": ["a"], "rows": rows,
         "blocked": "", "material_colours": null},
        {"index": 1, "id": "b", "name": "Part B", "material": "plate", "shared": ["b"], "rows": rows, "blocked": "",
         "material_colours": {"_tintColorR": "#102030", "_tintColorG": "#405060"}}]});
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Material colours")?;
    ui.settle_layout();
    // Saved colours are marked; applying them unchanged sends nothing.
    assert!(ui.label_rect("Tint (red mask) *").is_some());
    assert!(!has_host_command(
        &ui.actions_from_click("Apply colours")?,
        "replacement_material_colours"
    ));
    let actions = ui.actions_from_click("Restore original colours")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_material_colours", arguments, .. }
        if arguments == &json!({"part_ids": ["b"], "reset": true}))));
    ui.application.cdmw_pending_request = None;
    // One row back to its original: the other edit is what is sent.
    ui.click("Original")?;
    let actions = ui.actions_from_click("Apply colours")?;
    assert!(
        actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_material_colours", arguments, .. }
        if arguments == &json!({"part_ids": ["b"], "colours": {"_tintColorG": "#405060"}})
            || arguments == &json!({"part_ids": ["b"], "colours": {"_tintColorR": "#102030"}}))),
        "{actions:?}"
    );
    ui.application.cdmw_pending_request = None;
    // Two materials at once cannot share one set of colours.
    ui.click("Parts")?;
    ui.click("All")?;
    assert!(ui.label_rect("The selected parts use different materials. Select parts that share one material to change its colours.").is_some());
    assert!(!has_host_command(
        &ui.actions_from_click("Apply colours").unwrap_or_default(),
        "replacement_material_colours"
    ));
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        before
    );
    Ok(())
}

/// Frames until the inspector's commit delay has passed; returns the last actions
/// it produced since the previous call, which is the commit when there was one.
fn settled_shader_actions(ui: &mut HeadlessUi) -> Vec<UiAction> {
    ui.settle_layout();
    std::mem::take(&mut ui.last_actions)
}

fn veil_shader_state() -> Value {
    let base = [
        11.0, 1.0, 0.0, 0.0, 0.3, 0.727, 0.516, 0.901, 0.27, 1.0, 0.0, 0.851, 0.851, 0.851, 1.0,
    ];
    let mut preview_base = vec![0.0; 32];
    preview_base[..base.len()].copy_from_slice(&base);
    json!({"available": true, "static": false,
        "catalogue": [{"shader": "SkinnedMeshTransparency", "label": "Sheer net veil (experimental)", "note": "Net veil.",
            "fields": [
                {"name": "_netPitch", "label": "Net spacing", "default": [0.5], "minimum": 0.0, "maximum": 1.0, "integer": false},
                {"name": "_netThread", "label": "Thread thickness", "default": [0.5], "minimum": 0.0, "maximum": 1.0, "integer": false},
                {"name": "_glow", "label": "Backlight glow", "default": [0.65], "minimum": 0.0, "maximum": 1.0, "integer": false},
                {"name": "_sheen", "label": "Sheen", "default": [0.22], "minimum": 0.0, "maximum": 1.0, "integer": false},
                {"name": "_uvScale", "label": "Thread map scale", "default": [1.0], "minimum": 0.0, "maximum": 1.0, "integer": false},
                {"name": "_screenSpaceDisplacementScale", "label": "Thread width scale", "default": [1.0], "minimum": 0.0, "maximum": 4.0, "integer": false},
                {"name": "_detailScreenSpaceDisplacementScale", "label": "Lace strength", "default": [0.0], "minimum": 0.0, "maximum": 4.0, "integer": false},
                {"name": "_dyeingColor", "label": "Veil colour RGB", "default": [1.0, 1.0, 1.0], "minimum": 0.0, "maximum": 1.0, "integer": false}],
            "extras": [
                {"name": "veilDetailRepeat", "label": "Lace repeat X / Y", "default": [1.0, 1.0], "minimum": 1.0, "maximum": 255.0},
                {"name": "veilDetailOffset", "label": "Lace offset X / Y", "default": [0.0, 0.0], "minimum": 0.0, "maximum": 1.0},
                {"name": "veilDetailRotation", "label": "Lace rotation (degrees)", "default": [0.0], "minimum": -180.0, "maximum": 180.0}
            ],
            "presets": [{"label": "Wedding veil A", "values": {"_netPitch": [0.334], "_netThread": [0.538], "_glow": [0.443], "_sheen": [0.625]}}]}],
        "parts": [{"index": 1, "id": "b", "name": "Part B", "shader_controls": null,
            "source_shader": "SkinnedMeshTransparency", "shader_options": {"SkinnedMeshTransparency": ""},
            "authored": [{"shader": "SkinnedMeshTransparency",
                "fields": {"SkinnedMeshTransparency": {"_netPitch": [0.3], "_netThread": [0.727], "_glow": [0.5164705882352941], "_sheen": [0.901], "_uvScale": [0.27]}},
                "textures": {"_heightTexture": "character/texture/cd_phw_00_hel_00_0219_disp.dds"},
                "variants": ["1"], "slot": 2,
                "rows": [
                    {"kind": "Texture", "name": "_heightTexture", "item_id": "4", "index": 3, "value": "character/texture/cd_phw_00_hel_00_0219_disp.dds"},
                    {"kind": "Float", "name": "_netThread", "item_id": "3127355417559038", "index": 6, "value": "0.727000"}]}],
            "source": {"path": "character/modelproperty/1_pc/2_phw/armor/1_helm/cd_phw_00_hel_00_0219.pac_xml",
                "part": "cd_phw_00_hel_00_0219", "viewport_slot": 2},
            "preview_base": {"SkinnedMeshTransparency": preview_base}}]})
}

#[test]
fn shader_panel_names_its_source_and_its_inspection_aids_change_only_the_viewport() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 2200.0),
    );
    let before = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    ui.application.cdmw_state["shader_controls"] = veil_shader_state();
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Shader experiments")?;
    ui.settle_layout();
    // Where the Original values come from, down to the rows as the file writes them.
    ui.reveal("Material file: cd_phw_00_hel_00_0219.pac_xml")?;
    ui.reveal("Part cd_phw_00_hel_00_0219: material wrapper 3 in that file.")?;
    ui.click("Source material rows")?;
    ui.reveal("0.727000")?;
    ui.reveal("_netThread")?;

    // The selection fill is withheld while the panel is open, and comes back on request.
    assert_eq!(
        ui.application.material_inspection,
        MaterialInspection::default()
    );
    ui.application.cdmw_shader_panel_shown.set(true);
    ui.application.refresh_face_selection_overlay();
    assert!(ui.application.face_selection_overlay.is_none());
    ui.click("Hide the selection highlight while this panel is open")?;
    assert!(!ui.application.material_inspection.hide_selection);
    ui.application.cdmw_shader_panel_shown.set(true);
    ui.application.refresh_face_selection_overlay();
    assert!(ui.application.face_selection_overlay.is_some());

    // A placed light is fixed in the scene: behind means away from the camera.
    assert!(ui.label_rect("Light strength").is_none());
    ui.click("Behind")?;
    let light = ui
        .application
        .material_inspection
        .light
        .expect("placed light");
    assert_eq!(
        ui.application.material_inspection.placement,
        LightPlacement::Behind
    );
    assert!((light.iter().map(|axis| axis * axis).sum::<f32>() - 1.0).abs() < 1.0e-4);
    ui.reveal("Light strength")?;
    ui.click("Follow camera")?;
    assert_eq!(ui.application.material_inspection.light, None);

    ui.click("3840 x 2160")?;
    assert_eq!(
        ui.application.material_inspection.veil_screen,
        VeilScreen::Uhd2160
    );

    // None of it reaches the host or the mesh.
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        before
    );
    assert!(!has_host_command(
        &settled_shader_actions(&mut ui),
        "replacement_shader_controls"
    ));
    // No saved shader change yet, so there is no original to compare against.
    assert!(ui.label_rect("Show original material").is_none());
    Ok(())
}

#[test]
fn light_placements_follow_the_view_they_were_picked_in() {
    let (toward, right, up) = ([0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]);
    assert_eq!(LightPlacement::Camera.direction(toward, right, up), None);
    let behind = LightPlacement::Behind.direction(toward, right, up).unwrap();
    assert!(behind[2] < -0.9 && behind[1] > 0.0);
    let front = LightPlacement::Front.direction(toward, right, up).unwrap();
    assert!(front[2] > 0.9);
    let side = LightPlacement::Side.direction(toward, right, up).unwrap();
    assert!(side[0] > 0.9);
    assert!(LightPlacement::Above.direction(toward, right, up).unwrap()[1] > 0.9);
    // The game's factor on the net pitch: 2 * sqrt(3840 * 2160 / pixels).
    assert_eq!(VeilScreen::Hd1080.spacing_factor(), 4.0);
    assert_eq!(VeilScreen::Uhd2160.spacing_factor(), 2.0);
    assert_eq!(VeilScreen::Qhd1440.spacing_factor(), 0.0);
}

#[test]
fn shader_texture_slots_replace_and_restore_through_the_host() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1800.0),
    );
    let mut state = veil_shader_state();
    state["catalogue"][0]["textures"] = json!([
        {"name": "_baseColorTexture", "label": "Base colour texture"},
        {"name": "_heightTexture", "label": "Thread width texture (red channel)"}]);
    ui.application.cdmw_state["shader_controls"] = state.clone();
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Shader experiments")?;
    ui.settle_layout();
    // Each texture the shader reads has a row; the others stay in the folded list.
    let row = ui.reveal("Thread width texture (red channel)")?;
    ui.reveal("Original: cd_phw_00_hel_00_0219_disp.dds")?;
    ui.reveal("Not set by this material.")?;
    assert!(ui.label_rect("Source textures").is_none());

    ui.last_actions.clear();
    ui.application.cdmw_shader_texture_pick = Some(PathBuf::from("my_height.png"));
    ui.click_where("Replace...", |rect| rect.center().y > row.top())?;
    let (part_ids, controls, parameter) = ui
        .last_actions
        .iter()
        .find_map(|action| match action {
            UiAction::ChooseCdmwShaderTexture {
                part_ids,
                controls,
                parameter,
            } => Some((part_ids.clone(), controls.clone(), parameter.clone())),
            _ => None,
        })
        .ok_or("texture pick action")?;
    assert_eq!(
        (part_ids.clone(), parameter.as_str()),
        (json!(["b"]), "_heightTexture")
    );
    assert_eq!(
        controls,
        json!({"shader": "SkinnedMeshTransparency", "values": {}})
    );
    // The pick is consumed instead of opening a file dialog.
    assert!(ui.application.cdmw_shader_texture_pick.is_none());
    let UiAction::CdmwCommand {
        command, arguments, ..
    } = cdmw_shader_texture_action(part_ids, controls, &parameter, Path::new("my_height.png"))
    else {
        unreachable!()
    };
    assert_eq!(command, "replacement_shader_controls");
    assert_eq!(
        arguments["texture_files"],
        json!({"_heightTexture": "my_height.png"})
    );

    // The host answers with the stored texture named in the saved controls.
    let digest = "ab12cd34".repeat(8);
    state["parts"][0]["shader_controls"] = json!({"shader": "SkinnedMeshTransparency",
        "values": {"_netThread": [0.4]}, "textures": {"_heightTexture": digest}});
    ui.application.cdmw_state["shader_controls"] = state;
    ui.settle_layout();
    ui.reveal("Replaced with your texture (ab12cd34).")?;
    let row = ui.reveal("Thread width texture (red channel)")?;
    ui.last_actions.clear();
    ui.click_where("Original", |rect| rect.center().y > row.top())?;
    let restored = ui
        .last_actions
        .iter()
        .find_map(|action| match action {
            UiAction::CdmwCommand {
                command, arguments, ..
            } if *command == "replacement_shader_controls" => Some(arguments.clone()),
            _ => None,
        })
        .ok_or("restore command")?;
    // Only the texture goes; the changed number stays.
    assert_eq!(
        restored["shader_controls"],
        json!({"shader": "SkinnedMeshTransparency", "values": {"_netThread": [0.4]}})
    );
    Ok(())
}

#[test]
fn a_replacement_texture_is_sent_again_when_its_file_is_saved() -> TestResult {
    let directory = tempfile::tempdir()?;
    let path = directory.path().join("my_height.png");
    std::fs::write(&path, b"first")?;
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1800.0),
    );
    let digest = "ab12cd34".repeat(8);
    let saved = json!({"shader": "SkinnedMeshTransparency", "values": {"_netThread": [0.4]}, "textures": {"_heightTexture": digest}});
    let mut state = veil_shader_state();
    state["catalogue"][0]["textures"] =
        json!([{"name": "_heightTexture", "label": "Thread width texture (red channel)"}]);
    state["parts"][0]["shader_controls"] = saved.clone();
    ui.application.cdmw_state["shader_controls"] = state.clone();
    ui.application
        .cdmw_shader_texture_watch
        .push(WatchedShaderTexture {
            part_ids: json!(["b"]),
            parameter: "_heightTexture".to_owned(),
            path: path.clone(),
            stamp: file_stamp(&path),
            changed_at: None,
        });
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Shader experiments")?;
    ui.settle_layout();
    ui.reveal("Reloads when my_height.png is saved again.")?;

    let start = std::time::Instant::now();
    // Nothing changed: nothing is sent, however long it rests.
    assert!(
        ui.application
            .due_cdmw_shader_texture_reloads(start + std::time::Duration::from_secs(5))
            .is_empty()
    );
    std::fs::write(&path, b"second, and longer")?;
    // The change is noticed, then sent once the file has rested.
    assert!(
        ui.application
            .due_cdmw_shader_texture_reloads(start)
            .is_empty()
    );
    assert!(
        ui.application
            .due_cdmw_shader_texture_reloads(start + std::time::Duration::from_millis(200))
            .is_empty()
    );
    let reloads = ui
        .application
        .due_cdmw_shader_texture_reloads(start + std::time::Duration::from_secs(1));
    let [
        UiAction::CdmwCommand {
            command, arguments, ..
        },
    ] = reloads.as_slice()
    else {
        return Err("one reload".into());
    };
    assert_eq!(*command, "replacement_shader_controls");
    assert_eq!(arguments["part_ids"], json!(["b"]));
    assert_eq!(arguments["shader_controls"], saved);
    assert_eq!(
        arguments["texture_files"],
        json!({"_heightTexture": path.to_string_lossy()})
    );
    assert!(
        ui.application
            .due_cdmw_shader_texture_reloads(start + std::time::Duration::from_secs(9))
            .is_empty()
    );

    // Restoring the source texture ends the watch.
    state["parts"][0]["shader_controls"] =
        json!({"shader": "SkinnedMeshTransparency", "values": {"_netThread": [0.4]}});
    ui.application.cdmw_state["shader_controls"] = state;
    std::fs::write(&path, b"third")?;
    assert!(
        ui.application
            .due_cdmw_shader_texture_reloads(start + std::time::Duration::from_secs(20))
            .is_empty()
    );
    assert!(ui.application.cdmw_shader_texture_watch.is_empty());
    Ok(())
}

#[test]
fn shader_layout_rebuild_is_an_explicit_choice_sent_with_the_controls() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1800.0),
    );
    let mut state = veil_shader_state();
    ui.application.cdmw_state["shader_controls"] = state.clone();
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Shader experiments")?;
    ui.settle_layout();
    // Offered only where a layout is known.
    assert!(
        ui.label_rect("Rewrite with this shader's own parameter set")
            .is_none()
    );
    state["catalogue"][0]["rebuild"] = json!(true);
    ui.application.cdmw_state["shader_controls"] = state;
    ui.settle_layout();
    ui.last_actions.clear();
    ui.click("Rewrite with this shader's own parameter set")?;
    let sent = settled_shader_actions(&mut ui)
        .into_iter()
        .find_map(|action| match action {
            UiAction::CdmwCommand {
                command: "replacement_shader_controls",
                arguments,
                ..
            } => Some(arguments),
            _ => None,
        })
        .ok_or("rebuild command")?;
    // Even with no changed number, on a material that already uses the shader.
    assert_eq!(
        sent["shader_controls"],
        json!({"shader": "SkinnedMeshTransparency", "values": {}, "rebuild": true})
    );
    Ok(())
}

#[test]
fn force_replace_opens_a_refused_shader_and_sends_the_rewrite_with_the_kept_textures() -> TestResult
{
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 3000.0),
    );
    let mut state = veil_shader_state();
    // A Cloth_Ver2 part: the source checks refuse the net veil.
    state["catalogue"][0]["rebuild"] = json!(true);
    state["catalogue"][0]["layout_textures"] = json!([
        ["_normalTexture", "Normal texture"],
        ["_heightTexture", "Height texture"]
    ]);
    state["parts"][0]["source_shader"] = json!("SkinnedMeshCloth_Ver2");
    state["parts"][0]["shader_options"] =
        json!({"SkinnedMeshTransparency": "This source material cannot use this shader."});
    // Glow, or no source material: the host offers no force replace.
    state["parts"][0]["forceable"] = json!({"SkinnedMeshTransparency": false});
    ui.application.cdmw_state["shader_controls"] = state.clone();
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Shader experiments")?;
    ui.settle_layout();
    let shows = |ui: &HeadlessUi, start: &str| {
        ui.output.shapes.iter().any(|shape|
        matches!(&shape.shape, egui::Shape::Text(text) if text.galley.job.text.starts_with(start)))
    };
    assert!(!shows(&ui, "Replace the material outright (force)"));
    state["parts"][0]["forceable"] = json!({"SkinnedMeshTransparency": true});
    ui.application.cdmw_state["shader_controls"] = state;
    ui.settle_layout();
    assert!(!shows(&ui, "Force replace deletes every row"));
    ui.click("Replace the material outright (force)")?;
    ui.settle_layout();
    assert!(shows(&ui, "Force replace deletes every row"));
    ui.click("Keep source shader")?;
    ui.settle_layout();
    ui.click("Sheer net veil (experimental)")?;
    ui.settle_layout();
    // The rewrite is forced on, and the kept textures can be chosen.
    assert!(shows(&ui, "Keep these textures from the source material:"));
    ui.click("Height texture")?;
    std::thread::sleep(std::time::Duration::from_millis(400));
    let sent = settled_shader_actions(&mut ui)
        .into_iter()
        .find_map(|action| match action {
            UiAction::CdmwCommand {
                command: "replacement_shader_controls",
                arguments,
                ..
            } => Some(arguments),
            _ => None,
        })
        .ok_or("no shader command")?;
    assert_eq!(sent["shader_controls"]["shader"], "SkinnedMeshTransparency");
    assert_eq!(sent["shader_controls"]["force"], json!(true));
    assert_eq!(sent["shader_controls"]["rebuild"], json!(true));
    assert_eq!(
        sent["shader_controls"]["dropped_textures"],
        json!(["_heightTexture"])
    );
    Ok(())
}

#[test]
fn shift_h_hides_and_shows_the_selection_highlight_without_changing_the_selection() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1800.0),
    );
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.settle_layout();
    let selected = ui.application.selected_part_indices();
    assert!(!selected.is_empty());
    assert!(
        ui.application.face_selection_overlay.is_some(),
        "a selected part is tinted"
    );
    // Press and release: egui reports a second press of a held key as a repeat.
    let shift_h = |key| {
        [true, false]
            .map(|pressed| Event::Key {
                key,
                physical_key: Some(egui::Key::H),
                pressed,
                repeat: false,
                modifiers: egui::Modifiers::SHIFT,
            })
            .to_vec()
    };
    ui.frame(shift_h(egui::Key::H));
    ui.frame(Vec::new());
    assert!(ui.application.selection_highlight_hidden);
    assert!(ui.application.face_selection_overlay.is_none());
    assert_eq!(ui.application.selected_part_indices(), selected);
    ui.frame(shift_h(egui::Key::H));
    ui.frame(Vec::new());
    assert!(!ui.application.selection_highlight_hidden);
    assert!(ui.application.face_selection_overlay.is_some());
    // The inspector button does the same.
    ui.application.cdmw_state["shader_controls"] = veil_shader_state();
    ui.settle_layout();
    ui.click("Shader experiments")?;
    ui.settle_layout();
    ui.click("Hide selection highlight")?;
    ui.settle_layout();
    assert!(
        ui.application.selection_highlight_hidden
            && ui.application.face_selection_overlay.is_none()
    );
    ui.click("Show selection highlight")?;
    ui.settle_layout();
    assert!(!ui.application.selection_highlight_hidden);
    Ok(())
}

#[test]
fn shader_panel_shows_a_layered_veils_values_and_hides_the_rows_it_does_not_read() -> TestResult {
    let shows = |ui: &HeadlessUi, start: &str| {
        ui.output.shapes.iter().any(|shape|
        matches!(&shape.shape, egui::Shape::Text(text) if text.galley.job.text.starts_with(start)))
    };
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 3000.0),
    );
    let mut state = veil_shader_state();
    state["parts"][0]["preview_warning"] = json!("layered_veil");
    state["parts"][0]["veil_layers"] = json!({"channel": "R", "gain": 1.0, "repeat": [5.667, 5.667], "offset": [0.0, 0.0],
        "rotation_degrees": -180.0, "overlay_alpha": 1.0, "detail_texture": "character/texture/cd_phw_00_hel_00_0219_disp.dds"});
    // The patched veil declares neither row.
    for name in ["_uvScale", "_dyeingColor"] {
        state["parts"][0]["authored"][0]["fields"]["SkinnedMeshTransparency"]
            .as_object_mut()
            .unwrap()
            .remove(name);
    }
    ui.application.cdmw_state["shader_controls"] = state;
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Shader experiments")?;
    ui.settle_layout();
    assert!(shows(&ui, "This net veil uses detail layers"));
    assert!(shows(&ui, "Net spacing"));
    assert!(!shows(&ui, "Thread map scale") && !shows(&ui, "Veil colour RGB"));
    // The two displacement scales and the lace transform are controls on a layered veil only.
    assert!(shows(&ui, "Thread width scale") && shows(&ui, "Lace strength"));
    assert!(shows(&ui, "Lace repeat X / Y") && shows(&ui, "Lace rotation (degrees)"));
    assert!(shows(&ui, "Original: 5.667, 5.667") || shows(&ui, "Original: 5.6670, 5.6670"));
    ui.click("Detail layer values (read only)")?;
    ui.settle_layout();
    assert!(shows(&ui, "Detail repeat: 5.67 x 5.67"));
    assert!(shows(&ui, "Detail rotation (degrees): -180.0"));
    // The veil before the patch keeps both rows and has no note.
    ui.application.cdmw_state["shader_controls"] = veil_shader_state();
    ui.settle_layout();
    assert!(!shows(&ui, "This net veil uses detail layers"));
    assert!(shows(&ui, "Thread map scale") && shows(&ui, "Veil colour RGB"));
    assert!(
        !shows(&ui, "Thread width scale")
            && !shows(&ui, "Lace strength")
            && !shows(&ui, "Lace repeat X / Y")
    );

    // A rewrite to the older layout previews without the detail layers.
    let family = json!({"shader": "SkinnedMeshTransparency", "fields": []});
    let mut base = vec![0.0; 32];
    base[0] = 11.0;
    base[10] = 1.732;
    base[15] = 1.0;
    base[16] = 1.0;
    let row = json!({"preview_base": {"SkinnedMeshTransparency": base}});
    let kept = crate::cdmw_shader_controls::shader_live_factors(
        &row,
        &family,
        &json!({"shader": "SkinnedMeshTransparency", "values": {}}),
    )
    .unwrap();
    assert_eq!((kept[10], kept[15], kept[16]), (1.732, 1.0, 1.0));
    // The lace transform previews as the stored bytes: 255 / 8 -> 32, 0.25 -> 64, 90 degrees -> 191.
    let moved = crate::cdmw_shader_controls::shader_live_factors(&row, &family, &json!({"shader": "SkinnedMeshTransparency",
        "values": {"veilDetailRepeat": [8.0, 4.0], "veilDetailOffset": [0.5, 0.25], "veilDetailRotation": [90.0]}})).unwrap();
    for (lane, expected) in [
        (17, 32.0 / 255.0),
        (18, 64.0 / 255.0),
        (19, 128.0 / 255.0),
        (20, 64.0 / 255.0),
        (
            21,
            191.0 / 255.0 * std::f32::consts::TAU - std::f32::consts::PI,
        ),
    ] {
        assert!(
            (moved[lane] - expected).abs() < 1e-5,
            "lane {lane}: {}",
            moved[lane]
        );
    }
    let rebuilt = crate::cdmw_shader_controls::shader_live_factors(
        &row,
        &family,
        &json!({"shader": "SkinnedMeshTransparency", "values": {}, "rebuild": true}),
    )
    .unwrap();
    assert_eq!((rebuilt[10], rebuilt[15], rebuilt[16]), (1.732, 0.0, 0.0));
    Ok(())
}

#[test]
fn shader_panel_saves_the_shown_values_as_a_preset_and_deletes_a_saved_one() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1800.0),
    );
    let before = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    let mut state = veil_shader_state();
    state["catalogue"][0]["presets"]
        .as_array_mut()
        .ok_or("presets")?
        .push(json!({"label": "My soft veil", "values": {"_netPitch": [0.2]}, "user": true}));
    ui.application.cdmw_state["shader_controls"] = state;
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Shader experiments")?;
    ui.settle_layout();
    ui.type_number_in_row("Thread thickness", 0.727, "0.5")?;
    settled_shader_actions(&mut ui);

    // Nothing to save under an empty name.
    ui.click("Save preset")?;
    assert!(!has_host_command(
        &settled_shader_actions(&mut ui),
        "replacement_shader_controls"
    ));
    let name = ui.reveal("Preset name")?.center();
    ui.click_at(name);
    ui.frame(vec![Event::Text("  Thin lace ".into())]);
    ui.click("Save preset")?;
    let saved = settled_shader_actions(&mut ui)
        .into_iter()
        .find_map(|action| match action {
            UiAction::CdmwCommand {
                command: "replacement_shader_controls",
                arguments,
                ..
            } if !arguments["preset"].is_null() => Some(arguments),
            _ => None,
        })
        .ok_or("save preset command")?;
    // Every field as shown: the changed one, the source's, and the definition default for the rest.
    assert_eq!(
        saved,
        json!({"preset": {"action": "save", "shader": "SkinnedMeshTransparency", "name": "Thin lace", "values": {
        "_netPitch": [0.3], "_netThread": [0.5], "_glow": [0.5164705882352941], "_sheen": [0.901], "_uvScale": [0.27],
        "_dyeingColor": [1.0, 1.0, 1.0]}}})
    );

    // The user's preset is offered under its own name and applies like a built-in one.
    ui.click("Choose a preset")?;
    ui.click("My soft veil")?;
    assert_eq!(
        ui.application
            .cdmw_shader_live_preview
            .get(&1)
            .ok_or("live preview")?[4],
        0.2
    );
    settled_shader_actions(&mut ui);
    ui.click("Delete a saved preset")?;
    ui.click("My soft veil")?;
    assert!(settled_shader_actions(&mut ui).iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_shader_controls", arguments, .. }
        if arguments == &json!({"preset": {"action": "delete", "shader": "SkinnedMeshTransparency", "name": "My soft veil"}}))));
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        before
    );
    Ok(())
}

#[test]
fn shader_controls_open_on_the_source_values_preview_live_and_commit_on_release() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1800.0),
    );
    let before = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    ui.application.cdmw_state["shader_controls"] = veil_shader_state();
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Shader experiments")?;
    ui.settle_layout();
    // The material's own numbers, not the definition defaults (0.5 / 0.65 / 0.22).
    ui.reveal("Sheer net veil (experimental)")?;
    ui.reveal("Original: 0.727")?;
    ui.reveal("Original: 0.901")?;
    ui.reveal("Not set by this material. Default: 1.000, 1.000, 1.000")?;
    ui.click("Source textures")?;
    ui.reveal("_heightTexture: cd_phw_00_hel_00_0219_disp.dds")?;
    // Opening the panel sends nothing and previews nothing.
    let opened = settled_shader_actions(&mut ui);
    assert!(!has_host_command(&opened, "replacement_shader_controls"));
    assert!(
        !opened
            .iter()
            .any(|action| matches!(action, UiAction::CdmwShaderPreview(_)))
    );
    assert!(ui.application.cdmw_shader_live_preview.is_empty());

    ui.type_number_in_row("Thread thickness", 0.727, "0.5")?;
    // The viewport follows at once: only the edited lane changes.
    let live = ui
        .application
        .cdmw_shader_live_preview
        .get(&1)
        .copied()
        .ok_or("live preview")?;
    assert_eq!(
        &live[..9],
        &[11.0, 1.0, 0.0, 0.0, 0.3, 0.5, 0.516, 0.901, 0.27]
    );
    assert_eq!(live[14], 1.0);
    // After the control rests, the host receives exactly one override.
    let actions = settled_shader_actions(&mut ui);
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_shader_controls", arguments, label: "Edit shader controls" }
        if arguments == &json!({"part_ids": ["b"], "shader_controls": {
            "shader": "SkinnedMeshTransparency", "values": {"_netThread": [0.5]}}}))));
    // It is not sent again while the host has not answered.
    assert!(!has_host_command(
        &settled_shader_actions(&mut ui),
        "replacement_shader_controls"
    ));
    ui.reveal("Thread thickness *")?;

    // The reset button returns the field, and the preview, to the source number.
    ui.click("Original")?;
    let live = ui
        .application
        .cdmw_shader_live_preview
        .get(&1)
        .copied()
        .ok_or("live preview")?;
    assert_eq!(live[5], 0.727);
    assert!(ui.label_rect("Thread thickness *").is_none());
    // Nothing was saved for this part, so returning to the source sends no command.
    assert!(!has_host_command(
        &settled_shader_actions(&mut ui),
        "replacement_shader_controls"
    ));

    // A preset replaces the changed values in one step.
    ui.click("Choose a preset")?;
    ui.click("Wedding veil A")?;
    let live = ui
        .application
        .cdmw_shader_live_preview
        .get(&1)
        .copied()
        .ok_or("live preview")?;
    assert_eq!(&live[4..9], &[0.334, 0.538, 0.443, 0.625, 0.27]);
    let actions = settled_shader_actions(&mut ui);
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_shader_controls", arguments, .. }
        if arguments["shader_controls"]["values"] == json!({"_netPitch": [0.334], "_netThread": [0.538], "_glow": [0.443], "_sheen": [0.625]}))));
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        before
    );

    // The host's answer ends the live preview; a rejection reloads the saved values.
    ui.application.cdmw_shader_live_preview.insert(1, live);
    ui.application.clear_cdmw_shader_live_preview();
    assert!(ui.application.cdmw_shader_live_preview.is_empty());
    ui.application.cdmw_shader_panel_epoch += 1;
    ui.settle_layout();
    ui.reveal("Original: 0.727")?;
    assert!(ui.label_rect("Net spacing *").is_none());

    // Backdrop buttons change only the viewport background.
    ui.click("Skin tone")?;
    assert_eq!(
        ui.application.viewport_background_colour,
        Color32::from_rgb(224, 172, 150)
    );
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        before
    );
    assert!(!has_host_command(
        &settled_shader_actions(&mut ui),
        "replacement_shader_controls"
    ));
    Ok(())
}

#[test]
fn shader_live_factors_replace_only_edited_lanes() {
    let state = veil_shader_state();
    let (row, family) = (&state["parts"][0], &state["catalogue"][0]);
    let untouched = crate::cdmw_shader_controls::shader_live_factors(
        row,
        family,
        &json!({"shader": "SkinnedMeshTransparency", "values": {}}),
    )
    .unwrap();
    assert_eq!(
        &untouched[..15],
        &[
            11.0, 1.0, 0.0, 0.0, 0.3, 0.727, 0.516, 0.901, 0.27, 1.0, 0.0, 0.851, 0.851, 0.851, 1.0
        ]
    );
    // A three-lane colour starts after the seven scalar fields; the alpha lane after it is kept.
    let dyed = crate::cdmw_shader_controls::shader_live_factors(
        row,
        family,
        &json!({"shader": "SkinnedMeshTransparency",
        "values": {"_dyeingColor": [0.25, 0.5, 0.75], "_netPitch": [7.0]}}),
    )
    .unwrap();
    assert_eq!(
        &dyed[4..15],
        &[
            1.0, 0.727, 0.516, 0.901, 0.27, 1.0, 0.0, 0.25, 0.5, 0.75, 1.0
        ]
    );
    // Painted masks and families without a host base cannot be previewed locally.
    assert!(
        crate::cdmw_shader_controls::shader_live_factors(
            row,
            family,
            &json!({"shader": "SkinnedMeshTransparency", "values": {}, "cutout_mask": {}})
        )
        .is_none()
    );
    assert!(
        crate::cdmw_shader_controls::shader_live_factors(
            &json!({"preview_base": {}}),
            family,
            &json!({"shader": "SkinnedMeshTransparency", "values": {}})
        )
        .is_none()
    );
}

#[test]
fn live_shader_factors_override_the_edited_part_on_the_active_lod_only() {
    let presentation = |index: u32,
                        shader_controls: Option<[f32; 32]>|
     -> SessionMaterialPresentation {
        let mut row: SessionMaterialPresentation = serde_json::from_value(json!({
            "lod_index": 0, "material_index": index, "material_slot_index": index,
            "material_category": "cloth", "category_code": 0, "category_confidence": 1.0,
            "shader_family": "SkinnedMeshTransparency", "normal_y_policy": "keep", "normal_y_inverted": false,
            "alpha_mode": "opaque", "double_sided": false, "hair_anisotropy": false})).unwrap();
        row.shader_controls = shader_controls;
        row
    };
    let mut saved = [0.0_f32; 32];
    saved[..6].copy_from_slice(&[11.0, 1.0, 0.0, 0.0, 0.3, 0.727]);
    let mut edited = saved;
    edited[5] = 0.5;
    let presentations = [presentation(0, None), presentation(1, Some(saved))];
    let none = cdmw_live_material_factors(&presentations, &BTreeMap::new(), 1, 0).unwrap();
    let live =
        cdmw_live_material_factors(&presentations, &BTreeMap::from([(1, edited)]), 1, 0).unwrap();
    let controls = |factors: &[cdmw_render_wgpu::OwnedMaterialFactors], part: u32| {
        factors
            .iter()
            .find(|(_, ownership)| ownership[0].contains(&part))
            .map(|(factors, _)| factors.shader_controls)
    };
    assert_eq!(controls(&none, 1), Some(Some(saved)));
    assert_eq!(controls(&live, 1), Some(Some(edited)));
    assert_eq!(controls(&live, 0), controls(&none, 0));
}

#[test]
fn shader_controls_send_selected_parts_and_restore() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1800.0),
    );
    let before = ui.application.mesh.as_ref().unwrap().draw_snapshot();
    let controls = json!({"shader": "SkinnedMeshWing", "values": {"_wingFlowProgress": [0.5]}});
    ui.application.cdmw_state["shader_controls"] = json!({"available": true, "static": false,
        "catalogue": [{"shader": "SkinnedMeshWing", "label": "Patterned reveal", "note": "Binary cutout.",
            "fields": [{"name": "_wingFlowProgress", "label": "Reveal progress", "default": [-0.1],
                        "minimum": -1.0, "maximum": 2.0, "integer": false}]}],
        "parts": [{"index": 0, "id": "a", "shader_controls": null, "shader_options": {"SkinnedMeshWing": ""}},
                  {"index": 1, "id": "b", "shader_controls": controls, "name": "Part B",
                   "shader_options": {"SkinnedMeshWing": ""},
                   "diagnostic": "Known masks: 2/3; G 0.000–1.000."}]});
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Shader experiments")?;
    ui.settle_layout();
    assert!(
        ui.reveal("Part B: Known masks: 2/3; G 0.000–1.000.")
            .is_ok()
    );
    // Showing saved controls sends nothing.
    assert!(!has_host_command(
        &settled_shader_actions(&mut ui),
        "replacement_shader_controls"
    ));
    ui.type_number_in_row("Reveal progress *", 0.5, "0.875")?;
    let actions = settled_shader_actions(&mut ui);
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_shader_controls", arguments, .. }
        if arguments == &json!({"part_ids": ["b"], "shader_controls": {
            "shader": "SkinnedMeshWing", "values": {"_wingFlowProgress": [0.875]}}}))));
    ui.application.cdmw_pending_request = None;
    let actions = ui.actions_from_click("Restore shader controls")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_shader_controls", arguments, .. }
        if arguments == &json!({"part_ids": ["b"], "reset": true}))));
    ui.application.cdmw_pending_request = None;
    ui.click("Parts")?;
    ui.click("All")?;
    let actions = ui.actions_from_click("Restore shader controls")?;
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_shader_controls", arguments, .. }
        if arguments == &json!({"part_ids": ["a", "b"], "reset": true}))));
    ui.application.cdmw_pending_request = None;
    ui.click("Parts")?;
    ui.click("None")?;
    assert!(!has_host_command(
        &settled_shader_actions(&mut ui),
        "replacement_shader_controls"
    ));
    assert_eq!(
        ui.application.mesh.as_ref().unwrap().draw_snapshot(),
        before
    );
    Ok(())
}

#[test]
fn glass_shader_controls_offer_the_correct_pipeline_and_emit_absorption() -> TestResult {
    for (is_static, shader, label, maximum) in [
        (true, "Translucent", "World-object glass", 10.0),
        (false, "SkinnedMeshTranslucent", "Equipment glass", 1.0),
    ] {
        let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
            two_part_application()?,
            egui::vec2(1440.0, 1800.0),
        );
        let catalogue = [("Translucent", "World-object glass", 10.0), ("SkinnedMeshTranslucent", "Equipment glass", 1.0)]
            .map(|(shader, label, maximum)| json!({"shader": shader, "label": label, "note": "Glass preview.",
                "fields": [{"name": "_extinctionCoefficient", "label": "Absorption", "default": [0.3],
                    "minimum": 0.0, "maximum": maximum, "integer": false}]}));
        ui.application.cdmw_state["shader_controls"] = json!({"available": true, "static": is_static,
            "catalogue": catalogue, "parts": [{"index": 1, "id": "b", "name": "Part B", "shader_controls": null,
                "shader_options": {"Translucent": "", "SkinnedMeshTranslucent": ""}}]});
        ui.settle_layout();
        ui.click("1: Part B")?;
        ui.click("Shader experiments")?;
        ui.settle_layout();
        // A plain source keeps its shader until an experiment is chosen.
        ui.click("Keep source shader")?;
        ui.click(label)?;
        let actions = settled_shader_actions(&mut ui);
        assert!(actions.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_shader_controls", arguments, .. }
            if arguments == &json!({"part_ids": ["b"], "shader_controls": {"shader": shader, "values": {}}}))));
        ui.type_number_in_row("Absorption", 0.3, &maximum.to_string())?;
        let actions = settled_shader_actions(&mut ui);
        assert!(actions.iter().any(|action| matches!(action,
            UiAction::CdmwCommand { command: "replacement_shader_controls", arguments, .. }
            if arguments == &json!({"part_ids": ["b"], "shader_controls": {
                "shader": shader, "values": {"_extinctionCoefficient": [maximum]}}}))));
    }
    Ok(())
}

#[test]
fn shader_controls_disable_incompatible_and_unknown_selections_but_allow_restore() -> TestResult {
    let mut ui = HeadlessUi::new_integrated_cdmw_for_controls(
        two_part_application()?,
        egui::vec2(1440.0, 1800.0),
    );
    let controls = json!({"shader": "SkinnedMeshTranslucent", "values": {}});
    ui.application.cdmw_state["shader_controls"] = json!({"available": true, "static": false,
        "catalogue": [
            {"shader": "SkinnedMeshTranslucent", "label": "Equipment glass", "note": "Bakes layered equipment.", "fields": []},
            {"shader": "SkinnedMeshWing", "label": "Patterned reveal", "note": "Plain equipment only.", "fields": []}],
        "parts": [
            {"index": 0, "id": "a", "name": "Part A", "shader_controls": controls,
                "shader_options": {"SkinnedMeshTranslucent": "Requires another material.", "SkinnedMeshWing": "Requires another material."}},
            {"index": 1, "id": "b", "name": "Part B", "shader_controls": null,
                "source_shader": "SkinnedMeshEmissive_Ver2",
                "shader_options": {"SkinnedMeshTranslucent": "", "SkinnedMeshWing": "Requires plain equipment."}}]});
    ui.settle_layout();
    ui.click("1: Part B")?;
    ui.click("Shader experiments")?;
    ui.settle_layout();
    ui.reveal("Source shader: SkinnedMeshEmissive_Ver2.")?;
    ui.click("Keep source shader")?;
    // A disabled choice is ignored; the source shader stays selected and nothing is sent.
    ui.click("Patterned reveal")?;
    // Close the combo if the click left it open. (An Esc with nothing open clears the
    // selection, Fredric's rule.)
    if egui::Popup::is_any_open(&ui.application.egui_context) {
        ui.frame(vec![
            key_event(egui::Key::Escape, true),
            key_event(egui::Key::Escape, false),
        ]);
    }
    assert!(!has_host_command(
        &settled_shader_actions(&mut ui),
        "replacement_shader_controls"
    ));
    ui.click("Keep source shader")?;
    ui.click("Equipment glass")?;
    let actions = settled_shader_actions(&mut ui);
    assert!(actions.iter().any(|action| matches!(action,
        UiAction::CdmwCommand { command: "replacement_shader_controls", arguments, .. }
        if arguments["shader_controls"]["shader"] == "SkinnedMeshTranslucent")));
    ui.application.cdmw_pending_request = None;
    ui.click("Parts")?;
    ui.click("All")?;
    // Part A cannot take the saved experiment again, so nothing but Restore is offered.
    assert!(!has_host_command(
        &settled_shader_actions(&mut ui),
        "replacement_shader_controls"
    ));
    assert!(has_host_command(
        &ui.actions_from_click("Restore shader controls")?,
        "replacement_shader_controls"
    ));
    ui.application.cdmw_pending_request = None;
    ui.click("1: Part B")?;
    ui.application.cdmw_state["shader_controls"]["parts"][1]["shader_options"] = Value::Null;
    ui.settle_layout();
    assert!(!has_host_command(
        &settled_shader_actions(&mut ui),
        "replacement_shader_controls"
    ));
    Ok(())
}

/// P15 step 5a: Browse shown around an edit in its view draws the view only, with
/// CDMW's Finish runs while Browse is shown around the edit; the palette's other
/// commands wait for the editor, as their keys do (P15 step 5a).
#[test]
fn cdmw_s_finish_runs_while_browse_is_shown_around_the_edit() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1400.0, 1000.0));
    ui.settle_layout();
    ui.application.set_cdmw_browsing(true);
    ui.application.pending_host_commands =
        vec!["tool.move".to_owned(), "session.finish".to_owned()];
    ui.last_actions.clear();
    ui.frame(Vec::new());
    assert!(
        ui.last_actions
            .iter()
            .any(|action| matches!(action, UiAction::FinishCdmw)),
        "Finish did not run while Browse was shown"
    );
    assert_eq!(
        ui.application.pending_host_commands,
        vec!["tool.move".to_owned()],
        "the palette's other command did not wait for the editor"
    );
    assert!(
        ui.application.cdmw_orbit_mode,
        "a waiting tool command changed the mode while Browse was shown"
    );
    Ok(())
}

/// A Finish asked for while an edit is in flight waits and is sent after it.
#[test]
fn a_finish_during_an_edit_waits_for_it_and_is_sent_after() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1400.0, 1000.0));
    ui.settle_layout();
    ui.application.cdmw_pending_request = Some(CdmwPendingRequest {
        request_id: 7,
        event: "command_result",
        label: "Delete".to_owned(),
        origin: None,
    });
    ui.application.handle_actions(vec![UiAction::FinishCdmw]);
    assert!(
        ui.application.cdmw_finish_waiting,
        "a Finish during an edit was dropped"
    );
    assert_eq!(
        ui.application.status, "Finish Edit Mesh will run as soon as the current edit is done",
        "the status names a cancel that a mesh edit does not have"
    );
    assert!(
        !ui.application.send_waiting_cdmw_finish(),
        "the Finish was sent while the edit was in flight"
    );
    // The edit's result arrives with CDMW's state, which hydrates hair as always.
    ui.application.cdmw_pending_request = None;
    ui.application.hydrate_hair(None);
    assert!(
        ui.application.cdmw_finish_waiting,
        "CDMW's state update dropped the waiting Finish"
    );
    assert!(
        ui.application.send_waiting_cdmw_finish(),
        "the waiting Finish was not sent once the edit was done"
    );
    assert!(!ui.application.cdmw_finish_waiting);
    Ok(())
}

/// no panels or shortcuts, and clicks orbit; giving the editor back restores both.
#[test]
fn browse_shown_around_an_edit_hides_the_editor_s_panels_and_gives_them_back() -> TestResult {
    let mut ui =
        HeadlessUi::new_integrated_cdmw(triangle_application()?, egui::vec2(1400.0, 1000.0));
    ui.settle_layout();
    ui.application.cdmw_orbit_mode = false;
    assert!(
        ui.click_tool_button("Transform").is_ok(),
        "the editor's tool rail is drawn"
    );
    ui.application.set_cdmw_browsing(true);
    ui.settle_layout();
    assert!(
        ui.application.cdmw_orbit_mode,
        "clicks orbit while Browse is shown"
    );
    assert!(
        ui.click_tool_button("Transform").is_err(),
        "a panel was drawn while Browse is shown"
    );
    ui.application.set_cdmw_browsing(false);
    ui.settle_layout();
    assert!(
        !ui.application.cdmw_orbit_mode,
        "the mode from before is given back"
    );
    assert!(
        ui.click_tool_button("Transform").is_ok(),
        "the panels came back"
    );
    Ok(())
}

#[test]
fn host_view_state_sets_the_panels_values_and_reports_them() -> TestResult {
    let mut application = two_part_application()?;
    let before = application.view_state_report();
    application.apply_host_view_state(crate::cdmw_session::ViewStateChange {
        selection_shape: Some("lasso"),
        selection_operation: Some("subtract"),
        selection_xray: Some(true),
        brush_radius: Some(80.0),
        brush_strength: Some(-0.5),
        brush_falloff: Some("constant"),
        colours: vec![("wire", [0x10, 0x20, 0x30]), ("grid", [1, 2, 3])],
        wire_width: Some(2.0),
        vertex_size: Some(4.0),
        hide_parts: vec![1, 9],
        ..Default::default()
    });
    let state = application.view_state_report();
    assert_eq!(state["selection_shape"], "lasso");
    assert_eq!(state["selection_operation"], "subtract");
    assert_eq!(state["selection_xray"], true);
    assert_eq!(state["brush_radius"], 80.0);
    assert_eq!(state["brush_strength"], -0.5);
    assert_eq!(state["brush_falloff"], "constant");
    assert_eq!(state["colours"]["wire"], "#102030");
    assert_eq!(state["colours"]["grid"], "#010203");
    assert_eq!(state["wire_width"], 2.0);
    assert_eq!(state["vertex_size"], 4.0);
    // Part 9 does not exist, so only part 1 is hidden.
    assert_eq!(state["hidden_parts"], json!([1]));
    assert!(!application.selection_visible_only);
    application.apply_host_view_state(crate::cdmw_session::ViewStateChange {
        reset: Some("colours"),
        show_parts: vec![1],
        ..Default::default()
    });
    let state = application.view_state_report();
    assert_eq!(state["colours"]["grid"], before["colours"]["grid"]);
    assert_eq!(
        state["colours"]["background"],
        before["colours"]["background"]
    );
    assert_eq!(
        state["colours"]["wire"], "#102030",
        "colours reset leaves the overlay alone"
    );
    assert_eq!(state["hidden_parts"], json!([]));
    application.apply_host_view_state(crate::cdmw_session::ViewStateChange {
        reset: Some("overlay"),
        ..Default::default()
    });
    assert_eq!(
        application.view_state_report()["colours"]["wire"],
        before["colours"]["wire"]
    );
    Ok(())
}

#[test]
fn host_view_state_sets_the_lighting_preset_and_studio_look() -> TestResult {
    let mut application = two_part_application()?;
    application.apply_host_view_state(crate::cdmw_session::ViewStateChange {
        lighting_preset: Some("showcase"),
        wetness: Some(0.5),
        ..Default::default()
    });
    let state = application.view_state_report();
    assert_eq!(state["lighting_preset"], "showcase");
    assert_eq!(
        state["look_applies"], false,
        "only Studio (fixed lights) uses the look"
    );
    assert_eq!(state["wetness"], 0.5);
    application.apply_host_view_state(crate::cdmw_session::ViewStateChange {
        lighting_preset: Some("studio_fixed"),
        exposure: Some(1.5),
        light_rotation: Some(-45.0),
        ..Default::default()
    });
    let state = application.view_state_report();
    assert_eq!(state["look_applies"], true);
    assert_eq!(state["exposure"], 1.5);
    assert_eq!(state["light_rotation"], -45.0);
    assert_eq!(
        application.studio_look,
        cdmw_render_wgpu::StudioLookSettings {
            wetness: 0.5,
            exposure: 1.5,
            env_rotation_degrees: -45.0,
            ..cdmw_render_wgpu::StudioLookSettings::default()
        }
    );
    application.apply_host_view_state(crate::cdmw_session::ViewStateChange {
        reset: Some("look"),
        ..Default::default()
    });
    assert_eq!(
        application.studio_look,
        cdmw_render_wgpu::StudioLookSettings::default()
    );
    assert_eq!(
        application.view_state_report()["lighting_preset"],
        "studio_fixed"
    );
    Ok(())
}
