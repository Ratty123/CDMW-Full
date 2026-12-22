//! What the top bar's menus are built from: a title bar, cards with a heading, and
//! commands drawn as buttons that join into blocks. Every colour here is one of the
//! theme's own, or a step between two of them.

use super::tool_icons::CdmwIcon;
use super::*;
use std::ops::Range;

pub(super) const MENU_MARGIN: f32 = 8.0;
pub(super) const CARD_MARGIN: f32 = 8.0;
/// The gap after every card and note, and so the menu's margin under the last one.
pub(super) const CARD_GAP: f32 = 8.0;
const HINT_GAP: f32 = 18.0;
pub(super) const CORNER: u8 = 4;

/// A line on `fill` that is there without standing out, in the theme's outline colour.
pub(super) fn cdmw_soft_line(visuals: &egui::Visuals, fill: Color32) -> egui::Stroke {
    let outline = visuals.widgets.inactive.bg_stroke.color;
    egui::Stroke::new(1.0, cdmw_mix(outline, fill, 0.4))
}

/// The room around a menu's cards; the last card brings the bottom margin itself.
pub(super) fn cdmw_menu_margin() -> egui::Margin {
    egui::Margin {
        bottom: 0,
        ..egui::Margin::same(MENU_MARGIN as i8)
    }
}

/// The window every menu is drawn in: the theme's popup colour inside its strong
/// outline, over a shadow, so it stands off the side panel under it.
pub(super) fn cdmw_menu_frame(ui: &egui::Ui) -> egui::Frame {
    let visuals = ui.visuals();
    egui::Frame::popup(ui.style())
        .inner_margin(0.0)
        .corner_radius(6.0)
        .fill(visuals.window_fill)
        .stroke(egui::Stroke::new(
            1.0,
            visuals.widgets.hovered.bg_stroke.color,
        ))
        .shadow(egui::Shadow {
            offset: [0, 6],
            blur: 24,
            spread: 4,
            color: Color32::from_black_alpha(if visuals.dark_mode { 150 } else { 60 }),
        })
}

/// The bar across the top of a menu, with its name and room for the pin and close
/// buttons. The contents under it decide how wide it is, so it is painted after them.
pub(super) struct CdmwMenuTitle {
    background: egui::layers::ShapeIdx,
    text: egui::layers::ShapeIdx,
    title: String,
    top: egui::Pos2,
    height: f32,
}

impl CdmwMenuTitle {
    pub(super) fn reserve(ui: &mut egui::Ui, title: &str) -> Self {
        let title = crate::localization::tr(title);
        let width = cdmw_text_width(ui, title.clone(), egui::TextStyle::Heading);
        let button = ui.spacing().interact_size.y.max(24.0);
        let height = button + 6.0;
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
            top,
            height,
        }
    }

    /// Paints the bar as wide as the menu became, and returns where it is.
    pub(super) fn paint(self, ui: &egui::Ui) -> egui::Rect {
        let visuals = ui.visuals();
        let rect = egui::Rect::from_min_size(
            self.top,
            egui::vec2(ui.min_rect().right() - self.top.x, self.height),
        );
        let corners = egui::CornerRadius {
            nw: 5,
            ne: 5,
            sw: 0,
            se: 0,
        };
        let colour = visuals.strong_text_color();
        let galley = ui.painter().layout_no_wrap(
            self.title,
            egui::TextStyle::Heading.resolve(ui.style()),
            colour,
        );
        let place = egui::pos2(
            rect.left() + MENU_MARGIN + 2.0,
            rect.center().y - galley.size().y * 0.5,
        );
        ui.painter().set(
            self.background,
            egui::Shape::Vec(vec![
                egui::Shape::rect_filled(rect, corners, visuals.faint_bg_color),
                egui::Shape::hline(
                    rect.x_range(),
                    rect.bottom(),
                    cdmw_soft_line(visuals, visuals.faint_bg_color),
                ),
            ]),
        );
        ui.painter()
            .set(self.text, egui::Shape::galley(place, galley, colour));
        rect
    }
}

