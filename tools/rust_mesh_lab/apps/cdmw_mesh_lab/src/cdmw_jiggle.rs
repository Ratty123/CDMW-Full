//! Preview state is deliberately separate from WorkingMesh and the host protocol.
pub(crate) mod native;
pub(crate) mod weapon;
use super::*;
use crate::cdmw_ui::{
    CdmwIcon, CdmwMenuRow, CdmwPanelCard, cdmw_menu_note, cdmw_panel_tools, cdmw_tool_button_row,
    cdmw_tool_row, state_bool, state_str, state_u64,
};
use cdmw_mesh::{Provenance, jiggle};
use std::collections::{BTreeMap, HashMap, HashSet};

const REGION_LOW: [f32; 4] = [0.05, 0.30, 0.85, 0.88];
const REGION_HIGH: [f32; 4] = [1.00, 0.55, 0.05, 0.88];
const REGION_DISABLED: [f32; 4] = [0.32, 0.34, 0.38, 0.88];
const REGION_UNKNOWN: [f32; 4] = [0.55, 0.12, 0.85, 0.88];

const BONE_SETTINGS: [(&str, f32, &str); 8] = [
    (
        "Linear response",
        5000.0,
        "How strongly a displaced bone is pulled back. For example, a higher value makes it catch up faster after an up/down shake.",
    ),
    (
        "Linear damping",
        1.0,
        "Movement speed kept each step. For example, 0.9 keeps 90%, so it settles more slowly than 0.5. Higher values mean less braking.",
    ),
    (
        "Linear speed limit",
        20.0,
        "Maximum movement speed, relative to model size. For example, a low limit makes a displaced bone catch up slowly. It has no effect until that speed is reached.",
    ),
    (
        "Linear offset limit",
        1.0,
        "Maximum distance a bone can lag behind, relative to model size. For example, a smaller limit keeps it closer to the body; zero prevents positional lag.",
    ),
    (
        "Angular response",
        5000.0,
        "How strongly a rotated bone is pulled back. For example, a higher value makes it straighten faster after Turning. Use Turning to see angular settings clearly.",
    ),
    (
        "Angular damping",
        1.0,
        "Rotation speed kept each step. For example, 0.9 keeps more spin than 0.5, so wobbling lasts longer. Higher values mean less braking.",
    ),
    (
        "Angular speed limit",
        500.0,
        "Maximum rotation speed in radians per second. For example, a low limit makes a bone turn back slowly. It has no effect until that speed is reached.",
    ),
    (
        "Angular offset limit (radians)",
        std::f32::consts::PI,
        "Maximum angle a bone can lag behind. For example, 0.1 radians is about 6 degrees, while 0.7 is about 40 degrees. Zero prevents angular lag.",
    ),
];

fn preview_weights(data: &Value, key: &str, limit: usize) -> Result<Vec<f32>> {
    if data["available"].as_bool() != Some(true) {
        bail!("Unverified source vertex ownership.");
    }
    let count = data["vertex_count"]
        .as_u64()
        .filter(|n| *n > 0 && *n <= limit as u64)
        .ok_or_else(|| anyhow::anyhow!("Invalid preview vertex count."))? as usize;
    let values = data[key]
        .as_array()
        .filter(|v| v.len() == count)
        .ok_or_else(|| anyhow::anyhow!("Missing or incomplete jiggle vertex bytes."))?;
    values
        .iter()
        .map(|value| {
            let byte = value
                .as_u64()
                .and_then(|v| u8::try_from(v).ok())
                .ok_or_else(|| anyhow::anyhow!("Invalid jiggle vertex byte."))?;
            Ok(jiggle::WeightDecode::LowNibble.decode(byte))
        })
        .collect()
}

pub(super) struct JiggleView {
    pub show_regions: bool,
    pub region_opacity: f32,
    pub region_colours: Option<Vec<[f32; 4]>>,
    pub selected_only: bool,
    pub use_height: bool,
    pub height: f64,
    pub retained_percent: f64,
    pub region_bone: Option<u32>,
    /// Morph & Refit's jiggle-transfer preview: vertex motion only (no decoded rig).
    pub approximate_only: bool,
    key: Value,
    collision_preview_key: Value,
    weapon_placement_dirty: bool,
    weapon_placement_sent: Option<weapon::Placement>,
    pub preview: Preview,
}

impl Default for JiggleView {
    fn default() -> Self {
        Self {
            show_regions: false,
            region_opacity: 0.60,
            region_colours: None,
            selected_only: true,
            use_height: true,
            height: 0.0,
            retained_percent: 50.0,
            region_bone: None,
            approximate_only: false,
            key: Value::Null,
            collision_preview_key: Value::Null,
            weapon_placement_dirty: false,
            weapon_placement_sent: None,
            preview: Preview::default(),
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Default)]
enum Comparison {
    #[default]
    Current,
    Original,
    Disabled,
}

#[derive(Clone, Copy, PartialEq, Eq, Default)]
enum Solver {
    #[default]
    Decoded,
    Approximate,
    Cloth,
}

/// What the decoded rig offers the cloth preview.
struct ClothInputs {
    available: bool,
    /// For the current mode, guide cloth or spline.
    rotation_available: bool,
    cloth_rotation_available: bool,
    spline_available: bool,
    body_available: bool,
    body_source: String,
    body_reason: String,
    body_shapes: u64,
    weapon_shapes: u64,
}

impl ClothInputs {
    fn shapes_available(&self) -> bool {
        self.body_available || self.weapon_shapes > 0
    }
}

/// What was pressed in the Motion preview card, which acts once the page is drawn.
#[derive(Default)]
struct MotionChoice {
    play: bool,
    reset: bool,
    changed: bool,
    show_shapes_changed: bool,
}

pub(super) struct Preview {
    pub playing: bool,
    pub scene: Option<Scene>,
    pub pending: Option<u64>,
    play_when_ready: bool,
    solver: Solver,
    native_settings: native::Settings,
    pub(super) native_bone_settings: BTreeMap<u32, [f32; 8]>,
    pub(super) cloth_settings: cdmw_mesh::cloth::Settings,
    motion: jiggle::Motion,
    comparison: Comparison,
    settings: jiggle::Settings,
    parts: Vec<u64>,
    feedback: String,
    last_tick: Instant,
    pub manual_drag: Option<(Vec2, Vec3)>,
    keep_centred: bool,
    show_colliders: bool,
    weapon_tool: Option<ViewportTool>,
    weapon_drag: Option<weapon::Drag>,
}

impl Default for Preview {
    fn default() -> Self {
        Self {
            playing: false,
            scene: None,
            pending: None,
            play_when_ready: true,
            solver: Solver::default(),
            native_settings: native::Settings::default(),
            native_bone_settings: BTreeMap::new(),
            cloth_settings: cdmw_mesh::cloth::Settings::default(),
            motion: jiggle::Motion::default(),
            comparison: Comparison::default(),
            settings: jiggle::Settings::default(),
            parts: Vec::new(),
            feedback: String::new(),
            last_tick: Instant::now(),
            manual_drag: None,
            keep_centred: true,
            show_colliders: false,
            weapon_tool: None,
            weapon_drag: None,
        }
    }
}

impl Preview {
    pub fn invalidate(&mut self) {
        self.playing = false;
        self.show_colliders = false;
        self.scene = None;
        self.pending = None;
        self.feedback.clear();
        self.last_tick = Instant::now();
        self.manual_drag = None;
        self.weapon_drag = None;
        if matches!(self.motion, jiggle::Motion::Freehand(_)) {
            self.motion = jiggle::Motion::Freehand(Vec3::ZERO);
        }
    }
}

pub(super) struct Scene {
    rest: DrawSnapshot,
    pub frame: DrawSnapshot,
    pub display: DrawSnapshot,
    weapon_reference: Option<weapon::Reference>,
    simulation: Simulation,
    normal_sums: Vec<Vec3>,
    rest_surface_normals: Vec<Vec3>,
    tick: u64,
    moving: usize,
    motion_scale: f32,
    centred: bool,
}

impl Scene {
    fn refresh_display(&mut self, centred: bool) {
        let Some(reference) = &self.weapon_reference else {
            return;
        };
        // Reference placement can change without a cloth substep. Give every
        // composed frame its own revision so the renderer uploads that change.
        let revision = self.display.draw_revision.wrapping_add(1);
        self.display.clone_from(&self.frame);
        self.display.draw_revision = revision;
        let transform = (if centred {
            glam::Mat4::IDENTITY
        } else {
            self.simulation.motion_transform()
        }) * (reference.placement.transform() * reference.base_inverse).as_mat4();
        let reference = &reference.draw;
        let start = self.display.positions.len() as u32;
        self.display.positions.extend(
            reference
                .positions
                .iter()
                .map(|p| transform.transform_point3(Vec3::from(*p)).to_array()),
        );
        self.display
            .normals
            .extend(reference.normals.iter().map(|n| {
                transform
                    .transform_vector3(Vec3::from(*n))
                    .normalize_or(Vec3::Y)
                    .to_array()
            }));
        self.display.uvs.extend_from_slice(&reference.uvs);
        if !self.display.shader_masks.is_empty() {
            self.display
                .shader_masks
                .extend_from_slice(&reference.shader_masks);
        }
        self.display
            .indices
            .extend(reference.indices.iter().map(|i| i + start));
        self.display
            .triangle_materials
            .extend_from_slice(&reference.triangle_materials);
    }
}

fn motion_scale(rest: &DrawSnapshot) -> f32 {
    let (min, max) = rest.positions.iter().map(|v| Vec3::from(*v)).fold(
        (Vec3::splat(f32::INFINITY), Vec3::splat(f32::NEG_INFINITY)),
        |(min, max), point| (min.min(point), max.max(point)),
    );
    (max - min).max_element().max(1e-6)
}

pub(crate) enum Simulation {
    Approximate(Box<jiggle::Simulation>),
    Decoded(Box<native::Simulation>),
    Cloth(Box<crate::cdmw_cloth::preview::Simulation>),
}

impl std::fmt::Debug for Simulation {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let kind = match self {
            Self::Approximate(_) => "Approximate",
            Self::Decoded(_) => "Decoded",
            Self::Cloth(_) => "Cloth",
        };
        f.debug_struct(kind)
            .field("elapsed", &self.elapsed())
            .finish_non_exhaustive()
    }
}

