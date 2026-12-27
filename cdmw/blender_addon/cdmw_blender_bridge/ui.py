"""Crimson Desert Blender Studio (v3): operators, the browse window, Add-on Preferences and File menus.

The CDMW tab itself is in `panel.py`.

Every geometry- or weight-changing operator is registered with `UNDO`.
Zero raw link IDs or internal protocol jargon in the primary artist UI.
"""

from __future__ import annotations

import json
import os
import subprocess
import traceback
from pathlib import Path

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, IntProperty, PointerProperty, StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import autofix, blender_io, clipping, pieces, poses, previews, rig_tools, session
from .core import checks, protocol, registry
from .core.names import SLOT_LABELS, body_label, friendly_name
from .core.textures import TEXTURE_LIMITS, texture_limit
from .i18n import TEXT_CONTEXT, tr

_workspace: Path | None = None
_import_popup_width: int = 0
_suppress_search_updates: bool = False
_suppress_selection_updates: bool = False
_home_payload_cache: tuple[str, int, int, dict] | None = None
_link_targets_cache: tuple[str, int, int, dict[str, list[str]]] | None = None
_TEXTURE_SIZES = [(str(pixels), label, f"{pixels} px") for pixels, label in TEXTURE_LIMITS]

_CATEGORY_ITEMS = [
    ("all", tr("All"), tr("Show all asset types")),
    ("sets", tr("Whole Outfits"), tr("Complete outfits and single items by their in-game name")),
    ("outfits", tr("Armor & Clothing"), tr("Armor, clothing, and body parts (.pac)")),
    ("weapons", tr("Weapons"), tr("Weapons and shields (.pac/.pam)")),
    ("hair", tr("Hair"), tr("Hairstyles and facial hair (.pac)")),
    ("characters", tr("Characters"), tr("Complete characters (.app_xml)")),
    ("animations", tr("Animations"), tr("Character motion clips (.paa)")),
    ("props", tr("Props"), tr("Environment props and static meshes (.pam)")),
    ("npcs", tr("NPCs"), tr("Creatures and NPC meshes")),
]


def remember_workspace(bridge_root: Path) -> None:
    """Remember, for this Blender run only, which CDMW bridge folder launched us."""

    global _workspace
    _workspace = Path(bridge_root)


def _home_payload() -> dict:
    global _home_payload_cache
    home = Path(__file__).with_name("cdmw_home.json")
    try:
        st = home.stat()
        key = (str(home), int(st.st_mtime_ns), int(st.st_size))
        if _home_payload_cache is not None and _home_payload_cache[:3] == key:
            return _home_payload_cache[3]
        payload = json.loads(home.read_text(encoding="utf-8"))
        normalized = payload if isinstance(payload, dict) else {}
        _home_payload_cache = (*key, normalized)
        return normalized
    except (OSError, ValueError, TypeError):
        _home_payload_cache = None
        return {}


def _abspath(raw: object) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    bp = getattr(bpy, "path", None)
    if bp is not None and hasattr(bp, "abspath"):
        return str(bp.abspath(text))
    return text


def _resolve_cdmw_folder_bridge_root(raw: object) -> Path | None:
    text = _abspath(raw)
    if not text:
        return None
    base = Path(text)
    if base.is_file():
        base = base.parent
    if (base / "links.json").is_file() or base.name.lower() == "blender_bridge":
        return base if base.is_dir() else None
    if (base / "blender_bridge").is_dir():
        return base / "blender_bridge"
    if (base / "workspace" / "blender_bridge").is_dir():
        return base / "workspace" / "blender_bridge"
    return None


def _resolve_cdmw_folder_exe(raw: object) -> tuple[list[str], str] | None:
    text = _abspath(raw)
    if not text:
        return None
    base = Path(text)
    if base.is_file() and base.suffix.lower() == ".exe":
        return ([str(base)], str(base.parent))
    candidates: list[Path] = []
    for parent in (base, base.parent, base.parent.parent):
        if parent not in candidates:
            candidates.append(parent)
    for folder in candidates:
        for exe_name in ("CDMW.exe", "CrimsonDesertModWorkbench.exe"):
            exe = folder / exe_name
            if exe.is_file():
                return ([str(exe)], str(exe.parent))
    return None


def bridge_root() -> Path | None:
    if _workspace is not None:
        return _workspace
    raw = _home_payload().get("bridge_root")
    if raw:
        root = Path(raw)
        if root.is_dir():
            return root
    prefs = addon_preferences()
    if prefs is not None:
        return _resolve_cdmw_folder_bridge_root(getattr(prefs, "cdmw_folder", ""))
    return None


def _launch_pair(cmd_key: str, cwd_key: str) -> tuple[list[str], str] | None:
    payload = _home_payload()
    cmd = payload.get(cmd_key)
    cwd = str(payload.get(cwd_key) or "")
    if isinstance(cmd, list) and cmd and all(isinstance(part, str) and part for part in cmd):
        return list(cmd), cwd
    return None


def cdmw_launch_config() -> tuple[list[str], str] | None:
    pair = _launch_pair("cdmw_command", "cdmw_cwd")
    if pair is not None:
        return pair
    prefs = addon_preferences()
    if prefs is not None:
        return _resolve_cdmw_folder_exe(getattr(prefs, "cdmw_folder", ""))
    return None


def daemon_launch_config() -> tuple[list[str], str] | None:
    pair = _launch_pair("daemon_command", "daemon_cwd")
    if pair is not None:
        return pair
    prefs = addon_preferences()
    if prefs is not None:
        exe_pair = _resolve_cdmw_folder_exe(getattr(prefs, "cdmw_folder", ""))
        if exe_pair is not None:
            return ([*exe_pair[0], "--bridge-daemon"], exe_pair[1])
    return None


def addon_preferences():
    prefs = getattr(bpy.context, "preferences", None)
    addons = getattr(prefs, "addons", None) if prefs is not None else None
    entry = addons.get(__package__) if addons is not None else None
    return getattr(entry, "preferences", None) if entry is not None else None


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


def ensure_timer(first_interval: float = 0.05) -> None:
    if not bpy.app.timers.is_registered(session.pump_all):
        bpy.app.timers.register(session.pump_all, first_interval=float(first_interval), persistent=True)


def _current() -> session.BridgeSession | None:
    sessions = session.active_sessions()
    return sessions[0] if sessions else None


def _hub() -> session.BridgeSession | None:
    return session.hub_session()


def _edit() -> session.BridgeSession | None:
    return session.edit_session()


def _resolve_session(link_id: str = "", route: str = "") -> session.BridgeSession | None:
    if link_id:
        found = session.get_session(link_id)
        return found if found is not None and not found.closed else None
    hub = _hub()
    edit = _edit()
    if route == "new_item":
        return hub or edit or _current()
    if route == "animation":
        if edit is not None and edit.package.get("kind") == "animation":
            return edit
        if hub is not None and hub.active_animation:
            return hub
    return edit or hub or _current()


def _active_target_session(
    context,
    edit: session.BridgeSession | None,
    hub: session.BridgeSession | None,
) -> session.BridgeSession | None:
    """Resolve the session owning the currently active/selected scene object."""

    for obj in session.selection_targets(context):
        try:
            lid = str(obj.get("cdmw_link_id") or "")
        except Exception:  # noqa: BLE001
            lid = ""
        if lid:
            found = session.get_session(lid)
            if found is not None and not found.closed:
                return found
    if edit is not None and blender_io.tagged_parts(edit.link_id):
        return edit
    if hub is not None and (
        hub.pulled_assets
        or blender_io.tagged_parts(hub.link_id)
        or blender_io.user_models(hub.link_id)
        or hub.active_animation
    ):
        return hub
    return edit or hub or _current()


def _category_to_kind(category: str) -> str:
    if category == "sets":
        return "outfit"
    if category == "characters":
        return "character"
    if category == "animations":
        return "animation"
    return "mesh"


def _export_session(context, link_id):
    """Menu commands follow the panel's list. A panel or open dialog stays on its original link."""
    return _resolve_session(link_id) if link_id else pieces.target(context)[0]


def _export_target(operator, context):
    """The piece a button names, or the one chosen in the panel's list."""

    if operator.target_asset_id not in ("", "__auto__"):
        return operator.target_asset_id
    row = pieces.selected()
    if row is not None and (not operator.link_id or operator.link_id == row.link_id):
        return row.target
    return "__auto__"


def _pin_export(operator, context, current):
    """Keep the named asset and session stable while Blender's file dialog is open."""
    ctx = current.detect_export_context(_export_target(operator, context))
    if ctx["kind"] == "none":
        operator.report({"WARNING"}, tr("Import or select a mesh to export."))
        return None
    operator.link_id = current.link_id
    if ctx["kind"] in {"mesh_edit", "mesh_replacement", "animation"}:
        operator.target_asset_id = ctx["asset_id"]
    return ctx


def _export_name(ctx) -> str:
    """The name in the panel's list. A mod folder gets the file's name when that is not plain ASCII."""

    label = next((row.label for row in pieces.rows() if row.key == ctx.get("asset_id")), "") or str(ctx.get("label") or "")
    source = Path(str(ctx.get("source_path") or "").replace("\\", "/")).stem
    return label if label.isascii() or not source else source


def _mod_name(ctx) -> str:
    """The outfit's name for a piece that came with one, so building every piece makes one mod."""

    outfits = {str(obj.get("cdmw_outfit") or "") for obj in bpy.data.objects
               if str(obj.get("cdmw_asset_id") or "") == str(ctx.get("asset_id") or "-")}
    outfit = outfits.pop() if len(outfits) == 1 else ""
    return outfit if outfit and outfit.isascii() else _export_name(ctx)


def _could_not_export(operator, current, exc: Exception) -> set[str]:
    """Blender's exporter can fail for reasons of its own; say so in the panel instead of nowhere."""

    traceback.print_exception(exc)
    text = tr("Blender could not export this: {error}", error=session._readable_error(exc))
    if current is not None:
        current.last_error = text
    operator.report({"ERROR"}, text)
    return {"CANCELLED"}


def _archive_pending(state, hub):
    return getattr(state, "browse_source", "") == "ARCHIVE" and bool(getattr(hub, "search_pending", False))


def _row_to_kind(item) -> str:
    ext = str(getattr(item, "ext", "") or "").lower()
    if ext == ".app_xml":
        return "character"
    if ext == ".paa":
        return "animation"
    if ext == ".outfit":
        return "outfit"
    return "mesh"


