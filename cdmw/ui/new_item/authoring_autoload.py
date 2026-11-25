"""Lazy, off-thread loading of the studio's authoring indexes (no manual "Load" clicks).

A visible page says which indexes it needs (``want``); the loader starts them one at a
time on the controller's existing worker lane (``start_authoring_index``), never while
another operation runs. Results arrive through the controller's usual queued signals,
which already reject a result from an older snapshot. When a page hides, loads only it
wanted are withdrawn and an in-flight one is cancelled through ``cancel_operation``
before it holds the lane for a step the author left; it resumes when the page returns.
A failed or cancelled index shows its Retry button again.
"""

from __future__ import annotations

from typing import Dict, Iterable, List

from PySide6.QtCore import QObject, QTimer, Signal

from cdmw.domain.new_item.step4_rules import (
    CANCELLED,
    FAILED,
    LOADING,
    PENDING,
    READY,
    AuthoringIndexQueue,
)

_LANE = "authoring-index"


class AuthoringIndexAutoLoader(QObject):
    """One per studio controller; see :func:`authoring_autoloader`."""

    #: (kind, state, message)
    state_changed = Signal(str, str, str)

    def __init__(self, controller) -> None:
        super().__init__(controller if isinstance(controller, QObject) else None)
        self._controller = controller
        self.queue = AuthoringIndexQueue()
        self._wants: Dict[str, List[str]] = {}
        self._buttons: Dict[str, list] = {}
        self._stopped = False
        controller.authoring_index_ready.connect(self._ready)
        controller.authoring_index_failed.connect(self._failed)
        controller.busy_changed.connect(self._busy_changed)
        controller.snapshot_ready.connect(self._snapshot_ready)

    # ------------------------------------------------------------------ requests

    def want(self, owner: str, kinds: Iterable[str]) -> None:
        """``owner`` (a page) now needs ``kinds``; start what is not loaded yet."""

        if self._stopped:
            return
        kinds = [str(kind) for kind in kinds]
        self._wants[owner] = kinds
        self.queue.want(kinds)
        for kind in kinds:
            self._publish(kind)
        self._schedule()

    def release(self, owner: str) -> None:
        """``owner`` hid: withdraw its wants; cancel its in-flight load if nobody else needs it."""

        self._wants.pop(owner, None)
        keep = {kind for kinds in self._wants.values() for kind in kinds}
        cancel = self.queue.withdraw(keep)
        if cancel is not None:
            cancel_operation = getattr(self._controller, "cancel_operation", None)
            if callable(cancel_operation):
                cancel_operation(_LANE)

    def retry(self, kind: str) -> None:
        self.queue.retry(kind)
        self._publish(kind)
        self._schedule()

    def bind_retry_button(self, kind: str, button) -> None:
        """Show ``button`` (an editor's old Load button) only when ``kind`` failed or was cancelled.

        The button keeps its own click handler, so a click still starts that index directly;
        the loader records the result like any other."""

        button.setProperty("autoloadText", button.text())
        self._buttons.setdefault(kind, []).append(button)
        self._apply_button(kind, button)

    def stop(self) -> None:
        """Studio shutdown: start nothing more; cancel a load this loader started."""

        self._stopped = True
        if any(state == LOADING for state in self.queue.states.values()):
            cancel_operation = getattr(self._controller, "cancel_operation", None)
            if callable(cancel_operation):
                cancel_operation(_LANE)

    # ------------------------------------------------------------------ lane

    def _schedule(self) -> None:
        QTimer.singleShot(0, self, self._pump)

    def _pump(self) -> None:
        if self._stopped or getattr(self._controller, "snapshot", None) is None:
            return
        if getattr(self._controller, "busy", False):
            return
        kind = self.queue.next()
        if kind is None:
            return
        self.queue.started(kind)
        self._publish(kind)
        if not self._controller.start_authoring_index(kind):
            # The lane refused (busy or no snapshot): wait for the next idle.
            self.queue.states[kind] = PENDING
            self._publish(kind)

    def _ready(self, kind: str, _result) -> None:
        # Also a load the author started with an old Load button.
        self.queue.finished(kind)
        self._publish(kind)
        self._schedule()

    def _failed(self, kind: str, message: str) -> None:
        if kind in self.queue.states:
            self.queue.failed(kind, message)
            self._publish(kind)
        self._schedule()

    def _busy_changed(self, busy: bool) -> None:
        if busy:
            return
        # Idle with a kind still loading: it was cancelled (no result, no error).
        kind = self.queue.lane_idle()
        if kind is not None:
            self._publish(kind)
        self._schedule()

    def _snapshot_ready(self) -> None:
        self.queue.reset()
        for kind in list(self.queue.states):
            self._publish(kind)
        self._schedule()

    def _publish(self, kind: str) -> None:
        state = self.queue.state(kind)
        self.state_changed.emit(kind, state, self.queue.messages.get(kind, ""))
        for button in self._buttons.get(kind, ()):
            self._apply_button(kind, button)

    def _apply_button(self, kind: str, button) -> None:
        state = self.queue.state(kind)
        retry = state in (FAILED, CANCELLED)
        try:
            button.setVisible(retry)
            button.setText("Retry loading" if retry else str(button.property("autoloadText") or button.text()))
        except RuntimeError:  # The editor was deleted with its page.
            pass


def authoring_autoloader(controller) -> AuthoringIndexAutoLoader:
    """The controller's shared loader, created on first use."""

    loader = getattr(controller, "_authoring_autoloader", None)
    if loader is None:
        loader = AuthoringIndexAutoLoader(controller)
        controller._authoring_autoloader = loader
    return loader


__all__ = ["AuthoringIndexAutoLoader", "authoring_autoloader", "READY"]
