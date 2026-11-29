//! Optional embedded New Item UI. The ordinary Mesh Editor route is unchanged.

mod capture;
pub(crate) mod fonts;
mod model;
mod view;

use anyhow::{Context, Result, bail};
pub(crate) use model::MAX_MESSAGE_BYTES;
pub(crate) use model::PROTOCOL;
use model::{Input, State};
use serde_json::{Value, json};
use std::collections::VecDeque;
use std::io::{BufRead, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, mpsc};
use std::time::{Duration, Instant};
use view::{PresentationView, apply_theme};
use winit::application::ApplicationHandler;
use winit::event::WindowEvent;
use winit::event_loop::{ActiveEventLoop, ControlFlow, EventLoop};
use winit::window::{Window, WindowId};

pub fn control_contract() -> Value {
    json!({"protocol":PROTOCOL,"entry_point":"--cdmw-new-item-session",
           "headless_entry_point":"--new-item-ui-document","native_controls":true})
}

fn sync_host_scale(context: &egui::Context, theme: &Value, window_scale: f32) {
    // Embedded child HWNDs can retain winit's original monitor scale; the Qt host
    // sends its own, which text, hit boxes, IME placement and portals all follow.
    if let Some(host_scale) = crate::host_scale::host_scale(theme.get("pixels_per_point")) {
        crate::host_scale::apply(context, host_scale, window_scale);
    }
}

fn enqueue_input(requests: &mut VecDeque<Input>, input: Input) {
    if matches!(
        input.action,
        "text" | "number" | "cell" | "range" | "resize_dialog"
    ) {
        requests.retain(|queued| {
            queued.edit_key() != input.edit_key() || queued.action != input.action
        });
    }
    if requests.len() < 128 {
        requests.push_back(input);
    }
}

fn rebase_pending_inputs(requests: &mut VecDeque<Input>, previous: &Input, state: &State) {
    for pending in requests {
        // Text acknowledgements must also carry an immediately queued Enter or blur.
        // Geometry acknowledgements change the dialog's presentation revision.
        // Preserve the final drag sample and an immediately following close.
        if pending.control == previous.control
            && (matches!(
                pending.action,
                "text" | "number" | "cell" | "finish_edit" | "submit" | "resize_dialog"
            ) || previous.action == "resize_dialog" && pending.action == "close_dialog")
            && let Some(revision) = state.root.find_revision(&pending.control).or_else(|| {
                state
                    .dialogs
                    .iter()
                    .find_map(|dialog| dialog.find_revision(&pending.control))
            })
        {
            pending.revision = revision;
        }
    }
}

pub fn try_run() -> Result<bool> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let Some(mode) = args.first().map(String::as_str) else {
        return Ok(false);
    };
    if mode != "--cdmw-new-item-session" && mode != "--new-item-ui-document" {
        return Ok(false);
    }
    let path = args
        .get(1)
        .context("New Item UI requires its session/document path")?;
    let mut parent = None;
    let mut report = None;
    let mut capture = None;
    let mut size = [1440u32, 960u32];
    let mut index = 2;
    while index < args.len() {
        let value = args
            .get(index + 1)
            .context("Missing New Item UI option value")?;
        match args[index].as_str() {
            "--embedded-parent-hwnd" => parent = Some(value.parse::<u64>()?),
            "--new-item-ui-report" => report = Some(PathBuf::from(value)),
            "--capture-new-item-ui" => capture = Some(PathBuf::from(value)),
            "--width" => size[0] = value.parse()?,
            "--height" => size[1] = value.parse()?,
            other => bail!("Unknown New Item UI option: {other}"),
        }
        index += 2;
    }
    if !(320..=8192).contains(&size[0]) || !(240..=8192).contains(&size[1]) {
        bail!("Invalid New Item UI size");
    }
    let data = read_bounded(Path::new(path))?;
    if mode == "--new-item-ui-document" {
        let state: State = serde_json::from_slice(&data)?;
        state.validate(&state.session)?;
        let report = report.context("Headless New Item UI requires --new-item-ui-report")?;
        headless_report(&state, &report, capture.as_deref(), size)?;
        return Ok(true);
    }
    let manifest: Value = serde_json::from_slice(&data)?;
    let session = manifest["session"]
        .as_str()
        .context("Missing New Item UI session")?
        .to_owned();
    if manifest["protocol"] != PROTOCOL || session.len() > 64 {
        bail!("Invalid New Item UI manifest");
    }
    let parent = parent
        .filter(|parent| *parent != 0)
        .context("New Item UI requires an embedded parent HWND")?;
    let event_loop = EventLoop::<()>::with_user_event().build()?;
    let proxy = event_loop.create_proxy();
    let (sender, receiver) = mpsc::sync_channel(8);
    std::thread::Builder::new()
        .name("new-item-ui-input".into())
        .spawn(move || {
            let stdin = std::io::stdin();
            let mut reader = stdin.lock();
            loop {
                let mut line = Vec::new();
                let read = reader
                    .by_ref()
                    .take((MAX_MESSAGE_BYTES + 1) as u64)
                    .read_until(b'\n', &mut line);
                let result = match read {
                    Ok(0) => Err("The New Item host closed its input stream.".to_owned()),
                    Ok(_) if line.len() > MAX_MESSAGE_BYTES => {
                        Err("New Item message exceeds its limit.".to_owned())
                    }
                    Ok(_) => serde_json::from_slice(&line).map_err(|error| error.to_string()),
                    Err(error) => Err(error.to_string()),
                };
                let terminal = result.is_err();
                if sender.send(result).is_err() {
                    break;
                }
                let _ = proxy.send_event(());
                if terminal {
                    break;
                }
            }
        })?;
    let mut app = Application {
        session,
        parent,
        page_id: None,
        shared_gpu: None,
        closed: false,
        receiver,
        context: egui::Context::default(),
        window: None,
        input: None,
        renderer: None,
        gpu_recovery: cdmw_render_wgpu::GpuRecovery::default(),
        surface_failures: 0,
        state: None,
        view: PresentationView::default(),
        cached_images: std::collections::HashMap::new(),
        textures: egui::TexturesDelta::default(),
        requests: VecDeque::new(),
        next_request: 0,
        in_flight: None,
        last_layout: String::new(),
        error: None,
        next_repaint: None,
        numpad_presses: Vec::new(),
        direct_chords: Vec::new(),
        modifiers: egui::Modifiers::NONE,
    };
    event_loop.run_app(&mut app)?;
    if let Some(error) = app.error {
        bail!("{error}");
    }
    Ok(true)
}

