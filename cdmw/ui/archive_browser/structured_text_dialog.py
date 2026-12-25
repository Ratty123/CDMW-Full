"""Choose one text of a game script file and type its replacement."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.core.structured_binary_editor import StructuredStringField


class StructuredTextDialog(QDialog):
    def __init__(self, parent: QWidget | None, name: str, fields: Sequence[StructuredStringField]) -> None:
        super().__init__(parent)
        self.setObjectName("layout_cdmw_ui_archive_browser_structured_text_dialog")
        self.setWindowTitle(f"Edit Text - {name}")
        self.resize(760, 520)
        self._fields = {field.index: field for field in fields}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        intro = QLabel(
            "Choose a text and type its replacement. The new text cannot be longer than the old one, "
            "because the file keeps its size. Shorter text is filled up with empty characters."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search the texts of this file")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Text", "Kind", "Position"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.addTopLevelItems([self._row(field) for field in fields])
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.tree, stretch=1)
        self.replacement = QLineEdit()
        layout.addWidget(self.replacement)
        self.room = QLabel()
        layout.addWidget(self.room)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.save_button = buttons.addButton("Save Copy...", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.search.textChanged.connect(self._filter)
        self.tree.currentItemChanged.connect(self._select)
        self.replacement.textChanged.connect(self._check)
        self.tree.setCurrentItem(self.tree.topLevelItem(0))

    @staticmethod
    def _row(field: StructuredStringField) -> QTreeWidgetItem:
        row = QTreeWidgetItem([field.text, field.kind.replace("_", " "), f"0x{field.offset:X}"])
        row.setData(0, Qt.ItemDataRole.UserRole, field.index)
        row.setToolTip(0, field.text)
        return row

    def selected_field(self) -> StructuredStringField | None:
        row = self.tree.currentItem()
        return self._fields.get(row.data(0, Qt.ItemDataRole.UserRole)) if row is not None else None

    def _filter(self, text: str) -> None:
        wanted = text.strip().casefold()
        for index in range(self.tree.topLevelItemCount()):
            row = self.tree.topLevelItem(index)
            row.setHidden(wanted not in row.text(0).casefold())

    def _select(self, *_args: object) -> None:
        field = self.selected_field()
        self.replacement.setText(field.text if field is not None else "")
        self._check()

    def _check(self, *_args: object) -> None:
        field = self.selected_field()
        used = len(self.replacement.text().encode("utf-8"))
        room = field.length if field is not None else 0
        changed = field is not None and self.replacement.text() != field.text
        self.save_button.setEnabled(changed and used <= room)
        over = f" Shorten it by {used - room:,}." if used > room else ""
        self.room.setText(f"{used:,} of {room:,} bytes used.{over}")


__all__ = ["StructuredTextDialog"]
