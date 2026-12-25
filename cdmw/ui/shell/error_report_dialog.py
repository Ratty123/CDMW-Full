"""Unified, copy- and export-ready Error Report popup dialog."""

from __future__ import annotations

import platform
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import QEvent, QSignalBlocker, QTimer, QUrl, Qt, Slot
from PySide6.QtGui import QDesktopServices, QFontDatabase
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.constants import APP_DISCORD_URL, APP_TITLE, APP_VERSION
from cdmw.domain.error_reporting import (
    BreadcrumbStep,
    ErrorIncident,
    format_copyable_error_report,
    format_steps_text,
    format_timestamp,
    redact_error_text,
)
from cdmw.services.error_report_package import (
    ErrorReportPackageRequest,
    ErrorReportPackageResult,
)
from cdmw.services.problem_report_service import ProblemSnapshot
from cdmw.ui.layout_metrics import title_font_points
from cdmw.ui.shell.compact.icons import compact_line_icon
from cdmw.workers.error_report_workers import ErrorReportPackageJob


def _empty_placeholder_incident(steps: Sequence[BreadcrumbStep] = ()) -> ErrorIncident:
    now = time.time()
    return ErrorIncident(
        incident_id="NO-ERRORS-RECORDED",
        fingerprint="none",
        timestamp=now,
        time_text=format_timestamp(now),
        severity="info",
        kind="status",
        title="No errors recorded in this session",
        message=(
            "No errors have been captured during this session yet. "
            "You can still copy your recent session steps, save a diagnostic report package, "
            "or submit a problem report."
        ),
        tool_label="Application",
        source_location="session",
        steps=tuple(steps),
        app_version=APP_VERSION,
        os_summary=f"{platform.system()} {platform.release()} / Python {platform.python_version()}",
        runtime_mode="packaged" if getattr(sys, "frozen", False) else "source",
    )


