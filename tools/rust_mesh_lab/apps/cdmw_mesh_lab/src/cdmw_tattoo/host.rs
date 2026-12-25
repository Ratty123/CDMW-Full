//! Tattoos used by name from CDMW (`editor_control` "tattoo"): the same steps the panel
//! has, with file paths and places given as values instead of choosers and clicks.
use super::*;
use crate::cdmw_host_controls::{ControlOutcome, control_action, control_bool, control_number};
use crate::cdmw_ui::inspector::{CdmwInspectorTab, open_cdmw_inspector_tab};
use glam::Quat;

const ACTIONS: [&str; 23] = [
    "state",
    "start",
    "end",
    "add_design",
    "update_design",
    "design_picture",
    "remove_design",
    "place",
    "update",
    "duplicate",
    "remove",
    "remove_all",
    "undo",
    "redo",
    "spots",
    "look",
    "show_arms",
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

/// A name the panel can show on one line.
fn short_name(arguments: &Value) -> Result<Option<String>, String> {
    if arguments.get("name").is_none_or(Value::is_null) {
        return Ok(None);
    }
    let name = text(arguments, "name")?;
    if name.chars().count() > 120 || name.chars().any(char::is_control) {
        return Err("name must be one line of at most 120 letters".to_owned());
    }
    Ok(Some(name.to_owned()))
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

/// A number as an AI connection reads it: to a tenth of a millimetre, without the digits a
/// 32-bit value picks up on its way.
fn short(value: f32) -> f64 {
    (f64::from(value) * 1e4).round() / 1e4
}

fn short3(value: Vec3) -> [f64; 3] {
    value.to_array().map(short)
}

/// Where the top points on skin that lies level, read from in front of the body.
fn level_up(normal: Vec3) -> Vec3 {
    Vec3::Z * if normal.y < 0.0 { -1.0 } else { 1.0 }
}

/// Up along the skin, as a design placed there stands.
fn upright(normal: Vec3) -> Vec3 {
    let up = level_or_up(normal, level_up(normal));
    (up - normal * up.dot(normal)).normalize_or(normal.any_orthonormal_vector())
}

fn placed_at(placement: &Placement) -> SurfaceHit {
    SurfaceHit {
        position: placement.center,
        normal: placement.normal,
        distance: 0.0,
    }
}

impl TattooView {
    /// Give a design another picture. What was placed with it stays where it is.
    fn replace_design(&mut self, id: u64, png: Vec<u8>, paper: Option<bool>) -> Result<(), String> {
        let design = self
            .designs
            .iter_mut()
            .find(|design| design.id == id)
            .ok_or_else(|| format!("There is no design {id}."))?;
        *design = TattooDesign::new(id, design.name.clone(), png, paper)?;
        self.touched();
        Ok(())
    }
}

impl LabApplication {
    pub(crate) fn tattoo_host_control(&mut self, arguments: &Value) -> ControlOutcome {
        let mut extra = None;
        let result = self
            .tattoo_host_action(control_action(arguments), arguments)
            .map(|value| extra = value);
        let mut state = self.tattoo_host_state();
        if let (Some(extra), Some(state)) = (extra, state.as_object_mut()) {
            let key = match control_action(arguments) {
                "design_picture" => "picture",
                "sheet" => "sheet",
                action => action,
            };
            state.insert(key.to_owned(), extra);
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
            // Looking never changes which tool is on.
            if matches!(action, "spots" | "look" | "design_picture") {
                return Err("Tattoos is off. Its start action turns it on.".to_owned());
            }
            self.start_cdmw_tattoos()?;
        }
        if self.cdmw_tattoo.gesture_active() {
            return Err("Wait for the active Mesh Editor stroke to finish.".to_owned());
        }
        match action {
            "start" => open_cdmw_inspector_tab(&self.egui_context, CdmwInspectorTab::Tattoos),
            "end" => self.end_cdmw_tattoos(),
            "add_design" => {
                let paper = control_bool(a, "white_is_clear")?;
                let name = short_name(a)?;
                self.add_tattoo_design(Path::new(text(a, "path")?), name, paper)?;
            }
            "update_design" => {
                let id = id(a, "design_id")?;
                let paper = control_bool(a, "white_is_clear")?;
                let name = short_name(a)?;
                if self.cdmw_tattoo.design(id).is_none() {
                    return Err(format!("There is no design {id}."));
                }
                if a.get("path").is_some_and(|path| !path.is_null()) {
                    let png = read_picture(Path::new(text(a, "path")?))?;
                    self.cdmw_tattoo.replace_design(id, png, paper)?;
                } else if let Some(paper) = paper {
                    self.cdmw_tattoo.set_paper(id, paper);
                }
                if let Some(name) = name
                    && let Some(design) = self.cdmw_tattoo.designs.iter_mut().find(|d| d.id == id)
                {
                    design.name = name;
                    self.cdmw_tattoo.revision += 1;
                }
            }
            "design_picture" => {
                return self.write_tattoo_design(id(a, "design_id")?).map(Some);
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
                if self.cdmw_tattoo.design(design).is_none() {
                    return Err(format!("There is no design {design}."));
                }
                let hit = self
                    .tattoo_host_place(a, None)?
                    .ok_or("place needs spot (a name from spots), point ([x, y, z] in the mesh's units) or view ([across, down] from 0 to 1 in the 3D view).")?;
                let level_up = self.new_place_up(a, hit).unwrap_or(Vec3::Y);
                let placed = self.place_tattoo(Some(design), hit, level_up)?;
                if let Err(message) = self.update_tattoo(placed, a, false) {
                    self.cdmw_tattoo.step_history(false);
                    return Err(message);
                }
            }
            "update" => {
                let tattoo = id(a, "tattoo_id")?;
                self.update_tattoo(tattoo, a, true)?;
            }
            "duplicate" => {
                let tattoo = id(a, "tattoo_id")?;
                let index = self.tattoo_index(tattoo)?;
                let mut placement = self.cdmw_tattoo.tattoos[index].placement.clone();
                let hit = self.tattoo_host_place(a, Some(placed_at(&placement)))?;
                let copy = self.duplicate_tattoo(index)?;
                if let Some(hit) = hit {
                    self.move_to_place(a, &mut placement, hit);
                    if let Some(made) = self.cdmw_tattoo.tattoos.last_mut() {
                        made.placement = placement;
                    }
                }
                if let Err(message) = self.update_tattoo(copy, a, false) {
                    self.cdmw_tattoo.step_history(false);
                    return Err(message);
                }
            }
            "remove" => {
                let tattoo = id(a, "tattoo_id")?;
                self.tattoo_index(tattoo)?;
                self.cdmw_tattoo
                    .change(None, |tattoos| tattoos.retain(|item| item.id != tattoo));
            }
            "remove_all" => self.remove_all_tattoos(),
            "undo" | "redo" => {
                if !self.cdmw_tattoo.step_history(action == "redo") {
                    return Err(format!("There is no tattoo change to {action}."));
                }
            }
            "spots" => {
                let spots = self.cdmw_tattoo.spots();
                return Ok(Some(json!(
                    spots
                        .iter()
                        .filter_map(|(name, _)| {
                            let hit = self.cdmw_tattoo.spot(name)?;
                            Some(json!({
                                "spot": name,
                                "point": short3(hit.position),
                                "normal": short3(hit.normal),
                            }))
                        })
                        .collect::<Vec<_>>()
                )));
            }
            "look" => return self.look_at_tattoos(a).map(Some),
            "show_arms" => {
                let shown = control_bool(a, "visible")?.ok_or("visible must be true or false")?;
                self.show_tattoo_arms(shown)?;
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

    /// Which way is up for a design put on a new place, or `None` when no new place is given.
    fn new_place_up(&self, a: &Value, hit: SurfaceHit) -> Option<Vec3> {
        let given = |key: &str| a.get(key).is_some_and(|value| !value.is_null());
        if given("view") {
            Some(self.camera.up())
        } else if given("spot") || given("point") {
            // However the view is turned: as read from in front of the body.
            Some(level_up(hit.normal))
        } else {
            None
        }
    }

    /// Put a tattoo somewhere else. At a new place it stands as one placed there does; slid
    /// over the skin it keeps the way it lies.
    fn move_to_place(&self, a: &Value, placement: &mut Placement, hit: SurfaceHit) {
        self.cdmw_tattoo.move_placement(placement, hit);
        if let Some(up) = self.new_place_up(a, hit) {
            placement.up = level_or_up(placement.normal, up);
        }
    }

    /// The skin a place names, moved over it by `move_cm` when that is given. `now` is where
    /// the tattoo lies already, for a move without a new place.
    fn tattoo_host_place(
        &self,
        a: &Value,
        now: Option<SurfaceHit>,
    ) -> Result<Option<SurfaceHit>, String> {
        let named = self.tattoo_host_named_place(a)?;
        let Some([right, up]) = numbers::<2>(a, "move_cm")? else {
            return Ok(named);
        };
        let from = named
            .or(now)
            .ok_or("move_cm needs a place to start from.")?;
        let skin_up = upright(from.normal);
        let across = from.normal.cross(skin_up) * right + skin_up * up;
        // In short steps, so it follows the skin around a limb.
        let steps = (across.length() / 1.5).ceil().clamp(1.0, 200.0);
        let mut at = from;
        for _ in 0..steps as usize {
            let skin_up = upright(at.normal);
            let step = (at.normal.cross(skin_up) * right + skin_up * up) / (steps * 100.0);
            at = self
                .cdmw_tattoo
                .nearest_skin(at.position + step)
                .ok_or("There is no skin at that place.")?;
        }
        Ok(Some(at))
    }

    /// The spot of that name, the skin nearest to a point, or what is under a place in the view.
    fn tattoo_host_named_place(&self, a: &Value) -> Result<Option<SurfaceHit>, String> {
        if a.get("spot").is_some_and(|spot| !spot.is_null()) {
            let name = text(a, "spot")?;
            return self.cdmw_tattoo.spot(name).map(Some).ok_or_else(|| {
                let names = self.cdmw_tattoo.spots().iter().map(|(spot, _)| *spot);
                format!(
                    "This {} has no spot {name}; its spots are {}.",
                    self.tattoo_kind_name(),
                    names.collect::<Vec<_>>().join(", ")
                )
            });
        }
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

    /// Point the camera at a tattoo, a place or the whole character, and draw what is still
    /// waiting, so the next picture of the view shows it.
    fn look_at_tattoos(&mut self, a: &Value) -> Result<Value, String> {
        let rectangle = self
            .viewport_rect
            .ok_or("The 3D view has not been laid out yet.")?;
        let around = control_number(a, "around_degrees", -180.0, 180.0)?.unwrap_or(0.0);
        let other_side = control_bool(a, "other_side")?.unwrap_or(false);
        let given_size = control_number(a, "size_cm", 2.0, 300.0)?;
        let (mut target, mut toward, mut size);
        if a.get("whole").is_some_and(|whole| !whole.is_null()) {
            // The character faces -Z, and its left is +X.
            toward = match text(a, "whole")? {
                "front" => Vec3::NEG_Z,
                "back" => Vec3::Z,
                "left" => Vec3::X,
                "right" => Vec3::NEG_X,
                _ => return Err("whole must be front, back, left or right".to_owned()),
            };
            let mesh = self.mesh.take().ok_or("No body is open.")?;
            self.camera.frame_all_in_viewport(&mesh, rectangle);
            self.mesh = Some(mesh);
            target = self.camera.target();
            size = None;
            toward = Quat::from_rotation_y(around.to_radians()) * toward;
        } else {
            let (hit, axis, fit) = if a.get("tattoo_id").is_some_and(|id| !id.is_null()) {
                let tattoo = &self.cdmw_tattoo.tattoos[self.tattoo_index(id(a, "tattoo_id")?)?];
                let placement = &tattoo.placement;
                let design = self.cdmw_tattoo.design(tattoo.design);
                let height = design.map_or(0.0, |design| design.image.height_for(placement.width));
                let mut hit = placed_at(placement);
                let mut width = placement.width;
                if let Some(limb) = placement.wrap {
                    hit.position =
                        limb.point + limb.axis * (placement.center - limb.point).dot(limb.axis);
                    width = width.min(limb.radius * 2.0);
                }
                let axis = placement.wrap.map(|limb| limb.axis);
                // Its corners too, when it lies turned.
                (hit, axis, width.hypot(height) * 100.0 * 1.2)
            } else {
                let hit = self
                    .tattoo_host_place(a, None)?
                    .ok_or("look needs tattoo_id, spot, point, view or whole.")?;
                let face = self.cdmw_tattoo.kind() == Some(TattooKind::Face);
                (hit, None, if face { 12.0 } else { 35.0 })
            };
            target = hit.position;
            let axis = axis.unwrap_or_else(|| upright(hit.normal));
            toward = Quat::from_axis_angle(axis, around.to_radians()) * hit.normal;
            size = Some(fit.max(6.0));
        }
        if other_side {
            target.x = -target.x;
            toward.x = -toward.x;
        }
        if !self.camera.set_semantic_view(-toward, upright(toward)) {
            return Err("The camera cannot look there.".to_owned());
        }
        size = given_size.or(size);
        let (yaw, pitch, _, _) = self.camera.orbit_state();
        let roll = self.camera.roll();
        self.camera
            .set_orbit_state_with_roll(yaw, pitch, roll, Some(target), None);
        if let Some(size) = size {
            let narrow = (rectangle.width() / rectangle.height().max(1.0)).clamp(0.1, 1.0);
            let half_view = (self.camera.vertical_field_of_view() * 0.5).tan() * narrow;
            // From the skin itself: a limb's middle lies behind it.
            self.camera.set_distance(size / 200.0 / half_view + 0.03);
        }
        self.show_ink();
        self.finish_tattoo_preview();
        let (_, _, target, distance) = self.camera.orbit_state();
        Ok(json!({
            "target": short3(target),
            "eye": short3(self.camera.eye()),
            "distance": short(distance),
            "view_mode": crate::view_modes::shared_id(self.view_mode, false),
        }))
    }

    /// Write one design's ink as a picture into the session folder, to look at it.
    fn write_tattoo_design(&mut self, id: u64) -> Result<Value, String> {
        let design = self
            .cdmw_tattoo
            .design(id)
            .ok_or_else(|| format!("There is no design {id}."))?;
        let (width, height) = (design.image.width, design.image.height);
        let png = encode_png_rgba8(width, height, &design.image.rgba8())?;
        let folder = self
            .tattoo_folder()
            .ok_or("This editor has no CDMW session to write the design into.")?;
        let name = format!("design-{}.png", id % 1_000_000);
        fs::write(folder.join(&name), png).map_err(|error| error.to_string())?;
        Ok(json!({"file": format!("{TATTOO_DIR}/{name}"), "width": width, "height": height}))
    }

    fn tattoo_index(&self, tattoo: u64) -> Result<usize, String> {
        self.cdmw_tattoo
            .tattoos
            .iter()
            .position(|item| item.id == tattoo)
            .ok_or_else(|| format!("There is no tattoo {tattoo}."))
    }

    fn update_tattoo(&mut self, tattoo: u64, a: &Value, own_step: bool) -> Result<(), String> {
        let index = self.tattoo_index(tattoo)?;
        let last = self.cdmw_tattoo.tattoos.len() - 1;
        let layer = match a.get("layer").and_then(Value::as_str) {
            None => index,
            Some("front") => last,
            Some("forward") => (index + 1).min(last),
            Some("backward") => index.saturating_sub(1),
            Some("back") => 0,
            Some(_) => return Err("layer must be front, forward, backward or back".to_owned()),
        };
        let mut changed = self.cdmw_tattoo.tattoos[index].clone();
        let placement = &mut changed.placement;
        if let Some(width) = control_number(a, "width_cm", MIN_WIDTH * 100.0, MAX_WIDTH * 100.0)? {
            placement.width = width / 100.0;
        }
        if own_step && let Some(hit) = self.tattoo_host_place(a, Some(placed_at(placement)))? {
            self.move_to_place(a, placement, hit);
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
        if let Some(stay) = control_bool(a, "stay_on_part")? {
            placement.stay_on_part = stay;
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
        if own_step && a.get("design_id").is_some_and(|value| !value.is_null()) {
            let design = id(a, "design_id")?;
            if self.cdmw_tattoo.design(design).is_none() {
                return Err(format!("There is no design {design}."));
            }
            changed.design = design;
        }
        // The settings a new tattoo gets belong to its Place step.
        let steps = self.cdmw_tattoo.undo.len();
        self.cdmw_tattoo.change(None, |tattoos| {
            tattoos.remove(index);
            tattoos.insert(layer, changed);
        });
        if !own_step {
            self.cdmw_tattoo.undo.truncate(steps);
        }
        self.cdmw_tattoo.selected = Some(tattoo);
        Ok(())
    }

    fn tattoo_host_state(&mut self) -> Value {
        let available = self.cdmw_tattoo_layout().is_some();
        let view = &self.cdmw_tattoo;
        let bounds = view.skin.as_ref().map(|skin| {
            let mut low = Vec3::splat(f32::INFINITY);
            let mut high = Vec3::splat(f32::NEG_INFINITY);
            for position in skin.iter().flat_map(|part| &part.positions) {
                low = low.min(Vec3::from_array(*position));
                high = high.max(Vec3::from_array(*position));
            }
            json!([short3(low), short3(high)])
        });
        json!({
            "available": available,
            "on": view.is_on(),
            "kind": available.then(|| self.tattoo_kind_name()),
            "designs": view.listed_designs().map(|design| json!({
                "design_id": design.id,
                "name": design.name,
                "width_px": design.image.width,
                "height_px": design.image.height,
                "white_is_clear": design.paper,
            })).collect::<Vec<_>>(),
            "tattoos": view.tattoos.iter().map(|tattoo| json!({
                "tattoo_id": tattoo.id,
                "design_id": tattoo.design,
                "point": short3(tattoo.placement.center),
                "normal": short3(tattoo.placement.normal),
                "width_cm": short(tattoo.placement.width * 100.0),
                "height_cm": view.design(tattoo.design)
                    .map(|design| short(design.image.height_for(tattoo.placement.width) * 100.0)),
                "turn_degrees": short(tattoo.placement.angle.to_degrees()),
                "strength": short(tattoo.placement.opacity),
                "reach": short(tattoo.placement.depth),
                "flip": tattoo.placement.flip,
                "stay_on_part": tattoo.placement.stay_on_part,
                "wrap": tattoo.placement.wrap.is_some(),
                "mirror": tattoo.mirror,
                "visible": tattoo.visible,
            })).collect::<Vec<_>>(),
            "selected_tattoo": view.selected_index().map(|index| view.tattoos[index].id),
            "chosen_design": view.picked,
            "base_sheet": view.base.as_ref().map(|base| base.name.clone()),
            "keep_colours": view.keep_colours,
            "arms_shown": !view.arms_hidden(),
            "undo_count": view.undo.len(),
            "redo_count": view.redo.len(),
            "drawn": !view.preview_dirty && view.settle_at.is_none(),
            "unsaved": view.revision != view.saved_revision && !view.tattoos.is_empty(),
            "bounds": bounds,
        })
    }
}
