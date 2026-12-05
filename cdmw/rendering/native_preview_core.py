from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import atexit
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Sequence

from cdmw.core.common import (
    BoundedTextTail,
    ProcessTimeoutExpired,
    finish_process_tree,
    hidden_process_group_kwargs,
    raise_if_cancelled,
    read_bounded_text_line,
    run_process_with_cancellation,
    start_bounded_text_stream_drain,
)
from cdmw.core.filesystem import filesystem_path
from cdmw.core.helper_progress import (
    HelperProgressEvent,
    emit_helper_progress,
    parse_helper_progress_line,
)
from cdmw.domain.character_context import NativePreviewContextComponent
from cdmw.domain.material_layer_uv import detail_mask_sources
from cdmw.models import ArchiveEntry, ModelPreviewRenderSettings, RunCancelled
from cdmw.rendering.native_preview_package_cache import (
    mark_native_preview_package_path_recent,
    native_preview_package_live_paths_guard,
)
from cdmw.rendering.native_preview_temp import (
    create_preview_job_root,
    remove_preview_job_root,
    retain_preview_job_for_helper,
)

NATIVE_PREVIEW_CORE_BINARY_NAME = "cdmw-preview-core.exe" if os.name == "nt" else "cdmw-preview-core"
NATIVE_PREVIEW_CORE_BACKEND_ID = "cdmw_preview_core_0.1"
NATIVE_PREVIEW_CORE_STARTUP_TIMEOUT_SECONDS = 90.0
# Recycling costs a full re-warm, so these are leak guards; native byte bounds remain primary.
NATIVE_PREVIEW_CORE_SERVICE_MAX_JOBS = 128
NATIVE_PREVIEW_CORE_SERVICE_CACHE_RECYCLE_BYTES = 192 * 1024 * 1024
NATIVE_PREVIEW_CORE_SERVICE_PRIVATE_RECYCLE_BYTES = 512 * 1024 * 1024
NATIVE_PREVIEW_CORE_DDS_CACHE_MAX_BYTES = 96 * 1024 * 1024
NATIVE_PREVIEW_CORE_DDS_CACHE_TARGET_BYTES = 64 * 1024 * 1024
NATIVE_PREVIEW_CORE_MATERIAL_CONTRACT_SCHEMA_VERSION = 2
NATIVE_PREVIEW_CORE_MATERIAL_CHANNEL_CONTRACT_SCHEMA_VERSION = 2
NATIVE_PREVIEW_CORE_TEXTURE_QUALITY_SCHEMA_VERSION = 1
NATIVE_PREVIEW_CORE_MAX_DEPENDENCY_ENTRIES = 4096
NATIVE_PREVIEW_CORE_MAX_PREFAB_COMPONENTS = 32
NATIVE_PREVIEW_CORE_MAX_CONTEXT_COMPONENTS = 32
NATIVE_PREVIEW_CORE_MAX_MODEL_PROPERTY_INDICES = 32
_NATIVE_CONTEXT_PRESENTATION_TOTAL_BYTE_LIMIT = 512 * 1024 * 1024


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def default_native_preview_core_path(*, release: bool = True) -> Path:
    config = "Release" if release else "Debug"
    return _repo_root() / "native" / "cdmw_preview_core" / "build" / config / NATIVE_PREVIEW_CORE_BINARY_NAME


