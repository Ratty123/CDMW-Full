//! Hair controls and background generation in the existing authoring viewport.
use super::*;
use cdmw_mesh::hair::locks::{self, LockKind};
use cdmw_mesh::hair::{self, Attachment, Groom, GroupMode, HairState, MotionSettings, Simulation};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, TryRecvError};
use std::thread;

const MAX_PENDING_HAIR_EDITS: usize = 32;
const MAX_PENDING_HAIR_BYTES: usize = 256 * 1024 * 1024;

use cdmw_mesh::hair::Preset;

#[cfg(test)]
use cdmw_mesh::hair::HairGroup;

#[cfg(test)]
#[path = "cdmw_hair_tests.rs"]
pub(super) mod tests;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum HairTool {
    Paint,
    Guide,
    Select,
    Root,
    Comb,
    Smooth,
    Cut,
    Lengthen,
    Curl,
    Clump,
    Move,
    Erase,
    Physics,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum DrawShape {
    Freehand,
    Straight,
    Arc,
    Circle,
}

struct PreparedHair {
    state: HairState,
    document: MeshDocument,
    label: String,
    milliseconds: f64,
}
#[derive(Clone)]
enum Preparation {
    Analyze,
    Deform,
    Delete(Vec<u64>),
    Erase(Vec<u64>, ErasedHairFaces),
    Cut(Vec<(u64, u32, f32)>, bool),
    Empty,
    Draw,
    Generate,
    Metadata,
    // Owned preparation tests exercise this retained binding path.
    #[cfg_attr(not(test), expect(dead_code))]
    Bind(u32),
    Rebind,
    Fill(u32, Preset, f32),
}
type ErasedHairFaces = BTreeMap<u32, BTreeSet<[u32; 3]>>;
struct HairScene {
    rest: DrawSnapshot,
    frame: DrawSnapshot,
    parts: Vec<(u32, usize, usize, Vec<u32>)>,
    reference_start: usize,
    head_reference_ranges: Vec<std::ops::Range<usize>>,
    show_reference: bool,
    applied: bool,
    picking: hair::surface::SurfaceIndex,
    vertex_locks: Vec<Option<u64>>,
    vertex_along: Vec<f32>,
    picking_indices: Vec<u32>,
    scalp_indices: Vec<u32>,
    scalp_picking: hair::surface::SurfaceIndex,
}
struct HairJob {
    revision: u64,
    drawing: bool,
    retained_bytes: usize,
    cancel: Arc<AtomicBool>,
    receiver: Receiver<Result<PreparedHair, String>>,
    handle: thread::JoinHandle<()>,
}
impl Drop for HairJob {
    fn drop(&mut self) {
        self.cancel.store(true, Ordering::Relaxed);
    }
}

pub(super) struct HairEditor {
    pub state: Option<HairState>,
    stroke: Option<HairState>,
    pub tool: Option<HairTool>,
    pub selected: HashSet<usize>,
    job: Option<HairJob>,
    queued: VecDeque<(HairState, MeshDocument, String, Preparation)>,
    publications: VecDeque<PreparedHair>,
    inflight: Option<PreparedHair>,
    acknowledged: Option<(HairState, MeshDocument)>,
    topology_busy: bool,
    pub hover: Option<u64>,
    stroke_changed: bool,
    stroke_primary: Option<u64>,
    stroke_distances: HashMap<usize, f32>,
    pub select_through: bool,
    stroke_start: Option<Vec2>,
    drawing: Vec<u64>,
    drawn_previews: HashMap<u64, Vec<hair::HairGeometry>>,
    pub style_name: String,
    pub pending_preset: bool,
    pub requested_preset: Option<String>,
    pub pending_finish: bool,
    pending_history: VecDeque<bool>,
    cuts: BTreeMap<u64, (u32, f32)>,
    erased_faces: ErasedHairFaces,
    erase_whole_locks: bool,
    motion_validated_revision: Option<u64>,
    readiness_cache: Option<(u64, bool, Option<String>)>,
    generation: u64,
    pub playing: bool,
    restart_after_stroke: bool,
    simulation: Option<Simulation>,
    pub motion: MotionSettings,
    pub head_test: u32,
    rotation: Quat,
    last_tick: Instant,
    preview: Option<MeshDocument>,
    pub group: u32,
    pub radius: f32,
    pub strength: f32,
    pub(super) paint_static: bool,
    pub(super) physics_selected_only: bool,
    pub symmetry: bool,
    pub width: f32,
    pub density: u32,
    pub atlas: [f32; 4],
    pub target_stem: String,
    pub texture_index: usize,
    color: [u8; 3],
    pub pending_start: Option<String>,
    pub show_reference: bool,
    pub show_guides: bool,
    pub show_collisions: bool,
    last_pointer: Option<Vec2>,
    drawing_samples: Vec<[f32; 3]>,
    draw_shape: DrawShape,
    draw_follow_scalp: bool,
    draw_smoothing: f32,
    arc_bend: f32,
    move_reach: f32,
    pub preset_length: f32,
    move_anchor: Option<(f32, Vec3)>,
    pub feedback: String,
    draw_revision: u64,
    scene: Option<HairScene>,
}
impl Default for HairEditor {
    fn default() -> Self {
        Self {
            state: None,
            stroke: None,
            tool: None,
            selected: HashSet::new(),
            job: None,
            queued: VecDeque::new(),
            publications: VecDeque::new(),
            inflight: None,
            acknowledged: None,
            topology_busy: false,
            hover: None,
            stroke_changed: false,
            stroke_primary: None,
            stroke_distances: HashMap::new(),
            select_through: false,
            stroke_start: None,
            drawing: vec![],
            drawn_previews: HashMap::new(),
            style_name: "My hairstyle".into(),
            pending_preset: false,
            requested_preset: None,
            pending_finish: false,
            cuts: BTreeMap::new(),
            erased_faces: BTreeMap::new(),
            erase_whole_locks: false,
            motion_validated_revision: None,
            readiness_cache: None,
            pending_history: VecDeque::new(),
            generation: 0,
            playing: false,
            restart_after_stroke: false,
            simulation: None,
            motion: MotionSettings::default(),
            head_test: 3,
            rotation: Quat::IDENTITY,
            last_tick: Instant::now(),
            preview: None,
            group: 0,
            radius: 35.0,
            strength: 0.25,
            paint_static: true,
            physics_selected_only: false,
            symmetry: false,
            width: 0.01,
            density: 6,
            atlas: [0.0, 0.0, 1.0, 1.0],
            target_stem: String::new(),
            texture_index: 0,
            color: [89, 46, 20],
            pending_start: None,
            show_reference: true,
            show_guides: false,
            show_collisions: false,
            last_pointer: None,
            drawing_samples: vec![],
            draw_shape: DrawShape::Freehand,
            draw_follow_scalp: true,
            draw_smoothing: 0.6,
            arc_bend: 0.5,
            move_reach: 0.5,
            preset_length: 0.28,
            move_anchor: None,
            feedback: String::new(),
            draw_revision: 0,
            scene: None,
        }
    }
}

#[derive(Debug, Clone)]
pub(super) enum HairAction {
    Prepare,
    Empty,
    Fill(Preset),
    LockUv(Option<[f32; 4]>),
    Rigid,
    Rebind,
    Convert,
    DeleteGuides,
    Settings,
    Settle,
    Reset,
    Registration,
}

#[path = "cdmw_hair_geometry.rs"]
mod geometry;
use geometry::prepare;
#[path = "cdmw_hair_host.rs"]
mod host;
#[path = "cdmw_hair_input.rs"]
mod input;
#[path = "cdmw_hair_motion.rs"]
mod motion;

fn normals(positions: &[[f32; 3]], indices: &[u32], output: &mut Vec<[f32; 3]>) {
    output.resize(positions.len(), [0.0; 3]);
    normals_into(positions, indices, output);
}
fn normals_into(positions: &[[f32; 3]], indices: &[u32], output: &mut [[f32; 3]]) {
    output.fill([0.0; 3]);
    for face in indices.chunks_exact(3) {
        let [a, b, c] = [face[0] as usize, face[1] as usize, face[2] as usize];
        let normal = (Vec3::from(positions[b]) - Vec3::from(positions[a]))
            .cross(Vec3::from(positions[c]) - Vec3::from(positions[a]));
        for i in [a, b, c] {
            output[i] = (Vec3::from(output[i]) + normal).to_array();
        }
    }
    for n in output {
        *n = Vec3::from(*n).try_normalize().unwrap_or(Vec3::Y).to_array();
    }
}

impl LabApplication {
    pub(super) fn hydrate_hair(&mut self, mut state: Option<HairState>) {
        if let Some(hair) = state.as_mut().filter(|s| {
            s.locks.is_empty()
                && !s.bindings.is_empty()
                && s.groups.iter().all(|g| g.mode == GroupMode::Generated)
        }) {
            // Legacy generated geometry already has explicit vertex/guide
            // provenance. Recover ownership without regenerating the draft.
            locks::synchronize_generated(hair);
            hair.prepared_parts = hair.groups.iter().map(|g| g.part).collect();
            if let Some(document) = &self.document {
                let frames: Vec<_> = hair
                    .guides
                    .iter()
                    .map(|g| locks::frames(&g.points))
                    .collect();
                for binding in &mut hair.bindings {
                    if Vec3::from(binding.normal).length_squared() > 0.1 {
                        continue;
                    }
                    if let (Some(normal), Some(&(x, y, z))) = (
                        document
                            .lods
                            .first()
                            .and_then(|l| l.submeshes.get(binding.part as usize))
                            .and_then(|p| p.normals.get(binding.vertex as usize)),
                        frames
                            .get(binding.guide as usize)
                            .and_then(|f| f.get(binding.segment as usize)),
                    ) {
                        let normal = Vec3::from(*normal);
                        binding.normal = [normal.dot(x), normal.dot(y), normal.dot(z)];
                    }
                }
            }
        }
        let changed = self.hair.state.as_ref() != state.as_ref();
        if !changed {
            // Conversion publishes a full host snapshot instead of a compact
            // hair ACK. It can equal the preview already installed locally.
            if self
                .hair
                .inflight
                .as_ref()
                .is_some_and(|pending| state.as_ref() == Some(&pending.state))
            {
                let pending = self.hair.inflight.take().unwrap();
                self.hair.acknowledged = Some((pending.state, pending.document));
            }
            // Selection/material notifications can repeat the acknowledged hair
            // state without a new mesh document. Keep its generated geometry;
            // the generic document can still contain the original PAC donor.
            return;
        }
        let first = self.hair.state.is_none();
        self.hair.generation += 1;
        if let Some(job) = &self.hair.job {
            job.cancel.store(true, Ordering::Relaxed);
        }
        self.hair.queued.clear();
        self.hair.publications.clear();
        self.hair.drawn_previews.clear();
        self.hair.stroke = None;
        self.hair.erased_faces.clear();
        self.hair.preview = None;
        self.hair.scene = None;
        self.hair.readiness_cache = None;
        self.hair.motion_validated_revision = None;
        self.hair.simulation = state.as_ref().and_then(|s| Simulation::new(s).ok());
        self.hair.last_tick = Instant::now();
        self.hair.rotation = Quat::IDENTITY;
        if let Some(hair) = &state {
            if !hair.vertex_sources.is_empty() {
                // A queued LOD must retain the exact source revision it captured.
                self.cancel_pending_lod();
                self.lod_document_generation = self.lod_document_generation.saturating_add(1);
            }
            if let Some(doc) = &mut self.document {
                for (part, indices) in &hair.vertex_sources {
                    if let Some(part) = Arc::make_mut(doc).lods[0].submeshes.get_mut(*part as usize)
                    {
                        part.source_vertex_indices = indices.clone();
                    }
                }
            }
            self.hair.target_stem = hair.template.target_stem.clone();
            self.hair.style_name = hair.style_name.clone();
            self.hair
                .selected
                .retain(|id| hair.locks.iter().any(|l| l.id == *id as u64));
            if let Some(group) = hair
                .groups
                .iter()
                .find(|g| g.id == self.hair.group)
                .or_else(|| hair.groups.iter().find(|g| g.mode == GroupMode::Generated))
                .or(hair.groups.first())
            {
                self.hair.group = group.id;
                self.hair.width = group.width;
                self.hair.density = group.cards_per_guide;
                self.hair.atlas = group.uv_rect;
            }
            if first {
                self.camera
                    .set_standard_view(crate::camera::StandardView::Front);
                if let Some(rect) = self.viewport_rect {
                    let points =
                        hair.scalp
                            .positions
                            .iter()
                            .chain(
                                hair.references
                                    .iter()
                                    .filter(|r| !r.identity.starts_with("collision:"))
                                    .flat_map(|r| r.positions.iter()),
                            )
                            .chain(self.document.iter().flat_map(|d| {
                                d.lods.iter().take(1).flat_map(|l| {
                                    l.submeshes.iter().flat_map(|p| p.positions.iter())
                                })
                            }))
                            .copied()
                            .map(Vec3::from);
                    self.camera.frame_positions_in_viewport(points, rect);
                }
                self.hair.tool = Some(HairTool::Select);
                self.view_mode = ViewMode::TexturedSolid;
                self.hair.pending_preset = hair.revision == 0
                    && hair.guides.is_empty()
                    && (hair.locks.is_empty()
                        || hair.groups.iter().any(|g| g.mode == GroupMode::Generated));
                self.cdmw_orbit_mode = false;
            }
            if hair.converted {
                self.hair.tool = None;
                self.hair.playing = false;
            }
            if hair.bound_reference != hair.scalp.identity {
                self.hair.playing = false;
                self.hair.feedback =
                    "Reference changed. Rebind roots before grooming or simulation.".into();
            }
        } else {
            self.hair.playing = false;
            self.hair.tool = None;
        }
        self.hair.acknowledged = state.clone().zip(self.document.as_deref().cloned());
        self.hair.inflight = None;
        self.hair.topology_busy = false;
        self.hair.pending_finish = false;
        self.hair.state = state;
        self.sync_hair_reference_piece();
    }