pub(super) fn cdmw_menu_card_frame(ui: &egui::Ui) -> egui::Frame {
    let visuals = ui.visuals();
    egui::Frame::NONE
        .inner_margin(CARD_MARGIN)
        .corner_radius(CORNER)
        .fill(visuals.panel_fill)
        .stroke(cdmw_soft_line(visuals, visuals.panel_fill))
}

/// A card's title in a strip across its top. Returns the width it needs.
fn cdmw_menu_heading(ui: &mut egui::Ui, title: &str) -> f32 {
    let visuals = ui.visuals();
    let (strip, colour) = (visuals.faint_bg_color, visuals.strong_text_color());
    let line = cdmw_soft_line(visuals, strip);
    let galley = ui.painter().layout_no_wrap(
        crate::localization::tr(title),
        egui::TextStyle::Button.resolve(ui.style()),
        colour,
    );
    let width = galley.size().x;
    let (rect, response) = ui.allocate_exact_size(
        egui::vec2(ui.available_width().max(width), galley.size().y),
        egui::Sense::hover(),
    );
    response
        .widget_info(|| egui::WidgetInfo::labeled(egui::WidgetType::Label, true, galley.text()));
    // The strip fills the card's own margin around the text.
    let bar = egui::Rect::from_min_max(
        rect.min - egui::vec2(CARD_MARGIN, CARD_MARGIN),
        rect.max + egui::vec2(CARD_MARGIN, 5.0),
    );
    let text = egui::pos2(rect.left(), bar.center().y - galley.size().y * 0.5);
    let corners = egui::CornerRadius {
        nw: CORNER,
        ne: CORNER,
        sw: 0,
        se: 0,
    };
    let painter = ui.painter();
    painter.rect_filled(bar, corners, strip);
    painter.hline(bar.x_range(), bar.bottom(), line);
    painter.galley(text, galley, colour);
    ui.add_space(CARD_MARGIN + 3.0);
    width.ceil()
}

/// A card across a whole menu, for the menus that hold panels instead of commands.
pub(super) fn cdmw_menu_card<R>(
    ui: &mut egui::Ui,
    title: &str,
    body: impl FnOnce(&mut egui::Ui) -> R,
) -> R {
    let response = cdmw_menu_card_frame(ui).show(ui, |ui| {
        ui.set_width(ui.available_width());
        cdmw_menu_heading(ui, title);
        body(ui)
    });
    ui.add_space(CARD_GAP - ui.spacing().item_spacing.y);
    response.inner
}

/// A line of text and buttons about the whole menu, under or over its cards, after
/// `icon`. A warning's icon has the theme's warning colour.
pub(crate) fn cdmw_menu_note<R>(
    ui: &mut egui::Ui,
    icon: Option<CdmwIcon>,
    body: impl FnOnce(&mut egui::Ui) -> R,
) -> R {
    let response = cdmw_menu_card_frame(ui)
        .inner_margin(egui::Margin::symmetric(8, 5))
        .show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal_wrapped(|ui| {
                if let Some(icon) = icon {
                    let side = cdmw_icon_side(ui);
                    let height = ui.spacing().interact_size.y;
                    let (rect, _) =
                        ui.allocate_exact_size(egui::vec2(side, height), egui::Sense::hover());
                    let colour = if icon == CdmwIcon::Warning {
                        cdmw_warning_colour(ui)
                    } else {
                        ui.visuals().text_color()
                    };
                    icon.paint(ui.painter(), rect, side, colour);
                }
                body(ui)
            })
            .inner
        });
    ui.add_space(CARD_GAP - ui.spacing().item_spacing.y);
    response.inner
}

/// The width of a command's icon, which follows the text.
pub(super) fn cdmw_icon_side(ui: &egui::Ui) -> f32 {
    (egui::TextStyle::Button.resolve(ui.style()).size * 1.2).round()
}

/// The height of a command's button: a little more than a plain control.
pub(super) fn cdmw_tool_height(ui: &egui::Ui) -> f32 {
    ui.spacing().interact_size.y + 5.0
}