impl Simulation {
    fn elapsed(&self) -> f64 {
        match self {
            Self::Approximate(s) => s.elapsed,
            Self::Decoded(s) => s.elapsed,
            Self::Cloth(s) => s.elapsed,
        }
    }
    fn advance(
        &mut self,
        seconds: f64,
        motion: jiggle::Motion,
        settings: jiggle::Settings,
        native: native::Settings,
        cloth: cdmw_mesh::cloth::Settings,
        bone_settings: &BTreeMap<u32, [f32; 8]>,
    ) -> Result<()> {
        match self {
            Self::Approximate(s) => s
                .advance(seconds, motion, settings)
                .map_err(anyhow::Error::msg),
            Self::Decoded(s) => {
                if &s.bone_settings != bone_settings {
                    s.bone_settings.clone_from(bone_settings);
                }
                s.advance(seconds, motion, native)
            }
            Self::Cloth(s) => s.advance(seconds, motion, cloth),
        }
    }
    fn copy_positions(&self, output: &mut [[f32; 3]]) {
        match self {
            Self::Approximate(s) => {
                for (out, value) in output.iter_mut().zip(s.positions()) {
                    *out = value;
                }
            }
            Self::Decoded(s) => output.copy_from_slice(&s.positions),
            Self::Cloth(s) => output.copy_from_slice(s.positions()),
        }
    }
    fn rotation(&self, motion: jiggle::Motion) -> Quat {
        match self {
            Self::Approximate(s) => s.rotation(motion),
            Self::Decoded(s) => s.rotation,
            Self::Cloth(s) => s.rotation,
        }
    }

    fn motion_transform(&self) -> glam::Mat4 {
        match self {
            Self::Approximate(s) => s.motion_transform(),
            Self::Decoded(s) => s.motion_transform,
            Self::Cloth(s) => s.motion_transform,
        }
    }
    fn collider_lines(&self, centred: bool) -> Vec<cdmw_render_wgpu::EffectLineVertex> {
        match self {
            Self::Cloth(simulation) => simulation.collider_lines(centred),
            _ => Vec::new(),
        }
    }
}

fn surface_normals(snapshot: &DrawSnapshot, sums: &mut [Vec3]) {
    sums.fill(Vec3::ZERO);
    for face in snapshot.indices.chunks_exact(3) {
        let [a, b, c] = [face[0] as usize, face[1] as usize, face[2] as usize];
        let pa = Vec3::from(snapshot.positions[a]);
        let normal =
            (Vec3::from(snapshot.positions[b]) - pa).cross(Vec3::from(snapshot.positions[c]) - pa);
        for i in [a, b, c] {
            sums[i] += normal;
        }
    }
}

/// The button that loads the volumes of `role`, from a file or from the game.
fn collision_source_choice(
    ui: &mut egui::Ui,
    available: bool,
    role: &'static str,
    actions: &mut Vec<UiAction>,
) {
    let label = match role {
        "weapon" => "Choose weapon PAC…",
        "body" => "Choose body PABV…",
        _ => "Choose head PABV…",
    };
    let response = cdmw_tool_button_row(ui, label, available).on_hover_text(crate::localization::tr(if role == "weapon" {
        "Shows an untextured weapon reference and fits its collision shapes automatically. Placement affects this preview only."
    } else {
        "Choose body/head PABV files or a weapon PAC for this preview. Inputs are not saved to the model or draft."
    }));
    egui::Popup::menu(&response).show(|ui| {
        if ui
            .button(crate::localization::tr("External file…"))
            .clicked()
        {
            actions.push(UiAction::ChooseClothCollisionInput { role });
            ui.close();
        }
        if ui
            .button(crate::localization::tr("Game archives…"))
            .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "cloth_collision_input",
                arguments: json!({"role": role, "source": "archive"}),
                label: "Load collision input",
            });
            ui.close();
        }
    });
}

impl LabApplication {
    pub(super) fn draw_cdmw_jiggle_page(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let jiggle = self.cdmw_state["jiggle"].clone();
        if jiggle["blocked_by"] == "morph_refit" {
            let transfer = &jiggle["refit_transfer"];
            if state_bool(transfer, "available") {
                self.draw_refit_jiggle_transfer_view(ui, transfer);
                return;
            }
            self.cdmw_jiggle.approximate_only = false;
            if self.cdmw_jiggle.preview.scene.is_some()
                || self.cdmw_jiggle.preview.pending.is_some()
            {
                self.publish_mesh_snapshot();
            }
            cdmw_menu_note(ui, Some(CdmwIcon::Info), |ui| {
                ui.label(crate::localization::tr(
                    state_str(&jiggle, "reason").unwrap_or("Blocked by Morph & Refit"),
                ));
                ui.small(crate::localization::tr(
                    state_str(transfer, "reason")
                        .filter(|text| !text.is_empty())
                        .unwrap_or(
                            "Apply Transfer body jiggle in Morph & Refit > Fit to preview it here.",
                        ),
                ));
            });
            return;
        }
        self.cdmw_jiggle.approximate_only = false;
        // The reason is said once, and the sections it closes are grey below it.
        if !state_bool(&jiggle, "available") {
            if self.cdmw_jiggle.preview.scene.is_some()
                || self.cdmw_jiggle.preview.pending.is_some()
            {
                self.publish_mesh_snapshot();
            }
            let reason = crate::localization::tr(
                state_str(&jiggle, "reason").unwrap_or("Jiggle editing is unavailable."),
            );
            let one_piece = super::cdmw_cloth::one_piece_reason(&jiggle);
            cdmw_menu_note(ui, Some(CdmwIcon::Info), |ui| {
                ui.label(&reason);
                if let Some(one_piece) = &one_piece {
                    ui.label(one_piece);
                }
            });
            self.draw_jiggle_regions_toggle(ui);
            for title in ["Jiggle amount", "Motion preview"] {
                CdmwPanelCard::new(title)
                    .refused(Some(reason.clone()))
                    .show(ui, |_| {});
            }
            return;
        }
        // A set keeps Jiggle amount; the motion preview needs one file on its own.
        let one_piece = super::cdmw_cloth::one_piece_reason(&jiggle);
        if let Some(reason) = &one_piece {
            cdmw_menu_note(ui, Some(CdmwIcon::Info), |ui| ui.label(reason));
        }
        self.draw_jiggle_regions_toggle(ui);
        let selected = self.selected_part_indices();
        let parts: Vec<Value> = jiggle["parts"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|part| {
                state_bool(part, "included")
                    && (!self.cdmw_jiggle.selected_only
                        || selected.contains(&(state_u64(part, "index") as u32)))
            })
            .cloned()
            .collect();
        if self.cdmw_jiggle.region_bone.is_some_and(|bone| {
            !jiggle["bone_regions"]
                .as_array()
                .into_iter()
                .flatten()
                .any(|region| region["bone"].as_u64() == Some(u64::from(bone)))
        }) {
            self.cdmw_jiggle.region_bone = None;
        }
        let count = parts.len();
        CdmwPanelCard::new("Jiggle amount")
            .tag((count > 0).then(|| crate::localization::tr(format!("Parts: {count}"))))
            .hint(crate::localization::tr(format!(
                "{count} parts · applies to all {} LODs",
                state_u64(&jiggle, "lod_count")
            )))
            .show(ui, |ui| {
                self.draw_jiggle_amount(ui, actions, &jiggle, &parts)
            });
        if parts.is_empty() || one_piece.is_some() {
            if self.cdmw_jiggle.preview.scene.is_some() {
                self.publish_mesh_snapshot();
            }
            CdmwPanelCard::new("Motion preview")
                .refused(Some(one_piece.unwrap_or_else(|| {
                    crate::localization::tr("Select an included part with editable jiggle data.")
                })))
                .show(ui, |_| {});
            return;
        }
        self.draw_jiggle_preview_controls(ui, &parts);
    }

