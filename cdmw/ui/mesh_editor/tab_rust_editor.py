"""Dedicated Rust Mesh Editor process protocol and shadow-session lifecycle."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections.abc import Mapping
from importlib import import_module
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QThread, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from cdmw.constants import DEFAULT_UI_DATA_FONT_SIZE, DEFAULT_UI_FONT_SIZE
from cdmw.services.mesh_rust_contract import (
    RUST_MESH_EDIT_BACKEND,
    RUST_MESH_EDITOR_PROTOCOL,
    RUST_MESH_RENDERER,
    RUST_UI_TRANSLATION_MAX_BYTES,
    RUST_UI_TRANSLATION_MAX_ENTRIES,
    resolve_rust_mesh_editor,
    rust_mesh_editor_file_signature,
    validate_rust_mesh_editor_package,
)
from cdmw.ui.mesh_editor.rust_theme_transport import (
    inline_translation_budget,
    rust_theme_digest,
    rust_theme_update_messages,
)
from cdmw.ui.themes import get_theme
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

from cdmw.ui.mesh_editor.tab_rust_process import (
    MeshEditorRustProcessMixin,
    _rust_stderr_failure_marker,
    _rust_stderr_backtrace_start,
    _rust_stderr_backtrace_note,
    _RUST_PROTOCOL_QUEUE_LIMIT,
    _RUST_READY_TIMEOUT_MS,
    _RUST_FINISH_EXIT_TIMEOUT_MS,
    _RUST_DIAGNOSTIC_BUFFER_LIMIT,
    _RUST_DIAGNOSTIC_TEXT_LIMIT,
    _RUST_DIAGNOSTIC_LINE_LIMIT,
)


# Compatibility names retained for callers that inspect the retired preference.
# Production routing never reads or writes this setting and always uses Rust.
MESH_EDITOR_BACKEND_SETTING = "mesh_editor_backend"
MESH_EDITOR_BACKEND_VORTICE = "vortice"
MESH_EDITOR_BACKEND_RUST = "rust"



# Sessions older than this are leftovers of a crashed or killed run; a live
# session is never this old because each open builds a new one.
_STALE_EDITOR_SESSION_SECONDS = 24 * 60 * 60


#: The hold one Mesh Editor open keeps on background warm-ups, from the click
#: in Browse Archives until the editor is ready or fails. The shell takes it
#: before the mesh loads; the tab releases it.
MESH_EDITOR_OPEN_WARMUP_HOLD = object()
#: How long the editor stays idle after a command before Browse's warm-ups resume, so a
#: run of gestures does not resume and pause them between each one.
EDITOR_COMMAND_WARMUP_IDLE_MS = 1500
_WARMUP_HOLD_LIMIT_MS = 120_000


def hold_warmups_for_mesh_editor_open(archive: object, timer_parent: object) -> None:
    hold = getattr(archive, "hold_background_warmups", None)
    if not callable(hold):
        return
    hold(MESH_EDITOR_OPEN_WARMUP_HOLD)
    # An open that never reports back must not hold them forever.
    release = lambda: release_warmups_for_mesh_editor_open(archive)  # noqa: E731
    context = next((item for item in (timer_parent, archive) if isinstance(item, QObject)), None)
    if context is not None:
        QTimer.singleShot(_WARMUP_HOLD_LIMIT_MS, context, release)
    else:
        QTimer.singleShot(_WARMUP_HOLD_LIMIT_MS, release)


def release_warmups_for_mesh_editor_open(archive: object) -> None:
    release = getattr(archive, "release_background_warmups", None)
    if callable(release):
        try:
            release(MESH_EDITOR_OPEN_WARMUP_HOLD)
        except RuntimeError:  # the window closed first
            pass


def _mesh_editor_session_parent(settings: object | None) -> Path:
    """Editor sessions live beside the workspace cache.

    Session textures are hard links to the preview cache when both share a
    volume, which turns a copy of every DDS into a directory entry. The
    archive cache pruner only touches its own prefixes, so it leaves this
    folder alone.
    """

    file_name = getattr(settings, "fileName", None)
    if callable(file_name):
        try:
            from cdmw.domain.workspace import workspace_paths

            text = str(file_name() or "").strip()
            if text:
                return workspace_paths(Path(text).expanduser().parent)["archive_cache_root"] / "mesh_editor_sessions"
        except (OSError, KeyError, TypeError, ValueError):
            pass
    return Path(tempfile.gettempdir()) / "cdmw-rust-mesh-editor"


def _record_open_step_timings(tab: object, **timings: float) -> None:
    """How long an open's two UI-thread steps took (executable check, material prime)."""

    try:
        window = tab.window()  # type: ignore[attr-defined]
    except (AttributeError, RuntimeError):
        return
    recorder = getattr(window, "_record_runtime_event", None)
    if callable(recorder):
        try:
            recorder("mesh_editor_open_ui_steps", **{key: round(value, 2) for key, value in timings.items()})
        except (RuntimeError, TypeError, ValueError):
            pass


def _palette_chords(settings) -> list[str]:
    try:
        from cdmw.ui.commands.helper_keys import palette_chords

        return palette_chords(settings)
    except Exception:
        return ["Ctrl+Shift+P"]


def _record_open_stage_timings(tab: object, stages: dict) -> None:
    """Where the session preparation's time went (worker stages), with the launch."""

    host = getattr(tab, "host", tab)
    try:
        window = host.window()  # type: ignore[attr-defined]
    except (AttributeError, RuntimeError):
        return
    recorder = getattr(window, "_record_runtime_event", None)
    if callable(recorder):
        try:
            recorder("mesh_editor_prepare_stages", **stages)
        except (RuntimeError, TypeError, ValueError):
            pass


def _sweep_stale_editor_sessions(owned_root: Path) -> None:
    """Remove session folders a crashed run left behind, off the UI thread."""

    import shutil
    import threading
    import time

    def sweep() -> None:
        cutoff = time.time() - _STALE_EDITOR_SESSION_SECONDS
        try:
            entries = list(os.scandir(owned_root))
        except OSError:
            return
        for entry in entries:
            try:
                if (
                    entry.name.startswith("session-")
                    and entry.is_dir(follow_symlinks=False)
                    and entry.stat(follow_symlinks=False).st_mtime < cutoff
                ):
                    # Hard-linked textures only lose a link; the cache keeps its file.
                    shutil.rmtree(entry.path, ignore_errors=True)
            except OSError:
                continue

    threading.Thread(target=sweep, name="cdmw-editor-session-sweep", daemon=True).start()


def _shared_preview_settings() -> dict[str, object]:
    from cdmw.ui.preview.preview_settings_hub import preview_settings_hub

    hub = preview_settings_hub()
    return hub.values() if hub is not None else {}

