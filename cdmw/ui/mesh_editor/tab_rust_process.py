"""Rust Mesh Editor process protocol, diagnostics, and shutdown."""

from __future__ import annotations

import json
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import replace
from importlib import import_module
from pathlib import Path

import shiboken6
from PySide6.QtCore import QProcess, QProcessEnvironment, QThread, QTimer

from cdmw.core.filesystem import describe_storage_location
from cdmw.core.helper_progress import (
    SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS,
    format_helper_progress_message,
    format_helper_stall_message,
)
from cdmw.modding.mesh_native_dispatch import last_native_mesh_core_job_stall

from cdmw.services.mesh_rust_contract import (
    RUST_MESH_EDIT_BACKEND,
    RUST_MESH_EDITOR_PROTOCOL,
    RUST_MESH_RENDERER,
    RUST_HOST_CDMW_COMMAND_CAPABILITY,
    RUST_HOST_EDIT_COMMANDS_CAPABILITY,
    RUST_HOST_PANEL_COMMANDS_CAPABILITY,
    RUST_HOST_OUTPUT_COMMANDS_CAPABILITY,
    RUST_HOST_CAMERA_CAPABILITY,
    RUST_HOST_VIEW_STATE_CAPABILITY,
    RUST_HOST_VIEW_LOOK_CAPABILITY,
    RUST_HOST_EDITOR_CONTROLS_CAPABILITY,
    RUST_HOST_HIGHLIGHT_PART_CAPABILITY,
    RUST_UI_TRANSLATION_PARTS_CAPABILITY,
)
from cdmw.ui.mesh_editor.process_io import (
    DOTNET_PROTOCOL_BUFFER_LIMIT,
    DOTNET_PROTOCOL_EVENT_LIMIT,
    DOTNET_PROTOCOL_LINE_LIMIT,
    append_bounded_text,
    qprocess_is_running,
    register_owned_qprocess_for_exit,
    stop_qprocess_async,
    unregister_owned_qprocess_for_exit,
)
from cdmw.ui.mesh_editor.rust_theme_transport import protocol_line, rust_theme_digest

#: How often the Mesh Editor tab checks whether the draft's last autosave failed.
RUST_SAVE_STATUS_POLL_MS = 2000

_RUST_PROTOCOL_QUEUE_LIMIT = 128
_RUST_READY_TIMEOUT_MS = 60_000
_RUST_RENDERER_READY_TIMEOUT_MS = 60_000
_RUST_FINISH_EXIT_TIMEOUT_MS = 3_000
_RUST_DIAGNOSTIC_BUFFER_LIMIT = 16 * 1024
_RUST_DIAGNOSTIC_TEXT_LIMIT = 2 * 1024
_RUST_DIAGNOSTIC_LINE_LIMIT = 8
#: A second renderer crash within this many seconds stops the automatic restart (P4 V3).
_RUST_CRASH_RETRY_WINDOW_S = 60.0
#: Tests answer the second-crash question here: ``lambda box: "finish"`` or ``"discard"``.
crash_prompt_override = None
#: A second-crash prompt is open; another document's waits for it (section 8.7 F3).
_crash_prompt_open = False
#: ``edit_in_place_blocker`` while Browse's process is (re)starting, and how long to wait for it.
_BOUND_VIEWPORT_NOT_READY = "the viewport is not ready"
_BOUND_VIEWPORT_WAIT_S = 20.0
#: Tells the editor that CDMW's test automation drives it (``cdmw_ui/delete_guidance.rs``).
RUST_AUTOMATION_ENV = "CDMW_MESH_EDITOR_AUTOMATION"


def rust_helper_environment(environment: QProcessEnvironment) -> QProcessEnvironment:
    """The Mesh Editor helper's environment, built from ``environment``."""

    from cdmw.automation.policy import automation_requested

    environment.insert("WGPU_BACKEND", "dx12")
    environment.insert("RUST_BACKTRACE", "full")
    if automation_requested():
        # Under test automation nobody can close the editor's dialogs, so it reports
        # a refusal to CDMW instead of waiting for a click.
        environment.insert(RUST_AUTOMATION_ENV, "1")
    else:
        environment.remove(RUST_AUTOMATION_ENV)
    return environment


def _rust_stderr_failure_marker(line: str) -> bool:
    lowered = str(line or "").strip().lower()
    return (
        "panicked at" in lowered
        or lowered.startswith("error")
        or lowered.startswith("fatal")
        or " error " in f" {lowered} "
    )


def _rust_stderr_backtrace_start(line: str) -> bool:
    lowered = str(line or "").strip().lower()
    return lowered in {"backtrace:", "stack backtrace:"}


def _rust_stderr_backtrace_note(line: str) -> bool:
    lowered = str(line or "").strip().lower()
    return (
        lowered.startswith("note: some details are omitted")
        or lowered.startswith("note: run with `rust_backtrace=")
        or lowered.startswith("note: run with rust_backtrace=")
    )


#: What a parked document says (P15 step 3).
PARKED_STATUS = "This document is parked to save memory. Its 3D view opens again when you show it."

