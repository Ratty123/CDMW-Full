"""Controller mixins for Text Search UI coordination."""

from __future__ import annotations

from collections import deque
from pathlib import Path, PurePosixPath
from time import strftime
from typing import Dict, List, Optional, Sequence

from PySide6.QtCore import QThread, Qt
from PySide6.QtWidgets import QFileDialog, QTreeWidgetItem

from cdmw.services.text_search_service import (
    DEFAULT_TEXT_SEARCH_EXTENSIONS,
    TextSearchResult,
    TextSearchRunStats,
    saved_text_search_extensions,
)
from cdmw.models import ArchiveEntry
from cdmw.services.active_ui_translation import translate_active_ui_text as tr
from cdmw.services.workspace_layout import workspace_paths
from cdmw.ui.page_header import set_tone
from cdmw.ui.text_search.workers import TextSearchWorker, shutdown_thread as _shutdown_thread

#: The empty results' states (P11 step 6): one sentence and the next step.
SEARCH_READY_TEXT = "Type what to find, then search the game files."
SEARCH_NOT_SCANNED_TEXT = "Scan the game archives in Browse Archives to search their text."
SEARCH_NOTHING_MATCHED_TEXT = "Nothing matched. Try fewer words, or turn off Case sensitive and Regex."
SEARCH_EDIT_BUTTON_TEXT = "Change the Search"
OPEN_BROWSE_COMMAND = "shell.open.archive_browser"


