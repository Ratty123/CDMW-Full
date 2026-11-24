"""The Live Link chip in the shell header, beside the archive cache chip.

Hidden while Crimson Live Edit is not installed in the game folder. Otherwise it reads
"Live Link: Off", "Waiting", "Ready", "Build Mismatch" ... with "DMM: N mods" when DMM serves
mods at run time, and opens the Live Link drawer.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton, QSizePolicy

from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.ui.live_link.hub import live_link_hub


class LiveLinkStatusChip(QPushButton):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("LiveLinkStatusChip")
        self.setFlat(True)
        self.setMinimumHeight(26)
        self.setMinimumWidth(132)
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        self.setProperty("healthState", "unknown")
        hub = live_link_hub()
        hub.snapshot_changed.connect(self.show_snapshot)
        self.show_snapshot(hub.snapshot)

    def show_snapshot(self, snapshot) -> None:
        self.setText(translate_active_ui_text(snapshot.chip_text()))
        self.setToolTip(translate_active_ui_text(snapshot.message))
        health = snapshot.health()
        if self.property("healthState") != health:
            self.setProperty("healthState", health)
            self.style().unpolish(self)
            self.style().polish(self)
        self.setVisible(snapshot.visible)


__all__ = ["LiveLinkStatusChip"]
