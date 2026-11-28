from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QProgressBar, QPushButton, QWidget

from cdmw.app.events import AppEventBus
from cdmw.constants import APP_VERSION
from cdmw.domain.archives.catalogue_operations import ArchiveBackendError
from cdmw.domain.cancellation import RunCancelled
from cdmw.domain.error_reporting import (
    BreadcrumbStep,
    ErrorIncident,
    extract_error_code,
    format_copyable_error_report,
    format_steps_text,
    incident_to_dict,
    is_error_like_message,
    problem_report_prefill,
    redact_error_text,
    resolve_error_guidance,
    should_auto_popup_status_error,
)
from cdmw.services.diagnostics_service import RuntimeDiagnosticLogHandler, RuntimeEventRecorder
from cdmw.services.error_capture_service import (
    ErrorCaptureService,
    active_error_capture,
    capture_application_error,
    incident_from_crash_report_file,
    record_error_breadcrumb,
    reset_active_error_capture,
)
from cdmw.services.error_report_package import (
    ErrorReportPackageRequest,
    ErrorReportPackageResult,
    build_error_report_package,
)
from cdmw.services.problem_report_service import ProblemDetails, ProblemSnapshot
from cdmw.services.service_container import ServiceContainer
from cdmw.services.settings_service import create_settings
from cdmw.ui.archive_browser.failure_report import ArchiveFailurePanel
from cdmw.ui.commands import Command, CommandRegistry
from cdmw.ui.localization import _maybe_capture_and_present_error_messagebox
from cdmw.ui.main_window import MainWindow
from cdmw.ui.shell.app_context import AppContext
from cdmw.ui.shell.compact.activity import ActivityHistory
from cdmw.ui.shell.compact.drawer import CompactActivityDrawer
from cdmw.ui.shell.compact.status_strip import CompactBottomStatusStrip
from cdmw.ui.shell.error_controller import _ErrorBreadcrumbEventFilter
from cdmw.ui.shell.error_report_dialog import ErrorReportDialog
from cdmw.ui.shell.problem_report_dialog import ProblemReportDialog
from cdmw.ui.themes import build_app_stylesheet


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_domain_redaction_code_extraction_and_prefill(tmp_path: Path) -> None:
    user_home = str(Path.home())
    raw = f"Failed reading {user_home}\\Mods\\test.pac (token=secret_abc) [WinError 5]"
    redacted = redact_error_text(raw, user_profile=user_home, workspace_root=str(tmp_path))
    assert user_home not in redacted
    assert "secret_abc" not in redacted

    assert extract_error_code("Shader check failed: MAT_SHADER_MISMATCH") == "MAT_SHADER_MISMATCH"
    assert extract_error_code("Archive worker returned worker_failure") == "worker_failure"
    assert extract_error_code(raw, explicit_code="WIN32-5") == "WIN32-5"

    assert "WinError 5" in resolve_error_guidance("", raw, "PermissionError")
    assert "0xC0000005" in resolve_error_guidance("", "Worker exited with 0xC0000005", "")
    assert is_error_like_message("Save Failed", "Could not save mod package.") is True
    assert is_error_like_message("Notice", "Select an archive entry first.") is False

    steps = (
        BreadcrumbStep(
            timestamp=100.0,
            time_text="12:00:00",
            category="navigation",
            tool_key="mesh_editor",
            summary="Opened Mesh Editor",
            target="character/hero.pac",
        ),
        BreadcrumbStep(
            timestamp=101.0,
            time_text="12:00:01",
            category="operation",
            tool_key="mesh_editor",
            summary="Started Build Mod",
            target="character/hero.pac",
        ),
    )
    incident = ErrorIncident(
        incident_id="ERR-20261128-0001",
        fingerprint="fp-1",
        timestamp=102.0,
        time_text="12:00:02",
        severity="error",
        kind="exception",
        title="Build Mod failed",
        message=f"Could not write {user_home}\\hero.pac",
        error_code="WIN32-5",
        guidance="Check permissions.",
        tool_key="mesh_editor",
        tool_label="Mesh Editor",
        operation="Build Mod",
        affected_file=f"{user_home}\\hero.pac",
        source_location="cdmw/ui/mesh_editor/tab.py:42 in _build",
        exception_type="PermissionError",
        traceback_text=f'Traceback:\n  File "{user_home}\\hero.py", line 10\nPermissionError: denied',
        steps=steps,
        app_version=APP_VERSION,
        os_summary="Windows 11 / Python 3.14",
        runtime_mode="source",
    )

    redact_fn = lambda s: redact_error_text(s, user_profile=user_home, workspace_root=str(tmp_path))
    copy_text = format_copyable_error_report(incident, redact_fn=redact_fn)
    assert "ERR-20261128-0001" in copy_text
    assert APP_VERSION in copy_text
    assert "Mesh Editor" in copy_text
    assert "Opened Mesh Editor" in copy_text
    assert user_home not in copy_text
    assert "Traceback" in copy_text

    brief_text = format_copyable_error_report(incident, include_traceback=False)
    assert "Traceback:\n" not in brief_text

    prefill = problem_report_prefill(incident, redact_fn=redact_fn)
    assert prefill["tool_key"] == "mesh_editor"
    assert prefill["problem_type"] == "CDMW error / crash"
    assert len(prefill["summary"]) >= 10
    assert "1. [12:00:00] [mesh_editor] Opened Mesh Editor" in prefill["steps"]
    assert user_home not in prefill["input_item"]
    assert "Error code: WIN32-5" in prefill["actual"]

    payload = incident_to_dict(incident)
    assert payload["incident_id"] == "ERR-20261128-0001"
    assert len(payload["steps"]) == 2
    assert "1. [12:00:00]" in format_steps_text(steps)


