#![forbid(unsafe_code)]
use crate::preview_effect_lightning::LightningView;

use crate::preview_effects::push_effect_line;
#[cfg(test)]
use crate::preview_effects::{effect_emitter_billboards, particle_kinematics};

use crate::camera::{OrbitCamera, StandardView};
use crate::cdmw_material_preview_factors;
use crate::cdmw_session::{
    CdmwEffectTextureResource, CdmwTextureResource, LoadedCdmwSessionPackage, PREVIEW_BACKEND,
    PREVIEW_PROTOCOL, RENDERER, SessionMaterialPresentation,
};
use crate::cdmw_ui::viewport_shading::{ViewportShadingHud, ViewportShadingState};
use crate::preview_geometry::{PreviewGeometry, placed_scene, retain_live_placement};
use crate::preview_loader::{LoadRequest, PreviewLoader};
use anyhow::{Context, Result};
use cdmw_formats::{MeshDocument, SourceRange, Submesh};
use cdmw_mesh::{DrawSnapshot, Provenance, Selection, WorkingMesh};
use cdmw_render_wgpu::{
    CustomHdriPreview, EffectLineVertex, EnvironmentPreset, LightingDepthSettings, LightingPreset,
    MaterialPreviewFactors, StudioLookSettings, ViewMode, WindowRenderer,
};
use crossbeam_channel::{Receiver, Sender, bounded};
use egui::{Pos2, Rect, Vec2 as EguiVec2};
use glam::{Mat4, Quat, Vec2, Vec3};
use serde_json::{Map, Value, json};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};
use winit::application::ApplicationHandler;
use winit::event::{ElementState, MouseButton, MouseScrollDelta, WindowEvent};
use winit::event_loop::{ActiveEventLoop, ControlFlow, EventLoopProxy};
use winit::keyboard::{Key, ModifiersState, NamedKey};
use winit::window::{Window, WindowAttributes, WindowId};

const CONTROL_QUEUE_BOUND: usize = 256;
const OUTBOUND_QUEUE_BOUND: usize = 128;

pub(crate) const CAPABILITIES: &[&str] = &[
    "embedded_child_window_v1",
    "rust_preview_runtime_v1",
    "preview_profile_read_only_v1",
    "preview_session_v1",
    "resident_package_load_v1",
    "resident_preview_package_replace_v2",
    "absolute_camera_state_v1",
    "view_state_changed_v1",
    "viewport_display_modes_v1",
    "read_only_part_pick_v1",
    "overlay_state_update_v1",
    "skeleton_overlay_v1",
    "pbd_cloth_overlay_v1",
    "deterministic_offscreen_capture_v1",
    "comparison_scene_v1",
    "alignment_preview_v1",
    "semantic_framing_v1",
    "gpu_scene_transforms_v1",
    "full_gizmo_handles_v1",
    "camera_navigator_v1",
    "lighting_presets_v1",
    "static_replacement_mesh_input_v1",
    "effect_particle_preview_v1",
    "translucent_material_preview_v1",
    "textured_effect_particles_v1",
    "ui_theme_state_v1",
    "ui_localization_v1",
    "dialog_prewarm_hold_v1",
    "edit_in_place_v1",
    "package_capture_v1",
    "own_viewport_edit_v1",
    "viewport_open_v1",
    "page_open_v1",
    "multi_edit_v1",
];

pub(crate) fn control_contract() -> Value {
    let commands = [
        ("preview_session_state", "both", "preview_session_state_ack"),
        ("package_load_request", "both", "package_loaded"),
        ("canonical_view_request", "both", "canonical_view_applied"),
        (
            "presentation_state_update",
            "both",
            "presentation_state_update_ack",
        ),
        ("overlay_state_update", "both", "overlay_state_update_ack"),
        ("scene_state_update", "both", "scene_state_update_ack"),
        (
            "material_parameter_update",
            "both",
            "material_parameter_update_ack",
        ),
        ("activate_request", "both", "activated"),
        ("deactivate_request", "both", "deactivated"),
        ("prewarm_hold_request", "both", "prewarm_held"),
        ("reembed_request", "both", "reembedded"),
        ("capture_request", "both", "capture_result"),
        ("package_capture_request", "both", "package_capture_result"),
        ("ui_localization_state", "both", "ui_localization_state_ack"),
        ("ui_theme_state", "both", "ui_theme_state_ack"),
        ("tool_state", "static_replacement", "tool_state_ack"),
        (
            "preview_vertex_update",
            "static_replacement",
            "preview_vertex_update_ack",
        ),
        (
            "preview_triangle_update",
            "static_replacement",
            "preview_triangle_update_ack",
        ),
        (
            "selection_update",
            "static_replacement",
            "selection_update_ack",
        ),
        ("close_request", "both", "process_exit"),
        ("cancel", "both", "process_exit"),
    ]
    .into_iter()
    .map(|(command, profile, feedback)| {
        json!({
            "command": command,
            "profile": profile,
            "feedback": feedback,
            "compiled_dispatch": true,
            "rust_implemented": true,
        })
    })
    .collect::<Vec<_>>();
    json!({
        "schema": "cdmw_rust_preview_control_contract_v1",
        "protocol": PREVIEW_PROTOCOL,
        "package": "cdmw_rust_preview_package_v1",
        "renderer": RENDERER,
        "backend": PREVIEW_BACKEND,
        "viewport_only": true,
        "profiles": ["read_only", "static_replacement"],
        "capabilities": CAPABILITIES,
        "commands": commands,
        "read_only_mutations_rejected": true,
        "ok": true,
    })
}

#[derive(Debug)]
enum Incoming {
    Message(Value),
    Error(String),
    Closed,
}

#[derive(Debug)]
struct CaptureResult {
    request_id: u64,
    output_path: PathBuf,
    result: std::result::Result<(), String>,
}

#[derive(Debug)]
struct PreviewBridge {
    incoming: Receiver<Incoming>,
    outbound: Sender<Value>,
    session_id: String,
    process_generation: u64,
    /// Set for another viewport of the engine (P4 V5): every line it writes
    /// names it, since sessions follow the packages and are not unique.
    viewport_id: Option<String>,
}

impl PreviewBridge {
    /// The engine's one stdin reader feeds this bridge (P4 V3); the returned
    /// route is where it puts the Preview's lines.
    fn new(session_id: String, process_generation: u64) -> (Self, PreviewRoute) {
        let (incoming_tx, incoming) = bounded(CONTROL_QUEUE_BOUND);
        let (outbound, outbound_rx) = bounded(OUTBOUND_QUEUE_BOUND);
        let route = PreviewRoute(incoming_tx);
        thread::Builder::new()
            .name("cdmw-rust-preview-output".to_owned())
            .spawn(move || {
                // Lock per line: the edit state's writer shares this stream (V3).
                let output = std::io::stdout();
                while let Ok(value) = outbound_rx.recv() {
                    let Ok(mut line) = serde_json::to_vec(&value) else {
                        break;
                    };
                    line.push(b'\n');
                    let mut writer = output.lock();
                    if writer.write_all(&line).is_err() || writer.flush().is_err() {
                        break;
                    }
                }
            })
            .expect("Preview output thread");
        (
            Self {
                incoming,
                outbound,
                session_id,
                process_generation: process_generation.max(1),
                viewport_id: None,
            },
            route,
        )
    }
}

/// Where the engine's one stdin reader puts the Preview's lines (P4 V3).
#[derive(Clone, Debug)]
pub struct PreviewRoute(Sender<Incoming>);

impl PreviewRoute {
    pub fn message(&self, value: Value) {
        if self.0.try_send(Incoming::Message(value)).is_err() {
            let _ = self
                .0
                .try_send(Incoming::Error("Preview protocol queue is full".to_owned()));
        }
    }

    pub fn error(&self, message: String) {
        let _ = self.0.try_send(Incoming::Error(message));
    }

    pub fn closed(&self) {
        let _ = self.0.send(Incoming::Closed);
    }

    /// A route and a count of the messages that reached it, for routing tests.
    #[cfg(test)]
    pub(crate) fn for_test() -> (Self, impl Fn() -> usize) {
        let (sender, receiver) = bounded(8);
        (Self(sender), move || {
            receiver
                .try_iter()
                .filter(|item| matches!(item, Incoming::Message(_)))
                .count()
        })
    }
}

impl PreviewBridge {
    fn send(&self, mut value: Value) {
        if let Some(object) = value.as_object_mut() {
            object
                .entry("protocol".to_owned())
                .or_insert_with(|| json!(PREVIEW_PROTOCOL));
            object
                .entry("session_id".to_owned())
                .or_insert_with(|| json!(self.session_id));
            object
                .entry("process_generation".to_owned())
                .or_insert_with(|| json!(self.process_generation));
            if let Some(viewport_id) = &self.viewport_id {
                object.insert("viewport_id".to_owned(), json!(viewport_id));
            }
        }
        let _ = self.outbound.try_send(value);
    }

    fn announce(&self, child_hwnd: u64, parent_hwnd: u64, adapter: &str) {
        let common = json!({
            "profile": "preview",
            "renderer": RENDERER,
            "edit_backend": PREVIEW_BACKEND,
            "process_id": std::process::id(),
            "child_hwnd": child_hwnd,
            "form_hwnd": child_hwnd,
            "embedded_parent_hwnd": parent_hwnd,
            "capabilities": CAPABILITIES,
            "adapter": adapter,
        });
        let mut protocol_ready = common.clone();
        protocol_ready["event"] = json!("protocol_ready");
        self.send(protocol_ready);
        let mut ready = common;
        ready["event"] = json!("ready");
        self.send(ready);
    }

    fn poll(&self) -> Vec<Incoming> {
        let mut events = Vec::new();
        while let Ok(event) = self.incoming.try_recv() {
            events.push(event);
        }
        events
    }
}

#[derive(Debug, Default)]
struct PreviewState {
    presentation: Value,
    overlays: Value,
    scene: Value,
    material_parameters: Value,
    theme: Value,
}

impl PreviewState {
    fn needs_animated_frame(&self, visible: bool, material_animation: bool) -> bool {
        let display = &self.presentation["display"];
        let particles = display["effect_particles_visible"]
            .as_bool()
            .unwrap_or(true)
            && self.scene["effects_overlay"]["emitters"]
                .as_array()
                .is_some_and(|emitters| !emitters.is_empty());
        visible
            && (particles || material_animation)
            && !display["effect_particles_paused"]
                .as_bool()
                .unwrap_or(false)
    }
}

#[derive(Debug, Clone)]
struct GizmoDrag {
    tool: String,
    handle: String,
    start_pointer: Vec2,
    start_placement: Value,
    start_model_matrix: Mat4,
    start_pivot: Vec3,
    start_anchor: Vec3,
}

#[derive(Debug, Clone)]
struct NavigatorDrag {
    start_pointer: Vec2,
    last_pointer: Vec2,
    moved: bool,
}

#[derive(Debug, Clone)]
struct PendingGizmoUpdate {
    tool: String,
    handle: String,
    placement: Value,
}

#[derive(Debug)]
struct EffectClock {
    elapsed: f32,
    speed: f32,
    seek_serial: u64,
    last_tick: Instant,
    /// Replay period for an effect that plays once; zero runs continuously.
    loop_seconds: f32,
}

impl EffectClock {
    fn new() -> Self {
        Self {
            elapsed: 0.0,
            speed: 1.0,
            seek_serial: 0,
            last_tick: Instant::now(),
            loop_seconds: 0.0,
        }
    }

    fn sample(&mut self, paused: bool) -> f32 {
        let now = Instant::now();
        let delta = now.duration_since(self.last_tick).as_secs_f32();
        self.last_tick = now;
        if !paused {
            // A suspended or heavily loaded UI must not make the next frame
            // fast-forward through an unbounded amount of simulation.
            self.elapsed += delta.clamp(0.0, 0.1) * self.speed;
        }
        if self.loop_seconds > 0.0 {
            // Keep the stored clock monotonic; only the sampled time replays.
            self.elapsed % self.loop_seconds
        } else {
            self.elapsed
        }
    }

    fn reset(&mut self) {
        self.elapsed = 0.0;
        self.seek_serial = 0;
        self.last_tick = Instant::now();
    }
}

#[derive(Debug, PartialEq, Eq)]
enum PreviewRenderFailure {
    WaitForRedraw,
    RetrySurface,
    RecoverGpu,
    Failed,
}

fn preview_render_failure(
    error: &cdmw_render_wgpu::RenderError,
    failures: &mut u32,
) -> PreviewRenderFailure {
    use cdmw_render_wgpu::RenderError;
    match error {
        RenderError::SurfaceFrame(reason) if reason == "occluded" => {
            *failures = 0;
            PreviewRenderFailure::WaitForRedraw
        }
        RenderError::SurfaceFrame(reason)
            if matches!(reason.as_str(), "timeout" | "outdated" | "lost") =>
        {
            *failures = failures.saturating_add(1);
            if *failures <= 5 {
                PreviewRenderFailure::RetrySurface
            } else {
                PreviewRenderFailure::Failed
            }
        }
        RenderError::GpuFault(_) => PreviewRenderFailure::RecoverGpu,
        _ => PreviewRenderFailure::Failed,
    }
}

/// The one device of an engine process, for its life (section 8.8 cause 2). The
/// first renderer makes it, from Browse's window when Browse draws first, and every
/// later renderer of the process (Browse after an idle release, other viewports,
/// pages, edits in windows of their own, captures) draws on it. Dropping a window,
/// a scene or a renderer never drops it.
#[derive(Clone, Default)]
pub(crate) struct EngineDevice(Arc<std::sync::Mutex<Option<cdmw_render_wgpu::SharedGpu>>>);

impl EngineDevice {
    /// The process's device, unless it has faulted: a faulted device is handed to
    /// no new window, page or capture (section 8.9, review of b585ee0c).
    pub(crate) fn get(&self) -> Option<cdmw_render_wgpu::SharedGpu> {
        self.0.lock().ok()?.clone().filter(|gpu| !gpu.faulted())
    }

    /// The first device made becomes the process's; a later one replaces it only
    /// when it has faulted, so windows opened after a fault share the new one.
    pub(crate) fn adopt(&self, gpu: cdmw_render_wgpu::SharedGpu) {
        if let Ok(mut slot) = self.0.lock()
            && slot
                .as_ref()
                .is_none_or(cdmw_render_wgpu::SharedGpu::faulted)
        {
            *slot = Some(gpu);
        }
    }
}

/// A renderer for `window` on the engine's device, or the renderer that makes it.
/// A device that cannot present to the window, or that has faulted, gives the
/// window a device of its own, as before; rebuilding the one device after a fault
/// comes later (section 8.8 cause 2, point 4).
pub(crate) fn engine_renderer(
    device: &EngineDevice,
    window: Arc<Window>,
) -> std::result::Result<WindowRenderer, cdmw_render_wgpu::RenderError> {
    if let Some(gpu) = device.get() {
        match WindowRenderer::new_on(&gpu, window.clone()) {
            Ok(renderer) => return Ok(renderer),
            Err(error) => tracing::warn!("window falls back to a device of its own: {error}"),
        }
    }
    let renderer = pollster::block_on(WindowRenderer::new(window))?;
    device.adopt(renderer.shared_gpu());
    Ok(renderer)
}

/// How long the capture pool may sit without a job before it is dropped.
const CAPTURE_POOL_IDLE: Duration = Duration::from_secs(30);

fn capture_pool_due(idle: bool, since: Option<Instant>, now: Instant) -> bool {
    idle && since.is_some_and(|since| now >= since + CAPTURE_POOL_IDLE)
}

#[derive(Default)]
struct PreviewRendererIdle {
    release_at: Option<Instant>,
}

impl PreviewRendererIdle {
    fn pause(&mut self, now: Instant) {
        self.release_at.get_or_insert(now + Duration::from_secs(15));
    }

    fn resume(&mut self) {
        self.release_at = None;
    }

    fn take_due(&mut self, now: Instant) -> bool {
        if self.release_at.is_some_and(|deadline| now >= deadline) {
            self.release_at = None;
            return true;
        }
        false
    }
}

#[derive(Default)]
struct PreviewTextureUploads {
    base: usize,
    effect: usize,
    layer: usize,
    layer_texture: usize,
    pending: bool,
    started: Option<Instant>,
    bytes: usize,
    maximum_slice_bytes: usize,
    maximum_slice_ms: f64,
}

pub struct PreviewApplication {
    window: Option<Arc<Window>>,
    parent_hwnd: u64,
    renderer: Option<WindowRenderer>,
    renderer_idle: PreviewRendererIdle,
    /// The process's one device (section 8.8 cause 2): the engine's, shared by
    /// every window, page, edit and capture; an idle release never drops it.
    device: EngineDevice,
    bridge: PreviewBridge,
    package: LoadedCdmwSessionPackage,
    document: MeshDocument,
    mesh: WorkingMesh,
    geometry: PreviewGeometry,
    snapshot: DrawSnapshot,
    snapshot_scene_roles: Option<Vec<u32>>,
    textures: Vec<CdmwTextureResource>,
    layers: Vec<cdmw_render_wgpu::MaterialLayerSet>,
    texture_uploads: PreviewTextureUploads,
    deferred_capture: Option<(u64, Value)>,
    effect_textures: Vec<CdmwEffectTextureResource>,
    effect_texture_indices: HashMap<String, usize>,
    effect_data_texture_indices: HashMap<String, usize>,
    effect_surfaces: crate::preview_effect_spawn::EffectSurfaces,
    effect_meshes: crate::preview_effect_mesh::EffectMeshes,
    effect_mesh_indices: Vec<Option<usize>>,
    presentations: Vec<SessionMaterialPresentation>,
    camera: OrbitCamera,
    view_mode: ViewMode,
    state: PreviewState,
    visible: bool,
    exit_requested: bool,
    pointer: Option<Vec2>,
    orbiting: bool,
    modifiers: ModifiersState,
    left_camera_drag: bool,
    panning: bool,
    right_press: Option<Vec2>,
    hovered_part: Option<u32>,
    hovered_gizmo_handle: Option<String>,
    gizmo_drag: Option<GizmoDrag>,
    navigator_drag: Option<NavigatorDrag>,
    hovered_navigator: (bool, Option<StandardView>),
    pending_gizmo_update: Option<PendingGizmoUpdate>,
    scene_revision: u64,
    effect_clock: EffectClock,
    loader: PreviewLoader,
    wake_proxy: EventLoopProxy<()>,
    capture_in_flight: bool,
    next_frame: Option<Instant>,
    render_failures: u32,
    gpu_recovery: cdmw_render_wgpu::GpuRecovery,
    capture_tx: Sender<CaptureResult>,
    capture_rx: Receiver<CaptureResult>,
    newest_package_generation: u64,
    newest_package_request_id: u64,
    package_waiting_for_interaction: bool,
    /// The edit state holds the window's renderer (P4 V3).
    lent: bool,
    /// Icon captures draw textured whatever view mode is chosen (P4 V3).
    icon_capture: bool,
    /// Off-screen captures of other packages on this device (P4 V5).
    package_captures: Option<crate::package_capture::PackageCaptures>,
    /// Since when the capture pool has had nothing to do; it is dropped after a while.
    captures_idle_since: Option<Instant>,
    /// The scene revision when Browse's renderer was lent: its kept scene is put
    /// back only if no package load changed it meanwhile (section 8.7 C1).
    lent_scene_revision: Option<u64>,
    /// Browse's own scene, kept after a Finish until the finished package replaces
    /// the edit's geometry; a failed load puts it back (section 8.9, C1).
    finished_kept: Option<cdmw_render_wgpu::KeptScene>,
    /// The request that loads the finished package: only its failure puts
    /// Browse's scene back. Any other package request drops the kept scene.
    finished_kept_request: Option<u64>,
    /// Another viewport of the engine process (P4 V5): closing it closes its
    /// window, not the process.
    secondary: bool,
    /// The edit revision this preview shows instead of its package's mesh, while
    /// it follows an edit of the same file (P4 V5); cleared by a package load.
    followed_revision: Option<crate::engine::FollowedRevision>,
    egui_context: egui::Context,
    egui_state: Option<egui_winit::State>,
    pending_egui_textures: egui::TexturesDelta,
    last_localization: Value,
    lighting_preset: LightingPreset,
    lighting_depth: LightingDepthSettings,
    ground_visible: bool,
    ground_grid: bool,
    studio_look: StudioLookSettings,
    custom_hdri_path: Option<PathBuf>,
    custom_hdri_preview: Option<CustomHdriPreview>,
    custom_hdri_error: Option<String>,
    viewport_shading_hud: ViewportShadingHud,
}

/// The mode drawn: an icon capture is always textured, so a view mode chosen
/// for looking at a model (shared by every viewport) never reaches an icon.
fn drawn_view_mode(chosen: ViewMode, icon_capture: bool) -> ViewMode {
    if icon_capture {
        ViewMode::TexturedSolid
    } else {
        chosen
    }
}

/// What the Preview lends the edit state when Browse edits in place (P4 V3).
pub(crate) struct LentView {
    pub window: Arc<Window>,
    pub renderer: WindowRenderer,
    pub camera: OrbitCamera,
}

impl PreviewApplication {
    /// Open for the engine (P4 V3): its one stdin reader feeds the returned route.
    pub fn open_routed(
        manifest_path: &Path,
        parent_hwnd: u64,
        proxy: EventLoopProxy<()>,
    ) -> Result<(Self, PreviewRoute)> {
        let mut package = LoadedCdmwSessionPackage::load_preview(manifest_path)
            .context("failed to load the initial Preview package")?;
        let document = package.document().clone();
        let mesh = WorkingMesh::from_document_lod(&document, package.source_lod_index())
            .context("Preview document could not create its requested LOD")?;
        let snapshot = mesh.draw_snapshot();
        let geometry = PreviewGeometry::from_mesh(&mesh);
        let textures = package.take_textures();
        let layers = package.take_layers();
        let effect_textures = package.take_effect_textures();
        let presentations = package.take_material_presentations();
        let scene = package
            .manifest()
            .state
            .get("preview_scene")
            .cloned()
            .unwrap_or(Value::Null);
        let effect_surfaces = crate::preview_effect_spawn::EffectSurfaces::read(&scene, &|| false)
            .map_err(anyhow::Error::msg)?;
        let effect_meshes = crate::preview_effect_mesh::EffectMeshes::read(&scene, &|| false)
            .map_err(anyhow::Error::msg)?;
        let (bridge, route) = PreviewBridge::new(
            package.manifest().session_id.clone(),
            package.manifest().process_generation,
        );
        let loader = PreviewLoader::new(proxy.clone())?;
        let (capture_tx, capture_rx) = bounded(2);
        let mut camera = OrbitCamera::default();
        camera.frame_integrated_startup(&mesh);
        let mut application = Self {
            window: None,
            parent_hwnd,
            renderer: None,
            renderer_idle: PreviewRendererIdle::default(),
            device: EngineDevice::default(),
            bridge,
            package,
            document,
            mesh,
            geometry,
            snapshot,
            snapshot_scene_roles: None,
            textures,
            layers,
            texture_uploads: PreviewTextureUploads::default(),
            deferred_capture: None,
            effect_textures,
            effect_texture_indices: HashMap::new(),
            effect_data_texture_indices: HashMap::new(),
            effect_surfaces,
            effect_meshes,
            effect_mesh_indices: Vec::new(),
            presentations,
            camera,
            view_mode: ViewMode::TexturedSolid,
            state: PreviewState {
                scene,
                ..PreviewState::default()
            },
            visible: false,
            exit_requested: false,
            pointer: None,
            orbiting: false,
            modifiers: ModifiersState::empty(),
            left_camera_drag: false,
            panning: false,
            right_press: None,
            hovered_part: None,
            hovered_gizmo_handle: None,
            gizmo_drag: None,
            navigator_drag: None,
            hovered_navigator: (false, None),
            pending_gizmo_update: None,
            scene_revision: 1,
            effect_clock: EffectClock::new(),
            loader,
            capture_in_flight: false,
            wake_proxy: proxy,
            next_frame: None,
            render_failures: 0,
            gpu_recovery: cdmw_render_wgpu::GpuRecovery::default(),
            capture_tx,
            capture_rx,
            newest_package_generation: 0,
            newest_package_request_id: 0,
            package_waiting_for_interaction: false,
            lent: false,
            package_captures: None,
            captures_idle_since: None,
            lent_scene_revision: None,
            finished_kept: None,
            finished_kept_request: None,
            secondary: false,
            followed_revision: None,
            icon_capture: false,
            egui_context: egui::Context::default(),
            egui_state: None,
            pending_egui_textures: egui::TexturesDelta::default(),
            last_localization: Value::Null,
            lighting_preset: LightingPreset::StudioFixed,
            lighting_depth: LightingDepthSettings::default(),
            ground_visible: true,
            ground_grid: true,
            studio_look: StudioLookSettings::default(),
            custom_hdri_path: None,
            custom_hdri_preview: None,
            custom_hdri_error: None,
            viewport_shading_hud: ViewportShadingHud::default(),
        };
        application.refresh_visible_snapshot();
        application.apply_canonical_view(false);
        Ok((application, route))
    }

    fn viewport_rect(&self) -> Rect {
        let size = self
            .window
            .as_ref()
            .map(|window| window.inner_size())
            .unwrap_or(winit::dpi::PhysicalSize::new(1, 1));
        Rect::from_min_size(
            Pos2::ZERO,
            EguiVec2::new(size.width.max(1) as f32, size.height.max(1) as f32),
        )
    }

    /// What the view frames: the visible model, without the character that holds or wears it.
    fn current_world_bounds(&self) -> Option<(Vec3, Vec3)> {
        self.scene_view().framed_bounds()
    }

    fn apply_canonical_view(&mut self, emit: bool) {
        let initial = &self.state.scene["framing"]["initial_view"];
        let semantic = self.camera.set_semantic_view(
            vec3_value(initial.get("view_direction"), Vec3::ZERO),
            vec3_value(initial.get("screen_up_direction"), Vec3::ZERO),
        );
        if let Some((low, high)) = self.current_world_bounds() {
            if !semantic {
                self.camera
                    .frame_integrated_positions([low, high].into_iter());
            }
            self.camera
                .frame_explicit_bounds_in_viewport(low, high, self.viewport_rect());
        }
        if emit {
            self.emit_view_state("fit");
        }
    }

    /// A page gives the view its size after the model is framed, and a narrower one would cut
    /// a long sword. The whole model stays in the view until someone zooms or pans.
    fn keep_framed(&mut self) {
        if self.icon_capture || !self.camera.is_framed() {
            return;
        }
        if let Some((low, high)) = self.current_world_bounds() {
            self.camera
                .frame_explicit_bounds_in_viewport(low, high, self.viewport_rect());
        }
    }

    /// What an editor needs to show this resident model before its session
    /// exists (P4 V4): the package's root and manifest, the source LOD, the
    /// document and copies of the textures and layers already on the GPU.
    #[allow(clippy::type_complexity)]
    pub(crate) fn view_parts(
        &self,
    ) -> (
        PathBuf,
        crate::cdmw_session::SessionManifest,
        usize,
        MeshDocument,
        Vec<CdmwTextureResource>,
        Vec<cdmw_render_wgpu::MaterialLayerSet>,
    ) {
        (
            self.package.root().to_path_buf(),
            self.package.manifest().clone(),
            self.package.source_lod_index(),
            self.document.clone(),
            self.textures.clone(),
            self.layers.clone(),
        )
    }

