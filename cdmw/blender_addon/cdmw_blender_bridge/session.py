"""The Blender side of one CDMW link.

`pump()` does all the work and is safe to call from a `bpy.app.timers`
callback (windowed Blender) or directly (background tests, `P4`).
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import time
from pathlib import Path
from typing import Any, Mapping

import bpy

from . import blender_io
from .core import checks, features, mailbox, protocol

HEARTBEAT_SECONDS = 2.0
STATUS_SECONDS = 1.0
CAPABILITIES = ("edit_v1", "replacement_v1", "physics_badges_v1", "autofix_v1")

_sessions: dict[str, "BridgeSession"] = {}


def active_sessions() -> list["BridgeSession"]:
    return list(_sessions.values())


def get_session(link_id: str) -> "BridgeSession | None":
    return _sessions.get(link_id)


class SendRefused(RuntimeError):
    def __init__(self, summary: Mapping[str, Any]) -> None:
        codes = ", ".join(summary.get("blocking_codes", ()))
        super().__init__(f"Send is blocked by: {codes}")
        self.summary = summary


class BridgeSession:
    def __init__(self, link_root: Path | str, link_id: str) -> None:
        if not protocol.is_valid_link_id(link_id):
            raise ValueError(f"Invalid link id {link_id!r}")
        self.root = Path(link_root)
        self.link_id = link_id
        self.mailbox = mailbox.Mailbox(self.root, link_id, outbox=protocol.TO_CDMW, inbox=protocol.TO_BLENDER)
        self.package: dict[str, Any] = {}
        self.generation = 0
        self.synced_revision = 0
        self.baseline: dict[str, str] = {}
        self.state = "connecting"
        self.sync = "in_sync"
        self.last_result: dict[str, Any] = {}
        self.last_error = ""
        self.closed = False
        self._last_heartbeat = 0.0
        self._last_status = 0.0
        self._last_dirty: bool | None = None
        self._send_count = 0
        _sessions[link_id] = self

    # -- lifecycle ---------------------------------------------------------
    def hello(self) -> None:
        report = blender_io.option_report()
        tested = _tested_versions()
        self.mailbox.send("hello", {
            "blender": bpy.app.version_string, "version": list(blender_io.blender_version()),
            "python": sys.version.split()[0], "background": bool(bpy.app.background), "pid": os.getpid(),
            "missing_options": report["missing"], "capabilities": list(CAPABILITIES),
            "version_note": features.version_note(blender_io.blender_version(), tested),
        })
        self.state = "waiting_package" if not report["missing"] else "faulted"
        if report["missing"]:
            self.last_error = str(features.FeatureError(report["missing"]))
        self._heartbeat(force=True)

    def goodbye(self, reason: str = "closed") -> None:
        if self.closed:
            return
        try:
            self.mailbox.send("goodbye", {"reason": reason})
        finally:
            self.closed = True
            _sessions.pop(self.link_id, None)

    def _heartbeat(self, *, force: bool = False) -> None:
        now = time.time()
        if force or now - self._last_heartbeat >= HEARTBEAT_SECONDS:
            mailbox.write_heartbeat(self.root, "blender", pid=os.getpid(), extra={"link_id": self.link_id})
            self._last_heartbeat = now

    # -- the pump ------------------------------------------------------------
    def pump(self) -> list[str]:
        """Read CDMW's messages, refresh the heartbeat and status; return handled types."""

        if self.closed:
            return []
        handled = []
        try:
            for message in self.mailbox.receive(self._handle):
                handled.append(message["type"])
        except protocol.ProtocolError as exc:
            self.state = "faulted"
            self.last_error = f"{exc.code}: {exc}"
        self._heartbeat()
        self._report_status()
        return handled

    def _handle(self, message: Mapping[str, Any]) -> None:
        kind = message["type"]
        body = message["body"]
        if kind == "package_ready":
            self._load_package(body)
        elif kind == "return_result":
            self.last_result = dict(body)
            if body.get("outcome") == "applied":
                self.synced_revision = int(body.get("synced_revision", self.synced_revision) or 0)
                self.baseline = self._fingerprints()
                self.sync = "in_sync"
            elif body.get("outcome") == "superseded":
                self.sync = "cdmw_changed"
        elif kind == "cdmw_changed":
            self.sync = "both_changed" if self._dirty() else "cdmw_changed"
        elif kind == "texture_update":
            from . import textures

            textures.apply_texture_update(self, body)
        elif kind == "link_closing":
            self.state = "closed"
            self.goodbye("cdmw_closed")

    def _load_package(self, body: Mapping[str, Any]) -> None:
        refs = {str(ref.get("role")): ref for ref in body.get("files", ()) if ref.get("role") in {"package", "reference"}}
        package_path = protocol.resolve_payload(self.root, refs["package"])
        package = json.loads(package_path.read_text(encoding="utf-8"))
        asset_refs = {str(ref.get("asset_id")): ref for ref in body.get("files", ()) if ref.get("role") == "asset"}
        generation = int(package["generation"])
        existing = blender_io.tagged_parts(self.link_id)
        loaded = []
        for asset in package["assets"]:
            glb = protocol.resolve_payload(self.root, asset_refs[str(asset["asset_id"])])
            mine = [o for o in existing if str(o.get("cdmw_asset_id")) == str(asset["asset_id"])]
            if mine:
                created = blender_io.import_glb(glb)
                updated = blender_io.update_in_place(mine, created)
                rows = [r for r in package.get("parts", ()) if str(r.get("asset_id")) == str(asset["asset_id"])]
                for obj in updated:
                    obj["cdmw_generation"] = generation
                    # Materials live on the mesh datablock, so the swapped-in ones need the normal flip too.
                    blender_io.wire_pbr_material(obj, rows)
                loaded.extend(updated)
            else:
                loaded.extend(blender_io.load_asset(glb, package, asset, link_id=self.link_id, generation=generation))
        if "reference" in refs and not any(o.get("cdmw_reference") for o in bpy.data.objects):
            blender_io.load_reference(protocol.resolve_payload(self.root, refs["reference"]))
        self.package = package
        self.generation = generation
        self.synced_revision = int(package.get("mesh_revision", 0) or 0)
        self.baseline = self._fingerprints()
        self.sync = "in_sync"
        self.state = "connected"
        self.mailbox.send("loaded", {
            "generation": generation, "assets": [a["asset_id"] for a in package["assets"]],
            "parts": [{"asset_id": o["cdmw_asset_id"], "part_index": int(o["cdmw_part_index"]),
                       "object": o.name} for o in loaded],
        })

    # -- dirty tracking --------------------------------------------------------
    def _fingerprints(self) -> dict[str, str]:
        rows: dict[str, hashlib._Hash] = {}
        for obj in blender_io.tagged_parts(self.link_id):
            digest = rows.setdefault(str(obj["cdmw_asset_id"]), hashlib.sha256())
            mesh = obj.data
            coords = [0.0] * (len(mesh.vertices) * 3)
            mesh.vertices.foreach_get("co", coords)
            digest.update(struct.pack(f"<{len(coords)}f", *coords))
            digest.update(str(len(mesh.polygons)).encode())
            for vertex in mesh.vertices:
                digest.update(b"".join(struct.pack("<If", g.group, g.weight) for g in vertex.groups))
            digest.update(repr([tuple(m.type for m in obj.modifiers)]).encode())
        return {asset: value.hexdigest() for asset, value in rows.items()}

    def dirty_assets(self) -> list[str]:
        current = self._fingerprints()
        return sorted(asset for asset, value in current.items() if self.baseline.get(asset) != value)

    def _dirty(self) -> bool:
        return bool(self.dirty_assets())

    def _report_status(self) -> None:
        if self.state != "connected":
            return
        now = time.time()
        if now - self._last_status < STATUS_SECONDS:
            return
        self._last_status = now
        dirty = self._dirty()
        if dirty != self._last_dirty:
            self._last_dirty = dirty
            if dirty and self.sync == "in_sync":
                self.sync = "edited_in_blender"
            elif dirty and self.sync == "cdmw_changed":
                self.sync = "both_changed"
            self.mailbox.send("status", {"dirty": dirty, "sync": self.sync, "dirty_assets": self.dirty_assets()})

    # -- sending -----------------------------------------------------------------
    def check(self, route: str = "edit") -> dict[str, Any]:
        dirty = self.dirty_assets() if route == "edit" and len(self.package.get("assets", ())) > 1 else None
        return blender_io.run_checks(blender_io.tagged_parts(self.link_id), self.package, route,
                                     link_id=self.link_id, dirty_assets=dirty)

    def send_return(self, route: str = "edit", *, include_textures: bool = False) -> dict[str, Any]:
        if route not in protocol.RETURN_ROUTES:
            raise ValueError(route)
        summary = self.check(route)
        if summary["blocked"]:
            raise SendRefused(summary)
        self._send_count += 1
        folder = self.root / "returns" / f"{self.mailbox.last_sent + 1:06d}"
        parts = blender_io.tagged_parts(self.link_id)
        assets = [a["asset_id"] for a in self.package.get("assets", ())]
        if route == "edit" and len(assets) > 1:
            assets = self.dirty_assets() or assets
        files = []
        for asset_id in assets:
            mine = [o for o in parts if str(o["cdmw_asset_id"]) == str(asset_id)]
            if not mine:
                continue
            target = folder / f"{asset_id}.glb"
            blender_io.export_parts(mine, target)
            files.append(protocol.file_ref(self.root, target, role="asset", asset_id=str(asset_id)))
        if include_textures:
            from . import textures

            files.extend(textures.export_role_textures(self, folder, parts))
        message = self.mailbox.send("return_ready", {
            "route": route, "generation": self.generation, "files": files, "include_textures": include_textures,
            "checks": {"blocking_codes": summary["blocking_codes"],
                       "findings": [f for f in summary["findings"] if f["severity"] != checks.INFO][:32]},
        })
        self.sync = "return_waiting"
        return message


def _tested_versions() -> list[str]:
    path = Path(__file__).with_name("tested_versions.json")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(row.get("version")) for row in payload.get("versions", ()) if isinstance(row, dict)]


def open_link(link_root: Path | str, link_id: str) -> BridgeSession:
    existing = _sessions.get(link_id)
    if existing is not None and not existing.closed:
        return existing
    session = BridgeSession(link_root, link_id)
    session.hello()
    return session


def pump_all() -> float | None:
    """Timer callback: pump every open link; keep running while any is open."""

    for session in list(_sessions.values()):
        try:
            session.pump()
        except Exception as exc:  # noqa: BLE001 - a broken link must not kill Blender's timers
            session.state = "faulted"
            session.last_error = f"{type(exc).__name__}: {exc}"
    return 0.25


__all__ = ["BridgeSession", "CAPABILITIES", "SendRefused", "active_sessions", "get_session", "open_link", "pump_all"]
