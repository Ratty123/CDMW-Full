//! Rig inspection stays display-only until the user explicitly selects vertices.

use super::*;

#[path = "cdmw_overlays_host.rs"]
mod host;
use crate::cdmw_ui::{
    CdmwIcon, CdmwMenuRow, CdmwPanelCard, cdmw_menu_note, cdmw_menu_number_width, cdmw_panel_tools,
    state_bool, state_str, state_u64, value_u32_list,
};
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

/// The colours of the weights in the view, from none to all.
fn draw_weight_legend(ui: &mut egui::Ui) {
    ui.horizontal(|ui| {
        ui.small("0%");
        let end = crate::cdmw_ui::cdmw_text_width(ui, "100%".to_owned(), egui::TextStyle::Small);
        let width = ui.available_width() - end - ui.spacing().item_spacing.x;
        let size = egui::vec2(width.max(24.0), 8.0);
        let (bar, _) = ui.allocate_exact_size(size, egui::Sense::hover());
        let mut mesh = egui::Mesh::default();
        for step in 0..=2_u32 {
            let along = step as f32 / 2.0;
            let [r, g, b, _] = weight_colour(along).map(|value| (value * 255.0) as u8);
            let x = egui::lerp(bar.x_range(), along);
            for y in [bar.top(), bar.bottom()] {
                mesh.colored_vertex(egui::pos2(x, y), Color32::from_rgb(r, g, b));
            }
            if step > 0 {
                let first = step * 2 - 2;
                mesh.add_triangle(first, first + 1, first + 2);
                mesh.add_triangle(first + 1, first + 2, first + 3);
            }
        }
        ui.painter().add(mesh);
        ui.small("100%");
    });
}

pub(crate) fn file_label(path: &str) -> &str {
    path.rsplit(['/', '\\'])
        .next()
        .filter(|name| !name.is_empty())
        .unwrap_or(path)
}

impl LabApplication {
    /// The open mesh and its rig, in one line each.
    fn draw_rig_identity(&self, ui: &mut egui::Ui, skeleton: &Value) {
        crate::look::beside_cards(ui, |ui| {
            ui.vertical(|ui| self.draw_rig_names(ui, skeleton));
        });
        ui.add_space(4.0);
    }

    fn draw_rig_names(&self, ui: &mut egui::Ui, skeleton: &Value) {
        let source = crate::localization::tr(file_label(&self.source_label));
        ui.add(egui::Label::new(RichText::new(source).strong()).truncate())
            .on_hover_text(crate::localization::tr(&self.source_label));
        let rig = state_str(skeleton, "skeleton_source").unwrap_or("");
        let bone_count = skeleton["bones"].as_array().map_or(0, Vec::len);
        if bone_count > 0 && !rig.is_empty() {
            let bones = crate::localization::tr(format!("Bones: {bone_count}"));
            let line = format!("{} · {bones}", file_label(rig));
            ui.add(egui::Label::new(RichText::new(line).small()).truncate())
                .on_hover_text(crate::localization::tr(format!(
                    "{rig}\nAttached automatically from this mesh's dependencies."
                )))
                .on_hover_text(crate::localization::tr(format!(
                    "{} weighted vertices · {bone_count} bones",
                    state_u64(skeleton, "weighted_vertex_count")
                )));
        } else {
            ui.colored_label(
                crate::cdmw_ui::cdmw_warning_colour(ui),
                crate::localization::tr("No named rig attached"),
            );
        }
    }

    /// What the active bone moves; its place in the rig is in the tooltip.
    fn draw_rig_influence(&self, ui: &mut egui::Ui, skeleton: &Value) {
        let selected = skeleton["selected_bone_index"].as_i64().unwrap_or(-1);
        let part_ids = self
            .cdmw_rig
            .weights
            .keys()
            .map(|(part, _)| *part)
            .collect::<BTreeSet<_>>();
        let text = if selected < 0 {
            "Choose a bone to locate it and see its weights.".to_owned()
        } else if !self.cdmw_rig.available {
            self.cdmw_rig.reason.clone()
        } else if self.cdmw_rig.weights.is_empty() {
            "This bone has no influence on the loaded mesh.".to_owned()
        } else {
            format!(
                "{} influenced vertices · {} {}",
                self.cdmw_rig.weights.len(),
                part_ids.len(),
                if part_ids.len() == 1 { "part" } else { "parts" }
            )
        };
        let mut response = ui.small(crate::localization::tr(text));
        let bones = skeleton["bones"].as_array().into_iter().flatten();
        if let Some(bone) = bones
            .filter(|bone| bone["index"].as_i64() == Some(selected))
            .last()
        {
            let parent = state_str(bone, "parent_name")
                .filter(|name| !name.is_empty())
                .unwrap_or("Root");
            let children = state_u64(bone, "child_count");
            response = response.on_hover_text(crate::localization::tr(format!(
                "Parent: {parent} · {children} {}",
                if children == 1 { "child" } else { "children" }
            )));
        }
        let names = skeleton["parts"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|part| part_ids.contains(&(state_u64(part, "index") as u32)))
            .filter_map(|part| state_str(part, "name"))
            .collect::<Vec<_>>()
            .join(", ");
        if !names.is_empty() {
            response.on_hover_text(crate::localization::tr(names));
        }
        let hidden = self.cdmw_rig.weights.len() - self.rig_influenced_vertices().len();
        if hidden > 0 {
            ui.small(crate::localization::tr(format!(
                "{hidden} influenced vertices are in hidden Parts"
            )));
        }
    }

