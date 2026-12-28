//! Real egui widgets over the host's existing workflow controls.

use super::model::{ControlRect, Input, Node, Portal, State, rect_array};
use crate::look;
use egui::{Color32, FontId, RichText, TextStyle, Ui, Vec2};
use serde_json::{Value, json};
use std::collections::{BTreeMap, HashMap, HashSet};

#[cfg(test)]
#[path = "view_tests.rs"]
mod tests;

#[path = "mod_management.rs"]
mod mod_management;

#[derive(Default)]
pub struct PresentationView {
    pub inputs: Vec<Input>,
    pub rects: Vec<ControlRect>,
    pub portals: Vec<Portal>,
    pub errors: Vec<String>,
    edits: HashMap<String, EditText>,
    numbers: HashMap<String, (u64, f64)>,
    accepted_edits: HashMap<String, Value>,
    split_sizes: HashMap<String, (u64, Vec<f32>)>,
    /// The splits whose panes the user gave a size of their own.
    dragged_splits: HashSet<String>,
    table_focus: HashMap<String, egui::Id>,
    table_end_requests: HashMap<String, (Value, u64, u64)>,
    column_widths: HashMap<(String, u64), f32>,
    column_drag_origins: HashMap<(String, u64), (f32, f32)>,
    menu_positions: HashMap<String, egui::Pos2>,
    dialog_rects: HashMap<String, egui::Rect>,
    crop_origin: HashMap<String, egui::Pos2>,
    pub textures: HashMap<String, egui::TextureHandle>,
    strings: BTreeMap<String, String>,
    compact_depth: usize,
    /// How many panels surround what is drawn now. Only the outermost one has a tone of its own.
    panel_depth: usize,
    fixed_child_heights: HashMap<egui::Id, (u32, (u32, u32), u32, f32)>,
}

struct EditText {
    revision: u64,
    authority: String,
    value: String,
}

impl PresentationView {
    pub fn acknowledge(&mut self, input: &Input) {
        if matches!(input.action, "text" | "number" | "cell") {
            let value = if input.action == "cell" {
                input.value["text"].clone()
            } else {
                input.value.clone()
            };
            self.accepted_edits.insert(input.edit_key(), value);
        }
    }

    pub fn reject_edits(&mut self) {
        self.edits.clear();
        self.numbers.clear();
        self.accepted_edits.clear();
    }

    fn edit_text(&mut self, key: &str, revision: u64, authority: &str) -> String {
        let entry = self
            .edits
            .entry(key.to_owned())
            .or_insert_with(|| EditText {
                revision,
                authority: authority.to_owned(),
                value: authority.to_owned(),
            });
        if entry.revision != revision {
            if entry.authority != authority
                && self
                    .accepted_edits
                    .remove(key)
                    .as_ref()
                    .and_then(Value::as_str)
                    != Some(authority)
            {
                entry.value = authority.to_owned();
            }
            entry.authority = authority.to_owned();
            entry.revision = revision;
        }
        entry.value.clone()
    }

    /// The host can put another text back than the one typed: an emptied cell returns to its
    /// earlier number. Its text then stays the same, so only the typed one has to go, once the
    /// person has left the cell and the host has answered their last key. True when it went.
    fn take_back_text(&mut self, key: &str) -> bool {
        let Some(entry) = self.edits.get_mut(key) else {
            return false;
        };
        let answered = self.accepted_edits.get(key).and_then(Value::as_str);
        if entry.value == entry.authority || answered != Some(entry.value.as_str()) {
            return false;
        }
        entry.value.clone_from(&entry.authority);
        self.accepted_edits.remove(key);
        true
    }

    pub fn draw(&mut self, ui: &mut Ui, state: &State) {
        self.strings.clone_from(&state.strings);
        self.inputs.clear();
        self.rects.clear();
        self.portals.clear();
        self.errors.clear();
        ui.painter()
            .rect_filled(ui.max_rect(), 0.0, ui.visuals().panel_fill);
        if !state.unsupported.is_empty() {
            ui.colored_label(ui.visuals().error_fg_color,
                "This page contains controls that Create New Item cannot display. Please report the affected workflow.");
        }
        ui.add_enabled_ui(state.dialogs.is_empty() && !state.native_modal, |ui| {
            self.node(ui, &state.root)
        });
        if let Some(dialog) = state.dialogs.last() {
            if ui.input_mut(|input| input.consume_key(egui::Modifiers::NONE, egui::Key::Escape)) {
                self.input(dialog, "close_dialog", Value::Null);
            } else if !ui.ctx().egui_wants_keyboard_input()
                && ui.input_mut(|input| input.consume_key(egui::Modifiers::NONE, egui::Key::Enter))
                && let Some(button) = default_button(dialog)
            {
                self.input(button, "activate", Value::Null);
            }
        }
        for (index, dialog) in state.dialogs.iter().enumerate() {
            self.portals.clear();
            if dialog.kind == "menu" {
                let position = *self
                    .menu_positions
                    .entry(dialog.id.clone())
                    .or_insert_with(|| {
                        ui.input(|input| input.pointer.latest_pos())
                            .unwrap_or(ui.ctx().content_rect().center())
                    });
                let mut open = true;
                egui::Popup::new(
                    egui::Id::new((&dialog.id, "menu")),
                    ui.ctx().clone(),
                    position,
                    ui.layer_id(),
                )
                .kind(egui::PopupKind::Menu)
                .open_bool(&mut open)
                .layout(egui::Layout::top_down_justified(egui::Align::Min))
                .width(minimum_width(ui, dialog).min(ui.ctx().content_rect().width() - 24.0))
                .show(|ui| {
                    for child in &dialog.children {
                        self.menu_item(ui, child);
                    }
                });
                if !open && !self.inputs.iter().any(|input| input.action == "activate") {
                    self.input(dialog, "close_dialog", Value::Null);
                }
                continue;
            }
            let mut open = true;
            let mut width = (ui.ctx().content_rect().width() * 0.8).min(if dialog.flexible() {
                1000.0
            } else {
                520.0
            });
            let max_height = (ui.ctx().content_rect().height() - 96.0).max(200.0);
            let mut height = if dialog.flexible() {
                max_height
            } else {
                (estimate_height(ui, dialog, width) + 32.0).min(max_height)
            };
            let mut position = ui.ctx().content_rect().center() - Vec2::new(width, height) / 2.0;
            if let [x, y, w, h] = dialog.array("saved_rect")
                && let (Some(x), Some(y), Some(w), Some(h)) =
                    (x.as_f64(), y.as_f64(), w.as_f64(), h.as_f64())
                && [x, y, w, h].iter().all(|n| n.is_finite())
                && (120.0..=16000.0).contains(&w)
                && (80.0..=16000.0).contains(&h)
            {
                width = (w as f32)
                    .min(ui.ctx().content_rect().width() - 24.0)
                    .max(120.0);
                height = (h as f32).min(max_height);
                position = egui::pos2(x as f32, y as f32);
            }
            let mut actions = Vec::new();
            let body = dialog_body(dialog, &mut actions);
            let frame = egui::Frame::window(ui.style()).fill(ui.visuals().panel_fill);
            let response = egui::Window::new(&dialog.label)
                .frame(frame)
                .id(egui::Id::new((&dialog.id, "dialog")))
                .open(&mut open)
                .collapsible(false)
                .resizable(true)
                .default_size(Vec2::new(width, height))
                .default_pos(position)
                .max_height(max_height)
                .show(ui.ctx(), |ui| {
                    ui.add_enabled_ui(index + 1 == state.dialogs.len(), |ui| {
                        let footer = if actions.is_empty() {
                            0.0
                        } else {
                            actions
                                .iter()
                                .map(|action| estimate_height(ui, action, ui.available_width()))
                                .sum::<f32>()
                                + 16.0
                        };
                        let height = (if dialog.flexible() {
                            bounded_height(ui)
                        } else {
                            max_height
                        } - footer)
                            .max(0.0);
                        let area = egui::ScrollArea::vertical()
                            .id_salt((&dialog.id, "body"))
                            .min_scrolled_height(0.0)
                            .max_height(height)
                            .auto_shrink([false, !dialog.flexible()]);
                        steady_scroll(ui, (&dialog.id, "bar"), area, |ui| {
                            if let Some(body) = &body {
                                self.column(ui, &body.children);
                            }
                        });
                        if !actions.is_empty() {
                            ui.separator();
                        }
                        for action in &actions {
                            let width = minimum_width(ui, action).min(ui.available_width());
                            let height = estimate_height(ui, action, width);
                            // A full-height footer keeps spare estimated window height
                            // alive. Allocate only the actions so the dialog can shrink.
                            ui.allocate_ui_with_layout(
                                Vec2::new(ui.available_width(), height),
                                egui::Layout::right_to_left(egui::Align::Min),
                                |ui| {
                                    ui.allocate_ui_with_layout(
                                        Vec2::new(width, control_height(ui)),
                                        egui::Layout::top_down(egui::Align::Min),
                                        |ui| self.node(ui, action),
                                    );
                                },
                            );
                        }
                    });
                });
            if let Some(response) = response {
                let rect = response.response.rect;
                let previous = self.dialog_rects.insert(dialog.id.clone(), rect);
                if previous.is_some_and(|previous| previous != rect)
                    && ui.input(|input| input.pointer.any_down() || input.pointer.any_released())
                {
                    self.input(
                        dialog,
                        "resize_dialog",
                        json!([
                            rect.min.x.round() as i32,
                            rect.min.y.round() as i32,
                            rect.width().max(120.0).round() as u32,
                            rect.height().max(80.0).round() as u32
                        ]),
                    );
                }
            }
            if !open {
                self.input(dialog, "close_dialog", Value::Null);
            }
        }
        // Headers and dialog actions are drawn before their fields. Complete
        // edits first, as Qt does on focus loss, before an action hides them.
        self.inputs.sort_by_key(|input| match input.action {
            "text" | "number" | "cell" => 0,
            "finish_edit" | "submit" => 1,
            _ => 2,
        });
        // Native preview HWNDs sit above this egui surface. Punch only the
        // floating-menu/tooltip regions out of them so popups remain visible
        // and receive clicks even when they extend across the viewport.
        let occlusions: Vec<_> = ui.memory(|memory| {
            memory
                .areas()
                .visible_layer_ids()
                .into_iter()
                .filter(|layer| {
                    matches!(layer.order, egui::Order::Foreground | egui::Order::Tooltip)
                })
                .filter_map(|layer| memory.area_rect(layer.id))
                .map(rect_array)
                .collect()
        });
        for portal in &mut self.portals {
            portal.occlusions.clone_from(&occlusions);
        }
        self.menu_positions
            .retain(|id, _| state.dialogs.iter().any(|dialog| dialog.id == *id));
    }

    fn input(&mut self, node: &Node, action: &'static str, value: Value) {
        if !node.id.is_empty() {
            self.inputs.push(Input::new(node, action, value));
        }
    }

    fn tr(&self, key: &str, source: &str) -> String {
        self.strings
            .get(key)
            .cloned()
            .unwrap_or_else(|| source.to_owned())
    }

    fn record(&mut self, ui: &Ui, node: &Node, response: &egui::Response) {
        if !node.tooltip.is_empty() {
            response
                .clone()
                .on_hover_text(&node.tooltip)
                .on_disabled_hover_text(&node.tooltip);
        }
        if !node.id.is_empty() {
            self.rects.push(ControlRect {
                id: node.id.clone(),
                kind: node.kind.clone(),
                label: node.label.clone(),
                rect: rect_array(response.rect),
                clip: rect_array(ui.clip_rect()),
                enabled: ui.is_enabled() && node.enabled,
            });
        }
    }

    pub fn node(&mut self, ui: &mut Ui, node: &Node) {
        let key = if node.id.is_empty() {
            format!("{}-{}", node.kind, node.name)
        } else {
            node.id.clone()
        };
        ui.push_id(key, |ui| {
            if ui.is_enabled() && !node.enabled {
                ui.add_enabled_ui(false, |ui| self.control(ui, node));
            } else {
                self.control(ui, node);
            }
        });
    }

    fn control(&mut self, ui: &mut Ui, node: &Node) {
        if node.name == "mod_management_workspace" {
            self.mod_management(ui, node);
            return;
        }
        let response = match node.kind.as_str() {
            "workspace" => {
                self.workspace(ui, node);
                None
            }
            "column" | "dialog" => {
                self.column(ui, &node.children);
                None
            }
            "row" => {
                self.row(ui, &node.children);
                None
            }
            "grid" => {
                self.grid(ui, node);
                None
            }
            "split" => {
                // A split owns full-height panes even inside a scrolling page.
                // Only an inspector's own scroll area should compact its lists.
                let compact_depth = self.compact_depth;
                self.compact_depth = 0;
                self.split(ui, node);
                self.compact_depth = compact_depth;
                None
            }
            "scroll" => {
                let height = bounded_height(ui);
                let area = egui::ScrollArea::vertical()
                    .auto_shrink([false, false])
                    .id_salt("scroll")
                    .max_height(height);
                let content = steady_scroll(ui, "scroll-bar", area, |ui| {
                    ui.set_max_height(height);
                    self.compact_depth += 1;
                    self.column(ui, &node.children);
                    self.compact_depth -= 1;
                    ui.min_rect().height()
                });
                if node.flag("fit_rows") {
                    let id = scroll_content_id(node);
                    let before = ui.data(|data| data.get_temp::<f32>(id));
                    if before.is_none_or(|before| (before - content).abs() > 0.5) {
                        ui.data_mut(|data| data.insert_temp(id, content));
                        ui.ctx().request_repaint();
                    }
                }
                None
            }
            "group" => {
                self.group(ui, node);
                None
            }
            "steps" => {
                self.steps(ui, node);
                None
            }
            "tabs" => {
                self.tabs(ui, node);
                None
            }
            "button" | "action" => Some(self.button(ui, node)),
            "check" | "radio" => {
                let mut checked = node.flag("checked");
                let response = if node.kind == "radio" {
                    look::radio(ui, checked, &node.label)
                } else {
                    look::checkbox(ui, &mut checked, &node.label)
                };
                if response.clicked() {
                    self.input(
                        node,
                        "toggle",
                        json!(if node.kind == "radio" { true } else { checked }),
                    );
                }
                Some(response)
            }
            "text" => Some(self.text(ui, node)),
            "number" | "slider" => {
                let authority = node.number("value", 0.0);
                let entry = self
                    .numbers
                    .entry(node.id.clone())
                    .or_insert((node.revision, authority));
                if entry.0 != node.revision {
                    if self
                        .accepted_edits
                        .remove(&node.id)
                        .as_ref()
                        .and_then(Value::as_f64)
                        != Some(authority)
                    {
                        entry.1 = authority;
                    }
                    entry.0 = node.revision;
                }
                let mut value = entry.1;
                let min = node.number("minimum", -1e12);
                let max = node.number("maximum", 1e12);
                let response = if node.kind == "slider" {
                    let previous_width = ui.spacing().slider_width;
                    ui.spacing_mut().slider_width = ui.available_width().clamp(110.0, 220.0);
                    let response = ui.add(
                        egui::Slider::new(&mut value, min..=max)
                            .step_by(node.number("step", 1.0))
                            .show_value(false)
                            .integer(),
                    );
                    ui.spacing_mut().slider_width = previous_width;
                    response
                } else {
                    ui.add_enabled_ui(!node.flag("readonly"), |ui| {
                        look::as_field(ui);
                        let size =
                            Vec2::new(ui.available_width().min(NUMBER_WIDTH), control_height(ui));
                        ui.spacing_mut().interact_size = size;
                        ui.allocate_ui_with_layout(
                            size,
                            egui::Layout::left_to_right(egui::Align::Center)
                                .with_main_justify(true)
                                .with_main_align(egui::Align::Min),
                            |ui| {
                                ui.add(
                                    egui::DragValue::new(&mut value)
                                        .range(min..=max)
                                        .update_while_editing(node.flag("keyboard_tracking"))
                                        .speed(node.number("step", 1.0))
                                        .max_decimals(node.number("decimals", 0.0) as usize)
                                        .custom_formatter(|value, _| {
                                            if value == min && !node.text("special").is_empty() {
                                                node.text("special").to_owned()
                                            } else {
                                                format!(
                                                    "{:.*}",
                                                    node.number("decimals", 0.0) as usize,
                                                    value
                                                )
                                            }
                                        })
                                        .prefix(node.text("prefix"))
                                        .suffix(node.text("suffix")),
                                )
                            },
                        )
                        .inner
                    })
                    .inner
                };
                if response.changed() {
                    self.numbers.insert(node.id.clone(), (node.revision, value));
                    self.input(node, "number", json!(value));
                }
                if response.lost_focus() || response.drag_stopped() {
                    self.input(node, "finish_edit", Value::Null);
                }
                Some(response)
            }
            "choice" => {
                self.choice(ui, node);
                None
            }
            "table" => {
                self.table(ui, node);
                None
            }
            "label" if node.text("text").is_empty() && node.text("image").is_empty() => None,
            "label" => Some(self.label(ui, node)),
            "image_crop" => Some(self.image_crop(ui, node)),
            "picture" => Some(self.picture(ui, node)),
            "separator" => Some(ui.separator()),
            "progress" => {
                if node.flag("indeterminate") {
                    let text = node.text("text");
                    Some(
                        ui.horizontal(|ui| {
                            ui.spinner();
                            if !text.is_empty() {
                                ui.label(text);
                            }
                        })
                        .response,
                    )
                } else {
                    Some(self.progress_bar(ui, node))
                }
            }
            "viewport" => {
                let size = Vec2::new(
                    ui.available_width().max(80.0),
                    bounded_height(ui).max(180.0),
                );
                let (rect, response) = ui.allocate_exact_size(size, egui::Sense::hover());
                ui.painter()
                    .rect_filled(rect, 4.0, ui.visuals().extreme_bg_color);
                self.portals.push(Portal {
                    id: node.id.clone(),
                    rect: rect_array(rect),
                    clip: rect_array(ui.clip_rect()),
                    occlusions: Vec::new(),
                });
                Some(response)
            }
            "menu" => {
                for child in &node.children {
                    self.menu_item(ui, child);
                }
                None
            }
            unknown => {
                self.errors
                    .push(format!("Unsupported control {unknown}: {}", node.name));
                Some(ui.colored_label(
                    ui.visuals().error_fg_color,
                    format!("Unsupported control: {unknown}"),
                ))
            }
        };
        if let Some(response) = response {
            self.record(ui, node, &response);
        }
    }

