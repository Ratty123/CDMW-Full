"""The CDMW tab: one list of pieces, what is wrong with the chosen one, and one Send button."""

from __future__ import annotations

import re
from functools import lru_cache

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, IntProperty, StringProperty

from . import blender_io, clipping, originals, pieces, poses, rig_tools, session, ui
from .core import checks, protocol
from .core.names import body_label
from .i18n import TEXT_CONTEXT, tr

#: What the two choices of a finding do, in a word that fits on a button.
_FIX_LABELS = {
    "apply_topology_modifiers": "Apply",
    "remove_topology_modifiers": "Remove",
    "apply_deforming_modifiers": "Apply",
    "remove_deforming_modifiers": "Remove",
    "bake_shape_keys": "Bake",
    "reset_shape_keys": "Discard",
}


# -- text that fits the panel --------------------------------------------------------

@lru_cache(maxsize=256)
def wrap(text: str, width: int, size: int) -> tuple[str, ...]:
    """Break text into lines no wider than `width` pixels, also in languages without spaces."""

    try:
        import blf

        blf.size(0, size)

        def measure(part: str) -> float:
            return blf.dimensions(0, part)[0]

        measure("x")
    except Exception:  # noqa: BLE001 - no font outside a window
        def measure(part: str) -> float:
            return sum(size * (1.0 if ord(letter) > 0x2E80 else 0.56) for letter in part)

    lines: list[str] = []
    for paragraph in str(text).splitlines() or [""]:
        line = ""
        for word in re.findall(r"\S+\s*", paragraph):
            if not line or measure(line + word.rstrip()) <= width:
                line += word
            else:
                lines.append(line.rstrip())
                line = word
            while measure(line.rstrip()) > width and len(line.rstrip()) > 1:
                cut = len(line.rstrip())
                while cut > 1 and measure(line[:cut]) > width:
                    cut -= 1
                lines.append(line[:cut])
                line = line[cut:]
        if line.strip():
            lines.append(line.rstrip())
    return tuple(lines) or ("",)


def draw_text(layout, context, text: str, *, icon: str = "NONE", margin: float = 76.0, width: float = 0.0) -> None:
    """A label that shows all of its text instead of cutting it off.

    `width` is the room in pixels where that is not the sidebar's.
    """

    scale = ui._ui_scale(context)
    width = width or float(getattr(getattr(context, "region", None), "width", 0) or 0) or 300.0 * scale
    points = 11.0
    try:
        points = float(context.preferences.ui_styles[0].widget.points)
    except (AttributeError, IndexError, TypeError):
        pass
    room = max(80, int(width - (margin + (20.0 if icon != "NONE" else 0.0)) * scale))
    column = layout.column(align=True)
    column.scale_y = 0.85
    for number, line in enumerate(wrap(str(text), room, max(6, round(points * scale)))):
        column.label(text=line, icon=icon if number == 0 else ("NONE" if icon == "NONE" else "BLANK1"))


# -- the list ------------------------------------------------------------------------

class CDMWBridgePieceItem(bpy.types.PropertyGroup):
    piece_id: StringProperty()
    label: StringProperty()
    kind: StringProperty()
    state: StringProperty()
    issues: IntProperty()
    hidden: BoolProperty()


class CDMWBridgePieceList(bpy.types.PropertyGroup):
    rows: CollectionProperty(type=CDMWBridgePieceItem)
    index: IntProperty(name=tr("Piece"), description=tr("The piece that is sent, checked and compared"),
                       update=pieces.on_index_changed)


_STATE_ICONS = {"edited": "GREASEPENCIL", "blocked": "ERROR", "unchecked": "QUESTION"}
_KIND_ICONS = {"game": "MESH_DATA", "animation": "ACTION", "model": "OUTLINER_OB_MESH"}


class CDMW_UL_pieces(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0):
        row = layout.row(align=True)
        row.label(text=item.label, icon=_STATE_ICONS.get(item.state) or _KIND_ICONS.get(item.kind, "MESH_DATA"))
        note = row.row()
        note.alignment = "RIGHT"
        if item.state == "blocked":
            note.label(text=tr("{count} to fix", count=item.issues))
        elif item.kind == "model":
            note.label(text=tr("New"))
        elif item.state == "edited":
            note.label(text=tr("Edited"))
        eye = row.operator("cdmw.bridge_piece_visibility", text="", emboss=False,
                           icon="HIDE_ON" if item.hidden else "HIDE_OFF")
        eye.piece_id = item.piece_id


