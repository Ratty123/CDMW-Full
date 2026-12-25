//! The right-hand panel: the Parts list, always visible, with Material,
//! Vertex, Layers, History and Paint as tabs below it. A waiting replacement
//! adds an Import tab, so its part mapping sits under the parts it names, and a
//! character's body or face adds a Tattoos tab.

use super::*;
use egui::{Button, ScrollArea};

/// The divider between the Parts list and the tabs.
pub(crate) const CDMW_PARTS_SPLIT: &str = "cdmw_parts_split";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum CdmwInspectorTab {
    Hair,
    Import,
    Material,
    Vertex,
    Layers,
    History,
    Paint,
    Tattoos,
}

impl CdmwInspectorTab {
    const ALL: [Self; 8] = [
        Self::Hair,
        Self::Import,
        Self::Material,
        Self::Vertex,
        Self::Layers,
        Self::History,
        Self::Paint,
        Self::Tattoos,
    ];

    const fn label(self) -> &'static str {
        match self {
            Self::Hair => "Hair",
            Self::Import => "Import",
            Self::Material => "Material",
            Self::Vertex => "Vertex",
            Self::Layers => "Layers",
            Self::History => "History",
            Self::Paint => "Paint",
            Self::Tattoos => "Tattoos",
        }
    }

    /// The full name of what the tab holds, where its label is a short form.
    const fn full_name(self) -> Option<&'static str> {
        match self {
            Self::Hair => Some("Hair Tools (Experimental)"),
            Self::Import => Some("Import replacement"),
            Self::Material => None,
            Self::Vertex => Some("Vertex Parameters"),
            Self::Layers => Some("Geometry Layers"),
            Self::History => Some("Action History"),
            Self::Paint => Some("3D PBR Paint (experimental)"),
            Self::Tattoos => Some("Tattoos (experimental)"),
        }
    }

    pub(crate) fn button_id(self) -> egui::Id {
        egui::Id::new(("cdmw-inspector-tab-button", self.label()))
    }
}

fn tab_id() -> egui::Id {
    egui::Id::new("cdmw-inspector-tab")
}

fn islands_id() -> egui::Id {
    egui::Id::new("cdmw-parts-show-islands")
}

/// The height the Parts list needed the last time it was drawn.
fn parts_needed_id() -> egui::Id {
    egui::Id::new("cdmw-parts-needed-height")
}

/// Shows a tab under the Parts list, expanding the Inspector when it is collapsed.
pub(crate) fn open_cdmw_inspector_tab(context: &egui::Context, tab: CdmwInspectorTab) {
    context.data_mut(|data| data.insert_temp(tab_id(), tab));
    set_cdmw_sidebar_expanded(context, CDMW_INSPECTOR_SIDEBAR, true);
}

/// Shows the Parts list, not the Mesh islands one.
pub(crate) fn show_cdmw_parts_list(context: &egui::Context) {
    context.data_mut(|data| data.insert_temp(islands_id(), false));
    set_cdmw_sidebar_expanded(context, CDMW_INSPECTOR_SIDEBAR, true);
}

#[cfg(test)]
pub(crate) fn show_cdmw_islands_list(context: &egui::Context) -> bool {
    context
        .data(|data| data.get_temp(islands_id()))
        .unwrap_or(false)
}

impl LabApplication {
    fn cdmw_hair_controls_available(&self) -> bool {
        state_bool(&self.cdmw_state["hair"], "available") || self.hair.state.is_some()
    }

    fn cdmw_replacement_pending(&self) -> bool {
        self.cdmw_state["replacement"].get("pending").is_some()
    }

    fn cdmw_inspector_tab_available(&self, tab: CdmwInspectorTab) -> bool {
        match tab {
            CdmwInspectorTab::Hair => self.cdmw_hair_controls_available(),
            CdmwInspectorTab::Import => self.cdmw_replacement_pending(),
            CdmwInspectorTab::Tattoos => self.cdmw_tattoo.fits_this_mesh(),
            _ => true,
        }
    }

    fn cdmw_inspector_tab(&self) -> CdmwInspectorTab {
        self.egui_context
            .data(|data| data.get_temp::<CdmwInspectorTab>(tab_id()))
            .filter(|tab| self.cdmw_inspector_tab_available(*tab))
            .unwrap_or(if self.cdmw_hair_controls_available() {
                CdmwInspectorTab::Hair
            } else {
                CdmwInspectorTab::Material
            })
    }

