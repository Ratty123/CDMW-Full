"""Thread-safe error capture, breadcrumb trail, and worker-exception correlation."""

from __future__ import annotations

import os
import platform
import re
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cdmw.constants import APP_VERSION
from cdmw.domain.error_reporting import (
    BreadcrumbStep,
    DEDUP_WINDOW_SECONDS,
    ErrorIncident,
    MAX_BREADCRUMB_STEPS,
    MAX_INCIDENTS_RETAINED,
    build_incident_id,
    compute_incident_fingerprint,
    extract_error_code,
    format_timestamp,
    merge_duplicate_incident,
    redact_error_text,
    resolve_error_guidance,
)
from cdmw.services.diagnostics_service import (
    _is_app_traceback_path,
    _normalize_traceback_path,
    crash_report_context_from_text,
    parse_crash_report_header,
    traceback_diagnostic_details,
)

_CALLER_SKIP_FRAGMENTS = (
    "cdmw/services/error_capture_service.py",
    "cdmw/services/diagnostics_service.py",
    "cdmw/ui/localization.py",
    "cdmw/ui/shell/error_controller.py",
    "cdmw/ui/shell/log_controller.py",
    "cdmw/ui/shell/utility_controller.py",
    "cdmw/ui/shell/app_window.py",
    "cdmw/ui/shell/compact/workspace.py",
    "cdmw/workers/utility_workers.py",
    "cdmw/ui/commands/registry.py",
)

_PLUMBING_LOGGER_PREFIXES = (
    "cdmw.workers.utility_workers",
    "cdmw.ui.commands.registry",
    "cdmw.services.error_capture_service",
    "cdmw.ui.shell.error_controller",
)

_MAX_CAPTURED_TITLE_CHARS = 300
_MAX_CAPTURED_MESSAGE_CHARS = 16_000
_MAX_CAPTURED_DETAIL_CHARS = 32_000
_MAX_CAPTURED_TRACEBACK_CHARS = 32_000

_TRACEBACK_PATH_RE = re.compile(r'File "([^"]+)"')


@dataclass(frozen=True, slots=True)
class _CachedExceptionRecord:
    timestamp: float
    message: str
    exception_type: str
    source_location: str
    traceback_text: str
    operation: str = ""
    affected_file: str = ""


def _os_summary() -> str:
    if sys.platform == "win32":
        ver = sys.getwindowsversion()
        return f"Windows {ver.major}.{ver.minor} (Build {ver.build}) / Python {platform.python_version()}"
    return f"{platform.system()} {platform.release()} / Python {platform.python_version()}"


def _normalize_traceback(text: str) -> str:
    if not text:
        return ""
    return _TRACEBACK_PATH_RE.sub(lambda m: f'File "{_normalize_traceback_path(m.group(1))}"', str(text))


def _caller_source_location() -> str:
    """Walk the Python call stack to locate the owning CDMW module outside error plumbing."""

    try:
        frame = sys._getframe(2)
    except Exception:
        return "unknown"
    fallback = ""
    depth = 0
    while frame is not None and depth < 40:
        depth += 1
        code = frame.f_code
        raw_path = str(code.co_filename or "")
        normalized = _normalize_traceback_path(raw_path)
        if _is_app_traceback_path(raw_path) or normalized.startswith("tools/"):
            candidate = f"{normalized}:{frame.f_lineno} in {code.co_name}"
            if not any(normalized.endswith(frag) for frag in _CALLER_SKIP_FRAGMENTS):
                return candidate
            if not fallback:
                fallback = candidate
        frame = frame.f_back
    return fallback or "unknown"


