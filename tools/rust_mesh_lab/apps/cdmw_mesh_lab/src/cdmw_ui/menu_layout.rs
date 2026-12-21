//! What the top bar's menus are built from: a title bar, cards with a coloured
//! heading, groups with a caption, and one row for each command.

use super::*;
use std::ops::Range;

pub(super) const MENU_MARGIN: f32 = 8.0;
const CARD_MARGIN: f32 = 8.0;
/// The gap after every card and note, and so the menu's margin under the last one.
const CARD_GAP: f32 = 8.0;
const HINT_GAP: f32 = 18.0;
const HINT_PADDING: f32 = 5.0;

/// Each section of a menu keeps its own colour, so it is found again at a glance.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum CdmwMenuTone {
    Blue,
    Green,
    Amber,
    Violet,
}

impl CdmwMenuTone {
    const ALL: [Self; 4] = [Self::Blue, Self::Green, Self::Amber, Self::Violet];

    pub(super) fn colour(self, visuals: &egui::Visuals) -> Color32 {
        cdmw_readable_in(
            visuals,
            match self {
                Self::Blue => Color32::from_rgb(95, 175, 245),
                Self::Green => Color32::from_rgb(95, 200, 145),
                Self::Amber => Color32::from_rgb(236, 178, 84),
                Self::Violet => Color32::from_rgb(186, 152, 245),
            },
        )
    }
}

/// The panel's colour with `amount` of blue in it. A light theme's own selection
/// colour is nearly white, so it takes less of a stronger blue.
pub(super) fn cdmw_blue_tint(visuals: &egui::Visuals, amount: f32) -> Color32 {
    if visuals.dark_mode {
        cdmw_mix(visuals.selection.bg_fill, visuals.panel_fill, amount)
    } else {
        cdmw_mix(
            CdmwMenuTone::Blue.colour(visuals),
            visuals.panel_fill,
            amount * 0.4,
        )
    }
}

/// The menu's own background: tinted, so it does not read as part of the side
/// panel under it.
fn cdmw_menu_fill(visuals: &egui::Visuals) -> Color32 {
    cdmw_blue_tint(visuals, 0.16)
}

fn cdmw_menu_card_fill(visuals: &egui::Visuals) -> Color32 {
    let (light, amount) = if visuals.dark_mode {
        (visuals.text_color(), 0.05)
    } else {
        (Color32::WHITE, 0.85)
    };
    cdmw_mix(light, cdmw_menu_fill(visuals), amount)
}

/// A line on the menu's background, `amount` of the way to the text colour.
fn cdmw_menu_line(visuals: &egui::Visuals, amount: f32) -> Color32 {
    cdmw_mix(visuals.text_color(), cdmw_menu_fill(visuals), amount)
}

/// The room around a menu's cards; the last card brings the bottom margin itself.
pub(super) fn cdmw_menu_margin() -> egui::Margin {
    egui::Margin {
        bottom: 0,
        ..egui::Margin::same(MENU_MARGIN as i8)
    }
}

/// The window every menu is drawn in.
pub(super) fn cdmw_menu_frame(ui: &egui::Ui) -> egui::Frame {
    let visuals = ui.visuals();
    egui::Frame::popup(ui.style())
        .inner_margin(0.0)
        .corner_radius(8.0)
        .fill(cdmw_menu_fill(visuals))
        .stroke(egui::Stroke::new(
            1.5,
            cdmw_mix(CdmwMenuTone::Blue.colour(visuals), visuals.panel_fill, 0.75),
        ))
        .shadow(egui::Shadow {
            offset: [0, 8],
            blur: 28,
            spread: 6,
            color: Color32::from_black_alpha(if visuals.dark_mode { 150 } else { 70 }),
        })
}

