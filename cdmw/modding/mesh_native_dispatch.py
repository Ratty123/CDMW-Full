from __future__ import annotations

from array import array
import ctypes
import dataclasses
from importlib import import_module
import json
import logging
import math
import os
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence
from uuid import uuid4

from cdmw.core.common import ProcessTimeoutExpired
from cdmw.core.helper_progress import (
    HelperProgressEvent,
    emit_helper_progress,
    parse_helper_progress_line,
)
from cdmw.core.streaming_json import read_json, write_json
from cdmw.modding.mesh_deformer import MeshFaceDeleteResult, MeshPartSplitResult
from cdmw.modding.mesh_native_attr_tokens import restore_native_report, tokenize_native_payload
from cdmw.modding.mesh_native_core_constants import (
    Face,
    NATIVE_MESH_CORE_BACKEND_ID,
    NATIVE_MESH_CORE_BINARY_NAME,
    NATIVE_MESH_HISTORY_VERTEX_DELTA_ATTR,
    Vec2,
    Vec3,
    _NATIVE_MATERIAL_REPORT_ATTRS,
    _NATIVE_MESH_EDITOR_NORMAL_OPERATIONS,
    _NATIVE_MESH_SESSION_TOKEN_ATTR,
    _NATIVE_PREVIEW_MATERIAL_OVERRIDE_KEYS,
    _TRANSIENT_NATIVE_SUBMESH_ATTRS,
)
from cdmw.modding.mesh_parser import ParsedMesh, SubMesh
from cdmw.models import RunCancelled


def _proxy(name: str):
    def call(*args, **kwargs):
        return getattr(import_module("cdmw.modding.mesh_native_core"), name)(*args, **kwargs)

    return call

_forget_native_mesh_copies_in_payload = _proxy("_forget_native_mesh_copies_in_payload")
_get_native_mesh_core_service = _proxy("_get_native_mesh_core_service")
_native_mesh_core_service_enabled = _proxy("_native_mesh_core_service_enabled")
run_process_with_cancellation = _proxy("run_process_with_cancellation")
shutdown_native_mesh_core_service = _proxy("shutdown_native_mesh_core_service")


def _native_job_kwargs(
    *,
    stop_event: threading.Event | None,
    timeout_seconds: float,
    inactivity_timeout_seconds: float | None = None,
    max_total_timeout_seconds: float | None = None,
) -> dict[str, object]:
    kwargs: dict[str, object] = {"timeout_seconds": timeout_seconds}
    if stop_event is not None:
        kwargs["stop_event"] = stop_event
    if inactivity_timeout_seconds is not None:
        kwargs["inactivity_timeout_seconds"] = inactivity_timeout_seconds
    if max_total_timeout_seconds is not None:
        kwargs["max_total_timeout_seconds"] = max_total_timeout_seconds
    return kwargs

