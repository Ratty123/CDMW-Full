"""Shared native helper progress heartbeats, inactivity budgets, and stall formatting."""

from __future__ import annotations

import contextlib
import json
import threading
from dataclasses import dataclass
from typing import Callable, Iterator, Optional

from cdmw.core.filesystem import StorageLocationInfo

HELPER_INACTIVITY_TIMEOUT_SECONDS = 45.0
HELPER_MAX_TOTAL_TIMEOUT_SECONDS = 600.0
SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS = 2.5

HELPER_STAGE_LABELS: dict[str, str] = {
    "starting": "Starting native helper…",
    "reading_model": "Reading model data…",
    "indexing_archives": "Indexing archive tables…",
    "parsing_model": "Parsing model geometry…",
    "resolving_materials": "Resolving model materials…",
    "decoding_textures": "Decoding model textures…",
    "writing_package": "Writing preview package…",
    "uploading_parts": "Uploading mesh parts…",
    "snapshotting_parts": "Snapshotting mesh parts…",
    "exporting_snapshot": "Exporting mesh snapshot…",
    "restoring_parts": "Restoring mesh parts…",
    "opening_session": "Opening native mesh session…",
    "exporting_session": "Exporting native mesh session…",
    "building_output": "Building replacement output…",
}


@dataclass(frozen=True, slots=True)
class HelperProgressEvent:
    """Normalized progress heartbeat emitted by a native helper or wrapper loop."""

    stage: str
    done: int = 0
    total: int = 0
    detail: str = ""
    elapsed_seconds: float = 0.0
    helper: str = ""


_progress_tls = threading.local()


def current_helper_progress_callback() -> Optional[Callable[[HelperProgressEvent], None]]:
    stack = getattr(_progress_tls, "callbacks", None)
    return stack[-1] if stack else None


@contextlib.contextmanager
def bind_helper_progress_callback(
    callback: Optional[Callable[[HelperProgressEvent], None]],
) -> Iterator[None]:
    """Bind a thread-local progress callback for nested native helper calls."""

    if callback is None:
        yield
        return
    stack = getattr(_progress_tls, "callbacks", None)
    if stack is None:
        stack = []
        _progress_tls.callbacks = stack
    stack.append(callback)
    try:
        yield
    finally:
        stack.pop()


def emit_helper_progress(event: HelperProgressEvent) -> None:
    callback = current_helper_progress_callback()
    if callback is not None:
        callback(event)


def parse_helper_progress_line(line: str, *, helper: str = "") -> Optional[HelperProgressEvent]:
    """Parse one ``{"event":"progress", ...}`` stdout JSON line, or return ``None``."""

    text = str(line or "").strip()
    if not text or not text.startswith("{"):
        return None
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    if str(payload.get("event") or "").strip().lower() != "progress":
        return None
    stage = str(payload.get("stage") or "").strip().lower()
    if not stage:
        return None
    try:
        done = max(0, int(payload.get("done") or 0))
    except (TypeError, ValueError):
        done = 0
    try:
        total = max(0, int(payload.get("total") or 0))
    except (TypeError, ValueError):
        total = 0
    detail = str(payload.get("detail") or "").strip()
    return HelperProgressEvent(
        stage=stage,
        done=done,
        total=total,
        detail=detail,
        helper=str(helper or ""),
    )


def helper_stage_label(stage: str) -> str:
    normalized = str(stage or "").strip().lower()
    if normalized in HELPER_STAGE_LABELS:
        return HELPER_STAGE_LABELS[normalized]
    if not normalized:
        return "Working…"
    return normalized.replace("_", " ").capitalize() + "…"


def _detected_reasons(
    *,
    stage: str = "",
    storage_info: Optional[StorageLocationInfo] = None,
    workload_hint: str = "",
    detail: str = "",
) -> list[str]:
    reasons: list[str] = []
    if storage_info is not None and storage_info.reason_label:
        reasons.append(storage_info.reason_label)
    if workload_hint:
        reasons.append(str(workload_hint).strip())
    elif str(stage or "").strip().lower() == "indexing_archives":
        reasons.append("cold archive scan")
    if detail:
        reasons.append(str(detail).strip())
    seen: set[str] = set()
    ordered: list[str] = []
    for item in reasons:
        key = item.casefold()
        if item and key not in seen:
            seen.add(key)
            ordered.append(item)
    return ordered


def format_helper_progress_message(
    event: Optional[HelperProgressEvent],
    *,
    storage_info: Optional[StorageLocationInfo] = None,
    workload_hint: str = "",
    elapsed_seconds: float = 0.0,
    slow_threshold_seconds: float = SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS,
) -> str:
    """Format a live status line with counts and, once slow, elapsed time + detected reasons."""

    stage = event.stage if event is not None else ""
    label = helper_stage_label(stage)
    if event is not None and event.total > 0:
        done = min(max(0, int(event.done)), int(event.total))
        base = f"{label} ({done:,}/{event.total:,})"
    else:
        base = label
    elapsed = max(0.0, float(elapsed_seconds))
    if elapsed < float(slow_threshold_seconds):
        return base
    reasons = _detected_reasons(
        stage=stage,
        storage_info=storage_info,
        workload_hint=workload_hint,
        detail=event.detail if event is not None else "",
    )
    elapsed_text = f"{elapsed:.0f}"
    if reasons:
        return f"{base} · {elapsed_text}s · {', '.join(reasons)}"
    return f"{base} · {elapsed_text}s"


def format_helper_stall_message(
    *,
    stage: str = "",
    stall_kind: str = "inactivity",
    elapsed_seconds: float = 0.0,
    storage_info: Optional[StorageLocationInfo] = None,
    workload_hint: str = "",
) -> str:
    """Format an inline recoverable stall warning naming the stage, time, and likely cause."""

    stage_label = helper_stage_label(stage)
    elapsed_text = f"{max(0.0, float(elapsed_seconds)):.0f}"
    reasons = _detected_reasons(
        stage=stage,
        storage_info=storage_info,
        workload_hint=workload_hint,
    )
    is_max_total = str(stall_kind or "").strip().lower() == "max_total"
    if reasons:
        reason_text = ", ".join(reasons)
        if is_max_total:
            return (
                f"Operation exceeded its time limit after {elapsed_text}s ({stage_label}). "
                f"Likely slowed by {reason_text}. Click Retry to continue."
            )
        return (
            f"No progress after {elapsed_text}s ({stage_label}). "
            f"Likely slowed by {reason_text}. Click Retry to continue."
        )
    if is_max_total:
        return (
            f"Operation exceeded its time limit after {elapsed_text}s ({stage_label}). "
            "Check whether storage or antivirus scanning delayed the helper, then click Retry."
        )
    return (
        f"No progress after {elapsed_text}s ({stage_label}). "
        "Check whether storage or antivirus scanning delayed the helper, then click Retry."
    )


__all__ = [
    "HELPER_INACTIVITY_TIMEOUT_SECONDS",
    "HELPER_MAX_TOTAL_TIMEOUT_SECONDS",
    "HELPER_STAGE_LABELS",
    "HelperProgressEvent",
    "SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS",
    "bind_helper_progress_callback",
    "current_helper_progress_callback",
    "emit_helper_progress",
    "format_helper_progress_message",
    "format_helper_stall_message",
    "helper_stage_label",
    "parse_helper_progress_line",
]