def find_native_preview_core_binary() -> Optional[Path]:
    env_path = os.environ.get("CDMW_PREVIEW_CORE_BIN", "").strip()
    candidates = [Path(env_path)] if env_path else []
    frozen_root = Path(str(getattr(sys, "_MEIPASS", ""))) if getattr(sys, "_MEIPASS", "") else None
    exe_root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None
    if frozen_root is not None:
        candidates.append(frozen_root / "native" / NATIVE_PREVIEW_CORE_BINARY_NAME)
    if exe_root is not None:
        candidates.append(exe_root / "native" / NATIVE_PREVIEW_CORE_BINARY_NAME)
    candidates.extend(
        [
            default_native_preview_core_path(release=True),
            default_native_preview_core_path(release=False),
            _repo_root() / "native" / "cdmw_preview_core" / "bin" / NATIVE_PREVIEW_CORE_BINARY_NAME,
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def prune_native_preview_core_cache(
    cache_root: Path,
    *,
    max_bytes: int = NATIVE_PREVIEW_CORE_DDS_CACHE_MAX_BYTES,
    target_bytes: int = NATIVE_PREVIEW_CORE_DDS_CACHE_TARGET_BYTES,
    protected_paths: Sequence[Path] = (),
) -> Dict[str, int]:
    dds_root = Path(cache_root) / "dds"
    if max_bytes <= 0 or target_bytes < 0 or not dds_root.is_dir():
        return {"files": 0, "bytes": 0, "removed_files": 0, "removed_bytes": 0}
    protected = {
        os.path.normcase(os.path.abspath(os.fspath(path)))
        for path in tuple(protected_paths or ())
    }
    files: list[tuple[float, int, Path]] = []
    total_bytes = 0
    try:
        iterator = tuple(dds_root.glob("*.dds"))
    except OSError:
        return {"files": 0, "bytes": 0, "removed_files": 0, "removed_bytes": 0}
    for path in iterator:
        try:
            stat = path.stat()
        except OSError:
            continue
        if not path.is_file():
            continue
        size = max(0, int(stat.st_size))
        total_bytes += size
        files.append((float(stat.st_mtime), size, path))
    if total_bytes <= max_bytes:
        return {"files": len(files), "bytes": total_bytes, "removed_files": 0, "removed_bytes": 0}
    removed_files = 0
    removed_bytes = 0
    for _mtime, size, path in sorted(files, key=lambda item: item[0]):
        if total_bytes <= target_bytes:
            break
        if os.path.normcase(os.path.abspath(os.fspath(path))) in protected:
            continue
        try:
            path.unlink()
        except OSError:
            continue
        total_bytes -= size
        removed_files += 1
        removed_bytes += size
    return {
        "files": max(0, len(files) - removed_files),
        "bytes": max(0, total_bytes),
        "removed_files": removed_files,
        "removed_bytes": removed_bytes,
    }


def _native_preview_core_manifest_dds_paths(package_path: str | Path) -> tuple[Path, ...]:
    io_manifest_path = filesystem_path(Path(package_path) / "manifest.json")
    if not io_manifest_path.is_file():
        return ()
    try:
        manifest = json.loads(io_manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return ()
    batches = manifest.get("batches") if isinstance(manifest, Mapping) else None
    if not isinstance(batches, Sequence) or isinstance(batches, (str, bytes, bytearray)):
        return ()
    paths: list[Path] = []
    for batch in batches:
        if not isinstance(batch, Mapping):
            continue
        sources: list[object] = []
        textures = batch.get("dds_textures")
        if isinstance(textures, Mapping):
            for descriptor in textures.values():
                descriptors = (
                    descriptor
                    if isinstance(descriptor, Sequence)
                    and not isinstance(descriptor, (str, bytes, bytearray))
                    else (descriptor,)
                )
                sources.extend(
                    item.get("source_path") for item in descriptors if isinstance(item, Mapping)
                )
        # Layer support maps need to survive even when they are not direct-upload
        # candidates. Rust copies these sources after the post-job cache prune.
        for layer in tuple(batch.get("material_layers", ()) or ()):
            if isinstance(layer, Mapping):
                sources.extend(
                    layer.get(f"{role}_source")
                    for role in ("diffuse", "normal", "material", "height", "mask")
                )
        for source in sources:
            source_path = str(source or "").strip()
            if source_path and Path(source_path).suffix.casefold() == ".dds":
                path = Path(source_path)
                paths.append(path if path.is_absolute() else Path(package_path) / path)
    # The Ver2 grime and scratch rules read `_detailMaskTexture`, which no layer row names.
    for source_path in detail_mask_sources(manifest):
        if Path(source_path).suffix.casefold() == ".dds":
            path = Path(source_path)
            paths.append(path if path.is_absolute() else Path(package_path) / path)
    return tuple(dict.fromkeys(paths))


@dataclass(frozen=True)
class NativePreviewCoreAttempt:
    status: str
    package_path: str = ""
    fallback_reason: str = ""
    diagnostics: Dict[str, Any] = field(default_factory=dict)
    elapsed_ms: float = 0.0
    report_path: str = ""
    job_root_path: str = ""
    backend: str = NATIVE_PREVIEW_CORE_BACKEND_ID
    stalled: bool = False
    stalled_stage: str = ""
    stall_kind: str = ""

    @property
    def succeeded(self) -> bool:
        return self.status == "ok" and bool(self.package_path)

    def release_temporary_files(self) -> None:
        """Release a completed job after its package has been consumed/copied.

        Caller-owned output and paths without a live ownership record are untouched.
        """
        if self.job_root_path:
            remove_preview_job_root(Path(self.job_root_path))

    def diagnostic_line(self) -> str:
        if self.status == "missing":
            return "Native Preview Core: unavailable; Rust Preview package preparation is disabled for this entry."
        reason = self.fallback_reason or str(self.diagnostics.get("message") or "").strip()
        timing = f"{self.elapsed_ms:.1f} ms" if self.elapsed_ms > 0.0 else "n/a"
        if self.succeeded:
            batch_count = self.diagnostics.get("batch_count")
            vertex_count = self.diagnostics.get("vertex_count")
            dds_extracted = self.diagnostics.get("dds_extracted")
            cache_hits = self.diagnostics.get("decoded_cache_job_hits")
            cache_misses = self.diagnostics.get("decoded_cache_job_misses")
            mesh_parser = str(self.diagnostics.get("native_mesh_parser") or "").strip()
            graph_cache_hit = self.diagnostics.get("native_material_graph_cache_hit")
            metrics = []
            if isinstance(batch_count, int):
                metrics.append(f"batches={batch_count:,}")
            if isinstance(vertex_count, int):
                metrics.append(f"vertices={vertex_count:,}")
            if isinstance(dds_extracted, int):
                metrics.append(f"dds={dds_extracted:,}")
            if isinstance(cache_hits, int) and isinstance(cache_misses, int):
                metrics.append(f"cache={cache_hits:,}/{cache_misses:,}")
            if mesh_parser:
                metrics.append(f"parser={mesh_parser}")
            if isinstance(graph_cache_hit, bool):
                metrics.append(f"graph_cache={'hit' if graph_cache_hit else 'miss'}")
            suffix = f"; {'; '.join(metrics)}" if metrics else ""
            return f"Native Preview Core: active; package={self.package_path}; time={timing}{suffix}."
        return f"Native Preview Core: preparation failed; reason={reason or self.status}; time={timing}."


def _native_diagnostic_args(*, crash_dir: Optional[Path] = None, diagnostic_log: Optional[Path] = None) -> list[str]:
    resolved_crash_dir = str(crash_dir or os.environ.get("CDMW_CRASH_DIR", "") or "").strip()
    resolved_diagnostic_log = str(diagnostic_log or os.environ.get("CDMW_NATIVE_DIAGNOSTIC_LOG", "") or "").strip()
    args: list[str] = []
    if resolved_crash_dir:
        args.extend(["--crash-dir", resolved_crash_dir])
    if resolved_diagnostic_log:
        args.extend(["--diagnostic-log", resolved_diagnostic_log])
    return args


def _record_native_preview_core_python_event(
    event: str,
    *,
    diagnostic_log: Optional[Path] = None,
    **fields: object,
) -> None:
    diagnostic_log_text = str(diagnostic_log or os.environ.get("CDMW_NATIVE_DIAGNOSTIC_LOG", "") or "").strip()
    if not diagnostic_log_text:
        return
    payload: Dict[str, object] = {
        "timestamp_ms": int(time.time() * 1000),
        "pid": os.getpid(),
        "tool": "cdmw-python",
        "event": str(event or "event"),
    }
    payload.update({str(key): value for key, value in fields.items()})
    try:
        log_path = Path(diagnostic_log_text)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, separators=(",", ":"), default=str) + "\n")
    except OSError:
        return


class NativePreviewCoreServiceClient:
    """Small persistent JSON-line client for cdmw-preview-core.exe.

    The native service is intentionally narrow: Python writes a job file, asks the
    service to process it, then reads the report file. That keeps the protocol
    stable while the native implementation grows from archive IO preflight into
    full D3D11 package generation.
    """

    def __init__(
        self,
        binary: Path,
        *,
        crash_dir: Optional[Path] = None,
        diagnostic_log: Optional[Path] = None,
    ) -> None:
        self.binary = Path(binary)
        self.binary_signature = self.resolve_binary_signature(self.binary)
        self.crash_dir = Path(crash_dir) if crash_dir else None
        self.diagnostic_log = Path(diagnostic_log) if diagnostic_log else None
        self._lock = threading.RLock()
        self._process: Optional[subprocess.Popen[str]] = None
        self._jobs_completed = 0
        self._stderr_thread: Optional[threading.Thread] = None
        self._stderr_tail = BoundedTextTail()

    @staticmethod
    def resolve_binary_signature(binary: Path) -> tuple[int, int]:
        try:
            stat_result = Path(binary).stat()
        except OSError:
            return (0, 0)
        return (int(getattr(stat_result, "st_mtime_ns", 0) or 0), int(getattr(stat_result, "st_size", 0) or 0))

    @property
    def process_id(self) -> int:
        with self._lock:
            process = self._process
            if process is None or process.poll() is not None:
                return 0
            try:
                return int(getattr(process, "pid", 0) or 0)
            except (AttributeError, TypeError, ValueError):
                return 0

    def shutdown(self) -> None:
        with self._lock:
            process = self._process
            self._process = None
            self._jobs_completed = 0
            if process is None:
                return
            shutdown_requested = False
            try:
                if process.poll() is None and process.stdin is not None:
                    process.stdin.write('{"command":"shutdown"}\n')
                    process.stdin.flush()
                    shutdown_requested = True
            except OSError:
                pass
            finish_process_tree(process, grace_seconds=1.0, request_stop=not shutdown_requested)
            self._close_process_streams_locked(process)

    def _kill_locked(self) -> None:
        process = self._process
        self._process = None
        self._jobs_completed = 0
        if process is None:
            return
        finish_process_tree(process, grace_seconds=0.25, request_stop=True)
        self._close_process_streams_locked(process)

    def _close_process_streams_locked(self, process: object) -> None:
        for stream in (
            getattr(process, "stdin", None),
            getattr(process, "stdout", None),
            getattr(process, "stderr", None),
        ):
            close = getattr(stream, "close", None)
            if not callable(close):
                continue
            try:
                close()
            except (OSError, ValueError):
                pass
        stderr_thread = self._stderr_thread
        self._stderr_thread = None
        if stderr_thread is not None and stderr_thread is not threading.current_thread():
            stderr_thread.join(0.2)

    @property
    def stderr_tail(self) -> str:
        return self._stderr_tail.text()

    def _read_stdout_line_locked(self, timeout_seconds: float, stop_event: Any = None) -> str:
        process = self._process
        if process is None or process.stdout is None:
            raise RuntimeError("native preview-core service is not running")
        result: Dict[str, object] = {}

        def read_line() -> None:
            try:
                result["line"] = read_bounded_text_line(process.stdout)
            except Exception as exc:  # pragma: no cover - defensive for pipe teardown
                result["error"] = exc

        thread = threading.Thread(target=read_line, name="cdmw-preview-core-readline", daemon=True)
        thread.start()
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        while thread.is_alive():
            try:
                raise_if_cancelled(stop_event, "Native preview-core job cancelled.")
            except RunCancelled as cancelled:
                # Allow a nearly-finished job a brief grace drain so we keep the
                # warm service process and its resident archive/path caches alive.
                thread.join(0.08)
                if thread.is_alive() or not str(result.get("line") or "").strip():
                    self._kill_locked()
                else:
                    # The helper answered: it is done with this job's files.
                    cancelled.preview_helper_finished = True
                raise
            if time.monotonic() >= deadline:
                self._kill_locked()
                raise TimeoutError("native preview-core service timed out")
            thread.join(0.005)
        error = result.get("error")
        if isinstance(error, BaseException):
            raise RuntimeError(f"native preview-core service read failed: {error}") from error
        line = str(result.get("line") or "").strip()
        if not line:
            self._kill_locked()
            raise RuntimeError("native preview-core service closed its stdout")
        return line

    def _start_locked(self, stop_event: Any = None, *, recoverable_stall: bool = False) -> None:
        process = self._process
        if process is not None and process.poll() is None:
            return
        self._jobs_completed = 0
        command = [str(self.binary), "--service"]
        command.extend(_native_diagnostic_args(crash_dir=self.crash_dir, diagnostic_log=self.diagnostic_log))
        self._process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **hidden_process_group_kwargs(detached=True),
        )
        stderr = self._process.stderr
        self._stderr_tail = BoundedTextTail()
        if stderr is not None:
            self._stderr_thread, self._stderr_tail = start_bounded_text_stream_drain(
                stderr,
                name="cdmw-preview-core-stderr",
            )
        started = time.monotonic()
        try:
            ready_line = self._read_stdout_line_locked(NATIVE_PREVIEW_CORE_STARTUP_TIMEOUT_SECONDS, stop_event=stop_event)
        except TimeoutError as exc:
            if recoverable_stall:
                raise ProcessTimeoutExpired(
                    [str(self.binary), "--service"],
                    NATIVE_PREVIEW_CORE_STARTUP_TIMEOUT_SECONDS,
                    stderr=self.stderr_tail,
                    stalled_stage="starting",
                    elapsed_seconds=max(0.0, time.monotonic() - started),
                    stall_kind="inactivity",
                    recoverable_stall=True,
                ) from exc
            raise
        try:
            ready = json.loads(ready_line)
        except json.JSONDecodeError as exc:
            self._kill_locked()
            raise RuntimeError(f"native preview-core service sent invalid ready line: {ready_line}") from exc
        if str(ready.get("event") or "").strip().lower() != "ready":
            self._kill_locked()
            raise RuntimeError(f"native preview-core service did not become ready: {ready_line}")

    @staticmethod
    def _int_report_value(report: Mapping[str, Any], key: str) -> int:
        try:
            return int(report.get(key, 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _read_report_for_recycle(self, report_path: Path) -> Dict[str, Any]:
        try:
            payload = json.loads(Path(report_path).read_text(encoding="utf-8"))
        except Exception:
            return {}
        return dict(payload) if isinstance(payload, Mapping) else {}

    def _recycle_reason_for_report(self, report: Mapping[str, Any]) -> str:
        native_reason = str(report.get("service_recycle_reason") or "").strip()
        if native_reason:
            return native_reason
        if self._jobs_completed >= NATIVE_PREVIEW_CORE_SERVICE_MAX_JOBS:
            return "job_count"
        if self._int_report_value(report, "decoded_cache_bytes") > NATIVE_PREVIEW_CORE_SERVICE_CACHE_RECYCLE_BYTES:
            return "decoded_cache_bytes"
        if self._int_report_value(report, "process_private_bytes") > NATIVE_PREVIEW_CORE_SERVICE_PRIVATE_RECYCLE_BYTES:
            return "process_private_bytes"
        return ""

    def _mark_report_recycle_reason(self, report_path: Path, report: Mapping[str, Any], reason: str) -> None:
        if not reason:
            return
        updated = dict(report)
        updated["service_recycle_reason"] = reason
        updated["service_job_count"] = max(
            self._int_report_value(updated, "service_job_count"),
            int(self._jobs_completed),
        )
        try:
            Path(report_path).write_text(json.dumps(updated, separators=(",", ":")), encoding="utf-8")
        except OSError:
            pass

    def preview_job(
        self,
        job_path: Path,
        report_path: Path,
        *,
        timeout_seconds: float,
        stop_event: Any = None,
        on_dispatched: Optional[Callable[[], None]] = None,
        inactivity_timeout_seconds: Optional[float] = None,
        max_total_timeout_seconds: Optional[float] = None,
        on_progress: Optional[Callable[[HelperProgressEvent], None]] = None,
    ) -> None:
        process = None
        dispatched = False
        inactivity_budget = (
            max(0.5, float(inactivity_timeout_seconds))
            if inactivity_timeout_seconds is not None and float(inactivity_timeout_seconds) > 0
            else None
        )
        max_total_budget = (
            max(0.5, float(max_total_timeout_seconds))
            if max_total_timeout_seconds is not None and float(max_total_timeout_seconds) > 0
            else None
        )
        while not self._lock.acquire(timeout=0.05):
            raise_if_cancelled(stop_event, "Native preview-core job cancelled before dispatch.")
        try:
            raise_if_cancelled(stop_event, "Native preview-core job cancelled before dispatch.")
            if inactivity_budget is not None:
                self._start_locked(stop_event=stop_event, recoverable_stall=True)
            else:
                self._start_locked(stop_event=stop_event)
            process = self._process
            if process is None or process.stdin is None:
                raise RuntimeError("native preview-core service stdin is unavailable")
            command = json.dumps(
                {"command": "preview-job", "job_path": str(job_path), "report_path": str(report_path)},
                separators=(",", ":"),
            )
            try:
                process.stdin.write(command + "\n")
                process.stdin.flush()
                dispatched = True
            except OSError as exc:
                self._kill_locked()
                raise RuntimeError(f"native preview-core service write failed: {exc}") from exc
            if on_dispatched is not None:
                on_dispatched()
            started = time.monotonic()
            last_stage = ""
            while True:
                if inactivity_budget is not None:
                    now = time.monotonic()
                    elapsed = max(0.0, now - started)
                    remaining_total = (max_total_budget - elapsed) if max_total_budget is not None else inactivity_budget
                    if max_total_budget is not None and remaining_total <= 0.0:
                        self._kill_locked()
                        raise ProcessTimeoutExpired(
                            [str(self.binary), "--service"],
                            max_total_budget,
                            stderr=self.stderr_tail,
                            stalled_stage=last_stage,
                            elapsed_seconds=elapsed,
                            stall_kind="max_total",
                            recoverable_stall=True,
                        )
                    step_budget = min(inactivity_budget, remaining_total) if max_total_budget is not None else inactivity_budget
                    try:
                        response_line = self._read_stdout_line_locked(step_budget, stop_event=stop_event)
                    except TimeoutError as exc:
                        elapsed_now = max(0.0, time.monotonic() - started)
                        stall_kind = (
                            "max_total"
                            if max_total_budget is not None and elapsed_now >= max_total_budget - 0.05
                            else "inactivity"
                        )
                        budget = max_total_budget if stall_kind == "max_total" and max_total_budget is not None else inactivity_budget
                        raise ProcessTimeoutExpired(
                            [str(self.binary), "--service"],
                            budget,
                            stderr=self.stderr_tail,
                            stalled_stage=last_stage,
                            elapsed_seconds=elapsed_now,
                            stall_kind=stall_kind,
                            recoverable_stall=True,
                        ) from exc
                else:
                    response_line = self._read_stdout_line_locked(timeout_seconds, stop_event=stop_event)
                progress_event = parse_helper_progress_line(response_line, helper=self.binary.name)
                if progress_event is not None:
                    last_stage = progress_event.stage or last_stage
                    elapsed_event = HelperProgressEvent(
                        stage=progress_event.stage,
                        done=progress_event.done,
                        total=progress_event.total,
                        detail=progress_event.detail,
                        elapsed_seconds=max(0.0, time.monotonic() - started),
                        helper=progress_event.helper,
                    )
                    if on_progress is not None:
                        on_progress(elapsed_event)
                    emit_helper_progress(elapsed_event)
                    continue
                break
            try:
                response = json.loads(response_line)
            except json.JSONDecodeError as exc:
                report = self._read_report_for_recycle(report_path)
                if report_path.is_file() and report:
                    self._jobs_completed += 1
                    self._mark_report_recycle_reason(report_path, report, "invalid_stdout_response")
                    self.shutdown()
                    return
                self._kill_locked()
                raise RuntimeError(f"native preview-core service sent invalid response: {response_line}") from exc
            response_status = str(response.get("status") or response.get("event") or "").strip().lower()
            if response_status == "error" and not report_path.is_file():
                message = str(response.get("message") or "native preview-core service returned an error")
                raise RuntimeError(message)
            self._jobs_completed += 1
            report = self._read_report_for_recycle(report_path)
            recycle_reason = self._recycle_reason_for_report(report)
            if recycle_reason:
                self._mark_report_recycle_reason(report_path, report, recycle_reason)
                self.shutdown()
        except RunCancelled as cancelled:
            if not dispatched and getattr(cancelled, "preview_helper_finished", False):
                # The line drained was the cold start's ready line, not this job's answer.
                cancelled.preview_helper_finished = False
            if getattr(cancelled, "preview_helper_finished", False):
                # Cancelled after the helper finished: count the job, honour a
                # recycle it asked for, and remove its folder now.
                self._jobs_completed += 1
                report = self._read_report_for_recycle(report_path)
                recycle_reason = self._recycle_reason_for_report(report)
                if recycle_reason:
                    self._mark_report_recycle_reason(report_path, report, recycle_reason)
                    self.shutdown()
                remove_preview_job_root(job_path.parent)
                raise
            # The stdout waiter stops the exact process that was reading this
            # job. Never remove its inputs while it could still be using them.
            if dispatched and process is not None and process.poll() is not None:
                remove_preview_job_root(job_path.parent)
            raise
        finally:
            self._lock.release()


_native_preview_core_service_lock = threading.RLock()
_native_preview_core_service: Optional[NativePreviewCoreServiceClient] = None


def _get_native_preview_core_service(
    binary: Path,
    *,
    crash_dir: Optional[Path] = None,
    diagnostic_log: Optional[Path] = None,
) -> NativePreviewCoreServiceClient:
    global _native_preview_core_service
    with _native_preview_core_service_lock:
        resolved_binary = Path(binary)
        binary_signature = NativePreviewCoreServiceClient.resolve_binary_signature(resolved_binary)
        if (
            _native_preview_core_service is None
            or _native_preview_core_service.binary != resolved_binary
            or _native_preview_core_service.binary_signature != binary_signature
            or _native_preview_core_service.crash_dir != (Path(crash_dir) if crash_dir else None)
            or _native_preview_core_service.diagnostic_log != (Path(diagnostic_log) if diagnostic_log else None)
        ):
            if _native_preview_core_service is not None:
                _native_preview_core_service.shutdown()
            _native_preview_core_service = NativePreviewCoreServiceClient(
                resolved_binary,
                crash_dir=crash_dir,
                diagnostic_log=diagnostic_log,
            )
        return _native_preview_core_service


def shutdown_native_preview_core_service() -> None:
    global _native_preview_core_service
    with _native_preview_core_service_lock:
        if _native_preview_core_service is not None:
            _native_preview_core_service.shutdown()
            _native_preview_core_service = None


def render_settings_to_native_preview_core_cache_dict(
    settings: Optional[ModelPreviewRenderSettings],
) -> Dict[str, Any]:
    """Only settings that affect the packaged Preview Core output (excludes live GPU uniforms)."""
    if settings is None:
        return {}
    result: Dict[str, Any] = {}
    for attr in (
        "visible_texture_mode",
        "render_diagnostic_mode",
        "preview_texture_max_dimension",
        "low_quality_texture_max_dimension",
        "high_quality_by_default",
        "use_textures_by_default",
        "disable_all_support_maps",
        "disable_normal_map",
        "disable_material_map",
        "disable_height_map",
        "flip_texture_v",
        "d3d11_view_mode",
        "d3d11_normal_y_mode",
        "d3d11_texture_address_mode",
    ):
        if hasattr(settings, attr):
            value = getattr(settings, attr)
            if isinstance(value, (str, int, float, bool)) or value is None:
                result[attr] = value
    return result


def render_settings_to_native_preview_core_dict(settings: Optional[ModelPreviewRenderSettings]) -> Dict[str, Any]:
    if settings is None:
        return {}
    result: Dict[str, Any] = {}
    for attr in (
        "visible_texture_mode",
        "render_diagnostic_mode",
        "preview_texture_max_dimension",
        "low_quality_texture_max_dimension",
        "high_quality_by_default",
        "use_textures_by_default",
        "disable_all_support_maps",
        "disable_normal_map",
        "disable_material_map",
        "disable_height_map",
        "flip_texture_v",
        "normal_strength_floor",
        "normal_strength_cap",
        "height_effect_max",
        "specular_response",
        "surface_contrast",
        "resolution_scale",
        "sharpen_strength",
        "max_anisotropy",
        "d3d11_mip_lod_bias",
        "d3d11_view_mode",
        "d3d11_cull_back_faces",
        "d3d11_light_azimuth_degrees",
        "d3d11_light_elevation_degrees",
        "d3d11_normal_y_mode",
        "d3d11_ao_strength",
        "d3d11_roughness_bias",
        "d3d11_metalness_scale",
        "d3d11_environment_strength",
        "d3d11_emissive_gain",
        "d3d11_tone_exposure",
        "d3d11_tone_contrast",
        "d3d11_tone_gamma",
        "d3d11_texture_address_mode",
        "ambient_strength",
        "diffuse_wrap_bias",
        "diffuse_light_scale",
        "orbit_sensitivity",
        "pan_sensitivity",
        "invert_orbit_x",
        "invert_orbit_y",
        "invert_pan_x",
        "invert_pan_y",
        "camera_orbit_modifier",
        "camera_pan_modifier",
        "camera_middle_drag",
        "camera_right_drag",
        "specular_base",
        "specular_max",
        "shininess_min",
        "shininess_max",
    ):
        if hasattr(settings, attr):
            value = getattr(settings, attr)
            if isinstance(value, (str, int, float, bool)) or value is None:
                result[attr] = value
    return result


def _safe_float(value: object, fallback: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    return result if result == result and result not in (float("inf"), float("-inf")) else fallback


def _clamp(value: object, low: float, high: float, fallback: float) -> float:
    return max(low, min(high, _safe_float(value, fallback)))


def _native_preview_core_lighting_preset(
    render_settings: Optional[ModelPreviewRenderSettings],
    batches: Sequence[object],
    current: object = "",
) -> str:
    current_text = str(current or "").strip()
    if current_text and current_text != "neutral_studio":
        return current_text
    d3d11_mode = str(getattr(render_settings, "d3d11_view_mode", "") or "").strip().lower()
    if d3d11_mode in {"game_outdoor", "cd_outdoor", "outdoor_game"}:
        return "game_outdoor_approx"
    mode = str(getattr(render_settings, "render_diagnostic_mode", "lit") or "lit").strip().lower()
    if mode in {"texture_probe", "base_direct", "base_no_tint", "normal_raw", "material_raw", "height_raw", "uv_checker"}:
        return "texture_debug"
    if mode in {"metal_shine", "roughness_response", "material_response"}:
        return "shiny_metal_inspection"
    if mode in {"rich_lit", "height_depth", "height_calibrated"}:
        return "cloth_skin_inspection"
    for batch in batches:
        if not isinstance(batch, Mapping):
            continue
        if (
            str(batch.get("material_category", "") or "").strip().lower() == "metal"
            and _safe_float(batch.get("material_category_confidence"), 0.0) >= 0.45
        ):
            return "shiny_metal_inspection"
    return current_text or "neutral_studio"


def _native_preview_core_batch_has_surface_map(batch: Mapping[str, Any]) -> bool:
    """Whether a native batch has a surface map of its own (global or of a layer)."""
    for key in ("textures", "dds_textures"):
        textures = batch.get(key)
        if isinstance(textures, Mapping) and any(
            str(textures.get(role, "") or "").strip() for role in ("material", "specular")
        ):
            return True
    layers = batch.get("material_layers")
    return isinstance(layers, list) and any(
        isinstance(layer, Mapping) and str(layer.get("material_source", "") or "").strip()
        for layer in layers
    )


def _native_preview_core_repair_metal_batch(batch: Dict[str, Any]) -> bool:
    category = str(batch.get("material_category", "") or "").strip().lower()
    confidence = _clamp(batch.get("material_category_confidence"), 0.0, 1.0, 0.0)
    if category != "metal" or confidence < 0.45:
        return False
    if _native_preview_core_batch_has_surface_map(batch):
        # The scalar floor stands in for a missing surface map. A part with its
        # own map takes metal and roughness per texel from it, as the game does.
        return False
    response = str(batch.get("material_response_disposition", "") or "").strip().lower()
    strong_response = any(token in response for token in ("metal_response", "metallic", "promoted"))
    metalness_floor = 0.68 if strong_response else 0.56
    specular_floor = 0.68 if strong_response else 0.56
    roughness_target = 0.24 if strong_response else 0.32
    existing_metalness = _clamp(batch.get("metalness"), 0.0, 1.0, 0.0)
    existing_specular = _clamp(batch.get("specular"), 0.0, 1.0, 0.0)
    existing_roughness = _clamp(batch.get("roughness"), 0.0, 1.0, 0.0)
    batch["metalness"] = max(existing_metalness, metalness_floor)
    batch["specular"] = max(existing_specular, specular_floor)
    batch["roughness"] = roughness_target if existing_roughness <= 0.02 else min(existing_roughness, roughness_target)
    hints = batch.get("native_material_hints")
    if not isinstance(hints, Mapping):
        hints = {}
    merged_hints = dict(hints)
    merged_hints["metalness"] = max(_clamp(merged_hints.get("metalness"), 0.0, 1.0, 0.0), batch["metalness"])
    merged_hints["specular"] = max(_clamp(merged_hints.get("specular"), 0.0, 1.0, 0.0), batch["specular"])
    merged_hints["roughness"] = min(
        _clamp(merged_hints.get("roughness"), 0.0, 1.0, batch["roughness"]),
        batch["roughness"],
    )
    merged_hints.setdefault("source", "native_core_material_category_repair")
    batch["native_material_hints"] = merged_hints
    contract = batch.get("material_contract")
    if not isinstance(contract, Mapping):
        contract = {}
    merged_contract = dict(contract)
    merged_contract.setdefault("status", "ok")
    merged_contract["schema_version"] = NATIVE_PREVIEW_CORE_MATERIAL_CONTRACT_SCHEMA_VERSION
    pbr_hints = merged_contract.get("pbr_scalar_hints")
    if not isinstance(pbr_hints, Mapping):
        pbr_hints = {}
    merged_pbr_hints = dict(pbr_hints)
    for key in ("roughness", "metalness", "specular"):
        merged_pbr_hints[key] = merged_hints[key]
    merged_contract["pbr_scalar_hints"] = merged_pbr_hints
    batch["material_contract"] = merged_contract
    channel_contract = batch.get("material_channel_contract")
    if not isinstance(channel_contract, Mapping):
        channel_contract = {}
    merged_channel_contract = dict(channel_contract)
    merged_channel_contract["schema_version"] = NATIVE_PREVIEW_CORE_MATERIAL_CHANNEL_CONTRACT_SCHEMA_VERSION
    merged_channel_contract.setdefault("workflow", "crimson_native_material_response")
    batch["material_channel_contract"] = merged_channel_contract
    return True


def _repair_native_preview_core_manifest(
    package_path: str | Path,
    render_settings: Optional[ModelPreviewRenderSettings],
) -> Dict[str, Any]:
    io_manifest_path = filesystem_path(Path(package_path) / "manifest.json")
    if not io_manifest_path.is_file():
        return {}
    try:
        manifest = json.loads(io_manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return {}
    if not isinstance(manifest, Mapping):
        return {}
    updated: Dict[str, Any] = dict(manifest)
    batches_raw = updated.get("batches")
    batches = list(batches_raw) if isinstance(batches_raw, list) else []
    repaired_metal_batches = 0
    for index, batch in enumerate(batches):
        if not isinstance(batch, Mapping):
            continue
        mutable_batch = dict(batch)
        if _native_preview_core_repair_metal_batch(mutable_batch):
            repaired_metal_batches += 1
            batches[index] = mutable_batch
    updated["batches"] = batches
    updated["material_contract_schema"] = max(
        int(updated.get("material_contract_schema", 0) or 0),
        NATIVE_PREVIEW_CORE_MATERIAL_CONTRACT_SCHEMA_VERSION,
    )
    updated["material_channel_contract_schema"] = max(
        int(updated.get("material_channel_contract_schema", 0) or 0),
        NATIVE_PREVIEW_CORE_MATERIAL_CHANNEL_CONTRACT_SCHEMA_VERSION,
    )
    updated["texture_quality_schema"] = max(
        int(updated.get("texture_quality_schema", 0) or 0),
        NATIVE_PREVIEW_CORE_TEXTURE_QUALITY_SCHEMA_VERSION,
    )
    updated["lighting_preset"] = _native_preview_core_lighting_preset(
        render_settings,
        batches,
        updated.get("lighting_preset", ""),
    )
    updated["diffuse_wrap_bias"] = _clamp(
        updated.get("diffuse_wrap_bias", getattr(render_settings, "diffuse_wrap_bias", 0.58)),
        0.0,
        1.0,
        _safe_float(getattr(render_settings, "diffuse_wrap_bias", 0.58), 0.58),
    )
    if "render_settings" not in updated:
        updated["render_settings"] = render_settings_to_native_preview_core_dict(render_settings)
    if dict(manifest) != updated:
        io_manifest_path.write_text(json.dumps(updated, separators=(",", ":")), encoding="utf-8")
    return {
        "native_preview_core_manifest_repaired": True,
        "native_preview_core_repaired_metal_batches": repaired_metal_batches,
        "native_preview_core_lighting_preset": updated.get("lighting_preset", ""),
        "native_preview_core_material_contract_schema": updated.get("material_contract_schema", 0),
        "native_preview_core_material_channel_contract_schema": updated.get("material_channel_contract_schema", 0),
        "native_preview_core_texture_quality_schema": updated.get("texture_quality_schema", 0),
    }


def archive_entry_to_native_preview_core_dict(entry: Optional[ArchiveEntry]) -> Dict[str, Any]:
    if entry is None:
        return {}
    return {
        "path": str(entry.path),
        "basename": str(entry.basename),
        "extension": str(entry.extension),
        "pamt_path": str(entry.pamt_path),
        "paz_file": str(entry.paz_file),
        "offset": int(entry.offset),
        "comp_size": int(entry.comp_size),
        "orig_size": int(entry.orig_size),
        "flags": int(entry.flags),
        "paz_index": int(entry.paz_index),
        "compression_type": int(entry.compression_type),
        "prepared_path": str(entry.prepared_path or ""),
        "prepared_sha256": str(entry.prepared_sha256 or "").strip().lower(),
        "prepared_size": int(entry.prepared_size) if entry.prepared_size is not None else -1,
    }


def _validated_native_preview_dependency_entries(
    dependency_entries: Sequence[ArchiveEntry],
    *,
    complete: bool,
) -> tuple[ArchiveEntry, ...]:
    entries = tuple(dependency_entries)
    if complete and not entries:
        raise ValueError("A complete native preview dependency snapshot must contain the selected entry.")
    if len(entries) > NATIVE_PREVIEW_CORE_MAX_DEPENDENCY_ENTRIES:
        raise ValueError("Native preview dependency snapshots are limited to 4,096 entries.")
    return entries


def _validated_enabled_prefab_component_paths(
    component_paths: Sequence[str],
) -> tuple[str, ...]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw_path in component_paths:
        path = str(raw_path or "").replace("\\", "/").strip()
        if not path:
            continue
        key = path.casefold()
        if key in seen:
            continue
        seen.add(key)
        normalized.append(path)
        if len(normalized) > NATIVE_PREVIEW_CORE_MAX_PREFAB_COMPONENTS:
            raise ValueError("Native preview prefab selections are limited to 32 components.")
    return tuple(normalized)


def _validated_model_property_indices(
    model_property_indices: Mapping[str, int],
) -> tuple[tuple[str, int], ...]:
    normalized: list[tuple[str, int]] = []
    seen: set[str] = set()
    for raw_path, raw_index in model_property_indices.items():
        path = str(raw_path or "").replace("\\", "/").strip()
        if not path:
            continue
        if isinstance(raw_index, bool):
            raise ValueError("Native preview model-property indices must be integers.")
        try:
            index = int(raw_index)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Native preview model-property indices must be integers.") from exc
        if not 0 <= index <= 255:
            raise ValueError("Native preview model-property indices must be between 0 and 255.")
        key = path.casefold()
        if key in seen:
            continue
        seen.add(key)
        normalized.append((path, index))
        if len(normalized) > NATIVE_PREVIEW_CORE_MAX_MODEL_PROPERTY_INDICES:
            raise ValueError("Native preview model-property selections are limited to 32 models.")
    return tuple(normalized)


def _validated_preview_context_components(
    components: Sequence[NativePreviewContextComponent],
) -> tuple[NativePreviewContextComponent, ...]:
    validated: list[NativePreviewContextComponent] = []
    seen: set[str] = set()
    presentation_bytes = 0
    for component in components:
        if not isinstance(component, NativePreviewContextComponent):
            raise TypeError("Native preview context components must use NativePreviewContextComponent.")
        entry = component.entry
        if not isinstance(entry, ArchiveEntry) or not str(entry.path or "").strip():
            raise ValueError("Native preview context components require an exact archive entry.")
        slot = str(component.slot or "").strip().casefold()
        if slot not in {"face", "hair", "body", "gear"}:
            raise ValueError(f"Unsupported native preview context slot: {slot or 'empty'}")
        authority = str(component.authority or "").strip().casefold()
        if authority not in {"authored", "compatible"}:
            raise ValueError(f"Unsupported native preview context authority: {authority or 'empty'}")
        scale = float(component.scale)
        if not (0.01 <= scale <= 100.0):
            raise ValueError("Native preview context scale must be between 0.01 and 100.0.")
        component_payload_bytes = len(bytes(component.presentation_geometry_payload or b""))
        presentation_bytes += component_payload_bytes
        if presentation_bytes > _NATIVE_CONTEXT_PRESENTATION_TOTAL_BYTE_LIMIT:
            raise ValueError("Native preview Character Context presentation geometry exceeds 512 MiB.")
        if component_payload_bytes and not str(component.presentation_geometry_source or "").strip():
            raise ValueError("Native preview context presentation geometry requires a source identity.")
        key = (
            f"{str(entry.pamt_path or '').casefold()}|"
            f"{str(entry.path or '').replace(chr(92), '/').casefold()}|{int(entry.offset or 0)}"
        )
        if key in seen:
            continue
        seen.add(key)
        validated.append(component)
        if len(validated) > NATIVE_PREVIEW_CORE_MAX_CONTEXT_COMPONENTS:
            raise ValueError("Native preview Character Context is limited to 32 components.")
    return tuple(validated)


def _native_preview_context_component_dict(
    component: NativePreviewContextComponent,
    *,
    presentation_geometry_path: Optional[Path] = None,
) -> Dict[str, Any]:
    return {
        "entry": archive_entry_to_native_preview_core_dict(component.entry),
        "slot": str(component.slot or "").strip().casefold(),
        "label": str(component.label or component.entry.basename or component.entry.path).strip()[:240],
        "authority": str(component.authority or "").strip().casefold(),
        "scale": float(component.scale),
        "appearance_path": str(component.appearance_path or "").replace("\\", "/").strip(),
        "context_presentation_geometry_path": str(presentation_geometry_path or ""),
        "context_presentation_geometry_source": str(component.presentation_geometry_source or "").replace("\\", "/").strip(),
    }


def build_native_preview_core_job(
    entry: ArchiveEntry,
    *,
    cache_root: Path,
    output_root: Path,
    render_settings: Optional[ModelPreviewRenderSettings] = None,
    companion_entry: Optional[ArchiveEntry] = None,
    dependency_entries: Sequence[ArchiveEntry] = (),
    dependency_entries_complete: bool = False,
    archive_index_path: Optional[Path] = None,
    enabled_prefab_component_paths: Sequence[str] = (),
    model_property_indices: Optional[Mapping[str, int]] = None,
    preview_context_components: Sequence[NativePreviewContextComponent] = (),
    preview_context_presentation_paths: Sequence[Optional[Path]] = (),
    package_root: Optional[Path] = None,
    presentation_geometry_path: Optional[Path] = None,
    presentation_geometry_source: str = "",
    renderer_backend: str = "d3d11",
    schema_version: int = 8,
    emit_progress: bool = False,
) -> Dict[str, Any]:
    dependency_entries = _validated_native_preview_dependency_entries(
        dependency_entries,
        complete=dependency_entries_complete,
    )
    enabled_prefab_component_paths = _validated_enabled_prefab_component_paths(
        enabled_prefab_component_paths
    )
    model_property_indices = dict(
        _validated_model_property_indices(model_property_indices or {})
    )
    preview_context_components = _validated_preview_context_components(preview_context_components)
    context_presentation_paths = tuple(preview_context_presentation_paths)
    if context_presentation_paths and len(context_presentation_paths) != len(preview_context_components):
        raise ValueError("Native preview context presentation paths must match the component count.")
    job_payload: Dict[str, Any] = {
        "version": 1,
        "backend": NATIVE_PREVIEW_CORE_BACKEND_ID,
        "renderer_backend": str(renderer_backend or "d3d11").strip().lower(),
        "schema_version": int(schema_version),
        "created_at": time.time(),
        "package_root": str(package_root or ""),
        "cache_root": str(cache_root),
        "output_root": str(output_root),
        "entry": archive_entry_to_native_preview_core_dict(entry),
        "companion_entry": archive_entry_to_native_preview_core_dict(companion_entry),
        "archive_dependency_entries": [
            archive_entry_to_native_preview_core_dict(dependency)
            for dependency in dependency_entries
        ],
        "archive_dependency_entries_complete": bool(dependency_entries_complete),
        "archive_index_path": str(archive_index_path or ""),
        "archive_basename_index_path": (
            str(archive_index_path.with_name("archive.adi")) if archive_index_path else ""
        ),
        "enabled_prefab_component_paths": list(enabled_prefab_component_paths),
        "model_property_indices": [
            {"path": path, "index": index}
            for path, index in model_property_indices.items()
        ],
        "preview_context_components": [
            _native_preview_context_component_dict(
                component,
                presentation_geometry_path=(context_presentation_paths[index] if context_presentation_paths else None),
            )
            for index, component in enumerate(preview_context_components)
        ],
        "presentation_geometry_path": str(presentation_geometry_path or ""),
        "presentation_geometry_source": str(presentation_geometry_source or "").strip(),
        "render_settings": render_settings_to_native_preview_core_dict(render_settings),
        "capabilities": {
            "direct_dds": True,
            "d3d11_package": True,
            "material_index": True,
            "material_graph": True,
            "material_graph_version": 5,
            "python_fallback_allowed": False,
            "native_material_runtime": True,
        },
    }
    if emit_progress:
        job_payload["emit_progress"] = True
    return job_payload


def run_native_preview_core_preview_job(
    entry: ArchiveEntry,
    *,
    cache_root: Path,
    render_settings: Optional[ModelPreviewRenderSettings] = None,
    companion_entry: Optional[ArchiveEntry] = None,
    dependency_entries: Sequence[ArchiveEntry] = (),
    dependency_entries_complete: bool = False,
    archive_index_path: Optional[Path] = None,
    enabled_prefab_component_paths: Sequence[str] = (),
    model_property_indices: Optional[Mapping[str, int]] = None,
    preview_context_components: Sequence[NativePreviewContextComponent] = (),
    package_root: Optional[Path] = None,
    output_root: Optional[Path] = None,
    timeout_seconds: float = 3.0,
    stop_event: Any = None,
    use_service: bool = True,
    crash_dir: Optional[Path] = None,
    diagnostic_log: Optional[Path] = None,
    dds_cache_max_bytes: int = NATIVE_PREVIEW_CORE_DDS_CACHE_MAX_BYTES,
    dds_cache_target_bytes: int = NATIVE_PREVIEW_CORE_DDS_CACHE_TARGET_BYTES,
    presentation_geometry_payload: bytes = b"",
    presentation_geometry_source: str = "",
    on_progress: Optional[Callable[[HelperProgressEvent], None]] = None,
    inactivity_timeout_seconds: Optional[float] = None,
    max_total_timeout_seconds: Optional[float] = None,
) -> NativePreviewCoreAttempt:
    raise_if_cancelled(stop_event, "Native preview-core job cancelled.")
    dependency_entries = _validated_native_preview_dependency_entries(dependency_entries, complete=dependency_entries_complete)
    enabled_prefab_component_paths = _validated_enabled_prefab_component_paths(
        enabled_prefab_component_paths
    )
    model_property_indices = dict(
        _validated_model_property_indices(model_property_indices or {})
    )
    preview_context_components = _validated_preview_context_components(preview_context_components)
    binary = find_native_preview_core_binary()
    if binary is None:
        return NativePreviewCoreAttempt(
            status="missing",
            fallback_reason="cdmw-preview-core binary was not found",
        )
    job_root = create_preview_job_root()
    output_root = Path(output_root) if (external_output_root := output_root is not None) else job_root / "package"
    job_path = job_root / "job.json"
    report_path = job_root / "report.json"
    try:
        presentation_geometry_path = job_root / "presentation_geometry.bin" if presentation_geometry_payload else None
        if presentation_geometry_path is not None:
            presentation_geometry_path.write_bytes(presentation_geometry_payload)
        context_presentation_paths: list[Optional[Path]] = []
        for index, component in enumerate(preview_context_components):
            payload = bytes(component.presentation_geometry_payload or b"")
            if not payload:
                context_presentation_paths.append(None)
                continue
            context_path = job_root / f"context_presentation_{index:02d}.bin"
            context_path.write_bytes(payload)
            context_presentation_paths.append(context_path)
        emit_progress = bool(on_progress is not None or inactivity_timeout_seconds is not None)
        job = build_native_preview_core_job(
            entry,
            cache_root=cache_root,
            output_root=output_root,
            render_settings=render_settings,
            companion_entry=companion_entry,
            dependency_entries=dependency_entries,
            dependency_entries_complete=dependency_entries_complete,
            archive_index_path=archive_index_path,
            enabled_prefab_component_paths=enabled_prefab_component_paths,
            model_property_indices=model_property_indices,
            preview_context_components=preview_context_components,
            preview_context_presentation_paths=context_presentation_paths,
            package_root=package_root,
            presentation_geometry_path=presentation_geometry_path,
            presentation_geometry_source=presentation_geometry_source,
            emit_progress=emit_progress,
        )
        job_path.write_text(json.dumps(job, separators=(",", ":")), encoding="utf-8")
    except BaseException:
        remove_preview_job_root(job_root)
        raise
    started = time.perf_counter()
    job_dispatched_to_service = False
    def mark_job_dispatched() -> None:
        nonlocal job_dispatched_to_service
        job_dispatched_to_service = True
    def handle_stdout_progress_line(line: str) -> None:
        event = parse_helper_progress_line(line, helper=binary.name)
        if event is None:
            return
        elapsed_event = HelperProgressEvent(
            stage=event.stage,
            done=event.done,
            total=event.total,
            detail=event.detail,
            elapsed_seconds=max(0.0, time.perf_counter() - started),
            helper=event.helper,
        )
        if on_progress is not None:
            on_progress(elapsed_event)
        emit_helper_progress(elapsed_event)
    try:
        service_pid = 0
        if use_service:
            service = _get_native_preview_core_service(binary, crash_dir=crash_dir, diagnostic_log=diagnostic_log)
            service_kwargs: dict[str, Any] = {
                "timeout_seconds": max(0.5, float(timeout_seconds)),
                "stop_event": stop_event,
                "on_dispatched": mark_job_dispatched,
            }
            if inactivity_timeout_seconds is not None:
                service_kwargs["inactivity_timeout_seconds"] = inactivity_timeout_seconds
            if max_total_timeout_seconds is not None:
                service_kwargs["max_total_timeout_seconds"] = max_total_timeout_seconds
            if on_progress is not None:
                service_kwargs["on_progress"] = on_progress
            service.preview_job(
                job_path,
                report_path,
                **service_kwargs,
            )
            service_pid = service.process_id
            returncode, stdout_text, stderr_text = 0, "", ""
        else:
            command = [str(binary), "preview-job", str(job_path), str(report_path)]
            command.extend(_native_diagnostic_args(crash_dir=crash_dir, diagnostic_log=diagnostic_log))
            returncode, stdout_text, stderr_text = run_process_with_cancellation(
                command,
                timeout_seconds=max(0.5, float(timeout_seconds)),
                stop_event=stop_event,
                on_stdout_line=(handle_stdout_progress_line if emit_progress else None),
                inactivity_timeout_seconds=inactivity_timeout_seconds,
                max_total_timeout_seconds=max_total_timeout_seconds,
                recoverable_stall=bool(inactivity_timeout_seconds is not None),
            )
    except RunCancelled as cancelled:
        if job_dispatched_to_service and not getattr(cancelled, "preview_helper_finished", False):
            retain_preview_job_for_helper(job_root)
            _record_native_preview_core_python_event(
                "native_preview_core_cancel_after_dispatch",
                diagnostic_log=diagnostic_log,
                job_root=str(job_root),
                job_path=str(job_path),
                report_path=str(report_path),
            )
        else:
            remove_preview_job_root(job_root)
        raise
    except ProcessTimeoutExpired as exc:
        remove_preview_job_root(job_root)
        return NativePreviewCoreAttempt(
            status="error",
            fallback_reason=f"native preview-core stalled: {exc}",
            elapsed_ms=max(0.0, (time.perf_counter() - started) * 1000.0),
            report_path=str(report_path),
            job_root_path=str(job_root),
            stalled=True,
            stalled_stage=exc.stalled_stage,
            stall_kind=exc.stall_kind,
        )
    except Exception as exc:
        remove_preview_job_root(job_root)
        return NativePreviewCoreAttempt(
            status="error",
            fallback_reason=f"native preview-core launch failed: {exc}",
            elapsed_ms=max(0.0, (time.perf_counter() - started) * 1000.0),
            report_path=str(report_path),
            job_root_path=str(job_root),
        )
    elapsed_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
    io_report_path = filesystem_path(report_path)
    if returncode != 0 and not io_report_path.is_file():
        detail = (stderr_text or stdout_text or "").strip()
        remove_preview_job_root(job_root)
        return NativePreviewCoreAttempt(
            status="error",
            fallback_reason=f"native preview-core exited with code {returncode}: {detail[:500]}",
            elapsed_ms=elapsed_ms,
            report_path=str(report_path),
            job_root_path=str(job_root),
        )
    try:
        report = json.loads(io_report_path.read_text(encoding="utf-8"))
    except Exception as exc:
        remove_preview_job_root(job_root)
        return NativePreviewCoreAttempt(
            status="error",
            fallback_reason=f"native preview-core report unavailable: {exc}",
            elapsed_ms=elapsed_ms,
            report_path=str(report_path),
            job_root_path=str(job_root),
        )
    if not isinstance(report, Mapping):
        report = {"status": "error", "message": "native preview-core report was not an object"}
    else:
        report = dict(report)
    if returncode != 0:
        # Read structured failures even on a nonzero exit, but never promote a
        # package from a helper that wrote "ok" and then failed during teardown.
        if str(report.get("status", "")).strip().lower() == "ok":
            report["fallback_reason"] = f"native preview-core exited with code {returncode} after writing its report"
        report["status"] = "error"
    binary_signature = NativePreviewCoreServiceClient.resolve_binary_signature(binary)
    report.setdefault("native_preview_core_binary_mtime_ns", binary_signature[0])
    report.setdefault("native_preview_core_binary_size", binary_signature[1])
    if use_service and service_pid > 0:
        report.setdefault("native_preview_core_process_pid", service_pid)
    status = str(report.get("status") or "error").strip().lower()
    package_path = str(report.get("package_path") or "").strip()
    current_dds_paths = (
        _native_preview_core_manifest_dds_paths(package_path)
        if status == "ok" and package_path
        else ()
    )
    if current_dds_paths:
        mark_native_preview_package_path_recent(Path(package_path))
    # The current manifest remains live, so its DDS files are protected from this post-job prune.
    with native_preview_package_live_paths_guard() as live_package_paths:
        protected_dds_paths = tuple(current_dds_paths) + tuple(
            dds_path
            for live_package_path in live_package_paths
            for dds_path in _native_preview_core_manifest_dds_paths(live_package_path)
        )
        post_cache_prune_report = prune_native_preview_core_cache(
            cache_root,
            max_bytes=dds_cache_max_bytes,
            target_bytes=dds_cache_target_bytes,
            protected_paths=protected_dds_paths,
        )
    removed_files = int(post_cache_prune_report.get("removed_files", 0) or 0)
    removed_bytes = int(post_cache_prune_report.get("removed_bytes", 0) or 0)
    if removed_files:
        report.setdefault("native_preview_core_cache_pruned_files", removed_files)
        report.setdefault("native_preview_core_cache_pruned_bytes", removed_bytes)
    report.setdefault("native_preview_core_dds_cache_bytes", post_cache_prune_report.get("bytes", 0))
    report.setdefault("native_preview_core_dds_cache_files", post_cache_prune_report.get("files", 0))
    report.setdefault("native_preview_core_job_root", str(job_root))
    if status == "ok" and package_path:
        report.update(_repair_native_preview_core_manifest(package_path, render_settings))
    fallback_reason = str(report.get("fallback_reason") or report.get("message") or "").strip()
    if external_output_root:  # The caller owns output_root; only this transient protocol root is disposable.
        remove_preview_job_root(job_root)
    return NativePreviewCoreAttempt(
        status=status,
        package_path=package_path,
        fallback_reason=fallback_reason,
        diagnostics=dict(report),
        elapsed_ms=elapsed_ms,
        report_path="" if external_output_root else str(report_path),
        job_root_path="" if external_output_root else str(job_root),
    )


__all__ = [
    "NATIVE_PREVIEW_CORE_BACKEND_ID",
    "NATIVE_PREVIEW_CORE_BINARY_NAME",
    "NATIVE_PREVIEW_CORE_SERVICE_CACHE_RECYCLE_BYTES",
    "NATIVE_PREVIEW_CORE_DDS_CACHE_MAX_BYTES",
    "NATIVE_PREVIEW_CORE_DDS_CACHE_TARGET_BYTES",
    "NATIVE_PREVIEW_CORE_MAX_DEPENDENCY_ENTRIES",
    "NATIVE_PREVIEW_CORE_SERVICE_MAX_JOBS",
    "NATIVE_PREVIEW_CORE_SERVICE_PRIVATE_RECYCLE_BYTES",
    "NativePreviewCoreAttempt",
    "archive_entry_to_native_preview_core_dict",
    "build_native_preview_core_job",
    "default_native_preview_core_path",
    "find_native_preview_core_binary",
    "prune_native_preview_core_cache",
    "render_settings_to_native_preview_core_dict",
    "run_native_preview_core_preview_job",
    "shutdown_native_preview_core_service",
]


atexit.register(shutdown_native_preview_core_service)
