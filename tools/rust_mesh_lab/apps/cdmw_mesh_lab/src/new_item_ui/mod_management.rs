//! Mod Management: its pages and the game folder in one row, the chosen page below.
//! Everything in it is drawn by the same controls as Create New Item.

use super::*;

#[cfg(test)]
#[path = "mod_management_tests.rs"]
mod tests;

/// The game folder's path gets this much room beside the pages' names.
const PATH_WIDTH: f32 = 340.0;

fn named<'a>(node: &'a Node, name: &str) -> Option<&'a Node> {
    if node.name == name {
        Some(node)
    } else {
        node.children.iter().find_map(|child| named(child, name))
    }
}

impl PresentationView {
    pub(super) fn mod_management(&mut self, ui: &mut Ui, root: &Node) {
        let Some(pages) = named(root, "mod_management_pages") else {
            self.errors
                .push("Mod Management has no page control".into());
            return;
        };
        let rect = ui.available_rect_before_wrap().shrink(look::GAP);
        let mut place = ui.new_child(
            egui::UiBuilder::new()
                .id_salt("mod-management")
                .max_rect(rect),
        );
        let ui = &mut place;
        self.management_header(ui, root, pages);
        ui.add_space(look::GAP - ui.spacing().item_spacing.y);
        // The bar of a running task stays at the bottom, whatever the page needs.
        let bar = named(root, "mod_management_operation_bar");
        let bar_height = bar.map_or(0.0, |bar| {
            estimate_height(ui, bar, ui.available_width()) + ui.spacing().item_spacing.y
        });
        let height = (bounded_height(ui) - bar_height).max(80.0);
        ui.allocate_ui_with_layout(
            Vec2::new(ui.available_width(), height),
            egui::Layout::top_down(egui::Align::Min),
            |ui| {
                egui::ScrollArea::vertical()
                    .id_salt((
                        "mod-management-page",
                        pages.number("selected", 0.0) as usize,
                    ))
                    .auto_shrink([false, false])
                    .max_height(height)
                    .show(ui, |ui| {
                        ui.set_max_height(height);
                        let bare = !pages.children.iter().any(holds_panels);
                        self.on_panel(ui, bare, |view, ui| {
                            if bare {
                                ui.set_min_height(bounded_height(ui));
                            }
                            view.column(ui, &pages.children);
                        });
                    });
            },
        );
        if let Some(bar) = bar {
            self.node(ui, bar);
        }
    }

    fn management_header(&mut self, ui: &mut Ui, root: &Node, pages: &Node) {
        let folder: Vec<_> = [
            "mod_management_game_label",
            "mod_management_game_folder",
            "mod_management_choose_game",
        ]
        .iter()
        .filter_map(|name| named(root, name))
        .collect();
        let gap = ui.spacing().item_spacing.x;
        let widths: Vec<f32> = folder
            .iter()
            .map(|node| match node.kind.as_str() {
                "text" => PATH_WIDTH,
                _ => minimum_width(ui, node),
            })
            .collect();
        let folder_width = widths.iter().sum::<f32>() + gap * widths.len() as f32;
        let tabs_width: f32 = pages
            .array("tabs")
            .iter()
            .filter(|tab| tab["visible"] != false)
            .map(|tab| mode_width(ui, tab["text"].as_str().unwrap_or("")) + gap)
            .sum();
        let beside = tabs_width + look::GAP + folder_width <= ui.available_width();
        let show_folder = |view: &mut Self, ui: &mut Ui| {
            let spare = ui.available_width() - folder_width;
            for (node, width) in folder.iter().zip(&widths) {
                let width = if node.kind == "text" && !beside {
                    (width + spare).max(60.0)
                } else {
                    *width
                };
                ui.push_id(&node.name, |ui| {
                    ui.allocate_ui_with_layout(
                        Vec2::new(width, control_height(ui)),
                        cell_layout(ui, node, width),
                        |ui| view.node(ui, node),
                    );
                });
            }
        };
        let row = if beside {
            egui::Layout::left_to_right(egui::Align::Center)
        } else {
            egui::Layout::left_to_right(egui::Align::Center).with_main_wrap(true)
        };
        ui.allocate_ui_with_layout(
            Vec2::new(ui.available_width(), control_height(ui)),
            row,
            |ui| {
                for (index, tab) in pages.array("tabs").iter().enumerate() {
                    if tab["visible"] == false {
                        continue;
                    }
                    let chosen = index == pages.number("selected", 0.0) as usize;
                    let mode = look::mode(ui, chosen, tab["text"].as_str().unwrap_or(""));
                    let response = ui.add_enabled(tab["enabled"] != false, mode);
                    if response.clicked() {
                        self.input(pages, "tab", json!(index));
                    }
                    self.record(ui, pages, &response);
                    response.on_hover_text(tab["tooltip"].as_str().unwrap_or(""));
                }
                if beside {
                    ui.add_space((ui.available_width() - folder_width).max(0.0));
                    show_folder(self, ui);
                }
            },
        );
        if !beside {
            ui.horizontal(|ui| show_folder(self, ui));
        }
    }
}

/// How wide a page's name is as one of the modes at the top.
pub(super) fn mode_width(ui: &Ui, text: &str) -> f32 {
    ui.painter()
        .layout_no_wrap(
            text.to_owned(),
            TextStyle::Button.resolve(ui.style()),
            ui.visuals().text_color(),
        )
        .size()
        .x
        + 2.0 * ui.spacing().button_padding.x
}
