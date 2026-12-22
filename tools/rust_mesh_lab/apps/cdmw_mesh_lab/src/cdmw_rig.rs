//! Rig inspection stays display-only until the user explicitly selects vertices.

use super::*;

#[path = "cdmw_overlays_host.rs"]
mod host;
use crate::cdmw_ui::{state_bool, state_str, state_u64, value_u32_list};
use egui::Button;

/// Which bones the Active bone list shows.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub(super) enum RigBoneFilter {
    /// Bones this PAC's palette stores weights for: the only bones weights can use.
    #[default]
    Editable,
    /// Every bone of the attached .pab skeleton.
    All,
    /// Bones that influence at least one vertex.
    Weighted,
}

/// Posed positions the host computed for the live pose preview. Display only: the
/// working mesh, selection and every output keep the bind pose.
#[derive(Debug, Default)]
pub(super) struct RigPoseOverlay {
    pub positions: HashMap<(u32, u32), [f32; 3]>,
    pub revision: u64,
    pub key: String,
}

/// The weight diagnostic kinds the selectors offer, with their button labels.
pub(super) const RIG_DIAGNOSTICS: [(&str, &str, &str); 4] = [
    (
        "zero_weight",
        "Zero-Weight",
        "Vertices no bone moves. A PAC vertex needs at least one bone.",
    ),
    (
        "unnormalized",
        "Unnormalized",
        "Vertices whose weights do not add up to 100%.",
    ),
    (
        "over_cap",
        "Over-Cap",
        "Vertices with more bones than their record stores: 6, or 4 on cloth-bound vertices.",
    ),
    (
        "cloth_4slot",
        "Cloth 4-Slot",
        "Cloth-bound vertices. Their record stores four bones, not six.",
    ),
];

/// The Rig page's touch-up weight brush: each finished stroke is one host edit.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum RigBrush {
    Add,
    Subtract,
    Set,
    Smooth,
}

impl RigBrush {
    const fn mode(self) -> &'static str {
        match self {
            Self::Add => "add",
            Self::Subtract => "subtract",
            Self::Set => "set",
            Self::Smooth => "smooth",
        }
    }
}

pub(super) struct RigView {
    pub brush: Option<RigBrush>,
    pub brush_strength: f64,
    pub auto_normalize: bool,
    pub symmetry: bool,
    pub flood_weight: f64,
    pub prune_threshold: f64,
    pub reference_part: Option<u32>,
    pub search: String,
    pub filter: RigBoneFilter,
    /// Clicking a bone point in the viewport makes it the active bone.
    pub pick_bones: bool,
    pose_rotation: [f32; 3],
    pose_rotation_bone: Option<i64>,
    clip_fraction: f32,
    clip_tick: Option<Instant>,
    /// Pause was pressed while a frame was in flight; it is sent when that reply lands.
    pub clip_pause_pending: bool,
    /// CDMW asked for the bind pose (Live Link staging) while a request was in flight; the
    /// pose preview is switched off when that reply lands, and no clip frame is asked for first.
    pub pose_off_pending: bool,
    pub pose: Option<RigPoseOverlay>,
    pub pose_reason: String,
    /// The posed surface is what the display currently shows.
    pub pose_displayed: bool,
    weight_edits: HashMap<(i64, i64, i64), f64>,
    table_page: usize,
    pub show_weights: bool,
    pub available: bool,
    pub reason: String,
    pub weights: HashMap<(u32, u32), f32>,
    influence: Value,
    active_bone: Option<i64>,
    pub overlay_key: Option<(u64, u64, bool)>,
    visible: Option<HashSet<u32>>,
    pub positions: Vec<[f32; 3]>,
    pub colours: Vec<[f32; 4]>,
    uploaded: bool,
}

impl RigView {
    /// Upload this view's colours again on the next paint (another view used the overlay).
    pub fn force_upload(&mut self) {
        self.uploaded = false;
    }
}

impl Default for RigView {
    fn default() -> Self {
        Self {
            brush: None,
            brush_strength: 0.1,
            auto_normalize: true,
            symmetry: false,
            flood_weight: 1.0,
            prune_threshold: 0.01,
            reference_part: None,
            search: String::new(),
            filter: RigBoneFilter::default(),
            pick_bones: false,
            pose_rotation: [0.0; 3],
            pose_rotation_bone: None,
            clip_fraction: 0.0,
            clip_tick: None,
            clip_pause_pending: false,
            pose_off_pending: false,
            pose: None,
            pose_reason: String::new(),
            pose_displayed: false,
            weight_edits: HashMap::new(),
            table_page: 0,
            show_weights: true,
            available: false,
            reason: "Choose a bone to inspect its influence.".to_owned(),
            weights: HashMap::new(),
            influence: Value::Null,
            active_bone: None,
            overlay_key: None,
            visible: None,
            positions: Vec::new(),
            colours: Vec::new(),
            uploaded: false,
        }
    }
}

impl RigView {
    pub fn update(&mut self, state: &Value) {
        let influence = state.get("rig_influence").unwrap_or(&Value::Null);
        let active = state["skeleton"]["selected_bone_index"].as_i64();
        if &self.influence == influence && self.active_bone == active {
            return;
        }
        self.active_bone = active;
        self.influence = influence.clone();
        self.overlay_key = None;
        self.weights.clear();
        self.available = false;
        self.reason = state_str(influence, "reason")
            .unwrap_or("Weight display is unavailable for this mesh.")
            .to_owned();
        if !state_bool(influence, "available") {
            return;
        }
        if active.is_none() || active != influence["bone_index"].as_i64() {
            self.reason = "Waiting for the active bone's weights.".to_owned();
            return;
        }
        let parsed = parse_influence(influence);
        match parsed {
            Some(weights) => {
                self.weights = weights;
                self.available = true;
            }
            None => self.reason = "The host supplied incomplete weight display data.".to_owned(),
        }
    }

    fn prepare(&mut self, mesh: &WorkingMesh, visible: Option<HashSet<u32>>, enabled: bool) {
        let posed = self.pose.as_ref().filter(|_| self.pose_displayed);
        let key = (
            mesh.geometry_revision ^ posed.map_or(0, |pose| pose.revision.rotate_left(17)),
            mesh.topology_generation,
            enabled,
        );
        if self.overlay_key == Some(key) && self.visible == visible {
            return;
        }
        self.positions.clear();
        self.colours.clear();
        if enabled {
            let parts = self
                .weights
                .keys()
                .map(|(part, _)| *part)
                .collect::<HashSet<_>>();
            for (_, face) in mesh.faces() {
                if !parts.contains(&face.submesh)
                    || visible
                        .as_ref()
                        .is_some_and(|shown| !shown.contains(&face.submesh))
                {
                    continue;
                }
                let vertices = face.vertices.map(|handle| mesh.vertex(handle));
                let [Some(a), Some(b), Some(c)] = vertices else {
                    continue;
                };
                for vertex in [a, b, c] {
                    let weight = match vertex.provenance {
                        Provenance::Source { submesh, element } => self
                            .weights
                            .get(&(submesh, element))
                            .copied()
                            .unwrap_or(0.0),
                        Provenance::Generated { .. } => 0.0,
                    };
                    let position = match (posed, vertex.provenance) {
                        (Some(pose), Provenance::Source { submesh, element }) => pose
                            .positions
                            .get(&(submesh, element))
                            .copied()
                            .unwrap_or(vertex.position),
                        _ => vertex.position,
                    };
                    self.positions.push(position);
                    self.colours.push(weight_colour(weight));
                }
            }
        }
        self.overlay_key = Some(key);
        self.visible = visible;
        self.uploaded = false;
    }
}

fn parse_influence(value: &Value) -> Option<HashMap<(u32, u32), f32>> {
    let count = usize::try_from(value["vertex_count"].as_u64()?).ok()?;
    if count > 131_072 {
        return None;
    }
    let mut result = HashMap::with_capacity(count);
    for part in value["parts"].as_array()? {
        let submesh = u32::try_from(part["submesh_index"].as_u64()?).ok()?;
        for row in part["weights"].as_array()? {
            let row = row.as_array()?;
            if row.len() != 2 {
                return None;
            }
            let vertex = u32::try_from(row[0].as_u64()?).ok()?;
            let weight = row[1].as_f64()? as f32;
            if !weight.is_finite()
                || weight <= 0.0
                || weight > 1.0
                || result.insert((submesh, vertex), weight).is_some()
                || result.len() > count
            {
                return None;
            }
        }
    }
    (result.len() == count).then_some(result)
}

/// `{"version": 1, "parts": [{"submesh_index", "positions": [[vertex, x, y, z]]}]}`.
pub(super) fn parse_rig_pose(bytes: &[u8], key: &str) -> Option<RigPoseOverlay> {
    let value: Value = serde_json::from_slice(bytes).ok()?;
    if value["version"].as_u64() != Some(1) {
        return None;
    }
    let mut positions = HashMap::new();
    for part in value["parts"].as_array()? {
        let submesh = u32::try_from(part["submesh_index"].as_u64()?).ok()?;
        for row in part["positions"].as_array()? {
            let row = row.as_array()?;
            if row.len() != 4 {
                return None;
            }
            let vertex = u32::try_from(row[0].as_u64()?).ok()?;
            let point = [
                row[1].as_f64()? as f32,
                row[2].as_f64()? as f32,
                row[3].as_f64()? as f32,
            ];
            if !point.iter().all(|c| c.is_finite())
                || positions.insert((submesh, vertex), point).is_some()
                || positions.len() > 1_048_576
            {
                return None;
            }
        }
    }
    let revision = key.bytes().fold(0xcbf2_9ce4_8422_2325_u64, |hash, byte| {
        (hash ^ u64::from(byte)).wrapping_mul(0x0100_0000_01b3)
    });
    Some(RigPoseOverlay {
        positions,
        revision,
        key: key.to_owned(),
    })
}