    /// Why this view cannot be edited in place, if it cannot (P4 V3): the
    /// comparison layouts place the model with matrices of their own.
    pub(crate) fn edit_in_place_blocker(&self) -> Option<&'static str> {
        if self.window.is_none() {
            return Some("The Preview window does not exist yet.");
        }
        if self.renderer.is_none() {
            return Some("The Preview renderer is not ready.");
        }
        if self.snapshot_scene_roles.is_some()
            || self
                .state
                .presentation
                .get("comparison_mode")
                .and_then(Value::as_str)
                == Some("side_by_side")
        {
            return Some("Leave the comparison view before editing the mesh here.");
        }
        None
    }

    /// Hand the window, the renderer (with every texture it holds) and the view
    /// to the edit state. Nothing is dropped; `return_view` takes them back.
    /// A renderer for this preview's window: on the engine's device for another
    /// viewport (P4 V5), else on a device of its own.
    fn make_renderer(
        &self,
        window: Arc<Window>,
    ) -> std::result::Result<WindowRenderer, cdmw_render_wgpu::RenderError> {
        engine_renderer(&self.device, window)
    }

    /// Make this preview another viewport of the engine process, drawn on `gpu`;
    /// its lines name `viewport_id`.
    pub(crate) fn make_secondary(&mut self, viewport_id: String) {
        self.secondary = true;
        self.bridge.viewport_id = Some(viewport_id);
    }

    /// Drop the capture pool once it has had nothing to do for a while (8.8 cause 2).
    fn drop_idle_capture_pool(&mut self, now: Instant) {
        let idle = self
            .package_captures
            .as_ref()
            .is_some_and(|pool| pool.idle());
        if self.package_captures.is_none() || !idle {
            self.captures_idle_since = None;
            return;
        }
        if capture_pool_due(idle, self.captures_idle_since, now) {
            self.package_captures = None;
            self.captures_idle_since = None;
        } else {
            self.captures_idle_since.get_or_insert(now);
        }
    }

    pub(crate) fn viewport_id(&self) -> Option<&str> {
        self.bridge.viewport_id.as_deref()
    }

    pub(crate) fn window_id(&self) -> Option<WindowId> {
        self.window.as_ref().map(|window| window.id())
    }

    /// Whether this preview can follow an edit of `source_path` read-only (P4 V5).
    /// Not while lent: then it is the edit's own view. It follows the whole mesh
    /// when it shows that file alone with as many parts; otherwise, for an edit of
    /// one file, the parts its package names as that file's (P5).
    pub(crate) fn can_follow(&self, source_path: &str, parts: usize, one_file: bool) -> bool {
        !self.lent
            && self.renderer.is_some()
            && (self.follows_whole(source_path, parts)
                || (one_file && !self.follow_map(source_path).is_empty()))
    }

    fn own_part_count(&self) -> usize {
        self.document
            .lods
            .get(self.package.source_lod_index())
            .map_or(0, |lod| lod.submeshes.len())
    }

    fn follows_whole(&self, source_path: &str, parts: usize) -> bool {
        crate::engine::same_source(
            self.package
                .manifest()
                .source
                .get("path")
                .and_then(Value::as_str)
                .unwrap_or_default(),
            source_path,
        ) && self.own_part_count() == parts
    }

    /// (index in `source_path`, index here) for each part this package shows of that file.
    pub(crate) fn follow_map(&self, source_path: &str) -> Vec<(u32, usize)> {
        follow_map(&self.package.manifest().batches, source_path)
    }

    /// This preview's own document with the edited file's parts drawn as the edit has
    /// them: a part the edit removed is left empty, and one it added is shown after
    /// the package's own. Materials, camera and the other files' parts stay as they are.
    fn followed_mesh(
        &self,
        edit: &WorkingMesh,
        source_path: &str,
    ) -> std::result::Result<WorkingMesh, String> {
        let lod = self.package.source_lod_index();
        let document = followed_document(&self.document, lod, &self.follow_map(source_path), edit)?;
        WorkingMesh::from_document_lod(&document, lod).map_err(|error| error.to_string())
    }

    /// Show the edit's mesh, read-only, unless this revision is already shown.
    pub(crate) fn follow(
        &mut self,
        revision: crate::engine::FollowedRevision,
        mesh: &WorkingMesh,
        source_path: &str,
        one_file: bool,
    ) {
        if self.followed_revision == Some(revision) {
            return;
        }
        let parts = mesh.submesh_indices().len();
        let followed = if self.follows_whole(source_path, parts) || !one_file {
            mesh.clone()
        } else {
            match self.followed_mesh(mesh, source_path) {
                Ok(followed) => followed,
                Err(error) => {
                    tracing::warn!("preview could not follow the edit's parts: {error}");
                    return;
                }
            }
        };
        if self.followed_revision.is_none() {
            self.bridge.send(json!({"event": "edit_followed"}));
        }
        self.followed_revision = Some(revision);
        self.mesh = followed;
        self.mesh.selection = Selection::default();
        self.geometry = PreviewGeometry::from_mesh(&self.mesh);
        self.scene_revision = self.scene_revision.saturating_add(1);
        self.refresh_visible_snapshot();
        if self.visible
            && let Some(window) = &self.window
        {
            window.request_redraw();
        }
    }

    /// The followed edit left without a Finish: show this preview's own mesh
    /// again (section 8.7 B8). After a Finish the finished package replaces it.
    pub(crate) fn stop_following(&mut self, source_path: &str) {
        if !crate::engine::restores_on_leave(
            self.followed_revision.is_some(),
            self.package
                .manifest()
                .source
                .get("path")
                .and_then(Value::as_str)
                .unwrap_or_default(),
            source_path,
            false,
        ) {
            return;
        }
        self.followed_revision = None;
        if let Err(error) = self.rebuild_working_mesh() {
            tracing::warn!("preview could not show its own mesh again: {error}");
            return;
        }
        if self.visible
            && let Some(window) = &self.window
        {
            window.request_redraw();
        }
    }

    /// A viewport asked to close (or failed to open): the engine drops it.
    pub(crate) fn wants_close(&self) -> bool {
        self.exit_requested
    }

    /// Exit the process, unless this is another viewport of the engine (which
    /// only closes; the engine drops it).
    fn exit_loop(&self, event_loop: &ActiveEventLoop) {
        if !self.secondary {
            event_loop.exit();
        }
    }

    pub(crate) fn resume(&mut self, event_loop: &ActiveEventLoop) {
        ApplicationHandler::resumed(self, event_loop);
    }

    pub(crate) fn route_window_event(
        &mut self,
        event_loop: &ActiveEventLoop,
        window_id: WindowId,
        event: WindowEvent,
    ) {
        ApplicationHandler::window_event(self, event_loop, window_id, event);
    }

    pub(crate) fn wait(&mut self, event_loop: &ActiveEventLoop) {
        ApplicationHandler::about_to_wait(self, event_loop);
    }

    /// Draw on the engine process's one device (section 8.8 cause 2).
    pub(crate) fn use_engine_device(&mut self, device: EngineDevice) {
        self.device = device;
    }

    /// This process's device, for another window or an off-screen capture (P4 V5).
    pub(crate) fn shared_gpu(&self) -> Option<cdmw_render_wgpu::SharedGpu> {
        self.device.get().filter(|gpu| !gpu.faulted()).or_else(|| {
            self.renderer
                .as_ref()
                .map(WindowRenderer::shared_gpu)
                .filter(|gpu| !gpu.faulted())
        })
    }

    fn reset_egui_hud(&mut self) {
        self.viewport_shading_hud.clear_textures();
        self.viewport_shading_hud.popover_open = false;
        self.hovered_navigator = (false, None);
        self.pending_egui_textures.clear();
        self.egui_state = None;
        self.egui_context = egui::Context::default();
    }

    fn ensure_egui_hud(&mut self, window: &Window) {
        if self.egui_state.is_none() {
            self.egui_state = Some(egui_winit::State::new(
                self.egui_context.clone(),
                egui::ViewportId::ROOT,
                window,
                Some(window.scale_factor() as f32),
                window.theme(),
                None,
            ));
            self.sync_egui_theme_and_localization();
        }
    }

    fn sync_egui_theme_and_localization(&self) {
        if !self.state.theme.is_null() {
            crate::cdmw_ui::apply_host_theme_to_context(&self.egui_context, &self.state.theme);
        }
        if !self.last_localization.is_null() {
            crate::localization::configure(&self.egui_context, &self.last_localization);
        }
    }

    fn reupload_custom_hdri(&mut self) {
        let Some(path) = self.custom_hdri_path.clone() else {
            return;
        };
        if let Some(renderer) = &mut self.renderer {
            match renderer.load_custom_hdri_from_path(&path) {
                Ok(preview) => {
                    self.custom_hdri_preview = Some(preview);
                    self.custom_hdri_error = None;
                }
                Err(error) => {
                    self.custom_hdri_error = Some(error.to_string());
                }
            }
        }
    }

    fn browse_custom_hdri(&mut self) {
        let _language = crate::localization::enter(&self.egui_context);
        let mut dialog = rfd::FileDialog::new()
            .set_title(crate::localization::tr(
                "Choose a Radiance HDRI (.hdr) file",
            ))
            .add_filter(crate::localization::tr("Radiance HDR"), &["hdr"]);
        if let Some(window) = self.window.as_deref() {
            dialog = dialog.set_parent(window);
        }
        if let Some(path) = dialog.pick_file() {
            self.load_custom_hdri_path(&path);
        }
    }

    fn load_custom_hdri_path(&mut self, path: &Path) {
        if let Some(renderer) = &mut self.renderer {
            match renderer.load_custom_hdri_from_path(path) {
                Ok(preview) => {
                    self.custom_hdri_path = Some(path.to_path_buf());
                    self.custom_hdri_preview = Some(preview);
                    self.custom_hdri_error = None;
                    self.lighting_preset = LightingPreset::StudioFixed;
                    self.studio_look.environment = EnvironmentPreset::Custom;
                }
                Err(error) => {
                    self.custom_hdri_error = Some(error.to_string());
                }
            }
        } else {
            self.custom_hdri_path = Some(path.to_path_buf());
            self.custom_hdri_error = None;
            self.lighting_preset = LightingPreset::StudioFixed;
            self.studio_look.environment = EnvironmentPreset::Custom;
        }
        self.sync_hud_presentation_state(false);
    }

    fn clear_custom_hdri(&mut self) {
        self.custom_hdri_path = None;
        self.custom_hdri_preview = None;
        self.custom_hdri_error = None;
        if let Some(renderer) = &mut self.renderer {
            renderer.clear_custom_hdri();
        }
        if self.studio_look.environment == EnvironmentPreset::Custom {
            self.studio_look.environment = EnvironmentPreset::Studio;
        }
        self.sync_hud_presentation_state(false);
    }

    fn sync_hud_presentation_state(&mut self, view_mode_changed: bool) {
        if !self.state.presentation.is_object() {
            self.state.presentation = json!({});
        }
        let presentation = self.state.presentation.as_object_mut().expect("object");
        let display_val = presentation.entry("display").or_insert_with(|| json!({}));
        if !display_val.is_object() {
            *display_val = json!({});
        }
        let display = display_val.as_object_mut().expect("object");
        if view_mode_changed {
            display.insert(
                "mode".to_owned(),
                json!(if self.view_mode == ViewMode::Wireframe {
                    "wire"
                } else {
                    "textured"
                }),
            );
            display.insert(
                "view_mode".to_owned(),
                json!(crate::view_modes::shared_id(self.view_mode, false)),
            );
        }
        display.insert(
            "lighting_preset".to_owned(),
            json!(self.lighting_preset.id()),
        );
        display.insert("ground_visible".to_owned(), json!(self.ground_visible));
        display.insert("ground_grid_visible".to_owned(), json!(self.ground_grid));
        display.insert(
            "studio_look".to_owned(),
            json!({
                "environment": self.studio_look.environment.id(),
                "wetness": self.studio_look.wetness,
                "exposure": self.studio_look.exposure,
                "light_rotation": self.studio_look.env_rotation_degrees,
                "world_opacity": self.studio_look.world_opacity,
                "world_blur": self.studio_look.world_blur,
                "custom_hdri_path": self
                    .custom_hdri_path
                    .as_deref()
                    .map(|path| path.to_string_lossy().into_owned())
                    .unwrap_or_default(),
            }),
        );
        let quality_val = display.entry("quality").or_insert_with(|| json!({}));
        if !quality_val.is_object() {
            *quality_val = json!({});
        }
        let quality = quality_val.as_object_mut().expect("object");
        quality.insert(
            "preview_shadows".to_owned(),
            json!(self.lighting_depth.shadows),
        );
        quality.insert(
            "preview_ambient_occlusion".to_owned(),
            json!(self.lighting_depth.ambient_occlusion),
        );
        if let Some(renderer) = &mut self.renderer {
            renderer.set_view_mode(drawn_view_mode(self.view_mode, self.icon_capture));
            renderer.set_lighting_preset(self.lighting_preset);
            renderer.set_studio_look_settings(self.studio_look);
            renderer.set_lighting_depth_settings(self.lighting_depth);
            renderer.set_ground(self.ground_visible && !self.icon_capture, self.ground_grid);
        }
    }

    pub(crate) fn lend_view(&mut self) -> Result<LentView, String> {
        if let Some(reason) = self.edit_in_place_blocker() {
            return Err(reason.to_owned());
        }
        let window = self.window.clone().expect("checked above");
        let mut renderer = self.renderer.take().expect("checked above");
        renderer.reset_egui_renderer();
        self.reset_egui_hud();
        self.lent = true;
        self.lent_scene_revision = Some(self.scene_revision);
        self.next_frame = None;
        self.texture_uploads.pending = false;
        self.renderer_idle.resume();
        self.fail_deferred_capture("The viewport is editing the mesh.");
        Ok(LentView {
            window,
            renderer,
            camera: self.camera.clone(),
        })
    }

    /// Take the view back after the edit. The resident scene is uploaded again;
    /// its textures are still in the renderer's cache, so none is uploaded twice.
    /// `camera` keeps the angle the user ended the edit with.
    /// `kept`: Browse's scene as it was set aside when the edit drew its own; it
    /// comes back without an upload when Browse's package did not change meanwhile
    /// (section 8.7 C1). `finished`: the edit was finished; its scene stays drawn
    /// until the finished package replaces it, whatever its parts (8.8 R10).
    pub(crate) fn return_view(
        &mut self,
        renderer: Option<WindowRenderer>,
        camera: Option<OrbitCamera>,
        kept: Option<cdmw_render_wgpu::KeptScene>,
        finished: bool,
    ) {
        self.lent = false;
        self.reset_egui_hud();
        if let Some(camera) = camera {
            self.camera.keep_orbit_of(&camera);
        }
        let Some(mut renderer) = renderer else {
            // The edit lost the device: recover as after any GPU fault.
            self.recover_gpu("The renderer was lost while editing.".to_owned());
            return;
        };
        if let Err(error) = renderer.clear_editor_overlays() {
            self.renderer = Some(renderer);
            self.recover_gpu(error.to_string());
            return;
        }
        if finished {
            // The edit's geometry stays drawn until the finished package arrives;
            // Browse's own scene waits beside it in case that load fails.
            self.finished_kept =
                kept.filter(|_| self.lent_scene_revision == Some(self.scene_revision));
            self.finished_kept_request = None;
            self.lent_scene_revision = None;
            self.renderer = Some(renderer);
            self.reupload_custom_hdri();
            self.apply_presentation(false);
            self.render_failures = 0;
            if self.visible
                && let Some(window) = &self.window
            {
                window.request_redraw();
            }
            return;
        }
        let unchanged = self.lent_scene_revision == Some(self.scene_revision);
        let rebuilt = match kept {
            Some(kept) if unchanged => {
                self.renderer = Some(renderer);
                self.restore_kept_scene(kept)
            }
            _ => {
                self.renderer = Some(renderer);
                self.configure_renderer()
                    .and_then(|()| self.apply_material_parameters())
            }
        };
        self.lent_scene_revision = None;
        if let Err(error) = rebuilt {
            self.recover_gpu(error);
            return;
        }
        self.reupload_custom_hdri();
        self.render_failures = 0;
        self.apply_presentation(false);
        self.apply_overlays();
        if self.visible
            && let Some(window) = &self.window
        {
            window.request_redraw();
        }
    }

    /// Draw Browse's own scene again from what was set aside, with its transform and
    /// its material parameters: one changed during the edit is not left stale (C1).
    fn restore_kept_scene(&mut self, kept: cdmw_render_wgpu::KeptScene) -> Result<(), String> {
        let transform = if self.snapshot_scene_roles.is_some() {
            role_model_matrix(&self.state.scene, "editable")
        } else {
            Mat4::IDENTITY
        };
        let Some(renderer) = self.renderer.as_mut() else {
            return Err("The renderer was lost while editing.".to_owned());
        };
        renderer.restore_scene(kept);
        renderer
            .set_scene_transform(transform)
            .map_err(|error| error.to_string())?;
        self.apply_material_parameters()
    }

    fn restore_renderer(&mut self) -> Result<(), String> {
        if self.lent {
            return Ok(()); // the edit state owns the renderer until it returns it
        }
        self.gpu_recovery.cancel_pending();
        self.reset_egui_hud();
        let window = self.window.clone().ok_or("Preview window is unavailable")?;
        self.renderer = Some(
            self.make_renderer(window)
                .map_err(|error| error.to_string())?,
        );
        if let Err(error) = self
            .configure_renderer()
            .and_then(|()| self.apply_material_parameters())
            .and_then(|()| {
                self.renderer
                    .as_ref()
                    .expect("renderer was created")
                    .check_health()
                    .map_err(|error| error.to_string())
            })
        {
            self.renderer = None;
            return Err(error);
        }
        self.reupload_custom_hdri();
        self.render_failures = 0;
        // Orbit/pan gestures update the live camera, independently of the
        // last host presentation message. Rebuilding GPU state must keep it.
        self.apply_presentation(false);
        Ok(())
    }

    fn renderer_failed(&mut self, reason: String) {
        self.gpu_recovery.cancel_pending();
        self.renderer = None;
        self.reset_egui_hud();
        self.next_frame = None;
        self.render_failures = 6;
        self.texture_uploads.pending = false;
        self.fail_deferred_capture(&reason);
        self.bridge
            .send(json!({"event":"renderer_failed","error":reason}));
    }

    fn recover_gpu(&mut self, reason: String) {
        // CPU geometry, materials, camera and placement remain authoritative.
        // Drop the failed device before attempting any new GPU allocation.
        self.renderer = None;
        self.reset_egui_hud();
        self.texture_uploads.pending = false;
        self.fail_deferred_capture(&reason);
        self.next_frame = None;
        self.render_failures = 6;
        if !self.gpu_recovery.schedule(Instant::now()) {
            self.renderer_failed(reason);
        }
    }

    fn configure_renderer(&mut self) -> Result<(), String> {
        let Some(renderer) = &mut self.renderer else {
            return Ok(());
        };
        let effect_mesh_indices = renderer
            .replace_preview_scene(|renderer| {
                renderer.begin_texture_uploads();
                renderer.reset_texture();
                renderer.reset_effect_textures();
                let effect_mesh_indices = self
                    .effect_meshes
                    .0
                    .iter()
                    .map(|asset| {
                        asset
                            .as_ref()
                            .map(|asset| renderer.add_effect_mesh(asset))
                            .transpose()
                    })
                    .collect::<Result<Vec<_>, _>>()?;
                for presentation in &self.presentations {
                    let ownership =
                        presentation_ownership(presentation, self.package.document().lods.len());
                    renderer.add_material_factors(
                        cdmw_material_preview_factors(presentation),
                        &ownership,
                    )?;
                }
                renderer.set_material_lod(self.package.source_lod_index())?;
                if let Some(roles) = self.snapshot_scene_roles.as_deref() {
                    renderer.set_snapshot_with_scene_roles(&self.snapshot, roles)?;
                    renderer
                        .set_scene_transform(role_model_matrix(&self.state.scene, "editable"))?;
                } else {
                    renderer.set_snapshot(&self.snapshot)?;
                    renderer.set_scene_transform(Mat4::IDENTITY)?;
                }
                Ok(effect_mesh_indices)
            })
            .map_err(|error| error.to_string())?;
        self.effect_texture_indices.clear();
        self.effect_data_texture_indices.clear();
        self.effect_mesh_indices = effect_mesh_indices;
        self.texture_uploads = PreviewTextureUploads {
            pending: true,
            started: Some(Instant::now()),
            ..Default::default()
        };
        self.next_frame = Some(Instant::now() + Duration::from_millis(4));
        Ok(())
    }

    fn advance_texture_uploads(&mut self) -> Result<(), String> {
        let Some(renderer) = &mut self.renderer else {
            return Ok(());
        };
        let progress = &mut self.texture_uploads;
        if !progress.pending {
            return Ok(());
        }
        let interacting = self.orbiting
            || self.panning
            || self.left_camera_drag
            || self.gizmo_drag.is_some()
            || self.navigator_drag.is_some();
        let initial_budget = if interacting {
            8 * 1024 * 1024
        } else {
            24 * 1024 * 1024
        };
        let time_budget = if interacting {
            Duration::from_millis(2)
        } else {
            Duration::from_millis(6)
        };
        let started = Instant::now();
        let mut budget = initial_budget;
        let mut bound_any = false;
        let result = (|| -> Result<(), cdmw_render_wgpu::RenderError> {
            while budget > 0 && started.elapsed() < time_budget {
                if let Some(texture) = self.textures.get(progress.base) {
                    let (complete, used) = renderer.stage_verified_dds_texture(
                        &texture.bytes,
                        texture.role,
                        &texture.metadata.source_sha256,
                        budget,
                    )?;
                    budget -= used;
                    if !complete {
                        break;
                    }
                    renderer.add_verified_dds_texture(
                        &texture.bytes,
                        texture.role,
                        &texture.material_indices_by_lod,
                        &texture.metadata.source_sha256,
                    )?;
                    bound_any = true;
                    progress.base += 1;
                } else if let Some(layers) = self.layers.get(progress.layer) {
                    if progress.layer_texture < layers.textures.len() {
                        if let Some(texture) = &layers.textures[progress.layer_texture] {
                            let (complete, used) = renderer.stage_verified_dds_texture(
                                &texture.bytes,
                                texture.role,
                                &texture.source_sha256,
                                budget,
                            )?;
                            budget -= used;
                            if !complete {
                                break;
                            }
                        }
                        progress.layer_texture += 1;
                    } else {
                        renderer.add_material_layers(layers)?;
                        bound_any = true;
                        progress.layer += 1;
                        progress.layer_texture = 0;
                    }
                } else if let Some(texture) = self.effect_textures.get(progress.effect) {
                    let hash = &texture._metadata.source_sha256;
                    let (complete, used) = renderer.stage_verified_dds_texture(
                        &texture.bytes,
                        cdmw_texture::TextureRole::BaseColor,
                        hash,
                        budget,
                    )?;
                    budget -= used;
                    if !complete {
                        break;
                    }
                    let index = renderer.add_verified_effect_dds_texture(&texture.bytes, hash)?;
                    self.effect_texture_indices
                        .insert(texture.archive_path.clone(), index);
                    let lowered_path = texture.archive_path.to_ascii_lowercase();
                    if (lowered_path.contains("_op.")
                        || lowered_path.contains("_depth_grayscale")
                        || lowered_path.contains("_temp_grayscale")
                        || lowered_path.contains("noise")
                        || lowered_path.contains("distort"))
                        && let Ok(data_idx) =
                            renderer.add_verified_effect_data_dds_texture(&texture.bytes, hash)
                    {
                        self.effect_data_texture_indices
                            .insert(texture.archive_path.clone(), data_idx);
                    }
                    bound_any = true;
                    progress.effect += 1;
                } else {
                    renderer.finish_texture_uploads();
                    progress.pending = false;
                    break;
                }
            }
            if bound_any || !progress.pending {
                renderer.set_material_lod(self.package.source_lod_index())?;
            }
            Ok(())
        })();
        let used = initial_budget - budget;
        progress.bytes += used;
        progress.maximum_slice_bytes = progress.maximum_slice_bytes.max(used);
        progress.maximum_slice_ms = progress
            .maximum_slice_ms
            .max(started.elapsed().as_secs_f64() * 1000.0);
        if result.is_ok() && !progress.pending {
            self.bridge.send(json!({"event":"texture_upload_report",
                "generation":self.newest_package_generation,
                "texture_uploads":renderer.texture_upload_count(),
                "uploaded_bytes":progress.bytes,
                "maximum_slice_bytes":progress.maximum_slice_bytes,
                "maximum_slice_ms":progress.maximum_slice_ms,
                "elapsed_ms":progress.started.map(|start|start.elapsed().as_secs_f64()*1000.0),
            }));
        }
        // The last completed binding also needs one final redraw.
        let next_delay = if interacting || !progress.pending {
            Duration::from_millis(16)
        } else {
            Duration::from_millis(4)
        };
        self.next_frame = Some(Instant::now() + next_delay);
        result.map_err(|error| error.to_string())
    }

    fn start_package_load(
        &mut self,
        request_id: u64,
        generation: u64,
        path: PathBuf,
        reset_view: bool,
    ) {
        if generation < self.newest_package_generation {
            return;
        }
        if reset_view {
            self.cancel_gesture();
        }
        self.newest_package_generation = generation;
        self.newest_package_request_id = request_id;
        self.package_waiting_for_interaction = false;
        if self.finished_kept.is_some() {
            if self.finished_kept_request.is_none() {
                // The first load after a Finish is the finished package's.
                self.finished_kept_request = Some(request_id);
            } else {
                // Browse moved on: a later failure is not the finished package's.
                self.finished_kept = None;
                self.finished_kept_request = None;
            }
        }
        self.loader.request(LoadRequest {
            request_id,
            generation,
            path,
            reset_view,
            revision: self.scene_revision.saturating_add(1),
            presentation: crate::preview_geometry::snapshot_presentation(&self.state.presentation),
        });
    }

    fn poll_package_loads(&mut self) -> bool {
        // Texture promotion must not cancel a live gesture or upload its new
        // GPU resources between pointer samples. The loader keeps one ready
        // result and replaces it when a newer selection arrives.
        if self.gizmo_drag.is_some()
            || self.orbiting
            || self.panning
            || self.navigator_drag.is_some()
        {
            if !self.package_waiting_for_interaction && !self.loader.results.is_empty() {
                self.package_waiting_for_interaction = true;
                self.bridge.send(json!({
                    "event": "package_load_progress", "phase": "waiting_for_interaction",
                    "request_id": self.newest_package_request_id,
                    "generation": self.newest_package_generation,
                }));
            }
            return false;
        }
        if self.package_waiting_for_interaction {
            self.package_waiting_for_interaction = false;
            self.bridge.send(json!({
                "event": "package_load_progress", "phase": "preparing",
                "request_id": self.newest_package_request_id,
                "generation": self.newest_package_generation,
            }));
        }
        let mut changed = false;
        while let Ok(result) = self.loader.results.try_recv() {
            let request = result.request;
            if request.generation != self.newest_package_generation {
                continue;
            }
            let applied = (|| -> Result<(), String> {
                let mut loaded = result.result?;
                self.cancel_gesture();
                let old_document = std::mem::replace(&mut self.document, loaded.document);
                let old_mesh = std::mem::replace(&mut self.mesh, loaded.mesh);
                let old_geometry = std::mem::replace(&mut self.geometry, loaded.geometry);
                let old_effect_surfaces =
                    std::mem::replace(&mut self.effect_surfaces, loaded.effect_surfaces);
                let old_effect_meshes =
                    std::mem::replace(&mut self.effect_meshes, loaded.effect_meshes);
                let old_snapshot = std::mem::replace(&mut self.snapshot, loaded.snapshot);
                let old_roles = std::mem::replace(&mut self.snapshot_scene_roles, loaded.roles);
                let old_textures =
                    std::mem::replace(&mut self.textures, loaded.package.take_textures());
                let old_layers = std::mem::replace(&mut self.layers, loaded.package.take_layers());
                let old_effects = std::mem::replace(
                    &mut self.effect_textures,
                    loaded.package.take_effect_textures(),
                );
                let old_presentations = std::mem::replace(
                    &mut self.presentations,
                    loaded.package.take_material_presentations(),
                );
                let old_scene = std::mem::replace(
                    &mut self.state.scene,
                    loaded
                        .package
                        .manifest()
                        .state
                        .get("preview_scene")
                        .cloned()
                        .unwrap_or(Value::Null),
                );
                let old_package = std::mem::replace(&mut self.package, loaded.package);
                // A new package shows its own mesh until an edit of it is followed again.
                self.followed_revision = None;
                let retained_placement =
                    retain_live_placement(&old_scene, &mut self.state.scene, request.reset_view);
                let turned = crate::preview_geometry::upright_turn(&old_scene)
                    .angle_between(self.placement_turn())
                    > 1.0e-3;
                let old_revision = self.scene_revision;
                self.scene_revision = self.scene_revision.saturating_add(1);
                // Prepare visible CPU data without touching the resident GPU scene.
                let renderer = self.renderer.take();
                if request.presentation
                    != crate::preview_geometry::snapshot_presentation(&self.state.presentation)
                    || (retained_placement && self.snapshot_scene_roles.is_none())
                {
                    self.refresh_visible_snapshot();
                }
                self.renderer = renderer;
                if let Err(error) = self.configure_renderer() {
                    self.document = old_document;
                    self.mesh = old_mesh;
                    self.geometry = old_geometry;
                    self.effect_surfaces = old_effect_surfaces;
                    self.effect_meshes = old_effect_meshes;
                    self.snapshot = old_snapshot;
                    self.snapshot_scene_roles = old_roles;
                    self.textures = old_textures;
                    self.layers = old_layers;
                    self.effect_textures = old_effects;
                    self.presentations = old_presentations;
                    self.state.scene = old_scene;
                    self.package = old_package;
                    self.scene_revision = old_revision;
                    return Err(error);
                }
                self.effect_clock.reset();
                self.state.material_parameters = Value::Null;
                let reset_view = request.reset_view || turned;
                if reset_view && let Some(presentation) = self.state.presentation.as_object_mut() {
                    presentation.remove("camera");
                }
                self.apply_presentation(false);
                if reset_view {
                    self.apply_canonical_view(true);
                } else if !self.icon_capture
                    && let Some((low, high)) = self.current_world_bounds()
                {
                    let view = self.viewport_rect();
                    self.camera.step_back_for(low, high, view);
                }
                Ok(())
            })();
            match applied {
                Ok(()) => {
                    self.finished_kept = None;
                    self.finished_kept_request = None;
                    self.bridge.send(
                        json!({"event":"package_load_applied","request_id":request.request_id,
                        "generation":request.generation,"package_path":request.path,
                        "material_signature":self.package.manifest().source.get("sha256")}),
                    );
                    changed = true;
                }
                Err(error) => {
                    // After a Finish the view still draws the edit's geometry under the
                    // old file's name: put Browse's own scene back, and say so (C1).
                    let kept = if self.finished_kept_request == Some(request.request_id) {
                        self.finished_kept_request = None;
                        self.finished_kept.take()
                    } else {
                        None
                    };
                    let restored = match kept {
                        Some(kept) => match self.restore_kept_scene(kept) {
                            Ok(()) => {
                                self.apply_presentation(false);
                                self.apply_overlays();
                                changed = true;
                                true
                            }
                            Err(restore_error) => {
                                self.recover_gpu(restore_error);
                                false
                            }
                        },
                        None => false,
                    };
                    self.bridge.send(
                        json!({"event":"package_load_failed","request_id":request.request_id,
                        "generation":request.generation,"package_path":request.path,"error":error,
                        "restored_previous_scene":restored}),
                    );
                }
            }
        }
        changed
    }

    /// `package_capture_request {request_id, manifest, output, report, size}`:
    /// render another package off screen on this device (P4 V5).
    fn start_package_capture(&mut self, value: &Value) {
        let refuse = |bridge: &PreviewBridge, message: String| {
            bridge.send(json!({
                "event": "package_capture_result",
                "request_id": value.get("request_id").cloned().unwrap_or(Value::Null),
                "status": "error",
                "message": message,
            }));
        };
        let job = match crate::package_capture::parse_package_capture(value) {
            Ok(job) => job,
            Err(message) => return refuse(&self.bridge, message),
        };
        if self.package_captures.is_none() {
            let Some(gpu) = self.shared_gpu() else {
                return refuse(&self.bridge, "the renderer is not ready".to_owned());
            };
            let outbound = self.bridge.outbound.clone();
            let session_id = self.bridge.session_id.clone();
            let generation = self.bridge.process_generation;
            let viewport_id = self.bridge.viewport_id.clone();
            let send = move |mut line: Value| {
                if let Some(object) = line.as_object_mut() {
                    object.insert("protocol".to_owned(), json!(PREVIEW_PROTOCOL));
                    object.insert("session_id".to_owned(), json!(session_id));
                    object.insert("process_generation".to_owned(), json!(generation));
                    if let Some(viewport_id) = &viewport_id {
                        object.insert("viewport_id".to_owned(), json!(viewport_id));
                    }
                }
                let _ = outbound.try_send(line);
            };
            match crate::package_capture::PackageCaptures::start(gpu, send) {
                Ok(captures) => self.package_captures = Some(captures),
                Err(message) => return refuse(&self.bridge, message),
            }
        }
        if let Some(captures) = &self.package_captures
            && let Err(message) = captures.submit(job)
        {
            refuse(&self.bridge, message);
        }
    }

    fn start_capture(&mut self, value: &Value) {
        // A texture-delayed capture retains the requested icon background even
        // if its host restores ordinary display options while it is waiting.
        let mut capture_request = value.clone();
        if let Some(fields) = capture_request.as_object_mut() {
            fields.entry("transparent_background").or_insert_with(|| {
                json!(
                    self.state.presentation["display"]["icon_capture_mode"]
                        .as_bool()
                        .unwrap_or(false)
                )
            });
        }
        let value = &capture_request;
        if self.texture_uploads.pending
            && !self.capture_in_flight
            && self.deferred_capture.is_none()
        {
            self.deferred_capture = Some((self.scene_revision, value.clone()));
            return;
        }
        let request_id = value.get("request_id").and_then(Value::as_u64).unwrap_or(0);
        let Some(output_path) = value
            .get("output_path")
            .and_then(Value::as_str)
            .filter(|value| !value.trim().is_empty())
            .map(PathBuf::from)
        else {
            self.bridge.send(json!({
                "event": "capture_result",
                "request_id": request_id,
                "status": "error",
                "message": "capture output path is missing",
            }));
            return;
        };
        let width = value
            .get("width")
            .and_then(Value::as_u64)
            .and_then(|value| u32::try_from(value).ok())
            .unwrap_or(512)
            .clamp(64, 2_048);
        let height = value
            .get("height")
            .and_then(Value::as_u64)
            .and_then(|value| u32::try_from(value).ok())
            .unwrap_or(512)
            .clamp(64, 2_048);
        let yaw_degrees = value.get("yaw_degrees").and_then(Value::as_f64);
        let pitch_degrees = value.get("pitch_degrees").and_then(Value::as_f64);
        let result = (|| -> Result<_> {
            if self.capture_in_flight || self.deferred_capture.is_some() {
                anyhow::bail!("A preview capture is already in progress");
            }
            let saved_camera = self.camera.clone();
            match yaw_degrees.zip(pitch_degrees) {
                Some((yaw, pitch))
                    if yaw.is_finite() && pitch.is_finite() && pitch.abs() <= 89.0 =>
                {
                    self.camera.set_orbit_state_with_roll(
                        (yaw as f32).to_radians(),
                        (pitch as f32).to_radians(),
                        self.camera.roll(),
                        None,
                        None,
                    );
                }
                None if yaw_degrees.is_none() && pitch_degrees.is_none() => {}
                _ => anyhow::bail!(
                    "capture yaw and pitch must both be finite and pitch must be within -89..89 degrees"
                ),
            }
            let time = self.effect_time();
            self.refresh_scene_overlays_for_capture(time, true);
            let rectangle =
                Rect::from_min_size(Pos2::ZERO, EguiVec2::new(width as f32, height as f32));
            let matrix = self.camera.view_projection(rectangle);
            let right = self.camera.right();
            let up = self.camera.up();
            let capture = self
                .renderer
                .as_mut()
                .ok_or_else(|| anyhow::anyhow!("Preview renderer is unavailable"))
                .and_then(|renderer| {
                    let isolated = value
                        .get("material_index")
                        .and_then(Value::as_u64)
                        .and_then(|v| u32::try_from(v).ok());
                    renderer.set_view_mode(if isolated.is_some() {
                        ViewMode::TexturedSolid
                    } else {
                        drawn_view_mode(self.view_mode, self.icon_capture)
                    });
                    renderer.set_camera_with_basis(matrix, right, up);
                    renderer
                        .capture_frame_with_background(
                            width,
                            height,
                            isolated,
                            value["transparent_background"].as_bool().unwrap_or(false),
                        )
                        .map_err(|e| anyhow::anyhow!(e.to_string()))
                });
            self.camera = saved_camera;
            self.refresh_scene_overlays(time);
            let matrix = self.camera.view_projection(self.viewport_rect());
            if let Some(renderer) = &mut self.renderer {
                renderer.set_view_mode(drawn_view_mode(self.view_mode, self.icon_capture));
                renderer.set_camera_with_basis(matrix, self.camera.right(), self.camera.up());
            }
            capture
        })();
        let capture = match result {
            Ok(capture) => capture,
            Err(error) => {
                self.bridge.send(json!({"event":"capture_result","request_id":request_id,"status":"error","message":error.to_string()}));
                return;
            }
        };
        let sender = self.capture_tx.clone();
        let proxy = self.wake_proxy.clone();
        let worker = thread::Builder::new()
            .name("cdmw-preview-capture".into())
            .spawn(move || {
                let result = (|| -> Result<()> {
                    if let Some(parent) = output_path.parent() {
                        fs::create_dir_all(parent)?;
                    }
                    capture
                        .write(&output_path)
                        .map_err(|e| anyhow::anyhow!(e.to_string()))
                })()
                .map_err(|e| e.to_string());
                let _ = sender.send(CaptureResult {
                    request_id,
                    output_path,
                    result,
                });
                let _ = proxy.send_event(());
            });
        match worker {
            Ok(_)=>self.capture_in_flight=true,
            Err(error)=>self.bridge.send(json!({"event":"capture_result","request_id":request_id,"status":"error","message":error.to_string()})),
        }
    }

    fn fail_deferred_capture(&mut self, reason: &str) {
        if let Some((_, value)) = self.deferred_capture.take() {
            self.bridge.send(
                json!({"event":"capture_result", "request_id":value.get("request_id"),
                "status":"error", "message":reason}),
            );
        }
    }

    fn poll_captures(&mut self) {
        if !self.texture_uploads.pending
            && let Some((revision, value)) = self.deferred_capture.take()
        {
            if revision == self.scene_revision {
                self.start_capture(&value);
            } else {
                self.bridge.send(
                    json!({"event":"capture_result", "request_id":value.get("request_id"),
                    "status":"error", "message":"preview changed while textures were preparing"}),
                );
            }
        }
        while let Ok(result) = self.capture_rx.try_recv() {
            self.capture_in_flight = false;
            match result.result {
                Ok(()) => self.bridge.send(json!({
                    "event": "capture_result",
                    "request_id": result.request_id,
                    "status": "captured",
                    "output_path": result.output_path,
                })),
                Err(error) => self.bridge.send(json!({
                    "event": "capture_result",
                    "request_id": result.request_id,
                    "status": "error",
                    "output_path": result.output_path,
                    "message": error,
                })),
            }
        }
    }

    fn handle_message(&mut self, value: Value) -> bool {
        let event = value
            .get("event")
            .and_then(Value::as_str)
            .unwrap_or_default();
        match event {
            "preview_session_state" => {
                if let Some(session_id) = value.get("session_id").and_then(Value::as_str) {
                    self.bridge.session_id = session_id.to_owned();
                }
                if let Some(generation) = value.get("process_generation").and_then(Value::as_u64) {
                    self.bridge.process_generation = generation.max(1);
                }
                self.bridge
                    .send(json!({"event": "preview_session_state_ack", "status": "applied"}));
            }
            "package_load_request" => {
                let request_id = value.get("request_id").and_then(Value::as_u64).unwrap_or(0);
                let generation = value.get("generation").and_then(Value::as_u64).unwrap_or(0);
                if let Some(path) = value.get("package_path").and_then(Value::as_str) {
                    // Missing retains the original package-load behavior for
                    // older clients. Progressive geometry/material upgrades
                    // opt out explicitly so the user's view is conserved.
                    let reset_view = value
                        .get("reset_view")
                        .and_then(Value::as_bool)
                        .unwrap_or(true);
                    self.start_package_load(
                        request_id,
                        generation,
                        PathBuf::from(path),
                        reset_view,
                    );
                }
            }
            "canonical_view_request" => {
                self.apply_canonical_view(true);
                self.ack_state(event, &value);
                return true;
            }
            "presentation_state_update" => {
                let camera_changed = value.get("camera").is_some();
                let geometry_changed = [
                    "active_view",
                    "comparison_mode",
                    "visibility",
                    "uv",
                    "part_transforms",
                    "side_by_side_split_ratio",
                ]
                .iter()
                .any(|key| value.get(*key).is_some());
                merge_value(&mut self.state.presentation, &value);
                if geometry_changed {
                    self.scene_revision = self.scene_revision.saturating_add(1);
                    self.refresh_visible_snapshot();
                }
                self.apply_presentation(camera_changed);
                self.ack_state(event, &value);
                return true;
            }
            "overlay_state_update" => {
                merge_value(&mut self.state.overlays, &value);
                self.apply_overlays();
                self.ack_state(event, &value);
                return true;
            }
            "scene_state_update" => {
                let old_reference = role_model_matrix(&self.state.scene, "reference");
                let old_roles = (
                    editable_indices(&self.state.scene),
                    reference_indices(&self.state.scene),
                );
                let old_comparison = self.state.scene.get("comparison_mode").cloned();
                let old_reference_draw = self.state.scene.get("reference_draw").cloned();
                let old_identities = self.state.scene.get("part_identities").cloned();
                merge_value(&mut self.state.scene, &value);
                self.scene_revision = self.scene_revision.saturating_add(1);
                if self.snapshot_scene_roles.is_some()
                    && old_reference == role_model_matrix(&self.state.scene, "reference")
                    && old_roles
                        == (
                            editable_indices(&self.state.scene),
                            reference_indices(&self.state.scene),
                        )
                    && old_comparison == self.state.scene.get("comparison_mode").cloned()
                    && old_reference_draw == self.state.scene.get("reference_draw").cloned()
                    && old_identities == self.state.scene.get("part_identities").cloned()
                {
                    if let Some(renderer) = &mut self.renderer {
                        let _ = renderer
                            .set_scene_transform(role_model_matrix(&self.state.scene, "editable"));
                    }
                } else {
                    self.refresh_visible_snapshot();
                }
                self.apply_presentation(false);
                self.ack_state(event, &value);
                return true;
            }
            "material_parameter_update" => {
                let old = std::mem::replace(&mut self.state.material_parameters, value.clone());
                if let Err(error) = self.apply_material_parameters() {
                    self.state.material_parameters = old;
                    self.bridge.send(json!({"event":"material_parameter_update_ack","request_id":value.get("request_id"),"status":"rejected","error":error}));
                } else {
                    self.ack_state(event, &value);
                }
                return true;
            }
            "activate_request" => {
                self.renderer_idle.resume();
                if self.renderer.is_none()
                    && let Err(error) = self.restore_renderer()
                {
                    self.renderer_failed(error);
                    return false;
                }
                self.visible = true;
                if let Some(window) = &self.window {
                    window.set_visible(true);
                    window.request_redraw();
                }
                self.bridge.send(json!({
                    "event": "activated",
                    "activation_request_id": value.get("activation_request_id").cloned().unwrap_or(Value::Null),
                    "package_generation": value.get("package_generation").cloned().unwrap_or(Value::Null),
                }));
            }
            "deactivate_request" => {
                self.cancel_gesture();
                self.visible = false;
                self.next_frame = None;
                // Rapid tab switches reuse the existing device and scene.
                // Hidden windows stop drawing immediately; long idle periods
                // still release their GPU allocations through AboutToWait.
                self.renderer_idle.pause(Instant::now());
                if let Some(window) = &self.window {
                    window.set_visible(false);
                }
                self.bridge.send(json!({"event": "deactivated"}));
                if self.texture_uploads.pending {
                    self.next_frame = Some(Instant::now() + Duration::from_millis(16));
                }
            }
            "prewarm_hold_request" if !self.visible && self.renderer.is_some() => {
                // One application-owned hidden spare retains its device until
                // adoption or shutdown. Ordinary deactivation restores expiry.
                self.renderer_idle.resume();
                self.bridge.send(json!({"event":"prewarm_held"}));
            }
            "reembed_request" => {
                self.parent_hwnd = value
                    .get("parent_hwnd")
                    .and_then(Value::as_u64)
                    .unwrap_or(self.parent_hwnd);
                self.bridge
                    .send(json!({"event": "reembedded", "parent_hwnd": self.parent_hwnd}));
            }
            "capture_request" => self.start_capture(&value),
            "package_capture_request" => self.start_package_capture(&value),
            "close_request" | "cancel" => self.exit_requested = true,
            "ui_localization_state" => {
                self.last_localization = value.clone();
                crate::localization::configure(&self.egui_context, &self.last_localization);
                if let Some(window) = &self.window
                    && self.visible
                {
                    window.request_redraw();
                }
                self.bridge.send(json!({
                    "event": "ui_localization_state_ack",
                    "status": "applied",
                    "revision": value.get("revision").cloned().unwrap_or(json!(0)),
                }));
            }
            "ui_theme_state" => {
                self.state.theme = value.clone();
                self.sync_egui_theme_and_localization();
                if let Some(background) = value
                    .get("palette")
                    .and_then(|palette| palette.get("window"))
                    .and_then(Value::as_str)
                    .and_then(parse_color)
                    && let Some(renderer) = &mut self.renderer
                {
                    renderer.set_clear_colour(background);
                }
                if let Some(window) = &self.window
                    && self.visible
                {
                    window.request_redraw();
                }
                self.ack_state(event, &value);
                return true;
            }
            "tool_state" => {
                if self.package.manifest().interaction_profile != "static_replacement" {
                    self.bridge.send(json!({
                        "event": "error",
                        "request_id": value.get("request_id").cloned().unwrap_or(Value::Null),
                        "error": "read_only preview rejects mesh mutations",
                    }));
                } else {
                    self.ack_state(event, &value);
                }
            }
            "preview_vertex_update" | "preview_triangle_update" | "selection_update" => {
                if self.package.manifest().interaction_profile != "static_replacement" {
                    self.bridge.send(json!({
                        "event": "error",
                        "request_id": value.get("request_id").cloned().unwrap_or(Value::Null),
                        "error": "read_only preview rejects mesh mutations",
                    }));
                } else {
                    let result = match event {
                        "preview_vertex_update" => self.apply_vertex_update(&value),
                        "preview_triangle_update" => self.apply_triangle_update(&value),
                        _ => self.apply_selection_update(&value),
                    };
                    match result {
                        Ok(changed) => {
                            self.bridge.send(json!({
                                "event": format!("{event}_ack"),
                                "request_id": value.get("request_id").cloned().unwrap_or(Value::Null),
                                "status": "applied",
                                "changed_count": changed,
                                "edit_revision": value.get("edit_revision").cloned().unwrap_or(Value::Null),
                            }));
                            return changed > 0;
                        }
                        Err(error) => self.bridge.send(json!({
                            "event": format!("{event}_ack"),
                            "request_id": value.get("request_id").cloned().unwrap_or(Value::Null),
                            "status": "rejected",
                            "error": error,
                        })),
                    }
                }
            }
            _ => {}
        }
        false
    }

    fn ack_state(&self, event: &str, value: &Value) {
        self.bridge.send(json!({
            "event": format!("{event}_ack"),
            "request_id": value.get("request_id").cloned().unwrap_or(Value::Null),
            "status": "applied",
        }));
    }

    fn poll_bridge(&mut self) -> bool {
        let mut changed = false;
        for incoming in self.bridge.poll() {
            match incoming {
                Incoming::Message(value) => changed |= self.handle_message(value),
                Incoming::Closed => self.exit_requested = true,
                Incoming::Error(error) => {
                    self.bridge.send(json!({"event": "error", "error": error}))
                }
            }
        }
        changed
    }

    fn apply_presentation(&mut self, apply_camera: bool) {
        let display = self
            .state
            .presentation
            .get("display")
            .unwrap_or(&Value::Null);
        if let Some(mode) = display.get("mode").and_then(Value::as_str) {
            self.view_mode = match mode {
                "textured" => ViewMode::TexturedSolid,
                "untextured_faces" => ViewMode::Solid,
                "untextured_wire" => ViewMode::SolidWire,
                "wire" => ViewMode::Wireframe,
                "vertices" => ViewMode::Vertices,
                "wire_vertices" => ViewMode::WireVertices,
                "xray" => ViewMode::XRay,
                _ => self.view_mode,
            };
            // With textures on, the shared view mode decides (P4 V3); "Load textures"
            // off keeps its untextured mode.
            if mode == "textured"
                && let Some((shared, _islands)) = display
                    .get("view_mode")
                    .and_then(Value::as_str)
                    .and_then(crate::view_modes::from_shared_id)
            {
                self.view_mode = shared;
            }
        }
        let quality = display.get("quality").unwrap_or(&Value::Null);
        let background = display
            .get("effect_backdrop")
            .and_then(Value::as_str)
            .and_then(crate::preview_effects::effect_backdrop_colour)
            .or_else(|| {
                display
                    .get("viewport_background_color")
                    .and_then(Value::as_str)
                    .filter(|value| !value.trim().is_empty())
            })
            .or_else(|| {
                quality
                    .get("d3d11_background_color")
                    .and_then(Value::as_str)
            })
            .and_then(parse_color);
        let wire = quality
            .get("d3d11_wire_color")
            .and_then(Value::as_str)
            .and_then(parse_color)
            .unwrap_or([0.72, 0.82, 1.0, 1.0]);
        let vertex = quality
            .get("d3d11_vertex_color")
            .and_then(Value::as_str)
            .and_then(parse_color)
            .unwrap_or([1.0, 0.22, 0.28, 1.0]);
        // The studio floor and its grid start on; icon captures never show it.
        let icon_capture = display
            .get("icon_capture_mode")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        self.icon_capture = icon_capture;
        let ground = !icon_capture
            && display
                .get("effect_ground_visible")
                .and_then(Value::as_bool)
                .unwrap_or_else(|| {
                    display
                        .get("ground_visible")
                        .and_then(Value::as_bool)
                        .unwrap_or(true)
                });
        let ground_grid = display
            .get("ground_grid_visible")
            .and_then(Value::as_bool)
            .unwrap_or(true);
        let stage_env = crate::preview_effects::stage_env_scale(Some(display));
        let shadows = quality
            .get("preview_shadows")
            .and_then(Value::as_bool)
            .unwrap_or(true);
        let ambient_occlusion = quality
            .get("preview_ambient_occlusion")
            .and_then(Value::as_bool)
            .unwrap_or(true);
        let lighting_preset = display
            .get("lighting_preset")
            .and_then(Value::as_str)
            .or_else(|| {
                quality
                    .get("preview_lighting_preset")
                    .and_then(Value::as_str)
            })
            .and_then(LightingPreset::from_id)
            .unwrap_or(LightingPreset::StudioFixed);
        self.ground_visible = display
            .get("effect_ground_visible")
            .and_then(Value::as_bool)
            .unwrap_or_else(|| {
                display
                    .get("ground_visible")
                    .and_then(Value::as_bool)
                    .unwrap_or(true)
            });
        self.ground_grid = ground_grid;
        self.lighting_depth = LightingDepthSettings {
            shadows,
            ambient_occlusion,
        };
        self.lighting_preset = lighting_preset;
        let requested_custom_path = display
            .get("studio_look")
            .and_then(Value::as_object)
            .and_then(|look| {
                if let Some(env) = look
                    .get("environment")
                    .and_then(Value::as_str)
                    .and_then(EnvironmentPreset::from_id)
                {
                    self.studio_look.environment = env;
                }
                if let Some(wetness) = look.get("wetness").and_then(Value::as_f64) {
                    self.studio_look.wetness = (wetness as f32).clamp(0.0, 1.0);
                }
                if let Some(exposure) = look.get("exposure").and_then(Value::as_f64) {
                    self.studio_look.exposure = (exposure as f32).clamp(-4.0, 4.0);
                }
                if let Some(rot) = look
                    .get("light_rotation")
                    .or_else(|| look.get("env_rotation_degrees"))
                    .and_then(Value::as_f64)
                {
                    self.studio_look.env_rotation_degrees = (rot as f32).clamp(-180.0, 180.0);
                }
                if let Some(opacity) = look.get("world_opacity").and_then(Value::as_f64) {
                    self.studio_look.world_opacity = (opacity as f32).clamp(0.0, 1.0);
                }
                if let Some(blur) = look.get("world_blur").and_then(Value::as_f64) {
                    self.studio_look.world_blur = (blur as f32).clamp(0.0, 1.0);
                }
                look.get("custom_hdri_path")
                    .and_then(Value::as_str)
                    .map(str::to_owned)
            });
        if let Some(path) = requested_custom_path {
            if path.is_empty() {
                if self.custom_hdri_path.is_some() {
                    self.custom_hdri_path = None;
                    self.custom_hdri_preview = None;
                    self.custom_hdri_error = None;
                    if let Some(renderer) = &mut self.renderer {
                        renderer.clear_custom_hdri();
                    }
                }
            } else if self.custom_hdri_path.as_deref() != Some(Path::new(&path)) {
                let path_buf = PathBuf::from(&path);
                if let Some(renderer) = &mut self.renderer {
                    match renderer.load_custom_hdri_from_path(&path_buf) {
                        Ok(preview) => {
                            self.custom_hdri_path = Some(path_buf);
                            self.custom_hdri_preview = Some(preview);
                            self.custom_hdri_error = None;
                        }
                        Err(error) => {
                            self.custom_hdri_error = Some(error.to_string());
                        }
                    }
                } else {
                    self.custom_hdri_path = Some(path_buf);
                    self.custom_hdri_error = None;
                }
            }
        }
        if let Some(renderer) = &mut self.renderer {
            if let Some(background) = background {
                renderer.set_clear_colour(background);
            }
            renderer.set_ground(ground, ground_grid);
            renderer.set_stage_env_scale(stage_env);
            // Black is CDMW's unset wire colour. On the dark background of the
            // wire and diagnostic modes (now offered here too, P4 V3) it would not
            // show, so those modes use the editor's own light wire.
            let wire = if wire == [0.0, 0.0, 0.0, 1.0]
                && cdmw_render_wgpu::view_mode_darkens_background(self.view_mode)
            {
                [0.72, 0.82, 1.0, 1.0]
            } else {
                wire
            };
            renderer.set_overlay_colours(wire, vertex);
            renderer.set_lighting_depth_settings(self.lighting_depth);
            let bloom_strength = display
                .get("effect_bloom_strength")
                .and_then(Value::as_f64)
                .map(|value| value as f32)
                .unwrap_or(0.75);
            renderer.set_effect_bloom_strength(bloom_strength);
            // By id, so a preset the renderer gains is one the app can ask for.
            renderer.set_lighting_preset(self.lighting_preset);
            renderer.set_studio_look_settings(self.studio_look);
        }
        if apply_camera && let Some(camera) = self.state.presentation.get("camera") {
            let yaw_degrees = camera.get("yaw").and_then(Value::as_f64).unwrap_or(-35.0) as f32;
            let pitch_degrees = camera.get("pitch").and_then(Value::as_f64).unwrap_or(20.0) as f32;
            let pan = camera
                .get("pan")
                .and_then(Value::as_array)
                .map(|values| Vec2::new(number(values.first()), number(values.get(1))))
                .filter(|value| value.is_finite());
            let zoom = camera
                .get("fit_relative_zoom")
                .and_then(Value::as_f64)
                .map(|value| value as f32);
            let roll_degrees = camera.get("roll").and_then(Value::as_f64).unwrap_or(0.0) as f32;
            self.camera.set_orbit_state_with_roll(
                yaw_degrees.to_radians(),
                pitch_degrees.to_radians(),
                roll_degrees.to_radians(),
                None,
                None,
            );
            if camera.get("fit_mode").and_then(Value::as_str) == Some("fit")
                && let Some((low, high)) = self.current_world_bounds()
            {
                self.camera
                    .frame_explicit_bounds_in_viewport(low, high, self.viewport_rect());
            }
            self.camera.set_orbit_state_with_roll(
                yaw_degrees.to_radians(),
                pitch_degrees.to_radians(),
                roll_degrees.to_radians(),
                None,
                zoom,
            );
            if let Some(pan) = pan {
                let target = self.camera.fit_target()
                    + self.camera.right() * pan.x
                    + self.camera.up() * pan.y;
                self.camera.set_orbit_state_with_roll(
                    yaw_degrees.to_radians(),
                    pitch_degrees.to_radians(),
                    roll_degrees.to_radians(),
                    Some(target),
                    None,
                );
            }
        }
        self.apply_overlays();
    }

    fn apply_overlays(&mut self) {
        let normals = self
            .state
            .overlays
            .get("normals")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let bounds = self
            .state
            .overlays
            .get("bounds")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        if let Some(renderer) = &mut self.renderer {
            renderer.set_overlays(normals, bounds);
        }
        let effect_time = self.effect_time();
        self.refresh_scene_overlays(effect_time);
    }

    fn effect_time(&mut self) -> f32 {
        let paused = self
            .state
            .presentation
            .get("display")
            .and_then(|display| display.get("effect_particles_paused"))
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let display = self.state.presentation.get("display");
        self.effect_clock.speed = display
            .and_then(|v| v.get("effect_playback_speed"))
            .and_then(Value::as_f64)
            .filter(|v| v.is_finite())
            .unwrap_or(1.0)
            .clamp(0.05, 4.0) as f32;
        self.effect_clock.loop_seconds = display
            .and_then(|v| v.get("effect_loop_seconds"))
            .and_then(Value::as_f64)
            .filter(|v| v.is_finite())
            .unwrap_or(0.0)
            .clamp(0.0, 3600.0) as f32;
        let serial = display
            .and_then(|v| v.get("effect_seek_serial"))
            .and_then(Value::as_u64)
            .unwrap_or(0);
        if serial != self.effect_clock.seek_serial {
            self.effect_clock.seek_serial = serial;
            self.effect_clock.elapsed = display
                .and_then(|v| v.get("effect_seek_seconds"))
                .and_then(Value::as_f64)
                .filter(|v| v.is_finite())
                .unwrap_or(0.0)
                .clamp(0.0, 3600.0) as f32;
            self.effect_clock.last_tick = Instant::now();
        }
        self.effect_clock.sample(paused)
    }

    fn submesh_model_matrix(&self, source_submesh: u32) -> Mat4 {
        self.scene_view().submesh_model_matrix(source_submesh)
    }

    fn push_submesh_edges(
        &self,
        lines: &mut Vec<EffectLineVertex>,
        wanted: &HashSet<u32>,
        colour: [f32; 4],
    ) {
        for part in &self.geometry.parts {
            if !wanted.contains(&part.submesh) {
                continue;
            }
            let matrix = self.submesh_model_matrix(part.submesh);
            for [a, b] in &part.edges {
                if lines.len() >= 240_000 {
                    return;
                }
                push_effect_line(
                    lines,
                    matrix.transform_point3(*a),
                    matrix.transform_point3(*b),
                    colour,
                );
            }
        }
    }

    fn refresh_scene_overlays(&mut self, time: f32) {
        self.refresh_scene_overlays_for_capture(time, false);
    }

    fn refresh_scene_overlays_for_capture(&mut self, time: f32, capture: bool) {
        let editable_matrix = role_model_matrix(&self.state.scene, "editable");
        let skeleton_visible = self
            .state
            .overlays
            .get("skeleton")
            .and_then(|value| value.get("visible"))
            .and_then(Value::as_bool)
            .unwrap_or(true);
        let mut skeleton_lines = Vec::new();
        if skeleton_visible
            && let Some(bones) = self
                .state
                .scene
                .get("skeleton_overlay")
                .and_then(|value| value.get("bones"))
                .and_then(Value::as_array)
        {
            for bone in bones.iter().take(4_096) {
                let position = vec3_value(bone.get("position"), Vec3::ZERO);
                let parent = vec3_value(bone.get("parent_position"), position);
                if position != parent {
                    skeleton_lines.push(editable_matrix.transform_point3(parent).to_array());
                    skeleton_lines.push(editable_matrix.transform_point3(position).to_array());
                }
            }
        }

        let mut guide_lines = Vec::new();
        let mut emphasis_lines = Vec::new();
        let display = self
            .state
            .presentation
            .get("display")
            .unwrap_or(&Value::Null);
        let quality = display.get("quality").unwrap_or(&Value::Null);
        let guide_colours = scene_guide_colours(quality);
        if !capture
            && display
                .get("grid_visible")
                .and_then(Value::as_bool)
                .unwrap_or(false)
        {
            let grid = self.state.scene.get("grid").unwrap_or(&Value::Null);
            let origin = self
                .scene_view()
                .grid_origin(vec3_value(grid.get("origin"), Vec3::ZERO));
            let (grid_u, grid_v) = grid_plane_axes(grid);
            let spacing = grid.get("spacing").and_then(Value::as_f64).unwrap_or(0.1) as f32
                * quality
                    .get("d3d11_grid_spacing_scale")
                    .and_then(Value::as_f64)
                    .unwrap_or(1.0) as f32;
            let count = quality
                .get("d3d11_grid_line_count")
                .and_then(Value::as_u64)
                .and_then(|value| i32::try_from(value).ok())
                .unwrap_or(10)
                .clamp(2, 100);
            let radius = spacing.max(0.001) * count as f32;
            for index in -count..=count {
                let offset = spacing * index as f32;
                let colour = if index == 0 {
                    guide_colours.grid_major
                } else {
                    guide_colours.grid
                };
                push_effect_line(
                    &mut guide_lines,
                    origin - grid_u * radius + grid_v * offset,
                    origin + grid_u * radius + grid_v * offset,
                    colour,
                );
                push_effect_line(
                    &mut guide_lines,
                    origin + grid_u * offset - grid_v * radius,
                    origin + grid_u * offset + grid_v * radius,
                    colour,
                );
            }
        }

        let cloth_state = self.state.overlays.get("cloth").unwrap_or(&Value::Null);
        if cloth_state
            .get("enabled")
            .and_then(Value::as_bool)
            .unwrap_or(false)
            && let Some(cloth) = self.state.scene.get("cloth_overlay")
        {
            let particles = cloth
                .get("particles")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            let wind = cloth_state
                .get("wind_strength")
                .and_then(Value::as_f64)
                .unwrap_or(0.0) as f32;
            let paused = cloth_state
                .get("paused")
                .and_then(Value::as_bool)
                .unwrap_or(false);
            let cloth_time = if paused { 0.0 } else { time };
            if let Some(constraints) = cloth.get("constraints").and_then(Value::as_array) {
                for constraint in constraints.iter().take(65_536) {
                    let Some(pair) = constraint.as_array().filter(|pair| pair.len() >= 2) else {
                        continue;
                    };
                    let points = pair
                        .iter()
                        .take(2)
                        .filter_map(Value::as_u64)
                        .filter_map(|index| {
                            particles.get(index as usize).map(|value| {
                                let mut point = vec3_value(Some(value), Vec3::ZERO);
                                point.x +=
                                    (cloth_time * 1.7 + index as f32 * 0.37).sin() * wind * 0.002;
                                editable_matrix.transform_point3(point).to_array()
                            })
                        })
                        .collect::<Vec<_>>();
                    if points.len() == 2 {
                        push_effect_line(
                            &mut guide_lines,
                            Vec3::from_array(points[0]),
                            Vec3::from_array(points[1]),
                            guide_colours.cloth,
                        );
                    }
                }
            }
        }

        let gizmo_visible = display
            .get("gizmo_visible")
            .and_then(Value::as_bool)
            .unwrap_or(false)
            && self
                .state
                .scene
                .get("gizmo")
                .and_then(|value| value.get("visible"))
                .and_then(Value::as_bool)
                .unwrap_or(true);
        if gizmo_visible
            && !capture
            && let Some(pivot) = self.scene_view().gizmo_anchor()
        {
            let selected = self
                .gizmo_drag
                .as_ref()
                .map(|drag| drag.handle.as_str())
                .or(self.hovered_gizmo_handle.as_deref());
            push_transform_gizmo(
                &mut emphasis_lines,
                pivot,
                self.placement_turn(),
                self.gizmo_length(),
                self.camera.right(),
                self.camera.up(),
                &self.gizmo_tool(),
                selected,
                guide_colours.gizmo,
                guide_colours.highlight,
                self.gizmo_dimensions(),
                quality
                    .get("gizmo_label_color")
                    .and_then(Value::as_str)
                    .and_then(parse_color),
            );
        }

        let wire: HashSet<u32> = crate::preview_geometry::wire_reference_indices(
            &self.state.scene,
            &self.state.presentation,
        )
        .intersection(&self.visible_submeshes())
        .copied()
        .collect();
        if !wire.is_empty() {
            self.push_submesh_edges(&mut guide_lines, &wire, guide_colours.reference);
        }
        let highlighted = self
            .state
            .presentation
            .get("highlights")
            .and_then(|value| value.get("source_indices"))
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_u64)
            .filter_map(|value| u32::try_from(value).ok())
            .collect::<HashSet<_>>();
        if !highlighted.is_empty() {
            let visible = self.visible_submeshes();
            let scene_submeshes = self
                .geometry
                .parts
                .iter()
                .filter_map(|part| {
                    highlighted
                        .contains(&self.source_part_index(part.submesh))
                        .then_some(part.submesh)
                        .filter(|part| visible.contains(part))
                })
                .collect::<HashSet<_>>();
            self.push_submesh_edges(
                &mut emphasis_lines,
                &scene_submeshes,
                guide_colours.highlight,
            );
        }

        let mut effect_lines = emphasis_lines;
        let mut effect_particles = Vec::new();
        let mut effect_mesh_particles = Vec::new();
        let mut effect_mesh_triangles = 0usize;
        let framing_extent = self
            .state
            .scene
            .get("framing")
            .and_then(|value| value.get("extent"))
            .and_then(Value::as_f64)
            .map(|value| value as f32)
            .filter(|value| value.is_finite())
            .unwrap_or(1.0)
            .abs()
            .max(0.01);
        let motion_mode = display
            .get("effect_motion")
            .and_then(Value::as_str)
            .unwrap_or("static");
        let motion_now =
            crate::preview_effects::stage_motion_matrix(motion_mode, time, framing_extent);
        if self.snapshot_scene_roles.is_some()
            && self.state.scene.get("effects_overlay").is_some()
            && let Some(renderer) = &mut self.renderer
        {
            let _ = renderer.set_scene_transform(motion_now * editable_matrix);
        }
        if display
            .get("effect_particles_visible")
            .and_then(Value::as_bool)
            .unwrap_or(true)
            && let Some(emitters) = self
                .state
                .scene
                .get("effects_overlay")
                .and_then(|value| value.get("emitters"))
                .and_then(Value::as_array)
        {
            const MAX_EFFECT_LINE_VERTICES: usize = 65_536;
            let minimum_radius = (framing_extent * 0.006).max(0.003);
            let overlay = self.state.scene.get("effects_overlay");
            let display = self.state.presentation.get("display");
            let control = |key: &str, fallback: i64| {
                display
                    .and_then(|v| v.get(key))
                    .and_then(Value::as_i64)
                    .unwrap_or(fallback)
            };
            let active_layer = control(
                "effect_active_layer",
                overlay
                    .and_then(|v| v.get("active_layer"))
                    .and_then(Value::as_i64)
                    .unwrap_or(0),
            );
            let surface_target = control("effect_surface_target", 0);
            let show_spawn_guides = display
                .and_then(|v| v.get("effect_show_spawn_guides"))
                .and_then(Value::as_bool)
                .unwrap_or(false);
            let base_matrix = matrix_from_protocol(overlay.and_then(|v| v.get("base_transform")));
            let muted = crate::preview_effects::muted_emitters(display, active_layer);
            let motion_at = |t: f32| {
                crate::preview_effects::stage_motion_matrix(motion_mode, t, framing_extent)
            };
            let matrix_for = |emitter: &Value| {
                if crate::preview_effects::effect_layer(emitter) == active_layer {
                    editable_matrix * base_matrix
                } else {
                    matrix_from_protocol(emitter.get("layer_transform")) * base_matrix
                }
            };
            let carrier_anchors = crate::preview_effects::collect_carrier_anchors(
                overlay,
                time,
                &matrix_for,
                self.camera.right(),
                self.camera.up(),
                self.camera.forward(),
                LightningView {
                    eye: self.camera.eye(),
                    vertical_fov: self.camera.vertical_field_of_view(),
                    height: self.viewport_rect().height(),
                },
                &motion_at,
            );
            let sim_ctx = crate::preview_effects::EffectSimContext {
                overlay,
                carriers: &carrier_anchors,
                motion_transform_at: &motion_at,
                world_time: time,
                base_matrix,
                editable_matrix,
            };
            for (emitter_index, emitter) in emitters.iter().take(2048).enumerate() {
                let layer_index = crate::preview_effects::effect_layer(emitter);
                let source_index = emitter
                    .get("source_index")
                    .and_then(Value::as_i64)
                    .unwrap_or(emitter_index as i64);
                if control("effect_solo_layer", -1) >= 0
                    && layer_index != control("effect_solo_layer", -1)
                {
                    continue;
                }
                if control("effect_solo_emitter", -1) >= 0
                    && (layer_index != active_layer
                        || source_index != control("effect_solo_emitter", -1))
                {
                    continue;
                }
                if muted.contains(&(layer_index, source_index)) {
                    continue;
                }
                let effect_matrix = matrix_for(emitter);
                if show_spawn_guides {
                    for (start, end, colour) in
                        crate::preview_effect_spawn::spawn_shell_guide_segments(
                            emitter,
                            motion_now * effect_matrix,
                            surface_target,
                        )
                    {
                        if effect_lines.len() >= MAX_EFFECT_LINE_VERTICES {
                            break;
                        }
                        push_effect_line(&mut effect_lines, start, end, colour);
                    }
                }
                let seeded_index = emitter_index
                    + (control("effect_preview_seed", 0).clamp(0, 9999) as usize) * 131;
                let kind = emitter
                    .get("kind")
                    .and_then(Value::as_str)
                    .unwrap_or("billboard");
                if kind == "mesh"
                    && emitter
                        .get("particle_faces")
                        .and_then(Value::as_array)
                        .is_none_or(|v| v.is_empty())
                {
                    continue; // Unavailable geometry has no faithful particle representation.
                } else {
                    let sprite_idx = emitter
                        .get("texture")
                        .and_then(Value::as_str)
                        .and_then(|path| self.effect_texture_indices.get(path))
                        .copied()
                        .unwrap_or(0);
                    let secondary_idx = emitter
                        .get("secondary")
                        .and_then(|value| value.get("texture"))
                        .and_then(Value::as_str)
                        .and_then(|path| {
                            self.effect_data_texture_indices
                                .get(path)
                                .or_else(|| self.effect_texture_indices.get(path))
                        })
                        .copied();
                    let mask_idx = emitter
                        .get("mask_texture")
                        .and_then(Value::as_str)
                        .and_then(|path| self.effect_texture_indices.get(path))
                        .copied();
                    let companion_idx = emitter
                        .get("companion_texture")
                        .and_then(Value::as_str)
                        .and_then(|path| self.effect_texture_indices.get(path))
                        .copied();
                    let companion_mode = emitter
                        .get("companion_mode")
                        .and_then(Value::as_u64)
                        .unwrap_or(0) as u32;
                    let optical_flow_idx = emitter
                        .get("optical_flow_texture")
                        .and_then(Value::as_str)
                        .and_then(|path| {
                            self.effect_data_texture_indices
                                .get(path)
                                .or_else(|| self.effect_texture_indices.get(path))
                        })
                        .copied();
                    let depth_temp_idx = emitter
                        .get("depth_offset_texture")
                        .and_then(Value::as_str)
                        .and_then(|path| {
                            self.effect_data_texture_indices
                                .get(path)
                                .or_else(|| self.effect_texture_indices.get(path))
                        })
                        .copied();
                    let temp_lut_idx = emitter
                        .get("temperature_lut")
                        .and_then(Value::as_array)
                        .filter(|arr| !arr.is_empty())
                        .and_then(|arr| {
                            let stops: Vec<[f32; 4]> = arr
                                .iter()
                                .filter_map(|item| {
                                    let row = item.as_array()?;
                                    if row.len() < 4 {
                                        return None;
                                    }
                                    Some([
                                        row[0].as_f64()? as f32,
                                        row[1].as_f64()? as f32,
                                        row[2].as_f64()? as f32,
                                        row[3].as_f64()? as f32,
                                    ])
                                })
                                .collect();
                            if stops.is_empty() {
                                None
                            } else {
                                self.renderer
                                    .as_mut()
                                    .and_then(|r| r.add_effect_temperature_lut(&stops).ok())
                            }
                        });
                    let texture_index = if secondary_idx.is_some()
                        || mask_idx.is_some()
                        || (companion_idx.is_some() && companion_mode > 0)
                        || optical_flow_idx.is_some()
                        || depth_temp_idx.is_some()
                        || temp_lut_idx.is_some()
                    {
                        self.renderer
                            .as_mut()
                            .and_then(|renderer| {
                                renderer
                                    .add_effect_texture_set_ext(
                                        sprite_idx,
                                        secondary_idx,
                                        mask_idx,
                                        companion_idx,
                                        companion_mode,
                                        optical_flow_idx,
                                        depth_temp_idx,
                                        temp_lut_idx,
                                    )
                                    .ok()
                            })
                            .unwrap_or(sprite_idx)
                    } else {
                        sprite_idx
                    };
                    let emission = crate::preview_effects::effect_emitter_particles_with_context(
                        emitter,
                        seeded_index,
                        time,
                        minimum_radius,
                        texture_index,
                        effect_matrix,
                        self.camera.right(),
                        self.camera.up(),
                        self.camera.forward(),
                        control("effect_particle_budget", 256).clamp(64, 2048) as usize,
                        LightningView {
                            eye: self.camera.eye(),
                            vertical_fov: self.camera.vertical_field_of_view(),
                            height: self.viewport_rect().height(),
                        },
                        self.effect_surfaces.select(
                            emitter_index,
                            emitter["spawn_volume_type"].as_u64().unwrap_or(0),
                            surface_target,
                        ),
                        self.effect_mesh_indices
                            .get(emitter_index)
                            .copied()
                            .flatten(),
                        &sim_ctx,
                    );
                    let faces_per_particle = if kind == "mesh" {
                        emitter
                            .get("particle_faces")
                            .and_then(Value::as_array)
                            .map(Vec::len)
                            .unwrap_or(1)
                            .max(1)
                    } else {
                        1
                    };
                    let remaining = 32_768usize.saturating_sub(effect_particles.len());
                    let allowed = remaining / faces_per_particle * faces_per_particle;
                    let mesh_allowed = cdmw_render_wgpu::MAX_EFFECT_MESH_TRIANGLES
                        .saturating_sub(effect_mesh_triangles)
                        / faces_per_particle;
                    let mesh_allowed =
                        mesh_allowed.min(32_768usize.saturating_sub(effect_mesh_particles.len()));
                    for instance in emission.meshes.into_iter().take(mesh_allowed) {
                        effect_mesh_particles.push(instance);
                        effect_mesh_triangles += faces_per_particle;
                    }
                    for mut instance in emission.billboards.into_iter().take(allowed) {
                        let mut center = Vec3::from_array(instance.center);
                        if instance.triangle_uvs.is_some() {
                            center += (Vec3::from_array(instance.axis_right)
                                + Vec3::from_array(instance.axis_up))
                                / 3.0;
                        }
                        instance.depth = (center - self.camera.eye()).dot(self.camera.forward());
                        effect_particles.push(instance);
                    }
                }
                if effect_lines.len() >= MAX_EFFECT_LINE_VERTICES
                    || effect_particles.len() >= 32_768
                {
                    break;
                }
            }
        }

        let effect_mesh_view = cdmw_render_wgpu::EffectMeshView {
            eye_height: [
                self.camera.eye().x,
                self.camera.eye().y,
                self.camera.eye().z,
                self.viewport_rect().height().max(1.),
            ],
            fov_padding: [self.camera.vertical_field_of_view(), 0., 0., 0.],
        };
        let emitter_lights = crate::preview_effects::emitter_point_lights(
            self.state.presentation.get("display"),
            &effect_particles,
            &effect_mesh_particles,
            self.state
                .scene
                .get("framing")
                .and_then(|value| value.get("extent"))
                .and_then(Value::as_f64)
                .map(|value| value as f32)
                .unwrap_or(1.0),
            4,
        );
        let (dye_highlight, dye_swatches) =
            crate::preview_effects::dye_display(self.state.presentation.get("display"));
        let floor_bounds = self.scene_view().floor_bounds();
        if let Some(renderer) = &mut self.renderer {
            renderer.set_effect_point_lights(&emitter_lights);
            renderer.set_dye_mask_highlight(dye_highlight);
            renderer.set_dye_test_swatches(dye_swatches);
            let _ = renderer.set_skeleton_lines(&skeleton_lines);
            renderer.set_bone_overlay(skeleton_visible && !skeleton_lines.is_empty());
            renderer.set_floor_bounds(floor_bounds);
            let _ = renderer.set_preview_lines(&guide_lines);
            let _ = renderer.set_effect_lines(&effect_lines);
            let _ = renderer.set_effect_particles(&effect_particles);
            let _ = renderer.set_effect_mesh_particles(&effect_mesh_particles, effect_mesh_view);
        }
    }

    fn apply_material_parameters(&mut self) -> Result<(), String> {
        apply_preview_material_parameters(
            self.renderer.as_mut(),
            &self.presentations,
            &self.state.material_parameters,
            self.package.document().lods.len(),
            self.package.source_lod_index(),
        )
    }

    fn rebuild_working_mesh(&mut self) -> std::result::Result<(), String> {
        self.mesh = WorkingMesh::from_document_lod(&self.document, self.package.source_lod_index())
            .map_err(|error| error.to_string())?;
        self.geometry = PreviewGeometry::from_mesh(&self.mesh);
        self.scene_revision = self.scene_revision.saturating_add(1);
        self.refresh_visible_snapshot();
        Ok(())
    }

    fn document_submesh_mut(&mut self, source_index: usize) -> Option<&mut Submesh> {
        self.document
            .lods
            .get_mut(self.package.source_lod_index())?
            .submeshes
            .get_mut(source_index)
    }

    fn ensure_document_submesh(
        &mut self,
        source_index: usize,
        group: &Value,
    ) -> Option<&mut Submesh> {
        let lod = self
            .document
            .lods
            .get_mut(self.package.source_lod_index())?;
        while lod.submeshes.len() <= source_index {
            let index = lod.submeshes.len();
            lod.submeshes.push(Submesh {
                name: format!("preview_part_{index}"),
                material: format!("preview_material_{index}"),
                positions: Vec::new(),
                normals: Vec::new(),
                uvs: Vec::new(),
                shader_masks: Vec::new(),
                tangents: Vec::new(),
                source_vertex_indices: Vec::new(),
                indices: Vec::new(),
                source_range: SourceRange {
                    offset: 0,
                    length: 0,
                },
                vertex_stride: 0,
                layout: "rust_preview_dynamic".to_owned(),
            });
        }
        let submesh = lod.submeshes.get_mut(source_index)?;
        if let Some(name) = group.get("part_name").and_then(Value::as_str) {
            submesh.name = name.to_owned();
        }
        if let Some(material) = group.get("material_name").and_then(Value::as_str) {
            submesh.material = material.to_owned();
        }
        Some(submesh)
    }

    fn apply_vertex_update(&mut self, value: &Value) -> std::result::Result<usize, String> {
        let groups = value
            .get("groups")
            .and_then(Value::as_array)
            .ok_or_else(|| "vertex update groups are missing".to_owned())?;
        let mut changed = 0usize;
        for group in groups {
            let source_index = json_index(group, "source_submesh_index")?;
            let positions = numeric_values(group, "positions", "positions_binary", 3, "f64")?;
            if positions.is_empty() {
                continue;
            }
            let indices = group_indices(group, "source_vertex", positions.len() / 3)?;
            if indices.len().saturating_mul(3) != positions.len() {
                return Err("vertex update position count does not match source indices".to_owned());
            }
            let normals = numeric_values(group, "normals", "normals_binary", 3, "f64")?;
            let uvs = numeric_values(group, "uvs", "uvs_binary", 2, "f64")?;
            let has_normals = normals.len() == indices.len().saturating_mul(3);
            let has_uvs = uvs.len() == indices.len().saturating_mul(2);
            let submesh = self
                .document_submesh_mut(source_index)
                .ok_or_else(|| format!("vertex update submesh {source_index} is out of range"))?;
            // Authored tangents describe the old surface; derive them from the edit instead.
            submesh.tangents.clear();
            for (row, vertex_index) in indices.into_iter().enumerate() {
                let position = [
                    positions[row * 3],
                    positions[row * 3 + 1],
                    positions[row * 3 + 2],
                ];
                if position.iter().any(|value| !value.is_finite()) {
                    return Err("vertex update contains a non-finite position".to_owned());
                }
                let target = submesh
                    .positions
                    .get_mut(vertex_index)
                    .ok_or_else(|| format!("vertex update index {vertex_index} is out of range"))?;
                *target = position;
                if has_normals && let Some(target) = submesh.normals.get_mut(vertex_index) {
                    *target = [normals[row * 3], normals[row * 3 + 1], normals[row * 3 + 2]];
                }
                if has_uvs && let Some(target) = submesh.uvs.get_mut(vertex_index) {
                    *target = [uvs[row * 2], uvs[row * 2 + 1]];
                }
                changed = changed.saturating_add(1);
            }
        }
        if changed > 0 {
            self.rebuild_working_mesh()?;
        }
        Ok(changed)
    }

    fn apply_triangle_update(&mut self, value: &Value) -> std::result::Result<usize, String> {
        let groups = value
            .get("groups")
            .and_then(Value::as_array)
            .ok_or_else(|| "triangle update groups are missing".to_owned())?;
        let mut updated = HashSet::new();
        let mut changed = 0usize;
        for group in groups {
            let source_index = json_index(group, "source_submesh_index")?;
            let positions = numeric_values(group, "positions", "positions_binary", 3, "f64")?;
            let normals = numeric_values(group, "normals", "normals_binary", 3, "f64")?;
            let uvs = numeric_values(group, "uvs", "uvs_binary", 2, "f64")?;
            let indices = integer_values(group, "indices", "indices_binary")?;
            if !indices.len().is_multiple_of(3) {
                return Err("triangle update index count is not divisible by three".to_owned());
            }
            let source_vertices = if positions.is_empty() {
                Vec::new()
            } else {
                group_indices(group, "source_vertex", positions.len() / 3)?
            };
            let submesh = self
                .ensure_document_submesh(source_index, group)
                .ok_or_else(|| "triangle update has no editable LOD".to_owned())?;
            if positions.is_empty() {
                submesh.positions.clear();
                submesh.normals.clear();
                submesh.uvs.clear();
                submesh.source_vertex_indices.clear();
                submesh.indices.clear();
                submesh.tangents.clear();
            } else {
                if source_vertices.len().saturating_mul(3) != positions.len() {
                    return Err(
                        "triangle update position count does not match source indices".to_owned(),
                    );
                }
                submesh.positions = positions
                    .chunks_exact(3)
                    .map(|row| [row[0], row[1], row[2]])
                    .collect();
                submesh.normals = if normals.len() == submesh.positions.len().saturating_mul(3) {
                    normals
                        .chunks_exact(3)
                        .map(|row| [row[0], row[1], row[2]])
                        .collect()
                } else {
                    vec![[0.0, 1.0, 0.0]; submesh.positions.len()]
                };
                submesh.uvs = if uvs.len() == submesh.positions.len().saturating_mul(2) {
                    uvs.chunks_exact(2).map(|row| [row[0], row[1]]).collect()
                } else {
                    vec![[0.0, 0.0]; submesh.positions.len()]
                };
                // The new triangles' tangents are derived from their positions and UVs.
                submesh.tangents.clear();
                submesh.source_vertex_indices = source_vertices
                    .into_iter()
                    .map(|index| i32::try_from(index).unwrap_or(i32::MAX))
                    .collect();
                submesh.indices = indices
                    .into_iter()
                    .map(|index| {
                        u32::try_from(index).map_err(|_| "triangle index exceeds u32".to_owned())
                    })
                    .collect::<std::result::Result<Vec<_>, _>>()?;
            }
            changed = changed.saturating_add(submesh.indices.len() / 3);
            updated.insert(source_index);
        }
        if value
            .get("replace_all")
            .and_then(Value::as_bool)
            .unwrap_or(false)
        {
            let listed = value
                .get("source_submesh_indices")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(Value::as_u64)
                .filter_map(|value| usize::try_from(value).ok())
                .collect::<HashSet<_>>();
            if let Some(lod) = self.document.lods.get_mut(self.package.source_lod_index()) {
                for (index, submesh) in lod.submeshes.iter_mut().enumerate() {
                    if (listed.contains(&index) || listed.is_empty()) && !updated.contains(&index) {
                        submesh.positions.clear();
                        submesh.normals.clear();
                        submesh.uvs.clear();
                        submesh.source_vertex_indices.clear();
                        submesh.indices.clear();
                        submesh.tangents.clear();
                    }
                }
            }
        }
        self.rebuild_working_mesh()?;
        Ok(changed)
    }

    fn apply_selection_update(&mut self, value: &Value) -> std::result::Result<usize, String> {
        let groups = value
            .get("selection")
            .and_then(|selection| selection.get("groups"))
            .or_else(|| value.get("groups"))
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let mut wanted_vertices: HashMap<u32, HashSet<u32>> = HashMap::new();
        let mut wanted_faces: HashMap<u32, HashSet<u32>> = HashMap::new();
        let mut wanted_submeshes = HashSet::new();
        for group in &groups {
            let submesh = u32::try_from(json_index(group, "source_submesh_index")?)
                .map_err(|_| "selection submesh exceeds u32".to_owned())?;
            if group
                .get("source_selected")
                .and_then(Value::as_bool)
                .unwrap_or(false)
            {
                wanted_submeshes.insert(submesh);
            }
            wanted_vertices.insert(
                submesh,
                group_indices(group, "source_vertex", 0)?
                    .into_iter()
                    .filter_map(|value| u32::try_from(value).ok())
                    .collect(),
            );
            wanted_faces.insert(
                submesh,
                group_indices(group, "source_face", 0)?
                    .into_iter()
                    .filter_map(|value| u32::try_from(value).ok())
                    .collect(),
            );
        }
        let mut selection = Selection {
            submeshes: wanted_submeshes,
            ..Selection::default()
        };
        for (handle, vertex) in self.mesh.vertices() {
            if let Provenance::Source { submesh, element } = vertex.provenance
                && wanted_vertices
                    .get(&submesh)
                    .is_some_and(|values| values.contains(&element))
            {
                selection.vertices.insert(handle);
            }
        }
        for (handle, face) in self.mesh.faces() {
            if let Provenance::Source { submesh, element } = face.provenance
                && wanted_faces
                    .get(&submesh)
                    .is_some_and(|values| values.contains(&element))
            {
                selection.faces.insert(handle);
            }
        }
        let changed = selection.vertices.len() + selection.faces.len() + selection.submeshes.len();
        self.mesh
            .set_selection(selection)
            .map_err(|error| error.to_string())?;
        self.scene_revision = self.scene_revision.saturating_add(1);
        self.refresh_visible_snapshot();
        Ok(changed)
    }

    fn scene_view(&self) -> crate::preview_geometry::SceneView<'_> {
        crate::preview_geometry::SceneView {
            scene: &self.state.scene,
            presentation: &self.state.presentation,
            geometry: &self.geometry,
        }
    }

    fn refresh_visible_snapshot(&mut self) {
        (self.snapshot, self.snapshot_scene_roles) = crate::preview_geometry::prepare_snapshot(
            &self.mesh,
            &self.geometry,
            &self.state.scene,
            &self.state.presentation,
            &self.package.manifest().interaction_profile,
            self.scene_revision,
        );
        if let Some(renderer) = &mut self.renderer {
            if let Some(roles) = self.snapshot_scene_roles.as_deref() {
                let _ = renderer.set_snapshot_with_scene_roles(&self.snapshot, roles);
                let _ =
                    renderer.set_scene_transform(role_model_matrix(&self.state.scene, "editable"));
            } else {
                let _ = renderer.set_snapshot(&self.snapshot);
                let _ = renderer.set_scene_transform(Mat4::IDENTITY);
            }
        }
    }

    fn emit_view_state(&self, reason: &str) {
        let (yaw, pitch, target, distance) = self.camera.orbit_state();
        let pan_delta = target - self.camera.fit_target();
        let pan = [
            pan_delta.dot(self.camera.right()),
            pan_delta.dot(self.camera.up()),
        ];
        self.bridge.send(json!({
            "event": "view_state_changed",
            "reason": reason,
            "active_camera_context": "editable",
            "view_contexts": [{
                "id": "editable",
                "camera": {
                    "yaw_degrees": yaw.to_degrees(),
                    "pitch_degrees": pitch.to_degrees(),
                    "roll_degrees": self.camera.roll().to_degrees(),
                    "pan": pan,
                    "fit_relative_zoom": self.camera.relative_zoom(),
                    "fit_mode": "manual",
                    "distance": distance,
                }
            }],
        }));
    }

    fn part_picking_enabled(&self) -> bool {
        self.state
            .presentation
            .get("display")
            .and_then(|value| value.get("part_pick_enabled"))
            .and_then(Value::as_bool)
            .unwrap_or(false)
    }

    fn visible_submeshes(&self) -> HashSet<u32> {
        self.scene_view().visible_submeshes()
    }

    fn pick_part(&self, point: Vec2) -> Option<u32> {
        let (origin, direction, maximum) = self.camera.screen_ray(point, self.viewport_rect())?;
        self.geometry.pick(
            origin,
            direction,
            maximum,
            &self.visible_submeshes(),
            |part| self.submesh_model_matrix(part),
        )
    }

    fn source_part_index(&self, scene_submesh: u32) -> u32 {
        self.scene_view().source_part_index(scene_submesh)
    }

    fn emit_part_pick(&self, phase: &str, point: Vec2, part: Option<u32>) {
        let source = part.map(|value| self.source_part_index(value));
        self.bridge.send(json!({
            "event": "part_pick_result",
            "phase": phase,
            "source_indices": source.into_iter().collect::<Vec<_>>(),
            "scene_submesh_index": part,
            "x": point.x.round() as i64,
            "y": point.y.round() as i64,
        }));
    }

    fn gizmo_visible(&self) -> bool {
        self.package.manifest().interaction_profile == "static_replacement"
            && self
                .state
                .presentation
                .get("display")
                .and_then(|display| display.get("gizmo_visible"))
                .and_then(Value::as_bool)
                .unwrap_or(false)
            && self
                .state
                .scene
                .get("gizmo")
                .and_then(|gizmo| gizmo.get("visible"))
                .and_then(Value::as_bool)
                .unwrap_or(true)
    }

    fn ui_scale(&self) -> f32 {
        self.window
            .as_ref()
            .map(|window| window.scale_factor() as f32)
            .filter(|value| value.is_finite())
            .unwrap_or(1.0)
            .clamp(0.75, 4.0)
    }

    fn gizmo_tool(&self) -> String {
        self.state
            .scene
            .get("gizmo")
            .and_then(|gizmo| gizmo.get("tool"))
            .and_then(Value::as_str)
            .filter(|tool| matches!(*tool, "move" | "rotate" | "scale"))
            .unwrap_or("move")
            .to_owned()
    }

    fn gizmo_length(&self) -> f32 {
        let scale = self.state.presentation["display"]["quality"]["gizmo_size_scale"]
            .as_f64()
            .unwrap_or(1.0)
            .clamp(0.5, 3.0) as f32;
        self.camera.world_units_per_pixel(self.viewport_rect()) * 88.0 * self.ui_scale() * scale
    }

    fn gizmo_dimensions(&self) -> [f32; 3] {
        let quality = &self.state.presentation["display"]["quality"];
        let pixel = self.camera.world_units_per_pixel(self.viewport_rect())
            * self.ui_scale()
            * quality_number(quality, "gizmo_size_scale", 1.0, 0.5, 3.0);
        [
            quality_number(quality, "gizmo_line_thickness_pixels", 1.0, 0.5, 8.0) * pixel,
            quality_number(quality, "gizmo_handle_size_pixels", 8.0, 3.0, 40.0) * pixel,
            quality_number(quality, "gizmo_label_size_pixels", 12.0, 6.0, 48.0) * pixel * 0.5,
        ]
    }

    fn gizmo_handle_at(&self, point: Vec2) -> Option<String> {
        if !self.gizmo_visible() || !point.is_finite() {
            return None;
        }
        let rectangle = self.viewport_rect();
        let pivot = self.scene_view().gizmo_anchor()?;
        let pivot_screen = self.camera.project(pivot, rectangle)?.screen;
        let scale = self.ui_scale();
        let handle = self.gizmo_dimensions()[1] / self.camera.world_units_per_pixel(rectangle);
        let threshold = (handle + 4.0 * scale).max(12.0 * scale);
        if pivot_screen.distance(point) <= handle + 3.0 * scale {
            return Some("center".to_owned());
        }
        let length = self.gizmo_length();
        let axes = [("x", Vec3::X), ("y", Vec3::Y), ("z", Vec3::Z)];
        let turn = self.placement_turn();
        let tool = self.gizmo_tool();
        let mut best: Option<(f32, String)> = None;
        let mut consider = |distance: f32, handle: &str| {
            if distance <= threshold && best.as_ref().is_none_or(|(value, _)| distance < *value) {
                best = Some((distance, handle.to_owned()));
            }
        };
        if tool == "rotate" {
            for (label, axis) in axes {
                let (u, v) = axis_plane_basis(axis);
                let (u, v) = (turn * u, turn * v);
                let mut previous = None;
                for step in 0..=64 {
                    let angle = std::f32::consts::TAU * step as f32 / 64.0;
                    let world = pivot + (u * angle.cos() + v * angle.sin()) * length * 0.78;
                    let current = self
                        .camera
                        .project(world, rectangle)
                        .map(|value| value.screen);
                    if let (Some(a), Some(b)) = (previous, current) {
                        consider(screen_segment_distance(point, a, b), label);
                    }
                    previous = current;
                }
            }
            return best.map(|(_, handle)| handle);
        }
        for (label, axis) in axes {
            if let Some(end) = self
                .camera
                .project(pivot + turn * axis * length, rectangle)
                .map(|value| value.screen)
            {
                consider(screen_segment_distance(point, pivot_screen, end), label);
            }
        }
        if tool == "move" {
            for (label, first, second) in [
                ("xy", Vec3::X, Vec3::Y),
                ("xz", Vec3::X, Vec3::Z),
                ("yz", Vec3::Y, Vec3::Z),
            ] {
                let center = pivot + turn * (first + second) * length * 0.28;
                if let Some(projected) = self.camera.project(center, rectangle) {
                    consider(projected.screen.distance(point), label);
                }
            }
        }
        best.map(|(_, handle)| handle)
    }

    fn logical_viewport_rect(&self) -> Rect {
        let rectangle = self.viewport_rect();
        let scale = self.ui_scale().max(1.0e-6);
        Rect::from_min_size(
            Pos2::ZERO,
            EguiVec2::new(rectangle.width() / scale, rectangle.height() / scale),
        )
    }

    fn navigator_view_at(&self, point: Vec2) -> Option<StandardView> {
        if self.icon_capture || self.viewport_shading_hud.popover_open {
            return None;
        }
        let scale = self.ui_scale().max(1.0e-6);
        crate::cdmw_ui::camera_navigator::view_at(
            &self.camera,
            point / scale,
            self.logical_viewport_rect(),
        )
    }

    fn navigator_hit(&self, point: Vec2) -> bool {
        if self.icon_capture || self.viewport_shading_hud.popover_open {
            return false;
        }
        let scale = self.ui_scale().max(1.0e-6);
        crate::cdmw_ui::camera_navigator::hit(point / scale, self.logical_viewport_rect())
    }

    fn placement_payload(&self) -> Value {
        self.state
            .scene
            .get("placement")
            .cloned()
            .unwrap_or_else(|| {
                json!({
                    "translation": [0.0, 0.0, 0.0],
                    "rotation_degrees": [0.0, 0.0, 0.0],
                    "scale": [1.0, 1.0, 1.0],
                })
            })
    }

    /// How the placement's own axes stand in the view.
    fn placement_turn(&self) -> Quat {
        crate::preview_geometry::upright_turn(&self.state.scene)
    }

    fn emit_gizmo(&self, phase: &str, tool: &str, handle: &str, placement: &Value) {
        self.bridge.send(json!({
            "event": "placement_transform_request",
            "placement": placement,
            "placement_phase": phase,
            "gizmo_tool": tool,
            "gizmo_handle": handle,
        }));
    }

    fn begin_gizmo_drag(&mut self, point: Vec2) -> bool {
        let Some(handle) = self.gizmo_handle_at(point) else {
            return false;
        };
        let tool = self.gizmo_tool();
        let start_placement = self.placement_payload();
        let start_pivot = vec3_value(self.state.scene.get("placement_pivot"), Vec3::ZERO);
        let Some(start_anchor) = self.scene_view().gizmo_anchor() else {
            return false;
        };
        self.emit_gizmo("begin", &tool, &handle, &start_placement);
        self.gizmo_drag = Some(GizmoDrag {
            tool,
            handle,
            start_pointer: point,
            start_placement,
            start_model_matrix: matrix_from_protocol(
                self.state.scene["roles"]["editable"].get("model_matrix"),
            ),
            start_pivot,
            start_anchor,
        });
        true
    }

    fn cancel_gesture(&mut self) {
        self.pending_gizmo_update = None;
        if let Some(drag) = self.gizmo_drag.take() {
            self.scene_revision = self.scene_revision.saturating_add(1);
            self.state.scene["placement"] = drag.start_placement.clone();
            self.state.scene["placement_pivot"] = json!(drag.start_pivot.to_array());
            self.state.scene["roles"]["editable"]["model_matrix"] =
                json!(drag.start_model_matrix.to_cols_array());
            if self.snapshot_scene_roles.is_some() {
                if let Some(renderer) = &mut self.renderer {
                    let _ = renderer
                        .set_scene_transform(role_model_matrix(&self.state.scene, "editable"));
                }
            } else {
                self.refresh_visible_snapshot();
            }
            self.emit_gizmo("cancel", &drag.tool, &drag.handle, &drag.start_placement);
        }
        self.navigator_drag = None;
        self.hovered_navigator = (false, None);
        self.orbiting = false;
        self.panning = false;
        self.left_camera_drag = false;
        self.right_press = None;
        self.hovered_gizmo_handle = None;
    }

    fn camera_drag(&mut self, delta: Vec2) {
        let quality = &self.state.presentation["display"]["quality"];
        if self.orbiting {
            let sensitivity = quality_number(quality, "orbit_sensitivity", 0.22, 0.001, 10.0)
                .to_radians()
                / 0.008;
            let x = if quality["invert_orbit_x"].as_bool() == Some(true) {
                -1.0
            } else {
                1.0
            };
            let y = if quality["invert_orbit_y"].as_bool() == Some(true) {
                -1.0
            } else {
                1.0
            };
            self.camera.orbit(delta * Vec2::new(x, y) * sensitivity);
        }
        if self.panning {
            let sensitivity = quality["pan_sensitivity"]
                .as_f64()
                .unwrap_or(0.60)
                .clamp(0.001, 10.0) as f32
                / 0.60;
            let x = if quality["invert_pan_x"].as_bool() == Some(true) {
                -1.0
            } else {
                1.0
            };
            let y = if quality["invert_pan_y"].as_bool() == Some(true) {
                -1.0
            } else {
                1.0
            };
            self.camera
                .pan(delta * Vec2::new(x, y) * sensitivity, self.viewport_rect());
        }
    }

    fn update_gizmo_drag(&mut self, point: Vec2, phase: &str) -> bool {
        let Some(drag) = self.gizmo_drag.clone() else {
            return false;
        };
        let delta = point - drag.start_pointer;
        let mut placement = drag.start_placement.clone();
        let pivot = drag.start_anchor;
        match drag.tool.as_str() {
            "rotate" => {
                let start = vec3_value(placement.get("rotation_degrees"), Vec3::ZERO);
                let amount = (delta.x - delta.y) * 0.22;
                let axis = handle_axis(&drag.handle).unwrap_or(Vec3::Z);
                let degrees = axis * amount;
                placement["rotation_degrees"] = json!((start + degrees).to_array());
            }
            "scale" => {
                let start = vec3_value(
                    placement
                        .get("scale")
                        .or_else(|| placement.get("scale_xyz")),
                    Vec3::ONE,
                );
                let factor = (delta.x - delta.y).mul_add(0.006, 1.0).clamp(0.01, 100.0);
                let scale_delta = match drag.handle.as_str() {
                    "x" => Vec3::new(factor, 1.0, 1.0),
                    "y" => Vec3::new(1.0, factor, 1.0),
                    "z" => Vec3::new(1.0, 1.0, factor),
                    _ => Vec3::splat(factor),
                };
                placement["scale"] = json!((start * scale_delta).to_array());
            }
            _ => {
                let start = vec3_value(placement.get("translation"), Vec3::ZERO);
                let turn = self.placement_turn();
                let movement = match drag.handle.as_str() {
                    "x" | "y" | "z" => self.camera.axis_drag_delta(
                        turn * handle_axis(&drag.handle).unwrap_or(Vec3::X),
                        pivot,
                        delta,
                        self.viewport_rect(),
                    ),
                    "xy" | "xz" | "yz" => {
                        let normal = match drag.handle.as_str() {
                            "xy" => Vec3::Z,
                            "xz" => Vec3::Y,
                            _ => Vec3::X,
                        };
                        self.camera.plane_drag_delta(
                            turn * normal,
                            pivot,
                            drag.start_pointer,
                            point,
                            self.viewport_rect(),
                        )
                    }
                    _ => self
                        .camera
                        .screen_delta_to_world(delta, self.viewport_rect()),
                };
                // The view moves the model as it stands; the numbers keep the item's own axes.
                let movement = turn.inverse() * movement;
                placement["translation"] = json!((start + movement).to_array());
            }
        }
        let (model_matrix, pivot) = placed_scene(&self.state.scene, &placement);
        if let Some(scene) = self.state.scene.as_object_mut() {
            scene.insert("placement".to_owned(), placement.clone());
            scene.insert("placement_pivot".to_owned(), json!(pivot.to_array()));
            if let Some(editable) = scene
                .get_mut("roles")
                .and_then(Value::as_object_mut)
                .and_then(|roles| roles.get_mut("editable"))
                .and_then(Value::as_object_mut)
            {
                editable.insert(
                    "model_matrix".to_owned(),
                    json!(model_matrix.to_cols_array()),
                );
            }
        }
        self.scene_revision = self.scene_revision.saturating_add(1);
        if self.snapshot_scene_roles.is_some() {
            if let Some(renderer) = &mut self.renderer {
                let _ =
                    renderer.set_scene_transform(role_model_matrix(&self.state.scene, "editable"));
            }
        } else {
            self.refresh_visible_snapshot();
        }
        if phase == "end" {
            self.pending_gizmo_update = None;
            self.emit_gizmo("end", &drag.tool, &drag.handle, &placement);
        } else {
            self.pending_gizmo_update = Some(PendingGizmoUpdate {
                tool: drag.tool,
                handle: drag.handle,
                placement,
            });
        }
        true
    }

    #[cfg(test)]
    pub(crate) fn render_effect_capture_for_test(
        &mut self,
        time: f32,
        backdrop: &str,
        width: u32,
        height: u32,
        out_path: &Path,
    ) -> Result<()> {
        while self.texture_uploads.pending {
            self.advance_texture_uploads().map_err(anyhow::Error::msg)?;
        }
        if !self.state.presentation.is_object() {
            self.state.presentation = json!({});
        }
        if let Some(display) = self.state.presentation.as_object_mut().and_then(|root| {
            root.entry("display")
                .or_insert_with(|| json!({}))
                .as_object_mut()
        }) {
            display.insert("effect_backdrop".into(), json!(backdrop));
            if backdrop.eq_ignore_ascii_case("studio") {
                display.insert("viewport_background_color".into(), json!("#33353A"));
            } else {
                display.remove("viewport_background_color");
            }
            display.insert("hidden_submeshes".into(), json!([1]));
            display.insert("effect_particles_visible".into(), json!(true));
            display.insert("effect_ground_visible".into(), json!(true));
            display.insert(
                "effect_emitter_light".into(),
                json!({"enabled": true, "intensity": 1.0}),
            );
        }
        self.apply_material_parameters()
            .map_err(anyhow::Error::msg)?;
        self.apply_presentation(false);
        self.apply_overlays();
        let rectangle = Rect::from_min_size(Pos2::ZERO, EguiVec2::new(width as f32, height as f32));
        // Frame tightly around the held item + upper torso so reach-cage bounds
        // (e.g. 507 m in Torch 4) do not push the camera hundreds of meters out.
        self.camera.frame_explicit_bounds_in_viewport(
            Vec3::new(-0.9, -0.6, -0.9),
            Vec3::new(0.9, 1.4, 0.9),
            rectangle,
        );
        self.refresh_scene_overlays_for_capture(time, true);
        let matrix = self.camera.view_projection(rectangle);
        let right = self.camera.right();
        let up = self.camera.up();
        let renderer = self
            .renderer
            .as_mut()
            .context("Preview renderer is unavailable")?;
        renderer.set_view_mode(drawn_view_mode(self.view_mode, self.icon_capture));
        renderer.set_camera_with_basis(matrix, right, up);
        if let Some(parent) = out_path.parent() {
            fs::create_dir_all(parent)?;
        }
        renderer
            .capture_frame(width, height, None)
            .map_err(|e| anyhow::anyhow!(e.to_string()))?
            .write(out_path)
            .map_err(|e| anyhow::anyhow!(e.to_string()))?;
        Ok(())
    }
}

