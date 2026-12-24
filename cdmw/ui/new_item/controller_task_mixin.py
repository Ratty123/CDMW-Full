"""Snapshot, plan, output, worker, and shutdown orchestration for New Item Studio."""
from __future__ import annotations

import copy
import sys
import threading
import weakref
from dataclasses import replace
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from PySide6.QtCore import QObject, QThread, Qt, QTimer, Signal

from cdmw.services.settings_service import app_settings
from cdmw.services.archive_workflow_service import archive_name_search_text_match, parse_archive_search_query
from cdmw.domain.cancellation import RunCancelled, raise_if_cancelled
from cdmw.domain.new_item.rules import ValidationIssue, has_errors
from cdmw.domain.new_item.spec import IconSource, ModelSource, NewItemSpec
from cdmw.models import ArchiveEntry, ModPackageInfo
from cdmw.ui.new_item.blender_setting import blender_for_fbx
from cdmw.ui.new_item.model_import import (
    ModelImportSource,
    ModelPlacement,
    bake_mesh,
    build_placed_import,
    fbx_needing_blender,
    fbx_needs_blender_message,
    fitted_placement,
    load_model_import_source,
    mesh_bounds,
    mesh_centroid,
    prepare_model_import_mesh_edit,
)
from cdmw.services.effect_catalogue import EffectCatalogue
from cdmw.services.new_item_baseline import baseline_facts, baseline_lines
from cdmw.services.new_item_materials import glow_preview_mesh
from cdmw.services.new_item_planning import NewItemPlan, NewItemPlanError
from cdmw.services.new_item_service import NewItemInstallRefused, NewItemService
from cdmw.services.new_item_snapshot import NewItemSnapshot, NewItemSnapshotError
from cdmw.ui.new_item.effect_workspace_controller import NewItemEffectWorkspaceControllerMixin
from cdmw.ui.new_item.state import MANAGERS, NewItemDraft, StatGrid, glow_choice, spec_from_draft, stat_grid_for, status_label, with_template
from cdmw.workers.effect_catalogue_worker import EffectCatalogueIndexLane
from cdmw.workers.new_item_cleanup_worker import ModelSourceCleanupLane
from cdmw.workers.new_item_workers import export_task, plan_task, snapshot_task
from cdmw.workers.utility_workers import UtilityTaskOutcome, UtilityWorker


_PLAN_TASK = plan_task


def plan_task(*args, **kwargs):
    module = sys.modules.get("cdmw.ui.new_item.controller")
    target = getattr(module, "plan_task", _PLAN_TASK) if module is not None else _PLAN_TASK
    return target(*args, **kwargs)