def _run_native_mesh_core_service_job(
    binary: Path,
    command: str,
    payload: Mapping[str, object],
    *,
    stop_event: threading.Event | None = None,
    timeout_seconds: float,
    inactivity_timeout_seconds: float | None = None,
    max_total_timeout_seconds: float | None = None,
    on_progress=None,
) -> dict[str, object] | None:
    session_command = str(command or "").strip().lower() == "mesh-editor-session-json"
    # A Part's material presentation travels as a token (mesh_native_attr_tokens).
    payload = tokenize_native_payload(payload)
    # Uploads scale with every affected vertex. Use the resident service's
    # existing file-job route; its pipe carries only paths and acknowledgements.
    if session_command and payload.get("command") != "morph_upload":
        return _run_native_mesh_core_service_inline_job(
            binary,
            command,
            payload,
            stop_event=stop_event,
            timeout_seconds=timeout_seconds,
            inactivity_timeout_seconds=inactivity_timeout_seconds,
            max_total_timeout_seconds=max_total_timeout_seconds,
            on_progress=on_progress,
        )
    def note_failure(reason: str, *, exc_info: bool = False, warning_only: bool = False) -> None:
        _note_native_job_failure(command, reason, binary=binary, payload=payload,
                                 timeout_seconds=timeout_seconds, exc_info=exc_info,
                                 warning_only=warning_only)

    if session_command:
        _LAST_NATIVE_JOB_REJECTION[0] = ""
    _clear_last_native_job_stall()
    job_root = Path(tempfile.mkdtemp(prefix="cdmw_mesh_core_service_"))
    job_path = job_root / "job.json"
    report_path = job_root / "report.json"
    try:
        def check_cancelled():
            if stop_event is not None and stop_event.is_set():
                raise RunCancelled()

        with job_path.open("w", encoding="utf-8") as stream:
            write_json(stream, dict(payload), check_cancelled=check_cancelled)
        service_kwargs: dict[str, object] = {"timeout_seconds": max(0.5, float(timeout_seconds))}
        if stop_event is not None:
            service_kwargs["stop_event"] = stop_event
        if session_command and payload.get("session_id"):
            service_kwargs["session_id"] = str(payload.get("session_id"))
        if inactivity_timeout_seconds is not None:
            service_kwargs["inactivity_timeout_seconds"] = inactivity_timeout_seconds
        if max_total_timeout_seconds is not None:
            service_kwargs["max_total_timeout_seconds"] = max_total_timeout_seconds
        if on_progress is not None:
            service_kwargs["on_progress"] = on_progress
        _get_native_mesh_core_service(binary).run_job(
            command,
            job_path,
            report_path,
            **service_kwargs,
        )
        if not report_path.is_file():
            note_failure("resident helper wrote no report")
            return None
        try:
            with report_path.open("r", encoding="utf-8") as stream:
                report = read_json(stream)
        except (OSError, ValueError) as exc:
            note_failure(f"report unreadable: {type(exc).__name__}: {exc}", exc_info=True)
            return None
        if not isinstance(report, dict):
            note_failure(f"report was {type(report).__name__}, not an object")
            return None
        status = str(report.get("status") or "").lower()
        if status != "ok":
            detail = str(report.get("error") or report.get("message") or report.get("reason") or "").strip()
            if session_command and detail:
                _LAST_NATIVE_JOB_REJECTION[0] = detail
            note_failure(f"resident status {status or 'missing'}: {detail or 'no message'}")
            return None
        report = restore_native_report(report)
        _LAST_NATIVE_JOB_ERROR[0] = ""
        return report
    except RunCancelled:
        raise
    except ProcessTimeoutExpired as exc:
        # The service skips this job's reply and closes its session; the other
        # sessions in it stay open (section 8.9).
        _record_last_native_job_stall(exc)
        note_failure(
            f"resident {type(exc).__name__}: {exc}",
            warning_only=bool(getattr(exc, "recoverable_stall", False)),
        )
        return None
    except Exception as exc:
        note_failure(f"resident {type(exc).__name__}: {exc}", exc_info=True)
        shutdown_native_mesh_core_service()
        return None
    finally:
        shutil.rmtree(job_root, ignore_errors=True)

