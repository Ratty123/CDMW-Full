"""Regression tests for native helper progress heartbeats, inactivity stalls, and inline UI recovery."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from cdmw.core import common as core_common
from cdmw.core import filesystem as core_filesystem
from cdmw.core.helper_progress import (
    HelperProgressEvent,
    SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS,
    bind_helper_progress_callback,
    emit_helper_progress,
    format_helper_progress_message,
    format_helper_stall_message,
    parse_helper_progress_line,
)
from cdmw.modding import mesh_native_client, mesh_native_core, mesh_native_dispatch
from cdmw.rendering import native_preview_core
from cdmw.services.diagnostics_service import RuntimeDiagnosticLogHandler, RuntimeEventRecorder
from cdmw.services.error_capture_service import active_error_capture, reset_active_error_capture


def _qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_describe_storage_location_classifies_external_network_non_ntfs_and_synced(monkeypatch, tmp_path):
    core_filesystem._inspect_windows_drive.cache_clear()
    unc_info = core_filesystem.describe_storage_location(r"\\server\share\CrimsonDesert\game.paz")
    assert unc_info.drive_kind == "network"
    assert unc_info.is_slow_or_external is True
    assert unc_info.reason_label == "network storage"

    cloud_dir = tmp_path / "OneDrive" / "Mods"
    cloud_dir.mkdir(parents=True)
    monkeypatch.setattr(core_filesystem, "_inspect_windows_drive", lambda _root: ("fixed", "NTFS"))
    cloud_info = core_filesystem.describe_storage_location(cloud_dir)
    assert cloud_info.is_synced is True
    assert cloud_info.is_slow_or_external is True
    assert cloud_info.reason_label == "synced cloud folder"

    calls: list[str] = []

    def fake_inspect(root: str) -> tuple[str, str]:
        calls.append(root)
        return ("removable", "exFAT") if root.upper().startswith("E:") else ("fixed", "FAT32")

    monkeypatch.setattr(core_filesystem, "_inspect_windows_drive", fake_inspect)
    usb_info = core_filesystem.describe_storage_location(Path(r"E:\Games\CrimsonDesert"))
    assert usb_info.drive_kind == "removable"
    assert usb_info.reason_label == "external/removable storage"

    fat_info = core_filesystem.describe_storage_location(Path(r"D:\PlainFolder"))
    assert fat_info.reason_label == "non-NTFS storage (FAT32)"

    local_info = core_filesystem.StorageLocationInfo("C:\\", "fixed", "NTFS", False, False, "")
    assert local_info.reason_label == ""


def test_helper_progress_and_stall_message_formatting():
    event = parse_helper_progress_line(
        '{"event":"progress","stage":"decoding_textures","done":3,"total":10}',
        helper="cdmw-preview-core.exe",
    )
    assert event is not None
    assert event.stage == "decoding_textures"
    assert event.done == 3
    assert event.total == 10

    fast_msg = format_helper_progress_message(event, elapsed_seconds=1.2)
    assert fast_msg == "Decoding model textures… (3/10)"

    storage = core_filesystem.StorageLocationInfo(
        root="E:\\",
        drive_kind="removable",
        filesystem="exFAT",
        is_synced=False,
        is_slow_or_external=True,
        reason_label="external/removable storage",
    )
    slow_msg = format_helper_progress_message(
        event,
        storage_info=storage,
        elapsed_seconds=SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS + 2.0,
    )
    assert "Decoding model textures… (3/10)" in slow_msg
    assert "4s" in slow_msg or "5s" in slow_msg
    assert "external/removable storage" in slow_msg

    stall_inactivity = format_helper_stall_message(
        stage="indexing_archives",
        stall_kind="inactivity",
        elapsed_seconds=45.0,
        storage_info=storage,
    )
    assert "No progress after 45s (Indexing archive tables…)" in stall_inactivity
    assert "external/removable storage" in stall_inactivity
    assert "cold archive scan" in stall_inactivity

    stall_cap = format_helper_stall_message(
        stage="writing_package",
        stall_kind="max_total",
        elapsed_seconds=600.0,
    )
    assert "Operation exceeded its time limit after 600s (Writing preview package…)" in stall_cap


def test_recoverable_stall_logs_warning_without_creating_error_incident(tmp_path):
    recorder = RuntimeEventRecorder(tmp_path / "events.jsonl", session_id="test")
    capture = reset_active_error_capture()
    handler = RuntimeDiagnosticLogHandler(recorder)
    common_logger = logging.getLogger("cdmw.core.common")
    old_level = common_logger.level
    common_logger.setLevel(logging.WARNING)
    common_logger.addHandler(handler)
    try:
        exc = core_common.ProcessTimeoutExpired(
            ["cdmw-preview-core.exe"],
            45.0,
            stalled_stage="decoding_textures",
            elapsed_seconds=45.0,
            stall_kind="inactivity",
            recoverable_stall=True,
        )
        assert exc.recoverable_stall is True
        assert exc.stalled_stage == "decoding_textures"
        assert exc.stall_kind == "inactivity"
        assert active_error_capture() is capture
        assert capture.error_count() == 0
    finally:
        common_logger.removeHandler(handler)
        common_logger.setLevel(old_level)
        reset_active_error_capture()

    tail = recorder.tail(limit=10)
    assert any(item.get("event") == "logging_warning" for item in tail)
    assert not any(item.get("event") == "logging_error" for item in tail)


def test_run_process_with_cancellation_streaming_heartbeat_inactivity_and_max_total():
    # Subprocess emits 4 progress lines spaced by 0.25s (~1.0s total) while
    # inactivity timeout is 0.55s -> must SUCCEED because each line resets inactivity.
    alive_script = (
        "import json, sys, time\n"
        "for i in range(1, 5):\n"
        "    print(json.dumps({'event': 'progress', 'stage': 'decoding_textures', 'done': i, 'total': 4}), flush=True)\n"
        "    time.sleep(0.22)\n"
        "print(json.dumps({'status': 'ok'}), flush=True)\n"
    )
    seen_lines: list[str] = []
    returncode, _stdout, _stderr = core_common.run_process_with_cancellation(
        [sys.executable, "-u", "-c", alive_script],
        inactivity_timeout_seconds=0.55,
        max_total_timeout_seconds=5.0,
        recoverable_stall=True,
        on_stdout_line=seen_lines.append,
    )
    assert returncode == 0
    assert any('"status": "ok"' in line or '"status":"ok"' in line for line in seen_lines)
    assert sum(1 for line in seen_lines if '"progress"' in line) == 4

    # Subprocess emits one progress line then goes silent -> raises inactivity stall.
    silent_script = (
        "import json, sys, time\n"
        "print(json.dumps({'event': 'progress', 'stage': 'parsing_model', 'done': 1, 'total': 3}), flush=True)\n"
        "time.sleep(5.0)\n"
    )
    with pytest.raises(core_common.ProcessTimeoutExpired) as exc_info:
        core_common.run_process_with_cancellation(
            [sys.executable, "-u", "-c", silent_script],
            inactivity_timeout_seconds=0.35,
            max_total_timeout_seconds=5.0,
            recoverable_stall=True,
        )
    assert exc_info.value.recoverable_stall is True
    assert exc_info.value.stall_kind == "inactivity"

    # Subprocess keeps talking forever past max_total_timeout_seconds -> raises max_total stall.
    endless_script = (
        "import json, sys, time\n"
        "i = 0\n"
        "while True:\n"
        "    i += 1\n"
        "    print(json.dumps({'event': 'progress', 'stage': 'indexing_archives', 'done': i, 'total': 0}), flush=True)\n"
        "    time.sleep(0.1)\n"
    )
    with pytest.raises(core_common.ProcessTimeoutExpired) as cap_info:
        core_common.run_process_with_cancellation(
            [sys.executable, "-u", "-c", endless_script],
            inactivity_timeout_seconds=1.5,
            max_total_timeout_seconds=0.6,
            recoverable_stall=True,
        )
    assert cap_info.value.recoverable_stall is True
    assert cap_info.value.stall_kind == "max_total"


def test_service_clients_consume_progress_without_touching_late_replies(tmp_path):
    # Preview Core service client
    preview_script = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line: continue\n"
        "    req = json.loads(line)\n"
        "    if req.get('command') == 'quit': break\n"
        "    print(json.dumps({'event': 'progress', 'stage': 'reading_model', 'done': 1, 'total': 2}), flush=True)\n"
        "    print(json.dumps({'event': 'progress', 'stage': 'writing_package', 'done': 2, 'total': 2}), flush=True)\n"
        "    Path(req['report_path']).write_text(json.dumps({'status': 'ok', 'elapsed_ms': 12.0}), encoding='utf-8')\n"
        "    print(json.dumps({'status': 'ok', 'elapsed_ms': 12.0}), flush=True)\n"
    )
    job_path = tmp_path / "job.json"
    job_path.write_text("{}", encoding="utf-8")
    report_path = tmp_path / "report.json"
    pclient = native_preview_core.NativePreviewCoreServiceClient(Path(sys.executable))
    pproc = subprocess.Popen(
        [sys.executable, "-u", "-c", preview_script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    pclient._process = pproc
    seen_preview_events: list[HelperProgressEvent] = []
    try:
        pclient.preview_job(
            job_path,
            report_path,
            timeout_seconds=2.0,
            inactivity_timeout_seconds=2.0,
            max_total_timeout_seconds=5.0,
            on_progress=seen_preview_events.append,
        )
        assert json.loads(report_path.read_text(encoding="utf-8"))["status"] == "ok"
        assert [e.stage for e in seen_preview_events] == ["reading_model", "writing_package"]
    finally:
        pclient.shutdown()

    # Mesh Core service client with _late_replies = 1 (progress lines must NOT consume late reply!)
    mesh_script = (
        "import json, sys\n"
        "print(json.dumps({'event': 'progress', 'stage': 'starting', 'done': 0, 'total': 0}), flush=True)\n"
        "print(json.dumps({'status': 'stale_late'}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line: continue\n"
        "    req = json.loads(line)\n"
        "    if req.get('command') == 'quit': break\n"
        "    if req.get('command') == 'late':\n"
        "        print(json.dumps({'event': 'progress', 'stage': 'exporting_session', 'done': 1, 'total': 2}), flush=True)\n"
        "        print(json.dumps({'status': 'ok', 'result': {'done': True}}), flush=True)\n"
    )
    mclient = mesh_native_client.NativeMeshCoreServiceClient(Path(sys.executable))
    mproc = subprocess.Popen(
        [sys.executable, "-u", "-c", mesh_script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    mclient._process = mproc
    mclient._stdout_stream = mproc.stdout
    mclient._late_replies = 1
    seen_mesh_events: list[HelperProgressEvent] = []
    try:
        reply = mclient.run_inline_job(
            "late",
            {"emit_progress": True},
            timeout_seconds=2.0,
            inactivity_timeout_seconds=2.0,
            max_total_timeout_seconds=5.0,
            on_progress=seen_mesh_events.append,
        )
        assert reply["status"] == "ok"
        assert mclient._late_replies == 0
        assert [e.stage for e in seen_mesh_events] == ["exporting_session"]
    finally:
        mclient.shutdown()


def test_real_mesh_core_service_emits_progress_only_when_opted_in():
    binary = mesh_native_core.find_native_mesh_core_binary()
    if binary is None or not binary.is_file():
        pytest.skip("cdmw-mesh-core.exe is not present")

    from cdmw.modding import mesh_native_session_api
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh

    mesh = ParsedMesh(
        path="character/test.pac",
        format="pac",
        submeshes=[SubMesh(name="part0", vertices=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)], faces=[(0, 1, 2)])],
    )
    sid = "progress-optin-real-test"
    seen_open: list[HelperProgressEvent] = []
    seen_quiet_export: list[HelperProgressEvent] = []
    seen_opted_export: list[HelperProgressEvent] = []
    try:
        with bind_helper_progress_callback(seen_open.append):
            opened = mesh_native_core.open_native_mesh_editor_session(
                mesh,
                sid,
                timeout_seconds=5.0,
            )
            assert opened is not None and opened.get("status") == "ok"
            assert seen_open and all(e.stage == "opening_session" for e in seen_open)

        # Without emit_progress=True, export_native_mesh_editor_session_snapshot receives single terminal line.
        with bind_helper_progress_callback(seen_quiet_export.append):
            rep_quiet = mesh_native_session_api.export_native_mesh_editor_session_snapshot(
                sid,
                submeshes=[{"index": 0}],
                timeout_seconds=5.0,
                emit_progress=False,
            )
            assert rep_quiet is not None and rep_quiet.get("status") == "ok"
            assert seen_quiet_export == []

        # With emit_progress=True, cdmw-mesh-core.exe emits exporting_session progress.
        with bind_helper_progress_callback(seen_opted_export.append):
            rep_prog = mesh_native_session_api.export_native_mesh_editor_session_snapshot(
                sid,
                submeshes=[{"index": 0}],
                timeout_seconds=5.0,
                emit_progress=True,
            )
            assert rep_prog is not None and rep_prog.get("status") == "ok"
            assert [e.stage for e in seen_opted_export] == ["exporting_session"]
    finally:
        mesh_native_core.close_native_mesh_editor_session(sid)
        mesh_native_core.shutdown_native_mesh_core_service()


def test_browse_archives_slow_progress_stall_cancel_and_retry_ui(monkeypatch):
    _qapp()
    from cdmw.ui.archive_browser.preview_loading import ArchivePreviewLoadingMixin

    class _FakeBrowsePreview(ArchivePreviewLoadingMixin):
        def __init__(self):
            self.archive_preview_request_id = 5
            self.archive_preview_loading_started_at = 0.0
            self.archive_preview_loading_request_id = 0
            self.archive_preview_loading_stall_reported = False
            self.archive_preview_loading_entry_name = ""
            self.archive_preview_loading_loose = False
            self.archive_preview_loading_entry = None
            self.archive_preview_last_progress_at = 0.0
            self.archive_preview_last_progress_event = None
            self.archive_preview_storage_info = None
            self.archive_preview_quick_result_active = False
            self.archive_preview_loading_reuses_surface = False
            self.archive_preview_requested_loose = False
            self.archive_preview_worker = SimpleNamespace(stopped=False, stop=lambda: setattr(self.archive_preview_worker, "stopped", True))
            self.archive_preview_thread = None
            self.pending_archive_preview_request = None
            self.scheduled_archive_preview_request = None
            self.archive_preview_cache = {"stale": object()}
            self.archive_preview_debounce_timer = QTimer()
            self.archive_preview_loading_timer = QTimer()
            self.archive_preview_health_label = QLabel("")
            self.archive_preview_cancel_button = QPushButton("Cancel")
            self.archive_preview_retry_button = QPushButton("Retry")
            self.archive_preview_meta_label = QLabel("")
            self.archive_preview_info_edit = SimpleNamespace(setPlainText=lambda _t: None)
            self.archive_preview_stack = SimpleNamespace(currentWidget=lambda: None)
            self.retried_entries: list[object] = []
            self.status_messages: list[tuple[str, bool]] = []
            self.shell = SimpleNamespace(
                _shutting_down=False,
                set_status_message=lambda msg, error=False: self.status_messages.append((msg, bool(error))),
                _record_runtime_event=lambda *a, **kw: None,
            )

        def _set_archive_preview_health_message(self, text: str, *, visible: bool = False, working: bool = False, attention: bool = False):
            self.archive_preview_health_label.setText(text)
            self.archive_preview_health_label.setVisible(visible)
            self.archive_preview_health_label.setProperty("attention", attention)

        def _set_archive_preview_base_detail_text(self, *_a, **_kw):
            pass

        def _clear_archive_preview(self, *_a, **_kw):
            pass

        def _set_archive_texture_upgrade_status(self, *_a, **_kw):
            pass

        def _current_archive_entry(self):
            return self.archive_preview_loading_entry

        def _render_archive_preview(self, entry, *, force=False):
            self.retried_entries.append((entry, force))

    entry = SimpleNamespace(basename="dragon.pac", path="character/dragon.pac", package_path=r"E:\External\game.paz")
    monkeypatch.setattr(
        "cdmw.ui.archive_browser.preview_loading.describe_storage_location",
        lambda _p: core_filesystem.StorageLocationInfo("E:\\", "removable", "exFAT", False, True, "external/removable storage"),
    )
    host = _FakeBrowsePreview()
    host._start_archive_preview_loading_indicator(entry)
    assert host.archive_preview_cancel_button.isVisible() is False
    assert host.archive_preview_retry_button.isVisible() is False

    # Stale request_id must be ignored.
    host._handle_archive_preview_progress(999, HelperProgressEvent(stage="decoding_textures", done=2, total=5))
    assert host.archive_preview_last_progress_event is None

    # Active progress + elapsed >= 2.5s shows slow banner with detected storage reason & Cancel.
    host.archive_preview_loading_started_at = time.perf_counter() - (SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS + 1.5)
    host._handle_archive_preview_progress(5, HelperProgressEvent(stage="decoding_textures", done=2, total=5))
    assert "Decoding model textures… (2/5)" in host.archive_preview_health_label.text()
    assert "external/removable storage" in host.archive_preview_health_label.text()
    assert host.archive_preview_cancel_button.isHidden() is False
    assert host.archive_preview_retry_button.isHidden() is True

    # Cancel stops worker and reveals Retry.
    host._cancel_archive_preview_request()
    assert host.archive_preview_worker.stopped is True
    assert host.archive_preview_loading_timer.isActive() is False
    assert host.archive_preview_cancel_button.isHidden() is True
    assert host.archive_preview_retry_button.isHidden() is False
    assert host.archive_preview_health_label.text() == "Preview cancelled."

    # Retry clears cache & forces reload.
    host._retry_archive_preview_request()
    assert host.archive_preview_retry_button.isHidden() is True
    assert host.archive_preview_cache == {}
    assert host.retried_entries == [(entry, True)]


def test_mesh_editor_protocol_slow_notice_cancel_and_stall_retry():
    _qapp()
    from cdmw.ui.mesh_editor.tab_rust_process import MeshEditorRustProcessMixin

    class _FakeMeshTab(MeshEditorRustProcessMixin):
        def __init__(self):
            self.standalone_rust_protocol_request_id = 11
            self.standalone_rust_protocol_worker = SimpleNamespace(stopped=False, stop=lambda: setattr(self.standalone_rust_protocol_worker, "stopped", True))
            self.standalone_rust_protocol_thread = object()
            self.standalone_rust_active_event = {"event": "command_request", "command": "replacement_apply", "request_id": 7}
            self.standalone_rust_protocol_status = None
            self.standalone_rust_closing = False
            self.standalone_rust_protocol_queue = []
            self.standalone_rust_protocol_started_at = time.perf_counter() - (SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS + 2.0)
            self.standalone_rust_protocol_last_progress = None
            self.standalone_rust_protocol_storage_info = core_filesystem.StorageLocationInfo(
                "E:\\", "removable", "NTFS", False, True, "external/removable storage"
            )
            self.standalone_rust_authoring_session = SimpleNamespace(
                closed=False,
                shadow_session_id="s1",
                shadow_service=SimpleNamespace(session_view=lambda _sid: SimpleNamespace(revision=3)),
            )
            self.standalone_rust_last_retryable_event = (dict(self.standalone_rust_active_event), 3)
            self.standalone_rust_protocol_progress_timer = QTimer()
            self.standalone_rust_protocol_progress_timer.start(250)
            self.standalone_status_label = QLabel("")
            self.standalone_cancel_operation_button = QPushButton("Cancel")
            self.standalone_cancel_operation_button.setVisible(False)
            self.standalone_retry_operation_button = QPushButton("Retry")
            self.standalone_retry_operation_button.setVisible(False)
            self.sent_errors: list[tuple[dict, str, dict]] = []
            self.started_next = 0

        def _set_rust_status(self, msg: str, *, error: bool = False, show_host_error: bool = True):
            self.standalone_status_label.setText(msg)

        def _send_rust_error_response(self, request, message, *, recovery=None):
            self.sent_errors.append((dict(request), str(message), dict(recovery or {})))

        def _start_next_rust_protocol_worker(self):
            self.started_next += 1

    tab = _FakeMeshTab()
    # Progress heartbeat upgrades inline status past 2.5s and reveals Cancel.
    tab._handle_rust_protocol_progress(11, HelperProgressEvent(stage="snapshotting_parts", done=2, total=8))
    assert "Snapshotting mesh parts… (2/8)" in tab.standalone_status_label.text()
    assert "external/removable storage" in tab.standalone_status_label.text()
    assert tab.standalone_cancel_operation_button.isHidden() is False

    # Recoverable stall stops timer, shows inline stall warning + Retry.
    tab._handle_rust_protocol_worker_error(
        11,
        7,
        "command_request",
        "External helper timed out",
        {
            "recoverable_stall": True,
            "stalled_stage": "snapshotting_parts",
            "stall_kind": "inactivity",
            "elapsed_seconds": 45.0,
        },
    )
    assert tab.standalone_rust_protocol_progress_timer.isActive() is False
    assert tab.standalone_cancel_operation_button.isHidden() is True
    assert tab.standalone_retry_operation_button.isHidden() is False
    status_text, is_error = tab.standalone_rust_protocol_status
    assert is_error is True
    assert "No progress after 45s (Snapshotting mesh parts…)" in status_text
    assert tab.sent_errors and "No progress after 45s (Snapshotting mesh parts…)" in tab.sent_errors[0][1]

    # Clicking Retry when session revision is unchanged re-enqueues the event.
    tab.standalone_rust_protocol_worker = None
    tab.standalone_rust_protocol_thread = None
    tab._retry_last_rust_protocol_operation()
    assert len(tab.standalone_rust_protocol_queue) == 1
    assert tab.standalone_rust_protocol_queue[0]["command"] == "replacement_apply"
    assert tab.started_next == 1


def test_character_finder_slow_notice_cancel_and_retry_ui():
    _qapp()
    from cdmw.ui.character_finder.dialog import CharacterFinderDialog

    class _FakeFinder(CharacterFinderDialog):
        def __init__(self):
            # Bypass heavy QDialog setup; bind only preview status controls.
            self._closing = False
            self._invalid = False
            self._shown_key = ""
            self._pending_package = None
            self._details = None
            self._open_when_ready = None
            self._window = SimpleNamespace(archive=None)
            self._rows = {"npc_1": SimpleNamespace(label="Blackstar Dragon", package_path=r"\\nas\games\cd.paz", path="npc/dragon.pac")}
            self._card_states = {"npc_1": "preparing_textures"}
            self._requests = {}
            self._preview = SimpleNamespace(
                paused=False,
                resumed=False,
                pause_scheduling=lambda *, cancel_active=False: setattr(self._preview, "paused", cancel_active),
                resume_scheduling=lambda: setattr(self._preview, "resumed", True),
            )
            self._preview_status = QLabel("Preparing preview…")
            self._preview_busy = QLabel("busy")
            self._preview_busy.show()
            self._preview_cancel_button = QPushButton("Cancel")
            self._preview_cancel_button.setVisible(False)
            self._preview_retry_button = QPushButton("Retry")
            self._preview_retry_button.setVisible(False)
            self._preview_slow_timer = QTimer()
            self._preview_started_at = time.perf_counter() - (SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS + 2.0)
            self._preview_last_stage = "indexing_archives"
            self._preview_last_completed = 0
            self._preview_last_total = 0
            self._preview_storage_info = core_filesystem.StorageLocationInfo(
                "\\\\nas\\games\\", "network", "", False, True, "network storage"
            )
            self.buttons_refreshed = 0
            self.reselected = 0

        def _selected_key(self):
            return "npc_1"

        def _cancel(self, _kind):
            pass

        def _buttons(self):
            self.buttons_refreshed += 1

        def _card_caption(self, *_a, **_kw):
            pass

        def _update_loading(self):
            pass

        def _selection_changed(self, *_a):
            self.reselected += 1
            self._preview.resume_scheduling()

    dlg = _FakeFinder()
    dlg._update_preview_slow_notice()
    assert "Indexing archive tables…" in dlg._preview_status.text()
    assert "network storage" in dlg._preview_status.text()
    assert dlg._preview_cancel_button.isHidden() is False

    dlg._cancel_selected_preview()
    assert dlg._preview.paused is True
    assert dlg._preview_busy.isHidden() is True
    assert dlg._preview_cancel_button.isHidden() is True
    assert dlg._preview_retry_button.isHidden() is False
    assert dlg._preview_status.text() == "Preview cancelled."

    dlg._preview_failed("npc_1", "No progress after 45s (Decoding model textures…).")
    assert dlg._preview_retry_button.isHidden() is False
    assert "No progress after 45s" in dlg._preview_status.text()

    dlg._retry_selected_preview()
    assert dlg._preview.resumed is True
    assert dlg.reselected == 1


def test_mesh_core_read_reply_and_startup_watchdog_never_log_error_on_recoverable_stall(monkeypatch, tmp_path, caplog):
    fake_bin = tmp_path / "cdmw-mesh-core.exe"
    fake_bin.write_bytes(b"MZ")
    client = mesh_native_client.NativeMeshCoreServiceClient(fake_bin)
    client._process = SimpleNamespace(poll=lambda: None, stdin=SimpleNamespace(write=lambda _s: None, flush=lambda: None))
    client._give_up_on_job_locked = lambda _sid="": client._late_replies  # no-op pipe close

    assert mesh_native_client.NATIVE_MESH_CORE_STARTUP_TIMEOUT_SECONDS >= 90.0
    assert native_preview_core.NATIVE_PREVIEW_CORE_STARTUP_TIMEOUT_SECONDS >= 90.0

    def fake_read(_timeout, *, stop_event=None, keep_alive=False, raise_timeout_error=False):
        assert raise_timeout_error is True
        raise TimeoutError("timed out")

    client._read_stdout_line_locked = fake_read

    reset_active_error_capture()
    recorder = RuntimeEventRecorder(tmp_path / "events.jsonl", session_id="test-stall")
    handler = RuntimeDiagnosticLogHandler(recorder)
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    caplog.set_level(logging.WARNING)
    try:
        with pytest.raises(core_common.ProcessTimeoutExpired) as exc_info:
            client._read_reply_locked(
                60.0,
                stop_event=None,
                inactivity_timeout_seconds=0.5,
                max_total_timeout_seconds=5.0,
            )
        assert exc_info.value.recoverable_stall is True
        assert exc_info.value.stall_kind == "inactivity"

        # Startup timeout with recoverable_stall=True must also emit warning only.
        client._process = None

        class _FakePopen:
            def __init__(self, *_a, **_kw):
                self.stdin = SimpleNamespace(write=lambda _s: None, flush=lambda: None)
                self.stdout = None
                self.stderr = None

            def poll(self):
                return None

            def kill(self):
                pass

            def wait(self, timeout=None):
                return 0

        monkeypatch.setattr(mesh_native_client.subprocess, "Popen", _FakePopen)
        if hasattr(mesh_native_client, "_windows_stdout_pipe"):
            r_fd, w_fd = mesh_native_client.os.pipe()
            monkeypatch.setattr(mesh_native_client, "_windows_stdout_pipe", lambda: (r_fd, w_fd))
        try:
            with pytest.raises(core_common.ProcessTimeoutExpired) as startup_exc:
                client._start_locked(recoverable_stall=True)
            assert startup_exc.value.recoverable_stall is True
            assert startup_exc.value.stalled_stage == "starting"
        finally:
            client._kill_locked()
    finally:
        root_logger.removeHandler(handler)

    error_records = [rec for rec in caplog.records if rec.levelno >= logging.ERROR]
    assert not error_records
    assert "External helper timed out" not in caplog.text


def test_run_native_mesh_core_job_forwards_watchdog_and_logs_warning_only(monkeypatch, tmp_path, caplog):
    fake_bin = tmp_path / "cdmw-mesh-core.exe"
    fake_bin.write_bytes(b"MZ")
    seen_kwargs: dict[str, object] = {}

    class _FakeService:
        def run_job(self, _command, _job_path, _report_path, **kwargs):
            seen_kwargs.update(kwargs)
            raise core_common.ProcessTimeoutExpired(
                [str(fake_bin), "--service"],
                45.0,
                stalled_stage="restoring_parts",
                elapsed_seconds=45.0,
                stall_kind="inactivity",
                recoverable_stall=True,
            )

    monkeypatch.setattr(mesh_native_dispatch, "_native_mesh_core_service_enabled", lambda **_kw: True)
    monkeypatch.setattr(mesh_native_dispatch, "_get_native_mesh_core_service", lambda _b: _FakeService())
    caplog.set_level(logging.WARNING)

    result = mesh_native_dispatch._run_native_mesh_core_job(
        fake_bin,
        "snapshot-submeshes-json",
        {"version": 1},
        timeout_seconds=60.0,
        inactivity_timeout_seconds=45.0,
        max_total_timeout_seconds=600.0,
    )
    assert result is None
    assert seen_kwargs["inactivity_timeout_seconds"] == 45.0
    assert seen_kwargs["max_total_timeout_seconds"] == 600.0
    stall = mesh_native_dispatch.last_native_mesh_core_job_stall()
    assert stall["recoverable_stall"] is True
    assert stall["stalled_stage"] == "restoring_parts"
    assert not [rec for rec in caplog.records if rec.levelno >= logging.ERROR]


def test_snapshot_create_and_restore_forward_watchdog_to_mesh_session(monkeypatch, tmp_path):
    from cdmw.modding import mesh_native_snapshot_create, mesh_native_snapshot_restore
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh

    fake_bin = tmp_path / "cdmw-mesh-core.exe"
    fake_bin.write_bytes(b"MZ")
    mesh = ParsedMesh(path="character/test.pac", format="pac", submeshes=[SubMesh(name="Body", vertices=[(0.0, 0.0, 0.0)], faces=[(0, 0, 0)])])

    seen_ensure: list[dict[str, object]] = []
    monkeypatch.setattr(mesh_native_snapshot_create, "find_native_mesh_core_binary", lambda: fake_bin)
    monkeypatch.setattr(
        mesh_native_snapshot_create,
        "_ensure_native_mesh_session_submesh",
        lambda _bin, _mesh, _idx, **kwargs: (seen_ensure.append(dict(kwargs)) or "sess-0"),
    )
    monkeypatch.setattr(
        mesh_native_snapshot_create,
        "_run_native_mesh_core_service_job",
        lambda *_a, **_kw: None,
    )
    assert mesh_native_snapshot_create.snapshot_native_mesh_submeshes(mesh) is None
    assert seen_ensure and seen_ensure[0].get("inactivity_timeout_seconds") == 45.0
    assert seen_ensure[0].get("max_total_timeout_seconds") == 600.0
    assert seen_ensure[0].get("emit_progress") is True

    v_path = tmp_path / "v.bin"
    f_path = tmp_path / "f.bin"
    v_path.write_bytes(b"\x00" * 24)
    f_path.write_bytes(b"\x00" * 12)
    seen_restore_jobs: list[tuple[str, dict[str, object], dict[str, object]]] = []
    monkeypatch.setattr(mesh_native_snapshot_restore, "find_native_mesh_core_binary", lambda: fake_bin)
    monkeypatch.setattr(mesh_native_snapshot_restore, "_restore_native_submesh_snapshot_handle_sessions", lambda *_a, **_kw: False)
    monkeypatch.setattr(mesh_native_snapshot_restore, "_submesh_from_native_snapshot_item", lambda _item: SubMesh(name="Body", vertices=[(0.0, 0.0, 0.0)], faces=[(0, 0, 0)]))
    monkeypatch.setattr(
        mesh_native_snapshot_restore,
        "_mesh_session_item_from_native_snapshot",
        lambda _item: {"index": 0},
    )
    monkeypatch.setattr(
        mesh_native_snapshot_restore,
        "_run_native_mesh_core_service_job",
        lambda _bin, cmd, payload, **kwargs: (seen_restore_jobs.append((cmd, dict(payload), dict(kwargs))) or {"status": "ok"}),
    )
    assert mesh_native_snapshot_restore.restore_native_mesh_submesh_snapshot(
        mesh,
        {
            "kind": "native_submesh_snapshot",
            "mesh": {},
            "submeshes": [
                {
                    "index": 0,
                    "session_id": "sess-0",
                    "vertex_count": 1,
                    "face_count": 1,
                    "vertices_binary": {"path": str(v_path)},
                    "faces_binary": {"path": str(f_path)},
                }
            ],
        },
        timeout_seconds=None,
    )
    assert seen_restore_jobs
    cmd, payload, job_kwargs = seen_restore_jobs[0]
    assert cmd == "mesh-session-json"
    assert payload.get("emit_progress") is True
    assert job_kwargs.get("inactivity_timeout_seconds") == 45.0
    assert job_kwargs.get("max_total_timeout_seconds") == 600.0


def test_remaining_mesh_and_preview_callers_enable_inactivity_watchdog(monkeypatch, tmp_path):
    from cdmw.services import mesh_preview_material_source
    from cdmw.rendering import native_preview_core
    from cdmw.ui.mesh_editor.tab_rust_process import MeshEditorRustProcessMixin, _RUST_READY_TIMEOUT_MS

    assert _RUST_READY_TIMEOUT_MS >= 60_000

    preview_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        native_preview_core,
        "run_native_preview_core_preview_job",
        lambda _entry, **kwargs: (preview_calls.append(dict(kwargs)) or SimpleNamespace(succeeded=False, package_path="")),
    )
    entry = SimpleNamespace(path="character/robe.pac", pamt_path=tmp_path / "0009" / "0.pamt")
    context = SimpleNamespace(selected_entry=entry, entries=(entry,), remote=True, archive_index_path="", archive_package_root="")
    mesh_preview_material_source.run_preview_core_job_for_context(entry, context, tmp_path / "cache", threading.Event())
    assert preview_calls
    assert preview_calls[0]["inactivity_timeout_seconds"] == 45.0
    assert preview_calls[0]["max_total_timeout_seconds"] == 600.0

    # _rust_storage_context falls back to slow session/temp drive if imported mesh is on C:.
    class _Tab(MeshEditorRustProcessMixin):
        def __init__(self, session_root):
            self.standalone_rust_session_root = session_root

    monkeypatch.setattr(
        "cdmw.ui.mesh_editor.tab_rust_process.describe_storage_location",
        lambda path: (
            core_filesystem.StorageLocationInfo("E:\\", "removable", "NTFS", False, True, "external/removable storage")
            if str(path or "").startswith("E:")
            else core_filesystem.StorageLocationInfo("C:\\", "fixed", "NTFS", False, False, "")
        ),
    )
    tab = _Tab("E:\\CDMW\\workspace\\rust_sessions\\s1")
    info = tab._rust_storage_context({"arguments": {"source_path": "C:\\Users\\user\\Desktop\\model.glb"}})
    assert info.is_slow_or_external is True
    assert info.reason_label == "external/removable storage"

    # export_native_mesh_editor_session_to_mesh forwards inactivity watchdog to summary + restore.
    from cdmw.modding import mesh_native_session_api
    from cdmw.modding.mesh_parser import ParsedMesh, SubMesh

    snap_calls: list[dict[str, object]] = []
    restore_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        mesh_native_session_api,
        "export_native_mesh_editor_session_snapshot",
        lambda *_a, **kw: (snap_calls.append(dict(kw)) or {"submeshes": [{"index": 0, "vertex_count": 1, "face_count": 1}]}),
    )
    monkeypatch.setattr(
        mesh_native_session_api,
        "_native_submesh_snapshot_item",
        lambda *_a, **_kw: {"index": 0, "vertex_count": 1, "face_count": 1},
    )
    monkeypatch.setattr(
        mesh_native_session_api,
        "restore_native_mesh_submesh_snapshot",
        lambda *_a, **kw: (restore_calls.append(dict(kw)) or True),
    )
    monkeypatch.setattr(mesh_native_session_api, "_mesh_snapshot_metadata", lambda _m: {})
    assert mesh_native_session_api.export_native_mesh_editor_session_to_mesh(
        ParsedMesh(path="character/t.pac", format="pac", submeshes=[SubMesh(name="Body")]),
        "sess-1",
        timeout_seconds=20.0,
    )
    assert snap_calls and snap_calls[0]["inactivity_timeout_seconds"] == 45.0
    assert snap_calls[0]["emit_progress"] is True
    assert restore_calls and restore_calls[0]["inactivity_timeout_seconds"] == 45.0

    # capture_export_snapshot (mesh_service_rebuild.py) enables inactivity watchdog on snapshot queries.
    from cdmw.services import mesh_service_rebuild

    rebuild_calls: list[tuple[str, dict[str, object]]] = []
    fake_session = SimpleNamespace(
        session_id="sess-1",
        closed=False,
        export_lock=threading.RLock(),
        revision=2,
        native_editor_mesh_dirty=True,
        native_editor_reported_revision=None,
        working_mesh=ParsedMesh(path="character/t.pac", format="pac", submeshes=[SubMesh(name="Body")]),
        output_policy="exact_game_asset",
        geometry_layers=[],
        skeleton=None,
        base_mesh=ParsedMesh(path="character/t.pac", format="pac", submeshes=[SubMesh(name="Body")]),
        base_mesh_is_original_parse=False,
        original_data=b"pac",
        mesh_format="pac",
        geometry_layer_revision=0,
        active_geometry_layer_id="",
        replacement_state=None,
        hair_state=None,
        archive_refit_context=None,
        displayed_appearance=None,
        object_transform=SimpleNamespace(location=(0.0, 0.0, 0.0), rotation_degrees=(0.0, 0.0, 0.0), scale=(1.0, 1.0, 1.0), pivot=(0.0, 0.0, 0.0)),
        morph_session_revision=0,
        mesh_asset_source_hash="a" * 64,
        mesh_asset_source_size=3,
        mesh_asset_parse_confidence="exact",
        mesh_asset_inferred_bone_count=0,
        no_op_roundtrip_report=None,
        sidecar_warnings=(),
        material_generation=0,
        material_authority_fingerprint="",
        material_authority_revision=0,
        base_mesh_snapshot_revision=2,
        edit_operations=(),
        requires_edit_operations=False,
    )

    class _FakeRebuildMixin(mesh_service_rebuild.MeshRebuildServiceMixin):
        def __init__(self):
            self._morph_sessions = {}

        def _session(self, _sid):
            return fake_session

        def _capture_texture_resources(self, *_a):
            return ()

        def resident_material_parameter_groups(self, _sid):
            return ()

    def fake_service_call(name, *args, **kw):
        rebuild_calls.append((name, dict(kw)))
        if name == "export_native_mesh_editor_session_snapshot":
            return {"edit_revision": 2}
        if name == "_clone_mesh_for_service_native_snapshot":
            return ParsedMesh(path="character/t.pac", format="pac", submeshes=[SubMesh(name="Body")])
        if name == "export_native_mesh_editor_session_to_mesh":
            return True
        if name == "_visible_geometry_layer_indices":
            return (0,)
        return None

    monkeypatch.setattr(mesh_service_rebuild, "_service_call", fake_service_call)
    _FakeRebuildMixin().capture_export_snapshot("sess-1", include_textures=False)
    snapshot_queries = [kw for name, kw in rebuild_calls if name == "export_native_mesh_editor_session_snapshot"]
    assert len(snapshot_queries) == 2
    assert all(q.get("inactivity_timeout_seconds") == 45.0 and q.get("emit_progress") is True for q in snapshot_queries)

    # save_mesh_layer_project / load_mesh_layer_project pass watchdog args cleanly.
    from cdmw.services import mesh_layer_project_service

    save_snaps: list[dict[str, object]] = []
    monkeypatch.setattr(
        mesh_layer_project_service,
        "export_native_mesh_editor_session_snapshot",
        lambda _sid, _reqs=None, **kw: (
            save_snaps.append(dict(kw))
            or {"submeshes": [{"index": 0, "vertex_count": 1, "face_count": 1, "name": "Body", "material": "m", "texture": "t"}]}
        ),
    )
    monkeypatch.setattr(mesh_layer_project_service, "_native_submesh_snapshot_item", lambda *_a, **_kw: {"index": 0})
    monkeypatch.setattr(mesh_layer_project_service, "save_archive_refit_materials", lambda *_a, **_kw: None)
    mesh_layer_project_service.save_mesh_layer_project(
        session_id="sess-1",
        mesh=ParsedMesh(path="character/t.pac", format="pac", submeshes=[SubMesh(name="Body", vertices=[(0.0, 0.0, 0.0)], faces=[(0, 0, 0)])]),
        project_path=tmp_path / "draft" / "project.json",
        source_asset_sha256="a" * 64,
        layers=[],
        active_layer_id="",
        copy_counter=0,
        mesh_revision=1,
        layer_revision=0,
        object_transform={"location": [0, 0, 0], "rotation_degrees": [0, 0, 0], "scale": [1, 1, 1], "pivot": [0, 0, 0]},
    )
    assert len(save_snaps) == 2
    assert all(q.get("inactivity_timeout_seconds") == 45.0 and q.get("emit_progress") is True for q in save_snaps)

    load_restores: list[dict[str, object]] = []
    project_json = tmp_path / "draft" / "project.json"
    fake_loaded = {
        "format": mesh_layer_project_service.MESH_LAYER_GENERATION_FORMAT,
        "snapshot": {"kind": "native_submesh_snapshot", "mesh": {}, "submeshes": []},
        "edit_operations": [],
        "requires_edit_operations": False,
    }
    monkeypatch.setattr(mesh_layer_project_service, "_load_generation", lambda *_a, **_kw: fake_loaded)
    monkeypatch.setattr(mesh_layer_project_service, "load_archive_refit_materials", lambda *_a, **_kw: None)
    monkeypatch.setattr(mesh_layer_project_service, "load_archive_refit_context", lambda *_a, **_kw: None)
    monkeypatch.setattr("cdmw.services.mesh_replacement_draft.load_replacement_state", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        mesh_layer_project_service,
        "restore_native_mesh_submesh_snapshot",
        lambda *_a, **kw: (load_restores.append(dict(kw)) or True),
    )
    mesh_layer_project_service.load_mesh_layer_project(
        project_path=project_json,
        expected_source_asset_sha256="a" * 64,
        mesh=ParsedMesh(path="character/t.pac", format="pac", submeshes=[SubMesh(name="Body")]),
    )
    assert load_restores and load_restores[0]["timeout_seconds"] is None


