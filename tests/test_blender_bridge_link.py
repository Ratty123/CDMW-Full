"""T1: CDMW's side of the Blender Bridge against a fake Blender peer.

Real Mesh Editor authoring sessions (owned PAC fixtures), real link folders
and mailboxes; Blender itself is played by `FakeBlender` from the shared core.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from cdmw.blender_addon.cdmw_blender_bridge.core import protocol, registry
from cdmw.domain.mesh.blender_bridge import LinkStatus, advance, check_liveness, edit_in_blender_availability
from cdmw.services.blender_bridge import launcher
from cdmw.services.blender_bridge.controller import BlenderBridgeController, BlenderBridgeError
from cdmw.services.blender_bridge.link import CdmwLink
from tests.blender_bridge_helpers import FakeBlender


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def exact(tmp_path):
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    source, service, session = _open_exact_session(tmp_path / "session")
    yield source, service, session
    controller = getattr(session, "blender_bridge", None)
    if controller is not None:
        controller.close()
    if not session.closed:
        session.cancel()
    service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


def bridge(session, workspace, *, clock=None, alive=lambda pid: True):
    launches = []

    def launch(command):
        launches.append(list(command))
        return 4242

    controller = BlenderBridgeController(workspace, clock=clock or time.time, alive=alive, launch=launch)
    session.blender_bridge = controller
    return controller, launches


def run(session, name, arguments=None):
    from tests.test_mesh_rust_replacement import command

    return command(session, name, arguments or {})


def fake_blender_exe(tmp_path) -> str:
    path = tmp_path / "Blender" / "blender.exe"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return str(path)


# -- the pure state machine -----------------------------------------------------

def test_link_states_follow_the_plan():
    status = LinkStatus(since=0)
    for event, expected in (("export", "exporting"), ("launch", "launching"), ("launched", "waiting_hello"),
                            ("hello", "connected")):
        status = advance(status, event, now=1, pid=9)
        assert status.state == expected
    with pytest.raises(ValueError):
        advance(LinkStatus(), "hello", now=0)
    waiting = LinkStatus(state="waiting_hello", since=0)
    assert check_liveness(waiting, now=59, heartbeat_age=None, pid_alive=True).state == "waiting_hello"
    assert check_liveness(waiting, now=61, heartbeat_age=None, pid_alive=True).state == "blender_missing"
    connected = LinkStatus(state="connected", since=0, blender_pid=9)
    assert check_liveness(connected, now=100, heartbeat_age=30, pid_alive=True).state == "connected"
    assert check_liveness(connected, now=100, heartbeat_age=5, pid_alive=False).state == "connected"
    assert check_liveness(connected, now=100, heartbeat_age=11, pid_alive=False).state == "blender_closed"
    assert advance(connected, "fault", now=1, reason="SEQUENCE").state == "faulted"
    assert advance(LinkStatus(state="blender_closed"), "export", now=2).state == "exporting"


def test_edit_in_blender_is_refused_during_an_archive_refit_and_without_blender():
    base = {"blender_configured": True, "session_open": True}
    assert edit_in_blender_availability(base) == (True, "")
    assert edit_in_blender_availability({**base, "archive_refit": True}) == (
        False, "Finish this refit first, then edit the result in Blender.")
    assert not edit_in_blender_availability({**base, "blender_configured": False})[0]
    assert not edit_in_blender_availability({**base, "replacement_pending": True})[0]


# -- launch, attach and reconnect ------------------------------------------------

def test_edit_in_blender_publishes_a_package_and_launches_detached(tmp_path, exact):
    _source, _service, session = exact
    controller, launches = bridge(session, tmp_path / "ws")
    result = run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    state = result["result"]["blender_bridge"]
    assert state["link"] == "waiting_hello"
    link = controller.link
    command = launches[0]
    assert command[0].endswith("blender.exe") and "--factory-startup" not in command
    assert command[command.index("--python") + 1].endswith(str(Path("addon/cdmw_blender_bridge/launch.py")))
    assert command[-4:] == ["--cdmw-link", str(link.root), "--cdmw-link-id", link.link_id]
    assert (link.root / "addon" / "cdmw_blender_bridge" / "blender_manifest.toml").is_file()
    home = json.loads((link.root / "addon" / "cdmw_blender_bridge" / "cdmw_home.json").read_text())
    assert Path(home["bridge_root"]) == link.bridge_root
    rows = registry.read_registry(link.bridge_root)
    assert [row["link_id"] for row in rows] == [link.link_id]
    peer = FakeBlender(link.root, link.link_id)
    peer.hello()
    controller.poll()
    assert controller.link.status.state == "connected"
    got = peer.receive()
    assert [m["type"] for m in got] == ["package_ready"]
    part = peer.package["parts"][0]
    # This owned fixture opens without a skeleton, so its editable GLB carries no skin.
    assert not part["skinned"] and part["max_influences"] == 6 and not part["has_cloth_binding"]
    assert len(part["source_normals"]) == part["vertex_count"] == 4
    # The companion stays private: Blender's folder never holds a .meta.json.
    assert not list(link.root.rglob("*.meta.json"))
    assert list(link.private_root.rglob("asset.glb.meta.json"))


def test_a_connected_blender_gets_the_update_in_place_without_a_relaunch(tmp_path, exact):
    _source, _service, session = exact
    controller, launches = bridge(session, tmp_path / "ws")
    run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    peer = FakeBlender(controller.link.root, controller.link.link_id)
    peer.hello()
    controller.poll()
    peer.receive()
    result = run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    assert result["result"]["launched"] is False and len(launches) == 1
    peer.receive()
    assert peer.generation == 2


def test_hello_timeout_closed_blender_and_relaunch(tmp_path, exact):
    _source, _service, session = exact
    clock = Clock()
    alive = {"value": True}
    controller, launches = bridge(session, tmp_path / "ws", clock=clock, alive=lambda pid: alive["value"])
    run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    clock.now += 61
    assert [e["kind"] for e in controller.poll()] == ["blender_missing"]
    run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    assert len(launches) == 2
    peer = FakeBlender(controller.link.root, controller.link.link_id)
    peer.hello(now=clock.now)
    controller.poll()
    assert controller.link.status.state == "connected"
    alive["value"] = False
    clock.now += 11
    assert "blender_closed" in [e["kind"] for e in controller.poll()]


def test_missing_glTF_options_fault_the_link(tmp_path, exact):
    _source, _service, session = exact
    controller, _ = bridge(session, tmp_path / "ws")
    run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    FakeBlender(controller.link.root, controller.link.link_id).hello(missing=["export.export_rest_position_armature"])
    events = controller.poll()
    assert events[0]["kind"] == "faulted" and "export_rest_position_armature" in events[0]["text"]
    assert controller.link.status.state == "faulted"


def test_forged_messages_fault_the_link(tmp_path):
    link = CdmwLink(tmp_path / "ws", "Body", alive=lambda pid: True)
    link.begin_export()
    link.mark_attach()
    (link.root / protocol.TO_CDMW / "00000001-return_ready.json").write_text(json.dumps({
        "protocol": 1, "link_id": link.link_id, "direction": "to_cdmw", "seq": 1, "type": "return_ready",
        "body": {"route": "edit", "files": [{"path": "../../outside.glb", "size": 1, "sha256": "0" * 64}]}}))
    events = link.poll()
    assert events[0]["kind"] == "faulted" and events[0]["code"] == "PATH"
    assert link.status.state == "faulted"


def test_closing_the_link_tells_blender_and_leaves_its_process_alone(tmp_path, exact):
    _source, _service, session = exact
    controller, _ = bridge(session, tmp_path / "ws")
    run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    link = controller.link
    peer = FakeBlender(link.root, link.link_id)
    peer.hello()
    controller.poll()
    controller.close()
    assert [m["type"] for m in peer.receive()][-1] == "link_closing"
    assert registry.read_registry(link.bridge_root) == []


# -- launch environment and install -------------------------------------------------

def test_the_child_environment_drops_cdmw_python_and_qt():
    env = launcher.child_environment({"PATH": "C:/Windows", "PYTHONPATH": "x", "PYTHONHOME": "y", "QT_PLUGIN_PATH": "z",
                                      "_MEIPASS2": "w", "CDMW_PROFILE_DIR": "p", "APPDATA": "keep", "TEMP": "t"})
    assert env == {"PATH": "C:/Windows", "APPDATA": "keep", "TEMP": "t"}


def test_the_staged_addon_has_no_bytecode_and_replaces_itself(tmp_path):
    staged = launcher.stage_addon(tmp_path / "addon", bridge_root=tmp_path / "bridge")
    names = {p.relative_to(staged).as_posix() for p in staged.rglob("*") if p.is_file()}
    assert {"__init__.py", "launch.py", "blender_manifest.toml", "core/protocol.py", "cdmw_home.json"} <= names
    assert not any("__pycache__" in name for name in names)
    assert launcher.stage_addon(tmp_path / "addon") == staged


# -- async: the poll worker ------------------------------------------------------------

def test_the_poll_worker_delivers_stops_promptly_and_drops_stale_generations(tmp_path, qtbot=None):
    import os

    from PySide6.QtCore import QThread
    from PySide6.QtWidgets import QApplication

    from cdmw.workers.blender_bridge_workers import BlenderBridgePollWorker
    from cdmw.workers.thread_lifetime import release_worker_after_thread

    # A QApplication, not a bare QCoreApplication: a later test in the same run builds widgets on it.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    link = CdmwLink(tmp_path / "ws", "Body", alive=lambda pid: True)
    link.begin_export()
    link.mark_attach()

    class Controller:
        def __init__(self):
            self.polls = 0

        def poll(self):
            self.polls += 1
            return link.poll()

        def state(self, mesh_revision=None):
            return {"link": link.status.state}

    controller = Controller()
    worker = BlenderBridgePollWorker(controller, 7, interval=0.02)
    thread = QThread()
    worker.moveToThread(thread)
    seen, finished = [], []
    worker.changed.connect(lambda generation, payload: seen.append((generation, payload["state"]["link"])))
    worker.finished.connect(lambda: finished.append(True))
    worker.finished.connect(thread.quit)
    thread.started.connect(worker.run)
    release_worker_after_thread(thread, worker)
    thread.start()
    FakeBlender(link.root, link.link_id).hello()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not any(state == "connected" for _g, state in seen):
        app.processEvents()
        time.sleep(0.01)
    assert (7, "connected") in seen
    started = time.monotonic()
    worker.stop()
    while not finished and time.monotonic() - started < 2:
        app.processEvents()
        time.sleep(0.005)
    assert finished and time.monotonic() - started < 1.0
    # `thread.quit` is queued to this (GUI) thread, as in the application's event loop.
    while not thread.isFinished() and time.monotonic() - started < 3:
        app.processEvents()
        time.sleep(0.005)
    assert thread.wait(2000)
    app.processEvents()
    polls = controller.polls
    time.sleep(0.1)
    assert controller.polls == polls