def _pull_options(state) -> dict:
    if state is None:
        return {
            "load_textures": False,
            "load_skeleton": True,
            "load_poses": True,
            "rig_display": protocol.DEFAULT_RIG_DISPLAY,
            "material_preview": False,
            "attach_selected_rig": False,
            "share_rig": True,
        }
    load_tex = bool(state.load_textures)
    load_skel = bool(state.load_skeleton)
    return {
        "load_textures": load_tex,
        "texture_max_dimension": texture_limit(getattr(state, "texture_max_dimension", 0)) if load_tex else 0,
        "load_skeleton": load_skel,
        "load_poses": bool(getattr(state, "load_poses", True)) and load_skel,
        "rig_display": protocol.rig_display_mode(getattr(state, "rig_display", "")),
        "material_preview": bool(getattr(state, "auto_material_preview", True)) and load_tex,
        "attach_selected_rig": bool(state.attach_selected_rig),
        "share_rig": bool(getattr(state, "share_rig", True)),
    }


def _request_selected_preview(state, *, force: bool = False) -> None:
    if state is None or not getattr(state, "show_preview", True):
        return
    hub = _hub()
    if hub is None or hub.state != "connected":
        return
    if _archive_pending(state, hub) or not (0 <= state.search_index < len(state.search_results)):
        previews.request_for(hub, "mesh", "", angle=str(getattr(state, "preview_angle", "front") or "front"))
        return
    item = state.search_results[state.search_index]
    if item.path:
        previews.request_for(
            hub,
            _row_to_kind(item),
            item.path,
            angle=str(getattr(state, "preview_angle", "front") or "front"),
            force=force,
        )


def _batch_paths(state) -> set[str]:
    if state is None:
        return set()
    return {
        str(getattr(entry, "path", "") or "")
        for entry in getattr(state, "batch_queue", ())
        if str(getattr(entry, "path", "") or "").strip()
    }


def _add_to_batch_queue(state, *, path: str, name: str, display_name: str, kind: str) -> bool:
    clean_path = str(path or "").strip()
    if state is None or not clean_path:
        return False
    if clean_path in _batch_paths(state):
        return False
    entry = state.batch_queue.add()
    entry.path = clean_path
    entry.name = str(name or clean_path.rsplit("/", 1)[-1])
    entry.display_name = str(display_name or entry.name)
    entry.kind = str(kind or "mesh")
    return True


def _remove_from_batch_queue(state, path: str) -> bool:
    clean_path = str(path or "").strip()
    if state is None or not clean_path:
        return False
    queue = state.batch_queue
    removed = False
    for idx in range(len(queue) - 1, -1, -1):
        if str(getattr(queue[idx], "path", "") or "") == clean_path:
            queue.remove(idx)
            removed = True
    return removed


def _clear_batch_queue(state) -> None:
    global _suppress_selection_updates
    if state is None:
        return
    state.batch_queue.clear()
    _suppress_selection_updates = True
    try:
        for item in getattr(state, "search_results", ()):
            if getattr(item, "selected", False):
                item.selected = False
    finally:
        _suppress_selection_updates = False


def _sync_search_selection_flags(state) -> None:
    global _suppress_selection_updates
    if state is None:
        return
    queued = _batch_paths(state)
    _suppress_selection_updates = True
    try:
        for item in getattr(state, "search_results", ()):
            want = str(getattr(item, "path", "") or "") in queued
            if bool(getattr(item, "selected", False)) != want:
                item.selected = want
    finally:
        _suppress_selection_updates = False


def _on_search_item_selected_changed(self, context) -> None:
    if _suppress_selection_updates:
        return
    ctx = context if context is not None else getattr(bpy, "context", None)
    scene = getattr(ctx, "scene", None) if ctx is not None else None
    state = getattr(scene, "cdmw_bridge", None) if scene is not None else None
    if state is None:
        return
    path = str(getattr(self, "path", "") or "").strip()
    if not path:
        return
    if getattr(self, "selected", False):
        _add_to_batch_queue(
            state,
            path=path,
            name=str(getattr(self, "name", "") or ""),
            display_name=str(getattr(self, "display_name", "") or ""),
            kind=_row_to_kind(self),
        )
    else:
        _remove_from_batch_queue(state, path)


def _chosen_items(state, hub) -> list[dict[str, str]]:
    """The ticked files, or the highlighted one when nothing is ticked."""

    ticked = [
        {
            "kind": str(getattr(item, "kind", "mesh") or "mesh"),
            "path": str(getattr(item, "path", "") or ""),
            "label": _readable(str(getattr(item, "path", "") or ""), str(getattr(item, "name", "") or ""),
                               str(getattr(item, "display_name", "") or "")),
        }
        for item in getattr(state, "batch_queue", ())
        if str(getattr(item, "path", "") or "").strip()
    ]
    if ticked or state is None or _archive_pending(state, hub):
        return ticked
    if 0 <= state.search_index < len(state.search_results):
        item = state.search_results[state.search_index]
        if item.path:
            return [{"kind": _row_to_kind(item), "path": item.path,
                     "label": _readable(item.path, item.name, item.display_name)}]
    return []


def _start_batch_import(operator, hub, state) -> bool:
    if hub is None:
        operator.report({"ERROR"}, tr("Connect to CDMW first."))
        return False
    items = _chosen_items(state, hub)
    if not items:
        operator.report({"WARNING"}, tr("Choose something in the list first."))
        return False
    options = _pull_options(state)
    sources = _scene_sources()
    if any(_is_in_scene(item["path"], sources) for item in items):
        options["on_existing"] = str(getattr(state, "on_existing", "keep") or "keep")
    queued = hub.pull_batch(items, options=options)
    if queued:
        _clear_batch_queue(state)
    return queued > 0


def _populate_list_from_bookmarks(state, source: str) -> None:
    global _suppress_selection_updates
    bookmarks = session.load_bookmarks(bridge_root())
    wanted = str(getattr(state, "search_query", "") or "").casefold().split()
    rows = [row for row in bookmarks.get("favorites" if source == "FAVORITES" else "recents", ())
            if all(word in f"{row.get('name', '')} {row.get('path', '')}".casefold() for word in wanted)]
    queued_paths = _batch_paths(state)
    _suppress_selection_updates = True
    try:
        state.search_results.clear()
        for row in rows:
            item = state.search_results.add()
            path = str(row.get("path", "") or "")
            # Up to 3.2 the list kept the kind of the package instead, such as "pulled_character".
            kind = str(row.get("kind", "mesh") or "mesh").removeprefix("pulled_")
            item.path = path
            item.name = path.rsplit("/", 1)[-1]
            item.display_name = str(row.get("name", "") or item.name)
            item.label = _readable(path, item.name, item.display_name)
            item.ext = {"character": ".app_xml", "animation": ".paa", "outfit": ".outfit"}.get(
                kind, Path(path).suffix.lower())
            item.category = kind.title()
            item.selected = path in queued_paths
    finally:
        _suppress_selection_updates = False
    state.search_index = 0
    _request_selected_preview(state)


def _sync_search_results(current: session.BridgeSession) -> None:
    global _suppress_selection_updates
    hub = _hub()
    if (hub is not None and current is not hub) or getattr(current, "search_pending", False):
        return
    scene = getattr(bpy.context, "scene", None)
    state = getattr(scene, "cdmw_bridge", None) if scene is not None else None
    if state is None or state.browse_source != "ARCHIVE":
        return
    selected_path = (state.search_results[state.search_index].path
                     if 0 <= state.search_index < len(state.search_results) else "")
    queued_paths = _batch_paths(state)
    _suppress_selection_updates = True
    try:
        state.search_results.clear()
        for row in current.search_results:
            item = state.search_results.add()
            path = str(row.get("path", "") or "")
            item.path = path
            slots = row.get("slots") or ()
            item.name = ", ".join(tr(SLOT_LABELS[slot]) for slot in slots if slot in SLOT_LABELS) if slots else str(
                row.get("name", "") or "")
            item.display_name = str(row.get("display_name", "") or "")
            item.label = _readable(path, item.name, item.display_name)
            item.ext = str(row.get("ext", "") or "")
            item.category = str(row.get("category", "") or "")
            item.selected = path in queued_paths
    finally:
        _suppress_selection_updates = False
    state.search_index = next((i for i, row in enumerate(state.search_results) if row.path == selected_path), 0)
    _request_selected_preview(state)


def _can_search(hub) -> bool:
    return hub.state == "connected" and hub.archives_loaded


def _request_current_search(state) -> None:
    if state.browse_source in {"FAVORITES", "RECENTS"}:
        _populate_list_from_bookmarks(state, state.browse_source)
        return
    hub = _hub()
    if hub is not None and _can_search(hub):
        kind = _category_to_kind(state.browse_category)
        hub.request_search(
            kind,
            state.search_query,
            category=state.browse_category,
            ext="all",
            hide_lods=bool(state.hide_lods),
        )


def _on_search_filter_changed(self, _context) -> None:
    if _suppress_search_updates:
        return
    _request_current_search(self)


#: How long typing has to pause before the list follows it.
_SEARCH_PAUSE_SECONDS = 0.3


def _search_after_typing() -> None:
    state = getattr(getattr(bpy.context, "scene", None), "cdmw_bridge", None)
    if state is not None:
        _request_current_search(state)


def _on_search_typed(self, _context) -> None:
    """The list follows the search box while the artist is still typing."""

    if _suppress_search_updates:
        return
    timers = getattr(getattr(bpy, "app", None), "timers", None)
    if timers is None:
        _request_current_search(self)
        return
    hub = _hub()
    if hub is not None and _can_search(hub) and self.browse_source not in {"FAVORITES", "RECENTS"}:
        # What the list still shows answers the old words, so nothing can be added from it.
        hub.search_pending = True
    if timers.is_registered(_search_after_typing):
        timers.unregister(_search_after_typing)
    timers.register(_search_after_typing, first_interval=_SEARCH_PAUSE_SECONDS)


def _on_browse_source_changed(self, _context) -> None:
    if _suppress_search_updates:
        return
    _request_current_search(self)


def _on_search_index_changed(self, _context) -> None:
    _request_selected_preview(self)


def _on_rig_display_changed(self, _context) -> None:
    """The setting covers the rigs already in the scene as well as the next import."""

    worn = {part.find_armature() for part in blender_io.tagged_parts()}
    for obj in list(bpy.data.objects):
        if getattr(obj, "type", "") == "ARMATURE" and not obj.get("cdmw_reference") and (
            obj.get("cdmw_rig") or obj.get("cdmw_link_id") or obj in worn
        ):
            if self.rig_display == "hidden":
                blender_io.configure_imported_armatures([obj], rig_display="hidden")
            else:
                blender_io.set_rig_display_type(obj, self.rig_display)