    /// Converted hair is drawn by the ordinary mesh path, which has no hair
    /// scene. Its fitting bust becomes a view-only reference piece there, so
    /// imported hair can still be aligned against the character's head.
    pub(super) fn sync_hair_reference_piece(&mut self) {
        let previous = self
            .cdmw_reference_pieces
            .iter()
            .find(|p| p.index == HAIR_REFERENCE_PIECE)
            .map(|p| p.visible);
        self.cdmw_reference_pieces
            .retain(|p| p.index != HAIR_REFERENCE_PIECE);
        let piece = self
            .hair
            .state
            .as_ref()
            .filter(|s| s.converted)
            .and_then(hair_reference_piece);
        let added = piece.is_some();
        if let Some(mut piece) = piece {
            piece.visible = previous.unwrap_or(self.hair.show_reference);
            self.cdmw_reference_pieces.push(piece);
        }
        if (added || previous.is_some()) && self.renderer.is_some() {
            self.refresh_cdmw_mesh_display();
        }
    }

    fn queue_hair(&mut self, state: HairState, label: &str, operation: Preparation) {
        let Some(document) = self.hair.preview.as_ref().or(self.document.as_deref()) else {
            return;
        };
        if !self.hair_queue_has_capacity(&state, document) {
            self.hair.feedback =
                "Saving previous edits. Please wait for the pending actions.".into();
            return;
        }
        self.hair.topology_busy |=
            !matches!(operation, Preparation::Deform | Preparation::Metadata);
        self.hair.state = Some(state.clone());
        self.hair
            .queued
            .push_back((state, document.clone(), label.to_owned(), operation));
        self.start_hair_job();
    }

    fn start_hair_job(&mut self) {
        if self.hair.job.is_some() {
            return;
        }
        let Some((state, document, label, operation)) = self.hair.queued.pop_front() else {
            return;
        };
        self.hair.topology_busy = !matches!(operation, Preparation::Deform | Preparation::Metadata);
        let (sender, receiver) = std::sync::mpsc::sync_channel(1);
        let cancel = Arc::new(AtomicBool::new(false));
        let stop = cancel.clone();
        let revision = self.hair.generation;
        let drawing = matches!(operation, Preparation::Draw);
        let retained_bytes = hair_snapshot_bytes(&state, &document);
        let handle = thread::spawn(move || {
            let _ = sender.send(prepare(state, document, label, operation, &stop));
        });
        self.hair.job = Some(HairJob {
            revision,
            drawing,
            retained_bytes,
            cancel,
            receiver,
            handle,
        });
    }

    pub(super) fn accept_hair_ack(&mut self, revision: u64) -> Result<()> {
        let pending = self
            .hair
            .inflight
            .as_ref()
            .ok_or_else(|| anyhow::anyhow!("Unexpected hair acknowledgement"))?;
        if pending.state.revision != revision {
            anyhow::bail!("Stale hair acknowledgement");
        }
        let pending = self.hair.inflight.take().unwrap();
        self.hair.acknowledged = Some((pending.state, pending.document));
        Ok(())
    }

    pub(super) fn hair_input_ready(&self) -> bool {
        self.hair.pending_history.is_empty()
            && !self.hair.pending_finish
            && !self.hair.topology_busy
            && self.hair_has_edit_capacity()
            && (!self.cdmw_busy() || self.hair.inflight.is_some())
    }

    pub(super) fn hair_draw_input_ready(&self) -> bool {
        matches!(self.hair.tool, Some(HairTool::Guide | HairTool::Paint))
            && self
                .hair
                .state
                .as_ref()
                .is_some_and(|state| !state.converted && !state.groups.is_empty())
            && self.hair.pending_history.is_empty()
            && !self.hair.pending_finish
            && self.hair_has_edit_capacity()
            && self.hair.job.as_ref().is_none_or(|job| job.drawing)
            && self
                .hair
                .queued
                .iter()
                .all(|(_, _, _, op)| matches!(op, Preparation::Draw))
            && (!self.cdmw_busy() || self.hair.inflight.is_some())
    }

    fn hair_has_edit_capacity(&self) -> bool {
        match (
            &self.hair.state,
            self.hair.preview.as_ref().or(self.document.as_deref()),
        ) {
            (Some(state), Some(document)) => self.hair_queue_has_capacity(state, document),
            _ => true,
        }
    }

    fn hair_queue_has_capacity(&self, state: &HairState, document: &MeshDocument) -> bool {
        let count = self.hair.pending_edits();
        if count == 0 {
            return true;
        }
        if count >= MAX_PENDING_HAIR_EDITS {
            return false;
        }
        let pending_bytes = self.hair.job.as_ref().map_or(0, |job| job.retained_bytes)
            + self
                .hair
                .queued
                .iter()
                .map(|(state, document, _, _)| hair_snapshot_bytes(state, document))
                .sum::<usize>()
            + self
                .hair
                .publications
                .iter()
                .chain(self.hair.inflight.iter())
                .map(|prepared| hair_snapshot_bytes(&prepared.state, &prepared.document))
                .sum::<usize>();
        pending_bytes + hair_snapshot_bytes(state, document) <= MAX_PENDING_HAIR_BYTES
    }

