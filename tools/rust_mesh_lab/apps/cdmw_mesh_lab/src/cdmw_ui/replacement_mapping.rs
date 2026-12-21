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
    ui.horizontal(|ui| {
        let name_width = (ui.available_width() - ui.spacing().item_spacing.x) * 0.5;
        ui.add_sized(
            [name_width, ui.spacing().interact_size.y],
            egui::Label::new(tr("Imported part")).truncate(),
        );
        ui.label(tr("Replaces game part"));
    });
    for (index, source) in sources.iter().enumerate() {
        let mut choice = choices[index].clone();
        ui.horizontal(|ui| {
            let name = source["name"]
                .as_str()
                .map(str::to_owned)
                .unwrap_or_else(|| tr("Part"));
            let name_width = (ui.available_width() - ui.spacing().item_spacing.x) * 0.5;
            ui.add_sized(
                [name_width, ui.spacing().interact_size.y],
                egui::Label::new(&name).truncate(),
            )
            .on_hover_text(&name);
            let text = targets
                .iter()
                .find(|row| row["id"] == choice)
                .map(target_label)
                .unwrap_or_else(|| tr("Choose target…"));
            ComboBox::from_id_salt(id.with(index))
                .selected_text(&text)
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
        });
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
