//! Shared Blender-style Viewport Shading bar, LookDev popover, and Studio Look controls.

use cdmw_render_wgpu::{
    EnvironmentPreset, LightingDepthSettings, LightingPreset, StudioLookSettings, ViewMode,
    builtin_environment_sphere_rgba8,
};
use egui::{
    Align2, Button, Color32, ColorImage, ComboBox, CornerRadius, Frame, Margin, Pos2, Rect,
    RichText, Sense, Stroke, TextureHandle, TextureOptions, Ui, Vec2, vec2,
};

const SPHERE_THUMB_SIZE: u32 = 64;

#[must_use]
pub(crate) const fn env_label(preset: EnvironmentPreset) -> &'static str {
    match preset {
        EnvironmentPreset::Studio => "Studio",
        EnvironmentPreset::Daylight => "Pywel Daylight",
        EnvironmentPreset::Sunset => "Pywel Sunset",
        EnvironmentPreset::Overcast => "Overcast Forest",
        EnvironmentPreset::Night => "Moonlit Night",
        EnvironmentPreset::Torchlit => "Torchlit Interior",
        EnvironmentPreset::Custom => "Custom HDRI",
    }
}

pub(crate) struct ViewportShadingState<'a> {
    pub(crate) view_mode: ViewMode,
    pub(crate) lighting_preset: &'a mut LightingPreset,
    pub(crate) studio_look: &'a mut StudioLookSettings,
    pub(crate) lighting_depth: &'a mut LightingDepthSettings,
    pub(crate) ground_visible: &'a mut bool,
    pub(crate) ground_grid: &'a mut bool,
    pub(crate) textured_available: bool,
    pub(crate) textured_reason: &'a str,
    pub(crate) custom_hdri_label: Option<&'a str>,
    pub(crate) custom_hdri_preview: Option<(u64, &'a [u8], u32)>,
    pub(crate) custom_hdri_error: Option<&'a str>,
}

#[derive(Debug, Default, Clone, Copy)]
pub(crate) struct ViewportShadingResult {
    pub(crate) changed: bool,
    pub(crate) new_view_mode: Option<ViewMode>,
    pub(crate) browse_custom_hdri: bool,
    pub(crate) clear_custom_hdri: bool,
    pub(crate) pointer_over_hud: bool,
}

#[derive(Debug, Default, Clone, Copy)]
pub(crate) struct StudioLookPanelResult {
    pub(crate) changed: bool,
    pub(crate) browse_custom_hdri: bool,
    pub(crate) clear_custom_hdri: bool,
}

#[derive(Default)]
pub(crate) struct ViewportShadingHud {
    builtin_spheres: [Option<TextureHandle>; 6],
    custom_sphere: Option<(u64, TextureHandle)>,
    pub(crate) popover_open: bool,
    bar_rect: Option<Rect>,
    popover_rect: Option<Rect>,
}

impl ViewportShadingHud {
    #[cfg(test)]
    #[must_use]
    pub(crate) fn hud_rects(&self) -> (Option<Rect>, Option<Rect>) {
        (self.bar_rect, self.popover_rect)
    }

    pub(crate) fn clear_textures(&mut self) {
        self.builtin_spheres = std::array::from_fn(|_| None);
        self.custom_sphere = None;
    }

    #[must_use]
    pub(crate) fn pointer_over_hud(&self, ctx: &egui::Context) -> bool {
        let Some(pos) = ctx
            .pointer_interact_pos()
            .or_else(|| ctx.pointer_hover_pos())
        else {
            return false;
        };
        if self.bar_rect.is_some_and(|rect| rect.contains(pos)) {
            return true;
        }
        if self.popover_open && self.popover_rect.is_some_and(|rect| rect.contains(pos)) {
            return true;
        }
        false
    }

