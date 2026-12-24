"""Pick saved drafts, built mods and item packages to put into a project."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout, QWidget


class SavedWorkPicker(QDialog):
    def __init__(self, title: str, rows: Sequence[tuple[object, str]], *, ticked: Sequence[object] = (),
                 parent: QWidget | None = None) -> None:
        """``rows`` are (saved work row, its text); the rows in ``ticked`` start ticked."""

        super().__init__(parent)
        self.setObjectName("SavedWorkPicker")
        self.setWindowTitle(title)
        self.resize(560, 420)
        layout = QVBoxLayout(self)
        self.filter_edit = QLineEdit()
        self.filter_edit.setObjectName("SavedWorkPickerFilter")
        self.filter_edit.setPlaceholderText("Filter by name or game file")
        self.filter_edit.setClearButtonEnabled(True)
        layout.addWidget(self.filter_edit)
        self.list = QListWidget()
        self.list.setObjectName("SavedWorkPickerList")
        self._rows = [row for row, _text in rows]
        for row, text in rows:
            item = QListWidgetItem(text)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            chosen = any(row is one for one in ticked)
            item.setCheckState(Qt.CheckState.Checked if chosen else Qt.CheckState.Unchecked)
            self.list.addItem(item)
        layout.addWidget(self.list, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.add_button = buttons.addButton("Add", QDialogButtonBox.ButtonRole.AcceptRole)
        self.add_button.setObjectName("SavedWorkPickerAdd")
        self.add_button.setProperty("primaryAction", True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.filter_edit.textChanged.connect(self._filter)
        self.list.itemChanged.connect(lambda _item: self._sync())
        self._sync()

    def _filter(self, text: str) -> None:
        wanted = text.strip().casefold()
        for index in range(self.list.count()):
            item = self.list.item(index)
            item.setHidden(bool(wanted) and wanted not in item.text().casefold())

    def _sync(self) -> None:
        self.add_button.setEnabled(bool(self.chosen()))

    def chosen(self) -> tuple[object, ...]:
        return tuple(row for index, row in enumerate(self._rows)
                     if self.list.item(index).checkState() == Qt.CheckState.Checked)


__all__ = ["SavedWorkPicker"]