def test_capture_service_correlation_dedup_and_crash_report(tmp_path: Path) -> None:
    service = ErrorCaptureService()
    service.record_step("navigation", "Opened Texture Studio", tool_key="textures")
    service.record_step("navigation", "Opened Texture Studio", tool_key="textures")
    assert len(service.recent_steps()) == 1

    try:
        raise ValueError("Texture header invalid")
    except ValueError as exc:
        service.record_worker_exception(
            str(exc),
            exc_info=sys.exc_info(),
            operation="Convert DDS",
            affected_file="textures/hero_albedo.dds",
        )

    incident, is_new = service.capture_error(
        title="Task failed",
        message="Texture header invalid",
        kind="worker",
        tool_key="textures",
        tool_label="Textures",
        source_location="test_mod.py:12",
    )
    assert is_new is True
    assert incident.exception_type == "ValueError"
    assert "ValueError: Texture header invalid" in incident.traceback_text
    assert incident.operation == "Convert DDS"
    assert incident.affected_file == "textures/hero_albedo.dds"
    assert len(incident.steps) == 1

    # Repeating the identical incident within DEDUP_WINDOW_SECONDS increments count.
    dup, dup_is_new = service.capture_error(
        title="Task failed",
        message="Texture header invalid",
        kind="worker",
        tool_key="textures",
        tool_label="Textures",
        source_location="test_mod.py:12",
    )
    assert dup_is_new is False
    assert dup.incident_id == incident.incident_id
    assert dup.occurrence_count == 2
    assert service.error_count() == 1

    # Logging handler forwards ERROR+ records into active_error_capture().
    reset_active_error_capture()
    handler = RuntimeDiagnosticLogHandler(RuntimeEventRecorder(tmp_path / "events.log", session_id="test-session"))
    logger = logging.getLogger("cdmw.test.error_capture")
    logger.setLevel(logging.ERROR)
    logger.addHandler(handler)
    try:
        try:
            raise RuntimeError("boom in logger")
        except RuntimeError:
            logger.exception("Failure while logging test")
    finally:
        logger.removeHandler(handler)
    assert active_error_capture().error_count() >= 1
    assert active_error_capture()._correlate_recent_exception("Failure while logging test") is not None
    reset_active_error_capture()

    crash_file = tmp_path / "cdmw_crash_20261128_000001.log"
    context_json = json.dumps(
        {
            "selected_archive_path": "character/hero.pac",
            "last_active_operation": {"operation": "Export mod"},
            "current_tab": "Mesh Editor",
        },
        indent=2,
    )
    crash_file.write_text(
        "\n".join(
            [
                f"CDMW Crash Report v{APP_VERSION}",
                "Time: 2026-11-28 00:00:01",
                f"Version: {APP_VERSION}",
                "Kind: previous_session_unclean_exit",
                "Likely Location: cdmw/ui/mesh_editor/tab.py:99 in export",
                "Exception: RuntimeError: native mesh bridge aborted",
                "",
                "Context:",
                context_json,
                "",
            ]
        ),
        encoding="utf-8",
    )
    loaded = incident_from_crash_report_file(crash_file)
    assert loaded is not None
    assert loaded.kind == "previous_session_unclean_exit"
    assert loaded.tool_label == "Mesh Editor"
    assert loaded.operation == "Export mod"
    assert loaded.affected_file == "character/hero.pac"


