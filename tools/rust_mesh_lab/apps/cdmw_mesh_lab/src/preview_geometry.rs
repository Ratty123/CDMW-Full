//! Pure scene transforms and revision-owned spatial data for the preview.

use crate::cdmw_preview::{
    editable_indices, reference_indices, role_model_matrix, scene_role_indices,
};
use cdmw_mesh::{DrawSnapshot, Provenance, WorkingMesh};
use glam::{EulerRot, Mat3, Mat4, Quat, Vec3};
use serde_json::Value;
use std::collections::{BTreeMap, HashMap, HashSet};

pub fn vector(value: Option<&Value>, fallback: Vec3) -> Vec3 {
    value
        .and_then(Value::as_array)
        .filter(|v| v.len() == 3)
        .and_then(|v| {
            Some(Vec3::new(
                v[0].as_f64()? as f32,
                v[1].as_f64()? as f32,
                v[2].as_f64()? as f32,
            ))
        })
        .filter(|v| v.is_finite())
        .unwrap_or(fallback)
}

pub fn matrix(value: Option<&Value>) -> Mat4 {
    let Some(values) = value.and_then(Value::as_array).filter(|v| v.len() == 16) else {
        return Mat4::IDENTITY;
    };
    let mut columns = [0.0; 16];
    for (out, value) in columns.iter_mut().zip(values) {
        let Some(number) = value.as_f64() else {
            return Mat4::IDENTITY;
        };
        *out = number as f32;
    }
    let result = Mat4::from_cols_array(&columns);
    if result.is_finite() {
        result
    } else {
        Mat4::IDENTITY
    }
}

/// The turn that stands the scene upright. A weapon's own axes lay the character that holds
/// it on its side, so a scene with one says how it stands; every other scene stands as it is.
/// The placement keeps the weapon's axes: only what is drawn and dragged turns.
pub fn upright_turn(scene: &Value) -> Quat {
    let Some(values) = scene
        .get("character")
        .and_then(|character| character.get("upright_turn"))
        .and_then(Value::as_array)
        .filter(|values| values.len() == 9)
    else {
        return Quat::IDENTITY;
    };
    let mut rows = [0.0_f32; 9];
    for (out, value) in rows.iter_mut().zip(values) {
        let Some(number) = value.as_f64() else {
            return Quat::IDENTITY;
        };
        *out = number as f32;
    }
    // Python's row vectors: its rows are glam's columns.
    let turn = Mat3::from_cols_array(&rows);
    let rigid = turn.is_finite()
        && (turn.determinant() - 1.0).abs() < 1.0e-2
        && (turn * turn.transpose()).abs_diff_eq(Mat3::IDENTITY, 1.0e-2);
    if rigid {
        Quat::from_mat3(&turn).normalize()
    } else {
        Quat::IDENTITY
    }
}

/// The parts of the character that holds or wears the item.
pub fn character_indices(scene: &Value) -> HashSet<u32> {
    scene
        .get("character")
        .and_then(|character| character.get("submesh_indices"))
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_u64)
        .filter_map(|value| u32::try_from(value).ok())
        .collect()
}

/// The reference parts an overlay draws as lines. The character is drawn as a body, so that
/// the hand around the handle can be seen.
pub fn wire_reference_indices(scene: &Value, presentation: &Value) -> HashSet<u32> {
    let comparison = presentation
        .get("comparison_mode")
        .or_else(|| scene.get("comparison_mode"))
        .and_then(Value::as_str);
    let draw = scene
        .get("reference_draw")
        .and_then(Value::as_str)
        .unwrap_or("wire");
    if comparison != Some("overlay") || draw != "wire" {
        return HashSet::new();
    }
    let character = character_indices(scene);
    let mut wire = reference_indices(scene);
    wire.retain(|index| !character.contains(index));
    wire
}

pub fn placement_matrix(value: &Value) -> Mat4 {
    let angles = vector(value.get("rotation_degrees"), Vec3::ZERO) * std::f32::consts::PI / 180.0;
    // Python's row-vector S * Rx * Ry * Rz * T, transposed for glam.
    let rotation = Quat::from_euler(EulerRot::ZYX, angles.z, angles.y, angles.x);
    Mat4::from_scale_rotation_translation(
        vector(
            value.get("scale").or_else(|| value.get("scale_xyz")),
            Vec3::ONE,
        ),
        rotation,
        vector(value.get("translation"), Vec3::ZERO),
    )
}

pub fn placed_scene(scene: &Value, placement: &Value) -> (Mat4, Vec3) {
    let alignment = &scene["automatic_alignment"];
    let anchor = vector(alignment.get("source_anchor"), Vec3::ZERO);
    let mut manual = placement_matrix(placement);
    if alignment
        .get("model_matrix")
        .and_then(Value::as_array)
        .is_some_and(|v| v.len() == 16)
    {
        let automatic = matrix(alignment.get("model_matrix"));
        let translation = vector(placement.get("translation"), Vec3::ZERO);
        let pivot = automatic.transform_point3(anchor) + translation;
        manual.w_axis = glam::Vec4::W;
        let mut result = manual * automatic;
        result.w_axis = (pivot - result.transform_vector3(anchor)).extend(1.0);
        (result, pivot)
    } else {
        (manual, manual.transform_point3(anchor))
    }
}