def _run_native_mesh_core_service_inline_job(
    binary: Path,
    command: str,
    payload: Mapping[str, object],
    *,
    stop_event: threading.Event | None = None,
    timeout_seconds: float,
    inactivity_timeout_seconds: float | None = None,
    max_total_timeout_seconds: float | None = None,
    on_progress=None,
) -> dict[str, object] | None:
    _LAST_NATIVE_JOB_REJECTION[0] = ""
    _clear_last_native_job_stall()
    payload = tokenize_native_payload(payload)  # idempotent: a token stays a token
    def note_failure(reason: str, *, exc_info: bool = False, warning_only: bool = False) -> None:
        _note_native_job_failure(command, reason, binary=binary, payload=payload,
                                 timeout_seconds=timeout_seconds, exc_info=exc_info,
                                 warning_only=warning_only)

    try:
        inline_kwargs: dict[str, object] = {
            "timeout_seconds": max(0.5, float(timeout_seconds)),
            "stop_event": stop_event,
        }
        if inactivity_timeout_seconds is not None:
            inline_kwargs["inactivity_timeout_seconds"] = inactivity_timeout_seconds
        if max_total_timeout_seconds is not None:
            inline_kwargs["max_total_timeout_seconds"] = max_total_timeout_seconds
        if on_progress is not None:
            inline_kwargs["on_progress"] = on_progress
        response = _get_native_mesh_core_service(binary).run_inline_job(
            command,
            payload,
            **inline_kwargs,
        )
        report = response.get("inline_report")
        if not isinstance(report, dict):
            # This is the path every live stroke takes, and it was the one layer
            # with no account of itself: a refused stroke reported "native
            # apply returned no report" with nothing behind it, because the
            # instrumentation sat on the other runner.
            note_failure(
                f"inline response carried {type(report).__name__} instead of a report; "
                f"keys={sorted(str(key) for key in response)[:8]}",
            )
            return None
        status = str(report.get("status") or "").lower()
        if status != "ok":
            detail = str(report.get("error") or report.get("message") or report.get("reason") or "").strip()
            # A structured non-ok report is the native core answering "no", not
            # the native core failing: the process replied and its session state
            # is untouched. Record the rejection separately so callers can keep
            # the session alive and show the native reason instead of tearing
            # the session down as lost.
            if detail:
                _LAST_NATIVE_JOB_REJECTION[0] = detail
            if command == "mesh-editor-session-json" and detail == "missing mesh editor session":
                # Not a refusal of this job: the core no longer holds the session.
                import_module("cdmw.modding.mesh_native_core")._forget_native_mesh_core_session(
                    str(payload.get("session_id") or ""))
            note_failure(
                f"inline status {status or 'missing'}" + (f": {detail}" if detail else " with no message"),
            )
            return None
        report = restore_native_report(report)
        _LAST_NATIVE_JOB_ERROR[0] = ""
        return report
    except RunCancelled:
        raise
    except ProcessTimeoutExpired as exc:
        _record_last_native_job_stall(exc)
        note_failure(
            f"inline {type(exc).__name__}: {exc}",
            warning_only=bool(getattr(exc, "recoverable_stall", False)),
        )  # only its own session ends
        return None
    except Exception as exc:
        note_failure(f"inline {type(exc).__name__}: {exc}", exc_info=True)
        shutdown_native_mesh_core_service()
        return None

# Every native mesh job in the application funnels through the runner below, and
# it answers None for five different reasons: the process failed, it wrote no
# report, the report would not parse, the report said something other than ok, or
# something else raised. Around a hundred callers turn that None into a falsy
# result of their own, so by the time it reaches a user the only thing left is
# that "something native failed". The reason is kept here instead. Native jobs
# run one at a time per call, and this is diagnostic only, so a single slot is
# enough; the alternative is threading an error out through a hundred signatures.
_LAST_NATIVE_JOB_ERROR: list[str] = [""]


def last_native_mesh_core_job_error() -> str:
    """Why the most recent native mesh job answered None, if it did."""

    return _LAST_NATIVE_JOB_ERROR[0]


# A rejection is the subset of job failures where the native core itself wrote a
# structured non-ok report: the process is alive and its resident session state
# is exactly as it was, because every session command validates and throws
# before its first mutation. Kept apart from _LAST_NATIVE_JOB_ERROR so callers
# can tell "the native core said no, and why" from "the native core is gone".
_LAST_NATIVE_JOB_REJECTION: list[str] = [""]
_LAST_NATIVE_JOB_STALL: list[dict[str, object]] = [{}]


def _clear_last_native_job_stall() -> None:
    _LAST_NATIVE_JOB_STALL[0] = {}