def test_build_error_report_package_redacted_and_cancellable(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    logs_dir = profile / "logs"
    logs_dir.mkdir(parents=True)
    log_file = logs_dir / "cdmw_runtime.log"
    log_file.write_text(f"Started in {tmp_path}\\secret_user\\game\n", encoding="utf-8")

    snapshot = ProblemSnapshot(
        captured_at=100.0,
        workspace_root=str(profile),
        archive_root=str(tmp_path / "secret_user" / "game"),
        live_log=str(log_file),
        event_log="Opened Mesh Editor",
        context_json=json.dumps({"app_version": APP_VERSION}),
    )
    incident = ErrorIncident(
        incident_id="ERR-20261128-9999",
        fingerprint="fp-zip",
        timestamp=200.0,
        time_text="12:05:00",
        severity="error",
        kind="exception",
        title="Mesh export failed",
        message=f"Failed reading {tmp_path}\\secret_user\\game\\armor.pac",
        error_code="WIN32-2",
        tool_key="mesh_editor",
        tool_label="Mesh Editor",
        operation="Export mesh",
        affected_file=f"{tmp_path}\\secret_user\\game\\armor.pac",
        source_location="cdmw/test.py:1",
        app_version=APP_VERSION,
        os_summary="Windows 11",
        steps=(
            BreadcrumbStep(
                timestamp=199.0,
                time_text="12:04:59",
                category="operation",
                tool_key="mesh_editor",
                summary="Clicked Export",
                target="armor.pac",
            ),
        ),
    )

    out_zip = tmp_path / "out" / "error_report.zip"
    res = build_error_report_package(
        ErrorReportPackageRequest(
            target=out_zip,
            incident=incident,
            all_incidents=(incident,),
            steps=incident.steps,
            snapshot=snapshot,
            app_title="CDMW",
            app_version=APP_VERSION,
            theme="graphite",
            language="en",
        )
    )
    assert isinstance(res, ErrorReportPackageResult)
    assert out_zip.exists()
    with zipfile.ZipFile(out_zip) as zf:
        names = set(zf.namelist())
        assert "README_ERROR_REPORT.txt" in names
        assert "error_incident.json" in names
        assert "steps_taken.txt" in names
        assert "environment.json" in names
        readme = zf.read("README_ERROR_REPORT.txt").decode("utf-8")
        assert "secret_user" not in readme
        assert "ERR-20261128-9999" in readme
        incident_json = zf.read("error_incident.json").decode("utf-8")
        assert "secret_user" not in incident_json

    cancel_event = threading.Event()
    cancel_event.set()
    cancelled_zip = tmp_path / "out" / "cancelled.zip"
    try:
        build_error_report_package(
            ErrorReportPackageRequest(
                target=cancelled_zip,
                incident=incident,
                all_incidents=(incident,),
                steps=incident.steps,
                snapshot=snapshot,
                app_title="CDMW",
                app_version=APP_VERSION,
                theme="graphite",
                language="en",
            ),
            stop_event=cancel_event,
        )
        assert False, "Expected RunCancelled on pre-set stop_event"
    except RunCancelled:
        assert not cancelled_zip.exists()


def test_error_report_dialog_ui_copy_clear_prefill_and_themes(monkeypatch, tmp_path: Path) -> None:
    app = _app()
    inc1 = ErrorIncident(
        incident_id="ERR-1",
        fingerprint="fp1",
        timestamp=100.0,
        time_text="10:00:00",
        severity="error",
        kind="command",
        title="Command failed",
        message="Archive could not be opened [WinError 32]",
        error_code="WIN32-32",
        guidance="Close another tool locking the archive.",
        tool_key="archive_browser",
        tool_label="Browse Archives",
        operation="Open archive",
        affected_file="0001/0.paz",
        source_location="cdmw/ui/archive.py:12",
        exception_type="PermissionError",
        traceback_text="Traceback (most recent call last):\nPermissionError: locked",
        steps=(
            BreadcrumbStep(
                timestamp=99.0,
                time_text="09:59:59",
                category="navigation",
                tool_key="archive_browser",
                summary="Selected 0001/0.paz",
            ),
        ),
        app_version=APP_VERSION,
        os_summary="Windows 11",
    )
    inc2 = ErrorIncident(
        incident_id="ERR-2",
        fingerprint="fp2",
        timestamp=200.0,
        time_text="10:01:00",
        severity="warning",
        kind="status",
        title="Texture warning",
        message="Texture mip count mismatch",
        tool_key="textures",
        tool_label="Textures",
        app_version=APP_VERSION,
        os_summary="Windows 11",
    )

    submitted: list[ErrorIncident] = []
    looked_up: list[str] = []
    cleared: list[bool] = []
    snap = ProblemSnapshot(captured_at=200.0)

    dlg = ErrorReportDialog(
        (inc1, inc2),
        selected_incident_id="ERR-1",
        snapshot_provider=lambda: snap,
        submit_report_callback=submitted.append,
        lookup_code_callback=looked_up.append,
        clear_incidents_callback=lambda: cleared.append(True),
        default_export_dir=tmp_path,
        theme_key="graphite",
    )
    try:
        assert dlg.current_incident().incident_id == "ERR-1"
        assert APP_VERSION in dlg._context_rows["version"][1].text()
        assert dlg._context_rows["affected_file"][1].text() == "0001/0.paz"
        assert "WIN32-32" in dlg.code_badge.text()
        assert "Selected 0001/0.paz" in dlg.steps_view.toPlainText()

        dlg.copy_error_report()
        clipboard_text = app.clipboard().text()
        assert "ERR-1" in clipboard_text
        assert "0001/0.paz" in clipboard_text

        dlg.lookup_code_button.click()
        assert looked_up == ["WIN32-32"]

        dlg.submit_report_button.click()
        assert len(submitted) == 1 and submitted[0].incident_id == "ERR-1"

        # Verify async ZIP save runs through worker and surfaces status + Open Folder.
        target_zip = tmp_path / "dialog_export.zip"
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            lambda *args, **kwargs: (str(target_zip), "ZIP archive (*.zip)"),
        )
        dlg.save_error_package()
        for _ in range(100):
            app.processEvents()
            if target_zip.exists() and dlg.save_package_button.isEnabled():
                break
            time.sleep(0.02)
        assert target_zip.exists()
        assert dlg._last_saved_package == target_zip
        assert "Saved error report" in dlg.status_label.text()

        # Verify prefill integrates cleanly into ProblemReportDialog.
        prefill = problem_report_prefill(inc1)
        prd = ProblemReportDialog(snap, prefill=prefill)
        try:
            details = prd._details()
            assert isinstance(details, ProblemDetails)
            assert details.tool == "Browse Archives"
            assert details.problem_type == "CDMW error / crash"
            assert details.input_item == "0001/0.paz"
            assert "Selected 0001/0.paz" in details.steps
        finally:
            prd.close()

        dlg.clear_button.click()
        assert cleared == [True]
        assert not dlg._has_real_incidents
    finally:
        dlg.close()
        app.processEvents()

    for theme_key in ("graphite", "light", "desert_dawn", "high_contrast", "oled_black"):
        css = build_app_stylesheet(theme_key)
        assert "#ErrorReportDialog" in css
        assert "#CompactErrorsToggle" in css


