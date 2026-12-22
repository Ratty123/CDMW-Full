//! The heading of a section that folds: a bar across the panel, as in Blender,
//! instead of a loose line of text between the controls.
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
        let style = Self::frame_heading(ui);
        let section = self.0.show(ui, |ui| {
            ui.set_style(style.clone());
            body(ui)
        });
        ui.set_style(style);
        section
    }

    pub(crate) fn show_unindented<R>(
        self,
        ui: &mut egui::Ui,
        body: impl FnOnce(&mut egui::Ui) -> R,
    ) -> egui::CollapsingResponse<R> {
        let style = Self::frame_heading(ui);
        let section = self.0.show_unindented(ui, |ui| {
            ui.set_style(style.clone());
            body(ui)
        });
        ui.set_style(style);
        section
    }

    /// Gives the next heading its bar, and returns the style to go back to after it.
    fn frame_heading(ui: &mut egui::Ui) -> std::sync::Arc<egui::Style> {
        let style = ui.style().clone();
        ui.spacing_mut().button_padding.y += 1.5;
        let visuals = ui.visuals_mut();
        visuals.collapsing_header_frame = true;
        let border = visuals.widgets.noninteractive.bg_stroke;
        visuals.widgets.inactive.weak_bg_fill = visuals.faint_bg_color;
        for state in [
            &mut visuals.widgets.inactive,
            &mut visuals.widgets.hovered,
            &mut visuals.widgets.active,
        ] {
            state.bg_stroke = border;
        }
        style
    }
}
