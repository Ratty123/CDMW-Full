//! Edit all rows together so choosing an occupied slot can swap both ends.

use crate::localization::tr;
use egui::{Id, Ui};
use serde_json::Value;

fn target_label(target: &Value, name: &str) -> String {
    if target["cloth"] == true {
        format!("[{}] {name}", tr("Cloth"))
    } else {
        name.to_owned()
    }
}

fn assign(choices: &mut [String], index: usize, target: String, swap: bool) {
    if swap {
        let mut owners = choices
            .iter()
            .enumerate()
            .filter_map(|(i, value)| (*value == target).then_some(i));
        // Do not split an intentional group by picking an arbitrary member.
        if let Some(other) = owners.next()
            && owners.next().is_none()
        {
            choices.swap(index, other);
            return;
        }
    }
    choices[index] = target;
}

/// `text` cut in the middle to fit `width`: the names of a model's parts often differ
/// only in their last letters.
pub(super) fn fit_name(ui: &Ui, text: &str, width: f32) -> String {
    let font = egui::TextStyle::Button.resolve(ui.style());
    let fits = |text: &str| {
        ui.painter()
            .layout_no_wrap(text.to_owned(), font.clone(), egui::Color32::WHITE)
            .size()
            .x
            <= width
    };
    if fits(text) {
        return text.to_owned();
    }
    let letters: Vec<char> = text.chars().collect();
    for kept in (2..letters.len()).rev() {
        let head = kept / 3;
        let short: String = letters[..head]
            .iter()
            .chain(&['…'])
            .chain(&letters[letters.len() - (kept - head)..])
            .collect();
        if fits(&short) {
            return short;
        }
    }
    "…".to_owned()
}

/// One row of the form: the imported part on the left, what it gets on the right.
pub(super) fn columns(ui: &mut Ui, left: impl FnOnce(&mut Ui), right: impl FnOnce(&mut Ui)) {
    ui.horizontal(|ui| {
        let width = (ui.available_width() - ui.spacing().item_spacing.x) * 0.5;
        let size = egui::vec2(width, ui.spacing().interact_size.y);
        for (salt, add) in [
            ("left", Box::new(left) as Box<dyn FnOnce(&mut Ui)>),
            ("right", Box::new(right)),
        ] {
            ui.push_id(salt, |ui| {
                ui.allocate_ui_with_layout(
                    size,
                    egui::Layout::left_to_right(egui::Align::Center),
                    |ui| {
                        ui.set_min_width(width);
                        add(ui);
                    },
                );
            });
        }
    });
}

/// The part names without what all of them share: `Belt_00_0001_edge` beside
/// `Belt_00_0001` reads "edge" and "main". The full names belong in tooltips.
fn short_names(sources: &[String], targets: &[String]) -> (Vec<String>, Vec<String>) {
    let shared = |names: &[&String]| {
        let split: Vec<Vec<&str>> = names.iter().map(|name| name.split('_').collect()).collect();
        let Some((first, others)) = split.split_first() else {
            return 0;
        };
        let same = |a: &[&str], b: &[&str]| {
            a.iter()
                .zip(b)
                .take_while(|(a, b)| a.eq_ignore_ascii_case(b))
                .count()
        };
        let differ = others
            .iter()
            .any(|other| other.len() != first.len() || same(first, other) < first.len());
        if differ {
            others
                .iter()
                .map(|other| same(first, other))
                .min()
                .unwrap_or(0)
        } else {
            0
        }
    };
    let cut = |names: &[String], count: usize| {
        names
            .iter()
            .map(|name| {
                let rest = name.split('_').skip(count).collect::<Vec<_>>().join("_");
                if rest.is_empty() { tr("main") } else { rest }
            })
            .collect::<Vec<_>>()
    };
    let all = shared(&sources.iter().chain(targets).collect::<Vec<_>>());
    if all > 0 {
        return (cut(sources, all), cut(targets, all));
    }
    let count = shared(&targets.iter().collect::<Vec<_>>());
    let start: Vec<&str> = targets.first().map_or("", |name| name).split('_').collect();
    let imported = sources
        .iter()
        .map(|name| {
            // One part of the item under its old name, beside parts of the user's own.
            let old = count > 0
                && name.split('_').count() >= count
                && name
                    .split('_')
                    .zip(&start[..count])
                    .all(|(a, b)| a.eq_ignore_ascii_case(b));
            cut(std::slice::from_ref(name), if old { count } else { 0 }).remove(0)
        })
        .collect::<Vec<_>>();
    let own = shared(&sources.iter().collect::<Vec<_>>());
    let imported = if own > 0 { cut(sources, own) } else { imported };
    (imported, cut(targets, count))
}

