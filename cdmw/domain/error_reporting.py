"""Pure domain contracts, redaction, guidance, and formatting for unified error reporting."""

from __future__ import annotations

import hashlib
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path


MAX_BREADCRUMB_STEPS = 60
MAX_INCIDENTS_RETAINED = 100
MAX_COPYABLE_TRACEBACK_CHARS = 8_000
MAX_COPYABLE_DETAIL_CHARS = 4_000
MAX_COPYABLE_MESSAGE_CHARS = 4_000
DEDUP_WINDOW_SECONDS = 5.0

KNOWN_ARCHIVE_ERROR_CODES = frozenset(
    {
        "worker_missing",
        "backend_incompatible",
        "source_missing",
        "permission_denied",
        "file_sharing",
        "operation_timeout",
        "invalid_archive",
        "unsupported_operation",
        "invalid_data",
        "export_destination_protected",
        "worker_failure",
        "worker_crashed",
        "protocol_failure",
        "startup_timeout",
        "dispatch_failed",
        "item_names_unavailable",
        "indexer_timeout",
        "request_stalled",
        "unknown_error",
    }
)

_UPPER_CODE_RE = re.compile(
    r"\b((?:MAT|VIEW|EDIT|WRITEBACK|PACKAGE|RENDERER|TOPOLOGY)_[A-Z0-9_]+)\b"
)
_ARCHIVE_CODE_RE = re.compile(
    r"\b(" + "|".join(sorted(KNOWN_ARCHIVE_ERROR_CODES)) + r")\b"
)
_WINERROR_RE = re.compile(r"(?:\[WinError\s+(\d+)\]|win32\s+error\s+(\d+)|error\s+code\s*[:=]?\s*(\d+))", re.IGNORECASE)
_NTSTATUS_RE = re.compile(r"\b(0xC0000[0-9A-Fa-f]{3})\b")

_ERROR_INDICATORS = (
    "failed",
    "failure",
    "error",
    "could not",
    "cannot",
    "unable to",
    "crash",
    "corrupt",
    "denied",
    "timed out",
    "timeout",
    "invalid",
    "missing",
    "not found",
    "broken",
    "exception",
    "unreadable",
    "unhandled",
    "refused",
    "blocked",
    "unavailable",
    "incompatible",
    "device lost",
    "aborted",
    "terminated",
    "exit code",
    "unexpected result",
    "not saved",
    "could not be parsed",
)
_NON_ERROR_REMINDER_PREFIXES = (
    "wait for ",
    "select ",
    "choose ",
    "open a ",
    "open an ",
    "load ",
    "no ",
    "nothing ",
)
_NON_ERROR_EXCLUSIONS = (
    "disabled after in-game crash testing",
)

_EXCEPTION_GUIDANCE: tuple[tuple[str, str], ...] = (
    ("PermissionError", "Check that the file or folder is not read-only or locked by the game or another tool, and verify folder permissions."),
    ("FileNotFoundError", "Verify the target path exists and that the configured game/workspace folder has not moved."),
    ("IsADirectoryError", "A file path was expected, but a folder was selected instead."),
    ("NotADirectoryError", "A folder path was expected, but a file was selected instead."),
    ("MemoryError", "Close memory-heavy tools or large previews and retry with a smaller selection."),
    ("TimeoutError", "The operation exceeded its time limit. Check whether a helper process stalled and retry."),
    ("BadZipFile", "The archive or ZIP file appears incomplete or damaged. Verify the source file before retrying."),
    ("JSONDecodeError", "A JSON configuration, project, or helper response could not be parsed. Keep the file for inspection."),
    ("UnicodeDecodeError", "A file or helper output contained unexpected text encoding."),
    ("UnicodeError", "A path or file contained characters that could not be encoded or decoded."),
    ("OSError", "An operating-system file or process error occurred. Check path access, locks, and free disk space."),
)

_WINERROR_GUIDANCE: dict[str, str] = {
    "2": "The system could not find the specified file. Check that the path exists and rescan if needed.",
    "3": "The system could not find the specified folder path. Check your configured folders.",
    "5": "Windows denied access (WinError 5). Close any app holding the file and check folder permissions.",
    "32": "The file is in use by another process (WinError 32). Close the game, mod manager, or editor holding it and retry.",
    "33": "Another process locked part of the file (WinError 33). Close competing apps and retry.",
    "112": "Not enough disk space (WinError 112). Free space on the output or temporary drive and retry.",
    "123": "The filename or path syntax is invalid (WinError 123). Remove unsupported characters.",
    "126": "A required DLL or helper dependency could not be loaded (WinError 126). Verify the complete CDMW installation.",
    "127": "A required helper entry point was missing (WinError 127). Ensure all CDMW files are from the same release.",
    "193": "An executable or DLL is not a valid 64-bit Windows binary (WinError 193).",
    "206": "The filename or path is too long (WinError 206). Move the workspace or export folder closer to a drive root.",
}

