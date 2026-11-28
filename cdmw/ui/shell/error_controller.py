"""Shell-owned error capture, user-step breadcrumbs, and ErrorReportDialog coordination."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QEvent, QObject, QTimer, Qt, Signal
from PySide6.QtWidgets import QAbstractButton, QApplication, QDialog, QWidget
from shiboken6 import isValid as _qt_valid

from cdmw.constants import APP_VERSION
from cdmw.domain.error_reporting import ErrorIncident, problem_report_prefill
from cdmw.services.diagnostics_service import (
    latest_diagnostic_report_files,
    latest_issue_report_file,
)
from cdmw.services.error_capture_service import (
    active_error_capture,
    incident_from_crash_report_file,
)
from cdmw.ui.app_event_hub import install_app_event_filter, remove_app_event_filter
from cdmw.ui.shell.error_reference import CODE_GUIDANCE
from cdmw.ui.shell.lazy_tool_tab import created_tool_widget


class _ErrorCaptureQtBridge(QObject):
    """Marshal error-capture notifications from any thread onto the UI thread."""

    incident_captured = Signal(object, bool)
    previous_crash_loaded = Signal(object)
    incidents_cleared = Signal()


class _ErrorBreadcrumbEventFilter(QObject):
    """Record button clicks and dialog opens without reading typed text."""

    def __init__(self, shell: object, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._shell = shell

    def eventFilter(self, watched: object, event: QEvent) -> bool:  # noqa: N802
        try:
            if event.type() != QEvent.Type.MouseButtonRelease:
                return False
            if not isinstance(watched, QAbstractButton):
                return False
            window = watched.window()
            if window is not None and window.objectName() in {"ErrorReportDialog", "ProblemReportDialog"}:
                return False
            label = " ".join(
                str(watched.text() or watched.accessibleName() or watched.toolTip() or watched.objectName() or "")
                .replace("&", "")
                .split()
            ).strip()
            if not label:
                return False
            tool_key = ""
            getter = getattr(self._shell, "_current_error_tool_key", None)
            if callable(getter):
                tool_key = str(getter() or "")
            active_error_capture().record_step(
                "click",
                f"Clicked '{label[:80]}'",
                tool_key=tool_key,
            )
        except Exception:
            pass
        return False


def _first_nonempty_attr(obj: object, *attrs: str) -> str:
    if obj is None:
        return ""
    for attr in attrs:
        try:
            raw = getattr(obj, attr, "")
            value = raw() if callable(raw) else raw
            text = str(value or "").strip()
            if text:
                return text
        except Exception:
            continue
    return ""


def _active_file_for_tool(shell: object, tool_key: str) -> str:
    """Inspect already-constructed widgets only (zero disk I/O, never builds lazy tabs)."""

    if tool_key == "archive_browser":
        try:
            entry = shell.archive._current_archive_entry()  # type: ignore[attr-defined]
            return _first_nonempty_attr(entry, "path")
        except Exception:
            return ""

    containers = getattr(shell, "_tool_widgets_by_key", None)
    widget = created_tool_widget(containers.get(tool_key)) if isinstance(containers, dict) else None

    if tool_key in {"textures", "texture_editor", "recolor_variants", "replace_assistant"}:
        editor = created_tool_widget(getattr(shell, "texture_editor_tab", None))
        if editor is not None:
            doc = getattr(editor, "document", None)
            binding = getattr(doc, "source_binding", None) if doc is not None else None
            found = (
                _first_nonempty_attr(doc, "project_path", "last_flattened_png_path")
                or _first_nonempty_attr(binding, "archive_path", "source_path")
                or _first_nonempty_attr(doc, "title")
                or _first_nonempty_attr(editor, "_current_file_path", "current_file_path")
            )
            if found:
                return found
        return _first_nonempty_attr(widget, "_current_file_path", "current_file_path")

    if widget is None:
        return ""

    if tool_key == "mesh_editor":
        active_doc = widget.active() if callable(getattr(widget, "active", None)) else widget
        target = getattr(active_doc, "_current_target_entry", None)
        entry = target() if callable(target) else None
        return _first_nonempty_attr(active_doc, "standalone_mesh_label") or _first_nonempty_attr(entry, "path")

    if tool_key == "game_tables":
        loaded = getattr(widget, "loaded", None)
        table = _first_nonempty_attr(loaded, "table")
        row = widget.current_row() if callable(getattr(widget, "current_row", None)) else getattr(widget, "current_row", None)
        row_key = _first_nonempty_attr(row, "key", "id", "row_key")
        return f"{table}:{row_key}" if table and row_key else table

    if tool_key == "placement_studio":
        studio = getattr(widget, "_studio", None)
        session = getattr(studio, "_session", None) if studio is not None else None
        return _first_nonempty_attr(session, "target_path", "source_path", "item_path")

    if tool_key == "new_item_studio":
        workflow = getattr(widget, "workflow", widget)
        controller = getattr(widget, "controller", None) or getattr(workflow, "controller", None)
        draft = getattr(controller, "draft", None)
        model_entry = getattr(controller, "model_entry", None)
        found = _first_nonempty_attr(model_entry, "path") or _first_nonempty_attr(draft, "internal_name", "stem")
        if found:
            return found
        tkey = getattr(draft, "template_key", None)
        if tkey is not None:
            return f"template:{tkey}"
        return _first_nonempty_attr(workflow, "_selected_template_name", "selected_template_label")

    if tool_key == "saved_work":
        sel = getattr(widget, "_selected_row", None)
        row = sel() if callable(sel) else None
        return _first_nonempty_attr(row, "manifest_path", "display_name") or _first_nonempty_attr(
            widget, "_active_project_path", "active_project_path"
        )

    if tool_key == "format_explorer":
        sel = getattr(widget, "selected_row", None)
        row = sel() if callable(sel) else None
        return _first_nonempty_attr(row, "extension") or _first_nonempty_attr(widget, "current_file_path", "_current_path")

    if tool_key == "translation_studio":
        return _first_nonempty_attr(widget, "file_game_path", "file_path")

    if tool_key == "item_icons":
        return _first_nonempty_attr(widget, "_current_target_path", "current_source_path")

    if tool_key == "model_library":
        payload = getattr(widget, "_selected_payload", None)
        return payload.get("path", "") if isinstance(payload, dict) else _first_nonempty_attr(payload, "path", "label", "name")

    if tool_key == "text_search":
        res = getattr(widget, "current_preview_result", None)
        return _first_nonempty_attr(res, "path", "archive_path")

    if tool_key == "audio_studio":
        return _first_nonempty_attr(widget, "_pending_open", "current_bank_path")

    if tool_key == "mod_management":
        return _first_nonempty_attr(widget, "_current_page")

    return ""


class ErrorControllerMixin:
    """Unified session error tracking, breadcrumbs, status badge, and popup management."""

    def _initialize_error_reporting(self) -> None:
        self._error_report_dialog: Optional[QDialog] = None
        self._error_shutdown_event = threading.Event()
        self._previous_crash_timer = QTimer(self)
        self._previous_crash_timer.setSingleShot(True)
        self._previous_crash_timer.setInterval(800)
        self._previous_crash_timer.timeout.connect(self._schedule_previous_crash_incident_load)

        self._error_capture_bridge = _ErrorCaptureQtBridge(self)
        self._error_capture_bridge.incident_captured.connect(
            self._handle_error_incident_captured,
            Qt.ConnectionType.QueuedConnection,
        )
        self._error_capture_bridge.previous_crash_loaded.connect(
            self._handle_previous_crash_loaded,
            Qt.ConnectionType.QueuedConnection,
        )
        self._error_capture_bridge.incidents_cleared.connect(
            self._handle_incidents_cleared,
            Qt.ConnectionType.QueuedConnection,
        )
        self._error_breadcrumb_filter: Optional[_ErrorBreadcrumbEventFilter] = None
        self._error_command_ran_connected = False
        self._error_focus_window_connected = False

        service = active_error_capture()
        service.set_code_guidance_map(CODE_GUIDANCE)
        service.set_context_provider(self._collect_active_error_context)
        self._sync_capture_roots()
        service.add_listener(self._on_service_incident_captured)
        service.add_clear_listener(self._on_service_incidents_cleared)

        app = QApplication.instance()
        if app is not None:
            filt = _ErrorBreadcrumbEventFilter(self, self)
            self._error_breadcrumb_filter = filt
            install_app_event_filter(app, filt, (QEvent.Type.MouseButtonRelease,))
            try:
                app.focusWindowChanged.connect(self._on_focus_window_changed_breadcrumb)
                self._error_focus_window_connected = True
            except Exception:
                pass

        registry = getattr(self, "command_registry", None)
        if registry is not None:
            try:
                registry.ran.connect(self._on_command_ran_breadcrumb)
                self._error_command_ran_connected = True
            except Exception:
                pass

        self._sync_error_status_indicators()
        if bool(getattr(self, "_previous_session_unclean", False)):
            self._previous_crash_timer.start()

    def _sync_capture_roots(self) -> None:
        archive_root = ""
        workspace_root = ""
        try:
            archive_root = self.archive.archive_package_root_edit.text().strip()
        except Exception:
            pass
        try:
            settings_path = getattr(self, "settings_file_path", None)
            if settings_path is not None:
                workspace_root = str(Path(settings_path).parent / "workspace")
        except Exception:
            pass
        active_error_capture().configure_paths(archive_root=archive_root, workspace_root=workspace_root)

    def _current_error_tool_key(self) -> str:
        try:
            widget = self._current_navigation_widget()
            key = str(self._tool_key_for_widget(widget) or "")
            if key:
                return key
        except Exception:
            pass
        return ""

    def _collect_active_error_context(self) -> dict[str, str]:
        tool_key = self._current_error_tool_key()
        tool_label = ""
        try:
            titles = getattr(self, "_tool_titles_by_key", {})
            if isinstance(titles, dict):
                tool_label = str(titles.get(tool_key, "") or "")
        except Exception:
            pass
        if not tool_label and tool_key:
            try:
                from cdmw.ui.shell.compact.registry import compact_tool_label

                tool_label = compact_tool_label(tool_key, tool_key)
            except Exception:
                tool_label = tool_key

        last_op = ""
        try:
            raw_op = getattr(self, "_last_active_operation", None)
            if isinstance(raw_op, dict):
                last_op = str(raw_op.get("operation") or "")
        except Exception:
            pass

        archive_root = ""
        try:
            archive_root = self.archive.archive_package_root_edit.text().strip()
        except Exception:
            pass

        workspace_root = ""
        try:
            settings_path = getattr(self, "settings_file_path", None)
            if settings_path is not None:
                workspace_root = str(Path(settings_path).parent / "workspace")
        except Exception:
            pass

        return {
            "tool_key": tool_key,
            "tool_label": tool_label or "Application",
            "operation": last_op,
            "affected_file": _active_file_for_tool(self, tool_key),
            "archive_root": archive_root,
            "workspace_root": workspace_root,
        }

    def _on_command_ran_breadcrumb(self, command_id: str) -> None:
        registry = getattr(self, "command_registry", None)
        label = command_id
        if registry is not None:
            try:
                from cdmw.ui.commands.registry import display_label

                label = display_label(registry.get(command_id).label)
            except Exception:
                pass
        active_error_capture().record_step(
            "command",
            f"Ran command '{label}'",
            tool_key=self._current_error_tool_key(),
        )

    def _on_focus_window_changed_breadcrumb(self, window: object) -> None:
        if window is None:
            return
        try:
            name = str(window.objectName() or "")
            if name in {"ErrorReportDialog", "ProblemReportDialog"} or "ErrorReportDialog" in name:
                return
            title = str(window.title() or "").strip() if callable(getattr(window, "title", None)) else ""
            if title and title != self.windowTitle():
                active_error_capture().record_step(
                    "dialog",
                    f"Opened window '{title[:80]}'",
                    tool_key=self._current_error_tool_key(),
                )
        except Exception:
            pass

    def _on_service_incident_captured(self, incident: ErrorIncident, should_popup: bool) -> None:
        bridge = getattr(self, "_error_capture_bridge", None)
        if bridge is not None and _qt_valid(bridge):
            try:
                bridge.incident_captured.emit(incident, bool(should_popup))
            except RuntimeError:
                pass

    def _on_service_incidents_cleared(self) -> None:
        bridge = getattr(self, "_error_capture_bridge", None)
        if bridge is not None and _qt_valid(bridge):
            try:
                bridge.incidents_cleared.emit()
            except RuntimeError:
                pass

    def _handle_incidents_cleared(self) -> None:
        if bool(getattr(self, "_shutting_down", False)):
            return
        self._sync_error_status_indicators()

    def _can_auto_popup_error(self) -> bool:
        if bool(getattr(self, "_shutting_down", False)) or bool(getattr(self, "_close_after_workers_requested", False)):
            return False
        if not self.isVisible() or self.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
            return False
        app = QApplication.instance()
        if app is None or app.platformName() == "offscreen":
            return False
        if os.environ.get("CDMW_GUI_STARTUP_SMOKE") == "1":
            return False
        if os.environ.get("PYTEST_CURRENT_TEST") and not bool(getattr(self, "_allow_error_auto_popup_in_tests", False)):
            return False
        if app.activeModalWidget() is not None:
            return False
        return True

    def _handle_error_incident_captured(self, incident: object, should_popup: bool) -> None:
        if bool(getattr(self, "_shutting_down", False)):
            return
        self._sync_error_status_indicators()
        dialog = getattr(self, "_error_report_dialog", None)
        if dialog is not None and _qt_valid(dialog) and dialog.isVisible():
            service = active_error_capture()
            dialog.set_incidents(
                service.incidents(),
                selected_incident_id=getattr(incident, "incident_id", ""),
                steps=service.recent_steps(),
            )
            return
        if should_popup and self._can_auto_popup_error() and isinstance(incident, ErrorIncident):
            self.show_error_report_dialog(incident)

    def _schedule_previous_crash_incident_load(self) -> None:
        if bool(getattr(self, "_shutting_down", False)):
            return
        shutdown_event = getattr(self, "_error_shutdown_event", None)
        if shutdown_event is not None and shutdown_event.is_set():
            return
        crash_dir = getattr(self, "crash_reports_dir", None)
        if crash_dir is None:
            return
        reports_path = Path(crash_dir)
        bridge = getattr(self, "_error_capture_bridge", None)

        def _load() -> None:
            if shutdown_event is not None and shutdown_event.is_set():
                return
            files = latest_diagnostic_report_files(reports_path, limit=10, suffixes=frozenset({".log"}))
            latest = latest_issue_report_file(files)
            if latest is None or (shutdown_event is not None and shutdown_event.is_set()):
                return
            incident = incident_from_crash_report_file(latest, app_version=APP_VERSION)
            if (
                incident is None
                or (shutdown_event is not None and shutdown_event.is_set())
                or bridge is None
                or not _qt_valid(bridge)
            ):
                return
            try:
                bridge.previous_crash_loaded.emit(incident)
            except RuntimeError:
                pass

        threading.Thread(target=_load, name="cdmw-previous-crash-loader", daemon=True).start()

    def _handle_previous_crash_loaded(self, incident: object) -> None:
        if bool(getattr(self, "_shutting_down", False)) or not isinstance(incident, ErrorIncident):
            return
        active_error_capture().capture_error(
            kind=incident.kind,
            title=incident.title,
            message=incident.message,
            severity="critical",
            guidance=incident.guidance,
            tool_label=incident.tool_label,
            operation=incident.operation,
            affected_file=incident.affected_file,
            source_location=incident.source_location,
            detail=incident.detail,
            crash_report_path=incident.crash_report_path,
            auto_popup=False,
        )

    def _sync_error_status_indicators(self) -> None:
        service = active_error_capture()
        count = service.error_count()
        latest = service.latest_incident()
        summary = latest.title if latest is not None else ""
        workspace = getattr(self, "compact_workspace", None)
        if workspace is None:
            return
        strip = getattr(workspace, "status_strip", None)
        if strip is not None and hasattr(strip, "set_error_count"):
            strip.set_error_count(count, summary)
        drawer = getattr(workspace, "drawer", None)
        if drawer is not None and hasattr(drawer, "set_error_count"):
            drawer.set_error_count(count)

    def report_error(
        self,
        title: str,
        message: str,
        *,
        kind: str = "ui_error",
        severity: str = "error",
        error_code: str = "",
        guidance: str = "",
        tool_key: str = "",
        operation: str = "",
        affected_file: str = "",
        exc: BaseException | None = None,
        detail: str = "",
        auto_popup: bool = True,
    ) -> ErrorIncident:
        self._sync_capture_roots()
        incident, _is_new = active_error_capture().capture_error(
            kind=kind,
            title=title,
            message=message,
            severity=severity,
            error_code=error_code,
            guidance=guidance,
            tool_key=tool_key,
            operation=operation,
            affected_file=affected_file,
            exc=exc,
            detail=detail,
            auto_popup=auto_popup,
        )
        self._sync_error_status_indicators()
        return incident

    def show_error_report_dialog(self, incident: ErrorIncident | None = None) -> QDialog:
        from cdmw.ui.shell.error_report_dialog import ErrorReportDialog

        self._sync_capture_roots()
        service = active_error_capture()
        incidents = service.incidents()
        steps = service.recent_steps()
        selected_id = incident.incident_id if isinstance(incident, ErrorIncident) else ""

        dialog = getattr(self, "_error_report_dialog", None)
        if dialog is not None and _qt_valid(dialog):
            dialog.set_incidents(incidents, selected_incident_id=selected_id, steps=steps)
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
            return dialog

        export_dir = None
        settings_path = getattr(self, "settings_file_path", None)
        if settings_path is not None:
            export_dir = Path(settings_path).parent

        dialog = ErrorReportDialog(
            incidents,
            selected_incident_id=selected_id,
            steps=steps,
            snapshot_provider=getattr(self, "_problem_report_snapshot", None),
            submit_report_callback=self._open_problem_report_for_incident,
            lookup_code_callback=lambda _code: self.show_documentation_dialog(topic_id="error_code_library"),
            clear_incidents_callback=self._clear_captured_errors,
            redact_fn=service.make_redactor(),
            default_export_dir=export_dir,
            theme_key=str(getattr(self, "current_theme_key", "") or ""),
            language_code=str(getattr(getattr(self, "ui_localizer", None), "language_code", "en") or "en"),
            parent=self,
        )
        self._error_report_dialog = dialog
        dialog.finished.connect(lambda _result: setattr(self, "_error_report_dialog", None))
        dialog.show()
        return dialog

    def _clear_captured_errors(self) -> None:
        active_error_capture().clear_incidents()
        self._sync_error_status_indicators()

    def _open_problem_report_for_incident(self, incident: ErrorIncident | None) -> None:
        if incident is None:
            self.show_problem_report_dialog(prefill=None)
            return
        prefill = problem_report_prefill(incident, redact_fn=active_error_capture().make_redactor())
        self.show_problem_report_dialog(prefill=prefill)

    def _shutdown_error_reporting(self) -> None:
        shutdown_event = getattr(self, "_error_shutdown_event", None)
        if shutdown_event is not None:
            shutdown_event.set()
        crash_timer = getattr(self, "_previous_crash_timer", None)
        if crash_timer is not None and _qt_valid(crash_timer):
            try:
                crash_timer.stop()
            except RuntimeError:
                pass
        try:
            active_error_capture().remove_listener(self._on_service_incident_captured)
            active_error_capture().remove_clear_listener(self._on_service_incidents_cleared)
        except Exception:
            pass
        active_error_capture().set_context_provider(None)
        app = QApplication.instance()
        filt = getattr(self, "_error_breadcrumb_filter", None)
        if app is not None and filt is not None:
            remove_app_event_filter(app, filt)
            self._error_breadcrumb_filter = None
        if app is not None and getattr(self, "_error_focus_window_connected", False):
            try:
                app.focusWindowChanged.disconnect(self._on_focus_window_changed_breadcrumb)
            except (RuntimeError, TypeError):
                pass
            self._error_focus_window_connected = False
        registry = getattr(self, "command_registry", None)
        if registry is not None and getattr(self, "_error_command_ran_connected", False):
            try:
                registry.ran.disconnect(self._on_command_ran_breadcrumb)
            except (RuntimeError, TypeError):
                pass
            self._error_command_ran_connected = False
        dialog = getattr(self, "_error_report_dialog", None)
        if dialog is not None and _qt_valid(dialog):
            try:
                dialog.close()
            except Exception:
                pass
            self._error_report_dialog = None


__all__ = ["ErrorControllerMixin"]
