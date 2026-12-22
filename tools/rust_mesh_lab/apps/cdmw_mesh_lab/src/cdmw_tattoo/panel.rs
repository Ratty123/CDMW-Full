//! The Tattoos panel.
use super::*;

const NARROW: f32 = 0.85;

impl LabApplication {
    /// Whether this session's mesh is a body or head the game draws tattoos on.
    pub(crate) fn cdmw_tattoos_available(&mut self) -> bool {
        self.cdmw_tattoo_layout().is_some()
    }

    /// The whole Tattoos panel, wherever the layout puts it.
    pub(crate) fn draw_cdmw_tattoos_section(&mut self, ui: &mut egui::Ui) {
        if !ui.input(|input| input.pointer.any_down()) {
            self.cdmw_tattoo.change_key = None;
        }
        if !self.cdmw_tattoos_available() {
            ui.label(crate::localization::tr(
                "Open a character's body or head to use Tattoos.",
            ));
            ui.weak(crate::localization::tr(
                "The Tattoos button at the top of the Mesh Editor opens one for you.",
            ));
            return;
        }
        if !self.cdmw_tattoo.is_on() {
            ui.label(crate::localization::tr(
                "Place your own pictures on the skin in 3D. CDMW lays them over the shoulder and wrist seams for you.",
            ));
            ui.weak(crate::localization::tr(
                "CDMW keeps your tattoos for each body. They are here again the next time you open it.",
            ));
            if ui
                .button(crate::localization::tr("Start Tattoos"))
                .clicked()
                && let Err(message) = self.start_cdmw_tattoos()
            {
                self.tattoo_say(message);
            }
            self.draw_tattoo_message(ui);
            return;
        }
        ui.horizontal_wrapped(|ui| {
            let mut active = self.cdmw_tattoo.active;
            if ui
                .toggle_value(&mut active, crate::localization::tr("Edit Tattoos"))
                .on_hover_text(crate::localization::tr(
                    "On: the mouse places and moves tattoos. Off: it works the other tools, and the tattoos stay in view.",
                ))
                .changed()
            {
                if active {
                    if let Err(message) = self.start_cdmw_tattoos() {
                        self.tattoo_say(message);
                    }
                } else {
                    self.disarm_cdmw_tattoos();
                }
            }
            if ui
                .button(crate::localization::tr("Hide Tattoos"))
                .on_hover_text(crate::localization::tr(
                    "Show the plain skin again. Everything you placed is kept.",
                ))
                .clicked()
            {
                self.end_cdmw_tattoos();
            }
        });
        if !self.cdmw_tattoo.is_on() {
            return;
        }
        ui.weak(crate::localization::tr(
            "The body is shown the same way round as in the game.",
        ));
        ui.separator();
        self.draw_tattoo_designs(ui);
        ui.separator();
        self.draw_placed_tattoos(ui);
        ui.separator();
        self.draw_tattoo_output(ui);
        self.draw_tattoo_message(ui);
    }

    fn draw_tattoo_message(&self, ui: &mut egui::Ui) {
        if !self.cdmw_tattoo.message.is_empty() {
            ui.add_space(4.0);
            ui.label(crate::localization::tr(&self.cdmw_tattoo.message));
        }
    }