def _on_preview_angle_changed(self, _context) -> None:
    _request_selected_preview(self, force=False)


# -- preferences & scene state --------------------------------------------------

def apply_import_defaults(*, force: bool = False) -> None:
    """Give scenes the import choices from the add-on preferences, unless they were chosen there already."""

    global _suppress_search_updates
    prefs = addon_preferences()
    if prefs is None:
        return
    _suppress_search_updates = True
    try:
        for scene in bpy.data.scenes:
            state = getattr(scene, "cdmw_bridge", None)
            for name, wanted in (("hide_lods", prefs.default_hide_lods), ("load_textures", prefs.default_load_textures)):
                if state is not None and (force or not state.is_property_set(name)) and getattr(state, name) != wanted:
                    setattr(state, name, bool(wanted))
    finally:
        _suppress_search_updates = False


@session._persistent
def _on_file_loaded(_dummy=None) -> None:
    apply_import_defaults()


class CDMWBridgePreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    auto_start_engine: BoolProperty(
        name=tr("Start CDMW in the background when it is closed"),
        description=tr("Lets you add game files without opening the CDMW window"),
        default=True,
        translation_context=TEXT_CONTEXT,
    )
    cdmw_folder: StringProperty(
        name=tr("CDMW Folder"),
        description=tr("The folder with CDMW.exe. Only needed when you installed this add-on from a .zip"),
        subtype="DIR_PATH",
        default="",
    )
    game_folder: StringProperty(
        name=tr("Game Folder"),
        description=tr("The folder Crimson Desert is installed in"),
        subtype="DIR_PATH",
        default="",
    )
    dmm_mods_folder: StringProperty(
        name=tr("DMM Mods Folder"),
        description=tr("Where Build Mod writes your mods"),
        subtype="DIR_PATH",
        default="",
    )
    default_hide_lods: BoolProperty(
        name=tr("Hide LODs"),
        default=True,
        update=lambda self, _context: apply_import_defaults(force=True),
    )
    default_load_textures: BoolProperty(
        name=tr("Textures"),
        default=False,
        update=lambda self, _context: apply_import_defaults(force=True),
    )

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "auto_start_engine")
        layout.prop(self, "cdmw_folder")
        layout.prop(self, "game_folder")
        layout.prop(self, "dmm_mods_folder")
        row = layout.row(align=True)
        row.prop(self, "default_hide_lods")
        row.prop(self, "default_load_textures")
        layout.operator("cdmw.bridge_apply_preferences", text=tr("Use These Folders"), icon="FILE_REFRESH")


class CDMWBridgeBatchItem(bpy.types.PropertyGroup):
    path: StringProperty()
    name: StringProperty()
    display_name: StringProperty()
    kind: StringProperty(default="mesh")


class CDMWBridgeSearchItem(bpy.types.PropertyGroup):
    path: StringProperty()
    name: StringProperty()
    display_name: StringProperty()
    label: StringProperty()
    ext: StringProperty()
    category: StringProperty()
    selected: BoolProperty(
        name=tr("Show Me"),
        description=tr("Tick this to add it together with others"),
        default=False,
        update=_on_search_item_selected_changed,
    )


def _readable(path: str, name: str, display_name: str) -> str:
    """The in-game name when there is one, else the file name in plain words."""

    if display_name and display_name != name:
        return display_name
    if path.lower().endswith((".pac", ".pam", ".pamlod")):
        return friendly_name(path, tr)
    return display_name or name or path


def _scene_sources() -> set[str]:
    """Archive paths of the pieces in this scene, and the characters they came with."""

    found = {row.source_path.replace("\\", "/").strip("/").lower() for row in pieces.rows() if row.source_path}
    hub = _hub()
    live = {row.key for row in pieces.rows()}
    for aid, info in dict(getattr(hub, "pulled_assets", None) or {}).items():
        if aid in live and info.get("character_stem"):
            found.add(f"{info['character_stem']}.app_xml".lower())
    return found


def _is_in_scene(path: str, sources: set[str]) -> bool:
    clean = path.replace("\\", "/").strip("/").lower()
    return clean in sources or (clean.endswith(".app_xml") and clean.rsplit("/", 1)[-1] in sources)


def _result_icon(item) -> str:
    ext = str(getattr(item, "ext", "") or "").lower()
    cat = str(getattr(item, "category", "") or "").lower()
    if ext == ".app_xml" or cat == "characters":
        return "ARMATURE_DATA"
    if ext == ".outfit":
        return "OUTLINER_COLLECTION"
    if ext == ".paa" or cat == "animations":
        return "ACTION"
    if cat == "weapons":
        return "MOD_SOLIDIFY"
    if cat == "hair":
        return "STRANDS"
    return "MESH_DATA"


class CDMWBridgeSceneState(bpy.types.PropertyGroup):
    browse_source: EnumProperty(
        name=tr("Source"),
        items=[
            ("ARCHIVE", tr("Game"), ""),
            ("FAVORITES", tr("Favorites"), ""),
            ("RECENTS", tr("Recently added"), ""),
        ],
        default="ARCHIVE",
        update=_on_browse_source_changed,
    )
    browse_category: EnumProperty(
        name=tr("Category"),
        items=_CATEGORY_ITEMS,
        default="all",
        update=_on_search_filter_changed,
        translation_context=TEXT_CONTEXT,
    )
    search_query: StringProperty(
        name=tr("Search game files"),
        description=tr("Part of a name or path"),
        options={"TEXTEDIT_UPDATE"},
        update=_on_search_typed,
    )
    hide_lods: BoolProperty(
        name=tr("Hide LODs"),
        description=tr("Leave out the simpler models that the game shows from far away"),
        default=True,
        update=_on_search_filter_changed,
        translation_context=TEXT_CONTEXT,
    )
    load_textures: BoolProperty(name=tr("Textures"), default=False, translation_context=TEXT_CONTEXT)
    texture_max_dimension: EnumProperty(
        name=tr("Texture limit"),
        description=tr("The longest side of the textures that come with a piece"),
        items=[("0", "CDMW", ""), *_TEXTURE_SIZES],
        default="0",
    )
    load_skeleton: BoolProperty(name=tr("Skeleton & Weights"), default=True, translation_context=TEXT_CONTEXT)
    load_poses: BoolProperty(name=tr("Test Poses"), default=True, translation_context=TEXT_CONTEXT)
    rig_display: EnumProperty(
        name=tr("Rig Display"),
        items=[
            # The numbers are what a saved .blend holds, so they stay as they were.
            ("connected", tr("Connected"),
             tr("Lines from each bone to the next (recommended). Edit Mode shows the game's own bones"), 3),
            ("stick", tr("Stick"), tr("Thin sticks along the game's bone axes"), 0),
            ("hidden", tr("Hidden"), tr("Hide armature in viewport while keeping weights"), 1),
            ("octahedral", tr("Octahedral"), tr("Blender default octahedral bones"), 2),
        ],
        default=protocol.DEFAULT_RIG_DISPLAY,
        update=_on_rig_display_changed,
        translation_context=TEXT_CONTEXT,
    )
    share_rig: BoolProperty(
        name=tr("Share One Rig"),
        description=tr("Put pieces of the same character on one armature, so they pose together"),
        default=True,
        translation_context=TEXT_CONTEXT,
    )
    on_existing: EnumProperty(
        name=tr("Already in the scene"),
        description=tr("What to do with a piece that is already in this scene"),
        items=[
            ("keep", tr("Keep Mine"), tr("Leave the piece in the scene as it is")),
            ("replace", tr("Replace"), tr("Throw away the piece in the scene and add the untouched one")),
            ("copy", tr("Add a Second Copy"), tr("Add the untouched one beside the piece in the scene")),
        ],
        default="keep",
        options={"SKIP_SAVE"},
        translation_context=TEXT_CONTEXT,
    )
    auto_material_preview: BoolProperty(
        name=tr("Material Preview"),
        description=tr("Switch the view to Material Preview when a piece comes with textures"),
        default=True,
        translation_context=TEXT_CONTEXT,
    )
    show_preview: BoolProperty(
        name=tr("CDMW Preview"),
        description=tr("Show a picture of the highlighted piece"),
        default=True,
        update=_on_search_index_changed,
    )
    preview_angle: EnumProperty(
        name="View",
        items=[
            ("front", tr("Front"), ""),
            ("back", tr("Back"), ""),
            ("left", tr("Left"), ""),
            ("right", tr("Right"), ""),
        ],
        default="front",
        update=_on_preview_angle_changed,
        translation_context=TEXT_CONTEXT,
    )
    attach_selected_rig: BoolProperty(
        name=tr("Attach to Selected Rig"),
        description=tr("Put what you add on the rig that is selected, without a new one"),
        default=False,
        translation_context=TEXT_CONTEXT,
    )
    search_results: CollectionProperty(type=CDMWBridgeSearchItem)
    search_index: IntProperty(default=0, update=_on_search_index_changed)
    batch_queue: CollectionProperty(type=CDMWBridgeBatchItem)
    include_textures: BoolProperty(
        name=tr("Send changed textures"),
        description=tr("Send the textures you painted along with the shape"),
        default=False,
    )
    weight_donor: PointerProperty(
        name=tr("Copy weights from"),
        description=tr("The mesh to copy weights from. Leave it empty to use the body"),
        type=getattr(bpy.types, "Object", None),
        poll=lambda state, obj: _is_donor(state, obj),
    )
    dmm_mod_title: StringProperty(
        name=tr("Mod Name"),
        description=tr("The name of the new folder in your mods folder"),
        default="My_CrimsonDesert_Mod",
    )


class CDMW_UL_search_results(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0):
        item_icon = _result_icon(item)
        if self.layout_type in {"DEFAULT", "COMPACT"}:
            row = layout.row(align=True)
            row.prop(item, "selected", text="")
            split = row.split(factor=0.62, align=True)
            name = split.row(align=True)
            name.label(text=item.label or item.display_name or item.name or item.path, icon=item_icon)
            if _is_in_scene(item.path, _scene_sources()):
                mark = name.row(align=True)
                mark.alignment = "RIGHT"
                mark.label(text=tr("In scene"), icon="CHECKMARK")
            sub = split.row(align=True)
            sub.alignment = "RIGHT"
            sub.active = False
            sub.label(text=item.name if item.label != item.name else item.category)
        elif self.layout_type == "GRID":
            layout.alignment = "CENTER"
            layout.prop(item, "selected", text="")
            layout.label(text=item.name, icon=item_icon)


# -- connection & engine operators ----------------------------------------------

