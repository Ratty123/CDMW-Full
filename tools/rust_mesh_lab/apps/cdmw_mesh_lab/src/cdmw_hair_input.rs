//! Production pointer dispatch for direct lock editing.
use super::*;

fn resample_draw_points(points: &[[f32; 3]], count: usize, root_span: f32) -> Vec<[f32; 3]> {
    if points.len() < 2 {
        return points.to_vec();
    }
    let mut lengths = vec![0.0];
    for pair in points.windows(2) {
        lengths.push(lengths.last().unwrap() + Vec3::from(pair[0]).distance(Vec3::from(pair[1])));
    }
    let total = *lengths.last().unwrap();
    let root_span = root_span.min(total * 0.25);
    let root_samples = if root_span > 0.0 { 8.min(count / 4) } else { 0 };
    let mut result = vec![points[0]];
    let mut segment = 0;
    for i in 1..count - 1 {
        let distance = if i <= root_samples {
            root_span * i as f32 / root_samples as f32
        } else {
            root_span
                + (total - root_span) * (i - root_samples) as f32
                    / (count - 1 - root_samples) as f32
        };
        while segment + 2 < points.len() && lengths[segment + 1] < distance {
            segment += 1;
        }
        let t =
            (distance - lengths[segment]) / (lengths[segment + 1] - lengths[segment]).max(1e-12);
        result.push(
            Vec3::from(points[segment])
                .lerp(Vec3::from(points[segment + 1]), t)
                .to_array(),
        );
    }
    result.push(*points.last().unwrap());
    result
}

/// Guide points for a drawn lock: about one per card width, so short locks do
/// not spend the PAC part's vertex budget like long ones. At least 32 points
/// keep the eight root-transition samples and the crease filter's rows.
pub(super) fn draw_point_count(points: &[[f32; 3]], width: f32) -> usize {
    let length: f32 = points
        .windows(2)
        .map(|p| Vec3::from(p[0]).distance(Vec3::from(p[1])))
        .sum();
    ((length / width.max(0.008)).ceil() as usize + 1).clamp(32, hair::MAX_POINTS)
}

fn smooth_draw_points(points: &[[f32; 3]], smoothing: f32, width: f32) -> Vec<[f32; 3]> {
    let length: f32 = points
        .windows(2)
        .map(|p| Vec3::from(p[0]).distance(Vec3::from(p[1])))
        .sum();
    let count = ((length / (width * 0.15).max(0.0001)).ceil() as usize + 1).clamp(32, 512);
    let points = resample_draw_points(points, count, 0.0);
    // Symmetric spatial filtering keeps the tip under the pointer; a temporal
    // trailing filter would make drawing feel delayed and depend on frame rate.
    let points = hair::smooth_guide_points(&points, (width * smoothing).min(length * 0.1));
    let count = draw_point_count(&points, width);
    resample_draw_points(&points, count, width * 2.0)
}

fn draw_shape_point(shape: DrawShape, start: Vec2, end: Vec2, t: f32, bend: f32) -> Vec2 {
    let delta = end - start;
    let across = Vec2::new(-delta.y, delta.x);
    match shape {
        DrawShape::Arc => start.lerp(end, t) + across * (2.0 * t * (1.0 - t) * bend),
        DrawShape::Circle => {
            let angle = std::f32::consts::TAU * t;
            (start + end) * 0.5 - delta * (0.5 * angle.cos()) + across * (0.5 * angle.sin())
        }
        _ => start.lerp(end, t),
    }
}

#[test]
fn hair_spatial_smoothing_reduces_jitter_without_trailing_the_pointer() {
    let path: Vec<_> = (0..201)
        .map(|i| [i as f32 * 0.001, 0.2, (i as f32 * 1.3).sin() * 0.001])
        .collect();
    let raw = smooth_draw_points(&path, 0.0, 0.012);
    let smooth = smooth_draw_points(&path, 1.0, 0.012);
    let jitter = |points: &[[f32; 3]]| {
        points
            .windows(3)
            .map(|p| (p[0][2] - 2.0 * p[1][2] + p[2][2]).abs())
            .sum::<f32>()
    };
    assert!(jitter(&smooth) < jitter(&raw) * 0.7);
    assert_eq!(smooth[0], path[0]);
    assert_eq!(smooth.last(), path.last());
}

#[test]
fn hair_draw_smoothing_is_independent_of_pointer_sample_density() {
    let sparse: Vec<_> = (0..41)
        .map(|i| [i as f32 * 0.004, 0.2, (i as f32 * 1.7).sin() * 0.002])
        .collect();
    let mut dense = vec![sparse[0]];
    for pair in sparse.windows(2) {
        for i in 1..=12 {
            dense.push(
                Vec3::from(pair[0])
                    .lerp(Vec3::from(pair[1]), i as f32 / 12.0)
                    .to_array(),
            );
        }
    }
    let a = smooth_draw_points(&sparse, 0.8, 0.012);
    let b = smooth_draw_points(&dense, 0.8, 0.012);
    let error = a
        .iter()
        .zip(&b)
        .map(|(p, q)| Vec3::from(*p).distance(Vec3::from(*q)))
        .fold(0.0_f32, f32::max);
    assert!(
        error < 0.00001,
        "mouse sample density changed smoothing by {error}"
    );
    assert_eq!(a[0], sparse[0]);
    assert_eq!(a.last(), sparse.last());
}

impl LabApplication {
    pub(crate) fn handle_hair_selection_action(&mut self, action: &UiAction) -> bool {
        if !self.hair.active()
            || self.cdmw_state["replacement"]["comparison"]
                .as_str()
                .is_some_and(|v| v != "edit")
            || !matches!(
                action,
                UiAction::ClearSelection
                    | UiAction::SelectAllVertices
                    | UiAction::SelectAllEdges
                    | UiAction::SelectAllFaces
                    | UiAction::InvertSelection(_)
            )
        {
            return false;
        }
        let visible = self.cdmw_visible_submeshes();
        let locks = self
            .hair
            .state
            .as_ref()
            .unwrap()
            .locks
            .iter()
            .filter(|l| {
                !l.vertices.is_empty() && visible.as_ref().is_none_or(|v| v.contains(&l.part))
            })
            .map(|l| l.id as usize);
        self.hair.selected = match action {
            UiAction::ClearSelection => HashSet::new(),
            UiAction::InvertSelection(_) => locks
                .filter(|id| !self.hair.selected.contains(id))
                .collect(),
            _ => locks.collect(),
        };
        // Hair selection is local lock state. A mesh selection refresh would
        // replace the authored preview with the host's retained donor document.
        self.egui_context.request_repaint();
        true
    }

    pub(super) fn lock_at(&self, point: Vec2, rect: egui::Rect) -> Option<(u64, u32, f32)> {
        let scene = self.hair.scene.as_ref()?;
        let (origin, direction, _) = self.camera.screen_ray(point, rect)?;
        let hit = scene.picking.hit(
            &scene.frame.positions,
            &scene.frame.indices,
            origin,
            direction,
        )?;
        let face = &scene.frame.indices[hit.triangle * 3..hit.triangle * 3 + 3];
        let id = scene
            .vertex_locks
            .get(face[0] as usize)
            .copied()
            .flatten()?;
        let along: f32 = face
            .iter()
            .zip(hit.barycentric)
            .map(|(v, w)| scene.vertex_along.get(*v as usize).copied().unwrap_or(0.0) * w)
            .sum();
        Some((id, along.floor() as u32, along.fract()))
    }

