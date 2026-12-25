"""T2/T3 extension and windowed proofs with the installed Blender.

- `extension build` + `validate` + `install-file` into a throwaway profile
  (`BLENDER_USER_RESOURCES`), never the user's own;
- a windowed Blender (`visual`) runs the staged add-on, its timers pump the
  link, and a Send round-trips through CDMW's Review and Apply.
Set CDMW_TEST_BLENDER_EXE; the windowed test also needs `-m visual`.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from cdmw.services.blender_bridge import launcher
from scripts.mesh_verification.blender_profile import isolated_environment
from tests.blender_bridge_helpers import blender_executable

_EXT_PROBE = "import bpy; print('EXT=' + bpy.utils.user_resource('EXTENSIONS'))"
_PANEL_PROBE = "import bpy; print('PANEL=' + str(hasattr(bpy.types, 'CDMW_PT_bridge')))"


def _tree_fingerprint(root: Path) -> str:
    digest = hashlib.sha256()
    if root.is_dir():
        for path in sorted(root.rglob("*")):
            if path.is_file():
                stat = path.stat()
                digest.update(f"{path.relative_to(root)}|{stat.st_size}|{stat.st_mtime_ns}".encode())
    return digest.hexdigest()


def _real_extensions_folder(blender: str) -> Path:
    run = subprocess.run([blender, "--background", "--factory-startup", "--python-expr", _EXT_PROBE],
                         capture_output=True, text=True, timeout=60, env=launcher.child_environment())
    line = next(row for row in run.stdout.splitlines() if row.startswith("EXT="))
    return Path(line[4:])


def test_the_extension_builds_validates_and_installs_into_a_throwaway_profile(tmp_path):
    blender = blender_executable()
    real = _real_extensions_folder(blender)
    before = _tree_fingerprint(real)
    profile = tmp_path / "profile"
    env = isolated_environment(blender, profile)
    staged = launcher.stage_addon(tmp_path / "source", bridge_root=tmp_path / "bridge")
    archive = launcher.build_extension(blender, staged, tmp_path / "dist")
    assert archive.name.startswith(f"cdmw_blender_bridge-{launcher.addon_version()}")
    launcher.validate_extension(blender, archive)
    launcher.install_extension(blender, archive, env=env)
    installed = profile / "extensions" / "user_default" / "cdmw_blender_bridge"
    assert (installed / "blender_manifest.toml").is_file()
    assert json.loads((installed / "cdmw_home.json").read_text())["bridge_root"] == str(tmp_path / "bridge")
    probe = subprocess.run([blender, "--background", "--python-expr", _PANEL_PROBE],
                           capture_output=True, text=True, timeout=90, env=env)
    assert probe.returncode == 0, probe.stdout[-2000:] + probe.stderr[-2000:]
    assert "PANEL=True" in probe.stdout, probe.stdout[-2000:] + probe.stderr[-2000:]
    assert _tree_fingerprint(real) == before, "the user's own Blender extensions changed"


def _still_running(pid):
    """Like the bridge's own check, but on Linux a finished child of this test also counts as gone."""

    from cdmw.services.blender_bridge.link import pid_alive

    if os.name != "nt":
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass
    return pid_alive(pid)


