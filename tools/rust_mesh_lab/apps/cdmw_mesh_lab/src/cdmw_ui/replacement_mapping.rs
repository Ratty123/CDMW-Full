//! Edit all rows together so choosing an occupied slot can swap both ends.

use crate::localization::tr;
use egui::{ComboBox, Id, Ui};
use serde_json::Value;

fn target_label(target: &Value) -> String {
    let name = target["name"]
        .as_str()
        .map(str::to_owned)
        .unwrap_or_else(|| tr("Part"));
    if target["cloth"] == true {
        format!("[{}] {name}", tr("Cloth"))
    } else {
        name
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

pub(super) fn draw(
    ui: &mut Ui,
    mapping_id: &str,
    sources: &[Value],
    targets: &[Value],
    cloth_required: bool,
) -> (Vec<String>, bool) {
    let id = Id::new(("replacement_targets", mapping_id));
    let mut choices = ui
        .ctx()
        .data_mut(|data| data.get_temp::<Vec<String>>(id))
        .filter(|rows| rows.len() == sources.len())
        .unwrap_or_else(|| {
            sources
                .iter()
                .map(|source| source["target"].as_str().unwrap_or("").to_owned())
                .collect()
        });
    let mut swap = false;
    if sources.len() > 1 && targets.len() > 1 {
        let swap_id = id.with("swap");
        swap = ui
            .ctx()
            .data_mut(|data| data.get_temp::<bool>(swap_id))
            .unwrap_or(sources.len() <= targets.len());
        ui.checkbox(&mut swap, tr("Swap assigned targets"))
            .on_hover_text(tr(
                "Turn off to map multiple imported parts to the same game part.",
            ));
        ui.ctx().data_mut(|data| data.insert_temp(swap_id, swap));
    }
    columns(
        ui,
        |ui| {
            ui.label(tr("Imported part"));
        },
        |ui| {
            ui.label(tr("Replaces game part"));
        },
    );
    for (index, source) in sources.iter().enumerate() {
        let mut choice = choices[index].clone();
        let name = source["name"]
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| tr("Part"));
        columns(
            ui,
            |ui| {
                let short = fit_name(ui, &name, ui.available_width());
                ui.add(egui::Label::new(short).truncate())
                    .on_hover_text(&name);
            },
            |ui| {
                let text = targets
                    .iter()
                    .find(|row| row["id"] == choice)
                    .map(target_label)
                    .unwrap_or_else(|| tr("Choose target…"));
                // The arrow and the padding take the rest of the box.
                let short = fit_name(
                    ui,
                    &text,
                    ui.available_width()
                        - ui.spacing().icon_width
                        - ui.spacing().item_spacing.x
                        - ui.spacing().button_padding.x * 2.0,
                );
                ComboBox::from_id_salt(id.with(index))
                    .selected_text(short)
                    .width(ui.available_width())
                    .truncate()
                    .show_ui(ui, |ui| {
                        for target in targets {
                            ui.selectable_value(
                                &mut choice,
                                target["id"].as_str().unwrap_or("").to_owned(),
                                target_label(target),
                            );
                        }
                    })
                    .response
                    .on_hover_text(&text);
            },
        );
        if choice != choices[index] {
            assign(&mut choices, index, choice, swap);
        }
    }
    ui.ctx()
        .data_mut(|data| data.insert_temp(id, choices.clone()));

    let mut transfer = false;
    if targets.iter().any(|target| {
        target["cloth"] == true && choices.iter().any(|choice| target["id"] == *choice)
    }) {
        let cloth_id = id.with("cloth");
        transfer = cloth_required
            || ui
                .ctx()
                .data_mut(|data| data.get_temp(cloth_id))
                .unwrap_or(false);
        ui.add_enabled(
            !cloth_required,
            egui::Checkbox::new(&mut transfer, tr("Transfer original cloth bindings")),
        )
        .on_hover_text(tr(
            "Uses the original cloth surface at each LOD. Incompatible geometry will stop Apply.",
        ));
        ui.ctx()
            .data_mut(|data| data.insert_temp(cloth_id, transfer));
    }
    (choices, transfer)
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
}