def _spawn_cdmw_gui() -> tuple[bool, str]:
    config = cdmw_launch_config()
    if config is None:
        return False, tr("CDMW launch path is unknown. Run Install / Update Bridge in CDMW once.")
    cmd, cwd = config
    env = dict(os.environ)
    for key in ("PYTHONHOME", "PYTHONPATH"):
        env.pop(key, None)
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "env": env,
    }
    if cwd and Path(cwd).is_dir():
        kwargs["cwd"] = cwd
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **kwargs)
    except OSError as exc:
        return False, str(exc)
    return True, ""


class CDMW_OT_launch_cdmw(bpy.types.Operator):
    bl_idname = "cdmw.bridge_launch_cdmw"
    bl_label = tr("Open CDMW")
    bl_description = tr("Start Crimson Desert Mod Workbench so Blender can connect")

    def execute(self, context):
        ok, err = _spawn_cdmw_gui()
        if not ok:
            self.report({"ERROR"}, err)
            return {"CANCELLED"}
        session.set_user_disconnected(False)
        session.note_cdmw_launched()
        session._last_auto_connect = 0.0
        session._auto_connect_hub()
        ensure_timer()
        self.report({"INFO"}, tr("Starting CDMW. Blender will connect automatically."))
        return {"FINISHED"}


class CDMW_OT_apply_preferences(bpy.types.Operator):
    bl_idname = "cdmw.bridge_apply_preferences"
    bl_label = tr("Use These Folders")
    bl_description = tr("Tell CDMW which game folder and mods folder to use")

    def execute(self, context):
        prefs = addon_preferences()
        if prefs is None:
            return {"CANCELLED"}
        folders = [_abspath(getattr(prefs, name, "")) for name in ("game_folder", "dmm_mods_folder")]
        missing = next((folder for folder in folders if folder and not Path(folder).is_dir()), "")
        if missing:
            self.report({"ERROR"}, tr("This folder does not exist: {path}", path=missing))
            return {"CANCELLED"}
        if session.send_folders(*folders):
            self.report({"INFO"}, tr("CDMW uses these folders now."))
            return {"FINISHED"}
        session.set_user_disconnected(False)
        session._last_auto_connect = 0.0
        session._auto_connect_hub()
        ensure_timer()
        self.report({"INFO"}, tr("CDMW uses these folders once it is connected."))
        return {"FINISHED"}


class CDMW_OT_connect(bpy.types.Operator):
    bl_idname = "cdmw.bridge_connect"
    bl_label = tr("Reconnect")
    bl_description = tr("Connect this Blender to CDMW")
    link_id: StringProperty(default="")

    def execute(self, context):
        root = bridge_root()
        if root is None:
            self.report({"ERROR"}, tr("CDMW's bridge folder is unknown. Start Edit in Blender from CDMW once."))
            return {"CANCELLED"}
        session.set_user_disconnected(False)
        ensure_timer()
        if self.link_id:
            current = session.open_link(root / self.link_id, self.link_id)
            if current.state == "faulted":
                current.resume()
            return {"FINISHED"}
        session._last_auto_connect = 0.0
        if not session._auto_connect_hub(take_over=True) and daemon_launch_config() is None:
            self.report({"WARNING"}, tr("CDMW is not running. Start it first."))
        return {"FINISHED"}


class CDMW_OT_disconnect(bpy.types.Operator):
    bl_idname = "cdmw.bridge_disconnect"
    bl_label = tr("Disconnect")
    bl_description = tr("Disconnect from CDMW. Everything in the scene stays")

    def execute(self, context):
        session.set_user_disconnected(True)
        for current in session.active_sessions():
            current.goodbye("user")
        return {"FINISHED"}


# -- import & browse operators --------------------------------------------------

class CDMW_OT_search(bpy.types.Operator):
    bl_idname = "cdmw.bridge_search"
    bl_label = tr("Search game files")
    bl_description = tr("Search the game files")

    def execute(self, context):
        state = getattr(context.scene, "cdmw_bridge", None)
        if state is not None and state.browse_source != "ARCHIVE":
            _populate_list_from_bookmarks(state, state.browse_source)
            return {"FINISHED"}
        hub = _hub()
        if hub is None:
            self.report({"ERROR"}, tr("Connect to CDMW first."))
            return {"CANCELLED"}
        category = state.browse_category if state is not None else "all"
        query = state.search_query if state is not None else ""
        hide_lods = bool(state.hide_lods) if state is not None else True
        hub.request_search(_category_to_kind(category), query, category=category, ext="all", hide_lods=hide_lods)
        return {"FINISHED"}


class CDMW_OT_set_category(bpy.types.Operator):
    bl_idname = "cdmw.bridge_set_category"
    bl_label = tr("Category")
    bl_description = tr("Show only this kind of game file")
    category: StringProperty(default="all")

    def execute(self, context):
        global _suppress_search_updates
        state = getattr(context.scene, "cdmw_bridge", None)
        if state is None:
            return {"CANCELLED"}
        _suppress_search_updates = True
        try:
            state.browse_source = "ARCHIVE"
            state.browse_category = self.category
        finally:
            _suppress_search_updates = False
        _request_current_search(state)
        return {"FINISHED"}


class CDMW_OT_set_source(bpy.types.Operator):
    bl_idname = "cdmw.bridge_set_source"
    bl_label = tr("Favorites")
    bl_description = tr("Show your favorites or what you added last. Click again to go back to all game files")
    source: EnumProperty(items=[
        ("ARCHIVE", tr("Game"), ""), ("FAVORITES", tr("Favorites"), ""), ("RECENTS", tr("Recently added"), ""),
    ])

    @classmethod
    def description(cls, context, properties):
        return tr("Favorites") if properties.source == "FAVORITES" else tr("Recently added")

    def execute(self, context):
        state = getattr(context.scene, "cdmw_bridge", None)
        if state is None:
            return {"CANCELLED"}
        state.browse_source = "ARCHIVE" if state.browse_source == self.source else self.source
        return {"FINISHED"}


class CDMW_OT_toggle_favorite(bpy.types.Operator):
    bl_idname = "cdmw.bridge_toggle_favorite"
    bl_label = tr("Favorites")
    bl_description = tr("Add this to your favorites, or take it out again")

    def execute(self, context):
        state = getattr(context.scene, "cdmw_bridge", None)
        if state is None or _archive_pending(state, _hub()) or not (0 <= state.search_index < len(state.search_results)):
            return {"CANCELLED"}
        item = state.search_results[state.search_index]
        added = session.toggle_favorite(bridge_root(), item.path, item.display_name or item.name, _row_to_kind(item))
        self.report({"INFO"}, tr("Added to Favorites.") if added else tr("Removed from Favorites."))
        if state.browse_source == "FAVORITES":
            _populate_list_from_bookmarks(state, "FAVORITES")
        return {"FINISHED"}


class CDMW_OT_import_asset(bpy.types.Operator):
    bl_idname = "cdmw.bridge_import_asset"
    bl_label = tr("Add to Scene")
    bl_description = tr("Add the highlighted piece to this scene")
    path: StringProperty(default="")
    kind: StringProperty(default="")

    def execute(self, context):
        hub = _hub()
        if hub is None:
            self.report({"ERROR"}, tr("Connect to CDMW first."))
            return {"CANCELLED"}
        state = getattr(context.scene, "cdmw_bridge", None)
        if _archive_pending(state, hub):
            self.report({"INFO"}, tr("Waiting for CDMW engine..."))
            return {"CANCELLED"}
        target_path = self.path
        kind = self.kind
        if not target_path and state is not None and 0 <= state.search_index < len(state.search_results):
            item = state.search_results[state.search_index]
            target_path = item.path
            kind = kind or _row_to_kind(item)
        if not target_path:
            self.report({"WARNING"}, tr("Select an asset from the list first."))
            return {"CANCELLED"}
        label = _readable(target_path, target_path.rsplit("/", 1)[-1], "")
        hub.pull_batch([{"kind": kind or "mesh", "path": target_path, "label": label}], options=_pull_options(state))
        return {"FINISHED"}


class CDMW_OT_batch_select(bpy.types.Operator):
    bl_idname = "cdmw.bridge_batch_select"
    bl_label = tr("Tick All")
    bl_description = tr("Tick or untick pieces, to add several at once")
    action: EnumProperty(
        items=[
            ("ALL", tr("Tick All"), ""),
            ("NONE", tr("Clear"), ""),
            ("CLEAR", tr("Clear"), ""),
        ],
        default="CLEAR",
    )

    def execute(self, context):
        global _suppress_selection_updates
        state = getattr(context.scene, "cdmw_bridge", None)
        if state is None:
            return {"CANCELLED"}
        if self.action == "CLEAR":
            _clear_batch_queue(state)
            return {"FINISHED"}
        if _archive_pending(state, _hub()):
            return {"CANCELLED"}
        _suppress_selection_updates = True
        try:
            for item in state.search_results:
                path = str(getattr(item, "path", "") or "").strip()
                if not path:
                    continue
                if self.action == "ALL":
                    _add_to_batch_queue(
                        state,
                        path=path,
                        name=str(getattr(item, "name", "") or ""),
                        display_name=str(getattr(item, "display_name", "") or ""),
                        kind=_row_to_kind(item),
                    )
                    item.selected = True
                elif self.action == "NONE":
                    _remove_from_batch_queue(state, path)
                    item.selected = False
        finally:
            _suppress_selection_updates = False
        return {"FINISHED"}


class CDMW_OT_import_batch(bpy.types.Operator):
    bl_idname = "cdmw.bridge_import_batch"
    bl_label = tr("Add to Scene")
    bl_description = tr("Add the ticked pieces, or the highlighted one when nothing is ticked")

    def execute(self, context):
        hub = _hub()
        state = getattr(context.scene, "cdmw_bridge", None)
        if not _start_batch_import(self, hub, state):
            return {"CANCELLED"}
        return {"FINISHED"}


class CDMW_OT_cancel_batch(bpy.types.Operator):
    bl_idname = "cdmw.bridge_cancel_batch"
    bl_label = tr("Stop")
    bl_description = tr("Stop adding pieces. What is already in the scene stays")

    def execute(self, context):
        hub = _hub()
        if hub is None or not hasattr(hub, "cancel_batch_pull"):
            return {"CANCELLED"}
        dropped = int(hub.cancel_batch_pull() or 0)
        if dropped > 0:
            self.report({"INFO"}, tr("Stopped. {count} pieces were not added.", count=dropped))
        return {"FINISHED"}


def _draw_texture_limit(layout, state):
    row = layout.row()
    row.enabled = bool(state.load_textures)
    row.prop(state, "texture_max_dimension", text=tr("Texture limit"))


