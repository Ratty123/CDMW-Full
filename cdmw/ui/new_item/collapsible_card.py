"""A collapsible card around an existing section (Appearance's Glow, Surface ...).

The section widget is re-parented unchanged into the card's body, so its object
name, checkable state and signals stay as they were; the header only shows or hides
the body. Cards start expanded. Synchronous UI only.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QBoxLayout, QToolButton, QVBoxLayout, QWidget


class CollapsibleCard(QWidget):
    def __init__(self, title: str, body: QWidget, parent: Optional[QWidget] = None, *, expanded: bool = True) -> None:
        super().__init__(parent)
        import re

        base = body.objectName() or "new_item_" + (re.sub(r"[^a-z0-9]+", "_", title.casefold()).strip("_") or "section")
        self.setObjectName(f"{base}_card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.header = QToolButton()
        self.header.setObjectName(f"{base}_card_toggle")
        self.header.setText(title)
        self.header.setCheckable(True)
        self.header.setChecked(bool(expanded))
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.header.setAutoRaise(True)
        self.header.toggled.connect(self.set_expanded)
        layout.addWidget(self.header)
        self.body = body
        self.body.setVisible(bool(expanded))
        layout.addWidget(body)

    @property
    def expanded(self) -> bool:
        return self.header.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        if self.header.isChecked() != bool(expanded):
            self.header.setChecked(bool(expanded))
            return
        self.header.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.body.setVisible(bool(expanded))


def wrap_in_cards(layout: QBoxLayout, widgets, titles=None, *, expanded: bool = True) -> tuple:
    """Replace each of ``widgets`` in ``layout`` with a CollapsibleCard around it."""

    cards = []
    for widget in widgets:
        index = layout.indexOf(widget)
        if index < 0:
            continue
        title = (titles or {}).get(widget) or getattr(widget, "title", lambda: "")() or widget.objectName()
        card = CollapsibleCard(title, widget, expanded=expanded)
        layout.insertWidget(index, card)
        cards.append(card)
    return tuple(cards)


def reveal(widget: QWidget) -> None:
    """Expand every collapsed card that holds ``widget`` (automation reaches it as a user would)."""

    parent = widget.parentWidget() if widget is not None else None
    while parent is not None:
        if isinstance(parent, CollapsibleCard) and not parent.expanded:
            parent.set_expanded(True)
        parent = parent.parentWidget()


__all__ = ["CollapsibleCard", "reveal", "wrap_in_cards"]
