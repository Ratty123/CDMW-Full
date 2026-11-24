"""Live Link's poller: every file read and write happens off the UI thread.

:class:`LiveLinkPoller` is the UI-thread owner. :meth:`LiveLinkPoller.refresh` captures an
immutable :class:`~cdmw.services.live_link_service.LiveLinkRequest` and runs one read-only
probe on the thread pool. Only when that probe finds Crimson Live Edit installed with
``LiveLink=1`` does the poller start its own QThread, which polls the mailbox (500 ms while
Live Edit is connected, 2 s while it waits for the game), writes CDMW's heartbeat and takes
"Open in CDMW" handoffs. With Live Edit absent or Live Link off there is no thread, no timer
and no write.

Every request carries a generation; a result of an older one is dropped on the owner's
thread. :meth:`LiveLinkPoller.request_shutdown` returns at once: it invalidates late results,
stops the timer on the poll thread and asks that thread to quit, and keeps the QThread until
it has finished so the shell's close controller can wait for it (``iter_shutdown_workers``).
"""

from __future__ import annotations

import threading
from typing import Optional

from PySide6.QtCore import QObject, QRunnable, QThread, QThreadPool, QTimer, Signal, Slot

from cdmw.services import live_link_service as service
from cdmw.workers.runnable_signals import application_owned, release
from cdmw.workers.thread_lifetime import release_worker_after_thread

CONNECTED_INTERVAL_MS = 500
WAITING_INTERVAL_MS = 2000


class _ProbeSignals(QObject):
    completed = Signal(int, object)


class LiveLinkProbeTask(QRunnable):
    """One read-only probe on the thread pool."""

    def __init__(self, generation: int, request: service.LiveLinkRequest, stop_event: threading.Event) -> None:
        super().__init__()
        self.generation, self.request, self.stop_event = generation, request, stop_event
        self.signals = application_owned(_ProbeSignals)

    def run(self) -> None:
        try:
            try:
                snapshot = service.probe(self.request)
            except Exception as exc:  # Reported in the chip; a probe never raises into the pool.
                snapshot = service.LiveLinkSnapshot("unreadable", f"Live Link could not check Crimson Live Edit: {exc}",
                                                    game_root=self.request.game_root)
            if not self.stop_event.is_set():
                self.signals.completed.emit(self.generation, snapshot)
        finally:
            release(self.signals)


class _TaskSignals(QObject):
    completed = Signal(object)
    failed = Signal(str)


class LiveLinkTask(QRunnable):
    """One blocking Live Link job (a promotion) on the thread pool."""

    def __init__(self, work) -> None:
        super().__init__()
        self.work = work
        self.signals = application_owned(_TaskSignals)

    def run(self) -> None:
        try:
            try:
                result = self.work()
            except Exception as exc:
                self.signals.failed.emit(str(exc))
            else:
                self.signals.completed.emit(result)
        finally:
            release(self.signals)


class LiveLinkPollWorker(QObject):
    """Lives on the poll thread; owns the timer and the session."""

    polled = Signal(int, object)  # generation, (snapshot, handoffs, dropped)

    def __init__(self) -> None:
        super().__init__()
        self._session = service.LiveLinkSession()
        self._timer: Optional[QTimer] = None
        self._request: Optional[service.LiveLinkRequest] = None
        self._generation = 0
        self._stopped = False

    @Slot(int, object)
    def configure(self, generation: int, request: object) -> None:
        if self._stopped:
            return
        self._generation, self._request = int(generation), request
        if self._timer is None:
            self._timer = QTimer(self)
            self._timer.setSingleShot(False)
            self._timer.timeout.connect(self._tick)
        self._timer.start(WAITING_INTERVAL_MS)
        self._tick()

    @Slot()
    def stop(self) -> None:
        self._stopped = True
        self._request = None
        if self._timer is not None:
            self._timer.stop()
        thread = self.thread()
        if thread is not None:
            thread.quit()

    @Slot()
    def _tick(self) -> None:
        request, generation = self._request, self._generation
        if self._stopped or request is None:
            return
        try:
            result = self._session.poll(request)
        except Exception as exc:
            result = (service.LiveLinkSnapshot("unreadable", f"Live Link could not read its folder: {exc}",
                                               game_root=request.game_root), [], [])
        if self._stopped:
            return
        interval = CONNECTED_INTERVAL_MS if result[0].connected else WAITING_INTERVAL_MS
        if self._timer is not None and self._timer.interval() != interval:
            self._timer.setInterval(interval)
        self.polled.emit(generation, result)


