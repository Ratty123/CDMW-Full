from __future__ import annotations

import ctypes
from importlib import import_module
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
from typing import Callable, Mapping

if os.name == "nt":
    import msvcrt

from cdmw.core.common import (
    BoundedTextTail,
    ProcessTimeoutExpired,
    finish_process_tree,
    hidden_process_group_kwargs,
    raise_if_cancelled,
    read_bounded_text_line,
    start_bounded_text_stream_drain,
)
from cdmw.core.helper_progress import (
    HelperProgressEvent,
    emit_helper_progress,
    parse_helper_progress_line,
)
from cdmw.models import RunCancelled

# One reply line can carry a whole worn set's edit report: a delete across a
# five-file set passed 16 MiB, and the cap ended the service with every session
# in it (built-app set pass, 2026-11-15). The cap only bounds runaway output.
_MESH_CORE_PROTOCOL_LINE_MAX_BYTES = 256 * 1024 * 1024


def _clear_native_mesh_core_session_cache() -> None:
    import_module("cdmw.modding.mesh_native_core")._clear_native_mesh_core_session_cache()


def _forget_native_mesh_core_session(session_id: str) -> None:
    import_module("cdmw.modding.mesh_native_core")._forget_native_mesh_core_session(session_id)


def _native_backend_id() -> str:
    return str(import_module("cdmw.modding.mesh_native_core").NATIVE_MESH_CORE_BACKEND_ID)


#: The Windows stdout pipe holds a whole ordinary reply. With the default 4 KiB pipe the
#: service wrote a reply one buffer at a time, and the reader took each piece only once
#: it had the GIL again: a 370 KiB Morph state that the core made in 10 ms took 5-6 s to
#: read beside three busy Python threads (measured outside the app on the Demenissian
#: Council Robes, 2026-11-23). In the app those replies were 40 MB, from the Parts'
#: material attributes, which now travel as tokens (mesh_native_attr_tokens); a reply
#: larger than this pipe still works, a buffer at a time. Memory is used only by bytes
#: waiting in the pipe.
_WINDOWS_STDOUT_PIPE_BYTES = 8 * 1024 * 1024


def _windows_stdout_pipe() -> tuple[int, int]:
    """``(read_fd, write_fd)`` of an anonymous pipe with a large buffer."""

    import _winapi

    read_handle, write_handle = _winapi.CreatePipe(None, _WINDOWS_STDOUT_PIPE_BYTES)
    return msvcrt.open_osfhandle(read_handle, os.O_RDONLY), msvcrt.open_osfhandle(write_handle, 0)


#: Replies still owed by jobs that timed out or were cancelled. Past this many the
#: service is taken to be stuck, not slow, and ended.
_MAX_LATE_REPLIES = 3
NATIVE_MESH_CORE_STARTUP_TIMEOUT_SECONDS = 90.0