_NTSTATUS_GUIDANCE: dict[str, str] = {
    "0XC0000005": "A native helper or driver hit an access violation (0xC0000005). Save or copy this report and include the native log.",
    "0XC000007B": "A native helper hit an invalid image/architecture mismatch (0xC000007B). Reinstall matching CDMW binaries.",
    "0XC0000135": "A required DLL was missing when launching a helper (0xC0000135). Ensure the CDMW package is complete.",
    "0XC0000142": "A helper DLL failed to initialize (0xC0000142). Check antivirus exclusions and Visual C++ runtime.",
}


@dataclass(frozen=True, slots=True)
class BreadcrumbStep:
    """One chronological user or application action leading up to an error."""

    timestamp: float
    time_text: str
    category: str
    tool_key: str
    summary: str
    target: str = ""
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ErrorIncident:
    """Structured, copy- and export-ready representation of any CDMW error."""

    incident_id: str
    fingerprint: str
    timestamp: float
    time_text: str
    severity: str
    kind: str
    title: str
    message: str
    error_code: str = ""
    guidance: str = ""
    tool_key: str = ""
    tool_label: str = ""
    operation: str = ""
    affected_file: str = ""
    source_location: str = ""
    exception_type: str = ""
    detail: str = ""
    traceback_text: str = ""
    steps: tuple[BreadcrumbStep, ...] = ()
    app_version: str = ""
    os_summary: str = ""
    runtime_mode: str = ""
    crash_report_path: str = ""
    occurrence_count: int = 1
    last_seen_at: float = 0.0


def format_timestamp(epoch: float | None = None) -> str:
    value = time.time() if epoch is None else float(epoch)
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(value))


def _game_root(archive_root: str) -> str:
    if not archive_root:
        return ""
    root = Path(archive_root)
    return str(root.parent) if root.name.lower() == "image" else ""