/// Keep edits made while a same-source material package was being prepared.
pub fn retain_live_placement(current: &Value, replacement: &mut Value, reset_view: bool) -> bool {
    let Some(identity) = current.get("source_identity").and_then(Value::as_str) else {
        return false;
    };
    if reset_view
        || identity.is_empty()
        || replacement.get("source_identity").and_then(Value::as_str) != Some(identity)
        || current.get("automatic_alignment") != replacement.get("automatic_alignment")
    {
        return false;
    }
    let mut changed = false;
    for key in ["placement", "placement_pivot"] {
        if let Some(value) = current.get(key)
            && replacement.get(key) != Some(value)
        {
            replacement[key] = value.clone();
            changed = true;
        }
    }
    if let Some(matrix) = current
        .get("roles")
        .and_then(|roles| roles.get("editable"))
        .and_then(|role| role.get("model_matrix"))
        && let Some(editable) = replacement
            .get_mut("roles")
            .and_then(|roles| roles.get_mut("editable"))
            .and_then(Value::as_object_mut)
        && editable.get("model_matrix") != Some(matrix)
    {
        editable.insert("model_matrix".into(), matrix.clone());
        changed = true;
    }
    changed
}

#[derive(Debug)]
struct Node {
    low: Vec3,
    high: Vec3,
    range: std::ops::Range<usize>,
    children: Option<(usize, usize)>,
}

#[derive(Debug)]
pub struct PartGeometry {
    pub submesh: u32,
    triangles: Vec<[Vec3; 3]>,
    nodes: Vec<Node>,
    pub edges: Vec<[Vec3; 2]>,
}

impl PartGeometry {
    fn new(submesh: u32, mut triangles: Vec<[Vec3; 3]>) -> Self {
        let mut edges = Vec::new();
        let mut seen = HashSet::new();
        for triangle in &triangles {
            for (a, b) in [(0, 1), (1, 2), (2, 0)] {
                let mut key = [
                    triangle[a].to_array().map(f32::to_bits),
                    triangle[b].to_array().map(f32::to_bits),
                ];
                key.sort_unstable();
                if edges.len() < 120_000 && seen.insert(key) {
                    edges.push([triangle[a], triangle[b]]);
                }
            }
        }
        let mut nodes = Vec::new();
        let count = triangles.len();
        Self::build(&mut triangles, &mut nodes, 0..count);
        Self {
            submesh,
            triangles,
            nodes,
            edges,
        }
    }

    fn build(
        triangles: &mut [[Vec3; 3]],
        nodes: &mut Vec<Node>,
        range: std::ops::Range<usize>,
    ) -> usize {
        let mut low = Vec3::splat(f32::INFINITY);
        let mut high = Vec3::splat(f32::NEG_INFINITY);
        for point in triangles[range.clone()].iter().flatten() {
            low = low.min(*point);
            high = high.max(*point);
        }
        let index = nodes.len();
        nodes.push(Node {
            low,
            high,
            range: range.clone(),
            children: None,
        });
        if range.len() > 8 {
            let extent = high - low;
            let axis = if extent.x >= extent.y && extent.x >= extent.z {
                0
            } else if extent.y >= extent.z {
                1
            } else {
                2
            };
            triangles[range.clone()].sort_unstable_by(|a, b| {
                let center = |t: &[Vec3; 3]| t[0][axis] + t[1][axis] + t[2][axis];
                center(a).total_cmp(&center(b))
            });
            let mid = range.start + range.len() / 2;
            let left = Self::build(triangles, nodes, range.start..mid);
            let right = Self::build(triangles, nodes, mid..range.end);
            nodes[index].children = Some((left, right));
        }
        index
    }

    fn hit(&self, origin: Vec3, direction: Vec3, maximum: f32) -> Option<f32> {
        let mut best = maximum;
        let mut hit = None;
        let mut stack = vec![0];
        while let Some(index) = stack.pop() {
            let node = &self.nodes[index];
            if !ray_box(origin, direction, node.low, node.high, best) {
                continue;
            }
            if let Some((left, right)) = node.children {
                stack.extend([left, right]);
                continue;
            }
            for triangle in &self.triangles[node.range.clone()] {
                if let Some(distance) =
                    ray_triangle(origin, direction, *triangle).filter(|d| *d < best)
                {
                    best = distance;
                    hit = Some(distance);
                }
            }
        }
        hit
    }

    pub fn bounds(&self, transform: Mat4) -> (Vec3, Vec3) {
        let root = &self.nodes[0];
        let mut low = Vec3::splat(f32::INFINITY);
        let mut high = Vec3::splat(f32::NEG_INFINITY);
        for x in [root.low.x, root.high.x] {
            for y in [root.low.y, root.high.y] {
                for z in [root.low.z, root.high.z] {
                    let point = transform.transform_point3(Vec3::new(x, y, z));
                    low = low.min(point);
                    high = high.max(point);
                }
            }
        }
        (low, high)
    }
}

#[derive(Debug, Default)]
pub struct PreviewGeometry {
    pub parts: Vec<PartGeometry>,
}

impl PreviewGeometry {
    pub fn from_mesh(mesh: &WorkingMesh) -> Self {
        let mut parts = BTreeMap::<u32, Vec<[Vec3; 3]>>::new();
        for (_, face) in mesh.faces() {
            let points = face
                .vertices
                .map(|h| mesh.vertex(h).map(|v| Vec3::from_array(v.position)));
            if let [Some(a), Some(b), Some(c)] = points {
                parts.entry(face.submesh).or_default().push([a, b, c]);
            }
        }
        Self {
            parts: parts
                .into_iter()
                .map(|(id, t)| PartGeometry::new(id, t))
                .collect(),
        }
    }

