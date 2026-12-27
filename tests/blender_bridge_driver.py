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
    elif kind == "subdivide":
        obj = part(action.get("part", 0), action.get("asset"))
        for other in bpy.context.view_layer.objects:
            other.select_set(other is obj)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.subdivide(number_cuts=action.get("cuts", 1))
        bpy.ops.object.mode_set(mode="OBJECT")
    elif kind == "delete_faces":
        import bmesh

        obj = part(action.get("part", 0), action.get("asset"))
        mesh = bmesh.new()
        mesh.from_mesh(obj.data)
        mesh.faces.ensure_lookup_table()
        bmesh.ops.delete(mesh, geom=[mesh.faces[i] for i in action["faces"]], context="FACES")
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
    elif kind == "pose":
        from cdmw_blender_bridge import poses

        report.setdefault("posed", []).append(
            poses.apply_pose(blender_io.tagged_parts(), state["package"], action["name"]))
    elif kind == "select_part":
        obj = part(action.get("part", 0), action.get("asset"))
        for other in bpy.context.view_layer.objects:
            other.select_set(False)
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        if action.get("edit_mode"):
            bpy.ops.object.mode_set(mode="EDIT")
    elif kind == "pose_state":
        from cdmw_blender_bridge import poses

        parts = blender_io.tagged_parts()
        armature = poses.armatures_of(parts)[0]
        report.setdefault("pose_states", []).append({
            "pose": poses.active_pose(parts), "mode": bpy.context.mode,
            "active": bpy.context.view_layer.objects.active.name if bpy.context.view_layer.objects.active else "",
            "selected": sorted(o.name for o in bpy.context.view_layer.objects if o.select_get()),
            "posed_bones": sum(1 for b in armature.pose.bones
                               if any(abs(b.matrix_basis[r][c] - (1.0 if r == c else 0.0)) > 1e-6
                                      for r in range(4) for c in range(4))),
            "pose_position": armature.data.pose_position})
    elif kind == "mode_state":
        # What Paint Weights in Blender... left open: the mode, the active object and its active group.
        active = bpy.context.view_layer.objects.active
        group = active.vertex_groups.active if active is not None and active.type == "MESH" else None
        report.setdefault("mode_states", []).append({
            "context_mode": bpy.context.mode, "object_mode": active.mode if active is not None else "",
            "active": active.name if active is not None else "",
            "active_is_part": bool(active is not None and "cdmw_part_index" in active.keys()),
            "active_group": group.name if group is not None else "",
            "selected": sorted(o.name for o in bpy.context.view_layer.objects if o.select_get())})
    elif kind == "load_reference":
        blender_io.load_reference(action["path"])
    elif kind == "collections":
        rows = {}
        for collection in bpy.data.collections:
            rows[collection.name] = {"objects": sorted(o.name for o in collection.objects),
                                     "hide_select": bool(collection.hide_select)}
        report["collections"] = rows
        report["dirty"] = state["session"].dirty_assets() if "session" in state else []
    elif kind == "pull_rig":
        import time as _time

        state["session"].pull_rig(action["target"])
        deadline = _time.time() + float(action.get("timeout", 60))
        while _time.time() < deadline and not state["session"].rig and not state["session"].last_error:
            state["session"].pump()
            _time.sleep(0.2)
        report.setdefault("rigs", []).append({"rig": state["session"].rig, "error": state["session"].last_error})
    elif kind == "make_user_model":
        rig = next(o for o in bpy.data.objects if o.type == "ARMATURE" and o.get("cdmw_rig"))
        bone = action.get("bone") or rig.data.bones[0].name
        mesh = bpy.data.meshes.new("Gauntlet")
        mesh.from_pydata([(0, 0, 0), (0.1, 0, 0), (0, 0.1, 0), (0, 0, 0.1)], [], [(0, 1, 2), (0, 2, 3), (0, 3, 1)])
        mesh.update()
        obj = bpy.data.objects.new("Gauntlet", mesh)
        bpy.context.scene.collection.objects.link(obj)
        obj.parent = rig
        obj.modifiers.new("Armature", "ARMATURE").object = rig
        obj.vertex_groups.new(name=bone).add([0, 1, 2, 3], 1.0, "REPLACE")
        for other in bpy.context.view_layer.objects:
            other.select_set(False)
        obj.select_set(True)
    elif kind == "wait_result":
        import time as _time

        deadline = _time.time() + float(action.get("timeout", 60))
        while _time.time() < deadline and not state["session"].last_result:
            state["session"].pump()
            _time.sleep(0.2)
        report["result"] = state["session"].last_result
    elif kind == "resize_textures":
        from cdmw_blender_bridge import textures

        obj = part(action.get("part", 0))
        if action.get("shared"):
            other = obj.copy()
            bpy.context.collection.objects.link(other)
            for key in list(other.keys()):
                if key.startswith("cdmw_"):
                    del other[key]
            state["other"] = other
        count, skipped = textures.resize_selected_textures([obj], action["limit"])
        other = state.get("other")
        report.setdefault("resizes", []).append({
            "count": count, "skipped": skipped,
            "dirty": state["session"].dirty_assets(),
            "selected": list(textures.role_images(obj)["albedo"].size),
            "other": list(textures.role_images(other)["albedo"].size) if other else None,
        })
    elif kind == "paint_role":
        from cdmw_blender_bridge import textures

        image = textures.role_images(part(action.get("part", 0)))[action["role"]]
        width, height = image.size
        image.pixels.foreach_set([c / 255.0 for c in action["rgba"]] * (width * height))
        image.update()
    elif kind == "surface_factors":
        from cdmw_blender_bridge import textures

        obj = part(action.get("part", 0))
        tree = obj.material_slots[0].material.node_tree
        shader = next(n for n in tree.nodes if n.type == "BSDF_PRINCIPLED")
        values = {}
        for name in ("Roughness", "Metallic"):
            node = shader.inputs[name].links[0].from_node
            assert node.type == "MATH" and node.operation == "MULTIPLY"
            scalar = next(entry for entry in node.inputs[:2] if not entry.links)
            if name in action:
                scalar.default_value = action[name]
            values[name] = scalar.default_value
        values["changed"] = textures.has_changed_textures([obj])
        values["dirty"] = state["session"].dirty_assets()
        report.setdefault("factors", []).append(values)
    elif kind == "new_normal_image":
        # A normal map Blender made (a bake): OpenGL, green up, no CDMW mark.
        obj = part(action.get("part", 0))
        tree = obj.material_slots[0].material.node_tree
        image = bpy.data.images.new("Baked Normal", width=4, height=4, alpha=True)
        image.pixels.foreach_set([c / 255.0 for c in action["rgba"]] * 16)
        normal_map = next(n for n in tree.nodes if n.type == "NORMAL_MAP")
        for link in list(normal_map.inputs["Color"].links):
            tree.links.remove(link)
        node = tree.nodes.new("ShaderNodeTexImage")
        node.image = image
        tree.links.new(node.outputs["Color"], normal_map.inputs["Color"])
    elif kind == "image_facts":
        from cdmw_blender_bridge import textures

        rows = {}
        for role, image in textures.role_images(part(action.get("part", 0))).items():
            rows[role] = {"name": image.name, "first": [round(v * 255) for v in image.pixels[:4]],
                          "size": list(image.size)}
        report.setdefault("images", []).append(rows)
        report.setdefault("vertex0", []).append(list(part(action.get("part", 0)).data.vertices[0].co))
    elif kind == "inject_message":
        from cdmw_blender_bridge.core import mailbox as core_mailbox, protocol as core_protocol

        cdmw_side = core_mailbox.Mailbox(state["session"].root, state["link_id"], outbox=core_protocol.TO_BLENDER,
                                         inbox=core_protocol.TO_CDMW)
        body = json.loads(Path(action["body"]).read_text(encoding="utf-8"))
        if action["type"] == "return_result":
            body.setdefault("return_seq", report["sent"][-1]["seq"])
        cdmw_side.send(action["type"], body)
    elif kind == "goodbye":
        state["session"].goodbye()
    elif kind == "rig_display":
        import cdmw_blender_bridge

        cdmw_blender_bridge.register()
        bpy.context.scene.cdmw_bridge.rig_display = action["mode"]
    elif kind == "armature_state":
        from cdmw_blender_bridge import bone_shapes

        report.setdefault("armatures", []).extend(
            {
                "name": o.name,
                "display_type": str(getattr(o.data, "display_type", "")),
                "hide_viewport": bool(o.hide_viewport),
                "connected": bone_shapes.is_connected(o),
            }
            for o in bpy.data.objects
            if o.type == "ARMATURE"
        )
    elif kind == "preview_test":
        import shutil
        from cdmw_blender_bridge import previews
        from cdmw_blender_bridge.core import protocol as core_protocol

        sess = state["session"]
        staged_png = sess.root / "previews" / "thumb.png"
        staged_png.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(action["png"], staged_png)
        ref = core_protocol.file_ref(sess.root, staged_png, role="preview", asset_id="preview")
        previews._state["request_id"] = 41
        stale = previews.on_preview_ready(sess, {"request_id": 40, "ok": True, "files": [ref]})
        changed = previews.on_preview_ready(
            sess,
            {"request_id": 41, "ok": True, "kind": "mesh", "path": "x.pac", "summary": "1 part(s)", "files": [ref]},
        )
        loaded = previews.state()
        col = previews._collection
        col_len = len(col) if col is not None else 0
        img_size = list(next(iter(col.values())).image_size) if col_len else []
        hi_res_size = []
        if action.get("png_512"):
            staged_512 = sess.root / "previews" / "thumb512.png"
            shutil.copy2(action["png_512"], staged_512)
            ref512 = core_protocol.file_ref(sess.root, staged_512, role="preview", asset_id="preview512")
            previews._state["request_id"] = 42
            previews.on_preview_ready(
                sess,
                {"request_id": 42, "ok": True, "kind": "mesh", "path": "x512.pac", "summary": "1 part(s)", "files": [ref512]},
            )
            hi_res_size = list(col[next(reversed(col))].image_size)
        images_left = len(bpy.data.images)
        previews.clear()
        cleared = previews.state()
        report["preview_state"] = {
            "stale": stale,
            "changed": changed,
            "loaded": loaded,
            "collection_len": col_len,
            "image_size": img_size,
            "hi_res_size": hi_res_size,
            "images_left": images_left,
            "background": bool(bpy.app.background),
            "after_clear": cleared,
        }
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