    /// How much of the source jiggle the parts keep, or one bone's region of them.
    fn draw_jiggle_amount(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        jiggle: &Value,
        parts: &[Value],
    ) {
        crate::look::checkbox(ui, &mut self.cdmw_jiggle.selected_only,
            crate::localization::tr("Selected parts"),
        );
        if parts.is_empty() {
            ui.small(crate::localization::tr(
                "Select an included part with editable jiggle data.",
            ));
            return;
        }
        let ids: Vec<&str> = parts
            .iter()
            .filter_map(|part| part["id"].as_str())
            .collect();
        let regions = jiggle["bone_regions"]
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or(&[]);
        crate::look::DropDown::new("jiggle-contribution-region")
            .width(ui.available_width())
            .truncate()
            .selected_text(self.cdmw_jiggle.region_bone.and_then(|bone| regions.iter().find(|r| r["bone"].as_u64() == Some(u64::from(bone))))
                .and_then(|r| r["name"].as_str()).map(str::to_owned)
                .unwrap_or_else(|| crate::localization::tr("Whole selected parts")))
            .show_ui(ui, |ui| {
                ui.selectable_value(&mut self.cdmw_jiggle.region_bone, None, crate::localization::tr("Whole selected parts"));
                for region in regions {
                    if let (Some(bone), Some(name)) = (region["bone"].as_u64().and_then(|v| u32::try_from(v).ok()), region["name"].as_str()) {
                        ui.selectable_value(&mut self.cdmw_jiggle.region_bone, Some(bone), name);
                    }
                }
            }).response.on_hover_text(crate::localization::tr("Choose a bone to adjust its weighted region independently. Mixed skin weights blend neighbouring contributions smoothly."))
                .on_hover_text(crate::localization::tr(if let Some(reason) = state_str(jiggle, "one_piece_reason") {
                    reason
                } else if regions.is_empty() {
                    "Named regions need a matching source skeleton. Whole-part and height controls remain available."
                } else {
                    "Adjusts this bone's region while keeping other regional settings. Existing whole-part height limits still apply."
                }));
        let slots = self
            .cdmw_jiggle
            .region_bone
            .and_then(|bone| {
                regions
                    .iter()
                    .find(|r| r["bone"].as_u64() == Some(u64::from(bone)))
            })
            .and_then(|r| r["slots"].as_array());
        let region_values: Vec<f64> = slots
            .into_iter()
            .flatten()
            .flat_map(|slot| {
                parts.iter().map(move |part| {
                    let rule = &part["rule"];
                    rule["bone_retained"]
                        .as_array()
                        .and_then(|rows| rows.iter().find(|row| row[0] == *slot))
                        .and_then(|row| row[1].as_f64())
                        .unwrap_or_else(|| {
                            if rule.is_null() {
                                1.0
                            } else {
                                rule["retained"].as_f64().unwrap_or(0.0)
                            }
                        })
                })
            })
            .collect();
        let key = json!([
            ids,
            parts.iter().map(|part| &part["rule"]).collect::<Vec<_>>(),
            self.cdmw_jiggle.region_bone
        ]);
        let mixed = if slots.is_some() {
            region_values.iter().any(|v| *v != region_values[0])
        } else {
            parts.iter().any(|part| part["rule"] != parts[0]["rule"])
        };
        let min_y = parts
            .iter()
            .filter_map(|part| part["min_y"].as_f64())
            .fold(f64::INFINITY, f64::min);
        let max_y = parts
            .iter()
            .filter_map(|part| part["max_y"].as_f64())
            .fold(f64::NEG_INFINITY, f64::max);
        if key != self.cdmw_jiggle.key {
            self.cdmw_jiggle.key = key;
            let rule = if mixed {
                &Value::Null
            } else {
                &parts[0]["rule"]
            };
            self.cdmw_jiggle.use_height = rule.is_null() || rule["below_y"].as_f64().is_some();
            self.cdmw_jiggle.height = rule["below_y"].as_f64().unwrap_or((min_y + max_y) * 0.5);
            self.cdmw_jiggle.retained_percent = if slots.is_some() && !mixed {
                region_values.first().copied().unwrap_or(1.0) * 100.0
            } else if rule.is_null() {
                50.0
            } else {
                rule["retained"].as_f64().unwrap_or(0.0) * 100.0
            };
        }
        if mixed {
            ui.small(crate::localization::tr(if slots.is_some() {
                "Mixed regional amounts. Applying a change replaces only this bone's contribution on these parts."
            } else { "Mixed saved settings. Applying a change replaces them for these parts." }));
        }
        let relative_available = parts
            .iter()
            .all(|part| state_bool(part, "relative_available"));
        ui.add_enabled(
            relative_available,
            crate::cdmw_ui::numeric::slider(&mut self.cdmw_jiggle.retained_percent, 0.0..=100.0)
                .text(crate::localization::tr("Retain original %")),
        )
        .on_hover_text(crate::localization::tr(
            "Reductions preserve the source gradient. Final motion still needs in-game verification.",
        ))
        .on_hover_text(crate::localization::tr(if slots.is_some() {
            "Rounded to available byte steps. 0% removes this bone's share; other bones can still contribute."
        } else {
            "Rounded to available byte steps. 100% keeps the source; 0% removes the vertex contribution."
        }));
        if !relative_available {
            ui.small(crate::localization::tr(
                "This source encoding supports Disable / Restore only.",
            ));
        }
        if slots.is_none() {
            crate::look::checkbox(ui, &mut self.cdmw_jiggle.use_height,
                crate::localization::tr("Only below height"),
            )
            .on_hover_text(crate::localization::tr(
                "Uses displayed model coordinates. Choose the waist height for this model.",
            ))
            .on_hover_text(crate::localization::tr(format!(
                "Source height range: {min_y:.3} to {max_y:.3}"
            )));
        }
        if slots.is_none()
            && parts.iter().any(|p| {
                p["rule"]["bone_retained"]
                    .as_array()
                    .is_some_and(|r| !r.is_empty())
            })
        {
            ui.small(crate::localization::tr("Regional contributions are saved. Applying a whole-part amount replaces those regional settings."));
        }
        let regional_arguments = |mut arguments: Value| {
            if let Some(slots) = slots {
                arguments["bone_slots"] = json!(slots);
            }
            arguments
        };
        cdmw_panel_tools(ui, "jiggle-amount", |ui, tools| {
            if slots.is_none() && self.cdmw_jiggle.use_height {
                tools.labelled_right(ui, "Below Y", |ui| {
                    ui.add(
                        crate::cdmw_ui::numeric::value(&mut self.cdmw_jiggle.height).speed(0.01),
                    );
                });
            }
            let below_y =
                (slots.is_none() && self.cdmw_jiggle.use_height).then_some(self.cdmw_jiggle.height);
            let apply = CdmwMenuRow::new("Apply contribution", relative_available);
            if tools
                .row(ui, apply)
                .on_hover_text(crate::localization::tr(
                    "Contribution edits are saved with Build PAC and drafts.",
                ))
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "replacement_jiggle",
                    arguments: regional_arguments(json!({"part_ids": ids, "rule": {
                        "below_y": below_y,
                        "retained": self.cdmw_jiggle.retained_percent / 100.0
                    }})),
                    label: "Set jiggle contribution",
                });
            }
            let (restore, restore_label) = if slots.is_some() {
                (
                    "Use whole-part contribution",
                    "Restore regional contribution",
                )
            } else {
                ("Restore original jiggle", "Restore original jiggle")
            };
            let edited = parts.iter().any(|part| !part["rule"].is_null());
            let rows = vec![
                CdmwMenuRow::new("Disable jiggle", true),
                CdmwMenuRow::new(restore, edited),
            ];
            let pressed = tools.line(ui, rows);
            if pressed[0].clicked() {
                actions.push(UiAction::CdmwCommand {
                    command: "replacement_jiggle",
                    arguments: regional_arguments(json!({"part_ids": ids, "rule": {
                        "below_y": below_y
                    }})),
                    label: "Disable jiggle",
                });
            }
            if pressed[1].clicked() {
                actions.push(UiAction::CdmwCommand {
                    command: "replacement_jiggle",
                    arguments: regional_arguments(json!({"part_ids": ids, "reset": true})),
                    label: restore_label,
                });
            }
        });
    }

    /// Show jiggle regions, its tint and legend: shared by the PAC Jiggle view and
    /// Morph & Refit's transfer preview.
    fn draw_jiggle_regions_toggle(&mut self, ui: &mut egui::Ui) {
        if crate::look::checkbox(ui, &mut self.cdmw_jiggle.show_regions, crate::localization::tr("Show jiggle regions"))
            .on_hover_text(crate::localization::tr("Experimental jiggle for body and clothing PAC meshes. Cloth bindings are not required."))
            .on_hover_text(crate::localization::tr("Current vertex contribution on visible parts. Colours do not prove live physics activation.")).changed() {
            if self.cdmw_jiggle.preview.scene.is_some() || self.cdmw_jiggle.preview.pending.is_some() {
                self.refresh_jiggle_regions();
            } else {
                self.publish_mesh_snapshot();
            }
        }
        if self.cdmw_jiggle.show_regions {
            if ui
                .add(
                    crate::cdmw_ui::numeric::slider(
                        &mut self.cdmw_jiggle.region_opacity,
                        0.15..=0.85,
                    )
                    .text(crate::localization::tr("Region tint")),
                )
                .changed()
            {
                if self.cdmw_jiggle.preview.scene.is_some()
                    || self.cdmw_jiggle.preview.pending.is_some()
                {
                    self.refresh_jiggle_regions();
                } else {
                    self.publish_mesh_snapshot();
                }
            }
            ui.horizontal_wrapped(|ui| {
                // Swatches keep the viewport tint; the text stays in the theme's colour.
                crate::cdmw_ui::cdmw_legend(ui, egui::Color32::from_rgb(15, 80, 220), "Low weight");
                crate::cdmw_ui::cdmw_legend(
                    ui,
                    egui::Color32::from_rgb(255, 140, 15),
                    "High weight",
                );
                crate::cdmw_ui::cdmw_legend(ui, egui::Color32::GRAY, "Zero weight");
                crate::cdmw_ui::cdmw_legend(ui, egui::Color32::from_rgb(195, 90, 240), "Unknown")
                    .on_hover_text(
                        "Unknown: no verified PAC LOD0 bytes for this geometry or comparison view.",
                    );
            });
        }
        ui.add_space(4.0);
    }

    /// Morph & Refit's transfer preview: the outfit's byte-38 values after the transfer,
    /// on the Parts as shown. Vertex motion only; editing stays in Morph & Refit.
    fn draw_refit_jiggle_transfer_view(&mut self, ui: &mut egui::Ui, transfer: &Value) {
        cdmw_menu_note(ui, Some(CdmwIcon::Warning), |ui| {
            ui.label(crate::localization::tr(
                "Morph & Refit jiggle transfer (Experimental)",
            ))
            .on_hover_text(crate::localization::tr(
                "Shows the values Build Mod writes, measured on the outfit as fitted here. Editor preview only; test in game.",
            ));
            if let Some(summary) = state_str(transfer, "summary").filter(|text| !text.is_empty()) {
                ui.small(crate::localization::tr(summary));
            }
        });
        self.cdmw_jiggle.approximate_only = true;
        self.draw_jiggle_regions_toggle(ui);
        let parts = transfer["overlay_parts"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|part| part["preview"]["available"].as_bool() == Some(true))
            .cloned()
            .collect::<Vec<_>>();
        self.draw_jiggle_preview_controls(ui, &parts);
    }

    pub(super) fn refresh_jiggle_regions(&mut self) {
        self.cdmw_jiggle.region_colours = None;
        // During Morph & Refit only the jiggle transfer's live preview has verified bytes.
        let refit = self.cdmw_state["jiggle"]["blocked_by"] == "morph_refit";
        if !self.cdmw_jiggle.show_regions
            || self.hair.active()
            || (refit && !state_bool(&self.cdmw_state["jiggle"]["refit_transfer"], "available"))
        {
            return;
        }
        let Some(mesh) = &self.mesh else {
            return;
        };
        let visible = self.cdmw_visible_submeshes();
        let elements = visible
            .as_ref()
            .map(|v| mesh.element_handles_for_submeshes(v));
        let mut masks = HashMap::new();
        let mut invalid = HashSet::new();
        let vertex_count = mesh.vertices().count();
        let verified_view = self.active_lod_index == 0
            && self.cdmw_state["replacement"]["comparison"]
                .as_str()
                .unwrap_or("edit")
                == "edit";
        if verified_view {
            let overlay = if refit {
                &self.cdmw_state["jiggle"]["refit_transfer"]["overlay_parts"]
            } else {
                &self.cdmw_state["jiggle"]["overlay_parts"]
            };
            for part in overlay.as_array().into_iter().flatten() {
                let Some(index) = part["index"].as_u64().and_then(|v| u32::try_from(v).ok()) else {
                    continue;
                };
                let data = &part["preview"];
                let mask = preview_weights(data, "current_bytes", vertex_count).ok();
                if let Some(mask) = mask {
                    if masks.insert(index, mask).is_some() {
                        invalid.insert(index);
                    }
                } else {
                    invalid.insert(index);
                }
            }
        }
        let mut seen: HashMap<u32, HashSet<u32>> = HashMap::new();
        for (_, vertex) in mesh.vertices() {
            if let Provenance::Source { submesh, element } = vertex.provenance
                && let Some(mask) = masks.get(&submesh)
                && (element as usize >= mask.len()
                    || !seen.entry(submesh).or_default().insert(element))
            {
                invalid.insert(submesh);
            }
        }
        masks.retain(|index, mask| {
            !invalid.contains(index) && seen.get(index).is_some_and(|s| s.len() == mask.len())
        });
        let colours = mesh
            .vertices()
            .filter(|(handle, _)| {
                elements
                    .as_ref()
                    .is_none_or(|e| e.vertices.contains(handle))
            })
            .map(|(_, vertex)| {
                let Provenance::Source { submesh, element } = vertex.provenance else {
                    return REGION_UNKNOWN;
                };
                match masks
                    .get(&submesh)
                    .and_then(|mask| mask.get(element as usize))
                {
                    Some(weight) if *weight > 0.0 => std::array::from_fn(|i| {
                        REGION_LOW[i] + (REGION_HIGH[i] - REGION_LOW[i]) * weight
                    }),
                    Some(_) => REGION_DISABLED,
                    None => REGION_UNKNOWN,
                }
            })
            .map(|mut colour| {
                colour[3] = self.cdmw_jiggle.region_opacity;
                colour
            })
            .collect();
        self.cdmw_jiggle.region_colours = Some(colours);
    }

    pub(super) fn draw_jiggle_preview_controls(&mut self, ui: &mut egui::Ui, parts: &[Value]) {
        self.draw_motion_preview_controls(ui, parts, false, &mut Vec::new());
    }

    pub(super) fn draw_cloth_collision_inputs(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
    ) {
        let jiggle = &self.cdmw_state["jiggle"];
        let inputs = jiggle["collision_inputs"].clone();
        let model_owned = jiggle["decoded"]["cloth"]["body_collider_source"] == "pac_model";
        let available = !self.cdmw_busy()
            && jiggle["decoded"]["rig_mode"] != "rigid_attachment"
            && jiggle["decoded"]["cloth"]["available"].as_bool() == Some(true);
        let weapon_available =
            !self.cdmw_busy() && jiggle["decoded"]["cloth"]["available"].as_bool() == Some(true);
        let count = inputs.as_object().map_or(0, serde_json::Map::len);
        let unavailable =
            (jiggle["decoded"]["cloth"]["available"].as_bool() != Some(true)).then(|| {
                crate::localization::tr(
                    jiggle["decoded"]["cloth"]["reason"]
                        .as_str()
                        .filter(|reason| !reason.is_empty())
                        .unwrap_or("Cloth preview needs a decoded guide mesh."),
                )
            });
        let card = CdmwPanelCard::new("Collision sources")
            .closed()
            .tag((count > 0).then(|| count.to_string()))
            .hint(crate::localization::tr("Choose body/head PABV files or a weapon PAC for this preview. Inputs are not saved to the model or draft."))
            .refused(unavailable.filter(|_| count == 0));
        card.show(ui, |ui| {
            let defaults = if model_owned {
                "Model volumes"
            } else {
                "Rig defaults"
            };
            for (role, label, default) in [
                ("body", "Body volumes", defaults),
                ("head", "Head volumes", "No head override"),
                ("weapon", "Weapon volumes", "Current rigid weapon parts"),
            ] {
                let source = inputs[role].as_str().unwrap_or(default);
                let filename = source.rsplit(['/', '\\']).next().unwrap_or(source);
                ui.add(
                    egui::Label::new(crate::localization::tr(format!("{label}: {filename}")))
                        .truncate(),
                )
                .on_hover_text(crate::localization::tr(source));
                let can_choose = if role == "weapon" {
                    weapon_available
                } else {
                    available
                };
                collision_source_choice(ui, can_choose, role, actions);
            }
            if inputs["weapon"].is_string() {
                self.draw_weapon_placement(ui, weapon_available, actions);
            }
            let can_clear = !self.cdmw_busy() && count > 0;
            if cdmw_tool_button_row(ui, "Clear collision inputs", can_clear).clicked() {
                actions.push(UiAction::CdmwCommand {
                    command: "cloth_collision_input",
                    arguments: json!({"clear": true}),
                    label: "Clear collision inputs",
                });
            }
        });
    }

    pub(super) fn choose_cloth_collision_input(&mut self, role: &'static str) {
        if self.cdmw_busy() {
            return;
        }
        let dialog = self.cdmw_file_dialog();
        let dialog = if role == "weapon" {
            dialog.add_filter("Weapon model", &["pac"])
        } else {
            dialog.add_filter("Skeleton volumes", &["pabv"])
        };
        let Some(path) = dialog.pick_file() else {
            return;
        };
        self.submit_cdmw_command(
            "cloth_collision_input",
            json!({"role": role, "path": path.to_string_lossy()}),
            "Load collision input",
        );
    }

    pub(super) fn draw_cloth_preview_controls(
        &mut self,
        ui: &mut egui::Ui,
        parts: &[Value],
        actions: &mut Vec<UiAction>,
    ) {
        let verified = self.cdmw_state["jiggle"]["overlay_parts"].as_array();
        let parts = parts
            .iter()
            .map(|part| {
                let mut part = part.clone();
                part["preview"] = verified
                    .and_then(|rows| rows.iter().find(|row| row["index"] == part["index"]))
                    .map(|row| row["preview"].clone())
                    .unwrap_or(Value::Null);
                part
            })
            .collect::<Vec<_>>();
        self.draw_motion_preview_controls(ui, &parts, true, actions);
    }

    fn draw_motion_preview_controls(
        &mut self,
        ui: &mut egui::Ui,
        parts: &[Value],
        cloth: bool,
        actions: &mut Vec<UiAction>,
    ) {
        self.settle_motion_preview(parts, cloth);
        let collision_key = weapon::collision_key(&self.cdmw_state);
        let show_reference = cloth
            && !self.cdmw_busy()
            && self.cdmw_state["jiggle"]["collision_inputs"]["weapon"].is_string()
            && collision_key != self.cdmw_jiggle.collision_preview_key;
        if cloth && !self.cdmw_busy() {
            self.cdmw_jiggle.collision_preview_key = collision_key;
        }
        let was_playing = self.cdmw_jiggle.preview.playing
            || (self.cdmw_jiggle.preview.pending.is_some()
                && self.cdmw_jiggle.preview.play_when_ready);
        let was_inspecting = cloth && self.cdmw_jiggle.preview.show_colliders;
        let can_author = !self.cdmw_busy() && state_bool(&self.cdmw_state, "authoring_enabled");
        let inputs = cloth.then(|| self.settle_cloth_preview(parts));

        let simulated =
            self.cdmw_jiggle.preview.scene.as_ref().map(|scene| {
                crate::localization::tr(format!("{} simulated vertices", scene.moving))
            });
        let mut card = CdmwPanelCard::new("Motion preview")
            .tag(simulated.clone())
            .hint(crate::localization::tr(
                "Preview settings are not exported. Reset preview to edit the surface.",
            ))
            .hint(crate::localization::tr(if cloth {
                "Runtime profile activation and layer/world collisions are not simulated."
            } else {
                "Inter-part collisions and guide-cloth simulation are not included in this preview."
            }));
        if let Some(simulated) = simulated {
            card = card.hint(simulated);
        }
        let mut choice = MotionChoice::default();
        card.show(ui, |ui| {
            self.draw_motion_choices(ui, parts, inputs.as_ref(), &mut choice);
        });
        let mut changed = choice.changed;
        if let Some(inputs) = &inputs {
            self.draw_cloth_preview_settings(ui, inputs);
            changed |= crate::cdmw_cloth::profiles::draw(
                ui,
                &self.cdmw_state["physics_profiles"],
                parts,
                &mut self.cdmw_cloth.profiles,
                &mut self.cdmw_jiggle.preview.cloth_settings,
                inputs.available,
                inputs.cloth_rotation_available,
                inputs.spline_available,
                actions,
                can_author,
            );
        } else if self.cdmw_jiggle.preview.solver == Solver::Decoded {
            self.draw_bone_solver_settings(ui);
        }

        if changed {
            self.cancel_pending_jiggle();
            if was_playing {
                self.cdmw_jiggle.preview.playing = false;
                if let Err(error) = self.start_jiggle_preview(parts) {
                    self.cdmw_jiggle.preview.feedback = error.to_string();
                }
            } else if was_inspecting {
                if let Err(error) = self.prepare_jiggle_preview(parts, false) {
                    self.cdmw_jiggle.preview.feedback = error.to_string();
                }
            } else {
                self.publish_mesh_snapshot();
            }
        }
        if show_reference {
            self.cdmw_jiggle.preview.weapon_tool = Some(ViewportTool::Move);
            self.cdmw_jiggle.preview.show_colliders = true;
            self.cancel_pending_jiggle();
            if let Err(error) = self.prepare_jiggle_preview(parts, false) {
                self.cdmw_jiggle.preview.feedback = error.to_string();
            }
        }
        if choice.show_shapes_changed
            && self.cdmw_jiggle.preview.show_colliders
            && self.cdmw_jiggle.preview.scene.is_none()
            && self.cdmw_jiggle.preview.pending.is_none()
            && let Err(error) = self.prepare_jiggle_preview(parts, false)
        {
            self.cdmw_jiggle.preview.feedback = error.to_string();
        }
        if choice.play {
            self.toggle_motion_preview(parts);
        }
        if choice.reset {
            self.publish_mesh_snapshot();
        }
        if self.cdmw_jiggle.preview.playing {
            ui.ctx()
                .request_repaint_after(std::time::Duration::from_millis(16));
        } else if self.cdmw_jiggle.preview.pending.is_some() {
            ui.ctx()
                .request_repaint_after(std::time::Duration::from_millis(50));
        }
    }

    /// Keeps the preview to the open page's solver and to the parts it is about.
    fn settle_motion_preview(&mut self, parts: &[Value], cloth: bool) {
        if (self.cdmw_jiggle.preview.solver == Solver::Cloth) != cloth {
            self.publish_mesh_snapshot();
            self.cdmw_jiggle.preview.solver = if cloth {
                Solver::Cloth
            } else {
                Solver::Decoded
            };
        }
        if !cloth
            && self.cdmw_jiggle.approximate_only
            && self.cdmw_jiggle.preview.solver != Solver::Approximate
        {
            self.publish_mesh_snapshot();
            self.cdmw_jiggle.preview.solver = Solver::Approximate;
        }
        let ids = parts
            .iter()
            .filter_map(|p| p["index"].as_u64())
            .collect::<Vec<_>>();
        if ids != self.cdmw_jiggle.preview.parts {
            self.publish_mesh_snapshot();
            self.cdmw_jiggle.preview.parts = ids;
        }
        // Bone ordinals are meaningful only in the currently resolved rig.
        if !cloth {
            self.cdmw_jiggle
                .preview
                .native_bone_settings
                .retain(|bone, _| {
                    self.cdmw_state["jiggle"]["bone_regions"]
                        .as_array()
                        .is_some_and(|regions| {
                            regions
                                .iter()
                                .any(|r| r["bone"].as_u64() == Some(u64::from(*bone)))
                        })
                });
        }
    }

    /// What the decoded rig offers the cloth preview. Settings it cannot follow go off.
    fn settle_cloth_preview(&mut self, parts: &[Value]) -> ClothInputs {
        let decoded = &self.cdmw_state["jiggle"]["decoded"];
        let state = &decoded["cloth"];
        let preview = &mut self.cdmw_jiggle.preview;
        let spline_available = state["spline_available"].as_bool() == Some(true);
        let cloth_rotation_available = state["rotation_available"].as_bool() == Some(true);
        if !self.cdmw_cloth.profiles.has_loaded() {
            let detected = self.cdmw_state["physics"]["parts"].as_array();
            let kind_of = |part: &Value| {
                detected
                    .and_then(|rows| rows.iter().find(|row| row["index"] == part["index"]))
                    .and_then(|row| row["kind"].as_str())
            };
            let has_cloth = parts.iter().any(|part| kind_of(part) == Some("cloth"));
            let spline = !has_cloth
                && (decoded["rig_mode"] == "rigid_attachment"
                    || (!parts.is_empty()
                        && parts.iter().all(|part| kind_of(part) == Some("spline"))));
            if preview.cloth_settings.spline != spline {
                preview.cloth_settings = crate::cdmw_cloth::preview::default_settings(spline);
            }
        }
        let body_shapes = state["body_collider_count"].as_u64().unwrap_or(0);
        let weapon_shapes = state["weapon_collider_count"].as_u64().unwrap_or(0);
        let body_source = state["body_collider_source"].as_str().unwrap_or_default();
        let inputs = ClothInputs {
            available: state["available"].as_bool() == Some(true),
            rotation_available: if preview.cloth_settings.spline {
                spline_available
            } else {
                cloth_rotation_available
            },
            cloth_rotation_available,
            spline_available,
            body_available: body_shapes > 0
                && matches!(body_source, "pab_primary" | "pac_model" | "appearance"),
            body_source: body_source.to_owned(),
            body_reason: state["body_collider_reason"]
                .as_str()
                .unwrap_or("Body collisions need supported model or rig volumes.")
                .to_owned(),
            body_shapes,
            weapon_shapes,
        };
        if !inputs.rotation_available {
            preview.cloth_settings.rotate_guides = false;
        }
        if !inputs.body_available {
            preview.cloth_settings.body_collisions = false;
        }
        if inputs.weapon_shapes == 0 {
            preview.cloth_settings.weapon_collisions = false;
        }
        if !inputs.shapes_available() {
            preview.show_colliders = false;
        }
        inputs
    }

    /// Play and Reset first, then what is played and what it is compared with.
    fn draw_motion_choices(
        &mut self,
        ui: &mut egui::Ui,
        parts: &[Value],
        inputs: Option<&ClothInputs>,
        choice: &mut MotionChoice,
    ) {
        let reason = self.motion_preview_refusal(parts, inputs.is_some());
        let approximate_only = self.cdmw_jiggle.approximate_only;
        let preview = &mut self.cdmw_jiggle.preview;
        let play = if preview.pending.is_some() {
            "Preparing preview"
        } else if preview.playing {
            "Pause preview"
        } else if preview.scene.is_some() && preview.feedback.is_empty() {
            "Resume preview"
        } else {
            "Play preview"
        };
        cdmw_panel_tools(ui, "motion-preview-play", |ui, tools| {
            choice.play = tools
                .row(ui, CdmwMenuRow::new(play, reason.is_empty()))
                .on_hover_text(crate::localization::tr(
                    "Preview settings are not exported. Reset preview to edit the surface.",
                ))
                .on_disabled_hover_text(crate::localization::tr(&reason))
                .clicked();
            let can_reset = preview.scene.is_some() || preview.pending.is_some();
            choice.reset = tools
                .row(ui, CdmwMenuRow::new("Reset preview", can_reset))
                .clicked();
        });
        // Transient work is already indicated by the button and host status.
        // Inserting a status row here makes placement edits move the whole rail.
        let transient = preview.pending.is_some()
            || matches!(
                reason.as_str(),
                "" | "Wait for the current operation." | "Preparing decoded motion."
            );
        if !transient {
            ui.small(crate::localization::tr(&reason));
        }
        if !preview.feedback.is_empty() {
            ui.small(crate::localization::tr(&preview.feedback));
        }
        cdmw_panel_tools(ui, "motion-preview-choices", |ui, tools| {
            tools.group(ui, "Motion");
            let motions = [
                (jiggle::Motion::UpDown, "Up / down"),
                (jiggle::Motion::StartStop, "Start / stop"),
                (jiggle::Motion::Turn, "Turning"),
                (jiggle::Motion::Freehand(Vec3::ZERO), "Freehand"),
            ];
            let is_current = |motion: &jiggle::Motion| {
                std::mem::discriminant(&preview.motion) == std::mem::discriminant(motion)
            };
            let rows = motions
                .iter()
                .map(|(motion, label)| CdmwMenuRow::new(label, true).selected(is_current(motion)))
                .collect();
            for (mut response, (motion, _)) in tools.line(ui, rows).into_iter().zip(motions) {
                if matches!(motion, jiggle::Motion::Freehand(_)) {
                    response = response.on_hover_text(crate::localization::tr(
                        "Play, then drag in the viewport to shake the preview. Release to let physics settle.",
                    ));
                }
                let selected =
                    std::mem::discriminant(&preview.motion) == std::mem::discriminant(&motion);
                if response
                    .on_hover_text(crate::localization::tr(
                        "Right mouse orbits; middle mouse pans. Reset clears the motion.",
                    ))
                    .clicked()
                    && (!selected || preview.weapon_tool.is_some())
                {
                    preview.weapon_tool = None;
                    preview.motion = motion;
                    choice.changed = true;
                }
            }
            tools.group(ui, "Compare");
            let comparisons = [
                (Comparison::Current, "Current flags"),
                (Comparison::Original, "Original flags"),
                (Comparison::Disabled, "All disabled"),
            ];
            let rows = comparisons
                .iter()
                .map(|(comparison, label)| {
                    CdmwMenuRow::new(label, true).selected(preview.comparison == *comparison)
                })
                .collect();
            for (response, (comparison, _)) in tools.line(ui, rows).into_iter().zip(comparisons) {
                if response.clicked() && preview.comparison != comparison {
                    preview.comparison = comparison;
                    choice.changed = true;
                }
            }
            if inputs.is_none() && !approximate_only {
                tools.group(ui, "Method");
                let solvers = [
                    (
                        Solver::Decoded,
                        "Decoded bones",
                        "Decoded solver with a procedural pose test and model bounds. Live game activation is not reproduced.",
                    ),
                    (
                        Solver::Approximate,
                        "Approximate vertices",
                        "Inter-part collisions and guide-cloth simulation are not included in this preview.",
                    ),
                ];
                let rows = solvers
                    .iter()
                    .map(|(solver, label, _)| {
                        CdmwMenuRow::new(label, true).selected(preview.solver == *solver)
                    })
                    .collect();
                for (response, (solver, _, tip)) in tools.line(ui, rows).into_iter().zip(solvers) {
                    if response
                        .on_hover_text(crate::localization::tr(tip))
                        .clicked()
                        && preview.solver != solver
                    {
                        preview.solver = solver;
                        choice.changed = true;
                    }
                }
            }
        });
        crate::look::checkbox(ui, &mut preview.keep_centred,
            crate::localization::tr("Keep model centred"),
        )
        .on_hover_text(crate::localization::tr(
            "Keeps the body's position and facing steady while motion still drives physics. For example, an up/down shake shows the jiggle without bouncing the whole model. Uncheck to see the full motion.",
        ));
        if let Some(inputs) = inputs {
            choice.show_shapes_changed = ui
                .add_enabled(
                    inputs.shapes_available(),
                    crate::look::tick(
                        &mut preview.show_colliders,
                        crate::localization::tr("Show collision shapes"),
                    ),
                )
                .on_hover_text(crate::localization::tr(format!(
                    "Collision shapes: {} body · {} weapon",
                    inputs.body_shapes, inputs.weapon_shapes
                )))
                .on_hover_text(crate::localization::tr(
                    "Shows body shapes in blue and weapon shapes in gold, before playback or while paused.",
                ))
                .on_disabled_hover_text(crate::localization::tr(
                    "Load a weapon reference to test collisions with this cloth.",
                ))
                .changed();
        } else if preview.solver == Solver::Approximate {
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut preview.settings.softness, 0.0..=1.0)
                    .text(crate::localization::tr("Preview softness")),
            );
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut preview.settings.damping, 0.0..=1.0)
                    .text(crate::localization::tr("Preview damping")),
            );
        }
    }

    /// Why the motion preview cannot play, or nothing when it can.
    fn motion_preview_refusal(&self, parts: &[Value], cloth: bool) -> String {
        let preview = &self.cdmw_jiggle.preview;
        let decoded = &self.cdmw_state["jiggle"]["decoded"];
        let is_rigid = decoded["rig_mode"] == "rigid_attachment";
        if self.cdmw_busy() {
            "Wait for the current operation."
        } else if preview.pending.is_some() {
            "Preparing decoded motion."
        } else if preview.solver != Solver::Approximate
            && decoded["available"].as_bool() != Some(true)
        {
            decoded["reason"]
                .as_str()
                .unwrap_or("Decoded motion needs a matching fixed-layout PAB skeleton.")
        } else if cloth && decoded["cloth"]["available"].as_bool() != Some(true) {
            decoded["cloth"]["reason"]
                .as_str()
                .unwrap_or("Cloth preview needs a decoded guide mesh.")
        } else if !cloth && preview.solver == Solver::Decoded && is_rigid {
            "Decoded bone motion needs a matching fixed-layout PAB skeleton."
        } else if cloth
            && preview.cloth_settings.spline
            && decoded["cloth"]["spline_available"].as_bool() != Some(true)
        {
            "Spline preview needs complete ordered guide chains with fixed roots."
        } else if cloth && !preview.cloth_settings.spline && is_rigid {
            "Standalone rigid attachment preview requires spline mode."
        } else if self.cdmw_state["replacement"]["comparison"]
            .as_str()
            .unwrap_or("edit")
            != "edit"
        {
            "Use Edit comparison for motion preview."
        } else if parts
            .iter()
            .any(|p| p["preview"]["available"].as_bool() != Some(true))
        {
            "Preview requires unchanged source vertex ownership."
        } else {
            ""
        }
        .to_owned()
    }

    /// The Play button: pauses, resumes, or prepares and starts the preview.
    fn toggle_motion_preview(&mut self, parts: &[Value]) {
        if self.cdmw_jiggle.preview.playing {
            self.cdmw_jiggle.preview.playing = false;
            self.cdmw_jiggle.preview.manual_drag = None;
        } else if self.cdmw_jiggle.preview.scene.is_some()
            && self.cdmw_jiggle.preview.feedback.is_empty()
        {
            self.cdmw_jiggle.preview.playing = true;
            self.cdmw_jiggle.preview.last_tick = Instant::now();
        } else if let Err(error) = self.start_jiggle_preview(parts) {
            self.cdmw_jiggle.preview.feedback = error.to_string();
        }
    }

    /// The decoded solver's values, for all bones or for the chosen region's bone.
    fn draw_bone_solver_settings(&mut self, ui: &mut egui::Ui) {
        let bone = self.cdmw_jiggle.region_bone;
        let preview = &mut self.cdmw_jiggle.preview;
        CdmwPanelCard::new("Bone solver settings")
            .closed()
            .hint(crate::localization::tr(if bone.is_some() {
                "Preview settings for the selected bone region. Other bones keep their own settings. These values are not exported."
            } else {
                "Shared preview settings. Regional overrides are retained; Reset bone settings clears them. These values are not exported."
            }))
            .show(ui, |ui| {
                if !preview.native_bone_settings.is_empty() {
                    ui.small(crate::localization::tr(format!(
                        "{} bones have independent preview settings.",
                        preview.native_bone_settings.len()
                    )));
                }
                let mut values = bone
                    .and_then(|index| preview.native_bone_settings.get(&index).copied())
                    .unwrap_or(preview.native_settings.values);
                let mut edited = false;
                for (index, (label, max, help)) in BONE_SETTINGS.into_iter().enumerate() {
                    edited |= ui
                        .add(
                            crate::cdmw_ui::numeric::slider(&mut values[index], 0.0..=max)
                                .text(crate::localization::tr(label)),
                        )
                        .on_hover_text(crate::localization::tr(help))
                        .changed();
                }
                if edited {
                    if let Some(bone) = bone {
                        if values == preview.native_settings.values {
                            preview.native_bone_settings.remove(&bone);
                        } else {
                            preview.native_bone_settings.insert(bone, values);
                        }
                    } else {
                        preview.native_settings.values = values;
                    }
                }
                if cdmw_tool_button_row(ui, "Reset bone settings", true).clicked() {
                    if let Some(bone) = bone {
                        preview.native_bone_settings.remove(&bone);
                    } else {
                        preview.native_settings.values = native::Settings::default().values;
                        preview.native_bone_settings.clear();
                    }
                }
            });
    }

    /// How the guide cloth or the ordered spline chains react in the preview.
    fn draw_cloth_preview_settings(&mut self, ui: &mut egui::Ui, inputs: &ClothInputs) {
        let settings = &mut self.cdmw_jiggle.preview.cloth_settings;
        let (title, hint) = if settings.spline {
            (
                "Spline preview settings",
                "Experimental ordered spline chains with stretch, bend and angular spring-back.",
            )
        } else {
            (
                "Cloth preview settings",
                "Experimental guide cloth with controlled motion and preview settings.",
            )
        };
        let card = CdmwPanelCard::new(title)
            .closed()
            .hint(crate::localization::tr(hint));
        card.show(ui, |ui| {
            // Keep the displayed sign consistent with raw profile XML.
            let mut gravity = -settings.gravity;
            if ui
                .add(
                    crate::cdmw_ui::numeric::slider(&mut gravity, -100.0..=100.0)
                        .text(crate::localization::tr("Gravity")),
                )
                .on_hover_text(crate::localization::tr(
                    "Negative pulls down; positive lifts up.",
                ))
                .changed()
            {
                settings.gravity = -gravity;
            }
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut settings.stretch, 0.0..=1.0)
                    .text(crate::localization::tr("Stretch response")),
            );
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut settings.bend, 0.0..=1.0)
                    .text(crate::localization::tr("Bend response")),
            );
            if settings.spline {
                ui.add(
                    crate::cdmw_ui::numeric::slider(&mut settings.restore_angle, 0.0..=1.0)
                        .text(crate::localization::tr("Spring-back response")),
                )
                .on_hover_text(crate::localization::tr(
                    "Pulls the tail toward its original direction. Zero lets it hang freely; higher values make it return more strongly after a shake.",
                ));
            }
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut settings.damping, 0.0..=10.0)
                    .text(crate::localization::tr("Preview damping")),
            );
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut settings.iterations, 1..=8)
                    .text(crate::localization::tr("Solver iterations")),
            );
            crate::look::checkbox(ui, &mut settings.use_vertex_alpha,
                crate::localization::tr("Use authored vertex alpha"),
            );
            ui.add_enabled(
                inputs.rotation_available,
                crate::look::tick(
                    &mut settings.rotate_guides,
                    crate::localization::tr("Guide rotation correction"),
                ),
            )
            .on_disabled_hover_text(crate::localization::tr(
                "Guide rotation needs known orientation neighbors.",
            ));
            if !settings.spline {
                ui.add_enabled(
                    inputs.rotation_available && settings.rotate_guides,
                    crate::look::tick(
                        &mut settings.single_edge_rotation,
                        crate::localization::tr("Single-edge rotation"),
                    ),
                );
            }
            ui.add_enabled(
                inputs.body_available,
                crate::look::tick(
                    &mut settings.body_collisions,
                    crate::localization::tr("Body collisions"),
                ),
            )
            .on_hover_text(crate::localization::tr(match inputs.body_source.as_str() {
                "pac_model" => "Uses this model's authored collision volumes.",
                "appearance" => "Uses the explicitly selected body/head collision inputs.",
                _ => "Uses the matched rig's default volumes.",
            }))
            .on_disabled_hover_text(crate::localization::tr(&inputs.body_reason));
            if settings.body_collisions || settings.weapon_collisions {
                ui.add(
                    crate::cdmw_ui::numeric::slider(&mut settings.collision_margin, 0.0..=0.1)
                        .text(crate::localization::tr("Collision margin")),
                );
            }
            cdmw_panel_tools(ui, "cloth-preview-settings", |ui, tools| {
                let mut floor = settings.ground_height.is_some();
                let mut height = settings.ground_height.unwrap_or(0.0);
                tools
                    .checkbox_with(ui, &mut floor, "Preview floor", |ui, floor| {
                        if floor {
                            ui.add(crate::cdmw_ui::numeric::value(&mut height).speed(0.01))
                                .on_hover_text(crate::localization::tr("Floor height (Y)"));
                        }
                    })
                    .on_hover_text(crate::localization::tr("Floor height (Y)"));
                settings.ground_height = floor.then_some(height);
                let reset = CdmwMenuRow::new("Reset cloth preview settings", true);
                if tools.row(ui, reset).clicked() {
                    *settings = crate::cdmw_cloth::preview::default_settings(settings.spline);
                    self.cdmw_cloth.profiles.clear_loaded();
                }
            });
        });
    }

    fn start_jiggle_preview(&mut self, parts: &[Value]) -> Result<()> {
        self.prepare_jiggle_preview(parts, true)
    }

    fn prepare_jiggle_preview(&mut self, parts: &[Value], play: bool) -> Result<()> {
        self.cdmw_jiggle.preview.play_when_ready = play;
        if self.cdmw_jiggle.approximate_only && self.cdmw_jiggle.preview.solver != Solver::Cloth {
            // A Morph & Refit session has no single decoded rig: vertex motion only.
            self.cdmw_jiggle.preview.solver = Solver::Approximate;
        }
        if self.cdmw_jiggle.preview.solver == Solver::Decoded
            && self.cdmw_state["jiggle"]["decoded"]["rig_mode"] == "rigid_attachment"
        {
            bail!("Decoded bone motion needs a matching fixed-layout PAB skeleton.");
        }
        if self.cdmw_busy()
            || self.hair.active()
            || self.edit_gesture.is_some()
            || self.selection_gesture.is_some()
            || self.cdmw_state["replacement"]["comparison"]
                .as_str()
                .unwrap_or("edit")
                != "edit"
        {
            bail!("Finish the current operation before previewing jiggle.");
        }
        let mesh = self
            .mesh
            .as_ref()
            .ok_or_else(|| anyhow::anyhow!("No editable mesh."))?;
        let visible = self.cdmw_visible_submeshes();
        let elements = visible
            .as_ref()
            .map(|v| mesh.element_handles_for_submeshes(v));
        let mut masks = HashMap::new();
        let mut retained_bytes = HashMap::new();
        let mut expected = HashMap::new();
        let cloth = self.cdmw_jiggle.preview.solver == Solver::Cloth;
        for part in parts {
            let index = part["index"]
                .as_u64()
                .filter(|i| *i <= u32::MAX as u64)
                .ok_or_else(|| anyhow::anyhow!("Invalid preview part."))?
                as u32;
            if visible.as_ref().is_some_and(|v| !v.contains(&index)) {
                continue;
            }
            let data = &part["preview"];
            let original = self.cdmw_jiggle.preview.comparison == Comparison::Original;
            let key = match (cloth, original) {
                (true, true) => "original_cloth_bytes",
                (true, false) => "current_cloth_bytes",
                (false, true) => "original_bytes",
                (false, false) => "current_bytes",
            };
            let mut mask = if cloth {
                if data["available"].as_bool() != Some(true) {
                    bail!("Unverified source vertex ownership.");
                }
                let count = data["vertex_count"]
                    .as_u64()
                    .filter(|n| *n > 0 && *n <= 100_000)
                    .ok_or_else(|| anyhow::anyhow!("Invalid preview vertex count."))?
                    as usize;
                let values = data[key]
                    .as_array()
                    .filter(|values| values.len() == count)
                    .ok_or_else(|| anyhow::anyhow!("Missing or incomplete cloth vertex bytes."))?;
                values
                    .iter()
                    .map(|value| {
                        value
                            .as_u64()
                            .filter(|v| *v <= 63)
                            .map(|v| (63 - v) as f32 / 63.0)
                            .ok_or_else(|| anyhow::anyhow!("Invalid cloth vertex byte."))
                    })
                    .collect::<Result<Vec<_>>>()?
            } else {
                preview_weights(data, key, 100_000)?
            };
            let mut bytes = data[key]
                .as_array()
                .expect("validated preview bytes")
                .iter()
                .map(|value| value.as_u64().expect("validated preview byte") as u8)
                .collect::<Vec<_>>();
            if self.cdmw_jiggle.preview.comparison == Comparison::Disabled {
                mask.fill(0.0);
                bytes.fill(if cloth { 63 } else { 255 });
            }
            if masks.insert(index, mask).is_some() {
                bail!("Duplicate jiggle part.");
            }
            expected.insert(index, HashSet::new());
            retained_bytes.insert(index, bytes);
        }
        if masks.is_empty() {
            bail!("Select a visible part with verified jiggle data.");
        }
        let mut active = Vec::new();
        let mut native_vertices = Vec::new();
        for (handle, vertex) in mesh.vertices() {
            let rendered = elements
                .as_ref()
                .is_none_or(|e| e.vertices.contains(&handle));
            let Provenance::Source { submesh, element } = vertex.provenance else {
                if rendered {
                    bail!("Reset topology edits before previewing jiggle.");
                }
                continue;
            };
            let value = if let Some(mask) = masks.get(&submesh) {
                if !expected.get_mut(&submesh).unwrap().insert(element) {
                    bail!("Ambiguous jiggle vertex ownership.");
                }
                *mask
                    .get(element as usize)
                    .ok_or_else(|| anyhow::anyhow!("Jiggle vertex ownership changed."))?
            } else {
                0.0
            };
            if rendered {
                active.push(value);
                let byte = retained_bytes
                    .get(&submesh)
                    .and_then(|bytes| bytes.get(element as usize))
                    .copied()
                    .unwrap_or(if cloth { 63 } else { 255 });
                native_vertices.push((submesh, element, byte));
            }
        }
        if masks
            .iter()
            .any(|(part, mask)| expected[part].len() != mask.len())
        {
            bail!("Jiggle vertex ownership changed.");
        }
        let mut rest = visible.as_ref().map_or_else(
            || mesh.draw_snapshot(),
            |v| mesh.draw_snapshot_for_submeshes(v),
        );
        rest.selected_vertices.clear();
        if self.cdmw_jiggle.preview.solver != Solver::Approximate {
            let source = self
                .cdmw_bridge
                .as_ref()
                .ok_or_else(|| anyhow::anyhow!("No active Mesh Editor session."))?
                .jiggle_source(&self.cdmw_state)?;
            let generation = self.loader.prepare_jiggle(native::Request {
                source,
                rest,
                vertices: native_vertices,
                enabled: self.cdmw_jiggle.preview.comparison != Comparison::Disabled,
                cloth,
                geometry_revision: mesh.geometry_revision,
            })?;
            self.cdmw_jiggle.preview.pending = Some(generation);
            self.cdmw_jiggle.preview.feedback.clear();
            return Ok(());
        }
        let moving = active.iter().filter(|v| **v > 0.0).count();
        let simulation = jiggle::Simulation::new(&rest.positions, &rest.indices, active)
            .map_err(anyhow::Error::msg)?;
        let mut rest_surface_normals = vec![Vec3::ZERO; rest.positions.len()];
        surface_normals(&rest, &mut rest_surface_normals);
        for normal in &mut rest_surface_normals {
            *normal = normal.normalize_or_zero();
        }
        let scene = Scene {
            centred: false,
            display: rest.clone(),
            weapon_reference: None,
            motion_scale: motion_scale(&rest),
            rest_surface_normals,
            frame: rest.clone(),
            normal_sums: vec![Vec3::ZERO; rest.positions.len()],
            rest,
            simulation: Simulation::Approximate(Box::new(simulation)),
            tick: 0,
            moving,
        };
        self.cdmw_jiggle.preview.scene = Some(scene);
        self.cdmw_jiggle.preview.playing = play;
        self.cdmw_jiggle.preview.feedback.clear();
        self.cdmw_jiggle.preview.last_tick = Instant::now();
        Ok(())
    }

    pub(super) fn handle_jiggle_pointer(
        &mut self,
        event: &ViewportPointerEvent,
        rectangle: egui::Rect,
    ) -> bool {
        let preview = &mut self.cdmw_jiggle.preview;
        let Some(scene) = &preview.scene else {
            return false;
        };
        let jiggle::Motion::Freehand(offset) = preview.motion else {
            return false;
        };
        match *event {
            ViewportPointerEvent::PrimaryPressed(point) => {
                if preview.playing && point.is_finite() {
                    preview.manual_drag = Some((point, offset));
                }
            }
            ViewportPointerEvent::PrimaryMoved(point)
            | ViewportPointerEvent::PrimaryReleased(point) => {
                if let Some((start, offset)) = preview.manual_drag
                    && preview.playing
                    && point.is_finite()
                {
                    let offset =
                        offset + self.camera.screen_delta_to_world(point - start, rectangle);
                    if offset.is_finite() {
                        preview.motion =
                            jiggle::Motion::Freehand(offset.clamp_length_max(scene.motion_scale));
                    }
                }
                if matches!(event, ViewportPointerEvent::PrimaryReleased(_)) {
                    preview.manual_drag = None;
                }
            }
            _ => return false,
        }
        true
    }

    pub(super) fn advance_jiggle_preview(&mut self, seconds: f64) -> Result<()> {
        let preview = &mut self.cdmw_jiggle.preview;
        let Some(scene) = &mut preview.scene else {
            return Ok(());
        };
        let before = scene.simulation.elapsed();
        if preview.playing {
            scene.simulation.advance(
                seconds,
                preview.motion,
                preview.settings,
                preview.native_settings,
                preview.cloth_settings,
                &preview.native_bone_settings,
            )?;
        }
        // Pausing/camera movement does not need a new geometry upload.
        if scene.tick > 0
            && scene.simulation.elapsed() == before
            && scene.centred == preview.keep_centred
        {
            return Ok(());
        }
        scene.simulation.copy_positions(&mut scene.frame.positions);
        if preview.keep_centred {
            // Follow only the test's rigid motion, never the simulated vertices.
            // Applying the inverse to the draw copy is equivalent to following
            // the body with the camera, without changing orbit/pan or solver state.
            let inverse = scene.simulation.motion_transform().inverse();
            for position in &mut scene.frame.positions {
                *position = inverse.transform_point3(Vec3::from(*position)).to_array();
            }
        }
        surface_normals(&scene.frame, &mut scene.normal_sums);
        let rotation = if preview.keep_centred {
            Quat::IDENTITY
        } else {
            scene.simulation.rotation(preview.motion)
        };
        for (i, normal) in scene.frame.normals.iter_mut().enumerate() {
            let authored = rotation * Vec3::from(scene.rest.normals[i]);
            let before = rotation * scene.rest_surface_normals[i];
            *normal = match (before.try_normalize(), scene.normal_sums[i].try_normalize()) {
                (Some(before), Some(after)) => {
                    (Quat::from_rotation_arc(before, after) * authored).to_array()
                }
                _ => authored.to_array(),
            };
        }
        scene.tick = scene.tick.wrapping_add(1);
        scene.centred = preview.keep_centred;
        scene.frame.draw_revision = scene.rest.draw_revision.wrapping_add(scene.tick);
        scene.refresh_display(preview.keep_centred);
        Ok(())
    }

    pub(super) fn render_jiggle(&mut self) {
        if self.cdmw_jiggle.preview.scene.is_none() {
            return;
        }
        let now = Instant::now();
        let seconds = now
            .duration_since(self.cdmw_jiggle.preview.last_tick)
            .as_secs_f64();
        self.cdmw_jiggle.preview.last_tick = now;
        let result = self.advance_jiggle_preview(seconds).and_then(|()| {
            let lines = self.jiggle_collider_lines();
            if let (Some(renderer), Some(scene)) =
                (&mut self.renderer, &self.cdmw_jiggle.preview.scene)
            {
                renderer.set_face_selection(&[], [0.0; 4])?;
                renderer.set_collision_lines(&lines)?;
                let snapshot = if scene.weapon_reference.is_some() {
                    &scene.display
                } else {
                    &scene.frame
                };
                if let Some(colours) = &self.cdmw_jiggle.region_colours {
                    let mut colours = colours.clone();
                    colours.resize(snapshot.positions.len(), [0.; 4]);
                    renderer.set_snapshot_with_vertex_colours(snapshot, &colours)?;
                } else {
                    renderer.set_snapshot_with_deformation_interactive(snapshot, None)?;
                }
            }
            Ok(())
        });
        if let Err(error) = result {
            self.publish_mesh_snapshot();
            self.cdmw_jiggle.preview.feedback = format!("Motion preview stopped: {error}");
        }
    }

    pub(super) fn jiggle_collider_lines(&self) -> Vec<cdmw_render_wgpu::EffectLineVertex> {
        let preview = &self.cdmw_jiggle.preview;
        if !preview.show_colliders {
            return Vec::new();
        }
        preview
            .scene
            .as_ref()
            .map(|scene| scene.simulation.collider_lines(preview.keep_centred))
            .unwrap_or_default()
    }

    pub(super) fn cancel_pending_jiggle(&mut self) {
        if let Some(generation) = self.cdmw_jiggle.preview.pending.take() {
            self.loader.cancel_generation(generation);
        }
    }

    pub(super) fn accept_prepared_jiggle(
        &mut self,
        generation: u64,
        result: std::result::Result<native::Prepared, String>,
    ) {
        if self.cdmw_jiggle.preview.pending != Some(generation) {
            return;
        }
        self.cdmw_jiggle.preview.pending = None;
        match result {
            Ok(prepared) => {
                if self.edit_gesture.is_some()
                    || self.selection_gesture.is_some()
                    || self.cdmw_busy()
                    || self.mesh.as_ref().is_none_or(|mesh| {
                        mesh.geometry_revision != prepared.geometry_revision
                            || mesh.topology_generation != prepared.rest.topology_generation
                    })
                {
                    self.cdmw_jiggle.preview.feedback = "The mesh changed while preparing decoded motion. Play again after the operation.".into();
                    return;
                }
                let count = prepared.rest.positions.len();
                self.reset_weapon_placement_request();
                let mut display = prepared.rest.clone();
                if let Some(previous) = &self.cdmw_jiggle.preview.scene {
                    display.draw_revision = previous.display.draw_revision;
                }
                self.cdmw_jiggle.preview.scene = Some(Scene {
                    motion_scale: motion_scale(&prepared.rest),
                    frame: prepared.rest.clone(),
                    display,
                    weapon_reference: prepared.weapon_reference,
                    rest: prepared.rest,
                    simulation: prepared.simulation,
                    normal_sums: vec![Vec3::ZERO; count],
                    rest_surface_normals: prepared.rest_surface_normals,
                    tick: 0,
                    moving: prepared.moving,
                    centred: false,
                });
                self.cdmw_jiggle.preview.playing = self.cdmw_jiggle.preview.play_when_ready;
                self.cdmw_jiggle.preview.feedback.clear();
                self.cdmw_jiggle.preview.last_tick = Instant::now();
            }
            Err(error) => self.cdmw_jiggle.preview.feedback = error,
        }
    }
}