    fn pick_hair_scalp(&self, origin: Vec3, direction: Vec3) -> Option<Attachment> {
        let scene = self.hair.scene.as_ref()?;
        let state = self.hair.state.as_ref()?;
        let (min, max) = hair_bounds(state);
        let pivot = self.hair.simulation.as_ref().map_or(
            Vec3::new((min.x + max.x) * 0.5, min.y, (min.z + max.z) * 0.5),
            |s| s.pivot,
        );
        let pose = hair::PreviewPose::at(
            pivot,
            (max.y - min.y).max(0.01),
            self.hair
                .simulation
                .as_ref()
                .map_or(0.0, |s| s.elapsed as f32),
            self.hair.head_test,
        );
        let origin = pivot + pose.head.inverse() * (origin - pivot - pose.translation);
        let hit = scene.scalp_picking.hit(
            &state.scalp.positions,
            &scene.scalp_indices,
            origin,
            pose.head.inverse() * direction,
        )?;
        Some(Attachment {
            triangle: hit.triangle as u32,
            barycentric: hit.barycentric,
        })
    }

    fn brush_locks(&self, point: Vec2, rect: egui::Rect) -> Vec<u64> {
        self.brushed_hair_hits(point, rect, false)
            .into_iter()
            .map(|(id, _, _)| id)
            .collect()
    }

    fn brushed_hair_hits(
        &self,
        point: Vec2,
        rect: egui::Rect,
        all_rows: bool,
    ) -> Vec<(u64, u32, f32)> {
        self.hair_brush_hits(point, rect, all_rows, None)
    }

    fn hair_brush_hits(
        &self,
        point: Vec2,
        rect: egui::Rect,
        all_rows: bool,
        mut local_faces: Option<&mut Vec<(u64, u32, [u32; 3])>>,
    ) -> Vec<(u64, u32, f32)> {
        let Some(scene) = &self.hair.scene else {
            return vec![];
        };
        let nearest = self.hair.tool == Some(HairTool::Cut);
        let mut candidates = Vec::new();
        let mut ids = BTreeSet::new();
        let mut hits = Vec::new();
        let radius = self.hair.radius;
        let view = self.camera.view_projection(rect);
        let ndc = Vec2::new(
            (point.x - rect.left()) / rect.width() * 2.0 - 1.0,
            1.0 - (point.y - rect.top()) / rect.height() * 2.0,
        );
        let extent = Vec2::new(2.0 * radius / rect.width(), 2.0 * radius / rect.height());
        let [x, y, z, w] = [view.row(0), view.row(1), view.row(2), view.row(3)];
        let planes = [
            x - w * (ndc.x - extent.x),
            w * (ndc.x + extent.x) - x,
            y - w * (ndc.y - extent.y),
            w * (ndc.y + extent.y) - y,
            z,
            w - z,
        ];
        // Test actual card surfaces inside the circle. Fixed centre/rim rays
        // miss short or thin locks even when the brush visibly covers them.
        scene.picking.visit_frustum_candidates(&planes, |triangle| {
            let face = &scene.frame.indices[triangle * 3..triangle * 3 + 3];
            let Some(id) = scene.vertex_locks[face[0] as usize] else {
                return;
            };
            if local_faces.is_none() && !nearest && !all_rows && ids.contains(&(id, 0)) {
                return;
            }
            // Physics paint follows the brush unless selection masking is
            // explicitly enabled; a leftover grooming selection is not a mask.
            if all_rows
                && self.hair.physics_selected_only
                && !self.hair.selected.contains(&(id as usize))
            {
                return;
            }
            let projected = |vertex: u32| {
                let clip = view * Vec3::from(scene.frame.positions[vertex as usize]).extend(1.0);
                (clip.is_finite() && clip.w > 1e-6).then(|| {
                    Vec2::new(
                        rect.left() + (clip.x / clip.w + 1.0) * 0.5 * rect.width(),
                        rect.top() + (1.0 - clip.y / clip.w) * 0.5 * rect.height(),
                    )
                })
            };
            let (Some(a), Some(b), Some(c)) =
                (projected(face[0]), projected(face[1]), projected(face[2]))
            else {
                return;
            };
            let cross = [
                (b - a).perp_dot(point - a),
                (c - b).perp_dot(point - b),
                (a - c).perp_dot(point - c),
            ];
            let mut closest = point;
            if !cross.iter().all(|v| *v >= 0.0) && !cross.iter().all(|v| *v <= 0.0) {
                closest = [a, b, c]
                    .into_iter()
                    .zip([b, c, a])
                    .map(|(start, end)| {
                        let edge = end - start;
                        let along = (point - start).dot(edge) / edge.length_squared().max(1e-12);
                        start + edge * along.clamp(0.0, 1.0)
                    })
                    .min_by(|a, b| {
                        a.distance_squared(point)
                            .total_cmp(&b.distance_squared(point))
                    })
                    .unwrap();
            }
            if closest.distance_squared(point) > radius * radius {
                return;
            }
            // Nudge off shared triangle edges before the depth test. The same
            // resident scene preserves scalp occlusion and part visibility.
            let sample = closest.lerp((a + b + c) / 3.0, 0.0001);
            if let Some(faces) = local_faces.as_mut() {
                let Some((origin, direction, _)) = self.camera.screen_ray(sample, rect) else {
                    return;
                };
                let Some(hit) = scene.picking.hit(
                    &scene.frame.positions,
                    &scene.frame.indices,
                    origin,
                    direction,
                ) else {
                    return;
                };
                // A shared lock id is not a visibility test: the same connected
                // scalp shell may also cover the opposite side of the head.
                if hit.triangle != triangle {
                    return;
                }
                let part = scene.frame.triangle_materials[triangle];
                if let Some((_, first, _, _)) = scene.parts.iter().find(|p| p.0 == part) {
                    faces.push((
                        id,
                        part,
                        [
                            face[0] - *first as u32,
                            face[1] - *first as u32,
                            face[2] - *first as u32,
                        ],
                    ));
                }
                return;
            }
            if nearest {
                candidates.push((closest.distance_squared(point), id, sample));
            } else if let Some(hit) = self.lock_at(sample, rect).filter(|hit| hit.0 == id) {
                let row = if all_rows {
                    hit.1 as usize + usize::from(hit.2 >= 0.5)
                } else {
                    0
                };
                if ids.insert((id, row)) {
                    hits.push(hit);
                }
            }
        });
        // Only Cut needs the position nearest the brush centre on each lock.
        // Other brushes stop projecting a lock as soon as a visible hit is found.
        candidates.sort_by(|a, b| a.0.total_cmp(&b.0));
        for (_, id, sample) in candidates {
            if !all_rows && ids.contains(&(id, 0)) {
                continue;
            }
            if let Some(hit) = self.lock_at(sample, rect).filter(|hit| hit.0 == id) {
                let row = if all_rows {
                    hit.1 as usize + usize::from(hit.2 >= 0.5)
                } else {
                    0
                };
                if ids.insert((id, row)) {
                    hits.push(hit);
                }
            }
        }
        hits
    }

    pub(crate) fn handle_hair_input(&mut self, ui: &egui::Ui, rect: egui::Rect) -> bool {
        if !self.hair.active()
            || self.cdmw_state["replacement"]["comparison"]
                .as_str()
                .is_some_and(|v| v != "edit")
        {
            return false;
        }
        let modifiers = ui.input(|i| i.modifiers);
        if ui.input(|i| i.key_pressed(egui::Key::Escape)) {
            self.cancel_hair_stroke();
            return true;
        }
        // Delete is the rebindable hair.delete_guides shortcut.
        let pointer = ui
            .input(|i| i.pointer.hover_pos())
            .map(|p| Vec2::new(p.x, p.y));
        let hit = pointer.and_then(|p| self.lock_at(p, rect));
        self.hair.hover = hit.map(|h| h.0);
        let events: Vec<_> = self.pointer_events.drain().collect();
        for (index, event) in events.iter().enumerate() {
            let endpoint_tool = self.hair.tool == Some(HairTool::Move)
                || (self.hair.tool == Some(HairTool::Guide)
                    && self.hair.draw_shape != DrawShape::Freehand);
            if endpoint_tool
                && !modifiers.alt
                && !modifiers.shift
                && matches!(event, ViewportPointerEvent::PrimaryMoved(_))
                && matches!(
                    events.get(index + 1),
                    Some(ViewportPointerEvent::PrimaryMoved(_))
                )
            {
                continue;
            }
            self.dispatch_hair_pointer(
                *event,
                rect,
                modifiers.ctrl,
                modifiers.alt,
                modifiers.shift,
            );
        }
        // A release can be lost when the embedded window loses pointer capture.
        // Do not leave an abandoned local stroke holding Finish/history busy.
        if (self.hair.stroke_start.is_some() || self.hair.stroke.is_some())
            && !ui.input(|i| i.pointer.primary_down())
        {
            self.cancel_hair_stroke();
            self.raw_primary_captured = false;
        }
        if ui.rect_contains_pointer(rect) {
            let scroll = ui.input(|i| i.smooth_scroll_delta.y);
            if scroll.abs() > 0.0 {
                self.camera.zoom(scroll);
            }
        }
        true
    }