def redact_error_text(
    value: object,
    *,
    archive_root: str = "",
    workspace_root: str = "",
    user_profile: str | None = None,
    temp_dir: str | None = None,
) -> str:
    """Redact personal filesystem paths, credentials, and URLs while keeping asset/source paths."""

    raw = str(value or "").replace("\x00", "")
    if not raw:
        return ""
    profile = (
        os.environ.get("USERPROFILE") or os.environ.get("HOME") or str(Path.home())
        if user_profile is None
        else str(user_profile)
    )
    temp = (
        os.environ.get("TEMP") or os.environ.get("TMP") or ""
        if temp_dir is None
        else str(temp_dir)
    )
    game_root = _game_root(archive_root)
    roots = (
        (archive_root, "<ARCHIVE_ROOT>"),
        (game_root, "<GAME_ROOT>"),
        (workspace_root, "<CDMW_WORKSPACE>"),
        (profile, "<USER_PROFILE>"),
        (temp, "<TEMP>"),
    )
    text = raw
    for root, label in sorted(((p, lbl) for p, lbl in roots if p), key=lambda item: len(item[0]), reverse=True):
        pattern = r"[\\/]".join(re.escape(part) for part in re.split(r"[\\/]", root.rstrip("\\/")))
        text = re.sub(pattern + r"(?=$|[\\/\s\"'):,])", lambda _: label, text, flags=re.IGNORECASE)
    text = re.sub(r"(?i)\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)", "<REDACTED>", text)
    text = re.sub(r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+)?[^\r\n,;]+", r"\1<REDACTED>", text)
    text = re.sub(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{12,}=*", "Bearer <REDACTED>", text)
    text = re.sub(
        r"(?i)((?:api[_ -]?key|access[_ -]?token|password|secret|token)\s*[=:]\s*)[^\s,;)\]]+",
        r"\1<REDACTED>",
        text,
    )
    text = re.sub(r"(?:https?|file)://[^\s\"<>]+", "<URL_REDACTED>", text)

    def _redact_local_path(match: re.Match[str], *, preserve_quote: bool = False) -> str:
        quote = match.group(1) if preserve_quote else ""
        candidate = match.group(2) if preserve_quote else match.group(0)
        normalized = candidate.replace("\\", "/")
        lowered = normalized.lower()
        for marker in ("/cdmw/", "/cdmw_app.py", "/tools/"):
            idx = lowered.rfind(marker)
            if idx >= 0:
                return f"{quote}{normalized[idx + 1 :]}{quote}"
        return f"{quote}<LOCAL_PATH>{quote}"

    text = re.sub(
        r"([\"'])((?:[A-Za-z]:[\\/]|\\\\|/(?:home|Users|tmp|mnt)/)[^\r\n\"'<>|]+)\1",
        lambda m: _redact_local_path(m, preserve_quote=True),
        text,
    )
    text = re.sub(
        r"(?i)(?:\b[A-Z]:[\\/]|\\\\)(?:[^\r\n\"'<>|:*?\[]+[\\/])?[^\s\"'<>|:*?\[]+\.[A-Za-z0-9_]{1,10}",
        _redact_local_path,
        text,
    )
    text = re.sub(r"(?i)(?:\b[A-Z]:[\\/]|\\\\)[^\s\"'<>|,;)\]]+", _redact_local_path, text)
    text = re.sub(r"(?<![\w<>])/(?:home|Users|tmp|mnt)/[^\s\"'<>|,;)\]]+", _redact_local_path, text)
    return text


def extract_error_code(message: str = "", detail: str = "", explicit_code: str = "") -> str:
    """Return an explicit error code or extract a known CDMW diagnostic identifier."""

    cleaned = str(explicit_code or "").strip()
    if cleaned:
        return cleaned[:128]
    combined = f"{message}\n{detail}"
    upper = _UPPER_CODE_RE.search(combined)
    if upper:
        return upper.group(1)
    archive = _ARCHIVE_CODE_RE.search(combined)
    if archive:
        return archive.group(1)
    return ""


_HARD_FAILURE_INDICATORS = (
    "failed",
    "failure",
    "could not",
    "unable to",
    "crash",
    "corrupt",
    "timed out",
    "timeout",
    "access denied",
    "access is denied",
    "permission denied",
    "exception",
    "traceback",
    "unreadable",
    "unhandled",
    "device lost",
    "aborted",
    "terminated",
    "exit code",
    "unexpected result",
    "could not be parsed",
)
_GUARDRAIL_STATUS_MARKERS = (
    "another background task is still running",
    "is still running",
    "wait for ",
    "open a ",
    "open an ",
    "select ",
    "choose ",
    "nothing to ",
    "already running",
    "disabled after in-game crash testing",
)


def is_error_like_message(title: str, message: str, *, has_exception: bool = False) -> bool:
    """Distinguish real failures from benign validation/selection reminders."""

    if has_exception:
        return True
    combined = f"{title} {message}".strip()
    if not combined:
        return False
    lowered = combined.casefold()
    if any(excl in lowered for excl in _NON_ERROR_EXCLUSIONS):
        return False
    if extract_error_code(message, title):
        return True
    if any(marker in lowered for marker in _ERROR_INDICATORS):
        return True
    msg_lower = str(message or "").strip().casefold()
    if msg_lower.startswith(_NON_ERROR_REMINDER_PREFIXES):
        return False
    return False


def should_auto_popup_status_error(
    message: str,
    *,
    error_code: str = "",
    has_exception: bool = False,
) -> bool:
    """Return True when a status-bar error represents a hard failure worth auto-popping."""

    if has_exception:
        return True
    text = str(message or "").strip()
    if not text:
        return False
    lowered = text.casefold()
    if any(excl in lowered for excl in _NON_ERROR_EXCLUSIONS):
        return False
    if str(error_code or "").strip() or extract_error_code(text):
        return True
    if _WINERROR_RE.search(text) or _NTSTATUS_RE.search(text):
        return True
    if any(guard in lowered for guard in _GUARDRAIL_STATUS_MARKERS):
        return False
    return any(marker in lowered for marker in _HARD_FAILURE_INDICATORS)


def resolve_error_guidance(
    error_code: str = "",
    message: str = "",
    exception_type: str = "",
    *,
    explicit_guidance: str = "",
    code_guidance_map: Mapping[str, str] | None = None,
) -> str:
    """Return actionable guidance for an error code, WinError, NTSTATUS, or exception class."""

    cleaned = str(explicit_guidance or "").strip()
    if cleaned:
        return cleaned
    code = str(error_code or "").strip()
    if code and code_guidance_map and code in code_guidance_map:
        return str(code_guidance_map[code]).strip()
    combined = f"{message}\n{exception_type}"
    nt_match = _NTSTATUS_RE.search(combined)
    if nt_match:
        nt_key = nt_match.group(1).upper()
        if nt_key in _NTSTATUS_GUIDANCE:
            return _NTSTATUS_GUIDANCE[nt_key]
    win_match = _WINERROR_RE.search(combined)
    if win_match:
        win_code = next((group for group in win_match.groups() if group), "")
        if win_code in _WINERROR_GUIDANCE:
            return _WINERROR_GUIDANCE[win_code]
    exc_name = str(exception_type or "").strip()
    for candidate, guide in _EXCEPTION_GUIDANCE:
        if exc_name == candidate or exc_name.endswith(f".{candidate}"):
            return guide
    lowered = combined.casefold()
    if "permission denied" in lowered or "access is denied" in lowered:
        return _WINERROR_GUIDANCE["5"]
    if "being used by another process" in lowered or "sharing violation" in lowered:
        return _WINERROR_GUIDANCE["32"]
    if "no space left on device" in lowered:
        return _WINERROR_GUIDANCE["112"]
    if "timed out" in lowered or "timeout" in lowered:
        return "The operation exceeded its time limit. Check whether a helper process stalled and retry."
    return ""


def compute_incident_fingerprint(
    kind: str,
    error_code: str,
    source_location: str,
    exception_type: str,
    message: str,
) -> str:
    first_line = str(message or "").strip().splitlines()[0][:240] if str(message or "").strip() else ""
    seed = "|".join(
        (
            str(kind or "").strip(),
            str(error_code or "").strip(),
            str(source_location or "unknown").strip(),
            str(exception_type or "").strip(),
            first_line,
        )
    )
    return hashlib.sha256(seed.encode("utf-8", errors="replace")).hexdigest()[:12]


def build_incident_id(timestamp: float, fingerprint: str) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(float(timestamp)))
    short_fp = str(fingerprint or "000000")[:6].upper()
    return f"ERR-{stamp}-{short_fp}"


