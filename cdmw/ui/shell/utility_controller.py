"""Generic background utility task runner for shell actions."""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QThread, QTimer

from cdmw.services.diagnostics_service import is_expected_cancellation_message
from cdmw.workers.utility_workers import UtilityWorker


class UtilityControllerMixin:
    """UtilityWorker orchestration shared by shell actions."""

    def _run_utility_task(
        self,
        *,
        status_message: str,
        task: Callable[..., object],
        on_complete: Optional[Callable[[object], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        show_archive_progress: bool = False,
        task_accepts_progress: bool = False,
        task_accepts_cancel: bool = False,
    ) -> None:
        if self._background_task_active():
            if self.worker_thread is not None:
                self.set_status_message(
                    "Another background task is still running. Wait for it to finish before starting this action.",
                    error=True,
                )
            # A refusal that only reaches the status field is invisible: the field is
            # transient, and the log the user actually reads simply stops. Name the
            # action that was dropped. `_utility_updates_archive_progress` is still the
            # previous task's value here, so the archive log follows the argument.
            refusal = f"ERROR: Skipped this action because another background task is still running: {status_message}"
            self.append_log(refusal)
            if show_archive_progress:
                self.append_archive_log(refusal)
            return

        self.set_status_message(status_message)
        self.append_log(status_message)
        self._utility_updates_archive_progress = bool(show_archive_progress)
        if self._utility_updates_archive_progress:
            reset_progress = getattr(self.archive, "_reset_archive_load_progress", None)
            if callable(reset_progress):
                reset_progress()
            set_progress = getattr(self.archive, "_set_archive_load_progress", None)
            if callable(set_progress):
                set_progress(status_message)
            self.append_archive_log(status_message)

        worker = UtilityWorker(
            task,
            task_accepts_progress=task_accepts_progress,
            task_accepts_cancel=task_accepts_cancel,
        )
        thread = QThread(self)
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.log_message.connect(self._handle_utility_log_message)
        worker.progress_changed.connect(self._handle_utility_progress_changed)
        worker.completed.connect(self._handle_utility_completed)
        worker.error.connect(self._handle_worker_error)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._cleanup_worker_refs)

        self.utility_worker = worker
        self.worker_thread = thread
        self._utility_task_label = str(status_message or "").strip()
        self._utility_completion_handler = on_complete
        self._utility_error_handler = on_error
        try:
            from cdmw.services.error_capture_service import active_error_capture

            if self._utility_task_label:
                active_error_capture().record_operation(self._utility_task_label)
        except Exception:
            pass
        self.set_busy(True, build_mode=task_accepts_cancel)
        thread.start()

    def _next_idle_attempt(self, attempt: int) -> int:
        """Count only waits for a finished thread to be cleared: a running task may take minutes."""

        try:
            running = bool(self.worker_thread.isRunning())
        except (AttributeError, RuntimeError):
            running = False
        return max(1, attempt) if running else attempt + 1

    def _run_when_background_idle(
        self,
        callback: Callable[[], None],
        *,
        label: str,
        attempt: int = 0,
    ) -> None:
        if self.worker_thread is None:
            callback()
            return
        if getattr(self, "_shutting_down", False):
            return
        if attempt == 0:
            self.append_log(f"Waiting for the current background task to finish before {label}.")
        if attempt >= 100:
            message = f"Could not continue {label} because the previous task did not finish cleanly."
            self.set_status_message(message, error=True)
            self.append_log(f"ERROR: {message}")
            return
        QTimer.singleShot(
            50,
            lambda: self._run_when_background_idle(callback, label=label, attempt=self._next_idle_attempt(attempt)),
        )

    def _run_utility_task_when_idle(
        self,
        *,
        status_message: str,
        task: Callable[..., object],
        on_complete: Optional[Callable[[object], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        show_archive_progress: bool = False,
        task_accepts_progress: bool = False,
        task_accepts_cancel: bool = False,
        attempt: int = 0,
    ) -> None:
        if self.worker_thread is None:
            self._run_utility_task(
                status_message=status_message,
                task=task,
                on_complete=on_complete,
                on_error=on_error,
                show_archive_progress=show_archive_progress,
                task_accepts_progress=task_accepts_progress,
                task_accepts_cancel=task_accepts_cancel,
            )
            return
        if getattr(self, "_shutting_down", False):
            return
        if attempt == 0:
            self.append_log("Waiting for the current background task to finish before starting the next step.")
            if show_archive_progress:
                self.append_archive_log("Waiting for the current background task to finish before starting the next step.")
        if attempt >= 100:
            message = "Could not start the next background step because the previous task did not finish cleanly."
            self.set_status_message(message, error=True)
            self.append_log(f"ERROR: {message}")
            if show_archive_progress:
                self.append_archive_log(f"ERROR: {message}")
            if on_error is not None:
                on_error(message)
            return
        QTimer.singleShot(
            50,
            lambda: self._run_utility_task_when_idle(
                status_message=status_message,
                task=task,
                on_complete=on_complete,
                on_error=on_error,
                show_archive_progress=show_archive_progress,
                task_accepts_progress=task_accepts_progress,
                task_accepts_cancel=task_accepts_cancel,
                attempt=self._next_idle_attempt(attempt),
            ),
        )

    def _handle_utility_log_message(self, message: str) -> None:
        self.append_log(message)
        if not self._utility_updates_archive_progress:
            return
        if message.startswith("[") and ("] EXTRACT " in message or "] FAIL " in message):
            return
        self.archive._set_archive_load_progress(message)
        self.append_archive_log(message)
        self.set_status_message(message)

    def _handle_utility_progress_changed(self, current: int, total: int, detail: str) -> None:
        if not self._utility_updates_archive_progress:
            return
        detail_text = str(detail or "").strip() or "Working..."
        self.archive._set_archive_load_progress(detail_text, current, total)
        self.set_status_message(detail_text)

    def _handle_utility_completed(self, result: object) -> None:
        if self._utility_completion_handler is not None:
            self._utility_completion_handler(result)

    def _handle_worker_error(self, message: str) -> None:
        if hasattr(self.archive, "_archive_scan_progress_timer"):
            self.archive._archive_scan_progress_timer.stop()
            self.archive._archive_scan_progress_pending = None
        if self._utility_error_handler is not None:
            try:
                self._utility_error_handler(str(message))
            except Exception as exc:
                self.append_log(f"ERROR: Utility error handler failed: {exc}")
        if is_expected_cancellation_message(message):
            self.set_status_message(message, error=True)
            self.append_log(message)
            if self._utility_updates_archive_progress:
                self.append_archive_log(message)
                self.archive._set_archive_load_progress(message, phase="Stopping", percent=0, allow_decrease=True)
                self._write_heartbeat("running")
                self._release_startup_splash()
            return
        report_path = self._write_crash_report(
            "worker_error",
            "Background worker error",
            str(message),
            context=self._collect_crash_context(),
        )
        try:
            from cdmw.services.error_capture_service import active_error_capture

            task_label = str(getattr(self, "_utility_task_label", "") or "").strip()
            active_error_capture().capture_error(
                kind="worker_error",
                title=f"{task_label.rstrip('.')} failed" if task_label else "Background task failed",
                message=str(message),
                operation=task_label,
                crash_report_path=str(report_path or ""),
                auto_popup=(self._utility_error_handler is None),
            )
        except Exception:
            pass
        self._suppress_next_status_error_popup = True
        try:
            self.set_status_message(message, error=True)
        finally:
            self._suppress_next_status_error_popup = False
        self.append_log(f"ERROR: {message}")
        if self._utility_updates_archive_progress:
            self.append_archive_log(f"ERROR: {message}")
            if self.archive.archive_remote_query_pending:
                self._set_archive_cache_health(
                    "unhealthy",
                    f"Cache Status: Unhealthy. Archive cache build failed: {message}",
                )
            self.archive._set_archive_load_progress(
                f"Archive browser task failed: {message}",
                phase="Failed",
                percent=0,
                allow_decrease=True,
            )
            self._write_heartbeat("running")
            self._release_startup_splash()

    def _cleanup_worker_refs(self, owner_thread: object | None = None) -> None:
        if owner_thread is not None and self.worker_thread is not owner_thread:
            return
        utility_updates_archive_progress = bool(self._utility_updates_archive_progress)
        refresh_archive_browser = bool(
            self.archive.archive_browser_refresh_pending
            and not self._shutting_down
            and self.archive.archive_remote_bridge is not None
            and self.archive.archive_remote_bridge.current_session is not None
            and self._is_tool_visible_or_current(self.archive_browser_tab)
        )
        self.worker_thread = None
        self.textures.scan_worker = None
        if self.textures.build_worker is not None or self.textures.dds_to_png_worker is not None:
            self.textures.finish_texture_operation()
        self.textures.build_worker = None
        self.textures.dds_to_png_worker = None
        self.utility_worker = None
        self._utility_completion_handler = None
        self._utility_error_handler = None
        self._utility_updates_archive_progress = False
        self.set_busy(False, build_mode=False)
        if (
            self.archive.archive_sidecar_pending_start
            and self.archive.archive_sidecar_thread is None
            and self.archive.archive_entries
            and self._current_archive_performance_settings().enable_sidecar_indexing
        ):
            QTimer.singleShot(0, self.archive._start_archive_sidecar_index_worker)
        if utility_updates_archive_progress:
            detail = str(getattr(self.archive, "_archive_load_progress_detail", "") or "Archive task complete.")
            self.archive._set_archive_load_progress(detail, phase="Ready", percent=100)
        if refresh_archive_browser:
            QTimer.singleShot(0, self.archive._refresh_archive_browser_view)
        else:
            QTimer.singleShot(0, self.archive._maybe_release_startup_after_archive_ready)


__all__ = ["UtilityControllerMixin"]