class TextSearchSettingsMixin:
    def _browse_loose_root(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "Choose the Folder to Search", self.loose_root_edit.text() or str(self.base_dir))
        if selected:
            self.loose_root_edit.setText(selected)

    def _browse_export_root(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "Choose the Export Folder",
            self.export_root_edit.text() or str(self.base_dir),
        )
        if selected:
            self.export_root_edit.setText(selected)

    def _handle_source_changed(self) -> None:
        self._apply_source_state()
        self._update_controls()
        self.schedule_settings_save()

    def _refuse_search(self, message: str, *, log: bool = True) -> None:
        """Say above the log, on the page itself, why Search did nothing."""
        set_tone(self.search_progress_label, "warning")
        self.search_progress_label.setText(message)
        self.status_message_requested.emit(message, True)
        if log:
            self.append_log(f"ERROR: {message}")

    def _apply_source_state(self) -> None:
        loose_mode = self.source_combo.currentData() == "loose"
        self.loose_root_label.setVisible(loose_mode)
        self.loose_root_edit.setVisible(loose_mode)
        self.loose_root_browse_button.setVisible(loose_mode)
        self._sync_options_heading()

    def _sync_options_heading(self, *_args: object) -> None:
        """Folded, the heading still says what narrows the search."""

        chosen = []
        if self.source_combo.currentData() == "loose":
            chosen.append(self.source_combo.currentText())
        path_filter = self.path_filter_edit.text().strip()
        if path_filter:
            chosen.append(path_filter)
        extensions = self.extensions_edit.text().strip()
        if extensions and extensions != DEFAULT_TEXT_SEARCH_EXTENSIONS:
            chosen.append(extensions)
        for checkbox in (self.case_sensitive_checkbox, self.regex_checkbox):
            if checkbox.isChecked():
                chosen.append(checkbox.text())
        detail = ", ".join(chosen)
        if len(detail) > 34:
            detail = f"{detail[:33].rstrip()}…"
        title = tr("Options")
        self.options_section.toggle_button.setText(
            (f"{title}: {detail}" if detail else title).replace("&", "&&")
        )

    def _save_settings(self) -> None:
        if not self._settings_ready:
            return
        self.settings.setValue("text_search/source_kind", str(self.source_combo.currentData()))
        self.settings.setValue("text_search/query", self.query_edit.text())
        self.settings.setValue("text_search/path_filter", self.path_filter_edit.text())
        self.settings.setValue("text_search/extensions", self.extensions_edit.text())
        self.settings.setValue("text_search/loose_root", self.loose_root_edit.text())
        self.settings.setValue("text_search/export_root", self.export_root_edit.text())
        self.settings.setValue("text_search/case_sensitive", self.case_sensitive_checkbox.isChecked())
        self.settings.setValue("text_search/regex_enabled", self.regex_checkbox.isChecked())
        self.settings.setValue("text_search/options_open", self.options_section.toggle_button.isChecked())
        self.settings.setValue("text_search/log_open", self.log_section.toggle_button.isChecked())
        self.settings.setValue("text_search/preview_wrap", self.preview_wrap_checkbox.isChecked())
        self.settings.setValue("text_search/preview_find_case_sensitive", self.preview_find_case_checkbox.isChecked())
        self.settings.setValue("text_search/preview_font_size", self.preview_text_edit.font().pointSize())
        self.settings.sync()

    def schedule_settings_save(self, *_args: object) -> None:
        if not self._settings_ready:
            return
        self._settings_save_timer.start()

    def flush_settings_save(self) -> None:
        if self._settings_save_timer.isActive():
            self._settings_save_timer.stop()
        self._save_settings()

    def _load_settings(self) -> None:
        self._settings_ready = False
        source_kind = str(self.settings.value("text_search/source_kind", "archive"))
        index = self.source_combo.findData(source_kind)
        if index >= 0:
            self.source_combo.setCurrentIndex(index)
        self.query_edit.setText(str(self.settings.value("text_search/query", "")))
        self.path_filter_edit.setText(str(self.settings.value("text_search/path_filter", "")))
        self.extensions_edit.setText(
            saved_text_search_extensions(self.settings.value("text_search/extensions", DEFAULT_TEXT_SEARCH_EXTENSIONS))
        )
        self.loose_root_edit.setText(str(self.settings.value("text_search/loose_root", "")))
        self.export_root_edit.setText(
            str(self.settings.value("text_search/export_root", str(workspace_paths(self.base_dir)["text_search_export_root"].resolve())))
        )
        self.case_sensitive_checkbox.setChecked(
            str(self.settings.value("text_search/case_sensitive", "false")).lower() in {"1", "true", "yes"}
        )
        self.regex_checkbox.setChecked(
            str(self.settings.value("text_search/regex_enabled", "false")).lower() in {"1", "true", "yes"}
        )
        for key, section in (("options_open", self.options_section), ("log_open", self.log_section)):
            section.set_expanded(str(self.settings.value(f"text_search/{key}", "false")).lower() in {"1", "true", "yes"})
        self.preview_wrap_checkbox.setChecked(
            str(self.settings.value("text_search/preview_wrap", "false")).lower() in {"1", "true", "yes"}
        )
        self.preview_find_case_checkbox.setChecked(
            str(self.settings.value("text_search/preview_find_case_sensitive", "false")).lower() in {"1", "true", "yes"}
        )
        try:
            preview_font_size = int(self.settings.value("text_search/preview_font_size", 10))
        except (TypeError, ValueError):
            preview_font_size = 10
        self.preview_text_edit.set_font_size(preview_font_size)


