"""The Blender side of one CDMW link.

`pump()` does all the work and is safe to call from a `bpy.app.timers`
callback (windowed Blender) or directly (background tests, `P4`).
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import time
import traceback
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

import bpy

from . import blender_io, originals, shared_rig
from .core import checks, features, mailbox, protocol, registry
from .core.names import body_label, body_of
from .i18n import tr

HEARTBEAT_SECONDS = 2.0
STATUS_SECONDS = 1.0
AUTO_CONNECT_SECONDS = 1.0
#: What to do when a piece that is asked for is already in the scene.
ON_EXISTING = ("keep", "replace", "copy")
#: Names the artist's own meshes where an asset id is expected.
MODEL_TARGET = "__model__"
#: Import choices Blender carries out itself; CDMW never needs them.
_BLENDER_ONLY_OPTIONS = frozenset({"on_existing", "share_rig"})
ACTIVE_PUMP_INTERVAL = 0.05
IDLE_PUMP_INTERVAL = 0.25
DAEMON_RETRY_SECONDS = 15.0
CDMW_CLOSE_COOLDOWN_SECONDS = 15.0
#: How long a started CDMW may take before the panel stops saying that it is starting.
CDMW_START_SECONDS = 120.0
#: A link whose CDMW has been silent for this long is not joined, whatever its process id says.
JOIN_HEARTBEAT_SECONDS = 30.0
#: Checks without a sign of life, one a second, before CDMW counts as gone. The process id decides
#: sooner; the higher number is for an id that some other program uses by now.
SILENT_CHECKS_WITHOUT_PROCESS = 2
SILENT_CHECKS = 15
#: Unanswered greetings are repeated: the answer may have gone to a Blender that just left.
HELLO_AGAIN_SECONDS = 5.0
QUEUED_SEND_SECONDS = 90.0
CAPABILITIES = (
    "edit_v1",
    "replacement_v1",
    "physics_badges_v1",
    "autofix_v1",
    "animation_v1",
    "browse_v1",
    "browse_preview_v1",
    "hub_characters",
    "hub_animations",
    "send_target_selector",
    "blender_studio_v3",
    protocol.SCENE_CAPABILITY,
)

_sessions: dict[str, "BridgeSession"] = {}
_user_disconnected = False
_last_auto_connect = 0.0
_last_daemon_start = 0.0
_daemon_cooldown_until = 0.0
_daemon_starting = False
_cdmw_launched_at = 0.0
#: Another Blender has the link to CDMW, so this one stays off it.
_used_elsewhere = False
_search_callbacks: list = []
_shutting_down = False
_pending_gui_send: dict[str, Any] | None = None
_last_hub_state: dict[str, Any] = {}
#: What CDMW was still busy with when it went away. The next link takes it over.
_cut_off: dict[str, Any] = {}


def is_daemon_starting() -> bool:
    if _user_disconnected:
        return False
    now = time.time()
    return ((_daemon_starting and now - _last_daemon_start < CDMW_START_SECONDS)
            or now - _cdmw_launched_at < CDMW_START_SECONDS / 2)


def is_user_disconnected() -> bool:
    return _user_disconnected


def is_used_elsewhere() -> bool:
    """Whether another Blender holds the link to CDMW."""

    return _used_elsewhere and hub_session() is None


def cut_off_message() -> str:
    """What did not finish because CDMW closed, or nothing."""

    return str(_cut_off.get("error") or "")


def note_cdmw_launched() -> None:
    """The user started CDMW: it registers its own link, so no engine is needed next to it."""

    global _cdmw_launched_at, _daemon_cooldown_until
    _cdmw_launched_at = time.time()
    _daemon_cooldown_until = max(_daemon_cooldown_until, _cdmw_launched_at + CDMW_START_SECONDS / 2)


def queue_send_when_gui_ready(
    route: str,
    *,
    include_textures: bool = False,
    asset_id: str = "__auto__",
) -> None:
    """Queue a Blender-to-CDMW send to flush automatically once CDMW Desktop connects."""

    global _pending_gui_send
    _pending_gui_send = {
        "route": str(route or "edit"),
        "include_textures": bool(include_textures),
        "asset_id": str(asset_id or "__auto__"),
        "queued_at": time.time(),
    }


def _bookmarks_path(root: Path | None) -> Path | None:
    if root is None:
        return None
    return Path(root) / "blender_bookmarks.json"


def load_bookmarks(root: Path | None) -> dict[str, list[dict[str, str]]]:
    path = _bookmarks_path(root)
    if path is None or not path.is_file():
        return {"favorites": [], "recents": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        favs = [r for r in data.get("favorites", ()) if isinstance(r, dict) and r.get("path")]
        recs = [r for r in data.get("recents", ()) if isinstance(r, dict) and r.get("path")]
        return {"favorites": favs[:40], "recents": recs[:20]}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"favorites": [], "recents": []}


def save_bookmarks(root: Path | None, data: Mapping[str, Any]) -> None:
    path = _bookmarks_path(root)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(data), indent=2), encoding="utf-8")
    except OSError:
        pass


def toggle_favorite(root: Path | None, asset_path: str, name: str, kind: str) -> bool:
    """Toggle `asset_path` in favorites; returns True if now favorited."""

    data = load_bookmarks(root)
    favs = [r for r in data["favorites"] if r.get("path") != asset_path]
    if len(favs) < len(data["favorites"]):
        data["favorites"] = favs
        save_bookmarks(root, data)
        return False
    favs.insert(0, {"path": asset_path, "name": name or asset_path.rsplit("/", 1)[-1], "kind": kind or "mesh"})
    data["favorites"] = favs[:40]
    save_bookmarks(root, data)
    return True


def record_recent(root: Path | None, asset_path: str, name: str, kind: str) -> None:
    if not asset_path:
        return
    data = load_bookmarks(root)
    recs = [r for r in data["recents"] if r.get("path") != asset_path]
    recs.insert(0, {"path": asset_path, "name": name or asset_path.rsplit("/", 1)[-1], "kind": kind or "mesh"})
    data["recents"] = recs[:20]
    save_bookmarks(root, data)


def set_user_disconnected(value: bool) -> None:
    global _user_disconnected
    _user_disconnected = bool(value)


#: The folders typed in Blender, for a CDMW that is not connected yet.
_folders_to_send: tuple[str, str] | None = None


def send_folders(game_root: str, dmm_mods_root: str) -> bool:
    """Tell CDMW which folders to use, now or once it connects. Returns whether it was now."""

    global _folders_to_send
    hub = hub_session()
    if hub is not None and hub.state == "connected":
        _folders_to_send = None
        hub.send_config_update(game_root=game_root, dmm_mods_root=dmm_mods_root)
        return True
    _folders_to_send = (game_root, dmm_mods_root)
    return False


def _readable_error(exc: BaseException) -> str:
    """An exception for the panel; the details are in Blender's console."""

    if isinstance(exc, SendRefused):
        found = next((f for f in exc.summary.get("findings", ()) if f.get("severity") == checks.BLOCK), None)
        return checks.plain_explanation(found, translate=tr) if found else tr("Import or select a mesh to export.")
    # Blender puts "Error: " in front of what went wrong inside an operator.
    return re.sub(r"^(?:Error: )+", "", str(exc)).strip() or type(exc).__name__


def register_search_callback(callback) -> None:
    if callback not in _search_callbacks:
        _search_callbacks.append(callback)


def unregister_search_callback(callback) -> None:
    if callback in _search_callbacks:
        _search_callbacks.remove(callback)


def _find_object_by_name(name: str):
    if not name:
        return None
    objs = getattr(getattr(bpy, "data", None), "objects", None)
    if objs is None:
        return None
    if hasattr(objs, "get"):
        return objs.get(name)
    return next((obj for obj in objs if getattr(obj, "name", None) == name), None)


def _active_armature_name() -> str:
    vl = getattr(getattr(bpy, "context", None), "view_layer", None)
    active = getattr(getattr(vl, "objects", None), "active", None)
    if active is not None and getattr(active, "type", "") == "ARMATURE":
        try:
            if active.get("cdmw_reference"):
                return ""
        except Exception:  # noqa: BLE001
            pass
        return str(getattr(active, "name", "") or "")
    return ""


def _scene_rig_display() -> str:
    """The Rig Display chosen in this scene, for the rigs that come without a choice of their own."""

    state = getattr(getattr(getattr(bpy, "context", None), "scene", None), "cdmw_bridge", None)
    return protocol.rig_display_mode(getattr(state, "rig_display", ""))


def _import_armature(target_name: str):
    """Resolve the rig chosen when the request was queued, before importing anything."""
    if not target_name:
        return None
    armature = _find_object_by_name(target_name)
    if getattr(armature, "type", "") != "ARMATURE" or armature.get("cdmw_reference"):
        raise ValueError(f"The selected rig {target_name!r} is no longer available.")
    return armature


#: The region of the open "Add from Game" window. Blender frees it when the window closes, so
#: whoever sets it must clear it at that moment.
_popup_region = None


def set_popup_region(region) -> None:
    global _popup_region
    _popup_region = region


def _tag_redraw() -> None:
    if _shutting_down:
        return
    if _popup_region is not None and hasattr(_popup_region, "tag_refresh_ui"):
        # A window that is already open shows new results and progress only when it is rebuilt.
        _popup_region.tag_refresh_ui()
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for window in getattr(wm, "windows", ()) or ():
        screen = getattr(window, "screen", None)
        for area in getattr(screen, "areas", ()) or ():
            if getattr(area, "type", "") == "VIEW_3D":
                area.tag_redraw()
            for region in getattr(area, "regions", ()) or ():
                if hasattr(region, "tag_redraw"):
                    region.tag_redraw()


def active_sessions() -> list["BridgeSession"]:
    return list(_sessions.values())


def hub_session() -> "BridgeSession | None":
    return next((s for s in _sessions.values() if s.link_kind == "hub"), None)


def edit_session() -> "BridgeSession | None":
    return next((s for s in _sessions.values() if s.link_kind != "hub"), None)


def get_session(link_id: str) -> "BridgeSession | None":
    return _sessions.get(link_id)


def selection_targets(context) -> list:
    """Blender can keep a deselected object active after a box selection."""
    selected = list(getattr(context, "selected_objects", ()) or ())
    active = getattr(context, "active_object", None)
    if active is None:
        active = getattr(getattr(getattr(context, "view_layer", None), "objects", None), "active", None)
    if active is not None and (not selected or active in selected):
        return [active, *(obj for obj in selected if obj != active)]
    return selected


class SendRefused(RuntimeError):
    def __init__(self, summary: Mapping[str, Any]) -> None:
        codes = ", ".join(summary.get("blocking_codes", ()))
        super().__init__(f"Send is blocked by: {codes}")
        self.summary = summary


@dataclass
class _SentEdit:
    fingerprints: dict[str, str]
    texture_hashes: dict[int, str]
    material_factors: dict[int, tuple]


