"""CDMW's side of one Blender Bridge link: folders, registry row, mailbox, states.

Nothing here touches Qt; `cdmw/workers/blender_bridge_workers.py` calls
`poll()` off the UI thread and delivers the events it returns.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Mapping

from cdmw.blender_addon.cdmw_blender_bridge.core import mailbox, protocol, registry
from cdmw.domain.mesh.blender_bridge import LinkStatus, advance, check_liveness

BRIDGE_DIRNAME = "blender_bridge"
PRIVATE_DIRNAME = "blender_bridge_private"
#: How long after a launch Blender counts as starting even when the launched process has ended.
LAUNCH_GRACE_SECONDS = 15.0


def bridge_roots(workspace: Path | str) -> tuple[Path, Path]:
    """(link folders Blender may write, CDMW's private companions)."""

    workspace = Path(workspace)
    return workspace / BRIDGE_DIRNAME, workspace / PRIVATE_DIRNAME


def default_workspace() -> Path:
    from cdmw.app.app_folder import workspace_folder

    return Path(workspace_folder())


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or getattr(path, "is_junction", lambda: False)()
    except OSError:
        return True


def _newest_bridge_mtime(path: Path) -> float | None:
    try:
        if _is_link(path):
            return None
        newest = path.lstat().st_mtime
    except OSError:
        return None
    if not path.is_dir():
        return newest
    pending, seen = [path], 0
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    seen += 1
                    if seen > 2000:
                        return None
                    entry_path = Path(entry.path)
                    if entry.is_symlink() or _is_link(entry_path):
                        return None
                    stat = entry.stat(follow_symlinks=False)
                    newest = max(newest, stat.st_mtime)
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry_path)
        except OSError:
            return None
    return newest


def prune_stale_bridge_links(
    workspace: Path | str,
    *,
    alive: Callable[[int], bool] | None = None,
    now: float | None = None,
    min_age_seconds: float = registry.STALE_SECONDS,
) -> dict[str, int]:
    """Remove dead, stale link directories under ``blender_bridge`` and ``blender_bridge_private``."""

    is_alive = pid_alive if alive is None else alive
    bridge_root, private_root = bridge_roots(workspace)
    current_time = float(time.time() if now is None else now)
    report = {"removed": 0, "kept": 0, "failed": 0}
    active_ids: set[str] = set()
    if not _is_link(bridge_root) and bridge_root.is_dir():
        try:
            registry.prune_registry(bridge_root, is_alive)
            for row in registry.read_registry(bridge_root):
                if is_alive(int(row.get("cdmw_pid", 0) or 0)):
                    active_ids.add(str(row.get("link_id") or ""))
        except OSError:
            pass

    candidate_ids: set[str] = set()
    for parent in (bridge_root, private_root):
        if _is_link(parent) or not parent.is_dir():
            continue
        try:
            for entry in parent.iterdir():
                if not _is_link(entry) and entry.is_dir() and protocol.is_valid_link_id(entry.name):
                    candidate_ids.add(entry.name)
        except OSError:
            continue

    for link_id in sorted(candidate_ids):
        if link_id in active_ids:
            report["kept"] += 1
            continue
        bridge_dir = bridge_root / link_id
        private_dir = private_root / link_id
        live_peer = False
        if not _is_link(bridge_dir) and bridge_dir.is_dir():
            for side in ("cdmw", "blender"):
                hb = mailbox.read_heartbeat(bridge_dir, side)
                if hb is not None and is_alive(int(hb.get("pid", 0) or 0)):
                    live_peer = True
                    break
        if live_peer:
            report["kept"] += 1
            continue
        mtimes: list[float] = []
        mtime_unknown = False
        for folder in (bridge_dir, private_dir):
            if not folder.exists():
                continue
            if _is_link(folder):
                mtime_unknown = True
                break
            newest = _newest_bridge_mtime(folder)
            if newest is None:
                mtime_unknown = True
                break
            mtimes.append(newest)
        if mtime_unknown or not mtimes or (current_time - max(mtimes)) < float(min_age_seconds):
            report["kept"] += 1
            continue
        removed_any = False
        failed_any = False
        for folder in (bridge_dir, private_dir):
            if not folder.exists() or _is_link(folder):
                continue
            try:
                shutil.rmtree(folder)
                removed_any = True
            except OSError:
                failed_any = True
        if failed_any:
            report["failed"] += 1
        elif removed_any:
            report["removed"] += 1

    return report


