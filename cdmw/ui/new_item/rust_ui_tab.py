"""Create New Item's Rust presentation over the retained offscreen Qt workflow."""

from __future__ import annotations

import hashlib
import json
import time
import weakref

from PySide6.QtCore import QByteArray, QElapsedTimer, QEvent, QProcess, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from shiboken6 import isValid

from cdmw.services.new_item_rust_protocol import JsonLineReader, PROTOCOL, PresentationProtocolError, encode_message
from cdmw.services.new_item_rust_runtime import prepare_new_item_ui
from cdmw.services.active_ui_translation import active_ui_localizer
from cdmw.ui.mesh_editor.rust_host import RustMeshEditorHostFrame
from cdmw.ui.new_item.rust_ui_bridge import NewItemPresentationBridge
from cdmw.ui.new_item.rust_ui_document import theme_snapshot
from cdmw.ui.new_item.rust_ui_dialogs import PresentationDialogs
from cdmw.ui.new_item.rust_ui_portals import PreviewPortals
from cdmw.workers.utility_workers import UtilityWorker

# What wgpu and DXGI print when the graphics device is removed or reset under the interface.
_DEVICE_RESET_SIGNS = (
    "device instance has been suspended", "DEVICE_REMOVED", "DEVICE_RESET", "DEVICE_HUNG",
    "0x887A0005", "0x887A0006", "0x887A0007", "Parent device is lost", "Device lost", "device lost",
    "Invalid surface", "Surface::configure", "Validation Error", "preview's renderer is not ready",
    "shared preview helper stopped",
)


def _palette_chords() -> list[str]:
    try:
        from cdmw.services.settings_service import app_settings
        from cdmw.ui.commands.helper_keys import palette_chords

        return palette_chords(app_settings())
    except Exception:
        return ["Ctrl+Shift+P"]


def _follow_keymap(tab: "RustNewItemStudioTab") -> None:
    """Send the palette's new keys as soon as the keymap is saved (review of 9ff3c4bd8).

    The page's state carries them; its fingerprint changes, so the next publish
    sends it. A closed tab drops out: the listener holds it weakly.
    """

    from cdmw.services.keymap_store import on_keymap_saved

    reference = weakref.ref(tab)

    def keymap_saved(_settings) -> None:
        current = reference()
        if current is not None and isValid(current):
            QTimer.singleShot(0, current, current._publish_state)

    on_keymap_saved(keymap_saved)