class CDMW_OT_resize_textures(bpy.types.Operator):
    bl_idname = "cdmw.bridge_resize_textures"
    bl_label = tr("Resize Selected Textures")
    bl_translation_context = TEXT_CONTEXT
    bl_description = tr("Make the textures of the selected meshes smaller, or bring the imported ones back")
    bl_options = {"REGISTER", "UNDO"}

    limit: EnumProperty(
        name=tr("Texture limit"),
        items=[("0", tr("Original size"), ""), *_TEXTURE_SIZES],
        default="2048",
        translation_context=TEXT_CONTEXT,
    )

    @classmethod
    def poll(cls, context):
        return context.mode == "OBJECT" and any(obj.type == "MESH" for obj in context.selected_objects)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        self.layout.prop(self, "limit", text=tr("Texture limit"))
        self.layout.label(text=tr("Edited images are skipped."), icon="INFO")

    def execute(self, context):
        from .textures import resize_selected_textures

        count, skipped = resize_selected_textures(context.selected_objects, texture_limit(self.limit))
        self.report({"WARNING"} if skipped else {"INFO"},
                    tr("Updated {count} textures. Skipped {skipped} edited or unsupported images.",
                       count=count, skipped=skipped))
        return {"FINISHED"} if count else {"CANCELLED"}


class CDMW_OT_import_local(bpy.types.Operator, ImportHelper):
    bl_idname = "cdmw.bridge_import_local"
    bl_label = tr("Crimson Desert Local File (.pac/.pam/.paa/.cdmw)...")
    bl_description = tr("Add a game file from your computer")
    filename_ext = ".pac"
    filter_glob: StringProperty(default="*.pac;*.pam;*.pamlod;*.paa;*.cdmw", options={"HIDDEN"})

    def draw(self, context):
        state = context.scene.cdmw_bridge
        self.layout.prop(state, "load_textures")
        _draw_texture_limit(self.layout, state)

    def execute(self, context):
        hub = _hub()
        if hub is None:
            self.report({"ERROR"}, tr("Starting CDMW engine... Try again in a moment."))
            session.set_user_disconnected(False)
            ensure_timer()
            return {"CANCELLED"}
        state = getattr(context.scene, "cdmw_bridge", None)
        path = _abspath(self.filepath)
        hub.request_local_import(path, options=_pull_options(state))
        self.report({"INFO"}, tr("Importing {name}...", name=Path(path).name))
        return {"FINISHED"}


class CDMW_OT_refresh_preview(bpy.types.Operator):
    bl_idname = "cdmw.bridge_refresh_preview"
    bl_label = tr("CDMW Preview")
    bl_description = tr("Draw the preview picture again")

    def execute(self, context):
        state = getattr(context.scene, "cdmw_bridge", None)
        _request_selected_preview(state, force=True)
        return {"FINISHED"}


def _draw_preview_box(layout, state, *, icon_scale: float = 8.0) -> None:
    box = layout.box()
    header = box.row(align=True)
    header.label(text=tr("CDMW Preview"), icon="SHADING_RENDERED")
    header.operator("cdmw.bridge_refresh_preview", text="", icon="FILE_REFRESH")
    angles = box.row(align=True)
    angles.prop(state, "preview_angle", expand=True)
    snap = previews.state()
    status = str(snap.get("status", "idle") or "idle")
    icon_id = int(snap.get("icon_id", 0) or 0)
    if icon_id > 0:
        box.template_icon(icon_value=icon_id, scale=icon_scale)
    else:
        # As tall as the picture, so the buttons below stay where they are when it arrives.
        note = box.column()
        note.scale_y = icon_scale
        if status == "loading":
            note.label(text=tr("Rendering preview in CDMW..."), icon="TIME")
        elif status == "error":
            err = str(snap.get("error", "") or "")
            note.label(text=tr("Preview unavailable: {error}", error=err) if err else tr("Preview unavailable."),
                       icon="ERROR")
        else:
            note.label(text=tr("Select an asset to preview."), icon="IMAGE_DATA")
    summary = str(snap.get("summary", "") or "").strip()
    box.label(text=summary, icon="INFO" if summary else "BLANK1")


def _ui_scale(context) -> float:
    prefs = getattr(context, "preferences", None)
    sys_scale = float(getattr(getattr(prefs, "system", None), "ui_scale", 0.0) or 0.0)
    if sys_scale > 0.0:
        return sys_scale
    view_scale = float(getattr(getattr(prefs, "view", None), "ui_scale", 0.0) or 0.0)
    return view_scale if view_scale > 0.0 else 1.0


def _import_popup_metrics(
    context,
    *,
    show_preview: bool,
    dialog_width: int = 0,
) -> tuple[int, float, int, float]:
    """Return `(dialog_width, split_factor, list_rows, icon_scale)` sized to the Blender window."""

    scale = _ui_scale(context)
    win = getattr(context, "window", None)
    raw_w = int(getattr(win, "width", 0) or 0)
    raw_h = int(getattr(win, "height", 0) or 0)
    logical_w = (raw_w / scale) if raw_w > 0 else 1920.0
    logical_h = (raw_h / scale) if raw_h > 0 else 1000.0

    if show_preview:
        max_fit_w = max(720, int(logical_w - 80))
        computed_w = min(1320, max(960, int(logical_w * 0.78)))
        width = int(dialog_width) if dialog_width > 0 else min(computed_w, max_fit_w)
        split_factor = 0.45
        right_col_w = width * (1.0 - split_factor)
        preview_px = min(520.0, max(200.0, right_col_w - 56.0), max(200.0, logical_h - 360.0))
        icon_scale = round(max(10.0, preview_px / 20.0), 1)
        list_rows = max(12, min(28, int((preview_px + 66.0) / 21.0)))
        return width, split_factor, list_rows, icon_scale

    max_fit_w = max(640, int(logical_w - 80))
    computed_w = min(960, max(760, int(logical_w * 0.55)))
    width = int(dialog_width) if dialog_width > 0 else min(computed_w, max_fit_w)
    list_rows = max(14, min(28, int((logical_h - 320.0) / 22.0)))
    return width, 1.0, list_rows, 12.0


class CDMW_OT_import_popup(bpy.types.Operator):
    bl_idname = "cdmw.bridge_import_popup"
    bl_label = tr("Add from Game")
    bl_translation_context = TEXT_CONTEXT
    bl_description = tr("Find outfits, weapons, characters and animations, and add them to this scene")

    def invoke(self, context, event):
        global _import_popup_width
        hub = _hub()
        state = getattr(context.scene, "cdmw_bridge", None)
        if hub is not None and hub.state == "connected" and hub.archives_loaded and state is not None:
            if state.browse_source == "ARCHIVE":
                if hub.search_results and len(state.search_results) == 0:
                    _sync_search_results(hub)
                elif not hub.search_results and not hub.search_pending:
                    hub.request_search(
                        _category_to_kind(state.browse_category),
                        state.search_query,
                        category=state.browse_category,
                        ext="all",
                        hide_lods=bool(state.hide_lods),
                    )
                else:
                    _request_selected_preview(state)
            elif state.browse_source in {"FAVORITES", "RECENTS"}:
                _populate_list_from_bookmarks(state, state.browse_source)
            else:
                _request_selected_preview(state)
        show_preview = bool(getattr(state, "show_preview", True)) if state is not None else True
        width, _split_factor, _list_rows, _icon_scale = _import_popup_metrics(context, show_preview=show_preview)
        _import_popup_width = width
        # The list stays open while pieces are added, so the usual OK button only closes it.
        return context.window_manager.invoke_props_dialog(self, width=width, confirm_text=tr("Done"))

    def draw(self, context):
        layout = self.layout
        hub = _hub()
        state = getattr(context.scene, "cdmw_bridge", None)
        if state is None:
            return
        session.set_popup_region(getattr(context, "region_popup", None))
        if hub is None:
            layout.label(text=tr("CDMW is not connected yet."), icon="INFO")
            row = layout.row(align=True)
            if cdmw_launch_config() is not None:
                row.operator("cdmw.bridge_launch_cdmw", text=tr("Open CDMW"), icon="PLAY")
            row.operator("cdmw.bridge_connect", text=tr("Connect"), icon="FILE_REFRESH")
            return

        top = layout.row(align=True)
        top.scale_y = 1.15
        top.prop(state, "search_query", text="", icon="VIEWZOOM",
                 placeholder=tr("Search {count} game files", count=f"{hub.archive_entries:,}")
                 if hub.archive_entries else tr("Search game files"))
        kinds = top.row(align=True)
        kinds.ui_units_x = 8
        kinds.enabled = state.browse_source == "ARCHIVE"
        kinds.prop(state, "browse_category", text="")
        for source, icon in (("FAVORITES", "SOLO_ON"), ("RECENTS", "RECOVER_LAST")):
            top.operator("cdmw.bridge_set_source", text="", icon=icon,
                         depress=state.browse_source == source).source = source
        top.separator()
        top.prop(state, "show_preview", text="", toggle=True, icon="SHADING_RENDERED")
        top.operator("cdmw.bridge_import_local", text="", icon="FILE_FOLDER")

        if state.browse_source == "ARCHIVE" and not hub.archives_loaded:
            layout.label(text=tr("CDMW is loading the game files...") if hub.game_root
                         else tr("Set your Game Folder in Settings to browse archives."), icon="INFO")
            return
        if hub.search_error and state.browse_source == "ARCHIVE":
            panel.draw_text(layout, context, hub.search_error, icon="ERROR",
                            width=_import_popup_width * _ui_scale(context))

        show_preview = bool(getattr(state, "show_preview", True))
        _width, split_factor, list_rows, icon_scale = _import_popup_metrics(
            context,
            show_preview=show_preview,
            dialog_width=_import_popup_width,
        )
        if show_preview:
            split = layout.split(factor=split_factor)
            left = split.column()
            right = split.column()
        else:
            left = right = layout.column()
        left.template_list("CDMW_UL_search_results", "", state, "search_results", state, "search_index", rows=list_rows)
        self._draw_list_footer(left, state, hub)
        if show_preview:
            _draw_preview_box(right, state, icon_scale=icon_scale)
        self._draw_choice(right, state, hub)
        if hub.last_error:
            room = _import_popup_width * _ui_scale(context) * ((1.0 - split_factor) if show_preview else 1.0)
            panel.draw_text(right, context, hub.last_error, icon="ERROR", width=room)
        self._draw_options(layout, state)

    @staticmethod
    def _draw_list_footer(layout, state, hub) -> None:
        row = layout.row(align=True)
        ticked = len(state.batch_queue)
        if _archive_pending(state, hub):
            row.label(text=tr("Searching..."), icon="TIME")
        elif ticked:
            row.label(text=tr("{count} ticked", count=ticked), icon="CHECKBOX_HLT")
        elif not len(state.search_results):
            row.label(text=tr("Nothing found."), icon="INFO")
        else:
            total = hub.search_total if state.browse_source == "ARCHIVE" else len(state.search_results)
            row.label(text=tr("Showing {shown} of {total}", shown=len(state.search_results), total=f"{total:,}"))
        tick = row.row(align=True)
        tick.enabled = len(state.search_results) > 0
        tick.operator("cdmw.bridge_batch_select", text=tr("Tick All"), icon="CHECKBOX_HLT").action = "ALL"
        clear = row.row(align=True)
        clear.enabled = ticked > 0
        clear.operator("cdmw.bridge_batch_select", text=tr("Clear"), icon="X").action = "CLEAR"
        row.prop(state, "hide_lods", toggle=True)

    @staticmethod
    def _draw_choice(layout, state, hub) -> None:
        items = _chosen_items(state, hub)
        if 0 <= state.search_index < len(state.search_results):
            item = state.search_results[state.search_index]
            title = layout.row(align=True)
            title.label(text=item.label or item.name, icon=_result_icon(item))
            title.operator("cdmw.bridge_toggle_favorite", text="", icon="SOLO_ON")
            path = layout.row()
            path.active = False
            path.label(text=item.name if item.ext == ".outfit" else item.path)
        sources = _scene_sources()
        clashes = [item for item in items if _is_in_scene(item["path"], sources)]
        if clashes:
            box = layout.box().column(align=True)
            box.label(text=tr("{name} is already in this scene.", name=clashes[0]["label"]) if len(clashes) == 1
                      else tr("{count} of these are already in this scene.", count=len(clashes)), icon="INFO")
            box.row(align=True).prop(state, "on_existing", expand=True)
            if state.on_existing == "copy" and any(item["kind"] != "mesh" for item in clashes):
                box.label(text=tr("Only single pieces can be added twice. Characters are left as they are."))
        add = layout.row(align=True)
        add.scale_y = 1.5
        add.enabled = bool(items)
        label = tr("Add {count} to Scene", count=len(items)) if len(items) > 1 else tr("Add to Scene")
        add.operator("cdmw.bridge_import_batch", text=label, icon="IMPORT", depress=bool(items))
        panel.draw_progress(layout, hub)

    @staticmethod
    def _draw_options(layout, state) -> None:
        header, body = layout.panel("cdmw_import_options", default_closed=True)
        header.label(text=tr("Import Options"))
        if body is None:
            return
        row = body.row(align=True)
        row.prop(state, "load_skeleton")
        sub = row.row(align=True)
        sub.enabled = bool(state.load_skeleton)
        sub.prop(state, "load_poses")
        sub.prop(state, "share_rig")
        sub.prop(state, "attach_selected_rig")
        row = body.row(align=True)
        row.prop(state, "load_textures")
        sub = row.row(align=True)
        sub.enabled = bool(state.load_textures)
        sub.prop(state, "auto_material_preview")
        _draw_texture_limit(body, state)
        row = body.row(align=True)
        row.enabled = bool(state.load_skeleton)
        row.label(text=tr("Rig Display"))
        row.prop(state, "rig_display", expand=True)

    def execute(self, context):
        """Done: pieces that were ticked but not added yet still come along."""

        session.set_popup_region(None)
        hub = _hub()
        state = getattr(context.scene, "cdmw_bridge", None)
        if hub is None or state is None:
            return {"CANCELLED"}
        if len(state.batch_queue) > 0:
            return {"FINISHED"} if _start_batch_import(self, hub, state) else {"CANCELLED"}
        return {"FINISHED"}

    def cancel(self, context):
        session.set_popup_region(None)