fn read_bounded(path: &Path) -> Result<Vec<u8>> {
    let file = std::fs::File::open(path)?;
    if file.metadata()?.len() > MAX_MESSAGE_BYTES as u64 {
        bail!("New Item document exceeds its limit");
    }
    let mut data = Vec::new();
    file.take((MAX_MESSAGE_BYTES + 1) as u64)
        .read_to_end(&mut data)?;
    if data.len() > MAX_MESSAGE_BYTES {
        bail!("New Item document changed beyond its limit");
    }
    Ok(data)
}

fn emit_line(message: &Value) -> Result<()> {
    let mut output = std::io::stdout().lock();
    serde_json::to_writer(&mut output, message)?;
    output.write_all(b"\n")?;
    output.flush()?;
    Ok(())
}

fn headless_report(
    state: &State,
    report: &Path,
    capture: Option<&Path>,
    size: [u32; 2],
) -> Result<()> {
    let context = egui::Context::default();
    apply_theme(&context, &state.theme);
    crate::shortcuts::apply_app_command_chords(&state.theme);
    let mut view = PresentationView::default();
    load_images(&context, &mut view, state)?;
    let mut textures = egui::TexturesDelta::default();
    let mut last_output = None;
    for frame in 0..3 {
        let input = egui::RawInput {
            screen_rect: Some(egui::Rect::from_min_size(
                egui::Pos2::ZERO,
                egui::vec2(size[0] as f32, size[1] as f32),
            )),
            // Capture settled windows, after their opening fade and sizing pass.
            time: Some(frame as f64 * 0.25),
            ..Default::default()
        };
        let mut output = context.run_ui(input, |ui| view.draw(ui, state));
        textures.append(std::mem::take(&mut output.textures_delta));
        last_output = Some(output);
    }
    let adapter = if let (Some(path), Some(output)) = (capture, last_output) {
        let jobs = context.tessellate(output.shapes, output.pixels_per_point);
        Some(pollster::block_on(capture::write_png(
            path,
            size,
            output.pixels_per_point,
            &jobs,
            &textures,
        ))?)
    } else {
        None
    };
    textures.clear();
    std::fs::write(
        report,
        serde_json::to_vec_pretty(&json!({
            "schema": "cdmw_new_item_headless_layout_v1", "size": size,
            "controls": view.rects, "portals": view.portals, "errors": view.errors,
            "unsupported": state.unsupported, "generation": state.generation,
            "gpu_adapter": adapter, "capture": capture,
        }))?,
    )?;
    Ok(())
}

fn load_images(context: &egui::Context, view: &mut PresentationView, state: &State) -> Result<()> {
    let mut unused = std::collections::HashMap::new();
    load_images_cached(context, view, state, &mut unused)
}