    pub(super) fn defer_hair_history(&mut self, redo: bool) -> bool {
        if !self.hair.active() || (!self.hair.preparing() && !self.cdmw_busy()) {
            return false;
        }
        if self.hair.pending_history.len() < 8 {
            self.hair.pending_history.push_back(redo);
            self.hair.feedback =
                "History will update after the completed strokes are saved.".into();
        }
        // A shortcut during a stroke cancels that uncommitted gesture first.
        self.hair.stroke = None;
        self.hair.stroke_start = None;
        self.hair.drawing.clear();
        self.hair.scene = None;
        self.hair.playing = false;
        self.hair.restart_after_stroke = false;
        true
    }

    pub(super) fn poll_hair(&mut self) {
        if self.hair_input_ready()
            && !self.hair.preparing()
            && !self.cdmw_busy()
            && let Some(preset) = self.hair.requested_preset.take()
        {
            if preset != "empty" {
                self.hair.feedback =
                    "Hairstyle presets are no longer available. Use Draw to create hair.".into();
            } else if self.hair.state.as_ref().is_some_and(|s| {
                !s.converted && s.groups.iter().any(|g| g.mode == GroupMode::Generated)
            }) {
                self.run_hair_action(HairAction::Empty);
            } else {
                self.hair.feedback = "Use Create Hair to start an empty hairstyle.".into();
            }
        }
        if !self.cdmw_busy() {
            if let Some(mode) = self.hair.pending_start.take() {
                self.submit_cdmw_command("hair_begin", json!({"mode": mode}), "Loading character");
                return;
            }
            if self.hair.pending_preset && self.hair.state.is_some() {
                self.hair.pending_preset = false;
                let has_generated = self
                    .hair
                    .state
                    .as_ref()
                    .unwrap()
                    .groups
                    .iter()
                    .any(|g| g.mode == GroupMode::Generated);
                self.run_hair_action(if has_generated {
                    HairAction::Empty
                } else {
                    HairAction::Prepare
                });
            }
        }
        let completion = self
            .hair
            .job
            .as_ref()
            .filter(|job| job.handle.is_finished())
            .and_then(|job| match job.receiver.try_recv() {
                Ok(result) => Some((job.revision, result)),
                Err(TryRecvError::Disconnected) => Some((
                    job.revision,
                    Err("Hair preparation stopped before completing".into()),
                )),
                Err(TryRecvError::Empty) => None,
            });
        if let Some((generation, result)) = completion {
            self.hair.job.take();
            if generation == self.hair.generation {
                match result {
                    Ok(prepared) => {
                        self.hair.feedback =
                            format!("Ready · prepared in {:.1} ms", prepared.milliseconds);
                        if self
                            .hair
                            .state
                            .as_ref()
                            .is_none_or(|s| s.revision <= prepared.state.revision)
                        {
                            self.hair.state = Some(prepared.state.clone());
                            let elapsed = self.hair.simulation.as_ref().map_or(0.0, |s| s.elapsed);
                            let (min, max) = hair_bounds(&prepared.state);
                            self.hair.simulation = Simulation::at_pose(
                                &prepared.state,
                                elapsed,
                                self.hair.head_test,
                                (max.y - min.y).max(0.01),
                            )
                            .ok();
                        } else if let Some(state) = &mut self.hair.state {
                            adopt_prepared_hair_geometry(state, &prepared.state);
                        }
                        if let Some(stroke) = &mut self.hair.stroke {
                            adopt_prepared_hair_geometry(stroke, &prepared.state);
                        }
                        if self.hair.restart_after_stroke
                            && self.hair.queued.is_empty()
                            && self.hair.stroke.is_none()
                        {
                            self.hair.playing = true;
                            self.hair.restart_after_stroke = false;
                        }
                        self.hair.preview = Some(prepared.document.clone());
                        self.hair.scene = None;
                        self.hair.publications.push_back(prepared);
                    }
                    Err(error) => {
                        self.cancel_hair_stroke();
                        self.hair.feedback = error;
                        self.hair.playing = false;
                        self.hair.pending_finish = false;
                        self.hair.queued.clear();
                        self.hair.publications.clear();
                        self.hair.pending_history.clear();
                        if let Some((state, document)) = &self.hair.acknowledged {
                            self.hair.state = Some(state.clone());
                            self.hair.preview = Some(document.clone());
                            self.hair.scene = None;
                        }
                    }
                }
            }
            self.hair.topology_busy = false;
            self.start_hair_job();
        }
        if !self.cdmw_busy()
            && self.hair.inflight.is_none()
            && let Some(prepared) = self.hair.publications.pop_front()
        {
            let baseline = self
                .hair
                .acknowledged
                .as_ref()
                .map(|(_, doc)| doc)
                .or(self.document.as_deref());
            if let (Some(bridge), Some(before)) = (self.cdmw_bridge.as_mut(), baseline) {
                match if prepared.state.converted {
                    bridge.submit_hair_transaction(
                        &prepared.document,
                        &prepared.state,
                        &prepared.label,
                    )
                } else {
                    bridge.submit_hair_update(
                        &prepared.document,
                        &prepared.state,
                        before,
                        self.hair.acknowledged.as_ref().map(|(s, _)| s),
                        &prepared.label,
                    )
                } {
                    Ok(request_id) => {
                        self.status = "Saving completed actions in order…".into();
                        self.cdmw_pending_request = Some(CdmwPendingRequest {
                            request_id,
                            event: "transaction_result",
                            label: prepared.label.clone(),
                            origin: None,
                        });
                        self.hair.inflight = Some(prepared);
                    }
                    Err(error) => {
                        self.cancel_hair_stroke();
                        self.hair.feedback =
                            format!("{} could not be saved: {error}", prepared.label);
                        self.hair.generation += 1;
                        if let Some(job) = &self.hair.job {
                            job.cancel.store(true, Ordering::Relaxed);
                        }
                        self.hair.queued.clear();
                        self.hair.publications.clear();
                        self.hair.pending_history.clear();
                        self.hair.pending_finish = false;
                        self.hair.playing = false;
                        self.hair.restart_after_stroke = false;
                        if let Some((state, document)) = &self.hair.acknowledged {
                            self.hair.state = Some(state.clone());
                            self.hair.preview = Some(document.clone());
                            self.hair.scene = None;
                        }
                    }
                }
            }
        }
        if !self.cdmw_busy()
            && self.hair.job.is_none()
            && self.hair.queued.is_empty()
            && self.hair.publications.is_empty()
            && self.hair.inflight.is_none()
            && let Some(redo) = self.hair.pending_history.pop_front()
        {
            self.submit_cdmw_command(
                if redo { "redo" } else { "undo" },
                json!({}),
                if redo { "Redo" } else { "Undo" },
            );
        }
        if self.hair.pending_finish && !self.cdmw_busy() && !self.hair.preparing() {
            self.hair.pending_finish = false;
            self.submit_cdmw_finish();
        }
        if self.hair.saving() && !self.cdmw_busy() {
            self.status = "Saving completed actions in order…".into();
        }
        if self.hair.playing {
            self.egui_context
                .request_repaint_after(std::time::Duration::from_millis(16));
        } else if self.hair.job.is_some() || !self.hair.publications.is_empty() {
            self.egui_context
                .request_repaint_after(std::time::Duration::from_millis(50));
        }
    }