    fn workspace(&mut self, ui: &mut Ui, node: &Node) {
        let rect = ui.available_rect_before_wrap().shrink(look::GAP);
        let slot = |name: &str| node.children.iter().find(|child| child.slot == name);
        let button_width = |name: &str| slot(name).map_or(0.0, |node| minimum_width(ui, node));
        let (back_width, next_width) = (button_width("back"), button_width("next"));
        let gap = ui.spacing().item_spacing.x;
        let controls_width = back_width + next_width + gap;
        // The steps and the way forward share the top row, as on every other page. Only
        // when they do not fit beside each other do the buttons get a row at the bottom.
        let steps_width = slot("header").map_or(0.0, |node| steps_width(ui, node));
        let beside = slot("header").is_some()
            && steps_width + 2.0 * look::GAP + controls_width <= rect.width();
        let mut top = rect.top();
        let mut controls = egui::Rect::NOTHING;
        for name in ["notice", "header"] {
            if let Some(child) = slot(name) {
                let right = if name == "header" && beside {
                    controls = egui::Rect::from_min_size(
                        egui::pos2(rect.right() - controls_width, top),
                        Vec2::new(controls_width, control_height(ui)),
                    );
                    controls.left() - look::GAP
                } else {
                    rect.right()
                };
                let mut header = ui.new_child(egui::UiBuilder::new().id_salt(name).max_rect(
                    egui::Rect::from_min_max(
                        egui::pos2(rect.left(), top),
                        egui::pos2(right, rect.bottom()),
                    ),
                ));
                self.node(&mut header, child);
                top = header.min_rect().bottom() + look::GAP;
            }
        }
        let mut body_bottom = rect.bottom();
        if !beside {
            controls = egui::Rect::from_min_max(
                egui::pos2(rect.left(), rect.bottom() - control_height(ui)),
                rect.right_bottom(),
            );
            body_bottom = (controls.top() - look::GAP).max(top + 80.0);
        }
        let body_rect = egui::Rect::from_min_max(
            egui::pos2(rect.left(), top),
            egui::pos2(rect.right(), body_bottom),
        );
        if let Some(body) = slot("body") {
            let mut body_ui = ui.new_child(
                egui::UiBuilder::new()
                    .id_salt("workspace-body")
                    .max_rect(body_rect),
            );
            body_ui.set_clip_rect(body_rect.intersect(ui.clip_rect()));
            // The outer scroll is a safety net for short windows and enlarged
            // fonts. The page's own tables/inspectors retain their own scrolling.
            let area = egui::ScrollArea::vertical()
                .id_salt("page-overflow")
                .auto_shrink([false, false])
                .max_height(body_rect.height());
            steady_scroll(&mut body_ui, "page-bar", area, |ui| {
                ui.set_max_height(body_rect.height());
                let bare = !holds_panels(body) && !has_page_names(body);
                self.on_panel(ui, bare, |view, ui| {
                    // The page's one panel reaches down to the foot of the window.
                    if bare {
                        ui.set_min_height(bounded_height(ui));
                    }
                    view.node(ui, body);
                });
            });
        }
        let next_left = controls.right() - next_width;
        let back_left = if beside {
            next_left - gap - back_width
        } else {
            controls.left()
        };
        for (name, left, right) in [
            // The numbered steps beside the buttons already say which step this is.
            ("hint", back_left + back_width + gap, next_left - gap),
            ("back", back_left, back_left + back_width),
            ("next", next_left, controls.right()),
        ] {
            if let Some(child) = slot(name).filter(|_| name != "hint" || !beside) {
                let mut place = ui.new_child(
                    egui::UiBuilder::new()
                        .id_salt(name)
                        .max_rect(egui::Rect::from_min_max(
                            egui::pos2(left, controls.top()),
                            egui::pos2(right, controls.bottom()),
                        ))
                        .layout(egui::Layout::left_to_right(egui::Align::Center)),
                );
                if name == "hint" {
                    let weak = place.visuals().weak_text_color();
                    place.visuals_mut().override_text_color = Some(weak);
                }
                self.node(&mut place, child);
            }
        }
        ui.advance_cursor_after_rect(rect);
    }

    fn progress_bar(&self, ui: &mut Ui, node: &Node) -> egui::Response {
        let min = node.number("minimum", 0.0);
        let max = node.number("maximum", 100.0);
        let fraction = if max > min {
            ((node.number("value", min) - min) / (max - min)).clamp(0.0, 1.0) as f32
        } else {
            0.0
        };
        let text = node.text("text");
        let show_text = progress_text_visible(node);
        let height = progress_height(ui, node);
        let (rect, response) = ui.allocate_exact_size(
            Vec2::new(ui.available_width().max(48.0), height),
            egui::Sense::hover(),
        );
        if ui.is_rect_visible(rect) {
            let radius = (height * 0.5).min(4.0);
            let painter = ui.painter();
            painter.rect_filled(rect, radius, ui.visuals().widgets.inactive.bg_fill);
            painter.rect_stroke(
                rect,
                radius,
                ui.visuals().widgets.noninteractive.bg_stroke,
                egui::StrokeKind::Inside,
            );
            let inner = rect.shrink(1.0);
            let fill_rect = if fraction > 0.0 && inner.width() > 0.0 && inner.height() > 0.0 {
                let fill_width =
                    (inner.width() * fraction).clamp(2.0_f32.min(inner.width()), inner.width());
                let fill_rect =
                    egui::Rect::from_min_size(inner.min, Vec2::new(fill_width, inner.height()));
                painter.with_clip_rect(inner).rect_filled(
                    fill_rect,
                    (radius - 1.0).max(0.0),
                    ui.visuals().selection.bg_fill,
                );
                Some(fill_rect)
            } else {
                None
            };
            if show_text {
                let galley = painter.layout_no_wrap(
                    text.to_owned(),
                    TextStyle::Button.resolve(ui.style()),
                    ui.visuals().text_color(),
                );
                let text_pos = rect.center() - galley.size() * 0.5;
                painter.with_clip_rect(rect).galley(
                    text_pos,
                    galley.clone(),
                    ui.visuals().text_color(),
                );
                if let Some(fill_rect) = fill_rect {
                    painter.with_clip_rect(fill_rect.intersect(rect)).galley(
                        text_pos,
                        galley,
                        ui.visuals().selection.stroke.color,
                    );
                }
            }
        }
        response
    }

    fn column(&mut self, ui: &mut Ui, children: &[Node]) {
        // A row whose buttons are all hidden leaves no gap behind.
        let (places, children): (Vec<usize>, Vec<&Node>) = children
            .iter()
            .enumerate()
            .filter(|(_, child)| !is_blank(child))
            .unzip();
        if children.is_empty() {
            return;
        }
        let compact = self.compact_depth > 0;
        let flexible = |node: &Node| {
            if compact {
                has_stretched_editor(node)
            } else {
                layout_flexible(node)
            }
        };
        if !children.iter().any(|child| flexible(child)) {
            for (index, node) in children.iter().enumerate() {
                ui.push_id(places[index], |ui| self.part(ui, node));
            }
            return;
        }
        let spacing = ui.spacing().item_spacing.y;
        let available_width = ui.available_width();
        let width_px = available_width.round().max(0.0) as u32;
        let style_key = (
            (ui.text_style_height(&TextStyle::Body) * 10.0).round() as u32,
            (spacing * 10.0).round() as u32,
        );
        let is_flexible: Vec<bool> = children.iter().map(|child| flexible(child)).collect();
        let mut estimated_px = vec![0u32; children.len()];
        let mut reserved = vec![0.0f32; children.len()];
        let mut cache_ids = Vec::with_capacity(children.len());
        let weights: Vec<f32> = children
            .iter()
            .enumerate()
            .map(|(index, node)| {
                let id = ui.id().with((index, &node.id, &node.name));
                cache_ids.push(id);
                if is_flexible[index] {
                    node.stretch.max(1) as f32
                } else {
                    let estimated = estimate_height(ui, node, available_width);
                    let est_px = (estimated * 10.0).round().max(0.0) as u32;
                    estimated_px[index] = est_px;
                    reserved[index] = self
                        .fixed_child_heights
                        .get(&id)
                        .filter(|(w, sk, ep, _)| {
                            *w == width_px && *sk == style_key && *ep == est_px
                        })
                        .map_or(estimated, |(_, _, _, actual)| *actual);
                    0.0
                }
            })
            .collect();
        if self.fixed_child_heights.len() > 512 {
            self.fixed_child_heights.clear();
        }
        // The last panel of a page reaches down to the foot of the window.
        let foot = (self.panel_depth == 0).then(|| children.len() - 1);
        let most: Vec<Option<f32>> = children
            .iter()
            .enumerate()
            .map(|(index, node)| {
                (is_flexible[index] && foot != Some(index))
                    .then(|| most_height(ui, node, available_width))
                    .flatten()
            })
            .collect();
        let mut saw_flexible = false;
        for (index, node) in children.iter().enumerate() {
            if is_flexible[index] {
                saw_flexible = true;
                let remaining_fixed: f32 = ((index + 1)..children.len())
                    .filter(|&j| !is_flexible[j])
                    .map(|j| reserved[j])
                    .sum();
                let remaining_visible = ((index + 1)..children.len())
                    .filter(|&j| is_flexible[j] || reserved[j] > 0.0)
                    .count();
                let remaining_gaps = spacing * remaining_visible as f32;
                let available_for_flex =
                    (bounded_height(ui) - remaining_fixed - remaining_gaps).max(0.0);
                let height = shares(available_for_flex, &weights[index..], &most[index..])[0];
                ui.push_id(places[index], |ui| {
                    ui.allocate_ui_with_layout(
                        Vec2::new(ui.available_width(), height),
                        egui::Layout::top_down(egui::Align::Min),
                        |ui| self.part(ui, node),
                    );
                });
            } else {
                let before_bottom = ui.min_rect().bottom();
                let start_y = ui.cursor().top();
                ui.push_id(places[index], |ui| self.part(ui, node));
                let after_bottom = ui.min_rect().bottom();
                let actual = if after_bottom > before_bottom {
                    (after_bottom - start_y).max(0.0)
                } else {
                    0.0
                };
                self.fixed_child_heights.insert(
                    cache_ids[index],
                    (width_px, style_key, estimated_px[index], actual),
                );
                if saw_flexible && (actual - reserved[index]).abs() > 0.5 {
                    ui.ctx().request_repaint();
                }
            }
        }
    }

    /// One part of a column. A section's title goes over the whole width of its section.
    fn part(&mut self, ui: &mut Ui, node: &Node) {
        if node.kind == "label" && node.name == "SectionTitle" && !node.text("text").is_empty() {
            let title = look::title(ui, node.text("text"));
            let response = look::heading(ui, |ui| ui.add(egui::Label::new(title).truncate()));
            self.record(ui, node, &response);
        } else if node.name.ends_with("_card_toggle") && is_fold(&node.label) {
            self.fold(ui, node);
        } else {
            self.node(ui, node);
        }
    }

    /// The title of a section that opens and closes: the whole band is the button.
    fn fold(&mut self, ui: &mut Ui, node: &Node) {
        let words = node
            .label
            .trim_start_matches(['▸', '▾', '▶', '▼'])
            .trim_start();
        let open = node.label.starts_with(['▾', '▼']);
        let top = ui.cursor().min;
        let title = look::title(ui, words);
        look::heading(ui, |ui| {
            look::fold_arrow(ui, open, 14.0);
            ui.add(egui::Label::new(title).selectable(false).truncate())
        });
        let band =
            egui::Rect::from_min_size(top, Vec2::new(ui.available_width(), control_height(ui)));
        let response = ui.interact(band, ui.id().with("fold"), egui::Sense::click());
        if response.hovered() {
            ui.painter().rect_stroke(
                band,
                f32::from(look::RADIUS),
                ui.visuals().widgets.hovered.bg_stroke,
                egui::StrokeKind::Inside,
            );
        }
        self.record(ui, node, &response);
        if response.clicked() {
            self.input(node, "activate", Value::Null);
        }
    }

    fn row(&mut self, ui: &mut Ui, children: &[Node]) {
        if children.len() == 1 {
            self.node(ui, &children[0]);
            return;
        }
        let minimum: f32 = children
            .iter()
            .map(|node| minimum_width(ui, node))
            .sum::<f32>()
            + ui.spacing().item_spacing.x * children.len().saturating_sub(1) as f32;
        if minimum > ui.available_width() && children.len() > 1 {
            let mut start = 0;
            let mut used = 0.0;
            for (index, child) in children.iter().enumerate() {
                let width = minimum_width(ui, child);
                if index > start
                    && used + ui.spacing().item_spacing.x + width > ui.available_width()
                {
                    ui.push_id(start, |ui| self.row(ui, &children[start..index]));
                    start = index;
                    used = 0.0;
                }
                used += width
                    + if index > start {
                        ui.spacing().item_spacing.x
                    } else {
                        0.0
                    };
            }
            ui.push_id(start, |ui| self.row(ui, &children[start..]));
            return;
        }
        let mut extra = (ui.available_width() - minimum).max(0.0);
        // Free room goes to a long line of words first, so that it need not break.
        let unbroken: Vec<f32> = children
            .iter()
            .map(|child| match child.kind.as_str() {
                "label" => (label_width(ui, child) - minimum_width(ui, child)).max(0.0),
                _ => 0.0,
            })
            .collect();
        let missing = unbroken.iter().sum::<f32>();
        let widened = missing > 0.0 && missing <= extra;
        if widened {
            extra -= missing;
        }
        // A field stops where its words do not need more; the next part gets what is left.
        let growth: Vec<f32> = children
            .iter()
            .map(|child| f32::from(u8::from(row_child_grows(child))))
            .collect();
        let most: Vec<Option<f32>> = children
            .iter()
            .map(|child| {
                field_width(ui, child).map(|most| (most - minimum_width(ui, child)).max(0.0))
            })
            .collect();
        let grown = shares(extra, &growth, &most);
        let height = control_height(ui);
        let beside_panels = children.iter().any(holds_panels);
        ui.horizontal_top(|ui| {
            for (index, child) in children.iter().enumerate() {
                let width = minimum_width(ui, child)
                    + if widened { unbroken[index] } else { 0.0 }
                    + grown[index];
                ui.push_id(index, |ui| {
                    ui.allocate_ui_with_layout(
                        Vec2::new(
                            width,
                            if layout_flexible(child) && self.compact_depth == 0 {
                                bounded_height(ui)
                            } else {
                                height
                            },
                        ),
                        cell_layout(ui, child, width),
                        |ui| {
                            ui.set_min_width(width);
                            // A column beside a panel is a panel too.
                            let bare = beside_panels
                                && matches!(child.kind.as_str(), "column" | "tabs" | "scroll")
                                && !holds_panels(child)
                                && !has_page_names(child);
                            self.on_panel(ui, bare, |view, ui| view.node(ui, child));
                        },
                    );
                });
            }
        });
    }

    fn grid(&mut self, ui: &mut Ui, node: &Node) {
        let mut rows: BTreeMap<i32, Vec<Node>> = BTreeMap::new();
        let column_count = node
            .children
            .iter()
            .map(|child| {
                let cell = child.cell.unwrap_or([0, 0, 1, 1]);
                cell[1] + cell[3]
            })
            .max()
            .unwrap_or(1)
            .max(1) as usize;
        let spacing = ui.spacing().item_spacing.x;
        let width = (ui.available_width() - spacing * (column_count - 1) as f32).max(80.0);
        let mut widths = vec![width / column_count as f32; column_count];
        // Qt message boxes use spacer-only columns around their icon. Those
        // spacers must not become equal-width blank columns in the projection.
        let mut occupied = vec![false; column_count];
        let mut icons = vec![None; column_count];
        for child in &node.children {
            let cell = child.cell.unwrap_or([0, 0, 1, 1]);
            let start = cell[1].max(0) as usize;
            let end = (start + cell[3].max(1) as usize).min(column_count);
            occupied[start..end].fill(true);
            if cell[3] == 1
                && child.kind == "label"
                && child.text("text").is_empty()
                && let Some(texture) = self.textures.get(child.text("image"))
            {
                icons[start] = Some(texture.size_vec2().x.min(64.0));
            }
        }
        if occupied.contains(&false) || icons.iter().any(Option::is_some) {
            let fixed = icons.iter().flatten().sum::<f32>();
            let growing = occupied
                .iter()
                .zip(&icons)
                .filter(|(used, icon)| **used && icon.is_none())
                .count()
                .max(1);
            for column in 0..column_count {
                widths[column] = if !occupied[column] {
                    0.0
                } else {
                    icons[column].unwrap_or((width - fixed).max(0.0) / growing as f32)
                };
            }
        }
        if !node.flag("form")
            && node
                .children
                .iter()
                .all(|child| matches!(child.kind.as_str(), "button" | "label" | "check" | "radio"))
        {
            let mut compact = vec![0.0f32; column_count];
            for child in &node.children {
                let cell = child.cell.unwrap_or([0, 0, 1, 1]);
                if cell[3] == 1 {
                    let column = cell[1].max(0) as usize;
                    compact[column] = compact[column].max(minimum_width(ui, child));
                }
            }
            if compact.iter().all(|length| *length > 0.0) && compact.iter().sum::<f32>() <= width {
                widths = compact;
            }
        }
        if node.flag("form") && column_count == 2 && width >= FORM_WIDTH {
            widths[0] = node
                .children
                .iter()
                .filter(|child| child.cell.is_some_and(|cell| cell[1] == 0 && cell[3] == 1))
                .map(|child| minimum_width(ui, child))
                .fold(if width < 400.0 { 60.0 } else { 90.0 }, f32::max)
                .min(width * 0.45);
            widths[1] = width - widths[0];
        }
        for child in &node.children {
            rows.entry(child.cell.unwrap_or([0, 0, 1, 1])[0])
                .or_default()
                .push(child.clone());
        }
        for (index, mut cells) in rows {
            cells.sort_by_key(|cell| cell.cell.unwrap_or([0, 0, 1, 1])[1]);
            ui.push_id(index, |ui| {
                if node.flag("form") && width < FORM_WIDTH {
                    self.column(ui, &cells);
                    return;
                }
                if column_count >= 5
                    && width < 600.0
                    && cells.len() >= 5
                    && cells[0].kind == "label"
                {
                    self.node(ui, &cells[0]);
                    let fields = &cells[1..];
                    let unit = (width - spacing * fields.len().saturating_sub(1) as f32)
                        / fields
                            .iter()
                            .map(|child| if child.kind == "label" { 1.0 } else { 4.0 })
                            .sum::<f32>();
                    ui.horizontal_top(|ui| {
                        for child in fields {
                            let length = unit * if child.kind == "label" { 1.0 } else { 4.0 };
                            ui.allocate_ui_with_layout(
                                Vec2::new(length, control_height(ui)),
                                cell_layout(ui, child, length),
                                |ui| self.node(ui, child),
                            );
                        }
                    });
                    return;
                }
                ui.horizontal_top(|ui| {
                    let mut column = 0;
                    for child in &cells {
                        let cell = child.cell.unwrap_or([0, 0, 1, 1]);
                        let start = cell[1].max(0) as usize;
                        if start > column {
                            ui.add_space(
                                widths[column..start].iter().sum::<f32>()
                                    + spacing * (start - column) as f32,
                            );
                        }
                        let end = (start + cell[3].max(1) as usize).min(column_count);
                        let cell_width = widths[start..end].iter().sum::<f32>()
                            + spacing * (end - start - 1) as f32;
                        ui.allocate_ui_with_layout(
                            Vec2::new(cell_width, control_height(ui)),
                            cell_layout(ui, child, cell_width),
                            |ui| {
                                ui.set_min_width(cell_width);
                                // A form's captions are quieter than the values beside them.
                                if node.flag("form") && start == 0 && child.kind == "label" {
                                    let weak = ui.visuals().weak_text_color();
                                    ui.visuals_mut().override_text_color = Some(weak);
                                }
                                self.node(ui, child);
                            },
                        );
                        column = end;
                    }
                });
            });
        }
    }