    pub fn pick(
        &self,
        origin: Vec3,
        direction: Vec3,
        maximum: f32,
        visible: &HashSet<u32>,
        transform: impl Fn(u32) -> Mat4,
    ) -> Option<u32> {
        let mut best = maximum;
        let mut result = None;
        for part in &self.parts {
            if !visible.contains(&part.submesh) {
                continue;
            }
            let inverse = transform(part.submesh).inverse();
            if !inverse.is_finite() {
                continue;
            }
            // Keep direction unnormalized after inverse transform: t remains a
            // world-space ray distance even for non-uniformly scaled parts.
            if let Some(distance) = part.hit(
                inverse.transform_point3(origin),
                inverse.transform_vector3(direction),
                best,
            ) {
                best = distance;
                result = Some(part.submesh);
            }
        }
        result
    }
}

fn ray_box(origin: Vec3, direction: Vec3, low: Vec3, high: Vec3, maximum: f32) -> bool {
    let mut near: f32 = 0.0;
    let mut far = maximum;
    for axis in 0..3 {
        if direction[axis].abs() < 1.0e-12 {
            if origin[axis] < low[axis] || origin[axis] > high[axis] {
                return false;
            }
        } else {
            let a = (low[axis] - origin[axis]) / direction[axis];
            let b = (high[axis] - origin[axis]) / direction[axis];
            near = near.max(a.min(b));
            far = far.min(a.max(b));
            if near > far {
                return false;
            }
        }
    }
    true
}

fn ray_triangle(origin: Vec3, direction: Vec3, triangle: [Vec3; 3]) -> Option<f32> {
    let a = triangle[1] - triangle[0];
    let b = triangle[2] - triangle[0];
    let cross = direction.cross(b);
    let determinant = a.dot(cross);
    if determinant.abs() < 1.0e-10 {
        return None;
    }
    let delta = origin - triangle[0];
    let u = delta.dot(cross) / determinant;
    let q = delta.cross(a);
    let v = direction.dot(q) / determinant;
    let distance = b.dot(q) / determinant;
    (u >= -1.0e-6 && v >= -1.0e-6 && u + v <= 1.0 + 1.0e-6 && distance >= 0.0).then_some(distance)
}

