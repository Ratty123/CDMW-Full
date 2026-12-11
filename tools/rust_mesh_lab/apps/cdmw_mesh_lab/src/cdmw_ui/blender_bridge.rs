//! The Blender Bridge panel in the Output section.
//!
//! CDMW owns the link and every check; this panel shows the state CDMW sends
//! (`HostEvent::BlenderBridge`) and turns clicks into `blender_bridge_*`
//! commands. Nothing here applies geometry: Apply asks CDMW, which applies
//! the verified return as one Undo step.

use super::*;
use egui::Button;

impl LabApplication {
    pub(super) fn cdmw_blender_bridge_has_pending_return(&self) -> bool {
        self.cdmw_blender_bridge
            .get("return_waiting")
            .is_some_and(|value| !value.is_null())
            || self
                .cdmw_blender_bridge
                .get("review")
                .is_some_and(|value| !value.is_null())
    }

    pub(super) fn cdmw_blender_bridge_output_title(&self, base_title: String) -> String {
        if self.cdmw_blender_bridge_has_pending_return() {
            format!("{base_title} · {}", crate::localization::tr("Return waiting"))
        } else {
            base_title
        }
    }

    /// Keep CDMW's latest bridge state. With Fast Apply on, a newly waiting
    /// return is reviewed at once; CDMW applies it or opens the Review.
    pub(crate) fn apply_cdmw_blender_bridge_state(&mut self, state: Value) -> Option<UiAction> {
        self.cdmw_blender_bridge = state;
        let waiting = self
            .cdmw_blender_bridge
            .get("return_waiting")
            .and_then(|row| row.get("seq"))
            .and_then(Value::as_u64);
        let review_token = self
            .cdmw_blender_bridge
            .get("review")
            .and_then(|row| row.get("token"))
            .and_then(Value::as_str);
        if waiting.is_some() || review_token.is_some() {
            let key = Some((waiting, review_token.map(str::to_owned)));
            if self.cdmw_blender_bridge_revealed_return != key {
                self.cdmw_blender_bridge_revealed_return = key;
                let context = self.egui_context.clone();
                self.open_cdmw_session_page(&context, CdmwSidebarPage::Output, CDMW_REVEAL_OUTPUT);
                context.data_mut(|data| {
                    data.insert_temp(egui::Id::new(CDMW_REVEAL_BLENDER_BRIDGE), true);
                });
            }
        } else {
            self.cdmw_blender_bridge_revealed_return = None;
        }
        let bridge = &self.cdmw_blender_bridge;
        let waiting = waiting?;
        if !state_bool(bridge, "fast_apply")
            || !bridge.get("review").is_none_or(Value::is_null)
            || self.cdmw_busy()
            || self.cdmw_blender_bridge_auto_review == Some(waiting)
        {
            return None;
        }
        self.cdmw_blender_bridge_auto_review = Some(waiting);
        Some(UiAction::CdmwCommand {
            command: "blender_bridge_review",
            arguments: json!({"fast_apply": true}),
            label: "Review Blender return",
        })
    }