class MeshEditorRustEditorMixin(MeshEditorRustProcessMixin):
    def _initialize_rust_editor_runtime_state(self) -> None:
        # The legacy preference is deliberately ignored. Rust is the sole
        # production Mesh Editor and Archive Preview renderer. Compatibility
        # setting names are retained only as inert persisted inputs.
        self.mesh_editor_backend = MESH_EDITOR_BACKEND_RUST
        self.standalone_rust_prepare_thread: QThread | None = None
        self.standalone_rust_prepare_worker: object | None = None
        self.standalone_rust_prepare_request_id = 0
        self.standalone_rust_prepare_active_request_id = 0
        self.standalone_rust_prepare_controller: object | None = None
        self.standalone_rust_prepare_service: object | None = None
        self.standalone_rust_prepare_session_id = ""
        self.standalone_rust_prepare_process_generation = 0
        #: A Discard chosen while the editor was still opening (section 8.9), and
        #: the same answer for the open's worker.
        self.standalone_rust_discard_requested = False
        self.standalone_rust_discard_event: threading.Event | None = None
        self.standalone_rust_protocol_thread: QThread | None = None
        self.standalone_rust_protocol_worker: object | None = None
        self.standalone_rust_protocol_request_id = 0
        self.standalone_rust_active_event: dict[str, object] | None = None
        self.standalone_rust_protocol_status: tuple[str, bool] | None = None
        self.standalone_rust_protocol_queue: list[dict[str, object]] = []
        self.standalone_rust_protocol_started_at: float = 0.0
        self.standalone_rust_protocol_last_progress: object | None = None
        self.standalone_rust_protocol_storage_info: object | None = None
        self.standalone_rust_last_retryable_event: tuple[dict[str, object], int] | None = None
        self.standalone_rust_protocol_progress_timer = QTimer(self)
        self.standalone_rust_protocol_progress_timer.setInterval(250)
        self.standalone_rust_protocol_progress_timer.timeout.connect(
            self._update_rust_protocol_progress_notice
        )
        self.standalone_rust_dispose_thread: QThread | None = None
        self.standalone_rust_dispose_worker: object | None = None
        self.standalone_rust_dispose_pending = False
        self.standalone_rust_dispose_active_session: object | None = None
        self.standalone_rust_dispose_active_root: Path | None = None
        self.standalone_rust_dispose_queue: list[tuple[object | None, Path]] = []
        self.standalone_rust_relaunch_request: dict[str, object] | None = None
        self._standalone_rust_crash_rewrite_active = False
        self.standalone_rust_process: QProcess | None = None
        self.standalone_rust_process_generation = 0
        self.standalone_rust_target_controller: object | None = None
        self.standalone_rust_authoring_session: object | None = None
        self.standalone_rust_owned_root = _mesh_editor_session_parent(getattr(self, "settings", None))
        self.standalone_rust_stale_sessions_swept = False
        self.standalone_rust_session_root: Path | None = None
        self.standalone_rust_executable_path: Path | None = None
        self.standalone_rust_launch_executable_signature = ""
        self.standalone_rust_launch_parent_hwnd = 0
        self.standalone_rust_child_hwnd = 0
        self.standalone_rust_material_wait_session_id = ""
        self.standalone_rust_material_wait_controller: object | None = None
        self.standalone_rust_texture_unavailable_reason = ""
        self.standalone_rust_checked_executable = ""
        self.standalone_rust_checked_executable_signature = ""
        self.standalone_rust_incompatible_reason = ""
        self.standalone_rust_stdout_buffer = b""
        self.standalone_rust_stderr_tail = ""
        self.standalone_rust_stderr_diagnostic = ""
        self.standalone_rust_stderr_partial = ""
        self.standalone_rust_stderr_in_backtrace = False
        self.standalone_rust_protocol_events: list[dict[str, object]] = []
        self.standalone_rust_last_client_request_id = 0
        self.standalone_rust_last_refusal = (0, "")
        self.standalone_rust_host_request_id = 0
        self.standalone_rust_hello_received = False
        self.standalone_rust_ready = False
        self.standalone_rust_translation_parts_supported = False
        self.standalone_rust_host_commands_supported = False
        self.standalone_rust_host_edit_commands_supported = False
        self.standalone_rust_host_panel_commands_supported = False
        self.standalone_rust_host_output_commands_supported = False
        self.standalone_rust_camera_supported = False
        self.standalone_rust_camera = None
        self.standalone_rust_view_state_supported = False
        self.standalone_rust_view_look_supported = False
        self.standalone_rust_view_state = None
        self.standalone_rust_editor_controls = frozenset()
        self.standalone_rust_editor_control_answers = {}
        self.standalone_rust_highlight_part_supported = False
        self.standalone_rust_highlighted_part = None  # a new helper lights nothing yet
        self.standalone_rust_theme_digest = ""
        self.standalone_rust_gpu_failed = False
        self.standalone_rust_closing = False
        self.standalone_rust_finish_accepted = False
        self.standalone_rust_failure_reported = False
        self.standalone_rust_process_error_reported = False
        self.standalone_rust_helper_cancelled = False
        self.standalone_rust_cancel_failure = ""
        self.standalone_rust_stop_after_protocol = False
        self.standalone_rust_close_session_pending = False
        self.standalone_rust_terminal_close_pending = False
        self.standalone_rust_ready_timer = QTimer(self)
        self.standalone_rust_ready_timer.setSingleShot(True)
        self.standalone_rust_ready_timer.timeout.connect(self._handle_rust_ready_timeout)
        self.standalone_rust_finish_timer = QTimer(self)
        self.standalone_rust_finish_timer.setSingleShot(True)
        self.standalone_rust_finish_timer.timeout.connect(self._handle_rust_finish_exit_timeout)

    def _initialize_mesh_editor_backend_selector(self) -> None:
        self._sync_mesh_editor_backend_controls()

    def _selected_mesh_editor_backend(self) -> str:
        return MESH_EDITOR_BACKEND_RUST

    def _handle_mesh_editor_backend_changed(self, _index: int) -> None:
        self.mesh_editor_backend = MESH_EDITOR_BACKEND_RUST
        self._sync_mesh_editor_backend_controls()

    def _rust_executable_resolution(self) -> object:
        configured = str(
            self.settings.value("mesh_editor/rust_mesh_editor_executable", "") or ""
        ).strip()
        return resolve_rust_mesh_editor(configured)

    def _validate_rust_executable_resolution(
        self,
        resolution: object,
    ) -> tuple[str, str, str]:
        """Validate one stable executable/manifest pair and return its cache identity."""

        executable_text = str(getattr(resolution, "resolved_path", "") or "")
        signature_before = rust_mesh_editor_file_signature(resolution)
        reason = validate_rust_mesh_editor_package(resolution)
        signature_after = rust_mesh_editor_file_signature(resolution)
        if signature_before != signature_after:
            reason = "executable package changed while it was being validated"
        return executable_text, signature_after, reason

    def _rust_open_preflight_reason(self) -> str:
        resolution = self._rust_executable_resolution()
        executable_text, executable_signature, reason = (
            self._validate_rust_executable_resolution(resolution)
        )
        self.standalone_rust_checked_executable = executable_text
        self.standalone_rust_checked_executable_signature = executable_signature
        self.standalone_rust_incompatible_reason = reason
        if reason:
            return reason
        if not bool(getattr(resolution, "is_file", False)) or not executable_text:
            return "the bundled editor was not found"
        return ""

    def _sync_mesh_editor_backend_controls(
        self,
        *,
        has_active_session: bool | None = None,
        task_active: bool | None = None,
    ) -> None:
        reason_label = getattr(self, "mesh_editor_backend_reason_label", None)
        open_button = getattr(self, "open_selected_mesh_button", None)
        if reason_label is None:
            return
        active = (
            bool(getattr(getattr(self, "standalone_controller", None), "active_session_id", ""))
            if has_active_session is None
            else bool(has_active_session)
        )
        busy = self._rust_editor_task_active() if task_active is None else bool(task_active)
        resolution = self._rust_executable_resolution()
        resolved_path = str(getattr(resolution, "resolved_path", "") or "")
        executable_signature = rust_mesh_editor_file_signature(resolution)
        if (
            resolved_path != self.standalone_rust_checked_executable
            or executable_signature != self.standalone_rust_checked_executable_signature
        ):
            (
                resolved_path,
                executable_signature,
                self.standalone_rust_incompatible_reason,
            ) = self._validate_rust_executable_resolution(resolution)
            self.standalone_rust_checked_executable = resolved_path
            self.standalone_rust_checked_executable_signature = executable_signature
        available = bool(getattr(resolution, "is_file", False))
        if self.standalone_rust_incompatible_reason:
            reason = f"Mesh Editor unavailable: {self.standalone_rust_incompatible_reason}"
            available = False
        elif available:
            reason = "Mesh Editor is ready."
        else:
            reason = "Mesh Editor unavailable: the bundled editor was not found."
        reason_label.setText(reason)
        reason_label.setToolTip(reason)
        if open_button is not None:
            target_getter = getattr(self, "_current_target_entry", None)
            has_target = (
                bool(target_getter())
                if callable(target_getter)
                else bool(open_button.isEnabled())
            )
            open_button.setEnabled(has_target and not active and not busy and available)
            open_button.setToolTip(
                "Open the selected archive mesh in the embedded Mesh Editor."
                if available
                else reason
            )

    def _rust_editor_task_active(self) -> bool:
        return bool(
            self.standalone_rust_prepare_thread is not None
            or self.standalone_rust_protocol_thread is not None
            or self.standalone_rust_dispose_thread is not None
            or bool(getattr(self, "_standalone_rust_crash_rewrite_active", False))
            or self._rust_editor_process_running()
        )

    def _rust_editor_process_running(self) -> bool:
        return qprocess_is_running(getattr(self, "standalone_rust_process", None))

    def _rust_dispose_only_active(self) -> bool:
        """Only the last editor's clean-up is left: its shadow's disposal, or the end of
        the accepted Finish before it. The result page is up by then, so Resume current
        edit can be pressed while it runs."""

        ending_finish = bool(self.standalone_rust_finish_accepted
                             and self.standalone_rust_protocol_thread is not None)
        return bool(
            (ending_finish or (self.standalone_rust_dispose_thread is not None
                               and self.standalone_rust_protocol_thread is None))
            and self.standalone_rust_prepare_thread is None
            and not self._rust_editor_process_running()
        )

    def _queue_rust_relaunch_after_dispose(self, controller: object) -> bool:
        """Retain one current-session Rust launch while old shadow cleanup finishes."""

        if not self._rust_dispose_only_active():
            return False
        current_controller = getattr(self, "standalone_controller", None)
        session_id = str(getattr(controller, "active_session_id", "") or "")
        if (
            controller is not current_controller
            or not session_id
            or self._selected_mesh_editor_backend() != MESH_EDITOR_BACKEND_RUST
        ):
            return False
        request = {
            "controller": controller,
            "session_id": session_id,
            "process_generation": int(self.standalone_rust_process_generation),
        }
        pending = self.standalone_rust_relaunch_request
        if not (
            isinstance(pending, Mapping)
            and pending.get("controller") is controller
            and pending.get("session_id") == session_id
            and pending.get("process_generation")
            == request["process_generation"]
        ):
            self.standalone_rust_relaunch_request = request
        self._set_rust_status("Mesh Editor is already starting or running.")
        return True

    def _cancel_rust_relaunch_after_dispose(self) -> None:
        self.standalone_rust_relaunch_request = None

    def _resume_rust_relaunch_after_dispose(self) -> None:
        request = self.standalone_rust_relaunch_request
        if not isinstance(request, Mapping):
            return
        # Consume first: every queued user request is attempted at most once.
        self.standalone_rust_relaunch_request = None
        controller = request.get("controller")
        current_controller = getattr(self, "standalone_controller", None)
        if (
            controller is None
            or controller is not current_controller
            or self._selected_mesh_editor_backend() != MESH_EDITOR_BACKEND_RUST
            or str(getattr(controller, "active_session_id", "") or "")
            != str(request.get("session_id", "") or "")
            or int(self.standalone_rust_process_generation)
            != int(request.get("process_generation", -1))
            or self._rust_editor_task_active()
        ):
            return
        self._start_selected_mesh_editor(controller)

    def _rust_finish_protocol_active(self) -> bool:
        return bool(
            self.standalone_rust_protocol_thread is not None
            and str(
                (self.standalone_rust_active_event or {}).get("event", "") or ""
            ).strip().lower()
            == "finish_request"
        )

    def _defer_standalone_close_for_rust_finish(self) -> bool:
        if self.standalone_rust_terminal_close_pending:
            # The protocol worker has already reached its terminal boundary,
            # but its UI-thread close is queued for the next event turn. Keep a
            # replacement open request behind that close so the queued callback
            # cannot tear down the new session after it starts.
            self.standalone_rust_close_session_pending = True
            return True
        if not self._rust_finish_protocol_active():
            return False
        self.standalone_rust_close_session_pending = True
        self._stop_rust_editor_process(
            reason="Cancelling Mesh Editor Finish before closing this mesh session..."
        )
        return True

    def _set_rust_status(
        self,
        message: str,
        *,
        error: bool = False,
        show_host_error: bool = True,
    ) -> None:
        label = getattr(self, "standalone_status_label", None)
        if label is not None:
            label.setText(str(message or ""))
        if (
            error
            and show_host_error
            and not bool(getattr(self, "standalone_rust_ready", False))
        ):
            host = getattr(self, "standalone_native_host_frame", None)
            show_error = getattr(host, "show_error", None)
            if callable(show_error):
                show_error(str(message or ""))
        self.status_message_requested.emit(str(message or ""), bool(error))

    def _background_warmup_owner(self):
        window = self.window() if hasattr(self, "window") else None
        archive = getattr(window, "archive", None)
        return archive if callable(getattr(archive, "hold_background_warmups", None)) else None

    def _hold_background_warmups(self) -> None:
        archive = self._background_warmup_owner()
        if archive is not None:
            hold_warmups_for_mesh_editor_open(archive, self)

    def _release_background_warmups(self) -> None:
        archive = self._background_warmup_owner()
        if archive is not None:
            release_warmups_for_mesh_editor_open(archive)

    def _hold_warmups_for_editor_command(self) -> None:
        """Pause Browse's warm-ups while an editor command the user waits for runs.

        Finder thumbnails, Item Finder icons and Create New Item's preload ran
        through every edit once the editor was ready. On a fresh profile they keep
        several Python threads busy for minutes, and each native reply, autosave and
        file read of the edit waited for Python's lock behind them: a transform on
        the Demenissian Council Robes took 10-14 s (2026-11-23). The open already
        pauses them; commands now do too, until the editor has been idle a moment.
        """

        archive = self._background_warmup_owner()
        if archive is None:
            return
        token = getattr(self, "_editor_command_warmup_token", None)
        if token is None:
            token = self._editor_command_warmup_token = object()
        archive.hold_background_warmups(token)
        self._editor_command_warmups_held = True

    def _release_warmups_after_editor_command(self) -> None:
        if getattr(self, "_editor_command_warmups_held", False):
            QTimer.singleShot(EDITOR_COMMAND_WARMUP_IDLE_MS, self, self._release_editor_command_warmups)

    def _release_editor_command_warmups(self, *, force: bool = False) -> None:
        if not getattr(self, "_editor_command_warmups_held", False):
            return
        if not force and getattr(self, "standalone_rust_protocol_thread", None) is not None:
            return  # a later command is running; its end releases them
        self._editor_command_warmups_held = False
        archive = self._background_warmup_owner()
        release = getattr(archive, "release_background_warmups", None)
        if callable(release):
            try:
                release(self._editor_command_warmup_token)
            except RuntimeError:  # the window closed first
                pass

    def _start_selected_mesh_editor(self, controller: object) -> None:
        if self._defer_rust_editor_for_material_context(controller):
            # Texture resolution is part of the wait; keep warm-ups paused.
            self._hold_background_warmups()
            return
        self._start_rust_editor_requested(controller)

    def _retry_rust_editor_requested(self) -> None:
        if self.standalone_rust_gpu_failed and qprocess_is_running(self.standalone_rust_process):
            # The helper still owns unsaved local edits. Recreate only its GPU
            # device; rebuilding a shadow session here would discard them.
            self._send_rust_message(self._rust_host_message("renderer_retry", request_id=0))
            return
        controller = getattr(self, "standalone_controller", None)
        if controller is None or not str(getattr(controller, "active_session_id", "") or ""):
            retry_request = getattr(self, "archive_session_retry_request", None)
            if retry_request is not None:
                self.open_archive_session(**retry_request)
                return
            file_retry = getattr(self, "standalone_file_retry_request", None)
            if file_retry is not None:
                self.open_mesh_file_session_async(**file_retry)
                return
            self._set_rust_status("Mesh Editor cannot retry because the mesh session is closed.", error=True)
            return
        host = getattr(self, "standalone_native_host_frame", None)
        show_loading = getattr(host, "show_loading", None)
        if callable(show_loading):
            show_loading("Rebuilding a fresh Mesh Editor shadow session...")
        self._start_selected_mesh_editor(controller)

    def _reopen_rust_editor_requested(self) -> None:
        controller = getattr(self, "standalone_controller", None)
        if controller is None or not str(getattr(controller, "active_session_id", "") or ""):
            self._set_rust_status("Mesh Editor cannot reopen because the accepted session is closed.", error=True)
            return
        host = getattr(self, "standalone_native_host_frame", None)
        show_loading = getattr(host, "show_loading", None)
        if callable(show_loading):
            show_loading("Reopening the accepted mesh revision for editing...")
        self._start_selected_mesh_editor(controller)

    def _defer_rust_editor_for_material_context(self, controller: object) -> bool:
        if bool(getattr(self, "edit_item_set", False)) or bool(
            getattr(self, "archive_material_context_verified_for_rust", False)
        ):
            self.standalone_rust_texture_unavailable_reason = ""
            return False
        resolver = getattr(self, "_start_archive_material_context_resolution", None)
        if not callable(resolver) or not resolver():
            return False
        session_id = str(getattr(controller, "active_session_id", "") or "")
        if not session_id:
            return False
        self.standalone_rust_material_wait_session_id = session_id
        self.standalone_rust_material_wait_controller = controller
        self._set_rust_status(
            "Resolving this mesh's textures before Mesh Editor opens..."
        )
        return True

    def _resume_rust_editor_after_material_context(
        self,
        *,
        available: bool,
        reason: str = "",
    ) -> bool:
        expected_session_id = self.standalone_rust_material_wait_session_id
        if not expected_session_id:
            return False
        expected_controller = self.standalone_rust_material_wait_controller
        self.standalone_rust_material_wait_session_id = ""
        self.standalone_rust_material_wait_controller = None
        controller = getattr(self, "standalone_controller", None)
        current_session_id = str(
            getattr(controller, "active_session_id", "") or ""
        )
        if (
            controller is None
            or controller is not expected_controller
            or current_session_id != expected_session_id
        ):
            return True
        if not available and reason:
            authoring_module = import_module("cdmw.services.mesh_rust_authoring")
            concise = str(
                getattr(
                    authoring_module,
                    "concise_rust_texture_unavailable_reason",
                )(reason)
                or ""
            ).strip()
            self.standalone_rust_texture_unavailable_reason = concise
            self._set_rust_status(
                "Mesh Editor is checking matching archive DDS textures while "
                f"its shadow session opens: {concise}",
            )
        elif available:
            self.standalone_rust_texture_unavailable_reason = ""
        self._start_rust_editor_requested(controller)
        return True

    def _cancel_rust_material_context_wait(self) -> None:
        self.standalone_rust_material_wait_session_id = ""
        self.standalone_rust_material_wait_controller = None

    def _rust_theme_payload(
        self,
        *,
        max_translation_bytes: int = RUST_UI_TRANSLATION_MAX_BYTES,
        include_preview_settings: bool = True,
    ) -> dict[str, object]:
        from cdmw.services.mesh_editor_layout import load_mesh_layout
        from cdmw.services.mesh_editor_shortcuts import load_mesh_shortcuts
        from cdmw.services.active_ui_translation import active_ui_localizer
        from cdmw.ui.localization_catalogs_v2 import native_ui_source_keys

        application = QApplication.instance()
        localizer = active_ui_localizer()
        language = str(getattr(localizer, "language_code", "en"))
        # Rust already falls back to source text, so identity entries are
        # omitted. The manifest and translation parts carry the rest whole.
        translations = (
            localizer.translation_snapshot(
                (key for key in native_ui_source_keys()
                 if localizer.translations.get(key, key) != key),
                max_keys=RUST_UI_TRANSLATION_MAX_ENTRIES,
                max_bytes=max_translation_bytes,
            )
            if localizer is not None else {}
        )
        font = application.font() if application is not None else self.font()
        theme_key = str(getattr(self, "theme_key", "graphite") or "graphite")
        palette = {
            str(key): str(value)
            for key, value in get_theme(theme_key).items()
            if key != "label"
        }
        window_colour = QColor(palette.get("window", "#1e1e1e"))
        # The sizes and density every other surface uses (P11): clamped to the one
        # range, with Compact forced on small screens.
        from cdmw.constants import UI_FONT_SIZE_MAX, UI_FONT_SIZE_MIN
        from cdmw.ui.layout_metrics import layout_metrics
        from cdmw.ui.shell.theme_controller import _resolved_app_fonts

        density = str(self.settings.value("appearance/ui_density", "compact") or "compact")
        screen_scale = 1.0
        font_point_size = float(font.pointSizeF())
        if font_point_size <= 0.0:
            font_point_size = float(DEFAULT_UI_FONT_SIZE)
        data_font_point_size = float(DEFAULT_UI_DATA_FONT_SIZE)
        if isinstance(application, QApplication):
            try:
                resolved_font, resolved_data, density, screen_scale = _resolved_app_fonts(application, self.settings)
                font_point_size = float(resolved_font.pointSizeF()) or font_point_size
                data_font_point_size = float(resolved_data.pointSizeF()) or data_font_point_size
            except (AttributeError, RuntimeError, TypeError, ValueError):
                pass
        # The editor draws at this scale: its child window keeps the scale of the
        # monitor it was created on. Use the screen the editor is on, not the primary.
        # Before there is a frame, the main screen decides: this component is no widget.
        host_frame = getattr(self, "standalone_native_host_frame", None)
        if host_frame is not None:
            scale = float(host_frame.devicePixelRatioF())
        else:
            screen = QApplication.primaryScreen()
            scale = float(screen.devicePixelRatio()) if screen is not None else 1.0
        payload = {
            "schema": "cdmw_ui_theme_v1",
            "language": language,
            "translations": translations,
            "layout": load_mesh_layout(self.settings),
            # Its presence tells the editor this host saves shortcuts_changed.
            "shortcuts": load_mesh_shortcuts(self.settings),
            # The palette's chords from the keymap: the editor passes them to CDMW
            # and its own shortcut editor refuses them (P12 E5).
            "app_commands": {"command_palette": _palette_chords(self.settings)},
            "theme": theme_key,
            "variant": "dark" if window_colour.lightnessF() < 0.5 else "light",
            "palette": palette,
            "font_family": font.family(),
            "font_point_size": font_point_size,
            "data_font_point_size": data_font_point_size,
            "font_min_points": UI_FONT_SIZE_MIN,
            "font_max_points": UI_FONT_SIZE_MAX,
            "density": density,
            # The same spacing the Qt stylesheet uses (P11 step 4).
            "layout_metrics": layout_metrics(density, font_point_size, screen_scale).payload(),
            "scale": scale if scale > 0.0 else 1.0,
        }
        if include_preview_settings:
            # Global preview defaults applied on launch or when explicitly changed in
            # Settings / Preview Settings; routine theme updates omit this so
            # in-session Mesh Editor viewport choices stay intact.
            payload["preview_settings"] = _shared_preview_settings()
        return payload

    def _rust_host_scale_changed(self, _scale: float = 0.0) -> None:
        """The editor moved to another screen or its DPI changed: send the new scale."""

        self._send_rust_theme_update()

    def _send_rust_theme_update(self, *, include_preview_settings: bool = False) -> bool:
        """Apply an app appearance change to the already embedded child."""

        if not self.standalone_rust_ready:
            return False
        request_id = self.standalone_rust_host_request_id + 1
        try:
            full_theme = self._rust_theme_payload(include_preview_settings=True)
            digest = rust_theme_digest(full_theme)
            if digest == self.standalone_rust_theme_digest:
                return True
            if include_preview_settings:
                theme = full_theme
            else:
                theme = dict(full_theme)
                theme.pop("preview_settings", None)
            message = self._rust_host_message(
                "theme_update", request_id=request_id, extra={"payload": theme},
            )
            messages = rust_theme_update_messages(
                message,
                line_limit=DOTNET_PROTOCOL_LINE_LIMIT,
                parts_supported=self.standalone_rust_translation_parts_supported,
            )
            if messages is None:
                # An older helper takes one line only: name the limit it imposes.
                # Its current theme and language stay in place.
                self._rust_theme_payload(
                    max_translation_bytes=inline_translation_budget(
                        message, line_limit=DOTNET_PROTOCOL_LINE_LIMIT,
                    ),
                    include_preview_settings=include_preview_settings,
                )
                return False
        except ValueError as exc:
            self._set_rust_status(str(exc), error=True)
            return False
        self.standalone_rust_host_request_id = request_id
        # The helper may hold part of this update now, so only a completed send
        # makes the theme current; anything less is sent again in full.
        self.standalone_rust_theme_digest = ""
        for item in messages:
            if not self._send_rust_message(item):
                return False
        self.standalone_rust_theme_digest = digest
        return True

    def _prime_rust_preview_material_context(self, controller: object) -> int:
        return self._rust_preview_material_prime_call(controller)()

    def _rust_preview_material_prime_call(self, controller: object):
        """Gather the prime's inputs here (UI thread); the returned call runs on the prepare worker."""

        preview_model = getattr(
            self,
            "standalone_archive_material_preview_model",
            None,
        )
        prime = getattr(
            import_module("cdmw.services.mesh_rust_authoring"),
            "prime_rust_mesh_preview_context",
        )
        archive_texture_indexes = getattr(self, "_archive_texture_indexes", None)
        try:
            _path_index, basename_index = (
                archive_texture_indexes()
                if callable(archive_texture_indexes)
                else ({}, {})
            )
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
            basename_index = {}
        current_target = getattr(self, "_current_target_entry", None)
        target_entry = (
            current_target()
            if callable(current_target)
            else getattr(self, "current_archive_selection", None)
        )
        from .host_archive_choice import _owner
        from .replacement_flow import _resident_archive_source

        arguments = {
            "archive_source": _resident_archive_source(_owner(self)),
            "material_package_path": getattr(self, "archive_material_context_package_path", ""),
            "unavailable_reason": self.standalone_rust_texture_unavailable_reason,
            "target_entry": target_entry,
            "entries_by_basename": basename_index,
            "physics_profile_context": getattr(self, "archive_physics_profile_context", None),
        }
        return lambda: int(prime(controller, preview_model, **arguments))

    def _start_rust_editor_requested(self, controller: object) -> None:
        if self._rust_editor_task_active():
            if self._queue_rust_relaunch_after_dispose(controller):
                return
            self._set_rust_status("Mesh Editor is already starting or running.")
            return
        started = time.perf_counter()
        resolution = self._rust_executable_resolution()
        (
            executable_text,
            executable_signature,
            incompatibility_reason,
        ) = self._validate_rust_executable_resolution(resolution)
        validated = time.perf_counter()
        self.standalone_rust_checked_executable = executable_text
        self.standalone_rust_checked_executable_signature = executable_signature
        self.standalone_rust_incompatible_reason = incompatibility_reason
        if (
            not bool(getattr(resolution, "is_file", False))
            or not executable_text
            or incompatibility_reason
        ):
            reason = incompatibility_reason or "cdmw_mesh_lab.exe was not found"
            self._set_rust_status(f"Mesh Editor unavailable: {reason}.", error=True)
            self._sync_mesh_editor_backend_controls()
            return
        try:
            # The prime itself (about 35 ms for the upper body) runs first on the
            # prepare worker; only its inputs are gathered here (P4 V1).
            prime_material_context = self._rust_preview_material_prime_call(controller)
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
            self._set_rust_status(
                f"Mesh Editor could not bind the resolved preview textures: {exc}",
                error=True,
            )
            self._sync_mesh_editor_backend_controls()
            return
        gathered = time.perf_counter()
        _record_open_step_timings(self, validate_ms=(validated - started) * 1000,
                                  prime_inputs_ms=(gathered - validated) * 1000)
        try:
            theme = self._rust_theme_payload()
        except ValueError as exc:
            self._set_rust_status(str(exc), error=True)
            self._sync_mesh_editor_backend_controls()
            return
        self.standalone_rust_process_generation += 1
        self.standalone_rust_prepare_request_id += 1
        expected_session_id = str(
            getattr(controller, "active_session_id", "") or ""
        )
        expected_service = getattr(controller, "mesh_service", None)
        if (
            controller is not getattr(self, "standalone_controller", None)
            or not expected_session_id
            or expected_service is None
        ):
            self._set_rust_status(
                "Mesh Editor could not start because the selected mesh session changed.",
                error=True,
            )
            self._sync_mesh_editor_backend_controls()
            return
        self.standalone_rust_target_controller = controller
        self.standalone_rust_executable_path = Path(executable_text)
        self.standalone_rust_launch_executable_signature = executable_signature
        self.standalone_rust_session_root = self.standalone_rust_owned_root / f"session-{uuid4().hex}"
        if not self.standalone_rust_stale_sessions_swept:
            self.standalone_rust_stale_sessions_swept = True
            _sweep_stale_editor_sessions(self.standalone_rust_owned_root)
        host = getattr(self, "standalone_native_host_frame", None)
        show_loading = getattr(host, "show_loading", None)
        if callable(show_loading):
            show_loading("Preparing the embedded Mesh Editor...")
        self._reset_rust_protocol_state()
        request_id = self.standalone_rust_prepare_request_id
        process_generation = self.standalone_rust_process_generation
        self.standalone_rust_prepare_active_request_id = request_id
        self.standalone_rust_discard_requested = False
        self.standalone_rust_discard_event = threading.Event()
        self.standalone_rust_prepare_controller = controller
        self.standalone_rust_prepare_service = expected_service
        self.standalone_rust_prepare_session_id = expected_session_id
        self.standalone_rust_prepare_process_generation = process_generation
        self._hold_background_warmups()
        worker_type = getattr(
            import_module("cdmw.workers.mesh_rust_editor_workers"),
            "MeshRustSessionPrepareWorker",
        )
        worker = worker_type(
            request_id,
            controller,
            self.standalone_rust_session_root,
            process_generation=process_generation,
            theme=theme,
            **self._hair_start_options(),
            **({"item_set_contexts": self.item_set_contexts} if self.item_set_contexts else {}),
            **({"edit_item_set": True} if getattr(self, "edit_item_set", False) else {}),
            before_prepare=prime_material_context,
            discarded=self.standalone_rust_discard_event,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.prepared.connect(self._handle_rust_session_prepared)
        worker.progress.connect(self._handle_rust_session_prepare_progress)
        worker.error.connect(self._handle_rust_session_prepare_error)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(
            lambda current=thread: self._handle_rust_prepare_thread_finished(current)
        )
        thread.finished.connect(thread.deleteLater)
        self.standalone_rust_prepare_worker = worker
        self.standalone_rust_prepare_thread = thread
        self._set_rust_status("Preparing an isolated Mesh Editor session...")
        self._sync_mesh_editor_backend_controls(task_active=True)
        if not self._rust_prepare_context_is_current(
            request_id=request_id,
            controller=controller,
            service=expected_service,
            session_id=expected_session_id,
            process_generation=process_generation,
        ):
            self._stop_rust_session_prepare(invalidate=True)
            self.standalone_rust_prepare_worker = None
            self.standalone_rust_prepare_thread = None
            worker.deleteLater()
            thread.deleteLater()
            self._reset_rust_session_references()
            self._set_rust_status(
                "Mesh Editor preparation was cancelled because the mesh session changed.",
                error=True,
            )
            self._sync_mesh_editor_backend_controls()
            return
        thread.start()

    def _handle_rust_session_prepare_progress(self, request_id: int, message: str) -> None:
        if not self._rust_prepare_context_is_current(
            request_id=request_id,
            controller=self.standalone_rust_prepare_controller,
            service=self.standalone_rust_prepare_service,
            session_id=self.standalone_rust_prepare_session_id,
            process_generation=self.standalone_rust_prepare_process_generation,
        ):
            return
        host = getattr(self, "standalone_native_host_frame", None)
        if host is not None:
            host.show_loading(message)
        self._set_rust_status(message)

    def _rust_prepare_context_is_current(
        self,
        *,
        request_id: int,
        controller: object,
        service: object,
        session_id: str,
        process_generation: int,
    ) -> bool:
        current_controller = getattr(self, "standalone_controller", None)
        return bool(
            request_id == self.standalone_rust_prepare_request_id
            and request_id == self.standalone_rust_prepare_active_request_id
            and controller is self.standalone_rust_prepare_controller
            and controller is self.standalone_rust_target_controller
            and controller is current_controller
            and service is self.standalone_rust_prepare_service
            and service is getattr(current_controller, "mesh_service", None)
            and str(getattr(current_controller, "active_session_id", "") or "")
            == session_id
            and session_id == self.standalone_rust_prepare_session_id
            and process_generation == self.standalone_rust_process_generation
            and process_generation
            == self.standalone_rust_prepare_process_generation
            and not self.standalone_rust_closing
        )

    def _stop_rust_session_prepare(self, *, invalidate: bool) -> None:
        active_request_id = self.standalone_rust_prepare_active_request_id
        worker = self.standalone_rust_prepare_worker
        if worker is not None and (not invalidate or active_request_id):
            stop = getattr(worker, "stop", None)
            if callable(stop):
                try:
                    stop()
                except RuntimeError:
                    pass
        if not invalidate:
            return
        if active_request_id:
            if self.standalone_rust_prepare_request_id == active_request_id:
                self.standalone_rust_prepare_request_id += 1
            self.standalone_rust_prepare_active_request_id = 0
        self.standalone_rust_prepare_controller = None
        self.standalone_rust_prepare_service = None
        self.standalone_rust_prepare_session_id = ""
        self.standalone_rust_prepare_process_generation = 0

    def _reset_rust_protocol_state(self) -> None:
        self.standalone_rust_protocol_queue.clear()
        self.standalone_rust_protocol_events.clear()
        self.standalone_rust_stdout_buffer = b""
        self.standalone_rust_stderr_tail = ""
        self.standalone_rust_stderr_diagnostic = ""
        self.standalone_rust_stderr_partial = ""
        self.standalone_rust_stderr_in_backtrace = False
        self.standalone_rust_last_client_request_id = 0
        self.standalone_rust_last_refusal = (0, "")
        self.standalone_rust_host_request_id = 0
        self.standalone_rust_hello_received = False
        self.standalone_rust_ready = False
        self.standalone_rust_translation_parts_supported = False
        self.standalone_rust_host_commands_supported = False
        self.standalone_rust_host_edit_commands_supported = False
        self.standalone_rust_host_panel_commands_supported = False
        self.standalone_rust_host_output_commands_supported = False
        self.standalone_rust_camera_supported = False
        self.standalone_rust_camera = None
        self.standalone_rust_view_state_supported = False
        self.standalone_rust_view_look_supported = False
        self.standalone_rust_view_state = None
        self.standalone_rust_editor_controls = frozenset()
        self.standalone_rust_editor_control_answers = {}
        self.standalone_rust_highlight_part_supported = False
        self.standalone_rust_highlighted_part = None  # a new helper lights nothing yet
        self.standalone_rust_theme_digest = ""
        self.standalone_rust_closing = False
        self.standalone_rust_finish_accepted = False
        self.standalone_rust_failure_reported = False
        self.standalone_rust_process_error_reported = False
        self.standalone_rust_helper_cancelled = False
        self.standalone_rust_cancel_failure = ""
        self.standalone_rust_stop_after_protocol = False
        self.standalone_rust_ready_timer.stop()
        self.standalone_rust_finish_timer.stop()

    def _handle_rust_session_prepared(
        self,
        request_id: int,
        session: object,
    ) -> None:
        controller = self.standalone_rust_prepare_controller
        service = self.standalone_rust_prepare_service
        session_id = self.standalone_rust_prepare_session_id
        process_generation = self.standalone_rust_prepare_process_generation
        context_is_current = bool(
            controller is not None
            and service is not None
            and self._rust_prepare_context_is_current(
                request_id=request_id,
                controller=controller,
                service=service,
                session_id=session_id,
                process_generation=process_generation,
            )
            and str(getattr(session, "authoritative_session_id", "") or "")
            == session_id
            and getattr(session, "authoritative_service", None) is service
            and int(getattr(session, "process_generation", 0) or 0)
            == process_generation
        )
        if not context_is_current:
            if request_id == self.standalone_rust_prepare_active_request_id:
                self._stop_rust_session_prepare(invalidate=True)
            if getattr(self, "standalone_rust_discard_requested", False):
                # The user chose Discard while it opened: its recovery point goes too.
                self.standalone_rust_discard_requested = False
                session.discard_requested = True
            self._start_rust_dispose_worker(session, session.root)
            return
        self.standalone_rust_prepare_active_request_id = 0
        self.standalone_rust_prepare_controller = None
        self.standalone_rust_prepare_service = None
        self.standalone_rust_prepare_session_id = ""
        self.standalone_rust_prepare_process_generation = 0
        self.standalone_rust_authoring_session = session
        self.standalone_rust_session_root = session.root
        from cdmw.ui.mesh_editor.shared_history_routing import attach_shared_history

        attach_shared_history(self, session)
        from cdmw.ui.mesh_editor.tattoo_flow import attach_kept_tattoos

        attach_kept_tattoos(self, session)
        self._show_session_textures(session.root)
        self.standalone_rust_parked = False  # a new session is never parked (P15)
        self.standalone_rust_unpark_requested = False
        self.standalone_rust_texture_unavailable_reason = str(
            getattr(session, "texture_unavailable_reason", "") or ""
        ).strip()
        budget_notice = str(getattr(session, "item_set_budget_notice", "") or "")
        if budget_notice:
            # Said before the editor shows, and kept in the activity log (P5).
            self._set_rust_status(budget_notice, error=False)
            notice = getattr(self, "status_message_requested", None)
            if notice is not None and hasattr(notice, "emit"):
                notice.emit(budget_notice, False)
        self._launch_rust_editor_process(session)
        problem = str(getattr(session, "recovery_problem", "") or "")
        if problem:
            self._set_rust_status(problem, error=True)
            # The status line is overwritten by the next message; the shell's activity
            # log keeps it (section 8.8 R13).
            notice = getattr(self, "status_message_requested", None)
            if notice is not None and hasattr(notice, "emit"):
                notice.emit(problem, True)
        elif float(getattr(session, "recovered_edits_at", 0.0) or 0.0) > 0.0:
            self._set_rust_status(
                "Mesh Editor continued from edits that were not finished before CDMW closed. "
                "Undo returns to the draft as it was last finished."
            )

    def _handle_rust_session_prepare_error(self, request_id: int, message: str) -> None:
        if request_id != self.standalone_rust_prepare_request_id:
            return
        self._stop_rust_session_prepare(invalidate=True)
        self._set_rust_status(f"Mesh Editor could not prepare its shadow session: {message}", error=True)
        self.standalone_rust_target_controller = None
        self.standalone_rust_dispose_pending = True

    def _handle_rust_prepare_thread_finished(self, thread: QThread) -> None:
        if self.standalone_rust_prepare_thread is not thread:
            return
        abandoned_prepare = bool(self.standalone_rust_prepare_active_request_id)
        self.standalone_rust_prepare_thread = None
        self.standalone_rust_prepare_worker = None
        if abandoned_prepare:
            self._stop_rust_session_prepare(invalidate=True)
            self._reset_rust_session_references()
            self._set_rust_status(
                "Mesh Editor preparation was cancelled because the mesh session changed.",
                error=True,
            )
        if self.standalone_rust_dispose_pending and self.standalone_rust_process is None:
            self._schedule_rust_session_dispose()
        self._sync_mesh_editor_backend_controls()


    def _schedule_rust_session_dispose(self) -> None:
        self._stop_rust_session_prepare(invalidate=True)
        if (
            self.standalone_rust_process is not None
            or self.standalone_rust_protocol_thread is not None
            or self.standalone_rust_prepare_thread is not None
        ):
            self.standalone_rust_dispose_pending = True
            return
        session = self.standalone_rust_authoring_session
        root = self.standalone_rust_session_root
        if root is None:
            if (
                self.standalone_rust_dispose_thread is None
                and not self.standalone_rust_dispose_queue
            ):
                self._reset_rust_session_references()
            return
        pbr_keeper = getattr(self, "_pbr_paint_edit_keeping", None)
        stage_before_dispose = getattr(pbr_keeper, "stage_session_edit_before_dispose", None)
        if callable(stage_before_dispose):
            stage_before_dispose(root)
        self._start_rust_dispose_worker(session, root)

    def _rust_dispose_request_is_known(
        self,
        session: object | None,
        root: Path,
    ) -> bool:
        if (
            self.standalone_rust_dispose_thread is not None
            and self.standalone_rust_dispose_active_session is session
            and self.standalone_rust_dispose_active_root == root
        ):
            return True
        return any(
            queued_session is session and queued_root == root
            for queued_session, queued_root in self.standalone_rust_dispose_queue
        )

    def _start_rust_dispose_worker(
        self,
        session: object | None,
        root: Path,
    ) -> None:
        root = Path(root)
        if self.standalone_rust_dispose_thread is not None:
            if not self._rust_dispose_request_is_known(session, root):
                self.standalone_rust_dispose_queue.append((session, root))
            self.standalone_rust_dispose_pending = bool(
                self.standalone_rust_dispose_queue
            )
            return
        worker_type = getattr(
            import_module("cdmw.workers.mesh_rust_editor_workers"),
            "MeshRustSessionDisposeWorker",
        )
        worker = worker_type(session, root, self.standalone_rust_owned_root)
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.error.connect(
            lambda message: self._set_rust_status(
                f"Mesh Editor cleanup warning: {message}",
                error=True,
                show_host_error=False,
            )
        )
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(
            lambda current=thread: self._handle_rust_dispose_thread_finished(current)
        )
        thread.finished.connect(thread.deleteLater)
        self.standalone_rust_dispose_pending = bool(self.standalone_rust_dispose_queue)
        self.standalone_rust_dispose_active_session = session
        self.standalone_rust_dispose_active_root = root
        self.standalone_rust_dispose_worker = worker
        self.standalone_rust_dispose_thread = thread
        thread.start()

    def _handle_rust_dispose_thread_finished(self, thread: QThread) -> None:
        if self.standalone_rust_dispose_thread is not thread:
            return
        disposed_session = self.standalone_rust_dispose_active_session
        disposed_root = self.standalone_rust_dispose_active_root
        self.standalone_rust_dispose_thread = None
        self.standalone_rust_dispose_worker = None
        self.standalone_rust_dispose_active_session = None
        self.standalone_rust_dispose_active_root = None
        current_root = self.standalone_rust_session_root
        if (
            disposed_root is not None
            and self.standalone_rust_authoring_session is disposed_session
            and current_root is not None
            and Path(current_root) == disposed_root
        ):
            self._reset_rust_session_references()
        if self.standalone_rust_dispose_queue:
            queued_session, queued_root = self.standalone_rust_dispose_queue.pop(0)
            self.standalone_rust_dispose_pending = bool(
                self.standalone_rust_dispose_queue
            )
            self._start_rust_dispose_worker(queued_session, queued_root)
        else:
            self.standalone_rust_dispose_pending = False
        self._sync_mesh_editor_backend_controls()
        if (
            self.standalone_rust_dispose_thread is None
            and not self.standalone_rust_dispose_queue
        ):
            self._resume_rust_relaunch_after_dispose()

    def _hair_session_active(self) -> bool:
        if getattr(self, "_pending_hair_start", None) is not None:
            return True
        session = getattr(self, "standalone_rust_authoring_session", None)
        if session is not None and not bool(getattr(session, "closed", False)):
            if bool(getattr(session, "hair_start_mode", "")):
                return True
            try:
                shadow_service = getattr(session, "shadow_service", None)
                shadow_id = str(getattr(session, "shadow_session_id", "") or "")
                if shadow_service is not None and shadow_id:
                    if getattr(shadow_service._session(shadow_id), "hair_state", None) is not None:
                        return True
            except (AttributeError, KeyError, RuntimeError, TypeError):
                pass
        controller = getattr(self, "standalone_controller", None)
        if controller is not None:
            try:
                mesh_service = getattr(controller, "mesh_service", None)
                active_id = str(getattr(controller, "active_session_id", "") or "")
                if mesh_service is not None and active_id:
                    if getattr(mesh_service._session(active_id), "hair_state", None) is not None:
                        return True
            except (AttributeError, KeyError, RuntimeError, TypeError):
                pass
        return False

    def _refresh_textures_panel_availability(self) -> None:
        sync = getattr(self, "_sync_textures_panel_availability", None)
        if callable(sync):
            sync(self._hair_session_active())

    def _show_session_textures(self, session_root) -> None:
        """The Textures panel follows the document's session (step 8)."""

        dock = _host_textures_panel(self)
        if dock is not None:
            dock.show_session(session_root)
        self._refresh_textures_panel_availability()

    def _reset_rust_session_references(self) -> None:
        self._stop_rust_session_prepare(invalidate=True)
        self._show_session_textures(None)
        live = getattr(self, "_live_texture_updates", None)
        if live is not None:
            live.detach()  # the edits stay with the document (Finish, then Build Mod)
        self.standalone_rust_authoring_session = None
        self.standalone_rust_target_controller = None
        self.standalone_rust_session_root = None
        self.standalone_rust_executable_path = None
        self.standalone_rust_launch_executable_signature = ""
        self.standalone_rust_launch_parent_hwnd = 0
        self.standalone_rust_child_hwnd = 0
        self.standalone_rust_texture_unavailable_reason = ""
        self.standalone_rust_dispose_pending = False
        self.standalone_rust_closing = False
        self.standalone_rust_close_session_pending = False
        self.standalone_rust_terminal_close_pending = False
        self._refresh_textures_panel_availability()


__all__ = [
    "MESH_EDITOR_BACKEND_RUST",
    "MESH_EDITOR_BACKEND_SETTING",
    "MESH_EDITOR_BACKEND_VORTICE",
    "MeshEditorRustEditorMixin",
]


def _host_panel(editor: object, name: str):
    """One of the host's step 8 panels (the Mesh Editor tab has them; Browse Archives does not)."""

    panel = getattr(editor, name, None)
    try:
        return panel() if callable(panel) else None
    except AttributeError:
        return None


def _host_textures_panel(editor: object):
    """The host's Textures panel."""

    return _host_panel(editor, "_textures_panel")