class RustNewItemStudioTab(QWidget):
    status_message_requested = Signal(str, bool)
    open_archive_entry_requested = Signal(str)
    _input_received = Signal(object)

    def __init__(self, parent=None, *, window=None, service=None, workflow=None,
                 tool_key="new_item_studio", title="Create New Item", show_live_link=False):
        super().__init__(parent)
        self.setObjectName(tool_key)
        self._window = window
        self._title = title
        if workflow is None:
            from cdmw.ui.new_item.tab import NewItemStudioTab

            workflow = NewItemStudioTab(window=window, service=service)
        self.workflow = workflow
        self.workflow.hide()
        self.workflow.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.controller = self.workflow.controller
        self.log = self.workflow.log
        self.workflow.status_message_requested.connect(self.status_message_requested.emit)
        if hasattr(self.workflow, 'open_archive_entry_requested'):
            self.workflow.open_archive_entry_requested.connect(self.open_archive_entry_requested.emit)
        self._closed = False
        self._rust_mode = False
        self._process = None
        self._engine_page_refusals: dict[int, bool] = {}
        from cdmw.ui.preview.engine_viewport import engine_page_factory
        self._process_factory = engine_page_factory(
            self._engine_page_refusals,
            fallback=lambda owner: QProcess(owner),
        )
        self._prepare_thread = None
        self._prepare_worker = None
        self._launch = None
        self._ready = False
        self._first_frame_ready = False
        self._prewarming = False
        self._snapshot_prewarm_requested = False
        self._stopping = False
        self._restart_pending = False
        self._device_resets = []
        self._consecutive_failures = 0
        self._last_error_incident = None
        self._last_failure = ""
        self._reader = JsonLineReader()
        self._stderr = ""
        self._sent_generation = 0
        self._received_generation = 0
        self._rendered_generation = 0
        self._state_fingerprint = b""
        self._host_asset_ids: set[str] = set()
        self._state_delivery = QElapsedTimer()
        self._frame_delivery = QElapsedTimer()
        _follow_keymap(self)
        self._bridge = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.live_link_pick_button = None
        self.live_link_preview_button = None
        self._host = RustMeshEditorHostFrame()
        self._host.setObjectName("NewItemRustHost")
        self._host.show_loading(f"Preparing {title}…")
        self._host.retry_requested.connect(self._retry)
        self._host.report_error_requested.connect(self._open_error_report)
        self._host.focus_requested.connect(lambda: self._send({"type": "focus"}))
        layout.addWidget(self._host, 1)
        self._portals = PreviewPortals(self._host)
        self._dialogs = PresentationDialogs(self.workflow, self)
        self._dialogs.changed.connect(self._publish_state)
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._publish_state)
        self._startup_deadline = QTimer(self)
        self._startup_deadline.setSingleShot(True)
        self._startup_deadline.timeout.connect(
            lambda: self._fail("The Rust interface did not finish starting within 30 seconds.", hard=False)
        )
        self._stop_deadline = QTimer(self)
        self._stop_deadline.setSingleShot(True)
        self._stop_deadline.timeout.connect(self._kill_process)
        self._resize_sync_timer = QTimer(self)
        self._resize_sync_timer.setSingleShot(True)
        self._resize_sync_timer.setInterval(250)
        self._resize_sync_timer.timeout.connect(self._sync_after_resize)
        self._retry_recovery_timer = QTimer(self)
        self._retry_recovery_timer.setSingleShot(True)
        self._retry_recovery_timer.setInterval(15000)
        self._retry_recovery_timer.timeout.connect(self._mark_recovered)
        self._input_received.connect(self._dispatch_input, Qt.QueuedConnection)

    def prefill_template(self, key):
        self.workflow.prefill_template(key)
        self._state_fingerprint = b""
        self._publish_state()

    def open_model_source(self, path):
        self.workflow.open_model_source(path)
        self._state_fingerprint = b""
        self._publish_state()

    def continue_item_package(self, launch):
        self.workflow.continue_item_package(launch)
        self._state_fingerprint = b""
        self._publish_state()

    def prewarm(self):
        """Prepare the template workspace and renderer after shell startup."""
        if self._closed:
            return
        # The shell calls this after startup even if this was the restored tab
        # or an early click already started the renderer. Reuse any snapshot or
        # read in progress, and leave a failed automatic read available for Retry.
        if not self._snapshot_prewarm_requested:
            self._snapshot_prewarm_requested = True
            if self.controller.snapshot is None and not self.controller.busy:
                self.workflow.start_snapshot()
        if self.isVisible() or self._bridge is not None:
            return
        self._prewarming = True
        self.use_rust()

    def _finder_warmup(self):
        archive = getattr(self._window, "archive", None)
        return getattr(archive, "archive_character_finder_warmup_controller", None)

    def _hold_finder_warmup(self, hold):
        """Body & Face Finder's background thumbnails pause while this page is in front.

        They prepare hundreds of models through the same archive worker and render in
        the same preview process as this page's own preview, which then waited behind
        them for minutes after a template was picked."""
        warmup = self._finder_warmup()
        if warmup is None:
            return
        try:
            if hold:
                warmup.pause(self, cancel_active=True)
            else:
                warmup.resume(self)
        except RuntimeError:
            pass  # torn down with the archive browser

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._hold_finder_warmup(True)
        read_on_open = getattr(self.workflow, "read_on_open", None)
        if callable(read_on_open) and not self._closed:
            QTimer.singleShot(0, self.workflow, read_on_open)
        if self._bridge is None and not self._closed:
            self.use_rust()
        elif self._rust_mode and not self._closed:
            self.workflow.show()
            if self._process is not None and not self._stopping and not self._first_frame_ready:
                self._startup_deadline.start(30000)
            if self._ready:
                if self._sent_generation > self._received_generation:
                    self._state_delivery.start()
                if self._first_frame_ready and self._sent_generation > self._rendered_generation:
                    self._frame_delivery.start()
                if self._first_frame_ready and self._consecutive_failures > 0:
                    self._retry_recovery_timer.start(15000)
                self._timer.start()
                self._state_fingerprint = b""
                self._publish_state()

    def hideEvent(self, event):  # noqa: N802
        super().hideEvent(event)
        self._hold_finder_warmup(False)
        if self._rust_mode:
            # A hidden child does not render its first frame. Resume its startup
            # and acknowledgement budgets when this workspace is shown again.
            self._startup_deadline.stop()
            self._resize_sync_timer.stop()
            self._retry_recovery_timer.stop()
            self._frame_delivery.invalidate()
            self._timer.stop()
            self.workflow.hide()

    @Slot()
    def use_rust(self):
        if self._closed or self._dialogs.dialogs() or self._dialogs.native_modal():
            return
        if self._rust_mode and not self._stopping and (self._process is not None or self._prepare_thread is not None):
            return
        self._rust_mode = True
        self.workflow.setParent(None, Qt.Tool | Qt.FramelessWindowHint)
        localizer = active_ui_localizer()
        if localizer is not None:
            localizer.register_root(self.workflow)
        self.workflow.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.workflow.resize(max(800, self.width()), max(600, self.height() - 40))
        self.workflow.setPalette(self.palette())
        self.workflow.setFont(self.font())
        self.workflow.show()
        self._dialogs.active = True
        if self._process is None and self._prepare_thread is None:
            self._start_prepare()
        elif self._stopping:
            self._restart_pending = True

    @Slot()
    def use_classic(self):
        """Keep older callers on Rust; the Classic presentation is disabled."""
        self.use_rust()

    def _start_prepare(self):
        self._stopping = False
        self._restart_pending = False
        self._bridge = NewItemPresentationBridge(self.workflow, dialogs=self._dialogs.dialogs,
                                                 native_modal=self._dialogs.native_modal)
        self._host.show_loading("Checking the Rust helper and preparing the interface…")
        session = self._bridge.session
        worker = UtilityWorker(lambda log, stop: prepare_new_item_ui(session, log, stop), task_accepts_cancel=True)
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(self._launch_ready)
        worker.error.connect(self._prepare_failed)
        worker.finished.connect(thread.quit, Qt.DirectConnection)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(self._prepare_finished)
        thread.finished.connect(thread.deleteLater)
        self._prepare_thread, self._prepare_worker = thread, worker
        thread.start()

    @Slot(object)
    def _launch_ready(self, launch):
        if self._closed or not self._rust_mode or self._stopping:
            launch.cleanup()
            return
        self._launch = launch
        self._ready = False
        self._first_frame_ready = False
        self._stopping = False
        self._reader = JsonLineReader()
        self._stderr = ""
        self._state_fingerprint = b""
        self._host_asset_ids.clear()
        self._sent_generation = self._received_generation = self._rendered_generation = 0
        self._frame_delivery.invalidate()
        self._resize_sync_timer.stop()
        # A page of Browse's helper process when it can open one (P4 V5).
        process = self._process_factory(self)
        self._process = process
        process.setProcessChannelMode(QProcess.SeparateChannels)
        process.readyReadStandardOutput.connect(self._read_stdout)
        process.readyReadStandardError.connect(self._read_stderr)
        process.finished.connect(self._process_finished)
        process.errorOccurred.connect(self._process_error)
        parent_hwnd = self._host.prepare_launch()
        self._host.show_loading(f"Preparing {self._title}…")
        process.setProgram(launch.executable)
        process.setArguments(["--cdmw-new-item-session", str(launch.manifest), "--embedded-parent-hwnd", str(parent_hwnd)])
        process.start()
        if self.isVisible() or self._prewarming:
            self._startup_deadline.start(30000)

    @Slot(str)
    def _prepare_failed(self, message):
        if self._rust_mode and not self._closed and not self._stopping:
            self._fail(message, hard=True)

    @Slot()
    def _prepare_finished(self):
        self._prepare_thread = self._prepare_worker = None
        self._restart_if_idle()

    def _restart_if_idle(self):
        if (self._restart_pending and self._rust_mode and not self._closed
                and self._process is None and self._prepare_thread is None):
            self._start_prepare()

    @Slot()
    def _read_stderr(self):
        if self._process is not None:
            raw = self._process.readAllStandardError()
            if isinstance(raw, (QByteArray, bytes, bytearray, memoryview)):
                self._stderr = (self._stderr + bytes(raw).decode("utf-8", errors="replace"))[-8000:]

    @Slot()
    def _read_stdout(self):
        if self._process is None:
            return
        try:
            for message in self._reader.feed(bytes(self._process.readAllStandardOutput())):
                self._handle_message(message)
        except (PresentationProtocolError, ValueError, TypeError) as error:
            self._fail(str(error), hard=True)

    def _handle_message(self, message):
        if self._bridge is None or message.get("session") != self._bridge.session:
            raise PresentationProtocolError("The Rust interface reported a different session.")
        kind = message.get("type")
        if kind == "ready":
            attached, reason = self._host.attach_child_window(message.get("child_hwnd", 0),
                int(self._process.processId()), message.get("embedded_parent_hwnd", 0), reveal=False)
            if not attached:
                self._fail(reason, hard=True)
                return
            self._ready = True
            self._host._focus_request_supported = "host_focus_v1" in message.get("capabilities", ())
            if self.isVisible() or self._prewarming:
                self._timer.start()
                self._publish_state()
        elif kind == "input":
            self._input_received.emit(message)
        elif kind == "state_received":
            generation = message.get("generation")
            if type(generation) is not int or not self._received_generation <= generation <= self._sent_generation:
                raise PresentationProtocolError("Invalid presentation state acknowledgement.")
            self._received_generation = generation
            if not self._first_frame_ready:
                self._host.request_first_frame()
            if self._prewarming and generation == self._sent_generation:
                self._prewarming = False
                if not self.isVisible():
                    # Hidden preparation can idle without normal paint events;
                    # restore the first-frame deadline when the tab opens.
                    self._startup_deadline.stop()
                    self._timer.stop()
                    self.workflow.hide()
        elif kind == "layout":
            generation = message.get("generation")
            if type(generation) is int and 0 <= generation <= self._sent_generation:
                self._rendered_generation = max(self._rendered_generation, generation)
                if self._rendered_generation >= self._sent_generation:
                    self._frame_delivery.invalidate()
            self._resize_sync_timer.stop()
            if generation == self._sent_generation and self._rust_mode:
                # The native window's ready message precedes its first frame.
                # Layout is emitted only after rendering this state has completed.
                if not self._first_frame_ready:
                    self._first_frame_ready = True
                    self._startup_deadline.stop()
                    self._host.show_editor()
                    if self._consecutive_failures > 0 and self.isVisible():
                        self._retry_recovery_timer.start(15000)
                if self.isVisible():
                    self._portals.update(self._bridge.document, message)
        elif kind == "failed":
            reason = str(message.get("message", "The Rust renderer stopped."))
            self._last_failure = reason
            if any(sign in reason for sign in _DEVICE_RESET_SIGNS) and self._can_recover_now():
                self._schedule_device_reset_recovery()
                self._stop_renderer()
            else:
                self._fail(reason, hard=True)
        elif kind == "app_shortcut":
            # A chord that belongs to CDMW, pressed with focus in this page (P12).
            if message.get("command") == "command_palette":
                from cdmw.ui.commands.palette import open_command_palette

                open_command_palette(self.window())
        else:
            raise PresentationProtocolError("Unknown Rust presentation message.")

    @Slot(object)
    def _dispatch_input(self, message):
        if not self._rust_mode or self._closed or self._stopping or self._bridge is None:
            return
        bridge = self._bridge
        try:
            response = bridge.dispatch(message)
            self._send(response)
        except (PresentationProtocolError, ValueError, RuntimeError) as error:
            self.workflow.controller.log_message.emit(str(error))
            self._send({"type": "rejected", "request": message.get("request", 0), "message": str(error)})
        finally:
            self._state_fingerprint = b""
            self._publish_state()

    @Slot()
    def _publish_state(self):
        state_stalled = (
            self._sent_generation > self._received_generation and self._state_delivery.isValid()
            and self._state_delivery.elapsed() > 10000 and self._ready and not self._stopping
            and (self.isVisible() or self._prewarming)
        )
        frame_stalled = (
            self._first_frame_ready and self._sent_generation > self._rendered_generation
            and self._frame_delivery.isValid() and self._frame_delivery.elapsed() > 10000
            and self._ready and not self._stopping and self.isVisible()
        )
        if state_stalled or frame_stalled:
            self._fail("The Rust interface stopped acknowledging updates. Use Retry to reopen the same workspace.", hard=False)
            return
        if (not self._ready or self._closed or not self._rust_mode or self._stopping
                or (not self.isVisible() and not self._prewarming)
                or self._sent_generation > self._received_generation or self._bridge is None):
            return
        try:
            state = self._bridge.snapshot()
            # The hidden workflow stays on its original screen. Appearance and
            # monitor scaling belong to the visible, detachable Qt host.
            state["theme"] = theme_snapshot(self)
            state["theme"]["pixels_per_point"] = self.devicePixelRatioF()
            # The palette's keys from CDMW's keymap, as the Mesh Editor gets them (P12 E5).
            state["theme"]["app_commands"] = {"command_palette": _palette_chords()}
            assets = state.get("assets") or {}
            stable = {key: value for key, value in state.items() if key not in {"generation", "assets"}}
            # Asset keys are SHA-256 digests of the PNG bytes; avoid hashing multi-MB hex strings at 10 Hz.
            stable["assets"] = {
                asset_id: {"width": info.get("width", 0), "height": info.get("height", 0)}
                for asset_id, info in assets.items()
            }
            fingerprint = hashlib.blake2s(json.dumps(stable, ensure_ascii=False, sort_keys=True).encode("utf-8")).digest()
            if fingerprint == self._state_fingerprint:
                return
            if self._host_asset_ids and assets:
                wire_assets = {
                    asset_id: (
                        {"width": info.get("width", 0), "height": info.get("height", 0)}
                        if asset_id in self._host_asset_ids
                        else info
                    )
                    for asset_id, info in assets.items()
                }
                wire_state = {**state, "assets": wire_assets}
            else:
                wire_state = state
            self._send(wire_state)
            # Match Rust view.textures.retain(): only assets present in this state stay cached there.
            self._host_asset_ids = set(assets.keys())
            self._state_fingerprint = fingerprint
            self._sent_generation = state["generation"]
            self._state_delivery.start()
            if self.isVisible() and self._first_frame_ready and not self._frame_delivery.isValid():
                self._frame_delivery.start()
        except (PresentationProtocolError, RuntimeError, TypeError, ValueError) as error:
            self._fail(f"The Rust interface could not prepare this page: {error}", hard=True)

    def _send(self, message):
        if self._process is None or self._process.state() != QProcess.Running or self._bridge is None:
            return
        payload = encode_message({"session": self._bridge.session, **message})
        if self._process.bytesToWrite() > 32 * 1024 * 1024:
            raise PresentationProtocolError("The Rust interface is not consuming state updates.")
        self._process.write(payload)

    @Slot(QProcess.ProcessError)
    def _process_error(self, error):
        if error == QProcess.FailedToStart:
            self._fail(f"The Rust interface could not start: {self._process.errorString()}", hard=True)
            self._process_finished()

    @Slot()
    def _process_finished(self, *args):
        self._read_stderr()
        self._startup_deadline.stop()
        self._stop_deadline.stop()
        self._resize_sync_timer.stop()
        self._retry_recovery_timer.stop()
        self._timer.stop()
        self._ready = False
        self._rendered_generation = 0
        self._frame_delivery.invalidate()
        self._host_asset_ids.clear()
        self._portals.restore()
        self._host.detach_child_window()
        process, self._process = self._process, None
        was_page_channel = hasattr(process, "refusal") if process is not None else False
        exit_code = int(args[0]) if args and isinstance(args[0], int) else 0
        if process is not None:
            process.deleteLater()
        if self._launch is not None:
            self._launch.cleanup()
            self._launch = None
        if not self._stopping and not self._closed and self._rust_mode:
            if self._recover_from_device_reset(was_page_channel=was_page_channel, exit_code=exit_code):
                return
            if was_page_channel:
                self._engine_page_refusals[id(self)] = True
            combined = f"{self._stderr}\n{self._last_failure}"
            has_reset_sign = any(sign in combined for sign in _DEVICE_RESET_SIGNS)
            hard = not has_reset_sign
            self._consecutive_failures += 1
            escalate = bool(hard or self._consecutive_failures >= 2 or len(self._device_resets) >= 3)
            detail = self._stderr.strip()[-2000:] or self._last_failure
            suffix = f"\n{detail}" if detail else ""
            message = "The Rust interface stopped. Use Retry to reopen the same workspace." + suffix
            self._host.show_error(message)
            self._host.set_error_actions(can_retry=True, can_report=self._can_open_error_report())
            self._capture_failure_incident(
                message,
                hard=hard,
                auto_popup=bool(escalate and self.isVisible() and not self._prewarming),
                was_page_channel=was_page_channel,
            )
        self._restart_if_idle()

    def _can_recover_now(self):
        now = time.monotonic()
        recent = [stamp for stamp in self._device_resets if now - stamp < 60]
        return len(recent) < 3

    def _schedule_device_reset_recovery(self):
        if self._closed or getattr(self._window, "_shutting_down", False):
            return
        now = time.monotonic()
        self._device_resets = [stamp for stamp in self._device_resets if now - stamp < 60] + [now]
        self._restart_pending = False
        self.status_message_requested.emit("The graphics driver was reset. Reopening the workspace…", False)
        QTimer.singleShot(500, self, self._retry)

    def _recover_from_device_reset(self, *, was_page_channel=False, exit_code=0):
        """Reopen the interface after the graphics device was reset, as Retry does.

        A driver install, update or GPU reset removes the device under every Direct3D
        window; the interface cannot keep drawing, but the workspace state lives here.
        A few resets a minute are recovered; more fall through to the Retry message.
        """
        if self._closed or getattr(self._window, "_shutting_down", False):
            return False
        combined = f"{self._stderr}\n{self._last_failure}"
        has_reset_sign = any(sign in combined for sign in _DEVICE_RESET_SIGNS)
        if not has_reset_sign and not (was_page_channel and (exit_code != 0 or not self._first_frame_ready)):
            return False
        if not self._can_recover_now():
            return False
        if was_page_channel and not has_reset_sign:
            self._engine_page_refusals[id(self)] = True
        now = time.monotonic()
        self._device_resets = [stamp for stamp in self._device_resets if now - stamp < 60] + [now]
        self.status_message_requested.emit("The graphics driver was reset. Reopening the workspace…", False)
        QTimer.singleShot(500, self, self._retry)
        return True

    def _error_report_opener(self):
        for candidate in (self._window, getattr(self._window, "shell", None), self.window()):
            if candidate is None or candidate is self:
                continue
            opener = getattr(candidate, "show_error_report_dialog", None)
            if callable(opener):
                return opener
        return None

    def _can_open_error_report(self) -> bool:
        return self._error_report_opener() is not None

    @Slot()
    def _open_error_report(self):
        opener = self._error_report_opener()
        if opener is not None:
            opener(self._last_error_incident)

    @Slot()
    def _mark_recovered(self):
        self._consecutive_failures = 0

    def _note_engine_page_failure(self, process=None):
        target = process if process is not None else self._process
        if target is not None and hasattr(target, "refusal"):
            self._engine_page_refusals[id(self)] = True

    def _capture_failure_incident(self, message: str, *, hard: bool, auto_popup: bool, was_page_channel: bool = False):
        try:
            from cdmw.services.error_capture_service import active_error_capture

            mode = "shared_engine" if was_page_channel else "standalone"
            lines = [
                f"process_mode={mode}",
                f"hard={hard}",
                f"consecutive_failures={self._consecutive_failures}",
                f"generations=sent:{self._sent_generation}/received:{self._received_generation}/rendered:{self._rendered_generation}",
                f"first_frame_ready={self._first_frame_ready}",
            ]
            stderr_tail = self._stderr.strip()[-2000:]
            if stderr_tail:
                lines.append(f"stderr:\n{stderr_tail}")
            if self._last_failure and self._last_failure != message:
                lines.append(f"last_failure: {self._last_failure}")
            incident, _is_new = active_error_capture().capture_error(
                kind="rust_ui_failure",
                title=f"{self._title} interface error",
                message=message,
                severity="error" if (hard or auto_popup) else "warning",
                tool_key=self.objectName(),
                tool_label=self._title,
                operation="rust_ui",
                detail="\n".join(lines),
                auto_popup=auto_popup,
            )
            self._last_error_incident = incident
        except Exception:
            pass

    def _fail(self, message, *, hard: bool = False):
        was_page_channel = self._process is not None and hasattr(self._process, "refusal")
        self._note_engine_page_failure()
        self._last_failure = message
        self._restart_pending = False
        self._consecutive_failures += 1
        escalate = bool(hard or self._consecutive_failures >= 2)
        self._host.show_error(message)
        self._host.set_error_actions(can_retry=True, can_report=self._can_open_error_report())
        self._capture_failure_incident(
            message,
            hard=hard,
            auto_popup=bool(escalate and self.isVisible() and not self._prewarming),
            was_page_channel=was_page_channel,
        )
        if not self._prewarming or self.isVisible():
            self.status_message_requested.emit(message, True)
        self._stop_renderer()

    @Slot()
    def _retry(self):
        if self._process is None and self._prepare_thread is None and self._rust_mode and not self._closed:
            self._start_prepare()
        elif self._rust_mode and not self._closed:
            self._restart_pending = True

    def _stop_renderer(self):
        self._prewarming = False
        self._timer.stop()
        self._startup_deadline.stop()
        self._resize_sync_timer.stop()
        self._retry_recovery_timer.stop()
        self._stopping = True
        self._ready = False
        self._rendered_generation = 0
        self._frame_delivery.invalidate()
        self._host_asset_ids.clear()
        if self._prepare_worker is not None and isValid(self._prepare_worker):
            self._prepare_worker.stop()
        if self._process is not None and self._process.state() != QProcess.NotRunning:
            self._send({"type": "shutdown"})
            self._stop_deadline.start(2000)
        if self._bridge is not None:
            self._bridge.close()

    @Slot()
    def _kill_process(self):
        if self._process is not None and self._process.state() != QProcess.NotRunning:
            self._process.kill()

    def changeEvent(self, event):  # noqa: N802
        super().changeEvent(event)
        if hasattr(self, "workflow") and event.type() in (QEvent.PaletteChange, QEvent.FontChange):
            self.workflow.setPalette(self.palette())
            self.workflow.setFont(self.font())
            self._state_fingerprint = b""

    @Slot()
    def _sync_after_resize(self):
        if (self._rust_mode and self._ready and self._first_frame_ready
                and self.isVisible() and not self._stopping and not self._closed):
            self._state_fingerprint = b""
            self._publish_state()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self._rust_mode:
            self.workflow.resize(max(800, self.width()), max(600, self.height() - 40))
            if self._ready and self._first_frame_ready and self.isVisible() and not self._stopping:
                self._resize_sync_timer.start()

    def iter_shutdown_workers(self):
        workers = list(self.workflow.iter_shutdown_workers())
        if self._prepare_thread is not None:
            workers.append(("new_item_rust_prepare", self._prepare_thread, self._prepare_worker))
        # The shell discovers our parented QProcess separately. Its worker
        # entries must support QThread.wait(0), which QProcess does not.
        return tuple(workers)

    def request_shutdown(self):
        if self._closed:
            return
        self._closed = True
        self._restart_pending = False
        self._retry_recovery_timer.stop()
        self._dialogs.close()
        self._portals.restore()
        self._stop_renderer()
        self.workflow.request_shutdown()
        self.workflow.hide()
        # Rust mode uses an offscreen top-level QWidget. Return its ownership
        # before this container is destroyed after the shell drains its workers.
        self.workflow.setParent(self)

    def shutdown(self):
        self.request_shutdown()

    def closeEvent(self, event):  # noqa: N802
        self.request_shutdown()
        super().closeEvent(event)
