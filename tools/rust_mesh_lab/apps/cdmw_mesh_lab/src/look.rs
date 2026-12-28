//! What the parts of every page look like: panels, titles, tabs and the main button.
//!
//! The same rules as `cdmw/ui/unified_style.py`, which draws CDMW's own pages: the window is
//! the darkest layer, a page's parts are panels one tone above it with no lines around them,
//! the accent colour fills only the main button, and what is chosen has the soft accent.

use egui::{
    Color32, CornerRadius, FontFamily, FontId, Frame, RichText, Stroke, TextStyle, Ui, pos2, vec2,
};

/// Every corner of a control, and every corner of a panel.
pub(crate) const RADIUS: u8 = 5;
pub(crate) const PANEL_RADIUS: u8 = 8;
/// Between two panels, and from a panel's edge to what is in it.
pub(crate) const GAP: f32 = 8.0;
pub(crate) const SCROLL_BAR: f32 = 7.0;
/// The family that section titles are written in, once the fonts are loaded.
pub(crate) const TITLE_FAMILY: &str = "cdmw-title";

/// The theme's colours that egui's own visuals have no place for.
#[derive(Clone, Copy)]
pub(crate) struct Colours {
    pub accent: Color32,
    pub accent_text: Color32,
    pub panel: Color32,
    /// Behind a section's title and a table's column names.
    pub band: Color32,
    /// Behind every other row of a table.
    pub stripe: Color32,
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
            band: ui.visuals().faint_bg_color,
            stripe: ui.visuals().faint_bg_color,
        })
}

