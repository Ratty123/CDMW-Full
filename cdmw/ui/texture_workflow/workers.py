"""Texture workflow scan/build worker orchestration."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, List, Sequence

from PySide6.QtCore import QThread, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox

from cdmw.constants import UPSCALE_BACKEND_NONE
from cdmw.services.texture_job_service import staged_texture_originals
from cdmw.services.texture_workflow_service import get_registered_texture_classification
from cdmw.services.texture_workflow_service import collect_dds_files
from cdmw.services.texture_workflow_service import build_texture_processing_plan
from cdmw.services.texture_workflow_service import build_texture_policy_preview_payload
from cdmw.services.texture_workflow_service import normalize_config, validate_backend_runtime_requirements
from cdmw.models import AppConfig, RunSummary
from cdmw.ui.policy_preview_dialog import TexturePolicyPreviewDialog
from cdmw.workers.texture_workers import BuildWorker, DdsToPngWorker, ScanWorker


UNKNOWN_TEXTURES_TITLE = "Texture Type Not Known"
FOLDER_NEEDED_TITLE = "Folder Needed"


def _plan_texture_job(config: AppConfig, originals: Path):
    normalized = normalize_config(
        replace(config, original_dds_root=str(originals), include_filters=""), validate_backend_runtime=False
    )
    dds_files = collect_dds_files(normalized.original_dds_root, ())
    return normalized, dds_files, build_texture_processing_plan(normalized, dds_files)


class TextureWorkflowWorkerMixin:
    """Texture workflow scan/build workers and progress handlers."""

    def start_scan(self) -> None:
        if self.shell._background_task_active():
            return

        self.shell.set_status_message("Scanning DDS files...")
        self.shell.append_log("Starting scan.")
        self.shell.reset_progress()
        self.shell._activate_tool_widget(self.workflow_tab)

        worker = ScanWorker(self.collect_config())
        thread = QThread(self)
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.log_message.connect(self.shell.append_log)
        worker.result_ready.connect(self._handle_scan_result)
        worker.assets_ready.connect(self._handle_scanned_assets)
        worker.error.connect(self.shell._handle_worker_error)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self.shell._cleanup_worker_refs)

        self.scan_worker = worker
        self.shell.worker_thread = thread
        self.shell.set_busy(True, build_mode=False)
        thread.start()

    def preview_texture_policy(self) -> None:
        if self.shell._background_task_active():
            return

        config = self.collect_config()
        job_inputs = self._ticked_texture_job_inputs()
        if not job_inputs:
            return

        def task(on_log: Callable[[str], None], stop_event=None) -> Dict[str, object]:
            on_log("Building per-texture policy preview...")
            with staged_texture_originals(job_inputs, stop_event=stop_event) as originals:
                normalized, dds_files, processing_plan = _plan_texture_job(config, originals)
                payload = build_texture_policy_preview_payload(
                    normalized,
                    dds_files,
                    processing_plan=processing_plan,
                )
            requires_png_processing = any(entry.requires_png_processing for entry in processing_plan)
            if normalized.upscale_backend != UPSCALE_BACKEND_NONE and requires_png_processing:
                try:
                    validate_backend_runtime_requirements(normalized)
                except Exception as exc:
                    payload["runtime_validation_warning"] = (
                        "Runtime/config validation warning: "
                        + str(exc)
                        + "\nThe semantic policy preview below is still valid, but Start would fail until this is fixed."
                    )
            elif normalized.upscale_backend != UPSCALE_BACKEND_NONE:
                payload["runtime_validation_warning"] = (
                    "Current preset and automatic rules keep every matched DDS out of the PNG/upscale path, "
                    "so backend/runtime validation was intentionally skipped for this preview."
                )
            return payload

        def on_complete(result: object) -> None:
            if not isinstance(result, dict):
                self.shell.set_status_message("Texture policy preview returned an unexpected result.", error=True)
                return
            dialog = TexturePolicyPreviewDialog(theme_key=self.shell.current_theme_key, settings=self.shell.settings, parent=self)
            dialog.set_payload(result)
            self.shell.set_status_message("Texture policy preview is ready.")
            dialog.exec()

        self.shell._run_utility_task(
            status_message="Building texture policy preview...",
            task=task,
            on_complete=on_complete,
            task_accepts_cancel=True,
        )

    def _ticked_texture_job_inputs(self) -> tuple:
        """The textures Start would work on, or nothing after saying why there are none."""

        try:
            job_inputs = self.capture_texture_job_inputs()
        except ValueError as exc:
            self.shell.set_status_message(str(exc), error=True)
            return ()
        if not job_inputs:
            self.shell.set_status_message("Tick at least one texture in the list first.", error=True)
        return job_inputs

    def start_dds_to_png(self) -> None:
        if self.shell._background_task_active():
            return

        config = self.collect_config()
        self.shell.set_status_message("Preparing DDS to PNG conversion...")
        self.shell.append_log("Starting DDS -> PNG conversion.")
        self.shell._set_last_active_operation(
            "texture_conversion",
            mode="dds_to_png",
            original_dds_root=config.original_dds_root,
            png_root=config.png_root,
        )
        if config.upscale_backend == UPSCALE_BACKEND_NONE:
            self.shell.append_log(
                "Warning: DDS-to-PNG conversion is enabled while the upscaling backend is disabled, so Start will convert DDS files to PNG and stop."
            )
        self.shell.reset_progress()
        self.shell._activate_tool_widget(self.workflow_tab)

        try:
            job_inputs = self.capture_texture_job_inputs()
            self.begin_texture_operation("upscale")
        except ValueError as exc:
            self.shell.set_status_message(str(exc), error=True)
            return
        worker = DdsToPngWorker(
            config,
            job_inputs=job_inputs,
            crash_reports_dir=self.shell.crash_reports_dir,
            session_id=self.shell._session_id,
        )
        thread = QThread(self)
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.log_message.connect(self.shell.append_log)
        worker.phase_changed.connect(self._handle_phase_changed)
        worker.phase_progress_changed.connect(self._handle_phase_progress_changed)
        worker.total_found.connect(self._handle_total_found)
        worker.current_file.connect(self._handle_current_file)
        worker.progress.connect(self._handle_progress)
        worker.completed.connect(self._handle_dds_to_png_complete)
        worker.cancelled.connect(self._handle_build_cancelled)
        worker.error.connect(self.shell._handle_worker_error)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self.shell._cleanup_worker_refs)

        self.dds_to_png_worker = worker
        self.shell.worker_thread = thread
        self.shell.set_busy(True, build_mode=True)
        thread.start()

    def start_build(self) -> None:
        if self.shell._background_task_active():
            return

        if not self._ticked_texture_job_inputs() or not self._ask_for_missing_folders():
            return
        config = self.collect_config()
        if config.enable_dds_staging and config.upscale_backend == UPSCALE_BACKEND_NONE:
            self.start_dds_to_png()
            return
        self._last_build_unknown_review_result = None
        if config.upscale_backend != UPSCALE_BACKEND_NONE:
            self._check_unclassified_files_before_build(config)
            return
        self._begin_build_with_config(config)

    def _missing_folders(self) -> list[tuple[str, Callable[[], None]]]:
        """The folders a run writes to that are not set: what to ask for, and its chooser."""

        folders = (
            (self.png_root_edit, "Choose a folder for the PNG files.", self.shell._browse_png_root),
            (self.output_root_edit, "Choose a folder for the finished DDS files.", self.shell._browse_output_root),
        )
        return [(text, browse) for edit, text, browse in folders if not edit.text().strip()]

    def _ask_for_missing_folders(self) -> bool:
        """Let the user choose each folder that is not set. False when one stays empty."""

        while missing := self._missing_folders():
            text, browse = missing[0]
            box = QMessageBox(self)
            box.setWindowTitle(FOLDER_NEEDED_TITLE)
            box.setIcon(QMessageBox.Icon.Information)
            box.setText(text)
            box.setInformativeText("You can change it later under Settings > Paths.")
            choose = box.addButton("Choose Folder...", QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(choose)
            box.exec()
            if box.clickedButton() is not choose:
                return False
            browse()
            if len(self._missing_folders()) == len(missing):
                return False
        return True

    def _begin_build_with_config(self, config: AppConfig) -> None:
        if self.shell._background_task_active():
            return

        self.shell.set_status_message("Preparing build...")
        self.shell.append_log("Starting build.")
        self.shell.reset_progress()
        self.shell._activate_tool_widget(self.workflow_tab)

        try:
            job_inputs = self.capture_texture_job_inputs()
            self.begin_texture_operation("upscale")
        except ValueError as exc:
            self.shell.set_status_message(str(exc), error=True)
            return
        worker = BuildWorker(
            config,
            job_inputs=job_inputs,
            crash_reports_dir=self.shell.crash_reports_dir,
            session_id=self.shell._session_id,
        )
        thread = QThread(self)
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.log_message.connect(self.shell.append_log)
        worker.phase_changed.connect(self._handle_phase_changed)
        worker.phase_progress_changed.connect(self._handle_phase_progress_changed)
        worker.total_found.connect(self._handle_total_found)
        worker.current_file.connect(self._handle_current_file)
        worker.progress.connect(self._handle_progress)
        worker.completed.connect(self._handle_build_complete)
        worker.cancelled.connect(self._handle_build_cancelled)
        worker.error.connect(self.shell._handle_worker_error)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self.shell._cleanup_worker_refs)

        self.build_worker = worker
        self.shell.worker_thread = thread
        self.shell.set_busy(True, build_mode=True)
        thread.start()

    def _begin_build_when_idle(self, config: AppConfig, *, attempt: int = 0) -> None:
        if not self.shell._background_task_active():
            self._begin_build_with_config(config)
            return
        if self.shell.utility_worker is not None and attempt < 100:
            QTimer.singleShot(
                10,
                lambda config=config, attempt=attempt + 1: self._begin_build_when_idle(
                    config,
                    attempt=attempt,
                ),
            )
            return
        self.shell.set_status_message("Build could not start after the pre-run classification check.", error=True)
        self.shell.append_log(
            "ERROR: Build start was blocked after the pre-run classification check did not fully release its worker state."
        )

    def _open_classification_review_for_paths(self, paths: Sequence[str]) -> None:
        path_list = [str(path).strip() for path in paths if str(path).strip()]
        self.shell._activate_tool_widget(self.shell.research_tab)
        if not path_list:
            self.shell.set_status_message(
                "Build paused so you can review DDS files that still need a saved local classification in Asset Research > Review Texture Types."
            )
            return
        self.shell.research_tab.focus_classification_review_for_paths(
            path_list,
            include_classified=True,
            refresh_if_needed=not bool(getattr(self.shell.research_tab, "research_payload", {})),
        )
        self.shell.set_status_message(
            f"Build paused so you can review/save classification for {len(path_list):,} DDS file(s) in Asset Research > Review Texture Types."
        )

    def _review_reference_in_text_search(self, source_path: str, highlight_query: str) -> None:
        normalized_path = source_path.strip().replace("\\", "/").strip("/")
        query = highlight_query.strip()
        if not normalized_path or not query:
            self.shell.set_status_message("The selected reference row is missing its source path or highlight query.", error=True)
            return
        from cdmw.domain.archives.catalogue import ArchiveLookupKind
        from cdmw.ui.archive_browser.remote_entry_lookup import (
            RemoteLookupOutcome,
            compatibility_entries,
            lookup_requests,
            normalized_lookup_path,
            start_live_catalogue_lookup,
        )

        def found(outcome: RemoteLookupOutcome) -> None:
            matches = [
                dto for dto in outcome.entries
                if normalized_lookup_path(dto.path) == normalized_lookup_path(normalized_path)
            ]
            if not matches:
                self.shell.set_status_message(
                    f"Could not find the archive text entry for {normalized_path}. Refresh archives and try again.",
                    error=True,
                )
                return
            entry = compatibility_entries(
                self.archive, (next((dto for dto in matches if dto.is_active_override), matches[0]),)
            )[0]
            if self.shell.text_search_tab.review_archive_entry(entry, highlight_query=query):
                self.shell._activate_tool_widget(self.shell.text_search_tab)

        session = getattr(getattr(self.archive, "archive_remote_bridge", None), "current_session", None)
        start_live_catalogue_lookup(
            self,
            "_reference_review_lookup",
            lookup_requests(getattr(session, "session_id", ""), ArchiveLookupKind.EXACT_PATHS, (normalized_path,)),
            on_done=found,
            on_error=lambda message: self.shell.set_status_message(message, error=True),
        )

    def _check_unclassified_files_before_build(self, config: AppConfig) -> None:
        job_inputs = self._ticked_texture_job_inputs()
        if not job_inputs:
            return

        def task(on_log: Callable[[str], None], stop_event=None) -> Dict[str, object]:
            with staged_texture_originals(job_inputs, stop_event=stop_event) as originals:
                normalized, dds_files, processing_plan = _plan_texture_job(config, originals)
            unknown_entries = [
                entry
                for entry in processing_plan
                if entry.decision.texture_type == "unknown"
                and get_registered_texture_classification(entry.relative_path.as_posix()) is None
            ]
            unknown_paths = [entry.relative_path.as_posix() for entry in unknown_entries]
            processed_unknowns = sum(1 for entry in unknown_entries if entry.requires_png_processing)
            preserved_unknowns = len(unknown_entries) - processed_unknowns
            example_names: List[str] = []
            seen_examples: set[str] = set()
            for rel_path in unknown_paths:
                basename = PurePosixPath(rel_path).name
                if basename.casefold() in seen_examples:
                    continue
                seen_examples.add(basename.casefold())
                example_names.append(basename)
                if len(example_names) >= 6:
                    break
            on_log(
                f"Pre-run classification check: {len(unknown_entries):,} matched DDS file(s) are still unclassified."
            )
            return {
                "total_files": len(dds_files),
                "unknown_total": len(unknown_entries),
                "processed_unknowns": processed_unknowns,
                "preserved_unknowns": preserved_unknowns,
                "unknown_paths": unknown_paths,
                "example_names": example_names,
            }

        def on_complete(result: object) -> None:
            payload = result if isinstance(result, dict) else {}
            unknown_total = int(payload.get("unknown_total", 0) or 0)
            if unknown_total <= 0:
                QTimer.singleShot(0, lambda config=config: self._begin_build_when_idle(config))
                return

            processed_unknowns = int(payload.get("processed_unknowns", 0) or 0)
            preserved_unknowns = int(payload.get("preserved_unknowns", 0) or 0)
            example_names = [
                str(item) for item in payload.get("example_names", [])
                if str(item).strip()
            ]

            box = QMessageBox(self)
            box.setWindowTitle(UNKNOWN_TEXTURES_TITLE)
            box.setIcon(QMessageBox.Question)
            box.setText(f"CDMW does not know the texture type of {unknown_total:,} ticked file(s).")
            if processed_unknowns <= 0:
                detail_lines = ["With the current settings they are left unchanged."]
            elif preserved_unknowns <= 0:
                detail_lines = ["With the current settings they are enlarged like the others."]
            else:
                detail_lines = [
                    f"With the current settings {processed_unknowns:,} are enlarged like the others and "
                    f"{preserved_unknowns:,} are left unchanged."
                ]
            detail_lines.append("You can continue, or first say what they are in Asset Research.")
            if example_names:
                detail_lines.extend(
                    [
                        "",
                        "Examples:",
                        ", ".join(example_names[:5]),
                    ]
                )
            box.setInformativeText("\n".join(detail_lines))
            review_button = box.addButton("Choose Their Types", QMessageBox.ActionRole)
            continue_button = box.addButton("Continue Anyway", QMessageBox.AcceptRole)
            box.addButton(QMessageBox.Cancel)
            box.setDefaultButton(review_button)
            box.exec()

            clicked = box.clickedButton()
            if clicked == review_button:
                unknown_paths = [
                    str(path) for path in payload.get("unknown_paths", [])
                    if str(path).strip()
                ]
                self.shell.append_log(
                    f"Build paused so Asset Research > Review Texture Types can focus on {len(unknown_paths):,} unclassified DDS file(s)."
                )
                QTimer.singleShot(0, lambda paths=unknown_paths: self._open_classification_review_for_paths(paths))
                return
            if clicked != continue_button:
                self.shell.set_status_message("Build cancelled before start.")
                return

            self._last_build_unknown_review_result = payload
            self.shell.append_log(
                f"Continuing build with {unknown_total:,} unclassified DDS file(s)."
            )
            QTimer.singleShot(0, lambda config=config: self._begin_build_when_idle(config))

        self.shell._run_utility_task(
            status_message="Checking what kind of texture each file is...",
            task=task,
            on_complete=on_complete,
            task_accepts_cancel=True,
        )

    def stop_build(self) -> None:
        active_worker = self.build_worker or self.dds_to_png_worker or self.shell.utility_worker
        if active_worker is None:
            request_id = getattr(self.archive, "_archive_remote_export_request_id", None)
            cancel_remote_export = getattr(self.archive, "_cancel_remote_archive_export", None)
            if request_id is not None and callable(cancel_remote_export):
                cancel_remote_export()
                self.shell.set_status_message("Stop requested. Waiting for the archive export to exit cleanly...")
                self.shell.append_log("Archive export stop requested by user.")
                self.archive._set_archive_load_progress(
                    "Stop requested. Waiting for the archive export to exit cleanly...",
                    phase="Stopping",
                )
                self.stop_button.setEnabled(False)
            return
        active_worker.stop()
        self.shell.set_status_message("Stop requested. Waiting for the current task to exit cleanly...")
        self.shell.append_log("Stop requested by user.")
        if self.shell._utility_updates_archive_progress:
            self.shell.append_archive_log("Stop requested by user.")
            self.archive._set_archive_load_progress(
                "Stop requested. Waiting for the current scan to exit cleanly...",
                phase="Stopping",
            )
        self.stop_button.setEnabled(False)

    def open_output_folder(self) -> None:
        raw = self.output_root_edit.text().strip()
        if not raw:
            self.shell.set_status_message("Output root is empty.", error=True)
            return

        path = Path(raw).expanduser()
        if not path.exists():
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                self.shell.set_status_message(f"Could not create output root: {exc}", error=True)
                return

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))

    def _handle_scan_result(self, total: int) -> None:
        self._texture_workflow_total_files = int(total)
        self.shell.ui_localizer.set_number_text(self.total_files_value, total)
        self.progress_bar.setRange(0, max(total, 1))
        self.progress_bar.setValue(0)
        self.current_file_value.setText("Ready to start")
        self.archive._dashboard_last_result_text = f"Texture scan complete: {total:,} DDS file(s) found."
        self.shell.set_status_message(f"Scan complete. Found {total} DDS files.")

    def _handle_total_found(self, total: int) -> None:
        self._texture_workflow_total_files = int(total)
        self.shell.ui_localizer.set_number_text(self.total_files_value, total)
        self._set_phase_progress(0, total, "0 / {total} DDS files".format(total=total), "DDS files")
        self.shell.set_status_message(f"Found {total} DDS files. Processing...")

    def _handle_phase_changed(self, phase_name: str, detail: str, indeterminate: bool) -> None:
        self.phase_value.setText(phase_name)
        if indeterminate:
            self.phase_progress_value.setText("Working...")
            self.progress_bar.setRange(0, 0)
            self.progress_bar.setFormat("Working...")
        else:
            total = max(
                int(getattr(self, "_texture_workflow_total_files", 0) or 0),
                1,
            )
            self.progress_bar.setRange(0, total)
            self.progress_bar.setFormat("%v / %m")
        self.shell.set_status_message(detail)

    def _handle_phase_progress_changed(self, current: int, total: int, detail: str) -> None:
        units = "Items"
        lowered = detail.lower()
        if "node" in lowered:
            units = "Nodes"
        elif "png" in lowered:
            units = "PNG outputs"
        elif "dds" in lowered:
            units = "DDS files"
        self._set_phase_progress(current, total, detail, units)

    def _handle_current_file(self, current_file: str) -> None:
        self.current_file_value.setText(current_file)

    def _handle_progress(self, processed: int, total: int, converted: int, skipped: int, failed: int) -> None:
        self._texture_workflow_total_files = int(total)
        self._set_phase_progress(processed, total, f"{processed} / {total} DDS files", "DDS files")
        self.shell.ui_localizer.set_number_text(self.converted_value, converted)
        self.shell.ui_localizer.set_number_text(self.skipped_value, skipped)
        self.shell.ui_localizer.set_number_text(self.failed_value, failed)

    def _set_phase_progress(self, current: int, total: int, detail: str, units: str) -> None:
        self.phase_progress_value.setText(detail)
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(min(max(current, 0), total))
            self.progress_bar.setFormat(f"{units}: %v / %m")
        else:
            self.progress_bar.setRange(0, 0)
            self.progress_bar.setFormat(detail or "Working...")

    def _handle_build_complete(self, summary: RunSummary) -> None:
        if not self.finish_texture_operation(summary):
            return
        self._handle_progress(
            summary.converted + summary.skipped + summary.failed,
            summary.total_files,
            summary.converted,
            summary.skipped,
            summary.failed,
        )
        self.current_file_value.setText("Completed")
        if summary.failed:
            self.shell.set_status_message(
                f"Build completed with {summary.failed} failed file(s). Review the log for details.",
                error=True,
            )
        else:
            unknown_total = int(self._last_build_unknown_review_result.get("unknown_total", 0) or 0) if isinstance(self._last_build_unknown_review_result, dict) else 0
            if unknown_total > 0:
                self.shell.set_status_message(
                    f"Build completed. {unknown_total:,} matched DDS file(s) were still unclassified in this run."
                )
            else:
                self.shell.set_status_message("Build completed successfully.")
        self.shell.append_log(
            f"Finished. Converted/planned={summary.converted}, skipped={summary.skipped}, failed={summary.failed}."
        )
        self.archive._dashboard_last_result_text = (
            "Texture build complete: "
            f"{summary.converted:,} converted/planned, {summary.skipped:,} skipped, {summary.failed:,} failed. "
            f"Output: {self.output_root_edit.text().strip() or 'not set'}"
        )
        if isinstance(self._last_build_unknown_review_result, dict):
            unknown_total = int(self._last_build_unknown_review_result.get("unknown_total", 0) or 0)
            processed_unknowns = int(self._last_build_unknown_review_result.get("processed_unknowns", 0) or 0)
            preserved_unknowns = int(self._last_build_unknown_review_result.get("preserved_unknowns", 0) or 0)
            if unknown_total > 0:
                from cdmw.ui.shell.optional_tools import tool_is_listed

                review_hint = "Open Asset Research > Review Texture Types if you want to review them."
                if not tool_is_listed(self.shell, "research"):
                    review_hint = (
                        "To review them, turn on Settings > General > Show Asset Research and open "
                        "Asset Research > Review Texture Types."
                    )
                self.shell.append_log(
                    "Note: "
                    f"{unknown_total:,} matched DDS file(s) were still unclassified in this run. "
                    f"Current-policy estimate before start: {processed_unknowns:,} would be processed and {preserved_unknowns:,} would likely be left unchanged. "
                    f"{review_hint}"
                )
        if summary.log_csv_path:
            self.shell.append_log(f"CSV log saved to {summary.log_csv_path}")
        self.shell._refresh_dashboard()
        self.refresh_compare_list(select_current=True)
        self.shell._activate_tool_widget(self.workflow_tab)
        self._last_build_unknown_review_result = None

    def _handle_dds_to_png_complete(self, summary: RunSummary) -> None:
        if not self.finish_texture_operation(summary):
            return
        self._handle_progress(
            summary.converted + summary.skipped + summary.failed,
            summary.total_files,
            summary.converted,
            summary.skipped,
            summary.failed,
        )
        self.current_file_value.setText("Completed")
        if summary.failed:
            self.shell.set_status_message(
                f"DDS to PNG conversion completed with {summary.failed} failed file(s). Review the log for details.",
                error=True,
            )
        else:
            self.shell.set_status_message("DDS to PNG conversion completed successfully.")
        self.shell.append_log(
            f"Finished DDS -> PNG. Converted/planned={summary.converted}, skipped={summary.skipped}, failed={summary.failed}."
        )
        self.archive._dashboard_last_result_text = (
            "DDS to PNG complete: "
            f"{summary.converted:,} converted/planned, {summary.skipped:,} skipped, {summary.failed:,} failed."
        )
        if summary.log_csv_path:
            self.shell.append_log(f"CSV log saved to {summary.log_csv_path}")
        self.shell._refresh_dashboard()
        self.shell._activate_tool_widget(self.workflow_tab)

    def _handle_build_cancelled(self, message: str) -> None:
        self.shell.set_status_message(message, error=True)
        self.current_file_value.setText("Stopped")
        self.shell.append_log(message)
        self._last_build_unknown_review_result = None


__all__ = ["TextureWorkflowWorkerMixin"]