class NewItemTaskControllerMixin:
    # ------------------------------------------------------------------ tasks

    def start_authoring_index(self, kind: str) -> bool:
        from cdmw.workers.new_item_authoring_index import authoring_index_task
        snapshot = self.snapshot
        if snapshot is None:
            return False
        def done(result):
            if self.snapshot is snapshot:
                self.authoring_index_ready.emit(kind, result)
        def failed(message):
            if self.snapshot is snapshot:
                self.authoring_index_failed.emit(kind, message)
        return self._run("authoring-index", authoring_index_task(kind, snapshot), done, failed)

    def start_snapshot(
        self,
        entries: Iterable[ArchiveEntry],
        *,
        package_root: Optional[Path] = None,
        entries_by_normalized_path: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
        entries_by_basename: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
        entries_by_extension: Optional[Mapping[str, Sequence[ArchiveEntry]]] = None,
        native_preview_core_cache_root: Optional[Path] = None,
        preview_render_settings: object = None,
        resident_source=None,
        preload_gate=None,
        ignored_folders: Iterable[str] = (),
        use_default_ignored_folders: bool = True,
    ) -> bool:
        """Read the tables from `entries`, or, with none, list the archives under
        `package_root` first (the shell's catalogue backend leaves the legacy list empty)."""

        def failed(message: str) -> None:
            self._snapshot_error = message
            self.snapshot_failed.emit(message)

        frozen = tuple(entries)
        if not frozen and package_root is None:
            failed("The archive list is empty; scan the archives first.")
            return False
        task = snapshot_task(
            frozen,
            service=self.service,
            read_entry=self._read_entry,
            package_root=package_root,
            entries_by_normalized_path=entries_by_normalized_path,
            entries_by_basename=entries_by_basename,
            entries_by_extension=entries_by_extension,
            native_preview_core_cache_root=native_preview_core_cache_root,
            preview_render_settings=preview_render_settings,
            resident_source=resident_source,
            preload_gate=preload_gate,
            ignored_folders=ignored_folders,
            use_default_ignored_folders=use_default_ignored_folders,
        )

        def done(result: object) -> None:
            if isinstance(result, NewItemSnapshot):
                self._template_selection_lane.cancel()
                dependencies = getattr(self, "_template_preview_dependencies", None)
                if dependencies is not None:
                    dependencies.cancel()
                self._template_request = None
                self._template_parts = {}
                self._template_shader_options = {}
                self._template_no_glow = {}
                self._template_no_colour = {}
                self._template_shader_authored = {}
                self._template_translucency = {}
                self._template_textures = {}
                self.snapshot = result
                self.clear_installed_reference()
                self._snapshot_error = ""
                self.invalidate_plan()
                # a different install can have different bodies and rigs
                self._character_references.clear()
                self._held_character = ()
                self._material_parts = ()
                self._effect_target_compatibility_cache.clear()
                self._effect_compatibility_pending.clear()
                self._effect_compatibility_lane.cancel()
                self.snapshot_ready.emit()
            else:
                failed("The snapshot finished with an unexpected result.")

        if not self.busy and not self._shutdown_requested:
            self._snapshot_error = ""
        started = self._run("snapshot", task, done, failed)
        if (started and preload_gate is not None and not preload_gate.promoted
                and self._thread is not None and self._thread.isRunning()):
            self._thread.setPriority(QThread.LowPriority)
        return started

    def promote_snapshot(self) -> None:
        """Give an automatic read normal priority once Create New Item is waiting on it."""

        thread = self._thread
        if self._lane == "snapshot" and thread is not None and thread.isRunning():
            thread.setPriority(QThread.NormalPriority)

    # ------------------------------------------------------------------ issued identities

    _ISSUED_SETTING = "ui/new_item_issued_identities"
    _identity_peers = weakref.WeakSet()

    def _live_identity_peers(self):
        from shiboken6 import isValid
        return tuple(peer for peer in self._identity_peers
                     if isValid(peer) and not peer._shutdown_requested)

    def _settings(self):

        return app_settings()

    def persist_issued_identities(self) -> None:
        """Keep the identities this studio hands out in the user's settings, and take up
        the ones it kept before. The app calls this; tests leave it off."""

        self._persist_identities = True
        self._load_issued_identities()
        for peer in self._live_identity_peers():
            self.issued_keys.update(peer.issued_keys)
            self.issued_stems.update(peer.issued_stems)
        for peer in self._live_identity_peers():
            peer.issued_keys.update(self.issued_keys)
            peer.issued_stems.update(self.issued_stems)
        self._identity_peers.add(self)

    def _load_issued_identities(self) -> None:
        import json

        try:
            raw = str(self._settings().value(self._ISSUED_SETTING, "") or "")
            for item in (json.loads(raw) if raw else []):
                key = int(item.get("key", 0) or 0)
                stem = str(item.get("stem", "") or "")
                if key:
                    self.issued_keys.add(key)
                if stem:
                    self.issued_stems.add(stem)
        except Exception:  # noqa: BLE001 - unreadable settings cost nothing here
            pass

    def remember_issued_identity(self, item_key: int, stem: str = "") -> None:
        """Record an identity a plan handed out, so the next item takes another one."""

        import json

        key = int(item_key or 0)
        if key:
            self.issued_keys.add(key)
        if stem:
            self.issued_stems.add(str(stem))
        if not self._persist_identities:
            return
        self._load_issued_identities()
        for peer in self._live_identity_peers():
            peer.issued_keys.update(self.issued_keys)
            peer.issued_stems.update(self.issued_stems)
        try:
            # Exported mods can outlive this session and be absent from the archive
            # snapshot. Forgetting an older reservation would allow it to collide.
            payload = [{"key": value, "stem": ""} for value in sorted(self.issued_keys)]
            payload += [{"key": 0, "stem": value} for value in sorted(self.issued_stems)]
            self._settings().setValue(self._ISSUED_SETTING, json.dumps(payload))
        except Exception:  # noqa: BLE001 - remembering is best effort; this session's set still holds
            pass

    def _built_as(self, title: str) -> tuple:
        return (self.draft.template_key, self.draft.internal_name.strip(), title, str(self.mod_base_folder or ""))

    def kept_identity(self) -> tuple:
        """(item key, stem, perk keys) this item had when it was last built for the same mod."""

        given = self.draft.issued_identity
        if self.independent_mode or len(given) != 4 or tuple(given[0]) != self._built_as(self.export_title):
            return None, "", ()
        return given[1:]

    def item_key_reused(self) -> bool:
        """Whether the number typed in was already given to something else built here."""

        key = self.draft.item_key
        return bool(key) and not self.independent_mode and key in self.issued_keys and key != self.kept_identity()[0]

    def set_mod_base(self, folder: Optional[Path]) -> str:
        """Plan the next item on the tables in `folder` rather than on the archives.

        Folder contents are inspected later by the planning worker; this UI-thread call
        only records the selected directory.
        """

        chosen = Path(folder) if folder and Path(folder).is_dir() else None
        if chosen != self.mod_base_folder:
            self.invalidate_plan()
        self.mod_base_folder = chosen
        return f"{chosen.name} already holds a mod and is selected as the base." if chosen is not None else ""

    def start_plan(self) -> bool:
        if self._persist_identities and any(
            peer is not self and peer.busy and peer._lane in {"plan", "paintings"}
            for peer in self._live_identity_peers()
        ):
            self.status_message.emit("Another Create New Item workspace is building a plan. Wait for it to finish before allocating another item.", True)
            return False
        self.invalidate_plan()
        revision = self._draft_revision
        if self.snapshot is None:
            self.plan_failed.emit("Read the archives first.", ())
            return False
        if self.ship_template_key() is not None:
            # The item steps would copy a DLC ship part without its model (it is behind its
            # gimmicks); packages made earlier keep their own route.
            from cdmw.services.new_item_ship_parts import SHIP_ROUTE_REFUSAL

            self.plan_failed.emit(SHIP_ROUTE_REFUSAL, ())
            return False
        try:
            spec = self.current_spec()
        except ValueError as exc:
            self.plan_failed.emit(str(exc), ())
            return False
        # Cheap validation stays immediate. Reading an existing mod and resolving an
        # icon folder happen in the planning worker.
        issues = self.validate()
        if has_errors(issues):
            self.plan_failed.emit("; ".join(issue.message for issue in issues if issue.is_error), issues)
            return False
        icon_source: Optional[Path] = None
        icon_data = None
        if spec.icon is IconSource.GENERATED:
            text = str(self.draft.icon_source_path or "").strip()
            if self.continued_icon_data is not None and (not text or not Path(text).exists()):
                # A continued package keeps its finished icon until another image is chosen.
                icon_data = self.continued_icon_data
            elif not text:
                self.plan_failed.emit("Choose an image (or a folder of images) to generate the icon from, or keep the template's icon.", ())
                return False
            else:
                icon_source = Path(text)
                if not icon_source.exists():
                    self.plan_failed.emit(f"The icon source {icon_source} does not exist.", ())
                    return False
        variant_models, variant_scenes, source_owners = self.variant_plan_inputs()
        variant_arguments = {} if self.draft.variants is None else {"variant_models":variant_models,"variant_scenes":variant_scenes}
        kept_key, kept_stem, kept_perks = self.kept_identity()
        built_as = self._built_as(self.export_title)
        task = plan_task(
            spec, self.snapshot, service=self.service, model=self.model_result, scene=self.model_scene,
            icon_source_path=icon_source,
            reserved_keys=tuple(self.issued_keys - {kept_key, spec.item_key, *kept_perks}),
            reserved_stems=tuple(self.issued_stems - {kept_stem}),
            **({"kept_identity": (kept_key, kept_stem)} if kept_key else {}),
            **({"icon_data": icon_data} if icon_data is not None else {}),
            mod_base_folder=self.mod_base_folder,
            read_entry=self._read_entry, **variant_arguments,
            **({"independent": True} if self.independent_mode else {}),
        )

        def run(log, progress, stop_event):
            from cdmw.services.dmm_character_models import retain_installed_sources, validate_installed_sources
            validate_installed_sources(source_owners, stop_event)
            result = task(log, stop_event, on_progress=progress)
            return retain_installed_sources(result, source_owners, stop_event)

        def done(result: object) -> None:
            if revision != self._draft_revision:
                return
            if isinstance(result, NewItemPlan):
                if result.refreshed_snapshot is not None:
                    self.snapshot = result.refreshed_snapshot
                    self._character_references.clear()
                    self._held_character = ()
                    self._material_parts = ()
                    self._effect_target_compatibility_cache.clear()
                    self._effect_compatibility_pending.clear()
                    self._effect_compatibility_lane.cancel()
                self.plan = result
                self._plan_revision = revision
                if not self.independent_mode:
                    perks = tuple(int(perk["item_key"]) for perk in result.manifest.get("owned_price_perks", ()))
                    stem = str(result.spec.stem or "")
                    self.draft.issued_identity = (built_as, int(result.spec.item_key), stem, perks)
                    self.remember_issued_identity(result.spec.item_key, stem)
                    for perk in perks:
                        self.remember_issued_identity(perk)
                self.plan_ready.emit(result)
            else:
                self.plan_failed.emit("The plan finished with an unexpected result.", ())

        def failed(message: str) -> None:
            if revision == self._draft_revision:
                shown = message
                prefix = "The mod folder could not be read as a base: "
                if message.startswith(prefix):
                    shown = f"The mod folder could not be read as a base: {message.removeprefix(prefix)}"
                elif icon_source is not None and icon_source.is_dir() and message.startswith("No image in "):
                    shown = f"No image in {icon_source} matched the new item closely enough; pick a file instead."
                self.plan_failed.emit(shown, ())

        return self._run("plan", run, done, failed, task_accepts_progress=True, source_owners=source_owners)

    def _written_as(self, title: str) -> Callable[[object], None]:
        """Report a finished write, and tie the item's key to the mod it was written to."""

        given = self.draft.issued_identity
        built_as = self._built_as(title)

        def done(result: object) -> None:
            if given and self.draft.issued_identity is given:
                self.draft.issued_identity = (built_as, *given[1:])
            self.export_finished.emit(result)

        return done

    @property
    def export_title(self) -> str:
        return (self.draft.mod_name.strip() or self.draft.display_names.get("eng", "").strip()
                or f"New item {self.draft.internal_name}")

    def start_export(self, package_root: Path, manager: str, *, create_zip: bool = False,
                     replace_existing: bool = True, loose_files: bool = False,
                     approved_zip_revision: str | None = None, approved_revision: str | None = None) -> bool:
        if manager not in MANAGERS:
            self.status_message.emit("New item mod folders are written for DMM.", True)
            return False
        if not self.has_current_plan:
            self.status_message.emit("Build the plan first.", True)
            return False
        spec = self.plan.spec
        package_info = ModPackageInfo(
            title=self.export_title,
            description=f"Adds {spec.internal_name} (item {spec.item_key}) cloned from item {spec.template_key}.",
        )
        task = export_task(self.plan, Path(package_root), service=self.service, manager=manager,
                           package_info=package_info, create_zip=create_zip, replace_existing=replace_existing,
                           loose_files=loose_files, approved_zip_revision=approved_zip_revision,
                           approved_revision=approved_revision)
        return self._run("export", task, self._written_as(package_info.title),
                         lambda message: self.status_message.emit(message, True), publishes_result=True)

    def start_send_to_dmm(self, mods_folder, *, loose_files: bool = False, approved_revision: str | None = None) -> bool:
        """Write the planned item as a DMM mod straight into DMM's mods folder."""
        if not self.has_current_plan:
            self.status_message.emit("Build the plan first.", True)
            return False
        plan, title, service = self.plan, self.export_title, self.service
        # A current plan was built on this folder: changing it invalidates the plan.
        mod_base = self.mod_base_folder
        spec = plan.spec
        package_info = ModPackageInfo(
            title=title,
            description=f"Adds {spec.internal_name} (item {spec.item_key}) cloned from item {spec.template_key}.",
        )
        def task(_log, stop):
            from cdmw.services.dmm_send import send_plan
            return send_plan(plan, Path(mods_folder), title, service=service, package_info=package_info,
                             mod_base=mod_base, loose_files=loose_files, approved_revision=approved_revision, stop_event=stop)
        return self._run("export", task, self._written_as(title),
                         lambda message: self.status_message.emit(message, True), publishes_result=True)

    def start_independent_export(self, path, *, update=False) -> bool:
        if self.refuse_ship_package():
            return False
        if not self.independent_mode or not self.has_current_plan:
            self.status_message.emit("Choose Item package · .cdmw and build the plan first.", True)
            return False
        plan, identity = self.plan, self.draft.independent_identity
        continued_path = self.continued_package_path
        continued_revision = self.continued_package_revision
        updating_continued = (update and continued_path is not None
                              and Path(path).expanduser().resolve() == continued_path.resolve())
        if not update:
            from uuid import uuid4
            identity = uuid4().hex
        revision = self._draft_revision
        service, read_entry = self.service, self._read_entry
        # Drafts & Mods keeps the draft this plan was built from, to continue it later.
        saved_root = self.saved_work_root
        draft_bytes = self.saved_draft_bytes() if saved_root is not None else None
        template_name = self.template_name() if saved_root is not None else ""
        def task(log, stop):
            from cdmw.services.independent_item_dlc import game_root, portable_package
            from cdmw.services.independent_item_package import dlc_content, from_plan, read_package, write_package
            from cdmw.services.item_package_saved_work import require_new_item_package
            from cdmw.ui.new_item.controller_continue_mixin import register_written_package
            previous = read_package(path, stop_event=stop) if update else None
            if updating_continued and continued_revision != (previous.identity, previous.digest):
                raise ValueError("The item package changed since you opened it. Reopen it to load the "
                                 "current version or write your changes to a new file.")
            if previous is not None:
                require_new_item_package(previous, Path(path))
            envelope = getattr(previous, "manifest", None)
            release = envelope["release"] if envelope else None
            metadata = envelope["metadata"] if envelope else None
            export_identity, previous_digest = (previous.identity, previous.digest) if previous else (identity, None)
            del previous, envelope  # Old resources are not inputs to the newly authored plan.
            package = from_plan(plan, export_identity, stop_event=stop)
            if dlc_content(package.dependencies):
                # Pin the base game alone when the DLC changes nothing the item makes.
                package, _differences = portable_package(package, game_root(plan), service=service,
                                                         read_entry=read_entry, stop_event=stop, on_log=log)
            if release is not None:
                from cdmw.services.independent_mod_package import migrate_v1, read_v2
                # Resetting the last optional setting yields a plain v1 recipe.
                # Keep the existing v2 envelope with provenance for the new recipe.
                if not hasattr(package, "manifest"):
                    package = migrate_v1(package, release=release, metadata=metadata)
                elif release != package.manifest["release"] or metadata != package.manifest["metadata"]:
                    manifest = dict(package.manifest, release=release, metadata=metadata)
                    package = read_v2(manifest, package.blobs, stop_event=stop)
            result = write_package(package, path, expected_digest=previous_digest, stop_event=stop)
            register_written_package(saved_root, result, draft_bytes, template_name, log)
            return result
        def done(result):
            if (updating_continued and self.continued_package_path == continued_path
                    and self.continued_package_revision == continued_revision):
                self.continued_package_revision = (result.identity, result.digest)
            if revision == self._draft_revision:
                self.draft.independent_identity = result.identity
            self.export_finished.emit(result)
        return self._run("export", task, done,
                         lambda message: self.status_message.emit(message, True), publishes_result=True)

    def start_stock_item_export(self, path) -> bool:
        """Write settings for the selected source item, without a new-item plan."""
        from copy import deepcopy
        from uuid import uuid4
        from cdmw.ui.new_item.state import spec_from_draft
        if self.snapshot is None:
            self.status_message.emit("Read the archives first.", True)
            return False
        if self.refuse_ship_package():
            return False
        try: spec=deepcopy(spec_from_draft(self.draft,self.stat_grid()))
        except ValueError as error:
            self.status_message.emit(str(error),True)
            return False
        snapshot=self.snapshot; identity=uuid4().hex; title=self.export_title
        def task(log,stop):
            from cdmw.services.independent_item_operations import stock_item_operations,from_declared_iteminfo_operations
            from cdmw.services.independent_item_package import write_package
            operations=stock_item_operations(snapshot,spec,stop_event=stop)
            package=from_declared_iteminfo_operations(snapshot,identity,title,operations,stop_event=stop)
            revision=snapshot.provenance.capture()
            return write_package(package,path,stop_event=stop,validate_source=revision.validate)
        return self._run("export",task,self.export_finished.emit,
                         lambda message:self.status_message.emit(message,True),publishes_result=True)

    def start_painting_frames(
        self,
        on_done: Callable[[object], None],
        on_error: Callable[[str], None],
        on_cancel: Optional[Callable[[], None]] = None,
    ) -> bool:
        """Read the frames the shipped paintings use, and their thumbnails, for the painting template."""
        snapshot = self.snapshot
        if snapshot is None:
            on_error("Read the archives first.")
            return False
        def task(_log, stop):
            from cdmw.services.new_item_painting import PaintingSource, discover_painting_frames, frame_thumbnails
            source = PaintingSource.from_snapshot(snapshot)
            catalogue = discover_painting_frames(source, stop_event=stop)
            return catalogue, frame_thumbnails(source, catalogue, stop_event=stop)
        return self._run("paintings", task, on_done, on_error, on_cancel=on_cancel)

    def painting_preview_source(self, frame, picture: str, fit: str):
        """New painting's 3D view: `(stop_event) -> ModelPreviewData` of the frame with the
        picture on its canvas, run on the viewport frame's own worker (not a lane of this
        controller, so it never waits on the frame read or a build). None before the
        archives are read."""
        snapshot = self.snapshot
        if snapshot is None:
            return None
        from cdmw.services.new_item_painting_preview import painting_preview_source
        return painting_preview_source(snapshot, frame, picture, fit)

    def start_painting_build(
        self,
        requests,
        folder,
        title: str,
        on_done: Callable[[object], None],
        on_error: Callable[[str], None],
        on_cancel: Optional[Callable[[], None]] = None,
        *,
        loose_files: bool = False,
    ) -> bool:
        """Build the requested paintings into a DMM mod folder (an earlier painting mod is extended)."""
        if self._persist_identities and any(
            peer is not self and peer.busy and peer._lane in {"plan", "paintings"}
            for peer in self._live_identity_peers()
        ):
            self.status_message.emit("Another Create New Item workspace is allocating items. Wait for it to finish before building paintings.", True)
            return False
        if self.busy:
            self.status_message.emit(f"Still busy with the previous step ({self._lane}); wait for it to finish.", True)
            return False
        snapshot = self.snapshot
        if snapshot is None:
            on_error("Read the archives first.")
            return False
        requests = tuple(requests)
        if self._persist_identities:
            self._load_issued_identities()
        # Numbers handed to other mods this computer wrote, so a painting never reuses them.
        reserved = tuple(self.issued_keys)
        def task(log, stop):
            from cdmw.services.new_item_painting import build_painting_mod
            return build_painting_mod(snapshot, requests, Path(folder), title, reserved_keys=reserved,
                                      loose_files=loose_files, on_log=log, stop_event=stop)
        def done(result):
            for painting in result.paintings:
                for name in ("item_key", "gimmick_key", "housing_key"):
                    self.remember_issued_identity(int(painting.get(name) or 0))
            on_done(result)
        return self._run("paintings", task, done, on_error, publishes_result=True, on_cancel=on_cancel)

    def _run(
        self,
        lane: str,
        task,
        on_done: Callable[[object], None],
        on_error: Callable[[str], None],
        *,
        task_accepts_progress: bool = False,
        publishes_result: bool = False,
        on_cancel: Optional[Callable[[], None]] = None,
        source_owners: tuple = (),
    ) -> bool:
        if self._shutdown_requested:
            return False
        if self.busy:
            self.status_message.emit(f"Still busy with the previous step ({self._lane}); wait for it to finish.", True)
            return False
        leases = []
        for source in {id(value):value for value in source_owners}.values():
            lease = source.acquire_usage()
            if lease is None:
                for acquired in leases:
                    acquired.release()
                on_error("An imported model was retired before this operation could start.")
                return False
            leases.append(lease)
        if self._synchronous:
            try:
                if task_accepts_progress:
                    result = task(
                        self.log_message.emit,
                        lambda current, total, detail: self.operation_progress.emit(
                            lane, int(current), int(total), str(detail or "")
                        ),
                        threading.Event(),
                    )
                else:
                    result = task(self.log_message.emit, threading.Event())
            except RunCancelled:
                if on_cancel is not None:
                    on_cancel()
                else:
                    self._task_cancelled()
                return True
            except (NewItemPlanError, NewItemSnapshotError, NewItemInstallRefused, ValueError, RuntimeError, OSError) as exc:
                on_error(str(exc))
                return True
            finally:
                for lease in leases:
                    lease.release()
            on_done(result)
            return True
        worker = UtilityWorker(
            task,
            task_accepts_progress=task_accepts_progress,
            task_accepts_cancel=True,
            publishes_result=publishes_result,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        self._thread, self._worker, self._lane = thread, worker, lane
        self._task_source_leases = leases
        self._on_done, self._on_error = on_done, on_error
        self._on_cancel = on_cancel
        self.busy_changed.emit(True)
        worker.log_message.connect(self.log_message.emit)
        worker.progress_changed.connect(self._task_progress)
        # Bound methods of this QObject, not closures: a plain function or lambda
        # connected to a worker's signal runs on the worker's own thread, so the panels'
        # slots (and everything they touch in Qt) ran off the UI thread for the whole of
        # an install. Connecting the controller's own methods gives a queued call back
        # onto the thread the controller lives on.
        worker.outcome.connect(self._task_outcome)
        worker.finished.connect(self._worker_finished, Qt.DirectConnection)
        thread.finished.connect(self._task_finished, Qt.QueuedConnection)
        thread.started.connect(worker.run)
        thread.start()
        return True

    def _task_progress(self, current: int, total: int, detail: str) -> None:
        if (
            self._shutdown_requested
            or not self._lane
            or self._cancel_requested_lane == self._lane
        ):
            return
        self.operation_progress.emit(self._lane, int(current), int(total), str(detail or ""))

    def cancel_operation(self, lane: str = "") -> bool:
        """Request cooperative cancellation for the current matching operation."""

        expected = str(lane or "")
        if self._worker is None or (expected and expected != self._lane):
            return False
        self._worker.stop()
        self._cancel_requested_lane = self._lane
        self.operation_progress.emit(self._lane, 0, 0, "Cancelling…")
        return True

    def _task_outcome(self, outcome: UtilityTaskOutcome) -> None:
        if outcome.kind == 'cancelled':
            self._task_cancelled()
        elif outcome.kind == 'failed':
            self._task_failed(outcome.message)
        else:
            self._task_completed(outcome.value, committed=outcome.kind == 'committed')

    def _task_cancelled(self) -> None:
        if not self._shutdown_requested:
            if self._on_cancel is not None:
                self._on_cancel()
            else:
                self.status_message.emit("Operation cancelled.", False)

    def _task_completed(self, result: object, *, committed: bool = False) -> None:
        if self._shutdown_requested:
            if isinstance(result, ModelImportSource):
                self._cleanup_model_source(result)
            else:
                cleanup = getattr(result, "cleanup", None)
                if callable(cleanup):
                    self._model_cleanup_lane.retire(result)
            return
        if not committed and self._cancel_requested_lane == self._lane:
            if isinstance(result, ModelImportSource):
                self._cleanup_model_source(result)
            else:
                cleanup = getattr(result, "cleanup", None)
                if callable(cleanup):
                    self._model_cleanup_lane.retire(result)
            self._task_cancelled()
            return
        handler = self._on_done
        if handler is not None:
            handler(result)

    def _task_failed(self, message: object) -> None:
        if self._shutdown_requested:
            return
        text = str(message)
        handler = self._on_error
        if handler is not None:
            handler(text)

    def _worker_finished(self) -> None:
        """Run on the worker thread: return its QObject, then stop that event loop."""

        worker = self._worker
        if worker is not None and worker.thread() is QThread.currentThread():
            worker.moveToThread(self.thread())
        QThread.currentThread().quit()

    def _task_finished(self) -> None:
        """Run on the controller thread only after the native worker thread ended."""

        thread, worker = self._thread, self._worker
        if thread is not None and not thread.wait(0):
            QTimer.singleShot(0, self._task_finished)
            return
        self._thread = None
        self._worker = None
        self._cancel_requested_lane = ""
        self._lane = ""
        self._on_done = None
        self._on_error = None
        self._on_cancel = None
        for lease in self._task_source_leases:
            lease.release()
        self._task_source_leases = []
        if worker is not None:
            worker.deleteLater()
        if thread is not None:
            thread.deleteLater()
        if self._shutdown_requested:
            self._cleanup_model_source(self.model_import)
            self.model_import = None
        self.busy_changed.emit(False)

    # ------------------------------------------------------------------ shutdown

    def iter_shutdown_workers(self) -> Tuple[Tuple[str, QThread, object], ...]:
        from shiboken6 import isValid

        workers = []
        if self._thread is not None:
            workers.append((self._lane or "task", self._thread, self._worker))
        workers.extend(self._model_cleanup_lane.iter_shutdown_workers())
        workers.extend(self._effect_lane.iter_shutdown_workers())
        workers.extend(self._template_search_lane.iter_shutdown_workers())
        workers.extend(self._template_selection_lane.iter_shutdown_workers())
        workers.extend(self._effect_compatibility_lane.iter_shutdown_workers())
        for lane in self._lookup_lanes:
            if isValid(lane):
                workers.extend(lane.iter_shutdown_workers())
        return tuple(workers)

    def request_shutdown(self) -> None:
        from shiboken6 import isValid

        self._shutdown_requested = True
        dependencies = getattr(self, "_template_preview_dependencies", None)
        if dependencies is not None:
            dependencies.shutdown()
        self.retire_variant_sources()
        worker = self._worker
        if worker is not None:
            worker.stop()
        thread = self._thread
        if thread is not None:
            thread.requestInterruption()
            thread.quit()
        source, self.model_import = self.model_import, None
        self._cleanup_model_source(source)
        self.clear_installed_reference()
        autoloader = getattr(self, "_authoring_autoloader", None)
        if autoloader is not None and hasattr(autoloader, "stop"):
            autoloader.stop()
        self._effect_lane.request_shutdown()
        self._template_search_lane.request_shutdown()
        self._template_selection_lane.request_shutdown()
        self._effect_compatibility_lane.request_shutdown()
        self._effect_compatibility_pending.clear()
        for lane in self._lookup_lanes:
            if isValid(lane):
                lane.request_shutdown()
        self._template_request = None

    def shutdown(self) -> None:
        self.request_shutdown()