pub struct SceneView<'a> {
    pub scene: &'a Value,
    pub presentation: &'a Value,
    pub geometry: &'a PreviewGeometry,
}
impl SceneView<'_> {
    /// The on-model handles follow visible editable geometry, independently of
    /// the authored placement pivot (which must stay unchanged for export).
    pub fn gizmo_anchor(&self) -> Option<Vec3> {
        if self.presentation["display"]["gizmo_centered"].as_bool() != Some(true) {
            let pivot = vector(self.scene.get("placement_pivot"), Vec3::ZERO);
            return Some(upright_turn(self.scene) * pivot);
        }
        let editable = editable_indices(self.scene);
        let visible = self.visible_submeshes();
        self.bounds_of(|part| editable.contains(&part) && visible.contains(&part))
            .map(|(low, high)| (low + high) * 0.5)
    }

    fn bounds_of(&self, wanted: impl Fn(u32) -> bool) -> Option<(Vec3, Vec3)> {
        let mut bounds: Option<(Vec3, Vec3)> = None;
        for part in &self.geometry.parts {
            if !wanted(part.submesh) {
                continue;
            }
            let (low, high) = part.bounds(self.submesh_model_matrix(part.submesh));
            if low.is_finite() && high.is_finite() {
                bounds = Some(bounds.map_or((low, high), |(a, b)| (a.min(low), b.max(high))));
            }
        }
        bounds
    }

    /// The visible model without the character around it, or the character when it is alone.
    pub fn framed_bounds(&self) -> Option<(Vec3, Vec3)> {
        let visible = self.visible_submeshes();
        let character = character_indices(self.scene);
        self.bounds_of(|part| visible.contains(&part) && !character.contains(&part))
            .or_else(|| self.bounds_of(|part| visible.contains(&part)))
    }

    /// Where the guide grid lies: with a character in the scene, under their feet.
    pub fn grid_origin(&self, authored: Vec3) -> Vec3 {
        if character_indices(self.scene).is_empty() {
            return authored;
        }
        let visible = self.visible_submeshes();
        let mut origin = upright_turn(self.scene) * authored;
        if let Some((low, _)) = self.bounds_of(|part| visible.contains(&part)) {
            origin.y = low.y;
        }
        origin
    }

    /// Everything visible, parts drawn as lines included, when some are: the floor lies
    /// under all of it, not only under the parts the renderer fills.
    pub fn floor_bounds(&self) -> Option<(Vec3, Vec3)> {
        let visible = self.visible_submeshes();
        if wire_reference_indices(self.scene, self.presentation).is_disjoint(&visible) {
            return None;
        }
        self.bounds_of(|part| visible.contains(&part))
    }

    /// Which way two models stand beside each other: to the right of the first view. An item in
    /// a hand is seen from beside its bearer, where a fixed axis can point at the eye.
    fn beside(&self) -> Vec3 {
        let look = vector(
            self.scene["framing"]["initial_view"].get("view_direction"),
            Vec3::ZERO,
        );
        let right = Vec3::new(look.x, 0.0, look.z).cross(Vec3::Y);
        if character_indices(self.scene).is_empty() || right.length_squared() < 1.0e-6 {
            return Vec3::X;
        }
        right.normalize()
    }

    pub fn submesh_model_matrix(&self, source_submesh: u32) -> Mat4 {
        let editable = editable_indices(self.scene);
        let reference = reference_indices(self.scene);
        let mut matrix = if reference.contains(&source_submesh) {
            role_model_matrix(self.scene, "reference")
        } else if editable.contains(&source_submesh) {
            role_model_matrix(self.scene, "editable")
        } else {
            Mat4::IDENTITY
        };
        let source_part = self.source_part_index(source_submesh);
        if let Some(part) = self
            .presentation
            .get("part_transforms")
            .and_then(Value::as_object)
            .and_then(|items| items.get(source_part.to_string().as_str()))
        {
            matrix *= placement_matrix(part);
        }
        let comparison_mode = self
            .presentation
            .get("comparison_mode")
            .and_then(Value::as_str)
            .or_else(|| self.scene.get("comparison_mode").and_then(Value::as_str))
            .unwrap_or("replacement_only");
        if comparison_mode == "side_by_side" {
            let extent = self
                .scene
                .get("framing")
                .and_then(|value| value.get("extent"))
                .and_then(Value::as_f64)
                .unwrap_or(1.0) as f32;
            let split = self
                .presentation
                .get("side_by_side_split_ratio")
                .and_then(Value::as_f64)
                .unwrap_or(0.5)
                .clamp(0.18, 0.82) as f32;
            let side_offset = (extent.max(0.01) * 0.65).max(0.05);
            let aside = self.beside();
            // The character holds the item, not the original beside it.
            let original = reference.contains(&source_submesh)
                && !character_indices(self.scene).contains(&source_submesh);
            let translation = if original {
                aside * -side_offset * split.recip().min(4.0)
            } else {
                aside * side_offset * (1.0 - split).recip().min(4.0)
            };
            matrix = Mat4::from_translation(translation) * matrix;
        }
        matrix
    }

    pub fn visible_submeshes(&self) -> HashSet<u32> {
        let mut visible = scene_role_indices(self.scene);
        if visible.is_empty() {
            visible.extend(self.geometry.parts.iter().map(|part| part.submesh));
        }
        let active = self
            .presentation
            .get("active_view")
            .and_then(Value::as_str)
            .unwrap_or_else(|| {
                match self
                    .presentation
                    .get("comparison_mode")
                    .or_else(|| self.scene.get("comparison_mode"))
                    .and_then(Value::as_str)
                {
                    Some("original_only") => "reference",
                    Some("overlay" | "side_by_side") => "comparison",
                    _ => "editable",
                }
            });
        if !scene_role_indices(self.scene).is_empty() && active == "editable" {
            // The character was asked for on its own, whatever the item is compared with.
            visible = editable_indices(self.scene);
            visible.extend(character_indices(self.scene));
        } else if !scene_role_indices(self.scene).is_empty() && active == "reference" {
            visible = reference_indices(self.scene);
            if visible.is_subset(&character_indices(self.scene)) {
                // Nothing was imported: the item in the scene is the original.
                visible.extend(editable_indices(self.scene));
            }
        }
        if let Some(hidden) = self
            .presentation
            .get("visibility")
            .and_then(|value| value.get("hidden_submesh_indices"))
            .and_then(Value::as_array)
        {
            let hidden = hidden
                .iter()
                .filter_map(Value::as_u64)
                .filter_map(|value| u32::try_from(value).ok())
                .collect::<HashSet<_>>();
            visible.retain(|index| !hidden.contains(&self.source_part_index(*index)));
        }
        visible
    }

    pub fn source_part_index(&self, scene_submesh: u32) -> u32 {
        self.scene
            .get("part_identities")
            .and_then(Value::as_array)
            .and_then(|identities| {
                identities.iter().find_map(|identity| {
                    (identity.get("scene_submesh_index").and_then(Value::as_u64)
                        == Some(u64::from(scene_submesh)))
                    .then(|| {
                        identity
                            .get("source_submesh_index")
                            .and_then(Value::as_u64)
                            .and_then(|value| u32::try_from(value).ok())
                            .unwrap_or(scene_submesh)
                    })
                })
            })
            .unwrap_or(scene_submesh)
    }
}

pub fn snapshot_presentation(presentation: &Value) -> Value {
    let mut result = serde_json::Map::new();
    for key in [
        "active_view",
        "comparison_mode",
        "visibility",
        "uv",
        "part_transforms",
        "side_by_side_split_ratio",
    ] {
        if let Some(value) = presentation.get(key) {
            result.insert(key.into(), value.clone());
        }
    }
    Value::Object(result)
}