fn load_images_cached(
    context: &egui::Context,
    view: &mut PresentationView,
    state: &State,
    cached_images: &mut std::collections::HashMap<String, egui::ColorImage>,
) -> Result<()> {
    view.textures
        .retain(|key, _| state.assets.contains_key(key));
    cached_images.retain(|key, _| state.assets.contains_key(key));
    for (id, image) in &state.assets {
        if view.textures.contains_key(id) {
            continue;
        }
        if image.png_hex.is_empty() || image.png_hex.len() % 2 != 0 {
            bail!("Invalid New Item image encoding");
        }
        let bytes: Result<Vec<_>, _> = image
            .png_hex
            .as_bytes()
            .chunks_exact(2)
            .map(|pair| {
                std::str::from_utf8(pair)
                    .ok()
                    .and_then(|text| u8::from_str_radix(text, 16).ok())
                    .ok_or(())
            })
            .collect();
        let bytes = bytes.map_err(|_| anyhow::anyhow!("Invalid New Item image encoding"))?;
        let mut decoder = png::Decoder::new(std::io::Cursor::new(bytes));
        decoder.set_transformations(png::Transformations::EXPAND | png::Transformations::STRIP_16);
        let mut reader = decoder.read_info()?;
        if reader.info().width != image.width || reader.info().height != image.height {
            bail!("New Item image dimensions differ");
        }
        let mut buffer = vec![
            0;
            reader
                .output_buffer_size()
                .context("Invalid image buffer size")?
        ];
        let info = reader.next_frame(&mut buffer)?;
        let data = &buffer[..info.buffer_size()];
        let color = match info.color_type {
            png::ColorType::Rgba => egui::ColorImage::from_rgba_unmultiplied(
                [info.width as usize, info.height as usize],
                data,
            ),
            png::ColorType::Rgb => {
                egui::ColorImage::from_rgb([info.width as usize, info.height as usize], data)
            }
            png::ColorType::Grayscale => {
                let rgb: Vec<u8> = data.iter().flat_map(|value| [*value; 3]).collect();
                egui::ColorImage::from_rgb([info.width as usize, info.height as usize], &rgb)
            }
            png::ColorType::GrayscaleAlpha => {
                let rgba: Vec<u8> = data
                    .chunks_exact(2)
                    .flat_map(|pair| [pair[0], pair[0], pair[0], pair[1]])
                    .collect();
                egui::ColorImage::from_rgba_unmultiplied(
                    [info.width as usize, info.height as usize],
                    &rgba,
                )
            }
            _ => bail!("Unsupported New Item image colour format"),
        };
        cached_images.insert(id.clone(), color.clone());
        view.textures.insert(
            id.clone(),
            context.load_texture(id, color, egui::TextureOptions::LINEAR),
        );
    }
    Ok(())
}

pub(crate) struct Application {
    session: String,
    parent: u64,
    /// Set when the page is a window of the engine process (P4 V5): every line
    /// it writes names it, and closing closes the window, not the process.
    page_id: Option<String>,
    shared_gpu: Option<cdmw_render_wgpu::SharedGpu>,
    closed: bool,
    receiver: mpsc::Receiver<Result<Value, String>>,
    context: egui::Context,
    window: Option<Arc<Window>>,
    input: Option<egui_winit::State>,
    renderer: Option<cdmw_render_wgpu::EguiWindowRenderer>,
    gpu_recovery: cdmw_render_wgpu::GpuRecovery,
    surface_failures: u32,
    state: Option<State>,
    view: PresentationView,
    cached_images: std::collections::HashMap<String, egui::ColorImage>,
    textures: egui::TexturesDelta,
    requests: VecDeque<Input>,
    next_request: u64,
    in_flight: Option<(u64, Input)>,
    last_layout: String,
    error: Option<String>,
    next_repaint: Option<Instant>,
    /// Numpad presses since the last frame, so a palette key on the numpad is
    /// told from its top-row twin (review of 59fd00c5e).
    numpad_presses: Vec<(egui::Key, crate::shortcuts::NumpadKey)>,
    /// Numpad presses egui-winit drops (e.g. NumpadMultiply), captured directly.
    direct_chords: Vec<crate::shortcuts::KeyChord>,
    modifiers: egui::Modifiers,
}

