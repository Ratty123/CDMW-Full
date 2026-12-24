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
    # A Blender that greets late or again is always welcome; only a closed link stays closed.
    for state in ("none", "exporting", "blender_missing", "blender_closed", "faulted"):
        assert advance(LinkStatus(state=state), "hello", now=0, pid=9).state == "connected"
    with pytest.raises(ValueError):
        advance(LinkStatus(state="closed"), "hello", now=0)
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


def test_the_child_environment_restores_system_temp_for_blender():
    env = launcher.child_environment({
        "PATH": "C:/Windows",
        "TEMP": "C:/CDMW/workspace/temp",
        "TMP": "C:/CDMW/workspace/temp",
        "TMPDIR": "C:/CDMW/workspace/temp",
        "CDMW_SYSTEM_TEMP": "C:/Users/Test/AppData/Local/Temp",
    })
    assert "CDMW_SYSTEM_TEMP" not in env
    assert env["TEMP"] == env["TMP"] == env["TMPDIR"] == "C:/Users/Test/AppData/Local/Temp"


def test_close_with_remove_files_cleans_both_bridge_and_private_folders(tmp_path):
    link = CdmwLink(tmp_path / "ws", "Body", alive=lambda _pid: True)
    assert link.root.is_dir() and link.private_root.is_dir()
    link.close(remove_files=True)
    assert not link.root.exists()
    assert not link.private_root.exists()


def test_prune_stale_bridge_links_keeps_live_peers_and_recent_folders(tmp_path):
    import os
    from cdmw.blender_addon.cdmw_blender_bridge.core import mailbox as bridge_mailbox
    from cdmw.services.blender_bridge.link import prune_stale_bridge_links

    ws = tmp_path / "ws"
    now = 1_000_000.0
    old = now - 600.0

    def age(folder: Path, stamp: float) -> None:
        for item in [*folder.rglob("*"), folder]:
            os.utime(item, (stamp, stamp))

    alive_pids = {101, 202}
    active = CdmwLink(ws, "Active", link_id="Active-11111111", cdmw_pid=101, clock=lambda: old, alive=lambda p: p in alive_pids)
    blender_live = CdmwLink(ws, "Blender", link_id="Blender-22222222", cdmw_pid=999, clock=lambda: old, alive=lambda p: p in alive_pids)
    bridge_mailbox.write_heartbeat(blender_live.root, "blender", pid=202, now=old)
    recent_dead = CdmwLink(ws, "Recent", link_id="Recent-33333333", cdmw_pid=998, clock=lambda: now - 10.0, alive=lambda p: p in alive_pids)
    stale_dead = CdmwLink(ws, "Stale", link_id="Stale-44444444", cdmw_pid=997, clock=lambda: old, alive=lambda p: p in alive_pids)

    for link in (active, blender_live, stale_dead):
        age(link.root, old)
        age(link.private_root, old)
    age(recent_dead.root, now - 10.0)
    age(recent_dead.private_root, now - 10.0)

    bookmarks = active.bridge_root / "blender_bookmarks.json"
    bookmarks.write_text("{}", encoding="utf-8")
    preview_cache = stale_dead.private_root.parent / "preview_cache"
    preview_cache.mkdir(parents=True, exist_ok=True)
    (preview_cache / "thumb.png").write_bytes(b"png")

    report = prune_stale_bridge_links(ws, alive=lambda p: p in alive_pids, now=now)

    assert report == {"removed": 1, "kept": 3, "failed": 0}
    assert active.root.is_dir() and active.private_root.is_dir()
    assert blender_live.root.is_dir() and blender_live.private_root.is_dir()
    assert recent_dead.root.is_dir() and recent_dead.private_root.is_dir()
    assert not stale_dead.root.exists() and not stale_dead.private_root.exists()
    assert bookmarks.is_file() and (preview_cache / "thumb.png").is_file()
    assert [row["link_id"] for row in registry.read_registry(active.bridge_root)] == ["Active-11111111"]


def test_prune_stale_bridge_links_uses_patched_pid_alive_and_skips_links_with_junctions(tmp_path, monkeypatch):
    import os
    import subprocess
    from cdmw.services.blender_bridge import link as bridge_link

    ws = tmp_path / "ws"
    now = 1_000_000.0
    old = now - 600.0
    monkeypatch.setattr(bridge_link, "pid_alive", lambda _pid: False)

    junction_link = CdmwLink(ws, "Linked", link_id="Linked-55555555", cdmw_pid=999, clock=lambda: old)
    external = tmp_path / "external_keep"
    external.mkdir()
    (external / "keep.txt").write_bytes(b"user")
    sub = junction_link.root / "ext"
    if os.name == "nt":
        res = subprocess.run(["cmd", "/c", "mklink", "/J", str(sub), str(external)], capture_output=True)
        assert res.returncode == 0, res.stderr
    else:
        sub.symlink_to(external, target_is_directory=True)
    try:
        for item in [junction_link.root / "heartbeat_cdmw.json", junction_link.root, junction_link.private_root]:
            if item.exists():
                os.utime(item, (old, old))
        report = bridge_link.prune_stale_bridge_links(ws, now=now)
        assert report == {"removed": 0, "kept": 1, "failed": 0}
        assert junction_link.root.is_dir()
        assert (external / "keep.txt").read_bytes() == b"user"
    finally:
        sub.rmdir() if os.name == "nt" else sub.unlink()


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