def _row_by_id(piece_id: str):
    return next((row for row in pieces.rows() if row.id == piece_id), None) if piece_id else pieces.selected()


class _PieceOperator:
    bl_options = {"REGISTER", "UNDO"}
    piece_id: StringProperty(default="", options={"HIDDEN", "SKIP_SAVE"})

    def row(self):
        found = _row_by_id(self.piece_id)
        if found is None:
            self.report({"WARNING"}, tr("Choose a piece in the list first."))
        return found


class CDMW_OT_piece_visibility(_PieceOperator, bpy.types.Operator):
    bl_idname = "cdmw.bridge_piece_visibility"
    bl_label = tr("Show or Hide")
    bl_description = tr("Show or hide this piece in the viewport")

    def execute(self, context):
        row = self.row()
        if row is None:
            return {"CANCELLED"}
        hide = not row.hidden
        for obj in row.objects():
            if obj.name in context.view_layer.objects:
                obj.hide_set(hide)
                if not hide:
                    obj.hide_viewport = False
        pieces.refresh(force=True)
        return {"FINISHED"}


class CDMW_OT_piece_select(_PieceOperator, bpy.types.Operator):
    bl_idname = "cdmw.bridge_piece_select"
    bl_label = tr("Select Meshes")
    bl_description = tr("Select every mesh of this piece in the viewport")

    def execute(self, context):
        row = self.row()
        if row is None:
            return {"CANCELLED"}
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        return {"FINISHED"} if pieces.select(row) else {"CANCELLED"}


class CDMW_OT_piece_check(_PieceOperator, bpy.types.Operator):
    bl_idname = "cdmw.bridge_piece_check"
    bl_label = tr("Check Now")
    bl_description = tr("Look for problems in this piece again")
    bl_options = {"REGISTER"}

    def execute(self, context):
        row = self.row()
        if row is None:
            return {"CANCELLED"}
        with blender_io.paused_editing():
            report = pieces.check(row)
        pieces.refresh(force=True)
        found = list(report.get("issues") or ())
        if found:
            self.report({"WARNING"}, checks.plain_explanation(found[0], translate=tr))
        else:
            self.report({"INFO"}, tr("No problems found."))
        return {"FINISHED"}


class CDMW_OT_piece_add_meshes(_PieceOperator, bpy.types.Operator):
    bl_idname = "cdmw.bridge_piece_add_meshes"
    bl_label = tr("Add Selected Meshes to This Piece")
    bl_description = tr("Send the selected meshes together with this piece, as part of it")

    def execute(self, context):
        row = self.row()
        if row is None or row.kind != "game":
            return {"CANCELLED"}
        parts = row.objects(extras=False)
        mine = [obj for obj in context.selected_objects if obj.type == "MESH" and "cdmw_part_index" not in obj.keys()
                and not obj.get("cdmw_reference")]
        if not mine or not parts:
            self.report({"WARNING"}, tr("Select the meshes you want to add first."))
            return {"CANCELLED"}
        home = next(iter(parts[0].users_collection), None)
        for obj in mine:
            obj[blender_io.ADDED_TO] = str(parts[0].get("cdmw_asset_id") or row.key)
            if home is not None and obj.name not in home.objects:
                for collection in list(obj.users_collection):
                    collection.objects.unlink(obj)
                home.objects.link(obj)
        pieces.note_changed([obj.name for obj in mine])
        pieces.refresh(force=True)
        self.report({"INFO"}, tr("Added {count} meshes to {name}.", count=len(mine), name=row.label))
        return {"FINISHED"}


class CDMW_OT_piece_remove(_PieceOperator, bpy.types.Operator):
    bl_idname = "cdmw.bridge_piece_remove"
    bl_label = tr("Remove from Scene")
    bl_translation_context = TEXT_CONTEXT
    bl_description = tr("Take this game piece out of the scene. Your own meshes stay")

    def execute(self, context):
        row = self.row()
        if row is None or row.kind == "model":
            return {"CANCELLED"}
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        label = row.label
        if row.kind == "animation":
            blender_io.take_off_clip(row.objects(extras=False))
            current = session.get_session(row.link_id)
            if current is not None:
                current.active_animation = {}
        else:
            originals.hide(row.key)
            blender_io.remove_objects(row.objects(extras=False))
        pieces.refresh(force=True)
        self.report({"INFO"}, tr("Removed {name}.", name=label))
        return {"FINISHED"}


