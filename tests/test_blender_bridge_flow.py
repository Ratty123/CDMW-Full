"""T1: the Mesh Editor tab glue for the Blender Bridge, with a stub tab.

Covers what the Rust tab's three hooks call: command preparation on the UI
thread, state pushes gated on the helper's capability, poll start and stop,
the replacement handoff, and shutdown telling Blender the link is closing.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QObject, Signal

from cdmw.services.blender_bridge.controller import BlenderBridgeController
from cdmw.services.mesh_rust_contract import RUST_HOST_BLENDER_BRIDGE_CAPABILITY
from cdmw.ui.mesh_editor import blender_bridge_flow as flow
from tests.blender_bridge_helpers import FakeBlender


class StubTab(QObject):
    status_message_requested = Signal(str, bool)

    def __init__(self, session, *, capable=True):
        super().__init__()
        self.standalone_rust_authoring_session = session
        self.standalone_rust_capabilities = (RUST_HOST_BLENDER_BRIDGE_CAPABILITY,) if capable else ()
        self.standalone_rust_closing = False
        self.sent = []

    def _rust_host_message(self, event, *, request_id, extra):
        return {"event": event, "request_id": request_id, **extra}

    def _send_rust_message(self, message):
        self.sent.append(message)
        return True


@pytest.fixture
def app():
    # A QApplication, not a bare QCoreApplication: a later test in the same run builds widgets on it.
    import os

    from PySide6.QtWidgets import QApplication

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _pump(app, until, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not until():
        app.processEvents()
        time.sleep(0.01)
    return until()


def test_preparation_adds_blender_and_workspace_and_hands_off_a_replacement(tmp_path, monkeypatch, app):
    import cdmw.ui.new_item.blender_setting as blender_setting
    from cdmw.ui.mesh_editor import replacement_flow

    monkeypatch.setattr(blender_setting, "blender_for_fbx", lambda: "C:/Blender/blender.exe")
    controller = BlenderBridgeController(tmp_path / "ws")
    tab = StubTab(SimpleNamespace(blender_bridge=controller))
    tab.blender_bridge_workspace = tmp_path / "ws"
    event = flow.prepare_blender_bridge_event(tab, tab.standalone_rust_authoring_session,
                                              {"command": "blender_bridge_edit", "arguments": {}})
    # No archives are loaded for a stub tab, so poses come out procedural.
    assert event["arguments"] == {"_blender": "C:/Blender/blender.exe", "_workspace": str(tmp_path / "ws"),
                                  "_archive_source": None}

    staged = SimpleNamespace(token="tok", route="replacement", seq=3,
                             assets=(SimpleNamespace(glb=tmp_path / "asset0.glb"),))
    controller.staged, controller.review = staged, {"parts": []}
    controller.link = SimpleNamespace(package={"parts": [{"has_cloth_binding": True}]})
    monkeypatch.setattr(replacement_flow, "source_path_override", None)
    event = flow.prepare_blender_bridge_event(tab, tab.standalone_rust_authoring_session,
                                              {"command": "replacement_choose",
                                               "arguments": {"scope": "entire", "blender_bridge_token": "tok"}})
    assert event["arguments"] == {"scope": "entire"}
    assert replacement_flow.source_path_override == str(tmp_path / "asset0.glb")
    assert controller.handoff_seq == 3 and controller.pending_cloth_drop
    with pytest.raises(Exception, match="out of date"):
        flow.prepare_blender_bridge_event(tab, tab.standalone_rust_authoring_session,
                                          {"command": "replacement_choose",
                                           "arguments": {"blender_bridge_token": "tok"}})


def test_state_is_pushed_after_every_bridge_command_only_to_a_capable_helper(tmp_path, app):
    controller = BlenderBridgeController(tmp_path / "ws")
    tab = StubTab(SimpleNamespace(blender_bridge=controller))
    controller.set_fast_apply(True)
    # No link exists yet: the toggle must still reach the panel.
    flow.after_command(tab, {"command": "blender_bridge_fast_apply"}, {})
    assert tab.sent[-1]["event"] == "blender_bridge" and tab.sent[-1]["state"]["fast_apply"] is True
    flow.after_command(tab, {"command": "select"}, {})
    assert len(tab.sent) == 1
    old_helper = StubTab(SimpleNamespace(blender_bridge=controller), capable=False)
    flow.after_command(old_helper, {"command": "blender_bridge_fast_apply"}, {})
    assert old_helper.sent == []


def test_polling_starts_with_a_link_delivers_state_and_shutdown_closes_the_link(tmp_path, app):
    from cdmw.services.blender_bridge.link import CdmwLink

    controller = BlenderBridgeController(tmp_path / "ws")
    controller.link = CdmwLink(tmp_path / "ws", "Body", alive=lambda pid: True)
    controller.link.begin_export()
    controller.link.mark_attach()
    session = SimpleNamespace(blender_bridge=controller, shadow_service=None, shadow_session_id="")
    tab = StubTab(session)
    flow.after_command(tab, {"command": "blender_bridge_edit"}, {})
    worker = flow._state(tab).worker
    assert worker is not None
    peer = FakeBlender(controller.link.root, controller.link.link_id)
    peer.hello()
    assert _pump(app, lambda: any(m.get("state", {}).get("link") == "connected" for m in tab.sent))
    thread = flow._state(tab).thread
    flow.shutdown(tab)
    assert worker.is_stopping()
    assert _pump(app, thread.isFinished)
    assert [m["type"] for m in peer.receive()][-1] == "link_closing"
    # A late result from the stopped worker is dropped.
    before = len(tab.sent)
    flow._deliver(tab, worker.generation, {"state": {"link": "connected"}, "events": []})
    assert len(tab.sent) == before
    # As the application's event loop would: let the reaper release the worker and run deferred deletes.
    from PySide6.QtCore import QEvent

    from cdmw.workers import thread_lifetime

    assert _pump(app, lambda: thread_lifetime._reaper is None or thread_lifetime._reaper.held_count() == 0)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_a_finished_replacement_apply_tells_blender(tmp_path, app):
    controller = BlenderBridgeController(tmp_path / "ws")
    results = []
    controller.handoff_seq = 9
    controller.link = SimpleNamespace(send_result=lambda outcome, **kw: results.append((outcome, kw["seq"])),
                                      package={})
    controller.state = lambda **kw: {"link": "connected"}
    controller.poll = lambda: []
    controller.close = lambda: None
    tab = StubTab(SimpleNamespace(blender_bridge=controller))
    flow.after_command(tab, {"command": "replacement_apply"}, {})
    assert results == [("applied", 9)] and controller.handoff_seq is None
    flow.after_command(tab, {"command": "replacement_apply"}, {})
    assert results == [("applied", 9)]
    thread = flow._state(tab).thread
    flow.shutdown(tab)
    assert thread is None or _pump(app, thread.isFinished)