    fn split(&mut self, ui: &mut Ui, node: &Node) {
        let model_workspace = node.name == MODEL_WORKSPACE;
        // Some splits choose the direction by the room they have, whatever Qt's says.
        let beside = node.number("beside", 0.0) as f32;
        let beside_view = node.flag("beside_view") && node.children.len() == 2;
        let own_direction = beside > 0.0 || beside_view;
        let horizontal = if beside_view {
            let room = Vec2::new(ui.available_width(), bounded_height(ui).max(240.0));
            let (width, height) = list_beside_view(ui, node, room);
            (room.x - width).min(room.y) >= room.x.min(room.y - height)
        } else if beside > 0.0 {
            ui.available_width() >= beside
        } else {
            panes_beside(node)
        };
        if node.children.len() < 2 {
            self.column(ui, &node.children);
            return;
        }
        // Beside each other the panes need more room the larger the text is.
        let text_scale = (TextStyle::Body.resolve(ui.style()).size / 14.0).clamp(1.0, 1.5);
        // A view needs less room beside a panel that keeps its width than two panes that share it.
        let kept_width: f32 = kept_panes(node).iter().map(|(_, width)| width).sum();
        let least = if kept_width > 0.0 {
            (kept_width + 320.0).min(760.0)
        } else {
            760.0
        };
        if !own_direction && horizontal && ui.available_width() < least * text_scale {
            let height = bounded_height(ui).max(240.0);
            let area = egui::ScrollArea::vertical()
                .id_salt("stacked-panes")
                .auto_shrink([false, false])
                .max_height(height);
            steady_scroll(ui, "stacked-bar", area, |ui| {
                // A narrow package list gives its place to the details that were asked for.
                let covered = usize::from(node.name == "retrofit_content_splitter");
                for (index, child) in node.children.iter().enumerate().skip(covered) {
                    let pane_height = estimate_height(ui, child, ui.available_width())
                        .clamp(260.0, height.max(360.0));
                    ui.push_id(index, |ui| {
                        ui.allocate_ui_with_layout(
                            Vec2::new(ui.available_width(), pane_height),
                            egui::Layout::top_down(egui::Align::Min),
                            |ui| self.node(ui, child),
                        );
                    });
                }
            });
            return;
        }
        let rect = egui::Rect::from_min_size(
            ui.cursor().min,
            Vec2::new(ui.available_width(), bounded_height(ui).max(240.0)),
        );
        let gutter = look::GAP;
        let available = (if horizontal {
            rect.width()
        } else {
            rect.height()
        }) - gutter * (node.children.len() - 1) as f32;
        let indices: Vec<_> = (0..node.children.len())
            .map(|index| {
                node.array("indices")
                    .get(index)
                    .and_then(Value::as_u64)
                    .unwrap_or(index as u64) as usize
            })
            .collect();
        let entry = self
            .split_sizes
            .entry(node.id.clone())
            .or_insert_with(|| (0, vec![]));
        if entry.1.is_empty() {
            *entry = (
                node.revision,
                node.array("sizes")
                    .iter()
                    .map(|value| value.as_f64().unwrap_or(1.0) as f32)
                    .collect(),
            );
        }
        let mut sizes = entry.1.clone();
        let required = indices.iter().max().copied().unwrap_or(0) + 1;
        if sizes.len() < required {
            sizes.resize(required, 0.0);
        }
        // Qt reports zero for hidden panes. Reopening a pane must recover a usable
        // width, while retaining ratios the user already dragged in this view.
        for index in &indices {
            if sizes[*index] <= 0.0 {
                sizes[*index] = node
                    .array("sizes")
                    .get(*index)
                    .and_then(Value::as_f64)
                    .unwrap_or(0.0) as f32;
                if sizes[*index] <= 0.0 {
                    sizes[*index] = available / indices.len() as f32;
                }
            }
        }
        entry.1 = sizes.clone();
        if !node.flag("user_sized") && !self.dragged_splits.contains(&node.id) {
            // Fitted anew every time, so that neither the first frame of a page nor a
            // resized window leaves a pane too narrow for what is in it.
            if model_workspace && indices == [0, 1] {
                let inspector =
                    (520.0 * TextStyle::Body.resolve(ui.style()).size / 14.0).min(available * 0.45);
                sizes = vec![available - inspector, inspector];
            } else if horizontal {
                // The hidden Qt panes are not as wide as what is drawn in them here.
                let minimums: Vec<f32> = node
                    .children
                    .iter()
                    .map(|child| {
                        let margins = if holds_split(child) {
                            0.0
                        } else {
                            2.0 * look::GAP
                        };
                        (pane_minimum(ui, child) + margins).min(available * 0.42)
                    })
                    .collect();
                widen_panes(&mut sizes, &indices, &minimums, available);
            }
        }
        let mut kept = kept_panes(node);
        if beside_view && kept.is_empty() {
            kept.push((
                indices[1],
                list_beside_view(ui, node, rect.size()).0 / text_scale,
            ));
        }
        if horizontal && !kept.is_empty() {
            let chosen = node.flag("user_sized") || self.dragged_splits.contains(&node.id);
            // Pages beside each other were given widths that fit; a list leaves half to its view.
            let most = if node.flag("still") { 0.95 } else { 0.55 };
            keep_panes(
                &mut sizes, &indices, &kept, chosen, most, text_scale, available,
            );
            self.split_sizes
                .insert(node.id.clone(), (node.revision, sizes.clone()));
        }
        let dragged = self.dragged_splits.contains(&node.id);
        // The height that no part under another needs.
        let mut unused = 0.0;
        if beside_view && !horizontal && !dragged && indices == [0, 1] {
            let (_, height) = list_beside_view(ui, node, rect.size());
            sizes = vec![available - height, height];
        } else if !horizontal && !node.flag("user_sized") && !dragged {
            // A short list under a view leaves the view the height it does not need.
            let weights: Vec<f32> = indices.iter().map(|index| sizes[*index]).collect();
            let most: Vec<Option<f32>> = node
                .children
                .iter()
                .map(|child| {
                    let margins = if self.panel_depth > 0 || holds_split(child) {
                        0.0
                    } else {
                        2.0 * look::GAP
                    };
                    most_height(ui, child, rect.width()).map(|most| most + margins)
                })
                .collect();
            let mut lengths = shares(available, &weights, &most);
            let free = (available - lengths.iter().sum::<f32>()).max(0.0);
            if self.panel_depth == 0
                && let Some(last) = lengths.last_mut()
            {
                *last += free; // The panels reach the foot of the page.
            } else {
                unused = free;
            }
            for (index, length) in indices.iter().zip(lengths) {
                sizes[*index] = length;
            }
        }
        let total = (indices.iter().map(|index| sizes[*index]).sum::<f32>() + unused).max(1.0);
        let mut cursor = if horizontal { rect.left() } else { rect.top() };
        for (index, child) in node.children.iter().enumerate() {
            let length = available * sizes[indices[index]] / total;
            let pane = if horizontal {
                egui::Rect::from_min_size(
                    egui::pos2(cursor, rect.top()),
                    Vec2::new(length, rect.height()),
                )
            } else {
                egui::Rect::from_min_size(
                    egui::pos2(rect.left(), cursor),
                    Vec2::new(rect.width(), length),
                )
            };
            let mut child_ui = ui.new_child(egui::UiBuilder::new().id_salt(index).max_rect(pane));
            child_ui.set_clip_rect(pane.intersect(ui.clip_rect()));
            // A pane is one panel over its whole height; the groups in it are its sections.
            // Pages put their names above the panel, so that these stay where they are from
            // one page to the next.
            let bare = !holds_split(child) && !has_page_names(child);
            self.on_panel(&mut child_ui, bare, |view, ui| {
                if bare {
                    ui.set_min_height(bounded_height(ui));
                }
                view.node(ui, child);
            });
            cursor += length;
            if node.flag("still") {
                cursor += gutter;
            } else if index + 1 < node.children.len() {
                let drag_rect = if horizontal {
                    egui::Rect::from_min_size(
                        egui::pos2(cursor, rect.top()),
                        Vec2::new(gutter, rect.height()),
                    )
                } else {
                    egui::Rect::from_min_size(
                        egui::pos2(rect.left(), cursor),
                        Vec2::new(rect.width(), gutter),
                    )
                };
                let response = ui
                    .interact(
                        drag_rect,
                        ui.id().with(("split-drag", index)),
                        egui::Sense::drag(),
                    )
                    .on_hover_cursor(if horizontal {
                        egui::CursorIcon::ResizeHorizontal
                    } else {
                        egui::CursorIcon::ResizeVertical
                    });
                if response.hovered() || response.dragged() {
                    ui.painter().rect_filled(
                        drag_rect.shrink(2.0),
                        2.0,
                        ui.visuals().widgets.hovered.bg_fill,
                    );
                }
                if response.dragged() {
                    let delta = ui.input(|input| {
                        if horizontal {
                            input.pointer.delta().x
                        } else {
                            input.pointer.delta().y
                        }
                    }) * total
                        / available;
                    let left = indices[index];
                    let right = indices[index + 1];
                    let minimum =
                        (100.0 * total / available).min((sizes[left] + sizes[right]) / 3.0);
                    let change = delta.clamp(minimum - sizes[left], sizes[right] - minimum);
                    sizes[left] += change;
                    sizes[right] -= change;
                    self.split_sizes
                        .insert(node.id.clone(), (node.revision, sizes.clone()));
                    self.dragged_splits.insert(node.id.clone());
                }
                if response.drag_stopped() {
                    let values: Vec<_> = sizes
                        .iter()
                        .map(|value| value.round().max(0.0) as u64)
                        .collect();
                    self.input(node, "split", json!(values));
                }
                cursor += gutter;
            }
        }
        ui.advance_cursor_after_rect(rect);
    }

    fn group(&mut self, ui: &mut Ui, node: &Node) {
        if node.flag("plain") {
            self.column(ui, &node.children);
            return;
        }
        if !node.flag("checkable") && node.children.iter().all(is_blank) {
            return;
        }
        // A group is a panel: its heading over what is in it. One inside another panel keeps
        // its heading and gives up the tone and the margin.
        let frame = if self.panel_depth == 0 {
            look::panel(ui)
        } else {
            egui::Frame::NONE
        };
        frame.show(ui, |ui| {
            ui.set_min_width(ui.available_width());
            self.panel_depth += 1;
            if node.flag("checkable") {
                let mut checked = node.flag("checked");
                let response = look::heading(ui, |ui| {
                    let title = look::title(ui, &node.label);
                    look::checkbox(ui, &mut checked, title)
                });
                self.record(ui, node, &response);
                if response.changed() {
                    self.input(node, "toggle", json!(checked));
                }
            } else if !node.label.is_empty() {
                let response = look::heading(ui, |ui| {
                    let title = look::title(ui, &node.label);
                    ui.add(egui::Label::new(title).truncate())
                });
                self.record(ui, node, &response);
            }
            self.column(ui, &node.children);
            self.panel_depth -= 1;
        });
    }

    /// Content that brings no panel of its own gets one, so that nothing lies on the bare window.
    fn on_panel(&mut self, ui: &mut Ui, bare: bool, add: impl FnOnce(&mut Self, &mut Ui)) {
        if !bare || self.panel_depth > 0 {
            add(self, ui);
            return;
        }
        look::panel(ui).show(ui, |ui| {
            ui.set_min_width(ui.available_width());
            self.panel_depth += 1;
            add(self, ui);
            self.panel_depth -= 1;
        });
    }

    fn steps(&mut self, ui: &mut Ui, node: &Node) {
        ui.horizontal_wrapped(|ui| {
            for (index, step) in node.array("steps").iter().enumerate() {
                let label = step["text"].as_str().unwrap_or("");
                let active = node.number("selected", 0.0) as usize == index;
                let mut text = RichText::new(step_text(index, step));
                if !active {
                    match step["state"].as_str() {
                        Some("warning") => text = text.color(ui.visuals().warn_fg_color),
                        Some("blocked") => text = text.color(ui.visuals().error_fg_color),
                        _ => {}
                    }
                }
                let response = ui.add(look::mode(ui, active, text));
                self.record(ui, node, &response);
                if response.clicked() {
                    self.input(node, "tab", json!(index));
                }
                response.on_hover_text(step["tooltip"].as_str().unwrap_or(label));
            }
        });
    }

    fn tabs(&mut self, ui: &mut Ui, node: &Node) {
        for corner in node.array("corners") {
            if let Ok(child) = serde_json::from_value::<Node>(corner.clone()) {
                self.node(ui, &child);
            }
        }
        let bare = !node.children.iter().any(holds_panels);
        // One page by itself needs no name: there is nothing to choose between.
        if has_page_names(node) {
            ui.horizontal_wrapped(|ui| {
                self.page_names(ui, node, false);
                for trailing in node.array("trailing") {
                    if let Ok(child) = serde_json::from_value::<Node>(trailing.clone()) {
                        // A control of its own does not move to the next line by itself.
                        if ui.available_size_before_wrap().x < minimum_width(ui, &child) {
                            ui.end_row();
                        }
                        self.node(ui, &child);
                    }
                }
                // The pages an "Advanced" fold opens follow it, all on one line, so that the
                // fold stays where it was pressed.
                let width = folded_names_width(ui, node);
                if width > 0.0 && ui.available_size_before_wrap().x < width {
                    ui.end_row();
                }
                self.page_names(ui, node, true);
            });
        }
        // A page of one group is one panel down to the foot of the window, and so is a page
        // without panels.
        let alone = self.compact_depth == 0
            && (bare
                || node.children.len() == 1
                    && node.children[0].kind == "group"
                    && !node.children[0].flag("plain")
                    && !holds_split(&node.children[0]));
        let filled = alone && self.panel_depth == 0;
        self.on_panel(ui, bare || alone, |view, ui| {
            if filled {
                ui.set_min_height(bounded_height(ui));
            }
            view.column(ui, &node.children);
        });
    }

    /// The names of the pages that stand in the row at once, or of those behind its fold.
    fn page_names(&mut self, ui: &mut Ui, node: &Node, folded: bool) {
        for (index, tab) in node.array("tabs").iter().enumerate() {
            if tab["visible"] == false || (tab["advanced"] == true) != folded {
                continue;
            }
            // Two pages beside each other are both open.
            let response = look::page_tab(
                ui,
                index == node.number("selected", 0.0) as usize
                    || index < node.number("open_pages", 0.0) as usize,
                tab["enabled"] != false,
                tab["text"].as_str().unwrap_or(""),
            );
            self.record(ui, node, &response);
            if response.clicked() {
                self.input(node, "tab", json!(index));
            }
        }
    }

    fn button(&mut self, ui: &mut Ui, node: &Node) -> egui::Response {
        let label = if node.label.is_empty() && node.text("image").is_empty() {
            &node.tooltip
        } else {
            &node.label
        };
        if node.flag("instant_menu") {
            return ui
                .menu_button(label, |ui| {
                    for value in node.array("menu") {
                        if let Ok(action) = serde_json::from_value::<Node>(value.clone()) {
                            self.menu_item(ui, &action);
                        }
                    }
                })
                .response;
        }
        let fold = is_fold(label);
        // The accent says "press this now", so a main button has it only while it can be pressed.
        let primary = node.flag("primary") && node.enabled;
        let text = if primary {
            RichText::new(label).color(look::colours(ui).accent_text)
        } else if fold {
            look::title(ui, label)
        } else {
            RichText::new(label)
        };
        let mut button = if let Some(texture) = self.textures.get(node.text("image")) {
            let image = egui::Image::new(texture).fit_to_exact_size(Vec2::splat(ICON_SIZE));
            if label.is_empty() {
                egui::Button::image(image)
            } else {
                egui::Button::image_and_text(image, text)
            }
        } else {
            egui::Button::new(text)
        }
        .selected(node.flag("checked") && !fold);
        if primary {
            let accent = look::colours(ui).accent;
            button = button.fill(accent).stroke(egui::Stroke::new(1.0, accent));
        } else if fold {
            // A fold is a title that opens, not a command.
            button = button.frame(false);
        }
        let response = ui.add_sized(
            Vec2::new(
                ui.available_width().min(minimum_width(ui, node)),
                control_height(ui),
            ),
            button,
        );
        if let Ok(swatch) = Color32::from_hex(node.text("swatch")) {
            ui.painter().hline(
                response.rect.shrink(4.0).x_range(),
                response.rect.bottom() - 3.0,
                egui::Stroke::new(2.0, swatch),
            );
        }
        if response.clicked() {
            self.input(node, "activate", Value::Null);
        }
        response
    }