/// `part` of the way from one colour to another.
pub(crate) fn blend(from: Color32, to: Color32, part: f32) -> Color32 {
    let mix = |from: u8, to: u8| {
        (f32::from(from) + (f32::from(to) - f32::from(from)) * part).round() as u8
    };
    Color32::from_rgb(
        mix(from.r(), to.r()),
        mix(from.g(), to.g()),
        mix(from.b(), to.b()),
    )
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

/// The window around the 3D view, with the view's corners rounded like a panel's. The view
/// itself is drawn under everything else, so this goes behind the panels.
pub(crate) fn around_view(ui: &Ui, window: egui::Rect, view: egui::Rect) -> egui::Shape {
    let fill = ui.visuals().panel_fill;
    let (left, right) = (view.left(), view.right());
    let mut shapes: Vec<egui::Shape> = [
        egui::Rect::from_min_max(window.min, pos2(window.right(), view.top())),
        egui::Rect::from_min_max(pos2(window.left(), view.bottom()), window.max),
        egui::Rect::from_min_max(pos2(window.left(), view.top()), pos2(left, view.bottom())),
        egui::Rect::from_min_max(pos2(right, view.top()), pos2(window.right(), view.bottom())),
    ]
    .into_iter()
    .filter(egui::Rect::is_positive)
    .map(|strip| egui::Shape::rect_filled(strip, 0.0, fill))
    .collect();
    let radius = f32::from(PANEL_RADIUS);
    for (corner, inwards) in [
        (view.left_top(), vec2(1.0, 1.0)),
        (view.right_top(), vec2(-1.0, 1.0)),
        (view.left_bottom(), vec2(1.0, -1.0)),
        (view.right_bottom(), vec2(-1.0, -1.0)),
    ] {
        let centre = corner + inwards * radius;
        let arc: Vec<egui::Pos2> = (0..=8)
            .map(|step| {
                let (across, down) = (step as f32 / 8.0 * std::f32::consts::FRAC_PI_2).sin_cos();
                centre - vec2(across * inwards.x, down * inwards.y) * radius
            })
            .collect();
        let mut filler = egui::Mesh::default();
        filler.colored_vertex(corner, fill);
        for point in &arc {
            filler.colored_vertex(*point, fill);
        }
        for step in 1..arc.len() as u32 {
            filler.add_triangle(0, step, step + 1);
        }
        shapes.push(filler.into());
        // The line smooths the edge of the filler.
        shapes.push(egui::Shape::line(arc, Stroke::new(1.0, fill)));
    }
    egui::Shape::Vec(shapes)
}

/// Paints a panel over `place`, for contents that are laid out by themselves.
pub(crate) fn paint_panel(ui: &Ui, place: egui::Rect) {
    let frame = panel(ui);
    ui.painter().rect(
        place,
        frame.corner_radius,
        frame.fill,
        frame.stroke,
        egui::StrokeKind::Inside,
    );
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

/// A section's heading: a band across the whole section with the accent at its start, so that
/// one section ends and the next begins at a glance.
pub(crate) fn heading(
    ui: &mut Ui,
    add: impl FnOnce(&mut Ui) -> egui::Response,
) -> egui::Response {
    let size = vec2(ui.available_width(), ui.spacing().interact_size.y);
    let (rect, _) = ui.allocate_exact_size(size, egui::Sense::hover());
    let colours = colours(ui);
    ui.painter()
        .rect_filled(rect, CornerRadius::same(RADIUS), colours.band);
    ui.painter().rect_filled(
        egui::Rect::from_min_size(
            rect.min + vec2(3.0, 5.0),
            vec2(3.0, (rect.height() - 10.0).max(4.0)),
        ),
        1.5,
        colours.accent,
    );
    let words = egui::Rect::from_min_max(rect.min + vec2(12.0, 0.0), rect.max - vec2(6.0, 0.0));
    let mut inside = ui.new_child(
        egui::UiBuilder::new()
            .id_salt("heading")
            .max_rect(words)
            .layout(egui::Layout::left_to_right(egui::Align::Center)),
    );
    add(&mut inside)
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
    // The style is put back by hand: a scope would keep the tab from moving to the next line of a
    // wrapped row.
    let style = ui.style().clone();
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
            .wrap_mode(egui::TextWrapMode::Extend)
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
    ui.set_style(style);
    response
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

/// The arrow in front of a row of a tree: it points down when the rows below it show.
pub(crate) fn fold_arrow(ui: &mut Ui, open: bool, width: f32) -> egui::Response {
    let (rect, response) = ui.allocate_exact_size(egui::vec2(width, width), egui::Sense::click());
    let half = 4.0;
    let along = if open {
        [
            egui::vec2(-half, -half * 0.5),
            egui::vec2(0.0, half * 0.5),
            egui::vec2(half, -half * 0.5),
        ]
    } else {
        [
            egui::vec2(-half * 0.5, -half),
            egui::vec2(half * 0.5, 0.0),
            egui::vec2(-half * 0.5, half),
        ]
    };
    let colour = if response.hovered() {
        ui.visuals().text_color()
    } else {
        ui.visuals().weak_text_color()
    };
    ui.painter().add(egui::Shape::line(
        along.map(|step| rect.center() + step).to_vec(),
        Stroke::new(1.4, colour),
    ));
    response
}

/// How much of a tick box or a round choice is chosen.
#[derive(Clone, Copy, PartialEq)]
enum Mark {
    Off,
    On,
    /// Some of what the box stands for is chosen.
    Mixed,
}

/// The mark of a tick box or a round choice, and its words beside it.
fn mark(
    ui: &mut Ui,
    mark: Mark,
    round: bool,
    swatch: Option<Color32>,
    text: egui::WidgetText,
) -> (egui::Response, String) {
    let side = ui.spacing().icon_width;
    let gap = ui.spacing().icon_spacing;
    let swatch_room = swatch.map_or(0.0, |_| side * 0.7 + gap);
    let room = (ui.available_width() - side - gap - swatch_room).max(8.0);
    let galley = text.into_galley(ui, None, room, TextStyle::Button);
    let words = galley.text().to_owned();
    let mut size = egui::vec2(side, ui.spacing().interact_size.y.max(galley.size().y));
    if !words.is_empty() {
        size.x += gap + swatch_room + galley.size().x;
    }
    let (rect, response) = ui.allocate_exact_size(size, egui::Sense::click());
    if ui.is_rect_visible(rect) {
        let visuals = *ui.style().interact(&response);
        let colours = colours(ui);
        let place = egui::Rect::from_center_size(
            egui::pos2(rect.left() + side / 2.0, rect.center().y),
            egui::Vec2::splat(side),
        );
        let chosen = mark != Mark::Off;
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
            place,
            if round { side / 2.0 } else { 3.0 },
            fill,
            Stroke::new(1.0, edge),
            egui::StrokeKind::Inside,
        );
        let at = |x: f32, y: f32| place.min + egui::vec2(x, y) * side;
        let line = Stroke::new(1.6, colours.accent_text);
        match mark {
            Mark::Off => {}
            Mark::On if round => {
                painter.circle_filled(place.center(), side * 0.2, colours.accent_text);
            }
            Mark::On => {
                painter.add(egui::Shape::line(
                    vec![at(0.24, 0.52), at(0.43, 0.71), at(0.77, 0.31)],
                    line,
                ));
            }
            Mark::Mixed => {
                painter.line_segment([at(0.26, 0.5), at(0.74, 0.5)], line);
            }
        }
        if let Some(colour) = swatch {
            let place = egui::Rect::from_center_size(
                egui::pos2(place.right() + gap + side * 0.35, rect.center().y),
                egui::Vec2::splat(side * 0.7),
            );
            painter.rect_filled(place, 2.0, colour);
        }
        painter.galley(
            egui::pos2(
                place.right() + gap + swatch_room,
                rect.center().y - galley.size().y / 2.0,
            ),
            galley,
            visuals.text_color(),
        );
    }
    (response, words)
}

/// A tick box, drawn as in CDMW's own pages: filled with the accent when ticked.
#[must_use = "it is drawn by adding it"]
pub(crate) struct Tick<'a> {
    checked: &'a mut bool,
    text: egui::WidgetText,
    swatch: Option<Color32>,
    mixed: bool,
}

impl Tick<'_> {
    /// A colour in front of the words.
    pub(crate) fn swatch(mut self, colour: Option<Color32>) -> Self {
        self.swatch = colour;
        self
    }

    /// Some of what the box stands for is ticked. A click ticks all of it.
    pub(crate) fn mixed(mut self, mixed: bool) -> Self {
        self.mixed = mixed;
        self
    }
}

