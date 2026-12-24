"""A progress bar that is there only while something runs."""

from __future__ import annotations

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QProgressBar, QWidget


class WorkProgressBar(QProgressBar):
    """Shows while work runs, and when it failed. Idle or finished work needs no bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMaximumWidth(180)
        self.setMaximumHeight(18)
        self.setRange(0, 1)
        self.setValue(0)

    def is_working(self) -> bool:
        return self.maximum() == 0 or 0 < self.value() < self.maximum() or self.format() == "Error"

    def _sync_visible(self) -> None:
        # Without a parent the bar would open as a window of its own.
        self.setVisible(self.parentWidget() is not None and self.is_working())

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.ParentChange:
            self._sync_visible()
        return super().event(event)

    def setRange(self, minimum: int, maximum: int) -> None:  # noqa: N802 - Qt's name
        super().setRange(minimum, maximum)
        self._sync_visible()

    def setValue(self, value: int) -> None:  # noqa: N802 - Qt's name
        super().setValue(value)
        self._sync_visible()

    def setFormat(self, text: str) -> None:  # noqa: N802 - Qt's name
        super().setFormat(text)
        self._sync_visible()


__all__ = ["WorkProgressBar"]