impl ApplicationHandler for PreviewApplication {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        if self.window.is_some() {
            return;
        }
        let attributes = match cdmw_win32_embed::with_parent_window(
            WindowAttributes::default()
                .with_title("CDMW — Preview")
                .with_decorations(false)
                .with_visible(false),
            self.parent_hwnd,
        ) {
            Ok(attributes) => attributes,
            Err(error) => {
                self.bridge
                    .send(json!({"event": "error", "error": error.to_string()}));
                self.exit_requested = true;
                return;
            }
        };
        let window = match event_loop.create_window(attributes) {
            Ok(window) => Arc::new(window),
            Err(error) => {
                self.bridge
                    .send(json!({"event": "error", "error": error.to_string()}));
                self.exit_requested = true;
                return;
            }
        };
        // Retain the hidden window on GPU failure. The paused helper can deliver
        // renderer_failed and wait for Close/Retry without another resumed init.
        self.window = Some(window.clone());
        let renderer = match self.make_renderer(window.clone()) {
            Ok(renderer) => renderer,
            Err(error) => {
                self.renderer_failed(error.to_string());
                return;
            }
        };
        let adapter = renderer.adapter_report().name;
        self.renderer = Some(renderer);
        if !self.visible {
            self.renderer_idle.pause(Instant::now());
        }
        self.reset_egui_hud();
        self.ensure_egui_hud(&window);
        if let Err(error) = self.configure_renderer() {
            self.renderer_failed(error);
            return;
        }
        self.reupload_custom_hdri();
        let has_explicit_camera = self.state.presentation.get("camera").is_some();
        self.apply_presentation(has_explicit_camera);
        if !has_explicit_camera {
            // The package was opened before the native child had its real
            // dimensions. Refit the semantic view once against that viewport.
            self.apply_canonical_view(false);
        }
        let child_hwnd = cdmw_win32_embed::window_hwnd(window.as_ref()).unwrap_or(0);
        self.bridge.announce(child_hwnd, self.parent_hwnd, &adapter);
        if self.visible {
            window.request_redraw();
        }
    }

    fn window_event(
        &mut self,
        event_loop: &ActiveEventLoop,
        window_id: WindowId,
        event: WindowEvent,
    ) {
        let Some(window) = self
            .window
            .as_ref()
            .filter(|window| window.id() == window_id)
            .cloned()
        else {
            return;
        };
        if self.parent_hwnd != 0
            && matches!(
                event,
                WindowEvent::MouseInput {
                    state: ElementState::Pressed,
                    ..
                }
            )
        {
            let _ = cdmw_win32_embed::focus_child_window(&window);
        }
        let egui_response = if !self.icon_capture {
            self.egui_state
                .as_mut()
                .map(|state| state.on_window_event(&window, &event))
        } else {
            None
        };
        let egui_consumed = egui_response.as_ref().is_some_and(|res| res.consumed);
        if preview_egui_event_wants_redraw(
            self.visible,
            egui_response.as_ref().is_some_and(|res| res.repaint),
            &event,
        ) {
            window.request_redraw();
        }
        let pointer_over_hud = !self.icon_capture
            && self
                .viewport_shading_hud
                .pointer_over_hud(&self.egui_context);
        let active_viewport_drag = self.orbiting
            || self.panning
            || self.left_camera_drag
            || self.navigator_drag.is_some()
            || self.gizmo_drag.is_some();
        match event {
            WindowEvent::ModifiersChanged(modifiers) => self.modifiers = modifiers.state(),
            WindowEvent::CloseRequested => self.exit_requested = true,
            WindowEvent::Focused(false) => {
                self.cancel_gesture();
                if self.visible {
                    window.request_redraw();
                }
            }
            WindowEvent::KeyboardInput { event, .. }
                if event.state == ElementState::Pressed
                    && event.logical_key == Key::Named(NamedKey::Escape) =>
            {
                if !self.icon_capture && self.viewport_shading_hud.popover_open {
                    self.viewport_shading_hud.popover_open = false;
                } else {
                    self.cancel_gesture();
                }
                window.request_redraw();
            }
            WindowEvent::Resized(size) => {
                self.cancel_gesture();
                if let Some(renderer) = &mut self.renderer {
                    renderer.resize(size);
                }
                self.keep_framed();
                if self.visible {
                    window.request_redraw();
                }
            }
            WindowEvent::CursorMoved { position, .. } => {
                let current = Vec2::new(position.x as f32, position.y as f32);
                if (egui_consumed || pointer_over_hud) && !active_viewport_drag {
                    self.pointer = Some(current);
                    return;
                }
                if let Some(mut drag) = self.navigator_drag.take() {
                    let delta = current - drag.last_pointer;
                    if delta.length_squared() > 0.0 {
                        self.camera.orbit(delta);
                        drag.moved |= current.distance(drag.start_pointer) > 4.0 * self.ui_scale();
                    }
                    drag.last_pointer = current;
                    self.navigator_drag = Some(drag);
                    self.pointer = Some(current);
                    window.request_redraw();
                    return;
                }
                if self.gizmo_drag.is_some() && self.update_gizmo_drag(current, "update") {
                    self.pointer = Some(current);
                    window.request_redraw();
                    return;
                }
                if let Some(previous) = self.pointer {
                    let delta = current - previous;
                    self.camera_drag(delta);
                    if self.orbiting || self.panning {
                        window.request_redraw();
                    }
                }
                self.pointer = Some(current);
                if !self.orbiting && !self.panning {
                    let hovered = self.gizmo_handle_at(current);
                    if hovered != self.hovered_gizmo_handle {
                        self.hovered_gizmo_handle = hovered;
                        window.request_redraw();
                    }
                    let nav_hover = (self.navigator_hit(current), self.navigator_view_at(current));
                    if nav_hover != self.hovered_navigator {
                        self.hovered_navigator = nav_hover;
                        window.request_redraw();
                    }
                }
                if self.part_picking_enabled() && !self.orbiting && !self.panning {
                    let part = self.pick_part(current);
                    if part != self.hovered_part {
                        self.hovered_part = part;
                        self.emit_part_pick("hover", current, part);
                    }
                }
            }
            WindowEvent::MouseInput { state, button, .. } => match (state, button) {
                (ElementState::Pressed, _) if egui_consumed || pointer_over_hud => {
                    window.request_redraw();
                }
                (ElementState::Pressed, MouseButton::Left) => {
                    let quality = &self.state.presentation["display"]["quality"];
                    let pan = camera_modifier_matches(
                        quality["camera_pan_modifier"].as_str().unwrap_or("shift"),
                        self.modifiers,
                    );
                    let orbit = camera_modifier_matches(
                        quality["camera_orbit_modifier"]
                            .as_str()
                            .unwrap_or("alt_or_ctrl"),
                        self.modifiers,
                    );
                    if pan || orbit {
                        self.panning = pan;
                        self.orbiting = !pan && orbit;
                        self.left_camera_drag = true;
                    } else if let Some(point) = self.pointer
                        && self.navigator_hit(point)
                    {
                        self.navigator_drag = Some(NavigatorDrag {
                            start_pointer: point,
                            last_pointer: point,
                            moved: false,
                        });
                        window.request_redraw();
                    } else if let Some(point) = self.pointer
                        && self.begin_gizmo_drag(point)
                    {
                        window.request_redraw();
                    } else if self.part_picking_enabled()
                        && let Some(point) = self.pointer
                    {
                        self.emit_part_pick("select", point, self.pick_part(point));
                    }
                }
                (ElementState::Released, MouseButton::Left) => {
                    if self.left_camera_drag {
                        self.left_camera_drag = false;
                        self.panning = false;
                        self.orbiting = false;
                        self.emit_view_state("camera");
                    } else if let Some(drag) = self.navigator_drag.take() {
                        if !drag.moved
                            && let Some(point) = self.pointer
                            && let Some(view) = self.navigator_view_at(point)
                        {
                            self.camera.set_standard_view(view);
                            self.emit_view_state("navigator_snap");
                        } else {
                            self.emit_view_state("navigator_orbit");
                        }
                        window.request_redraw();
                    } else if let Some(point) = self.pointer
                        && self.update_gizmo_drag(point, "end")
                    {
                        self.gizmo_drag = None;
                        window.request_redraw();
                    }
                }
                (ElementState::Pressed, MouseButton::Right) => {
                    let binding =
                        self.state.presentation["display"]["quality"]["camera_right_drag"]
                            .as_str()
                            .unwrap_or("pan");
                    self.orbiting = binding == "orbit";
                    self.panning = binding == "pan";
                    self.right_press = self.pointer;
                }
                (ElementState::Released, MouseButton::Right) => {
                    let had_press = self.orbiting || self.panning || self.right_press.is_some();
                    self.orbiting = false;
                    self.panning = false;
                    let context_click = self
                        .right_press
                        .zip(self.pointer)
                        .is_some_and(|(start, end)| start.distance(end) <= 4.0);
                    self.right_press = None;
                    if had_press {
                        if context_click && self.part_picking_enabled() {
                            if let Some(point) = self.pointer {
                                self.emit_part_pick("context", point, self.pick_part(point));
                            }
                        } else {
                            self.emit_view_state("orbit");
                        }
                    }
                }
                (ElementState::Pressed, MouseButton::Middle) => {
                    let binding =
                        self.state.presentation["display"]["quality"]["camera_middle_drag"]
                            .as_str()
                            .unwrap_or("pan");
                    self.orbiting = binding == "orbit";
                    self.panning = binding == "pan";
                }
                (ElementState::Released, MouseButton::Middle) if self.panning || self.orbiting => {
                    self.panning = false;
                    self.orbiting = false;
                    self.emit_view_state("pan");
                }
                _ => {}
            },
            WindowEvent::CursorLeft { .. } => {
                // A drag that leaves the view still ends when the button is let go: where it was.
                if self.gizmo_drag.is_none() {
                    self.pointer = None;
                }
                if self.hovered_navigator != (false, None) {
                    self.hovered_navigator = (false, None);
                    if self.visible {
                        window.request_redraw();
                    }
                }
            }
            WindowEvent::MouseWheel { delta, .. } => {
                if egui_consumed || pointer_over_hud {
                    window.request_redraw();
                    return;
                }
                let amount = match delta {
                    MouseScrollDelta::LineDelta(_, y) => y * 120.0,
                    MouseScrollDelta::PixelDelta(position) => position.y as f32,
                };
                if let Some(point) = self.pointer {
                    self.camera.zoom_at(amount, point, self.viewport_rect());
                } else {
                    self.camera.zoom(amount);
                }
                self.emit_view_state("zoom");
                window.request_redraw();
            }
            WindowEvent::RedrawRequested => {
                if !self.visible {
                    return;
                }
                if let Some(pending) = self.pending_gizmo_update.take() {
                    self.emit_gizmo("update", &pending.tool, &pending.handle, &pending.placement);
                }
                let effect_time = self.effect_time();
                self.refresh_scene_overlays(effect_time);
                let mut hud_browse = false;
                let mut hud_clear = false;
                let mut hud_view_mode_changed = false;
                let mut hud_changed = false;
                let mut egui_repaint_delay = None;
                let egui_frame = if !self.icon_capture && self.renderer.is_some() {
                    self.ensure_egui_hud(&window);
                    self.sync_egui_theme_and_localization();
                    if let Some(state) = &mut self.egui_state {
                        let mut raw_input = state.take_egui_input(&window);
                        if self.parent_hwnd != 0
                            && let Ok(focused) = cdmw_win32_embed::has_keyboard_focus(&window)
                        {
                            raw_input.focused = focused;
                            if let Some(viewport) =
                                raw_input.viewports.get_mut(&egui::ViewportId::ROOT)
                            {
                                viewport.focused = Some(focused);
                            }
                            raw_input
                                .events
                                .retain(|item| !matches!(item, egui::Event::WindowFocused(_)));
                        }
                        let custom_label = self
                            .custom_hdri_path
                            .as_deref()
                            .and_then(|path| path.file_name())
                            .and_then(|name| name.to_str())
                            .map(str::to_owned);
                        let custom_preview = self.custom_hdri_preview.as_ref().map(|preview| {
                            (
                                preview.revision,
                                preview.rgba8.as_slice(),
                                preview.sphere_size,
                            )
                        });
                        let context = self.egui_context.clone();
                        let full_output = context.run_ui(raw_input, |ui| {
                            let _language = crate::localization::enter(ui.ctx());
                            let hud_rect = ui.ctx().input(|input| input.viewport_rect());
                            let res = self.viewport_shading_hud.draw(
                                ui.ctx(),
                                hud_rect,
                                ViewportShadingState {
                                    view_mode: self.view_mode,
                                    lighting_preset: &mut self.lighting_preset,
                                    studio_look: &mut self.studio_look,
                                    lighting_depth: &mut self.lighting_depth,
                                    ground_visible: &mut self.ground_visible,
                                    ground_grid: &mut self.ground_grid,
                                    textured_available: true,
                                    textured_reason: "",
                                    custom_hdri_label: custom_label.as_deref(),
                                    custom_hdri_preview: custom_preview,
                                    custom_hdri_error: self.custom_hdri_error.as_deref(),
                                },
                            );
                            if let Some(mode) = res.new_view_mode {
                                self.view_mode = mode;
                                hud_view_mode_changed = true;
                            }
                            let nav_hover = if self.viewport_shading_hud.popover_open
                                || self.viewport_shading_hud.pointer_over_hud(ui.ctx())
                            {
                                None
                            } else {
                                ui.ctx()
                                    .input(|input| input.pointer.hover_pos())
                                    .map(|point| Vec2::new(point.x, point.y))
                            };
                            let nav_painter = ui.ctx().layer_painter(egui::LayerId::new(
                                egui::Order::Background,
                                egui::Id::new("cdmw_preview_camera_navigator"),
                            ));
                            crate::cdmw_ui::camera_navigator::paint(
                                &nav_painter,
                                &self.camera,
                                hud_rect,
                                nav_hover,
                                self.navigator_drag.is_some(),
                            );
                            hud_changed = res.changed;
                            hud_browse = res.browse_custom_hdri;
                            hud_clear = res.clear_custom_hdri;
                        });
                        egui_repaint_delay = full_output
                            .viewport_output
                            .get(&egui::ViewportId::ROOT)
                            .map(|output| output.repaint_delay);
                        self.pending_egui_textures
                            .append(full_output.textures_delta);
                        state.handle_platform_output_with_event_loop(
                            &window,
                            event_loop,
                            full_output.platform_output,
                        );
                        let paint_jobs =
                            context.tessellate(full_output.shapes, full_output.pixels_per_point);
                        Some((paint_jobs, full_output.pixels_per_point))
                    } else {
                        None
                    }
                } else {
                    None
                };
                if hud_changed || hud_view_mode_changed {
                    self.sync_hud_presentation_state(hud_view_mode_changed);
                }
                let camera = self.camera.view_projection(self.viewport_rect());
                if let Some(renderer) = &mut self.renderer {
                    renderer.set_material_time(effect_time);
                    renderer.set_view_mode(drawn_view_mode(self.view_mode, self.icon_capture));
                    renderer.set_lighting_preset(self.lighting_preset);
                    renderer.set_studio_look_settings(self.studio_look);
                    renderer.set_lighting_depth_settings(self.lighting_depth);
                    renderer
                        .set_ground(self.ground_visible && !self.icon_capture, self.ground_grid);
                    renderer.set_camera_with_basis(camera, self.camera.right(), self.camera.up());
                    renderer.set_mesh_viewport(None);
                    let render_result = if let Some((paint_jobs, pixels_per_point)) = &egui_frame {
                        crate::render_pending_egui_textures(
                            &mut self.pending_egui_textures,
                            |textures| {
                                renderer.render_egui(paint_jobs, textures, *pixels_per_point)
                            },
                        )
                    } else {
                        renderer.render()
                    };
                    match render_result {
                        Ok(()) => {
                            self.render_failures = 0;
                            self.next_frame = None;
                        }
                        Err(error) => {
                            match preview_render_failure(&error, &mut self.render_failures) {
                                PreviewRenderFailure::WaitForRedraw => {
                                    // A covered/minimized surface is healthy. Wait for
                                    // an external redraw instead of animating behind it.
                                    self.next_frame = None;
                                    return;
                                }
                                PreviewRenderFailure::RetrySurface => {
                                    self.next_frame =
                                        Some(Instant::now() + Duration::from_millis(50));
                                }
                                PreviewRenderFailure::RecoverGpu => {
                                    self.recover_gpu(error.to_string())
                                }
                                PreviewRenderFailure::Failed => {
                                    self.renderer_failed(error.to_string())
                                }
                            }
                        }
                    }
                }
                if hud_browse {
                    self.browse_custom_hdri();
                    window.request_redraw();
                } else if hud_clear {
                    self.clear_custom_hdri();
                    window.request_redraw();
                }
                if self.render_failures == 0
                    && self.state.needs_animated_frame(
                        self.visible,
                        self.renderer
                            .as_ref()
                            .is_some_and(WindowRenderer::has_material_animation),
                    )
                {
                    self.next_frame = Some(Instant::now() + Duration::from_millis(16));
                }
                if self.render_failures == 0
                    && let Some(delay) = egui_repaint_delay
                {
                    schedule_preview_egui_repaint(&mut self.next_frame, delay, Instant::now());
                }
                if self.render_failures == 0
                    && let Err(error) = self.advance_texture_uploads()
                {
                    self.recover_gpu(error);
                }
            }
            _ => {}
        }
        if self.exit_requested {
            self.exit_loop(event_loop);
        }
    }

    fn about_to_wait(&mut self, event_loop: &ActiveEventLoop) {
        let changed = self.poll_bridge() | self.poll_package_loads();
        self.poll_captures();
        if self.lent {
            // The edit state draws and sets the wait; only messages and loads run here.
            if self.exit_requested {
                self.exit_loop(event_loop);
            }
            return;
        }
        let now = Instant::now();
        if self.renderer_idle.take_due(now) {
            // The surface and the scene go; the device stays for every other
            // window, and keeps only what its retained list allows (8.8 cause 2).
            self.renderer = None;
            self.reset_egui_hud();
            if let Some(gpu) = self.device.get() {
                gpu.trim_retained();
            }
        }
        self.drop_idle_capture_pool(now);
        if self.gpu_recovery.take_due(Instant::now()) && self.visible {
            match self.restore_renderer() {
                Ok(()) => {
                    if let Some(window) = &self.window {
                        window.request_redraw();
                    }
                }
                Err(error) => self.renderer_failed(error),
            }
        }
        if changed
            && self.visible
            && let Some(window) = &self.window
        {
            window.request_redraw();
        }
        if let Some(deadline) = self.next_frame
            && Instant::now() >= deadline
        {
            self.next_frame = None;
            if self.visible
                && let Some(window) = &self.window
            {
                window.request_redraw();
            } else if let Err(error) = self.advance_texture_uploads() {
                self.recover_gpu(error);
            }
        }
        self.poll_captures();
        event_loop.set_control_flow(
            self.next_frame
                .into_iter()
                .chain(self.gpu_recovery.deadline())
                .chain(self.renderer_idle.release_at)
                .chain(
                    self.captures_idle_since
                        .map(|since| since + CAPTURE_POOL_IDLE),
                )
                .min()
                .map_or(ControlFlow::Wait, ControlFlow::WaitUntil),
        );
        if self.exit_requested && !self.secondary {
            // winit 0.30 on Windows prepares AboutToWait before entering its
            // OS wait. Make this final wait nonblocking when closing hidden.
            event_loop.set_control_flow(ControlFlow::Poll);
            event_loop.exit();
        }
    }
}