/// The room before a command's name: its icon, and the gaps around that.
pub(super) fn cdmw_tool_inset(ui: &egui::Ui) -> f32 {
    ui.spacing().button_padding.x + cdmw_icon_side(ui) + 6.0
}

/// Where one button of a block is drawn. It takes no room from `ui` itself, because
/// the block has given each button its place already.
pub(super) fn cdmw_tool_ui(
    ui: &mut egui::Ui,
    rect: egui::Rect,
    enabled: bool,
    id: impl egui::AsIdSalt,
) -> egui::Ui {
    let mut child = ui.new_child(egui::UiBuilder::new().id_salt(id).max_rect(rect));
    if !enabled {
        child.disable();
    }
    child
}

/// Buttons that touch and share one outline, as the commands of a group do. Which
/// corners are round is known once the block is complete, so `finish` paints it.
#[derive(Default)]
pub(super) struct CdmwToolBlock {
    cells: Vec<CdmwToolCell>,
    /// The button the keyboard is on.
    focus: Option<(egui::Rect, egui::Stroke)>,
}

struct CdmwToolCell {
    rect: egui::Rect,
    background: egui::layers::ShapeIdx,
    /// The painter the cell was drawn with, which fades a disabled one.
    painter: egui::Painter,
    fill: Color32,
    selected: bool,
}

impl CdmwToolBlock {
    /// Adds the button at `rect` and returns the colour for what is drawn on it.
    pub(super) fn add(
        &mut self,
        ui: &egui::Ui,
        rect: egui::Rect,
        response: &egui::Response,
        selected: bool,
    ) -> Color32 {
        let visuals = ui.style().interact_selectable(response, selected);
        if response.has_focus() {
            let focus = egui::Stroke::new(1.0, ui.visuals().hyperlink_color);
            self.focus = Some((rect.shrink(1.0), focus));
        }
        self.cells.push(CdmwToolCell {
            rect,
            background: ui.painter().add(egui::Shape::Noop),
            painter: ui.painter().clone(),
            fill: visuals.weak_bg_fill,
            selected,
        });
        visuals.text_color()
    }

    pub(super) fn finish(&mut self, ui: &egui::Ui) {
        let cells = std::mem::take(&mut self.cells);
        let visuals = ui.visuals();
        let line = cdmw_soft_line(visuals, visuals.widgets.inactive.weak_bg_fill);
        // The accent around what is chosen, for the themes whose selection colour is
        // close to their buttons.
        let accent = cdmw_mix(visuals.hyperlink_color, visuals.selection.bg_fill, 0.5);
        let mut chosen = Vec::new();
        for cell in &cells {
            let rect = cell.rect;
            let beside = |side: egui::Vec2| {
                let point = rect.center() + rect.size() * 0.5 * side + side * 2.0;
                cells.iter().any(|other| other.rect.contains(point))
            };
            let (left, right) = (beside(-egui::Vec2::X), beside(egui::Vec2::X));
            let (above, below) = (beside(-egui::Vec2::Y), beside(egui::Vec2::Y));
            let round = |joined: bool| if joined { 0 } else { CORNER };
            let corners = egui::CornerRadius {
                nw: round(left || above),
                ne: round(right || above),
                sw: round(left || below),
                se: round(right || below),
            };
            cell.painter.set(
                cell.background,
                egui::Shape::rect_filled(rect, corners, cell.fill),
            );
            // Two buttons share the line between them.
            let mut outline = rect;
            outline.min.x -= if left { line.width } else { 0.0 };
            outline.min.y -= if above { line.width } else { 0.0 };
            ui.painter()
                .rect_stroke(outline, corners, line, egui::StrokeKind::Inside);
            if cell.selected {
                chosen.push((outline, corners));
            }
        }
        for (rect, corners) in chosen {
            ui.painter()
                .rect_stroke(rect, corners, (1.0, accent), egui::StrokeKind::Inside);
        }
        if let Some((rect, stroke)) = self.focus.take() {
            ui.painter()
                .rect_stroke(rect, CORNER, stroke, egui::StrokeKind::Inside);
        }
    }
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
                                let mut column = CdmwMenuColumn {
                                    id: self.id.with(index),
                                    width,
                                    natural: cdmw_menu_heading(ui, titles[index]),
                                    block: CdmwToolBlock::default(),
                                    started: false,
                                    wraps: false,
                                };
                                content(ui, index, &mut column);
                                column.block.finish(ui);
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

pub(crate) struct CdmwMenuColumn {
    id: egui::Id,
    width: f32,
    natural: f32,
    /// The buttons of the group that is being drawn.
    block: CdmwToolBlock,
    /// Something is drawn already, so the next group keeps its distance.
    started: bool,
    /// The width is given, so a name that does not fit goes on on a second line.
    wraps: bool,
}

/// One command in a menu: a button with its icon, its name and its shortcut.
#[derive(Clone)]
pub(crate) struct CdmwMenuRow<'a> {
    label: &'a str,
    icon: Option<CdmwIcon>,
    hint: Option<String>,
    enabled: bool,
    selected: bool,
    danger: bool,
    centred: bool,
}

