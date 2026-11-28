from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Dict, Optional

from cdmw.services.diagnostics_service import (
    RuntimeEventRecorder,
    RuntimeDiagnosticLogHandler,
    add_persisted_crash_breadcrumbs as _add_persisted_crash_breadcrumbs_service,
    check_previous_unclean_exit as _check_previous_unclean_exit_service,
    cleanup_native_fault_log_on_exit as _cleanup_native_fault_log_file,
    enable_native_fault_log as _enable_native_fault_log_file,
    format_thread_dump as _format_thread_dump,
    process_is_alive as _process_is_alive,
    prune_crash_reports as _prune_crash_reports,
    read_jsonl_tail as _read_jsonl_tail,
    reset_runtime_event_logs as _reset_runtime_event_logs,
    should_write_crash_report as _should_write_crash_report,
    start_hang_watchdog as _start_hang_watchdog_service,
    thread_exception_report as _thread_exception_report,
    uncaught_exception_report as _uncaught_exception_report,
    unraisable_exception_report as _unraisable_exception_report,
    write_app_heartbeat as _write_app_heartbeat,
    write_crash_report as _write_crash_report_file,
    write_ui_breadcrumb as _write_ui_breadcrumb_file,
)
from cdmw.services.settings_service import create_settings, resolve_settings_file_path
from cdmw.services.workspace_layout import workspace_paths
from cdmw.ui.shell.diagnostics_controller import (
    start_heartbeat_timer as _start_heartbeat_timer_controller,
    windows_process_memory_snapshot as _windows_process_memory_snapshot,
)
from cdmw.ui.shell.activation_controller import ActivationController
from cdmw.ui.shell.main_window_proxy import (
    MAIN_WINDOW_CLASS_ONLY_ENV,
    MainWindow,
    set_loaded_main_window_class,
)
from cdmw.ui.shell.theme_controller import ThemeChangeBusyOverlay
from cdmw.ui.shell.workbench import WorkbenchWindow
from cdmw.ui.archive_browser.workspace import ArchiveBrowserWorkspace
from cdmw.ui.texture_workflow.workspace import TexturesWorkspace
from cdmw.ui.app_icon import load_app_icon


from cdmw.constants import APP_TITLE, APP_VERSION


def _start_ai_connections(window: object, settings: object) -> object | None:
    """Start AI connections with the window, or None when they cannot start.

    An error here leaves the app without AI connections, never without its window
    (the packaged start-up smoke ends before this point).
    """

    try:
        from cdmw.ui.ai_connections.controller import install_ai_connections

        return install_ai_connections(window, settings)
    except Exception:
        logging.getLogger(__name__).exception("AI connections could not start; the app runs without them.")
        return None


def _start_blender_bridge_hub(window: object) -> None:
    """Start the always-on Blender Bridge Hub so Blender sees CDMW without opening Mesh Editor first."""

    try:
        from cdmw.ui.mesh_editor.blender_bridge_flow import ensure_hub_for_window

        ensure_hub_for_window(window)
    except Exception:
        logging.getLogger(__name__).exception("Blender Bridge Hub could not start; the app runs without it.")


def _stop_blender_bridge_hub() -> None:
    try:
        from cdmw.ui.mesh_editor.blender_bridge_flow import stop_hub

        stop_hub()
    except Exception:
        logging.getLogger(__name__).exception("Blender Bridge Hub shutdown failed.")


def _shutdown_qt(window: object, app: object) -> bool:
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid as qt_object_is_valid

    try:
        if qt_object_is_valid(window):
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        if qt_object_is_valid(window):
            return False
        if QApplication.instance() is not None:
            app.shutdown()
    except RuntimeError:
        return False
    return QApplication.instance() is None and not qt_object_is_valid(app)