impl egui::Widget for Tick<'_> {
    fn ui(self, ui: &mut Ui) -> egui::Response {
        let state = match (*self.checked, self.mixed) {
            (_, true) => Mark::Mixed,
            (true, false) => Mark::On,
            (false, false) => Mark::Off,
        };
        let (mut response, words) = mark(ui, state, false, self.swatch, self.text);
        if response.clicked() {
            *self.checked = !*self.checked;
            response.mark_changed();
        }
        let checked = *self.checked;
        response.widget_info(|| {
            if self.mixed {
                egui::WidgetInfo::labeled(egui::WidgetType::Checkbox, ui.is_enabled(), &words)
            } else {
                egui::WidgetInfo::selected(
                    egui::WidgetType::Checkbox,
                    ui.is_enabled(),
                    checked,
                    &words,
                )
            }
        });
        response
    }
}

pub(crate) fn tick(checked: &mut bool, text: impl Into<egui::WidgetText>) -> Tick<'_> {
    Tick {
        checked,
        text: text.into(),
        swatch: None,
        mixed: false,
    }
}

/// A tick box in a column whose heading says what it is for.
pub(crate) fn tick_only(checked: &mut bool) -> Tick<'_> {
    tick(checked, "")
}

pub(crate) fn checkbox(
    ui: &mut Ui,
    checked: &mut bool,
    text: impl Into<egui::WidgetText>,
) -> egui::Response {
    ui.add(tick(checked, text))
}

/// One of several choices that exclude each other.
pub(crate) fn radio(
    ui: &mut Ui,
    chosen: bool,
    text: impl Into<egui::WidgetText>,
) -> egui::Response {
    let (response, words) = mark(
        ui,
        if chosen { Mark::On } else { Mark::Off },
        true,
        None,
        text.into(),
    );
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

/// A field to write in, as tall as the buttons beside it.
pub(crate) fn text_field(text: &mut dyn egui::TextBuffer) -> egui::TextEdit<'_> {
    egui::TextEdit::singleline(text)
        .margin(egui::Margin::symmetric(6, 3))
        .vertical_align(egui::Align::Center)
}

/// Such a field with nothing more to set.
pub(crate) fn text_box(ui: &mut Ui, text: &mut dyn egui::TextBuffer) -> egui::Response {
    ui.add(text_field(text))
}