impl<'a> CdmwMenuRow<'a> {
    pub(crate) fn new(label: &'a str, enabled: bool) -> Self {
        Self {
            label,
            icon: CdmwIcon::for_command(label),
            hint: None,
            enabled,
            selected: false,
            danger: false,
            centred: false,
        }
    }

    pub(crate) fn hint(mut self, hint: Option<String>) -> Self {
        self.hint = hint;
        self
    }

    pub(crate) fn selected(mut self, selected: bool) -> Self {
        self.selected = selected;
        self
    }

    pub(crate) fn danger(mut self) -> Self {
        self.danger = true;
        self
    }

    /// The room before the name.
    fn inset(&self, ui: &egui::Ui) -> f32 {
        if self.icon.is_some() {
            cdmw_tool_inset(ui)
        } else {
            ui.spacing().button_padding.x + 2.0
        }
    }

    pub(super) fn natural_width(&self, ui: &egui::Ui) -> f32 {
        let text = cdmw_text_width(
            ui,
            crate::localization::tr(self.label),
            egui::TextStyle::Button,
        );
        let hint = self.hint.as_ref().map_or(0.0, |hint| {
            HINT_GAP + cdmw_text_width(ui, hint.clone(), egui::TextStyle::Small)
        });
        (self.inset(ui) + text + hint + ui.spacing().button_padding.x + 2.0).ceil()
    }

    /// The name, on more than one line where `width` is too small for it. `reserved`
    /// is the room for numbers at the button's right end.
    fn name(&self, ui: &egui::Ui, width: f32, reserved: f32) -> std::sync::Arc<egui::Galley> {
        let padding = ui.spacing().button_padding.x;
        let hint = self.hint.as_ref().map_or(0.0, |hint| {
            HINT_GAP + cdmw_text_width(ui, hint.clone(), egui::TextStyle::Small)
        });
        let room = width - self.inset(ui) - padding - hint - reserved;
        let text = crate::localization::tr(self.label);
        let font = egui::TextStyle::Button.resolve(ui.style());
        // The names in the menus are as wide as their button; rounding must not wrap one.
        let galley = ui
            .painter()
            .layout_no_wrap(text.clone(), font.clone(), Color32::PLACEHOLDER);
        if galley.size().x <= room + 2.0 {
            return galley;
        }
        ui.painter()
            .layout(text, font, Color32::PLACEHOLDER, room.max(24.0))
    }

    /// The height of the button when it is `width` wide.
    fn height(&self, ui: &egui::Ui, width: f32, reserved: f32) -> f32 {
        let text = self.name(ui, width, reserved).size().y;
        cdmw_tool_height(ui).max((text + 8.0).ceil())
    }

