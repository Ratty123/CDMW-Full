"""The shell's Live Link: one poller, the header chip, the drawer, Setup and incoming handoffs.

:func:`install_live_link` is called once by the main window after its tools are built. The
first check runs off the UI thread; with Crimson Live Edit absent or its Live Link off, no
poll thread starts and nothing is written. A change of the game folder checks again after a
short pause. The controller registers with the shell's close lifecycle, so closing CDMW stops
the poll thread without waiting on the UI thread.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QTimer

from cdmw.services.live_link_service import GameItem, LiveLinkRequest
from cdmw.ui.live_link.hub import live_link_hub
from cdmw.ui.live_link.routing import open_item, report_status
from cdmw.workers.live_link_worker import LiveLinkPoller

REFRESH_DEBOUNCE_MS = 400


def handoff_target(document) -> str:
    """Where an "Open in CDMW" handoff goes: Live Edit's choice, else by what the item has."""

    target = str(document.get("target", "auto"))
    if target != "auto":
        return target
    item = document.get("item", {})
    if str(item.get("archive_path", "")).casefold().endswith(".pac"):
        return "mesh"
    return "new_item" if str(item.get("item_key", "")).isdigit() else "browse"


class LiveLinkController(QObject):
    def __init__(self, window, *, poller: LiveLinkPoller | None = None) -> None:
        super().__init__(window)
        from cdmw.constants import APP_VERSION

        self.window = window
        self._app_version = APP_VERSION
        self.hub = live_link_hub()
        self.hub.controller = self
        self.poller = poller or LiveLinkPoller(self)
        self.poller.snapshot_changed.connect(self.hub.publish)
        self.poller.handoffs_received.connect(self._handoffs)
        from cdmw.ui.live_link.preview import LiveLinkPreviews

        self.previews = LiveLinkPreviews(self, self)
        self.last_handoff: dict | None = None
        self.handoff_messages: list[str] = []
        self._drawer = None
        self._setup = None
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(REFRESH_DEBOUNCE_MS)
        self._debounce.timeout.connect(self.refresh)
        edit = getattr(getattr(window, "archive", None), "archive_package_root_edit", None)
        if edit is not None and hasattr(edit, "textChanged"):
            edit.textChanged.connect(lambda _text: self._debounce.start())
        try:
            from cdmw.ui.shell.close_controller import register_transient_worker_controller

            register_transient_worker_controller(window, self)
        except Exception:
            pass

    # ----------------------------------------------------------------- requests

    def game_root(self) -> str:
        edit = getattr(getattr(self.window, "archive", None), "archive_package_root_edit", None)
        return edit.text().strip() if edit is not None else ""

    def request(self) -> LiveLinkRequest:
        return LiveLinkRequest(game_root=self.game_root(), app_version=self._app_version)

    def refresh(self) -> int:
        return self.poller.refresh(self.request())

    # ----------------------------------------------------------------- windows

    def show_drawer(self):
        from cdmw.ui.live_link.drawer import LiveLinkDrawer

        if self._drawer is None:
            self._drawer = LiveLinkDrawer(self.window, self.window, on_setup=self.show_setup, on_refresh=self.refresh)
        self._drawer.show()
        self._drawer.raise_()
        self._drawer.activateWindow()
        return self._drawer

    def show_setup(self):
        from cdmw.ui.live_link.setup_dialog import LiveLinkSetupDialog

        if self._setup is None:
            self._setup = LiveLinkSetupDialog(self.window, on_changed=self.refresh)
        else:
            self._setup.detect()
        self._setup.show()
        self._setup.raise_()
        return self._setup

    # ----------------------------------------------------------------- handoffs

    def _handoffs(self, documents) -> None:
        for document in documents:
            item = GameItem.from_document(document.get("item", {}), focused=True)
            target = handoff_target(document)
            self.last_handoff = dict(document)
            opened, message = open_item(self.window, target, item)
            message = f"Crimson Live Edit handed over {item.label}. {message}"
            self.handoff_messages = (self.handoff_messages + [message])[-10:]
            report_status(self.window, message, error=not opened)
        if documents:
            try:
                self.window.raise_()
                self.window.activateWindow()
            except RuntimeError:
                pass

    # ----------------------------------------------------------------- shutdown

    def request_shutdown(self) -> None:
        self._debounce.stop()
        self.previews.request_shutdown()
        self.poller.request_shutdown()

    def iter_shutdown_workers(self):
        return (*self.poller.iter_shutdown_workers(), *self.previews.iter_shutdown_workers())


def install_live_link(window) -> LiveLinkController:
    """Create the shell's controller, wire the chip and menu entry, and run the first check."""

    controller = LiveLinkController(window)
    window.live_link = controller
    chip = getattr(window, "live_link_chip", None)
    if chip is not None:
        chip.clicked.connect(controller.show_drawer)
    action = getattr(window, "live_link_action", None)
    if action is not None:
        action.triggered.connect(controller.show_drawer)
    QTimer.singleShot(0, controller.refresh)
    return controller


__all__ = ["LiveLinkController", "handoff_target", "install_live_link"]
