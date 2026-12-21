#![forbid(unsafe_code)]
// CDMW starts this helper through pipes. As a console program each instance
// also got its own hidden conhost.exe; release builds are windows-subsystem
// programs instead. Debug and test builds keep their console for development.
#![cfg_attr(
    all(windows, not(test), not(debug_assertions)),
    windows_subsystem = "windows"
)]
#![recursion_limit = "256"]

mod camera;
mod cdmw_bend;
mod cdmw_cloth;
mod cdmw_cloth_paint;
mod cdmw_collision_volumes;
mod cdmw_hair;
mod cdmw_handoff;
mod cdmw_history;
mod cdmw_host_controls;
mod cdmw_jiggle;
mod cdmw_live_textures;
mod cdmw_pbr_paint;
mod cdmw_pbr_paint_apply;
mod cdmw_pbr_paint_layers;
mod cdmw_pbr_paint_persist;
mod cdmw_preview;
mod cdmw_references;
mod cdmw_rig;
mod cdmw_sculpt_control;
mod cdmw_session;
use cdmw_ui::layout as cdmw_layout;
mod cdmw_emission;
mod cdmw_islands;
mod cdmw_material_colours;
mod cdmw_shader_controls;
mod cdmw_tattoo;
mod cdmw_tattoo_bake;
mod cdmw_tattoo_project;
mod cdmw_ui;
mod cdmw_vertex_inspector;
mod control_contract;
mod engine;
mod engine_trace;
#[cfg(test)]
mod gpu_recovery_tests;
#[cfg(test)]
mod headless_stress_tests;
#[cfg(test)]
mod headless_tests;
#[cfg(test)]
mod headless_ui_tests;
mod host_scale;
mod loader;
mod localization;
mod new_item_ui;
mod package_capture;
mod preview_core_material;
mod preview_effect_lightning;
mod preview_effect_mesh;
mod preview_effect_ribbon;
mod preview_effect_spawn;
mod preview_effects;
mod preview_geometry;
mod preview_gpu_layers;
#[cfg(all(test, target_os = "windows"))]
mod preview_gpu_tests;
mod preview_loader;
mod shortcuts;
mod texture_view;
mod tool_groups;
mod view_modes;
mod viewport;

use anyhow::{Context, Result, bail};
use camera::{OrbitCamera, StandardView};
use cdmw_archive::ArchiveCatalog;
use cdmw_formats::MeshDocument;
use cdmw_hair::{HairAction, HairEditor};
use cdmw_interaction::{
    OperatorController, SelectionCommand, SelectionDomain, SelectionOperation, SelectionQuery,
    SelectionQueryStats, SelectionShape, query_selection, selection_after_command,
};
use cdmw_mesh::{
    DrawSnapshot, History, MeshError, Provenance, Selection, VertexHandle, WorkingMesh,
};
use cdmw_render_wgpu::{
    HeadlessFrameStats, HeadlessMaterialCaptureCamera, HeadlessMaterialCaptureOptions,
    HeadlessMaterialCaptureOutput, HeadlessMaterialCaptureRequest, HeadlessMaterialFactors,
    HeadlessMaterialTexture, IntegratedStartupView, MaterialPreviewFactors, ViewMode,
    WindowRenderer,
};
use cdmw_session::{
    CdmwBridge, CdmwMaterialUpdate, CdmwTextureResource, HostEvent, LoadedCdmwSessionPackage,
    PendingRequest, PendingSessionInput, PreviewCoreMaterialGraph, SessionMaterialPresentation,
    protocol_failure_reason,
};
use cdmw_texture::DdsMetadata;
use egui::{Color32, RichText, Stroke};
use glam::{Quat, Vec2, Vec3};
use loader::{LoadEvent, LoadedMaterialFactors, LoadedMesh, LoadedTexture, Loader};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};
use std::env;
use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;
use tracing::error;
use viewport::{
    BrushFalloff, EditGesture, FaceSelectionOverlay, GizmoAxis, PointerEventQueue, SculptSymmetry,
    SculptSymmetryMap, SelectionGesture, SelectionTool, ViewportPointerEvent, ViewportProjection,
    ViewportTool, brush_vertex_weights, brush_vertex_weights_unclipped,
};
use winit::application::ApplicationHandler;
use winit::event::{ElementState, MouseButton, WindowEvent};
use winit::event_loop::{ActiveEventLoop, ControlFlow, EventLoop};
use winit::window::{Window, WindowAttributes, WindowId};

const LATENCY_SAMPLE_WINDOW: usize = 256;
const HISTORY_BUDGET_BYTES: usize = 512 * 1024 * 1024;

/// Apply the live texture edits that arrived before the textures were loaded (step 8),
/// and answer each one.
fn apply_pending_cdmw_texture_updates(
    renderer: &mut WindowRenderer,
    sources: &[String],
    layers: &mut [cdmw_render_wgpu::MaterialLayerSet],
    edits: &mut cdmw_live_textures::LayerTextureEdits,
    pending: &mut std::collections::BTreeMap<String, (PathBuf, u64)>,
    bridge: Option<&CdmwBridge>,
) {
    for (source_sha256, (path, revision)) in std::mem::take(pending) {
        // Layer textures the shader combines are edited live too (B item 6).
        let error = cdmw_live_textures::apply_texture_update(
            renderer,
            sources,
            layers,
            edits,
            &source_sha256,
            &path,
        )
        .err();
        if let Some(bridge) = bridge {
            let _ = bridge.publish_texture_updated(&source_sha256, revision, error.as_deref());
        }
    }
}

/// `--validate-cdmw-session <manifest.json>`: run the startup check the editor runs on a
/// session CDMW wrote (the same `LoadedCdmwSessionPackage::load` a pending or direct open
/// uses), print `{"ok": true}` or `{"ok": false, "error": ...}` on one line and exit. CDMW's
/// tests reopen every kind of saved work through it, so a file CDMW writes that the editor
/// would refuse fails a test instead of closing the editor (2026-11-24).
fn try_validate_cdmw_session() -> bool {
    let mut arguments = env::args().skip(1);
    if arguments.next().as_deref() != Some("--validate-cdmw-session") {
        return false;
    }
    let outcome = match arguments.next() {
        None => {
            serde_json::json!({"ok": false, "error": "--validate-cdmw-session requires a manifest path"})
        }
        Some(path) => match cdmw_session::LoadedCdmwSessionPackage::load(Path::new(&path)) {
            Ok(_) => serde_json::json!({"ok": true}),
            Err(error) => serde_json::json!({"ok": false, "error": error.to_string()}),
        },
    };
    println!("{outcome}");
    true
}

fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
        .with_target(false)
        .with_writer(std::io::stderr)
        .try_init()
        .ok();
    if texture_view::try_run()? || new_item_ui::try_run()? || try_validate_cdmw_session() {
        return Ok(());
    }
    let options = parse_startup_options()?;
    if let Some(path) = options.control_contract_json {
        control_contract::write_control_contract(&path)?;
        return Ok(());
    }
    if let Some(manifest_path) = options
        .capture_cdmw_session
        .as_ref()
        .or(options.capture_cdmw_preview_session.as_ref())
    {
        if let Some(output_root) = options.capture_audit_output.as_deref() {
            capture_cdmw_audit_session(
                manifest_path,
                output_root,
                options.capture_cdmw_preview_session.is_some(),
                options.capture_audit_full_model_only,
                options.capture_audit_repetitions.unwrap_or(1),
            )?;
        } else {
            let output_path = options
                .capture_output
                .as_deref()
                .context("CDMW capture requires --capture-output <bmp>")?;
            capture_cdmw_session_lit(
                manifest_path,
                output_path,
                options.capture_report_json.as_deref(),
                options.capture_cdmw_preview_session.is_some(),
                options.capture_camera(),
                options.capture_material_index,
                options.capture_size.unwrap_or(1_024),
                None,
                options
                    .capture_lighting_preset
                    .unwrap_or(cdmw_render_wgpu::LightingPreset::NeutralStudio),
                options.capture_background,
            )?;
        }
        return Ok(());
    }
    if let Some(manifest_path) = options.cdmw_preview_session {
        let parent_hwnd = options
            .embedded_parent_hwnd
            .context("--cdmw-preview-session requires --embedded-parent-hwnd <decimal>")?;
        let event_loop = EventLoop::new().context("failed to create the Windows event loop")?;
        event_loop.set_control_flow(ControlFlow::Wait);
        // One process, two modes (P4 V3): Browse's helper can enter edit in place.
        let (preview, route) = cdmw_preview::PreviewApplication::open_routed(
            &manifest_path,
            parent_hwnd,
            event_loop.create_proxy(),
        )?;
        let mut application =
            engine::EngineApplication::new(preview, route, parent_hwnd, event_loop.create_proxy());
        event_loop
            .run_app(&mut application)
            .context("Preview event loop failed")?;
        return Ok(());
    }
    let event_loop = EventLoop::new().context("failed to create the Windows event loop")?;
    event_loop.set_control_flow(ControlFlow::Wait);
    let mut application = if options.cdmw_session_pending {
        // Window, device and pipelines first; the session arrives as `open_session`.
        let proxy = event_loop.create_proxy();
        let input = PendingSessionInput::start(Some(Box::new(move || {
            let _ = proxy.send_event(());
        })));
        LabApplication::new_pending(input, options.embedded_parent_hwnd)
    } else if let Some(manifest_path) = options.cdmw_session {
        let proxy = event_loop.create_proxy();
        let (bridge, document) = CdmwBridge::open_with_wake(
            &manifest_path,
            Some(Box::new(move || {
                let _ = proxy.send_event(());
            })),
        )
        .with_context(|| format!("failed to open CDMW session {}", manifest_path.display()))?;
        LabApplication::new_cdmw(bridge, document, options.embedded_parent_hwnd)?
    } else {
        LabApplication::new(options.mesh_path, options.archive_root)
    };
    event_loop
        .run_app(&mut application)
        .context("Mesh Editor event loop failed")?;
    Ok(())
}

#[derive(Debug, Default)]
struct StartupOptions {
    mesh_path: Option<PathBuf>,
    archive_root: Option<PathBuf>,
    cdmw_session: Option<PathBuf>,
    cdmw_session_pending: bool,
    cdmw_preview_session: Option<PathBuf>,
    capture_cdmw_session: Option<PathBuf>,
    capture_cdmw_preview_session: Option<PathBuf>,
    capture_output: Option<PathBuf>,
    capture_audit_output: Option<PathBuf>,
    capture_audit_full_model_only: bool,
    capture_audit_repetitions: Option<u32>,
    capture_report_json: Option<PathBuf>,
    capture_size: Option<u32>,
    capture_yaw_degrees: Option<f32>,
    capture_pitch_degrees: Option<f32>,
    capture_material_index: Option<u32>,
    capture_lighting_preset: Option<cdmw_render_wgpu::LightingPreset>,
    capture_background: Option<[f32; 4]>,
    control_contract_json: Option<PathBuf>,
    embedded_parent_hwnd: Option<u64>,
}

fn parse_startup_options() -> Result<StartupOptions> {
    parse_startup_options_from(env::args().skip(1))
}

fn parse_startup_options_from(
    arguments: impl IntoIterator<Item = String>,
) -> Result<StartupOptions> {
    let mut arguments = arguments.into_iter();
    let mut options = StartupOptions::default();
    while let Some(argument) = arguments.next() {
        match argument.as_str() {
            "--mesh" => options.mesh_path = Some(required_path(&mut arguments, "--mesh")?),
            "--archive-root" => {
                options.archive_root = Some(required_path(&mut arguments, "--archive-root")?);
            }
            "--cdmw-session" => {
                options.cdmw_session = Some(required_path(&mut arguments, "--cdmw-session")?);
            }
            "--cdmw-session-pending" => options.cdmw_session_pending = true,
            "--cdmw-preview-session" => {
                options.cdmw_preview_session =
                    Some(required_path(&mut arguments, "--cdmw-preview-session")?);
            }
            "--capture-cdmw-session" => {
                options.capture_cdmw_session =
                    Some(required_path(&mut arguments, "--capture-cdmw-session")?);
            }
            "--capture-cdmw-preview-session" => {
                options.capture_cdmw_preview_session = Some(required_path(
                    &mut arguments,
                    "--capture-cdmw-preview-session",
                )?);
            }
            "--capture-output" => {
                options.capture_output = Some(required_path(&mut arguments, "--capture-output")?);
            }
            "--capture-size" => {
                options.capture_size = Some(required_u32(&mut arguments, "--capture-size")?);
            }
            "--capture-audit-output" => {
                options.capture_audit_output =
                    Some(required_path(&mut arguments, "--capture-audit-output")?);
            }
            "--capture-audit-full-model-only" => {
                options.capture_audit_full_model_only = true;
            }
            "--capture-audit-repetitions" => {
                options.capture_audit_repetitions =
                    Some(required_u32(&mut arguments, "--capture-audit-repetitions")?);
            }
            "--capture-report-json" => {
                options.capture_report_json =
                    Some(required_path(&mut arguments, "--capture-report-json")?);
            }
            "--capture-yaw-degrees" => {
                options.capture_yaw_degrees =
                    Some(required_f32(&mut arguments, "--capture-yaw-degrees")?);
            }
            "--capture-pitch-degrees" => {
                options.capture_pitch_degrees =
                    Some(required_f32(&mut arguments, "--capture-pitch-degrees")?);
            }
            "--capture-lighting-preset" => {
                let id = arguments
                    .next()
                    .context("--capture-lighting-preset requires a preset id")?;
                options.capture_lighting_preset = Some(
                    cdmw_render_wgpu::LightingPreset::from_id(&id)
                        .with_context(|| format!("unknown lighting preset {id}"))?,
                );
            }
            "--capture-background" => {
                let raw = arguments
                    .next()
                    .context("--capture-background requires a #RRGGBB hex colour")?;
                let [r, g, b] = view_modes::parse_hex_colour(&raw)
                    .with_context(|| format!("invalid --capture-background colour '{raw}'"))?;
                options.capture_background = Some([
                    f32::from(r) / 255.0,
                    f32::from(g) / 255.0,
                    f32::from(b) / 255.0,
                    1.0,
                ]);
            }
            "--capture-material-index" => {
                options.capture_material_index =
                    Some(required_u32(&mut arguments, "--capture-material-index")?);
            }
            "--control-contract-json" => {
                options.control_contract_json =
                    Some(required_path(&mut arguments, "--control-contract-json")?);
            }
            "--embedded-parent-hwnd" => {
                let value = arguments
                    .next()
                    .context("--embedded-parent-hwnd requires a decimal HWND")?;
                let hwnd = value
                    .parse::<u64>()
                    .with_context(|| format!("invalid --embedded-parent-hwnd value '{value}'"))?;
                if hwnd == 0 {
                    bail!("--embedded-parent-hwnd must be greater than zero");
                }
                options.embedded_parent_hwnd = Some(hwnd);
            }
            _ => {}
        }
    }
    if options.cdmw_session.is_some()
        && (options.mesh_path.is_some()
            || options.archive_root.is_some()
            || options.capture_cdmw_session.is_some()
            || options.capture_cdmw_preview_session.is_some()
            || options.cdmw_preview_session.is_some())
    {
        bail!("--cdmw-session cannot be combined with standalone or capture options");
    }
    let capture_requested =
        options.capture_cdmw_session.is_some() || options.capture_cdmw_preview_session.is_some();
    if options.capture_cdmw_session.is_some() && options.capture_cdmw_preview_session.is_some() {
        bail!("only one CDMW capture package type may be supplied");
    }
    if capture_requested
        && (options.mesh_path.is_some()
            || options.archive_root.is_some()
            || options.control_contract_json.is_some()
            || options.cdmw_preview_session.is_some())
    {
        bail!("--capture-cdmw-session cannot be combined with windowed or contract options");
    }
    let capture_output_count = usize::from(options.capture_output.is_some())
        + usize::from(options.capture_audit_output.is_some());
    if capture_requested != (capture_output_count == 1) {
        bail!(
            "a CDMW capture package and exactly one of --capture-output or --capture-audit-output must be supplied together"
        );
    }
    if options.capture_report_json.is_some() && options.capture_output.is_none() {
        bail!("--capture-report-json requires --capture-output");
    }
    if let Some(size) = options.capture_size
        && (options.capture_output.is_none() || !(64..=2_048).contains(&size))
    {
        bail!("--capture-size requires --capture-output and a size within 64..2048");
    }
    if options.capture_audit_full_model_only && options.capture_audit_output.is_none() {
        bail!("--capture-audit-full-model-only requires --capture-audit-output");
    }
    if let Some(repetitions) = options.capture_audit_repetitions {
        if options.capture_audit_output.is_none() {
            bail!("--capture-audit-repetitions requires --capture-audit-output");
        }
        if !options.capture_audit_full_model_only {
            bail!("--capture-audit-repetitions requires --capture-audit-full-model-only");
        }
        if !(1..=100).contains(&repetitions) {
            bail!("--capture-audit-repetitions must be within 1..100");
        }
    }
    if options.capture_yaw_degrees.is_some() != options.capture_pitch_degrees.is_some() {
        bail!("--capture-yaw-degrees and --capture-pitch-degrees must be supplied together");
    }
    if (options.capture_yaw_degrees.is_some()
        || options.capture_material_index.is_some()
        || options.capture_lighting_preset.is_some()
        || options.capture_background.is_some())
        && options.capture_output.is_none()
    {
        bail!("capture camera, material, and background options require --capture-output");
    }
    if options
        .capture_pitch_degrees
        .is_some_and(|value| value.abs() > 89.0)
    {
        bail!("--capture-pitch-degrees must be within -89..89");
    }
    if options.cdmw_preview_session.is_some()
        && (options.mesh_path.is_some()
            || options.archive_root.is_some()
            || options.control_contract_json.is_some())
    {
        bail!("--cdmw-preview-session cannot be combined with standalone or contract options");
    }
    if options.cdmw_session_pending
        && (options.cdmw_session.is_some()
            || options.cdmw_preview_session.is_some()
            || options.mesh_path.is_some()
            || options.archive_root.is_some()
            || options.control_contract_json.is_some()
            || capture_requested)
    {
        bail!(
            "--cdmw-session-pending cannot be combined with a session, standalone, capture or contract option"
        );
    }
    if options.cdmw_session_pending && options.embedded_parent_hwnd.is_none() {
        bail!("--cdmw-session-pending requires --embedded-parent-hwnd");
    }
    if options.embedded_parent_hwnd.is_some()
        && options.cdmw_session.is_none()
        && !options.cdmw_session_pending
        && options.cdmw_preview_session.is_none()
    {
        bail!(
            "--embedded-parent-hwnd requires --cdmw-session, --cdmw-session-pending or --cdmw-preview-session"
        );
    }
    if options.cdmw_preview_session.is_some() && options.embedded_parent_hwnd.is_none() {
        bail!("--cdmw-preview-session requires --embedded-parent-hwnd");
    }
    Ok(options)
}

fn required_path(arguments: &mut impl Iterator<Item = String>, option: &str) -> Result<PathBuf> {
    arguments
        .next()
        .filter(|value| !value.trim().is_empty())
        .map(PathBuf::from)
        .with_context(|| format!("{option} requires a path"))
}

fn required_f32(arguments: &mut impl Iterator<Item = String>, option: &str) -> Result<f32> {
    let value = arguments
        .next()
        .with_context(|| format!("{option} requires a number"))?;
    let parsed = value
        .parse::<f32>()
        .with_context(|| format!("invalid {option} value '{value}'"))?;
    if !parsed.is_finite() {
        bail!("{option} must be finite");
    }
    Ok(parsed)
}

fn required_u32(arguments: &mut impl Iterator<Item = String>, option: &str) -> Result<u32> {
    let value = arguments
        .next()
        .with_context(|| format!("{option} requires a non-negative integer"))?;
    value
        .parse::<u32>()
        .with_context(|| format!("invalid {option} value '{value}'"))
}

impl StartupOptions {
    fn capture_camera(&self) -> Option<HeadlessMaterialCaptureCamera> {
        self.capture_yaw_degrees
            .zip(self.capture_pitch_degrees)
            .map(
                |(yaw_degrees, pitch_degrees)| HeadlessMaterialCaptureCamera {
                    yaw_degrees,
                    pitch_degrees,
                },
            )
    }
}

#[derive(Debug, Clone)]
struct CdmwCapturePaths {
    textured: PathBuf,
    base_color: PathBuf,
    part_id: PathBuf,
    report: PathBuf,
}

static CAPTURE_TEMP_SEQUENCE: AtomicU64 = AtomicU64::new(1);

#[derive(Debug)]
struct CdmwCapturePublication {
    final_paths: CdmwCapturePaths,
    temporary_paths: CdmwCapturePaths,
    published_paths: Vec<PathBuf>,
    committed: bool,
}

impl CdmwCapturePublication {
    fn reserve(final_paths: CdmwCapturePaths) -> Result<Self> {
        let mut reserved = Vec::with_capacity(4);
        for final_path in final_paths.iter() {
            if let Err(error) = reject_existing_capture_target(final_path) {
                for path in reserved {
                    let _ = fs::remove_file(path);
                }
                return Err(error);
            }
            match reserve_capture_temporary(final_path) {
                Ok(path) => reserved.push(path),
                Err(error) => {
                    for path in reserved {
                        let _ = fs::remove_file(path);
                    }
                    return Err(error);
                }
            }
        }
        let temporary_paths = CdmwCapturePaths {
            textured: reserved.remove(0),
            base_color: reserved.remove(0),
            part_id: reserved.remove(0),
            report: reserved.remove(0),
        };
        Ok(Self {
            final_paths,
            temporary_paths,
            published_paths: Vec::new(),
            committed: false,
        })
    }

    fn publish(mut self) -> Result<CdmwCapturePaths> {
        for (temporary, final_path) in self.temporary_paths.iter().zip(self.final_paths.iter()) {
            reject_existing_capture_target(final_path)?;
            fs::rename(temporary, final_path).with_context(|| {
                format!(
                    "failed to atomically publish capture {}",
                    final_path.display()
                )
            })?;
            self.published_paths.push(final_path.to_path_buf());
        }
        self.committed = true;
        Ok(self.final_paths.clone())
    }
}

impl Drop for CdmwCapturePublication {
    fn drop(&mut self) {
        for path in self.temporary_paths.iter() {
            let _ = fs::remove_file(path);
        }
        if !self.committed {
            for path in &self.published_paths {
                let _ = fs::remove_file(path);
            }
        }
    }
}

impl CdmwCapturePaths {
    fn iter(&self) -> impl Iterator<Item = &Path> {
        [
            self.textured.as_path(),
            self.base_color.as_path(),
            self.part_id.as_path(),
            self.report.as_path(),
        ]
        .into_iter()
    }
}

fn cdmw_capture_paths(output: &Path, report: Option<&Path>) -> Result<CdmwCapturePaths> {
    if output
        .extension()
        .and_then(|extension| extension.to_str())
        .is_none_or(|extension| !extension.eq_ignore_ascii_case("bmp"))
    {
        bail!("--capture-output must name a .bmp file");
    }
    let stem = output
        .file_stem()
        .and_then(|value| value.to_str())
        .filter(|value| !value.trim().is_empty())
        .context("--capture-output must have a file name")?;
    let parent = output.parent().unwrap_or_else(|| Path::new(""));
    let report = report.map_or_else(
        || parent.join(format!("{stem}-report.json")),
        Path::to_path_buf,
    );
    if report
        .extension()
        .and_then(|extension| extension.to_str())
        .is_none_or(|extension| !extension.eq_ignore_ascii_case("json"))
    {
        bail!("--capture-report-json must name a .json file");
    }
    Ok(CdmwCapturePaths {
        textured: output.to_path_buf(),
        base_color: parent.join(format!("{stem}-base-color.bmp")),
        part_id: parent.join(format!("{stem}-part-id.bmp")),
        report,
    })
}

fn validated_cdmw_capture_paths(
    paths: &CdmwCapturePaths,
    session_root: &Path,
) -> Result<CdmwCapturePaths> {
    let session_root = fs::canonicalize(session_root).with_context(|| {
        format!(
            "failed to canonicalize CDMW session root {}",
            session_root.display()
        )
    })?;
    let mut resolved = Vec::with_capacity(4);
    let mut distinct = HashSet::with_capacity(4);
    for path in paths.iter() {
        let path = canonical_new_capture_target(path, &session_root)?;
        let key = path.to_string_lossy().to_lowercase();
        if !distinct.insert(key) {
            bail!("capture outputs must name four distinct files");
        }
        resolved.push(path);
    }
    Ok(CdmwCapturePaths {
        textured: resolved.remove(0),
        base_color: resolved.remove(0),
        part_id: resolved.remove(0),
        report: resolved.remove(0),
    })
}

fn canonical_new_capture_target(path: &Path, session_root: &Path) -> Result<PathBuf> {
    let absolute = if path.is_absolute() {
        path.to_path_buf()
    } else {
        env::current_dir()
            .context("failed to resolve the current capture directory")?
            .join(path)
    };
    if absolute
        .components()
        .any(|component| matches!(component, std::path::Component::ParentDir))
    {
        bail!(
            "capture output paths cannot contain parent traversal: {}",
            path.display()
        );
    }
    let file_name = absolute
        .file_name()
        .filter(|name| !name.is_empty())
        .context("capture output must have a file name")?
        .to_owned();
    let requested_parent = absolute
        .parent()
        .context("capture output has no parent directory")?;
    let mut existing_parent = requested_parent;
    let mut missing_components = Vec::new();
    while !existing_parent.exists() {
        let name = existing_parent
            .file_name()
            .context("capture output has no existing ancestor")?;
        missing_components.push(name.to_owned());
        existing_parent = existing_parent
            .parent()
            .context("capture output has no existing ancestor")?;
    }
    let mut resolved_parent = fs::canonicalize(existing_parent).with_context(|| {
        format!(
            "failed to canonicalize capture directory {}",
            existing_parent.display()
        )
    })?;
    for component in missing_components.iter().rev() {
        resolved_parent.push(component);
    }
    if resolved_parent == session_root || resolved_parent.starts_with(session_root) {
        bail!(
            "capture outputs must be outside the CDMW session directory {}",
            session_root.display()
        );
    }
    fs::create_dir_all(&resolved_parent).with_context(|| {
        format!(
            "failed to create capture directory {}",
            resolved_parent.display()
        )
    })?;
    resolved_parent = fs::canonicalize(&resolved_parent).with_context(|| {
        format!(
            "failed to canonicalize capture directory {}",
            resolved_parent.display()
        )
    })?;
    if resolved_parent == session_root || resolved_parent.starts_with(session_root) {
        bail!(
            "capture outputs must be outside the CDMW session directory {}",
            session_root.display()
        );
    }
    let target = resolved_parent.join(file_name);
    reject_existing_capture_target(&target)?;
    Ok(target)
}

fn reject_existing_capture_target(path: &Path) -> Result<()> {
    match fs::symlink_metadata(path) {
        Ok(_) => bail!(
            "capture output already exists and will not be overwritten: {}",
            path.display()
        ),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error)
            .with_context(|| format!("failed to inspect capture output {}", path.display())),
    }
}

fn reserve_capture_temporary(final_path: &Path) -> Result<PathBuf> {
    let parent = final_path
        .parent()
        .context("capture output has no parent directory")?;
    let file_name = final_path
        .file_name()
        .and_then(|name| name.to_str())
        .context("capture output file name is not valid Unicode")?;
    for _ in 0..128 {
        let sequence = CAPTURE_TEMP_SEQUENCE.fetch_add(1, Ordering::Relaxed);
        let temporary = parent.join(format!(
            ".{file_name}.cdmw-capture-{}-{sequence}.tmp",
            std::process::id()
        ));
        match fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temporary)
        {
            Ok(_) => return Ok(temporary),
            Err(error) if error.kind() == ErrorKind::AlreadyExists => continue,
            Err(error) => {
                return Err(error).with_context(|| {
                    format!(
                        "failed to reserve capture temporary file {}",
                        temporary.display()
                    )
                });
            }
        }
    }
    bail!(
        "failed to reserve a unique capture temporary beside {}",
        final_path.display()
    )
}

fn frame_stats_json(stats: &HeadlessFrameStats) -> Value {
    json!({
        "non_background_pixels": stats.non_background_pixels,
        "mean_luma_255": stats.mean_luma_255,
        "p05_luma_255": stats.p05_luma_255,
        "p50_luma_255": stats.p50_luma_255,
        "p95_luma_255": stats.p95_luma_255,
        "mean_chroma_255": stats.mean_chroma_255,
        "near_white_percent": stats.near_white_percent,
        "light_pixel_percent": stats.light_pixel_percent,
    })
}

/// `gpu` is a renderer's device in this process (P4 V5's package captures);
/// without it the capture creates a device of its own, as a capture process does.
#[cfg_attr(not(test), allow(dead_code))]
#[allow(clippy::too_many_arguments)]
pub(crate) fn capture_cdmw_session(
    manifest_path: &Path,
    output_path: &Path,
    report_path: Option<&Path>,
    preview_package: bool,
    camera: Option<HeadlessMaterialCaptureCamera>,
    isolated_material_index: Option<u32>,
    size: u32,
    gpu: Option<&cdmw_render_wgpu::SharedGpu>,
) -> Result<()> {
    capture_cdmw_session_lit(
        manifest_path,
        output_path,
        report_path,
        preview_package,
        camera,
        isolated_material_index,
        size,
        gpu,
        cdmw_render_wgpu::LightingPreset::NeutralStudio,
        None,
    )
}

/// `capture_cdmw_session` under a chosen lighting preset (`--capture-lighting-preset`)
/// and optional background colour (`--capture-background`).
#[allow(clippy::too_many_arguments)]
pub(crate) fn capture_cdmw_session_lit(
    manifest_path: &Path,
    output_path: &Path,
    report_path: Option<&Path>,
    preview_package: bool,
    camera: Option<HeadlessMaterialCaptureCamera>,
    isolated_material_index: Option<u32>,
    size: u32,
    gpu: Option<&cdmw_render_wgpu::SharedGpu>,
    lighting_preset: cdmw_render_wgpu::LightingPreset,
    background_colour: Option<[f32; 4]>,
) -> Result<()> {
    let requested_paths = cdmw_capture_paths(output_path, report_path)?;
    let loaded = if preview_package {
        LoadedCdmwSessionPackage::load_preview(manifest_path)
    } else {
        LoadedCdmwSessionPackage::load(manifest_path)
    };
    let mut package = loaded.with_context(|| {
        format!(
            "failed to load CDMW capture package {}",
            manifest_path.display()
        )
    })?;
    let paths = validated_cdmw_capture_paths(&requested_paths, package.root())?;
    let publication = CdmwCapturePublication::reserve(paths.clone())?;
    let temporary_paths = &publication.temporary_paths;
    let source_lod_index = package.source_lod_index();
    let lod_count = package.document().lods.len();
    let mut snapshot = WorkingMesh::from_document_lod(package.document(), source_lod_index)
        .with_context(|| format!("capture could not create LOD{source_lod_index}"))?
        .draw_snapshot();
    let session_id = package.manifest().session_id.clone();
    let process_generation = package.manifest().process_generation;
    let source_path = package
        .manifest()
        .source
        .get("path")
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_owned();
    let mut textures = package.take_textures();
    let mut layers = package.take_layers();
    let presentations = package.take_material_presentations();
    let mut owned_factors = presentations
        .iter()
        .map(|presentation| {
            (
                cdmw_material_preview_factors(presentation),
                cdmw_material_ownership(presentation, lod_count),
            )
        })
        .collect::<Vec<_>>();
    let references = package.take_reference_pieces();
    let mut reference_offset = cdmw_references::material_offset(Some(package.document()));
    cdmw_references::append_to_snapshot(&mut snapshot, &references, reference_offset);
    for piece in references {
        for mut texture in piece.textures {
            let ownership = texture
                .material_indices_by_lod
                .first()
                .cloned()
                .unwrap_or_default()
                .into_iter()
                .map(|index| index + reference_offset)
                .collect::<Vec<_>>();
            texture.material_indices_by_lod = vec![ownership; lod_count];
            textures.push(texture);
        }
        for presentation in piece
            .material_presentations
            .iter()
            .filter(|row| row.lod_index == 0)
        {
            owned_factors.push((
                cdmw_material_preview_factors(presentation),
                vec![vec![presentation.material_index + reference_offset]; lod_count],
            ));
        }
        for layer in piece.layers.iter().filter(|layer| layer.lod_index == 0) {
            for lod_index in 0..lod_count {
                let mut shifted = layer.clone();
                shifted.lod_index = lod_index;
                shifted.material_index += reference_offset;
                layers.push(shifted);
            }
        }
        reference_offset += piece.part_count;
    }
    let texture_uploads = textures
        .iter()
        .map(|texture| HeadlessMaterialTexture {
            bytes: &texture.bytes,
            role: texture.role,
            material_indices_by_lod: &texture.material_indices_by_lod,
        })
        .collect::<Vec<_>>();
    let factor_uploads = owned_factors
        .iter()
        .map(|(factors, ownership)| HeadlessMaterialFactors {
            factors: *factors,
            material_indices_by_lod: ownership,
        })
        .collect::<Vec<_>>();
    let verified_hashes = textures
        .iter()
        .map(|texture| texture.metadata.source_sha256.as_str())
        .collect::<Vec<_>>();
    let report = pollster::block_on(
        cdmw_render_wgpu::run_headless_verified_layered_material_capture_batch_lit_with_background(
            gpu,
            &snapshot,
            &texture_uploads,
            &factor_uploads,
            &layers,
            &[HeadlessMaterialCaptureRequest {
                options: HeadlessMaterialCaptureOptions {
                    width: size,
                    height: size,
                    lod_index: source_lod_index,
                    camera,
                    isolated_material_index,
                },
                output: HeadlessMaterialCaptureOutput {
                    textured_bmp: &temporary_paths.textured,
                    base_color_bmp: &temporary_paths.base_color,
                    part_id_bmp: &temporary_paths.part_id,
                    normal_map: None,
                    material_response: None,
                    layer_mask: None,
                },
            }],
            &verified_hashes,
            lighting_preset,
            background_colour,
        ),
    )
    .context("CDMW material capture failed")?
    .pop()
    .context("CDMW material capture returned no frame")?;
    let owners = report
        .owner_coverage
        .iter()
        .map(|owner| {
            json!({
                "material_index": owner.material_index,
                "part_id": owner.part_id,
                "pixel_count": owner.pixel_count,
                "frame_percent": owner.frame_percent,
                "textured_mean_luma_255": owner.textured_mean_luma_255,
                "textured_mean_chroma_255": owner.textured_mean_chroma_255,
                "base_color_mean_luma_255": owner.base_color_mean_luma_255,
                "base_color_mean_chroma_255": owner.base_color_mean_chroma_255,
            })
        })
        .collect::<Vec<_>>();
    let payload = json!({
        "schema": if preview_package {
            "cdmw_rust_preview_material_capture_v1"
        } else {
            "cdmw_rust_mesh_material_capture_v1"
        },
        "renderer": "wgpu_d3d12_rust",
        "session_id": session_id,
        "process_generation": process_generation,
        "source_path": source_path,
        "source_lod_index": source_lod_index,
        "adapter": {
            "name": report.adapter.name,
            "backend": report.adapter.backend,
            "device_type": report.adapter.device_type,
            "driver": report.adapter.driver,
            "driver_info": report.adapter.driver_info,
        },
        "quality": {
            "sample_count": report.sample_count,
            "anisotropy_clamp": report.anisotropy_clamp,
        },
        "dimensions": [report.width, report.height],
        "camera": {
            "yaw_degrees": report.camera_yaw_degrees,
            "pitch_degrees": report.camera_pitch_degrees,
            "mapping": "cdmw_rust_orbit_perspective_v1",
        },
        "isolated_material_index": report.isolated_material_index,
        "dds_textures_uploaded": report.dds_textures_uploaded,
        "texture_bound_materials": report.texture_bound_materials,
        "active_material_bindings": report.active_material_bindings,
        "material_ranges_rendered": report.material_ranges_rendered,
        "frames": {
            "textured": frame_stats_json(&report.textured),
            "base_color": frame_stats_json(&report.base_color),
            "part_id": frame_stats_json(&report.part_id),
        },
        "owner_coverage": owners,
        "outputs": {
            "textured_bmp": paths.textured.display().to_string(),
            "base_color_bmp": paths.base_color.display().to_string(),
            "part_id_bmp": paths.part_id.display().to_string(),
            "report_json": paths.report.display().to_string(),
        }
    });
    fs::write(
        &temporary_paths.report,
        serde_json::to_vec_pretty(&payload)?,
    )
    .with_context(|| {
        format!(
            "failed to write capture report temporary {}",
            temporary_paths.report.display()
        )
    })?;
    let paths = publication.publish()?;
    eprintln!(
        "CDMW material capture wrote {} and {}",
        paths.textured.display(),
        paths.report.display()
    );
    Ok(())
}

const MATERIAL_AUDIT_VIEWS: [(&str, f32, f32); 6] = [
    ("front", 0.0, 0.0),
    ("three-quarter-front", -35.0, 20.0),
    ("side", 90.0, 0.0),
    ("back", 180.0, 0.0),
    ("slightly-above", -35.0, -28.0),
    ("slightly-below", -35.0, 28.0),
];
const MATERIAL_AUDIT_REGION_VIEWS: [(&str, f32, f32); 2] =
    [("front", 0.0, 0.0), ("oblique", -35.0, 20.0)];

#[derive(Debug)]
struct MaterialAuditCapturePaths {
    repetition_index: u32,
    capture_kind: &'static str,
    name: String,
    requested_yaw_degrees: f32,
    requested_pitch_degrees: f32,
    camera: HeadlessMaterialCaptureCamera,
    material_index: Option<u32>,
    textured: PathBuf,
    base_color: PathBuf,
    part_id: PathBuf,
    normal_map: PathBuf,
    material_response: PathBuf,
    layer_mask: PathBuf,
}

fn capture_cdmw_audit_session(
    manifest_path: &Path,
    output_root: &Path,
    preview_package: bool,
    full_model_only: bool,
    repetitions: u32,
) -> Result<()> {
    let audit_started = Instant::now();
    let loaded = if preview_package {
        LoadedCdmwSessionPackage::load_preview(manifest_path)
    } else {
        LoadedCdmwSessionPackage::load(manifest_path)
    };
    let mut package = loaded.with_context(|| {
        format!(
            "failed to load CDMW audit package {}",
            manifest_path.display()
        )
    })?;
    let package_load_complete_ms = audit_started.elapsed().as_secs_f64() * 1_000.0;
    let output_root = create_material_audit_root(output_root, package.root())?;
    let source_lod_index = package.source_lod_index();
    let lod_count = package.document().lods.len();
    let snapshot = WorkingMesh::from_document_lod(package.document(), source_lod_index)
        .with_context(|| format!("audit capture could not create LOD{source_lod_index}"))?
        .draw_snapshot();
    let session_id = package.manifest().session_id.clone();
    let process_generation = package.manifest().process_generation;
    let source_path = package
        .manifest()
        .source
        .get("path")
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_owned();
    let source_dds_metrics = material_audit_source_dds_metrics(
        package.manifest().preview_core_material_graph.as_ref(),
        package.material_composition_metrics(),
    );
    let material_indices = snapshot
        .triangle_materials
        .iter()
        .copied()
        .collect::<BTreeSet<_>>();
    if material_indices.is_empty() {
        bail!("CDMW audit package has no material-owned triangles");
    }
    let base_camera = material_audit_base_camera(&snapshot);
    let textures = package.take_textures();
    let layers = package.take_layers();
    let mut runtime_dds_metrics = material_audit_runtime_dds_metrics(&textures, &layers)?;
    let expected_physical_upload_count = runtime_dds_metrics
        .get("resource_count")
        .and_then(Value::as_u64)
        .context("runtime DDS metrics omitted the physical upload count")?;
    let presentations = package.take_material_presentations();
    let owned_factors = presentations
        .iter()
        .map(|presentation| {
            (
                cdmw_material_preview_factors(presentation),
                cdmw_material_ownership(presentation, lod_count),
            )
        })
        .collect::<Vec<_>>();
    let texture_uploads = textures
        .iter()
        .map(|texture| HeadlessMaterialTexture {
            bytes: &texture.bytes,
            role: texture.role,
            material_indices_by_lod: &texture.material_indices_by_lod,
        })
        .collect::<Vec<_>>();
    let factor_uploads = owned_factors
        .iter()
        .map(|(factors, ownership)| HeadlessMaterialFactors {
            factors: *factors,
            material_indices_by_lod: ownership,
        })
        .collect::<Vec<_>>();
    let mut capture_paths = Vec::new();
    for repetition_index in 0..repetitions {
        let repetition_root = if repetitions == 1 {
            output_root.clone()
        } else {
            output_root
                .join("warm-repetitions")
                .join(format!("repetition-{:03}", repetition_index + 1))
        };
        for (name, yaw_degrees, pitch_degrees) in MATERIAL_AUDIT_VIEWS {
            capture_paths.push(material_audit_paths(
                &repetition_root.join("full-model"),
                "full_model",
                name,
                base_camera,
                yaw_degrees,
                pitch_degrees,
                None,
                repetition_index,
            ));
        }
    }
    if !full_model_only {
        for material_index in material_indices.iter().copied() {
            let material_root = output_root
                .join("material-regions")
                .join(format!("material-{material_index:04}"));
            for (name, yaw_degrees, pitch_degrees) in MATERIAL_AUDIT_REGION_VIEWS {
                capture_paths.push(material_audit_paths(
                    &material_root,
                    "material_region",
                    name,
                    base_camera,
                    yaw_degrees,
                    pitch_degrees,
                    Some(material_index),
                    0,
                ));
            }
        }
    }
    for paths in &capture_paths {
        fs::create_dir_all(
            paths
                .textured
                .parent()
                .context("material audit capture path has no parent")?,
        )?;
    }
    let requests = capture_paths
        .iter()
        .map(|paths| {
            let isolated_region = paths.material_index.is_some();
            HeadlessMaterialCaptureRequest {
                options: HeadlessMaterialCaptureOptions {
                    width: 768,
                    height: 768,
                    lod_index: source_lod_index,
                    camera: Some(paths.camera),
                    isolated_material_index: paths.material_index,
                },
                output: HeadlessMaterialCaptureOutput {
                    textured_bmp: &paths.textured,
                    base_color_bmp: &paths.base_color,
                    part_id_bmp: &paths.part_id,
                    normal_map: isolated_region.then_some(paths.normal_map.as_path()),
                    material_response: isolated_region.then_some(paths.material_response.as_path()),
                    layer_mask: isolated_region.then_some(paths.layer_mask.as_path()),
                },
            }
        })
        .collect::<Vec<_>>();
    let renderer_start_offset_ms = audit_started.elapsed().as_secs_f64() * 1_000.0;
    let renderer_started = Instant::now();
    let verified_hashes = textures
        .iter()
        .map(|texture| texture.metadata.source_sha256.as_str())
        .collect::<Vec<_>>();
    let reports = pollster::block_on(
        cdmw_render_wgpu::run_headless_verified_layered_material_capture_batch(
            &snapshot,
            &texture_uploads,
            &factor_uploads,
            &layers,
            &requests,
            &verified_hashes,
        ),
    )
    .context("CDMW material audit capture failed")?;
    let physical_uploads_conserved = reports
        .iter()
        .all(|report| u64::from(report.dds_textures_uploaded) == expected_physical_upload_count);
    if let Some(metrics) = runtime_dds_metrics.as_object_mut() {
        metrics.insert(
            "renderer_reported_upload_count".to_owned(),
            json!(
                reports
                    .first()
                    .map_or(0, |report| report.dds_textures_uploaded)
            ),
        );
        metrics.insert(
            "renderer_uploads_match_unique_binaries".to_owned(),
            json!(physical_uploads_conserved),
        );
    }
    let captures = capture_paths
        .iter()
        .zip(reports.iter())
        .map(|(paths, report)| material_audit_capture_json(paths, report, &output_root))
        .collect::<Result<Vec<_>>>()?;
    let full_model_report_count = usize::try_from(repetitions)
        .ok()
        .and_then(|count| count.checked_mul(MATERIAL_AUDIT_VIEWS.len()))
        .context("material audit repetition count overflowed")?;
    let warm_repetition_wall_ms = reports[..full_model_report_count]
        .chunks(MATERIAL_AUDIT_VIEWS.len())
        .map(|reports| reports.iter().map(|report| report.wall_ms).sum::<f64>())
        .collect::<Vec<_>>();
    let manifest_bytes = fs::read(manifest_path).with_context(|| {
        format!(
            "failed to hash CDMW audit manifest {}",
            manifest_path.display()
        )
    })?;
    let adapter = reports
        .first()
        .map(|report| {
            json!({
                "name": report.adapter.name,
                "backend": report.adapter.backend,
                "device_type": report.adapter.device_type,
                "driver": report.adapter.driver,
                "driver_info": report.adapter.driver_info,
            })
        })
        .unwrap_or(Value::Null);
    let first_report = reports
        .first()
        .context("CDMW material audit produced no capture reports")?;
    let renderer_device_ready_ms = renderer_start_offset_ms + first_report.renderer_device_ready_ms;
    let texture_resources_ready_ms =
        renderer_start_offset_ms + first_report.texture_resources_ready_ms;
    let first_textured_frame_ms = renderer_start_offset_ms + first_report.first_textured_frame_ms;
    let audit_completion_ms = audit_started.elapsed().as_secs_f64() * 1_000.0;
    let payload = json!({
        "schema": "cdmw_rust_material_audit_capture_v2",
        "compatible_schemas": ["cdmw_rust_material_audit_capture_v1"],
        "ok": true,
        "renderer": "wgpu_d3d12_rust",
        "preview_package": preview_package,
        "session_id": session_id,
        "process_generation": process_generation,
        "source_path": source_path,
        "source_lod_index": source_lod_index,
        "source_manifest": {
            "path": manifest_path.display().to_string(),
            "bytes": manifest_bytes.len(),
            "sha256": format!("{:x}", Sha256::digest(&manifest_bytes)),
        },
        "camera_mapping": "cdmw_integrated_startup_relative_perspective_v1",
        "base_camera": {
            "yaw_degrees": base_camera.yaw.to_degrees(),
            "pitch_degrees": base_camera.pitch.to_degrees(),
        },
        "fixed_full_model_view_count": MATERIAL_AUDIT_VIEWS.len(),
        "repetition_count": repetitions,
        "material_indices": material_indices,
        "full_model_only": full_model_only,
        "material_region_view_count": if full_model_only { 0 } else { MATERIAL_AUDIT_REGION_VIEWS.len() },
        "capture_count": captures.len(),
        "warm_cache_proof": {
            "schema": "cdmw_rust_warm_material_capture_v1",
            "valid": repetitions > 1 && full_model_only,
            "package_load_count": 1,
            "renderer_device_count": 1,
            "renderer_batch_count": 1,
            "texture_upload_pass_count": 1,
            "dds_textures_uploaded_once_for_repetition_set": physical_uploads_conserved,
            "package_reloads_between_repetitions": 0,
            "resource_reloads_between_repetitions": 0,
            "full_model_views_per_repetition": MATERIAL_AUDIT_VIEWS.len(),
            "per_repetition_wall_ms": warm_repetition_wall_ms,
        },
        "dds_resources_uploaded_once_for_capture_set": physical_uploads_conserved,
        "source_dds": source_dds_metrics,
        "runtime_dds": runtime_dds_metrics,
        "adapter": adapter,
        "phase_timings": {
            "schema": "cdmw_rust_material_capture_phase_timings_v1",
            "package_load_complete_ms": package_load_complete_ms,
            "renderer_device_ready_ms": renderer_device_ready_ms,
            "texture_resources_ready_ms": texture_resources_ready_ms,
            "first_textured_frame_ms": first_textured_frame_ms,
            "audit_completion_ms": audit_completion_ms,
        },
        "wall_ms": renderer_started.elapsed().as_secs_f64() * 1_000.0,
        "captures": captures,
    });
    let report_path = output_root.join("audit-report.json");
    fs::write(&report_path, serde_json::to_vec_pretty(&payload)?).with_context(|| {
        format!(
            "failed to write material audit report {}",
            report_path.display()
        )
    })?;
    eprintln!(
        "CDMW material audit wrote {} captures to {}",
        requests.len(),
        output_root.display()
    );
    Ok(())
}

fn material_audit_source_dds_metrics(
    graph: Option<&PreviewCoreMaterialGraph>,
    measured: &crate::preview_core_material::PreviewCoreMaterialCompositionMetrics,
) -> Value {
    let Some(graph) = graph else {
        return json!({
            "available": false,
            "each_source_binary_decoded_at_most_once": false,
        });
    };
    let each_source_binary_decoded_at_most_once = measured.source_dds_decode_count
        <= measured.unique_source_dds_count
        && u64::try_from(measured.decoded_source_sha256.len())
            .is_ok_and(|count| count == measured.source_dds_decode_count)
        && measured
            .decoded_source_sha256
            .iter()
            .collect::<BTreeSet<_>>()
            .len()
            == measured.decoded_source_sha256.len();
    let full_decode_complete = graph.quality != "full"
        || measured.source_dds_decode_count == measured.unique_source_dds_count;
    let full_validation_complete = graph.quality != "full"
        || measured.validated_source_sha256.len() as u64 == graph.unique_resource_count;
    json!({
        "available": true,
        "quality": graph.quality,
        "logical_texture_reference_count": graph.source_edge_count,
        "unique_source_dds_count": graph.unique_resource_count,
        "copied_source_dds_count": graph.copied_resource_count,
        "unique_source_dds_bytes": graph.unique_resource_bytes,
        "reused_logical_reference_count": graph.source_edge_count.saturating_sub(graph.unique_resource_count),
        "decode_cache_key": "sha256",
        "measurement": "actual_rust_source_dds_preparation_v2",
        "observed_source_reference_count": measured.source_reference_count,
        "observed_unique_source_dds_count": measured.unique_source_dds_count,
        "observed_source_dds_decode_count": measured.source_dds_decode_count,
        "decoded_source_bytes": measured.decoded_source_bytes,
        "decoded_rgba8_bytes": measured.decoded_rgba8_bytes,
        "decoded_source_sha256": measured.decoded_source_sha256,
        "each_source_binary_decoded_at_most_once": each_source_binary_decoded_at_most_once,
        "full_source_decode_complete": full_decode_complete,
        "full_source_validation_complete": full_validation_complete,
        "validated_source_dds_count": measured.validated_source_sha256.len(),
        "gpu_layer_material_count": measured.gpu_layer_material_count,
    })
}

fn material_audit_runtime_dds_metrics(
    resources: &[CdmwTextureResource],
    layers: &[cdmw_render_wgpu::MaterialLayerSet],
) -> Result<Value> {
    let mut logical_keys = BTreeMap::<(String, String), usize>::new();
    let mut binaries = BTreeMap::<String, (usize, usize)>::new();
    let mut logical_resource_bytes = 0_u64;
    for resource in resources {
        let sha256 = format!("{:x}", Sha256::digest(&resource.bytes));
        let role = format!("{:?}", resource.role);
        *logical_keys.entry((sha256.clone(), role)).or_default() += 1;
        let payload_bytes = resource
            .bytes
            .len()
            .checked_sub(resource.metadata.payload_offset)
            .context("runtime DDS payload offset exceeds its binary length")?;
        binaries
            .entry(sha256)
            .or_insert((resource.bytes.len(), payload_bytes));
        logical_resource_bytes = logical_resource_bytes
            .checked_add(u64::try_from(resource.bytes.len())?)
            .context("runtime DDS byte count overflow")?;
    }
    let mut logical_resource_count = resources.len();
    for texture in layers
        .iter()
        .flat_map(|layer| layer.textures.iter().flatten())
    {
        let metadata = cdmw_texture::inspect_dds(&texture.bytes, texture.role)?;
        let sha = texture.source_sha256.to_ascii_lowercase();
        *logical_keys
            .entry((sha.clone(), format!("{:?}", texture.role)))
            .or_default() += 1;
        binaries.entry(sha).or_insert((
            texture.bytes.len(),
            texture.bytes.len() - metadata.payload_offset,
        ));
        logical_resource_bytes += texture.bytes.len() as u64;
        logical_resource_count += 1;
    }
    let logical_duplicate_binding_count = logical_keys
        .values()
        .map(|count| count.saturating_sub(1))
        .sum::<usize>();
    let unique_binary_bytes = binaries.values().try_fold(0_u64, |total, (bytes, _)| {
        total
            .checked_add(u64::try_from(*bytes)?)
            .context("unique runtime DDS byte count overflow")
    })?;
    let reported_gpu_resident_bytes =
        binaries
            .values()
            .try_fold(0_u64, |total, (_, payload_bytes)| {
                total
                    .checked_add(u64::try_from(*payload_bytes)?)
                    .context("runtime GPU-resident DDS byte count overflow")
            })?;
    Ok(json!({
        "resource_count": binaries.len(),
        "logical_resource_count": logical_resource_count,
        "logical_binding_key_count": logical_keys.len(),
        "logical_duplicate_binding_count": logical_duplicate_binding_count,
        "unique_upload_key_count": binaries.len(),
        "duplicate_upload_key_count": 0,
        "unique_binary_count": binaries.len(),
        "reused_logical_resource_count": logical_resource_count.saturating_sub(binaries.len()),
        "logical_resource_bytes": logical_resource_bytes,
        "uploaded_resource_bytes": unique_binary_bytes,
        "reported_gpu_resident_bytes": reported_gpu_resident_bytes,
        "unique_binary_bytes": unique_binary_bytes,
        "upload_key": "dds_sha256",
        "role_specific_sampling_views_share_one_physical_upload": true,
        "no_duplicate_upload_keys": true,
    }))
}

fn create_material_audit_root(output_root: &Path, session_root: &Path) -> Result<PathBuf> {
    if output_root
        .components()
        .any(|component| matches!(component, std::path::Component::ParentDir))
    {
        bail!(
            "material audit output cannot contain parent traversal: {}",
            output_root.display()
        );
    }
    let absolute = if output_root.is_absolute() {
        output_root.to_path_buf()
    } else {
        env::current_dir()
            .context("failed to resolve current material audit directory")?
            .join(output_root)
    };
    if absolute.exists() {
        bail!(
            "material audit output already exists; refusing replacement: {}",
            absolute.display()
        );
    }
    let parent = absolute
        .parent()
        .context("material audit output has no parent directory")?;
    fs::create_dir_all(parent)?;
    let parent = fs::canonicalize(parent)?;
    let name = absolute
        .file_name()
        .context("material audit output has no directory name")?;
    let resolved = parent.join(name);
    let session_root = fs::canonicalize(session_root)?;
    if resolved.starts_with(&session_root) {
        bail!("material audit evidence must be outside the source package");
    }
    fs::create_dir(&resolved)?;
    Ok(resolved)
}

fn material_audit_base_camera(snapshot: &DrawSnapshot) -> IntegratedStartupView {
    let mut minimum = Vec3::splat(f32::INFINITY);
    let mut maximum = Vec3::splat(f32::NEG_INFINITY);
    let mut found = false;
    for position in snapshot.positions.iter().copied().map(Vec3::from_array) {
        if position.is_finite() {
            minimum = minimum.min(position);
            maximum = maximum.max(position);
            found = true;
        }
    }
    cdmw_render_wgpu::integrated_startup_view(if found { maximum - minimum } else { Vec3::ONE })
}

fn material_audit_paths(
    root: &Path,
    capture_kind: &'static str,
    name: &str,
    base_camera: IntegratedStartupView,
    requested_yaw_degrees: f32,
    requested_pitch_degrees: f32,
    material_index: Option<u32>,
    repetition_index: u32,
) -> MaterialAuditCapturePaths {
    let camera = HeadlessMaterialCaptureCamera {
        yaw_degrees: base_camera.yaw.to_degrees() + requested_yaw_degrees,
        pitch_degrees: (base_camera.pitch.to_degrees() + requested_pitch_degrees)
            .clamp(-89.0, 89.0),
    };
    MaterialAuditCapturePaths {
        repetition_index,
        capture_kind,
        name: name.to_owned(),
        requested_yaw_degrees,
        requested_pitch_degrees,
        camera,
        material_index,
        textured: root.join(format!("{name}.png")),
        base_color: root.join(format!("{name}-base-color.png")),
        part_id: root.join(format!("{name}-part-id.png")),
        normal_map: root.join(format!("{name}-normal-map.png")),
        material_response: root.join(format!("{name}-material-response.png")),
        layer_mask: root.join(format!("{name}-layer-mask.png")),
    }
}

fn material_audit_capture_json(
    paths: &MaterialAuditCapturePaths,
    report: &cdmw_render_wgpu::HeadlessMaterialCaptureReport,
    output_root: &Path,
) -> Result<Value> {
    let owners = report
        .owner_coverage
        .iter()
        .map(|owner| {
            json!({
                "material_index": owner.material_index,
                "part_id": owner.part_id,
                "pixel_count": owner.pixel_count,
                "frame_percent": owner.frame_percent,
                "textured_mean_luma_255": owner.textured_mean_luma_255,
                "textured_mean_chroma_255": owner.textured_mean_chroma_255,
                "base_color_mean_luma_255": owner.base_color_mean_luma_255,
                "base_color_mean_chroma_255": owner.base_color_mean_chroma_255,
            })
        })
        .collect::<Vec<_>>();
    let normal_map_output = report
        .normal_map
        .as_ref()
        .map(|_| material_audit_file_evidence(&paths.normal_map, output_root))
        .transpose()?;
    let material_response_output = report
        .material_response
        .as_ref()
        .map(|_| material_audit_file_evidence(&paths.material_response, output_root))
        .transpose()?;
    let layer_mask_output = report
        .layer_mask
        .as_ref()
        .map(|_| material_audit_file_evidence(&paths.layer_mask, output_root))
        .transpose()?;
    Ok(json!({
        "name": paths.name,
        "capture_kind": paths.capture_kind,
        "repetition_index": paths.repetition_index,
        "material_index": report.isolated_material_index,
        "yaw": paths.requested_yaw_degrees,
        "pitch": paths.requested_pitch_degrees,
        "renderer_yaw": report.camera_yaw_degrees,
        "renderer_pitch": report.camera_pitch_degrees,
        "camera_mapping": "cdmw_integrated_startup_relative_perspective_v1",
        "dimensions": [report.width, report.height],
        "dds_textures_uploaded": report.dds_textures_uploaded,
        "active_material_bindings": report.active_material_bindings,
        "material_ranges_rendered": report.material_ranges_rendered,
        "renderer_device_ready_ms": report.renderer_device_ready_ms,
        "texture_resources_ready_ms": report.texture_resources_ready_ms,
        "first_textured_frame_ms": report.first_textured_frame_ms,
        "wall_ms": report.wall_ms,
        "frames": {
            "textured": frame_stats_json(&report.textured),
            "base_color": frame_stats_json(&report.base_color),
            "part_id": frame_stats_json(&report.part_id),
            "normal_map": report.normal_map.as_ref().map(frame_stats_json),
            "material_response": report.material_response.as_ref().map(frame_stats_json),
            "layer_mask": report.layer_mask.as_ref().map(frame_stats_json),
        },
        "owner_coverage": owners,
        "outputs": {
            "textured": material_audit_file_evidence(&paths.textured, output_root)?,
            "base_color": material_audit_file_evidence(&paths.base_color, output_root)?,
            "part_id": material_audit_file_evidence(&paths.part_id, output_root)?,
            "normal_map": normal_map_output,
            "material_response": material_response_output,
            "layer_mask": layer_mask_output,
        },
    }))
}

fn material_audit_file_evidence(path: &Path, output_root: &Path) -> Result<Value> {
    let bytes = fs::read(path)
        .with_context(|| format!("failed to read material audit capture {}", path.display()))?;
    let relative = path
        .strip_prefix(output_root)
        .map_err(|_| anyhow::anyhow!("material audit capture escaped its output root"))?
        .to_string_lossy()
        .replace('\\', "/");
    Ok(json!({
        "path": relative,
        "bytes": bytes.len(),
        "sha256": format!("{:x}", Sha256::digest(&bytes)),
    }))
}

/// Where the inspection light sits, chosen relative to the view when picked.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub(crate) enum LightPlacement {
    /// The renderer's own light, which follows the camera.
    #[default]
    Camera,
    Front,
    Side,
    Behind,
    Above,
}

impl LightPlacement {
    pub(crate) const ALL: [(Self, &'static str); 5] = [
        (Self::Camera, "Follow camera"),
        (Self::Front, "Front"),
        (Self::Side, "Side"),
        (Self::Behind, "Behind"),
        (Self::Above, "Above"),
    ];

    /// Direction to the light from the camera basis (`toward` points at the camera).
    fn direction(self, toward: [f32; 3], right: [f32; 3], up: [f32; 3]) -> Option<[f32; 3]> {
        let mix = |a: f32, b: f32, c: f32| {
            let v = [0, 1, 2].map(|i| toward[i] * a + right[i] * b + up[i] * c);
            let length = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
            (length > 1.0e-6).then(|| v.map(|axis| axis / length))
        };
        match self {
            Self::Camera => None,
            Self::Front => mix(1.0, 0.0, 0.25),
            Self::Side => mix(0.15, 1.0, 0.2),
            // Slightly raised so the cloth edge catches it, as a low sun would.
            Self::Behind => mix(-1.0, 0.0, 0.3),
            Self::Above => mix(0.15, 0.0, 1.0),
        }
    }
}

/// The screen size the game's veil net spacing is computed for.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub(crate) enum VeilScreen {
    Hd1080,
    #[default]
    Qhd1440,
    Uhd2160,
}

impl VeilScreen {
    pub(crate) const ALL: [(Self, &'static str); 3] = [
        (Self::Hd1080, "1920 x 1080"),
        (Self::Qhd1440, "2560 x 1440"),
        (Self::Uhd2160, "3840 x 2160"),
    ];

    /// 2 * sqrt(3840 * 2160 / pixels), the game's factor on `_netPitch`; 0 keeps the renderer default.
    fn spacing_factor(self) -> f32 {
        match self {
            Self::Hd1080 => 4.0,
            Self::Qhd1440 => 0.0,
            Self::Uhd2160 => 2.0,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct MaterialInspection {
    /// Hide the selection fill while the shader inspector is open.
    pub(crate) hide_selection: bool,
    pub(crate) placement: LightPlacement,
    /// Scene-space direction to the placed light; `None` follows the camera.
    pub(crate) light: Option<[f32; 3]>,
    pub(crate) light_strength: f32,
    pub(crate) veil_screen: VeilScreen,
}

impl Default for MaterialInspection {
    fn default() -> Self {
        Self {
            hide_selection: true,
            placement: LightPlacement::Camera,
            light: None,
            light_strength: 1.0,
            veil_screen: VeilScreen::Qhd1440,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) enum MaterialInspectionChange {
    HideSelection(bool),
    Light(LightPlacement),
    LightStrength(f32),
    VeilScreen(VeilScreen),
}

#[derive(Debug, Clone)]
enum UiAction {
    OpenArchive,
    OpenMesh,
    QueryArchive,
    LoadSelectedArchiveEntry,
    SwitchLod(usize),
    SelectAllVertices,
    SelectAllEdges,
    SelectAllFaces,
    SelectLinked(SelectionDomain),
    GrowSelection(SelectionDomain),
    ShrinkSelection(SelectionDomain),
    InvertSelection(SelectionDomain),
    ClearSelection,
    FrameAll,
    FrameSelected,
    FrameRigBone,
    FrameRigInfluence,
    SelectRigInfluence,
    /// Select the vertices of one Rig weight diagnostic (`zero_weight`, `over_cap`, ...).
    SelectRigDiagnostic(&'static str),
    StandardView(StandardView),
    DeleteFaces,
    SubdivideEdges,
    SubdivideFaces,
    DuplicateFaces,
    DuplicateFacesToNewSubmesh,
    ExtrudeFaces,
    InsetFaces,
    Undo,
    Redo,
    CdmwHistoryCursor {
        cursor: usize,
        revision: u64,
    },
    ExportObj,
    ChooseCdmwImportPackage,
    ChooseCdmwExport(&'static str),
    ChooseCdmwRigExport,
    /// Load an extracted `.paa` clip for the Rig page's pose test.
    ChooseCdmwRigClip,
    /// Transfer weights from a donor `.pac` file on disk.
    ChooseCdmwRigDonor,
    /// Morph & Refit's Pose-test in Rig: open the Rig page with its pose preview on.
    OpenRigPoseTest,
    ChooseCdmwFreeEdit,
    ChooseCdmwMorphPreset {
        save: bool,
    },
    ChooseCdmwRefitRecipe {
        save: bool,
    },
    ChooseCdmwRefitShape {
        parts: Vec<u32>,
        islands: Vec<(u32, Vec<u32>)>,
    },
    ChooseCdmwRefitMesh {
        role: &'static str,
    },
    ChooseClothCollisionInput {
        role: &'static str,
    },
    FinishCdmw,
    SwitchItemPiece(usize),
    OrbitMode,
    OrbitYaw(f32),
    Nudge(Vec3),
    RotateStep {
        axis: Vec3,
        degrees: f32,
    },
    ScaleStep(Vec3),
    CdmwCommand {
        command: &'static str,
        arguments: Value,
        label: &'static str,
    },
    CdmwMeshAction {
        action: &'static str,
        label: &'static str,
        params: Value,
    },
    CdmwTopology {
        action: &'static str,
        label: &'static str,
        params: Value,
    },
    SetPartSelection(Vec<u32>),
    /// Draw these parts with uncommitted shader factors; `None` returns a part to its saved state.
    CdmwShaderPreview(Vec<(u32, Option<[f32; 32]>)>),
    /// Viewport backdrop only; see-through materials read very differently against light and dark.
    SetViewportBackground(Color32),
    /// Show or hide the selection tint; the selection is unchanged.
    SetSelectionHighlightHidden(bool),
    /// Viewport-only aids for judging a material; never part of the model or its export.
    MaterialInspection(MaterialInspectionChange),
    BrowseCustomHdri,
    ClearCustomHdri,
    /// Ask for a texture file, then hand it to the host with the panel's current controls.
    ChooseCdmwShaderTexture {
        part_ids: Value,
        controls: Value,
        parameter: String,
    },
    SelectIslands(Vec<(u32, Vec<u32>)>),
    SelectIsland {
        part: u32,
        faces: Vec<u32>,
    },
    SetIslandVisibility {
        part: u32,
        faces: Vec<u32>,
        visible: bool,
    },
    IsolateIsland {
        part: u32,
        faces: Vec<u32>,
    },
    ShowAllIslands,
    Hair(HairAction),
    SetPartVisibility {
        indices: Vec<u32>,
        visible: bool,
    },
}

/// A replacement texture's source file, reloaded when an image editor saves it again.
#[derive(Debug, Clone)]
struct WatchedShaderTexture {
    part_ids: Value,
    parameter: String,
    path: PathBuf,
    /// Modification time and size when last seen.
    stamp: Option<(std::time::SystemTime, u64)>,
    /// When a change was first seen; the reload waits until the file rests.
    changed_at: Option<std::time::Instant>,
}

/// Editors write large images in pieces; reload once the file has stopped changing.
const TEXTURE_RELOAD_SETTLE: std::time::Duration = std::time::Duration::from_millis(600);

fn file_stamp(path: &Path) -> Option<(std::time::SystemTime, u64)> {
    let metadata = std::fs::metadata(path).ok()?;
    Some((metadata.modified().ok()?, metadata.len()))
}

/// The host stores the file and names it in these parts' shader controls.
fn cdmw_shader_texture_action(
    part_ids: Value,
    controls: Value,
    parameter: &str,
    path: &Path,
) -> UiAction {
    UiAction::CdmwCommand {
        command: "replacement_shader_controls",
        arguments: json!({"part_ids": part_ids, "shader_controls": controls,
            "texture_files": {parameter: path.to_string_lossy()}}),
        label: "Replace shader texture",
    }
}

fn cdmw_import_editable_package_action(path: &Path) -> UiAction {
    UiAction::CdmwCommand {
        command: "import_editable_package",
        arguments: json!({"path": path.to_string_lossy()}),
        label: "Import editable package",
    }
}

impl UiAction {
    fn allowed_while_cdmw_pending(&self) -> bool {
        matches!(
            self,
            // A Finish asked for during an edit waits for it and is sent after it
            // (submit_cdmw_finish). Dropping it here left CDMW waiting for a Finish
            // that never came: Finish or Switch editable piece right after an edit.
            Self::FinishCdmw
                | Self::FrameAll
                | Self::FrameSelected
                | Self::FrameRigBone
                | Self::FrameRigInfluence
                | Self::StandardView(_)
                | Self::OrbitMode
                | Self::OrbitYaw(_)
                | Self::CdmwShaderPreview(_)
                | Self::SetViewportBackground(_)
                | Self::SetSelectionHighlightHidden(_)
                | Self::MaterialInspection(_)
                | Self::BrowseCustomHdri
                | Self::ClearCustomHdri
        )
    }

    fn allowed_during_morph_comparison(&self) -> bool {
        match self {
            Self::SelectAllVertices
            | Self::SelectAllEdges
            | Self::SelectAllFaces
            | Self::SelectLinked(_)
            | Self::GrowSelection(_)
            | Self::ShrinkSelection(_)
            | Self::InvertSelection(_)
            | Self::ClearSelection
            | Self::SelectRigInfluence
            | Self::SelectRigDiagnostic(_)
            | Self::FrameAll
            | Self::FrameSelected
            | Self::FrameRigBone
            | Self::FrameRigInfluence
            | Self::StandardView(_)
            | Self::OrbitMode
            | Self::OrbitYaw(_)
            | Self::BrowseCustomHdri
            | Self::ClearCustomHdri
            | Self::Undo
            | Self::Redo
            | Self::CdmwHistoryCursor { .. }
            | Self::SetPartSelection(_)
            | Self::SelectIsland { .. }
            | Self::SelectIslands(_)
            | Self::SetIslandVisibility { .. }
            | Self::IsolateIsland { .. }
            | Self::ShowAllIslands
            | Self::SetPartVisibility { .. } => true,
            Self::CdmwCommand { command, .. } => matches!(
                *command,
                "select"
                    | "morph_set_corrections_enabled"
                    | "morph_cancel_correction"
                    | "morph_cancel_baseline"
                    | "replacement_cancel"
            ),
            _ => false,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum CdmwRailPage {
    Select,
    Move,
    Rotate,
    Scale,
    Grab,
    Bend,
    Smooth,
    Inflate,
    Pinch,
    VertexParameters,
    Topology,
    Cleanup,
    Normals,
    Uv,
    Cloth,
    Jiggle,
    #[allow(dead_code)] // Retained while its product entry point is hidden.
    RigWeights,
    MorphRefit,
}

struct LodSession {
    mesh: WorkingMesh,
    history: History,
}

#[derive(Clone, Copy)]
struct PendingLod {
    generation: u64,
    document_generation: u64,
    lod_index: usize,
}

struct TextureInspectorEntry {
    label: String,
    metadata: DdsMetadata,
    provenance: String,
    ownership: String,
}

struct MaterialParameterInspectorEntry {
    label: String,
    value: String,
    provenance: String,
    ownership: String,
    preview: String,
}

struct MaterialFactorInspectorEntry {
    summary: String,
    provenance: String,
    ownership: String,
}

struct SkeletonInspectorEntry {
    label: String,
    parser: String,
    provenance: String,
    bone_count: usize,
    root_count: usize,
    maximum_depth: u32,
    segment_count: usize,
    tail_byte_count: u64,
    bones: Vec<String>,
}

#[derive(Debug, Clone, PartialEq)]
struct CdmwSkeletonOverlay {
    bone_count: usize,
    lines: Vec<[f32; 3]>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct CdmwPendingRequest {
    request_id: u64,
    event: &'static str,
    label: String,
    origin: Option<CdmwRequestOrigin>,
}

enum CdmwLocalEdit {
    Selection(String),
    Geometry(String),
    VertexGeometry(String, Vec<VertexHandle>),
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum CdmwRequestOrigin {
    Selection,
    WeaponPlacement,
    Normals,
    Uv,
    MorphValue(String),
    /// The next frame of a clip playing on the Rig page: the page stays usable (Pause).
    ClipFrame,
}

#[derive(Debug, Default, PartialEq, Eq)]
struct CdmwResultFeedback {
    status: Option<String>,
    diagnostics: Vec<String>,
}

fn cdmw_result_feedback(payload: &Value) -> CdmwResultFeedback {
    fn append_diagnostics(value: Option<&Value>, output: &mut Vec<String>) {
        let Some(values) = value
            .and_then(|entry| entry.get("diagnostics"))
            .and_then(Value::as_array)
        else {
            return;
        };
        for message in values.iter().filter_map(Value::as_str) {
            let message = message.trim();
            if !message.is_empty() && !output.iter().any(|known| known == message) {
                output.push(message.to_owned());
            }
        }
    }

    let result = payload.get("result");
    let state = payload.get("state").unwrap_or(payload);
    let operation_feedback = state.get("operation_feedback");
    let status = result
        .and_then(|value| value.get("status"))
        .and_then(Value::as_str)
        .or_else(|| {
            operation_feedback
                .and_then(|value| value.get("status"))
                .and_then(Value::as_str)
        })
        .map(|value| value.trim().to_ascii_lowercase())
        .filter(|value| !value.is_empty());
    let mut diagnostics = Vec::new();
    append_diagnostics(result, &mut diagnostics);
    append_diagnostics(operation_feedback, &mut diagnostics);
    CdmwResultFeedback {
        status,
        diagnostics,
    }
}

fn cdmw_request_origin(command: &str, arguments: &Value) -> Option<CdmwRequestOrigin> {
    if command == "cloth_collision_input" && arguments["weapon_placement"].is_object() {
        return Some(CdmwRequestOrigin::WeaponPlacement);
    }
    if command == "select" {
        return Some(CdmwRequestOrigin::Selection);
    }
    if command == "rig_clip_step" {
        return Some(CdmwRequestOrigin::ClipFrame);
    }
    if command == "morph_set_value" {
        return arguments
            .get("definition_id")
            .and_then(Value::as_str)
            .filter(|definition_id| !definition_id.trim().is_empty())
            .map(|definition_id| {
                CdmwRequestOrigin::MorphValue(format!("definition:{definition_id}"))
            });
    }
    if command == "morph_set_macro" {
        return arguments
            .get("macro_id")
            .and_then(Value::as_str)
            .filter(|macro_id| !macro_id.trim().is_empty())
            .map(|macro_id| CdmwRequestOrigin::MorphValue(format!("macro:{macro_id}")));
    }
    if command == "morph_set_side_value" {
        let pair_id = arguments.get("pair_id").and_then(Value::as_str)?.trim();
        let side = arguments.get("side").and_then(Value::as_str)?;
        return (!pair_id.is_empty() && matches!(side, "both" | "left" | "right"))
            .then(|| CdmwRequestOrigin::MorphValue(format!("pair:{pair_id}:{side}")));
    }
    if command != "mesh_action" {
        return None;
    }
    match arguments.get("action").and_then(Value::as_str) {
        Some("uv_transform") => Some(CdmwRequestOrigin::Uv),
        Some(
            "recalculate_normals"
            | "generate_tangents"
            | "flip_normals"
            | "sharpen_normals"
            | "soften_normals"
            | "weighted_normals"
            | "copy_normals",
        ) => Some(CdmwRequestOrigin::Normals),
        _ => None,
    }
}

fn stage_cdmw_morph_value(
    drafts: &mut HashMap<String, f64>,
    definition_id: &str,
    value: f64,
    changed: bool,
    interaction_active: bool,
    interaction_finished: bool,
) -> Option<f64> {
    if changed {
        drafts.insert(definition_id.to_owned(), value);
    }
    // Unchanged focus loss must not occupy the host request slot ahead of
    // the control the user just clicked.
    drafts
        .get(definition_id)
        .copied()
        .filter(|_| interaction_finished || (changed && !interaction_active))
}

fn format_material_ownership(material_indices_by_lod: &[Vec<u32>]) -> String {
    let ownership = material_indices_by_lod
        .iter()
        .enumerate()
        .filter(|(_, materials)| !materials.is_empty())
        .map(|(lod, materials)| {
            format!(
                "LOD{lod}: {}",
                materials
                    .iter()
                    .map(u32::to_string)
                    .collect::<Vec<_>>()
                    .join(", ")
            )
        })
        .collect::<Vec<_>>()
        .join(" · ");
    if ownership.is_empty() {
        "unresolved".to_owned()
    } else {
        ownership
    }
}

fn same_source_part(previous: &cdmw_formats::Submesh, next: &cdmw_formats::Submesh) -> bool {
    previous.name == next.name
        && previous.material == next.material
        && previous.source_range == next.source_range
        && previous.vertex_stride == next.vertex_stride
        && previous.layout == next.layout
}

fn remap_texture_ownership(
    textures: &[LoadedTexture],
    previous_document: &MeshDocument,
    next_document: &MeshDocument,
) -> Vec<LoadedTexture> {
    textures
        .iter()
        .cloned()
        .map(|mut texture| {
            let remapped = next_document
                .lods
                .iter()
                .enumerate()
                .map(|(lod_index, next_lod)| {
                    let Some(previous_lod) = previous_document.lods.get(lod_index) else {
                        return Vec::new();
                    };
                    let Some(previous_owners) = texture.material_indices_by_lod.get(lod_index)
                    else {
                        return Vec::new();
                    };
                    let mut owners =
                        previous_owners
                            .iter()
                            .filter_map(|previous_index| {
                                let previous_index = usize::try_from(*previous_index).ok()?;
                                let previous_part = previous_lod.submeshes.get(previous_index)?;
                                if previous_lod
                                    .submeshes
                                    .iter()
                                    .filter(|candidate| same_source_part(previous_part, candidate))
                                    .count()
                                    != 1
                                {
                                    return None;
                                }
                                let mut matches = next_lod.submeshes.iter().enumerate().filter(
                                    |(_, candidate)| same_source_part(previous_part, candidate),
                                );
                                let (next_index, _) = matches.next()?;
                                if matches.next().is_some() {
                                    return None;
                                }
                                u32::try_from(next_index).ok()
                            })
                            .collect::<Vec<_>>();
                    owners.sort_unstable();
                    owners.dedup();
                    owners
                })
                .collect();
            texture.material_indices_by_lod = remapped;
            texture
        })
        .collect()
}

fn remap_layer_ownership(
    layers: &[cdmw_render_wgpu::MaterialLayerSet],
    previous: &MeshDocument,
    next: &MeshDocument,
) -> Vec<cdmw_render_wgpu::MaterialLayerSet> {
    layers
        .iter()
        .filter_map(|layer| {
            let before = previous.lods.get(layer.lod_index)?;
            let part = before.submeshes.get(layer.material_index as usize)?;
            if before
                .submeshes
                .iter()
                .filter(|other| same_source_part(part, other))
                .count()
                != 1
            {
                return None;
            }
            let after = next.lods.get(layer.lod_index)?;
            let mut matches = after
                .submeshes
                .iter()
                .enumerate()
                .filter(|(_, other)| same_source_part(part, other));
            let (index, _) = matches.next()?;
            if matches.next().is_some() {
                return None;
            }
            let mut result = layer.clone();
            result.material_index = index as u32;
            Some(result)
        })
        .collect()
}

fn format_pass_count(passes: u32) -> String {
    format!("{passes} {}", if passes == 1 { "pass" } else { "passes" })
}

struct PersistentDeformationReference {
    mesh: WorkingMesh,
    visible_submeshes: Option<HashSet<u32>>,
    positions: Vec<[f32; 3]>,
}

impl PersistentDeformationReference {
    fn new(mesh: WorkingMesh) -> Self {
        let positions = mesh.draw_snapshot().positions;
        Self {
            mesh,
            visible_submeshes: None,
            positions,
        }
    }

    fn matches_loaded_mesh(&self, mesh: &WorkingMesh) -> bool {
        let reference = self.mesh.draw_snapshot();
        let candidate = mesh.draw_snapshot();
        reference.positions.len() == candidate.positions.len()
            && reference.indices == candidate.indices
            && reference.triangle_materials == candidate.triangle_materials
            && self
                .mesh
                .faces()
                .map(|(_, face)| (face.submesh, face.material, face.provenance))
                .eq(mesh
                    .faces()
                    .map(|(_, face)| (face.submesh, face.material, face.provenance)))
            && self
                .mesh
                .vertices()
                .map(|(_, vertex)| vertex.provenance)
                .eq(mesh.vertices().map(|(_, vertex)| vertex.provenance))
    }

    fn positions_for_snapshot(
        &mut self,
        visible_submeshes: Option<&HashSet<u32>>,
        snapshot: &DrawSnapshot,
    ) -> Option<&[[f32; 3]]> {
        if self.mesh.topology_generation != snapshot.topology_generation {
            return None;
        }
        if self.visible_submeshes.as_ref() != visible_submeshes {
            self.positions = visible_submeshes
                .map_or_else(
                    || self.mesh.draw_snapshot(),
                    |visible| self.mesh.draw_snapshot_for_submeshes(visible),
                )
                .positions;
            self.visible_submeshes = visible_submeshes.cloned();
        }
        (self.positions.len() == snapshot.positions.len()).then_some(self.positions.as_slice())
    }
}

fn deformation_reference_for_snapshot<'a>(
    enabled: bool,
    reference: Option<&'a mut PersistentDeformationReference>,
    visible_submeshes: Option<&HashSet<u32>>,
    snapshot: &DrawSnapshot,
) -> Option<&'a [[f32; 3]]> {
    if !enabled {
        return None;
    }
    reference?.positions_for_snapshot(visible_submeshes, snapshot)
}

/// The host's material presentations with the inspector's uncommitted shader
/// factors laid over the parts being edited on the active LOD.
fn cdmw_live_material_factors(
    presentations: &[SessionMaterialPresentation],
    live: &BTreeMap<u32, [f32; 32]>,
    lod_count: usize,
    lod: usize,
) -> Result<Vec<cdmw_render_wgpu::OwnedMaterialFactors>, cdmw_render_wgpu::RenderError> {
    let authored = presentations
        .iter()
        .map(|presentation| {
            (
                cdmw_material_preview_factors(presentation),
                cdmw_material_ownership(presentation, lod_count),
            )
        })
        .collect::<Vec<_>>();
    let overrides = live
        .iter()
        .filter(|_| lod < lod_count)
        .map(|(part, factors)| {
            let mut ownership = vec![Vec::new(); lod_count];
            ownership[lod].push(*part);
            (
                MaterialPreviewFactors {
                    shader_controls: Some(*factors),
                    ..MaterialPreviewFactors::default()
                },
                ownership,
            )
        })
        .collect::<Vec<_>>();
    cdmw_render_wgpu::preview_material_factors(&authored, &overrides, lod)
}

fn cdmw_material_ownership(
    presentation: &SessionMaterialPresentation,
    lod_count: usize,
) -> Vec<Vec<u32>> {
    let mut ownership = vec![Vec::new(); lod_count];
    if let Some(materials) = usize::try_from(presentation.lod_index)
        .ok()
        .and_then(|lod_index| ownership.get_mut(lod_index))
    {
        materials.push(presentation.material_index);
    }
    ownership
}

fn cdmw_material_preview_factors(
    presentation: &SessionMaterialPresentation,
) -> MaterialPreviewFactors {
    MaterialPreviewFactors {
        emissive_color: presentation.emissive_color,
        emissive_intensity: presentation.emissive_intensity,
        emission_animation: presentation.emission_animation,
        emission_reveal: presentation.emission_reveal,
        shader_controls: presentation.shader_controls,
        roughness: presentation.roughness,
        metalness: presentation.metalness,
        specular: presentation.specular,
        height_scale: presentation.height_scale,
        texture_tint: presentation.texture_tint,
        base_tint_strength: presentation.base_tint_strength,
        glow_surface_color: presentation.glow_surface_color,
        alpha_cutoff: if presentation.alpha_mode == "cutout" {
            presentation.alpha_cutoff
        } else {
            None
        },
        alpha_blend: Some(presentation.alpha_mode == "blend"),
        opacity: presentation.opacity,
        translucency: presentation.translucency,
        translucency_surface: presentation.translucency_surface,
        gltf_metallic_roughness: Some(presentation.gltf_metallic_roughness),
        hair_anisotropy: Some(presentation.hair_anisotropy),
        layer_mask_channel: None,
        category_code: Some(presentation.category_code),
        category_confidence: Some(presentation.category_confidence),
        normal_y_inverted: Some(presentation.normal_y_inverted),
        texture_flip_vertical: Some(presentation.texture_flip_vertical),
        skin_detail_scale: presentation.skin_detail_scale,
        skin_detail_opacity: presentation.skin_detail_opacity,
    }
}

fn loaded_cdmw_texture(texture: CdmwTextureResource) -> LoadedTexture {
    LoadedTexture {
        requested_reference: texture.label.clone(),
        label: texture.label,
        metadata: texture.metadata,
        bytes: texture.bytes,
        role: texture.role,
        parameter_name: None,
        sidecar_label: Some("CDMW isolated authoring package".to_owned()),
        resolution_method: cdmw_asset_graph::ResolutionMethod::ExplicitVirtualPath,
        archive_compression: None,
        material_indices_by_lod: texture.material_indices_by_lod,
    }
}

fn loaded_cdmw_material_factor(
    presentation: &SessionMaterialPresentation,
    lod_count: usize,
) -> LoadedMaterialFactors {
    LoadedMaterialFactors {
        sidecar_label: format!(
            "CDMW {} material contract · {} · {} alpha · slot {}{}",
            presentation.material_category,
            presentation.shader_family,
            presentation.alpha_mode,
            presentation.material_slot_index,
            if presentation.double_sided {
                " · double-sided"
            } else {
                ""
            }
        ),
        emissive_color: presentation.emissive_color,
        emissive_intensity: presentation.emissive_intensity,
        emission_animation: presentation.emission_animation,
        emission_reveal: presentation.emission_reveal,
        shader_controls: presentation.shader_controls,
        roughness: presentation.roughness,
        metalness: presentation.metalness,
        specular: presentation.specular,
        height_scale: presentation.height_scale,
        texture_tint: presentation.texture_tint,
        base_tint_strength: presentation.base_tint_strength,
        glow_surface_color: presentation.glow_surface_color,
        alpha_cutoff: if presentation.alpha_mode == "cutout" {
            presentation.alpha_cutoff
        } else {
            None
        },
        alpha_blend: Some(presentation.alpha_mode == "blend"),
        opacity: presentation.opacity,
        translucency: presentation.translucency,
        translucency_surface: presentation.translucency_surface,
        gltf_metallic_roughness: Some(presentation.gltf_metallic_roughness),
        hair_anisotropy: Some(presentation.hair_anisotropy),
        layer_mask_channel: None,
        skin_detail_scale: presentation.skin_detail_scale,
        skin_detail_opacity: presentation.skin_detail_opacity,
        material_indices_by_lod: cdmw_material_ownership(presentation, lod_count),
    }
}

/// A camera's orbit, for the engine's edit report (P4 V3).
fn camera_report(camera: &OrbitCamera) -> Value {
    let (yaw, pitch, target, distance) = camera.orbit_state();
    json!({"yaw": yaw, "pitch": pitch, "target_x": target.x, "target_y": target.y,
           "target_z": target.z, "distance": distance})
}

fn add_cdmw_material_presentations(
    renderer: &mut WindowRenderer,
    presentations: &[SessionMaterialPresentation],
    lod_count: usize,
) -> Result<usize> {
    let mut uploaded = 0_usize;
    for presentation in presentations {
        let ownership = cdmw_material_ownership(presentation, lod_count);
        renderer
            .add_material_factors(cdmw_material_preview_factors(presentation), &ownership)
            .with_context(|| {
                format!(
                    "CDMW LOD{} material {} presentation could not be installed",
                    presentation.lod_index, presentation.material_index
                )
            })?;
        uploaded = uploaded.saturating_add(1);
    }
    Ok(uploaded)
}

pub(crate) fn render_pending_egui_textures<E>(
    pending: &mut egui::TexturesDelta,
    render: impl FnOnce(&egui::TexturesDelta) -> Result<(), E>,
) -> Result<(), E> {
    render(pending)?;
    pending.clear();
    Ok(())
}

#[derive(Debug, Clone, PartialEq)]
struct CdmwLayerSignature {
    lod_index: usize,
    material_index: u32,
    uniform_bits: Vec<u32>,
    textures: Vec<Option<(cdmw_texture::TextureRole, String)>>,
}

#[derive(Debug, Clone, PartialEq)]
struct CdmwConfiguredMaterialsSignature {
    lod_index: usize,
    textures: Vec<(cdmw_texture::TextureRole, Vec<Vec<u32>>, String)>,
    presentations: Vec<SessionMaterialPresentation>,
    layers: Vec<CdmwLayerSignature>,
}

fn push_f32_array_bits(target: &mut Vec<u32>, values: &[f32; 4]) {
    for value in values {
        target.push(value.to_bits());
    }
}

fn layer_uniform_bits(uniform: &cdmw_render_wgpu::LayerUniform) -> Vec<u32> {
    let mut bits = Vec::with_capacity(144);
    for entry in &uniform.layers {
        push_f32_array_bits(&mut bits, &entry.dye);
        push_f32_array_bits(&mut bits, &entry.affine);
        push_f32_array_bits(&mut bits, &entry.offset);
        push_f32_array_bits(&mut bits, &entry.properties);
        push_f32_array_bits(&mut bits, &entry.grime_affine);
        push_f32_array_bits(&mut bits, &entry.grime_offset);
        push_f32_array_bits(&mut bits, &entry.grime_tint);
        push_f32_array_bits(&mut bits, &entry.grime);
        push_f32_array_bits(&mut bits, &entry.scratch);
        push_f32_array_bits(&mut bits, &entry.scratch_tint);
    }
    for seed in &uniform.seeds {
        push_f32_array_bits(&mut bits, seed);
    }
    push_f32_array_bits(&mut bits, &uniform.base_color);
    bits.extend_from_slice(&uniform.control);
    push_f32_array_bits(&mut bits, &uniform.blend_dye);
    push_f32_array_bits(&mut bits, &uniform.blend_affine);
    push_f32_array_bits(&mut bits, &uniform.blend_offset);
    push_f32_array_bits(&mut bits, &uniform.blend_surface);
    push_f32_array_bits(&mut bits, &uniform.blend_switches);
    push_f32_array_bits(&mut bits, &uniform.blend_height);
    bits
}

#[derive(Debug, Clone, Copy)]
struct CameraNavigatorDrag {
    start: Vec2,
    last: Vec2,
    moved: bool,
}

struct LabApplication {
    window: Option<Arc<Window>>,
    embedded_parent_hwnd: Option<u64>,
    renderer: Option<WindowRenderer>,
    gpu_recovery: cdmw_render_wgpu::GpuRecovery,
    surface_failures: u32,
    material_redraw_deadline: Option<Instant>,
    egui_context: egui::Context,
    pending_egui_textures: egui::TexturesDelta,
    egui_state: Option<egui_winit::State>,
    loader: Loader,
    current_generation: u64,
    archive: Option<Arc<ArchiveCatalog>>,
    archive_query: String,
    archive_matches: Vec<usize>,
    archive_total_matches: usize,
    selected_archive_entry: Option<usize>,
    document: Option<Arc<MeshDocument>>,
    mesh: Option<WorkingMesh>,
    active_lod_index: usize,
    lod_sessions: Vec<Option<LodSession>>,
    lod_document_generation: u64,
    pending_lod: Option<PendingLod>,
    texture_entries: Vec<TextureInspectorEntry>,
    material_parameter_entries: Vec<MaterialParameterInspectorEntry>,
    material_factor_entries: Vec<MaterialFactorInspectorEntry>,
    cdmw_texture_resources: Vec<LoadedTexture>,
    cdmw_material_layers: Vec<cdmw_render_wgpu::MaterialLayerSet>,
    cdmw_reference_pieces: Vec<cdmw_session::LoadedReferencePiece>,
    cdmw_hidden_parts: HashSet<u32>,
    cdmw_hidden_islands: Vec<cdmw_islands::HiddenIsland>,
    cdmw_material_presentations: Vec<SessionMaterialPresentation>,
    /// Inspector slider values shown before the host has committed them, keyed by
    /// active-LOD part index. Never exported: the host's presentations stay authoritative.
    cdmw_shader_live_preview: BTreeMap<u32, [f32; 32]>,
    /// A path to use instead of opening the file dialog; taken by the next texture pick.
    cdmw_shader_texture_pick: Option<PathBuf>,
    /// Replacement texture files to send again when they are saved; this session only.
    cdmw_shader_texture_watch: Vec<WatchedShaderTexture>,
    /// Viewport-only aids of the shader inspector.
    material_inspection: MaterialInspection,
    /// Set while the shader inspector is drawn; read and cleared by the viewport.
    cdmw_shader_panel_shown: std::cell::Cell<bool>,
    /// Bumped when a shader edit is rejected so the inspector reloads the saved values.
    cdmw_shader_panel_epoch: u64,
    cdmw_material_key: String,
    cdmw_uploaded_texture_count: usize,
    cdmw_bound_material_count: usize,
    cdmw_configured_materials_sig: Option<CdmwConfiguredMaterialsSignature>,
    /// The source hash of each material texture the renderer holds, in its order (step 8).
    cdmw_texture_sources: Vec<String>,
    /// Texture edits CDMW sent before the textures were loaded: source hash -> (file, revision).
    cdmw_pending_texture_updates: std::collections::BTreeMap<String, (PathBuf, u64)>,
    /// CDMW's Blender Bridge state (`HostEvent::BlenderBridge`); not part of `cdmw_state`,
    /// which each command reply replaces.
    cdmw_blender_bridge: Value,
    /// The waiting return Fast Apply already asked CDMW to review.
    cdmw_blender_bridge_auto_review: Option<u64>,
    /// The waiting/review return `(seq, token)` that already auto-revealed Output.
    cdmw_blender_bridge_revealed_return: Option<(Option<u64>, Option<String>)>,
    /// The pending Import Replacement token that already auto-opened Inspector > Parts.
    cdmw_replacement_pending_revealed_token: Option<String>,
    cdmw_blender_include_textures: bool,
    cdmw_blender_include_rig: bool,
    cdmw_blender_include_poses: bool,
    cdmw_blender_rig_display: String,
    cdmw_blender_material_preview: bool,
    cdmw_blender_excluded_pieces: std::collections::BTreeSet<String>,
    /// CDMW's Morph & Refit Batch Queue state (`HostEvent::RefitBatch`); kept apart from
    /// `cdmw_state`, which each command reply replaces.
    cdmw_refit_batch: Value,
    /// The Morph & Refit port, jiggle-transfer and body-hiding controls being edited.
    cdmw_refit_extensions: cdmw_ui::RefitExtensionEdits,
    /// Layer textures CDMW edited, put into the layered materials (B item 6).
    cdmw_layer_texture_edits: cdmw_live_textures::LayerTextureEdits,
    /// What CDMW was last told an edit shows on (source hash -> LOD 0 parts).
    cdmw_published_live_textures: Option<BTreeMap<String, BTreeSet<u32>>>,
    cdmw_textured_mode_available: bool,
    /// The textured mode asked for while this session has no usable texture and
    /// draws Faces in its place. It stays the shared preference: the fallback is
    /// this session's state, never a choice to publish to the other viewports.
    cdmw_textured_view_mode_wanted: Option<ViewMode>,
    cdmw_textured_mode_reason: String,
    cdmw_texture_package_reason: String,
    skeleton_entry: Option<SkeletonInspectorEntry>,
    skeleton_overlay_lines: Vec<[f32; 3]>,
    cdmw_skeleton_overlay_reason: String,
    cdmw_rig: cdmw_rig::RigView,
    cdmw_cloth_paint: cdmw_cloth_paint::ClothPaintView,
    cdmw_cloth: cdmw_cloth::ClothView,
    cdmw_collision: cdmw_collision_volumes::CollisionView,
    cdmw_jiggle: cdmw_jiggle::JiggleView,
    cdmw_history: cdmw_history::HistoryView,
    cdmw_pbr_paint: cdmw_pbr_paint::PbrPaintView,
    cdmw_tattoo: cdmw_tattoo::TattooView,
    source_label: String,
    status: String,
    history: History,
    operator: OperatorController,
    selection_domain: SelectionDomain,
    selection_operation: SelectionOperation,
    selection_visible_only: bool,
    /// The selection tint is not drawn (a shortcut toggles it); the selection stays.
    selection_highlight_hidden: bool,
    viewport_rect: Option<egui::Rect>,
    viewport_revision: u64,
    camera: OrbitCamera,
    view_mode: ViewMode,
    show_normals: bool,
    show_bounds: bool,
    lighting_depth: cdmw_render_wgpu::LightingDepthSettings,
    ground_visible: bool,
    ground_grid: bool,
    /// The shared Preview settings as last agreed with the host; a local
    /// change is published once and becomes the new agreed value.
    shared_preview_settings: Option<serde_json::Value>,
    lighting_preset: cdmw_render_wgpu::LightingPreset,
    studio_look: cdmw_render_wgpu::StudioLookSettings,
    viewport_shading_hud: cdmw_ui::viewport_shading::ViewportShadingHud,
    custom_hdri_path: Option<PathBuf>,
    custom_hdri_preview: Option<cdmw_render_wgpu::CustomHdriPreview>,
    custom_hdri_error: Option<String>,
    pending_ui_actions: Vec<UiAction>,
    show_bones: bool,
    deformation_heatmap_enabled: bool,
    deformation_heatmap_applied: bool,
    cdmw_part_colours_applied: bool,
    cdmw_part_colours_previous_mode: ViewMode,
    cdmw_island_colours: bool,
    deformation_reference: Option<PersistentDeformationReference>,
    overlay_wire_colour: Color32,
    overlay_vertex_colour: Color32,
    overlay_selection_colour: Color32,
    overlay_live_selection_colour: Color32,
    viewport_background_colour: Color32,
    viewport_grid_colour: Color32,
    overlay_wire_width: f32,
    overlay_vertex_size: f32,
    viewport_tool: ViewportTool,
    bend_anchor: Option<cdmw_interaction::bend::BendRegion>,
    selection_tool: SelectionTool,
    brush_radius: f32,
    brush_strength: f32,
    brush_falloff: BrushFalloff,
    sculpt_symmetry: SculptSymmetry,
    smooth_iterations: u32,
    transform_translate_step: f32,
    transform_rotate_step: f32,
    transform_scale_factor: f32,
    extrude_distance: f32,
    cdmw_extrude_axis: String,
    inset_amount: f32,
    selection_gesture: Option<SelectionGesture>,
    edit_gesture: Option<EditGesture>,
    projection: Option<ViewportProjection>,
    face_selection_overlay: Option<FaceSelectionOverlay>,
    selected_counts_cache: std::cell::Cell<Option<((u64, u64), cdmw_ui::SelectedCounts)>>,
    /// The scale of the screen CDMW shows this editor on (see `host_scale`).
    cdmw_host_scale: std::cell::Cell<Option<f32>>,
    last_selection_ms: Option<f64>,
    last_edit_ms: Option<f64>,
    last_selection_stats: Option<SelectionQueryStats>,
    selection_latency_ms: VecDeque<f64>,
    edit_latency_ms: VecDeque<f64>,
    pointer_events: PointerEventQueue,
    raw_pointer_position: Option<Vec2>,
    raw_primary_captured: bool,
    raw_orbit_captured: bool,
    raw_pan_captured: bool,
    camera_navigator_drag: Option<CameraNavigatorDrag>,
    shortcut_keymap: shortcuts::Keymap,
    shortcut_editor: shortcuts::EditorState,
    /// True while the Mesh Editor UI draws; the lab UI keeps its fixed keys.
    shortcuts_live: bool,
    /// Modifiers held now, and when the primary button went down. A slow frame can
    /// run after Shift is released, so a selection gesture reads the press-time set.
    raw_modifiers: egui::Modifiers,
    primary_press_modifiers: egui::Modifiers,
    /// Numpad presses this frame, under the egui key each one produced.
    shortcut_numpad_presses: Vec<(egui::Key, shortcuts::NumpadKey)>,
    /// Numpad presses egui-winit drops (e.g. NumpadMultiply), captured directly.
    shortcut_direct_chords: Vec<shortcuts::KeyChord>,
    /// Editor commands CDMW asked for (its palette), run at the next frame.
    pending_host_commands: Vec<String>,
    /// CDMW's test automation drives this editor: a refusal goes to CDMW and the status
    /// line, never into a dialog nobody can close.
    cdmw_driven_by_automation: bool,
    /// A popup was open when this frame began: an Escape in it closes the popup only.
    popup_open_at_frame_start: bool,
    /// A Finish asked for while an edit was in flight: sent once it is done.
    cdmw_finish_waiting: bool,
    /// What the editor last told CDMW about its commands, to send only changes.
    published_commands_state: String,
    cdmw_bridge: Option<CdmwBridge>,
    /// Set while a pre-started helper waits for its session (`--cdmw-session-pending`).
    cdmw_pending: Option<PendingSessionInput>,
    /// An edit inside Browse's own process (P4 V3): the window and renderer are
    /// lent by its Preview, and ending the edit gives them back instead of exiting.
    engine_hosted: bool,
    engine_leave_requested: bool,
    /// Why an engine-hosted edit's session never opened; it then leaves refused,
    /// not as an ordinary end (the host has no stderr of its own for it).
    engine_open_failure: Option<String>,
    /// The Preview's camera, taken over once the session is installed (`keep_view`).
    kept_camera: Option<OrbitCamera>,
    /// Tool groups CDMW is still preparing (P4 V4); empty when all are ready.
    cdmw_tool_groups: tool_groups::ToolGroupState,
    /// Parts hidden while the editor showed Browse's model, kept for the session.
    kept_hidden_parts: Option<HashSet<u32>>,
    /// Parts selected while the editor showed Browse's model, kept for the session.
    kept_selected_parts: Option<HashSet<u32>>,
    /// When other viewports last saw this edit's mesh (P4 V5's read-only follower).
    followers_seen_at: Option<Instant>,
    /// Browse Archives is shown around this edit: the view only, clicks orbit
    /// (P15 step 5a); the orbit mode from before, to give back.
    cdmw_browsing: Option<bool>,
    /// Browse's scene, set aside when this edit first drew its own on Browse's
    /// renderer; it goes back with the view (section 8.7 C1).
    kept_preview_scene: Option<cdmw_render_wgpu::KeptScene>,
    /// The last scene upload left a texture out (a memory or upload failure).
    cdmw_texture_upload_failed: bool,
    /// The lent renderer's scene was set aside (once per edit).
    preview_scene_set_aside: bool,
    /// The revision followers were last given (section 8.8 R13: wake for the next).
    followers_seen_revision: Option<crate::engine::FollowedRevision>,
    cdmw_state: Value,
    vertex_inspector: cdmw_vertex_inspector::VertexInspector,
    hair: HairEditor,
    cdmw_pending_request: Option<CdmwPendingRequest>,
    cdmw_normals_feedback: Option<String>,
    cdmw_uv_feedback: Option<String>,
    cdmw_morph_value_drafts: HashMap<String, f64>,
    cdmw_host_connected: bool,
    cdmw_orbit_mode: bool,
    cdmw_rail_page: Option<CdmwRailPage>,
    cdmw_layer_name: String,
    cdmw_layer_name_for: String,
    cdmw_morph_hydrated_profile: String,
    cdmw_refit_hydration_target: Option<u32>,
    cdmw_morph_profile_name: String,
    cdmw_morph_definition_label: String,
    cdmw_morph_definition_edit_id: String,
    cdmw_morph_replace_selection_on_edit: bool,
    cdmw_morph_rule: String,
    cdmw_morph_axis: String,
    cdmw_morph_amount: f32,
    cdmw_morph_feather: u32,
    cdmw_morph_falloff: String,
    cdmw_morph_mirror_mode: String,
    cdmw_morph_preset_name: String,
    cdmw_refit_enabled: bool,
    cdmw_refit_intensity: f32,
    cdmw_refit_mode: String,
    cdmw_refit_clearance: f32,
    cdmw_refit_tightness: f32,
    cdmw_refit_skin_pull: f32,
    cdmw_refit_vertex_weight: f32,
    cdmw_refit_region_targets: Vec<u32>,
    cdmw_refit_hydration_key: String,
    cdmw_refit_settings_dirty: cdmw_ui::RefitSettingsEdits,
    cdmw_refit_use_reference_body: bool,
    cdmw_refit_use_body_weights: bool,
    cdmw_refit_diagnostics: Option<Value>,
    cdmw_refit_feedback: Option<cdmw_ui::RefitFeedback>,
    cdmw_hovered_part: Option<cdmw_ui::PartHoverTarget>,
    /// The part CDMW's Textures panel is pointing at (`highlight_part`); it is lit
    /// like a hovered Parts row until CDMW ends it.
    cdmw_host_highlight_part: Option<u32>,
    cdmw_part_hover_overlay: Option<(cdmw_ui::PartHoverTarget, FaceSelectionOverlay)>,
    cdmw_viewport_hovered_part: Option<u32>,
    cdmw_part_name_rows: Vec<cdmw_ui::PartNameRow>,
    cdmw_part_name_scroll: Option<cdmw_ui::PartNameScroll>,
    cdmw_cleanup_merge_distance: f32,
    cdmw_loop_cut_count: u32,
    cdmw_loop_cut_factor: f32,
    cdmw_refine_strength: f32,
    cdmw_refine_iterations: u32,
    cdmw_weld_distance: f32,
    cdmw_uv_offset_step: f32,
    cdmw_uv_scale_factor: f32,
    cdmw_uv_pixel_width: u32,
    cdmw_uv_pixel_height: u32,
    cdmw_weight_step: f32,
    cdmw_exit_requested: bool,
    cdmw_finish_accepted: bool,
    #[cfg(test)]
    cdmw_transaction_attempts: usize,
    #[cfg(test)]
    material_reload_count: usize,
}

impl Drop for LabApplication {
    fn drop(&mut self) {
        // No frame can consume remaining uploads after the application closes.
        self.pending_egui_textures.clear();
    }
}

impl LabApplication {
    fn new(mesh_path: Option<PathBuf>, archive_root: Option<PathBuf>) -> Self {
        let mut loader = Loader::start();
        let mut status = "Choose an archive root or extracted PAC, PAM, or PAMLOD.".to_owned();
        let mut current_generation = 0;
        if let Some(root) = archive_root {
            match loader.open_archive(root) {
                Ok(generation) => {
                    current_generation = generation;
                    status = "Discovering archive indexes on the native worker…".to_owned();
                }
                Err(error) => status = error.to_string(),
            }
        } else if let Some(path) = mesh_path {
            match loader.load_mesh(path) {
                Ok(generation) => {
                    current_generation = generation;
                    status = "Loading the extracted mesh on the native worker…".to_owned();
                }
                Err(error) => status = error.to_string(),
            }
        }
        Self {
            window: None,
            embedded_parent_hwnd: None,
            renderer: None,
            gpu_recovery: cdmw_render_wgpu::GpuRecovery::default(),
            surface_failures: 0,
            material_redraw_deadline: None,
            egui_context: egui::Context::default(),
            pending_egui_textures: egui::TexturesDelta::default(),
            egui_state: None,
            loader,
            current_generation,
            archive: None,
            archive_query: String::new(),
            archive_matches: Vec::new(),
            archive_total_matches: 0,
            selected_archive_entry: None,
            document: None,
            mesh: None,
            active_lod_index: 0,
            lod_sessions: Vec::new(),
            lod_document_generation: 0,
            pending_lod: None,
            texture_entries: Vec::new(),
            material_parameter_entries: Vec::new(),
            material_factor_entries: Vec::new(),
            cdmw_texture_resources: Vec::new(),
            cdmw_material_layers: Vec::new(),
            cdmw_reference_pieces: Vec::new(),
            cdmw_hidden_parts: HashSet::new(),
            cdmw_hidden_islands: Vec::new(),
            cdmw_material_presentations: Vec::new(),
            cdmw_shader_live_preview: BTreeMap::new(),
            cdmw_shader_texture_pick: None,
            cdmw_shader_texture_watch: Vec::new(),
            material_inspection: MaterialInspection::default(),
            cdmw_shader_panel_shown: std::cell::Cell::new(false),
            cdmw_shader_panel_epoch: 0,
            cdmw_material_key: String::new(),
            cdmw_uploaded_texture_count: 0,
            cdmw_bound_material_count: 0,
            cdmw_configured_materials_sig: None,
            cdmw_texture_sources: Vec::new(),
            cdmw_pending_texture_updates: std::collections::BTreeMap::new(),
            cdmw_blender_bridge: Value::Null,
            cdmw_blender_bridge_auto_review: None,
            cdmw_blender_bridge_revealed_return: None,
            cdmw_replacement_pending_revealed_token: None,
            cdmw_blender_include_textures: false,
            cdmw_blender_include_rig: true,
            cdmw_blender_include_poses: true,
            cdmw_blender_rig_display: "stick".to_owned(),
            cdmw_blender_material_preview: true,
            cdmw_blender_excluded_pieces: std::collections::BTreeSet::new(),
            cdmw_refit_batch: Value::Null,
            cdmw_refit_extensions: cdmw_ui::RefitExtensionEdits::default(),
            cdmw_layer_texture_edits: cdmw_live_textures::LayerTextureEdits::default(),
            cdmw_published_live_textures: None,
            cdmw_textured_mode_available: false,
            cdmw_textured_view_mode_wanted: None,
            cdmw_textured_mode_reason:
                "Solid (Textured) is unavailable because no usable DDS material texture has been uploaded."
                    .to_owned(),
            cdmw_texture_package_reason: String::new(),
            skeleton_entry: None,
            skeleton_overlay_lines: Vec::new(),
            cdmw_skeleton_overlay_reason: "No complete skeleton hierarchy is available".to_owned(),
            cdmw_rig: cdmw_rig::RigView::default(),
            cdmw_cloth_paint: cdmw_cloth_paint::ClothPaintView::default(),
            cdmw_cloth: cdmw_cloth::ClothView::default(),
            cdmw_collision: cdmw_collision_volumes::CollisionView::default(),
            cdmw_jiggle: cdmw_jiggle::JiggleView::default(),
            cdmw_history: cdmw_history::HistoryView::default(),
            cdmw_pbr_paint: cdmw_pbr_paint::PbrPaintView::default(),
            cdmw_tattoo: cdmw_tattoo::TattooView::default(),
            source_label: "No asset loaded".to_owned(),
            status,
            history: History::new(HISTORY_BUDGET_BYTES),
            operator: OperatorController::default(),
            selection_domain: SelectionDomain::Vertex,
            selection_operation: SelectionOperation::Replace,
            selection_visible_only: true,
            selection_highlight_hidden: false,
            viewport_rect: None,
            viewport_revision: 1,
            camera: OrbitCamera::default(),
            view_mode: ViewMode::TexturedSolid,
            show_normals: false,
            show_bounds: false,
            lighting_depth: Default::default(),
            ground_visible: true,
            ground_grid: true,
            shared_preview_settings: None,
            lighting_preset: cdmw_render_wgpu::LightingPreset::StudioFixed,
            studio_look: cdmw_render_wgpu::StudioLookSettings::default(),
            viewport_shading_hud: cdmw_ui::viewport_shading::ViewportShadingHud::default(),
            custom_hdri_path: None,
            custom_hdri_preview: None,
            custom_hdri_error: None,
            pending_ui_actions: Vec::new(),
            show_bones: false,
            deformation_heatmap_enabled: true,
            deformation_heatmap_applied: true,
            cdmw_part_colours_applied: false,
            cdmw_part_colours_previous_mode: ViewMode::TexturedSolid,
            cdmw_island_colours: false,
            deformation_reference: None,
            overlay_wire_colour: Color32::from_rgb(105, 125, 155),
            overlay_vertex_colour: Color32::from_gray(205),
            overlay_selection_colour: Color32::from_rgb(255, 145, 35),
            overlay_live_selection_colour: Color32::from_rgb(80, 190, 255),
            viewport_background_colour: Color32::from_rgb(6, 8, 10),
            viewport_grid_colour: Color32::from_rgb(42, 48, 58),
            overlay_wire_width: 1.2,
            overlay_vertex_size: 2.5,
            viewport_tool: ViewportTool::Select,
            bend_anchor: None,
            selection_tool: SelectionTool::Click,
            brush_radius: 48.0,
            brush_strength: 0.18,
            brush_falloff: BrushFalloff::Smooth,
            sculpt_symmetry: SculptSymmetry::Off,
            smooth_iterations: 1,
            transform_translate_step: 0.02,
            transform_rotate_step: 15.0,
            transform_scale_factor: 1.1,
            extrude_distance: 0.02,
            cdmw_extrude_axis: "z".to_owned(),
            inset_amount: 0.15,
            selection_gesture: None,
            edit_gesture: None,
            projection: None,
            face_selection_overlay: None,
            selected_counts_cache: std::cell::Cell::new(None),
            cdmw_host_scale: std::cell::Cell::new(None),
            last_selection_ms: None,
            last_edit_ms: None,
            last_selection_stats: None,
            selection_latency_ms: VecDeque::new(),
            edit_latency_ms: VecDeque::new(),
            pointer_events: PointerEventQueue::default(),
            raw_pointer_position: None,
            raw_primary_captured: false,
            raw_orbit_captured: false,
            raw_pan_captured: false,
            camera_navigator_drag: None,
            shortcut_keymap: shortcuts::Keymap::default(),
            shortcut_editor: shortcuts::EditorState::default(),
            shortcuts_live: false,
            raw_modifiers: egui::Modifiers::NONE,
            primary_press_modifiers: egui::Modifiers::NONE,
            shortcut_numpad_presses: Vec::new(),
            shortcut_direct_chords: Vec::new(),
            pending_host_commands: Vec::new(),
            cdmw_driven_by_automation: cdmw_ui::driven_by_automation(),
            popup_open_at_frame_start: false,
            cdmw_finish_waiting: false,
            published_commands_state: String::new(),
            cdmw_bridge: None,
            cdmw_pending: None,
            cdmw_state: Value::Null,
            vertex_inspector: cdmw_vertex_inspector::VertexInspector::default(),
            hair: HairEditor::default(),
            cdmw_pending_request: None,
            cdmw_normals_feedback: None,
            cdmw_uv_feedback: None,
            cdmw_morph_value_drafts: HashMap::new(),
            cdmw_host_connected: false,
            cdmw_orbit_mode: false,
            cdmw_rail_page: None,
            cdmw_layer_name: "Layer".to_owned(),
            cdmw_layer_name_for: String::new(),
            cdmw_morph_hydrated_profile: String::new(),
            cdmw_refit_hydration_target: None,
            cdmw_morph_profile_name: "Morph Profile".to_owned(),
            cdmw_morph_definition_label: "Morph".to_owned(),
            cdmw_morph_definition_edit_id: String::new(),
            cdmw_morph_replace_selection_on_edit: false,
            cdmw_morph_rule: "volume".to_owned(),
            cdmw_morph_axis: "y".to_owned(),
            cdmw_morph_amount: 0.1,
            cdmw_morph_feather: 2,
            cdmw_morph_falloff: "smooth".to_owned(),
            cdmw_morph_mirror_mode: "off".to_owned(),
            cdmw_morph_preset_name: "Preset".to_owned(),
            cdmw_refit_enabled: true,
            cdmw_refit_intensity: 100.0,
            cdmw_refit_mode: "surface".to_owned(),
            cdmw_refit_clearance: 0.0,
            cdmw_refit_tightness: 0.0,
            cdmw_refit_skin_pull: 0.0,
            cdmw_refit_vertex_weight: 100.0,
            cdmw_refit_region_targets: Vec::new(),
            cdmw_refit_hydration_key: String::new(),
            cdmw_refit_settings_dirty: cdmw_ui::RefitSettingsEdits::default(),
            cdmw_refit_use_reference_body: true,
            cdmw_refit_use_body_weights: true,
            cdmw_refit_diagnostics: None,
            cdmw_refit_feedback: None,
            cdmw_hovered_part: None,
            cdmw_host_highlight_part: None,
            cdmw_part_hover_overlay: None,
            cdmw_viewport_hovered_part: None,
            cdmw_part_name_rows: Vec::new(),
            cdmw_part_name_scroll: None,
            cdmw_cleanup_merge_distance: 0.0001,
            cdmw_loop_cut_count: 1,
            cdmw_loop_cut_factor: 0.5,
            cdmw_refine_strength: 0.5,
            cdmw_refine_iterations: 2,
            cdmw_weld_distance: 0.0001,
            cdmw_uv_offset_step: 0.05,
            cdmw_uv_scale_factor: 1.1,
            cdmw_uv_pixel_width: 1024,
            cdmw_uv_pixel_height: 1024,
            cdmw_weight_step: 0.1,
            cdmw_exit_requested: false,
            engine_hosted: false,
            engine_leave_requested: false,
            engine_open_failure: None,
            kept_camera: None,
            cdmw_tool_groups: tool_groups::ToolGroupState::default(),
            kept_hidden_parts: None,
            kept_selected_parts: None,
            followers_seen_at: None,
            cdmw_browsing: None,
            kept_preview_scene: None,
            cdmw_texture_upload_failed: false,
            preview_scene_set_aside: false,
            followers_seen_revision: None,
            cdmw_finish_accepted: false,
            #[cfg(test)]
            cdmw_transaction_attempts: 0,
            #[cfg(test)]
            material_reload_count: 0,
        }
    }

    fn new_cdmw(
        bridge: CdmwBridge,
        document: MeshDocument,
        embedded_parent_hwnd: Option<u64>,
    ) -> Result<Self> {
        let mut application = Self::new(None, None);
        application.embedded_parent_hwnd = embedded_parent_hwnd;
        application.install_cdmw(bridge, document)?;
        Ok(application)
    }

    /// A helper that has its window, device and pipelines before it has a session.
    fn new_pending(input: PendingSessionInput, embedded_parent_hwnd: Option<u64>) -> Self {
        let mut application = Self::new(None, None);
        application.embedded_parent_hwnd = embedded_parent_hwnd;
        application.cdmw_pending = Some(input);
        application.status = "Waiting for a CDMW session".to_owned();
        application
    }

    /// An edit in Browse's own process (P4 V3): the Preview lends its window and
    /// renderer; the session arrives as `open_session` on the routed input.
    fn new_engine_edit(
        input: PendingSessionInput,
        embedded_parent_hwnd: u64,
        window: Arc<Window>,
        renderer: WindowRenderer,
        camera: Option<OrbitCamera>,
    ) -> Self {
        let mut application = Self::new_pending(input, Some(embedded_parent_hwnd));
        application.engine_hosted = true;
        application.kept_camera = camera;
        application.egui_state = Some(egui_winit::State::new(
            application.egui_context.clone(),
            egui::ViewportId::ROOT,
            window.as_ref(),
            Some(window.scale_factor() as f32),
            window.theme(),
            None,
        ));
        application.renderer = Some(renderer);
        application.window = Some(window);
        application
    }

    /// Show Browse's resident model in the editor before its session exists (P4 V4).
    /// Authoring is off and every tool group says it is preparing; parts can be
    /// shown, hidden and inspected. `open_session` then installs the session over it.
    fn install_view(&mut self, bridge: CdmwBridge, document: MeshDocument) -> Result<()> {
        let renderer = self.renderer.take();
        let installed = self.install_cdmw(bridge, document);
        self.renderer = renderer;
        installed?;
        if let Some(camera) = self.kept_camera.take() {
            self.camera.keep_orbit_of(&camera);
            // Applied again after the session's own framing.
            self.kept_camera = Some(camera);
        }
        if let Some(mut renderer) = self.renderer.take() {
            let configured = self.configure_renderer(&mut renderer);
            self.renderer = Some(renderer);
            configured.map_err(anyhow::Error::msg)?;
        }
        let reason = "The edit session is being prepared.";
        let groups = tool_groups::TOOL_GROUPS
            .iter()
            .map(|group| {
                (
                    (*group).to_owned(),
                    json!({"ready": false, "reason": reason}),
                )
            })
            .collect::<serde_json::Map<_, _>>();
        self.cdmw_tool_groups = tool_groups::ToolGroupState::from_host(&json!({"groups": groups}));
        // Clicks in the view orbit until the session arrives; parts are picked in
        // the Parts list (whole parts only), which carries over to the session.
        self.cdmw_rail_page = None;
        self.cdmw_orbit_mode = true;
        self.status = reason.to_owned();
        if let Some(window) = &self.window {
            window.request_redraw();
        }
        Ok(())
    }

    #[must_use]
    fn showing_view(&self) -> bool {
        self.cdmw_bridge
            .as_ref()
            .is_some_and(CdmwBridge::is_view_only)
    }

    /// The session arrived for an editor showing Browse's model: become a pending
    /// helper again and open it as one does, keeping the camera and hidden parts.
    fn open_session_over_view(&mut self, line: Value) {
        let Some(bridge) = self.cdmw_bridge.take() else {
            return;
        };
        let Some(input) = bridge.into_pending_input() else {
            return;
        };
        self.kept_camera = Some(self.camera.clone());
        self.kept_hidden_parts = Some(self.cdmw_hidden_parts.clone());
        // Only whole parts can be selected before the session (P4 V4); they carry over.
        self.kept_selected_parts = self
            .mesh
            .as_ref()
            .map(|mesh| mesh.selection.submeshes.clone())
            .filter(|parts| !parts.is_empty());
        self.cdmw_tool_groups = tool_groups::ToolGroupState::default();
        input.requeue(line);
        self.cdmw_pending = Some(input);
    }

    /// Parts hidden or selected while the editor showed Browse's model carry over
    /// to the session when its part list matches (P4 V4).
    fn apply_kept_view_parts(&mut self) {
        let parts = self.document.as_ref().map_or(0, |document| {
            document
                .lods
                .get(self.active_lod_index)
                .map_or(0, |lod| lod.submeshes.len())
        });
        let fits = |kept: &HashSet<u32>| kept.iter().all(|part| (*part as usize) < parts);
        if let Some(hidden) = self.kept_hidden_parts.take()
            && fits(&hidden)
        {
            self.cdmw_hidden_parts = hidden;
        }
        if let Some(selected) = self.kept_selected_parts.take()
            && fits(&selected)
            && let Some(mesh) = self.mesh.as_mut()
        {
            let _ = mesh.set_selection(cdmw_mesh::Selection {
                submeshes: selected,
                ..cdmw_mesh::Selection::default()
            });
        }
    }

    /// An editor that shows Browse's model first (P4 V4): the window and renderer
    /// are lent by the Preview and the session comes later as `open_session`.
    fn new_view_edit(
        embedded_parent_hwnd: u64,
        window: Arc<Window>,
        renderer: WindowRenderer,
        camera: Option<OrbitCamera>,
    ) -> Self {
        let mut application = Self::new(None, None);
        application.embedded_parent_hwnd = Some(embedded_parent_hwnd);
        application.engine_hosted = true;
        application.kept_camera = camera;
        application.egui_state = Some(egui_winit::State::new(
            application.egui_context.clone(),
            egui::ViewportId::ROOT,
            window.as_ref(),
            Some(window.scale_factor() as f32),
            window.theme(),
            None,
        ));
        application.renderer = Some(renderer);
        application.window = Some(window);
        application
    }

    /// Move this edit into a window of its own (P4 V5, Promote to tab). Its scene
    /// is uploaded into `renderer` (whose textures are found on the shared device),
    /// and the renderer it borrowed is returned with the camera, for the Preview.
    fn move_to_window(
        &mut self,
        window: Arc<Window>,
        mut renderer: WindowRenderer,
        parent_hwnd: u64,
    ) -> Result<
        (
            Option<WindowRenderer>,
            OrbitCamera,
            Option<cdmw_render_wgpu::KeptScene>,
        ),
        String,
    > {
        self.preview_scene_set_aside = true; // this renderer is the edit's own
        self.prepare_renderer_replacement();
        self.configure_renderer(&mut renderer)?;
        renderer.restore_egui_font_atlas(self.egui_context.fonts(|fonts| fonts.image()));
        let lent = self.renderer.replace(renderer);
        self.finish_renderer_replacement();
        self.egui_state = Some(egui_winit::State::new(
            self.egui_context.clone(),
            egui::ViewportId::ROOT,
            window.as_ref(),
            Some(window.scale_factor() as f32),
            window.theme(),
            None,
        ));
        self.embedded_parent_hwnd = Some(parent_hwnd);
        window.request_redraw();
        self.window = Some(window);
        Ok((lent, self.camera.clone(), self.kept_preview_scene.take()))
    }

    /// The edited file and its mesh for viewports that follow it read-only
    /// (P4 V5): at most every quarter of a second, so a stroke shows in steps.
    pub(crate) fn mesh_for_followers(
        &mut self,
        now: Instant,
    ) -> Option<(String, crate::engine::FollowedRevision, &WorkingMesh)> {
        if self
            .followers_seen_at
            .is_some_and(|at| now < at + std::time::Duration::from_millis(250))
        {
            return None;
        }
        let (_, revision, _) = self.engine_followed_mesh()?;
        self.followers_seen_at = Some(now);
        self.followers_seen_revision = Some(revision);
        self.engine_followed_mesh()
    }

    /// When followers should next be given this edit's mesh: the end of the
    /// follow interval, once the mesh has changed since they last had it. Without
    /// it a last change waited for the next event (section 8.8 R13).
    pub(crate) fn followers_wake_at(&self) -> Option<Instant> {
        let (_, revision, _) = self.engine_followed_mesh()?;
        if self.followers_seen_revision == Some(revision) {
            return None;
        }
        Some(self.followers_seen_at.map_or_else(Instant::now, |at| {
            at + std::time::Duration::from_millis(250)
        }))
    }

    /// The mesh followers show now, without the follow interval (for leaving).
    pub(crate) fn engine_followed_mesh(
        &self,
    ) -> Option<(String, crate::engine::FollowedRevision, &WorkingMesh)> {
        // An edit in neutral or replacement coordinates would be drawn out of place
        // in a preview of the file (section 8.1, item 5): it is not followed.
        let manifest = self.cdmw_bridge.as_ref()?.manifest();
        if manifest.source.get("coordinates").and_then(Value::as_str) == Some("neutral") {
            return None;
        }
        let path = self.engine_source_path()?;
        let mesh = self.mesh.as_ref()?;
        let revision = crate::engine::FollowedRevision {
            mesh: mesh.identity(),
            geometry: mesh.geometry_revision,
            topology: mesh.topology_generation,
        };
        Some((path, revision, mesh))
    }

    /// Hand the renderer and the camera back to the Preview when the edit ends.
    fn give_back_view(
        &mut self,
    ) -> (
        Option<WindowRenderer>,
        OrbitCamera,
        Option<cdmw_render_wgpu::KeptScene>,
    ) {
        self.egui_state = None;
        self.window = None;
        self.cdmw_configured_materials_sig = None;
        (
            self.renderer.take(),
            self.camera.clone(),
            self.kept_preview_scene.take(),
        )
    }

    /// End this edit: an engine-hosted edit gives the view back; a helper of its own exits.
    fn leave_or_exit(&mut self, event_loop: &ActiveEventLoop) {
        if self.engine_hosted {
            self.engine_leave_requested = true;
        } else {
            event_loop.exit();
        }
    }

    #[must_use]
    /// The window this edit draws in (Browse's lent one or its own).
    fn engine_window_id(&self) -> Option<winit::window::WindowId> {
        self.window.as_ref().map(|window| window.id())
    }

    /// Browse is shown around this edit, or the editor again (P15 step 5a).
    pub(crate) fn set_cdmw_browsing(&mut self, browsing: bool) {
        match (browsing, self.cdmw_browsing) {
            (true, None) => {
                self.cancel_active_gesture("Browse Archives is shown");
                self.cdmw_pbr_paint.browsing_saved_active = self.cdmw_pbr_paint.active;
                self.cdmw_tattoo.browsing_saved_active = self.cdmw_tattoo.is_active();
                self.disarm_cdmw_pbr_paint();
                self.cdmw_browsing = Some(self.cdmw_orbit_mode);
                self.cdmw_orbit_mode = true;
            }
            (false, Some(orbit_before)) => {
                self.cdmw_browsing = None;
                self.cdmw_orbit_mode = orbit_before;
                if self.cdmw_pbr_paint.session.is_some()
                    && std::mem::take(&mut self.cdmw_pbr_paint.browsing_saved_active)
                {
                    self.cdmw_pbr_paint.active = true;
                }
                if std::mem::take(&mut self.cdmw_tattoo.browsing_saved_active) {
                    let _ = self.start_cdmw_tattoos();
                }
            }
            _ => {}
        }
        if let Some(window) = &self.window {
            window.request_redraw();
        }
    }

    pub(crate) fn cdmw_browsing(&self) -> bool {
        self.cdmw_browsing.is_some()
    }

    fn engine_leave_requested(&self) -> bool {
        self.engine_leave_requested
    }

    /// Why this edit's session never opened, when it did not.
    fn engine_open_failure(&self) -> Option<&str> {
        self.engine_open_failure.as_deref()
    }

    /// The pending session could not open: say why, then end this edit or helper.
    /// A helper of its own tells its host on `pending_failed`; an edit in Browse's
    /// process keeps the reason for the line that ends it, which names its session.
    fn fail_pending_open(
        &mut self,
        event_loop: &ActiveEventLoop,
        error: String,
        announce_windows: Option<(u64, u64)>,
    ) {
        error!("{error}");
        if self.engine_hosted {
            self.engine_open_failure = Some(error);
        } else if let Some((child_hwnd, parent_hwnd)) = announce_windows {
            let _ = cdmw_session::announce_pending_ready(child_hwnd, parent_hwnd, Some(&error));
        }
        self.leave_or_exit(event_loop);
    }

    /// Whether CDMW accepted this edit's Finish (its followers then wait for the
    /// finished package instead of going back to their own mesh).
    fn engine_finished(&self) -> bool {
        self.cdmw_finish_accepted
    }

    /// The archive file this edit edits, as followers match it.
    /// Whether this edit's parts are one file's, in that file's order, so a preview
    /// that shows the file with others can follow them part by part (P5). A set's
    /// parts come from several files and follow only a preview of the same set.
    pub(crate) fn engine_edit_is_one_file(&self) -> bool {
        self.cdmw_bridge
            .as_ref()
            .is_some_and(|bridge| bridge.manifest().item_set_files.len() <= 1)
    }

    fn engine_source_path(&self) -> Option<String> {
        Some(
            self.cdmw_bridge
                .as_ref()?
                .manifest()
                .source
                .get("path")?
                .as_str()?
                .to_owned(),
        )
    }

    fn engine_camera_report(&self) -> Value {
        camera_report(&self.camera)
    }

    /// After an engine-hosted edit installed its session: the renderer's upload
    /// count and what its texture cache keeps.
    fn engine_installed_uploads(
        &self,
    ) -> Option<(u64, cdmw_render_wgpu::texture_cache::RetainedTextureReport)> {
        if self.cdmw_pending.is_some() || self.cdmw_bridge.is_none() || self.showing_view() {
            return None;
        }
        self.renderer.as_ref().map(|renderer| {
            (
                renderer.texture_upload_count(),
                renderer.retained_texture_report(),
            )
        })
    }

    fn collect_resident_texture_bytes(&self) -> HashMap<String, Arc<[u8]>> {
        let mut resident = HashMap::new();
        for texture in &self.cdmw_texture_resources {
            let key = texture.metadata.source_sha256.trim().to_ascii_uppercase();
            if !key.is_empty() {
                resident
                    .entry(key)
                    .or_insert_with(|| Arc::clone(&texture.bytes));
            }
        }
        for layer_set in &self.cdmw_material_layers {
            for texture in layer_set.textures.iter().flatten() {
                let key = texture.source_sha256.trim().to_ascii_uppercase();
                if !key.is_empty() {
                    resident
                        .entry(key)
                        .or_insert_with(|| Arc::clone(&texture.bytes));
                }
            }
        }
        for piece in &self.cdmw_reference_pieces {
            for texture in &piece.textures {
                let key = texture.metadata.source_sha256.trim().to_ascii_uppercase();
                if !key.is_empty() {
                    resident
                        .entry(key)
                        .or_insert_with(|| Arc::clone(&texture.bytes));
                }
            }
            for layer_set in &piece.layers {
                for texture in layer_set.textures.iter().flatten() {
                    let key = texture.source_sha256.trim().to_ascii_uppercase();
                    if !key.is_empty() {
                        resident
                            .entry(key)
                            .or_insert_with(|| Arc::clone(&texture.bytes));
                    }
                }
            }
        }
        resident
    }

    fn cdmw_configured_materials_signature(&self) -> CdmwConfiguredMaterialsSignature {
        CdmwConfiguredMaterialsSignature {
            lod_index: self.active_lod_index,
            textures: self
                .cdmw_texture_resources
                .iter()
                .map(|texture| {
                    (
                        texture.role,
                        texture.material_indices_by_lod.clone(),
                        texture.metadata.source_sha256.trim().to_ascii_lowercase(),
                    )
                })
                .collect(),
            presentations: self.cdmw_material_presentations.clone(),
            layers: self
                .cdmw_material_layers
                .iter()
                .map(|layer| CdmwLayerSignature {
                    lod_index: layer.lod_index,
                    material_index: layer.material_index,
                    uniform_bits: layer_uniform_bits(&layer.uniform),
                    textures: layer
                        .textures
                        .iter()
                        .map(|slot| {
                            slot.as_ref().map(|texture| {
                                (
                                    texture.role,
                                    texture.source_sha256.trim().to_ascii_uppercase(),
                                )
                            })
                        })
                        .collect(),
                })
                .collect(),
        }
    }

    /// Answer the pending helper's one request: open the session into the window and
    /// renderer that already exist, then say hello and ready as a fresh launch does.
    fn poll_pending_session(&mut self, event_loop: &ActiveEventLoop) {
        let Some(input) = self.cdmw_pending.as_ref() else {
            return;
        };
        let Some(window) = self.window.clone() else {
            return; // the request waits in the queue until the window exists
        };
        let request = match input.poll() {
            Ok(None) => return,
            Ok(Some(request)) => request,
            Err(error) => {
                self.fail_pending_open(
                    event_loop,
                    format!("pending Mesh Editor helper refused: {error}"),
                    None,
                );
                return;
            }
        };
        let (Some(input), PendingRequest::Open(manifest_path)) =
            (self.cdmw_pending.take(), request)
        else {
            self.leave_or_exit(event_loop);
            return;
        };
        let child_hwnd = cdmw_win32_embed::window_hwnd(window.as_ref()).unwrap_or(0);
        let parent_hwnd = self.embedded_parent_hwnd.unwrap_or(0);
        let resident_textures = self.collect_resident_texture_bytes();
        let opened = CdmwBridge::open_pending_with_resident_textures(
            &manifest_path,
            input,
            &resident_textures,
        )
        .map_err(|error| {
            format!(
                "failed to open CDMW session {}: {error}",
                manifest_path.display()
            )
        })
        .and_then(|(bridge, document)| {
            // Install without a renderer, then configure the existing one once.
            let renderer = self.renderer.take();
            let installed = self
                .install_cdmw(bridge, document)
                .map_err(|error| error.to_string());
            self.renderer = renderer;
            installed
        });
        if let Err(error) = opened {
            self.fail_pending_open(event_loop, error, Some((child_hwnd, parent_hwnd)));
            return;
        }
        if self.viewport_rect.is_some()
            && let Some(camera) = self.kept_camera.take()
        {
            // Browse's view, kept: same angle, target and distance (P4 V3).
            self.camera.keep_orbit_of(&camera);
        }
        self.apply_kept_view_parts();
        if let Some(Err(error)) = self
            .cdmw_bridge
            .as_ref()
            .map(|bridge| bridge.announce_hello(child_hwnd, parent_hwnd))
        {
            self.fail_pending_open(event_loop, format!("CDMW handshake failed: {error}"), None);
            return;
        }
        let mut renderer_ok = true;
        if let Some(mut renderer) = self.renderer.take() {
            match self.configure_renderer(&mut renderer) {
                Ok(()) => self.renderer = Some(renderer),
                Err(error) => {
                    renderer_ok = false;
                    self.renderer_failed(error);
                }
            }
        }
        if renderer_ok
            && let Some(Err(error)) = self.cdmw_bridge.as_ref().map(CdmwBridge::announce_ready)
        {
            self.fail_pending_open(event_loop, format!("CDMW handshake failed: {error}"), None);
            return;
        }
        window.set_title("CDMW — Mesh Editor");
        self.status.push_str(" · waiting for CDMW");
        window.request_redraw();
    }

    fn install_cdmw(&mut self, mut bridge: CdmwBridge, document: MeshDocument) -> Result<()> {
        // A session's layer edits, and what CDMW was told shows live, are its own (B item 6).
        self.cdmw_layer_texture_edits = cdmw_live_textures::LayerTextureEdits::default();
        self.cdmw_published_live_textures = None;
        let source_lod_index = bridge.source_lod_index();
        let source_path = bridge
            .manifest()
            .source
            .get("path")
            .and_then(Value::as_str)
            .filter(|value| !value.trim().is_empty())
            .map_or_else(|| PathBuf::from("cdmw-shadow.pac"), PathBuf::from);
        let mesh =
            WorkingMesh::from_document_lod(&document, source_lod_index).with_context(|| {
                format!("CDMW authoring document could not create LOD{source_lod_index}")
            })?;
        let initial_state = bridge.manifest().state.clone();
        let authoritative_base_revision = bridge.manifest().base_revision;
        let output_policy = bridge
            .manifest()
            .output_policy
            .get("policy")
            .and_then(Value::as_str)
            .unwrap_or("exact_game_asset")
            .to_owned();
        let initial_shadow_revision = bridge.shadow_revision();
        let cdmw_texture_package_reason = bridge
            .manifest()
            .texture_status
            .get("reason")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .trim()
            .to_owned();
        let cdmw_texture_resources = bridge
            .take_textures()
            .into_iter()
            .map(loaded_cdmw_texture)
            .collect::<Vec<_>>();
        let cdmw_material_presentations = bridge.take_material_presentations();
        let cdmw_material_factors = cdmw_material_presentations
            .iter()
            .map(|presentation| loaded_cdmw_material_factor(presentation, document.lods.len()))
            .collect::<Vec<_>>();
        let application = self;
        application.cdmw_material_layers = bridge.take_layers();
        application.cdmw_reference_pieces = bridge.take_reference_pieces();
        application.install_loaded_mesh_with_materials(
            LoadedMesh {
                path: source_path,
                document,
                mesh,
                other_lod_meshes: Vec::new(),
                textures: cdmw_texture_resources.clone(),
                material_parameters: Vec::new(),
                material_factors: cdmw_material_factors,
                skeleton: None,
            },
            false,
            source_lod_index,
        );
        if let Some(mesh) = &application.mesh {
            application.camera.frame_integrated_startup(mesh);
        }
        if !application.cdmw_reference_pieces.is_empty() {
            application.frame_item_set();
        }
        let hair = bridge.hair_from_state(&initial_state)?;
        application.cdmw_state = initial_state;
        application.hair.pending_start = application.cdmw_state["hair"]["start_mode"]
            .as_str()
            .filter(|mode| matches!(*mode, "generated" | "existing"))
            .map(String::from);
        application.hydrate_hair(hair);
        application.cdmw_bridge = Some(bridge);
        application.cdmw_texture_resources = cdmw_texture_resources;
        application.cdmw_material_presentations = cdmw_material_presentations;
        application.cdmw_texture_package_reason = cdmw_texture_package_reason;
        application.refresh_cdmw_skeleton_overlay();
        application.apply_cdmw_theme();
        application.cdmw_orbit_mode = application.hair.state.is_none();
        application.status = format!(
            "CDMW shadow session loaded · Orbit mode · {output_policy} · base {authoritative_base_revision} · shadow {initial_shadow_revision} · edits are isolated until Finish Edit Mesh"
        );
        application.apply_cdmw_selection_state(true);
        application.restore_cdmw_hidden_parts();
        Ok(())
    }

    /// Start with the View ticks this mesh had when it was last finished.
    fn restore_cdmw_hidden_parts(&mut self) {
        let Some(parts) = self.mesh.as_ref().map(WorkingMesh::submesh_indices) else {
            return;
        };
        let hidden: Vec<u32> = self.cdmw_state["viewport"]["hidden_parts"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(Value::as_u64)
            .filter_map(|index| u32::try_from(index).ok())
            .filter(|index| parts.contains(index))
            .collect();
        if !hidden.is_empty() {
            self.set_cdmw_part_visibility(hidden, false);
        }
    }

    fn cdmw_mode(&self) -> bool {
        self.cdmw_bridge.is_some()
    }

    fn record_cdmw_texture_uploads(
        &mut self,
        resource_count: usize,
        uploaded_texture_count: usize,
        bound_material_count: usize,
        warning: Option<&str>,
    ) {
        self.cdmw_uploaded_texture_count = uploaded_texture_count;
        self.cdmw_textured_mode_available = uploaded_texture_count > 0 && bound_material_count > 0;
        self.cdmw_textured_mode_reason = if self.cdmw_textured_mode_available {
            String::new()
        } else if resource_count == 0 {
            if self.cdmw_texture_package_reason.is_empty() {
                "Solid (Textured) is unavailable because this session has no resolved DDS material texture."
                    .to_owned()
            } else {
                format!(
                    "Solid (Textured) is unavailable: {}",
                    self.cdmw_texture_package_reason
                )
            }
        } else if uploaded_texture_count == 0 {
            warning.map_or_else(
                || {
                    "Solid (Textured) is unavailable because no DDS material texture could be uploaded."
                        .to_owned()
                },
                |reason| {
                    format!(
                        "Solid (Textured) is unavailable because no DDS material texture could be uploaded: {reason}"
                    )
                },
            )
        } else {
            warning.map_or_else(
                || {
                    "Solid (Textured) is unavailable because uploaded textures have no unambiguous owner in this mesh revision."
                        .to_owned()
                },
                |reason| {
                    format!(
                        "Solid (Textured) is unavailable because uploaded textures could not bind to this mesh revision: {reason}"
                    )
                },
            )
        };
        self.follow_cdmw_texture_availability();
    }

    /// Draw Faces while a mode that samples textures has none to sample, and go
    /// back to the mode asked for once they are there.
    ///
    /// A session without textures (a draft whose files are gone, a failed upload)
    /// used to overwrite the view mode itself. The editor publishes its view mode
    /// as the shared Preview setting, so that one session's fallback was saved as
    /// "Faces (No Textures)" for every viewport: Browse Archives and each later
    /// editor then drew untextured until someone picked Solid (Textured) again
    /// (Fredric, 2026-11-22). The mode asked for is kept here instead, and it is
    /// what `current_shared_preview_settings` reports.
    fn follow_cdmw_texture_availability(&mut self) {
        if self.cdmw_textured_mode_available {
            if let Some(wanted) = self.cdmw_textured_view_mode_wanted.take()
                && self.view_mode == ViewMode::Solid
            {
                self.view_mode = wanted;
            }
        } else if cdmw_ui::cdmw_view_mode_needs_textures(self.view_mode) {
            self.cdmw_textured_view_mode_wanted = Some(self.view_mode);
            self.view_mode = ViewMode::Solid;
        }
    }

    /// The view mode this editor holds as its preference: the one asked for, even
    /// while a session without textures draws Faces in its place.
    fn cdmw_preferred_view_mode(&self) -> ViewMode {
        match self.cdmw_textured_view_mode_wanted {
            Some(wanted) if self.view_mode == ViewMode::Solid => wanted,
            _ => self.view_mode,
        }
    }

    fn cdmw_layer_visible_submeshes(&self) -> Option<HashSet<u32>> {
        if !self.cdmw_mode() {
            return None;
        }
        let expected = self.mesh.as_ref()?.submesh_indices();
        let layers = self
            .cdmw_state
            .get("geometry_layers")?
            .get("layers")?
            .as_array()?;
        if layers.is_empty() {
            return None;
        }
        let mut assigned = HashSet::new();
        let mut visible = HashSet::new();
        for layer in layers {
            let indices = layer.get("submesh_indices")?.as_array()?;
            let parsed = indices
                .iter()
                .map(|value| value.as_u64().and_then(|index| u32::try_from(index).ok()))
                .collect::<Option<Vec<_>>>()?;
            for index in &parsed {
                if !expected.contains(index) || !assigned.insert(*index) {
                    return None;
                }
            }
            if layer.get("base").and_then(Value::as_bool) == Some(true)
                || layer.get("visible").and_then(Value::as_bool) == Some(true)
            {
                visible.extend(parsed);
            }
        }
        (assigned == expected).then_some(visible)
    }

    fn refresh_cdmw_skeleton_overlay(&mut self) {
        self.cdmw_rig.update(&self.cdmw_state);
        self.refresh_cdmw_rig_pose();
        self.cdmw_cloth_paint.update(&self.cdmw_state);
        match parse_cdmw_skeleton_overlay(&self.cdmw_state) {
            Ok(overlay) => {
                self.skeleton_overlay_lines = overlay.lines;
                self.cdmw_skeleton_overlay_reason = format!(
                    "{} complete bones · {} hierarchy segments",
                    overlay.bone_count,
                    self.skeleton_overlay_lines.len() / 2
                );
            }
            Err(reason) => {
                self.skeleton_overlay_lines.clear();
                self.cdmw_skeleton_overlay_reason = reason;
                self.show_bones = false;
            }
        }
        if let Some(renderer) = &mut self.renderer
            && let Err(error) = renderer.set_skeleton_lines(&self.skeleton_overlay_lines)
        {
            self.show_bones = false;
            self.status = format!("Skeleton overlay upload failed: {error}");
        }
    }

    fn cdmw_busy(&self) -> bool {
        self.cdmw_pending_request.is_some()
    }

    fn cdmw_morph_comparison_active(&self) -> bool {
        self.cdmw_state
            .get("morph_refit")
            .and_then(|state| state.get("corrections_enabled"))
            .and_then(Value::as_bool)
            == Some(false)
    }

    fn submit_cdmw_local_edit(&mut self, edit: CdmwLocalEdit) {
        match edit {
            CdmwLocalEdit::Geometry(label) => self.submit_cdmw_transaction(&label, None),
            CdmwLocalEdit::VertexGeometry(label, handles) => {
                self.submit_cdmw_transaction(&label, Some(&handles))
            }
            CdmwLocalEdit::Selection(label) => {
                let Some(mesh) = &self.mesh else {
                    return;
                };
                match cdmw_session::selection_payload(mesh) {
                    Ok(selection) => self.submit_cdmw_command(
                        "select",
                        json!({"selection": selection, "operation": "replace"}),
                        &label,
                    ),
                    Err(error) => self.status = format!("Could not map selection: {error}"),
                }
            }
        }
    }

    fn submit_cdmw_transaction(&mut self, label: &str, handles: Option<&[VertexHandle]>) {
        if self.cdmw_busy() {
            self.status = "Finish the pending CDMW operation before editing again".to_owned();
            return;
        }
        #[cfg(test)]
        {
            self.cdmw_transaction_attempts = self.cdmw_transaction_attempts.saturating_add(1);
        }
        let result = match (&mut self.cdmw_bridge, &self.document, &self.mesh) {
            (Some(bridge), Some(document), Some(mesh)) => {
                if let Some(handles) = handles {
                    bridge.submit_vertex_transaction(document, mesh, handles, label)
                } else {
                    bridge.submit_transaction(document, mesh, label)
                }
            }
            _ => return,
        };
        match result {
            Ok(request_id) => {
                self.cdmw_pending_request = Some(CdmwPendingRequest {
                    request_id,
                    event: "transaction_result",
                    label: label.to_owned(),
                    origin: None,
                });
                self.status = format!("Recording {label} in the isolated CDMW shadow history…");
            }
            Err(error) => self.status = format!("Could not queue edit transaction: {error}"),
        }
    }

    fn apply_material_inspection(&mut self, change: MaterialInspectionChange) {
        match change {
            MaterialInspectionChange::HideSelection(hide) => {
                self.material_inspection.hide_selection = hide
            }
            MaterialInspectionChange::LightStrength(strength) => {
                self.material_inspection.light_strength = strength.clamp(0.0, 2.0)
            }
            MaterialInspectionChange::VeilScreen(screen) => {
                self.material_inspection.veil_screen = screen
            }
            MaterialInspectionChange::Light(placement) => {
                // Placed relative to the view at this moment, then fixed in the
                // scene: orbiting the camera afterwards moves around the light.
                let [toward, right, up] = self
                    .renderer
                    .as_ref()
                    .map(|renderer| renderer.camera_basis())
                    .unwrap_or([[0.0, 0.0, -1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]);
                self.material_inspection.placement = placement;
                self.material_inspection.light = placement.direction(toward, right, up);
            }
        }
    }

    fn set_cdmw_shader_live_preview(&mut self, changes: Vec<(u32, Option<[f32; 32]>)>) {
        for (part, factors) in changes {
            match factors {
                Some(factors) => {
                    self.cdmw_shader_live_preview.insert(part, factors);
                }
                None => {
                    self.cdmw_shader_live_preview.remove(&part);
                }
            }
        }
        self.refresh_cdmw_material_factors();
    }

    fn clear_cdmw_shader_live_preview(&mut self) {
        if !self.cdmw_shader_live_preview.is_empty() {
            self.cdmw_shader_live_preview.clear();
            self.refresh_cdmw_material_factors();
        }
    }

    /// Replace only the renderer's material numbers. Geometry and textures stay
    /// resident, so this is cheap enough to run on every slider movement.
    fn refresh_cdmw_material_factors(&mut self) {
        let lod_count = self
            .document
            .as_ref()
            .map_or(0, |document| document.lods.len());
        let lod = self.active_lod_index;
        match cdmw_live_material_factors(
            &self.cdmw_material_presentations,
            &self.cdmw_shader_live_preview,
            lod_count,
            lod,
        ) {
            Ok(factors) => {
                if let Some(renderer) = &mut self.renderer
                    && let Err(error) = renderer.replace_material_factors(&factors, lod)
                {
                    self.status = format!("Shader preview failed: {error}");
                }
            }
            Err(error) => self.status = format!("Shader preview failed: {error}"),
        }
    }

    fn submit_cdmw_command(&mut self, command: &str, arguments: Value, label: &str) {
        if self.cdmw_busy() {
            self.status = "Finish the pending CDMW operation before starting another".to_owned();
            return;
        }
        // The Hair panel's own requests; the editor's first hair_begin of a session is not one.
        let from_hair_panel = matches!(
            command,
            "hair_color" | "hair_texture" | "hair_texture_export"
        ) || (command == "hair_begin"
            && arguments.get("change_references").is_some());
        if from_hair_panel && self.hair.active() && self.hair.preparing() {
            // The reply carries the host's hair, which does not have the edit still being
            // prepared; taking it would drop that edit without a word.
            let wait = "Wait for the current hair edit to finish, then try again.";
            self.hair.feedback = wait.into();
            self.status = wait.to_owned();
            return;
        }
        let origin = cdmw_request_origin(command, &arguments);
        let arguments = match self.cdmw_command_arguments(command, arguments) {
            Ok(arguments) => arguments,
            Err(error) => {
                self.status = format!("Could not queue {label}: {error}");
                return;
            }
        };
        let Some(bridge) = &mut self.cdmw_bridge else {
            return;
        };
        match bridge.submit_command(command, arguments) {
            Ok(request_id) => {
                self.cdmw_pending_request = Some(CdmwPendingRequest {
                    request_id,
                    event: "command_result",
                    label: label.to_owned(),
                    origin,
                });
                self.status = format!("{label}…");
            }
            Err(error) => self.status = format!("Could not queue {label}: {error}"),
        }
    }

    fn cdmw_command_arguments(&self, command: &str, arguments: Value) -> Result<Value, String> {
        if !matches!(
            command,
            "rig_adjust_weight"
                | "rig_normalize_weights"
                | "rig_transfer_weights"
                | "rig_set_weight"
                | "rig_paint_stroke"
                | "rig_smooth_weights"
                | "rig_prune_weights"
                | "rig_mirror_weights"
                | "rig_transfer_reference_weights"
                | "cloth_paint_set"
                | "cloth_pin_set"
                // The editor's own selection, also when CDMW sends these by name.
                | "topology"
                | "mesh_action"
        ) {
            return Ok(arguments);
        }
        let selection = self
            .mesh
            .as_ref()
            .map_or_else(|| Ok(json!({})), cdmw_session::selection_payload)
            .map_err(|error| format!("could not map the rig-weight selection: {error}"))?;
        let mut object = arguments
            .as_object()
            .cloned()
            .ok_or_else(|| "command arguments must be an object".to_owned())?;
        object.insert("selection".to_owned(), selection);
        Ok(Value::Object(object))
    }

    fn submit_cdmw_topology(&mut self, action: &'static str, label: &str, params: Value) {
        let selection = self
            .mesh
            .as_ref()
            .map_or_else(|| Ok(json!({})), cdmw_session::selection_payload);
        match selection {
            Ok(selection) => self.submit_cdmw_command(
                "topology",
                json!({
                    "action": action,
                    "selection": selection,
                    "params": params,
                    "label": label
                }),
                label,
            ),
            Err(error) => self.status = format!("Could not map topology selection: {error}"),
        }
    }

    fn submit_cdmw_mesh_action(&mut self, action: &'static str, label: &str, params: Value) {
        let selection = self
            .mesh
            .as_ref()
            .map_or_else(|| Ok(json!({})), cdmw_session::selection_payload);
        match selection {
            Ok(selection) => self.submit_cdmw_command(
                "mesh_action",
                json!({
                    "action": action,
                    "selection": selection,
                    "params": params,
                    "label": label
                }),
                label,
            ),
            Err(error) => self.status = format!("Could not map mesh action selection: {error}"),
        }
    }

    /// Send the Finish that waited for an edit, once nothing is in flight. True
    /// when it was sent.
    fn send_waiting_cdmw_finish(&mut self) -> bool {
        if !(self.cdmw_finish_waiting || self.cdmw_pbr_paint.finish_waiting)
            || self.cdmw_busy()
            || self.hair.preparing()
            || self.cdmw_pbr_paint.persist.saving()
        {
            return false;
        }
        self.cdmw_pbr_paint.finish_waiting = false;
        self.submit_cdmw_finish();
        true
    }

    /// Show an edited texture in place of the loaded one (step 8). Before the textures
    /// are loaded the latest edit per texture waits and is applied once they are.
    fn apply_cdmw_texture_update(&mut self, source_sha256: String, path: PathBuf, revision: u64) {
        let known = cdmw_live_textures::known_texture(
            &self.cdmw_texture_sources,
            &self.cdmw_material_layers,
            &self.cdmw_layer_texture_edits,
            &source_sha256,
        );
        let Some(renderer) = self.renderer.as_mut() else {
            self.cdmw_pending_texture_updates
                .insert(source_sha256, (path, revision));
            return;
        };
        if !known && self.cdmw_texture_sources.is_empty() && self.cdmw_material_layers.is_empty() {
            // The textures are still loading; the load applies it (or says it is unknown).
            self.cdmw_pending_texture_updates
                .insert(source_sha256, (path, revision));
            return;
        }
        // A material texture, or a layer the shader combines (B item 6); one answer each.
        self.cdmw_configured_materials_sig = None;
        let error = cdmw_live_textures::apply_texture_update(
            renderer,
            &self.cdmw_texture_sources,
            &mut self.cdmw_material_layers,
            &mut self.cdmw_layer_texture_edits,
            &source_sha256,
            &path,
        )
        .err();
        if let Some(bridge) = &self.cdmw_bridge {
            let _ = bridge.publish_texture_updated(&source_sha256, revision, error.as_deref());
        }
    }

    /// Which textures an edit shows on, per LOD 0 part (B item 6).
    fn cdmw_live_texture_report(
        &self,
        renderer: &WindowRenderer,
    ) -> BTreeMap<String, BTreeSet<u32>> {
        cdmw_live_textures::live_texture_sources(
            &self.cdmw_texture_resources,
            &self.cdmw_texture_sources,
            &self.cdmw_material_layers,
            &self.cdmw_layer_texture_edits,
            |lod_index, material_index| renderer.material_layers_bound(lod_index, material_index),
        )
    }

    fn publish_cdmw_live_textures(&mut self) {
        let Some(renderer) = self.renderer.as_ref() else {
            return;
        };
        let shown = self.cdmw_live_texture_report(renderer);
        self.send_cdmw_live_textures(shown);
    }

    /// Tell CDMW which textures an edit shows on, when that changed.
    fn send_cdmw_live_textures(&mut self, shown: BTreeMap<String, BTreeSet<u32>>) {
        if self.cdmw_published_live_textures.as_ref() == Some(&shown) {
            return;
        }
        let Some(bridge) = self
            .cdmw_bridge
            .as_ref()
            .filter(|bridge| !bridge.is_view_only())
        else {
            return;
        };
        if bridge.publish_live_textures(&shown).is_ok() {
            self.cdmw_published_live_textures = Some(shown);
        }
    }

    fn submit_cdmw_finish(&mut self) {
        if self.cdmw_pbr_paint.session.is_some()
            && (self.cdmw_pbr_paint.persist.saving() || self.start_pbr_paint_save_if_changed(true))
        {
            self.cdmw_pbr_paint.finish_waiting = true;
            self.cdmw_finish_waiting = true;
            self.status =
                "Finish Edit Mesh is waiting for 3D PBR Paint layers to finish saving".to_owned();
            return;
        }
        self.cdmw_pbr_paint.finish_waiting = false;
        if self.cdmw_busy() || self.hair.preparing() {
            if self.hair.active() {
                self.hair.pending_finish = true;
            } else {
                // The Finish waits for the edit in flight and is sent after it, from
                // the editor or from CDMW's end-edit prompt alike; dropping it left
                // CDMW waiting for a Finish that never came (journey 3).
                self.cdmw_finish_waiting = true;
            }
            self.status = if self.hair.active() {
                "Finish Edit Mesh is waiting for the current edit or hair generation; wait or cancel generation"
            } else {
                // Nothing to cancel here: the Finish runs once the edit is done.
                "Finish Edit Mesh will run as soon as the current edit is done"
            }
            .to_owned();
            return;
        }
        self.cdmw_finish_waiting = false;
        let mut hidden_parts: Vec<u32> = self.cdmw_hidden_parts.iter().copied().collect();
        hidden_parts.sort_unstable();
        let Some(bridge) = &mut self.cdmw_bridge else {
            return;
        };
        match bridge.submit_finish(&hidden_parts) {
            Ok(request_id) => {
                self.cdmw_pending_request = Some(CdmwPendingRequest {
                    request_id,
                    event: "finish_result",
                    label: "Finish Edit Mesh".to_owned(),
                    origin: None,
                });
                self.status = "Validating the mesh…".to_owned();
            }
            Err(error) => self.status = format!("Could not request Finish Edit Mesh: {error}"),
        }
    }

    fn poll_cdmw(&mut self) -> bool {
        let events = self
            .cdmw_bridge
            .as_mut()
            .map(CdmwBridge::poll)
            .unwrap_or_default();
        let changed = !events.is_empty();
        for event in events {
            self.handle_cdmw_host_event(event);
        }
        changed
    }

    fn handle_cdmw_host_event(&mut self, event: HostEvent) {
        match event {
            HostEvent::Hello | HostEvent::Ready => {
                self.cdmw_host_connected = true;
                self.status =
                    "CDMW connected · edits remain isolated until Finish Edit Mesh".to_owned();
            }
            HostEvent::ToolGroups(groups) => {
                self.cdmw_tool_groups = tool_groups::ToolGroupState::from_host(&groups);
                if let Some(page) = self.cdmw_rail_page
                    && self.cdmw_tool_groups.refusal(page).is_some()
                {
                    // A tool that is no longer ready closes; nothing runs on it.
                    self.cdmw_rail_page = None;
                    self.cancel_active_gesture("The tool is being prepared");
                    self.cdmw_orbit_mode = true;
                }
                if let Some(window) = &self.window {
                    window.request_redraw();
                }
            }
            HostEvent::BlenderBridge(state) => {
                if let Some(action) = self.apply_cdmw_blender_bridge_state(state) {
                    self.handle_actions(vec![action]);
                }
                if let Some(window) = &self.window {
                    window.request_redraw();
                }
            }
            HostEvent::RefitBatch(state) => {
                self.cdmw_refit_batch = state;
                if let Some(window) = &self.window {
                    window.request_redraw();
                }
            }
            HostEvent::SaveStatus(error) => {
                // The draft saves after each change, off the change's own reply.
                self.cdmw_state["geometry_layers"]["autosave_error"] = json!(error);
                if let Some(window) = &self.window {
                    window.request_redraw();
                }
            }
            HostEvent::Ignored => {}
            HostEvent::OpenSession(_manifest, line) => self.open_session_over_view(line),
            HostEvent::MorphState(morph) => {
                // Only the morph part changes; selection and edits stay as they are.
                self.cdmw_state["morph_refit"] = morph;
                if let Some(window) = &self.window {
                    window.request_redraw();
                }
            }
            HostEvent::HistoryUpdate(fields) => self.apply_cdmw_history_update(&fields),
            HostEvent::StateSnapshot(state) => {
                if self.cdmw_busy() {
                    self.handle_cdmw_host_event(HostEvent::Fatal(
                        "host state snapshot arrived while a request was pending".to_owned(),
                    ));
                    return;
                }
                self.apply_cdmw_state(state);
            }
            HostEvent::Theme(theme) => {
                if let Some(settings) = theme.get("preview_settings") {
                    self.apply_shared_preview_settings(settings);
                }
                self.apply_cdmw_theme_payload(&theme);
                crate::shortcuts::apply_app_command_chords(&theme);
                if let Some(shortcuts) = theme.get("shortcuts") {
                    self.apply_shortcut_overrides(Some(shortcuts));
                }
            }
            HostEvent::RendererRetry => {
                if self.renderer.is_none() {
                    self.gpu_recovery.retry(Instant::now());
                }
            }
            HostEvent::Focus => {
                if let Some(window) = &self.window {
                    let _ = cdmw_win32_embed::focus_child_window(window);
                }
            }
            HostEvent::BrowsePresentation(browsing) => {
                self.set_cdmw_browsing(browsing);
            }
            HostEvent::HairStartEmpty => {
                self.hair.start_empty_requested = true;
            }
            HostEvent::TextureUpdate {
                source_sha256,
                path,
                revision,
            } => self.apply_cdmw_texture_update(source_sha256, path, revision),
            HostEvent::RunCommand(command) => {
                // Run at the next frame, where the key press would have run it.
                self.pending_host_commands.push(command);
            }
            HostEvent::SetCamera {
                yaw,
                pitch,
                distance,
                target,
                frame,
            } => {
                if frame {
                    // As Frame All does.
                    if let Some(mesh) = &self.mesh {
                        if let Some(rectangle) = self.viewport_rect {
                            self.camera.frame_all_in_viewport(mesh, rectangle);
                        } else {
                            self.camera.frame_all(mesh);
                        }
                    }
                }
                let (current_yaw, current_pitch, _target, _distance) = self.camera.orbit_state();
                if yaw.is_some() || pitch.is_some() || target.is_some() {
                    self.camera.set_orbit_state_with_roll(
                        yaw.unwrap_or(current_yaw),
                        pitch.unwrap_or(current_pitch),
                        self.camera.roll(),
                        target.map(Vec3::from),
                        None,
                    );
                }
                if let Some(distance) = distance {
                    self.camera.set_distance(distance);
                }
                self.projection = None;
                if let Some(bridge) = &self.cdmw_bridge {
                    let _ = bridge.publish_camera(camera_report(&self.camera));
                }
            }
            HostEvent::SetViewState(change) => {
                self.apply_host_view_state(change);
                self.egui_context.request_repaint();
                if let Some(window) = &self.window {
                    window.request_redraw();
                }
                if let Some(bridge) = &self.cdmw_bridge {
                    let _ = bridge.publish_view_state(self.view_state_report());
                }
            }
            HostEvent::EditorControl {
                control,
                token,
                arguments,
            } => {
                let outcome = self.apply_editor_control(control, &arguments);
                if let Some(bridge) = &self.cdmw_bridge {
                    let _ = bridge.publish_editor_control(
                        token,
                        control,
                        outcome.ok,
                        &outcome.message,
                        outcome.state,
                    );
                }
            }
            HostEvent::HighlightPart(part) => {
                let count = self
                    .document
                    .as_ref()
                    .and_then(|document| document.lods.get(self.active_lod_index))
                    .map_or(0, |lod| lod.submeshes.len());
                // A number past the parts lights nothing; the selection and the
                // panels stay as they are.
                let part = part.filter(|part| (*part as usize) < count);
                if part != self.cdmw_host_highlight_part {
                    self.cdmw_host_highlight_part = part;
                    self.egui_context.request_repaint();
                    if let Some(window) = &self.window {
                        window.request_redraw();
                    }
                }
            }
            HostEvent::SelectParts(indices) => {
                let count = self
                    .document
                    .as_ref()
                    .and_then(|document| document.lods.get(self.active_lod_index))
                    .map_or(0, |lod| lod.submeshes.len());
                let mut indices: Vec<u32> = indices
                    .into_iter()
                    .filter(|index| (*index as usize) < count)
                    .collect();
                indices.sort_unstable();
                indices.dedup();
                // The rows are in the Parts list: show it, as the Inspector's Parts button does.
                cdmw_ui::set_cdmw_sidebar_expanded(
                    &self.egui_context,
                    cdmw_ui::CDMW_INSPECTOR_SIDEBAR,
                    true,
                );
                self.egui_context.data_mut(|data| {
                    data.insert_temp(egui::Id::new("cdmw_parts_panel_open"), true)
                });
                self.handle_actions(vec![UiAction::SetPartSelection(indices)]);
            }
            HostEvent::CdmwCommand {
                command,
                label,
                arguments,
            } => {
                if command == "rig_pose_preview"
                    && arguments.get("enabled") == Some(&Value::Bool(false))
                    && self.cdmw_busy()
                {
                    // Live Link staging asks for the bind pose while a clip frame is in flight:
                    // switch the preview off as soon as that reply lands, not never.
                    self.cdmw_rig.pose_off_pending = true;
                    self.egui_context.request_repaint();
                    return;
                }
                // The action the panel's button pushes, through the same path.
                self.handle_actions(vec![UiAction::CdmwCommand {
                    command,
                    arguments,
                    label,
                }]);
            }
            HostEvent::VertexInspection {
                request_id,
                ok,
                payload,
                error,
            } => {
                self.accept_vertex_inspection(request_id, ok, payload, error);
            }
            HostEvent::Result {
                event,
                request_id,
                base_revision,
                ok,
                payload,
                error,
            } => self.handle_cdmw_result(&event, request_id, base_revision, ok, payload, &error),
            HostEvent::Cancel(reason) => {
                self.status = reason;
                self.cdmw_exit_requested = true;
            }
            HostEvent::Fatal(message) => {
                self.status = format!("CDMW protocol failure: {message}");
                // The editor closes now, so its status line is never seen: CDMW
                // shows the reason from the cancel, and stderr keeps it too.
                eprintln!("CDMW protocol failure: {message}");
                if let Some(bridge) = &mut self.cdmw_bridge {
                    let _ = bridge.cancel(&protocol_failure_reason(&message));
                }
                self.cdmw_exit_requested = true;
            }
        }
    }

    fn handle_cdmw_result(
        &mut self,
        event: &str,
        request_id: u64,
        base_revision: u64,
        ok: bool,
        payload: Value,
        error: &str,
    ) {
        let Some(pending) = self.cdmw_pending_request.as_ref() else {
            self.handle_cdmw_host_event(HostEvent::Fatal(format!(
                "unexpected {event} for request {request_id}"
            )));
            return;
        };
        let prepared = match self.cdmw_bridge.as_ref().map(|bridge| {
            bridge.prepare_host_result(
                pending.event,
                pending.request_id,
                event,
                request_id,
                base_revision,
                ok,
                &payload,
            )
        }) {
            Some(Ok(prepared)) => prepared,
            Some(Err(error)) => {
                self.handle_cdmw_host_event(HostEvent::Fatal(error.to_string()));
                return;
            }
            None => {
                self.handle_cdmw_host_event(HostEvent::Fatal(
                    "host result arrived without an active CDMW bridge".to_owned(),
                ));
                return;
            }
        };
        let label = pending.label.clone();
        let origin = pending.origin.clone();
        let feedback = cdmw_result_feedback(&payload);
        let (revision, state, document) = prepared.into_parts();
        let retain_refit_feedback = matches!(origin.as_ref(), Some(CdmwRequestOrigin::Selection))
            && document.is_none()
            && self.cdmw_refit_feedback_is_current();
        if ok && payload.get("hair_ack").is_some() {
            if let Err(error) =
                self.accept_hair_ack(payload["hair_ack"].as_u64().unwrap_or(u64::MAX))
            {
                self.handle_cdmw_host_event(HostEvent::Fatal(error.to_string()));
                return;
            }
            for key in [
                "base_revision",
                "undo_count",
                "redo_count",
                "history_cursor",
                "history_entries",
            ] {
                self.cdmw_state[key] = payload[key].clone();
            }
        } else if let Some(state) = state
            && let Err(error) = self.install_validated_cdmw_state(state, document)
        {
            self.handle_cdmw_host_event(HostEvent::Fatal(error.to_string()));
            return;
        }
        if let Some(bridge) = &mut self.cdmw_bridge
            && let Err(error) = bridge.accept_prepared_revision(revision)
        {
            self.handle_cdmw_host_event(HostEvent::Fatal(error.to_string()));
            return;
        }
        self.cdmw_pending_request.take();
        if matches!(
            label.as_str(),
            "Edit shader controls" | "Restore shader controls"
        ) {
            // The host's answer replaces the live preview, whether it accepted the edit or not.
            self.clear_cdmw_shader_live_preview();
            if !ok {
                self.cdmw_shader_panel_epoch = self.cdmw_shader_panel_epoch.wrapping_add(1);
            }
        }
        self.record_cdmw_refit_feedback(&label, ok, error, retain_refit_feedback);
        if label == "Place weapon preview" && !ok {
            self.reject_weapon_placement();
        }
        if label == "Edit Vertex Parameters" {
            self.vertex_inspector.note = if ok {
                "Vertex parameters applied.".into()
            } else {
                error.to_owned()
            };
            if ok {
                self.vertex_inspector.clear_draft();
            }
        }
        if let Some(CdmwRequestOrigin::MorphValue(definition_id)) = &origin {
            self.cdmw_morph_value_drafts.remove(definition_id);
        }
        if ok && (label == "Apply garment refit settings" || label == "Fit to body") {
            self.cdmw_refit_settings_dirty = cdmw_ui::RefitSettingsEdits::default();
            self.cdmw_refit_hydration_key.clear();
        }
        if !ok {
            self.status = format!("{label} rejected: {}", error.trim());
            if self.hair.active() {
                // The Hair panel's own line would otherwise still say the edit was prepared.
                self.hair.feedback = self.status.clone();
            }
            if matches!(
                label.as_str(),
                "Delete part" | "Delete selection" | "Delete Selection"
            ) {
                self.show_cdmw_output_delete_guidance(&self.status.clone());
            }
            self.remember_cdmw_page_feedback(origin.as_ref());
            self.finish_cdmw_history_step(request_id, false);
            if !self.cdmw_busy()
                && let Some(action) = self.retry_pending_blender_bridge_fast_apply()
            {
                self.handle_actions(vec![action]);
            }
            return;
        }
        if label == "Analyze current fit" {
            self.cdmw_refit_diagnostics = payload
                .pointer("/result/refit_diagnostics")
                .filter(|report| report.is_object())
                .cloned();
        }
        if matches!(
            label.as_str(),
            "Update morph slider"
                | "Delete morph slider"
                | "Activate morph profile"
                | "Delete morph profile"
        ) {
            self.cdmw_morph_definition_edit_id.clear();
            self.cdmw_morph_replace_selection_on_edit = false;
        }
        if event == "finish_result" {
            self.cdmw_finish_accepted = true;
            self.cdmw_exit_requested = true;
            self.status = "Finish Edit Mesh accepted by CDMW".to_owned();
            return;
        }
        let diagnostic = feedback.diagnostics.join("; ");
        if feedback.status.as_deref() == Some("noop") {
            self.status = if diagnostic.is_empty() {
                format!("{label} made no change")
            } else {
                format!("{label} made no change: {diagnostic}")
            };
        } else if diagnostic.is_empty() {
            self.status = format!("{} completed · shadow revision {base_revision}", label);
        } else {
            self.status =
                format!("{label} completed · {diagnostic} · shadow revision {base_revision}");
        }
        self.remember_cdmw_page_feedback(origin.as_ref());
        self.finish_cdmw_history_step(request_id, true);
        if !self.cdmw_busy()
            && let Some(action) = self.retry_pending_blender_bridge_fast_apply()
        {
            self.handle_actions(vec![action]);
        }
    }

    fn remember_cdmw_page_feedback(&mut self, origin: Option<&CdmwRequestOrigin>) {
        match origin {
            Some(CdmwRequestOrigin::Normals) => {
                self.cdmw_normals_feedback = Some(self.status.clone());
            }
            Some(CdmwRequestOrigin::Uv) => {
                self.cdmw_uv_feedback = Some(self.status.clone());
            }
            Some(
                CdmwRequestOrigin::Selection
                | CdmwRequestOrigin::WeaponPlacement
                | CdmwRequestOrigin::MorphValue(_)
                | CdmwRequestOrigin::ClipFrame,
            )
            | None => {}
        }
    }

    fn apply_cdmw_state(&mut self, state: Value) {
        self.cdmw_morph_value_drafts.clear();
        let prepared = match self
            .cdmw_bridge
            .as_ref()
            .map(|bridge| bridge.prepare_state_snapshot(state))
        {
            Some(Ok(prepared)) => prepared,
            Some(Err(error)) => {
                self.handle_cdmw_host_event(HostEvent::Fatal(error.to_string()));
                return;
            }
            None => {
                self.handle_cdmw_host_event(HostEvent::Fatal(
                    "host state arrived without an active CDMW bridge".to_owned(),
                ));
                return;
            }
        };
        let (revision, state, document) = prepared.into_parts();
        let result = state
            .ok_or_else(|| anyhow::anyhow!("host state snapshot was empty"))
            .and_then(|state| self.install_validated_cdmw_state(state, document));
        if let Err(error) = result {
            self.handle_cdmw_host_event(HostEvent::Fatal(error.to_string()));
            return;
        }
        if let Some(bridge) = &mut self.cdmw_bridge
            && let Err(error) = bridge.accept_prepared_revision(revision)
        {
            self.handle_cdmw_host_event(HostEvent::Fatal(error.to_string()));
        }
    }

    fn install_validated_cdmw_state(
        &mut self,
        state: Value,
        document: Option<MeshDocument>,
    ) -> Result<()> {
        let collision_update = document.is_none()
            && state.get("selection") == self.cdmw_state.get("selection")
            && (state["jiggle"]["collision_inputs"]
                != self.cdmw_state["jiggle"]["collision_inputs"]
                || state["jiggle"]["weapon_placement"]
                    != self.cdmw_state["jiggle"]["weapon_placement"]
                || state["jiggle"]["decoded"]["file"]
                    != self.cdmw_state["jiggle"]["decoded"]["file"]);
        let placement_response = document.is_none()
            && state.get("selection") == self.cdmw_state.get("selection")
            && self.accept_weapon_placement_state(&state);
        if placement_response {
            // Keep the live cloth frame and clock after persisting a reference drag.
        } else if collision_update && state["jiggle"]["collision_inputs"]["weapon"].is_string() {
            self.cancel_pending_jiggle();
        } else if self.cdmw_jiggle.preview.scene.is_some()
            || self.cdmw_jiggle.preview.pending.is_some()
        {
            self.publish_mesh_snapshot();
        }
        let hair = self
            .cdmw_bridge
            .as_ref()
            .map(|bridge| bridge.hair_from_state(&state))
            .transpose()?
            .flatten();
        // Replacement targets keep their material slots when imported layouts
        // differ from the archive layout. Reload the explicit immutable binding
        // in that case instead of letting ordinary source-identity remapping
        // discard a target's texture during Edit / Original / Output comparison.
        let replacement_rebind = document.as_ref().is_some_and(|next| {
            (state["replacement"]["active"].as_bool() == Some(true)
                || self.cdmw_state["replacement"]["active"].as_bool() == Some(true))
                && self.document.as_ref().is_some_and(|previous| {
                    previous.lods.len() != next.lods.len()
                        || previous.lods.iter().zip(&next.lods).any(|(before, after)| {
                            before.submeshes.len() != after.submeshes.len()
                                || before
                                    .submeshes
                                    .iter()
                                    .zip(&after.submeshes)
                                    .any(|(before, after)| !same_source_part(before, after))
                        })
                })
        });
        let materials = self
            .cdmw_bridge
            .as_ref()
            .map(|bridge| {
                bridge.materials_from_state(
                    &state,
                    if replacement_rebind {
                        ""
                    } else {
                        &self.cdmw_material_key
                    },
                    document.as_ref().or(self.document.as_deref()),
                )
            })
            .transpose()?
            .flatten();
        let document = document.or_else(|| {
            materials
                .as_ref()
                .and_then(|_| self.document.as_deref().cloned())
        });
        let previous_visibility = self.cdmw_visible_submeshes();
        let previous_state = std::mem::replace(&mut self.cdmw_state, state);
        let result = if let Some(document) = document {
            if let Some(materials) = materials {
                self.install_cdmw_document_with_materials(document, Some(materials))
            } else {
                self.install_cdmw_document(document)
            }
        } else {
            self.apply_cdmw_selection_state(
                previous_visibility != self.cdmw_visible_submeshes()
                    || previous_state.get("selection") != self.cdmw_state.get("selection")
                    || (self.cdmw_island_colours
                        && previous_state["mesh_islands"]["color_faces"]
                            != self.cdmw_state["mesh_islands"]["color_faces"]),
            );
            Ok(())
        };
        if result.is_err() {
            self.cdmw_state = previous_state;
        } else {
            self.refresh_cdmw_skeleton_overlay();
            self.hydrate_hair(hair);
            if self.cdmw_jiggle.show_regions {
                self.publish_mesh_snapshot();
            }
            let pending_token = self.cdmw_state["replacement"]["pending"]["token"]
                .as_str()
                .map(str::to_owned);
            if pending_token.is_some() && pending_token != self.cdmw_replacement_pending_revealed_token {
                self.cdmw_replacement_pending_revealed_token = pending_token;
                cdmw_ui::set_cdmw_sidebar_expanded(
                    &self.egui_context,
                    cdmw_ui::CDMW_INSPECTOR_SIDEBAR,
                    true,
                );
                self.egui_context.data_mut(|data| {
                    data.insert_temp(egui::Id::new("cdmw_parts_panel_open"), true);
                    data.insert_temp(egui::Id::new("cdmw_parts_panel_islands"), false);
                });
            } else if pending_token.is_none() {
                self.cdmw_replacement_pending_revealed_token = None;
            }
        }
        result
    }

    fn install_cdmw_document(&mut self, document: MeshDocument) -> Result<()> {
        self.install_cdmw_document_with_materials(document, None)
    }

    fn install_cdmw_document_with_materials(
        &mut self,
        document: MeshDocument,
        materials: Option<CdmwMaterialUpdate>,
    ) -> Result<()> {
        let path = PathBuf::from(&self.source_label);
        let camera = self.camera.clone();
        let orbit_mode = self.cdmw_orbit_mode;
        let rail_page = self.cdmw_rail_page;
        let viewport_tool = self.viewport_tool;
        let show_bones = self.show_bones;
        let active_lod_index = self.active_lod_index;
        let replacement_hidden_parts = (self.cdmw_state["replacement"]["active"].as_bool()
            == Some(true))
        .then(|| self.cdmw_hidden_parts.clone());
        let (textures, material_presentations, layers, material_revision) =
            if let Some(update) = materials {
                (
                    update
                        .textures
                        .into_iter()
                        .map(loaded_cdmw_texture)
                        .collect(),
                    update.material_presentations,
                    update.layers,
                    Some((update.key, update.reason)),
                )
            } else {
                (
                    self.document.as_ref().map_or_else(
                        || self.cdmw_texture_resources.clone(),
                        |previous_document| {
                            remap_texture_ownership(
                                &self.cdmw_texture_resources,
                                previous_document,
                                &document,
                            )
                        },
                    ),
                    self.cdmw_material_presentations.clone(),
                    self.document.as_ref().map_or_else(
                        || self.cdmw_material_layers.clone(),
                        |previous| {
                            remap_layer_ownership(&self.cdmw_material_layers, previous, &document)
                        },
                    ),
                    None,
                )
            };
        // These resources come from this session's immutable texture payloads;
        // remapping only changes their owners. Preserve GPU resources when the
        // ownership and LOD shape are unchanged and the previous upload succeeded.
        let reuse_materials = material_revision.is_none()
            && self.document.as_ref().is_some_and(|previous| {
                previous.lods.len() == document.lods.len()
                    && previous
                        .lods
                        .iter()
                        .zip(&document.lods)
                        .all(|(before, after)| {
                            before.submeshes.len() == after.submeshes.len()
                                && before
                                    .submeshes
                                    .iter()
                                    .zip(&after.submeshes)
                                    .all(|(before, after)| same_source_part(before, after))
                        })
                    && self.cdmw_uploaded_texture_count == textures.len()
                    && textures
                        .iter()
                        .zip(&self.cdmw_texture_resources)
                        .all(|(next, previous)| {
                            next.material_indices_by_lod == previous.material_indices_by_lod
                        })
            });
        let same_parts = self
            .document
            .as_ref()
            .and_then(|previous| {
                previous
                    .lods
                    .get(active_lod_index)
                    .zip(document.lods.get(active_lod_index))
            })
            .is_some_and(|(previous, next)| {
                previous.submeshes.len() == next.submeshes.len()
                    && previous
                        .submeshes
                        .iter()
                        .zip(&next.submeshes)
                        .all(|(previous, next)| same_source_part(previous, next))
            });
        let reused_graph = if same_parts && let Some(mesh) = &mut self.mesh {
            mesh.refresh_from_document_lod(&document, active_lod_index)?
        } else {
            false
        };
        let mesh = if reused_graph {
            self.mesh
                .take()
                .context("resident CDMW graph disappeared")?
        } else {
            WorkingMesh::from_document_lod(&document, active_lod_index)
                .with_context(|| format!("invalid CDMW LOD{active_lod_index} state"))?
        };
        let material_factors = material_presentations
            .iter()
            .map(|presentation| loaded_cdmw_material_factor(presentation, document.lods.len()))
            .collect::<Vec<_>>();
        self.install_loaded_mesh_with_materials(
            LoadedMesh {
                path,
                document,
                mesh,
                other_lod_meshes: Vec::new(),
                textures: textures.clone(),
                material_parameters: Vec::new(),
                material_factors,
                skeleton: None,
            },
            reuse_materials,
            active_lod_index,
        );
        self.cdmw_texture_resources = textures;
        let mut layers = layers;
        // Layer edits stay through a material reload or a part reorder (B item 6).
        self.cdmw_layer_texture_edits.reapply(&mut layers);
        self.cdmw_material_layers = layers;
        self.cdmw_material_presentations = material_presentations;
        let materials_read_again = material_revision.is_some();
        // Reinstalled materials are the saved state; any live preview is stale.
        let stale_live_preview = !self.cdmw_shader_live_preview.is_empty();
        self.cdmw_shader_live_preview.clear();
        if let Some((key, reason)) = material_revision {
            self.cdmw_material_key = key;
            self.cdmw_texture_package_reason = reason;
        }
        let mut material_warning: Option<String> = None;
        if let Some(renderer) = &mut self.renderer {
            if !reuse_materials {
                for layer in &self.cdmw_material_layers {
                    if let Err(error) = renderer.add_material_layers(layer) {
                        material_warning.get_or_insert_with(|| error.to_string());
                    }
                }
                if let Err(error) = add_cdmw_material_presentations(
                    renderer,
                    &self.cdmw_material_presentations,
                    self.document
                        .as_ref()
                        .map_or(0, |document| document.lods.len()),
                ) {
                    material_warning.get_or_insert_with(|| error.to_string());
                }
                if let Err(error) = cdmw_references::upload_materials(
                    renderer,
                    &self.cdmw_reference_pieces,
                    self.document.as_deref(),
                ) {
                    material_warning.get_or_insert_with(|| error.to_string());
                }
            }
            if let Err(error) = renderer.set_material_lod(active_lod_index) {
                material_warning.get_or_insert_with(|| error.to_string());
            }
            if !reuse_materials {
                self.cdmw_layer_texture_edits
                    .reapply_direct(renderer, &self.cdmw_texture_sources);
            }
            apply_pending_cdmw_texture_updates(
                renderer,
                &self.cdmw_texture_sources,
                &mut self.cdmw_material_layers,
                &mut self.cdmw_layer_texture_edits,
                &mut self.cdmw_pending_texture_updates,
                self.cdmw_bridge.as_ref(),
            );
        }
        if let Some(warning) = &material_warning {
            self.cdmw_texture_upload_failed = true;
            self.cdmw_configured_materials_sig = None;
            self.status = format!("Material upload warning: {warning}");
        }
        if materials_read_again {
            // A part reorder keeps CDMW's part numbers; new materials can change what shows.
            self.publish_cdmw_live_textures();
        }
        if stale_live_preview && reuse_materials {
            // Retained renderer materials still hold the previewed numbers.
            self.refresh_cdmw_material_factors();
        }
        self.camera = camera;
        if let Some(mesh) = &self.mesh {
            // Keep navigation, but the replacement can be much larger or farther
            // from the retained target than the original game asset.
            self.camera.retain_full_mesh_clip_extent(mesh);
        }
        self.cdmw_orbit_mode = orbit_mode;
        self.cdmw_rail_page = rail_page;
        self.viewport_tool = viewport_tool;
        self.show_bones = show_bones;
        if let Some(hidden_parts) = replacement_hidden_parts {
            self.cdmw_hidden_parts = hidden_parts;
        }
        self.apply_cdmw_selection_state(true);
        self.sync_pbr_paint_mesh_geometry();
        if !reuse_materials && self.cdmw_pbr_paint.session.is_some() {
            self.rebuild_pbr_paint_renderer_slots_and_sync();
        }
        self.refresh_cdmw_tattoos(!reuse_materials);
        Ok(())
    }

    fn apply_cdmw_selection_state(&mut self, force_snapshot: bool) {
        self.sync_island_visibility();
        let visible_submeshes = self.cdmw_visible_submeshes();
        let Some(mesh) = &mut self.mesh else {
            return;
        };
        let selection_value = self
            .cdmw_state
            .get("selection")
            .cloned()
            .unwrap_or(Value::Null);
        if selection_value.is_null() {
            return;
        }
        let vertices = index_map(&selection_value, "vertices_by_submesh");
        let faces = index_map(&selection_value, "faces_by_submesh");
        let edges = edge_map(&selection_value, "edges_by_submesh");
        let mut selection = Selection::default();
        for (handle, vertex) in mesh.vertices() {
            if let Provenance::Source { submesh, element } = vertex.provenance
                && vertices
                    .get(&submesh)
                    .is_some_and(|values| values.contains(&element))
            {
                selection.vertices.insert(handle);
            }
        }
        for (handle, face) in mesh.faces() {
            if let Provenance::Source { element, .. } = face.provenance
                && faces
                    .get(&face.submesh)
                    .is_some_and(|values| values.contains(&element))
            {
                selection.faces.insert(handle);
            }
        }
        for (handle, edge) in mesh.edges() {
            let endpoints = edge.vertices.map(|vertex_handle| {
                mesh.vertex(vertex_handle)
                    .and_then(|vertex| match vertex.provenance {
                        Provenance::Source { submesh, element } => Some((submesh, element)),
                        Provenance::Generated { .. } => None,
                    })
            });
            if let [Some(first), Some(second)] = endpoints
                && first.0 == second.0
                && edges.get(&first.0).is_some_and(|values| {
                    values.contains(&(first.1.min(second.1), first.1.max(second.1)))
                })
            {
                selection.edges.insert(handle);
            }
        }
        selection.submeshes.extend(
            selection_value
                .get("source_indices")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(Value::as_u64)
                .filter_map(|value| u32::try_from(value).ok()),
        );
        if let Some(visible_submeshes) = &visible_submeshes {
            let visible = mesh.element_handles_for_submeshes(visible_submeshes);
            selection
                .vertices
                .retain(|handle| visible.vertices.contains(handle));
            selection
                .edges
                .retain(|handle| visible.edges.contains(handle));
            selection
                .faces
                .retain(|handle| visible.faces.contains(handle));
            selection
                .submeshes
                .retain(|submesh| visible_submeshes.contains(submesh));
        }
        let selection_changed = mesh.selection != selection;
        if selection_changed {
            let _ = mesh.set_selection(selection);
        }
        if selection_changed || force_snapshot {
            self.publish_mesh_snapshot();
        }
    }

    fn poll_loader(&mut self) -> bool {
        let events = self.loader.try_events().collect::<Vec<_>>();
        let mut changed = false;
        for event in events {
            match event {
                LoadEvent::Lod {
                    generation,
                    lod_index,
                    result,
                } => {
                    changed |= self.accept_prepared_lod(generation, lod_index, *result);
                }
                LoadEvent::Jiggle { generation, result } => {
                    self.accept_prepared_jiggle(generation, *result);
                    changed = true;
                }
                LoadEvent::Progress {
                    generation,
                    progress,
                } if generation == self.current_generation => {
                    self.status = format!(
                        "Archive {}/{} · {} entries · {}",
                        progress.indexes_complete,
                        progress.indexes_total,
                        progress.entries_loaded,
                        progress.label
                    );
                    changed = true;
                }
                LoadEvent::Mesh { generation, result } if generation == self.current_generation => {
                    match *result {
                        Ok(loaded) => self.install_loaded_mesh(loaded),
                        Err(message) => self.status = format!("Mesh load failed: {message}"),
                    }
                    changed = true;
                }
                LoadEvent::Archive { generation, result }
                    if generation == self.current_generation =>
                {
                    match result {
                        Ok(archive) => {
                            self.status = format!(
                                "Opened {} read-only indexes with {} entries",
                                archive.indexes.len(),
                                archive.entries.len()
                            );
                            self.archive_total_matches = archive.entries.len();
                            self.archive_matches.clear();
                            self.selected_archive_entry = None;
                            self.archive = Some(archive.clone());
                            match self
                                .loader
                                .query_archive(archive, self.archive_query.clone())
                            {
                                Ok(generation) => self.current_generation = generation,
                                Err(error) => self.status = error.to_string(),
                            }
                        }
                        Err(message) => self.status = format!("Archive open failed: {message}"),
                    }
                    changed = true;
                }
                LoadEvent::Query {
                    generation,
                    indices,
                    total_matches,
                } if generation == self.current_generation => {
                    self.archive_matches = indices;
                    self.archive_total_matches = total_matches;
                    self.status = format!(
                        "{} archive matches{}",
                        total_matches,
                        if total_matches > self.archive_matches.len() {
                            " (first 20,000 indexed for display)"
                        } else {
                            ""
                        }
                    );
                    changed = true;
                }
                LoadEvent::Export { generation, result }
                    if generation == self.current_generation =>
                {
                    self.status = match result {
                        Ok(path) => format!(
                            "Neutral OBJ/MTL export published after reparse: {}",
                            path.display()
                        ),
                        Err(message) => format!("Neutral export failed: {message}"),
                    };
                    changed = true;
                }
                _ => {}
            }
        }
        if changed && let Some(window) = &self.window {
            let _locale = crate::localization::enter(&self.egui_context);
            window.set_title(&format!(
                "{} — {}",
                crate::localization::tr("CDMW Mesh Editor"),
                crate::localization::tr(&self.status)
            ));
        }
        changed
    }

    fn install_loaded_mesh(&mut self, loaded: LoadedMesh) {
        self.install_loaded_mesh_with_materials(loaded, false, 0);
    }

    fn install_loaded_mesh_with_materials(
        &mut self,
        loaded: LoadedMesh,
        reuse_materials: bool,
        initial_lod_index: usize,
    ) {
        self.cancel_pending_lod();
        self.lod_document_generation = self.lod_document_generation.saturating_add(1);
        let LoadedMesh {
            path,
            document,
            mesh,
            other_lod_meshes,
            textures,
            material_parameters,
            material_factors,
            skeleton,
        } = loaded;
        self.cdmw_hidden_parts = if self.cdmw_mode() {
            self.remap_cdmw_hidden_parts(&document)
        } else {
            HashSet::new()
        };
        let editable_lod_count = document.lods.len();
        let texture_resource_count = textures.len();
        let renderer_available = self.renderer.is_some();
        let cdmw_mode = self.cdmw_mode();
        let preserve_deformation_reference = cdmw_mode
            && self
                .deformation_reference
                .as_ref()
                .is_some_and(|reference| reference.matches_loaded_mesh(&mesh));
        if !preserve_deformation_reference {
            self.deformation_reference = Some(PersistentDeformationReference::new(mesh.clone()));
        }
        debug_assert!(initial_lod_index < editable_lod_count);
        let per_lod_history_budget = HISTORY_BUDGET_BYTES / editable_lod_count.max(1);

        self.source_label = path.to_string_lossy().replace('\\', "/");
        self.status = format!(
            "Loaded {} vertices and {} faces with {}",
            mesh.vertices().count(),
            mesh.faces().count(),
            document.parser
        );
        if let Some(rectangle) = self.viewport_rect {
            self.camera.frame_all_in_viewport(&mesh, rectangle);
        } else {
            self.camera.frame_all(&mesh);
        }
        self.projection = None;
        self.selection_gesture = None;
        self.edit_gesture = None;
        self.pointer_events.clear();
        self.raw_primary_captured = false;
        self.raw_orbit_captured = false;
        self.raw_pan_captured = false;
        self.show_bones = false;
        let skeleton_lines = skeleton
            .as_ref()
            .map(|loaded| loaded.document.line_vertices())
            .unwrap_or_default();
        self.skeleton_overlay_lines.clone_from(&skeleton_lines);
        let skeleton_entry = skeleton.as_ref().map(|loaded| {
            let mut provenance = format!("Resolved via {:?}", loaded.resolution_method);
            if let Some(compression) = loaded.archive_compression {
                provenance.push_str(&format!(" · Archive decode {compression:?}"));
            }
            let bones = loaded
                .document
                .bones
                .iter()
                .map(|bone| {
                    let name = if bone.name.trim().is_empty() {
                        format!("hash {:08X}", bone.name_hash)
                    } else {
                        format!("{} · hash {:08X}", bone.name, bone.name_hash)
                    };
                    let parent = bone.parent_index.map_or_else(
                        || "root".to_owned(),
                        |index| {
                            loaded.document.bones.get(index as usize).map_or_else(
                                || format!("parent #{index}"),
                                |parent| format!("parent #{index} {}", parent.name),
                            )
                        },
                    );
                    let position = bone.bind_position();
                    format!(
                        "#{} {name} · {parent} · bind {:.4}, {:.4}, {:.4}",
                        bone.index, position[0], position[1], position[2]
                    )
                })
                .collect();
            SkeletonInspectorEntry {
                label: loaded.label.clone(),
                parser: loaded.document.parser.clone(),
                provenance,
                bone_count: loaded.document.bones.len(),
                root_count: loaded.document.root_indices.len(),
                maximum_depth: loaded.document.maximum_depth,
                segment_count: skeleton_lines.len() / 2,
                tail_byte_count: loaded.document.tail_byte_count,
                bones,
            }
        });
        let texture_entries = textures
            .iter()
            .map(|texture| {
                let mut parts = vec![
                    format!("Role {:?}", texture.role),
                    format!("Reference {}", texture.requested_reference),
                    format!("Resolved via {:?}", texture.resolution_method),
                ];
                if let Some(parameter) = &texture.parameter_name {
                    parts.push(format!("Parameter {parameter}"));
                }
                if let Some(sidecar) = &texture.sidecar_label {
                    parts.push(format!("Sidecar {sidecar}"));
                }
                if let Some(compression) = texture.archive_compression {
                    let label = match compression {
                        cdmw_archive::CompressionOutcome::Stored => "Stored",
                        cdmw_archive::CompressionOutcome::PartialRaw => "Partial raw",
                        cdmw_archive::CompressionOutcome::PartialDds => "Partial DDS",
                        cdmw_archive::CompressionOutcome::SparseDds => "Sparse DDS",
                        cdmw_archive::CompressionOutcome::Lz4 => "LZ4",
                    };
                    parts.push(format!("Archive decode {label}"));
                }
                let ownership = format_material_ownership(&texture.material_indices_by_lod);
                TextureInspectorEntry {
                    label: texture.label.clone(),
                    metadata: texture.metadata.clone(),
                    provenance: parts.join(" · "),
                    ownership,
                }
            })
            .collect::<Vec<_>>();
        let material_parameter_entries = material_parameters
            .iter()
            .map(|loaded| {
                let parameter = &loaded.parameter;
                let owner = if !parameter.submesh_name.trim().is_empty() {
                    format!("Submesh {}", parameter.submesh_name)
                } else if !parameter.material_name.trim().is_empty() {
                    format!("Material {}", parameter.material_name)
                } else {
                    "Unnamed owner".to_owned()
                };
                let preview = loaded.preview_semantic.map_or_else(
                    || "Preserved; not sampled by the current material approximation".to_owned(),
                    |semantic| {
                        if semantic.starts_with("Emissive") {
                            format!(
                                "{semantic} candidate; sampled only for non-conflicting ownership with a bound emissive texture"
                            )
                        } else {
                            format!(
                                "{semantic} candidate; sampled only for non-conflicting material ownership"
                            )
                        }
                    },
                );
                MaterialParameterInspectorEntry {
                    label: format!(
                        "{} · {:?}",
                        parameter.parameter_name, parameter.kind
                    ),
                    value: parameter
                        .raw_value
                        .clone()
                        .unwrap_or_else(|| "(no explicit value)".to_owned()),
                    provenance: format!(
                        "{owner} · Wrapper {} · Confidence {:?} · Sidecar {}",
                        parameter.wrapper_type, parameter.confidence, loaded.sidecar_label
                    ),
                    ownership: format_material_ownership(&loaded.material_indices_by_lod),
                    preview,
                }
            })
            .collect::<Vec<_>>();
        let material_factor_entries = material_factors
            .iter()
            .map(|factors| {
                let mut parts = Vec::new();
                if let Some(color) = factors.emissive_color {
                    parts.push(format!(
                        "emissive color {:.3}, {:.3}, {:.3}",
                        color[0], color[1], color[2]
                    ));
                }
                if let Some(value) = factors.emissive_intensity {
                    parts.push(format!("emissive intensity {value:.3}"));
                }
                if let Some(value) = factors.roughness {
                    parts.push(format!("roughness {value:.3}"));
                }
                if let Some(value) = factors.metalness {
                    parts.push(format!("metalness {value:.3}"));
                }
                if let Some(value) = factors.specular {
                    parts.push(format!("specular {value:.3}"));
                }
                if let Some(value) = factors.height_scale {
                    parts.push(format!("height scale {value:.3}"));
                }
                if let Some(value) = factors.alpha_cutoff {
                    let mode = if value > 0.0 { "enabled" } else { "disabled" };
                    parts.push(format!("alpha cutout {mode} · cutoff {value:.3}"));
                }
                if factors.hair_anisotropy == Some(true) {
                    parts.push("hair Flow family qualified".to_owned());
                }
                if let Some(channel) = factors.layer_mask_channel {
                    let label = match channel {
                        0 => "R",
                        1 => "G",
                        2 => "B",
                        3 => "A",
                        _ => "invalid",
                    };
                    parts.push(format!("layer mask channel {label}"));
                }
                MaterialFactorInspectorEntry {
                    summary: parts.join(" · "),
                    provenance: format!(
                        "Sidecar preview factors · {} · non-conflicting material ownership; emissive fields require a bound emissive texture, hair anisotropy requires both Flow and a proven hair/fur family, and the layer-mask selector affects only a bound Layer Mask diagnostic",
                        factors.sidecar_label
                    ),
                    ownership: format_material_ownership(&factors.material_indices_by_lod),
                }
            })
            .collect::<Vec<_>>();
        let mut texture_upload_count = if reuse_materials {
            self.cdmw_uploaded_texture_count
        } else {
            0
        };
        let mut material_factor_count = 0_usize;
        let mut bound_material_count = 0_usize;
        let mut gpu_errors = Vec::new();
        let is_cdmw_mode = self.cdmw_mode();
        let identity_colours_active = self.cdmw_identity_colours_active();
        if let Some(renderer) = &mut self.renderer {
            if !reuse_materials {
                self.cdmw_configured_materials_sig = None;
                renderer.reset_texture();
                self.cdmw_texture_sources.clear();
                #[cfg(test)]
                {
                    self.material_reload_count += 1;
                }
            }
            renderer.set_view_mode(self.view_mode);
            if let Some(rectangle) = self.viewport_rect {
                renderer.set_camera(self.camera.view_projection(rectangle));
            }
            for texture in textures.iter().filter(|_| !reuse_materials) {
                match renderer.add_verified_dds_texture(
                    &texture.bytes,
                    texture.role,
                    &texture.material_indices_by_lod,
                    &texture.metadata.source_sha256,
                ) {
                    Ok(()) => {
                        texture_upload_count = texture_upload_count.saturating_add(1);
                        self.cdmw_texture_sources
                            .push(texture.metadata.source_sha256.to_ascii_lowercase());
                    }
                    Err(error) => gpu_errors.push(error.to_string()),
                }
            }
            for factors in material_factors.iter().filter(|_| !reuse_materials) {
                match renderer.add_material_factors(
                    MaterialPreviewFactors {
                        emissive_color: factors.emissive_color,
                        emissive_intensity: factors.emissive_intensity,
                        emission_animation: factors.emission_animation,
                        emission_reveal: factors.emission_reveal,
                        shader_controls: factors.shader_controls,
                        roughness: factors.roughness,
                        metalness: factors.metalness,
                        specular: factors.specular,
                        height_scale: factors.height_scale,
                        texture_tint: factors.texture_tint,
                        base_tint_strength: factors.base_tint_strength,
                        glow_surface_color: factors.glow_surface_color,
                        alpha_cutoff: factors.alpha_cutoff,
                        alpha_blend: factors.alpha_blend,
                        opacity: factors.opacity,
                        translucency: factors.translucency,
                        translucency_surface: factors.translucency_surface,
                        gltf_metallic_roughness: factors.gltf_metallic_roughness,
                        hair_anisotropy: factors.hair_anisotropy,
                        layer_mask_channel: factors.layer_mask_channel,
                        skin_detail_scale: factors.skin_detail_scale,
                        skin_detail_opacity: factors.skin_detail_opacity,
                        ..MaterialPreviewFactors::default()
                    },
                    &factors.material_indices_by_lod,
                ) {
                    Ok(()) => material_factor_count = material_factor_count.saturating_add(1),
                    Err(error) => gpu_errors.push(error.to_string()),
                }
            }
            match renderer.set_material_lod(initial_lod_index) {
                Ok(count) => bound_material_count = count,
                Err(error) => gpu_errors.push(error.to_string()),
            }
            self.cdmw_layer_texture_edits
                .reapply_direct(renderer, &self.cdmw_texture_sources);
            if !is_cdmw_mode {
                // Texture edits that came before the textures were loaded (step 8).
                apply_pending_cdmw_texture_updates(
                    renderer,
                    &self.cdmw_texture_sources,
                    &mut self.cdmw_material_layers,
                    &mut self.cdmw_layer_texture_edits,
                    &mut self.cdmw_pending_texture_updates,
                    self.cdmw_bridge.as_ref(),
                );
            }
            let snapshot = mesh.draw_snapshot();
            let part_colours = identity_colours_active.then(|| {
                cdmw_islands::identity_colour_snapshot(
                    &mesh,
                    None,
                    &snapshot,
                    self.cdmw_island_colours
                        .then_some(&self.cdmw_state["mesh_islands"]["color_faces"]),
                )
            });
            let deformation_reference = if part_colours.is_none() {
                deformation_reference_for_snapshot(
                    self.deformation_heatmap_enabled,
                    self.deformation_reference.as_mut(),
                    None,
                    &snapshot,
                )
            } else {
                None
            };
            if let Err(error) = if let Some(colours) = &part_colours {
                renderer.set_snapshot_with_vertex_colours(&snapshot, colours)
            } else {
                renderer.set_snapshot_with_deformation(&snapshot, deformation_reference)
            } {
                gpu_errors.push(format!("mesh upload failed: {error}"));
            }
            if let Err(error) = renderer.set_skeleton_lines(&skeleton_lines) {
                gpu_errors.push(format!("skeleton overlay upload failed: {error}"));
            }
        }
        if !reuse_materials {
            self.cdmw_pbr_paint.reset();
            if let Some(renderer) = &mut self.renderer {
                let _ = renderer.clear_material_layers_bypass();
            }
            if !self.cdmw_mode() {
                self.cdmw_texture_resources = textures;
            }
        }
        if self.cdmw_mode() && renderer_available {
            self.record_cdmw_texture_uploads(
                texture_resource_count,
                texture_upload_count,
                bound_material_count,
                gpu_errors.first().map(String::as_str),
            );
        }
        if texture_upload_count > 0 {
            self.status.push_str(&format!(
                " · {texture_upload_count} material texture(s) uploaded for {bound_material_count} LOD{initial_lod_index} material range(s)"
            ));
        }
        if material_factor_count > 0 {
            self.status.push_str(&format!(
                " · {material_factor_count} material preview factor set(s) prepared"
            ));
        }
        if let Some(entry) = &skeleton_entry {
            self.status.push_str(&format!(
                " · {} PAB bone(s) resolved for hierarchy context",
                entry.bone_count
            ));
        }
        if let Some(error) = gpu_errors.first() {
            self.status.push_str(&format!(
                " · GPU warning: {error}{}",
                if gpu_errors.len() > 1 {
                    format!(" (+{} more)", gpu_errors.len() - 1)
                } else {
                    String::new()
                }
            ));
        }
        self.history = History::new(per_lod_history_budget);
        self.operator = OperatorController::default();
        self.last_selection_ms = None;
        self.last_edit_ms = None;
        self.last_selection_stats = None;
        self.selection_latency_ms.clear();
        self.edit_latency_ms.clear();
        self.active_lod_index = initial_lod_index;
        self.lod_sessions = (0..editable_lod_count).map(|_| None).collect();
        // Standalone archive loads can supply prepared LOD1 onward. Authoring
        // starts with the selected LOD and builds other graphs only on demand.
        for (offset, mesh) in other_lod_meshes.into_iter().enumerate() {
            let lod_index = offset + 1;
            if lod_index != initial_lod_index
                && let Some(slot) = self.lod_sessions.get_mut(lod_index)
            {
                *slot = Some(LodSession {
                    mesh,
                    history: History::new(per_lod_history_budget),
                });
            }
        }
        self.document = Some(Arc::new(document));
        self.mesh = Some(mesh);
        self.texture_entries = texture_entries;
        self.material_parameter_entries = material_parameter_entries;
        self.material_factor_entries = material_factor_entries;
        self.skeleton_entry = skeleton_entry;
        if self.cdmw_jiggle.show_regions {
            self.publish_mesh_snapshot();
        }
    }

    fn draw_ui(&mut self, root_ui: &mut egui::Ui) -> Vec<UiAction> {
        let _language = crate::localization::enter(&self.egui_context);
        self.popup_open_at_frame_start = egui::Popup::is_any_open(&self.egui_context);
        self.shortcuts_live = false;
        if self.cdmw_mode() {
            return self.draw_cdmw_ui(root_ui);
        }
        self.cdmw_hovered_part = None;
        let mut actions = Vec::new();
        egui::Panel::top("notice").show(root_ui, |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.label(RichText::new(crate::localization::tr("CDMW Mesh Editor")).strong());
                ui.separator();
                ui.label(crate::localization::tr("Unofficial local diagnostic tool. Source game files are opened read-only; edits affect only the in-memory working copy."));
            });
        });
        egui::Panel::bottom("status").show(root_ui, |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.label(RichText::new(crate::localization::tr("Status")).strong());
                ui.label(crate::localization::tr(&self.status));
            });
        });
        egui::Panel::left("archive_assets")
            .default_size(310.0)
            .resizable(true)
            .show(root_ui, |ui| {
                ui.heading(crate::localization::tr("Archive / Assets"));
                ui.horizontal(|ui| {
                    if ui
                        .button(crate::localization::tr("Open Archive Root…"))
                        .clicked()
                    {
                        actions.push(UiAction::OpenArchive);
                    }
                    if ui.button(crate::localization::tr("Open Mesh…")).clicked() {
                        actions.push(UiAction::OpenMesh);
                    }
                });
                ui.add_space(6.0);
                let search = ui.add(
                    egui::TextEdit::singleline(&mut self.archive_query).hint_text(
                        crate::localization::tr("Search virtual path, name, extension"),
                    ),
                );
                if ui.button(crate::localization::tr("Search")).clicked()
                    || (search.lost_focus()
                        && ui.input(|input| input.key_pressed(egui::Key::Enter)))
                {
                    actions.push(UiAction::QueryArchive);
                }
                ui.label(crate::localization::tr(format!(
                    "{} matches · {} shown",
                    self.archive_total_matches,
                    self.archive_matches.len()
                )));
                ui.separator();
                if let Some(archive) = &self.archive {
                    for warning in archive.warnings.iter().take(3) {
                        ui.colored_label(Color32::YELLOW, crate::localization::tr(warning));
                    }
                    let row_height = ui.text_style_height(&egui::TextStyle::Body) + 5.0;
                    egui::ScrollArea::vertical().show_rows(
                        ui,
                        row_height,
                        self.archive_matches.len(),
                        |ui, range| {
                            for row in range {
                                let Some(entry_index) = self.archive_matches.get(row).copied()
                                else {
                                    continue;
                                };
                                let Some(entry) = archive.entries.get(entry_index) else {
                                    continue;
                                };
                                let selected = self.selected_archive_entry == Some(entry_index);
                                if ui
                                    .selectable_label(selected, &entry.entry.virtual_path)
                                    .clicked()
                                {
                                    self.selected_archive_entry = Some(entry_index);
                                }
                            }
                        },
                    );
                } else {
                    ui.label(
                        RichText::new(crate::localization::tr("No archive root opened")).italics(),
                    );
                }
            });
        egui::Panel::right("inspector")
            .default_size(330.0)
            .resizable(true)
            .show(root_ui, |ui| {
                ui.heading(crate::localization::tr("Inspector"));
                egui::ScrollArea::vertical().show(ui, |ui| {
                ui.label(RichText::new(crate::localization::tr(&self.source_label)).strong());
                if let Some(document) = &self.document {
                    let active_lod = document.lods.get(self.active_lod_index);
                    let vertices = self.mesh.as_ref().map_or(0, |mesh| mesh.vertices().count());
                    let faces = self.mesh.as_ref().map_or(0, |mesh| mesh.faces().count());
                    ui.label(crate::localization::tr(format!("Format: {:?}", document.format)));
                    ui.label(crate::localization::tr(format!(
                        "LODs: {} editable / {} declared",
                        document.lods.len(),
                        document.lod_count_reported
                    )));
                    let mut requested_lod = self.active_lod_index;
                    crate::localization::combo("Editable LOD")
                        .selected_text(crate::localization::tr(active_lod.map_or_else(
                            || "No LOD".to_owned(),
                            |lod| format!("LOD {}", lod.level),
                        )))
                        .show_ui(ui, |ui| {
                            for (index, lod) in document.lods.iter().enumerate() {
                                let lod_mesh = if index == self.active_lod_index {
                                    self.mesh.as_ref()
                                } else {
                                    self.lod_sessions
                                        .get(index)
                                        .and_then(Option::as_ref)
                                        .map(|session| &session.mesh)
                                };
                                let lod_vertices = lod_mesh.map_or_else(
                                    || lod.submeshes.iter().map(|part| part.positions.len()).sum(),
                                    |mesh| mesh.vertices().count(),
                                );
                                let lod_faces = lod_mesh.map_or_else(
                                    || lod.submeshes.iter().map(|part| part.indices.len() / 3).sum(),
                                    |mesh| mesh.faces().count(),
                                );
                                ui.selectable_value(
                                    &mut requested_lod,
                                    index,
                                    crate::localization::tr(format!(
                                        "LOD {} · {lod_vertices} vertices · {lod_faces} faces",
                                        lod.level
                                    )),
                                );
                            }
                        });
                    if requested_lod != self.active_lod_index {
                        actions.push(UiAction::SwitchLod(requested_lod));
                    }
                    ui.label(crate::localization::tr(format!("Active vertices: {vertices}")));
                    ui.label(crate::localization::tr(format!("Active faces: {faces}")));
                    ui.label(crate::localization::tr(format!("Parser: {}", document.parser)));
                    ui.label(crate::localization::tr("Renderer: approximate material preview (not Crimson Desert shader parity)"));
                    for warning in &document.warnings {
                        ui.colored_label(Color32::YELLOW, crate::localization::tr(warning));
                    }
                    if let Some(skeleton) = &self.skeleton_entry {
                        ui.separator();
                        ui.label(RichText::new(crate::localization::tr("Resolved skeleton context")).strong());
                        ui.label(crate::localization::tr(&skeleton.label));
                        ui.label(crate::localization::tr(format!(
                            "{} bones · {} roots · depth {} · {} overlay segments",
                            skeleton.bone_count,
                            skeleton.root_count,
                            skeleton.maximum_depth,
                            skeleton.segment_count
                        )));
                        ui.label(crate::localization::tr(format!(
                            "Parser {} · {} trailing bytes",
                            skeleton.parser, skeleton.tail_byte_count
                        )));
                        ui.label(crate::localization::tr(&skeleton.provenance));
                        ui.label(crate::localization::tr("Read-only hierarchy context; PAC palette/skin binding is still unresolved"));
                        crate::localization::collapsing(format!(
                            "Bone hierarchy ({})",
                            skeleton.bones.len()
                        ))
                        .default_open(false)
                        .show(ui, |ui| {
                            for bone in &skeleton.bones {
                                ui.label(crate::localization::tr(bone));
                            }
                        });
                    }
                    if !self.texture_entries.is_empty() {
                        ui.separator();
                        ui.label(RichText::new(crate::localization::tr("Resolved material textures")).strong());
                        for (index, texture) in self.texture_entries.iter().enumerate() {
                            if index > 0 {
                                ui.add_space(4.0);
                            }
                            ui.label(crate::localization::tr(&texture.label));
                            ui.label(crate::localization::tr(format!(
                                "{} × {} · {:?} · {:?} · {} mip(s)",
                                texture.metadata.width,
                                texture.metadata.height,
                                texture.metadata.format,
                                texture.metadata.color_space,
                                texture.metadata.mip_count
                            )));
                            ui.label(crate::localization::tr(&texture.provenance));
                            ui.label(crate::localization::tr(format!("Material ranges {}", texture.ownership)));
                        }
                    }
                    if !self.material_factor_entries.is_empty() {
                        ui.separator();
                        ui.label(RichText::new(crate::localization::tr("Prepared material factors")).strong());
                        for entry in &self.material_factor_entries {
                            ui.label(crate::localization::tr(&entry.summary));
                            ui.label(crate::localization::tr(&entry.provenance));
                            ui.label(crate::localization::tr(format!("Material ranges {}", entry.ownership)));
                        }
                    }
                    if !self.material_parameter_entries.is_empty() {
                        ui.separator();
                        crate::localization::collapsing(format!(
                            "Preserved material parameters ({})",
                            self.material_parameter_entries.len()
                        ))
                        .default_open(false)
                        .show(ui, |ui| {
                            for entry in &self.material_parameter_entries {
                                ui.label(crate::localization::tr(&entry.label));
                                ui.label(crate::localization::tr(format!("Value {}", entry.value)));
                                ui.label(crate::localization::tr(&entry.provenance));
                                ui.label(crate::localization::tr(format!("Material ranges {}", entry.ownership)));
                                ui.label(crate::localization::tr(&entry.preview));
                                ui.add_space(4.0);
                            }
                        });
                    }
                }
                if let Some(index) = self.selected_archive_entry
                    && let Some(entry) = self
                        .archive
                        .as_ref()
                        .and_then(|archive| archive.entries.get(index))
                {
                    ui.separator();
                    ui.label(RichText::new(crate::localization::tr("Archive entry")).strong());
                    ui.label(&entry.entry.virtual_path);
                    ui.label(crate::localization::tr(format!("Stored: {} bytes", entry.entry.stored_size)));
                    ui.label(crate::localization::tr(format!("Original: {} bytes", entry.entry.original_size)));
                    ui.label(crate::localization::tr(format!("Compression: {}", entry.entry.compression_type())));
                    ui.label(crate::localization::tr(format!("Encryption: {}", entry.entry.encryption_type())));
                    let is_mesh = matches!(
                        entry.entry.extension().to_ascii_lowercase().as_str(),
                        ".pac" | ".pam" | ".pamlod"
                    );
                    if ui
                        .add_enabled(is_mesh, egui::Button::new(crate::localization::tr("Load in viewport")))
                        .on_disabled_hover_text(
                            crate::localization::tr("Only PAC, PAM, and PAMLOD entries can open in this viewport"),
                        )
                        .clicked()
                    {
                        actions.push(UiAction::LoadSelectedArchiveEntry);
                    }
                }
                ui.separator();
                egui::CollapsingHeader::new(crate::localization::tr("3D PBR Paint (experimental)"))
                    .default_open(false)
                    .show(ui, |ui| {
                        self.draw_cdmw_pbr_paint_section(ui);
                    });
                ui.separator();
                ui.label(RichText::new(crate::localization::tr("Viewport")).strong());
                crate::localization::combo("Preview mode")
                    .height(360.0)
                    .selected_text(crate::localization::tr(self.view_mode.label()))
                    .show_ui(ui, |ui| {
                        for mode in [
                            ViewMode::TexturedSolid,
                            ViewMode::GameOutdoor,
                            ViewMode::BaseColor,
                            ViewMode::NormalMap,
                            ViewMode::UvChecker,
                            ViewMode::BaseAlpha,
                            ViewMode::PartId,
                            ViewMode::MaterialResponse,
                            ViewMode::LayerMask,
                            ViewMode::Solid,
                            ViewMode::SolidWire,
                            ViewMode::Wireframe,
                            ViewMode::Vertices,
                            ViewMode::WireVertices,
                            ViewMode::XRay,
                        ] {
                            ui.selectable_value(&mut self.view_mode, mode, crate::localization::tr(mode.label()));
                        }
                    });
                egui::ComboBox::from_id_salt("lighting_preset")
                    .width(ui.available_width())
                    .selected_text(crate::localization::tr(self.lighting_preset.label()))
                    .show_ui(ui, |ui| {
                        for preset in cdmw_render_wgpu::LightingPreset::MENU {
                            ui.selectable_value(&mut self.lighting_preset, preset, crate::localization::tr(preset.label()));
                        }
                    });
                ui.horizontal_wrapped(|ui| {
                    ui.checkbox(&mut self.show_normals, crate::localization::tr("Normals"));
                    ui.checkbox(&mut self.show_bounds, crate::localization::tr("Bounds"));
                    ui.checkbox(&mut self.lighting_depth.shadows, crate::localization::tr("Shadows"));
                    ui.checkbox(&mut self.lighting_depth.ambient_occlusion, crate::localization::tr("Ambient occlusion"));
                    let bones_available = self
                        .skeleton_entry
                        .as_ref()
                        .is_some_and(|skeleton| skeleton.segment_count > 0);
                    ui.add_enabled(
                        bones_available,
                        egui::Checkbox::new(&mut self.show_bones, crate::localization::tr("Bones")),
                    )
                    .on_disabled_hover_text(crate::localization::tr(if self.skeleton_entry.is_some() {
                        "The decoded skeleton has no parent-child segments to draw"
                    } else {
                        "Bones requires an exact or unambiguous proven-family PAB companion"
                    }));
                });
                ui.horizontal_wrapped(|ui| {
                    if ui.button(crate::localization::tr("Frame All")).clicked() {
                        actions.push(UiAction::FrameAll);
                    }
                    if ui.button(crate::localization::tr("Frame Selected")).clicked() {
                        actions.push(UiAction::FrameSelected);
                    }
                });
                ui.horizontal_wrapped(|ui| {
                    for (label, view) in [
                        ("Front", StandardView::Front),
                        ("Back", StandardView::Back),
                        ("Left", StandardView::Left),
                        ("Right", StandardView::Right),
                        ("Top", StandardView::Top),
                        ("Bottom", StandardView::Bottom),
                    ] {
                        if ui.small_button(crate::localization::tr(label)).clicked() {
                            actions.push(UiAction::StandardView(view));
                        }
                    }
                });
                ui.label(crate::localization::tr("RMB orbit · MMB pan · wheel zoom · F frame selected/all"));
                ui.separator();
                ui.label(RichText::new(crate::localization::tr("Selection")).strong());
                let has_mesh = self.mesh.is_some();
                ui.horizontal(|ui| {
                    ui.selectable_value(
                        &mut self.selection_domain,
                        SelectionDomain::Vertex,
                        crate::localization::tr("Vertex"),
                    );
                    ui.selectable_value(&mut self.selection_domain, SelectionDomain::Edge, crate::localization::tr("Edge"));
                    ui.selectable_value(&mut self.selection_domain, SelectionDomain::Face, crate::localization::tr("Face"));
                });
                crate::localization::combo("Click operation")
                    .selected_text(crate::localization::tr(format!("{:?}", self.selection_operation)))
                    .show_ui(ui, |ui| {
                        for operation in [
                            SelectionOperation::Replace,
                            SelectionOperation::Add,
                            SelectionOperation::Subtract,
                            SelectionOperation::Toggle,
                        ] {
                            ui.selectable_value(
                                &mut self.selection_operation,
                                operation,
                                crate::localization::tr(format!("{operation:?}")),
                            );
                        }
                    });
                ui.horizontal_wrapped(|ui| {
                    for tool in [
                        SelectionTool::Click,
                        SelectionTool::Brush,
                        SelectionTool::Rectangle,
                        SelectionTool::Lasso,
                    ] {
                        let selected = self.viewport_tool == ViewportTool::Select
                            && self.selection_tool == tool;
                        if ui.selectable_label(selected, crate::localization::tr(tool.label())).clicked() {
                            self.viewport_tool = ViewportTool::Select;
                            self.selection_tool = tool;
                        }
                    }
                });
                ui.horizontal(|ui| {
                    ui.label(crate::localization::tr("Depth mode"));
                    ui.selectable_value(&mut self.selection_visible_only, true, crate::localization::tr("Visible"));
                    ui.selectable_value(&mut self.selection_visible_only, false, crate::localization::tr("X-Ray"));
                });
                ui.label(crate::localization::tr(if self.selection_visible_only {
                    "Visible uses depth-tested triangle BVH queries."
                } else {
                    "X-Ray includes occluded element candidates."
                }));
                let selected_vertices = self
                    .mesh
                    .as_ref()
                    .map(WorkingMesh::selected_vertex_scope)
                    .map_or(0, |scope| scope.len());
                let selected_faces = self
                    .mesh
                    .as_ref()
                    .map_or(0, |mesh| mesh.selection.faces.len());
                let selected_edges = self
                    .mesh
                    .as_ref()
                    .map_or(0, |mesh| mesh.selection.edges.len());
                let active_selection_count = match self.selection_domain {
                    SelectionDomain::Vertex => self
                        .mesh
                        .as_ref()
                        .map_or(0, |mesh| mesh.selection.vertices.len()),
                    SelectionDomain::Edge => selected_edges,
                    SelectionDomain::Face => selected_faces,
                };
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .add_enabled(has_mesh, egui::Button::new(crate::localization::tr("All Vertices")))
                        .on_disabled_hover_text(crate::localization::tr("Load a mesh first"))
                        .clicked()
                    {
                        actions.push(UiAction::SelectAllVertices);
                    }
                    if ui
                        .add_enabled(has_mesh, egui::Button::new(crate::localization::tr("All Edges")))
                        .on_disabled_hover_text(crate::localization::tr("Load a mesh first"))
                        .clicked()
                    {
                        actions.push(UiAction::SelectAllEdges);
                    }
                    if ui
                        .add_enabled(has_mesh, egui::Button::new(crate::localization::tr("All Faces")))
                        .on_disabled_hover_text(crate::localization::tr("Load a mesh first"))
                        .clicked()
                    {
                        actions.push(UiAction::SelectAllFaces);
                    }
                    if ui
                        .add_enabled(has_mesh, egui::Button::new(crate::localization::tr("Clear")))
                        .on_disabled_hover_text(crate::localization::tr("Load a mesh first"))
                        .clicked()
                    {
                        actions.push(UiAction::ClearSelection);
                    }
                });
                ui.horizontal(|ui| {
                    if ui
                        .add_enabled(active_selection_count > 0, egui::Button::new(crate::localization::tr("Linked")))
                        .on_disabled_hover_text(crate::localization::tr("Select an element in the active domain first"))
                        .clicked()
                    {
                        actions.push(UiAction::SelectLinked(self.selection_domain));
                    }
                    if ui
                        .add_enabled(active_selection_count > 0, egui::Button::new(crate::localization::tr("Grow")))
                        .on_disabled_hover_text(crate::localization::tr("Select an element in the active domain first"))
                        .clicked()
                    {
                        actions.push(UiAction::GrowSelection(self.selection_domain));
                    }
                    if ui
                        .add_enabled(active_selection_count > 0, egui::Button::new(crate::localization::tr("Shrink")))
                        .on_disabled_hover_text(crate::localization::tr("Select an element in the active domain first"))
                        .clicked()
                    {
                        actions.push(UiAction::ShrinkSelection(self.selection_domain));
                    }
                    if ui
                        .add_enabled(has_mesh, egui::Button::new(crate::localization::tr("Invert")))
                        .on_disabled_hover_text(crate::localization::tr("Load a mesh first"))
                        .clicked()
                    {
                        actions.push(UiAction::InvertSelection(self.selection_domain));
                    }
                });
                ui.label(crate::localization::tr(format!(
                    "Selected: {selected_vertices} vertices · {selected_edges} edges · {selected_faces} faces"
                )));
                if self.selection_tool == SelectionTool::Brush
                    || self.viewport_tool.sculpt_tool().is_some()
                {
                    ui.add(
                        crate::cdmw_ui::numeric::slider(&mut self.brush_radius, 4.0..=240.0)
                            .text(crate::localization::tr("Brush radius px")),
                    );
                }
                ui.separator();
                ui.label(RichText::new(crate::localization::tr("Interactive Edit / Sculpt")).strong());
                ui.label(crate::localization::tr(format!("Active tool: {}", self.viewport_tool.label())));
                ui.horizontal_wrapped(|ui| {
                    for tool in [ViewportTool::Move, ViewportTool::Rotate, ViewportTool::Scale] {
                        if ui
                            .add_enabled(
                                selected_vertices > 0,
                                egui::Button::new(crate::localization::tr(tool.label()))
                                    .selected(self.viewport_tool == tool),
                            )
                            .on_disabled_hover_text(
                                crate::localization::tr("Select vertices, edges, or faces before using transforms"),
                            )
                            .clicked()
                        {
                            self.viewport_tool = tool;
                        }
                    }
                });
                ui.horizontal_wrapped(|ui| {
                    for tool in [
                        ViewportTool::Grab,
                        ViewportTool::Bend,
                        ViewportTool::Smooth,
                        ViewportTool::Inflate,
                        ViewportTool::Pinch,
                    ] {
                        if ui
                            .add_enabled(
                                has_mesh,
                                egui::Button::new(crate::localization::tr(tool.label()))
                                    .selected(self.viewport_tool == tool),
                            )
                            .on_disabled_hover_text(crate::localization::tr("Load a mesh first"))
                            .clicked()
                        {
                            self.viewport_tool = tool;
                        }
                    }
                });
                if self.viewport_tool == ViewportTool::Bend {
                    self.draw_bend_settings(ui);
                }
                if self.viewport_tool.sculpt_tool().is_some() {
                    if self.viewport_tool != ViewportTool::Grab {
                        ui.add(
                            crate::cdmw_ui::numeric::slider(&mut self.brush_strength, 0.01..=1.0)
                                .text(crate::localization::tr("Strength")),
                        );
                    }
                    crate::localization::combo("Falloff")
                        .selected_text(crate::localization::tr(self.brush_falloff.label()))
                        .show_ui(ui, |ui| {
                            for falloff in [
                                BrushFalloff::Smooth,
                                BrushFalloff::Linear,
                                BrushFalloff::Constant,
                            ] {
                                ui.selectable_value(
                                    &mut self.brush_falloff,
                                    falloff,
                                    crate::localization::tr(falloff.label()),
                                );
                            }
                        });
                    if self.viewport_tool == ViewportTool::Smooth {
                        crate::localization::combo("Smooth passes")
                            .selected_text(crate::localization::tr(format_pass_count(self.smooth_iterations)))
                            .show_ui(ui, |ui| {
                                for passes in 1..=8 {
                                    ui.selectable_value(
                                        &mut self.smooth_iterations,
                                        passes,
                                        crate::localization::tr(format_pass_count(passes)),
                                    );
                                }
                            });
                    }
                }
                ui.label(crate::localization::tr("Drag the gizmo for transforms; drag over the surface for sculpt tools. Esc cancels the active gesture."));
                ui.horizontal(|ui| {
                    ui.label(crate::localization::tr("Extrude distance"));
                    ui.add(
                        crate::cdmw_ui::numeric::value(&mut self.extrude_distance)
                            .speed(0.001)
                            .range(0.000_01..=1_000_000.0)
                            .max_decimals(6),
                    )
                    .on_hover_text(crate::localization::tr("Positive distance along the selected faces' vertex normals"));
                });
                ui.horizontal(|ui| {
                    ui.label(crate::localization::tr("Inset amount"));
                    ui.add(
                        crate::cdmw_ui::numeric::value(&mut self.inset_amount)
                            .speed(0.01)
                            .range(0.01..=0.95)
                            .max_decimals(3),
                    )
                    .on_hover_text(
                        crate::localization::tr("Fraction from each source corner toward that face's center; faces inset individually"),
                    );
                });
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .add_enabled(selected_edges > 0, egui::Button::new(crate::localization::tr("Subdivide Edges")))
                        .on_disabled_hover_text(crate::localization::tr("Select one or more edges first"))
                        .clicked()
                    {
                        actions.push(UiAction::SubdivideEdges);
                    }
                    for (label, action) in [
                        ("Delete", UiAction::DeleteFaces),
                        ("Subdivide", UiAction::SubdivideFaces),
                        ("Duplicate", UiAction::DuplicateFaces),
                        (
                            "Duplicate as New Part",
                            UiAction::DuplicateFacesToNewSubmesh,
                        ),
                        ("Extrude", UiAction::ExtrudeFaces),
                        ("Inset Individual", UiAction::InsetFaces),
                    ] {
                        if ui
                            .add_enabled(selected_faces > 0, egui::Button::new(crate::localization::tr(label)))
                            .on_disabled_hover_text(crate::localization::tr("Select one or more faces first"))
                            .clicked()
                        {
                            actions.push(action);
                        }
                    }
                });
                ui.horizontal(|ui| {
                    if ui
                        .add_enabled(has_mesh, egui::Button::new(crate::localization::tr("Undo")))
                        .clicked()
                    {
                        actions.push(UiAction::Undo);
                    }
                    if ui
                        .add_enabled(has_mesh, egui::Button::new(crate::localization::tr("Redo")))
                        .clicked()
                    {
                        actions.push(UiAction::Redo);
                    }
                });
                if self.last_selection_ms.is_some() || self.last_edit_ms.is_some() {
                    let selection_p95 = percentile95(&self.selection_latency_ms);
                    let edit_p95 = percentile95(&self.edit_latency_ms);
                    let candidates = self.last_selection_stats.map_or_else(
                        || "—".to_owned(),
                        |stats| {
                            format!(
                                "{}/{} · depth triangles {}",
                                stats.candidates_inspected,
                                stats.total_elements,
                                stats.depth_triangles_inspected
                            )
                        },
                    );
                    ui.label(crate::localization::tr(format!(
                        "CPU selection: last {} · p95 {} · indexed candidates {}\nCPU edit operator: last {} · p95 {}",
                        self.last_selection_ms
                            .map_or_else(|| "—".to_owned(), |value| format!("{value:.2} ms")),
                        selection_p95
                            .map_or_else(|| "—".to_owned(), |value| format!("{value:.2} ms")),
                        candidates,
                        self.last_edit_ms
                            .map_or_else(|| "—".to_owned(), |value| format!("{value:.2} ms")),
                        edit_p95
                            .map_or_else(|| "—".to_owned(), |value| format!("{value:.2} ms"))
                    )));
                }
                if ui
                    .add_enabled(has_mesh, egui::Button::new(crate::localization::tr("Export Neutral OBJ…")))
                    .on_disabled_hover_text(crate::localization::tr("Load a mesh first"))
                    .clicked()
                {
                    actions.push(UiAction::ExportObj);
                }
                });
            });
        egui::CentralPanel::no_frame().show(root_ui, |ui| {
            let rectangle = ui.max_rect();
            self.update_viewport_rect(rectangle);
            let response = ui.allocate_rect(rectangle, egui::Sense::click_and_drag());
            self.draw_viewport_shading_hud(ui.ctx(), rectangle);
            self.handle_viewport_input(ui, rectangle, &response);
            self.paint_viewport_overlay(ui, rectangle);
            self.draw_pbr_paint_viewport_overlay(ui, rectangle);
            self.draw_cdmw_tattoo_overlay(ui, rectangle);
            ui.painter().text(
                rectangle.left_top() + egui::vec2(12.0, 12.0),
                egui::Align2::LEFT_TOP,
                crate::localization::tr(format!(
                    "wgpu viewport · D3D12 · {} · {} · material approximation",
                    self.view_mode.label(),
                    self.viewport_tool.label()
                )),
                egui::TextStyle::Monospace.resolve(ui.style()),
                Color32::from_gray(180),
            );
        });
        self.draw_pbr_2d_uv_window(root_ui.ctx());
        actions.append(&mut self.pending_ui_actions);
        actions
    }

    fn handle_actions(&mut self, actions: Vec<UiAction>) {
        let _language = crate::localization::enter(&self.egui_context);
        if actions.iter().any(|action| match action {
            UiAction::FrameAll
            | UiAction::StandardView(_)
            | UiAction::OrbitYaw(_)
            | UiAction::OrbitMode
            | UiAction::CdmwShaderPreview(_)
            | UiAction::SetViewportBackground(_)
            | UiAction::SetSelectionHighlightHidden(_)
            | UiAction::MaterialInspection(_)
            | UiAction::BrowseCustomHdri
            | UiAction::ClearCustomHdri => false,
            UiAction::CdmwCommand {
                command, arguments, ..
            } if cdmw_request_origin(command, arguments)
                == Some(CdmwRequestOrigin::WeaponPlacement) =>
            {
                false
            }
            _ => true,
        }) && self.cdmw_jiggle.preview.scene.is_some()
        {
            self.publish_mesh_snapshot();
        }
        let mut publish_mesh = false;
        let mut cdmw_transaction = None;
        for action in actions {
            if self.cdmw_morph_comparison_active() && !action.allowed_during_morph_comparison() {
                self.status = "Showing the fit without saved corrections. Turn corrections back on to continue editing or finish.".to_owned();
                continue;
            }
            if self.cdmw_mode()
                && (self.cdmw_busy() || cdmw_transaction.is_some())
                && !action.allowed_while_cdmw_pending()
            {
                self.status =
                    "Wait for the edit to finish.".to_owned();
                continue;
            }
            if self.handle_hair_selection_action(&action) {
                continue;
            }
            match action {
                UiAction::OpenArchive => self.choose_archive(),
                UiAction::OpenMesh => self.choose_mesh(),
                UiAction::QueryArchive => self.query_archive(),
                UiAction::LoadSelectedArchiveEntry => self.load_selected_archive_entry(),
                UiAction::SwitchLod(index) => self.switch_lod(index),
                UiAction::SelectAllVertices => {
                    self.selection_domain = SelectionDomain::Vertex;
                    self.run_selection_command(
                        "Select all vertices",
                        SelectionDomain::Vertex,
                        SelectionCommand::SelectAll,
                    );
                    cdmw_transaction =
                        Some(CdmwLocalEdit::Selection("Select all vertices".to_owned()));
                }
                UiAction::SelectAllEdges => {
                    self.selection_domain = SelectionDomain::Edge;
                    self.run_selection_command(
                        "Select all edges",
                        SelectionDomain::Edge,
                        SelectionCommand::SelectAll,
                    );
                    cdmw_transaction =
                        Some(CdmwLocalEdit::Selection("Select all edges".to_owned()));
                }
                UiAction::SelectAllFaces => {
                    self.selection_domain = SelectionDomain::Face;
                    self.run_selection_command(
                        "Select all faces",
                        SelectionDomain::Face,
                        SelectionCommand::SelectAll,
                    );
                    cdmw_transaction =
                        Some(CdmwLocalEdit::Selection("Select all faces".to_owned()));
                }
                UiAction::SelectLinked(domain) => {
                    self.selection_domain = domain;
                    self.run_selection_command(
                        &format!("Select linked {domain:?} component"),
                        domain,
                        SelectionCommand::SelectLinked,
                    );
                    cdmw_transaction = Some(CdmwLocalEdit::Selection(format!(
                        "Select linked {domain:?}"
                    )));
                }
                UiAction::GrowSelection(domain) => {
                    self.selection_domain = domain;
                    self.run_selection_command(
                        &format!("Grow {domain:?} selection"),
                        domain,
                        SelectionCommand::Grow,
                    );
                    cdmw_transaction = Some(CdmwLocalEdit::Selection(format!(
                        "Grow {domain:?} selection"
                    )));
                }
                UiAction::ShrinkSelection(domain) => {
                    self.selection_domain = domain;
                    self.run_selection_command(
                        &format!("Shrink {domain:?} selection"),
                        domain,
                        SelectionCommand::Shrink,
                    );
                    cdmw_transaction = Some(CdmwLocalEdit::Selection(format!(
                        "Shrink {domain:?} selection"
                    )));
                }
                UiAction::InvertSelection(domain) => {
                    self.selection_domain = domain;
                    self.run_selection_command(
                        &format!("Invert {domain:?} selection"),
                        domain,
                        SelectionCommand::Invert,
                    );
                    cdmw_transaction = Some(CdmwLocalEdit::Selection(format!(
                        "Invert {domain:?} selection"
                    )));
                }
                UiAction::ClearSelection => {
                    self.run_selection_command(
                        "Clear selection",
                        self.selection_domain,
                        SelectionCommand::Clear,
                    );
                    cdmw_transaction = Some(CdmwLocalEdit::Selection("Clear selection".to_owned()));
                }
                UiAction::FrameAll => {
                    if let Some(mesh) = &self.mesh {
                        if let Some(rectangle) = self.viewport_rect {
                            self.camera.frame_all_in_viewport(mesh, rectangle);
                        } else {
                            self.camera.frame_all(mesh);
                        }
                        self.projection = None;
                        self.status = "Camera framed the complete mesh".to_owned();
                    }
                    if !self.cdmw_reference_pieces.is_empty() {
                        self.frame_item_set();
                    }
                }
                UiAction::FrameSelected => {
                    if let Some(mesh) = &self.mesh {
                        if let Some(rectangle) = self.viewport_rect {
                            self.camera.frame_selected_in_viewport(mesh, rectangle);
                        } else {
                            self.camera.frame_selected(mesh);
                        }
                        self.projection = None;
                        self.status = "Camera framed the selected elements".to_owned();
                    }
                }
                UiAction::FrameRigBone => self.frame_rig(false),
                UiAction::FrameRigInfluence => self.frame_rig(true),
                UiAction::SelectRigInfluence => {
                    let vertices = self.rig_influenced_vertices();
                    if !vertices.is_empty()
                        && let Some(mesh) = &mut self.mesh
                    {
                        match mesh.set_selection(Selection {
                            vertices,
                            ..Selection::default()
                        }) {
                            Ok(()) => {
                                self.selection_domain = SelectionDomain::Vertex;
                                self.viewport_tool = ViewportTool::Select;
                                self.cdmw_orbit_mode = false;
                                self.projection = None;
                                cdmw_transaction = Some(CdmwLocalEdit::Selection(
                                    "Select influenced vertices".to_owned(),
                                ));
                            }
                            Err(error) => {
                                self.status = format!("Influence selection failed: {error}")
                            }
                        }
                    }
                }
                UiAction::SelectRigDiagnostic(kind) => {
                    let vertices = self.rig_diagnostic_vertices(kind);
                    if vertices.is_empty() {
                        self.status = "No visible vertex has that weight problem".to_owned();
                    } else if let Some(mesh) = &mut self.mesh {
                        match mesh.set_selection(Selection {
                            vertices,
                            ..Selection::default()
                        }) {
                            Ok(()) => {
                                self.selection_domain = SelectionDomain::Vertex;
                                self.viewport_tool = ViewportTool::Select;
                                self.cdmw_orbit_mode = false;
                                self.projection = None;
                                cdmw_transaction = Some(CdmwLocalEdit::Selection(
                                    "Select weight diagnostic".to_owned(),
                                ));
                            }
                            Err(error) => {
                                self.status = format!("Diagnostic selection failed: {error}")
                            }
                        }
                    }
                }
                UiAction::StandardView(view) => {
                    self.camera.set_standard_view(view);
                    self.projection = None;
                    self.status = format!("Camera switched to {view:?} view");
                }
                UiAction::DeleteFaces => {
                    if self.cdmw_mode() {
                        self.submit_cdmw_topology("delete", "Delete selection", json!({}));
                    } else {
                        self.run_topology("Delete faces", |mesh, faces| mesh.delete_faces(faces));
                        publish_mesh = true;
                    }
                }
                UiAction::SubdivideEdges => {
                    if self.cdmw_mode() {
                        self.submit_cdmw_topology("edge_split", "Subdivide edges", json!({}));
                    } else {
                        self.run_edge_topology("Subdivide edges", |mesh, edges| {
                            mesh.subdivide_edges(edges).map(|_| ())
                        });
                        publish_mesh = true;
                    }
                }
                UiAction::SubdivideFaces => {
                    if self.cdmw_mode() {
                        self.submit_cdmw_topology("subdivide", "Subdivide faces", json!({}));
                    } else {
                        self.run_topology("Subdivide faces", |mesh, faces| {
                            publish_mesh = true;
                            mesh.subdivide_faces(faces).map(|_| ())
                        });
                    }
                }
                UiAction::DuplicateFaces => {
                    if self.cdmw_mode() {
                        self.submit_cdmw_topology("duplicate", "Duplicate faces", json!({}));
                    } else {
                        self.run_topology("Duplicate faces", |mesh, faces| {
                            publish_mesh = true;
                            mesh.duplicate_faces(faces).map(|_| ())
                        });
                    }
                }
                UiAction::DuplicateFacesToNewSubmesh => {
                    if self.cdmw_mode() {
                        self.submit_cdmw_topology(
                            "separate",
                            "Duplicate faces as new part",
                            json!({}),
                        );
                    } else {
                        self.run_topology("Duplicate faces as new part", |mesh, faces| {
                            publish_mesh = true;
                            mesh.duplicate_faces_to_new_submesh(faces).map(|_| ())
                        });
                    }
                }
                UiAction::ExtrudeFaces => {
                    let distance = self.extrude_distance;
                    if self.cdmw_mode() {
                        // CDMW takes Extrude's `offset` along the chosen axis, as the
                        // Topology panel sends it; it refuses a `distance` (8.9).
                        let offset = match self.cdmw_extrude_axis.as_str() {
                            "x" => [distance, 0.0, 0.0],
                            "y" => [0.0, distance, 0.0],
                            _ => [0.0, 0.0, distance],
                        };
                        self.submit_cdmw_topology(
                            "extrude",
                            "Extrude faces",
                            json!({"offset": offset}),
                        );
                    } else {
                        self.run_topology("Extrude faces", |mesh, faces| {
                            publish_mesh = true;
                            mesh.extrude_faces(faces, distance).map(|_| ())
                        });
                    }
                }
                UiAction::InsetFaces => {
                    let amount = self.inset_amount;
                    if self.cdmw_mode() {
                        self.submit_cdmw_topology(
                            "inset",
                            "Inset faces individually",
                            json!({"amount": amount}),
                        );
                    } else {
                        self.run_topology("Inset faces individually", |mesh, faces| {
                            publish_mesh = true;
                            mesh.inset_faces(faces, amount).map(|_| ())
                        });
                    }
                }
                UiAction::CdmwHistoryCursor { cursor, revision } => {
                    self.start_cdmw_history(cursor, revision)
                }
                UiAction::Undo | UiAction::Redo
                    if self.cdmw_pbr_paint.gesture_active()
                        || self.cdmw_tattoo.gesture_active() =>
                {
                    // A partially painted stroke is not an edit of the mesh.
                    self.status = "Wait for the active Mesh Editor stroke to finish.".to_owned();
                }
                UiAction::Undo => {
                    if self.cdmw_tattoo.is_active() {
                        self.step_cdmw_tattoo_history(false);
                    } else if self.cdmw_pbr_paint.is_painting_active() {
                        let undone = self
                            .cdmw_pbr_paint
                            .session
                            .as_mut()
                            .is_some_and(|session| session.undo().is_ok());
                        if undone {
                            self.sync_pbr_paint_to_renderer();
                            if self.cdmw_mode() && self.cdmw_pbr_paint.sync_strokes_to_undo {
                                self.apply_pbr_paint_to_mesh(false, true);
                            }
                        }
                    } else if self.cdmw_mode() {
                        if !self.defer_hair_history(false) {
                            self.submit_cdmw_command("undo", json!({}), "Undo");
                        }
                    } else if let Some(mesh) = &mut self.mesh {
                        match self.history.undo(mesh) {
                            Ok(()) => {
                                self.status = "Undo restored geometry and selection".to_owned();
                                publish_mesh = true;
                            }
                            Err(error) => self.status = error.to_string(),
                        }
                    }
                    self.projection = None;
                }
                UiAction::Redo => {
                    if self.cdmw_tattoo.is_active() {
                        self.step_cdmw_tattoo_history(true);
                    } else if self.cdmw_pbr_paint.is_painting_active() {
                        let redone = self
                            .cdmw_pbr_paint
                            .session
                            .as_mut()
                            .is_some_and(|session| session.redo().is_ok());
                        if redone {
                            self.sync_pbr_paint_to_renderer();
                            if self.cdmw_mode() && self.cdmw_pbr_paint.sync_strokes_to_undo {
                                self.apply_pbr_paint_to_mesh(false, true);
                            }
                        }
                    } else if self.cdmw_mode() {
                        if !self.defer_hair_history(true) {
                            self.submit_cdmw_command("redo", json!({}), "Redo");
                        }
                    } else if let Some(mesh) = &mut self.mesh {
                        match self.history.redo(mesh) {
                            Ok(()) => {
                                self.status = "Redo restored geometry and selection".to_owned();
                                publish_mesh = true;
                            }
                            Err(error) => self.status = error.to_string(),
                        }
                    }
                    self.projection = None;
                }
                UiAction::ExportObj => self.choose_export(),
                UiAction::ChooseCdmwImportPackage => self.choose_cdmw_import_package(),
                UiAction::ChooseCdmwExport(format) => self.choose_cdmw_export(format),
                UiAction::ChooseCdmwRigExport => self.choose_cdmw_rig_export(),
                UiAction::ChooseCdmwRigClip => self.choose_cdmw_rig_clip(),
                UiAction::ChooseCdmwRigDonor => self.choose_cdmw_rig_donor(),
                UiAction::OpenRigPoseTest => {
                    self.activate_cdmw_rail_page(CdmwRailPage::RigWeights, None);
                    if !cdmw_ui::state_bool(&self.cdmw_state["rig_pose"], "enabled") {
                        self.submit_cdmw_command(
                            "rig_pose_preview",
                            json!({"enabled": true}),
                            "Pose preview",
                        );
                    }
                }
                UiAction::ChooseCdmwFreeEdit => self.choose_cdmw_free_edit(),
                UiAction::ChooseCdmwMorphPreset { save } => self.choose_cdmw_morph_preset(save),
                UiAction::ChooseCdmwRefitRecipe { save } => self.choose_cdmw_refit_recipe(save),
                UiAction::ChooseCdmwRefitShape { parts, islands } => {
                    self.choose_cdmw_refit_shape(parts, islands)
                }
                UiAction::ChooseCdmwRefitMesh { role } => self.choose_cdmw_refit_mesh(role),
                UiAction::ChooseClothCollisionInput { role } => {
                    self.choose_cloth_collision_input(role)
                }
                UiAction::FinishCdmw => self.submit_cdmw_finish(),
                UiAction::OrbitMode => {
                    self.cdmw_orbit_mode = true;
                    self.cdmw_rail_page = None;
                    self.disarm_cdmw_pbr_paint();
                    self.status = "Orbit mode · edit tools are inactive".to_owned();
                }
                UiAction::OrbitYaw(degrees) => {
                    self.camera
                        .orbit(Vec2::new(-degrees.to_radians() / 0.008, 0.0));
                    self.projection = None;
                    self.status = format!("Camera yaw changed by {degrees:+.0}°");
                }
                UiAction::Nudge(delta) => {
                    let result = (|| {
                        let mesh = self.mesh.as_mut().ok_or(MeshError::EmptyOperation)?;
                        let handles = mesh.selected_vertex_scope();
                        if handles.is_empty() {
                            return Err(MeshError::EmptyOperation);
                        }
                        let gesture_id = self
                            .operator
                            .begin(mesh, "Axis move")
                            .map_err(|_| MeshError::EmptyOperation)?;
                        if self
                            .operator
                            .translate(mesh, gesture_id, &handles, delta)
                            .is_err()
                        {
                            let _ = self.operator.cancel(mesh, gesture_id);
                            return Err(MeshError::EmptyOperation);
                        }
                        self.operator
                            .confirm(mesh, &mut self.history, gesture_id)
                            .map_err(|_| MeshError::EmptyOperation)
                    })();
                    match result {
                        Ok(()) => {
                            cdmw_transaction =
                                Some(CdmwLocalEdit::Geometry("Axis move".to_owned()));
                            self.projection = None;
                        }
                        Err(error) => self.status = format!("Axis move failed: {error}"),
                    }
                }
                UiAction::RotateStep { axis, degrees } => {
                    let result = (|| {
                        let mesh = self.mesh.as_mut().ok_or(MeshError::EmptyOperation)?;
                        let handles = mesh.selected_vertex_scope();
                        let pivot =
                            center_of_handles(mesh, &handles).ok_or(MeshError::EmptyOperation)?;
                        if handles.is_empty() || axis.length_squared() <= f32::EPSILON {
                            return Err(MeshError::EmptyOperation);
                        }
                        let gesture_id = self
                            .operator
                            .begin(mesh, "Axis rotate")
                            .map_err(|_| MeshError::EmptyOperation)?;
                        if self
                            .operator
                            .rotate(
                                mesh,
                                gesture_id,
                                &handles,
                                pivot,
                                Quat::from_axis_angle(axis.normalize(), degrees.to_radians()),
                            )
                            .is_err()
                        {
                            let _ = self.operator.cancel(mesh, gesture_id);
                            return Err(MeshError::EmptyOperation);
                        }
                        self.operator
                            .confirm(mesh, &mut self.history, gesture_id)
                            .map_err(|_| MeshError::EmptyOperation)
                    })();
                    match result {
                        Ok(()) => {
                            cdmw_transaction =
                                Some(CdmwLocalEdit::Geometry("Axis rotate".to_owned()));
                            self.projection = None;
                        }
                        Err(error) => self.status = format!("Axis rotate failed: {error}"),
                    }
                }
                UiAction::ScaleStep(scale) => {
                    let result = (|| {
                        let mesh = self.mesh.as_mut().ok_or(MeshError::EmptyOperation)?;
                        let handles = mesh.selected_vertex_scope();
                        let pivot =
                            center_of_handles(mesh, &handles).ok_or(MeshError::EmptyOperation)?;
                        if handles.is_empty() || scale.x <= 0.0 || scale.y <= 0.0 || scale.z <= 0.0
                        {
                            return Err(MeshError::EmptyOperation);
                        }
                        let gesture_id = self
                            .operator
                            .begin(mesh, "Axis scale")
                            .map_err(|_| MeshError::EmptyOperation)?;
                        if self
                            .operator
                            .scale(mesh, gesture_id, &handles, pivot, scale)
                            .is_err()
                        {
                            let _ = self.operator.cancel(mesh, gesture_id);
                            return Err(MeshError::EmptyOperation);
                        }
                        self.operator
                            .confirm(mesh, &mut self.history, gesture_id)
                            .map_err(|_| MeshError::EmptyOperation)
                    })();
                    match result {
                        Ok(()) => {
                            cdmw_transaction =
                                Some(CdmwLocalEdit::Geometry("Axis scale".to_owned()));
                            self.projection = None;
                        }
                        Err(error) => self.status = format!("Axis scale failed: {error}"),
                    }
                }
                UiAction::SwitchItemPiece(index) => {
                    if let Some(bridge) = &self.cdmw_bridge
                        && let Err(error) = bridge.switch_item_piece(index)
                    {
                        self.status = error.to_string();
                    }
                }
                UiAction::CdmwCommand {
                    command,
                    arguments,
                    label,
                } => self.submit_cdmw_command(command, arguments, label),
                UiAction::CdmwShaderPreview(changes) => self.set_cdmw_shader_live_preview(changes),
                UiAction::SetViewportBackground(colour) => self.viewport_background_colour = colour,
                UiAction::SetSelectionHighlightHidden(hidden) => {
                    self.selection_highlight_hidden = hidden;
                    self.face_selection_overlay = None;
                }
                UiAction::MaterialInspection(change) => self.apply_material_inspection(change),
                UiAction::BrowseCustomHdri => self.browse_custom_hdri(),
                UiAction::ClearCustomHdri => self.clear_custom_hdri(),
                UiAction::ChooseCdmwShaderTexture {
                    part_ids,
                    controls,
                    parameter,
                } => self.choose_cdmw_shader_texture(part_ids, controls, parameter),
                UiAction::CdmwMeshAction {
                    action,
                    label,
                    params,
                } => self.submit_cdmw_mesh_action(action, label, params),
                UiAction::CdmwTopology {
                    action,
                    label,
                    params,
                } => self.submit_cdmw_topology(action, label, params),
                UiAction::Hair(action) => self.run_hair_action(action),
                UiAction::SelectIsland { part, faces } => self.select_island(part, faces),
                UiAction::SelectIslands(islands) => self.select_islands(islands),
                UiAction::SetIslandVisibility {
                    part,
                    faces,
                    visible,
                } => {
                    self.set_island_visibility(part, faces, visible);
                }
                UiAction::IsolateIsland { part, faces } => self.isolate_island(part, faces),
                UiAction::ShowAllIslands => {
                    self.cdmw_hidden_islands.clear();
                    self.publish_mesh_snapshot();
                }
                UiAction::SetPartSelection(indices) => {
                    let visible_submeshes = self.cdmw_visible_submeshes();
                    if let Some(mesh) = &mut self.mesh {
                        let selection = Selection {
                            submeshes: indices
                                .into_iter()
                                .filter(|index| {
                                    visible_submeshes
                                        .as_ref()
                                        .is_none_or(|visible| visible.contains(index))
                                })
                                .collect(),
                            ..Selection::default()
                        };
                        if mesh.selection == selection {
                            continue;
                        }
                        match mesh.set_selection(selection) {
                            Ok(()) => {
                                publish_mesh = true;
                                cdmw_transaction =
                                    Some(CdmwLocalEdit::Selection("Select parts".to_owned()))
                            }
                            Err(error) => {
                                self.status = format!("Part selection failed: {error}");
                            }
                        }
                    }
                }
                UiAction::SetPartVisibility { indices, visible } => {
                    self.set_cdmw_part_visibility(indices, visible);
                }
            }
        }
        if publish_mesh {
            self.publish_mesh_snapshot();
        }
        if self.cdmw_mode()
            && let Some(label) = cdmw_transaction
        {
            self.submit_cdmw_local_edit(label);
        }
    }

    fn choose_archive(&mut self) {
        if let Some(root) = rfd::FileDialog::new().pick_folder() {
            match self.loader.open_archive(root) {
                Ok(generation) => {
                    self.current_generation = generation;
                    self.status = "Discovering archive indexes on the native worker…".to_owned();
                }
                Err(error) => self.status = error.to_string(),
            }
        }
    }

    fn choose_mesh(&mut self) {
        if let Some(path) = rfd::FileDialog::new()
            .add_filter(
                crate::localization::tr("Crimson Desert mesh"),
                &["pac", "pam", "pamlod"],
            )
            .pick_file()
        {
            match self.loader.load_mesh(path) {
                Ok(generation) => {
                    self.current_generation = generation;
                    self.status = "Decoding mesh on the native worker…".to_owned();
                }
                Err(error) => self.status = error.to_string(),
            }
        }
    }

    fn query_archive(&mut self) {
        if let Some(archive) = &self.archive {
            match self
                .loader
                .query_archive(archive.clone(), self.archive_query.clone())
            {
                Ok(generation) => {
                    self.current_generation = generation;
                    self.status = "Filtering the archive index…".to_owned();
                }
                Err(error) => self.status = error.to_string(),
            }
        }
    }

    fn load_selected_archive_entry(&mut self) {
        if let (Some(archive), Some(entry_index)) = (&self.archive, self.selected_archive_entry) {
            match self.loader.load_archive_mesh(archive.clone(), entry_index) {
                Ok(generation) => {
                    self.current_generation = generation;
                    self.status = "Reading and decoding the archive mesh read-only…".to_owned();
                }
                Err(error) => self.status = error.to_string(),
            }
        }
    }

    fn switch_lod(&mut self, target_index: usize) {
        if target_index == self.active_lod_index {
            self.cancel_pending_lod();
            return;
        }
        if self.pending_lod.is_some_and(|pending| {
            pending.lod_index == target_index
                && pending.document_generation == self.lod_document_generation
                && pending.generation == self.current_generation
        }) {
            return;
        }
        self.cancel_pending_lod();
        // Live shader factors are keyed by the active LOD's part indices.
        self.clear_cdmw_shader_live_preview();
        if target_index >= self.lod_sessions.len() {
            self.status = format!("LOD {target_index} is not available for editing");
            return;
        }
        let Some(target_session) = self
            .lod_sessions
            .get_mut(target_index)
            .and_then(Option::take)
        else {
            let Some(document) = &self.document else {
                self.status = "No source document is available for the LOD switch".to_owned();
                return;
            };
            match self.loader.prepare_lod(Arc::clone(document), target_index) {
                Ok(generation) => {
                    self.current_generation = generation;
                    self.pending_lod = Some(PendingLod {
                        generation,
                        document_generation: self.lod_document_generation,
                        lod_index: target_index,
                    });
                    self.status =
                        format!("Preparing LOD {target_index}; the current mesh remains available");
                }
                Err(message) => self.status = format!("LOD preparation failed: {message}"),
            }
            return;
        };
        if self.selection_gesture.is_some() || self.edit_gesture.is_some() {
            self.cancel_active_gesture("LOD switch cancelled the active gesture");
        }
        let Some(current_mesh) = self.mesh.take() else {
            self.lod_sessions[target_index] = Some(target_session);
            self.status = "No active mesh is available for the LOD switch".to_owned();
            return;
        };
        let LodSession {
            mesh: target_mesh,
            history: target_history,
        } = target_session;
        let current_history = std::mem::replace(&mut self.history, target_history);
        self.lod_sessions[self.active_lod_index] = Some(LodSession {
            mesh: current_mesh,
            history: current_history,
        });
        self.mesh = Some(target_mesh);
        self.deformation_reference = self
            .mesh
            .as_ref()
            .cloned()
            .map(PersistentDeformationReference::new);
        self.active_lod_index = target_index;
        self.operator = OperatorController::default();
        self.selection_gesture = None;
        self.edit_gesture = None;
        self.pointer_events.clear();
        self.raw_primary_captured = false;
        self.raw_orbit_captured = false;
        self.raw_pan_captured = false;
        self.projection = None;
        let lod_level = self
            .document
            .as_ref()
            .and_then(|document| document.lods.get(target_index))
            .map_or_else(|| target_index.to_string(), |lod| lod.level.to_string());
        if let Some(mesh) = &self.mesh {
            self.status = format!(
                "LOD {lod_level} active · {} vertices · {} faces · edits and Undo history are preserved per LOD",
                mesh.vertices().count(),
                mesh.faces().count()
            );
        }
        let renderer_available = self.renderer.is_some();
        let mut bound_material_count = 0_usize;
        let mut texture_warning = None;
        if let Some(renderer) = &mut self.renderer {
            match renderer.set_material_lod(target_index) {
                Ok(count) => {
                    bound_material_count = count;
                    if count > 0 {
                        self.status
                            .push_str(&format!(" · {count} material range(s) textured"));
                    }
                }
                Err(error) => {
                    texture_warning = Some(error.to_string());
                    self.status
                        .push_str(&format!(" · texture binding warning: {error}"));
                }
            }
        }
        if self.cdmw_mode() && renderer_available {
            self.record_cdmw_texture_uploads(
                self.cdmw_texture_resources.len(),
                self.cdmw_uploaded_texture_count,
                bound_material_count,
                texture_warning.as_deref(),
            );
        }
        self.publish_mesh_snapshot();
    }

    fn cancel_pending_lod(&mut self) {
        if let Some(pending) = self.pending_lod.take() {
            self.loader.cancel_generation(pending.generation);
        }
    }

    fn accept_prepared_lod(
        &mut self,
        generation: u64,
        lod_index: usize,
        result: Result<WorkingMesh, String>,
    ) -> bool {
        if !self.pending_lod.is_some_and(|pending| {
            pending.generation == generation
                && generation == self.current_generation
                && pending.document_generation == self.lod_document_generation
                && pending.lod_index == lod_index
        }) {
            return false;
        }
        self.pending_lod = None;
        match result {
            Ok(mesh) => {
                let per_lod_history_budget = HISTORY_BUDGET_BYTES / self.lod_sessions.len().max(1);
                let Some(slot) = self.lod_sessions.get_mut(lod_index) else {
                    return false;
                };
                *slot = Some(LodSession {
                    mesh,
                    history: History::new(per_lod_history_budget),
                });
                self.switch_lod(lod_index);
            }
            Err(message) => self.status = format!("LOD preparation failed: {message}"),
        }
        true
    }

    fn run_selection_command(
        &mut self,
        label: &str,
        domain: SelectionDomain,
        command: SelectionCommand,
    ) {
        let visible_submeshes = self.cdmw_visible_submeshes();
        let result = (|| -> Result<bool, MeshError> {
            let mesh = self.mesh.as_mut().ok_or(MeshError::EmptyOperation)?;
            let mut next = selection_after_command(mesh, domain, command);
            if let Some(visible_submeshes) = &visible_submeshes {
                let visible = mesh.element_handles_for_submeshes(visible_submeshes);
                next.vertices
                    .retain(|handle| visible.vertices.contains(handle));
                next.edges.retain(|handle| visible.edges.contains(handle));
                next.faces.retain(|handle| visible.faces.contains(handle));
                next.submeshes
                    .retain(|submesh| visible_submeshes.contains(submesh));
            }
            if mesh.selection == next {
                return Ok(false);
            }
            let before = mesh.clone();
            mesh.set_selection(next)?;
            if let Err(error) = self.history.commit(label, before.clone(), mesh) {
                *mesh = before;
                return Err(error);
            }
            Ok(true)
        })();
        self.status = match result {
            Ok(true) => format!("{label} committed as one undo entry"),
            Ok(false) => format!("{label} made no change"),
            Err(error) => format!("{label} failed: {error}"),
        };
    }

    #[cfg(test)]
    fn select_all_vertices(&mut self) {
        if let Some(mesh) = &mut self.mesh {
            let selection =
                selection_after_command(mesh, SelectionDomain::Vertex, SelectionCommand::SelectAll);
            if let Err(error) = mesh.set_selection(selection) {
                self.status = error.to_string();
            }
        }
    }

    #[cfg(test)]
    fn select_all_faces(&mut self) {
        if let Some(mesh) = &mut self.mesh {
            let selection =
                selection_after_command(mesh, SelectionDomain::Face, SelectionCommand::SelectAll);
            if let Err(error) = mesh.set_selection(selection) {
                self.status = error.to_string();
            }
        }
    }

    fn choose_export(&mut self) {
        let Some(mesh) = &self.mesh else {
            return;
        };
        let Some(parent) = rfd::FileDialog::new().pick_folder() else {
            return;
        };
        if let Some(archive) = &self.archive
            && path_is_within(&parent, &archive.root)
        {
            self.status =
                "Neutral export refuses destinations inside the selected game/archive root"
                    .to_owned();
            return;
        }
        let destination = parent.join("cdmw-rust-mesh-export");
        match self.loader.export_obj(mesh.clone(), destination) {
            Ok(generation) => {
                self.current_generation = generation;
                self.status = "Staging and reparsing the neutral OBJ export…".to_owned();
            }
            Err(error) => self.status = error.to_string(),
        }
    }

    fn choose_cdmw_import_package(&mut self) {
        let Some(path) = self
            .cdmw_file_dialog()
            .set_title(crate::localization::tr("Choose an editable mesh package"))
            .pick_folder()
        else {
            return;
        };
        self.handle_actions(vec![cdmw_import_editable_package_action(&path)]);
    }

    fn choose_cdmw_export(&mut self, format: &'static str) {
        let Some(path) = self
            .cdmw_file_dialog()
            .set_title(crate::localization::tr("Export mesh"))
            .add_filter(format.to_uppercase(), &[format])
            .set_file_name(format!("mesh.{format}"))
            .save_file()
        else {
            return;
        };
        self.handle_actions(vec![UiAction::CdmwCommand {
            command: "export_mesh",
            arguments: json!({"path": path, "format": format}),
            label: "Export mesh",
        }]);
    }

    fn choose_cdmw_rig_export(&mut self) {
        let Some(folder) = self
            .cdmw_file_dialog()
            .set_title(crate::localization::tr("Choose a folder for the rig GLB"))
            .pick_folder()
        else {
            return;
        };
        self.handle_actions(vec![UiAction::CdmwCommand {
            command: "replacement_export_rig",
            arguments: json!({"folder": folder}),
            label: "Export rig GLB",
        }]);
    }

    fn choose_cdmw_rig_clip(&mut self) {
        let Some(path) = self
            .cdmw_file_dialog()
            .add_filter(crate::localization::tr("Game animation"), &["paa"])
            .set_title(crate::localization::tr(
                "Load a .paa clip for the pose test",
            ))
            .pick_file()
        else {
            return;
        };
        self.handle_actions(vec![UiAction::CdmwCommand {
            command: "rig_clip_load",
            arguments: json!({"path": path}),
            label: "Load clip",
        }]);
    }

    fn choose_cdmw_rig_donor(&mut self) {
        let Some(path) = self
            .cdmw_file_dialog()
            .add_filter(crate::localization::tr("Game mesh"), &["pac"])
            .set_title(crate::localization::tr(
                "Choose a donor PAC for Transfer from Reference",
            ))
            .pick_file()
        else {
            return;
        };
        self.handle_actions(vec![UiAction::CdmwCommand {
            command: "rig_transfer_reference_weights",
            arguments: json!({"donor_path": path}),
            label: "Transfer weights from donor PAC",
        }]);
    }

    fn choose_cdmw_morph_preset(&mut self, save: bool) {
        let mut dialog = self
            .cdmw_file_dialog()
            .add_filter(crate::localization::tr("CDMW Morph preset"), &["json"]);
        if let Some(folder) = self
            .cdmw_state
            .get("morph_preset_directory")
            .and_then(Value::as_str)
        {
            dialog = dialog.set_directory(folder);
        }
        let path = if save {
            dialog
                .set_title(crate::localization::tr(
                    "Export Morph preset with slider definitions",
                ))
                .set_file_name(format!(
                    "{}.json",
                    cdmw_ui::stable_ui_id("preset", &self.cdmw_morph_preset_name)
                ))
                .save_file()
        } else {
            dialog
                .set_title(crate::localization::tr("Load Morph preset"))
                .pick_file()
        };
        if let Some(path) = path {
            self.handle_actions(vec![UiAction::CdmwCommand {
                command: if save { "morph_export_preset" } else { "morph_import_preset" },
                arguments: json!({"path": path.to_string_lossy(), "name": self.cdmw_morph_preset_name}),
                label: if save { "Export morph preset" } else { "Load morph preset" },
            }]);
        }
    }

    fn choose_cdmw_refit_recipe(&mut self, save: bool) {
        let mut dialog = self
            .cdmw_file_dialog()
            .add_filter(crate::localization::tr("CDMW fitting setup"), &["json"]);
        if let Some(folder) = self
            .cdmw_state
            .get("morph_preset_directory")
            .and_then(Value::as_str)
        {
            dialog = dialog.set_directory(folder);
        }
        let path = if save {
            dialog
                .set_title(crate::localization::tr("Save fitting setup"))
                .set_file_name(format!(
                    "{}.json",
                    cdmw_ui::stable_ui_id("fitting", &self.cdmw_morph_preset_name)
                ))
                .save_file()
        } else {
            dialog
                .set_title(crate::localization::tr(
                    "Load fitting setup for the loaded meshes",
                ))
                .pick_file()
        };
        if let Some(path) = path {
            self.handle_actions(vec![UiAction::CdmwCommand {
                command: if save { "morph_export_recipe" } else { "morph_import_recipe" },
                arguments: json!({"path": path.to_string_lossy(), "name": self.cdmw_morph_preset_name}),
                label: if save { "Save fitting setup" } else { "Load fitting setup" },
            }]);
        }
    }

    fn choose_cdmw_refit_shape(&mut self, parts: Vec<u32>, islands: Vec<(u32, Vec<u32>)>) {
        if let Some(path) = self
            .cdmw_file_dialog()
            .set_title(crate::localization::tr(
                "Restore fitting shape from an unbaked PAC",
            ))
            .add_filter(crate::localization::tr("PAC model"), &["pac"])
            .pick_file()
        {
            let islands: Vec<_> = islands
                .into_iter()
                .map(|(part, faces)| json!({"submesh_index": part, "face_indices": faces}))
                .collect();
            self.handle_actions(vec![UiAction::CdmwCommand {
                command: "refit_restore_shape_preview",
                arguments: json!({"path": path.to_string_lossy(), "submesh_indices": parts, "islands": islands}),
                label: "Preview restored fitting shape",
            }]);
        }
    }

    fn choose_cdmw_refit_mesh(&mut self, role: &'static str) {
        self.handle_actions(vec![UiAction::CdmwCommand {
            command: "refit_choose_archive",
            arguments: json!({"role": role}),
            label: if role == "body" {
                "Load refit body"
            } else {
                "Load refit armor"
            },
        }]);
    }

    fn choose_cdmw_shader_texture(&mut self, part_ids: Value, controls: Value, parameter: String) {
        let picked = self.cdmw_shader_texture_pick.take().or_else(|| {
            self.cdmw_file_dialog()
                .set_title(crate::localization::tr("Choose a replacement texture"))
                .add_filter(
                    crate::localization::tr("Texture"),
                    &["dds", "png", "tga", "jpg", "jpeg", "bmp"],
                )
                .pick_file()
        });
        if let Some(path) = picked {
            self.cdmw_shader_texture_watch
                .retain(|watch| !(watch.part_ids == part_ids && watch.parameter == parameter));
            self.cdmw_shader_texture_watch.push(WatchedShaderTexture {
                part_ids: part_ids.clone(),
                parameter: parameter.clone(),
                path: path.clone(),
                stamp: file_stamp(&path),
                changed_at: None,
            });
            self.handle_actions(vec![cdmw_shader_texture_action(
                part_ids, controls, &parameter, &path,
            )]);
        }
    }

    /// Replacement textures whose file was saved again and has since rested.
    ///
    /// A watch ends when its parts no longer use that replacement (restored,
    /// undone or rejected). One reload at a time: the host is busy after each.
    fn due_cdmw_shader_texture_reloads(&mut self, now: std::time::Instant) -> Vec<UiAction> {
        if self.cdmw_shader_texture_watch.is_empty() || self.cdmw_busy() {
            return Vec::new();
        }
        let parts = self.cdmw_state["shader_controls"]["parts"]
            .as_array()
            .cloned()
            .unwrap_or_default();
        let mut actions = Vec::new();
        self.cdmw_shader_texture_watch.retain_mut(|watch| {
            let controls = parts
                .iter()
                .find(|row| {
                    watch
                        .part_ids
                        .as_array()
                        .is_some_and(|ids| ids.contains(&row["id"]))
                })
                .map(|row| row["shader_controls"].clone())
                .filter(|controls| controls["textures"][watch.parameter.as_str()].is_string());
            let Some(controls) = controls else {
                return false;
            };
            // An editor may remove the file for a moment while it saves.
            let Some(stamp) = file_stamp(&watch.path) else {
                return true;
            };
            if watch.stamp != Some(stamp) {
                watch.stamp = Some(stamp);
                watch.changed_at = Some(now);
            } else if actions.is_empty()
                && watch
                    .changed_at
                    .is_some_and(|at| now.duration_since(at) >= TEXTURE_RELOAD_SETTLE)
            {
                watch.changed_at = None;
                actions.push(cdmw_shader_texture_action(
                    watch.part_ids.clone(),
                    controls,
                    &watch.parameter,
                    &watch.path,
                ));
            }
            true
        });
        actions
    }

    fn cdmw_file_dialog(&self) -> rfd::FileDialog {
        let dialog = rfd::FileDialog::new();
        if let Some(window) = &self.window {
            dialog.set_parent(window.as_ref())
        } else {
            dialog
        }
    }

    fn browse_custom_hdri(&mut self) {
        if let Some(path) = self
            .cdmw_file_dialog()
            .set_title(crate::localization::tr(
                "Choose a Radiance HDRI (.hdr) file",
            ))
            .add_filter(crate::localization::tr("Radiance HDR"), &["hdr"])
            .pick_file()
        {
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
                    self.lighting_preset = cdmw_render_wgpu::LightingPreset::StudioFixed;
                    self.studio_look.environment = cdmw_render_wgpu::EnvironmentPreset::Custom;
                }
                Err(error) => {
                    self.custom_hdri_error = Some(error.to_string());
                }
            }
        } else {
            self.custom_hdri_path = Some(path.to_path_buf());
            self.custom_hdri_error = None;
            self.lighting_preset = cdmw_render_wgpu::LightingPreset::StudioFixed;
            self.studio_look.environment = cdmw_render_wgpu::EnvironmentPreset::Custom;
        }
    }

    fn clear_custom_hdri(&mut self) {
        self.custom_hdri_path = None;
        self.custom_hdri_preview = None;
        self.custom_hdri_error = None;
        if let Some(renderer) = &mut self.renderer {
            renderer.clear_custom_hdri();
        }
        if self.studio_look.environment == cdmw_render_wgpu::EnvironmentPreset::Custom {
            self.studio_look.environment = cdmw_render_wgpu::EnvironmentPreset::Studio;
        }
    }

    fn choose_cdmw_free_edit(&mut self) {
        if let Some(reason) = self.free_edit_refusal() {
            self.status = reason.to_owned();
            return;
        }
        if let Some(parent) = self
            .cdmw_file_dialog()
            .set_title(crate::localization::tr(
                "Choose the parent for a new Free Edit package",
            ))
            .pick_folder()
        {
            self.handle_actions(vec![UiAction::CdmwCommand {
                command: "configure_output_policy",
                arguments: json!({"policy": "free_edit_rebuild", "destination": parent.join("cdmw-rust-free-edit")}),
                label: "Configure Free Edit output",
            }]);
        }
    }

    fn run_topology(
        &mut self,
        label: &str,
        operation: impl FnOnce(
            &mut WorkingMesh,
            &std::collections::HashSet<cdmw_mesh::FaceHandle>,
        ) -> Result<(), cdmw_mesh::MeshError>,
    ) {
        let Some(mesh) = &mut self.mesh else {
            return;
        };
        let faces = mesh.selection.faces.clone();
        let before = mesh.clone();
        match operation(mesh, &faces).and_then(|()| self.history.commit(label, before, mesh)) {
            Ok(()) => self.status = format!("{label} committed as one undo entry"),
            Err(error) => self.status = error.to_string(),
        }
    }

    fn run_edge_topology(
        &mut self,
        label: &str,
        operation: impl FnOnce(
            &mut WorkingMesh,
            &std::collections::HashSet<cdmw_mesh::EdgeHandle>,
        ) -> Result<(), cdmw_mesh::MeshError>,
    ) {
        let Some(mesh) = &mut self.mesh else {
            return;
        };
        let edges = mesh.selection.edges.clone();
        let before = mesh.clone();
        match operation(mesh, &edges).and_then(|()| self.history.commit(label, before, mesh)) {
            Ok(()) => self.status = format!("{label} committed as one undo entry"),
            Err(error) => self.status = error.to_string(),
        }
    }

    fn ensure_deformation_reference(&mut self) {
        let Some(mesh) = self.mesh.as_ref() else {
            self.deformation_reference = None;
            return;
        };
        let needs_reset = self
            .deformation_reference
            .as_ref()
            .is_none_or(|reference| reference.mesh.topology_generation != mesh.topology_generation);
        if needs_reset {
            self.deformation_reference = Some(PersistentDeformationReference::new(mesh.clone()));
        }
    }

    fn publish_mesh_snapshot(&mut self) {
        if let Some(mesh) = &self.mesh {
            self.camera.retain_full_mesh_clip_extent(mesh);
        }
        self.reset_weapon_placement_request();
        self.cancel_pending_jiggle();
        self.cdmw_jiggle.preview.invalidate();
        self.hair.invalidate_scene();
        self.face_selection_overlay = None;
        self.invalidate_cdmw_refit_overlay();
        self.invalidate_cdmw_part_hover_overlay();
        self.cdmw_part_name_scroll = None;
        self.cdmw_rig.overlay_key = None;
        self.selected_counts_cache.set(None);
        if let Some(renderer) = &mut self.renderer {
            let _ = renderer.set_face_selection(&[], [0.0; 4]);
            let _ = renderer.set_preview_lines(&[]);
        }
        self.projection = None;
        self.ensure_deformation_reference();
        self.refresh_jiggle_regions();
        self.sync_island_visibility();
        self.refresh_cdmw_mesh_display();
    }

    fn update_viewport_rect(&mut self, rectangle: egui::Rect) {
        if self.viewport_rect == Some(rectangle) {
            return;
        }
        if self.viewport_rect.is_some()
            && (self.selection_gesture.is_some() || self.edit_gesture.is_some())
        {
            self.cancel_active_gesture("Viewport changed; active gesture cancelled");
        }
        let first_viewport = self.viewport_rect.is_none();
        self.viewport_rect = Some(rectangle);
        self.viewport_revision = self.viewport_revision.saturating_add(1);
        self.projection = None;
        if first_viewport && let Some(mesh) = &self.mesh {
            self.camera.frame_all_in_viewport(mesh, rectangle);
        }
        if first_viewport && !self.cdmw_reference_pieces.is_empty() {
            self.frame_item_set();
        }
        if self.mesh.is_some()
            && let Some(camera) = self.kept_camera.take()
        {
            // An edit in Browse's viewport keeps Browse's view over the first framing (P4 V3).
            self.camera.keep_orbit_of(&camera);
        }
    }

    fn ensure_projection(&mut self, rectangle: egui::Rect) -> bool {
        let visible_submeshes = self.cdmw_visible_submeshes();
        let Some(mesh) = &self.mesh else {
            self.projection = None;
            return false;
        };
        let matches = self.projection.as_ref().is_some_and(|projection| {
            visible_submeshes.as_ref().map_or_else(
                || projection.matches(mesh, &self.camera, rectangle, self.viewport_revision),
                |visible| {
                    projection.matches_for_submeshes(
                        mesh,
                        &self.camera,
                        rectangle,
                        self.viewport_revision,
                        visible,
                    )
                },
            )
        });
        if !matches {
            self.projection = Some(visible_submeshes.as_ref().map_or_else(
                || ViewportProjection::build(mesh, &self.camera, rectangle, self.viewport_revision),
                |visible| {
                    ViewportProjection::build_for_submeshes(
                        mesh,
                        &self.camera,
                        rectangle,
                        self.viewport_revision,
                        visible,
                    )
                },
            ));
        }
        true
    }

    fn capture_viewport_pointer_event(&mut self, event: &WindowEvent, scale_factor: f64) -> bool {
        match event {
            WindowEvent::ModifiersChanged(modifiers) => {
                let state = modifiers.state();
                self.raw_modifiers = egui::Modifiers {
                    alt: state.alt_key(),
                    ctrl: state.control_key(),
                    shift: state.shift_key(),
                    mac_cmd: false,
                    command: state.control_key(),
                };
                false
            }
            WindowEvent::CursorMoved { position, .. } => {
                let scale = scale_factor.max(1.0e-6) as f32;
                let next = Vec2::new(position.x as f32 / scale, position.y as f32 / scale);
                let delta = self
                    .raw_pointer_position
                    .map_or(Vec2::ZERO, |previous| next - previous);
                self.raw_pointer_position = Some(next);
                let mut captured = false;
                if self.raw_primary_captured {
                    if self.hair.active()
                        || self.viewport_tool == ViewportTool::Select
                            && matches!(
                                self.selection_tool,
                                SelectionTool::Lasso | SelectionTool::Brush
                            )
                    {
                        self.pointer_events.push_primary_path_point(next);
                    } else {
                        self.pointer_events
                            .push(ViewportPointerEvent::PrimaryMoved(next));
                    }
                    captured = true;
                }
                if self.raw_orbit_captured && delta != Vec2::ZERO {
                    self.pointer_events.push(ViewportPointerEvent::Orbit(delta));
                    captured = true;
                }
                if self.raw_pan_captured && delta != Vec2::ZERO {
                    self.pointer_events.push(ViewportPointerEvent::Pan(delta));
                    captured = true;
                }
                captured
            }
            WindowEvent::MouseInput { state, button, .. } => {
                let Some(point) = self.raw_pointer_position else {
                    return false;
                };
                let screen_point = egui::pos2(point.x, point.y);
                // Raw window events arrive before egui dispatch. A popup over
                // the viewport owns its clicks, including status Details/Copy.
                let over_popup = self
                    .egui_context
                    .layer_id_at(screen_point)
                    .is_some_and(|layer| layer.order >= egui::Order::Foreground);
                let inside = self
                    .viewport_rect
                    .is_some_and(|rectangle| rectangle.contains(screen_point))
                    && !over_popup;
                match (state, button) {
                    (ElementState::Pressed, MouseButton::Left) if inside => {
                        self.raw_primary_captured = true;
                        self.primary_press_modifiers = self.raw_modifiers;
                        self.pointer_events
                            .push(ViewportPointerEvent::PrimaryPressed(point));
                        true
                    }
                    (ElementState::Released, MouseButton::Left) if self.raw_primary_captured => {
                        self.raw_primary_captured = false;
                        self.pointer_events
                            .push(ViewportPointerEvent::PrimaryReleased(point));
                        true
                    }
                    (ElementState::Pressed, MouseButton::Right) if inside => {
                        self.raw_orbit_captured = true;
                        true
                    }
                    (ElementState::Released, MouseButton::Right) if self.raw_orbit_captured => {
                        self.raw_orbit_captured = false;
                        true
                    }
                    (ElementState::Pressed, MouseButton::Middle) if inside => {
                        self.raw_pan_captured = true;
                        true
                    }
                    (ElementState::Released, MouseButton::Middle) if self.raw_pan_captured => {
                        self.raw_pan_captured = false;
                        true
                    }
                    _ => false,
                }
            }
            _ => false,
        }
    }

    fn handle_viewport_input(
        &mut self,
        ui: &egui::Ui,
        rectangle: egui::Rect,
        response: &egui::Response,
    ) {
        if self.handle_hair_input(ui, rectangle) {
            return;
        }
        if ui.input(|input| input.key_pressed(egui::Key::Escape))
            && !self.cancel_active_gesture("Gesture cancelled")
            && ui.memory(|memory| memory.focused().is_none())
            && !self.popup_open_at_frame_start
            && !egui::Popup::is_any_open(ui.ctx())
            && !cdmw_ui::cdmw_escape_closes_a_panel(ui.ctx())
            && self.mesh.as_ref().is_some_and(|mesh| {
                let selection = &mesh.selection;
                !(selection.vertices.is_empty()
                    && selection.edges.is_empty()
                    && selection.faces.is_empty()
                    && selection.submeshes.is_empty())
            })
        {
            // Nothing to cancel: Esc clears the selection, as Clear Selection does
            // (Fredric's rule for a set: nothing stays selected unless clicked).
            self.pending_host_commands
                .push("session.clear_selection".to_owned());
        }

        let geometry_before = self.mesh.as_ref().map(|mesh| mesh.geometry_revision);
        let edit_gesture_before = self.edit_gesture.is_some();
        self.cdmw_pbr_paint.alt_eyedropper = ui.input(|input| input.modifiers.alt);
        let pointer_events = self.pointer_events.drain().collect::<Vec<_>>();
        for event in pointer_events {
            if self.handle_camera_navigator_pointer(&event, rectangle) {
                continue;
            }
            if self.handle_weapon_pointer(&event, rectangle) {
                continue;
            }
            if self.handle_jiggle_pointer(&event, rectangle) {
                continue;
            }
            if self.handle_rig_pick_pointer(&event, rectangle) {
                continue;
            }
            if self.handle_pbr_paint_pointer(&event, rectangle) {
                continue;
            }
            if self.handle_cdmw_tattoo_pointer(&event, rectangle) {
                continue;
            }
            match event {
                ViewportPointerEvent::PrimaryPressed(point) => {
                    self.begin_primary_gesture(rectangle, point);
                }
                ViewportPointerEvent::PrimaryMoved(point) => {
                    if self.selection_gesture.is_some() || self.edit_gesture.is_some() {
                        self.update_primary_gesture(rectangle, point, false);
                    }
                }
                ViewportPointerEvent::PrimaryReleased(point) => {
                    if self.selection_gesture.is_some() || self.edit_gesture.is_some() {
                        self.update_primary_gesture(rectangle, point, true);
                        self.finish_primary_gesture();
                    }
                }
                ViewportPointerEvent::Orbit(delta) => {
                    self.cancel_active_gesture("Camera orbit took pointer ownership");
                    self.camera.orbit(delta);
                    self.projection = None;
                    self.status = "Camera orbit · release RMB to finish".to_owned();
                }
                ViewportPointerEvent::Pan(delta) => {
                    self.cancel_active_gesture("Camera pan took pointer ownership");
                    self.camera.pan(delta, rectangle);
                    self.projection = None;
                    self.status = "Camera pan · release MMB to finish".to_owned();
                }
            }
        }
        let geometry_after = self.mesh.as_ref().map(|mesh| mesh.geometry_revision);
        let edit_gesture_finished = edit_gesture_before && self.edit_gesture.is_none();
        if geometry_before != geometry_after || edit_gesture_finished {
            self.publish_mesh_snapshot();
        }

        if response.hovered() && !self.viewport_shading_hud.pointer_over_hud(ui.ctx()) {
            // Scroll smoothing can continue after the pointer leaves a tool
            // panel. Only a wheel event over this viewport owns camera input.
            let input_options = ui.ctx().options(|options| options.input_options);
            let wheel = ui.input(|input| {
                input.raw.events.iter().fold(0.0, |total, event| {
                    let egui::Event::MouseWheel {
                        unit,
                        delta,
                        phase: egui::TouchPhase::Move,
                        modifiers,
                    } = event
                    else {
                        return total;
                    };
                    if modifiers.matches_any(input_options.zoom_modifier)
                        || modifiers.matches_any(input_options.horizontal_scroll_modifier)
                    {
                        return total;
                    }
                    let scale = match unit {
                        egui::MouseWheelUnit::Point => 1.0,
                        egui::MouseWheelUnit::Line => input_options.line_scroll_speed,
                        egui::MouseWheelUnit::Page => input.viewport_rect().height(),
                    };
                    total + delta.y * scale
                })
            });
            if wheel.abs() > f32::EPSILON {
                self.cancel_active_gesture("Camera zoom took pointer ownership");
                if let Some(point) = response.hover_pos() {
                    self.camera
                        .zoom_at(wheel, Vec2::new(point.x, point.y), rectangle);
                }
                self.projection = None;
                self.status = "Camera zoom".to_owned();
            }
            // The Mesh Editor routes F through its rebindable keymap instead.
            if !self.shortcuts_live
                && ui.input(|input| input.key_pressed(egui::Key::F))
                && let Some(mesh) = &self.mesh
            {
                if mesh.selected_vertex_scope().is_empty() {
                    self.camera.frame_all_in_viewport(mesh, rectangle);
                } else {
                    self.camera.frame_selected_in_viewport(mesh, rectangle);
                }
                self.projection = None;
            }
        }

        // Raw viewport pointer events already request a redraw. Keeping a gesture open does not
        // animate anything by itself, so an unconditional repaint loop only competes with brush
        // projection and GPU uploads while the pointer is stationary.
    }

    fn begin_primary_gesture(&mut self, rectangle: egui::Rect, point: Vec2) {
        if self.cdmw_jiggle.preview.scene.is_some() {
            self.status = "Reset motion preview before editing the surface.".to_owned();
            return;
        }
        if self.mesh.is_none() || self.selection_gesture.is_some() || self.edit_gesture.is_some() {
            return;
        }
        if self.cdmw_morph_comparison_active() && self.viewport_tool != ViewportTool::Select {
            self.status = "Showing the fit without saved corrections. Turn corrections back on to continue editing or finish.".to_owned();
            return;
        }
        if self.cdmw_mode() && (self.cdmw_busy() || self.cdmw_orbit_mode) {
            self.status = if self.cdmw_busy() {
                "The current shadow operation must finish before another gesture starts".to_owned()
            } else {
                "Choose Select, Move, Rotate, Scale, Grab, Smooth, Inflate, or Pinch to edit"
                    .to_owned()
            };
            return;
        }
        if self.viewport_tool == ViewportTool::Bend {
            self.begin_bend_gesture(rectangle, point);
            return;
        }
        if self.viewport_tool == ViewportTool::Select {
            if !self.ensure_projection(rectangle) {
                return;
            }
            let started = Instant::now();
            let brush_op = self.cloth_brush_value().is_some()
                || self.rig_brush_stroke().is_some()
                || self.cloth_pin_brush_value().is_some();
            let operation = if brush_op {
                SelectionOperation::Replace
            } else {
                self.held_selection_operation()
            };
            let Some(mesh) = &mut self.mesh else {
                return;
            };
            let mut gesture = SelectionGesture::new(
                mesh,
                self.selection_tool,
                self.selection_domain,
                operation,
                self.selection_visible_only,
                point,
                self.brush_radius,
            );
            let result = self.projection.as_ref().map_or(
                Err(cdmw_interaction::InteractionError::InvalidTransition),
                |projection| gesture.update(mesh, &projection.interaction, point),
            );
            let elapsed_ms = started.elapsed().as_secs_f64() * 1_000.0;
            self.last_selection_ms = Some(elapsed_ms);
            self.last_selection_stats = gesture.last_query_stats();
            push_latency_sample(&mut self.selection_latency_ms, elapsed_ms);
            match result {
                Ok(()) => {
                    self.selection_gesture = Some(gesture);
                    self.status = if operation == self.selection_operation {
                        format!(
                            "{} selection preview · release to commit · Esc cancels",
                            self.selection_tool.label()
                        )
                    } else {
                        format!(
                            "{} selection preview ({operation:?} while held) · release to commit · Esc cancels",
                            self.selection_tool.label()
                        )
                    };
                }
                Err(error) => self.status = format!("Selection failed: {error}"),
            }
            return;
        }

        let is_sculpt = self.viewport_tool.sculpt_tool().is_some();
        if is_sculpt && !self.ensure_projection(rectangle) {
            return;
        }
        self.ensure_deformation_reference();
        let Some(mesh) = &self.mesh else {
            return;
        };
        let selected_handles = mesh.selected_vertex_scope();
        let pivot = OrbitCamera::selected_center(mesh).unwrap_or_else(|| self.camera.target());
        let mut symmetry_map = SculptSymmetryMap::build(mesh, SculptSymmetry::Off);
        let mut symmetry_primary_weights = HashMap::new();
        let mut symmetry_mirrored_weights = HashMap::new();
        let mut symmetry_plane_weights = HashMap::new();
        let (axis, handles, sculpt_weights) = if matches!(
            self.viewport_tool,
            ViewportTool::Move | ViewportTool::Rotate | ViewportTool::Scale
        ) {
            if selected_handles.is_empty() {
                self.status =
                    "Select vertices, edges, faces, or Parts before transforming".to_owned();
                return;
            }
            let Some(axis) = self.hit_test_gizmo(self.viewport_tool, point, pivot, rectangle)
            else {
                self.status = "Drag a visible gizmo axis, ring, or center handle".to_owned();
                return;
            };
            (axis, selected_handles, Default::default())
        } else {
            symmetry_map = SculptSymmetryMap::build(mesh, self.sculpt_symmetry);
            let source_weights = self
                .projection
                .as_ref()
                .and_then(|projection| {
                    if self.sculpt_symmetry == SculptSymmetry::Off {
                        brush_vertex_weights(
                            mesh,
                            projection,
                            point,
                            self.brush_radius,
                            true,
                            self.brush_falloff,
                        )
                    } else {
                        brush_vertex_weights_unclipped(
                            projection,
                            point,
                            self.brush_radius,
                            true,
                            self.brush_falloff,
                        )
                    }
                    .ok()
                })
                .unwrap_or_default();
            let expanded = symmetry_map.expand_weights(mesh, &source_weights);
            symmetry_primary_weights = expanded.primary;
            symmetry_mirrored_weights = expanded.mirrored;
            symmetry_plane_weights = expanded.plane;
            let sculpt_weights = expanded.combined;
            let handles = sculpt_weights
                .keys()
                .copied()
                .collect::<std::collections::HashSet<_>>();
            if handles.is_empty() {
                self.status = if self.sculpt_symmetry == SculptSymmetry::Off {
                    "The sculpt brush has no eligible vertices here".to_owned()
                } else {
                    format!(
                        "{} symmetry has no paired eligible vertices here · {} unmatched vertices remain untouched",
                        self.sculpt_symmetry.label(),
                        symmetry_map.unmatched_vertices()
                    )
                };
                return;
            }
            (GizmoAxis::Free, handles, sculpt_weights)
        };
        let symmetry_status = if self.sculpt_symmetry != SculptSymmetry::Off
            && self.viewport_tool.sculpt_tool().is_some()
        {
            format!(
                " · {} symmetry: {} mirrored, {} on plane, {} unmatched untouched",
                self.sculpt_symmetry.label(),
                symmetry_map.paired_vertices(),
                symmetry_map.plane_vertices(),
                symmetry_map.unmatched_vertices()
            )
        } else {
            String::new()
        };
        let pivot = center_of_handles(mesh, &handles).unwrap_or(pivot);
        let gesture_id = match self.operator.begin(mesh, self.viewport_tool.label()) {
            Ok(gesture_id) => gesture_id,
            Err(error) => {
                self.status = format!("Could not start tool: {error}");
                return;
            }
        };
        self.edit_gesture = Some(EditGesture {
            gesture_id,
            tool: self.viewport_tool,
            axis,
            handles,
            sculpt_weights,
            symmetry_map,
            symmetry_primary_weights,
            symmetry_mirrored_weights,
            symmetry_plane_weights,
            pivot,
            last_pointer: point,
            last_sample: point,
            start_pointer: point,
            bend: None,
        });
        if self.viewport_tool.sculpt_tool().is_some() && self.viewport_tool != ViewportTool::Grab {
            self.update_edit_gesture(rectangle, point, true);
            if self.edit_gesture.is_none() {
                return;
            }
        }
        self.status = format!(
            "{} preview · release to commit · Esc cancels{}",
            self.viewport_tool.label(),
            symmetry_status
        );
    }

    fn update_primary_gesture(&mut self, rectangle: egui::Rect, point: Vec2, terminal: bool) {
        if self.selection_gesture.is_some() {
            if !self.ensure_projection(rectangle) {
                return;
            }
            let started = Instant::now();
            let Some(mut gesture) = self.selection_gesture.take() else {
                return;
            };
            let defer_query = matches!(
                gesture.tool,
                SelectionTool::Rectangle | SelectionTool::Lasso
            ) && !terminal;
            let result = if defer_query {
                gesture.record_point(point);
                Ok(())
            } else {
                match (&mut self.mesh, &self.projection) {
                    (Some(mesh), Some(projection)) => {
                        gesture.update(mesh, &projection.interaction, point)
                    }
                    _ => Err(cdmw_interaction::InteractionError::InvalidTransition),
                }
            };
            let elapsed_ms = started.elapsed().as_secs_f64() * 1_000.0;
            self.last_selection_ms = Some(elapsed_ms);
            self.last_selection_stats = gesture.last_query_stats();
            push_latency_sample(&mut self.selection_latency_ms, elapsed_ms);
            if let Err(error) = result {
                if let Some(mesh) = &mut self.mesh {
                    gesture.cancel(mesh);
                }
                self.status = format!("Selection cancelled: {error}");
            } else {
                self.selection_gesture = Some(gesture);
            }
        } else if self.edit_gesture.is_some() {
            self.update_edit_gesture(rectangle, point, false);
        }
    }

    fn update_edit_gesture(&mut self, rectangle: egui::Rect, point: Vec2, force: bool) {
        let Some(current) = &self.edit_gesture else {
            return;
        };
        if current.tool.sculpt_tool().is_some() && current.tool != ViewportTool::Grab {
            self.ensure_projection(rectangle);
        }
        let Some(mut gesture) = self.edit_gesture.take() else {
            return;
        };
        let screen_delta = point - gesture.last_pointer;
        let sample_delta = point - gesture.last_sample;
        if !force && screen_delta.length_squared() < 0.25 && sample_delta.length_squared() < 4.0 {
            self.edit_gesture = Some(gesture);
            return;
        }
        let started = Instant::now();
        let result: Result<(), cdmw_interaction::InteractionError> = (|| {
            let mesh = self
                .mesh
                .as_mut()
                .ok_or(cdmw_interaction::InteractionError::InvalidTransition)?;
            match gesture.tool {
                ViewportTool::Bend => {
                    let delta = self
                        .camera
                        .screen_delta_to_world(point - gesture.start_pointer, rectangle);
                    self.operator.bend(
                        mesh,
                        gesture.gesture_id,
                        gesture
                            .bend
                            .as_ref()
                            .ok_or(cdmw_interaction::InteractionError::InvalidTransition)?,
                        delta,
                    )
                }
                ViewportTool::Move => {
                    let delta = if gesture.axis == GizmoAxis::Free {
                        self.camera.screen_delta_to_world(screen_delta, rectangle)
                    } else {
                        self.camera.axis_drag_delta(
                            gesture.axis.vector(&self.camera),
                            gesture.pivot,
                            screen_delta,
                            rectangle,
                        )
                    };
                    self.operator
                        .translate(mesh, gesture.gesture_id, &gesture.handles, delta)
                }
                ViewportTool::Rotate => {
                    let axis = if gesture.axis == GizmoAxis::Free {
                        self.camera.forward()
                    } else {
                        gesture.axis.vector(&self.camera)
                    };
                    let angle = self.camera.project(gesture.pivot, rectangle).map_or(
                        (screen_delta.x - screen_delta.y) * 0.008,
                        |center| {
                            signed_screen_angle(
                                gesture.last_pointer - center.screen,
                                point - center.screen,
                            )
                        },
                    );
                    self.operator.rotate(
                        mesh,
                        gesture.gesture_id,
                        &gesture.handles,
                        gesture.pivot,
                        Quat::from_axis_angle(axis.normalize_or_zero(), angle),
                    )
                }
                ViewportTool::Scale => {
                    let factor = ((screen_delta.x - screen_delta.y) * 0.01)
                        .exp()
                        .clamp(0.2, 5.0);
                    let scale = match gesture.axis {
                        GizmoAxis::X => Vec3::new(factor, 1.0, 1.0),
                        GizmoAxis::Y => Vec3::new(1.0, factor, 1.0),
                        GizmoAxis::Z => Vec3::new(1.0, 1.0, factor),
                        _ => Vec3::splat(factor),
                    };
                    self.operator.scale(
                        mesh,
                        gesture.gesture_id,
                        &gesture.handles,
                        gesture.pivot,
                        scale,
                    )
                }
                ViewportTool::Grab => {
                    let delta = self.camera.screen_delta_to_world(screen_delta, rectangle);
                    if gesture.symmetry_map.mode == SculptSymmetry::Off {
                        self.operator.sculpt_weighted(
                            mesh,
                            gesture.gesture_id,
                            cdmw_interaction::SculptTool::Grab,
                            &gesture.sculpt_weights,
                            gesture.pivot,
                            delta,
                            1.0,
                        )
                    } else {
                        sculpt_weighted_if_any(
                            &self.operator,
                            mesh,
                            gesture.gesture_id,
                            cdmw_interaction::SculptTool::Grab,
                            &gesture.symmetry_primary_weights,
                            gesture.pivot,
                            delta,
                            1.0,
                        )?;
                        sculpt_weighted_if_any(
                            &self.operator,
                            mesh,
                            gesture.gesture_id,
                            cdmw_interaction::SculptTool::Grab,
                            &gesture.symmetry_mirrored_weights,
                            gesture.symmetry_map.mode.reflect_point(gesture.pivot),
                            gesture.symmetry_map.mode.reflect_point(delta),
                            1.0,
                        )?;
                        sculpt_weighted_if_any(
                            &self.operator,
                            mesh,
                            gesture.gesture_id,
                            cdmw_interaction::SculptTool::Grab,
                            &gesture.symmetry_plane_weights,
                            gesture.symmetry_map.mode.plane_vector(gesture.pivot),
                            gesture.symmetry_map.mode.plane_vector(delta),
                            1.0,
                        )?;
                        Ok(())
                    }
                }
                ViewportTool::Smooth | ViewportTool::Inflate | ViewportTool::Pinch => {
                    if let Some(projection) = &self.projection {
                        let source_weights = if gesture.symmetry_map.mode == SculptSymmetry::Off {
                            brush_vertex_weights(
                                mesh,
                                projection,
                                point,
                                self.brush_radius,
                                true,
                                self.brush_falloff,
                            )
                        } else {
                            brush_vertex_weights_unclipped(
                                projection,
                                point,
                                self.brush_radius,
                                true,
                                self.brush_falloff,
                            )
                        }?;
                        let expanded = gesture.symmetry_map.expand_weights(mesh, &source_weights);
                        // Leaving the editable surface during an otherwise valid stroke is a
                        // normal no-hit sample, not malformed pointer input. Keep every prior
                        // deformation in this gesture and wait for the next eligible sample.
                        if expanded.combined.is_empty() {
                            return Ok(());
                        }
                        gesture.sculpt_weights = expanded.combined;
                        gesture.symmetry_primary_weights = expanded.primary;
                        gesture.symmetry_mirrored_weights = expanded.mirrored;
                        gesture.symmetry_plane_weights = expanded.plane;
                        gesture.handles = gesture.sculpt_weights.keys().copied().collect();
                    }
                    gesture.pivot = center_of_handles(mesh, &gesture.handles)
                        .ok_or(cdmw_interaction::InteractionError::InvalidShape)?;
                    if gesture.tool == ViewportTool::Pinch {
                        gesture.pivot = self
                            .camera
                            .point_on_view_plane(point, gesture.pivot, rectangle)
                            .ok_or(cdmw_interaction::InteractionError::InvalidShape)?;
                    }
                    let tool = gesture
                        .tool
                        .sculpt_tool()
                        .ok_or(cdmw_interaction::InteractionError::InvalidTransition)?;
                    let strength = match tool {
                        cdmw_interaction::SculptTool::Inflate => {
                            self.brush_strength * self.camera.world_units_per_pixel(rectangle) * 8.0
                        }
                        cdmw_interaction::SculptTool::Smooth => self.brush_strength * 0.35,
                        cdmw_interaction::SculptTool::Pinch => self.brush_strength * 0.12,
                        cdmw_interaction::SculptTool::Grab => 1.0,
                    };
                    let passes = if tool == cdmw_interaction::SculptTool::Smooth {
                        self.smooth_iterations
                    } else {
                        1
                    };
                    for _ in 0..passes {
                        if tool == cdmw_interaction::SculptTool::Pinch
                            && gesture.symmetry_map.mode != SculptSymmetry::Off
                        {
                            sculpt_weighted_if_any(
                                &self.operator,
                                mesh,
                                gesture.gesture_id,
                                tool,
                                &gesture.symmetry_primary_weights,
                                gesture.pivot,
                                Vec3::ZERO,
                                strength,
                            )?;
                            sculpt_weighted_if_any(
                                &self.operator,
                                mesh,
                                gesture.gesture_id,
                                tool,
                                &gesture.symmetry_mirrored_weights,
                                gesture.symmetry_map.mode.reflect_point(gesture.pivot),
                                Vec3::ZERO,
                                strength,
                            )?;
                            sculpt_weighted_if_any(
                                &self.operator,
                                mesh,
                                gesture.gesture_id,
                                tool,
                                &gesture.symmetry_plane_weights,
                                gesture.symmetry_map.mode.plane_vector(gesture.pivot),
                                Vec3::ZERO,
                                strength,
                            )?;
                        } else {
                            self.operator.sculpt_weighted(
                                mesh,
                                gesture.gesture_id,
                                tool,
                                &gesture.sculpt_weights,
                                gesture.pivot,
                                Vec3::ZERO,
                                strength,
                            )?;
                        }
                    }
                    Ok(())
                }
                ViewportTool::Select => Err(cdmw_interaction::InteractionError::InvalidTransition),
            }
        })();
        let elapsed_ms = started.elapsed().as_secs_f64() * 1_000.0;
        self.last_edit_ms = Some(elapsed_ms);
        push_latency_sample(&mut self.edit_latency_ms, elapsed_ms);
        match result {
            Ok(()) => {
                gesture.last_pointer = point;
                gesture.last_sample = point;
                self.edit_gesture = Some(gesture);
                self.projection = None;
            }
            Err(error) => {
                self.edit_gesture = Some(gesture);
                self.cancel_active_gesture(format!("Tool failed and was rolled back: {error}"));
            }
        }
    }

    fn finish_primary_gesture(&mut self) {
        let mut cdmw_transaction = None;
        if let Some(gesture) = self.selection_gesture.take() {
            let brush_touched = gesture.touched_vertices();
            let brush_op = self.cloth_brush_value().is_some()
                || self.rig_brush_stroke().is_some()
                || self.cloth_pin_brush_value().is_some();
            let result = self
                .mesh
                .as_ref()
                .map_or(Ok(false), |mesh| gesture.commit(mesh, &mut self.history));
            self.status = match result {
                Ok(true) => {
                    let label = format!("{} selection", self.selection_tool.label());
                    cdmw_transaction = Some(CdmwLocalEdit::Selection(label));
                    format!(
                        "{} selection committed as one undo entry",
                        self.selection_tool.label()
                    )
                }
                Ok(false) => {
                    if brush_touched && brush_op {
                        cdmw_transaction = Some(CdmwLocalEdit::Selection(format!(
                            "{} selection",
                            self.selection_tool.label()
                        )));
                    }
                    "Selection gesture made no change".to_owned()
                }
                Err(error) => format!("Selection commit failed: {error}"),
            };
        }
        if let Some(gesture) = self.edit_gesture.take() {
            let changed = self
                .mesh
                .as_ref()
                .ok_or(cdmw_interaction::InteractionError::InvalidTransition)
                .and_then(|mesh| self.operator.changed_vertices(mesh, gesture.gesture_id));
            let changed = match changed {
                Ok(changed) => changed,
                Err(error) => {
                    self.edit_gesture = Some(gesture);
                    self.cancel_active_gesture(format!(
                        "Could not capture edit; rolled back: {error}"
                    ));
                    return;
                }
            };
            if changed.is_empty() && gesture.tool == ViewportTool::Bend {
                self.edit_gesture = Some(gesture);
                self.cancel_active_gesture("Bend made no change");
                return;
            }
            let result = self.mesh.as_mut().map_or(
                Err(cdmw_interaction::InteractionError::InvalidTransition),
                |mesh| {
                    self.operator
                        .confirm(mesh, &mut self.history, gesture.gesture_id)
                },
            );
            let geometry_committed = result.is_ok();
            self.status = match result {
                Ok(()) => {
                    if gesture.tool == ViewportTool::Bend
                        && let (Some(anchor), Some(mesh)) = (&mut self.bend_anchor, &self.mesh)
                    {
                        anchor.accept_geometry(mesh);
                    }
                    cdmw_transaction = Some(CdmwLocalEdit::VertexGeometry(
                        gesture.tool.label().to_owned(),
                        changed,
                    ));
                    format!("{} committed as one undo entry", gesture.tool.label())
                }
                Err(error) => format!("Tool commit failed: {error}"),
            };
            if geometry_committed {
                self.sync_pbr_paint_mesh_geometry();
            }
        }
        if self.cdmw_mode()
            && let Some(label) = cdmw_transaction
        {
            // With the cloth brush, a finished stroke paints instead of only selecting.
            if matches!(label, CdmwLocalEdit::Selection(_))
                && let Some(value) = self.cloth_brush_value()
            {
                self.submit_cloth_brush_stroke(value);
            } else if matches!(label, CdmwLocalEdit::Selection(_))
                && let Some(arguments) = self.rig_brush_stroke()
            {
                self.submit_rig_brush_stroke(arguments);
            } else if matches!(label, CdmwLocalEdit::Selection(_))
                && let Some(pinned) = self.cloth_pin_brush_value()
            {
                self.submit_cloth_pin_stroke(pinned);
            } else {
                self.submit_cdmw_local_edit(label);
            }
        }
    }

    /// Cancels the drag, stroke or selection gesture in progress; true when there was one.
    fn cancel_active_gesture(&mut self, reason: impl Into<String>) -> bool {
        self.cancel_weapon_drag();
        self.cdmw_jiggle.preview.manual_drag = None;
        let had_navigator = self.camera_navigator_drag.take().is_some();
        let reason = reason.into();
        let had_pbr = self.cdmw_pbr_paint.stroke_in_flight || self.cdmw_pbr_paint.uv_drag_active;
        self.cancel_pbr_paint_live_stroke();
        let had_tattoo = self.cancel_cdmw_tattoo_gesture();
        let mut cancelled =
            self.cancel_hair_stroke() || had_pbr || had_navigator || had_tattoo;
        if let Some(gesture) = self.selection_gesture.take()
            && let Some(mesh) = &mut self.mesh
        {
            gesture.cancel(mesh);
            cancelled = true;
        }
        if let Some(gesture) = self.edit_gesture.take()
            && let Some(mesh) = &mut self.mesh
        {
            if let Err(error) = self.operator.cancel(mesh, gesture.gesture_id) {
                self.status = format!("Gesture rollback failed: {error}");
                return true;
            }
            cancelled = true;
        }
        if cancelled {
            self.status = reason;
            self.publish_mesh_snapshot();
        }
        cancelled
    }

    fn refresh_face_selection_overlay(&mut self) {
        // The fill tints the very surface a material edit is judged on.
        let inspecting =
            self.cdmw_shader_panel_shown.replace(false) && self.material_inspection.hide_selection;
        if self.cdmw_jiggle.region_colours.is_some()
            || inspecting
            || self.selection_highlight_hidden
        {
            self.face_selection_overlay = None;
            if let Some(renderer) = &mut self.renderer {
                let _ = renderer.set_face_selection(&[], [0.0; 4]);
            }
            return;
        }
        let visible = self.cdmw_visible_submeshes();
        let mut colour = renderer_colour(self.overlay_selection_colour);
        colour[3] = 72.0 / 255.0;
        let Some(mesh) = &self.mesh else {
            self.face_selection_overlay = None;
            if let Some(renderer) = &mut self.renderer {
                let _ = renderer.set_face_selection(&[], colour);
            }
            return;
        };
        if self
            .face_selection_overlay
            .as_ref()
            .is_none_or(|overlay| !overlay.matches(mesh, &visible, colour))
        {
            self.face_selection_overlay = Some(FaceSelectionOverlay::build(mesh, visible, colour));
        }
        if let (Some(renderer), Some(overlay)) =
            (&mut self.renderer, &mut self.face_selection_overlay)
        {
            renderer.set_face_selection_xray(
                !self.selection_visible_only || self.view_mode == ViewMode::XRay,
            );
            if !overlay.uploaded {
                match renderer.set_face_selection(&overlay.positions, colour) {
                    Ok(()) => overlay.uploaded = true,
                    Err(error) => self.status = format!("Selection highlight failed: {error}"),
                }
            }
        }
    }

    fn paint_viewport_overlay(&mut self, ui: &egui::Ui, rectangle: egui::Rect) {
        if !self.cdmw_shader_texture_watch.is_empty() {
            let reloads = self.due_cdmw_shader_texture_reloads(std::time::Instant::now());
            if !reloads.is_empty() {
                self.handle_actions(reloads);
            }
            // Keep checking while the window is otherwise idle.
            ui.ctx()
                .request_repaint_after(std::time::Duration::from_millis(500));
        }
        if let Some(renderer) = &mut self.renderer {
            let inspection = &self.material_inspection;
            renderer.set_material_inspection(
                inspection
                    .light
                    .map(|direction| (direction, inspection.light_strength)),
                inspection.veil_screen.spacing_factor(),
            );
        }
        self.refresh_cdmw_refit_overlay();
        self.refresh_cdmw_part_hover_overlay();
        self.refresh_face_selection_overlay();
        // Face highlights use GPU depth; a CPU projection is only needed for vertex/edge
        // markers and actual picking, never for ordinary camera navigation or face display.
        if self.mesh.as_ref().is_none_or(|mesh| {
            mesh.selection.vertices.is_empty() && mesh.selection.edges.is_empty()
        }) {
            self.paint_active_shape(ui);
            self.paint_gizmo(ui, rectangle);
            self.paint_camera_navigator(ui, rectangle);
            return;
        }
        if !self.ensure_projection(rectangle) {
            self.paint_camera_navigator(ui, rectangle);
            return;
        }
        let (Some(mesh), Some(projection)) = (&self.mesh, &self.projection) else {
            self.paint_camera_navigator(ui, rectangle);
            return;
        };
        let painter = ui.painter();
        // Wireframe and point display are rendered by the depth-tested wgpu pipelines. Painting
        // the same base geometry again in egui made every rear edge/vertex look permanently
        // X-rayed. Egui owns the vertex/edge markers and gesture guides.
        let selection_xray = !self.selection_visible_only || self.view_mode == ViewMode::XRay;
        let mut depth_visible = Selection::default();
        if !selection_xray {
            let query_domain = |domain| {
                query_selection(
                    &projection.interaction,
                    &SelectionQuery {
                        domain,
                        operation: SelectionOperation::Replace,
                        visible_only: true,
                        shape: SelectionShape::Rectangle {
                            minimum: Vec2::new(rectangle.left(), rectangle.top()),
                            maximum: Vec2::new(rectangle.right(), rectangle.bottom()),
                        },
                        geometry_revision: projection.interaction.geometry_revision,
                        topology_generation: projection.interaction.topology_generation,
                        camera_revision: projection.interaction.camera_revision,
                        viewport_revision: projection.interaction.viewport_revision,
                    },
                )
                .unwrap_or_default()
            };
            if !mesh.selection.vertices.is_empty() {
                depth_visible.vertices = query_domain(SelectionDomain::Vertex).vertices;
            }
            if !mesh.selection.edges.is_empty() {
                depth_visible.edges = query_domain(SelectionDomain::Edge).edges;
            }
        }
        for handle in mesh
            .selection
            .vertices
            .iter()
            .filter(|handle| selection_xray || depth_visible.vertices.contains(handle))
        {
            if let Some(projected) = projection.vertices.get(handle) {
                painter.circle_filled(
                    egui::pos2(projected.screen.x, projected.screen.y),
                    (self.overlay_vertex_size + 1.5).max(2.0),
                    self.overlay_selection_colour,
                );
            }
        }
        for handle in mesh
            .selection
            .edges
            .iter()
            .filter(|handle| selection_xray || depth_visible.edges.contains(handle))
        {
            if let Some(edge) = mesh.edge(*handle)
                && let (Some(first), Some(second)) = (
                    projection.vertices.get(&edge.vertices[0]),
                    projection.vertices.get(&edge.vertices[1]),
                )
            {
                painter.line_segment(
                    [
                        egui::pos2(first.screen.x, first.screen.y),
                        egui::pos2(second.screen.x, second.screen.y),
                    ],
                    Stroke::new(
                        (self.overlay_wire_width + 0.8).max(1.0),
                        self.overlay_selection_colour,
                    ),
                );
            }
        }
        self.paint_active_shape(ui);
        self.paint_gizmo(ui, rectangle);
        self.paint_camera_navigator(ui, rectangle);
    }

    fn camera_navigator_center(rectangle: egui::Rect) -> Option<Vec2> {
        cdmw_ui::camera_navigator::center(rectangle)
    }

    fn camera_navigator_hit(point: Vec2, rectangle: egui::Rect) -> bool {
        cdmw_ui::camera_navigator::hit(point, rectangle)
    }

    fn camera_navigator_arms(&self, rectangle: egui::Rect) -> Vec<cdmw_ui::camera_navigator::CameraNavigatorArm> {
        cdmw_ui::camera_navigator::arms(&self.camera, rectangle)
    }

    fn camera_navigator_view_at(
        &self,
        point: Vec2,
        rectangle: egui::Rect,
    ) -> Option<StandardView> {
        cdmw_ui::camera_navigator::view_at(&self.camera, point, rectangle)
    }

    fn handle_camera_navigator_pointer(
        &mut self,
        event: &ViewportPointerEvent,
        rectangle: egui::Rect,
    ) -> bool {
        match event {
            ViewportPointerEvent::PrimaryPressed(point) => {
                if !self.viewport_shading_hud.popover_open
                    && Self::camera_navigator_hit(*point, rectangle)
                {
                    self.camera_navigator_drag = Some(CameraNavigatorDrag {
                        start: *point,
                        last: *point,
                        moved: false,
                    });
                    return true;
                }
                false
            }
            ViewportPointerEvent::PrimaryMoved(point) => {
                let Some(drag) = self.camera_navigator_drag.as_mut() else {
                    return false;
                };
                let delta = *point - drag.last;
                drag.last = *point;
                if !drag.moved && point.distance(drag.start) >= 4.0 {
                    drag.moved = true;
                }
                if drag.moved && delta != Vec2::ZERO {
                    self.camera.orbit(delta);
                    self.projection = None;
                    self.status = "Orbit".to_owned();
                }
                true
            }
            ViewportPointerEvent::PrimaryReleased(point) => {
                let Some(drag) = self.camera_navigator_drag.take() else {
                    return false;
                };
                if !drag.moved
                    && let Some(view) = self.camera_navigator_view_at(*point, rectangle)
                {
                    self.camera.set_standard_view(view);
                    self.projection = None;
                    self.status = format!("Camera switched to {view:?} view");
                }
                true
            }
            ViewportPointerEvent::Orbit(_) | ViewportPointerEvent::Pan(_) => false,
        }
    }

    fn handle_viewport_camera_only_input(&mut self, rectangle: egui::Rect) {
        let pointer_events = self.pointer_events.drain().collect::<Vec<_>>();
        for event in pointer_events {
            if self.handle_camera_navigator_pointer(&event, rectangle) {
                continue;
            }
            match event {
                ViewportPointerEvent::Orbit(delta) => {
                    self.cancel_active_gesture("Camera orbit took pointer ownership");
                    self.camera.orbit(delta);
                    self.projection = None;
                    self.status = "Camera orbit · release RMB to finish".to_owned();
                }
                ViewportPointerEvent::Pan(delta) => {
                    self.cancel_active_gesture("Camera pan took pointer ownership");
                    self.camera.pan(delta, rectangle);
                    self.projection = None;
                    self.status = "Camera pan · release MMB to finish".to_owned();
                }
                ViewportPointerEvent::PrimaryPressed(_)
                | ViewportPointerEvent::PrimaryMoved(_)
                | ViewportPointerEvent::PrimaryReleased(_) => {}
            }
        }
    }

    fn paint_camera_navigator(&self, ui: &egui::Ui, rectangle: egui::Rect) {
        let pointer_blocked =
            self.viewport_shading_hud.popover_open || self.viewport_shading_hud.pointer_over_hud(ui.ctx());
        let hover_pos = if pointer_blocked {
            None
        } else {
            ui.input(|input| input.pointer.hover_pos())
                .map(|point| Vec2::new(point.x, point.y))
        };
        cdmw_ui::camera_navigator::paint(
            ui.painter(),
            &self.camera,
            rectangle,
            hover_pos,
            self.camera_navigator_drag.is_some(),
        );
    }

    fn paint_active_shape(&self, ui: &egui::Ui) {
        let painter = ui.painter();
        let stroke = Stroke::new(2.0, self.overlay_live_selection_colour);
        if let Some(gesture) = &self.selection_gesture {
            match gesture.tool {
                SelectionTool::Click | SelectionTool::Brush => {
                    painter.circle_stroke(
                        egui::pos2(gesture.current.x, gesture.current.y),
                        gesture.radius,
                        stroke,
                    );
                }
                SelectionTool::Rectangle => {
                    painter.rect_stroke(
                        egui::Rect::from_two_pos(
                            egui::pos2(gesture.start.x, gesture.start.y),
                            egui::pos2(gesture.current.x, gesture.current.y),
                        ),
                        0.0,
                        stroke,
                        egui::StrokeKind::Inside,
                    );
                }
                SelectionTool::Lasso => {
                    let points = gesture
                        .points
                        .iter()
                        .map(|point| egui::pos2(point.x, point.y))
                        .collect::<Vec<_>>();
                    if points.len() >= 2 {
                        painter.add(egui::Shape::line(points, stroke));
                    }
                }
            }
        } else if (self.selection_tool == SelectionTool::Brush
            || self.viewport_tool.sculpt_tool().is_some())
            && !self.viewport_shading_hud.pointer_over_hud(ui.ctx())
            && let Some(pointer) = ui.input(|input| input.pointer.hover_pos())
            && self.viewport_rect.is_some_and(|rectangle| {
                rectangle.contains(pointer)
                    && !Self::camera_navigator_hit(Vec2::new(pointer.x, pointer.y), rectangle)
            })
        {
            painter.circle_stroke(pointer, self.brush_radius, stroke);
        }
    }

    fn paint_gizmo(&self, ui: &egui::Ui, rectangle: egui::Rect) {
        if self.viewport_tool == ViewportTool::Bend {
            self.paint_bend_handles(ui, rectangle);
            return;
        }
        if let Some((tool, pivot)) = self.weapon_gizmo() {
            self.paint_transform_gizmo(ui, rectangle, tool, pivot);
            return;
        }
        if !matches!(
            self.viewport_tool,
            ViewportTool::Move | ViewportTool::Rotate | ViewportTool::Scale
        ) {
            return;
        }
        let Some(mesh) = &self.mesh else {
            return;
        };
        let Some(pivot) = OrbitCamera::selected_center(mesh) else {
            return;
        };
        self.paint_transform_gizmo(ui, rectangle, self.viewport_tool, pivot);
    }

    fn paint_transform_gizmo(
        &self,
        ui: &egui::Ui,
        rectangle: egui::Rect,
        tool: ViewportTool,
        pivot: Vec3,
    ) {
        let painter = ui.painter();
        if tool == ViewportTool::Rotate {
            for (axis, color) in axis_colors() {
                let points = rotation_ring(&self.camera, pivot, axis, rectangle);
                if points.len() >= 2 {
                    painter.add(egui::Shape::line(
                        points
                            .into_iter()
                            .map(|point| egui::pos2(point.x, point.y))
                            .collect(),
                        Stroke::new(2.0, color),
                    ));
                }
            }
            if let Some(center) = self.camera.project(pivot, rectangle) {
                painter.circle_filled(
                    egui::pos2(center.screen.x, center.screen.y),
                    5.0,
                    Color32::WHITE,
                );
            }
            return;
        }
        for (_axis, start, end, color) in gizmo_segments(&self.camera, pivot, rectangle) {
            painter.line_segment(
                [egui::pos2(start.x, start.y), egui::pos2(end.x, end.y)],
                Stroke::new(3.0, color),
            );
            if tool == ViewportTool::Scale {
                painter.rect_filled(
                    egui::Rect::from_center_size(egui::pos2(end.x, end.y), egui::vec2(9.0, 9.0)),
                    1.0,
                    color,
                );
            } else {
                painter.circle_filled(egui::pos2(end.x, end.y), 5.0, color);
            }
        }
        if let Some(center) = self.camera.project(pivot, rectangle) {
            painter.circle_filled(
                egui::pos2(center.screen.x, center.screen.y),
                6.0,
                Color32::WHITE,
            );
        }
    }

    fn hit_test_gizmo(
        &self,
        tool: ViewportTool,
        pointer: Vec2,
        pivot: Vec3,
        rectangle: egui::Rect,
    ) -> Option<GizmoAxis> {
        let center = self.camera.project(pivot, rectangle)?.screen;
        if pointer.distance(center) <= 11.0 {
            return Some(if tool == ViewportTool::Rotate {
                GizmoAxis::View
            } else {
                GizmoAxis::Free
            });
        }
        if tool == ViewportTool::Rotate {
            return axis_colors()
                .into_iter()
                .filter_map(|(axis, _)| {
                    let points = rotation_ring(&self.camera, pivot, axis, rectangle);
                    let distance = polyline_distance(pointer, &points);
                    (distance <= 9.0).then_some((axis, distance))
                })
                .min_by(|(_, first), (_, second)| first.total_cmp(second))
                .map(|(axis, _)| axis);
        }
        gizmo_segments(&self.camera, pivot, rectangle)
            .into_iter()
            .filter_map(|(axis, start, end, _)| {
                let distance = point_segment_distance(pointer, start, end);
                (distance <= 10.0).then_some((axis, distance))
            })
            .min_by(|(_, first), (_, second)| first.total_cmp(second))
            .map(|(axis, _)| axis)
    }

    fn prepare_renderer_replacement(&mut self) {
        // A new WindowRenderer starts with no resident GPU textures or writable paint slots;
        // forcing signature miss ensures textures, layers, and direct edits re-upload cleanly.
        self.cdmw_configured_materials_sig = None;
        self.cdmw_bound_material_count = 0;
        self.pending_egui_textures.clear();
        self.viewport_shading_hud.clear_textures();
        self.invalidate_pbr_paint_renderer_resources();
        self.forget_cdmw_tattoo_slots();
    }

    fn finish_renderer_replacement(&mut self) {
        self.surface_failures = 0;
        self.invalidate_cdmw_refit_overlay();
        self.invalidate_cdmw_part_hover_overlay();
        self.hair.invalidate_scene();
        self.cdmw_rig.overlay_key = None;
        self.rebuild_pbr_paint_renderer_slots_and_sync();
        if let Some(path) = self.custom_hdri_path.clone()
            && let Some(renderer) = &mut self.renderer
        {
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

    fn create_renderer(&mut self, window: Arc<Window>) -> Result<WindowRenderer, String> {
        self.prepare_renderer_replacement();
        let mut renderer =
            pollster::block_on(WindowRenderer::new(window)).map_err(|error| error.to_string())?;
        self.configure_renderer(&mut renderer)?;
        Ok(renderer)
    }

    /// Upload this session's textures, materials and scene into a renderer. A
    /// pre-started helper runs this when its session arrives.
    fn configure_renderer(&mut self, renderer: &mut WindowRenderer) -> Result<(), String> {
        if self.engine_hosted && !self.preview_scene_set_aside {
            // The first scene this edit draws on Browse's renderer: Browse's own goes
            // aside, so returning shows it without uploading it again (8.7 C1).
            self.preview_scene_set_aside = true;
            self.cdmw_configured_materials_sig = None;
            self.kept_preview_scene = Some(renderer.set_scene_aside());
        }
        let configured = self.configure_renderer_scene(renderer);
        if self.texture_upload_failed_with_kept_scene() {
            // Under memory pressure the kept scene goes first; it can be loaded again.
            self.kept_preview_scene = None;
            self.cdmw_configured_materials_sig = None;
            return self.configure_renderer_scene(renderer);
        }
        configured
    }

    fn texture_upload_failed_with_kept_scene(&self) -> bool {
        self.kept_preview_scene.is_some() && self.cdmw_texture_upload_failed
    }

    fn configure_renderer_scene(&mut self, renderer: &mut WindowRenderer) -> Result<(), String> {
        let adapter = renderer.adapter_report();
        let quality = renderer.quality_report();
        self.status = format!(
            "D3D12 adapter: {} ({}) · {}x AA · {}x texture filtering",
            adapter.name, adapter.driver_info, quality.sample_count, quality.anisotropy_clamp,
        );
        let mut texture_upload_count = 0_usize;
        let mut bound_material_count = 0_usize;
        let mut texture_warning = None;
        let next_materials_sig = self.cdmw_configured_materials_signature();
        let reuse_configured_materials = self.cdmw_configured_materials_sig.as_ref()
            == Some(&next_materials_sig)
            && !self.cdmw_texture_upload_failed
            && self.cdmw_pending_texture_updates.is_empty();
        if reuse_configured_materials {
            texture_upload_count = self.cdmw_texture_resources.len();
            bound_material_count = self.cdmw_bound_material_count;
        } else if !self.cdmw_texture_resources.is_empty()
            || !self.cdmw_material_presentations.is_empty()
            || !self.cdmw_material_layers.is_empty()
        {
            renderer.reset_texture();
            self.cdmw_texture_sources.clear();
            for texture in &self.cdmw_texture_resources {
                match renderer.add_verified_dds_texture(
                    &texture.bytes,
                    texture.role,
                    &texture.material_indices_by_lod,
                    &texture.metadata.source_sha256,
                ) {
                    Ok(()) => {
                        texture_upload_count = texture_upload_count.saturating_add(1);
                        // Live texture edits name the texture by this hash (step 8).
                        self.cdmw_texture_sources
                            .push(texture.metadata.source_sha256.to_ascii_lowercase());
                    }
                    Err(error) => {
                        texture_warning.get_or_insert_with(|| error.to_string());
                    }
                }
            }
            if let Err(error) = add_cdmw_material_presentations(
                renderer,
                &self.cdmw_material_presentations,
                self.document
                    .as_ref()
                    .map_or(0, |document| document.lods.len()),
            ) {
                texture_warning.get_or_insert_with(|| error.to_string());
            }
            for layer in &self.cdmw_material_layers {
                if let Err(error) = renderer.add_material_layers(layer) {
                    texture_warning.get_or_insert_with(|| error.to_string());
                }
            }
            match renderer.set_material_lod(self.active_lod_index) {
                Ok(count) => bound_material_count = count,
                Err(error) => {
                    texture_warning.get_or_insert_with(|| error.to_string());
                }
            }
            let had_pending_updates = !self.cdmw_pending_texture_updates.is_empty();
            self.cdmw_layer_texture_edits
                .reapply_direct(renderer, &self.cdmw_texture_sources);
            apply_pending_cdmw_texture_updates(
                renderer,
                &self.cdmw_texture_sources,
                &mut self.cdmw_material_layers,
                &mut self.cdmw_layer_texture_edits,
                &mut self.cdmw_pending_texture_updates,
                self.cdmw_bridge.as_ref(),
            );
            if texture_warning.is_none() && !had_pending_updates {
                self.cdmw_configured_materials_sig = Some(next_materials_sig);
                self.cdmw_bound_material_count = bound_material_count;
            } else {
                self.cdmw_configured_materials_sig = None;
                self.cdmw_bound_material_count = 0;
            }
        } else {
            self.cdmw_texture_sources.clear();
            self.cdmw_configured_materials_sig = None;
            self.cdmw_bound_material_count = 0;
        }
        let shown = self.cdmw_live_texture_report(renderer);
        self.send_cdmw_live_textures(shown);
        self.cdmw_texture_upload_failed = texture_warning.is_some();
        if self.cdmw_mode() {
            self.record_cdmw_texture_uploads(
                self.cdmw_texture_resources.len(),
                texture_upload_count,
                bound_material_count,
                texture_warning.as_deref(),
            );
        }
        self.refresh_jiggle_regions();
        if let Err(error) = cdmw_references::upload_materials(
            renderer,
            &self.cdmw_reference_pieces,
            self.document.as_deref(),
        )
        .and_then(|()| {
            if self.cdmw_reference_pieces.is_empty() {
                Ok(())
            } else {
                renderer
                    .set_material_lod(self.active_lod_index)
                    .map(|_| ())
                    .map_err(anyhow::Error::from)
            }
        }) {
            self.status = format!("Reference materials failed: {error}");
        }
        if let Some(mesh) = &self.mesh {
            let visible_submeshes = self.cdmw_visible_submeshes();
            let snapshot = visible_submeshes.as_ref().map_or_else(
                || mesh.draw_snapshot(),
                |visible| mesh.draw_snapshot_for_submeshes(visible),
            );
            let part_colours = self.cdmw_identity_colours_active().then(|| {
                cdmw_islands::identity_colour_snapshot(
                    mesh,
                    visible_submeshes.as_ref(),
                    &snapshot,
                    self.cdmw_island_colours
                        .then_some(&self.cdmw_state["mesh_islands"]["color_faces"]),
                )
            });
            let deformation_reference = if part_colours.is_none() {
                deformation_reference_for_snapshot(
                    self.deformation_heatmap_enabled,
                    self.deformation_reference.as_mut(),
                    visible_submeshes.as_ref(),
                    &snapshot,
                )
            } else {
                None
            };
            if let Err(error) = cdmw_references::upload_scene(
                renderer,
                &snapshot,
                &self.cdmw_reference_pieces,
                cdmw_references::material_offset(self.document.as_deref()),
                self.cdmw_jiggle
                    .region_colours
                    .as_deref()
                    .or(part_colours.as_deref()),
                deformation_reference,
                false,
            ) {
                self.status = format!("CDMW mesh upload failed: {error}");
            }
        }
        if let Err(error) = renderer.set_skeleton_lines(&self.skeleton_overlay_lines) {
            self.show_bones = false;
            self.status = format!("Skeleton overlay upload failed: {error}");
        }
        self.status = format!(
            "D3D12 adapter: {} ({}) · {}x AA · {}x texture filtering · {texture_upload_count} texture(s) ready{}",
            adapter.name,
            adapter.driver_info,
            quality.sample_count,
            quality.anisotropy_clamp,
            texture_warning
                .as_ref()
                .map_or_else(String::new, |warning| format!(
                    " · texture warning: {warning}"
                ))
        );
        renderer.check_health().map_err(|error| error.to_string())
    }

    fn renderer_failed(&mut self, reason: String) {
        self.gpu_recovery.cancel_pending();
        self.renderer = None;
        self.cdmw_configured_materials_sig = None;
        self.status = format!(
            "GPU rendering paused: {reason}. Retry from the host to resume; editing state was retained."
        );
        error!("{}", self.status);
        if let Some(bridge) = &self.cdmw_bridge {
            let _ = bridge.report_renderer_state(false, &self.status);
        }
    }

    fn redraw(&mut self, event_loop: &ActiveEventLoop) {
        self.poll_hair();
        let Some(window) = self.window.clone() else {
            return;
        };
        self.sync_cdmw_host_scale(window.scale_factor() as f32);
        let mut raw_input = match &mut self.egui_state {
            Some(state) => state.take_egui_input(&window),
            None => return,
        };
        if self.embedded_parent_hwnd.is_some()
            && let Ok(focused) = cdmw_win32_embed::has_keyboard_focus(&window)
        {
            raw_input.focused = focused;
            if let Some(viewport) = raw_input.viewports.get_mut(&egui::ViewportId::ROOT) {
                viewport.focused = Some(focused);
            }
            raw_input
                .events
                .retain(|event| !matches!(event, egui::Event::WindowFocused(_)));
        }
        let context = self.egui_context.clone();
        let mut actions = Vec::new();
        let full_output = context.run_ui(raw_input, |ui| actions.extend(self.draw_ui(ui)));
        // Egui emits texture changes once. Keep uploads and frees across skipped
        // surface frames (or a missing renderer) until a frame consumes them.
        self.pending_egui_textures
            .append(full_output.textures_delta);
        if let Some(state) = &mut self.egui_state {
            state.handle_platform_output_with_event_loop(
                &window,
                event_loop,
                full_output.platform_output,
            );
        }
        self.handle_actions(actions);
        self.render_hair();
        if self.deformation_heatmap_applied != self.deformation_heatmap_enabled {
            self.deformation_heatmap_applied = self.deformation_heatmap_enabled;
            self.publish_mesh_snapshot();
        } else if self.cdmw_part_colours_applied != self.cdmw_identity_colours_active() {
            self.refresh_cdmw_mesh_display();
        }
        self.render_jiggle();
        let paint_jobs = context.tessellate(full_output.shapes, full_output.pixels_per_point);
        self.camera.include_clip_positions(
            self.cdmw_reference_pieces
                .iter()
                .filter(|piece| piece.visible)
                .flat_map(|piece| {
                    piece
                        .snapshot
                        .positions
                        .iter()
                        .copied()
                        .map(Vec3::from_array)
                }),
        );
        let camera_matrix = self
            .viewport_rect
            .map(|rectangle| self.camera.view_projection(rectangle));
        let view_mode = if self.cdmw_jiggle.region_colours.is_some() {
            ViewMode::Solid
        } else {
            self.cdmw_render_display_mode()
        };
        let show_normals = self.show_normals;
        let show_bounds = self.show_bounds;
        let show_bones = self.show_bones && self.cdmw_jiggle.preview.scene.is_none();
        let background = self.viewport_background_colour;
        let wire_colour = renderer_colour(self.overlay_wire_colour);
        let point_colour = renderer_colour(self.overlay_vertex_colour);
        let redraw_interval = self.redraw_interval();
        let jiggle_playing =
            self.cdmw_jiggle.preview.scene.is_some() && self.cdmw_jiggle.preview.playing;
        let render_error = if let Some(renderer) = &mut self.renderer {
            renderer.set_material_time(context.input(|input| input.time) as f32);
            self.material_redraw_deadline = ((renderer.has_material_animation() || jiggle_playing)
                && window.is_visible() != Some(false)
                && window.is_minimized() != Some(true))
            .then(|| Instant::now() + redraw_interval);
            renderer.set_view_mode(view_mode);
            renderer.set_overlays(show_normals, show_bounds);
            renderer.set_lighting_depth_settings(self.lighting_depth);
            renderer.set_lighting_preset(self.lighting_preset);
            renderer.set_studio_look_settings(self.studio_look);
            renderer.set_ground(self.ground_visible, self.ground_grid);
            renderer.set_overlay_colours(wire_colour, point_colour);
            renderer.set_bone_overlay(show_bones);
            renderer.set_clear_colour([
                f32::from(background.r()) / 255.0,
                f32::from(background.g()) / 255.0,
                f32::from(background.b()) / 255.0,
                1.0,
            ]);
            if let Some(camera_matrix) = camera_matrix {
                renderer.set_camera(camera_matrix);
            }
            renderer.set_mesh_viewport(self.viewport_rect.map(|rectangle| {
                let scale = full_output.pixels_per_point;
                [
                    rectangle.min.x * scale,
                    rectangle.min.y * scale,
                    rectangle.width() * scale,
                    rectangle.height() * scale,
                ]
            }));
            render_pending_egui_textures(&mut self.pending_egui_textures, |textures| {
                renderer.render_egui(&paint_jobs, textures, full_output.pixels_per_point)
            })
            .err()
        } else {
            None
        };
        self.publish_shared_preview_settings_if_changed();
        if let Some(error) = render_error {
            self.material_redraw_deadline = None;
            match &error {
                cdmw_render_wgpu::RenderError::SurfaceFrame(reason)
                    if reason == "occluded" || reason == "minimized" =>
                {
                    self.surface_failures = 0;
                    return;
                }
                cdmw_render_wgpu::RenderError::SurfaceFrame(_) if self.surface_failures < 5 => {
                    self.surface_failures += 1;
                    self.material_redraw_deadline =
                        Some(Instant::now() + std::time::Duration::from_millis(50));
                    return;
                }
                _ => {
                    error!("frame failed: {error}");
                    if matches!(
                        error,
                        cdmw_render_wgpu::RenderError::GpuFault(_)
                            | cdmw_render_wgpu::RenderError::SurfaceFrame(_)
                            | cdmw_render_wgpu::RenderError::Surface(_)
                    ) {
                        self.renderer = None;
                        self.surface_failures = 0;
                        self.cdmw_configured_materials_sig = None;
                        if !self.gpu_recovery.schedule(Instant::now()) {
                            self.renderer_failed(error.to_string());
                        }
                    }
                }
            }
        } else if self.renderer.is_some() {
            self.surface_failures = 0;
        }
        let repaint_delay = full_output
            .viewport_output
            .get(&egui::ViewportId::ROOT)
            .map(|output| output.repaint_delay);
        if let Some(at) =
            repaint_delay.and_then(|delay| egui_repaint_deadline(delay, Instant::now()))
        {
            // A timed repaint (request_repaint_after: the Vertex Inspector's debounce,
            // tooltip delays, the text cursor's blink) wakes the loop when it is due;
            // only immediate ones were kept once frames stopped following each other.
            self.material_redraw_deadline = Some(
                self.material_redraw_deadline
                    .map_or(at, |deadline| deadline.min(at)),
            );
        }
        if repaint_delay.is_some_and(|delay| delay.is_zero()) {
            // Pace immediate egui repaints through redraw_interval rather than
            // calling raw window.request_redraw(), which spins PresentMode::Mailbox.
            let next = Instant::now() + self.redraw_interval();
            self.material_redraw_deadline = Some(
                self.material_redraw_deadline
                    .map_or(next, |deadline| deadline.min(next)),
            );
        }
    }

    /// Frame interval for animated materials and egui's own repaints.
    fn redraw_interval(&self) -> std::time::Duration {
        if self.showing_view() {
            std::time::Duration::from_millis(100)
        } else {
            std::time::Duration::from_millis(16)
        }
    }
}

/// When egui's timed repaint is due: None for an immediate one (drawn at once)
/// and for "no repaint" (`Duration::MAX`, or anything that does not fit).
pub(crate) fn egui_repaint_deadline(delay: std::time::Duration, now: Instant) -> Option<Instant> {
    if delay.is_zero() || delay == std::time::Duration::MAX {
        return None;
    }
    now.checked_add(delay)
}

/// Whether egui's answer to a window event asks for a frame. egui-winit answers
/// "repaint" for the redraw itself; requesting another from it drew every frame
/// back to back, unthrottled under Mailbox presentation (section 8.7 B4).
pub(crate) fn egui_event_wants_redraw(repaint: bool, event: &WindowEvent) -> bool {
    repaint && !matches!(event, WindowEvent::RedrawRequested)
}

fn path_is_within(path: &std::path::Path, root: &std::path::Path) -> bool {
    let resolved_path = fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let resolved_root = fs::canonicalize(root).unwrap_or_else(|_| root.to_path_buf());
    let path_text = resolved_path
        .to_string_lossy()
        .replace('\\', "/")
        .trim_end_matches('/')
        .to_ascii_lowercase();
    let root_text = resolved_root
        .to_string_lossy()
        .replace('\\', "/")
        .trim_end_matches('/')
        .to_ascii_lowercase();
    path_text == root_text || path_text.starts_with(format!("{root_text}/").as_str())
}

fn parse_cdmw_skeleton_overlay(state: &Value) -> Result<CdmwSkeletonOverlay, String> {
    let skeleton = state
        .get("skeleton")
        .and_then(Value::as_object)
        .ok_or_else(|| "No skeleton hierarchy is present in this authoring session".to_owned())?;
    if skeleton.get("available").and_then(Value::as_bool) != Some(true) {
        return Err("The host did not provide an editable skeleton hierarchy".to_owned());
    }
    if skeleton.get("bones_truncated").and_then(Value::as_bool) != Some(false) {
        return Err("The skeleton hierarchy is truncated, so its overlay is disabled".to_owned());
    }
    if skeleton
        .get("skeleton_parse_warning")
        .and_then(Value::as_str)
        .is_some_and(|warning| !warning.trim().is_empty())
    {
        return Err("The skeleton parser reported an incomplete hierarchy".to_owned());
    }
    let bone_count = skeleton
        .get("bone_count")
        .and_then(Value::as_u64)
        .and_then(|count| usize::try_from(count).ok())
        .filter(|count| *count > 0 && *count <= 4_096)
        .ok_or_else(|| "The skeleton hierarchy has no bounded bone count".to_owned())?;
    let linked_count = skeleton
        .get("skeleton_bone_count")
        .and_then(Value::as_u64)
        .and_then(|count| usize::try_from(count).ok())
        .ok_or_else(|| "No complete linked skeleton hierarchy is available".to_owned())?;
    let bones = skeleton
        .get("bones")
        .and_then(Value::as_array)
        .ok_or_else(|| "The skeleton hierarchy omitted its bone rows".to_owned())?;
    if linked_count != bone_count || bones.len() != bone_count {
        return Err("The skeleton hierarchy bone counts do not match".to_owned());
    }

    let mut positions = vec![None; bone_count];
    let mut parents = vec![None; bone_count];
    for bone in bones {
        let index = bone
            .get("index")
            .and_then(Value::as_u64)
            .and_then(|value| usize::try_from(value).ok())
            .filter(|index| *index < bone_count)
            .ok_or_else(|| "The skeleton hierarchy contains an invalid bone index".to_owned())?;
        if positions[index].is_some() {
            return Err("The skeleton hierarchy contains a duplicate bone index".to_owned());
        }
        let coordinates = bone
            .get("position")
            .and_then(Value::as_array)
            .filter(|values| values.len() == 3)
            .ok_or_else(|| {
                "The skeleton hierarchy contains an incomplete bone position".to_owned()
            })?;
        let mut position = [0.0_f32; 3];
        for (target, value) in position.iter_mut().zip(coordinates) {
            let coordinate = value
                .as_f64()
                .filter(|coordinate| coordinate.is_finite())
                .ok_or_else(|| {
                    "The skeleton hierarchy contains a non-finite bone position".to_owned()
                })? as f32;
            if !coordinate.is_finite() {
                return Err(
                    "The skeleton hierarchy contains an out-of-range bone position".to_owned(),
                );
            }
            *target = coordinate;
        }
        let parent = bone
            .get("parent_index")
            .and_then(Value::as_i64)
            .ok_or_else(|| "The skeleton hierarchy omitted a parent index".to_owned())?;
        parents[index] = if parent < 0 {
            None
        } else {
            let parent = usize::try_from(parent)
                .ok()
                .filter(|parent| *parent < bone_count && *parent != index)
                .ok_or_else(|| {
                    "The skeleton hierarchy contains an invalid parent index".to_owned()
                })?;
            Some(parent)
        };
        positions[index] = Some(position);
    }
    if positions.iter().any(Option::is_none) || parents.iter().all(Option::is_some) {
        return Err("The skeleton hierarchy is incomplete or has no root".to_owned());
    }
    for start in 0..bone_count {
        let mut visited = HashSet::new();
        let mut current = Some(start);
        while let Some(index) = current {
            if !visited.insert(index) {
                return Err("The skeleton hierarchy contains a parent cycle".to_owned());
            }
            current = parents[index];
        }
    }
    let positions = positions
        .into_iter()
        .collect::<Option<Vec<_>>>()
        .ok_or_else(|| "The skeleton hierarchy omitted a bone position".to_owned())?;
    let mut lines = Vec::with_capacity(bone_count.saturating_sub(1).saturating_mul(2));
    for (index, parent) in parents.into_iter().enumerate() {
        if let Some(parent) = parent {
            lines.push(positions[parent]);
            lines.push(positions[index]);
        }
    }
    if lines.is_empty() {
        return Err("The skeleton hierarchy has no parent-child segments to draw".to_owned());
    }
    Ok(CdmwSkeletonOverlay { bone_count, lines })
}

fn index_map(value: &Value, key: &str) -> HashMap<u32, HashSet<u32>> {
    value
        .get(key)
        .and_then(Value::as_object)
        .into_iter()
        .flatten()
        .filter_map(|(submesh, values)| {
            let submesh = submesh.parse::<u32>().ok()?;
            let indices = values
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_u64)
                .filter_map(|item| u32::try_from(item).ok())
                .collect::<HashSet<_>>();
            Some((submesh, indices))
        })
        .collect()
}

fn edge_map(value: &Value, key: &str) -> HashMap<u32, HashSet<(u32, u32)>> {
    value
        .get(key)
        .and_then(Value::as_object)
        .into_iter()
        .flatten()
        .filter_map(|(submesh, values)| {
            let submesh = submesh.parse::<u32>().ok()?;
            let edges = values
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_array)
                .filter_map(|edge| {
                    let first = u32::try_from(edge.first()?.as_u64()?).ok()?;
                    let second = u32::try_from(edge.get(1)?.as_u64()?).ok()?;
                    Some((first.min(second), first.max(second)))
                })
                .collect::<HashSet<_>>();
            Some((submesh, edges))
        })
        .collect()
}

fn push_latency_sample(samples: &mut VecDeque<f64>, value: f64) {
    if !value.is_finite() || value < 0.0 {
        return;
    }
    if samples.len() == LATENCY_SAMPLE_WINDOW {
        samples.pop_front();
    }
    samples.push_back(value);
}

fn percentile95(samples: &VecDeque<f64>) -> Option<f64> {
    let mut ordered = samples
        .iter()
        .copied()
        .filter(|value| value.is_finite() && *value >= 0.0)
        .collect::<Vec<_>>();
    if ordered.is_empty() {
        return None;
    }
    ordered.sort_by(f64::total_cmp);
    let index = ((ordered.len() as f64 * 0.95).ceil() as usize)
        .saturating_sub(1)
        .min(ordered.len() - 1);
    ordered.get(index).copied()
}

fn sculpt_weighted_if_any(
    operator: &OperatorController,
    mesh: &mut WorkingMesh,
    gesture_id: u64,
    tool: cdmw_interaction::SculptTool,
    weights: &HashMap<VertexHandle, f32>,
    center: Vec3,
    delta: Vec3,
    strength: f32,
) -> Result<(), cdmw_interaction::InteractionError> {
    if weights.is_empty() {
        return Ok(());
    }
    operator.sculpt_weighted(mesh, gesture_id, tool, weights, center, delta, strength)
}

fn center_of_handles(
    mesh: &WorkingMesh,
    handles: &std::collections::HashSet<VertexHandle>,
) -> Option<Vec3> {
    if handles.is_empty() {
        return None;
    }
    let mut total = Vec3::ZERO;
    let mut count = 0usize;
    for (handle, vertex) in mesh.vertices() {
        if handles.contains(&handle) {
            total += Vec3::from_array(vertex.position);
            count = count.saturating_add(1);
        }
    }
    (count > 0).then_some(total / count as f32)
}

fn renderer_colour(colour: Color32) -> [f32; 4] {
    [
        f32::from(colour.r()) / 255.0,
        f32::from(colour.g()) / 255.0,
        f32::from(colour.b()) / 255.0,
        f32::from(colour.a()) / 255.0,
    ]
}

fn axis_colors() -> [(GizmoAxis, Color32); 3] {
    [
        (GizmoAxis::X, Color32::from_rgb(235, 72, 72)),
        (GizmoAxis::Y, Color32::from_rgb(92, 210, 92)),
        (GizmoAxis::Z, Color32::from_rgb(75, 135, 245)),
    ]
}

fn gizmo_segments(
    camera: &OrbitCamera,
    pivot: Vec3,
    rectangle: egui::Rect,
) -> Vec<(GizmoAxis, Vec2, Vec2, Color32)> {
    let Some(start) = camera.project(pivot, rectangle).map(|point| point.screen) else {
        return Vec::new();
    };
    let length = camera.world_units_per_pixel(rectangle) * 72.0;
    axis_colors()
        .into_iter()
        .filter_map(|(axis, color)| {
            camera
                .project(pivot + axis.vector(camera) * length, rectangle)
                .map(|end| (axis, start, end.screen, color))
        })
        .collect()
}

fn rotation_ring(
    camera: &OrbitCamera,
    pivot: Vec3,
    axis: GizmoAxis,
    rectangle: egui::Rect,
) -> Vec<Vec2> {
    let radius = camera.world_units_per_pixel(rectangle) * 58.0;
    let (first, second) = match axis {
        GizmoAxis::X => (Vec3::Y, Vec3::Z),
        GizmoAxis::Y => (Vec3::X, Vec3::Z),
        GizmoAxis::Z => (Vec3::X, Vec3::Y),
        GizmoAxis::View => (camera.right(), camera.up()),
        GizmoAxis::Free => return Vec::new(),
    };
    (0..=64)
        .filter_map(|index| {
            let angle = index as f32 / 64.0 * std::f32::consts::TAU;
            let position = pivot + (first * angle.cos() + second * angle.sin()) * radius;
            camera
                .project(position, rectangle)
                .map(|point| point.screen)
        })
        .collect()
}

fn point_segment_distance(point: Vec2, start: Vec2, end: Vec2) -> f32 {
    let segment = end - start;
    if segment.length_squared() <= 1.0e-6 {
        return point.distance(start);
    }
    let amount = ((point - start).dot(segment) / segment.length_squared()).clamp(0.0, 1.0);
    point.distance(start + segment * amount)
}

fn polyline_distance(point: Vec2, points: &[Vec2]) -> f32 {
    points
        .windows(2)
        .map(|segment| point_segment_distance(point, segment[0], segment[1]))
        .fold(f32::INFINITY, f32::min)
}

fn signed_screen_angle(previous: Vec2, current: Vec2) -> f32 {
    if previous.length_squared() <= 1.0e-4 || current.length_squared() <= 1.0e-4 {
        return 0.0;
    }
    previous.perp_dot(current).atan2(previous.dot(current))
}

impl ApplicationHandler for LabApplication {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        if self.window.is_some() {
            return;
        }
        let mut attributes = WindowAttributes::default()
            .with_title(if self.cdmw_mode() {
                "CDMW — Mesh Editor"
            } else {
                "CDMW Mesh Editor"
            })
            .with_inner_size(winit::dpi::LogicalSize::new(1440.0, 900.0));
        if let Some(parent_hwnd) = self.embedded_parent_hwnd {
            attributes = match cdmw_win32_embed::with_parent_window(
                attributes.with_decorations(false).with_visible(false),
                parent_hwnd,
            ) {
                Ok(attributes) => attributes,
                Err(error) => {
                    error!("embedded parent window is invalid: {error}");
                    event_loop.exit();
                    return;
                }
            };
        }
        let window = match event_loop.create_window(attributes) {
            Ok(window) => Arc::new(window),
            Err(error) => {
                error!("window creation failed: {error}");
                event_loop.exit();
                return;
            }
        };
        let child_hwnd = cdmw_win32_embed::window_hwnd(window.as_ref()).unwrap_or(0);
        if let Some(bridge) = &self.cdmw_bridge
            && let Err(error) =
                bridge.announce_hello(child_hwnd, self.embedded_parent_hwnd.unwrap_or(0))
        {
            error!("CDMW handshake failed: {error}");
            event_loop.exit();
            return;
        }
        let renderer = match self.create_renderer(window.clone()) {
            Ok(renderer) => renderer,
            Err(error) => {
                if self.cdmw_pending.is_some() {
                    let _ = cdmw_session::announce_pending_ready(
                        child_hwnd,
                        self.embedded_parent_hwnd.unwrap_or(0),
                        Some(&error),
                    );
                }
                self.renderer_failed(error);
                event_loop.exit();
                return;
            }
        };
        let egui_state = egui_winit::State::new(
            self.egui_context.clone(),
            egui::ViewportId::ROOT,
            window.as_ref(),
            Some(window.scale_factor() as f32),
            window.theme(),
            None,
        );
        window.request_redraw();
        self.renderer = Some(renderer);
        self.egui_state = Some(egui_state);
        self.window = Some(window);
        if let Some(bridge) = &self.cdmw_bridge {
            if let Err(error) = bridge.announce_ready() {
                self.status = format!("CDMW handshake failed: {error}");
                self.cdmw_exit_requested = true;
            } else {
                self.status.push_str(" · waiting for CDMW");
            }
        } else if self.cdmw_pending.is_some() {
            if let Err(error) = cdmw_session::announce_pending_ready(
                child_hwnd,
                self.embedded_parent_hwnd.unwrap_or(0),
                None,
            ) {
                error!("pending Mesh Editor helper could not announce itself: {error}");
                event_loop.exit();
                return;
            }
            // A request that arrived while the window was being made is answered now.
            self.poll_pending_session(event_loop);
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
        if self.embedded_parent_hwnd.is_some()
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
        self.sync_cdmw_host_scale(window.scale_factor() as f32);
        let egui_repaint = self
            .egui_state
            .as_mut()
            .is_some_and(|state| state.on_window_event(&window, &event).repaint);
        if egui_event_wants_redraw(egui_repaint, &event) {
            window.request_redraw();
        }
        let pointer_scale = self.egui_pixels_per_point(window.scale_factor());
        if self.capture_viewport_pointer_event(&event, pointer_scale) {
            window.request_redraw();
        }
        if self.capture_shortcut_numpad_event(&event) {
            window.request_redraw();
        }
        match event {
            WindowEvent::CloseRequested => {
                if let Some(bridge) = &mut self.cdmw_bridge
                    && !self.cdmw_finish_accepted
                {
                    let _ = bridge.cancel("Mesh Editor window closed");
                }
                self.leave_or_exit(event_loop);
            }
            WindowEvent::Resized(size) => {
                self.cancel_active_gesture("Resize cancelled the active gesture");
                self.pointer_events.clear();
                self.raw_primary_captured = false;
                self.raw_orbit_captured = false;
                self.raw_pan_captured = false;
                if let Some(renderer) = &mut self.renderer {
                    renderer.resize(size);
                }
                self.viewport_revision = self.viewport_revision.saturating_add(1);
                self.projection = None;
                window.request_redraw();
            }
            WindowEvent::Focused(false) => {
                self.cancel_active_gesture("Focus loss cancelled the active gesture");
                self.pointer_events.clear();
                self.raw_primary_captured = false;
                self.raw_orbit_captured = false;
                self.raw_pan_captured = false;
            }
            WindowEvent::RedrawRequested
                if window.is_visible() != Some(false) && window.is_minimized() != Some(true) =>
            {
                self.redraw(event_loop);
            }
            WindowEvent::DroppedFile(path) => {
                if let Some(bridge) = &self.cdmw_bridge {
                    let _ = bridge.publish_dropped_file(&path);
                }
            }
            _ => {}
        }
    }

    fn about_to_wait(&mut self, event_loop: &ActiveEventLoop) {
        self.poll_pending_session(event_loop);
        let changed = self.poll_loader()
            | self.poll_cdmw()
            | self.poll_pbr_paint()
            | self.poll_cdmw_tattoos()
            | self.send_waiting_cdmw_finish();
        if self.cdmw_pending.is_some() {
            self.poll_pending_session(event_loop);
        }
        if self.gpu_recovery.take_due(Instant::now())
            && let Some(window) = self.window.clone()
        {
            let restored = self
                .create_renderer(window.clone())
                .and_then(|mut renderer| {
                    renderer
                        .restore_egui_font_atlas(self.egui_context.fonts(|fonts| fonts.image()));
                    renderer.check_health().map_err(|error| error.to_string())?;
                    Ok(renderer)
                });
            match restored {
                Ok(renderer) => {
                    self.renderer = Some(renderer);
                    self.finish_renderer_replacement();
                    if let Some(bridge) = &self.cdmw_bridge {
                        let _ = bridge.report_renderer_state(true, &self.status);
                    }
                    window.request_redraw();
                }
                Err(error) => self.renderer_failed(error),
            }
        }
        if self
            .material_redraw_deadline
            .is_some_and(|deadline| deadline <= Instant::now())
        {
            self.material_redraw_deadline = None;
            if let Some(window) = &self.window {
                window.request_redraw();
            }
        }
        let deadline = self
            .gpu_recovery
            .deadline()
            .into_iter()
            .chain(self.material_redraw_deadline)
            .chain(self.cdmw_pbr_paint.persist.deadline())
            .chain(self.cdmw_tattoo.deadline())
            .min();
        event_loop.set_control_flow(deadline.map_or(ControlFlow::Wait, ControlFlow::WaitUntil));
        if changed && let Some(window) = &self.window {
            window.request_redraw();
        }
        if self.cdmw_exit_requested {
            self.leave_or_exit(event_loop);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn z_elongated_document() -> MeshDocument {
        let positions = vec![[-0.20, -0.04, -1.0], [0.20, -0.04, 1.0], [0.0, 0.04, 1.0]];
        MeshDocument {
            format: cdmw_formats::MeshFormat::Pac,
            source_sha256: String::new(),
            parser: "integrated-camera-test".to_owned(),
            lod_count_reported: 1,
            lods: vec![cdmw_formats::MeshLod {
                level: 0,
                submeshes: vec![cdmw_formats::Submesh {
                    name: "sword".to_owned(),
                    material: "sword".to_owned(),
                    normals: vec![[0.0, 0.0, 1.0]; positions.len()],
                    uvs: vec![[0.0, 0.0]; positions.len()],
                    shader_masks: Vec::new(),
                    tangents: Vec::new(),
                    source_vertex_indices: vec![0, 1, 2],
                    positions,
                    indices: vec![0, 1, 2],
                    source_range: cdmw_formats::SourceRange {
                        offset: 0,
                        length: 0,
                    },
                    vertex_stride: 0,
                    layout: "integrated-camera-test".to_owned(),
                }],
            }],
            warnings: Vec::new(),
            structural_fingerprint: String::new(),
        }
    }

    #[test]
    fn a_timed_repaint_wakes_the_editor_when_it_is_due() {
        let now = Instant::now();
        let delay = std::time::Duration::from_millis(160);
        assert_eq!(egui_repaint_deadline(delay, now), Some(now + delay));
        assert_eq!(egui_repaint_deadline(std::time::Duration::ZERO, now), None);
        assert_eq!(egui_repaint_deadline(std::time::Duration::MAX, now), None);
    }

    #[test]
    fn a_drawn_frame_never_asks_for_the_next_one() {
        assert!(!egui_event_wants_redraw(
            true,
            &WindowEvent::RedrawRequested
        ));
        assert!(egui_event_wants_redraw(
            true,
            &WindowEvent::CursorLeft {
                device_id: winit::event::DeviceId::dummy()
            }
        ));
        assert!(!egui_event_wants_redraw(
            false,
            &WindowEvent::CloseRequested
        ));
    }

    #[test]
    fn quarter_circle_gizmo_drag_produces_a_quarter_turn() {
        let angle = signed_screen_angle(Vec2::new(0.0, -10.0), Vec2::new(10.0, 0.0));
        assert!((angle - std::f32::consts::FRAC_PI_2).abs() < 1.0e-6);
    }

    #[test]
    fn latency_window_is_bounded_and_reports_nearest_rank_p95() {
        let mut samples = VecDeque::new();
        for value in 1..=300 {
            push_latency_sample(&mut samples, f64::from(value));
        }
        assert_eq!(samples.len(), LATENCY_SAMPLE_WINDOW);
        assert_eq!(samples.front(), Some(&45.0));
        assert_eq!(percentile95(&samples), Some(288.0));
    }

    #[test]
    fn embedded_parent_hwnd_requires_and_accepts_cdmw_session_mode() {
        let options = parse_startup_options_from(
            [
                "--cdmw-session",
                "session.json",
                "--embedded-parent-hwnd",
                "4242",
            ]
            .into_iter()
            .map(str::to_owned),
        )
        .unwrap_or_else(|error| panic!("embedded options failed: {error}"));
        assert_eq!(options.cdmw_session, Some(PathBuf::from("session.json")));
        assert_eq!(options.embedded_parent_hwnd, Some(4242));

        let standalone = parse_startup_options_from(
            ["--embedded-parent-hwnd", "4242"]
                .into_iter()
                .map(str::to_owned),
        );
        assert!(standalone.is_err());
    }

    #[test]
    fn a_pending_helper_needs_a_parent_and_takes_no_session_of_its_own() {
        let parse = |arguments: &[&str]| {
            parse_startup_options_from(arguments.iter().map(|value| (*value).to_owned()))
        };
        let pending = parse(&["--cdmw-session-pending", "--embedded-parent-hwnd", "4242"])
            .unwrap_or_else(|error| panic!("pending options failed: {error}"));
        assert!(pending.cdmw_session_pending && pending.cdmw_session.is_none());
        assert_eq!(pending.embedded_parent_hwnd, Some(4242));
        assert!(parse(&["--cdmw-session-pending"]).is_err());
        for other in [
            &["--cdmw-session", "session.json"][..],
            &["--cdmw-preview-session", "preview.json"][..],
            &["--mesh", "model.pac"][..],
        ] {
            let mut arguments = vec!["--cdmw-session-pending", "--embedded-parent-hwnd", "4242"];
            arguments.extend_from_slice(other);
            assert!(parse(&arguments).is_err(), "{other:?}");
        }
    }

    #[test]
    fn preview_capture_cli_bounds_thumbnail_size() {
        for size in ["0", "63", "2049", "wrong"] {
            assert!(
                parse_startup_options_from(
                    [
                        "--capture-cdmw-preview-session",
                        "manifest.json",
                        "--capture-output",
                        "preview.bmp",
                        "--capture-size",
                        size
                    ]
                    .into_iter()
                    .map(str::to_owned)
                )
                .is_err()
            );
        }
        assert!(
            parse_startup_options_from(["--capture-size", "256"].into_iter().map(str::to_owned))
                .is_err()
        );
        let options = parse_startup_options_from(
            [
                "--capture-cdmw-preview-session",
                "manifest.json",
                "--capture-output",
                "preview.bmp",
                "--capture-size",
                "256",
            ]
            .into_iter()
            .map(str::to_owned),
        )
        .unwrap();
        assert_eq!(options.capture_size, Some(256));
    }

    #[test]
    fn preview_capture_cli_is_exclusive_and_requires_an_output() {
        let options = parse_startup_options_from(
            [
                "--capture-cdmw-preview-session",
                "manifest.json",
                "--capture-output",
                "preview.bmp",
                "--capture-report-json",
                "preview.json",
                "--capture-yaw-degrees",
                "-35",
                "--capture-pitch-degrees",
                "20",
                "--capture-material-index",
                "7",
                "--capture-lighting-preset",
                "studio_fixed",
            ]
            .into_iter()
            .map(str::to_owned),
        )
        .unwrap_or_else(|error| panic!("preview capture options failed: {error}"));
        assert_eq!(
            options.capture_cdmw_preview_session,
            Some(PathBuf::from("manifest.json"))
        );
        assert_eq!(options.capture_output, Some(PathBuf::from("preview.bmp")));
        assert_eq!(
            options.capture_camera(),
            Some(HeadlessMaterialCaptureCamera {
                yaw_degrees: -35.0,
                pitch_degrees: 20.0,
            })
        );
        assert_eq!(options.capture_material_index, Some(7));
        assert_eq!(
            options.capture_lighting_preset,
            Some(cdmw_render_wgpu::LightingPreset::StudioFixed)
        );
        assert!(
            parse_startup_options_from(
                ["--capture-lighting-preset", "sunset"]
                    .into_iter()
                    .map(str::to_owned)
            )
            .is_err()
        );

        let missing_output = parse_startup_options_from(
            ["--capture-cdmw-preview-session", "manifest.json"]
                .into_iter()
                .map(str::to_owned),
        );
        assert!(missing_output.is_err());

        let conflicting = parse_startup_options_from(
            [
                "--capture-cdmw-session",
                "editor.json",
                "--capture-cdmw-preview-session",
                "preview.json",
                "--capture-output",
                "capture.bmp",
            ]
            .into_iter()
            .map(str::to_owned),
        );
        assert!(conflicting.is_err());

        let incomplete_camera = parse_startup_options_from(
            [
                "--capture-cdmw-preview-session",
                "manifest.json",
                "--capture-output",
                "preview.bmp",
                "--capture-yaw-degrees",
                "0",
            ]
            .into_iter()
            .map(str::to_owned),
        );
        assert!(incomplete_camera.is_err());

        let audit = parse_startup_options_from(
            [
                "--capture-cdmw-preview-session",
                "manifest.json",
                "--capture-audit-output",
                "audit-evidence",
                "--capture-audit-full-model-only",
                "--capture-audit-repetitions",
                "20",
            ]
            .into_iter()
            .map(str::to_owned),
        )
        .unwrap_or_else(|error| panic!("audit capture options failed: {error}"));
        assert_eq!(
            audit.capture_audit_output,
            Some(PathBuf::from("audit-evidence"))
        );
        assert!(audit.capture_audit_full_model_only);
        assert_eq!(audit.capture_audit_repetitions, Some(20));

        let orphaned_full_model_only = parse_startup_options_from(
            ["--capture-audit-full-model-only"]
                .into_iter()
                .map(str::to_owned),
        );
        assert!(orphaned_full_model_only.is_err());

        let orphaned_repetitions = parse_startup_options_from(
            ["--capture-audit-repetitions", "20"]
                .into_iter()
                .map(str::to_owned),
        );
        assert!(orphaned_repetitions.is_err());

        let repetitions_with_regions = parse_startup_options_from(
            [
                "--capture-cdmw-preview-session",
                "manifest.json",
                "--capture-audit-output",
                "audit-evidence",
                "--capture-audit-repetitions",
                "20",
            ]
            .into_iter()
            .map(str::to_owned),
        );
        assert!(repetitions_with_regions.is_err());

        let zero_repetitions = parse_startup_options_from(
            [
                "--capture-cdmw-preview-session",
                "manifest.json",
                "--capture-audit-output",
                "audit-evidence",
                "--capture-audit-full-model-only",
                "--capture-audit-repetitions",
                "0",
            ]
            .into_iter()
            .map(str::to_owned),
        );
        assert!(zero_repetitions.is_err());

        let conflicting_outputs = parse_startup_options_from(
            [
                "--capture-cdmw-preview-session",
                "manifest.json",
                "--capture-output",
                "preview.bmp",
                "--capture-audit-output",
                "audit-evidence",
            ]
            .into_iter()
            .map(str::to_owned),
        );
        assert!(conflicting_outputs.is_err());

        let with_background = parse_startup_options_from(
            [
                "--capture-cdmw-preview-session",
                "manifest.json",
                "--capture-output",
                "preview.bmp",
                "--capture-background",
                "#6E727A",
            ]
            .into_iter()
            .map(str::to_owned),
        )
        .unwrap_or_else(|error| panic!("capture background options failed: {error}"));
        let bg = with_background
            .capture_background
            .expect("capture_background should be parsed");
        assert!((bg[0] - 110.0 / 255.0).abs() < 1e-6);
        assert!((bg[1] - 114.0 / 255.0).abs() < 1e-6);
        assert!((bg[2] - 122.0 / 255.0).abs() < 1e-6);
        assert!((bg[3] - 1.0).abs() < 1e-6);

        assert!(
            parse_startup_options_from(
                [
                    "--capture-cdmw-preview-session",
                    "manifest.json",
                    "--capture-output",
                    "preview.bmp",
                    "--capture-background",
                    "not-a-hex",
                ]
                .into_iter()
                .map(str::to_owned),
            )
            .is_err()
        );
        assert!(
            parse_startup_options_from(
                [
                    "--capture-cdmw-preview-session",
                    "manifest.json",
                    "--capture-audit-output",
                    "audit-evidence",
                    "--capture-background",
                    "#6E727A",
                ]
                .into_iter()
                .map(str::to_owned),
            )
            .is_err()
        );
    }

    #[test]
    fn integrated_session_applies_the_startup_broadside_camera() {
        let root = tempfile::tempdir().unwrap_or_else(|error| panic!("tempdir failed: {error}"));
        let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "camera-session", 1, 0);

        let mut application = LabApplication::new_cdmw(bridge, z_elongated_document(), None)
            .unwrap_or_else(|error| panic!("integrated application failed: {error}"));

        assert!(application.cdmw_mode());
        assert!(application.camera.forward().x.abs() > 0.75);
        assert!(application.camera.forward().y.abs() > 0.40);
        assert!(application.camera.forward().z.abs() < 1.0e-5);
        let viewport = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1_600.0, 600.0));
        application.update_viewport_rect(viewport);
        let projected = application
            .mesh
            .as_ref()
            .unwrap_or_else(|| panic!("integrated mesh missing"))
            .vertices()
            .map(|(_, vertex)| {
                application
                    .camera
                    .project(Vec3::from_array(vertex.position), viewport)
                    .unwrap_or_else(|| panic!("integrated weapon point did not project"))
            })
            .collect::<Vec<_>>();
        assert!(projected.iter().all(|point| point.inside_view));
        let minimum_x = projected
            .iter()
            .map(|point| point.screen.x)
            .fold(f32::INFINITY, f32::min);
        let maximum_x = projected
            .iter()
            .map(|point| point.screen.x)
            .fold(f32::NEG_INFINITY, f32::max);
        assert!(maximum_x - minimum_x > viewport.width() * 0.75);
    }

    #[test]
    fn parts_picked_while_viewing_carry_over_to_the_session() {
        let root = tempfile::tempdir().unwrap_or_else(|error| panic!("tempdir failed: {error}"));
        let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "kept-parts", 1, 0);
        let mut application = LabApplication::new_cdmw(bridge, z_elongated_document(), None)
            .unwrap_or_else(|error| panic!("integrated application failed: {error}"));

        application.kept_hidden_parts = Some(HashSet::from([0]));
        application.kept_selected_parts = Some(HashSet::from([0]));
        application.apply_kept_view_parts();
        assert_eq!(application.cdmw_hidden_parts, HashSet::from([0]));
        let selected = &application
            .mesh
            .as_ref()
            .map(|mesh| mesh.selection.submeshes.clone());
        assert_eq!(selected.as_ref(), Some(&HashSet::from([0])));

        // A part list that does not match the session's keeps nothing.
        application.cdmw_hidden_parts.clear();
        let _ = application
            .mesh
            .as_mut()
            .map(|mesh| mesh.set_selection(cdmw_mesh::Selection::default()));
        application.kept_hidden_parts = Some(HashSet::from([3]));
        application.kept_selected_parts = Some(HashSet::from([3]));
        application.apply_kept_view_parts();
        assert!(application.cdmw_hidden_parts.is_empty());
        assert!(
            application
                .mesh
                .as_ref()
                .is_some_and(|mesh| mesh.selection.submeshes.is_empty())
        );
        assert!(
            application.kept_hidden_parts.is_none() && application.kept_selected_parts.is_none()
        );
    }

    #[test]
    fn material_audit_angles_are_relative_to_the_integrated_broadside_camera() {
        let snapshot = WorkingMesh::from_document_lod(&z_elongated_document(), 0)
            .expect("elongated audit mesh")
            .draw_snapshot();
        let base = material_audit_base_camera(&snapshot);
        let front = material_audit_paths(
            Path::new("audit"),
            "full_model",
            "front",
            base,
            0.0,
            0.0,
            None,
            0,
        );
        assert!((front.camera.yaw_degrees - 90.0).abs() < 1.0e-4);
        assert!((front.camera.pitch_degrees + 35.0).abs() < 1.0e-4);
        let oblique = material_audit_paths(
            Path::new("audit"),
            "material_region",
            "oblique",
            base,
            -35.0,
            20.0,
            Some(2),
            0,
        );
        assert!((oblique.camera.yaw_degrees - 55.0).abs() < 1.0e-4);
        assert!((oblique.camera.pitch_degrees + 15.0).abs() < 1.0e-4);
        assert_eq!(oblique.material_index, Some(2));
    }

    #[test]
    fn material_audit_reports_source_reuse_and_rejects_duplicate_runtime_upload_keys() {
        let source = material_audit_source_dds_metrics(
            Some(&PreviewCoreMaterialGraph {
                schema_version: 1,
                graph_version: 4,
                semantics_version: 10,
                quality: "full".to_owned(),
                resources_included: true,
                source_edge_count: 9,
                unique_resource_count: 3,
                copied_resource_count: 3,
                unique_resource_bytes: 512,
                materials: Vec::new(),
            }),
            &crate::preview_core_material::PreviewCoreMaterialCompositionMetrics {
                source_reference_count: 9,
                unique_source_dds_count: 3,
                source_dds_decode_count: 3,
                decoded_source_bytes: 512,
                decoded_rgba8_bytes: 768,
                decoded_source_sha256: vec!["a".repeat(64), "b".repeat(64), "c".repeat(64)],
                validated_source_sha256: vec!["a".repeat(64), "b".repeat(64), "c".repeat(64)],
                gpu_layer_material_count: 0,
            },
        );
        assert_eq!(source["reused_logical_reference_count"], 6);
        assert_eq!(source["each_source_binary_decoded_at_most_once"], true);
        assert_eq!(source["full_source_decode_complete"], true);
        assert_eq!(source["observed_source_dds_decode_count"], 3);

        let bytes = cdmw_texture::synthetic::rgba8_checker_dds();
        let resource = |role| CdmwTextureResource {
            label: format!("{role:?}"),
            metadata: cdmw_texture::inspect_dds(&bytes, role).expect("DDS metadata"),
            bytes: bytes.clone().into(),
            role,
            material_indices_by_lod: vec![vec![0]],
        };
        let distinct_interpretations = [
            resource(cdmw_texture::TextureRole::BaseColor),
            resource(cdmw_texture::TextureRole::LayerMask),
        ];
        let metrics = material_audit_runtime_dds_metrics(&distinct_interpretations, &[])
            .expect("distinct role interpretations");
        assert_eq!(metrics["logical_resource_count"], 2);
        assert_eq!(metrics["resource_count"], 1);
        assert_eq!(metrics["unique_upload_key_count"], 1);
        assert_eq!(metrics["unique_binary_count"], 1);
        assert_eq!(metrics["reused_logical_resource_count"], 1);
        assert_eq!(metrics["upload_key"], "dds_sha256");
        assert_eq!(metrics["no_duplicate_upload_keys"], true);

        let duplicate = [
            resource(cdmw_texture::TextureRole::BaseColor),
            resource(cdmw_texture::TextureRole::BaseColor),
        ];
        let duplicate_metrics =
            material_audit_runtime_dds_metrics(&duplicate, &[]).expect("shared physical upload");
        assert_eq!(duplicate_metrics["resource_count"], 1);
        assert_eq!(duplicate_metrics["logical_duplicate_binding_count"], 1);
    }

    #[test]
    fn configured_materials_signature_matches_identical_state_and_detects_changes() {
        let root = tempfile::tempdir().unwrap_or_else(|error| panic!("tempdir failed: {error}"));
        let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "sig-test", 1, 0);
        let mut application = LabApplication::new_cdmw(bridge, z_elongated_document(), None)
            .unwrap_or_else(|error| panic!("integrated application failed: {error}"));

        let bytes: Arc<[u8]> = cdmw_texture::synthetic::rgba8_checker_dds().into();
        let metadata = cdmw_texture::inspect_dds(&bytes, cdmw_texture::TextureRole::BaseColor)
            .expect("DDS metadata");
        let sha_upper = metadata.source_sha256.trim().to_ascii_uppercase();
        application.cdmw_texture_resources = vec![loaded_cdmw_texture(CdmwTextureResource {
            label: "base".to_owned(),
            metadata,
            bytes: Arc::clone(&bytes),
            role: cdmw_texture::TextureRole::BaseColor,
            material_indices_by_lod: vec![vec![0]],
        })];

        let resident = application.collect_resident_texture_bytes();
        assert!(
            resident
                .get(&sha_upper)
                .is_some_and(|resident_bytes| Arc::ptr_eq(resident_bytes, &bytes)),
            "collect_resident_texture_bytes must share resident Arc<[u8]> by uppercase SHA-256"
        );

        let sig_a = application.cdmw_configured_materials_signature();
        let sig_b = application.cdmw_configured_materials_signature();
        assert_eq!(sig_a, sig_b);

        application.active_lod_index = 1;
        assert_ne!(sig_a, application.cdmw_configured_materials_signature());

        application.active_lod_index = 0;
        application.cdmw_texture_resources[0].role = cdmw_texture::TextureRole::Normal;
        assert_ne!(sig_a, application.cdmw_configured_materials_signature());
    }

    #[test]
    fn pbr_paint_disarms_on_browsing_and_orbit_and_selection_tracks_touched_vertices() {
        let root = tempfile::tempdir().expect("temp dir");
        let bridge = CdmwBridge::for_test(root.path().to_path_buf(), "pbr-disarm", 1, 0);
        let mut application =
            LabApplication::new_cdmw(bridge, z_elongated_document(), None).expect("app");
        let snap = {
            let mesh = application.mesh.as_ref().expect("mesh");
            mesh.draw_snapshot()
        };
        let stack = cdmw_texel::TextureSetStack::from_crimson_desert_maps(16, 16, None, None, None)
            .expect("stack");
        application.cdmw_pbr_paint.session =
            Some(cdmw_paint::PaintSession::new(snap, stack, false).expect("paint"));
        application.cdmw_pbr_paint.active = true;
        assert!(application.cdmw_pbr_paint.is_painting_active());

        // Browsing suspends active paint and restores it on return.
        application.set_cdmw_browsing(true);
        assert!(!application.cdmw_pbr_paint.active);
        assert!(application.cdmw_pbr_paint.browsing_saved_active);
        application.set_cdmw_browsing(false);
        assert!(application.cdmw_pbr_paint.active);

        // Switching to Orbit mode disarms paint.
        application.handle_actions(vec![UiAction::OrbitMode]);
        assert!(!application.cdmw_pbr_paint.active);

        // SelectionGesture tracks touched vertices even if Replace produces no net change.
        let mesh = application.mesh.as_ref().expect("mesh");
        let gesture = SelectionGesture::new(
            mesh,
            SelectionTool::Brush,
            SelectionDomain::Vertex,
            SelectionOperation::Replace,
            true,
            Vec2::ZERO,
            0.1,
        );
        assert!(!gesture.touched_vertices());
    }
}