    /// Draws the button over `rect`, and takes clicks in its first `clickable` points.
    fn show(
        self,
        ui: &mut egui::Ui,
        block: &mut CdmwToolBlock,
        rect: egui::Rect,
        clickable: f32,
    ) -> egui::Response {
        let text = crate::localization::tr(self.label);
        let ui = &mut cdmw_tool_ui(ui, rect, self.enabled, self.label);
        let id = ui.id().with("cdmw-menu-command");
        let response = ui.interact(
            rect.with_max_x(rect.left() + clickable),
            id,
            egui::Sense::click(),
        );
        response.widget_info(|| {
            egui::WidgetInfo::selected(
                egui::WidgetType::Button,
                ui.is_enabled(),
                self.selected,
                &text,
            )
        });
        let mut colour = block.add(ui, rect, &response, self.selected);
        if self.danger {
            colour = cdmw_danger_colour(ui.visuals());
        }
        let padding = ui.spacing().button_padding.x;
        if let Some(icon) = self.icon {
            let side = cdmw_icon_side(ui);
            let place = egui::Rect::from_min_size(
                egui::pos2(rect.left() + padding, rect.top()),
                egui::vec2(side, rect.height()),
            );
            icon.paint(ui.painter(), place, side, colour);
        }
        let galley = self.name(ui, rect.width(), rect.width() - clickable);
        let left = if self.centred && self.icon.is_none() {
            rect.center().x - galley.size().x * 0.5
        } else {
            rect.left() + self.inset(ui)
        };
        let place = egui::pos2(left, rect.center().y - galley.size().y * 0.5);
        ui.painter().galley(place, galley, colour);
        if let Some(hint) = self.hint {
            ui.painter().text(
                egui::pos2(rect.right() - padding - 2.0, rect.center().y),
                egui::Align2::RIGHT_CENTER,
                hint,
                egui::TextStyle::Small.resolve(ui.style()),
                ui.visuals().weak_text_color(),
            );
        }
        response
    }
}

/// Commands or choices side by side on the line `ui` is on, as tall as that line and
/// each as wide as its name needs.
pub(super) fn cdmw_tool_segments(
    ui: &mut egui::Ui,
    rows: Vec<CdmwMenuRow<'_>>,
) -> Vec<egui::Response> {
    let widths: Vec<f32> = rows.iter().map(|row| row.natural_width(ui)).collect();
    let size = egui::vec2(widths.iter().sum(), ui.spacing().interact_size.y);
    let (_, place) = ui.allocate_space(size);
    let mut block = CdmwToolBlock::default();
    let mut left = place.left();
    let responses = rows
        .into_iter()
        .zip(widths)
        .map(|(mut row, width)| {
            let rect =
                egui::Rect::from_min_size(egui::pos2(left, place.top()), egui::vec2(width, size.y));
            left += width;
            row.centred = true;
            row.show(ui, &mut block, rect, width)
        })
        .collect();
    block.finish(ui);
    responses
}

/// Commands outside the menu columns, as one block across the panel. They share a
/// line where their names fit, without their icons if need be, and wrap otherwise.
pub(crate) fn cdmw_tool_row(
    ui: &mut egui::Ui,
    mut rows: Vec<CdmwMenuRow<'_>>,
) -> Vec<egui::Response> {
    let width = ui.available_width();
    let on_one_line = |rows: &[CdmwMenuRow<'_>]| {
        rows.iter().map(|row| row.natural_width(ui)).sum::<f32>() <= width
    };
    if !on_one_line(&rows) {
        let plain: Vec<_> = rows
            .iter()
            .map(|row| CdmwMenuRow {
                icon: None,
                ..row.clone()
            })
            .collect();
        if on_one_line(&plain) {
            rows = plain;
        }
    }
    cdmw_panel_tools(ui, "cdmw-tool-row", |ui, tools| tools.line(ui, rows))
}