class CDMW_OT_compare(_PieceOperator, bpy.types.Operator):
    bl_idname = "cdmw.bridge_compare"
    bl_label = tr("Show Original")
    bl_description = tr("Draw the untouched piece in see-through blue on top of yours")

    def execute(self, context):
        row = self.row()
        if row is None:
            return {"CANCELLED"}
        if originals.ghosts(row.key):
            originals.hide(row.key)
            return {"FINISHED"}
        if not originals.show(row.objects(extras=False), row.key):
            self.report({"WARNING"}, tr("This piece came from an older version and has no original to show."))
            return {"CANCELLED"}
        return {"FINISHED"}


class CDMW_OT_restore_original(_PieceOperator, bpy.types.Operator):
    bl_idname = "cdmw.bridge_restore_original"
    bl_label = tr("Go Back to Original")
    bl_description = tr("Undo every change to the shape, weights and position of this piece. Painted textures stay")

    def execute(self, context):
        row = self.row()
        if row is None:
            return {"CANCELLED"}
        with blender_io.paused_editing():
            count = originals.revert(row.objects(extras=False))
        if not count:
            self.report({"WARNING"}, tr("This piece came from an older version and has no original to show."))
            return {"CANCELLED"}
        pieces.note_changed(None)
        self.report({"INFO"}, tr("{name} is back to how it came from the game.", name=row.label))
        return {"FINISHED"}


class CDMW_OT_clipping(bpy.types.Operator):
    bl_idname = "cdmw.bridge_clipping"
    bl_label = tr("Show Body Clipping")
    bl_description = tr("Mark every place where the body comes through the clothes, and keep the marks up to date")

    def execute(self, context):
        if clipping.is_on():
            clipping.turn_off()
        elif clipping.bodies():
            clipping.turn_on()
        else:
            self.report({"WARNING"}, tr("Add Kliff, Damiane or Oongka to see where their body comes through."))
            return {"CANCELLED"}
        return {"FINISHED"}


class CDMW_OT_clipping_poses(bpy.types.Operator):
    bl_idname = "cdmw.bridge_clipping_poses"
    bl_label = tr("Check Every Test Pose")
    bl_description = tr("Count where the body comes through in each test pose. Your own pose comes back afterwards")

    @classmethod
    def poll(cls, context):
        return clipping.is_on() and context.mode == "OBJECT"

    def execute(self, context):
        source = ui._edit() or ui._hub()
        if source is None:
            return {"CANCELLED"}
        clipping.check_poses(blender_io.tagged_parts(source.link_id), source.package)
        session._tag_redraw()
        return {"FINISHED"}


class CDMW_MT_piece(bpy.types.Menu):
    bl_idname = "CDMW_MT_piece"
    bl_label = tr("Piece")

    def draw(self, context):
        layout = self.layout
        row = pieces.selected()
        if row is None:
            return
        layout.operator("cdmw.bridge_piece_select", text=tr("Select Meshes"), icon="RESTRICT_SELECT_OFF")
        layout.operator("cdmw.bridge_piece_check", text=tr("Check Now"), icon="VIEWZOOM")
        if row.kind == "game":
            layout.operator("cdmw.bridge_piece_add_meshes", text=tr("Add Selected Meshes to This Piece"), icon="ADD")
            layout.separator()
            layout.operator("cdmw.bridge_restore_original", text=tr("Go Back to Original"), icon="LOOP_BACK")
        if row.kind != "model":
            layout.operator("cdmw.bridge_piece_remove", text=tr("Remove from Scene"), icon="TRASH")


# -- problems and progress --------------------------------------------------------------

def _session_operator(layout, name: str, current, **options):
    button = layout.operator(name, **options)
    button.link_id = current.link_id
    return button


class _LinkOperator:
    link_id: StringProperty(default="", options={"HIDDEN", "SKIP_SAVE"})

    def link(self):
        return session.get_session(self.link_id) or ui._hub() or ui._current()


class CDMW_OT_retry(_LinkOperator, bpy.types.Operator):
    bl_idname = "cdmw.bridge_retry"
    bl_label = tr("Try Again")
    bl_description = tr("Ask CDMW again for what failed")

    def execute(self, context):
        current = self.link()
        return {"FINISHED"} if current is not None and current.retry_failed() else {"CANCELLED"}


class CDMW_OT_copy_details(_LinkOperator, bpy.types.Operator):
    bl_idname = "cdmw.bridge_copy_details"
    bl_label = tr("Copy Details")
    bl_description = tr("Copy the full message, to paste it into a bug report")

    def execute(self, context):
        current = self.link()
        if current is None:
            return {"CANCELLED"}
        context.window_manager.clipboard = current.error_details()
        self.report({"INFO"}, tr("Copied."))
        return {"FINISHED"}