    fn builtin_texture(
        &mut self,
        ctx: &egui::Context,
        preset: EnvironmentPreset,
    ) -> egui::TextureId {
        let idx = (preset.layer_index() as usize).min(5);
        let slot = &mut self.builtin_spheres[idx];
        let handle = slot.get_or_insert_with(|| {
            let rgba = builtin_environment_sphere_rgba8(preset, SPHERE_THUMB_SIZE);
            let image = ColorImage::from_rgba_unmultiplied(
                [SPHERE_THUMB_SIZE as usize, SPHERE_THUMB_SIZE as usize],
                &rgba,
            );
            ctx.load_texture(
                format!("cdmw_env_sphere_{}", preset.id()),
                image,
                TextureOptions::LINEAR,
            )
        });
        handle.id()
    }

    fn custom_texture(
        &mut self,
        ctx: &egui::Context,
        preview: Option<(u64, &[u8], u32)>,
    ) -> Option<egui::TextureId> {
        let (revision, rgba, size) = preview?;
        let needs_upload = self
            .custom_sphere
            .as_ref()
            .is_none_or(|(rev, _)| *rev != revision);
        if needs_upload {
            let image = ColorImage::from_rgba_unmultiplied([size as usize, size as usize], rgba);
            let handle = ctx.load_texture(
                format!("cdmw_env_sphere_custom_{revision}"),
                image,
                TextureOptions::LINEAR,
            );
            self.custom_sphere = Some((revision, handle));
        }
        self.custom_sphere.as_ref().map(|(_, handle)| handle.id())
    }