/// Open a page as a window of the engine process (P4 V5): its input comes from
/// the returned sender, its lines name `page_id`, and it draws on `gpu`.
pub(crate) fn open_in_engine(
    manifest_path: &Path,
    parent: u64,
    page_id: String,
    gpu: cdmw_render_wgpu::SharedGpu,
) -> Result<(Application, mpsc::SyncSender<Result<Value, String>>)> {
    let manifest: Value = serde_json::from_slice(&read_bounded(manifest_path)?)?;
    let session = manifest["session"]
        .as_str()
        .context("Missing New Item UI session")?
        .to_owned();
    if manifest["protocol"] != PROTOCOL || session.len() > 64 || parent == 0 {
        bail!("Invalid New Item UI manifest");
    }
    let (sender, receiver) = mpsc::sync_channel(ENGINE_PAGE_QUEUE);
    let app = Application {
        session,
        parent,
        page_id: Some(page_id),
        shared_gpu: Some(gpu),
        closed: false,
        receiver,
        context: egui::Context::default(),
        window: None,
        input: None,
        renderer: None,
        gpu_recovery: cdmw_render_wgpu::GpuRecovery::default(),
        surface_failures: 0,
        state: None,
        view: PresentationView::default(),
        cached_images: std::collections::HashMap::new(),
        textures: egui::TexturesDelta::default(),
        requests: VecDeque::new(),
        next_request: 0,
        in_flight: None,
        last_layout: String::new(),
        error: None,
        next_repaint: None,
        numpad_presses: Vec::new(),
        direct_chords: Vec::new(),
        modifiers: egui::Modifiers::NONE,
    };
    Ok((app, sender))
}

/// Lines queued for a page in the engine; its host sends a state about ten
/// times a second and waits for each acknowledgement.
const ENGINE_PAGE_QUEUE: usize = 64;

impl Application {
    pub(crate) fn page_id(&self) -> Option<&str> {
        self.page_id.as_deref()
    }

    pub(crate) fn window_id(&self) -> Option<WindowId> {
        self.window.as_ref().map(|window| window.id())
    }

    pub(crate) fn is_closed(&self) -> bool {
        self.closed
    }

    /// `page_close` from CDMW: the engine drops this page.
    pub(crate) fn close_in_engine(&mut self) {
        self.closed = true;
    }

    /// One whole line to CDMW, naming this page when the engine hosts it.
    fn emit(&self, message: &Value) -> Result<()> {
        match &self.page_id {
            Some(page_id) => {
                let mut message = message.clone();
                if let Some(object) = message.as_object_mut() {
                    object.insert("page_id".to_owned(), json!(page_id));
                }
                emit_line(&message)
            }
            None => emit_line(message),
        }
    }

    /// End the page: the process for a page of its own, only the window in the engine.
    fn exit(&mut self, event_loop: &ActiveEventLoop) {
        if self.page_id.is_some() {
            self.closed = true;
        } else {
            event_loop.exit();
        }
    }

    fn make_standalone_renderer(
        &self,
        window: Arc<Window>,
    ) -> Result<cdmw_render_wgpu::EguiWindowRenderer> {
        Ok(pollster::block_on(
            cdmw_render_wgpu::EguiWindowRenderer::new(window),
        )?)
    }

    fn make_renderer(&self, window: Arc<Window>) -> Result<cdmw_render_wgpu::EguiWindowRenderer> {
        if let Some(gpu) = &self.shared_gpu
            && let Ok(renderer) = cdmw_render_wgpu::EguiWindowRenderer::new_on(gpu, window.clone())
        {
            return Ok(renderer);
        }
        self.make_standalone_renderer(window)
    }

    fn poll_messages(&mut self, event_loop: &ActiveEventLoop) -> Result<bool> {
        let mut changed = false;
        while let Ok(message) = self.receiver.try_recv() {
            let message = message.map_err(|error| anyhow::anyhow!(error))?;
            if message["protocol"] != PROTOCOL || message["session"] != self.session {
                bail!("New Item session message mismatch");
            }
            match message["type"].as_str() {
                Some("state") => {
                    let state: State = serde_json::from_value(message)?;
                    state.validate(&self.session)?;
                    if self
                        .state
                        .as_ref()
                        .is_some_and(|current| state.generation <= current.generation)
                    {
                        continue;
                    }
                    if let Some((request, previous)) = &self.in_flight
                        && state.last_request >= *request
                    {
                        self.view.acknowledge(previous);
                        rebase_pending_inputs(&mut self.requests, previous, &state);
                        self.in_flight = None;
                    }
                    apply_theme(&self.context, &state.theme);
                    crate::shortcuts::apply_app_command_chords(&state.theme);
                    load_images_cached(
                        &self.context,
                        &mut self.view,
                        &state,
                        &mut self.cached_images,
                    )?;
                    self.emit(
                        &json!({"protocol":PROTOCOL,"type":"state_received","session":self.session,"generation":state.generation}),
                    )?;
                    self.state = Some(state);
                    changed = true;
                }
                Some("rejected") => {
                    self.view.reject_edits();
                    self.in_flight = None;
                    self.requests.clear();
                    changed = true;
                }
                Some("shutdown") => {
                    self.exit(event_loop);
                }
                Some("focus") => {
                    if let Some(window) = &self.window {
                        let _ = cdmw_win32_embed::focus_child_window(window);
                    }
                    changed = true;
                }
                Some("ack") => {}
                _ => bail!("Unknown New Item host message"),
            }
        }
        self.send_next()?;
        Ok(changed)
    }

