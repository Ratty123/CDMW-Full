from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping

from PySide6.QtCore import QThread, QTimer, Qt
from PySide6.QtWidgets import QProgressDialog

from cdmw.ui.shell.settings_bridge import read_bool_setting


from cdmw.ui.mesh_editor.tab_compat import facade_globals as _tab
from cdmw.ui.mesh_editor.tab_support import _rebuild_report_json_payload

from cdmw.ui.mesh_editor.tab_direct_output import (
    MeshEditorDirectOutputMixin,
)



class MeshEditorReportsMixin(MeshEditorDirectOutputMixin):
    def _standalone_session_revision(self) -> int | None:
        """The geometry revision a finished report describes, or None if unknowable."""
        controller = getattr(self, "standalone_controller", None)
        session_view = getattr(controller, "session_view", None)
        if not callable(session_view):
            return None
        try:
            return int(getattr(session_view(), "revision", -1))
        except (RuntimeError, TypeError, ValueError):
            return None

    def _standalone_validation_worker_active(self) -> bool:
        return self.standalone_validation_thread is not None or self.standalone_validation_worker is not None
    def _start_standalone_export_validation_requested(self) -> None:
        controller = self.standalone_controller
        if controller is None or not controller.active_session_id:
            self.status_message_requested.emit("Open a mesh session before running validation.", True)
            return
        if (
            self._standalone_action_worker_active()
            or self._standalone_validation_worker_active()
            or self._standalone_rebuild_report_worker_active()
            or self._standalone_editable_package_task_active()
            or self._standalone_dotnet_package_worker_active()
        ):
            self.status_message_requested.emit("Wait for the current Mesh Editor task to finish, or cancel it first.", True)
            return
        self.standalone_validation_request_id += 1
        request_id = self.standalone_validation_request_id
        revision = self._standalone_session_revision()
        if revision is None:
            self.status_message_requested.emit("Mesh validation could not identify the current session revision.", True)
            return
        session_id = str(controller.active_session_id)
        state = self._standalone_panel_state("standalone_validation_panel_state").begin_refresh(
            session_id=session_id,
            revision=revision,
        )
        self._publish_standalone_panel_state(
            "standalone_validation_panel_state",
            "update_export_validation_state",
            "update_export_validation",
            state,
        )
        self.standalone_validation_started_session_id = session_id
        self.standalone_validation_started_revision = revision
        self.standalone_validation_started_generation = state.generation
        worker = _tab.MeshExportValidationWorker(request_id, controller.mesh_service, session_id)
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(self._handle_standalone_export_validation_completed)
        worker.error.connect(self._handle_standalone_export_validation_error)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(
            lambda target_thread=thread, target_worker=worker: self._cleanup_standalone_export_validation_worker(
                target_thread,
                target_worker,
            )
        )
        self.standalone_validation_thread = thread
        self.standalone_validation_worker = worker
        self.standalone_status_label.setText("Running validation...")
        self.update_editor_action_state(selection_empty=self.current_selection_empty)
        self.status_message_requested.emit("Running validation in the background...", False)
        thread.start(QThread.LowPriority)
    def _handle_standalone_export_validation_completed(self, request_id: int, report: object, elapsed_ms: float) -> None:
        if int(request_id) != int(self.standalone_validation_request_id):
            return
        started_session_id = self.standalone_validation_started_session_id
        started_revision = self.standalone_validation_started_revision
        started_generation = self.standalone_validation_started_generation
        controller = self.standalone_controller
        current_session_id = str(getattr(controller, "active_session_id", "") or "")
        current_revision = self._standalone_session_revision()
        from cdmw.domain.mesh.panel_state import MeshPanelStatus

        state = self._standalone_panel_state("standalone_validation_panel_state")
        if (
            not started_session_id
            or started_revision is None
            or current_session_id != started_session_id
            or current_revision != started_revision
            or state.status is not MeshPanelStatus.PENDING
            or not state.matches_request(
                session_id=started_session_id,
                revision=started_revision,
                generation=started_generation,
            )
        ):
            text = "Validation result ignored because the mesh changed; run validation again."
            self.standalone_status_label.setText(text)
            self.status_message_requested.emit(text, True)
            return
        self.standalone_last_export_validation_report = report
        self.standalone_export_validation_revision = current_revision
        self._record_mesh_editor_report_state(
            "validation",
            session_id=current_session_id,
            revision=current_revision,
            ok=bool(getattr(report, "ok", False)),
        )
        self._publish_standalone_panel_state(
            "standalone_validation_panel_state",
            "update_export_validation_state",
            "update_export_validation",
            state.publish_ready(report),
        )
        self.standalone_workspace._focus_right_panel("Checks")
        blocker_count = len(tuple(getattr(report, "blockers", ()) or ()))
        warning_count = len(tuple(getattr(report, "warnings", ()) or ()))
        ok = bool(getattr(report, "ok", False))
        text = (
            f"Validation finished ({float(elapsed_ms):.1f} ms): "
            f"{'safe to rebuild' if ok else 'rebuild blocked'} "
            f"({blocker_count} blockers, {warning_count} warnings)."
        )
        self.standalone_status_label.setText(text)
        self.status_message_requested.emit(text, not ok)
    def _handle_standalone_export_validation_error(self, request_id: int, message: str) -> None:
        if int(request_id) != int(self.standalone_validation_request_id):
            return
        text = f"Validation failed: {message}"
        from cdmw.domain.mesh.panel_state import MeshPanelStatus

        state = self._standalone_panel_state("standalone_validation_panel_state")
        if state.matches_request(
            session_id=self.standalone_validation_started_session_id,
            revision=int(self.standalone_validation_started_revision or 0),
            generation=self.standalone_validation_started_generation,
        ) and state.status is MeshPanelStatus.PENDING:
            self._publish_standalone_panel_state(
                "standalone_validation_panel_state",
                "update_export_validation_state",
                "update_export_validation",
                state.publish_error(error_code="validation_worker_failed", message=text),
            )
        self.standalone_status_label.setText(text)
        self.status_message_requested.emit(text, True)
    def _cleanup_standalone_export_validation_worker(
        self,
        thread: QThread,
        worker: _tab.MeshExportValidationWorker,
    ) -> None:
        owns_current = self.standalone_validation_thread is thread
        if owns_current:
            self.standalone_validation_thread = None
        if self.standalone_validation_worker is worker:
            self.standalone_validation_worker = None
        if owns_current:
            self.standalone_validation_started_session_id = ""
            self.standalone_validation_started_revision = None
            self.standalone_validation_started_generation = 0
        self.update_editor_action_state(selection_empty=self.current_selection_empty)
    def _cancel_standalone_export_validation_worker(self) -> None:
        worker = self.standalone_validation_worker
        thread = self.standalone_validation_thread
        if worker is None and thread is None:
            return
        self.standalone_validation_request_id += 1
        self.standalone_validation_started_session_id = ""
        self.standalone_validation_started_revision = None
        self.standalone_validation_started_generation = 0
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
    def _standalone_rebuild_report_worker_active(self) -> bool:
        return self.standalone_rebuild_report_thread is not None or self.standalone_rebuild_report_worker is not None
    def _start_standalone_rebuild_report_requested(
        self,
        *,
        output_path: Path | str = "",
        action_text: str = "rebuild report",
        developer_override: bool = False,
        developer_override_reason: str = "",
        pac_only: bool = False,
        transfer_pac_shape: bool = False,
    ) -> None:
        controller = self.standalone_controller
        if controller is None or not controller.active_session_id:
            self.status_message_requested.emit(f"Open a mesh session before running {action_text}.", True)
            return
        if (
            self._standalone_action_worker_active()
            or self._standalone_validation_worker_active()
            or self._standalone_rebuild_report_worker_active()
            or self._mesh_direct_output_busy()
        ):
            self.status_message_requested.emit("Wait for the current Mesh Editor task to finish, or cancel it first.", True)
            return
        output_path_text = str(output_path or "").strip()
        revision = self._standalone_session_revision()
        if revision is None:
            self.status_message_requested.emit("Mesh rebuild could not identify the current session revision.", True)
            return
        session_id = str(controller.active_session_id)
        self.standalone_rebuild_report_request_id += 1
        request_id = self.standalone_rebuild_report_request_id
        from cdmw.services.local_mesh_source import local_mesh_original
        original = local_mesh_original(getattr(self, "_current_target_entry", lambda: None)())
        worker = _tab.MeshRebuildReportWorker(
            request_id,
            controller.mesh_service,
            session_id,
            action_text=action_text,
            output_path=output_path_text,
            developer_override=bool(developer_override and output_path_text),
            developer_override_reason=developer_override_reason,
            expected_mesh_revision=revision if pac_only or transfer_pac_shape else None,
            texture_updates_waiter=self._wait_for_dotnet_export_updates,
            pac_only=pac_only,
            **({"local_source_path": original} if original is not None else {}),
            **({"transfer_pac_shape": True} if transfer_pac_shape else {}),
        )
        thread = QThread(self)
        progress = QProgressDialog(f"Running {action_text}...", "Cancel", 0, 100, self)
        progress.setWindowTitle("Mesh Editor")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(250)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.canceled.connect(self._cancel_standalone_rebuild_report_worker)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress_changed.connect(self._handle_standalone_rebuild_report_progress)
        worker.completed.connect(self._handle_standalone_rebuild_report_completed)
        worker.cancelled.connect(self._handle_standalone_rebuild_report_cancelled)
        worker.error.connect(self._handle_standalone_rebuild_report_error)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(
            lambda target_thread=thread, target_worker=worker: self._cleanup_standalone_rebuild_report_worker(
                target_thread,
                target_worker,
            )
        )
        self.standalone_rebuild_report_thread = thread
        self.standalone_rebuild_report_worker = worker
        self.standalone_rebuild_report_progress = progress
        state = self._standalone_panel_state("standalone_rebuild_panel_state").begin_refresh(
            session_id=session_id,
            revision=revision,
        )
        self.standalone_rebuild_started_session_id = session_id
        self.standalone_rebuild_started_revision = revision
        self.standalone_rebuild_started_generation = state.generation
        self._publish_standalone_panel_state(
            "standalone_rebuild_panel_state",
            "update_rebuild_report_state",
            "update_rebuild_report",
            state,
        )
        self._set_rebuild_report_button_enabled(False)
        self._set_rebuild_asset_button_enabled(False)
        self._set_save_rebuild_report_button_enabled(False)
        self.status_message_requested.emit(f"Running {action_text} in the background...", False)
        thread.start(QThread.LowPriority)
    def _start_standalone_export_pac_requested(self) -> None:
        controller = self.standalone_controller
        if controller is None or not controller.active_session_id:
            return
        session_id = controller.active_session_id
        session = controller.mesh_service._session(session_id)
        reason = ""
        if self._standalone_action_worker_active() or self._standalone_validation_worker_active() or self._standalone_rebuild_report_worker_active() or self._mesh_direct_output_busy():
            reason = "Wait for the current Mesh Editor task to finish."
        elif str(session.working_mesh.format).lower() != "pac":
            reason = "Export PAC As requires a PAC mesh and a .pac destination."
        elif session.archive_refit_context is not None or session.hair_state is not None:
            reason = "This edit needs multiple files. Use Build Mod to save the complete result."
        elif self._standalone_replacement_companions_required():
            reason = "This edit requires companion files. Use Build Mod to export the complete result."
        elif session.committed_texture_resources or session.material_generation > 0:
            reason = "A PAC alone cannot contain these texture or material changes. Use Build Mod to include their companion files."
        elif not self._standalone_export_validation_ok():
            reason = "Finish Edit Mesh or run Check mesh successfully before exporting the PAC."
        if reason:
            _tab.QMessageBox.warning(self, "Export PAC As…", reason)
            return
        revision = self.standalone_export_validation_revision
        default_name = f"{Path(session.working_mesh.path).stem or 'mesh'}_rebuilt.pac"
        default_path = str(self.settings.value("mesh_editor/last_pac_export_path", "") or default_name)
        from cdmw.services.mesh_lod_output import can_transfer_pac_shape
        lod_filter = self.tr("PAC with shape edits at all LODs - experimental (*.pac)") if can_transfer_pac_shape(session) else ""
        filters = self.tr("PAC files (*.pac)") + (";;" + lod_filter if lod_filter else "")
        target, _selected_filter = _tab.QFileDialog.getSaveFileName(
            self, "Export PAC As…", default_path, filters,
        )
        if not target:
            return
        if (
            self.standalone_controller is not controller
            or controller.active_session_id != session_id
            or self.standalone_export_validation_revision != revision
            or not self._standalone_export_validation_ok()
        ):
            _tab.QMessageBox.warning(self, "Export PAC As…", "The mesh changed while choosing the destination. Finish or check it again before exporting.")
            return
        path = Path(target)
        if not path.suffix:
            path = path.with_suffix(".pac")
        if path.suffix.lower() != ".pac":
            _tab.QMessageBox.warning(self, "Export PAC As…", "Export PAC As requires a PAC mesh and a .pac destination.")
            return
        from cdmw.services.local_mesh_source import local_mesh_original

        original = local_mesh_original(self._current_target_entry())
        if original is not None:
            try:
                if path.resolve() == Path(original).resolve():
                    _tab.QMessageBox.warning(
                        self,
                        "Export PAC As…",
                        "Choose a new filename or folder so the original loose PAC file is not overwritten.",
                    )
                    return
            except OSError:
                pass
        self._start_standalone_rebuild_report_requested(
            output_path=path, action_text="PAC export", pac_only=True,
            **({"transfer_pac_shape": True} if lod_filter and _selected_filter == lod_filter else {}),
        )

    def _start_standalone_rebuild_asset_requested(self) -> None:
        if self._standalone_replacement_companions_required():
            self.status_message_requested.emit("This replacement requires companion files. Use Build Mod to export the complete result.", True)
            return
        developer_override = self._standalone_developer_rebuild_override_allowed()
        if not (self._standalone_export_validation_ok() or developer_override):
            self.status_message_requested.emit("Run validation successfully before rebuilding a patched asset.", True)
            return
        fmt = "pac"
        controller = getattr(self, "standalone_controller", None)
        service = getattr(controller, "mesh_service", None)
        session_id = getattr(controller, "active_session_id", "")
        if service is not None and session_id:
            try:
                mesh_fmt = str(service._session(session_id).working_mesh.format or "").strip().lower()
                if mesh_fmt in {"pac", "pam", "pamlod"}:
                    fmt = mesh_fmt
            except (AttributeError, KeyError):
                pass
        default_name = f"{Path(self.standalone_mesh_label or 'mesh').stem or 'mesh'}_rebuilt.{fmt}"
        start_dir = str(self.settings.value("mesh_editor/last_rebuild_asset_dir", "") or "").strip()
        default_path = str(Path(start_dir) / default_name) if start_dir else default_name
        target, _selected_filter = _tab.QFileDialog.getSaveFileName(
            self,
            "Export Mesh File",
            default_path,
            "Mesh assets (*.pac *.pam *.pamlod);;All files (*)",
        )
        if not target:
            return
        from cdmw.services.local_mesh_source import local_mesh_original

        original = local_mesh_original(self._current_target_entry())
        if original is not None:
            try:
                if Path(target).resolve() == Path(original).resolve():
                    _tab.QMessageBox.warning(
                        self,
                        "Export Mesh File",
                        "Choose a new filename or folder so the original loose mesh file is not overwritten.",
                    )
                    return
            except OSError:
                pass
        self.settings.setValue("mesh_editor/last_rebuild_asset_dir", str(Path(target).parent))
        kwargs: dict[str, object] = {"output_path": target, "action_text": "patched asset rebuild"}
        if developer_override:
            kwargs["developer_override"] = True
            kwargs["developer_override_reason"] = self._standalone_developer_rebuild_override_reason()
        self._start_standalone_rebuild_report_requested(**kwargs)
    def _handle_standalone_rebuild_report_progress(self, request_id: int, percent: int, message: str) -> None:
        if int(request_id) != int(self.standalone_rebuild_report_request_id):
            return
        progress = self.standalone_rebuild_report_progress
        if progress is not None:
            progress.setLabelText(str(message or "Running rebuild report..."))
            progress.setValue(max(0, min(100, int(percent or 0))))
        self.standalone_status_label.setText(str(message or "Running rebuild report..."))
    def _handle_standalone_rebuild_report_completed(self, request_id: int, report: object) -> None:
        if int(request_id) != int(self.standalone_rebuild_report_request_id):
            return
        from cdmw.domain.mesh.panel_state import MeshPanelStatus

        state = self._standalone_panel_state("standalone_rebuild_panel_state")
        current_session_id = str(getattr(self.standalone_controller, "active_session_id", "") or "")
        current_revision = self._standalone_session_revision()
        if (
            current_session_id != self.standalone_rebuild_started_session_id
            or current_revision != self.standalone_rebuild_started_revision
            or self.standalone_rebuild_started_revision is None
            or state.status is not MeshPanelStatus.PENDING
            or not state.matches_request(
                session_id=self.standalone_rebuild_started_session_id,
                revision=self.standalone_rebuild_started_revision,
                generation=self.standalone_rebuild_started_generation,
            )
        ):
            text = "Rebuild result ignored because the mesh changed; run the report again."
            self.standalone_status_label.setText(text)
            self.status_message_requested.emit(text, True)
            return
        self.standalone_last_rebuild_report = report
        self.standalone_rebuild_report_revision = current_revision
        self._record_mesh_editor_report_state(
            "rebuild",
            session_id=current_session_id,
            revision=current_revision,
        )
        self._publish_standalone_panel_state(
            "standalone_rebuild_panel_state",
            "update_rebuild_report_state",
            "update_rebuild_report",
            state.publish_ready(report),
        )
        pac_only = bool(getattr(self.standalone_rebuild_report_worker, "pac_only", False))
        if not pac_only:
            self.standalone_workspace._focus_right_panel("Rebuild")
        output_path = str(getattr(report, "output_path", "") or "").strip()
        self.standalone_last_rebuilt_asset_path = Path(output_path) if output_path else None
        text = f"Patched asset rebuilt: {output_path}" if output_path else "Rebuild report ready."
        if pac_only and output_path:
            self.settings.setValue("mesh_editor/last_pac_export_path", output_path)
            text = f"PAC exported: {output_path}"
        self.standalone_status_label.setText(text)
        self.status_message_requested.emit(text, False)
        from cdmw.services.mesh_lod_output import lod_repair_note, lod_trim_note

        for note in filter(None, (lod_repair_note((report,)), lod_trim_note((report,)))):
            self.status_message_requested.emit(note, True)
    def _handle_standalone_rebuild_report_cancelled(self, request_id: int, message: str) -> None:
        if int(request_id) != int(self.standalone_rebuild_report_request_id):
            return
        text = str(message or "Rebuild report cancelled.")
        self._publish_standalone_rebuild_failure_state("rebuild_cancelled", text)
        self.standalone_status_label.setText(text)
        self.status_message_requested.emit(text, False)
    def _handle_standalone_rebuild_report_error(self, request_id: int, message: str) -> None:
        if int(request_id) != int(self.standalone_rebuild_report_request_id):
            return
        text = str(message or "Rebuild report failed.")
        self._publish_standalone_rebuild_failure_state("rebuild_worker_failed", text)
        self.standalone_status_label.setText(text)
        self.status_message_requested.emit(text, True)
        if getattr(self.standalone_rebuild_report_worker, "pac_only", False):
            _tab.QMessageBox.warning(self, "Export PAC As…", text)
    def _standalone_rebuilt_asset_handoff_payload(self, *, action: str) -> tuple[_tab.ArchiveEntry, Path] | None:
        if not self._standalone_rebuild_report_current():
            self.status_message_requested.emit(f"Rebuild a patched asset before {action} it.", True)
            return None
        target = self._current_target_entry()
        if not isinstance(target, _tab.ArchiveEntry):
            self.status_message_requested.emit(
                f"Open Mesh Editor from an archive target before {action} a rebuilt asset.",
                True,
            )
            return None
        output_path = self.standalone_last_rebuilt_asset_path
        if output_path is None:
            raw_output = str(getattr(self.standalone_last_rebuild_report, "output_path", "") or "").strip()
            output_path = Path(raw_output) if raw_output else None
        if output_path is None or not output_path.is_file():
            self.status_message_requested.emit(f"Rebuild a patched asset before {action} it.", True)
            return None
        return target, output_path
    def _preview_standalone_rebuilt_asset_requested(self) -> None:
        payload = self._standalone_rebuilt_asset_handoff_payload(action="previewing")
        if payload is None:
            return
        target, output_path = payload
        self.preview_rebuilt_asset_requested.emit(target, output_path)
    def _package_standalone_rebuilt_asset_requested(self) -> None:
        payload = self._standalone_rebuilt_asset_handoff_payload(action="packaging")
        if payload is None:
            return
        target, output_path = payload
        self.package_rebuilt_asset_requested.emit(target, output_path)
    def _cleanup_standalone_rebuild_report_worker(
        self,
        thread: QThread,
        worker: _tab.MeshRebuildReportWorker,
    ) -> None:
        owns_current = self.standalone_rebuild_report_thread is thread
        if owns_current:
            self.standalone_rebuild_report_thread = None
        if self.standalone_rebuild_report_worker is worker:
            self.standalone_rebuild_report_worker = None
        progress = self.standalone_rebuild_report_progress
        if progress is not None:
            progress.close()
            progress.deleteLater()
            self.standalone_rebuild_report_progress = None
        if owns_current:
            self.standalone_rebuild_started_session_id = ""
            self.standalone_rebuild_started_revision = None
            self.standalone_rebuild_started_generation = 0
        self.update_editor_action_state(selection_empty=self.current_selection_empty)
    def _cancel_standalone_rebuild_report_worker(self) -> None:
        worker = self.standalone_rebuild_report_worker
        thread = self.standalone_rebuild_report_thread
        if worker is None and thread is None:
            return
        text = "Rebuild report cancelled."
        self._publish_standalone_rebuild_failure_state("rebuild_cancelled", text)
        self.standalone_rebuild_report_request_id += 1
        self.standalone_status_label.setText(text)
        self.status_message_requested.emit(text, False)
        if worker is not None:
            try:
                worker.stop()
            except RuntimeError:
                pass
        if thread is not None:
            try:
                thread.requestInterruption()
            except RuntimeError:
                pass
    def _set_rebuild_report_button_enabled(self, enabled: bool) -> None:
        button = getattr(self.standalone_workspace, "run_rebuild_report_button", None)
        if button is not None:
            button.setEnabled(bool(enabled))
    def _set_rebuild_asset_button_enabled(self, enabled: bool) -> None:
        button = getattr(self.standalone_workspace, "export_mesh_file_button", None)
        if button is not None:
            button.setEnabled(bool(enabled) and not self._standalone_replacement_companions_required())
    def _standalone_replacement_companions_required(self) -> bool:
        controller = getattr(self, "standalone_controller", None)
        service = getattr(controller, "mesh_service", None)
        session_id = getattr(controller, "active_session_id", "")
        if service is None or not session_id:
            return False
        try:
            session = service._session(session_id)
            if session.hair_state is not None:
                return True
            state = session.replacement_state
        except (KeyError, AttributeError):
            return False
        return bool(state and (state.companion_files or any(part.physics_profiles for part in state.parts) or (
            state.target_path.lower().endswith(".pam") and any(file.path.lower().endswith(".pamlod") for file in state.dependencies)
        )))
    def _set_preview_rebuilt_asset_button_enabled(self, enabled: bool) -> None:
        button = getattr(self.standalone_workspace, "build_mod_button", None)
        if button is not None:
            button.setEnabled(bool(enabled))
    def _standalone_export_validation_ok(self) -> bool:
        refresh_ui_state = getattr(self, "_refresh_mesh_editor_ui_state", None)
        if callable(refresh_ui_state):
            refresh_ui_state()
        ui_state = getattr(self, "mesh_editor_ui_state", None)
        if ui_state is not None and ui_state.session_id:
            return bool(
                ui_state.validation_gated_output_enabled
                and getattr(self.standalone_last_export_validation_report, "ok", False)
            )
        return self._standalone_export_validation_current() and bool(
            getattr(self.standalone_last_export_validation_report, "ok", False)
        )
    def _standalone_export_validation_current(self) -> bool:
        refresh_ui_state = getattr(self, "_refresh_mesh_editor_ui_state", None)
        if callable(refresh_ui_state):
            refresh_ui_state()
        ui_state = getattr(self, "mesh_editor_ui_state", None)
        if ui_state is not None and ui_state.session_id:
            return bool(
                ui_state.validation_revision is not None
                and ui_state.validation_revision == ui_state.geometry_revision
            )
        revision = self._standalone_session_revision()
        controller = self.standalone_controller
        session_id = str(getattr(controller, "active_session_id", "") or "")
        state = self._standalone_panel_state("standalone_validation_panel_state")
        legacy_current = (
            revision is not None
            and self.standalone_export_validation_revision == revision
            and self.standalone_last_export_validation_report is not None
        )
        if legacy_current and state.value is not self.standalone_last_export_validation_report:
            return True
        if state.generation > 0:
            return revision is not None and bool(session_id) and state.is_current(
                session_id=session_id,
                revision=revision,
            )
        return legacy_current

    def _standalone_rebuild_report_current(self) -> bool:
        refresh_ui_state = getattr(self, "_refresh_mesh_editor_ui_state", None)
        if callable(refresh_ui_state):
            refresh_ui_state()
        ui_state = getattr(self, "mesh_editor_ui_state", None)
        if ui_state is not None and ui_state.session_id:
            return bool(
                ui_state.rebuild_report_revision is not None
                and ui_state.rebuild_report_revision == ui_state.geometry_revision
            )
        revision = self._standalone_session_revision()
        controller = self.standalone_controller
        session_id = str(getattr(controller, "active_session_id", "") or "")
        state = self._standalone_panel_state("standalone_rebuild_panel_state")
        if state.generation > 0:
            return revision is not None and bool(session_id) and state.is_current(
                session_id=session_id,
                revision=revision,
            )
        return (
            revision is not None
            and self.standalone_rebuild_report_revision == revision
            and self.standalone_last_rebuild_report is not None
        )

    def _publish_standalone_rebuild_failure_state(self, code: str, message: str) -> None:
        from cdmw.domain.mesh.panel_state import MeshPanelStatus

        state = self._standalone_panel_state("standalone_rebuild_panel_state")
        revision = self.standalone_rebuild_started_revision
        if revision is None or not state.matches_request(
            session_id=self.standalone_rebuild_started_session_id,
            revision=revision,
            generation=self.standalone_rebuild_started_generation,
        ) or state.status is not MeshPanelStatus.PENDING:
            return
        self._publish_standalone_panel_state(
            "standalone_rebuild_panel_state",
            "update_rebuild_report_state",
            "update_rebuild_report",
            state.publish_error(error_code=code, message=message),
        )
    def _standalone_rebuild_allowed(self) -> bool:
        return self._standalone_export_validation_ok() or self._standalone_developer_rebuild_override_allowed()
    def _standalone_developer_rebuild_override_enabled(self) -> bool:
        return read_bool_setting(self.settings, "mesh_editor/developer_mode", False) and read_bool_setting(
            self.settings,
            "mesh_editor/developer_rebuild_override",
            False,
        )
    def _standalone_developer_rebuild_override_reason(self) -> str:
        reason = str(self.settings.value("mesh_editor/developer_rebuild_override_reason", "") or "").strip()
        return reason or "Developer-mode unsafe rebuild override."
    def _standalone_developer_rebuild_override_allowed(self) -> bool:
        if not self._standalone_developer_rebuild_override_enabled() or not self._standalone_export_validation_current():
            return False
        blockers = tuple(getattr(self.standalone_last_export_validation_report, "blockers", ()) or ())
        return bool(blockers) and all(
            str(getattr(issue, "code", "") or "").strip() in _tab.DEVELOPER_OVERRIDABLE_REBUILD_BLOCKERS
            for issue in blockers
        )
    def _set_save_rebuild_report_button_enabled(self, enabled: bool) -> None:
        button = getattr(self.standalone_workspace, "save_rebuild_report_button", None)
        if button is not None:
            button.setEnabled(bool(enabled))
    def _save_standalone_rebuild_report_requested(self) -> None:
        report = self.standalone_last_rebuild_report
        if report is None:
            self.status_message_requested.emit("Run a rebuild report before saving it.", True)
            return
        default_name = f"{Path(self.standalone_mesh_label or 'mesh').stem or 'mesh'}_rebuild_report.json"
        target, _selected_filter = _tab.QFileDialog.getSaveFileName(
            self,
            "Save Rebuild Report",
            default_name,
            "JSON files (*.json);;All files (*)",
        )
        if not target:
            return
        if self.standalone_report_write_thread is not None:
            self.status_message_requested.emit("Wait for the current report save to finish.", True)
            return
        self.standalone_report_write_request_id += 1
        request_id = self.standalone_report_write_request_id
        report_snapshot = dict(report) if isinstance(report, Mapping) else report
        worker = _tab.MeshReportWriteWorker(
            request_id,
            target,
            report_snapshot,
            serializer=_rebuild_report_json_payload,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(self._handle_standalone_report_write_completed)
        worker.error.connect(self._handle_standalone_report_write_error)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(
            lambda target_thread=thread, target_worker=worker: self._cleanup_standalone_report_write_worker(
                target_thread,
                target_worker,
            )
        )
        self.standalone_report_write_thread = thread
        self.standalone_report_write_worker = worker
        self.status_message_requested.emit("Saving rebuild report in the background...", False)
        thread.start(QThread.LowPriority)
    def _handle_standalone_report_write_completed(self, request_id: int, result: object) -> None:
        if int(request_id) == int(self.standalone_report_write_request_id):
            self.status_message_requested.emit(f"Rebuild report saved: {result}", False)
    def _handle_standalone_report_write_error(self, request_id: int, message: str) -> None:
        if int(request_id) == int(self.standalone_report_write_request_id):
            self.status_message_requested.emit(f"Rebuild report save failed: {message}", True)
    def _cleanup_standalone_report_write_worker(
        self,
        thread: QThread,
        worker: _tab.MeshReportWriteWorker,
    ) -> None:
        if self.standalone_report_write_thread is thread:
            self.standalone_report_write_thread = None
        if self.standalone_report_write_worker is worker:
            self.standalone_report_write_worker = None
    def _cancel_standalone_report_write_worker(self) -> None:
        self.standalone_report_write_request_id += 1
        if self.standalone_report_write_worker is not None:
            self.standalone_report_write_worker.stop()
    def _save_standalone_rebuild_report(self, path: Path | str) -> Path:
        report = self.standalone_last_rebuild_report
        if report is None:
            raise RuntimeError("no rebuild report is available")
        target = Path(path)
        _tab.atomic_write_text(target, json.dumps(_rebuild_report_json_payload(report), indent=2) + "\n")
        return target
    def _start_standalone_native_preview_requested(self) -> None:
        if not self.has_active_standalone_session():
            self.status_message_requested.emit("Open a mesh session before starting Preview.", True)
            return
        if self.start_standalone_native_preview_async():
            self.status_message_requested.emit("preview package preparation started.", False)
