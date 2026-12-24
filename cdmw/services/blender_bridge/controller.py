"""One Mesh Editor session's Blender Bridge: Edit in Blender, Review, Apply, Fast Apply.

The Rust Mesh Editor reaches this through `blender_bridge_*` commands, which
run on the authoring worker thread with the session's shadow service; the
tab's poll worker calls `poll()`. A lock serializes both.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Mapping

from cdmw.domain.mesh.blender_bridge import (
    LINK_LABELS,
    SYNC_LABELS,
    edit_in_blender_availability,
    fast_apply_decision,
    sync_state,
)
from cdmw.modding.mesh_neutral_appearance import displayed_skeleton
from cdmw.services.mesh_displayed_space import displayed_appearance

from . import launcher
from .item_names import resolver_for_workspace
from .link import CdmwLink, LinkStatus, pid_alive
from .package import pac_part_facts, prepare_asset_glb, sync_normal_space_from_sidecar, write_package
from .returns import (
    ReturnRefused, StagedReturn, apply_staged_edit, import_session_edit, review_summary, stage_return, texture_parts,
)
from .topology import apply_topology, review_topology
from .texture_batch import prepare_texture_batch

COMMANDS = frozenset({
    "blender_bridge_edit", "blender_bridge_review", "blender_bridge_apply", "blender_bridge_discard",
    "blender_bridge_update_blender", "blender_bridge_fast_apply", "blender_bridge_install",
    "blender_bridge_close", "blender_bridge_drop_cloth",
})
#: Commands that change the working mesh; they take the same guards as `import_editable_package`.
MESH_CHANGING_COMMANDS = frozenset({"blender_bridge_apply", "blender_bridge_review"})


class BlenderBridgeError(ValueError):
    pass


class _HubReturnLinkAdapter:
    """Adapter letting a Mesh Editor controller review/apply a return staged by BlenderBridgeHub."""

    def __init__(self, hub_link, package: Mapping[str, Any], staged: StagedReturn, on_result: Callable[..., None],
                 mesh_revision: int = 0) -> None:
        self.root = hub_link.root
        self.private_root = hub_link.private_root
        self.bridge_root = hub_link.bridge_root
        self.link_id = hub_link.link_id
        self.mailbox = getattr(hub_link, "mailbox", None)
        self.package = dict(package)
        self.status = LinkStatus(state="connected", since=time.time())
        self.blender_dirty = False
        self.mesh_revision_sent = mesh_revision
        self.staged = staged
        self.return_waiting = {"seq": staged.seq, "body": {"route": staged.route, "generation": staged.generation}}
        self._on_result = on_result

    def cdmw_changed_since_send(self, revision: int) -> bool:
        return revision != self.mesh_revision_sent

    def poll(self) -> list[dict[str, Any]]:
        return []

    def send_result(self, outcome: str, *, seq: int, reasons=(), **_extra: Any) -> None:
        self.return_waiting = None
        self._on_result(int(seq), outcome=str(outcome), reasons=[str(r) for r in reasons])

    def close(self) -> None:
        """The Mesh Editor closes: Blender must not wait for an answer that never comes."""

        if self.return_waiting is not None:
            self.send_result("discarded", seq=int(self.return_waiting["seq"]),
                             reasons=["The Mesh Editor closed before this edit was applied."])


def _texture_rows(staged, package_rows):
    sent_parts = texture_parts(package_rows)
    rows = []
    for key, path in sorted(getattr(staged, "textures", {}).items()):
        part = sent_parts[key.rsplit(":", 1)[0]]
        rows.append({
            "key": key, "path": str(path), "part": part,
            "part_name": str(part.get("name", "")),
            "source_part_index": int(part.get("source_part_index", part["part_index"])),
            "baked_preview_modified": key in staged.baked_preview_modified_keys,
        })
    return rows


class BlenderBridgeController:
    def __init__(self, workspace: Path | str, *, clock: Callable[[], float] = time.time,
                 alive: Callable[[int], bool] = pid_alive, launch: Callable[..., int] | None = None) -> None:
        self.workspace = Path(workspace)
        self.clock = clock
        self.alive = alive
        self._launch = launch or launcher.launch_detached
        self._lock = threading.RLock()
        self.link: CdmwLink | _HubReturnLinkAdapter | None = None
        #: This editor's own Blender, while an edit sent through the hub is being reviewed.
        self._set_aside: CdmwLink | None = None
        self.fast_apply = False
        self.staged: StagedReturn | None = None
        self.review: dict[str, Any] | None = None
        self.message = ""
        self.blender_version = ""
        self.remote_addon_version = ""
        self.version_note = ""
        self.pending_cloth_drop = False
        self.handoff_seq: int | None = None
        self.handoff_path = ""
        self.handoff_token = ""
        self.handoff_textures = []
        self.handoff_texture_warnings: tuple[str, ...] = ()
        #: Work the UI thread does after an Apply (Docked Textures, Live Edit); taken once.
        self.after_apply: dict[str, Any] | None = None
        #: skeleton -> PoseSet; None sends Rest only (no clips known).
        self.pose_source = None
        self.asset_id = "asset"
        self.last_send_options: dict[str, Any] = {
            "include_textures": False,
            "include_rig": True,
            "include_poses": True,
            "rig_display": "stick",
            "material_preview": False,
            "pieces": [],
        }

    @staticmethod
    def _normalize_send_options(args: Mapping[str, Any]) -> dict[str, Any]:
        from cdmw.blender_addon.cdmw_blender_bridge.core.protocol import RIG_DISPLAY_MODES
        from cdmw.blender_addon.cdmw_blender_bridge.core.textures import texture_limit

        include_textures = bool(args.get("include_textures", False))
        include_rig = bool(args.get("include_rig", True))
        include_poses = bool(args.get("include_poses", True)) and include_rig
        rig_display = str(args.get("rig_display", "stick") or "stick").strip().lower()
        if rig_display not in RIG_DISPLAY_MODES:
            rig_display = "stick"
        material_preview = bool(args.get("material_preview", True)) and include_textures
        raw_pieces = args.get("pieces")
        pieces = (
            [str(p).strip() for p in raw_pieces if str(p).strip()]
            if isinstance(raw_pieces, (list, tuple, set))
            else []
        )
        return {
            "include_textures": include_textures,
            "texture_max_dimension": texture_limit(args.get("texture_max_dimension")) if include_textures else 0,
            "include_rig": include_rig,
            "include_poses": include_poses,
            "rig_display": rig_display,
            "material_preview": material_preview,
            "pieces": pieces,
        }

    # -- facts the Mesh Editor gives us ------------------------------------------
    @staticmethod
    def availability_facts(authoring, *, blender: str, busy: bool = False) -> dict[str, Any]:
        service = authoring.shadow_service
        session = service._session(authoring.shadow_session_id)
        from cdmw.services.mesh_asset_context import is_item_set

        hair = getattr(session, "hair_state", None)
        context = session.archive_refit_context
        return {
            "blender_configured": bool(blender),
            "session_open": True,
            # A worn set edits in Blender; an Archive Refit keeps its documented stop.
            "archive_refit": context is not None and not is_item_set(context),
            "hair_unconverted": bool(hair is not None and not hair.payload.get("converted")),
            "replacement_pending": getattr(authoring, "pending_replacement", None) is not None,
            "busy": busy,
        }

    @staticmethod
    def _morph_active(authoring) -> bool:
        from cdmw.services.mesh_service import _morph_profile_active

        service = authoring.shadow_service
        try:
            return bool(_morph_profile_active(service, service._session(authoring.shadow_session_id)))
        except Exception:  # noqa: BLE001 - no morph runtime means no profile
            return False

    # -- edits sent through the hub ----------------------------------------------------
    def _leave_hub_return(self, outcome: str, reason: str) -> None:
        """Answer the hub edit under review, if there is one, and go back to this editor's own link."""

        if not isinstance(self.link, _HubReturnLinkAdapter):
            return
        waiting = self.link.return_waiting
        if waiting is not None:
            self.link.send_result(outcome, seq=int(waiting["seq"]), reasons=[reason])
            self.staged = self.review = None
            self._clear_handoff()
        self.link, self._set_aside = self._set_aside, None

    def _finish_hub_return(self) -> None:
        if (self._set_aside is not None and isinstance(self.link, _HubReturnLinkAdapter)
                and self.link.return_waiting is None and self.handoff_seq is None):
            self.link, self._set_aside = self._set_aside, None

    # -- Edit in Blender --------------------------------------------------------------
    def edit_in_blender(self, authoring, args: Mapping[str, Any], stop_event=None) -> dict[str, Any]:
        from cdmw.domain.mesh.authoring_capability import MeshOutputPolicy

        blender = str(args.get("_blender", "") or "")
        enabled, reason = edit_in_blender_availability(self.availability_facts(authoring, blender=blender))
        if not enabled:
            raise BlenderBridgeError(reason)
        from cdmw.services.mesh_interchange_export import export_editable_mesh

        service = authoring.shadow_service
        session_id = authoring.shadow_session_id
        session = service._session(session_id)
        working = service.working_mesh(session_id, clone=False)
        stem = Path(str(getattr(working, "path", "") or "mesh")).name or "mesh"
        with self._lock:
            self._leave_hub_return("superseded", "CDMW sent its own mesh to Blender instead.")
            if self.link is None or not self.link.can_start_again():
                if self.link is not None:
                    self.link.close()
                self.link = CdmwLink(self.workspace, stem, asset_label=stem, clock=self.clock, alive=self.alive)
            link = self.link
            prior_status = link.begin_edit()
            generation = link.next_generation()
        try:
            send_opts = self._normalize_send_options(args)
            export_dir = link.private_root / "export" / f"{generation:04d}"
            # Snapshot capture omits hidden Free Edit layers. Keep the original Part
            # indices for Review and Apply, even when the last layer is hidden.
            all_facts = self._part_facts(authoring, working, session)
            for idx, fact in enumerate(all_facts):
                fact.setdefault("source_part_index", idx)
            if session.output_policy == MeshOutputPolicy.FREE_EDIT.value and session.geometry_layers:
                from cdmw.services.mesh_service import _visible_geometry_layer_indices

                visible = set(_visible_geometry_layer_indices(session))
                all_facts = [fact for idx, fact in enumerate(all_facts) if idx in visible]
            selected_indices: list[int] | None = None
            wanted_pieces = set(send_opts["pieces"])
            if wanted_pieces:
                selected_indices = [
                    idx for idx, fact in enumerate(all_facts)
                    if str(fact.get("piece", "")) in wanted_pieces or str(fact.get("piece_stem", "")) in wanted_pieces
                ]
                if not selected_indices:
                    raise BlenderBridgeError("Select at least one piece to send to Blender.")
            part_facts = [dict(all_facts[i]) for i in selected_indices] if selected_indices is not None else [dict(f) for f in all_facts]
            piece_sources = [str(f.get("piece_source_path") or "").strip() for f in part_facts if f.get("piece_source_path")]
            distinct_piece_sources = list(dict.fromkeys(piece_sources))
            effective_source_path = (
                distinct_piece_sources[0]
                if len(distinct_piece_sources) == 1
                else str(getattr(working, "path", "") or "").strip()
            )
            if effective_source_path:
                stem = Path(effective_source_path).name or stem
            if not send_opts["include_rig"]:
                for fact in part_facts:
                    fact["skinned"] = False
                    fact["palette"] = []
                    fact["weights_omitted"] = True
            archive_source = args.get("_archive_source")
            layered_cache_dir = link.private_root.parent / "_layered_cache"
            fallback_resolver = (
                self._archive_texture_fallback_resolver(archive_source, session, working, layered_cache_dir)
                if send_opts["include_textures"] and archive_source is not None
                else None
            )

            def _provenance_resolver(snapshot_mesh) -> None:
                from cdmw.services.mesh_export_materials import attach_session_game_material_provenance

                attach_session_game_material_provenance(
                    snapshot_mesh,
                    working_path=str(getattr(working, "path", "") or ""),
                    archive_source=archive_source,
                    session=session,
                )

            result = export_editable_mesh(
                service,
                session_id,
                export_dir,
                name=self.asset_id,
                formats=("glb",),
                stop_event=stop_event,
                include_textures=send_opts["include_textures"],
                texture_max_dimension=send_opts["texture_max_dimension"],
                include_rig=send_opts["include_rig"],
                submesh_indices=selected_indices,
                texture_fallback_resolver=fallback_resolver,
                provenance_resolver=_provenance_resolver,
                verify_reparse=False,
            )
            authoring._raise_if_cancelled(stop_event)
            self._sync_normal_space_from_sidecar(Path(result["metadata_path"]), part_facts)
            resolver = resolver_for_workspace(self.workspace)
            for fact in part_facts:
                if not fact.get("piece_display_name"):
                    piece_key = str(fact.get("piece_stem") or stem)
                    resolved_name = resolver.display_name_for(piece_key)
                    if resolved_name:
                        fact["piece_display_name"] = resolved_name
            asset_display_name = resolver.display_name_for(effective_source_path or stem)
            if not asset_display_name:
                asset_display_name = next(
                    (str(f["piece_display_name"]) for f in part_facts if f.get("piece_display_name")),
                    "",
                )
            glb = Path(result["mesh_path"])
            prepared = prepare_asset_glb(
                glb.read_bytes(),
                asset_id=self.asset_id,
                stem=stem,
                part_facts=part_facts,
                display_name=asset_display_name,
            )
            revision = int(service.session_view(session_id).revision)
            partial_pieces = len(part_facts) < len(working.submeshes)
            source_path = effective_source_path
            extras: dict[str, Any] = {
                "mesh_revision": revision,
                "source": stem,
                "pieces": self._pieces(session, prepared.parts),
                "send_options": {
                    "include_textures": send_opts["include_textures"],
                    **({"texture_max_dimension": send_opts["texture_max_dimension"]} if send_opts["texture_max_dimension"] else {}),
                    "include_rig": send_opts["include_rig"],
                    "include_poses": send_opts["include_poses"],
                    "rig_display": send_opts["rig_display"],
                    "material_preview": send_opts["material_preview"],
                    "partial_pieces": partial_pieces,
                    **(
                        {
                            "pieces": list(
                                dict.fromkeys(
                                    str(row.get("piece") or row.get("piece_stem") or "")
                                    for row in prepared.parts
                                    if row.get("piece") or row.get("piece_stem")
                                )
                            )
                        }
                        if partial_pieces
                        else {}
                    ),
                },
            }
            if source_path:
                extras["source_path"] = source_path
            if asset_display_name:
                extras["display_name"] = asset_display_name
            poses = self._poses(working, session) if send_opts["include_poses"] else None
            if poses is not None:
                extras["test_poses"] = poses
            start = weight_paint_start(args, session)
            if start is not None:
                # The Rig page's Paint Weights in Blender...: Blender opens in Weight Paint on the
                # active bone's vertex group. The package is still the bind pose.
                extras["start"] = start
            body = write_package(link.root, link.private_root, generation, [prepared],
                                 sidecars={self.asset_id: Path(result["metadata_path"])}, extras=extras)
            self.last_send_options = dict(send_opts)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                link.end_edit(prior_status)
                self.message = str(exc)
            raise
        with self._lock:
            link.publish_package(body, link.load_package_json(generation), mesh_revision=revision)
            self._notified_cdmw_revision = revision
            self.staged, self.review, self.pending_cloth_drop = None, None, False
            if not link.needs_launch():
                self.message = ("Sent the current mesh to the open Blender." if link.status.state == "connected"
                                else "Blender is still starting. It opens the current mesh.")
                return {"blender_bridge": self.state(), "launched": False}
            if args.get("attach_only"):
                link.mark_attach()
                self.message = "Waiting for a Blender with CDMW Bridge to connect."
                return {"blender_bridge": self.state(), "launched": False}
            link.mark_launch()
        try:
            if not blender:
                raise BlenderBridgeError("Choose Blender's program first (Install / Update Bridge in Blender).")
            staged_addon = launcher.stage_addon(link.root / "addon", bridge_root=link.bridge_root)
            command = launcher.launch_command(blender, staged_addon / "launch.py", link.root, link.link_id)
            pid = self._launch(command)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                link.end_edit(prior_status)
                self.message = str(exc)
            raise
        with self._lock:
            link.mark_launched(pid)
            self.message = "Starting Blender..."
            return {"blender_bridge": self.state(), "launched": True}

    @staticmethod
    def _pieces(session, parts) -> list[dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        for part in parts:
            row = rows.setdefault(part["piece"], {"piece": part["piece"], "stem": part["piece_stem"], "parts": []})
            if part.get("piece_display_name") and "display_name" not in row:
                row["display_name"] = str(part["piece_display_name"])
            row["parts"].append(int(part["part_index"]))
        return list(rows.values())

    def _poses(self, working, session) -> dict[str, Any] | None:
        skeleton = getattr(session, "skeleton", None) or getattr(working, "interchange_skeleton", None)
        if skeleton is None or self.pose_source is None:
            return None
        try:
            # The poses turn each bone about where the exported rig rests.
            return self.pose_source(displayed_skeleton(skeleton, displayed_appearance(session))).payload()
        except Exception as exc:  # noqa: BLE001 - poses are a preview aid; the edit still opens
            return {"poses": {"Rest": {}}, "order": ["Rest"], "sources": {}, "missing": {"*": str(exc)}}

    @staticmethod
    def _part_facts(authoring, working, session) -> list[dict[str, Any]]:
        from cdmw.services.mesh_asset_context import ASSET_ATTRIBUTE, ORIGIN_ATTRIBUTE, is_item_set

        facts = pac_part_facts(working, getattr(session, "original_data", None))
        context = session.archive_refit_context
        if is_item_set(context):
            # Each Part's piece is the source PAC it came from; the set's own PAC bytes are per piece.
            assets = {asset.asset_id: asset for asset in context.assets}
            order = {asset.asset_id: index for index, asset in enumerate(context.assets)}
            for index, part in enumerate(working.submeshes):
                owner = str(getattr(part, ASSET_ATTRIBUTE, ""))
                asset = assets.get(owner)
                if asset is None or index >= len(facts):
                    continue
                piece_facts = pac_part_facts(asset.source.mesh, getattr(asset.source, "original_data", None))
                origin = str(getattr(part, ORIGIN_ATTRIBUTE, ""))
                source_index = int(origin.rsplit(":", 1)[1]) if origin.startswith(owner + ":") else -1
                if 0 <= source_index < len(piece_facts):
                    facts[index].update(piece_facts[source_index])
                    facts[index]["piece_part_index"] = source_index
                facts[index]["piece"] = f"piece{order[owner]}"
                piece_path = str(getattr(asset.entry, "path", "") or "").strip()
                if piece_path:
                    facts[index]["piece_source_path"] = piece_path
                facts[index]["piece_stem"] = Path(piece_path or f"piece{order[owner]}").stem
        try:
            from cdmw.services.mesh_rust_jiggle import jiggle_ui_state

            jiggle = jiggle_ui_state(authoring, getattr(authoring, "pending_replacement", None))
            rows = {int(p.get("index", -1)): bool(p.get("bones")) for p in (jiggle or {}).get("parts", ())
                    if isinstance(p, Mapping)}
            for index, row in enumerate(facts):
                row["has_jiggle"] = rows.get(index, False)
        except Exception:  # noqa: BLE001 - jiggle badges are informational
            pass
        return facts

    @staticmethod
    def _archive_texture_fallback_resolver(archive_source, session, working, cache_dir: Path):
        """Extract Preview Core layered and `.pac_xml`/`.pami` DDS textures for exported submeshes."""
        from cdmw.services.mesh_export_materials import resolve_session_layered_materials

        working_path = str(getattr(working, "path", "") or "")

        def resolve(snapshot_mesh) -> None:
            resolve_session_layered_materials(
                snapshot_mesh,
                archive_source=archive_source,
                session=session,
                working_path=working_path,
                work_dir=cache_dir / "_layered_work",
                tex_dir=cache_dir / "_archive_textures",
                include_textures=True,
            )

        return resolve

    @staticmethod
    def _sync_normal_space_from_sidecar(metadata_path: Path, part_facts: list[dict[str, Any]]) -> None:
        sync_normal_space_from_sidecar(metadata_path, part_facts)

    # -- polling ------------------------------------------------------------------------
    def _handle_export_request_locked(self, link, seq: int, body: Mapping[str, Any]) -> dict[str, Any]:
        mode = str(body.get("mode", "game_file") or "game_file")
        request_id = body.get("request_id", int(seq))
        link.mailbox.send("export_result", {
            "request_id": request_id,
            "ok": False,
            "mode": mode,
            "output_path": "",
            "message": "Direct export from an Edit in Blender session uses Send to CDMW, then Build Mod in CDMW.",
            "warnings": [],
        })
        self.message = "Click Send to CDMW in Blender, then use Build Mod here."
        return {"kind": "export_failed", "mode": mode, "output_path": "", "text": self.message}

    def poll(self) -> list[dict[str, Any]]:
        with self._lock:
            self._finish_hub_return()
            link = self._set_aside or self.link
            if link is None:
                return []
            events = link.poll()
            out = []
            for event in events:
                if event["kind"] == "hello":
                    import re as _re
                    from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

                    self.blender_version = str(event.get("blender", ""))
                    note = str(event.get("note", "") or "")
                    remote_ver = str(event.get("addon_version", "") or "").strip()
                    self.remote_addon_version = remote_ver
                    bundled_ver = str(protocol.ADDON_VERSION)
                    r_parts = tuple(int(p) for p in _re.findall(r"\d+", remote_ver)) if remote_ver else ()
                    b_parts = tuple(int(p) for p in _re.findall(r"\d+", bundled_ver))
                    if not r_parts or r_parts < b_parts:
                        ver_warning = (
                            f"Connected Blender add-on is outdated (v{remote_ver or '3.0.0'} vs v{bundled_ver}). "
                            "Click Install / Update Bridge in Blender and restart Blender."
                        )
                        note = f"{note} {ver_warning}".strip() if note else ver_warning
                    elif r_parts > b_parts:
                        ver_warning = (
                            f"Connected Blender add-on (v{remote_ver}) is newer than this CDMW build (v{bundled_ver})."
                        )
                        note = f"{note} {ver_warning}".strip() if note else ver_warning
                    self.version_note = note
                    self.message = f"Blender {self.blender_version} connected."
                elif event["kind"] == "export_request":
                    out.append(self._handle_export_request_locked(link, event["seq"], event["body"]))
                    continue
                elif (event["kind"] == "return_ready" and link is self.link and self.staged is not None
                      and event["seq"] != self.staged.seq):
                    self.staged = self.review = None
                    self.message = "Blender sent a newer return. Review it before applying."
                elif (event["kind"] in {"faulted", "blender_missing", "blender_closed", "load_failed", "refused"}
                      and link is self.link):
                    self.message = str(event.get("text", ""))
                out.append(event)
            return out

    # -- Review / Apply -------------------------------------------------------------------
    def review_return(self, authoring, args: Mapping[str, Any], stop_event=None) -> dict[str, Any]:
        """Stage and verify the waiting return; with Fast Apply on and nothing to pause for, apply it."""

        with self._lock:
            link = self.link
            message = link.return_waiting if link is not None else None
            if link is None or message is None:
                raise BlenderBridgeError("Blender has not sent anything to review.")
            dirty = message["body"].get("dirty_pieces")
            has_textures = bool(message["body"].get("include_textures")) or any(
                ref.get("role") == "texture" for ref in (message["body"].get("files") or ())
            )
            if (message["body"].get("route") == "edit" and isinstance(dirty, list) and not dirty and not has_textures
                    and len({str(p.get("piece")) for p in link.package.get("parts", ())}) > 1):
                link.send_result("discarded", seq=int(message["seq"]), reasons=["No piece changed in Blender."])
                self.message = "Blender sent the set back unchanged; nothing to apply."
                return {"blender_bridge": self.state(), "outcome": "discarded"}
        try:
            # A hub handoff has already been verified. Its adapter holds no mailbox file refs.
            staged = (link.staged if isinstance(link, _HubReturnLinkAdapter)
                      else stage_return(link.root, link.private_root, message, link.package))
        except ReturnRefused as exc:
            outcome = "superseded" if exc.code == "SUPERSEDED" else "refused"
            with self._lock:
                link.send_result(outcome, seq=int(message["seq"]), reasons=[f"{exc.code}: {exc}"])
                self.message = f"Blender's return was {outcome}: {exc}"
                self.staged = self.review = None
            return {"blender_bridge": self.state(), "outcome": outcome}
        service = authoring.shadow_service
        session = service._session(authoring.shadow_session_id)
        revision = int(service.session_view(authoring.shadow_session_id).revision)
        conflict = link.cdmw_changed_since_send(revision)
        original = service.working_mesh(authoring.shadow_session_id, clone=True)
        edited = (import_session_edit(authoring, staged.assets[0], link.package.get("parts", ()))
                  if staged.route == "edit" else None)
        from cdmw.services.mesh_asset_context import is_item_set

        from .live_link import live_link_available

        context = session.archive_refit_context
        first_asset = staged.assets[0] if staged.assets else None
        summary = review_summary(original, edited, link.package.get("parts", ()), route=staged.route,
                                 conflict=conflict, fit_active=self._morph_active(authoring),
                                 archive_refit=context is not None and not is_item_set(context),
                                 textures=staged.textures, live_link=live_link_available(),
                                 verification=first_asset.verification if first_asset is not None else None,
                                 renamed=first_asset.renamed if first_asset is not None else None,
                                 texture_warnings=staged.texture_warnings,
                                 baked_preview_modified_keys=staged.baked_preview_modified_keys)
        review_topology(authoring, staged, link.package.get("parts", ()), summary)
        if staged.route == "replacement" and is_item_set(context):
            summary["warnings"].append({
                "code": "ITEM_SET_REPLACEMENT",
                "text": "Replacement edits apply one piece at a time; continuing opens that single piece in Mesh Editor.",
            })
        with self._lock:
            if self.link is not link or link.return_waiting is not message:
                raise BlenderBridgeError("This review is out of date. Review Blender's return again.")
            staged = self._record_review(staged, summary, revision)
        apply_now, reasons = fast_apply_decision(enabled=self.fast_apply, route=staged.route,
                                                 pauses=summary["fast_apply_pauses"])
        if apply_now:
            return self.apply_return(authoring, {"token": staged.token, "_fast": True}, stop_event)
        with self._lock:
            self.message = "Review Blender's return." if not self.fast_apply else (
                "Fast Apply paused: " + ", ".join(r for r in reasons if r != "FAST_APPLY_OFF"))
            return {"blender_bridge": self.state(), "outcome": "review", "pause_reasons": list(reasons)}

    def _record_review(self, staged: StagedReturn, summary: dict[str, Any], revision: int) -> StagedReturn:
        # A second review of the same files can describe a different working mesh.
        self.staged = replace(staged, token=secrets.token_hex(16))
        self.review = {**summary, "mesh_revision": revision}
        return self.staged

    def adopt_hub_return(self, authoring, staged: StagedReturn, package: Mapping[str, Any], *,
                         hub_link, on_result: Callable[..., None]) -> dict[str, Any]:
        """Attach a return staged by BlenderBridgeHub into this Mesh Editor session for Review."""

        service = authoring.shadow_service
        session = service._session(authoring.shadow_session_id)
        revision = int(service.session_view(authoring.shadow_session_id).revision)
        original = service.working_mesh(authoring.shadow_session_id, clone=True)
        pkg_source_raw = str(package.get("source_path") or "").strip()
        orig_source_raw = str(getattr(original, "path", "") or "").strip()
        pkg_source = pkg_source_raw.replace("\\", "/").strip("/").casefold()
        orig_source = orig_source_raw.replace("\\", "/").strip("/").casefold()
        if pkg_source and orig_source:
            pkg_is_local = ":" in pkg_source or pkg_source_raw.startswith(("/", "\\")) or Path(pkg_source_raw).is_file()
            orig_is_local = ":" in orig_source or orig_source_raw.startswith(("/", "\\")) or Path(orig_source_raw).is_file()
            if not pkg_is_local and not orig_is_local:
                same_target = (
                    pkg_source == orig_source
                    or (("/" not in pkg_source or "/" not in orig_source)
                        and pkg_source.rsplit("/", 1)[-1] == orig_source.rsplit("/", 1)[-1])
                )
                if not same_target:
                    raise BlenderBridgeError(
                        f"Blender's return is for {pkg_source}, not the open Mesh Editor target ({orig_source})."
                    )
        edited = (import_session_edit(authoring, staged.assets[0], package.get("parts", ()))
                  if staged.route == "edit" else None)
        from cdmw.services.mesh_asset_context import is_item_set

        from .live_link import live_link_available

        context = session.archive_refit_context
        first_asset = staged.assets[0] if staged.assets else None
        summary = review_summary(
            original,
            edited,
            package.get("parts", ()),
            route=staged.route,
            conflict=False,
            fit_active=self._morph_active(authoring),
            archive_refit=context is not None and not is_item_set(context),
            textures=staged.textures,
            live_link=live_link_available(),
            verification=first_asset.verification if first_asset is not None else None,
            renamed=first_asset.renamed if first_asset is not None else None,
            texture_warnings=staged.texture_warnings,
            baked_preview_modified_keys=staged.baked_preview_modified_keys,
        )
        review_topology(authoring, staged, package.get("parts", ()), summary)
        with self._lock:
            newer = "A newer edit of this mesh arrived from Blender."
            self.complete_replacement(applied=False, reason=newer)
            self._leave_hub_return("superseded", newer)
            if self.link is not None and self.link.status.state not in {"closed", "faulted"}:
                # Blender is still open on it; it takes over again once this edit is answered.
                self._set_aside = self.link
            self.link = _HubReturnLinkAdapter(hub_link, package, staged, on_result, revision)
            self._record_review(staged, summary, revision)
            self.pending_cloth_drop = False
            self._clear_handoff()
            self.message = "Review Blender's return."
            return self.state()

    def _require_current_review(self, token: str, revision: int):
        """Check both edit and replacement reviews while holding the controller lock."""
        staged, review, link = self.staged, self.review, self.link
        if staged is None or link is None or review is None or token != staged.token:
            raise BlenderBridgeError("This review is out of date. Review Blender's return again.")
        if (link.return_waiting is None or link.return_waiting["seq"] != staged.seq
                or revision != review["mesh_revision"]):
            self.staged = self.review = None
            self.message = "This review is out of date. Review Blender's return again."
            raise BlenderBridgeError(self.message)
        return staged, review, link

    def apply_return(self, authoring, args: Mapping[str, Any], stop_event=None) -> dict[str, Any]:
        revision = int(authoring.shadow_service.session_view(authoring.shadow_session_id).revision)
        with self._lock:
            staged, review, link = self._require_current_review(str(args.get("token", "")), revision)
            if "BOTH_CHANGED" in review.get("fast_apply_pauses", ()) and args.get("choice") != "apply_blender":
                if args.get("_fast"):
                    raise BlenderBridgeError("Both sides changed; choose in the Review.")
                if args.get("choice") != "apply_blender":
                    raise BlenderBridgeError("Both sides changed. Choose Update Blender instead, or Apply Blender's "
                                             "version.")
            if staged.route != "edit" and not review.get("direct_topology"):
                raise BlenderBridgeError("Topology changed: continue in Import Replacement.")
            package_rows = list(link.package.get("parts", ()))
            dirty = (link.return_waiting or {}).get("body", {}).get("dirty_pieces")
            send_options = dict(link.package.get("send_options") or {})
        # A texture CDMW cannot place must not keep the artist from getting the shape.
        texture_rows = [] if args.get("skip_textures") else _texture_rows(staged, package_rows)
        try:
            batch = prepare_texture_batch(texture_rows, args.get("_texture_context"), stop_event)
        except ValueError as exc:
            with self._lock:
                self.message = f"Blender's textures cannot be used: {exc} Apply without Textures keeps the shape."
            raise
        if texture_rows:
            revision = int(authoring.shadow_service.session_view(authoring.shadow_session_id).revision)
            with self._lock:
                self._require_current_review(str(args["token"]), revision)
        if staged.route == "replacement":
            # Keep the review and the staged files on a failed transfer. The artist
            # can still choose the manual material and part mapping route.
            result = apply_topology(authoring, staged, package_rows, args, batch, stop_event)
        else:
            try:
                result = apply_staged_edit(
                    authoring, staged, stop_event, package_rows=package_rows,
                    dirty_pieces=dirty, send_options=send_options, texture_batch=batch,
                )
            except (ReturnRefused, ValueError, RuntimeError) as exc:
                if stop_event is not None and stop_event.is_set():
                    raise  # Cancelled, not refused: the return is still there to apply again.
                with self._lock:
                    link.send_result("refused", seq=staged.seq, reasons=[str(exc)])
                    self.message = f"Blender's edit was not applied: {exc}"
                    self.staged = self.review = None
                raise
        revision = int(result["mesh_revision"])
        with self._lock:
            parts = [p["name"] for p in (review or {}).get("parts", ()) if p.get("moved") or p.get("weights")
                     or p.get("normals") or p.get("uv0")]
            link.mesh_revision_sent = revision
            # Nothing bakes the Fit yet: a Morph profile stays live and is only disclosed (fit_active).
            link.send_result("applied", seq=staged.seq, fit_baked=False,
                             synced_revision=revision, parts=parts,
                             reasons=[w["text"] for w in (review or {}).get("warnings", ())])
            self.message = ("Applied Blender's edit (Fast Apply)." if args.get("_fast")
                            else "Applied Blender's edit.") + (f" Parts: {', '.join(parts)}" if parts else "")
            self.staged = self.review = None
            result["blender_bridge_textures"] = [
                {k: v for k, v in row.items() if k != "part"} for row in texture_rows
            ]
            result["blender_bridge_live_edit"] = bool(args.get("live_edit")) and bool((review or {}).get("live_link"))
            self.after_apply = {"texture_warnings": list(getattr(staged, "texture_warnings", ())),
                                "live_edit": result["blender_bridge_live_edit"]}
            result["blender_bridge"] = self.state()
            return result

    def send_texture_update(self, entries, *, expected_package=None) -> dict[str, Any]:
        """Texture-only reload in Blender: role PNGs (normals in DirectX) replace pixels in place."""

        import shutil

        from cdmw.blender_addon.cdmw_blender_bridge.core.protocol import TEXTURE_ROLES, file_ref

        with self._lock:
            link = self.link
            if link is None or link.status.state != "connected":
                raise BlenderBridgeError("Blender is not connected.")
            if expected_package is not None and link.package is not expected_package:
                raise BlenderBridgeError("The linked Blender package has changed.")
            folder = link.root / "textures" / f"{link.mailbox.last_sent + 1:06d}"
            folder.mkdir(parents=True, exist_ok=True)
            refs = []
            for index, entry in enumerate(entries):
                role = str(entry["role"])
                if role not in TEXTURE_ROLES:
                    raise BlenderBridgeError(f"Unknown texture role {role!r}.")
                target = folder / f"t{index}-{role}.png"
                if "rgba" in entry:
                    from PIL import Image

                    Image.fromarray(entry["rgba"], "RGBA").save(target)
                else:
                    shutil.copyfile(entry["png"], target)
                refs.append(file_ref(link.root, target, role="texture", texture_role=role,
                                     asset_id=str(entry.get("asset_id", self.asset_id)),
                                     part_index=int(entry.get("part_index", 0)), normal_space="directx"))
            link.mailbox.send("texture_update", {"files": refs})
            self.message = f"Sent {len(refs)} texture(s) to Blender."
            return {"blender_bridge": self.state(), "sent": len(refs)}

    def take_after_apply(self) -> dict[str, Any] | None:
        with self._lock:
            pending, self.after_apply = self.after_apply, None
            return pending

    def discard_return(self, args: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            link = self.link
            if link is None or link.return_waiting is None:
                raise BlenderBridgeError("Blender has not sent anything to discard.")
            link.send_result("discarded", seq=int(link.return_waiting["seq"]), reasons=["Discarded in CDMW."])
            self.staged = self.review = None
            self.message = "Discarded Blender's return."
            return {"blender_bridge": self.state()}

    def update_blender_instead(self, authoring, args: Mapping[str, Any], stop_event=None) -> dict[str, Any]:
        with self._lock:
            link = self.link
            if link is not None and link.return_waiting is not None:
                link.send_result("superseded", seq=int(link.return_waiting["seq"]),
                                 reasons=["CDMW sent its newer mesh to Blender instead."])
            self.staged = self.review = None
            merged_args = {**dict(self.last_send_options), **dict(args)}
            if isinstance(link, CdmwLink):
                merged_args["attach_only"] = True
        return self.edit_in_blender(authoring, merged_args, stop_event)

    def replacement_handoff(self, token: str, *, mesh_revision: int) -> StagedReturn:
        with self._lock:
            staged, _, link = self._require_current_review(token, mesh_revision)
            if staged.route != "replacement":
                raise BlenderBridgeError("This replacement review is out of date. Review Blender's return again.")
            self.handoff_textures = _texture_rows(staged, link.package.get("parts", ()))
            self.pending_cloth_drop = False
            # Blender hears "applied" only once the replacement is actually applied.
            self.handoff_seq = staged.seq
            self.handoff_path = str(staged.assets[0].glb)
            self.handoff_token = ""
            self.handoff_texture_warnings = tuple(getattr(staged, "texture_warnings", ()) or ())
            self.staged = self.review = None
            self.message = "Continue in Import Replacement."
            return staged

    def take_handoff_warnings(self) -> tuple[str, ...]:
        with self._lock:
            warnings = tuple(self.handoff_texture_warnings)
            self.handoff_texture_warnings = ()
            return warnings

    def _clear_handoff(self):
        self.handoff_seq = None
        self.handoff_path = self.handoff_token = ""
        self.handoff_textures = []
        self.handoff_texture_warnings = ()

    def replacement_choice_failed(self, seq):
        """A failed picker leaves the original message available for a new review."""
        with self._lock:
            if self.handoff_seq == seq and not self.handoff_token:
                self._clear_handoff()

    def bind_replacement(self, path, token):
        with self._lock:
            if self.handoff_seq is None:
                return
            if self.handoff_path == str(path):
                self.handoff_token = token
            else:
                # Another selection cannot inherit a pending return's maps or acknowledgement.
                self.complete_replacement(applied=False)

    def complete_replacement(self, *, applied: bool, reason: str = "") -> None:
        with self._lock:
            if self.handoff_seq is None or self.link is None:
                return
            seq = self.handoff_seq
            self._clear_handoff()
            if applied:
                self.link.send_result("applied", seq=seq, reasons=["Applied in Import Replacement."])
                self.message = "Applied Blender's model as a replacement."
            else:
                self.link.send_result("discarded", seq=seq, reasons=[reason or "Import Replacement was cancelled."])
                self.pending_cloth_drop = False

    def drop_cloth(self, authoring, stop_event=None) -> dict[str, Any]:
        from cdmw.services.mesh_rust_replacement import run_replacement_command

        from .handoff import cloth_drop_commands

        commands = cloth_drop_commands(authoring.state_payload(include_document=False))
        result: dict[str, Any] = {}
        for name, arguments in commands:
            result = run_replacement_command(authoring, name, arguments, stop_event) or {}
        with self._lock:
            self.pending_cloth_drop = False
            self.message = "Dropped the old cloth binding; bind cloth again in Cloth / Guides if you need it."
            out = dict(result) if isinstance(result, Mapping) else {}
            out["blender_bridge"] = self.state()
            return out

    def set_fast_apply(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self.fast_apply = bool(enabled)
            return {"blender_bridge": self.state()}

    def install(self, args: Mapping[str, Any], stop_event=None) -> dict[str, Any]:
        blender = str(args.get("_blender", "") or "")
        if not blender:
            raise BlenderBridgeError("Choose Blender's program first.")
        from .link import bridge_roots

        bridge_root, _private = bridge_roots(self.workspace)
        bridge_root.mkdir(parents=True, exist_ok=True)
        result = launcher.install_or_update(blender, self.workspace / "blender_bridge_install", bridge_root=bridge_root,
                                            stop_event=stop_event)
        with self._lock:
            self.message = "Installed CDMW Bridge in Blender. Restart Blender if it is open."
            return {"blender_bridge": self.state(), "install": {"archive": Path(result["archive"]).name}}

    def close(self) -> None:
        with self._lock:
            for link in (self.link, self._set_aside):
                if link is not None:
                    link.close()
            self._set_aside = None

    # -- state for the Rust panel (counts only, well under the line limit) -----------------
    def state(self, *, mesh_revision: int | None = None) -> dict[str, Any]:
        with self._lock:
            link = self.link
            status = link.status if link is not None else None
            waiting = link.return_waiting if link is not None else None
            if (waiting is not None and self.handoff_seq is not None
                    and int(waiting.get("seq", -1)) == int(self.handoff_seq)):
                # Replacement is actively handed off to Import Replacement; clear the stale prompt.
                waiting = None
            cdmw_changed = bool(link is not None and mesh_revision is not None
                                and link.cdmw_changed_since_send(mesh_revision))
            if (cdmw_changed and link is not None and status is not None and status.state == "connected"
                    and hasattr(link, "notify_cdmw_changed")
                    and int(mesh_revision) != getattr(self, "_notified_cdmw_revision", -1)):
                try:
                    link.notify_cdmw_changed(int(mesh_revision))
                    self._notified_cdmw_revision = int(mesh_revision)
                except OSError:
                    pass
            sync = sync_state(blender_dirty=bool(link and link.blender_dirty), cdmw_changed=cdmw_changed,
                              return_waiting=waiting is not None)
            review = self.review
            return {
                "link": status.state if status else "none",
                "link_label": LINK_LABELS[status.state if status else "none"],
                "sync": sync, "sync_label": SYNC_LABELS[sync],
                "blender": self.blender_version, "version_note": self.version_note,
                "remote_addon_version": self.remote_addon_version,
                "message": self.message[:400], "fast_apply": self.fast_apply,
                "return_waiting": None if waiting is None else {"seq": int(waiting["seq"]),
                                                                  "route": waiting["body"].get("route")},
                "review": None if review is None or self.staged is None else {
                    "token": self.staged.token, "route": review["route"],
                    "direct_topology": bool(review.get("direct_topology")),
                    "parts": [{k: p[k] for k in ("index", "name", "vertices", "moved", "largest_move", "normals",
                                                  "uv0", "weights", "cloth", "heavy_cloth_displacement") if k in p}
                              for p in review["parts"][:64]],
                    "warnings": review["warnings"][:8], "pauses": review["fast_apply_pauses"],
                    "fit_active": review["fit_active"], "textures": review.get("textures", [])[:16],
                    "live_link": bool(review.get("live_link"))},
                "pending_cloth_drop": self.pending_cloth_drop,
                "link_id": link.link_id if link is not None else "",
                "send_options": dict(self.last_send_options),
            }


def after_replacement_apply(authoring, result, stop_event=None):
    """The replacement writer already validated the transfer before publishing."""
    controller = getattr(authoring, "blender_bridge", None)
    if controller is None or getattr(controller, "handoff_seq", None) is None:
        return result
    controller.complete_replacement(applied=True)
    out = dict(result) if isinstance(result, Mapping) else {}
    out["blender_bridge_cloth_dropped"] = 0
    return out


def weight_paint_start(args: Mapping[str, Any], session) -> dict[str, Any] | None:
    """``{"mode": "weight_paint", "bone": name}`` when an edit asks to start in Weight Paint."""

    start_in = str(args.get("start_in", "") or "")
    if not start_in:
        return None
    if start_in != "weight_paint":
        raise BlenderBridgeError(f"Blender cannot start in {start_in!r}.")
    bone = args.get("bone", "")
    if not isinstance(bone, str) or len(bone) > 128:
        raise BlenderBridgeError("The bone to paint must be a bone name.")
    if bone:
        names = {str(getattr(item, "name", "")) for item in getattr(getattr(session, "skeleton", None), "bones", ()) or ()}
        if bone not in names:
            raise BlenderBridgeError(f"{bone} is not a bone of this mesh's rig.")
    return {"mode": "weight_paint", "bone": bone}


def run_command(authoring, command: str, args: Mapping[str, Any], stop_event=None) -> dict[str, Any]:
    """Dispatch one `blender_bridge_*` command for the Mesh Editor authoring session."""

    controller = getattr(authoring, "blender_bridge", None)
    if controller is None:
        workspace = args.get("_workspace")
        if not workspace:
            from .link import default_workspace

            workspace = default_workspace()
        controller = BlenderBridgeController(workspace)
        authoring.blender_bridge = controller
    if command in {"blender_bridge_edit", "blender_bridge_update_blender"} and "_archive_source" in args:
        from .bodies import ArchiveBodies

        controller.pose_source = ArchiveBodies(args.get("_archive_source")).pose_source()
    if command == "blender_bridge_edit":
        return controller.edit_in_blender(authoring, args, stop_event)
    if command == "blender_bridge_review":
        return controller.review_return(authoring, args, stop_event)
    if command == "blender_bridge_apply":
        return controller.apply_return(authoring, args, stop_event)
    if command == "blender_bridge_discard":
        return controller.discard_return(args)
    if command == "blender_bridge_update_blender":
        return controller.update_blender_instead(authoring, args, stop_event)
    if command == "blender_bridge_fast_apply":
        return controller.set_fast_apply(bool(args.get("enabled")))
    if command == "blender_bridge_install":
        return controller.install(args, stop_event)
    if command == "blender_bridge_drop_cloth":
        return controller.drop_cloth(authoring, stop_event)
    if command == "blender_bridge_close":
        controller.close()
        return {"blender_bridge": controller.state()}
    raise BlenderBridgeError(f"Unknown Blender Bridge command {command!r}.")


__all__ = ["BlenderBridgeController", "BlenderBridgeError", "COMMANDS", "MESH_CHANGING_COMMANDS", "run_command"]
