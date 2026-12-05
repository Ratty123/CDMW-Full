//! Headless UI tests for the Blender-style Viewport Shading bar, LookDev popover,
//! and host view_state synchronization.

use super::*;
use crate::cdmw_ui::viewport_shading::{
    ViewportShadingHud, ViewportShadingResult, ViewportShadingState,
    draw_studio_look_panel_controls,
};
use cdmw_render_wgpu::{
    EnvironmentPreset, LightingDepthSettings, LightingPreset, StudioLookSettings, ViewMode,
};
use egui::{Event, Key, Modifiers, PointerButton, Pos2, RawInput, Rect, Shape};

struct HudHarness {
    ctx: egui::Context,
    hud: ViewportShadingHud,
    view_mode: ViewMode,
    lighting_preset: LightingPreset,
    studio_look: StudioLookSettings,
    lighting_depth: LightingDepthSettings,
    ground_visible: bool,
    ground_grid: bool,
    textured_available: bool,
    custom_hdri_label: Option<String>,
    last_result: ViewportShadingResult,
    last_output: FullOutput,
}

impl HudHarness {
    fn new() -> Self {
        Self {
            ctx: egui::Context::default(),
            hud: ViewportShadingHud::default(),
            view_mode: ViewMode::TexturedSolid,
            lighting_preset: LightingPreset::StudioFixed,
            studio_look: StudioLookSettings::default(),
            lighting_depth: LightingDepthSettings::default(),
            ground_visible: true,
            ground_grid: true,
            textured_available: true,
            custom_hdri_label: None,
            last_result: ViewportShadingResult::default(),
            last_output: FullOutput::default(),
        }
    }

    fn run_frame(&mut self, events: Vec<Event>) {
        let viewport = Rect::from_min_size(Pos2::ZERO, egui::vec2(1200.0, 800.0));
        let mut res = ViewportShadingResult::default();
        self.last_output = self.ctx.run_ui(
            RawInput {
                screen_rect: Some(viewport),
                events,
                ..Default::default()
            },
            |ui| {
                res = self.hud.draw(
                    ui.ctx(),
                    viewport,
                    ViewportShadingState {
                        view_mode: self.view_mode,
                        lighting_preset: &mut self.lighting_preset,
                        studio_look: &mut self.studio_look,
                        lighting_depth: &mut self.lighting_depth,
                        ground_visible: &mut self.ground_visible,
                        ground_grid: &mut self.ground_grid,
                        textured_available: self.textured_available,
                        textured_reason: "Textures not loaded",
                        custom_hdri_label: self.custom_hdri_label.as_deref(),
                        custom_hdri_preview: None,
                        custom_hdri_error: None,
                    },
                );
            },
        );
        self.last_output.textures_delta.clear();
        if let Some(mode) = res.new_view_mode {
            self.view_mode = mode;
        }
        self.last_result = res;
    }

    fn click_at(&mut self, pos: Pos2) {
        self.run_frame(vec![Event::PointerMoved(pos)]);
        self.run_frame(vec![pointer_button(pos, PointerButton::Primary, true)]);
        self.run_frame(vec![pointer_button(pos, PointerButton::Primary, false)]);
        self.run_frame(Vec::new());
    }

    fn painted_texts(&self) -> Vec<(String, Rect)> {
        self.last_output
            .shapes
            .iter()
            .filter_map(|clipped| match &clipped.shape {
                Shape::Text(text) => {
                    Some((text.galley.job.text.clone(), text.visual_bounding_rect()))
                }
                _ => None,
            })
            .collect()
    }
}