/// What the imported parts do with the game parts they are mapped to.
#[derive(Clone, Copy, Default, PartialEq, Eq)]
pub(super) enum ImportMode {
    /// Take their place.
    #[default]
    Replace,
    /// Join them, with their material.
    Add,
    /// Become parts of their own, each starting as a copy of its game part.
    NewPart,
}

/// Which game part each imported part replaces, kept between frames and retries.
pub(super) struct Mapping {
    id: Id,
    pub(super) choices: Vec<String>,
    /// The short names of the imported parts.
    pub(super) names: Vec<String>,
    target_names: Vec<String>,
    swap: bool,
    /// The user's own choice; until then a returned cloth part keeps its cloth.
    cloth: Option<bool>,
    cloth_required: bool,
    /// The moving cloth part each imported part is an edited copy of, or empty.
    returned_cloth: Vec<String>,
    /// Unless they replace their game parts, any number may share one.
    pub(super) mode: ImportMode,
}

impl Mapping {
    pub(super) fn load(
        ui: &Ui,
        mapping_id: &str,
        sources: &[Value],
        targets: &[Value],
        cloth_required: bool,
    ) -> Self {
        let id = Id::new(("replacement_targets", mapping_id));
        let name = |row: &Value| {
            row["name"]
                .as_str()
                .map(str::to_owned)
                .unwrap_or_else(|| tr("Part"))
        };
        let (names, target_names) = short_names(
            &sources.iter().map(name).collect::<Vec<_>>(),
            &targets.iter().map(name).collect::<Vec<_>>(),
        );
        ui.ctx().data_mut(|data| Self {
            id,
            choices: data
                .get_temp::<Vec<String>>(id)
                .filter(|rows| rows.len() == sources.len())
                .unwrap_or_else(|| {
                    sources
                        .iter()
                        .map(|source| source["target"].as_str().unwrap_or("").to_owned())
                        .collect()
                }),
            names,
            target_names,
            swap: data
                .get_temp::<bool>(id.with("swap"))
                .unwrap_or(sources.len() <= targets.len()),
            cloth: data.get_temp::<bool>(id.with("cloth")),
            cloth_required,
            returned_cloth: sources
                .iter()
                .map(|source| source["cloth_target"].as_str().unwrap_or("").to_owned())
                .collect(),
            mode: ImportMode::Replace,
        })
    }

    fn covers_cloth(&self, targets: &[Value]) -> bool {
        targets.iter().any(|target| {
            target["cloth"] == true && self.choices.iter().any(|choice| target["id"] == *choice)
        })
    }

    /// A game part with cloth is replaced, and its bindings can be kept or not.
    pub(super) fn asks_about_cloth(&self, targets: &[Value]) -> bool {
        self.mode == ImportMode::Replace && !self.cloth_required && self.covers_cloth(targets)
    }

    pub(super) fn transfers_cloth(&self, targets: &[Value]) -> bool {
        self.covers_cloth(targets) && self.keeps_cloth(targets)
    }

    /// A model of the user's own would be pulled towards the original's cloth guides, so
    /// only parts that were exported, edited and brought back start with their cloth kept.
    fn keeps_cloth(&self, targets: &[Value]) -> bool {
        self.cloth_required
            || self.cloth.unwrap_or_else(|| {
                self.mode == ImportMode::Replace
                    && self
                        .returned_cloth
                        .iter()
                        .zip(&self.choices)
                        .all(|(returned, choice)| {
                            returned == choice
                                || !targets.iter().any(|target| {
                                    target["cloth"] == true && target["id"] == *choice
                                })
                        })
            })
    }