    fn menu_item(&mut self, ui: &mut Ui, node: &Node) {
        if node.kind == "separator" {
            ui.separator();
            return;
        }
        if !node.children.is_empty() {
            let response = ui
                .menu_button(&node.label, |ui| {
                    for child in &node.children {
                        self.menu_item(ui, child);
                    }
                })
                .response;
            self.record(ui, node, &response);
        } else {
            let response = ui.add_enabled(
                node.enabled,
                // A menu grows to fit its labels; an elided command is unreadable.
                egui::Button::new(&node.label)
                    .selected(node.flag("checked"))
                    .wrap_mode(egui::TextWrapMode::Extend),
            );
            self.record(ui, node, &response);
            if response.clicked() {
                self.input(node, "activate", Value::Null);
                ui.close();
            }
        }
    }

    fn text(&mut self, ui: &mut Ui, node: &Node) -> egui::Response {
        let follow_tail = node.flag("follow_tail")
            && node.number("offset", 0.0) + node.number("maximum", 65536.0)
                >= node.number("total", 0.0);
        let new_tail = follow_tail
            && self
                .edits
                .get(&node.id)
                .is_none_or(|edit| edit.authority != node.text("text"));
        let mut text = self.edit_text(&node.id, node.revision, node.text("text"));
        let original = text.clone();
        let multiline = node.flag("multiline");
        let readonly = node.flag("readonly");
        let mut immutable = node.text("text");
        // A long text ends in "…" while nobody types in it, never in the middle of a letter.
        let id = egui::Id::new(("presentation-text", &node.id));
        let mut short = if multiline
            || readonly
            || node.flag("password")
            || ui.memory(|memory| memory.has_focus(id))
        {
            None
        } else {
            let field = field_width(ui, node).unwrap_or(f32::INFINITY);
            shortened(
                ui,
                &text,
                ui.available_width().min(field) - FIELD_MARGIN.sum().x,
            )
        };
        let shows_short = short.is_some();
        let buffer: &mut dyn egui::TextBuffer = if readonly {
            &mut immutable
        } else if let Some(short) = &mut short {
            short
        } else {
            &mut text
        };
        let edit = if multiline {
            egui::TextEdit::multiline(buffer)
        } else {
            egui::TextEdit::singleline(buffer).vertical_align(egui::Align::Center)
        }
        .margin(if readonly {
            // The sign that copies the text stands at the right end.
            egui::Margin {
                right: COPY_WIDTH as i8,
                ..FIELD_MARGIN
            }
        } else {
            FIELD_MARGIN
        })
        // Async status rows change this field's ancestry and position. Keep
        // focus and cursor state tied to the retained Qt control identity.
        .id(id)
        .hint_text(node.text("placeholder"))
        .desired_width(f32::INFINITY)
        .password(node.flag("password"))
        .char_limit(node.number("maximum", 65536.0) as usize);
        let response = if multiline && readonly {
            // Text to read stands on the panel itself: only a field to fill in has a box.
            // The room for the copy sign belongs to this frame, or the text runs under it.
            let edit = edit.frame(egui::Frame::NONE.inner_margin(egui::Margin {
                right: COPY_WIDTH as i8,
                ..egui::Margin::ZERO
            }));
            let footer = if node.number("total", 0.0) > 65536.0 {
                control_height(ui) + ui.spacing().item_spacing.y
            } else {
                0.0
            };
            let height = (bounded_height(ui) - footer).max(0.0);
            let output = egui::ScrollArea::vertical()
                .id_salt("text-scroll")
                .min_scrolled_height(0.0)
                .max_height(height)
                .auto_shrink([false, false])
                .stick_to_bottom(follow_tail)
                .show(ui, |ui| {
                    ui.add_sized(Vec2::new(ui.available_width(), height), edit)
                });
            if new_tail {
                let mut state = output.state;
                state.offset.y = (output.content_size.y - output.inner_rect.height()).max(0.0);
                state.store(ui.ctx(), output.id);
                ui.request_repaint();
            }
            let mut response = output.inner;
            // Expose the viewport to hit testing and layout audits, not the
            // potentially thousands of lines inside its scrolling contents.
            response.rect = output.inner_rect;
            response.interact_rect = response.interact_rect.intersect(output.inner_rect);
            response
        } else {
            let height = if multiline {
                bounded_height(ui).max(78.0)
            } else {
                control_height(ui)
            };
            let width = ui
                .available_width()
                .min(field_width(ui, node).unwrap_or(f32::INFINITY));
            ui.add_sized(Vec2::new(width, height), edit)
        };
        if response.changed() && !readonly && !shows_short {
            if node.flag("digits_only") {
                // Match QLineEdit's numeric input filtering instead of sending
                // invalid keystrokes to the authority as protocol errors.
                text.retain(|character| character.is_ascii_digit());
            }
            if let Some(entry) = self.edits.get_mut(&node.id) {
                entry.value = text.clone();
            }
            if text != original {
                self.input(node, "text", json!(text));
            }
        }
        if response.lost_focus() && !multiline {
            let action =
                if node.kind == "text" && ui.input(|input| input.key_pressed(egui::Key::Enter)) {
                    "submit"
                } else {
                    "finish_edit"
                };
            self.input(node, action, Value::Null);
        }
        if readonly && !text.is_empty() {
            let line = Vec2::new(COPY_WIDTH, control_height(ui));
            let place = egui::Rect::from_min_size(
                response.rect.right_top() - Vec2::new(COPY_WIDTH, 0.0),
                line.min(response.rect.size()),
            );
            let copy = ui.interact(place, ui.id().with("copy"), egui::Sense::click());
            look::copy_sign(ui, place.center(), copy.hovered());
            if copy.clicked() {
                self.input(node, "copy", Value::Null);
            }
            copy.on_hover_text(self.tr("copy", "Copy"));
        }
        if readonly && node.number("total", 0.0) > 65536.0 {
            ui.horizontal(|ui| {
                let total = node.number("total", 0.0) as usize;
                let offset = node.number("offset", 0.0) as usize;
                let previous = egui::Button::new(self.tr("previous", "Previous"));
                if ui.add_enabled(offset > 0, previous).clicked() {
                    let start = offset.saturating_sub(65536);
                    self.input(node, "range", json!({ "offset": start }));
                }
                let next = egui::Button::new(self.tr("next", "Next"));
                if ui.add_enabled(offset + 65536 < total, next).clicked() {
                    self.input(node, "range", json!({"offset": offset + 65536}));
                }
            });
        }
        response
    }

    fn choice(&mut self, ui: &mut Ui, node: &Node) {
        if node.flag("editable") {
            let width = ui
                .available_width()
                .min(field_width(ui, node).unwrap_or(f32::INFINITY));
            ui.horizontal(|ui| {
                let arrow_width = control_height(ui);
                let field = ui.allocate_ui_with_layout(
                    Vec2::new(
                        (width - arrow_width - ui.spacing().item_spacing.x).max(24.0),
                        arrow_width,
                    ),
                    egui::Layout::top_down(egui::Align::Min),
                    |ui| {
                        let mut edit = node.clone();
                        edit.props["maximum"] = json!(65536);
                        let response = self.text(ui, &edit);
                        self.record(ui, node, &response);
                    },
                );
                let arrow = ui.add_sized(Vec2::splat(arrow_width), egui::Button::new("▾"));
                egui::Popup::menu(&arrow)
                    .anchor(field.response.rect.union(arrow.rect))
                    .width(width)
                    .show(|ui| {
                        ui.set_width((width - 16.0).max(40.0));
                        egui::ScrollArea::vertical()
                            .max_height(350.0)
                            .show(ui, |ui| {
                                self.choice_options(ui, node, (width - 16.0).max(40.0))
                            });
                    });
                self.record(ui, node, &arrow);
            });
            return;
        }
        ui.set_min_width(minimum_width(ui, node).min(ui.ctx().content_rect().width() - 32.0));
        let field = ui
            .available_width()
            .min(field_width(ui, node).unwrap_or(f32::INFINITY))
            .max(80.0);
        let response = ui
            .scope(|ui| {
                look::as_field(ui);
                egui::ComboBox::from_id_salt("choices")
                    .selected_text(node.text("text"))
                    .truncate()
                    .width(field)
                    .height(350.0)
                    .icon(look::chevron)
                    .show_ui(ui, |ui| self.choice_options(ui, node, field))
                    .response
            })
            .inner;
        self.record(ui, node, &response);
    }

    fn choice_options(&mut self, ui: &mut Ui, node: &Node, field: f32) {
        let option_width = node
            .array("options")
            .iter()
            .map(|option| {
                ui.painter()
                    .layout_no_wrap(
                        option["text"].as_str().unwrap_or("").to_owned(),
                        TextStyle::Button.resolve(ui.style()),
                        ui.visuals().text_color(),
                    )
                    .size()
                    .x
            })
            .fold(0.0, f32::max)
            + 2.0 * ui.spacing().button_padding.x
            + 4.0;
        // The closed field may only say "All"; its menu still needs to fit
        // longer choices and the current font, within the window's bounds.
        // Size from the field, never from available_width: inside a popup that is
        // the popup's own width last frame, so any overflow grew it on every hover.
        let width = field
            .max(option_width)
            .min(ui.ctx().content_rect().width() - 32.0);
        ui.set_width(width);
        for option in node.array("options") {
            let selected =
                option["index"].as_f64().unwrap_or(-1.0) == node.number("selected", -1.0);
            let label = option["text"].as_str().unwrap_or("");
            let response = ui.add_enabled(
                option["enabled"] != false,
                egui::Button::selectable(selected, label).truncate(),
            );
            if response.clicked() {
                self.input(node, "choose", option["index"].clone());
                ui.close();
            }
            let tooltip = option["tooltip"]
                .as_str()
                .filter(|text| !text.is_empty())
                .unwrap_or(label);
            response
                .on_hover_text(tooltip)
                .on_disabled_hover_text(tooltip);
        }
        self.paging(ui, node, &node.props);
    }

    fn image_crop(&mut self, ui: &mut Ui, node: &Node) -> egui::Response {
        let source = Vec2::new(
            node.number("width", 1.0) as f32,
            node.number("height", 1.0) as f32,
        );
        let scale = (ui.available_width() / source.x)
            .min(bounded_height(ui).clamp(180.0, 420.0) / source.y);
        let (space, _) = ui.allocate_exact_size(
            Vec2::new(ui.available_width(), source.y * scale),
            egui::Sense::hover(),
        );
        let rect = egui::Rect::from_center_size(space.center(), source * scale);
        let response = ui.interact(rect, ui.id().with("crop-image"), egui::Sense::drag());
        if let Some(texture) = self.textures.get(node.text("image")) {
            ui.painter().image(
                texture.id(),
                rect,
                egui::Rect::from_min_max(egui::Pos2::ZERO, egui::pos2(1.0, 1.0)),
                Color32::WHITE,
            );
        }
        let values = node.array("selection");
        let v = |index: usize| values.get(index).and_then(Value::as_f64).unwrap_or(0.0) as f32;
        let mut selection = egui::Rect::from_min_size(
            rect.min + Vec2::new(v(0), v(1)) * scale,
            Vec2::new(v(2), v(3)) * scale,
        );
        if response.drag_started()
            && let Some(point) = ui.input(|input| input.pointer.press_origin())
        {
            self.crop_origin.insert(node.id.clone(), point);
        }
        if (response.dragged() || response.drag_stopped())
            && let (Some(start), Some(end)) = (
                self.crop_origin.get(&node.id),
                response.interact_pointer_pos(),
            )
        {
            selection = egui::Rect::from_two_pos(rect.clamp(*start), rect.clamp(end));
            if response.drag_stopped() {
                let min = (selection.min - rect.min) / scale;
                let max = (selection.max - rect.min) / scale;
                let x = min.x.floor().max(0.0) as u64;
                let y = min.y.floor().max(0.0) as u64;
                let w = (max.x.floor() + 1.0).min(source.x) as u64 - x;
                let h = (max.y.floor() + 1.0).min(source.y) as u64 - y;
                if w >= 2 && h >= 2 {
                    self.input(node, "crop", json!([x, y, w, h]));
                }
            }
        }
        for outside in [
            egui::Rect::from_min_max(rect.min, egui::pos2(rect.right(), selection.top())),
            egui::Rect::from_min_max(egui::pos2(rect.left(), selection.bottom()), rect.max),
            egui::Rect::from_min_max(
                egui::pos2(rect.left(), selection.top()),
                selection.left_bottom(),
            ),
            egui::Rect::from_min_max(
                selection.right_top(),
                egui::pos2(rect.right(), selection.bottom()),
            ),
        ] {
            ui.painter()
                .rect_filled(outside, 0.0, Color32::from_black_alpha(135));
        }
        ui.painter().rect_stroke(
            selection,
            0.0,
            egui::Stroke::new(2.0, ui.visuals().selection.bg_fill),
            egui::StrokeKind::Inside,
        );
        response.on_hover_cursor(egui::CursorIcon::Crosshair)
    }

    /// A custom-painted Qt surface: its drawing fills the slot at its own proportions,
    /// and its labels (a hint such as "Choose a frame") sit centred over it.
    fn picture(&mut self, ui: &mut Ui, node: &Node) -> egui::Response {
        // One that grows in Qt fills its slot; one that does not keeps its Qt height.
        let height = if node.flag("grow_y") {
            bounded_height(ui).max(picture_height(node))
        } else {
            picture_height(node)
        };
        let size = Vec2::new(ui.available_width().max(80.0), height);
        let (rect, response) = ui.allocate_exact_size(size, egui::Sense::hover());
        if let Some(texture) = self.textures.get(node.text("image")) {
            let source = Vec2::new(
                node.number("width", 1.0).max(1.0) as f32,
                node.number("height", 1.0).max(1.0) as f32,
            );
            let scale = (rect.width() / source.x).min(rect.height() / source.y);
            ui.painter().image(
                texture.id(),
                egui::Rect::from_center_size(rect.center(), source * scale),
                egui::Rect::from_min_max(egui::Pos2::ZERO, egui::pos2(1.0, 1.0)),
                Color32::WHITE,
            );
        }
        if !node.children.is_empty() {
            let inner = rect.shrink(8.0);
            let height = node
                .children
                .iter()
                .map(|child| estimate_height(ui, child, inner.width()))
                .sum::<f32>()
                .min(inner.height());
            let top = inner.top() + (inner.height() - height) / 2.0;
            let mut overlay = ui.new_child(
                egui::UiBuilder::new()
                    .id_salt("picture-overlay")
                    .max_rect(egui::Rect::from_min_max(
                        egui::pos2(inner.left(), top),
                        inner.right_bottom(),
                    ))
                    .layout(egui::Layout::top_down(egui::Align::Center)),
            );
            self.compact_depth += 1;
            for (index, child) in node.children.iter().enumerate() {
                overlay.push_id(index, |ui| self.node(ui, child));
            }
            self.compact_depth -= 1;
        }
        response
    }

    fn label(&mut self, ui: &mut Ui, node: &Node) -> egui::Response {
        let margins = label_margins(node);
        if margins == egui::Margin::ZERO {
            return self.label_content(ui, node);
        }
        // Qt contents margins: a status line under a native viewport keeps the
        // viewport hint's inset instead of starting on the pane's clip edge.
        egui::Frame::NONE
            .inner_margin(margins)
            .show(ui, |ui| self.label_content(ui, node))
            .inner
    }

    fn label_content(&mut self, ui: &mut Ui, node: &Node) -> egui::Response {
        if let Some(texture) = self.textures.get(node.text("image")) {
            ui.add(
                egui::Image::new(texture)
                    .max_size(Vec2::splat(320.0))
                    .shrink_to_fit(),
            );
        }
        if !node.array("spans").is_empty() {
            if node.array("links").is_empty() {
                let mut job = egui::text::LayoutJob::default();
                for span in node.array("spans") {
                    let mut text = RichText::new(span["text"].as_str().unwrap_or(""));
                    if span["bold"] == true || node.flag("bold") {
                        text = text.strong();
                    }
                    if span["italic"] == true {
                        text = text.italics();
                    }
                    if let Ok(color) = Color32::from_hex(span["color"].as_str().unwrap_or("")) {
                        text = text.color(readable_color(color, ui.visuals().panel_fill));
                    }
                    text.append_to(
                        &mut job,
                        ui.style(),
                        egui::FontSelection::Default,
                        egui::Align::Min,
                    );
                }
                return ui.add(egui::Label::new(job).wrap());
            }
            return ui
                .horizontal_wrapped(|ui| {
                    ui.spacing_mut().item_spacing.x = 0.0;
                    for span in node.array("spans") {
                        let value = span["text"].as_str().unwrap_or("");
                        if value == "\n" {
                            ui.end_row();
                            continue;
                        }
                        let mut text = RichText::new(value);
                        if span["bold"] == true || node.flag("bold") {
                            text = text.strong();
                        }
                        if span["italic"] == true {
                            text = text.italics();
                        }
                        if let Ok(color) = Color32::from_hex(span["color"].as_str().unwrap_or("")) {
                            text = text.color(readable_color(color, ui.visuals().panel_fill));
                        }
                        let url = span["url"].as_str().unwrap_or("");
                        if url.is_empty() {
                            ui.add(egui::Label::new(text).wrap());
                        } else if ui.link(text).clicked() {
                            self.input(node, "link", json!(url));
                        }
                    }
                })
                .response;
        }
        let text = if node.text("management_role") == "notice" {
            RichText::new(node.text("text")).color(ui.visuals().warn_fg_color)
        } else if let Some(job) = named_lines(ui, node) {
            return ui.add(egui::Label::new(job).wrap());
        } else if is_caption(node) {
            RichText::new(node.text("text")).color(ui.visuals().weak_text_color())
        } else if node.flag("bold") {
            look::title(ui, node.text("text"))
        } else {
            RichText::new(node.text("text"))
        };
        let response = ui.add(egui::Label::new(text).wrap());
        for link in node.array("links") {
            if ui.link(link["text"].as_str().unwrap_or("")).clicked() {
                self.input(node, "link", link["url"].clone());
            }
        }
        response
    }