/// Bones in hierarchy order with their depth: each parent before its children.
fn hierarchy_order(bones: &[Value]) -> Vec<(usize, usize)> {
    let by_index = bones
        .iter()
        .enumerate()
        .filter_map(|(position, bone)| Some((bone["index"].as_i64()?, position)))
        .collect::<HashMap<_, _>>();
    let mut children: HashMap<usize, Vec<usize>> = HashMap::new();
    let mut roots = Vec::new();
    for (position, bone) in bones.iter().enumerate() {
        match bone["parent_index"]
            .as_i64()
            .and_then(|parent| by_index.get(&parent))
            .filter(|parent| **parent != position)
        {
            Some(parent) => children.entry(*parent).or_default().push(position),
            None => roots.push(position),
        }
    }
    let mut order = Vec::with_capacity(bones.len());
    let mut seen = HashSet::new();
    let mut stack = roots.into_iter().rev().map(|r| (r, 0)).collect::<Vec<_>>();
    while let Some((position, depth)) = stack.pop() {
        if !seen.insert(position) {
            continue;
        }
        order.push((position, depth));
        if let Some(next) = children.get(&position) {
            stack.extend(next.iter().rev().map(|child| (*child, depth + 1)));
        }
    }
    // A cycle leaves bones unvisited: list them at the root level rather than drop them.
    order.extend(
        (0..bones.len())
            .filter(|p| !seen.contains(p))
            .map(|p| (p, 0)),
    );
    order
}

/// A bone passes the list filter. A host that sends no palette fields lists every bone.
fn bone_passes_filter(bone: &Value, filter: RigBoneFilter, legacy: bool) -> bool {
    if legacy {
        return true;
    }
    match filter {
        RigBoneFilter::All => true,
        RigBoneFilter::Editable => state_bool(bone, "in_palette"),
        RigBoneFilter::Weighted => state_u64(bone, "influence_count") > 0,
    }
}

/// A restrained blue-to-gold scale, shared by the surface and its labelled legend.
fn weight_colour(weight: f32) -> [f32; 4] {
    let stops = [[0.10, 0.16, 0.24], [0.10, 0.68, 0.76], [1.0, 0.72, 0.18]];
    let t = weight.clamp(0.0, 1.0) * 2.0;
    let start = usize::from(t > 1.0);
    let fraction = t - start as f32;
    let rgb: [f32; 3] = std::array::from_fn(|i| {
        stops[start][i] * (1.0 - fraction) + stops[start + 1][i] * fraction
    });
    [rgb[0], rgb[1], rgb[2], 0.86]
}

fn file_label(path: &str) -> &str {
    path.rsplit(['/', '\\'])
        .next()
        .filter(|name| !name.is_empty())
        .unwrap_or(path)
}

impl LabApplication {
    fn draw_rig_identity(&self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>, skeleton: &Value) {
        ui.label(RichText::new(crate::localization::tr("Loaded mesh")).strong());
        ui.add(
            egui::Label::new(crate::localization::tr(file_label(&self.source_label))).truncate(),
        )
        .on_hover_text(crate::localization::tr(&self.source_label));
        let parts = skeleton["parts"].as_array().cloned().unwrap_or_default();
        let selected_parts = self.selected_part_indices();
        if !parts.is_empty() {
            crate::localization::collapsing(format!("Loaded parts ({})", parts.len())).show(ui, |ui| {
                egui::ScrollArea::vertical()
                    .id_salt("rig_loaded_parts")
                    .max_height(110.0)
                    .show(ui, |ui| {
                        for part in &parts {
                            let index = state_u64(part, "index") as u32;
                            let name = state_str(part, "name")
                                .filter(|name| !name.is_empty())
                                .map(str::to_owned)
                                .unwrap_or_else(|| format!("Part {index}"));
                            if ui
                                .selectable_label(selected_parts.contains(&index), crate::localization::tr(&name))
                                .on_hover_text(crate::localization::tr(format!(
                                    "{} vertices · {} weighted. Select this Part in the viewport.",
                                    state_u64(part, "vertex_count"),
                                    state_u64(part, "weighted_vertex_count")
                                )))
                                .clicked()
                            {
                                actions.push(UiAction::SetPartSelection(vec![index]));
                            }
                        }
                    });
            });
        }
        let rig = state_str(skeleton, "skeleton_source").unwrap_or("");
        let bone_count = skeleton["bones"].as_array().map_or(0, Vec::len);
        if bone_count > 0 && !rig.is_empty() {
            ui.horizontal(|ui| {
                ui.label(RichText::new(crate::localization::tr("Rig loaded")).strong());
                ui.add(egui::Label::new(crate::localization::tr(file_label(rig))).truncate())
                    .on_hover_text(crate::localization::tr(format!(
                        "{rig}\nAttached automatically from this mesh's dependencies."
                    )));
            });
            ui.small(crate::localization::tr(format!(
                "{} weighted vertices · {bone_count} bones",
                state_u64(skeleton, "weighted_vertex_count")
            )));
        } else {
            ui.colored_label(
                ui.visuals().warn_fg_color,
                crate::localization::tr("No named rig attached"),
            );
        }
    }