class LiveLinkPoller(QObject):
    """UI-thread owner of the probe and the poll thread."""

    snapshot_changed = Signal(object)  # LiveLinkSnapshot
    handoffs_received = Signal(object)  # list of validated handoff documents
    _configure_worker = Signal(int, object)
    _stop_worker = Signal()

    def __init__(self, parent: Optional[QObject] = None, *, pool: Optional[QThreadPool] = None) -> None:
        super().__init__(parent)
        self._pool = pool or QThreadPool.globalInstance()
        self._generation = 0
        self._probe_stop: Optional[threading.Event] = None
        self._thread: Optional[QThread] = None
        self._worker: Optional[LiveLinkPollWorker] = None
        self._request: Optional[service.LiveLinkRequest] = None
        self._snapshot = service.LiveLinkSnapshot("no_game_folder", "Choose the game folder first.")
        self._shutdown = False
        self.dropped: list[str] = []

    # ----------------------------------------------------------------- state

    @property
    def snapshot(self) -> service.LiveLinkSnapshot:
        return self._snapshot

    @property
    def polling(self) -> bool:
        return self._thread is not None

    @property
    def generation(self) -> int:
        return self._generation

    def is_current(self, generation: int) -> bool:
        return not self._shutdown and int(generation) == self._generation

    # ----------------------------------------------------------------- requests

    def refresh(self, request: service.LiveLinkRequest) -> int:
        """Check again with ``request`` (a new game folder, Detect, a changed INI); returns its generation."""

        if self._shutdown:
            return 0
        self._generation += 1
        generation = self._generation
        self._request = request
        if self._probe_stop is not None:
            self._probe_stop.set()
        stop = threading.Event()
        self._probe_stop = stop
        task = LiveLinkProbeTask(generation, request, stop)
        task.signals.completed.connect(self._probed)
        self._pool.start(task)
        return generation

    def request_shutdown(self) -> None:
        """Nonblocking: late results are dropped and the poll thread is asked to quit."""

        self._shutdown = True
        self._generation += 1
        if self._probe_stop is not None:
            self._probe_stop.set()
        self._stop_thread()

    def iter_shutdown_workers(self):
        if self._thread is None:
            return ()
        return (("live link poller", self._thread, self._worker),)

    # ----------------------------------------------------------------- internals

    @Slot(int, object)
    def _probed(self, generation: int, snapshot: object) -> None:
        if not self.is_current(generation):
            return
        self._publish(snapshot)
        install = getattr(snapshot, "install", None)
        wanted = bool(install and install.asi_present and install.live_link and snapshot.state != "unreadable")
        if wanted:
            self._ensure_thread()
            self._configure_worker.emit(generation, self._request)
        else:
            self._stop_thread()

    @Slot(int, object)
    def _polled(self, generation: int, result: object) -> None:
        if not self.is_current(generation):
            return
        snapshot, handoffs, dropped = result
        self._publish(snapshot)
        if dropped:
            self.dropped = (self.dropped + list(dropped))[-20:]
        if handoffs:
            self.handoffs_received.emit(list(handoffs))

    def _publish(self, snapshot) -> None:
        if snapshot != self._snapshot:
            self._snapshot = snapshot
            self.snapshot_changed.emit(snapshot)

    def _ensure_thread(self) -> None:
        if self._thread is not None:
            return
        thread = QThread(self)
        thread.setObjectName("live-link-poller")
        worker = LiveLinkPollWorker()
        worker.moveToThread(thread)
        self._configure_worker.connect(worker.configure)
        self._stop_worker.connect(worker.stop)
        worker.polled.connect(self._polled)
        thread.finished.connect(self._thread_finished)
        release_worker_after_thread(thread, worker)
        self._thread, self._worker = thread, worker
        thread.start()

    def _stop_thread(self) -> None:
        if self._thread is None:
            return
        self._stop_worker.emit()

    @Slot()
    def _thread_finished(self) -> None:
        thread = self.sender()
        if thread is not None and thread is not self._thread:
            return
        worker = self._worker
        if worker is not None:
            try:
                self._configure_worker.disconnect(worker.configure)
                self._stop_worker.disconnect(worker.stop)
            except (RuntimeError, TypeError):
                pass
        self._thread, self._worker = None, None
        # A request that arrived while the old thread wound down starts a fresh one.
        if not self._shutdown and self._request is not None and self._snapshot.install is not None \
                and self._snapshot.install.live_link and self._snapshot.install.asi_present:
            self._ensure_thread()
            self._configure_worker.emit(self._generation, self._request)


__all__ = ["CONNECTED_INTERVAL_MS", "LiveLinkPollWorker", "LiveLinkPoller", "LiveLinkProbeTask", "LiveLinkTask",
           "WAITING_INTERVAL_MS"]
