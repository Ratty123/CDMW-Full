"""Headless startup and tab-switch regressions for the shared Rust UI host."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QProcess, Signal
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.services.error_capture_service import active_error_capture
from cdmw.ui.new_item.rust_ui_tab import RustNewItemStudioTab


class _Workflow(QWidget):
    status_message_requested = Signal(str, bool)

    def __init__(self):
        super().__init__()
        self.controller = SimpleNamespace(log_message=Mock())
        self.log = Mock()

    def iter_shutdown_workers(self):
        return ()

    def request_shutdown(self):
        pass


@pytest.fixture
def presentation(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(RustNewItemStudioTab, "_start_prepare", lambda self: None)
    tab = RustNewItemStudioTab(workflow=_Workflow())
    tab._rust_mode = True
    generation = 0

    def snapshot():
        nonlocal generation
        generation += 1
        return {"type": "state", "generation": generation}

    tab._bridge = SimpleNamespace(session="startup", snapshot=snapshot,
        document=SimpleNamespace(portals={}), close=lambda: None)
    process = Mock(spec=QProcess)
    process.state.return_value = QProcess.Running
    process.processId.return_value = 77
    process.bytesToWrite.return_value = 0
    tab._process = process
    monkeypatch.setattr(tab._host, "attach_child_window", Mock(return_value=(True, "")))
    monkeypatch.setattr(tab._host, "request_first_frame", Mock())
    errors = []
    tab.status_message_requested.connect(lambda message, error: errors.append(message) if error else None)
    try:
        yield app, tab, process, errors
    finally:
        tab.request_shutdown()
        tab._process_finished()
        tab.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)


def _message(tab, kind, **fields):
    tab._handle_message({"session": "startup", "type": kind, **fields})


@pytest.mark.parametrize("stage", ["before_ready", "before_ack", "before_frame"])
def test_switching_tabs_during_startup_reuses_the_process_and_waits_for_a_frame(presentation, stage):
    app, tab, process, errors = presentation
    tab.show()
    tab._startup_deadline.start(30000)
    if stage != "before_ready":
        _message(tab, "ready", child_hwnd=123, embedded_parent_hwnd=456)
    if stage == "before_frame":
        _message(tab, "state_received", generation=tab._sent_generation)

    tab.hide()
    app.processEvents()
    assert not tab._startup_deadline.isActive()
    if stage == "before_ready":
        _message(tab, "ready", child_hwnd=123, embedded_parent_hwnd=456)
    elif stage == "before_ack":
        _message(tab, "state_received", generation=tab._sent_generation)
    assert not tab._startup_deadline.isActive()
    assert not tab._timer.isActive()

    tab.show()
    assert tab._startup_deadline.isActive()
    assert tab._process is process
    assert tab._ready and not tab._stopping and not tab._first_frame_ready
    assert tab._host._pages.isVisible()
    _message(tab, "state_received", generation=tab._sent_generation)
    _message(tab, "layout", generation=tab._sent_generation, pixels_per_point=1, portals=[])
    assert tab._first_frame_ready and not tab._startup_deadline.isActive()
    assert not tab._host._pages.isVisible()
    assert errors == []


def test_preparation_finishing_on_a_hidden_tab_arms_the_deadline_only_on_show(presentation, monkeypatch, tmp_path):
    _app, tab, process, errors = presentation
    class ProcessFactory:
        SeparateChannels, Running, NotRunning = QProcess.SeparateChannels, QProcess.Running, QProcess.NotRunning

        def __new__(cls, _parent):
            return process

    monkeypatch.setattr("cdmw.ui.new_item.rust_ui_tab.QProcess", ProcessFactory)
    monkeypatch.setattr(tab._host, "prepare_launch", lambda: 456)
    tab._process = None
    launch = SimpleNamespace(executable="fixture.exe", manifest=tmp_path / "session.json", cleanup=Mock())
    tab._launch_ready(launch)
    assert not tab._startup_deadline.isActive()
    tab.show()
    assert not tab._ready
    assert tab._startup_deadline.isActive()
    assert tab._process is process and errors == []


def test_hidden_time_does_not_count_towards_the_state_ack_deadline(presentation):
    _app, tab, _process, errors = presentation
    tab._ready = True
    tab._sent_generation = 1
    delivery = Mock()
    delivery.isValid.return_value = True
    delivery.elapsed.return_value = 30000
    delivery.start.side_effect = lambda: setattr(delivery.elapsed, "return_value", 0)
    tab._state_delivery = delivery
    tab._publish_state()
    assert errors == [] and not tab._stopping
    tab.show()
    delivery.start.assert_called_once()
    assert tab._startup_deadline.isActive()
    _message(tab, "state_received", generation=1)
    _message(tab, "layout", generation=1, pixels_per_point=1, portals=[])
    assert tab._first_frame_ready and errors == []


def test_visible_state_ack_timeout_still_stops_an_unresponsive_process(presentation):
    _app, tab, _process, errors = presentation
    tab.show()
    tab._ready = True
    tab._sent_generation = 1
    tab._state_delivery = Mock()
    tab._state_delivery.isValid.return_value = True
    tab._state_delivery.elapsed.return_value = 10001
    tab._publish_state()
    assert tab._stopping and len(errors) == 1
    assert "stopped acknowledging updates" in errors[0]


def test_stalled_rendered_frame_stops_an_unresponsive_renderer_and_hiding_resets_deadline(presentation):
    _app, tab, _process, errors = presentation
    tab.show()
    tab._ready = True
    tab._first_frame_ready = True
    tab._publish_state()
    assert tab._sent_generation == 1
    assert tab._frame_delivery.isValid()
    _message(tab, "state_received", generation=1)
    assert not errors

    # Hiding invalidates the real frame timer and showing restarts it cleanly without failing.
    tab.hide()
    assert not tab._frame_delivery.isValid()
    tab.show()
    assert tab._frame_delivery.isValid() and not tab._stopping and errors == []

    # Sending another state while still waiting for layout does not reset _frame_delivery.
    tab._frame_delivery = Mock()
    tab._frame_delivery.isValid.return_value = True
    tab._frame_delivery.elapsed.return_value = 4000
    tab.workflow.setProperty("tick", 2)
    tab._state_fingerprint = b""
    tab._publish_state()
    assert tab._sent_generation == 2
    tab._frame_delivery.start.assert_not_called()

    # Exceeding 10s without a layout triggers Retry recovery.
    tab._frame_delivery.elapsed.return_value = 10001
    tab._publish_state()
    assert tab._stopping and len(errors) == 1
    assert "stopped acknowledging updates" in errors[0]


def test_resize_schedules_layout_resync_and_layout_message_cancels_it(presentation):
    _app, tab, process, errors = presentation
    tab.show()
    tab._ready = True
    tab._first_frame_ready = True
    tab._publish_state()
    _message(tab, "state_received", generation=tab._sent_generation)
    initial_writes = process.write.call_count

    tab.resize(1200, 800)
    assert tab._resize_sync_timer.isActive()
    _message(tab, "layout", generation=tab._sent_generation, pixels_per_point=1, portals=[])
    assert not tab._resize_sync_timer.isActive()

    tab._sync_after_resize()
    assert process.write.call_count == initial_writes + 1
    assert errors == []


def test_explicit_hidden_prewarm_still_sends_state_and_idles_after_acknowledgement(presentation):
    _app, tab, process, errors = presentation
    tab._prewarming = True
    tab._startup_deadline.start(30000)
    _message(tab, "ready", child_hwnd=123, embedded_parent_hwnd=456)
    assert process.write.call_count == 1
    assert tab._startup_deadline.isActive()
    _message(tab, "state_received", generation=tab._sent_generation)
    assert not tab._startup_deadline.isActive() and not tab._timer.isActive()
    assert not tab._prewarming and not tab._first_frame_ready
    tab.show()
    assert tab._startup_deadline.isActive() and tab._process is process
    _message(tab, "state_received", generation=tab._sent_generation)
    _message(tab, "layout", generation=tab._sent_generation, pixels_per_point=1, portals=[])
    assert tab._first_frame_ready and errors == []


def test_a_graphics_device_reset_reopens_the_interface_instead_of_stopping(presentation, monkeypatch):
    # An AMD driver install removed the device under the interface on 2026-11-01; wgpu panicked.
    _app, tab, _process, _errors = presentation
    shown, retries = [], []
    monkeypatch.setattr(tab._host, "show_error", shown.append)
    monkeypatch.setattr("cdmw.ui.new_item.rust_ui_tab.QTimer.singleShot",
                        lambda _ms, _receiver, slot: retries.append(slot))
    reset = ("QueryVideoMemoryInfo failed: The GPU device instance has been suspended. "
             "Use GetDeviceRemovedReason to determine the appropriate action. (0x887A0005)\n"
             "thread 'main' panicked: Failed to create staging buffer for index data.")
    for attempt in range(3):
        tab._stderr = reset
        tab._process_finished()
        assert not shown and len(retries) == attempt + 1
    tab._stderr = reset
    tab._process_finished()  # A fourth reset within a minute leaves the choice to the user.
    assert len(shown) == 1 and "Use Retry" in shown[0]
    tab._stderr = "thread 'main' panicked at an unrelated assertion"
    tab._process_finished()
    assert len(shown) == 2 and len(retries) == 3


def test_finder_thumbnails_pause_while_the_page_is_in_front(monkeypatch):
    # Body & Face Finder's background thumbnails share the archive worker and the
    # preview process with this page's preview; they wait while the page is shown.
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(RustNewItemStudioTab, "_start_prepare", lambda self: None)
    calls = []
    warmup = SimpleNamespace(pause=lambda client, cancel_active=False: calls.append(("pause", client, cancel_active)),
                             resume=lambda client: calls.append(("resume", client)))
    window = SimpleNamespace(archive=SimpleNamespace(archive_character_finder_warmup_controller=warmup))
    tab = RustNewItemStudioTab(window=window, workflow=_Workflow())
    try:
        tab.show()
        app.processEvents()
        assert calls == [("pause", tab, True)]
        tab.hide()
        app.processEvents()
        assert calls == [("pause", tab, True), ("resume", tab)]
    finally:
        tab.request_shutdown()


@pytest.fixture
def isolated_error_capture():
    capture = active_error_capture()
    capture.clear_incidents()
    try:
        yield capture
    finally:
        capture.clear_incidents()


def test_snapshot_type_error_keeps_workflow_and_offers_retry(presentation, isolated_error_capture):
    _app, tab, process, _errors = presentation
    workflow = tab.workflow
    tab._ready = tab._prewarming = True
    tab._bridge.snapshot = Mock(side_effect=TypeError("'str' object is not an iterator"))
    tab._host.set_error_actions = Mock()
    tab._publish_state()
    assert tab.workflow is workflow and not tab._closed
    assert tab._stopping and not tab._ready
    assert "not an iterator" in tab._last_failure
    assert tab._host.set_error_actions.call_args.kwargs["can_retry"]
    assert process.write.call_count == 1
    assert b"shutdown" in process.write.call_args.args[0]


def test_shared_engine_stall_falls_back_to_standalone_and_escalates_on_second_failure(
    presentation, monkeypatch, isolated_error_capture
):
    from cdmw.services.engine_capture import engine_capture_router
    from cdmw.ui.preview.engine_viewport import EnginePageChannel, engine_page_factory

    _app, tab, process, _errors = presentation
    opened = []
    tab._window = SimpleNamespace(show_error_report_dialog=lambda incident: opened.append(incident))
    popups = []

    def listener(incident, notify_popup):
        popups.append((incident.message, notify_popup))

    isolated_error_capture.add_listener(listener)
    try:
        process.refusal = lambda: None
        standalone_proc = Mock(spec=QProcess)
        resident_stub = SimpleNamespace(page_blocker=lambda: False)
        monkeypatch.setattr(engine_capture_router(), "resident_controller", lambda: resident_stub)
        tab._process_factory = engine_page_factory(
            tab._engine_page_refusals,
            fallback=lambda _owner: standalone_proc,
        )
        assert isinstance(tab._process_factory(tab), EnginePageChannel)

        tab.show()
        tab._ready = True
        tab._first_frame_ready = True
        tab._sent_generation = 2
        tab._rendered_generation = 1
        tab._frame_delivery = Mock()
        tab._frame_delivery.isValid.return_value = True
        tab._frame_delivery.elapsed.return_value = 10001
        tab._publish_state()

        assert tab._engine_page_refusals.get(id(tab)) is True
        assert popups == [("The Rust interface stopped acknowledging updates. Use Retry to reopen the same workspace.", False)]
        assert not tab._host._retry_button.isHidden()
        assert not tab._host._report_error_button.isHidden()
        assert "stopped acknowledging updates" in tab._host.failure_shown()

        tab._host._report_error_button.click()
        assert len(opened) == 1 and opened[0] is tab._last_error_incident

        # Simulate Retry launching via the real factory after stall; shared engine is refused -> standalone fallback.
        selected = tab._process_factory(tab)
        assert selected is standalone_proc
        tab._process = standalone_proc
        tab._stopping = False
        tab._ready = True
        tab._state_delivery = Mock()
        tab._state_delivery.isValid.return_value = True
        tab._state_delivery.elapsed.return_value = 10001
        tab._sent_generation = 3
        tab._received_generation = 2
        tab._publish_state()

        assert len(popups) == 2 and popups[1][1] is True
    finally:
        isolated_error_capture.remove_listener(listener)


def test_hard_failures_escalate_immediately_when_visible_and_recovery_resets_counter(
    presentation, isolated_error_capture
):
    _app, tab, process, _errors = presentation
    popups = []

    def listener(incident, notify_popup):
        popups.append((incident.message, notify_popup))

    isolated_error_capture.add_listener(listener)
    try:
        # Hidden prewarm failure should capture quietly without popping up a dialog.
        tab._prewarming = True
        process.errorString.return_value = "missing exe"
        tab._process_error(QProcess.FailedToStart)
        assert len(popups) == 1 and popups[0][1] is False

        # Healthy render settles and _mark_recovered resets the consecutive failure counter.
        tab._stopping = False
        tab._prewarming = False
        tab._ready = True
        tab._first_frame_ready = False
        tab._sent_generation = 1
        tab.show()
        _message(tab, "layout", generation=1, pixels_per_point=1, portals=[])
        assert tab._retry_recovery_timer.isActive()
        tab._mark_recovered()
        assert tab._consecutive_failures == 0

        # Next visible hard failure escalates immediately with auto_popup=True.
        tab._fail("Presentation stream corrupted.", hard=True)
        assert len(popups) == 2 and popups[1][1] is True
    finally:
        isolated_error_capture.remove_listener(listener)


def test_unexpected_standalone_process_crash_escalates_and_host_actions_toggle(
    presentation, isolated_error_capture
):
    _app, tab, _process, _errors = presentation
    popups = []

    def listener(incident, notify_popup):
        popups.append((incident.message, notify_popup))

    isolated_error_capture.add_listener(listener)
    try:
        tab._window = SimpleNamespace(show_error_report_dialog=lambda _incident: None)
        tab.show()
        tab._stderr = "fatal Rust panic inside renderer"
        tab._process_finished(1)
        assert len(popups) == 1 and popups[0][1] is True
        assert not tab._host._report_error_button.isHidden()

        # Host set_error_actions can show Report Error alone and keep failure_shown active.
        tab._host.set_error_actions(can_retry=False, can_report=True)
        assert tab._host._retry_button.isHidden()
        assert not tab._host._report_error_button.isHidden()
        assert "The Rust interface stopped." in tab._host.failure_shown()
        tab._host.show_loading("Reloading…")
        assert tab._host._report_error_button.isHidden()
        assert tab._host.failure_shown() == ""
    finally:
        isolated_error_capture.remove_listener(listener)