def _apply_redact(text: str, redact_fn: Callable[[str], str] | None) -> str:
    value = str(text or "")
    fn = redact_fn if callable(redact_fn) else redact_error_text
    return fn(value)


def format_steps_text(
    steps: Sequence[BreadcrumbStep],
    *,
    redact_fn: Callable[[str], str] | None = None,
) -> str:
    """Render chronological breadcrumbs as a numbered list."""

    if not steps:
        return "No recent user steps recorded before this error."
    lines: list[str] = []
    for index, step in enumerate(steps, 1):
        tool_part = f"[{step.tool_key}] " if step.tool_key else ""
        summary = _apply_redact(step.summary, redact_fn).strip()
        target = _apply_redact(step.target, redact_fn).strip()
        line = f"{index}. [{step.time_text}] {tool_part}{summary}"
        if target and target not in summary:
            line += f" ({target})"
        lines.append(line)
    return "\n".join(lines)


def _bounded_tail(text: str, max_chars: int) -> str:
    value = str(text or "").strip()
    if len(value) <= max_chars:
        return value
    return "<earlier lines truncated>\n" + value[-max_chars:]


def format_copyable_error_report(
    incident: ErrorIncident,
    *,
    redact_fn: Callable[[str], str] | None = None,
    include_traceback: bool = True,
    include_steps: bool = True,
) -> str:
    """Format a clean, Discord- and GitHub-ready plain-text error report."""

    red = lambda text: _apply_redact(text, redact_fn)
    lines = [
        f"=== CDMW Error Report ({incident.incident_id}) ===",
        f"CDMW Version: {incident.app_version or 'unknown'}"
        + (f" ({incident.runtime_mode})" if incident.runtime_mode else ""),
    ]
    if incident.os_summary:
        lines.append(f"Platform: {incident.os_summary}")
    lines.append(f"Time: {incident.time_text} | Severity: {incident.severity.upper()} | Kind: {incident.kind}")
    if incident.occurrence_count > 1:
        lines.append(f"Occurrences: {incident.occurrence_count}")
    if incident.error_code:
        lines.append(f"Error Code: {incident.error_code}")
    lines.append(f"Fingerprint: {incident.fingerprint}")
    lines.append(f"Tool: {incident.tool_label or incident.tool_key or 'Application'}")
    if incident.operation:
        lines.append(f"Action: {red(incident.operation)}")
    lines.append(f"File Being Edited: {red(incident.affected_file) or 'Not specified'}")
    lines.append(f"Source Location: {red(incident.source_location) or 'unknown'}")
    if incident.exception_type:
        lines.append(f"Exception: {incident.exception_type}")
    lines.append("")
    lines.append(f"Summary: {red(incident.title)}")
    lines.append(f"Error Message:\n{_bounded_tail(red(incident.message), MAX_COPYABLE_MESSAGE_CHARS)}")
    if incident.guidance:
        lines.append("")
        lines.append(f"Suggested Next Step:\n{red(incident.guidance)}")
    if include_steps:
        lines.append("")
        lines.append("Steps Taken Before Error:")
        lines.append(format_steps_text(incident.steps, redact_fn=redact_fn))
    if incident.detail and incident.detail.strip() != incident.message.strip():
        lines.append("")
        lines.append("Details:")
        lines.append(_bounded_tail(red(incident.detail), MAX_COPYABLE_DETAIL_CHARS))
    if include_traceback and incident.traceback_text:
        lines.append("")
        lines.append("Traceback:")
        lines.append(_bounded_tail(red(incident.traceback_text), MAX_COPYABLE_TRACEBACK_CHARS))
    return "\n".join(lines).strip()