/// The bar across the top of a menu, with its name and room for the pin and close
/// buttons. The contents under it decide how wide it is, so it is painted after them.
pub(super) struct CdmwMenuTitle {
    background: egui::layers::ShapeIdx,
    text: egui::layers::ShapeIdx,
    title: String,
    font: egui::FontId,
    top: egui::Pos2,
    height: f32,
}

impl CdmwMenuTitle {
    pub(super) fn reserve(ui: &mut egui::Ui, title: &str) -> Self {
        let title = crate::localization::tr(title);
        let font = cdmw_menu_font(ui, 1.4);
        let width = ui
            .painter()
            .layout_no_wrap(title.clone(), font.clone(), Color32::PLACEHOLDER)
            .size()
            .x;
        let button = ui.spacing().interact_size.y.max(24.0);
        let height = button + 8.0;
        let top = ui.cursor().left_top();
        let (background, text) = (
            ui.painter().add(egui::Shape::Noop),
            ui.painter().add(egui::Shape::Noop),
        );
        let spacing = std::mem::take(&mut ui.spacing_mut().item_spacing.y);
        ui.allocate_space(egui::vec2(
            width + MENU_MARGIN * 2.0 + HINT_GAP + (button + 4.0) * 2.0,
            height,
        ));
        ui.spacing_mut().item_spacing.y = spacing;
        Self {
            background,
            text,
            title,
            font,
            top,
            height,
        }
    }

    /// Paints the bar as wide as the menu became, and returns where it is.
    pub(super) fn paint(self, ui: &egui::Ui) -> egui::Rect {
        let visuals = ui.visuals();
        let fill = cdmw_blue_tint(visuals, 0.62);
        let colour = cdmw_text_on(visuals, fill);
        let rect = egui::Rect::from_min_size(
            self.top,
            egui::vec2(ui.min_rect().right() - self.top.x, self.height),
        );
        let corners = egui::CornerRadius {
            nw: 7,
            ne: 7,
            sw: 0,
            se: 0,
        };
        let galley = ui.painter().layout_no_wrap(self.title, self.font, colour);
        let place = egui::pos2(
            rect.left() + MENU_MARGIN + 4.0,
            rect.center().y - galley.size().y * 0.5,
        );
        ui.painter().set(
            self.background,
            egui::Shape::rect_filled(rect, corners, fill),
        );
        ui.painter()
            .set(self.text, egui::Shape::galley(place, galley, colour));
        rect
    }
}

/// The theme's text colour, or black or white where that cannot be read on `fill`.
fn cdmw_text_on(visuals: &egui::Visuals, fill: Color32) -> Color32 {
    let text = visuals.strong_text_color();
    if cdmw_contrast(text, fill) >= 4.5 {
        text
    } else if cdmw_contrast(Color32::WHITE, fill) >= cdmw_contrast(Color32::BLACK, fill) {
        Color32::WHITE
    } else {
        Color32::BLACK
    }
}

/// The normal text font at `scale` times its size.
fn cdmw_menu_font(ui: &egui::Ui, scale: f32) -> egui::FontId {
    let mut font = egui::TextStyle::Body.resolve(ui.style());
    font.size *= scale;
    font
}

fn cdmw_menu_card_frame(ui: &egui::Ui) -> egui::Frame {
    let visuals = ui.visuals();
    egui::Frame::NONE
        .inner_margin(CARD_MARGIN)
        .corner_radius(6.0)
        .fill(cdmw_menu_card_fill(visuals))
        .stroke(egui::Stroke::new(1.0, cdmw_menu_line(visuals, 0.16)))
}

