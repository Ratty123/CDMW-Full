//! What the parts of every page look like: panels, titles, tabs and the main button.
//!
//! The same rules as `cdmw/ui/unified_style.py`, which draws CDMW's own pages: the window is
//! the darkest layer, a page's parts are panels one tone above it with no lines around them,
//! the accent colour fills only the main button, and what is chosen has the soft accent.

use egui::{Color32, CornerRadius, FontFamily, FontId, Frame, RichText, Stroke, TextStyle, Ui};

/// Every corner of a control, and every corner of a panel.
pub(crate) const RADIUS: u8 = 5;
pub(crate) const PANEL_RADIUS: u8 = 8;
/// Between two panels, and from a panel's edge to what is in it.
pub(crate) const GAP: f32 = 8.0;
/// The family that section titles are written in, once the fonts are loaded.
pub(crate) const TITLE_FAMILY: &str = "cdmw-title";

/// The theme's colours that egui's own visuals have no place for.
#[derive(Clone, Copy)]
pub(crate) struct Colours {
    pub accent: Color32,
    pub accent_text: Color32,
    pub panel: Color32,
}

fn colours_id() -> egui::Id {
    egui::Id::new("cdmw-look-colours")
}

pub(crate) fn remember(context: &egui::Context, colours: Colours) {
    context.data_mut(|data| data.insert_temp(colours_id(), colours));
}

pub(crate) fn colours(ui: &Ui) -> Colours {
    ui.data(|data| data.get_temp(colours_id()))
        .unwrap_or(Colours {
            accent: ui.visuals().hyperlink_color,
            accent_text: ui.visuals().strong_text_color(),
            panel: ui.visuals().window_fill,
        })
}

fn luminance(colour: Color32) -> f32 {
    let linear = |value: u8| {
        let value = f32::from(value) / 255.0;
        if value <= 0.04045 {
            value / 12.92
        } else {
            ((value + 0.055) / 1.055).powf(2.4)
        }
    };
    0.2126 * linear(colour.r()) + 0.7152 * linear(colour.g()) + 0.0722 * linear(colour.b())
}

pub(crate) fn contrast(one: Color32, other: Color32) -> f32 {
    let (one, other) = (luminance(one), luminance(other));
    (one.max(other) + 0.05) / (one.min(other) + 0.05)
}

/// A panel: told apart by its tone. Only the black and white theme draws its edge.
pub(crate) fn panel(ui: &Ui) -> Frame {
    let fill = colours(ui).panel;
    let lined = contrast(fill, ui.visuals().panel_fill) < 1.1;
    Frame::new()
        .fill(fill)
        .corner_radius(CornerRadius::same(PANEL_RADIUS))
        .inner_margin(GAP)
        .stroke(if lined {
            ui.visuals().widgets.noninteractive.bg_stroke
        } else {
            Stroke::NONE
        })
}

/// A section's title: the text size of everything else, in the heavier cut.
pub(crate) fn title(ui: &Ui, text: impl Into<String>) -> RichText {
    let size = TextStyle::Body.resolve(ui.style()).size;
    let family = FontFamily::Name(TITLE_FAMILY.into());
    let loaded = ui.fonts(|fonts| fonts.families().contains(&family));
    let text = RichText::new(text).color(ui.visuals().strong_text_color());
    if loaded {
        text.font(FontId::new(size, family))
    } else {
        text
    }
}

/// One of a page's modes. The chosen one has the soft accent; the others have no frame.
pub(crate) fn mode<'a>(ui: &Ui, chosen: bool, text: impl Into<RichText>) -> egui::Button<'a> {
    let height = ui.spacing().interact_size.y;
    egui::Button::selectable(chosen, text.into())
        .corner_radius(CornerRadius::same(RADIUS))
        .min_size(egui::vec2(0.0, height))
}

/// One page inside a panel. The chosen one is underlined, so it never reads as a button.
pub(crate) fn page_tab(ui: &mut Ui, chosen: bool, enabled: bool, text: &str) -> egui::Response {
    ui.scope(|ui| {
        let strong = ui.visuals().strong_text_color();
        let weak = ui.visuals().weak_text_color();
        let visuals = ui.visuals_mut();
        for state in [
            &mut visuals.widgets.inactive,
            &mut visuals.widgets.hovered,
            &mut visuals.widgets.active,
        ] {
            state.weak_bg_fill = Color32::TRANSPARENT;
            state.bg_fill = Color32::TRANSPARENT;
            state.bg_stroke = Stroke::NONE;
        }
        visuals.widgets.hovered.fg_stroke.color = strong;
        let height = ui.spacing().interact_size.y;
        let response = ui.add_enabled(
            enabled,
            egui::Button::new(RichText::new(text).color(if chosen { strong } else { weak }))
                .min_size(egui::vec2(0.0, height)),
        );
        if chosen {
            let accent = colours(ui).accent;
            ui.painter().hline(
                response
                    .rect
                    .x_range()
                    .shrink(ui.spacing().button_padding.x),
                response.rect.bottom() - 1.0,
                Stroke::new(2.0, accent),
            );
        }
        response
    })
    .inner
}