    pub(crate) fn dispatch_hair_pointer(
        &mut self,
        event: ViewportPointerEvent,
        rect: egui::Rect,
        ctrl: bool,
        alt: bool,
        shift: bool,
    ) {
        if alt || shift {
            self.cancel_hair_stroke();
            match event {
                ViewportPointerEvent::PrimaryPressed(p) => {
                    self.hair.last_pointer = Some(p);
                }
                ViewportPointerEvent::PrimaryMoved(p) => {
                    if let Some(old) = self.hair.last_pointer.replace(p) {
                        if shift {
                            self.camera.pan(p - old, rect);
                        } else {
                            self.camera.orbit(p - old);
                        }
                    }
                }
                ViewportPointerEvent::PrimaryReleased(_) => self.hair.last_pointer = None,
                ViewportPointerEvent::Orbit(d) => self.camera.orbit(d),
                ViewportPointerEvent::Pan(d) => self.camera.pan(d, rect),
            }
            return;
        }
        match event {
            ViewportPointerEvent::PrimaryPressed(point)
                if self.hair_input_ready() || self.hair_draw_input_ready() =>
            {
                let hit = self.lock_at(point, rect);
                self.hair.stroke_primary = hit.map(|h| h.0);
                self.hair.move_anchor = hit.and_then(|(id, segment, t)| {
                    let state = self.hair.state.as_ref()?;
                    let gi = state.locks.iter().find(|l| l.id == id)?.guide? as usize;
                    let points = &state.guides.get(gi)?.points;
                    if points.len() < 2 {
                        return None;
                    }
                    let mut lengths = vec![0.0];
                    for pair in points.windows(2) {
                        lengths.push(
                            lengths.last().unwrap()
                                + Vec3::from(pair[0]).distance(Vec3::from(pair[1])),
                        );
                    }
                    let i = (segment as usize).min(points.len() - 2);
                    let along = (lengths[i] + (lengths[i + 1] - lengths[i]) * t)
                        / lengths.last().unwrap().max(1e-6);
                    Some((
                        along,
                        Vec3::from(points[i]).lerp(Vec3::from(points[i + 1]), t),
                    ))
                });
                self.hair.stroke_distances.clear();
                self.hair.cuts.clear();
                self.hair.erased_faces.clear();
                self.hair.stroke_start = Some(point);
                self.hair.last_pointer = Some(point);
                self.hair.stroke_changed = false;
                self.hair.drawing.clear();
                if self.hair.tool == Some(HairTool::Select) {
                    if let Some((id, _, _)) = hit {
                        if ctrl {
                            if !self.hair.selected.remove(&(id as usize)) {
                                self.hair.selected.insert(id as usize);
                            }
                        } else {
                            self.hair.selected = HashSet::from([id as usize]);
                        }
                    } else if !ctrl {
                        self.hair.selected.clear();
                    }
                    return;
                }
                if self.hair.tool == Some(HairTool::Move) {
                    if let Some((id, _, _)) = hit {
                        if !self.hair.selected.contains(&(id as usize)) {
                            self.hair.selected = HashSet::from([id as usize]);
                        }
                    } else {
                        self.hair.feedback =
                            "Click a visible hair lock to select it, then drag.".into();
                        self.hair.stroke_start = None;
                        return;
                    }
                }
                if self.hair.tool == Some(HairTool::Cut) {
                    self.hair.restart_after_stroke |= self.hair.playing;
                    self.hair.playing = false;
                    self.hair_stroke_point(rect, point, false);
                    return;
                }
                self.hair.restart_after_stroke |= self.hair.playing;
                self.hair.playing = false;
                self.hair.stroke = self.hair.state.clone();
                self.hair.drawing_samples.clear();
                if self.hair.tool == Some(HairTool::Erase) {
                    self.hair.selected.clear();
                }
                self.hair_stroke_point(rect, point, !ctrl && self.hair.draw_follow_scalp);
            }
            ViewportPointerEvent::PrimaryPressed(_) => {
                self.hair.feedback =
                    "Finishing the previous hair edit. Drawing will be ready when it completes."
                        .into();
            }
            ViewportPointerEvent::PrimaryMoved(point) => {
                if self.hair.stroke_start.is_some() {
                    self.hair_stroke_point(rect, point, !ctrl && self.hair.draw_follow_scalp);
                }
            }
            ViewportPointerEvent::PrimaryReleased(point) => {
                if self.hair.stroke_start.is_none() {
                    return;
                }
                if self.hair.tool == Some(HairTool::Select) {
                    if let Some(start) = self.hair.stroke_start
                        && start.distance(point) > 5.0
                    {
                        self.select_hair_marquee(start, point, rect, ctrl);
                    }
                } else if self.hair.tool == Some(HairTool::Cut) {
                    self.hair_stroke_point(rect, point, false);
                    let cuts = std::mem::take(&mut self.hair.cuts);
                    if let Some(mut state) = self
                        .hair
                        .state
                        .as_ref()
                        .filter(|_| !cuts.is_empty())
                        .cloned()
                    {
                        state.revision += 1;
                        self.queue_hair(
                            state,
                            "Cut hair",
                            Preparation::Cut(
                                cuts.into_iter()
                                    .map(|(id, (segment, t))| (id, segment, t))
                                    .collect(),
                                self.hair.symmetry,
                            ),
                        );
                    }
                } else {
                    self.hair_stroke_point(rect, point, !ctrl && self.hair.draw_follow_scalp);
                    // Finish any sub-step left at the end of a grooming stroke.
                    if self.uses_distance_brush()
                        && self.hair.last_pointer.is_some_and(|p| p != point)
                    {
                        self.hair_stroke_sample(rect, point, false);
                    }
                    if let Some(mut state) = self.hair.stroke.take() {
                        if matches!(self.hair.tool, Some(HairTool::Guide | HairTool::Paint))
                            && self
                                .hair
                                .stroke_start
                                .is_some_and(|start| start.distance(point) < 2.0)
                        {
                            self.hair.stroke_changed = false;
                            self.hair.selected.retain(|id| {
                                self.hair
                                    .state
                                    .as_ref()
                                    .is_some_and(|s| s.locks.iter().any(|l| l.id == *id as u64))
                            });
                        }
                        if self.hair.stroke_changed {
                            state.revision += 1;
                            let operation = match self.hair.tool {
                                Some(HairTool::Physics) => Preparation::Metadata,
                                Some(HairTool::Guide | HairTool::Paint) => Preparation::Draw,
                                Some(HairTool::Erase) => Preparation::Erase(
                                    self.hair.selected.iter().map(|i| *i as u64).collect(),
                                    std::mem::take(&mut self.hair.erased_faces),
                                ),
                                _ => Preparation::Deform,
                            };
                            let label = if self.hair.tool == Some(HairTool::Physics) {
                                "Paint hair physics"
                            } else {
                                "Groom hair"
                            };
                            self.queue_hair(state, label, operation);
                        }
                    }
                }
                self.hair.stroke_start = None;
                self.hair.last_pointer = None;
                self.hair.drawing.clear();
                self.hair.drawing_samples.clear();
                // Erase gathers the locks it removes in the selection; they are gone now.
                if self.hair.tool == Some(HairTool::Erase) {
                    self.hair.selected.clear();
                }
                // Keep the edited rest pose visible while its worker publishes.
                // Resume at the same procedural pose after preparation completes.
                // Selecting edits nothing and never paused the preview, so it leaves it running.
                if self.hair.tool != Some(HairTool::Select) {
                    self.hair.playing = self.hair.restart_after_stroke && self.hair.job.is_none();
                    self.hair.last_tick = Instant::now();
                    if self.hair.playing {
                        self.hair.restart_after_stroke = false;
                    }
                }
                if let Some(scene) = &mut self.hair.scene {
                    scene.applied = false;
                }
            }
            ViewportPointerEvent::Orbit(delta) => self.camera.orbit(delta),
            ViewportPointerEvent::Pan(delta) => self.camera.pan(delta, rect),
        }
    }