/// A card's title in its colour, over a line. Returns the width it needs.
fn cdmw_menu_heading(ui: &mut egui::Ui, title: &str, tone: CdmwMenuTone) -> f32 {
    let colour = tone.colour(ui.visuals());
    let galley = ui.painter().layout_no_wrap(
        crate::localization::tr(title),
        cdmw_menu_font(ui, 1.2),
        colour,
    );
    let mark = 4.0;
    let inset = ui.spacing().button_padding.x.max(4.0);
    let width = mark + inset + galley.size().x;
    let height = galley.size().y + 6.0;
    let (rect, response) = ui.allocate_exact_size(
        egui::vec2(ui.available_width().max(width), height),
        egui::Sense::hover(),
    );
    response
        .widget_info(|| egui::WidgetInfo::labeled(egui::WidgetType::Label, true, galley.text()));
    let painter = ui.painter();
    let centre = rect.center().y - 1.0;
    painter.rect_filled(
        egui::Rect::from_center_size(
            egui::pos2(rect.left() + mark * 0.5, centre),
            egui::vec2(mark, galley.size().y * 0.8),
        ),
        2.0,
        colour,
    );
    painter.galley(
        egui::pos2(rect.left() + mark + inset, centre - galley.size().y * 0.5),
        galley,
        colour,
    );
    painter.hline(
        rect.x_range(),
        rect.bottom(),
        egui::Stroke::new(1.0, colour.gamma_multiply(0.45)),
    );
    ui.add_space(3.0);
    width.ceil()
}

/// A card across a whole menu, for the menus that hold panels instead of commands.
pub(super) fn cdmw_menu_card<R>(
    ui: &mut egui::Ui,
    title: &str,
    tone: CdmwMenuTone,
    body: impl FnOnce(&mut egui::Ui) -> R,
) -> R {
    let response = cdmw_menu_card_frame(ui).show(ui, |ui| {
        ui.set_width(ui.available_width());
        cdmw_menu_heading(ui, title, tone);
        body(ui)
    });
    ui.add_space(CARD_GAP - ui.spacing().item_spacing.y);
    response.inner
}

/// A line of text and buttons about the whole menu, under or over its cards.
pub(super) fn cdmw_menu_note<R>(
    ui: &mut egui::Ui,
    tone: CdmwMenuTone,
    body: impl FnOnce(&mut egui::Ui) -> R,
) -> R {
    let visuals = ui.visuals();
    let colour = tone.colour(visuals);
    let fill = cdmw_mix(colour, cdmw_menu_fill(visuals), 0.10);
    let response = egui::Frame::NONE
        .inner_margin(egui::Margin::symmetric(10, 6))
        .corner_radius(6.0)
        .fill(fill)
        .stroke(egui::Stroke::new(1.0, colour.gamma_multiply(0.45)))
        .show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal_wrapped(body).inner
        });
    ui.add_space(CARD_GAP - ui.spacing().item_spacing.y);
    response.inner
}

/// The columns of one menu, each a card. Rows fill their column, and a column is
/// as wide as its widest row was on the previous pass; egui draws a new area
/// once, unseen, to measure it.
pub(super) struct CdmwMenuColumns {
    id: egui::Id,
    /// The width of each card, and its height without the empty end that lines
    /// it up with its neighbours.
    sizes: Vec<egui::Vec2>,
    available: f32,
}

impl CdmwMenuColumns {
    pub(super) fn new(
        ui: &mut egui::Ui,
        menu: super::top_menus::CdmwTopMenu,
        count: usize,
        available: f32,
    ) -> Self {
        let id = menu.area_id().with("columns");
        let margin = cdmw_menu_card_frame(ui).total_margin().sum().x;
        let sizes = ui.data(|data| {
            (0..count)
                .map(|index| {
                    let size = data
                        .get_temp::<egui::Vec2>(id.with(index))
                        .unwrap_or_default();
                    egui::vec2(size.x + margin, size.y)
                })
                .collect()
        });
        let columns = Self {
            id,
            sizes,
            available,
        };
        // The texts and lines around the columns take their width. Left to
        // themselves they fill the menu, which then never gets narrower again.
        ui.set_max_width(columns.width().min(available));
        columns
    }

    fn line_width(&self, line: &Range<usize>) -> f32 {
        CARD_GAP * (line.len() - 1) as f32
            + self.sizes[line.clone()]
                .iter()
                .map(|size| size.x)
                .sum::<f32>()
    }