#[test]
fn viewport_shading_hud_toggles_popover_switches_modes_and_omits_scene_checkboxes() -> TestResult {
    let mut harness = HudHarness::new();
    harness.run_frame(Vec::new());
    harness.run_frame(Vec::new());
    let (bar_rect, pop_rect) = harness.hud.hud_rects();
    let bar = bar_rect.ok_or("missing top-right shading bar")?;
    assert!(pop_rect.is_none());
    assert!(!harness.hud.popover_open);
    assert!(bar.right() > 1100.0 && bar.top() < 30.0);

    // Click each of the 4 shading mode buttons along the left side of the bar.
    let y = bar.center().y;
    let first_button_x = bar.left() + 17.0;
    harness.click_at(Pos2::new(first_button_x, y));
    assert_eq!(harness.view_mode, ViewMode::Wireframe);

    harness.click_at(Pos2::new(first_button_x + 27.0, y));
    assert_eq!(harness.view_mode, ViewMode::Solid);

    harness.click_at(Pos2::new(first_button_x + 54.0, y));
    assert_eq!(harness.view_mode, ViewMode::TexturedSolid);

    harness.click_at(Pos2::new(first_button_x + 81.0, y));
    assert_eq!(harness.view_mode, ViewMode::GameOutdoor);

    // Click the LookDev dropdown chevron near the right end of the bar.
    harness.click_at(Pos2::new(bar.right() - 18.0, y));
    assert!(
        harness.hud.popover_open,
        "popover should open on toggle click"
    );
    let (_, pop_rect) = harness.hud.hud_rects();
    assert!(pop_rect.is_some(), "popover rect should be recorded");

    let texts = harness.painted_texts();
    for (text, _) in &texts {
        assert!(
            !text.contains("Scene Lights") && !text.contains("Scene World"),
            "unexpected Scene Lights / Scene World control in HUD: {text}"
        );
    }
    assert!(texts.iter().any(|(text, _)| text == "Viewport Shading"));
    assert!(texts.iter().any(|(text, _)| text == "World Opacity"));
    assert!(texts.iter().any(|(text, _)| text == "Blur"));

    // Escape closes the popover cleanly.
    harness.run_frame(vec![Event::Key {
        key: Key::Escape,
        physical_key: Some(Key::Escape),
        pressed: true,
        repeat: false,
        modifiers: Modifiers::NONE,
    }]);
    assert!(!harness.hud.popover_open, "Escape must close popover");
    Ok(())
}

#[test]
fn viewport_shading_popover_switches_environments_and_resets_look() -> TestResult {
    let mut harness = HudHarness::new();
    harness.run_frame(Vec::new());
    harness.run_frame(Vec::new());
    let (bar_rect, _) = harness.hud.hud_rects();
    let bar = bar_rect.ok_or("missing bar")?;
    harness.click_at(Pos2::new(bar.right() - 18.0, bar.center().y));
    assert!(harness.hud.popover_open);

    // Click the second built-in environment sphere tile ("Pywel Daylight" at [row=0, col=1]).
    // The custom tile paints "HDR" centered at [row=1, col=2], one column right and one row down.
    let hdr_rect = harness
        .painted_texts()
        .into_iter()
        .find(|(text, _)| text == "HDR")
        .map(|(_, rect)| rect)
        .ok_or("missing HDR tile label in environment sphere grid")?;
    let second_tile = Pos2::new(hdr_rect.center().x - 60.0, hdr_rect.center().y - 54.0);
    harness.click_at(second_tile);
    assert_eq!(harness.studio_look.environment, EnvironmentPreset::Daylight);

    harness.studio_look.wetness = 0.4;
    harness.studio_look.exposure = 1.4;
    harness.studio_look.env_rotation_degrees = 60.0;
    harness.studio_look.world_opacity = 0.75;
    harness.studio_look.world_blur = 0.5;
    harness.run_frame(Vec::new());
    harness.run_frame(Vec::new());

    let texts = harness.painted_texts();
    let reset_rect = texts
        .iter()
        .find(|(text, _)| text == "Reset")
        .map(|(_, rect)| *rect)
        .ok_or_else(|| {
            let names: Vec<&str> = texts.iter().map(|(t, _)| t.as_str()).collect();
            format!("missing Reset button in popover; saw: {names:?}")
        })?;
    harness.click_at(reset_rect.center());
    assert_eq!(harness.studio_look, StudioLookSettings::default());
    Ok(())
}