    pub(crate) fn cancel_hair_stroke(&mut self) -> bool {
        if self.hair.stroke_start.is_none() && self.hair.stroke.is_none() {
            return false;
        }
        let editing = self.hair.stroke.is_some() || self.hair.tool != Some(HairTool::Select);
        self.hair.stroke = None;
        self.hair.stroke_start = None;
        self.hair.stroke_changed = false;
        for id in &self.hair.drawing {
            self.hair.drawn_previews.remove(id);
        }
        self.hair.drawing.clear();
        self.hair.drawing_samples.clear();
        self.hair.last_pointer = None;
        self.hair.move_anchor = None;
        self.hair.cuts.clear();
        self.hair.erased_faces.clear();
        if self.hair.tool == Some(HairTool::Erase) {
            self.hair.selected.clear();
        }
        self.hair.scene = None;
        if editing {
            self.hair.playing = self.hair.restart_after_stroke;
        }
        self.hair.restart_after_stroke = false;
        self.hair.last_tick = Instant::now();
        self.pointer_events.clear();
        true
    }

    fn select_hair_marquee(&mut self, start: Vec2, end: Vec2, rect: egui::Rect, add: bool) {
        let box_rect =
            egui::Rect::from_two_pos(egui::pos2(start.x, start.y), egui::pos2(end.x, end.y));
        let Some(scene) = &self.hair.scene else {
            return;
        };
        let mut selected = HashSet::new();
        for (vertex, id) in scene.vertex_locks.iter().enumerate() {
            let Some(id) = id else {
                continue;
            };
            if selected.contains(&(*id as usize)) {
                continue;
            }
            let Some(p) = self
                .camera
                .project(Vec3::from(scene.frame.positions[vertex]), rect)
            else {
                continue;
            };
            if box_rect.contains(egui::pos2(p.screen.x, p.screen.y))
                && (self.hair.select_through
                    || self.lock_at(p.screen, rect).is_some_and(|hit| hit.0 == *id))
            {
                selected.insert(*id as usize);
            }
        }
        if !add {
            self.hair.selected.clear();
        }
        self.hair.selected.extend(selected);
    }

    fn uses_distance_brush(&self) -> bool {
        matches!(
            self.hair.tool,
            Some(HairTool::Lengthen | HairTool::Smooth | HairTool::Curl | HairTool::Clump)
        )
    }

    fn hair_stroke_point(&mut self, rect: egui::Rect, pointer: Vec2, follow_scalp: bool) {
        let previous = self.hair.last_pointer.unwrap_or(pointer);
        if self.uses_distance_brush() {
            // Integrate coverage at fixed screen distances. Sampling the event
            // endpoint alone gives edge locks an entire fast stroke or none.
            // The last accepted sample stays as the anchor across mouse events.
            let delta = pointer - previous;
            let distance = delta.length();
            let spacing = (self.hair.radius * 0.05).clamp(1.0, 2.0);
            let steps = (distance / spacing).floor().min(256.0) as usize;
            if steps == 0 {
                return;
            }
            let step = delta * (spacing / distance).max(1.0 / 256.0);
            for i in 1..=steps {
                self.hair_stroke_sample(rect, previous + step * i as f32, false);
            }
            return;
        }
        let steps = if matches!(
            self.hair.tool,
            Some(HairTool::Cut | HairTool::Erase | HairTool::Comb)
        ) {
            (pointer.distance(previous) / (self.hair.radius * 0.5).max(1.0))
                .ceil()
                .clamp(1.0, 256.0) as usize
        } else {
            1
        };
        for sample in 1..=steps {
            self.hair_stroke_sample(
                rect,
                previous.lerp(pointer, sample as f32 / steps as f32),
                follow_scalp,
            );
        }
    }