    fn paging(&mut self, ui: &mut Ui, node: &Node, props: &Value) {
        let total = props["total"].as_u64().unwrap_or(0);
        let offset = props["offset"].as_u64().unwrap_or(0);
        let end = props["end"].as_u64().unwrap_or((offset + 128).min(total));
        if offset == 0 && end >= total {
            return;
        }
        ui.horizontal(|ui| {
            if ui.add_enabled(offset > 0, egui::Button::new(self.tr("previous", "Previous"))).clicked() {
                self.input(node, "range", json!({"offset": offset.saturating_sub(128), "parent": props["parent"].as_array().cloned().unwrap_or_default()}));
            }
            ui.label(format!("{}–{} / {}", offset + 1, end, total));
            if ui.add_enabled(end < total, egui::Button::new(self.tr("next", "Next"))).clicked() {
                self.input(node, "range", json!({"offset": end, "parent": props["parent"].as_array().cloned().unwrap_or_default()}));
            }
        });
    }

    fn table(&mut self, ui: &mut Ui, node: &Node) {
        let focus_id = self
            .table_focus
            .get(&node.id)
            .copied()
            .unwrap_or_else(|| ui.id().with("table-focus"));
        let (focused, previously_focused) = ui.memory(|memory| {
            (
                memory.has_focus(focus_id),
                memory.had_focus_last_frame(focus_id),
            )
        });
        // Both memory and input lock the same egui context. Release the memory
        // read before input takes its write lock when a row loses focus.
        let focused =
            focused || previously_focused && !ui.input(|input| input.pointer.any_pressed());
        if focused {
            for (key, name) in [
                (egui::Key::ArrowUp, "Up"),
                (egui::Key::ArrowDown, "Down"),
                (egui::Key::ArrowLeft, "Left"),
                (egui::Key::ArrowRight, "Right"),
                (egui::Key::Home, "Home"),
                (egui::Key::End, "End"),
                (egui::Key::PageUp, "PageUp"),
                (egui::Key::PageDown, "PageDown"),
                (egui::Key::Enter, "Return"),
                (egui::Key::Space, "Space"),
            ] {
                let modifiers = ui.input(|input| input.modifiers);
                if ui.input_mut(|input| input.consume_key(modifiers, key)) {
                    ui.memory_mut(|memory| memory.request_focus(focus_id));
                    self.input(
                        node,
                        "key",
                        json!({"key":name,"shift":modifiers.shift,"control":modifiers.command}),
                    );
                }
            }
        }
        let columns: Vec<_> = node
            .array("columns")
            .iter()
            .filter(|column| column["hidden"] != true)
            .collect();
        let row_header_width = if node.flag("row_headers") {
            let digits = ui
                .painter()
                .layout_no_wrap(
                    (node.number("total", 0.0) as u64).to_string(),
                    TextStyle::Body.resolve(ui.style()),
                    ui.visuals().text_color(),
                )
                .size()
                .x;
            node.array("rows")
                .iter()
                .map(|row| {
                    ui.painter()
                        .layout_no_wrap(
                            row["label"].as_str().unwrap_or("").to_owned(),
                            TextStyle::Body.resolve(ui.style()),
                            ui.visuals().text_color(),
                        )
                        .size()
                        .x
                })
                .fold(digits, f32::max)
                .min(120.0)
                + 12.0
        } else {
            0.0
        };
        let header_height = control_height(ui);
        let header_space = if node.flag("headers") {
            header_height + HEADER_GAP
        } else {
            0.0
        };
        let gaps = ui.spacing().item_spacing.x
            * (columns.len() + usize::from(row_header_width > 0.0)).saturating_sub(1) as f32;
        let budget = (ui.available_width()
            - row_header_width
            - gaps
            - ui.spacing().scroll.allocated_width())
        .max(0.0);
        // Qt's hidden backing view can be much wider than this pane. Preserve
        // content columns and give the remaining space to its stretch columns;
        // scaling all widths equally starves short headings and price editors.
        let item_packages = node.name == "independent_item_packages";
        let stretch_column = if item_packages {
            Some(0)
        } else if node.name == "retrofit_packages_table" {
            Some(1)
        } else {
            None
        };
        let minimums: Vec<f32> = columns
            .iter()
            .map(|column| {
                let heading = column["text"].as_str().unwrap_or("");
                let heading = if node.flag("sortable") {
                    format!("{heading} ▾")
                } else {
                    heading.to_owned()
                };
                let heading_width = ui
                    .painter()
                    .layout_no_wrap(
                        heading,
                        TextStyle::Body.resolve(ui.style()),
                        ui.visuals().text_color(),
                    )
                    .size()
                    .x
                    + 2.0 * ui.spacing().button_padding.x
                    + 4.0;
                let index = column["index"].as_u64().unwrap_or(0) as usize;
                let editor_width = node
                    .array("rows")
                    .iter()
                    .map(|row| {
                        let cell = &row["cells"][index];
                        if let Ok(control) = serde_json::from_value::<Node>(cell["control"].clone())
                        {
                            minimum_width(ui, &control).min(180.0)
                        } else if cell["editable"] == true {
                            64.0
                        } else {
                            0.0
                        }
                    })
                    .fold(0.0, f32::max);
                let content_width = if item_packages && index > 0 {
                    node.array("rows")
                        .iter()
                        .map(|row| {
                            ui.painter()
                                .layout_no_wrap(
                                    row["cells"][index]["text"]
                                        .as_str()
                                        .unwrap_or("")
                                        .to_owned(),
                                    TextStyle::Body.resolve(ui.style()),
                                    ui.visuals().text_color(),
                                )
                                .size()
                                .x
                                + 2.0
                                    * (ui.spacing().button_padding.x + ui.spacing().item_spacing.x)
                        })
                        .fold(0.0, f32::max)
                } else {
                    0.0
                };
                heading_width
                    .clamp(40.0, 260.0)
                    .max(editor_width)
                    .max(content_width)
            })
            .collect();
        let manual: Vec<_> = columns
            .iter()
            .map(|column| {
                self.column_widths
                    .get(&(node.id.clone(), column["index"].as_u64().unwrap_or(0)))
                    .copied()
            })
            .collect();
        let texts: Vec<f32> = columns
            .iter()
            .map(|column| widest_cell(ui, node, column["index"].as_u64().unwrap_or(0) as usize))
            .collect();
        // What a column needs to show its texts whole.
        let wanted: Vec<f32> = texts
            .iter()
            .zip(&minimums)
            .map(|(text, least)| {
                let around = 2.0 * (ui.spacing().button_padding.x + ui.spacing().item_spacing.x);
                (text + around).min(320.0).max(*least)
            })
            .collect();
        let mut widths: Vec<_> = columns
            .iter()
            .enumerate()
            .map(|(index, column)| {
                manual[index].unwrap_or_else(|| {
                    if column["stretch"] == true {
                        wanted[index]
                    } else if column["size_to_contents"] == true {
                        wanted[index].min(220.0_f32.max(minimums[index]))
                    } else if column["user_sized"] == true {
                        (column["width"].as_f64().unwrap_or(160.0) as f32).max(minimums[index])
                    } else {
                        wanted[index]
                    }
                })
            })
            .collect();
        let used = widths.iter().sum::<f32>();
        if used > budget {
            // Empty space goes first.
            let spare: Vec<f32> = (0..widths.len())
                .map(|index| match manual[index] {
                    None => (widths[index] - wanted[index]).max(0.0),
                    Some(_) => 0.0,
                })
                .collect();
            let part = ((used - budget) / spare.iter().sum::<f32>().max(1.0)).min(1.0);
            for (width, spare) in widths.iter_mut().zip(&spare) {
                *width -= spare * part;
            }
            // Then the longest texts are shortened, so that a short word next to a long name
            // is not cut with it.
            if widths.iter().sum::<f32>() > budget {
                let cut = |index: usize, width: f32, longest: f32| match manual[index] {
                    None => width.min(longest.max(minimums[index])),
                    Some(_) => width,
                };
                let (mut low, mut high) = (0.0, widths.iter().copied().fold(0.0, f32::max));
                for _ in 0..16 {
                    let middle = (low + high) / 2.0;
                    let sum: f32 = widths
                        .iter()
                        .enumerate()
                        .map(|(index, width)| cut(index, *width, middle))
                        .sum();
                    if sum > budget {
                        high = middle;
                    } else {
                        low = middle;
                    }
                }
                for (index, width) in widths.iter_mut().enumerate() {
                    *width = cut(index, *width, low);
                }
            }
        } else if stretch_column.is_none() {
            // Room is for what is in the columns. The rest of a wide page stays free at the
            // end, so that a row's last value never stands a screen away from its name.
            let most: Vec<f32> = columns
                .iter()
                .enumerate()
                .map(|(index, column)| {
                    if manual[index].is_some() {
                        return widths[index];
                    }
                    let cell = column["index"].as_u64().unwrap_or(0) as usize;
                    let fields = node.array("rows").iter().any(|row| {
                        let cell = &row["cells"][cell];
                        cell["editable"] == true || cell["control"].is_object()
                    });
                    // In steps, so that columns do not twitch while a list is filtered.
                    let least = if fields { NUMBER_WIDTH } else { 0.0 };
                    let wanted = ((texts[index] + 40.0) / 24.0).ceil() * 24.0;
                    wanted.max(least).max(widths[index])
                })
                .collect();
            let missing: f32 = most
                .iter()
                .zip(&widths)
                .map(|(most, width)| most - width)
                .sum();
            let part = ((budget - used) / missing.max(1.0)).min(1.0);
            for (width, most) in widths.iter_mut().zip(&most) {
                *width += (most - *width) * part;
            }
        } else {
            let has_stretch = stretch_column.is_some()
                || columns
                    .iter()
                    .enumerate()
                    .any(|(i, column)| column["stretch"] == true && manual[i].is_none());
            let stretch: Vec<_> = columns
                .iter()
                .enumerate()
                .filter(|(i, column)| {
                    manual[*i].is_none()
                        && (if let Some(index) = stretch_column {
                            column["index"].as_u64() == Some(index)
                        } else {
                            !has_stretch || column["stretch"] == true
                        })
                })
                .map(|(i, _)| i)
                .collect();
            let extra = (budget - used) / stretch.len().max(1) as f32;
            for index in stretch {
                widths[index] += extra;
            }
        }
        if node.flag("fit_rows") {
            let id = wide_table_id(node);
            let wide = widths.iter().sum::<f32>() + row_header_width + gaps > ui.available_width();
            if ui.data(|data| data.get_temp(id)).unwrap_or(false) != wide {
                ui.data_mut(|data| data.insert_temp(id, wide));
                ui.ctx().request_repaint();
            }
        }
        let total = node.number("total", 0.0) as u64;
        let offset = node.number("offset", 0.0) as u64;
        let end = node.props["end"]
            .as_u64()
            .unwrap_or((offset + 128).min(total));
        let paging_height = if offset > 0 || end < total {
            control_height(ui) + ui.spacing().item_spacing.y
        } else {
            0.0
        };
        let least = if node.flag("fit_rows") {
            most_height(ui, node, budget).unwrap_or(100.0).min(100.0)
        } else {
            100.0
        };
        let height = (bounded_height(ui) - paging_height).max(least);
        let fill_height = if self.compact_depth > 0 {
            has_stretched_editor(node)
        } else {
            layout_flexible(node)
        };
        let rows = total.max(1) as f32;
        let rows = if self.compact_depth > 0 && !fill_height {
            rows.min(8.0)
        } else {
            rows
        };
        let height = if fill_height {
            height
        } else {
            height.min(
                rows_height(ui, node, &columns, &widths, rows)
                    + rows * row_gap(node)
                    + header_space,
            )
        };
        let mut at_end = false;
        let response = egui::ScrollArea::horizontal().id_salt("table-columns").auto_shrink([false,!fill_height])
            .max_height(height).show(ui, |ui| {
                ui.set_min_width(widths.iter().sum::<f32>() + row_header_width + gaps);
                let cell_gap = ui.spacing().item_spacing.x;
                ui.spacing_mut().item_spacing.y = HEADER_GAP;
                let across = ui.available_width().max(widths.iter().sum::<f32>() + row_header_width + gaps);
                if node.flag("headers") {
                    let band = egui::Rect::from_min_size(ui.cursor().min, Vec2::new(across, header_height));
                    ui.painter().rect_filled(band, f32::from(look::RADIUS), look::colours(ui).band);
                    ui.horizontal(|ui| {
                    ui.spacing_mut().item_spacing.x = cell_gap;
                    if row_header_width > 0.0 { ui.allocate_space(Vec2::new(row_header_width,header_height)); }
                    for (column,width) in columns.iter().zip(&widths) {
                        let mut text = column["text"].as_str().unwrap_or("").to_owned();
                        if column["index"].as_f64() == Some(node.number("sort_column",-1.0)) && node.flag("sortable") {
                            text.push_str(if node.flag("sort_descending") {" ▾"} else {" ▴"});
                        }
                        let (header_rect, _) = ui.allocate_exact_size(Vec2::new(*width,header_height),egui::Sense::hover());
                        let mut button_rect = header_rect;
                        button_rect.min.x += ui.spacing().button_padding.x;
                        if column["resizable"] == true { button_rect.max.x -= 4.0; }
                        let sense = if node.flag("sortable") { egui::Sense::click() } else { egui::Sense::hover() };
                        let response = ui.interact(button_rect, ui.id().with(("column-header", column["index"].as_u64())), sense).on_hover_text(&text);
                        ui.painter().with_clip_rect(ui.clip_rect().intersect(button_rect)).text(
                            button_rect.left_center(), egui::Align2::LEFT_CENTER, &text,
                            TextStyle::Body.resolve(ui.style()), ui.visuals().weak_text_color());
                        ui.advance_cursor_after_rect(header_rect);
                        if response.clicked() && node.flag("sortable") {
                            self.input(node,"sort",json!({"column":column["index"],"descending":!node.flag("sort_descending")}));
                        }
                        if column["resizable"] == true {
                            // Reserve the edge for dragging. Overlapping the
                            // button lets its click sense steal native drags.
                            let rect = egui::Rect::from_center_size(egui::pos2(header_rect.right(),header_rect.center().y),Vec2::new(8.0,header_rect.height()));
                            ui.interact(rect,ui.id().with(("column-width",column["index"].as_u64())),egui::Sense::drag()).on_hover_cursor(egui::CursorIcon::ResizeHorizontal);
                            let key = (node.id.clone(), column["index"].as_u64().unwrap_or(0));
                            if !ui.is_enabled() {
                                self.column_drag_origins.remove(&key);
                            }
                            // Preserve event order: a press and its first move
                            // can share a frame. egui's final-position hit test
                            // then misses a grab that started on this edge.
                            for event in ui.input(|input| input.raw.events.clone()) {
                                match event {
                                    egui::Event::PointerButton {pos, button:egui::PointerButton::Primary, pressed:true, ..} => {
                                        self.column_drag_origins.remove(&key);
                                        if ui.is_enabled() && rect.contains(pos) && ui.clip_rect().contains(pos)
                                            && ui.ctx().layer_id_at(pos) == Some(ui.layer_id()) {
                                            self.column_drag_origins.insert(key.clone(), (pos.x, *width));
                                        }
                                    }
                                    egui::Event::PointerMoved(pos) => {
                                        if let Some((start, original)) = self.column_drag_origins.get(&key) {
                                            self.column_widths.insert(key.clone(), (*original + pos.x - *start).clamp(40.0,4000.0));
                                        }
                                    }
                                    egui::Event::PointerButton {pos, button:egui::PointerButton::Primary, pressed:false, ..} => {
                                        if let Some((start, original)) = self.column_drag_origins.remove(&key) {
                                            let resized = (original + pos.x - start).clamp(40.0,4000.0);
                                            self.column_widths.insert(key.clone(), resized);
                                            self.input(node,"resize_column",json!({"column":column["index"],"width":resized.round() as u64}));
                                        }
                                    }
                                    _ => {}
                                }
                            }
                            if !ui.input(|input| input.pointer.primary_down()) {
                                self.column_drag_origins.remove(&key);
                            }
                        }
                    }
                });
                }
                let rows = egui::ScrollArea::vertical().id_salt(("rows",offset)).auto_shrink([false,!fill_height])
                    .min_scrolled_height(0.0)
                    .max_height((height-header_space).max(header_height)).show(ui, |ui| {
                        ui.spacing_mut().item_spacing.y = row_gap(node);
                        if node.array("rows").is_empty() {
                            let empty = node.text("empty_text");
                            ui.weak(if empty.is_empty() { "—" } else { empty });
                        }
                        self.table_rows(ui,node,&node.props,&columns,&widths,row_header_width,0);
                        keep_chosen_row_in_view(ui, node, &columns);
                    });
                let scrolling_down = ui.input(|input| input.pointer.latest_pos().is_some_and(|point| rows.inner_rect.contains(point))
                    && input.raw.events.iter().any(|event| matches!(event, egui::Event::MouseWheel { delta, .. } if delta.y < 0.0)));
                at_end = (rows.state.offset.y > 0.0 || scrolling_down)
                    && rows.state.offset.y + rows.inner_rect.height() >= rows.content_size.y-40.0;
            });
        let response_for_audit = ui.interact(
            response.inner_rect,
            ui.id().with("table-audit"),
            egui::Sense::hover(),
        );
        self.record(ui, node, &response_for_audit);
        ui.memory_mut(|memory| {
            memory.set_focus_lock_filter(
                focus_id,
                egui::EventFilter {
                    horizontal_arrows: true,
                    vertical_arrows: true,
                    ..Default::default()
                },
            )
        });
        let request = (node.props["model"].clone(), offset, total);
        if at_end && end >= total && self.table_end_requests.get(&node.id) != Some(&request) {
            // Reaching an intermediate presentation page is not the end of the
            // Qt model. Repeated requests otherwise append rows every frame and
            // race the refreshed document while the user remains at the bottom.
            self.table_end_requests.insert(node.id.clone(), request);
            self.input(node, "range", json!({"offset": offset, "end": true}));
        }
        self.paging(ui, node, &node.props);
    }