    /// Whether this tab's contents are on screen.
    pub(super) fn cdmw_inspector_shows(&self, tab: CdmwInspectorTab) -> bool {
        !self.hair.active()
            && cdmw_sidebar_visible(&self.egui_context, CDMW_INSPECTOR_SIDEBAR)
            && self.cdmw_inspector_tab() == tab
    }

    pub(super) fn draw_cdmw_right_panels(
        &mut self,
        root_ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
    ) {
        let busy = self.cdmw_show_busy_controls();
        // Reads once whether this mesh takes tattoos, which decides if the tab is there.
        self.cdmw_tattoo_layout();
        let columns = cdmw_list_columns(root_ui, "Physics");
        let min_width =
            (columns[1..].iter().sum::<f32>() + root_ui.spacing().item_spacing.x * 3.0 + 140.0)
                .max(260.0)
                .min((root_ui.available_width() - 120.0).max(260.0))
                .max(self.cdmw_inspector_compact_width(root_ui));
        egui::Panel::right("cdmw_right_panels")
            .default_size(360.0_f32.max(min_width))
            .min_size(min_width)
            .max_size(640.0_f32.max(min_width))
            .resizable(true)
            .show_separator_line(false)
            .frame(look::bare_panel(
                root_ui,
                egui::Margin::symmetric(look::GAP as i8, 0),
            ))
            .show(root_ui, |ui| {
                // Keep the scrollbar out of the inspector controls' hitboxes.
                cdmw_keep_scroll_bars(ui);
                if self.hair.active() {
                    self.draw_cdmw_hair_inspector(ui, actions, busy);
                    return;
                }
                let (list, room) = Self::draw_cdmw_parts_split(ui);
                // The divider sets the height; the contents fill it and must not
                // push the divider down.
                let mut area = ui.new_child(egui::UiBuilder::new().max_rect(list));
                area.set_clip_rect(list.expand2(egui::vec2(4.0, 0.0)).intersect(ui.clip_rect()));
                self.draw_cdmw_parts_area(&mut area, actions, busy, room);
                ui.advance_cursor_after_rect(list);
                ui.add_space(look::GAP - ui.spacing().item_spacing.y);
                self.draw_cdmw_inspector_tabs(ui, actions, busy);
            });
    }

    /// Draws the divider under the Parts list. Gives the list's place above it, and the
    /// height its share of the panel would let it have.
    fn draw_cdmw_parts_split(ui: &mut egui::Ui) -> (egui::Rect, f32) {
        const GAP: f32 = look::GAP;
        let whole = ui.available_rect_before_wrap();
        let row = ui.spacing().interact_size.y;
        // Both halves keep some rows, whatever the window's height.
        let least = (row * 6.0).min(whole.height() * 0.5);
        let most = (whole.height() - row * 5.0).max(least);
        let share = (whole.height() * crate::cdmw_layout::parts_share(ui.ctx()))
            .clamp(least, most)
            .round();
        // A few parts take no more than they fill: the tabs below get the rest.
        let height = ui
            .data(|data| data.get_temp::<f32>(parts_needed_id()))
            .map_or(share, |needed| share.min(needed + GAP));
        let mut list = whole;
        list.set_height(height);
        let grab = ui.style().interaction.resize_grab_radius_side;
        let handle = ui
            .interact(
                egui::Rect::from_x_y_ranges(
                    whole.x_range(),
                    egui::Rangef::point(list.bottom() - GAP * 0.5).expand(grab),
                ),
                egui::Id::new(CDMW_PARTS_SPLIT),
                egui::Sense::drag(),
            )
            .on_hover_and_drag_cursor(egui::CursorIcon::ResizeVertical);
        if handle.dragged()
            && let Some(pointer) = handle.interact_pointer_pos()
        {
            let height = (pointer.y - whole.top() + GAP * 0.5).clamp(least, most);
            crate::cdmw_layout::set_parts_share(ui.ctx(), height / whole.height().max(1.0));
            ui.ctx().request_repaint();
        }
        // The gap between the two parts is the handle; it shows itself when it is used.
        if handle.dragged() || handle.hovered() {
            let line = ui.visuals().widgets.hovered.bg_stroke;
            ui.painter()
                .hline(whole.x_range(), list.bottom() - GAP * 0.5, line);
        }
        list.max.y -= GAP;
        (list, share - GAP)
    }