def test_shell_error_capture_hooks_and_widgets(monkeypatch, tmp_path: Path) -> None:
    app = _app()
    reset_active_error_capture()

    # CommandRegistry failure capture
    def _boom_cmd() -> None:
        raise RuntimeError("Command exploded cleanly")

    registry = CommandRegistry()
    registry.register(Command("shell.fail", "Fail Command", "shell", _boom_cmd))
    reason = registry.run_or_reason("shell.fail")
    assert bool(reason)
    assert any("Command exploded cleanly" in inc.message for inc in active_error_capture().incidents())

    # Breadcrumb event filter records button clicks without leaking text fields
    shell_stub = type("_Stub", (), {"_current_error_tool_key": lambda self: "textures"})()
    btn = QPushButton("&Apply Texture")
    filt = _ErrorBreadcrumbEventFilter(shell_stub)
    evt = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        btn.rect().center(),
        btn.mapToGlobal(btn.rect().center()),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    filt.eventFilter(btn, evt)
    assert any("Clicked 'Apply Texture'" in s.summary for s in active_error_capture().recent_steps())

    # QMessageBox.critical captures into active_error_capture; benign warning reminder does not.
    _maybe_capture_and_present_error_messagebox(
        "critical",
        [None, "Load Failed", "Could not parse custom_helmet.pac"],
        {},
    )
    assert any("custom_helmet.pac" in inc.message for inc in active_error_capture().incidents())
    before_count = active_error_capture().error_count()
    _maybe_capture_and_present_error_messagebox(
        "warning",
        [None, "Notice", "Select an archive entry first."],
        {},
    )
    assert active_error_capture().error_count() == before_count

    # ArchiveFailurePanel captures failure and routes full report click to window.show_error_report_dialog
    routed: list[ErrorIncident] = []

    class _WinStub(QWidget):
        def show_error_report_dialog(self, incident: ErrorIncident | None = None) -> None:
            if incident is not None:
                routed.append(incident)

    win_stub = _WinStub()
    panel = ArchiveFailurePanel(win_stub)
    panel.show_failure(
        "Archive pack failed",
        ArchiveBackendError(
            "worker_failure",
            "Worker exited with code -1073741819.",
            "Exit code 0xC0000005",
            "0001/0.pamt",
        ),
        operation="open",
    )
    assert panel.full_report_button.isEnabled()
    panel.full_report_button.click()
    assert len(routed) == 1
    assert routed[0].title == "Archive pack failed"
    assert any("Archive pack failed" in inc.title for inc in active_error_capture().incidents())
    win_stub.close()

    # Compact status strip & drawer expose error report triggers within height bounds
    strip = CompactBottomStatusStrip(QLabel("Ready"), QProgressBar(), QLabel("Cache"))
    strip.set_error_count(3, "Shader compile failed")
    assert not strip.errors_button.isHidden()
    assert "3" in strip.errors_button.text()
    strip.resize(1200, 30)
    assert strip.height() == 30

    drawer = CompactActivityDrawer(ActivityHistory())
    drawer.set_error_count(3)
    assert "3" in drawer.error_report_button.text()

    # MainWindow integration with isolated profile/settings
    reset_active_error_capture()
    monkeypatch.setenv("CDMW_GUI_STARTUP_SMOKE", "1")
    settings = create_settings(settings_file_path=tmp_path / "cdmw-test.cfg")
    context = AppContext(
        settings=settings,
        services=ServiceContainer.create_default(settings=settings),
        event_bus=AppEventBus(),
    )
    win = MainWindow(app_context=context)
    win.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    win.show()
    app.processEvents()
    try:
        record_error_breadcrumb("navigation", "Opened Test Tab", tool_key="archive_browser")
        win.report_error(
            "Integration failure",
            "Sample integration error",
            tool_key="archive_browser",
            auto_popup=False,
        )
        assert not win.compact_workspace.status_strip.errors_button.isHidden()
        assert "1" in win.compact_workspace.drawer.error_report_button.text()

        win.set_busy(True, build_mode=True)
        assert win.view_error_report_action.isEnabled() is True
        win.set_busy(False)

        dlg = win.show_error_report_dialog()
        assert isinstance(dlg, ErrorReportDialog)
        assert dlg.current_incident().title == "Integration failure"
        dlg.close()
        app.processEvents()

        # Clearing incidents syncs compact badges back to 0 / hidden cleanly.
        win._clear_captured_errors()
        assert win.compact_workspace.status_strip.errors_button.isHidden() is True
    finally:
        win._finalize_close()
        win.deleteLater()
        app.processEvents()
        reset_active_error_capture()