/// Gate egui event-driven redraws on preview visibility and ignore `RedrawRequested`,
/// because `egui-winit` returns `repaint = true` for `RedrawRequested` itself.
fn preview_egui_event_wants_redraw(visible: bool, repaint: bool, event: &WindowEvent) -> bool {
    visible && crate::egui_event_wants_redraw(repaint, event)
}

/// Schedule egui's timed or immediate (`Duration::ZERO` paced at 60 Hz) repaint on `next_frame`.
fn schedule_preview_egui_repaint(next_frame: &mut Option<Instant>, delay: Duration, now: Instant) {
    let deadline = if delay.is_zero() {
        now.checked_add(Duration::from_millis(16))
    } else {
        crate::egui_repaint_deadline(delay, now)
    };
    if let Some(deadline) = deadline {
        *next_frame = Some(match *next_frame {
            Some(existing) => existing.min(deadline),
            None => deadline,
        });
    }
}

fn apply_preview_material_parameters(
    renderer: Option<&mut WindowRenderer>,
    presentations: &[SessionMaterialPresentation],
    parameters: &Value,
    lod_count: usize,
    lod: usize,
) -> Result<(), String> {
    let mut authored = Vec::new();
    let mut overrides = Vec::new();
    for presentation in presentations {
        let ownership = presentation_ownership(presentation, lod_count);
        authored.push((cdmw_material_preview_factors(presentation), ownership));
    }
    for group in parameters
        .get("groups")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        let indices = group
            .get("source_submesh_indices")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_u64)
            .filter_map(|value| u32::try_from(value).ok())
            .collect::<Vec<_>>();
        if indices.is_empty() {
            continue;
        }
        let ownership = vec![indices; lod_count];
        let factors = MaterialPreviewFactors {
            roughness: optional_f32(group, "roughness"),
            metalness: optional_f32(group, "metalness"),
            specular: optional_f32(group, "specular"),
            height_scale: optional_f32(group, "height_scale"),
            base_tint_strength: optional_f32(group, "base_tint_strength"),
            texture_tint: color3(group.get("texture_tint")),
            glow_surface_color: match group
                .get("glow_surface_color")
                .filter(|value| !value.is_null())
            {
                Some(value) => Some(
                    serde_json::from_value::<[f32; 3]>(value.clone())
                        .map_err(|_| "Glow surface color requires three numbers".to_owned())?,
                ),
                None => None,
            },
            emissive_color: color3(group.get("emissive_color")),
            emissive_intensity: optional_f32(group, "emissive_intensity"),
            emission_reveal: match group.get("emission_reveal").filter(|v| !v.is_null()) {
                Some(value) => Some(
                    serde_json::from_value::<[f32; 4]>(value.clone())
                        .map_err(|_| "RGB glow reveal requires four numbers".to_owned())?,
                ),
                None => None,
            },
            shader_controls: match group.get("shader_controls") {
                Some(Value::Null) => Some([0.0; 32]),
                Some(value) => Some(
                    serde_json::from_value::<[f32; 32]>(value.clone())
                        .map_err(|_| "Shader controls require 32 numbers".to_owned())?,
                ),
                None => None,
            },
            emission_animation: match group.get("emission_animation").filter(|v| !v.is_null()) {
                Some(value) => Some(
                    serde_json::from_value::<[f32; 4]>(value.clone())
                        .map_err(|_| "Emission animation requires four numbers".to_owned())?,
                ),
                None => None,
            },
            translucency: match group.get("translucency").filter(|value| !value.is_null()) {
                Some(value) => Some(serde_json::from_value::<[f32; 2]>(value.clone()).map_err(
                    |_| "Translucency requires thickness and extinction numbers".to_owned(),
                )?),
                None => None,
            },
            translucency_surface: match group
                .get("translucency_surface")
                .filter(|value| !value.is_null())
            {
                Some(value) => Some(
                    serde_json::from_value::<[Option<f32>; 2]>(value.clone()).map_err(|_| {
                        "Translucent surface requires roughness and metallic numbers or null"
                            .to_owned()
                    })?,
                ),
                None => None,
            },
            ..MaterialPreviewFactors::default()
        };
        if factors != MaterialPreviewFactors::default() {
            overrides.push((factors, ownership));
        }
    }
    // Validate CPU state even while hidden or recovering. Accepted parameters
    // stay authoritative and are replayed when the renderer is restored.
    let factors = cdmw_render_wgpu::preview_material_factors(&authored, &overrides, lod)
        .map_err(|e| e.to_string())?;
    if let Some(renderer) = renderer {
        renderer
            .replace_material_factors(&factors, lod)
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn quality_number(quality: &Value, key: &str, default: f32, min: f32, max: f32) -> f32 {
    quality
        .get(key)
        .and_then(Value::as_f64)
        .map(|v| v as f32)
        .filter(|v| v.is_finite())
        .unwrap_or(default)
        .clamp(min, max)
}

fn camera_modifier_matches(binding: &str, modifiers: ModifiersState) -> bool {
    match binding {
        "shift" => modifiers.shift_key(),
        "ctrl" => modifiers.control_key(),
        "alt" => modifiers.alt_key(),
        "alt_or_ctrl" => modifiers.alt_key() || modifiers.control_key(),
        _ => false,
    }
}

fn merge_value(target: &mut Value, source: &Value) {
    if !target.is_object() {
        *target = Value::Object(Map::new());
    }
    let Some(target) = target.as_object_mut() else {
        return;
    };
    let Some(source) = source.as_object() else {
        return;
    };
    for (key, value) in source {
        if matches!(
            key.as_str(),
            "event" | "request_id" | "session_id" | "process_generation" | "protocol_version"
        ) {
            continue;
        }
        if value.is_object() && target.get(key).is_some_and(Value::is_object) {
            if let Some(existing) = target.get_mut(key) {
                merge_value(existing, value);
            }
        } else {
            target.insert(key.clone(), value.clone());
        }
    }
}

fn matrix_from_protocol(value: Option<&Value>) -> Mat4 {
    let Some(values) = value.and_then(Value::as_array) else {
        return Mat4::IDENTITY;
    };
    if values.len() != 16 {
        return Mat4::IDENTITY;
    }
    let mut matrix = [0.0_f32; 16];
    for (target, value) in matrix.iter_mut().zip(values) {
        let Some(component) = value.as_f64().map(|value| value as f32) else {
            return Mat4::IDENTITY;
        };
        if !component.is_finite() {
            return Mat4::IDENTITY;
        }
        *target = component;
    }
    // The Archive Preview protocol uses System.Numerics row vectors and a
    // row-major wire representation.  Interpreting those same 16 values as
    // glam columns is the required transpose for column-vector rendering.
    Mat4::from_cols_array(&matrix)
}

/// Where a role stands in the view: its own matrix, turned upright with the scene.
pub(crate) fn role_model_matrix(scene: &Value, role: &str) -> Mat4 {
    let authored = matrix_from_protocol(
        scene
            .get("roles")
            .and_then(|roles| roles.get(role))
            .and_then(|role| role.get("model_matrix")),
    );
    Mat4::from_quat(crate::preview_geometry::upright_turn(scene)) * authored
}

fn vec3_value(value: Option<&Value>, fallback: Vec3) -> Vec3 {
    let Some(values) = value.and_then(Value::as_array) else {
        return fallback;
    };
    if values.len() < 3 {
        return fallback;
    }
    let result = Vec3::new(
        values[0].as_f64().unwrap_or(f64::from(fallback.x)) as f32,
        values[1].as_f64().unwrap_or(f64::from(fallback.y)) as f32,
        values[2].as_f64().unwrap_or(f64::from(fallback.z)) as f32,
    );
    if result.is_finite() { result } else { fallback }
}

fn json_index(value: &Value, key: &str) -> std::result::Result<usize, String> {
    value
        .get(key)
        .and_then(Value::as_u64)
        .and_then(|value| usize::try_from(value).ok())
        .ok_or_else(|| format!("{key} is missing or out of range"))
}

fn flattened_numbers(value: Option<&Value>) -> std::result::Result<Vec<f32>, String> {
    let Some(values) = value.and_then(Value::as_array) else {
        return Ok(Vec::new());
    };
    let mut result = Vec::new();
    for value in values {
        if let Some(row) = value.as_array() {
            for component in row {
                let number = component
                    .as_f64()
                    .ok_or_else(|| "numeric payload contains a non-number".to_owned())?
                    as f32;
                if !number.is_finite() {
                    return Err("numeric payload contains a non-finite value".to_owned());
                }
                result.push(number);
            }
        } else {
            let number = value
                .as_f64()
                .ok_or_else(|| "numeric payload contains a non-number".to_owned())?
                as f32;
            if !number.is_finite() {
                return Err("numeric payload contains a non-finite value".to_owned());
            }
            result.push(number);
        }
    }
    Ok(result)
}

fn descriptor_bytes(
    descriptor: &Value,
    components: usize,
    expected_kind: &str,
) -> std::result::Result<(Vec<u8>, usize, String), String> {
    let path = descriptor
        .get("path")
        .and_then(Value::as_str)
        .filter(|value| !value.trim().is_empty())
        .map(PathBuf::from)
        .ok_or_else(|| "binary descriptor path is missing".to_owned())?;
    let count = descriptor
        .get("count")
        .and_then(Value::as_u64)
        .and_then(|value| usize::try_from(value).ok())
        .ok_or_else(|| "binary descriptor count is missing".to_owned())?;
    let declared_components = descriptor
        .get("components")
        .and_then(Value::as_u64)
        .and_then(|value| usize::try_from(value).ok())
        .unwrap_or(components);
    if declared_components != components || count > 16_777_216 {
        return Err("binary descriptor dimensions exceed preview limits".to_owned());
    }
    let kind = descriptor
        .get("type")
        .and_then(Value::as_str)
        .unwrap_or(expected_kind)
        .to_ascii_lowercase();
    if kind != expected_kind && !(expected_kind == "f64" && kind == "f32") {
        return Err(format!("binary descriptor type {kind} is unsupported"));
    }
    let bytes_per_value = if kind == "f64" { 8 } else { 4 };
    let expected = count
        .checked_mul(components)
        .and_then(|value| value.checked_mul(bytes_per_value))
        .ok_or_else(|| "binary descriptor size overflows".to_owned())?;
    if expected > 256 * 1024 * 1024 {
        return Err("binary descriptor exceeds the 256 MiB preview limit".to_owned());
    }
    let metadata = fs::symlink_metadata(&path).map_err(|error| error.to_string())?;
    if !metadata.file_type().is_file() || metadata.file_type().is_symlink() {
        return Err("binary descriptor is not a regular file".to_owned());
    }
    if usize::try_from(metadata.len()).ok() != Some(expected) {
        return Err("binary descriptor byte length does not match its declaration".to_owned());
    }
    let bytes = fs::read(&path).map_err(|error| error.to_string())?;
    if descriptor
        .get("delete_after")
        .and_then(Value::as_bool)
        .unwrap_or(false)
    {
        let _ = fs::remove_file(path);
    }
    Ok((bytes, count, kind))
}

fn numeric_values(
    group: &Value,
    inline_key: &str,
    binary_key: &str,
    components: usize,
    kind: &str,
) -> std::result::Result<Vec<f32>, String> {
    if let Some(descriptor) = group.get(binary_key).filter(|value| value.is_object()) {
        let (bytes, count, actual_kind) = descriptor_bytes(descriptor, components, kind)?;
        let mut values = Vec::with_capacity(count.saturating_mul(components));
        if actual_kind == "f64" {
            for chunk in bytes.chunks_exact(8) {
                values.push(f64::from_le_bytes(chunk.try_into().unwrap_or([0; 8])) as f32);
            }
        } else {
            for chunk in bytes.chunks_exact(4) {
                values.push(f32::from_le_bytes(chunk.try_into().unwrap_or([0; 4])));
            }
        }
        if values.iter().any(|value| !value.is_finite()) {
            return Err("binary numeric payload contains a non-finite value".to_owned());
        }
        return Ok(values);
    }
    flattened_numbers(group.get(inline_key))
}

fn integer_values(
    group: &Value,
    inline_key: &str,
    binary_key: &str,
) -> std::result::Result<Vec<usize>, String> {
    if let Some(descriptor) = group.get(binary_key).filter(|value| value.is_object()) {
        let (bytes, count, _) = descriptor_bytes(descriptor, 1, "i32")?;
        let mut values = Vec::with_capacity(count);
        for chunk in bytes.chunks_exact(4) {
            let value = i32::from_le_bytes(chunk.try_into().unwrap_or([0; 4]));
            values.push(
                usize::try_from(value)
                    .map_err(|_| "binary index payload is negative".to_owned())?,
            );
        }
        return Ok(values);
    }
    let Some(values) = group.get(inline_key).and_then(Value::as_array) else {
        return Ok(Vec::new());
    };
    values
        .iter()
        .map(|value| {
            value
                .as_u64()
                .and_then(|value| usize::try_from(value).ok())
                .ok_or_else(|| "index payload contains an invalid value".to_owned())
        })
        .collect()
}

fn group_indices(
    group: &Value,
    prefix: &str,
    default_count: usize,
) -> std::result::Result<Vec<usize>, String> {
    let values_key = format!("{prefix}_indices");
    let binary_key = format!("{prefix}_indices_binary");
    let start_key = format!("{prefix}_start");
    let count_key = format!("{prefix}_count");
    if group.get(&binary_key).is_some_and(Value::is_object) {
        return integer_values(group, &values_key, &binary_key);
    }
    if let (Some(start), Some(count)) = (
        group.get(&start_key).and_then(Value::as_u64),
        group.get(&count_key).and_then(Value::as_u64),
    ) {
        let start =
            usize::try_from(start).map_err(|_| "index range start is too large".to_owned())?;
        let count =
            usize::try_from(count).map_err(|_| "index range count is too large".to_owned())?;
        let end = start
            .checked_add(count)
            .ok_or_else(|| "index range overflows".to_owned())?;
        if count > 16_777_216 {
            return Err("index range exceeds preview limits".to_owned());
        }
        return Ok((start..end).collect());
    }
    let explicit = integer_values(group, &values_key, &binary_key)?;
    if !explicit.is_empty() || group.get(&values_key).is_some() {
        return Ok(explicit);
    }
    Ok((0..default_count).collect())
}

fn presentation_ownership(
    presentation: &SessionMaterialPresentation,
    lod_count: usize,
) -> Vec<Vec<u32>> {
    let mut ownership = vec![Vec::new(); lod_count];
    if let Some(row) = ownership.get_mut(presentation.lod_index as usize) {
        row.push(presentation.material_index);
    }
    ownership
}

fn role_indices(scene: &Value, role: &str) -> HashSet<u32> {
    scene
        .get("roles")
        .and_then(|roles| roles.get(role))
        .and_then(|value| value.get("submesh_indices").or(Some(value)))
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_u64)
        .filter_map(|value| u32::try_from(value).ok())
        .collect()
}

