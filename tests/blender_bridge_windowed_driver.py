"""Runs inside a windowed Blender for the T3 test, after the add-on's launch.py.

Uses only what a user has: the add-on's timers pump the link; this script
plays the artist (moves a vertex, presses Send) and quits once CDMW answers.
Pass `--cdmw-test-report <file>` after `--`.
"""

import json
import sys
import time
from pathlib import Path

import bpy

argv = sys.argv[sys.argv.index("--") + 1:]
report_path = Path(argv[argv.index("--cdmw-test-report") + 1])
state = {"phase": "wait_package", "started": time.time(), "ticks": 0}
report = {"background": bool(bpy.app.background), "panel": hasattr(bpy.types, "CDMW_PT_bridge"),
          "blender": bpy.app.version_string}


def write():
    report_path.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")


def bridge_session():
    for name, module in list(sys.modules.items()):
        if name.endswith("cdmw_blender_bridge.session"):
            return module
    return None


def pieces():
    return [o for o in bpy.data.objects if "cdmw_part_index" in o.keys() and not o.get("cdmw_reference")]


def undo_and_redo():
    """The import is one Undo step of its own: Ctrl+Z takes it back and nothing else, Redo brings it in again."""

    counts = [len(pieces())]
    with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
        bpy.ops.ed.undo()
        counts.append(len(pieces()))
        counts.append(int("Cube" in bpy.data.objects))
        bpy.ops.ed.redo()
    return [*counts, len(pieces())]


def tick():
    state["ticks"] += 1
    module = bridge_session()
    sessions = module.active_sessions() if module else []
    report["timer_registered"] = bool(module) and bpy.app.timers.is_registered(module.pump_all)
    if time.time() - state["started"] > 90:
        report["error"] = f"timed out in {state['phase']}"
        write()
        bpy.ops.wm.quit_blender()
        return None
    if not sessions:
        return 0.25
    session = sessions[0]
    if state["phase"] == "wait_package" and session.state == "connected" and session.package:
        report["undo"] = undo_and_redo()
        obj = pieces()[0]
        obj.data.vertices[1].co.x += 0.05
        obj.data.update()
        report["windows"] = len(bpy.context.window_manager.windows)
        report["checks"] = session.check("edit")
        session.send_return("edit")
        state["phase"] = "wait_result"
    elif state["phase"] == "wait_result" and session.last_result:
        report["result"] = session.last_result
        report["sync"] = session.sync
        write()
        bpy.ops.wm.quit_blender()
        return None
    return 0.25


bpy.app.timers.register(tick, first_interval=0.5, persistent=True)
