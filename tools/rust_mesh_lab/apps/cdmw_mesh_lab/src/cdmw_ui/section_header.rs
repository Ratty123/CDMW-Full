//! The sections that fold: each a card of its own in the panel, with its title on top.
//! One inside another card is only its title and what is under it.

use super::*;
use egui::collapsing_header::CollapsingState;

pub(crate) struct CdmwSection(egui::CollapsingHeader);

impl CdmwSection {
    /// `title` is already translated.
    pub(crate) fn new(title: impl Into<egui::WidgetText>) -> Self {
        Self(egui::CollapsingHeader::new(title))
    }

    pub(crate) fn id_salt(self, id: impl egui::AsIdSalt) -> Self {
        Self(self.0.id_salt(id))
    }

    pub(crate) fn default_open(self, open: bool) -> Self {
        Self(self.0.default_open(open))
    }

    pub(crate) fn open(self, open: Option<bool>) -> Self {
        Self(self.0.open(open))
    }

    pub(crate) fn show<R>(
        self,
        ui: &mut egui::Ui,
        body: impl FnOnce(&mut egui::Ui) -> R,
    ) -> egui::CollapsingResponse<R> {
        look::section_card(ui, |ui| {
            let style = Self::write_heading(ui);
            let section = self.0.show_unindented(ui, |ui| {
                ui.set_style(style.clone());
                let shown = body(ui);
                ui.add_space(look::SECTION_END);
                shown
            });
            ui.set_style(style);
            section
        })
    }

    /// Gives the next heading the titles' font, and returns the style to go back to.
    fn write_heading(ui: &mut egui::Ui) -> std::sync::Arc<egui::Style> {
        let style = ui.style().clone();
        let title = egui::TextStyle::Heading.resolve(&style);
        let changed = ui.style_mut();
        changed.text_styles.insert(egui::TextStyle::Button, title);
        changed.visuals.collapsing_header_frame = false;
        let strong = changed.visuals.strong_text_color();
        changed.visuals.widgets.inactive.fg_stroke.color = strong;
        style
    }
}

/// A section of a tool panel: a card like the menus have, with a heading that folds it.
/// What needs attention while it is closed goes on the heading, at the right.
pub(crate) struct CdmwPanelCard {
    title: String,
    id: String,
    open: bool,
    tag: Option<(String, bool)>,
    hints: Vec<String>,
    refusal: Option<String>,
}

impl CdmwPanelCard {
    /// `title` is the English name; the card shows its translation.
    pub(crate) fn new(title: &str) -> Self {
        Self {
            title: crate::localization::tr(title),
            id: title.to_owned(),
            open: true,
            tag: None,
            hints: Vec::new(),
            refusal: None,
        }
    }

    /// Starts folded, for what is not needed all the time.
    pub(crate) fn closed(mut self) -> Self {
        self.open = false;
        self
    }

    /// A short translated note at the right end of the heading, if there is room.
    pub(crate) fn tag(mut self, tag: Option<String>) -> Self {
        self.tag = tag.map(|text| (text, false));
        self
    }

    /// The same, in the theme's warning colour.
    pub(crate) fn warning(mut self, tag: Option<String>) -> Self {
        if let Some(text) = tag {
            self.tag = Some((text, true));
        }
        self
    }

    /// Explains the section when the pointer rests on its heading.
    pub(crate) fn hint(mut self, hint: impl Into<String>) -> Self {
        self.hints.push(hint.into());
        self
    }

    /// Greys the section out and keeps it folded; the reason is on its heading.
    pub(crate) fn refused(mut self, reason: Option<String>) -> Self {
        self.refusal = reason;
        self
    }