def _record_last_native_job_stall(exc: ProcessTimeoutExpired) -> None:
    if not bool(getattr(exc, "recoverable_stall", False)):
        _LAST_NATIVE_JOB_STALL[0] = {}
        return
    _LAST_NATIVE_JOB_STALL[0] = {
        "recoverable_stall": True,
        "stalled_stage": str(getattr(exc, "stalled_stage", "") or ""),
        "elapsed_seconds": float(getattr(exc, "elapsed_seconds", 0.0) or 0.0),
        "stall_kind": str(getattr(exc, "stall_kind", "inactivity") or "inactivity"),
    }


def last_native_mesh_core_job_stall() -> dict[str, object]:
    """Structured stall metadata from the latest recoverable timeout, or ``{}``."""

    return dict(_LAST_NATIVE_JOB_STALL[0])


def last_native_mesh_core_job_rejection() -> str:
    """The native core's own reason for refusing the most recent job, if it did."""

    return _LAST_NATIVE_JOB_REJECTION[0]


def _note_native_job_failure(
    command: str, reason: str, *, binary: Path | None = None,
    payload: Mapping[str, object] | None = None, timeout_seconds: float | None = None,
    stderr: str = "", exc_info: bool = False, warning_only: bool = False,
) -> None:
    # A session job's own command (morph_state, apply, open) says which of
    # them failed; the diagnostic context alone does not reach the event log.
    session_command = str((payload or {}).get("command") or "").strip() if command == "mesh-editor-session-json" else ""
    label = f"{command} {session_command}" if session_command and session_command != command else command
    _LAST_NATIVE_JOB_ERROR[0] = f"{label}: {reason}"
    # A later successful cleanup may clear the compatibility slot. Retain the
    # failure in the shared diagnostic log with only request metadata, never
    # geometry, textures, or other input payloads.
    context = {key: value for key, value in (payload or {}).items() if key in {
        "command", "session_id", "backend", "protocol", "version", "revision",
        "expected_revision", "snapshot_id", "snapshot_byte_length", "snapshot_sha256",
        "source_session_id", "topology_digest",
    } and isinstance(value, (str, int, float, bool))}
    context["job_command"] = command
    if binary is not None:
        context.update(binary=str(binary), binary_name=binary.name)
    if timeout_seconds is not None:
        context["timeout_seconds"] = timeout_seconds
    if stderr:
        context["stderr"] = str(stderr)[-4000:]
    try:
        logger = logging.getLogger(__name__)
        if warning_only:
            logger.warning(
                "Native helper stalled: %s",
                _LAST_NATIVE_JOB_ERROR[0],
                extra={"diagnostic_context": context},
            )
        else:
            logger.error(
                "Native helper failed: %s",
                _LAST_NATIVE_JOB_ERROR[0],
                extra={"diagnostic_context": context},
                exc_info=exc_info,
            )
    except Exception:
        pass