    pub(super) fn run_hair_action(&mut self, action: HairAction) {
        if !self.hair_input_ready() && !matches!(action, HairAction::Reset) {
            self.hair.feedback = "Wait for the current hair edit to finish, then try again.".into();
            return;
        }
        let Some(mut state) = self.hair.state.clone() else {
            return;
        };
        let mut selected: Vec<u64> = self.hair.selected.iter().map(|i| *i as u64).collect();
        if self.hair.symmetry {
            let pairs: Vec<_> = state
                .locks
                .iter()
                .filter(|l| selected.contains(&l.id))
                .filter_map(|l| l.mirrored)
                .collect();
            selected.extend(pairs);
            selected.sort_unstable();
            selected.dedup();
        }
        let mut operation = Preparation::Deform;
        let result: Result<&str, String> = (|| {
            match action {
                HairAction::Reset => {
                    self.hair.simulation =
                        Some(Simulation::new(&state).map_err(|e| e.to_string())?);
                    self.hair.rotation = Quat::IDENTITY;
                    self.hair.playing = false;
                    self.hair.last_tick = Instant::now();
                    self.hair.scene = None;
                    return Ok("");
                }
                HairAction::Settle => {
                    self.hair_motion_reason()?;
                    state = self
                        .hair
                        .simulation
                        .as_ref()
                        .filter(|simulation| simulation.elapsed > 0.0)
                        .ok_or("Play motion first")?
                        .settled_state(&state, self.hair.rotation)
                        .map_err(|e| e.to_string())?;
                    self.hair.playing = false;
                }
                HairAction::Convert => {
                    state.converted = true;
                    operation = Preparation::Metadata;
                    self.hair.playing = false;
                    self.hair.tool = None;
                }
                HairAction::Rebind => operation = Preparation::Rebind,
                HairAction::Prepare => operation = Preparation::Analyze,
                HairAction::Empty => operation = Preparation::Empty,
                HairAction::Fill(preset) => {
                    let group = state
                        .groups
                        .iter()
                        .find(|g| g.id == self.hair.group && g.mode == GroupMode::Generated)
                        .or_else(|| state.groups.iter().find(|g| g.mode == GroupMode::Generated))
                        .ok_or("Starter shapes create new hair in Create hairstyle.")?;
                    operation = Preparation::Fill(
                        group.id,
                        preset,
                        self.hair.preset_length.clamp(0.05, 0.8),
                    );
                }
                HairAction::LockUv(uv_rect) => {
                    if selected.is_empty() {
                        return Err(
                            "Select generated hair locks before changing their strand card UV."
                                .into(),
                        );
                    }
                    let mut touched = false;
                    for lock in state.locks.iter_mut().filter(|l| selected.contains(&l.id)) {
                        if lock.kind != LockKind::Generated {
                            return Err(
                                "Strand card UV strips apply only to generated hair locks.".into(),
                            );
                        }
                        lock.uv_rect = uv_rect;
                        touched = true;
                    }
                    if !touched {
                        return Err(
                            "Select generated hair locks before changing their strand card UV."
                                .into(),
                        );
                    }
                    operation = Preparation::Generate;
                }
                HairAction::Registration => {
                    state.style_name = self.hair.style_name.trim().to_owned();
                    operation = Preparation::Metadata;
                }
                HairAction::DeleteGuides => {
                    if selected.is_empty() {
                        return Err("Select hair locks before deleting them".into());
                    }
                    operation = Preparation::Delete(selected.clone());
                    self.hair.selected.clear();
                }
                HairAction::Rigid => {
                    if selected.is_empty() {
                        return Err("Select the scalp sections to attach rigidly".into());
                    }
                    let mut removed = BTreeSet::new();
                    for lock in state.locks.iter_mut().filter(|l| selected.contains(&l.id)) {
                        if let Some(g) = lock.guide.take() {
                            removed.insert(g as usize);
                        }
                        lock.kind = LockKind::Rigid;
                    }
                    locks::remove_guides(&mut state, &removed);
                    operation = Preparation::Metadata;
                }
                HairAction::Settings => {
                    if selected.is_empty() {
                        return Err("Select hair locks before changing thickness or density".into());
                    }
                    let mut regenerate = false;
                    for lock in state.locks.iter_mut().filter(|l| selected.contains(&l.id)) {
                        if !matches!(lock.kind, LockKind::Generated | LockKind::Bound) {
                            return Err(
                                "Correct the selected sections before changing their width".into(),
                            );
                        }
                        let group = state.groups.iter().find(|g| g.part == lock.part).unwrap();
                        let width = (self.hair.width / group.width).clamp(0.02, 20.0);
                        if lock.kind == LockKind::Bound {
                            let scale = width / lock.width_scale;
                            for binding in state
                                .bindings
                                .iter_mut()
                                .filter(|b| b.part == lock.part && Some(b.guide) == lock.guide)
                            {
                                binding.offset[0] *= scale;
                                binding.offset[1] *= scale;
                            }
                        } else {
                            lock.cards = self.hair.density;
                            regenerate = true;
                        }
                        lock.width_scale = width;
                    }
                    operation = if regenerate {
                        Preparation::Generate
                    } else {
                        Preparation::Deform
                    };
                }
            }
            state.revision += 1;
            Ok(match action {
                HairAction::Convert => "Convert hair to ordinary mesh",
                HairAction::Settle => "Use settled hair shape",
                HairAction::Rebind => "Rebind hair roots",
                HairAction::DeleteGuides => "Delete hair",
                HairAction::Settings => "Change selected hair thickness and density",
                HairAction::Empty => "Clear generated hairstyle",
                HairAction::Fill(_) => "Create starter hair shape",
                HairAction::LockUv(_) => "Change strand card UV",
                HairAction::Prepare => "Prepare existing hair",
                HairAction::Rigid => "Attach scalp section rigidly",
                HairAction::Registration => "Name hairstyle",
                _ => "Prepare hair",
            })
        })();
        match result {
            Ok("") => {}
            Ok(label) => self.queue_hair(state, label, operation),
            Err(error) => self.hair.feedback = error,
        }
    }

    fn hair_motion_reason(&mut self) -> Result<(), String> {
        let revision = self.hair.state.as_ref().ok_or("Open Hair first")?.revision;
        let materials = self.cdmw_state["hair"]["materials_ready"].as_bool() == Some(true);
        if self.hair.topology_busy {
            return Err("Preparing hair sections".into());
        }
        if let Some((r, m, reason)) = &self.hair.readiness_cache
            && *r == revision
            && *m == materials
        {
            return reason.clone().map_or(Ok(()), Err);
        }
        let state = self.hair.state.as_ref().ok_or("Open Hair first")?;
        let doc = self
            .hair
            .preview
            .as_ref()
            .or(self.document.as_deref())
            .ok_or("Loading hair")?;
        if self.hair.topology_busy {
            return Err("Preparing hair sections".into());
        }
        if self.cdmw_state["hair"]["materials_ready"].as_bool() != Some(true) {
            return Err("Required hair textures are missing. Reload the hairstyle with its material dependencies.".into());
        }
        let parts: Vec<_> = doc.lods[0]
            .submeshes
            .iter()
            .enumerate()
            .filter(|(i, _)| {
                state.groups.iter().any(|g| g.part == *i as u32)
                    && (!state.prepared_parts.contains(&(*i as u32))
                        || state.locks.iter().any(|l| l.part == *i as u32))
            })
            .map(|(i, p)| (i as u32, p.positions.len()))
            .collect();
        let result = locks::readiness(state, &parts)
            .map_err(|e| e.to_string())
            .and_then(|()| {
                // A guide cannot safely rotate an entire scalp-sized section.
                // Keep these explicit bindings usable for static editing, but
                // require smaller root groups before simulating their offsets.
                let (min, max) = hair_bounds(state);
                let max_radius = (max - min).max_element() * 0.15;
                let existing: BTreeSet<_> = state
                    .locks
                    .iter()
                    .filter(|lock| lock.kind == LockKind::Bound)
                    .filter_map(|lock| lock.guide.map(|guide| (lock.part, guide)))
                    .collect();
                if state.bindings.iter().any(|binding| {
                    existing.contains(&(binding.part, binding.guide))
                        && binding.offset[0].hypot(binding.offset[1]) > max_radius
                }) {
                    Err("Existing hair sections are too wide for stable motion. Assign roots to smaller selections, or mark scalp sections rigid.".into())
                } else {
                    Ok(())
                }
            });
        self.hair.readiness_cache = Some((revision, materials, result.as_ref().err().cloned()));
        result
    }

    pub(super) fn draw_hair_parts(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let Some(state) = self.hair.state.as_ref() else {
            return;
        };
        ui.weak(crate::localization::tr(
            "Material sections · visibility does not change output",
        ));
        for group in &state.groups {
            let ids: Vec<_> = state
                .locks
                .iter()
                .filter(|l| l.part == group.part)
                .map(|l| l.id as usize)
                .collect();
            if ids.is_empty() {
                continue;
            }
            ui.horizontal(|ui| {
                let mut shown = !self.cdmw_hidden_parts.contains(&group.part);
                if ui
                    .checkbox(&mut shown, crate::localization::tr(""))
                    .on_hover_text(crate::localization::tr("Show section in viewport"))
                    .changed()
                {
                    actions.push(UiAction::SetPartVisibility {
                        indices: vec![group.part],
                        visible: shown,
                    });
                    self.hair.scene = None;
                }
                let selected = ids.iter().all(|id| self.hair.selected.contains(id));
                let label = format!("{} · {} locks", group.name, ids.len());
                if ui
                    .add_enabled(
                        shown,
                        egui::Button::new(crate::localization::tr(&label))
                            .selected(selected)
                            .truncate(),
                    )
                    .on_hover_text(crate::localization::tr(&label))
                    .on_disabled_hover_text(crate::localization::tr(&label))
                    .clicked()
                {
                    self.hair.selected = ids.iter().copied().collect();
                    self.hair.tool = Some(HairTool::Select);
                }
            });
        }
    }

    /// Imported (converted) hair keeps its appearance controls and the
    /// fitting reference; geometry is edited with the ordinary mesh tools.
    fn draw_converted_hair_controls(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        ui.weak(crate::localization::tr(
            "Converted to ordinary mesh. Undo restores Hair editing.",
        ));
        ui.label(crate::localization::tr(
            "Edit the imported hair with the Mesh Editor tools. Use Reference pieces to show or hide the character bust while you fit it.",
        ));
        ui.label(crate::localization::tr(
            "Imported hair is exported as static hair: it does not move with the donor's cloth physics.",
        ));
        crate::localization::collapsing("Appearance").show(ui, |ui| {
            self.draw_hair_colour_controls(ui, actions);
            self.draw_hair_texture_controls(ui, actions);
        });
    }

    fn draw_hair_colour_controls(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let color_available = self.cdmw_state["hair"]["texture_slots"]
            .as_array()
            .is_some_and(|slots| slots.iter().any(|slot| slot["role"] == "base_color"));
        ui.horizontal(|ui| {
            ui.label(crate::localization::tr("Hair color"));
            ui.color_edit_button_srgb(&mut self.hair.color);
        });
        if ui.add_enabled(color_available && self.cdmw_state["hair"]["materials_ready"] == true,
            egui::Button::new(crate::localization::tr("Apply hair color")))
            .on_hover_text(crate::localization::tr("Uses the original base-color DDS files to retain strand shading and transparency. Replaces color-map edits; Flow and surface maps stay unchanged. Undo restores the previous textures."))
            .on_hover_text(crate::localization::tr("This recolours the texture. The barber's dye colours are applied on top of it in game, so a dyed hairstyle shows both."))
            .on_disabled_hover_text(crate::localization::tr("Requires declared base-color slots and all material DDS files. Unknown slots can be edited in Texture Editor.")).clicked() {
            actions.push(UiAction::CdmwCommand{command:"hair_color",arguments:json!({"color":self.hair.color.map(|v| v as f32 / 255.0)}),label:"Change hair color"});
        }
    }

