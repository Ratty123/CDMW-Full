from __future__ import annotations

import dataclasses
from enum import IntEnum
from pathlib import Path, PurePosixPath
from typing import List, Optional, Sequence

from PySide6.QtCore import Qt, QThread, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTreeWidgetItem,
    QVBoxLayout,
)

from cdmw.constants import APP_TITLE
from cdmw.models import ArchiveEntry
from cdmw.services.replace_assistant_service import (
    ReplaceAssistantArchiveIndex,
    match_replace_assistant_item_to_archive_entry,
    match_replace_assistant_item_to_local_original,
    match_replace_assistant_original,
)
from cdmw.models import MatchedOriginalTexture, ReplaceAssistantItem, TextureEditorSourceBinding
from cdmw.ui.replace_assistant.workers import ReplaceAssistantAutoMatchWorker, ReplaceAssistantImportWorker
from cdmw.ui.texture_workflow.job import _source_key


class QueueWorkerEvent(IntEnum):
    STAGE = 0
    PROGRESS = 1
    COMPLETE = 2
    ERROR = 3


class ReplaceAssistantQueueMixin:
    def import_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Import edited PNG or DDS files",
            self.base_dir.as_posix(),
            "Images (*.png *.dds);;All files (*.*)",
        )
        if not paths:
            return
        self._add_sources(paths)

    def import_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Import a folder of edited textures", self.base_dir.as_posix())
        if not folder:
            return
        self._add_sources([folder], replace_queue=self.workspace is not None, folder=Path(folder))

    def reload_import_folder(self) -> None:
        if self.last_import_folder is not None:
            self._add_sources([self.last_import_folder], replace_queue=True, folder=self.last_import_folder)

    def cancel_source_import(self) -> None:
        self._active_import_request = None
        if self.import_worker is not None:
            self.import_worker.stop()
        self.status_label.setText("Texture import cancelled. The previous batch is unchanged.")
        self._update_controls()

    def import_external_sources(self, paths: Sequence[str | Path], *, select_path: Optional[str | Path] = None) -> None:
        self._add_sources(paths, select_path=select_path)

    def _add_sources(self, paths: Sequence[str | Path], *, select_path: Optional[str | Path] = None,
                     replace_queue: bool = False, folder: Optional[Path] = None) -> None:
        if self.is_busy() or self.external_busy or self._shutting_down:
            return
        if self.workspace is not None:
            if not self.workspace.can_change_texture_sources():
                return
            self.workspace._synchronize_texture_job()
            if replace_queue and not self.workspace.confirm_texture_asset_removal(tuple(self.workspace.job.assets)):
                return
        self._import_request_serial += 1
        request = self._import_request_serial
        self._active_import_request = request
        self._import_applied = False
        self._pending_import_replace = replace_queue
        self._pending_import_folder = folder
        self._pending_import_select_path = ""
        if select_path is not None:
            try:
                self._pending_import_select_path = Path(select_path).expanduser().resolve().as_posix().lower()
            except Exception:
                self._pending_import_select_path = str(select_path).strip().lower()
        current_original_root = self._current_original_root_path()
        active_entries = self._matching_archive_entries()
        entries_missing_from_index = bool(active_entries) and not self.archive_index.entries_by_relative_path
        root_changed = self.archive_index_original_root != current_original_root
        archive_index: Optional[ReplaceAssistantArchiveIndex]
        if entries_missing_from_index or root_changed:
            archive_index = None
        else:
            archive_index = self.archive_index
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("Importing...")
        self.status_label.setText("Importing edited files...")
        self.queue_stack.setCurrentWidget(self.queue_tree)
        self.append_log("Importing edited files into Textures > Replace queue...")
        worker = ReplaceAssistantImportWorker(
            paths,
            archive_entries=active_entries,
            original_dds_root=current_original_root,
            archive_index=archive_index,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.stage_message.connect(lambda message: self._import_event_on_ui.emit(request, QueueWorkerEvent.STAGE, message))
        worker.progress.connect(lambda current, total, detail: self._import_event_on_ui.emit(request, QueueWorkerEvent.PROGRESS, (current, total, detail)))
        worker.completed.connect(lambda payload: self._import_event_on_ui.emit(request, QueueWorkerEvent.COMPLETE, payload))
        worker.error.connect(lambda message: self._import_event_on_ui.emit(request, QueueWorkerEvent.ERROR, message))
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._cleanup_import_refs)
        self.import_worker = worker
        self.import_thread = thread
        if self.workspace is not None:
            self.workspace.set_texture_job_busy(True)
        self._update_controls()
        thread.start()

    def _handle_queue_worker_event(self, event: int, payload: object) -> None:
        if event == QueueWorkerEvent.PROGRESS:
            self._handle_import_progress(*payload)
        elif event == QueueWorkerEvent.STAGE:
            self._handle_import_stage(payload)
        elif event == QueueWorkerEvent.COMPLETE:
            self._handle_import_complete(payload)
        elif event == QueueWorkerEvent.ERROR:
            self._handle_import_error(payload)

    def _handle_import_stage(self, message: str) -> None:
        self.status_label.setText(message)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setFormat("Importing...")

    def _handle_import_progress(self, current: int, total: int, detail: str) -> None:
        self.status_label.setText(detail)
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(min(max(current, 0), total))
            self.progress_bar.setFormat(f"{min(max(current, 0), total)} / {total}")
        else:
            self.progress_bar.setRange(0, 0)
            self.progress_bar.setFormat("Importing...")

    def _handle_import_complete(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        self._active_import_request = None
        new_items = payload.get("items", [])
        archive_index = payload.get("archive_index")
        original_dds_root = payload.get("original_dds_root")
        if isinstance(archive_index, ReplaceAssistantArchiveIndex):
            self.archive_index = archive_index
            self.archive_index_original_root = original_dds_root if isinstance(original_dds_root, Path) or original_dds_root is None else None
        if not isinstance(new_items, list) or not new_items:
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(0)
            self.progress_bar.setFormat("Ready")
            self.status_label.setText("No importable PNG or DDS files were found.")
            self.append_log("No importable PNG or DDS files were found.")
            return
        if self.workspace is not None:
            self.workspace.accept_replacement_import(self, new_items, replace_job=self._pending_import_replace)
            self._import_applied = True
            if self._pending_import_folder is not None:
                self.last_import_folder = self._pending_import_folder
            self.progress_bar.setRange(0, 1)
            self.progress_bar.setValue(1)
            self.progress_bar.setFormat("Ready")
            self.status_label.setText("Textures imported. Use Auto-Match to find their originals.")
            return
        existing_paths = {item.source_path.resolve().as_posix().lower() for item in self.items}
        added_count = 0
        for item in new_items:
            if not isinstance(item, ReplaceAssistantItem):
                continue
            resolved = item.source_path.resolve().as_posix().lower()
            if resolved in existing_paths:
                continue
            self.items.append(item)
            if self.workspace is not None:
                self.workspace.job.add_source(item.source_path, self._build_texture_editor_binding(item))
            existing_paths.add(resolved)
            added_count += 1
        self._refresh_queue_tree()
        if self._pending_import_select_path:
            for row_index, item in enumerate(self.items):
                resolved_path = item.source_path.expanduser().resolve().as_posix().lower()
                if resolved_path != self._pending_import_select_path:
                    continue
                row = self.queue_tree.topLevelItem(row_index)
                if row is not None:
                    self.queue_tree.setCurrentItem(row)
                break
        self._pending_import_select_path = ""
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(1)
        self.progress_bar.setFormat("Ready")
        self.status_label.setText(
            f"Imported {added_count:,} edited file(s) into Textures > Replace. Use Auto-Match when you want to search originals."
        )
        self.append_log(
            f"Imported {added_count:,} edited file(s) into Textures > Replace without auto-matching."
        )

    def _handle_import_error(self, message: str) -> None:
        self._pending_import_select_path = ""
        self.append_log(f"ERROR: {message}")
        self.status_label.setText(message)
        self.status_message_requested.emit(message, True)
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("Error")

    def _cleanup_import_refs(self) -> None:
        self.import_thread = None
        self.import_worker = None
        self._active_import_request = None
        if self.workspace is not None:
            self.workspace.set_texture_job_busy(False)
            if self._import_applied and not self._shutting_down:
                self.workspace.prepare_replacement_review()
        self._import_applied = False
        self._update_controls()

    def _cleanup_match_refs(self) -> None:
        self.match_thread = None
        self.match_worker = None
        if self.remote_match_request_id is None:
            self.preview_refresh_suspended = False
        self._update_controls()

    def _cleanup_ui_constraint_refs(self) -> None:
        self.ui_constraint_thread = None
        self.ui_constraint_worker = None
        self._active_ui_constraint_target = ""
        pending_target = self._pending_ui_constraint_target.strip()
        if pending_target and pending_target.casefold() not in self._ui_constraint_warning_cache:
            self._pending_ui_constraint_target = ""
            self._start_ui_constraint_worker(pending_target)

    def _refresh_queue_tree(self) -> None:
        current_item = self.queue_tree.currentItem()
        current_path = current_item.data(0, Qt.UserRole + 1) if current_item is not None else ""
        if self.workspace is not None:
            current_path = self.workspace.job.active_asset_key or current_path
        selected_paths = {
            row.data(0, Qt.UserRole + 1) for row in self.queue_tree.selectedItems()
        }
        resolved_item_paths = [
            self.workspace.replacement_item_key(item) if self.workspace is not None else _source_key(item.source_path)
            for item in self.items
        ]
        self.queue_tree.blockSignals(True)
        self.queue_tree.setUpdatesEnabled(False)
        self.queue_tree.clear()
        self.queue_stack.setCurrentWidget(self.queue_tree if self.items else self.queue_empty_state)
        current_row: Optional[QTreeWidgetItem] = None
        for index, item in enumerate(self.items):
            original_text = ""
            if item.matched_original is not None:
                if item.matched_original.archive_relative_path:
                    original_text = item.matched_original.archive_relative_path
                elif item.matched_original.original_dds_path is not None:
                    original_text = item.matched_original.original_dds_path.name
            # File names only, so long folders cannot hide which row is which; the tooltips have the paths.
            row = QTreeWidgetItem(
                [
                    item.source_path.name,
                    PurePosixPath(original_text.replace("\\", "/")).name or "Unmatched",
                    item.detected_package_root or (item.matched_original.package_root if item.matched_original else ""),
                    item.source_kind,
                    item.status_detail or item.status,
                ]
            )
            row.setData(0, Qt.UserRole, index)
            row.setData(0, Qt.UserRole + 1, resolved_item_paths[index])
            if self.workspace is not None:
                included = self.workspace.replacement_item_key(item) in self.workspace.job.selected
                row.setCheckState(0, Qt.Checked if included else Qt.Unchecked)
            row.setToolTip(0, str(item.source_path))
            row.setToolTip(1, original_text or "Unmatched")
            row.setToolTip(4, item.warning or item.status_detail or item.status)
            self.queue_tree.addTopLevelItem(row)
            resolved_path = resolved_item_paths[index]
            if resolved_path in selected_paths:
                row.setSelected(True)
            if resolved_path == current_path:
                current_row = row
        self.queue_tree.setUpdatesEnabled(True)
        self.queue_tree.blockSignals(False)
        if current_row is not None:
            self.queue_tree.setCurrentItem(current_row)
        elif self.queue_tree.topLevelItemCount() and self.queue_tree.currentItem() is None:
            self.queue_tree.setCurrentItem(self.queue_tree.topLevelItem(0))
        elif not self.items and self.workspace is not None:
            self.texture_preview.clear_preview()
        self._update_summary()
        self._update_controls()

    def _handle_queue_inclusion_changed(self, row, column) -> None:
        if self.workspace is None or column != 0:
            return
        index = row.data(0, Qt.UserRole)
        if isinstance(index, int) and 0 <= index < len(self.items):
            self.workspace.set_replacement_item_included(self.items[index], row.checkState(0) == Qt.Checked)

    def _refresh_queue_tree_rows_only(self) -> None:
        row_count = self.queue_tree.topLevelItemCount()
        if row_count != len(self.items):
            self._refresh_queue_tree()
            return
        self.queue_tree.blockSignals(True)
        self.queue_tree.setUpdatesEnabled(False)
        try:
            for index, item in enumerate(self.items):
                row = self.queue_tree.topLevelItem(index)
                if row is None:
                    continue
                original_text = ""
                if item.matched_original is not None:
                    if item.matched_original.archive_relative_path:
                        original_text = item.matched_original.archive_relative_path
                    elif item.matched_original.original_dds_path is not None:
                        original_text = item.matched_original.original_dds_path.name
                row.setText(0, item.detected_relative_path or item.source_path.name)
                row.setText(1, original_text or "Unmatched")
                row.setText(2, item.detected_package_root or (item.matched_original.package_root if item.matched_original else ""))
                row.setText(3, item.source_kind)
                row.setText(4, item.status_detail or item.status)
                row.setData(0, Qt.UserRole, index)
                if self.workspace is not None:
                    included = self.workspace.replacement_item_key(item) in self.workspace.job.selected
                    row.setCheckState(0, Qt.Checked if included else Qt.Unchecked)
                row.setToolTip(0, str(item.source_path))
                row.setToolTip(1, original_text or "Unmatched")
                row.setToolTip(4, item.warning or item.status_detail or item.status)
        finally:
            self.queue_tree.setUpdatesEnabled(True)
            self.queue_tree.blockSignals(False)
        self._update_summary()
        self._update_controls()

    def _selected_item_indices(self) -> List[int]:
        indices: List[int] = []
        for item in self.queue_tree.selectedItems():
            raw = item.data(0, Qt.UserRole)
            if isinstance(raw, int) and 0 <= raw < len(self.items):
                indices.append(raw)
        return indices

    def _selected_items(self) -> List[ReplaceAssistantItem]:
        return [self.items[index] for index in self._selected_item_indices()]

    def _current_item(self) -> Optional[ReplaceAssistantItem]:
        current = self.queue_tree.currentItem()
        if current is None:
            return None
        raw = current.data(0, Qt.UserRole)
        if isinstance(raw, int) and 0 <= raw < len(self.items):
            return self.items[raw]
        return None

    def _handle_selection_changed(self, current: Optional[QTreeWidgetItem], _previous: Optional[QTreeWidgetItem]) -> None:
        self._update_controls()
        if self.preview_refresh_suspended:
            return
        if current is None:
            if self.workspace is not None:
                self.texture_preview.clear_preview()
            return
        raw = current.data(0, Qt.UserRole)
        if not isinstance(raw, int) or raw < 0 or raw >= len(self.items):
            return
        item = self.items[raw]
        self._ensure_ui_constraint_warning(item)
        self._schedule_preview(item)

    def _build_texture_editor_binding(self, item: ReplaceAssistantItem) -> TextureEditorSourceBinding:
        matched = item.matched_original
        package_root = item.detected_package_root or (matched.package_root if matched else "")
        archive_relative_path = matched.archive_relative_path if matched is not None else (item.detected_relative_path or "")
        relative_path = archive_relative_path
        if package_root and archive_relative_path:
            relative_path = str(Path(package_root) / Path(PurePosixPath(archive_relative_path)))
        return TextureEditorSourceBinding(
            launch_origin="replace_assistant",
            display_name=item.source_path.name,
            source_path=str(item.source_path),
            source_identity_path=str(item.source_path),
            relative_path=relative_path,
            package_root=package_root,
            archive_relative_path=archive_relative_path,
            original_dds_path=str(matched.original_dds_path) if matched is not None and matched.original_dds_path is not None else "",
        )

    def _matched_original_from_binding(self, binding: TextureEditorSourceBinding) -> Optional[MatchedOriginalTexture]:
        archive_relative_path = (binding.archive_relative_path or "").strip()
        package_root = (binding.package_root or "").strip()
        relative_path_text = (binding.relative_path or "").strip()
        original_dds_path = Path(binding.original_dds_path).expanduser().resolve() if binding.original_dds_path else None
        if original_dds_path is not None and not original_dds_path.exists():
            original_dds_path = None
        if not archive_relative_path and not relative_path_text and original_dds_path is None:
            return None
        if not relative_path_text and package_root and archive_relative_path:
            relative_path_text = str(Path(package_root) / Path(PurePosixPath(archive_relative_path)))
        if relative_path_text:
            loose_relative = Path(PurePosixPath(relative_path_text))
        elif package_root and archive_relative_path:
            loose_relative = Path(package_root) / Path(PurePosixPath(archive_relative_path))
        elif original_dds_path is not None:
            loose_relative = Path(original_dds_path.name)
        else:
            return None
        return MatchedOriginalTexture(
            package_root=package_root,
            archive_relative_path=archive_relative_path or PurePosixPath(loose_relative.as_posix()).as_posix(),
            loose_relative_path=Path(loose_relative),
            original_dds_path=original_dds_path,
            archive_entry=None,
            match_reason="preserved from Textures binding",
        )

    def open_current_item_in_texture_editor(self) -> None:
        item = self._current_item()
        if item is None:
            self.status_label.setText("Select one imported file first.")
            return
        if self.workspace is not None:
            self.workspace.open_replacement_item(item)
            return
        self.open_in_texture_editor_requested.emit(str(item.source_path), self._build_texture_editor_binding(item))

    def _apply_editor_export(
        self,
        resolved_output: Path,
        binding: TextureEditorSourceBinding,
        matched_original: Optional[MatchedOriginalTexture],
    ) -> None:
        binding_identity = binding.source_identity_path or binding.source_path
        binding_source = Path(binding_identity).expanduser().resolve() if binding_identity else None
        updated_existing = False
        matched = matched_original
        if binding_source is not None:
            for index, item in enumerate(self.items):
                if item.source_path.expanduser().resolve() != binding_source:
                    continue
                matched = item.matched_original or matched_original
                self.items[index] = dataclasses.replace(
                    item,
                    source_path=resolved_output,
                    source_kind=resolved_output.suffix.lower().lstrip("."),
                    detected_relative_path=binding.archive_relative_path or binding.relative_path or item.detected_relative_path,
                    detected_package_root=binding.package_root or item.detected_package_root,
                    matched_original=matched,
                    warning=item.warning,
                    status="matched" if matched is not None else item.status,
                    status_detail="edited in Textures",
                )
                updated_existing = True
                break
        if not updated_existing:
            self.items.append(
                ReplaceAssistantItem(
                    source_path=resolved_output,
                    source_kind=resolved_output.suffix.lower().lstrip("."),
                    detected_relative_path=binding.archive_relative_path or binding.relative_path,
                    detected_package_root=binding.package_root,
                    matched_original=matched,
                    status="matched" if matched is not None else "pending",
                    status_detail="edited in Textures",
                )
            )
            self._refresh_queue_tree()
            self.status_label.setText(f"Added Textures export: {resolved_output.name}")
            self.append_log(f"Textures export added to Textures > Replace: {resolved_output}")
            return
        self._refresh_queue_tree()
        for row_index, item in enumerate(self.items):
            if item.source_path.expanduser().resolve() != resolved_output:
                continue
            row = self.queue_tree.topLevelItem(row_index)
            if row is not None:
                self.queue_tree.setCurrentItem(row)
            break
        self.status_label.setText(f"Updated Textures > Replace item from Textures: {resolved_output.name}")
        self.append_log(f"Textures export applied to Textures > Replace: {resolved_output}")

    def accept_editor_export_prepared(
        self,
        exported_png_path: Path,
        binding: TextureEditorSourceBinding,
        matched_original: Optional[MatchedOriginalTexture],
    ) -> None:
        resolved_output = exported_png_path.expanduser().resolve()
        if not resolved_output.exists():
            self.status_label.setText(f"Textures export not found: {resolved_output}")
            return
        self._apply_editor_export(resolved_output, binding, matched_original)

    def accept_editor_export(self, exported_png_path: Path, binding: TextureEditorSourceBinding) -> None:
        resolved_output = exported_png_path.expanduser().resolve()
        if not resolved_output.exists():
            self.status_label.setText(f"Textures export not found: {resolved_output}")
            return
        matched_original = self._matched_original_from_binding(binding)
        self._apply_editor_export(resolved_output, binding, matched_original)

    def auto_match_all_items(self, *, refresh_preview: bool = True) -> None:
        if self.is_busy() or self.external_busy or self._shutting_down or not self.items:
            return
        if self._combo_value(self.match_source_combo) == "local":
            original_root = self._current_original_root_path()
            if original_root is None or not original_root.is_dir():
                self.status_label.setText("Choose a folder containing original DDS files before Auto-Match.")
                return
        elif not self._archive_original_source_ready():
            self.status_label.setText("Load the game archives in Archives before Auto-Match.")
            return
        if self.preview_worker is not None:
            self.preview_worker.stop()
        self.preview_refresh_suspended = True
        self.pending_preview_item = None
        self.preview_request_id += 1
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("Matching...")
        self.status_label.setText("Auto-matching edited files...")
        self.append_log("Auto-matching edited files against archive/original DDS paths...")
        try:
            current_original_root = self._current_original_root_path()
            active_entries = self._matching_archive_entries()
            root_changed = self.archive_index_original_root != current_original_root
            entries_missing = bool(active_entries) and not self.archive_index.entries_by_relative_path
            # An explicit retry also sees originals added to the same local folder.
            active_index = None if current_original_root is not None or root_changed or entries_missing else self.archive_index
            worker = ReplaceAssistantAutoMatchWorker(
                self.items,
                archive_entries=active_entries,
                original_dds_root=current_original_root,
                archive_index=active_index,
            )
            thread = QThread(self)
            worker.moveToThread(thread)
            thread.started.connect(worker.run)
            self._auto_match_refresh_preview = refresh_preview
            worker.stage_message.connect(lambda message: self._match_event_on_ui.emit(QueueWorkerEvent.STAGE, message))
            worker.progress.connect(lambda current, total, detail: self._match_event_on_ui.emit(QueueWorkerEvent.PROGRESS, (current, total, detail)))
            worker.completed.connect(lambda payload: self._match_event_on_ui.emit(QueueWorkerEvent.COMPLETE, payload))
            worker.error.connect(lambda message: self._match_event_on_ui.emit(QueueWorkerEvent.ERROR, message))
            worker.finished.connect(thread.quit)
            from cdmw.workers.thread_lifetime import release_worker_after_thread
            release_worker_after_thread(thread, worker)
            thread.finished.connect(thread.deleteLater)
            thread.finished.connect(self._cleanup_match_refs)
            self.match_worker = worker
            self.match_thread = thread
            self._update_controls()
            thread.start()
        except Exception as exc:
            self.preview_refresh_suspended = False
            self._handle_import_error(str(exc))

    def _prompt_resolve_ambiguous_items(self, indices: Sequence[int]) -> None:
        ambiguous_indices = [index for index in indices if 0 <= index < len(self.items)]
        if not ambiguous_indices:
            return
        count = len(ambiguous_indices)
        box = QMessageBox(self)
        box.setWindowTitle("Choose Original DDS")
        box.setIcon(QMessageBox.Question)
        if count == 1:
            item = self.items[ambiguous_indices[0]]
            box.setText("Multiple possible original DDS files were found for this edited file.")
            box.setInformativeText(
                f"{item.source_path.name}\n\n"
                "The imported file does not contain a unique path match, so you need to choose the correct original DDS."
            )
        else:
            box.setText(f"{count:,} imported file(s) matched multiple possible original DDS files.")
            box.setInformativeText(
                "These files do not contain a unique path match, so you need to choose the correct original DDS for each one."
            )
        choose_button = box.addButton("Choose Now", QMessageBox.AcceptRole)
        later_button = box.addButton("Later", QMessageBox.RejectRole)
        box.setDefaultButton(choose_button)
        box.exec()
        if box.clickedButton() != choose_button:
            return
        current_tree_item = self.queue_tree.currentItem()
        current_source_key = str(current_tree_item.data(0, Qt.UserRole) or "") if current_tree_item is not None else ""
        changed = False
        for index in ambiguous_indices:
            if not (0 <= index < len(self.items)):
                continue
            item = self.items[index]
            if self._combo_value(self.match_source_combo) == "local":
                if not self._choose_local_original(item):
                    break
            elif self._catalogue_archive_ready():
                if not self._choose_catalogue_archive_original(item):
                    break
            else:
                entry = self._pick_archive_original(item)
                if entry is None:
                    break
                match_replace_assistant_item_to_archive_entry(item, entry)
            changed = True
        if not changed:
            return
        self._refresh_queue_tree()
        if current_source_key:
            for row in range(self.queue_tree.topLevelItemCount()):
                row_item = self.queue_tree.topLevelItem(row)
                if row_item is None:
                    continue
                if str(row_item.data(0, Qt.UserRole) or "") == current_source_key:
                    self.queue_tree.setCurrentItem(row_item)
                    break
        matched_count = sum(1 for item in self.items if item.status == "matched")
        unresolved_count = sum(1 for item in self.items if item.status == "unresolved")
        self.status_label.setText(
            f"Auto-match complete. Matched {matched_count:,} item(s), unresolved {unresolved_count:,}."
        )
        self.append_log(
            f"Ambiguous match review updated. Matched {matched_count:,} item(s), unresolved {unresolved_count:,}."
        )

    def _handle_auto_match_complete(self, payload: object, refresh_preview: bool) -> None:
        if not isinstance(payload, dict):
            return
        updated_items = payload.get("items", [])
        archive_index = payload.get("archive_index")
        original_dds_root = payload.get("original_dds_root")
        if isinstance(archive_index, ReplaceAssistantArchiveIndex):
            self.archive_index = archive_index
            self.archive_index_original_root = (
                original_dds_root if isinstance(original_dds_root, Path) or original_dds_root is None else None
            )
        if isinstance(updated_items, list):
            self.items = [item for item in updated_items if isinstance(item, ReplaceAssistantItem)]
        self._refresh_queue_tree_rows_only()
        if self._start_catalogue_auto_match(refresh_preview=refresh_preview):
            return
        self._finalize_auto_match(refresh_preview=refresh_preview, prompt_ambiguous=True)

    def _finalize_auto_match(self, *, refresh_preview: bool, prompt_ambiguous: bool) -> None:
        self._refresh_queue_tree_rows_only()
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(1)
        self.progress_bar.setFormat("Ready")
        matched_count = sum(1 for item in self.items if item.status == "matched")
        unresolved_count = sum(1 for item in self.items if item.status == "unresolved")
        self.status_label.setText(
            f"Auto-match complete. Matched {matched_count:,} item(s), unresolved {unresolved_count:,}."
        )
        self.append_log(
            f"Auto-match complete. Matched {matched_count:,} item(s), unresolved {unresolved_count:,}."
        )
        ambiguous_indices = [
            index
            for index, item in enumerate(self.items)
            if item.status == "unresolved" and item.status_detail.startswith("ambiguous")
        ]
        if prompt_ambiguous and ambiguous_indices:
            self._prompt_resolve_ambiguous_items(ambiguous_indices)
        if self.workspace is not None:
            self.workspace.synchronize_replacement_matches(self)
        self.preview_refresh_suspended = False
        if refresh_preview:
            current_item = self._current_item()
            if current_item is not None:
                combined_warning = self._combined_item_warning(current_item)
                self.preview_title_label.setText(current_item.source_path.name)
                if self.workspace is None:
                    self.preview_meta_label.setText("Auto-match complete. Click the item to refresh preview.")
                self.preview_warning_label.setVisible(bool(combined_warning))
                self.preview_warning_label.setText(combined_warning)
                self._set_preview_details_text(current_item)

    def choose_local_original_for_selected(self) -> None:
        indices = self._selected_item_indices()
        if len(indices) != 1:
            return
        if not self._choose_local_original(self.items[indices[0]]):
            return
        if self.workspace is not None:
            self.workspace.synchronize_replacement_matches(self)
        self._refresh_queue_tree()
        self._handle_selection_changed(self.queue_tree.currentItem(), None)

    def _choose_local_original(self, item: ReplaceAssistantItem) -> bool:
        original_path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose original DDS",
            self.originals_folder_edit.text().strip() or self.base_dir.as_posix(),
            "DDS files (*.dds);;All files (*.*)",
        )
        if not original_path:
            return False
        try:
            original_root_text = self.originals_folder_edit.text().strip()
            original_root = Path(original_root_text).expanduser() if original_root_text else None
            match_replace_assistant_item_to_local_original(
                item,
                Path(original_path),
                original_dds_root=original_root,
            )
        except Exception as exc:
            QMessageBox.warning(self, APP_TITLE, str(exc))
            return False
        return True

    def choose_archive_original_for_selected(self) -> None:
        indices = self._selected_item_indices()
        if len(indices) != 1:
            return
        item = self.items[indices[0]]
        if self._catalogue_archive_ready():
            if not self._choose_catalogue_archive_original(item):
                return
        else:
            entry = self._pick_archive_original(item)
            if entry is None:
                return
            match_replace_assistant_item_to_archive_entry(item, entry)
        if self.workspace is not None:
            self.workspace.synchronize_replacement_matches(self)
        self._refresh_queue_tree()
        self._handle_selection_changed(self.queue_tree.currentItem(), None)

    def remove_selected_items(self) -> None:
        if self.workspace is not None:
            if not self.is_busy():
                self.workspace.remove_texture_assets([self.workspace.replacement_item_key(item)
                                                      for item in self._selected_items()])
            return
        indices = sorted(set(self._selected_item_indices()), reverse=True)
        if not indices:
            return
        for index in indices:
            self.items.pop(index)
        self._refresh_queue_tree()
        self.append_log(f"Removed {len(indices):,} item(s) from Textures > Replace.")

    def clear_all_items(self) -> None:
        if self.workspace is not None:
            if not self.is_busy():
                self.workspace.remove_texture_assets(tuple(self.workspace.job.assets))
            return
        if not self.items:
            return
        self.items.clear()
        self.last_built_output_root = None
        self.queue_tree.clear()
        self.queue_stack.setCurrentWidget(self.queue_empty_state)
        if self.workspace is None:
            self.preview_label.clear_preview("Select a file to preview it here.")
        self.preview_title_label.setText("Select an imported file")
        self.preview_meta_label.setText("Select a file to preview it here.")
        self.preview_warning_label.setVisible(False)
        self.preview_details_edit.clear()
        self._update_summary()
        self._update_controls()

    def _pick_archive_original(self, item: ReplaceAssistantItem) -> Optional[ArchiveEntry]:
        archive_entries = [entry for entry in (self.archive_entries or self.get_archive_entries()) if entry.extension == ".dds"]
        if not archive_entries:
            QMessageBox.information(self, APP_TITLE, "No archive DDS entries are currently loaded.")
            return None

        dialog = QDialog(self)
        dialog.setObjectName("layout_cdmw_ui_replace_assistant_queue__pick_archive_original_dialog")
        dialog.setWindowTitle("Choose archive original DDS")
        dialog.resize(900, 620)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        hint_label = QLabel(
            "Filter the loaded archive DDS entries, then choose the original that matches the edited texture."
        )
        hint_label.setWordWrap(True)
        layout.addWidget(hint_label)

        filter_edit = QLineEdit(item.source_path.stem)
        filter_edit.setPlaceholderText("Filter by basename or relative path...")
        layout.addWidget(filter_edit)

        results_list = QListWidget()
        results_list.setSelectionMode(QAbstractItemView.SingleSelection)
        layout.addWidget(results_list, stretch=1)

        button_row = QHBoxLayout()
        choose_button = QPushButton("Choose")
        cancel_button = QPushButton("Cancel")
        button_row.addStretch(1)
        button_row.addWidget(choose_button)
        button_row.addWidget(cancel_button)
        layout.addLayout(button_row)

        indexed_entries = [(entry, entry.basename.lower(), entry.path.lower()) for entry in archive_entries]

        def populate_results(filter_text: Optional[str] = None) -> None:
            needle = (filter_edit.text() if filter_text is None else filter_text).strip().lower()
            ranked: List[ArchiveEntry]
            if needle:
                basename_matches: List[ArchiveEntry] = []
                path_matches: List[ArchiveEntry] = []
                for entry, base_lower, path_lower in indexed_entries:
                    if needle in base_lower:
                        basename_matches.append(entry)
                        if len(basename_matches) >= 500:
                            break
                    elif needle in path_lower and len(basename_matches) + len(path_matches) < 500:
                        path_matches.append(entry)
                ranked = (basename_matches + path_matches)[:500]
            else:
                ranked = [entry for entry, _b, _p in indexed_entries[:500]]
            results_list.setUpdatesEnabled(False)
            try:
                results_list.clear()
                for entry in ranked:
                    list_item = QListWidgetItem(f"{entry.package_label} | {entry.path}")
                    list_item.setData(Qt.UserRole, entry)
                    results_list.addItem(list_item)
                if results_list.count():
                    results_list.setCurrentRow(0)
            finally:
                results_list.setUpdatesEnabled(True)
            choose_button.setEnabled(results_list.currentItem() is not None)

        filter_timer = QTimer(dialog)
        filter_timer.setSingleShot(True)
        filter_timer.setInterval(150)
        filter_timer.timeout.connect(populate_results)
        interactive_edit = [False]

        def on_filter_edited(_text: str) -> None:
            interactive_edit[0] = True
            filter_timer.start()

        def on_filter_changed(text: str) -> None:
            if interactive_edit[0]:
                interactive_edit[0] = False
                return
            filter_timer.stop()
            populate_results(text)

        def flush_filter() -> None:
            if filter_timer.isActive():
                filter_timer.stop()
                populate_results()

        def accept_current() -> None:
            flush_filter()
            if results_list.currentItem() is not None:
                dialog.accept()

        filter_edit.textEdited.connect(on_filter_edited)
        filter_edit.textChanged.connect(on_filter_changed)
        filter_edit.returnPressed.connect(flush_filter)
        results_list.itemSelectionChanged.connect(lambda: choose_button.setEnabled(results_list.currentItem() is not None))
        results_list.itemDoubleClicked.connect(lambda _item: accept_current())
        choose_button.clicked.connect(accept_current)
        cancel_button.clicked.connect(dialog.reject)

        populate_results(filter_edit.text())
        filter_edit.selectAll()
        filter_edit.setFocus()
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        current_item = results_list.currentItem()
        selected = current_item.data(Qt.UserRole) if current_item is not None else None
        return selected if isinstance(selected, ArchiveEntry) else None