    pub(crate) fn draw(
        &mut self,
        ctx: &egui::Context,
        viewport_rect: Rect,
        mut state: ViewportShadingState<'_>,
    ) -> ViewportShadingResult {
        let mut result = ViewportShadingResult::default();
        if viewport_rect.width() < 220.0 || viewport_rect.height() < 140.0 {
            self.bar_rect = None;
            self.popover_rect = None;
            return result;
        }

        if self.popover_open
            && ctx.input_mut(|input| input.consume_key(egui::Modifiers::NONE, egui::Key::Escape))
        {
            self.popover_open = false;
        }

        let bar_anchor = Pos2::new(viewport_rect.right() - 12.0, viewport_rect.top() + 10.0);
        let bar_area = egui::Area::new(egui::Id::new("cdmw_viewport_shading_bar"))
            .order(egui::Order::Foreground)
            .movable(false)
            .pivot(Align2::RIGHT_TOP)
            .fixed_pos(bar_anchor)
            .show(ctx, |ui| {
                let frame_fill = ui.visuals().window_fill().linear_multiply(0.92);
                let frame_stroke =
                    Stroke::new(1.0, ui.visuals().widgets.noninteractive.bg_stroke.color);
                Frame::new()
                    .fill(frame_fill)
                    .stroke(frame_stroke)
                    .corner_radius(CornerRadius::same(6))
                    .inner_margin(Margin::symmetric(5, 3))
                    .show(ui, |ui| {
                        ui.horizontal(|ui| {
                            ui.spacing_mut().item_spacing = vec2(3.0, 0.0);
                            draw_shading_mode_button(
                                ui,
                                ShadingIconKind::Wireframe,
                                state.view_mode == ViewMode::Wireframe,
                                true,
                                "Wireframe",
                                None,
                                || {
                                    result.changed = true;
                                    result.new_view_mode = Some(ViewMode::Wireframe);
                                },
                            );
                            draw_shading_mode_button(
                                ui,
                                ShadingIconKind::Solid,
                                state.view_mode == ViewMode::Solid,
                                true,
                                "Solid",
                                None,
                                || {
                                    result.changed = true;
                                    result.new_view_mode = Some(ViewMode::Solid);
                                },
                            );
                            draw_shading_mode_button(
                                ui,
                                ShadingIconKind::Textured,
                                state.view_mode == ViewMode::TexturedSolid,
                                state.textured_available,
                                "Textured",
                                Some(state.textured_reason),
                                || {
                                    result.changed = true;
                                    result.new_view_mode = Some(ViewMode::TexturedSolid);
                                },
                            );
                            draw_shading_mode_button(
                                ui,
                                ShadingIconKind::Outdoor,
                                state.view_mode == ViewMode::GameOutdoor,
                                state.textured_available,
                                "Game Outdoor",
                                Some(state.textured_reason),
                                || {
                                    result.changed = true;
                                    result.new_view_mode = Some(ViewMode::GameOutdoor);
                                },
                            );

                            ui.separator();

                            let active_env = effective_display_environment(
                                state.view_mode,
                                *state.studio_look,
                                state.custom_hdri_preview.is_some(),
                            );
                            let mini_tex = if active_env == EnvironmentPreset::Custom {
                                self.custom_texture(ctx, state.custom_hdri_preview)
                                    .unwrap_or_else(|| {
                                        self.builtin_texture(ctx, EnvironmentPreset::Studio)
                                    })
                            } else {
                                self.builtin_texture(ctx, active_env)
                            };
                            let toggle_size = vec2(34.0, 22.0);
                            let (toggle_rect, toggle_resp) =
                                ui.allocate_exact_size(toggle_size, Sense::click());
                            let toggle_fill = if self.popover_open {
                                ui.visuals().selection.bg_fill
                            } else if toggle_resp.hovered() {
                                ui.visuals().widgets.hovered.weak_bg_fill
                            } else {
                                Color32::TRANSPARENT
                            };
                            ui.painter().rect_filled(
                                toggle_rect,
                                CornerRadius::same(4),
                                toggle_fill,
                            );
                            let sphere_center =
                                Pos2::new(toggle_rect.left() + 10.0, toggle_rect.center().y);
                            let sphere_rect =
                                Rect::from_center_size(sphere_center, vec2(14.0, 14.0));
                            ui.painter().image(
                                mini_tex,
                                sphere_rect,
                                Rect::from_min_max(Pos2::ZERO, Pos2::new(1.0, 1.0)),
                                Color32::WHITE,
                            );
                            let arrow_x = toggle_rect.right() - 8.5;
                            let arrow_y = toggle_rect.center().y;
                            let arrow_col = ui.visuals().text_color();
                            let pts = if self.popover_open {
                                vec![
                                    Pos2::new(arrow_x - 3.5, arrow_y + 1.5),
                                    Pos2::new(arrow_x + 3.5, arrow_y + 1.5),
                                    Pos2::new(arrow_x, arrow_y - 2.5),
                                ]
                            } else {
                                vec![
                                    Pos2::new(arrow_x - 3.5, arrow_y - 1.5),
                                    Pos2::new(arrow_x + 3.5, arrow_y - 1.5),
                                    Pos2::new(arrow_x, arrow_y + 2.5),
                                ]
                            };
                            ui.painter().add(egui::Shape::convex_polygon(
                                pts,
                                arrow_col,
                                Stroke::NONE,
                            ));
                            if toggle_resp
                                .on_hover_text(crate::localization::tr("Viewport Shading"))
                                .clicked()
                            {
                                self.popover_open = !self.popover_open;
                            }
                        });
                    });
            });
        self.bar_rect = Some(bar_area.response.rect);

        if self.popover_open {
            let bar_rect = bar_area.response.rect;
            let pop_width = 276.0_f32.min((viewport_rect.width() - 16.0).max(200.0));
            let pop_x = (bar_rect.right() - pop_width).clamp(
                viewport_rect.left() + 6.0,
                (viewport_rect.right() - pop_width - 6.0).max(viewport_rect.left() + 6.0),
            );
            let pop_y = (bar_rect.bottom() + 6.0)
                .min((viewport_rect.bottom() - 120.0).max(viewport_rect.top() + 6.0));
            let pop_area = egui::Area::new(egui::Id::new("cdmw_viewport_shading_popover"))
                .order(egui::Order::Foreground)
                .movable(false)
                .constrain_to(viewport_rect)
                .fixed_pos(Pos2::new(pop_x, pop_y))
                .show(ctx, |ui| {
                    let frame_fill = ui.visuals().window_fill();
                    let frame_stroke =
                        Stroke::new(1.0, ui.visuals().widgets.noninteractive.bg_stroke.color);
                    Frame::window(ui.style())
                        .fill(frame_fill)
                        .stroke(frame_stroke)
                        .corner_radius(CornerRadius::same(8))
                        .inner_margin(Margin::same(10))
                        .show(ui, |ui| {
                            ui.set_width(pop_width - 20.0);
                            let max_h = (viewport_rect.bottom() - pop_y - 16.0).max(120.0);
                            egui::ScrollArea::vertical()
                                .max_height(max_h)
                                .min_scrolled_height(max_h)
                                .auto_shrink([false, true])
                                .show(ui, |ui| {
                                    self.draw_popover_contents(ctx, ui, &mut state, &mut result);
                                });
                        });
                });
            let pop_rect = pop_area.response.rect;
            self.popover_rect = Some(pop_rect);

            let outside_click = ctx.input(|input| {
                input.pointer.primary_clicked()
                    && input
                        .pointer
                        .interact_pos()
                        .is_some_and(|pos| !bar_rect.contains(pos) && !pop_rect.contains(pos))
            });
            if outside_click && !egui::Popup::is_any_open(ctx) {
                self.popover_open = false;
            }
        } else {
            self.popover_rect = None;
        }

        result.pointer_over_hud = self.pointer_over_hud(ctx);
        result
    }