class CDMW_OT_dismiss(_LinkOperator, bpy.types.Operator):
    bl_idname = "cdmw.bridge_dismiss"
    bl_label = tr("Dismiss")
    bl_description = tr("Hide this message")
    what: EnumProperty(items=[("error", "", ""), ("notice", "", ""), ("result", "", ""),
                              ("export", "", "")])

    def execute(self, context):
        current = self.link()
        if current is None:
            return {"CANCELLED"}
        if self.what == "error":
            current.dismiss_error()
        elif self.what == "notice":
            current.notice = ""
        elif self.what == "export":
            current.last_export_result = {}
        else:
            current.last_result = {}
        return {"FINISHED"}


def _draw_problem(layout, context, current) -> None:
    if current.last_error:
        box = layout.box().column(align=True)
        top = box.row(align=True)
        text = top.column(align=True)
        text.alert = True
        draw_text(text, context, current.last_error, icon="ERROR", margin=98.0)
        _session_operator(top, "cdmw.bridge_dismiss", current, text="", icon="X", emboss=False).what = "error"
        row = box.row(align=True)
        if current.state == "faulted":
            _session_operator(row, "cdmw.bridge_connect", current, text=tr("Reconnect"), icon="FILE_REFRESH")
        elif current.failed_pulls:
            _session_operator(row, "cdmw.bridge_retry", current, text=tr("Try Again"), icon="FILE_REFRESH")
        _session_operator(row, "cdmw.bridge_copy_details", current, text=tr("Copy Details"), icon="COPYDOWN")
    if current.notice:
        top = layout.box().row(align=True)
        draw_text(top.column(align=True), context, current.notice, icon="INFO", margin=98.0)
        _session_operator(top, "cdmw.bridge_dismiss", current, text="", icon="X", emboss=False).what = "notice"


def draw_progress(layout, hub) -> None:
    """What is being added right now, how far it is, and a way to stop."""

    if hub is None or not hasattr(hub, "batch_status"):
        return
    status = hub.batch_status()
    if status.get("stopping") and not hub._pull_queue:
        layout.label(text=tr("Stopping..."), icon="TIME")
        return
    if not status.get("active"):
        return
    total = max(1, int(status["total"]))
    number = min(int(status.get("done", 0)) + 1, total)
    name = str(status.get("current_label") or "")
    box = layout.box().column(align=True)
    if total > 1:
        box.label(text=tr("Adding {number} of {total}: {name}", number=number, total=total, name=name), icon="IMPORT")
        row = box.row(align=True)
        if hasattr(row, "progress"):
            row.progress(factor=(number - 1) / total, text=f"{number - 1}/{total}")
    else:
        row = box.row(align=True)
        row.label(text=tr("Adding {name}...", name=name), icon="IMPORT")
    row.operator("cdmw.bridge_cancel_batch", text="", icon="X")


def _is_good(result) -> bool:
    return bool(result.get("ok")) or result.get("outcome") == "applied"


def _result_lines(result) -> list[tuple[str, str]]:
    good = _is_good(result)
    lines = [(str(result["message"]), "CHECKMARK" if good else "ERROR")] if result.get("message") else []
    lines += [(str(line), "ERROR") for line in result.get("warnings") or ()]
    # CDMW puts its code for the reason in front, which only helps in a bug report.
    lines += [(re.sub(r"^[A-Z][A-Z_]+: ", "", str(line)), "CHECKMARK" if good else "INFO")
              for line in result.get("reasons") or ()]
    if not lines and good:
        lines.append((tr("CDMW took your changes."), "CHECKMARK"))
    return lines


def _draw_result(layout, context, current, row) -> None:
    """What became of the last file and the last send, with the piece it is about."""

    if current.export_pending:
        layout.label(text=tr("CDMW is writing the file..."), icon="TIME")
    if {"", row.key} & set(current.waiting_for.values()):
        layout.label(text=tr("Sent. Review it in CDMW."), icon="TIME")
    for what, result, piece in (("export", current.last_export_result, current.export_asset_id),
                                ("result", current.last_result, str(current.last_result.get("piece") or ""))):
        lines = _result_lines(result) if result else []
        other = piece not in ("", row.key)
        if not lines or (other and _is_good(result)):
            continue
        box = layout.box()
        top = box.row(align=True)
        text = top.column(align=True)
        if other:
            # Something went wrong with a piece that is not the chosen one.
            text.label(text=next((found.label for found in pieces.rows() if found.key == piece), piece))
        for line, icon in lines[:8]:
            draw_text(text, context, line, icon=icon, margin=98.0)
        _session_operator(top, "cdmw.bridge_dismiss", current, text="", icon="X", emboss=False).what = what


