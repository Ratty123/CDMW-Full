//! Off-screen captures of other packages in the engine process (P4 V5).
//!
//! Character Finder's thumbnails used to start a `--capture-cdmw-preview-session`
//! renderer process each. Browse's engine process now takes them as
//! `package_capture_request` lines: one capture thread renders them, one at a
//! time, on the renderer's own device (a clone of its handles), so no second
//! device and no process is created. The capture is the same code the command
//! line runs; only the device differs.
//!
//! The thread records and submits its own command buffers on the shared queue;
//! the event loop's frames are untouched. It never runs during a click's work:
//! CDMW pauses the Finder warm-up that sends these while foreground work runs.

use cdmw_render_wgpu::SharedGpu;
use crossbeam_channel::{Sender, TrySendError, bounded};
use serde_json::{Value, json};
use std::path::PathBuf;
use std::thread;

/// Requests queued behind the one being rendered; CDMW sends at most two at once.
const QUEUED_CAPTURES: usize = 4;
const MIN_CAPTURE_SIZE: u32 = 16;
const MAX_CAPTURE_SIZE: u32 = 1_024;

#[derive(Debug, PartialEq)]
pub(crate) struct PackageCaptureJob {
    pub(crate) request_id: Value,
    pub(crate) manifest: PathBuf,
    pub(crate) output: PathBuf,
    pub(crate) report: Option<PathBuf>,
    pub(crate) size: u32,
    pub(crate) yaw_degrees: Option<f32>,
    pub(crate) pitch_degrees: Option<f32>,
    pub(crate) background_color: Option<[f32; 4]>,
}

/// Read a `package_capture_request`; the paths are checked again by the capture.
pub(crate) fn parse_package_capture(value: &Value) -> Result<PackageCaptureJob, String> {
    let path = |key: &str| {
        value
            .get(key)
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|text| !text.is_empty())
            .map(PathBuf::from)
    };
    let manifest = path("manifest").ok_or("package_capture_request needs a manifest")?;
    let output = path("output").ok_or("package_capture_request needs an output")?;
    let size = value
        .get("size")
        .and_then(Value::as_u64)
        .unwrap_or(256)
        .clamp(u64::from(MIN_CAPTURE_SIZE), u64::from(MAX_CAPTURE_SIZE));
    let finite_angle = |key: &str| -> Result<Option<f32>, String> {
        let Some(raw) = value.get(key).filter(|entry| !entry.is_null()) else {
            return Ok(None);
        };
        let angle = raw
            .as_f64()
            .ok_or_else(|| format!("package_capture_request {key} must be a number"))?;
        if !angle.is_finite() {
            return Err(format!("package_capture_request {key} must be finite"));
        }
        Ok(Some(angle as f32))
    };
    let yaw_degrees = finite_angle("yaw_degrees")?.map(|yaw| yaw.rem_euclid(360.0));
    let pitch_degrees = finite_angle("pitch_degrees")?.map(|pitch| pitch.clamp(-85.0, 85.0));
    let background_color = match value.get("background_color").filter(|entry| !entry.is_null()) {
        None => None,
        Some(raw) => {
            let text = raw
                .as_str()
                .ok_or_else(|| "package_capture_request background_color must be #RRGGBB".to_owned())?;
            let [r, g, b] = crate::view_modes::parse_hex_colour(text)
                .ok_or_else(|| "package_capture_request background_color must be #RRGGBB".to_owned())?;
            Some([
                f32::from(r) / 255.0,
                f32::from(g) / 255.0,
                f32::from(b) / 255.0,
                1.0,
            ])
        }
    };
    Ok(PackageCaptureJob {
        request_id: value.get("request_id").cloned().unwrap_or(Value::Null),
        manifest,
        output,
        report: path("report"),
        size: u32::try_from(size).unwrap_or(256),
        yaw_degrees,
        pitch_degrees,
        background_color,
    })
}

/// The capture thread of one device.
pub(crate) struct PackageCaptures {
    jobs: Sender<PackageCaptureJob>,
    /// Captures queued or running; the pool is dropped when it stays at 0 (8.8).
    in_flight: std::sync::Arc<std::sync::atomic::AtomicUsize>,
}

