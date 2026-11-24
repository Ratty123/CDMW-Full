"""Preview in Live Edit / Clear Live Preview: CDMW -> game, one preview at a time.

A studio's button captures a :class:`~cdmw.services.live_link_service.PreviewSpec` on the UI
thread (paths, values, a prepared plan) and hands it here. Staging (encoding DDS, copying a
model), sending and waiting for Live Edit's answer run on a latest-wins worker lane: a newer
preview stops an older one that has not been sent yet. A preview already sent is never sent
again; if its answer does not come, the user is told it may still apply once.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMenu, QToolButton, QWidget

from cdmw.services import live_link_service as service
from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.ui.live_link.hub import live_link_hub
from cdmw.ui.live_link.routing import report_status
from cdmw.workers.game_table_workers import GameTableLane

SpecProvider = Callable[[], "service.PreviewSpec | str"]


class LiveLinkPreviews(QObject):
    """The shell's one preview lane."""

    busy_changed = Signal(bool)
    finished = Signal(object)  # PreviewOutcome

    def __init__(self, controller, parent: QObject | None = None, *, synchronous: bool = False) -> None:
        super().__init__(parent)
        self._controller = controller
        self.lane = GameTableLane("live link preview", synchronous=synchronous, parent=self)
        self.lane.completed.connect(self._completed)
        self.lane.failed.connect(self._failed)
        self.lane.cancelled.connect(lambda _generation: self._report(service.PreviewOutcome("cancelled", "Preview cancelled.")))
        self.lane.busy_changed.connect(self.busy_changed.emit)
        self.last: service.PreviewOutcome | None = None
        #: The newest accepted preview that staged a mod: "Keep Last Preview as a Mod" promotes it.
        self.last_staged_mod: tuple[str, str] | None = None
        self._labels: dict[int, str] = {}

    @property
    def busy(self) -> bool:
        return self.lane.busy

    def send(self, spec: service.PreviewSpec) -> int:
        """Stage and send ``spec`` off the UI thread; returns the lane generation (0 when refused)."""

        snapshot = live_link_hub().snapshot
        if not snapshot.connected:
            self._report(service.PreviewOutcome("not_ready", "Crimson Live Edit is not connected over Live Link."))
            return 0
        request = self._controller.request()

        def task(log, stop_event):
            return service.run_preview(request, snapshot, spec, stop_event=stop_event, log=log)

        report_status(self._window(), f"Sending {spec.label or spec.op} to Crimson Live Edit...")
        generation = self.lane.submit(task)
        self._labels = {generation: spec.label or spec.op}
        return generation

    def clear(self) -> int:
        return self.send(service.PreviewSpec("clear", {}, label="Clear Live Preview"))

    def request_shutdown(self) -> None:
        self.lane.request_shutdown()

    def iter_shutdown_workers(self):
        return self.lane.iter_shutdown_workers()

    def _window(self):
        return getattr(self._controller, "window", None)

    def _completed(self, generation: int, outcome) -> None:
        if self.lane.is_current(generation):
            if outcome.accepted and outcome.staged_path.casefold().endswith("manifest.json"):
                self.last_staged_mod = (outcome.staged_path, self._labels.get(generation, "Live preview"))
            self._report(outcome)

    def _failed(self, generation: int, message: str) -> None:
        if self.lane.is_current(generation):
            self._report(service.PreviewOutcome("failed", message))

    def _report(self, outcome) -> None:
        self.last = outcome
        if outcome.accepted:
            message = f"Crimson Live Edit: {outcome.reason or 'preview applied.'}"
        elif outcome.timed_out:
            message = outcome.reason
        else:
            message = f"Crimson Live Edit did not apply the preview ({outcome.code}): {outcome.reason}"
        report_status(self._window(), message, error=not outcome.accepted)
        self.finished.emit(outcome)


def previews():
    controller = live_link_hub().controller
    return getattr(controller, "previews", None)


class LiveLinkPreviewProvider:
    """What :mod:`cdmw.services.live_link` hands out (Blender Bridge's "Also Preview in Live Edit").

    Built on the UI thread with the hub and lane already in hand, so ``available()`` only reads
    the last published snapshot and is safe from a worker. ``preview`` uses the Mesh Editor's own
    geometry spec and the shell's one lane, exactly as its "Preview in Live Edit" button does.
    """

    def __init__(self, hub, lane: LiveLinkPreviews) -> None:
        self._hub = hub
        self._lane = lane

    def available(self) -> bool:
        snapshot = self._hub.snapshot
        return bool(snapshot.connected and "import" in snapshot.ops)

    def preview(self, tab) -> None:
        from cdmw.ui.live_link.studio_previews import mesh_geometry_spec

        spec = mesh_geometry_spec(tab)
        if isinstance(spec, str):
            raise RuntimeError(spec)
        if not self._lane.send(spec):
            last = self._lane.last
            raise RuntimeError(last.reason if last is not None else "Crimson Live Edit is not connected over Live Link.")


class PreviewInLiveEditButton(QToolButton):
    """A studio's "Preview in Live Edit" with "Clear Live Preview" beside it; hidden unless connected."""

    def __init__(self, provider: SpecProvider, *, op: str, label: str = "Preview in Live Edit",
                 parent: QWidget | None = None, extra: tuple[tuple[str, SpecProvider, str], ...] = ()) -> None:
        super().__init__(parent)
        self.setObjectName(f"LiveLinkPreview_{op}")
        self.setText(label)
        self.setToolTip("Show this edit on the item in the running game, through Crimson Live Edit. Nothing is "
                        "saved or installed; Clear Live Preview puts the item back.")
        self.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self._provider = provider
        self._op = op
        self._extra = extra
        menu = QMenu(self)
        for text, extra_provider, _extra_op in extra:
            action = menu.addAction(text)
            action.triggered.connect(lambda _checked=False, chosen=extra_provider: self.send_from(chosen))
        clear = menu.addAction("Clear Live Preview")
        clear.triggered.connect(self.clear)
        self.setMenu(menu)
        self.clicked.connect(lambda _checked=False: self.send_from(self._provider))
        self.last_message = ""
        hub = live_link_hub()
        hub.snapshot_changed.connect(self._snapshot_changed)
        self._snapshot_changed(hub.snapshot)

    def _snapshot_changed(self, snapshot) -> None:
        self.setVisible(bool(snapshot.connected and self._op in snapshot.ops))

    def send_from(self, provider: SpecProvider) -> int:
        lane = previews()
        if lane is None:
            self.last_message = "Live Link is not running in this window."
            return 0
        try:
            spec = provider()
        except Exception as exc:  # A studio that cannot describe its edit says why instead of sending.
            spec = str(exc)
        if isinstance(spec, str):
            self.last_message = spec
            report_status(self.window(), translate_active_ui_text(spec), error=True)
            return 0
        return lane.send(spec)

    def clear(self) -> int:
        lane = previews()
        return lane.clear() if lane is not None else 0


__all__ = ["LiveLinkPreviewProvider", "LiveLinkPreviews", "PreviewInLiveEditButton", "previews"]
