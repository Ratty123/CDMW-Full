"""One cancellable background job at a time for the project, conflict and health pages.

`ProjectJobRunner` runs `job(stop_event, log)` on a plain Python thread and delivers its
result through a queued signal to the GUI thread. Each start has a generation: starting a
new job, `cancel` and `request_shutdown` set the running job's stop event and bump the
generation, so a late result is rejected (and the job stops at its next cancellation
check instead of running to the end). Request data must be immutable or copied before
`start`; nothing here touches widgets off the GUI thread.

A job started with `commits=True` writes something whose publish is a commit point. A
cancel then only asks it to stop: the page keeps waiting and reports what really
happened (cancelled before the commit, or finished), never "Cancelled." for a write that
landed.

`request_shutdown` never blocks; `wait` lets a test or the application's shutdown
observe the thread ending.
"""

from __future__ import annotations

import threading
from typing import Callable, Optional

from PySide6.QtCore import QObject, Signal

from cdmw.domain.cancellation import RunCancelled

Job = Callable[[threading.Event, Callable[[str], None]], object]


class _Relay(QObject):
    done = Signal(int, str, bool, object)
    message = Signal(int, str)


class ProjectJobRunner(QObject):
    #: generation, job name, result
    finished = Signal(int, str, object)
    #: generation, job name, message ("" message never; cancelled jobs report "cancelled")
    failed = Signal(int, str, str)
    #: generation, job name
    cancelled = Signal(int, str)
    log = Signal(str)
    busy_changed = Signal(bool)

    def __init__(self, parent: Optional[QObject] = None, *, name: str = "cdmw-project-job") -> None:
        super().__init__(parent)
        self._name = name
        self._generation = 0
        self._stop: Optional[threading.Event] = None
        self._thread: Optional[threading.Thread] = None
        self._job_name = ""
        self._commits = False
        self._closed = False
        self._relay = _Relay(self)
        self._relay.done.connect(self._delivered)
        self._relay.message.connect(self._logged)

    @property
    def busy(self) -> bool:
        return self._stop is not None

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def job_name(self) -> str:
        return self._job_name if self.busy else ""

    @property
    def stopping(self) -> bool:
        """A committing job was asked to stop and has not reported yet."""

        return self._stop is not None and self._stop.is_set()

    def start(self, job_name: str, job: Job, *, commits: bool = False) -> int:
        """Run `job` off the GUI thread; a running job is cancelled first."""

        if self._closed or (self._commits and self.busy):
            return 0  # a write is still finishing; it is never superseded mid-commit
        was_busy = self.busy
        self._cancel_running()
        self._generation += 1
        generation = self._generation
        stop = threading.Event()
        self._stop = stop
        self._job_name = job_name
        self._commits = bool(commits)
        relay = self._relay

        def log(message: str) -> None:
            if not stop.is_set():
                try:
                    relay.message.emit(generation, str(message))
                except RuntimeError:
                    pass

        def run() -> None:
            try:
                result, ok = job(stop, log), True
            except RunCancelled:
                result, ok = "cancelled", False
            except Exception as exc:  # noqa: BLE001 - reported to the page, never raised into Qt
                result, ok = f"{exc}" or type(exc).__name__, False
            if stop.is_set() and ok and not commits:
                result, ok = "cancelled", False
            try:
                relay.done.emit(generation, job_name, ok, result)
            except RuntimeError:
                pass  # the owner was deleted while this ran

        thread = threading.Thread(target=run, name=f"{self._name}-{job_name}", daemon=True)
        self._thread = thread
        thread.start()
        if not was_busy:
            self.busy_changed.emit(True)
        return generation

    def _cancel_running(self) -> None:
        if self._stop is not None:
            self._stop.set()

    def cancel(self) -> None:
        """Stop the running job; its result, if it still arrives, is dropped."""

        if self._stop is None:
            return
        self._cancel_running()
        if self._commits:
            self.log.emit("Stopping... a write already under way finishes or rolls back first.")
            return
        generation, name = self._generation, self._job_name
        self._generation += 1
        self._stop = None
        self.cancelled.emit(generation, name)
        self.busy_changed.emit(False)

    def request_shutdown(self) -> None:
        """Nonblocking: cancel, and accept no further jobs or results."""

        self._closed = True
        if self._stop is not None:
            self._cancel_running()
            self._generation += 1
            self._stop = None

    def wait(self, timeout: float = 5.0) -> bool:
        """Whether the last job's thread has ended within `timeout` seconds."""

        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def _logged(self, generation: int, message: str) -> None:
        if generation == self._generation and not self._closed:
            self.log.emit(message)

    def _delivered(self, generation: int, job_name: str, ok: bool, result: object) -> None:
        if generation != self._generation or self._closed:
            return  # stale: a newer job, a cancel or shutdown replaced it
        self._stop = None
        self._commits = False
        self.busy_changed.emit(False)
        if ok:
            self.finished.emit(generation, job_name, result)
        elif result == "cancelled":
            self.cancelled.emit(generation, job_name)
        else:
            self.failed.emit(generation, job_name, str(result))


__all__ = ["Job", "ProjectJobRunner"]
