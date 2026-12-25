"""Motion & Combat's first page: what do you want to do?

Each task opens the page that does it. The pages, their order and everything on them stay
as they are; opening any of them from elsewhere (Browse Archives, Create New Item, an AI
tool) leaves this page too. The question itself, with an arrow, stands above the pages and
brings the list back.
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


class TaskPages(QWidget):
    """The pages, with the way back to the tasks above them."""

    def __init__(self, title: str, pages: QTabWidget, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("MotionCombatTaskPages")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.back_button = QPushButton(title)
        self.back_button.setAccessibleName(title)
        self.back_button.setToolTip("Back to the list of what you can do here.")
        self.back_button.setProperty("backRow", True)
        self.back_button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        layout.addWidget(self.back_button)
        layout.addWidget(pages, 1)
        self._refresh_icon()

    def _refresh_icon(self) -> None:
        from cdmw.ui.shell.compact.icons import compact_line_icon

        self.back_button.setIcon(compact_line_icon("back", self.palette(), size=16))

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt override
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "back_button"):
            self._refresh_icon()


class TaskStartPage(QWidget):
    """A short list of tasks, one button each."""

    def __init__(self, title: str, tasks: Sequence[Task], more: Sequence[Task] = (),
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("MotionCombatTaskStart")
        self.buttons: dict[str, QPushButton] = {}
        self._icons: dict[str, str] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)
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
        button.setProperty("taskRow", True)
        button.setIconSize(QSize(20, 20) if main else QSize(16, 16))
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


__all__ = ["StudioTabs", "TaskPages", "TaskStartPage"]
