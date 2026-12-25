//! The top bar's menus: Select, Mesh, UV and View on the left, Blender and
//! Output beside Finish.
//!
//! Each menu is an `egui::Area` that this file opens and closes itself. egui
//! keeps one popup open per window, so a list or a number's increment menu
//! inside an egui menu would close the menu around it.

use super::menu_layout::*;
use super::tool_icons::CdmwIcon;
use super::*;
use crate::shortcuts::ShortcutAction as Shortcut;
use egui::{Button, ScrollArea};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum CdmwTopMenu {
    Select,
    Mesh,
    Uv,
    View,
    Blender,
    Output,
}

impl CdmwTopMenu {
    pub(crate) const ALL: [Self; 6] = [
        Self::Select,
        Self::Mesh,
        Self::Uv,
        Self::View,
        Self::Blender,
        Self::Output,
    ];

    pub(crate) const fn label(self) -> &'static str {
        match self {
            Self::Select => "Select",
            Self::Mesh => "Mesh",
            Self::Uv => "UV",
            Self::View => "View",
            Self::Blender => "Blender",
            Self::Output => "Output",
        }
    }

    /// What the title bar of the open menu says.
    const fn title(self) -> &'static str {
        match self {
            Self::Blender => "Blender Bridge",
            _ => self.label(),
        }
    }

    pub(crate) fn button_id(self) -> egui::Id {
        egui::Id::new(("cdmw-top-menu-button", self.label()))
    }

    pub(crate) fn area_id(self) -> egui::Id {
        egui::Id::new(("cdmw-top-menu", self.label()))
    }

    /// Blender and Output sit at the window's right edge and open leftwards.
    const fn pivot(self) -> egui::Align2 {
        match self {
            Self::Blender | Self::Output => egui::Align2::RIGHT_TOP,
            _ => egui::Align2::LEFT_TOP,
        }
    }

    /// Hair Tools has its own editing panel, so only selection and the view apply.
    const fn in_hair_tools(self) -> bool {
        matches!(self, Self::Select | Self::View)
    }

    /// Where this menu's button was drawn this frame.
    fn button_rect(self, context: &egui::Context) -> Option<egui::Rect> {
        context.data(|data| data.get_temp(self.button_id()))
    }
}

/// Which menus show. One at a time drops down from its button; a kept menu
/// stays until it is closed, wherever it was dragged.
#[derive(Clone, Default)]
struct CdmwTopMenus {
    open: Option<CdmwTopMenu>,
    kept: Vec<CdmwTopMenu>,
}

impl CdmwTopMenus {
    fn id() -> egui::Id {
        egui::Id::new("cdmw-top-menus")
    }

    fn load(context: &egui::Context) -> Self {
        context
            .data(|data| data.get_temp(Self::id()))
            .unwrap_or_default()
    }

    fn store(self, context: &egui::Context) {
        context.data_mut(|data| data.insert_temp(Self::id(), self));
        context.request_repaint();
    }

    fn shows(&self, menu: CdmwTopMenu) -> bool {
        self.open == Some(menu) || self.kept.contains(&menu)
    }

    fn close(&mut self, menu: CdmwTopMenu) {
        self.kept.retain(|kept| *kept != menu);
        if self.open == Some(menu) {
            self.open = None;
        }
    }

    fn keep(&mut self, menu: CdmwTopMenu, keep: bool) {
        self.close(menu);
        if keep {
            self.kept.push(menu);
        } else {
            self.open = Some(menu);
        }
    }
}

/// Whether a menu hangs open from the top bar. The next click outside it, or
/// Escape, only closes it. Kept menus do not count.
pub(crate) fn cdmw_top_menu_open(context: &egui::Context) -> bool {
    CdmwTopMenus::load(context).open.is_some()
}

pub(crate) fn cdmw_top_menu_shown(context: &egui::Context, menu: CdmwTopMenu) -> bool {
    CdmwTopMenus::load(context).shows(menu)
}

pub(crate) fn open_cdmw_top_menu(context: &egui::Context, menu: CdmwTopMenu) {
    let mut menus = CdmwTopMenus::load(context);
    if menus.kept.contains(&menu) {
        context.move_to_top(egui::LayerId::new(egui::Order::Foreground, menu.area_id()));
    } else {
        menus.open = Some(menu);
    }
    menus.store(context);
}

#[cfg(test)]
pub(crate) fn close_cdmw_top_menu(context: &egui::Context) {
    let mut menus = CdmwTopMenus::load(context);
    menus.open = None;
    menus.store(context);
}

/// A set saves an edit into the file its Parts came from, so one edit changes one file.
pub(super) const CDMW_ONE_SET_FILE: &str =
    "Select parts from one .pac file. In a set, these commands change one file at a time.";

/// The output of an import names every part of the file once, so there is no room for another.
pub(super) const CDMW_FILE_PARTS_ONLY: &str = "Create Part is not possible here. After an import, or after you leave out or set up a part, every part has to stay one of the game file's own. Use Split to detach the faces inside their part.";

/// What the Mesh menu's commands act on, read once each time the menu is drawn.
#[derive(Clone, Copy)]
struct CdmwMeshTargets {
    counts: SelectedCounts,
    /// Whole Parts are chosen in the Parts list.
    parts: bool,
    /// Why the output cannot save added or removed geometry.
    output_refusal: Option<&'static str>,
}

impl CdmwMeshTargets {
    fn any(self) -> bool {
        self.counts.total() > 0
    }

    /// Picked faces, or every face of the chosen Parts.
    fn faces(self) -> bool {
        self.counts.faces > 0 || self.parts
    }

    /// Picked elements only: these commands would collapse or empty a whole Part.
    fn elements(self) -> bool {
        self.any() && !self.parts
    }
}

/// A UV command that takes no numbers. Returns true once it runs.
fn cdmw_uv_command(
    ui: &mut egui::Ui,
    column: &mut CdmwMenuColumn,
    actions: &mut Vec<UiAction>,
    label: &'static str,
    params: Value,
    enabled: bool,
    blocked: &str,
) -> bool {
    let run = column
        .row(ui, CdmwMenuRow::new(label, enabled))
        .on_disabled_hover_text(blocked)
        .clicked();
    if run {
        actions.push(UiAction::CdmwMeshAction {
            action: "uv_transform",
            label,
            params,
        });
    }
    run
}

impl LabApplication {
    pub(super) fn cdmw_free_edit(&self) -> bool {
        state_str(&self.cdmw_state, "output_policy") == Some("free_edit_rebuild")
    }

    /// How many of an opened set's files the selection touches; all of them when
    /// nothing is selected, as the commands that need no selection then take every Part.
    fn cdmw_selected_set_files(&self) -> usize {
        let replacement = &self.cdmw_state["replacement"];
        let groups = replacement["groups"].as_array().map_or(0, Vec::len);
        let Some(mesh) = self.mesh.as_ref() else {
            return groups;
        };
        let owner = |handle: &cdmw_mesh::VertexHandle| {
            mesh.vertex(*handle)
                .and_then(|vertex| match vertex.provenance {
                    cdmw_mesh::Provenance::Source { submesh, .. } => Some(submesh),
                    cdmw_mesh::Provenance::Generated { .. } => None,
                })
        };
        let selection = &mesh.selection;
        let mut parts = selection.submeshes.clone();
        parts.extend(selection.vertices.iter().filter_map(owner));
        parts.extend(
            selection
                .faces
                .iter()
                .filter_map(|handle| mesh.face(*handle).map(|face| face.submesh)),
        );
        parts.extend(
            selection
                .edges
                .iter()
                .filter_map(|handle| mesh.edge(*handle))
                .filter_map(|edge| owner(&edge.vertices[0])),
        );
        if parts.is_empty() {
            return groups;
        }
        replacement["parts"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|part| {
                part["index"]
                    .as_u64()
                    .is_some_and(|index| parts.contains(&(index as u32)))
            })
            .filter_map(|part| part["asset_id"].as_str())
            .collect::<std::collections::HashSet<_>>()
            .len()
    }