    fn draw_popover_contents(
        &mut self,
        ctx: &egui::Context,
        ui: &mut Ui,
        state: &mut ViewportShadingState<'_>,
        result: &mut ViewportShadingResult,
    ) {
        ui.label(RichText::new(crate::localization::tr("Viewport Shading")).strong());
        ui.separator();

        ui.label(
            RichText::new(crate::localization::tr("Lighting"))
                .small()
                .strong(),
        );
        let prev_preset = *state.lighting_preset;
        ComboBox::from_id_salt("cdmw_hud_lighting_preset")
            .width(ui.available_width())
            .truncate()
            .selected_text(crate::localization::tr(state.lighting_preset.label()))
            .show_ui(ui, |ui| {
                for preset in LightingPreset::MENU {
                    ui.selectable_value(
                        state.lighting_preset,
                        preset,
                        crate::localization::tr(preset.label()),
                    );
                }
            });
        if *state.lighting_preset != prev_preset {
            result.changed = true;
        }

        ui.add_space(4.0);
        let active_env = effective_display_environment(
            state.view_mode,
            *state.studio_look,
            state.custom_hdri_preview.is_some(),
        );
        let active_tex = if active_env == EnvironmentPreset::Custom {
            self.custom_texture(ctx, state.custom_hdri_preview)
                .unwrap_or_else(|| self.builtin_texture(ctx, EnvironmentPreset::Studio))
        } else {
            self.builtin_texture(ctx, active_env)
        };
        let active_name = if active_env == EnvironmentPreset::Custom {
            state
                .custom_hdri_label
                .map(str::to_owned)
                .unwrap_or_else(|| crate::localization::tr(env_label(EnvironmentPreset::Custom)))
        } else {
            crate::localization::tr(env_label(active_env))
        };

        // Active HDRI preview banner with Load/Clear custom .hdr buttons.
        Frame::new()
            .fill(ui.visuals().selection.bg_fill.linear_multiply(0.32))
            .stroke(Stroke::new(
                1.0,
                ui.visuals().selection.bg_fill.linear_multiply(0.65),
            ))
            .corner_radius(CornerRadius::same(6))
            .inner_margin(Margin::symmetric(8, 6))
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    ui.image((active_tex, vec2(54.0, 54.0)));
                    ui.vertical(|ui| {
                        ui.label(RichText::new(&active_name).strong());
                        ui.horizontal(|ui| {
                            if ui
                                .button(crate::localization::tr("Load HDRI..."))
                                .on_hover_text(crate::localization::tr(
                                    "Load a custom Radiance .hdr environment map.",
                                ))
                                .clicked()
                            {
                                result.browse_custom_hdri = true;
                            }
                            if state.custom_hdri_preview.is_some()
                                && ui
                                    .button("×")
                                    .on_hover_text(crate::localization::tr(
                                        "Clear the custom HDRI environment.",
                                    ))
                                    .clicked()
                            {
                                result.clear_custom_hdri = true;
                            }
                        });
                    });
                });
            });

        ui.add_space(4.0);
        // 4x2 Sphere Gallery (6 built-in environments + Custom HDRI).
        let tile_size = vec2(56.0, 50.0);
        egui::Grid::new("cdmw_hud_env_sphere_grid")
            .num_columns(4)
            .spacing(vec2(4.0, 4.0))
            .show(ui, |ui| {
                for (index, preset) in EnvironmentPreset::BUILTIN.iter().copied().enumerate() {
                    let selected = *state.lighting_preset == LightingPreset::StudioFixed
                        && active_env == preset;
                    let tex = self.builtin_texture(ctx, preset);
                    if draw_sphere_tile(
                        ui,
                        tile_size,
                        Some(tex),
                        selected,
                        &crate::localization::tr(env_label(preset)),
                    ) {
                        *state.lighting_preset = LightingPreset::StudioFixed;
                        state.studio_look.environment = preset;
                        result.changed = true;
                    }
                    if index % 4 == 3 {
                        ui.end_row();
                    }
                }
                let custom_selected = *state.lighting_preset == LightingPreset::StudioFixed
                    && active_env == EnvironmentPreset::Custom;
                let custom_tex = self.custom_texture(ctx, state.custom_hdri_preview);
                let custom_tip = state
                    .custom_hdri_label
                    .map(|name| format!("{}: {name}", crate::localization::tr("Custom HDRI")))
                    .unwrap_or_else(|| {
                        crate::localization::tr("Load a custom Radiance .hdr environment map.")
                    });
                if draw_sphere_tile(ui, tile_size, custom_tex, custom_selected, &custom_tip) {
                    if state.custom_hdri_preview.is_some() {
                        *state.lighting_preset = LightingPreset::StudioFixed;
                        state.studio_look.environment = EnvironmentPreset::Custom;
                        result.changed = true;
                    } else {
                        result.browse_custom_hdri = true;
                    }
                }
                ui.end_row();
            });

        if let Some(error) = state.custom_hdri_error {
            ui.label(
                RichText::new(error)
                    .small()
                    .color(Color32::from_rgb(235, 130, 110)),
            );
        }

        if *state.lighting_preset == LightingPreset::StudioFixed {
            ui.add_space(4.0);
            let mut rot = state.studio_look.env_rotation_degrees;
            if ui
                .add(
                    crate::cdmw_ui::numeric::slider(&mut rot, -180.0..=180.0)
                        .suffix("°")
                        .text(crate::localization::tr("Light rotation")),
                )
                .changed()
            {
                state.studio_look.env_rotation_degrees = rot;
                result.changed = true;
            }
            let mut exp = state.studio_look.exposure;
            if ui
                .add(
                    crate::cdmw_ui::numeric::slider(&mut exp, 0.5..=2.0)
                        .text(crate::localization::tr("Exposure")),
                )
                .changed()
            {
                state.studio_look.exposure = exp;
                result.changed = true;
            }
            let mut opacity_pct = state.studio_look.sanitized_world_opacity() * 100.0;
            if ui
                .add(
                    crate::cdmw_ui::numeric::slider(&mut opacity_pct, 0.0..=100.0)
                        .suffix("%")
                        .text(crate::localization::tr("World Opacity")),
                )
                .changed()
            {
                state.studio_look.world_opacity = (opacity_pct / 100.0).clamp(0.0, 1.0);
                result.changed = true;
            }
            let mut blur = state.studio_look.sanitized_world_blur();
            if ui
                .add(
                    crate::cdmw_ui::numeric::slider(&mut blur, 0.0..=1.0)
                        .text(crate::localization::tr("Blur")),
                )
                .changed()
            {
                state.studio_look.world_blur = blur.clamp(0.0, 1.0);
                result.changed = true;
            }
            let mut wet_pct = state.studio_look.sanitized_wetness() * 100.0;
            if ui
                .add(
                    crate::cdmw_ui::numeric::slider(&mut wet_pct, 0.0..=100.0)
                        .suffix("%")
                        .text(crate::localization::tr("Wetness")),
                )
                .changed()
            {
                state.studio_look.wetness = (wet_pct / 100.0).clamp(0.0, 1.0);
                result.changed = true;
            }
            let is_default = *state.studio_look == StudioLookSettings::default();
            if ui
                .add_enabled(!is_default, Button::new(crate::localization::tr("Reset")))
                .clicked()
            {
                *state.studio_look = StudioLookSettings::default();
                result.changed = true;
            }
        }

        ui.separator();
        ui.horizontal_wrapped(|ui| {
            if ui
                .checkbox(
                    &mut state.lighting_depth.shadows,
                    crate::localization::tr("Shadows"),
                )
                .changed()
            {
                result.changed = true;
            }
            if ui
                .checkbox(
                    &mut state.lighting_depth.ambient_occlusion,
                    crate::localization::tr("Ambient occlusion"),
                )
                .changed()
            {
                result.changed = true;
            }
            if ui
                .checkbox(state.ground_visible, crate::localization::tr("Ground"))
                .changed()
            {
                result.changed = true;
            }
            if ui
                .add_enabled(
                    *state.ground_visible,
                    egui::Checkbox::new(state.ground_grid, crate::localization::tr("Ground grid")),
                )
                .changed()
            {
                result.changed = true;
            }
        });
    }
}