pub(crate) fn editable_indices(scene: &Value) -> HashSet<u32> {
    role_indices(scene, "editable")
}
pub(crate) fn reference_indices(scene: &Value) -> HashSet<u32> {
    role_indices(scene, "reference")
}
pub(crate) fn scene_role_indices(scene: &Value) -> HashSet<u32> {
    let mut values = editable_indices(scene);
    values.extend(reference_indices(scene));
    values
}

fn number(value: Option<&Value>) -> f32 {
    value.and_then(Value::as_f64).unwrap_or(0.0) as f32
}
fn optional_f32(value: &Value, key: &str) -> Option<f32> {
    value
        .get(key)
        .and_then(Value::as_f64)
        .map(|number| number as f32)
        .filter(|number| number.is_finite())
}
fn color3(value: Option<&Value>) -> Option<[f32; 3]> {
    let values = value?.as_array()?;
    if values.len() < 3 {
        return None;
    }
    let result = [
        number(values.first()),
        number(values.get(1)),
        number(values.get(2)),
    ];
    result
        .iter()
        .all(|value| value.is_finite())
        .then_some(result)
}
fn parse_color(value: &str) -> Option<[f32; 4]> {
    let value = value.trim().strip_prefix('#')?;
    if value.len() != 6 {
        return None;
    }
    let red = u8::from_str_radix(&value[0..2], 16).ok()?;
    let green = u8::from_str_radix(&value[2..4], 16).ok()?;
    let blue = u8::from_str_radix(&value[4..6], 16).ok()?;
    Some([
        red as f32 / 255.0,
        green as f32 / 255.0,
        blue as f32 / 255.0,
        1.0,
    ])
}

