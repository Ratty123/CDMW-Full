//! The Blender Bridge panel in the Output section.
//!
//! CDMW owns the link and every check; this panel shows the state CDMW sends
//! (`HostEvent::BlenderBridge`) and turns clicks into `blender_bridge_*`
//! commands. Nothing here applies geometry: Apply asks CDMW, which applies
//! the verified return as one Undo step.

use super::*;
use egui::Button;

impl LabApplication {
    /// Keep CDMW's latest bridge state. With Fast Apply on, a newly waiting
    /// return is reviewed at once; CDMW applies it or opens the Review.
    pub(crate) fn apply_cdmw_blender_bridge_state(&mut self, state: Value) -> Option<UiAction> {
        self.cdmw_blender_bridge = state;
        let bridge = &self.cdmw_blender_bridge;
        let waiting = bridge
            .get("return_waiting")
            .and_then(|row| row.get("seq"))
            .and_then(Value::as_u64)?;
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
        let waiting = self
            .cdmw_blender_bridge
            .get("return_waiting")
            .is_some_and(|value| !value.is_null());
        let mut title = crate::localization::tr("Blender Bridge");
        if waiting {
            title.push_str(" · ");
            title.push_str(&crate::localization::tr("Return waiting"));
        }
        ui.separator();
        egui::CollapsingHeader::new(title)
            .id_salt("Blender Bridge")
            .default_open(true)
            .show(ui, |ui| self.draw_cdmw_blender_bridge_body(ui, actions));
    }

    fn draw_cdmw_blender_bridge_body(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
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
        let edit = ui
            .add_enabled(
                blocked.is_none(),
                Button::new(crate::localization::tr("Edit in Blender")).wrap(),
            )
            .on_hover_text(crate::localization::tr(
                "Open this mesh in Blender, or send it to the Blender already linked.",
            ));
        let edit = match &blocked {
            Some(reason) => edit.on_disabled_hover_text(reason.as_str()),
            None => edit,
        };
        if edit.clicked() {
            actions.push(UiAction::CdmwCommand {
                command: "blender_bridge_edit",
                arguments: json!({}),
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

    fn draw_cdmw_blender_bridge_review(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        review: &Value,
    ) {
        let token = review.get("token").and_then(Value::as_str).unwrap_or("");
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
        let pauses: Vec<&str> = review
            .get("pauses")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .collect();
        let busy = self.cdmw_busy();
        ui.horizontal_wrapped(|ui| {
            if route == "edit" && pauses.contains(&"BOTH_CHANGED") {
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
            } else if route == "edit" {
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
                if review
                    .get("live_link")
                    .and_then(Value::as_bool)
                    .unwrap_or(false)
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
            } else if ui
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