    fn poll(&mut self, event_loop: &ActiveEventLoop) -> Result<()> {
        let changed = self.poll_messages(event_loop)?;
        if changed
            && let Some(window) = &self.window
            && window.is_visible() != Some(false)
        {
            window.request_redraw();
        }
        Ok(())
    }

    fn send_next(&mut self) -> Result<()> {
        if self.in_flight.is_none() {
            while let Some(input) = self.requests.pop_front() {
                // A final blur can also arrive from the old layout while a
                // navigation request is awaiting its state. Once the host has
                // removed that field, this lifecycle notification has no target.
                // Keep substantive stale edits subject to the host's rejection.
                if matches!(input.action, "finish_edit" | "resize_dialog")
                    && self.state.as_ref().is_some_and(|state| {
                        state.root.find_revision(&input.control).is_none()
                            && state
                                .dialogs
                                .iter()
                                .all(|dialog| dialog.find_revision(&input.control).is_none())
                    })
                {
                    continue;
                }
                self.next_request += 1;
                self.emit(
                    &json!({"protocol":PROTOCOL,"type":"input","session":self.session,
                    "request":self.next_request,"control":input.control,"revision":input.revision,
                    "action":input.action,"value":input.value}),
                )?;
                self.in_flight = Some((self.next_request, input));
                break;
            }
        }
        Ok(())
    }

    fn redraw(&mut self, event_loop: &ActiveEventLoop) -> Result<()> {
        let Some(window) = self.window.clone() else {
            return Ok(());
        };
        if window.is_visible() == Some(false) || window.is_minimized() == Some(true) {
            self.next_repaint = None;
            return Ok(());
        }
        if let Some(state) = &self.state {
            sync_host_scale(&self.context, &state.theme, window.scale_factor() as f32);
        }
        let mut input = self
            .input
            .as_mut()
            .context("Missing New Item input")?
            .take_egui_input(&window);
        let focused = cdmw_win32_embed::has_keyboard_focus(&window)?;
        input.focused = focused;
        if let Some(viewport) = input.viewports.get_mut(&egui::ViewportId::ROOT) {
            viewport.focused = Some(focused);
        }
        input
            .events
            .retain(|event| !matches!(event, egui::Event::WindowFocused(_)));
        let mut palette = false;
        let mut numpad = Some(std::mem::take(&mut self.numpad_presses));
        let mut direct = std::mem::take(&mut self.direct_chords);
        let output = self.context.run_ui(input, |ui| {
            // The command palette's chord belongs to CDMW, wherever the focus is (P12).
            // CDMW's keymap decides the chords (P12 E5), as for the Mesh Editor.
            palette |= !crate::cdmw_ui::keyboard::take_shortcut_presses(
                ui.ctx(),
                numpad.take().unwrap_or_default(),
                |chord| chord.app_command().is_some(),
            )
            .is_empty()
                || direct.drain(..).any(|chord| chord.app_command().is_some());
            if let Some(state) = &self.state {
                self.view.draw(ui, state);
            } else {
                ui.centered_and_justified(|ui| {
                    ui.spinner();
                });
            }
        });
        self.next_repaint = output
            .viewport_output
            .get(&egui::ViewportId::ROOT)
            .and_then(|viewport| {
                Instant::now().checked_add(viewport.repaint_delay.max(Duration::from_millis(8)))
            });
        self.input
            .as_mut()
            .unwrap()
            .handle_platform_output_with_event_loop(&window, event_loop, output.platform_output);
        self.textures.append(output.textures_delta);
        let jobs = self
            .context
            .tessellate(output.shapes, output.pixels_per_point);
        let rendered = if let Some(renderer) = &mut self.renderer {
            match crate::render_pending_egui_textures(&mut self.textures, |textures| {
                renderer.render_egui(&jobs, textures, output.pixels_per_point)
            }) {
                Ok(()) => {
                    self.surface_failures = 0;
                    true
                }
                Err(error) => {
                    match &error {
                        cdmw_render_wgpu::RenderError::SurfaceFrame(reason)
                            if reason == "occluded" || reason == "minimized" =>
                        {
                            self.surface_failures = 0;
                        }
                        cdmw_render_wgpu::RenderError::SurfaceFrame(_)
                            if self.surface_failures < 5 =>
                        {
                            self.surface_failures += 1;
                            self.next_repaint = Some(Instant::now() + Duration::from_millis(50));
                        }
                        _ => {
                            self.renderer = None;
                            self.surface_failures = 0;
                            if !self.gpu_recovery.schedule(Instant::now()) {
                                return Err(error.into());
                            }
                        }
                    }
                    false
                }
            }
        } else {
            false
        };
        if palette {
            self.emit(
                &json!({"protocol":PROTOCOL,"type":"app_shortcut","session":self.session,
                "command":"command_palette"}),
            )?;
        }
        for input in self.view.inputs.drain(..) {
            enqueue_input(&mut self.requests, input);
        }
        if rendered && let Some(state) = &self.state {
            let portals = self.view.portals.clone();
            let layout = json!({"protocol":PROTOCOL,"type":"layout","session":self.session,
                "generation":state.generation,"pixels_per_point":output.pixels_per_point,"portals":portals});
            let encoded = layout.to_string();
            if encoded != self.last_layout {
                self.emit(&layout)?;
                self.last_layout = encoded;
            }
        }
        self.send_next()?;
        Ok(())
    }

