"""Prefab Speeds (experimental): the prefab speed-value search and the speed tables, in a window.

The two pages belong to the one `SpeedPrefabsWorkspace` (`hosting.py`). Until the window is first
opened they stay in that hidden workspace, where the AI tools use them. Browse Archives opens the
window from its Actions menu and as the command `browse.prefab_speeds`.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QTabWidget, QVBoxLayout, QWidget

#: page of the Speed workspace -> its tab's title.
WINDOW_PAGES = {"prefabs": "Prefab Values", "tables": "Speed Tables"}


class PrefabSpeedsWindow(QDialog):
    def __init__(self, workspace, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setObjectName("PrefabSpeedsWindow")
        self.setWindowTitle("Prefab Speeds (Experimental)")
        self.resize(1180, 720)
        self._workspace = workspace
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("prefabSpeedsTabs")
        for page, title in WINDOW_PAGES.items():
            self.tabs.addTab(workspace.detach_page(page), title)
        layout.addWidget(self.tabs)
        self.tabs.currentChanged.connect(lambda _index: self._page_changed())

    def _page_changed(self) -> None:
        if self.isVisible():
            self._workspace.page_shown(tuple(WINDOW_PAGES)[self.tabs.currentIndex()])

    def show_page(self, page: str) -> None:
        if page in WINDOW_PAGES:
            self.tabs.setCurrentWidget(self._workspace.page_widget(page))

    def open(self, page: str = "prefabs") -> None:  # noqa: A003 - Qt name, but this window is never modal
        self.show_page(page)
        self.show()
        self.raise_()
        self.activateWindow()
        self._page_changed()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt override
        # Escape clears a search box in most of CDMW; it must not close a window with typed factors.
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            return
        super().keyPressEvent(event)


__all__ = ["PrefabSpeedsWindow", "WINDOW_PAGES"]
