"""Runs inside Blender for the T2 tests: drives the shipped add-on's modules directly.

Usage:
  blender --background --factory-startup --python-exit-code 31 --python blender_bridge_driver.py -- <job.json>

The job names the add-on folder, the package, the edit actions and where to
write the return and the report. Background Blender runs no timers (`P4`), so
this calls the add-on's functions itself; nothing here is shipped.
"""

import json
import sys
import traceback
from pathlib import Path

job = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
sys.path.insert(0, job["addon_parent"])

import bpy  # noqa: E402

report = {"steps": []}


def write_report():
    Path(job["report"]).write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")


def part(index, asset=None):
    from cdmw_blender_bridge import blender_io

    for obj in blender_io.tagged_parts():
        if int(obj["cdmw_part_index"]) == index and (asset is None or obj["cdmw_asset_id"] == asset):
            return obj
    raise KeyError(f"no tagged part {index}")


def act(action):
    from cdmw_blender_bridge import blender_io

    kind = action["do"]
    if kind == "move":
        obj = part(action.get("part", 0), action.get("asset"))
        for vertex in action["vertices"]:
            obj.data.vertices[vertex].co.x += action.get("dx", 0.0)
            obj.data.vertices[vertex].co.y += action.get("dy", 0.0)
            obj.data.vertices[vertex].co.z += action.get("dz", 0.0)
        obj.data.update()
    elif kind == "weights":
        obj = part(action.get("part", 0), action.get("asset"))
        for vertex, row in action["rows"].items():
            for group in obj.vertex_groups:
                group.remove([int(vertex)])
            for name, weight in row.items():
                group = obj.vertex_groups.get(name) or obj.vertex_groups.new(name=name)
                group.add([int(vertex)], float(weight), "REPLACE")
    elif kind == "add_face":
        import bmesh

        obj = part(action.get("part", 0), action.get("asset"))
        mesh = bmesh.new()
        mesh.from_mesh(obj.data)
        mesh.verts.ensure_lookup_table()
        base = [mesh.verts[i] for i in action["from"]]
        new = mesh.verts.new([sum(v.co[a] for v in base) / len(base) + action.get("lift", 0.1) * (a == 2)
                              for a in range(3)])
        mesh.faces.new([base[0], base[1], new])
        mesh.to_mesh(obj.data)
        mesh.free()
        obj.data.update()
    elif kind == "modifier":
        obj = part(action.get("part", 0), action.get("asset"))
        obj.modifiers.new(action.get("name", action["type"]), action["type"])
    elif kind == "check":
        report.setdefault("checks", []).append(
            blender_io.run_checks(blender_io.tagged_parts(), state["package"], action.get("route", "edit"),
                                  link_id=state["link_id"]))
    elif kind == "autofix":
        from cdmw_blender_bridge import autofix

        objs = blender_io.tagged_parts()
        result = autofix.run_fixer(action["fixer"], objs, state["package"], confirmed=action.get("confirmed", False))
        report.setdefault("autofix", []).append(result)
        if action.get("undo"):
            bpy.ops.ed.undo()
    elif kind == "export":
        out = Path(action["path"])
        report.setdefault("exports", []).append(blender_io.export_parts(blender_io.tagged_parts(), out))
    elif kind == "facts":
        rows = []
        for obj in blender_io.tagged_parts():
            facts = {"name": obj.name, "tags": {k: obj[k] for k in obj.keys() if k.startswith("cdmw_")
                                                  and k != "cdmw_matrix"},
                     "vertices": len(obj.data.vertices), "has_ids": blender_io.ID_ATTRIBUTE in obj.data.attributes,
                     "smooth": all(p.use_smooth for p in obj.data.polygons),
                     "custom_normals": bool(obj.data.has_custom_normals), "flip_nodes": 0,
                     "collections": [c.name for c in obj.users_collection],
                     "modifiers": [m.type for m in obj.modifiers if m.type != "ARMATURE"],
                     "vertex0": list(obj.data.vertices[0].co)}
            for slot in obj.material_slots:
                if slot.material and slot.material.node_tree:
                    facts["flip_nodes"] += sum(1 for n in slot.material.node_tree.nodes
                                               if n.label == blender_io.FLIP_NODE_LABEL)
            rows.append(facts)
        report.setdefault("first_facts", rows)
        report["facts"] = rows
    elif kind == "pump":
        report.setdefault("pumped", []).append(state["session"].pump())
    elif kind == "send":
        from cdmw_blender_bridge.session import SendRefused

        try:
            message = state["session"].send_return(action.get("route", "edit"),
                                                   include_textures=action.get("include_textures", False))
            report.setdefault("sent", []).append({"seq": message["seq"], "route": message["body"]["route"]})
        except SendRefused as exc:
            if not action.get("expect_refused"):
                raise
            report.setdefault("refused", []).append(exc.summary)
    elif kind == "inject_package":
        # Stands in for CDMW publishing a newer package while Blender is open.
        from cdmw_blender_bridge.core import mailbox as core_mailbox, protocol as core_protocol

        cdmw_side = core_mailbox.Mailbox(state["session"].root, state["link_id"], outbox=core_protocol.TO_BLENDER,
                                         inbox=core_protocol.TO_CDMW)
        cdmw_side.send("package_ready", json.loads(Path(action["body"]).read_text(encoding="utf-8")))
    elif kind == "goodbye":
        state["session"].goodbye()
    else:
        raise ValueError(kind)
    report["steps"].append(kind)


state = {}
try:
    from cdmw_blender_bridge import blender_io

    bpy.ops.wm.read_factory_settings(use_empty=True)
    report["blender"] = bpy.app.version_string
    report["missing_options"] = blender_io.option_report()["missing"]
    if job.get("link_root"):
        from cdmw_blender_bridge import session as bridge_session

        state["session"] = bridge_session.open_link(job["link_root"], job["link_id"])
        state["link_id"] = job["link_id"]
        report["pumped"] = [state["session"].pump()]
        state["package"] = state["session"].package
        report["session_state"] = state["session"].state
    else:
        package_path = Path(job["package"])
        package = json.loads(package_path.read_text(encoding="utf-8"))
        state.update(package=package, link_id=job.get("link_id", "Test-00000000"))
        for asset in package["assets"]:
            blender_io.load_asset(package_path.parent / asset["glb"], package, asset, link_id=state["link_id"],
                                  generation=int(package["generation"]))
        if package.get("reference"):
            blender_io.load_reference(package_path.parent / package["reference"])
    for action in job.get("actions", []):
        act(action)
    report["ok"] = True
except Exception:  # noqa: BLE001 - the report carries the failure to pytest
    report["ok"] = False
    report["error"] = traceback.format_exc()
write_report()
if not report["ok"]:
    sys.exit(31)