    /// The active bone: choosing it, finding it in the view, and showing its weights.
    fn draw_rig_bone(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        skeleton: &Value,
        bones: &[Value],
        selected_bone: i64,
    ) {
        crate::look::DropDown::new("Active bone")
            .width(ui.available_width())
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
                self.draw_rig_bone_list(ui, actions, bones, selected_bone)
            });
        self.draw_rig_influence(ui, skeleton);
        let has_influence = !self.rig_influenced_vertices().is_empty();
        let can_pick = state_bool(&self.cdmw_state["rig_diagnostics"], "available");
        cdmw_panel_tools(ui, "rig-bone", |ui, tools| {
            if can_pick {
                let row = CdmwMenuRow::new("Pick bones in viewport", true)
                    .selected(self.cdmw_rig.pick_bones);
                if tools
                    .row(ui, row)
                    .on_hover_text(crate::localization::tr(
                        "Click a bone point in the viewport to make it the active bone. Turn this off to select vertices again.",
                    ))
                    .clicked()
                {
                    self.cdmw_rig.pick_bones = !self.cdmw_rig.pick_bones;
                }
            }
            let framing = [
                (
                    "Frame bone",
                    self.rig_active_bone().is_some(),
                    "Centre the camera on the labelled bone without changing the edit selection.",
                    UiAction::FrameRigBone,
                ),
                (
                    "Frame influence",
                    has_influence,
                    "Fit the visible area controlled by this bone without changing the edit selection.",
                    UiAction::FrameRigInfluence,
                ),
            ];
            let rows = framing
                .iter()
                .map(|(label, enabled, ..)| CdmwMenuRow::new(label, *enabled))
                .collect();
            for (response, (.., tip, action)) in tools.line(ui, rows).into_iter().zip(framing) {
                if response
                    .on_hover_text(crate::localization::tr(tip))
                    .clicked()
                {
                    actions.push(action);
                }
            }
            let select = CdmwMenuRow::new("Select influenced vertices", has_influence);
            if tools
                .row(ui, select)
                .on_hover_text(crate::localization::tr("Replace the edit selection with all visible vertices whose weight for this bone is greater than zero, including vertices on the back of the mesh."))
                .on_disabled_hover_text(crate::localization::tr("This bone has no resolved influence on visible Parts."))
                .clicked()
            {
                actions.push(UiAction::SelectRigInfluence);
            }
            tools.group(ui, "Show");
            let colours = self.cdmw_rig.available;
            let skeleton = !self.skeleton_overlay_lines.is_empty();
            let rows = vec![
                CdmwMenuRow::new("Weight colours", colours)
                    .selected(colours && self.cdmw_rig.show_weights),
                CdmwMenuRow::new("Skeleton", skeleton).selected(skeleton && self.show_bones),
            ];
            let mut shown = tools.line(ui, rows).into_iter();
            if let Some(response) = shown.next()
                && response
                    .on_hover_text(crate::localization::tr("Shows the active bone's influence on the surface. The colours are a preview and do not change the mesh material."))
                    .clicked()
            {
                self.cdmw_rig.show_weights = !self.cdmw_rig.show_weights;
            }
            if let Some(response) = shown.next()
                && response
                    .on_hover_text(crate::localization::tr(&self.cdmw_skeleton_overlay_reason))
                    .on_disabled_hover_text(crate::localization::tr(
                        &self.cdmw_skeleton_overlay_reason,
                    ))
                    .clicked()
            {
                self.show_bones = !self.show_bones;
            }
        });
        if self.cdmw_rig.show_weights && self.cdmw_rig.available {
            draw_weight_legend(ui);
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

/// What the current selection allows on the Rig page.
struct RigWeightTarget {
    /// This mesh has a safe way to save edited weights.
    editable: bool,
    /// Vertices, or whole Parts, are selected.
    chosen: bool,
    vertices: bool,
    /// Everything selected can be saved with new weights.
    eligible: bool,
    /// Why nothing can be done to the selection, for the tooltips.
    reason: &'static str,
}

impl LabApplication {
    fn rig_weight_target(&self, capability: &Value) -> RigWeightTarget {
        let eligible_submeshes = value_u32_list(capability, "eligible_submesh_indices")
            .into_iter()
            .collect::<HashSet<_>>();
        let mut targets = self
            .selected_part_indices()
            .into_iter()
            .collect::<HashSet<_>>();
        let parts = !targets.is_empty();
        let mut vertices = false;
        let mut unmappable = false;
        if let Some(mesh) = &self.mesh {
            vertices = !mesh.selection.vertices.is_empty();
            for handle in &mesh.selection.vertices {
                match mesh.vertex(*handle).map(|vertex| vertex.provenance) {
                    Some(Provenance::Source { submesh, .. }) => {
                        targets.insert(submesh);
                    }
                    Some(Provenance::Generated { .. }) | None => unmappable = true,
                }
            }
        }
        let chosen = vertices || parts;
        let eligible = chosen
            && !unmappable
            && targets
                .iter()
                .all(|submesh| eligible_submeshes.contains(submesh));
        RigWeightTarget {
            editable: state_bool(capability, "enabled"),
            chosen,
            vertices,
            eligible,
            reason: if unmappable {
                "Generated vertices do not have an exact-safe skin-weight target"
            } else if chosen && !eligible {
                "The explicit selection includes vertices or Parts outside the exact-safe skin-weight subset"
            } else {
                "Explicitly select target vertices or Parts first"
            },
        }
    }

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
        let capability = &skeleton["weight_edit_capability"];
        let refusal = state_str(capability, "reason")
            .filter(|reason| !reason.trim().is_empty())
            .unwrap_or("The host did not authorize a safe skin-weight output route");
        let target = self.rig_weight_target(capability);
        let selected_bone = skeleton
            .get("selected_bone_index")
            .and_then(Value::as_i64)
            .unwrap_or(-1);
        let bones = skeleton
            .get("bones")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        self.draw_rig_identity(ui, &skeleton);
        if !target.editable {
            cdmw_menu_note(ui, Some(CdmwIcon::Warning), |ui| {
                ui.label(crate::localization::tr(refusal));
            });
        }
        CdmwPanelCard::new("Active bone").show(ui, |ui| {
            self.draw_rig_bone(ui, actions, &skeleton, &bones, selected_bone);
        });
        CdmwPanelCard::new("Paint weights")
            .hint(crate::localization::tr(
                "For quick fixes. Paint Weights in Blender for heavy painting.",
            ))
            .show(ui, |ui| {
                self.draw_rig_brushes(ui, actions, &skeleton, target.editable && skinned);
            });
        // The vertices of selected Parts count: the commands reach them too.
        let count = self.selected_counts().vertices;
        CdmwPanelCard::new("Selected vertices")
            .tag(Some(if count == 0 {
                crate::localization::tr("None")
            } else {
                count.to_string()
            }))
            .hint(if state_bool(capability, "per_asset") {
                crate::localization::tr(
                    "Each source file uses its own PAC bone palette. Weight edits apply only to the explicit vertex selection.",
                )
            } else {
                crate::localization::tr(format!(
                    "{} PAC palette slots mapped to {} rig bones. Weight edits apply only to the explicit vertex selection.",
                    state_u64(capability, "palette_size"),
                    bones.len()
                ))
            })
            .show(ui, |ui| {
                if target.editable && target.chosen && !target.eligible {
                    ui.colored_label(
                        crate::cdmw_ui::cdmw_warning_colour(ui),
                        crate::localization::tr(target.reason),
                    );
                }
                self.draw_rig_selection_tools(ui, actions, &target, refusal, skinned, selected_bone);
            });
        let selected_weights = skeleton
            .get("selected_vertex_weights")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        if !selected_weights.is_empty() {
            let can_edit = target.editable && target.eligible && skinned && !self.cdmw_busy();
            self.draw_rig_weight_table(ui, actions, &skeleton, &bones, &selected_weights, can_edit);
        }
        CdmwPanelCard::new("Copy weights").closed().show(ui, |ui| {
            self.draw_rig_copy_tools(ui, actions, &skeleton, &target, refusal);
        });
        self.draw_rig_checks(ui, actions, &skeleton);
        self.draw_rig_pose(ui, actions, selected_bone);
    }

    /// The commands that change the weights of the selected vertices.
    fn draw_rig_selection_tools(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        target: &RigWeightTarget,
        refusal: &str,
        skinned: bool,
        selected_bone: i64,
    ) {
        let idle = !self.cdmw_busy();
        let can_edit = target.editable && target.eligible && skinned;
        let blocked = |otherwise: &'static str| {
            crate::localization::tr(if !target.editable {
                refusal
            } else if !target.eligible {
                target.reason
            } else {
                otherwise
            })
        };
        let step = self.cdmw_weight_step;
        let mut send = |command, arguments, label| {
            actions.push(UiAction::CdmwCommand {
                command,
                arguments,
                label,
            });
        };
        cdmw_panel_tools(ui, "rig-selection", |ui, tools| {
            let width = cdmw_menu_number_width(ui);
            let can_adjust = can_edit && target.vertices && selected_bone >= 0;
            let steps = [("Weight -", -step), ("Weight +", step)];
            let rows = steps
                .iter()
                .map(|(label, _)| CdmwMenuRow::new(label, can_adjust))
                .collect();
            tools.labelled_right(ui, "Weight step", |ui| {
                ui.add(
                    crate::cdmw_ui::numeric::value(&mut self.cdmw_weight_step)
                        .speed(0.01)
                        .range(0.001..=1.0)
                        .quiet()
                        .compact_width(width),
                );
            });
            for (response, (label, delta)) in tools.line(ui, rows).into_iter().zip(steps) {
                if response
                    .on_disabled_hover_text(blocked(
                        "Choose a bone and explicitly select Vertex elements first",
                    ))
                    .clicked()
                {
                    send("rig_adjust_weight", json!({"delta": delta}), label);
                }
            }
            let flood = CdmwMenuRow::new("Set / Flood", idle && can_edit && selected_bone >= 0);
            if tools
                .row_with(ui, flood, |ui| {
                    ui.add(
                        crate::cdmw_ui::numeric::value(&mut self.cdmw_rig.flood_weight)
                            .speed(0.01)
                            .range(0.0..=1.0)
                            .quiet()
                            .compact_width(width),
                    )
                    .on_hover_text(crate::localization::tr("Flood weight"));
                })
                .on_hover_text(crate::localization::tr(
                    "Give the selected vertices the flood weight for the active bone.",
                ))
                .on_disabled_hover_text(blocked("Choose a bone first."))
                .clicked()
            {
                send(
                    "rig_set_weight",
                    json!({"weight": self.cdmw_rig.flood_weight, "normalize": self.cdmw_rig.auto_normalize}),
                    "Flood weight",
                );
            }
            let smooth = CdmwMenuRow::new("Smooth Selected", idle && can_edit);
            if tools
                .row(ui, smooth)
                .on_hover_text(crate::localization::tr(
                    "Blend the selected vertices' weights with their neighbours.",
                ))
                .on_disabled_hover_text(blocked("Wait for the current operation."))
                .clicked()
            {
                send(
                    "rig_smooth_weights",
                    json!({"strength": self.cdmw_rig.brush_strength.max(0.05), "iterations": 1}),
                    "Smooth weights",
                );
            }
            let normalize = CdmwMenuRow::new("Normalize Weights", can_edit && target.vertices);
            if tools
                .row(ui, normalize)
                .on_disabled_hover_text(blocked(
                    "Switch Select target to Vertex and explicitly select weighted vertices",
                ))
                .clicked()
            {
                send("rig_normalize_weights", json!({}), "Normalize weights");
            }
            let prune = CdmwMenuRow::new("Prune Tiny", idle && can_edit);
            if tools
                .row_with(ui, prune, |ui| {
                    ui.add(
                        crate::cdmw_ui::numeric::value(&mut self.cdmw_rig.prune_threshold)
                            .speed(0.001)
                            .range(0.0..=0.5)
                            .quiet()
                            .compact_width(width),
                    )
                    .on_hover_text(crate::localization::tr("Prune threshold"));
                })
                .on_hover_text(crate::localization::tr(
                    "Remove influences below the threshold and renormalize. Each vertex keeps at least one bone.",
                ))
                .on_disabled_hover_text(blocked("Wait for the current operation."))
                .clicked()
            {
                send(
                    "rig_prune_weights",
                    json!({"threshold": self.cdmw_rig.prune_threshold}),
                    "Prune tiny weights",
                );
            }
            let mirrors = [
                (
                    "l_to_r",
                    "Mirror L → R",
                    "Copy the left side's weights onto the selected right-side vertices, with left bones swapped for right.",
                ),
                (
                    "r_to_l",
                    "Mirror R → L",
                    "Copy the right side's weights onto the selected left-side vertices, with right bones swapped for left.",
                ),
            ];
            let rows = mirrors
                .iter()
                .map(|(_, label, _)| CdmwMenuRow::new(label, idle && can_edit))
                .collect();
            for (response, (direction, _, tip)) in tools.line(ui, rows).into_iter().zip(mirrors) {
                if response
                    .on_hover_text(crate::localization::tr(tip))
                    .on_disabled_hover_text(blocked("Wait for the current operation."))
                    .clicked()
                {
                    send(
                        "rig_mirror_weights",
                        json!({"direction": direction}),
                        "Mirror weights",
                    );
                }
            }
        });
    }

    /// Weights from somewhere else: the untouched mesh, another open Part or a game file.
    fn draw_rig_copy_tools(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        skeleton: &Value,
        target: &RigWeightTarget,
        refusal: &str,
    ) {
        let has_source = state_bool(skeleton, "source_weights_available");
        let can_copy = !self.cdmw_busy()
            && target.editable
            && target.eligible
            && state_bool(skeleton, "skinned");
        let blocked = crate::localization::tr(if !target.editable {
            refusal
        } else if target.eligible {
            "Wait for the current operation."
        } else {
            target.reason
        });
        cdmw_panel_tools(ui, "rig-copy", |ui, tools| {
            let original = CdmwMenuRow::new(
                "Transfer from Original",
                target.editable && target.eligible && has_source,
            );
            if tools
                .row(ui, original)
                .on_disabled_hover_text(if target.editable && !has_source {
                    crate::localization::tr(
                        "The immutable source mesh has no transferable skin weights",
                    )
                } else {
                    blocked.clone()
                })
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "rig_transfer_weights",
                    arguments: json!({}),
                    label: "Transfer source weights",
                });
            }
            // A donor outside this document: a game PAC made for the same skeleton.
            if tools
                .row(ui, CdmwMenuRow::new("Donor PAC from Game Archives...", can_copy))
                .on_hover_text(crate::localization::tr(
                    "Copy weights onto the selection from the nearest surface of a PAC in the loaded game archives, such as a body made for this skeleton. Bones are matched by name; bones this PAC's palette lacks are dropped.",
                ))
                .on_disabled_hover_text(&blocked)
                .clicked()
            {
                actions.push(UiAction::CdmwCommand {
                    command: "rig_transfer_reference_weights",
                    arguments: json!({"source": "archive"}),
                    label: "Transfer weights from donor PAC",
                });
            }
            if tools
                .row(ui, CdmwMenuRow::new("Donor PAC File...", can_copy))
                .on_hover_text(crate::localization::tr(
                    "The same transfer from an extracted .pac file on disk, made for this skeleton.",
                ))
                .on_disabled_hover_text(&blocked)
                .clicked()
            {
                actions.push(UiAction::ChooseCdmwRigDonor);
            }
            let weighted = skeleton["parts"]
                .as_array()
                .into_iter()
                .flatten()
                .filter(|part| state_u64(part, "weighted_vertex_count") > 0)
                .collect::<Vec<_>>();
            if weighted.len() < 2 {
                return;
            }
            let name_of = |index: u32| {
                weighted
                    .iter()
                    .find(|part| state_u64(part, "index") as u32 == index)
                    .and_then(|part| state_str(part, "name"))
                    .filter(|name| !name.is_empty())
                    .map(str::to_owned)
                    .unwrap_or_else(|| format!("Part {index}"))
            };
            tools.group(ui, "Reference Part");
            crate::look::DropDown::new("Reference Part")
                .width(ui.available_width())
                .truncate()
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
            let reference = CdmwMenuRow::new(
                "Transfer from Reference",
                can_copy && self.cdmw_rig.reference_part.is_some(),
            );
            if tools
                .row(ui, reference)
                .on_hover_text(crate::localization::tr(
                    "Copy weights onto the selection from the nearest surface of another open Part, such as the body under a garment. Bones are matched by name; bones this PAC's palette lacks are dropped.",
                ))
                .on_disabled_hover_text(if can_copy {
                    crate::localization::tr("Choose a Part")
                } else {
                    blocked
                })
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

    /// The brushes that change the active bone's weight by dragging over the model.
    fn draw_rig_brushes(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        skeleton: &Value,
        can_paint: bool,
    ) {
        // Another tool or selection mode ends the weight brush.
        if self.cdmw_rig.brush.is_some()
            && (self.viewport_tool != ViewportTool::Select
                || self.selection_tool != SelectionTool::Brush)
        {
            self.cdmw_rig.brush = None;
        }
        let idle = !self.cdmw_busy();
        let bone = skeleton["selected_bone_index"].as_i64().unwrap_or(-1);
        cdmw_panel_tools(ui, "rig-brushes", |ui, tools| {
            let current = self.cdmw_rig.brush;
            for pair in [
                [
                    (
                        RigBrush::Add,
                        "Add weight",
                        "Drag over the model to raise the active bone's weight.",
                    ),
                    (
                        RigBrush::Subtract,
                        "Subtract weight",
                        "Drag over the model to lower the active bone's weight.",
                    ),
                ],
                [
                    (
                        RigBrush::Set,
                        "Set weight",
                        "Drag over the model to set the active bone's weight to the strength.",
                    ),
                    (
                        RigBrush::Smooth,
                        "Smooth weights",
                        "Drag over the model to blend weights with the neighbouring vertices.",
                    ),
                ],
            ] {
                let needs_bone = |brush| brush != RigBrush::Smooth && bone < 0;
                let rows = pair
                    .iter()
                    .map(|(brush, label, _)| {
                        CdmwMenuRow::new(label, idle && can_paint && !needs_bone(*brush))
                            .selected(current == Some(*brush))
                    })
                    .collect();
                for (response, (brush, _, tip)) in tools.line(ui, rows).into_iter().zip(pair) {
                    if response
                        .on_hover_text(crate::localization::tr(tip))
                        .on_hover_text(crate::localization::tr("Each stroke is one Undo step."))
                        .on_disabled_hover_text(crate::localization::tr(if needs_bone(brush) {
                            "Choose a bone first."
                        } else {
                            "Weight editing is not available for this mesh."
                        }))
                        .clicked()
                    {
                        self.set_rig_brush((current != Some(brush)).then_some(brush));
                    }
                }
            }
        });
        if self.cdmw_rig.brush.is_some() {
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut self.brush_radius, 4.0..=240.0)
                    .text(crate::localization::tr("Brush size px")),
            );
        }
        ui.add(
            crate::cdmw_ui::numeric::slider(&mut self.cdmw_rig.brush_strength, 0.01..=1.0)
                .text(crate::localization::tr("Brush strength")),
        );
        crate::look::checkbox(ui, &mut self.cdmw_rig.auto_normalize, crate::localization::tr("Auto-Normalize"))
            .on_hover_text(crate::localization::tr(
                "Keep the active bone's value and share the rest among the other bones. Off: rescale every bone together. Weights always add up to 100%.",
            ));
        crate::look::checkbox(ui, &mut self.cdmw_rig.symmetry, crate::localization::tr("L ↔ R symmetry"))
            .on_hover_text(crate::localization::tr(
                "Paint the mirrored vertices with the mirrored bone too. Refused when the mirrored bone is not in this PAC's palette.",
            ));
        let blocked = self.cdmw_blender_bridge_blocked_reason();
        let row = CdmwMenuRow::new(
            "Paint Weights in Blender (Experimental)...",
            idle && blocked.is_none(),
        );
        let paint = cdmw_panel_tools(ui, "rig-blender", |ui, tools| tools.row(ui, row))
            .on_hover_text(crate::localization::tr(
                "Open this mesh in Blender through Blender Bridge, in Weight Paint on the active bone. Return it with Blender Bridge's Review and Apply; the PAC palette and 6 / 4-slot checks run again then.",
            ));
        let paint = match &blocked {
            Some(reason) => paint.on_disabled_hover_text(reason.as_str()),
            None => paint,
        };
        if paint.clicked() {
            let name = skeleton["bones"]
                .as_array()
                .into_iter()
                .flatten()
                .find(|row| row["index"].as_i64() == Some(bone))
                .and_then(|row| state_str(row, "name"))
                .unwrap_or("");
            actions.push(UiAction::CdmwCommand {
                command: "blender_bridge_edit",
                arguments: json!({"start_in": "weight_paint", "bone": name}),
                label: "Paint Weights in Blender",
            });
        }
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
            crate::look::text_field(&mut self.cdmw_rig.search)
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

    /// Vertices whose weights need a look, and what each Part weighs.
    fn draw_rig_checks(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        skeleton: &Value,
    ) {
        let diagnostics = self.cdmw_state["rig_diagnostics"].clone();
        let available = state_bool(&diagnostics, "available");
        let count_of = |kind: &str| state_u64(&diagnostics["kinds"][kind], "count");
        let unnormalized = state_u64(skeleton, "unnormalized_vertex_count");
        let problems = if available {
            // A cloth vertex with four slots is as it should be.
            ["zero_weight", "unnormalized", "over_cap"]
                .into_iter()
                .map(count_of)
                .sum()
        } else {
            unnormalized
        };
        let parts = skeleton["parts"].as_array().cloned().unwrap_or_default();
        if !available && unnormalized == 0 && parts.is_empty() {
            return;
        }
        CdmwPanelCard::new("Check weights")
            .closed()
            .warning((problems > 0).then(|| problems.to_string()))
            .show(ui, |ui| {
                if available {
                    let names = RIG_DIAGNOSTICS
                        .map(|(kind, label, _)| format!("{label} ({})", count_of(kind)));
                    cdmw_panel_tools(ui, "rig-checks", |ui, tools| {
                        for (kinds, names) in RIG_DIAGNOSTICS.chunks(2).zip(names.chunks(2)) {
                            let rows = kinds
                                .iter()
                                .zip(names)
                                .map(|((kind, ..), name)| {
                                    CdmwMenuRow::new(name, count_of(kind) > 0)
                                })
                                .collect();
                            for (response, (kind, _, tip)) in
                                tools.line(ui, rows).into_iter().zip(kinds)
                            {
                                if response
                                    .on_hover_text(crate::localization::tr(tip))
                                    .on_disabled_hover_text(crate::localization::tr(tip))
                                    .clicked()
                                {
                                    actions.push(UiAction::SelectRigDiagnostic(kind));
                                }
                            }
                        }
                    });
                    if state_bool(&diagnostics, "truncated") {
                        ui.small(crate::localization::tr(
                            "Some diagnostic lists are longer than the display limit; selecting one selects the first part of it.",
                        ));
                    }
                } else if unnormalized > 0 {
                    ui.colored_label(
                        crate::cdmw_ui::cdmw_warning_colour(ui),
                        crate::localization::tr(format!(
                            "{unnormalized} vertices have unnormalized weights"
                        )),
                    );
                }
                if !parts.is_empty() {
                    self.draw_rig_parts(ui, actions, &parts);
                }
            });
    }

    /// Every loaded Part with how many of its vertices are weighted; a click selects it.
    fn draw_rig_parts(&self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>, parts: &[Value]) {
        let selected = self.selected_part_indices();
        ui.small(crate::localization::tr(format!(
            "Loaded parts ({})",
            parts.len()
        )));
        egui::ScrollArea::vertical()
            .id_salt("rig_loaded_parts")
            .max_height(110.0)
            .show(ui, |ui| {
                for part in parts {
                    let index = state_u64(part, "index") as u32;
                    let name = state_str(part, "name")
                        .filter(|name| !name.is_empty())
                        .map(str::to_owned)
                        .unwrap_or_else(|| format!("Part {index}"));
                    let (total, weighted) = (
                        state_u64(part, "vertex_count"),
                        state_u64(part, "weighted_vertex_count"),
                    );
                    let name = crate::localization::tr(name);
                    let row = Button::selectable(selected.contains(&index), name)
                        .right_text(RichText::new(format!("{weighted} / {total}")).small())
                        .truncate();
                    let size = egui::vec2(ui.available_width(), 0.0);
                    if ui
                        .add(row.min_size(size))
                        .on_hover_text(crate::localization::tr(format!(
                            "{total} vertices · {weighted} weighted. Select this Part in the viewport.",
                        )))
                        .clicked()
                    {
                        actions.push(UiAction::SetPartSelection(vec![index]));
                    }
                }
            });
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
        let refusal = (!state_bool(&pose, "available")).then(|| {
            crate::localization::tr(
                state_str(&pose, "reason").unwrap_or("Pose preview is unavailable."),
            )
        });
        let shown = self.cdmw_rig.pose_displayed || state_bool(&pose, "enabled");
        CdmwPanelCard::new("Pose test")
            .closed()
            .tag(shown.then(|| crate::localization::tr("Active")))
            .refused(refusal)
            .show(ui, |ui| {
                self.draw_rig_pose_controls(ui, actions, &pose, selected_bone);
            });
    }

    fn draw_rig_pose_controls(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        pose: &Value,
        selected_bone: i64,
    ) {
        let idle = !self.cdmw_busy();
        let mut enabled = state_bool(pose, "enabled");
        if ui
            .add_enabled(idle, crate::look::tick(&mut enabled, crate::localization::tr("Pose preview")))
            .on_hover_text(crate::localization::tr(
                "Shows the mesh bent by the pose, to test the weights. The pose is never saved: Finish and every export keep the bind pose.",
            ))
            .on_hover_text(crate::localization::tr(
                "Showing the posed mesh. Selection and edits still use the bind pose, and Finish keeps it.",
            ))
            .changed()
        {
            actions.push(UiAction::CdmwCommand {
                command: "rig_pose_preview",
                arguments: json!({"enabled": enabled}),
                label: "Pose preview",
            });
        }
        cdmw_panel_tools(ui, "rig-poses", |ui, tools| {
            tools.group(ui, "Test poses");
            let active = state_str(pose, "active_pose").unwrap_or("");
            let names = pose["poses"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>();
            let rows = names
                .iter()
                .map(|name| CdmwMenuRow::new(name, idle).selected(active == *name))
                .collect();
            for (response, name) in tools.line(ui, rows).into_iter().zip(names) {
                if response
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
            self.draw_rig_bone_rotation(ui, actions, pose, selected_bone);
        } else {
            ui.small(crate::localization::tr("Choose a bone to turn it."));
        }
        cdmw_panel_tools(ui, "rig-pose-reset", |ui, tools| {
            let resets = [
                ("Reset bone", idle && selected_bone >= 0, "bone"),
                ("Reset all poses", idle, "all"),
            ];
            let rows = resets
                .iter()
                .map(|(label, enabled, _)| CdmwMenuRow::new(label, *enabled))
                .collect();
            for (response, (label, _, scope)) in tools.line(ui, rows).into_iter().zip(resets) {
                if response.clicked() {
                    actions.push(UiAction::CdmwCommand {
                        command: "rig_pose_reset",
                        arguments: json!({"scope": scope}),
                        label,
                    });
                }
            }
        });
        self.draw_rig_clip(ui, actions, &pose["clip"]);
        if let Some(reason) = state_str(pose, "reason").filter(|reason| !reason.is_empty()) {
            ui.small(crate::localization::tr(reason));
        }
        if !self.cdmw_rig.pose_reason.is_empty() {
            ui.colored_label(
                crate::cdmw_ui::cdmw_warning_colour(ui),
                crate::localization::tr(&self.cdmw_rig.pose_reason),
            );
        }
    }

    fn draw_rig_bone_rotation(
        &mut self,
        ui: &mut egui::Ui,
        actions: &mut Vec<UiAction>,
        pose: &Value,
        selected_bone: i64,
    ) {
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
        let idle = !self.cdmw_busy();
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
    }

    fn draw_rig_clip(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>, clip: &Value) {
        let idle = !self.cdmw_busy();
        let loaded = state_bool(clip, "loaded");
        cdmw_panel_tools(ui, "rig-clip", |ui, tools| {
            tools.group(ui, "Clip");
            if tools
                .row(ui, CdmwMenuRow::new("From Game Archives...", idle))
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
            if tools
                .row(ui, CdmwMenuRow::new("Load .paa clip...", idle))
                .on_hover_text(crate::localization::tr(
                    "Play an extracted game animation (.paa) on this rig to test the weights in motion.",
                ))
                .clicked()
            {
                actions.push(UiAction::ChooseCdmwRigClip);
            }
            if !loaded {
                return;
            }
            let playing = state_bool(clip, "playing") && !self.cdmw_rig.clip_pause_pending;
            // Pause stays available while a playing clip's next frame is in flight.
            let can_press = state_bool(clip, "ready") && (idle || playing);
            let rows = vec![
                CdmwMenuRow::new(if playing { "Pause" } else { "Play" }, can_press),
                CdmwMenuRow::new("Clear clip", idle),
            ];
            let pressed = tools.line(ui, rows);
            if pressed[0].clicked() {
                if idle {
                    actions.push(UiAction::CdmwCommand {
                        command: "rig_clip_playback",
                        arguments: json!({"playing": !playing}),
                        label: "Clip playback",
                    });
                } else {
                    self.cdmw_rig.clip_pause_pending = true;
                }
            }
            if pressed[1].clicked() {
                actions.push(UiAction::CdmwCommand {
                    command: "rig_clip_clear",
                    arguments: json!({}),
                    label: "Clear clip",
                });
            }
        });
        if !loaded {
            return;
        }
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
        let card = CdmwPanelCard::new("Vertex weights").closed();
        let card = if can_edit {
            card.hint(crate::localization::tr(
                "Type a weight to set it; the other bones of that vertex share the rest.",
            ))
        } else {
            card
        };
        card.show(ui, |ui| {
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
