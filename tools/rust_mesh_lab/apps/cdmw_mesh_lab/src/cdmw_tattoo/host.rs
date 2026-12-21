//! Tattoos used by name from CDMW (`editor_control` "tattoo"): the same steps the panel
//! has, with file paths and places given as values instead of choosers and clicks.
use super::*;
use crate::cdmw_host_controls::{ControlOutcome, control_action, control_bool, control_number};

const ACTIONS: [&str; 17] = [
    "state",
    "start",
    "end",
    "add_design",
    "remove_design",
    "place",
    "update",
    "remove",
    "remove_all",
    "undo",
    "redo",
    "base_sheet",
    "keep_colours",
    "open_project",
    "save_project",
    "save_sheet",
    "sheet",
];

fn text<'a>(arguments: &'a Value, key: &str) -> Result<&'a str, String> {
    arguments
        .get(key)
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .ok_or_else(|| format!("this action needs {key}"))
}

fn id(arguments: &Value, key: &str) -> Result<u64, String> {
    arguments
        .get(key)
        .and_then(Value::as_u64)
        .ok_or_else(|| format!("this action needs {key}, a whole number from the state"))
}

fn numbers<const N: usize>(arguments: &Value, key: &str) -> Result<Option<[f32; N]>, String> {
    let Some(value) = arguments.get(key).filter(|value| !value.is_null()) else {
        return Ok(None);
    };
    value
        .as_array()
        .filter(|items| items.len() == N)
        .and_then(|items| {
            let mut out = [0.0_f32; N];
            for (slot, item) in out.iter_mut().zip(items) {
                *slot = item.as_f64()? as f32;
                if !slot.is_finite() {
                    return None;
                }
            }
            Some(out)
        })
        .map(Some)
        .ok_or_else(|| format!("{key} must list {N} numbers"))
}

impl LabApplication {
    pub(crate) fn tattoo_host_control(&mut self, arguments: &Value) -> ControlOutcome {
        let mut extra = None;
        let result = self
            .tattoo_host_action(control_action(arguments), arguments)
            .map(|value| extra = value);
        let mut state = self.tattoo_host_state();
        if let (Some(extra), Some(state)) = (extra, state.as_object_mut()) {
            state.insert("sheet".to_owned(), extra);
        }
        match result {
            Ok(()) => ControlOutcome::done(state),
            Err(message) => ControlOutcome::refused(message, state),
        }
    }

    fn tattoo_host_action(&mut self, action: &str, a: &Value) -> Result<Option<Value>, String> {
        if !ACTIONS.contains(&action) {
            return Err(format!(
                "Tattoos has no action {action}; its actions are {}.",
                ACTIONS.join(", ")
            ));
        }
        if action == "state" {
            return Ok(None);
        }
        if action != "end" && !self.cdmw_tattoo.is_on() {
            self.start_cdmw_tattoos()?;
        }
        if self.cdmw_tattoo.gesture_active() {
            return Err("Wait for the active Mesh Editor stroke to finish.".to_owned());
        }
        match action {
            // The panel shows itself for whoever asked for the tool from CDMW.
            "start" => self.cdmw_tattoo.show_panel = true,
            "end" => self.end_cdmw_tattoos(),
            "add_design" => {
                let paper = control_bool(a, "white_is_clear")?;
                self.add_tattoo_design(Path::new(text(a, "path")?), paper)?;
            }
            "remove_design" => {
                let design = id(a, "design_id")?;
                if self.cdmw_tattoo.design(design).is_none() {
                    return Err(format!("There is no design {design}."));
                }
                self.cdmw_tattoo.remove_design(design);
            }
            "place" => {
                let design = id(a, "design_id")?;
                let hit = self
                    .tattoo_host_place(a)?
                    .ok_or("place needs point ([x, y, z] in the mesh's units) or view ([across, down] from 0 to 1 in the 3D view).")?;
                let placed = self.place_tattoo(Some(design), hit)?;
                if let Err(message) = self.update_tattoo(placed, a, false) {
                    self.cdmw_tattoo.step_history(false);
                    return Err(message);
                }
            }
            "update" => {
                let tattoo = id(a, "tattoo_id")?;
                self.update_tattoo(tattoo, a, true)?;
            }
            "remove" => {
                let tattoo = id(a, "tattoo_id")?;
                if self
                    .cdmw_tattoo
                    .tattoos
                    .iter()
                    .all(|item| item.id != tattoo)
                {
                    return Err(format!("There is no tattoo {tattoo}."));
                }
                self.cdmw_tattoo
                    .change(None, |tattoos| tattoos.retain(|item| item.id != tattoo));
            }
            "remove_all" => self.remove_all_tattoos(),
            "undo" | "redo" => {
                if !self.cdmw_tattoo.step_history(action == "redo") {
                    return Err(format!("There is no tattoo change to {action}."));
                }
            }
            "base_sheet" => {
                if a.get("path").is_some_and(Value::is_null) {
                    self.cdmw_tattoo.base = None;
                    self.cdmw_tattoo.drop_base_maps();
                    self.cdmw_tattoo.touched();
                } else {
                    self.load_tattoo_base(Path::new(text(a, "path")?))?;
                }
            }
            "keep_colours" => {
                self.cdmw_tattoo.keep_colours =
                    control_bool(a, "keep_colours")?.ok_or("keep_colours must be true or false")?;
                self.cdmw_tattoo.touched();
            }
            "open_project" => self.open_tattoo_project(Path::new(text(a, "path")?))?,
            "save_project" => self.save_tattoo_project(Path::new(text(a, "path")?))?,
            "save_sheet" => self.save_tattoo_sheet(Path::new(text(a, "path")?))?,
            _ => return self.write_tattoo_sheet().map(Some),
        }
        Ok(None)
    }

