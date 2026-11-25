"""The Prefabs & World Authoring tab: world-level prefab authoring pages.

Three pages: Atmosphere & Weather, Ship Parts (the DLC's ship equipment, its overrides
and clones) and Prefabs (prefabs with speed values, the Prefab Inspector and Scale Listed
Prefabs, once the Prefabs page of Speed & Prefabs). The tab is lazy like every shell
tool: creating it builds widgets only, and opening it reads just the environment presets
(no 3D rig, action chart or full prefab scan); Ship Parts is built and reads the ship
parts the first time it is shown, and the Prefabs page reads the file index when its
first search starts.
"""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtWidgets import QHBoxLayout, QListWidget, QStackedWidget, QWidget

from cdmw.ui.prefabs_world.atmosphere_page import AtmospherePage

TOOL_KEY = "prefabs_world"
TOOL_TITLE = "Prefabs & World"
ATMOSPHERE_PAGE = "atmosphere"
SHIP_PARTS_PAGE = "ship_parts"
SPEED_PREFABS_PAGE = "speed_prefabs"


class PrefabsWorldWorkspace(QWidget):
    """A page list on the left and the chosen page."""

    def __init__(self, atmosphere: AtmospherePage, *, on_show: Optional[Callable[[], None]] = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName(TOOL_KEY)
        self.atmosphere = atmosphere
        self._on_show = on_show
        self.pages = QListWidget()
        self.pages.setObjectName("prefabsWorldPages")
        self.pages.setMaximumWidth(200)
        self.stack = QStackedWidget()
        self.page_keys: list[str] = []
        self.add_page(ATMOSPHERE_PAGE, "Atmosphere & Weather", atmosphere)
        self.pages.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.pages.setCurrentRow(0)
        layout = QHBoxLayout(self)
        layout.addWidget(self.pages)
        layout.addWidget(self.stack, 1)

    def add_page(self, key: str, title: str, widget: QWidget) -> None:
        self.page_keys.append(key)
        self.pages.addItem(title)
        self.stack.addWidget(widget)

    def show_page(self, key: str) -> bool:
        if key not in self.page_keys:
            return False
        self.pages.setCurrentRow(self.page_keys.index(key))
        return True

    def showEvent(self, event) -> None:  # noqa: N802 - Qt
        super().showEvent(event)
        if self._on_show is not None:
            self._on_show()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt
        self.atmosphere.shutdown()
        for index in range(self.stack.count()):
            page = getattr(self.stack.widget(index), "page", None)
            stop = getattr(page, "shutdown", None)
            if callable(stop):
                stop()
        super().closeEvent(event)


__all__ = ["ATMOSPHERE_PAGE", "PrefabsWorldWorkspace", "SHIP_PARTS_PAGE", "SPEED_PREFABS_PAGE", "TOOL_KEY",
           "TOOL_TITLE"]