pub(crate) fn draw_studio_look_panel_controls(
    ui: &mut Ui,
    studio_look: &mut StudioLookSettings,
    custom_hdri_label: Option<&str>,
    has_custom_hdri: bool,
    custom_hdri_error: Option<&str>,
) -> StudioLookPanelResult {
    let mut result = StudioLookPanelResult::default();
    let mut wetness_percent = studio_look.sanitized_wetness() * 100.0;
    if ui
        .add(
            crate::cdmw_ui::numeric::slider(&mut wetness_percent, 0.0..=100.0)
                .suffix("%")
                .text(crate::localization::tr("Wetness")),
        )
        .changed()
    {
        studio_look.wetness = (wetness_percent / 100.0).clamp(0.0, 1.0);
        result.changed = true;
    }
    if ui
        .add(
            crate::cdmw_ui::numeric::slider(&mut studio_look.exposure, 0.5..=2.0)
                .text(crate::localization::tr("Exposure")),
        )
        .changed()
    {
        result.changed = true;
    }
    if ui
        .add(
            crate::cdmw_ui::numeric::slider(&mut studio_look.env_rotation_degrees, -180.0..=180.0)
                .suffix("°")
                .text(crate::localization::tr("Light rotation")),
        )
        .changed()
    {
        result.changed = true;
    }
    egui::CollapsingHeader::new(crate::localization::tr("Environment"))
        .id_salt("cdmw_studio_look_env_backdrop")
        .default_open(false)
        .show(ui, |ui| {
            let prev_env = studio_look.environment;
            let active_text = if studio_look.environment == EnvironmentPreset::Custom {
                custom_hdri_label.map(str::to_owned).unwrap_or_else(|| {
                    crate::localization::tr(env_label(EnvironmentPreset::Custom))
                })
            } else {
                crate::localization::tr(env_label(studio_look.environment))
            };
            ComboBox::from_id_salt("studio_look_environment")
                .width(ui.available_width())
                .truncate()
                .selected_text(active_text)
                .show_ui(ui, |ui| {
                    for preset in EnvironmentPreset::BUILTIN {
                        ui.selectable_value(
                            &mut studio_look.environment,
                            preset,
                            crate::localization::tr(env_label(preset)),
                        );
                    }
                    if has_custom_hdri {
                        let label = custom_hdri_label.map(str::to_owned).unwrap_or_else(|| {
                            crate::localization::tr(env_label(EnvironmentPreset::Custom))
                        });
                        ui.selectable_value(
                            &mut studio_look.environment,
                            EnvironmentPreset::Custom,
                            label,
                        );
                    }
                });
            if studio_look.environment != prev_env {
                result.changed = true;
            }
            ui.horizontal(|ui| {
                if ui
                    .button(crate::localization::tr("Load HDRI..."))
                    .on_hover_text(crate::localization::tr(
                        "Load a custom Radiance .hdr environment map.",
                    ))
                    .clicked()
                {
                    result.browse_custom_hdri = true;
                }
                if has_custom_hdri && ui.button(crate::localization::tr("Clear HDRI")).clicked() {
                    result.clear_custom_hdri = true;
                }
            });
            if let Some(error) = custom_hdri_error {
                ui.label(
                    RichText::new(error)
                        .small()
                        .color(Color32::from_rgb(235, 130, 110)),
                );
            }
            let mut opacity_percent = studio_look.sanitized_world_opacity() * 100.0;
            if ui
                .add(
                    crate::cdmw_ui::numeric::slider(&mut opacity_percent, 0.0..=100.0)
                        .suffix("%")
                        .text(crate::localization::tr("World Opacity")),
                )
                .changed()
            {
                studio_look.world_opacity = (opacity_percent / 100.0).clamp(0.0, 1.0);
                result.changed = true;
            }
            if ui
                .add(
                    crate::cdmw_ui::numeric::slider(&mut studio_look.world_blur, 0.0..=1.0)
                        .text(crate::localization::tr("Blur")),
                )
                .changed()
            {
                studio_look.world_blur = studio_look.world_blur.clamp(0.0, 1.0);
                result.changed = true;
            }
        });
    let is_default = *studio_look == StudioLookSettings::default();
    if ui
        .add_enabled(!is_default, Button::new(crate::localization::tr("Reset")))
        .clicked()
    {
        *studio_look = StudioLookSettings::default();
        result.changed = true;
    }
    result
}