    /// Remembers how tall the list has to be for the next frame; `spare` is how much of
    /// this frame's `height` it left empty, or less than nothing when it scrolls.
    fn fit_cdmw_parts(ui: &egui::Ui, height: f32, spare: f32, least: f32) {
        let needed = (height - spare).ceil().max(least);
        let before = ui.data(|data| data.get_temp::<f32>(parts_needed_id()));
        if before.is_none_or(|before| (before - needed).abs() > 0.5) {
            ui.data_mut(|data| data.insert_temp(parts_needed_id(), needed));
            ui.ctx().request_repaint();
        }
    }

    fn draw_cdmw_collapse_inspector(ui: &mut egui::Ui) {
        if cdmw_sidebar_button(
            ui,
            "Collapse Inspector",
            CdmwSidebarIcon::Chevron(true),
            false,
            24.0,
        )
        .clicked()
        {
            set_cdmw_sidebar_expanded(ui.ctx(), CDMW_INSPECTOR_SIDEBAR, false);
        }
    }

    /// Hair Tools replaces the editing panels with its own.
    fn draw_cdmw_hair_inspector(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        busy: bool,
    ) {
        ui.horizontal(|ui| {
            Self::draw_cdmw_collapse_inspector(ui);
            ui.label(RichText::new(crate::localization::tr("Inspector")).strong());
        });
        ui.separator();
        ScrollArea::vertical()
            .auto_shrink([false, false])
            .show(ui, |ui| {
                self.draw_hair_controls(ui, actions);
                ui.add_enabled_ui(!busy, |ui| self.draw_item_set_references(ui, actions));
                crate::localization::collapsing("Parts")
                    .show(ui, |ui| self.draw_hair_parts(ui, actions));
                crate::localization::collapsing("Action History")
                    .show(ui, |ui| self.draw_cdmw_history(ui, actions));
            });
    }

