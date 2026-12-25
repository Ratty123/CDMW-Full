"""The bar at the top of every page: its modes on the left, its main button on the right.

A page has one row of controls under the window's top edge. From left to right it holds what
the page can show (its modes), what narrows it down (a search field or a short status), the
buttons for the whole page, and last the one main button in the accent colour. The pages use
the helpers here, so the row has the same place, height and look in every tool.
"""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QApplication, QFrame, QGroupBox, QHBoxLayout, QLabel, QSizePolicy, QTabWidget, QVBoxLayout, QWidget,
)

#: Between the window's edges and a page's content, and between a page's panels.
PAGE_MARGIN = 8
PANEL_GAP = 8
#: Between the controls of a row, and between a panel's edge and its content.
GAP = 6
PANEL_PADDING = 8


def page_layout(page: QWidget) -> QVBoxLayout:
    """The page's own column: the header bar first, then its content."""

    layout = QVBoxLayout(page)
    layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
    layout.setSpacing(PANEL_GAP)
    return layout


def panel(widget: QWidget, *, padding: int | None = PANEL_PADDING) -> QWidget:
    """Make ``widget`` one of the page's panels; its layout keeps ``padding`` from the edges.

    A panel stands one tone above the window, with no line around it. Lists and groups are panels
    by themselves; inside another panel they show no box of their own.
    """

    widget.setProperty("panel", True)
    widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    layout = widget.layout()
    if padding is not None and layout is not None:
        layout.setContentsMargins(padding, padding, padding, padding)
    return widget


def new_panel(parent: QWidget | None = None) -> tuple[QWidget, QVBoxLayout]:
    """An empty panel and the column its rows go into."""

    box = QWidget(parent)
    column = QVBoxLayout(box)
    column.setSpacing(GAP)
    return panel(box), column


def section(group: QGroupBox) -> QGroupBox:
    """Make ``group`` a part of the panel it is in: its title in bold, and no box of its own."""

    group.setProperty("section", True)
    layout = group.layout()
    if layout is not None:
        layout.setContentsMargins(0, 0, 0, 0)
    return group


def header_bar(name: str, parent: QWidget | None = None) -> tuple[QFrame, QHBoxLayout]:
    """An empty header bar and the row its controls go into."""

    bar = QFrame(parent)
    bar.setObjectName(name)
    bar.setProperty("commandBar", True)
    bar.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    row = QHBoxLayout(bar)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(GAP)
    return bar, row


def page_title(text: str, parent: QWidget | None = None) -> QLabel:
    """The page's name, where a page with modes has its modes."""

    label = QLabel(text, parent)
    label.setObjectName("PageTitle")
    return label


def set_tone(label: QLabel, tone: str = "") -> None:
    """Colour ``label`` as an ``error``, a ``warning`` or an ``accent``; without a tone it is plain text."""

    if (label.property("tone") or "") == tone:
        return
    label.setProperty("tone", tone)
    style = label.style()
    style.unpolish(label)
    style.polish(label)


#: What a cell says about its row -> the theme colour behind it, and how much of that colour shows.
_CELL_TINTS = {"ready": ("accent", 60), "warning": ("warning_text", 60), "error": ("error", 60)}


def cell_tint(meaning: str) -> QBrush:
    """The background of a list cell that says ``ready``, ``warning`` or ``error``; ``plain`` has none."""

    from cdmw.ui.themes import get_theme

    if meaning not in _CELL_TINTS:
        return QBrush()
    app = QApplication.instance()
    theme = get_theme(str((app.property("_cdmw_theme_key") if app is not None else "") or ""))
    key, alpha = _CELL_TINTS[meaning]
    colour = QColor(theme[key])
    colour.setAlpha(alpha)
    return QBrush(colour)


def use_page_tabs(tabs: QTabWidget, tools: Iterable[QWidget] = ()) -> QWidget:
    """Show ``tabs`` as the page's modes, with ``tools`` at the right end of the same row."""

    tabs.setProperty("pageTabs", True)
    tabs.tabBar().setProperty("pageTabs", True)
    tabs.tabBar().setDrawBase(False)
    corner = QWidget(tabs)
    corner.setObjectName("PageHeaderTools")
    row = QHBoxLayout(corner)
    row.setContentsMargins(GAP, 0, 0, GAP)
    row.setSpacing(GAP)
    earlier = tabs.cornerWidget(Qt.Corner.TopRightCorner)
    earlier_shown = earlier is not None and not earlier.isHidden()
    for tool in tools:
        row.addWidget(tool)
    tabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)
    if earlier is not None and earlier.parent() is corner:
        earlier.setVisible(earlier_shown)  # Qt hides the corner it replaces, also one that is among the tools now.
    corner.show()
    return corner


def header_status(label: QLabel) -> QLabel:
    """A page's short status in its header: one line, cut with an ellipsis rather than wrapped."""

    label.setWordWrap(False)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    if not label.objectName():
        label.setObjectName("HintLabel")
    return label


class NoteLabel(QLabel):
    """A line under a header that takes no room while it has nothing to say."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("HintLabel")
        self.setWordWrap(True)

    def sizeHint(self) -> QSize:  # type: ignore[override]
        return super().sizeHint() if self.text() else QSize(0, 0)

    def minimumSizeHint(self) -> QSize:  # type: ignore[override]
        return super().minimumSizeHint() if self.text() else QSize(0, 0)

    def heightForWidth(self, width: int) -> int:  # type: ignore[override]
        return super().heightForWidth(width) if self.text() else 0


__all__ = [
    "GAP", "NoteLabel", "PAGE_MARGIN", "PANEL_GAP", "PANEL_PADDING",
    "cell_tint", "header_bar", "header_status", "new_panel", "page_layout", "page_title", "panel", "section",
    "set_tone", "use_page_tabs",
]
