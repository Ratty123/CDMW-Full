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
        from cdmw.services.live_link import register_preview_service
        from cdmw.ui.live_link.preview import LiveLinkPreviewProvider, LiveLinkPreviews

        self.previews = LiveLinkPreviews(self, self)
        self.preview_provider = LiveLinkPreviewProvider(self.hub, self.previews)
        register_preview_service(self.preview_provider)
        self.last_handoff: dict | None = None
        self.loaded_record = None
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

    # ----------------------------------------------------------------- promotion

    def promotion_record(self):
        """The record the studios apply: one opened from a draft (Open Promoted Record...), else Live
        Edit's live edits of the focused item now, else of the last item it handed over."""

        from cdmw.domain.live_link.promotion import PromotionError, from_live

        if getattr(self, "loaded_record", None) is not None:
            return self.loaded_record
        snapshot = self.hub.snapshot
        status = snapshot.status or {}
        attempts = []
        if snapshot.connected and snapshot.focused:
            attempts.append((snapshot.focused, snapshot.tweaks, "status", int(status.get("written_unix_ms", 0))))
        if self.last_handoff:
            attempts.append((self.last_handoff.get("item", {}), self.last_handoff.get("tweaks", {}), "handoff",
                             int(self.last_handoff.get("written_unix_ms", 0))))
        problem = "Crimson Live Edit reports no focused item with live edits."
        for item, tweaks, source, stamp in attempts:
            try:
                return from_live(item, tweaks, build=status.get("build"), captured_unix_ms=stamp, source=source)
            except PromotionError as exc:
                problem = str(exc)
        return problem

    def draft_root(self):
        finder = getattr(self.window, "_mesh_saved_work_root", None)
        return finder() if callable(finder) else None

    def open_promoted_record(self, path) -> str:
        """Read a kept ``live_link_promotion.json``; the studios then apply it instead of the live state."""

        from cdmw.domain.live_link.promotion import PromotionError
        from cdmw.services.live_link_promotion import read_promotion

        try:
            self.loaded_record = read_promotion(path)
        except (OSError, PromotionError) as exc:
            self.loaded_record = None
            return f"The record could not be read: {exc}"
        return f"Opened the promoted live edits of {self.loaded_record.label}."

    def forget_promoted_record(self) -> None:
        self.loaded_record = None

    def apply_record(self, target: str, *, on_done=None) -> str:
        """Apply the record in a studio: "new_item", "placement", "speed" or "mesh"."""

        from cdmw.ui.live_link import studio_apply

        record = self.promotion_record()

        def report(lines) -> None:
            message = " ".join(lines) if not isinstance(lines, str) else lines
            report_status(self.window, message)
            if on_done is not None:
                on_done(message, False)

        if isinstance(record, str):
            report_status(self.window, record, error=True)
            if on_done is not None:
                on_done(record, True)
            return record
        if target == "new_item":
            message = studio_apply.apply_to_new_item(self.window, record, report)
            report_status(self.window, message)
            return message
        if target == "placement":
            lines = studio_apply.apply_to_placement(self.window, record)
        elif target == "speed":
            lines = studio_apply.apply_speed(self.window, record, report)
        elif target == "mesh":
            lines = studio_apply.apply_to_mesh(self.window, record, report)
        else:
            lines = [f"{target!r} is not a studio that takes promoted live edits."]
        report(lines)
        return " ".join(lines)

    def promote(self, target: str, *, on_done=None, pool=None) -> str:
        """Promote Live Edits: "draft", "new_item" or "mod". Returns what started, or why not."""

        from PySide6.QtCore import QThreadPool

        from cdmw.services import live_link_promotion as promotion
        from cdmw.workers.live_link_worker import LiveLinkTask

        def report(message: str, error: bool = False) -> None:
            report_status(self.window, message, error=error)
            if on_done is not None:
                on_done(message, error)

        if target == "mod":
            staged = getattr(self.previews, "last_staged_mod", None)
            if not staged:
                report("Send a painted material or texture preview to Live Edit first; that preview becomes the mod.", True)
                return "nothing staged"
            path, label = staged

            def work():
                return promotion.promote_preview_to_mod(path, output_root=promotion.promoted_mods_root(),
                                                        draft_root=self.draft_root(), title=f"Live preview {label}")
        else:
            record = self.promotion_record()
            if isinstance(record, str):
                report(record, True)
                return record
            if target == "new_item":
                return self.apply_record("new_item", on_done=on_done)
            root = self.draft_root()
            if root is None:
                report("This window has no Drafts & Mods folder.", True)
                return "no drafts folder"

            def work():
                return promotion.promote_to_draft(record, root)
        task = LiveLinkTask(work)
        task.signals.completed.connect(lambda result: report(result.message))
        task.signals.failed.connect(lambda message: report(f"Live edits were not promoted: {message}", True))
        (pool or QThreadPool.globalInstance()).start(task)
        return "started"

    # ----------------------------------------------------------------- shutdown

    def request_shutdown(self) -> None:
        from cdmw.services.live_link import unregister_preview_service
        from cdmw.ui.live_link.studio_apply import cancel_pending_applies

        unregister_preview_service(self.preview_provider)
        cancel_pending_applies()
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