    fn failed(&mut self, event_loop: &ActiveEventLoop, error: anyhow::Error) {
        let message = error.to_string();
        let _ = self.emit(
            &json!({"protocol":PROTOCOL,"type":"failed","session":self.session,"message":message}),
        );
        self.error = Some(message);
        self.exit(event_loop);
    }
}

impl ApplicationHandler for Application {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        if self.window.is_some() {
            return;
        }
        let result = (|| -> Result<()> {
            let mut base = Window::default_attributes()
                .with_title("Create New Item")
                .with_decorations(false);
            base = if let Some((width, height)) = cdmw_win32_embed::parent_client_size(self.parent)
            {
                base.with_inner_size(winit::dpi::PhysicalSize::new(width, height))
            } else {
                base.with_inner_size(winit::dpi::LogicalSize::new(1280, 900))
            };
            let attributes = cdmw_win32_embed::with_parent_window(base, self.parent)?;
            let window = Arc::new(event_loop.create_window(attributes)?);
            self.renderer = Some(self.make_renderer(window.clone())?);
            self.input = Some(egui_winit::State::new(
                self.context.clone(),
                egui::ViewportId::ROOT,
                window.as_ref(),
                Some(window.scale_factor() as f32),
                window.theme(),
                None,
            ));
            self.emit(
                &json!({"protocol":PROTOCOL,"type":"ready","session":self.session,
                    "capabilities":["host_focus_v1"],
                "child_hwnd":cdmw_win32_embed::window_hwnd(&window)?,"embedded_parent_hwnd":self.parent}),
            )?;
            window.request_redraw();
            self.window = Some(window);
            Ok(())
        })();
        if let Err(error) = result {
            self.failed(event_loop, error);
        }
    }

    fn user_event(&mut self, event_loop: &ActiveEventLoop, _event: ()) {
        if let Err(error) = self.poll(event_loop) {
            self.failed(event_loop, error);
        }
    }

    fn window_event(&mut self, event_loop: &ActiveEventLoop, _id: WindowId, event: WindowEvent) {
        let mut repaint = false;
        if matches!(
            event,
            WindowEvent::MouseInput {
                state: winit::event::ElementState::Pressed,
                ..
            }
        ) && let Some(window) = &self.window
        {
            let _ = cdmw_win32_embed::focus_child_window(window);
        }
        if let WindowEvent::ModifiersChanged(modifiers) = &event {
            let state = modifiers.state();
            self.modifiers = egui::Modifiers {
                alt: state.alt_key(),
                ctrl: state.control_key(),
                shift: state.shift_key(),
                mac_cmd: false,
                command: state.control_key(),
            };
        }
        if let Some(press) = crate::cdmw_ui::keyboard::numpad_press(&event) {
            self.numpad_presses.push(press);
        } else if let Some(chord) =
            crate::cdmw_ui::keyboard::direct_numpad_chord(&event, self.modifiers)
        {
            self.direct_chords.push(chord);
            repaint = true;
        }
        if let (Some(input), Some(window)) = (&mut self.input, &self.window) {
            if let Some(state) = &self.state {
                sync_host_scale(&self.context, &state.theme, window.scale_factor() as f32);
            }
            repaint |= input.on_window_event(window, &event).repaint;
        }
        match event {
            WindowEvent::CloseRequested => self.exit(event_loop),
            WindowEvent::Resized(size) => {
                if let Some(renderer) = &mut self.renderer {
                    renderer.resize(size);
                }
                self.last_layout.clear();
                repaint = true;
            }
            WindowEvent::ScaleFactorChanged { .. } | WindowEvent::Occluded(false) => {
                self.last_layout.clear();
                repaint = true;
            }
            WindowEvent::RedrawRequested => {
                repaint = false;
                if self.window.as_ref().is_some_and(|window| {
                    window.is_visible() == Some(false) || window.is_minimized() == Some(true)
                }) {
                    self.next_repaint = None;
                } else if let Err(error) = self.redraw(event_loop) {
                    self.failed(event_loop, error);
                }
            }
            _ => {}
        }
        if repaint && let Some(window) = &self.window {
            window.request_redraw();
        }
    }

    fn about_to_wait(&mut self, event_loop: &ActiveEventLoop) {
        if self.gpu_recovery.take_due(Instant::now())
            && let Some(window) = self.window.clone()
        {
            let restored =
                self.make_standalone_renderer(window.clone())
                    .and_then(|mut renderer| {
                        renderer.restore_egui_font_atlas(self.context.fonts(|fonts| fonts.image()));
                        for (id, color) in &self.cached_images {
                            self.view.textures.insert(
                                id.clone(),
                                self.context.load_texture(
                                    id,
                                    color.clone(),
                                    egui::TextureOptions::LINEAR,
                                ),
                            );
                        }
                        renderer.check_health()?;
                        Ok(renderer)
                    });
            match restored {
                Ok(renderer) => {
                    self.renderer = Some(renderer);
                    self.surface_failures = 0;
                    self.last_layout.clear();
                    window.request_redraw();
                }
                Err(error) => self.failed(event_loop, error),
            }
        }
        if self.window.as_ref().is_some_and(|window| {
            window.is_visible() == Some(false) || window.is_minimized() == Some(true)
        }) {
            self.next_repaint = None;
        }
        if self
            .next_repaint
            .is_some_and(|deadline| deadline <= Instant::now())
        {
            self.next_repaint = None;
            if let Some(window) = &self.window {
                window.request_redraw();
            }
        }
        let deadline = [self.next_repaint, self.gpu_recovery.deadline()]
            .into_iter()
            .flatten()
            .min();
        event_loop.set_control_flow(
            deadline
                .map(ControlFlow::WaitUntil)
                .unwrap_or(ControlFlow::Wait),
        );
    }
}