def _install_exception_hooks(
    write_crash_report: Callable[..., Optional[Path]],
    default_sys_hook: Callable[..., object],
    default_thread_hook: Callable[..., object] | None,
    default_unraisable_hook: Callable[..., object] | None,
) -> None:
    def _record_hook_error(kind: str, title: str, formatted: str, report_path: Optional[Path]) -> None:
        try:
            from cdmw.services.error_capture_service import active_error_capture

            active_error_capture().capture_error(
                kind=kind,
                title=title,
                message=formatted.strip().splitlines()[-1] if formatted.strip() else title,
                severity="critical",
                traceback_text=formatted,
                crash_report_path=str(report_path or ""),
                auto_popup=True,
            )
        except Exception:
            pass

    def _handle_uncaught_exception(exc_type, exc_value, exc_traceback) -> None:
        kind, title, formatted = _uncaught_exception_report(exc_type, exc_value, exc_traceback)
        report_path = write_crash_report(kind, title, formatted, force=True)
        _record_hook_error(kind, title, formatted, report_path)
        default_sys_hook(exc_type, exc_value, exc_traceback)

    def _handle_thread_exception(args) -> None:
        kind, title, formatted = _thread_exception_report(args)
        report_path = write_crash_report(kind, title, formatted, force=True)
        _record_hook_error(kind, title, formatted, report_path)
        if default_thread_hook is not None:
            default_thread_hook(args)

    def _handle_unraisable_exception(args) -> None:
        kind, title, formatted = _unraisable_exception_report(args)
        report_path = write_crash_report(kind, title, formatted, force=True)
        _record_hook_error(kind, title, formatted, report_path)
        if default_unraisable_hook is not None:
            default_unraisable_hook(args)

    sys.excepthook = _handle_uncaught_exception
    if default_thread_hook is not None:
        threading.excepthook = _handle_thread_exception
    if default_unraisable_hook is not None:
        sys.unraisablehook = _handle_unraisable_exception