def test_stage_addon_handles_meipass_bundle_and_rejects_missing_source(tmp_path, monkeypatch):
    import sys

    empty_dir = tmp_path / "empty_addon"
    empty_dir.mkdir()
    with pytest.raises(launcher.BlenderBridgeLaunchError, match="not found"):
        launcher.stage_addon(tmp_path / "install_fail", source=empty_dir, bridge_root=tmp_path / "bridge")

    # Simulate frozen PyInstaller bundle under sys._MEIPASS when editable path is absent.
    meipass = tmp_path / "meipass"
    bundled = meipass / "cdmw" / "blender_addon" / "cdmw_blender_bridge"
    bundled.mkdir(parents=True)
    (bundled / "blender_manifest.toml").write_text('schema_version = "1.0.0"\nid = "cdmw_blender_bridge"\n', encoding="utf-8")
    (bundled / "__init__.py").write_text("bl_info = {}\n", encoding="utf-8")

    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr(launcher, "ADDON_SOURCE", tmp_path / "missing_editable_addon")
    staged = launcher.stage_addon(tmp_path / "install_ok", source=launcher._default_addon_source(),
                                  bridge_root=tmp_path / "bridge_home")
    assert (staged / "blender_manifest.toml").is_file()
    home = json.loads((staged / "cdmw_home.json").read_text(encoding="utf-8"))
    assert home["bridge_root"] == str(tmp_path / "bridge_home")
    assert isinstance(home.get("cdmw_command"), list) and home["cdmw_command"]
    assert isinstance(home.get("cdmw_cwd"), str) and home["cdmw_cwd"]


def test_animation_bridge_controller_round_trips_clip_glb_with_fake_blender(tmp_path):
    from cdmw.services.blender_bridge.animation_controller import AnimationBlenderBridgeController
    from tests.test_placement_studio_animation_editor import _clip, _skeleton
    from tools.paa_motion.gltf import write_glb
    from tools.paa_motion.format import parse_paa
    from tools.paa_motion.encode import encode_paa

    skeleton = _skeleton()
    base_clip = parse_paa(encode_paa(_clip()))
    launches = []
    blender_exe = fake_blender_exe(tmp_path)
    ctrl = AnimationBlenderBridgeController(
        tmp_path / "ws",
        alive=lambda _pid: True,
        launch=lambda cmd: launches.append(list(cmd)) or 5151,
    )
    try:
        out = ctrl.edit_clip_in_blender(base_clip, skeleton, blender=blender_exe, clip_name="slash_combo")
        assert out["launched"] is True and out["state"] == "waiting_hello"
        assert len(launches) == 1

        link = ctrl.link
        assert link is not None
        peer = FakeBlender(link.root, link.link_id, pid=5151)
        got = peer.receive()
        assert [m["type"] for m in got] == ["package_ready"]
        assert peer.package["kind"] == "animation"
        assert peer.package["clip_name"] == "slash_combo"
        assert "animation" in peer.assets and peer.assets["animation"].is_file()

        peer.hello()
        peer.mailbox.send("loaded", {"generation": peer.generation, "assets": ["animation"], "parts": []})
        events = ctrl.poll()
        assert any(e["kind"] == "hello" for e in events)
        assert ctrl.state_summary()["state"] == "connected"

        # Produce a valid edited GLB and return it over route="animation"
        edited_glb = tmp_path / "edited.glb"
        write_glb(edited_glb, skeleton, base_clip, name="slash_combo_edited")
        peer.send_glb(edited_glb.read_bytes(), route="animation", asset_id="animation", generation=peer.generation)

        events = ctrl.poll()
        assert any(e["kind"] == "return_ready" and e["route"] == "animation" for e in events)
        assert ctrl.has_pending_return() is True

        report = ctrl.apply_returned_animation(skeleton, base_clip)
        assert report.animation == "slash_combo_edited"
        assert len(report.matched) >= 1
        assert ctrl.has_pending_return() is False

        peer.receive()
        assert peer.results()[-1]["outcome"] == "applied"
    finally:
        ctrl.close()