class CDMW_OT_pull_rig(bpy.types.Operator):
    bl_idname = "cdmw.bridge_pull_rig"
    bl_label = tr("Add a Body")
    bl_description = tr("Add a character's body and rig, to fit clothes on")
    target: StringProperty()

    def execute(self, context):
        hub = _hub() or _current()
        if hub is None:
            self.report({"ERROR"}, tr("Connect to CDMW first."))
            return {"CANCELLED"}
        hub.pull_rig(self.target)
        self.report({"INFO"}, tr("Asked CDMW for {target}.", target=tr(body_label(self.target))))
        return {"FINISHED"}


# -- rigging & weights operators (Milestone 3) ----------------------------------

def _picked_donor(context):
    return getattr(getattr(context.scene, "cdmw_bridge", None), "weight_donor", None)


def _is_donor(_state, obj) -> bool:
    return rig_tools.can_give_weights(obj)


class CDMW_OT_auto_bind(bpy.types.Operator):
    bl_idname = "cdmw.bridge_auto_bind"
    bl_label = tr("Auto-Bind")
    bl_description = tr("Attach the selected meshes to the character's rig and copy weights from the body")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        targets, donor = rig_tools.weight_transfer_pair(context, picked=_picked_donor(context))
        if not targets:
            self.report({"WARNING"}, tr("Select a mesh first."))
            return {"CANCELLED"}
        armature = rig_tools.find_target_armature(context, targets)
        current = _resolve_session()
        pkg = current.package if current is not None else {}
        try:
            res = rig_tools.auto_bind_to_rig(targets, armature, donor=donor, package=pkg)
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, tr("Bound to rig ({count} vertices updated).", count=res["vertices_cleaned"]))
        return {"FINISHED"}


class CDMW_OT_transfer_weights(bpy.types.Operator):
    bl_idname = "cdmw.bridge_transfer_weights"
    bl_label = tr("Transfer Weights")
    bl_description = tr("Copy weights from the body, or from the mesh you picked, within the game's bone limit")
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        targets, donor = rig_tools.weight_transfer_pair(context, picked=_picked_donor(context))
        if not targets:
            self.report({"WARNING"}, tr("Select a mesh first."))
            return {"CANCELLED"}
        armature = rig_tools.find_target_armature(context, targets)
        current = _resolve_session()
        pkg = current.package if current is not None else {}
        try:
            res = rig_tools.transfer_weights(targets, donor, package=pkg, armature=armature)
        except ValueError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, tr("Transferred weights ({count} vertices updated).", count=res["vertices_cleaned"]))
        return {"FINISHED"}


class CDMW_OT_clean_weights(bpy.types.Operator):
    bl_idname = "cdmw.bridge_clean_weights"
    bl_label = tr("Clean Up")
    bl_description = tr(
        "Tidy the weights up: every vertex adds up to 1, within the game's bone limit, on bones the rig has"
    )
    bl_options = {"REGISTER", "UNDO"}
    max_influences: IntProperty(name=tr("Max Bones"), default=6, min=1, max=8)

    def execute(self, context):
        targets = rig_tools.selected_meshes(context)
        if not targets:
            current = _resolve_session()
            targets = blender_io.tagged_parts(current.link_id) if current is not None else []
        if not targets:
            self.report({"WARNING"}, tr("Select a mesh first."))
            return {"CANCELLED"}
        armature = rig_tools.find_target_armature(context, targets)
        current = _resolve_session()
        pkg = current.package if current is not None else {}
        res = rig_tools.clean_and_limit_weights(targets, max_influences=int(self.max_influences),
                                                package=pkg, armature=armature)
        self.report({"INFO"}, tr("Cleaned {count} vertices.", count=res["vertices_cleaned"]))
        return {"FINISHED"}


class CDMW_OT_mirror_weights(bpy.types.Operator):
    bl_idname = "cdmw.bridge_mirror_weights"
    bl_label = tr("Mirror Weights")
    bl_description = tr("Copy the weights of one side to the other")
    bl_options = {"REGISTER", "UNDO"}
    direction: EnumProperty(
        items=[("L_TO_R", tr("Mirror L to R"), ""), ("R_TO_L", tr("Mirror R to L"), "")], default="L_TO_R",
    )

    def execute(self, context):
        targets = rig_tools.selected_meshes(context)
        if not targets:
            self.report({"WARNING"}, tr("Select a mesh first."))
            return {"CANCELLED"}
        res = rig_tools.mirror_weights(targets, direction=self.direction)
        self.report({"INFO"}, tr("Mirrored {count} vertices.", count=res["vertices_mirrored"]))
        return {"FINISHED"}


class CDMW_OT_rig_display(bpy.types.Operator):
    bl_idname = "cdmw.bridge_rig_display"
    bl_label = tr("Rig Display")
    bl_description = tr("Show, hide or change how the rig is drawn")
    mode: EnumProperty(
        items=[
            ("toggle_hide", tr("Show or Hide"), ""),
            ("connected", tr("Connected"), ""),
            ("stick", tr("Stick"), ""),
            ("octahedral", tr("Octahedral"), ""),
        ],
        default=protocol.DEFAULT_RIG_DISPLAY,
    )

    def execute(self, context):
        targets = rig_tools.selected_meshes(context)
        armature = rig_tools.find_target_armature(context, targets)
        if armature is None:
            for obj in bpy.context.scene.objects:
                if obj.type == "ARMATURE":
                    armature = obj
                    break
        if armature is None:
            self.report({"WARNING"}, tr("No CDMW armature in scene."))
            return {"CANCELLED"}
        if self.mode == "toggle_hide":
            hidden = blender_io.toggle_rig_visibility(armature)
            self.report({"INFO"}, tr("Rig hidden.") if hidden else tr("Rig shown."))
        elif self.mode == "connected":
            blender_io.set_rig_display_type(armature, "CONNECTED")
            self.report({"INFO"}, tr("Rig display set to Connected."))
        elif self.mode == "octahedral":
            blender_io.set_rig_display_type(armature, "OCTAHEDRAL")
            self.report({"INFO"}, tr("Rig display set to Octahedral."))
        else:
            blender_io.set_rig_display_type(armature, "STICK")
            self.report({"INFO"}, tr("Rig display set to Stick."))
        return {"FINISHED"}


# -- check, autofix, pose, send & direct export operators ---------------------

class CDMW_OT_check(bpy.types.Operator):
    bl_idname = "cdmw.bridge_check"
    bl_label = tr("Check Now")
    bl_description = tr("Look for problems before you send it")
    route: StringProperty(default="auto")
    target_asset_id: StringProperty(default="__auto__")
    link_id: StringProperty(default="")

    def execute(self, context):
        current = _export_session(context, self.link_id)
        if current is None:
            return {"CANCELLED"}
        target = _export_target(self, context)
        ctx = current.detect_export_context(target)
        route = str(ctx["route"]) if self.route == "auto" else self.route
        summary = current.check(route, asset_id=target)
        pieces.remember_for(current, target, summary)
        issues = [f for f in summary.get("findings", ()) if f.get("severity") != checks.INFO]
        if issues:
            self.report({"WARNING"}, checks.plain_explanation(issues[0], translate=tr))
        else:
            self.report({"INFO"}, tr("No problems found. It goes back as a full replacement.")
                        if route == "replacement" else tr("No problems found."))
        return {"FINISHED"}