    fn table_rows(
        &mut self,
        ui: &mut Ui,
        node: &Node,
        props: &Value,
        columns: &[&Value],
        widths: &[f32],
        row_header_width: f32,
        depth: usize,
    ) {
        if let Some(rows) = props["rows"].as_array() {
            let first = props["offset"].as_u64().unwrap_or(0) as usize;
            let striped = tree_step(node, 0) <= 0.0 && depth == 0;
            for (place, row) in rows.iter().enumerate() {
                let height =
                    row_height(ui, node).max(wrapped_row_height(ui, node, row, columns, widths));
                let tall = height > control_height(ui);
                // A row that is chosen as a whole is marked as a whole, not cell by cell.
                let whole = chosen_as_a_whole(row, columns);
                // A colour that all cells of a row share is the colour of the row.
                let shade = row["cells"]
                    .as_array()
                    .and_then(|cells| {
                        let first = cells.first()?["background"].as_str()?;
                        cells
                            .iter()
                            .all(|cell| cell["background"] == first && cell["editable"] != true)
                            .then(|| Color32::from_hex(first).ok())
                    })
                    .flatten();
                ui.push_id(row["path"].to_string(), |ui| {
                    let row_width = widths.iter().sum::<f32>()
                        + row_header_width
                        + ui.spacing().item_spacing.x
                            * (widths.len() + usize::from(row_header_width > 0.0)).saturating_sub(1) as f32;
                    let row_rect = egui::Rect::from_min_size(
                        ui.cursor().min,
                        Vec2::new(row_width.max(ui.available_width()), height),
                    );
                    if whole {
                        ui.data_mut(|data| data.insert_temp(chosen_row_id(node), row_rect.y_range()));
                        ui.painter().rect_filled(row_rect, f32::from(look::RADIUS), ui.visuals().selection.bg_fill);
                    } else if let Some(shade) = shade {
                        ui.painter().rect_filled(row_rect, f32::from(look::RADIUS), shade);
                    } else if striped && (first + place) % 2 == 1 {
                        ui.painter().rect_filled(row_rect, f32::from(look::RADIUS), look::colours(ui).stripe);
                    }
                    ui.horizontal(|ui| {
                        if node.flag("row_headers") {
                            ui.add_sized(Vec2::new(row_header_width, height), egui::Label::new(row["label"].as_str().unwrap_or("")).truncate());
                        }
                        for (column, width) in columns.iter().zip(widths) {
                            let col = column["index"].as_u64().unwrap_or(0) as usize;
                            let cell = &row["cells"][col];
                            ui.push_id(col, |ui| {
                                ui.allocate_ui_with_layout(Vec2::new(*width, height), egui::Layout::left_to_right(egui::Align::Center), |ui| {
                                    // Empty/check-only cells still occupy their column.
                                    // Otherwise the next editor slides left on those rows.
                                    ui.set_min_width(*width);
                                    // A tree's first column gives up the room for its steps and
                                    // arrows, so the columns stay under their headings.
                                    let step = if col == 0 { tree_step(node, depth) } else { 0.0 };
                                    let width = &(*width - step);
                                    if step > 0.0 {
                                        let gap = std::mem::take(&mut ui.spacing_mut().item_spacing.x);
                                        ui.add_space(step - TREE_STEP);
                                        if row["children"] != true {
                                            ui.add_space(TREE_STEP);
                                        } else if look::fold_arrow(ui, row["expanded"] == true, TREE_STEP).clicked() {
                                            self.input(node, "expand", json!({"path": row["path"], "expanded": row["expanded"] != true}));
                                        }
                                        ui.spacing_mut().item_spacing.x = gap;
                                    }
                                    if let Ok(control) = serde_json::from_value::<Node>(cell["control"].clone()) {
                                        // The cell runs left to right; what belongs under each other in it must not.
                                        if is_stacked(&control) {
                                            ui.vertical(|ui| {
                                                ui.set_max_width(*width);
                                                self.node(ui, &control);
                                            });
                                        } else {
                                            self.node(ui, &control);
                                        }
                                    } else {
                                        let mut text_width = *width;
                                        if let Some(check) = cell["check"].as_u64() {
                                            let mut checked = check == 2;
                                            let response = ui.add_enabled_ui(cell["enabled"] != false, |ui| look::checkbox(ui, &mut checked, "")).inner;
                                            text_width = (text_width - response.rect.width() - ui.spacing().item_spacing.x).max(0.0);
                                            if response.changed() {
                                                self.input(node, "check_cell", json!({"path": row["path"], "column": col, "check": if checked {2} else {0}}));
                                            }
                                            let tooltip = cell["tooltip"].as_str().filter(|text| !text.is_empty())
                                                .unwrap_or(cell["text"].as_str().unwrap_or(""));
                                            response.on_hover_text(tooltip).on_disabled_hover_text(tooltip);
                                        }
                                        // A checkable item still has an independent selectable/editable name.
                                        if cell["editable"] == true {
                                            let key = format!("{}:{}:{}", node.id, row["path"], col);
                                            let mut text = self.edit_text(&key, node.revision, cell["text"].as_str().unwrap_or(""));
                                            let background = Color32::from_hex(cell["background"].as_str().unwrap_or(""))
                                                .unwrap_or(if cell["selected"] == true { ui.visuals().selection.bg_fill } else { ui.visuals().extreme_bg_color });
                                            let response = ui.add_enabled_ui(cell["enabled"] != false, |ui| ui.add_sized(Vec2::new(text_width, control_height(ui)),
                                                egui::TextEdit::singleline(&mut text).desired_width(0.0).margin(FIELD_MARGIN)
                                                    .text_color_opt(if cell["selected"] == true {
                                                        None
                                                    } else {
                                                        Color32::from_hex(cell["foreground"].as_str().unwrap_or("")).ok()
                                                    })
                                                    .vertical_align(egui::Align::Center).background_color(background))).inner;
                                            if response.clicked() {
                                                self.input(node, "select", json!({"path":row["path"],"column":col,"mode":"click"}));
                                            }
                                            if response.changed() {
                                                if let Some(entry) = self.edits.get_mut(&key) { entry.value = text.clone(); }
                                                self.input(node, "cell", json!({"path": row["path"], "column": col, "text": text}));
                                            } else if !response.has_focus() && self.take_back_text(&key) {
                                                ui.request_repaint();
                                            }
                                            response.on_hover_text(cell["tooltip"].as_str().unwrap_or(""));
                                        } else if !cell["text"].as_str().unwrap_or("").is_empty() || cell["check"].is_null() {
                                            let mut text = RichText::new(cell["text"].as_str().unwrap_or(""));
                                            if cell["bold"] == true { text = text.strong(); }
                                            if cell["italic"] == true { text = text.italics(); }
                                            if cell["selected"] == true { text = text.color(ui.visuals().selection.stroke.color); }
                                            else if let Ok(color) = Color32::from_hex(cell["foreground"].as_str().unwrap_or("")) { text = text.color(color); }
                                            let icon = node.icon_size().zip(self.textures.get(cell["image"].as_str().unwrap_or("")));
                                            let mut button = if let Some((size, texture)) = icon {
                                                // left_text prepends each atom in turn: the icon is
                                                // listed last so it is drawn first, as Qt places it.
                                                // A row taller than one line wraps its text, as Qt does.
                                                egui::Button::selectable(cell["selected"] == true && !whole, "")
                                                    .left_text((text, egui::AtomExt::atom_size(egui::Image::new(texture), size)))
                                                    .wrap_mode(if tall { egui::TextWrapMode::Wrap } else { egui::TextWrapMode::Truncate })
                                            } else {
                                                egui::Button::selectable(cell["selected"] == true && !whole, "").left_text(text).truncate()
                                            };
                                            if cell["selected"] != true && shade.is_none()
                                                // A selectable cell draws no frame, so a row colour needs one to show.
                                                && let Ok(color) = Color32::from_hex(cell["background"].as_str().unwrap_or("")) {
                                                button = button.fill(color).frame(true).frame_when_inactive(true).stroke(egui::Stroke::NONE);
                                            }
                                            let response = ui.add_enabled_ui(cell["enabled"] != false,|ui|ui.add_sized(Vec2::new(text_width,height),button)).inner;
                                            if response.clicked() || response.double_clicked() {
                                                response.request_focus();
                                                self.table_focus.insert(node.id.clone(),response.id);
                                                let mode = if response.double_clicked() { "double" } else if ui.input(|i| i.modifiers.shift) { "range" }
                                                    else if ui.input(|i| i.modifiers.command) { "toggle" } else { "click" };
                                                self.input(node, "select", json!({"path": row["path"], "column": col, "mode": mode}));
                                            }
                                            if response.has_focus() { self.table_focus.insert(node.id.clone(),response.id); }
                                            if response.secondary_clicked() && node.flag("context_menu") {
                                                self.input(node, "menu", json!({"path": row["path"], "column": col}));
                                            }
                                            response.on_hover_text(cell["tooltip"].as_str().unwrap_or(""));
                                        }
                                    }
                                });
                            });
                        }
                    });
                    if row["nested"].is_object() {
                        self.table_rows(ui, node, &row["nested"], columns, widths, row_header_width, depth + 1);
                        self.paging(ui,node,&row["nested"]);
                    }
                });
            }
        }
    }
}

/// One step to the right in a tree; the arrow that opens a row stands in it.
const TREE_STEP: f32 = 18.0;

/// How far a row's name stands from the left edge of a tree's first column.
/// Every row of a table on this page, the open rows of a tree with how deep they stand.
fn each_row(props: &Value, depth: usize, visit: &mut impl FnMut(&Value, usize)) {
    for row in props["rows"].as_array().into_iter().flatten() {
        visit(row, depth);
        if row["nested"].is_object() {
            each_row(&row["nested"], depth + 1, visit);
        }
    }
}

fn chosen_as_a_whole(row: &Value, columns: &[&Value]) -> bool {
    row["cells"].as_array().is_some_and(|cells| {
        columns
            .iter()
            .all(|column| cells[column["index"].as_u64().unwrap_or(0) as usize]["selected"] == true)
    })
}

/// Where the place of a table's chosen row is kept, from top to bottom.
fn chosen_row_id(node: &Node) -> egui::Id {
    egui::Id::new(("chosen-row", &node.id))
}

/// Which row was chosen last, how high its list was, and whether the row stood in it in full.
#[derive(Clone, Default)]
struct ChosenRow {
    path: String,
    height: f32,
    shown: bool,
}

/// Scrolls to a row when it is chosen, and back to it when the list gets shorter around it.
/// Someone who scrolled away from the chosen row stays where they are.
fn keep_chosen_row_in_view(ui: &Ui, node: &Node, columns: &[&Value]) {
    let mut chosen = Vec::new();
    each_row(&node.props, 0, &mut |row, _| {
        if chosen_as_a_whole(row, columns) {
            chosen.push(row["path"].to_string());
        }
    });
    let id = chosen_row_id(node).with("last");
    let place = ui.data(|data| data.get_temp::<egui::Rangef>(chosen_row_id(node)));
    let (Some(place), [path]) = (place, chosen.as_slice()) else {
        ui.data_mut(|data| data.remove::<ChosenRow>(id));
        return;
    };
    let view = ui.clip_rect().shrink(ui.visuals().clip_rect_margin);
    let last = ui
        .data(|data| data.get_temp::<ChosenRow>(id))
        .unwrap_or_default();
    let shown = place.min >= view.top() - 1.0 && place.max <= view.bottom() + 1.0;
    let shorter = view.height() < last.height - 0.5;
    let scroll = !shown && (last.path != *path || (shorter && last.shown));
    if scroll {
        let row = egui::Rect::from_x_y_ranges(view.x_range(), place);
        ui.scroll_to_rect_animation(row, None, egui::style::ScrollAnimation::none());
    }
    let now = ChosenRow {
        path: path.clone(),
        height: view.height(),
        shown: shown || scroll,
    };
    ui.data_mut(|data| data.insert_temp(id, now));
}

/// The room of a cell's check box and the gap after it.
const CHECK_WIDTH: f32 = 26.0;

fn tree_step(node: &Node, depth: usize) -> f32 {
    let opens = node.array("rows").iter().any(|row| row["children"] == true);
    if node.flag("tree") && opens {
        (depth + 1) as f32 * TREE_STEP
    } else {
        0.0
    }
}

/// The size of an icon in a button.
const ICON_SIZE: f32 = 16.0;
/// The widest a number box gets: a number needs no more.
const NUMBER_WIDTH: f32 = 120.0;

/// Room for the sign that copies a text that can only be read.
const COPY_WIDTH: f32 = 26.0;

/// From a field's edge to its text.
const FIELD_MARGIN: egui::Margin = egui::Margin {
    left: 8,
    right: 8,
    top: 3,
    bottom: 3,
};
/// Between a list's header and its first row.
const HEADER_GAP: f32 = 2.0;

/// Between two rows of a list: nothing, unless the rows hold fields to type in.
fn row_gap(node: &Node) -> f32 {
    let fields = node.array("rows").iter().any(|row| {
        row["cells"].as_array().is_some_and(|cells| {
            cells
                .iter()
                .any(|cell| cell["editable"] == true || cell["control"].is_object())
        })
    });
    if fields { 4.0 } else { 0.0 }
}

const MODEL_WORKSPACE: &str = "new_item_model_workspace_splitter";

/// A form narrower than this stands each field under its caption instead of beside it.
const FORM_WIDTH: f32 = 220.0;

/// Several lines that each say "name: value", with the names quieter than the values.
fn named_lines(ui: &Ui, node: &Node) -> Option<egui::text::LayoutJob> {
    let text = node.text("text");
    if node.flag("bold") || !node.array("links").is_empty() || text.lines().count() < 2 {
        return None;
    }
    let mut job = egui::text::LayoutJob::default();
    let font = TextStyle::Body.resolve(ui.style());
    for (index, line) in text.lines().enumerate() {
        let (name, value) = line.split_once(": ").filter(|(name, _)| name.len() <= 40)?;
        let format = |colour| egui::TextFormat::simple(font.clone(), colour);
        let start = if index > 0 { "\n" } else { "" };
        job.append(
            &format!("{start}{name}: "),
            0.0,
            format(ui.visuals().weak_text_color()),
        );
        job.append(value, 0.0, format(ui.visuals().text_color()));
    }
    Some(job)
}

/// A name in front of its field or value is quieter than what it names.
fn is_caption(node: &Node) -> bool {
    !node.flag("bold") && node.text("text").trim_end().ends_with(':')
}

/// A button that opens and closes a section says so with an arrow before its words.
fn is_fold(label: &str) -> bool {
    label.starts_with(['▸', '▾', '▶', '▼'])
}

/// One line of words stands level with the control beside it; anything taller starts at the top.
fn cell_layout(ui: &Ui, node: &Node, width: f32) -> egui::Layout {
    if node.kind == "label" && estimate_height(ui, node, width) <= control_height(ui) {
        egui::Layout::left_to_right(egui::Align::Center)
    } else {
        egui::Layout::top_down(egui::Align::Min)
    }
}

/// How wide a side pane must be for its widest field, button or heading to show whole.
fn pane_minimum(ui: &Ui, node: &Node) -> f32 {
    let widest = |nodes: &[Node]| {
        nodes
            .iter()
            .map(|child| pane_minimum(ui, child))
            .fold(0.0, f32::max)
    };
    match node.kind.as_str() {
        "scroll" => widest(&node.children) + ui.spacing().scroll.allocated_width(),
        "group" => widest(&node.children) + 2.0 * look::GAP,
        "column" | "tabs" => widest(&node.children),
        "grid" => {
            let mut rows = BTreeMap::<i32, f32>::new();
            for child in &node.children {
                *rows
                    .entry(child.cell.unwrap_or([0, 0, 1, 1])[0])
                    .or_default() += pane_minimum(ui, child) + ui.spacing().item_spacing.x;
            }
            rows.values().copied().fold(0.0, f32::max)
        }
        // A row wraps: it needs room for its widest part only.
        "row" => widest(&node.children),
        "table" => 220.0,
        "label" => minimum_width(ui, node).min(160.0),
        _ => minimum_width(ui, node),
    }
}

/// The panes that keep their width when the window gets wider: a list or a form gains nothing
/// from more room, the 3D view beside it does. Each with its place in the split and its width.
fn kept_panes(node: &Node) -> Vec<(usize, f32)> {
    node.array("keep")
        .iter()
        .filter_map(|pair| {
            Some((
                pair.get(0)?.as_u64()? as usize,
                pair.get(1)?.as_f64()? as f32,
            ))
        })
        .collect()
}

/// Gives the kept panes their width (`chosen`: the width the user dragged them to) and shares
/// the rest between the others. Together they never take more than `most` of the page.
fn keep_panes(
    sizes: &mut [f32],
    indices: &[usize],
    kept: &[(usize, f32)],
    chosen: bool,
    most: f32,
    text_scale: f32,
    available: f32,
) {
    let kept: Vec<(usize, f32)> = kept
        .iter()
        .copied()
        .filter(|(index, _)| indices.contains(index))
        .collect();
    let others: Vec<usize> = indices
        .iter()
        .copied()
        .filter(|index| kept.iter().all(|(pane, _)| pane != index))
        .collect();
    if kept.is_empty() || others.is_empty() {
        return;
    }
    let wanted: Vec<f32> = kept
        .iter()
        .map(|(index, width)| {
            if chosen && sizes[*index] > 0.0 {
                sizes[*index].max(120.0)
            } else {
                width * text_scale
            }
        })
        .collect();
    let limit = if chosen { 0.85 } else { most };
    let shrink = (available * limit / wanted.iter().sum::<f32>().max(1.0)).min(1.0);
    let mut left = available;
    for ((index, _), width) in kept.iter().zip(&wanted) {
        sizes[*index] = width * shrink;
        left -= sizes[*index];
    }
    let shares: f32 = others.iter().map(|index| sizes[*index]).sum();
    for index in &others {
        sizes[*index] = if shares > 0.0 {
            left * sizes[*index] / shares
        } else {
            left / others.len() as f32
        };
    }
}