class ErrorReportDialog(QDialog):
    """Unified popup presenting error context, steps taken, copy, ZIP export, and report handoff."""

    def __init__(
        self,
        incidents: Sequence[ErrorIncident] = (),
        *,
        selected_incident_id: str = "",
        steps: Sequence[BreadcrumbStep] = (),
        snapshot_provider: Callable[[], ProblemSnapshot] | None = None,
        submit_report_callback: Callable[[ErrorIncident], None] | None = None,
        lookup_code_callback: Callable[[str], None] | None = None,
        clear_incidents_callback: Callable[[], None] | None = None,
        redact_fn: Callable[[str], str] | None = None,
        default_export_dir: Path | None = None,
        theme_key: str = "",
        language_code: str = "en",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setObjectName("ErrorReportDialog")
        self.setWindowTitle("Error Report")
        self.resize(780, 620)
        self.setMinimumSize(500, 420)

        self._snapshot_provider = snapshot_provider
        self._submit_report_callback = submit_report_callback
        self._lookup_code_callback = lookup_code_callback
        self._clear_incidents_callback = clear_incidents_callback
        self._redact_fn = redact_fn if callable(redact_fn) else redact_error_text
        self._default_export_dir = default_export_dir
        self._theme_key = str(theme_key or "")
        self._language_code = str(language_code or "en")
        self._steps_fallback = tuple(steps)
        self._incidents: tuple[ErrorIncident, ...] = ()
        self._active_incident: ErrorIncident = _empty_placeholder_incident(steps)
        self._has_real_incidents = False
        self._generation = 0
        self._closed = False
        self._package_job: ErrorReportPackageJob | None = None
        self._last_saved_package: Path | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_header())
        body_container = QWidget(self)
        body = QVBoxLayout(body_container)
        body.setContentsMargins(18, 14, 18, 14)
        body.setSpacing(12)
        body.addWidget(self._build_summary_card())
        body.addWidget(self._build_context_card())
        body.addWidget(self._build_details_tabs(), 1)
        root.addWidget(body_container, 1)

        root.addWidget(self._build_status_bar())
        root.addWidget(self._build_footer())

        self.set_incidents(incidents, selected_incident_id=selected_incident_id, steps=steps)

    def _build_header(self) -> QFrame:
        header = QFrame(self)
        header.setObjectName("ErrorReportHeader")
        outer = QHBoxLayout(header)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(12)

        self.icon_label = QLabel(header)
        self.icon_label.setPixmap(compact_line_icon("alert", self.palette(), size=24).pixmap(24, 24))
        self.icon_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        outer.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(4)

        self.title_label = QLabel(header)
        self.title_label.setObjectName("ErrorReportTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        title_font = self.title_label.font()
        title_font.setPointSizeF(title_font_points(title_font.pointSizeF(), 3))
        title_font.setBold(True)
        self.title_label.setFont(title_font)
        title_col.addWidget(self.title_label)

        badges = QHBoxLayout()
        badges.setContentsMargins(0, 0, 0, 0)
        badges.setSpacing(8)
        self.severity_badge = QLabel(header)
        self.severity_badge.setObjectName("ErrorReportSeverityBadge")
        self.severity_badge.setTextFormat(Qt.TextFormat.PlainText)
        self.code_badge = QLabel(header)
        self.code_badge.setObjectName("ErrorReportCodeBadge")
        self.code_badge.setTextFormat(Qt.TextFormat.PlainText)
        self.code_badge.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.meta_label = QLabel(header)
        self.meta_label.setObjectName("ErrorReportMeta")
        self.meta_label.setTextFormat(Qt.TextFormat.PlainText)
        self.meta_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        badges.addWidget(self.severity_badge)
        badges.addWidget(self.code_badge)
        badges.addWidget(self.meta_label, 1)
        title_col.addLayout(badges)
        outer.addLayout(title_col, 1)

        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.incident_picker = QComboBox(header)
        self.incident_picker.setObjectName("ErrorReportIncidentPicker")
        self.incident_picker.setMinimumWidth(180)
        self.incident_picker.currentIndexChanged.connect(self._on_incident_selected)
        self.clear_button = QPushButton("Clear", header)
        self.clear_button.setObjectName("ErrorReportQuietButton")
        self.clear_button.clicked.connect(self._clear_incidents)
        controls.addWidget(self.incident_picker)
        controls.addWidget(self.clear_button)
        outer.addLayout(controls, 0)
        return header

    def _build_summary_card(self) -> QWidget:
        wrapper = QWidget(self)
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        card = QFrame(wrapper)
        card.setObjectName("ErrorReportCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(6)
        self.message_label = QLabel(card)
        self.message_label.setObjectName("ErrorReportMessage")
        self.message_label.setWordWrap(True)
        self.message_label.setTextFormat(Qt.TextFormat.PlainText)
        self.message_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card_layout.addWidget(self.message_label)
        layout.addWidget(card)

        self.guidance_card = QFrame(wrapper)
        self.guidance_card.setObjectName("ErrorReportGuidance")
        guide_layout = QHBoxLayout(self.guidance_card)
        guide_layout.setContentsMargins(14, 10, 14, 10)
        guide_layout.setSpacing(10)
        self.guidance_label = QLabel(self.guidance_card)
        self.guidance_label.setObjectName("ErrorReportGuidanceText")
        self.guidance_label.setWordWrap(True)
        self.guidance_label.setTextFormat(Qt.TextFormat.PlainText)
        self.guidance_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lookup_code_button = QPushButton("Look up code", self.guidance_card)
        self.lookup_code_button.setObjectName("ErrorReportQuietButton")
        self.lookup_code_button.clicked.connect(self._lookup_current_code)
        guide_layout.addWidget(self.guidance_label, 1)
        guide_layout.addWidget(self.lookup_code_button)
        layout.addWidget(self.guidance_card)
        return wrapper

    def _build_context_card(self) -> QFrame:
        card = QFrame(self)
        card.setObjectName("ErrorReportContextCard")
        grid = QGridLayout(card)
        grid.setContentsMargins(14, 10, 14, 10)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)

        self._context_rows: dict[str, tuple[QLabel, QLabel]] = {}
        fields = (
            ("version", "CDMW version"),
            ("tool", "Tool"),
            ("operation", "Action"),
            ("affected_file", "File being edited"),
            ("source_location", "Source location"),
            ("exception_type", "Exception"),
        )
        fixed_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        for row, (key, caption) in enumerate(fields):
            label = QLabel(caption, card)
            label.setObjectName("ErrorReportFieldLabel")
            value = QLabel(card)
            value.setObjectName("ErrorReportFieldValue")
            value.setWordWrap(True)
            value.setTextFormat(Qt.TextFormat.PlainText)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            if key in {"source_location", "affected_file"}:
                value.setFont(fixed_font)
            grid.addWidget(label, row, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(value, row, 1)
            self._context_rows[key] = (label, value)
        grid.setColumnStretch(1, 1)
        return card

    def _build_details_tabs(self) -> QWidget:
        wrapper = QWidget(self)
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.tabs = QTabWidget(wrapper)
        self.tabs.setObjectName("ErrorReportTabs")

        steps_page = QWidget(self.tabs)
        steps_layout = QVBoxLayout(steps_page)
        steps_layout.setContentsMargins(8, 8, 8, 8)
        steps_layout.setSpacing(6)
        self.steps_view = QPlainTextEdit(steps_page)
        self.steps_view.setObjectName("ErrorReportStepsView")
        self.steps_view.setReadOnly(True)
        steps_layout.addWidget(self.steps_view, 1)
        self.tabs.addTab(steps_page, "Steps Taken")

        details_page = QWidget(self.tabs)
        details_layout = QVBoxLayout(details_page)
        details_layout.setContentsMargins(8, 8, 8, 8)
        details_layout.setSpacing(6)
        self.details_view = QPlainTextEdit(details_page)
        self.details_view.setObjectName("ErrorReportDetailsView")
        self.details_view.setReadOnly(True)
        self.details_view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.include_traceback_check = QCheckBox("Include full traceback when copying", details_page)
        self.include_traceback_check.setChecked(True)
        details_layout.addWidget(self.details_view, 1)
        details_layout.addWidget(self.include_traceback_check)
        self.tabs.addTab(details_page, "Technical Details")

        layout.addWidget(self.tabs, 1)
        self.privacy_note = QLabel(
            "Personal folder paths and credentials are redacted when copying or exporting.",
            wrapper,
        )
        self.privacy_note.setObjectName("ErrorReportMeta")
        self.privacy_note.setWordWrap(True)
        self.privacy_note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.privacy_note)
        return wrapper

    def _build_status_bar(self) -> QFrame:
        self.status_bar = QFrame(self)
        self.status_bar.setObjectName("ErrorReportStatusBar")
        layout = QHBoxLayout(self.status_bar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.status_label = QLabel(self.status_bar)
        self.status_label.setObjectName("ErrorReportStatus")
        self.status_label.setWordWrap(True)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.cancel_export_button = QPushButton("Cancel", self.status_bar)
        self.cancel_export_button.setObjectName("ErrorReportQuietButton")
        self.cancel_export_button.clicked.connect(self.cancel_error_package)
        self.cancel_export_button.hide()
        self.open_folder_button = QPushButton("Open Folder", self.status_bar)
        self.open_folder_button.setObjectName("ErrorReportQuietButton")
        self.open_folder_button.clicked.connect(self._open_saved_folder)
        self.open_folder_button.hide()
        layout.addWidget(self.status_label, 1)
        layout.addWidget(self.cancel_export_button)
        layout.addWidget(self.open_folder_button)
        self.status_bar.hide()
        return self.status_bar

    def _build_footer(self) -> QFrame:
        footer = QFrame(self)
        footer.setObjectName("ErrorReportFooter")
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(8)

        self.copy_button = QPushButton("Copy Error", footer)
        self.copy_button.setObjectName("ErrorReportPrimaryButton")
        self.copy_button.setDefault(True)
        self.copy_button.clicked.connect(self.copy_error_report)

        self.save_package_button = QPushButton("Save Report (.zip)...", footer)
        self.save_package_button.setObjectName("ErrorReportSaveButton")
        self.save_package_button.clicked.connect(self.save_error_package)

        self.submit_report_button = QPushButton("Submit a Report...", footer)
        self.submit_report_button.setObjectName("ErrorReportSubmitButton")
        self.submit_report_button.clicked.connect(self.submit_problem_report)

        self.discord_button = QPushButton("Discord", footer)
        self.discord_button.setObjectName("ErrorReportQuietButton")
        self.discord_button.setToolTip("Open the Discord community in your browser.")
        self.discord_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(APP_DISCORD_URL)))

        self.close_button = QPushButton("Close", footer)
        self.close_button.clicked.connect(self.close)

        layout.addWidget(self.copy_button)
        layout.addWidget(self.save_package_button)
        layout.addWidget(self.submit_report_button)
        layout.addStretch(1)
        layout.addWidget(self.discord_button)
        layout.addWidget(self.close_button)
        return footer

    def current_incident(self) -> ErrorIncident:
        return self._active_incident

    def set_incidents(
        self,
        incidents: Sequence[ErrorIncident],
        *,
        selected_incident_id: str = "",
        steps: Sequence[BreadcrumbStep] | None = None,
    ) -> None:
        if steps is not None:
            self._steps_fallback = tuple(steps)
        items = tuple(incidents)
        self._has_real_incidents = bool(items)
        self._incidents = items if items else (_empty_placeholder_incident(self._steps_fallback),)

        target_index = 0
        if selected_incident_id:
            for idx, item in enumerate(self._incidents):
                if item.incident_id == selected_incident_id:
                    target_index = idx
                    break

        with QSignalBlocker(self.incident_picker):
            self.incident_picker.clear()
            for item in self._incidents:
                count_suffix = f" (×{item.occurrence_count})" if item.occurrence_count > 1 else ""
                label = f"{item.incident_id} — {item.title[:48]}{count_suffix}"
                self.incident_picker.addItem(label, item.incident_id)
            self.incident_picker.setCurrentIndex(target_index)
        self.incident_picker.setVisible(len(self._incidents) > 1)
        self.clear_button.setVisible(self._has_real_incidents and self._clear_incidents_callback is not None)
        self._render_incident(self._incidents[target_index])

    @Slot(int)
    def _on_incident_selected(self, index: int) -> None:
        if 0 <= index < len(self._incidents):
            self._render_incident(self._incidents[index])

    def _redacted(self, text: str) -> str:
        return self._redact_fn(text) if callable(self._redact_fn) else str(text or "")

    def _set_context_row(self, key: str, text: str, *, hide_when_empty: bool = False) -> None:
        label_widget, value_widget = self._context_rows[key]
        cleaned = str(text or "").strip()
        visible = bool(cleaned) or not hide_when_empty
        label_widget.setVisible(visible)
        value_widget.setVisible(visible)
        value_widget.setText(cleaned or "Not specified")

    def _render_incident(self, incident: ErrorIncident) -> None:
        self._active_incident = incident
        self.title_label.setText(self._redacted(incident.title))

        sev = str(incident.severity or "error").lower()
        self.severity_badge.setText(sev.upper())
        self.severity_badge.setProperty("severity", sev)
        self.severity_badge.style().unpolish(self.severity_badge)
        self.severity_badge.style().polish(self.severity_badge)

        self.code_badge.setText(incident.error_code)
        self.code_badge.setVisible(bool(incident.error_code))

        meta_parts = [incident.incident_id, incident.time_text]
        if incident.occurrence_count > 1:
            meta_parts.append(f"Repeated {incident.occurrence_count} times")
        self.meta_label.setText("  ·  ".join(part for part in meta_parts if part))

        redacted_msg = self._redacted(incident.message)
        msg_lines = redacted_msg.splitlines()
        if len(msg_lines) > 10:
            redacted_msg = "\n".join(msg_lines[:10]) + "\n..."
        if len(redacted_msg) > 1000:
            redacted_msg = redacted_msg[:996].rstrip() + "\n..."
        self.message_label.setText(redacted_msg)

        guidance = self._redacted(incident.guidance)
        self.guidance_label.setText(guidance)
        can_lookup = bool(incident.error_code and callable(self._lookup_code_callback))
        self.lookup_code_button.setVisible(can_lookup)
        self.guidance_card.setVisible(bool(guidance or can_lookup))

        version_text = incident.app_version or APP_VERSION
        if incident.runtime_mode:
            version_text += f" ({incident.runtime_mode})"
        if incident.os_summary:
            version_text += f" · {incident.os_summary}"
        self._set_context_row("version", version_text)
        self._set_context_row("tool", incident.tool_label or incident.tool_key or "Application")
        self._set_context_row("operation", self._redacted(incident.operation), hide_when_empty=True)
        self._set_context_row("affected_file", self._redacted(incident.affected_file))
        self._set_context_row("source_location", self._redacted(incident.source_location) or "unknown")
        self._set_context_row("exception_type", incident.exception_type, hide_when_empty=True)

        self.steps_view.setPlainText(format_steps_text(incident.steps, redact_fn=self._redact_fn))
        self.details_view.setPlainText(
            format_copyable_error_report(
                incident,
                redact_fn=self._redact_fn,
                include_traceback=True,
                include_steps=True,
            )
        )
        self.submit_report_button.setEnabled(callable(self._submit_report_callback))

    def _show_status(self, message: str, *, saved_path: Path | None = None, exporting: bool = False) -> None:
        self._last_saved_package = saved_path
        self.status_label.setText(str(message or ""))
        self.cancel_export_button.setVisible(bool(exporting))
        self.open_folder_button.setVisible((not exporting) and saved_path is not None)
        self.status_bar.setVisible(bool(message))

    @Slot()
    def copy_error_report(self) -> str:
        text = format_copyable_error_report(
            self._active_incident,
            redact_fn=self._redact_fn,
            include_traceback=self.include_traceback_check.isChecked(),
            include_steps=True,
        )
        app = QApplication.instance()
        if app is not None:
            app.clipboard().setText(text)
        self._show_status("Copied to clipboard. You can paste this into Discord or a bug report.")
        return text

    @Slot()
    def save_error_package(self) -> None:
        if self._closed or self._package_job is not None:
            return
        base_dir = self._default_export_dir or Path.home()
        default_name = f"cdmw_error_report_{self._active_incident.incident_id}.zip"
        selected, _ = QFileDialog.getSaveFileName(
            self,
            "Save Error Report Package",
            str(base_dir / default_name),
            "ZIP archive (*.zip);;All files (*.*)",
        )
        if not selected or self._closed or self._package_job is not None:
            return
        target = Path(selected).expanduser()
        if target.suffix.lower() != ".zip":
            target = target.with_name(target.name + ".zip")

        snapshot = (
            self._snapshot_provider()
            if callable(self._snapshot_provider)
            else ProblemSnapshot(captured_at=time.time())
        )
        steps = self._active_incident.steps or self._steps_fallback
        request = ErrorReportPackageRequest(
            target=target,
            incident=self._active_incident,
            all_incidents=self._incidents if self._has_real_incidents else (),
            steps=steps,
            snapshot=snapshot,
            app_title=APP_TITLE,
            app_version=APP_VERSION,
            theme=self._theme_key,
            language=self._language_code,
        )
        self._generation += 1
        generation = self._generation
        job = ErrorReportPackageJob(generation, request)
        self._package_job = job
        job.completed.connect(self._on_package_completed)
        job.failed.connect(self._on_package_failed)
        job.stopped.connect(self._on_package_stopped)
        self.save_package_button.setEnabled(False)
        self._show_status("Saving error report package...", exporting=True)
        job.start()

    @Slot()
    def cancel_error_package(self) -> None:
        job = self._package_job
        if job is None:
            return
        self._generation += 1
        job.cancel()
        if not self._closed:
            self.save_package_button.setEnabled(True)
            self._show_status("Error report export stopped by user.", exporting=False)

    @Slot(int, object)
    def _on_package_completed(self, request_id: int, result: object) -> None:
        if self._closed or request_id != self._generation or not isinstance(result, ErrorReportPackageResult):
            return
        self._show_status(f"Saved error report: {result.target.name}", saved_path=result.target, exporting=False)

    @Slot(int, str)
    def _on_package_failed(self, request_id: int, message: str) -> None:
        if self._closed or request_id != self._generation:
            return
        self._show_status(f"Could not save error report: {message}", exporting=False)

    @Slot()
    def _on_package_stopped(self) -> None:
        self._package_job = None
        if not self._closed:
            self.save_package_button.setEnabled(True)
            self.cancel_export_button.hide()

    @Slot()
    def _open_saved_folder(self) -> None:
        if self._last_saved_package is None or not self._last_saved_package.parent.exists():
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_saved_package.parent.resolve())))

    @Slot()
    def submit_problem_report(self) -> None:
        cb = self._submit_report_callback
        if not callable(cb):
            return
        incident = self._active_incident if self._has_real_incidents else None
        if self.isModal():
            self.accept()
            QTimer.singleShot(0, lambda cb=cb, incident=incident: cb(incident))
            return
        cb(incident)

    @Slot()
    def _lookup_current_code(self) -> None:
        cb = self._lookup_code_callback
        code = self._active_incident.error_code
        if not callable(cb) or not code:
            return
        if self.isModal():
            self.accept()
            QTimer.singleShot(0, lambda cb=cb, code=code: cb(code))
            return
        cb(code)

    @Slot()
    def _clear_incidents(self) -> None:
        if callable(self._clear_incidents_callback):
            self._clear_incidents_callback()
        self.set_incidents((), steps=self._steps_fallback)
        self._show_status("Cleared recorded session errors.")

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._generation += 1
        if self._package_job is not None:
            self._package_job.cancel()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event is not None and event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            if hasattr(self, "icon_label"):
                self.icon_label.setPixmap(compact_line_icon("alert", self.palette(), size=24).pixmap(24, 24))

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)

    def reject(self) -> None:
        self._shutdown()
        super().reject()

    def done(self, result: int) -> None:
        self._shutdown()
        super().done(result)


__all__ = ["ErrorReportDialog"]