    fn draw_rig_inspection(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        skeleton: &Value,
    ) {
        let selected = skeleton["selected_bone_index"].as_i64().unwrap_or(-1);
        if let Some(bone) = skeleton["bones"]
            .as_array()
            .into_iter()
            .flatten()
            .find(|bone| bone["index"].as_i64() == Some(selected))
        {
            let parent = state_str(bone, "parent_name")
                .filter(|name| !name.is_empty())
                .unwrap_or("Root");
            let children = state_u64(bone, "child_count");
            ui.small(crate::localization::tr(format!(
                "Parent: {parent} · {children} {}",
                if children == 1 { "child" } else { "children" }
            )));
        }
        if selected < 0 {
            ui.small(crate::localization::tr(
                "Choose a bone to locate it and see its weights.",
            ));
        } else if self.cdmw_rig.available {
            let part_ids = self
                .cdmw_rig
                .weights
                .keys()
                .map(|(part, _)| *part)
                .collect::<BTreeSet<_>>();
            if self.cdmw_rig.weights.is_empty() {
                ui.small(crate::localization::tr(
                    "This bone has no influence on the loaded mesh.",
                ));
            } else {
                let names = skeleton["parts"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter(|part| part_ids.contains(&(state_u64(part, "index") as u32)))
                    .filter_map(|part| state_str(part, "name"))
                    .collect::<Vec<_>>()
                    .join(", ");
                ui.label(crate::localization::tr(format!(
                    "{} influenced vertices · {} {}",
                    self.cdmw_rig.weights.len(),
                    part_ids.len(),
                    if part_ids.len() == 1 { "part" } else { "parts" }
                )));
                if !names.is_empty() {
                    ui.add(
                        egui::Label::new(RichText::new(crate::localization::tr(&names)).small())
                            .truncate(),
                    )
                    .on_hover_text(crate::localization::tr(&names));
                }
            }
        } else {
            ui.small(crate::localization::tr(&self.cdmw_rig.reason));
        }
        ui.horizontal_wrapped(|ui| {
            ui.add_enabled(self.cdmw_rig.available, egui::Checkbox::new(&mut self.cdmw_rig.show_weights, crate::localization::tr("Weight colours")))
                .on_hover_text(crate::localization::tr("Shows the active bone's influence on the surface. The colours are a preview and do not change the mesh material."));
            ui.add_enabled(!self.skeleton_overlay_lines.is_empty(), egui::Checkbox::new(&mut self.show_bones, crate::localization::tr("Skeleton")))
                .on_hover_text(crate::localization::tr(&self.cdmw_skeleton_overlay_reason))
                .on_disabled_hover_text(crate::localization::tr(&self.cdmw_skeleton_overlay_reason));
        });
        if self.cdmw_rig.show_weights && self.cdmw_rig.available {
            ui.horizontal(|ui| {
                for (weight, label) in [(0.0, "0%"), (0.5, "50%"), (1.0, "100% weight")] {
                    let rgba = weight_colour(weight);
                    let colour = Color32::from_rgb(
                        (rgba[0] * 255.0) as u8,
                        (rgba[1] * 255.0) as u8,
                        (rgba[2] * 255.0) as u8,
                    );
                    let (rect, _) =
                        ui.allocate_exact_size(egui::vec2(12.0, 12.0), egui::Sense::hover());
                    ui.painter().rect_filled(rect, 2.0, colour);
                    ui.small(crate::localization::tr(label));
                }
            });
        }
        let visible_count = self.rig_influenced_vertices().len();
        let has_influence = visible_count > 0;
        if visible_count < self.cdmw_rig.weights.len() {
            ui.weak(crate::localization::tr(format!(
                "{} influenced vertices are in hidden Parts",
                self.cdmw_rig.weights.len() - visible_count
            )));
        }
        ui.horizontal_wrapped(|ui| {
            if ui.add_enabled(self.rig_active_bone().is_some(), Button::new(crate::localization::tr("Frame bone")))
                .on_hover_text(crate::localization::tr("Centre the camera on the labelled bone without changing the edit selection.")).clicked() {
                actions.push(UiAction::FrameRigBone);
            }
            if ui.add_enabled(has_influence, Button::new(crate::localization::tr("Frame influence")))
                .on_hover_text(crate::localization::tr("Fit the visible area controlled by this bone without changing the edit selection.")).clicked() {
                actions.push(UiAction::FrameRigInfluence);
            }
        });
        if ui.add_enabled(has_influence, Button::new(crate::localization::tr("Select influenced vertices")))
            .on_hover_text(crate::localization::tr("Replace the edit selection with all visible vertices whose weight for this bone is greater than zero, including vertices on the back of the mesh."))
            .on_disabled_hover_text(crate::localization::tr("This bone has no resolved influence on visible Parts."))
            .clicked() {
            actions.push(UiAction::SelectRigInfluence);
        }
    }

    fn rig_active_bone(&self) -> Option<&Value> {
        if self.skeleton_overlay_lines.is_empty() {
            return None;
        }
        let skeleton = &self.cdmw_state["skeleton"];
        let selected = skeleton["selected_bone_index"].as_i64()?;
        skeleton["bones"]
            .as_array()?
            .iter()
            .find(|bone| bone["index"].as_i64() == Some(selected))
    }

    fn rig_bone_points(&self) -> Vec<Vec3> {
        let Some(bone) = self.rig_active_bone() else {
            return Vec::new();
        };
        let selected = bone["index"].as_i64();
        let parent = bone["parent_index"].as_i64();
        let mut points = vec![bone_point(bone)];
        let bones = self.cdmw_state["skeleton"]["bones"]
            .as_array()
            .into_iter()
            .flatten();
        points.extend(
            bones
                .clone()
                .filter(|row| row["parent_index"].as_i64() == selected)
                .map(bone_point),
        );
        if points.len() == 1 {
            points.extend(
                bones
                    .filter(|row| row["index"].as_i64() == parent)
                    .map(bone_point),
            );
        }
        points.into_iter().flatten().collect()
    }

    pub(super) fn rig_influenced_vertices(&self) -> HashSet<VertexHandle> {
        let visible = self.cdmw_visible_submeshes();
        self.mesh
            .as_ref()
            .into_iter()
            .flat_map(WorkingMesh::vertices)
            .filter_map(|(handle, vertex)| {
                let Provenance::Source { submesh, element } = vertex.provenance else {
                    return None;
                };
                (self.cdmw_rig.weights.contains_key(&(submesh, element))
                    && visible
                        .as_ref()
                        .is_none_or(|shown| shown.contains(&submesh)))
                .then_some(handle)
            })
            .collect()
    }

    pub(super) fn frame_rig(&mut self, influence: bool) {
        let Some(rectangle) = self.viewport_rect else {
            return;
        };
        let mut points = if influence {
            self.rig_influenced_vertices()
                .into_iter()
                .filter_map(|handle| {
                    self.mesh
                        .as_ref()?
                        .vertex(handle)
                        .map(|v| Vec3::from_array(v.position))
                })
                .collect::<Vec<_>>()
        } else {
            self.rig_bone_points()
        };
        if points.is_empty() {
            return;
        }
        // Keep a point-like helper bone at a useful scale instead of zooming into a speck.
        if points
            .iter()
            .all(|p| p.distance_squared(points[0]) < 1.0e-8)
        {
            let extent = self
                .mesh
                .as_ref()
                .map(|mesh| {
                    mesh.vertices().fold(
                        (Vec3::splat(f32::INFINITY), Vec3::splat(f32::NEG_INFINITY)),
                        |(lo, hi), (_, v)| {
                            let p = Vec3::from_array(v.position);
                            (lo.min(p), hi.max(p))
                        },
                    )
                })
                .map_or(1.0, |(lo, hi)| (hi - lo).length());
            let padding = Vec3::splat((extent * 0.04).max(0.01));
            points.extend([points[0] - padding, points[0] + padding]);
        }
        self.camera
            .frame_positions_in_viewport(points.into_iter(), rectangle);
        self.projection = None;
        self.status = if influence {
            "Camera framed the visible influenced vertices"
        } else {
            "Camera framed the active bone"
        }
        .to_owned();
    }

    pub(super) fn paint_rig_overlay(&mut self, ui: &egui::Ui, rectangle: egui::Rect) {
        self.sync_rig_pose_display();
        self.tick_rig_clip();
        let active = self.cdmw_rail_page == Some(CdmwRailPage::RigWeights);
        let visible = self.cdmw_visible_submeshes();
        // Cloth paint shares the weight overlay while the Cloth page shows it.
        if self.cloth_paint_overlay_active() {
            if let Some(mesh) = &self.mesh {
                self.cdmw_cloth_paint.prepare(mesh, visible);
            }
            if !self.cdmw_cloth_paint.uploaded
                && let Some(renderer) = &mut self.renderer
            {
                match renderer.set_rig_weights(
                    &self.cdmw_cloth_paint.positions,
                    &self.cdmw_cloth_paint.colours,
                ) {
                    Ok(()) => {
                        self.cdmw_cloth_paint.uploaded = true;
                        self.cdmw_rig.force_upload();
                    }
                    Err(error) => self.status = format!("Cloth paint display failed: {error}"),
                }
            }
            return;
        }
        if self.cdmw_cloth_paint.uploaded {
            self.cdmw_cloth_paint.uploaded = false;
            self.cdmw_rig.force_upload();
        }
        if let Some(mesh) = &self.mesh {
            self.cdmw_rig.prepare(
                mesh,
                visible,
                active && self.cdmw_rig.show_weights && self.cdmw_rig.available,
            );
        }
        if !self.cdmw_rig.uploaded
            && let Some(renderer) = &mut self.renderer
        {
            match renderer.set_rig_weights(&self.cdmw_rig.positions, &self.cdmw_rig.colours) {
                Ok(()) => self.cdmw_rig.uploaded = true,
                Err(error) => self.status = format!("Weight display failed: {error}"),
            }
        }
        if !active {
            return;
        }
        if self.cdmw_rig.pick_bones {
            self.paint_rig_pick_points(&ui.painter().with_clip_rect(rectangle), rectangle);
        }
        let Some(bone) = self.rig_active_bone() else {
            return;
        };
        let points = self.rig_bone_points();
        let projected = points
            .first()
            .and_then(|p| self.camera.project(*p, rectangle))
            .filter(|p| p.inside_view);
        let anchor = projected.map(|point| egui::pos2(point.screen.x, point.screen.y));
        let painter = ui.painter().with_clip_rect(rectangle);
        let colour = Color32::from_rgb(255, 195, 90);
        if let Some(anchor) = anchor {
            for other in points
                .iter()
                .skip(1)
                .filter_map(|p| self.camera.project(*p, rectangle))
                .filter(|p| p.inside_view)
            {
                let end = egui::pos2(other.screen.x, other.screen.y);
                painter.line_segment(
                    [anchor, end],
                    Stroke::new(4.5, Color32::from_black_alpha(190)),
                );
                painter.line_segment([anchor, end], Stroke::new(2.0, colour));
            }
            painter.circle_filled(anchor, 6.5, Color32::from_black_alpha(210));
            painter.circle_stroke(anchor, 5.0, Stroke::new(2.0, colour));
        }
        let text = if anchor.is_some() {
            format!(
                "{} · Bone {}",
                state_str(bone, "name").unwrap_or("Bone"),
                state_u64(bone, "index")
            )
        } else {
            format!(
                "{} · outside view · Frame bone",
                state_str(bone, "name").unwrap_or("Bone")
            )
        };
        let galley = painter.layout(
            text,
            egui::TextStyle::Body.resolve(ui.style()),
            colour,
            (rectangle.width() - 40.0).max(40.0),
        );
        let size = galley.size() + egui::vec2(16.0, 10.0);
        let origin = anchor.map_or(rectangle.left_top() + egui::vec2(12.0, 36.0), |anchor| {
            egui::pos2(
                (anchor.x + 15.0)
                    .min(rectangle.right() - size.x - 6.0)
                    .max(rectangle.left() + 6.0),
                (anchor.y - size.y - 10.0).max(rectangle.top() + 36.0),
            )
        });
        let label = egui::Rect::from_min_size(origin, size);
        if let Some(anchor) = anchor {
            painter.line_segment([anchor, label.center_bottom()], Stroke::new(1.0, colour));
        }
        painter.rect_filled(label, 4.0, Color32::from_rgba_unmultiplied(22, 27, 34, 235));
        painter.galley(origin + egui::vec2(8.0, 5.0), galley, colour);
    }
}

fn bone_point(bone: &Value) -> Option<Vec3> {
    let row = bone["position"].as_array()?;
    if row.len() != 3 {
        return None;
    }
    let point = Vec3::new(
        row[0].as_f64()? as f32,
        row[1].as_f64()? as f32,
        row[2].as_f64()? as f32,
    );
    point.is_finite().then_some(point)
}

impl LabApplication {
    pub(super) fn draw_cdmw_rig_weights_page(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
    ) {
        let skeleton = self
            .cdmw_state
            .get("skeleton")
            .cloned()
            .unwrap_or(Value::Null);
        let skinned = state_bool(&skeleton, "skinned");
        let source_weights_available = state_bool(&skeleton, "source_weights_available");
        let weight_capability = skeleton
            .get("weight_edit_capability")
            .cloned()
            .unwrap_or(Value::Null);
        let weight_edit_enabled = state_bool(&weight_capability, "enabled");
        let weight_edit_reason = state_str(&weight_capability, "reason")
            .filter(|reason| !reason.trim().is_empty())
            .unwrap_or("The host did not authorize a safe skin-weight output route");
        let palette_size = state_u64(&weight_capability, "palette_size");
        let selected_bone = skeleton
            .get("selected_bone_index")
            .and_then(Value::as_i64)
            .unwrap_or(-1);
        let bones = skeleton
            .get("bones")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        self.draw_rig_identity(ui, actions, &skeleton);
        ui.separator();
        let label = crate::localization::tr("Active bone");
        let label = crate::cdmw_ui::cdmw_text_width(ui, label, egui::TextStyle::Body)
            + ui.spacing().item_spacing.x;
        crate::localization::combo("Active bone")
            .width((ui.available_width() - label).max(80.0))
            .truncate()
            .height(250.0)
            .close_behavior(egui::PopupCloseBehavior::CloseOnClickOutside)
            .selected_text(crate::localization::tr(
                bones
                    .iter()
                    .find(|bone| bone.get("index").and_then(Value::as_i64) == Some(selected_bone))
                    .and_then(|bone| bone.get("name").and_then(Value::as_str))
                    .map(|name| format!("{selected_bone}: {name}"))
                    .unwrap_or_else(|| "Choose bone".to_owned()),
            ))
            .show_ui(ui, |ui| {
                self.draw_rig_bone_list(ui, actions, &bones, selected_bone)
            });
        self.draw_rig_inspection(ui, actions, &skeleton);
        self.draw_rig_diagnostics(ui, actions);
        self.draw_rig_pose(ui, actions, selected_bone);
        ui.separator();
        ui.label(RichText::new(crate::localization::tr("Edit weights")).strong());
        let count = self
            .mesh
            .as_ref()
            .map_or(0, |mesh| mesh.selection.vertices.len());
        ui.small(crate::localization::tr(if count == 0 {
            "No vertices selected".to_owned()
        } else {
            format!("Edit selection: {count} vertices")
        }));
        if weight_edit_enabled {
            let detail = if state_bool(&weight_capability, "per_asset") {
                crate::localization::tr(
                    "Each source file uses its own PAC bone palette. Weight edits apply only to the explicit vertex selection.",
                )
            } else {
                crate::localization::tr(format!(
                    "{palette_size} PAC palette slots mapped to {} rig bones. Weight edits apply only to the explicit vertex selection.",
                    bones.len()
                ))
            };
            ui.small(crate::localization::tr("Weight editing ready"))
                .on_hover_text(detail);
        } else {
            ui.colored_label(
                ui.visuals().warn_fg_color,
                crate::localization::tr(weight_edit_reason),
            );
        }
        ui.horizontal(|ui| {
            ui.label(crate::localization::tr("Weight step"));
            ui.add(
                crate::cdmw_ui::numeric::value(&mut self.cdmw_weight_step)
                    .speed(0.01)
                    .range(0.001..=1.0),
            );
        });
        let selected_vertices = self
            .mesh
            .as_ref()
            .is_some_and(|mesh| !mesh.selection.vertices.is_empty());
        let selected_part_indices = self.selected_part_indices();
        let selected_parts = !selected_part_indices.is_empty();
        let eligible_submeshes = value_u32_list(&weight_capability, "eligible_submesh_indices")
            .into_iter()
            .collect::<HashSet<_>>();
        let mut selected_target_submeshes =
            selected_part_indices.into_iter().collect::<HashSet<_>>();
        let mut has_unmappable_target = false;
        if let Some(mesh) = &self.mesh {
            for handle in &mesh.selection.vertices {
                match mesh.vertex(*handle).map(|vertex| vertex.provenance) {
                    Some(Provenance::Source { submesh, .. }) => {
                        selected_target_submeshes.insert(submesh);
                    }
                    Some(Provenance::Generated { .. }) | None => has_unmappable_target = true,
                }
            }
        }
        let has_explicit_weight_target = selected_vertices || selected_parts;
        let target_is_eligible = has_explicit_weight_target
            && !has_unmappable_target
            && selected_target_submeshes
                .iter()
                .all(|submesh| eligible_submeshes.contains(submesh));
        let target_reason = if has_unmappable_target {
            "Generated vertices do not have an exact-safe skin-weight target"
        } else if has_explicit_weight_target && !target_is_eligible {
            "The explicit selection includes vertices or Parts outside the exact-safe skin-weight subset"
        } else {
            "Explicitly select target vertices or Parts first"
        };
        if weight_edit_enabled && has_explicit_weight_target && !target_is_eligible {
            ui.colored_label(
                crate::cdmw_ui::cdmw_warning_colour(ui),
                crate::localization::tr(target_reason),
            );
        }
        let can_adjust = weight_edit_enabled
            && target_is_eligible
            && skinned
            && selected_vertices
            && selected_bone >= 0;
        let step = self.cdmw_weight_step;
        ui.horizontal_wrapped(|ui| {
            for (label, delta) in [("Weight -", -step), ("Weight +", step)] {
                if ui
                    .add_enabled(can_adjust, Button::new(crate::localization::tr(label)))
                    .on_disabled_hover_text(crate::localization::tr(if !weight_edit_enabled {
                        weight_edit_reason
                    } else if !target_is_eligible {
                        target_reason
                    } else {
                        "Choose a bone and explicitly select Vertex elements first"
                    }))
                    .clicked()
                {
                    actions.push(UiAction::CdmwCommand {
                        command: "rig_adjust_weight",
                        arguments: json!({"delta": delta}),
                        label,
                    });
                }
            }
            if ui
                .add_enabled(
                    weight_edit_enabled && target_is_eligible && skinned && selected_vertices,
                    Button::new(crate::localization::tr("Normalize Weights")),
                )
                .on_disabled_hover_text(crate::localization::tr(if !weight_edit_enabled {
                    weight_edit_reason
                } else if !target_is_eligible {
                    target_reason
                } else {
                    "Switch Select target to Vertex and explicitly select weighted vertices"
                }))
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "rig_normalize_weights",
                    arguments: json!({}),
                    label: "Normalize weights",
                });
            }
        });
        if ui
            .add_enabled(
                weight_edit_enabled
                    && target_is_eligible
                    && source_weights_available
                    && (selected_vertices || selected_parts),
                Button::new(crate::localization::tr("Transfer from Original")),
            )
            .on_disabled_hover_text(crate::localization::tr(if !weight_edit_enabled {
                weight_edit_reason
            } else if !source_weights_available {
                "The immutable source mesh has no transferable skin weights"
            } else if !target_is_eligible {
                target_reason
            } else {
                "Explicitly select target vertices or Parts first"
            }))
            .clicked()
        {
            actions.push(UiAction::CdmwCommand {
                command: "rig_transfer_weights",
                arguments: json!({}),
                label: "Transfer source weights",
            });
        }
        self.draw_rig_touch_up(
            ui,
            actions,
            &skeleton,
            weight_edit_enabled && skinned,
            weight_edit_enabled && target_is_eligible && skinned && has_explicit_weight_target,
            selected_bone,
        );
        let unnormalized = state_u64(&skeleton, "unnormalized_vertex_count");
        if unnormalized > 0 {
            ui.colored_label(
                crate::cdmw_ui::cdmw_warning_colour(ui),
                crate::localization::tr(format!(
                    "{unnormalized} vertices have unnormalized weights"
                )),
            );
        }
        let selected_weights = skeleton
            .get("selected_vertex_weights")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        if !selected_weights.is_empty() {
            let can_edit =
                weight_edit_enabled && target_is_eligible && skinned && !self.cdmw_busy();
            self.draw_rig_weight_table(ui, actions, &skeleton, &bones, &selected_weights, can_edit);
        }
    }
}

