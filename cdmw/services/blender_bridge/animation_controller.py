"""1-click Blender Bridge session controller for Clip Editor animations.

Publishes a `.glb` of the current skeleton + clip via `tools.paa_motion.gltf`,
tracks the `CdmwLink` mailbox, stages verified `route="animation"` returns into
CDMW's private link folder, and imports the edited clip via
`tools.paa_motion.gltf_import`.
"""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from cdmw.blender_addon.cdmw_blender_bridge.core import protocol
from cdmw.blender_addon.cdmw_blender_bridge.core.mailbox import atomic_write_json

from . import launcher
from .link import CdmwLink, default_workspace, pid_alive
from .package import PACKAGE_SCHEMA


class BlenderBridgeAnimationError(ValueError):
    """Raised when an animation bridge export or returned clip cannot be applied."""


class AnimationBlenderBridgeController:
    def __init__(
        self,
        workspace: Path | str | None = None,
        *,
        clock: Callable[[], float] = time.time,
        alive: Callable[[int], bool] = pid_alive,
        launch: Callable[..., int] | None = None,
    ) -> None:
        self.workspace = Path(workspace) if workspace is not None else default_workspace()
        self.clock = clock
        self.alive = alive
        self._launch = launch or launcher.launch_detached
        self._lock = threading.RLock()
        self.link: CdmwLink | None = None
        self.message = ""
        self.blender_version = ""
        self.return_ready_seq: int | None = None
        self.pending_return_glb: Path | None = None

    def has_pending_return(self) -> bool:
        with self._lock:
            return self.pending_return_glb is not None and self.pending_return_glb.is_file()

    def state_summary(self) -> dict[str, Any]:
        with self._lock:
            state = self.link.status.state if self.link is not None else "none"
            return {
                "state": state,
                "blender_version": self.blender_version,
                "message": self.message,
                "has_return": self.has_pending_return(),
                "link_id": self.link.link_id if self.link is not None else "",
            }

    def edit_clip_in_blender(
        self,
        clip,
        skeleton,
        *,
        blender: str,
        clip_name: str = "animation",
        asset_stem: str = "",
    ) -> dict[str, Any]:
        from tools.paa_motion.gltf import write_glb
        from tools.paa_motion.timing import last_timeline_frame

        blender_exe = str(blender or "").strip()
        if not blender_exe:
            raise BlenderBridgeAnimationError("Choose Blender's program first.")
        clean_name = str(clip_name or "animation").strip() or "animation"
        stem = (asset_stem or Path(clean_name).stem or "animation").replace(" ", "_")

        with self._lock:
            if self.link is None or not self.link.can_start_again():
                if self.link is not None:
                    self.link.close()
                self.link = CdmwLink(
                    self.workspace,
                    stem,
                    asset_label=clean_name,
                    clock=self.clock,
                    alive=self.alive,
                )
            link = self.link
            prior_status = link.begin_edit()
            generation = link.next_generation()

        folder = link.root / "packages" / f"{generation:04d}"
        staging = folder.with_name(folder.name + ".staging")
        try:
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir(parents=True, exist_ok=True)
            glb_path = staging / "animation.glb"
            write_glb(glb_path, skeleton, clip, name=clean_name, armature=True)

            package: dict[str, Any] = {
                "schema": PACKAGE_SCHEMA,
                "kind": "animation",
                "generation": int(generation),
                "source": clean_name,
                "clip_name": clean_name,
                "frame_start": 0,
                "frame_end": last_timeline_frame(clip),
                "assets": [{"asset_id": "animation", "stem": stem, "glb": "animation.glb"}],
                "parts": [],
            }
            atomic_write_json(staging / "package.json", package)
            if folder.exists():
                shutil.rmtree(folder)
            staging.replace(folder)
        except Exception as exc:  # noqa: BLE001
            shutil.rmtree(staging, ignore_errors=True)
            with self._lock:
                link.end_edit(prior_status)
                self.message = str(exc)
            raise

        files = [
            protocol.file_ref(link.root, folder / "package.json", role="package"),
            protocol.file_ref(link.root, folder / "animation.glb", role="asset", asset_id="animation"),
        ]
        body = {"generation": int(generation), "files": files, "assets": 1, "parts": 0}

        with self._lock:
            link.publish_package(body, package, mesh_revision=generation)
            self.pending_return_glb = None
            self.return_ready_seq = None
            if not link.needs_launch():
                self.message = (f"Sent '{clean_name}' to the open Blender." if link.status.state == "connected"
                                else f"Blender is still starting. It opens '{clean_name}'.")
                return {
                    "launched": False,
                    "link_id": link.link_id,
                    "generation": generation,
                    "state": link.status.state,
                }
            link.mark_launch()

        try:
            staged_addon = launcher.stage_addon(link.root / "addon", bridge_root=link.bridge_root)
            command = launcher.launch_command(blender_exe, staged_addon / "launch.py", link.root, link.link_id)
            pid = self._launch(command)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                link.end_edit(prior_status)
                self.message = str(exc)
            raise BlenderBridgeAnimationError(str(exc)) from exc

        with self._lock:
            link.mark_launched(pid)
            self.message = f"Starting Blender with '{clean_name}'…"
            return {
                "launched": True,
                "link_id": link.link_id,
                "generation": generation,
                "state": link.status.state,
                "pid": pid,
            }

    def poll(self) -> list[dict[str, Any]]:
        with self._lock:
            if self.link is None:
                return []
            link = self.link
            events = link.poll()
            out = []
            for event in events:
                kind = event.get("kind")
                if kind == "hello":
                    self.blender_version = str(event.get("blender", ""))
                    self.message = f"Blender {self.blender_version} connected."
                elif kind == "loaded":
                    self.message = "The clip is open in Blender. Animate it, then click Send to CDMW there."
                elif kind == "return_ready" and event.get("route") == "animation" and link.return_waiting is not None:
                    self._stage_return_locked(link, link.return_waiting)
                elif kind == "export_request":
                    body = event.get("body") or {}
                    mode = str(body.get("mode", "game_file") or "game_file")
                    msg = "Click Send to CDMW to bring the animation back to Clip Editor."
                    link.mailbox.send("export_result", {
                        "request_id": body.get("request_id", int(event["seq"])),
                        "ok": False,
                        "mode": mode,
                        "output_path": "",
                        "message": msg,
                        "warnings": [],
                    })
                    self.message = msg
                    out.append({"kind": "export_failed", "mode": mode, "output_path": "", "text": msg})
                    continue
                elif kind in {"faulted", "blender_missing", "blender_closed", "load_failed", "refused"}:
                    self.message = str(event.get("text", ""))
                out.append(event)
            return out

    def _stage_return_locked(self, link: CdmwLink, message: dict[str, Any]) -> None:
        seq = int(message["seq"])
        files = message.get("body", {}).get("files") or ()
        asset_ref = next((ref for ref in files if ref.get("role") == "asset"), None) or (files[0] if files else None)
        if asset_ref is None:
            link.send_result("refused", seq=seq, reasons=["Blender sent no animation. Send it again."])
            self.message = "Blender sent no animation. Send it again."
            return
        try:
            resolved = protocol.resolve_payload(link.root, asset_ref)
        except protocol.ProtocolError as exc:
            link.send_result("refused", seq=seq, reasons=[str(exc)])
            self.message = str(exc)
            return
        dest_dir = link.private_root / "returns"
        dest = dest_dir / f"{seq:06d}.glb"
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(resolved, dest)
        except OSError as exc:
            # The message is read only once, so a file that cannot be copied is answered here.
            self.message = f"The animation from Blender could not be read. Send it again. {exc}"
            link.send_result("refused", seq=seq, reasons=[self.message])
            return
        self.pending_return_glb = dest
        self.return_ready_seq = seq
        self.message = "The animation came back from Blender. Click Apply from Blender."

    def apply_returned_animation(self, skeleton, template_clip):
        from tools.paa_motion.gltf_import import GltfImportError, import_animation

        with self._lock:
            link = self.link
            glb = self.pending_return_glb
            seq = self.return_ready_seq
        if link is None or glb is None or seq is None or not glb.is_file():
            raise BlenderBridgeAnimationError("No animation has come back from Blender yet.")
        try:
            report = import_animation(glb, skeleton, template_clip)
        except (GltfImportError, OSError, ValueError, KeyError, IndexError) as exc:
            with self._lock:
                if self.link is link:
                    link.send_result("refused", seq=seq, reasons=[str(exc)])
                    self.pending_return_glb = None
                    self.return_ready_seq = None
                    self.message = str(exc)
            raise BlenderBridgeAnimationError(str(exc)) from exc
        with self._lock:
            if self.link is link:
                link.send_result("applied", seq=seq, synced_revision=link.mesh_revision_sent)
                self.pending_return_glb = None
                self.return_ready_seq = None
                self.message = f"Applied {len(report.matched)} animated bone(s) ({report.seconds:.2f} s)."
        return report

    def close(self) -> None:
        with self._lock:
            if self.link is not None:
                self.link.close()
                self.link = None
            self.pending_return_glb = None
            self.return_ready_seq = None


__all__ = ["AnimationBlenderBridgeController", "BlenderBridgeAnimationError"]