@pytest.mark.visual
def test_a_windowed_blender_round_trips_an_edit_through_review_and_apply(tmp_path):
    blender = blender_executable()
    from cdmw.services.blender_bridge.controller import BlenderBridgeController
    from tests.test_blender_bridge_link import run
    from tests.test_mesh_rust_authoring_exact_output import _open_exact_session

    report = tmp_path / "windowed.json"
    driver = Path(__file__).with_name("blender_bridge_windowed_driver.py")
    spawned: list[int] = []

    def launch(command):
        # Unlike CDMW, the test isolates the profile and owns this process.
        extra = ["--factory-startup", "--window-geometry", "0", "0", "800", "600", "--no-window-focus"]
        script = command.index("--python")
        command = [command[0], *extra, *command[1:script + 2], "--python", str(driver),
                   *command[script + 2:], "--cdmw-test-report", str(report)]
        env = isolated_environment(blender, tmp_path / "profile")
        # The shipped detached launch, as Edit in Blender uses it.
        pid = launcher.launch_detached(command, env=env)
        spawned.append(pid)
        return pid

    source, service, session = _open_exact_session(tmp_path / "session")
    controller = BlenderBridgeController(tmp_path / "ws", launch=launch)
    session.blender_bridge = controller
    try:
        before = session.shadow_service.working_mesh(session.shadow_session_id, clone=True).submeshes[0].vertices
        run(session, "blender_bridge_edit", {"_blender": blender})
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and controller.link.return_waiting is None:
            controller.poll()
            time.sleep(0.2)
        assert controller.link.return_waiting is not None, "Blender sent nothing"
        assert controller.link.status.state == "connected"
        review = run(session, "blender_bridge_review")["result"]
        run(session, "blender_bridge_apply", {"token": review["blender_bridge"]["review"]["token"]})
        after = session.shadow_service.working_mesh(session.shadow_session_id, clone=True).submeshes[0].vertices
        assert after[1] != before[1]
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and _still_running(spawned[0]):
            time.sleep(0.2)
        assert not _still_running(spawned[0]), "Blender did not quit after the answer"
        facts = json.loads(report.read_text())
        assert facts["background"] is False and facts["panel"] and facts["timer_registered"]
        assert facts["undo"] == [1, 0, 1, 1], "pieces, pieces after Undo, the rest of the scene, pieces after Redo"
        assert facts["windows"] >= 1 and not facts["checks"]["blocked"]
        assert facts["result"]["outcome"] == "applied" and facts["sync"] == "in_sync"
    finally:
        for pid in spawned:
            if _still_running(pid):
                os.kill(pid, 9)  # only the Blender this test started
        controller.close()
        if not session.closed:
            session.cancel()
        service.close_edit_session(session.authoritative_session_id, force_without_saving=True)


_CONNECT = """
import sys, bpy
ui = next(m for n, m in list(sys.modules.items()) if n.endswith("cdmw_blender_bridge.ui"))
session = next(m for n, m in list(sys.modules.items()) if n.endswith("cdmw_blender_bridge.session"))
registry = next(m for n, m in list(sys.modules.items()) if n.endswith("cdmw_blender_bridge.core.registry"))
root = ui.bridge_root()
links = registry.live_links(root, ui._pid_alive)
print("LINKS=" + ",".join(row["link_id"] for row in links))
bpy.ops.cdmw.bridge_connect(link_id=links[0]["link_id"])
current = session.active_sessions()[0]
current.pump()
print("STATE=" + current.state)
"""


def test_the_installed_extension_finds_and_joins_an_open_cdmw_link(tmp_path):
    """cdmw_home.json -> links.json -> Connect, in a throwaway profile."""
    blender = blender_executable()
    from cdmw.services.blender_bridge.hub import BlenderBridgeHub

    hub = BlenderBridgeHub(tmp_path / "ws")
    try:
        profile = tmp_path / "profile"
        env = isolated_environment(blender, profile)
        staged = launcher.stage_addon(tmp_path / "source", bridge_root=hub.link.bridge_root)
        archive = launcher.build_extension(blender, staged, tmp_path / "dist")
        launcher.install_extension(blender, archive, env=env)
        run = subprocess.run([blender, "--background", "--python-expr", _CONNECT], capture_output=True, text=True,
                             timeout=120, env=env)
        assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
        assert f"LINKS={hub.link.link_id}" in run.stdout, run.stdout[-2000:] + run.stderr[-2000:]
        assert "STATE=waiting_package" in run.stdout
        events = hub.poll()
        # The background Blender says hello, then goodbye as it quits; the hub waits for the next one.
        assert [e["kind"] for e in events] == ["hello", "blender_closed"]
        assert hub.link.status.state == "waiting_hello"
    finally:
        hub.close()


def test_edit_in_blender_uses_the_installed_extension_when_it_is_the_same(tmp_path):
    """Replacing it with a copy for one run would also throw away the links it already has."""

    blender = blender_executable()
    env = isolated_environment(blender, tmp_path / "profile")
    staged = launcher.stage_addon(tmp_path / "source", bridge_root=tmp_path / "bridge")
    launcher.install_extension(blender, launcher.build_extension(blender, staged, tmp_path / "dist"), env=env)

    def module_used():
        probe = "import sys; print('USED=' + ','.join(n for n in sys.modules if n.endswith('cdmw_blender_bridge')))"
        run = subprocess.run([blender, "--background", "--python", str(staged / "launch.py"), "--python-expr", probe],
                             capture_output=True, text=True, timeout=90, env=env)
        return next((row[5:] for row in run.stdout.splitlines() if row.startswith("USED=")), run.stdout + run.stderr)

    assert module_used() == "bl_ext.user_default.cdmw_blender_bridge"
    ui = staged / "ui.py"
    ui.write_text(ui.read_text(encoding="utf-8") + "\n# another build\n", encoding="utf-8")
    assert module_used() == "cdmw_blender_bridge"
