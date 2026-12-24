"""Motion & Combat's first page: what do you want to do?

Each task opens the page that does it. The pages, their order and everything on them stay
as they are; opening any of them from elsewhere (Browse Archives, Create New Item, an AI
tool) leaves this page too, and **Tasks** beside the manual button brings it back.
"""

from __future__ import annotations

from typing import Callable, Optional, Sequence, Tuple

from PySide6.QtCore import QEvent, QSize, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QSizePolicy, QTabWidget, QVBoxLayout, QWidget

#: key, title, tooltip, icon, action
Task = Tuple[str, str, str, str, Callable[[], None]]


class StudioTabs(QTabWidget):
    """The inspector's tabs. `page_opened` also reports opening the page already in front."""

    page_opened = Signal()

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802 - Qt API name
        super().setCurrentIndex(index)
        self.page_opened.emit()

    def setCurrentWidget(self, page: QWidget) -> None:  # noqa: N802 - Qt API name
        super().setCurrentWidget(page)
        self.page_opened.emit()


class TaskStartPage(QWidget):
    """A short list of tasks, one button each."""

    def __init__(self, title: str, tasks: Sequence[Task], more: Sequence[Task] = (),
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("MotionCombatTaskStart")
        self.buttons: dict[str, QPushButton] = {}
        self._icons: dict[str, str] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        heading = QLabel(title)
        heading.setObjectName("SectionTitle")
        layout.addWidget(heading)
        for task in tasks:
            layout.addWidget(self._button(task, main=True))
        if more:
            layout.addSpacing(12)
            for task in more:
                layout.addWidget(self._button(task, main=False))
        layout.addStretch(1)
        self._refresh_icons()

    def _button(self, task: Task, *, main: bool) -> QPushButton:
        key, title, tooltip, icon, action = task
        button = QPushButton(title)
        button.setAccessibleName(title)
        button.setToolTip(tooltip)
        button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        button.setStyleSheet("text-align: left; padding-left: 14px;")
        button.setIconSize(QSize(22, 22) if main else QSize(16, 16))
        if main:
            button.setMinimumHeight(46)
        button.clicked.connect(lambda _checked=False: action())
        self.buttons[key] = button
        self._icons[key] = icon
        return button

    def _refresh_icons(self) -> None:
        from cdmw.ui.shell.compact.icons import compact_line_icon

        for key, button in self.buttons.items():
            button.setIcon(compact_line_icon(self._icons[key], self.palette(), size=24))

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt override
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and self.buttons:
            self._refresh_icons()


__all__ = ["StudioTabs", "TaskStartPage"]