    /// The widest line of cards.
    fn width(&self) -> f32 {
        self.lines()
            .iter()
            .map(|line| self.line_width(line))
            .fold(0.0, f32::max)
    }

    /// As many columns to a line as fit in the window, so a narrow one stacks
    /// them instead of cutting them off.
    fn lines(&self) -> Vec<Range<usize>> {
        let mut lines: Vec<Range<usize>> = Vec::new();
        let mut used = 0.0;
        for (index, size) in self.sizes.iter().enumerate() {
            match lines.last_mut() {
                Some(line) if used + CARD_GAP + size.x <= self.available => {
                    line.end = index + 1;
                    used += CARD_GAP + size.x;
                }
                _ => {
                    lines.push(index..index + 1);
                    used = size.x;
                }
            }
        }
        lines
    }

    /// Draws every column; `content` fills the one whose index it is given.
    pub(super) fn show(
        &self,
        ui: &mut egui::Ui,
        titles: &[&str],
        mut content: impl FnMut(&mut egui::Ui, usize, &mut CdmwMenuColumn),
    ) {
        let frame = cdmw_menu_card_frame(ui);
        let margin = frame.total_margin().sum().x;
        let full = self.width();
        for line in self.lines() {
            // The last card of a short line ends where the longest line does,
            // and every card of a line is as tall as the tallest.
            let last = line.end - 1;
            let spare = (full - self.line_width(&line)).max(0.0);
            let height = self.sizes[line.clone()]
                .iter()
                .map(|size| size.y)
                .fold(0.0, f32::max);
            ui.horizontal_top(|ui| {
                let spacing = ui.spacing().item_spacing.x;
                ui.spacing_mut().item_spacing.x = CARD_GAP;
                for index in line {
                    ui.push_id(index, |ui| {
                        frame.show(ui, |ui| {
                            ui.vertical(|ui| {
                                ui.spacing_mut().item_spacing = egui::vec2(spacing, 2.0);
                                let measured = self.sizes[index].x - margin;
                                let width = measured + if index == last { spare } else { 0.0 };
                                ui.set_width(width);
                                let top = ui.cursor().top();
                                let tone = CdmwMenuTone::ALL[index % CdmwMenuTone::ALL.len()];
                                let mut column = CdmwMenuColumn {
                                    id: self.id.with(index),
                                    width,
                                    natural: cdmw_menu_heading(ui, titles[index], tone),
                                };
                                content(ui, index, &mut column);
                                let used = egui::vec2(column.natural, ui.cursor().top() - top);
                                ui.add_space((height - used.y).max(0.0));
                                if (used.x - measured).abs() > 0.5
                                    || (used.y - self.sizes[index].y).abs() > 0.5
                                {
                                    ui.data_mut(|data| data.insert_temp(column.id, used));
                                    ui.ctx().request_repaint();
                                }
                            });
                        });
                    });
                }
            });
            ui.add_space(CARD_GAP - ui.spacing().item_spacing.y);
        }
    }
}

pub(super) struct CdmwMenuColumn {
    id: egui::Id,
    width: f32,
    natural: f32,
}

/// One command in a menu: a full-width row with its shortcut at the right end.
pub(super) struct CdmwMenuRow<'a> {
    label: &'a str,
    hint: Option<String>,
    enabled: bool,
    selected: bool,
    danger: bool,
}

impl<'a> CdmwMenuRow<'a> {
    pub(super) fn new(label: &'a str, enabled: bool) -> Self {
        Self {
            label,
            hint: None,
            enabled,
            selected: false,
            danger: false,
        }
    }

    pub(super) fn hint(mut self, hint: Option<String>) -> Self {
        self.hint = hint;
        self
    }

    pub(super) fn selected(mut self, selected: bool) -> Self {
        self.selected = selected;
        self
    }

    pub(super) fn danger(mut self) -> Self {
        self.danger = true;
        self
    }

