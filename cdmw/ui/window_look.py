"""What every window that opens on top has in common, given to it when it is shown.

``cdmw.ui.display_scaling`` calls :func:`even_window` for each dialog, so a new one needs no layout
code of its own: the same margin all round, its spare height above the last row instead of between
the lines of text, and one coloured main button.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QBoxLayout, QColorDialog, QDialog, QFileDialog, QFontDialog, QMessageBox

from cdmw.ui.next_step import mark_main_button

WINDOW_MARGIN = 12


def _even_margins(layout: QBoxLayout) -> None:
    margins = layout.contentsMargins()
    sides = margins.left(), margins.top(), margins.right(), margins.bottom()
    # No margin at all means that the content reaches the window's edge on purpose.
    if all(4 <= side <= 16 for side in sides):
        layout.setContentsMargins(*[WINDOW_MARGIN] * 4)


def _spare_height_above_last_row(layout: QBoxLayout) -> None:
    if layout.direction() != QBoxLayout.Direction.TopToBottom or layout.count() < 2:
        return
    for index in range(layout.count()):
        item = layout.itemAt(index)
        if layout.stretch(index) or item.expandingDirections() & Qt.Orientation.Vertical:
            return
    layout.insertStretch(layout.count() - 1, 1)


def even_window(dialog: QDialog) -> None:
    """Give ``dialog`` the look all windows share. Qt's own message and picker windows keep theirs."""

    if isinstance(dialog, (QMessageBox, QFileDialog, QColorDialog, QFontDialog)):
        return
    layout = dialog.layout()
    if isinstance(layout, QBoxLayout):
        _even_margins(layout)
        _spare_height_above_last_row(layout)
    mark_main_button(dialog)


__all__ = ["WINDOW_MARGIN", "even_window"]