#[derive(Debug, Clone, Copy, PartialEq)]
struct SceneGuideColours {
    grid: [f32; 4],
    grid_major: [f32; 4],
    reference: [f32; 4],
    cloth: [f32; 4],
    highlight: [f32; 4],
    gizmo: [[f32; 4]; 3],
}

fn quality_colour(quality: &Value, key: &str, fallback: [f32; 4]) -> [f32; 4] {
    quality
        .get(key)
        .and_then(Value::as_str)
        .and_then(parse_color)
        .unwrap_or(fallback)
}

fn scene_guide_colours(quality: &Value) -> SceneGuideColours {
    let mut grid = quality_colour(quality, "d3d11_grid_color", [0.35, 0.41, 0.47, 1.0]);
    grid[3] = 0.30;
    let grid_major = [
        (grid[0] * 1.22).min(1.0),
        (grid[1] * 1.22).min(1.0),
        (grid[2] * 1.22).min(1.0),
        0.48,
    ];
    let fallback_reference = [0.18, 0.68, 1.0, 0.92];
    let mut reference = quality_colour(quality, "d3d11_wire_color", fallback_reference);
    let reference_luma = reference[0] * 0.299 + reference[1] * 0.587 + reference[2] * 0.114;
    let distance = (reference[0] - grid[0]).powi(2)
        + (reference[1] - grid[1]).powi(2)
        + (reference[2] - grid[2]).powi(2);
    if reference_luma < 0.08 || distance < 0.035 {
        reference = fallback_reference;
    } else {
        reference[3] = 0.92;
    }
    SceneGuideColours {
        grid,
        grid_major,
        reference,
        cloth: [0.82, 0.68, 0.30, 0.72],
        highlight: quality_colour(quality, "gizmo_highlight_color", [1.0, 0.88, 0.37, 0.96]),
        gizmo: [
            quality_colour(quality, "gizmo_x_axis_color", [0.92, 0.29, 0.29, 1.0]),
            quality_colour(quality, "gizmo_y_axis_color", [0.31, 0.86, 0.41, 1.0]),
            quality_colour(quality, "gizmo_z_axis_color", [0.29, 0.57, 1.0, 1.0]),
        ],
    }
}

