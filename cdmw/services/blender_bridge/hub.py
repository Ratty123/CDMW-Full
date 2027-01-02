"""CDMW's always-open link for Blender-first work.

An artist modelling or browsing inside Blender joins this link automatically,
searches and pulls game meshes, rigs, and reference bodies, and sends edits or
new models back to CDMW. No Mesh Editor session needs to be open upfront.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping, Sequence

from cdmw.blender_addon.cdmw_blender_bridge.core.protocol import rig_display_mode

from . import launcher
from .link import CdmwLink, pid_alive, prune_stale_bridge_links
from .package import write_package
from .returns import ReturnRefused, StagedReturn, stage_return

#: The rig and body presets the panel offers, plus the open Mesh Editor asset.
BODY_TARGETS = ("Kliff 1_phm", "Damiane 2_phw", "Oongka 5_pom")
OPEN_ASSET = "open_asset"
HUB_STEM = "CDMW"
_KEPT_SCENE_REPORTS = 32

#: target -> (mesh, skeleton) or a refusal string
BodyResolver = Callable[[str], "tuple[Any, Any] | str"]


class BlenderBridgeHub:
    def __init__(
        self,
        workspace: Path | str,
        *,
        resolve_body: BodyResolver | None = None,
        list_targets: Callable[[], list[str]] | None = None,
        catalog: Any = None,
        exporter: Any = None,
        preview_renderer: Any = None,
        game_root: str = "",
        dmm_mods_root: str = "",
        on_config_update: Callable[[dict[str, Any]], None] | None = None,
        live_preview_handler: Callable[[dict[str, Any]], str] | None = None,
        defer_live_preview: bool = False,
        gui_running: bool = True,
        clock: Callable[[], float] = time.time,
        alive: Callable[[int], bool] = pid_alive,
    ) -> None:
        self.workspace = Path(workspace)
        self.resolve_body = resolve_body
        self.list_targets = list_targets
        self.catalog = catalog
        self.exporter = exporter
        self.preview_renderer = preview_renderer
        self.game_root = str(game_root or "")
        self.dmm_mods_root = str(dmm_mods_root or "")
        self.on_config_update = on_config_update
        self.live_preview_handler = live_preview_handler
        self.defer_live_preview = bool(defer_live_preview)
        self.gui_running = bool(gui_running)
        self._lock = threading.RLock()
        self._preview_cv = threading.Condition(self._lock)
        self._preview_closed = False
        self._latest_preview_request_id = 0
        self._active_preview_stop: threading.Event | None = None
        self._pending_preview: dict[str, Any] | None = None
        self._preview_thread: threading.Thread | None = None
        try:
            prune_stale_bridge_links(self.workspace, alive=alive, now=clock())
        except OSError:
            pass
        self.link = CdmwLink(self.workspace, HUB_STEM, asset_label="CDMW (Blender-first)", clock=clock, alive=alive)
        self.link.begin_export()
        self.link.mark_attach()
        self.generation = 0
        self.new_item: StagedReturn | None = None
        self.pending_mesh_returns: dict[int, dict[str, Any]] = {}
        self.pending_animation_returns: dict[int, dict[str, Any]] = {}
        #: asset_id -> pulled package snapshot for round-trip verification
        self.pulled_assets: dict[str, dict[str, Any]] = {}
        #: asset_id -> pulled animation metadata for round-trip verification
        self.pulled_animations: dict[str, dict[str, Any]] = {}
        #: Answers to scene commands, by request number, until whoever asked picks them up.
        self._scene_reports: dict[int, dict[str, Any]] = {}
        self._scene_requests = 0
        self.message = ""
        self.version_note = ""
        self.package: dict[str, Any] = {"generation": 0, "assets": [], "parts": []}
        # The fixed targets now; installed DMM bodies on the first poll, off the UI thread.
        self._extra_targets: list[str] | None = None
        self._last_archives_loaded: bool | None = None
        self._archives_dirty = False
        self._load_pulled_index()
        self._advertise()

    def _catalog_status(self) -> dict[str, Any]:
        if self.catalog is None:
            return {"archives_loaded": False, "archive_entries": 0}
        try:
            return dict(self.catalog.status())
        except Exception:  # noqa: BLE001
            return {"archives_loaded": False, "archive_entries": 0}

    def _advertise(self) -> None:
        from cdmw.blender_addon.cdmw_blender_bridge.core import registry

        status = self._catalog_status()
        self._last_archives_loaded = bool(status.get("archives_loaded", False))
        self.link.registry_extra = {
            "kind": "hub",
            "targets": self.targets(),
            "archives_loaded": self._last_archives_loaded,
        }
        registry.register_link(
            self.link.bridge_root,
            link_id=self.link.link_id,
            asset_label=self.link.asset_label,
            cdmw_pid=self.link.cdmw_pid,
            **self.link.registry_extra,
        )

    def mark_archives_changed(self) -> None:
        """Flag archive availability as dirty without acquiring the hub lock on the UI thread."""

        self._archives_dirty = True

    def notify_archives_changed(self) -> None:
        """Refresh registry and tell a connected Blender that archive availability changed."""

        with self._lock:
            self._archives_dirty = False
            self._advertise()
            if self.link.status.state == "connected":
                self._send_hub_status()

    def _send_hub_status(self) -> None:
        status = self._catalog_status()
        live_ok = False
        try:
            from .live_link import live_link_available

            live_ok = bool(live_link_available())
        except Exception:  # noqa: BLE001
            live_ok = False
        from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

        self.link.mailbox.send("hub_status", {
            "archives_loaded": bool(status.get("archives_loaded", False)),
            "archive_entries": int(status.get("archive_entries", 0) or 0),
            "targets": self.targets(),
            "game_root": self.game_root,
            "dmm_mods_root": self.dmm_mods_root,
            "bundled_addon_version": protocol.ADDON_VERSION,
            "live_link_available": live_ok,
            "gui_running": bool(self.gui_running),
        })

    def _pulled_index_path(self) -> Path:
        from .link import bridge_roots

        _pub, private_parent = bridge_roots(self.workspace)
        return private_parent / "pulled_index.json"

    def _load_pulled_index(self) -> None:
        import json

        path = self._pulled_index_path()
        if not path.is_file():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        rows = payload.get("assets") if isinstance(payload, Mapping) else payload
        if not isinstance(rows, list):
            return
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            aid = str(row.get("asset_id") or "").strip()
            pkg_path_str = str(row.get("package_path") or "").strip()
            if not aid or not pkg_path_str or aid in self.pulled_assets:
                continue
            pkg_path = Path(pkg_path_str)
            if not pkg_path.is_file():
                continue
            try:
                pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            self.pulled_assets[aid] = {
                "asset_id": aid,
                "stem": str(row.get("stem") or aid),
                "display_name": str(row.get("display_name") or ""),
                "character_stem": str(row.get("character_stem") or ""),
                "source_path": str(row.get("source_path") or ""),
                "sidecar": str(row.get("sidecar") or ""),
                "local_file": bool(row.get("local_file", False)),
                "generation": int(row.get("generation", 0) or 0),
                "package_path": str(pkg_path),
                "package": pkg,
            }

    def _save_pulled_index(self) -> None:
        from cdmw.blender_addon.cdmw_blender_bridge.core.mailbox import atomic_write_json

        path = self._pulled_index_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            rows: list[dict[str, Any]] = []
            for aid, item in self.pulled_assets.items():
                pkg_path = str(item.get("package_path") or "")
                if not pkg_path:
                    gen = int(item.get("generation", 0) or 0)
                    cand = self.link.root / "packages" / f"{gen:04d}" / "package.json"
                    if cand.is_file():
                        pkg_path = str(cand)
                if not pkg_path:
                    continue
                rows.append({
                    "asset_id": str(aid),
                    "stem": str(item.get("stem") or aid),
                    "display_name": str(item.get("display_name") or ""),
                    "character_stem": str(item.get("character_stem") or ""),
                    "source_path": str(item.get("source_path") or ""),
                    "sidecar": str(item.get("sidecar") or ""),
                    "local_file": bool(item.get("local_file", False)),
                    "generation": int(item.get("generation", 0) or 0),
                    "package_path": pkg_path,
                })
            if len(rows) > 64:
                rows = rows[-64:]
            atomic_write_json(path, {"assets": rows})
        except OSError:
            pass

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
            if self._archives_dirty:
                self._advertise()
                if self.link.status.state == "connected":
                    self._send_hub_status()
                self._archives_dirty = False
            events = self.link.poll()
        last_search_idx = -1
        last_preview_idx = -1
        for idx, event in enumerate(events):
            kind = event.get("kind")
            if kind == "search_request":
                last_search_idx = idx
            elif kind == "preview_request":
                last_preview_idx = idx
        out = []
        for idx, event in enumerate(events):
            kind = event.get("kind")
            if kind == "search_request" and idx != last_search_idx:
                continue
            if kind == "preview_request" and idx != last_preview_idx:
                continue
            sent_before = self.link.mailbox.last_sent
            try:
                out.extend(self._answer(event))
            except Exception as exc:  # noqa: BLE001 - one request that fails must not end the bridge
                out.append(self._answer_failed(event, exc, sent_before=sent_before))
        with self._lock:
            if self.link.status.state in {"blender_missing", "blender_closed"}:
                # The hub outlives any one Blender: wait, without a deadline, for the next hello.
                from dataclasses import replace

                self.link.status = replace(self.link.status, state="waiting_hello", since=self.link.clock(), reason="")
        return out

    def _answer(self, event: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Do what one message from Blender asks for; return what CDMW's window should know."""

        kind = event.get("kind")
        if kind == "hello":
            with self._lock:
                self._send_hub_status()
                note = self._addon_note(str(event.get("addon_version", "") or ""))
            return [*note, dict(event)]
        if kind in {"rig_pull_request", "asset_pull_request", "local_import_request"}:
            return [self._answer_pull(kind, event["seq"], event["body"])]
        if kind == "search_request":
            return [self._answer_search(event["seq"], event["body"])]
        if kind == "preview_request":
            with self._lock:
                return [self._answer_preview_request(event["seq"], event["body"])]
        if kind == "export_request":
            return [self._answer_export_request(event["seq"], event["body"])]
        if kind == "config_update":
            if callable(self.on_config_update):
                try:
                    self.on_config_update(dict(event["body"]))
                except Exception as exc:  # noqa: BLE001 - told to the user
                    return [{"kind": "config_failed", "text": str(exc) or type(exc).__name__}]
            return [{"kind": "config_updated"}]
        if kind == "scene_report":
            with self._lock:
                self._scene_reports[int(event["body"]["request_id"])] = dict(event["body"])
                for stale in sorted(self._scene_reports)[:-_KEPT_SCENE_REPORTS]:
                    del self._scene_reports[stale]
            return [{"kind": "scene_report", "action": event["body"]["action"]}]
        if kind == "return_ready":
            with self._lock:
                return [self._take_return(event["message"])]
        return [dict(event)]

    def _addon_note(self, remote: str) -> list[dict[str, Any]]:
        """An older add-on in Blender: remember it for the panel and tell the user."""

        self.version_note = launcher.addon_version_note(remote)
        if not self.version_note:
            return []
        return [{"kind": "addon_version_mismatch", "remote_version": remote.strip(),
                 "bundled_version": launcher.addon_version(), "text": self.version_note}]

    def _answer_failed(self, event: Mapping[str, Any], exc: Exception, *, sent_before: int) -> dict[str, Any]:
        """Blender waits for an answer to every request, so a request that broke gets a refusal."""

        kind = str(event.get("kind") or "")
        body = event.get("body") or {}
        reason = str(exc) or type(exc).__name__
        failed = {"kind": "request_failed", "request": kind, "text": reason}
        reply = {
            "rig_pull_request": "package_ready", "asset_pull_request": "package_ready",
            "local_import_request": "package_ready", "search_request": "search_results",
            "preview_request": "preview_ready", "export_request": "export_result", "return_ready": "return_result",
        }.get(kind, "")
        try:
            with self._lock:
                mailbox = self.link.mailbox
                if not reply or self._preview_closed or mailbox.was_sent(reply, after=sent_before):
                    return failed
                if reply == "package_ready":
                    self._refuse_pull(self.generation, str(body.get("target") or body.get("path") or kind), reason)
                elif reply == "return_result":
                    self.link.send_result("refused", seq=int(event["seq"]), reasons=[reason])
                elif reply == "search_results":
                    mailbox.send(reply, {"request_id": body.get("request_id", int(event["seq"])), "total": 0,
                                         "query": str(body.get("query", "") or ""), "results": [], "error": reason})
                else:
                    mailbox.send(reply, {"request_id": body.get("request_id", int(event["seq"])), "ok": False,
                                         "mode": str(body.get("mode", "") or ""), "path": str(body.get("path", "") or ""),
                                         "kind": str(body.get("kind", "") or ""), "output_path": "", "files": [],
                                         "message": reason, "error": reason, "warnings": []})
        except OSError as problem:
            failed["text"] = f"{reason} ({problem})"
        return failed

    # -- the scene in Blender, for AI connections ----------------------------------
    def request_scene(self, action: str, arguments: Mapping[str, Any] | None = None) -> int:
        """Ask the connected Blender to report on or change its scene; returns the number to collect it by."""

        from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

        with self._lock:
            if self.link.status.state != "connected":
                raise RuntimeError("No Blender with the CDMW Bridge is connected.")
            hello = getattr(self.link, "hello", None) or {}
            if protocol.SCENE_CAPABILITY not in (hello.get("capabilities") or ()):
                raise RuntimeError("The CDMW Bridge in Blender is too old for this. Click Install / Update Bridge in "
                                   "Blender and restart Blender.")
            self._scene_requests += 1
            number = self._scene_requests
            self.link.mailbox.send("scene_command", {"request_id": number, "action": action,
                                                     "arguments": dict(arguments or {})})
            return number

    def take_scene_report(self, request_id: int) -> dict[str, Any] | None:
        with self._lock:
            return self._scene_reports.pop(int(request_id), None)

    def _answer_search(self, seq: int, body: Mapping[str, Any]) -> dict[str, Any]:
        request_id = body.get("request_id", int(seq))
        kind = str(body.get("kind", "mesh") or "mesh")
        category = str(body.get("category", "all") or "all")
        query = str(body.get("query", "") or "")
        ext = str(body.get("ext", "all") or "all")
        hide_lods = bool(body.get("hide_lods", True)) if "hide_lods" in body else False
        limit = int(body.get("limit", 80) or 80)
        with self._lock:
            catalog = self.catalog
        if catalog is None:
            payload = {
                "request_id": request_id,
                "kind": kind,
                "category": category,
                "query": query,
                "ext": ext,
                "total": 0,
                "results": [],
                "error": "Load the game archives in CDMW first.",
            }
        elif kind in {"mesh", "character", "animation", "outfit"}:
            if hasattr(catalog, "search_assets") and (category != "all" or "hide_lods" in body):
                payload = catalog.search_assets(
                    query, kind=kind, category=category, ext=ext, hide_lods=hide_lods, limit=limit,
                )
            elif kind == "mesh":
                payload = catalog.search_meshes(query, ext=ext, category=category, hide_lods=hide_lods, limit=limit)
            elif kind == "character":
                payload = catalog.search_characters(query, limit=limit)
            else:
                payload = catalog.search_animations(query, hide_lods=hide_lods, limit=limit)
            payload["request_id"] = request_id
        else:
            payload = {
                "request_id": request_id,
                "kind": kind,
                "category": category,
                "query": query,
                "ext": ext,
                "total": 0,
                "results": [],
                "error": f"Unknown browse category: {kind}.",
            }
        with self._lock:
            if not self._preview_closed:
                self.link.mailbox.send("search_results", payload)
        return {"kind": "search_answered", "query": query, "total": int(payload.get("total", 0) or 0)}

    def _answer_pull(self, kind: str, seq: int, body: Mapping[str, Any]) -> dict[str, Any]:
        if kind == "rig_pull_request":
            return self._answer_rig_pull(seq, body)
        if kind == "local_import_request":
            return self._answer_local_import(seq, body)
        return self._answer_asset_pull(seq, body)

    def _answer_asset_pull(self, seq: int, body: Mapping[str, Any]) -> dict[str, Any]:
        kind = str(body.get("kind", "mesh") or "mesh")
        path = str(body.get("path", "") or "").strip()
        options = dict(body.get("options") or {})
        with self._lock:
            self.generation += 1
            generation = self.generation
            catalog = self.catalog
            private_root = self.link.private_root
        if catalog is None:
            with self._lock:
                return self._refuse_pull(generation, path or kind, "Load the game archives in CDMW first.")
        if kind == "character":
            return self._answer_character_pull(seq, generation, path, options=options)
        if kind == "animation":
            return self._answer_animation_pull(seq, generation, path, options=options)
        if kind == "outfit":
            return self._answer_outfit_pull(generation, path, options=options)
        if kind != "mesh":
            with self._lock:
                return self._refuse_pull(generation, path or kind, f"Unknown asset kind: {kind}.")
        try:
            resolved = catalog.resolve_mesh_for_bridge(path, work_dir=private_root, options=options)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                return self._refuse_pull(generation, path or "mesh", str(exc))
        return self._publish_pulled_mesh(seq, generation, path, resolved, options=options)

    def _answer_outfit_pull(self, generation: int, path: str, *, options: Mapping[str, Any]) -> dict[str, Any]:
        """Name the models of an outfit. Blender then asks for them one by one, as if each had been ticked."""

        name, rows = self.catalog.outfit_pieces(path, body=str(options.get("body") or ""))
        with self._lock:
            self.link.mailbox.send("package_ready", {"generation": generation, "files": [], "kind": "outfit_pieces",
                                                     "path": path, "name": name, "pieces": rows})
            self.message = f"Sent the {len(rows)} pieces of {name} to Blender."
        return {"kind": "outfit_sent", "path": path, "name": name, "pieces": len(rows)}

    def _publish_pulled_mesh(
        self,
        seq: int,
        generation: int,
        path: str,
        resolved: Any,
        *,
        options: Mapping[str, Any] | None = None,
        local_file: bool = False,
    ) -> dict[str, Any]:
        if isinstance(resolved, str) or not isinstance(resolved, Mapping):
            with self._lock:
                return self._refuse_pull(generation, path or "mesh", str(resolved or "Could not load that mesh."))
        prepared = resolved["prepared"]
        opts = dict(options or {})
        load_textures = bool(opts.get("load_textures", False))
        load_skeleton = bool(opts.get("load_skeleton", True))
        load_poses = bool(opts.get("load_poses", True)) and load_skeleton
        rig_display = rig_display_mode(opts.get("rig_display"))
        extras: dict[str, Any] = {
            "kind": "pulled_mesh",
            "append": True,
            "local_file": bool(local_file),
            "attach_selected_rig": bool(opts.get("attach_selected_rig", False)),
            "source": resolved["stem"],
            "source_path": resolved["source_path"],
            "request_seq": int(seq),
            "send_options": {
                "include_textures": load_textures,
                "include_rig": load_skeleton,
                "include_poses": load_poses,
                "rig_display": rig_display,
                "material_preview": bool(opts.get("material_preview", load_textures)) and load_textures,
            },
        }
        if resolved.get("display_name"):
            extras["display_name"] = str(resolved["display_name"])
        if resolved.get("poses") is not None:
            extras["test_poses"] = resolved["poses"]
        if resolved.get("rig_missing"):
            extras["rig_missing"] = True
        if int(resolved.get("models_in_file") or 1) > 1:
            extras["models_in_file"] = int(resolved["models_in_file"])
        with self._lock:
            link_root = self.link.root
            private_root = self.link.private_root
        reply = write_package(
            link_root,
            private_root,
            generation,
            [prepared],
            sidecars={prepared.asset_id: Path(resolved["sidecar"])},
            extras=extras,
        )
        with self._lock:
            pkg = self.link.load_package_json(generation)
            pkg_json_path = self.link.root / "packages" / f"{int(generation):04d}" / "package.json"
            packaged_sidecar = self.link.private_root / "packages" / f"{int(generation):04d}" / f"{prepared.asset_id}.glb.meta.json"
            self.pulled_assets[prepared.asset_id] = {
                "asset_id": prepared.asset_id,
                "stem": resolved["stem"],
                "display_name": str(resolved.get("display_name") or ""),
                "source_path": resolved["source_path"],
                "sidecar": str(packaged_sidecar if packaged_sidecar.is_file() else resolved["sidecar"]),
                "local_file": bool(local_file),
                "generation": generation,
                "package_path": str(pkg_json_path),
                "package": pkg,
            }
            self._save_pulled_index()
            self._merge_pulled_package(generation, pkg)
            if not self._preview_closed:
                self.link.publish_package({**reply, "kind": "pulled_mesh", "source_path": resolved["source_path"]}, pkg, mesh_revision=0)
            self.message = f"Sent {resolved['stem']} to Blender."
        return {"kind": "asset_sent", "asset_id": prepared.asset_id, "path": resolved["source_path"]}

    def _merge_pulled_package(self, generation: int, pkg: Mapping[str, Any]) -> None:
        incoming_ids = {str(a.get("asset_id")) for a in pkg.get("assets", ())}
        merged_assets = [a for a in self.package.get("assets", ()) if str(a.get("asset_id")) not in incoming_ids]
        merged_assets.extend(pkg.get("assets", ()))
        merged_parts = [p for p in self.package.get("parts", ()) if str(p.get("asset_id")) not in incoming_ids]
        merged_parts.extend(pkg.get("parts", ()))
        self.package = {**self.package, "generation": generation, "assets": merged_assets, "parts": merged_parts}

    def _answer_character_pull(
        self,
        seq: int,
        generation: int,
        path: str,
        *,
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        opts = dict(options or {})
        with self._lock:
            catalog = self.catalog
            private_root = self.link.private_root
            link_root = self.link.root
        try:
            resolved = catalog.resolve_character_for_bridge(path, work_dir=private_root, options=opts)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                return self._refuse_pull(generation, path or "character", str(exc))
        if isinstance(resolved, str) or not isinstance(resolved, Mapping):
            with self._lock:
                return self._refuse_pull(generation, path or "character", str(resolved or "Could not load that character."))
        prepared_list = list(resolved["prepared"])
        load_textures = bool(opts.get("load_textures", False))
        load_skeleton = bool(opts.get("load_skeleton", True))
        load_poses = bool(opts.get("load_poses", True)) and load_skeleton
        rig_display = rig_display_mode(opts.get("rig_display"))
        extras: dict[str, Any] = {
            "kind": "pulled_character",
            "append": True,
            "fuse_armature": True,
            "attach_selected_rig": bool(opts.get("attach_selected_rig", False)),
            "character_stem": resolved["character_stem"],
            "source": resolved["character_stem"],
            "source_path": resolved["source_path"],
            "asset_sources": dict(resolved.get("asset_sources") or {}),
            "request_seq": int(seq),
            "send_options": {
                "include_textures": load_textures,
                "include_rig": load_skeleton,
                "include_poses": load_poses,
                "rig_display": rig_display,
                "material_preview": bool(opts.get("material_preview", load_textures)) and load_textures,
            },
        }
        if resolved.get("display_name"):
            extras["display_name"] = str(resolved["display_name"])
        if resolved.get("poses") is not None:
            extras["test_poses"] = resolved["poses"]
        if resolved.get("rig_missing"):
            extras["rig_missing"] = True
        reply = write_package(
            link_root,
            private_root,
            generation,
            prepared_list,
            sidecars={k: Path(v) for k, v in dict(resolved["sidecars"]).items()},
            extras=extras,
        )
        with self._lock:
            pkg = self.link.load_package_json(generation)
            pkg_json_path = self.link.root / "packages" / f"{int(generation):04d}" / "package.json"
            asset_sources = dict(resolved.get("asset_sources") or {})
            asset_stems = dict(resolved.get("asset_stems") or {})
            sidecars = dict(resolved.get("sidecars") or {})
            for prep in prepared_list:
                aid = prep.asset_id
                packaged_sidecar = self.link.private_root / "packages" / f"{int(generation):04d}" / f"{aid}.glb.meta.json"
                self.pulled_assets[aid] = {
                    "asset_id": aid,
                    "stem": asset_stems.get(aid, prep.stem),
                    "display_name": str(getattr(prep, "display_name", "") or ""),
                    "character_stem": resolved["character_stem"],
                    "source_path": asset_sources.get(aid, resolved["source_path"]),
                    "sidecar": str(packaged_sidecar if packaged_sidecar.is_file() else (sidecars.get(aid) or "")),
                    "generation": generation,
                    "package_path": str(pkg_json_path),
                    "package": pkg,
                }
            self._save_pulled_index()
            self._merge_pulled_package(generation, pkg)
            if not self._preview_closed:
                self.link.publish_package(
                    {
                        **reply,
                        "kind": "pulled_character",
                        "source_path": resolved["source_path"],
                        "character_stem": resolved["character_stem"],
                    },
                    pkg,
                    mesh_revision=0,
                )
            self.message = f"Sent character {resolved['character_stem']} ({len(prepared_list)} pieces) to Blender."
        return {
            "kind": "character_sent",
            "character_stem": resolved["character_stem"],
            "assets": [p.asset_id for p in prepared_list],
            "path": resolved["source_path"],
        }

    def _answer_animation_pull(
        self,
        seq: int,
        generation: int,
        path: str,
        *,
        options: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            catalog = self.catalog
            private_root = self.link.private_root
        try:
            resolved = catalog.resolve_animation_for_bridge(path, work_dir=private_root)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                return self._refuse_pull(generation, path or "animation", str(exc))
        return self._publish_pulled_animation(seq, generation, path, resolved, local_file=False)

    def _publish_pulled_animation(
        self,
        seq: int,
        generation: int,
        path: str,
        resolved: Any,
        *,
        local_file: bool = False,
    ) -> dict[str, Any]:
        import shutil
        from cdmw.blender_addon.cdmw_blender_bridge.core import protocol
        from cdmw.blender_addon.cdmw_blender_bridge.core.mailbox import atomic_write_json
        from .package import PACKAGE_SCHEMA

        if isinstance(resolved, str) or not isinstance(resolved, Mapping):
            with self._lock:
                return self._refuse_pull(generation, path or "animation", str(resolved or "Could not load that animation."))
        asset_id = str(resolved["asset_id"])
        clip_name = str(resolved["clip_name"])
        with self._lock:
            link_root = self.link.root
        folder = link_root / "packages" / f"{generation:04d}"
        staging = folder.with_name(folder.name + ".staging")
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(resolved["glb_path"]), staging / "animation.glb")
        package: dict[str, Any] = {
            "schema": PACKAGE_SCHEMA,
            "kind": "pulled_animation",
            "generation": int(generation),
            "local_file": bool(local_file),
            "source": clip_name,
            "clip_name": clip_name,
            "source_path": str(resolved["source_path"]),
            "skeleton_path": str(resolved["skeleton_path"]),
            "frame_start": int(resolved.get("frame_start", 0)),
            "frame_end": int(resolved.get("frame_end", 1)),
            "request_seq": int(seq),
            "assets": [{"asset_id": asset_id, "stem": str(resolved["stem"]), "glb": "animation.glb"}],
            "parts": [],
        }
        atomic_write_json(staging / "package.json", package)
        if folder.exists():
            shutil.rmtree(folder)
        staging.replace(folder)
        files = [
            protocol.file_ref(link_root, folder / "package.json", role="package"),
            protocol.file_ref(link_root, folder / "animation.glb", role="asset", asset_id=asset_id),
        ]
        reply = {
            "generation": int(generation),
            "files": files,
            "assets": 1,
            "parts": 0,
            "kind": "pulled_animation",
            "source_path": str(resolved["source_path"]),
            "clip_name": clip_name,
        }
        with self._lock:
            self.pulled_animations[asset_id] = {
                "asset_id": asset_id,
                "clip_name": clip_name,
                "source_path": str(resolved["source_path"]),
                "skeleton_path": str(resolved["skeleton_path"]),
                "local_file": bool(local_file),
                "generation": generation,
            }
            if not self._preview_closed:
                self.link.publish_package(reply, package, mesh_revision=0)
            self.message = f"Sent animation {clip_name} to Blender."
        return {"kind": "animation_sent", "asset_id": asset_id, "path": resolved["source_path"]}

    def _answer_local_import(self, seq: int, body: Mapping[str, Any]) -> dict[str, Any]:
        path = str(body.get("path", "") or "").strip()
        options = dict(body.get("options") or {})
        with self._lock:
            self.generation += 1
            generation = self.generation
            catalog = self.catalog
            private_root = self.link.private_root
        if catalog is None:
            with self._lock:
                return self._refuse_pull(generation, path or "local", "Bridge catalog is unavailable.")
        try:
            resolved = catalog.resolve_local_file_for_bridge(path, work_dir=private_root, options=options)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                return self._refuse_pull(generation, path or "local", str(exc))
        if isinstance(resolved, str) or not isinstance(resolved, Mapping):
            with self._lock:
                return self._refuse_pull(generation, path or "local", str(resolved or "Could not import local file."))
        if resolved.get("kind") == "pulled_animation":
            return self._publish_pulled_animation(seq, generation, path, resolved, local_file=True)
        return self._publish_pulled_mesh(seq, generation, path, resolved, options=options, local_file=True)

    def _publish_preview_result(
        self,
        *,
        request_id: int,
        kind: str,
        path: str,
        result: Mapping[str, Any],
    ) -> None:
        import shutil
        from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

        png_raw = result.get("png_path")
        files = []
        if png_raw and Path(png_raw).is_file():
            previews_dir = self.link.root / "previews"
            previews_dir.mkdir(parents=True, exist_ok=True)
            key = str(result.get("key") or f"req_{int(request_id)}")
            dest = previews_dir / f"{key}.png"
            tmp = previews_dir / f"{key}.png.tmp"
            shutil.copyfile(Path(png_raw), tmp)
            tmp.replace(dest)
            # Prune older staged preview PNGs in the link folder.
            staged = sorted(previews_dir.glob("*.png"), key=lambda p: p.stat().st_mtime)
            for old in staged[:-32]:
                old.unlink(missing_ok=True)
            files.append(protocol.file_ref(self.link.root, dest, role="preview"))
        self.link.mailbox.send(
            "preview_ready",
            {
                "request_id": int(request_id),
                "ok": bool(result.get("ok", True)),
                "kind": str(kind),
                "path": str(path),
                "summary": str(result.get("summary") or ""),
                "backend": str(result.get("backend") or ""),
                "cached": bool(result.get("cached", False)),
                "error": str(result.get("error") or ""),
                "files": files,
            },
        )

    def _preview_worker_loop(self) -> None:
        from cdmw.models import RunCancelled

        while True:
            with self._lock:
                while not self._preview_closed and self._pending_preview is None:
                    self._preview_cv.wait()
                if self._preview_closed:
                    return
                job = dict(self._pending_preview or {})
                self._pending_preview = None
                stop_event = threading.Event()
                self._active_preview_stop = stop_event
                renderer = self.preview_renderer
            req_id = int(job["request_id"])
            kind = str(job["kind"])
            path = str(job["path"])
            try:
                if renderer is None:
                    raise RuntimeError("Preview renderer is unavailable.")
                result = renderer.render_preview(
                    kind,
                    path,
                    size=int(job["size"]),
                    yaw_degrees=job.get("yaw_degrees"),
                    pitch_degrees=job.get("pitch_degrees"),
                    stop_event=stop_event,
                )
            except RunCancelled:
                continue
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "error": str(exc), "summary": "", "backend": ""}
            with self._lock:
                if self._active_preview_stop is stop_event:
                    self._active_preview_stop = None
                if self._preview_closed or req_id != self._latest_preview_request_id:
                    continue
                for answer in (result, {"ok": False, "error": "The preview picture could not be saved."}):
                    try:
                        self._publish_preview_result(request_id=req_id, kind=kind, path=path, result=answer)
                        break
                    except (OSError, ValueError):
                        continue

    def _answer_preview_request(self, seq: int, body: Mapping[str, Any]) -> dict[str, Any]:
        request_id = int(body.get("request_id", int(seq)) or int(seq))
        kind = str(body.get("kind", "mesh") or "mesh")
        path = str(body.get("path", "") or "").strip()
        size = int(body.get("size", 512) or 512)
        yaw = body.get("yaw_degrees")
        pitch = body.get("pitch_degrees")
        if self.preview_renderer is None:
            self.link.mailbox.send(
                "preview_ready",
                {
                    "request_id": request_id,
                    "ok": False,
                    "kind": kind,
                    "path": path,
                    "error": "Live preview renderer is unavailable.",
                    "files": [],
                },
            )
            return {"kind": "preview_unavailable", "path": path}

        self._latest_preview_request_id = request_id
        if self._active_preview_stop is not None:
            self._active_preview_stop.set()

        lookup = getattr(self.preview_renderer, "lookup_cached", None)
        if callable(lookup):
            try:
                cached = lookup(kind, path, size=size, yaw_degrees=yaw, pitch_degrees=pitch)
            except Exception:  # noqa: BLE001
                cached = None
            if cached is not None:
                self._pending_preview = None
                self._publish_preview_result(request_id=request_id, kind=kind, path=path, result=cached)
                return {"kind": "preview_cached", "path": path, "request_id": request_id}

        self._pending_preview = {
            "request_id": request_id,
            "kind": kind,
            "path": path,
            "size": size,
            "yaw_degrees": yaw,
            "pitch_degrees": pitch,
        }
        if self._preview_thread is None or not self._preview_thread.is_alive():
            self._preview_thread = threading.Thread(
                target=self._preview_worker_loop,
                name="blender-bridge-preview",
                daemon=True,
            )
            self._preview_thread.start()
        self._preview_cv.notify_all()
        return {"kind": "preview_queued", "path": path, "request_id": request_id}

    def _answer_export_request(self, seq: int, body: Mapping[str, Any]) -> dict[str, Any]:
        from cdmw.blender_addon.cdmw_blender_bridge.core import protocol
        from .exporter import BlenderDirectExporter, mod_pieces

        mode = str(body.get("mode", "game_file") or "game_file")
        request_id = body.get("request_id", int(seq))
        with self._lock:
            exporter = self.exporter or BlenderDirectExporter()
            defer_live_preview = self.defer_live_preview
            live_preview_handler = self.live_preview_handler
            link_root = self.link.root
            catalog = self.catalog
            dmm_mods_root = self.dmm_mods_root
            game_root = self.game_root

        client_warnings = [str(w).strip() for w in (body.get("warnings") or ()) if str(w).strip()]

        def _merge_warnings(*groups: Sequence[str] | None) -> list[str]:
            merged: list[str] = []
            seen: set[str] = set()
            for group in groups:
                for item in group or ():
                    text = str(item or "").strip()
                    if text and text not in seen:
                        seen.add(text)
                        merged.append(text)
            return merged

        def _send_result(ok: bool, output_path: str, message: str, warnings: list[str] | None = None) -> dict[str, Any]:
            all_warnings = _merge_warnings(warnings, client_warnings)
            with self._lock:
                if not self._preview_closed:
                    self.link.mailbox.send("export_result", {
                        "request_id": request_id,
                        "ok": bool(ok),
                        "mode": mode,
                        "output_path": str(output_path or ""),
                        "message": str(message),
                        "warnings": all_warnings,
                    })
                self.message = str(message)
            return {
                "kind": "export_completed" if ok else "export_failed",
                "mode": mode,
                "output_path": str(output_path or ""),
                "text": str(message),
                "warnings": all_warnings,
            }

        if mode == "live_preview":
            if defer_live_preview:
                return {"kind": "live_preview_requested", "request_id": request_id, "body": dict(body)}
            if callable(live_preview_handler):
                try:
                    problem = str(live_preview_handler(dict(body)) or "")
                except Exception as exc:  # noqa: BLE001
                    return _send_result(False, "", str(exc))
                if problem:
                    return _send_result(False, "", problem)
                return _send_result(True, "", "Updated Live Edit preview in game.")
            return _send_result(False, "", "Live Edit preview requires CDMW running with Live Link connected.")

        files = body.get("files") or ()
        asset_ref = next((ref for ref in files if ref.get("role", "asset") != "texture"), None)
        if asset_ref is None:
            return _send_result(False, "", "No exported GLB file was attached.")
        try:
            glb_path = protocol.resolve_payload(link_root, asset_ref)
        except protocol.ProtocolError as exc:
            return _send_result(False, "", str(exc))

        route = str(body.get("route", "auto") or "auto")
        asset_id = str(body.get("asset_id") or asset_ref.get("asset_id") or "")
        source_path = str(body.get("source_path") or "")

        if route == "animation":
            with self._lock:
                anim_meta = dict(self.pulled_animations.get(asset_id) or {})
            source_path = source_path or str(anim_meta.get("source_path") or "")
            skel_path = str(body.get("skeleton_path") or anim_meta.get("skeleton_path") or "")
            if not source_path:
                return _send_result(False, "", "This animation has no original .paa source path to overwrite/build from.")
            entry = None
            raw_paa = b""
            if catalog is not None and not Path(source_path).is_file():
                norm = source_path.replace("\\", "/").strip("/").lower()
                entry = catalog.bodies.entry(norm)
                if entry is not None:
                    raw_paa = catalog.bodies.read(entry)
            elif Path(source_path).is_file():
                raw_paa = Path(source_path).read_bytes()
            if not raw_paa:
                return _send_result(False, "", f"Could not read original animation bytes for {source_path}.")
            from cdmw.modding.skeleton_parser import parse_pab
            from tools.paa_motion import parse_paa

            template_clip = parse_paa(raw_paa, name=str(body.get("clip_name") or Path(source_path).stem))
            skeleton = None
            if skel_path and Path(skel_path).is_file():
                skeleton = parse_pab(Path(skel_path).read_bytes(), skel_path)
            elif skel_path and catalog is not None:
                s_entry = catalog.bodies.entry(skel_path.replace("\\", "/").strip("/").lower())
                if s_entry is not None:
                    skeleton = catalog.bodies.parse_cached_skeleton(s_entry) if hasattr(catalog.bodies, "parse_cached_skeleton") else parse_pab(catalog.bodies.read(s_entry), str(s_entry.path))
            if skeleton is None and catalog is not None:
                skeleton = catalog._find_skeleton_for_animation(source_path.replace("\\", "/").strip("/").lower(),
                                                                template_clip)
            try:
                rebuilt_bytes, _used_route, warnings = exporter.export_animation_bytes(
                    glb_path=glb_path, skeleton=skeleton, template_clip=template_clip,
                )
            except Exception as exc:  # noqa: BLE001
                return _send_result(False, "", str(exc))
            rel_path = str(entry.path) if entry is not None else (Path(source_path).name or "animation.paa")
        else:
            with self._lock:
                pulled = dict(self.pulled_assets.get(asset_id) or {})
            source_path = str(pulled.get("source_path") or source_path or "")
            sidecar_str = str(pulled.get("sidecar") or "")
            sidecar_path = Path(sidecar_str) if sidecar_str and Path(sidecar_str).is_file() else None
            if not source_path:
                return _send_result(False, "", "Only pulled or local game assets can export directly as .pac/.pam/.paa or DMM mods.")
            entry = None
            orig_bytes = b""
            if Path(source_path).is_file():
                orig_bytes = Path(source_path).read_bytes()
            elif catalog is not None:
                norm = source_path.replace("\\", "/").strip("/").lower()
                entry = catalog.bodies.entry(norm)
                if entry is not None:
                    orig_bytes = catalog.bodies.read(entry)
            if not orig_bytes:
                return _send_result(False, "", f"Original source bytes for {source_path} are unavailable.")
            try:
                rebuilt_bytes, _used_route, warnings = exporter.export_mesh_bytes(
                    glb_path=glb_path,
                    sidecar_path=sidecar_path,
                    original_bytes=orig_bytes,
                    source_path=source_path,
                    route=route,
                )
            except Exception as exc:  # noqa: BLE001
                return _send_result(False, "", str(exc))
            rel_path = str(entry.path) if entry is not None else (Path(source_path).name or "mesh.pac")

        try:
            if mode == "game_file":
                out_raw = str(body.get("output_path") or "").strip()
                if not out_raw:
                    return _send_result(False, "", "Choose an output file path first.")
                written = exporter.write_game_file(Path(out_raw), rebuilt_bytes)
                return _send_result(True, str(written), f"Exported {written.name}.", warnings)
            if mode == "dmm_mod":
                out_root = str(body.get("output_path") or dmm_mods_root or "").strip()
                if not out_root:
                    return _send_result(False, "", "Choose your DMM Mods folder first.")
                title = str(body.get("mod_title") or Path(source_path).stem or "Blender_Mod")
                dmm_entries = [(entry, rel_path, rebuilt_bytes)]
                if route != "animation" and entry is not None and catalog is not None and orig_bytes:
                    inspector = getattr(exporter, "inspect_dmm_material_transplants", None)
                    if callable(inspector):
                        try:
                            transplants, ambiguous = inspector(
                                glb_path=glb_path,
                                sidecar_path=sidecar_path,
                                original_bytes=orig_bytes,
                                source_path=source_path,
                            )
                        except Exception:  # noqa: BLE001
                            transplants, ambiguous = {}, False
                        if transplants and not ambiguous:
                            from cdmw.core.pac_xml_material_transplant import transplant_pac_xml_materials
                            from cdmw.domain.pac_xml_editor import decode_pac_xml_payload, encode_pac_xml_text
                            from cdmw.services.mesh_export_materials import _ArchiveLookup, find_model_sidecar_entry

                            lookup = _ArchiveLookup(bodies=catalog.bodies)
                            target_xml_entry, _target_xml_path = find_model_sidecar_entry(source_path, lookup)
                            if target_xml_entry is not None:
                                resolved_transplants: dict[str, tuple[str, str]] = {}
                                donor_cache: dict[str, str] = {}
                                missing_donor = False
                                for tgt_wrap, (donor_ref, donor_wrap) in transplants.items():
                                    dk = donor_ref.casefold()
                                    if dk not in donor_cache:
                                        d_entry = catalog.bodies.entry(donor_ref.replace("\\", "/").strip("/").lower())
                                        if d_entry is None and not donor_ref.lower().endswith((".pac_xml", ".pami")):
                                            d_entry, _ = find_model_sidecar_entry(donor_ref, lookup)
                                        if d_entry is not None:
                                            d_bytes = catalog.bodies.read(d_entry)
                                            if d_bytes:
                                                donor_cache[dk], _ = decode_pac_xml_payload(d_bytes)
                                    d_xml = donor_cache.get(dk, "")
                                    if not d_xml:
                                        missing_donor = True
                                        break
                                    resolved_transplants[tgt_wrap] = (d_xml, donor_wrap)
                                if resolved_transplants and not missing_donor:
                                    try:
                                        t_bytes = catalog.bodies.read(target_xml_entry)
                                        t_xml, t_fmt = decode_pac_xml_payload(t_bytes)
                                        updated_xml = transplant_pac_xml_materials(
                                            t_xml, resolved_transplants, allow_append=False
                                        )
                                        encoded_xml = encode_pac_xml_text(updated_xml, t_fmt)
                                        dmm_entries.append((target_xml_entry, str(target_xml_entry.path), encoded_xml))
                                        warnings = [
                                            w for w in warnings
                                            if "does not transplant donor .pac_xml" not in w
                                            and "retain target shaders during direct export" not in w
                                        ]
                                        client_warnings = [
                                            w for w in client_warnings
                                            if "does not transplant donor .pac_xml" not in w
                                            and "cannot transplant donor shaders" not in w
                                        ]
                                        warnings.append(
                                            "Transplanted donor .pac_xml shader(s) into the DMM mod (untested in game)."
                                        )
                                    except Exception as exc:  # noqa: BLE001
                                        warnings.append(f"Skipped donor .pac_xml transplant: {exc}")
                mod_dir, dmm_warns = exporter.build_dmm_mod(
                    entries_payloads=dmm_entries,
                    output_root=Path(out_root),
                    mod_title=title,
                    game_root=Path(game_root) if game_root else None,
                    entry_for=catalog.bodies.entry if catalog is not None else None,
                )
                count = len(mod_pieces(mod_dir))
                message = f"Built DMM mod in {mod_dir.name}."
                if count > 1:
                    message = f"Built DMM mod in {mod_dir.name}. It holds {count} pieces."
                return _send_result(True, str(mod_dir), message, [*warnings, *dmm_warns])
        except Exception as exc:  # noqa: BLE001
            return _send_result(False, "", str(exc))
        return _send_result(False, "", f"Unknown export mode: {mode!r}.")

    def _answer_rig_pull(self, seq: int, body: Mapping[str, Any]) -> dict[str, Any]:
        target = str(body.get("target", ""))
        with self._lock:
            self.generation += 1
            generation = self.generation
            if target not in self.targets():
                return self._refuse_pull(generation, target, f"CDMW does not offer {target!r}.")
            resolve_body = self.resolve_body
            link_root = self.link.root
            private_root = self.link.private_root
        resolved = resolve_body(target) if resolve_body is not None else "CDMW has no reference bodies loaded."
        if isinstance(resolved, str) or resolved is None:
            with self._lock:
                return self._refuse_pull(generation, target, resolved or "That body is not available.")
        mesh, skeleton = resolved
        from cdmw.modding.mesh_glb_interchange import export_glb

        folder = private_root / "rigs" / f"{generation:04d}"
        # The reference is exported without Part extras, so nothing in it can be sent back as a Part.
        glb = Path(export_glb(mesh, str(folder), "reference", skeleton=skeleton)[0])
        bones = [str(b.name) for b in getattr(skeleton, "bones", ()) or ()]
        reply = write_package(link_root, private_root, generation, [], sidecars={},
                              extras={"kind": "rig", "target": target, "rig_bones": bones, "request_seq": int(seq)},
                              reference_glb=glb)
        with self._lock:
            rig_package = self.link.load_package_json(generation)
            if not self._preview_closed:
                self.link.publish_package({**reply, "kind": "rig", "target": target}, rig_package, mesh_revision=0)
            self.message = f"Sent the {target} rig and reference body to Blender."
        return {"kind": "rig_sent", "target": target, "bones": len(bones)}

    def complete_live_preview(self, request_id: int, problem: str = "") -> None:
        with self._lock:
            msg = str(problem or "Updated Live Edit preview in game.")
            self.link.mailbox.send("export_result", {
                "request_id": int(request_id),
                "ok": not bool(problem),
                "mode": "live_preview",
                "output_path": "",
                "message": msg,
                "warnings": [],
            })
            self.message = msg

    def _refuse_pull(self, generation: int, target: str, reason: str) -> dict[str, Any]:
        self.link.mailbox.send("package_ready", {"generation": generation, "files": [], "kind": "rig",
                                                 "target": target, "error": reason})
        self.message = f"Could not send {target}: {reason}"
        return {"kind": "rig_refused", "target": target, "text": reason}

    def _pull_behind(self, asset_id: str, generation: int) -> dict[str, Any]:
        """The pull a return was made from.

        Adding a piece again sends it again, but Blender keeps the one it has when it was edited
        or the import failed. Its edits then belong to the earlier package.
        """

        latest = self.pulled_assets[asset_id]
        if generation <= 0 or generation == int(latest.get("generation", 0) or 0):
            return latest
        try:
            package = self.link.load_package_json(generation)
        except (OSError, ValueError):
            return latest
        if not any(str(asset.get("asset_id")) == asset_id for asset in package.get("assets", ())):
            return latest
        return {**latest, "generation": generation, "package": package, "sidecar": ""}

    def _take_return(self, message: Mapping[str, Any]) -> dict[str, Any]:
        import shutil
        from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

        route = str(message["body"].get("route", "") or "")
        seq = int(message["seq"])
        if route == "new_item":
            try:
                staged = stage_return(self.link.root, self.link.private_root, message, self.package)
            except ReturnRefused as exc:
                self.link.send_result("refused", seq=seq, reasons=[f"{exc.code}: {exc}"])
                return {"kind": "refused", "text": str(exc)}
            self.new_item = staged
            self.message = "Blender sent a model for Create New Item."
            return {"kind": "new_item_ready", "seq": staged.seq, "path": str(staged.assets[0].glb),
                    "checks": dict(staged.blender_summary)}

        if route in {"edit", "replacement"}:
            body = message.get("body") or {}
            files = body.get("files") or ()
            asset_ids = [str(ref.get("asset_id", "")) for ref in files if ref.get("role", "asset") != "texture"]
            if any(aid not in self.pulled_assets for aid in asset_ids):
                self._load_pulled_index()
            made_from = int(body.get("generation", 0) or 0)
            matched = [self._pull_behind(aid, made_from) for aid in asset_ids if aid in self.pulled_assets]
            if not matched:
                src_hint = str(body.get("source_path") or "").strip()
                norm_hint = src_hint.replace("\\", "/").strip("/").lower()
                has_local = bool(src_hint and Path(src_hint).is_file())
                has_archive = bool(
                    norm_hint
                    and self.catalog is not None
                    and getattr(self.catalog, "bodies", None) is not None
                    and self.catalog.bodies.entry(norm_hint) is not None
                )
                if has_local or has_archive:
                    distinct_aids = list(dict.fromkeys(asset_ids)) or ["asset"]
                    fallback_aid = next((aid for aid in distinct_aids if aid), distinct_aids[0])
                    fallback_gen = int(body.get("generation", 0) or 0)
                    fallback_stem = Path(src_hint).stem or fallback_aid or "mesh"
                    validation_pkg = {
                        "generation": fallback_gen,
                        "source_path": src_hint,
                        "assets": [{"asset_id": aid, "stem": fallback_stem} for aid in distinct_aids],
                        "parts": [],
                    }
                    stage_msg = {
                        **message,
                        "body": {**body, "route": "replacement", "generation": fallback_gen},
                    }
                    try:
                        staged = stage_return(self.link.root, self.link.private_root, stage_msg, validation_pkg)
                    except ReturnRefused as exc:
                        outcome = "superseded" if exc.code == "SUPERSEDED" else "refused"
                        self.link.send_result(outcome, seq=seq, reasons=[f"{exc.code}: {exc}"])
                        return {"kind": "refused", "text": str(exc)}
                    record = {
                        "seq": staged.seq,
                        "route": "replacement",
                        "asset_id": fallback_aid,
                        "source_path": src_hint,
                        "staged": staged,
                        "package": validation_pkg,
                    }
                    self.pending_mesh_returns[staged.seq] = record
                    self.message = f"Blender sent edits for {fallback_stem}."
                    return {"kind": "hub_mesh_return_ready", **record}
                reason = (
                    f"CDMW no longer has the original of {PurePosixPath(src_hint.replace(chr(92), '/')).name}. "
                    "Add it to Blender again, then send your edit."
                    if src_hint
                    else "CDMW did not send this mesh to Blender. Add the piece from the CDMW panel first."
                )
                self.link.send_result("refused", seq=seq, reasons=[reason])
                return {"kind": "refused", "text": "No pulled mesh matched this return."}
            pulled = matched[0]
            if len(matched) == 1:
                validation_pkg = pulled["package"]
            else:
                # Merge validation metadata when a character return carries multiple pulled pieces.
                base_pkg = dict(pulled["package"])
                seen_aid: set[str] = set()
                merged_assets = []
                merged_parts = []
                for item in matched:
                    pkg = item["package"]
                    for a in pkg.get("assets", ()):
                        aid = str(a.get("asset_id"))
                        if aid not in seen_aid and aid in asset_ids:
                            seen_aid.add(aid)
                            merged_assets.append(a)
                    for p in pkg.get("parts", ()):
                        if str(p.get("asset_id")) in asset_ids:
                            merged_parts.append(p)
                base_pkg["assets"] = merged_assets
                base_pkg["parts"] = merged_parts
                validation_pkg = base_pkg
            pkg_gen = int(validation_pkg.get("generation", -1) or -1)
            if pkg_gen >= 0:
                priv_parent = self._pulled_index_path().parent.resolve()
                for item in matched:
                    aid = str(item.get("asset_id") or "")
                    expected_sidecar = self.link.private_root / "packages" / f"{pkg_gen:04d}" / f"{aid}.glb.meta.json"
                    raw_sidecar = str(item.get("sidecar") or "").strip()
                    if not expected_sidecar.is_file() and raw_sidecar:
                        src_sidecar = Path(raw_sidecar)
                        if src_sidecar.is_file() and src_sidecar.resolve().is_relative_to(priv_parent):
                            expected_sidecar.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(src_sidecar, expected_sidecar)
            try:
                staged = stage_return(self.link.root, self.link.private_root, message, validation_pkg)
            except ReturnRefused as exc:
                outcome = "superseded" if exc.code == "SUPERSEDED" else "refused"
                self.link.send_result(outcome, seq=seq, reasons=[f"{exc.code}: {exc}"])
                return {"kind": "refused", "text": str(exc)}
            record = {
                "seq": staged.seq,
                "route": route,
                "asset_id": pulled["asset_id"],
                "source_path": pulled["source_path"],
                "staged": staged,
                "package": validation_pkg,
            }
            self.pending_mesh_returns[staged.seq] = record
            self.message = f"Blender sent edits for {pulled['stem']}."
            return {"kind": "hub_mesh_return_ready", **record}

        if route == "animation":
            body = message.get("body") or {}
            files = body.get("files") or ()
            asset_ref = next((ref for ref in files if ref.get("role") == "asset"), None) or (files[0] if files else None)
            if asset_ref is None:
                self.link.send_result("refused", seq=seq, reasons=["Blender sent no animation. Send it again."])
                return {"kind": "refused", "text": "Blender sent no animation. Send it again."}
            try:
                resolved_glb = protocol.resolve_payload(self.link.root, asset_ref)
            except protocol.ProtocolError as exc:
                self.link.send_result("refused", seq=seq, reasons=[str(exc)])
                return {"kind": "refused", "text": str(exc)}
            dest_dir = self.link.private_root / "returns"
            dest = dest_dir / f"{seq:06d}_anim.glb"
            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(resolved_glb, dest)
            except OSError as exc:
                text = f"The animation from Blender could not be read. Send it again. {exc}"
                self.link.send_result("refused", seq=seq, reasons=[text])
                return {"kind": "refused", "text": text}
            aid = str(body.get("asset_id") or asset_ref.get("asset_id") or "")
            anim_meta = self.pulled_animations.get(aid) or (
                next(reversed(self.pulled_animations.values())) if self.pulled_animations else {}
            )
            clip_name = str(body.get("clip_name") or anim_meta.get("clip_name") or "animation")
            source_path = str(body.get("source_path") or anim_meta.get("source_path") or "")
            skeleton_path = str(body.get("skeleton_path") or anim_meta.get("skeleton_path") or "")
            record = {
                "seq": seq,
                "glb_path": str(dest),
                "clip_name": clip_name,
                "source_path": source_path,
                "skeleton_path": skeleton_path,
            }
            self.pending_animation_returns[seq] = record
            self.message = f"Blender sent animation '{clip_name}' for Clip Editor."
            return {"kind": "hub_animation_return_ready", **record}

        self.link.send_result("refused", seq=seq,
                              reasons=["The CDMW hub supports Create New Item, pulled mesh edits, and animations."])
        return {"kind": "refused", "text": f"Unsupported hub return route: {route!r}."}

    def complete_new_item(self, *, accepted: bool, reason: str = "") -> None:
        with self._lock:
            staged, self.new_item = self.new_item, None
            if staged is None:
                return
            self.link.send_result("applied" if accepted else "refused", seq=staged.seq,
                                  reasons=[reason or ("Opened in Create New Item with Keep Imported Weights."
                                                      if accepted else "Create New Item could not take it.")])

    def complete_mesh_return(self, seq: int, *, outcome: str = "applied", reasons: list[str] | None = None) -> None:
        with self._lock:
            self.pending_mesh_returns.pop(int(seq), None)
            self.link.send_result(outcome, seq=int(seq), reasons=reasons or [])

    def complete_animation_return(self, seq: int, *, outcome: str = "applied", reasons: list[str] | None = None) -> None:
        with self._lock:
            self.pending_animation_returns.pop(int(seq), None)
            self.link.send_result(outcome, seq=int(seq), reasons=reasons or [])

    def state(self, **_kw) -> dict[str, Any]:
        from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

        with self._lock:
            status = self._catalog_status()
            return {
                "link": self.link.status.state,
                "link_id": self.link.link_id,
                "addon_version": protocol.ADDON_VERSION,
                "remote_addon_version": str(getattr(self.link, "remote_addon_version", "") or ""),
                "message": self.message,
                "new_item_waiting": self.new_item is not None,
                "archives_loaded": bool(status.get("archives_loaded", False)),
                "targets": self.targets(),
                "pulled_asset_count": len(self.pulled_assets),
                "pulled_animation_count": len(self.pulled_animations),
                "pending_mesh_returns": len(self.pending_mesh_returns),
                "pending_animation_returns": len(self.pending_animation_returns),
            }

    def close(self) -> None:
        thread = None
        with self._lock:
            self._preview_closed = True
            self._pending_preview = None
            if self._active_preview_stop is not None:
                self._active_preview_stop.set()
            self._preview_cv.notify_all()
            thread = self._preview_thread
            self.link.close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)


__all__ = ["BODY_TARGETS", "BlenderBridgeHub", "HUB_STEM", "OPEN_ASSET"]
