//! Morph & Refit's port, body-jiggle transfer, body-hiding and batch controls.
//!
//! CDMW owns every setting (`state["morph_refit_extensions"]`) and the batch
//! queue (`HostEvent::RefitBatch`); this panel edits copies and sends
//! `refit_port_outfit`, `refit_jiggle_transfer`, `refit_body_hiding` and
//! `refit_batch` commands. Cross-Body Port and Add outfit open CDMW's own
//! windows. The jiggle transfer's live preview is drawn by the Jiggle page's
//! Show jiggle regions and Jiggle motion preview.

use super::*;

/// The settings being edited before Apply; refreshed when CDMW's record changes.
#[derive(Clone, Debug)]
pub(crate) struct RefitExtensionEdits {
    pub strength_percent: f64,
    pub max_distance_mm: f64,
    pub region: String,
    pub selected_parts: Vec<String>,
    pub exclude_rigid: bool,
    pub blend_weights: bool,
    hydrated: Value,
    pub custom_rule: bool,
    pub add_receivers: String,
    pub remove_receivers: String,
    hiding_hydrated: Value,
    pub batch_bundle: bool,
    pub batch_bundle_name: String,
}

impl Default for RefitExtensionEdits {
    fn default() -> Self {
        Self {
            strength_percent: 100.0,
            max_distance_mm: 30.0,
            region: "all".to_owned(),
            selected_parts: Vec::new(),
            exclude_rigid: true,
            blend_weights: true,
            hydrated: Value::Null,
            custom_rule: false,
            add_receivers: String::new(),
            remove_receivers: String::new(),
            hiding_hydrated: Value::Null,
            batch_bundle: false,
            batch_bundle_name: "Refit outfits".to_owned(),
        }
    }
}

const JIGGLE_REGIONS: [(&str, &str); 4] = [
    ("all", "All"),
    ("upper", "Upper body"),
    ("lower", "Lower body"),
    ("selected", "Selected parts"),
];

const COMMON_HIDING_LAYERS: [&str; 7] = [
    "Nude",
    "Underwear",
    "Upperbody",
    "Lowerbody",
    "Foot",
    "Hand",
    "Hair",
];

fn toggle_layer_name(csv: &mut String, name: &str, present: bool) {
    let mut list = receiver_list(csv);
    list.retain(|entry| !entry.eq_ignore_ascii_case(name));
    if present {
        list.push(name.to_owned());
    }
    *csv = list.join(", ");
}

fn receiver_list(text: &str) -> Vec<String> {
    let mut names = Vec::new();
    for name in text
        .split([',', ' '])
        .map(str::trim)
        .filter(|n| !n.is_empty())
    {
        if !names.iter().any(|known: &String| known == name) {
            names.push(name.to_owned());
        }
    }
    names
}

impl RefitExtensionEdits {
    fn hydrate(&mut self, settings: &Value) {
        if *settings == self.hydrated {
            return;
        }
        self.hydrated = settings.clone();
        if settings.is_null() {
            return;
        }
        self.strength_percent = settings["strength"].as_f64().unwrap_or(1.0) * 100.0;
        self.max_distance_mm = settings["max_distance"].as_f64().unwrap_or(0.03) * 1000.0;
        self.region = settings["region"].as_str().unwrap_or("all").to_owned();
        self.selected_parts = settings["selected_parts"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .map(str::to_owned)
            .collect();
        self.exclude_rigid = settings["exclude_rigid"].as_bool().unwrap_or(true);
        self.blend_weights = settings["blend_bone_weights"].as_bool().unwrap_or(true);
    }

    fn hydrate_hiding(&mut self, choice: &Value) {
        if *choice == self.hiding_hydrated {
            return;
        }
        self.hiding_hydrated = choice.clone();
        self.custom_rule = choice["custom"].as_bool().unwrap_or(false);
        let join = |key: &str| {
            choice[key]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
                .join(", ")
        };
        self.add_receivers = join("add");
        self.remove_receivers = join("remove");
    }

    /// The `JiggleTransferSettings` record CDMW validates (strength 0-1, distance in metres).
    pub(crate) fn jiggle_settings(&self) -> Value {
        json!({
            "strength": (self.strength_percent / 100.0).clamp(0.0, 1.0),
            "max_distance": (self.max_distance_mm / 1000.0).clamp(0.001, 0.5),
            "region": self.region,
            "selected_parts": if self.region == "selected" { self.selected_parts.clone() } else { Vec::new() },
            "exclude_rigid": self.exclude_rigid,
            "blend_bone_weights": self.blend_weights,
        })
    }
}

impl LabApplication {
    /// The Fit tab's "Port & build options": collapsed until the user opens it.
    pub(super) fn draw_cdmw_refit_extensions(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
    ) {
        let state = self.cdmw_state["morph_refit_extensions"].clone();
        if state.is_null() {
            return;
        }
        crate::cdmw_ui::CdmwSection::new(crate::localization::tr("Port & build options (Experimental)"))
            .id_salt("cdmw-refit-extensions")
            .default_open(false)
            .show(ui, |ui| {
                if !state_bool(&state, "available") {
                    ui.weak(crate::localization::tr(
                        state_str(&state, "reason").unwrap_or("Load a body and bind garments first."),
                    ));
                    return;
                }
                ui.small(crate::localization::tr(
                    "Optional step-by-step build adjustments used by Build Mod, drafts, and Batch Queue. Verified in the editor only; test the exported mod in game.",
                ));
                self.draw_cdmw_refit_port(ui, actions, &state["cross_body"]);
                ui.separator();
                self.draw_cdmw_refit_jiggle_transfer(ui, actions, &state["jiggle_transfer"]);
                ui.separator();
                self.draw_cdmw_refit_body_hiding(ui, actions, &state["body_hiding"]);
                ui.separator();
                self.draw_cdmw_refit_batch(ui, actions, &state["batch"]);
            });
    }