class CDMW_OT_send(bpy.types.Operator):
    bl_idname = "cdmw.bridge_send"
    bl_label = tr("Send to CDMW")
    bl_description = tr("Send your changes to CDMW. They open in the Mesh Editor, Create New Item or the Clip Editor")
    route: StringProperty(default="auto")
    include_textures: BoolProperty(name=tr("Send changed textures"), default=False)
    target_asset_id: StringProperty(default="__auto__")
    link_id: StringProperty(default="")

    def execute(self, context):
        current = _export_session(context, self.link_id)
        if current is None:
            self.report({"ERROR"}, tr("Not connected to CDMW."))
            return {"CANCELLED"}
        target = _export_target(self, context)
        route = self.route
        if route == "auto":
            route = str(current.detect_export_context(target)["route"])
        if current.link_kind == "hub" and not getattr(current, "gui_running", True) and cdmw_launch_config() is not None:
            target_id = (
                current.active_pulled_asset_id(target or "")
                if route not in {"new_item", "animation"}
                else (target if target != "__auto__" else None)
            )
            summary = current.check(route, asset_id=target_id or target)
            if summary["blocked"]:
                pieces.remember_for(current, target, summary)
                self.report({"WARNING"}, tr("Not sent yet: fix what the CDMW panel shows first."))
                return {"CANCELLED"}
            ok, err = _spawn_cdmw_gui()
            if not ok:
                self.report({"ERROR"}, err)
                return {"CANCELLED"}
            session.queue_send_when_gui_ready(
                route,
                include_textures=self.include_textures,
                asset_id=target_id or target,
            )
            session.set_user_disconnected(False)
            session.note_cdmw_launched()
            ensure_timer()
            self.report({"INFO"}, tr("Starting CDMW. Blender will connect automatically."))
            return {"FINISHED"}
        try:
            message = current.send_return(route, include_textures=self.include_textures, asset_id=target)
        except session.SendRefused as exc:
            pieces.remember_for(current, target, exc.summary)
            self.report({"WARNING"}, tr("Not sent yet: fix what the CDMW panel shows first."))
            return {"CANCELLED"}
        except Exception as exc:  # noqa: BLE001 - whatever stopped it, the artist has to hear of it
            return _could_not_export(self, current, exc)
        sent_body = message.get("body", {}) if isinstance(message, dict) else {}
        tex_warns = list(sent_body.get("texture_warnings") or ())
        if tex_warns:
            self.report({"WARNING"}, str(tex_warns[0]))
        else:
            self.report({"INFO"}, tr("Sent to CDMW. Review it there."))
        return {"FINISHED"}


class CDMW_OT_export_dmm_mod(bpy.types.Operator):
    bl_idname = "cdmw.bridge_export_dmm_mod"
    bl_label = tr("Crimson Desert DMM Mod...")
    bl_translation_context = TEXT_CONTEXT
    bl_description = tr("Build a mod folder that you can switch on in DMM")

    mod_title: StringProperty(name=tr("Mod Name"), default="My_CrimsonDesert_Mod", translation_context=TEXT_CONTEXT)
    output_dir: StringProperty(name=tr("DMM Mods Folder"), subtype="DIR_PATH", default="", translation_context=TEXT_CONTEXT)
    target_asset_id: StringProperty(default="__auto__")
    link_id: StringProperty(default="")

    def invoke(self, context, event):
        current = _export_session(context, self.link_id)
        if current is None:
            self.report({"ERROR"}, tr("Not connected to CDMW."))
            return {"CANCELLED"}
        if current is not None and current.link_kind != "hub":
            self.report({"WARNING"}, tr("Send this back to CDMW and build the mod there."))
            return {"CANCELLED"}
        prefs = addon_preferences()
        if not self.output_dir:
            pref_dmm = str(getattr(prefs, "dmm_mods_folder", "") or "") if prefs is not None else ""
            hub_dmm = str(getattr(current, "dmm_mods_root", "") or "")
            self.output_dir = pref_dmm or hub_dmm or ""
        ctx = _pin_export(self, context, current)
        if not ctx:
            return {"CANCELLED"}
        name = _mod_name(ctx)
        if name:
            self.mod_title = f"{name}_Mod"
        return context.window_manager.invoke_props_dialog(self, width=480)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "mod_title")
        layout.prop(self, "output_dir")
        layout.label(text=tr("Pieces you build with the same Mod Name go into one mod."), icon="INFO")

    def execute(self, context):
        current = _export_session(context, self.link_id)
        if current is None:
            self.report({"ERROR"}, tr("Not connected to CDMW."))
            return {"CANCELLED"}
        if current.link_kind != "hub":
            self.report({"WARNING"}, tr("Send this back to CDMW and build the mod there."))
            return {"CANCELLED"}
        aid = _export_target(self, context)
        out_dir = _abspath(self.output_dir)
        try:
            current.export_direct("dmm_mod", output_path=out_dir, mod_title=self.mod_title, target_asset_id=aid)
        except session.SendRefused as exc:
            pieces.remember_for(current, aid, exc.summary)
            self.report({"WARNING"}, tr("Not written yet: fix what the CDMW panel shows first."))
            return {"CANCELLED"}
        except Exception as exc:  # noqa: BLE001 - whatever stopped it, the artist has to hear of it
            return _could_not_export(self, current, exc)
        self.report({"INFO"}, tr("Building DMM mod..."))
        return {"FINISHED"}


class CDMW_OT_export_game_file(bpy.types.Operator, ExportHelper):
    bl_idname = "cdmw.bridge_export_game_file"
    bl_label = tr("Crimson Desert Game File (.pac/.pam/.paa)...")
    bl_description = tr("Save this piece as a game file")
    filename_ext = ".pac"
    filter_glob: StringProperty(default="*.pac;*.pam;*.pamlod;*.paa", options={"HIDDEN"})
    target_asset_id: StringProperty(default="__auto__")
    link_id: StringProperty(default="")

    def invoke(self, context, event):
        current = _export_session(context, self.link_id)
        if current is None:
            self.report({"ERROR"}, tr("Not connected to CDMW."))
            return {"CANCELLED"}
        if current is not None and current.link_kind != "hub":
            self.report({"WARNING"}, tr("Send this back to CDMW and build the mod there."))
            return {"CANCELLED"}
        ctx = _pin_export(self, context, current)
        if not ctx:
            return {"CANCELLED"}
        src = str(ctx.get("source_path") or "")
        if src:
            ext = Path(src).suffix.lower() or ".pac"
            self.filename_ext = ext
            # The game only finds the file under the name it already has.
            self.filepath = Path(src.replace("\\", "/")).name
        return super().invoke(context, event)

    def execute(self, context):
        current = _export_session(context, self.link_id)
        if current is None:
            self.report({"ERROR"}, tr("Not connected to CDMW."))
            return {"CANCELLED"}
        if current.link_kind != "hub":
            self.report({"WARNING"}, tr("Send this back to CDMW and build the mod there."))
            return {"CANCELLED"}
        aid = _export_target(self, context)
        out_path = _abspath(self.filepath)
        try:
            current.export_direct("game_file", output_path=out_path, target_asset_id=aid)
        except session.SendRefused as exc:
            pieces.remember_for(current, aid, exc.summary)
            self.report({"WARNING"}, tr("Not written yet: fix what the CDMW panel shows first."))
            return {"CANCELLED"}
        except Exception as exc:  # noqa: BLE001 - whatever stopped it, the artist has to hear of it
            return _could_not_export(self, current, exc)
        self.report({"INFO"}, tr("Exporting game file..."))
        return {"FINISHED"}


class CDMW_OT_live_preview(bpy.types.Operator):
    bl_idname = "cdmw.bridge_live_preview"
    bl_label = tr("Preview in Game")
    bl_description = tr("Show this edit in the running game")

    def execute(self, context):
        hub = _hub()
        if hub is None or not hub.live_link_available:
            self.report({"WARNING"}, tr("Live Link is not connected in CDMW."))
            return {"CANCELLED"}
        try:
            hub.export_direct("live_preview")
        except session.SendRefused as exc:
            self.report({"WARNING"}, session._readable_error(exc))
            return {"CANCELLED"}
        except Exception as exc:  # noqa: BLE001 - whatever stopped it, the artist has to hear of it
            return _could_not_export(self, hub, exc)
        self.report({"INFO"}, tr("Requested Live Edit preview in game."))
        return {"FINISHED"}