    /// Visible top banner whenever Blender sent edits back, even while Output is collapsed.
    pub(super) fn draw_cdmw_blender_bridge_banner(
        &mut self,
        root_ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
    ) {
        if self.hair.active() || !self.cdmw_blender_bridge_has_pending_return() {
            return;
        }
        let bridge = self.cdmw_blender_bridge.clone();
        let review = bridge.get("review").filter(|value| !value.is_null());
        let busy = self.cdmw_busy();
        egui::Panel::top("cdmw-blender-bridge-return").show(root_ui, |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.colored_label(
                    ui.visuals().warn_fg_color,
                    RichText::new(format!(
                        "{} · {}",
                        crate::localization::tr("Blender Bridge"),
                        crate::localization::tr("Return waiting")
                    ))
                    .strong(),
                );
                ui.separator();
                if let Some(review) = review {
                    Self::draw_cdmw_blender_bridge_review_actions(ui, actions, review, busy);
                } else {
                    if ui
                        .add_enabled(
                            !busy,
                            Button::new(crate::localization::tr("Review Blender's return")),
                        )
                        .clicked()
                    {
                        actions.push(UiAction::CdmwCommand {
                            command: "blender_bridge_review",
                            arguments: json!({}),
                            label: "Review Blender return",
                        });
                    }
                    if ui
                        .add_enabled(!busy, Button::new(crate::localization::tr("Discard")))
                        .clicked()
                    {
                        actions.push(UiAction::CdmwCommand {
                            command: "blender_bridge_discard",
                            arguments: json!({}),
                            label: "Discard Blender return",
                        });
                    }
                }
            });
        });
    }

    pub(crate) fn retry_pending_blender_bridge_fast_apply(&mut self) -> Option<UiAction> {
        let state = self.cdmw_blender_bridge.clone();
        self.apply_cdmw_blender_bridge_state(state)
    }

    pub(crate) fn cdmw_blender_bridge_blocked_reason(&self) -> Option<String> {
        // A worn set edits in Blender; an Archive Refit keeps its documented stop.
        if self.cdmw_has_archive_refit() {
            return Some(crate::localization::tr(
                "Finish this refit first, then edit the result in Blender.",
            ));
        }
        if !state_bool(&self.cdmw_state, "authoring_enabled") {
            return Some(crate::localization::tr(
                "This session is read-only; choose an editable output route first",
            ));
        }
        if self.cdmw_busy() {
            return Some(crate::localization::tr(
                "Wait for the current Mesh Editor task to finish.",
            ));
        }
        None
    }

    /// Open by default in Output so Edit in Blender and Install / Update Bridge are easy to find.
    pub(super) fn draw_cdmw_blender_bridge_section(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
    ) {
        let waiting = self.cdmw_blender_bridge_has_pending_return();
        let reveal = ui
            .ctx()
            .data_mut(|data| data.remove_temp::<bool>(egui::Id::new(CDMW_REVEAL_BLENDER_BRIDGE)))
            .unwrap_or(false);
        let mut title = crate::localization::tr("Blender Bridge");
        if waiting {
            title.push_str(" · ");
            title.push_str(&crate::localization::tr("Return waiting"));
        }
        ui.separator();
        let section = egui::CollapsingHeader::new(title)
            .id_salt("Blender Bridge")
            .default_open(true)
            .open(reveal.then_some(true))
            .show(ui, |ui| self.draw_cdmw_blender_bridge_body(ui, actions));
        if reveal {
            section.header_response.scroll_to_me(Some(egui::Align::Min));
        }
    }

    fn draw_cdmw_blender_bridge_body(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        ui.add(
            egui::Label::new(
                egui::RichText::new(crate::localization::tr(
                    "Experimental: test edited meshes in game.",
                ))
                .small()
                .color(ui.visuals().warn_fg_color),
            )
            .wrap(),
        );
        let bridge = self.cdmw_blender_bridge.clone();
        let link = state_str(&bridge, "link_label").unwrap_or("Not linked");
        let sync = state_str(&bridge, "sync_label").unwrap_or("In sync");
        ui.label(format!(
            "{} · {}",
            crate::localization::tr(link),
            crate::localization::tr(sync)
        ));
        if let Some(version) = state_str(&bridge, "blender").filter(|text| !text.is_empty()) {
            ui.small(format!("Blender {version}"));
        }
        for key in ["version_note", "message"] {
            if let Some(text) = state_str(&bridge, key).filter(|text| !text.is_empty()) {
                ui.small(crate::localization::tr(text));
            }
        }
        let blocked = self.cdmw_blender_bridge_blocked_reason();
        let (pieces_arg, piece_selection_empty) = self.draw_cdmw_blender_send_options(ui);
        let edit_blocked_reason = blocked.clone().or_else(|| {
            piece_selection_empty.then(|| {
                crate::localization::tr("Select at least one piece to send to Blender.")
            })
        });
        let edit = ui
            .add_enabled(
                edit_blocked_reason.is_none(),
                Button::new(crate::localization::tr("Edit in Blender")).wrap(),
            )
            .on_hover_text(crate::localization::tr(
                "Open this mesh in Blender, or send it to the Blender already linked.",
            ));
        let edit = match &edit_blocked_reason {
            Some(reason) => edit.on_disabled_hover_text(reason.as_str()),
            None => edit,
        };
        if edit.clicked() {
            let mut arguments = json!({
                "include_textures": self.cdmw_blender_include_textures,
                "include_rig": self.cdmw_blender_include_rig,
                "include_poses": self.cdmw_blender_include_poses && self.cdmw_blender_include_rig,
                "rig_display": self.cdmw_blender_rig_display,
                "material_preview": self.cdmw_blender_material_preview && self.cdmw_blender_include_textures,
            });
            if let Some(pieces) = pieces_arg {
                arguments["pieces"] = Value::Array(pieces.into_iter().map(Value::String).collect());
            }
            actions.push(UiAction::CdmwCommand {
                command: "blender_bridge_edit",
                arguments,
                label: "Edit in Blender",
            });
        }
        if ui
            .add_enabled(
                !self.cdmw_busy(),
                Button::new(crate::localization::tr("Install / Update Bridge in Blender")).wrap(),
            )
            .on_hover_text(crate::localization::tr(
                "Installs the CDMW Bridge extension into your Blender. Nothing else in Blender changes.",
            ))
            .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "blender_bridge_install",
                arguments: json!({}),
                label: "Install Blender Bridge",
            });
        }
        let mut fast = state_bool(&bridge, "fast_apply");
        if ui
            .add_enabled(
                !self.cdmw_busy(),
                egui::Checkbox::new(&mut fast, crate::localization::tr("Fast Apply (clean edits)")),
            )
            .on_hover_text(crate::localization::tr(
                "Apply clean same-topology edits without Review. A conflict, topology change, Fit bake or heavy cloth displacement opens the Review instead.",
            ))
            .changed()
        {
            actions.push(UiAction::CdmwCommand {
                command: "blender_bridge_fast_apply",
                arguments: json!({"enabled": fast}),
                label: "Fast Apply",
            });
        }
        let review = bridge
            .get("review")
            .filter(|value| !value.is_null())
            .cloned();
        let waiting = bridge
            .get("return_waiting")
            .filter(|value| !value.is_null());
        if review.is_none()
            && waiting.is_some()
            && ui
                .add_enabled(
                    !self.cdmw_busy(),
                    Button::new(crate::localization::tr("Review Blender's return")).wrap(),
                )
                .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "blender_bridge_review",
                arguments: json!({}),
                label: "Review Blender return",
            });
        }
        if let Some(review) = review {
            self.draw_cdmw_blender_bridge_review(ui, actions, &review);
        }
        if state_bool(&bridge, "pending_cloth_drop")
            && ui
                .add_enabled(
                    !self.cdmw_busy(),
                    Button::new(crate::localization::tr("Drop old cloth binding")).wrap(),
                )
                .on_hover_text(crate::localization::tr(
                    "The replaced Parts become plain skeletal mesh until you bind cloth again in Cloth / Guides.",
                ))
                .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "blender_bridge_drop_cloth",
                arguments: json!({}),
                label: "Drop cloth binding",
            });
        }
    }

    fn draw_cdmw_blender_send_options(&mut self, ui: &mut egui::Ui) -> (Option<Vec<String>>, bool) {
        let piece_rows: Vec<(String, String, String)> = if self.cdmw_has_item_set() {
            let raw_rows: Vec<(String, String, String, String)> = self
                .cdmw_state
                .get("archive_refit_assets")
                .and_then(Value::as_array)
                .map(|rows| {
                    rows.iter()
                        .enumerate()
                        .map(|(index, row)| {
                            let piece_id = format!("piece{index}");
                            let raw_path = row
                                .get("path")
                                .and_then(Value::as_str)
                                .unwrap_or(piece_id.as_str())
                                .to_owned();
                            let stem = Path::new(&raw_path)
                                .file_stem()
                                .and_then(|stem| stem.to_str())
                                .filter(|stem| !stem.is_empty())
                                .unwrap_or(piece_id.as_str())
                                .to_owned();
                            let display_name = row
                                .get("display_name")
                                .and_then(Value::as_str)
                                .map(str::trim)
                                .filter(|text| !text.is_empty())
                                .unwrap_or("")
                                .to_owned();
                            (piece_id, stem, display_name, raw_path)
                        })
                        .collect()
                })
                .unwrap_or_default();
            let mut counts: std::collections::HashMap<String, usize> = std::collections::HashMap::new();
            for (_id, _stem, display_name, _raw_path) in &raw_rows {
                if !display_name.is_empty() {
                    *counts.entry(display_name.to_lowercase()).or_insert(0) += 1;
                }
            }
            raw_rows
                .into_iter()
                .map(|(piece_id, stem, display_name, raw_path)| {
                    let label = if display_name.is_empty() {
                        stem
                    } else if counts.get(&display_name.to_lowercase()).copied().unwrap_or(0) > 1 {
                        format!("{display_name} ({stem})")
                    } else {
                        display_name
                    };
                    (piece_id, label, raw_path)
                })
                .collect()
        } else {
            Vec::new()
        };

        let mut selected_pieces: Option<Vec<String>> = None;
        let mut selection_empty = false;

        egui::CollapsingHeader::new(crate::localization::tr("Send options"))
            .id_salt("cdmw_blender_send_options")
            .default_open(true)
            .show(ui, |ui| {
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .small_button(crate::localization::tr("Full"))
                        .on_hover_text(crate::localization::tr(
                            "Send mesh, textures, skeleton, weights, and test poses.",
                        ))
                        .clicked()
                    {
                        self.cdmw_blender_include_textures = true;
                        self.cdmw_blender_include_rig = true;
                        self.cdmw_blender_include_poses = true;
                        self.cdmw_blender_material_preview = true;
                    }
                    if ui
                        .small_button(crate::localization::tr("Mesh + textures"))
                        .on_hover_text(crate::localization::tr(
                            "Send mesh and textures only; original skeleton and weights stay in CDMW.",
                        ))
                        .clicked()
                    {
                        self.cdmw_blender_include_textures = true;
                        self.cdmw_blender_include_rig = false;
                        self.cdmw_blender_include_poses = false;
                        self.cdmw_blender_material_preview = true;
                    }
                    if ui
                        .small_button(crate::localization::tr("Mesh only"))
                        .on_hover_text(crate::localization::tr(
                            "Send geometry and UVs only; original textures, skeleton, and weights stay in CDMW.",
                        ))
                        .clicked()
                    {
                        self.cdmw_blender_include_textures = false;
                        self.cdmw_blender_include_rig = false;
                        self.cdmw_blender_include_poses = false;
                        self.cdmw_blender_material_preview = false;
                    }
                });

                ui.checkbox(
                    &mut self.cdmw_blender_include_textures,
                    crate::localization::tr("Include textures"),
                );
                ui.checkbox(
                    &mut self.cdmw_blender_include_rig,
                    crate::localization::tr("Include skeleton & weights"),
                );
                ui.add_enabled(
                    self.cdmw_blender_include_rig,
                    egui::Checkbox::new(
                        &mut self.cdmw_blender_include_poses,
                        crate::localization::tr("Include test poses"),
                    ),
                );
                ui.add_enabled(
                    self.cdmw_blender_include_textures,
                    egui::Checkbox::new(
                        &mut self.cdmw_blender_material_preview,
                        crate::localization::tr("Show textures in Blender"),
                    ),
                );

                if self.cdmw_blender_include_rig {
                    ui.horizontal_wrapped(|ui| {
                        ui.small(crate::localization::tr("Rig display:"));
                        for (mode, label) in [
                            ("stick", crate::localization::tr("Stick")),
                            ("hidden", crate::localization::tr("Hidden")),
                            ("octahedral", crate::localization::tr("Octahedral")),
                        ] {
                            if ui
                                .selectable_label(self.cdmw_blender_rig_display == mode, label)
                                .clicked()
                            {
                                self.cdmw_blender_rig_display = mode.to_owned();
                            }
                        }
                    });
                }

                if piece_rows.len() > 1 {
                    ui.separator();
                    ui.horizontal_wrapped(|ui| {
                        ui.small(crate::localization::tr("Pieces:"));
                        if ui.small_button(crate::localization::tr("All")).clicked() {
                            self.cdmw_blender_excluded_pieces.clear();
                        }
                        if ui
                            .small_button(crate::localization::tr("First only"))
                            .clicked()
                        {
                            self.cdmw_blender_excluded_pieces.clear();
                            for (piece_id, _label, _hover_path) in piece_rows.iter().skip(1) {
                                self.cdmw_blender_excluded_pieces.insert(piece_id.clone());
                            }
                        }
                    });
                    for (piece_id, label, hover_path) in &piece_rows {
                        let mut included = !self.cdmw_blender_excluded_pieces.contains(piece_id);
                        let resp = ui
                            .checkbox(&mut included, label.as_str())
                            .on_hover_text(hover_path.as_str());
                        if resp.changed() {
                            if included {
                                self.cdmw_blender_excluded_pieces.remove(piece_id);
                            } else {
                                self.cdmw_blender_excluded_pieces.insert(piece_id.clone());
                            }
                        }
                    }
                }
            });

        if piece_rows.len() > 1 {
            let kept: Vec<String> = piece_rows
                .iter()
                .filter_map(|(piece_id, _label, _hover_path)| {
                    (!self.cdmw_blender_excluded_pieces.contains(piece_id)).then(|| piece_id.clone())
                })
                .collect();
            if kept.is_empty() {
                selection_empty = true;
            } else if kept.len() < piece_rows.len() {
                selected_pieces = Some(kept);
            }
        }
        (selected_pieces, selection_empty)
    }

    fn draw_cdmw_blender_bridge_review_actions(
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        review: &Value,
        busy: bool,
    ) {
        let token = review.get("token").and_then(Value::as_str).unwrap_or("");
        let route = review
            .get("route")
            .and_then(Value::as_str)
            .unwrap_or("edit");
        let pauses: Vec<&str> = review
            .get("pauses")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .collect();
        let can_apply =
            route == "edit" || (route == "replacement" && state_bool(review, "direct_topology"));
        if can_apply && pauses.contains(&"BOTH_CHANGED") {
            if ui
                .add_enabled(
                    !busy,
                    Button::new(crate::localization::tr("Apply Blender's version")),
                )
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "blender_bridge_apply",
                    arguments: json!({"token": token, "choice": "apply_blender"}),
                    label: "Apply Blender Edit",
                });
            }
            if ui
                .add_enabled(
                    !busy,
                    Button::new(crate::localization::tr("Update Blender instead")),
                )
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "blender_bridge_update_blender",
                    arguments: json!({}),
                    label: "Update Blender",
                });
            }
        } else if can_apply {
            if ui
                .add_enabled(!busy, Button::new(crate::localization::tr("Apply")))
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "blender_bridge_apply",
                    arguments: json!({"token": token}),
                    label: "Apply Blender Edit",
                });
            }
            // Offered only while Live Link (#3) is really connected; CDMW says so.
            if route == "edit"
                && state_bool(review, "live_link")
                && ui
                    .add_enabled(
                        !busy,
                        Button::new(crate::localization::tr(
                            "Apply + Also Preview in Live Edit",
                        )),
                    )
                    .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "blender_bridge_apply",
                    arguments: json!({"token": token, "live_edit": true}),
                    label: "Apply Blender Edit",
                });
            }
        }
        if route == "replacement"
            && ui
                .add_enabled(
                    !busy,
                    Button::new(crate::localization::tr("Continue in Import Replacement")),
                )
                .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "replacement_choose",
                arguments: json!({"scope": "entire", "blender_bridge_token": token}),
                label: "Import replacement",
            });
        }
        if ui
            .add_enabled(!busy, Button::new(crate::localization::tr("Discard")))
            .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "blender_bridge_discard",
                arguments: json!({}),
                label: "Discard Blender return",
            });
        }
    }

    fn draw_cdmw_blender_bridge_review(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        review: &Value,
    ) {
        let route = review
            .get("route")
            .and_then(Value::as_str)
            .unwrap_or("edit");
        ui.strong(crate::localization::tr("Review Blender's return"));
        for part in review
            .get("parts")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            let name = part.get("name").and_then(Value::as_str).unwrap_or("");
            let count = |key: &str| part.get(key).and_then(Value::as_u64).unwrap_or(0);
            let mut line = if route == "edit" {
                crate::localization::tr(format!(
                    "{name}: {} moved, {} normals, {} UV0, {} weights",
                    count("moved"),
                    count("normals"),
                    count("uv0"),
                    count("weights")
                ))
            } else {
                crate::localization::tr(format!("{name}: {} vertices", count("vertices")))
            };
            if part.get("cloth").and_then(Value::as_bool).unwrap_or(false) {
                line.push_str(" · ");
                line.push_str(&crate::localization::tr("cloth"));
            }
            ui.label(line);
        }
        for warning in review
            .get("warnings")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            if let Some(text) = warning.get("text").and_then(Value::as_str) {
                ui.colored_label(ui.visuals().warn_fg_color, crate::localization::tr(text));
            }
        }
        let busy = self.cdmw_busy();
        ui.horizontal_wrapped(|ui| {
            Self::draw_cdmw_blender_bridge_review_actions(ui, actions, review, busy);
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fast_apply_retries_after_cdmw_busy_clears() {
        let root = tempfile::tempdir().expect("temp dir");
        let document = cdmw_formats::decode_mesh(
            &cdmw_formats::synthetic::triangle_pam("body_base.dds"),
            cdmw_formats::MeshFormat::Pam,
        )
        .expect("triangle");
        let bridge =
            crate::cdmw_session::CdmwBridge::for_test(root.path().to_path_buf(), "b", 1, 0);
        let mut app = crate::LabApplication::new_cdmw(bridge, document, None).expect("app");
        let state = json!({
            "fast_apply": true,
            "return_waiting": {"seq": 1},
            "review": null,
        });
        assert!(app.apply_cdmw_blender_bridge_state(state.clone()).is_some());
        // Simulate cdmw_busy returning true earlier (reset auto_review and retry once clear).
        app.cdmw_blender_bridge_auto_review = None;
        let retried = app.retry_pending_blender_bridge_fast_apply();
        assert!(matches!(
            retried,
            Some(UiAction::CdmwCommand {
                command: "blender_bridge_review",
                ..
            })
        ));
    }
}