/// Commands across a panel, drawn as in a menu's column: every line `body` adds joins
/// the one above it, until a caption or a checkbox comes between them.
pub(crate) fn cdmw_panel_tools<R>(
    ui: &mut egui::Ui,
    salt: impl egui::AsIdSalt,
    body: impl FnOnce(&mut egui::Ui, &mut CdmwMenuColumn) -> R,
) -> R {
    let mut column = CdmwMenuColumn {
        id: ui.id().with(salt),
        width: ui.available_width(),
        natural: 0.0,
        block: CdmwToolBlock::default(),
        started: false,
        wraps: true,
    };
    let result = body(ui, &mut column);
    column.end_block(ui);
    ui.add_space(ui.spacing().item_spacing.y);
    result
}

impl CdmwMenuColumn {
    /// Makes the column at least `width` wide on the next pass.
    pub(super) fn fit(&mut self, width: f32) {
        self.started = true;
        self.natural = self.natural.max(width.ceil());
    }

    /// How wide a row is that needs `natural`: a panel does not grow with its commands.
    fn row_width(&self, natural: f32) -> f32 {
        if self.wraps {
            self.width
        } else {
            self.width.max(natural)
        }
    }

    /// The place of the next row of buttons, straight under the one before it.
    fn next_row(&mut self, ui: &mut egui::Ui, natural: f32, height: f32) -> egui::Rect {
        self.fit(natural);
        let size = egui::vec2(self.row_width(natural), height);
        let spacing = std::mem::take(&mut ui.spacing_mut().item_spacing.y);
        let rect = ui.allocate_space(size).1;
        ui.spacing_mut().item_spacing.y = spacing;
        rect
    }

    pub(crate) fn row(&mut self, ui: &mut egui::Ui, row: CdmwMenuRow<'_>) -> egui::Response {
        debug_assert_ne!(row.icon, None, "{}", row.label);
        let natural = row.natural_width(ui);
        let height = row.height(ui, self.row_width(natural), 0.0);
        let rect = self.next_row(ui, natural, height);
        row.show(ui, &mut self.block, rect, rect.width())
    }

    /// Commands side by side, on as many lines as their names need.
    pub(crate) fn line(
        &mut self,
        ui: &mut egui::Ui,
        mut rows: Vec<CdmwMenuRow<'_>>,
    ) -> Vec<egui::Response> {
        let width = self.width;
        for row in &mut rows {
            row.centred = true;
        }
        let naturals: Vec<f32> = rows.iter().map(|row| row.natural_width(ui)).collect();
        // How many go on each line: what fits, and then as evenly as that allows.
        let mut lengths: Vec<usize> = Vec::new();
        let mut used = 0.0;
        for natural in &naturals {
            match lengths.last_mut() {
                Some(length) if used + natural <= width => {
                    *length += 1;
                    used += natural;
                }
                _ => {
                    lengths.push(1);
                    used = *natural;
                }
            }
        }
        let even = rows.len().div_ceil(lengths.len().max(1)).max(1);
        if naturals
            .chunks(even)
            .all(|line| line.iter().sum::<f32>() <= width)
        {
            lengths = naturals.chunks(even).map(<[f32]>::len).collect();
        }
        let mut naturals = naturals.as_slice();
        lengths
            .into_iter()
            .flat_map(|length| {
                let (widths, others) = naturals.split_at(length);
                naturals = others;
                let line = rows.drain(..length).collect::<Vec<_>>();
                let widest = widths.iter().copied().fold(0.0, f32::max);
                let equal = widest * length as f32 <= width;
                self.cells(ui, line, (!equal).then_some(widths))
            })
            .collect()
    }

    /// Commands side by side in one row, each as wide as the others, or all in the
    /// proportions of `widths` where those are given.
    pub(crate) fn cells(
        &mut self,
        ui: &mut egui::Ui,
        rows: Vec<CdmwMenuRow<'_>>,
        widths: Option<&[f32]>,
    ) -> Vec<egui::Response> {
        let natural: Vec<f32> = rows.iter().map(|row| row.natural_width(ui)).collect();
        let shares = widths.map_or_else(
            || vec![natural.iter().copied().fold(0.0, f32::max); rows.len()],
            <[f32]>::to_vec,
        );
        let total: f32 = shares.iter().sum();
        let width = self.row_width(total);
        let height = rows
            .iter()
            .zip(&shares)
            .map(|(row, share)| row.height(ui, width * share / total, 0.0))
            .fold(0.0, f32::max);
        let rect = self.next_row(ui, total, height);
        let mut left = rect.left();
        rows.into_iter()
            .zip(&shares)
            .map(|(mut row, share)| {
                row.centred |= widths.is_none();
                let width = rect.width() * share / total;
                let cell = egui::Rect::from_min_size(
                    egui::pos2(left.round(), rect.top()),
                    egui::vec2((left + width).round() - left.round(), rect.height()),
                );
                left += width;
                row.show(ui, &mut self.block, cell, cell.width())
            })
            .collect()
    }