def test_hub_answers_search_pull_and_stages_pulled_mesh_return(tmp_path):
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.services.blender_bridge.package import rewrite_glb_json
    from tests.test_blender_bridge_bodies import _archive

    bodies, _index = _archive(tmp_path)
    bodies._dmm_library = lambda: None
    catalog = ArchiveMeshCatalog(bodies)
    hub = BlenderBridgeHub(tmp_path / "ws", resolve_body=bodies.resolve, list_targets=bodies.targets,
                           catalog=catalog, alive=lambda pid: True)
    try:
        row = next(r for r in registry.read_registry(hub.link.bridge_root) if r["link_id"] == hub.link.link_id)
        assert row["archives_loaded"] is True
        peer = FakeBlender(hub.link.root, hub.link.link_id)
        peer.hello()
        hub.poll()
        got = peer.receive()
        assert [m["type"] for m in got] == ["hub_status"]
        assert got[0]["body"]["archives_loaded"] is True

        peer.mailbox.send("search_request", {"request_id": 7, "kind": "mesh", "query": "nude", "ext": ".pac", "limit": 20})
        hub.poll()
        search_msgs = [m for m in peer.receive() if m["type"] == "search_results"]
        assert search_msgs and search_msgs[-1]["body"]["request_id"] == 7
        target_path = "character/model/1_pc/1_phm/nude/cd_phm_00_nude_00_0001.pac"
        assert any(r["path"] == target_path for r in search_msgs[-1]["body"]["results"])

        peer.mailbox.send("asset_pull_request", {"kind": "mesh", "path": target_path})
        events = hub.poll()
        assert [e["kind"] for e in events] == ["asset_sent"]
        peer.receive()
        assert peer.package["kind"] == "pulled_mesh" and peer.package["append"] is True
        asset_id = peer.package["assets"][0]["asset_id"]

        # A refusal and a valid edit can arrive in one poll. Each gets its own reply.
        glb = rewrite_glb_json(peer.original_glb(asset_id), lambda _d: None)
        unknown = peer.send_glb(glb, route="edit", asset_id="unrelated", generation=peer.generation)
        valid = peer.send_glb(glb, route="edit", asset_id=asset_id, generation=peer.generation)
        events = hub.poll()
        assert [e["kind"] for e in events] == ["refused", "hub_mesh_return_ready"]
        assert events[1]["source_path"] == target_path and events[1]["seq"] == valid["seq"]
        hub.complete_mesh_return(events[1]["seq"], outcome="applied", reasons=["Done"])
        peer.receive()
        assert [(result["return_seq"], result["outcome"]) for result in peer.results()] == [
            (unknown["seq"], "refused"), (valid["seq"], "applied"),
        ]
    finally:
        hub.close()


def test_hub_handles_character_and_animation_search_pull_and_returns(tmp_path):
    from types import SimpleNamespace

    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.services.blender_bridge.package import rewrite_glb_json
    from tests.test_blender_bridge_bodies import _archive, _body_pac

    bodies, index = _archive(tmp_path)
    bodies._dmm_library = lambda: None
    pac_a = "character/model/1_pc/1_phm/armor/cd_phm_hero_body.pac"
    pac_b = "character/model/1_pc/1_phm/armor/cd_phm_hero_gloves.pac"
    app_xml = "character/model/1_pc/1_phm/cd_phm_hero.app_xml"
    index.files[pac_a] = _body_pac()
    index.by_path[pac_a] = [SimpleNamespace(path=pac_a)]
    index.files[pac_b] = _body_pac()
    index.by_path[pac_b] = [SimpleNamespace(path=pac_b)]
    index.files[app_xml] = (
        b"<Appearance>"
        b"<UpperBody Name=\"cd_phm_hero_body\"/>"
        b"<Gloves Name=\"cd_phm_hero_gloves\"/>"
        b"</Appearance>"
    )
    index.by_path[app_xml] = [SimpleNamespace(path=app_xml)]

    catalog = ArchiveMeshCatalog(bodies)
    hub = BlenderBridgeHub(
        tmp_path / "ws",
        resolve_body=bodies.resolve,
        list_targets=bodies.targets,
        catalog=catalog,
        alive=lambda pid: True,
    )
    try:
        peer = FakeBlender(hub.link.root, hub.link.link_id)
        peer.hello()
        hub.poll()
        peer.receive()

        # 1. Character search + multi-piece pull + single-piece edit return
        peer.mailbox.send("search_request", {"request_id": 11, "kind": "character", "query": "hero"})
        hub.poll()
        char_search = [m for m in peer.receive() if m["type"] == "search_results"][-1]["body"]
        assert [r["path"] for r in char_search["results"]] == [app_xml]

        peer.mailbox.send("asset_pull_request", {"kind": "character", "path": app_xml})
        events = hub.poll()
        assert [e["kind"] for e in events] == ["character_sent"]
        peer.receive()
        assert peer.package["kind"] == "pulled_character"
        assert peer.package["fuse_armature"] is True
        assert len(peer.package["assets"]) == 2
        second_aid = peer.package["assets"][1]["asset_id"]
        second_src = peer.package["asset_sources"][second_aid]
        peer.send_glb(
            rewrite_glb_json(peer.original_glb(second_aid), lambda _d: None),
            route="edit",
            asset_id=second_aid,
            generation=peer.generation,
        )
        ret_events = hub.poll()
        assert [e["kind"] for e in ret_events] == ["hub_mesh_return_ready"]
        assert ret_events[0]["source_path"] == second_src
        hub.complete_mesh_return(ret_events[0]["seq"], outcome="applied", reasons=["Applied piece"])
        peer.receive()
        assert peer.results()[-1]["outcome"] == "applied"

        # 2. Animation search + pull + route="animation" return
        peer.mailbox.send("search_request", {"request_id": 12, "kind": "animation", "query": "walkfast"})
        hub.poll()
        anim_search = [m for m in peer.receive() if m["type"] == "search_results"][-1]["body"]
        anim_path = "character/motion/1_pc/1_phm/cd_phm_longsword_01_00_normal_move_walkfast_f_weapon_out_000.paa"
        assert [r["path"] for r in anim_search["results"]] == [anim_path]

        peer.mailbox.send("asset_pull_request", {"kind": "animation", "path": anim_path})
        events = hub.poll()
        assert [e["kind"] for e in events] == ["animation_sent"]
        peer.receive()
        assert peer.package["kind"] == "pulled_animation"
        anim_aid = peer.package["assets"][0]["asset_id"]
        edited_anim = peer.root / "returns" / "000099" / "animation.glb"
        edited_anim.parent.mkdir(parents=True, exist_ok=True)
        edited_anim.write_bytes(peer.original_glb(anim_aid))
        peer.mailbox.send(
            "return_ready",
            {
                "route": "animation",
                "generation": peer.generation,
                "include_textures": False,
                "asset_id": anim_aid,
                "clip_name": peer.package["clip_name"],
                "source_path": anim_path,
                "skeleton_path": peer.package["skeleton_path"],
                "files": [protocol.file_ref(peer.root, edited_anim, role="asset", asset_id=anim_aid)],
                "checks": {"blocking_codes": [], "findings": []},
            },
        )
        anim_events = hub.poll()
        assert [e["kind"] for e in anim_events] == ["hub_animation_return_ready"]
        assert anim_events[0]["source_path"] == anim_path
        assert Path(anim_events[0]["glb_path"]).is_file()
        hub.complete_animation_return(anim_events[0]["seq"], outcome="applied", reasons=["Imported"])
        peer.receive()
        assert peer.results()[-1]["outcome"] == "applied"
    finally:
        hub.close()