#[test]
fn host_view_state_round_trips_environment_world_backdrop_and_custom_hdri() -> TestResult {
    let mut application = two_part_application()?;
    application.apply_host_view_state(crate::cdmw_session::ViewStateChange {
        lighting_preset: Some("studio_fixed"),
        environment: Some("sunset"),
        world_opacity: Some(0.65),
        world_blur: Some(0.35),
        ..Default::default()
    });
    let state = application.view_state_report();
    assert_eq!(state["environment"], "sunset");
    assert_eq!(state["world_opacity"], 0.65_f32);
    assert_eq!(state["world_blur"], 0.35_f32);
    assert_eq!(
        application.studio_look.environment,
        EnvironmentPreset::Sunset
    );

    // Clearing custom_hdri_path resets custom path and restores Studio when Custom was active.
    application.studio_look.environment = EnvironmentPreset::Custom;
    application.apply_host_view_state(crate::cdmw_session::ViewStateChange {
        custom_hdri_path: Some(String::new()),
        ..Default::default()
    });
    assert!(application.view_state_report()["custom_hdri_path"].is_null());
    assert_eq!(
        application.studio_look.environment,
        EnvironmentPreset::Studio
    );
    Ok(())
}

#[test]
fn studio_look_panel_controls_expand_environment_section_cleanly() -> TestResult {
    let ctx = egui::Context::default();
    let mut studio_look = StudioLookSettings {
        environment: EnvironmentPreset::Daylight,
        wetness: 0.2,
        exposure: 1.2,
        env_rotation_degrees: 30.0,
        world_opacity: 0.8,
        world_blur: 0.25,
    };
    let mut env_header_rect = None;
    for _ in 0..2 {
        let mut output = ctx.run_ui(
            RawInput {
                screen_rect: Some(Rect::from_min_size(Pos2::ZERO, egui::vec2(260.0, 600.0))),
                ..Default::default()
            },
            |ui| {
                egui::Panel::left("test_left").show(ui, |ui| {
                    let _ =
                        draw_studio_look_panel_controls(ui, &mut studio_look, None, false, None);
                });
            },
        );
        output.textures_delta.clear();
        env_header_rect = output
            .shapes
            .iter()
            .find_map(|clipped| match &clipped.shape {
                Shape::Text(text) if text.galley.job.text == "Environment" => {
                    Some(text.visual_bounding_rect())
                }
                _ => None,
            });
    }
    let pos = env_header_rect
        .ok_or("missing Environment header")?
        .center();
    let mut click_output = ctx.run_ui(
        RawInput {
            screen_rect: Some(Rect::from_min_size(Pos2::ZERO, egui::vec2(260.0, 600.0))),
            events: vec![
                Event::PointerMoved(pos),
                pointer_button(pos, PointerButton::Primary, true),
                pointer_button(pos, PointerButton::Primary, false),
            ],
            ..Default::default()
        },
        |ui| {
            egui::Panel::left("test_left").show(ui, |ui| {
                let _ = draw_studio_look_panel_controls(ui, &mut studio_look, None, false, None);
            });
        },
    );
    click_output.textures_delta.clear();
    let mut expanded_output = ctx.run_ui(
        RawInput {
            screen_rect: Some(Rect::from_min_size(Pos2::ZERO, egui::vec2(260.0, 600.0))),
            ..Default::default()
        },
        |ui| {
            egui::Panel::left("test_left").show(ui, |ui| {
                let _ = draw_studio_look_panel_controls(ui, &mut studio_look, None, false, None);
            });
        },
    );
    expanded_output.textures_delta.clear();
    assert!(expanded_output.shapes.iter().any(|clipped| matches!(
        &clipped.shape,
        Shape::Text(text) if text.galley.job.text == "World Opacity"
    )));
    Ok(())
}