def _run_native_mesh_core_job(
    binary: Path,
    command: str,
    payload: Mapping[str, object],
    *,
    stop_event: threading.Event | None = None,
    timeout_seconds: float,
    inactivity_timeout_seconds: float | None = None,
    max_total_timeout_seconds: float | None = None,
    on_progress=None,
) -> dict[str, object] | None:
    def note_failure(
        reason: str,
        *,
        stderr: str = "",
        exc_info: bool = False,
        warning_only: bool = False,
    ) -> None:
        _note_native_job_failure(
            command,
            reason,
            binary=binary,
            payload=payload,
            timeout_seconds=timeout_seconds,
            stderr=stderr,
            exc_info=exc_info,
            warning_only=warning_only,
        )

    _clear_last_native_job_stall()
    requested = payload
    answered = False
    payload = tokenize_native_payload(payload)
    job_root = Path(tempfile.mkdtemp(prefix="cdmw_mesh_core_"))
    job_path = job_root / "job.json"
    report_path = job_root / "report.json"
    started = time.monotonic()

    def handle_stdout_progress_line(line: str) -> None:
        event = parse_helper_progress_line(line, helper=binary.name)
        if event is None:
            return
        elapsed_event = HelperProgressEvent(
            stage=event.stage,
            done=event.done,
            total=event.total,
            detail=event.detail,
            elapsed_seconds=max(0.0, time.monotonic() - started),
            helper=event.helper,
        )
        if on_progress is not None:
            on_progress(elapsed_event)
        emit_helper_progress(elapsed_event)

    try:
        job_path.write_text(
            json.dumps(dict(payload), separators=(",", ":"), allow_nan=False, ensure_ascii=False),
            encoding="utf-8",
        )
        returncode = 0
        _stderr = ""
        use_service = _native_mesh_core_service_enabled(stop_event=stop_event)
        one_shot_kwargs: dict[str, object] = {
            "stop_event": stop_event,
            "timeout_seconds": max(0.5, float(timeout_seconds)),
        }
        if inactivity_timeout_seconds is not None:
            one_shot_kwargs["inactivity_timeout_seconds"] = inactivity_timeout_seconds
            one_shot_kwargs["recoverable_stall"] = True
        if max_total_timeout_seconds is not None:
            one_shot_kwargs["max_total_timeout_seconds"] = max_total_timeout_seconds
        if inactivity_timeout_seconds is not None or on_progress is not None:
            one_shot_kwargs["on_stdout_line"] = handle_stdout_progress_line
        if use_service:
            try:
                service_kwargs: dict[str, object] = {"timeout_seconds": max(0.5, float(timeout_seconds))}
                if stop_event is not None:
                    service_kwargs["stop_event"] = stop_event
                if inactivity_timeout_seconds is not None:
                    service_kwargs["inactivity_timeout_seconds"] = inactivity_timeout_seconds
                if max_total_timeout_seconds is not None:
                    service_kwargs["max_total_timeout_seconds"] = max_total_timeout_seconds
                if on_progress is not None:
                    service_kwargs["on_progress"] = on_progress
                _get_native_mesh_core_service(binary).run_job(
                    command,
                    job_path,
                    report_path,
                    **service_kwargs,
                )
            except ProcessTimeoutExpired:
                raise
            except RunCancelled:
                raise
            except Exception:
                shutdown_native_mesh_core_service()
                returncode, _stdout, _stderr = run_process_with_cancellation(
                    [str(binary), command, str(job_path), str(report_path)],
                    **one_shot_kwargs,
                )
        else:
            returncode, _stdout, _stderr = run_process_with_cancellation(
                [str(binary), command, str(job_path), str(report_path)],
                **one_shot_kwargs,
            )
        if returncode != 0:
            note_failure(f"native process exited {returncode}", stderr=_stderr)
            return None
        if not report_path.is_file():
            note_failure("native process wrote no report", stderr=_stderr)
            return None
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            note_failure(f"report unreadable: {type(exc).__name__}: {exc}", exc_info=True)
            return None
        if not isinstance(report, dict):
            note_failure(f"report was {type(report).__name__}, not an object")
            return None
        status = str(report.get("status") or "").lower()
        if status != "ok":
            # The native side says why it refused, in its own words, and this is
            # the only place that text exists. Discarding it is what left a
            # refused stroke describable only as "something native failed".
            detail = str(report.get("error") or report.get("message") or report.get("reason") or "").strip()
            note_failure(
                f"native status {status or 'missing'}" + (f": {detail}" if detail else " with no message"),
            )
            return None
        report = restore_native_report(report)
        _LAST_NATIVE_JOB_ERROR[0] = ""
        answered = True
        return report
    except RunCancelled:
        raise
    except ProcessTimeoutExpired as exc:
        _record_last_native_job_stall(exc)
        note_failure(
            f"{type(exc).__name__}: {exc}",
            warning_only=bool(getattr(exc, "recoverable_stall", False)),
        )
        return None
    except Exception as exc:
        note_failure(f"{type(exc).__name__}: {exc}", exc_info=True)
        return None
    finally:
        if not answered:
            _forget_native_mesh_copies_in_payload(requested)
        shutil.rmtree(job_root, ignore_errors=True)