    fn draw_hair_texture_controls(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let textures: Vec<_> = self.cdmw_state["hair"]["textures"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|v| v.as_str().map(String::from))
            .collect();
        if !textures.is_empty() {
            self.hair.texture_index = self.hair.texture_index.min(textures.len() - 1);
            let texture_label = ui.label(crate::localization::tr("Texture to edit"));
            ui.weak(crate::localization::tr("All material DDS files are used together."))
                .on_hover_text(crate::localization::tr("This choice selects one file for editing. It does not disable the other textures or change the material slots used by exported hair."));
            egui::ComboBox::from_id_salt("Hair texture")
                .width(ui.available_width())
                .truncate()
                .selected_text(
                    textures[self.hair.texture_index]
                        .rsplit('/')
                        .next()
                        .unwrap_or("DDS"),
                )
                .show_ui(ui, |ui| {
                    for (i, path) in textures.iter().enumerate() {
                        ui.selectable_value(
                            &mut self.hair.texture_index,
                            i,
                            path.rsplit('/').next().unwrap_or(path),
                        );
                    }
                })
                .response
                .labelled_by(texture_label.id)
                .on_hover_text(&textures[self.hair.texture_index]);
            if let Some(slots) = self.cdmw_state["hair"]["texture_slots"].as_array() {
                for slot in slots.iter().filter(|slot| {
                    slot["path"].as_str() == Some(textures[self.hair.texture_index].as_str())
                }) {
                    let parameter = slot["parameter"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .unwrap_or("Unspecified slot");
                    ui.label(crate::localization::tr(parameter))
                        .on_hover_text(slot["material"].as_str().unwrap_or(""));
                    if slot["available"] != true {
                        ui.colored_label(
                            crate::cdmw_ui::cdmw_readable(ui, Color32::LIGHT_RED),
                            crate::localization::tr("Missing DDS"),
                        );
                    }
                }
            }
            for (title, command) in [
                ("Open in Texture Editor", "hair_texture_export"),
                ("Apply edited DDS…", "hair_texture"),
            ] {
                if ui.button(crate::localization::tr(title)).clicked() {
                    actions.push(UiAction::CdmwCommand {
                        command,
                        arguments: json!({"texture_path":textures[self.hair.texture_index]}),
                        label: "Hair texture",
                    });
                }
            }
        }
    }

    pub(super) fn draw_hair_controls(&mut self, ui: &mut egui::Ui, actions: &mut Vec<UiAction>) {
        let available = self.cdmw_state["hair"]["available"]
            .as_bool()
            .unwrap_or(false);
        if !available && self.hair.state.is_none() {
            return;
        }
        ui.heading(crate::localization::tr("Hair Tools (Experimental)"));
        ui.label(crate::localization::tr(
            "Not tested in game. Hairstyles may not work correctly.",
        ));
        if self.hair.state.is_none() {
            ui.label(crate::localization::tr("Use Hair Tools above the editor to choose a character and create or edit a hairstyle."));
            return;
        }
        if let Some(problem) = self.cdmw_state["hair"]["additive_problem"]
            .as_str()
            .filter(|p| !p.is_empty())
        {
            // Checked once when the hairstyle opened, as Build Mod will check it.
            ui.colored_label(
                ui.visuals().warn_fg_color,
                crate::localization::tr(
                    "Add New Barber Hairstyle cannot use this hairstyle. Replace Existing Hairstyle can still export it.",
                ),
            )
            .on_hover_text(problem);
        }
        if self.hair.state.as_ref().is_some_and(|s| s.converted) {
            self.draw_converted_hair_controls(ui, actions);
            return;
        }
        let ready = self.hair_input_ready() || self.hair_draw_input_ready();
        let state = self.hair.state.as_ref().unwrap();
        let has_generated = state.groups.iter().any(|g| g.mode == GroupMode::Generated);
        let has_existing = state.groups.iter().any(|g| g.mode == GroupMode::Existing);
        let can_draw = !state.groups.is_empty();
        let unresolved = state
            .locks
            .iter()
            .filter(|l| l.kind == LockKind::Unresolved)
            .count();
        let (min, max) = hair_bounds(state);
        let span = (max - min).max_element();
        let groups_meta: Vec<(u32, u32, String, f32, u32, [f32; 4])> = state
            .groups
            .iter()
            .map(|g| {
                (
                    g.id,
                    g.part,
                    g.name.clone(),
                    g.width,
                    g.cards_per_guide,
                    g.uv_rect,
                )
            })
            .collect();
        let unrebound = state.bound_reference != state.scalp.identity;
        let active_group_part = groups_meta
            .iter()
            .find(|(id, ..)| *id == self.hair.group)
            .or_else(|| groups_meta.first())
            .map_or(0, |(_, part, ..)| *part);
        let selected_locks_meta: Vec<(u32, LockKind, Option<[f32; 4]>)> = state
            .locks
            .iter()
            .filter(|l| self.hair.selected.contains(&(l.id as usize)))
            .map(|l| (l.part, l.kind, l.uv_rect))
            .collect();
        let supported = selected_locks_meta
            .iter()
            .all(|(_, kind, _)| *kind == LockKind::Generated);
        let selected_single_part = selected_locks_meta
            .first()
            .map(|(part, ..)| *part)
            .filter(|part| selected_locks_meta.iter().all(|(p, ..)| p == part));
        let draw_uv_presets = hair_uv_presets(&self.cdmw_state, active_group_part);
        let lock_uv_presets = selected_single_part
            .map(|part| hair_uv_presets(&self.cdmw_state, part))
            .unwrap_or_default();
        let unprepared_groups: Vec<_> = state
            .groups
            .iter()
            .filter_map(|g| {
                let ids: Vec<_> = state
                    .locks
                    .iter()
                    .filter(|l| l.part == g.part && !l.vertices.is_empty())
                    .map(|l| l.id as usize)
                    .collect();
                if ids.is_empty() {
                    None
                } else {
                    Some((g.name.clone(), ids))
                }
            })
            .collect();
        ui.label(crate::localization::tr(format!(
            "{} · {} locks selected",
            self.hair.style_name,
            self.hair.selected.len()
        )));
        if let Some(used) = self
            .hair
            .preview
            .as_ref()
            .or(self.document.as_deref())
            .and_then(|d| d.lods.first())
            .and_then(|lod| lod.submeshes.get(active_group_part as usize))
            .map(|part| part.positions.len())
        {
            let limit = hair::MAX_PART_VERTICES;
            let text = crate::localization::tr(format!(
                "Vertices in this material part: {used} of {limit}"
            ));
            let label = if used * 10 >= limit * 9 {
                egui::RichText::new(text).color(ui.visuals().warn_fg_color)
            } else {
                egui::RichText::new(text)
            };
            ui.label(label).on_hover_text(crate::localization::tr(
                "A PAC material part holds at most 65535 vertices. Dense hair uses fewer card sections per lock as it nears the limit.",
            ));
        }
        if ui
            .small_button(crate::localization::tr("Keyboard Shortcuts..."))
            .clicked()
        {
            self.shortcut_editor.open = true;
        }
        ui.add_enabled_ui(ready,|ui| {
            ui.horizontal_wrapped(|ui| {
                for (tool,name) in [(HairTool::Select,"Select"),(HairTool::Move,"Move"),(HairTool::Guide,"Draw"),
                    (HairTool::Erase,"Erase"),(HairTool::Cut,"Cut"),(HairTool::Lengthen,"Lengthen"),
                    (HairTool::Comb,"Comb"),(HairTool::Smooth,"Smooth"),(HairTool::Curl,"Curl"),(HairTool::Clump,"Clump"),(HairTool::Physics,"Physics")] {
                    let enabled = can_draw || tool != HairTool::Guide;
                    let help = match tool {
                        HairTool::Select => "Click visible hair. Ctrl-click adds or removes locks. Drag empty space for a marquee.",
                        HairTool::Move => "Drag the part of a lock you want to shape. Move reach controls how much nearby hair follows. The root stays attached.",
                        HairTool::Guide => "Start on the scalp, then drag to shape the lock. Works in Create and Edit hairstyles. Escape cancels.",
                        HairTool::Erase => "Brush to remove only the visible area of imported hair. Drawn locks erase as a whole. Enable Whole locks to remove connected sections.",
                        HairTool::Cut => "Click or drag to cut every visible lock inside the brush. Each lock is cut nearest the brush centre. Escape cancels.",
                        HairTool::Lengthen => "Drag to extend the tips of every visible lock inside the brush. Roots stay fixed.",
                        HairTool::Physics => "Paint Static or Physical directly on visible hair. No selection is needed. Roots stay fixed.",
                        _ => "Drag to groom every visible lock inside the brush. Selection does not restrict the brush.",
                    };
                    if ui.add_enabled(enabled,egui::Button::new(crate::localization::tr(name)).selected(self.hair.tool==Some(tool)))
                        .on_hover_text(crate::localization::tr(help))
                        .on_disabled_hover_text(crate::localization::tr("No hair material section is available for drawing.")).clicked(){self.hair.tool=Some(tool);self.cdmw_orbit_mode=false;}
                }
            });
            ui.separator();
            if self.hair.tool == Some(HairTool::Erase) {
                ui.checkbox(&mut self.hair.erase_whole_locks, crate::localization::tr("Whole locks"))
                    .on_hover_text(crate::localization::tr("A connected scalp section can cover most of the head. Turn off to erase only the brushed faces of imported hair."));
            }
            if self.hair.tool == Some(HairTool::Physics) {
                ui.horizontal_wrapped(|ui| {
                    ui.selectable_value(&mut self.hair.paint_static, true, crate::localization::tr("Static"));
                    ui.selectable_value(&mut self.hair.paint_static, false, crate::localization::tr("Physical"));
                });
                ui.weak(crate::localization::tr("Drawn and generated locks are exported as static hair. Physics paint on them changes only this preview."))
                    .on_hover_text(crate::localization::tr("CDMW does not author cloth guides for new hair, so new locks never inherit the donor's cloth physics."));
                ui.checkbox(&mut self.hair.physics_selected_only, crate::localization::tr("Selected locks only"))
                    .on_hover_text(crate::localization::tr("Restrict painting to selected locks. Turn off to brush any visible hair."));
                if self.hair.physics_selected_only && self.hair.selected.is_empty() {
                    ui.weak(crate::localization::tr("Select locks, or turn off Selected locks only to paint visible hair."));
                }
                crate::cdmw_ui::cdmw_legend(ui, Color32::from_rgb(60, 190, 245), crate::localization::tr("Blue: static"));
                crate::cdmw_ui::cdmw_legend(ui, Color32::from_rgb(245, 155, 60), crate::localization::tr("Orange: physical"));
            }
            if self.hair.tool == Some(HairTool::Guide) {
                if groups_meta.len() > 1 {
                    let current_name = groups_meta
                        .iter()
                        .find(|(id, ..)| *id == self.hair.group)
                        .map_or("Section", |(_, _, name, ..)| name.as_str());
                    let section_label = ui.label(crate::localization::tr("Target section"));
                    egui::ComboBox::from_id_salt("hair_draw_target_section")
                        .width(ui.available_width())
                        .truncate()
                        .selected_text(current_name)
                        .show_ui(ui, |ui| {
                            for (gid, _part, name, width, density, uv_rect) in &groups_meta {
                                if ui.selectable_label(self.hair.group == *gid, name).clicked() && self.hair.group != *gid {
                                    self.hair.group = *gid;
                                    self.hair.width = *width;
                                    self.hair.density = *density;
                                    self.hair.atlas = *uv_rect;
                                }
                            }
                        })
                        .response
                        .labelled_by(section_label.id);
                }
                if !draw_uv_presets.is_empty() {
                    let selected_label = matching_uv_preset_label(&draw_uv_presets, self.hair.atlas)
                        .unwrap_or("Donor strip");
                    let uv_label = ui.label(crate::localization::tr("Strand card"));
                    egui::ComboBox::from_id_salt("hair_draw_strand_card")
                        .width(ui.available_width())
                        .truncate()
                        .selected_text(crate::localization::tr(selected_label))
                        .show_ui(ui, |ui| {
                            for (label, rect) in &draw_uv_presets {
                                let chosen = (0..4).all(|i| (self.hair.atlas[i] - rect[i]).abs() < 0.005);
                                if ui.selectable_label(chosen, crate::localization::tr(label)).clicked() {
                                    self.hair.atlas = *rect;
                                }
                            }
                        })
                        .response
                        .labelled_by(uv_label.id);
                }
                ui.add(crate::cdmw_ui::numeric::slider(&mut self.hair.width, 0.0001..=(span*0.2).clamp(0.001,10.0)).text(crate::localization::tr("Draw width")));
                ui.add(crate::cdmw_ui::numeric::slider(&mut self.hair.density, 1..=32).text(crate::localization::tr("Draw cards")))
                    .on_hover_text(crate::localization::tr("Cards per new lock. Fewer cards make flatter, lighter locks; more add volume. Existing locks keep their settings."));
                ui.horizontal_wrapped(|ui| {
                    for (shape, label) in [(DrawShape::Freehand,"Freehand"), (DrawShape::Straight,"Straight"),
                        (DrawShape::Arc,"Arc"), (DrawShape::Circle,"Circle")] {
                        if ui.selectable_value(&mut self.hair.draw_shape, shape, crate::localization::tr(label))
                            .on_hover_text(crate::localization::tr(match shape {
                                DrawShape::Arc => "Drag from the scalp to set the endpoints. Bend controls the curve and its direction.",
                                DrawShape::Circle => "Drag from the scalp to set the circle diameter. Hold Ctrl to draw in the view plane.",
                                DrawShape::Straight => "Drag from the scalp to the tip. Enable Follow scalp to fit the line to the head.",
                                DrawShape::Freehand => "Start on the scalp, then drag to shape the lock. Escape cancels.",
                            })).changed() {
                            self.hair.draw_follow_scalp = shape == DrawShape::Freehand;
                        }
                    }
                });
                ui.checkbox(&mut self.hair.draw_follow_scalp, crate::localization::tr("Follow scalp"))
                    .on_hover_text(crate::localization::tr("Scalp collision stays active. Hold Ctrl to temporarily draw in the view plane."));
                match self.hair.draw_shape {
                    DrawShape::Freehand => { ui.add(crate::cdmw_ui::numeric::slider(&mut self.hair.draw_smoothing, 0.0..=1.0).text(crate::localization::tr("Stroke smoothing"))); }
                    DrawShape::Arc => {
                        ui.add(crate::cdmw_ui::numeric::slider(&mut self.hair.arc_bend, -1.5..=1.5).text(crate::localization::tr("Bend")));
                    }
                    DrawShape::Circle | DrawShape::Straight => {}
                }
            }
            if self.hair.tool == Some(HairTool::Move) {
                ui.add(crate::cdmw_ui::numeric::slider(&mut self.hair.move_reach, 0.05..=1.0).text(crate::localization::tr("Move reach")));
            }
            if !matches!(self.hair.tool,Some(HairTool::Select|HairTool::Move|HairTool::Guide|HairTool::Root)) {
                ui.add(crate::cdmw_ui::numeric::slider(&mut self.hair.radius,5.0..=160.0).text(crate::localization::tr("Brush size")));
                if !matches!(self.hair.tool, Some(HairTool::Physics | HairTool::Cut | HairTool::Erase)) { ui.add(crate::cdmw_ui::numeric::slider(&mut self.hair.strength,0.01..=1.0).text(crate::localization::tr("Strength"))); }
            }
            ui.checkbox(&mut self.hair.symmetry,crate::localization::tr("Symmetry"));
            if self.hair.tool==Some(HairTool::Select) {ui.checkbox(&mut self.hair.select_through,crate::localization::tr("Select through"));}
            if ui.add_enabled(!self.hair.selected.is_empty(),crate::cdmw_ui::cdmw_danger_button(ui, crate::localization::tr("Delete selected hair"))).clicked() {actions.push(UiAction::Hair(HairAction::DeleteGuides));}
            if unresolved>0 {
                ui.weak(crate::localization::tr(format!("{unresolved} original sections have no grooming guides")))
                    .on_hover_text(crate::localization::tr("Unchanged sections can be exported with their original game skinning. Prepare them only for grooming or motion preview."));
            }
            if has_existing {
                crate::localization::collapsing("Prepare sections for grooming").show(ui, |ui| {
                egui::ComboBox::from_id_salt("hair_unprepared_sections").selected_text(crate::localization::tr("Select sections to prepare")).show_ui(ui,|ui|{
                    for (name,ids) in &unprepared_groups {
                        let label=if name.to_lowercase().contains("front"){"Front"}else if name.to_lowercase().contains("tail"){"Lengths"}else if name.to_lowercase().contains("top"){"Crown"}else{name};
                        if ui.button(crate::localization::tr(format!("{label} · {} sections",ids.len()))).clicked(){self.hair.selected=ids.iter().copied().collect();self.hair.tool=Some(HairTool::Select);}
                    }
                });
                if ui.add_enabled(!self.hair.selected.is_empty(),egui::Button::new(crate::localization::tr("Set root / group selected sections")))
                    .on_hover_text(crate::localization::tr("Click the scalp to attach the selected sections as one lock. Select sections sharing a material.")).clicked(){self.hair.tool=Some(HairTool::Root);}
                if ui.add_enabled(!self.hair.selected.is_empty(),egui::Button::new(crate::localization::tr("Mark selected scalp sections as rigid"))).clicked(){actions.push(UiAction::Hair(HairAction::Rigid));}
                });
            }
            crate::localization::collapsing("Setup").show(ui,|ui| {
                ui.label(crate::localization::tr("Hairstyle name"));ui.text_edit_singleline(&mut self.hair.style_name);
                if ui.button(crate::localization::tr("Apply name")).clicked(){actions.push(UiAction::Hair(HairAction::Registration));}
                if has_generated {
                    if ui.button(crate::localization::tr("Start empty")).clicked(){actions.push(UiAction::Hair(HairAction::Empty));}
                    ui.label(crate::localization::tr("Starter shapes"));
                    ui.add(crate::cdmw_ui::numeric::slider(&mut self.hair.preset_length, 0.08..=0.60).text(crate::localization::tr("Starter length")));
                    ui.horizontal_wrapped(|ui| {
                        for (preset, title) in [(Preset::Cropped, "Cropped"), (Preset::Bob, "Bob"), (Preset::Long, "Long"), (Preset::Ponytail, "Ponytail")] {
                            if ui.button(crate::localization::tr(title)).clicked() {
                                actions.push(UiAction::Hair(HairAction::Fill(preset)));
                            }
                        }
                    });
                }
                if has_existing
                    && ui.button(crate::localization::tr("Prepare existing hair sections")).clicked()
                {
                    actions.push(UiAction::Hair(HairAction::Prepare));
                }
                if ui.button(crate::localization::tr("Change references…")).clicked(){actions.push(UiAction::CdmwCommand{command:"hair_begin",arguments:json!({"change_references":true}),label:"Change hair references"});}
                if ui
                    .add_enabled(
                        !self.hair.preparing(),
                        egui::Button::new(crate::localization::tr("Import custom hair mesh…")),
                    )
                    .on_hover_text(crate::localization::tr(
                        "Replace this hairstyle with an imported GLB, FBX, or OBJ mesh.",
                    ))
                    .clicked()
                {
                    actions.push(UiAction::CdmwCommand {
                        command: "hair_import_custom",
                        arguments: json!({}),
                        label: "Import custom hair mesh",
                    });
                }
                if unrebound
                    && ui.button(crate::localization::tr("Rebind to changed head")).clicked(){actions.push(UiAction::Hair(HairAction::Rebind));}
            });
            crate::localization::collapsing("Appearance").show(ui,|ui| {
                ui.horizontal(|ui| {
                    ui.label(crate::localization::tr("Background color"));
                    ui.color_edit_button_srgba(&mut self.viewport_background_colour);
                });
                self.draw_hair_colour_controls(ui, actions);
                ui.add_enabled_ui(!self.hair.selected.is_empty(),|ui| {
                    ui.add(crate::cdmw_ui::numeric::slider(&mut self.hair.width,0.0001..=(span*0.2).clamp(0.001,10.0)).text(crate::localization::tr("Lock width")));
                    ui.add_enabled(supported,crate::cdmw_ui::numeric::slider(&mut self.hair.density,1..=32).text(crate::localization::tr("Follower cards")))
                        .on_disabled_hover_text(crate::localization::tr("Existing locks preserve their source cards and UVs; follower density is available for generated locks."));
                    if supported && !lock_uv_presets.is_empty() {
                        let first_rect = selected_locks_meta
                            .first()
                            .and_then(|(_, _, uv)| *uv)
                            .unwrap_or(self.hair.atlas);
                        let all_same = selected_locks_meta
                            .iter()
                            .all(|(_, _, uv)| uv.unwrap_or(first_rect) == first_rect);
                        let active_label = if all_same {
                            matching_uv_preset_label(&lock_uv_presets, first_rect).unwrap_or("Donor strip")
                        } else {
                            "Mixed"
                        };
                        let lock_uv_label = ui.label(crate::localization::tr("Selected strand card"));
                        egui::ComboBox::from_id_salt("hair_lock_uv_strip")
                            .width(ui.available_width())
                            .truncate()
                            .selected_text(crate::localization::tr(active_label))
                            .show_ui(ui, |ui| {
                                for (label, rect) in &lock_uv_presets {
                                    let chosen = all_same
                                        && (0..4).all(|i| (first_rect[i] - rect[i]).abs() < 0.005);
                                    if ui.selectable_label(chosen, crate::localization::tr(label)).clicked() {
                                        actions.push(UiAction::Hair(HairAction::LockUv(Some(*rect))));
                                    }
                                }
                            })
                            .response
                            .labelled_by(lock_uv_label.id);
                    }
                    if ui.button(crate::localization::tr("Apply to selected locks")).clicked(){actions.push(UiAction::Hair(HairAction::Settings));}
                });
                self.draw_hair_texture_controls(ui, actions);
            });
        });
        ui.separator();
        ui.strong(crate::localization::tr("Motion"))
            .on_hover_text(crate::localization::tr("Editor motion preview. Static paint disables cloth in the output; physical areas retain the template's rig and physics."))
            .on_hover_text(crate::localization::tr("Preview motion is approximate. Game physics uses the donor's existing setup."));
        let reason = self.hair_motion_reason().err();
        ui.horizontal(|ui| {
            if ui
                .add_enabled(
                    reason.is_none() || self.hair.playing,
                    egui::Button::new(crate::localization::tr(if self.hair.playing {
                        "Pause"
                    } else {
                        "Play"
                    })),
                )
                .clicked()
            {
                self.hair.playing = !self.hair.playing;
                self.hair.last_tick = Instant::now();
            }
            if ui.button(crate::localization::tr("Reset")).clicked() {
                actions.push(UiAction::Hair(HairAction::Reset));
            }
        });
        if let Some(reason) = &reason {
            ui.weak(crate::localization::tr(reason));
        }
        let tests = [
            "Still",
            "Turn",
            "Nod",
            "Head and shoulders",
            "Body sway",
            "Wind",
        ];
        let movement_label = ui.label(crate::localization::tr("Movement test"));
        egui::ComboBox::from_id_salt("Movement test")
            .width(ui.available_width())
            .truncate()
            .selected_text(crate::localization::tr(
                tests[self.hair.head_test.min(5) as usize],
            ))
            .show_ui(ui, |ui| {
                for (i, label) in tests.iter().enumerate() {
                    ui.selectable_value(
                        &mut self.hair.head_test,
                        i as u32,
                        crate::localization::tr(*label),
                    );
                }
            })
            .response
            .labelled_by(movement_label.id);
        crate::localization::collapsing("Advanced").show(ui, |ui| {
            ui.checkbox(
                &mut self.hair.show_reference,
                crate::localization::tr("Show character bust"),
            )
            .on_hover_text(crate::localization::tr(
                "Alt-drag orbit · Shift-drag pan · wheel zoom · Escape cancel",
            ));
            ui.checkbox(
                &mut self.hair.show_guides,
                crate::localization::tr("Show guides and roots"),
            );
            ui.checkbox(
                &mut self.hair.show_collisions,
                crate::localization::tr("Show collision shapes"),
            );
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut self.hair.motion.damping, 0.0..=20.0)
                    .text(crate::localization::tr("Damping")),
            );
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut self.hair.motion.bend_compliance, 0.0..=0.005)
                    .text(crate::localization::tr("Shape softness")),
            );
            ui.add(
                crate::cdmw_ui::numeric::slider(&mut self.hair.motion.gravity[1], -20.0..=0.0)
                    .text(crate::localization::tr("Gravity")),
            );
            ui.horizontal(|ui| {
                ui.label(crate::localization::tr("Wind"));
                for v in &mut self.hair.motion.wind {
                    ui.add(
                        crate::cdmw_ui::numeric::value(v)
                            .speed(0.1)
                            .range(-30.0..=30.0),
                    );
                }
            });
            if ui
                .add_enabled(
                    ready
                        && reason.is_none()
                        && self
                            .hair
                            .simulation
                            .as_ref()
                            .is_some_and(|s| s.elapsed > 0.0),
                    egui::Button::new(crate::localization::tr("Use settled shape")),
                )
                .clicked()
            {
                actions.push(UiAction::Hair(HairAction::Settle));
            }
            if ui
                .add_enabled(
                    ready,
                    egui::Button::new(crate::localization::tr("Convert to ordinary mesh")),
                )
                .clicked()
            {
                actions.push(UiAction::Hair(HairAction::Convert));
            }
        });
        if self.hair.topology_busy {
            ui.spinner();
            ui.label(crate::localization::tr("Preparing hair…"));
        }
        if self.hair.saving() {
            ui.weak(crate::localization::tr(
                "Saving completed actions in order…",
            ));
        }
        if !self.hair.feedback.is_empty() {
            ui.weak(crate::localization::tr(&self.hair.feedback));
        }
    }
}

