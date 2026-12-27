"""Runs inside Blender for the scene tests: opens the add-on, offers shorthand, then runs the test's own script.

Usage:
  blender --background --factory-startup --python-exit-code 31 --python blender_bridge_scene_driver.py -- <job.json>

The job names the add-on folder, the script, and CDMW's link when the test runs one. Background Blender
runs no timers, so `pump` stands in for them; nothing here is shipped.
"""

import json
import sys
import time
from pathlib import Path

job = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
sys.path.insert(0, job["addon_parent"])

import bpy  # noqa: E402

for leftover in list(bpy.data.objects) if not job.get("startup_scene") else ():
    bpy.data.objects.remove(leftover)

import cdmw_blender_bridge  # noqa: E402

cdmw_blender_bridge.register()

from cdmw_blender_bridge import (  # noqa: E402
    autofix, blender_io, bone_shapes, clipping, originals, pieces, poses, rig_tools, session, shared_rig,
)

hub = None


def wait(done, seconds=40):
    """Handle what CDMW sends until `done()`; background Blender has no timer for it."""

    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        hub.pump()
        if done():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out: {hub.last_error or hub.batch_status()}")


def pull(path, kind="mesh", **options):
    choices = {"load_textures": False, "load_skeleton": True, "load_poses": True, **options}
    hub.pull_batch([{"kind": kind, "path": path, "label": path}], options=choices)
    wait(lambda: not hub.batch_status()["active"])
    pieces.refresh(force=True)


def parts(asset=None):
    return [obj for obj in blender_io.tagged_parts() if asset is None or obj["cdmw_asset_id"] == asset]


def rigs():
    return [obj for obj in bpy.data.objects if obj.type == "ARMATURE" and not obj.get("cdmw_reference")]


def select(*objects):
    bpy.context.view_layer.update()  # it still lists objects removed a moment ago
    for obj in bpy.context.view_layer.objects:
        obj.select_set(obj in objects)
    bpy.context.view_layer.objects.active = objects[0]


def points(obj):
    return [tuple(round(value, 5) for value in vertex.co) for vertex in obj.data.vertices]


def grid(name, *, size=5, step=0.02, height=0.0, **tags):
    """A flat `size` x `size` sheet facing up, `height` above the ground."""

    mesh = bpy.data.meshes.new(name)
    rows = [(x * step, y * step, height) for y in range(size) for x in range(size)]
    faces = [(y * size + x, y * size + x + 1, (y + 1) * size + x + 1, (y + 1) * size + x)
             for y in range(size - 1) for x in range(size - 1)]
    mesh.from_pydata(rows, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    for key, value in tags.items():
        obj[key] = value
    return obj


def rig_with(*bones):
    """An armature of upright bones, one above another."""

    data = bpy.data.armatures.new("Rig")
    rig = bpy.data.objects.new("Rig", data)
    bpy.context.scene.collection.objects.link(rig)
    select(rig)
    bpy.ops.object.mode_set(mode="EDIT")
    for height, name in enumerate(bones):
        bone = data.edit_bones.new(name)
        bone.head, bone.tail = (0, 0, height), (0, 0, height + 1)
        if height:
            bone.parent = data.edit_bones[bones[height - 1]]
    bpy.ops.object.mode_set(mode="OBJECT")
    return rig


if job["link_root"]:
    hub = session.BridgeSession(Path(job["link_root"]), job["link_id"])
    session._sessions[job["link_id"]] = hub
    hub.hello()
    wait(lambda: hub.state == "connected" and hub.archives_loaded)

names = {
    "autofix": autofix, "blender_io": blender_io, "bone_shapes": bone_shapes, "bpy": bpy, "clipping": clipping, "grid": grid, "hub": hub,
    "originals": originals, "parts": parts, "pieces": pieces, "points": points, "poses": poses, "pull": pull,
    "rig_tools": rig_tools, "rig_with": rig_with, "rigs": rigs, "select": select, "shared_rig": shared_rig,
    "wait": wait, **job["names"],
}
script = Path(job["script"])
exec(compile(script.read_text(encoding="utf-8"), str(script), "exec"), names)  # noqa: S102 - the test's own code
print("SCENE TEST FINISHED")
