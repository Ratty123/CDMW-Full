"""Background work for Morph & Refit's host-side dialogs and panels.

One :class:`RefitBackgroundRunner` per owner widget. Each request gets a new
generation; a result reaches the owner only through a queued call on the UI
thread and only while its generation is current, so a newer request, or
``invalidate()`` when the owner closes, makes it stale. Running threads are
retained at module level until Qt reports them finished, so closing a dialog
never destroys a running thread.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QThread, Slot

from cdmw.workers.thread_lifetime import release_worker_after_thread
from cdmw.workers.utility_workers import UtilityWorker

_LIVE: set = set()


class _Relay(QObject):
    """Lives on the UI thread; worker signals reach it through queued calls."""

    def __init__(self, on_outcome, on_ended):
        super().__init__()
        self._on_outcome = on_outcome
        self._on_ended = on_ended

    @Slot(object)
    def receive(self, outcome) -> None:
        self._on_outcome(outcome)

    @Slot()
    def ended(self) -> None:
        self._on_ended()


class RefitBackgroundRunner:
    def __init__(self, on_busy_changed: Callable[[], None] | None = None):
        self._generation = 0
        self._running: list[tuple[QThread, UtilityWorker]] = []
        self._on_busy_changed = on_busy_changed

    @property
    def busy(self) -> bool:
        return bool(self._running)

    @property
    def generation(self) -> int:
        return self._generation

    def start(self, task: Callable[[Callable, object], object], done: Callable[[object], None],
              failed: Callable[[str], None]) -> int:
        """Run ``task(log, stop_event)`` on a worker thread; deliver one current result.

        An earlier request is made stale and asked to stop, so it does not keep
        spending CPU or memory on a result nobody will see.
        """
        for _thread, previous in tuple(self._running):
            previous.stop()
        self._generation += 1
        generation = self._generation
        worker = UtilityWorker(task, task_accepts_cancel=True)
        thread = QThread()

        def outcome(result, g=generation):
            if g != self._generation:
                return
            if result.kind in {"completed", "committed"}:
                done(result.value)
            else:
                failed(result.message or "The request was cancelled.")

        def ended():
            _LIVE.discard((thread, relay))
            self._running = [row for row in self._running if row[0] is not thread]
            thread.deleteLater()
            relay.deleteLater()
            if self._on_busy_changed is not None:
                try:
                    self._on_busy_changed()
                except RuntimeError:
                    pass  # owner already deleted

        relay = _Relay(outcome, ended)
        _LIVE.add((thread, relay))
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.outcome.connect(relay.receive)
        worker.finished.connect(thread.quit)
        release_worker_after_thread(thread, worker)
        thread.finished.connect(relay.ended)
        self._running.append((thread, worker))
        if self._on_busy_changed is not None:
            self._on_busy_changed()
        thread.start()
        return generation

    def invalidate(self) -> None:
        """Drop every late result and ask running work to stop; returns at once."""
        self._generation += 1
        for _thread, worker in tuple(self._running):
            worker.stop()


def live_background_threads() -> int:
    return len(_LIVE)


__all__ = ["RefitBackgroundRunner", "live_background_threads"]