class TextSearchControllerMixin:
    def set_external_busy(self, busy: bool) -> None:
        self.external_busy = busy
        self._update_controls()

    def is_busy(self) -> bool:
        remote_busy = getattr(self, "_catalogue_request_busy", lambda: False)()
        return self.search_thread is not None or self.export_thread is not None or remote_busy

    def set_archive_entries(self, entries: Sequence[ArchiveEntry], package_root_text: str = "") -> None:
        if getattr(self, "archive_catalogue_session", None) is not None:
            self.archive_entries = []
            return
        self.archive_entries = entries if isinstance(entries, list) else list(entries)
        self.archive_package_root_text = package_root_text.strip()
        if self.source_combo.currentData() == "archive" and not self.search_results:
            self.results_summary_label.setText(
                f"Archive source ready: {len(self.archive_entries):,} scanned entry(s) available for text search."
            )
        if hasattr(self, "results_stack") and not self.search_results and not self.is_busy():
            self._sync_results_empty_state(show_results=False)

    def review_archive_entry(
        self,
        entry: ArchiveEntry,
        *,
        highlight_query: str,
    ) -> bool:
        query = highlight_query.strip()
        if not query:
            self.status_message_requested.emit("No highlight query was provided for the selected reference.", True)
            return False
        if self.is_busy():
            self.status_message_requested.emit("Search File Text is busy. Wait for the current search to finish first.", True)
            return False

        self._preview_debounce_timer.stop()
        self._clear_pending_result_population()
        self.pending_preview_result = None
        self.scheduled_preview_result = None
        self.preview_request_id += 1
        cancel_catalogue_preview = getattr(self, "_cancel_catalogue_preview", None)
        if callable(cancel_catalogue_preview):
            cancel_catalogue_preview(clear=True)
        if self.preview_worker is not None:
            self.preview_worker.stop()

        archive_index = self.source_combo.findData("archive")
        if archive_index >= 0:
            self.source_combo.setCurrentIndex(archive_index)
        self.query_edit.setText(query)

        result = TextSearchResult(
            source_kind="archive",
            relative_path=entry.path.replace("\\", "/"),
            extension=entry.extension,
            match_count=1,
            snippet="Opened from Asset Research > Find References for targeted XML/material review.",
            package_label=entry.package_label,
            archive_entry=entry,
        )
        self.search_results = [result]
        self.current_preview_result = result
        self.last_search_query = query
        self.last_search_case_sensitive = False
        self.last_search_regex_enabled = False
        self.last_search_stats = TextSearchRunStats(source_kind="archive", candidate_count=1, searched_count=1)

        self.results_tree.blockSignals(True)
        self.results_tree.clear()
        item = self._build_result_item(0, result)
        self.results_tree.addTopLevelItem(item)
        self.results_tree.blockSignals(False)
        self.results_tree.setCurrentItem(item)

        file_name = PurePosixPath(result.relative_path).name or result.relative_path
        self.results_summary_label.setText("Opened 1 archive text file from Research for focused review.")
        self.search_progress_label.setText("Reference review ready.")
        self.search_progress_bar.setRange(0, 1)
        self.search_progress_bar.setValue(1)
        self.search_progress_bar.setFormat("Ready")
        self.append_log(f"Opened {result.relative_path} in Search File Text for reference review (highlight: {query}).")
        self.status_message_requested.emit(f"Opened {file_name} in Search File Text and highlighted '{query}'.", False)
        self._update_controls()
        self._schedule_preview(result)
        return True

    def diagnostic_entries(self) -> Dict[str, str]:
        return {
            "text_search_log.txt": self.log_view.toPlainText(),
        }

    def iter_shutdown_workers(self) -> tuple[tuple[str, Optional[QThread], Optional[object]], ...]:
        return (
            ("search_thread", self.search_thread, self.search_worker),
            ("preview_thread", self.preview_thread, self.preview_worker),
            ("export_thread", self.export_thread, self.export_worker),
        )

    def request_shutdown(self) -> None:
        self._preview_debounce_timer.stop()
        self._clear_pending_result_population()
        if self.search_worker is not None:
            self.search_worker.stop()
            self.search_request_id += 1
        if self.preview_worker is not None:
            self.preview_worker.stop()
        if self.export_worker is not None:
            self.export_worker.stop()
            self.export_request_id += 1
        cancel_catalogue = getattr(self, "_cancel_all_catalogue_requests", None)
        if callable(cancel_catalogue):
            if getattr(self, "remote_search_request_id", None) is not None:
                self.search_request_id += 1
            if getattr(self, "remote_preview_request_id", None) is not None:
                self.preview_request_id += 1
            if getattr(self, "remote_export_request_id", None) is not None:
                self.export_request_id += 1
            cancel_catalogue(clear=True)
        for _name, thread, _worker in self.iter_shutdown_workers():
            _shutdown_thread(thread)

    def shutdown(self) -> None:
        self.flush_settings_save()
        self.request_shutdown()

    def clear_log(self) -> None:
        self.log_view.clear()
        self.search_progress_label.setText("Search log cleared.")
        self.status_message_requested.emit("Text search log cleared.", False)

    def append_log(self, message: str) -> None:
        self.log_view.appendPlainText(f"[{strftime('%H:%M:%S')}] {message}")
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _update_controls(self) -> None:
        busy = self.is_busy()
        can_interact = not busy and not self.external_busy
        self.source_combo.setEnabled(can_interact)
        self.query_edit.setEnabled(can_interact)
        self.path_filter_edit.setEnabled(can_interact)
        self.extensions_edit.setEnabled(can_interact)
        self.loose_root_edit.setEnabled(can_interact and self.source_combo.currentData() == "loose")
        self.loose_root_browse_button.setEnabled(can_interact and self.source_combo.currentData() == "loose")
        self.export_root_edit.setEnabled(can_interact)
        self.export_root_browse_button.setEnabled(can_interact)
        self.case_sensitive_checkbox.setEnabled(can_interact)
        self.regex_checkbox.setEnabled(can_interact)
        self.search_button.setEnabled(can_interact)
        self.stop_button.setEnabled(busy)
        self.stop_button.setVisible(busy)
        self.search_progress_bar.setVisible(busy)
        has_results = bool(self.search_results)
        has_selection = bool(self.selected_results())
        self.export_selected_button.setEnabled(can_interact and has_selection)
        self.export_all_button.setEnabled(can_interact and has_results)
        self.export_bar.setVisible(has_results)
        self.results_tree.setEnabled(not busy)
        if hasattr(self, "results_stack"):
            self._sync_results_empty_state(show_results=has_results or busy)
        self.clear_log_button.setEnabled(not busy)
        has_preview_text = bool(self.preview_text_cache)
        self.preview_find_edit.setEnabled(has_preview_text)
        self.preview_find_prev_button.setEnabled(has_preview_text and bool(self.preview_find_spans))
        self.preview_find_next_button.setEnabled(has_preview_text and bool(self.preview_find_spans))
        self.preview_find_case_checkbox.setEnabled(has_preview_text)
        self.preview_wrap_checkbox.setEnabled(has_preview_text)
        self.preview_font_smaller_button.setEnabled(has_preview_text)
        self.preview_font_larger_button.setEnabled(has_preview_text)

    def _sync_results_empty_state(self, *, show_results: bool) -> None:
        """Results, or the empty state that says what to do next (P11 step 6)."""
        if show_results:
            self.results_stack.setCurrentWidget(self.results_tree)
            return
        state = self.results_empty_state
        archive_source = str(self.source_combo.currentData()) == "archive"
        ready = bool(self.archive_entries) or getattr(self, "_catalogue_archive_ready", lambda: False)()
        if archive_source and not ready:
            wanted = (SEARCH_NOT_SCANNED_TEXT, "", OPEN_BROWSE_COMMAND, None)
        elif getattr(self, "_searched_query", None):
            wanted = (SEARCH_NOTHING_MATCHED_TEXT, SEARCH_EDIT_BUTTON_TEXT, "", self._focus_search_query)
        else:
            # The page's own Search button is right above.
            wanted = (SEARCH_READY_TEXT, "", "", None)
        if getattr(state, "_shown_state", None) != wanted[:3]:
            state.set_state(wanted[0], wanted[1], wanted[2], run=wanted[3])
            state._shown_state = wanted[:3]
        self.results_stack.setCurrentWidget(state)

    def _focus_search_query(self) -> None:
        self.query_edit.setFocus()
        self.query_edit.selectAll()

    def selected_results(self) -> List[TextSearchResult]:
        results: List[TextSearchResult] = []
        for item in self.results_tree.selectedItems():
            raw = item.data(0, Qt.UserRole)
            if isinstance(raw, int) and 0 <= raw < len(self.search_results):
                results.append(self.search_results[raw])
        return results

    def current_result(self) -> Optional[TextSearchResult]:
        item = self.results_tree.currentItem()
        if item is None:
            return None
        raw = item.data(0, Qt.UserRole)
        if isinstance(raw, int) and 0 <= raw < len(self.search_results):
            return self.search_results[raw]
        return None

    def current_result_path(self) -> str:
        result = self.current_result()
        return result.relative_path if result is not None else ""

    def current_results(self) -> List[TextSearchResult]:
        return list(self.search_results)

    def apply_regex_preset(self, pattern: str, extensions_text: str = "", path_hint: str = "") -> None:
        self.regex_checkbox.setChecked(True)
        self.query_edit.setText(pattern)
        if extensions_text.strip():
            self.extensions_edit.setText(extensions_text.strip())
        if path_hint.strip():
            self.path_filter_edit.setText(path_hint.strip())
        self.source_combo.setCurrentIndex(max(0, self.source_combo.findData("archive")))
        self.flush_settings_save()
        self.status_message_requested.emit("Regex preset applied to Search File Text.", False)

    def start_search(self) -> None:
        if self.external_busy or self.is_busy():
            return
        self._preview_debounce_timer.stop()
        self.pending_preview_result = None
        self.scheduled_preview_result = None
        self.preview_request_id += 1
        if self.preview_worker is not None:
            self.preview_worker.stop()

        query = self.query_edit.text().strip()
        if not query:
            self._refuse_search("Type the text to find first.", log=False)
            self.query_edit.setFocus()
            return
        source_kind = str(self.source_combo.currentData())
        if not self.regex_checkbox.isChecked() and query in {".", "*", "?"}:
            self.append_log(
                f"Note: Regex is off, so '{query}' is treated as a literal character. Enable Regex for wildcard-style matching."
            )
        loose_root = None
        if source_kind == "archive":
            remote_ready = getattr(self, "_catalogue_archive_ready", lambda: False)()
            if not self.archive_entries and not remote_ready:
                self._refuse_search("Scan archives first, or switch the source to a loose folder.")
                return
        else:
            loose_root_text = self.loose_root_edit.text().strip()
            if not loose_root_text:
                self.options_section.set_expanded(True)
                self._refuse_search("Choose the folder to search under Options.")
                return
            loose_root = Path(loose_root_text).expanduser()
            if not loose_root.exists() or not loose_root.is_dir():
                self._refuse_search(f"This folder does not exist: {loose_root}")
                return

        self.search_results = []
        self._clear_pending_result_population()
        self.results_tree.clear()
        self.results_stack.setCurrentWidget(self.results_tree)
        self.current_preview_result = None
        self.last_search_stats = TextSearchRunStats(source_kind=source_kind, candidate_count=0, searched_count=0)
        self.last_search_query = query
        self.last_search_case_sensitive = self.case_sensitive_checkbox.isChecked()
        self.last_search_regex_enabled = self.regex_checkbox.isChecked()
        self.preview_title_label.setText("Searching...")
        self.preview_meta_label.setText("Working...")
        self.preview_detail_label.setText("")
        self.preview_detail_label.setVisible(False)
        self.preview_text_edit.setPlainText("")
        self.preview_text_edit.set_match_selections([])
        self.preview_search_spans = []
        self.preview_find_spans = []
        self.preview_find_active_index = -1
        self.preview_text_cache = ""
        self.preview_find_status_label.setText("Searching...")
        self.results_summary_label.setText("Search in progress...")
        set_tone(self.search_progress_label)
        self.search_progress_label.setText("Preparing search...")
        self.search_progress_bar.setRange(0, 0)
        self.search_progress_bar.setFormat("Working...")

        request_id = self.search_request_id + 1
        self.search_request_id = request_id
        start_catalogue_search = getattr(self, "_start_catalogue_text_search", None)
        if source_kind == "archive" and callable(start_catalogue_search) and start_catalogue_search(
            request_id,
            query=query,
            extension_text=self.extensions_edit.text().strip(),
            path_filter=self.path_filter_edit.text().strip(),
            case_sensitive=self.case_sensitive_checkbox.isChecked(),
            regex_enabled=self.regex_checkbox.isChecked(),
        ):
            return
        worker = TextSearchWorker(
            request_id=request_id,
            source_kind=source_kind,
            query=query,
            extension_text=self.extensions_edit.text().strip(),
            path_filter=self.path_filter_edit.text().strip(),
            case_sensitive=self.case_sensitive_checkbox.isChecked(),
            regex_enabled=self.regex_checkbox.isChecked(),
            archive_entries=self.archive_entries,
            loose_root=loose_root,
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.log_message.connect(self._handle_search_log)
        worker.progress_changed.connect(self._handle_progress)
        worker.completed.connect(self._handle_search_complete)
        worker.cancelled.connect(self._handle_search_cancelled)
        worker.error.connect(self._handle_search_error)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._cleanup_search_refs)
        self.search_worker = worker
        self.search_thread = thread
        self._update_controls()
        self.append_log(f"Starting text search in {'archive entries' if source_kind == 'archive' else 'loose files'}.")
        self.status_message_requested.emit("Starting text search...", False)
        thread.start()

    def stop_search(self) -> None:
        if self.search_worker is not None:
            self.search_worker.stop()
        if self.export_worker is not None:
            self.export_worker.stop()
        cancel_catalogue = getattr(self, "_cancel_all_catalogue_requests", None)
        if callable(cancel_catalogue):
            cancel_catalogue(clear=False)

    def _clear_pending_result_population(self) -> None:
        self._results_population_timer.stop()
        self._pending_result_indexes.clear()
        self._pending_result_total = 0
        self._pending_auto_preview_enabled = False

    def _handle_search_log(self, request_id: int, message: str) -> None:
        if request_id == self.search_request_id:
            self.append_log(message)

    def _handle_progress(self, request_id: int, current: int, total: int, detail: str) -> None:
        if request_id != self.search_request_id:
            return
        self.search_progress_label.setText(detail)
        if total > 0:
            self.search_progress_bar.setRange(0, total)
            self.search_progress_bar.setValue(min(max(current, 0), total))
            display_value = min(max(current, 0), total)
            self.search_progress_bar.setFormat(f"{display_value} / {total}")
        else:
            self.search_progress_bar.setRange(0, 0)
            self.search_progress_bar.setFormat("Working...")
        self.status_message_requested.emit(detail, False)

    def _handle_search_complete(self, request_id: int, payload: object) -> None:
        if request_id != self.search_request_id:
            return
        self._clear_pending_result_population()
        data = payload if isinstance(payload, dict) else {}
        self.search_results = data.get("results", []) if isinstance(data.get("results"), list) else []
        stats = data.get("stats")
        self.last_search_stats = stats if isinstance(stats, TextSearchRunStats) else TextSearchRunStats(source_kind="archive", candidate_count=0, searched_count=0)
        auto_preview_enabled = len(self.search_results) <= self.AUTO_PREVIEW_RESULT_LIMIT
        self.results_tree.clear()
        summary = (
            f"Scanned {self.last_search_stats.candidate_count:,} candidate file(s). "
            f"Searched {self.last_search_stats.searched_count:,} readable file(s). "
            f"Found {len(self.search_results):,} matching file(s)."
        )
        if self.last_search_stats.decrypted_count:
            summary += f" Decrypted {self.last_search_stats.decrypted_count:,} archive file(s) during search."
        if self.last_search_stats.skipped_read_error_count:
            summary += f" {self.last_search_stats.skipped_read_error_count:,} file(s) could not be read."
        if self.last_search_stats.match_limit:
            summary += (
                f" Stopped after {self.last_search_stats.match_limit:,} matches; "
                "search for something longer or add a path filter to see the rest."
            )
        if self.search_results and not auto_preview_enabled:
            summary += " Auto-preview was skipped because the result set is very large."
        self.results_summary_label.setText(summary)
        self._pending_result_indexes = deque(range(len(self.search_results)))
        self._pending_result_total = len(self._pending_result_indexes)
        self._pending_auto_preview_enabled = auto_preview_enabled
        if self._pending_result_total:
            self.search_progress_label.setText(f"Populating results... 0 / {self._pending_result_total}")
            self.search_progress_bar.setRange(0, self._pending_result_total)
            self.search_progress_bar.setValue(0)
            self.search_progress_bar.setFormat(f"0 / {self._pending_result_total}")
            self._results_population_timer.start()
        else:
            self._finalize_result_population()
        self.append_log(summary)
        self.status_message_requested.emit(summary, False)

    def _finalize_result_population(self) -> None:
        if self.search_results and self._pending_auto_preview_enabled:
            first_item = self.results_tree.topLevelItem(0)
            if first_item is not None:
                self.results_tree.setCurrentItem(first_item)
        else:
            if self.search_results:
                self.preview_title_label.setText("Large result set")
                self.preview_meta_label.setText(
                    "Select a file to preview. Auto-preview is disabled for large result sets to keep the UI responsive."
                )
            else:
                self.preview_title_label.setText("No matches")
                self.preview_meta_label.setText("No matching file was found for the current query.")
            self.preview_detail_label.setText("")
            self.preview_detail_label.setVisible(False)
            self.preview_text_edit.setPlainText("")
            self.preview_text_edit.set_match_selections([])
            self.preview_text_cache = ""
            self.preview_search_spans = []
            self.preview_find_spans = []
            self.preview_find_active_index = -1
            self.preview_find_status_label.setText("No preview loaded.")
        self.search_progress_label.setText("Search complete.")
        self.search_progress_bar.setRange(0, 1)
        self.search_progress_bar.setValue(1)
        self.search_progress_bar.setFormat("Ready")
        self._clear_pending_result_population()
        self._searched_query = self.query_edit.text().strip()
        self._sync_results_empty_state(show_results=bool(self.search_results))

    def _flush_result_population_batch(self) -> None:
        if not self._pending_result_indexes:
            self._finalize_result_population()
            return
        count = min(self.RESULT_POPULATION_BATCH_SIZE, len(self._pending_result_indexes))
        batch_indexes = [self._pending_result_indexes.popleft() for _ in range(count)]
        batch = [self._build_result_item(index, self.search_results[index]) for index in batch_indexes]
        self.results_tree.setUpdatesEnabled(False)
        self.results_tree.addTopLevelItems(batch)
        self.results_tree.setUpdatesEnabled(True)
        self.results_stack.setCurrentWidget(self.results_tree)
        populated = self._pending_result_total - len(self._pending_result_indexes)
        self.search_progress_label.setText(f"Populating results... {populated} / {self._pending_result_total}")
        self.search_progress_bar.setRange(0, max(1, self._pending_result_total))
        self.search_progress_bar.setValue(populated)
        self.search_progress_bar.setFormat(f"{populated} / {self._pending_result_total}")
        if self._pending_result_indexes:
            self._results_population_timer.start()
            return
        self._finalize_result_population()

    def _build_result_item(self, index: int, result: TextSearchResult) -> QTreeWidgetItem:
        file_name = PurePosixPath(result.relative_path).name or result.relative_path
        item = QTreeWidgetItem(
            [
                file_name,
                f"{result.match_count:,}",
                result.package_label if result.source_kind == "archive" else "Loose file",
                result.relative_path,
                result.extension,
            ]
        )
        item.setToolTip(0, file_name)
        item.setToolTip(2, item.text(2))
        item.setToolTip(3, result.relative_path)
        item.setToolTip(4, result.extension)
        item.setData(0, Qt.UserRole, index)
        return item

    def _reset_unfinished_search_labels(self, message: str) -> None:
        self.results_summary_label.setText(message)
        self.preview_title_label.setText("Select a matching file")
        self.preview_meta_label.setText("Matched files will be previewed here with highlights.")
        self.preview_find_status_label.setText("No preview loaded.")

    def _handle_search_cancelled(self, request_id: int, message: str) -> None:
        if request_id != self.search_request_id:
            return
        self._clear_pending_result_population()
        self._reset_unfinished_search_labels(message)
        self.search_progress_label.setText(message)
        self.search_progress_bar.setRange(0, 1)
        self.search_progress_bar.setValue(0)
        self.search_progress_bar.setFormat("Stopped")
        self.append_log(message)
        self.status_message_requested.emit(message, True)

    def _handle_search_error(self, request_id: int, message: str) -> None:
        if request_id != self.search_request_id:
            return
        self._clear_pending_result_population()
        self._reset_unfinished_search_labels(message)
        self.search_progress_label.setText(message)
        self.search_progress_bar.setRange(0, 1)
        self.search_progress_bar.setValue(0)
        self.search_progress_bar.setFormat("Error")
        self.append_log(f"ERROR: {message}")
        self.status_message_requested.emit(message, True)

    def _cleanup_search_refs(self) -> None:
        self.search_thread = None
        self.search_worker = None
        self._update_controls()


__all__ = ["TextSearchControllerMixin", "TextSearchSettingsMixin"]