fn effective_display_environment(
    mode: ViewMode,
    look: StudioLookSettings,
    has_custom: bool,
) -> EnvironmentPreset {
    if look.environment == EnvironmentPreset::Custom && !has_custom {
        return EnvironmentPreset::Studio;
    }
    if mode == ViewMode::GameOutdoor && look.environment == EnvironmentPreset::Studio {
        EnvironmentPreset::Daylight
    } else {
        look.environment
    }
}

fn draw_sphere_tile(
    ui: &mut Ui,
    size: Vec2,
    texture: Option<egui::TextureId>,
    selected: bool,
    tooltip: &str,
) -> bool {
    let (rect, response) = ui.allocate_exact_size(size, Sense::click());
    let bg = if selected {
        ui.visuals().selection.bg_fill
    } else if response.hovered() {
        ui.visuals().widgets.hovered.weak_bg_fill
    } else {
        ui.visuals().faint_bg_color
    };
    let border = if selected {
        ui.visuals().selection.stroke
    } else {
        Stroke::new(1.0, ui.visuals().widgets.noninteractive.bg_stroke.color)
    };
    ui.painter().rect(
        rect,
        CornerRadius::same(5),
        bg,
        border,
        egui::StrokeKind::Inside,
    );
    let sphere_rect = Rect::from_center_size(rect.center(), vec2(38.0, 38.0));
    if let Some(tex) = texture {
        ui.painter().image(
            tex,
            sphere_rect,
            Rect::from_min_max(Pos2::ZERO, Pos2::new(1.0, 1.0)),
            Color32::WHITE,
        );
    } else {
        let stroke = Stroke::new(1.2, ui.visuals().text_color().linear_multiply(0.65));
        ui.painter().circle_stroke(rect.center(), 17.0, stroke);
        ui.painter().text(
            rect.center(),
            Align2::CENTER_CENTER,
            "HDR",
            egui::FontId::proportional(10.0),
            ui.visuals().text_color(),
        );
    }
    response.on_hover_text(tooltip).clicked()
}

