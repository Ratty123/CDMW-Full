"""The CDMW N-panel and its operators.

Every geometry-changing operator is registered with `UNDO`, so each
Auto-Fix click is one Undo step. Nothing here saves Blender preferences.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty

from . import autofix, blender_io, poses, session
from .core import checks, registry
from .i18n import tr

_workspace: Path | None = None
_last_checks: dict[str, dict] = {}


def remember_workspace(bridge_root: Path) -> None:
    """Remember, for this Blender run only, which CDMW bridge folder launched us."""

    global _workspace
    _workspace = Path(bridge_root)


def bridge_root() -> Path | None:
    if _workspace is not None:
        return _workspace
    home = Path(__file__).with_name("cdmw_home.json")
    try:
        root = Path(json.loads(home.read_text(encoding="utf-8"))["bridge_root"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return root if root.is_dir() else None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def ensure_timer() -> None:
    if not bpy.app.timers.is_registered(session.pump_all):
        bpy.app.timers.register(session.pump_all, first_interval=0.25, persistent=True)


def _current() -> session.BridgeSession | None:
    sessions = session.active_sessions()
    return sessions[0] if sessions else None


# -- operators ------------------------------------------------------------------

class CDMW_OT_connect(bpy.types.Operator):
    bl_idname = "cdmw.bridge_connect"
    bl_label = "Connect"
    bl_description = "Join this open CDMW link"
    link_id: StringProperty()

    def execute(self, context):
        root = bridge_root()
        if root is None:
            self.report({"ERROR"}, tr("CDMW's bridge folder is unknown. Start Edit in Blender from CDMW once."))
            return {"CANCELLED"}
        session.open_link(root / self.link_id, self.link_id)
        ensure_timer()
        return {"FINISHED"}


class CDMW_OT_disconnect(bpy.types.Operator):
    bl_idname = "cdmw.bridge_disconnect"
    bl_label = "Disconnect"
    bl_description = "Leave the CDMW link; the objects stay in this scene"

    def execute(self, context):
        current = _current()
        if current is not None:
            current.goodbye("user")
        return {"FINISHED"}


class CDMW_OT_check(bpy.types.Operator):
    bl_idname = "cdmw.bridge_check"
    bl_label = "Check"
    bl_description = "Run CDMW's Send checks without sending"
    route: EnumProperty(items=[("edit", "Edit", ""), ("replacement", "Replacement", ""), ("new_item", "New Item", "")])

    def execute(self, context):
        current = _current()
        if current is None:
            return {"CANCELLED"}
        _last_checks[current.link_id] = current.check(self.route)
        return {"FINISHED"}


class CDMW_OT_send(bpy.types.Operator):
    bl_idname = "cdmw.bridge_send"
    bl_label = "Send to CDMW"
    bl_description = "Verify and send the CDMW objects back"
    route: EnumProperty(items=[("edit", "Edit", ""), ("replacement", "Replacement", ""), ("new_item", "New Item", "")])
    include_textures: BoolProperty(name="Include modified textures", default=False)

    def execute(self, context):
        current = _current()
        if current is None:
            self.report({"ERROR"}, tr("Not connected to CDMW."))
            return {"CANCELLED"}
        try:
            current.send_return(self.route, include_textures=self.include_textures)
        except session.SendRefused as exc:
            _last_checks[current.link_id] = exc.summary
            self.report({"WARNING"}, tr("Send is blocked: fix the checks in the CDMW panel."))
            return {"CANCELLED"}
        _last_checks.pop(current.link_id, None)
        self.report({"INFO"}, tr("Sent to CDMW. Review it there."))
        return {"FINISHED"}


class CDMW_OT_autofix(bpy.types.Operator):
    bl_idname = "cdmw.bridge_autofix"
    bl_label = "Auto-Fix"
    bl_description = "Fix this check on every CDMW object; one Undo step"
    bl_options = {"REGISTER", "UNDO"}
    fixer: EnumProperty(items=[(name, name.replace("_", " ").title(), "") for name in autofix.FIXERS])

    def invoke(self, context, event):
        if self.fixer in autofix.CONFIRM_FIXERS:
            return context.window_manager.invoke_confirm(self, event)
        return self.execute(context)

    def execute(self, context):
        current = _current()
        if current is None:
            return {"CANCELLED"}
        result = autofix.run_fixer(self.fixer, blender_io.tagged_parts(current.link_id), current.package,
                                   confirmed=True)
        _last_checks[current.link_id] = current.check(_last_checks.get(current.link_id, {}).get("route", "edit"))
        self.report({"INFO"}, tr("Auto-Fix changed {count} items.", count=result["total"]))
        return {"FINISHED"}


class CDMW_OT_select(bpy.types.Operator):
    bl_idname = "cdmw.bridge_select"
    bl_label = "Select"
    bl_description = "Select the vertices this check names"
    part: StringProperty()
    elements: StringProperty()

    def execute(self, context):
        obj = next((o for o in blender_io.tagged_parts() if o.name == self.part or o.get("cdmw_node_name") == self.part),
                   None)
        if obj is None:
            return {"CANCELLED"}
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        for other in context.view_layer.objects:
            other.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        wanted = {int(v) for v in self.elements.split(",") if v.strip().isdigit()}
        for vertex in obj.data.vertices:
            vertex.select = vertex.index in wanted
        bpy.ops.object.mode_set(mode="EDIT")
        return {"FINISHED"}


class CDMW_OT_pose(bpy.types.Operator):
    bl_idname = "cdmw.bridge_pose"
    bl_label = "Test Pose"
    bl_description = "Preview a CDMW Test Pose; Send always exports at Rest"
    bl_options = {"REGISTER", "UNDO"}
    pose: StringProperty()

    def execute(self, context):
        current = _current()
        if current is None:
            return {"CANCELLED"}
        try:
            poses.apply_pose(blender_io.tagged_parts(current.link_id), current.package, self.pose)
        except KeyError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class CDMW_OT_pull_rig(bpy.types.Operator):
    bl_idname = "cdmw.bridge_pull_rig"
    bl_label = "Pull Target Rig & Reference Body from CDMW"
    bl_description = "Bring the game rig and a non-selectable reference body into this scene"
    target: StringProperty()

    def execute(self, context):
        current = _current()
        if current is None:
            self.report({"ERROR"}, tr("Connect to CDMW first."))
            return {"CANCELLED"}
        current.pull_rig(self.target)
        self.report({"INFO"}, tr("Asked CDMW for {target}.", target=self.target))
        return {"FINISHED"}


def _link_targets(link_id: str) -> list[str]:
    root = bridge_root()
    if root is None:
        return []
    for row in registry.read_registry(root):
        if row["link_id"] == link_id:
            return [str(t) for t in row.get("targets") or ()]
    return []


# -- the panel ------------------------------------------------------------------

def _badges(row) -> str:
    badges = []
    if row.get("has_cloth_binding"):
        badges.append(tr("Cloth (keeps {count} weights)", count=checks.max_influences_for(row)))
    elif row.get("skinned"):
        badges.append(tr("Skinned ({count} weights)", count=checks.max_influences_for(row)))
    if row.get("has_jiggle"):
        badges.append(tr("Jiggle"))
    return ", ".join(badges)


class CDMW_PT_bridge(bpy.types.Panel):
    bl_idname = "CDMW_PT_bridge"
    bl_label = "CDMW Bridge"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "CDMW"

    def draw(self, context):
        layout = self.layout
        current = _current()
        if current is None:
            self._draw_links(layout)
            return
        box = layout.box()
        box.label(text=tr("Link: {name}", name=current.link_id))
        box.label(text=tr("State: {state} / {sync}", state=current.state, sync=current.sync))
        if current.last_error:
            box.label(text=current.last_error, icon="ERROR")
        result = current.last_result
        if result:
            box.label(text=tr("Last send: {outcome}", outcome=result.get("outcome", "")))
            for reason in result.get("reasons", [])[:3]:
                box.label(text=str(reason), icon="INFO")
        names = poses.pose_names(current.package)
        if len(names) > 1:
            box = layout.box()
            box.label(text=tr("Test Pose: {pose}", pose=poses.active_pose(blender_io.tagged_parts(current.link_id))))
            grid = box.grid_flow(columns=3, align=True)
            for name in names:
                grid.operator("cdmw.bridge_pose", text=tr(name)).pose = name
        targets = _link_targets(current.link_id)
        if targets:
            box = layout.box()
            box.label(text=tr("Pull Target Rig & Reference Body from CDMW"))
            for target in targets:
                box.operator("cdmw.bridge_pull_rig", text=tr(target)).target = target
            if current.rig:
                box.label(text=tr("Rig: {target}", target=current.rig.get("target")), icon="ARMATURE_DATA")
            box.operator("cdmw.bridge_send", text=tr("Send to Create New Item")).route = "new_item"
        parts = layout.box()
        parts.label(text=tr("Parts"))
        for row in current.package.get("parts", []):
            line = parts.row()
            line.label(text=str(row.get("name")), icon="MESH_DATA")
            badge = _badges(row)
            if badge:
                line.label(text=badge, icon="PHYSICS" if row.get("has_cloth_binding") else "BONE_DATA")
        summary = _last_checks.get(current.link_id)
        if summary:
            checks_box = layout.box()
            checks_box.label(text=tr("Checks ({route})", route=summary.get("route", "")))
            for found in summary.get("findings", [])[:24]:
                line = checks_box.row()
                icon = {"block": "CANCEL", "warn": "ERROR"}.get(found["severity"], "INFO")
                line.label(text=f"{found['code']}: {found['message']}", icon=icon)
                if found.get("elements"):
                    op = line.operator("cdmw.bridge_select", text=tr("Select"))
                    op.part, op.elements = found["part"], ",".join(map(str, found["elements"]))
                if found.get("fixer"):
                    line.operator("cdmw.bridge_autofix", text=tr("Auto-Fix")).fixer = found["fixer"]
        send = layout.column(align=True)
        send.operator("cdmw.bridge_check", text=tr("Check")).route = "edit"
        send.operator("cdmw.bridge_send", text=tr("Send to CDMW")).route = "edit"
        with_textures = send.operator("cdmw.bridge_send", text=tr("Send to CDMW with modified textures"))
        with_textures.route, with_textures.include_textures = "edit", True
        send.operator("cdmw.bridge_send", text=tr("Send as Replacement")).route = "replacement"
        layout.operator("cdmw.bridge_disconnect", text=tr("Disconnect"))

    def _draw_links(self, layout):
        root = bridge_root()
        if root is None:
            layout.label(text=tr("Start Edit in Blender from CDMW to link this Blender."))
            return
        links = registry.live_links(root, _pid_alive)
        if not links:
            layout.label(text=tr("No CDMW links are open."))
        for row in links:
            line = layout.row()
            line.label(text=str(row.get("asset")), icon="LINKED")
            line.operator("cdmw.bridge_connect", text=tr("Connect")).link_id = row["link_id"]


CLASSES = (CDMW_OT_connect, CDMW_OT_disconnect, CDMW_OT_check, CDMW_OT_send, CDMW_OT_autofix, CDMW_OT_select,
           CDMW_OT_pose, CDMW_OT_pull_rig, CDMW_PT_bridge)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    if session.on_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(session.on_depsgraph_update)
    ensure_timer()


def unregister() -> None:
    if session.on_depsgraph_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(session.on_depsgraph_update)
    if bpy.app.timers.is_registered(session.pump_all):
        bpy.app.timers.unregister(session.pump_all)
    for current in session.active_sessions():
        current.goodbye("add-on disabled")
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