def test_redaction_precision_fail_closed_and_error_classifier() -> None:
    user_home = str(Path.home())
    # Path with spaces must NOT swallow trailing error code/prose.
    sample = r"Failed reading D:\My Folder\Sub Dir\hero.pac [WinError 5]"
    redacted = redact_error_text(sample, user_profile=user_home)
    assert "<LOCAL_PATH> [WinError 5]" == " ".join(redacted.split()[-2:]) or redacted.endswith("<LOCAL_PATH> [WinError 5]")
    assert "My Folder" not in redacted
    assert "[WinError 5]" in redacted

    # Quoted path, UNC, POSIX, file://, Bearer, and token= redaction; keep cdmw/ source path.
    complex_raw = (
        f'File "C:\\Work\\CDMW Full\\cdmw\\ui\\test.py" failed; '
        f"uri=file:///C:/Users/alice/secret.txt; "
        f"share=\\\\server\\share\\file.bin; "
        f"posix=/home/bob/data.pac; "
        f"header=Bearer abcdef1234567890_xyz; "
        f"Authorization: token999; "
        f"{user_home}\\docs\\cfg.json"
    )
    out = redact_error_text(complex_raw, user_profile=user_home)
    assert "cdmw/ui/test.py" in out
    assert "alice" not in out
    assert "bob" not in out
    assert "abcdef1234567890_xyz" not in out
    assert "token999" not in out
    assert "file://" not in out
    assert user_home not in out

    # Fail-closed defaults when redact_fn=None.
    inc = ErrorIncident(
        incident_id="ERR-FAILCLOSED",
        fingerprint="fp-fc",
        timestamp=10.0,
        time_text="00:00:10",
        severity="error",
        kind="exception",
        title="Token leak test",
        message=f"Failed at {user_home}\\leak.pac with Bearer verysecrettoken12345",
        affected_file=f"{user_home}\\leak.pac",
        source_location="cdmw/test.py:1",
        steps=(
            BreadcrumbStep(
                timestamp=9.0,
                time_text="00:00:09",
                category="file",
                tool_key="textures",
                summary=f"Opened {user_home}\\leak.pac",
                target=f"{user_home}\\leak.pac",
            ),
        ),
    )
    copied = format_copyable_error_report(inc)
    prefill = problem_report_prefill(inc)
    as_dict = incident_to_dict(inc)
    for blob in (copied, prefill["actual"], prefill["input_item"], prefill["steps"], str(as_dict)):
        assert user_home not in blob
        assert "verysecrettoken12345" not in blob

    # Expanded archive error codes and classifier false-positive/negative bounds.
    assert extract_error_code("Worker stopped: worker_crashed") == "worker_crashed"
    assert extract_error_code("Timed out: indexer_timeout") == "indexer_timeout"
    assert extract_error_code("Stalled: request_stalled") == "request_stalled"
    assert is_error_like_message("Notice", "True 1H export is disabled after in-game crash testing.") is False
    assert is_error_like_message("Preview", "Unexpected result returned by helper.") is True
    assert is_error_like_message("Save", "API key not saved due to DPAPI lock.") is True