    /// `room` is the height the list may have; `ui` holds no more of it than was needed.
    fn draw_cdmw_parts_area(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        busy: bool,
        room: f32,
    ) {
        let mut islands = ui
            .data(|data| data.get_temp::<bool>(islands_id()))
            .unwrap_or(false);
        let parts = self.cdmw_part_rows();
        ui.horizontal(|ui| {
            Self::draw_cdmw_collapse_inspector(ui);
            let parts_name = crate::localization::tr("Parts");
            let parts_tab = look::page_tab(ui, !islands, true, &parts_name);
            if parts_tab.clicked() {
                islands = false;
            }
            parts_tab.on_hover_text(format!(
                    "{}\n{}",
                    crate::localization::tr("View: viewport only · Include: exported mesh"),
                    crate::localization::tr("Untick Include to remove output. Edit keeps geometry for restoration; Output Preview shows the exported result.")
                ));
            let islands_name = crate::localization::tr("Mesh islands");
            let islands_tab = look::page_tab(ui, islands, true, &islands_name);
            if islands_tab.clicked() {
                islands = true;
            }
            islands_tab.on_hover_text(format!(
                    "{}\n{}",
                    crate::localization::tr(
                        "Select a part, then an island to move, scale or edit it."
                    ),
                    crate::localization::tr(
                        "Coincident seam vertices are grouped without welding the model."
                    )
                ));
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                self.draw_cdmw_parts_menu(ui, actions, &parts, busy);
                let selected = crate::localization::tr(format!(
                    "{} / {} selected",
                    self.selected_part_indices().len(),
                    parts.len()
                ));
                ui.add(egui::Label::new(RichText::new(&selected).weak()).truncate())
                    .on_hover_text(&selected);
            });
        });
        ui.data_mut(|data| data.insert_temp(islands_id(), islands));
        let row = ui.spacing().interact_size.y;
        // The list and its commands are one card under the names.
        let whole = ui.max_rect().height();
        let place = ui.available_rect_before_wrap();
        look::paint_panel(ui, place);
        let edge = egui::vec2(look::GAP, look::GAP - 2.0);
        let mut inside = ui.new_child(egui::UiBuilder::new().max_rect(place.shrink2(edge)));
        let ui = &mut inside;
        let below_header = room - (whole - ui.available_height());
        let spare = ui.add_enabled_ui(!busy, |ui| {
            if islands {
                return self.draw_cdmw_islands(ui, actions);
            }
            // In a short panel the buttons scroll with the list instead of covering it.
            let fixed = below_header > row * 8.0;
            let height = ui.available_height();
            let mut commands = 0.0;
            if fixed {
                const ABOVE: i8 = 4;
                let shown = egui::Panel::bottom("cdmw_parts_commands")
                    .resizable(false)
                    .show_separator_line(false)
                    .frame(egui::Frame::NONE.inner_margin(egui::Margin {
                        top: ABOVE,
                        ..egui::Margin::ZERO
                    }))
                    .show(ui, |ui| {
                        self.draw_cdmw_part_commands(ui, actions);
                        ui.min_rect().height()
                    });
                commands = shown.inner + f32::from(ABOVE);
            }
            let list = ScrollArea::vertical()
                .id_salt("cdmw_parts_list")
                .auto_shrink([false, false])
                .min_scrolled_height(0.0)
                .show(ui, |ui| {
                    self.draw_cdmw_parts(ui, actions, parts);
                    if !self.cdmw_reference_pieces.is_empty() {
                        ui.separator();
                        self.draw_item_set_references(ui, actions);
                    }
                    if !fixed {
                        ui.separator();
                        self.draw_cdmw_part_commands(ui, actions);
                    }
                });
            // What the two need, not what they got: without room for both they lie on each other.
            height - commands - list.content_size.y
        });
        // The islands come and go with the selection, so that list keeps a few rows.
        let least = if islands { row * 6.0 } else { 0.0 };
        Self::fit_cdmw_parts(ui, whole, spare.inner, least);
    }

    /// Selecting, hiding and colouring parts: what is needed less often than the list.
    fn draw_cdmw_parts_menu(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        parts: &[(u32, String, String)],
        busy: bool,
    ) {
        let button = cdmw_sidebar_button(ui, "Parts menu", CdmwSidebarIcon::More, false, 24.0);
        egui::Popup::menu(&button)
            .close_behavior(egui::PopupCloseBehavior::CloseOnClickOutside)
            .show(|ui| {
                let selected = self.selected_part_indices();
                let visible = self.cdmw_visible_submeshes();
                let available: Vec<u32> = parts
                    .iter()
                    .map(|(index, _, _)| *index)
                    .filter(|index| {
                        visible
                            .as_ref()
                            .is_none_or(|visible| visible.contains(index))
                    })
                    .collect();
                let editing = self.cdmw_replacement_editing();
                ui.add_enabled_ui(!busy && !self.cdmw_busy() && editing, |ui| {
                    let inverted = available
                        .iter()
                        .copied()
                        .filter(|index| !selected.contains(index))
                        .collect();
                    for (label, enabled, chosen) in [
                        ("All", !available.is_empty(), available.clone()),
                        ("None", true, Vec::new()),
                        ("Invert", !available.is_empty(), inverted),
                    ] {
                        if ui
                            .add_enabled(enabled, Button::new(crate::localization::tr(label)))
                            .clicked()
                        {
                            actions.push(UiAction::SetPartSelection(chosen));
                            ui.close();
                        }
                    }
                    ui.separator();
                    let hidden: Vec<u32> = self.cdmw_hidden_parts.iter().copied().collect();
                    for (label, indices, visible) in [
                        ("Hide Selected", selected.clone(), false),
                        ("Show All", hidden, true),
                    ] {
                        if ui
                            .add_enabled(
                                !indices.is_empty(),
                                Button::new(crate::localization::tr(label)),
                            )
                            .on_hover_text(crate::localization::tr(
                                "Viewport visibility only; hidden parts remain in the output",
                            ))
                            .clicked()
                        {
                            actions.push(UiAction::SetPartVisibility { indices, visible });
                            ui.close();
                        }
                    }
                    if ui
                        .add_enabled(
                            !self.cdmw_hidden_islands.is_empty(),
                            Button::new(crate::localization::tr("Show all islands")),
                        )
                        .clicked()
                    {
                        actions.push(UiAction::ShowAllIslands);
                        ui.close();
                    }
                });
                ui.separator();
                let mut part_colours =
                    self.view_mode == ViewMode::PartId && !self.cdmw_island_colours;
                if crate::look::checkbox(ui, &mut part_colours, crate::localization::tr("Part colors"))
                    .on_hover_text(crate::localization::tr("Give each Part a different color to see overlaps. Display only; fitting and exports stay unchanged."))
                    .changed()
                {
                    self.set_cdmw_display_mode(if part_colours {
                        ViewMode::PartId
                    } else {
                        self.cdmw_part_colours_previous_mode
                    });
                }
                self.draw_cdmw_island_colour_option(ui);
                let mut automatic = crate::cdmw_layout::auto_open_parts_on_hover(ui.ctx());
                if crate::look::checkbox(ui, &mut automatic, crate::localization::tr("Open Parts on hover"))
                    .on_hover_text(crate::localization::tr("Open the Parts list when hovering a visible surface. Turn off to keep closed panels closed."))
                    .changed()
                {
                    crate::cdmw_layout::set_auto_open_parts_on_hover(ui.ctx(), automatic);
                }
            });
    }

    /// The commands under the Parts list: importing a replacement, and changing
    /// or comparing the parts.
    fn draw_cdmw_part_commands(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let selected = self.selected_part_indices();
        let busy = self.cdmw_busy();
        let editing = self.cdmw_replacement_editing();
        let commands = ["duplicate", "delete"].map(|action| {
            let reason = self.cdmw_part_action_reason(action);
            // Deleting stays on for a selection that can't go, to say why.
            let explains = action == "delete" && !selected.is_empty();
            (
                action,
                reason,
                !busy && editing && (reason.is_none() || explains),
            )
        });
        let import = self.cdmw_import_replacement_row();
        let imports = import.is_some();
        let mut rows: Vec<_> = import.into_iter().collect();
        let combine = self.cdmw_combine_parts_row(&selected);
        rows.extend(combine.iter().map(|(row, _)| row.clone()));
        rows.push(CdmwMenuRow::new("Duplicate", commands[0].2));
        rows.push(CdmwMenuRow::new("Delete", commands[1].2).danger());
        let mut buttons = cdmw_tool_row(ui, rows).into_iter();
        if imports && let Some(button) = buttons.next() {
            self.draw_cdmw_import_replacement(button, actions, &selected);
        }
        if let Some((_, reason)) = combine
            && let Some(button) = buttons.next()
        {
            self.draw_cdmw_combine_parts(button, reason, actions, &selected);
        }
        for (button, (action, reason, _)) in buttons.zip(commands) {
            if !button
                .on_disabled_hover_text(crate::localization::tr(reason.unwrap_or_default()))
                .clicked()
            {
                continue;
            }
            if action == "delete" {
                actions.extend(self.cdmw_part_delete_action());
                continue;
            }
            actions.push(UiAction::CdmwCommand {
                command: "topology",
                arguments: json!({
                    "action": action,
                    "selection": {
                        "source_indices": selected,
                        "vertices_by_submesh": {},
                        "edges_by_submesh": {},
                        "faces_by_submesh": {},
                    },
                    "params": {},
                    "label": "Duplicate part",
                }),
                label: "Duplicate part",
            });
        }
        ui.add_enabled_ui(!busy, |ui| self.draw_cdmw_replacement_view(ui, actions));
    }

    fn draw_cdmw_inspector_tabs(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        busy: bool,
    ) {
        let current = self.cdmw_inspector_tab();
        ui.horizontal_wrapped(|ui| {
            for tab in CdmwInspectorTab::ALL {
                if !self.cdmw_inspector_tab_available(tab) {
                    continue;
                }
                let name = crate::localization::tr(tab.label());
                let mut response = look::page_tab(ui, tab == current, true, &name);
                if let Some(name) = tab.full_name() {
                    response = response.on_hover_text(crate::localization::tr(name));
                }
                ui.data_mut(|data| data.insert_temp(tab.button_id(), response.rect));
                if response.clicked() {
                    ui.data_mut(|data| data.insert_temp(tab_id(), tab));
                    ui.ctx().request_repaint();
                }
            }
        });
        ScrollArea::vertical()
            .id_salt(("cdmw-inspector-tab-scroll", current.label()))
            .auto_shrink([false, false])
            .show(ui, |ui| {
                // Explicit ids keep a tab's open sections and fields while the
                // tabs before it come and go.
                ui.scope_builder(
                    egui::UiBuilder::new()
                        .id(egui::Id::new(("cdmw-inspector-page", current.label()))),
                    |ui| {
                        ui.spacing_mut().combo_width =
                            (ui.available_width() * 0.45).clamp(64.0, 160.0);
                        if current == CdmwInspectorTab::Hair {
                            look::card(ui, |ui| self.draw_hair_controls(ui, actions));
                            return;
                        }
                        ui.add_enabled_ui(!busy, |ui| {
                            // These two are made of cards, the others are one.
                            if matches!(
                                current,
                                CdmwInspectorTab::Import | CdmwInspectorTab::Material
                            ) {
                                self.draw_cdmw_inspector_page(ui, actions, current);
                            } else {
                                look::card(ui, |ui| {
                                    self.draw_cdmw_inspector_page(ui, actions, current);
                                });
                            }
                        });
                    },
                );
            });
    }

    fn draw_cdmw_inspector_page(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        tab: CdmwInspectorTab,
    ) {
        match tab {
            CdmwInspectorTab::Hair => {}
            CdmwInspectorTab::Import => self.draw_cdmw_replacement_form(ui, actions),
            CdmwInspectorTab::Material => {
                if ![
                    "translucency",
                    "emission",
                    "shader_controls",
                    "material_colours",
                ]
                .iter()
                .any(|key| self.cdmw_state.get(*key).is_some())
                {
                    ui.weak(crate::localization::tr(
                        "This mesh has no material settings to change here.",
                    ));
                    return;
                }
                self.draw_cdmw_translucency(ui, actions);
                self.draw_cdmw_material_colours(ui, actions);
                self.draw_cdmw_emission(ui, actions);
                self.draw_cdmw_shader_controls(ui, actions);
            }
            CdmwInspectorTab::Vertex => {
                if let Some(reason) = self
                    .cdmw_tool_groups
                    .refusal(CdmwRailPage::VertexParameters)
                {
                    ui.label(crate::localization::tr(reason));
                    return;
                }
                let refused = self
                    .rail_page_refusal(CdmwRailPage::VertexParameters)
                    .is_some();
                ui.add_enabled_ui(!refused, |ui| self.draw_vertex_parameters_body(ui, actions));
            }
            CdmwInspectorTab::Layers => {
                ui.add_enabled_ui(!self.cdmw_morph_comparison_active(), |ui| {
                    self.draw_cdmw_layers(ui, actions);
                });
            }
            CdmwInspectorTab::History => {
                ui.weak(self.cdmw_step_summary());
                self.draw_cdmw_history(ui, actions);
            }
            CdmwInspectorTab::Paint => self.draw_cdmw_pbr_paint_section(ui),
            CdmwInspectorTab::Tattoos => self.draw_cdmw_tattoos_section(ui),
        }
    }

    /// The narrowest the Inspector can be with its headers whole: the Parts
    /// row, and the Material tab's widest section title.
    fn cdmw_inspector_compact_width(&self, ui: &egui::Ui) -> f32 {
        let padding = ui.spacing().button_padding.x * 2.0;
        let spacing = ui.spacing().item_spacing.x;
        let icon = ui.spacing().interact_size.y.max(24.0);
        let button = |label: &str| {
            cdmw_text_width(ui, crate::localization::tr(label), egui::TextStyle::Button) + padding
        };
        let mut rows = vec![icon * 2.0 + spacing * 3.0 + button("Parts") + button("Mesh islands")];
        for (key, title) in [
            ("translucency", "Translucency (experimental)"),
            ("material_colours", "Material colours"),
            ("emission", "Glow (experimental)"),
            ("shader_controls", "Shader experiments"),
        ] {
            if self.cdmw_state.get(key).is_some() {
                rows.push(cdmw_collapsed_header_width(ui, title));
            }
        }
        cdmw_side_panel_fit(ui, rows)
    }

    /// The parts of the open LOD: index, name and material.
    fn cdmw_part_rows(&self) -> Vec<(u32, String, String)> {
        self.document
            .as_ref()
            .and_then(|document| document.lods.get(self.active_lod_index))
            .map(|lod| {
                lod.submeshes
                    .iter()
                    .enumerate()
                    .map(|(index, part)| (index as u32, part.name.clone(), part.material.clone()))
                    .collect()
            })
            .unwrap_or_default()
    }

    /// Edit is showing, not the Original or Output Preview comparison.
    pub(super) fn cdmw_replacement_editing(&self) -> bool {
        self.cdmw_state["replacement"]["comparison"]
            .as_str()
            .is_none_or(|mode| mode == "edit")
    }
}
