"""Off-UI-thread Batch Multi-Outfit Refit Queue.

:class:`MeshRefitBatchWorker` runs :func:`cdmw.services.mesh_refit_batch.run_refit_batch`
on its own thread and reports through signals that Qt queues to the owner's
thread. :class:`RefitBatchQueue` owns at most one run: a new request while one
runs is refused, ``cancel()`` asks the run to stop before its next stage,
results from an earlier request id are dropped, and ``shutdown()`` returns at
once while the thread object is kept until Qt reports it finished.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, QThread, Signal, Slot

from cdmw.workers.thread_lifetime import release_worker_after_thread


class MeshRefitBatchWorker(QObject):
    item_started = Signal(int, int, str)        # request id, index, outfit path
    item_progress = Signal(int, int, str)       # request id, index, message
    item_finished = Signal(int, int, object)    # request id, index, RefitBatchItemResult
    completed = Signal(int, object)             # request id, RefitBatchReport
    error = Signal(int, str)
    finished = Signal()

    def __init__(self, request) -> None:
        super().__init__()
        self.request = request
        self.request_id = int(request.request_id)
        self.stop_event = threading.Event()

    def stop(self) -> None:
        self.stop_event.set()

    @Slot()
    def run(self) -> None:
        from cdmw.services.mesh_refit_batch import run_refit_batch

        try:
            report = run_refit_batch(
                self.request, stop_event=self.stop_event,
                on_item_started=lambda index, path: self.item_started.emit(self.request_id, index, path),
                on_item_progress=lambda index, message: self.item_progress.emit(self.request_id, index, message),
                on_item_finished=lambda index, result: self.item_finished.emit(self.request_id, index, result),
            )
            self.completed.emit(self.request_id, report)
        except Exception as exc:  # noqa: BLE001 - reported, never raised into Qt
            self.error.emit(self.request_id, f"{type(exc).__name__}: {exc}")
        finally:
            self.request = None
            self.finished.emit()


class RefitBatchQueue(QObject):
    """One batch at a time; signals carry only the current request's results."""

    item_started = Signal(int, str)
    item_progress = Signal(int, str)
    item_finished = Signal(int, object)
    completed = Signal(object)
    failed = Signal(str)
    busy_changed = Signal(bool)

    _LIVE: set = set()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._request_id = 0
        self._worker: MeshRefitBatchWorker | None = None
        self._thread: QThread | None = None
        self._closed = False
        self.last_report = None
        self.results: dict[int, object] = {}

    @property
    def busy(self) -> bool:
        return self._worker is not None

    def next_request_id(self) -> int:
        if self._closed:
            raise RuntimeError("The batch queue has shut down.")
        if self.busy:
            raise RuntimeError("A batch is already running; cancel it or wait for it to finish.")
        self._request_id += 1
        return self._request_id

    def start(self, request) -> int:
        """Start ``request`` (its id from :meth:`next_request_id`); refuse while another runs."""
        if self._closed:
            raise RuntimeError("The batch queue has shut down.")
        if self.busy:
            raise RuntimeError("A batch is already running; cancel it or wait for it to finish.")
        if int(request.request_id) != self._request_id:
            raise ValueError("Start the batch with the request id the queue issued.")
        worker = MeshRefitBatchWorker(request)
        thread = QThread()
        RefitBatchQueue._LIVE.add(thread)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.item_started.connect(self._on_started)
        worker.item_progress.connect(self._on_progress)
        worker.item_finished.connect(self._on_item)
        worker.completed.connect(self._on_completed)
        worker.error.connect(self._on_error)
        worker.finished.connect(thread.quit)
        release_worker_after_thread(thread, worker)
        thread.finished.connect(self._on_thread_finished)
        self._worker, self._thread = worker, thread
        self.results = {}
        self.busy_changed.emit(True)
        thread.start()
        return int(request.request_id)

    def cancel(self) -> None:
        if self._worker is not None:
            self._worker.stop()

    def shutdown(self) -> None:
        """Nonblocking: stop the run and drop its late results; the thread is kept until it ends."""
        self._closed = True
        self._request_id += 1  # every later signal is stale
        self.cancel()

    def _current(self, request_id: int) -> bool:
        return not self._closed and int(request_id) == self._request_id

    @Slot(int, int, str)
    def _on_started(self, request_id, index, path) -> None:
        if self._current(request_id):
            self.item_started.emit(index, path)

    @Slot(int, int, str)
    def _on_progress(self, request_id, index, message) -> None:
        if self._current(request_id):
            self.item_progress.emit(index, message)

    @Slot(int, int, object)
    def _on_item(self, request_id, index, result) -> None:
        if self._current(request_id):
            self.results[index] = result
            self.item_finished.emit(index, result)

    @Slot(int, object)
    def _on_completed(self, request_id, report) -> None:
        if self._current(request_id):
            self.last_report = report
            self.completed.emit(report)

    @Slot(int, str)
    def _on_error(self, request_id, message) -> None:
        if self._current(request_id):
            self.failed.emit(message)

    @Slot()
    def _on_thread_finished(self) -> None:
        thread = self.sender()
        RefitBatchQueue._LIVE.discard(thread)
        if thread is self._thread:
            self._worker, self._thread = None, None
            if not self._closed:
                self.busy_changed.emit(False)
        if thread is not None:
            thread.deleteLater()


_SHARED_ATTRIBUTE = "_cdmw_refit_batch_queue"


def shared_refit_batch_queue() -> RefitBatchQueue:
    """The application's queue (UI thread only): owned by the app and shut down when it quits."""
    from PySide6.QtCore import QCoreApplication

    app = QCoreApplication.instance()
    queue = getattr(app, _SHARED_ATTRIBUTE, None) if app is not None else None
    if queue is None or queue._closed:
        queue = RefitBatchQueue(app)
        if app is not None:
            setattr(app, _SHARED_ATTRIBUTE, queue)
            # Quitting mid-batch stops the run and drops its results; the thread is kept until it ends.
            app.aboutToQuit.connect(queue.shutdown)
    return queue


def live_batch_threads() -> int:
    return len(RefitBatchQueue._LIVE)


__all__ = ["MeshRefitBatchWorker", "RefitBatchQueue", "live_batch_threads", "shared_refit_batch_queue"]