def test_exporter_writes_game_file_and_dmm_mod(tmp_path):
    from cdmw.modding.skeleton_parser import parse_pab
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter
    from cdmw.services.mesh_service import MeshService
    from tests.test_blender_bridge_bodies import _archive, _body_pac, pab_bytes, RIG
    from tools.paa_motion import parse_paa

    bodies, _index = _archive(tmp_path)
    catalog = ArchiveMeshCatalog(bodies)
    exporter = BlenderDirectExporter()

    orig_pac = _body_pac()
    local_pac = tmp_path / "local_item.pac"
    local_pac.write_bytes(orig_pac)
    (tmp_path / "phm_01.pab").write_bytes(pab_bytes(RIG))
    resolved = catalog.resolve_local_file_for_bridge(str(local_pac), work_dir=tmp_path / "work")
    assert isinstance(resolved, dict)
    glb_path = tmp_path / "edited.glb"
    glb_path.write_bytes(resolved["prepared"].glb_bytes)

    mesh_bytes, route, _warns = exporter.export_mesh_bytes(
        glb_path=glb_path,
        sidecar_path=Path(resolved["sidecar"]),
        original_bytes=orig_pac,
        source_path=str(local_pac),
        route="auto",
    )
    assert route == "edit"
    assert MeshService().load_mesh_bytes(mesh_bytes, str(local_pac), run_roundtrip=False).submeshes

    out_pac = exporter.write_game_file(tmp_path / "out" / "custom.pac", mesh_bytes)
    assert out_pac.is_file()

    mod_dir, mod_warns = exporter.build_dmm_mod(
        entries_payloads=[(None, "character/armor/custom.pac", mesh_bytes)],
        output_root=tmp_path / "dmm_mods",
        mod_title="Knight Armor!",
    )
    assert (mod_dir / "character" / "armor" / "custom.pac").is_file()
    assert (mod_dir / "cdmw_mod_manifest.json").is_file()
    assert mod_warns

    anim_path = "character/motion/1_pc/1_phm/cd_phm_longsword_01_01_normal_stand_idle_000.paa"
    pulled_anim = catalog.resolve_animation_for_bridge(anim_path, work_dir=tmp_path / "work_anim")
    assert isinstance(pulled_anim, dict)
    anim_entry = bodies.entry(anim_path)
    skel = parse_pab(pab_bytes(RIG), "phm_01.pab")
    template = parse_paa(bodies.read(anim_entry), name="idle")
    anim_bytes, anim_route, _ = exporter.export_animation_bytes(
        glb_path=Path(pulled_anim["glb_path"]),
        skeleton=skel,
        template_clip=template,
    )
    assert anim_route == "animation"
    assert parse_paa(anim_bytes, name="rebuilt").tracks