    fn draw_cdmw_refit_port(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        port: &Value,
    ) {
        ui.strong(crate::localization::tr("Cross-Body Port"));
        ui.small(crate::localization::tr(
            "Step 1 (only needed across different character rigs): maps bones and proportions when fitting an outfit onto a different body.",
        ));
        let detected = &port["detected"];
        let busy = self.cdmw_busy();
        if !port["settings"].is_null() {
            ui.label(crate::localization::tr(format!(
                "Porting {}",
                state_str(port, "label").unwrap_or("")
            )));
            let mut strict = port["settings"]["strict_palette"].as_bool().unwrap_or(true);
            if ui
                .add_enabled(!busy, crate::look::tick(&mut strict,
                    crate::localization::tr("Refuse bones the body's skeleton lacks (recommended)")))
                .on_hover_text(crate::localization::tr(
                    "When off, unused extra bones from the original outfit stay in the exported mesh instead of being blocked. Untested in game; the export log lists kept bones.",
                ))
                .changed()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "refit_port_outfit",
                    arguments: json!({"action": "strict", "strict": strict}),
                    label: "Port palette check",
                });
            }
        } else if !detected.is_null() {
            ui.weak(crate::localization::tr(format!(
                "This outfit is made for {}; the body is {}.",
                state_str(detected, "source_label").unwrap_or(""),
                state_str(detected, "target_label").unwrap_or("")
            )));
        } else {
            ui.weak(crate::localization::tr(
                "Same skeleton as the body — no cross-body port needed.",
            ));
        }
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(!detected.is_null() && !busy,
                    Button::new(crate::localization::tr("Cross-Body Port…")))
                .on_hover_text(crate::localization::tr(
                    "Compare the two skeletons and choose how the outfit's weights move to the body's rig.",
                ))
                .on_disabled_hover_text(crate::localization::tr(
                    "The body and the outfit use the same rig; no port is needed.",
                ))
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "refit_port_outfit",
                    arguments: json!({"action": "choose"}),
                    label: "Cross-Body Port",
                });
            }
            if !port["settings"].is_null()
                && ui
                    .add_enabled(!busy, Button::new(crate::localization::tr("Pose-test in Rig")))
                    .on_hover_text(crate::localization::tr(
                        "Open Rig & Weights to bend the ported outfit with the built-in test poses, and fix weights there.",
                    ))
                    .clicked()
            {
                actions.push(UiAction::OpenRigPoseTest);
            }
            if !port["settings"].is_null()
                && ui.add_enabled(!busy, Button::new(crate::localization::tr("Stop porting"))).clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "refit_port_outfit",
                    arguments: json!({"action": "clear"}),
                    label: "Stop porting",
                });
            }
        });
    }

    fn draw_cdmw_refit_jiggle_transfer(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        jiggle: &Value,
    ) {
        ui.strong(crate::localization::tr(
            "Transfer body jiggle (Experimental)",
        ));
        ui.small(crate::localization::tr(
            "Step 2 (optional): copies skin softness/bounce onto tight clothing near the body, while leaving loose cloaks intact.",
        ));
        self.cdmw_refit_extensions.hydrate(&jiggle["settings"]);
        let busy = self.cdmw_busy();
        let edits = &mut self.cdmw_refit_extensions;
        ui.add(
            crate::cdmw_ui::numeric::slider(&mut edits.strength_percent, 0.0..=100.0)
                .text(crate::localization::tr("Strength %")),
        )
        .on_hover_text(crate::localization::tr(
            "How far the outfit's jiggle moves towards the body's where it lies on the skin.",
        ));
        ui.add(crate::cdmw_ui::numeric::slider(&mut edits.max_distance_mm, 1.0..=500.0)
            .text(crate::localization::tr("Max surface distance (mm)")))
            .on_hover_text(crate::localization::tr(
                "Cloth farther from the body than this keeps its own jiggle, so loose cloaks, straps and pauldrons stay clean.",
            ));
        let region_label = crate::localization::tr("Region");
        let label = ui.label(&region_label);
        let current = JIGGLE_REGIONS
            .iter()
            .find(|(key, _)| *key == edits.region)
            .map_or("All", |(_, label)| *label);
        crate::look::DropDown::new("refit-jiggle-region")
            .selected_text(crate::localization::tr(current))
            .show_ui(ui, |ui| {
                for (key, label) in JIGGLE_REGIONS {
                    if ui
                        .selectable_label(edits.region == key, crate::localization::tr(label))
                        .clicked()
                    {
                        edits.region = key.to_owned();
                    }
                }
            })
            .response
            .labelled_by(label.id);
        if edits.region == "selected" {
            for name in jiggle["part_names"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
            {
                let mut chosen = edits.selected_parts.iter().any(|part| part == name);
                if crate::look::checkbox(ui, &mut chosen, name).changed() {
                    edits.selected_parts.retain(|part| part != name);
                    if chosen {
                        edits.selected_parts.push(name.to_owned());
                    }
                }
            }
        }
        crate::look::checkbox(ui, &mut edits.exclude_rigid,
            crate::localization::tr("Leave Rigid component pieces unchanged"),
        );
        crate::look::checkbox(ui, &mut edits.blend_weights, crate::localization::tr("Blend jiggle-bone weights"))
            .on_hover_text(crate::localization::tr(
                "Where the outfit's bone palette already has the body's jiggle bones. The preview shows jiggle values only.",
            ));
        let settings = edits.jiggle_settings();
        let ready = !busy && (edits.region != "selected" || !edits.selected_parts.is_empty());
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(
                    ready,
                    Button::new(crate::localization::tr("Apply jiggle transfer")),
                )
                .on_disabled_hover_text(crate::localization::tr(
                    "Choose at least one Part for Selected parts.",
                ))
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "refit_jiggle_transfer",
                    arguments: json!({"action": "apply", "settings": settings}),
                    label: "Transfer body jiggle",
                });
            }
            for (action, text, enabled) in [
                ("undo", "Undo", state_bool(jiggle, "can_undo")),
                ("redo", "Redo", state_bool(jiggle, "can_redo")),
                (
                    "restore",
                    "Restore original jiggle",
                    !jiggle["settings"].is_null(),
                ),
                (
                    "preview",
                    "Refresh preview",
                    !jiggle["settings"].is_null() && state_bool(jiggle, "stale"),
                ),
            ] {
                if ui
                    .add_enabled(enabled && !busy, Button::new(crate::localization::tr(text)))
                    .clicked()
                {
                    actions.push(UiAction::CdmwCommand {
                        command: "refit_jiggle_transfer",
                        arguments: json!({"action": action}),
                        label: "Transfer body jiggle",
                    });
                }
            }
        });
        if let Some(error) = state_str(jiggle, "error").filter(|text| !text.is_empty()) {
            ui.colored_label(
                cdmw_readable(ui, REFIT_ARMOR_COLOUR),
                crate::localization::tr(error),
            );
        } else if let Some(summary) = state_str(jiggle, "summary").filter(|text| !text.is_empty()) {
            ui.small(crate::localization::tr(summary));
        }
        for note in jiggle["notes"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
        {
            ui.small(crate::localization::tr(note));
        }
        if !jiggle["settings"].is_null() {
            ui.small(crate::localization::tr(
                "Jiggle > Show jiggle regions and Jiggle motion preview show the transferred values. Editor preview only; test in game.",
            ));
        }
    }

    fn draw_cdmw_refit_body_hiding(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        hiding: &Value,
    ) {
        ui.strong(crate::localization::tr("Body hiding"));
        ui.small(crate::localization::tr(
            "Step 3 (optional): controls which underlying body or underwear parts the game hides while this outfit is worn.",
        ));
        let choice = &hiding["choice"];
        self.cdmw_refit_extensions.hydrate_hiding(choice);
        let busy = self.cdmw_busy();
        let chosen_tag = choice["tag"].as_str().unwrap_or("");
        let Some(groups) = hiding["tags"].as_array() else {
            if ui
                .add_enabled(!busy, Button::new(crate::localization::tr("Load shipped shrink tags")))
                .on_hover_text(crate::localization::tr(
                    "Load the game's built-in body-hiding presets. Picking one edits only this outfit's item data, so it never conflicts with other mods.",
                ))
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "refit_body_hiding",
                    arguments: json!({"action": "load_tags"}),
                    label: "Load shrink tags",
                });
            }
            if !chosen_tag.is_empty() {
                ui.label(crate::localization::tr(format!("Shrink tag: {chosen_tag}")));
            }
            if let Some(error) = state_str(hiding, "tags_error").filter(|text| !text.is_empty()) {
                ui.colored_label(
                    cdmw_readable(ui, REFIT_ARMOR_COLOUR),
                    crate::localization::tr(error),
                );
            }
            return;
        };
        let label = ui.label(crate::localization::tr("Shrink tag"));
        let mut picked: Option<String> = None;
        crate::look::DropDown::new("refit-shrink-tag")
            .width(ui.available_width())
            .truncate()
            .selected_text(if chosen_tag.is_empty() {
                crate::localization::tr("Unchanged (the outfit's own tag)")
            } else {
                chosen_tag.to_owned()
            })
            .show_ui(ui, |ui| {
                for group in groups {
                    ui.weak(crate::localization::tr(
                        state_str(group, "group").unwrap_or(""),
                    ));
                    for row in group["tags"].as_array().into_iter().flatten() {
                        let tag = state_str(row, "tag").unwrap_or("");
                        let hides = row["hides"]
                            .as_array()
                            .into_iter()
                            .flatten()
                            .filter_map(Value::as_str)
                            .collect::<Vec<_>>()
                            .join(", ");
                        if ui
                            .selectable_label(tag == chosen_tag, tag)
                            .on_hover_text(crate::localization::tr(format!("Hides: {hides}")))
                            .clicked()
                        {
                            picked = Some(tag.to_owned());
                        }
                    }
                }
            })
            .response
            .labelled_by(label.id);
        if let Some(tag) = picked.filter(|tag| tag != chosen_tag) {
            actions.push(UiAction::CdmwCommand {
                command: "refit_body_hiding",
                arguments: json!({"action": "set", "choice": {"tag": tag}}),
                label: "Body hiding",
            });
        }
        if let Some(row) = groups
            .iter()
            .flat_map(|group| group["tags"].as_array().into_iter().flatten())
            .find(|row| row["tag"].as_str() == Some(chosen_tag))
        {
            let hides = row["hides"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
                .join(", ");
            ui.small(crate::localization::tr(format!("Hides: {hides}")));
        }
        let edits = &mut self.cdmw_refit_extensions;
        ui.add_enabled(
            !chosen_tag.is_empty(),
            crate::look::tick(
                &mut edits.custom_rule,
                crate::localization::tr("Custom rule (Advanced)"),
            ),
        );
        if edits.custom_rule && !chosen_tag.is_empty() {
            ui.colored_label(
                cdmw_readable(ui, REFIT_ARMOR_COLOUR),
                crate::localization::tr(state_str(hiding, "conflict_warning").unwrap_or("")),
            );
            ui.weak(crate::localization::tr(
                "Quick layer toggles (or edit names directly):",
            ));
            ui.small(crate::localization::tr("Also hide layers:"));
            ui.horizontal_wrapped(|ui| {
                let current_add = receiver_list(&edits.add_receivers);
                for layer in COMMON_HIDING_LAYERS {
                    let mut checked = current_add
                        .iter()
                        .any(|item| item.eq_ignore_ascii_case(layer));
                    if crate::look::checkbox(ui, &mut checked, layer).changed() {
                        toggle_layer_name(&mut edits.add_receivers, layer, checked);
                    }
                }
            });
            ui.horizontal(|ui| {
                ui.label(crate::localization::tr("Also hide"));
                crate::look::text_box(ui, &mut edits.add_receivers);
            });
            ui.small(crate::localization::tr("Stop hiding layers:"));
            ui.horizontal_wrapped(|ui| {
                let current_remove = receiver_list(&edits.remove_receivers);
                for layer in COMMON_HIDING_LAYERS {
                    let mut checked = current_remove
                        .iter()
                        .any(|item| item.eq_ignore_ascii_case(layer));
                    if crate::look::checkbox(ui, &mut checked, layer).changed() {
                        toggle_layer_name(&mut edits.remove_receivers, layer, checked);
                    }
                }
            });
            ui.horizontal(|ui| {
                ui.label(crate::localization::tr("Stop hiding"));
                crate::look::text_box(ui, &mut edits.remove_receivers);
            });
            let add = receiver_list(&edits.add_receivers);
            let remove = receiver_list(&edits.remove_receivers);
            if ui
                .add_enabled(
                    !busy && (!add.is_empty() || !remove.is_empty()),
                    Button::new(crate::localization::tr("Use custom rule")),
                )
                .on_disabled_hover_text(crate::localization::tr(
                    "Tick or name a layer to add or remove, such as Nude or Upperbody.",
                ))
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "refit_body_hiding",
                    arguments: json!({"action": "set", "choice": {
                        "tag": chosen_tag, "custom": true, "add": add, "remove": remove}}),
                    label: "Body hiding",
                });
            }
        } else if state_bool(choice, "custom")
            && !chosen_tag.is_empty()
            && ui
                .add_enabled(
                    !busy,
                    Button::new(crate::localization::tr("Use the shipped tag only")),
                )
                .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "refit_body_hiding",
                arguments: json!({"action": "set", "choice": {"tag": chosen_tag}}),
                label: "Body hiding",
            });
        }
        if !choice.is_null()
            && ui
                .add_enabled(
                    !busy,
                    Button::new(crate::localization::tr("Clear body hiding")),
                )
                .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "refit_body_hiding",
                arguments: json!({"action": "clear"}),
                label: "Body hiding",
            });
        }
    }

    fn draw_cdmw_refit_batch(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        batch: &Value,
    ) {
        let queue = self.cdmw_refit_batch.clone();
        let running = state_bool(&queue, "busy");
        let outfits = batch["outfits"].as_array().cloned().unwrap_or_default();
        let mut title = crate::localization::tr("Batch Queue");
        if running {
            title.push_str(" · ");
            title.push_str(&crate::localization::tr("Running"));
        } else if !outfits.is_empty() {
            title.push_str(&format!(" ({})", outfits.len()));
        }
        let ext = self.cdmw_state["morph_refit_extensions"].clone();
        let mut active_parts: Vec<String> = Vec::new();
        if !ext["cross_body"]["settings"].is_null() {
            active_parts.push(crate::localization::tr("Cross-Body Port ON"));
        }
        if !ext["jiggle_transfer"]["settings"].is_null() {
            active_parts.push(crate::localization::tr("Jiggle Transfer ON"));
        }
        if let Some(tag) = ext["body_hiding"]["choice"]["tag"]
            .as_str()
            .filter(|s| !s.is_empty())
        {
            active_parts.push(format!("{}: {tag}", crate::localization::tr("Body hiding")));
        }
        let recipe_summary = if active_parts.is_empty() {
            crate::localization::tr(
                "Active recipe: Standard refit (no extra port, jiggle, or hiding overrides)",
            )
        } else {
            format!(
                "{}: {}",
                crate::localization::tr("Active recipe"),
                active_parts.join(" · ")
            )
        };
        crate::cdmw_ui::CdmwSection::new(title)
            .id_salt("cdmw-refit-batch")
            .default_open(false)
            .show(ui, |ui| {
                ui.small(crate::localization::tr(
                    "Fit multiple outfits to this body using the settings above. Each outfit is verified and built as its own mod; nothing is written to the game.",
                ));
                ui.weak(recipe_summary);
                let busy = self.cdmw_busy();
                for (index, outfit) in outfits.iter().enumerate() {
                    let path = outfit.as_str().unwrap_or("");
                    ui.horizontal(|ui| {
                        ui.label(path.rsplit('/').next().unwrap_or(path)).on_hover_text(path);
                        if ui.add_enabled(!busy, Button::new(crate::localization::tr("Remove"))).clicked() {
                            actions.push(UiAction::CdmwCommand {
                                command: "refit_batch",
                                arguments: json!({"action": "remove", "index": index}),
                                label: "Batch Queue",
                            });
                        }
                    });
                }
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .add_enabled(!busy, Button::new(crate::localization::tr("Add outfit…")))
                        .on_hover_text(crate::localization::tr("Choose an outfit PAC from the game archives."))
                        .clicked()
                    {
                        actions.push(UiAction::CdmwCommand {
                            command: "refit_batch",
                            arguments: json!({"action": "add_outfit"}),
                            label: "Batch Queue",
                        });
                    }
                    if !outfits.is_empty()
                        && ui.add_enabled(!busy, Button::new(crate::localization::tr("Clear list"))).clicked()
                    {
                        actions.push(UiAction::CdmwCommand {
                            command: "refit_batch",
                            arguments: json!({"action": "clear"}),
                            label: "Batch Queue",
                        });
                    }
                });
                let edits = &mut self.cdmw_refit_extensions;
                crate::look::checkbox(ui, &mut edits.batch_bundle, crate::localization::tr("Bundle into one DMM pack"))
                    .on_hover_text(crate::localization::tr("CDMW asks for the folder when the batch starts."));
                if edits.batch_bundle {
                    ui.horizontal(|ui| {
                        ui.label(crate::localization::tr("Pack name"));
                        crate::look::text_box(ui, &mut edits.batch_bundle_name);
                    });
                }
                let arguments = json!({
                    "action": "start", "bundle": edits.batch_bundle, "bundle_name": edits.batch_bundle_name,
                    "reference_body": self.cdmw_refit_use_reference_body,
                    "body_weights": self.cdmw_refit_use_body_weights,
                });
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .add_enabled(!busy && !running && !outfits.is_empty(),
                            Button::new(crate::localization::tr("Start batch")))
                        .on_disabled_hover_text(crate::localization::tr(if running {
                            "A batch is already running."
                        } else {
                            "Add outfits to the batch first."
                        }))
                        .clicked()
                    {
                        actions.push(UiAction::CdmwCommand {
                            command: "refit_batch",
                            arguments: arguments.clone(),
                            label: "Batch Queue",
                        });
                    }
                    if running
                        && ui.add_enabled(!busy, Button::new(crate::localization::tr("Cancel batch"))).clicked()
                    {
                        actions.push(UiAction::CdmwCommand {
                            command: "refit_batch",
                            arguments: json!({"action": "cancel"}),
                            label: "Batch Queue",
                        });
                    }
                });
                if let Some(progress) = queue["progress"].as_object() {
                    for message in progress.values().filter_map(Value::as_str) {
                        ui.horizontal(|ui| {
                            ui.add(Spinner::new());
                            ui.small(crate::localization::tr(message));
                        });
                    }
                }
                let flagged = queue["report"]["flagged"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(Value::as_str)
                    .map(str::to_owned)
                    .collect::<Vec<_>>();
                for row in queue["finished"].as_array().into_iter().flatten() {
                    let outfit = state_str(row, "outfit").unwrap_or("");
                    let name = outfit.rsplit('/').next().unwrap_or(outfit);
                    let status = state_str(row, "label").unwrap_or("");
                    ui.horizontal_wrapped(|ui| {
                        let colour = match state_str(row, "status") {
                            Some("pass") => REFIT_READY_COLOUR,
                            Some("pass_with_warnings") => REFIT_ARMOR_COLOUR,
                            _ => Color32::from_rgb(245, 105, 105),
                        };
                        ui.colored_label(cdmw_readable(ui, colour), format!("{name}: {}", crate::localization::tr(status)))
                            .on_hover_text(state_str(row, "reason").unwrap_or(""));
                        if flagged.iter().any(|path| path == outfit)
                            && ui
                                .add_enabled(!busy, Button::new(crate::localization::tr("Show in Browse")))
                                .on_hover_text(crate::localization::tr(
                                    "Select this outfit in Browse Archives, so it opens in the Mesh Editor once this edit is finished.",
                                ))
                                .clicked()
                        {
                            actions.push(UiAction::CdmwCommand {
                                command: "refit_batch",
                                arguments: json!({"action": "show_flagged", "outfit": outfit}),
                                label: "Batch Queue",
                            });
                        }
                    });
                }
                for key in ["message", "failure"] {
                    if let Some(text) = state_str(&queue, key).filter(|text| !text.is_empty()) {
                        ui.small(crate::localization::tr(text));
                    }
                }
                if let Some(bundle) = queue["report"]["bundle_path"].as_str().filter(|text| !text.is_empty()) {
                    ui.small(crate::localization::tr(format!("DMM pack: {bundle}")));
                }
            });
    }
}
