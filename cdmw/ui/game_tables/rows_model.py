"""The Game Tables row list: a model over a loaded table's rows, never one item per row."""

from __future__ import annotations

from typing import Mapping, Sequence

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

from cdmw.domain.game_tables.cdpatch_compiler import RowView
from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.services.game_table_relation_service import badge

COLUMNS = ("Key", "Name", "String key", "Layer")
_ROOT = QModelIndex()


class RowsModel(QAbstractTableModel):
    """Rows of one table, filtered by key, name or string key; names may arrive later."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rows: tuple[RowView, ...] = ()
        self._names: Mapping[int, str] = {}
        self._visible: list[int] = []
        self._query = ""

    # ----------------------------------------------------------------- content

    def set_rows(
        self,
        rows: Sequence[RowView],
        names: Mapping[int, str] | None = None,
        *,
        filter_text: str | None = None,
    ) -> None:
        self.beginResetModel()
        self._rows = tuple(rows)
        self._names = dict(names or {})
        if filter_text is not None:
            self._query = str(filter_text or "").strip().casefold()
        self._visible = self._matching(self._query)
        self.endResetModel()

    def set_names(self, names: Mapping[int, str]) -> None:
        """Late names refresh the Name column in place; the filter is applied again."""

        self._names = dict(names)
        if self._query:
            self.set_filter(self._query, force=True)
        elif self._visible:
            self.dataChanged.emit(self.index(0, 1), self.index(len(self._visible) - 1, 1))

    def set_filter(self, text: str, *, force: bool = False) -> None:
        query = str(text or "").strip().casefold()
        if query == self._query and not force:
            return
        self.beginResetModel()
        self._query = query
        self._visible = self._matching(query)
        self.endResetModel()

    def _matching(self, query: str) -> list[int]:
        if not query:
            return list(range(len(self._rows)))
        out = []
        for position, row in enumerate(self._rows):
            if query == str(row.key) or query in row.string_key.casefold() or \
                    query in str(self._names.get(row.key, "")).casefold():
                out.append(position)
        return out

    def row_at(self, index: int) -> RowView | None:
        if 0 <= index < len(self._visible):
            return self._rows[self._visible[index]]
        return None

    def position_of(self, key: int) -> int:
        for position, row_index in enumerate(self._visible):
            if self._rows[row_index].key == key:
                return position
        return -1

    def visible_rows(self) -> tuple[RowView, ...]:
        return tuple(self._rows[index] for index in self._visible)

    def name_of(self, key: int) -> str:
        return str(self._names.get(key, ""))

    # ----------------------------------------------------------------- Qt model

    def rowCount(self, parent=_ROOT) -> int:  # noqa: N802 (Qt API)
        return 0 if parent.isValid() else len(self._visible)

    def columnCount(self, parent=_ROOT) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal and 0 <= section < len(COLUMNS):
            return translate_active_ui_text(COLUMNS[section])
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        row = self.row_at(index.row()) if index.isValid() else None
        if row is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            column = index.column()
            if column == 0:
                return str(row.key)
            if column == 1:
                return self._names.get(row.key, row.string_key)
            if column == 2:
                return row.string_key
            return translate_active_ui_text(badge(row))
        if role == Qt.ItemDataRole.UserRole:
            return row.key
        return None


__all__ = ["COLUMNS", "RowsModel"]