#[cfg(test)]
mod layout_input_tests {
    use super::*;

    #[test]
    fn queued_submit_rebases_after_text_acknowledgement() {
        for in_dialog in [false, true] {
            let field = json!({"id": "sprite", "kind": "text", "revision": 8});
            let mut state: State = serde_json::from_value(json!({"protocol": PROTOCOL,
                "session": "enter", "generation": 2,
                "root": {"id": "root", "kind": "column", "children": [
                    {"id": "other", "kind": "text", "revision": 99}]}}))
            .unwrap();
            if in_dialog {
                state.dialogs.push(serde_json::from_value(field).unwrap());
            } else {
                state
                    .root
                    .children
                    .push(serde_json::from_value(field).unwrap());
            }
            let previous = Input {
                control: "sprite".into(),
                revision: 7,
                action: "text",
                value: json!("texture/new.dds"),
            };
            let mut requests = VecDeque::new();
            enqueue_input(
                &mut requests,
                Input {
                    control: "sprite".into(),
                    revision: 7,
                    action: "submit",
                    value: Value::Null,
                },
            );
            enqueue_input(
                &mut requests,
                Input {
                    control: "sprite".into(),
                    revision: 7,
                    action: "finish_edit",
                    value: Value::Null,
                },
            );
            enqueue_input(
                &mut requests,
                Input {
                    control: "other".into(),
                    revision: 7,
                    action: "submit",
                    value: Value::Null,
                },
            );
            rebase_pending_inputs(&mut requests, &previous, &state);
            assert_eq!(
                requests[0].revision, 8,
                "Enter must commit the acknowledged text"
            );
            assert_eq!(requests[1].revision, 8);
            assert_eq!(
                requests[2].revision, 7,
                "Other controls keep stale-input protection"
            );

            state.root.children.clear();
            state.dialogs.clear();
            rebase_pending_inputs(&mut requests, &previous, &state);
            assert_eq!(
                requests[0].revision, 8,
                "Removed controls cannot gain a revision"
            );
        }
    }