const RIG_TABLE_PAGE: usize = 32;

impl LabApplication {
    fn rig_brush_ready(&self) -> bool {
        self.cdmw_rail_page == Some(CdmwRailPage::RigWeights)
            && self.viewport_tool == ViewportTool::Select
            && self.selection_tool == SelectionTool::Brush
    }

    /// The arguments a finished stroke sends while the Rig touch-up brush is in use.
    pub(super) fn rig_brush_stroke(&self) -> Option<Value> {
        let brush = self.cdmw_rig.brush?;
        self.rig_brush_ready().then(|| {
            json!({
                "mode": brush.mode(),
                "strength": self.cdmw_rig.brush_strength,
                "normalize": self.cdmw_rig.auto_normalize,
                "symmetry": self.cdmw_rig.symmetry,
            })
        })
    }

    pub(super) fn submit_rig_brush_stroke(&mut self, arguments: Value) {
        self.submit_cdmw_command("rig_paint_stroke", arguments, "Paint weights");
    }

    fn set_rig_brush(&mut self, brush: Option<RigBrush>) {
        self.cdmw_rig.brush = brush;
        if brush.is_some() {
            self.disarm_cdmw_pbr_paint();
            self.cancel_active_gesture("Weight brush selected");
            self.cdmw_rig.pick_bones = false;
            self.viewport_tool = ViewportTool::Select;
            self.selection_tool = SelectionTool::Brush;
            self.selection_domain = SelectionDomain::Vertex;
            self.cdmw_orbit_mode = false;
        }
    }