def test_hub_handles_local_import_config_update_and_export_request(tmp_path):
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.exporter import BlenderDirectExporter
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from tests.test_blender_bridge_bodies import _archive, _body_pac

    bodies, _index = _archive(tmp_path)
    catalog = ArchiveMeshCatalog(bodies)
    seen_configs = []
    hub = BlenderBridgeHub(
        tmp_path / "ws",
        resolve_body=bodies.resolve,
        list_targets=bodies.targets,
        catalog=catalog,
        exporter=BlenderDirectExporter(),
        on_config_update=lambda body: seen_configs.append(dict(body)),
        alive=lambda pid: True,
    )
    try:
        peer = FakeBlender(hub.link.root, hub.link.link_id)
        peer.hello()
        hub.poll()
        peer.receive()

        peer.mailbox.send("config_update", {"game_root": str(tmp_path), "dmm_mods_root": str(tmp_path / "dmm")})
        events = hub.poll()
        assert [e["kind"] for e in events] == ["config_updated"]
        assert seen_configs[-1]["dmm_mods_root"] == str(tmp_path / "dmm")

        local_pac = tmp_path / "shield_local.pac"
        local_pac.write_bytes(_body_pac())
        peer.mailbox.send("local_import_request", {"path": str(local_pac), "options": {"load_textures": False}})
        imp_events = hub.poll()
        assert [e["kind"] for e in imp_events] == ["asset_sent"]
        peer.receive()
        assert peer.package["kind"] == "pulled_mesh"
        aid = peer.package["assets"][0]["asset_id"]

        edited_glb = peer.root / "returns" / "000010" / "edited.glb"
        edited_glb.parent.mkdir(parents=True, exist_ok=True)
        edited_glb.write_bytes(peer.original_glb(aid))
        out_file = tmp_path / "exported" / "shield_out.pac"

        peer.mailbox.send(
            "export_request",
            {
                "request_id": 21,
                "mode": "game_file",
                "route": "edit",
                "asset_id": aid,
                "source_path": str(local_pac),
                "output_path": str(out_file),
                "files": [protocol.file_ref(peer.root, edited_glb, role="asset", asset_id=aid)],
            },
        )
        exp_events = hub.poll()
        assert [e["kind"] for e in exp_events] == ["export_completed"]
        msgs = [m for m in peer.receive() if m["type"] == "export_result"]
        assert msgs[-1]["body"]["ok"] is True
        assert out_file.is_file()

        peer.mailbox.send(
            "export_request",
            {
                "request_id": 22,
                "mode": "dmm_mod",
                "route": "edit",
                "asset_id": aid,
                "source_path": str(local_pac),
                "output_path": str(tmp_path / "dmm"),
                "mod_title": "Shield Test",
                "files": [protocol.file_ref(peer.root, edited_glb, role="asset", asset_id=aid)],
            },
        )
        dmm_events = hub.poll()
        assert [e["kind"] for e in dmm_events] == ["export_completed"]
        msgs = [m for m in peer.receive() if m["type"] == "export_result"]
        assert msgs[-1]["body"]["ok"] is True
        assert (tmp_path / "dmm" / "Shield Test" / "shield_local.pac").is_file()
    finally:
        hub.close()


def test_headless_bridge_daemon_and_version_tracking(tmp_path):
    from cdmw.services.blender_bridge import daemon
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from tests.test_blender_bridge_bodies import _archive, _body_pac
    from types import SimpleNamespace

    assert launcher.addon_version() == "3.2.0"
    assert "--bridge-daemon" in launcher.daemon_launch_info()["command"]

    work_dir = tmp_path / "install"
    work_dir.mkdir()
    (work_dir / "installed_meta.json").write_text(json.dumps({"addon_version": "3.0.0"}), encoding="utf-8")
    assert launcher.installed_addon_version(work_dir) == "3.0.0"

    # Existing live GUI Hub prevents daemon from spawning a duplicate Hub.
    gui_ws = tmp_path / "gui_ws"
    gui_hub = BlenderBridgeHub(gui_ws, alive=lambda pid: True)
    loader_calls = []
    try:
        rc = daemon.run_bridge_daemon(
            workspace=gui_ws,
            game_root=tmp_path,
            archive_loader=lambda root: (loader_calls.append(root) or (None, lambda _e: b"")),
            max_polls=2,
            sleeper=lambda _dt: None,
            alive=lambda pid: True,
        )
        assert rc == 0
        assert loader_calls == []
    finally:
        gui_hub.close()

    # Empty workspace starts daemon cleanly, mounts read-only index, and exits at max_polls.
    daemon_ws = tmp_path / "daemon_ws"
    bodies, fake_index = _archive(tmp_path)
    fake_index.files["weapon/daemon_blade.pac"] = _body_pac()
    fake_index.by_path["weapon/daemon_blade.pac"] = [SimpleNamespace(path="weapon/daemon_blade.pac")]
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    now = Clock(10.0)

    def _loader(_root):
        idx = daemon.SimpleArchiveIndex(
            [SimpleNamespace(path=p, basename=p.rsplit("/", 1)[-1]) for p in fake_index.files]
        )
        return idx, lambda entry: fake_index.files[entry.path]

    rc = daemon.run_bridge_daemon(
        workspace=daemon_ws,
        game_root=game_dir,
        archive_loader=_loader,
        poll_interval=0.0,
        max_polls=3,
        clock=now,
        alive=lambda pid: True,
        sleeper=lambda _dt: now.__setattr__("now", now.now + 0.05),
    )
    assert rc == 0