fn push_axis_label(
    lines: &mut Vec<EffectLineVertex>,
    center: Vec3,
    right: Vec3,
    up: Vec3,
    size: f32,
    label: char,
    colour: [f32; 4],
) {
    let r = right.normalize_or(Vec3::X) * size;
    let u = up.normalize_or(Vec3::Y) * size;
    match label {
        'X' => {
            push_effect_line(lines, center - r - u, center + r + u, colour);
            push_effect_line(lines, center - r + u, center + r - u, colour);
        }
        'Y' => {
            push_effect_line(lines, center - r + u, center, colour);
            push_effect_line(lines, center + r + u, center, colour);
            push_effect_line(lines, center, center - u, colour);
        }
        'Z' => {
            push_effect_line(lines, center - r + u, center + r + u, colour);
            push_effect_line(lines, center + r + u, center - r - u, colour);
            push_effect_line(lines, center - r - u, center + r - u, colour);
        }
        _ => {}
    }
}

fn handle_axis(handle: &str) -> Option<Vec3> {
    match handle {
        "x" => Some(Vec3::X),
        "y" => Some(Vec3::Y),
        "z" => Some(Vec3::Z),
        _ => None,
    }
}

fn axis_plane_basis(axis: Vec3) -> (Vec3, Vec3) {
    if axis.abs().x > 0.5 {
        (Vec3::Y, Vec3::Z)
    } else if axis.abs().y > 0.5 {
        (Vec3::X, Vec3::Z)
    } else {
        (Vec3::X, Vec3::Y)
    }
}

fn screen_segment_distance(point: Vec2, start: Vec2, end: Vec2) -> f32 {
    let segment = end - start;
    if segment.length_squared() <= 1.0e-6 {
        return point.distance(start);
    }
    let amount = ((point - start).dot(segment) / segment.length_squared()).clamp(0.0, 1.0);
    point.distance(start + segment * amount)
}

fn selected_colour(
    selected: Option<&str>,
    handle: &str,
    regular: [f32; 4],
    highlight: [f32; 4],
) -> [f32; 4] {
    if selected == Some(handle) {
        highlight
    } else {
        regular
    }
}

fn push_outlined_line(
    lines: &mut Vec<EffectLineVertex>,
    start: Vec3,
    end: Vec3,
    camera_right: Vec3,
    camera_up: Vec3,
    width: f32,
    colour: [f32; 4],
) {
    let outline = [0.015, 0.018, 0.025, 0.96];
    for offset in [
        camera_right * width,
        -camera_right * width,
        camera_up * width,
        -camera_up * width,
    ] {
        push_effect_line(lines, start + offset, end + offset, outline);
    }
    push_effect_line(lines, start, end, colour);
}

fn push_billboard_diamond(
    lines: &mut Vec<EffectLineVertex>,
    center: Vec3,
    camera_right: Vec3,
    camera_up: Vec3,
    radius: f32,
    colour: [f32; 4],
) {
    let points = [
        center + camera_right * radius,
        center + camera_up * radius,
        center - camera_right * radius,
        center - camera_up * radius,
    ];
    for index in 0..4 {
        push_outlined_line(
            lines,
            points[index],
            points[(index + 1) % 4],
            camera_right,
            camera_up,
            radius * 0.08,
            colour,
        );
    }
}

#[allow(clippy::too_many_arguments)]
fn push_transform_gizmo(
    lines: &mut Vec<EffectLineVertex>,
    pivot: Vec3,
    turn: Quat,
    length: f32,
    camera_right: Vec3,
    camera_up: Vec3,
    tool: &str,
    selected: Option<&str>,
    colours: [[f32; 4]; 3],
    highlight: [f32; 4],
    dimensions: [f32; 3],
    label_colour: Option<[f32; 4]>,
) {
    let length = length.max(1.0e-4);
    let [width, handle, label_size] = dimensions;
    if tool == "rotate" {
        for (index, (axis, label)) in [(Vec3::X, "x"), (Vec3::Y, "y"), (Vec3::Z, "z")]
            .into_iter()
            .enumerate()
        {
            let colour = selected_colour(selected, label, colours[index], highlight);
            let (first, second) = axis_plane_basis(axis);
            let (first, second) = (turn * first, turn * second);
            let radius = length * 0.78;
            let mut previous = pivot + first * radius;
            for step in 1..=64 {
                let angle = std::f32::consts::TAU * step as f32 / 64.0;
                let current = pivot + (first * angle.cos() + second * angle.sin()) * radius;
                push_outlined_line(
                    lines,
                    previous,
                    current,
                    camera_right,
                    camera_up,
                    width,
                    colour,
                );
                previous = current;
            }
        }
        push_billboard_diamond(
            lines,
            pivot,
            camera_right,
            camera_up,
            handle,
            selected_colour(selected, "center", [0.82, 0.84, 0.90, 1.0], highlight),
        );
        return;
    }

    for (index, (axis, label, glyph)) in [
        (Vec3::X, "x", 'X'),
        (Vec3::Y, "y", 'Y'),
        (Vec3::Z, "z", 'Z'),
    ]
    .into_iter()
    .enumerate()
    {
        let axis = turn * axis;
        let colour = selected_colour(selected, label, colours[index], highlight);
        let tip = pivot + axis * length;
        push_outlined_line(lines, pivot, tip, camera_right, camera_up, width, colour);
        if tool == "scale" {
            push_billboard_diamond(lines, tip, camera_right, camera_up, handle, colour);
        } else {
            let perpendicular = if axis.dot(camera_right).abs() < 0.86 {
                camera_right.normalize_or(Vec3::X)
            } else {
                camera_up.normalize_or(Vec3::Y)
            };
            for side in [-1.0_f32, 1.0] {
                push_outlined_line(
                    lines,
                    tip,
                    tip - axis * length * 0.17 + perpendicular * length * 0.09 * side,
                    camera_right,
                    camera_up,
                    width,
                    colour,
                );
            }
        }
        push_axis_label(
            lines,
            tip + axis * length * 0.20,
            camera_right,
            camera_up,
            label_size,
            glyph,
            label_colour.unwrap_or(colour),
        );
    }

    if tool == "move" {
        for (label, first, second, colour) in [
            ("xy", Vec3::X, Vec3::Y, [0.88, 0.80, 0.20, 0.88]),
            ("xz", Vec3::X, Vec3::Z, [0.80, 0.30, 0.78, 0.88]),
            ("yz", Vec3::Y, Vec3::Z, [0.20, 0.78, 0.76, 0.88]),
        ] {
            let (first, second) = (turn * first, turn * second);
            let colour = selected_colour(selected, label, colour, highlight);
            let side = length * 0.20;
            let offset = length * 0.18;
            let corners = [
                pivot + first * offset + second * offset,
                pivot + first * (offset + side) + second * offset,
                pivot + first * (offset + side) + second * (offset + side),
                pivot + first * offset + second * (offset + side),
            ];
            for index in 0..4 {
                push_outlined_line(
                    lines,
                    corners[index],
                    corners[(index + 1) % 4],
                    camera_right,
                    camera_up,
                    width,
                    colour,
                );
            }
        }
    }
    push_billboard_diamond(
        lines,
        pivot,
        camera_right,
        camera_up,
        handle,
        selected_colour(selected, "center", [0.88, 0.90, 0.96, 1.0], highlight),
    );
}

#[cfg(test)]
fn push_gizmo_axes(
    lines: &mut Vec<EffectLineVertex>,
    pivot: Vec3,
    length: f32,
    camera_right: Vec3,
    camera_up: Vec3,
    colours: [[f32; 4]; 3],
) {
    push_transform_gizmo(
        lines,
        pivot,
        Quat::IDENTITY,
        length,
        camera_right,
        camera_up,
        "move",
        None,
        colours,
        [1.0, 0.88, 0.37, 0.96],
        [length * 0.008, length * 0.085, length * 0.065],
        None,
    );
}