impl PackageCaptures {
    /// `send` writes a whole outbound line (the Preview fills in its identity).
    pub(crate) fn start(
        gpu: SharedGpu,
        send: impl Fn(Value) + Send + 'static,
    ) -> Result<Self, String> {
        let (jobs, incoming) = bounded::<PackageCaptureJob>(QUEUED_CAPTURES);
        let in_flight = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let running = std::sync::Arc::clone(&in_flight);
        thread::Builder::new()
            .name("cdmw-package-capture".to_owned())
            .spawn(move || {
                for job in incoming {
                    let camera = if job.yaw_degrees.is_some() || job.pitch_degrees.is_some() {
                        Some(cdmw_render_wgpu::HeadlessMaterialCaptureCamera {
                            yaw_degrees: job.yaw_degrees.unwrap_or(0.0),
                            pitch_degrees: job.pitch_degrees.unwrap_or(10.0),
                        })
                    } else {
                        None
                    };
                    let result = crate::capture_cdmw_session_lit(
                        &job.manifest,
                        &job.output,
                        job.report.as_deref(),
                        true,
                        camera,
                        None,
                        job.size,
                        Some(&gpu),
                        cdmw_render_wgpu::LightingPreset::NeutralStudio,
                        job.background_color,
                    );
                    send(match result {
                        Ok(()) => json!({
                            "event": "package_capture_result",
                            "request_id": job.request_id,
                            "status": "captured",
                        }),
                        Err(error) => json!({
                            "event": "package_capture_result",
                            "request_id": job.request_id,
                            "status": "error",
                            "message": format!("{error:#}"),
                        }),
                    });
                    running.fetch_sub(1, std::sync::atomic::Ordering::AcqRel);
                }
            })
            .map_err(|error| format!("the capture thread could not start: {error}"))?;
        Ok(Self { jobs, in_flight })
    }

    /// Queue a capture, or say why not (the caller answers the request).
    pub(crate) fn submit(&self, job: PackageCaptureJob) -> Result<(), String> {
        self.in_flight
            .fetch_add(1, std::sync::atomic::Ordering::AcqRel);
        let sent = self.jobs.try_send(job);
        if sent.is_err() {
            self.in_flight
                .fetch_sub(1, std::sync::atomic::Ordering::AcqRel);
        }
        match sent {
            Ok(()) => Ok(()),
            Err(TrySendError::Full(_)) => Err("the capture queue is full".to_owned()),
            Err(TrySendError::Disconnected(_)) => Err("the capture thread stopped".to_owned()),
        }
    }