/// Give each pane at least its minimum, taken from the panes that have more than theirs.
fn widen_panes(sizes: &mut Vec<f32>, indices: &[usize], minimums: &[f32], available: f32) {
    let required = indices.iter().max().copied().unwrap_or(0) + 1;
    if sizes.len() < required {
        sizes.resize(required, 0.0);
    }
    let total = indices.iter().map(|index| sizes[*index]).sum::<f32>();
    if total <= 0.0 || indices.iter().any(|index| sizes[*index] <= 0.0) {
        return;
    }
    let mut lengths: Vec<f32> = indices
        .iter()
        .map(|index| sizes[*index] * available / total)
        .collect();
    let missing: f32 = lengths
        .iter()
        .zip(minimums)
        .map(|(length, minimum)| (minimum - length).max(0.0))
        .sum();
    let spare: f32 = lengths
        .iter()
        .zip(minimums)
        .map(|(length, minimum)| (length - minimum).max(0.0))
        .sum();
    if missing <= 0.0 || spare <= 0.0 {
        return;
    }
    let share = (missing / spare).min(1.0);
    for (length, minimum) in lengths.iter_mut().zip(minimums) {
        if *length < *minimum {
            *length = *minimum;
        } else {
            *length -= (*length - *minimum) * share;
        }
    }
    for (index, length) in indices.iter().zip(lengths) {
        sizes[*index] = length;
    }
}

/// Whether nothing of this part shows now.
fn is_blank(node: &Node) -> bool {
    match node.kind.as_str() {
        "label" => node.text("text").is_empty() && node.text("image").is_empty(),
        "column" | "row" | "grid" | "group" => {
            !node.flag("checkable") && node.children.iter().all(is_blank)
        }
        _ => false,
    }
}

/// Whether anything in this part is a panel already, or a picture that fills its own place.
fn holds_panels(node: &Node) -> bool {
    match node.kind.as_str() {
        "group" => !node.flag("plain") || node.children.iter().any(holds_panels),
        "viewport" | "split" | "image_crop" | "picture" => true,
        _ => node.children.iter().any(holds_panels),
    }
}

/// Whether the names of pages stand above all else in this part: pages to choose between, or a
/// menu.
fn has_page_names(node: &Node) -> bool {
    if node.kind == "tabs" {
        let pages = node
            .array("tabs")
            .iter()
            .filter(|tab| tab["visible"] != false)
            .count();
        // Pages that are all open beside each other leave nothing to choose.
        return !node.array("trailing").is_empty()
            || pages > (node.number("open_pages", 1.0) as usize).max(1);
    }
    let mut parts = node.children.iter().filter(|child| !is_blank(child));
    (node.kind == "column" || node.kind == "group" && node.flag("plain"))
        && parts.next().is_some_and(has_page_names)
        && parts.next().is_none()
}

/// How much room the open names behind a page row's fold take beside each other.
fn folded_names_width(ui: &Ui, node: &Node) -> f32 {
    let font = TextStyle::Button.resolve(ui.style());
    node.array("tabs")
        .iter()
        .filter(|tab| tab["visible"] != false && tab["advanced"] == true)
        .map(|tab| {
            let name = tab["text"].as_str().unwrap_or("").to_owned();
            let text = ui
                .painter()
                .layout_no_wrap(name, font.clone(), Color32::PLACEHOLDER)
                .size()
                .x;
            text + 2.0 * ui.spacing().button_padding.x + ui.spacing().item_spacing.x
        })
        .sum()
}

/// The hidden Qt inspector has different font metrics and minimum-size hints. Its disclosures
/// must not change the orientation of the model workspace.
fn panes_beside(node: &Node) -> bool {
    node.name == MODEL_WORKSPACE || node.flag("horizontal")
}

/// The most of a view's height that the list under it takes.
const LIST_BELOW: f32 = 0.38;

/// How wide the list of a view (its second pane) is beside the view, and how high under it.
fn list_beside_view(ui: &Ui, node: &Node, room: Vec2) -> (f32, f32) {
    let scale = (TextStyle::Body.resolve(ui.style()).size / 14.0).clamp(1.0, 1.5);
    // The user's own width, or what the names in the list need.
    let width = match kept_panes(node).first() {
        Some((_, width)) => *width * scale,
        None => list_width(ui, &node.children[1]).clamp(200.0 * scale, 380.0 * scale),
    };
    let most = room.y * LIST_BELOW;
    let height = most_height(ui, &node.children[1], room.x - 2.0 * look::GAP)
        .map_or(most, |height| (height + 2.0 * look::GAP).min(most));
    (width, height)
}

/// The width that shows every open row of the list in `node` whole.
fn list_width(ui: &Ui, node: &Node) -> f32 {
    if node.kind != "table" {
        return node
            .children
            .iter()
            .map(|child| list_width(ui, child))
            .fold(0.0, f32::max);
    }
    let around = 2.0 * (ui.spacing().button_padding.x + ui.spacing().item_spacing.x);
    let columns = node.array("columns");
    let texts: f32 = columns
        .iter()
        .filter(|column| column["hidden"] != true)
        .map(|column| {
            let index = column["index"].as_u64().unwrap_or(0) as usize;
            (widest_cell(ui, node, index) + around).max(48.0)
        })
        .sum();
    texts + ui.spacing().scroll.allocated_width() + 2.0 * look::GAP
}

fn text_width(ui: &Ui, text: &str) -> f32 {
    ui.painter()
        .layout_no_wrap(
            text.to_owned(),
            TextStyle::Body.resolve(ui.style()),
            ui.visuals().text_color(),
        )
        .size()
        .x
}

/// `text` with "…" at its end when it is wider than `width`; None when it fits.
fn shortened(ui: &Ui, text: &str, width: f32) -> Option<String> {
    if text.len() > 2048 || text_width(ui, text) <= width {
        return None;
    }
    let letters: Vec<char> = text.chars().collect();
    let cut = |kept: usize| letters[..kept].iter().chain(&['…']).collect::<String>();
    let (mut low, mut high) = (0, letters.len());
    while high - low > 1 {
        let middle = (low + high) / 2;
        if text_width(ui, &cut(middle)) <= width {
            low = middle;
        } else {
            high = middle;
        }
    }
    Some(cut(low))
}

/// How wide the widest cell of a column is, with what stands in front of its text: the open
/// rows of a tree count too, each with its steps.
fn widest_cell(ui: &Ui, node: &Node, cell: usize) -> f32 {
    let mut widest = 0.0_f32;
    each_row(&node.props, 0, &mut |row, depth| {
        let data = &row["cells"][cell];
        let words = data["text"].as_str().unwrap_or("");
        let mut width = if cell == 0 {
            tree_step(node, depth)
        } else {
            0.0
        };
        if !words.is_empty() {
            width += text_width(ui, words);
        }
        if data["control"]["kind"] == "choice" {
            // The chosen text, beside the arrow that opens the list.
            width += text_width(ui, data["control"]["props"]["text"].as_str().unwrap_or(""))
                + control_height(ui)
                + ui.spacing().item_spacing.x
                + FIELD_MARGIN.sum().x;
        }
        if data["check"].is_u64() {
            width += CHECK_WIDTH;
        }
        if data["image"].is_string() {
            width += node.icon_size().map_or(0.0, |size| size.x + 4.0);
        }
        widest = widest.max(width);
    });
    widest
}

/// Whether panes beside each other fill this part, so that they are the panels.
fn holds_split(node: &Node) -> bool {
    (node.kind == "split"
        && (panes_beside(node) || node.number("beside", 0.0) > 0.0 || node.flag("beside_view"))
        && node.children.len() > 1)
        || node.children.iter().any(holds_split)
}

fn step_text(index: usize, step: &Value) -> String {
    let label = step["text"].as_str().unwrap_or("");
    let mark = match step["state"].as_str() {
        Some("completed") => " ✓",
        Some("warning") => " !",
        Some("blocked") => " ×",
        _ => "",
    };
    format!("{}  {label}{mark}", index + 1)
}

/// How wide the row of steps is when it stays on one line.
fn steps_width(ui: &Ui, node: &Node) -> f32 {
    let steps = node.array("steps");
    let text: f32 = steps
        .iter()
        .enumerate()
        .map(|(index, step)| mod_management::mode_width(ui, &step_text(index, step)))
        .sum();
    text + ui.spacing().item_spacing.x * steps.len().saturating_sub(1) as f32
}

/// Where the page theme keeps CDMW's smallest font size, in pixels (P11).
pub(crate) const MIN_FONT_PIXELS_KEY: &str = "cdmw_min_font_pixels";

/// The smallest font this page may draw, as CDMW sent it.
pub(crate) fn min_font_pixels(ctx: &egui::Context) -> f32 {
    ctx.data(|data| data.get_temp::<f32>(egui::Id::new(MIN_FONT_PIXELS_KEY)))
        .unwrap_or(8.0)
}

fn readable_color(mut foreground: Color32, background: Color32) -> Color32 {
    let light =
        look::contrast(background, Color32::BLACK) > look::contrast(background, Color32::WHITE);
    for _ in 0..24 {
        if look::contrast(foreground, background) >= 4.5 {
            break;
        }
        let adjust = |channel: u8| {
            if light {
                (channel as f32 * 0.85) as u8
            } else {
                channel.saturating_add(16)
            }
        };
        foreground = Color32::from_rgb(
            adjust(foreground.r()),
            adjust(foreground.g()),
            adjust(foreground.b()),
        );
    }
    foreground
}

fn default_button(node: &Node) -> Option<&Node> {
    if node.kind == "button" && node.enabled && node.flag("default") {
        Some(node)
    } else {
        node.children.iter().find_map(default_button)
    }
}

/// Whether a scroll area showed its bar, how often it changed its mind, and for what size.
#[derive(Clone, Copy, Default)]
struct BarState {
    shown: bool,
    turns: u8,
    view: Vec2,
    /// How tall the contents were without the bar and with it.
    content: [Option<f32>; 2],
}

/// Contents that are less than this much too tall are the rounding of their rows to whole
/// screen pixels, not something to scroll to.
const ROUNDING_SLACK: f32 = 2.0;

/// A scroll area whose bar does not come and go by itself.
///
/// The bar takes room from the contents. Contents that fill the area to the pixel then become
/// a little taller or shorter with it, the bar follows, and the whole page shakes, which is
/// what the shop list did at 150 % display scaling. So rounding never brings the bar, and a
/// bar that has changed its mind twice for the same contents stays.
fn steady_scroll<R>(
    ui: &mut Ui,
    id_source: impl std::hash::Hash + std::fmt::Debug,
    area: egui::ScrollArea,
    add: impl FnOnce(&mut Ui) -> R,
) -> R {
    let id = ui.id().with(("steady-scroll", id_source));
    let mut state: BarState = ui.data(|data| data.get_temp(id)).unwrap_or_default();
    let output = area
        .scroll_bar_visibility(if state.shown {
            egui::scroll_area::ScrollBarVisibility::AlwaysVisible
        } else {
            egui::scroll_area::ScrollBarVisibility::AlwaysHidden
        })
        .show(ui, add);
    let (view, content) = (output.inner_rect.size(), output.content_size.y);
    let before = state.content[usize::from(state.shown)].replace(content);
    if (view.y - state.view.y).abs() > 0.5
        || before.is_some_and(|before| (content - before).abs() > 24.0)
    {
        state.turns = 0;
    }
    let needed = content > view.y + ROUNDING_SLACK;
    if needed != state.shown && state.turns < 3 {
        state.shown = needed;
        state.turns += 1;
        ui.ctx().request_repaint();
    }
    state.view = view;
    ui.data_mut(|data| data.insert_temp(id, state));
    output.inner
}

/// Where a table keeps whether it scrolls sideways: the bar needs room under the last row.
fn wide_table_id(node: &Node) -> egui::Id {
    egui::Id::new(("wide-table", &node.id))
}

/// Where the height of a scroll area's contents is kept for the next frame.
fn scroll_content_id(node: &Node) -> egui::Id {
    egui::Id::new(("scroll-content", &node.id))
}

fn bounded_height(ui: &Ui) -> f32 {
    let value = ui.available_height();
    if value.is_finite() {
        value.clamp(0.0, 4096.0)
    } else {
        600.0
    }
}

fn control_height(ui: &Ui) -> f32 {
    (ui.text_style_height(&TextStyle::Button) + 2.0 * ui.spacing().button_padding.y)
        .max(ui.spacing().interact_size.y)
        .ceil()
}

/// A custom-painted picture's own height: its Qt minimum when it grows, else its Qt height.
fn picture_height(node: &Node) -> f32 {
    let natural = node.array("natural").get(1).and_then(Value::as_f64);
    let height = if node.flag("grow_y") {
        node.number("min_height", 120.0)
    } else {
        natural.unwrap_or_else(|| node.number("min_height", 120.0))
    };
    height.clamp(16.0, if node.flag("grow_y") { 400.0 } else { 2048.0 }) as f32
}

/// The height of a table's first count rows: the loaded rows as they are drawn, the rest
/// at the table's row height.
fn rows_height(ui: &Ui, node: &Node, columns: &[&Value], widths: &[f32], count: f32) -> f32 {
    let base = row_height(ui, node);
    let loaded: Vec<f32> = node
        .array("rows")
        .iter()
        .take(count.max(0.0) as usize)
        .map(|row| base.max(wrapped_row_height(ui, node, row, columns, widths)))
        .collect();
    loaded.iter().sum::<f32>() + (count - loaded.len() as f32).max(0.0) * base
}

/// How tall a row of tall icon rows must be for its wrapped text; nothing for one-line rows.
fn wrapped_row_height(
    ui: &Ui,
    node: &Node,
    row: &Value,
    columns: &[&Value],
    widths: &[f32],
) -> f32 {
    let stacked = columns
        .iter()
        .zip(widths)
        .filter_map(|(column, width)| {
            let cell = &row["cells"][column["index"].as_u64().unwrap_or(0) as usize];
            let control = serde_json::from_value::<Node>(cell["control"].clone()).ok()?;
            is_stacked(&control).then(|| estimate_height(ui, &control, *width))
        })
        .fold(0.0, f32::max);
    let Some(icon) = node.icon_size() else {
        return stacked;
    };
    if row_height(ui, node) <= control_height(ui) {
        return stacked;
    }
    let padding = ui.spacing().button_padding;
    columns
        .iter()
        .zip(widths)
        .map(|(column, width)| {
            let cell = &row["cells"][column["index"].as_u64().unwrap_or(0) as usize];
            let text = cell["text"].as_str().unwrap_or("");
            if text.is_empty() {
                return 0.0;
            }
            let room = width
                - 2.0 * padding.x
                - if cell["image"].is_string() {
                    icon.x + ui.spacing().icon_spacing
                } else {
                    0.0
                };
            ui.painter()
                .layout(
                    text.to_owned(),
                    TextStyle::Button.resolve(ui.style()),
                    ui.visuals().text_color(),
                    room.max(8.0),
                )
                .size()
                .y
                + 2.0 * padding.y
        })
        .fold(stacked, f32::max)
}

/// Whether a cell's control is several parts under each other.
fn is_stacked(node: &Node) -> bool {
    node.kind == "column"
        && (node.children.len() > 1 || node.children.first().is_some_and(is_stacked))
}

/// A table row's height: tall enough for the view's item icons when it shows them, as
/// Qt sizes such a row, and never less than one control.
fn row_height(ui: &Ui, node: &Node) -> f32 {
    let icon = node.icon_size().map_or(0.0, |size| size.y + 4.0);
    control_height(ui).max(icon)
}

fn layout_flexible(node: &Node) -> bool {
    match node.kind.as_str() {
        "table" => node.stretch > 0 || node.number("total", 0.0) > 8.0,
        "viewport" | "scroll" | "image_crop" => true,
        "picture" => node.flag("grow_y"),
        "text" => node.flag("multiline"),
        _ => node.children.iter().any(layout_flexible),
    }
}

/// How `room` is shared between parts by weight (a part of a fixed height has none). What a part
/// cannot use goes to the others.
fn shares(room: f32, weights: &[f32], most: &[Option<f32>]) -> Vec<f32> {
    let mut room = room;
    let mut given = vec![0.0; weights.len()];
    let mut sharing: Vec<usize> = (0..weights.len())
        .filter(|&index| weights[index] > 0.0)
        .collect();
    loop {
        let total: f32 = sharing.iter().map(|&index| weights[index]).sum();
        for &index in &sharing {
            given[index] = room * weights[index] / total.max(f32::EPSILON);
        }
        let Some(full) = sharing
            .iter()
            .copied()
            .find(|&index| most[index].is_some_and(|most| most < given[index]))
        else {
            return given;
        };
        given[full] = most[full].unwrap_or(0.0);
        room = (room - given[full]).max(0.0);
        sharing.retain(|&other| other != full);
    }
}

/// The most room a part can use, when what is in it says so: a list that asks to be no taller
/// than its rows, alone or among parts of a fixed height.
fn most_height(ui: &Ui, node: &Node, width: f32) -> Option<f32> {
    match node.kind.as_str() {
        "table" if node.flag("fit_rows") => {
            // The rows of an open tree are more than its first level.
            let rows = node
                .number("shown_rows", node.number("total", 0.0))
                .max(1.0) as f32;
            Some(
                rows * (row_height(ui, node) + row_gap(node))
                    + if node.flag("headers") {
                        control_height(ui) + HEADER_GAP
                    } else {
                        0.0
                    }
                    + if ui
                        .data(|data| data.get_temp(wide_table_id(node)))
                        .unwrap_or(false)
                    {
                        ui.spacing().scroll.allocated_width()
                    } else {
                        0.0
                    }
                    + ROUNDING_SLACK,
            )
        }
        // What follows a form stands right under it: the form is as high as it was drawn.
        "scroll" if node.flag("fit_rows") => {
            let content = ui.data(|data| data.get_temp::<f32>(scroll_content_id(node)));
            Some(
                content.unwrap_or_else(|| {
                    node.children
                        .iter()
                        .map(|child| estimate_height(ui, child, width))
                        .sum()
                }) + ROUNDING_SLACK,
            )
        }
        "column" | "group" | "tabs" => {
            // A row above the parts: the heading of a group, the names of the pages.
            let titled = node.kind == "tabs"
                || node.kind == "group" && !node.flag("plain") && !node.label.is_empty();
            let spacing = ui.spacing().item_spacing.y;
            let mut height = if titled { control_height(ui) } else { 0.0 };
            for (index, child) in node
                .children
                .iter()
                .filter(|child| !is_blank(child))
                .enumerate()
            {
                if index > 0 || titled {
                    height += spacing;
                }
                height += if layout_flexible(child) {
                    most_height(ui, child, width)?
                } else {
                    estimate_height(ui, child, width)
                };
            }
            Some(height + ROUNDING_SLACK)
        }
        _ => None,
    }
}