#[derive(Clone, Copy)]
enum ShadingIconKind {
    Wireframe,
    Solid,
    Textured,
    Outdoor,
}

fn draw_shading_mode_button(
    ui: &mut Ui,
    kind: ShadingIconKind,
    selected: bool,
    enabled: bool,
    label: &str,
    disabled_reason: Option<&str>,
    on_click: impl FnOnce(),
) {
    let sense = if enabled {
        Sense::click()
    } else {
        Sense::hover()
    };
    let (rect, response) = ui.allocate_exact_size(vec2(24.0, 22.0), sense);
    let fill = if selected {
        ui.visuals().selection.bg_fill
    } else if enabled && response.hovered() {
        ui.visuals().widgets.hovered.weak_bg_fill
    } else {
        Color32::TRANSPARENT
    };
    ui.painter().rect_filled(rect, CornerRadius::same(4), fill);

    let center = rect.center();
    let radius = 7.0_f32;
    let painter = ui.painter();
    let alpha = if enabled { 1.0 } else { 0.4 };
    let tint = |c: Color32| c.linear_multiply(alpha);
    match kind {
        ShadingIconKind::Wireframe => {
            let line = Stroke::new(1.2, tint(ui.visuals().text_color()));
            painter.circle_stroke(center, radius, line);
            painter.line_segment(
                [center - vec2(radius, 0.0), center + vec2(radius, 0.0)],
                line,
            );
            painter.line_segment(
                [center - vec2(0.0, radius), center + vec2(0.0, radius)],
                line,
            );
        }
        ShadingIconKind::Solid => {
            painter.circle_filled(center, radius, tint(Color32::from_gray(175)));
            painter.circle_stroke(
                center,
                radius,
                Stroke::new(1.0, tint(Color32::from_gray(75))),
            );
        }
        ShadingIconKind::Textured => {
            painter.circle_filled(center, radius, tint(Color32::from_gray(60)));
            let q = radius * 0.52;
            painter.rect_filled(
                Rect::from_min_max(center - vec2(q, q), center),
                CornerRadius::ZERO,
                tint(Color32::from_gray(225)),
            );
            painter.rect_filled(
                Rect::from_min_max(center, center + vec2(q, q)),
                CornerRadius::ZERO,
                tint(Color32::from_gray(225)),
            );
            painter.circle_stroke(
                center,
                radius,
                Stroke::new(1.0, tint(Color32::from_gray(210))),
            );
        }
        ShadingIconKind::Outdoor => {
            painter.circle_filled(center, radius, tint(Color32::from_rgb(95, 155, 225)));
            painter.rect_filled(
                Rect::from_min_max(
                    Pos2::new(center.x - radius * 0.85, center.y + 0.5),
                    Pos2::new(center.x + radius * 0.85, center.y + radius * 0.72),
                ),
                CornerRadius::same(2),
                tint(Color32::from_rgb(135, 110, 78)),
            );
            painter.circle_filled(
                center + vec2(-2.2, -2.5),
                2.0,
                tint(Color32::from_rgb(255, 235, 165)),
            );
            painter.circle_stroke(
                center,
                radius,
                Stroke::new(1.0, tint(Color32::from_gray(220))),
            );
        }
    }

    let tipped = if enabled {
        response.on_hover_text(crate::localization::tr(label))
    } else {
        let msg = disabled_reason.unwrap_or(label);
        response.on_hover_text(crate::localization::tr(msg))
    };
    if enabled && tipped.clicked() {
        on_click();
    }
}