    /// No capture is queued or running.
    pub(crate) fn idle(&self) -> bool {
        self.in_flight.load(std::sync::atomic::Ordering::Acquire) == 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_capture_on_a_shared_device_matches_a_capture_on_its_own_device() {
        let root = tempfile::tempdir().unwrap_or_else(|error| panic!("tempdir: {error}"));
        let manifest = crate::cdmw_session::tests::write_preview_core_package_fixture(root.path());
        let out = tempfile::tempdir().unwrap_or_else(|error| panic!("tempdir: {error}"));
        let own = out.path().join("own.bmp");
        let shared = out.path().join("shared.bmp");
        if let Err(error) =
            crate::capture_cdmw_session(&manifest, &own, None, true, None, None, 64, None)
        {
            // No adapter on this machine: nothing to compare.
            eprintln!("skipped: {error:#}");
            return;
        }
        let gpu = pollster::block_on(SharedGpu::headless())
            .unwrap_or_else(|error| panic!("shared device: {error}"));
        // On another thread, as the engine's capture thread runs it.
        let (manifest_copy, shared_copy, gpu_copy) =
            (manifest.clone(), shared.clone(), gpu.clone());
        thread::spawn(move || {
            crate::capture_cdmw_session(
                &manifest_copy,
                &shared_copy,
                None,
                true,
                None,
                None,
                64,
                Some(&gpu_copy),
            )
        })
        .join()
        .unwrap_or_else(|_| panic!("capture thread panicked"))
        .unwrap_or_else(|error| panic!("shared capture: {error:#}"));
        let read = |path: &std::path::Path| {
            std::fs::read(path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
        };
        assert_eq!(read(&own), read(&shared));
    }

    #[test]
    fn a_capture_request_names_its_package_output_and_size() {
        let job = parse_package_capture(&json!({
            "request_id": 7,
            "manifest": "C:/cache/package/manifest.json",
            "output": "C:/cache/finder/preview.bmp",
            "report": "C:/cache/finder/report.json",
            "size": 256,
        }))
        .unwrap_or_else(|error| panic!("{error}"));
        assert_eq!(job.request_id, json!(7));
        assert_eq!(
            job.manifest,
            PathBuf::from("C:/cache/package/manifest.json")
        );
        assert_eq!(
            job.report,
            Some(PathBuf::from("C:/cache/finder/report.json"))
        );
        assert_eq!(job.size, 256);
    }

    #[test]
    fn a_capture_request_without_paths_is_refused_and_sizes_are_bounded() {
        assert!(parse_package_capture(&json!({"output": "a.bmp"})).is_err());
        assert!(parse_package_capture(&json!({"manifest": "m.json", "output": " "})).is_err());
        let tiny =
            parse_package_capture(&json!({"manifest": "m.json", "output": "a.bmp", "size": 1}))
                .unwrap_or_else(|error| panic!("{error}"));
        assert_eq!(tiny.size, MIN_CAPTURE_SIZE);
        let huge = parse_package_capture(
            &json!({"manifest": "m.json", "output": "a.bmp", "size": 1 << 20}),
        )
        .unwrap_or_else(|error| panic!("{error}"));
        assert_eq!(huge.size, MAX_CAPTURE_SIZE);
        assert_eq!(huge.report, None);
        assert_eq!(huge.yaw_degrees, None);
        assert_eq!(huge.pitch_degrees, None);
    }

    #[test]
    fn a_capture_request_parses_optional_camera_angles() {
        let job = parse_package_capture(&json!({
            "manifest": "m.json",
            "output": "a.bmp",
            "yaw_degrees": -90.0,
            "pitch_degrees": 120.0,
        }))
        .unwrap_or_else(|error| panic!("{error}"));
        assert_eq!(job.yaw_degrees, Some(270.0));
        assert_eq!(job.pitch_degrees, Some(85.0));
        assert_eq!(job.background_color, None);
        assert!(parse_package_capture(&json!({
            "manifest": "m.json",
            "output": "a.bmp",
            "yaw_degrees": "bad",
        }))
        .is_err());
    }

    #[test]
    fn a_capture_request_parses_optional_background_color_and_rejects_invalid() {
        let job = parse_package_capture(&json!({
            "manifest": "m.json",
            "output": "a.bmp",
            "background_color": "#6E727A",
        }))
        .unwrap_or_else(|error| panic!("{error}"));
        let bg = job.background_color.expect("background_color should parse");
        assert!((bg[0] - 110.0 / 255.0).abs() < 1e-6);
        assert!((bg[1] - 114.0 / 255.0).abs() < 1e-6);
        assert!((bg[2] - 122.0 / 255.0).abs() < 1e-6);
        assert!((bg[3] - 1.0).abs() < 1e-6);

        for invalid in [json!("bad"), json!("#12345"), json!(123)] {
            assert!(
                parse_package_capture(&json!({
                    "manifest": "m.json",
                    "output": "a.bmp",
                    "background_color": invalid,
                }))
                .is_err()
            );
        }
    }

    #[test]
    fn a_capture_with_custom_background_color_renders_grey_corners() {
        let root = tempfile::tempdir().unwrap_or_else(|error| panic!("tempdir: {error}"));
        let manifest = crate::cdmw_session::tests::write_preview_core_package_fixture(root.path());
        let out = tempfile::tempdir().unwrap_or_else(|error| panic!("tempdir: {error}"));
        let bmp = out.path().join("grey.bmp");
        let bg = [110.0_f32 / 255.0, 114.0 / 255.0, 122.0 / 255.0, 1.0];
        if let Err(error) = crate::capture_cdmw_session_lit(
            &manifest,
            &bmp,
            None,
            true,
            None,
            None,
            64,
            None,
            cdmw_render_wgpu::LightingPreset::NeutralStudio,
            Some(bg),
        ) {
            eprintln!("skipped: {error:#}");
            return;
        }
        let bytes = std::fs::read(&bmp).unwrap_or_else(|error| panic!("read bmp: {error}"));
        let pixel_offset = u32::from_le_bytes([bytes[10], bytes[11], bytes[12], bytes[13]]) as usize;
        // 64x64 BGRA BMP; bottom-left corner (pixel 0) is background.
        let b = bytes[pixel_offset];
        let g = bytes[pixel_offset + 1];
        let r = bytes[pixel_offset + 2];
        assert!(r.abs_diff(110) <= 2, "expected R~110, got {r}");
        assert!(g.abs_diff(114) <= 2, "expected G~114, got {g}");
        assert!(b.abs_diff(122) <= 2, "expected B~122, got {b}");
    }
}