class CdmwLink:
    """One link folder `<workspace>/blender_bridge/<asset-stem>-<8 hex>/`."""

    def __init__(self, workspace: Path | str, asset_stem: str, *, asset_label: str = "", link_id: str | None = None,
                 cdmw_pid: int | None = None, clock: Callable[[], float] = time.time,
                 alive: Callable[[int], bool] = pid_alive) -> None:
        self.bridge_root, private_parent = bridge_roots(workspace)
        self.link_id = link_id or protocol.make_link_id(asset_stem, secrets.token_hex(4))
        self.root = self.bridge_root / self.link_id
        self.private_root = private_parent / self.link_id
        self.root.mkdir(parents=True, exist_ok=True)
        self.private_root.mkdir(parents=True, exist_ok=True)
        self.asset_label = asset_label or asset_stem
        self.cdmw_pid = int(cdmw_pid if cdmw_pid is not None else os.getpid())
        self.clock = clock
        self.alive = alive
        self.mailbox = mailbox.Mailbox(self.root, self.link_id, outbox=protocol.TO_BLENDER, inbox=protocol.TO_CDMW)
        self.status = LinkStatus(since=clock())
        self.generation = 0
        self.package: dict[str, Any] = {}
        self.hello: dict[str, Any] = {}
        self.remote_addon_version = ""
        self.blender_dirty = False
        self.return_waiting: Mapping[str, Any] | None = None
        self.mesh_revision_sent = -1
        #: The message that stopped the link; a later hello starts it again.
        self._fault_seq = 0
        #: Fields every registry refresh repeats (a hub's kind and targets).
        self.registry_extra: dict[str, Any] = {}
        registry.register_link(self.bridge_root, link_id=self.link_id, asset_label=self.asset_label,
                               cdmw_pid=self.cdmw_pid, now=clock())

    # -- transitions -----------------------------------------------------------
    def _advance(self, event: str, **options) -> None:
        self.status = advance(self.status, event, now=self.clock(), **options)

    def begin_export(self) -> None:
        self._advance("export")

    def publish_package(self, body: Mapping[str, Any], package: Mapping[str, Any], *, mesh_revision: int) -> None:
        self.generation = int(body["generation"])
        self.package = dict(package)
        self.mesh_revision_sent = int(mesh_revision)
        self.mailbox.send("package_ready", dict(body))
        registry.register_link(self.bridge_root, link_id=self.link_id, asset_label=self.asset_label,
                               cdmw_pid=self.cdmw_pid, now=self.clock(), generation=self.generation,
                               **self.registry_extra)

    def mark_launch(self) -> None:
        self._advance("launch")

    def mark_launched(self, pid: int) -> None:
        self._advance("launched", pid=int(pid))

    def mark_attach(self) -> None:
        self._advance("attach")

    def can_start_again(self) -> bool:
        """Whether a new Edit in Blender may use this link, instead of a fresh one."""

        if self.status.state in {"closed", "faulted"}:
            return False
        # A slow Blender would still join, and two of them on one link take each other's messages.
        return self.status.state != "blender_missing" or not self.alive(self.status.blender_pid)

    def begin_edit(self) -> LinkStatus:
        """Start sending a mesh or clip to Blender; returns the status to go back to if that fails."""

        before = self.status
        if before.state == "connected" and not self.alive(before.blender_pid):
            # Blender ended without a goodbye and the next poll has not noticed yet.
            self._advance("goodbye", reason="Blender is no longer running.")
            before = self.status
        if not self.is_starting():
            self.begin_export()
        return before

    def end_edit(self, before: LinkStatus) -> None:
        """Nothing was sent, or Blender could not be started: the link is as it was."""

        if self.status.state in {"exporting", "launching"}:
            self.status = before

    def needs_launch(self) -> bool:
        """After the package is out: False when a Blender already has the link or is on its way."""

        return self.status.state == "exporting"

    def is_starting(self) -> bool:
        """A Blender was launched for this link and can still answer."""

        if self.status.state != "waiting_hello" or not self.status.blender_pid:
            return False
        # Some Blender builds start through a small launcher that ends at once.
        return self.alive(self.status.blender_pid) or self.clock() - self.status.since < LAUNCH_GRACE_SECONDS

    def next_generation(self) -> int:
        return self.generation + 1

    def load_package_json(self, generation: int) -> dict[str, Any]:
        path = self.root / "packages" / f"{int(generation):04d}" / "package.json"
        return json.loads(path.read_text(encoding="utf-8"))

    # -- polling -------------------------------------------------------------
    def poll(self) -> list[dict[str, Any]]:
        """Read Blender's messages and refresh liveness; return UI events.

        A file that is locked for a moment raises only when no event would be lost with it.
        """

        events: list[dict[str, Any]] = []
        problem: OSError | None = None
        if self.status.state in {"closed"}:
            return events
        if self.status.state != "faulted" or self.mailbox.resume_at("hello", after=self._fault_seq):
            try:
                # Taken one by one, so a message that cannot be read never costs the ones before it.
                self.mailbox.receive(lambda message: self._take(message, events))
            except protocol.ProtocolError as exc:
                self._on_unreadable(exc)
                events.append({"kind": "faulted", "code": exc.code, "text": self.status.reason})
            except OSError as exc:
                problem = exc
        before = self.status.state
        heartbeat = mailbox.read_heartbeat(self.root, "blender")
        pid = int((heartbeat or {}).get("pid", 0) or self.status.blender_pid)
        self.status = check_liveness(self.status, now=self.clock(),
                                     heartbeat_age=mailbox.heartbeat_age(self.root, "blender", now=self.clock()),
                                     pid_alive=self.alive(pid))
        if self.status.state != before:
            events.append({"kind": self.status.state, "text": self.status.reason})
        try:
            mailbox.write_heartbeat(self.root, "cdmw", pid=self.cdmw_pid, now=self.clock())
        except OSError as exc:
            problem = exc
        if problem is not None and not events:
            raise problem
        return events

    def _on_unreadable(self, exc: protocol.ProtocolError) -> None:
        """Stop reading, and ask Blender to say hello again so the link goes on after the bad message."""

        self._fault_seq = self.mailbox.last_received + 1
        waiting = self.mailbox.pending()
        self._advance("fault", reason=f"A message from Blender could not be read ({exc.code}: {exc}). Send it again.")
        if waiting and waiting[0][1] == "hello":
            return  # The same hello would only fail again.
        try:
            self.mailbox.send("link_closing", {"restart": True, "reason": "unreadable"})
        except OSError:
            pass

    def _take(self, message: Mapping[str, Any], events: list[dict[str, Any]]) -> None:
        try:
            events.extend(self._on_message(message))
        except (KeyError, TypeError, ValueError) as exc:
            # Left unread it would come back on every poll.
            events.append({"kind": "refused", "text": f"CDMW could not use a message from Blender: {exc}"})

    def _on_message(self, message: Mapping[str, Any]) -> list[dict[str, Any]]:
        kind, body = message["type"], message["body"]
        if kind == "hello":
            self.hello = dict(body)
            self.remote_addon_version = str(body.get("addon_version", "") or "")
            if body.get("missing_options"):
                self._fault_seq = int(message["seq"])
                self._advance("fault", reason="Blender lacks glTF options: " + ", ".join(body["missing_options"]))
                return [{"kind": "faulted", "code": "FEATURES", "text": self.status.reason}]
            self._advance("hello", pid=int(body.get("pid", 0) or 0))
            return [{
                "kind": "hello",
                "blender": body.get("blender", ""),
                "note": body.get("version_note", ""),
                "addon_version": str(body.get("addon_version", "") or ""),
            }]
        if kind == "loaded":
            if body.get("error"):
                return [{"kind": "load_failed", "generation": body.get("generation"), "text": str(body["error"])}]
            self.blender_dirty = False
            return [{"kind": "loaded", "generation": body.get("generation"), "parts": len(body.get("parts", ()))}]
        if kind == "status":
            self.blender_dirty = bool(body.get("dirty"))
            return [{"kind": "status", "dirty": self.blender_dirty, "dirty_assets": list(body.get("dirty_assets", ()))}]
        if kind == "return_ready":
            self.return_waiting = message
            event = {"kind": "return_ready", "seq": message["seq"], "route": body.get("route")}
            if self.registry_extra.get("kind") == "hub":
                # The Hub can receive several independent assets before its next poll.
                event["message"] = message
            return [event]
        if kind in {
            "rig_pull_request", "search_request", "asset_pull_request",
            "local_import_request", "preview_request", "export_request", "config_update", "scene_report",
        }:
            return [{"kind": kind, "seq": message["seq"], "body": dict(body)}]
        if kind == "goodbye":
            self._advance("goodbye", reason=str(body.get("reason", "")))
            return [{"kind": "blender_closed", "text": self.status.reason}]
        return []

    # -- replies ---------------------------------------------------------------
    def send_result(self, outcome: str, *, seq: int, reasons=(), fit_baked: bool = False,
                    synced_revision: int | None = None, parts=()) -> None:
        self.mailbox.send("return_result", {
            "outcome": outcome, "return_seq": int(seq), "reasons": list(reasons), "fit_baked": bool(fit_baked),
            "synced_revision": int(synced_revision if synced_revision is not None else self.mesh_revision_sent),
            "parts": list(parts)})
        if self.return_waiting is not None and int(self.return_waiting["seq"]) == int(seq):
            self.return_waiting = None

    def notify_cdmw_changed(self, mesh_revision: int) -> None:
        if self.status.state == "connected" and int(mesh_revision) != self.mesh_revision_sent:
            self.mailbox.send("cdmw_changed", {"mesh_revision": int(mesh_revision)})

    def cdmw_changed_since_send(self, mesh_revision: int) -> bool:
        return self.mesh_revision_sent >= 0 and int(mesh_revision) != self.mesh_revision_sent

    def close(self, *, remove_files: bool = False) -> None:
        if self.status.state == "closed":
            return
        try:
            if self.status.state != "none":
                # Also to a Blender that has not answered yet: it may still be starting.
                self.mailbox.send("link_closing", {})
        finally:
            self.status = replace(self.status, state="closed", since=self.clock())
            registry.unregister_link(self.bridge_root, self.link_id)
            if remove_files:
                for folder in (self.private_root, self.root):
                    if folder.exists() and not _is_link(folder):
                        shutil.rmtree(folder, ignore_errors=True)


__all__ = [
    "BRIDGE_DIRNAME",
    "CdmwLink",
    "LAUNCH_GRACE_SECONDS",
    "PRIVATE_DIRNAME",
    "bridge_roots",
    "default_workspace",
    "pid_alive",
    "prune_stale_bridge_links",
]
