"""Independent background worker for exporting redacted error report packages."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QObject, QThread, QTimer, Qt, Signal, Slot

from cdmw.services.error_report_package import (
    ErrorReportPackageRequest,
    build_error_report_package,
)
from cdmw.workers.thread_lifetime import release_worker_after_thread
from cdmw.workers.utility_workers import UtilityWorker

_active_error_packages: set[ErrorReportPackageJob] = set()


class ErrorReportPackageJob(QObject):
    """Run build_error_report_package off the UI thread with nonblocking teardown."""

    completed = Signal(int, object)
    failed = Signal(int, str)
    stopped = Signal()

    def __init__(self, request_id: int, request: ErrorReportPackageRequest) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self._cancelled = False
        self.worker_thread = QThread()
        self.worker = UtilityWorker(
            lambda _log, stop_event: build_error_report_package(
                request,
                stop_event=stop_event,
            ),
            task_accepts_cancel=True,
        )
        self.worker.moveToThread(self.worker_thread)
        self.worker_thread.started.connect(self.worker.run)
        self.worker.completed.connect(self._completed)
        self.worker.error.connect(self._failed)
        release_worker_after_thread(self.worker_thread, self.worker)
        # quit() is thread-safe: avoid blocking on a dying event loop during app exit.
        self.worker.finished.connect(self.worker_thread.quit, Qt.ConnectionType.DirectConnection)
        self.worker_thread.finished.connect(self._stopped)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.cancel)

    def start(self) -> None:
        _active_error_packages.add(self)
        self.worker_thread.start()

    @Slot()
    def cancel(self) -> None:
        self._cancelled = True
        if self.worker is not None:
            self.worker.stop()

    @Slot(object)
    def _completed(self, result: object) -> None:
        if not self._cancelled:
            self.completed.emit(self.request_id, result)

    @Slot(str)
    def _failed(self, message: str) -> None:
        if not self._cancelled:
            self.failed.emit(self.request_id, message)

    @Slot()
    def _stopped(self) -> None:
        if self.worker_thread is not None and not self.worker_thread.wait(0):
            QTimer.singleShot(10, self._stopped)
            return
        app = QCoreApplication.instance()
        if app is not None:
            try:
                app.aboutToQuit.disconnect(self.cancel)
            except (RuntimeError, TypeError):
                pass
        self.worker = None
        if self.worker_thread is not None:
            self.worker_thread.deleteLater()
            self.worker_thread = None
        _active_error_packages.discard(self)
        self.stopped.emit()
        self.deleteLater()


__all__ = ["ErrorReportPackageJob", "_active_error_packages"]