def test_selective_edit_in_blender_preserves_weights_and_cloth_on_return(tmp_path, exact):
    from tests.blender_bridge_helpers import move_glb_vertex

    _source, _service, session = exact
    controller, _ = bridge(session, tmp_path / "ws")
    before = session.shadow_service.working_mesh(session.shadow_session_id, clone=True)
    before_weights = (list(before.submeshes[0].bone_indices), list(before.submeshes[0].bone_weights))

    run(
        session,
        "blender_bridge_edit",
        {
            "_blender": fake_blender_exe(tmp_path),
            "include_textures": False,
            "include_rig": False,
            "include_poses": False,
            "rig_display": "hidden",
            "material_preview": False,
        },
    )
    pkg = controller.link.package
    assert pkg["send_options"] == {
        "include_textures": False,
        "include_rig": False,
        "include_poses": False,
        "rig_display": "hidden",
        "material_preview": False,
        "partial_pieces": False,
    }
    assert pkg["parts"][0]["weights_omitted"] is True
    assert pkg["parts"][0]["skinned"] is False
    assert pkg["parts"][0]["palette"] == []
    assert not pkg.get("poses")
    state_opts = controller.state()["send_options"]
    assert {k: state_opts[k] for k in ("include_textures", "include_rig", "include_poses", "rig_display", "material_preview")} == {
        k: pkg["send_options"][k] for k in ("include_textures", "include_rig", "include_poses", "rig_display", "material_preview")
    }

    peer = FakeBlender(controller.link.root, controller.link.link_id)
    peer.hello()
    controller.poll()
    peer.receive()

    moved_glb = move_glb_vertex(peer.original_glb(), pkg["parts"][0]["mesh"], 0, (0.0, 0.0, 0.04))
    peer.send_glb(moved_glb)
    controller.poll()

    review = run(session, "blender_bridge_review")["result"]["blender_bridge"]["review"]
    assert review["parts"][0]["moved"] >= 1
    assert review["parts"][0]["weights"] == 0

    run(session, "blender_bridge_apply", {"token": review["token"]})
    after = session.shadow_service.working_mesh(session.shadow_session_id, clone=True)
    assert after.submeshes[0].vertices[0] != before.submeshes[0].vertices[0]
    assert (list(after.submeshes[0].bone_indices), list(after.submeshes[0].bone_weights)) == before_weights

    # Update Blender instead preserves last_send_options cleanly.
    controller.update_blender_instead(session, {"_blender": fake_blender_exe(tmp_path)})
    assert controller.link.package["send_options"]["rig_display"] == "hidden"
    assert controller.link.package["parts"][0]["weights_omitted"] is True


def test_bridge_daemon_exits_promptly_when_blender_closes(tmp_path):
    from cdmw.app.args import build_argument_parser
    from cdmw.services.blender_bridge import daemon

    parsed = build_argument_parser().parse_args(["--bridge-daemon", "--bridge-parent-pid", "1234"])
    assert parsed.bridge_idle_seconds == 15.0
    assert parsed.bridge_parent_pid == 1234

    # When launching Blender PID dies before connecting, daemon exits within ~2s instead of waiting 300s.
    now = Clock(100.0)
    polls = {"n": 0}

    def step(_dt):
        polls["n"] += 1
        now.now += 0.5

    rc = daemon.run_bridge_daemon(
        workspace=tmp_path / "parent_dead_ws",
        idle_seconds=300.0,
        parent_pid=99999,
        poll_interval=0.0,
        clock=now,
        alive=lambda _pid: False,
        sleeper=step,
    )
    assert rc == 0
    assert now.now < 105.0 and polls["n"] <= 6

    # Without parent_pid, default 15s idle fallback still stops promptly and ignores blender_closed noise.
    now2 = Clock(200.0)
    rc2 = daemon.run_bridge_daemon(
        workspace=tmp_path / "idle_fallback_ws",
        parent_pid=0,
        poll_interval=0.0,
        clock=now2,
        alive=lambda _pid: False,
        sleeper=lambda _dt: now2.__setattr__("now", now2.now + 3.0),
    )
    assert rc2 == 0
    assert 215.0 <= now2.now < 220.0