pub fn prepare_snapshot(
    mesh: &WorkingMesh,
    geometry: &PreviewGeometry,
    scene: &Value,
    presentation: &Value,
    profile: &str,
    revision: u64,
) -> (DrawSnapshot, Option<Vec<u32>>) {
    let view = SceneView {
        scene,
        presentation,
        geometry,
    };
    let mut visible = view.visible_submeshes();
    for index in wire_reference_indices(scene, presentation) {
        visible.remove(&index);
    }
    let mut snapshot = mesh.draw_snapshot_for_submeshes(&visible);
    if presentation["uv"]["flip_v"].as_bool().unwrap_or(false) {
        for uv in &mut snapshot.uvs {
            uv[1] = 1.0 - uv[1];
        }
        // Flipping V mirrors the bitangent, so authored tangents change handedness.
        for tangent in &mut snapshot.tangents {
            tangent[3] = -tangent[3];
        }
    }

    let editable = editable_indices(scene);
    let gpu_scene_transform = profile == "static_replacement"
        && !editable.is_empty()
        && presentation
            .get("part_transforms")
            .and_then(Value::as_object)
            .is_none_or(serde_json::Map::is_empty)
        && presentation
            .get("comparison_mode")
            .and_then(Value::as_str)
            .or_else(|| scene.get("comparison_mode").and_then(Value::as_str))
            != Some("side_by_side");
    let mut scene_roles = gpu_scene_transform.then(|| Vec::with_capacity(snapshot.positions.len()));
    let matrices: HashMap<_, _> = geometry
        .parts
        .iter()
        .map(|part| {
            let model = view.submesh_model_matrix(part.submesh);
            (
                part.submesh,
                (model, Mat3::from_mat4(model).inverse().transpose()),
            )
        })
        .collect();
    let mut snapshot_index = 0usize;
    for (_handle, vertex) in mesh.vertices() {
        let source_submesh = match vertex.provenance {
            Provenance::Source { submesh, .. } => submesh,
            Provenance::Generated { .. } => 0,
        };
        if !visible.contains(&source_submesh) {
            continue;
        }
        let editable_role = gpu_scene_transform && editable.contains(&source_submesh);
        if let Some(roles) = &mut scene_roles {
            roles.push(u32::from(editable_role));
        }
        if !editable_role {
            let (matrix, normal_matrix) = matrices
                .get(&source_submesh)
                .copied()
                .unwrap_or((Mat4::IDENTITY, Mat3::IDENTITY));
            if let Some(position) = snapshot.positions.get_mut(snapshot_index) {
                *position = matrix
                    .transform_point3(Vec3::from_array(*position))
                    .to_array();
            }
            if let Some(normal) = snapshot.normals.get_mut(snapshot_index) {
                *normal = (normal_matrix * Vec3::from_array(*normal))
                    .normalize_or(Vec3::Y)
                    .to_array();
            }
            // Authored tangents turn with the part, as the positions do.
            if let Some(tangent) = snapshot.tangents.get_mut(snapshot_index) {
                let turned = (Mat3::from_mat4(matrix)
                    * Vec3::new(tangent[0], tangent[1], tangent[2]))
                .normalize_or_zero();
                tangent[0] = turned.x;
                tangent[1] = turned.y;
                tangent[2] = turned.z;
                if Mat3::from_mat4(matrix).determinant() < 0.0 {
                    tangent[3] = -tangent[3];
                }
            }
        }
        snapshot_index = snapshot_index.saturating_add(1);
    }
    {
        snapshot.draw_revision = snapshot
            .draw_revision
            .wrapping_mul(1_099_511_628_211)
            .wrapping_add(revision);
        snapshot.fingerprint = format!("{}:scene:{}", snapshot.fingerprint, revision);
    }
    (snapshot, scene_roles)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn centered_gizmo_tracks_visible_editable_geometry_and_keeps_the_authored_pivot() {
        let geometry = PreviewGeometry {
            parts: vec![
                PartGeometry::new(
                    0,
                    vec![[
                        Vec3::new(-2., 8., 0.),
                        Vec3::new(2., 8., 0.),
                        Vec3::new(0., 10., 0.),
                    ]],
                ),
                PartGeometry::new(1, vec![[Vec3::ZERO, Vec3::X * 100., Vec3::Y * 100.]]),
            ],
        };
        let mut scene = serde_json::json!({
            "placement_pivot": [0, 0, 0],
            "framing": {"extent": 2},
            "roles": {
                "editable": {"submesh_indices": [0], "model_matrix": Mat4::IDENTITY.to_cols_array()},
                "reference": {"submesh_indices": [1]}
            }
        });
        let mut presentation =
            serde_json::json!({"comparison_mode": "overlay", "display": {"gizmo_centered": true}});
        let anchor = |scene: &Value, presentation: &Value| {
            SceneView {
                scene,
                presentation,
                geometry: &geometry,
            }
            .gizmo_anchor()
        };
        assert_eq!(anchor(&scene, &presentation), Some(Vec3::new(0., 9., 0.)));
        scene["roles"]["editable"]["model_matrix"] =
            serde_json::json!(Mat4::from_translation(Vec3::new(3., 2., 1.)).to_cols_array());
        assert_eq!(anchor(&scene, &presentation), Some(Vec3::new(3., 11., 1.)));
        presentation["comparison_mode"] = serde_json::json!("side_by_side");
        assert!(
            anchor(&scene, &presentation)
                .unwrap()
                .abs_diff_eq(Vec3::new(5.6, 11., 1.), 1e-5)
        );
        presentation["comparison_mode"] = serde_json::json!("original_only");
        assert_eq!(
            anchor(&scene, &presentation),
            None,
            "a hidden model has no transform handles"
        );
        presentation["comparison_mode"] = serde_json::json!("overlay");
        presentation["visibility"] = serde_json::json!({"hidden_submesh_indices": [0]});
        assert_eq!(anchor(&scene, &presentation), None);
        presentation["display"]["gizmo_centered"] = serde_json::json!(false);
        assert_eq!(
            anchor(&scene, &presentation),
            Some(Vec3::ZERO),
            "effect anchors retain their authored position"
        );
        assert_eq!(scene["placement_pivot"], serde_json::json!([0, 0, 0]));
    }

    #[test]
    fn texture_upgrade_retains_the_completed_drag_and_new_scene_data() {
        let moved = Mat4::from_translation(Vec3::new(2.0, 3.0, 4.0)).to_cols_array();
        let current = serde_json::json!({
            "source_identity": "same-mesh", "automatic_alignment": {"source_anchor": [0, 0, 0]},
            "placement": {"translation": [2, 3, 4]}, "placement_pivot": [2, 3, 4],
            "roles": {"editable": {"model_matrix": moved}}, "effects_overlay": "old"
        });
        let mut replacement = serde_json::json!({
            "source_identity": "same-mesh", "automatic_alignment": {"source_anchor": [0, 0, 0]},
            "placement": {"translation": [0, 0, 0]}, "placement_pivot": [0, 0, 0],
            "roles": {"editable": {"model_matrix": Mat4::IDENTITY.to_cols_array(), "submesh_indices": [0, 1]}},
            "effects_overlay": "new"
        });
        assert!(retain_live_placement(&current, &mut replacement, false));
        assert_eq!(replacement["placement"], current["placement"]);
        assert_eq!(replacement["placement_pivot"], current["placement_pivot"]);
        assert_eq!(
            role_model_matrix(&replacement, "editable"),
            Mat4::from_cols_array(&moved)
        );
        assert_eq!(replacement["effects_overlay"], "new");
        assert_eq!(
            replacement["roles"]["editable"]["submesh_indices"],
            serde_json::json!([0, 1])
        );
        assert!(!retain_live_placement(&current, &mut replacement, false));
    }

    #[test]
    fn package_reset_changed_source_and_new_fit_keep_the_requested_placement() {
        let current = serde_json::json!({
            "source_identity": "same-mesh", "automatic_alignment": {"source_anchor": [0, 0, 0]},
            "placement": {"translation": [2, 3, 4]}
        });
        let base = serde_json::json!({
            "source_identity": "same-mesh", "automatic_alignment": {"source_anchor": [0, 0, 0]},
            "placement": {"translation": [0, 0, 0]}
        });
        for (reset, identity, anchor) in [
            (true, "same-mesh", [0, 0, 0]),
            (false, "other-mesh", [0, 0, 0]),
            (false, "same-mesh", [1, 0, 0]),
        ] {
            let mut replacement = base.clone();
            replacement["source_identity"] = serde_json::json!(identity);
            replacement["automatic_alignment"]["source_anchor"] = serde_json::json!(anchor);
            let expected = replacement.clone();
            assert!(!retain_live_placement(&current, &mut replacement, reset));
            assert_eq!(replacement, expected);
        }
        let mut unidentified = serde_json::json!({"placement": {"translation": [0, 0, 0]}});
        assert!(!retain_live_placement(
            &Value::Null,
            &mut unidentified,
            false
        ));
    }
    use serde_json::json;

    /// A sword of one part, one part of the original drawn as lines, and a body of one part
    /// that the sword's own axes lay on its side: its height runs along X.
    fn held_scene() -> (Value, PreviewGeometry) {
        let slab = |low: Vec3, high: Vec3| {
            vec![
                [low, high, Vec3::new(high.x, low.y, low.z)],
                [low, high, Vec3::new(low.x, high.y, high.z)],
            ]
        };
        let geometry = PreviewGeometry {
            parts: vec![
                PartGeometry::new(0, slab(Vec3::new(-0.1, -0.1, 0.), Vec3::new(0.1, 0.1, 1.))),
                PartGeometry::new(1, slab(Vec3::new(-0.1, -0.1, 0.), Vec3::new(0.1, 0.1, 1.2))),
                PartGeometry::new(2, slab(Vec3::new(-1., -0.8, -0.3), Vec3::new(0.8, 0., 0.1))),
            ],
        };
        let scene = json!({
            "placement_pivot": [0.5, 0, 0],
            "comparison_mode": "overlay",
            "roles": {
                "editable": {"submesh_indices": [0], "model_matrix": Mat4::IDENTITY.to_cols_array()},
                "reference": {"submesh_indices": [1, 2]}
            },
            // Row vectors: the item's X points up, its Y to the left.
            "character": {"submesh_indices": [2], "upright_turn": [0, 1, 0, -1, 0, 0, 0, 0, 1]}
        });
        (scene, geometry)
    }

    #[test]
    fn a_character_stands_upright_around_the_item_it_holds() {
        let (scene, geometry) = held_scene();
        let turn = upright_turn(&scene);
        assert!((turn * Vec3::X).abs_diff_eq(Vec3::Y, 1.0e-5));
        assert!((turn * Vec3::Y).abs_diff_eq(-Vec3::X, 1.0e-5));
        let presentation = json!({});
        let view = SceneView {
            scene: &scene,
            presentation: &presentation,
            geometry: &geometry,
        };
        // Everything turns together, so the hand stays where it was on the handle.
        let (low, high) = view.floor_bounds().unwrap();
        assert!((low.y + 1.).abs() < 1.0e-5 && (high.y - 0.8).abs() < 1.0e-5);
        assert!((view.grid_origin(Vec3::ZERO).y + 1.).abs() < 1.0e-5);
        assert!(
            view.gizmo_anchor()
                .unwrap()
                .abs_diff_eq(Vec3::Y * 0.5, 1.0e-5)
        );
        // The sword is framed, not the whole person.
        let (low, high) = view.framed_bounds().unwrap();
        assert!((low.z).abs() < 1.0e-5 && (high.z - 1.2).abs() < 1.0e-5);
        assert!(low.y > -0.2 && high.y < 0.2);
    }

    #[test]
    fn a_character_is_a_body_and_the_original_stays_lines() {
        let (mut scene, geometry) = held_scene();
        assert_eq!(
            wire_reference_indices(&scene, &json!({})),
            HashSet::from([1])
        );
        assert!(
            wire_reference_indices(&scene, &json!({"comparison_mode": "side_by_side"})).is_empty()
        );
        let view = |presentation: &Value| {
            let view = SceneView {
                scene: &scene,
                presentation,
                geometry: &geometry,
            };
            let place = |part| view.submesh_model_matrix(part).w_axis.x;
            (view.visible_submeshes(), [place(0), place(1), place(2)])
        };
        let alone = view(&json!({"comparison_mode": "replacement_only"}));
        assert_eq!(alone.0, HashSet::from([0, 2]), "the item in the hand");
        let (all, [item, original, character]) = view(&json!({"comparison_mode": "side_by_side"}));
        assert_eq!(all.len(), 3);
        assert!(character == item && original < item);
        // The first view looks along X, so the original stands beside the item along Z.
        scene["framing"]["initial_view"] = json!({"view_direction": [1, -0.3, 0]});
        let beside = json!({"comparison_mode": "side_by_side"});
        let view = SceneView {
            scene: &scene,
            presentation: &beside,
            geometry: &geometry,
        };
        let apart = view.submesh_model_matrix(0).w_axis - view.submesh_model_matrix(1).w_axis;
        assert!(apart.x.abs() < 1.0e-5 && apart.z > 0.5, "{apart}");
        // With nothing imported the item is the original, so its view is not empty.
        let mut alone = scene.clone();
        alone["roles"]["reference"]["submesh_indices"] = json!([2]);
        let original_only = json!({"comparison_mode": "original_only"});
        let seen = |scene: &Value| {
            SceneView {
                scene,
                presentation: &original_only,
                geometry: &geometry,
            }
            .visible_submeshes()
        };
        assert_eq!(seen(&alone), HashSet::from([0, 2]));
        assert_eq!(seen(&scene), HashSet::from([1, 2]));
        let hidden = json!({"visibility": {"hidden_submesh_indices": [0, 1]}});
        let view = SceneView {
            scene: &scene,
            presentation: &hidden,
            geometry: &geometry,
        };
        assert!(view.floor_bounds().is_none(), "nothing is drawn as lines");
        let (low, _) = view.framed_bounds().unwrap();
        assert!((low.y + 1.).abs() < 1.0e-5, "a character alone is framed");
        // Without a character every scene keeps its own axes and its grid.
        scene.as_object_mut().unwrap().remove("character");
        assert_eq!(upright_turn(&scene), Quat::IDENTITY);
        assert_eq!(
            wire_reference_indices(&scene, &json!({})),
            HashSet::from([1, 2])
        );
        let view = SceneView {
            scene: &scene,
            presentation: &hidden,
            geometry: &geometry,
        };
        assert_eq!(view.grid_origin(Vec3::ONE), Vec3::ONE);
        // A turn that would squash or mirror the scene is not used.
        for turn in [
            json!([2, 0, 0, 0, 1, 0, 0, 0, 1]),
            json!([-1, 0, 0, 0, 1, 0, 0, 0, 1]),
            json!([1, 0, 0, 0, 1, 0, 0, 0]),
            json!(["a", 0, 0, 0, 1, 0, 0, 0, 1]),
        ] {
            scene["character"] = json!({"upright_turn": turn});
            assert_eq!(upright_turn(&scene), Quat::IDENTITY);
        }
    }

    #[test]
    fn placement_matches_python_euler_and_scale_order() {
        let value = json!({"rotation_degrees":[30,0,90],"scale":[2,1,1]});
        let (matrix, _) = placed_scene(&json!({}), &value);
        assert!(
            matrix
                .transform_point3(Vec3::X)
                .abs_diff_eq(Vec3::new(0., 2., 0.), 1.0e-5)
        );
        let expected = Mat4::from_rotation_z(90_f32.to_radians())
            * Mat4::from_rotation_x(30_f32.to_radians())
            * Mat4::from_scale(Vec3::new(2., 1., 1.));
        assert!(matrix.abs_diff_eq(expected, 1.0e-5));
    }

    #[test]
    fn automatic_anchor_remains_fixed_under_manual_rotation() {
        let automatic = Mat4::from_translation(Vec3::new(10., 20., 30.));
        let scene = json!({"automatic_alignment":{"model_matrix":automatic.to_cols_array(),"source_anchor":[1,2,3]}});
        let (matrix, pivot) = placed_scene(
            &scene,
            &json!({"rotation_degrees":[45,30,90],"scale":[2,3,4],"translation":[4,5,6]}),
        );
        assert!(pivot.abs_diff_eq(Vec3::new(15., 27., 39.), 1.0e-5));
        assert!(
            matrix
                .transform_point3(Vec3::new(1., 2., 3.))
                .abs_diff_eq(pivot, 1.0e-5)
        );
    }

    #[test]
    fn picking_uses_intersection_depth_and_respects_empty_visibility() {
        let triangle = |z| {
            [
                Vec3::new(-10., -10., z),
                Vec3::new(10., -10., z),
                Vec3::new(0., 10., z),
            ]
        };
        let geometry = PreviewGeometry {
            parts: vec![
                PartGeometry::new(0, vec![triangle(2.)]),
                PartGeometry::new(1, vec![triangle(4.)]),
            ],
        };
        assert_eq!(
            geometry.pick(Vec3::ZERO, Vec3::Z, 100., &HashSet::new(), |_| {
                Mat4::IDENTITY
            }),
            None
        );
        assert_eq!(
            geometry.pick(Vec3::ZERO, Vec3::Z, 100., &HashSet::from([0, 1]), |_| {
                Mat4::IDENTITY
            }),
            Some(0)
        );
        assert_eq!(
            geometry.pick(Vec3::ZERO, Vec3::Z, 100., &HashSet::from([0, 1]), |part| {
                if part == 0 {
                    Mat4::from_scale(Vec3::splat(3.))
                } else {
                    Mat4::IDENTITY
                }
            }),
            Some(1)
        );
    }

    #[test]
    fn visible_snapshot_and_bounds_use_current_transforms_and_hide_all() {
        let document = cdmw_formats::decode_mesh(
            &cdmw_formats::synthetic::triangle_pam("test.dds"),
            cdmw_formats::MeshFormat::Pam,
        )
        .unwrap();
        let mesh = WorkingMesh::from_document(&document).unwrap();
        let geometry = PreviewGeometry::from_mesh(&mesh);
        let scene = serde_json::json!({});
        let hidden = serde_json::json!({"visibility":{"hidden_submesh_indices":[0]}});
        let (snapshot, _) = prepare_snapshot(&mesh, &geometry, &scene, &hidden, "read_only", 1);
        assert!(snapshot.positions.is_empty());
        let presentation =
            serde_json::json!({"part_transforms":{"0":{"translation":[10,20,30],"scale":[2,3,4]}}});
        let view = SceneView {
            scene: &scene,
            presentation: &presentation,
            geometry: &geometry,
        };
        let matrix = view.submesh_model_matrix(0);
        let (low, high) = geometry.parts[0].bounds(matrix);
        let (snapshot, _) =
            prepare_snapshot(&mesh, &geometry, &scene, &presentation, "read_only", 2);
        for point in snapshot.positions {
            let point = Vec3::from_array(point);
            assert!(point.cmpge(low).all() && point.cmple(high).all());
        }
        // triangle_pam spans [-1,1] in X/Y and lies at Z=-1.
        assert!(low.abs_diff_eq(Vec3::new(8., 17., 26.), 1.0e-5));
        assert!(high.abs_diff_eq(Vec3::new(12., 23., 26.), 1.0e-5));
    }

    #[test]
    fn authored_tangents_turn_with_the_part_and_flip_handedness_with_v() {
        let mut document = cdmw_formats::decode_mesh(
            &cdmw_formats::synthetic::triangle_pam("test.dds"),
            cdmw_formats::MeshFormat::Pam,
        )
        .unwrap();
        for submesh in &mut document.lods[0].submeshes {
            submesh.tangents = vec![[1.0, 0.0, 0.0, 1.0]; submesh.positions.len()];
        }
        let mesh = WorkingMesh::from_document(&document).unwrap();
        let geometry = PreviewGeometry::from_mesh(&mesh);
        let scene = serde_json::json!({});
        let (plain, _) = prepare_snapshot(
            &mesh,
            &geometry,
            &scene,
            &serde_json::json!({}),
            "read_only",
            1,
        );
        assert!(!plain.tangents.is_empty());
        assert!(
            plain
                .tangents
                .iter()
                .all(|t| (t[0] - 1.0).abs() < 1.0e-5 && t[3] > 0.0)
        );
        // A quarter turn about Z takes +X to +Y.
        let turned = serde_json::json!({"part_transforms":{"0":{"rotation_degrees":[0,0,90]}}});
        let (snapshot, _) = prepare_snapshot(&mesh, &geometry, &scene, &turned, "read_only", 2);
        for tangent in &snapshot.tangents {
            assert!(
                Vec3::new(tangent[0], tangent[1], tangent[2]).abs_diff_eq(Vec3::Y, 1.0e-4),
                "{tangent:?}"
            );
            assert!(tangent[3] > 0.0);
        }
        let flipped = serde_json::json!({"uv":{"flip_v":true}});
        let (snapshot, _) = prepare_snapshot(&mesh, &geometry, &scene, &flipped, "read_only", 3);
        assert!(snapshot.tangents.iter().all(|t| t[3] < 0.0));
    }

    #[test]
    fn ray_pick_handles_a_triangle_crossing_the_viewport_and_local_depth_order() {
        // At the pointer, the tilted triangle is nearer, even though its
        // average vertex depth is farther than the flat triangle's depth.
        let tilted = [
            Vec3::new(-1., -1., 2.),
            Vec3::new(20., -1., 30.),
            Vec3::new(-1., 20., 30.),
        ];
        let flat = [
            Vec3::new(-10., -10., 8.),
            Vec3::new(10., -10., 8.),
            Vec3::new(0., 10., 8.),
        ];
        let geometry = PreviewGeometry {
            parts: vec![
                PartGeometry::new(0, vec![tilted]),
                PartGeometry::new(1, vec![flat]),
            ],
        };
        assert_eq!(
            geometry.pick(Vec3::ZERO, Vec3::Z, 100., &HashSet::from([0, 1]), |_| {
                Mat4::IDENTITY
            }),
            Some(0)
        );
        assert_eq!(
            geometry.pick(Vec3::ZERO, Vec3::Z, 1., &HashSet::from([0, 1]), |_| {
                Mat4::IDENTITY
            }),
            None
        );
    }
}