    fn draw_tattoo_designs(&mut self, ui: &mut egui::Ui) {
        ui.strong(crate::localization::tr("Designs"));
        let mut chosen = None;
        let mut removed = None;
        ui.horizontal_wrapped(|ui| {
            for design in &mut self.cdmw_tattoo.designs {
                let texture = design.thumbnail.get_or_insert_with(|| {
                    thumbnail(ui.ctx(), design.id, &design.png, design.paper)
                });
                let size = texture.size_vec2();
                let fit = size * (52.0 / size.x.max(size.y).max(1.0));
                let picked = self.cdmw_tattoo.picked == Some(design.id);
                let response = ui
                    .add_sized(
                        [60.0, 60.0],
                        egui::Button::image(egui::load::SizedTexture::new(texture.id(), fit))
                            .selected(picked),
                    )
                    .on_hover_text(&design.name);
                response.widget_info(|| {
                    egui::WidgetInfo::selected(
                        egui::WidgetType::Button,
                        true,
                        picked,
                        design.name.as_str(),
                    )
                });
                if response.clicked() {
                    chosen = Some(design.id);
                }
            }
        });
        if let Some(id) = chosen {
            self.cdmw_tattoo.picked = Some(id);
            self.cdmw_tattoo.placing = true;
            self.cdmw_tattoo.active = true;
        }
        ui.horizontal_wrapped(|ui| {
            if ui
                .button(crate::localization::tr("Add Design…"))
                .on_hover_text(crate::localization::tr(
                    "A PNG with a see-through background works best. A drawing on white paper works too.",
                ))
                .clicked()
            {
                self.add_tattoo_design_files();
            }
            let picked = self.cdmw_tattoo.picked;
            ui.add_enabled_ui(picked.is_some(), |ui| {
                let mut placing = self.cdmw_tattoo.placing;
                if ui
                    .toggle_value(&mut placing, crate::localization::tr("Place on Body"))
                    .on_hover_text(crate::localization::tr(
                        "Click the skin where the middle of the design should go.",
                    ))
                    .changed()
                {
                    self.cdmw_tattoo.placing = placing;
                    self.cdmw_tattoo.active |= placing;
                }
                if ui
                    .button(crate::localization::tr("Remove Design"))
                    .on_hover_text(crate::localization::tr(
                        "Also removes the tattoos placed with it. Undo brings those back.",
                    ))
                    .clicked()
                {
                    removed = picked;
                }
            });
        });
        if let Some(id) = removed {
            self.cdmw_tattoo.remove_design(id);
        }
        if let Some((id, mut paper)) = self
            .cdmw_tattoo
            .picked
            .and_then(|id| self.cdmw_tattoo.design(id))
            .map(|design| (design.id, design.paper))
            && ui
                .checkbox(&mut paper, crate::localization::tr("White is see-through"))
                .on_hover_text(crate::localization::tr(
                    "For a drawing or scan on white paper: only the dark lines become ink.",
                ))
                .changed()
        {
            self.cdmw_tattoo.set_paper(id, paper);
        }
    }

    fn draw_placed_tattoos(&mut self, ui: &mut egui::Ui) {
        ui.strong(crate::localization::tr("On the body"));
        if self.cdmw_tattoo.tattoos.is_empty() {
            ui.weak(crate::localization::tr("Nothing placed yet."));
            return;
        }
        let rows = self
            .cdmw_tattoo
            .tattoos
            .iter()
            .enumerate()
            .rev()
            .map(|(index, tattoo)| {
                let name = self
                    .cdmw_tattoo
                    .design(tattoo.design)
                    .map_or("", |design| design.name.as_str());
                (tattoo.id, format!("{} · {name}", index + 1), tattoo.visible)
            })
            .collect::<Vec<_>>();
        egui::ScrollArea::vertical()
            .id_salt("cdmw-tattoo-list")
            .max_height(150.0)
            .show(ui, |ui| {
                for (id, name, mut visible) in rows {
                    ui.horizontal(|ui| {
                        if ui
                            .checkbox(&mut visible, "")
                            .on_hover_text(crate::localization::tr("Show this tattoo"))
                            .changed()
                        {
                            self.cdmw_tattoo.change(None, |tattoos| {
                                if let Some(tattoo) = tattoos.iter_mut().find(|t| t.id == id) {
                                    tattoo.visible = visible;
                                }
                            });
                        }
                        ui.style_mut().wrap_mode = Some(egui::TextWrapMode::Truncate);
                        if ui
                            .selectable_label(self.cdmw_tattoo.selected == Some(id), &name)
                            .clicked()
                        {
                            self.cdmw_tattoo.selected = Some(id);
                            self.cdmw_tattoo.placing = false;
                        }
                    });
                }
            });
        if ui
            .button(crate::localization::tr("Remove All Tattoos"))
            .on_hover_text(crate::localization::tr(
                "Takes everything off the body. Undo brings it back, and your designs stay in the list.",
            ))
            .clicked()
        {
            self.remove_all_tattoos();
            return;
        }
        if let Some(index) = self.cdmw_tattoo.selected_index() {
            self.draw_tattoo_settings(ui, index);
        } else {
            ui.weak(crate::localization::tr(
                "Click a tattoo on the body or in the list to change it.",
            ));
        }
    }