def problem_report_prefill(
    incident: ErrorIncident,
    *,
    redact_fn: Callable[[str], str] | None = None,
) -> dict[str, str]:
    """Build valid pre-fill field values for ProblemReportDialog from an incident."""

    red = lambda text: _apply_redact(text, redact_fn)
    tool_key = incident.tool_key or "application"
    raw_summary = red(incident.title or incident.message or "CDMW error occurred").splitlines()[0].strip()
    if incident.error_code and incident.error_code not in raw_summary:
        raw_summary = f"[{incident.error_code}] {raw_summary}"
    if len(raw_summary) < 10:
        raw_summary = f"CDMW error: {raw_summary}".strip()
    if len(raw_summary) > 120:
        raw_summary = raw_summary[:117].rstrip() + "..."

    affected = red(incident.affected_file).strip()
    if len(affected) < 4:
        affected = ""

    steps_lines: list[str] = []
    if incident.steps:
        steps_lines.append(format_steps_text(incident.steps[-12:], redact_fn=redact_fn))
    else:
        steps_lines.append(f"1. Open {incident.tool_label or tool_key}.")
        if incident.operation:
            steps_lines.append(f"2. Run: {red(incident.operation)}")
        else:
            steps_lines.append("2. Perform the action that triggered the error.")
        steps_lines.append("3. Observe the error popup.")
    steps_text = "\n".join(steps_lines)
    if len(steps_text.strip()) < 20:
        steps_text += "\n(See attached diagnostics for context.)"

    actual_parts = [
        f"Incident: {incident.incident_id} | CDMW {incident.app_version or 'unknown'}",
        f"Source: {red(incident.source_location) or 'unknown'}",
    ]
    if incident.error_code:
        actual_parts.append(f"Error code: {incident.error_code}")
    if incident.exception_type:
        actual_parts.append(f"Exception: {incident.exception_type}")
    actual_parts.append(f"Error: {red(incident.message)}")
    if incident.traceback_text:
        actual_parts.append("Traceback tail:\n" + _bounded_tail(red(incident.traceback_text), 1200))
    actual_text = "\n".join(actual_parts)
    if len(actual_text) > 2900:
        actual_text = actual_text[:2897] + "..."

    return {
        "tool_key": tool_key,
        "problem_type": "CDMW error / crash",
        "summary": raw_summary,
        "input_item": affected,
        "steps": steps_text[:5900],
        "actual": actual_text,
    }


