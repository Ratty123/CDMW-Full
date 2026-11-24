"""CDMW's always-open link for Blender-first work.

An artist modelling in their own `.blend` joins this link from the CDMW
panel, pulls the target rig and reference body, and sends the finished model
to Create New Item. No Mesh Editor session owns it, so it works with no mesh
open. Reference bodies come from a resolver the application provides; with
none, a pull is answered with the reason.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from .link import CdmwLink, pid_alive
from .package import write_package
from .returns import ReturnRefused, StagedReturn, stage_return

#: The rig and body presets the panel offers, plus the open Mesh Editor asset.
BODY_TARGETS = ("Kliff 1_phm", "Damiane 2_phw", "Oongka 14_ptm")
OPEN_ASSET = "open_asset"
HUB_STEM = "CDMW"

#: target -> (mesh, skeleton) or a refusal string
BodyResolver = Callable[[str], "tuple[Any, Any] | str"]


class BlenderBridgeHub:
    def __init__(self, workspace: Path | str, *, resolve_body: BodyResolver | None = None,
                 list_targets: Callable[[], list[str]] | None = None, clock: Callable[[], float] = time.time,
                 alive: Callable[[int], bool] = pid_alive) -> None:
        self.workspace = Path(workspace)
        self.resolve_body = resolve_body
        self.list_targets = list_targets
        self._lock = threading.RLock()
        self.link = CdmwLink(self.workspace, HUB_STEM, asset_label="CDMW (Blender-first)", clock=clock, alive=alive)
        self.link.begin_export()
        self.link.mark_attach()
        self.generation = 0
        self.new_item: StagedReturn | None = None
        self.message = ""
        self.package: dict[str, Any] = {"generation": 0, "assets": [], "parts": []}
        # The fixed targets now; installed DMM bodies on the first poll, off the UI thread.
        self._extra_targets: list[str] | None = None
        self._advertise()

    def _advertise(self) -> None:
        from cdmw.blender_addon.cdmw_blender_bridge.core import registry

        self.link.registry_extra = {"kind": "hub", "targets": self.targets()}
        registry.register_link(self.link.bridge_root, link_id=self.link.link_id, asset_label=self.link.asset_label,
                               cdmw_pid=self.link.cdmw_pid, **self.link.registry_extra)

    def targets(self) -> list[str]:
        extra = self._extra_targets or []
        return [*BODY_TARGETS, *[t for t in extra if t not in BODY_TARGETS], OPEN_ASSET]

    def _refresh_targets(self) -> None:
        if self._extra_targets is None and self.list_targets is not None:
            try:
                self._extra_targets = list(self.list_targets())
            except Exception:  # noqa: BLE001 - no DMM listing leaves the fixed targets
                self._extra_targets = []
            self._advertise()

    # -- polling -----------------------------------------------------------------
    def poll(self) -> list[dict[str, Any]]:
        with self._lock:
            self._refresh_targets()
            events = self.link.poll()
            out = []
            for event in events:
                if event["kind"] == "rig_pull_request":
                    out.append(self._answer_rig_pull(event["seq"], event["body"]))
                elif event["kind"] == "return_ready":
                    out.append(self._take_return())
                else:
                    out.append(event)
            if self.link.status.state in {"blender_missing", "blender_closed"}:
                # The hub outlives any one Blender: wait, without a deadline, for the next hello.
                from dataclasses import replace

                self.link.status = replace(self.link.status, state="waiting_hello", since=self.link.clock(), reason="")
            return out

    def _answer_rig_pull(self, seq: int, body: Mapping[str, Any]) -> dict[str, Any]:
        target = str(body.get("target", ""))
        self.generation += 1
        generation = self.generation
        if target not in self.targets():
            return self._refuse_pull(generation, target, f"CDMW does not offer {target!r}.")
        resolved = self.resolve_body(target) if self.resolve_body is not None else "CDMW has no reference bodies loaded."
        if isinstance(resolved, str) or resolved is None:
            return self._refuse_pull(generation, target, resolved or "That body is not available.")
        mesh, skeleton = resolved
        from cdmw.modding.mesh_glb_interchange import export_glb

        folder = self.link.private_root / "rigs" / f"{generation:04d}"
        # The reference is exported without Part extras, so nothing in it can be sent back as a Part.
        glb = Path(export_glb(mesh, str(folder), "reference", skeleton=skeleton)[0])
        bones = [str(b.name) for b in getattr(skeleton, "bones", ()) or ()]
        reply = write_package(self.link.root, self.link.private_root, generation, [], sidecars={},
                              extras={"kind": "rig", "target": target, "rig_bones": bones, "request_seq": int(seq)},
                              reference_glb=glb)
        self.package = self.link.load_package_json(generation)
        self.link.publish_package({**reply, "kind": "rig", "target": target}, self.package, mesh_revision=0)
        self.message = f"Sent the {target} rig and reference body to Blender."
        return {"kind": "rig_sent", "target": target, "bones": len(bones)}

    def _refuse_pull(self, generation: int, target: str, reason: str) -> dict[str, Any]:
        self.link.mailbox.send("package_ready", {"generation": generation, "files": [], "kind": "rig",
                                                 "target": target, "error": reason})
        self.message = f"Could not send {target}: {reason}"
        return {"kind": "rig_refused", "target": target, "text": reason}

    def _take_return(self) -> dict[str, Any]:
        message = self.link.return_waiting
        route = message["body"].get("route")
        if route != "new_item":
            self.link.send_result("refused", seq=int(message["seq"]),
                                  reasons=["The CDMW link takes models for Create New Item; open the mesh in "
                                           "CDMW to send edits back."])
            return {"kind": "refused", "text": "Only Send to Create New Item works without a Mesh Editor session."}
        try:
            staged = stage_return(self.link.root, self.link.private_root, message, self.package)
        except ReturnRefused as exc:
            self.link.send_result("refused", seq=int(message["seq"]), reasons=[f"{exc.code}: {exc}"])
            return {"kind": "refused", "text": str(exc)}
        self.new_item = staged
        self.message = "Blender sent a model for Create New Item."
        return {"kind": "new_item_ready", "seq": staged.seq, "path": str(staged.assets[0].glb),
                "checks": dict(staged.blender_summary)}

    def complete_new_item(self, *, accepted: bool, reason: str = "") -> None:
        with self._lock:
            staged, self.new_item = self.new_item, None
            if staged is None:
                return
            self.link.send_result("applied" if accepted else "refused", seq=staged.seq,
                                  reasons=[reason or ("Opened in Create New Item with Keep Imported Weights."
                                                      if accepted else "Create New Item could not take it.")])

    def state(self, **_kw) -> dict[str, Any]:
        with self._lock:
            return {"link": self.link.status.state, "link_id": self.link.link_id, "message": self.message,
                    "new_item_waiting": self.new_item is not None, "targets": self.targets()}

    def close(self) -> None:
        with self._lock:
            self.link.close()


__all__ = ["BODY_TARGETS", "BlenderBridgeHub", "HUB_STEM", "OPEN_ASSET"]