def test_hub_coalesces_queued_searches_and_catalog_caches_dds_char_and_skeletons(tmp_path):
    from types import SimpleNamespace
    from cdmw.services.blender_bridge.bodies import ArchiveBodies
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from tests.test_blender_bridge_bodies import _archive

    bodies, _index = _archive(tmp_path)
    search_calls = []

    class SpyCatalog(ArchiveMeshCatalog):
        def search_assets(self, *args, **kwargs):
            search_calls.append((args, kwargs))
            return super().search_assets(*args, **kwargs)

    catalog = SpyCatalog(bodies)
    hub = BlenderBridgeHub(tmp_path / "ws", resolve_body=bodies.resolve, list_targets=bodies.targets, catalog=catalog, alive=lambda _p: True)
    try:
        peer = FakeBlender(hub.link.root, hub.link.link_id)
        peer.hello()
        hub.poll()
        peer.receive()

        for req_id, query in enumerate(("nude", "sword", "helmet", "boots", "gloves"), start=1):
            peer.mailbox.send("search_request", {"request_id": req_id, "kind": "mesh", "category": "all", "query": query, "hide_lods": True})
        hub.poll()
        assert len(search_calls) == 1
        assert search_calls[0][0][0] == "gloves"
        replies = [m for m in peer.receive() if m["type"] == "search_results"]
        assert len(replies) == 1 and replies[0]["body"]["request_id"] == 5
    finally:
        hub.close()

    # _resolve_character_pac_entries must use by_basename directly without iterating by_path.
    pac_entry = SimpleNamespace(path="character/model/1_pc/1_phm/hero_ub.pac", extension=".pac", size=16)

    class TrapMapping(dict):
        def items(self):
            raise AssertionError("Must not scan all archive entries when by_basename is present")

        def __iter__(self):
            raise AssertionError("Must not iterate keys when by_basename is present")

    class FastIndex:
        by_path = TrapMapping({"character/model/1_pc/1_phm/hero_ub.pac": [pac_entry]})
        by_basename = {"hero_ub.pac": [pac_entry]}

        def active_entry(self, _p):
            return None

    fast_catalog = ArchiveMeshCatalog(ArchiveBodies(index=FastIndex(), read_entry=lambda _e: b""))
    char_entry = SimpleNamespace(path="character/prefab/hero.app_xml", extension=".app_xml", size=32)
    resolved_chars = fast_catalog._resolve_character_pac_entries(char_entry, FastIndex(), '<App><Armor path="hero_ub.pac"/></App>')
    assert resolved_chars == [pac_entry]

    # _attach_pac_xml_textures reuses cached DDS on disk when entry size > 0 matches.
    read_counts = {"dds": 0}
    dds_bytes = b"DDS TEST"
    tex_entry = SimpleNamespace(path="character/texture/test_tex.dds", extension=".dds", size=len(dds_bytes), data_offset=100, pamt_path="a.pamt")
    xml_entry = SimpleNamespace(path="character/modelproperty/test.pac_xml", extension=".pac_xml", size=64)
    pac_tex_entry = SimpleNamespace(path="character/model/test.pac", extension=".pac", size=16)

    class TexIndex:
        by_path = {}

        def active_entry(self, p):
            low = str(p or "").replace("\\", "/").strip("/").lower()
            if low == "character/modelproperty/test.pac_xml":
                return xml_entry
            if low == "character/texture/test_tex.dds":
                return tex_entry
            return None

    def read_tex(entry):
        if entry is xml_entry:
            return b'<Root><MaterialWrapper _subMeshName="Mat0"><MaterialParameterTexture _name="_baseColorTexture" _path="character/texture/test_tex.dds"/></MaterialWrapper></Root>'
        read_counts["dds"] += 1
        return dds_bytes

    tex_bodies = ArchiveBodies(index=TexIndex(), read_entry=read_tex)
    tex_cat = ArchiveMeshCatalog(tex_bodies)
    tex_dir = tmp_path / "tex_cache"
    sub0 = SimpleNamespace(name="Mat0", material="Mat0", texture="", texture_slots=[])
    tex_cat._attach_pac_xml_textures(pac_tex_entry, SimpleNamespace(submeshes=[sub0]), TexIndex(), tex_dir)
    sub1 = SimpleNamespace(name="Mat0", material="Mat0", texture="", texture_slots=[])
    tex_cat._attach_pac_xml_textures(pac_tex_entry, SimpleNamespace(submeshes=[sub1]), TexIndex(), tex_dir)
    assert read_counts["dds"] == 1
    assert sub1.texture_slots == sub0.texture_slots

    # ArchiveBodies caches rig_skeleton and pose_source results per index until set_source().
    rig_reads = {"n": 0}
    orig_read_entry = bodies._read_entry

    def counting_read(entry):
        if str(getattr(entry, "path", "")).endswith(".pab"):
            rig_reads["n"] += 1
        return orig_read_entry(entry) if orig_read_entry is not None else b""

    bodies._read_entry = counting_read
    s1, err1 = bodies.rig_skeleton("1_phm")
    s2, err2 = bodies.rig_skeleton("1_phm")
    assert err1 == "" and err2 == "" and s1 is s2 and rig_reads["n"] == 1
    p1 = bodies.pose_source()(s1)
    p2 = bodies.pose_source()(s1)
    assert p1 is p2
    bodies.set_source(None)
    assert bodies._skeleton_cache == {} and bodies._pose_cache == {}


