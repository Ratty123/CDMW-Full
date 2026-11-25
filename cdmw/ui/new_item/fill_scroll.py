"""A scroll area whose widget fills the viewport and grows with the window.

``QScrollArea.setWidgetResizable(True)`` sizes a widget whose layout has height for
width (any word-wrapped label inside) to its *preferred* height for the viewport's
width, so a page whose preferred height exceeds the window stays at that height at
every window size and stretchable children such as lists never grow. This area gives
the widget the viewport's height instead, down to the layout's *minimum* height for
that width, below which it scrolls. Synchronous UI only.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QScrollArea, QWidget


def minimum_height_for_width(widget: QWidget, width: int) -> int:
    """The least height ``widget`` lays out in at ``width`` without overlapping."""

    layout = widget.layout()
    minimum = max(widget.minimumSizeHint().height(), widget.minimumHeight())
    if layout is not None and layout.hasHeightForWidth():
        minimum = max(minimum, layout.totalMinimumHeightForWidth(width))
    return max(0, minimum)


class FillScrollArea(QScrollArea):
    """Fills the viewport's height with the widget, scrolling only below its minimum."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        super().setWidgetResizable(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().installEventFilter(self)
        self._fitting = False

    def setWidgetResizable(self, resizable: bool) -> None:  # noqa: N802 - Qt API name
        # Always fills; Qt's own resizing is the behaviour this class replaces.
        del resizable

    def setWidget(self, widget: QWidget) -> None:  # noqa: N802 - Qt API name
        previous = self.widget()
        if previous is not None:
            previous.removeEventFilter(self)
        super().setWidget(widget)
        widget.installEventFilter(self)
        self.fit()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API name
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize, QEvent.Type.Show) and (
                watched is self.viewport() or (watched is self.widget() and event.type() != QEvent.Type.Resize)):
            self.fit()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API name
        super().resizeEvent(event)
        self.fit()

    def fit(self) -> None:
        widget = self.widget()
        if widget is None or self._fitting:
            return
        self._fitting = True
        try:
            viewport = self.viewport().size()
            width = max(viewport.width(), widget.minimumSizeHint().width(), widget.minimumWidth())
            height = max(viewport.height(), minimum_height_for_width(widget, width))
            if widget.size().width() != width or widget.size().height() != height:
                widget.resize(width, height)
        finally:
            self._fitting = False


__all__ = ["FillScrollArea", "minimum_height_for_width"]