    fn draw_tattoo_settings(&mut self, ui: &mut egui::Ui, index: usize) {
        let tattoo = self.cdmw_tattoo.tattoos[index].clone();
        let id = tattoo.id;
        let mut placement = tattoo.placement.clone();
        let mut key = None;
        ui.spacing_mut().slider_width = (ui.available_width() * NARROW - 90.0).clamp(80.0, 260.0);
        let mut row =
            |ui: &mut egui::Ui, name: &'static str, label: &str, slider: egui::Slider<'_>| {
                ui.label(crate::localization::tr(label));
                if ui.add(slider).changed() {
                    key = Some((id, name));
                }
            };
        let mut centimetres = placement.width * 100.0;
        let mut degrees = placement.angle.to_degrees();
        // One turn either way, however often it was dragged around.
        degrees = (degrees + 180.0).rem_euclid(360.0) - 180.0;
        let mut strength = placement.opacity * 100.0;
        let mut reach = placement.depth * 100.0;
        row(
            ui,
            "width",
            "Width",
            egui::Slider::new(&mut centimetres, MIN_WIDTH * 100.0..=MAX_WIDTH * 100.0)
                .logarithmic(true)
                .max_decimals(1)
                .suffix(" cm"),
        );
        row(
            ui,
            "angle",
            "Turn",
            egui::Slider::new(&mut degrees, -180.0..=180.0)
                .max_decimals(1)
                .suffix("°"),
        );
        row(
            ui,
            "opacity",
            "Strength",
            egui::Slider::new(&mut strength, 0.0..=100.0)
                .max_decimals(0)
                .suffix(" %"),
        );
        if placement.wrap.is_none() {
            row(
                ui,
                "depth",
                "Reach",
                egui::Slider::new(&mut reach, 5.0..=300.0)
                    .max_decimals(0)
                    .suffix(" %"),
            );
        }
        if let Some((_, name)) = key {
            match name {
                "width" => placement.width = centimetres / 100.0,
                "angle" => placement.angle = degrees.to_radians(),
                "opacity" => placement.opacity = strength / 100.0,
                _ => placement.depth = reach / 100.0,
            }
        }
        let mut mirror = tattoo.mirror;
        let mut wrap = placement.wrap.is_some();
        ui.horizontal_wrapped(|ui| {
            ui.checkbox(
                &mut mirror,
                crate::localization::tr("Mirror to the other side"),
            )
            .on_hover_text(crate::localization::tr(
                "The same tattoo, reflected, on the other arm or leg.",
            ));
            ui.checkbox(&mut wrap, crate::localization::tr("Wrap around the limb"))
                .on_hover_text(crate::localization::tr(
                    "Lay the design around an arm or leg like a sleeve, so its sides do not smear.",
                ));
            ui.checkbox(&mut placement.flip, crate::localization::tr("Flip"));
        });
        if wrap != placement.wrap.is_some() {
            let skin = self.cdmw_tattoo.skin.clone();
            placement.wrap = wrap
                .then(|| find_limb(skin.as_deref()?, placement.center, placement.normal))
                .flatten();
            if wrap && placement.wrap.is_none() {
                self.tattoo_say("There is no limb to wrap around here.");
            }
        }
        if let Some(limb) = placement.wrap
            && ui
                .button(crate::localization::tr("Fit Once Around"))
                .on_hover_text(crate::localization::tr(
                    "Make the design just wide enough for its two ends to meet behind the limb.",
                ))
                .clicked()
        {
            placement.width = limb.once_around().clamp(MIN_WIDTH, MAX_WIDTH);
        }
        let changed = Tattoo {
            placement,
            mirror,
            ..tattoo.clone()
        };
        if changed != tattoo {
            self.cdmw_tattoo.fresh = NewTattoo {
                width: changed.placement.width,
                opacity: changed.placement.opacity,
                mirror: changed.mirror,
                wrap: changed.placement.wrap.is_some(),
            };
            self.cdmw_tattoo
                .change(key, |tattoos| tattoos[index] = changed);
        }
        let last = self.cdmw_tattoo.tattoos.len() - 1;
        ui.horizontal_wrapped(|ui| {
            if ui.button(crate::localization::tr("Duplicate")).clicked()
                && let Err(message) = self.duplicate_tattoo(index)
            {
                self.tattoo_say(message);
            }
            if ui
                .add_enabled(
                    index < last,
                    egui::Button::new(crate::localization::tr("Bring Forward")),
                )
                .clicked()
            {
                self.cdmw_tattoo
                    .change(None, |tattoos| tattoos.swap(index, index + 1));
            }
            if ui
                .add_enabled(
                    index > 0,
                    egui::Button::new(crate::localization::tr("Send Back")),
                )
                .clicked()
            {
                self.cdmw_tattoo
                    .change(None, |tattoos| tattoos.swap(index, index - 1));
            }
            if ui
                .button(crate::localization::tr("Delete Tattoo"))
                .clicked()
            {
                self.cdmw_tattoo.change(None, |tattoos| {
                    tattoos.retain(|tattoo| tattoo.id != id);
                });
                self.cdmw_tattoo.selected = None;
            }
        });
    }

    /// Take every placed tattoo off, as one step Undo brings back. The designs stay.
    pub(super) fn remove_all_tattoos(&mut self) {
        self.cdmw_tattoo.change(None, Vec::clear);
        self.cdmw_tattoo.selected = None;
    }