    /// A command with its numbers inside its button, at the right end.
    pub(crate) fn row_with(
        &mut self,
        ui: &mut egui::Ui,
        row: CdmwMenuRow<'_>,
        numbers: impl FnOnce(&mut egui::Ui),
    ) -> egui::Response {
        debug_assert_ne!(row.icon, None, "{}", row.label);
        let enabled = row.enabled;
        let natural = row.natural_width(ui);
        let id = self.id.with(row.label);
        let room = ui
            .data(|data| data.get_temp::<egui::Vec2>(id))
            .unwrap_or_default();
        let wanted = natural + HINT_GAP * 0.5 + room.x;
        let width = self.row_width(wanted);
        let height = row.height(ui, width, room.x + 6.0);
        let rect = self.next_row(ui, wanted, height);
        let clickable = rect.width() - room.x - 6.0;
        let response = row.show(ui, &mut self.block, rect, clickable);
        self.settings(ui, rect, id, room, enabled, numbers);
        response
    }

    /// Draws the numbers of a row at its right end and remembers how wide they are.
    fn settings(
        &mut self,
        ui: &mut egui::Ui,
        row: egui::Rect,
        id: egui::Id,
        room: egui::Vec2,
        enabled: bool,
        controls: impl FnOnce(&mut egui::Ui),
    ) {
        // As tall as the controls, because some of them go to the top of their place.
        let place = egui::Rect::from_min_max(
            egui::pos2(row.right() - room.x - 3.0, row.top()),
            row.max - egui::vec2(3.0, 0.0),
        )
        .shrink2(egui::vec2(
            0.0,
            (row.height() - room.y.max(ui.spacing().interact_size.y)) * 0.5,
        ));
        let mut child = ui.new_child(
            egui::UiBuilder::new()
                .id_salt(id)
                .max_rect(place)
                .layout(egui::Layout::left_to_right(egui::Align::Center)),
        );
        child.spacing_mut().item_spacing.x = 3.0;
        // egui makes a list box taller than a number; here both fit the row.
        let text = child.text_style_height(&egui::TextStyle::Button);
        let interact = child.spacing().interact_size.y;
        child.spacing_mut().button_padding.y = ((interact - text) * 0.5).max(0.0);
        if !enabled {
            child.disable();
        }
        controls(&mut child);
        let used = child.min_rect().size().ceil();
        if (used - room).abs().max_elem() > 0.5 {
            ui.data_mut(|data| data.insert_temp(id, used));
            ui.ctx().request_repaint();
        }
    }

    /// Ends the block of buttons before anything that is not one of them.
    pub(crate) fn end_block(&mut self, ui: &mut egui::Ui) {
        self.block.finish(ui);
    }

    /// The caption over the next block of buttons.
    pub(crate) fn group(&mut self, ui: &mut egui::Ui, caption: &str) {
        self.end_block(ui);
        if self.started {
            ui.add_space(6.0);
        }
        let colour = ui.visuals().weak_text_color();
        let galley = ui.painter().layout_no_wrap(
            crate::localization::tr(caption),
            egui::TextStyle::Small.resolve(ui.style()),
            colour,
        );
        let text = galley.size();
        self.natural = self.natural.max((text.x + 4.0).ceil());
        let (rect, response) =
            ui.allocate_exact_size(egui::vec2(text.x + 4.0, text.y + 1.0), egui::Sense::hover());
        response.widget_info(|| {
            egui::WidgetInfo::labeled(egui::WidgetType::Label, true, galley.text())
        });
        ui.painter()
            .galley(rect.min + egui::vec2(2.0, 0.0), galley, colour);
    }

