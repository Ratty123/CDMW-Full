"""Resident, nonblocking QProcess client for the full-CDMW archive worker."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
import json
import logging
from pathlib import Path
import time
from typing import Callable, Mapping, Sequence
from uuid import uuid4

from PySide6.QtCore import QObject, QProcess, QTimer, Signal
from shiboken6 import isValid

from cdmw.domain.archives.catalogue import ArchiveSessionHandle
from cdmw.domain.archives.catalogue_operations import (
    ARCHIVE_BACKEND_INDEX_VERSION,
    ARCHIVE_BACKEND_MAXIMUM_MESSAGE_BYTES,
    ARCHIVE_BACKEND_PROTOCOL_VERSION,
    ArchiveBackendEnvelope,
    ArchiveBackendError,
    ArchiveBackendOperation,
    ArchiveBackendStatus,
    CancelRequest,
    PingRequest,
    PingResult,
)
from cdmw.domain.archives.catalogue_wire import ArchiveContractError, to_wire
from cdmw.services.process_control_service import force_stop_windows_process_tree
from cdmw.ui.shell.archive_backend_resources import resolve_archive_backend_worker


ARCHIVE_BACKEND_STDERR_LIMIT = 64 * 1024

# Windows exit codes a crashed worker reports most often. The code alone tells a
# user report apart: a CPU, a missing file, security software or a real bug.
_WINDOWS_EXIT_CODE_NAMES = {
    0xC0000005: "access violation",
    0xC000001D: "illegal instruction; the CPU lacks an instruction the worker uses",
    0xC00000FD: "stack overflow",
    0xC0000135: "a DLL was not found; antivirus may have removed a worker file",
    0xC0000139: "a DLL entry point was not found",
    0xC0000142: "a DLL failed to initialise; security software often causes this",
    0xC0000409: "the worker stopped itself after a fatal error",
    0xE0434352: "unhandled .NET exception",
}


def describe_worker_exit(exit_code: object, exit_status: object) -> str:
    """Name the worker's exit so a crash report carries its cause."""
    try:
        code = int(exit_code) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return f"Archive worker exit: code {exit_code!r}, status {exit_status}"
    status = getattr(exit_status, "name", None) or str(exit_status)
    text = f"Archive worker exit: code 0x{code:08X} ({code}), status {status}"
    meaning = _WINDOWS_EXIT_CODE_NAMES.get(code)
    return f"{text}: {meaning}" if meaning else text
ARCHIVE_BACKEND_START_TIMEOUT_MS = 10_000
ARCHIVE_BACKEND_SHUTDOWN_GRACE_MS = 1_000
ARCHIVE_BACKEND_TERMINATE_GRACE_MS = 1_000
_STDOUT_TURN_SECONDS = 0.004
_STDOUT_TURN_MESSAGES = 16


class ArchiveBackendClientState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    HANDSHAKING = "handshaking"
    READY = "ready"
    STOPPING = "stopping"
    FAILED = "failed"


@dataclass(slots=True)
class _PendingRequest:
    envelope: ArchiveBackendEnvelope
    expected_session_id: str | None
    expected_fingerprint: str | None
    sent: bool = False