class CDMW_OT_autofix(bpy.types.Operator):
    bl_idname = "cdmw.bridge_autofix"
    bl_label = tr("Fix")
    bl_description = tr("Fix this for you. One Undo takes it back")
    bl_options = {"REGISTER", "UNDO"}
    fixer: EnumProperty(items=[(name, name.replace("_", " ").title(), "") for name in autofix.FIXERS])
    link_id: StringProperty(default="")
    target_asset_id: StringProperty(default="__auto__")

    def invoke(self, context, event):
        if self.fixer in autofix.CONFIRM_FIXERS and self.fixer not in checks.DISCARDING_FIXERS.values():
            return context.window_manager.invoke_confirm(self, event)
        return self.execute(context)

    def execute(self, context):
        current = _resolve_session(self.link_id)
        if current is None:
            return {"CANCELLED"}
        selected_target = _export_target(self, context)
        if current.link_kind != "hub" and selected_target != session.MODEL_TARGET:
            selected_target = "__auto__"
        ctx = current.detect_export_context(selected_target, inspect_mesh=False)
        if ctx["kind"] in {"none", "animation"}:
            return {"CANCELLED"}
        parts = blender_io.tagged_parts(current.link_id)
        aid = str(ctx.get("asset_id") or "")
        if current.link_kind == "hub" and aid and ctx.get("kind") != "new_item":
            parts = [o for o in parts if str(o.get("cdmw_asset_id")) == aid]
        pkg = current.package
        if parts and ctx["kind"] != "new_item":
            extras = blender_io.associated_extra_objects(parts, current.link_id)
            targets = [*parts, *extras]
        else:
            targets = current.own_models()
        if pkg:
            pkg = {**pkg, "_target_link_id": current.link_id}
        else:
            pkg = {"_target_link_id": current.link_id}
        if current.link_kind == "hub" and aid:
            pkg = {
                **pkg,
                "assets": [a for a in pkg.get("assets", ()) if str(a.get("asset_id")) == aid],
                "parts": [p for p in pkg.get("parts", ()) if str(p.get("asset_id")) == aid],
            }
        if getattr(current, "rig", None) and current.rig.get("bones") and not pkg.get("rig_bones"):
            pkg = {**pkg, "rig_bones": list(current.rig.get("bones") or ())}
        try:
            result = autofix.run_fixer(self.fixer, targets, pkg, confirmed=True)
        except (RuntimeError, ValueError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        pieces.remember_for(current, selected_target, {"findings": current.detect_export_context(selected_target)["issues"]})
        self.report({"INFO"}, tr("Auto-Fix changed {count} items.", count=result["total"]))
        return {"FINISHED"}


class CDMW_OT_select(bpy.types.Operator):
    bl_idname = "cdmw.bridge_select"
    bl_label = tr("Show Me")
    bl_description = tr("Select the affected vertices")
    part: StringProperty()
    elements: StringProperty()
    use_vertex_ids: BoolProperty(default=False)
    link_id: StringProperty(default="")
    target_asset_id: StringProperty(default="__auto__")

    def execute(self, context):
        import math

        if self.link_id and not _resolve_session(self.link_id):
            return {"CANCELLED"}
        parts = blender_io.tagged_parts(self.link_id or None)
        if self.target_asset_id not in ("", "__auto__"):
            parts = [o for o in parts if o.get("cdmw_asset_id") == self.target_asset_id]
            if not parts:
                return {"CANCELLED"}
        elif not parts:
            parts = blender_io.user_models(self.link_id)
        candidates = [o for o in parts if o.name == self.part or o.get("cdmw_node_name") == self.part]
        if not candidates and parts and self.link_id:
            candidates = [o for o in blender_io.associated_extra_objects(parts, self.link_id) if o.name == self.part]
        if len(candidates) != 1:
            return {"CANCELLED"}
        obj = candidates[0]
        if not any(other == obj for other in context.view_layer.objects):
            return {"CANCELLED"}
        if context.mode == "EDIT_MESH":
            obj.update_from_editmode()
        wanted = {int(v) for v in self.elements.split(",") if v.strip().isdigit()}
        if self.use_vertex_ids:
            id_attr = obj.data.attributes.get("_CDMW_VERTEX_ID")
            if id_attr is None or len(id_attr.data) != len(obj.data.vertices):
                return {"CANCELLED"}
            wanted = {
                i for i, item in enumerate(id_attr.data)
                if math.isfinite(item.value) and int(round(item.value)) in wanted
            }
        if not wanted or max(wanted) >= len(obj.data.vertices):
            return {"CANCELLED"}
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        for other in context.view_layer.objects:
            other.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        for vertex in obj.data.vertices:
            vertex.select = vertex.index in wanted
        bpy.ops.object.mode_set(mode="EDIT")
        return {"FINISHED"}


class CDMW_OT_pose(bpy.types.Operator):
    bl_idname = "cdmw.bridge_pose"
    bl_label = tr("Test Poses")
    bl_description = tr("Pose the rig to see how the piece bends. What you send is always the rest pose")
    bl_options = {"REGISTER", "UNDO"}
    pose: StringProperty()
    link_id: StringProperty(default="")

    def execute(self, context):
        current = _resolve_session(self.link_id)
        if current is None:
            return {"CANCELLED"}
        try:
            parts = blender_io.tagged_parts(current.link_id)
            poses.apply_pose([*parts, *clipping.bodies()], current.package, self.pose)
        except KeyError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


def _link_targets(link_id: str) -> list[str]:
    global _link_targets_cache
    root = bridge_root()
    if root is None:
        return []
    reg_path = registry.registry_path(root)
    try:
        st = reg_path.stat()
        key = (str(reg_path), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        _link_targets_cache = None
        return []
    if _link_targets_cache is not None and _link_targets_cache[:3] == key:
        return list(_link_targets_cache[3].get(link_id, ()))
    mapping = {
        str(row["link_id"]): [str(t) for t in row.get("targets") or ()]
        for row in registry.read_registry(root)
        if row.get("link_id")
    }
    _link_targets_cache = (*key, mapping)
    return list(mapping.get(link_id, ()))


# -- panels ---------------------------------------------------------------------

class CDMW_PT_settings_popover(bpy.types.Panel):
    bl_idname = "CDMW_PT_settings_popover"
    bl_label = tr("CDMW Settings")
    bl_translation_context = TEXT_CONTEXT
    bl_space_type = "VIEW_3D"
    bl_region_type = "WINDOW"

    def draw(self, context):
        layout = self.layout
        prefs = addon_preferences()
        current = _current()
        state = getattr(context.scene, "cdmw_bridge", None)
        if state is not None:
            layout.label(text=tr("Rig Display"))
            layout.row().prop(state, "rig_display", expand=True)
            _draw_texture_limit(layout, state)
        if prefs is not None:
            layout.label(text=tr("Folders"))
            layout.prop(prefs, "cdmw_folder", text=tr("CDMW Folder"))
            layout.prop(prefs, "game_folder", text=tr("Game"))
            layout.prop(prefs, "dmm_mods_folder", text=tr("DMM Mods"))
            layout.prop(prefs, "auto_start_engine")
            layout.operator("cdmw.bridge_apply_preferences", text=tr("Use These Folders"), icon="FILE_REFRESH")
        row = layout.row(align=True)
        if cdmw_launch_config() is not None:
            row.operator("cdmw.bridge_launch_cdmw", text=tr("Open CDMW"), icon="PLAY")
        if current is not None:
            layout.label(text=tr("Link: {name}", name=current.link_id), icon="LINKED")
            row.operator("cdmw.bridge_disconnect", text=tr("Disconnect"), icon="X")
        else:
            row.operator("cdmw.bridge_connect", text=tr("Connect"), icon="FILE_REFRESH")


def _menu_func_import(self, context):
    self.layout.operator(CDMW_OT_import_popup.bl_idname, text=tr("Crimson Desert Game Archives..."))
    self.layout.operator(CDMW_OT_import_local.bl_idname, text=tr("Crimson Desert Local File (.pac/.pam/.paa/.cdmw)..."))


def _menu_func_export(self, context):
    self.layout.operator(CDMW_OT_export_dmm_mod.bl_idname, text=tr("Crimson Desert DMM Mod..."))
    self.layout.operator(CDMW_OT_export_game_file.bl_idname, text=tr("Crimson Desert Game File (.pac/.pam/.paa)..."))


CLASSES = (
    CDMWBridgePreferences,
    CDMWBridgeBatchItem,
    CDMWBridgeSearchItem,
    CDMWBridgeSceneState,
    CDMW_UL_search_results,
    CDMW_OT_launch_cdmw,
    CDMW_OT_apply_preferences,
    CDMW_OT_connect,
    CDMW_OT_disconnect,
    CDMW_OT_search,
    CDMW_OT_set_category,
    CDMW_OT_set_source,
    CDMW_OT_toggle_favorite,
    CDMW_OT_import_asset,
    CDMW_OT_batch_select,
    CDMW_OT_import_batch,
    CDMW_OT_cancel_batch,
    CDMW_OT_resize_textures,
    CDMW_OT_import_local,
    CDMW_OT_import_popup,
    CDMW_OT_refresh_preview,
    CDMW_OT_pull_rig,
    CDMW_OT_auto_bind,
    CDMW_OT_transfer_weights,
    CDMW_OT_clean_weights,
    CDMW_OT_mirror_weights,
    CDMW_OT_rig_display,
    CDMW_OT_check,
    CDMW_OT_send,
    CDMW_OT_export_dmm_mod,
    CDMW_OT_export_game_file,
    CDMW_OT_live_preview,
    CDMW_OT_autofix,
    CDMW_OT_select,
    CDMW_OT_pose,
    CDMW_PT_settings_popover,
)


# The tab uses the operators above, so it can only be loaded once they exist.
from . import panel  # noqa: E402
from .panel import CDMW_PT_bridge, CDMW_PT_fit, CDMW_PT_rig, CDMW_PT_textures  # noqa: E402,F401

CLASSES += panel.CLASSES


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.cdmw_bridge = PointerProperty(type=CDMWBridgeSceneState)
    bpy.types.WindowManager.cdmw_pieces = PointerProperty(type=panel.CDMWBridgePieceList)
    pieces.reset()
    bpy.types.TOPBAR_MT_file_import.append(_menu_func_import)
    if hasattr(bpy.types, "TOPBAR_MT_file_export"):
        bpy.types.TOPBAR_MT_file_export.append(_menu_func_export)
    session.register_search_callback(_sync_search_results)
    session.register_exit_handler()
    if session.on_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(session.on_depsgraph_update)
    if hasattr(bpy.app.handlers, "load_post") and session.on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(session.on_load_post)
        bpy.app.handlers.load_post.append(_on_file_loaded)
    for name in ("undo_post", "redo_post"):
        handlers = getattr(bpy.app.handlers, name, None)
        if handlers is not None and session.on_undo not in handlers:
            handlers.append(session.on_undo)
    # While add-ons are being switched on, Blender does not give them the scenes yet.
    bpy.app.timers.register(apply_import_defaults, first_interval=0.1)
    ensure_timer()


def unregister() -> None:
    clipping.turn_off()
    session.unregister_search_callback(_sync_search_results)
    previews.clear()
    if hasattr(bpy.types, "TOPBAR_MT_file_import"):
        bpy.types.TOPBAR_MT_file_import.remove(_menu_func_import)
    if hasattr(bpy.types, "TOPBAR_MT_file_export"):
        bpy.types.TOPBAR_MT_file_export.remove(_menu_func_export)
    if session.on_depsgraph_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(session.on_depsgraph_update)
    if hasattr(bpy.app.handlers, "load_post") and session.on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(session.on_load_post)
        bpy.app.handlers.load_post.remove(_on_file_loaded)
    for name in ("undo_post", "redo_post"):
        handlers = getattr(bpy.app.handlers, name, None)
        if handlers is not None and session.on_undo in handlers:
            handlers.remove(session.on_undo)
    if bpy.app.timers.is_registered(session.pump_all):
        bpy.app.timers.unregister(session.pump_all)
    for current in session.active_sessions():
        current.goodbye("add-on disabled")
    session.unregister_exit_handler()
    if hasattr(bpy.types.Scene, "cdmw_bridge"):
        del bpy.types.Scene.cdmw_bridge
    if hasattr(getattr(bpy.types, "WindowManager", None), "cdmw_pieces"):
        del bpy.types.WindowManager.cdmw_pieces
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