# -- panels -------------------------------------------------------------------------------

class _Tab:
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "CDMW"


class _SubPanel(_Tab):
    bl_parent_id = "CDMW_PT_bridge"
    bl_options = {"DEFAULT_CLOSED"}


def _draw_header(layout, context, hub, current) -> bool:
    """The connection line. Returns whether CDMW is there to work with."""

    ready = current is not None and current.state == "connected"
    stopped = current is not None and current.state == "faulted"
    starting = not stopped and (current is not None or session.is_daemon_starting())
    apart = session.is_user_disconnected() or session.is_used_elsewhere()
    row = layout.row(align=True)
    if ready:
        row.label(text=tr("Connected to CDMW"), icon="CHECKMARK")
    elif stopped:
        row.label(text=tr("The connection to CDMW stopped"), icon="ERROR")
    elif starting:
        row.label(text=tr("Starting CDMW..."), icon="SORTTIME")
    elif session.is_user_disconnected():
        row.label(text=tr("Disconnected from CDMW"), icon="UNLINKED")
    elif session.is_used_elsewhere():
        row.label(text=tr("CDMW is connected to another Blender"), icon="UNLINKED")
    else:
        row.label(text=tr("CDMW is not running"), icon="UNLINKED")
    row.popover(panel="CDMW_PT_settings_popover", text="", icon="PREFERENCES")
    if current is None and session.cut_off_message():
        warning = layout.column(align=True)
        warning.alert = True
        draw_text(warning, context, session.cut_off_message(), icon="ERROR")
    if current is None and not starting:
        if apart:
            text = tr("Connect") if session.is_user_disconnected() else tr("Use CDMW Here")
            layout.operator("cdmw.bridge_connect", text=text, icon="LINKED")
        elif ui.cdmw_launch_config() is not None:
            draw_text(layout, context, tr("Start CDMW to add pieces and send them back."))
            start = layout.row()
            start.scale_y = 1.5
            start.operator("cdmw.bridge_launch_cdmw", text=tr("Start CDMW"), icon="PLAY")
        else:
            draw_text(layout, context, tr("CDMW launch path is unknown. Run Install / Update Bridge in CDMW once."))
            layout.operator("cdmw.bridge_connect", text=tr("Connect"), icon="FILE_REFRESH")
    if hub is not None and hub.state == "connected" and not hub.archives_loaded:
        text = (tr("CDMW is loading the game files...") if hub.game_root
                else tr("Set your Game Folder in Settings to browse archives."))
        draw_text(layout, context, text, icon="INFO")
    bundled = str(getattr(hub, "bundled_addon_version", "") or "")
    if bundled and _version(bundled) > _version(protocol.ADDON_VERSION):
        draw_text(layout, context, tr("Bridge update available in CDMW (v{version}).", version=bundled),
                  icon="INFO")
    return ready


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text))


def _draw_add(layout, hub) -> None:
    column = layout.column(align=True)
    column.enabled = hub is not None and hub.state == "connected"
    row = column.row(align=True)
    row.scale_y = 1.4
    row.operator("cdmw.bridge_import_popup", text=tr("Add from Game..."), icon="VIEWZOOM")
    row.operator("cdmw.bridge_import_local", text="", icon="FILE_FOLDER")
    targets = [t for t in ui._link_targets(hub.link_id) if t != "open_asset"] if hub is not None else []
    for start in range(0, min(len(targets), 6), 3):
        row = column.row(align=True)
        for target in targets[start:start + 3]:
            row.operator("cdmw.bridge_pull_rig", text=tr(body_label(target))).target = target