class MeshEditorRustProcessMixin:
    def _queue_rust_dropped_file(self, raw_path: object) -> None:
        text = str(raw_path or "").strip()
        if not text:
            return
        pending = getattr(self, "_rust_dropped_files_pending", None)
        if not isinstance(pending, list):
            pending = []
            self._rust_dropped_files_pending = pending
        pending.append(text)
        timer = getattr(self, "_rust_dropped_files_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(50)
            timer.timeout.connect(self._flush_rust_dropped_files)
            self._rust_dropped_files_timer = timer
        timer.start()

    def _flush_rust_dropped_files(self) -> None:
        pending = getattr(self, "_rust_dropped_files_pending", None)
        if not isinstance(pending, list) or not pending:
            return
        paths = tuple(pending)
        pending.clear()
        signal = getattr(self, "dropped_paths_requested", None)
        if signal is not None and hasattr(signal, "emit"):
            signal.emit(paths)

    def _hair_start_options(self):
        pending = getattr(self, "_pending_hair_start", None)
        self._pending_hair_start = None
        target = self._current_target_entry()
        if pending and target is not None and pending[0] == target.identity:
            return {"hair_start_mode": pending[1]}
        return {}

    def _launch_rust_editor_process(self, session: object) -> None:
        executable = self.standalone_rust_executable_path
        resolution = self._rust_executable_resolution()
        (
            resolved_text,
            executable_signature,
            incompatibility_reason,
        ) = self._validate_rust_executable_resolution(resolution)
        resolved_path = Path(resolved_text) if resolved_text else None
        if incompatibility_reason:
            self.standalone_rust_checked_executable = resolved_text
            self.standalone_rust_checked_executable_signature = executable_signature
            self.standalone_rust_incompatible_reason = incompatibility_reason
            self._fail_rust_editor(
                f"Mesh Editor unavailable before launch: {incompatibility_reason}"
            )
            return
        if (
            executable is None
            or resolved_path is None
            or resolved_path.resolve() != executable.resolve()
            or executable_signature
            != self.standalone_rust_launch_executable_signature
        ):
            self._fail_rust_editor(
                "The Mesh Editor executable package changed while its shadow session was being prepared. "
                "Open the mesh again to use the newly validated package.",
                incompatible=True,
            )
            return
        stages = dict(getattr(session, "open_stage_ms", None) or {})
        if stages:
            from cdmw.ui.mesh_editor.tab_rust_editor import _record_open_stage_timings

            _record_open_stage_timings(self, stages)
        if self._open_in_bound_viewport(session):
            return
        host = getattr(self, "standalone_native_host_frame", None)
        prepare_launch = getattr(host, "prepare_launch", None)
        parent_hwnd = int(prepare_launch() or 0) if callable(prepare_launch) else 0
        if parent_hwnd <= 0:
            self._fail_rust_editor(
                "Mesh Editor could not create its embedded native host window.",
                incompatible=True,
            )
            return
        self.standalone_rust_launch_parent_hwnd = parent_hwnd
        if self._open_in_engine_window(session, parent_hwnd):
            return
        self._launch_fresh_rust_editor_process(session, executable, parent_hwnd)

    def _open_in_bound_viewport(self, session: object) -> bool:
        """Edit in Browse's viewport when one is bound (P4 V3): its process enters edit mode."""

        binding = getattr(self, "_viewport_binding", None)
        if binding is None:
            return False
        channel = binding.borrow()
        if channel is None:
            reason = binding.blocker() or "Browse's viewport cannot edit now"
            if self._wait_for_bound_viewport(session, reason):
                return True
            self._leave_bound_viewport(reason)
            return False
        self._bound_viewport_wait_since = 0.0
        self._set_rust_status("Opening the edit in Browse's viewport...")
        self._adopt_rust_editor_process(channel, session, keep_view=True)
        return True

    def _wait_for_bound_viewport(self, session: object, reason: str) -> bool:
        """Browse's process is starting again (after a crash of the process the edit
        shared): wait for it, so the edit continues in Browse's viewport and not in
        the tab (section 8.7 F4). False once it is not that, or waited too long."""

        now = time.monotonic()
        crashed_at = float(getattr(self, "_rust_last_crash_at", 0.0) or 0.0)
        if reason != _BOUND_VIEWPORT_NOT_READY or not crashed_at or now - crashed_at > _RUST_CRASH_RETRY_WINDOW_S:
            self._bound_viewport_wait_since = 0.0
            return False
        since = float(getattr(self, "_bound_viewport_wait_since", 0.0) or 0.0)
        if not since:
            self._bound_viewport_wait_since = since = now
        if now - since > _BOUND_VIEWPORT_WAIT_S:
            self._bound_viewport_wait_since = 0.0
            return False
        self._set_rust_status("Waiting for Browse's viewport to start again...")
        QTimer.singleShot(250, self, lambda current=session: self._retry_bound_viewport(current))
        return True

    def _retry_bound_viewport(self, session: object) -> None:
        if session is not self.standalone_rust_authoring_session or getattr(session, "closed", True):
            self._bound_viewport_wait_since = 0.0
            return
        if getattr(self, "_viewport_binding", None) is None:
            return
        if not self._open_in_bound_viewport(session):
            self._launch_rust_editor_process(session)  # waited too long: the tab's own view

    def _open_in_engine_window(self, session: object, parent_hwnd: int) -> bool:
        """Edit in a window of Browse's process under the tab (P4 V5): no process of its own.

        Falls back to the usual launch when Browse's process cannot hold it, and
        does not ask again for a session it once refused.
        """

        if getattr(self, "_engine_window_refused_session", None) is session:
            return False
        from cdmw.services.engine_capture import engine_capture_router

        controller = engine_capture_router().resident_controller()
        borrow = getattr(controller, "borrow_for_window_edit", None)
        channel = borrow(self) if callable(borrow) else None
        if channel is None:
            return False
        self._set_rust_status("Opening the embedded Mesh Editor...")
        self._adopt_rust_editor_process(channel, session, own_window_parent=parent_hwnd)
        return True

    def _leave_bound_viewport(self, reason: str) -> None:
        """Stop using Browse's viewport; the next launch uses the host's own."""

        release = getattr(self, "_release_viewport_binding", None)
        if callable(release):
            release()
        moved = getattr(self, "moved_to_own_viewport", None)
        if moved is not None and hasattr(moved, "emit"):
            moved.emit(str(reason or ""))

    def _launch_fresh_rust_editor_process(self, session: object, executable: Path, parent_hwnd: int) -> None:
        process = QProcess(self)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        process.setProgram(str(executable))
        process.setArguments(
            [
                "--cdmw-session",
                str(session.manifest_path),
                "--embedded-parent-hwnd",
                str(parent_hwnd),
            ]
        )
        process.setWorkingDirectory(str(executable.parent))
        process.setProcessEnvironment(rust_helper_environment(QProcessEnvironment.systemEnvironment()))
        process.started.connect(lambda current=process: self._handle_rust_process_started(current))
        self._connect_rust_process_signals(process)
        self._take_rust_process(process, session)
        register_owned_qprocess_for_exit(process)
        self._set_rust_status("Launching the embedded Mesh Editor...")
        process.start()

    def _connect_rust_process_signals(self, process: QProcess) -> None:
        process.readyReadStandardOutput.connect(
            lambda current=process: self._handle_rust_stdout_ready(current)
        )
        process.readyReadStandardError.connect(
            lambda current=process: self._handle_rust_stderr_ready(current)
        )
        process.errorOccurred.connect(
            lambda error, current=process: self._handle_rust_process_error(current, error)
        )
        process.finished.connect(
            lambda code, status, current=process: self._handle_rust_process_finished(
                current, code, status
            )
        )

    def _take_rust_process(self, process: QProcess, session: object) -> None:
        self.standalone_rust_process = process
        self.standalone_rust_gpu_failed = False
        # Every launch starts from the manifest's theme; ready resends only a change.
        theme = getattr(session, "theme", None)
        self.standalone_rust_theme_digest = (
            rust_theme_digest(theme) if isinstance(theme, Mapping) else ""
        )

    def _adopt_rust_editor_process(self, process: QProcess, session: object, *, keep_view: bool = False,
                                   own_window_parent: int = 0) -> None:
        """Give a pre-started helper its session; it answers hello and ready as a launch does.

        ``keep_view``: the helper is Browse's, already showing the model (P4 V3); it
        keeps its camera, view and every texture whose digest matches.
        ``own_window_parent``: the helper is Browse's and the edit gets a window of
        its own under this one, the tab's host (P4 V5).
        """

        self._connect_rust_process_signals(process)
        self._take_rust_process(process, session)
        message = {
            "event": "open_session",
            "protocol": RUST_MESH_EDITOR_PROTOCOL,
            "manifest": str(session.manifest_path),
            "keep_view": bool(keep_view),
        }
        session_id = str(getattr(session, "session_id", "") or "")
        if session_id:
            # Browse's process holds one edit per document and routes by it (P15).
            message["session_id"] = session_id
            if hasattr(process, "session_id"):
                process.session_id = session_id
        if own_window_parent > 0:
            message.update(viewport="own", parent_hwnd=int(own_window_parent))
        line = json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"
        try:
            written = int(process.write(line))
        except RuntimeError:
            written = -1
        if written != len(line):
            self._fail_rust_editor("The pre-started Mesh Editor did not accept its session.")
            return
        self._handle_rust_process_started(process)
        # Output it wrote while it was being handed over is read now.
        if process.bytesAvailable():
            self._handle_rust_stdout_ready(process)

    def _handle_rust_process_started(self, process: QProcess) -> None:
        if process is not self.standalone_rust_process:
            return
        self.standalone_rust_ready_timer.start(_RUST_READY_TIMEOUT_MS)
        host = getattr(self, "standalone_native_host_frame", None)
        show_loading = getattr(host, "show_loading", None)
        if callable(show_loading):
            show_loading("Mesh Editor started; verifying its embedded child window...")
        self._set_rust_status("Mesh Editor started; waiting for its CDMW handshake...")

    def _handle_rust_stdout_ready(self, process: QProcess) -> None:
        if process is not self.standalone_rust_process:
            return
        try:
            chunk = bytes(process.readAllStandardOutput())
        except RuntimeError:
            return
        # Keep bytes until a whole message arrives: pipe reads can split UTF-8.
        # A burst of complete messages does not count against the residue limit.
        data, self.standalone_rust_stdout_buffer = self.standalone_rust_stdout_buffer + chunk, b""
        offset = 0
        while (end := data.find(b"\n", offset)) >= 0:
            line = data[offset:end]
            offset = end + 1
            if not line:
                continue
            if len(line) > DOTNET_PROTOCOL_LINE_LIMIT:
                self._fail_rust_editor("Mesh Editor sent an oversized protocol message.", incompatible=True)
                return
            line = line.rstrip(b"\r")
            if not line:
                continue
            try:
                payload = json.loads(line.decode("utf-8", errors="replace"))
            except ValueError:
                self._fail_rust_editor("Mesh Editor wrote non-JSON data to its control stream.", incompatible=True)
                return
            if not isinstance(payload, dict):
                self._fail_rust_editor("Mesh Editor protocol message was not an object.", incompatible=True)
                return
            self._handle_rust_protocol_event(payload)
            if process is not self.standalone_rust_process:
                return
        residue = data[offset:]
        if len(residue) > DOTNET_PROTOCOL_BUFFER_LIMIT:
            self._fail_rust_editor("Mesh Editor protocol buffer exceeded its limit.", incompatible=True)
            return
        self.standalone_rust_stdout_buffer = residue

    def _handle_rust_stderr_ready(self, process: QProcess) -> None:
        if process is not self.standalone_rust_process:
            return
        try:
            text = bytes(process.readAllStandardError()).decode("utf-8", errors="replace")
        except RuntimeError:
            return
        self.standalone_rust_stderr_tail = append_bounded_text(
            self.standalone_rust_stderr_tail,
            text,
        )
        self._record_rust_stderr_diagnostics(text)

    def _record_rust_stderr_diagnostics(self, text: str) -> None:
        pending = self.standalone_rust_stderr_partial + str(text or "")
        self.standalone_rust_stderr_partial = ""
        for segment in pending.splitlines(keepends=True):
            if segment.endswith(("\n", "\r")):
                self._record_rust_stderr_diagnostic_line(segment.rstrip("\r\n"))
            else:
                self.standalone_rust_stderr_partial = segment[
                    -_RUST_DIAGNOSTIC_BUFFER_LIMIT:
                ]

    def _record_rust_stderr_diagnostic_line(self, line: str) -> None:
        stripped = str(line or "").strip()
        if not stripped:
            return
        if _rust_stderr_failure_marker(stripped):
            self.standalone_rust_stderr_in_backtrace = False
        elif _rust_stderr_backtrace_start(stripped):
            self.standalone_rust_stderr_in_backtrace = True
            return
        elif self.standalone_rust_stderr_in_backtrace or _rust_stderr_backtrace_note(
            stripped
        ):
            return
        self.standalone_rust_stderr_diagnostic = append_bounded_text(
            self.standalone_rust_stderr_diagnostic,
            f"{stripped}\n",
            max_chars=_RUST_DIAGNOSTIC_BUFFER_LIMIT,
        )

    def _rust_process_diagnostic(self) -> str:
        lines = [
            line.strip()
            for line in self.standalone_rust_stderr_diagnostic.splitlines()
            if line.strip()
        ]
        partial = self.standalone_rust_stderr_partial.strip()
        if partial and (
            not self.standalone_rust_stderr_in_backtrace
            or _rust_stderr_failure_marker(partial)
        ):
            lines.append(partial)
        panic_indexes = [
            index
            for index, line in enumerate(lines)
            if "panicked at" in line.lower()
        ]
        marker_indexes = [
            index for index, line in enumerate(lines) if _rust_stderr_failure_marker(line)
        ]
        if panic_indexes or marker_indexes:
            start = (panic_indexes or marker_indexes)[-1]
            lines = lines[start : start + _RUST_DIAGNOSTIC_LINE_LIMIT]
        else:
            lines = lines[-min(3, _RUST_DIAGNOSTIC_LINE_LIMIT) :]
        diagnostic = " | ".join(
            line for line in lines if not _rust_stderr_backtrace_note(line)
        )
        if len(diagnostic) <= _RUST_DIAGNOSTIC_TEXT_LIMIT:
            return diagnostic
        # This punctuation is not a translatable phrase; constructing it keeps
        # the localization extractor from treating ``{value_0}…`` as a UI key.
        return diagnostic[: _RUST_DIAGNOSTIC_TEXT_LIMIT - 1].rstrip() + chr(0x2026)

    def _drain_rust_process_output(self, process: QProcess) -> None:
        # QProcess can emit finished/error before the final readyRead signals are
        # dispatched. Read both channels while this process is still authoritative.
        self._handle_rust_stderr_ready(process)
        self._handle_rust_stdout_ready(process)

    def _rust_process_diagnostic_suffix(self) -> str:
        diagnostic = self._rust_process_diagnostic()
        return f" Last diagnostic: {diagnostic}" if diagnostic else ""

    def _validate_rust_event_identity(self, payload: Mapping[str, object]) -> str:
        session = self.standalone_rust_authoring_session
        if session is None:
            raise ValueError("CDMW has no matching Rust shadow session")
        if str(payload.get("protocol", "") or "") != RUST_MESH_EDITOR_PROTOCOL:
            raise ValueError("protocol version does not match")
        if str(payload.get("session_id", "") or "") != session.session_id:
            raise ValueError("session id does not match")
        try:
            generation = int(payload.get("process_generation", 0) or 0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("process generation is invalid") from exc
        if generation != self.standalone_rust_process_generation:
            raise ValueError("process generation is stale")
        return str(payload.get("event", "") or "").strip().lower()

    def _handle_rust_protocol_event(self, payload: dict[str, object]) -> None:
        try:
            event = self._validate_rust_event_identity(payload)
        except ValueError as exc:
            self._fail_rust_editor(f"Mesh Editor handshake failed: {exc}.", incompatible=True)
            return
        self.standalone_rust_protocol_events.append(dict(payload))
        del self.standalone_rust_protocol_events[:-DOTNET_PROTOCOL_EVENT_LIMIT]
        if self.standalone_rust_failure_reported:
            # Keep terminal diagnostics while the failed helper exits, but never
            # let its remaining replies reactivate rendering or enqueue edits.
            return
        if event == "hello":
            self._handle_rust_hello(payload)
            return
        if event == "ready":
            self._handle_rust_ready(payload)
            return
        if event == "app_shortcut":
            # A chord that belongs to CDMW, pressed with focus in the editor's window (P12).
            if str(payload.get("command", "") or "") == "command_palette":
                from cdmw.ui.commands.palette import open_command_palette

                try:
                    window = self.window()
                except (AttributeError, RuntimeError):
                    window = None
                if window is not None:
                    open_command_palette(window)
            return
        if event == "commands_state":
            self._mirror_rust_commands(payload.get("commands"))
            return
        if event == "state_snapshot":
            return
        if event == "camera":
            # The answer to set_camera: the view's orbit as the editor holds it.
            camera = payload.get("camera")
            self.standalone_rust_camera = dict(camera) if isinstance(camera, Mapping) else None
            return
        if event == "view_state":
            # The answer to set_view_state: selection, brush, overlay and hidden parts.
            state = payload.get("view_state")
            self.standalone_rust_view_state = dict(state) if isinstance(state, Mapping) else None
            return
        if event == "editor_control":
            # The answer to send_editor_control, kept by its token for the call that waits on it.
            from cdmw.ui.mesh_editor.editor_controls import keep_editor_control_answer

            keep_editor_control_answer(self, payload)
            return
        if event == "notice":
            # A refusal the editor explained (Delete unavailable): CDMW's status line and
            # activity log carry it, so a driven run sees why nothing happened.
            message = str(payload.get("message", "") or "").strip()
            if message:
                self._set_rust_status(message)
            return
        if event == "switch_item_piece":
            index = payload.get("index")
            if (self.standalone_rust_ready and type(index) is int
                    and 0 < index < len(self.item_set_contexts)
                    and not self.standalone_rust_protocol_queue
                    and self.standalone_rust_protocol_worker is None):
                self.switch_item_piece_requested.emit(index)
            return
        if event == "layout_changed":
            from cdmw.services.mesh_editor_layout import save_mesh_layout
            from cdmw.ui.widgets import request_settings_sync

            if save_mesh_layout(self.settings, payload.get("layout")):
                request_settings_sync(self.settings)
            return
        if event == "dropped_file":
            self._queue_rust_dropped_file(payload.get("path"))
            return
        if event == "texture_updated":
            self._live_textures().acknowledge(payload)
            return
        if event == "live_textures":
            self._show_live_textures(payload.get("textures"))
            return
        if event == "tattoo_export":
            from cdmw.ui.mesh_editor.tattoo_flow import handle_tattoo_export

            handle_tattoo_export(self, payload)
            return
        if event == "tattoo_state":
            from cdmw.ui.mesh_editor.tattoo_flow import handle_tattoo_state

            handle_tattoo_state(self, payload)
            return
        if event == "pbr_paint_apply":
            self._handle_rust_pbr_paint_apply(payload)
            return
        if event == "pbr_paint_session":
            self._handle_rust_pbr_paint_session(payload)
            return
        if event == "pbr_paint_edit_saved":
            self._handle_rust_pbr_paint_edit_saved(payload)
            return
        if event == "preview_settings_changed":
            # Mesh Editor Viewport changes (Display mode, lighting, shadows, AO,
            # ground, background) stay local to the current editing session and do
            # not overwrite global viewport defaults or other viewports.
            return
        if event == "shortcuts_changed":
            from cdmw.services.mesh_editor_shortcuts import save_mesh_shortcuts
            from cdmw.ui.widgets import request_settings_sync

            if save_mesh_shortcuts(self.settings, payload.get("shortcuts")):
                request_settings_sync(self.settings)
                registry = self._rust_command_registry()
                if registry is not None:  # Settings > Shortcuts shows the new keys
                    self._rust_keymap_echo = True
                    try:
                        registry.keymap_changed.emit()
                    finally:
                        self._rust_keymap_echo = False
            return
        if event in {"renderer_failed", "renderer_recovered"}:
            self.standalone_rust_gpu_failed = event == "renderer_failed"
            self.standalone_rust_ready_timer.stop()
            host = getattr(self, "standalone_native_host_frame", None)
            message = str(payload.get("message", "") or "")
            if self.standalone_rust_gpu_failed:
                if host is not None:
                    host.show_error(message)
            elif host is not None:
                host.show_editor()
            self._set_rust_status(message, error=self.standalone_rust_gpu_failed)
            return
        if event == "error":
            message = str(payload.get("message", "") or "Rust renderer reported an error")
            self._fail_rust_editor(message)
            return
        if event not in {"transaction_request", "command_request", "finish_request", "cancel", "vertex_inspect"}:
            self._fail_rust_editor(f"Mesh Editor sent unsupported event '{event or '(empty)'}'.", incompatible=True)
            return
        if event == "cancel":
            # The helper closes itself right after this line, maybe before the
            # cancel below has run: its exit is a close, not a crash.
            self.standalone_rust_helper_cancelled = True
            self._report_rust_helper_cancel_reason(str(payload.get("reason", "") or ""))
        if not self.standalone_rust_ready:
            self._send_rust_error_response(payload, "Mesh Editor is not ready for authoring commands")
            return
        try:
            request_id = int(payload.get("request_id", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            request_id = 0
        if request_id <= self.standalone_rust_last_client_request_id:
            self._send_rust_error_response(payload, "Mesh Editor request was replayed or out of order")
            return
        self.standalone_rust_last_client_request_id = request_id
        # Inspection shares the owned worker lifecycle, but never delays a newer
        # selection or mutation. Keep only its newest queued request.
        self.standalone_rust_protocol_queue[:] = [
            queued for queued in self.standalone_rust_protocol_queue
            if queued.get("event") != "vertex_inspect"
        ]
        active = self.standalone_rust_active_event or {}
        if active.get("event") == "vertex_inspect" and self.standalone_rust_protocol_worker is not None:
            self.standalone_rust_protocol_worker.stop()
        if event == "vertex_inspect" and payload.get("cancel_only") is True:
            return
        if len(self.standalone_rust_protocol_queue) >= _RUST_PROTOCOL_QUEUE_LIMIT:
            self._send_rust_error_response(payload, "Mesh Editor command queue is full")
            return
        self.standalone_rust_protocol_queue.append(dict(payload))
        self._start_next_rust_protocol_worker()

    def _report_rust_helper_cancel_reason(self, reason: str) -> None:
        """Show why the helper closed the edit when it closed it because of an error."""

        reason = " ".join(reason.split())[:1000]
        prefix = "protocol failure:"
        if not reason.casefold().startswith(prefix):
            return  # The user closed the editor, or an older helper gave no detail.
        detail = reason[len(prefix):].strip() or "no detail"
        message = f"Mesh Editor stopped because it could not show CDMW's result: {detail}"
        # The cancel this reason came with completes later; its plain "cancelled" status must not replace it.
        self.standalone_rust_cancel_failure = message
        self._record_rust_helper_cancel(detail)
        host = getattr(self, "standalone_native_host_frame", None)
        show_error = getattr(host, "show_error", None)
        if callable(show_error):
            show_error(message)
        self._set_rust_status(message, error=True)

    def _record_rust_helper_cancel(self, detail: str) -> None:
        try:
            window = self.window()
        except (AttributeError, RuntimeError, TypeError):
            return
        recorder = getattr(window, "_record_runtime_event", None)
        if callable(recorder):
            try:
                recorder("mesh_editor_helper_protocol_failure", severity="error", reason=str(detail))
            except (RuntimeError, TypeError, ValueError):
                pass

    def _handle_rust_hello(self, payload: Mapping[str, object]) -> None:
        if self.standalone_rust_hello_received:
            self._fail_rust_editor("Mesh Editor repeated its hello handshake.", incompatible=True)
            return
        renderer = str(payload.get("renderer", "") or "")
        edit_backend = str(payload.get("edit_backend", "") or "")
        if renderer != RUST_MESH_RENDERER or edit_backend != RUST_MESH_EDIT_BACKEND:
            self._fail_rust_editor(
                "Mesh Editor provenance does not match the packaged renderer/backend contract.",
                incompatible=True,
            )
            return
        capabilities = payload.get("capabilities", ())
        capability_set = {
            str(value or "").strip()
            for value in capabilities
            if isinstance(value, str)
        } if isinstance(capabilities, (list, tuple)) else set()
        if "embedded_child_window_v1" not in capability_set:
            self._fail_rust_editor(
                "Mesh Editor does not support the required embedded child-window contract.",
                incompatible=True,
            )
            return
        self.standalone_native_host_frame._focus_request_supported = "host_focus_v1" in capability_set
        if (
            self.standalone_native_host_frame._focus_request_supported
            and self.standalone_native_host_frame._editor_visible
            and self.standalone_native_host_frame.isVisible()
            and self.standalone_native_host_frame.hasFocus()
        ):
            self.standalone_native_host_frame._focus_timer.start(0)
        self.standalone_rust_translation_parts_supported = (
            RUST_UI_TRANSLATION_PARTS_CAPABILITY in capability_set
        )
        self.standalone_rust_host_commands_supported = RUST_HOST_CDMW_COMMAND_CAPABILITY in capability_set
        self.standalone_rust_host_edit_commands_supported = RUST_HOST_EDIT_COMMANDS_CAPABILITY in capability_set
        self.standalone_rust_host_panel_commands_supported = RUST_HOST_PANEL_COMMANDS_CAPABILITY in capability_set
        self.standalone_rust_host_output_commands_supported = RUST_HOST_OUTPUT_COMMANDS_CAPABILITY in capability_set
        self.standalone_rust_camera_supported = RUST_HOST_CAMERA_CAPABILITY in capability_set
        self.standalone_rust_view_state_supported = RUST_HOST_VIEW_STATE_CAPABILITY in capability_set
        self.standalone_rust_view_look_supported = RUST_HOST_VIEW_LOOK_CAPABILITY in capability_set
        controls = payload.get("editor_controls", ())
        self.standalone_rust_editor_controls = frozenset(
            str(name) for name in controls if isinstance(name, str)
        ) if RUST_HOST_EDITOR_CONTROLS_CAPABILITY in capability_set and isinstance(controls, (list, tuple)) else frozenset()
        self.standalone_rust_capabilities = tuple(sorted(capability_set))
        self.standalone_rust_highlight_part_supported = RUST_HOST_HIGHLIGHT_PART_CAPABILITY in capability_set
        from cdmw.ui.mesh_editor.blender_bridge_flow import ensure_hub

        try:
            ensure_hub(self)
        except Exception as exc:  # noqa: BLE001 - the optional hub must not stop the editor opening
            self.status_message_requested.emit(f"Blender Bridge hub unavailable: {exc}", True)
        session = self.standalone_rust_authoring_session
        if session is not None and (
            session.hair_start_mode
            or session.shadow_service._session(session.shadow_session_id).hair_state is not None
        ):
            from cdmw.services.mesh_rust_contract import RUST_HAIR_AUTHORING_CAPABILITY

            if RUST_HAIR_AUTHORING_CAPABILITY not in capability_set:
                self._fail_rust_editor(
                    "This hair draft requires an updated Hair-capable Rust helper.",
                    incompatible=True,
                )
                return
        try:
            child_hwnd = int(payload.get("child_hwnd", 0) or 0)
            embedded_parent_hwnd = int(payload.get("embedded_parent_hwnd", 0) or 0)
            process_id = int(self.standalone_rust_process.processId()) if self.standalone_rust_process is not None else 0
        except (RuntimeError, TypeError, ValueError, OverflowError):
            child_hwnd = 0
            embedded_parent_hwnd = 0
            process_id = 0
        host = getattr(self, "standalone_native_host_frame", None)
        attach = getattr(host, "attach_child_window", None)
        if not callable(attach):
            self._fail_rust_editor("CDMW has no embedded Mesh Editor host.", incompatible=True)
            return
        attached, reason = attach(child_hwnd, process_id, embedded_parent_hwnd)
        if not attached:
            self._fail_rust_editor(
                f"Mesh Editor embedding failed: {reason or 'child window was rejected'}.",
                incompatible=True,
            )
            return
        self.standalone_rust_child_hwnd = child_hwnd
        self.standalone_rust_hello_received = True
        # A validated child can still be compiling the driver's first shader
        # pipelines. Keep initialization bounded without treating it as an
        # incompatible protocol or enabling editing before the ready event.
        self.standalone_rust_ready_timer.start(_RUST_RENDERER_READY_TIMEOUT_MS)
        self._set_rust_status("Mesh Editor is preparing its renderer and textures...")
        self._send_rust_message(
            self._rust_host_message(
                "hello",
                request_id=0,
                extra={"host": "cdmw", "status": "accepted"},
            )
        )

    def _shared_preview_settings_changed(self, _values: object = None) -> None:
        """Global preview defaults changed in Settings or Preview Settings: push to editor."""
        if getattr(self, "standalone_rust_ready", False) and self.standalone_rust_process is not None:
            self._send_rust_theme_update(include_preview_settings=True)

    # ----- live texture edits (step 8) --------------------------------------
    def _live_textures(self):
        live = getattr(self, "_live_texture_updates", None)
        if live is None:
            from cdmw.ui.mesh_editor.live_texture_updates import LiveTextureUpdates

            def session_root():
                root = getattr(self, "standalone_rust_session_root", None)
                return Path(root) if root else None

            def send(fields):
                if not self.standalone_rust_ready:
                    return False
                return self._send_rust_message(self._rust_host_message("texture_update", request_id=0, extra=fields))

            live = self._live_texture_updates = LiveTextureUpdates(session_root, send, self)
        return live

    def _show_live_textures(self, textures: object) -> None:
        """The editor said which textures an edit shows on, per part (B item 6): the layers
        the shader combines count, the ones combined when the model opened do not."""

        from cdmw.ui.mesh_editor.tab_rust_editor import _host_panel, _host_textures_panel
        from cdmw.ui.mesh_editor.texture_tools_dock import prewarm_texture_editor_imports
        from cdmw.ui.mesh_editor.textures_panel import shown_live_by_source

        shown = shown_live_by_source(textures)
        dock = _host_textures_panel(self)
        set_shown = getattr(dock, "set_shown_live_textures", None)
        if callable(set_shown):
            set_shown(shown)
        tools = _host_panel(self, "_texture_tools_panel")
        show = getattr(tools, "set_shown_live_sources", None)
        if callable(show):
            show(shown)
        if tools is not None and getattr(tools, "_editor_factory", None) is None:
            prewarm_texture_editor_imports()

    def _live_texture_keeper(self):
        """Keeps this document's texture edits in its draft (step 8, item 3)."""

        keeper = getattr(self, "_live_texture_keeping", None)
        if keeper is None:
            from cdmw.ui.mesh_editor.live_texture_keeping import LiveTextureKeeper

            keeper = self._live_texture_keeping = LiveTextureKeeper(
                self._live_textures(), self._live_texture_draft_root, self)
            keeper.status.connect(self.status_message_requested.emit)
            keeper.kept_changed.connect(self._show_live_texture_kept_text)
        return keeper

    def _pbr_paint_edit_keeper(self):
        """Keeps this document's 3D PBR Paint layers in its draft."""

        keeper = getattr(self, "_pbr_paint_edit_keeping", None)
        if keeper is None:
            from cdmw.ui.mesh_editor.pbr_paint_edit_keeping import PbrPaintEditKeeper

            keeper = self._pbr_paint_edit_keeping = PbrPaintEditKeeper(
                lambda: getattr(self, "standalone_rust_session_root", None), self._live_texture_draft_root, self)
            keeper.status.connect(self.status_message_requested.emit)
            keeper.kept_changed.connect(self._show_pbr_paint_kept_text)
        return keeper

    def _show_pbr_paint_kept_text(self, text: str) -> None:
        from cdmw.ui.mesh_editor.tab_rust_editor import _host_panel

        tools = _host_panel(self, "_texture_tools_panel")
        show = getattr(tools, "set_pbr_paint_kept_text", None)
        if callable(show):
            show(text)
        changed = getattr(self, "texture_edits_changed", None)
        if changed is not None and hasattr(changed, "emit"):
            changed.emit()

    def _handle_rust_pbr_paint_edit_saved(self, payload: Mapping[str, object]) -> None:
        """The helper saved a part's layers (or its baked maps) in the session folder."""

        what = str(payload.get("what", "") or "")
        if what not in ("layers", "baked_cache", "removed"):
            return
        info = getattr(self, "_pbr_paint_edit_info", None)
        if not isinstance(info, dict):
            info = self._pbr_paint_edit_info = {}
        key = str(payload.get("key", "") or "")
        if what == "removed":
            info.pop(key, None)
            raw_part = payload.get("part_index")
            if raw_part is not None:
                try:
                    part_index = int(raw_part)
                except (TypeError, ValueError):
                    part_index = -1
                overrides = getattr(self, "_baked_pbr_overrides", None)
                if isinstance(overrides, dict) and overrides:
                    from cdmw.services.mesh_pbr_paint_output import baked_part_binding
                    _, binding = baked_part_binding(getattr(self, "standalone_controller", None), part_index,
                                                     authoring=getattr(self, "standalone_rust_authoring_session", None))
                    slot = next((i for i, old in overrides.items() if old.owner_part == binding), None) if binding else part_index
                    if slot not in overrides:
                        self._pbr_paint_edit_keeper().removed(key)
                        return
                    prior = overrides.pop(slot)
                    draft_root = self._live_texture_draft_root()
                    if draft_root is not None:
                        from cdmw.services.mesh_pbr_paint_output import save_baked_pbr_overrides

                        try:
                            save_baked_pbr_overrides(draft_root, overrides)
                        except (OSError, ValueError) as exc:
                            overrides[slot] = prior
                            self.status_message_requested.emit(f"Could not remove the baked maps from the draft. {exc}", True)
                            return
                    sync_state = getattr(self, "_sync_state", None)
                    if callable(sync_state):
                        sync_state()
            self._pbr_paint_edit_keeper().removed(key)
            return
        if key:
            info[key] = {name: payload.get(name) for name in (
                "what", "file", "layer_count", "tile_count", "new_tiles", "removed_tiles", "needs_baked_maps")
                if name in payload}
        self._pbr_paint_edit_keeper().saved()

    def _shared_texture_check(self):
        check = getattr(self, "_shared_texture_checking", None)
        if check is None:
            from cdmw.ui.mesh_editor.shared_texture_check import SharedTextureCheck

            check = self._shared_texture_checking = SharedTextureCheck(
                self._new_texture_reference_search, self._texture_archive_entry,
                self._texture_reference_session_id, self._own_model_stems, self)
            check.changed.connect(self._show_shared_texture_result)
        return check

    def _browse_archives(self):
        window = self.window() if callable(getattr(self, "window", None)) else None
        return getattr(window, "archive", None)

    def _new_texture_reference_search(self):
        from cdmw.services.archive_reference_search import ArchiveReferenceSearchController

        archive = self._browse_archives()
        return ArchiveReferenceSearchController(getattr(archive, "archive_catalogue_service", None), self)

    def _texture_reference_session_id(self) -> str:
        bridge = getattr(self._browse_archives(), "archive_remote_bridge", None)
        session = getattr(bridge, "current_session", None)
        return str(getattr(session, "session_id", "") or "") if bool(getattr(bridge, "displays_v2", False)) else ""

    def _texture_archive_entry(self, game_path: str):
        from cdmw.domain.archives.filters import active_archive_entry_for_virtual_path

        key = str(game_path or "").replace("\\", "/").strip().lower()
        candidates = self._archive_texture_indexes()[0].get(key, ())
        return active_archive_entry_for_virtual_path(list(candidates)) if candidates else None

    def _own_model_stems(self) -> tuple[str, ...]:
        """The opened model's files by name: their own sidecars are not "other" files."""

        paths = []
        target = self._current_target_entry()
        if target is not None:
            paths.append(str(getattr(target, "path", "") or ""))
        for context in tuple(getattr(self, "item_set_contexts", ()) or ()):
            for asset in tuple(getattr(context, "assets", ()) or ()):
                paths.append(str(getattr(getattr(asset, "entry", None), "path", "") or ""))
        return tuple(dict.fromkeys(Path(path.replace("\\", "/")).name.split(".", 1)[0].casefold()
                                   for path in paths if path))

    def _show_shared_texture_result(self, game_path: str) -> None:
        from cdmw.ui.mesh_editor.tab_rust_editor import _host_panel

        tools = _host_panel(self, "_texture_tools_panel")
        result = self._shared_texture_check().texture_users_found(game_path)
        show = getattr(tools, "set_sharing_text", None)
        if callable(show) and result is not None:
            show(game_path, result.sharing_notice)
        self._show_pbr_paint_sharing(game_path, result)

    def _handle_rust_pbr_paint_session(self, payload: Mapping[str, object]) -> None:
        """A 3D paint session started: warn about shared UVs and look for other users of
        the textures it writes, before the first stroke lands on them."""

        status_signal = getattr(self, "status_message_requested", None)
        part = str(payload.get("part_name", "") or payload.get("material_name", "") or "this part")
        overlap = payload.get("uv_overlap")
        # What the AI inspection tools report as the current 3D paint session.
        self._pbr_paint_session_info = {
            name: payload.get(name) for name in ("part_index", "part_name", "material_name", "paint_mode",
                                                 "textures", "uv_overlap") if name in payload}
        if isinstance(overlap, Mapping) and int(overlap.get("overlap_texels", 0) or 0) > 0:
            percent = float(overlap.get("overlap_fraction", 0.0) or 0.0) * 100.0
            mirrored = int(overlap.get("mirrored_texels", 0) or 0)
            detail = f", {mirrored} of them by a mirrored island" if mirrored else ""
            message = (f"3D Paint on {part}: {percent:.1f}% of its texels are shared by overlapping "
                       f"UVs{detail}. A stroke there paints every surface that uses them.")
            if status_signal is not None:
                status_signal.emit(message, True)
        live = getattr(self, "_live_texture_updates", None)
        sources = getattr(live, "sources", {}) if live is not None else {}
        watched: dict[str, str] = {}
        for item in tuple(payload.get("textures", ()) or ()):
            if not isinstance(item, Mapping):
                continue
            sha = str(item.get("source_sha256", "") or "").lower()
            if not sha:
                continue
            source = sources.get(sha)
            if source is None and callable(getattr(self, "_restored_live_texture_source", None)):
                source = self._restored_live_texture_source(sha)
            game_path = str(getattr(source, "game_path", "") or "")
            if game_path:
                watched[game_path] = part
        # A new session replaces the textures the previous one watched.
        self._pbr_paint_sharing_paths = watched
        self._pbr_paint_sharing_shown = {}
        if not watched:
            return
        check = self._shared_texture_check()
        for game_path in watched:
            check.search_texture_users(game_path)
            self._show_shared_texture_result(game_path)

    def _show_pbr_paint_sharing(self, game_path: str, result) -> None:
        """Say in the status bar when a texture the 3D painter writes is used elsewhere."""

        watched = getattr(self, "_pbr_paint_sharing_paths", None) or {}
        if game_path not in watched or result is None or not result.other_files:
            return
        notice = result.sharing_notice
        shown = getattr(self, "_pbr_paint_sharing_shown", None)
        if not isinstance(shown, dict):
            shown = self._pbr_paint_sharing_shown = {}
        if not notice or shown.get(game_path) == notice:
            return
        shown[game_path] = notice
        status_signal = getattr(self, "status_message_requested", None)
        if status_signal is not None:
            name = Path(game_path.replace("\\", "/")).name
            status_signal.emit(f"3D Paint on {watched[game_path]} ({name}): {notice}", True)

    def _live_texture_draft_root(self) -> Path | None:
        """The document's draft folder, once it exists on disk (a planned draft is not yet)."""

        from cdmw.core.filesystem import filesystem_path

        manifest = getattr(self, "mesh_editor_draft_manifest_path", None)
        try:
            return Path(manifest).parent if manifest is not None and filesystem_path(manifest).is_file() else None
        except (OSError, TypeError, ValueError):
            return None

    def _show_live_texture_kept_text(self, text: str) -> None:
        from cdmw.ui.mesh_editor.tab_rust_editor import _host_panel

        tools = _host_panel(self, "_texture_tools_panel")
        show = getattr(tools, "set_kept_text", None)
        if callable(show):
            show(text)
        changed = getattr(self, "texture_edits_changed", None)
        if changed is not None and hasattr(changed, "emit"):
            changed.emit()

    def _live_texture_session_id(self) -> str:
        # The document, not one editor session: edits made after Finish still belong to it.
        document_id = getattr(self, "_live_texture_document_id", "")
        if not document_id:
            from uuid import uuid4

            document_id = self._live_texture_document_id = f"mesh-document-{uuid4().hex}"
        return document_id

    def open_texture_in_window(self, texture_id: str) -> None:
        """Open a Textures panel row in the texture tools docked beside the model (step 8)."""

        from PySide6.QtCore import QObject, QThreadPool, Qt
        from PySide6.QtWidgets import QMessageBox

        from cdmw.ui.mesh_editor.tab_rust_editor import _host_panel, _host_textures_panel
        from cdmw.ui.mesh_editor.texture_tools_dock import (
            _PendingTextureOpen,
            _TextureOpenCheckRunnable,
            _TextureOpenCheckSignals,
        )
        from cdmw.ui.texture_workflow.editor_source_binding import texture_editor_open_source_task_label

        dock = _host_textures_panel(self)
        row = dock.texture_row(texture_id) if dock is not None else None
        session_id = self._live_texture_session_id()
        if row is None or not row.decoded_path or (callable(getattr(self, "_hair_session_active", None)) and self._hair_session_active()):
            return
        tools = _host_panel(self, "_texture_tools_panel")
        if tools is None:
            return

        request_id = int(getattr(self, "_texture_open_request_id", 0)) + 1
        self._texture_open_request_id = request_id
        previous_stop = getattr(self, "_texture_open_stop_event", None)
        if previous_stop is not None:
            previous_stop.set()
        stop_event = threading.Event()
        self._texture_open_stop_event = stop_event

        users = tuple(dock.texture_users(texture_id))
        warning_fn = QMessageBox.warning
        captured_warning = (
            warning_fn
            if getattr(warning_fn, "__module__", "") != "PySide6.QtWidgets"
            else None
        )
        pending = _PendingTextureOpen(
            request_id=request_id,
            texture_id=str(texture_id),
            session_id=session_id,
            decoded_path=str(row.decoded_path),
            source_sha256=str(row.source_sha256),
            game_path=str(row.game_path),
            role=str(row.role),
            file_name=str(row.file_name),
            users=users,
            in_renderer=self._texture_shown_live(dock, row),
            tools_generation=int(getattr(tools, "_open_generation", 0)),
            stop_event=stop_event,
            captured_warning=captured_warning,
        )
        status_signal = getattr(self, "status_message_requested", None)
        if status_signal is not None:
            status_signal.emit(
                texture_editor_open_source_task_label(Path(pending.file_name or pending.decoded_path)),
                False,
            )

        signals = getattr(self, "_texture_open_signals", None)
        if signals is None or not shiboken6.isValid(signals):
            signals = _TextureOpenCheckSignals(self if isinstance(self, QObject) else None)
            signals.checked.connect(self._finish_open_texture_in_window, Qt.ConnectionType.QueuedConnection)
            self._texture_open_signals = signals
        QThreadPool.globalInstance().start(_TextureOpenCheckRunnable(pending, signals))

    def _finish_open_texture_in_window(
        self,
        pending: object,
        original: object,
        refused_reason: str,
    ) -> None:
        from PySide6.QtCore import QObject

        from cdmw.services.mesh_live_texture_output import LiveTextureSource
        from cdmw.ui.mesh_editor.tab_rust_editor import _host_panel, _host_textures_panel
        from cdmw.ui.mesh_editor.texture_tools_dock import LiveTextureTarget

        if isinstance(self, QObject) and not shiboken6.isValid(self):
            return
        if pending.request_id != int(getattr(self, "_texture_open_request_id", 0)):
            return
        if pending.stop_event.is_set() or bool(getattr(self, "standalone_rust_closing", False)):
            return
        if pending.session_id != self._live_texture_session_id():
            return
        tools = _host_panel(self, "_texture_tools_panel")
        if tools is None or (isinstance(tools, QObject) and not shiboken6.isValid(tools)):
            return
        if pending.tools_generation != int(getattr(tools, "_open_generation", 0)):
            return
        dock = _host_textures_panel(self)
        if dock is not None and not getattr(dock, "has_session", True):
            return

        if refused_reason:
            status_signal = getattr(self, "status_message_requested", None)
            if status_signal is not None:
                status_signal.emit(refused_reason, True)
            from PySide6.QtWidgets import QMessageBox

            warning_fn = pending.captured_warning or QMessageBox.warning
            parent = self.window() if callable(getattr(self, "window", None)) else None
            warning_fn(parent, "Texture Editor", refused_reason)
            return

        self._live_textures().remember_source(
            pending.source_sha256,
            LiveTextureSource(
                game_path=pending.game_path,
                original=original,
                users=pending.users,
                role=pending.role,
            ),
        )
        row = (
            dock.texture_row(pending.texture_id)
            if dock is not None and callable(getattr(dock, "texture_row", None))
            else None
        )
        in_renderer = (
            self._texture_shown_live(dock, row)
            if (dock is not None and row is not None)
            else pending.in_renderer
        )
        live_updates = getattr(self, "_live_texture_updates", None)
        live_image = live_updates.edited_textures().get(pending.source_sha256.lower()) if live_updates is not None else None
        open_kwargs = {"live_rgba": live_image} if live_image is not None else {}
        try:
            tools.open_target(LiveTextureTarget(
                session_id=pending.session_id,
                source_path=pending.decoded_path,
                source_sha256=pending.source_sha256,
                channel=pending.role,
                display_name=pending.file_name,
                game_path=pending.game_path,
                users=pending.users,
                in_renderer=in_renderer,
            ), **open_kwargs)
        except TypeError:
            tools.open_target(LiveTextureTarget(
                session_id=pending.session_id,
                source_path=pending.decoded_path,
                source_sha256=pending.source_sha256,
                channel=pending.role,
                display_name=pending.file_name,
                game_path=pending.game_path,
                users=pending.users,
                in_renderer=in_renderer,
            ))
        # Which other game files use it, searched in the background (item 5).
        check = self._shared_texture_check()
        check.search_texture_users(pending.game_path)
        self._show_shared_texture_result(pending.game_path)

    @staticmethod
    def _texture_shown_live(dock, row) -> bool:
        # The same file can be a drawn layer on one part and left out on another: an edit
        # shows when any part draws it.
        shown = getattr(dock, "texture_shown_live", None)
        return bool(shown(row.source_sha256)) if callable(shown) else bool(row.in_renderer)

    def _on_texture_window_edit(self, session_id: str, source_sha256: str, image, changed: bool = True) -> None:
        if session_id and session_id == self._live_texture_session_id():
            self._live_textures().push(source_sha256, image, changed=changed)
            self._live_texture_keeper().edited()
            from cdmw.ui.mesh_editor.blender_bridge_flow import forward_texture_edit

            forward_texture_edit(self, source_sha256, image)

    def _live_texture_plan(self, *, include_body: bool = True):
        """What Build Mod writes for the textures edited live, or None when none were.

        ``include_body``: whether the mod holds the body a Fit follows (Include the body)."""

        live = getattr(self, "_live_texture_updates", None)
        edited = live.edited_textures() if live is not None else {}
        keeper = getattr(self, "_live_texture_keeping", None)
        restoring = getattr(keeper, "restoring", False)
        failures = getattr(keeper, "restore_failures", {})
        if not edited and not restoring and not failures:
            return None
        import numpy as np

        from PySide6.QtGui import QImage
        from cdmw.services.mesh_live_texture_output import (
            BLOCKED, UNKNOWN_GAME_FILE_REASON, LiveTextureEdit, LiveTexturePlan,
            LiveTextureStatus, plan_live_texture_outputs,
        )

        edits = []
        unresolved = [LiveTextureStatus(path, BLOCKED, reason=problem)
                      for path, problem in failures.items() if path not in edited]
        if restoring:
            unresolved.append(LiveTextureStatus("Textures", BLOCKED, reason="Wait for the draft textures to load."))
        for source_sha256, image in edited.items():
            source = live.sources.get(source_sha256) or self._restored_live_texture_source(source_sha256)
            if source is None:
                _, path = getattr(keeper, "restored_info", {}).get(source_sha256, ("", ""))
                unresolved.append(LiveTextureStatus(path or source_sha256, BLOCKED,
                                                    reason=UNKNOWN_GAME_FILE_REASON))
                continue
            # QImage shares the immutable revision until modified. Keep its owner
            # alive alongside the read-only array, including through worker handoff.
            pixels = QImage(image)
            if pixels.format() != QImage.Format.Format_RGBA8888:
                pixels = pixels.convertToFormat(QImage.Format.Format_RGBA8888)
            rgba = np.ndarray((pixels.height(), pixels.width(), 4), dtype=np.uint8,
                              buffer=pixels.constBits(), strides=(pixels.bytesPerLine(), 4, 1))
            rgba.setflags(write=False)
            check = getattr(self, "_shared_texture_checking", None)
            shared = check.texture_users_found(source.game_path) if check is not None else None
            edits.append(LiveTextureEdit(
                source_sha256=source_sha256,
                game_path=source.game_path,
                other_files=shared.other_files if shared is not None else (),
                original=source.original,
                rgba=rgba, pixel_owner=pixels,
                users=source.users,
            ))
        plan = plan_live_texture_outputs(edits, self._archive_texture_indexes()[0],
                                         parts_in_build=self._parts_in_build(include_body=include_body))
        return LiveTexturePlan(plan.statuses + tuple(unresolved))

    def _handle_rust_pbr_paint_apply(self, payload: Mapping[str, object]) -> None:
        from PIL import Image
        from PySide6.QtGui import QImage
        import numpy as np

        from cdmw.services.mesh_pbr_paint_output import BakedPbrMaterialOverride, save_baked_pbr_overrides
        from cdmw.ui.mesh_editor.shared_history_routing import texture_history_changed
        from cdmw.ui.mesh_editor.tab_rust_editor import _host_panel

        session = getattr(self, "standalone_rust_authoring_session", None)
        session_root = getattr(session, "root", None)
        if session_root is None and getattr(session, "manifest_path", None) is not None:
            session_root = Path(session.manifest_path).parent
        if session_root is None:
            return
        root = Path(session_root)
        apply_mode = str(payload.get("apply_mode", "") or "")
        status_signal = getattr(self, "status_message_requested", None)

        if apply_mode == "direct_textures":
            live = self._live_textures()
            session_id = self._live_texture_session_id()
            tools = _host_panel(self, "_texture_tools_panel")
            label = str(payload.get("label", "") or "3D Paint Stroke")
            updated_count = 0
            for item in tuple(payload.get("textures", ()) or ()):
                if not isinstance(item, Mapping):
                    continue
                sha = str(item.get("source_sha256", "") or "").lower()
                rel = str(item.get("file", "") or "")
                png_path = root / rel
                if not sha or not rel or not png_path.is_file():
                    continue
                try:
                    with Image.open(png_path) as raw:
                        img = raw.convert("RGBA")
                        source = live.sources.get(sha) or self._restored_live_texture_source(sha)
                        original = getattr(source, "original", None) if source is not None else None
                        if original is not None and (img.width, img.height) != (original.width, original.height):
                            img = img.resize((original.width, original.height), Image.Resampling.LANCZOS)
                        arr = np.ascontiguousarray(np.asarray(img, dtype=np.uint8))
                finally:
                    try:
                        png_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                h, w = int(arr.shape[0]), int(arr.shape[1])
                qimg = QImage(arr.data, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
                live.push(sha, qimg, changed=True, send_to_renderer=False)
                try:
                    from cdmw.ui.mesh_editor.blender_bridge_flow import forward_texture_edit

                    forward_texture_edit(self, sha, qimg)
                except Exception:
                    pass
                self._live_texture_keeper().edited()
                if tools is not None and callable(getattr(tools, "sync_external_texture_edit", None)):
                    tools.sync_external_texture_edit(session_id, sha, arr, label=label)
                updated_count += 1
            if updated_count:
                texture_history_changed(self)
                if not bool(payload.get("auto_sync", False)) and status_signal is not None:
                    status_signal.emit(f"Applied {updated_count} painted texture(s) to mesh session.", False)
        elif apply_mode == "baked_plain_pbr":
            files = payload.get("files")
            if not isinstance(files, Mapping):
                return
            consumed_files: list[Path] = []

            def _load_opt(key: str):
                rel = str(files.get(key, "") or "")
                if not rel:
                    return None
                candidate = root / rel
                if not candidate.is_file():
                    return None
                consumed_files.append(candidate)
                with Image.open(candidate) as raw:
                    return np.ascontiguousarray(np.asarray(raw.convert("RGBA"), dtype=np.uint8))

            try:
                base = _load_opt("base_color")
                mat = _load_opt("material")
                if base is None or mat is None:
                    return
                normal = _load_opt("normal")
                emissive = _load_opt("emissive")
            finally:
                for candidate in consumed_files:
                    try:
                        candidate.unlink(missing_ok=True)
                    except OSError:
                        pass
            part_index = int(payload.get("part_index", 0) or 0)
            from cdmw.services.mesh_pbr_paint_output import baked_part_binding
            owner, binding = baked_part_binding(getattr(self, "standalone_controller", None), part_index,
                                                 authoring=session)
            override = BakedPbrMaterialOverride(
                part_index=part_index, owner_id=owner, owner_part=binding,
                part_name=str(payload.get("part_name", "") or ""),
                material_name=str(payload.get("material_name", "") or ""),
                resolution=int(payload.get("resolution", base.shape[1]) or base.shape[1]),
                base_color_rgba=base,
                material_rgba=mat,
                normal_rgba=normal,
                emissive_rgba=emissive,
                has_cutout_alpha=bool(payload.get("has_cutout_alpha", False)),
                normal_y_inverted=bool(payload.get("normal_y_inverted", False)),
            )
            overrides = getattr(self, "_baked_pbr_overrides", None)
            if not isinstance(overrides, dict):
                overrides = {}
                self._baked_pbr_overrides = overrides
            if binding:
                # Reordering a set must not displace another file's paint.
                for old_index, old in tuple(overrides.items()):
                    if old.owner_part == binding:
                        del overrides[old_index]
                    elif old_index == part_index:
                        slot = max(part_index, *overrides) + 1
                        overrides[slot] = replace(overrides.pop(old_index), part_index=slot)
            overrides[part_index] = override
            draft_root = self._live_texture_draft_root()
            if draft_root is not None:
                try:
                    save_baked_pbr_overrides(draft_root, overrides)
                except (OSError, ValueError) as exc:
                    if status_signal is not None:
                        status_signal.emit(f"Paint is still open. Could not save the baked maps. {exc}", True)
                    return
            if status_signal is not None:
                part_label = override.part_name or override.material_name or f"Part {part_index + 1}"
                status_signal.emit(f"Applied baked Plain PBR material for {part_label}.", False)

        sync_state = getattr(self, "_sync_state", None)
        if callable(sync_state):
            sync_state()
        if apply_mode == "baked_plain_pbr" or apply_mode == "direct_textures":
            self._pbr_paint_last_apply = {"apply_mode": apply_mode,
                                          "part_index": int(payload.get("part_index", 0) or 0)}
        if bool(payload.get("open_build_mod", False)):
            QTimer.singleShot(0, self, self._start_mesh_mod_build_requested)

    def _baked_pbr_plan(self, entry=None, *, include_body: bool = True):
        overrides = getattr(self, "_baked_pbr_overrides", None) or {}
        if not overrides:
            return None
        target = entry if entry is not None else self._current_target_entry()
        if target is None:
            return None
        from cdmw.services.mesh_pbr_paint_output import material_file_reader, plan_baked_pbr_material_outputs

        combined = dict(self._archive_texture_indexes()[0])
        sidecars = self._archive_sidecar_indexes()[0]
        if sidecars:
            for key, items in sidecars.items():
                combined.setdefault(key, items)
        from cdmw.services.mesh_pbr_paint_output import plan_baked_set
        batch = plan_baked_set(getattr(self, "standalone_controller", None), overrides, combined,
                               include_body=include_body)
        if batch is not None:
            return batch
        return plan_baked_pbr_material_outputs(
            target,
            overrides,
            combined,
            read_entry=material_file_reader(getattr(self, "standalone_controller", None)),
            parts_in_build=self._parts_in_build(include_body=include_body),
        )

    def _parts_in_build(self, *, include_body: bool = True) -> tuple[str, ...] | None:
        """The parts Build Mod writes (deleted parts are gone from the working mesh, parts
        whose Include is off are left out, and so is the body a Fit follows unless
        ``include_body``), or None when they cannot be read: then no texture is left out."""

        from contextlib import nullcontext

        from cdmw.services.mesh_live_texture_output import parts_in_build

        controller = getattr(self, "standalone_controller", None)
        try:
            service, session_id = controller.mesh_service, controller.active_session_id
            mesh = service.working_mesh(session_id)
            session_of = getattr(service, "_session", None)
            session = session_of(session_id) if callable(session_of) else None
            lock = getattr(session, "export_lock", None)
            with lock if lock is not None else nullcontext():
                context = getattr(session, "archive_refit_context", None)
                replacement = getattr(session, "replacement_state", None)
            body = ()
            if not include_body:
                from cdmw.services.mesh_archive_refit import archive_refit_body_assets

                morph = getattr(service, "cached_morph_state", None)
                body = tuple(index for asset in archive_refit_body_assets(
                    context, morph(session_id) if callable(morph) else None) for index in asset.part_indices)
            return parts_in_build(mesh, context, replacement, left_out_parts=body)
        except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
            return None

    def _restored_live_texture_source(self, source_sha256: str):
        """What Build Mod needs about an edit restored from the draft whose texture was not
        opened since: read from the Textures panel's row of the same texture."""

        from cdmw.domain.textures.original_output import TextureOutputRefused, check_texture_editable
        from cdmw.services.mesh_live_texture_output import LiveTextureSource
        from cdmw.ui.mesh_editor.tab_rust_editor import _host_textures_panel

        dock = _host_textures_panel(self)
        rows = getattr(dock, "texture_rows", None)
        for row in (rows() if callable(rows) else ()):
            if str(row.source_sha256).lower() == str(source_sha256).lower() and row.decoded_path:
                try:
                    original = check_texture_editable(Path(row.decoded_path))
                except TextureOutputRefused:
                    return None
                source = LiveTextureSource(game_path=row.game_path, original=original,
                                           users=dock.texture_users(row.texture_id), role=row.role)
                self._live_textures().remember_source(source_sha256, source)
                return source
        return None

    def highlight_part_in_view(self, part_index: int | None) -> bool:
        """Light one part up in the 3D view, as pointing at its row in the editor's Parts
        list does; None (or a negative number) ends it. The Textures panel calls this
        while the pointer is over a part or one of its textures. Nothing is selected.

        Sent only when the part changes, and only to a ready editor whose hello said it
        takes the message: an editor that does not know it would end its session."""

        part = int(part_index) if part_index is not None and int(part_index) >= 0 else None
        if part == self.standalone_rust_highlighted_part:
            return False
        if not (self.standalone_rust_ready and self.standalone_rust_highlight_part_supported):
            return False
        if not self._send_rust_message(self._rust_host_message(
                "highlight_part", request_id=0, extra={"index": part})):
            return False
        self.standalone_rust_highlighted_part = part
        return True

    def set_camera_in_view(self, values: Mapping[str, object]) -> bool:
        """Ask a ready editor that takes it to set its camera (``set_camera``); it answers with
        a ``camera`` event, kept in ``standalone_rust_camera``. Empty values only ask."""

        if not (self.standalone_rust_ready and getattr(self, "standalone_rust_camera_supported", False)):
            return False
        self.standalone_rust_camera = None
        return bool(self._send_rust_message(self._rust_host_message(
            "set_camera", request_id=0, extra=dict(values))))

    def set_view_state_in_view(self, values: Mapping[str, object]) -> bool:
        """Ask a ready editor that takes it to change how it shows and selects
        (``set_view_state``); it answers with a ``view_state`` event, kept in
        ``standalone_rust_view_state``. Empty values only ask."""

        if not (self.standalone_rust_ready and getattr(self, "standalone_rust_view_state_supported", False)):
            return False
        self.standalone_rust_view_state = None
        return bool(self._send_rust_message(self._rust_host_message(
            "set_view_state", request_id=0, extra=dict(values))))

    def send_editor_control(self, control: str, arguments: Mapping[str, object]) -> int:
        """Use one of the editor's own controls by name (``editor_control``); returns the token
        its answer carries, or 0 when this editor does not take that control."""

        from cdmw.ui.mesh_editor.editor_controls import send_editor_control

        return send_editor_control(self, control, arguments)

    def push_live_texture(self, source_sha256: str, image) -> int:
        """Show an edited texture on the model now; returns the edit's revision."""

        return self._live_textures().push(source_sha256, image)

    def _handle_rust_ready(self, _payload: Mapping[str, object]) -> None:
        if not self.standalone_rust_hello_received:
            self._fail_rust_editor("Mesh Editor became ready before hello.", incompatible=True)
            return
        self.standalone_rust_ready_timer.stop()
        self.standalone_rust_ready = True
        live = getattr(self, "_live_texture_updates", None)
        if live is not None:
            live.reapply()
            live.flush()  # edits made while the editor was starting (step 8)
        # A reopened draft's kept 3D PBR Paint layers, before the first paint session.
        self._pbr_paint_edit_keeper().seed()
        self._release_background_warmups()
        self._query_deferred_rust_morph_state()
        self._start_rust_save_status_watch()
        from cdmw.ui.mesh_editor.refit_extensions_flow import push_on_ready

        push_on_ready(self)  # a batch that kept running while the editor reopened
        from cdmw.ui.mesh_editor.tattoo_flow import start_pending_tattoos

        start_pending_tattoos(self)
        from cdmw.ui.mesh_editor.blender_bridge_flow import deliver_pending_hub_return_on_ready

        hub_handoff = deliver_pending_hub_return_on_ready(self)
        became_ready = getattr(self, "became_ready", None)  # the live-edit component's signal
        if became_ready is not None and hasattr(became_ready, "emit"):
            became_ready.emit()
        self._send_rust_theme_update()
        if not getattr(self, "_shared_preview_settings_connected", False):
            from cdmw.ui.preview.preview_settings_hub import preview_settings_hub

            hub = preview_settings_hub()
            if hub is not None:
                hub.changed.connect(self._shared_preview_settings_changed)
                self._shared_preview_settings_connected = True
        host = getattr(self, "standalone_native_host_frame", None)
        show_editor = getattr(host, "show_editor", None)
        if callable(show_editor):
            show_editor()
        simplified_parts, material_parts = getattr(
            self.standalone_rust_authoring_session,
            "material_synthesis_budget_parts",
            (0, 0),
        )
        coverage = getattr(self.standalone_rust_authoring_session, "texture_coverage", None) or {}
        untextured = len(tuple(coverage.get("untextured_parts", ()) or ()))
        if self.standalone_rust_texture_unavailable_reason:
            self._set_rust_status(
                "Mesh Editor will use an untextured neutral surface: "
                f"{self.standalone_rust_texture_unavailable_reason}",
                error=True,
            )
        elif untextured and coverage.get("textured_part_count"):
            # Textured by either route, except these: name them, not the whole mesh.
            from cdmw.services.mesh_rust_authoring import untextured_part_names

            self._set_rust_status(
                f"Mesh Editor is ready. {untextured} of {int(coverage.get('part_count', 0) or 0)} parts have "
                f"no readable textures and use an untextured neutral surface: {untextured_part_names(coverage)}",
                error=True,
            )
        elif simplified_parts:
            self._set_rust_status(
                f"Mesh Editor is ready. {simplified_parts} of {material_parts} parts use simplified "
                "materials to stay within the 768 MiB texture limit.",
                error=True,
            )
        elif not hub_handoff:
            self._set_rust_status(
                "Mesh Editor is ready. Changes remain isolated until Finish Edit Mesh."
            )
        broken_lods = self._broken_lod_warning()
        if broken_lods:
            self._set_rust_status(broken_lods, error=True)
        self._sync_mesh_editor_backend_controls(has_active_session=True)

    def _broken_lod_warning(self) -> str:
        """Said when a mesh opens whose lower LODs an old CDMW version broke; empty otherwise."""
        from cdmw.services.mesh_lod_output import broken_lod_parts

        authoring = self.standalone_rust_authoring_session
        try:
            session = authoring.shadow_service._session(authoring.shadow_session_id)
        except (AttributeError, KeyError, RuntimeError):
            return ""
        names = broken_lod_parts(session)
        if not names:
            return ""
        shown = ", ".join(names[:3]) + (f" (+{len(names) - 3})" if len(names) > 3 else "")
        return self.tr(
            "An older CDMW version broke the lower LODs of these parts, so they fall apart in the distance: "
            "{parts}. Finish Edit Mesh, then Build Mod to rebuild them from the full model."
        ).format(parts=shown)

    def _start_next_rust_protocol_worker(self) -> None:
        if getattr(self, "_archive_refit_picker_active", False):
            return
        if self.standalone_rust_protocol_thread is not None or not self.standalone_rust_protocol_queue:
            return
        session = self.standalone_rust_authoring_session
        if session is None or self.standalone_rust_closing:
            self.standalone_rust_protocol_queue.clear()
            return
        event = self.standalone_rust_protocol_queue.pop(0)
        from cdmw.ui.mesh_editor.shared_history_routing import route_history_step

        event = route_history_step(self, event)
        preparation_error = str(event.get("_hair_preparation_error", ""))
        if (event.get("command") == "hair_begin"
                and not dict(event.get("arguments") or {}).get("_hair_context_ready")):
            from cdmw.ui.mesh_editor.hair_flow import begin_hair_context
            try:
                begin_hair_context(self, session, event)
                return
            except Exception as exc:
                preparation_error = str(exc) or type(exc).__name__
        elif event.get("command") == "hair_begin" and dict(event.get("arguments") or {}).get("change_references"):
            from cdmw.ui.mesh_editor.hair_flow import prepare_hair_event
            self._archive_refit_picker_active = True
            try:
                event = prepare_hair_event(self, session, event)
            except Exception as exc:
                preparation_error = str(exc) or type(exc).__name__
            finally:
                self._archive_refit_picker_active = False
            if self.standalone_rust_authoring_session is not session or self.standalone_rust_closing:
                QTimer.singleShot(0, self._start_next_rust_protocol_worker)
                return
        if event.get("command") == "hair_texture":
            from cdmw.ui.mesh_editor.hair_flow import hair_dds_path
            self._archive_refit_picker_active = True
            try:
                path = hair_dds_path(self, event)
            except ValueError as exc:
                path, preparation_error = "", str(exc)
            finally:
                self._archive_refit_picker_active = False
            if self.standalone_rust_authoring_session is not session or self.standalone_rust_closing:
                QTimer.singleShot(0, self._start_next_rust_protocol_worker)
                return
            if not path:
                # The worker answers with the session's state, as for every other cancelled picker.
                # A bare refusal has none, which the editor takes for a protocol failure and closes.
                preparation_error = preparation_error or "DDS selection cancelled."
            else:
                event = {**event, "arguments": {**dict(event.get("arguments") or {}), "_dds_path": path}}
        if str(event.get("command", "")).startswith("blender_bridge_") or dict(event.get("arguments") or {}).get(
                "blender_bridge_token"):
            from cdmw.ui.mesh_editor.blender_bridge_flow import prepare_blender_bridge_event
            self._archive_refit_picker_active = True
            try:
                event = prepare_blender_bridge_event(self, session, event)
            except Exception as exc:
                preparation_error = str(exc) or type(exc).__name__
            finally:
                self._archive_refit_picker_active = False
            if self.standalone_rust_authoring_session is not session or self.standalone_rust_closing:
                QTimer.singleShot(0, self._start_next_rust_protocol_worker)
                return
        if event.get("command") in {
            "export_mesh", "export_free_edit", "blender_bridge_edit", "blender_bridge_update_blender",
        }:
            from cdmw.services.settings_service import read_mesh_export_texture_limit

            args = dict(event.get("arguments") or {})
            args["texture_max_dimension"] = read_mesh_export_texture_limit(getattr(self, "settings", None))
            if event.get("command") == "export_mesh":
                from cdmw.ui.mesh_editor.blender_bridge_flow import archive_source_for

                args["_archive_source"] = archive_source_for(self)
            event = {**event, "arguments": args}
        if not preparation_error and event.get("command") in {"replacement_choose", "replacement_apply", "replacement_pick_existing_material", "replacement_clear_existing_material", "hair_import_custom", "replacement_include", "replacement_combine", "replacement_islands", "replacement_cloth", "replacement_guides", "replacement_weapon_collisions", "replacement_collision_volumes", "replacement_jiggle", "replacement_physics_profile", "replacement_translucency", "replacement_emission", "replacement_shader_controls", "replacement_material_colours"}:
            from cdmw.ui.mesh_editor.replacement_flow import prepare_replacement_event
            self._archive_refit_picker_active = True
            try:
                event = prepare_replacement_event(self, session, event)
            except Exception as exc:
                preparation_error = str(exc) or type(exc).__name__
            finally:
                self._archive_refit_picker_active = False
            if self.standalone_rust_authoring_session is not session or self.standalone_rust_closing:
                QTimer.singleShot(0, self._start_next_rust_protocol_worker)
                return
        from cdmw.ui.mesh_editor.rig_archive_flow import picks_rig_archive_file
        if picks_rig_archive_file(event):
            from cdmw.ui.mesh_editor.rig_archive_flow import prepare_rig_archive_event
            self._archive_refit_picker_active = True
            try:
                event = prepare_rig_archive_event(self, session, event)
            except Exception as exc:
                preparation_error = str(exc) or type(exc).__name__
            finally:
                self._archive_refit_picker_active = False
            if self.standalone_rust_authoring_session is not session or self.standalone_rust_closing:
                QTimer.singleShot(0, self._start_next_rust_protocol_worker)
                return
        if event.get("command") == "refit_choose_archive":
            from cdmw.ui.mesh_editor.archive_refit_flow import prepare_archive_refit_event
            self._archive_refit_picker_active = True
            try:
                event = prepare_archive_refit_event(self, session, event)
            except Exception as exc:
                preparation_error = str(exc) or type(exc).__name__
            finally:
                self._archive_refit_picker_active = False
            if (
                self.standalone_rust_authoring_session is not session
                or self.standalone_rust_closing
            ):
                QTimer.singleShot(0, self._start_next_rust_protocol_worker)
                return
        if event.get("command") in {"refit_port_outfit", "refit_batch"}:
            from cdmw.ui.mesh_editor.refit_extensions_flow import prepare_refit_extension_event
            try:
                event = prepare_refit_extension_event(self, session, event)
            except Exception as exc:
                preparation_error = str(exc) or type(exc).__name__
            if self.standalone_rust_authoring_session is not session or self.standalone_rust_closing:
                QTimer.singleShot(0, self._start_next_rust_protocol_worker)
                return
        if event.get("command") == "refit_fit_to_body":
            from cdmw.ui.mesh_editor.refit_reference_preparation import prepare_refit_fit_event
            try:
                event = prepare_refit_fit_event(self, session, event)
            except Exception as exc:
                preparation_error = str(exc) or type(exc).__name__
        if event.get("command") == "cloth_collision_input" and dict(event.get("arguments") or {}).get("source") == "archive":
            from cdmw.ui.mesh_editor.cloth_collision_flow import prepare_cloth_collision_event
            self._archive_refit_picker_active = True
            try:
                event = prepare_cloth_collision_event(self, session, event)
            except Exception as exc:
                preparation_error = str(exc) or type(exc).__name__
            finally:
                self._archive_refit_picker_active = False
            if self.standalone_rust_authoring_session is not session or self.standalone_rust_closing:
                QTimer.singleShot(0, self._start_next_rust_protocol_worker)
                return
        self.standalone_rust_protocol_request_id += 1
        worker_request_id = self.standalone_rust_protocol_request_id
        worker_type = getattr(
            import_module("cdmw.workers.mesh_rust_editor_workers"),
            "MeshRustProtocolWorker",
        )
        worker = worker_type(
            worker_request_id, session, event, preparation_error=preparation_error,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(self._handle_rust_protocol_completed)
        if hasattr(worker, "progress"):
            worker.progress.connect(self._handle_rust_protocol_progress)
        worker.error.connect(self._handle_rust_protocol_worker_error)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(
            lambda current=thread: self._handle_rust_protocol_thread_finished(current)
        )
        thread.finished.connect(thread.deleteLater)
        self.standalone_rust_protocol_worker = worker
        self.standalone_rust_protocol_thread = thread
        self.standalone_rust_active_event = event
        if ("_texture_context" in (event.get("arguments") or {})
                or event.get("command") in {"undo", "redo"}):
            from cdmw.ui.mesh_editor.blender_bridge_flow import hold_texture_edits

            self._release_texture_edits = hold_texture_edits(self)
        self.standalone_rust_protocol_status = None
        if event.get("event") != "vertex_inspect":
            if str(event.get("event") or "").strip().lower() in {
                "command_request",
                "transaction_request",
                "finish_request",
            }:
                try:
                    current_rev = int(
                        session.shadow_service.session_view(session.shadow_session_id).revision
                    )
                except Exception:
                    current_rev = int(event.get("base_revision", -1) or -1)
                retry = dict(event)
                if "_texture_context" in (event.get("arguments") or {}):
                    # The next attempt captures fresh pixels and source hashes.
                    retry["arguments"] = {k: v for k, v in event["arguments"].items() if k != "_texture_context"}
                self.standalone_rust_last_retryable_event = (retry, current_rev)
            self._start_rust_protocol_progress_watch(event)
            self._set_rust_status(self._rust_busy_message(event))
            hold_warmups = getattr(self, "_hold_warmups_for_editor_command", None)
            if callable(hold_warmups):
                hold_warmups()
        thread.start()

    def _set_rust_operation_recovery_buttons(
        self, *, show_cancel: bool = False, show_retry: bool = False
    ) -> None:
        cancel_btn = getattr(self, "standalone_cancel_operation_button", None)
        if cancel_btn is not None:
            cancel_btn.setVisible(bool(show_cancel))
        retry_btn = getattr(self, "standalone_retry_operation_button", None)
        if retry_btn is not None:
            retry_btn.setVisible(bool(show_retry))

    def _rust_storage_context(self, event: Mapping[str, object]) -> object:
        args = event.get("arguments")
        target = None
        if isinstance(args, Mapping):
            target = (
                args.get("source_path")
                or args.get("_replacement_path")
                or args.get("_export_path")
                or args.get("target_path")
            )
        candidates = (
            target,
            getattr(self, "standalone_rust_session_root", None),
            tempfile.gettempdir(),
        )
        primary_info = None
        for candidate in candidates:
            if not candidate:
                continue
            info = describe_storage_location(candidate)
            if info is None:
                continue
            if primary_info is None:
                primary_info = info
            if getattr(info, "is_slow_or_external", False):
                return info
        return primary_info if primary_info is not None else describe_storage_location(None)

    def _start_rust_protocol_progress_watch(self, event: Mapping[str, object]) -> None:
        self.standalone_rust_protocol_started_at = time.perf_counter()
        self.standalone_rust_protocol_last_progress = None
        self.standalone_rust_protocol_storage_info = self._rust_storage_context(event)
        self._set_rust_operation_recovery_buttons(show_cancel=False, show_retry=False)
        timer = getattr(self, "standalone_rust_protocol_progress_timer", None)
        if timer is not None:
            timer.start()

    def _stop_rust_protocol_progress_watch(self, *, show_retry: bool = False) -> None:
        timer = getattr(self, "standalone_rust_protocol_progress_timer", None)
        if timer is not None:
            timer.stop()
        self.standalone_rust_protocol_started_at = 0.0
        self.standalone_rust_protocol_last_progress = None
        self._set_rust_operation_recovery_buttons(show_cancel=False, show_retry=show_retry)

    def _handle_rust_protocol_progress(
        self, worker_request_id: int, progress_event: object
    ) -> None:
        if int(worker_request_id) != int(getattr(self, "standalone_rust_protocol_request_id", 0) or 0):
            return
        self.standalone_rust_protocol_last_progress = progress_event
        self._update_rust_protocol_progress_notice()

    def _update_rust_protocol_progress_notice(self) -> None:
        started_at = float(getattr(self, "standalone_rust_protocol_started_at", 0.0) or 0.0)
        if started_at <= 0.0 or getattr(self, "standalone_rust_protocol_worker", None) is None:
            self._stop_rust_protocol_progress_watch()
            return
        elapsed = max(0.0, time.perf_counter() - started_at)
        if elapsed < SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS:
            return
        self._set_rust_operation_recovery_buttons(show_cancel=True, show_retry=False)
        last_progress = getattr(self, "standalone_rust_protocol_last_progress", None)
        storage_info = getattr(self, "standalone_rust_protocol_storage_info", None)
        message = format_helper_progress_message(
            last_progress,
            storage_info=storage_info,
            elapsed_seconds=elapsed,
        )
        self._set_rust_status(message, show_host_error=False)

    def _cancel_active_rust_protocol_operation(self) -> None:
        worker = getattr(self, "standalone_rust_protocol_worker", None)
        if worker is None:
            return
        try:
            worker.stop()
        except Exception:
            pass
        retryable = getattr(self, "standalone_rust_last_retryable_event", None) is not None
        self._stop_rust_protocol_progress_watch(show_retry=retryable)
        self._set_rust_status("Operation cancelled.", show_host_error=False)

    def _retry_last_rust_protocol_operation(self) -> None:
        self._set_rust_operation_recovery_buttons(show_cancel=False, show_retry=False)
        saved = getattr(self, "standalone_rust_last_retryable_event", None)
        session = getattr(self, "standalone_rust_authoring_session", None)
        if (
            saved is None
            or session is None
            or getattr(session, "closed", True)
            or bool(getattr(self, "standalone_rust_closing", False))
            or getattr(self, "standalone_rust_protocol_worker", None) is not None
        ):
            return
        saved_event, saved_revision = saved
        try:
            current_rev = int(
                session.shadow_service.session_view(session.shadow_session_id).revision
            )
        except Exception:
            return
        if current_rev != int(saved_revision):
            return
        self.standalone_rust_protocol_queue.append(dict(saved_event))
        self._start_next_rust_protocol_worker()

    @staticmethod
    def _rust_busy_message(event: Mapping[str, object]) -> str:
        event_name = str(event.get("event", "") or "")
        if event_name == "finish_request":
            return "Validating and finishing the isolated Mesh Editor session..."
        if event_name == "transaction_request":
            return "Recording Mesh Editor gesture..."
        if event_name == "cancel":
            return "Cancelling Mesh Editor..."
        command = str(event.get("command", "") or "")
        # Inspector material panels share the replacement_ prefix; it is not an import.
        if command.startswith("replacement_") and command not in {"replacement_choose", "replacement_apply"}:
            command = command.removeprefix("replacement_")
        command = command.replace("_", " ").strip()
        return f"Applying Mesh Editor {command or 'command'}..."

    def _handle_rust_protocol_completed(
        self,
        worker_request_id: int,
        _client_request_id: int,
        response: dict[str, object],
        finish_accepted: bool,
    ) -> None:
        if worker_request_id != self.standalone_rust_protocol_request_id:
            return
        active_event = dict(self.standalone_rust_active_event or {})
        if self.standalone_rust_closing and not finish_accepted and active_event.get("event") != "cancel":
            return
        if active_event.get("event") == "vertex_inspect":
            if not self.standalone_rust_closing and not self.standalone_rust_protocol_worker._stop_event.is_set():
                self._send_rust_message(response)
            return
        cancelled = active_event.get("event") == "cancel"
        # Finish and Cancel have already disposed the shadow. Record their
        # outcome before replying, since the helper may exit as soon as it reads it.
        if finish_accepted:
            self.standalone_rust_finish_accepted = True
            self.standalone_rust_ready = False
        elif cancelled:
            self.standalone_rust_closing = True
        self._send_rust_message(response)
        from cdmw.ui.mesh_editor.shared_history_routing import follow_reply

        follow_reply(self)
        from cdmw.ui.mesh_editor.blender_bridge_flow import after_command

        after_command(self, active_event, response)
        from cdmw.ui.mesh_editor.refit_extensions_flow import after_command as after_refit_extension_command

        after_refit_extension_command(self, active_event)
        if finish_accepted:
            self._refresh_after_rust_finish(response)
            if self.standalone_rust_process is not None:
                self.standalone_rust_finish_timer.start(_RUST_FINISH_EXIT_TIMEOUT_MS)
        elif cancelled:
            failure = str(getattr(self, "standalone_rust_cancel_failure", "") or "")
            self.standalone_rust_cancel_failure = ""
            if failure:
                self._publish_rust_protocol_status(failure, error=True)
            else:
                self._publish_rust_protocol_status("Mesh Editor cancelled; CDMW mesh unchanged.")
            self._stop_rust_editor_process()
        else:
            hair_status = getattr(self, "hair_entry_status", None)
            if hair_status is not None:
                from cdmw.ui.mesh_editor.hair_flow import (
                    cancel_hair_entry_status_auto_clear,
                    clear_hair_entry_status,
                )

                session = self.standalone_rust_authoring_session
                hair_active = (
                    active_event.get("event") == "transaction_request"
                    and session is not None
                    and not session.closed
                    and session.shadow_service._session(session.shadow_session_id).hair_state is not None
                )
                if active_event.get("command") == "hair_begin" or hair_active:
                    cancel_hair_entry_status_auto_clear(self)
                    hair_status.setText("Ready — select visible hair to begin editing.")
                elif hair_status.text() and (
                    session is None
                    or session.closed
                    or session.shadow_service._session(session.shadow_session_id).hair_state is None
                ):
                    clear_hair_entry_status(self)
            self._refresh_textures_panel_availability()
            payload = response.get("payload", {})
            result = payload.get("result", {}) if isinstance(payload, dict) else {}
            if isinstance(result, dict) and result.get("hair_texture_source"):
                from cdmw.ui.mesh_editor.hair_flow import open_hair_texture_source
                open_hair_texture_source(self, result["hair_texture_source"])
            warning = str(result.get("appearance_warning") or "") if isinstance(result, dict) else ""
            stall = dict(last_native_mesh_core_job_stall() or {})
            if bool(stall.get("recoverable_stall")):
                stall_message = format_helper_stall_message(
                    stage=str(stall.get("stalled_stage") or ""),
                    stall_kind=str(stall.get("stall_kind") or "inactivity"),
                    elapsed_seconds=float(stall.get("elapsed_seconds") or 0.0),
                    storage_info=getattr(self, "standalone_rust_protocol_storage_info", None),
                )
                self._stop_rust_protocol_progress_watch(
                    show_retry=(getattr(self, "standalone_rust_last_retryable_event", None) is not None)
                )
                self._publish_rust_protocol_status(stall_message, error=True)
            else:
                self._stop_rust_protocol_progress_watch(show_retry=False)
                self._publish_rust_protocol_status(warning or "Mesh Editor command completed.")

    def _handle_rust_protocol_worker_error(
        self,
        worker_request_id: int,
        client_request_id: int,
        _event: str,
        message: str,
        recovery: dict[str, object],
    ) -> None:
        if worker_request_id != self.standalone_rust_protocol_request_id:
            return
        # Which request was refused, and why: AI connections answer with it.
        self.standalone_rust_last_refusal = (int(client_request_id or 0), str(message))
        request = dict(self.standalone_rust_active_event or {})
        if request.get("command") == "replacement_choose":
            seq = (request.get("arguments") or {}).get("_bridge_seq")
            bridge = getattr(self.standalone_rust_authoring_session, "blender_bridge", None)
            if seq is not None and bridge is not None:
                bridge.replacement_choice_failed(seq)
        if self.standalone_rust_closing and request.get("event") not in {"finish_request", "cancel"}:
            return
        if request.get("event") == "vertex_inspect":
            if not self.standalone_rust_closing:
                self._send_rust_error_response(request, message)
            return
        is_stall = bool(isinstance(recovery, Mapping) and recovery.get("recoverable_stall"))
        stall_message = (
            format_helper_stall_message(
                stage=str(recovery.get("stalled_stage") or ""),
                stall_kind=str(recovery.get("stall_kind") or "inactivity"),
                elapsed_seconds=float(recovery.get("elapsed_seconds") or 0.0),
                storage_info=getattr(self, "standalone_rust_protocol_storage_info", None),
            )
            if is_stall
            else ""
        )
        display_message = stall_message if is_stall else message
        self._send_rust_error_response(request, display_message, recovery=recovery)
        hair_status = getattr(self, "hair_entry_status", None)
        if hair_status is not None and (request.get("command") == "hair_begin" or request.get("event") == "transaction_request"):
            hair_status.setText(str(display_message))
        if self.standalone_rust_closing and str(
            request.get("event", "") or ""
        ).strip().lower() == "finish_request":
            self._stop_rust_protocol_progress_watch(show_retry=False)
            self._publish_rust_protocol_status(
                "Mesh Editor Finish was cancelled before commit; authoritative geometry is unchanged."
            )
        elif is_stall:
            self._stop_rust_protocol_progress_watch(
                show_retry=(getattr(self, "standalone_rust_last_retryable_event", None) is not None)
            )
            self._publish_rust_protocol_status(stall_message, error=True)
        else:
            self._stop_rust_protocol_progress_watch(show_retry=False)
            self._publish_rust_protocol_status(f"Mesh Editor rejected the operation: {message}", error=True)

    def _publish_rust_protocol_status(self, message: str, *, error: bool = False) -> None:
        # Shell status updates repolish Qt widgets. Doing that while PySide is
        # destroying the protocol worker can deadlock Qt's connection mutex
        # against the GIL. Send the protocol result immediately, but publish its
        # status only after this worker's thread has finished its teardown.
        if getattr(self, "standalone_rust_protocol_thread", None) is not None:
            self.standalone_rust_protocol_status = (message, error)
        else:
            self._set_rust_status(message, error=error)

    def _handle_rust_protocol_thread_finished(self, thread: QThread) -> None:
        if self.standalone_rust_protocol_thread is not thread:
            return
        self.standalone_rust_protocol_thread = None
        self.standalone_rust_protocol_worker = None
        self.standalone_rust_active_event = None
        release_edits = getattr(self, "_release_texture_edits", None)
        if release_edits is not None:
            self._release_texture_edits = None
            release_edits()
        timer = getattr(self, "standalone_rust_protocol_progress_timer", None)
        if timer is not None:
            timer.stop()
        cancel_btn = getattr(self, "standalone_cancel_operation_button", None)
        if cancel_btn is not None:
            cancel_btn.setVisible(False)
        release_warmups = getattr(self, "_release_warmups_after_editor_command", None)
        if callable(release_warmups):
            release_warmups()
        status = getattr(self, "standalone_rust_protocol_status", None)
        self.standalone_rust_protocol_status = None
        if status is not None:
            self._set_rust_status(status[0], error=status[1])
        stop_after_protocol = self.standalone_rust_stop_after_protocol
        self.standalone_rust_stop_after_protocol = False
        close_session_pending = self.standalone_rust_close_session_pending
        if self.standalone_rust_dispose_pending:
            self._schedule_rust_session_dispose()
        elif stop_after_protocol:
            self._stop_rust_editor_process()
        elif not self.standalone_rust_closing:
            self._start_next_rust_protocol_worker()
        if not self._rust_editor_task_active():
            self._resume_rust_relaunch_after_dispose()  # nothing was left to dispose
        if close_session_pending:
            self.standalone_rust_close_session_pending = False
            self.standalone_rust_terminal_close_pending = True
            closing_controller = getattr(self, "standalone_controller", None)
            QTimer.singleShot(
                0,
                lambda expected_controller=closing_controller: (
                    self._complete_deferred_rust_session_close(expected_controller)
                ),
            )

    def _complete_deferred_rust_session_close(
        self,
        expected_controller: object | None = None,
    ) -> None:
        if expected_controller is None:
            if not self.standalone_rust_terminal_close_pending:
                return
        elif expected_controller is not getattr(self, "standalone_controller", None):
            self.standalone_rust_terminal_close_pending = False
            self.standalone_rust_close_session_pending = False
            return
        self.standalone_rust_terminal_close_pending = False
        self.standalone_rust_close_session_pending = False
        show_empty = getattr(self, "show_empty_state", None)
        if callable(show_empty) and getattr(self, "archive_session_open_pending", None) is None:
            show_empty()  # closes it, and offers to open a mesh where the closed one was
        else:
            self.close_standalone_session()

    def _send_rust_error_response(
        self,
        request: Mapping[str, object],
        message: str,
        *,
        recovery: Mapping[str, object] | None = None,
    ) -> None:
        event = str(request.get("event", "") or "error")
        result_event = {
            "vertex_inspect": "vertex_inspect_result",
            "transaction_request": "transaction_result",
            "command_request": "command_result",
            "finish_request": "finish_result",
            "cancel": "error",
        }.get(event, "error")
        response = self._rust_host_message(
            result_event,
            request_id=int(request.get("request_id", 0) or 0),
            extra={
                "ok": False,
                "error": str(message or "Mesh Editor request failed"),
                "payload": dict(recovery or {}),
            },
        )
        self._send_rust_message(response)

    def _rust_command_registry(self):
        """The window's registry, or the application's one: Browse's edit component
        has no window, and a detached tool window has no registry of its own
        (section 8.7 E2, E6)."""

        from cdmw.ui.commands import registry as registry_module
        from cdmw.ui.commands.registry import CommandRegistry

        try:
            window = self.window()
        except (AttributeError, RuntimeError):
            window = None
        registry = getattr(window, "command_registry", None)
        if isinstance(registry, CommandRegistry):
            return registry
        registry = registry_module.command_registry()
        return registry if isinstance(registry, CommandRegistry) else None

    def _clear_rust_commands(self) -> None:
        """This document's mirrored commands leave with its helper; others' stay."""

        registry = self._rust_command_registry()
        if registry is not None:
            from cdmw.ui.mesh_editor.editor_commands import clear_helper_commands

            clear_helper_commands(registry, self)

    def _mirror_rust_commands(self, commands: object) -> None:
        """The editor's own commands join the registry and the palette (P12)."""

        registry = self._rust_command_registry()
        if registry is None or not isinstance(commands, list):
            return
        from cdmw.ui.mesh_editor.editor_commands import mirror_helper_commands

        mirror_helper_commands(registry, [row for row in commands if isinstance(row, Mapping)],
                               self._send_rust_command, lambda: bool(self.standalone_rust_ready), owner=self)
        if not getattr(self, "_rust_follows_keymap", False):
            # A key changed in Settings > Shortcuts reaches the running editor at once.
            self._rust_follows_keymap = True
            registry.keymap_changed.connect(self._rust_keymap_changed)

    def _rust_keymap_changed(self) -> None:
        if getattr(self, "_rust_keymap_echo", False):
            return  # the editor itself just saved these keys
        if getattr(self, "standalone_rust_ready", False) and self.standalone_rust_process is not None:
            self._send_rust_theme_update()

    def _send_rust_command(self, helper_id: str) -> bool:
        return self._send_rust_message(
            self._rust_host_message("run_command", request_id=0, extra={"command": str(helper_id)})
        )

    def _rust_host_message(
        self,
        event: str,
        *,
        request_id: int,
        extra: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        session = self.standalone_rust_authoring_session
        revision = 0
        if session is not None and not session.closed:
            try:
                # Not session_view: it waits for the session's lock and prunes the
                # selection, which closing a tab paid for on the window thread.
                revision = session.shadow_service.session_revision(session.shadow_session_id)
            except (KeyError, RuntimeError):
                revision = 0
        payload: dict[str, object] = {
            "event": str(event),
            "protocol": RUST_MESH_EDITOR_PROTOCOL,
            "session_id": session.session_id if session is not None else "",
            "request_id": int(request_id),
            "base_revision": int(revision),
            "process_generation": int(self.standalone_rust_process_generation),
        }
        payload.update(dict(extra or {}))
        return payload

    def _send_rust_message(self, payload: Mapping[str, object]) -> bool:
        process = self.standalone_rust_process
        if process is None or not qprocess_is_running(process):
            return False
        message = dict(payload)
        body = message.get("payload")
        if isinstance(body, Mapping) and "payload_file" in body:
            message["payload"] = {"payload_file": body["payload_file"]}
        data = protocol_line(message)
        try:
            return int(process.write(data)) == len(data)
        except (RuntimeError, TypeError, ValueError):
            return False

    def _refresh_after_rust_finish(self, _response: Mapping[str, object]) -> None:
        controller = self.standalone_rust_target_controller
        if controller is None or controller is not getattr(self, "standalone_controller", None):
            return
        try:
            view = controller.session_view()
            session = self.standalone_rust_authoring_session
            validation = getattr(session, "accepted_export_validation", None)
            if (
                validation is not None
                and session.authoritative_service is controller.mesh_service
                and session.authoritative_session_id == controller.active_session_id == view.session_id
                and validation[0] == view.revision
                and validation[1].ok
            ):
                self.standalone_export_validation_revision = validation[0]
                self.standalone_last_export_validation_report = validation[1]
            self.update_editor_session_state(
                view,
                active_selection_mode=controller.active_selection_mode,
            )
        except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
            pass
        host = getattr(self, "standalone_native_host_frame", None)
        show_result = getattr(host, "show_result", None)
        if callable(show_result):
            show_result(
                "Your mesh changes passed validation. Build a mod from them, save the mesh, or keep editing."
            )
        self._publish_rust_protocol_status("Mesh Editor finished and CDMW accepted the validated geometry.")
        if getattr(self, "_live_texture_updates", None) is not None:
            self._live_texture_keeper().finished()
        if getattr(self, "_pbr_paint_edit_keeping", None) is not None:
            self._pbr_paint_edit_keeper().finished()

    def _query_deferred_rust_morph_state(self) -> None:
        """The editor shows before its morph data (P4 V3): ask for it now, send it when it comes."""

        session = self.standalone_rust_authoring_session
        arrived = getattr(self, "morph_state_arrived", None)
        query = getattr(session, "query_deferred_morph_state", None)
        if session is None or arrived is None or not callable(query):
            return
        if not getattr(session, "defer_morph_state", False) or getattr(session, "deferred_morph_ready", True):
            return
        # Tools unlock as their back end becomes ready (P4 V4). Said before the query
        # starts: building a host message reads the revision, which waits behind it.
        self._send_rust_tool_groups({"morph": "Morph data is still being prepared."})
        if not query(lambda payload, current=session: arrived.emit(current, payload)):
            self._send_rust_tool_groups({})

    def _send_rust_morph_state(self, session: object, payload: object) -> None:
        if (session is not self.standalone_rust_authoring_session or not self.standalone_rust_ready
                or not isinstance(payload, Mapping)):
            return
        self._send_rust_message(self._rust_host_message("morph_state", request_id=0,
                                                        extra={"payload": dict(payload)}))
        self._send_rust_tool_groups({})

    def _start_rust_save_status_watch(self) -> None:
        """A draft autosave that fails says so in the editor (2026-11-13).

        The draft saves on a background thread after each change, so its failure
        comes after the change's own reply: the editor is told on its own line,
        and told again when a later save succeeds.
        """

        timer = getattr(self, "standalone_rust_save_status_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(RUST_SAVE_STATUS_POLL_MS)
            timer.timeout.connect(self._poll_rust_save_status)
            self.standalone_rust_save_status_timer = timer
        self.standalone_rust_save_status_sent = ""
        timer.start()

    def _rust_save_status_error(self) -> str:
        session = self.standalone_rust_authoring_session
        for service_name, id_name in (("shadow_service", "shadow_session_id"),
                                      ("authoritative_service", "authoritative_session_id")):
            service = getattr(session, service_name, None)
            session_id = getattr(session, id_name, None)
            if service is None or not session_id:
                continue
            try:
                error = str(getattr(service._session(session_id), "mesh_layer_autosave_error", "") or "")
            except (AttributeError, KeyError, RuntimeError, TypeError):
                continue
            if error:
                return error
        return ""

    def _poll_rust_save_status(self) -> None:
        session = self.standalone_rust_authoring_session
        timer = getattr(self, "standalone_rust_save_status_timer", None)
        if session is None or getattr(session, "closed", True) or not self.standalone_rust_ready:
            if timer is not None:
                timer.stop()
            return
        error = self._rust_save_status_error()
        if error == getattr(self, "standalone_rust_save_status_sent", ""):
            return
        if self._send_rust_message(self._rust_host_message("save_status", request_id=0, extra={"error": error})):
            self.standalone_rust_save_status_sent = error

    def _send_rust_tool_groups(self, preparing: Mapping[str, str]) -> bool:
        """Tell the editor which tool groups are still preparing, and why (P4 V4)."""

        groups = {str(name): {"ready": False, "reason": str(reason)} for name, reason in preparing.items()}
        return self._send_rust_message(self._rust_host_message("tool_groups", request_id=0,
                                                               extra={"groups": groups}))

    def _handle_rust_ready_timeout(self) -> None:
        if self.standalone_rust_ready:
            return
        was_hello = self.standalone_rust_hello_received
        process = self.standalone_rust_process
        if process is not None:
            self._drain_rust_process_output(process)
        if self.standalone_rust_ready or self.standalone_rust_failure_reported:
            return
        if not was_hello and self.standalone_rust_hello_received:
            # hello was already buffered in stdout and restarted the 60 s renderer timer.
            return
        suffix = self._rust_process_diagnostic_suffix()
        if self.standalone_rust_hello_received:
            self._fail_rust_editor(
                "Mesh Editor did not finish preparing its renderer and textures."
            )
            if suffix:
                self._append_rust_timeout_diagnostic(suffix)
            return
        session = self.standalone_rust_authoring_session
        if process is not None and hasattr(process, "refusal") and session is not None and not session.closed:
            # A borrowed Browse engine channel timed out before hello: detach it and
            # fall back once to a fresh standalone helper instead of failing incompatibly.
            self.standalone_rust_process = None
            self.standalone_rust_stdout_buffer = b""
            self.standalone_rust_ready_timer.stop()
            reason = "Mesh Editor did not complete the cdmw_rust_mesh_editor_protocol_v1 handshake."
            self._record_engine_edit_refusal(process, reason)
            try:
                process.terminate()
            except (RuntimeError, AttributeError):
                pass
            # Refuse both bound-viewport and own-window borrowing on this session so
            # fallback goes straight to a fresh standalone helper process.
            self._engine_window_refused_session = session
            if not getattr(process, "own_window", False):
                self._leave_bound_viewport(reason)
            self._launch_rust_editor_process(session)
            return
        self._fail_rust_editor(
            "Mesh Editor did not complete the cdmw_rust_mesh_editor_protocol_v1 handshake.",
            incompatible=True,
        )
        if suffix:
            self._append_rust_timeout_diagnostic(suffix)

    def _handle_rust_finish_exit_timeout(self) -> None:
        if self.standalone_rust_finish_accepted and self._rust_editor_process_running():
            self._stop_rust_editor_process(
                reason="Mesh Editor finished and CDMW accepted the validated geometry."
            )

    def _handle_rust_process_error(self, process: QProcess, error: object) -> None:
        if process is not self.standalone_rust_process:
            return
        self._drain_rust_process_output(process)
        if self.standalone_rust_closing or getattr(self, "standalone_rust_helper_cancelled", False):
            return
        self.standalone_rust_process_error_reported = True
        suffix = self._rust_process_diagnostic_suffix()
        if error == QProcess.ProcessError.FailedToStart:
            self.standalone_rust_process = None
            unregister_owned_qprocess_for_exit(process)
            try:
                process.deleteLater()
            except RuntimeError:
                pass
        self._fail_rust_editor(f"Mesh Editor process failed.{suffix}")

    def _handle_rust_process_finished(
        self,
        process: QProcess,
        exit_code: int,
        _exit_status: object,
    ) -> None:
        if process is not self.standalone_rust_process:
            return
        refusal = str(getattr(process, "refusal", "") or "")
        session = self.standalone_rust_authoring_session
        if refusal and not self.standalone_rust_hello_received and session is not None and not session.closed:
            # Browse's viewport could not enter edit mode: open the editor in the
            # host's own viewport with the same prepared session.
            self.standalone_rust_process = None
            self.standalone_rust_ready_timer.stop()
            self._record_engine_edit_refusal(process, refusal)
            if getattr(process, "own_window", False):
                # Browse's process could not hold the tab's window: a process of its own.
                self._engine_window_refused_session = session
            else:
                self._leave_bound_viewport(refusal)
            self._launch_rust_editor_process(session)
            return
        if not shiboken6.isValid(self.standalone_rust_ready_timer):
            # The helper exited while the window tears this tab down: its Qt
            # children are already destroyed, so only release the process.
            self.standalone_rust_process = None
            unregister_owned_qprocess_for_exit(process)
            self.standalone_rust_ready = False
            self.standalone_rust_child_hwnd = 0
            return
        self._drain_rust_process_output(process)
        self.standalone_rust_ready_timer.stop()
        self.standalone_rust_finish_timer.stop()
        self._stop_rust_protocol_progress_watch(show_retry=False)
        self.standalone_rust_process = None
        unregister_owned_qprocess_for_exit(process)
        self.standalone_rust_ready = False
        host = getattr(self, "standalone_native_host_frame", None)
        detach = getattr(host, "detach_child_window", None)
        if callable(detach):
            detach()
        self.standalone_rust_child_hwnd = 0
        try:
            process.deleteLater()
        except RuntimeError:
            pass
        if getattr(self, "standalone_rust_parked", False):
            # Parked (P15 step 3): the view closed on purpose; the session stays.
            self.standalone_rust_closing = False
            if getattr(self, "standalone_rust_unpark_requested", False):
                self.unpark_rust_editor()  # shown again while it closed
                return
            self._set_rust_status(PARKED_STATUS)
            return
        if self.standalone_rust_finish_accepted:
            show_result = getattr(host, "show_result", None)
            if callable(show_result):
                show_result(
                    "Your mesh changes passed validation. Build a mod from them, save the mesh, or keep editing."
                )
            self._publish_rust_protocol_status("Mesh Editor finished and CDMW accepted the validated geometry.")
        elif self._rust_finish_protocol_active():
            session = self.standalone_rust_authoring_session
            if session is not None and not session.closed:
                session.request_cancel()
            self.standalone_rust_stop_after_protocol = True
            self._publish_rust_protocol_status(
                "Mesh Editor closed while Finish was running; waiting for the safe terminal result."
            )
        elif getattr(self, "standalone_rust_helper_cancelled", False):
            # The helper asked to cancel and closed (an error it named, or its
            # window closed): the cancel in progress closes the session.
            pass
        elif (
            (self.standalone_rust_process_error_reported
             or (not self.standalone_rust_closing and not self.standalone_rust_failure_reported))
            and self._recover_rust_editor_after_crash()
        ):
            # The shadow session outlives the renderer (P4 V3): nothing is disposed.
            self._clear_rust_commands()
            return
        elif (
            self.standalone_rust_process_error_reported
            or (not self.standalone_rust_closing and not self.standalone_rust_failure_reported)
        ):
            suffix = self._rust_process_diagnostic_suffix()
            self._publish_rust_protocol_status(
                f"Mesh Editor closed (exit {int(exit_code)}); its shadow changes were discarded.{suffix}",
                error=True,
            )
            show_error = getattr(host, "show_error", None)
            if callable(show_error):
                show_error(
                    f"Mesh Editor closed unexpectedly. Its unaccepted changes were discarded.{suffix}"
                )
        self.standalone_rust_closing = True
        self.standalone_rust_dispose_pending = True
        self._schedule_rust_session_dispose()
        self._clear_rust_commands()  # the editor's commands leave with its helper
        release = getattr(self, "_release_viewport_binding", None)
        if callable(release):  # Browse's viewport shows its own scene again
            release()
        closed = getattr(self, "closed", None)  # the live-edit component's signal
        if closed is not None and hasattr(closed, "emit"):
            closed.emit()

    def _record_engine_edit_refusal(self, process: object, reason: str) -> None:
        """Name in the runtime record why Browse's process did not hold this edit."""

        try:
            window = self.window()
        except (AttributeError, RuntimeError, TypeError):
            return
        recorder = getattr(window, "_record_runtime_event", None)
        if callable(recorder):
            try:
                # A warning, so the diagnostics log keeps it without verbose logging.
                recorder("mesh_editor_engine_edit_refused", severity="warning", reason=str(reason),
                         own_window=bool(getattr(process, "own_window", False)))
            except (RuntimeError, TypeError, ValueError):
                pass

    def _recover_rust_editor_after_crash(self) -> bool:
        """Keep the shadow session when the renderer exits unexpectedly (P4 V3).

        The first crash starts a new renderer and enters the edit again at the last
        accepted step. A second one within a minute stops retrying and offers Finish
        or Discard without a viewport. False: not recoverable (it never opened).
        """

        session = self.standalone_rust_authoring_session
        if (session is None or getattr(session, "closed", True) or not self.standalone_rust_hello_received
                or not callable(getattr(session, "rewrite_for_relaunch", None))):
            return False
        now = time.monotonic()
        # Only a stop of this same session counts as "again": a new session
        # (Start Fresh, another mesh) starts with a clean count.
        previous = (float(getattr(self, "_rust_last_crash_at", 0.0) or 0.0)
                    if getattr(self, "_rust_last_crash_session", None) is session else 0.0)
        self._rust_last_crash_at = now
        self._rust_last_crash_session = session
        self.standalone_rust_ready = False
        self.standalone_rust_hello_received = False
        # The session is kept: a failure path that ran first (Qt reports a crash
        # as an error, then as finished) must not dispose it when a request ends
        # (section 8.7 A7).
        self.standalone_rust_dispose_pending = False
        self.standalone_rust_closing = False
        host = getattr(self, "standalone_native_host_frame", None)
        if previous and now - previous < _RUST_CRASH_RETRY_WINDOW_S:
            message = ("The 3D view stopped again. Your edits up to the last completed step are kept; "
                       "choose Finish or Discard.")
            show_error = getattr(host, "show_error", None)
            if callable(show_error):
                show_error(message)
            self._set_rust_status(message, error=True)
            QTimer.singleShot(0, self, lambda current=session: self._offer_finish_or_discard_after_crash(current))
            return True
        message = ("The 3D view stopped and was restarted. Your edits up to the last completed step are kept; "
                   "the step in progress was lost.")
        show_loading = getattr(host, "show_loading", None)
        if callable(show_loading):
            show_loading(message)
        self._set_rust_status(message, error=True)
        QTimer.singleShot(0, self, lambda current=session: self._rewrite_rust_session_after_crash(current))
        return True

    def _rewrite_rust_session_after_crash(self, session: object) -> None:
        if session is not self.standalone_rust_authoring_session or getattr(session, "closed", True):
            return
        if self.standalone_rust_protocol_thread is not None or self.standalone_rust_prepare_thread is not None:
            # A request still finishing against the shadow: write the files after it.
            QTimer.singleShot(100, self, lambda current=session: self._rewrite_rust_session_after_crash(current))
            return
        self.standalone_rust_process_generation += 1
        generation = self.standalone_rust_process_generation
        done = self.crash_rewrite_done
        self._standalone_rust_crash_rewrite_active = True

        def rewrite() -> None:
            try:
                session.rewrite_for_relaunch(generation)
            except Exception as exc:  # reported on the UI thread
                try:
                    done.emit(session, f"{type(exc).__name__}: {exc}")
                except RuntimeError:
                    self._standalone_rust_crash_rewrite_active = False
                return
            try:
                done.emit(session, "")
            except RuntimeError:
                self._standalone_rust_crash_rewrite_active = False

        threading.Thread(target=rewrite, name="cdmw-mesh-editor-crash-rewrite", daemon=True).start()

    def _relaunch_rust_editor_after_crash(self, session: object, error: str) -> None:
        self._standalone_rust_crash_rewrite_active = False
        if session is not self.standalone_rust_authoring_session or getattr(session, "closed", True):
            return
        if error:
            self.standalone_rust_failure_reported = False
            self._fail_rust_editor(f"Mesh Editor could not restart after its 3D view stopped: {error}")
            return
        self.standalone_rust_closing = False
        self.standalone_rust_failure_reported = False
        self.standalone_rust_process_error_reported = False
        self.standalone_rust_helper_cancelled = False
        self.standalone_rust_cancel_failure = ""
        self.standalone_rust_finish_accepted = False
        # A new helper (after a crash or a park) says hello once and numbers its
        # requests from 1 again (section 8.7 A3 and A4).
        self.standalone_rust_hello_received = False
        self.standalone_rust_ready = False
        self.standalone_rust_last_client_request_id = 0
        self.standalone_rust_stdout_buffer = b""
        self.standalone_rust_dispose_pending = False
        self._launch_rust_editor_process(session)

    def _offer_finish_or_discard_after_crash(self, session: object) -> None:
        """Second crash: no viewport; Finish or Discard the shadow session."""

        global _crash_prompt_open

        if session is not self.standalone_rust_authoring_session or getattr(session, "closed", True):
            return
        if _crash_prompt_open:
            # One shared process ended for several documents: ask about each in
            # turn, never one box over another (section 8.7 F3).
            QTimer.singleShot(250, self, lambda current=session: self._offer_finish_or_discard_after_crash(current))
            return
        from PySide6.QtWidgets import QMessageBox

        target = getattr(self, "_current_target_entry", None)
        try:
            entry = target() if callable(target) else None
        except (AttributeError, RuntimeError, TypeError):
            entry = None
        name = str(getattr(entry, "basename", "") or getattr(entry, "path", "") or "")
        try:
            from cdmw.services.error_capture_service import active_error_capture

            active_error_capture().capture_error(
                kind="native_crash",
                title="Mesh Editor stopped unexpectedly",
                message=(
                    f"The 3D view of {name} stopped twice within a minute."
                    if name
                    else "The 3D view stopped twice within a minute."
                ),
                severity="critical",
                tool_key="mesh_editor",
                tool_label="Mesh Editor",
                affected_file=str(getattr(entry, "path", "") or name),
                auto_popup=False,
            )
        except Exception:
            pass
        box = QMessageBox(self.window() if callable(getattr(self, "window", None)) else None)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Mesh Editor Stopped")
        box.setText(f"The 3D view of {name} stopped twice within a minute." if name
                    else "The 3D view stopped twice within a minute.")
        box.setInformativeText("Your edits up to the last completed step are kept. Finish keeps them as a "
                               "pending edit; Discard drops them.")
        finish = box.addButton("Finish", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Discard", QMessageBox.ButtonRole.DestructiveRole)
        _crash_prompt_open = True
        try:
            answer = crash_prompt_override(box) if crash_prompt_override is not None else None
            if answer is None:
                box.exec()
                answer = "finish" if box.clickedButton() is finish else "discard"
        finally:
            _crash_prompt_open = False
        if session is not self.standalone_rust_authoring_session or getattr(session, "closed", True):
            return
        if answer == "finish":
            self.standalone_rust_host_request_id += 1
            self.standalone_rust_protocol_queue.append(self._rust_host_message(
                "finish_request", request_id=self.standalone_rust_host_request_id, extra={"hidden_parts": []}))
            self._start_next_rust_protocol_worker()
            return
        if session is not None:
            session.discard_requested = True  # the user chose Discard
        self.standalone_rust_closing = True
        self.standalone_rust_dispose_pending = True
        self._schedule_rust_session_dispose()
        release = getattr(self, "_release_viewport_binding", None)
        if callable(release):
            release()
        closed = getattr(self, "closed", None)
        if closed is not None and hasattr(closed, "emit"):
            closed.emit()

    def _append_rust_timeout_diagnostic(self, suffix: str) -> None:
        if not suffix:
            return
        if self.standalone_rust_incompatible_reason and suffix not in self.standalone_rust_incompatible_reason:
            self.standalone_rust_incompatible_reason = f"{self.standalone_rust_incompatible_reason}{suffix}"
        label = getattr(self, "standalone_status_label", None)
        if label is not None and suffix not in str(label.text() or ""):
            label.setText(f"{label.text()}{suffix}")
        host = getattr(self, "standalone_native_host_frame", None)
        host_label = getattr(host, "_status_label", None)
        if host_label is not None and suffix not in str(host_label.text() or ""):
            host_label.setText(f"{host_label.text()}{suffix}")

    def _fail_rust_editor(self, message: str, *, incompatible: bool = False) -> None:
        release = getattr(self, "_release_background_warmups", None)
        if callable(release):
            release()
        if self.standalone_rust_failure_reported:
            return
        self.standalone_rust_failure_reported = True
        if incompatible:
            self.standalone_rust_incompatible_reason = str(message or "Incompatible executable")
        host = getattr(self, "standalone_native_host_frame", None)
        show_error = getattr(host, "show_error", None)
        if callable(show_error):
            show_error(str(message or "Mesh Editor failed"))
        self._set_rust_status(str(message or "Mesh Editor failed"), error=True)
        self._stop_rust_editor_process()

    def park_rust_editor(self) -> bool:
        """Close this document's 3D view to free its memory, keeping its session (P15 step 3).

        The shadow session, its session files, its edit and its history stay; only
        the editor's window and its GPU resources go. ``unpark_rust_editor`` opens
        the view again from the session files, as a restart after a crash does.
        False when the editor is not idle (a request or Finish is running).
        """

        session = self.standalone_rust_authoring_session
        process = self.standalone_rust_process
        if (session is None or getattr(session, "closed", True) or process is None
                or not self.standalone_rust_ready or getattr(self, "standalone_rust_parked", False)):
            return False
        if (self._rust_finish_protocol_active() or self.standalone_rust_protocol_thread is not None
                or self.standalone_rust_prepare_thread is not None):
            return False
        self.standalone_rust_parked = True
        self.standalone_rust_ready = False
        self.standalone_rust_host_request_id += 1
        if not self._send_rust_message(self._rust_host_message("cancel", request_id=self.standalone_rust_host_request_id)):
            self.standalone_rust_parked = False
            self.standalone_rust_ready = True
            return False
        return True

    def unpark_rust_editor(self) -> bool:
        """Open a parked document's 3D view again at its last accepted step."""

        if not getattr(self, "standalone_rust_parked", False):
            return False
        session = self.standalone_rust_authoring_session
        if session is None or getattr(session, "closed", True):
            self.standalone_rust_parked = False
            return False
        if self.standalone_rust_process is not None:
            # Its view is still closing: it stays parked until the helper has exited,
            # so that exit is no crash, and opens again then (section 8.8 R13).
            self.standalone_rust_unpark_requested = True
            self._set_rust_status("Opening this document's 3D view again...")
            return True
        self.standalone_rust_parked = False
        self.standalone_rust_unpark_requested = False
        self._set_rust_status("Opening this document's 3D view again...")
        self._rewrite_rust_session_after_crash(session)
        return True

    def _stop_rust_editor_process(self, *, reason: str = "") -> None:
        from cdmw.ui.mesh_editor.blender_bridge_flow import shutdown as shutdown_blender_bridge

        shutdown_blender_bridge(self)
        hair_context = getattr(self, "_hair_context_preparation", None)
        self._hair_entry_generation = getattr(self, "_hair_entry_generation", 0) + 1
        if hair_context is not None:
            hair_context.cancel()
        self.standalone_rust_closing = True
        self.standalone_rust_ready = False
        self.standalone_rust_parked = False
        self.standalone_rust_unpark_requested = False
        picker = getattr(self, "_archive_refit_picker", None)
        if picker is not None:
            picker.request_shutdown()
        collision_picker = getattr(self, "_cloth_collision_picker", None)
        if collision_picker is not None:
            collision_picker.reject()
        hair_picker = getattr(self, "_hair_picker", None)
        if hair_picker is not None:
            hair_picker.request_shutdown()
        self.standalone_rust_ready_timer.stop()
        self.standalone_rust_finish_timer.stop()
        self._stop_rust_protocol_progress_watch(show_retry=False)
        dropped_timer = getattr(self, "_rust_dropped_files_timer", None)
        if dropped_timer is not None:
            dropped_timer.stop()
        dropped_pending = getattr(self, "_rust_dropped_files_pending", None)
        if isinstance(dropped_pending, list):
            dropped_pending.clear()
        self.standalone_rust_protocol_queue.clear()
        host = getattr(self, "standalone_native_host_frame", None)
        detach = getattr(host, "detach_child_window", None)
        if callable(detach):
            detach()
        self.standalone_rust_child_hwnd = 0
        self._stop_rust_session_prepare(invalidate=True)
        worker = self.standalone_rust_protocol_worker
        finish_active = self._rust_finish_protocol_active()
        if worker is not None and not finish_active:
            worker.stop()
        if finish_active:
            session = self.standalone_rust_authoring_session
            cancel_won = bool(
                session is not None
                and not session.closed
                and session.request_cancel()
            )
            self.standalone_rust_stop_after_protocol = True
            if cancel_won:
                reason = "Cancelling Mesh Editor Finish; authoritative geometry remains unchanged."
            else:
                reason = (
                    "Mesh Editor Finish already owns the atomic commit boundary; "
                    "waiting for its terminal result."
                )
            if reason:
                self._set_rust_status(reason)
            return
        process = self.standalone_rust_process
        if process is not None and qprocess_is_running(process):
            self.standalone_rust_host_request_id += 1
            self._send_rust_message(
                self._rust_host_message(
                    "cancel",
                    request_id=self.standalone_rust_host_request_id,
                    extra={"reason": str(reason or "CDMW session closed")},
                )
            )
            stop_qprocess_async(process, grace_ms=1000)
        else:
            self.standalone_rust_dispose_pending = True
            self._schedule_rust_session_dispose()
            release = getattr(self, "_release_viewport_binding", None)
            if callable(release):  # stopped before its session opened: Browse shows its own view again
                release()
        if reason:
            self._set_rust_status(reason)