    fn draw_rig_touch_up(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        skeleton: &Value,
        can_paint: bool,
        can_clean: bool,
        selected_bone: i64,
    ) {
        // Another tool or selection mode ends the weight brush.
        if self.cdmw_rig.brush.is_some()
            && (self.viewport_tool != ViewportTool::Select
                || self.selection_tool != SelectionTool::Brush)
        {
            self.cdmw_rig.brush = None;
        }
        let idle = !self.cdmw_busy();
        crate::localization::collapsing("Touch-up and cleanup")
            .default_open(true)
            .show(ui, |ui| {
                ui.small(crate::localization::tr(
                    "For quick fixes. Paint Weights in Blender for heavy painting.",
                ));
                let blocked = self.cdmw_blender_bridge_blocked_reason();
                let bone_name = skeleton["bones"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .find(|bone| bone["index"].as_i64() == Some(selected_bone))
                    .and_then(|bone| state_str(bone, "name"))
                    .unwrap_or("")
                    .to_owned();
                let paint = ui
                    .add_enabled(
                        idle && blocked.is_none(),
                        Button::new(crate::localization::tr("Paint Weights in Blender (Experimental)...")).wrap(),
                    )
                    .on_hover_text(crate::localization::tr(
                        "Open this mesh in Blender through Blender Bridge, in Weight Paint on the active bone. Return it with Blender Bridge's Review and Apply; the PAC palette and 6 / 4-slot checks run again then.",
                    ));
                let paint = match &blocked {
                    Some(reason) => paint.on_disabled_hover_text(reason.as_str()),
                    None => paint,
                };
                if paint.clicked() {
                    actions.push(UiAction::CdmwCommand {
                        command: "blender_bridge_edit",
                        arguments: json!({"start_in": "weight_paint", "bone": bone_name}),
                        label: "Paint Weights in Blender",
                    });
                }
                ui.horizontal_wrapped(|ui| {
                    let current = self.cdmw_rig.brush;
                    for (brush, label, tip) in [
                        (RigBrush::Add, "Add weight", "Drag over the model to raise the active bone's weight."),
                        (RigBrush::Subtract, "Subtract weight", "Drag over the model to lower the active bone's weight."),
                        (RigBrush::Set, "Set weight", "Drag over the model to set the active bone's weight to the strength."),
                        (RigBrush::Smooth, "Smooth weights", "Drag over the model to blend weights with the neighbouring vertices."),
                    ] {
                        let needs_bone = brush != RigBrush::Smooth;
                        let on = current == Some(brush);
                        if ui
                            .add_enabled(
                                idle && can_paint && (!needs_bone || selected_bone >= 0),
                                Button::new(crate::localization::tr(label)).selected(on),
                            )
                            .on_hover_text(crate::localization::tr(tip))
                            .on_disabled_hover_text(crate::localization::tr(if needs_bone && selected_bone < 0 {
                                "Choose a bone first."
                            } else {
                                "Weight editing is not available for this mesh."
                            }))
                            .clicked()
                        {
                            self.set_rig_brush(if on { None } else { Some(brush) });
                        }
                    }
                });
                if self.cdmw_rig.brush.is_some() {
                    ui.add(
                        crate::cdmw_ui::numeric::slider(&mut self.brush_radius, 4.0..=240.0)
                            .text(crate::localization::tr("Brush size px")),
                    );
                    ui.weak(crate::localization::tr("Each stroke is one Undo step."));
                }
                ui.add(
                    crate::cdmw_ui::numeric::slider(&mut self.cdmw_rig.brush_strength, 0.01..=1.0)
                        .text(crate::localization::tr("Brush strength")),
                );
                ui.horizontal_wrapped(|ui| {
                    ui.checkbox(&mut self.cdmw_rig.auto_normalize, crate::localization::tr("Auto-Normalize"))
                        .on_hover_text(crate::localization::tr(
                            "Keep the active bone's value and share the rest among the other bones. Off: rescale every bone together. Weights always add up to 100%.",
                        ));
                    ui.checkbox(&mut self.cdmw_rig.symmetry, crate::localization::tr("L ↔ R symmetry"))
                        .on_hover_text(crate::localization::tr(
                            "Paint the mirrored vertices with the mirrored bone too. Refused when the mirrored bone is not in this PAC's palette.",
                        ));
                });
                ui.separator();
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .add_enabled(idle && can_clean, Button::new(crate::localization::tr("Smooth Selected")))
                        .on_hover_text(crate::localization::tr("Blend the selected vertices' weights with their neighbours."))
                        .clicked()
                    {
                        actions.push(UiAction::CdmwCommand {
                            command: "rig_smooth_weights",
                            arguments: json!({"strength": self.cdmw_rig.brush_strength.max(0.05), "iterations": 1}),
                            label: "Smooth weights",
                        });
                    }
                    if ui
                        .add_enabled(idle && can_clean && selected_bone >= 0, Button::new(crate::localization::tr("Set / Flood")))
                        .on_hover_text(crate::localization::tr("Give the selected vertices the flood weight for the active bone."))
                        .clicked()
                    {
                        actions.push(UiAction::CdmwCommand {
                            command: "rig_set_weight",
                            arguments: json!({"weight": self.cdmw_rig.flood_weight, "normalize": self.cdmw_rig.auto_normalize}),
                            label: "Flood weight",
                        });
                    }
                    ui.add(
                        crate::cdmw_ui::numeric::value(&mut self.cdmw_rig.flood_weight)
                            .speed(0.01)
                            .range(0.0..=1.0),
                    )
                    .on_hover_text(crate::localization::tr("Flood weight"));
                });
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .add_enabled(idle && can_clean, Button::new(crate::localization::tr("Prune Tiny")))
                        .on_hover_text(crate::localization::tr(
                            "Remove influences below the threshold and renormalize. Each vertex keeps at least one bone.",
                        ))
                        .clicked()
                    {
                        actions.push(UiAction::CdmwCommand {
                            command: "rig_prune_weights",
                            arguments: json!({"threshold": self.cdmw_rig.prune_threshold}),
                            label: "Prune tiny weights",
                        });
                    }
                    ui.add(
                        crate::cdmw_ui::numeric::value(&mut self.cdmw_rig.prune_threshold)
                            .speed(0.001)
                            .range(0.0..=0.5),
                    )
                    .on_hover_text(crate::localization::tr("Prune threshold"));
                });
                ui.horizontal_wrapped(|ui| {
                    for (direction, label, tip) in [
                        ("l_to_r", "Mirror L → R", "Copy the left side's weights onto the selected right-side vertices, with left bones swapped for right."),
                        ("r_to_l", "Mirror R → L", "Copy the right side's weights onto the selected left-side vertices, with right bones swapped for left."),
                    ] {
                        if ui
                            .add_enabled(idle && can_clean, Button::new(crate::localization::tr(label)))
                            .on_hover_text(crate::localization::tr(tip))
                            .clicked()
                        {
                            actions.push(UiAction::CdmwCommand {
                                command: "rig_mirror_weights",
                                arguments: json!({"direction": direction}),
                                label: "Mirror weights",
                            });
                        }
                    }
                });
                let parts = skeleton["parts"].as_array().cloned().unwrap_or_default();
                let weighted = parts
                    .iter()
                    .filter(|part| state_u64(part, "weighted_vertex_count") > 0)
                    .collect::<Vec<_>>();
                if weighted.len() > 1 {
                    let name_of = |index: u32| {
                        weighted
                            .iter()
                            .find(|part| state_u64(part, "index") as u32 == index)
                            .and_then(|part| state_str(part, "name"))
                            .filter(|name| !name.is_empty())
                            .map(str::to_owned)
                            .unwrap_or_else(|| format!("Part {index}"))
                    };
                    ui.horizontal_wrapped(|ui| {
                        crate::localization::combo("Reference Part")
                            .selected_text(crate::localization::tr(
                                self.cdmw_rig
                                    .reference_part
                                    .map_or_else(|| "Choose a Part".to_owned(), name_of),
                            ))
                            .show_ui(ui, |ui| {
                                for part in &weighted {
                                    let index = state_u64(part, "index") as u32;
                                    ui.selectable_value(
                                        &mut self.cdmw_rig.reference_part,
                                        Some(index),
                                        crate::localization::tr(name_of(index)),
                                    );
                                }
                            });
                        if ui
                            .add_enabled(
                                idle && can_clean && self.cdmw_rig.reference_part.is_some(),
                                Button::new(crate::localization::tr("Transfer from Reference")),
                            )
                            .on_hover_text(crate::localization::tr(
                                "Copy weights onto the selection from the nearest surface of another open Part, such as the body under a garment. Bones are matched by name; bones this PAC's palette lacks are dropped.",
                            ))
                            .clicked()
                            && let Some(part) = self.cdmw_rig.reference_part
                        {
                            actions.push(UiAction::CdmwCommand {
                                command: "rig_transfer_reference_weights",
                                arguments: json!({"source_part": part}),
                                label: "Transfer weights from reference",
                            });
                        }
                    });
                }
                // A donor outside this document: a game PAC made for the same skeleton.
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .add_enabled(
                            idle && can_clean,
                            Button::new(crate::localization::tr("Donor PAC from Game Archives...")),
                        )
                        .on_hover_text(crate::localization::tr(
                            "Copy weights onto the selection from the nearest surface of a PAC in the loaded game archives, such as a body made for this skeleton. Bones are matched by name; bones this PAC's palette lacks are dropped.",
                        ))
                        .clicked()
                    {
                        actions.push(UiAction::CdmwCommand {
                            command: "rig_transfer_reference_weights",
                            arguments: json!({"source": "archive"}),
                            label: "Transfer weights from donor PAC",
                        });
                    }
                    if ui
                        .add_enabled(idle && can_clean, Button::new(crate::localization::tr("Donor PAC File...")))
                        .on_hover_text(crate::localization::tr(
                            "The same transfer from an extracted .pac file on disk, made for this skeleton.",
                        ))
                        .clicked()
                    {
                        actions.push(UiAction::ChooseCdmwRigDonor);
                    }
                });
            });
    }

    fn draw_rig_bone_list(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        bones: &[Value],
        selected_bone: i64,
    ) {
        let legacy = !bones.iter().any(|bone| bone.get("in_palette").is_some());
        if !legacy {
            ui.horizontal_wrapped(|ui| {
                for (filter, label, tip) in [
                    (RigBoneFilter::Editable, "Editable (In PAC Palette)", "Bones this PAC stores weights for. Only these can be weighted here."),
                    (RigBoneFilter::All, "All .pab Bones", "Every bone of the attached skeleton, with the reason a bone cannot be weighted."),
                    (RigBoneFilter::Weighted, "Weighted Only", "Bones that move at least one vertex of this mesh."),
                ] {
                    ui.selectable_value(&mut self.cdmw_rig.filter, filter, crate::localization::tr(label))
                        .on_hover_text(crate::localization::tr(tip));
                }
            });
        }
        ui.add(
            egui::TextEdit::singleline(&mut self.cdmw_rig.search)
                .hint_text(crate::localization::tr("Search bones"))
                .desired_width(f32::INFINITY),
        );
        let filter = self.cdmw_rig.search.trim().to_lowercase();
        let mut matches = 0;
        for (position, depth) in hierarchy_order(bones) {
            let bone = &bones[position];
            if !bone_passes_filter(bone, self.cdmw_rig.filter, legacy) {
                continue;
            }
            let index = bone.get("index").and_then(Value::as_i64).unwrap_or(-1);
            let name = bone.get("name").and_then(Value::as_str).unwrap_or("Bone");
            if !format!("{index} {name}").to_lowercase().contains(&filter) {
                continue;
            }
            matches += 1;
            ui.horizontal(|ui| {
                ui.add_space((depth.min(24) as f32) * 8.0);
                let mut row = ui.selectable_label(
                    index == selected_bone,
                    crate::localization::tr(format!("{index}: {name}")),
                );
                if !legacy {
                    if state_bool(bone, "in_palette") {
                        // A worn set's pieces store the bone in different slots: none is shown.
                        if let Some(slot) = bone["palette_slot"].as_i64().filter(|slot| *slot >= 0)
                        {
                            ui.weak(crate::localization::tr(format!("Slot {slot}")));
                        }
                        let count = state_u64(bone, "influence_count");
                        if count > 0 {
                            ui.weak(crate::localization::tr(format!("{count} v")));
                        }
                    } else {
                        let reason = state_str(bone, "palette_reason")
                            .unwrap_or("Not in this PAC's palette.");
                        ui.weak(crate::localization::tr("not in PAC"))
                            .on_hover_text(crate::localization::tr(reason));
                        row = row.on_hover_text(crate::localization::tr(reason));
                    }
                }
                if row.clicked() {
                    actions.push(UiAction::CdmwCommand {
                        command: "rig_select_bone",
                        arguments: json!({"bone_index": index}),
                        label: "Select rig bone",
                    });
                    ui.close();
                }
            });
        }
        if matches == 0 {
            ui.weak(crate::localization::tr("No matching bones"));
        }
    }

    fn draw_rig_diagnostics(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let diagnostics = self
            .cdmw_state
            .get("rig_diagnostics")
            .cloned()
            .unwrap_or(Value::Null);
        if !state_bool(&diagnostics, "available") {
            return;
        }
        ui.horizontal_wrapped(|ui| {
            ui.add(
                egui::Checkbox::new(&mut self.cdmw_rig.pick_bones, crate::localization::tr("Pick bones in viewport")),
            )
            .on_hover_text(crate::localization::tr(
                "Click a bone point in the viewport to make it the active bone. Turn this off to select vertices again.",
            ));
        });
        ui.label(RichText::new(crate::localization::tr("Weight diagnostics")).strong());
        ui.horizontal_wrapped(|ui| {
            for (kind, label, tip) in RIG_DIAGNOSTICS {
                let count = state_u64(&diagnostics["kinds"][kind], "count");
                if ui
                    .add_enabled(
                        count > 0,
                        Button::new(crate::localization::tr(format!("{label} ({count})"))),
                    )
                    .on_hover_text(crate::localization::tr(tip))
                    .on_disabled_hover_text(crate::localization::tr(tip))
                    .clicked()
                {
                    actions.push(UiAction::SelectRigDiagnostic(kind));
                }
            }
        });
        if state_bool(&diagnostics, "truncated") {
            ui.weak(crate::localization::tr(
                "Some diagnostic lists are longer than the display limit; selecting one selects the first part of it.",
            ));
        }
    }

    /// The vertices of one diagnostic kind, as the editor's own handles.
    pub(super) fn rig_diagnostic_vertices(&self, kind: &str) -> HashSet<VertexHandle> {
        let mut wanted = HashSet::new();
        for part in self.cdmw_state["rig_diagnostics"]["kinds"][kind]["parts"]
            .as_array()
            .into_iter()
            .flatten()
        {
            let Some(submesh) = part["submesh_index"]
                .as_u64()
                .and_then(|v| u32::try_from(v).ok())
            else {
                continue;
            };
            for vertex in part["vertices"].as_array().into_iter().flatten() {
                if let Some(vertex) = vertex.as_u64().and_then(|v| u32::try_from(v).ok()) {
                    wanted.insert((submesh, vertex));
                }
            }
        }
        let visible = self.cdmw_visible_submeshes();
        self.mesh
            .as_ref()
            .into_iter()
            .flat_map(WorkingMesh::vertices)
            .filter_map(|(handle, vertex)| match vertex.provenance {
                Provenance::Source { submesh, element }
                    if wanted.contains(&(submesh, element))
                        && visible
                            .as_ref()
                            .is_none_or(|shown| shown.contains(&submesh)) =>
                {
                    Some(handle)
                }
                _ => None,
            })
            .collect()
    }

    fn draw_rig_pose(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        selected_bone: i64,
    ) {
        let pose = self
            .cdmw_state
            .get("rig_pose")
            .cloned()
            .unwrap_or(Value::Null);
        if pose.is_null() {
            return;
        }
        ui.separator();
        ui.label(RichText::new(crate::localization::tr("Pose test")).strong());
        if !state_bool(&pose, "available") {
            ui.small(crate::localization::tr(
                state_str(&pose, "reason").unwrap_or("Pose preview is unavailable."),
            ));
            return;
        }
        let idle = !self.cdmw_busy();
        let mut enabled = state_bool(&pose, "enabled");
        if ui
            .add_enabled(idle, egui::Checkbox::new(&mut enabled, crate::localization::tr("Pose preview")))
            .on_hover_text(crate::localization::tr(
                "Shows the mesh bent by the pose, to test the weights. The pose is never saved: Finish and every export keep the bind pose.",
            ))
            .changed()
        {
            actions.push(UiAction::CdmwCommand {
                command: "rig_pose_preview",
                arguments: json!({"enabled": enabled}),
                label: "Pose preview",
            });
        }
        ui.horizontal_wrapped(|ui| {
            ui.small(crate::localization::tr("Test poses"));
            let active = state_str(&pose, "active_pose").unwrap_or("").to_owned();
            for name in pose["poses"].as_array().into_iter().flatten().filter_map(Value::as_str) {
                if ui
                    .add_enabled(idle, Button::new(crate::localization::tr(name)).selected(active == name))
                    .on_hover_text(crate::localization::tr("A built-in test pose with the same name and rules as Blender Bridge's. Here it is always the rule-based version, not a frame sampled from a game clip."))
                    .clicked()
                {
                    actions.push(UiAction::CdmwCommand {
                        command: "rig_pose_apply_preset",
                        arguments: json!({"pose": name}),
                        label: "Apply test pose",
                    });
                }
            }
        });
        if selected_bone >= 0 {
            if self.cdmw_rig.pose_rotation_bone != Some(selected_bone)
                || !ui.ctx().egui_is_using_pointer()
            {
                let host = pose["selected_rotation"]
                    .as_array()
                    .cloned()
                    .unwrap_or_default();
                for axis in 0..3 {
                    self.cdmw_rig.pose_rotation[axis] =
                        host.get(axis).and_then(Value::as_f64).unwrap_or(0.0) as f32;
                }
                self.cdmw_rig.pose_rotation_bone = Some(selected_bone);
            }
            let mut commit = false;
            for (axis, label) in ["Turn X", "Turn Y", "Turn Z"].into_iter().enumerate() {
                let response = ui.add_enabled(
                    idle,
                    egui::Slider::new(&mut self.cdmw_rig.pose_rotation[axis], -180.0..=180.0)
                        .suffix("°")
                        .text(crate::localization::tr(label)),
                );
                commit |= response.drag_stopped() || (response.changed() && !response.dragged());
            }
            if commit {
                actions.push(UiAction::CdmwCommand {
                    command: "rig_pose_set_rotation",
                    arguments: json!({"rotation": self.cdmw_rig.pose_rotation}),
                    label: "Turn bone",
                });
            }
        } else {
            ui.small(crate::localization::tr("Choose a bone to turn it."));
        }
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(
                    idle && selected_bone >= 0,
                    Button::new(crate::localization::tr("Reset bone")),
                )
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "rig_pose_reset",
                    arguments: json!({"scope": "bone"}),
                    label: "Reset bone",
                });
            }
            if ui
                .add_enabled(
                    idle,
                    Button::new(crate::localization::tr("Reset all poses")),
                )
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "rig_pose_reset",
                    arguments: json!({"scope": "all"}),
                    label: "Reset all poses",
                });
            }
        });
        let clip = &pose["clip"];
        ui.horizontal_wrapped(|ui| {
            if ui
                .add_enabled(idle, Button::new(crate::localization::tr("Load .paa clip...")))
                .on_hover_text(crate::localization::tr(
                    "Play an extracted game animation (.paa) on this rig to test the weights in motion.",
                ))
                .clicked()
            {
                actions.push(UiAction::ChooseCdmwRigClip);
            }
            if ui
                .add_enabled(idle, Button::new(crate::localization::tr("From Game Archives...")))
                .on_hover_text(crate::localization::tr(
                    "Choose a .paa clip straight from the loaded game archives, without extracting it.",
                ))
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "rig_clip_load",
                    arguments: json!({"source": "archive"}),
                    label: "Load clip from game archives",
                });
            }
            if state_bool(clip, "loaded") {
                let playing = state_bool(clip, "playing") && !self.cdmw_rig.clip_pause_pending;
                let (label, value) = if playing { ("Pause", false) } else { ("Play", true) };
                // Pause stays available while a playing clip's next frame is in flight.
                let can_press = state_bool(clip, "ready") && (idle || playing);
                if ui
                    .add_enabled(can_press, Button::new(crate::localization::tr(label)))
                    .clicked()
                {
                    if idle {
                        actions.push(UiAction::CdmwCommand {
                            command: "rig_clip_playback",
                            arguments: json!({"playing": value}),
                            label: "Clip playback",
                        });
                    } else {
                        self.cdmw_rig.clip_pause_pending = true;
                    }
                }
                if ui.add_enabled(idle, Button::new(crate::localization::tr("Clear clip"))).clicked() {
                    actions.push(UiAction::CdmwCommand {
                        command: "rig_clip_clear",
                        arguments: json!({}),
                        label: "Clear clip",
                    });
                }
            }
        });
        if state_bool(clip, "loaded") {
            let duration = clip["duration_seconds"].as_f64().unwrap_or(0.0);
            let time = clip["time_seconds"].as_f64().unwrap_or(0.0);
            if !ui.ctx().egui_is_using_pointer() {
                self.cdmw_rig.clip_fraction = if duration > 0.0 {
                    (time / duration).clamp(0.0, 1.0) as f32
                } else {
                    0.0
                };
            }
            ui.small(crate::localization::tr(format!(
                "{} · {time:.2} / {duration:.2} s",
                state_str(clip, "source").unwrap_or("Clip")
            )));
            let response = ui.add_enabled(
                idle && state_bool(clip, "ready"),
                egui::Slider::new(&mut self.cdmw_rig.clip_fraction, 0.0..=1.0)
                    .show_value(false)
                    .text(crate::localization::tr("Scrub")),
            );
            if response.drag_stopped() || (response.changed() && !response.dragged()) {
                actions.push(UiAction::CdmwCommand {
                    command: "rig_clip_scrub",
                    arguments: json!({"fraction": self.cdmw_rig.clip_fraction}),
                    label: "Scrub clip",
                });
            }
            for blocker in clip["blockers"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
            {
                ui.weak(crate::localization::tr(blocker));
            }
        }
        if let Some(reason) = state_str(&pose, "reason").filter(|reason| !reason.is_empty()) {
            ui.small(crate::localization::tr(reason));
        }
        if !self.cdmw_rig.pose_reason.is_empty() {
            ui.colored_label(
                ui.visuals().warn_fg_color,
                crate::localization::tr(&self.cdmw_rig.pose_reason),
            );
        }
        if self.cdmw_rig.pose_displayed {
            ui.weak(crate::localization::tr(
                "Showing the posed mesh. Selection and edits still use the bind pose, and Finish keeps it.",
            ));
        }
    }

    /// While a clip plays on the Rig page, ask the host for the next frame when idle.
    pub(super) fn tick_rig_clip(&mut self) {
        if self.cdmw_rig.pose_off_pending {
            if self.cdmw_busy() {
                self.egui_context
                    .request_repaint_after(std::time::Duration::from_millis(50));
                return;
            }
            self.cdmw_rig.pose_off_pending = false;
            self.cdmw_rig.clip_pause_pending = false;
            self.cdmw_rig.clip_tick = None;
            self.submit_cdmw_command(
                "rig_pose_preview",
                json!({"enabled": false}),
                "Pose preview",
            );
            return;
        }
        let playing = state_bool(&self.cdmw_state["rig_pose"]["clip"], "playing");
        if !playing {
            self.cdmw_rig.clip_tick = None;
            self.cdmw_rig.clip_pause_pending = false;
            return;
        }
        if self.cdmw_rail_page != Some(CdmwRailPage::RigWeights) {
            return;
        }
        // Keep frames coming without pointer input while the clip plays.
        self.egui_context
            .request_repaint_after(std::time::Duration::from_millis(50));
        if self.cdmw_busy() {
            return;
        }
        if self.cdmw_rig.clip_pause_pending {
            self.cdmw_rig.clip_pause_pending = false;
            self.cdmw_rig.clip_tick = None;
            self.submit_cdmw_command(
                "rig_clip_playback",
                json!({"playing": false}),
                "Clip playback",
            );
            return;
        }
        let now = Instant::now();
        let Some(last) = self.cdmw_rig.clip_tick else {
            self.cdmw_rig.clip_tick = Some(now);
            return;
        };
        let seconds = now.duration_since(last).as_secs_f64();
        if seconds < 0.15 {
            return;
        }
        self.cdmw_rig.clip_tick = Some(now);
        self.submit_cdmw_command(
            "rig_clip_step",
            json!({"seconds": seconds.min(0.5)}),
            "Play clip",
        );
    }

    /// Take the host's posed positions (or their absence) after a state arrives.
    pub(super) fn refresh_cdmw_rig_pose(&mut self) {
        let wanted = self.cdmw_state["rig_pose"]["file"]["sha256"]
            .as_str()
            .map(str::to_owned);
        let current = self.cdmw_rig.pose.as_ref().map(|pose| pose.key.clone());
        if wanted == current {
            return;
        }
        self.cdmw_rig.pose_reason.clear();
        self.cdmw_rig.pose = match (&wanted, &self.cdmw_bridge) {
            (Some(key), Some(bridge)) => match bridge.read_rig_pose(&self.cdmw_state) {
                Ok(bytes) => {
                    let parsed = parse_rig_pose(&bytes, key);
                    if parsed.is_none() {
                        self.cdmw_rig.pose_reason =
                            "The host sent an unreadable pose preview.".to_owned();
                    }
                    parsed
                }
                Err(error) => {
                    self.cdmw_rig.pose_reason = format!("Pose preview could not be read: {error}");
                    None
                }
            },
            _ => None,
        };
        self.cdmw_rig.overlay_key = None;
        self.sync_rig_pose_display();
    }

    fn rig_pose_wanted(&self) -> bool {
        self.cdmw_rig.pose.is_some()
            && self.cdmw_rail_page == Some(CdmwRailPage::RigWeights)
            && !self.cdmw_pbr_paint.is_painting_active()
            && state_bool(&self.cdmw_state["rig_pose"], "enabled")
    }

    /// Show the posed surface on the Rig page only, the bind pose everywhere else.
    pub(super) fn sync_rig_pose_display(&mut self) {
        let wanted = self.rig_pose_wanted();
        if wanted != self.cdmw_rig.pose_displayed || wanted {
            let changed = wanted != self.cdmw_rig.pose_displayed;
            self.cdmw_rig.pose_displayed = wanted;
            if changed || self.cdmw_rig.overlay_key.is_none() {
                self.cdmw_rig.overlay_key = None;
                self.refresh_cdmw_mesh_display();
            }
        }
    }

    /// The draw snapshot with posed positions in place of the bind pose, while shown.
    pub(super) fn cdmw_rig_posed_snapshot(
        &self,
        mut snapshot: cdmw_mesh::DrawSnapshot,
        visible: Option<&HashSet<u32>>,
    ) -> cdmw_mesh::DrawSnapshot {
        let (Some(pose), Some(mesh)) = (self.cdmw_rig.pose.as_ref(), self.mesh.as_ref()) else {
            return snapshot;
        };
        if !self.cdmw_rig.pose_displayed {
            return snapshot;
        }
        let elements = visible.map(|shown| mesh.element_handles_for_submeshes(shown));
        let mut posed = Vec::with_capacity(snapshot.positions.len());
        for (handle, vertex) in mesh.vertices() {
            if elements
                .as_ref()
                .is_some_and(|items| !items.vertices.contains(&handle))
            {
                continue;
            }
            posed.push(match vertex.provenance {
                Provenance::Source { submesh, element } => pose
                    .positions
                    .get(&(submesh, element))
                    .copied()
                    .unwrap_or(vertex.position),
                Provenance::Generated { .. } => vertex.position,
            });
        }
        if posed.len() != snapshot.positions.len() {
            return snapshot;
        }
        snapshot.positions = posed;
        snapshot.normals =
            recompute_pose_normals(&snapshot.positions, &snapshot.indices, &snapshot.normals);
        snapshot.draw_revision = snapshot.draw_revision.wrapping_add(pose.revision | 1);
        snapshot
    }

    /// Pick the bone nearest the click; true when the Rig page took the event.
    pub(super) fn handle_rig_pick_pointer(
        &mut self,
        event: &ViewportPointerEvent,
        rectangle: egui::Rect,
    ) -> bool {
        if !self.cdmw_rig.pick_bones || self.cdmw_rail_page != Some(CdmwRailPage::RigWeights) {
            return false;
        }
        let ViewportPointerEvent::PrimaryPressed(point) = *event else {
            return matches!(
                event,
                ViewportPointerEvent::PrimaryMoved(_) | ViewportPointerEvent::PrimaryReleased(_)
            );
        };
        if let Some(index) = self.rig_bone_at(point, rectangle) {
            self.handle_actions(vec![UiAction::CdmwCommand {
                command: "rig_select_bone",
                arguments: json!({"bone_index": index}),
                label: "Select rig bone",
            }]);
        } else {
            self.status = "No bone point under the pointer".to_owned();
        }
        true
    }

    /// The listed bone whose point projects nearest `point`, within 14 px.
    pub(super) fn rig_bone_at(&self, point: Vec2, rectangle: egui::Rect) -> Option<i64> {
        let bones = self.cdmw_state["skeleton"]["bones"].as_array()?;
        let legacy = !bones.iter().any(|bone| bone.get("in_palette").is_some());
        bones
            .iter()
            .filter(|bone| bone_passes_filter(bone, self.cdmw_rig.filter, legacy))
            .filter_map(|bone| {
                let projected = self.camera.project(bone_point(bone)?, rectangle)?;
                let distance = Vec2::new(projected.screen.x, projected.screen.y).distance(point);
                (projected.inside_view && distance <= 14.0)
                    .then(|| (bone["index"].as_i64(), distance))
            })
            .filter_map(|(index, distance)| Some((index?, distance)))
            .min_by(|a, b| a.1.total_cmp(&b.1))
            .map(|(index, _)| index)
    }

    fn paint_rig_pick_points(&self, painter: &egui::Painter, rectangle: egui::Rect) {
        let Some(bones) = self.cdmw_state["skeleton"]["bones"].as_array() else {
            return;
        };
        let legacy = !bones.iter().any(|bone| bone.get("in_palette").is_some());
        for bone in bones
            .iter()
            .filter(|bone| bone_passes_filter(bone, self.cdmw_rig.filter, legacy))
        {
            if let Some(projected) = bone_point(bone)
                .and_then(|p| self.camera.project(p, rectangle))
                .filter(|p| p.inside_view)
            {
                let centre = egui::pos2(projected.screen.x, projected.screen.y);
                painter.circle_filled(centre, 3.5, Color32::from_black_alpha(200));
                painter.circle_filled(centre, 2.2, Color32::from_rgb(120, 200, 255));
            }
        }
    }

    fn draw_rig_weight_table(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        skeleton: &Value,
        bones: &[Value],
        selected_weights: &[Value],
        can_edit: bool,
    ) {
        let bone_names = bones
            .iter()
            .filter_map(|bone| {
                Some((
                    bone.get("index")?.as_i64()?,
                    bone.get("name")?.as_str()?.to_owned(),
                ))
            })
            .collect::<HashMap<_, _>>();
        crate::localization::collapsing("Selected vertex weights").show(ui, |ui| {
            let pages = selected_weights.len().div_ceil(RIG_TABLE_PAGE).max(1);
            self.cdmw_rig.table_page = self.cdmw_rig.table_page.min(pages - 1);
            if pages > 1 {
                ui.horizontal(|ui| {
                    if ui
                        .add_enabled(
                            self.cdmw_rig.table_page > 0,
                            Button::new(crate::localization::tr("Previous")),
                        )
                        .clicked()
                    {
                        self.cdmw_rig.table_page -= 1;
                    }
                    ui.small(crate::localization::tr(format!(
                        "Page {} of {pages}",
                        self.cdmw_rig.table_page + 1
                    )));
                    if ui
                        .add_enabled(
                            self.cdmw_rig.table_page + 1 < pages,
                            Button::new(crate::localization::tr("Next")),
                        )
                        .clicked()
                    {
                        self.cdmw_rig.table_page += 1;
                    }
                });
            }
            if can_edit {
                ui.weak(crate::localization::tr(
                    "Type a weight to set it; the other bones of that vertex share the rest.",
                ));
            }
            egui::ScrollArea::vertical()
                .id_salt("rig_vertex_weight_table")
                .max_height(260.0)
                .show(ui, |ui| {
                    let first = self.cdmw_rig.table_page * RIG_TABLE_PAGE;
                    for row in selected_weights.iter().skip(first).take(RIG_TABLE_PAGE) {
                        self.draw_rig_weight_row(ui, actions, row, &bone_names, can_edit);
                    }
                });
            if state_bool(skeleton, "selected_weights_truncated") {
                ui.small(crate::localization::tr(
                    "Additional selected weight rows are hidden by the bounded host summary",
                ));
            }
        });
    }

    fn draw_rig_weight_row(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        row: &Value,
        bone_names: &HashMap<i64, String>,
        can_edit: bool,
    ) {
        let submesh = row
            .get("submesh_index")
            .and_then(Value::as_i64)
            .unwrap_or(-1);
        let vertex = row
            .get("vertex_index")
            .and_then(Value::as_i64)
            .unwrap_or(-1);
        let mapped = row
            .get("influences")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_array)
            .filter_map(|influence| {
                let bone = influence.first()?.as_i64()?;
                let weight = influence.get(1)?.as_f64()?;
                (weight.is_finite() && weight > 0.0).then_some((bone, weight))
            })
            .collect::<Vec<_>>();
        let influences_resolved = row
            .get("influences_resolved")
            .and_then(Value::as_bool)
            .unwrap_or(!mapped.is_empty());
        let influence_labels = if influences_resolved {
            mapped
                .iter()
                .map(|(bone, weight)| {
                    let name = bone_names
                        .get(bone)
                        .cloned()
                        .unwrap_or_else(|| format!("Bone {bone}"));
                    (name, *weight)
                })
                .collect::<Vec<_>>()
        } else {
            row.get("influence_labels")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(Value::as_array)
                .filter_map(|influence| {
                    let label = influence.first()?.as_str()?.to_owned();
                    let weight = influence.get(1)?.as_f64()?;
                    (weight.is_finite() && weight > 0.0).then_some((label, weight))
                })
                .collect::<Vec<_>>()
        };
        let mut influence_text = influence_labels
            .iter()
            .take(3)
            .map(|(label, weight)| format!("{label} {weight:.3}"))
            .collect::<Vec<_>>()
            .join(", ");
        if influence_labels.len() > 3 {
            influence_text.push_str(&format!(" +{}", influence_labels.len() - 3));
        }
        if influence_text.is_empty() {
            influence_text = if influences_resolved {
                "No weighted influences".to_owned()
            } else {
                "No resolved influence labels".to_owned()
            };
        }
        let total = row
            .get("total_weight")
            .and_then(Value::as_f64)
            .filter(|weight| weight.is_finite())
            .unwrap_or(0.0);
        let label = format!("SM {submesh} · V {vertex} · {influence_text} · Σ {total:.3}");
        ui.horizontal_wrapped(|ui| {
            if row.get("invalid").and_then(Value::as_bool) == Some(true) {
                ui.colored_label(
                    crate::cdmw_ui::cdmw_error_colour(ui),
                    crate::localization::tr(label),
                );
            } else {
                ui.small(crate::localization::tr(label));
            }
            if let Some(capacity) = row.get("capacity").and_then(Value::as_u64) {
                ui.weak(crate::localization::tr(format!("cap {capacity}")))
                    .on_hover_text(crate::localization::tr(if capacity == 4 {
                        "Cloth-bound vertex: its record stores four bones."
                    } else {
                        "Its record stores up to six bones."
                    }));
            }
        });
        if !(can_edit && influences_resolved) {
            return;
        }
        ui.horizontal_wrapped(|ui| {
            ui.add_space(12.0);
            for (bone, weight) in &mapped {
                let key = (submesh, vertex, *bone);
                let mut value = self.cdmw_rig.weight_edits.get(&key).copied().unwrap_or(*weight);
                let name = bone_names.get(bone).cloned().unwrap_or_else(|| format!("Bone {bone}"));
                ui.small(crate::localization::tr(name));
                let response = ui.add(
                    egui::DragValue::new(&mut value)
                        .range(0.0..=1.0)
                        .speed(0.005)
                        .max_decimals(3),
                );
                if response.changed() {
                    self.cdmw_rig.weight_edits.insert(key, value);
                }
                if (response.drag_stopped() || response.lost_focus())
                    && let Some(value) = self.cdmw_rig.weight_edits.remove(&key)
                    && (value - weight).abs() > 1.0e-6
                {
                    actions.push(UiAction::CdmwCommand {
                        command: "rig_set_weight",
                        arguments: json!({"weight": value, "bone_index": bone, "vertex": [submesh, vertex]}),
                        label: "Set bone weight",
                    });
                }
            }
        });
    }
}