    pub(super) fn natural_width(&self, ui: &egui::Ui) -> f32 {
        let text = cdmw_text_width(
            ui,
            crate::localization::tr(self.label),
            egui::TextStyle::Button,
        );
        let hint = self.hint.as_ref().map_or(0.0, |hint| {
            HINT_GAP + HINT_PADDING + cdmw_text_width(ui, hint.clone(), egui::TextStyle::Small)
        });
        (text + hint + ui.spacing().button_padding.x * 2.0).ceil()
    }

    pub(super) fn show(self, ui: &mut egui::Ui, width: f32) -> egui::Response {
        let text = crate::localization::tr(self.label);
        ui.add_enabled_ui(self.enabled, |ui| {
            let size = egui::vec2(width, ui.spacing().interact_size.y);
            let (rect, response) = ui.allocate_exact_size(size, egui::Sense::click());
            response.widget_info(|| {
                egui::WidgetInfo::selected(
                    egui::WidgetType::Button,
                    ui.is_enabled(),
                    self.selected,
                    &text,
                )
            });
            if ui.is_rect_visible(rect) {
                let visuals = ui.style().interact_selectable(&response, self.selected);
                if self.selected || response.hovered() || response.has_focus() {
                    ui.painter().rect(
                        rect,
                        visuals.corner_radius,
                        visuals.weak_bg_fill,
                        if response.has_focus() {
                            visuals.bg_stroke
                        } else {
                            egui::Stroke::NONE
                        },
                        egui::StrokeKind::Inside,
                    );
                }
                let padding = ui.spacing().button_padding.x;
                ui.painter().text(
                    egui::pos2(rect.left() + padding, rect.center().y),
                    egui::Align2::LEFT_CENTER,
                    &text,
                    egui::TextStyle::Button.resolve(ui.style()),
                    if self.danger {
                        cdmw_danger_colour(ui.visuals())
                    } else {
                        visuals.text_color()
                    },
                );
                if let Some(hint) = self.hint {
                    cdmw_menu_key(ui, rect, hint);
                }
            }
            response
        })
        .inner
    }
}

/// A shortcut at the right end of its row, drawn as a key.
fn cdmw_menu_key(ui: &egui::Ui, row: egui::Rect, hint: String) {
    let visuals = ui.visuals();
    let galley = ui.painter().layout_no_wrap(
        hint,
        egui::TextStyle::Small.resolve(ui.style()),
        visuals.weak_text_color(),
    );
    let key = egui::Align2::RIGHT_CENTER.anchor_size(
        egui::pos2(row.right() - 2.0, row.center().y),
        egui::vec2(
            galley.size().x + HINT_PADDING * 2.0,
            (galley.size().y + 3.0).min(row.height() - 2.0),
        ),
    );
    ui.painter().rect(
        key,
        3.0,
        cdmw_menu_fill(visuals),
        egui::Stroke::new(1.0, cdmw_menu_line(visuals, 0.22)),
        egui::StrokeKind::Inside,
    );
    ui.painter().galley(
        key.center() - galley.size() * 0.5,
        galley,
        visuals.weak_text_color(),
    );
}

impl CdmwMenuColumn {
    /// Makes the column at least `width` wide on the next pass.
    pub(super) fn fit(&mut self, width: f32) {
        self.natural = self.natural.max(width.ceil());
    }

    pub(super) fn row(&mut self, ui: &mut egui::Ui, row: CdmwMenuRow<'_>) -> egui::Response {
        let natural = row.natural_width(ui);
        self.fit(natural);
        row.show(ui, self.width.max(natural))
    }