/// One of a few choices that stand beside each other.
pub(crate) fn choice<T: PartialEq>(ui: &mut Ui, current: &mut T, value: T, text: String) {
    if page_tab(ui, *current == value, true, &text).clicked() {
        *current = value;
    }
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

/// A list to choose from, which looks like the field it is.
#[must_use = "it is drawn by show_ui"]
pub(crate) struct DropDown(egui::ComboBox);

impl DropDown {
    /// `id_source` only tells widgets apart. Called `salt`, code scanning takes it for a
    /// cryptographic one and reports every list.
    pub(crate) fn new(id_source: impl egui::AsIdSalt) -> Self {
        Self(egui::ComboBox::from_id_salt(id_source).icon(chevron))
    }

    /// With its name beside it.
    pub(crate) fn named(id_source: impl egui::AsIdSalt, name: impl Into<egui::WidgetText>) -> Self {
        Self(egui::ComboBox::new(id_source, name).icon(chevron))
    }

    pub(crate) fn height(self, height: f32) -> Self {
        Self(self.0.height(height))
    }

    pub(crate) fn close_behavior(self, behavior: egui::PopupCloseBehavior) -> Self {
        Self(self.0.close_behavior(behavior))
    }

    pub(crate) fn width(self, width: f32) -> Self {
        Self(self.0.width(width))
    }

    pub(crate) fn selected_text(self, text: impl Into<egui::WidgetText>) -> Self {
        Self(self.0.selected_text(text))
    }

    pub(crate) fn truncate(self) -> Self {
        Self(self.0.truncate())
    }

    pub(crate) fn show_ui<R>(
        self,
        ui: &mut Ui,
        choices: impl FnOnce(&mut Ui) -> R,
    ) -> egui::InnerResponse<Option<R>> {
        let style = ui.style().clone();
        as_field(ui);
        let shown = self.0.show_ui(ui, |ui| {
            ui.set_style(style.clone());
            choices(ui)
        });
        ui.set_style(style);
        shown
    }
}

/// The name a card gives its place, so that a section inside it knows that it has one.
const CARD: &str = "cdmw-card";

/// Whether `ui` is inside a card already.
fn in_card(ui: &Ui) -> bool {
    ui.stack().iter().any(|place| place.tags().contains(CARD))
}

/// A card across the panel. Inside another card it is only its contents.
pub(crate) fn card<R>(ui: &mut Ui, body: impl FnOnce(&mut Ui) -> R) -> R {
    framed(ui, GAP, body)
}

/// Text that stands between cards, in line with the text in them.
pub(crate) fn beside_cards<R>(ui: &mut Ui, body: impl FnOnce(&mut Ui) -> R) -> R {
    if in_card(ui) {
        return ui.horizontal_wrapped(body).inner;
    }
    Frame::new()
        .inner_margin(egui::Margin::symmetric(GAP as i8, 0))
        .show(ui, |ui| ui.horizontal_wrapped(body).inner)
        .inner
}

/// The name of the cards that follow it in a tool panel.
pub(crate) fn caption(ui: &mut Ui, text: String) {
    beside_cards(ui, |ui| ui.weak(text));
}

/// The card of a section that folds: its heading brings its own height.
pub(crate) fn section_card<R>(ui: &mut Ui, body: impl FnOnce(&mut Ui) -> R) -> R {
    framed(ui, SECTION_EDGE, body)
}

/// Over and under a section's heading, and what the contents under it add to that.
const SECTION_EDGE: f32 = 3.0;
pub(crate) const SECTION_END: f32 = GAP - SECTION_EDGE;

fn framed<R>(ui: &mut Ui, edge: f32, body: impl FnOnce(&mut Ui) -> R) -> R {
    if in_card(ui) {
        return body(ui);
    }
    let shown = panel(ui)
        .inner_margin(egui::Margin::symmetric(GAP as i8, edge as i8))
        .show(ui, |ui| {
            let tags = egui::UiStackInfo::new(egui::UiKind::Frame).with_tag(CARD);
            ui.scope_builder(egui::UiBuilder::new().ui_stack_info(tags), |ui| {
                ui.set_width(ui.available_width());
                body(ui)
            })
            .inner
        })
        .inner;
    ui.add_space((GAP - ui.spacing().item_spacing.y).max(0.0));
    shown
}

/// A message across the top of the page, on a panel of its own.
pub(crate) fn banner(ui: &Ui, id: &'static str) -> egui::Panel {
    let gap = GAP as i8;
    egui::Panel::top(id)
        .resizable(false)
        .show_separator_line(false)
        .frame(
            panel(ui)
                .inner_margin(egui::Margin::symmetric(gap, 4))
                .outer_margin(egui::Margin {
                    left: gap,
                    right: gap,
                    top: 0,
                    bottom: gap,
                }),
        )
}

/// A tool panel's frame: as dark as the window, so that the cards in it stand out.
pub(crate) fn bare_panel(ui: &Ui, margin: egui::Margin) -> Frame {
    Frame::new()
        .fill(ui.visuals().panel_fill)
        .inner_margin(margin)
}
