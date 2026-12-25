//! The Tattoos tab beside the 3D view.
use super::picture::thumbnail;
use super::*;
use crate::cdmw_ui::{CdmwMenuRow, cdmw_text_width, cdmw_tool_button_row, cdmw_tool_row};

impl LabApplication {
    pub(crate) fn draw_cdmw_tattoos_section(&mut self, ui: &mut egui::Ui) {
        if !ui.input(|input| input.pointer.any_down()) {
            self.cdmw_tattoo.change_key = None;
        }
        if !self.cdmw_tattoo.is_on() {
            ui.label(crate::localization::tr(
                "Place your own pictures on the skin in 3D. CDMW lays them over the shoulder and wrist seams for you.",
            ));
            ui.weak(crate::localization::tr(
                "CDMW keeps your tattoos for each body. They are here again the next time you open it.",
            ));
            if cdmw_tool_button_row(ui, "Start Tattoos", true).clicked()
                && let Err(message) = self.start_cdmw_tattoos()
            {
                self.tattoo_say(message);
            }
            self.draw_tattoo_message(ui);
            return;
        }
        let page_top = ui.cursor().top();
        let active = self.cdmw_tattoo.active;
        let mut rows = vec![
            CdmwMenuRow::new("Edit Tattoos", true).selected(active),
            CdmwMenuRow::new("Hide Tattoos", true),
        ];
        let arms_hidden = self.cdmw_tattoo.arms_hidden();
        if self.cdmw_tattoo.kind() != Some(TattooKind::Face) {
            rows.push(CdmwMenuRow::new("Hide Arms", true).selected(arms_hidden));
        }
        let mut responses = cdmw_tool_row(ui, rows).into_iter();
        let (Some(edit), Some(hide)) = (responses.next(), responses.next()) else {
            return;
        };
        if edit
            .on_hover_text(crate::localization::tr(
                "On: the mouse places and moves tattoos. Off: it works the other tools, and the tattoos stay in view.",
            ))
            .clicked()
        {
            if active {
                self.disarm_cdmw_tattoos();
                self.tattoo_say("");
            } else if let Err(message) = self.start_cdmw_tattoos() {
                self.tattoo_say(message);
            }
        }
        if hide
            .on_hover_text(crate::localization::tr(
                "Show the plain skin again. Everything you placed is kept.",
            ))
            .clicked()
        {
            self.end_cdmw_tattoos();
        }
        if !self.cdmw_tattoo.is_on() {
            return;
        }
        if let Some(arms) = responses.next()
            && arms
                .on_hover_text(crate::localization::tr(
                    "Takes both arms and hands out of the view, so you can reach the skin behind them. The tattoos on them stay.",
                ))
                .clicked()
            && let Err(message) = self.show_tattoo_arms(arms_hidden)
        {
            self.tattoo_say(message);
        }
        ui.weak(crate::localization::tr(
            "The body is shown the same way round as in the game.",
        ));
        self.draw_tattoo_message(ui);
        section("Designs").show(ui, |ui| self.draw_tattoo_designs(ui));
        section("On the body").show(ui, |ui| self.draw_placed_tattoos(ui));
        section("Tattoo sheet").show(ui, |ui| {
            self.draw_tattoo_output(ui);
            self.draw_tattoo_sheet_picture(ui, page_top);
        });
    }

    /// The flat sheet with its skin, as large as the room left under the commands.
    fn draw_tattoo_sheet_picture(&self, ui: &mut egui::Ui, page_top: f32) {
        let Some(picture) = &self.cdmw_tattoo.picture else {
            return;
        };
        const LEAST: f32 = 120.0;
        const MOST: f32 = 512.0;
        const MARGIN: f32 = 12.0;
        let widest = ui.available_width().min(MOST);
        // From the top of the page, so scrolling does not change it.
        let left = ui.clip_rect().height() - (ui.cursor().top() - page_top) - MARGIN;
        let side = left.clamp(LEAST.min(widest), widest);
        ui.vertical_centered(|ui| {
            picture
                .show(ui, side, self.cdmw_tattoo.keep_colours)
                .on_hover_text(crate::localization::tr(match self.cdmw_tattoo.kind() {
                    Some(TattooKind::Face) => "The flat picture that goes into the mod.",
                    _ => "The flat picture that goes into the mod. The neck, hands and feet have their own places in it.",
                }));
        });
    }

    fn draw_tattoo_message(&self, ui: &mut egui::Ui) {
        if !self.cdmw_tattoo.message.is_empty() {
            ui.label(crate::localization::tr(&self.cdmw_tattoo.message));
            ui.add_space(4.0);
        }
    }