/// A field's look for controls that egui draws as buttons: number boxes and drop-downs.
pub(crate) fn as_field(ui: &mut Ui) {
    let field = ui.visuals().extreme_bg_color;
    let widgets = &mut ui.visuals_mut().widgets;
    for state in [
        &mut widgets.inactive,
        &mut widgets.hovered,
        &mut widgets.active,
        &mut widgets.open,
    ] {
        state.weak_bg_fill = field;
        state.bg_fill = field;
    }
}

/// The arrow of a drop-down.
pub(crate) fn chevron(
    ui: &Ui,
    rect: egui::Rect,
    visuals: &egui::style::WidgetVisuals,
    _open: bool,
) {
    let centre = rect.center();
    let half = (rect.width() * 0.28).clamp(3.0, 5.0);
    ui.painter().add(egui::Shape::line(
        vec![
            centre + egui::vec2(-half, -half * 0.5),
            centre + egui::vec2(0.0, half * 0.5),
            centre + egui::vec2(half, -half * 0.5),
        ],
        Stroke::new(1.4, visuals.fg_stroke.color),
    ));
}

/// The mark of a tick box or a round choice, and its words beside it.
fn mark(
    ui: &mut Ui,
    chosen: bool,
    round: bool,
    text: egui::WidgetText,
) -> (egui::Response, String) {
    let side = ui.spacing().icon_width;
    let gap = ui.spacing().icon_spacing;
    let room = (ui.available_width() - side - gap).max(8.0);
    let galley = text.into_galley(ui, None, room, TextStyle::Button);
    let words = galley.text().to_owned();
    let mut size = egui::vec2(side, ui.spacing().interact_size.y.max(galley.size().y));
    if !words.is_empty() {
        size.x += gap + galley.size().x;
    }
    let (rect, response) = ui.allocate_exact_size(size, egui::Sense::click());
    if ui.is_rect_visible(rect) {
        let visuals = *ui.style().interact(&response);
        let colours = colours(ui);
        let mark = egui::Rect::from_center_size(
            egui::pos2(rect.left() + side / 2.0, rect.center().y),
            egui::Vec2::splat(side),
        );
        let edge = if chosen || response.has_focus() {
            colours.accent
        } else {
            ui.visuals().widgets.hovered.bg_stroke.color
        };
        let fill = if chosen {
            colours.accent
        } else {
            ui.visuals().extreme_bg_color
        };
        let painter = ui.painter();
        painter.rect(
            mark,
            if round { side / 2.0 } else { 3.0 },
            fill,
            Stroke::new(1.0, edge),
            egui::StrokeKind::Inside,
        );
        if chosen && round {
            painter.circle_filled(mark.center(), side * 0.2, colours.accent_text);
        } else if chosen {
            let at = |x: f32, y: f32| mark.min + egui::vec2(x, y) * side;
            painter.add(egui::Shape::line(
                vec![at(0.24, 0.52), at(0.43, 0.71), at(0.77, 0.31)],
                Stroke::new(1.6, colours.accent_text),
            ));
        }
        painter.galley(
            egui::pos2(mark.right() + gap, rect.center().y - galley.size().y / 2.0),
            galley,
            visuals.text_color(),
        );
    }
    (response, words)
}

/// A tick box, drawn as in CDMW's own pages: filled with the accent when ticked.
pub(crate) fn checkbox(
    ui: &mut Ui,
    checked: &mut bool,
    text: impl Into<egui::WidgetText>,
) -> egui::Response {
    let (mut response, words) = mark(ui, *checked, false, text.into());
    if response.clicked() {
        *checked = !*checked;
        response.mark_changed();
    }
    response.widget_info(|| {
        egui::WidgetInfo::selected(
            egui::WidgetType::Checkbox,
            ui.is_enabled(),
            *checked,
            &words,
        )
    });
    response
}

/// One of several choices that exclude each other.
pub(crate) fn radio(
    ui: &mut Ui,
    chosen: bool,
    text: impl Into<egui::WidgetText>,
) -> egui::Response {
    let (response, words) = mark(ui, chosen, true, text.into());
    response.widget_info(|| {
        egui::WidgetInfo::selected(
            egui::WidgetType::RadioButton,
            ui.is_enabled(),
            chosen,
            &words,
        )
    });
    response
}

/// The sign for "copy this": two sheets, one behind the other.
pub(crate) fn copy_sign(ui: &Ui, centre: egui::Pos2, hovered: bool) {
    let colour = if hovered {
        ui.visuals().strong_text_color()
    } else {
        ui.visuals().weak_text_color()
    };
    let stroke = Stroke::new(1.2, colour);
    let sheet =
        |x: f32, y: f32| egui::Rect::from_min_size(centre + egui::vec2(x, y), egui::vec2(7.0, 8.0));
    let painter = ui.painter();
    painter.rect_stroke(sheet(-5.0, -5.5), 1.5, stroke, egui::StrokeKind::Middle);
    painter.rect(
        sheet(-2.0, -2.5),
        1.5,
        ui.visuals().extreme_bg_color,
        stroke,
        egui::StrokeKind::Middle,
    );
}