    pub(super) fn draw(&mut self, ui: &mut Ui, sources: &[Value], targets: &[Value]) {
        let replaces = self.mode == ImportMode::Replace;
        for (index, source) in sources.iter().enumerate() {
            let mut choice = self.choices[index].clone();
            let full = source["name"].as_str().unwrap_or(&self.names[index]);
            columns(
                ui,
                |ui| {
                    let short = fit_name(ui, &self.names[index], ui.available_width());
                    ui.add(egui::Label::new(short).truncate())
                        .on_hover_text(format!("{}\n{full}", tr("Imported part")));
                },
                |ui| {
                    let chosen = targets.iter().position(|row| row["id"] == choice);
                    let text = chosen.map_or_else(
                        || tr("Choose target…"),
                        |at| target_label(&targets[at], &self.target_names[at]),
                    );
                    // The arrow and the padding take the rest of the box.
                    let short = fit_name(
                        ui,
                        &text,
                        ui.available_width()
                            - ui.spacing().icon_width
                            - ui.spacing().item_spacing.x
                            - ui.spacing().button_padding.x * 2.0,
                    );
                    let response = crate::look::DropDown::new(self.id.with(index))
                        .selected_text(short)
                        .width(ui.available_width())
                        .truncate()
                        .show_ui(ui, |ui| {
                            for (target, name) in targets.iter().zip(&self.target_names) {
                                ui.selectable_value(
                                    &mut choice,
                                    target["id"].as_str().unwrap_or("").to_owned(),
                                    target_label(target, name),
                                )
                                .on_hover_text(target["name"].as_str().unwrap_or(name));
                            }
                        })
                        .response;
                    let about = tr(match self.mode {
                        ImportMode::Replace => "Replaces game part",
                        ImportMode::Add => "Joins game part",
                        ImportMode::NewPart => "Starts as a copy of",
                    });
                    response.on_hover_text(
                        match chosen.and_then(|at| targets[at]["name"].as_str()) {
                            Some(full) => format!("{about}\n{full}"),
                            None => about,
                        },
                    );
                },
            );
            if choice != self.choices[index] {
                assign(&mut self.choices, index, choice, self.swap && replaces);
            }
        }
        if replaces && sources.len() > 1 && targets.len() > 1 {
            crate::look::checkbox(ui, &mut self.swap, tr("Swap assigned targets"))
                .on_hover_text(tr(
                    "Turn off to map multiple imported parts to the same game part.",
                ));
        }
        if self.mode != ImportMode::Add && self.covers_cloth(targets) {
            let mut transfer = self.keeps_cloth(targets);
            let answer = ui
                .add_enabled(
                    !self.cloth_required,
                    crate::look::tick(&mut transfer, tr("Transfer original cloth bindings")),
                )
                .on_hover_text(tr(
                    "Uses the original cloth surface at each LOD. Incompatible geometry will stop Apply.",
                ));
            if answer.changed() {
                self.cloth = Some(transfer);
            }
            if !transfer && replaces {
                ui.small(tr(
                    "The replaced Parts become plain skeletal mesh until you bind cloth again under Cloth.",
                ));
            }
        }
    }

    pub(super) fn store(&self, ui: &Ui) {
        ui.ctx().data_mut(|data| {
            data.insert_temp(self.id, self.choices.clone());
            data.insert_temp(self.id.with("swap"), self.swap);
            if let Some(cloth) = self.cloth {
                data.insert_temp(self.id.with("cloth"), cloth);
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn replacement_mapping_handles_empty_and_shared_targets() {
        let mut rows = ["a", "b", "", "c", "c"].map(String::from);
        assign(&mut rows, 2, "a".into(), true);
        assert_eq!(rows, ["", "b", "a", "c", "c"]);
        assign(&mut rows, 0, "d".into(), true);
        assert_eq!(rows, ["d", "b", "a", "c", "c"]);
        assign(&mut rows, 1, "c".into(), true);
        assert_eq!(rows, ["d", "c", "a", "c", "c"]);
    }

    #[test]
    fn short_names_drop_only_what_all_parts_share() {
        let names = |rows: &[&str]| rows.iter().map(|&row| row.to_owned()).collect::<Vec<_>>();
        let belt = names(&["CD_LB_Belt_0001_edge", "CD_LB_Belt_0001"]);
        assert_eq!(
            short_names(&belt, &belt[..1]),
            (names(&["edge", "main"]), names(&["edge"]))
        );
        // Names of the user's own keep their words; the game's are cut on their own.
        let own = names(&["Skirt", "Armour"]);
        assert_eq!(
            short_names(&own, &belt),
            (own.clone(), names(&["edge", "main"]))
        );
        let mixed = names(&["Buckle", "CD_LB_Belt_0001"]);
        assert_eq!(short_names(&mixed, &belt).0, names(&["Buckle", "main"]));
        let one = names(&["CD_LB_Belt_0001"]);
        assert_eq!(short_names(&one, &one), (one.clone(), one.clone()));
    }
}