def incident_to_dict(
    incident: ErrorIncident,
    *,
    redact_fn: Callable[[str], str] | None = None,
) -> dict[str, object]:
    red = lambda text: _apply_redact(text, redact_fn)
    return {
        "incident_id": incident.incident_id,
        "fingerprint": incident.fingerprint,
        "timestamp": incident.timestamp,
        "time": incident.time_text,
        "severity": incident.severity,
        "kind": incident.kind,
        "title": red(incident.title),
        "message": red(incident.message),
        "error_code": incident.error_code,
        "guidance": red(incident.guidance),
        "tool_key": incident.tool_key,
        "tool_label": incident.tool_label,
        "operation": red(incident.operation),
        "affected_file": red(incident.affected_file),
        "source_location": red(incident.source_location),
        "exception_type": incident.exception_type,
        "detail": red(incident.detail),
        "traceback": red(incident.traceback_text),
        "app_version": incident.app_version,
        "os_summary": incident.os_summary,
        "runtime_mode": incident.runtime_mode,
        "crash_report_path": red(incident.crash_report_path),
        "occurrence_count": incident.occurrence_count,
        "last_seen_at": incident.last_seen_at,
        "steps": [
            {
                "timestamp": step.timestamp,
                "time": step.time_text,
                "category": step.category,
                "tool_key": step.tool_key,
                "summary": red(step.summary),
                "target": red(step.target),
                "detail": red(step.detail),
            }
            for step in incident.steps
        ],
    }


_SEVERITY_RANK: dict[str, int] = {"info": 0, "warning": 1, "error": 2, "critical": 3}
_KIND_RANK: dict[str, int] = {
    "status": 0,
    "activity_error": 1,
    "logged_error": 1,
    "ui_error": 2,
    "dialog_error": 3,
    "archive_error": 4,
    "worker_error": 4,
    "worker": 4,
    "command_error": 4,
    "native_crash": 5,
    "qt_error": 5,
    "exception": 5,
    "previous_session_unclean_exit": 5,
    "crash_report": 5,
}
_GENERIC_TITLES = frozenset({"error", "operation failed", "application error", "tool error", "command failed"})


def _is_generic_title(title: str) -> bool:
    cleaned = str(title or "").strip().casefold()
    return not cleaned or cleaned in _GENERIC_TITLES or cleaned.startswith("error in ")


def merge_duplicate_incident(existing: ErrorIncident, incoming: ErrorIncident) -> ErrorIncident:
    """Update occurrence count and promote richer metadata/severity on duplicate errors."""

    sev = (
        incoming.severity
        if _SEVERITY_RANK.get(incoming.severity.lower(), 0) > _SEVERITY_RANK.get(existing.severity.lower(), 0)
        else existing.severity
    )
    kind = (
        incoming.kind
        if _KIND_RANK.get(incoming.kind, 2) > _KIND_RANK.get(existing.kind, 2)
        else existing.kind
    )
    title = (
        incoming.title
        if _is_generic_title(existing.title) and not _is_generic_title(incoming.title)
        else existing.title
    )
    src = (
        incoming.source_location
        if (not existing.source_location or existing.source_location == "unknown")
        and incoming.source_location
        and incoming.source_location != "unknown"
        else existing.source_location
    )
    tool_key = existing.tool_key or incoming.tool_key
    tool_label = (
        incoming.tool_label
        if (not existing.tool_label or existing.tool_label == "Application") and incoming.tool_label
        else existing.tool_label
    )
    return replace(
        existing,
        severity=sev,
        kind=kind,
        title=title,
        occurrence_count=existing.occurrence_count + 1,
        last_seen_at=incoming.timestamp,
        traceback_text=existing.traceback_text or incoming.traceback_text,
        detail=existing.detail if len(existing.detail) >= len(incoming.detail) else incoming.detail,
        affected_file=existing.affected_file or incoming.affected_file,
        operation=existing.operation or incoming.operation,
        source_location=src,
        exception_type=existing.exception_type or incoming.exception_type,
        tool_key=tool_key,
        tool_label=tool_label,
        crash_report_path=existing.crash_report_path or incoming.crash_report_path,
        error_code=existing.error_code or incoming.error_code,
        guidance=existing.guidance or incoming.guidance,
    )


__all__ = [
    "BreadcrumbStep",
    "DEDUP_WINDOW_SECONDS",
    "ErrorIncident",
    "KNOWN_ARCHIVE_ERROR_CODES",
    "MAX_BREADCRUMB_STEPS",
    "MAX_INCIDENTS_RETAINED",
    "build_incident_id",
    "compute_incident_fingerprint",
    "extract_error_code",
    "format_copyable_error_report",
    "format_steps_text",
    "format_timestamp",
    "incident_to_dict",
    "is_error_like_message",
    "merge_duplicate_incident",
    "problem_report_prefill",
    "redact_error_text",
    "resolve_error_guidance",
    "should_auto_popup_status_error",
]
