"""Poll a Blender Bridge link off the UI thread.

`BlenderBridgePollWorker.run` loops on its own QThread: it reads the link's
mailbox and heartbeats every `interval` seconds and emits `changed` through a
queued connection with its generation, so the owner drops results from a
worker it already replaced. `stop()` returns at once; the loop notices within
one interval and emits `finished`. A poll that fails is tried again: a virus
scanner or a full disk holds files up for a moment, and nothing else would ever
start the loop again. The owner hears about it once the trouble lasts.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot

DEFAULT_INTERVAL_SECONDS = 0.25
#: Failed polls in a row before the owner is told.
FAILURES_BEFORE_REPORT = 5


class BlenderBridgePollWorker(QObject):
    #: (generation, {"events": [...], "state": {...}})
    changed = Signal(int, object)
    failed = Signal(int, str)
    finished = Signal()

    def __init__(self, controller: Any, generation: int, *, interval: float = DEFAULT_INTERVAL_SECONDS,
                 revision=None) -> None:
        super().__init__()
        self._controller = controller
        self._generation = int(generation)
        self._interval = float(interval)
        self._revision = revision
        self._stop_event = threading.Event()

    @property
    def generation(self) -> int:
        return self._generation

    def stop(self) -> None:
        self._stop_event.set()

    def is_stopping(self) -> bool:
        return self._stop_event.is_set()

    @Slot()
    def run(self) -> None:
        last_state = None
        last_active_at = 0.0
        failures = 0
        try:
            while not self._stop_event.is_set():
                try:
                    events = self._controller.poll()
                    revision = self._revision() if callable(self._revision) else None
                    state = self._controller.state(mesh_revision=revision)
                except Exception as exc:  # noqa: BLE001 - reported to the owner when it keeps failing
                    failures += 1
                    if failures == FAILURES_BEFORE_REPORT and not self._stop_event.is_set():
                        self.failed.emit(self._generation, f"{type(exc).__name__}: {exc}")
                    self._stop_event.wait(self._interval * min(failures, 8))
                    continue
                failures = 0
                if events:
                    last_active_at = time.monotonic()
                if (events or state != last_state) and not self._stop_event.is_set():
                    self.changed.emit(self._generation, {"events": events, "state": state})
                    last_state = state
                if state.get("link") in {"closed", "faulted", "blender_missing", "blender_closed"} and not events:
                    # A finished link only changes when the user starts Edit in Blender again.
                    if self._stop_event.wait(self._interval * 8):
                        break
                    continue
                wait_for = min(self._interval, 0.05) if (time.monotonic() - last_active_at) < 2.0 else self._interval
                self._stop_event.wait(wait_for)
        finally:
            self.finished.emit()


__all__ = ["BlenderBridgePollWorker", "DEFAULT_INTERVAL_SECONDS", "FAILURES_BEFORE_REPORT"]
