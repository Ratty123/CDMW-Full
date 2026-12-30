"""Read-only, privacy-redacted error report ZIP package builder (off the UI thread)."""

from __future__ import annotations

import json
import os
import platform
import sys
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

from cdmw.domain.cancellation import raise_if_cancelled
from cdmw.domain.error_reporting import (
    BreadcrumbStep,
    ErrorIncident,
    format_copyable_error_report,
    format_steps_text,
    incident_to_dict,
)
from cdmw.services.problem_report_diagnostics import (
    collect_report_build_identity,
    collect_report_logs,
)
from cdmw.services.problem_report_service import ProblemSnapshot, ReportRedactor


@dataclass(frozen=True, slots=True)
class ErrorReportPackageRequest:
    target: Path
    incident: ErrorIncident
    all_incidents: tuple[ErrorIncident, ...]
    steps: tuple[BreadcrumbStep, ...]
    snapshot: ProblemSnapshot
    app_title: str
    app_version: str
    theme: str
    language: str


@dataclass(frozen=True, slots=True)
class ErrorReportPackageResult:
    target: Path
    incident_id: str
    file_count: int
    size_bytes: int


def build_error_report_package(
    request: ErrorReportPackageRequest,
    *,
    stop_event: threading.Event | None = None,
) -> ErrorReportPackageResult:
    """Assemble and atomically publish a self-contained, redacted error report ZIP."""

    raise_if_cancelled(stop_event, "Error report export stopped by user.")
    snapshot = request.snapshot
    redactor = ReportRedactor(snapshot)
    redact_fn = redactor.text

    logs = collect_report_logs(snapshot, stop_event=stop_event)
    raise_if_cancelled(stop_event, "Error report export stopped by user.")
    build_identity = collect_report_build_identity(stop_event=stop_event)
    raise_if_cancelled(stop_event, "Error report export stopped by user.")

    try:
        context = json.loads(snapshot.context_json or "{}")
    except (TypeError, ValueError):
        context = {}

    readme_text = "\n".join(
        [
            format_copyable_error_report(request.incident, redact_fn=redact_fn),
            "",
            "=== Included Package Files ===",
            "- README_ERROR_REPORT.txt   Human-readable incident summary & steps",
            "- error_incident.json       Structured selected incident & session history",
            "- steps_taken.txt           Chronological user/app actions before the error",
            "- environment.json          App version, build identity, OS, and active context",
            "- logs/                     Redacted recent logs, breadcrumbs, and native tails",
            "- crash_reports/            Recent crash report excerpts (if any)",
        ]
    )

    incident_payload = {
        "schema_version": 1,
        "selected_incident": incident_to_dict(request.incident, redact_fn=redact_fn),
        "session_incidents": [
            incident_to_dict(item, redact_fn=redact_fn) for item in request.all_incidents
        ],
    }
    steps_text = format_steps_text(request.steps, redact_fn=redact_fn)
    environment_payload = redactor.value(
        {
            "app_title": request.app_title,
            "app_version": request.app_version,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "platform": platform.platform(),
            "python_version": sys.version,
            "packaged": bool(getattr(sys, "frozen", False)),
            "theme": request.theme,
            "language": request.language,
            "context": context,
            "build_identity": build_identity,
        }
    )

    entries: list[tuple[str, str]] = [
        ("README_ERROR_REPORT.txt", readme_text),
        ("error_incident.json", json.dumps(redactor.value(incident_payload), ensure_ascii=False, indent=2)),
        ("steps_taken.txt", steps_text),
        ("environment.json", json.dumps(environment_payload, ensure_ascii=False, indent=2)),
    ]

    redacted_logs = redactor.value(logs)
    if isinstance(redacted_logs, dict):
        if redacted_logs.get("live"):
            entries.append(("logs/live_log.txt", str(redacted_logs["live"])))
        if redacted_logs.get("archive"):
            entries.append(("logs/archive_scan_log.txt", str(redacted_logs["archive"])))
        if redacted_logs.get("runtime_events"):
            lines = "\n".join(json.dumps(row, ensure_ascii=False) for row in redacted_logs["runtime_events"])
            entries.append(("logs/runtime_events.jsonl", lines))
        if redacted_logs.get("mesh_events"):
            lines = "\n".join(json.dumps(row, ensure_ascii=False) for row in redacted_logs["mesh_events"])
            entries.append(("logs/mesh_protocol.jsonl", lines))
        if redacted_logs.get("native_events"):
            lines = "\n".join(json.dumps(row, ensure_ascii=False) for row in redacted_logs["native_events"])
            entries.append(("logs/native_events.jsonl", lines))
        if redacted_logs.get("native_fault"):
            entries.append(("logs/native_fault.log", str(redacted_logs["native_fault"])))
        if redacted_logs.get("breadcrumbs"):
            entries.append(
                ("logs/breadcrumbs.json", json.dumps(redacted_logs["breadcrumbs"], ensure_ascii=False, indent=2))
            )
        tool_logs = redacted_logs.get("tool_logs")
        if isinstance(tool_logs, dict):
            for key, content in tool_logs.items():
                if content:
                    safe_key = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(key))
                    entries.append((f"logs/tool_logs/{safe_key}.txt", str(content)))
        for report_key in ("crash_reports", "native_crash_reports"):
            crash_reports = redacted_logs.get(report_key)
            if isinstance(crash_reports, list):
                for report in crash_reports:
                    if isinstance(report, dict) and report.get("file") and report.get("excerpt"):
                        name = Path(str(report["file"])).name
                        entries.append((f"crash_reports/{name}", str(report["excerpt"])))

    if request.incident.crash_report_path:
        crash_src = Path(request.incident.crash_report_path)
        existing_crash_names = {Path(name).name for name, _ in entries if name.startswith("crash_reports/")}
        if crash_src.is_file() and crash_src.name not in existing_crash_names:
            try:
                raw_crash = crash_src.read_text(encoding="utf-8", errors="replace")[:65_536]
                entries.append((f"crash_reports/{crash_src.name}", redact_fn(raw_crash)))
            except OSError:
                pass

    deduped_entries: list[tuple[str, str]] = []
    seen_names: set[str] = set()
    for raw_name, content in entries:
        posix_parts = [
            "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in part) or "item"
            for part in raw_name.split("/")
        ]
        candidate = "/".join(posix_parts)
        if candidate in seen_names:
            stem, dot, ext = candidate.rpartition(".")
            base = stem if dot else candidate
            suffix = f".{ext}" if dot else ""
            counter = 2
            while f"{base}-{counter}{suffix}" in seen_names:
                counter += 1
            candidate = f"{base}-{counter}{suffix}"
        seen_names.add(candidate)
        deduped_entries.append((candidate, content))

    target = Path(request.target)
    target.parent.mkdir(parents=True, exist_ok=True)
    safe_stem = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in target.stem)[:36] or "report"
    staged_path = target.with_name(f".{safe_stem}.{uuid.uuid4().hex[:12]}.cdmw-tmp")
    try:
        with zipfile.ZipFile(staged_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for archive_name, content in deduped_entries:
                raise_if_cancelled(stop_event, "Error report export stopped by user.")
                archive.writestr(archive_name, content)
        raise_if_cancelled(stop_event, "Error report export stopped by user.")
        os.replace(staged_path, target)
    finally:
        staged_path.unlink(missing_ok=True)

    size_bytes = target.stat().st_size if target.exists() else 0
    return ErrorReportPackageResult(
        target=target,
        incident_id=request.incident.incident_id,
        file_count=len(deduped_entries),
        size_bytes=size_bytes,
    )


__all__ = [
    "ErrorReportPackageRequest",
    "ErrorReportPackageResult",
    "build_error_report_package",
]