def _draw_finding(layout, context, found, row) -> None:
    current, target_id = row.session, row.target
    column = layout.column(align=True)
    blocks = found.get("severity") == checks.BLOCK
    # Naming the mesh only helps when the piece has several.
    shown = found if len(row.parts) + len(row.extras) > 1 else {**found, "part": ""}
    draw_text(column, context, checks.plain_explanation(shown, translate=tr), icon="ERROR" if blocks else "INFO")
    fixer = str(found.get("fixer") or "")
    choices = [name for name in (fixer, checks.DISCARDING_FIXERS.get(fixer, "")) if name]
    if not choices and not found.get("elements"):
        return
    buttons = column.row(align=True)
    for name in choices:
        button = buttons.operator("cdmw.bridge_autofix", text=tr(_FIX_LABELS.get(name, "Fix")))
        button.fixer, button.link_id, button.target_asset_id = name, current.link_id, target_id
    if found.get("elements"):
        button = buttons.operator("cdmw.bridge_select", text=tr("Show Me") if not choices else "",
                              icon="RESTRICT_SELECT_OFF")
        button.part, button.elements = found["part"], ",".join(map(str, found["elements"]))
        button.link_id, button.target_asset_id = current.link_id, target_id
        button.use_vertex_ids = str(found.get("code") or "") in {"HARD_EDGE", "UV_SEAM_ADDED"}


def _draw_piece(layout, context, row, item) -> None:
    report = pieces.report_for(row)
    box = layout.box().column()
    top = box.row(align=True)
    top.label(text=row.label, icon=_KIND_ICONS.get(row.kind, "MESH_DATA"))
    top.menu("CDMW_MT_piece", text="", icon="DOWNARROW_HLT")
    issues = list(report.get("issues") or ())
    for found in issues[:8]:
        _draw_finding(box, context, found, row)
    if len(issues) > 8:
        box.label(text=tr("And {count} more.", count=len(issues) - 8))
    if report.get("extra_count"):
        draw_text(box, context, tr("Includes {count} added meshes.", count=int(report["extra_count"])),
                  icon="OUTLINER_OB_MESH")
    if report.get("kitbash_donors"):
        draw_text(box, context, tr("Uses materials from {donors}. Send it to CDMW to keep them.",
                                   donors=", ".join(report["kitbash_donors"][:3])), icon="MATERIAL")
    if report.get("baked_preview_warnings"):
        draw_text(box, context, tr("Painted over a baked preview texture (flattens layered dye shader if re-imported)."),
                  icon="ERROR")
    if item.state == "unchecked":
        box.operator("cdmw.bridge_piece_check", text=tr("Check Now"), icon="VIEWZOOM")
    elif not issues:
        if row.kind == "model":
            text = tr("Send it to CDMW to make a new item.")
        elif row.kind == "animation":
            text = tr("Animation, ready to send")
        elif item.state == "edited":
            text = tr("Edited, ready to send")
        else:
            text = tr("Not changed yet")
        draw_text(box, context, text, icon="CHECKMARK" if item.state == "edited" else "NONE")


def _draw_send(layout, context, row, ready: bool) -> None:
    current = row.session
    state = getattr(context.scene, "cdmw_bridge", None)
    column = layout.column(align=True)
    column.enabled = ready
    send = column.row()
    send.scale_y = 1.5
    button = send.operator("cdmw.bridge_send", text=tr("Send to CDMW"), icon="SCREEN_BACK")
    button.route = {"model": "new_item", "animation": "animation"}.get(row.kind, "auto")
    button.link_id, button.target_asset_id = current.link_id, row.target
    button.include_textures = bool(state.include_textures) if state is not None else False
    if current.link_kind == "hub" and row.kind != "model":
        both = column.row(align=True)
        for name, label, icon in (("cdmw.bridge_export_dmm_mod", tr("Build Mod..."), "PACKAGE"),
                                  ("cdmw.bridge_export_game_file", tr("Game File..."), "EXPORT")):
            button = both.operator(name, text=label, icon=icon)
            button.link_id, button.target_asset_id = current.link_id, row.target
        if current.live_link_available:
            column.operator("cdmw.bridge_live_preview", text=tr("Preview in Game"), icon="PLAY")
    elif row.kind != "model":
        draw_text(column, context, tr("Your mod is built in CDMW after you send this back."), icon="INFO")


class CDMW_PT_bridge(_Tab, bpy.types.Panel):
    bl_idname = "CDMW_PT_bridge"
    bl_label = tr("Crimson Desert (Experimental)")

    def draw(self, context):
        layout = self.layout
        hub = ui._hub()
        current = hub or ui._current()
        ready = _draw_header(layout, context, hub, current)
        for link in session.active_sessions():
            _draw_problem(layout, context, link)
        _draw_add(layout, hub)
        draw_progress(layout, hub)

        state = pieces.list_state()
        row = pieces.selected()
        busy = hub is not None and hub.pull_pending
        if not busy and (state is None or not any(found.kind != "model" for found in pieces.rows())):
            box = layout.box()
            draw_text(box, context, tr("Nothing from the game yet. Add a piece, or load a whole character to work "
                                       "around."), margin=64.0)
        if state is None or not len(state.rows):
            return
        layout.label(text=tr("In This Scene"))
        layout.template_list("CDMW_UL_pieces", "", state, "rows", state, "index", rows=min(8, max(3, len(state.rows))))
        if row is None or row.session is None:
            return
        _draw_piece(layout, context, row, state.rows[state.index])
        _draw_send(layout, context, row, ready)
        _draw_result(layout, context, row.session, row)