def test_capture_dedup_popup_promotion_reentrancy_and_concurrency() -> None:
    service = ErrorCaptureService()
    popups: list[tuple[str, bool]] = []
    clears: list[bool] = []

    def _buggy_or_reentrant_listener(incident: ErrorIncident, notify_popup: bool) -> None:
        popups.append((incident.incident_id, notify_popup))
        # Attempt reentrant capture + throw: neither may corrupt state or recurse infinitely.
        service.capture_error(kind="status", title="Reentrant", message="nested failure", auto_popup=True)
        if len(popups) == 1:
            raise RuntimeError("listener blew up")

    service.add_listener(_buggy_or_reentrant_listener)
    service.add_clear_listener(lambda: clears.append(True))

    # Plumbing logger records traceback without emitting duplicate standalone incident.
    try:
        raise ValueError("Disk sector unreadable")
    except ValueError as exc:
        import traceback

        service.record_logged_error(
            severity="error",
            component="cdmw.workers.utility_workers",
            message="Disk sector unreadable",
            source_file="cdmw/workers/utility_workers.py",
            source_line=70,
            function="run",
            traceback_text=traceback.format_exc(),
        )
    assert service.error_count() == 0

    # Generic warning followed by structured auto_popup error merges, upgrades metadata, and still pops ONCE.
    first, first_new = service.capture_error(
        kind="logged_error",
        title="Error",
        message="Disk sector unreadable",
        severity="warning",
        auto_popup=False,
    )
    assert first_new is True
    assert popups[-1][1] is False

    second, second_new = service.capture_error(
        kind="worker_error",
        title="Export mod failed",
        message="Worker failed: Disk sector unreadable",
        severity="error",
        tool_key="mesh_editor",
        tool_label="Mesh Editor",
        operation="Export Mod",
        affected_file="character/hero.pac",
        source_location="cdmw/ui/mesh_editor/tab.py:120 in _export",
        auto_popup=True,
    )
    assert second_new is False
    assert second.incident_id == first.incident_id
    assert second.occurrence_count == 2
    assert second.kind == "worker_error"
    assert second.title == "Export mod failed"
    assert second.tool_key == "mesh_editor"
    assert second.affected_file == "character/hero.pac"
    assert popups[-1] == (second.incident_id, True)

    # Repeating auto_popup for the SAME already-popped incident must NOT pop twice.
    third, third_new = service.capture_error(
        kind="worker_error",
        title="Export mod failed",
        message="Disk sector unreadable",
        auto_popup=True,
    )
    assert third_new is False
    assert popups[-1] == (third.incident_id, False)

    # Huge payload capping & concurrent stress across 8 worker threads.
    huge, _ = service.capture_error(
        kind="exception",
        title="Huge",
        message="X" * 50_000,
        detail="D" * 50_000,
    )
    assert len(huge.message) <= 16_000
    assert len(huge.detail) <= 32_000

    errors: list[BaseException] = []

    def _hammer(worker_idx: int) -> None:
        try:
            for step in range(25):
                service.record_step("action", f"w{worker_idx}-step-{step}", tool_key="textures")
                service.capture_error(
                    kind="worker_error",
                    title=f"Worker {worker_idx}",
                    message=f"Failure {worker_idx}-{step}",
                    auto_popup=False,
                )
                service.incidents()
                service.recent_steps()
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=_hammer, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors
    assert service.error_count() <= 100
    assert len(service.recent_steps()) <= 60

    service.clear_incidents()
    assert service.error_count() == 0
    assert clears == [True]