    /// Why the output cannot save added or removed geometry. Free Edit and a single game
    /// file can, and so can an opened set while the selection stays inside one file.
    pub(super) fn cdmw_topology_output_refusal(
        &self,
        needs_free_edit: &'static str,
    ) -> Option<&'static str> {
        if self.cdmw_free_edit() || self.cdmw_rebuilt_file_parts().is_some() {
            None
        } else if !self.cdmw_has_item_set() {
            Some(needs_free_edit)
        } else {
            (self.cdmw_selected_set_files() != 1).then_some(CDMW_ONE_SET_FILE)
        }
    }

    fn cdmw_mesh_targets(&self) -> CdmwMeshTargets {
        CdmwMeshTargets {
            counts: self.selected_counts(),
            parts: !self.selected_part_indices().is_empty(),
            output_refusal: self.cdmw_topology_output_refusal(
                "Commands that add or remove geometry need Free Edit output",
            ),
        }
    }

    /// Mesh elements or whole Parts, which the cleanup, normals and UV commands take.
    fn cdmw_mesh_action_targets(&self) -> bool {
        self.selected_counts().total() > 0 || !self.selected_part_indices().is_empty()
    }

    fn cdmw_top_menu_button_text(&self, menu: CdmwTopMenu) -> String {
        match menu {
            CdmwTopMenu::Output => format!(
                "{}: {}",
                crate::localization::tr("Output"),
                crate::localization::tr(self.cdmw_output_summary().0)
            ),
            CdmwTopMenu::Blender => {
                self.cdmw_blender_bridge_title(crate::localization::tr("Blender"))
            }
            _ => crate::localization::tr(menu.label()),
        }
    }

    pub(super) fn cdmw_top_menu_button_width(&self, ui: &egui::Ui, menu: CdmwTopMenu) -> f32 {
        cdmw_text_width(
            ui,
            self.cdmw_top_menu_button_text(menu),
            egui::TextStyle::Button,
        ) + ui.spacing().button_padding.x * 2.0
    }

    pub(super) fn draw_cdmw_top_menu_button(&self, ui: &mut egui::Ui, menu: CdmwTopMenu) {
        let shown = cdmw_top_menu_shown(ui.ctx(), menu);
        let text = self.cdmw_top_menu_button_text(menu);
        let mut response = ui.add(match menu {
            CdmwTopMenu::Blender | CdmwTopMenu::Output => Button::new(text).selected(shown),
            _ => Button::selectable(shown, text),
        });
        ui.data_mut(|data| data.insert_temp(menu.button_id(), response.rect));
        if menu == CdmwTopMenu::Output {
            response = response.on_hover_text(format!(
                "{}\n{}",
                crate::localization::tr(self.cdmw_output_summary().1),
                crate::localization::tr("Click to choose how Finish saves this mesh.")
            ));
        }
        if response.clicked() {
            let mut menus = CdmwTopMenus::load(ui.ctx());
            if menus.shows(menu) {
                menus.close(menu);
            } else {
                menus.open = Some(menu);
            }
            menus.store(ui.ctx());
        }
    }

    /// Draws the open menu and the kept ones, under the top bar that ends at `top`.
    pub(super) fn draw_cdmw_top_menus(
        &mut self,
        context: &egui::Context,
        top: f32,
        actions: &mut Vec<UiAction>,
    ) {
        let mut menus = CdmwTopMenus::load(context);
        if self.hair.active()
            && CdmwTopMenu::ALL
                .iter()
                .any(|menu| menus.shows(*menu) && !menu.in_hair_tools())
        {
            menus.kept.retain(|menu| menu.in_hair_tools());
            menus.open = menus.open.filter(|menu| menu.in_hair_tools());
            menus.clone().store(context);
        }
        let shown: Vec<_> = menus.kept.iter().copied().chain(menus.open).collect();
        if shown.is_empty() {
            return;
        }
        // Before the menus read this frame's keys: Escape in a number or a list
        // ends that first.
        let nested = self.popup_open_at_frame_start
            || context.text_edit_focused()
            || self.selection_gesture.is_some()
            || self.edit_gesture.is_some();
        let mut bounds = context.content_rect();
        bounds.min.y = top;
        let mut open_rect = None;
        for menu in shown {
            let rect = self.draw_cdmw_top_menu(context, menu, bounds, actions);
            if menus.open == Some(menu) {
                open_rect = Some(rect);
            }
        }
        let mut menus = CdmwTopMenus::load(context);
        let Some((menu, rect)) = menus.open.zip(open_rect) else {
            return;
        };
        let pressed = context
            .input(|input| {
                input
                    .pointer
                    .any_pressed()
                    .then(|| input.pointer.interact_pos())
            })
            .flatten();
        // Another menu's button switches menus by itself, and its own button closes it.
        let dismissed = !self.popup_open_at_frame_start
            && !egui::Popup::is_any_open(context)
            && pressed.is_some_and(|point| {
                !rect.contains(point)
                    && !CdmwTopMenu::ALL
                        .iter()
                        .filter_map(|menu| menu.button_rect(context))
                        .any(|button| button.contains(point))
            });
        if dismissed
            || !nested
                && !egui::Popup::is_any_open(context)
                && context
                    .input_mut(|input| input.consume_key(egui::Modifiers::NONE, egui::Key::Escape))
        {
            menus.close(menu);
            menus.store(context);
        }
    }

    fn draw_cdmw_top_menu(
        &mut self,
        context: &egui::Context,
        menu: CdmwTopMenu,
        bounds: egui::Rect,
        actions: &mut Vec<UiAction>,
    ) -> egui::Rect {
        let kept = CdmwTopMenus::load(context).kept.contains(&menu);
        let pivot = menu.pivot();
        let button = menu
            .button_rect(context)
            .unwrap_or(egui::Rect::from_min_size(
                bounds.left_top(),
                egui::Vec2::ZERO,
            ));
        let corner = egui::pos2(
            if pivot == egui::Align2::RIGHT_TOP {
                button.right()
            } else {
                button.left()
            },
            bounds.top(),
        );
        let area = egui::Area::new(menu.area_id())
            .order(egui::Order::Foreground)
            .pivot(pivot)
            .constrain_to(bounds);
        let area = if kept {
            area.movable(true).default_pos(corner)
        } else {
            area.fixed_pos(corner)
        };
        let response = area
            .show(context, |ui| {
                // An area offers the room it used last time, which would add a
                // scrollbar whenever a menu grows.
                ui.set_max_height((bounds.bottom() - ui.cursor().top()).max(80.0));
                let frame = cdmw_menu_frame(ui);
                let margin = frame.total_margin().sum().x + MENU_MARGIN * 2.0;
                frame.show(ui, |ui| {
                    cdmw_keep_scroll_bars(ui);
                    let title = CdmwMenuTitle::reserve(ui, menu.title());
                    egui::Frame::NONE
                        .inner_margin(cdmw_menu_margin())
                        .show(ui, |ui| {
                            ScrollArea::vertical()
                                .id_salt("cdmw-top-menu-scroll")
                                .show(ui, |ui| {
                                    let scroll = ui.spacing().scroll.allocated_width();
                                    let available = bounds.width() - margin - scroll;
                                    if self.draw_cdmw_top_menu_body(ui, menu, available, actions)
                                        && !kept
                                    {
                                        let mut menus = CdmwTopMenus::load(ui.ctx());
                                        menus.close(menu);
                                        menus.store(ui.ctx());
                                    }
                                });
                        });
                    let rect = title.paint(ui);
                    Self::draw_cdmw_top_menu_pin(ui, menu, kept, rect);
                });
            })
            .response;
        if kept && response.dragged() {
            context.set_cursor_icon(egui::CursorIcon::Grabbing);
        }
        response.rect
    }

    /// The pin at the end of the title bar, and beside it Close once it is kept.
    fn draw_cdmw_top_menu_pin(ui: &mut egui::Ui, menu: CdmwTopMenu, kept: bool, title: egui::Rect) {
        let mut child = ui.new_child(
            egui::UiBuilder::new()
                .max_rect(title.shrink2(egui::vec2(6.0, 0.0)))
                .layout(egui::Layout::right_to_left(egui::Align::Center)),
        );
        child.spacing_mut().item_spacing.x = 4.0;
        if kept
            && cdmw_sidebar_button_with_tooltip(
                &mut child,
                &format!("Close {} menu", menu.label()),
                crate::localization::tr("Close"),
                CdmwSidebarIcon::Close,
                false,
                24.0,
            )
            .clicked()
        {
            let mut menus = CdmwTopMenus::load(child.ctx());
            menus.close(menu);
            menus.store(child.ctx());
            return;
        }
        if cdmw_sidebar_button_with_tooltip(
            &mut child,
            &format!("Pin {} menu", menu.label()),
            crate::localization::tr("Keep this menu open"),
            CdmwSidebarIcon::Pin,
            kept,
            24.0,
        )
        .clicked()
        {
            let mut menus = CdmwTopMenus::load(child.ctx());
            menus.keep(menu, !kept);
            menus.store(child.ctx());
        }
    }

    /// Draws a menu's contents and says whether a command was run that ends it.
    fn draw_cdmw_top_menu_body(
        &mut self,
        ui: &mut egui::Ui,
        menu: CdmwTopMenu,
        available: f32,
        actions: &mut Vec<UiAction>,
    ) -> bool {
        match menu {
            CdmwTopMenu::Select => self.draw_cdmw_select_menu(ui, available, actions),
            CdmwTopMenu::Mesh => self.draw_cdmw_mesh_menu(ui, available, actions),
            CdmwTopMenu::Uv => self.draw_cdmw_uv_menu(ui, available, actions),
            CdmwTopMenu::View => self.draw_cdmw_view_menu(ui, available, actions),
            CdmwTopMenu::Blender => {
                Self::set_cdmw_menu_panel_width(ui, available);
                ui.add_enabled_ui(!self.cdmw_show_busy_controls(), |ui| {
                    self.draw_cdmw_blender_bridge_body(ui, actions);
                });
                false
            }
            CdmwTopMenu::Output => {
                Self::set_cdmw_menu_panel_width(ui, available);
                ui.add_enabled_ui(!self.cdmw_show_busy_controls(), |ui| {
                    self.draw_cdmw_output_menu(ui, actions)
                })
                .inner
            }
        }
    }

    /// Blender and Output hold wrapped text, so they take a fixed readable width.
    fn set_cdmw_menu_panel_width(ui: &mut egui::Ui, available: f32) {
        let width = (ui.spacing().interact_size.y * 14.0)
            .max(320.0)
            .min(available);
        ui.set_width(width);
        ui.spacing_mut().combo_width = (width * 0.45).clamp(64.0, 160.0);
    }

    /// The reason these pages' commands cannot run now, shown once above them.
    /// A short wait only greys the commands, so the menu does not jump.
    fn draw_cdmw_menu_refusal(&self, ui: &mut egui::Ui, page: CdmwRailPage) {
        if !self.cdmw_show_busy_controls()
            && let Some(reason) = self.rail_page_refusal(page)
        {
            cdmw_menu_note(ui, Some(CdmwIcon::Warning), |ui| {
                ui.label(crate::localization::tr(reason));
            });
        }
    }

    fn draw_cdmw_select_menu(
        &mut self,
        ui: &mut egui::Ui,
        available: f32,
        actions: &mut Vec<UiAction>,
    ) -> bool {
        let before = actions.len();
        let busy = self.cdmw_show_busy_controls();
        let selected = self.selected_counts();
        let in_domain = selected.for_domain(self.selection_domain) > 0;
        let hair = self.hair.active();
        let has_selection = if hair
            && self.cdmw_state["replacement"]["comparison"]
                .as_str()
                .is_none_or(|mode| mode == "edit")
        {
            !self.hair.selected.is_empty()
        } else {
            selected.total() > 0
        };
        let wait = "Wait for the edit to finish.";
        // Hair Tools has no mesh elements to grow or cut a Part from.
        let titles: &[&str] = if hair {
            &["Selection"]
        } else {
            &["Selection", "From the selection"]
        };
        let output_refusal = self
            .cdmw_topology_output_refusal("Create Part requires selected faces and Free Edit output")
            .or(self.cdmw_file_parts_only().then_some(CDMW_FILE_PARTS_ONLY));
        CdmwMenuColumns::new(ui, CdmwTopMenu::Select, titles.len(), available).show(
            ui,
            titles,
            |ui, index, column| {
                let domain = self.selection_domain;
                if index > 0 {
                    self.draw_cdmw_selection_growth(ui, column, actions, busy, in_domain);
                    column.group(ui, "New part");
                    let ready = !busy
                        && output_refusal.is_none()
                        && !self.cdmw_morph_comparison_active()
                        && selected.faces > 0;
                    if column
                        .row(ui, CdmwMenuRow::new("Create Part", ready))
                        .on_disabled_hover_text(crate::localization::tr(if busy {
                            wait
                        } else {
                            output_refusal.unwrap_or("Select faces first")
                        }))
                        .clicked()
                    {
                        actions.push(UiAction::CdmwTopology {
                            action: "separate",
                            label: "Create part from selection",
                            params: json!({}),
                        });
                    }
                    return;
                }
                let select_all = match self.selection_domain {
                    SelectionDomain::Vertex => UiAction::SelectAllVertices,
                    SelectionDomain::Edge => UiAction::SelectAllEdges,
                    SelectionDomain::Face => UiAction::SelectAllFaces,
                };
                for (label, action, enabled, shortcut) in [
                    ("Select All", select_all, true, Shortcut::SelectAll),
                    (
                        "Clear Selection",
                        UiAction::ClearSelection,
                        true,
                        Shortcut::ClearSelection,
                    ),
                    (
                        "Invert",
                        UiAction::InvertSelection(domain),
                        has_selection,
                        Shortcut::InvertSelection,
                    ),
                ] {
                    let row = CdmwMenuRow::new(label, !busy && enabled)
                        .hint(self.shortcut_keymap.hint(shortcut));
                    if column
                        .row(ui, row)
                        .on_disabled_hover_text(crate::localization::tr(if busy {
                            wait
                        } else {
                            "Select an element first"
                        }))
                        .clicked()
                    {
                        actions.push(action);
                    }
                }
            },
        );
        actions.len() > before
    }

    fn draw_cdmw_selection_growth(
        &self,
        ui: &mut egui::Ui,
        column: &mut CdmwMenuColumn,
        actions: &mut Vec<UiAction>,
        busy: bool,
        in_domain: bool,
    ) {
        let domain = self.selection_domain;
        for (label, action, shortcut) in [
            (
                "Linked",
                UiAction::SelectLinked(domain),
                Shortcut::SelectLinked,
            ),
            (
                "Grow",
                UiAction::GrowSelection(domain),
                Shortcut::GrowSelection,
            ),
            (
                "Shrink",
                UiAction::ShrinkSelection(domain),
                Shortcut::ShrinkSelection,
            ),
        ] {
            let row = CdmwMenuRow::new(label, !busy && in_domain)
                .hint(self.shortcut_keymap.hint(shortcut));
            if column
                .row(ui, row)
                .on_disabled_hover_text(crate::localization::tr(if busy {
                    "Wait for the edit to finish."
                } else {
                    "Select an element first"
                }))
                .clicked()
            {
                actions.push(action);
            }
        }
    }

    fn draw_cdmw_mesh_menu(
        &mut self,
        ui: &mut egui::Ui,
        available: f32,
        actions: &mut Vec<UiAction>,
    ) -> bool {
        let before = actions.len();
        let columns = CdmwMenuColumns::new(ui, CdmwTopMenu::Mesh, 4, available);
        let targets = self.cdmw_mesh_targets();
        self.draw_cdmw_menu_refusal(ui, CdmwRailPage::Topology);
        columns.show(
            ui,
            &["Edit", "Refine", "Cleanup", "Normals & Tangents"],
            |ui, index, column| match index {
                0 => self.draw_cdmw_mesh_edit_commands(ui, column, actions, targets),
                1 => self.draw_cdmw_mesh_refine_commands(ui, column, actions, targets),
                2 => self.draw_cdmw_cleanup_commands(ui, column, actions, targets),
                _ => self.draw_cdmw_normals_commands(ui, column, actions),
            },
        );
        if self.cdmw_has_item_set() || self.cdmw_rebuilt_file_parts().is_some() {
            let (icon, text) = match targets.output_refusal {
                Some(reason) => (CdmwIcon::Warning, reason),
                None => (
                    CdmwIcon::Info,
                    if self.cdmw_file_parts_only() {
                        "Changes are saved in the mod. A part with added geometry uses the edited mesh at every distance."
                    } else if self.cdmw_static_model() {
                        "Changes are saved in the opened file. The simpler models shown at a distance stay as they are."
                    } else {
                        "Changes are saved in the part's own .pac file. A part with added geometry uses the edited mesh at every distance."
                    },
                ),
            };
            cdmw_menu_note(ui, Some(icon), |ui| {
                ui.label(crate::localization::tr(text));
            });
        } else if !self.cdmw_free_edit() {
            self.draw_cdmw_free_edit_note(
                ui,
                actions,
                "Greyed commands change the vertex count, so they need Free Edit output.",
            );
        }
        actions.len() > before
    }

    /// Under a menu whose greyed commands need Free Edit output: why, and the switch.
    fn draw_cdmw_free_edit_note(
        &self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        reason: &'static str,
    ) {
        cdmw_menu_note(ui, Some(CdmwIcon::Warning), |ui| {
            ui.label(crate::localization::tr(reason));
            let refusal = self.free_edit_refusal();
            if ui
                .add_enabled(
                    refusal.is_none() && !self.cdmw_show_busy_controls(),
                    Button::new(crate::localization::tr("Switch to Free Edit")),
                )
                .on_hover_text(crate::localization::tr(
                    "Allows adding and removing geometry. Choose a folder for a new OBJ package.",
                ))
                .on_disabled_hover_text(crate::localization::tr(
                    refusal.unwrap_or("Wait for the edit to finish."),
                ))
                .clicked()
            {
                actions.push(UiAction::ChooseCdmwFreeEdit);
            }
        });
    }

    /// One topology command. `ready` says whether the selection has what it needs.
    #[allow(clippy::too_many_arguments)]
    fn draw_cdmw_topology_command(
        &self,
        ui: &mut egui::Ui,
        column: &mut CdmwMenuColumn,
        actions: &mut Vec<UiAction>,
        targets: CdmwMeshTargets,
        (label, action): (&'static str, &'static str),
        ready: bool,
        params: Value,
        numbers: Option<&mut dyn FnMut(&mut egui::Ui)>,
    ) {
        let refusal = self.rail_page_refusal(CdmwRailPage::Topology);
        // Where CDMW cannot rebuild a PAM or PAMLOD, the exact writer keeps the source
        // face list, so an exact Delete Selection there would only be refused at Finish.
        let static_exact_delete = action == "delete"
            && state_str(&self.cdmw_state, "output_policy") == Some("exact_game_asset")
            && !self.cdmw_has_item_set()
            && self.cdmw_rebuilt_file_parts().is_none()
            && self.cdmw_static_model();
        // Exact PAC output can store a deletion.
        let output_refusal = targets
            .output_refusal
            .filter(|_| action != "delete" || self.cdmw_has_item_set())
            .or((action == "separate" && self.cdmw_file_parts_only())
                .then_some(CDMW_FILE_PARTS_ONLY));
        let enabled =
            refusal.is_none() && ready && !static_exact_delete && output_refusal.is_none();
        let row = if action == "delete" {
            CdmwMenuRow::new(label, enabled)
                .danger()
                .hint(self.shortcut_keymap.hint(Shortcut::DeleteSelection))
        } else {
            CdmwMenuRow::new(label, enabled)
        };
        let response = match numbers {
            Some(numbers) => column.row_with(ui, row, numbers),
            None => column.row(ui, row),
        };
        if response
            .on_disabled_hover_text(crate::localization::tr(if let Some(reason) = &refusal {
                reason
            } else if static_exact_delete {
                "Exact PAM and PAMLOD output keeps the source faces. Choose Free Edit to delete faces on this model."
            } else {
                output_refusal.unwrap_or("Select the required mesh elements first")
            }))
            .clicked()
        {
            actions.push(UiAction::CdmwTopology {
                action,
                // What Action History calls the step.
                label: match label {
                    "Extrude Faces" => "Extrude faces",
                    "Extrude Edges" => "Extrude edges",
                    "Inset" => "Inset faces",
                    _ => label,
                },
                params,
            });
        }
    }

    fn draw_cdmw_mesh_edit_commands(
        &mut self,
        ui: &mut egui::Ui,
        column: &mut CdmwMenuColumn,
        actions: &mut Vec<UiAction>,
        targets: CdmwMeshTargets,
    ) {
        column.group(ui, "Add");
        self.draw_cdmw_topology_command(
            ui,
            column,
            actions,
            targets,
            ("Duplicate Selection", "duplicate"),
            targets.any(),
            json!({}),
            None,
        );
        let width = cdmw_menu_number_width(ui);
        let mut distance = self.extrude_distance;
        let mut axis = self.cdmw_extrude_axis.clone();
        let offset = match axis.as_str() {
            "x" => [distance, 0.0, 0.0],
            "y" => [0.0, distance, 0.0],
            _ => [0.0, 0.0, distance],
        };
        self.draw_cdmw_topology_command(
            ui,
            column,
            actions,
            targets,
            (
                if targets.faces() {
                    "Extrude Faces"
                } else {
                    "Extrude Edges"
                },
                "extrude",
            ),
            targets.faces() || targets.counts.edges > 0,
            json!({"offset": offset}),
            Some(&mut |ui| {
                ui.add(
                    numeric::value(&mut distance)
                        .speed(0.001)
                        .quiet()
                        .compact_width(width),
                )
                .on_hover_text(crate::localization::tr("Extrude distance"));
                crate::look::DropDown::new("cdmw_extrude_axis")
                    .width(44.0)
                    .selected_text(crate::localization::tr(axis.to_ascii_uppercase()))
                    .show_ui(ui, |ui| {
                        for candidate in ["x", "y", "z"] {
                            ui.selectable_value(
                                &mut axis,
                                candidate.to_owned(),
                                crate::localization::tr(candidate.to_ascii_uppercase()),
                            );
                        }
                    })
                    .response
                    .on_hover_text(crate::localization::tr("Extrude axis"));
            }),
        );
        self.extrude_distance = distance;
        self.cdmw_extrude_axis = axis;
        let mut amount = self.inset_amount;
        self.draw_cdmw_topology_command(
            ui,
            column,
            actions,
            targets,
            ("Inset", "inset"),
            targets.faces(),
            json!({"amount": amount}),
            Some(&mut |ui| {
                ui.add(
                    numeric::value(&mut amount)
                        .speed(0.01)
                        .range(0.01..=0.95)
                        .quiet()
                        .compact_width(width),
                )
                .on_hover_text(crate::localization::tr("Inset amount"));
            }),
        );
        self.inset_amount = amount;
        let edges = targets.counts.edges > 0;
        for (caption, commands) in [
            (
                None,
                &[(("Bridge", "bridge"), edges), (("Fill", "fill"), edges)][..],
            ),
            (
                Some("Cut apart"),
                &[
                    (("Split", "split"), targets.elements()),
                    (("Edge Split", "edge_split"), edges),
                    (("Separate", "separate"), targets.counts.faces > 0),
                ],
            ),
            (
                Some("Remove"),
                &[
                    (("Dissolve", "dissolve"), targets.elements()),
                    (("Delete Selection", "delete"), targets.any()),
                ],
            ),
        ] {
            if let Some(caption) = caption {
                column.group(ui, caption);
            }
            for (command, ready) in commands.iter().copied() {
                self.draw_cdmw_topology_command(
                    ui,
                    column,
                    actions,
                    targets,
                    command,
                    ready,
                    json!({}),
                    None,
                );
            }
        }
    }

    fn draw_cdmw_mesh_refine_commands(
        &mut self,
        ui: &mut egui::Ui,
        column: &mut CdmwMenuColumn,
        actions: &mut Vec<UiAction>,
        targets: CdmwMeshTargets,
    ) {
        let width = cdmw_menu_number_width(ui);
        column.group(ui, "Add detail");
        self.draw_cdmw_topology_command(
            ui,
            column,
            actions,
            targets,
            ("Subdivide", "subdivide"),
            targets.faces(),
            json!({}),
            None,
        );
        let (mut strength, mut passes) = (self.cdmw_refine_strength, self.cdmw_refine_iterations);
        self.draw_cdmw_topology_command(
            ui,
            column,
            actions,
            targets,
            ("Refine Smooth", "refine_smooth"),
            targets.faces(),
            json!({"smooth_strength": strength, "smooth_iterations": passes}),
            Some(&mut |ui| {
                ui.add(
                    numeric::value(&mut strength)
                        .speed(0.01)
                        .range(0.0..=1.0)
                        .quiet()
                        .compact_width(width),
                )
                .on_hover_text(crate::localization::tr("Smooth strength"));
                ui.add(
                    numeric::value(&mut passes)
                        .speed(1)
                        .range(1..=12)
                        .quiet()
                        .compact_width(width * 0.7),
                )
                .on_hover_text(crate::localization::tr("Smooth passes"));
            }),
        );
        (self.cdmw_refine_strength, self.cdmw_refine_iterations) = (strength, passes);
        let (mut cuts, mut factor) = (self.cdmw_loop_cut_count, self.cdmw_loop_cut_factor);
        self.draw_cdmw_topology_command(
            ui,
            column,
            actions,
            targets,
            ("Loop Cut", "loop_cut"),
            targets.counts.edges > 0,
            json!({"cuts": cuts, "factor": factor}),
            Some(&mut |ui| {
                ui.add(
                    numeric::value(&mut factor)
                        .speed(0.01)
                        .range(0.001..=0.999)
                        .quiet()
                        .compact_width(width),
                )
                .on_hover_text(crate::localization::tr("Cut position"));
                ui.add(
                    numeric::value(&mut cuts)
                        .speed(1)
                        .range(1..=16)
                        .quiet()
                        .compact_width(width * 0.7),
                )
                .on_hover_text(crate::localization::tr("Loop cuts"));
            }),
        );
        (self.cdmw_loop_cut_count, self.cdmw_loop_cut_factor) = (cuts, factor);
        column.group(ui, "Join vertices");
        self.draw_cdmw_topology_command(
            ui,
            column,
            actions,
            targets,
            ("Merge", "merge"),
            targets.elements() && targets.counts.vertices > 1,
            json!({}),
            None,
        );
        let mut threshold = self.cdmw_weld_distance;
        self.draw_cdmw_topology_command(
            ui,
            column,
            actions,
            targets,
            ("Weld", "weld"),
            targets.counts.vertices > 1,
            json!({"threshold": threshold}),
            Some(&mut |ui| {
                ui.add(
                    numeric::value(&mut threshold)
                        .speed(0.00001)
                        .range(0.000001..=1.0)
                        .quiet()
                        .compact_width(width * 1.3),
                )
                .on_hover_text(crate::localization::tr("Weld distance"));
            }),
        );
        self.cdmw_weld_distance = threshold;
    }

    fn draw_cdmw_cleanup_commands(
        &mut self,
        ui: &mut egui::Ui,
        column: &mut CdmwMenuColumn,
        actions: &mut Vec<UiAction>,
        targets: CdmwMeshTargets,
    ) {
        let refusal = self.rail_page_refusal(CdmwRailPage::Cleanup);
        let set = self.cdmw_has_item_set();
        // Exact PAC output of the main LOD can store merged doubles.
        let exact_pac = !set
            && state_str(&self.cdmw_state, "output_policy") == Some("exact_game_asset")
            && state_str(&self.cdmw_state, "mesh_format") == Some("pac")
            && self.cdmw_state.get("lod_index").and_then(Value::as_u64) == Some(0)
            && state_bool(&self.cdmw_state, "authoring_enabled");
        let selected = targets.any() || targets.parts;
        let width = cdmw_menu_number_width(ui) * 1.3;
        let mut distance = self.cdmw_cleanup_merge_distance;
        for (label, action, params) in [
            (
                "Remove Doubles",
                "remove_doubles",
                json!({"threshold": distance}),
            ),
            ("Delete Loose Vertices", "delete_loose_vertices", json!({})),
            ("Compact Orphans", "compact_orphans", json!({})),
            ("Repair Winding", "fix_winding", json!({})),
            ("Fill Holes", "fill_holes", json!({})),
        ] {
            let doubles = action == "remove_doubles";
            let row = CdmwMenuRow::new(
                label,
                refusal.is_none() && (targets.output_refusal.is_none() || exact_pac && doubles),
            );
            let response = if doubles {
                column.row_with(ui, row, |ui| {
                    ui.add(
                        numeric::value(&mut distance)
                            .speed(0.00001)
                            .range(0.000001..=1.0)
                            .quiet()
                            .compact_width(width),
                    )
                    .on_hover_text(crate::localization::tr("Merge distance"));
                })
            } else {
                column.row(ui, row)
            };
            if response
                .on_hover_text(crate::localization::tr(if selected {
                    "Remove Doubles uses selected vertices. Other cleanup actions repair each selected element's owning Part."
                } else {
                    "No selection: cleanup applies to every editable Part."
                }))
                .on_disabled_hover_text(crate::localization::tr(
                    refusal
                        .as_deref()
                        .or(targets.output_refusal)
                        .unwrap_or_default(),
                ))
                .clicked()
            {
                actions.push(UiAction::CdmwMeshAction {
                    action,
                    label,
                    params,
                });
            }
        }
        self.cdmw_cleanup_merge_distance = distance;
        column.group(ui, "Mirror Copy");
        let ready = refusal.is_none() && targets.output_refusal.is_none() && selected;
        let axes = [
            ("X", "Mirror X", "x"),
            ("Y", "Mirror Y", "y"),
            ("Z", "Mirror Z", "z"),
        ];
        let buttons = axes.map(|(name, _, _)| CdmwMenuRow::new(name, ready));
        for (response, (_, label, axis)) in
            column.cells(ui, buttons.into(), None).into_iter().zip(axes)
        {
            if response
                .on_hover_text(crate::localization::tr(label))
                .on_disabled_hover_text(crate::localization::tr(
                    refusal
                        .as_deref()
                        .or(targets.output_refusal)
                        .unwrap_or("Select mesh elements or Parts to mirror"),
                ))
                .clicked()
            {
                actions.push(UiAction::CdmwMeshAction {
                    action: "mirror",
                    label,
                    params: json!({"axis": axis}),
                });
            }
        }
    }

    fn draw_cdmw_normals_commands(
        &mut self,
        ui: &mut egui::Ui,
        column: &mut CdmwMenuColumn,
        actions: &mut Vec<UiAction>,
    ) {
        let refusal = self.rail_page_refusal(CdmwRailPage::Normals);
        let selected = self.cdmw_mesh_action_targets();
        // PAM and PAMLOD files store no normals or tangents; the game computes
        // them from the faces, so these tools would change nothing in the file.
        let static_exact = !self.cdmw_free_edit() && self.cdmw_static_model();
        for (label, action) in [
            ("Recalculate Normals", "recalculate_normals"),
            ("Flip Normals", "flip_normals"),
            ("Sharpen Normals", "sharpen_normals"),
            ("Soften Normals", "soften_normals"),
            ("Weighted Normals", "weighted_normals"),
            ("Copy Source Normals", "copy_normals"),
            ("Generate Tangents", "generate_tangents"),
        ] {
            if action == "generate_tangents" {
                column.group(ui, "Tangents");
            }
            // Create New Item's build keeps the template's tangent lanes, so a
            // generated tangent would be silently lost on the way back.
            // Flipped faces are stored, unlike the normals themselves.
            let static_exact = static_exact
                && !(action == "flip_normals" && self.cdmw_rebuilt_file_parts().is_some());
            let tangents_dropped = action == "generate_tangents" && self.cdmw_returns_to_new_item();
            // Flip reverses face winding, which no exact writer can store. A set and a
            // single game file rebuild the Part instead.
            let flip_blocked = action == "flip_normals"
                && !self.cdmw_has_item_set()
                && self.cdmw_rebuilt_file_parts().is_none()
                && state_str(&self.cdmw_state, "output_policy") == Some("exact_game_asset");
            let enabled = refusal.is_none()
                && selected
                && !tangents_dropped
                && !flip_blocked
                && !static_exact;
            if column
                .row(ui, CdmwMenuRow::new(label, enabled))
                .on_hover_text(crate::localization::tr(if action == "copy_normals" {
                    "Copy Source Normals restores the matching original game-mesh normal rows."
                } else {
                    "Selected elements target their owning Part for Recalculate, Weighted, and Tangents. Flip, Sharpen, Soften, and Copy can use element rows. Normal commands enable the direction preview automatically; tangents are recorded but have no line overlay."
                }))
                .on_disabled_hover_text(crate::localization::tr(if let Some(reason) = &refusal {
                    reason
                } else if static_exact {
                    "PAM and PAMLOD files store no normals or tangents, so this would change nothing in the file. Choose Free Edit to author them in a new package."
                } else if flip_blocked {
                    "Flip Normals reverses face winding, which Exact output cannot write. Choose Free Edit to flip faces."
                } else if tangents_dropped {
                    "Create New Item builds tangents from the template, so generated tangents would not be kept."
                } else {
                    "Select mesh elements or Parts first"
                }))
                .clicked()
            {
                if action != "generate_tangents" {
                    self.show_normals = true;
                }
                actions.push(UiAction::CdmwMeshAction {
                    action,
                    label,
                    params: json!({}),
                });
            }
        }
        if static_exact {
            ui.colored_label(
                cdmw_warning_colour(ui),
                crate::localization::tr("PAM and PAMLOD files store no normals or tangents. The game computes them from the faces."),
            );
        }
        if let Some(feedback) = &self.cdmw_normals_feedback {
            ui.label(RichText::new(crate::localization::tr(format!("Result: {feedback}"))).small());
        }
    }

    fn draw_cdmw_uv_menu(
        &mut self,
        ui: &mut egui::Ui,
        available: f32,
        actions: &mut Vec<UiAction>,
    ) -> bool {
        let mut close = false;
        let refusal = self.rail_page_refusal(CdmwRailPage::Uv);
        let selected = self.cdmw_mesh_action_targets();
        let enabled = refusal.is_none() && selected;
        let blocked = crate::localization::tr(
            refusal
                .as_deref()
                .unwrap_or("Select mesh elements or Parts first"),
        );
        let unwrap_refusal = self.cdmw_topology_output_refusal(
            "Auto Unwrap may split vertices and requires Free Edit output",
        );
        let columns = CdmwMenuColumns::new(ui, CdmwTopMenu::Uv, 4, available);
        self.draw_cdmw_menu_refusal(ui, CdmwRailPage::Uv);
        let width = cdmw_menu_number_width(ui);
        columns.show(
            ui,
            &["UV0 Editing", "Island & Layout", "Projection", "Snap"],
            |ui, index, column| {
                match index {
                    0 => {
                        let scale = self.cdmw_uv_scale_factor.max(0.001);
                        let row = CdmwMenuRow::new("Scale UV", enabled);
                        if column
                            .row_with(ui, row, |ui| {
                                ui.add(
                                    numeric::value(&mut self.cdmw_uv_scale_factor)
                                        .speed(0.01)
                                        .range(0.001..=100.0)
                                        .quiet().compact_width(width),
                                )
                                .on_hover_text(crate::localization::tr("Scale factor"));
                            })
                            .on_disabled_hover_text(&blocked)
                            .clicked()
                        {
                            actions.push(UiAction::CdmwMeshAction {
                                action: "uv_transform",
                                label: "Scale UV",
                                params: json!({"scale": [scale, scale], "pivot": [0.5, 0.5]}),
                            });
                            close = true;
                        }
                        for (label, params) in [
                            ("Flip U", json!({"flip_u": true, "pivot": [0.5, 0.5]})),
                            ("Flip V", json!({"flip_v": true, "pivot": [0.5, 0.5]})),
                            ("Rotate 90°", json!({"rotate": 90.0, "pivot": [0.5, 0.5]})),
                        ] {
                            close |= cdmw_uv_command(ui, column, actions, label, params, enabled, &blocked);
                        }
                        column.group(ui, "Move");
                        column.labelled_right(ui, "Move step", |ui| {
                            ui.add(
                                numeric::value(&mut self.cdmw_uv_offset_step)
                                    .speed(0.005)
                                    .range(0.0001..=10.0)
                                    .quiet().compact_width(width),
                            );
                        });
                        // Stepping is repeated by nature, so the menu stays open for it.
                        let offset = self.cdmw_uv_offset_step;
                        let steps = [
                            ("U-", [-offset, 0.0]),
                            ("U+", [offset, 0.0]),
                            ("V-", [0.0, -offset]),
                            ("V+", [0.0, offset]),
                        ];
                        let buttons = steps.map(|(label, _)| CdmwMenuRow::new(label, enabled));
                        for (response, (_, uv)) in
                            column.cells(ui, buttons.into(), None).into_iter().zip(steps)
                        {
                            if response.on_disabled_hover_text(&blocked).clicked() {
                                actions.push(UiAction::CdmwMeshAction {
                                    action: "uv_transform",
                                    label: "Move UV",
                                    params: json!({"offset": uv}),
                                });
                            }
                        }
                    }
                    1 => {
                        for (label, params) in [
                            (
                                "Normalize Island",
                                json!({"uv_island": true, "normalize": true}),
                            ),
                            ("Normalize to 0-1", json!({"normalize": true})),
                            ("Align U", json!({"align_u": "min"})),
                            ("Align V", json!({"align_v": "min"})),
                            ("Pack Islands", json!({"pack": true})),
                        ] {
                            close |= cdmw_uv_command(ui, column, actions, label, params, enabled, &blocked);
                        }
                        column.group(ui, "New layout");
                        let row = CdmwMenuRow::new("Auto Unwrap", enabled && unwrap_refusal.is_none());
                        if column
                            .row(ui, row)
                            .on_disabled_hover_text(
                                unwrap_refusal
                                    .filter(|_| enabled)
                                    .map_or_else(|| blocked.clone(), crate::localization::tr),
                            )
                            .clicked()
                        {
                            actions.push(UiAction::CdmwMeshAction {
                                action: "uv_transform",
                                label: "Auto Unwrap",
                                params: json!({"auto_uv": true, "allow_topology_change": true}),
                            });
                            close = true;
                        }
                    }
                    2 => {
                        for (label, params) in [
                            (
                                "Planar Project",
                                json!({"projection": "planar", "plane": "xy"}),
                            ),
                            ("Box Project", json!({"projection": "box"})),
                            (
                                "Cylindrical Project",
                                json!({"projection": "cylindrical", "axis": "z"}),
                            ),
                        ] {
                            close |= cdmw_uv_command(ui, column, actions, label, params, enabled, &blocked);
                        }
                    }
                    _ => {
                        close |= cdmw_uv_command(
                            ui,
                            column,
                            actions,
                            "Snap to Grid",
                            json!({"snap_grid": 0.01}),
                            enabled,
                            &blocked,
                        );
                        let row = CdmwMenuRow::new("Snap Pixels", enabled);
                        if column
                            .row(ui, row)
                            .on_disabled_hover_text(&blocked)
                            .clicked()
                        {
                            actions.push(UiAction::CdmwMeshAction {
                                action: "uv_transform",
                                label: "Snap UV to pixels",
                                params: json!({
                                    "snap_pixels": true,
                                    "texture_size": [
                                        self.cdmw_uv_pixel_width,
                                        self.cdmw_uv_pixel_height
                                    ]
                                }),
                            });
                            close = true;
                        }
                        column.labelled_right(ui, "Texture px", |ui| {
                            for (label, value) in [
                                ("W", &mut self.cdmw_uv_pixel_width),
                                ("H", &mut self.cdmw_uv_pixel_height),
                            ] {
                                ui.label(crate::localization::tr(label));
                                ui.add(
                                    numeric::value(value)
                                        .speed(1)
                                        .range(1..=32768)
                                        .quiet().compact_width(width),
                                );
                            }
                        });
                        column.group(ui, "Check the result");
                        let checker = self.view_mode == ViewMode::UvChecker;
                        if column
                            .row(
                                ui,
                                CdmwMenuRow::new("Show UV Checker", true).selected(checker),
                            )
                            .on_hover_text(crate::localization::tr(
                                "UV tools move UV0, not the 3D mesh. Use the checker to see the result.",
                            ))
                            .clicked()
                        {
                            self.view_mode = ViewMode::UvChecker;
                        }
                    }
                }
            },
        );
        if refusal.is_none() && !selected {
            cdmw_menu_note(ui, Some(CdmwIcon::Warning), |ui| {
                ui.label(crate::localization::tr(
                    "Greyed commands need a selection: pick mesh elements or Parts first.",
                ));
            });
        } else if refusal.is_none() && !self.cdmw_free_edit() && !self.cdmw_has_item_set() {
            self.draw_cdmw_free_edit_note(
                ui,
                actions,
                "Auto Unwrap may split vertices and requires Free Edit output",
            );
        }
        if let Some(feedback) = &self.cdmw_uv_feedback {
            cdmw_menu_note(ui, Some(CdmwIcon::Info), |ui| {
                ui.label(crate::localization::tr(format!("Result: {feedback}")));
            });
        }
        close
    }

    fn draw_cdmw_view_menu(
        &mut self,
        ui: &mut egui::Ui,
        available: f32,
        actions: &mut Vec<UiAction>,
    ) -> bool {
        let mut close = false;
        self.normalise_cdmw_display_mode();
        let hair = self.hair.active();
        // Hair Tools draws its own guides and colours over the plain display modes.
        let titles: &[&str] = if hair {
            &["Camera"]
        } else {
            &["Camera", "Show", "Display", "Overlay appearance"]
        };
        CdmwMenuColumns::new(ui, CdmwTopMenu::View, titles.len(), available).show(
            ui,
            titles,
            |ui, index, column| match index {
                0 => close |= self.draw_cdmw_camera_commands(ui, column, actions),
                1 => self.draw_cdmw_show_options(ui, column),
                2 => self.draw_cdmw_display_modes(ui, column),
                _ => self.draw_cdmw_overlay_appearance(ui, column),
            },
        );
        cdmw_menu_note(ui, None, |ui| {
            if ui
                .button(crate::localization::tr("Keyboard Shortcuts..."))
                .clicked()
            {
                self.shortcut_editor.open = true;
                close = true;
            }
            if ui
                .button(crate::localization::tr("Viewport Shading"))
                .on_hover_text(crate::localization::tr(
                    "Lighting, environment, shadows and ground. The same panel opens from the viewport's top right corner.",
                ))
                .clicked()
            {
                self.viewport_shading_hud.open_after_click();
                close = true;
            }
        });
        close
    }

    fn draw_cdmw_camera_commands(
        &self,
        ui: &mut egui::Ui,
        column: &mut CdmwMenuColumn,
        actions: &mut Vec<UiAction>,
    ) -> bool {
        let before = actions.len();
        for (label, action, shortcut) in [
            ("Fit", UiAction::FrameAll, Shortcut::FrameAll),
            (
                "Frame Selected",
                UiAction::FrameSelected,
                Shortcut::FrameSelected,
            ),
            ("Orbit", UiAction::OrbitMode, Shortcut::Orbit),
        ] {
            let orbit = shortcut == Shortcut::Orbit;
            let row = CdmwMenuRow::new(label, true)
                .hint(self.shortcut_keymap.hint(shortcut))
                .selected(orbit && self.cdmw_orbit_mode);
            let mut response = column.row(ui, row);
            if orbit {
                response = response.on_hover_text(crate::localization::tr(
                    "Neutral navigation mode; edit gestures are inactive. RMB orbits, MMB pans, and the wheel zooms.",
                ));
            }
            if response.clicked() {
                actions.push(action);
            }
        }
        column.group(ui, "Look from");
        for (label, view, shortcut) in [
            ("Front", StandardView::Front, Shortcut::ViewFront),
            ("Back", StandardView::Back, Shortcut::ViewBack),
            ("Top", StandardView::Top, Shortcut::ViewTop),
            ("Bottom", StandardView::Bottom, Shortcut::ViewBottom),
            ("Left", StandardView::Left, Shortcut::ViewLeft),
            ("Right", StandardView::Right, Shortcut::ViewRight),
        ] {
            let row = CdmwMenuRow::new(label, true).hint(self.shortcut_keymap.hint(shortcut));
            if column.row(ui, row).clicked() {
                actions.push(UiAction::StandardView(view));
            }
        }
        let close = actions.len() > before;
        column.group(ui, "Turn");
        // Turning goes in steps, so the menu stays open for it.
        let turns = [
            ("Yaw -15°", -15.0, Shortcut::YawMinus15),
            ("Yaw +15°", 15.0, Shortcut::YawPlus15),
        ];
        let buttons = turns.map(|(label, _, _)| CdmwMenuRow::new(label, true));
        for (mut response, (_, degrees, shortcut)) in column
            .cells(ui, buttons.into(), None)
            .into_iter()
            .zip(turns)
        {
            if let Some(hint) = self.shortcut_tooltip(shortcut) {
                response = response.on_hover_text(hint);
            }
            if response.clicked() {
                actions.push(UiAction::OrbitYaw(degrees));
            }
        }
        close
    }

    fn draw_cdmw_show_options(&mut self, ui: &mut egui::Ui, column: &mut CdmwMenuColumn) {
        column
            .checkbox(ui, &mut self.show_normals, "Normals")
            .on_hover_text(crate::localization::tr("Shows short, sampled cyan lines pointing along vertex normals. These are direction guides, not bones or geometry."));
        column.checkbox(ui, &mut self.show_bounds, "Bounds");
        let bones_ready = !self.skeleton_overlay_lines.is_empty();
        ui.add_enabled_ui(bones_ready, |ui| {
            column
                .checkbox(ui, &mut self.show_bones, "Bones")
                .on_hover_text(crate::localization::tr(&self.cdmw_skeleton_overlay_reason))
                .on_disabled_hover_text(crate::localization::tr(
                    &self.cdmw_skeleton_overlay_reason,
                ));
        });
        column
            .checkbox(
                ui,
                &mut self.deformation_heatmap_enabled,
                "Persistent edit colours",
            )
            .on_hover_text(crate::localization::tr("Shows cumulative deformation from the loaded topology: green for a small change, yellow for a medium change, and red for a large change. Turning this off only hides the preview; it never changes or saves the material."));
        let mut grid = cdmw_screen_grid_visible(ui.ctx());
        if column
            .checkbox(ui, &mut grid, "Screen grid (overlay)")
            .on_hover_text(crate::localization::tr("Optional two-dimensional alignment guide. It is off by default because it is drawn above the mesh."))
            .changed()
        {
            set_cdmw_screen_grid_visible(ui.ctx(), grid);
        }
        // Also Shift+H; this works whatever the keyboard layout or focus.
        if column
            .checkbox(
                ui,
                &mut self.selection_highlight_hidden,
                "Hide selection highlight",
            )
            .on_hover_text(crate::localization::tr("Stops tinting the selected part so its material can be judged. The part stays selected. Shortcut: Shift+H."))
            .changed()
        {
            self.face_selection_overlay = None;
        }
    }

    /// A display mode this menu does not list falls back to Textured, and
    /// textured modes follow whether the textures are there.
    fn normalise_cdmw_display_mode(&mut self) {
        if self.view_mode != ViewMode::UvChecker
            && !CDMW_VIEW_MODES
                .iter()
                .any(|(mode, _)| *mode == self.view_mode)
        {
            self.view_mode = ViewMode::TexturedSolid;
        }
        self.follow_cdmw_texture_availability();
    }

    fn draw_cdmw_display_modes(&mut self, ui: &mut egui::Ui, column: &mut CdmwMenuColumn) {
        // Two short columns, read downwards, instead of one list of sixteen.
        let rows = CDMW_VIEW_MODES.len().div_ceil(2);
        let widths = [0, 1].map(|side| {
            CDMW_VIEW_MODES
                .iter()
                .skip(side * rows)
                .take(rows)
                .map(|(_, label)| CdmwMenuRow::new(label, true).natural_width(ui))
                .fold(0.0_f32, f32::max)
        });
        for index in 0..rows {
            let modes: Vec<_> = [index, rows + index]
                .into_iter()
                .filter_map(|index| CDMW_VIEW_MODES.get(index).copied())
                .collect();
            let buttons = modes
                .iter()
                .map(|(mode, label)| {
                    let islands = *label == "Island colors";
                    let enabled = (!cdmw_view_mode_needs_textures(*mode)
                        || self.cdmw_textured_mode_available)
                        && (!islands || self.cdmw_state["mesh_islands"]["color_faces"].is_array());
                    let active = self.view_mode == *mode
                        && (*mode != ViewMode::PartId || self.cdmw_island_colours == islands);
                    CdmwMenuRow::new(label, enabled).selected(active)
                })
                .collect();
            for (response, (mode, label)) in column
                .cells(ui, buttons, Some(&widths[..modes.len()]))
                .into_iter()
                .zip(modes)
            {
                if response
                    .on_disabled_hover_text(crate::localization::tr(
                        &self.cdmw_textured_mode_reason,
                    ))
                    .clicked()
                {
                    if label == "Island colors" {
                        self.set_cdmw_island_colours(true);
                    } else {
                        self.set_cdmw_display_mode(mode);
                    }
                }
            }
        }
        if !self.cdmw_textured_mode_available {
            ui.label(
                RichText::new(crate::localization::tr(&self.cdmw_textured_mode_reason))
                    .small()
                    .color(cdmw_warning_colour(ui)),
            );
        }
    }

    fn draw_cdmw_overlay_appearance(&mut self, ui: &mut egui::Ui, column: &mut CdmwMenuColumn) {
        let grid = cdmw_screen_grid_visible(ui.ctx());
        for (label, colour, enabled) in [
            ("Wire", &mut self.overlay_wire_colour, true),
            ("Vertices", &mut self.overlay_vertex_colour, true),
            ("Selection", &mut self.overlay_selection_colour, true),
            (
                "Live selection",
                &mut self.overlay_live_selection_colour,
                true,
            ),
            ("Background", &mut self.viewport_background_colour, true),
            ("Screen grid", &mut self.viewport_grid_colour, grid),
        ] {
            ui.add_enabled_ui(enabled, |ui| {
                column.labelled_right(ui, label, |ui| colour_controls(ui, colour));
            });
        }
        column.group(ui, "Size");
        for (label, value, range) in [
            ("Wire width", &mut self.overlay_wire_width, 0.5..=6.0),
            ("Vertex size", &mut self.overlay_vertex_size, 0.5..=10.0),
        ] {
            ui.add(numeric::slider(value, range).text(crate::localization::tr(label)));
        }
        column.fit(ui.spacing().interact_size.y * 8.0);
        if column
            .row(ui, CdmwMenuRow::new("Reset appearance", true))
            .clicked()
        {
            self.overlay_wire_colour = Color32::from_rgb(105, 125, 155);
            self.overlay_vertex_colour = Color32::from_gray(205);
            self.overlay_selection_colour = Color32::from_rgb(255, 145, 35);
            self.overlay_live_selection_colour = Color32::from_rgb(80, 190, 255);
            self.viewport_background_colour = Color32::from_rgb(6, 8, 10);
            self.viewport_grid_colour = Color32::from_rgb(42, 48, 58);
            self.overlay_wire_width = 1.2;
            self.overlay_vertex_size = 2.5;
            self.deformation_heatmap_enabled = true;
        }
    }

    /// How Finish saves the mesh, and every export. Returns true once a file or
    /// folder dialog was asked for.
    fn draw_cdmw_output_menu(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) -> bool {
        let comparing = self.cdmw_morph_comparison_active();
        cdmw_menu_card(ui, "How Finish saves", |ui| {
            ui.add_enabled_ui(!comparing, |ui| {
                self.draw_cdmw_output_policy(ui, actions, false);
            });
        });
        cdmw_menu_card(ui, "Export…", |ui| {
            self.draw_cdmw_export_buttons(ui, actions, comparing);
        });
        if !self.cdmw_returns_to_new_item() {
            cdmw_menu_card(ui, "Continue an exported package", |ui| {
                let enabled = state_bool(&self.cdmw_state, "authoring_enabled") && !comparing;
                if cdmw_tool_button_row(ui, "Open Package in CDMW...", enabled)
                    .on_disabled_hover_text(crate::localization::tr(if comparing {
                        "Turn outfit corrections back on to continue editing."
                    } else {
                        "This session is read-only; choose an editable output route first"
                    }))
                    .clicked()
                {
                    actions.push(UiAction::ChooseCdmwImportPackage);
                }
            });
        }
        actions.iter().any(|action| {
            matches!(
                action,
                UiAction::ChooseCdmwExport(_)
                    | UiAction::ChooseCdmwRigExport
                    | UiAction::ChooseCdmwFreeEdit
                    | UiAction::ChooseCdmwImportPackage
            )
        })
    }
    fn draw_cdmw_export_buttons(
        &self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        comparing: bool,
    ) {
        let ready = !self.cdmw_busy() && !comparing;
        let formats = [
            ("glb", "GLB (.glb)"),
            ("fbx", "FBX (.fbx)"),
            ("obj", "OBJ (.obj)"),
        ];
        let rows = formats.map(|(_, label)| CdmwMenuRow::new(label, ready));
        for (response, (format, _)) in cdmw_tool_row(ui, rows.into()).into_iter().zip(formats) {
            if response.clicked() {
                actions.push(UiAction::ChooseCdmwExport(format));
            }
        }
        ui.small(crate::localization::tr(
            "Keep the companion files to import your edits back into CDMW.",
        ));
        if self.cdmw_state.get("replacement").is_none() {
            return;
        }
        let rig_export = &self.cdmw_state["replacement"]["rig_export"];
        let ready = rig_export["available"].as_bool().unwrap_or(false);
        let response = cdmw_tool_button_row(ui, "Export Rig GLB…", ready && !self.cdmw_busy());
        if response.clicked() {
            actions.push(UiAction::ChooseCdmwRigExport);
        }
        if ready {
            response.on_hover_text(crate::localization::tr("Save this model with its game skeleton as GLB. Weight your new model to that skeleton in Blender, keep the bones where they are, then choose Import Replacement… and Keep Imported Weights."));
        } else if let Some(reason) = rig_export["reason"]
            .as_str()
            .filter(|reason| !reason.is_empty())
        {
            response.on_disabled_hover_text(crate::localization::tr(reason));
        }
    }
}