fn grid_plane_axes(grid: &Value) -> (Vec3, Vec3) {
    match grid
        .get("normal_axis")
        .and_then(Value::as_str)
        .unwrap_or("y")
        .trim()
        .to_ascii_lowercase()
        .as_str()
    {
        "x" => (Vec3::Y, Vec3::Z),
        "z" => (Vec3::X, Vec3::Y),
        _ => (Vec3::X, Vec3::Z),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[test]
    fn preview_idle_releases_after_continuous_inactivity_and_stops_waking() {
        let now = Instant::now();
        let mut idle = PreviewRendererIdle::default();
        idle.pause(now);
        assert!(!idle.take_due(now + Duration::from_secs(14)));
        assert!(idle.take_due(now + Duration::from_secs(15)));
        assert!(idle.release_at.is_none());
        assert!(!idle.take_due(now + Duration::from_secs(16)));
    }

    #[test]
    fn preview_idle_rapid_returns_cancel_release_and_start_a_fresh_idle_period() {
        let now = Instant::now();
        let mut idle = PreviewRendererIdle::default();
        for second in 0..30 {
            idle.pause(now + Duration::from_secs(second));
            assert!(!idle.take_due(now + Duration::from_secs(second + 1)));
            idle.resume();
            assert!(idle.release_at.is_none());
        }
        idle.pause(now + Duration::from_secs(30));
        assert!(!idle.take_due(now + Duration::from_secs(44)));
        assert!(idle.take_due(now + Duration::from_secs(45)));
    }

    #[test]
    fn the_capture_pool_goes_once_it_has_been_idle_a_while() {
        let now = Instant::now();
        assert!(
            !capture_pool_due(true, None, now),
            "the idle time starts now"
        );
        assert!(!capture_pool_due(
            true,
            Some(now),
            now + Duration::from_secs(29)
        ));
        assert!(capture_pool_due(true, Some(now), now + CAPTURE_POOL_IDLE));
        assert!(!capture_pool_due(
            false,
            Some(now),
            now + CAPTURE_POOL_IDLE * 2
        ));
    }

    #[test]
    fn preview_idle_duplicate_hide_does_not_extend_gpu_retention() {
        let now = Instant::now();
        let mut idle = PreviewRendererIdle::default();
        idle.pause(now);
        idle.pause(now + Duration::from_secs(10));
        assert!(idle.take_due(now + Duration::from_secs(15)));
    }

    #[test]
    fn preview_render_failure_policy_bounds_surface_retries_and_preserves_occlusion() {
        use cdmw_render_wgpu::RenderError;
        let mut failures = 0;
        for reason in ["timeout", "outdated", "lost", "timeout", "lost"] {
            assert_eq!(
                preview_render_failure(&RenderError::SurfaceFrame(reason.into()), &mut failures),
                PreviewRenderFailure::RetrySurface
            );
        }
        assert_eq!(
            preview_render_failure(&RenderError::SurfaceFrame("timeout".into()), &mut failures),
            PreviewRenderFailure::Failed
        );
        for _ in 0..10 {
            assert_eq!(
                preview_render_failure(
                    &RenderError::SurfaceFrame("occluded".into()),
                    &mut failures
                ),
                PreviewRenderFailure::WaitForRedraw
            );
            assert_eq!(failures, 0);
        }
        assert_eq!(
            preview_render_failure(
                &RenderError::SurfaceFrame("out of memory".into()),
                &mut failures
            ),
            PreviewRenderFailure::Failed
        );
        assert_eq!(
            preview_render_failure(&RenderError::GpuFault("device lost".into()), &mut failures),
            PreviewRenderFailure::RecoverGpu
        );
    }

    #[test]
    fn hidden_material_updates_are_validated_without_a_renderer() {
        let parameters = json!({"groups": [{
            "source_submesh_indices": [0], "roughness": 0.25,
            "texture_tint": [0.8, 0.4, 0.2], "emissive_intensity": 2.0
        }]});
        assert!(apply_preview_material_parameters(None, &[], &parameters, 1, 0).is_ok());
        let conflicting = json!({"groups": [
            {"source_submesh_indices": [0], "roughness": 0.25},
            {"source_submesh_indices": [0], "roughness": 0.75}
        ]});
        assert!(apply_preview_material_parameters(None, &[], &conflicting, 1, 0).is_err());
        let invalid = json!({"groups": [{"source_submesh_indices": [0], "roughness": -1.0}]});
        assert!(apply_preview_material_parameters(None, &[], &invalid, 1, 0).is_err());
    }

    #[test]
    #[ignore = "requires a D3D12 adapter; no window or game files"]
    fn glow_surface_offscreen_replaces_cyan_with_red_without_emission() {
        use cdmw_render_wgpu::{
            HeadlessMaterialCaptureOptions, HeadlessMaterialCaptureOutput, HeadlessMaterialFactors,
            HeadlessMaterialTexture, run_headless_material_capture,
        };
        let root = tempfile::tempdir().unwrap();
        let snapshot = cdmw_mesh::DrawSnapshot {
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            mesh_identity: 1,
            draw_revision: 1,
            topology_generation: 1,
            positions: vec![[-1.0, -1.0, 0.0], [1.0, -1.0, 0.0], [0.0, 1.0, 0.0]],
            normals: vec![[0.0, 0.0, -1.0]; 3],
            uvs: vec![[0.0, 0.0], [1.0, 0.0], [0.5, 1.0]],
            indices: vec![0, 2, 1],
            triangle_materials: vec![0],
            selected_vertices: vec![],
            fingerprint: "glow-colour-fixture".into(),
        };
        let owners = [vec![0]];
        // One constant cyan BC1 block, as a real sampled source texture.
        let mut dds = vec![0_u8; 136];
        dds[..4].copy_from_slice(b"DDS ");
        for (offset, value) in [
            (4, 124_u32),
            (8, 0x81007),
            (12, 4),
            (16, 4),
            (20, 8),
            (28, 1),
            (76, 32),
            (80, 4),
            (108, 0x1000),
        ] {
            dds[offset..offset + 4].copy_from_slice(&value.to_le_bytes());
        }
        dds[84..88].copy_from_slice(b"DXT1");
        dds[128..130].copy_from_slice(&0x07f9_u16.to_le_bytes());
        let textures = [HeadlessMaterialTexture {
            bytes: &dds,
            role: cdmw_texture::TextureRole::BaseColor,
            material_indices_by_lod: &owners,
        }];
        for (label, colour) in [("authored", None), ("red", Some([1.0, 0.0, 0.0]))] {
            let textured = root.path().join(format!("{label}-lit.bmp"));
            let base = root.path().join(format!("{label}-base.bmp"));
            let parts = root.path().join(format!("{label}-parts.bmp"));
            let factors = [HeadlessMaterialFactors {
                material_indices_by_lod: &owners,
                factors: MaterialPreviewFactors {
                    glow_surface_color: colour,
                    emissive_intensity: Some(0.0),
                    roughness: Some(0.9),
                    metalness: Some(0.0),
                    ..MaterialPreviewFactors::default()
                },
            }];
            let report = pollster::block_on(run_headless_material_capture(
                &snapshot,
                &textures,
                &factors,
                HeadlessMaterialCaptureOptions {
                    width: 64,
                    height: 64,
                    ..Default::default()
                },
                HeadlessMaterialCaptureOutput {
                    textured_bmp: &textured,
                    base_color_bmp: &base,
                    part_id_bmp: &parts,
                    normal_map: None,
                    material_response: None,
                    layer_mask: None,
                },
            ))
            .unwrap();
            assert!(report.owner_coverage[0].pixel_count > 100);
            let bytes = std::fs::read(base).unwrap();
            let offset =
                u32::from_le_bytes(bytes[10..14].try_into().unwrap()) as usize + (32 * 64 + 32) * 4;
            let bgra = &bytes[offset..offset + 4];
            if colour.is_some() {
                assert!(
                    bgra[2] > 240 && bgra[0] < 5 && bgra[1] < 5,
                    "red surface: {bgra:?}"
                );
            } else {
                assert!(
                    bgra[1] > 240 && bgra[0] > 150 && bgra[2] < 5,
                    "authored cyan: {bgra:?}"
                );
            }
        }
    }

    #[test]
    fn glow_surface_updates_validate_and_restore_authored_colours() {
        let ownership = vec![vec![0_u32]];
        let authored = vec![(
            MaterialPreviewFactors {
                texture_tint: Some([0.0, 1.0, 0.8]),
                emissive_color: Some([0.0, 1.0, 0.0]),
                ..MaterialPreviewFactors::default()
            },
            ownership.clone(),
        )];
        let overrides = vec![(
            MaterialPreviewFactors {
                glow_surface_color: Some([1.0, 0.0, 0.0]),
                emissive_color: Some([1.0, 0.0, 0.0]),
                ..MaterialPreviewFactors::default()
            },
            ownership,
        )];
        let changed = cdmw_render_wgpu::preview_material_factors(&authored, &overrides, 0).unwrap();
        assert_eq!(changed[0].0.glow_surface_color, Some([1.0, 0.0, 0.0]));
        assert_eq!(changed[0].0.texture_tint, Some([0.0, 1.0, 0.8]));
        let restored = cdmw_render_wgpu::preview_material_factors(&authored, &[], 0).unwrap();
        assert_eq!(restored[0].0.glow_surface_color, None);
        assert_eq!(restored[0].0.emissive_color, Some([0.0, 1.0, 0.0]));
        for (value, valid) in [
            (json!([1, 0, 0]), true),
            (Value::Null, true),
            (json!([2, 0, 0]), false),
            (json!([-1, 0, 0]), false),
            (json!([0, 1]), false),
            (json!([true, 0, 0]), false),
        ] {
            let parameters =
                json!({"groups": [{"source_submesh_indices": [0], "glow_surface_color": value}]});
            assert_eq!(
                apply_preview_material_parameters(None, &[], &parameters, 1, 0).is_ok(),
                valid
            );
        }
    }

    #[test]
    fn glow_animation_updates_validate_and_restore_authored_settings() {
        for (field, value, valid) in [
            ("emission_animation", json!([0.5, 0.25, 2.0, 0.1]), true),
            ("emission_animation", json!([0, 0, 0, 0]), true),
            ("emission_animation", Value::Null, true),
            ("emission_animation", json!([11, 0, 0, 0]), false),
            ("emission_animation", json!([0, 0, 1, 2]), false),
            ("emission_animation", json!([true, 0, 0, 0]), false),
            ("emission_animation", json!([0, 0, 0]), false),
            ("emission_reveal", json!([0.5, 0.1, 1.0, 0.7]), true),
            ("emission_reveal", json!([0, 1, 0, -1]), true),
            ("emission_reveal", Value::Null, true),
            ("emission_reveal", json!([1, 0, 0, 1]), false),
            ("emission_reveal", json!([1, 0.1, 0.5, 1]), false),
            ("emission_reveal", json!([1, 0.1, 0, 2]), false),
            ("emission_reveal", json!([1, 0.1, 0]), false),
        ] {
            let mut group = json!({"source_submesh_indices": [0]});
            group[field] = value;
            let parameters = json!({"groups": [group]});
            assert_eq!(
                apply_preview_material_parameters(None, &[], &parameters, 1, 0).is_ok(),
                valid,
                "{parameters}"
            );
        }
        let ownership = vec![vec![0_u32]];
        let authored = vec![(
            MaterialPreviewFactors {
                emission_animation: Some([0.5, 0.25, 2.0, 0.1]),
                emission_reveal: Some([0.5, 0.1, 1.0, 0.7]),
                roughness: Some(0.7),
                ..Default::default()
            },
            ownership.clone(),
        )];
        let static_mono = vec![(
            MaterialPreviewFactors {
                emission_animation: Some([0.0; 4]),
                emission_reveal: Some([0.0, 1.0, 0.0, -1.0]),
                ..Default::default()
            },
            ownership,
        )];
        let stopped =
            cdmw_render_wgpu::preview_material_factors(&authored, &static_mono, 0).unwrap();
        assert_eq!(
            stopped[0].0.emission_animation,
            static_mono[0].0.emission_animation
        );
        assert_eq!(
            stopped[0].0.emission_reveal,
            static_mono[0].0.emission_reveal
        );
        assert_eq!(stopped[0].0.roughness, Some(0.7));
        let restored = cdmw_render_wgpu::preview_material_factors(&authored, &[], 0).unwrap();
        assert_eq!(restored, authored);
        let conflict = json!({"groups": [
            {"source_submesh_indices": [0], "emission_animation": [1, 0, 0, 0]},
            {"source_submesh_indices": [0], "emission_animation": [0, 0, 0, 0]}
        ]});
        assert!(apply_preview_material_parameters(None, &[], &conflict, 1, 0).is_err());
    }

    #[test]
    fn translucency_updates_validate_ranges_and_restore_authored_materials() {
        let ownership = vec![vec![0_u32]];
        let authored = vec![(
            MaterialPreviewFactors {
                roughness: Some(0.7),
                alpha_blend: Some(false),
                ..MaterialPreviewFactors::default()
            },
            ownership.clone(),
        )];
        let overrides = vec![(
            MaterialPreviewFactors {
                translucency: Some([0.1, 0.3]),
                translucency_surface: Some([Some(0.9), Some(0.0)]),
                ..MaterialPreviewFactors::default()
            },
            ownership,
        )];
        let changed = cdmw_render_wgpu::preview_material_factors(&authored, &overrides, 0).unwrap();
        assert_eq!(changed[0].0.translucency, Some([0.1, 0.3]));
        assert_eq!(
            changed[0].0.translucency_surface,
            Some([Some(0.9), Some(0.0)])
        );
        assert_eq!(changed[0].0.roughness, Some(0.7));
        let restored = cdmw_render_wgpu::preview_material_factors(&authored, &[], 0).unwrap();
        assert_eq!(restored[0].0.translucency, None);
        assert_eq!(restored[0].0.translucency_surface, None);
        assert_eq!(restored[0].0.alpha_blend, Some(false));
        for value in [json!([0.1, 0.3]), Value::Null] {
            let parameters =
                json!({"groups": [{"source_submesh_indices": [0], "translucency": value}]});
            assert!(apply_preview_material_parameters(None, &[], &parameters, 1, 0).is_ok());
        }
        for value in [
            json!([-0.1, 0.3]),
            json!([0.1, 2.0]),
            json!([0.1]),
            json!("bad"),
        ] {
            let parameters =
                json!({"groups": [{"source_submesh_indices": [0], "translucency": value}]});
            assert!(apply_preview_material_parameters(None, &[], &parameters, 1, 0).is_err());
        }
        for (value, valid) in [
            (json!([0.9, 0.0]), true),
            (json!([null, 0.0]), true),
            (Value::Null, true),
            (json!([0.1, 2.0]), false),
            (json!([true, 0]), false),
            (json!([0.1]), false),
        ] {
            let parameters =
                json!({"groups": [{"source_submesh_indices": [0], "translucency_surface": value}]});
            assert_eq!(
                apply_preview_material_parameters(None, &[], &parameters, 1, 0).is_ok(),
                valid
            );
        }
    }

    #[test]
    fn read_only_capabilities_cover_the_resident_archive_contract() {
        for required in [
            "resident_package_load_v1",
            "viewport_display_modes_v1",
            "absolute_camera_state_v1",
            "comparison_scene_v1",
            "ui_theme_state_v1",
        ] {
            assert!(CAPABILITIES.contains(&required));
        }
    }

    #[test]
    fn merge_preserves_unmentioned_nested_state() {
        let mut target = json!({"display": {"mode": "textured", "grid_visible": true}});
        merge_value(
            &mut target,
            &json!({"event": "presentation_state_update", "display": {"mode": "wire"}}),
        );
        assert_eq!(target["display"]["mode"], "wire");
        assert_eq!(target["display"]["grid_visible"], true);
        assert!(target.get("event").is_none());
    }

    #[test]
    fn grid_plane_axes_follow_the_scene_normal_axis() {
        assert_eq!(grid_plane_axes(&json!({})), (Vec3::X, Vec3::Z));
        assert_eq!(
            grid_plane_axes(&json!({"normal_axis": "z"})),
            (Vec3::X, Vec3::Y),
        );
        assert_eq!(
            grid_plane_axes(&json!({"normal_axis": "x"})),
            (Vec3::Y, Vec3::Z),
        );
    }

    #[test]
    fn grid_reference_and_xyz_gizmo_use_distinct_readable_colours() {
        let colours = scene_guide_colours(&json!({
            "d3d11_grid_color": "#39C5FF",
            "d3d11_wire_color": "#39C5FF",
            "gizmo_x_axis_color": "#EB4B4B",
            "gizmo_y_axis_color": "#50DC69",
            "gizmo_z_axis_color": "#4B91FF"
        }));
        assert_ne!(colours.grid[..3], colours.reference[..3]);
        assert!(colours.grid[3] < colours.reference[3]);
        assert_ne!(colours.gizmo[0], colours.gizmo[1]);
        assert_ne!(colours.gizmo[1], colours.gizmo[2]);

        let mut lines = Vec::new();
        push_gizmo_axes(&mut lines, Vec3::ZERO, 1.0, Vec3::X, Vec3::Y, colours.gizmo);
        assert!(
            lines.len() >= 250,
            "outlined arrows, plane handles, center handle, and X/Y/Z labels"
        );
        for colour in colours.gizmo {
            assert!(lines.iter().any(|vertex| vertex.colour == colour));
        }
    }

    #[test]
    fn effect_clock_freezes_at_the_current_frame_and_resumes_without_a_jump() {
        let mut clock = EffectClock::new();
        clock.last_tick = Instant::now() - Duration::from_millis(20);
        let moving = clock.sample(false);
        assert!(moving >= 0.015);

        clock.last_tick = Instant::now() - Duration::from_secs(2);
        let held = clock.sample(true);
        assert_eq!(held, moving);

        clock.last_tick = Instant::now() - Duration::from_millis(10);
        let resumed = clock.sample(false);
        assert!(resumed > held);
        assert!(resumed - held < 0.05);
    }

    #[test]
    fn a_looping_effect_clock_replays_while_the_stored_time_keeps_running() {
        let mut clock = EffectClock::new();
        clock.loop_seconds = 2.0;
        clock.elapsed = 4.5;
        assert!((clock.sample(true) - 0.5).abs() < 1.0e-5);
        assert_eq!(clock.elapsed, 4.5);
        clock.loop_seconds = 0.0;
        assert_eq!(clock.sample(true), 4.5);
    }

    #[test]
    fn glow_animation_requests_frames_without_particles_and_stops_when_paused_or_hidden() {
        let mut state = PreviewState::default();
        assert!(state.needs_animated_frame(true, true));
        assert!(!state.needs_animated_frame(true, false));
        assert!(!state.needs_animated_frame(false, true));
        state.presentation = json!({"display": {"effect_particles_paused": true}});
        assert!(!state.needs_animated_frame(true, true));
        state.presentation = json!({"display": {"effect_particles_visible": false}});
        assert!(state.needs_animated_frame(true, true));
        state.scene = json!({"effects_overlay": {"emitters": [{}]}});
        assert!(!state.needs_animated_frame(true, false));
        state.presentation = json!({});
        assert!(state.needs_animated_frame(true, false));
    }

    #[test]
    fn playback_speed_and_package_reset_preserve_explicit_seek_requests() {
        let mut clock = EffectClock::new();
        clock.speed = 0.5;
        clock.last_tick = Instant::now() - std::time::Duration::from_secs(1);
        assert!((clock.sample(false) - 0.05).abs() < 0.0001);
        clock.seek_serial = 8;
        clock.reset();
        assert_eq!(clock.seek_serial, 0);
        assert_eq!(clock.elapsed, 0.);
    }

    #[test]
    fn particle_motion_integrates_force_and_damping_once() {
        let (position, velocity) =
            particle_kinematics(Vec3::ZERO, Vec3::X, Vec3::Y * 2.0, 0.0, 2.0);
        assert!((position - Vec3::new(2.0, 4.0, 0.0)).length() < 1.0e-5);
        assert!((velocity - Vec3::new(1.0, 4.0, 0.0)).length() < 1.0e-5);

        let (damped_position, damped_velocity) =
            particle_kinematics(Vec3::ZERO, Vec3::X, Vec3::ZERO, 1.0, 1.0);
        let attenuation = (-1.0_f32).exp();
        assert!((damped_velocity - Vec3::X * attenuation).length() < 1.0e-5);
        assert!((damped_position - Vec3::X * (1.0 - attenuation)).length() < 1.0e-5);
    }

    #[test]
    fn billboard_planes_stay_camera_facing_after_scene_rotation() {
        let instances = effect_emitter_billboards(
            &json!({
                "kind": "billboard",
                "burst": 1,
                "max_particles": 1,
                "loop": false,
                "life": [1.0, 1.0],
                "scale": [[0.1, 0.1, 0.1], [0.1, 0.1, 0.1]],
                "alpha_over_life": [1.0, 1.0]
            }),
            0,
            0.0,
            0.01,
            3,
            Mat4::from_scale_rotation_translation(
                Vec3::splat(2.0),
                glam::Quat::from_rotation_z(std::f32::consts::FRAC_PI_2),
                Vec3::new(1.0, 2.0, 3.0),
            ),
            Vec3::X,
            Vec3::Y,
            Vec3::Z,
        );

        assert_eq!(instances.len(), 1);
        let right = Vec3::from_array(instances[0].axis_right).normalize();
        let up = Vec3::from_array(instances[0].axis_up).normalize();
        assert!(right.dot(Vec3::X) > 0.999);
        assert!(up.dot(Vec3::Y) > 0.999);
        assert_eq!(instances[0].texture_index, 3);
    }

    #[test]
    fn effect_simulation_consumes_the_complete_emitter_shape_with_bounded_output() {
        let emitter = json!({
            "name": "contract",
            "kind": "billboard",
            "texture": "effect/smoke.dds",
            "blend": "alpha",
            "burst": 4,
            "bursts_per_second": 8.0,
            "max_particles": 32,
            "life": [0.5, 1.2],
            "loop": true,
            "spawn": "points",
            "spread": [0.2, 0.3, 0.4],
            "points": [[0.1, 0.2, 0.3], [-0.2, 0.1, 0.0]],
            "force": [[-0.1, 0.2, 0.0], [0.1, 0.8, 0.2]],
            "damping": 0.2,
            "speed_limit": 2.0,
            "scale": [[0.02, 0.03, 0.02], [0.08, 0.1, 0.08]],
            "rotation": [-30.0, 45.0],
            "scale_over_life": [0.2, 1.0, 0.1],
            "alpha_over_life": [0.0, 1.0, 0.2],
            "color_over_life": [[1.0, 0.2, 0.1], [0.2, 0.5, 1.0]],
            "emissive_color": [0.8, 0.6, 0.2],
            "brightness": 2.0,
            "beam_width": 0.03,
            "beam_jitter": 0.1,
            "beam_length": 1.0,
            "beam_axis": [0.0, 1.0, 0.0],
            "mass": 0.8,
            "simulation_speed": 1.5,
            "spawn_time": 3.0,
            "sequence": [4, 4],
            "velocity_stretch": 0.7
        });
        let draw = |time| {
            effect_emitter_billboards(
                &emitter,
                2,
                time,
                0.01,
                0,
                Mat4::IDENTITY,
                Vec3::X,
                Vec3::Y,
                -Vec3::Z,
            )
        };
        let first = draw(0.65);
        let repeated = draw(0.65);
        let later = draw(0.72);
        assert!(!first.is_empty());
        assert_eq!(first, repeated);
        assert_ne!(first, later);
        assert!(first.len() <= 256);
        assert!(first.iter().all(|vertex| {
            vertex
                .center
                .iter()
                .chain(vertex.colour.iter())
                .all(|value| value.is_finite())
        }));
        assert!(first.iter().all(|vertex| {
            vertex
                .colour
                .iter()
                .all(|value| (0.0..=64.0).contains(value))
        }));
        assert!(
            first
                .iter()
                .any(|vertex| vertex.colour[0] != vertex.colour[2])
        );
    }

    #[test]
    fn zero_alpha_effect_does_not_fabricate_a_visible_marker() {
        let emitter = json!({
            "alpha_over_life": [0.0], "kind": "mesh",
            "particle_vertices": [[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]],
            "particle_faces": [[0, 1, 2]]
        });
        assert!(
            effect_emitter_billboards(
                &emitter,
                0,
                0.0,
                0.025,
                0,
                Mat4::IDENTITY,
                Vec3::X,
                Vec3::Y,
                -Vec3::Z
            )
            .is_empty()
        );
    }
}

#[cfg(test)]
mod view_mode_tests {
    use super::*;
    #[cfg(windows)]
    use winit::platform::windows::EventLoopBuilderExtWindows;
    #[cfg(target_os = "linux")]
    use winit::platform::x11::EventLoopBuilderExtX11;

    #[test]
    fn an_icon_capture_is_textured_whatever_mode_is_chosen() {
        for chosen in [
            ViewMode::Wireframe,
            ViewMode::NormalMap,
            ViewMode::XRay,
            ViewMode::Solid,
        ] {
            assert_eq!(drawn_view_mode(chosen, true), ViewMode::TexturedSolid);
            assert_eq!(drawn_view_mode(chosen, false), chosen);
        }
    }

    #[test]
    fn preview_egui_event_wants_redraw_ignores_redraw_requested_and_hidden_windows() {
        assert!(!preview_egui_event_wants_redraw(
            true,
            true,
            &WindowEvent::RedrawRequested
        ));
        assert!(!preview_egui_event_wants_redraw(
            false,
            true,
            &WindowEvent::Focused(true)
        ));
        assert!(preview_egui_event_wants_redraw(
            true,
            true,
            &WindowEvent::Focused(true)
        ));
        assert!(!preview_egui_event_wants_redraw(
            true,
            false,
            &WindowEvent::Focused(true)
        ));
    }

    #[test]
    fn schedule_preview_egui_repaint_paces_zero_delay_and_preserves_earlier_deadline() {
        let now = Instant::now();
        let mut next_frame = None;

        schedule_preview_egui_repaint(&mut next_frame, Duration::MAX, now);
        assert_eq!(next_frame, None);

        schedule_preview_egui_repaint(&mut next_frame, Duration::ZERO, now);
        assert_eq!(next_frame, Some(now + Duration::from_millis(16)));

        schedule_preview_egui_repaint(&mut next_frame, Duration::from_millis(100), now);
        assert_eq!(next_frame, Some(now + Duration::from_millis(16)));

        schedule_preview_egui_repaint(&mut next_frame, Duration::from_millis(5), now);
        assert_eq!(next_frame, Some(now + Duration::from_millis(5)));
    }

    /// Section 8.9 (C1): after a Finish Browse's view keeps the edit's geometry until
    /// the finished package arrives; when that load fails, Browse's own scene comes
    /// back instead of the edit's geometry staying under the old file's name.
    #[test]
    #[ignore = "explicit hidden-window D3D12: Browse's scene back after a failed finished load"]
    fn a_failed_load_after_finish_puts_browse_s_scene_back() {
        use winit::event_loop::EventLoop;

        let event_loop = EventLoop::builder()
            .with_any_thread(true)
            .build()
            .expect("event loop");
        let mut probe = FinishedLoadProbe {
            proxy: event_loop.create_proxy(),
            result: None,
            another_request: false,
        };
        event_loop.run_app(&mut probe).expect("probe event loop");
        probe
            .result
            .expect("probe ran")
            .expect("Browse's scene came back");
    }

    /// Review of 6678ddffd: only the finished package's own failure puts Browse's
    /// scene back; another package request started meanwhile drops it.
    #[test]
    #[ignore = "explicit hidden-window D3D12: another package request drops the kept scene"]
    fn another_package_request_drops_the_kept_scene() {
        use winit::event_loop::EventLoop;

        let event_loop = EventLoop::builder()
            .with_any_thread(true)
            .build()
            .expect("event loop");
        let mut probe = FinishedLoadProbe {
            proxy: event_loop.create_proxy(),
            result: None,
            another_request: true,
        };
        event_loop.run_app(&mut probe).expect("probe event loop");
        probe
            .result
            .expect("probe ran")
            .expect("the kept scene was dropped");
    }

    struct FinishedLoadProbe {
        proxy: EventLoopProxy<()>,
        result: Option<anyhow::Result<()>>,
        /// Start another package request after the finished one (review of 6678ddffd).
        another_request: bool,
    }

    impl ApplicationHandler for FinishedLoadProbe {
        fn resumed(&mut self, event_loop: &ActiveEventLoop) {
            self.result = Some((|| -> anyhow::Result<()> {
                let root = tempfile::tempdir()?;
                let manifest =
                    crate::cdmw_session::tests::write_preview_core_package_fixture(root.path());
                // Browse's page: a hidden window the preview embeds its own under.
                let parent = event_loop.create_window(
                    Window::default_attributes()
                        .with_visible(false)
                        .with_inner_size(winit::dpi::PhysicalSize::new(96, 96)),
                )?;
                let parent_hwnd = cdmw_win32_embed::window_hwnd(&parent)?;
                let (mut preview, _route) =
                    PreviewApplication::open_routed(&manifest, parent_hwnd, self.proxy.clone())?;
                ApplicationHandler::resumed(&mut preview, event_loop);
                let frame = |preview: &mut PreviewApplication| -> anyhow::Result<Vec<u8>> {
                    let camera = preview.camera.view_projection(preview.viewport_rect());
                    let (right, up) = (preview.camera.right(), preview.camera.up());
                    let renderer = preview.renderer.as_mut().context("no renderer")?;
                    renderer.set_camera_with_basis(camera, right, up);
                    Ok(renderer.capture_frame(96, 96, None)?.read_rgba()?)
                };
                // Browse as it draws once it has applied its presentation.
                preview
                    .apply_material_parameters()
                    .map_err(anyhow::Error::msg)?;
                preview.apply_presentation(false);
                preview.apply_overlays();
                let browse = frame(&mut preview)?;
                // The edit borrows the view and draws its own scene meanwhile.
                let lent = preview.lend_view().map_err(anyhow::Error::msg)?;
                let mut renderer = lent.renderer;
                let kept = renderer.set_scene_aside();
                preview.return_view(Some(renderer), Some(lent.camera), Some(kept), true);
                anyhow::ensure!(
                    frame(&mut preview)? != browse,
                    "the edit's geometry was not kept after Finish"
                );
                // The finished package does not load.
                let generation = preview.newest_package_generation + 1;
                preview.start_package_load(
                    7,
                    generation,
                    root.path().join("missing").join("manifest.json"),
                    false,
                );
                anyhow::ensure!(
                    preview.finished_kept_request == Some(7),
                    "the finished request was not remembered"
                );
                if self.another_request {
                    // Browse opens something else before that load ends: its failure
                    // is not the finished package's, and Browse's old scene is let go.
                    preview.start_package_load(
                        8,
                        generation + 1,
                        root.path().join("other").join("manifest.json"),
                        false,
                    );
                    anyhow::ensure!(
                        preview.finished_kept.is_none() && preview.finished_kept_request.is_none(),
                        "another package request kept Browse's old scene"
                    );
                    return Ok(());
                }
                let deadline = Instant::now() + std::time::Duration::from_secs(30);
                while preview.finished_kept.is_some() && Instant::now() < deadline {
                    preview.poll_package_loads();
                    std::thread::sleep(std::time::Duration::from_millis(10));
                }
                anyhow::ensure!(
                    preview.finished_kept.is_none(),
                    "the failed load never arrived"
                );
                let back = frame(&mut preview)?;
                let differing = browse.iter().zip(&back).filter(|(a, b)| a != b).count();
                anyhow::ensure!(
                    back == browse,
                    "Browse's own scene did not come back: {differing} of {} bytes differ",
                    browse.len()
                );
                Ok(())
            })());
            event_loop.exit();
        }

        fn window_event(&mut self, _: &ActiveEventLoop, _: WindowId, _: WindowEvent) {}
    }
}

/// (index in `source_path`, index in the package) for each package part from that
/// file, as its batch's `editor_identity` names them.
pub(crate) fn follow_map(batches: &[Value], source_path: &str) -> Vec<(u32, usize)> {
    batches
        .iter()
        .enumerate()
        .filter_map(|(position, batch)| {
            let identity = batch.get("editor_identity")?;
            let path = identity.get("source_model_path")?.as_str()?;
            if !crate::engine::same_source(path, source_path) {
                return None;
            }
            let local = identity.get("source_local_submesh_index")?.as_u64()?;
            let index = identity
                .get("source_submesh_index")
                .and_then(Value::as_u64)
                .unwrap_or(position as u64);
            Some((u32::try_from(local).ok()?, usize::try_from(index).ok()?))
        })
        .collect()
}

/// `document` with the parts `map` names drawn as `edit` has them (P5).
pub(crate) fn followed_document(
    document: &MeshDocument,
    lod: usize,
    map: &[(u32, usize)],
    edit: &WorkingMesh,
) -> std::result::Result<MeshDocument, String> {
    let mut document = document.clone();
    let parts = &mut document
        .lods
        .get_mut(lod)
        .ok_or("the preview has no such LOD")?
        .submeshes;
    let edited = edit.submesh_indices();
    let template = map
        .first()
        .and_then(|(_, index)| parts.get(*index).cloned());
    for (local, index) in map {
        let Some(part) = parts.get_mut(*index) else {
            continue;
        };
        let shown = if edited.contains(local) {
            HashSet::from([*local])
        } else {
            HashSet::new()
        };
        fill_followed_part(part, &edit.draw_snapshot_for_submeshes(&shown));
    }
    let shown: HashSet<u32> = map.iter().map(|(local, _)| *local).collect();
    let mut added: Vec<u32> = edited.difference(&shown).copied().collect();
    added.sort_unstable();
    if let Some(template) = template {
        for local in added {
            let mut part = template.clone();
            part.name = format!("{}_{local}", template.name);
            fill_followed_part(
                &mut part,
                &edit.draw_snapshot_for_submeshes(&HashSet::from([local])),
            );
            parts.push(part);
        }
    }
    Ok(document)
}

/// A part of the preview's document, drawn as the edit's snapshot of it.
fn fill_followed_part(part: &mut Submesh, snapshot: &cdmw_mesh::DrawSnapshot) {
    part.positions.clone_from(&snapshot.positions);
    part.normals.clone_from(&snapshot.normals);
    part.uvs.clone_from(&snapshot.uvs);
    part.shader_masks.clone_from(&snapshot.shader_masks);
    part.indices.clone_from(&snapshot.indices);
    // The preview's own authored tangents belong to the old surface.
    part.tangents.clone_from(&snapshot.tangents);
    part.source_vertex_indices = vec![-1; snapshot.positions.len()];
}

#[cfg(test)]
mod follow_tests {
    //! P5: a preview that shows the edited file with others follows that file's parts.
    use super::*;
    use cdmw_formats::{MeshFormat, MeshLod};

    fn part(name: &str, x: f32) -> Submesh {
        Submesh {
            name: name.to_owned(),
            material: format!("{name}_material"),
            positions: vec![[x, 0.0, 0.0], [x + 1.0, 0.0, 0.0], [x, 1.0, 0.0]],
            normals: vec![[0.0, 0.0, 1.0]; 3],
            uvs: vec![[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]],
            indices: vec![0, 1, 2],
            shader_masks: Vec::new(),
            tangents: Vec::new(),
            source_vertex_indices: vec![0, 1, 2],
            source_range: SourceRange {
                offset: 0,
                length: 0,
            },
            vertex_stride: 0,
            layout: "test".to_owned(),
        }
    }

    fn document(parts: Vec<Submesh>) -> MeshDocument {
        MeshDocument {
            format: MeshFormat::Pac,
            source_sha256: String::new(),
            parser: "test".to_owned(),
            lod_count_reported: 1,
            lods: vec![MeshLod {
                level: 0,
                submeshes: parts,
            }],
            warnings: Vec::new(),
            structural_fingerprint: String::new(),
        }
    }

    fn batch(index: u64, path: &str, local: u64) -> Value {
        json!({"index": index, "editor_identity": {
            "source_model_path": path, "source_submesh_index": index, "source_local_submesh_index": local}})
    }

    #[test]
    fn a_package_s_parts_map_to_the_edited_file_by_identity() {
        let batches = vec![
            batch(0, "character/sword.pac", 0),
            batch(1, "Character\\Sword.PAC", 1),
            batch(2, "character/sword_in.pac", 0),
            json!({"index": 3}),
        ];
        assert_eq!(
            follow_map(&batches, "character/sword.pac"),
            vec![(0, 0), (1, 1)]
        );
        assert_eq!(follow_map(&batches, "character/sword_in.pac"), vec![(0, 2)]);
        assert!(follow_map(&batches, "character/other.pac").is_empty());
    }

    #[test]
    fn only_the_edited_file_s_parts_change_and_added_parts_are_shown() {
        // The preview: the sheath (its own file) at index 0, the sword's two parts after it.
        let preview = document(vec![
            part("sheath", 10.0),
            part("blade", 0.0),
            part("hilt", 2.0),
        ]);
        let map = vec![(0, 1), (1, 2)];
        // The edit of the sword: its blade moved, its hilt deleted, a new part added.
        let mut edit_parts = vec![part("blade", 5.0), part("hilt", 2.0), part("guard", 7.0)];
        edit_parts[1].indices.clear();
        let edit = WorkingMesh::from_document_lod(&document(edit_parts), 0).expect("edit mesh");
        let followed = followed_document(&preview, 0, &map, &edit).expect("followed");
        let parts = &followed.lods[0].submeshes;
        assert_eq!(
            parts.len(),
            4,
            "the added part is shown after the package's own"
        );
        assert_eq!(
            parts[0], preview.lods[0].submeshes[0],
            "another file's part is left as it is"
        );
        assert!(
            parts[1].positions.iter().any(|p| (p[0] - 5.0).abs() < 1e-6),
            "the moved part follows"
        );
        assert_eq!(
            parts[1].material, "blade_material",
            "the preview keeps its own materials"
        );
        assert!(
            parts[3].positions.iter().any(|p| (p[0] - 7.0).abs() < 1e-6),
            "the added part is drawn"
        );
        WorkingMesh::from_document_lod(&followed, 0).expect("the followed document builds");
    }

    #[test]
    fn a_followed_part_drops_the_preview_s_authored_tangents() {
        let mut blade = part("blade", 0.0);
        blade.tangents = vec![[0.0, 1.0, 0.0, 1.0]; 3];
        let preview = document(vec![blade]);
        let edit = WorkingMesh::from_document_lod(&document(vec![part("blade", 5.0)]), 0)
            .expect("edit mesh");
        let followed = followed_document(&preview, 0, &[(0, 0)], &edit).expect("followed");
        let followed_part = &followed.lods[0].submeshes[0];
        assert!(
            followed_part.tangents.is_empty()
                || followed_part.tangents.len() == followed_part.positions.len(),
            "tangents match the followed geometry"
        );
        assert!(
            followed_part.tangents.iter().all(|t| t[1] != 1.0),
            "old tangents are not kept"
        );
    }

    #[test]
    fn reset_egui_hud_resets_context_so_next_frame_reuploads_font_atlas() {
        let mut ctx = egui::Context::default();
        let viewport = Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1200.0, 800.0));
        let mut hud = ViewportShadingHud::default();
        hud.popover_open = true;
        let mut lighting_preset = LightingPreset::StudioFixed;
        let mut studio_look = StudioLookSettings::default();
        let mut lighting_depth = LightingDepthSettings::default();
        let mut ground_visible = true;
        let mut ground_grid = true;

        let mut first = ctx.run_ui(
            egui::RawInput {
                screen_rect: Some(viewport),
                ..Default::default()
            },
            |ui| {
                let _ = hud.draw(
                    ui.ctx(),
                    viewport,
                    ViewportShadingState {
                        view_mode: ViewMode::TexturedSolid,
                        lighting_preset: &mut lighting_preset,
                        studio_look: &mut studio_look,
                        lighting_depth: &mut lighting_depth,
                        ground_visible: &mut ground_visible,
                        ground_grid: &mut ground_grid,
                        textured_available: true,
                        textured_reason: "",
                        custom_hdri_label: None,
                        custom_hdri_preview: None,
                        custom_hdri_error: None,
                    },
                );
            },
        );
        let first_uploaded_font = first.textures_delta.set.iter().any(|(id, deltas)| {
            *id == egui::TextureId::default()
                && deltas.iter().any(egui::epaint::ImageDelta::is_whole)
        });
        first.textures_delta.clear();
        assert!(first_uploaded_font, "initial frame uploads full font atlas");

        // Simulate PreviewApp::reset_egui_hud() when renderer is lent/returned or reset.
        hud.clear_textures();
        hud.popover_open = false;
        ctx = egui::Context::default();

        let mut after_reset = ctx.run_ui(
            egui::RawInput {
                screen_rect: Some(viewport),
                ..Default::default()
            },
            |ui| {
                let _ = hud.draw(
                    ui.ctx(),
                    viewport,
                    ViewportShadingState {
                        view_mode: ViewMode::TexturedSolid,
                        lighting_preset: &mut lighting_preset,
                        studio_look: &mut studio_look,
                        lighting_depth: &mut lighting_depth,
                        ground_visible: &mut ground_visible,
                        ground_grid: &mut ground_grid,
                        textured_available: true,
                        textured_reason: "",
                        custom_hdri_label: None,
                        custom_hdri_preview: None,
                        custom_hdri_error: None,
                    },
                );
            },
        );
        let reset_uploaded_font = after_reset.textures_delta.set.iter().any(|(id, deltas)| {
            *id == egui::TextureId::default()
                && deltas.iter().any(egui::epaint::ImageDelta::is_whole)
        });
        after_reset.textures_delta.clear();
        assert!(!hud.popover_open);
        assert!(
            reset_uploaded_font,
            "post-reset frame must re-upload full font atlas instead of emitting partial updates"
        );
    }
}