fn has_stretched_editor(node: &Node) -> bool {
    // An explicitly expanding editor can fill an inspector without stretching
    // every short list that happens to share the scroll area.
    node.kind == "table" && node.stretch > 0 && node.number("total", 0.0) > 0.0
        || node.kind == "text"
            && node.flag("multiline")
            && node.flag("readonly")
            && node.stretch > 0
        || node.children.iter().any(has_stretched_editor)
}

fn dialog_body(node: &Node, actions: &mut Vec<Node>) -> Option<Node> {
    if node.flag("dialog_actions") {
        actions.push(node.clone());
        return None;
    }
    let mut body = node.clone();
    body.children = node
        .children
        .iter()
        .filter_map(|child| dialog_body(child, actions))
        .collect();
    if !node.children.is_empty() && body.children.is_empty() {
        None
    } else {
        Some(body)
    }
}

fn row_child_grows(child: &Node) -> bool {
    (!matches!(
        child.kind.as_str(),
        "button" | "action" | "check" | "radio" | "label"
    ) || (child.kind == "label" && child.flag("wrap")))
        && (child.stretch > 0 || child.flag("grow_x"))
}

/// The width of a label whose lines do not break.
fn label_width(ui: &Ui, node: &Node) -> f32 {
    ui.painter()
        .layout_no_wrap(
            node.text("text").to_owned(),
            TextStyle::Body.resolve(ui.style()),
            ui.visuals().text_color(),
        )
        .size()
        .x
        + label_margins(node).sum().x
        + 4.0
}

/// Whether a text field takes so few characters that it can only be a number.
fn holds_number(node: &Node) -> bool {
    (1.0..=32.0).contains(&node.number("maximum", 0.0))
}

/// The widest a field gets, however wide the page is: a drop-down or a line of text across a
/// whole screen is harder to read, not easier.
fn field_width(ui: &Ui, node: &Node) -> Option<f32> {
    let scale = (TextStyle::Body.resolve(ui.style()).size / 12.0).max(1.0);
    match node.kind.as_str() {
        "choice" => Some(480.0 * scale),
        "text" if holds_number(node) => Some(NUMBER_WIDTH),
        "text" if !node.flag("multiline") => Some(640.0 * scale),
        _ => None,
    }
}

fn minimum_width(ui: &Ui, node: &Node) -> f32 {
    match node.kind.as_str() {
        "label" => label_width(ui, node).clamp(12.0, 200.0),
        "number" => {
            let text = format!(
                "{}{:.*}{}",
                node.text("prefix"),
                node.number("decimals", 0.0) as usize,
                node.number("value", 0.0),
                node.text("suffix")
            );
            (ui.painter()
                .layout_no_wrap(
                    text,
                    TextStyle::Button.resolve(ui.style()),
                    ui.visuals().text_color(),
                )
                .size()
                .x
                + 24.0)
                .clamp(64.0, 180.0)
        }
        "slider" => 140.0,
        "picture" => node.number("min_width", 180.0).clamp(80.0, 400.0) as f32,
        "button" | "action" | "check" | "radio" => {
            let font = TextStyle::Button.resolve(ui.style());
            if node.label.is_empty() && !node.text("image").is_empty() {
                return control_height(ui);
            }
            let label = if node.label.is_empty() && node.text("image").is_empty() {
                &node.tooltip
            } else {
                &node.label
            };
            let text = ui
                .painter()
                .layout_no_wrap(label.clone(), font, ui.visuals().text_color());
            let accessory = if matches!(node.kind.as_str(), "check" | "radio")
                || !node.text("image").is_empty()
            {
                ICON_SIZE + ui.spacing().icon_spacing
            } else {
                0.0
            };
            (text.size().x + ui.spacing().button_padding.x * 2.0 + accessory + 4.0)
                .clamp(24.0, 360.0)
        }
        "choice" if !node.flag("grow_x") && !node.flag("editable") => (ui
            .painter()
            .layout_no_wrap(
                node.text("text").to_owned(),
                TextStyle::Button.resolve(ui.style()),
                ui.visuals().text_color(),
            )
            .size()
            .x
            + ui.spacing().icon_width
            + ui.spacing().item_spacing.x
            + ui.spacing().button_padding.x * 2.0
            + 8.0)
            .clamp(80.0, 240.0),
        "text" if holds_number(node) => 96.0,
        "text" | "choice" => 150.0,
        "row" => {
            node.children
                .iter()
                .map(|child| minimum_width(ui, child))
                .sum::<f32>()
                + ui.spacing().item_spacing.x * node.children.len().saturating_sub(1) as f32
        }
        "column" | "group" | "menu" => node
            .children
            .iter()
            .map(|child| minimum_width(ui, child))
            .fold(0.0, f32::max),
        "progress" => {
            if node.flag("indeterminate") && node.text("text").is_empty() {
                control_height(ui)
            } else {
                96.0
            }
        }
        _ => 180.0,
    }
}

fn progress_text_visible(node: &Node) -> bool {
    !node.text("text").is_empty()
        && node
            .props
            .get("text_visible")
            .and_then(Value::as_bool)
            .unwrap_or(true)
}

fn progress_height(ui: &Ui, node: &Node) -> f32 {
    if progress_text_visible(node) {
        return control_height(ui);
    }
    node.props
        .get("height")
        .and_then(Value::as_f64)
        .filter(|value| *value > 0.0)
        .map_or_else(
            || control_height(ui),
            |value| (value as f32).clamp(4.0, control_height(ui).max(4.0)),
        )
}

/// A label's Qt contents margins (left, top, right, bottom), when it has any.
fn label_margins(node: &Node) -> egui::Margin {
    let values = node.array("margins");
    let side = |index: usize| {
        values
            .get(index)
            .and_then(Value::as_f64)
            .unwrap_or(0.0)
            .clamp(0.0, 48.0) as i8
    };
    egui::Margin {
        left: side(0),
        top: side(1),
        right: side(2),
        bottom: side(3),
    }
}

fn estimate_height(ui: &Ui, node: &Node, width: f32) -> f32 {
    match node.kind.as_str() {
        "label" => {
            if node.text("text").is_empty() {
                return 0.0;
            }
            let margins = label_margins(node);
            ui.painter()
                .layout(
                    node.text("text").to_owned(),
                    TextStyle::Body.resolve(ui.style()),
                    ui.visuals().text_color(),
                    (width - margins.sum().x).max(1.0),
                )
                .size()
                .y
                + margins.sum().y
        }
        "steps" => {
            if width < 900.0 {
                80.0
            } else {
                46.0
            }
        }
        "separator" => 8.0,
        "button" | "action" => {
            if !node.text("image").is_empty() {
                return (ICON_SIZE + 2.0 * ui.spacing().button_padding.y).max(control_height(ui));
            }
            let label = if node.label.is_empty() {
                &node.tooltip
            } else {
                &node.label
            };
            let text_width =
                (minimum_width(ui, node).min(width) - 2.0 * ui.spacing().button_padding.x).max(1.0);
            let text = ui.painter().layout(
                label.clone(),
                TextStyle::Button.resolve(ui.style()),
                ui.visuals().text_color(),
                text_width,
            );
            (text.size().y + 2.0 * ui.spacing().button_padding.y).max(control_height(ui))
        }
        "check" | "radio" => {
            let text_width = (width - ui.spacing().icon_width - ui.spacing().icon_spacing).max(1.0);
            let text = ui.painter().layout(
                node.label.clone(),
                TextStyle::Body.resolve(ui.style()),
                ui.visuals().text_color(),
                text_width,
            );
            text.size()
                .y
                .max(ui.spacing().icon_width)
                .max(control_height(ui))
        }
        "text" if node.flag("multiline") => 100.0,
        "table" => {
            node.number("total", 0.0).clamp(1.0, 8.0) as f32
                * (row_height(ui, node) + row_gap(node))
                + if node.flag("headers") {
                    control_height(ui) + HEADER_GAP
                } else {
                    0.0
                }
        }
        "viewport" => 260.0,
        "picture" => picture_height(node),
        "row" => {
            let spacing_x = ui.spacing().item_spacing.x;
            let mut lines: Vec<Vec<(&Node, f32)>> = Vec::new();
            let mut current: Vec<(&Node, f32)> = Vec::new();
            let mut used = 0.0f32;
            for child in &node.children {
                let child_min = minimum_width(ui, child);
                if !current.is_empty() && used + spacing_x + child_min > width {
                    lines.push(current);
                    current = Vec::new();
                    used = 0.0;
                }
                if !current.is_empty() {
                    used += spacing_x;
                }
                used += child_min;
                current.push((child, child_min));
            }
            if !current.is_empty() {
                lines.push(current);
            }
            // A row of several parts is drawn at least one control high.
            let least = if node.children.len() > 1 {
                control_height(ui)
            } else {
                0.0
            };
            let mut height = 0.0f32;
            for (line_idx, line) in lines.iter().enumerate() {
                if line_idx > 0 {
                    height += ui.spacing().item_spacing.y;
                }
                let line_min: f32 = line.iter().map(|(_, min_w)| *min_w).sum::<f32>()
                    + spacing_x * line.len().saturating_sub(1) as f32;
                let line_extra = (width - line_min).max(0.0);
                let grow_count = line
                    .iter()
                    .filter(|(child, _)| row_child_grows(child))
                    .count()
                    .max(1) as f32;
                let mut line_height = least;
                for (child, child_min) in line {
                    let child_width = if row_child_grows(child) {
                        (*child_min + line_extra / grow_count).min(width)
                    } else {
                        (*child_min).min(width)
                    };
                    line_height = line_height.max(estimate_height(ui, child, child_width));
                }
                height += line_height;
            }
            height
        }
        "split" => node
            .children
            .iter()
            .map(|child| estimate_height(ui, child, width / node.children.len().max(1) as f32))
            .fold(control_height(ui), f32::max),
        "grid" => {
            let columns = node
                .children
                .iter()
                .map(|child| {
                    let cell = child.cell.unwrap_or([0, 0, 1, 1]);
                    cell[1] + cell[3]
                })
                .max()
                .unwrap_or(1)
                .max(1);
            let mut heights = BTreeMap::<i32, f32>::new();
            for child in &node.children {
                let cell = child.cell.unwrap_or([0, 0, 1, 1]);
                let height = estimate_height(ui, child, width * cell[3] as f32 / columns as f32);
                heights
                    .entry(cell[0])
                    .and_modify(|value| *value = value.max(height))
                    .or_insert(height);
            }
            heights.values().sum::<f32>()
                + heights.len().saturating_sub(1) as f32 * ui.spacing().item_spacing.y
        }
        "group" if is_blank(node) => 0.0,
        "group" => {
            if node.flag("plain") {
                return node
                    .children
                    .iter()
                    .map(|child| estimate_height(ui, child, width))
                    .sum::<f32>()
                    + node.children.len().saturating_sub(1) as f32 * ui.spacing().item_spacing.y;
            }
            let inner_width = (width - 12.0).max(1.0);
            let content = node
                .children
                .iter()
                .map(|child| estimate_height(ui, child, inner_width))
                .sum::<f32>()
                + node.children.len().saturating_sub(1) as f32 * ui.spacing().item_spacing.y;
            let titled = node.flag("checkable") || !node.label.is_empty();
            if titled {
                content + control_height(ui) + 10.0 + ui.spacing().item_spacing.y + 12.0
            } else {
                content + 12.0
            }
        }
        "column" | "scroll" | "tabs" | "dialog" => {
            let height = node
                .children
                .iter()
                .map(|child| estimate_height(ui, child, width))
                .sum::<f32>()
                + node.children.len().saturating_sub(1) as f32 * ui.spacing().item_spacing.y;
            height
                + if node.kind == "tabs" {
                    control_height(ui) + 16.0
                } else {
                    0.0
                }
        }
        "progress" => {
            if node.flag("indeterminate") {
                control_height(ui)
            } else {
                progress_height(ui, node)
            }
        }
        _ => control_height(ui),
    }
}

pub fn apply_theme(context: &egui::Context, theme: &Value) {
    super::fonts::configure(context, theme);
    let dark = theme["dark"].as_bool().unwrap_or(true);
    let color = |key: &str, fallback: Color32| {
        theme[key]
            .as_str()
            .and_then(|value| Color32::from_hex(value).ok())
            .unwrap_or(fallback)
    };
    let theme_kind = if dark {
        egui::Theme::Dark
    } else {
        egui::Theme::Light
    };
    let mut style = (*context.style_of(theme_kind)).clone();
    style.visuals = if dark {
        egui::Visuals::dark()
    } else {
        egui::Visuals::light()
    };
    style.visuals.panel_fill = color("background", style.visuals.panel_fill);
    let panel = color("surface", color("panel", style.visuals.window_fill));
    style.visuals.window_fill = panel;
    style.visuals.window_corner_radius = egui::CornerRadius::same(look::PANEL_RADIUS);
    style.visuals.menu_corner_radius = egui::CornerRadius::same(look::RADIUS);
    style.visuals.warn_fg_color = color("warning_text", style.visuals.warn_fg_color);
    style.visuals.error_fg_color = color("error", style.visuals.error_fg_color);
    style.visuals.extreme_bg_color = color("panel", style.visuals.extreme_bg_color);
    style.visuals.override_text_color = None;
    let foreground = color("text", if dark { Color32::WHITE } else { Color32::BLACK });
    for visuals in [
        &mut style.visuals.widgets.noninteractive,
        &mut style.visuals.widgets.inactive,
        &mut style.visuals.widgets.hovered,
        &mut style.visuals.widgets.active,
        &mut style.visuals.widgets.open,
    ] {
        visuals.fg_stroke.color = foreground;
        visuals.expansion = 0.0;
        visuals.corner_radius = egui::CornerRadius::same(look::RADIUS);
    }
    style.visuals.weak_text_color = Some(color("muted", Color32::GRAY));
    // The accent itself is for the page's main button; what is chosen has the soft accent.
    let accent = color("accent", style.visuals.selection.bg_fill);
    let accent_text = color("accent_text", Color32::WHITE);
    style.visuals.selection.bg_fill = color("accent_soft", accent);
    style.visuals.selection.stroke.color = color("text_strong", accent_text);
    look::remember(
        context,
        look::Colours {
            accent,
            accent_text,
            panel,
            band: look::blend(panel, foreground, if dark { 0.085 } else { 0.07 }),
            stripe: look::blend(panel, foreground, if dark { 0.03 } else { 0.025 }),
        },
    );
    style.visuals.hyperlink_color = color("link", style.visuals.hyperlink_color);
    let button = color("button", style.visuals.widgets.inactive.bg_fill);
    let hover = color("button_hover", style.visuals.widgets.hovered.bg_fill);
    let pressed = color("button_pressed", style.visuals.widgets.active.bg_fill);
    let border = color("border", Color32::GRAY);
    let border_strong = color("border_strong", color("button_border", border));
    for (visuals, fill, border) in [
        (&mut style.visuals.widgets.inactive, button, border),
        (&mut style.visuals.widgets.hovered, hover, border_strong),
        (&mut style.visuals.widgets.active, pressed, border_strong),
        (&mut style.visuals.widgets.open, pressed, border_strong),
    ] {
        visuals.bg_fill = fill;
        visuals.weak_bg_fill = fill;
        visuals.bg_stroke = egui::Stroke::new(1.0, border);
    }
    style.visuals.widgets.noninteractive.bg_stroke.color = color(
        "border",
        style.visuals.widgets.noninteractive.bg_stroke.color,
    );
    // One font range on every surface (P11): CDMW sends its minimum in pixels.
    let min_font = theme["min_font_pixels"]
        .as_f64()
        .unwrap_or(8.0)
        .clamp(1.0, 64.0) as f32;
    let font = theme["font_pixels"]
        .as_f64()
        .unwrap_or(14.0)
        .clamp(f64::from(min_font), 64.0) as f32;
    context.data_mut(|data| data.insert_temp(egui::Id::new(MIN_FONT_PIXELS_KEY), min_font));
    for kind in [TextStyle::Body, TextStyle::Button, TextStyle::Monospace] {
        style.text_styles.insert(kind, FontId::proportional(font));
    }
    style.text_styles.insert(
        TextStyle::Small,
        FontId::proportional((font - 96.0 / 72.0).max(min_font)),
    );
    style
        .text_styles
        .insert(TextStyle::Heading, FontId::proportional(font + 4.0));
    // The one height of every button, field, drop-down and number box, as in CDMW's own pages.
    style.spacing.interact_size.y = theme["layout_metrics"]["control_height"]
        .as_f64()
        .map_or(font + 12.0, |height| height as f32);
    // The spacing the Qt stylesheet uses (P11 step 4); today's when an older host sends none.
    let metric_pair = |name: &str, fallback: Vec2| {
        theme["layout_metrics"][name]
            .as_array()
            .and_then(|pair| {
                Some(Vec2::new(
                    pair.first()?.as_f64()? as f32,
                    pair.get(1)?.as_f64()? as f32,
                ))
            })
            .unwrap_or(fallback)
    };
    style.spacing.item_spacing =
        metric_pair("item_spacing", Vec2::new(6.0, 4.0)).max(Vec2::new(6.0, 6.0));
    style.spacing.button_padding = metric_pair("frame_pad", Vec2::new(8.0, 2.0));
    style.spacing.icon_width = 14.0;
    style.spacing.icon_width_inner = 8.0;
    style.spacing.icon_spacing = 6.0;
    style.spacing.scroll = egui::style::ScrollStyle::solid();
    style.spacing.scroll.bar_width = look::SCROLL_BAR;
    context.set_style_of(theme_kind, style);
    context.set_theme(theme_kind);
}