impl HairEditor {
    pub(super) fn active(&self) -> bool {
        self.state.as_ref().is_some_and(|s| !s.converted)
    }
    pub(super) fn invalidate_scene(&mut self) {
        self.scene = None;
    }
    fn pending_edits(&self) -> usize {
        usize::from(self.job.is_some())
            + self.queued.len()
            + self.publications.len()
            + usize::from(self.inflight.is_some())
    }
    pub(super) fn saving(&self) -> bool {
        self.job.is_some()
            || !self.queued.is_empty()
            || !self.publications.is_empty()
            || self.inflight.is_some()
            || !self.pending_history.is_empty()
    }
    pub(super) fn preparing(&self) -> bool {
        self.saving() || self.stroke.is_some()
    }
}

fn adopt_prepared_hair_geometry(state: &mut HairState, prepared: &HairState) {
    // A later Draw owns its guide points and IDs already, but its rendered base
    // must use the bindings and vertex ownership of the completed document.
    state.bindings.clone_from(&prepared.bindings);
    state.vertex_sources.clone_from(&prepared.vertex_sources);
    state.prepared_parts.clone_from(&prepared.prepared_parts);
    let vertices: HashMap<_, _> = prepared
        .locks
        .iter()
        .map(|lock| (lock.id, &lock.vertices))
        .collect();
    for lock in &mut state.locks {
        if let Some(old) = vertices.get(&lock.id) {
            lock.vertices.clone_from(old);
        }
    }
}