    /// The skin a place names: the point nearest to it, or what is under it in the view.
    fn tattoo_host_place(&self, a: &Value) -> Result<Option<SurfaceHit>, String> {
        if let Some(point) = numbers::<3>(a, "point")? {
            return Ok(self.cdmw_tattoo.nearest_skin(Vec3::from_array(point)));
        }
        let Some([across, down]) = numbers::<2>(a, "view")? else {
            return Ok(None);
        };
        let rectangle = self
            .viewport_rect
            .ok_or("The 3D view has not been laid out yet.")?;
        let point = Vec2::new(
            rectangle.left() + rectangle.width() * across.clamp(0.0, 1.0),
            rectangle.top() + rectangle.height() * down.clamp(0.0, 1.0),
        );
        self.skin_under(rectangle, point)
            .map(Some)
            .ok_or_else(|| "There is no skin at that place in the 3D view.".to_owned())
    }

    fn update_tattoo(&mut self, tattoo: u64, a: &Value, own_step: bool) -> Result<(), String> {
        let index = self
            .cdmw_tattoo
            .tattoos
            .iter()
            .position(|item| item.id == tattoo)
            .ok_or_else(|| format!("There is no tattoo {tattoo}."))?;
        let mut changed = self.cdmw_tattoo.tattoos[index].clone();
        let placement = &mut changed.placement;
        if let Some(width) = control_number(a, "width_cm", MIN_WIDTH * 100.0, MAX_WIDTH * 100.0)? {
            placement.width = width / 100.0;
        }
        if own_step && let Some(hit) = self.tattoo_host_place(a)? {
            self.cdmw_tattoo.move_placement(placement, hit);
        }
        if let Some(degrees) = control_number(a, "turn_degrees", -360.0, 360.0)? {
            placement.angle = degrees.to_radians();
        }
        if let Some(strength) = control_number(a, "strength", 0.0, 1.0)? {
            placement.opacity = strength;
        }
        if let Some(reach) = control_number(a, "reach", 0.05, 3.0)? {
            placement.depth = reach;
        }
        if let Some(flip) = control_bool(a, "flip")? {
            placement.flip = flip;
        }
        if let Some(wrap) = control_bool(a, "wrap")? {
            placement.wrap = if wrap {
                let skin = self.cdmw_tattoo.skin.clone();
                Some(
                    skin.and_then(|skin| find_limb(&skin, placement.center, placement.normal))
                        .ok_or("There is no limb to wrap around here.")?,
                )
            } else {
                None
            };
        }
        if control_bool(a, "fit_around")? == Some(true) {
            let limb = placement
                .wrap
                .ok_or("fit_around needs the tattoo to be wrapped around a limb.")?;
            placement.width = limb.once_around().clamp(MIN_WIDTH, MAX_WIDTH);
        }
        if let Some(mirror) = control_bool(a, "mirror")? {
            changed.mirror = mirror;
        }
        if let Some(visible) = control_bool(a, "visible")? {
            changed.visible = visible;
        }
        // The settings a new tattoo gets belong to its Place step.
        let steps = self.cdmw_tattoo.undo.len();
        self.cdmw_tattoo
            .change(None, |tattoos| tattoos[index] = changed);
        if !own_step {
            self.cdmw_tattoo.undo.truncate(steps);
        }
        self.cdmw_tattoo.selected = Some(tattoo);
        Ok(())
    }

    fn tattoo_host_state(&mut self) -> Value {
        let available = self.cdmw_tattoos_available();
        let view = &self.cdmw_tattoo;
        let bounds = view.skin.as_ref().map(|skin| {
            let mut low = Vec3::splat(f32::INFINITY);
            let mut high = Vec3::splat(f32::NEG_INFINITY);
            for position in skin.iter().flat_map(|part| &part.positions) {
                low = low.min(Vec3::from_array(*position));
                high = high.max(Vec3::from_array(*position));
            }
            json!([low.to_array(), high.to_array()])
        });
        json!({
            "available": available,
            "on": view.is_on(),
            "kind": available.then(|| self.tattoo_kind_name()),
            "designs": view.designs.iter().map(|design| json!({
                "design_id": design.id,
                "name": design.name,
                "width_px": design.image.width,
                "height_px": design.image.height,
                "white_is_clear": design.paper,
            })).collect::<Vec<_>>(),
            "tattoos": view.tattoos.iter().map(|tattoo| json!({
                "tattoo_id": tattoo.id,
                "design_id": tattoo.design,
                "point": tattoo.placement.center.to_array(),
                "width_cm": tattoo.placement.width * 100.0,
                "turn_degrees": tattoo.placement.angle.to_degrees(),
                "strength": tattoo.placement.opacity,
                "reach": tattoo.placement.depth,
                "flip": tattoo.placement.flip,
                "wrap": tattoo.placement.wrap.is_some(),
                "mirror": tattoo.mirror,
                "visible": tattoo.visible,
            })).collect::<Vec<_>>(),
            "base_sheet": view.base.as_ref().map(|base| base.name.clone()),
            "keep_colours": view.keep_colours,
            "undo_count": view.undo.len(),
            "redo_count": view.redo.len(),
            "unsaved": view.revision != view.saved_revision && !view.tattoos.is_empty(),
            "bounds": bounds,
        })
    }
}