class CDMW_MT_pose(bpy.types.Menu):
    bl_idname = "CDMW_MT_pose"
    bl_label = tr("Test Poses")

    def draw(self, context):
        current = ui._edit() or ui._hub()
        if current is None:
            return
        for name in poses.pose_names(current.package):
            button = self.layout.operator("cdmw.bridge_pose", text=tr(name))
            button.pose, button.link_id = name, current.link_id


def _object_name(obj) -> str:
    """The name of the piece an object belongs to, or its own."""

    asset = str(obj.get("cdmw_asset_id") or "")
    return next((row.label for row in pieces.rows() if asset and row.key == asset), "") or obj.name


class CDMW_PT_rig(_SubPanel, bpy.types.Panel):
    bl_idname = "CDMW_PT_rig"
    bl_label = tr("Rig & Weights")
    bl_translation_context = TEXT_CONTEXT

    def draw(self, context):
        layout = self.layout
        state = getattr(context.scene, "cdmw_bridge", None)
        chosen = rig_tools.selected_meshes(context)
        armature = rig_tools.find_target_armature(context, chosen)
        current = ui._resolve_session()
        top = layout.row(align=True)
        if armature is None:
            top.label(text=tr("No rig in the scene"), icon="ARMATURE_DATA")
        else:
            hidden = bool(armature.hide_viewport or armature.hide_get())
            top.label(text=armature.name, icon="ARMATURE_DATA")
            top.operator("cdmw.bridge_rig_display", text="", icon="HIDE_ON" if hidden else "HIDE_OFF").mode = "toggle_hide"

        picked = getattr(state, "weight_donor", None)
        targets, donor = rig_tools.weight_transfer_pair(context, picked=picked)
        box = layout.box().column(align=True)
        box.label(text=tr("Copy weights from"))
        if state is not None:
            box.prop(state, "weight_donor", text="", icon="MESH_DATA")
        if picked is None and donor is not None:
            draw_text(box, context, tr("Using {name}", name=_object_name(donor)))
        elif donor is None and targets:
            draw_text(box, context, tr("Pick a mesh, or add Kliff, Damiane or Oongka to use their body."))
        copy = box.row(align=True)
        copy.enabled = bool(targets) and donor is not None
        if len(targets) == 1:
            label = tr("Copy to {name}", name=_object_name(targets[0]))
        elif targets:
            label = tr("Copy to {count} meshes", count=len(targets))
        else:
            label = tr("Select a mesh first.")
        copy.operator("cdmw.bridge_transfer_weights", text=label, icon="MOD_DATA_TRANSFER")

        column = layout.column(align=True)
        limits = rig_tools.influence_caps(chosen, current.package if current is not None else {})
        row = column.row(align=True)
        row.operator("cdmw.bridge_auto_bind", text=tr("Auto-Bind"))
        row.operator("cdmw.bridge_clean_weights", text=tr("Clean Up")).max_influences = max(limits)
        row = column.row(align=True)
        row.operator("cdmw.bridge_mirror_weights", text=tr("Mirror L to R")).direction = "L_TO_R"
        row.operator("cdmw.bridge_mirror_weights", text=tr("Mirror R to L")).direction = "R_TO_L"

        source = ui._edit() or ui._hub()
        if source is not None and len(poses.pose_names(source.package)) > 1:
            pose = poses.active_pose(blender_io.tagged_parts(source.link_id))
            row = layout.row(align=True)
            row.menu("CDMW_MT_pose", text=tr("Pose: {pose}", pose=tr(pose)), icon="POSE_HLT")
            back = row.operator("cdmw.bridge_pose", text="", icon="LOOP_BACK")
            back.pose, back.link_id = "Rest", source.link_id


