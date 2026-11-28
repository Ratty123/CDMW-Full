"""Lazy container for optional shell tools."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QHideEvent, QShowEvent
from PySide6.QtWidgets import QLabel, QProgressBar, QVBoxLayout, QWidget


class _LazyToolPrepareWorker(QObject):
    """Run import-only preparation without occupying the GUI thread."""

    done = Signal()

    def __init__(self, prepare: Callable[[], None], owner_thread: QThread) -> None:
        super().__init__()
        self._prepare = prepare
        self._owner_thread = owner_thread

    @Slot()
    def run(self) -> None:
        try:
            if not QThread.currentThread().isInterruptionRequested():
                self._prepare()
        except Exception:
            # The owning factory remains the authority for import errors and
            # preserves its existing unavailable/error presentation.
            pass
        finally:
            self.done.emit()

    @Slot()
    def return_to_owner_thread(self) -> None:
        current_thread = QThread.currentThread()
        if self.thread() is current_thread:
            self.moveToThread(self._owner_thread)
        current_thread.quit()


def _has_construction_steps(widget: QWidget) -> bool:
    return callable(getattr(widget, "continue_construction", None)) and not getattr(
        widget, "construction_complete", True
    )


class LazyToolTab(QWidget):
    """Construct one optional tool widget when its tab first becomes visible or used."""

    loading_changed = Signal(bool)

    def __init__(
        self,
        factory: Callable[[], QWidget],
        *,
        prepare: Callable[[], None] | None = None,
        prepare_ui: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._factory: Callable[[], QWidget] | None = factory
        self._prepare = prepare
        self._prepare_ui = prepare_ui
        self._widget: QWidget | None = None
        self._pending_widget: QWidget | None = None
        # True once the widget was published for use, not only to shut it down.
        self._published_for_use = False
        self._created_callbacks: list[Callable[[QWidget], None]] = []
        self._creating = False
        self._load_requested = False
        self._load_requires_visible = False
        self._loading_emitted = False
        self._child_loading = False
        self._next_load_step: Callable[[], None] | None = None
        self._load_timer = QTimer(self)
        self._load_timer.setSingleShot(True)
        self._load_timer.timeout.connect(self._run_load_step)
        self._shutdown_requested = False
        self._shutdown_called = False
        self._prepare_thread: QThread | None = None
        self._prepare_worker: _LazyToolPrepareWorker | None = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._loading_widget = QWidget(self)
        self._loading_widget.setObjectName("LazyToolLoadingState")
        loading_layout = QVBoxLayout(self._loading_widget)
        loading_layout.addStretch(1)
        self._loading_label = QLabel("Opening tool...", self._loading_widget)
        self._loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        loading_layout.addWidget(self._loading_label)
        self._loading_progress = QProgressBar(self._loading_widget)
        self._loading_progress.setObjectName("LazyToolLoadingProgress")
        self._loading_progress.setRange(0, 0)
        self._loading_progress.setTextVisible(False)
        self._loading_progress.setFixedWidth(240)
        loading_layout.addWidget(
            self._loading_progress,
            alignment=Qt.AlignmentFlag.AlignHCenter,
        )
        loading_layout.addStretch(1)
        self._loading_widget.hide()
        self._layout.addWidget(self._loading_widget)

    def is_loading(self) -> bool:
        if self._shutdown_requested:
            return False
        if self._child_loading or self._prepare_thread is not None or self._creating:
            return True
        if self._load_requested and self._widget is None:
            return not self._load_requires_visible or self.isVisible()
        return False

    def _sync_loading_state(self) -> None:
        busy = self.is_loading()
        if busy != self._loading_emitted:
            self._loading_emitted = busy
            self.loading_changed.emit(busy)

    @Slot(bool)
    def _handle_child_loading_changed(self, busy: bool) -> None:
        self._child_loading = bool(busy)
        self._sync_loading_state()

    def widget_if_created(self) -> QWidget | None:
        return self._widget

    def when_created(self, callback: Callable[[QWidget], None]) -> None:
        if self._widget is not None:
            callback(self._widget)
        else:
            self._created_callbacks.append(callback)

    def ensure_widget(self) -> QWidget:
        if self._widget is not None:
            return self._widget
        if self._pending_widget is not None and not self._creating:
            # Built in steps and not published yet: finish it now.
            return self._publish_pending_widget()
        if self._creating or self._pending_widget is not None or self._factory is None:
            raise RuntimeError("Lazy tool widget construction re-entered.")
        self._load_requested = True
        self._creating = True
        self._sync_loading_state()
        try:
            widget = self._factory()
            if not isinstance(widget, QWidget):
                raise TypeError("Lazy tool factory must return QWidget.")
            self._pending_widget = widget
            self._factory = None
            widget.hide()
            self._layout.addWidget(widget)
            return self._publish_pending_widget()
        finally:
            self._creating = False
            self._sync_loading_state()

    def request_widget(self, *, require_visible: bool = False) -> None:
        """Begin first-use loading and return before imports or construction run."""

        if self._widget is not None or self._shutdown_requested:
            return
        if self._load_requested:
            # Explicit handoffs may need a hidden tool. A navigation request
            # must not downgrade that requirement or duplicate its preload.
            if not require_visible:
                self._load_requires_visible = False
            if self._next_load_step is not None:
                self._schedule_load_step(self._next_load_step, delay=75 if require_visible else 0)
            self._sync_loading_state()
            return
        self._load_requested = True
        self._load_requires_visible = require_visible
        self._loading_widget.show()
        self._schedule_load_step(self._start_prepare, delay=75 if require_visible else 0)
        self._sync_loading_state()

    def _schedule_load_step(self, step: Callable[[], None], *, delay: int = 0) -> None:
        self._next_load_step = step
        if not self._load_requires_visible or self.isVisible():
            self._load_timer.start(delay)

    @Slot()
    def _run_load_step(self) -> None:
        if self._shutdown_requested or (self._load_requires_visible and not self.isVisible()):
            return
        step, self._next_load_step = self._next_load_step, None
        if step is not None:
            step()

    @Slot()
    def _start_prepare(self) -> None:
        if self._widget is not None or self._pending_widget is not None or self._shutdown_requested:
            return
        if self._prepare is None:
            self._schedule_ui_preparation()
            return
        owner_thread = self.thread()
        thread = QThread()
        worker = _LazyToolPrepareWorker(self._prepare, owner_thread)
        worker.moveToThread(thread)
        worker.done.connect(self._prepare_completed, Qt.ConnectionType.QueuedConnection)
        worker.done.connect(
            worker.return_to_owner_thread,
            Qt.ConnectionType.DirectConnection,
        )
        thread.finished.connect(
            self._prepare_thread_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        thread.started.connect(worker.run)
        self._prepare_thread = thread
        self._prepare_worker = worker
        thread.start(QThread.Priority.LowPriority)
        self._sync_loading_state()

    @Slot()
    def _prepare_completed(self) -> None:
        if self._shutdown_requested or self._widget is not None or self._pending_widget is not None:
            self._sync_loading_state()
            return
        self._schedule_ui_preparation()

    def _schedule_ui_preparation(self) -> None:
        if self._prepare_ui is None:
            self._schedule_load_step(self._construct_requested_widget)
            return
        self._schedule_load_step(self._run_ui_preparation)

    @Slot()
    def _run_ui_preparation(self) -> None:
        if self._shutdown_requested or self._widget is not None or self._pending_widget is not None:
            return
        prepare_ui = self._prepare_ui
        self._prepare_ui = None
        if prepare_ui is not None:
            prepare_ui()
        self._schedule_load_step(self._construct_requested_widget)

    @Slot()
    def _prepare_thread_finished(self) -> None:
        thread = self.sender()
        if isinstance(thread, QThread):
            self._retire_prepare_thread(thread)

    def _retire_prepare_thread(self, thread: QThread) -> None:
        try:
            stopped = thread.wait(0)
        except RuntimeError:
            stopped = True
        if not stopped:
            QTimer.singleShot(1, lambda thread=thread: self._retire_prepare_thread(thread))
            return
        if self._prepare_thread is not thread:
            return
        worker = self._prepare_worker
        self._prepare_thread = None
        self._prepare_worker = None
        if worker is not None:
            worker.deleteLater()
        thread.deleteLater()
        self._sync_loading_state()

    @Slot()
    def _construct_requested_widget(self) -> None:
        if self._shutdown_requested or self._widget is not None or self._pending_widget is not None:
            return
        if self._creating or self._factory is None:
            return
        self._creating = True
        self._sync_loading_state()
        try:
            widget = self._factory()
            if not isinstance(widget, QWidget):
                raise TypeError("Lazy tool factory must return QWidget.")
            self._pending_widget = widget
            self._factory = None
            widget.hide()
        finally:
            self._creating = False
            self._sync_loading_state()
        if _has_construction_steps(widget):
            # Into this container now, while little of it exists: moving it in
            # restyles every widget it holds, so after its last step the move
            # cost its own turn (60 to 160 ms for Textures). What each step
            # builds afterwards is styled as it is made.
            self._attach_pending_widget(widget)
            self._schedule_load_step(self._continue_requested_construction)
            return
        # Moving the finished widget into this container restyles its whole
        # subtree; on its own event-loop turn, not in the constructor's (Model
        # Library held the UI thread 367 ms here in the review).
        self._schedule_load_step(self._attach_requested_widget)

    @Slot()
    def _continue_requested_construction(self) -> None:
        """A tool that builds in steps (`continue_construction()`) gets one
        event-loop turn per step, then the attach step."""

        widget = self._pending_widget
        if widget is None:
            return
        if widget.continue_construction():
            self._schedule_load_step(self._continue_requested_construction)
            return
        self._schedule_load_step(self._attach_requested_widget)

    @Slot()
    def _attach_requested_widget(self) -> None:
        widget = self._pending_widget
        if widget is None:
            return
        self._attach_pending_widget(widget)
        self._schedule_load_step(self._finish_requested_widget)

    def _attach_pending_widget(self, widget: QWidget) -> None:
        if widget.parentWidget() is not self:
            widget.hide()
            self._layout.addWidget(widget)

    @Slot()
    def _finish_requested_widget(self) -> None:
        if self._pending_widget is None:
            return
        self._publish_pending_widget()

    def _publish_pending_widget(self) -> QWidget:
        widget = self._pending_widget
        if widget is None:
            raise RuntimeError("Lazy tool widget construction re-entered.")
        # Published early (shutdown, a direct request): build what is left first.
        while _has_construction_steps(widget) and widget.continue_construction():
            pass
        self._attach_pending_widget(widget)
        self._pending_widget = None
        self._widget = widget
        self._load_timer.stop()
        self._next_load_step = None
        self._published_for_use = not self._shutdown_requested
        if not self._shutdown_requested:
            signal = getattr(widget, "loading_changed", None)
            if signal is not None and callable(getattr(signal, "connect", None)):
                signal.connect(self._handle_child_loading_changed)
            child_is_loading = getattr(widget, "is_loading", None)
            if callable(child_is_loading):
                self._child_loading = bool(child_is_loading())
        callbacks = () if self._shutdown_requested else tuple(self._created_callbacks)
        self._created_callbacks.clear()
        for callback in callbacks:
            callback(widget)
        self._load_requested = False
        self._loading_widget.hide()
        if not self._shutdown_requested:
            widget.show()
        self._sync_loading_state()
        return widget

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        self.request_widget(require_visible=True)
        super().showEvent(event)
        self._sync_loading_state()

    def hideEvent(self, event: QHideEvent) -> None:  # type: ignore[override]
        if self._load_requires_visible:
            self._load_timer.stop()
        super().hideEvent(event)
        self._sync_loading_state()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") or "_factory" not in self.__dict__:
            raise AttributeError(name)
        return getattr(self.ensure_widget(), name)

    def iter_shutdown_workers(self) -> Iterable[tuple[object, object, object]]:
        workers: list[tuple[object, object, object]] = []
        if self._prepare_thread is not None:
            workers.append(("lazy tool preload", self._prepare_thread, self._prepare_worker))
        widget = self._widget or self._pending_widget
        iterator = getattr(widget, "iter_shutdown_workers", None) if widget is not None else None
        if callable(iterator):
            workers.extend(tuple(iterator()))
        return tuple(workers)

    def request_shutdown(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._load_timer.stop()
        self._next_load_step = None
        if self._pending_widget is not None:
            self._publish_pending_widget()
        if self._prepare_thread is not None:
            self._prepare_thread.requestInterruption()
        widget = self._widget or self._pending_widget
        request = getattr(widget, "request_shutdown", None) if widget is not None else None
        if callable(request):
            request()
        self._sync_loading_state()

    def shutdown(self) -> None:
        if self._shutdown_called:
            return
        self._shutdown_called = True
        self.request_shutdown()
        widget = self._widget or self._pending_widget
        shutdown = getattr(widget, "shutdown", None) if widget is not None else None
        if callable(shutdown):
            shutdown()

    def flush_settings_save(self) -> None:
        # Only a tool published for use: one still being built (or published only
        # to shut it down) was never shown, so nobody changed its controls, and its
        # values may be older than the saved ones.
        widget = self._widget if self._published_for_use else None
        flush = getattr(widget, "flush_settings_save", None) if widget is not None else None
        if callable(flush):
            flush()


def created_tool_widget(widget: object) -> QWidget | None:
    if isinstance(widget, LazyToolTab):
        return widget.widget_if_created()
    return widget if isinstance(widget, QWidget) else None


def as_label(title: str) -> str:
    """A tool title as Qt should *draw* it, not read it.

    Tab bars and menu items treat `&` as a mnemonic marker: it vanishes and underlines the
    next letter. "Placement & Animation Studio" therefore appeared as
    "Placement_Animation Studio", which read as the tool's actual name. Doubling escapes it.

    Titles are stored unescaped — window titles and labels do not interpret `&`, and would
    show the doubled one literally — so escaping belongs at the two places that draw them.
    """

    return str(title).replace("&", "&&")


__all__ = ["LazyToolTab", "as_label", "created_tool_widget"]