    fn hair_stroke_sample(&mut self, rect: egui::Rect, pointer: Vec2, follow_scalp: bool) {
        if self.hair.tool == Some(HairTool::Cut) {
            self.hair.last_pointer = Some(pointer);
            for (id, segment, t) in self.brushed_hair_hits(pointer, rect, false) {
                let Some(lock) = self
                    .hair
                    .state
                    .as_ref()
                    .and_then(|s| s.locks.iter().find(|l| l.id == id))
                else {
                    continue;
                };
                if lock.guide.is_none() {
                    self.hair.feedback = "Correct this lock's root before cutting".into();
                    continue;
                }
                let cut = self.hair.cuts.entry(id).or_insert((segment, t));
                if segment as f32 + t < cut.0 as f32 + cut.1 {
                    *cut = (segment, t);
                }
            }
            return;
        }
        let Some(mut state) = self.hair.stroke.take() else {
            return;
        };
        let previous = self.hair.last_pointer.replace(pointer).unwrap_or(pointer);
        let distance = pointer.distance(previous);
        let tool = self.hair.tool.unwrap_or(HairTool::Select);
        // Measure from the last accepted draw sample. Updating this anchor on
        // every subpixel event used to discard slow/high-frequency strokes forever.
        if matches!(tool, HairTool::Guide | HairTool::Paint)
            && !self.hair.drawing.is_empty()
            && distance < 0.5
        {
            self.hair.last_pointer = Some(previous);
            self.hair.stroke = Some(state);
            return;
        }
        let hit = self.lock_at(pointer, rect);
        let result: Result<(), String> = (|| {
            if tool == HairTool::Physics {
                let steps = (distance / (self.hair.radius * 0.5).max(1.0))
                    .ceil()
                    .clamp(1.0, 256.0) as usize;
                let mut rows = BTreeSet::new();
                for sample in 1..=steps {
                    rows.extend(
                        self.brushed_hair_hits(
                            previous.lerp(pointer, sample as f32 / steps as f32),
                            rect,
                            true,
                        )
                        .into_iter()
                        .map(|(id, segment, t)| (id, segment as usize + usize::from(t >= 0.5))),
                    );
                }
                for (id, row) in rows {
                    let Some(lock) = state.locks.iter().find(|lock| lock.id == id) else {
                        continue;
                    };
                    let Some(gi) = lock.guide else {
                        self.hair.feedback =
                            "Set a grooming root before painting physics on this section.".into();
                        continue;
                    };
                    let mut targets = vec![(gi as usize, row)];
                    if self.hair.symmetry
                        && let Some(pair) = lock
                            .mirrored
                            .and_then(|id| state.locks.iter().find(|l| l.id == id))
                            .and_then(|l| l.guide)
                    {
                        let other_row = (row as f32
                            * (state.guides[pair as usize].points.len() - 1) as f32
                            / (state.guides[gi as usize].points.len() - 1) as f32)
                            .round() as usize;
                        targets.push((pair as usize, other_row));
                    }
                    for (gi, row) in targets {
                        let guide = &mut state.guides[gi];
                        if row == 0
                            || row >= guide.points.len()
                            || guide.is_pinned(row) == self.hair.paint_static
                        {
                            continue;
                        }
                        if guide.pinned.is_empty() {
                            guide.pinned = vec![false; guide.points.len()];
                        }
                        guide.pinned[row] = self.hair.paint_static;
                        self.hair.stroke_changed = true;
                    }
                }
                return Ok(());
            }
            if tool == HairTool::Erase {
                let mut ids = vec![];
                if self.hair.erase_whole_locks {
                    ids = self.brush_locks(pointer, rect);
                } else {
                    let mut faces = vec![];
                    self.hair_brush_hits(pointer, rect, false, Some(&mut faces));
                    for (id, part, face) in faces {
                        if state
                            .locks
                            .iter()
                            .any(|l| l.id == id && l.kind == LockKind::Generated)
                        {
                            ids.push(id);
                        } else {
                            self.hair.stroke_changed |=
                                self.hair.erased_faces.entry(part).or_default().insert(face);
                        }
                    }
                }
                if self.hair.symmetry {
                    let pairs: Vec<_> = state
                        .locks
                        .iter()
                        .filter(|l| ids.contains(&l.id))
                        .filter_map(|l| l.mirrored)
                        .collect();
                    ids.extend(pairs);
                }
                for id in ids {
                    self.hair.stroke_changed |= self.hair.selected.insert(id as usize);
                }
                return Ok(());
            }
            if tool == HairTool::Guide || tool == HairTool::Paint {
                if self.hair.drawing.is_empty() {
                    let ray = self
                        .camera
                        .screen_ray(pointer, rect)
                        .ok_or("Point at the scalp to draw")?;
                    let Some(root) = self.pick_hair_scalp(ray.0, ray.1) else {
                        return Err("Start the stroke on the scalp".into());
                    };
                    let position = state.scalp.point(&root).map_err(|e| e.to_string())?;
                    let normal = self
                        .hair
                        .scene
                        .as_ref()
                        .and_then(|scene| {
                            scene.scalp_picking.nearest(
                                &state.scalp.positions,
                                &scene.scalp_indices,
                                position,
                            )
                        })
                        .map_or_else(
                            || state.scalp.normal(&root).normalize_or_zero(),
                            |(_, normal)| normal,
                        );
                    let draw_group = state
                        .groups
                        .iter()
                        .find(|g| g.id == self.hair.group)
                        .or_else(|| state.groups.first())
                        .ok_or("Missing hair material")?;
                    let group = draw_group.id;
                    let part = draw_group.part;
                    let lock_uv_rect =
                        (self.hair.atlas != draw_group.uv_rect).then_some(self.hair.atlas);
                    let width_scale = (self.hair.width / draw_group.width).clamp(0.02, 20.0);
                    let guide = state.guides.len() as u32;
                    if guide as usize + if self.hair.symmetry { 2 } else { 1 } > hair::MAX_GUIDES {
                        return Err("Hair guide limit reached".into());
                    }
                    state.guides.push(hair::Guide {
                        pinned: vec![],
                        root,
                        group,
                        points: vec![position.to_array(), (position + normal * 0.002).to_array()],
                    });
                    let id = state.next_lock_id;
                    state.next_lock_id += 1;
                    state.locks.push(locks::HairLock {
                        id,
                        part,
                        guide: Some(guide),
                        vertices: vec![],
                        kind: LockKind::Generated,
                        mirrored: None,
                        width_scale,
                        cards: self.hair.density,
                        uv_rect: lock_uv_rect,
                    });
                    self.hair.drawing.push(id);
                    // The tiny seed keeps the in-progress state valid, but is
                    // replaced by the actual stroke direction on the first move.
                    self.hair.drawing_samples = vec![position.to_array()];
                    if self.hair.symmetry && position.x.abs() > 0.001 {
                        let attachment = state.scalp.nearest(position * Vec3::new(-1.0, 1.0, 1.0));
                        let mirrored = state.scalp.point(&attachment).map_err(|e| e.to_string())?;
                        let gi = state.guides.len() as u32;
                        let pair = state.next_lock_id;
                        state.next_lock_id += 1;
                        state.guides.push(hair::Guide {
                            pinned: vec![],
                            root: attachment,
                            group,
                            points: vec![
                                mirrored.to_array(),
                                (mirrored + normal * Vec3::new(-1.0, 1.0, 1.0) * 0.002).to_array(),
                            ],
                        });
                        state.locks.last_mut().unwrap().mirrored = Some(pair);
                        state.locks.push(locks::HairLock {
                            id: pair,
                            part,
                            guide: Some(gi),
                            vertices: vec![],
                            kind: LockKind::Generated,
                            mirrored: Some(id),
                            width_scale,
                            cards: self.hair.density,
                            uv_rect: lock_uv_rect,
                        });
                        self.hair.drawing.push(pair);
                    }
                    self.hair.selected = self.hair.drawing.iter().map(|id| *id as usize).collect();
                } else if distance >= 0.5 {
                    let scene = self.hair.scene.as_ref().ok_or("The scalp is not ready")?;
                    let first = state
                        .locks
                        .iter()
                        .find(|l| l.id == self.hair.drawing[0])
                        .unwrap();
                    let root_position =
                        Vec3::from(state.guides[first.guide.unwrap() as usize].points[0]);
                    let anchor = if self.hair.draw_shape == DrawShape::Freehand {
                        Vec3::from(*self.hair.drawing_samples.last().unwrap())
                    } else {
                        root_position
                    };
                    let (min, max) = hair_bounds(&state);
                    let pivot = self.hair.simulation.as_ref().map_or(
                        Vec3::new((min.x + max.x) * 0.5, min.y, (min.z + max.z) * 0.5),
                        |s| s.pivot,
                    );
                    let pose = hair::PreviewPose::at(
                        pivot,
                        (max.y - min.y).max(0.01),
                        self.hair
                            .simulation
                            .as_ref()
                            .map_or(0.0, |s| s.elapsed as f32),
                        self.hair.head_test,
                    );
                    let delta = self.camera.plane_drag_delta(
                        self.camera.forward(),
                        pose.head_point(anchor),
                        self.camera
                            .project(pose.head_point(anchor), rect)
                            .map_or(previous, |p| p.screen),
                        pointer,
                        rect,
                    );
                    let free_tip = anchor + pose.head.inverse() * delta;
                    let surface = if follow_scalp {
                        self.camera
                            .screen_ray(pointer, rect)
                            .and_then(|ray| self.pick_hair_scalp(ray.0, ray.1))
                    } else {
                        None
                    };
                    let width = state
                        .groups
                        .iter()
                        .find(|g| g.id == self.hair.group)
                        .unwrap()
                        .width
                        * state
                            .locks
                            .iter()
                            .find(|l| Some(l.id) == self.hair.drawing.first().copied())
                            .map_or(1.0, |l| l.width_scale);
                    let clearance = width * 0.55 + self.hair.motion.collision_margin;
                    let tip = if let Some(root) = surface {
                        state.scalp.point(&root).map_err(|e| e.to_string())?
                    } else {
                        free_tip
                    };
                    if self.hair.draw_shape == DrawShape::Freehand {
                        let from = Vec3::from(*self.hair.drawing_samples.last().unwrap());
                        let steps = ((tip.distance(from) / (width * 0.15).max(0.0005)).ceil()
                            as usize)
                            .clamp(1, 64);
                        for step in 1..=steps {
                            let p = from.lerp(tip, step as f32 / steps as f32);
                            if p.distance(Vec3::from(*self.hair.drawing_samples.last().unwrap()))
                                >= 0.0001
                            {
                                self.hair.drawing_samples.push(p.to_array());
                            }
                        }
                    } else {
                        let start = self.hair.stroke_start.unwrap();
                        self.hair.drawing_samples = vec![root_position.to_array()];
                        for i in 1..hair::MAX_POINTS {
                            let screen = draw_shape_point(
                                self.hair.draw_shape,
                                start,
                                pointer,
                                i as f32 / (hair::MAX_POINTS - 1) as f32,
                                self.hair.arc_bend,
                            );
                            let attachment = follow_scalp
                                .then(|| {
                                    self.camera
                                        .screen_ray(screen, rect)
                                        .and_then(|ray| self.pick_hair_scalp(ray.0, ray.1))
                                })
                                .flatten();
                            let point = if let Some(attachment) = attachment {
                                state.scalp.point(&attachment).map_err(|e| e.to_string())?
                            } else {
                                root_position
                                    + pose.head.inverse()
                                        * self.camera.plane_drag_delta(
                                            self.camera.forward(),
                                            pose.head_point(root_position),
                                            start,
                                            screen,
                                            rect,
                                        )
                            };
                            self.hair.drawing_samples.push(point.to_array());
                        }
                    }
                    // Retain the pointer path separately from the bounded guide.
                    // Repeatedly deleting low-curvature points used to consume
                    // the entire budget at scalp seams and stretch long tails.
                    if self.hair.drawing_samples.len() > 4096 {
                        self.hair.drawing_samples =
                            resample_draw_points(&self.hair.drawing_samples, 2048, 0.0);
                    }
                    let samples = if self.hair.draw_shape == DrawShape::Freehand {
                        smooth_draw_points(
                            &self.hair.drawing_samples,
                            self.hair.draw_smoothing,
                            width,
                        )
                    } else {
                        resample_draw_points(
                            &self.hair.drawing_samples,
                            draw_point_count(&self.hair.drawing_samples, width),
                            width * 2.0,
                        )
                    };
                    for (i, id) in self.hair.drawing.iter().enumerate() {
                        let lock = state.locks.iter().find(|l| l.id == *id).unwrap();
                        let guide = &mut state.guides[lock.guide.unwrap() as usize];
                        let mirror = if i == 0 {
                            Vec3::ONE
                        } else {
                            Vec3::new(-1.0, 1.0, 1.0)
                        };
                        let mut points = vec![guide.points[0]];
                        let mut length = 0.0;
                        for pair in samples.windows(2) {
                            length += Vec3::from(pair[0]).distance(Vec3::from(pair[1]));
                            let margin = clearance * hair::root_blend(length, width);
                            let mut p = Vec3::from(pair[1]) * mirror;
                            // Preserve the drawn silhouette. Normal-only pushes
                            // can reverse adjacent samples at brows and seams,
                            // folding the cards despite a smooth pointer path.
                            if let Some(ray) = self
                                .camera
                                .project(pose.head_point(p), rect)
                                .and_then(|p| self.camera.screen_ray(p.screen, rect))
                            {
                                let origin = pivot
                                    + pose.head.inverse() * (ray.0 - pivot - pose.translation);
                                let direction = pose.head.inverse() * ray.1;
                                if let Some(hit) = scene.scalp_picking.hit(
                                    &state.scalp.positions,
                                    &scene.scalp_indices,
                                    origin,
                                    direction,
                                ) {
                                    // Use view-depth clearance, not division by
                                    // individual face normals. Near-tangent faces
                                    // otherwise create large depth spikes.
                                    let limit = hit.distance - margin;
                                    let depth = (p - origin).dot(direction).min(limit);
                                    p = origin + direction * depth;
                                }
                            }
                            if p.distance(Vec3::from(*points.last().unwrap())) >= 0.0001 {
                                points.push(p.to_array());
                            }
                        }
                        // Bridge small depth creases without moving the stroke
                        // sideways or pulling it into the scalp. Keep the root
                        // transition and the endpoint under direct user control.
                        for _ in 0..4 {
                            let before = points.clone();
                            for row in 9..points.len().saturating_sub(1) {
                                let p = Vec3::from(before[row]);
                                let mean = (Vec3::from(before[row - 1])
                                    + Vec3::from(before[row + 1]))
                                    * 0.5;
                                if let Some(ray) = self
                                    .camera
                                    .project(pose.head_point(p), rect)
                                    .and_then(|p| self.camera.screen_ray(p.screen, rect))
                                {
                                    let toward = pose.head.inverse() * -ray.1;
                                    points[row] =
                                        (p + toward * (mean - p).dot(toward).max(0.0) * 0.5)
                                            .to_array();
                                }
                            }
                        }
                        if points.len() > 2 {
                            self.hair.stroke_changed |= guide.points != points;
                            guide.points = points;
                        }
                    }
                }
                return Ok(());
            }
            if tool == HairTool::Root {
                if self.hair.selected.is_empty() {
                    return Err("Select hair sections, then click their shared scalp root".into());
                }
                let parts: BTreeSet<_> = state
                    .locks
                    .iter()
                    .filter(|l| self.hair.selected.contains(&(l.id as usize)))
                    .map(|l| l.part)
                    .collect();
                if parts.len() != 1 {
                    return Err(
                        "Group sections from one material at a time, then set their shared root"
                            .into(),
                    );
                }
                let ray = self
                    .camera
                    .screen_ray(pointer, rect)
                    .ok_or("Point at the scalp")?;
                let Some(root) = self.pick_hair_scalp(ray.0, ray.1) else {
                    return Err("Click the scalp to place the root".into());
                };
                if self.hair.selected.len() > 1 {
                    let selected = self.hair.selected.clone();
                    let id = *selected.iter().min().unwrap() as u64;
                    let vertices: Vec<_> = state
                        .locks
                        .iter()
                        .filter(|l| selected.contains(&(l.id as usize)))
                        .flat_map(|l| l.vertices.clone())
                        .collect();
                    let removed = state
                        .locks
                        .iter()
                        .filter(|l| selected.contains(&(l.id as usize)))
                        .filter_map(|l| l.guide.map(|g| g as usize))
                        .collect();
                    let part = *parts.first().unwrap();
                    locks::remove_guides(&mut state, &removed);
                    state.locks.retain(|l| !selected.contains(&(l.id as usize)));
                    state.locks.push(locks::HairLock {
                        id,
                        part,
                        guide: None,
                        vertices,
                        kind: LockKind::Unresolved,
                        mirrored: None,
                        width_scale: 1.0,
                        cards: 0,
                        uv_rect: None,
                    });
                    self.hair.selected = HashSet::from([id as usize]);
                }
                let position = state.scalp.point(&root).map_err(|e| e.to_string())?;
                let index = state
                    .locks
                    .iter()
                    .position(|l| self.hair.selected.contains(&(l.id as usize)))
                    .ok_or("Select a hair section")?;
                let lock = state.locks[index].clone();
                let doc = self
                    .hair
                    .preview
                    .as_ref()
                    .or(self.document.as_deref())
                    .ok_or("Loading hair")?;
                let part = &doc.lods[0].submeshes[lock.part as usize];
                let tip = lock
                    .vertices
                    .iter()
                    .map(|i| Vec3::from(part.positions[*i as usize]))
                    .max_by(|a, b| {
                        a.distance_squared(position)
                            .total_cmp(&b.distance_squared(position))
                    })
                    .ok_or("Empty hair section")?;
                let group = state
                    .groups
                    .iter()
                    .find(|g| g.part == lock.part)
                    .unwrap()
                    .id;
                let points = (0..16)
                    .map(|i| position.lerp(tip, i as f32 / 15.0).to_array())
                    .collect();
                let gi = if let Some(gi) = lock.guide {
                    let old = &state.guides[gi as usize];
                    let pinned = if old.pinned.is_empty() {
                        vec![]
                    } else {
                        (0..16)
                            .map(|row| {
                                old.is_pinned(
                                    (row as f32 / 15.0 * (old.points.len() - 1) as f32).round()
                                        as usize,
                                )
                            })
                            .collect()
                    };
                    state.guides[gi as usize] = hair::Guide {
                        pinned,
                        root,
                        group,
                        points,
                    };
                    gi
                } else {
                    let gi = state.guides.len() as u32;
                    state.guides.push(hair::Guide {
                        pinned: vec![],
                        root,
                        group,
                        points,
                    });
                    gi
                };
                state.locks[index].guide = Some(gi);
                state.locks[index].kind = LockKind::Bound;
                locks::bind_lock(&mut state, index, &part.positions, &part.normals)
                    .map_err(|e| e.to_string())?;
                self.hair.stroke_changed = true;
                return Ok(());
            }
            if distance < 0.001 {
                return Ok(());
            }
            let ids: HashSet<_> = if tool == HairTool::Move {
                self.hair.selected.iter().map(|i| *i as u64).collect()
            } else {
                self.brush_locks(pointer, rect).into_iter().collect()
            };
            let mut guides: Vec<_> = state
                .locks
                .iter()
                .filter(|l| ids.contains(&l.id))
                .filter_map(|l| l.guide.map(|g| g as usize))
                .collect();
            if guides.is_empty() {
                if hit.is_some() {
                    self.hair.feedback = if state.locks.iter().any(|lock| {
                        ids.contains(&lock.id) && lock.kind == LockKind::Unresolved
                    }) {
                        "This original section has no grooming guide. Use Set root / group selected sections to groom it."
                    } else {
                        "This section is rigid. Set a grooming root to reshape it."
                    }.into();
                }
                return Ok(());
            }
            if let Some(primary) = self
                .hair
                .stroke_primary
                .and_then(|id| state.locks.iter().find(|l| l.id == id))
                .and_then(|l| l.guide)
            {
                guides.sort_by_key(|g| if *g == primary as usize { 0 } else { 1 });
            }
            if tool == HairTool::Move {
                let before = self.hair.state.as_ref().ok_or("Loading hair")?;
                let (along, anchor) = self
                    .hair
                    .move_anchor
                    .ok_or("Click a visible hair lock to select it, then drag.")?;
                let (min, max) = hair_bounds(before);
                let pivot = self.hair.simulation.as_ref().map_or(
                    Vec3::new((min.x + max.x) * 0.5, min.y, (min.z + max.z) * 0.5),
                    |s| s.pivot,
                );
                let pose = hair::PreviewPose::at(
                    pivot,
                    (max.y - min.y).max(0.01),
                    self.hair
                        .simulation
                        .as_ref()
                        .map_or(0.0, |s| s.elapsed as f32),
                    self.hair.head_test,
                );
                let delta = pose.head.inverse()
                    * self.camera.plane_drag_delta(
                        self.camera.forward(),
                        pose.head_point(anchor),
                        self.hair.stroke_start.unwrap(),
                        pointer,
                        rect,
                    );
                let primary_left = before.guides[guides[0]].points[0][0] < 0.0;
                let mut affected: BTreeSet<_> = guides.iter().copied().collect();
                if self.hair.symmetry {
                    locks::extend_mirrored_guides(&state, &mut affected);
                }
                for gi in affected {
                    let old = &before.guides[gi];
                    let mut lengths = vec![0.0];
                    for pair in old.points.windows(2) {
                        lengths.push(
                            lengths.last().unwrap()
                                + Vec3::from(pair[0]).distance(Vec3::from(pair[1])),
                        );
                    }
                    let paired = before
                        .locks
                        .iter()
                        .any(|l| l.guide == Some(gi as u32) && l.mirrored.is_some());
                    let mirror =
                        if self.hair.symmetry && paired && (old.points[0][0] < 0.0) != primary_left
                        {
                            Vec3::new(-1.0, 1.0, 1.0)
                        } else {
                            Vec3::ONE
                        };
                    let group = before.groups.iter().find(|g| g.id == old.group).unwrap();
                    for i in 1..old.points.len() {
                        let t = lengths[i] / lengths.last().unwrap().max(1e-6);
                        let root = (t / along.max(0.02)).clamp(0.0, 1.0);
                        let weight = root
                            * root
                            * (3.0 - 2.0 * root)
                            * (-2.0 * ((t - along) / self.hair.move_reach).powi(2)).exp();
                        let mut point = Vec3::from(old.points[i]) + delta * mirror * weight;
                        if let Some(scene) = &self.hair.scene {
                            let margin = self.hair.motion.collision_margin
                                * hair::root_blend(lengths[i], group.width);
                            point = scene.scalp_picking.contact_with_reach(
                                &state.scalp.positions,
                                &scene.scalp_indices,
                                point,
                                margin,
                                delta.length() + group.width,
                            );
                        }
                        state.guides[gi].points[i] = point.to_array();
                    }
                }
                self.hair.stroke_changed = state.guides != before.guides;
                return Ok(());
            }
            let pivot = Vec3::from(state.guides[guides[0]].points[0]);
            let delta = self.hair.rotation.inverse()
                * self.camera.plane_drag_delta(
                    self.camera.forward(),
                    pivot,
                    previous,
                    pointer,
                    rect,
                );
            let strength = if matches!(tool, HairTool::Move | HairTool::Comb | HairTool::Lengthen) {
                if tool == HairTool::Move {
                    1.0
                } else {
                    self.hair.strength
                }
            } else {
                1.0 - (-distance * self.hair.strength / 40.0).exp()
            };
            let groom = match tool {
                HairTool::Smooth => Groom::Smooth,
                HairTool::Lengthen => Groom::Lengthen,
                HairTool::Curl => Groom::Curl,
                HairTool::Clump => Groom::Clump,
                _ => Groom::Comb,
            };
            if matches!(
                tool,
                HairTool::Smooth | HairTool::Curl | HairTool::Clump | HairTool::Lengthen
            ) {
                // Evaluate the rest shape at cumulative stroke distance. Splitting
                // the same stroke into more mouse events cannot amplify the tool.
                let mut affected: BTreeSet<_> = guides.iter().copied().collect();
                if self.hair.symmetry {
                    locks::extend_mirrored_guides(&state, &mut affected);
                }
                if let Some(before) = &self.hair.state {
                    for &gi in &affected {
                        state.guides[gi] = before.guides[gi].clone();
                        *self.hair.stroke_distances.entry(gi).or_default() += distance;
                    }
                }
                let total = affected
                    .iter()
                    .map(|g| self.hair.stroke_distances[g])
                    .fold(0.0_f32, f32::max);
                let direction = if tool == HairTool::Lengthen {
                    delta * (total / distance)
                } else {
                    delta
                };
                hair::groom(
                    &mut state,
                    &guides,
                    groom,
                    1.0,
                    direction.to_array(),
                    self.hair.symmetry,
                )
                .map_err(|e| e.to_string())?;
                // Each lock keeps its own travelled distance. A newly covered
                // lock must not reset the strength of locks already being groomed.
                if let Some(before) = &self.hair.state {
                    for gi in affected {
                        let strength = if tool == HairTool::Lengthen {
                            self.hair.strength * self.hair.stroke_distances[&gi] / total
                        } else {
                            1.0 - (-self.hair.stroke_distances[&gi] * self.hair.strength / 40.0)
                                .exp()
                        };
                        for (point, old) in state.guides[gi]
                            .points
                            .iter_mut()
                            .zip(&before.guides[gi].points)
                        {
                            // A weighted sum can round an unchanged root or
                            // pinned point away from its exact attachment.
                            if point == old {
                                continue;
                            }
                            *point = Vec3::from(*old)
                                .lerp(Vec3::from(*point), strength)
                                .to_array();
                        }
                    }
                }
            } else {
                hair::groom(
                    &mut state,
                    &guides,
                    groom,
                    strength,
                    delta.to_array(),
                    self.hair.symmetry,
                )
                .map_err(|e| e.to_string())?;
            }
            self.hair.stroke_changed = true;
            Ok(())
        })();
        if let Err(error) = result {
            self.hair.feedback = error;
        }
        for id in &self.hair.drawing {
            self.hair.drawn_previews.remove(id);
        }
        self.hair.stroke = Some(state);
        if let Some(scene) = &mut self.hair.scene {
            scene.applied = false;
        }
    }

