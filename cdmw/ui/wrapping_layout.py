"""Layouts that wrap, or leave out, what does not fit without squeezing its text."""

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtWidgets import QBoxLayout, QLayout, QWidget


class WrappingLayout(QLayout):
    def __init__(self, parent: QWidget | None = None, *, columns: int = 0) -> None:
        super().__init__(parent)
        self._items = []
        self._growing: dict[QWidget, int] = {}
        self._columns = columns
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(6)

    def add_growing(self, widget: QWidget, most: int) -> None:
        """Add a field that takes the room its line has to spare, up to ``most`` pixels."""

        self._growing[widget] = most
        self.addWidget(widget)

    def addItem(self, item) -> None:
        self._items.append(item)
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Horizontal

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def minimumSize(self) -> QSize:
        size = QSize(0, 0)
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def sizeHint(self) -> QSize:
        items = [item for item in self._items if not item.isEmpty()]
        width = sum(item.sizeHint().width() for item in items) + max(0, len(items) - 1) * self.spacing()
        if self._columns and items:
            width = max(item.sizeHint().width() for item in items) * min(self._columns, len(items))
        width = max(width, self.minimumSize().width())
        return QSize(width, self.heightForWidth(width))

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        items = [item for item in self._items if not item.isEmpty()]
        gap = max(0, self.spacing())
        column_width = 0
        if self._columns and items:
            minimum = max(item.minimumSize().width() for item in items)
            count = max(1, min(self._columns, (area.width() + gap) // max(1, minimum + gap)))
            column_width = max(minimum, (area.width() - gap * (count - 1)) // count)
        x, y, row_height = area.x(), area.y(), 0
        row: list = []
        for item in items:
            width = column_width or item.sizeHint().expandedTo(item.minimumSize()).width()
            height = item.heightForWidth(width) if item.hasHeightForWidth() else item.sizeHint().height()
            height = max(height, item.minimumSize().height())
            if x > area.x() and x + width > area.right() + 1:
                if apply:
                    self._grow(row, area)
                    self._place_row(row, row_height)
                x = area.x()
                y += row_height + gap
                row, row_height = [], 0
            row.append((item, QRect(x, y, width, height)))
            x += width + gap
            row_height = max(row_height, height)
        if apply:
            self._grow(row, area)
            self._place_row(row, row_height)
        return y + row_height - rect.y() + margins.bottom()

    def _grow(self, row: list, area: QRect) -> None:
        """Widen the growing fields of a line and move what follows them."""

        spare = area.right() - row[-1][1].right() if row else 0
        moved = 0
        for item, place in row:
            place.translate(moved, 0)
            more = min(spare - moved, self._growing.get(item.widget(), 0) - place.width())
            if more > 0:
                place.setWidth(place.width() + more)
                moved += more

    def _place_row(self, row: list, row_height: int) -> None:
        """Controls share one middle line, so a label reads with its field; cards and taller blocks start level."""

        middle = not self._columns and row_height <= 3 * self._line_height()
        for item, place in row:
            if middle:
                place.translate(0, (row_height - place.height()) // 2)
            item.setGeometry(place)

    def _line_height(self) -> int:
        host = self.parentWidget()
        return host.fontMetrics().height() if host is not None else 16


class BesideOrBelow(QWidget):
    """Two blocks beside each other from ``beside`` pixels, below each other in less."""

    def __init__(self, first: QWidget, second: QWidget, *, beside: int, second_width: int = 0,
                 below: tuple[int, int] = (1, 0), spacing: int = 8) -> None:
        """``second_width`` holds the second block to that width beside the first; ``below`` are the
        shares of the height the two take below each other."""

        super().__init__()
        self._second = second
        self._beside = beside
        self._second_width = second_width
        self._below = below
        self._layout = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(spacing)
        self._layout.addWidget(first, below[0])
        self._layout.addWidget(second, below[1])

    def stands_beside(self) -> bool:
        return self._layout.direction() == QBoxLayout.Direction.LeftToRight

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt override
        # Beside each other is only for a wide window; it must not keep the window wide.
        sizes = [self._layout.itemAt(index).minimumSize() for index in range(self._layout.count())]
        height = max(size.height() for size in sizes) if self.stands_beside() else (
            sum(size.height() for size in sizes) + self._layout.spacing())
        return QSize(max(size.width() for size in sizes), height)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        beside = self.width() >= self._beside
        if beside == self.stands_beside():
            return
        self._layout.setDirection(
            QBoxLayout.Direction.LeftToRight if beside else QBoxLayout.Direction.TopToBottom
        )
        if self._second_width:
            self._second.setMinimumWidth(self._second_width if beside else 0)
            self._second.setMaximumWidth(self._second_width if beside else 16777215)
        shares = ((1, 0) if self._second_width else (1, 1)) if beside else self._below
        for index, share in enumerate(shares):
            self._layout.setStretch(index, share)
        self.updateGeometry()


class WholeItemsLayout(QLayout):
    """One line of facts that shows whole items only: what does not fit is left out, not cut.

    Items stand in the order they were added. When the line is short, the ones added with the
    lowest ``rank`` keep their place first. The owner gives the full list in its tooltip.
    """

    def __init__(self, parent: QWidget | None = None, *, spacing: int = 14) -> None:
        super().__init__(parent)
        self._items: list = []
        self._ranks: list[int] = []
        self._next_rank = 0
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def add(self, widget: QWidget, *, rank: int) -> None:
        self._next_rank = rank
        self.addWidget(widget)

    def addItem(self, item) -> None:  # noqa: N802 - Qt override
        self._items.append(item)
        self._ranks.append(self._next_rank)
        self.invalidate()

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index):  # noqa: N802 - Qt override
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):  # noqa: N802 - Qt override
        if not 0 <= index < len(self._items):
            return None
        self._ranks.pop(index)
        return self._items.pop(index)

    def expandingDirections(self):  # noqa: N802 - Qt override
        return Qt.Horizontal

    def _wanted(self) -> list[tuple[int, int, object]]:
        """(rank, width, item) of the items that say something or keep a place for it."""

        wanted = []
        for rank, item in zip(self._ranks, self._items):
            text = getattr(item.widget(), "text", None)
            empty = callable(text) and not text().strip() and not item.minimumSize().width()
            if not item.isEmpty() and not empty:
                wanted.append((rank, item.sizeHint().expandedTo(item.minimumSize()).width(), item))
        return wanted

    def minimumSize(self) -> QSize:  # noqa: N802 - Qt override
        height = max((item.sizeHint().height() for item in self._items), default=0)
        margins = self.contentsMargins()
        return QSize(margins.left() + margins.right(), height + margins.top() + margins.bottom())

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt override
        widths = [width for _rank, width, _item in self._wanted()]
        size = self.minimumSize()
        return QSize(size.width() + sum(widths) + self.spacing() * max(0, len(widths) - 1), size.height())

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802 - Qt override
        super().setGeometry(rect)
        area = rect.marginsRemoved(self.contentsMargins())
        wanted = self._wanted()
        room, shown = area.width() + self.spacing(), set()
        for _rank, width, item in sorted(wanted, key=lambda entry: entry[0]):
            if width + self.spacing() <= room:
                room -= width + self.spacing()
                shown.add(id(item))
        x = area.x()
        widths = {id(item): width for _rank, width, item in wanted}
        for item in self._items:
            if id(item) not in shown:
                item.setGeometry(QRect(area.x(), area.y(), 0, 0))
                continue
            item.setGeometry(QRect(x, area.y(), widths[id(item)], area.height()))
            x += widths[id(item)] + self.spacing()