#[test]
fn camera_navigator_renders_below_shading_bar_and_hides_on_tiny_viewport() -> TestResult {
    let mut application = triangle_application()?;
    let small = Rect::from_min_size(Pos2::ZERO, egui::vec2(200.0, 150.0));
    assert!(LabApplication::camera_navigator_center(small).is_none());

    let viewport = Rect::from_min_size(Pos2::ZERO, egui::vec2(1280.0, 720.0));
    let center = LabApplication::camera_navigator_center(viewport)
        .ok_or("missing navigator center for 1280x720 viewport")?;
    assert!(center.x > viewport.right() - 80.0 && center.y >= 80.0);

    let ctx = egui::Context::default();
    let mut output = ctx.run_ui(
        RawInput {
            screen_rect: Some(viewport),
            ..Default::default()
        },
        |ui| {
            let response = ui.allocate_rect(viewport, egui::Sense::click_and_drag());
            let _ = response;
            application.paint_viewport_overlay(ui, viewport);
        },
    );
    output.textures_delta.clear();
    let labels: HashSet<String> = output
        .shapes
        .iter()
        .filter_map(|clipped| match &clipped.shape {
            Shape::Text(text) => Some(text.galley.job.text.clone()),
            _ => None,
        })
        .collect();
    for axis in ["X", "Y", "Z"] {
        assert!(
            labels.contains(axis),
            "expected camera navigator label {axis:?}, saw {labels:?}"
        );
    }
    Ok(())
}

#[test]
fn shared_preview_camera_navigator_paints_and_aligns_at_hidpi_scale() -> TestResult {
    use crate::camera::{OrbitCamera, StandardView};
    use crate::cdmw_ui::camera_navigator;

    let mut harness = HudHarness::new();
    let camera = OrbitCamera::default();
    let logical_rect = Rect::from_min_size(Pos2::ZERO, egui::vec2(1000.0, 700.0));
    let scale = 1.5_f32;
    let mut out = harness.ctx.run_ui(
        RawInput {
            screen_rect: Some(logical_rect),
            ..Default::default()
        },
        |ui| {
            let _ = harness.hud.draw(
                ui.ctx(),
                logical_rect,
                ViewportShadingState {
                    view_mode: harness.view_mode,
                    lighting_preset: &mut harness.lighting_preset,
                    studio_look: &mut harness.studio_look,
                    lighting_depth: &mut harness.lighting_depth,
                    ground_visible: &mut harness.ground_visible,
                    ground_grid: &mut harness.ground_grid,
                    textured_available: true,
                    textured_reason: "",
                    custom_hdri_label: None,
                    custom_hdri_preview: None,
                    custom_hdri_error: None,
                },
            );
            let nav_painter = ui.ctx().layer_painter(egui::LayerId::new(
                egui::Order::Background,
                egui::Id::new("cdmw_preview_camera_navigator_test"),
            ));
            camera_navigator::paint(&nav_painter, &camera, logical_rect, None, false);
        },
    );
    out.textures_delta.clear();
    let labels: HashSet<String> = out
        .shapes
        .iter()
        .filter_map(|clipped| match &clipped.shape {
            Shape::Text(text) => Some(text.galley.job.text.clone()),
            _ => None,
        })
        .collect();
    for axis in ["X", "Y", "Z"] {
        assert!(labels.contains(axis), "missing shared axis label {axis:?}");
    }

    // Physical pixel point (scale * logical_arm_screen) must resolve identically to logical hit.
    let x_arm = camera_navigator::arms(&camera, logical_rect)
        .into_iter()
        .find(|arm| arm.view == StandardView::Right)
        .ok_or("missing +X arm")?;
    let physical_point = x_arm.screen * scale;
    assert!(camera_navigator::hit(physical_point / scale, logical_rect));
    assert_eq!(
        camera_navigator::view_at(&camera, physical_point / scale, logical_rect),
        Some(StandardView::Right)
    );
    Ok(())
}

