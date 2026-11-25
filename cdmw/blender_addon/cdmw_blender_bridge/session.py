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
        self.rig: dict[str, Any] = {}
        self.last_textures: list[str] = []
        #: Pieces whose geometry Blender reported changed since the last sync (cheap, may over-report).
        self.touched: set[str] = set()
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
                self.touched = set()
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
        if body.get("error"):
            # A rig or body CDMW could not send; nothing in the scene changes.
            self.last_error = str(body["error"])
            self.state = "connected"
            return
        refs = {str(ref.get("role")): ref for ref in body.get("files", ()) if ref.get("role") in {"package", "reference"}}
        package_path = protocol.resolve_payload(self.root, refs["package"])
        package = json.loads(package_path.read_text(encoding="utf-8"))
        if package.get("kind") == "rig":
            blender_io.load_rig(protocol.resolve_payload(self.root, refs["reference"]))
            self.rig = {"target": package.get("target"), "bones": list(package.get("rig_bones") or ())}
            self.last_error = ""
            self.state = "connected"
            self.mailbox.send("loaded", {"generation": int(package["generation"]), "assets": [], "parts": [],
                                         "rig": package.get("target")})
            return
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
                from . import textures

                textures.mark_sources(updated)
                loaded.extend(updated)
            else:
                loaded.extend(blender_io.load_asset(glb, package, asset, link_id=self.link_id, generation=generation))
        if "reference" in refs and not any(o.get("cdmw_reference") for o in bpy.data.objects):
            blender_io.load_reference(protocol.resolve_payload(self.root, refs["reference"]))
        self.package = package
        self.generation = generation
        _start_mode(loaded, package.get("start"))
        self.synced_revision = int(package.get("mesh_revision", 0) or 0)
        self.baseline = self._fingerprints()
        self.touched = set()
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
            # Keyed by worn-set piece, so only the pieces the artist touched go back.
            digest = rows.setdefault(str(obj.get("cdmw_piece") or obj["cdmw_asset_id"]), hashlib.sha256())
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
        # The depsgraph handler marks touched pieces; no per-vertex walk runs on Blender's main
        # thread each second. Send and Check compare exact fingerprints.
        dirty = bool(self.touched)
        if dirty != self._last_dirty:
            self._last_dirty = dirty
            if dirty and self.sync == "in_sync":
                self.sync = "edited_in_blender"
            elif dirty and self.sync == "cdmw_changed":
                self.sync = "both_changed"
            self.mailbox.send("status", {"dirty": dirty, "sync": self.sync, "dirty_assets": sorted(self.touched)})

    # -- sending -----------------------------------------------------------------
    def worn_set(self) -> bool:
        return len({str(p.get("piece")) for p in self.package.get("parts", ())}) > 1

    def check(self, route: str = "edit") -> dict[str, Any]:
        if route == "new_item":
            return blender_io.run_new_item_checks(blender_io.user_models(self.link_id), self.rig.get("bones", ()))
        dirty = (self.dirty_assets() or None) if route == "edit" and self.worn_set() else None
        return blender_io.run_checks(blender_io.tagged_parts(self.link_id), self.package, route,
                                     link_id=self.link_id, dirty_assets=dirty)

    def pull_rig(self, target: str) -> dict[str, Any]:
        """Ask CDMW for a target rig and reference body (Blender-first)."""

        self.last_error, self.rig = "", {}
        return self.mailbox.send("rig_pull_request", {"target": str(target)})

    def send_return(self, route: str = "edit", *, include_textures: bool = False) -> dict[str, Any]:
        if route not in protocol.RETURN_ROUTES:
            raise ValueError(route)
        summary = self.check(route)
        if summary["blocked"]:
            raise SendRefused(summary)
        self._send_count += 1
        folder = self.root / "returns" / f"{self.mailbox.last_sent + 1:06d}"
        if route == "new_item":
            models = blender_io.user_models(self.link_id)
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
        assets = [a["asset_id"] for a in self.package.get("assets", ())]
        dirty_pieces = self.dirty_assets() if self.worn_set() else []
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
            "dirty_pieces": dirty_pieces,
            "checks": {"blocking_codes": summary["blocking_codes"],
                       "findings": [f for f in summary["findings"] if f["severity"] != checks.INFO][:32]},
        })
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
    session.hello()
    return session


def on_depsgraph_update(scene, depsgraph) -> None:
    """Mark the pieces whose tagged objects changed geometry (registered by `ui.register`)."""

    if not _sessions:
        return
    for update in depsgraph.updates:
        if not update.is_updated_geometry:
            continue
        datablock = getattr(update.id, "original", update.id)
        objects = [datablock] if isinstance(datablock, bpy.types.Object) else [
            obj for obj in bpy.data.objects if getattr(obj, "data", None) == datablock]
        for obj in objects:
            link_id = obj.get("cdmw_link_id") if "cdmw_part_index" in obj.keys() else None
            current = _sessions.get(link_id) if link_id else None
            if current is not None and current.state == "connected":
                current.touched.add(str(obj.get("cdmw_piece") or obj.get("cdmw_asset_id", "")))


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