fn hair_snapshot_bytes(state: &HairState, document: &MeshDocument) -> usize {
    // Reserve for the generated result too: queued Draws do not have their new
    // card arrays yet. Large hairstyles reach the memory budget before the
    // small-edit burst limit. A single otherwise valid edit is still allowed.
    let references = std::iter::once(&state.scalp)
        .chain(&state.references)
        .map(|s| 12 * (s.positions.len() + s.triangles.len()))
        .sum::<usize>();
    let document_bytes = document
        .lods
        .iter()
        .flat_map(|lod| &lod.submeshes)
        .map(|part| {
            part.positions.len() * 12
                + part.normals.len() * 12
                + part.uvs.len() * 8
                + part.indices.len() * 4
                + part.source_vertex_indices.len() * 4
        })
        .sum::<usize>();
    let max_cards = state.locks.iter().map(|lock| lock.cards).max().unwrap_or(0);
    let generated_vertices = state
        .guides
        .iter()
        .enumerate()
        .filter_map(|(gi, guide)| {
            let group = state.groups.iter().find(|g| g.id == guide.group)?;
            let is_gen = group.mode == GroupMode::Generated
                || state
                    .locks
                    .iter()
                    .any(|l| l.guide == Some(gi as u32) && l.kind == LockKind::Generated);
            if !is_gen {
                return None;
            }
            let cards = state
                .locks
                .iter()
                .find(|l| l.guide == Some(gi as u32) && l.cards > 0)
                .map_or(group.cards_per_guide.max(max_cards), |l| l.cards);
            Some((guide.points.len().saturating_sub(1) * 3 + 1) * 2 * cards as usize)
        })
        .sum::<usize>()
        .min(hair::MAX_HAIR_VERTICES);
    references
        + document_bytes.max(generated_vertices * 64)
        + (state.bindings.len() * std::mem::size_of::<hair::VertexBinding>())
            .max(generated_vertices * 52)
        + state
            .locks
            .iter()
            .map(|l| 4 * l.vertices.len() + 128)
            .sum::<usize>()
        + state
            .guides
            .iter()
            .map(|g| 12 * g.points.len() + g.pinned.len() + 128)
            .sum::<usize>()
        + 64 * 1024
}