    /// Draws the card, and what `body` draws in it while it is open.
    pub(crate) fn show<R>(
        self,
        ui: &mut egui::Ui,
        body: impl FnOnce(&mut egui::Ui) -> R,
    ) -> Option<R> {
        let id = ui.make_persistent_id(("cdmw-panel-card", &self.id));
        let mut state = CollapsingState::load_with_default_open(ui.ctx(), id, self.open);
        let refused = self.refusal.is_some();
        let openness = if refused {
            0.0
        } else {
            state.openness(ui.ctx())
        };
        let spacing = ui.spacing().item_spacing;
        look::section_card(ui, |ui| {
            ui.spacing_mut().item_spacing.y = 0.0;
            let heading = ui
                .add_enabled_ui(!refused, |ui| self.heading(ui, openness))
                .inner;
            if refused {
                return None;
            }
            if heading.clicked() {
                state.toggle(ui);
            }
            state
                .show_body_unindented(ui, |ui| {
                    ui.set_width(ui.available_width());
                    ui.spacing_mut().item_spacing = spacing;
                    let shown = body(ui);
                    ui.add_space(look::SECTION_END);
                    shown
                })
                .map(|body| body.inner)
        })
    }

    fn heading(self, ui: &mut egui::Ui, openness: f32) -> egui::Response {
        let text = ui.text_style_height(&egui::TextStyle::Button);
        let arrow = (text * 0.6).round();
        let (rect, response) = ui.allocate_exact_size(
            egui::vec2(ui.available_width(), ui.spacing().interact_size.y),
            egui::Sense::click(),
        );
        let (enabled, title) = (ui.is_enabled(), self.title);
        response.widget_info(|| {
            egui::WidgetInfo::selected(
                egui::WidgetType::CollapsingHeader,
                enabled,
                openness > 0.5,
                &title,
            )
        });
        let visuals = ui.visuals();
        let colour = visuals.strong_text_color();
        // The bar goes out to the card's edge, so that the arrow stands under its corner.
        let bar = rect.expand2(egui::vec2(look::GAP - 3.0, 0.0));
        if response.hovered() {
            let fill = visuals.faint_bg_color;
            ui.painter().rect_filled(bar, look::RADIUS, fill);
        }
        if response.has_focus() {
            let focus = egui::Stroke::new(1.0, ui.visuals().hyperlink_color);
            ui.painter()
                .rect_stroke(bar, look::RADIUS, focus, egui::StrokeKind::Inside);
        }
        let place = egui::Rect::from_center_size(
            egui::pos2(rect.left() + arrow * 0.5, rect.center().y),
            egui::Vec2::splat(arrow),
        );
        egui::collapsing_header::paint_default_icon(
            ui,
            openness,
            &response.clone().with_new_rect(place),
        );
        let left = place.right() + 6.0;
        let mut room = rect.right() - left;
        let wanted = cdmw_text_width(ui, title.clone(), egui::TextStyle::Heading);
        if let Some((tag, warning)) = self.tag {
            let tag_colour = if warning {
                cdmw_warning_colour(ui)
            } else {
                ui.visuals().weak_text_color()
            };
            let font = egui::TextStyle::Small.resolve(ui.style());
            let galley = ui.painter().layout_no_wrap(tag, font, tag_colour);
            let used = galley.size().x + 10.0;
            if wanted + used <= room {
                let at = egui::pos2(
                    rect.right() - galley.size().x,
                    rect.center().y - galley.size().y * 0.5,
                );
                ui.painter().galley(at, galley, tag_colour);
                room -= used;
            }
        }
        let galley = egui::WidgetText::from(egui::RichText::new(title).color(colour)).into_galley(
            ui,
            Some(egui::TextWrapMode::Truncate),
            room,
            egui::TextStyle::Heading,
        );
        let at = egui::pos2(left, rect.center().y - galley.size().y * 0.5);
        let response = if galley.elided {
            response.on_hover_text(galley.text())
        } else {
            response
        };
        ui.painter().galley(at, galley, colour);
        let response = self
            .hints
            .into_iter()
            .fold(response, |response, hint| response.on_hover_text(hint));
        match self.refusal {
            Some(reason) => response.on_disabled_hover_text(reason),
            None => response,
        }
    }
}
