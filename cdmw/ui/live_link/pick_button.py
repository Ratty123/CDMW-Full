"""The "Pick from Game" button each studio carries.

It is hidden unless Crimson Live Edit is connected over Live Link, so offline users never see
it. Its menu lists the item focused in Live Edit's editor and the equipped gear; choosing one
opens it in this button's studio through :func:`cdmw.ui.live_link.routing.open_item`.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QMenu, QToolButton, QWidget

from cdmw.services.live_link_service import game_items
from cdmw.ui.live_link.hub import live_link_hub
from cdmw.ui.live_link.routing import TARGET_LABELS, TARGETS, open_item, report_status


class PickFromGameButton(QToolButton):
    #: True while Live Edit is connected and reports an item (the button is shown).
    availability_changed = Signal(bool)

    def __init__(self, target: str, parent: QWidget | None = None, *, shell=None) -> None:
        super().__init__(parent)
        if target not in TARGETS:
            raise ValueError(f"Unknown Pick from Game target {target!r}")
        self.target = target
        self._shell = shell
        self.setObjectName(f"LiveLinkPickFromGame_{target}")
        self.setText("Pick from Game")
        self.setToolTip(f"Open an item Crimson Live Edit has equipped or focused in {TARGET_LABELS[target]}.")
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._menu = QMenu(self)
        self._menu.aboutToShow.connect(self._fill_menu)
        self.setMenu(self._menu)
        self.last_message = ""
        self.available = False
        hub = live_link_hub()
        hub.snapshot_changed.connect(self._snapshot_changed)
        self._snapshot_changed(hub.snapshot)

    def _shell_window(self):
        return self._shell if self._shell is not None else self.window()

    def _snapshot_changed(self, snapshot) -> None:
        available = bool(snapshot.connected and game_items(snapshot))
        self.setVisible(available)
        if available != self.available:
            self.available = available
            self.availability_changed.emit(available)

    def _fill_menu(self) -> None:
        self._menu.clear()
        items = game_items(live_link_hub().snapshot)
        if not items:
            action = self._menu.addAction("Nothing equipped in Live Edit")
            action.setEnabled(False)
            return
        for item in items:
            label = ("Focused: " if item.focused else "") + item.label
            action = self._menu.addAction(label)
            action.triggered.connect(lambda _checked=False, chosen=item: self.pick(chosen))

    def pick(self, item) -> tuple[bool, str]:
        opened, message = open_item(self._shell_window(), self.target, item)
        self.last_message = message
        report_status(self._shell_window(), message, error=not opened)
        return opened, message


__all__ = ["PickFromGameButton"]