fn build_scene(
    document: &MeshDocument,
    state: &HairState,
    reference: bool,
    visible: Option<&HashSet<u32>>,
    generation: u64,
) -> HairScene {
    let mut snapshot = DrawSnapshot {
        shader_masks: Vec::new(),
        tangents: Vec::new(),
        mesh_identity: u64::MAX - 1,
        draw_revision: 0,
        topology_generation: generation,
        positions: vec![],
        normals: vec![],
        uvs: vec![],
        indices: vec![],
        triangle_materials: vec![],
        selected_vertices: vec![],
        fingerprint: format!("hair-{generation}"),
    };
    let mut parts = vec![];
    for (index, part) in document.lods[0].submeshes.iter().enumerate() {
        if visible.is_some_and(|v| !v.contains(&(index as u32))) {
            continue;
        }
        let is_generated_part = state
            .groups
            .iter()
            .any(|g| g.part == index as u32 && g.mode == GroupMode::Generated);
        if is_generated_part
            && !state.groups.iter().any(|g| {
                g.part == index as u32 && state.guides.iter().any(|guide| guide.group == g.id)
            })
        {
            continue;
        }
        if state.prepared_parts.contains(&(index as u32))
            && !state
                .locks
                .iter()
                .any(|l| l.part == index as u32 && !l.vertices.is_empty())
        {
            continue;
        }
        let first = snapshot.positions.len();
        snapshot.positions.extend_from_slice(&part.positions);
        snapshot.shader_masks.extend(
            part.shader_masks
                .iter()
                .copied()
                .chain(std::iter::repeat([1.0, 1.0, 0.0]))
                .take(part.positions.len()),
        );
        let mut part_normals = part.normals.clone();
        if part_normals.len() != part.positions.len() {
            normals(&part.positions, &part.indices, &mut part_normals);
        }
        snapshot.normals.extend(part_normals);
        snapshot.uvs.extend(
            part.uvs
                .iter()
                .copied()
                .chain(std::iter::repeat([0.0; 2]))
                .take(part.positions.len()),
        );
        snapshot
            .indices
            .extend(part.indices.iter().map(|i| i + first as u32));
        snapshot
            .triangle_materials
            .extend(std::iter::repeat_n(index as u32, part.indices.len() / 3));
        parts.push((
            index as u32,
            first,
            part.positions.len(),
            part.indices.clone(),
        ));
    }
    let reference_start = snapshot.positions.len();
    let mut head_reference_ranges = vec![];
    if reference {
        for mesh in std::iter::once(&state.scalp).chain(&state.references) {
            if mesh.identity.starts_with("collision:") {
                continue;
            }
            let first = snapshot.positions.len() as u32;
            if std::ptr::eq(mesh, &state.scalp) || mesh.identity.starts_with("head:") {
                head_reference_ranges.push(first as usize..first as usize + mesh.positions.len());
            }
            let indices: Vec<_> = mesh.triangles.iter().flatten().copied().collect();
            let mut reference_normals = vec![];
            normals(&mesh.positions, &indices, &mut reference_normals);
            snapshot.positions.extend_from_slice(&mesh.positions);
            snapshot
                .shader_masks
                .extend(std::iter::repeat_n([1.0, 1.0, 0.0], mesh.positions.len()));
            snapshot.normals.extend(reference_normals);
            snapshot
                .uvs
                .extend(std::iter::repeat_n([0.0; 2], mesh.positions.len()));
            snapshot.indices.extend(indices.iter().map(|i| i + first));
            snapshot.triangle_materials.extend(std::iter::repeat_n(
                document.lods[0].submeshes.len() as u32,
                indices.len() / 3,
            ));
        }
        // Scalp and neck remain separate motion roles but share a fitting seam.
        // Average coincident reference normals so that boundary and PAC UV seams
        // do not appear as a hard collar on the untextured mannequin.
        let key = |p: [f32; 3]| p.map(|v| (v * 100_000.0).round() as i64);
        let mut shared = std::collections::HashMap::<[i64; 3], Vec3>::new();
        for i in reference_start..snapshot.positions.len() {
            *shared.entry(key(snapshot.positions[i])).or_default() +=
                Vec3::from(snapshot.normals[i]);
        }
        for i in reference_start..snapshot.positions.len() {
            snapshot.normals[i] = shared[&key(snapshot.positions[i])]
                .normalize_or_zero()
                .to_array();
        }
    }
    let mut vertex_locks = vec![None; snapshot.positions.len()];
    for (part, first, count, _) in &parts {
        for lock in state.locks.iter().filter(|l| l.part == *part) {
            for vertex in &lock.vertices {
                if (*vertex as usize) < *count {
                    vertex_locks[first + *vertex as usize] = Some(lock.id);
                }
            }
        }
    }
    let mut vertex_along = vec![0.0; snapshot.positions.len()];
    for (part, first, count, _) in &parts {
        for binding in state.bindings.iter().filter(|b| b.part == *part) {
            if (binding.vertex as usize) < *count {
                vertex_along[first + binding.vertex as usize] = binding.segment as f32 + binding.t;
            }
        }
    }
    let picking = hair::surface::SurfaceIndex::new(&snapshot.positions, &snapshot.indices);
    let scalp_indices: Vec<_> = state.scalp.triangles.iter().flatten().copied().collect();
    let scalp_picking = hair::surface::SurfaceIndex::new(&state.scalp.positions, &scalp_indices);
    HairScene {
        picking,
        vertex_locks,
        vertex_along,
        picking_indices: snapshot.indices.clone(),
        scalp_indices,
        scalp_picking,
        rest: snapshot.clone(),
        frame: snapshot,
        parts,
        reference_start,
        head_reference_ranges,
        show_reference: reference,
        applied: false,
    }
}

/// Reference piece index used for the converted-hair fitting bust.
pub(super) const HAIR_REFERENCE_PIECE: usize = usize::MAX - 1;

fn hair_reference_piece(state: &HairState) -> Option<crate::cdmw_session::LoadedReferencePiece> {
    let mut snapshot = DrawSnapshot {
        shader_masks: Vec::new(),
        tangents: Vec::new(),
        mesh_identity: u64::MAX - 2,
        draw_revision: 0,
        topology_generation: 0,
        positions: vec![],
        normals: vec![],
        uvs: vec![],
        indices: vec![],
        triangle_materials: vec![],
        selected_vertices: vec![],
        fingerprint: format!("hair-reference-{}", state.scalp.identity),
    };
    for mesh in std::iter::once(&state.scalp).chain(&state.references) {
        if mesh.identity.starts_with("collision:") {
            continue;
        }
        let first = snapshot.positions.len() as u32;
        let indices: Vec<_> = mesh.triangles.iter().flatten().copied().collect();
        let mut reference_normals = vec![];
        normals(&mesh.positions, &indices, &mut reference_normals);
        snapshot.positions.extend_from_slice(&mesh.positions);
        snapshot
            .shader_masks
            .extend(std::iter::repeat_n([1.0, 1.0, 0.0], mesh.positions.len()));
        snapshot.normals.extend(reference_normals);
        snapshot
            .uvs
            .extend(std::iter::repeat_n([0.0; 2], mesh.positions.len()));
        snapshot.indices.extend(indices.iter().map(|i| i + first));
        snapshot
            .triangle_materials
            .extend(std::iter::repeat_n(0, indices.len() / 3));
    }
    (!snapshot.indices.is_empty()).then(|| crate::cdmw_session::LoadedReferencePiece {
        index: HAIR_REFERENCE_PIECE,
        name: crate::localization::tr("Character bust"),
        visible: true,
        snapshot,
        part_count: 1,
        textures: vec![],
        layers: vec![],
        material_presentations: vec![],
    })
}

fn hair_bounds(state: &HairState) -> (Vec3, Vec3) {
    state.scalp.positions.iter().fold(
        (Vec3::splat(f32::INFINITY), Vec3::splat(f32::NEG_INFINITY)),
        |(min, max), p| (min.min(Vec3::from(*p)), max.max(Vec3::from(*p))),
    )
}

fn hair_uv_presets(state: &Value, part: u32) -> Vec<(String, [f32; 4])> {
    let key = part.to_string();
    state["hair"]["uv_presets"][key]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|row| {
            let label = row["label"].as_str()?.to_owned();
            let arr = row["uv_rect"].as_array()?;
            if arr.len() != 4 {
                return None;
            }
            let rect = [
                arr[0].as_f64()? as f32,
                arr[1].as_f64()? as f32,
                arr[2].as_f64()? as f32,
                arr[3].as_f64()? as f32,
            ];
            rect.iter().all(|v| v.is_finite()).then_some((label, rect))
        })
        .collect()
}

fn matching_uv_preset_label(presets: &[(String, [f32; 4])], rect: [f32; 4]) -> Option<&str> {
    presets
        .iter()
        .find(|(_, preset)| (0..4).all(|i| (preset[i] - rect[i]).abs() < 0.005))
        .map(|(label, _)| label.as_str())
}