    /// A caption with controls at the column's right edge, which line up between rows.
    pub(crate) fn labelled_right(
        &mut self,
        ui: &mut egui::Ui,
        label: &str,
        controls: impl FnOnce(&mut egui::Ui),
    ) {
        self.end_block(ui);
        let id = self.id.with(("controls", label));
        let room = ui
            .data(|data| data.get_temp::<egui::Vec2>(id))
            .unwrap_or_default();
        let text = crate::localization::tr(label);
        let caption = cdmw_text_width(ui, text.clone(), egui::TextStyle::Body) + 2.0;
        let natural = caption + HINT_GAP * 0.5 + room.x + 3.0;
        self.fit(natural);
        let width = self.row_width(natural);
        let galley = ui.painter().layout(
            text.clone(),
            egui::TextStyle::Body.resolve(ui.style()),
            ui.visuals().text_color(),
            width - (natural - caption) + 2.0,
        );
        let height = (cdmw_tool_height(ui) - 1.0).max(galley.size().y);
        let size = egui::vec2(width, height);
        let (rect, response) = ui.allocate_exact_size(size, egui::Sense::hover());
        response.widget_info(|| {
            egui::WidgetInfo::labeled(egui::WidgetType::Label, ui.is_enabled(), &text)
        });
        let place = egui::pos2(rect.left() + 2.0, rect.center().y - galley.size().y * 0.5);
        ui.painter()
            .galley(place, galley, ui.visuals().text_color());
        self.settings(
            ui,
            rect.with_max_x(rect.right() + 3.0),
            id,
            room,
            true,
            controls,
        );
    }

    /// A checkbox with its setting at the column's right edge. The setting is told
    /// whether the box is ticked.
    pub(crate) fn checkbox_with(
        &mut self,
        ui: &mut egui::Ui,
        value: &mut bool,
        label: &str,
        setting: impl FnOnce(&mut egui::Ui, bool),
    ) -> egui::Response {
        self.end_block(ui);
        let id = self.id.with(("setting", label));
        let room = ui
            .data(|data| data.get_temp::<egui::Vec2>(id))
            .unwrap_or_default();
        let response = ui
            .scope(|ui| {
                ui.set_max_width((self.width - room.x - HINT_GAP * 0.5).max(48.0));
                ui.spacing_mut().interact_size.y = cdmw_tool_height(ui) - 2.0;
                ui.checkbox(value, crate::localization::tr(label))
            })
            .inner;
        self.fit(response.rect.width() + HINT_GAP * 0.5 + room.x);
        let right = response.rect.left() + self.width + 3.0;
        let row = response.rect.with_max_x(right);
        self.settings(ui, row, id, room, true, |ui| setting(ui, *value));
        response
    }

    pub(crate) fn checkbox(
        &mut self,
        ui: &mut egui::Ui,
        value: &mut bool,
        label: &str,
    ) -> egui::Response {
        self.end_block(ui);
        let response = ui
            .scope(|ui| {
                ui.style_mut().wrap_mode = Some(egui::TextWrapMode::Extend);
                ui.spacing_mut().interact_size.y = cdmw_tool_height(ui) - 2.0;
                ui.checkbox(value, crate::localization::tr(label))
            })
            .inner;
        self.fit(response.rect.width());
        response
    }
}

/// One command across the panel, in a block of its own.
pub(crate) fn cdmw_tool_button_row(
    ui: &mut egui::Ui,
    label: &str,
    enabled: bool,
) -> egui::Response {
    cdmw_tool_row(ui, vec![CdmwMenuRow::new(label, enabled)]).remove(0)
}

pub(crate) fn cdmw_menu_number_width(ui: &egui::Ui) -> f32 {
    (ui.spacing().interact_size.y * 2.2).max(48.0)
}
