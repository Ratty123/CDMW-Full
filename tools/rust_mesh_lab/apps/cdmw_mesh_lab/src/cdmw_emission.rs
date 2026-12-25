#![forbid(unsafe_code)]
use super::*;

impl LabApplication {
    /// Draws the section and says whether it is (still partly) open.
    pub(super) fn draw_cdmw_emission(
        &self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
    ) -> bool {
        let Some(state) = self.cdmw_state.get("emission") else {
            return false;
        };
        crate::localization::collapsing("Glow (experimental)").id_salt("part_emission").show(ui, |ui| {
            let selected = self.selected_part_indices();
            let rows = state["parts"].as_array().into_iter().flatten()
                .filter(|row| row["index"].as_u64().is_some_and(|index| selected.contains(&(index as u32))))
                .collect::<Vec<_>>();
            let ids = rows.iter().map(|row| row["id"].clone()).collect::<Vec<_>>();
            let saved = rows.first().map(|row| &row["emission"]);
            if rows.iter().any(|row| Some(&row["emission"]) != saved) {
                ui.small(crate::localization::tr("Selected parts have different glow settings."));
            }
            let key = egui::Id::new(("emission_values", ids.iter().map(Value::to_string).collect::<Vec<_>>(),
                rows.iter().map(|row| row["emission"].to_string()).collect::<Vec<_>>()));
            let mut values = ui.ctx().data_mut(|data| data.get_temp::<[f32; 13]>(key)).unwrap_or_else(|| {
                let mut v = [1.0, 1.0, 1.0, 4.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 0.1, 0.0];
                if let Some(saved) = saved {
                    for i in 0..3 { v[i] = saved["color"][i].as_f64().unwrap_or(1.0) as f32; }
                    v[3] = saved["intensity"].as_f64().unwrap_or(4.0) as f32;
                    if !saved["rgb"].is_null() {
                        v[8] = 1.0;
                        v[9] = saved["rgb"]["intensity"].as_f64().unwrap_or(1.0) as f32;
                        v[10] = saved["rgb"]["reveal"].as_f64().unwrap_or(1.0) as f32;
                        v[11] = saved["rgb"]["softness"].as_f64().unwrap_or(0.1) as f32;
                        v[12] = if saved["rgb"]["inverse"].as_bool().unwrap_or(false) { 1.0 } else { 0.0 };
                    }
                    for (i, name) in ["flow_u", "flow_v", "pulse_frequency", "pulse_minimum"].into_iter().enumerate() {
                        v[4 + i] = saved["animation"][name].as_f64().unwrap_or(0.0) as f32;
                    }
                }
                v
            });
            let available = state["available"].as_bool().unwrap_or(false);
            if !available { ui.small(crate::localization::tr(state["reason"].as_str().unwrap_or("Glow editing is unavailable."))); }
            if ids.is_empty() { ui.small(crate::localization::tr("Select one or more parts in the list above.")); }
            let editing = self.cdmw_state["authoring_enabled"].as_bool().unwrap_or(false)
                && self.cdmw_state["replacement"]["comparison"].as_str().unwrap_or("edit") == "edit";
            ui.add_enabled_ui(available && !ids.is_empty() && !self.cdmw_busy() && editing, |ui| {
                let mut color = [values[0], values[1], values[2]];
                let changed = ui.horizontal(|ui| {
                    ui.label(crate::localization::tr("Glow colour"));
                    let mut picked = color;
                    let mut changed = ui.color_edit_button_rgb(&mut picked).changed();
                    if changed { color = picked; }
                    crate::cdmw_ui::numeric::menu(ui, &crate::localization::tr("RGB"), |ui| {
                        for (channel, label) in color.iter_mut().zip(["R", "G", "B"]) {
                            changed |= ui.add(crate::cdmw_ui::numeric::value(channel).range(0.0..=1.0).text(label)).changed();
                        }
                    });
                    changed
                }).inner;
                if changed { values[..3].copy_from_slice(&color); }
                else { color.copy_from_slice(&values[..3]); }
                let mut strength_pct = ((values[3].clamp(0.0, 20.0) / 20.0).sqrt() * 100.0).round() as i32;
                let strength_hover = crate::localization::tr(
                    "Perceptual glow strength (0–100%, mapped to game intensity 0–20). Subtle glow up to 0.5; HDR bloom halo above 0.5.",
                );
                ui.add(
                    crate::cdmw_ui::numeric::value(&mut values[3])
                        .range(0.0..=20.0)
                        .text(crate::localization::tr("Strength"))
                        .fixed_decimals(3),
                )
                .on_hover_text(strength_hover.clone());
                ui.horizontal(|ui| {
                    let previous_width = ui.spacing().slider_width;
                    ui.spacing_mut().slider_width = (ui.available_width() - 92.0).max(60.0);
                    ui.spacing_mut().interact_size.y = (ui.spacing().interact_size.y * 0.7).round();
                    let saved = ui.visuals().clone();
                    ui.visuals_mut().widgets.inactive.bg_fill = crate::cdmw_ui::cdmw_slider_rail(&saved);
                    ui.visuals_mut().selection.bg_fill = saved.hyperlink_color;
                    let slider = ui.add(
                        egui::Slider::new(&mut strength_pct, 0..=100)
                            .show_value(false)
                            .smart_aim(false)
                            .trailing_fill(true),
                    );
                    *ui.visuals_mut() = saved;
                    ui.spacing_mut().slider_width = previous_width;
                    if slider.changed() {
                        let pct = (strength_pct as f32) / 100.0;
                        values[3] = (20.0 * pct * pct * 1000.0).round() / 1000.0;
                    }
                    ui.label(format!("{strength_pct}% ({:.2})", values[3]));
                })
                .response
                .on_hover_text(strength_hover);
                for (i, (label, maximum)) in [("Scroll U", 10.0), ("Scroll V", 10.0),
                    ("Pulse speed", 10.0), ("Pulse floor", 1.0)].into_iter().enumerate() {
                    ui.add(crate::cdmw_ui::numeric::slider(&mut values[4 + i], 0.0..=maximum)
                        .text(crate::localization::tr(label)).fixed_decimals(3))
                        .on_hover_text(crate::localization::tr("Zero speed is static. Scroll moves the glow map only; a solid map cannot show movement. Pulse floor is capped by each pixel's glow. Preview timing is approximate."));
                }
                let mut rgb = values[8] > 0.5;
                crate::look::checkbox(ui, &mut rgb, crate::localization::tr("Use RGB glow map"))
                    .on_hover_text(crate::localization::tr("Requires the source glow map: RGB colours, alpha intensity, red reveal mask. Uses RGB strength. Reveal 0 is off; 1 shows all. Game brightness may differ."));
                values[8] = if rgb { 1.0 } else { 0.0 };
                if rgb {
                    for (index, label, minimum) in [(9, "RGB strength", 0.0), (10, "Reveal", 0.0), (11, "Reveal softness", 0.001)] {
                        ui.add(crate::cdmw_ui::numeric::slider(&mut values[index], minimum..=1.0)
                            .text(crate::localization::tr(label)).fixed_decimals(3));
                    }
                    let mut inverse = values[12] > 0.5;
                    crate::look::checkbox(ui, &mut inverse, crate::localization::tr("Invert reveal mask"));
                    values[12] = if inverse { 1.0 } else { 0.0 };
                }
                ui.horizontal_wrapped(|ui| {
                    if ui.button(crate::localization::tr("Apply glow"))
                        .on_hover_text(crate::localization::tr("Animated glow cannot share a part with translucency. Unsupported source shaders are reported when applying.")).clicked() {
                        actions.push(UiAction::CdmwCommand { command: "replacement_emission",
                            arguments: json!({"part_ids": ids, "emission": {"color": color, "intensity": values[3],
                                "animation": {"flow_u": values[4], "flow_v": values[5],
                                    "pulse_frequency": values[6], "pulse_minimum": values[7]},
                                "rgb": rgb.then(|| json!({"intensity": values[9], "reveal": values[10], "softness": values[11], "inverse": values[12] > 0.5}))}}), label: "Edit material glow" });
                    }
                    if ui.add_enabled(rows.iter().any(|row| !row["emission"].is_null()), egui::Button::new(crate::localization::tr("Restore glow"))).clicked() {
                        actions.push(UiAction::CdmwCommand { command: "replacement_emission",
                            arguments: json!({"part_ids": ids, "reset": true}), label: "Restore material glow" });
                    }
                });
            });
            ui.ctx().data_mut(|data| data.insert_temp(key, values));
        })
        .openness
            > 0.0
    }
}
