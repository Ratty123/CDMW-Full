"""A button drawn in every row of a list, without a widget per row."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, Qt, Signal
from PySide6.QtGui import QPainter, QPalette, QPen
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem


class CellButtonDelegate(QStyledItemDelegate):
    """Paints its caption as a button in each cell of a column and reports the row pressed."""

    pressed = Signal(int)

    def __init__(self, caption: str, parent=None) -> None:
        super().__init__(parent)
        self.caption = caption

    @staticmethod
    def _button_rect(cell: QRect) -> QRect:
        return cell.adjusted(4, 3, -4, -3)

    def width_hint(self, metrics) -> int:
        return metrics.horizontalAdvance(self.caption) + 32

    def paint(self, painter, option, index) -> None:  # noqa: D401 - Qt override
        row = QStyleOptionViewItem(option)
        self.initStyleOption(row, index)
        row.text = ""
        style = option.widget.style() if option.widget is not None else None
        if style is not None:
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, row, painter, option.widget)
        palette = option.palette
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fill = palette.color(QPalette.ColorRole.Button)
        if option.state & QStyle.StateFlag.State_MouseOver:
            fill = fill.lighter(125)
        painter.setPen(QPen(palette.color(QPalette.ColorRole.Mid), 1))
        painter.setBrush(fill)
        rect = self._button_rect(option.rect)
        painter.drawRoundedRect(rect, 4, 4)
        painter.setPen(palette.color(QPalette.ColorRole.ButtonText))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.caption)
        painter.restore()

    def editorEvent(self, event, model, option, index) -> bool:  # type: ignore[override]
        if (event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton
                and self._button_rect(option.rect).contains(event.position().toPoint())):
            self.pressed.emit(index.row())
            return True
        return super().editorEvent(event, model, option, index)


__all__ = ["CellButtonDelegate"]