def test_dialog_modal_handoff_export_cancel_dedup_and_tool_context(monkeypatch, tmp_path: Path) -> None:
    app = _app()

    # 1. Modal ErrorReportDialog unwinds before opening Submit/Lookup callbacks & handles empty session.
    submitted_args: list[object] = []
    empty_dlg = ErrorReportDialog(
        (),
        submit_report_callback=submitted_args.append,
    )
    empty_dlg.setModal(True)
    empty_dlg.submit_problem_report()
    for _ in range(10):
        app.processEvents()
    assert submitted_args == [None]
    empty_dlg.close()

    inc = ErrorIncident(
        incident_id="ERR-MODAL",
        fingerprint="fp-mod",
        timestamp=100.0,
        time_text="10:00:00",
        severity="error",
        kind="worker_error",
        title="Huge error line",
        message="\n".join(f"line {i}: " + ("A" * 150) for i in range(25)),
        error_code="worker_crashed",
        tool_key="mesh_editor",
        tool_label="Mesh Editor",
        affected_file="armor.pac",
        crash_report_path=str(tmp_path / "missing_or_extra_crash.log"),
    )
    (tmp_path / "missing_or_extra_crash.log").write_text(f"Crash in {tmp_path}\\secret\\game", encoding="utf-8")

    # 2. Dialog clamps huge message preview, exports crash_reports/<file>, deduplicates names, and supports cancel.
    dlg = ErrorReportDialog(
        (inc,),
        selected_incident_id="ERR-MODAL",
        default_export_dir=tmp_path,
    )
    try:
        assert len(dlg.message_label.text().splitlines()) <= 11
        assert dlg.message_label.text().endswith("...")

        snap = ProblemSnapshot(captured_at=100.0, workspace_root=str(tmp_path / "secret"))
        long_zip = tmp_path / ("very_long_name_" * 6 + "report.zip")
        res = build_error_report_package(
            ErrorReportPackageRequest(
                target=long_zip,
                incident=inc,
                all_incidents=(inc,),
                steps=(),
                snapshot=snap,
                app_title="CDMW",
                app_version=APP_VERSION,
                theme="graphite",
                language="en",
            )
        )
        assert res.target.exists()
        with zipfile.ZipFile(long_zip) as zf:
            names = zf.namelist()
            assert len(names) == len(set(names))
            assert "crash_reports/missing_or_extra_crash.log" in names
            assert "secret" not in zf.read("crash_reports/missing_or_extra_crash.log").decode("utf-8")
    finally:
        dlg.close()
        app.processEvents()

    # 3. Export cancellation via UI button cleans up staging files and clears _active_error_packages.
    from cdmw.services import error_report_package as pkg_mod
    from cdmw.workers.error_report_workers import _active_error_packages

    cancel_gate = threading.Event()

    def _slow_collect(*args, stop_event=None, **kwargs):
        cancel_gate.wait(timeout=2.0)
        if stop_event is not None and stop_event.is_set():
            raise RunCancelled("stopped")
        return {}

    monkeypatch.setattr(pkg_mod, "collect_report_logs", _slow_collect)
    cancel_zip = tmp_path / "aborted_export.zip"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(cancel_zip), "ZIP archive (*.zip)"),
    )
    cancel_dlg = ErrorReportDialog((inc,), selected_incident_id="ERR-MODAL", default_export_dir=tmp_path)
    try:
        cancel_dlg.save_error_package()
        assert not cancel_dlg.cancel_export_button.isHidden()
        cancel_dlg.cancel_export_button.click()
        cancel_gate.set()
        for _ in range(100):
            app.processEvents()
            if not _active_error_packages and cancel_dlg.save_package_button.isEnabled():
                break
            time.sleep(0.02)
        assert not _active_error_packages
        assert not cancel_zip.exists()
        assert list(tmp_path.glob("*.cdmw-tmp")) == []
    finally:
        cancel_dlg.close()
        app.processEvents()

    # 4. _active_file_for_tool resolves across tool views cleanly without lazy construction or disk I/O.
    assert not list(tmp_path.glob("*.cdmw-tmp"))