class ArchiveBackendClient(QObject):
    """Own one worker process and correlate bounded protocol messages."""

    state_changed = Signal(str)
    worker_ready = Signal()
    worker_crashed = Signal(str)
    diagnostics_changed = Signal(str)
    request_started = Signal(str)
    request_progress = Signal(str, object)
    request_batch = Signal(str, object)
    request_succeeded = Signal(str, object)
    request_failed = Signal(str, object)
    request_cancelled = Signal(str)
    response_rejected = Signal(str, str)

    def __init__(
        self,
        *,
        cache_root: Path | str,
        worker_executable: Path | str | None = None,
        worker_program: Path | str | None = None,
        worker_arguments: Sequence[str] = (),
        client_version: str = "cdmw-python-v2",
        process_factory: Callable[[QObject], QProcess] = QProcess,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        if worker_executable is not None and worker_program is not None:
            raise ValueError("Specify worker_executable or worker_program, not both.")
        # Keep a caller-provided junction/symlink alias intact. Resolving it can
        # expand a short workspace path past Win32's legacy path limit before a
        # prepared archive entry reaches the native preview core.
        self._cache_root = Path(cache_root).expanduser().absolute()
        self._explicit_worker = worker_executable
        self._worker_program = Path(worker_program).expanduser().resolve() if worker_program else None
        self._worker_arguments = tuple(str(argument) for argument in worker_arguments)
        self._client_version = str(client_version or "cdmw-python-v2")
        self._process_factory = process_factory
        self._process: QProcess | None = None
        self._state = ArchiveBackendClientState.STOPPED
        self._stdout_buffer = bytearray()
        self._process_exit: tuple[int, object] | None = None
        self._stderr_tail = bytearray()
        self._pending: dict[str, _PendingRequest] = {}
        self._queued_request_ids: deque[str] = deque()
        self._session_fingerprints: dict[str, str] = {}
        self._control_request_ids: set[str] = set()
        self._minimum_ui_generation = 0
        self._handshake_request_id: str | None = None
        self._shutdown_request_id: str | None = None
        self._expected_stop = False
        self._resident_requested = False
        self._restart_requested = False
        self._process_generation = 0
        self._capabilities: tuple[str, ...] = ()
        self.backend_identity = "cdmw-full-archive-worker (standalone)"

        self._stdout_timer = QTimer(self)
        self._stdout_timer.setSingleShot(True)
        self._stdout_timer.timeout.connect(self._continue_stdout)
        self._start_timer = QTimer(self)
        self._start_timer.setSingleShot(True)
        self._start_timer.timeout.connect(self._handle_start_timeout)
        self._shutdown_timer = QTimer(self)
        self._shutdown_timer.setSingleShot(True)
        self._shutdown_timer.timeout.connect(self._terminate_after_shutdown_grace)
        self._kill_timer = QTimer(self)
        self._kill_timer.setSingleShot(True)
        self._kill_timer.timeout.connect(self._kill_after_terminate_grace)

    @property
    def state(self) -> ArchiveBackendClientState:
        return self._state

    @property
    def diagnostics_tail(self) -> str:
        return bytes(self._stderr_tail).decode("utf-8", "replace")

    @property
    def is_ready(self) -> bool:
        return self._state is ArchiveBackendClientState.READY

    @property
    def capabilities(self) -> tuple[str, ...]:
        return self._capabilities if self.is_ready else ()

    @property
    def process_id(self) -> int:
        process = self._process
        if process is None:
            return 0
        try:
            return int(process.processId())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return 0

    def submit(
        self,
        operation: ArchiveBackendOperation,
        payload: object,
        *,
        ui_generation: int,
        session_id: str | None = None,
        expected_fingerprint: str | None = None,
        request_id: str | None = None,
    ) -> str:
        if self._state is ArchiveBackendClientState.STOPPING:
            raise RuntimeError("Archive backend is shutting down.")
        envelope = ArchiveBackendEnvelope.request(
            operation,
            payload,
            ui_generation=ui_generation,
            session_id=session_id,
            request_id=request_id,
        )
        pending = _PendingRequest(
            envelope=envelope,
            expected_session_id=session_id,
            expected_fingerprint=expected_fingerprint,
        )
        self._pending[envelope.request_id] = pending
        self._queued_request_ids.append(envelope.request_id)
        self._resident_requested = True
        self.ensure_ready()
        if self.is_ready:
            self._flush_queue()
        return envelope.request_id

    def cancel(self, request_id: str, *, ui_generation: int | None = None) -> bool:
        pending = self._pending.get(str(request_id))
        if pending is None:
            return False
        if not pending.sent:
            self._remove_queued_request(request_id)
            self._pending.pop(request_id, None)
            self.request_cancelled.emit(request_id)
            return True
        if not self.is_ready:
            return False
        generation = pending.envelope.ui_generation if ui_generation is None else int(ui_generation)
        self._send_cancel(request_id, generation)
        return True

    def invalidate_before(self, ui_generation: int) -> None:
        self._minimum_ui_generation = max(self._minimum_ui_generation, int(ui_generation))
        stale_ids = [
            request_id
            for request_id, pending in self._pending.items()
            if pending.envelope.ui_generation < self._minimum_ui_generation
        ]
        for request_id in stale_ids:
            pending = self._pending.pop(request_id)
            self._remove_queued_request(request_id)
            if pending.sent and self.is_ready:
                self._send_cancel(request_id, self._minimum_ui_generation)
            error = ArchiveBackendError(
                "stale_generation",
                "Archive backend response was invalidated by a newer UI generation.",
            )
            self.request_failed.emit(request_id, error)

    def shutdown(self) -> None:
        if self._state in {ArchiveBackendClientState.STOPPED, ArchiveBackendClientState.STOPPING}:
            return
        self._resident_requested = False
        self._restart_requested = False
        self._expected_stop = True
        self._set_state(ArchiveBackendClientState.STOPPING)
        for request_id in tuple(self._pending):
            self._fail_request(
                request_id,
                ArchiveBackendError("client_shutdown", "Archive backend request stopped during application shutdown."),
            )
        if self._process_is_running() and self._handshake_request_id is None:
            self._shutdown_request_id = str(uuid4())
            envelope = ArchiveBackendEnvelope.request(
                ArchiveBackendOperation.SHUTDOWN,
                {},
                request_id=self._shutdown_request_id,
                ui_generation=self._minimum_ui_generation,
            )
            if self._write_envelope(envelope):
                self._shutdown_timer.start(ARCHIVE_BACKEND_SHUTDOWN_GRACE_MS)
                return
        self._terminate_after_shutdown_grace()

    def _ensure_started(self) -> None:
        if self._state in {
            ArchiveBackendClientState.STARTING,
            ArchiveBackendClientState.HANDSHAKING,
            ArchiveBackendClientState.READY,
            ArchiveBackendClientState.STOPPING,
        }:
            return
        try:
            if self._worker_program is not None:
                program = self._worker_program
            else:
                program = resolve_archive_backend_worker(self._explicit_worker)
        except (FileNotFoundError, OSError) as exc:
            self._set_state(ArchiveBackendClientState.FAILED)
            self._fail_all("worker_missing", str(exc))
            return

        process = self._process_factory(self)
        self._process_generation += 1
        generation = self._process_generation
        self._process = process
        self._stdout_timer.stop()
        self._process_exit = None
        self._stdout_buffer.clear()
        self._stderr_tail.clear()
        self._expected_stop = False
        self._handshake_request_id = None
        process.setProcessChannelMode(QProcess.SeparateChannels)
        try:
            process.setWorkingDirectory(str(program.parent))
        except (AttributeError, RuntimeError):
            pass
        process.started.connect(lambda: self._handle_process_started(process, generation))
        process.readyReadStandardOutput.connect(
            lambda: self._drain_stdout(process, generation)
        )
        process.readyReadStandardError.connect(
            lambda: self._drain_stderr(process, generation)
        )
        process.errorOccurred.connect(
            lambda error: self._handle_process_error(process, generation, error)
        )
        process.finished.connect(
            lambda code, status: self._handle_process_finished(process, generation, code, status)
        )
        arguments = [*self._worker_arguments, "--cache-root", str(self._cache_root)]
        self._set_state(ArchiveBackendClientState.STARTING)
        self._start_timer.start(ARCHIVE_BACKEND_START_TIMEOUT_MS)
        process.start(str(program), arguments)

    def _handle_process_started(self, process: QProcess, generation: int) -> None:
        if not self._is_current_process(process, generation) or self._state is ArchiveBackendClientState.STOPPING:
            return
        self._set_state(ArchiveBackendClientState.HANDSHAKING)
        self._start_timer.start(ARCHIVE_BACKEND_START_TIMEOUT_MS)
        self._handshake_request_id = str(uuid4())
        handshake = ArchiveBackendEnvelope.request(
            ArchiveBackendOperation.PING,
            PingRequest(self._client_version),
            request_id=self._handshake_request_id,
            ui_generation=self._minimum_ui_generation,
        )
        if not self._write_envelope(handshake):
            self._protocol_failure("Archive backend handshake could not be written.")

    def _drain_stdout(self, process: QProcess, generation: int) -> None:
        if not self._is_current_process(process, generation):
            return
        try:
            chunk = bytes(process.readAllStandardOutput())
        except (AttributeError, RuntimeError, TypeError):
            return
        self._stdout_buffer.extend(chunk)
        if self._stdout_timer.isActive():
            return
        deadline = time.perf_counter() + _STDOUT_TURN_SECONDS
        messages = 0
        while True:
            if self._state is ArchiveBackendClientState.FAILED:
                self._stdout_buffer.clear()
                break
            newline = self._stdout_buffer.find(b"\n")
            if newline < 0:
                if len(self._stdout_buffer) > ARCHIVE_BACKEND_MAXIMUM_MESSAGE_BYTES:
                    self._unreadable_reply("Archive backend stdout exceeded the 1 MiB message bound.")
                break
            raw_line = bytes(self._stdout_buffer[:newline])
            del self._stdout_buffer[: newline + 1]
            if len(raw_line) > ARCHIVE_BACKEND_MAXIMUM_MESSAGE_BYTES:
                self._unreadable_reply("Archive backend emitted an oversized protocol message.")
                break
            if raw_line.endswith(b"\r"):
                raw_line = raw_line[:-1]
            if raw_line:
                self._handle_protocol_line(raw_line)
            if not self._is_current_process(process, generation):
                return
            messages += 1
            if messages >= _STDOUT_TURN_MESSAGES or time.perf_counter() >= deadline:
                # A signal consumer is synchronous too. Yield between complete
                # messages so input/paint events can run during reply bursts.
                self._stdout_timer.start(1)
                return
        if self._process_exit is not None:
            self._finish_process(process, generation, *self._process_exit)

    def _continue_stdout(self) -> None:
        process = self._process
        if process is not None:
            self._drain_stdout(process, self._process_generation)

    def _drain_stderr(self, process: QProcess, generation: int) -> None:
        if not self._is_current_process(process, generation):
            return
        try:
            chunk = bytes(process.readAllStandardError())
        except (AttributeError, RuntimeError, TypeError):
            return
        if not chunk:
            return
        self._stderr_tail.extend(chunk)
        if len(self._stderr_tail) > ARCHIVE_BACKEND_STDERR_LIMIT:
            del self._stderr_tail[:-ARCHIVE_BACKEND_STDERR_LIMIT]
        self.diagnostics_changed.emit(self.diagnostics_tail)

    def _handle_protocol_line(self, raw_line: bytes) -> None:
        try:
            text = raw_line.decode("utf-8", "strict")
            raw_message = json.loads(text)
            message = ArchiveBackendEnvelope.from_wire(raw_message)
        except (UnicodeDecodeError, json.JSONDecodeError, ArchiveContractError, TypeError, ValueError) as exc:
            self._unreadable_reply(f"Archive backend emitted invalid protocol JSON: {exc}")
            return
        if message.protocol_version != ARCHIVE_BACKEND_PROTOCOL_VERSION:
            self._protocol_failure(
                f"Archive backend protocol {message.protocol_version} is incompatible with {ARCHIVE_BACKEND_PROTOCOL_VERSION}."
            )
            return
        if message.request_id == self._handshake_request_id:
            self._handle_handshake_message(message)
            return
        if message.request_id == self._shutdown_request_id:
            return
        if message.request_id in self._control_request_ids:
            if message.status in {
                ArchiveBackendStatus.RESULT,
                ArchiveBackendStatus.CANCELLED,
                ArchiveBackendStatus.ERROR,
            }:
                self._control_request_ids.discard(message.request_id)
            return
        pending = self._pending.get(message.request_id)
        if pending is None:
            self.response_rejected.emit(message.request_id, "unknown_or_stale_request")
            return
        rejection = self._correlation_rejection(pending, message)
        if rejection:
            self._fail_request(
                message.request_id,
                ArchiveBackendError("stale_response", "Archive backend response correlation failed.", rejection),
            )
            self.response_rejected.emit(message.request_id, rejection)
            return
        if message.status is ArchiveBackendStatus.STARTED:
            self.request_started.emit(message.request_id)
        elif message.status is ArchiveBackendStatus.PROGRESS:
            self.request_progress.emit(message.request_id, message.payload or {})
        elif message.status is ArchiveBackendStatus.BATCH:
            self.request_batch.emit(message.request_id, message.payload or {})
        elif message.status is ArchiveBackendStatus.RESULT:
            self._observe_success(message, pending)
            self._pending.pop(message.request_id, None)
            self.request_succeeded.emit(message.request_id, message.payload or {})
        elif message.status is ArchiveBackendStatus.CANCELLED:
            self._pending.pop(message.request_id, None)
            self.request_cancelled.emit(message.request_id)
        elif message.status is ArchiveBackendStatus.ERROR:
            self._pending.pop(message.request_id, None)
            self.request_failed.emit(
                message.request_id,
                message.error or ArchiveBackendError("worker_failure", "Archive backend request failed."),
            )

    def _handle_handshake_message(self, message: ArchiveBackendEnvelope) -> None:
        if message.status is ArchiveBackendStatus.STARTED:
            return
        if message.status is not ArchiveBackendStatus.RESULT or message.payload is None:
            detail = message.error.message if message.error is not None else "No compatibility result was returned."
            self._protocol_failure(f"Archive backend handshake failed: {detail}")
            return
        try:
            result = PingResult.from_wire(message.payload)
        except ArchiveContractError as exc:
            self._protocol_failure(f"Archive backend handshake was malformed: {exc}")
            return
        if (
            result.protocol_version != ARCHIVE_BACKEND_PROTOCOL_VERSION
            or result.native_abi_version != 1
            or result.index_version != ARCHIVE_BACKEND_INDEX_VERSION
        ):
            self._protocol_failure(
                "Archive backend compatibility mismatch "
                f"(protocol={result.protocol_version}, native={result.native_abi_version}, index={result.index_version})."
            )
            return
        self._handshake_request_id = None
        self._start_timer.stop()
        self._capabilities = result.capabilities
        self.backend_identity = (
            f"cdmw-full-archive-worker {result.worker_version}; protocol {result.protocol_version}; "
            f"index {result.index_version}; native ABI {result.native_abi_version}"
        )
        self._set_state(ArchiveBackendClientState.READY)
        self.worker_ready.emit()
        self._flush_queue()

    def _correlation_rejection(
        self,
        pending: _PendingRequest,
        message: ArchiveBackendEnvelope,
    ) -> str:
        request = pending.envelope
        if message.operation is not request.operation:
            return "operation_mismatch"
        if message.ui_generation != request.ui_generation:
            return "generation_mismatch"
        if message.ui_generation < self._minimum_ui_generation:
            return "stale_generation"
        if pending.expected_session_id is not None and message.session_id != pending.expected_session_id:
            return "session_mismatch"
        if pending.expected_fingerprint is not None:
            current = self._session_fingerprints.get(pending.expected_session_id or "")
            if current != pending.expected_fingerprint:
                return "fingerprint_mismatch"
        return ""

    def _observe_success(self, message: ArchiveBackendEnvelope, pending: _PendingRequest) -> None:
        if pending.envelope.operation not in {
            ArchiveBackendOperation.OPEN_ARCHIVE,
            ArchiveBackendOperation.REFRESH_ARCHIVE,
        } or message.payload is None:
            return
        try:
            session = ArchiveSessionHandle.from_wire(message.payload)
        except ArchiveContractError:
            return
        self._session_fingerprints[session.session_id] = session.fingerprint

    def _flush_queue(self) -> None:
        if not self.is_ready:
            return
        while self._queued_request_ids:
            request_id = self._queued_request_ids.popleft()
            pending = self._pending.get(request_id)
            if pending is None or pending.sent:
                continue
            if pending.envelope.ui_generation < self._minimum_ui_generation:
                self._fail_request(
                    request_id,
                    ArchiveBackendError("stale_generation", "Archive backend request was superseded before dispatch."),
                )
                continue
            if (pending.envelope.operation in {
                    ArchiveBackendOperation.OPEN_ARCHIVE, ArchiveBackendOperation.REFRESH_ARCHIVE,
                    ArchiveBackendOperation.CACHE_HEALTH,
                } and (
                    ((pending.envelope.payload or {}).get("use_default_ignored_folders") is False
                     and "archive_ignored_folders_v2" not in self._capabilities)
                    or ((pending.envelope.payload or {}).get("ignored_folders")
                        and "archive_ignored_folders_v1" not in self._capabilities)
                )):
                self._fail_request(request_id, ArchiveBackendError(
                    "unsupported_ignored_folders",
                    "The archive backend does not support custom ignored folders. Update or rebuild CDMW before scanning with these exclusions.",
                ))
                continue
            if not self._write_envelope(pending.envelope):
                self._fail_request(
                    request_id,
                    ArchiveBackendError("write_failed", "Archive backend request could not be written."),
                )
                self._protocol_failure("Archive backend stdin rejected a complete request.")
                return
            pending.sent = True

    def _write_envelope(self, envelope: ArchiveBackendEnvelope) -> bool:
        process = self._process
        if process is None or not self._process_is_running():
            return False
        try:
            data = (json.dumps(to_wire(envelope), separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        except (TypeError, ValueError):
            return False
        if len(data) - 1 > ARCHIVE_BACKEND_MAXIMUM_MESSAGE_BYTES:
            return False
        try:
            return int(process.write(data)) == len(data)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            return False

    def _send_cancel(self, target_request_id: str, ui_generation: int) -> None:
        cancel = ArchiveBackendEnvelope.request(
            ArchiveBackendOperation.CANCEL,
            CancelRequest(target_request_id),
            ui_generation=ui_generation,
        )
        if self._write_envelope(cancel):
            self._control_request_ids.add(cancel.request_id)

    def _handle_start_timeout(self) -> None:
        if self._state not in {ArchiveBackendClientState.STARTING, ArchiveBackendClientState.HANDSHAKING}:
            return
        self._protocol_failure("Archive backend did not become ready within 10 seconds.", code="startup_timeout")

    def _handle_process_error(
        self,
        process: QProcess,
        generation: int,
        error: object,
    ) -> None:
        if not self._is_current_process(process, generation):
            return
        self._drain_stderr(process, generation)
        detail = process.errorString()
        self._append_diagnostic(f"Archive backend process error: {detail}")
        if self._state is ArchiveBackendClientState.STARTING:
            self._set_state(ArchiveBackendClientState.FAILED)
            self._fail_all("process_start_failed", f"Archive backend process failed to start: {detail}")

    def _handle_process_finished(
        self,
        process: QProcess,
        generation: int,
        exit_code: int,
        exit_status: object,
    ) -> None:
        if not self._is_current_process(process, generation):
            return
        self._drain_stderr(process, generation)
        self._start_timer.stop()
        self._shutdown_timer.stop()
        self._kill_timer.stop()
        # The last result can still be in a deferred stdout batch when the
        # process exits. Deliver it before declaring pending requests failed.
        self._process_exit = (exit_code, exit_status)
        self._drain_stdout(process, generation)

    def _finish_process(
        self, process: QProcess, generation: int, exit_code: int, exit_status: object,
    ) -> None:
        if not self._is_current_process(process, generation):
            return
        self._stdout_timer.stop()
        self._process_exit = None
        self._stdout_buffer.clear()
        self._process = None
        self._handshake_request_id = None
        self._shutdown_request_id = None
        self._control_request_ids.clear()
        self._session_fingerprints.clear()
        try:
            process.deleteLater()
        except RuntimeError:
            pass
        if self._expected_stop or self._state is ArchiveBackendClientState.STOPPING:
            self._expected_stop = False
            self._set_state(ArchiveBackendClientState.STOPPED)
            if self._restart_requested:
                self._restart_requested = False
                self._ensure_started()
            return

        self._append_diagnostic(describe_worker_exit(exit_code, exit_status))
        detail = self.diagnostics_tail.strip()
        try:
            from cdmw.services.error_capture_service import active_error_capture

            active_error_capture().capture_error(
                kind="archive_error",
                title="Archive backend stopped unexpectedly",
                message=describe_worker_exit(exit_code, exit_status),
                error_code="worker_crashed",
                severity="critical",
                tool_key="archive_browser",
                tool_label="Browse Archives",
                detail=detail,
                auto_popup=False,
            )
        except Exception:
            pass
        self._set_state(ArchiveBackendClientState.FAILED)
        self.worker_crashed.emit(detail)
        self._fail_all("worker_crashed", "Archive backend stopped unexpectedly.")
        self._queued_request_ids.clear()
        if self._restart_requested:
            self._restart_requested = False
            self._ensure_started()

    def _unreadable_reply(self, message: str) -> None:
        """End a working backend whose output broke as a crash: its archive sessions are gone with it."""

        crashed = self._state is ArchiveBackendClientState.READY
        self._protocol_failure(message, code="worker_crashed" if crashed else "protocol_failure")

    def _protocol_failure(self, message: str, *, code: str = "protocol_failure") -> None:
        self._stdout_timer.stop()
        self._stdout_buffer.clear()
        self._append_diagnostic(message)
        had_sessions = bool(self._session_fingerprints)
        self._expected_stop = True
        self._set_state(ArchiveBackendClientState.FAILED)
        if had_sessions or code == "worker_crashed":
            # The next worker knows none of the open archives, so their owner has
            # to reopen them exactly as it does after a crash.
            self.worker_crashed.emit(self.diagnostics_tail)
        self._fail_all(code, message)
        process = self._process
        if process is not None and self._process_is_running():
            try:
                process.kill()
            except (AttributeError, RuntimeError):
                pass

    def ensure_ready(self) -> None:
        """Start transport on the catalogue owner's request; never replay work."""
        if self._process_is_running() and self._state is ArchiveBackendClientState.FAILED:
            self._restart_requested = True
            return
        self._ensure_started()

    def abort_unresponsive(self) -> None:
        """Use the existing bounded termination and process-tree kill path."""
        self._append_diagnostic("Archive worker did not acknowledge cancellation within two seconds.")
        try:
            from cdmw.services.error_capture_service import active_error_capture

            active_error_capture().capture_error(
                kind="archive_error",
                title="Archive worker unresponsive",
                message="Unresponsive archive worker is being stopped.",
                error_code="worker_crashed",
                severity="critical",
                tool_key="archive_browser",
                tool_label="Browse Archives",
                detail=self.diagnostics_tail,
                auto_popup=False,
            )
        except Exception:
            pass
        self._expected_stop = True
        self._set_state(ArchiveBackendClientState.FAILED)
        self.worker_crashed.emit(self.diagnostics_tail)
        self._fail_all("worker_crashed", "Unresponsive archive worker is being stopped.")
        self._terminate_after_shutdown_grace()

    def _terminate_after_shutdown_grace(self) -> None:
        self._shutdown_timer.stop()
        process = self._process
        if process is None or not self._process_is_running():
            self._set_state(ArchiveBackendClientState.STOPPED)
            return
        try:
            process.terminate()
        except (AttributeError, RuntimeError):
            pass
        self._kill_timer.start(ARCHIVE_BACKEND_TERMINATE_GRACE_MS)

    def _kill_after_terminate_grace(self) -> None:
        process = self._process
        if process is None or not self._process_is_running():
            return
        process_id = self.process_id
        if process_id > 0:
            force_stop_windows_process_tree(process_id, include_root=False)
        try:
            process.kill()
        except (AttributeError, RuntimeError):
            pass

    def _process_is_running(self) -> bool:
        process = self._process
        if process is None:
            return False
        try:
            return process.state() != QProcess.NotRunning
        except (AttributeError, RuntimeError):
            return False

    def _is_current_process(self, process: QProcess, generation: int) -> bool:
        return isValid(self) and isValid(process) and self._process is process and self._process_generation == generation

    def _remove_queued_request(self, request_id: str) -> None:
        self._queued_request_ids = deque(
            queued for queued in self._queued_request_ids if queued != request_id
        )

    def _fail_request(self, request_id: str, error: ArchiveBackendError) -> None:
        pending = self._pending.pop(request_id, None)
        if pending is not None:
            context = {"request_id": request_id, "operation": pending.envelope.operation.value,
                       "ui_generation": pending.envelope.ui_generation,
                       "session_id": pending.expected_session_id, "process_generation": self._process_generation,
                       "error_code": error.code, "detail": error.detail or self.diagnostics_tail[-4000:]}
            level = logging.INFO if error.code in {"cancelled", "client_shutdown"} else logging.ERROR
            try:
                logging.getLogger(__name__).log(level,
                    "Archive backend request failed: %s: %s", error.code, error.message,
                    extra={"diagnostic_context": context})
            except Exception:
                pass
            self._remove_queued_request(request_id)
            self.request_failed.emit(request_id, error)

    def _fail_all(self, code: str, message: str) -> None:
        for request_id in tuple(self._pending):
            self._fail_request(request_id, ArchiveBackendError(code, message, self.diagnostics_tail or None))

    def _append_diagnostic(self, value: str) -> None:
        data = (str(value or "") + "\n").encode("utf-8", "replace")
        self._stderr_tail.extend(data)
        if len(self._stderr_tail) > ARCHIVE_BACKEND_STDERR_LIMIT:
            del self._stderr_tail[:-ARCHIVE_BACKEND_STDERR_LIMIT]
        self.diagnostics_changed.emit(self.diagnostics_tail)

    def _set_state(self, state: ArchiveBackendClientState) -> None:
        if self._state is state:
            return
        self._state = state
        self.state_changed.emit(state.value)


__all__ = [
    "ARCHIVE_BACKEND_SHUTDOWN_GRACE_MS",
    "ARCHIVE_BACKEND_START_TIMEOUT_MS",
    "ARCHIVE_BACKEND_STDERR_LIMIT",
    "ARCHIVE_BACKEND_TERMINATE_GRACE_MS",
    "ArchiveBackendClient",
    "ArchiveBackendClientState",
]