class CDMW_PT_fit(_SubPanel, bpy.types.Panel):
    bl_idname = "CDMW_PT_fit"
    bl_label = tr("Compare & Fit")
    bl_translation_context = TEXT_CONTEXT

    def draw(self, context):
        layout = self.layout
        row = pieces.selected()
        if row is None or row.kind != "game":
            draw_text(layout, context, tr("Choose a game piece in the list to compare it."))
        else:
            shown = bool(originals.ghosts(row.key))
            column = layout.column(align=True)
            column.operator("cdmw.bridge_compare", text=tr("Show Original"), icon="XRAY", depress=shown)
            if shown:
                draw_text(column, context, _difference_text(row))
            column.operator("cdmw.bridge_restore_original", text=tr("Go Back to Original"), icon="LOOP_BACK")
        self.draw_clipping(layout, context)

    def draw_clipping(self, layout, context):
        column = layout.column(align=True)
        ready = bool(clipping.bodies())
        button = column.row(align=True)
        button.enabled = ready or clipping.is_on()
        button.operator("cdmw.bridge_clipping", text=tr("Show Body Clipping"), icon="MOD_CLOTH",
                        depress=clipping.is_on())
        if not ready:
            draw_text(column, context, tr("Add Kliff, Damiane or Oongka to see where their body comes through."))
            return
        found = clipping.result()
        if not clipping.is_on() or found is None:
            return
        if found.count:
            draw_text(column, context, tr("{count} points of the body come through, in red.",
                                          count=f"{found.count:,}"))
            labels = {row.key: row.label for row in pieces.rows()}
            for key, count in found.by_piece.most_common(3):
                line = column.row(align=True)
                line.label(text=labels.get(key, key), icon="DOT")
                number = line.row(align=True)
                number.alignment = "RIGHT"
                number.label(text=f"{count:,}")
        else:
            text = tr("Your changes let nothing through.") if found.before else tr("Nothing comes through.")
            draw_text(column, context, text, icon="CHECKMARK")
        if found.before:
            draw_text(column, context, tr("{count} more come through the untouched pieces as well, in yellow.",
                                          count=f"{len(found.before):,}"))
        source = ui._edit() or ui._hub()
        if source is None or len(poses.pose_names(source.package)) < 2:
            return
        column = layout.column(align=True)
        column.operator("cdmw.bridge_clipping_poses", text=tr("Check Every Test Pose"), icon="POSE_HLT")
        now = poses.active_pose(blender_io.tagged_parts(source.link_id))
        for name, count in clipping.pose_counts().items():
            text = tr("{pose}: {count} points", pose=tr(name), count=f"{count:,}")
            line = column.operator("cdmw.bridge_pose", text=text, depress=name == now,
                                   icon="ERROR" if count else "CHECKMARK")
            line.pose, line.link_id = name, source.link_id


def _difference_text(row) -> str:
    found = originals.difference(row.objects(extras=False))
    if found["triangles"] != found["original_triangles"]:
        return tr("{now} triangles, {before} in the original.", now=f"{found['triangles']:,}",
                  before=f"{found['original_triangles']:,}")
    if not found["moved"]:
        return tr("Same shape as the original.")
    return tr("{count} points moved, up to {distance} cm.", count=f"{found['moved']:,}",
              distance=f"{found['largest_move'] * 100:.1f}")


class CDMW_PT_textures(_SubPanel, bpy.types.Panel):
    bl_idname = "CDMW_PT_textures"
    bl_label = tr("Textures")
    bl_translation_context = TEXT_CONTEXT

    def draw(self, context):
        layout = self.layout
        state = getattr(context.scene, "cdmw_bridge", None)
        if state is None:
            return
        layout.prop(state, "load_textures", text=tr("Load textures with pieces"))
        layout.prop(state, "include_textures", text=tr("Send changed textures"))
        layout.operator("cdmw.bridge_resize_textures", text=tr("Resize Textures..."), icon="IMAGE_DATA")


CLASSES = (
    CDMWBridgePieceItem,
    CDMWBridgePieceList,
    CDMW_UL_pieces,
    CDMW_OT_piece_visibility,
    CDMW_OT_piece_select,
    CDMW_OT_piece_check,
    CDMW_OT_piece_add_meshes,
    CDMW_OT_piece_remove,
    CDMW_OT_compare,
    CDMW_OT_restore_original,
    CDMW_OT_clipping,
    CDMW_OT_clipping_poses,
    CDMW_OT_retry,
    CDMW_OT_copy_details,
    CDMW_OT_dismiss,
    CDMW_MT_piece,
    CDMW_MT_pose,
    CDMW_PT_bridge,
    CDMW_PT_rig,
    CDMW_PT_fit,
    CDMW_PT_textures,
)
