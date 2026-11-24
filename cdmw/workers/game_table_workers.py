"""Cancellable latest-wins lanes for the Game Tables studio.

Each lane runs one `(log, stop_event) -> result` task at a time on its own QThread, through
the shared `UtilityWorker`. Submitting a new task stops the running one cooperatively (its
`stop_event` is set before it reaches its next expensive stage) and starts the newest when
the thread has finished; tasks submitted meanwhile are replaced, never queued. Every task
carries a generation number, and only the newest generation's result or error reaches the
owner, on the owner's thread. `request_shutdown` returns at once: it stops the task, drops
the pending one and invalidates late results, while the lane keeps the QThread until it has
finished so the close controller can wait for it (`iter_shutdown_workers`).

`synchronous=True` runs tasks inline, for headless tests of the owning widget.
"""

from __future__ import annotations

import threading
from typing import Callable, Optional

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot

from cdmw.workers.utility_workers import UtilityWorker

Task = Callable[[Callable[[str], None], threading.Event], object]


class GameTableLane(QObject):
    """One latest-wins task lane: `completed(generation, result)` / `failed(generation, message)`."""

    completed = Signal(int, object)
    failed = Signal(int, str)
    cancelled = Signal(int)
    log_message = Signal(str)
    busy_changed = Signal(bool)

    def __init__(self, name: str, *, synchronous: bool = False, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.name = str(name)
        self._synchronous = bool(synchronous)
        self._thread: Optional[QThread] = None
        self._worker: Optional[UtilityWorker] = None
        self._generation = 0
        self._running_generation = 0
        self._pending: Optional[tuple[int, Task]] = None
        self._shutdown = False

    # ----------------------------------------------------------------- state

    @property
    def generation(self) -> int:
        """The newest generation submitted; results of any other are stale."""
        return self._generation

    @property
    def busy(self) -> bool:
        return self._thread is not None or self._pending is not None

    def is_current(self, generation: int) -> bool:
        return not self._shutdown and int(generation) == self._generation

    # ----------------------------------------------------------------- submit / cancel

    def submit(self, task: Task) -> int:
        """Run `task`, replacing whatever this lane was doing; returns its generation (0 after shutdown)."""

        if self._shutdown:
            return 0
        self._generation += 1
        generation = self._generation
        if self._synchronous:
            self._run_inline(generation, task)
            return generation
        if self._thread is not None:
            self._pending = (generation, task)
            self._stop_running()
            return generation
        self._start(generation, task)
        return generation

    def cancel(self) -> None:
        """Stop the running task and drop a pending one; their results are discarded."""

        self._generation += 1
        self._pending = None
        self._stop_running()

    def request_shutdown(self) -> None:
        """Nonblocking: stop work, invalidate late results; the thread is kept until it ends."""

        self._shutdown = True
        self._pending = None
        self._generation += 1
        self._stop_running()

    def iter_shutdown_workers(self):
        if self._thread is None:
            return ()
        return ((f"game tables {self.name}", self._thread, self._worker),)

    # ----------------------------------------------------------------- internals

    def _run_inline(self, generation: int, task: Task) -> None:
        stop = threading.Event()
        try:
            result = task(self.log_message.emit, stop)
        except Exception as exc:  # the owner reports it; inline mode mirrors UtilityWorker
            from cdmw.domain.cancellation import RunCancelled

            if isinstance(exc, RunCancelled):
                self.cancelled.emit(generation)
            elif self.is_current(generation):
                self.failed.emit(generation, str(exc))
            return
        if self.is_current(generation):
            self.completed.emit(generation, result)

    def _start(self, generation: int, task: Task) -> None:
        self._running_generation = generation
        worker = UtilityWorker(task, task_accepts_cancel=True)
        thread = QThread(self)
        worker.moveToThread(thread)
        self._thread, self._worker = thread, worker
        worker.log_message.connect(self.log_message.emit)
        # A bound slot of this lane, so Qt queues the outcome to the lane's (the owner's) thread.
        worker.outcome.connect(self._outcome)
        worker.finished.connect(self._worker_finished, Qt.ConnectionType.DirectConnection)
        thread.finished.connect(self._thread_finished, Qt.ConnectionType.QueuedConnection)
        thread.started.connect(worker.run)
        self.busy_changed.emit(True)
        thread.start()

    @Slot(object)
    def _outcome(self, outcome) -> None:
        # Queued before the thread's own finish, so the running generation is still this task's.
        generation = self._running_generation
        status = getattr(outcome, "kind", "")
        if status == "cancelled":
            self.cancelled.emit(generation)
            return
        if not self.is_current(generation):
            return
        if status in ("completed", "committed"):
            self.completed.emit(generation, getattr(outcome, "value", None))
        else:
            self.failed.emit(generation, str(getattr(outcome, "message", "") or "The task failed."))

    def _stop_running(self) -> None:
        if self._worker is not None:
            self._worker.stop()
        if self._thread is not None:
            self._thread.requestInterruption()

    def _worker_finished(self) -> None:
        worker = self._worker
        if worker is not None and worker.thread() is QThread.currentThread():
            worker.moveToThread(self.thread())
        QThread.currentThread().quit()

    def _thread_finished(self) -> None:
        thread, worker = self._thread, self._worker
        if thread is not None and not thread.wait(0):
            QTimer.singleShot(0, self._thread_finished)
            return
        self._thread = None
        self._worker = None
        if worker is not None:
            worker.deleteLater()
        if thread is not None:
            thread.deleteLater()
        pending, self._pending = self._pending, None
        if pending is not None and not self._shutdown:
            self._start(*pending)
        else:
            self.busy_changed.emit(False)


__all__ = ["GameTableLane", "Task"]