    pub(crate) fn paint_hair_guides(&self, ui: &egui::Ui, rect: egui::Rect) {
        if !self.hair.active() {
            return;
        }
        let Some(state) = self.hair.stroke.as_ref().or(self.hair.state.as_ref()) else {
            return;
        };
        if let Some(scene) = &self.hair.scene {
            let physics = self.hair.tool == Some(HairTool::Physics);
            let marks_per_lock = if physics {
                (4096 / state.locks.len().max(1)).clamp(1, 64)
            } else {
                24
            };
            let mut samples = 0;
            for lock in &state.locks {
                let selected = self.hair.selected.contains(&(lock.id as usize));
                let hovered = self.hair.hover == Some(lock.id);
                if !selected && !hovered && !physics {
                    continue;
                }
                let color = if hovered {
                    Color32::from_rgb(100, 220, 255)
                } else {
                    Color32::from_rgb(70, 170, 245)
                };
                if let Some((_, first, count, _)) = scene
                    .parts
                    .iter()
                    .find(|(part, _, _, _)| *part == lock.part)
                {
                    for v in lock
                        .vertices
                        .iter()
                        .step_by(lock.vertices.len().div_ceil(marks_per_lock).max(1))
                    {
                        if samples >= if physics { 4096 } else { 512 } {
                            break;
                        }
                        samples += 1;
                        if (*v as usize) >= *count {
                            continue;
                        }
                        let Some(p) = self
                            .camera
                            .project(Vec3::from(scene.frame.positions[first + *v as usize]), rect)
                        else {
                            continue;
                        };
                        if self.lock_at(p.screen, rect).is_some_and(|h| h.0 == lock.id) {
                            let color = if physics {
                                let row = scene.vertex_along[first + *v as usize].round() as usize;
                                let fixed = lock.kind == LockKind::Rigid
                                    || lock
                                        .guide
                                        .and_then(|g| state.guides.get(g as usize))
                                        .is_some_and(|g| g.is_pinned(row));
                                if fixed {
                                    Color32::from_rgb(60, 190, 245)
                                } else {
                                    Color32::from_rgb(245, 155, 60)
                                }
                            } else {
                                color
                            };
                            ui.painter().circle_filled(
                                egui::pos2(p.screen.x, p.screen.y),
                                if physics { 2.5 } else { 1.4 },
                                color,
                            );
                        }
                    }
                }
            }
        }
        if self.hair.show_guides || self.hair.show_collisions {
            let (min, max) = hair_bounds(state);
            let height = (max.y - min.y).max(0.01);
            let pivot = self.hair.simulation.as_ref().map_or(
                Vec3::new((min.x + max.x) * 0.5, min.y, (min.z + max.z) * 0.5),
                |s| s.pivot,
            );
            let pose = hair::PreviewPose::at(
                pivot,
                height,
                self.hair
                    .simulation
                    .as_ref()
                    .map_or(0.0, |s| s.elapsed as f32),
                self.hair.head_test,
            );
            if self.hair.show_guides {
                for (index, guide) in state.guides.iter().enumerate() {
                    let points: Vec<_> = if self.hair.stroke.is_none() {
                        self.hair
                            .simulation
                            .as_ref()
                            .and_then(|s| s.points.get(index))
                            .cloned()
                            .unwrap_or_else(|| guide.points.clone())
                    } else {
                        guide
                            .points
                            .iter()
                            .map(|p| pose.head_point(Vec3::from(*p)).to_array())
                            .collect()
                    };
                    if let Some(root) = points
                        .first()
                        .and_then(|p| self.camera.project(Vec3::from(*p), rect))
                    {
                        ui.painter().circle_filled(
                            egui::pos2(root.screen.x, root.screen.y),
                            3.0,
                            Color32::LIGHT_GREEN,
                        );
                    }
                    for pair in points.windows(2) {
                        if let (Some(a), Some(b)) = (
                            self.camera.project(Vec3::from(pair[0]), rect),
                            self.camera.project(Vec3::from(pair[1]), rect),
                        ) {
                            ui.painter().line_segment(
                                [
                                    egui::pos2(a.screen.x, a.screen.y),
                                    egui::pos2(b.screen.x, b.screen.y),
                                ],
                                egui::Stroke::new(1.0, Color32::from_rgb(220, 170, 80)),
                            );
                        }
                    }
                }
            }
            if self.hair.show_collisions {
                for capsule in &state.collisions {
                    let transform = |p| {
                        if capsule.follows_head {
                            pose.head_point(p)
                        } else {
                            pose.body_point(p)
                        }
                    };
                    let a = transform(Vec3::from(capsule.a));
                    let b = transform(Vec3::from(capsule.b));
                    let stroke = egui::Stroke::new(1.0, Color32::LIGHT_GREEN);
                    for center in [a, b] {
                        for plane in [(Vec3::X, Vec3::Y), (Vec3::Y, Vec3::Z), (Vec3::X, Vec3::Z)] {
                            for segment in 0..24 {
                                let point = |i: f32| {
                                    center
                                        + (plane.0 * (i * std::f32::consts::TAU / 24.0).cos()
                                            + plane.1 * (i * std::f32::consts::TAU / 24.0).sin())
                                            * capsule.radius
                                };
                                if let (Some(p), Some(q)) = (
                                    self.camera.project(point(segment as f32), rect),
                                    self.camera.project(point((segment + 1) as f32), rect),
                                ) {
                                    ui.painter().line_segment(
                                        [
                                            egui::pos2(p.screen.x, p.screen.y),
                                            egui::pos2(q.screen.x, q.screen.y),
                                        ],
                                        stroke,
                                    );
                                }
                            }
                        }
                    }
                    if let (Some(p), Some(q)) =
                        (self.camera.project(a, rect), self.camera.project(b, rect))
                    {
                        ui.painter().line_segment(
                            [
                                egui::pos2(p.screen.x, p.screen.y),
                                egui::pos2(q.screen.x, q.screen.y),
                            ],
                            stroke,
                        );
                    }
                }
            }
        }
        if let Some(pointer) = ui
            .input(|i| i.pointer.hover_pos())
            .filter(|p| rect.contains(*p))
        {
            if self.hair.tool == Some(HairTool::Cut)
                && (self.hair.hover.is_some() || !self.hair.cuts.is_empty())
            {
                ui.painter().line_segment(
                    [
                        pointer - egui::vec2(8.0, 0.0),
                        pointer + egui::vec2(8.0, 0.0),
                    ],
                    egui::Stroke::new(2.0, Color32::RED),
                );
            }
            if !matches!(
                self.hair.tool,
                Some(HairTool::Select | HairTool::Move | HairTool::Guide | HairTool::Root)
            ) {
                ui.painter().circle_stroke(
                    pointer,
                    self.hair.radius,
                    egui::Stroke::new(1.0, Color32::LIGHT_BLUE),
                );
            }
            if self.hair.tool == Some(HairTool::Select)
                && let Some(start) = self.hair.stroke_start
            {
                ui.painter().rect_stroke(
                    egui::Rect::from_two_pos(egui::pos2(start.x, start.y), pointer),
                    0.0,
                    egui::Stroke::new(1.0, Color32::LIGHT_BLUE),
                    egui::StrokeKind::Inside,
                );
            }
        }
    }
}
