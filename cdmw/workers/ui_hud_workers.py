"""Background work for the UI & HUD Studio: one small bounded pool, request ids, cancellation.

`UiHudTaskRunner` runs plain callables (indexing the game's UI files, parsing a
stylesheet, scanning DMM's mods, building an export) on its own `QThreadPool` and
delivers results to the GUI thread through queued signals. Every submission has a
channel (``"index"``, ``"css"``, ``"export"``...) and a request id:

- a newer submission on the same channel cancels the older one's `threading.Event`
  before it reaches its expensive stage, and the older result is dropped as stale;
- `cancel(channel)` and `shutdown()` set the events; a task checks its event between
  stages and raises or returns early;
- results are published only for the channel's current request id, so a late result
  can never overwrite newer state, and nothing is delivered after `shutdown()`.

Tasks receive their `threading.Event` and must not touch widgets; `QPixmap` is made by
the receiver on the GUI thread.
"""

from __future__ import annotations

import itertools
import threading
from typing import Callable, Optional

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from cdmw.workers.runnable_signals import application_owned, release

__all__ = ["UiHudTaskRunner"]

#: Small: the studio's tasks are I/O-light, and a sprite flood must not starve the shell.
MAX_THREADS = 2


class _TaskSignals(QObject):
    done = Signal(str, int, object)
    failed = Signal(str, int, str)


class _Task(QRunnable):
    def __init__(self, signals: _TaskSignals, channel: str, request: int, fn: Callable, stop: threading.Event):
        super().__init__()
        self.setAutoDelete(True)
        self._signals = signals
        self._channel = channel
        self._request = request
        self._fn = fn
        self._stop = stop

    def run(self) -> None:  # pragma: no cover - exercised through the runner in tests
        signals = self._signals
        try:
            if self._stop.is_set():
                return
            try:
                result = self._fn(self._stop)
            except Exception as exc:  # noqa: BLE001 - every failure reaches the owner as text
                if not self._stop.is_set():
                    signals.failed.emit(self._channel, self._request, str(exc) or type(exc).__name__)
                return
            if not self._stop.is_set():
                signals.done.emit(self._channel, self._request, result)
        finally:
            self._fn = None
            release(signals)


class UiHudTaskRunner(QObject):
    """Owns the studio's pool. Signals: ``finished(channel, result)``, ``failed(channel, message)``."""

    finished = Signal(str, object)
    failed = Signal(str, str)

    def __init__(self, parent: Optional[QObject] = None, *, max_threads: int = MAX_THREADS) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(1, int(max_threads)))
        self._ids = itertools.count(1)
        self._current: dict[str, tuple[int, threading.Event]] = {}
        self._closed = False

    # --- submission ---------------------------------------------------------------

    def submit(self, channel: str, fn: Callable[[threading.Event], object]) -> int:
        """Run ``fn(stop_event)`` for `channel`, cancelling the channel's earlier request."""

        if self._closed:
            return 0
        self.cancel(channel)
        request = next(self._ids)
        stop = threading.Event()
        self._current[channel] = (request, stop)
        signals = application_owned(_TaskSignals)
        signals.done.connect(self._deliver)
        signals.failed.connect(self._deliver_failure)
        self._pool.start(_Task(signals, channel, request, fn, stop))
        return request

    def cancel(self, channel: str) -> None:
        current = self._current.pop(channel, None)
        if current is not None:
            current[1].set()

    def busy(self, channel: str) -> bool:
        return channel in self._current

    def current_request(self, channel: str) -> int:
        current = self._current.get(channel)
        return current[0] if current is not None else 0

    def shutdown(self, *, wait_ms: int = 0) -> bool:
        """Cancel everything and stop delivering; optionally wait briefly for the pool."""

        self._closed = True
        for channel in list(self._current):
            self.cancel(channel)
        self._pool.clear()
        if wait_ms > 0:
            return bool(self._pool.waitForDone(int(wait_ms)))
        return self._pool.activeThreadCount() == 0

    def wait(self, msecs: int = 5000) -> bool:
        return bool(self._pool.waitForDone(int(msecs)))

    # --- delivery (GUI thread) -----------------------------------------------------

    def _is_current(self, channel: str, request: int) -> bool:
        current = self._current.get(channel)
        return not self._closed and current is not None and current[0] == request

    @Slot(str, int, object)
    def _deliver(self, channel: str, request: int, result: object) -> None:
        if not self._is_current(channel, request):
            return  # stale: a newer request or a cancel replaced it
        self._current.pop(channel, None)
        self.finished.emit(channel, result)

    @Slot(str, int, str)
    def _deliver_failure(self, channel: str, request: int, message: str) -> None:
        if not self._is_current(channel, request):
            return
        self._current.pop(channel, None)
        self.failed.emit(channel, message)
