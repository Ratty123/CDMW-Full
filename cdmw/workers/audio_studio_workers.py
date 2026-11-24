"""Background work for Audio & Voiceover: one latest-request-wins lane per kind of work.

Each lane (`bank`, `mixer`, `audition`, `voiceover`, ...) runs at most one task the user is
waiting for. A new request on a lane sets the previous task's stop event, so its expensive
stages stop early, and bumps the lane's generation, so a result that still arrives is dropped.
Results come back on the owner's thread through queued signals. `shutdown` returns at once:
it stops every task and rejects late results; the private pool keeps its threads until they end.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from cdmw.domain.cancellation import RunCancelled
from cdmw.workers.runnable_signals import application_owned, release

TaskFunction = Callable[[threading.Event], object]


class _TaskSignals(QObject):
    finished = Signal(str, int, object, str)
    """lane, generation, result, error ("" on success; "cancelled" when the task stopped)."""


class _AudioTask(QRunnable):
    def __init__(self, lane: str, generation: int, function: TaskFunction, stop_event: threading.Event) -> None:
        super().__init__()
        self.lane, self.generation, self.function, self.stop_event = lane, generation, function, stop_event
        self.signals = application_owned(_TaskSignals)

    def run(self) -> None:
        try:
            try:
                result, error = self.function(self.stop_event), ""
            except RunCancelled:
                result, error = None, "cancelled"
            except Exception as failure:  # noqa: BLE001 - reported to the owner as text
                result, error = None, str(failure) or type(failure).__name__
            if self.stop_event.is_set() and not error:
                result, error = None, "cancelled"
            self.signals.finished.emit(self.lane, self.generation, result, error)
        finally:
            release(self.signals)


@dataclass(slots=True)
class _Lane:
    generation: int = 0
    stop_event: threading.Event | None = None
    busy: bool = False


class AudioStudioTaskRunner(QObject):
    """Runs the studio's off-thread work; see the module docstring for the lane rules."""

    succeeded = Signal(str, object)
    failed = Signal(str, str)
    busy_changed = Signal(str, bool)

    def __init__(self, parent: QObject | None = None, *, max_threads: int = 2) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(1, int(max_threads)))
        self._lanes: dict[str, _Lane] = {}
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def is_busy(self, lane: str) -> bool:
        found = self._lanes.get(lane)
        return bool(found and found.busy)

    def generation(self, lane: str) -> int:
        found = self._lanes.get(lane)
        return found.generation if found else 0

    def submit(self, lane: str, function: TaskFunction) -> int:
        """Starts `function(stop_event)` on a pool thread; returns its generation (0 when closed)."""

        if self._closed:
            return 0
        state = self._lanes.setdefault(lane, _Lane())
        if state.stop_event is not None:
            state.stop_event.set()
        state.generation += 1
        state.stop_event = threading.Event()
        task = _AudioTask(lane, state.generation, function, state.stop_event)
        task.signals.finished.connect(self._deliver)
        if not state.busy:
            state.busy = True
            self.busy_changed.emit(lane, True)
        self._pool.start(task)
        return state.generation

    def cancel(self, lane: str = "") -> None:
        """Stops the task on `lane` (every lane when empty); its result, if any, is dropped."""

        for name, state in self._lanes.items():
            if lane and name != lane:
                continue
            if state.stop_event is not None:
                state.stop_event.set()
            state.generation += 1
            if state.busy:
                state.busy = False
                self.busy_changed.emit(name, False)

    def shutdown(self) -> None:
        """Nonblocking: stops everything and rejects every later result."""

        if self._closed:
            return
        self.cancel()
        self._closed = True
        self._pool.clear()

    def wait_for_done(self, msecs: int = 30_000) -> bool:
        """Test and teardown helper: waits for the pool's threads, without delivering anything itself."""

        return self._pool.waitForDone(int(msecs))

    @Slot(str, int, object, str)
    def _deliver(self, lane: str, generation: int, result: object, error: str) -> None:
        state = self._lanes.get(lane)
        if self._closed or state is None or generation != state.generation:
            return
        state.stop_event = None
        if state.busy:
            state.busy = False
            self.busy_changed.emit(lane, False)
        if error == "cancelled":
            return
        if error:
            self.failed.emit(lane, error)
        else:
            self.succeeded.emit(lane, result)


__all__ = ["AudioStudioTaskRunner", "TaskFunction"]
