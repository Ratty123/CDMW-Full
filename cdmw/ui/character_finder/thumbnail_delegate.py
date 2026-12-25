"""Paint waiting/loading indicators over the Finder's empty thumbnail slots."""

import re
from time import monotonic

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem


THUMBNAIL_ACTIVITY_ROLE = int(Qt.ItemDataRole.UserRole) + 1


def name_that_fits(text, metrics, width):
    """The text under a thumbnail: a long name goes on over a second line, broken after "_"
    or a space, and whatever is still too wide is shortened in the middle."""

    name, *rest = str(text).split("\n")
    if metrics.horizontalAdvance(name) > width:
        first, parts = "", re.findall(r"[^_ ]*[_ ]?", name)
        while parts and metrics.horizontalAdvance(first + parts[0]) <= width:
            first += parts.pop(0)
        rest[:0] = [part for part in ("".join(parts),) if part]
        name = first or rest.pop(0)
    return "\n".join(metrics.elidedText(line, Qt.TextElideMode.ElideMiddle, width) for line in (name, *rest))


class CharacterThumbnailDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):  # noqa: N802 - Qt override
        super().initStyleOption(option, index)
        if option.rect.width() > 0:
            option.text = name_that_fits(option.text, option.fontMetrics, option.rect.width() - 8)

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        stage = index.data(THUMBNAIL_ACTIVITY_ROLE)
        if not stage or stage in {"ready", "failed"}:
            return
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        rect = styled.widget.style().subElementRect(QStyle.SubElement.SE_ItemViewItemDecoration, styled, styled.widget)
        center = rect.center()
        ring = QRectF(center.x() - 12, center.y() - 12, 24, 24)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(styled.palette.text().color(), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if stage == "queued":
            painter.drawEllipse(ring)
            painter.drawLine(center.x(), center.y() - 7, center.x(), center.y())
            painter.drawLine(center.x(), center.y(), center.x() + 5, center.y() + 3)
        else:
            painter.drawArc(ring, -int(monotonic() * 300) % 360 * 16, 260 * 16)
        painter.restore()
