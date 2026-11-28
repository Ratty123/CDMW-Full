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
        self.blender_dirty = False
        self.return_waiting: Mapping[str, Any] | None = None
        self.mesh_revision_sent = -1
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

    def next_generation(self) -> int:
        return self.generation + 1

    def load_package_json(self, generation: int) -> dict[str, Any]:
        path = self.root / "packages" / f"{int(generation):04d}" / "package.json"
        return json.loads(path.read_text(encoding="utf-8"))

    # -- polling -------------------------------------------------------------
    def poll(self) -> list[dict[str, Any]]:
        """Read Blender's messages and refresh liveness; return UI events."""

        events: list[dict[str, Any]] = []
        if self.status.state in {"closed"}:
            return events
        try:
            for message in self.mailbox.receive():
                events.extend(self._on_message(message))
        except protocol.ProtocolError as exc:
            self._advance("fault", reason=f"{exc.code}: {exc}")
            events.append({"kind": "faulted", "code": exc.code, "text": str(exc)})
        before = self.status.state
        heartbeat = mailbox.read_heartbeat(self.root, "blender")
        pid = int((heartbeat or {}).get("pid", 0) or self.status.blender_pid)
        self.status = check_liveness(self.status, now=self.clock(),
                                     heartbeat_age=mailbox.heartbeat_age(self.root, "blender", now=self.clock()),
                                     pid_alive=self.alive(pid))
        if self.status.state != before:
            events.append({"kind": self.status.state, "text": self.status.reason})
        mailbox.write_heartbeat(self.root, "cdmw", pid=self.cdmw_pid, now=self.clock())
        return events

    def _on_message(self, message: Mapping[str, Any]) -> list[dict[str, Any]]:
        kind, body = message["type"], message["body"]
        if kind == "hello":
            self.hello = dict(body)
            if body.get("missing_options"):
                self._advance("fault", reason="Blender lacks glTF options: " + ", ".join(body["missing_options"]))
                return [{"kind": "faulted", "code": "FEATURES", "text": self.status.reason}]
            if self.status.state in {"waiting_hello", "connected"}:
                self._advance("hello", pid=int(body.get("pid", 0) or 0))
            return [{"kind": "hello", "blender": body.get("blender", ""), "note": body.get("version_note", "")}]
        if kind == "loaded":
            self.blender_dirty = False
            return [{"kind": "loaded", "generation": body.get("generation"), "parts": len(body.get("parts", ()))}]
        if kind == "status":
            self.blender_dirty = bool(body.get("dirty"))
            return [{"kind": "status", "dirty": self.blender_dirty, "dirty_assets": list(body.get("dirty_assets", ()))}]
        if kind == "return_ready":
            self.return_waiting = message
            return [{"kind": "return_ready", "seq": message["seq"], "route": body.get("route")}]
        if kind in {
            "rig_pull_request", "search_request", "asset_pull_request",
            "local_import_request", "preview_request", "export_request", "config_update",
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
            if self.status.state == "connected":
                self.mailbox.send("link_closing", {})
        finally:
            self.status = replace(self.status, state="closed", since=self.clock())
            registry.unregister_link(self.bridge_root, self.link_id)
            if remove_files:
                shutil.rmtree(self.private_root, ignore_errors=True)


__all__ = ["BRIDGE_DIRNAME", "CdmwLink", "PRIVATE_DIRNAME", "bridge_roots", "default_workspace", "pid_alive"]