class NativeMeshCoreServiceClient:
    """Persistent JSON-line client for cdmw-mesh-core.exe helper jobs.

    The service answers one line per request, in order. A job that times out or is
    cancelled no longer ends the service and every session in it (section 8.9):
    its reply is skipped when it comes, and the session it worked on is closed,
    since its result may have landed after CDMW gave up on it. The next use of
    that session opens it again from CDMW's own geometry.
    """

    def __init__(self, binary: Path) -> None:
        self.binary = Path(binary)
        self.binary_signature = self.resolve_binary_signature(self.binary)
        self._lock = threading.RLock()
        self._process: subprocess.Popen[str] | None = None
        self._jobs_completed = 0
        self._stdout_thread: threading.Thread | None = None
        self._stdout_lines: queue.Queue[object] = queue.Queue(maxsize=8)
        self._stdout_stream: object | None = None
        self._stdout_buffer = bytearray()
        self._stderr_thread: threading.Thread | None = None
        self._stderr_tail = BoundedTextTail()
        self._late_replies = 0

    @staticmethod
    def resolve_binary_signature(binary: Path) -> tuple[int, int]:
        try:
            stat_result = Path(binary).stat()
        except OSError:
            return (0, 0)
        return (int(getattr(stat_result, "st_mtime_ns", 0) or 0), int(getattr(stat_result, "st_size", 0) or 0))

    def shutdown(self) -> None:
        with self._lock:
            _clear_native_mesh_core_session_cache()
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
        _clear_native_mesh_core_session_cache()
        process = self._process
        self._process = None
        self._jobs_completed = 0
        self._late_replies = 0
        if process is None:
            return
        # A cancelled/failed service job cannot be reused safely. Kill this
        # child directly; cdmw-mesh-core owns no child processes. Fall back to
        # tree cleanup only if the direct termination does not complete.
        try:
            process.kill()
            process.wait(timeout=0.25)
        except (OSError, subprocess.TimeoutExpired):
            finish_process_tree(process, grace_seconds=0.0, request_stop=False)
        self._close_process_streams_locked(process)

    def _close_process_streams_locked(self, process: object) -> None:
        own_stdout = self._stdout_stream
        self._stdout_stream = None
        if own_stdout is not None and own_stdout is not getattr(process, "stdout", None):
            try:
                own_stdout.close()  # type: ignore[attr-defined]
            except (OSError, ValueError, AttributeError):
                pass
        self._stdout_buffer.clear()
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
        stdout_thread = self._stdout_thread
        self._stdout_thread = None
        if stdout_thread is not None and stdout_thread is not threading.current_thread():
            stdout_thread.join(0.2)
        stderr_thread = self._stderr_thread
        self._stderr_thread = None
        if stderr_thread is not None and stderr_thread is not threading.current_thread():
            stderr_thread.join(0.2)

    @property
    def stderr_tail(self) -> str:
        return self._stderr_tail.text()

    def _read_stdout_line_locked(self, timeout_seconds: float, *, stop_event: threading.Event | None = None,
                                 keep_alive: bool = False,
                                 raise_timeout_error: bool = False) -> str:
        process = self._process
        if process is None:
            raise RuntimeError("native mesh-core service is not running")
        if os.name == "nt" and self._stdout_stream is not None:
            return self._read_windows_stdout_line_locked(
                process,
                self._stdout_stream,
                timeout_seconds,
                stop_event=stop_event,
                keep_alive=keep_alive,
                raise_timeout_error=raise_timeout_error,
            )
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        while True:
            try:
                raise_if_cancelled(stop_event, "Native mesh-core job cancelled.")
            except RunCancelled:
                if not keep_alive:
                    self._kill_locked()
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                if not keep_alive:
                    self._kill_locked()
                if raise_timeout_error:
                    raise TimeoutError(f"{self.binary.name} timed out after {float(timeout_seconds):.0f}s")
                raise ProcessTimeoutExpired([str(self.binary), "--service"], float(timeout_seconds))
            try:
                item = self._stdout_lines.get(timeout=min(0.02, remaining))
            except queue.Empty:
                continue
            break
        if isinstance(item, BaseException):
            self._kill_locked()
            raise RuntimeError(f"native mesh-core service read failed: {item}") from item
        line = str(item or "").strip()
        if not line:
            self._kill_locked()
            raise RuntimeError("native mesh-core service closed its stdout")
        return line

    def _read_windows_stdout_line_locked(
        self,
        process: object,
        stream: object,
        timeout_seconds: float,
        *,
        stop_event: threading.Event | None = None,
        keep_alive: bool = False,
        raise_timeout_error: bool = False,
    ) -> str:
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        try:
            file_descriptor = stream.fileno()  # type: ignore[attr-defined]
            pipe_handle = msvcrt.get_osfhandle(file_descriptor)
        except (AttributeError, OSError, ValueError) as exc:
            self._kill_locked()
            raise RuntimeError(f"native mesh-core service stdout handle is unavailable: {exc}") from exc
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        peek_named_pipe = kernel32.PeekNamedPipe
        peek_named_pipe.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
        ]
        peek_named_pipe.restype = ctypes.c_int
        spin_deadline = time.monotonic() + 0.002
        while True:
            newline = self._stdout_buffer.find(b"\n")
            if newline >= 0:
                raw = bytes(self._stdout_buffer[: newline + 1])
                del self._stdout_buffer[: newline + 1]
                return raw.decode("utf-8", errors="replace").strip()
            try:
                raise_if_cancelled(stop_event, "Native mesh-core job cancelled.")
            except RunCancelled:
                if not keep_alive:
                    self._kill_locked()
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                if not keep_alive:
                    self._kill_locked()
                if raise_timeout_error:
                    raise TimeoutError(f"{self.binary.name} timed out after {float(timeout_seconds):.0f}s")
                raise ProcessTimeoutExpired([str(self.binary), "--service"], float(timeout_seconds))
            available = ctypes.c_uint32(0)
            if not peek_named_pipe(
                ctypes.c_void_p(pipe_handle),
                None,
                0,
                None,
                ctypes.byref(available),
                None,
            ):
                error = ctypes.get_last_error()
                self._kill_locked()
                raise OSError(error, "PeekNamedPipe failed for native mesh-core stdout")
            if available.value > 0:
                remaining_capacity = _MESH_CORE_PROTOCOL_LINE_MAX_BYTES + 1 - len(self._stdout_buffer)
                chunk = os.read(file_descriptor, min(int(available.value), max(1, remaining_capacity)))
                self._stdout_buffer.extend(chunk)
                if len(self._stdout_buffer) > _MESH_CORE_PROTOCOL_LINE_MAX_BYTES:
                    self._kill_locked()
                    raise ValueError("native mesh-core protocol line exceeds 256 MiB")
                spin_deadline = time.monotonic() + 0.002
                continue
            poll = getattr(process, "poll", None)
            if callable(poll) and poll() is not None:
                if self._stdout_buffer:
                    raw = bytes(self._stdout_buffer)
                    self._stdout_buffer.clear()
                    return raw.decode("utf-8", errors="replace").strip()
                self._kill_locked()
                raise RuntimeError("native mesh-core service closed its stdout")
            if time.monotonic() >= spin_deadline:
                time.sleep(min(0.001, remaining))

    def _read_reply_locked(
        self,
        timeout_seconds: float,
        *,
        stop_event: threading.Event | None,
        session_id: str = "",
        inactivity_timeout_seconds: float | None = None,
        max_total_timeout_seconds: float | None = None,
        on_progress: Callable[[HelperProgressEvent], None] | None = None,
    ) -> str:
        started = time.monotonic()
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
        total_deadline = (
            started + max_total_budget
            if max_total_budget is not None
            else (None if inactivity_budget is not None else started + max(0.1, float(timeout_seconds)))
        )
        last_stage = ""
        while True:
            now = time.monotonic()
            if total_deadline is not None:
                remaining_total = total_deadline - now
                if remaining_total <= 0.0:
                    self._give_up_on_job_locked(session_id)
                    budget = max_total_budget if max_total_budget is not None else float(timeout_seconds)
                    raise ProcessTimeoutExpired(
                        [str(self.binary), "--service"],
                        budget,
                        stalled_stage=last_stage,
                        elapsed_seconds=max(0.0, now - started),
                        stall_kind="max_total" if inactivity_budget is not None else "timeout",
                        recoverable_stall=inactivity_budget is not None,
                    )
            else:
                remaining_total = None
            if inactivity_budget is not None:
                step_budget = (
                    min(inactivity_budget, remaining_total)
                    if remaining_total is not None
                    else inactivity_budget
                )
            else:
                step_budget = max(0.1, float(remaining_total or timeout_seconds))
            try:
                line = self._read_stdout_line_locked(
                    max(0.1, step_budget),
                    stop_event=stop_event,
                    keep_alive=True,
                    raise_timeout_error=(inactivity_budget is not None),
                )
            except (TimeoutError, ProcessTimeoutExpired) as exc:
                self._give_up_on_job_locked(session_id)
                if inactivity_budget is not None:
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
                if isinstance(exc, TimeoutError):
                    raise ProcessTimeoutExpired(
                        [str(self.binary), "--service"],
                        float(timeout_seconds),
                        stderr=self.stderr_tail,
                    ) from exc
                raise
            except RunCancelled:
                self._give_up_on_job_locked(session_id)
                raise
            progress_event = parse_helper_progress_line(line, helper=self.binary.name)
            if progress_event is not None:
                if self._late_replies <= 0:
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
            if self._late_replies:
                self._late_replies -= 1  # a job given up on, or its session's close
                continue
            return line

    def _take_late_replies_locked(
        self,
        timeout_seconds: float,
        *,
        stop_event: threading.Event | None,
        inactivity_timeout_seconds: float | None = None,
        max_total_timeout_seconds: float | None = None,
    ) -> None:
        """Read the replies owed by given-up jobs before the next request is written.

        The service writes each reply whole before it reads its next request, and on
        Windows stdout is read only while a reply is awaited. A late reply larger than
        the stdout pipe holds (a large set's Morph state) left the service blocked on
        that write; the next request, larger than what stdin still held, then blocked
        too, under this client's lock, and every later native call waited behind it
        (Mesh Editor select on the Demenissian Council Robes after its deferred Morph
        query gave up, 2026-11-23). Nothing is written yet, so a timeout or a cancel
        here leaves the service and its owed replies as they were.
        """

        started = time.monotonic()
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
        total_deadline = (
            started + max_total_budget
            if max_total_budget is not None
            else (None if inactivity_budget is not None else started + max(0.1, float(timeout_seconds)))
        )
        while self._late_replies > 0 and self._process is not None:
            now = time.monotonic()
            remaining_total = (total_deadline - now) if total_deadline is not None else None
            if remaining_total is not None and remaining_total <= 0.0:
                if inactivity_budget is not None:
                    budget = max_total_budget if max_total_budget is not None else float(timeout_seconds)
                    raise ProcessTimeoutExpired(
                        [str(self.binary), "--service"],
                        budget,
                        stderr=self.stderr_tail,
                        stalled_stage="starting",
                        elapsed_seconds=max(0.0, now - started),
                        stall_kind="max_total",
                        recoverable_stall=True,
                    )
                raise ProcessTimeoutExpired([str(self.binary), "--service"], float(timeout_seconds))
            if inactivity_budget is not None:
                step_budget = (
                    min(inactivity_budget, remaining_total)
                    if remaining_total is not None
                    else inactivity_budget
                )
            else:
                step_budget = max(0.1, float(remaining_total or timeout_seconds))
            try:
                line = self._read_stdout_line_locked(
                    max(0.1, step_budget),
                    stop_event=stop_event,
                    keep_alive=True,
                    raise_timeout_error=(inactivity_budget is not None),
                )
            except TimeoutError as exc:
                elapsed_now = max(0.0, time.monotonic() - started)
                stall_kind = (
                    "max_total"
                    if max_total_budget is not None and elapsed_now >= max_total_budget - 0.05
                    else "inactivity"
                )
                budget = (
                    max_total_budget
                    if stall_kind == "max_total" and max_total_budget is not None
                    else (inactivity_budget or float(timeout_seconds))
                )
                raise ProcessTimeoutExpired(
                    [str(self.binary), "--service"],
                    budget,
                    stderr=self.stderr_tail,
                    stalled_stage="starting",
                    elapsed_seconds=elapsed_now,
                    stall_kind=stall_kind,
                    recoverable_stall=True,
                ) from exc
            if parse_helper_progress_line(line, helper=self.binary.name) is not None:
                continue
            self._late_replies -= 1

    def _give_up_on_job_locked(self, session_id: str) -> None:
        """The reply will come later; the job's session is closed after it.

        Other sessions in the service keep their state. A job with no session
        (a file conversion, say) leaves nothing behind to close.
        """

        self._late_replies += 1
        process = self._process
        if session_id:
            _forget_native_mesh_core_session(session_id)
        if session_id and process is not None and process.stdin is not None:
            close = {"command": "mesh-editor-session-json", "payload": {
                "version": 1, "backend": _native_backend_id(), "protocol": "mesh-editor-session-json",
                "command": "close", "session_id": session_id}}
            try:
                process.stdin.write(json.dumps(close, separators=(",", ":")) + "\n")
                process.stdin.flush()
                self._late_replies += 1
            except OSError:
                self._kill_locked()
                return
        if self._late_replies > _MAX_LATE_REPLIES:
            self._kill_locked()  # stuck, not slow

    def _start_stdout_reader_locked(self, stream: object) -> None:
        self._stdout_lines = queue.Queue(maxsize=8)

        def drain() -> None:
            while True:
                try:
                    line = read_bounded_text_line(stream)  # type: ignore[arg-type]
                    self._stdout_lines.put(line, timeout=0.1)
                except BaseException as exc:  # pragma: no cover - pipe teardown defense
                    try:
                        self._stdout_lines.put(exc, timeout=0.1)
                    except queue.Full:
                        pass
                    return
                if not line:
                    return

        self._stdout_thread = threading.Thread(
            target=drain,
            name="cdmw-mesh-core-stdout",
            daemon=True,
        )
        self._stdout_thread.start()

    def _start_locked(
        self,
        *,
        stop_event: threading.Event | None = None,
        recoverable_stall: bool = False,
    ) -> None:
        process = self._process
        if process is not None and process.poll() is None:
            return
        if process is not None:
            self._close_process_streams_locked(process)
        _clear_native_mesh_core_session_cache()
        self._jobs_completed = 0
        self._late_replies = 0
        read_fd = write_fd = None
        if os.name == "nt":
            read_fd, write_fd = _windows_stdout_pipe()
        try:
            self._process = subprocess.Popen(
                [str(self.binary), "--service"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE if write_fd is None else write_fd,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                **hidden_process_group_kwargs(detached=True),
            )
        except BaseException:
            if read_fd is not None:
                os.close(read_fd)
            raise
        finally:
            if write_fd is not None:
                os.close(write_fd)  # the service holds its own copy
        stderr = self._process.stderr
        stdout = self._process.stdout if read_fd is None else open(read_fd, "rb", buffering=0)
        self._stderr_tail = BoundedTextTail()
        if stdout is None:
            self._kill_locked()
            raise RuntimeError("native mesh-core service stdout is unavailable")
        if os.name == "nt":
            self._stdout_stream = stdout
            self._stdout_buffer.clear()
        else:
            self._start_stdout_reader_locked(stdout)
        if stderr is not None:
            self._stderr_thread, self._stderr_tail = start_bounded_text_stream_drain(
                stderr,
                name="cdmw-mesh-core-stderr",
            )
        started = time.monotonic()
        try:
            ready_line = self._read_stdout_line_locked(
                NATIVE_MESH_CORE_STARTUP_TIMEOUT_SECONDS,
                stop_event=stop_event,
                raise_timeout_error=recoverable_stall,
            )
        except TimeoutError as exc:
            raise ProcessTimeoutExpired(
                [str(self.binary), "--service"],
                NATIVE_MESH_CORE_STARTUP_TIMEOUT_SECONDS,
                stderr=self.stderr_tail,
                stalled_stage="starting",
                elapsed_seconds=max(0.0, time.monotonic() - started),
                stall_kind="inactivity",
                recoverable_stall=True,
            ) from exc
        try:
            ready = json.loads(ready_line)
        except json.JSONDecodeError as exc:
            self._kill_locked()
            raise RuntimeError(f"native mesh-core service sent invalid ready line: {ready_line}") from exc
        if str(ready.get("event") or "").strip().lower() != "ready":
            self._kill_locked()
            raise RuntimeError(f"native mesh-core service did not become ready: {ready_line}")

    def run_job(
        self,
        command: str,
        job_path: Path,
        report_path: Path,
        *,
        timeout_seconds: float,
        stop_event: threading.Event | None = None,
        session_id: str = "",
        inactivity_timeout_seconds: float | None = None,
        max_total_timeout_seconds: float | None = None,
        on_progress: Callable[[HelperProgressEvent], None] | None = None,
    ) -> None:
        with self._lock:
            if inactivity_timeout_seconds is not None:
                self._start_locked(stop_event=stop_event, recoverable_stall=True)
                self._take_late_replies_locked(
                    timeout_seconds,
                    stop_event=stop_event,
                    inactivity_timeout_seconds=inactivity_timeout_seconds,
                    max_total_timeout_seconds=max_total_timeout_seconds,
                )
            else:
                self._start_locked(stop_event=stop_event)
                self._take_late_replies_locked(timeout_seconds, stop_event=stop_event)
            process = self._process
            if process is None or process.stdin is None:
                raise RuntimeError("native mesh-core service stdin is unavailable")
            request = json.dumps(
                {"command": command, "job_path": str(job_path), "report_path": str(report_path)},
                separators=(",", ":"),
            )
            try:
                process.stdin.write(request + "\n")
                process.stdin.flush()
            except OSError as exc:
                self._kill_locked()
                raise RuntimeError(f"native mesh-core service write failed: {exc}") from exc
            response_line = self._read_reply_locked(
                timeout_seconds,
                stop_event=stop_event,
                session_id=session_id,
                inactivity_timeout_seconds=inactivity_timeout_seconds,
                max_total_timeout_seconds=max_total_timeout_seconds,
                on_progress=on_progress,
            )
            try:
                response = json.loads(response_line)
            except json.JSONDecodeError as exc:
                self._kill_locked()
                raise RuntimeError(f"native mesh-core service sent invalid response: {response_line}") from exc
            response_status = str(response.get("status") or response.get("event") or "").strip().lower()
            if response_status == "error" and not report_path.is_file():
                raise RuntimeError(str(response.get("message") or "native mesh-core service returned an error"))
            self._jobs_completed += 1

    def run_inline_job(
        self,
        command: str,
        payload: Mapping[str, object],
        *,
        timeout_seconds: float,
        stop_event: threading.Event | None = None,
        inactivity_timeout_seconds: float | None = None,
        max_total_timeout_seconds: float | None = None,
        on_progress: Callable[[HelperProgressEvent], None] | None = None,
    ) -> dict[str, object]:
        with self._lock:
            if inactivity_timeout_seconds is not None:
                self._start_locked(stop_event=stop_event, recoverable_stall=True)
                self._take_late_replies_locked(
                    timeout_seconds,
                    stop_event=stop_event,
                    inactivity_timeout_seconds=inactivity_timeout_seconds,
                    max_total_timeout_seconds=max_total_timeout_seconds,
                )
            else:
                self._start_locked(stop_event=stop_event)
                self._take_late_replies_locked(timeout_seconds, stop_event=stop_event)
            process = self._process
            if process is None or process.stdin is None:
                raise RuntimeError("native mesh-core service stdin is unavailable")
            request = json.dumps(
                {"command": command, "payload": dict(payload)},
                separators=(",", ":"),
                allow_nan=False,
            )
            try:
                process.stdin.write(request + "\n")
                process.stdin.flush()
            except OSError as exc:
                self._kill_locked()
                raise RuntimeError(f"native mesh-core service write failed: {exc}") from exc
            session_id = str(dict(payload).get("session_id") or "") if command == "mesh-editor-session-json" else ""
            response_line = self._read_reply_locked(
                timeout_seconds,
                stop_event=stop_event,
                session_id=session_id,
                inactivity_timeout_seconds=inactivity_timeout_seconds,
                max_total_timeout_seconds=max_total_timeout_seconds,
                on_progress=on_progress,
            )
            try:
                response = json.loads(response_line)
            except json.JSONDecodeError as exc:
                self._kill_locked()
                raise RuntimeError(f"native mesh-core service sent invalid response: {response_line}") from exc
            if not isinstance(response, dict):
                self._kill_locked()
                raise RuntimeError("native mesh-core service sent non-object response")
            response_status = str(response.get("status") or response.get("event") or "").strip().lower()
            if response_status == "error" and not isinstance(response.get("inline_report"), Mapping):
                raise RuntimeError(str(response.get("message") or "native mesh-core service returned an error"))
            self._jobs_completed += 1
            return response