    fn draw_tattoo_designs(&mut self, ui: &mut egui::Ui) {
        let mut chosen = None;
        let listed = self
            .cdmw_tattoo
            .listed_designs()
            .map(|design| design.id)
            .collect::<Vec<_>>();
        if !listed.is_empty() {
            ui.horizontal_wrapped(|ui| {
                for design in &mut self.cdmw_tattoo.designs {
                    if !listed.contains(&design.id) {
                        continue;
                    }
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
        }
        if let Some(id) = chosen {
            self.cdmw_tattoo.picked = Some(id);
            self.cdmw_tattoo.placing = true;
            self.cdmw_tattoo.active = true;
            self.say_next_tattoo_step();
        }
        let picked = self.cdmw_tattoo.picked;
        let placing = self.cdmw_tattoo.placing;
        let [add, place] = tool_row(
            ui,
            [
                CdmwMenuRow::new("Add Design…", true),
                CdmwMenuRow::new("Place on Body", picked.is_some())
                    .selected(placing && picked.is_some()),
            ],
        );
        if add
            .on_hover_text(crate::localization::tr(
                "A PNG with a see-through background works best. A drawing on white paper works too.",
            ))
            .clicked()
        {
            self.add_tattoo_design_files();
        }
        if place
            .on_hover_text(crate::localization::tr(
                "Click the skin where the middle of the design should go.",
            ))
            .clicked()
        {
            self.cdmw_tattoo.placing = !placing;
            self.cdmw_tattoo.active |= !placing;
            self.say_next_tattoo_step();
        }
        if let Some((id, mut paper)) = self
            .cdmw_tattoo
            .picked
            .and_then(|id| self.cdmw_tattoo.design(id))
            .map(|design| (design.id, design.paper))
            && crate::look::checkbox(
                ui,
                &mut paper,
                crate::localization::tr("White is see-through"),
            )
            .on_hover_text(crate::localization::tr(
                "For a drawing or scan on white paper: only the dark lines become ink.",
            ))
            .changed()
        {
            self.cdmw_tattoo.set_paper(id, paper);
        }
        if let Some(id) = picked {
            let [remove] = tool_row(ui, [CdmwMenuRow::new("Remove Design", true).danger()]);
            if remove
                .on_hover_text(crate::localization::tr(
                    "Also removes the tattoos placed with it. Undo brings those back.",
                ))
                .clicked()
            {
                self.remove_tattoo_design(id);
            }
        }
    }

    fn draw_placed_tattoos(&mut self, ui: &mut egui::Ui) {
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
                        if crate::look::checkbox(ui, &mut visible, "")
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
        let [remove_all] = tool_row(ui, [CdmwMenuRow::new("Remove All Tattoos", true).danger()]);
        if remove_all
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
        let labels = ["Width", "Turn", "Strength", "Reach"].map(crate::localization::tr);
        let label_width = labels
            .iter()
            .map(|label| cdmw_text_width(ui, label.clone(), egui::TextStyle::Body))
            .fold(0.0, f32::max);
        // The number after a slider is as wide as egui makes it for "100.0 cm".
        let number = ui.spacing().interact_size.x
            + cdmw_text_width(ui, "00".to_owned(), egui::TextStyle::Button);
        ui.spacing_mut().slider_width =
            (ui.available_width() - label_width - number - ui.spacing().item_spacing.x * 3.0)
                .clamp(60.0, 300.0);
        let [width, turn, strong, far] = labels;
        let mut row =
            |ui: &mut egui::Ui, name: &'static str, label: String, slider: egui::Slider<'_>| {
                ui.label(label);
                if ui.add(slider).changed() {
                    key = Some((id, name));
                }
                ui.end_row();
            };
        let mut centimetres = placement.width * 100.0;
        let mut degrees = placement.angle.to_degrees();
        // One turn either way, however often it was dragged around.
        degrees = (degrees + 180.0).rem_euclid(360.0) - 180.0;
        let mut strength = placement.opacity * 100.0;
        let mut reach = placement.depth * 100.0;
        egui::Grid::new("cdmw-tattoo-settings")
            .num_columns(2)
            .show(ui, |ui| {
                row(
                    ui,
                    "width",
                    width,
                    egui::Slider::new(&mut centimetres, MIN_WIDTH * 100.0..=MAX_WIDTH * 100.0)
                        .logarithmic(true)
                        .max_decimals(1)
                        .suffix(" cm"),
                );
                row(
                    ui,
                    "angle",
                    turn,
                    egui::Slider::new(&mut degrees, -180.0..=180.0)
                        .max_decimals(1)
                        .suffix("°"),
                );
                row(
                    ui,
                    "opacity",
                    strong,
                    egui::Slider::new(&mut strength, 0.0..=100.0)
                        .max_decimals(0)
                        .suffix(" %"),
                );
                if placement.wrap.is_none() {
                    row(
                        ui,
                        "depth",
                        far,
                        egui::Slider::new(&mut reach, 5.0..=300.0)
                            .max_decimals(0)
                            .suffix(" %"),
                    );
                }
            });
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
            crate::look::checkbox(ui, &mut mirror,
                crate::localization::tr("Mirror to the other side"),
            )
            .on_hover_text(crate::localization::tr(
                "The same tattoo, reflected, on the other arm or leg.",
            ));
            crate::look::checkbox(ui, &mut wrap, crate::localization::tr("Wrap around the limb"))
                .on_hover_text(crate::localization::tr(
                    "Lay the design around an arm or leg like a sleeve, so its sides do not smear.",
                ));
            crate::look::checkbox(ui, &mut placement.flip, crate::localization::tr("Flip"));
            crate::look::checkbox(
                ui,
                &mut placement.stay_on_part,
                crate::localization::tr("Stay on this body part"),
            )
            .on_hover_text(crate::localization::tr(
                "Keeps the ink off other parts that are close by, such as the hip behind an arm. Off: it covers all skin within its reach.",
            ));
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
            && cdmw_tool_button_row(ui, "Fit Once Around", true)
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
        let [duplicate, forward, back, delete] = tool_row(
            ui,
            [
                CdmwMenuRow::new("Duplicate", true),
                CdmwMenuRow::new("Bring Forward", index < last),
                CdmwMenuRow::new("Send Back", index > 0),
                CdmwMenuRow::new("Delete Tattoo", true).danger(),
            ],
        );
        if duplicate.clicked()
            && let Err(message) = self.duplicate_tattoo(index)
        {
            self.tattoo_say(message);
        }
        if forward.clicked() {
            self.cdmw_tattoo
                .change(None, |tattoos| tattoos.swap(index, index + 1));
        }
        if back.clicked() {
            self.cdmw_tattoo
                .change(None, |tattoos| tattoos.swap(index, index - 1));
        }
        if delete.clicked() {
            self.cdmw_tattoo.change(None, |tattoos| {
                tattoos.retain(|tattoo| tattoo.id != id);
            });
            self.cdmw_tattoo.selected = None;
        }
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
        if let Some(name) = self.cdmw_tattoo.base.as_ref().map(|base| base.name.clone()) {
            ui.label(crate::localization::tr(format!("Starts from {name}")));
            if cdmw_tool_button_row(ui, "Remove Sheet", true).clicked() {
                self.cdmw_tattoo.base = None;
                self.cdmw_tattoo.drop_base_maps();
                self.cdmw_tattoo.touched();
            }
        } else if cdmw_tool_button_row(ui, "Start From a Sheet…", true)
            .on_hover_text(crate::localization::tr(
                "Put a finished tattoo texture, such as one from the game or your own mod, under what you place here.",
            ))
            .clicked()
        {
            self.choose_tattoo_base();
        }
        if crate::look::checkbox(ui, &mut self.cdmw_tattoo.keep_colours,
                crate::localization::tr("Keep picture colours (untested in game)"),
            )
            .on_hover_text(crate::localization::tr(
                "Off: ink like the game's own tattoos, coloured by the barbershop. On: the design's own colours are written.",
            ))
            .changed()
        {
            self.cdmw_tattoo.touched();
        }
        let [build, picture, save, open] = tool_row(
            ui,
            [
                CdmwMenuRow::new("Build Tattoo Mod…", !self.cdmw_busy()),
                CdmwMenuRow::new("Save Sheet as PNG…", true),
                CdmwMenuRow::new("Save Tattoo Project…", true),
                CdmwMenuRow::new("Open Tattoo Project…", true),
            ],
        );
        if build
            .on_hover_text(crate::localization::tr(
                "Choose which game tattoo your design replaces, then CDMW writes the mod.",
            ))
            .on_disabled_hover_text(crate::localization::tr("Wait for the edit to finish."))
            .clicked()
        {
            self.build_tattoo_mod();
        }
        if picture.clicked() {
            self.choose_tattoo_sheet_file();
        }
        if save
            .on_hover_text(crate::localization::tr(
                "Keeps every tattoo movable, with its picture, in one file.",
            ))
            .clicked()
        {
            self.choose_tattoo_project(true);
        }
        if open.clicked() {
            self.choose_tattoo_project(false);
        }
    }
}

fn section(title: &str) -> crate::cdmw_ui::CdmwSection {
    crate::localization::collapsing(title).default_open(true)
}

/// One block of commands, and what the pointer did to each.
fn tool_row<const N: usize>(ui: &mut egui::Ui, rows: [CdmwMenuRow<'_>; N]) -> [egui::Response; N] {
    // There is one response for each command.
    let Ok(responses) = cdmw_tool_row(ui, rows.into()).try_into() else {
        unreachable!()
    };
    responses
}