class ErrorCaptureService:
    """Centralized, thread-safe breadcrumb and error-incident store."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._guard = threading.local()
        self._steps: deque[BreadcrumbStep] = deque(maxlen=MAX_BREADCRUMB_STEPS)
        self._incidents: deque[ErrorIncident] = deque(maxlen=MAX_INCIDENTS_RETAINED)
        self._popped_incident_ids: set[str] = set()
        self._recent_exceptions: deque[_CachedExceptionRecord] = deque(maxlen=25)
        self._listeners: list[Callable[[ErrorIncident, bool], None]] = []
        self._clear_listeners: list[Callable[[], None]] = []
        self._context_provider: Callable[[], Mapping[str, str]] | None = None
        self._code_guidance_map: dict[str, str] = {}
        self._archive_root = ""
        self._workspace_root = ""
        self._current_tool_key = ""
        self._current_tool_label = ""
        self._last_operation = ""
        self._last_affected_file = ""
        self._last_step_monotonic = 0.0
        self._last_incident_monotonic = 0.0

    def configure_paths(self, *, archive_root: str = "", workspace_root: str = "") -> None:
        with self._lock:
            if archive_root:
                self._archive_root = str(archive_root)
            if workspace_root:
                self._workspace_root = str(workspace_root)

    def set_code_guidance_map(self, guidance: Mapping[str, str]) -> None:
        with self._lock:
            self._code_guidance_map = {str(k): str(v) for k, v in guidance.items()}

    def set_context_provider(self, provider: Callable[[], Mapping[str, str]] | None) -> None:
        with self._lock:
            self._context_provider = provider

    def add_listener(self, listener: Callable[[ErrorIncident, bool], None]) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[ErrorIncident, bool], None]) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def add_clear_listener(self, listener: Callable[[], None]) -> None:
        with self._lock:
            if listener not in self._clear_listeners:
                self._clear_listeners.append(listener)

    def remove_clear_listener(self, listener: Callable[[], None]) -> None:
        with self._lock:
            if listener in self._clear_listeners:
                self._clear_listeners.remove(listener)

    def make_redactor(self) -> Callable[[str], str]:
        with self._lock:
            archive_root = self._archive_root
            workspace_root = self._workspace_root
        return lambda text: redact_error_text(
            text,
            archive_root=archive_root,
            workspace_root=workspace_root,
        )

    def redact(self, text: object) -> str:
        return self.make_redactor()(str(text or ""))

    def record_tool_navigation(self, tool_key: str, tool_label: str = "") -> None:
        key = str(tool_key or "").strip()
        label = str(tool_label or key).strip()
        with self._lock:
            self._current_tool_key = key
            self._current_tool_label = label
        if label:
            self.record_step("navigation", f"Opened {label}", tool_key=key)

    def record_operation(self, operation: str, *, tool_key: str = "", target: str = "", **fields: object) -> None:
        op_text = str(operation or "").strip()
        if not op_text:
            return
        file_target = str(
            target
            or fields.get("path")
            or fields.get("source_path")
            or fields.get("package_root")
            or fields.get("file")
            or ""
        ).strip()
        with self._lock:
            self._last_operation = op_text
            if file_target:
                self._last_affected_file = file_target
            active_tool = str(tool_key or self._current_tool_key).strip()
        self.record_step("operation", op_text, tool_key=active_tool, target=file_target)

    def record_step(
        self,
        category: str,
        summary: str,
        *,
        tool_key: str = "",
        target: str = "",
        detail: str = "",
    ) -> BreadcrumbStep | None:
        clean_summary = " ".join(str(summary or "").split()).strip()
        if not clean_summary:
            return None
        clean_category = str(category or "action").strip()
        clean_target = str(target or "").strip()
        now = time.time()
        mono = time.monotonic()
        with self._lock:
            active_tool = str(tool_key or self._current_tool_key).strip()
            if clean_target:
                self._last_affected_file = clean_target
            step = BreadcrumbStep(
                timestamp=now,
                time_text=format_timestamp(now),
                category=clean_category,
                tool_key=active_tool,
                summary=clean_summary[:240],
                target=clean_target[:512],
                detail=str(detail or "")[:400],
            )
            if self._steps:
                prev = self._steps[-1]
                if (
                    (prev.category, prev.tool_key, prev.summary, prev.target)
                    == (step.category, step.tool_key, step.summary, step.target)
                    and (mono - self._last_step_monotonic) <= 0.5
                ):
                    self._steps[-1] = step
                    self._last_step_monotonic = mono
                    return step
            self._steps.append(step)
            self._last_step_monotonic = mono
            return step

    def record_worker_exception(
        self,
        message: str,
        *,
        exc_info: tuple[Any, Any, Any] | None = None,
        traceback_text: str = "",
        source_location: str = "",
        exception_type: str = "",
        operation: str = "",
        affected_file: str = "",
    ) -> None:
        tb_text = str(traceback_text or "")
        exc_name = str(exception_type or "")
        if not tb_text and exc_info is not None and len(exc_info) == 3 and exc_info[0] is not None:
            tb_text = "".join(traceback.format_exception(*exc_info))
            exc_name = exc_name or getattr(exc_info[0], "__name__", "")
        tb_text = _normalize_traceback(tb_text)
        loc = str(source_location or "")
        if tb_text:
            parsed = traceback_diagnostic_details(tb_text)
            if not loc or loc == "unknown":
                loc = parsed["likely_location"]
            if not exc_name:
                exc_name = parsed["exception_type"]
        record = _CachedExceptionRecord(
            timestamp=time.monotonic(),
            message=str(message or "").strip(),
            exception_type=exc_name,
            source_location=loc,
            traceback_text=tb_text,
            operation=str(operation or ""),
            affected_file=str(affected_file or ""),
        )
        with self._lock:
            self._recent_exceptions.append(record)

    def record_logged_error(
        self,
        *,
        severity: str,
        component: str,
        message: str,
        source_file: str,
        source_line: int,
        function: str,
        traceback_text: str = "",
    ) -> None:
        if getattr(self._guard, "active", False):
            return
        self._guard.active = True
        try:
            loc = f"{_normalize_traceback_path(source_file)}:{source_line} in {function}" if source_file else "unknown"
            tb_norm = _normalize_traceback(traceback_text)
            exc_type = ""
            if tb_norm:
                parsed = traceback_diagnostic_details(tb_norm)
                if parsed["likely_location"] != "unknown":
                    loc = parsed["likely_location"]
                exc_type = parsed["exception_type"]
            self.record_worker_exception(
                message,
                traceback_text=tb_norm,
                source_location=loc,
                exception_type=exc_type,
            )
            comp = str(component or "").strip()
            if comp.startswith(_PLUMBING_LOGGER_PREFIXES):
                return
            if str(severity).lower() in {"error", "critical"}:
                self._capture_error_unlocked_reentrant(
                    kind="logged_error",
                    title=f"Error in {comp}" if comp else "Application Error",
                    message=message,
                    severity=str(severity).lower(),
                    source_location=loc,
                    exception_type=exc_type,
                    traceback_text=tb_norm,
                    auto_popup=False,
                )
        finally:
            self._guard.active = False

    def _correlate_recent_exception(self, message: str) -> _CachedExceptionRecord | None:
        msg = str(message or "").strip()
        if not msg:
            return None
        now_mono = time.monotonic()
        with self._lock:
            for record in reversed(self._recent_exceptions):
                if (now_mono - record.timestamp) > 10.0:
                    continue
                if record.message and (record.message == msg or record.message in msg or msg in record.message):
                    return record
        return None

    def _live_ui_context(self) -> dict[str, str]:
        provider = None
        with self._lock:
            provider = self._context_provider
        if provider is None or threading.current_thread() is not threading.main_thread():
            return {}
        try:
            data = provider()
            return {str(k): str(v or "") for k, v in data.items()} if isinstance(data, Mapping) else {}
        except Exception:
            return {}

    def capture_error(
        self,
        *,
        kind: str,
        title: str,
        message: str,
        severity: str = "error",
        error_code: str = "",
        guidance: str = "",
        tool_key: str = "",
        tool_label: str = "",
        operation: str = "",
        affected_file: str = "",
        source_location: str = "",
        exc: BaseException | None = None,
        exc_info: tuple[Any, Any, Any] | None = None,
        exception_type: str = "",
        detail: str = "",
        traceback_text: str = "",
        crash_report_path: str = "",
        auto_popup: bool = False,
    ) -> tuple[ErrorIncident, bool]:
        """Capture, enrich, deduplicate, and publish an ErrorIncident."""

        if getattr(self._guard, "active", False):
            now = time.time()
            fb = ErrorIncident(
                incident_id=build_incident_id(now, "reentrant"),
                fingerprint="reentrant",
                timestamp=now,
                time_text=format_timestamp(now),
                severity=str(severity or "error").lower(),
                kind=str(kind or "error"),
                title=str(title or "Error")[:_MAX_CAPTURED_TITLE_CHARS],
                message=str(message or "")[:_MAX_CAPTURED_MESSAGE_CHARS],
            )
            return fb, False
        self._guard.active = True
        try:
            return self._capture_error_unlocked_reentrant(
                kind=kind,
                title=title,
                message=message,
                severity=severity,
                error_code=error_code,
                guidance=guidance,
                tool_key=tool_key,
                tool_label=tool_label,
                operation=operation,
                affected_file=affected_file,
                source_location=source_location,
                exc=exc,
                exc_info=exc_info,
                exception_type=exception_type,
                detail=detail,
                traceback_text=traceback_text,
                crash_report_path=crash_report_path,
                auto_popup=auto_popup,
            )
        finally:
            self._guard.active = False

    def _capture_error_unlocked_reentrant(
        self,
        *,
        kind: str,
        title: str,
        message: str,
        severity: str = "error",
        error_code: str = "",
        guidance: str = "",
        tool_key: str = "",
        tool_label: str = "",
        operation: str = "",
        affected_file: str = "",
        source_location: str = "",
        exc: BaseException | None = None,
        exc_info: tuple[Any, Any, Any] | None = None,
        exception_type: str = "",
        detail: str = "",
        traceback_text: str = "",
        crash_report_path: str = "",
        auto_popup: bool = False,
    ) -> tuple[ErrorIncident, bool]:

        tb_text = str(traceback_text or "")
        exc_name = str(exception_type or "")
        if not tb_text and exc is not None:
            tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            exc_name = exc_name or type(exc).__name__
        elif not tb_text and exc_info is not None and len(exc_info) == 3 and exc_info[0] is not None:
            tb_text = "".join(traceback.format_exception(*exc_info))
            exc_name = exc_name or getattr(exc_info[0], "__name__", "")
        tb_text = _normalize_traceback(tb_text)

        loc = str(source_location or "").strip()
        if tb_text:
            parsed = traceback_diagnostic_details(tb_text)
            if not loc or loc == "unknown":
                loc = parsed["likely_location"]
            if not exc_name:
                exc_name = parsed["exception_type"]
            if not message and parsed["exception"] != "unknown":
                message = parsed["exception"]

        if not tb_text or not loc or loc == "unknown":
            correlated = self._correlate_recent_exception(message)
            if correlated is not None:
                tb_text = tb_text or correlated.traceback_text
                exc_name = exc_name or correlated.exception_type
                if (not loc or loc == "unknown") and correlated.source_location:
                    loc = correlated.source_location
                operation = operation or correlated.operation
                affected_file = affected_file or correlated.affected_file

        if not loc or loc == "unknown":
            loc = _caller_source_location()

        live_ctx = self._live_ui_context()
        now = time.time()
        now_mono = time.monotonic()
        with self._lock:
            resolved_tool_key = str(tool_key or live_ctx.get("tool_key") or self._current_tool_key).strip()
            resolved_tool_label = str(
                tool_label or live_ctx.get("tool_label") or self._current_tool_label or resolved_tool_key or "Application"
            ).strip()
            resolved_operation = str(operation or live_ctx.get("operation") or self._last_operation).strip()
            resolved_file = str(affected_file or live_ctx.get("affected_file") or self._last_affected_file).strip()
            archive_root = live_ctx.get("archive_root") or self._archive_root
            workspace_root = live_ctx.get("workspace_root") or self._workspace_root
            if archive_root:
                self._archive_root = archive_root
            if workspace_root:
                self._workspace_root = workspace_root
            guidance_map = dict(self._code_guidance_map)
            steps_snapshot = tuple(self._steps)

        resolved_code = extract_error_code(message, detail, explicit_code=error_code)
        resolved_guidance = resolve_error_guidance(
            resolved_code,
            f"{message}\n{detail}",
            exc_name,
            explicit_guidance=guidance,
            code_guidance_map=guidance_map,
        )
        clean_title = (str(title or "Error").strip() or "Error")[:_MAX_CAPTURED_TITLE_CHARS]
        clean_message = (str(message or clean_title).strip() or clean_title)[:_MAX_CAPTURED_MESSAGE_CHARS]
        clean_detail = str(detail or "").strip()[:_MAX_CAPTURED_DETAIL_CHARS]
        bounded_tb = tb_text[:_MAX_CAPTURED_TRACEBACK_CHARS]
        fingerprint = compute_incident_fingerprint(kind, resolved_code, loc, exc_name, clean_message)
        runtime_mode = "packaged" if getattr(sys, "frozen", False) else "source"
        incoming = ErrorIncident(
            incident_id=build_incident_id(now, fingerprint),
            fingerprint=fingerprint,
            timestamp=now,
            time_text=format_timestamp(now),
            severity=str(severity or "error").lower(),
            kind=str(kind or "error"),
            title=clean_title,
            message=clean_message,
            error_code=resolved_code,
            guidance=resolved_guidance,
            tool_key=resolved_tool_key,
            tool_label=resolved_tool_label,
            operation=resolved_operation,
            affected_file=resolved_file,
            source_location=loc or "unknown",
            exception_type=exc_name,
            detail=clean_detail,
            traceback_text=bounded_tb,
            steps=steps_snapshot,
            app_version=APP_VERSION,
            os_summary=_os_summary(),
            runtime_mode=runtime_mode,
            crash_report_path=str(crash_report_path or ""),
            occurrence_count=1,
            last_seen_at=now,
        )

        is_new, published, notify_popup, listeners = self._publish_or_dedup_incident(
            incoming,
            now_mono=now_mono,
            auto_popup=auto_popup,
        )
        for listener in listeners:
            try:
                listener(published, notify_popup)
            except Exception:
                pass
        return published, is_new

    def _publish_or_dedup_incident(
        self,
        incoming: ErrorIncident,
        *,
        now_mono: float,
        auto_popup: bool,
    ) -> tuple[bool, ErrorIncident, bool, tuple[Callable[[ErrorIncident, bool], None], ...]]:
        is_new = True
        published = incoming
        notify_popup = False
        with self._lock:
            if self._incidents and (now_mono - self._last_incident_monotonic) <= DEDUP_WINDOW_SECONDS:
                latest = self._incidents[-1]
                lat_msg = latest.message.strip()
                inc_msg = incoming.message.strip()
                same_fp = latest.fingerprint == incoming.fingerprint
                same_msg_recent = lat_msg == inc_msg
                sub_msg_recent = (
                    min(len(lat_msg), len(inc_msg)) >= 12
                    and (lat_msg in inc_msg or inc_msg in lat_msg)
                )
                same_tb_tail = (
                    bool(latest.traceback_text)
                    and bool(incoming.traceback_text)
                    and latest.traceback_text[-500:] == incoming.traceback_text[-500:]
                )
                if same_fp or same_msg_recent or sub_msg_recent or same_tb_tail:
                    published = merge_duplicate_incident(latest, incoming)
                    self._incidents[-1] = published
                    self._last_incident_monotonic = now_mono
                    is_new = False
            if is_new:
                self._incidents.append(incoming)
                self._last_incident_monotonic = now_mono
                valid_ids = {item.incident_id for item in self._incidents}
                self._popped_incident_ids.intersection_update(valid_ids)
            if auto_popup and (is_new or published.incident_id not in self._popped_incident_ids):
                notify_popup = True
                self._popped_incident_ids.add(published.incident_id)
            listeners = tuple(self._listeners)
        return is_new, published, notify_popup, listeners

    def incidents(self) -> tuple[ErrorIncident, ...]:
        with self._lock:
            return tuple(reversed(self._incidents))

    def latest_incident(self) -> ErrorIncident | None:
        with self._lock:
            return self._incidents[-1] if self._incidents else None

    def error_count(self) -> int:
        with self._lock:
            return len(self._incidents)

    def recent_steps(self, *, limit: int = MAX_BREADCRUMB_STEPS) -> tuple[BreadcrumbStep, ...]:
        with self._lock:
            return tuple(self._steps)[-max(1, int(limit)) :]

    def clear_incidents(self) -> None:
        with self._lock:
            self._incidents.clear()
            self._popped_incident_ids.clear()
            clear_listeners = tuple(self._clear_listeners)
        for listener in clear_listeners:
            try:
                listener()
            except Exception:
                pass


def incident_from_crash_report_file(
    report_path: Path,
    *,
    app_version: str = APP_VERSION,
) -> ErrorIncident | None:
    """Build an ErrorIncident from a persisted previous-session or native crash log."""

    try:
        path = Path(report_path)
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    header = parse_crash_report_header(text)
    context = crash_report_context_from_text(text)
    kind = header.get("Kind") or "previous_session_unclean_exit"
    loc = header.get("Likely Location") or "unknown"
    exc = header.get("Exception") or "Previous session closed unexpectedly"
    exc_type = ""
    if ":" in exc and exc.split(":", 1)[0].strip().isidentifier():
        exc_type = exc.split(":", 1)[0].strip()
    fp = header.get("Fingerprint") or compute_incident_fingerprint(kind, "", loc, exc_type, exc)
    now = time.time()
    op_raw = context.get("last_active_operation")
    op_label = ""
    if isinstance(op_raw, Mapping):
        op_label = str(op_raw.get("operation") or "")
    elif op_raw is not None:
        op_label = str(op_raw)
    affected = str(context.get("selected_archive_path") or "")
    current_tab = str(context.get("current_tab") or "")
    resolved_code = extract_error_code(exc, text)
    resolved_guidance = resolve_error_guidance(resolved_code, f"{exc}\n{text[:4000]}", exc_type)
    if not resolved_guidance:
        resolved_guidance = (
            "CDMW detected that the previous session ended unexpectedly. "
            "Review the attached logs or submit a report if this repeats."
        )
    return ErrorIncident(
        incident_id=build_incident_id(now, fp),
        fingerprint=fp,
        timestamp=now,
        time_text=header.get("Time") or format_timestamp(now),
        severity="critical",
        kind=kind,
        title="Previous session did not shut down cleanly",
        message=exc,
        error_code=resolved_code,
        guidance=resolved_guidance,
        tool_key="",
        tool_label=current_tab or "Previous Session",
        operation=op_label,
        affected_file=affected,
        source_location=loc,
        exception_type=exc_type,
        detail=text[:6000],
        app_version=header.get("Version") or app_version,
        os_summary=_os_summary(),
        runtime_mode="packaged" if getattr(sys, "frozen", False) else "source",
        crash_report_path=str(path),
        last_seen_at=now,
    )


_CAPTURE_LOCK = threading.Lock()
_ACTIVE_CAPTURE: ErrorCaptureService | None = None


def active_error_capture() -> ErrorCaptureService:
    global _ACTIVE_CAPTURE
    if _ACTIVE_CAPTURE is None:
        with _CAPTURE_LOCK:
            if _ACTIVE_CAPTURE is None:
                _ACTIVE_CAPTURE = ErrorCaptureService()
    return _ACTIVE_CAPTURE


def reset_active_error_capture() -> ErrorCaptureService:
    global _ACTIVE_CAPTURE
    with _CAPTURE_LOCK:
        _ACTIVE_CAPTURE = ErrorCaptureService()
        return _ACTIVE_CAPTURE


def record_error_breadcrumb(
    category: str,
    summary: str,
    *,
    tool_key: str = "",
    target: str = "",
    detail: str = "",
) -> BreadcrumbStep | None:
    return active_error_capture().record_step(
        category,
        summary,
        tool_key=tool_key,
        target=target,
        detail=detail,
    )


def capture_application_error(**kwargs: object) -> tuple[ErrorIncident, bool]:
    return active_error_capture().capture_error(**kwargs)  # type: ignore[arg-type]


__all__ = [
    "ErrorCaptureService",
    "active_error_capture",
    "capture_application_error",
    "incident_from_crash_report_file",
    "record_error_breadcrumb",
    "reset_active_error_capture",
]