    pub(super) fn duplicate_tattoo(&mut self, index: usize) -> Result<u64, String> {
        if self.cdmw_tattoo.tattoos.len() >= MAX_TATTOOS {
            return Err(format!(
                "A project holds at most {MAX_TATTOOS} placed tattoos."
            ));
        }
        let mut copy = self.cdmw_tattoo.tattoos[index].clone();
        // A little below the first one, so both can be seen and grabbed.
        let down = copy.placement.center - Vec3::Y * copy.placement.width * 0.5;
        if let Some(hit) = self.cdmw_tattoo.nearest_skin(down) {
            self.cdmw_tattoo.move_placement(&mut copy.placement, hit);
        }
        let id = self.cdmw_tattoo.take_id();
        copy.id = id;
        self.cdmw_tattoo.selected = Some(id);
        self.cdmw_tattoo.change(None, |tattoos| tattoos.push(copy));
        Ok(id)
    }

    fn draw_tattoo_output(&mut self, ui: &mut egui::Ui) {
        ui.strong(crate::localization::tr("Tattoo sheet"));
        ui.horizontal_wrapped(|ui| {
            if let Some(name) = self.cdmw_tattoo.base.as_ref().map(|base| base.name.clone()) {
                ui.label(crate::localization::tr(format!("Starts from {name}")));
                if ui.button(crate::localization::tr("Remove")).clicked() {
                    self.cdmw_tattoo.base = None;
                    self.cdmw_tattoo.drop_base_maps();
                    self.cdmw_tattoo.touched();
                }
            } else if ui
                .button(crate::localization::tr("Start From a Sheet…"))
                .on_hover_text(crate::localization::tr(
                    "Put a finished tattoo texture, such as one from the game or your own mod, under what you place here.",
                ))
                .clicked()
            {
                self.choose_tattoo_base();
            }
        });
        if ui
            .checkbox(
                &mut self.cdmw_tattoo.keep_colours,
                crate::localization::tr("Keep picture colours (untested in game)"),
            )
            .on_hover_text(crate::localization::tr(
                "Off: ink like the game's own tattoos, coloured by the barbershop. On: the design's own colours are written.",
            ))
            .changed()
        {
            self.cdmw_tattoo.touched();
        }
        let ready = !self.cdmw_busy();
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(
                    ready,
                    egui::Button::new(crate::localization::tr("Build Tattoo Mod…")),
                )
                .on_hover_text(crate::localization::tr(
                    "Choose which game tattoo your design replaces, then CDMW writes the mod.",
                ))
                .on_disabled_hover_text(crate::localization::tr("Wait for the edit to finish."))
                .clicked()
            {
                self.build_tattoo_mod();
            }
            if ui
                .button(crate::localization::tr("Save Sheet as PNG…"))
                .clicked()
            {
                self.choose_tattoo_sheet_file();
            }
        });
        ui.horizontal_wrapped(|ui| {
            if ui
                .button(crate::localization::tr("Save Tattoo Project…"))
                .on_hover_text(crate::localization::tr(
                    "Keeps every tattoo movable, with its picture, in one file.",
                ))
                .clicked()
            {
                self.choose_tattoo_project(true);
            }
            if ui
                .button(crate::localization::tr("Open Tattoo Project…"))
                .clicked()
            {
                self.choose_tattoo_project(false);
            }
        });
    }
}

/// The design as ink on a light skin tone, so dark and clear parts both read.
fn thumbnail(context: &egui::Context, id: u64, png: &[u8], paper: bool) -> egui::TextureHandle {
    const SIDE: u32 = 104;
    const SKIN: f32 = 214.0;
    let image = decode_png_rgba8(png).map_or_else(
        |_| egui::ColorImage::filled([1, 1], Color32::GRAY),
        |(width, height, rgba)| {
            let scale = SIDE as f32 / width.max(height) as f32;
            let size = |side: u32| ((side as f32 * scale).round() as u32).max(1);
            let (w, h) = (size(width), size(height));
            let mut small = resize_rgba8_bilinear(&rgba, width, height, w, h);
            for pixel in small.chunks_exact_mut(4) {
                let mut alpha = pixel[3] as f32 / 255.0;
                if paper {
                    alpha *= 1.0 - pixel[..3].iter().copied().min().unwrap_or(0) as f32 / 255.0;
                }
                for value in &mut pixel[..3] {
                    *value = (*value as f32 * alpha + SKIN * (1.0 - alpha)) as u8;
                }
                pixel[3] = 255;
            }
            egui::ColorImage::from_rgba_unmultiplied([w as usize, h as usize], &small)
        },
    );
    context.load_texture(
        format!("cdmw-tattoo-design-{id}"),
        image,
        egui::TextureOptions::LINEAR,
    )
}
