"""A tab bar that keeps its specialist pages behind one "Advanced" button.

Nothing is removed: a page marked advanced keeps its index and its place in the bar,
and it shows as soon as the button is pressed, a caller opens it, or the work already
uses it.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QTabWidget, QToolButton, QWidget


class AdvancedTabs(QTabWidget):
    """Tabs whose advanced pages stay out of the bar until they are wanted."""

    advanced_shown_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None, *, tooltip: str = "") -> None:
        super().__init__(parent)
        self._advanced_pages: list[QWidget] = []
        self.advanced_button = QToolButton()
        self.advanced_button.setObjectName("cdmw_advanced_tabs")
        self.advanced_button.setText("Advanced")
        self.advanced_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.advanced_button.setArrowType(Qt.ArrowType.RightArrow)
        self.advanced_button.setCheckable(True)
        self.advanced_button.setToolTip(tooltip)
        self.advanced_button.toggled.connect(self._show_advanced)
        # The Rust pages draw a trailing corner at the end of the tab row, as Qt does.
        self.setProperty("cdmwTrailingCorner", True)
        self.setCornerWidget(self.advanced_button, Qt.Corner.TopRightCorner)
        self.advanced_button.hide()

    def add_advanced_tab(self, page: QWidget, title: str) -> int:
        index = self.addTab(page, title)
        self._advanced_pages.append(page)
        self.setTabVisible(index, self.advanced_shown())
        self.advanced_button.show()
        return index

    def is_advanced(self, index: int) -> bool:
        return self.widget(index) in self._advanced_pages

    def advanced_shown(self) -> bool:
        return self.advanced_button.isChecked()

    def set_advanced_shown(self, shown: bool) -> None:
        self.advanced_button.setChecked(bool(shown))

    def _show_advanced(self, shown: bool) -> None:
        self.advanced_button.setArrowType(Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow)
        if not shown and self.currentWidget() in self._advanced_pages:
            basic = next((index for index in range(self.count()) if self.widget(index) not in self._advanced_pages), -1)
            if basic >= 0:
                super().setCurrentIndex(basic)
        for page in self._advanced_pages:
            index = self.indexOf(page)
            if index >= 0:
                self.setTabVisible(index, shown)
        self.advanced_shown_changed.emit(shown)

    def _reveal(self, page: QWidget | None) -> None:
        if page is not None and page in self._advanced_pages:
            self.set_advanced_shown(True)

    # Callers (menus, AI tools, a returning draft) may open an advanced page directly.
    def setCurrentIndex(self, index: int) -> None:  # noqa: N802 - Qt API name
        self._reveal(self.widget(index))
        super().setCurrentIndex(index)

    def setCurrentWidget(self, page: QWidget) -> None:  # noqa: N802 - Qt API name
        self._reveal(page)
        super().setCurrentWidget(page)


__all__ = ["AdvancedTabs"]