def test_active_file_for_all_tools_and_activity_capture() -> None:
    app = _app()
    from cdmw.ui.shell.compact.workspace import append_compact_activity
    from cdmw.ui.shell.error_controller import _active_file_for_tool
    from cdmw.ui.shell.lazy_tool_tab import LazyToolTab

    def _w(**attrs: object) -> QWidget:
        w = QWidget()
        for k, v in attrs.items():
            setattr(w, k, v)
        return w

    unbuilt_lazy = LazyToolTab(lambda: (_ for _ in ()).throw(AssertionError("Must not construct lazy tab!")))
    docs_widget = _w(active=lambda: type("_Doc", (), {"standalone_mesh_label": "hero_body.glb"})())
    shell = type(
        "_Shell",
        (),
        {
            "_tool_widgets_by_key": {
                "mesh_editor": docs_widget,
                "game_tables": _w(loaded=type("_L", (), {"table": "iteminfo"})(), current_row=type("_R", (), {"key": "1001"})()),
                "format_explorer": _w(selected_row=lambda: type("_FR", (), {"extension": ".pac"})()),
                "translation_studio": _w(file_game_path="stringtable/en/main.xml"),
                "new_item_studio": _w(workflow=object(), controller=type("_C", (), {"model_entry": type("_E", (), {"path": "sword.pac"})(), "draft": None})()),
                "saved_work": _w(_selected_row=lambda: type("_SR", (), {"manifest_path": "drafts/my_mod/manifest.json"})()),
                "item_icons": _w(_current_target_path="ui/icon/sword.dds"),
                "model_library": _w(_selected_payload={"path": "library/dragon.glb"}),
                "text_search": _w(current_preview_result=type("_PR", (), {"path": "xml/quest.xml"})()),
                "placement_studio": unbuilt_lazy,
            },
            "texture_editor_tab": _w(
                document=type("_TD", (), {"project_path": "tex/cloak.cdmwtex", "source_binding": None, "title": "cloak"})()
            ),
        },
    )()
    try:
        assert _active_file_for_tool(shell, "mesh_editor") == "hero_body.glb"
        assert _active_file_for_tool(shell, "textures") == "tex/cloak.cdmwtex"
        assert _active_file_for_tool(shell, "game_tables") == "iteminfo:1001"
        assert _active_file_for_tool(shell, "format_explorer") == ".pac"
        assert _active_file_for_tool(shell, "translation_studio") == "stringtable/en/main.xml"
        assert _active_file_for_tool(shell, "new_item_studio") == "sword.pac"
        assert _active_file_for_tool(shell, "saved_work") == "drafts/my_mod/manifest.json"
        assert _active_file_for_tool(shell, "item_icons") == "ui/icon/sword.dds"
        assert _active_file_for_tool(shell, "model_library") == "library/dragon.glb"
        assert _active_file_for_tool(shell, "text_search") == "xml/quest.xml"
        assert _active_file_for_tool(shell, "placement_studio") == ""
    finally:
        unbuilt_lazy.close()
        for w in shell._tool_widgets_by_key.values():
            w.close()
        shell.texture_editor_tab.close()
        app.processEvents()

    # 5. append_compact_activity error capture works even without a runtime event recorder.
    reset_active_error_capture()
    no_recorder_owner = type("_Owner", (), {"shell": object()})()
    append_compact_activity(no_recorder_owner, "ERROR: Failed exporting loose DDS", tool_key="textures", severity="info")
    assert any("Failed exporting loose DDS" in item.message for item in active_error_capture().incidents())
    reset_active_error_capture()


def test_status_error_auto_popup_classification_and_suppression() -> None:
    from cdmw.ui.shell.log_controller import LogControllerMixin

    assert should_auto_popup_status_error("Mesh Editor part action failed: delete: ValueError") is True
    assert should_auto_popup_status_error("The draft could not be named: [WinError 32]") is True
    assert should_auto_popup_status_error("Shader check: MAT_SHADER_MISMATCH") is True
    assert should_auto_popup_status_error("Worker exited with 0xC0000005") is True
    assert should_auto_popup_status_error("Any status", has_exception=True) is True
    for benign in (
        "Wait for the current Mesh Editor action to finish, or cancel it first.",
        "Open a standalone Mesh Editor session before selecting parts.",
        "Another background task is still running. Wait for it to finish before starting this action.",
        "Mesh Editor action unavailable: no active target",
        "Mesh Editor object transform was invalid.",
    ):
        assert should_auto_popup_status_error(benign) is False

    reset_active_error_capture()
    popups: list[tuple[str, bool]] = []
    active_error_capture().add_listener(lambda inc, pop: popups.append((inc.message, pop)))

    class _Host(LogControllerMixin):
        def __init__(self) -> None:
            self.shell = self
            self.compact_workspace = None
            self.textures = type("_T", (), {"error_message_value": type("_L", (), {"setText": lambda *a: None, "setProperty": lambda *a: None, "style": lambda *a: type("_S", (), {"unpolish": lambda *x: None, "polish": lambda *x: None})()})()})()
        def _refresh_dashboard(self) -> None: pass
        def append_log(self, *a, **k) -> None: pass

    host = _Host()
    host.set_status_message("Mesh Editor part action failed: ValueError", error=True, tool_key="mesh_editor")
    assert popups[-1][1] is True
    host.set_status_message("Mesh Editor object transform was invalid.", error=True, tool_key="mesh_editor")
    assert popups[-1][1] is False
    host._suppress_next_status_error_popup = True
    host.set_status_message("Build failed during custom export", error=True, tool_key="mesh_editor")
    assert popups[-1][1] is False
    reset_active_error_capture()