#[test]
fn camera_navigator_click_snaps_standard_view_without_modifying_mesh() -> TestResult {
    let mut application = triangle_application()?;
    application.cdmw_host_connected = true;
    application.cdmw_orbit_mode = true;
    let viewport = Rect::from_min_size(Pos2::ZERO, egui::vec2(1280.0, 720.0));
    let geometry_before = application
        .mesh
        .as_ref()
        .ok_or("missing mesh")?
        .geometry_revision;

    let x_arm = application
        .camera_navigator_arms(viewport)
        .into_iter()
        .find(|arm| arm.view == crate::camera::StandardView::Right)
        .ok_or("missing +X arm")?;
    application
        .pointer_events
        .push(ViewportPointerEvent::PrimaryPressed(x_arm.screen));
    application
        .pointer_events
        .push(ViewportPointerEvent::PrimaryReleased(x_arm.screen));

    let ctx = egui::Context::default();
    let mut output = ctx.run_ui(
        RawInput {
            screen_rect: Some(viewport),
            ..Default::default()
        },
        |ui| {
            let response = ui.allocate_rect(viewport, egui::Sense::click_and_drag());
            application.handle_viewport_input(ui, viewport, &response);
        },
    );
    output.textures_delta.clear();

    let mut expected = application.camera.clone();
    expected.set_standard_view(crate::camera::StandardView::Right);
    assert_eq!(application.camera.orbit_state(), expected.orbit_state());
    assert_eq!(application.status, "Camera switched to Right view");
    let mesh = application.mesh.as_ref().ok_or("missing mesh")?;
    assert_eq!(mesh.geometry_revision, geometry_before);
    assert!(mesh.selection.vertices.is_empty());
    Ok(())
}

#[test]
fn camera_navigator_drag_orbits_camera_without_starting_edit_gesture() -> TestResult {
    let mut application = triangle_application()?;
    let viewport = Rect::from_min_size(Pos2::ZERO, egui::vec2(1280.0, 720.0));
    let center = LabApplication::camera_navigator_center(viewport)
        .ok_or("missing navigator center")?;
    let before = application.camera.orbit_state();

    application
        .pointer_events
        .push(ViewportPointerEvent::PrimaryPressed(center));
    application
        .pointer_events
        .push(ViewportPointerEvent::PrimaryMoved(center + glam::Vec2::new(24.0, -12.0)));
    application
        .pointer_events
        .push(ViewportPointerEvent::PrimaryReleased(center + glam::Vec2::new(24.0, -12.0)));

    let ctx = egui::Context::default();
    let mut output = ctx.run_ui(
        RawInput {
            screen_rect: Some(viewport),
            ..Default::default()
        },
        |ui| {
            let response = ui.allocate_rect(viewport, egui::Sense::click_and_drag());
            application.handle_viewport_input(ui, viewport, &response);
        },
    );
    output.textures_delta.clear();

    assert_ne!(application.camera.orbit_state(), before);
    assert!(application.selection_gesture.is_none());
    assert!(application.edit_gesture.is_none());
    assert!(application.camera_navigator_drag.is_none());
    Ok(())
}

#[test]
fn camera_navigator_ignores_press_when_shading_popover_open() -> TestResult {
    let mut application = triangle_application()?;
    let viewport = Rect::from_min_size(Pos2::ZERO, egui::vec2(1280.0, 720.0));
    let center = LabApplication::camera_navigator_center(viewport)
        .ok_or("missing navigator center")?;
    application.viewport_shading_hud.popover_open = true;

    let handled = application.handle_camera_navigator_pointer(
        &ViewportPointerEvent::PrimaryPressed(center),
        viewport,
    );
    assert!(!handled);
    assert!(application.camera_navigator_drag.is_none());
    Ok(())
}