    #[test]
    fn monitor_moves_keep_host_font_scale_and_pointer_hits_together() {
        for font in [11.0, 13.0, 22.0] {
            let context = egui::Context::default();
            let mut view = PresentationView::default();
            let mut state: State = serde_json::from_value(json!({"protocol": PROTOCOL,
                "session": "monitor-scale", "generation": 1,
                "root": {"id": "recovery", "kind": "button", "label": "Archive recovery",
                         "enabled": true, "revision": 1},
                "theme": {"font_pixels": font}}))
            .unwrap();
            apply_theme(&context, &state.theme);
            crate::shortcuts::apply_app_command_chords(&state.theme);
            // Both stale child DPI and an eventual native DPI notification are
            // covered while the same context moves back and forth.
            for (window_scale, host_scale) in [
                (1.5, 1.5),
                (1.5, 1.0),
                (1.5, 2.0),
                (2.0, 2.0),
                (2.0, 1.25),
                (2.0, 3.0),
                (1.0, 1.0),
                (1.0, 1.5),
            ] {
                state.theme["pixels_per_point"] = json!(host_scale);
                let physical_size = egui::vec2(1280.0, 720.0) * host_scale;
                let mut pointer_pixels = egui::Pos2::ZERO;
                view.inputs.clear();
                for pressed in [None, Some(true), Some(false)] {
                    sync_host_scale(&context, &state.theme, window_scale);
                    // egui-winit uses this same product for screen, pointer,
                    // scroll and IME coordinates before the frame begins.
                    let input_scale = window_scale * context.zoom_factor();
                    assert!((input_scale - host_scale).abs() < 0.0001);
                    let mut input = egui::RawInput {
                        screen_rect: Some(egui::Rect::from_min_size(
                            egui::Pos2::ZERO,
                            physical_size / input_scale,
                        )),
                        ..Default::default()
                    };
                    input
                        .viewports
                        .entry(egui::ViewportId::ROOT)
                        .or_default()
                        .native_pixels_per_point = Some(window_scale);
                    if let Some(pressed) = pressed {
                        let point = pointer_pixels / input_scale;
                        input.events = vec![
                            egui::Event::PointerMoved(point),
                            egui::Event::PointerButton {
                                pos: point,
                                button: egui::PointerButton::Primary,
                                pressed,
                                modifiers: egui::Modifiers::NONE,
                            },
                        ];
                    }
                    let mut output = context.run_ui(input, |ui| {
                        assert_eq!(ui.style().text_styles[&egui::TextStyle::Body].size, font);
                        view.draw(ui, &state);
                    });
                    output.textures_delta.clear();
                    assert!((output.pixels_per_point - host_scale).abs() < 0.0001);
                    assert_eq!(
                        context.input(|input| input.content_rect().size()),
                        egui::vec2(1280.0, 720.0)
                    );
                    let rect = view
                        .rects
                        .iter()
                        .find(|rect| rect.id == "recovery")
                        .unwrap()
                        .rect;
                    pointer_pixels =
                        egui::pos2(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0) * host_scale;
                }
                assert_eq!(view.inputs.len(), 1);
                assert_eq!(view.inputs[0].control, "recovery");
                assert_eq!(view.inputs[0].action, "activate");
            }
        }
    }

    #[test]
    fn persistent_dialog_drag_keeps_the_final_sample_across_delayed_acknowledgements() {
        let mut requests = VecDeque::new();
        let input = |action, value| Input {
            control: "dialog".into(),
            revision: 7,
            action,
            value,
        };
        for x in 0..300 {
            enqueue_input(
                &mut requests,
                input("resize_dialog", json!([x, 60, 740, 500])),
            );
        }
        enqueue_input(&mut requests, input("close_dialog", Value::Null));
        assert_eq!(requests.len(), 2);
        let state: State = serde_json::from_value(json!({"protocol": PROTOCOL,
            "session": "layout", "generation": 2,
            "root": {"id": "root", "kind": "column"},
            "dialogs": [{"id": "dialog", "kind": "dialog", "revision": 8}]}))
        .unwrap();
        rebase_pending_inputs(
            &mut requests,
            &input("resize_dialog", json!([0, 60, 740, 500])),
            &state,
        );
        let final_drag = requests.pop_front().unwrap();
        assert_eq!(final_drag.value, json!([299, 60, 740, 500]));
        assert_eq!(final_drag.revision, 8);
        let mut state = state;
        state.dialogs[0].revision = 9;
        rebase_pending_inputs(&mut requests, &final_drag, &state);
        assert_eq!(requests.front().unwrap().action, "close_dialog");
        assert_eq!(requests.front().unwrap().revision, 9);
    }

    #[test]
    fn omitted_png_hex_keeps_cached_texture_and_rejects_uncached_asset() {
        let context = egui::Context::default();
        let mut view = PresentationView::default();
        let cached = context.load_texture(
            "thumb",
            egui::ColorImage::filled([2, 2], egui::Color32::WHITE),
            egui::TextureOptions::LINEAR,
        );
        view.textures.insert("thumb".to_owned(), cached);
        let state: State = serde_json::from_value(json!({
            "protocol": PROTOCOL,
            "session": "img-cache",
            "generation": 1,
            "root": {"id": "root", "kind": "column"},
            "assets": {"thumb": {"width": 2, "height": 2}}
        }))
        .unwrap();
        assert!(state.assets["thumb"].png_hex.is_empty());
        load_images(&context, &mut view, &state).unwrap();
        assert!(view.textures.contains_key("thumb"));

        let missing: State = serde_json::from_value(json!({
            "protocol": PROTOCOL,
            "session": "img-cache",
            "generation": 2,
            "root": {"id": "root", "kind": "column"},
            "assets": {"uncached": {"width": 2, "height": 2}}
        }))
        .unwrap();
        assert!(load_images(&context, &mut view, &missing).is_err());
    }
}
