from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import TYPE_CHECKING, Mapping, Sequence

from PySide6.QtCore import QThread, QTimer, Qt

from cdmw.ui.mesh_editor.draft_choice import MeshEditorDraftChoiceMixin
from cdmw.ui.mesh_editor.tab_compat import facade_globals as _tab

from cdmw.ui.mesh_editor.tab_archive_material_context import (
    MeshEditorArchiveMaterialContextMixin,
    ARCHIVE_TEXTURE_INDEX_WAIT_INTERVAL_MS,
    ARCHIVE_TEXTURE_INDEX_WAIT_MAX_ATTEMPTS,
)

if TYPE_CHECKING:
    from cdmw.services.mesh_saved_work_service import MeshDraftRequest
    from cdmw.ui.archive_browser.workflow_dependencies import ArchiveWorkflowDependencyContext



# How often to re-check for the shell's deferred archive lookup while session
# loading or material-context resolution is holding for it, and for how long.
# The native lookup build finishes in seconds; the Python fallback over a full
# archive can take a minute, and the textured-view watchdog extends past both.


class MeshEditorSessionMixin(MeshEditorDraftChoiceMixin, MeshEditorArchiveMaterialContextMixin):
    def _discard_queued_archive_session_open(
        self,
        *,
        preserve_lease: object | None = None,
    ) -> None:
        self.archive_session_open_retry_timer.stop()
        pending = getattr(self, "archive_session_open_pending", None)
        self.archive_session_open_pending = None
        if not isinstance(pending, Mapping):
            return
        from cdmw.ui.mesh_editor.entry_progress import entry_progress

        progress = entry_progress(self)
        if progress is not None:
            progress.end()
        if pending.get("prepared_result") is not None:
            self._discard_archive_session_result(pending["prepared_result"])
        lease = pending.get("material_package_lease")
        if lease is preserve_lease or lease is getattr(
            self, "archive_material_context_package_lease", None
        ):
            # Either the newer request is carrying this lease forward, or the
            # current session still owns it and its normal terminal close will
            # release it. Do not invalidate either owner's DDS paths here.
            return
        release = getattr(lease, "release", None)
        if callable(release):
            release()

    def _queue_archive_session_open(
        self,
        entry: _tab.ArchiveEntry,
        *,
        resume_manifest_path: Path | str | None,
        material_preview_model: object | None,
        material_companion_entry: _tab.ArchiveEntry | None,
        material_package_path: Path | str | None,
        material_package_lease: object | None,
        material_context_verified_for_rust: bool,
        material_source_identity: object | None,
        archive_dependencies: ArchiveWorkflowDependencyContext | None,
        item_set_contexts: tuple[ArchiveWorkflowDependencyContext, ...] = (),
        edit_item_set: bool = False,
        item_set_material_package_path: Path | str | None = None,
        prepared_result: object | None = None,
        draft_request: MeshDraftRequest | None = None,
    ) -> None:
        self.archive_session_open_retry_timer.stop()
        previous = getattr(self, "archive_session_open_pending", None)
        previous_result = previous.get("prepared_result") if isinstance(previous, Mapping) else None
        if previous_result is not None and previous_result is not prepared_result:
            self._discard_archive_session_result(previous_result)
        previous_lease = (
            previous.get("material_package_lease")
            if isinstance(previous, Mapping)
            else None
        )
        current_lease = getattr(self, "archive_material_context_package_lease", None)
        if (
            previous_lease is not None
            and previous_lease is not current_lease
            and previous_lease is not material_package_lease
        ):
            release = getattr(previous_lease, "release", None)
            if callable(release):
                release()
        self.archive_session_open_pending = {
            "entry": copy.deepcopy(entry),
            "resume_manifest_path": resume_manifest_path,
            "material_preview_model": material_preview_model,
            "material_companion_entry": material_companion_entry,
            "material_package_path": material_package_path,
            "material_package_lease": material_package_lease,
            "material_context_verified_for_rust": bool(
                material_context_verified_for_rust
            ),
            "material_source_identity": material_source_identity,
            "archive_dependencies": archive_dependencies,
            "item_set_contexts": item_set_contexts,
            "edit_item_set": bool(edit_item_set),
            "item_set_material_package_path": item_set_material_package_path,
            "prepared_result": prepared_result,
            "draft_request": draft_request,
        }
        self.archive_session_open_retry_timer.start(0)

    def _mesh_session_load_is_retiring(self) -> bool:
        return bool(
            getattr(self, "_mesh_close_save_controller", None) is not None
            or self.archive_session_load_thread is not None
            or self.standalone_file_load_thread is not None
            or self._rust_editor_task_active()
            or self.standalone_rust_terminal_close_pending
        )

    def _resume_queued_archive_session_open(self) -> None:
        pending = getattr(self, "archive_session_open_pending", None)
        if not isinstance(pending, Mapping):
            return
        if self._mesh_session_load_is_retiring():
            self.archive_session_open_retry_timer.start(25)
            return
        self.archive_session_open_pending = None
        payload = dict(pending)
        file_path = payload.pop("file_path", None)
        if file_path is not None:
            self.open_mesh_file_session_async(file_path, **payload)
            return
        entry = payload.pop("entry", None)
        if not isinstance(entry, _tab.ArchiveEntry):
            if payload.get("prepared_result") is not None:
                self._discard_archive_session_result(payload["prepared_result"])
            lease = payload.get("material_package_lease")
            release = getattr(lease, "release", None)
            if callable(release):
                release()
            return
        self.open_archive_session(entry, **payload)

    def open_archive_session(
        self,
        entry: _tab.ArchiveEntry,
        *,
        resume_manifest_path: Path | str | None = None,
        material_preview_model: object | None = None,
        material_companion_entry: _tab.ArchiveEntry | None = None,
        material_package_path: Path | str | None = None,
        material_package_lease: object | None = None,
        material_context_verified_for_rust: bool = False,
        material_source_identity: object | None = None,
        archive_dependencies: ArchiveWorkflowDependencyContext | None = None,
        item_set_contexts: tuple[ArchiveWorkflowDependencyContext, ...] = (),
        edit_item_set: bool = False,
        item_set_material_package_path: Path | str | None = None,
        prepared_result: object | None = None,
        draft_request: MeshDraftRequest | None = None,
    ) -> int | None:
        """Open an archive mesh directly in the resident authoring workspace."""
        if not isinstance(entry, _tab.ArchiveEntry):
            raise TypeError("entry must be ArchiveEntry")
        item_set_contexts = tuple(item_set_contexts)
        if item_set_contexts:
            from cdmw.domain.archives.item_sets import MAX_SET_FILES

            if (
                len(item_set_contexts) > MAX_SET_FILES
                or item_set_contexts[0].selected_entry.identity != entry.identity
                or len({context.selected_entry.identity for context in item_set_contexts}) != len(item_set_contexts)
            ):
                raise ValueError("Item set dependencies do not match the selected mesh")
        if prepared_result is not None and (not isinstance(prepared_result, _tab.MeshArchiveSessionLoadResult)
                or str(prepared_result.mesh.path).casefold() != entry.path.casefold()):
            raise ValueError("Prepared editor geometry belongs to another archive target")
        if (
            archive_dependencies is not None
            and archive_dependencies.selected_entry.identity != entry.identity
        ):
            raise ValueError("Archive dependencies belong to a different mesh source")
        if str(_tab.QApplication.platformName() or "").strip().lower() != "offscreen":
            preflight_reason = self._rust_open_preflight_reason()
            if preflight_reason:
                if prepared_result is not None:
                    self._discard_archive_session_result(prepared_result)
                message = f"Mesh Editor cannot open: {preflight_reason}."
                self.empty_status_label.setText(message)
                self.status_message_requested.emit(message, True)
                self._sync_mesh_editor_backend_controls()
                return None
        # A newer explicit archive-open request supersedes any older queued
        # replacement. The resume helper clears the queue before calling back
        # into this method, so a legitimate one-shot resume is unaffected.
        self._discard_queued_archive_session_open(
            preserve_lease=material_package_lease
        )
        current_package_lease = getattr(
            self, "archive_material_context_package_lease", None
        )
        carries_current_package_lease = bool(
            material_package_lease is not None
            and material_package_lease is current_package_lease
        )
        if (
            carries_current_package_lease
            and item_set_contexts
            and not str(item_set_material_package_path or "").strip()
        ):
            item_set_material_package_path = getattr(self, "item_set_material_package_path", "")
        if carries_current_package_lease:
            self.archive_material_context_package_lease = None
        closed = self.close_standalone_session()
        if closed is False or self._mesh_session_load_is_retiring():
            if closed is False and carries_current_package_lease:
                self.archive_material_context_package_lease = current_package_lease
            self._queue_archive_session_open(
                entry,
                resume_manifest_path=resume_manifest_path,
                material_preview_model=material_preview_model,
                material_companion_entry=material_companion_entry,
                material_package_path=material_package_path,
                material_package_lease=material_package_lease,
                material_context_verified_for_rust=material_context_verified_for_rust,
                material_source_identity=material_source_identity,
                archive_dependencies=archive_dependencies,
                item_set_contexts=item_set_contexts,
                edit_item_set=edit_item_set,
                item_set_material_package_path=item_set_material_package_path,
                prepared_result=prepared_result,
                draft_request=draft_request,
            )
            self.status_message_requested.emit(
                "Mesh Editor will open the requested mesh after the previous session has stopped safely.",
                False,
            )
            return None
        reused = self._take_reusable_archive_material_context(
            entry,
            verified=bool(material_context_verified_for_rust)
            and material_source_identity == entry.identity
            and self._archive_material_preview_model_ready(material_preview_model),
        )
        if reused is not None:
            # Reopening the model this session just closed: its verified
            # material context is reused, so the reopen looks like the first open.
            if material_package_lease is not None and material_package_lease is not reused["lease"]:
                release = getattr(material_package_lease, "release", None)
                if callable(release):
                    release()
            material_preview_model = reused["model"]
            material_package_path = reused["package_path"]
            material_package_lease = reused["lease"]
            material_context_verified_for_rust = True
            material_source_identity = entry.identity
            if material_companion_entry is None:
                material_companion_entry = reused["companion"]
        self.archive_session_load_request_id += 1
        request_id = self.archive_session_load_request_id
        entry_snapshot = copy.deepcopy(entry)
        resume_path = Path(resume_manifest_path) if resume_manifest_path is not None else None
        from cdmw.services.local_mesh_source import is_local_mesh_entry

        local_mesh = is_local_mesh_entry(entry)
        # Only an open that names no draft asks which one to continue.
        self.archive_session_offers_drafts = bool(
            not local_mesh and draft_request is None and resume_path is None and prepared_result is None
        )
        if draft_request is None and not local_mesh:
            from cdmw.ui.mesh_editor.saved_work_launch import default_session_draft_request

            draft_request = default_session_draft_request(entry, archive_dependencies)
        self.archive_session_draft_request = draft_request
        self.archive_session_retry_request = {
            "entry": entry_snapshot,
            "resume_manifest_path": resume_path,
            "archive_dependencies": archive_dependencies,
            "item_set_contexts": item_set_contexts,
            "edit_item_set": bool(edit_item_set),
            "item_set_material_package_path": item_set_material_package_path,
            "material_companion_entry": copy.deepcopy(material_companion_entry),
            "material_package_path": material_package_path,
            "draft_request": draft_request,
        }
        self.archive_session_load_entry = entry
        self.archive_session_dependencies = archive_dependencies
        self.item_set_contexts = item_set_contexts
        self.edit_item_set = bool(edit_item_set)
        self.item_set_material_package_path = str(item_set_material_package_path or "").strip()
        self.archive_session_load_material_model = (
            material_preview_model
            if material_preview_model is not None
            else (
                self.get_archive_material_preview_model()
                if archive_dependencies is None and callable(self.get_archive_material_preview_model)
                else None
            )
        )
        self.archive_material_context_companion_entry = material_companion_entry
        self.archive_material_context_package_path = str(material_package_path or "").strip()
        self._replace_archive_material_context_package_lease(material_package_lease)
        material_identity_matches = bool(
            material_source_identity is not None
            and material_source_identity == entry.identity
        )
        self.archive_material_context_source_identity = (
            material_source_identity if material_identity_matches else None
        )
        material_source_path = str(
            getattr(self.archive_session_load_material_model, "path", "") or ""
        ).replace("\\", "/").strip().strip("/").casefold()
        self.archive_material_context_verified_for_rust = bool(
            material_context_verified_for_rust
            and material_identity_matches
            and self._archive_material_preview_model_ready(
                self.archive_session_load_material_model
            )
            and (
                not material_source_path
                or material_source_path == entry.identity.normalized_path
            )
        )
        self.current_archive_selection = entry
        self._set_mesh_editor_character_context_source(entry)
        self.current_request = _tab.MeshEditorSessionRequest(target_entry=entry, mode="edit")
        self.standalone_mesh_label = str(entry.path)
        self.empty_state.setVisible(False)
        self.workspace_stack.setCurrentWidget(self.standalone_workspace)
        loading_prefix = "Loading local mesh" if local_mesh else "Loading archive mesh"
        self.standalone_status_label.setText(f"{loading_prefix}: {entry.path}")
        self.standalone_native_host_frame.show_loading(f"{loading_prefix}: {entry.path}")
        self.update_editor_session_state(None)
        if getattr(self, "_pending_hair_start", None) is None:
            from cdmw.ui.mesh_editor.hair_flow import clear_hair_entry_status

            clear_hair_entry_status(self)
        self._sync_state()
        if prepared_result is not None:
            self._handle_archive_session_loaded(request_id, prepared_result)
        else:
            self._start_archive_session_load_when_indexes_ready(
                request_id, entry_snapshot, resume_manifest_path=resume_path,
            )
        self.status_message_requested.emit(
            f"Mesh Editor loading {'local' if local_mesh else 'archive'} mesh: {entry.basename}",
            False,
        )
        return request_id

    def _start_archive_session_load_when_indexes_ready(
        self,
        request_id: int,
        entry: _tab.ArchiveEntry,
        *,
        resume_manifest_path: Path | None,
        attempt: int = 0,
    ) -> None:
        if int(request_id) != int(self.archive_session_load_request_id):
            return
        archive_path_index, archive_basename_index = self._archive_texture_indexes()
        from cdmw.services.local_mesh_source import is_local_mesh_entry

        if not archive_path_index and not archive_basename_index and not is_local_mesh_entry(entry):
            ensure = getattr(self, "ensure_archive_texture_indexes", None)
            try:
                building = bool(ensure()) if callable(ensure) else False
            except Exception:
                building = False
            if building and int(attempt) < ARCHIVE_TEXTURE_INDEX_WAIT_MAX_ATTEMPTS:
                if int(attempt) == 0:
                    self.standalone_status_label.setText(
                        f"Preparing archive index and matching skeleton: {entry.path}"
                    )
                QTimer.singleShot(
                    ARCHIVE_TEXTURE_INDEX_WAIT_INTERVAL_MS,
                    lambda target_request=request_id,
                    target_entry=entry,
                    target_resume=resume_manifest_path,
                    target_attempt=int(attempt) + 1: self._start_archive_session_load_when_indexes_ready(
                        target_request,
                        target_entry,
                        resume_manifest_path=target_resume,
                        attempt=target_attempt,
                    ),
                )
                return
            # The lookup may have completed between the reads above and the
            # ensure call. Capture its final immutable worker inputs once more.
            archive_path_index, archive_basename_index = self._archive_texture_indexes()
        self._start_archive_session_load_worker(
            request_id,
            entry,
            resume_manifest_path=resume_manifest_path,
            archive_path_index=archive_path_index,
            archive_basename_index=archive_basename_index,
        )

    def _start_archive_session_load_worker(
        self,
        request_id: int,
        entry: _tab.ArchiveEntry,
        *,
        resume_manifest_path: Path | None,
        archive_path_index: Mapping[str, Sequence[_tab.ArchiveEntry]],
        archive_basename_index: Mapping[str, Sequence[_tab.ArchiveEntry]],
    ) -> None:
        if int(request_id) != int(self.archive_session_load_request_id):
            return
        worker = _tab.MeshArchiveSessionLoadWorker(
            request_id,
            entry,
            session_id=f"mesh-editor-archive:{entry.path}",
            mode="edit",
            draft_root=self.mesh_editor_draft_root,
            resume_manifest_path=resume_manifest_path,
            archive_entries_by_normalized_path=archive_path_index,
            archive_entries_by_basename=archive_basename_index,
            draft_request=self.archive_session_draft_request,
            offer_drafts=bool(getattr(self, "archive_session_offers_drafts", False)),
            run_roundtrip=False,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.loaded.connect(self._handle_archive_session_loaded)
        worker.drafts_found.connect(self._handle_archive_session_drafts_found)
        worker.error.connect(self._handle_archive_session_load_error)
        worker.finished.connect(
            lambda target_worker=worker: self._finish_direct_session_worker_thread(target_worker),
            Qt.DirectConnection,
        )
        thread.finished.connect(
            lambda target_thread=thread, target_worker=worker: self._cleanup_archive_session_loader(
                target_thread,
                target_worker,
            )
        )
        self.archive_session_load_thread = thread
        self.archive_session_load_worker = worker
        self.standalone_status_label.setText(f"Loading archive mesh: {entry.path}")
        thread.start(QThread.LowPriority)

    def _handle_archive_session_loaded(
        self,
        request_id: int,
        result: _tab.MeshArchiveSessionLoadResult,
    ) -> None:
        if int(request_id) != int(self.archive_session_load_request_id):
            self._discard_archive_session_result(result)
            return
        entry = self.archive_session_load_entry
        if not isinstance(entry, _tab.ArchiveEntry):
            self._discard_archive_session_result(result)
            return
        if not isinstance(result, _tab.MeshArchiveSessionLoadResult):
            self._handle_archive_session_load_error(request_id, "Archive loader returned an invalid result.")
            return
        self.standalone_controller = _tab.MeshEditorController(mesh_service=result.service)
        self.standalone_source_skeleton = result.source_skeleton
        self.archive_physics_profile_context = result.physics_profile_context
        self.standalone_archive_material_preview_model = self.archive_session_load_material_model
        result.service.set_skeleton_resolution_reason(
            result.view.session_id,
            result.skeleton_resolution_reason if result.source_skeleton is None else "",
        )
        item_set_package_path = str(getattr(self, "item_set_material_package_path", "") or "").strip()
        # An editable set binds every piece from it, a view-only set open its one file.
        if item_set_package_path and getattr(self, "item_set_contexts", ()):
            from cdmw.services.mesh_item_set_editing import register_item_set_browse_material_package

            register_item_set_browse_material_package(
                result.service,
                result.view.session_id,
                item_set_package_path,
            )
        self._apply_pending_view_hidden_parts(result, entry)
        view = self.standalone_controller.attach_session(result.view.session_id)
        self._show_standalone_session(view, mesh=result.mesh, target_entry=entry)
        self._restore_cached_mesh_character_context(entry)
        try:
            loaded_session = result.service._session(result.view.session_id)
        except (AttributeError, KeyError):
            loaded_session = None
        has_refit_context = getattr(loaded_session, "archive_refit_context", None) is not None
        if (
            not bool(getattr(self, "edit_item_set", False))
            and not has_refit_context
            and not self._archive_material_preview_model_ready(
                self.standalone_archive_material_preview_model
            )
        ):
            self._start_archive_material_context_resolution(entry)
        self.mesh_editor_draft_manifest_path = result.draft_manifest_path
        self.mesh_editor_draft_lineage = dict(result.draft_lineage or {})
        from cdmw.ui.mesh_editor.saved_work_naming import refresh_draft_name_controls

        refresh_draft_name_controls(self)
        # The last session's texture edits are not this one's (Start Fresh begins without
        # them); a draft being continued shows what it kept on the model again (item 3).
        from cdmw.ui.mesh_editor.live_texture_reset import start_texture_edits_afresh

        start_texture_edits_afresh(self)
        draft_root = self._live_texture_draft_root()
        if draft_root is not None:
            from cdmw.services.mesh_pbr_paint_output import restore_baked_pbr_overrides

            self._live_texture_keeper().restore(draft_root)
            try:
                self._baked_pbr_overrides = restore_baked_pbr_overrides(draft_root)
            except (OSError, ValueError) as exc:
                self._live_texture_keeper().restore_failures["Baked materials"] = str(exc)
                self.status_message_requested.emit(str(exc), True)
        if result.resumed_manifest_path is not None:
            self.status_message_requested.emit(
                f"Mesh Editor resumed draft for {entry.basename}.",
                False,
            )
        else:
            from cdmw.services.dmm_runtime_mount import dmm_mod_from_note, short_mod_name

            dmm_mod = dmm_mod_from_note(getattr(entry, "prepared_note", ""))
            if dmm_mod:
                self.status_message_requested.emit(
                    f"Mesh Editor opened {entry.basename} from DMM mod: {short_mod_name(dmm_mod)}.",
                    False,
                )
        self.current_request = _tab.MeshEditorSessionRequest(target_entry=entry, mode="edit")
        try:
            loaded_hair = getattr(result.service._session(result.view.session_id), "hair_state", None)
        except (AttributeError, KeyError):
            loaded_hair = None
        if loaded_hair is None and getattr(self, "_pending_hair_start", None) is None:
            from cdmw.ui.mesh_editor.hair_flow import clear_hair_entry_status

            clear_hair_entry_status(self)
        sync_textures = getattr(self, "_refresh_textures_panel_availability", None)
        if callable(sync_textures):
            sync_textures()
        self._sync_state()
        if result.skeleton_source_path:
            self.status_message_requested.emit(
                f"Mesh Editor automatically attached {Path(result.skeleton_source_path).name} for Rig & Skin Weights.",
                False,
            )
        if result.appearance_warning:
            self.status_message_requested.emit(f"{entry.basename}: {result.appearance_warning}", False)

    def _apply_pending_view_hidden_parts(self, result: object, entry: object) -> None:
        """Parts left unticked in the Scene panel start with View off (P5); output is unchanged."""

        pending = getattr(self, "pending_view_hidden_parts", None)
        self.pending_view_hidden_parts = None
        if not pending:
            return

        def normal(path: object) -> str:
            return str(path or "").replace("\\", "/").strip().casefold()

        hidden_by_file = {normal(path): {int(index) for index in indices} for path, indices in pending.items()}
        try:
            session = result.service._session(result.view.session_id)
        except (AttributeError, KeyError):
            return
        parts = session.working_mesh.submeshes
        from cdmw.services.mesh_asset_context import ORIGIN_ATTRIBUTE, is_item_set

        context = getattr(session, "archive_refit_context", None)
        if is_item_set(context):
            # Every file of the set: a part's origin names its file and its index
            # there, which is what the Scene panel ticked (P5, section 8.9).
            files = {asset.asset_id: normal(getattr(asset.entry, "path", "")) for asset in context.assets}
            hidden = set()
            for index, part in enumerate(parts):
                owner, _, local = str(getattr(part, ORIGIN_ATTRIBUTE, "")).rpartition(":")
                if local.isdigit() and int(local) in hidden_by_file.get(files.get(owner, ""), ()):
                    hidden.add(index)
        else:
            hidden = {index for index in hidden_by_file.get(normal(getattr(entry, "path", "")), ())
                      if 0 <= index < len(parts)}
        session.viewport_hidden_parts = tuple(sorted(hidden))

    @staticmethod
    def _discard_archive_session_result(result: object) -> None:
        if not isinstance(result, _tab.MeshArchiveSessionLoadResult):
            return
        try:
            result.service.close_edit_session(
                result.view.session_id,
                force_without_saving=True,
            )
        except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
            pass

    def _handle_archive_session_load_error(self, request_id: int, message: str) -> None:
        if int(request_id) != int(self.archive_session_load_request_id):
            return
        self.standalone_controller = None
        if getattr(self, "_pending_hair_start", None) is None:
            from cdmw.ui.mesh_editor.hair_flow import clear_hair_entry_status

            clear_hair_entry_status(self)
        sync_textures = getattr(self, "_refresh_textures_panel_availability", None)
        if callable(sync_textures):
            sync_textures()
        self._replace_archive_material_context_package_lease(None)
        text = f"Mesh Editor archive load failed: {message}"
        self.standalone_status_label.setText(text)
        host = getattr(self, "standalone_native_host_frame", None)
        show_error = getattr(host, "show_error", None)
        if callable(show_error):
            show_error(text)
        self.status_message_requested.emit(text, True)
        self.update_editor_session_state(None)

    def _cleanup_archive_session_loader(
        self,
        thread: QThread,
        worker: _tab.MeshArchiveSessionLoadWorker,
    ) -> None:
        if not thread.wait(0):
            QTimer.singleShot(
                0,
                lambda target_thread=thread, target_worker=worker: self._cleanup_archive_session_loader(
                    target_thread,
                    target_worker,
                ),
            )
            return
        if self.archive_session_load_thread is thread:
            self.archive_session_load_thread = None
        if self.archive_session_load_worker is worker:
            self.archive_session_load_worker = None
            self.archive_session_load_entry = None
            self.archive_session_load_material_model = None
        worker.deleteLater()
        thread.deleteLater()

    def _finish_direct_session_worker_thread(self, worker: object) -> None:
        """Return a Python worker to Qt's UI thread before its native thread exits."""

        current = QThread.currentThread()
        worker_thread = getattr(worker, "thread", None)
        move_to_thread = getattr(worker, "moveToThread", None)
        if callable(worker_thread) and callable(move_to_thread) and worker_thread() is current:
            move_to_thread(self.thread())
        current.quit()

    def _cancel_archive_session_load(self) -> None:
        worker = self.archive_session_load_worker
        thread = self.archive_session_load_thread
        # Also invalidates a timer-delayed loader that is waiting for the lazy
        # archive index; such a request has no worker or thread to stop yet.
        self.archive_session_load_request_id += 1
        if worker is None and thread is None:
            self.archive_session_load_entry = None
            self.archive_session_load_material_model = None
            return
        if worker is not None:
            try:
                worker.stop()
            except RuntimeError:
                pass
        if thread is not None:
            try:
                thread.requestInterruption()
                thread.quit()
            except RuntimeError:
                pass

    def open_mesh_session(
        self,
        mesh: _tab.ParsedMesh,
        *,
        target_entry: object | None = None,
        session_id: str = "",
        mode: str = "object",
        source_skeleton: object | None = None,
        initial_element_type: str = "",
        prepared_service: object | None = None,
    ) -> _tab.MeshEditSessionView:
        if not isinstance(mesh, _tab.ParsedMesh):
            raise TypeError("mesh must be ParsedMesh")
        if str(_tab.QApplication.platformName() or "").strip().lower() != "offscreen":
            preflight_reason = self._rust_open_preflight_reason()
            if preflight_reason:
                raise RuntimeError(f"Mesh Editor cannot open: {preflight_reason}")
        if self.close_standalone_session() is False:
            raise RuntimeError(
                "The current Finish must stop before another mesh session can open."
            )
        self.standalone_compare_mode = "edited"
        self.standalone_controller = _tab.MeshEditorController(mesh_service=prepared_service) if prepared_service is not None else _tab.MeshEditorController()
        self.standalone_source_skeleton = source_skeleton
        requested_element = str(initial_element_type or "").strip().casefold()
        if requested_element in {"vertex", "edge", "face"}:
            self.current_element_type = requested_element
            self.standalone_controller.active_element_type = requested_element
        view = (self.standalone_controller.attach_session(session_id) if prepared_service is not None
                else self.standalone_controller.open_mesh(
                    mesh, session_id=str(session_id or "mesh-editor-standalone"), mode=str(mode or "object")))
        self._show_standalone_session(view, mesh=mesh, target_entry=target_entry)
        return view
    def open_mesh_file_session(
        self,
        path: Path | str,
        *,
        target_entry: object | None = None,
        session_id: str = "",
        mode: str = "object",
        source_skeleton: object | None = None,
    ) -> _tab.MeshEditSessionView:
        source_path = Path(path)
        if str(_tab.QApplication.platformName() or "").strip().lower() != "offscreen":
            preflight_reason = self._rust_open_preflight_reason()
            if preflight_reason:
                raise RuntimeError(f"Mesh Editor cannot open: {preflight_reason}")
        if self.close_standalone_session() is False:
            raise RuntimeError(
                "The current Finish must stop before another mesh file can open."
            )
        self.standalone_compare_mode = "edited"
        mesh_service = _tab.MeshService()
        mesh = mesh_service.load_mesh_file(source_path, run_roundtrip=True)
        self.standalone_controller = _tab.MeshEditorController(mesh_service=mesh_service)
        loaded_source_skeleton = source_skeleton
        try:
            view = self.standalone_controller.open_mesh(
                mesh,
                session_id=str(session_id or f"mesh-editor-file:{source_path.name}"),
                mode=str(mode or "object"),
            )
        except Exception:
            # Cleanup only: opening failures must propagate to the caller.
            self.standalone_controller = None
            sync_textures = getattr(self, "_sync_textures_panel_availability", None)
            if callable(sync_textures):
                sync_textures()
            raise
        self.standalone_source_skeleton = loaded_source_skeleton
        if loaded_source_skeleton is not None:
            self.standalone_controller.attach_skeleton(
                loaded_source_skeleton,
                source_path=str(getattr(loaded_source_skeleton, "path", "") or source_path),
            )
        self._show_standalone_session(view, mesh=mesh, target_entry=target_entry)
        return view
    def open_mesh_file_session_async(
        self,
        path: Path | str,
        *,
        target_entry: object | None = None,
        session_id: str = "",
        mode: str = "object",
        source_skeleton: object | None = None,
    ) -> int | None:
        source_path = Path(path)
        if str(_tab.QApplication.platformName() or "").strip().lower() != "offscreen":
            preflight_reason = self._rust_open_preflight_reason()
            if preflight_reason:
                message = f"Mesh Editor cannot open: {preflight_reason}."
                self.empty_status_label.setText(message)
                self.status_message_requested.emit(message, True)
                self._sync_mesh_editor_backend_controls()
                return None
        self._discard_queued_archive_session_open()
        if self.close_standalone_session() is False or self._mesh_session_load_is_retiring():
            self.archive_session_open_pending = {
                "file_path": source_path,
                "target_entry": target_entry,
                "session_id": session_id,
                "mode": mode,
                "source_skeleton": source_skeleton,
            }
            self.archive_session_open_retry_timer.start(0)
            self.status_message_requested.emit(
                "Mesh Editor will open the requested mesh after the previous session has stopped safely.",
                False,
            )
            return None
        self.standalone_file_load_request_id += 1
        request_id = self.standalone_file_load_request_id
        self.standalone_file_retry_request = {
            "path": source_path,
            "target_entry": target_entry,
            "session_id": session_id,
            "mode": mode,
            "source_skeleton": source_skeleton,
        }
        worker = _tab.MeshFileSessionLoadWorker(
            request_id,
            source_path,
            session_id=str(session_id or f"mesh-editor-file:{source_path.name}"),
            mode=str(mode or "object"),
            run_roundtrip=False,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.loaded.connect(self._handle_standalone_file_loaded)
        worker.error.connect(self._handle_standalone_file_load_error)
        worker.finished.connect(thread.quit, Qt.DirectConnection)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(lambda target_thread=thread, target_worker=worker: self._cleanup_standalone_file_loader(target_thread, target_worker))
        self.standalone_file_load_worker = worker
        self.standalone_file_load_thread = thread
        self.standalone_file_load_target_entry = target_entry
        self.standalone_file_load_source_skeleton = source_skeleton
        self.current_archive_selection = target_entry  # type: ignore[assignment]
        self.current_request = None
        self.standalone_mesh_label = str(source_path)
        self.empty_state.setVisible(False)
        self.workspace_stack.setCurrentWidget(self.standalone_workspace)
        self.standalone_status_label.setText(f"Loading Mesh Editor file: {source_path}")
        self.standalone_native_host_frame.show_loading(f"Loading Mesh Editor file: {source_path}")
        self.update_editor_session_state(None)
        thread.start(QThread.LowPriority)
        self.status_message_requested.emit(f"Mesh Editor loading standalone mesh: {source_path.name}", False)
        return request_id
    def _handle_standalone_file_loaded(self, request_id: int, mesh_service: _tab.MeshService, view: _tab.MeshEditSessionView, mesh: _tab.ParsedMesh) -> None:
        if int(request_id) != self.standalone_file_load_request_id:
            mesh_service.close_edit_session(view.session_id, force_without_saving=True)
            return
        self.standalone_controller = _tab.MeshEditorController(mesh_service=mesh_service)
        view = self.standalone_controller.attach_session(view.session_id)
        self.standalone_source_skeleton = self.standalone_file_load_source_skeleton
        if self.standalone_source_skeleton is not None:
            self.standalone_controller.attach_skeleton(
                self.standalone_source_skeleton,
                source_path=str(getattr(self.standalone_source_skeleton, "path", "") or ""),
            )
        self._show_standalone_session(view, mesh=mesh, target_entry=self.standalone_file_load_target_entry)
    def _handle_standalone_file_load_error(self, request_id: int, message: str) -> None:
        if int(request_id) != self.standalone_file_load_request_id:
            return
        self.standalone_controller = None
        if getattr(self, "_pending_hair_start", None) is None:
            from cdmw.ui.mesh_editor.hair_flow import clear_hair_entry_status

            clear_hair_entry_status(self)
        sync_textures = getattr(self, "_refresh_textures_panel_availability", None)
        if callable(sync_textures):
            sync_textures()
        self._set_rust_status(f"Mesh Editor file load failed: {message}", error=True)
        self.update_editor_session_state(None)
    def _cleanup_standalone_file_loader(self, thread: QThread, worker: _tab.MeshFileSessionLoadWorker) -> None:
        if self.standalone_file_load_thread is thread:
            self.standalone_file_load_thread = None
        if self.standalone_file_load_worker is worker:
            self.standalone_file_load_worker = None
            self.standalone_file_load_target_entry = None
            self.standalone_file_load_source_skeleton = None
    def _cancel_standalone_file_load(self) -> None:
        worker = self.standalone_file_load_worker
        thread = self.standalone_file_load_thread
        self.standalone_file_load_request_id += 1
        if worker is None and thread is None:
            return
        if worker is not None:
            try:
                worker.stop()
            except RuntimeError:
                pass
        if thread is not None:
            try:
                thread.requestInterruption()
                thread.quit()
            except RuntimeError:
                pass
    def _show_standalone_session(
        self,
        view: _tab.MeshEditSessionView,
        *,
        mesh: _tab.ParsedMesh,
        target_entry: object | None = None,
    ) -> None:
        self._ensure_standalone_live_stroke_dispatcher()
        try:
            self.standalone_native_editor_available = bool(_tab.native_mesh_core_available())
        except (OSError, RuntimeError, TypeError, ValueError):
            self.standalone_native_editor_available = False
        self.current_archive_selection = target_entry  # type: ignore[assignment]
        self.current_request = None
        self.standalone_mesh_label = str(mesh.path or "mesh").strip() or "mesh"
        self._sync_standalone_compare_combo()
        self.empty_state.setVisible(False)
        self.workspace_stack.setCurrentWidget(self.standalone_workspace)
        host = getattr(self, "standalone_native_host_frame", None)
        show_loading = getattr(host, "show_loading", None)
        if callable(show_loading):
            show_loading("Preparing the embedded Mesh Editor...")
        self.update_editor_session_state(view, active_selection_mode=self.standalone_controller.active_selection_mode)
        sync_textures = getattr(self, "_refresh_textures_panel_availability", None)
        if callable(sync_textures):
            sync_textures()
        self.status_message_requested.emit(f"Mesh Editor loaded standalone mesh: {Path(self.standalone_mesh_label).name}", False)
        if str(_tab.QApplication.platformName() or "").strip().lower() != "offscreen":
            self._start_selected_mesh_editor(self.standalone_controller)

    def _mesh_retirement_failed(self, controller, error: str) -> None:
        # A concurrent action can dirty the session again after preflight.
        self.status_message_requested.emit(str(error), True)
        if getattr(controller, "active_session_id", "") and getattr(controller, "needs_draft_save", lambda: False)():
            self._ensure_standalone_live_stroke_dispatcher().save_before_close(controller)

    def _mesh_close_save_finished(self, controller, error: str) -> None:
        awaited = controller is getattr(self, "_mesh_close_save_controller", None)
        resume = None
        if awaited:
            self._mesh_close_save_controller = None
            resume = getattr(self, "_after_mesh_draft_save", None)
            self._after_mesh_draft_save = None
        if error or controller.needs_draft_save():
            if controller is not self.standalone_controller:
                # A detached session may have received a final stroke after
                # preflight. Keep its handle until the next close retries it.
                failed = getattr(self, "_failed_mesh_retirements", {})
                failed[id(controller)] = controller
                self._failed_mesh_retirements = failed
            if awaited:
                self._discard_queued_archive_session_open()
            self.status_message_requested.emit(
                f"Mesh Editor could not finish saving. Retry closing to save again. {error}", True)
            return
        if controller is not self.standalone_controller:
            self._ensure_standalone_live_stroke_dispatcher().retire_controller(controller)
            if not awaited:
                return
        if callable(resume):
            resume()
        elif self.archive_session_open_pending is not None:
            self._resume_queued_archive_session_open()
        else:
            self.show_empty_state()

    def _wait_for_mesh_close_save(self) -> bool:
        if getattr(self, "_mesh_close_save_controller", None) is not None:
            return True
        failed = getattr(self, "_failed_mesh_retirements", {})
        if failed:
            _, controller = failed.popitem()
            self._mesh_close_save_controller = controller
            self._ensure_standalone_live_stroke_dispatcher().save_before_close(controller)
            return True
        controller = self.standalone_controller
        if (getattr(controller, "_discard_draft_on_close", False)
                or not getattr(controller, "needs_draft_save", lambda: False)()):
            return False
        self._mesh_close_save_controller = controller
        self._ensure_standalone_live_stroke_dispatcher().save_before_close(controller)
        return True

    def close_standalone_session(self) -> bool:
        defer_for_rust_finish = getattr(
            self,
            "_defer_standalone_close_for_rust_finish",
            None,
        )
        if callable(defer_for_rust_finish) and defer_for_rust_finish():
            return False
        if self._wait_for_mesh_close_save():
            return False
        # The Texture Editor panel closes with the mesh; a panel left showing the last
        # mesh's texture would edit nothing. Its edits were kept or asked about before.
        from cdmw.ui.mesh_editor.live_texture_reset import close_texture_editor_panel

        close_texture_editor_panel(self)
        # The list goes now, not when the editor's session has been disposed of in the
        # background: until then it would list a mesh that is no longer open.
        textures_panel = getattr(self, "_textures_panel", None)
        textures_dock = textures_panel() if callable(textures_panel) else None
        if textures_dock is not None:
            textures_dock.show_session(None)
        preparation = getattr(self, "item_set_preparation", None)
        if preparation is not None:
            preparation.cancel()
        self.item_set_contexts = ()
        self.edit_item_set = False
        self.item_set_material_package_path = ""
        pending_open = getattr(self, "archive_session_open_pending", None)
        pending_lease = (
            pending_open.get("material_package_lease")
            if isinstance(pending_open, Mapping)
            else None
        )
        if (
            pending_lease is not None
            and pending_lease
            is getattr(self, "archive_material_context_package_lease", None)
        ):
            # Transfer the lease to the queued immutable open request before
            # tearing down the old session. The resumed open will publish it
            # again, so closing the old session must not release it first.
            self.archive_material_context_package_lease = None
        close_ui_state = getattr(self, "_close_mesh_editor_ui_state", None)
        if callable(close_ui_state):
            close_ui_state()
        self._leave_draft_choice()
        self.mesh_editor_draft_manifest_path = None
        self.mesh_editor_draft_lineage = {}
        from cdmw.ui.mesh_editor.saved_work_naming import refresh_draft_name_controls

        refresh_draft_name_controls(self)
        self._stash_reusable_archive_material_context()
        self.standalone_archive_material_preview_model = None
        self.archive_physics_profile_context = None
        self.archive_material_context_companion_entry = None
        self.archive_material_context_package_path = ""
        self.archive_material_context_verified_for_rust = False
        self.archive_material_context_source_identity = None
        self.archive_material_context_request_identity = None
        self._reset_mesh_character_context_session()
        self.standalone_animation_timer.stop()
        self.standalone_animation_last_tick = 0.0
        # The next mesh opens its own Edit Mesh session. Carrying this one's
        # state across would let a stale FINISHING_EDIT or recovery state gate a
        # session it has nothing to do with.
        #
        # getattr: this mixin is composed into hosts that do not run the tab's
        # runtime initialiser.
        machine = getattr(self, "standalone_dotnet_edit_session", None)
        if machine is not None:
            machine.reset_to_idle(reason="standalone_session_closed")
        controller = self.standalone_controller
        if controller is not None:
            mesh_service = getattr(controller, "mesh_service", None)
            active_session_id = str(getattr(controller, "active_session_id", "") or "")
            if mesh_service is not None and active_session_id:
                from cdmw.services.mesh_item_set_editing import register_item_set_browse_material_package

                register_item_set_browse_material_package(mesh_service, active_session_id, None)
        cancel_rust_material_wait = getattr(
            self,
            "_cancel_rust_material_context_wait",
            None,
        )
        if callable(cancel_rust_material_wait):
            cancel_rust_material_wait()
        if self._rust_editor_task_active() or self.standalone_rust_authoring_session is not None:
            self._stop_rust_editor_process(
                reason="Mesh Editor cancelled; CDMW mesh unchanged."
            )
        self.standalone_controller = None
        if getattr(self, "_pending_hair_start", None) is None:
            from cdmw.ui.mesh_editor.hair_flow import clear_hair_entry_status

            clear_hair_entry_status(self)
        sync_textures = getattr(self, "_refresh_textures_panel_availability", None)
        if callable(sync_textures):
            sync_textures()
        self.standalone_native_selection_stroke_id = ""
        self.standalone_pending_dotnet_topology_request = None
        self.standalone_pending_dotnet_live_stroke_outcome = None
        self.standalone_native_editor_available = None
        dispatcher = self.standalone_live_stroke_dispatcher
        if dispatcher is not None:
            dispatcher.cancel_pending()
            if controller is not None:
                dispatcher.retire_controller(controller)
        # Retire the ids the completion handlers compare against, before cancelling.
        # Cancelling stops the worker but cannot recall a result already queued on the
        # event loop, and that result still carried the id the handlers were waiting
        # for -- so an action or rebuild started on the mesh being closed could land on
        # the next one, publishing an incompatible native payload through whichever
        # controller was current by then.
        self.standalone_action_request_id += 1
        self.standalone_rebuild_report_request_id += 1
        self._cancel_archive_session_load()
        self._cancel_archive_material_context_resolution()
        self.archive_session_dependencies = None
        self.archive_session_retry_request = None
        self.standalone_file_retry_request = None
        self._cancel_standalone_file_load()
        self._cancel_standalone_action_worker()
        self._cancel_standalone_export_validation_worker()
        self._cancel_standalone_rebuild_report_worker()
        self._cancel_mesh_direct_output_worker(invalidate_result=True)
        self._cancel_standalone_report_write_worker()
        self._cancel_standalone_editable_package_export_worker()
        self._cancel_standalone_edited_package_import_worker()
        self._cancel_standalone_dotnet_package_worker()
        self._stop_standalone_native_preview_process()
        self._stop_standalone_dotnet_editor_process()
        if controller is not None and dispatcher is None:
            try:
                if getattr(controller, "_discard_draft_on_close", False):
                    controller.close_active_session(force_without_saving=True)
                else:
                    controller.close_active_session()
            except (KeyError, RuntimeError) as exc:
                self._mesh_retirement_failed(controller, str(exc))
        self.standalone_mesh_label = ""
        self.standalone_source_skeleton = None
        self.standalone_last_export_validation_report = None
        self.standalone_export_validation_revision = None
        self.standalone_validation_started_revision = None
        self.standalone_validation_started_session_id = ""
        self.standalone_validation_started_generation = 0
        self.standalone_last_rebuild_report = None
        self.standalone_rebuild_report_revision = None
        self.standalone_rebuild_started_session_id = ""
        self.standalone_rebuild_started_revision = None
        self.standalone_rebuild_started_generation = 0
        self.standalone_last_rebuilt_asset_path = None
        self._reset_standalone_panel_snapshots()
        self.standalone_file_load_source_skeleton = None
        self.standalone_compare_mode = "edited"
        self.standalone_texture_preview_overrides.clear()
        self.standalone_native_package_dir = None
        self.standalone_native_status_file = None
        self.standalone_native_package_has_reference = False
        self.standalone_native_package_pending_has_reference = False
        self.standalone_native_package_compare_mode = "edited"
        self.standalone_native_package_pending_compare_mode = "edited"
        self.standalone_dotnet_experiment_package = None
        self.standalone_dotnet_status_payload = {}
        self.standalone_dotnet_target_controller = None
        self.standalone_dotnet_target_embedded = False
        self._reset_standalone_native_status_tracking()
        self.standalone_native_status_timer.stop()
        self._request_standalone_native_part_picking(False)
        self._replace_archive_material_context_package_lease(None)
        if isinstance(pending_open, Mapping):
            QTimer.singleShot(0, self._resume_queued_archive_session_open)
        return True
    def _stash_reusable_archive_material_context(self) -> None:
        """Keep a closing session's verified material context for a reopen.

        Opening Mesh Editor pauses the Archive Browser renderer, so reopening
        the same model after Close finds no active textured package. The
        session then rebuilt its materials from the preview package's flattened
        batches, which can pair a part with another part's material (the
        November wedding veil's crown took the veil shader, and the veil the
        _01 part's height map). The first open's resolved model and the lease on
        its package are kept instead, until another session replaces them.
        """
        entry = getattr(self, "current_archive_selection", None)
        model = getattr(self, "standalone_archive_material_preview_model", None)
        lease = getattr(self, "archive_material_context_package_lease", None)
        package_path = str(getattr(self, "archive_material_context_package_path", "") or "")
        if not (
            isinstance(entry, _tab.ArchiveEntry)
            and bool(getattr(self, "archive_material_context_verified_for_rust", False))
            and getattr(self, "archive_material_context_source_identity", None) == entry.identity
            and self._archive_material_preview_model_ready(model)
            and lease is not None
            and package_path
        ):
            return
        self._release_reusable_archive_material_context()
        self.archive_material_context_package_lease = None  # Owned by the stash now.
        self.reusable_archive_material_context = {
            "identity": entry.identity,
            "prepared_sha256": entry.prepared_sha256,
            "model": model,
            "package_path": package_path,
            "lease": lease,
            "companion": getattr(self, "archive_material_context_companion_entry", None),
        }

    def _take_reusable_archive_material_context(
        self,
        entry: _tab.ArchiveEntry,
        *,
        verified: bool,
    ) -> dict[str, object] | None:
        stash = getattr(self, "reusable_archive_material_context", None)
        if verified or not isinstance(stash, dict):
            return None
        if stash["identity"] != entry.identity or stash["prepared_sha256"] != entry.prepared_sha256:
            return None
        try:
            present = Path(str(stash["package_path"])).is_dir()
        except (OSError, TypeError, ValueError):
            present = False
        if not present:
            self._release_reusable_archive_material_context()
            return None
        self.reusable_archive_material_context = None
        return stash

    def _release_reusable_archive_material_context(self) -> None:
        stash = getattr(self, "reusable_archive_material_context", None)
        self.reusable_archive_material_context = None
        release = getattr(stash.get("lease") if isinstance(stash, dict) else None, "release", None)
        if callable(release):
            release()

    def _replace_archive_material_context_package_lease(
        self,
        lease: object | None,
    ) -> None:
        previous = getattr(self, "archive_material_context_package_lease", None)
        if previous is lease:
            return
        self.archive_material_context_package_lease = lease
        release = getattr(previous, "release", None)
        if callable(release):
            release()
    def _reset_standalone_native_status_tracking(self) -> None:
        self.standalone_native_status_signature = (0, 0)
        self.standalone_native_status_payload_text = ""
        self.standalone_native_last_status_payload = {}
        self._set_standalone_native_performance_status(None)
    def _poll_standalone_native_preview_status(self) -> None:
        status_file = self.standalone_native_status_file
        if status_file is None:
            return
        try:
            stat = Path(status_file).stat()
        except OSError:
            return
        signature = (int(getattr(stat, "st_mtime_ns", 0) or 0), int(getattr(stat, "st_size", 0) or 0))
        try:
            payload_text = Path(status_file).read_text(encoding="utf-8")
        except OSError as exc:
            self.standalone_status_label.setText(f"Preview status read failed: {exc}")
            return
        if signature == self.standalone_native_status_signature and payload_text == self.standalone_native_status_payload_text:
            return
        self.standalone_native_status_signature = signature
        self.standalone_native_status_payload_text = payload_text
        try:
            payload = json.loads(payload_text)
        except ValueError as exc:
            self.standalone_status_label.setText(f"Preview status parse failed: {exc}")
            return
        if not isinstance(payload, dict):
            return
        self.standalone_native_last_status_payload = dict(payload)
        self._set_standalone_native_performance_status(payload)
        event = str(payload.get("event", "") or "").strip().lower()
        if event == "loaded":
            retain_package = getattr(
                self.standalone_native_host or getattr(self, "standalone_native_host_frame", None),
                "retain_package_lease",
                None,
            )
            if callable(retain_package) and self.standalone_native_package_dir is not None:
                retain_package(self.standalone_native_package_dir)
            batch_count = int(payload.get("batch_count", 0) or 0)
            vertex_count = int(payload.get("vertex_count", 0) or 0)
            self._request_standalone_native_part_picking(False)
            self.standalone_status_label.setText(
                f"preview loaded: {batch_count:,} batches, {vertex_count:,} vertices."
            )
            self.status_message_requested.emit("preview loaded.", False)
        elif event == "loading":
            message = str(payload.get("message", "") or "Loading preview...")
            updater = getattr(self.standalone_workspace, "set_native_part_picking_status", None)
            if callable(updater):
                updater("Part pick: loading Preview host", available=False)
            self.standalone_status_label.setText(message)
            self.status_message_requested.emit(f"preview: {message}", False)
        elif event == "error":
            release_package = getattr(
                self.standalone_native_host or getattr(self, "standalone_native_host_frame", None),
                "release_package_lease",
                None,
            )
            if callable(release_package) and self.standalone_native_package_dir is not None:
                release_package(self.standalone_native_package_dir)
            message = str(payload.get("message", "") or "Renderer error.")
            self._request_standalone_native_part_picking(False)
            updater = getattr(self.standalone_workspace, "set_native_part_picking_status", None)
            if callable(updater):
                updater("Part pick: unavailable, Preview renderer error", available=False)
            self.standalone_status_label.setText(f"preview error: {message}")
            self.status_message_requested.emit(f"preview error: {message}", True)
        elif event == "closed":
            self._request_standalone_native_part_picking(False)
            self.standalone_status_label.setText("preview closed.")
            self.status_message_requested.emit("preview closed.", False)
    def _set_standalone_native_performance_status(self, payload: Mapping[str, object] | None) -> None:
        updater = getattr(self.standalone_workspace, "set_native_performance_status", None)
        if callable(updater):
            updater(payload)
    def _handle_standalone_native_preview_event(self, payload: object) -> bool:
        if isinstance(payload, Mapping) and self._has_standalone_native_performance_payload(payload):
            self._set_standalone_native_performance_status(payload)
        return True
    @staticmethod
    def _has_standalone_native_performance_payload(payload: Mapping[str, object]) -> bool:
        sources: list[Mapping[str, object]] = [payload]
        metrics = payload.get("metrics")
        if isinstance(metrics, Mapping):
            sources.insert(0, metrics)
        for source in sources:
            if any(
                source.get(key) not in (None, "")
                for key in (
                    "current_fps",
                    "average_fps",
                    "fps",
                    "frame_time_ms",
                    "frame_ms",
                    "last_frame_ms",
                    "first_frame_ms",
                    "gpu_upload_ms",
                    "gpu_upload_time_ms",
                    "geometry_upload_ms",
                )
            ):
                return True
        return False
    def _standalone_native_process_running(self) -> bool:
        process = self.standalone_native_process
        if process is None:
            return False
        try:
            return process.state() != _tab.QProcess.NotRunning
        except RuntimeError:
            return False
    def _stop_standalone_native_preview_process(self) -> None:
        process = self.standalone_native_process
        self.standalone_native_process = None
        if process is None:
            return
        _tab.stop_qprocess_async(process)
    def _handle_standalone_native_process_stream(self, process: _tab.QProcess, *, stderr: bool) -> None:
        if self.standalone_native_process is not process:
            return
        try:
            raw = bytes(process.readAllStandardError() if stderr else process.readAllStandardOutput())
        except (AttributeError, RuntimeError, TypeError):
            return
        text = raw.decode("utf-8", "replace")
        if stderr:
            self.standalone_native_stderr_tail = _tab.append_bounded_text(self.standalone_native_stderr_tail, text)
        else:
            self.standalone_native_stdout_tail = _tab.append_bounded_text(self.standalone_native_stdout_tail, text)
    def _handle_standalone_native_preview_finished(self, process: _tab.QProcess) -> None:
        if self.standalone_native_process is not process:
            return
        self._handle_standalone_native_process_stream(process, stderr=False)
        self._handle_standalone_native_process_stream(process, stderr=True)
        self._poll_standalone_native_preview_status()
        self.standalone_native_process = None
        self.standalone_native_status_timer.stop()
        self._request_standalone_native_part_picking(False)
        if self.has_active_standalone_session():
            last_event = str(self.standalone_native_last_status_payload.get("event", "") or "").strip().lower()
            if last_event not in {"error", "closed"}:
                message = "preview stopped unexpectedly; retrying while this editor remains visible."
                self.standalone_status_label.setText(message)
                self.status_message_requested.emit(message, True)
                return
            self.standalone_preview_stack.setCurrentWidget(self.standalone_native_host_frame)
    def _handle_standalone_native_preview_error(self, process: _tab.QProcess) -> None:
        if self.standalone_native_process is not process:
            return
        self.standalone_status_label.setText("preview process error; retry scheduled.")
        self._set_standalone_native_performance_status(None)
        self._request_standalone_native_part_picking(False)
        updater = getattr(self.standalone_workspace, "set_native_part_picking_status", None)
        if callable(updater):
            updater("Part pick: unavailable, Preview process error", available=False)