fn recompute_pose_normals(
    positions: &[[f32; 3]],
    indices: &[u32],
    fallback_normals: &[[f32; 3]],
) -> Vec<[f32; 3]> {
    if positions.is_empty() || fallback_normals.len() != positions.len() {
        return fallback_normals.to_vec();
    }
    let mut accum = vec![[0.0f32; 3]; positions.len()];
    for tri in indices.chunks_exact(3) {
        let (ia, ib, ic) = (tri[0] as usize, tri[1] as usize, tri[2] as usize);
        let (Some(a), Some(b), Some(c)) = (positions.get(ia), positions.get(ib), positions.get(ic))
        else {
            continue;
        };
        let ab = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
        let ac = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
        let cross = [
            ab[1] * ac[2] - ab[2] * ac[1],
            ab[2] * ac[0] - ab[0] * ac[2],
            ab[0] * ac[1] - ab[1] * ac[0],
        ];
        for idx in [ia, ib, ic] {
            accum[idx][0] += cross[0];
            accum[idx][1] += cross[1];
            accum[idx][2] += cross[2];
        }
    }
    accum
        .into_iter()
        .zip(fallback_normals.iter().copied())
        .map(|(n, fallback)| {
            let len_sq = n[0] * n[0] + n[1] * n[1] + n[2] * n[2];
            if len_sq.is_finite() && len_sq > 1.0e-24 {
                let inv = len_sq.sqrt().recip();
                [n[0] * inv, n[1] * inv, n[2] * inv]
            } else {
                fallback
            }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rig_influence_rejects_stale_partial_and_invalid_rows_and_clears_colours() {
        let mut state = json!({
            "skeleton": {"selected_bone_index": 7},
            "rig_influence": {"bone_index": 7, "available": true, "vertex_count": 1,
                "parts": [{"submesh_index": 0, "weights": [[2, 0.75]]}]}
        });
        let mut rig = RigView::default();
        rig.update(&state);
        assert!(rig.available);
        assert_eq!(rig.weights.get(&(0, 2)), Some(&0.75));
        state["skeleton"]["selected_bone_index"] = json!(8);
        rig.update(&state);
        assert!(!rig.available && rig.weights.is_empty());
        state["skeleton"]["selected_bone_index"] = json!(7);
        rig.update(&state);
        assert!(rig.available);
        state["rig_influence"]["vertex_count"] = json!(2);
        rig.update(&state);
        assert!(!rig.available && rig.weights.is_empty());
        state["rig_influence"]["vertex_count"] = json!(1);
        state["rig_influence"]["parts"][0]["weights"][0][1] = json!(1.5);
        rig.update(&state);
        assert!(!rig.available && rig.weights.is_empty());
    }

    #[test]
    fn rig_weight_surface_reuses_buffers_across_camera_and_selection_changes()
    -> crate::headless_tests::TestResult {
        let mut application = crate::headless_tests::triangle_application()?;
        let mesh = application.mesh.as_mut().ok_or("mesh")?;
        let mut rig = RigView::default();
        rig.weights.insert((0, 0), 0.25);
        rig.weights.insert((0, 1), 1.0);
        rig.prepare(mesh, None, true);
        let positions = rig.positions.clone();
        rig.uploaded = true;
        mesh.set_selection(Selection {
            submeshes: HashSet::from([0]),
            ..Selection::default()
        })?;
        application.camera.orbit(Vec2::new(10.0, 0.0));
        rig.prepare(mesh, None, true);
        assert!(rig.uploaded);
        assert_eq!(rig.positions, positions);
        rig.prepare(mesh, Some(HashSet::new()), true);
        assert!(rig.positions.is_empty() && !rig.uploaded);
        Ok(())
    }
}
