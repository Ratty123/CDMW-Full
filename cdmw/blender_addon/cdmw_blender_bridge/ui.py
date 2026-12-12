"""Crimson Desert Blender Studio (v3): 3-drawer N-panel, Add-on Preferences, and File menus.

Every geometry- or weight-changing operator is registered with `UNDO`.
Zero raw link IDs or internal protocol jargon in the primary artist UI.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import textwrap
from pathlib import Path

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, IntProperty, PointerProperty, StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import autofix, blender_io, poses, previews, rig_tools, session
from .core import checks, protocol, registry
from .core.textures import TEXTURE_LIMITS, texture_limit
from .i18n import tr

_workspace: Path | None = None
_last_checks: dict[str, dict] = {}
_import_popup_width: int = 0
_suppress_search_updates: bool = False
_suppress_selection_updates: bool = False
_home_payload_cache: tuple[str, int, int, dict] | None = None
_link_targets_cache: tuple[str, int, int, dict[str, list[str]]] | None = None
_SEND_TARGET_ITEMS_CACHE: list[tuple[str, str, str, int]] = []
_SEND_TARGET_NUMBERS: dict[str, int] = {"__auto__": 0}
_TEXTURE_SIZES = [(str(pixels), label, f"{pixels} px") for pixels, label in TEXTURE_LIMITS]

_STARTER_TARGETS = {
    "Kliff 1_phm": "Kliff",
    "Damiane 2_phw": "Damiane",
    "Oongka 14_ptm": "Oongka",
}

_CATEGORY_ITEMS = [
    ("all", "All", "Show all asset types"),
    ("outfits", "Outfits", "Armor, clothing, and body parts (.pac)"),
    ("weapons", "Weapons", "Weapons and shields (.pac/.pam)"),
    ("hair", "Hair", "Hairstyles and facial hair (.pac)"),
    ("characters", "Characters", "Complete characters (.app_xml)"),
    ("animations", "Animations", "Character motion clips (.paa)"),
    ("props", "Props", "Environment props and static meshes (.pam)"),
    ("npcs", "NPCs", "Creatures and NPC meshes"),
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
    if category == "characters":
        return "character"
    if category == "animations":
        return "animation"
    return "mesh"


def _export_session(context, link_id):
    """Menu commands follow the active object. A panel or open dialog stays on its original link."""
    return _resolve_session(link_id) if link_id else _active_target_session(context, _edit(), _hub())


def _panel_target(current, ctx):
    if current.link_kind == "hub" and ctx["kind"] in {"mesh_edit", "mesh_replacement"}:
        return ctx["asset_id"]
    return "__auto__"


def _remember_checks(current, target, summary):
    _last_checks[current.link_id] = {
        "target": target, "generation": current.generation, "findings": summary.get("findings", ()),
    }


def _checked_issues(current, target):
    record = _last_checks.get(current.link_id)
    if not record or record["target"] != target or record["generation"] != current.generation:
        return []
    return [f for f in record["findings"] if f.get("severity") != checks.INFO]


def _export_target(operator, context):
    if operator.target_asset_id not in ("", "__auto__"):
        return operator.target_asset_id
    state = getattr(context.scene, "cdmw_bridge", None)
    return state.send_target if state is not None else "__auto__"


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


def _archive_pending(state, hub):
    return getattr(state, "browse_source", "") == "ARCHIVE" and bool(getattr(hub, "search_pending", False))


def _row_to_kind(item) -> str:
    ext = str(getattr(item, "ext", "") or "").lower()
    if ext == ".app_xml":
        return "character"
    if ext == ".paa":
        return "animation"
    return "mesh"


def _pull_options(state) -> dict:
    if state is None:
        return {
            "load_textures": False,
            "load_skeleton": True,
            "load_poses": True,
            "rig_display": "stick",
            "material_preview": False,
            "attach_selected_rig": False,
        }
    load_tex = bool(state.load_textures)
    load_skel = bool(state.load_skeleton)
    return {
        "load_textures": load_tex,
        "texture_max_dimension": texture_limit(getattr(state, "texture_max_dimension", 0)) if load_tex else 0,
        "load_skeleton": load_skel,
        "load_poses": bool(getattr(state, "load_poses", True)) and load_skel,
        "rig_display": str(getattr(state, "rig_display", "stick") or "stick"),
        "material_preview": bool(getattr(state, "auto_material_preview", True)) and load_tex,
        "attach_selected_rig": bool(state.attach_selected_rig),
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


def _start_batch_import(operator, hub, state) -> bool:
    if hub is None:
        operator.report({"ERROR"}, tr("Connect to CDMW first."))
        return False
    if state is None or len(state.batch_queue) == 0:
        operator.report({"WARNING"}, tr("Select one or more assets first."))
        return False
    items = [
        {
            "kind": str(getattr(item, "kind", "mesh") or "mesh"),
            "path": str(getattr(item, "path", "") or ""),
            "label": str(getattr(item, "display_name", "") or getattr(item, "name", "") or getattr(item, "path", "")),
        }
        for item in state.batch_queue
        if str(getattr(item, "path", "") or "").strip()
    ]
    if not items:
        operator.report({"WARNING"}, tr("Select one or more assets first."))
        return False
    queued = hub.pull_batch(items, options=_pull_options(state))
    if queued:
        _clear_batch_queue(state)
    if queued == 1:
        operator.report({"INFO"}, tr("Requesting asset from CDMW."))
    elif queued > 1:
        operator.report({"INFO"}, tr("Requesting {count} assets from CDMW.", count=queued))
    return queued > 0


def _draw_batch_progress(layout, hub) -> None:
    if hub is None or not hasattr(hub, "batch_status"):
        return
    bstat = hub.batch_status()
    if not (bstat.get("active") and int(bstat.get("total", 0)) > 1):
        return
    row = layout.row(align=True)
    total = int(bstat["total"])
    done = min(int(bstat.get("done", 0)) + 1, total)
    row.label(text=tr("Importing {done}/{total}...", done=done, total=total), icon="TIME")
    if int(bstat.get("remaining", 0)) > 1:
        row.operator("cdmw.bridge_cancel_batch", text=tr("Cancel"), icon="CANCEL")


def _populate_list_from_bookmarks(state, source: str) -> None:
    global _suppress_selection_updates
    bookmarks = session.load_bookmarks(bridge_root())
    rows = bookmarks.get("favorites" if source == "FAVORITES" else "recents", ())
    queued_paths = _batch_paths(state)
    _suppress_selection_updates = True
    try:
        state.search_results.clear()
        for row in rows:
            item = state.search_results.add()
            path = str(row.get("path", "") or "")
            kind = str(row.get("kind", "mesh") or "mesh")
            item.path = path
            item.name = str(row.get("name", "") or path.rsplit("/", 1)[-1])
            item.display_name = item.name
            item.ext = ".app_xml" if kind == "character" else (".paa" if kind == "animation" else Path(path).suffix.lower())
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
            item.name = str(row.get("name", "") or "")
            item.display_name = str(row.get("display_name", "") or "")
            item.ext = str(row.get("ext", "") or "")
            item.category = str(row.get("category", "") or "")
            item.selected = path in queued_paths
    finally:
        _suppress_selection_updates = False
    state.search_index = next((i for i, row in enumerate(state.search_results) if row.path == selected_path), 0)
    _request_selected_preview(state)


def _send_target_items(state, _context) -> list[tuple[str, str, str, int]]:
    hub = _hub() or _current()
    if hub is not None and hub.pulled_assets:
        choices = hub.send_target_choices()
    else:
        choices = [
            ("__auto__", tr("Auto (selection)"), tr("Send the selected or edited CDMW asset"))
        ]
    # Blender stores the number, not the identifier. A row index would
    # silently switch the target after a different mesh was deleted.
    _SEND_TARGET_ITEMS_CACHE[:] = [
        (aid, label, description, _SEND_TARGET_NUMBERS.setdefault(aid, len(_SEND_TARGET_NUMBERS)))
        for aid, label, description in choices
    ]
    saved = state.get("send_target", 0) if state is not None else 0
    if saved and all(row[3] != saved for row in _SEND_TARGET_ITEMS_CACHE):
        _SEND_TARGET_ITEMS_CACHE.append(("__missing__", tr("Import or select a mesh to export."), "", saved))
    return _SEND_TARGET_ITEMS_CACHE


def _request_current_search(state) -> None:
    if state.browse_source in {"FAVORITES", "RECENTS"}:
        _populate_list_from_bookmarks(state, state.browse_source)
        return
    hub = _hub()
    if hub is not None and hub.state == "connected" and hub.archives_loaded:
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


def _on_browse_source_changed(self, _context) -> None:
    if _suppress_search_updates:
        return
    _request_current_search(self)


def _on_search_index_changed(self, _context) -> None:
    _request_selected_preview(self)


def _on_preview_angle_changed(self, _context) -> None:
    _request_selected_preview(self, force=False)


# -- preferences & scene state --------------------------------------------------

class CDMWBridgePreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    auto_start_engine: BoolProperty(
        name="Auto-start headless CDMW engine",
        description="Start CDMW silently in the background when CDMW GUI is closed",
        default=True,
    )
    cdmw_folder: StringProperty(
        name="CDMW Folder",
        description="Folder containing CDMW.exe or workspace/blender_bridge (for manual .zip installs)",
        subtype="DIR_PATH",
        default="",
    )
    game_folder: StringProperty(
        name="Game / Package Folder",
        description="Crimson Desert installation or package root containing archives",
        subtype="DIR_PATH",
        default="",
    )
    dmm_mods_folder: StringProperty(
        name="DMM Mods Folder",
        description="Default output folder for Build DMM Mod...",
        subtype="DIR_PATH",
        default="",
    )
    default_hide_lods: BoolProperty(
        name="Hide LOD meshes by default",
        default=True,
    )
    default_load_textures: BoolProperty(
        name="Load textures on import",
        default=False,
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
        layout.operator("cdmw.bridge_apply_preferences", text=tr("Apply Engine Settings"), icon="FILE_REFRESH")


class CDMWBridgeBatchItem(bpy.types.PropertyGroup):
    path: StringProperty()
    name: StringProperty()
    display_name: StringProperty()
    kind: StringProperty(default="mesh")


class CDMWBridgeSearchItem(bpy.types.PropertyGroup):
    path: StringProperty()
    name: StringProperty()
    display_name: StringProperty()
    ext: StringProperty()
    category: StringProperty()
    selected: BoolProperty(
        name="Select",
        description="Include this asset in the batch import selection",
        default=False,
        update=_on_search_item_selected_changed,
    )


def _result_icon(item) -> str:
    ext = str(getattr(item, "ext", "") or "").lower()
    cat = str(getattr(item, "category", "") or "").lower()
    if ext == ".app_xml" or cat == "characters":
        return "ARMATURE_DATA"
    if ext == ".paa" or cat == "animations":
        return "ACTION"
    if cat == "weapons":
        return "MOD_SOLIDIFY"
    if cat == "hair":
        return "STRANDS"
    return "MESH_DATA"


class CDMWBridgeSceneState(bpy.types.PropertyGroup):
    browse_source: EnumProperty(
        name="Source",
        items=[
            ("ARCHIVE", "Archives", "Search mounted game archives"),
            ("FAVORITES", "Favorites", "Show bookmarked assets"),
            ("RECENTS", "Recents", "Show recently imported assets"),
        ],
        default="ARCHIVE",
        update=_on_browse_source_changed,
    )
    browse_category: EnumProperty(
        name="Category",
        items=_CATEGORY_ITEMS,
        default="all",
        update=_on_search_filter_changed,
    )
    search_query: StringProperty(
        name="Search",
        description="Filter meshes, outfits, characters, or animations by name or path",
        update=_on_search_filter_changed,
    )
    hide_lods: BoolProperty(
        name="Hide LODs",
        description="Hide _lod and .pamlod entries from search results",
        default=True,
        update=_on_search_filter_changed,
    )
    load_textures: BoolProperty(name="Textures", default=False)
    texture_max_dimension: EnumProperty(
        name="Texture limit",
        description="Longest edge of imported textures. CDMW uses the saved mesh export setting",
        items=[("0", "CDMW", "Use CDMW's mesh export texture limit"), *_TEXTURE_SIZES],
        default="0",
    )
    load_skeleton: BoolProperty(name="Skeleton & Weights", default=True)
    load_poses: BoolProperty(name="Test Poses", default=True)
    rig_display: EnumProperty(
        name="Rig Display",
        items=[
            ("stick", "Stick", "Thin stick bones (recommended)"),
            ("hidden", "Hidden", "Hide armature in viewport while keeping weights"),
            ("octahedral", "Octahedral", "Blender default octahedral bones"),
        ],
        default="stick",
    )
    auto_material_preview: BoolProperty(
        name="Material Preview",
        description="Switch Solid viewport to Material Preview when textures are loaded",
        default=True,
    )
    show_preview: BoolProperty(
        name="Live Preview",
        description="Render textured preview via CDMW",
        default=True,
        update=_on_search_index_changed,
    )
    preview_angle: EnumProperty(
        name="View",
        items=[
            ("front", "Front", "Front view"),
            ("back", "Back", "Back view"),
            ("left", "Left", "Left side view"),
            ("right", "Right", "Right side view"),
        ],
        default="front",
        update=_on_preview_angle_changed,
    )
    attach_selected_rig: BoolProperty(
        name="Attach to Selected Rig",
        description="Bind imported mesh onto the active Armature instead of creating a new rig",
        default=False,
    )
    show_quick_search: BoolProperty(name="Quick Archive Search", default=False)
    search_results: CollectionProperty(type=CDMWBridgeSearchItem)
    search_index: IntProperty(default=0, update=_on_search_index_changed)
    batch_queue: CollectionProperty(type=CDMWBridgeBatchItem)
    send_target: EnumProperty(
        name="Send Target",
        description="Which pulled scene asset to inspect or export",
        options={"SKIP_SAVE"},
        items=_send_target_items,
    )
    include_textures: BoolProperty(name="Include modified textures", default=False)
    dmm_mod_title: StringProperty(
        name="Mod Name",
        description="Folder name created in DMM Mods folder",
        default="My_CrimsonDesert_Mod",
    )


class CDMW_UL_search_results(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0):
        item_icon = _result_icon(item)
        if self.layout_type in {"DEFAULT", "COMPACT"}:
            row = layout.row(align=True)
            row.prop(item, "selected", text="")
            label = item.display_name or item.name or item.path
            row.label(text=label, icon=item_icon)
            sub = row.row(align=True)
            sub.alignment = "RIGHT"
            badge = item.category or item.ext.lstrip(".").upper()
            sub.label(text=badge)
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
    bl_label = "Open CDMW"
    bl_description = "Start Crimson Desert Mod Workbench so Blender can connect"

    def execute(self, context):
        ok, err = _spawn_cdmw_gui()
        if not ok:
            self.report({"ERROR"}, err)
            return {"CANCELLED"}
        session.set_user_disconnected(False)
        session._last_auto_connect = 0.0
        session._auto_connect_hub()
        ensure_timer()
        self.report({"INFO"}, tr("Starting CDMW. Blender will connect automatically."))
        return {"FINISHED"}


class CDMW_OT_apply_preferences(bpy.types.Operator):
    bl_idname = "cdmw.bridge_apply_preferences"
    bl_label = "Apply Engine Settings"
    bl_description = "Push Game Folder and DMM Mods Folder settings to the CDMW engine"

    def execute(self, context):
        prefs = addon_preferences()
        if prefs is None:
            return {"CANCELLED"}
        scene = getattr(context, "scene", None)
        state = getattr(scene, "cdmw_bridge", None) if scene is not None else None
        if state is not None:
            state.load_textures = bool(getattr(prefs, "default_load_textures", False))
            state.hide_lods = bool(getattr(prefs, "default_hide_lods", True))
        hub = _hub()
        game_dir = _abspath(getattr(prefs, "game_folder", ""))
        dmm_dir = _abspath(getattr(prefs, "dmm_mods_folder", ""))
        if hub is not None and hub.state == "connected":
            hub.send_config_update(game_root=game_dir, dmm_mods_root=dmm_dir)
            self.report({"INFO"}, tr("Updated CDMW engine settings."))
            return {"FINISHED"}
        session.set_user_disconnected(False)
        session._last_auto_connect = 0.0
        session._auto_connect_hub()
        ensure_timer()
        self.report({"INFO"}, tr("Saved settings. Starting CDMW engine..."))
        return {"FINISHED"}


class CDMW_OT_connect(bpy.types.Operator):
    bl_idname = "cdmw.bridge_connect"
    bl_label = "Reconnect"
    bl_description = "Connect or reconnect to the CDMW engine"
    link_id: StringProperty(default="")

    def execute(self, context):
        root = bridge_root()
        if root is None:
            self.report({"ERROR"}, tr("CDMW's bridge folder is unknown. Start Edit in Blender from CDMW once."))
            return {"CANCELLED"}
        session.set_user_disconnected(False)
        if self.link_id:
            session.open_link(root / self.link_id, self.link_id)
        else:
            session._last_auto_connect = 0.0
            session._auto_connect_hub()
        ensure_timer()
        return {"FINISHED"}


class CDMW_OT_disconnect(bpy.types.Operator):
    bl_idname = "cdmw.bridge_disconnect"
    bl_label = "Disconnect"
    bl_description = "Leave the CDMW link; scene objects stay in Blender"

    def execute(self, context):
        session.set_user_disconnected(True)
        for current in session.active_sessions():
            current.goodbye("user")
        return {"FINISHED"}


# -- import & browse operators --------------------------------------------------

class CDMW_OT_search(bpy.types.Operator):
    bl_idname = "cdmw.bridge_search"
    bl_label = "Search"
    bl_description = "Search Crimson Desert archives via CDMW"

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
    bl_label = "Category"
    bl_description = "Filter archive search by asset category"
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


class CDMW_OT_toggle_favorite(bpy.types.Operator):
    bl_idname = "cdmw.bridge_toggle_favorite"
    bl_label = "Bookmark"
    bl_description = "Save or remove this item from CDMW Favorites"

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
    bl_label = "Import Selected"
    bl_description = "Import the selected Crimson Desert asset into this scene"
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
        hub.pull_asset(kind or "mesh", target_path, options=_pull_options(state))
        self.report({"INFO"}, tr("Requesting asset from CDMW."))
        return {"FINISHED"}


class CDMW_OT_batch_select(bpy.types.Operator):
    bl_idname = "cdmw.bridge_batch_select"
    bl_label = "Batch Selection"
    bl_description = "Select shown items or clear the batch import queue"
    action: EnumProperty(
        items=[
            ("ALL", "Select Shown", "Select all currently listed items"),
            ("NONE", "Unselect Shown", "Unselect all currently listed items"),
            ("CLEAR", "Clear Selection", "Clear all selected items"),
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
    bl_label = "Batch Import"
    bl_description = "Import all checked assets from the browse list in sequence"

    def execute(self, context):
        hub = _hub()
        state = getattr(context.scene, "cdmw_bridge", None)
        if not _start_batch_import(self, hub, state):
            return {"CANCELLED"}
        return {"FINISHED"}


class CDMW_OT_cancel_batch(bpy.types.Operator):
    bl_idname = "cdmw.bridge_cancel_batch"
    bl_label = "Cancel Batch"
    bl_description = "Cancel remaining queued imports (lets the current item finish)"

    def execute(self, context):
        hub = _hub()
        if hub is None or not hasattr(hub, "cancel_batch_pull"):
            return {"CANCELLED"}
        dropped = int(hub.cancel_batch_pull() or 0)
        if dropped > 0:
            self.report({"INFO"}, tr("Cancelled {count} remaining imports.", count=dropped))
        else:
            self.report({"INFO"}, tr("No queued imports left to cancel."))
        return {"FINISHED"}


def _draw_texture_limit(layout, state):
    row = layout.row()
    row.enabled = bool(state.load_textures)
    row.prop(state, "texture_max_dimension", text=tr("Texture limit"))


class CDMW_OT_resize_textures(bpy.types.Operator):
    bl_idname = "cdmw.bridge_resize_textures"
    bl_label = "Resize Selected Textures"
    bl_description = "Use smaller working copies or restore the original import on selected meshes"
    bl_options = {"REGISTER", "UNDO"}

    limit: EnumProperty(
        name="Texture limit",
        items=[("0", tr("Original size"), "Restore the image imported into Blender"), *_TEXTURE_SIZES],
        default="2048",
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
    bl_label = "Crimson Desert Local File (.pac/.pam/.paa/.cdmw)..."
    bl_description = "Import a local .pac, .pam, .pamlod, .paa, or .cdmw file via CDMW"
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
    bl_label = "Refresh Preview"
    bl_description = "Re-render the selected asset preview in CDMW"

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
    elif status == "loading":
        box.label(text=tr("Rendering preview in CDMW..."), icon="TIME")
    elif status == "error":
        err = str(snap.get("error", "") or "")
        box.label(text=tr("Preview unavailable: {error}", error=err) if err else tr("Preview unavailable."), icon="ERROR")
    else:
        box.label(text=tr("Select an asset to preview."), icon="IMAGE_DATA")
    summary = str(snap.get("summary", "") or "").strip()
    if summary:
        box.label(text=summary, icon="INFO")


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


def _sidebar_preview_scale(context) -> float:
    scale = _ui_scale(context)
    region = getattr(context, "region", None)
    raw_w = int(getattr(region, "width", 0) or 0)
    if raw_w <= 0:
        return 9.0
    region_logical_w = raw_w / scale
    return round(max(7.5, min(16.0, (region_logical_w - 48.0) / 20.0)), 1)


class CDMW_OT_import_popup(bpy.types.Operator):
    bl_idname = "cdmw.bridge_import_popup"
    bl_label = "Crimson Desert Game Archives..."
    bl_description = "Browse and import Crimson Desert outfits, weapons, characters, and animations"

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
        return context.window_manager.invoke_props_dialog(self, width=width)

    def draw(self, context):
        layout = self.layout
        hub = _hub()
        state = getattr(context.scene, "cdmw_bridge", None)
        if state is None:
            return
        if hub is None:
            layout.label(text=tr("CDMW engine is starting or disconnected."), icon="INFO")
            row = layout.row(align=True)
            if cdmw_launch_config() is not None:
                row.operator("cdmw.bridge_launch_cdmw", text=tr("Open CDMW"), icon="PLAY")
            row.operator("cdmw.bridge_connect", text=tr("Connect"), icon="FILE_REFRESH")
            return

        src_row = layout.row(align=True)
        src_row.prop(state, "browse_source", expand=True)
        src_row.prop(state, "show_preview", toggle=True, icon="SHADING_RENDERED")
        src_row.operator("cdmw.bridge_import_local", text=tr("Local File..."), icon="FILE_FOLDER")

        if state.browse_source == "ARCHIVE":
            if not hub.archives_loaded:
                layout.label(text=tr("Set your Game Folder in CDMW or Add-on Preferences to browse archives."), icon="INFO")
                return
            cats = layout.row(align=True)
            for key, label, _desc in _CATEGORY_ITEMS:
                op = cats.operator("cdmw.bridge_set_category", text=tr(label), depress=(state.browse_category == key))
                op.category = key

            search_row = layout.row(align=True)
            search_row.prop(state, "search_query", text="", icon="VIEWZOOM")
            search_row.prop(state, "hide_lods", toggle=True)
            search_row.operator("cdmw.bridge_search", text="", icon="FILE_REFRESH")
            if hub.search_error:
                layout.label(text=hub.search_error, icon="ERROR")
            if _archive_pending(state, hub):
                layout.label(text=tr("Waiting for CDMW engine..."), icon="TIME")
                return

        show_preview = bool(getattr(state, "show_preview", True))
        _width, split_factor, list_rows, icon_scale = _import_popup_metrics(
            context,
            show_preview=show_preview,
            dialog_width=_import_popup_width,
        )
        if show_preview:
            split = layout.split(factor=split_factor)
            left = split.column(align=True)
            right = split.column(align=True)
            left.template_list("CDMW_UL_search_results", "", state, "search_results", state, "search_index", rows=list_rows)
            _draw_preview_box(right, state, icon_scale=icon_scale)
        else:
            list_row = layout.row()
            list_row.template_list("CDMW_UL_search_results", "", state, "search_results", state, "search_index", rows=list_rows)

        if 0 <= state.search_index < len(state.search_results):
            item = state.search_results[state.search_index]
            if item.display_name and item.display_name != item.name:
                title_row = layout.row(align=True)
                title_row.label(text=item.display_name, icon="MESH_DATA")
            info_row = layout.row(align=True)
            info_row.label(text=item.path, icon="FILE")
            info_row.operator("cdmw.bridge_toggle_favorite", text="", icon="SOLO_ON")

        batch_count = len(state.batch_queue)
        batch_row = layout.row(align=True)
        sel_sub = batch_row.row(align=True)
        sel_sub.enabled = len(state.search_results) > 0
        sel_op = sel_sub.operator("cdmw.bridge_batch_select", text=tr("Select Shown"), icon="CHECKBOX_HLT")
        sel_op.action = "ALL"
        clr_sub = batch_row.row(align=True)
        clr_sub.enabled = batch_count > 0
        clr_op = clr_sub.operator("cdmw.bridge_batch_select", text=tr("Clear"), icon="X")
        clr_op.action = "CLEAR"
        imp_sub = batch_row.row(align=True)
        imp_sub.enabled = batch_count > 0
        imp_label = tr("Batch Import ({count})", count=batch_count) if batch_count > 0 else tr("Batch Import")
        imp_sub.operator("cdmw.bridge_import_batch", text=imp_label, icon="IMPORT")
        _draw_batch_progress(layout, hub)

        opts_box = layout.box()
        opts = opts_box.row(align=True)
        opts.prop(state, "load_textures")
        opts.prop(state, "load_skeleton")
        pose_col = opts.row(align=True)
        pose_col.enabled = bool(state.load_skeleton)
        pose_col.prop(state, "load_poses")

        opts2 = opts_box.row(align=True)
        rig_col = opts2.row(align=True)
        rig_col.enabled = bool(state.load_skeleton)
        rig_col.prop(state, "rig_display", text=tr("Rig"))
        tex_prev_col = opts2.row(align=True)
        tex_prev_col.enabled = bool(state.load_textures)
        tex_prev_col.prop(state, "auto_material_preview")
        opts2.prop(state, "attach_selected_rig")
        _draw_texture_limit(opts_box, state)

    def execute(self, context):
        hub = _hub()
        state = getattr(context.scene, "cdmw_bridge", None)
        if hub is None or state is None:
            return {"CANCELLED"}
        if _archive_pending(state, hub):
            self.report({"INFO"}, tr("Waiting for CDMW engine..."))
            return {"CANCELLED"}
        if len(state.batch_queue) > 0:
            return {"FINISHED"} if _start_batch_import(self, hub, state) else {"CANCELLED"}
        if 0 <= state.search_index < len(state.search_results):
            item = state.search_results[state.search_index]
            if item.path:
                hub.pull_asset(_row_to_kind(item), item.path, options=_pull_options(state))
                self.report({"INFO"}, tr("Requesting asset from CDMW."))
                return {"FINISHED"}
        return {"CANCELLED"}


class CDMW_OT_pull_rig(bpy.types.Operator):
    bl_idname = "cdmw.bridge_pull_rig"
    bl_label = "Spawn Character Starter"
    bl_description = "Import a Crimson Desert skeleton and reference body into the scene"
    target: StringProperty()

    def execute(self, context):
        hub = _hub() or _current()
        if hub is None:
            self.report({"ERROR"}, tr("Connect to CDMW first."))
            return {"CANCELLED"}
        hub.pull_rig(self.target)
        self.report({"INFO"}, tr("Asked CDMW for {target}.", target=self.target))
        return {"FINISHED"}


# -- rigging & weights operators (Milestone 3) ----------------------------------

class CDMW_OT_auto_bind(bpy.types.Operator):
    bl_idname = "cdmw.bridge_auto_bind"
    bl_label = "Auto-Bind to Rig"
    bl_description = "Attach selected meshes to the Crimson Desert Armature and transfer weights"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        targets = rig_tools.selected_meshes(context)
        if not targets:
            self.report({"WARNING"}, tr("Select a mesh first."))
            return {"CANCELLED"}
        armature = rig_tools.find_target_armature(context, targets)
        donor = rig_tools.find_donor_mesh(context, targets)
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
    bl_label = "Transfer Weights"
    bl_description = "Copy skin weights from the reference body or selected donor mesh and clamp to 6/4 bones"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        targets = rig_tools.selected_meshes(context)
        if not targets:
            self.report({"WARNING"}, tr("Select a mesh first."))
            return {"CANCELLED"}
        donor = rig_tools.find_donor_mesh(context, targets)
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
    bl_label = "Clean & Limit Weights"
    bl_description = "Normalize weights, limit bone influences per vertex, and remap missing bones"
    bl_options = {"REGISTER", "UNDO"}
    max_influences: IntProperty(name="Max Bones", default=6, min=1, max=8)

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
    bl_label = "Mirror Weights"
    bl_description = "Mirror Left/Right bone weights across X=0"
    bl_options = {"REGISTER", "UNDO"}
    direction: EnumProperty(items=[("L_TO_R", "Left to Right", ""), ("R_TO_L", "Right to Left", "")], default="L_TO_R")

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
    bl_label = "Rig Display"
    bl_description = "Toggle armature visibility or switch between Stick and Octahedral bones"
    mode: EnumProperty(
        items=[
            ("toggle_hide", "Toggle Visibility", ""),
            ("stick", "Stick", ""),
            ("octahedral", "Octahedral", ""),
        ],
        default="stick",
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
    bl_label = "Check"
    bl_description = "Inspect the active target for export readiness"
    route: StringProperty(default="auto")
    target_asset_id: StringProperty(default="__auto__")
    link_id: StringProperty(default="")

    def execute(self, context):
        current = _export_session(context, self.link_id)
        if current is None:
            return {"CANCELLED"}
        route = self.route
        ctx = current.detect_export_context(self.target_asset_id)
        if route == "auto":
            route = str(ctx["route"])
        target = _panel_target(current, ctx) if self.target_asset_id == "__auto__" else self.target_asset_id
        summary = current.check(route, asset_id=target)
        _remember_checks(current, target, summary)
        issues = _checked_issues(current, target)
        if issues:
            self.report({"WARNING"}, checks.plain_explanation(issues[0], translate=tr))
        else:
            self.report({"INFO"}, tr(ctx["mode_label"]))
        return {"FINISHED"}


class CDMW_OT_send(bpy.types.Operator):
    bl_idname = "cdmw.bridge_send"
    bl_label = "Edit in CDMW"
    bl_description = "Send the active asset back into CDMW's Mesh Editor, Create New Item, or Clip Editor"
    route: StringProperty(default="auto")
    include_textures: BoolProperty(name="Include modified textures", default=False)
    target_asset_id: StringProperty(default="__auto__")
    link_id: StringProperty(default="")

    def execute(self, context):
        current = _export_session(context, self.link_id)
        if current is None:
            self.report({"ERROR"}, tr("Not connected to CDMW."))
            return {"CANCELLED"}
        route = self.route
        if route == "auto":
            route = str(current.detect_export_context(self.target_asset_id)["route"])
        if current.link_kind == "hub" and not getattr(current, "gui_running", True) and cdmw_launch_config() is not None:
            target_id = (
                current.active_pulled_asset_id(self.target_asset_id or "")
                if route not in {"new_item", "animation"}
                else (self.target_asset_id if self.target_asset_id and self.target_asset_id != "__auto__" else None)
            )
            summary = current.check(route, asset_id=target_id or self.target_asset_id)
            if summary["blocked"]:
                _remember_checks(current, self.target_asset_id, summary)
                self.report({"WARNING"}, tr("Send is blocked: fix the checks in the CDMW panel."))
                return {"CANCELLED"}
            ok, err = _spawn_cdmw_gui()
            if not ok:
                self.report({"ERROR"}, err)
                return {"CANCELLED"}
            session.queue_send_when_gui_ready(
                route,
                include_textures=self.include_textures,
                asset_id=target_id or self.target_asset_id,
            )
            session.set_user_disconnected(False)
            ensure_timer()
            self.report({"INFO"}, tr("Starting CDMW. Blender will connect automatically."))
            return {"FINISHED"}
        try:
            message = current.send_return(route, include_textures=self.include_textures, asset_id=self.target_asset_id)
        except session.SendRefused as exc:
            _remember_checks(current, self.target_asset_id, exc.summary)
            self.report({"WARNING"}, tr("Send is blocked: fix the checks in the CDMW panel."))
            return {"CANCELLED"}
        _last_checks.pop(current.link_id, None)
        sent_body = message.get("body", {}) if isinstance(message, dict) else {}
        tex_warns = list(sent_body.get("texture_warnings") or ())
        if tex_warns:
            self.report({"WARNING"}, str(tex_warns[0]))
        else:
            self.report({"INFO"}, tr("Sent to CDMW. Review it there."))
        return {"FINISHED"}


class CDMW_OT_export_dmm_mod(bpy.types.Operator):
    bl_idname = "cdmw.bridge_export_dmm_mod"
    bl_label = "Crimson Desert DMM Mod..."
    bl_description = "Build a ready-to-enable DMM mod folder directly from Blender"

    mod_title: StringProperty(name="Mod Name", default="My_CrimsonDesert_Mod")
    output_dir: StringProperty(name="DMM Mods Folder", subtype="DIR_PATH", default="")
    target_asset_id: StringProperty(default="__auto__")
    link_id: StringProperty(default="")

    def invoke(self, context, event):
        current = _export_session(context, self.link_id)
        if current is None:
            self.report({"ERROR"}, tr("Not connected to CDMW."))
            return {"CANCELLED"}
        if current is not None and current.link_kind != "hub":
            self.report({"WARNING"}, tr("Use Edit in CDMW to finish and build mods from an Edit in Blender session."))
            return {"CANCELLED"}
        prefs = addon_preferences()
        if not self.output_dir:
            pref_dmm = str(getattr(prefs, "dmm_mods_folder", "") or "") if prefs is not None else ""
            hub_dmm = str(getattr(current, "dmm_mods_root", "") or "")
            self.output_dir = pref_dmm or hub_dmm or ""
        ctx = _pin_export(self, context, current)
        if not ctx:
            return {"CANCELLED"}
        if ctx.get("label"):
            self.mod_title = f"{ctx['label']}_Mod"
        return context.window_manager.invoke_props_dialog(self, width=480)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "mod_title")
        layout.prop(self, "output_dir")

    def execute(self, context):
        current = _export_session(context, self.link_id)
        if current is None:
            self.report({"ERROR"}, tr("Not connected to CDMW."))
            return {"CANCELLED"}
        if current.link_kind != "hub":
            self.report({"WARNING"}, tr("Use Edit in CDMW to finish and build mods from an Edit in Blender session."))
            return {"CANCELLED"}
        aid = _export_target(self, context)
        out_dir = _abspath(self.output_dir)
        try:
            current.export_direct("dmm_mod", output_path=out_dir, mod_title=self.mod_title, target_asset_id=aid)
        except session.SendRefused as exc:
            _remember_checks(current, aid, exc.summary)
            self.report({"WARNING"}, tr("Export blocked: fix the issues shown in Export & Mod."))
            return {"CANCELLED"}
        self.report({"INFO"}, tr("Building DMM mod..."))
        return {"FINISHED"}


class CDMW_OT_export_game_file(bpy.types.Operator, ExportHelper):
    bl_idname = "cdmw.bridge_export_game_file"
    bl_label = "Crimson Desert Game File (.pac/.pam/.paa)..."
    bl_description = "Export the active asset directly as a .pac, .pam, .pamlod, or .paa file"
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
            self.report({"WARNING"}, tr("Use Edit in CDMW to finish and build mods from an Edit in Blender session."))
            return {"CANCELLED"}
        ctx = _pin_export(self, context, current)
        if not ctx:
            return {"CANCELLED"}
        src = str(ctx.get("source_path") or "")
        if src:
            ext = Path(src).suffix.lower() or ".pac"
            self.filename_ext = ext
            self.filepath = f"{ctx.get('label') or 'export'}{ext}"
        return super().invoke(context, event)

    def execute(self, context):
        current = _export_session(context, self.link_id)
        if current is None:
            self.report({"ERROR"}, tr("Not connected to CDMW."))
            return {"CANCELLED"}
        if current.link_kind != "hub":
            self.report({"WARNING"}, tr("Use Edit in CDMW to finish and build mods from an Edit in Blender session."))
            return {"CANCELLED"}
        aid = _export_target(self, context)
        out_path = _abspath(self.filepath)
        try:
            current.export_direct("game_file", output_path=out_path, target_asset_id=aid)
        except session.SendRefused as exc:
            _remember_checks(current, aid, exc.summary)
            self.report({"WARNING"}, tr("Export blocked: fix the issues shown in Export & Mod."))
            return {"CANCELLED"}
        self.report({"INFO"}, tr("Exporting game file..."))
        return {"FINISHED"}


class CDMW_OT_live_preview(bpy.types.Operator):
    bl_idname = "cdmw.bridge_live_preview"
    bl_label = "Preview in Game"
    bl_description = "Send the linked edit to Live Link in Crimson Desert"

    def execute(self, context):
        hub = _hub()
        if hub is None or not hub.live_link_available:
            self.report({"WARNING"}, tr("Live Link is not connected in CDMW."))
            return {"CANCELLED"}
        hub.export_direct("live_preview")
        self.report({"INFO"}, tr("Requested Live Edit preview in game."))
        return {"FINISHED"}


class CDMW_OT_autofix(bpy.types.Operator):
    bl_idname = "cdmw.bridge_autofix"
    bl_label = "Fix"
    bl_description = "Fix this issue automatically in one Undo step"
    bl_options = {"REGISTER", "UNDO"}
    fixer: EnumProperty(items=[(name, name.replace("_", " ").title(), "") for name in autofix.FIXERS])
    link_id: StringProperty(default="")
    target_asset_id: StringProperty(default="__auto__")

    def invoke(self, context, event):
        if self.fixer in autofix.CONFIRM_FIXERS:
            return context.window_manager.invoke_confirm(self, event)
        return self.execute(context)

    def execute(self, context):
        current = _resolve_session(self.link_id)
        if current is None:
            return {"CANCELLED"}
        selected_target = _export_target(self, context) if current.link_kind == "hub" else "__auto__"
        ctx = current.detect_export_context(selected_target, inspect_mesh=False)
        if ctx["kind"] in {"none", "animation"}:
            return {"CANCELLED"}
        parts = blender_io.tagged_parts(current.link_id)
        aid = str(ctx.get("asset_id") or "")
        if current.link_kind == "hub" and aid and ctx.get("kind") != "new_item":
            parts = [o for o in parts if str(o.get("cdmw_asset_id")) == aid]
        pkg = current.package
        if parts:
            extras = blender_io.associated_extra_objects(parts, current.link_id)
            targets = [*parts, *extras]
        else:
            targets = blender_io.user_models(current.link_id)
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
        result = autofix.run_fixer(self.fixer, targets, pkg, confirmed=True)
        ctx = current.detect_export_context(selected_target)
        recheck_id = (ctx.get("asset_id") or None) if current.link_kind == "hub" else None
        _remember_checks(current, _panel_target(current, ctx), current.check(ctx["route"], asset_id=recheck_id))
        self.report({"INFO"}, tr("Auto-Fix changed {count} items.", count=result["total"]))
        return {"FINISHED"}


class CDMW_OT_select(bpy.types.Operator):
    bl_idname = "cdmw.bridge_select"
    bl_label = "Select"
    bl_description = "Select the affected vertices"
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
    bl_label = "Test Pose"
    bl_description = "Preview a CDMW Test Pose; export always uses Rest Pose"
    bl_options = {"REGISTER", "UNDO"}
    pose: StringProperty()
    link_id: StringProperty(default="")

    def execute(self, context):
        current = _resolve_session(self.link_id)
        if current is None:
            return {"CANCELLED"}
        try:
            poses.apply_pose(blender_io.tagged_parts(current.link_id), current.package, self.pose)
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
    bl_label = "CDMW Settings"
    bl_space_type = "VIEW_3D"
    bl_region_type = "WINDOW"

    def draw(self, context):
        layout = self.layout
        prefs = addon_preferences()
        hub = _hub()
        current = _current()
        if prefs is not None:
            layout.label(text=tr("Folders"))
            layout.prop(prefs, "cdmw_folder", text=tr("CDMW Folder"))
            layout.prop(prefs, "game_folder", text=tr("Game"))
            layout.prop(prefs, "dmm_mods_folder", text=tr("DMM Mods"))
            layout.prop(prefs, "auto_start_engine")
            layout.operator("cdmw.bridge_apply_preferences", text=tr("Apply Engine Settings"), icon="FILE_REFRESH")
        row = layout.row(align=True)
        if cdmw_launch_config() is not None:
            row.operator("cdmw.bridge_launch_cdmw", text=tr("Open CDMW"), icon="PLAY")
        if current is not None:
            layout.label(text=tr("Link: {name}", name=current.link_id), icon="LINKED")
            row.operator("cdmw.bridge_disconnect", text=tr("Disconnect"), icon="X")
        else:
            row.operator("cdmw.bridge_connect", text=tr("Connect"), icon="FILE_REFRESH")
        if hub is not None and (hub.last_error or current and current.last_error):
            layout.label(text=(hub.last_error or current.last_error), icon="ERROR")


class CDMW_PT_bridge(bpy.types.Panel):
    bl_idname = "CDMW_PT_bridge"
    bl_label = "Crimson Desert (Experimental)"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "CDMW"

    def draw(self, context):
        layout = self.layout
        hub = _hub()
        current = _current()
        row = layout.row(align=True)
        if hub is not None and hub.archives_loaded:
            row.label(text=tr("Ready (Crimson Desert)"), icon="CHECKMARK")
        elif current is not None and current.state == "connected":
            row.label(text=tr("Connected to CDMW"), icon="LINKED")
        elif session.is_daemon_starting():
            row.label(text=tr("Starting CDMW engine..."), icon="SORTTIME")
        else:
            row.label(text=tr("Engine offline"), icon="INFO")
        row.popover(panel="CDMW_PT_settings_popover", text="", icon="PREFERENCES")
        if (
            hub is not None
            and getattr(hub, "bundled_addon_version", "")
            and tuple(int(p) for p in re.findall(r"\d+", str(hub.bundled_addon_version)))
            > tuple(int(p) for p in re.findall(r"\d+", str(protocol.ADDON_VERSION)))
        ):
            layout.label(
                text=tr("Bridge update available in CDMW (v{version}).", version=hub.bundled_addon_version),
                icon="ERROR",
            )

        target = _active_target_session(context, _edit(), hub)
        if target is not None:
            state = getattr(getattr(context, "scene", None), "cdmw_bridge", None)
            selected_target = state.send_target if (state is not None and target.link_kind == "hub") else "__auto__"
            ctx = target.detect_export_context(selected_target, inspect_mesh=False)
            if ctx["kind"] != "none":
                send_row = layout.row(align=True)
                send_row.scale_y = 1.15
                top_send = send_row.operator("cdmw.bridge_send", text=tr("Edit in CDMW"), icon="SCREEN_BACK")
                top_send.route = "auto" if ctx["kind"] in {"mesh_edit", "mesh_replacement"} else ctx["route"]
                top_send.link_id = target.link_id
                top_send.target_asset_id = _panel_target(target, ctx)
                top_send.include_textures = bool(state.include_textures) if state is not None else False


class CDMW_PT_import(bpy.types.Panel):
    bl_idname = "CDMW_PT_import"
    bl_label = "Import"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "CDMW"
    bl_parent_id = "CDMW_PT_bridge"

    def draw(self, context):
        layout = self.layout
        hub = _hub()
        state = getattr(context.scene, "cdmw_bridge", None)
        if state is None:
            return
        top = layout.row(align=True)
        top.scale_y = 1.2
        top.operator("cdmw.bridge_import_popup", text=tr("Browse Archives..."), icon="VIEWZOOM")
        top.operator("cdmw.bridge_import_local", text=tr("Local File..."), icon="FILE_FOLDER")
        _draw_batch_progress(layout, hub)
        layout.prop(state, "load_textures")
        _draw_texture_limit(layout, state)
        layout.operator("cdmw.bridge_resize_textures", text=tr("Resize Selected Textures..."), icon="IMAGE_DATA")

        if hub is not None:
            targets = [t for t in _link_targets(hub.link_id) if t != "open_asset"]
            if targets:
                starter_box = layout.box()
                starter_box.label(text=tr("Character Starters"), icon="ARMATURE_DATA")
                flow = starter_box.row(align=True)
                for target in targets[:3]:
                    op = flow.operator("cdmw.bridge_pull_rig", text=tr(_STARTER_TARGETS.get(target, target)))
                    op.target = target
                for extra in targets[3:6]:
                    starter_box.operator("cdmw.bridge_pull_rig", text=extra).target = extra

        layout.prop(state, "show_quick_search", toggle=True, icon="DOWNARROW_HLT" if state.show_quick_search else "RIGHTARROW")
        if state.show_quick_search:
            if hub is None:
                layout.label(text=tr("Connect to CDMW first."), icon="INFO")
                return
            layout.row().prop(state, "browse_source", expand=True)
            if state.browse_source == "ARCHIVE":
                if not hub.archives_loaded:
                    layout.label(text=tr("Set your Game Folder in Settings to browse archives."), icon="INFO")
                    return
                frow = layout.row(align=True)
                frow.prop(state, "browse_category", text="")
                frow.prop(state, "hide_lods", text=tr("No LOD"), toggle=True)
                qrow = layout.row(align=True)
                qrow.prop(state, "search_query", text="", icon="VIEWZOOM")
                qrow.operator("cdmw.bridge_search", text="", icon="FILE_REFRESH")
                if getattr(hub, "search_error", ""):
                    layout.label(text=hub.search_error, icon="ERROR")
                if _archive_pending(state, hub):
                    layout.label(text=tr("Waiting for CDMW engine..."), icon="TIME")
                    return
            layout.template_list("CDMW_UL_search_results", "", state, "search_results", state, "search_index", rows=5)
            batch_count = len(state.batch_queue)
            if len(state.search_results) > 0 or batch_count > 0:
                brow = layout.row(align=True)
                sel_col = brow.row(align=True)
                sel_col.enabled = len(state.search_results) > 0
                sel_col.operator("cdmw.bridge_batch_select", text=tr("Select Shown"), icon="CHECKBOX_HLT").action = "ALL"
                clr_col = brow.row(align=True)
                clr_col.enabled = batch_count > 0
                clr_col.operator("cdmw.bridge_batch_select", text=tr("Clear"), icon="X").action = "CLEAR"
            arow = layout.row(align=True)
            if batch_count > 0:
                arow.operator(
                    "cdmw.bridge_import_batch",
                    text=tr("Batch Import ({count})", count=batch_count),
                    icon="IMPORT",
                )
            else:
                imp_col = arow.row(align=True)
                imp_col.enabled = not hub.pull_pending and len(state.search_results) > 0
                imp_col.operator("cdmw.bridge_import_asset", text=tr("Import Selected"), icon="IMPORT")
            arow.operator("cdmw.bridge_toggle_favorite", text="", icon="SOLO_ON")
            arow.prop(state, "show_preview", text="", icon="SHADING_RENDERED", toggle=True)
            if getattr(state, "show_preview", True):
                _draw_preview_box(layout, state, icon_scale=_sidebar_preview_scale(context))
            orow = layout.row(align=True)
            orow.prop(state, "load_skeleton")
            pcol = layout.row(align=True)
            pcol.enabled = bool(state.load_skeleton)
            pcol.prop(state, "load_poses")
            pcol.prop(state, "rig_display", text=tr("Rig"))
            tprev_col = layout.row(align=True)
            tprev_col.enabled = bool(state.load_textures)
            tprev_col.prop(state, "auto_material_preview")
            layout.prop(state, "attach_selected_rig")


class CDMW_PT_rig(bpy.types.Panel):
    bl_idname = "CDMW_PT_rig"
    bl_label = "Rig & Weights"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "CDMW"
    bl_parent_id = "CDMW_PT_bridge"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        current = _resolve_session()
        targets = rig_tools.selected_meshes(context)
        pkg = current.package if current is not None else {}
        caps = rig_tools.influence_caps(targets, pkg)
        cap = "/".join(map(str, caps))
        arm = rig_tools.find_target_armature(context, targets)
        info = layout.box()
        rig_label = arm.name if arm is not None else tr("None in scene")
        info.label(text=tr("Rig: {name} | Limit: {cap} bones", name=rig_label, cap=cap), icon="BONE_DATA")
        if arm is not None:
            rdisp = info.row(align=True)
            is_hidden = bool(arm.hide_viewport or arm.hide_get())
            rdisp.operator(
                "cdmw.bridge_rig_display",
                text=tr("Show Rig") if is_hidden else tr("Hide Rig"),
                icon="HIDE_ON" if is_hidden else "HIDE_OFF",
            ).mode = "toggle_hide"
            dt = str(getattr(arm.data, "display_type", "STICK") or "STICK")
            stick_op = rdisp.operator("cdmw.bridge_rig_display", text=tr("Stick"), depress=(dt == "STICK" and not is_hidden))
            stick_op.mode = "stick"
            oct_op = rdisp.operator("cdmw.bridge_rig_display", text=tr("Octahedral"), depress=(dt == "OCTAHEDRAL" and not is_hidden))
            oct_op.mode = "octahedral"

        col = layout.column(align=True)
        col.operator("cdmw.bridge_auto_bind", text=tr("Auto-Bind to Rig"), icon="CON_ARMATURE")
        col.operator("cdmw.bridge_transfer_weights", text=tr("Transfer Weights from Body"), icon="MOD_DATA_TRANSFER")
        clean_op = col.operator("cdmw.bridge_clean_weights", text=tr("Clean & Limit ({count} Bones)", count=cap), icon="GROUP_VERTEX")
        clean_op.max_influences = max(caps)
        mrow = col.row(align=True)
        mrow.operator("cdmw.bridge_mirror_weights", text=tr("Mirror L -> R"), icon="MOD_MIRROR").direction = "L_TO_R"
        mrow.operator("cdmw.bridge_mirror_weights", text=tr("Mirror R -> L"), icon="MOD_MIRROR").direction = "R_TO_L"

        pose_source = _edit() or _hub()
        if pose_source is not None:
            names = poses.pose_names(pose_source.package)
            if len(names) > 1:
                pbox = layout.box()
                pbox.label(text=tr("Test Pose: {pose}", pose=poses.active_pose(blender_io.tagged_parts(pose_source.link_id))))
                grid = pbox.grid_flow(columns=3, align=True)
                for name in names:
                    op = grid.operator("cdmw.bridge_pose", text=tr(name))
                    op.pose = name
                    op.link_id = pose_source.link_id


class CDMW_PT_export(bpy.types.Panel):
    bl_idname = "CDMW_PT_export"
    bl_label = "Export & Mod"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "CDMW"
    bl_parent_id = "CDMW_PT_bridge"

    def draw(self, context):
        layout = self.layout
        hub = _hub()
        edit = _edit()
        state = getattr(context.scene, "cdmw_bridge", None)
        target_session = _active_target_session(context, edit, hub)
        if target_session is None:
            layout.label(text=tr("Waiting for CDMW engine..."), icon="INFO")
            return

        selected_target = state.send_target if (state is not None and target_session.link_kind == "hub") else "__auto__"
        if state is not None and hub is not None and target_session is hub and (
            len(hub.pulled_assets) > 1 or selected_target != "__auto__"
        ):
            layout.prop(state, "send_target")

        ctx = target_session.detect_export_context(selected_target, inspect_mesh=False)
        selected_target = _panel_target(target_session, ctx)
        card = layout.box()
        if ctx["kind"] == "none":
            card.label(text=tr("Import or select a mesh to export."), icon="INFO")
            return

        card.label(text=f"{ctx['label']}", icon="ACTION" if ctx["kind"] == "animation" else "MESH_DATA")
        issues = list(ctx.get("issues") or ()) or _checked_issues(target_session, selected_target)
        card.label(
            text=tr(ctx["mode_label"]),
            icon="ERROR" if issues or not ctx["ready"] else "INFO",
        )
        if ctx.get("is_kitbash"):
            if ctx.get("extra_count"):
                card.label(text=tr("Kitbash: {count} added part(s)", count=int(ctx["extra_count"])), icon="OUTLINER_OB_MESH")
            if ctx.get("kitbash_donors"):
                card.label(
                    text=tr("Donor shaders: {donors}", donors=", ".join(ctx["kitbash_donors"][:3])),
                    icon="MATERIAL",
                )
            card.label(text=tr("Use Edit in CDMW for Existing Game Materials & dye support."), icon="INFO")
        if ctx.get("baked_preview_warnings"):
            card.label(
                text=tr("Painted over a baked preview texture (flattens layered dye shader if re-imported)."),
                icon="ERROR",
            )

        for found in issues[:6]:
            line = card.row(align=True)
            line.label(text=checks.plain_explanation(found, translate=tr), icon="ERROR")
            if found.get("elements"):
                sel = line.operator("cdmw.bridge_select", text="", icon="RESTRICT_SELECT_OFF")
                sel.part, sel.elements = found["part"], ",".join(map(str, found["elements"]))
                sel.link_id = target_session.link_id
                sel.target_asset_id = selected_target
                sel.use_vertex_ids = str(found.get("code") or "") in {"HARD_EDGE", "UV_SEAM_ADDED"}
            if found.get("fixer"):
                fix = line.operator("cdmw.bridge_autofix", text=tr("Fix"))
                fix.fixer = found["fixer"]
                fix.link_id = target_session.link_id
                fix.target_asset_id = selected_target

        actions = layout.column(align=True)
        actions.scale_y = 1.15
        check_op = actions.operator("cdmw.bridge_check", icon="VIEWZOOM")
        check_op.link_id = target_session.link_id
        check_op.target_asset_id = selected_target
        if ctx["kind"] != "new_item" and target_session.link_kind == "hub":
            dmm_op = actions.operator("cdmw.bridge_export_dmm_mod", text=tr("Build DMM Mod..."), icon="PACKAGE")
            dmm_op.link_id = target_session.link_id
            dmm_op.target_asset_id = selected_target
            file_op = actions.operator("cdmw.bridge_export_game_file", text=tr("Export Game File..."), icon="EXPORT")
            file_op.link_id = target_session.link_id
            file_op.target_asset_id = selected_target
        elif ctx["kind"] != "new_item" and target_session.link_kind != "hub":
            actions.label(text=tr("Send back to Mesh Editor to apply and build your mod."), icon="INFO")

        if state is not None and ctx["kind"] in {"mesh_edit", "mesh_replacement"}:
            actions.prop(state, "include_textures")
        send_op = actions.operator("cdmw.bridge_send", text=tr("Edit in CDMW"), icon="SCREEN_BACK")
        send_op.route = "auto" if ctx["kind"] in {"mesh_edit", "mesh_replacement"} else ctx["route"]
        send_op.link_id = target_session.link_id
        send_op.target_asset_id = selected_target
        send_op.include_textures = bool(state.include_textures) if state is not None else False

        if hub is not None and hub.live_link_available:
            actions.operator("cdmw.bridge_live_preview", text=tr("Preview in Game"), icon="PLAY")

        res = target_session.last_result
        if getattr(target_session, "export_asset_id", "") == ctx.get("asset_id"):
            res = target_session.last_export_result or res
        if res and (res.get("message") or res.get("warnings") or res.get("reasons")):
            rbox = layout.box()
            if res.get("message"):
                for idx, chunk in enumerate(textwrap.wrap(str(res["message"]), width=46) or [str(res["message"])]):
                    rbox.label(text=chunk, icon=("CHECKMARK" if res.get("ok") else "ERROR") if idx == 0 else "NONE")
            for warn_text in (res.get("warnings") or ())[:4]:
                for idx, chunk in enumerate(textwrap.wrap(str(warn_text), width=46) or [str(warn_text)]):
                    rbox.label(text=chunk, icon="ERROR" if idx == 0 else "NONE")
            for reason_text in (res.get("reasons") or ())[:4]:
                for idx, chunk in enumerate(textwrap.wrap(str(reason_text), width=46) or [str(reason_text)]):
                    rbox.label(text=chunk, icon="INFO" if idx == 0 else "NONE")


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
    CDMW_PT_bridge,
    CDMW_PT_import,
    CDMW_PT_rig,
    CDMW_PT_export,
)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.cdmw_bridge = PointerProperty(type=CDMWBridgeSceneState)
    bpy.types.TOPBAR_MT_file_import.append(_menu_func_import)
    if hasattr(bpy.types, "TOPBAR_MT_file_export"):
        bpy.types.TOPBAR_MT_file_export.append(_menu_func_export)
    session.register_search_callback(_sync_search_results)
    session.register_exit_handler()
    if session.on_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(session.on_depsgraph_update)
    if hasattr(bpy.app.handlers, "load_post") and session.on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(session.on_load_post)
    ensure_timer()


def unregister() -> None:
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
    if bpy.app.timers.is_registered(session.pump_all):
        bpy.app.timers.unregister(session.pump_all)
    for current in session.active_sessions():
        current.goodbye("add-on disabled")
    session.unregister_exit_handler()
    if hasattr(bpy.types.Scene, "cdmw_bridge"):
        del bpy.types.Scene.cdmw_bridge
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