class BridgeSession:
    def __init__(self, link_root: Path | str, link_id: str) -> None:
        if not protocol.is_valid_link_id(link_id):
            raise ValueError(f"Invalid link id {link_id!r}")
        self.root = Path(link_root)
        self.link_id = link_id
        self.link_kind = "hub" if link_id.startswith("CDMW-") else "edit"
        self.mailbox = mailbox.Mailbox(self.root, link_id, outbox=protocol.TO_CDMW, inbox=protocol.TO_BLENDER)
        self.package: dict[str, Any] = {}
        self.generation = 0
        self.synced_revision = 0
        self.baseline: dict[str, str] = {}
        self.state = "connecting"
        self.sync = "in_sync"
        self.last_result: dict[str, Any] = {}
        #: What was sent and has no answer yet: message number -> the piece in the panel's list.
        self.waiting_for: dict[int, str] = {}
        self._sent_edits: dict[int, _SentEdit] = {}
        self.last_error = ""
        #: Imports that failed, kept so the panel can offer them again.
        self.failed_pulls: list[dict[str, Any]] = []
        #: Something worth telling that is not an error, such as a piece that was left alone.
        self.notice = ""
        self.closed = False
        self._last_heartbeat = 0.0
        self._last_status = 0.0
        self._last_dirty: bool | None = None
        self._send_count = 0
        self._last_hello = 0.0
        self._last_restart = 0.0
        #: A message that cannot be read stopped the link; Reconnect goes on after it.
        self._unreadable = False
        self._read_failures = 0
        self._peer_checked = 0.0
        self._silent_checks = 0
        self._peer_pid = 0
        self.rig: dict[str, Any] = {}
        self.last_textures: list[str] = []
        #: Pieces whose geometry Blender reported changed since the last sync (cheap, may over-report).
        self.touched: set[str] = set()
        self._part_counts: Counter[str] = Counter()
        #: Pieces changed since the panel last checked them.
        self.unchecked: set[str] = set()
        #: What that check found, by the row in the panel's list.
        self.reports: dict[str, dict[str, Any]] = {}
        self._loading_package = False
        self._before_load: blender_io.SceneBefore | None = None
        # Hub browse & multi-asset state
        self.archives_loaded = False
        self.archive_entries = 0
        self.search_seq = 0
        self.search_results: list[dict[str, Any]] = []
        self.search_total = 0
        self.search_query = ""
        self.search_pending = False
        self.search_error = ""
        self.pull_pending = False
        self._pull_queue: list[dict[str, Any]] = []
        self._active_pull: dict[str, Any] | None = None
        self.batch_total: int = 0
        self.batch_done: int = 0
        self.batch_failed: int = 0
        self.batch_errors: list[str] = []
        self.batch_target_armature: str = ""
        self.pulled_assets: dict[str, dict[str, Any]] = {}
        self.active_animation: dict[str, Any] = {}
        self.game_root = ""
        self.dmm_mods_root = ""
        self.bundled_addon_version = ""
        self.live_link_available = False
        self.gui_running = True
        self.export_seq = 0
        self.export_asset_id = ""
        self.export_pending = False
        self.last_export_result: dict[str, Any] = {}
        self.preview_seq = 0
        self._checked_dead_edit_keys: set[tuple[str, int]] = set()
        _sessions[link_id] = self

    # -- lifecycle ---------------------------------------------------------
    def hello(self) -> None:
        report = blender_io.option_report()
        tested = _tested_versions()
        self.mailbox.send("hello", {
            "blender": bpy.app.version_string, "version": list(blender_io.blender_version()),
            "python": sys.version.split()[0], "background": bool(bpy.app.background), "pid": os.getpid(),
            "addon_version": protocol.ADDON_VERSION,
            "missing_options": report["missing"], "capabilities": list(CAPABILITIES),
            "version_note": features.version_note(blender_io.blender_version(), tested),
        })
        self.state = "waiting_package" if not report["missing"] else "faulted"
        self._last_hello = time.time()
        if report["missing"]:
            self.last_error = str(features.FeatureError(report["missing"]))
        elif self.link_kind != "hub" and self.package:
            self.state = "connected"  # CDMW's mesh is here already; no new one is on its way.
        self._heartbeat(force=True)

    def resume(self) -> None:
        """Go on with a link that stopped, after the message that could not be read."""

        if self._unreadable:
            bad = self.mailbox.last_received + 1
            if self.link_kind == "hub" or not self.mailbox.resume_at("package_ready", after=bad):
                self.mailbox.skip_all()
            self._unreadable = False
        self.last_error = self._drop_requests()
        self.hello()

    def _drop_requests(self) -> str:
        """Nothing that was asked of CDMW so far will be answered. Returns what the user should hear."""

        waiting = [entry for entry in (self._active_pull, *self._pull_queue)
                   if entry is not None and not entry.get("cancelled")]
        unanswered = self.export_pending or self.sync == "return_waiting"
        self._pull_queue.clear()
        self._active_pull = None
        self.pull_pending = False
        self.batch_target_armature = ""
        self.search_pending = False
        self.export_pending = False
        if self._sent_edits or self.sync == "return_waiting":
            self._sent_edits.clear()
            self.sync = "edited_in_blender" if self.touched else "in_sync"
        self.waiting_for = {}
        self.failed_pulls.extend(waiting)
        if self.failed_pulls:
            names = [str(entry.get("label") or entry["path"]) for entry in self.failed_pulls]
            return tr("The connection to CDMW ended before this was added: {name}", name=", ".join(names[:3]))
        return tr("The connection to CDMW ended before it answered. Send it again.") if unanswered else ""

    def goodbye(self, reason: str = "closed", *, redraw: bool = True, tell_cdmw: bool = True) -> None:
        """Leave the link. The scene keeps everything; the next hub link takes it over."""

        if self.closed:
            return
        if self.link_kind == "hub":
            _last_hub_state.clear()
            _last_hub_state.update({
                "link_id": self.link_id,
                "pulled_assets": {k: dict(v) for k, v in self.pulled_assets.items()},
                "package": dict(self.package) if self.package else {},
                "baseline": dict(self.baseline) if self.baseline else {},
                "active_animation": dict(self.active_animation) if self.active_animation else {},
            })
        self._pull_queue.clear()
        self._active_pull = None
        self.pull_pending = False
        self.batch_total = 0
        self.batch_done = 0
        self.batch_failed = 0
        self.batch_errors.clear()
        self.batch_target_armature = ""
        try:
            if tell_cdmw:
                self.mailbox.send("goodbye", {"reason": reason})
        finally:
            self.closed = True
            _sessions.pop(self.link_id, None)
            if redraw:
                _tag_redraw()

    def _leave_absent_cdmw(self) -> None:
        """CDMW closed or crashed: end the link and keep what it was busy with for the next one."""

        message = self._drop_requests()
        if message:
            _cut_off.update(error=message, pulls=list(self.failed_pulls))
        self.state = "closed"
        self.goodbye("cdmw_closed", tell_cdmw=False)

    def _take_over_cut_off(self) -> None:
        if not _cut_off:
            return
        self.failed_pulls = list(_cut_off.get("pulls") or ())
        self.last_error = str(_cut_off.get("error") or "")
        _cut_off.clear()

    def reset_scene_state(self) -> None:
        """Clear per-scene Hub state (after File > Open) and adopt any orphaned scene assets."""

        if self.link_kind != "hub":
            return
        self.pulled_assets.clear()
        self.package = {}
        self.baseline = {}
        self.touched.clear()
        self.unchecked.clear()
        self.reports.clear()
        self.active_animation = {}
        self.last_export_result = {}
        self.last_result = {}
        self.waiting_for = {}
        self.export_asset_id = ""
        self._sent_edits.clear()
        self.sync = "in_sync"
        self._last_dirty = None
        self.export_pending = False
        self.pull_pending = False
        self._pull_queue.clear()
        self._active_pull = None
        self.batch_total = 0
        self.batch_done = 0
        self.batch_failed = 0
        self.batch_errors.clear()
        self.batch_target_armature = ""
        self._checked_dead_edit_keys.clear()
        self._adopt_orphaned_hub_assets()

    def _load_disk_package(self, old_link: str, generation: int) -> dict[str, Any] | None:
        if not old_link or not protocol.is_valid_link_id(old_link) or int(generation) < 0:
            return None
        pkg_file = self.root.parent / old_link / "packages" / f"{int(generation):04d}" / "package.json"
        try:
            if not pkg_file.is_file():
                return None
            payload = json.loads(pkg_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        return payload if isinstance(payload, dict) else None

    def _merge_package_for_asset(self, disk_pkg: Mapping[str, Any], orig_aid: str, target_aid: str) -> None:
        if not disk_pkg:
            return
        have_a = {str(a.get("asset_id")) for a in self.package.get("assets", ())}
        merged_a = list(self.package.get("assets", ()))
        for a in disk_pkg.get("assets", ()) or ():
            if not isinstance(a, Mapping) or str(a.get("asset_id") or "") != orig_aid:
                continue
            if target_aid not in have_a:
                cloned_a = dict(a)
                cloned_a["asset_id"] = target_aid
                merged_a.append(cloned_a)
                have_a.add(target_aid)
        have_p = {(str(p.get("asset_id")), int(p.get("part_index", 0))) for p in self.package.get("parts", ())}
        merged_p = list(self.package.get("parts", ()))
        for p in disk_pkg.get("parts", ()) or ():
            if not isinstance(p, Mapping) or str(p.get("asset_id") or "") != orig_aid:
                continue
            pidx = int(p.get("part_index", 0))
            if (target_aid, pidx) not in have_p:
                cloned_p = dict(p)
                cloned_p["asset_id"] = target_aid
                merged_p.append(cloned_p)
                have_p.add((target_aid, pidx))
        base_pkg = dict(self.package) if self.package else {
            "generation": int(disk_pkg.get("generation", 0) or 0),
        }
        self.package = {**base_pkg, "assets": merged_a, "parts": merged_p}

    def _has_adoptable_orphans(self) -> bool:
        if self.link_kind != "hub":
            return False
        objects = getattr(getattr(bpy, "data", None), "objects", ()) or ()
        dead_groups: dict[str, list[Any]] = {}
        for obj in objects:
            try:
                if obj.get("cdmw_reference"):
                    continue
                old_link = obj.get("cdmw_link_id")
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(old_link, str) or not old_link or old_link == self.link_id:
                continue
            existing_sess = _sessions.get(old_link)
            if existing_sess is not None and not existing_sess.closed:
                continue
            if old_link.startswith("CDMW-"):
                return True
            if "cdmw_part_index" in obj.keys() or "cdmw_asset_id" in obj.keys():
                dead_groups.setdefault(old_link, []).append(obj)
        for old_link, group_objs in dead_groups.items():
            for o in group_objs:
                if str(o.get("cdmw_source_path") or "").strip():
                    return True
            first = group_objs[0]
            gen = int(first.get("cdmw_generation", 0) or 0)
            if (old_link, gen) in self._checked_dead_edit_keys:
                continue
            orig_aid = str(first.get("cdmw_asset_id") or "")
            disk_pkg = self._load_disk_package(old_link, gen)
            src = ""
            if disk_pkg is not None:
                src = str(
                    disk_pkg.get("source_path")
                    or (disk_pkg.get("asset_sources") or {}).get(orig_aid, "")
                    or ""
                ).strip()
            if src:
                return True
            self._checked_dead_edit_keys.add((old_link, gen))
        return False

    def _adopt_orphaned_hub_assets(self) -> bool:
        if self.link_kind != "hub":
            return False
        objects = getattr(getattr(bpy, "data", None), "objects", ()) or ()
        orphan_groups: dict[str, list[Any]] = {}
        for obj in objects:
            try:
                if obj.get("cdmw_reference"):
                    continue
                old_link = obj.get("cdmw_link_id")
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(old_link, str) or not old_link or old_link == self.link_id:
                continue
            existing_sess = _sessions.get(old_link)
            if existing_sess is None or existing_sess.closed:
                orphan_groups.setdefault(old_link, []).append(obj)

        adopted = False
        pkg_cache: dict[tuple[str, int], dict[str, Any] | None] = {}
        for old_link, group_objs in orphan_groups.items():
            is_hub_origin = old_link.startswith("CDMW-")
            group_sources = {
                str(o.get("cdmw_source_path") or "").strip()
                for o in group_objs
            } - {""}
            part_objs = [o for o in group_objs if "cdmw_part_index" in o.keys() or "cdmw_asset_id" in o.keys()]

            def _pkg_for(orig_aid: str, gen: int) -> dict[str, Any] | None:
                key = (old_link, int(gen))
                if key not in pkg_cache:
                    pkg_cache[key] = self._load_disk_package(old_link, gen)
                return pkg_cache[key]

            if not is_hub_origin:
                if not part_objs:
                    continue
                first = part_objs[0]
                first_aid = str(first.get("cdmw_asset_id") or "")
                first_gen = int(first.get("cdmw_generation", 0) or 0)
                if not group_sources:
                    disk_pkg = _pkg_for(first_aid, first_gen)
                    pkg_src = ""
                    if disk_pkg is not None:
                        pkg_src = str(
                            disk_pkg.get("source_path")
                            or (disk_pkg.get("asset_sources") or {}).get(first_aid, "")
                            or ""
                        ).strip()
                    if pkg_src:
                        group_sources.add(pkg_src)
                    else:
                        # Legacy edit-link mesh without source_path stays unlinked so user_models() offers Create New Item.
                        self._checked_dead_edit_keys.add((old_link, first_gen))
                        continue

            self._checked_dead_edit_keys = {
                k for k in self._checked_dead_edit_keys if k[0] != old_link
            }
            for o in group_objs:
                o["cdmw_link_id"] = self.link_id
                adopted = True
                try:
                    has_aid = "cdmw_asset_id" in o.keys()
                except Exception:  # noqa: BLE001
                    has_aid = False
                if not has_aid:
                    continue
                orig_aid = str(o.get("cdmw_asset_id") or "")
                if not orig_aid:
                    continue
                gen = int(o.get("cdmw_generation", 0) or 0)
                disk_pkg = _pkg_for(orig_aid, gen)
                target_aid = old_link if (not is_hub_origin and orig_aid == "asset") else orig_aid
                if target_aid != orig_aid:
                    o["cdmw_asset_id"] = target_aid
                if not str(o.get("cdmw_source_path") or "").strip():
                    recovered_src = next(iter(group_sources), "")
                    if not recovered_src and disk_pkg is not None:
                        recovered_src = str(
                            disk_pkg.get("source_path")
                            or (disk_pkg.get("asset_sources") or {}).get(orig_aid, "")
                            or ""
                        ).strip()
                    if recovered_src:
                        o["cdmw_source_path"] = recovered_src
                if disk_pkg is not None:
                    has_parts = any(
                        str(p.get("asset_id") or "") == target_aid
                        for p in (self.package.get("parts") or ())
                    )
                    if not has_parts:
                        self._merge_package_for_asset(disk_pkg, orig_aid, target_aid)

        if _last_hub_state:
            for aid, meta in (_last_hub_state.get("pulled_assets") or {}).items():
                self.pulled_assets.setdefault(str(aid), dict(meta))
            for k, val in (_last_hub_state.get("baseline") or {}).items():
                self.baseline.setdefault(str(k), str(val))
            prev_pkg = _last_hub_state.get("package") or {}
            if prev_pkg:
                if not self.package:
                    self.package = dict(prev_pkg)
                else:
                    have_a = {str(a.get("asset_id")) for a in self.package.get("assets", ())}
                    merged_a = list(self.package.get("assets", ()))
                    for a in prev_pkg.get("assets", ()):
                        if str(a.get("asset_id")) not in have_a:
                            merged_a.append(a)
                    have_p = {(str(p.get("asset_id")), int(p.get("part_index", 0))) for p in self.package.get("parts", ())}
                    merged_p = list(self.package.get("parts", ()))
                    for p in prev_pkg.get("parts", ()):
                        key = (str(p.get("asset_id")), int(p.get("part_index", 0)))
                        if key not in have_p:
                            merged_p.append(p)
                    self.package = {**self.package, "assets": merged_a, "parts": merged_p}
            if not self.active_animation and _last_hub_state.get("active_animation"):
                self.active_animation = dict(_last_hub_state["active_animation"])

        for obj in objects:
            try:
                if obj.get("cdmw_reference") or obj.get("cdmw_link_id") != self.link_id or "cdmw_asset_id" not in obj.keys():
                    continue
                aid = str(obj.get("cdmw_asset_id") or "")
            except Exception:  # noqa: BLE001
                continue
            if not aid or aid in self.pulled_assets:
                continue
            pkg_asset = next(
                (a for a in (self.package.get("assets") or ()) if isinstance(a, Mapping) and str(a.get("asset_id") or "") == aid),
                {},
            )
            src = str(obj.get("cdmw_source_path") or "")
            stem = Path(src).stem if src else str(pkg_asset.get("stem") or obj.get("cdmw_node_name") or aid)
            self.pulled_assets[aid] = {
                "asset_id": aid,
                "stem": stem,
                "display_name": str(obj.get("cdmw_display_name") or pkg_asset.get("display_name") or ""),
                "character_stem": str(obj.get("cdmw_character_stem") or ""),
                "source_path": src,
                "generation": int(obj.get("cdmw_generation", 0) or 0),
                "local_file": False,
            }
            adopted = True
        return adopted

    def _heartbeat(self, *, force: bool = False) -> None:
        now = time.time()
        if force or now - self._last_heartbeat >= HEARTBEAT_SECONDS:
            mailbox.write_heartbeat(self.root, "blender", pid=os.getpid(), extra={"link_id": self.link_id})
            self._last_heartbeat = now

    def _taken_over(self) -> bool:
        """The user connected another Blender, which wrote its own heartbeat over this one's."""

        return time.time() - self._last_heartbeat >= HEARTBEAT_SECONDS and _other_blender(self.root)

    def _cdmw_is_gone(self) -> bool:
        """Whether CDMW ended without saying so; looked at once a second."""

        now = time.monotonic()
        if now - self._peer_checked < 1.0:
            return False
        self._peer_checked = now
        beat = mailbox.read_heartbeat(self.root, "cdmw") or {}
        self._peer_pid = int(beat.get("pid") or 0) or self._peer_pid
        age = mailbox.heartbeat_age(self.root, "cdmw") if beat else None
        if age is not None and age <= protocol.HEARTBEAT_STALE_SECONDS:
            self._silent_checks = 0
            return False
        self._silent_checks += 1
        if self._peer_pid:
            from . import ui

            if not ui._pid_alive(self._peer_pid):
                return self._silent_checks >= SILENT_CHECKS_WITHOUT_PROCESS
        # A long import or export holds CDMW's heartbeat back.
        busy = self.pull_pending or self.export_pending or self.search_pending
        return not busy and self._silent_checks >= SILENT_CHECKS

    # -- the pump ------------------------------------------------------------
    def pump(self) -> list[str]:
        """Read CDMW's messages, refresh the heartbeat and status; return handled types."""

        if self.closed:
            return []
        if self._taken_over():
            self.goodbye("other_blender", tell_cdmw=False)
            return []
        handled = []
        if self.state != "faulted":
            try:
                for message in self.mailbox.receive(self._take):
                    handled.append(message["type"])
                self._read_failures = 0
            except protocol.ProtocolError as exc:
                self._unreadable = True
                self.state = "faulted"
                self._drop_requests()
                self.last_error = tr("A message from CDMW could not be read ({error}).", error=f"{exc.code}: {exc}")
            except OSError as exc:
                # A virus scanner holds a file for a moment; only trouble that lasts is worth a word.
                self._read_failures += 1
                if self._read_failures == 20:
                    self.last_error = tr("Blender cannot read CDMW's files: {error}", error=str(exc))
        if not self.closed and self._cdmw_is_gone():
            self._leave_absent_cdmw()
        if self.closed:
            return handled
        if (self.link_kind == "hub" and self.state == "waiting_package"
                and time.time() - self._last_hello >= HELLO_AGAIN_SECONDS):
            self.hello()
        self._heartbeat()
        self._report_status()
        adopted = (
            self.link_kind == "hub"
            and self.state == "connected"
            and self._has_adoptable_orphans()
            and self._adopt_orphaned_hub_assets()
        )
        if handled or adopted:
            _tag_redraw()
        return handled

    def _take(self, message: Mapping[str, Any]) -> None:
        """Handle one message. It counts as read even when that fails: again would fail again."""

        try:
            self._handle(message)
        except Exception as exc:  # noqa: BLE001 - told to the user, and to CDMW
            traceback.print_exc()
            self.last_error = _readable_error(exc)
            if message["type"] != "package_ready":
                return
            self.last_error = tr("Blender could not open what CDMW sent: {error}", error=self.last_error)
            if self.state == "waiting_package":
                self.state = "connected"
            try:
                self.mailbox.send("loaded", {"generation": message["body"].get("generation"), "assets": [],
                                             "parts": [], "error": self.last_error})
            except OSError:
                pass

    def _handle(self, message: Mapping[str, Any]) -> None:
        kind = message["type"]
        body = message["body"]
        if kind == "package_ready":
            active = self._active_pull
            if active is not None and active.get("cancelled"):
                # Stopped while CDMW was still preparing it: the answer is dropped unread.
                self._on_pull_completed(cancelled=True)
            elif active is not None:
                load_error = ""
                try:
                    self._load_package(body)
                except Exception as exc:  # noqa: BLE001 - shown with the piece it belongs to
                    traceback.print_exc()
                    load_error = _readable_error(exc)
                self._on_pull_completed(error=load_error or str(body.get("error") or ""))
            else:
                self.pull_pending = False
                self._load_package(body)
        elif kind == "hub_status":
            global _cdmw_launched_at, _daemon_starting, _pending_gui_send
            self.link_kind = "hub"
            self.state = "connected"
            _daemon_starting = False
            self._take_over_cut_off()
            was_loaded = self.archives_loaded
            self.archives_loaded = bool(body.get("archives_loaded", False))
            self.archive_entries = int(body.get("archive_entries", 0) or 0)
            self.game_root = str(body.get("game_root", "") or self.game_root)
            self.dmm_mods_root = str(body.get("dmm_mods_root", "") or self.dmm_mods_root)
            self.bundled_addon_version = str(body.get("bundled_addon_version", "") or self.bundled_addon_version)
            self.live_link_available = bool(body.get("live_link_available", False))
            self.gui_running = bool(body.get("gui_running", True))
            if self.gui_running:
                _cdmw_launched_at = 0.0
            self._adopt_orphaned_hub_assets()
            if _folders_to_send is not None:
                send_folders(*_folders_to_send)
            if _pending_gui_send is not None:
                age = time.time() - float(_pending_gui_send.get("queued_at", 0.0) or 0.0)
                if age >= QUEUED_SEND_SECONDS:
                    _pending_gui_send = None
                    self.last_error = tr("CDMW took too long to open. Send it again.")
                elif self.gui_running:
                    queued = _pending_gui_send
                    _pending_gui_send = None
                    try:
                        self.send_return(
                            str(queued.get("route") or "edit"),
                            include_textures=bool(queued.get("include_textures", False)),
                            asset_id=str(queued.get("asset_id") or "__auto__"),
                        )
                    except Exception as exc:  # noqa: BLE001
                        self.last_error = _readable_error(exc)
            if self.archives_loaded and (
                not was_loaded
                or (self.search_seq == 0 and not self.search_results and not self.search_pending)
            ):
                scene = getattr(getattr(bpy, "context", None), "scene", None)
                state = getattr(scene, "cdmw_bridge", None) if scene is not None else None
                if state is not None and getattr(state, "browse_source", "ARCHIVE") != "ARCHIVE":
                    return
                category = str(getattr(state, "browse_category", "all") or "all") if state is not None else "all"
                query = (
                    str(getattr(state, "search_query", self.search_query or "") or "")
                    if state is not None
                    else (self.search_query or "")
                )
                hide_lods = bool(getattr(state, "hide_lods", True)) if state is not None else True
                search_kind = "character" if category == "characters" else ("animation" if category == "animations" else "mesh")
                self.request_search(search_kind, query, category=category, ext="all", hide_lods=hide_lods)
        elif kind == "export_result":
            if not self.export_pending or int(body.get("request_id") or 0) != self.export_seq:
                return
            self.export_pending = False
            self.last_export_result = dict(body)
        elif kind == "search_results":
            req_id = int(body.get("request_id", 0) or 0)
            if self.search_seq and req_id != self.search_seq:
                return
            self.search_pending = False
            self.search_results = list(body.get("results") or ())
            self.search_total = int(body.get("total", 0) or 0)
            self.search_query = str(body.get("query", "") or "")
            self.search_error = str(body.get("error", "") or "")
            for cb in list(_search_callbacks):
                try:
                    cb(self)
                except Exception:  # noqa: BLE001
                    pass
        elif kind == "preview_ready":
            from . import previews

            previews.on_preview_ready(self, body)
        elif kind == "scene_command":
            from . import remote

            self.mailbox.send("scene_report", remote.run(self, body))
        elif kind == "return_result":
            from . import textures

            seq = int(body.get("return_seq", 0))
            # Sending a piece again makes CDMW drop the earlier send. That is not news about the piece.
            replaced = body.get("outcome") == "superseded" and seq not in self.waiting_for
            piece = self.waiting_for.pop(seq, "")
            if not replaced:
                self.last_result = {**body, "piece": piece}
            sent = self._sent_edits.pop(seq, None)
            if body.get("outcome") == "applied":
                self.synced_revision = int(body.get("synced_revision", self.synced_revision) or 0)
                if sent is not None:
                    pieces = set(sent.fingerprints)
                    textures.refresh_pixel_hashes(
                        blender_io.tagged_parts(self.link_id), sent.texture_hashes, sent.material_factors,
                    )
                    self.baseline.update(sent.fingerprints)
                    self.touched.difference_update(pieces)
                    self.touched.update(self.dirty_assets(pieces=pieces))
                    self.unchecked.update(pieces)
                    self._last_dirty = None
                self.sync = "edited_in_blender" if self.touched else "in_sync"
            elif body.get("outcome") == "superseded" and not replaced:
                self.sync = "cdmw_changed"
            elif self.sync == "return_waiting":
                self.sync = "edited_in_blender" if self.touched else "in_sync"
            if self._sent_edits or self.waiting_for:
                self.sync = "return_waiting"
        elif kind == "cdmw_changed":
            self.sync = "both_changed" if self._dirty() else "cdmw_changed"
        elif kind == "texture_update":
            from . import textures

            # A host-originated image refresh is not a local Blender edit.
            # Refresh only the matching pieces whose geometry is still clean.
            # Looking at acknowledged image hashes in both snapshots keeps
            # unrelated paint strokes and pending scalar edits dirty.
            targets = {(str(ref.get("asset_id")), int(ref.get("part_index", -1)))
                       for ref in body.get("files", ()) if ref.get("role") == "texture"}
            pieces = {
                str(obj.get("cdmw_piece") or obj["cdmw_asset_id"])
                for obj in blender_io.tagged_parts(self.link_id)
                if (str(obj["cdmw_asset_id"]), int(obj["cdmw_part_index"])) in targets
            }
            before = self._fingerprints(pieces=pieces, include_textures=False)
            clean = {piece for piece, value in before.items() if self.baseline.get(piece) == value}
            textures.apply_texture_update(self, body)
            if clean:
                self.baseline.update(self._fingerprints(pieces=clean, include_textures=False))
        elif kind == "link_closing":
            if body.get("restart") and time.time() - self._last_restart > HELLO_AGAIN_SECONDS:
                # CDMW could not read a message and goes on from the next greeting.
                self._last_restart = time.time()
                self._drop_requests()
                self.last_error = tr("CDMW could not read the last message. Send it again.")
                self.hello()
                return
            global _daemon_cooldown_until
            _daemon_cooldown_until = max(_daemon_cooldown_until, time.time() + CDMW_CLOSE_COOLDOWN_SECONDS)
            self._leave_absent_cdmw()

    def _load_package(self, body: Mapping[str, Any]) -> None:
        if body.get("error"):
            # A rig or body CDMW could not send; nothing in the scene changes.
            self.last_error = str(body["error"])
            self.state = "connected"
            return
        if body.get("kind") == "outfit_pieces":
            self._queue_outfit(body)
            return
        self._loading_package = True
        try:
            with blender_io.paused_editing() as pause:
                known = dict(self.pulled_assets)
                self._before_load = before = blender_io.SceneBefore()
                try:
                    label = self._load_package_files(body, pause)
                except Exception:
                    # Half an import is worse than none, above all when it was to replace an edited piece.
                    self.pulled_assets = known
                    before.undo()
                    raise
                before.finish()
                if label:
                    blender_io.push_undo(tr("Import {name}", name=label))
        finally:
            self._loading_package = False

    def _load_package_files(self, body: Mapping[str, Any], pause) -> str:
        """Bring one package into the scene; return its name, or nothing when it changed nothing."""

        refs = {str(ref.get("role")): ref for ref in body.get("files", ()) if ref.get("role") in {"package", "reference"}}
        package_path = protocol.resolve_payload(self.root, refs["package"])
        package = json.loads(package_path.read_text(encoding="utf-8"))
        if package.get("kind") == "rig":
            blender_io.load_rig(protocol.resolve_payload(self.root, refs["reference"]),
                                target=str(package.get("target") or ""), rig_display=_scene_rig_display())
            self.rig = {"target": package.get("target"), "bones": list(package.get("rig_bones") or ())}
            self.last_error = ""
            self.state = "connected"
            self.mailbox.send("loaded", {"generation": int(package["generation"]), "assets": [], "parts": [],
                                         "rig": package.get("target")})
            return body_label(str(package.get("target") or ""))
        if package.get("kind") in {"animation", "pulled_animation"}:
            asset_refs = {str(ref.get("asset_id")): ref for ref in body.get("files", ()) if ref.get("role") == "asset"}
            asset_meta = (package.get("assets") or [{"asset_id": "animation"}])[0]
            ref = asset_refs[str(asset_meta["asset_id"])]
            generation = int(package["generation"])
            glb_file = protocol.resolve_payload(self.root, ref)
            if package.get("kind") == "pulled_animation":
                target = _import_armature(self.batch_target_armature)
                if target is not None:
                    bpy.context.view_layer.objects.active = target
                loaded = blender_io.load_pulled_animation(glb_file, package, link_id=self.link_id, generation=generation,
                                                          rig_display=_scene_rig_display())
                self.active_animation = {
                    "asset_id": str(asset_meta["asset_id"]),
                    "clip_name": str(package.get("clip_name") or package.get("source") or "animation"),
                    "source_path": str(package.get("source_path") or ""),
                    "skeleton_path": str(package.get("skeleton_path") or ""),
                    "generation": generation,
                }
                if not self.package:
                    self.package = package
            else:
                loaded = blender_io.load_animation(glb_file, package, link_id=self.link_id, generation=generation,
                                                   rig_display=_scene_rig_display())
                self.package = package
                self.generation = generation
                self.synced_revision = int(package.get("mesh_revision", 0) or 0)
                self.baseline = {}
                self.touched = set()
                self.sync = "in_sync"
            self.state = "connected"
            self.last_error = ""
            self.mailbox.send("loaded", {
                "generation": generation,
                "assets": [str(asset_meta["asset_id"])],
                "parts": [],
                "objects": len(loaded),
            })
            return str(package.get("clip_name") or package.get("source") or "")
        asset_refs = {str(ref.get("asset_id")): ref for ref in body.get("files", ()) if ref.get("role") == "asset"}
        generation = int(package["generation"])
        is_append = bool(package.get("kind") in {"pulled_mesh", "pulled_character"} or package.get("append"))
        if is_append:
            package = self._settle_existing(package)
            if not package["assets"]:
                self.state = "connected"
                self.mailbox.send("loaded", {"generation": generation, "assets": [], "parts": []})
                return ""
        existing = blender_io.tagged_parts(self.link_id)
        replaced = set() if is_append else self._edits_to_replace(existing)
        attach_armature = None
        if package.get("attach_selected_rig"):
            target_name = self.batch_target_armature if self._active_pull else _active_armature_name()
            attach_armature = _import_armature(target_name)
        loaded = []
        all_imported = []
        came_back: list[list] = []
        image_hashes: dict[int, str] = {}
        source_path = str(package.get("source_path", "") or "")
        asset_sources = dict(package.get("asset_sources") or {})
        char_stem = str(package.get("character_stem") or "")
        send_opts = dict(package.get("send_options") or {})
        # What was asked for here is drawn as chosen here: a CDMW from before 3.4 answers Connected with sticks.
        rig_display = _scene_rig_display() if is_append else protocol.rig_display_mode(send_opts.get("rig_display"))
        for asset in package["assets"]:
            aid = str(asset["asset_id"])
            glb = protocol.resolve_payload(self.root, asset_refs[aid])
            piece_source_path = str(asset_sources.get(aid, source_path) or "")
            mine = [o for o in existing if str(o.get("cdmw_asset_id")) == aid]
            if mine:
                created = blender_io.import_glb(glb)
                updated = blender_io.bring_back_parts(mine, created, package, asset, link_id=self.link_id,
                                                      generation=generation)
                updated += blender_io.update_in_place(mine, [obj for obj in created if blender_io.is_alive(obj)
                                                             and obj not in updated])
                originals.drop_object_edits(obj for obj in updated if self._piece_of(obj) in replaced)
                rows = [r for r in package.get("parts", ()) if str(r.get("asset_id")) == aid]
                for obj in updated:
                    obj["cdmw_generation"] = generation
                    if piece_source_path:
                        obj["cdmw_source_path"] = piece_source_path
                    if char_stem:
                        obj["cdmw_character_stem"] = char_stem
                    # Materials live on the mesh datablock, so the swapped-in ones need provenance and normal flip.
                    blender_io.store_material_provenance(obj, rows)
                    blender_io.wire_pbr_material(obj, rows)
                from . import textures

                textures.mark_sources(updated, hash_cache=image_hashes)
                originals.remember(updated)
                loaded.extend(updated)
                all_imported.extend(updated)
            else:
                new_objs = blender_io.load_asset(
                    glb,
                    package,
                    asset,
                    link_id=self.link_id,
                    generation=generation,
                    root_subcollection=char_stem,
                    rig_display=rig_display,
                    image_hashes=image_hashes,
                )
                all_imported.extend(new_objs)
                if not is_append and self.package:
                    came_back.append(new_objs)  # All of it was deleted here; its rig may still be in the scene.
                for obj in new_objs:
                    if piece_source_path:
                        obj["cdmw_source_path"] = piece_source_path
                    if char_stem:
                        obj["cdmw_character_stem"] = char_stem
                    if obj.type == "MESH" and "cdmw_part_index" in obj.keys():
                        loaded.append(obj)
            if is_append:
                self.pulled_assets[aid] = {
                    "asset_id": aid,
                    "stem": str(asset.get("stem") or aid),
                    "display_name": str(asset.get("display_name") or package.get("display_name") or ""),
                    "character_stem": char_stem,
                    "source_path": piece_source_path,
                    "generation": generation,
                    "local_file": bool(package.get("local_file", False)),
                }
        outfit = str((self._active_pull or {}).get("outfit_name") or "")
        if outfit and is_append:
            for obj in loaded:
                obj["cdmw_outfit"] = outfit
        if attach_armature is not None and all_imported:
            blender_io.attach_meshes_to_armature(all_imported, attach_armature)
            vl_objs = getattr(getattr(getattr(bpy, "context", None), "view_layer", None), "objects", None)
            if vl_objs is not None:
                try:
                    vl_objs.active = attach_armature
                except Exception:  # noqa: BLE001
                    pass
        elif package.get("fuse_armature") and char_stem and all_imported:
            blender_io.fuse_character_armatures(all_imported, char_stem, rig_display=rig_display)
        elif package.get("kind") == "pulled_mesh" and self._pull_choice("share_rig", True) and all_imported:
            self._keep_added_parts()
            shared_rig.join(all_imported, name=shared_rig.rig_name(source_path))
        for objects in came_back:
            shared_rig.rejoin(objects)
        if send_opts.get("material_preview"):
            blender_io.set_viewport_shading("MATERIAL")
        if int(package.get("models_in_file") or 1) > 1:
            self.notice = tr("That file holds {count} models. Only {name} was added.",
                             count=int(package["models_in_file"]), name=str(package.get("source") or ""))
        elif package.get("rig_missing"):
            self.notice = tr("CDMW found no skeleton that fits {name}, so it came without a rig. Its weights stay in "
                             "CDMW and are kept when you send it back.",
                             name=str(package.get("display_name") or package.get("source") or ""))
        if not is_append:
            self._note_recent(source_path, str(package.get("display_name") or package.get("source") or ""), "mesh")
        if "reference" in refs and not any(o.get("cdmw_reference") for o in bpy.data.objects):
            blender_io.load_reference(protocol.resolve_payload(self.root, refs["reference"]))
        if is_append and self.package:
            incoming_ids = {str(a["asset_id"]) for a in package.get("assets", ())}
            merged_assets = [a for a in self.package.get("assets", ()) if str(a.get("asset_id")) not in incoming_ids]
            merged_assets.extend(package.get("assets", ()))
            merged_parts = [p for p in self.package.get("parts", ()) if str(p.get("asset_id")) not in incoming_ids]
            merged_parts.extend(package.get("parts", ()))
            merged_poses = dict(self.package.get("test_poses") or {})
            if package.get("test_poses"):
                merged_poses = dict(package["test_poses"])
            self.package = {
                **package,
                "assets": merged_assets,
                "parts": merged_parts,
                **({"test_poses": merged_poses} if merged_poses else {}),
            }
        else:
            self.package = package
        self.generation = generation
        self.last_error = ""
        if replaced:
            self.notice = tr("CDMW sent this piece again and it took the place of your changes. "
                             "Undo brings them back.")
        if isinstance(package.get("start"), dict):
            pause.forget()
            _start_mode(loaded, package.get("start"))
        self.synced_revision = int(package.get("mesh_revision", 0) or 0)
        loaded_pieces = {str(o.get("cdmw_piece") or o["cdmw_asset_id"]) for o in loaded}
        if is_append and self.baseline and loaded_pieces:
            self._forget_pending_edits(loaded_pieces)
            self.baseline.update(self._fingerprints(image_hashes=image_hashes, pieces=loaded_pieces))
            self.touched.difference_update(loaded_pieces)
            self.unchecked.difference_update(loaded_pieces)
            self.sync = "edited_in_blender" if self.touched else "in_sync"
        else:
            self._sent_edits.clear()
            self.baseline = self._fingerprints(image_hashes=image_hashes)
            self.touched = set()
            self.unchecked.clear()
            self.sync = "in_sync"
        self._part_counts = Counter(self._piece_of(obj) for obj in blender_io.tagged_parts(self.link_id))
        for obj in loaded:
            self.reports.pop(str(obj["cdmw_asset_id"]), None)
            self.reports.pop(str(obj.get("cdmw_piece") or ""), None)
        if self._sent_edits:
            self.sync = "return_waiting"
        self.state = "connected"
        self.mailbox.send("loaded", {
            "generation": generation, "assets": [a["asset_id"] for a in package["assets"]],
            "parts": [{"asset_id": o["cdmw_asset_id"], "part_index": int(o["cdmw_part_index"]),
                       "object": o.name} for o in loaded],
        })
        label = str(package.get("display_name") or package.get("source") or Path(source_path).stem)
        return label or str(package["assets"][0].get("stem") or "CDMW")

    def _next_copy(self, path: str) -> int:
        """The number for another copy of a piece, or 0 while the scene has none."""

        wanted = path.replace("\\", "/").strip("/").lower()
        same = {aid for aid, info in self.pulled_assets.items()
                if str(info.get("source_path") or "").replace("\\", "/").strip("/").lower() == wanted}
        live = {str(obj.get("cdmw_asset_id") or "") for obj in blender_io.tagged_parts(self.link_id)}
        if not same & live:
            return 0
        # Numbers of deleted copies stay taken, because an Undo can bring those back.
        used = {int(aid.rsplit("-c", 1)[1]) for aid in same if aid.rsplit("-c", 1)[-1].isdigit() and "-c" in aid}
        return next(number for number in range(2, len(used) + 3) if number not in used)

    def _pull_choice(self, name: str, default: Any) -> Any:
        return ((self._active_pull or {}).get("options") or {}).get(name, default)

    def _settle_existing(self, package: Mapping[str, Any]) -> dict[str, Any]:
        """Decide about pieces that are already in the scene before anything is loaded over them.

        Without a choice, a piece the artist has not touched is refreshed in place and an
        edited one is left alone. "replace" takes the old piece out of the way first, so nothing
        of the edit lingers on the new one, such as a modifier or a moved object.
        """

        choice = str(self._pull_choice("on_existing", ""))
        live: dict[str, list] = {}
        for obj in blender_io.tagged_parts(self.link_id):
            live.setdefault(str(obj.get("cdmw_asset_id") or ""), []).append(obj)
        clashes = [str(asset["asset_id"]) for asset in package["assets"] if str(asset["asset_id"]) in live]
        if not clashes:
            return dict(package)
        if choice == "copy":
            raise RuntimeError(tr("This CDMW version cannot add a second copy. Update CDMW, or replace the piece."))
        kept: list[str] = []
        for aid in clashes:
            if choice == "replace":
                self._before_load.set_aside(live[aid])
                originals.hide(aid)
            elif choice == "keep" or self._piece_is_edited(live[aid]):
                kept.append(aid)
        if not kept:
            return dict(package)
        names = [str(asset.get("display_name") or asset.get("stem") or asset["asset_id"])
                 for asset in package["assets"] if str(asset["asset_id"]) in kept]
        self.notice = tr("Kept your {name}. To start over, choose Replace when you add it again.",
                         name=", ".join(names[:3]))
        return {
            **package,
            "assets": [a for a in package["assets"] if str(a["asset_id"]) not in kept],
            "parts": [row for row in package.get("parts", ()) if str(row.get("asset_id")) not in kept],
        }

    @staticmethod
    def _piece_of(obj) -> str:
        return str(obj.get("cdmw_piece") or obj.get("cdmw_asset_id") or "")

    def _edits_to_replace(self, objects: list) -> set[str]:
        """Pieces of an edit link with changes CDMW has not taken, just before it sends them anew."""

        if not self.baseline or not objects:
            return set()
        self._note_deleted_parts()
        lost = set(self.baseline) - {self._piece_of(obj) for obj in objects}
        return set(self.dirty_assets(pieces=set(self.touched) | lost))

    def _piece_is_edited(self, objects: list) -> bool:
        pieces = {str(obj.get("cdmw_piece") or obj["cdmw_asset_id"]) for obj in objects}
        return bool(self.dirty_assets(pieces=pieces))

    def _keep_added_parts(self) -> None:
        """Note which piece each added mesh belongs to while only one piece can claim it.

        A mesh bound to the armature counts as part of the piece on that armature. Once several
        pieces share it, that alone no longer says which one.
        """

        claims: dict[str, set[str]] = {}
        by_asset: dict[str, list] = {}
        for obj in blender_io.tagged_parts(self.link_id):
            by_asset.setdefault(str(obj.get("cdmw_asset_id") or ""), []).append(obj)
        for aid, parts in by_asset.items():
            for extra in self._associated_extras(parts):
                claims.setdefault(extra.name, set()).add(aid)
        for name, owners in claims.items():
            obj = bpy.data.objects.get(name)
            if obj is not None and len(owners) == 1 and "cdmw_part_index" not in obj.keys():
                obj[blender_io.ADDED_TO] = next(iter(owners))

    # -- dirty tracking --------------------------------------------------------
    def _forget_pending_edits(self, pieces: set[str]) -> None:
        # A newer send or a refreshed package supersedes the earlier review.
        for seq, previous in list(self._sent_edits.items()):
            if not pieces.isdisjoint(previous.fingerprints):
                del self._sent_edits[seq]

    def _fingerprints(
        self,
        *,
        image_hashes: dict[int, str] | None = None,
        pieces: set[str] | None = None,
        include_textures: bool = True,
    ) -> dict[str, str]:
        from . import material_factors, textures

        try:
            import numpy as np
        except ImportError:
            np = None

        rows: dict[str, hashlib._Hash] = {}
        tex_hashes = image_hashes if image_hashes is not None else {}
        for obj in blender_io.tagged_parts(self.link_id):
            # Keyed by worn-set piece, so only the pieces the artist touched go back.
            piece_key = str(obj.get("cdmw_piece") or obj["cdmw_asset_id"])
            if pieces is not None and piece_key not in pieces:
                continue
            digest = rows.setdefault(piece_key, hashlib.sha256())
            mesh = obj.data
            n_verts = len(mesh.vertices)
            n_polys = len(mesh.polygons)
            n_loops = len(getattr(mesh, "loops", ()))

            if np is not None:
                coords = np.empty(n_verts * 3, dtype="<f4")
                if n_verts:
                    mesh.vertices.foreach_get("co", coords)
                digest.update(memoryview(coords))
            else:
                coords_list = [0.0] * (n_verts * 3)
                if n_verts:
                    mesh.vertices.foreach_get("co", coords_list)
                digest.update(struct.pack(f"<{len(coords_list)}f", *coords_list))

            if np is not None and hasattr(mesh, "loops") and hasattr(mesh.loops, "foreach_get") and hasattr(mesh.polygons, "foreach_get"):
                loop_verts = np.empty(n_loops, dtype="<u4")
                if n_loops:
                    mesh.loops.foreach_get("vertex_index", loop_verts)
                loop_starts = np.empty(n_polys, dtype="<u4")
                loop_totals = np.empty(n_polys, dtype="<u4")
                if n_polys:
                    mesh.polygons.foreach_get("loop_start", loop_starts)
                    mesh.polygons.foreach_get("loop_total", loop_totals)
                digest.update(memoryview(loop_verts))
                digest.update(memoryview(loop_starts))
                digest.update(memoryview(loop_totals))
            else:
                poly_verts = [v for poly in mesh.polygons for v in poly.vertices]
                digest.update(struct.pack(f"<{len(poly_verts)}I", *poly_verts))

            for uv_layer in tuple(mesh.uv_layers)[:2]:
                if np is not None:
                    uv_arr = np.empty(n_loops * 2, dtype="<f4")
                    if n_loops and len(uv_layer.data) == n_loops:
                        uv_layer.data.foreach_get("uv", uv_arr)
                    else:
                        uv_arr.fill(0.0)
                    digest.update(memoryview(uv_arr))
                else:
                    uv_data = [0.0] * (n_loops * 2)
                    if len(uv_layer.data) == n_loops:
                        uv_layer.data.foreach_get("uv", uv_data)
                    digest.update(struct.pack(f"<{len(uv_data)}f", *uv_data))

            corner_normals_prop = getattr(mesh, "corner_normals", None)
            if np is not None and corner_normals_prop is not None and hasattr(corner_normals_prop, "foreach_get"):
                norm_arr = np.empty(n_loops * 3, dtype="<f4")
                if n_loops:
                    corner_normals_prop.foreach_get("vector", norm_arr)
                digest.update(memoryview(norm_arr))
            elif np is not None and hasattr(mesh, "loops") and hasattr(mesh.loops, "foreach_get"):
                norm_arr = np.empty(n_loops * 3, dtype="<f4")
                if n_loops:
                    mesh.loops.foreach_get("normal", norm_arr)
                digest.update(memoryview(norm_arr))
            else:
                try:
                    normals = [c for n in mesh.corner_normals for c in n.vector]
                except AttributeError:
                    normals = [c for loop in mesh.loops for c in loop.normal]
                digest.update(struct.pack(f"<{len(normals)}f", *normals))

            matrix_vals = [float(v) for col in obj.matrix_world for v in col]
            digest.update(struct.pack(f"<{len(matrix_vals)}f", *matrix_vals))
            if getattr(mesh, "shape_keys", None):
                for key in mesh.shape_keys.key_blocks:
                    digest.update(repr((key.name, float(key.value), bool(key.mute))).encode())
                    points = np.empty(len(key.data) * 3, dtype="<f4") if np is not None else [0.0] * (len(key.data) * 3)
                    key.data.foreach_get("co", points)
                    digest.update(memoryview(points) if np is not None else struct.pack(f"<{len(points)}f", *points))
            if getattr(obj, "vertex_groups", None):
                digest.update(repr([group.name for group in obj.vertex_groups]).encode())
                for vertex in mesh.vertices:
                    if vertex.groups:
                        digest.update(b"".join(struct.pack("<If", g.group, g.weight) for g in vertex.groups))
            digest.update(repr([blender_io.modifier_state(m) for m in obj.modifiers]).encode())
            tex_state: dict[str, list[str]] = {}
            for role, img, _mat in textures.iter_role_images(obj):
                if role == material_factors.ROLE:
                    factors = (material_factors.current(_mat, img) if include_textures
                               else material_factors.synced(_mat))
                    tex_state.setdefault(role, []).append(repr(factors))
                if not include_textures:
                    # A geometry-only send leaves the last synced pixels unchanged.
                    tex_state.setdefault(role, []).append(str(img.get("cdmw_pixels_hash") or ""))
                    continue
                img_id = textures._img_key(img)
                h = tex_hashes.get(img_id)
                if h is None:
                    h = textures._hash(img)
                    tex_hashes[img_id] = h
                tex_state.setdefault(role, []).append(h)
            digest.update(repr(sorted(tex_state.items())).encode())
        return {asset: value.hexdigest() for asset, value in rows.items()}

    def note_touched(self, piece: str) -> None:
        self.touched.add(piece)
        self.unchecked.add(piece)

    def _note_deleted_parts(self) -> None:
        """Blender does not say which piece a deleted mesh was part of, so compare what is left of each."""

        left = Counter(self._piece_of(obj) for obj in blender_io.tagged_parts(self.link_id))
        for piece, count in left.items():
            if count < self._part_counts[piece]:
                self.note_touched(piece)
        self._part_counts = left

    def recheck_everything(self) -> None:
        """After an Undo nothing remembered about the pieces can be trusted."""

        for obj in blender_io.tagged_parts(self.link_id):
            self.note_touched(str(obj.get("cdmw_piece") or obj.get("cdmw_asset_id") or ""))
        self._last_dirty = None

    def dirty_assets(self, *, pieces: set[str] | None = None, include_textures: bool = True) -> list[str]:
        if pieces is None:
            current = self._fingerprints()
            return sorted(
                asset
                for asset in set(self.baseline) | set(current)
                if self.baseline.get(asset) != current.get(asset)
            )
        target_pieces = set(pieces)
        if not target_pieces:
            return []
        current = self._fingerprints(pieces=target_pieces, include_textures=include_textures)
        return sorted(
            asset
            for asset in target_pieces
            if self.baseline.get(asset) != current.get(asset)
        )

    def _dirty(self) -> bool:
        return bool(self.dirty_assets())

    def _report_status(self) -> None:
        if self.state != "connected":
            return
        now = time.time()
        if now - self._last_status < STATUS_SECONDS:
            return
        self._last_status = now
        self._note_deleted_parts()
        # The depsgraph handler marks touched pieces; no per-vertex walk runs on Blender's main
        # thread each second. Before reporting a clean-to-dirty transition, verify fingerprints
        # for the touched pieces so spurious post-import notifications do not mark an unedited scene dirty.
        dirty = bool(self.touched)
        dirty_assets: list[str] = []
        if dirty and not self._last_dirty:
            if "dirty_assets" in self.__dict__:
                dirty_assets = self.dirty_assets()
            else:
                dirty_assets = self.dirty_assets(pieces=set(self.touched))
            if not dirty_assets:
                self.touched.clear()
                dirty = False
        elif dirty:
            dirty_assets = sorted(self.touched)
        if dirty != self._last_dirty:
            self._last_dirty = dirty
            if dirty and self.sync == "in_sync":
                self.sync = "edited_in_blender"
            elif dirty and self.sync == "cdmw_changed":
                self.sync = "both_changed"
            self.mailbox.send("status", {"dirty": dirty, "sync": self.sync, "dirty_assets": dirty_assets})

    # -- hub search, local import & direct export -------------------------------
    def request_search(
        self,
        kind: str = "mesh",
        query: str = "",
        *,
        category: str = "all",
        ext: str = "all",
        hide_lods: bool = True,
        limit: int = 80,
    ) -> dict[str, Any]:
        self.search_seq += 1
        self.search_pending = True
        self.search_error = ""
        return self.mailbox.send("search_request", {
            "request_id": self.search_seq,
            "kind": str(kind),
            "category": str(category or "all"),
            "query": str(query),
            "ext": str(ext),
            "hide_lods": bool(hide_lods),
            "limit": int(limit),
        })

    def request_preview(
        self,
        kind: str,
        path: str,
        *,
        size: int = 256,
        yaw_degrees: float | None = None,
        pitch_degrees: float | None = None,
    ) -> int:
        self.preview_seq += 1
        req_id = self.preview_seq
        body: dict[str, Any] = {
            "request_id": req_id,
            "kind": str(kind or "mesh"),
            "path": str(path or ""),
            "size": int(size),
        }
        if yaw_degrees is not None:
            body["yaw_degrees"] = float(yaw_degrees)
        if pitch_degrees is not None:
            body["pitch_degrees"] = float(pitch_degrees)
        self.mailbox.send("preview_request", body)
        return req_id

    def pull_asset(
        self,
        kind: str,
        path: str,
        *,
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._queue_pulls([{"kind": str(kind), "path": str(path), "options": dict(options or {})}])

    def pull_batch(
        self,
        items: Iterable[Mapping[str, Any]],
        *,
        options: Mapping[str, Any] | None = None,
        target_armature_name: str = "",
    ) -> int:
        """Queue one or more archive assets to pull serially over the Hub link."""

        existing_keys: set[tuple[str, str]] = {
            (str(entry.get("kind") or "mesh"), str(entry.get("path") or ""))
            for entry in getattr(self, "_pull_queue", ())
        }
        active = getattr(self, "_active_pull", None)
        if active is not None:
            existing_keys.add((str(active.get("kind") or "mesh"), str(active.get("path") or "")))
        base_opts = dict(options or {})
        clean: list[dict[str, Any]] = []
        for raw in items:
            if not isinstance(raw, Mapping):
                continue
            path = str(raw.get("path") or "").strip()
            if not path:
                continue
            kind = str(raw.get("kind") or "mesh").strip() or "mesh"
            key = (kind, path)
            if key in existing_keys:
                continue
            existing_keys.add(key)
            item_opts = dict(raw.get("options") or base_opts)
            label = str(raw.get("label") or raw.get("display_name") or raw.get("name") or path.rsplit("/", 1)[-1])
            clean.append({"kind": kind, "path": path, "options": item_opts, "label": label})
        if not clean:
            return 0
        self._queue_pulls(clean, target_armature_name)
        return len(clean)

    def _queue_pulls(self, entries: list[dict[str, Any]], target_armature_name: str = "") -> dict[str, Any]:
        # All three requests get the same package_ready reply. Only one can be outstanding.
        if self.closed:
            raise RuntimeError("The Blender Bridge link has closed.")
        target = target_armature_name or _active_armature_name()
        for entry in entries:
            entry["armature"] = target
        if not self.pull_pending:
            self.batch_total = 0
            self.batch_done = 0
            self.batch_failed = 0
            self.batch_errors = []
            self.failed_pulls = []
            self.last_error = ""
            self.notice = ""
        self.batch_total += len(entries)
        self._pull_queue.extend(entries)
        return {} if self.pull_pending else self._start_next_queued_pull()

    def _start_next_queued_pull(self) -> dict[str, Any]:
        entry = self._pull_queue.pop(0)
        request = entry.get("request", "asset_pull_request")
        if request == "rig_pull_request":
            body = {"target": entry["path"]}
            self.rig = {}
        else:
            body = {"path": entry["path"]}
            if request == "asset_pull_request":
                body["kind"] = entry["kind"]
            choices = entry.get("options") or {}
            options = {k: v for k, v in choices.items() if k not in _BLENDER_ONLY_OPTIONS}
            if choices.get("on_existing") == "copy" and entry["kind"] == "mesh":
                number = self._next_copy(entry["path"])
                if number:
                    options["copy"] = number
            if entry["kind"] == "outfit":
                options["body"] = self._scene_body()
            if options:
                body["options"] = options
        try:
            message = self.mailbox.send(request, body)
        except Exception:
            self._pull_queue.clear()
            self._active_pull = None
            self.pull_pending = False
            self.batch_target_armature = ""
            raise
        self._active_pull = entry
        self.batch_target_armature = entry["armature"]
        self.pull_pending = True
        self.last_error = ""
        return message

    def _scene_body(self) -> str:
        """The body code most of the game pieces in this scene were made for."""

        found = Counter(body_of(str(obj.get("cdmw_source_path") or obj.get("cdmw_rig_target") or ""))
                        for obj in bpy.data.objects if getattr(obj, "type", "") == "MESH")
        found.pop("", None)
        return found.most_common(1)[0][0] if found else ""

    def _queue_outfit(self, body: Mapping[str, Any]) -> None:
        """Ask for the models of an outfit next, with the choices made for the outfit itself."""

        active = self._active_pull or {}
        rows = [{"kind": "mesh", "path": str(row["path"]), "armature": str(active.get("armature") or ""),
                 "label": str(row.get("item_name") or row.get("name") or row["path"]),
                 "outfit": str(active.get("path") or ""), "outfit_name": str(body.get("name") or ""),
                 "options": {**dict(active.get("options") or {}), "item_name": str(row.get("item_name") or "")}}
                for row in body.get("pieces") or () if isinstance(row, Mapping) and row.get("path")]
        waiting = {entry["path"] for entry in self._pull_queue}
        rows = [row for row in rows if row["path"] not in waiting]
        self._pull_queue[:0] = rows
        # The outfit was counted as one import; its pieces take that place.
        self.batch_total += len(rows) - 1
        self.batch_done -= 1

    def cancel_batch_pull(self) -> int:
        """Stop importing: drop what has not started and ignore the answer still on its way."""

        dropped = len(self._pull_queue)
        self._pull_queue.clear()
        if self._active_pull is not None and not self._active_pull.get("cancelled"):
            # CDMW answers every request in order, so the slot stays taken until it does.
            self._active_pull["cancelled"] = True
            dropped += 1
        self.batch_total = self.batch_done + (1 if self.pull_pending else 0)
        return dropped

    def batch_status(self) -> dict[str, Any]:
        queue = getattr(self, "_pull_queue", None) or ()
        active = getattr(self, "_active_pull", None) or {}
        return {
            "active": bool((self.pull_pending and not active.get("cancelled")) or queue),
            "stopping": bool(active.get("cancelled")),
            "total": int(getattr(self, "batch_total", 0)),
            "done": int(getattr(self, "batch_done", 0)),
            "failed": int(getattr(self, "batch_failed", 0)),
            "remaining": len(queue) + (1 if self.pull_pending else 0),
            "current_label": str(active.get("label") or ""),
            "errors": list(getattr(self, "batch_errors", ())[-5:]),
        }

    def _on_pull_completed(self, *, error: str = "", cancelled: bool = False) -> None:
        active, self._active_pull = self._active_pull, None
        self.batch_done += 1
        if error:
            self.batch_failed += 1
            label = active.get("label") or active["path"]
            self.batch_errors.append(f"{label}: {error}")
            self.failed_pulls.append(active)
        elif active and not cancelled and "request" not in active and not active.get("outfit"):
            self._note_recent(str(active["path"]), str(active.get("label") or ""), str(active.get("kind") or "mesh"))
        if self._pull_queue:
            self._start_next_queued_pull()
            return
        self.pull_pending = False
        self.batch_target_armature = ""
        if cancelled and not self.batch_errors:
            return
        if self.batch_total == 1:
            self.last_error = error
        elif self.batch_errors:
            self.last_error = tr("{failed} of {total} could not be added. {error}", failed=self.batch_failed,
                                 total=self.batch_total, error=self.batch_errors[-1])

    @staticmethod
    def _note_recent(path: str, name: str, kind: str) -> None:
        from . import ui

        record_recent(ui.bridge_root(), path, name, kind)

    def error_details(self) -> str:
        """Everything known about the problem on show, for the clipboard."""

        lines = [f"CDMW Bridge {protocol.ADDON_VERSION}, Blender {bpy.app.version_string}, {self.link_id}"]
        lines += [self.last_error] if self.last_error and not self.batch_errors else list(self.batch_errors)
        lines += [f"{entry.get('kind', 'mesh')}: {entry.get('path', '')}" for entry in self.failed_pulls]
        return "\n".join(line for line in lines if line)

    def dismiss_error(self) -> None:
        self.last_error = ""
        self.notice = ""
        self.failed_pulls = []
        self.batch_errors = []

    def retry_failed(self) -> int:
        """Ask CDMW again for the imports that failed."""

        again = [{k: v for k, v in entry.items() if k != "cancelled"} for entry in self.failed_pulls]
        self.dismiss_error()
        if again:
            self._queue_pulls(again)
        return len(again)

    def request_local_import(self, file_path: str, *, options: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return self._queue_pulls([{"request": "local_import_request", "kind": "local",
                                   "path": str(file_path), "options": dict(options or {})}])

    def send_config_update(self, *, game_root: str = "", dmm_mods_root: str = "") -> dict[str, Any]:
        return self.mailbox.send("config_update", {
            "game_root": str(game_root or ""),
            "dmm_mods_root": str(dmm_mods_root or ""),
        })

    def _kitbash_info(self, parts: list, source_path: str) -> tuple[list, list[str]]:
        extras = self._associated_extras(parts)
        raw_sources = [str(source_path or ""), *(str(o.get("cdmw_source_path") or "") for o in parts)]
        target_sources = {
            s.replace("\\", "/").strip("/").casefold()
            for s in raw_sources
            if s.strip()
        }
        local_filenames = {
            Path(s).name.casefold()
            for s in raw_sources
            if s.strip() and (":" in s or s.startswith(("\\\\", "/")))
        }
        donors: list[str] = []
        seen_donors: set[str] = set()
        for obj in (*parts, *extras):
            for slot in getattr(obj, "material_slots", ()) or ():
                mat = getattr(slot, "material", None)
                prov = blender_io.material_provenance_of(mat)
                if not prov:
                    continue
                donor_src = str(prov.get("source_mesh_path") or "").replace("\\", "/").strip("/")
                donor_key = donor_src.casefold()
                if not donor_key or donor_key in target_sources:
                    continue
                if local_filenames and Path(donor_src).name.casefold() in local_filenames:
                    continue
                if donor_key not in seen_donors:
                    seen_donors.add(donor_key)
                    donors.append(Path(donor_src).stem or donor_src)
        return extras, sorted(dict.fromkeys(donors))

    def detect_export_context(
        self, preferred_asset_id: str = "", *, inspect_mesh: bool = True, hash_textures: bool = True,
    ) -> dict[str, Any]:
        """Auto-detect what artist work is selected/edited and choose the safest route.

        `hash_textures=False` trusts Blender's own note of which images were painted instead of
        reading every pixel, for the checks that run while the artist works.
        """

        if preferred_asset_id == MODEL_TARGET:
            return self._own_model_context(self.own_models(), inspect_mesh) or self._missing_export_target()
        explicit = self.link_kind == "hub" and preferred_asset_id not in ("", "__auto__")
        if self.package.get("kind") == "animation" or (self.active_animation and (
            preferred_asset_id == self.active_animation.get("asset_id")
            or (not explicit and self._active_is_animation())
        )):
            anim_meta = self.active_animation or self.package
            if inspect_mesh:
                anim_summary = self.check("animation")
                ready = not anim_summary["blocked"]
                issues = list(anim_summary.get("findings") or ())
            else:
                ready, issues = True, []
            return {
                "kind": "animation",
                "route": "animation",
                "label": str(anim_meta.get("clip_name") or anim_meta.get("source") or "Animation"),
                "asset_id": str(anim_meta.get("asset_id") or "animation"),
                "source_path": str(anim_meta.get("source_path") or ""),
                "skeleton_path": str(anim_meta.get("skeleton_path") or ""),
                "ready": ready,
                "issues": issues,
                "session_kind": self.link_kind,
            }

        all_parts = blender_io.tagged_parts(self.link_id)
        if self.link_kind == "hub":
            if "active_pulled_asset_id" in self.__dict__:
                target_id = self.active_pulled_asset_id(preferred_asset_id)
            else:
                target_id = self.active_pulled_asset_id(
                    preferred_asset_id, fast_only=not inspect_mesh, tagged=all_parts
                )
        else:
            target_id = None
        if explicit and target_id is None:
            return self._missing_export_target()
        parts = [o for o in all_parts if str(o.get("cdmw_asset_id")) == target_id] if target_id else all_parts
        if parts:
            info = self.pulled_assets.get(target_id or "", {})
            label = str(
                info.get("display_name")
                or parts[0].get("cdmw_display_name")
                or info.get("stem")
                or parts[0].get("cdmw_node_name")
                or parts[0].name
            )
            asset_id = str(target_id or (parts[0].get("cdmw_asset_id") or ""))
            source_path = str(info.get("source_path") or parts[0].get("cdmw_source_path") or "")
            extras, kitbash_donors = self._kitbash_info(parts, source_path)
            is_kitbash = bool(extras or kitbash_donors)
            from . import textures as _textures

            baked_warnings, _ = _textures.modified_baked_preview_warnings(
                [*parts, *extras], fast_dirty_only=not (inspect_mesh and hash_textures)
            )
            if not inspect_mesh:
                return {
                    "kind": "mesh_replacement" if is_kitbash else "mesh_edit",
                    "route": "replacement" if is_kitbash else "edit",
                    "label": label,
                    "asset_id": asset_id,
                    "source_path": source_path,
                    "ready": True,
                    "issues": [],
                    "session_kind": self.link_kind,
                    "extra_count": len(extras),
                    "kitbash_donors": kitbash_donors,
                    "is_kitbash": is_kitbash,
                    "baked_preview_warnings": baked_warnings,
                }
            pkg_parts = [
                p for p in (self.package.get("parts") or ())
                if not target_id or str(p.get("asset_id") or "") == target_id
            ]
            if is_kitbash:
                rep_summary = self.check("replacement", asset_id=target_id)
                out = {
                    "kind": "mesh_replacement",
                    "route": "replacement",
                    "label": label,
                    "asset_id": asset_id,
                    "source_path": source_path,
                    "ready": not rep_summary["blocked"],
                    "issues": [f for f in rep_summary.get("findings", ()) if f.get("severity") != checks.INFO],
                    "session_kind": self.link_kind,
                    "extra_count": len(extras),
                    "kitbash_donors": kitbash_donors,
                    "is_kitbash": is_kitbash,
                    "baked_preview_warnings": baked_warnings,
                }
                if not pkg_parts:
                    out["missing_package_meta"] = True
                return out
            edit_summary = self.check("edit", asset_id=target_id)
            if not edit_summary["blocked"]:
                return {
                    "kind": "mesh_edit",
                    "route": "edit",
                    "label": label,
                    "asset_id": asset_id,
                    "source_path": source_path,
                    "ready": True,
                    "issues": [f for f in edit_summary.get("findings", ()) if f.get("severity") != checks.INFO],
                    "session_kind": self.link_kind,
                    "extra_count": 0,
                    "kitbash_donors": kitbash_donors,
                    "is_kitbash": is_kitbash,
                    "baked_preview_warnings": baked_warnings,
                }
            if not pkg_parts:
                rep_summary = self.check("replacement", asset_id=target_id)
                return {
                    "kind": "mesh_replacement",
                    "route": "replacement",
                    "label": label,
                    "asset_id": asset_id,
                    "source_path": source_path,
                    "ready": not rep_summary["blocked"],
                    "issues": [f for f in rep_summary.get("findings", ()) if f.get("severity") != checks.INFO],
                    "session_kind": self.link_kind,
                    "missing_package_meta": True,
                    "extra_count": 0,
                    "kitbash_donors": kitbash_donors,
                    "is_kitbash": is_kitbash,
                }
            rep_summary = self.check("replacement", asset_id=target_id)
            has_topo_change = any(
                c in {"TOPOLOGY_CHANGED", "ID_MISSING", "ID_INVALID", "UV_SEAM_ADDED", "PART_MISSING"}
                for c in edit_summary.get("blocking_codes", ())
            )
            if has_topo_change:
                return {
                    "kind": "mesh_replacement",
                    "route": "replacement",
                    "label": label,
                    "asset_id": asset_id,
                    "source_path": source_path,
                    "ready": not rep_summary["blocked"],
                    "issues": [f for f in rep_summary.get("findings", ()) if f.get("severity") != checks.INFO],
                    "session_kind": self.link_kind,
                    "extra_count": 0,
                    "kitbash_donors": kitbash_donors,
                    "is_kitbash": is_kitbash,
                }
            return {
                "kind": "mesh_edit",
                "route": "edit",
                "label": label,
                "asset_id": asset_id,
                "source_path": source_path,
                "ready": False,
                "issues": [f for f in edit_summary.get("findings", ()) if f.get("severity") != checks.INFO],
                "session_kind": self.link_kind,
                "extra_count": 0,
                "kitbash_donors": kitbash_donors,
                "is_kitbash": is_kitbash,
            }

        own = self._own_model_context(blender_io.user_models(self.link_id), inspect_mesh)
        if own is not None:
            return own

        if self.active_animation:
            if inspect_mesh:
                anim_summary = self.check("animation")
                ready = not anim_summary["blocked"]
                issues = list(anim_summary.get("findings") or ())
            else:
                ready, issues = True, []
            return {
                "kind": "animation",
                "route": "animation",
                "label": str(self.active_animation.get("clip_name") or "Animation"),
                "asset_id": str(self.active_animation.get("asset_id") or "animation"),
                "source_path": str(self.active_animation.get("source_path") or ""),
                "skeleton_path": str(self.active_animation.get("skeleton_path") or ""),
                "ready": ready,
                "issues": issues,
                "session_kind": self.link_kind,
            }

        return self._missing_export_target()

    def own_models(self) -> list:
        """The artist's own meshes that are not part of a game piece in this scene."""

        by_asset: dict[str, list] = {}
        for obj in blender_io.tagged_parts(self.link_id):
            by_asset.setdefault(str(obj.get("cdmw_asset_id") or ""), []).append(obj)
        claimed = {extra.name for parts in by_asset.values() for extra in self._associated_extras(parts)}
        if not claimed:
            return blender_io.user_models(self.link_id)
        return blender_io.user_models(self.link_id, skip=claimed)

    def _own_model_context(self, models: list, inspect_mesh: bool) -> dict[str, Any] | None:
        if not models:
            return None
        if inspect_mesh:
            summary = blender_io.run_new_item_checks(models, self.rig.get("bones", ()))
            ready = not summary["blocked"]
            issues = [f for f in summary.get("findings", ()) if f.get("severity") != checks.INFO]
        else:
            ready, issues = True, []
        return {
            "kind": "new_item",
            "route": "new_item",
            "label": str(models[0].name),
            "asset_id": "model",
            "source_path": "",
            "ready": ready,
            "issues": issues,
            "session_kind": self.link_kind,
        }

    def _missing_export_target(self) -> dict[str, Any]:
        return {
            "kind": "none",
            "route": "edit",
            "label": "",
            "asset_id": "",
            "source_path": "",
            "ready": False,
            "issues": [],
            "session_kind": self.link_kind,
        }

    def _active_is_animation(self) -> bool:
        selected = selection_targets(bpy.context)
        if not selected:
            return False
        active = selected[0]
        return (
            active.get("cdmw_anim_role") == "animation" or active.get("cdmw_role") == "animation"
        ) and str(active.get("cdmw_link_id") or self.link_id) == self.link_id

    def export_direct(
        self,
        mode: str,
        *,
        output_path: str = "",
        mod_title: str = "",
        target_asset_id: str = "",
    ) -> dict[str, Any]:
        """Export active target GLB straight through CDMW's safe binary/DMM exporter."""

        ctx = self.detect_export_context(target_asset_id)
        if ctx["kind"] == "none":
            raise SendRefused({"blocked": True, "blocking_codes": ["PART_MISSING"], "findings": [], "route": "edit"})
        route = str(ctx["route"])
        if route == "new_item" and mode in {"dmm_mod", "game_file"}:
            raise SendRefused({
                "blocked": True,
                "blocking_codes": ["ID_MISSING"],
                "findings": [{
                    "severity": "block",
                    "code": "ID_MISSING",
                    "part": ctx["label"],
                    "message": "Custom models export as DMM mods via Send to CDMW (Create New Item).",
                }],
                "route": "new_item",
            })

        if mode == "live_preview":
            return self._send_export_request({
                "mode": "live_preview",
                "route": route,
                "asset_id": str(ctx.get("asset_id") or ""),
                "source_path": str(ctx.get("source_path") or ""),
            })

        summary = self.check(route, asset_id=ctx.get("asset_id"))
        if summary["blocked"]:
            raise SendRefused(summary)

        folder = self.root / "returns" / f"exp_{self.mailbox.last_sent + 1:06d}"
        if route == "animation":
            anim_objs = blender_io.tagged_animation_objects(self.link_id)
            glb_out = folder / "animation.glb"
            blender_io.export_animation(anim_objs, glb_out)
            aid = str(ctx.get("asset_id") or "animation")
        else:
            aid = str(ctx.get("asset_id") or "")
            parts = [o for o in blender_io.tagged_parts(self.link_id) if not aid or str(o.get("cdmw_asset_id")) == aid]
            if not parts:
                raise SendRefused({"blocked": True, "blocking_codes": ["PART_MISSING"], "findings": [], "route": route})
            aid = str(parts[0].get("cdmw_asset_id") or aid)
            glb_out = folder / f"{aid}.glb"
            extras = self._associated_extras(parts) if route != "edit" else []
            if extras:
                blender_io.export_parts(parts, glb_out, extra_objects=extras)
            else:
                blender_io.export_parts(parts, glb_out)

        export_warnings: list[str] = []
        if route != "animation":
            from . import textures

            raw_targets = [str(ctx.get("source_path") or ""), *(str(o.get("cdmw_source_path") or "") for o in parts)]
            target_sources = {s.replace("\\", "/").strip("/").casefold() for s in raw_targets if s.strip()}
            local_filenames = {
                Path(s).name.casefold()
                for s in raw_targets
                if s.strip() and (":" in s or s.startswith(("\\\\", "/")))
            }
            has_foreign_material = False
            for obj in (*parts, *extras):
                if str(obj.get("cdmw_asset_id") or "") and str(obj.get("cdmw_asset_id") or "") != aid:
                    has_foreign_material = True
                    break
                for slot in getattr(obj, "material_slots", ()) or ():
                    prov = blender_io.material_provenance_of(getattr(slot, "material", None))
                    donor_mesh = str((prov or {}).get("source_mesh_path") or "").replace("\\", "/").strip("/").casefold()
                    if (
                        donor_mesh
                        and donor_mesh not in target_sources
                        and not (local_filenames and Path(donor_mesh).name.casefold() in local_filenames)
                    ):
                        has_foreign_material = True
                        break
                if has_foreign_material:
                    break
            if has_foreign_material:
                export_warnings.append(
                    "Kitbashed parts from another pulled CDMW asset were exported; use Send to CDMW, then Existing Game Materials, if direct export cannot transplant donor shaders."
                )
            tex_hash_cache: dict[int, str] = {}
            b_warns, _ = textures.modified_baked_preview_warnings([*parts, *extras], hash_cache=tex_hash_cache)
            if b_warns:
                export_warnings.extend(b_warns)
            elif textures.has_changed_textures([*parts, *extras], hash_cache=tex_hash_cache):
                export_warnings.append(
                    "Modified Blender textures are not included in geometry-only direct export; tick Send changed textures and click Send to CDMW to update textures."
                )
        payload_route = "auto" if ctx.get("missing_package_meta") else route
        payload = {
            "mode": str(mode),
            "route": payload_route,
            "output_path": str(output_path or ""),
            "mod_title": str(mod_title or ctx.get("label") or "Blender_Mod"),
            "asset_id": aid,
            "source_path": str(ctx.get("source_path") or ""),
            "clip_name": str(ctx.get("label") or ""),
            "skeleton_path": str(ctx.get("skeleton_path") or ""),
            "files": [protocol.file_ref(self.root, glb_out, role="asset", asset_id=aid)],
        }
        if export_warnings:
            payload["warnings"] = export_warnings
        return self._send_export_request(payload)

    def _send_export_request(self, payload):
        # A failed check or GLB write must not supersede an export still in flight.
        request_id = self.export_seq + 1
        message = self.mailbox.send("export_request", {**payload, "request_id": request_id})
        self.export_seq = request_id
        self.export_asset_id = payload["asset_id"]
        self.export_pending = True
        self.last_export_result = {}
        return message

    # -- sending -----------------------------------------------------------------
    def worn_set(self) -> bool:
        return len({str(p.get("piece")) for p in self.package.get("parts", ())}) > 1

    def send_target_choices(self) -> list[tuple[str, str, str]]:
        """Choices for which pulled scene asset to verify or send back to CDMW."""

        choices = [("__auto__", tr("Auto (selection)"), tr("Send the selected or edited CDMW asset"))]
        live_aids = {str(o.get("cdmw_asset_id") or "") for o in blender_io.tagged_parts(self.link_id)}
        for aid, info in self.pulled_assets.items():
            if live_aids and aid not in live_aids:
                continue
            char_prefix = f"{info['character_stem']}: " if info.get("character_stem") else ""
            label = f"{char_prefix}{info.get('display_name') or info.get('stem') or aid}"
            choices.append((aid, label, str(info.get("source_path") or "")))
        return choices

    def active_pulled_asset_id(
        self,
        preferred: str = "",
        *,
        fast_only: bool = False,
        tagged: list | None = None,
    ) -> str | None:
        """Pick the pulled asset targeted by explicit choice, selection, dirty state, or live scene parts."""

        all_parts = list(tagged) if tagged is not None else blender_io.tagged_parts(self.link_id)
        live_aids = {str(o.get("cdmw_asset_id") or "") for o in all_parts}
        live_aids.discard("")
        if not self.pulled_assets and not live_aids:
            return None
        if preferred and preferred != "__auto__":
            # A dialog can outlive its asset. Never redirect an explicit
            # choice to another selected, touched or newly imported mesh.
            return preferred if preferred in live_aids else None
        for active_obj in selection_targets(bpy.context):
            if str(active_obj.get("cdmw_link_id") or self.link_id) != self.link_id:
                continue
            aid = str(active_obj.get("cdmw_asset_id", "") or "")
            if aid and (aid in live_aids or (not live_aids and aid in self.pulled_assets)):
                return aid
            if not aid and live_aids and getattr(active_obj, "type", "") == "MESH":
                for cand_aid in self.pulled_assets if self.pulled_assets else live_aids:
                    if cand_aid not in live_aids:
                        continue
                    cand_parts = [o for o in all_parts if str(o.get("cdmw_asset_id")) == cand_aid]
                    if active_obj in self._associated_extras(cand_parts):
                        return cand_aid
        if fast_only:
            dirty_candidates = sorted(getattr(self, "touched", ()) or ())
            piece_to_aid = {
                str(o.get("cdmw_piece") or o.get("cdmw_asset_id") or ""): str(o.get("cdmw_asset_id") or "")
                for o in all_parts
            }
            for cand in dirty_candidates:
                resolved = cand if (cand in live_aids or (not live_aids and cand in self.pulled_assets)) else piece_to_aid.get(cand, "")
                if resolved and (resolved in live_aids or (not live_aids and resolved in self.pulled_assets)):
                    return resolved
        else:
            for aid in self.dirty_assets():
                if aid in live_aids or (not live_aids and aid in self.pulled_assets):
                    return aid
        if live_aids:
            return next((aid for aid in self.pulled_assets if aid in live_aids), min(live_aids))
        return next(iter(self.pulled_assets), None)

    def _associated_extras(self, parts: list) -> list:
        fn = getattr(blender_io, "associated_extra_objects", None)
        if not callable(fn) or not parts:
            return []
        return list(fn(parts, self.link_id))

    @staticmethod
    def _fallback_package_parts(parts: list) -> list[dict[str, Any]]:
        return [
            {
                "asset_id": str(obj.get("cdmw_asset_id") or ""),
                "part_index": int(obj.get("cdmw_part_index", 0) or 0),
                "name": str(obj.get("cdmw_node_name") or obj.name),
                "mesh": str(obj.get("cdmw_mesh_name") or getattr(getattr(obj, "data", None), "name", None) or obj.name),
                "skinned": bool(hasattr(obj, "find_armature") and obj.find_armature() is not None),
                "max_influences": checks.ORDINARY_MAX_INFLUENCES,
            }
            for obj in parts
        ]

    def check(self, route: str = "edit", *, asset_id: str | None = None) -> dict[str, Any]:
        if route == "animation":
            anim_objs = blender_io.tagged_animation_objects(self.link_id)
            if not anim_objs:
                return {
                    "blocked": True,
                    "blocking_codes": ["PART_MISSING"],
                    "findings": [{
                        "severity": "block",
                        "code": "PART_MISSING",
                        "message": "No animation armature found for this CDMW link.",
                        "part": "",
                    }],
                    "route": "animation",
                }
            return {"blocked": False, "blocking_codes": [], "findings": [], "route": "animation"}
        if route == "new_item":
            return blender_io.run_new_item_checks(self.own_models(), self.rig.get("bones", ()))
        parts = blender_io.tagged_parts(self.link_id)
        target_id = self.active_pulled_asset_id(asset_id or "") if self.link_kind == "hub" else (
            asset_id if asset_id and asset_id != "__auto__" else None
        )
        if asset_id and asset_id != "__auto__" and not target_id:
            return {
                "blocked": True, "blocking_codes": ["PART_MISSING"], "route": route,
                "findings": [{"severity": checks.BLOCK, "code": "PART_MISSING",
                              "part": asset_id, "message": tr("Import or select a mesh to export.")}],
            }
        if route == "replacement" and not parts:
            return {
                "blocked": True, "blocking_codes": ["PART_MISSING"], "route": route,
                "findings": [{"severity": checks.BLOCK, "code": "NO_PARTS", "part": "",
                              "message": tr("Import or select a mesh to export.")}],
            }
        pkg = self.package
        if target_id:
            parts = [o for o in parts if str(o.get("cdmw_asset_id")) == target_id]
            pkg = {
                **self.package,
                "assets": [a for a in self.package.get("assets", ()) if str(a.get("asset_id")) == target_id],
                "parts": [p for p in self.package.get("parts", ()) if str(p.get("asset_id")) == target_id],
            }
        if parts and route != "edit" and not pkg.get("parts"):
            pkg = {**pkg, "parts": self._fallback_package_parts(parts)}
        dirty = (self.dirty_assets() or None) if route == "edit" and self.worn_set() and not target_id else None
        extras = self._associated_extras(parts) if route != "edit" else []
        if extras:
            return blender_io.run_checks(
                parts, pkg, route, link_id=self.link_id, dirty_assets=dirty, extra_mesh_objects=extras,
            )
        return blender_io.run_checks(parts, pkg, route, link_id=self.link_id, dirty_assets=dirty)

    def pull_rig(self, target: str) -> dict[str, Any]:
        """Ask CDMW for a target rig and reference body (Blender-first)."""

        return self._queue_pulls([{"request": "rig_pull_request", "kind": "rig", "path": str(target),
                                   "label": body_label(str(target))}])

    def send_return(self, route: str = "edit", *, include_textures: bool = False,
                    asset_id: str | None = None) -> dict[str, Any]:
        if route not in protocol.RETURN_ROUTES:
            raise ValueError(route)
        message = self._export_return(route, include_textures=include_textures, asset_id=asset_id)
        # A newer send of the same piece takes the place of the earlier one.
        piece = MODEL_TARGET if route == "new_item" else ""
        if not piece and self.link_kind == "hub":
            piece = str(message["body"].get("asset_id") or "")
        self.waiting_for = {seq: other for seq, other in self.waiting_for.items() if other != piece}
        self.waiting_for[int(message["seq"])] = piece
        self.last_result = {}
        return message

    def _export_return(self, route: str, *, include_textures: bool, asset_id: str | None) -> dict[str, Any]:
        target_id = (
            self.active_pulled_asset_id(asset_id or "")
            if self.link_kind == "hub" and route not in {"new_item", "animation"}
            else (asset_id if asset_id and asset_id != "__auto__" else None)
        )
        summary = self.check(route, asset_id=target_id or asset_id)
        if summary["blocked"]:
            raise SendRefused(summary)
        self._send_count += 1
        folder = self.root / "returns" / f"{self.mailbox.last_sent + 1:06d}"
        if route == "animation":
            anim_objs = blender_io.tagged_animation_objects(self.link_id)
            target = folder / "animation.glb"
            blender_io.export_animation(anim_objs, target)
            meta = self.active_animation or {}
            anim_id = str(meta.get("asset_id") or "animation")
            anim_gen = int(meta.get("generation") or self.generation)
            body: dict[str, Any] = {
                "route": route,
                "generation": anim_gen,
                "include_textures": False,
                "asset_id": anim_id,
                "clip_name": str(meta.get("clip_name") or self.package.get("clip_name") or self.package.get("source") or ""),
                "source_path": str(meta.get("source_path") or self.package.get("source_path") or ""),
                "skeleton_path": str(meta.get("skeleton_path") or self.package.get("skeleton_path") or ""),
                "files": [protocol.file_ref(self.root, target, role="asset", asset_id=anim_id)],
                "checks": {"blocking_codes": [], "findings": []},
            }
            message = self.mailbox.send("return_ready", body)
            self.sync = "return_waiting"
            return message
        if route == "new_item":
            models = self.own_models()
            if not models:
                raise SendRefused({"blocking_codes": ["PART_MISSING"], "findings": [], "route": route,
                                   "blocked": True})
            target = folder / "model.glb"
            blender_io.export_objects(models, target)
            message = self.mailbox.send("return_ready", {
                "route": route, "generation": self.generation, "include_textures": False,
                "files": [protocol.file_ref(self.root, target, role="asset", asset_id="model")],
                "rig": self.rig.get("target"),
                "checks": {"blocking_codes": summary["blocking_codes"],
                           "findings": [f for f in summary["findings"] if f["severity"] != checks.INFO][:32]},
            })
            self.sync = "return_waiting"
            return message
        parts = blender_io.tagged_parts(self.link_id)
        if target_id:
            parts = [o for o in parts if str(o.get("cdmw_asset_id")) == target_id]
            assets = [target_id]
            generation = int(self.pulled_assets.get(target_id, {}).get("generation", self.generation))
        else:
            assets = [a["asset_id"] for a in self.package.get("assets", ())]
            generation = self.generation
        # CDMW may review the files for minutes while the artist keeps editing.
        # Record only this send's meshes and PNGs, never the scene at reply time.
        image_hashes: dict[int, str] = {}
        pieces = {str(o.get("cdmw_piece") or o["cdmw_asset_id"]) for o in parts}
        fingerprints = self._fingerprints(image_hashes=image_hashes, pieces=pieces, include_textures=include_textures)
        dirty_pieces = []
        if self.worn_set() and not target_id:
            dirty_pieces = sorted(piece for piece in set(self.baseline) | set(fingerprints)
                                  if self.baseline.get(piece) != fingerprints.get(piece))
        sent = _SentEdit(fingerprints, {}, {})
        files = []
        all_return_objs = list(parts)
        for aid in assets:
            mine = [o for o in parts if str(o["cdmw_asset_id"]) == str(aid)]
            if not mine:
                continue
            target = folder / f"{aid}.glb"
            extras = self._associated_extras(mine) if route != "edit" else []
            if extras:
                blender_io.export_parts(mine, target, extra_objects=extras)
                all_return_objs.extend(extras)
            else:
                blender_io.export_parts(mine, target)
            files.append(protocol.file_ref(self.root, target, role="asset", asset_id=str(aid)))
        tex_warnings: list[str] = []
        from . import material_factors, textures

        if include_textures:
            # Kitbash extras travel in the GLB and have no texture slot on the target.
            try:
                files.extend(textures.export_role_textures(
                    self, folder, parts, warnings_out=tex_warnings,
                    hash_cache=image_hashes, sent_hashes=sent.texture_hashes,
                    sent_factors=sent.material_factors,
                ))
            except material_factors.FactorError as exc:
                raise SendRefused({
                    "blocked": True, "route": route, "blocking_codes": ["MATERIAL_FACTOR"],
                    "findings": [{"severity": checks.BLOCK, "code": "MATERIAL_FACTOR",
                                  "part": "", "message": str(exc)}],
                }) from exc
            if len(all_return_objs) > len(parts):
                extra_warnings, _ = textures.modified_baked_preview_warnings(all_return_objs[len(parts):])
                tex_warnings.extend(extra_warnings)
        elif route == "replacement":
            b_warns, _ = textures.modified_baked_preview_warnings(all_return_objs)
            tex_warnings.extend(b_warns)
        return_source_path = ""
        if target_id:
            return_source_path = str(self.pulled_assets.get(target_id, {}).get("source_path") or "")
        if not return_source_path and parts:
            return_source_path = str(parts[0].get("cdmw_source_path") or "")
        if not return_source_path:
            return_source_path = str(self.package.get("source_path") or "")
        return_body: dict[str, Any] = {
            "route": route, "generation": generation, "files": files, "include_textures": include_textures,
            "dirty_pieces": dirty_pieces,
            "checks": {"blocking_codes": summary["blocking_codes"],
                       "findings": [f for f in summary["findings"] if f["severity"] != checks.INFO][:32]},
        }
        if target_id or len(assets) == 1:
            return_body["asset_id"] = str(target_id or assets[0])
        if return_source_path:
            return_body["source_path"] = return_source_path
        if tex_warnings:
            return_body["texture_warnings"] = tex_warnings
        message = self.mailbox.send("return_ready", return_body)
        self._forget_pending_edits(pieces)
        self._sent_edits[message["seq"]] = sent
        self.sync = "return_waiting"
        return message


def _start_mode(objects, start) -> None:
    """CDMW's Paint Weights in Blender...: open Weight Paint on the chosen bone's group.

    A convenience only. Anything this Blender cannot do leaves the scene as loaded.
    """
    if not isinstance(start, dict) or start.get("mode") != "weight_paint":
        return
    meshes = [obj for obj in objects if getattr(obj, "type", "") == "MESH"]
    if not meshes:
        return
    target = next((obj for obj in meshes if str(start.get("bone", "")) in obj.vertex_groups), meshes[0])
    try:
        if bpy.context.object is not None and bpy.context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        for obj in bpy.context.view_layer.objects:
            obj.select_set(obj is target)
        bpy.context.view_layer.objects.active = target
        group = target.vertex_groups.get(str(start.get("bone", "")))
        if group is not None:
            target.vertex_groups.active_index = group.index
        bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
    except (RuntimeError, ReferenceError, AttributeError):
        pass


def _tested_versions() -> list[str]:
    path = Path(__file__).with_name("tested_versions.json")
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    return [str(row.get("version")) for row in payload.get("versions", ()) if isinstance(row, dict)]


def open_link(link_root: Path | str, link_id: str) -> BridgeSession:
    existing = _sessions.get(link_id)
    if existing is not None and not existing.closed:
        return existing
    session = BridgeSession(link_root, link_id)
    # What an earlier Blender left unread was not meant for this one, and may be what ended it.
    if session.link_kind == "hub":
        session.mailbox.skip_all()
    else:
        session.mailbox.resume_at("package_ready", after=session.mailbox.last_received)
    session.hello()
    return session


def _other_blender(link_root: Path) -> bool:
    """Whether another Blender that is still running uses this link."""

    from . import ui

    beat = mailbox.read_heartbeat(link_root, "blender")
    if beat is None or beat["pid"] == os.getpid():
        return False
    age = mailbox.heartbeat_age(link_root, "blender")
    return age is not None and age <= protocol.HEARTBEAT_STALE_SECONDS and ui._pid_alive(beat["pid"])


def _cdmw_answers(link_root: Path, row: Mapping[str, Any]) -> bool:
    """Whether the CDMW behind a listed link shows signs of life, not just a process id in use."""

    age = mailbox.heartbeat_age(link_root, "cdmw")
    listed = time.time() - float(row.get("updated_at") or 0.0)
    return min(listed, listed if age is None else age) <= JOIN_HEARTBEAT_SECONDS


_persistent = getattr(getattr(getattr(bpy, "app", None), "handlers", None), "persistent", None) or (lambda fn: fn)


@_persistent
def on_depsgraph_update(scene, depsgraph) -> None:
    """Mark the pieces whose tagged objects changed geometry or transforms (registered by `ui.register`)."""

    if not _sessions:
        return
    if not any(
        s.state == "connected" and not getattr(s, "_loading_package", False)
        for s in _sessions.values()
    ):
        return
    types = getattr(bpy, "types", None)
    obj_type = getattr(types, "Object", None)
    mesh_type = getattr(types, "Mesh", None)
    updated_meshes: set[Any] = set()
    changed: set[str] = set()
    posed = False
    for update in depsgraph.updates:
        if not update.is_updated_geometry and not getattr(update, "is_updated_transform", False):
            continue
        datablock = getattr(update.id, "original", update.id)
        if obj_type is not None and isinstance(datablock, obj_type):
            link_id = datablock.get("cdmw_link_id") if "cdmw_part_index" in datablock.keys() else None
            current = _sessions.get(link_id) if link_id else None
            if (
                current is not None
                and current.state == "connected"
                and not getattr(current, "_loading_package", False)
            ):
                current.note_touched(str(datablock.get("cdmw_piece") or datablock.get("cdmw_asset_id", "")))
            changed.add(getattr(datablock, "name", ""))
            posed = posed or getattr(datablock, "type", "") == "ARMATURE"
        elif mesh_type is None or isinstance(datablock, mesh_type):
            updated_meshes.add(datablock)
    if updated_meshes:
        for obj in bpy.data.objects:
            if getattr(obj, "data", None) not in updated_meshes:
                continue
            link_id = obj.get("cdmw_link_id") if "cdmw_part_index" in obj.keys() else None
            current = _sessions.get(link_id) if link_id else None
            if (
                current is not None
                and current.state == "connected"
                and not getattr(current, "_loading_package", False)
            ):
                current.note_touched(str(obj.get("cdmw_piece") or obj.get("cdmw_asset_id", "")))
            changed.add(getattr(obj, "name", ""))
    if changed:
        from . import clipping, pieces

        pieces.note_changed(changed)
        clipping.note_changed(only_posed=posed and not updated_meshes)


@_persistent
def on_undo(_dummy=None, _more=None) -> None:
    """Undo and Redo swap whole datablocks, so every piece is looked at again afterwards."""

    from . import clipping, pieces

    for current in active_sessions():
        current.recheck_everything()
    pieces.note_changed(None)
    clipping.note_changed()


@_persistent
def on_load_post(_dummy=None) -> None:
    """Reset per-scene Hub state and adopt orphaned CDMW assets after loading a .blend file."""

    from . import clipping

    clipping.turn_off()
    hub = hub_session()
    if hub is not None and not hub.closed:
        hub.reset_scene_state()
    _tag_redraw()


def _auto_connect_hub(*, take_over: bool = False) -> bool:
    """Join the CDMW that is running. Returns whether there is one, joined or in use elsewhere."""

    global _used_elsewhere
    from . import ui

    _used_elsewhere = False
    root = ui.bridge_root()
    if root is None:
        return False
    links = [row for row in registry.live_links(root, ui._pid_alive) if _cdmw_answers(root / row["folder"], row)]
    target = next((row for row in links if row.get("kind") == "hub"), None)
    if target is None and not _sessions and len(links) == 1:
        target = links[0]
    if target is None:
        return False
    if get_session(target["link_id"]) is None:
        if not take_over and _other_blender(root / target["link_id"]):
            _used_elsewhere = target.get("kind") == "hub"
            return _used_elsewhere
        open_link(root / target["link_id"], target["link_id"])
    return True


_daemon_proc = None


def _maybe_start_daemon() -> None:
    global _last_daemon_start, _daemon_starting, _daemon_proc
    from . import ui

    if _daemon_proc is not None:
        if _daemon_proc.poll() is None:
            _daemon_starting = True
            return
        _daemon_proc = None
        _daemon_starting = False
    now = time.time()
    if now < _daemon_cooldown_until:
        return
    if now - _last_daemon_start < DAEMON_RETRY_SECONDS:
        return
    prefs = ui.addon_preferences()
    if prefs is not None and not getattr(prefs, "auto_start_engine", True):
        return
    config = ui.daemon_launch_config()
    root = ui.bridge_root()
    if config is None or root is None:
        return
    cmd, cwd = config
    if prefs is not None:
        gf = str(getattr(prefs, "game_folder", "") or "").strip()
        if gf and Path(gf).is_dir():
            cmd = [*cmd, "--bridge-game-root", gf]
    cmd = [*cmd, "--bridge-workspace", str(root.parent), "--bridge-parent-pid", str(os.getpid())]
    env = dict(os.environ)
    for key in ("PYTHONHOME", "PYTHONPATH"):
        env.pop(key, None)
    kwargs: dict[str, Any] = {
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
    _last_daemon_start = now
    try:
        _daemon_proc = subprocess.Popen(cmd, **kwargs)
        _daemon_starting = True
    except OSError:
        _daemon_proc = None
        _daemon_starting = False


def pump_all() -> float | None:
    """Timer callback: pump every open link and auto-connect or launch the headless CDMW Hub."""

    global _last_auto_connect
    if hub_session() is None and not _user_disconnected:
        now = time.time()
        if now - _last_auto_connect >= AUTO_CONNECT_SECONDS:
            _last_auto_connect = now
            connected = False
            try:
                connected = _auto_connect_hub()
            except Exception:  # noqa: BLE001 - auto-connect never kills the timer
                connected = False
            if not connected:
                _maybe_start_daemon()
    busy = False
    for session in list(_sessions.values()):
        try:
            if session.pump():
                busy = True
            if (
                session.state == "waiting_package"
                or session.search_pending
                or session.pull_pending
                or bool(getattr(session, "_pull_queue", None))
                or session.export_pending
            ):
                busy = True
        except OSError:
            pass  # A file held up for a moment; the next tick tries again.
        except Exception as exc:  # noqa: BLE001 - one failed tick must not end the link or Blender's timers
            problem = f"{type(exc).__name__}: {exc}"
            if session.last_error != problem:
                traceback.print_exc()
                session.last_error = problem
    try:
        from . import clipping, pieces

        pieces.tick()
        clipping.tick()
    except Exception:  # noqa: BLE001 - the panel's list must not kill Blender's timers
        pass
    if not busy:
        try:
            from . import previews

            if hub_session() is not None and previews.state().get("status") == "loading":
                busy = True
        except Exception:  # noqa: BLE001
            pass
    return ACTIVE_PUMP_INTERVAL if busy else IDLE_PUMP_INTERVAL


def _shutdown_on_exit() -> None:
    global _shutting_down
    _shutting_down = True
    for current in active_sessions():
        try:
            current.goodbye("blender_exit", redraw=False)
        except Exception:  # noqa: BLE001
            pass


def register_exit_handler() -> None:
    global _shutting_down
    _shutting_down = False
    atexit.unregister(_shutdown_on_exit)
    atexit.register(_shutdown_on_exit)


def unregister_exit_handler() -> None:
    atexit.unregister(_shutdown_on_exit)


register_exit_handler()


__all__ = [
    "BridgeSession", "CAPABILITIES", "MODEL_TARGET", "SendRefused", "active_sessions", "edit_session", "get_session",
    "cut_off_message", "hub_session", "is_daemon_starting", "is_used_elsewhere", "is_user_disconnected",
    "load_bookmarks", "note_cdmw_launched", "on_load_post", "on_undo", "open_link", "pump_all",
    "queue_send_when_gui_ready", "record_recent", "register_exit_handler", "register_search_callback",
    "set_user_disconnected", "toggle_favorite", "unregister_exit_handler", "unregister_search_callback",
]