def test_controller_edit_in_blender_records_source_path_and_hub_stages_source_fallback(tmp_path):
    from cdmw.services.blender_bridge.catalog import ArchiveMeshCatalog
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub
    from cdmw.services.blender_bridge.package import rewrite_glb_json
    from tests.test_blender_bridge_bodies import _archive, _body_pac

    bodies, index = _archive(tmp_path)
    bodies._dmm_library = lambda: None
    target_path = "character/model/1_pc/1_phm/nude/cd_phm_00_nude_00_0001.pac"
    catalog = ArchiveMeshCatalog(bodies)
    assert index.files.get(target_path)

    # Create a real package via a source hub first to get valid GLB bytes with part extras,
    # then close that hub and clear pulled_index.json so a fresh Hub has no pulled record.
    hub1 = BlenderBridgeHub(tmp_path / "ws", resolve_body=bodies.resolve, list_targets=bodies.targets, catalog=catalog, alive=lambda _p: True)
    try:
        peer1 = FakeBlender(hub1.link.root, hub1.link.link_id)
        peer1.hello()
        hub1.poll()
        peer1.receive()
        peer1.mailbox.send("asset_pull_request", {"kind": "mesh", "path": target_path})
        hub1.poll()
        peer1.receive()
        aid = peer1.package["assets"][0]["asset_id"]
        glb_bytes = rewrite_glb_json(peer1.original_glb(aid), lambda _d: None)
    finally:
        hub1.close()

    pulled_idx = tmp_path / "ws" / "blender_bridge_private" / "pulled_index.json"
    if pulled_idx.is_file():
        pulled_idx.unlink()

    hub2 = BlenderBridgeHub(tmp_path / "ws", resolve_body=bodies.resolve, list_targets=bodies.targets, catalog=catalog, alive=lambda _p: True)
    try:
        assert hub2.pulled_assets == {}
        peer2 = FakeBlender(hub2.link.root, hub2.link.link_id)
        peer2.hello()
        hub2.poll()
        peer2.receive()

        ret_dir = peer2.root / "returns" / "orphan_ret"
        ret_dir.mkdir(parents=True)
        ret_glb = ret_dir / f"{aid}.glb"
        ret_glb.write_bytes(glb_bytes)

        # Unknown source_path is still refused.
        peer2.mailbox.send(
            "return_ready",
            {
                "route": "edit",
                "generation": 9,
                "source_path": "character/model/does_not_exist.pac",
                "files": [protocol.file_ref(peer2.root, ret_glb, role="asset", asset_id=aid)],
            },
        )
        refused = hub2.poll()
        assert refused == [{"kind": "refused", "text": "No pulled mesh matched this return."}]

        # Valid archive source_path is accepted and staged as a replacement handoff for Mesh Editor.
        peer2.mailbox.send(
            "return_ready",
            {
                "route": "edit",
                "generation": 9,
                "source_path": target_path,
                "files": [protocol.file_ref(peer2.root, ret_glb, role="asset", asset_id=aid)],
            },
        )
        accepted = hub2.poll()
        assert [e["kind"] for e in accepted] == ["hub_mesh_return_ready"]
        assert accepted[0]["route"] == "replacement"
        assert accepted[0]["source_path"] == target_path
    finally:
        hub2.close()


def test_edit_in_blender_package_carries_source_path(tmp_path, exact):
    _source, _service, session = exact
    controller, _ = bridge(session, tmp_path / "ws_src")
    run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    assert controller.link is not None
    expected_path = str(
        getattr(session.shadow_service.working_mesh(session.shadow_session_id, clone=False), "path", "")
    )
    assert controller.link.package.get("source_path") == expected_path
    assert controller.link.package.get("source_path")


def test_edit_in_blender_defaults_textures_off_and_skips_snapshot_texture_capture(tmp_path, exact, monkeypatch):
    _source, _service, session = exact
    controller, _ = bridge(session, tmp_path / "ws_fast_default")
    capture_calls: list[bool] = []
    orig_capture = session.shadow_service.capture_export_snapshot

    def spy_capture(*args, **kwargs):
        capture_calls.append(bool(kwargs.get("include_textures", True)))
        return orig_capture(*args, **kwargs)

    monkeypatch.setattr(session.shadow_service, "capture_export_snapshot", spy_capture)
    run(session, "blender_bridge_edit", {"_blender": fake_blender_exe(tmp_path)})
    assert capture_calls == [False]
    pkg = controller.link.package
    assert pkg["send_options"]["include_textures"] is False
    assert pkg["send_options"]["material_preview"] is False
    assert controller.state()["send_options"]["include_textures"] is False