    /// A command with its numbers beside it at the column's right edge.
    pub(super) fn row_with(
        &mut self,
        ui: &mut egui::Ui,
        row: CdmwMenuRow<'_>,
        numbers: impl FnOnce(&mut egui::Ui),
    ) -> egui::Response {
        let id = self.id.with(row.label);
        let spacing = ui.spacing().item_spacing.x;
        let room = ui.data(|data| data.get_temp::<f32>(id)).unwrap_or_default();
        let natural = row.natural_width(ui);
        ui.horizontal(|ui| {
            let response = row.show(ui, (self.width - room - spacing).max(natural));
            let used = ui.horizontal(|ui| numbers(ui)).response.rect.width().ceil();
            if (used - room).abs() > 0.5 {
                ui.data_mut(|data| data.insert_temp(id, used));
                ui.ctx().request_repaint();
            }
            self.fit(natural + spacing + used);
            response
        })
        .inner
    }

    /// The small caption and line that start a group of rows in this column.
    pub(super) fn group(&mut self, ui: &mut egui::Ui, caption: &str) {
        let colour = ui.visuals().weak_text_color();
        let galley = ui.painter().layout_no_wrap(
            crate::localization::tr(caption),
            egui::TextStyle::Small.resolve(ui.style()),
            colour,
        );
        let padding = ui.spacing().button_padding.x;
        let text = galley.size();
        self.fit(padding + text.x + HINT_GAP);
        let (rect, response) = ui.allocate_exact_size(
            egui::vec2(self.width.max(padding + text.x), text.y + 7.0),
            egui::Sense::hover(),
        );
        response.widget_info(|| {
            egui::WidgetInfo::labeled(egui::WidgetType::Label, true, galley.text())
        });
        let base = rect.bottom() - 1.0 - text.y * 0.5;
        ui.painter().hline(
            (rect.left() + padding + text.x + 6.0)..=rect.right(),
            base,
            egui::Stroke::new(1.0, cdmw_menu_line(ui.visuals(), 0.18)),
        );
        ui.painter().galley(
            egui::pos2(rect.left() + padding, base - text.y * 0.5),
            galley,
            colour,
        );
    }

    /// A caption with controls after it.
    pub(super) fn labelled(
        &mut self,
        ui: &mut egui::Ui,
        label: &str,
        controls: impl FnOnce(&mut egui::Ui),
    ) {
        let row = ui.horizontal(|ui| {
            ui.add_space(ui.spacing().button_padding.x);
            ui.label(crate::localization::tr(label));
            controls(ui);
        });
        self.fit(row.response.rect.width());
    }

    /// A caption with controls at the column's right edge, which line up between rows.
    pub(super) fn labelled_right(
        &mut self,
        ui: &mut egui::Ui,
        label: &str,
        controls: impl FnOnce(&mut egui::Ui),
    ) {
        let id = self.id.with(("controls", label));
        let spacing = ui.spacing().item_spacing.x;
        let room = ui.data(|data| data.get_temp::<f32>(id)).unwrap_or_default();
        ui.horizontal(|ui| {
            ui.add_space(ui.spacing().button_padding.x);
            let left = ui.cursor().left();
            ui.label(crate::localization::tr(label));
            let caption = ui.cursor().left() - left + ui.spacing().button_padding.x;
            ui.add_space((self.width - caption - room).max(0.0));
            let used = ui.horizontal(controls).response.rect.width().ceil();
            if (used - room).abs() > 0.5 {
                ui.data_mut(|data| data.insert_temp(id, used));
                ui.ctx().request_repaint();
            }
            self.fit(caption + spacing + used);
        });
    }

    pub(super) fn checkbox(
        &mut self,
        ui: &mut egui::Ui,
        value: &mut bool,
        label: &str,
    ) -> egui::Response {
        let response = ui
            .scope(|ui| {
                ui.style_mut().wrap_mode = Some(egui::TextWrapMode::Extend);
                ui.checkbox(value, crate::localization::tr(label))
            })
            .inner;
        self.fit(response.rect.width());
        response
    }
}

pub(super) fn cdmw_menu_number_width(ui: &egui::Ui) -> f32 {
    (ui.spacing().interact_size.y * 2.2).max(48.0)
}