def run_gui() -> int:
    try:
        from PySide6.QtCore import QThread, QTimer, Qt
        from PySide6.QtWidgets import QApplication, QMainWindow
    except ImportError:
        print("PySide6 is required to run the GUI. Install it with: pip install PySide6", file=sys.stderr)
        return 1

    from cdmw.ui.shell.app_context import AppContext

    settings_file_path = resolve_settings_file_path()
    _workspace_paths = workspace_paths(settings_file_path.parent)
    crash_reports_dir = _workspace_paths["crash_reports_dir"]
    heartbeat_path = crash_reports_dir / "app_heartbeat.json"
    _default_sys_excepthook = sys.excepthook
    _default_threading_excepthook = getattr(threading, "excepthook", None)
    _default_unraisablehook = getattr(sys, "unraisablehook", None)
    _active_main_window: Optional["MainWindow"] = None
    _capture_crash_details_enabled = False
    _session_id = f"{os.getpid()}-{int(time.time() * 1000)}"
    _heartbeat_stop_event = threading.Event()
    _heartbeat_lock = threading.Lock()
    _last_heartbeat_written_at = time.time()
    _heartbeat_phase = "starting"
    _heartbeat_timer: Optional[QTimer] = None
    _fault_log_handle = None
    _cached_crash_context: Dict[str, object] = {}
    _previous_session_unclean = False
    _runtime_event_log_path = crash_reports_dir / "diagnostics_current.jsonl"
    _legacy_runtime_event_log_path = crash_reports_dir / "runtime_events_current.jsonl"
    _legacy_native_diagnostic_log_path = crash_reports_dir / "native_events_current.jsonl"
    _managed_native_diagnostic_log_path = crash_reports_dir / "native_diagnostics_verbose.jsonl"
    _external_native_diagnostic_log = str(os.environ.get("CDMW_NATIVE_DIAGNOSTIC_LOG", "") or "").strip()
    _native_diagnostic_log_managed = not bool(_external_native_diagnostic_log)
    _native_diagnostic_log_path = (
        Path(_external_native_diagnostic_log)
        if _external_native_diagnostic_log
        else _managed_native_diagnostic_log_path
    )
    _persisted_runtime_event_log_path = (
        _runtime_event_log_path
        if _runtime_event_log_path.is_file()
        else _legacy_runtime_event_log_path
    )
    _persisted_native_diagnostic_log_path = (
        _native_diagnostic_log_path
        if _native_diagnostic_log_path.is_file()
        else _legacy_native_diagnostic_log_path
    )
    _runtime_event_recorder = RuntimeEventRecorder(
        _runtime_event_log_path, session_id=_session_id, memory_snapshot=_windows_process_memory_snapshot
    )
    _diagnostic_log_handler = RuntimeDiagnosticLogHandler(_runtime_event_recorder)
    logging.getLogger().addHandler(_diagnostic_log_handler)
    _last_active_operation: Dict[str, object] = {
        "operation": "startup", "timestamp": time.time(), "pid": os.getpid(), "session_id": _session_id,
    }
    os.environ.setdefault("CDMW_CRASH_DIR", str(crash_reports_dir))
    os.environ.setdefault("CDMW_TEMP_CACHE_ROOT", str(_workspace_paths["archive_cache_root"]))

    def _set_crash_capture_enabled(enabled: bool) -> None:
        nonlocal _capture_crash_details_enabled
        _capture_crash_details_enabled = bool(enabled)
        _runtime_event_recorder.set_verbose_persistence(_capture_crash_details_enabled)
        if _native_diagnostic_log_managed:
            if _capture_crash_details_enabled:
                os.environ["CDMW_NATIVE_DIAGNOSTIC_LOG"] = str(_managed_native_diagnostic_log_path)
            else:
                os.environ.pop("CDMW_NATIVE_DIAGNOSTIC_LOG", None)

    def _record_runtime_event(event: str, **fields: object) -> Dict[str, object]:
        return _runtime_event_recorder.record(event, **fields)

    def _set_last_active_operation(operation: str, **fields: object) -> None:
        nonlocal _last_active_operation
        _last_active_operation = _record_runtime_event(
            "last_active_operation", operation=str(operation or "operation"), **fields
        )
        try:
            from cdmw.services.error_capture_service import active_error_capture

            active_error_capture().record_operation(operation, **fields)
        except Exception:
            pass
        if _active_main_window is not None:
            try:
                _active_main_window._last_active_operation = dict(_last_active_operation)
            except Exception:
                pass

    def _add_persisted_crash_breadcrumbs(context: Dict[str, object]) -> None:
        _add_persisted_crash_breadcrumbs_service(
            context,
            reports_dir=crash_reports_dir,
            runtime_event_log_path=_persisted_runtime_event_log_path,
            native_diagnostic_log_path=_persisted_native_diagnostic_log_path,
        )

    def _write_ui_breadcrumb(payload: Mapping[str, object]) -> None:
        _write_ui_breadcrumb_file(crash_reports_dir, payload, session_id=_session_id, pid=os.getpid())

    def _collect_crash_context() -> Dict[str, object]:
        nonlocal _cached_crash_context
        window = _active_main_window
        context: Dict[str, object] = {}
        app = QApplication.instance()
        if app is not None and app.thread() != QThread.currentThread():
            context.update(_cached_crash_context)
            _add_persisted_crash_breadcrumbs(context)
            return context
        if window is None:
            return context
        process_memory = _windows_process_memory_snapshot(os.getpid())
        if process_memory:
            context["process_memory"] = process_memory
        try:
            current_tab_index = window.shell.main_tabs.currentIndex()
            if current_tab_index >= 0:
                context["current_tab"] = window.shell._tool_titles_by_key.get(window.shell._tool_key_for_widget(window.shell.tool_stack.widget(current_tab_index)), "")
        except Exception:
            pass
        try:
            entry = window.archive._current_archive_entry()
            if entry is not None:
                context["selected_archive_path"] = entry.path
                context["selected_archive_package"] = str(entry.pamt_path)
        except Exception:
            pass
        try:
            context["archive_package_root"] = window.archive.archive_package_root_edit.text().strip()
        except Exception:
            pass
        try:
            context["last_active_operation"] = dict(_last_active_operation)
        except Exception:
            pass
        try:
            context["runtime_event_tail"] = _runtime_event_recorder.tail(limit=40)
        except Exception:
            pass
        try:
            if _native_diagnostic_log_path.is_file():
                context["native_diagnostic_log_path"] = str(_native_diagnostic_log_path)
                context["native_diagnostic_event_tail"] = _read_jsonl_tail(
                    _native_diagnostic_log_path,
                    limit=40,
                )
        except Exception:
            pass
        try:
            context["archive_renderer_backend"] = window.archive._archive_model_renderer_backend()
            context["archive_preview_request_id"] = int(getattr(window.archive, "archive_preview_request_id", 0) or 0)
            context["pending_archive_preview_request"] = str(getattr(window.archive, "pending_archive_preview_request", None))
            context["scheduled_archive_preview_request"] = str(getattr(window.archive, "scheduled_archive_preview_request", None))
            context["active_dotnet_package"] = str(getattr(window.archive, "archive_isolated_renderer_active_package", "") or "")
            controller = getattr(getattr(window.archive, "archive_d3d11_preview_host", None), "controller", None)
            process = getattr(controller, "process", None)
            if process is not None:
                try:
                    context["dotnet_preview_process_pid"] = int(process.processId())
                except RuntimeError:
                    context["dotnet_preview_process_pid"] = "deleted"
                preview_process_memory = _windows_process_memory_snapshot(context.get("dotnet_preview_process_pid", 0))
                if preview_process_memory:
                    context["dotnet_preview_process_memory"] = preview_process_memory
                try:
                    context["dotnet_preview_process_state"] = str(process.state())
                except RuntimeError:
                    context["dotnet_preview_process_state"] = "deleted"
            if controller is not None:
                context["dotnet_preview_process_generation"] = int(controller.process_generation)
                context["dotnet_preview_package_generation"] = int(controller.package_generation)
            preview_worker = getattr(window.archive, "archive_preview_worker", None)
            preview_thread = getattr(window.archive, "archive_preview_thread", None)
            context["archive_preview_worker_active"] = preview_worker is not None
            if preview_thread is not None:
                try:
                    context["archive_preview_thread_running"] = bool(preview_thread.isRunning())
                except RuntimeError:
                    context["archive_preview_thread_running"] = "deleted"
        except Exception:
            pass
        _add_persisted_crash_breadcrumbs(context)
        try:
            log_lines = window.textures.log_view.toPlainText().splitlines()
            context["recent_log_tail"] = log_lines[-40:]
        except Exception:
            pass
        try:
            archive_log_lines = window.archive.archive_log_view.toPlainText().splitlines()
            context["recent_archive_log_tail"] = archive_log_lines[-40:]
        except Exception:
            pass
        _cached_crash_context = dict(context)
        return context

    def _clear_active_main_window(window: object) -> None:
        nonlocal _active_main_window
        if _active_main_window is window:
            _active_main_window = None

    def _write_crash_report(
        kind: str,
        title: str,
        body: str,
        *,
        context: Optional[Dict[str, object]] = None,
        force: bool = False,
    ) -> Optional[Path]:
        if not _should_write_crash_report(
            kind,
            capture_enabled=_capture_crash_details_enabled,
            force=force,
        ):
            return None
        report_context = context if context is not None else _collect_crash_context()
        import platform

        return _write_crash_report_file(
            crash_reports_dir,
            kind,
            title,
            body,
            app_title=APP_TITLE,
            app_version=APP_VERSION,
            session_id=_session_id,
            context=report_context,
            pid=os.getpid(),
            python_version=sys.version,
            platform_label=platform.platform(),
        )

    def _write_heartbeat(phase: str = "", *, clean_shutdown: bool = False) -> None:
        nonlocal _heartbeat_phase, _last_heartbeat_written_at
        try:
            if phase:
                _heartbeat_phase = str(phase)
            payload = _write_app_heartbeat(
                heartbeat_path,
                app_title=APP_TITLE,
                app_version=APP_VERSION,
                session_id=_session_id,
                phase=_heartbeat_phase,
                clean_shutdown=clean_shutdown,
                platform_label=sys.platform,
            )
            with _heartbeat_lock:
                _last_heartbeat_written_at = float(payload["last_beat_epoch"])
        except Exception:
            pass

    def _check_previous_unclean_exit() -> bool:
        return _check_previous_unclean_exit_service(
            heartbeat_path,
            session_id=_session_id,
            reports_dir=crash_reports_dir,
            process_is_alive_fn=_process_is_alive,
            add_breadcrumbs_fn=_add_persisted_crash_breadcrumbs,
            write_crash_report_fn=_write_crash_report,
            record_runtime_event_fn=_record_runtime_event,
        )

    def _start_heartbeat_timer(app: QApplication) -> QTimer:
        return _start_heartbeat_timer_controller(app, _write_heartbeat)  # type: ignore[return-value]

    def _start_hang_watchdog() -> threading.Thread:
        def _last_heartbeat_written_epoch() -> float:
            with _heartbeat_lock:
                return _last_heartbeat_written_at

        return _start_hang_watchdog_service(
            _heartbeat_stop_event,
            _last_heartbeat_written_epoch,
            _write_crash_report,
            format_thread_dump_fn=_format_thread_dump,
        )

    def _enable_native_fault_log() -> None:
        nonlocal _fault_log_handle
        _fault_log_handle = _enable_native_fault_log_file(crash_reports_dir)

    def _cleanup_native_fault_log_on_exit(*, clean_exit: bool) -> None:
        nonlocal _fault_log_handle
        if _fault_log_handle is not None:
            _cleanup_native_fault_log_file(
                _fault_log_handle,
                crash_reports_dir,
                clean_exit=clean_exit,
            )
            _fault_log_handle = None

    _install_exception_hooks(
        _write_crash_report,
        _default_sys_excepthook,
        _default_threading_excepthook,
        _default_unraisablehook,
    )
    from cdmw.services.crash_draft_recovery import read_heartbeat as _read_previous_heartbeat

    # Read before the check and before this session overwrites it: the drafts
    # saved while that session ran are offered after start-up (P4 V4).
    _previous_heartbeat = _read_previous_heartbeat(heartbeat_path)
    _previous_session_unclean = _check_previous_unclean_exit()
    _prune_crash_reports(crash_reports_dir, limit=20)
    _reset_runtime_event_logs(
        _runtime_event_log_path,
        _legacy_runtime_event_log_path,
        _legacy_native_diagnostic_log_path,
        crash_reports_dir / "native_fault_current.log",
    )
    if _native_diagnostic_log_managed:
        _reset_runtime_event_logs(_managed_native_diagnostic_log_path)
    _persisted_runtime_event_log_path = _runtime_event_log_path
    _persisted_native_diagnostic_log_path = _native_diagnostic_log_path
    _enable_native_fault_log()
    from cdmw.services.native_crash_dump import install_native_crash_dump

    # faulthandler cannot read a C stack on Windows: a crash also leaves a minidump here.
    _native_crash_dump_path = install_native_crash_dump(crash_reports_dir)
    _record_runtime_event(
        "session_start",
        crash_reports_dir=str(crash_reports_dir),
        previous_session_unclean=bool(_previous_session_unclean),
        native_crash_dump=str(_native_crash_dump_path or ""),
    )
    _write_heartbeat("starting")
    _start_hang_watchdog()

    class MainWindow(WorkbenchWindow):
        def __init__(self, startup_splash: Optional[object] = None, app_context: Optional[AppContext] = None) -> None:
            from cdmw.ui.shell.startup_splash import make_startup_splash_pump

            super().__init__()
            self.archive = ArchiveBrowserWorkspace(self)
            self.textures = TexturesWorkspace(self)
            self._activation_controller = ActivationController(self)

            pump_startup_splash = make_startup_splash_pump(startup_splash)
            pump_startup_splash("Preparing application...")
            nonlocal _active_main_window
            _active_main_window = self
            self._initialize_window_bootstrap_state(
                app_context=app_context,
                settings_file_path=settings_file_path,
                crash_reports_dir=crash_reports_dir,
                session_id=_session_id,
                previous_session_unclean=bool(_previous_session_unclean),
                set_crash_capture_enabled=_set_crash_capture_enabled,
                record_runtime_event=_record_runtime_event,
                set_last_active_operation=_set_last_active_operation,
                collect_crash_context=_collect_crash_context,
                clear_active_main_window=_clear_active_main_window,
                write_crash_report=_write_crash_report,
                write_heartbeat=_write_heartbeat,
            )
            self._initialize_window_runtime_state()
            self._previous_heartbeat = _previous_heartbeat if _previous_session_unclean else None
            self._runtime_event_tail = _runtime_event_recorder.tail
            self.archive._initialize_archive_runtime_state()
            self._initialize_tool_window_state()
            pump_startup_splash("Preparing workspace...")

            app_icon, _icon_path = load_app_icon(self.current_theme_key)
            if not app_icon.isNull():
                self.setWindowIcon(app_icon)
            self._configure_system_tray_icon(app_icon)

            self._build_shell_menus()
            if hasattr(self, "blender_bridge_action"):
                self.blender_bridge_action.triggered.connect(self.focus_blender_bridge_setup)
            central = self._build_shell_root_tabs()

            self.textures._build_texture_workflow_shell_tab(pump_startup_splash)
            self.archive._build_archive_browser_shell_tab(pump_startup_splash)
            self._build_shell_tool_tabs(pump_startup_splash)
            self._register_shell_tool_tabs()
            self.setCentralWidget(central)
            self.theme_change_overlay = ThemeChangeBusyOverlay(central)
            self.theme_change_overlay.setGeometry(central.rect())
            self._restore_shell_startup_state(
                pump_startup_splash,
                previous_session_unclean=bool(_previous_session_unclean),
            )
            # Live Link with Crimson Live Edit: a read-only check off the UI thread; no poller when it is off.
            from cdmw.ui.live_link.controller import install_live_link

            install_live_link(self)
            self._initialize_error_reporting()

        def _initialize_existing_instance_activation_polling(self) -> None:
            self._activation_controller.initialize_polling()

        def _configure_system_tray_icon(self, app_icon: object) -> None:
            self._activation_controller.configure_system_tray_icon(app_icon)

        def _handle_system_tray_activated(self, reason: object) -> None:
            self._activation_controller.handle_system_tray_activated(reason)

        def _present_main_window(self, reason: str = "") -> None:
            self._activation_controller.present_main_window(reason)

        def _poll_existing_instance_activation_request(self) -> None:
            self._activation_controller.poll_existing_instance_activation_request()

    set_loaded_main_window_class(MainWindow)
    globals()["MainWindow"] = MainWindow
    if os.environ.get(MAIN_WINDOW_CLASS_ONLY_ENV) == "1":
        return MainWindow  # type: ignore[return-value]

    app: Optional[QApplication] = None
    normal_exit = False
    exit_code = 1
    try:
        from cdmw.ui.shell.app_startup import (
            finish_gui_startup_smoke_if_requested,
            prepare_shell_application,
            prepare_shell_main_window,
            run_shell_event_loop,
        )
        from cdmw.ui.shell.icon_controller import apply_windows_app_user_model_id
        from cdmw.ui.shell.startup_controller import queue_startup_archive_autoload
        from cdmw.ui.shell.startup_splash import create_startup_splash

        from cdmw.ui.shell.session_recorder import install_session_recorder

        apply_windows_app_user_model_id()
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        app = QApplication(sys.argv)
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler

        previous_qt_handler = None

        def _qt_message_capture(msg_type, context, message) -> None:
            try:
                if msg_type in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
                    text = str(message or "").strip()
                    if text:
                        from cdmw.services.error_capture_service import active_error_capture

                        loc = ""
                        try:
                            file_name = str(getattr(context, "file", "") or "").strip()
                            line_no = int(getattr(context, "line", 0) or 0)
                            fn_name = str(getattr(context, "function", "") or "").strip()
                            if file_name:
                                loc = f"{file_name}:{line_no} in {fn_name}" if fn_name else f"{file_name}:{line_no}"
                        except Exception:
                            pass
                        active_error_capture().capture_error(
                            kind="qt_error",
                            title="Qt runtime error",
                            message=text,
                            severity="critical",
                            source_location=loc or "qt",
                            auto_popup=False,
                        )
            except Exception:
                pass
            if callable(previous_qt_handler):
                try:
                    previous_qt_handler(msg_type, context, message)
                except Exception:
                    pass

        previous_qt_handler = qInstallMessageHandler(_qt_message_capture)
        # Before any window, the splash included: an automated run keeps every
        # window off screen and off the user's main monitor. None otherwise.
        from cdmw.automation.bridge import start_automation_if_requested

        automation = start_automation_if_requested()
        # Off unless CDMW_SESSION_RECORDER is set; installs nothing otherwise.
        # Held on globals() for the same reason the filters below are: an event
        # filter the interpreter collects stops filtering.
        globals()["_cdmw_session_recorder_ref"] = install_session_recorder(app)
        nonlocal_heartbeat_timer = _start_heartbeat_timer(app)
        globals()["_cdmw_heartbeat_timer_ref"] = nonlocal_heartbeat_timer
        _write_heartbeat("settings")
        application_startup = prepare_shell_application(app, settings_file_path=settings_file_path)
        startup_theme = application_startup.theme_key
        globals()["_cdmw_app_window_icon_filter_ref"] = application_startup.app_window_icon_filter
        globals()["_cdmw_tree_column_width_filter_ref"] = application_startup.tree_column_width_filter

        _write_heartbeat("startup_splash")
        startup_splash = create_startup_splash(
            app,
            startup_theme,
            settings=application_startup.settings,
        )

        _write_heartbeat("main_window")
        window = MainWindow(
            startup_splash=startup_splash,
            app_context=AppContext.from_settings(application_startup.settings),
        )
        prepare_shell_main_window(
            window,
            app,
            startup_splash,
            application_startup.app_window_icon_filter,
            _record_runtime_event,
        )
        if finish_gui_startup_smoke_if_requested(window, app):
            normal_exit = _shutdown_qt(window, app)
            exit_code = 0 if normal_exit else 1
            return exit_code
        if automation is not None:
            automation.attach(window)
        # AI connections (P13 stage C): a setting already on starts with the app,
        # and Full access ends unless it was kept.
        ai_connections = _start_ai_connections(window, application_startup.settings)
        _start_blender_bridge_hub(window)
        queue_startup_archive_autoload(window, startup_splash, _write_heartbeat)
        exit_code = run_shell_event_loop(app, _write_crash_report)
        _stop_blender_bridge_hub()
        if ai_connections is not None:
            ai_connections.stop()
        if automation is not None:
            automation.stop()
        teardown_ok = _shutdown_qt(window, app)
        normal_exit = exit_code == 0 and teardown_ok
        if not teardown_ok:
            _write_crash_report(
                "gui_teardown_failure",
                "Qt application teardown did not complete",
                "MainWindow or QApplication remained valid after deferred deletion and shutdown.",
                force=True,
            )
            exit_code = exit_code or 1
        return exit_code
    except Exception:
        formatted = traceback.format_exc()
        _write_crash_report(
            "startup_failure" if app is None else "gui_runtime_failure",
            "GUI failed before clean shutdown",
            formatted,
            force=True,
        )
        raise
    finally:
        try:
            if "previous_qt_handler" in locals():
                from PySide6.QtCore import qInstallMessageHandler

                qInstallMessageHandler(previous_qt_handler)
        except Exception:
            pass
        _heartbeat_stop_event.set()
        if normal_exit:
            _write_heartbeat("closed", clean_shutdown=True)
        _cleanup_native_fault_log_on_exit(clean_exit=bool(normal_exit))
        logging.getLogger().removeHandler(_diagnostic_log_handler)
        _diagnostic_log_handler.close()

def __getattr__(name: str) -> object:
    if name == "mesh_import_mode_availability":
        from cdmw.domain.mesh.validation import mesh_import_mode_availability

        globals()["mesh_import_mode_availability"] = mesh_import_mode_availability
        return mesh_import_mode_availability
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["MainWindow", "mesh_import_mode_availability", "run_gui"]
