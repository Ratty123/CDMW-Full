"""All Edits page: every delta in the recipe, in one reviewable list."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

_ROLE = Qt.ItemDataRole.UserRole


class EditsPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__()
        self.setObjectName("uiHudEditsPage")
        self.studio = studio
        layout = QVBoxLayout(self)
        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.table = QTableWidget(0, 4)
        self.table.setObjectName("uiHudEditsTable")
        self.table.setHorizontalHeaderLabels(["Game file", "Selector or target", "Property", "Value"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        remove = QPushButton("Remove selected edits")
        remove.setObjectName("uiHudRemoveEdits")
        remove.clicked.connect(self.remove_selected)
        row.addWidget(remove)
        clear = QPushButton("Remove every edit")
        clear.setObjectName("uiHudClearEdits")
        clear.clicked.connect(studio.clear_recipe)
        row.addWidget(clear)
        row.addStretch(1)
        layout.addLayout(row)
        studio.recipe_changed.connect(self.refresh)
        self.refresh()

    def on_recipe_replaced(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        recipe = self.studio.recipe
        rows = [(edit.file, edit.selector, edit.property, "(removed)" if edit.removes else str(edit.value), ("css", edit))
                for edit in recipe.css]
        rows += [(item.target, f"{item.kind} replacement", "file", item.source, ("file", item)) for item in recipe.replacements]
        rows += [(edit.file, edit.describe_target(), edit.op, edit.describe_value(), ("dom", edit)) for edit in recipe.dom]
        self.table.setRowCount(len(rows))
        for number, row in enumerate(rows):
            for column, text in enumerate(row[:4]):
                item = QTableWidgetItem(str(text))
                if column == 0:
                    item.setData(_ROLE, row[4])
                self.table.setItem(number, column, item)
        files = len(recipe.files)
        self.summary.setText(f"{len(recipe.css)} stylesheet edit(s), {len(recipe.replacements)} replacement(s) and "
                             f"{len(recipe.dom)} layout edit(s) across {files} game file(s). "
                             "Nothing is written until you export.")

    def remove_selected(self) -> None:
        from dataclasses import replace

        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        css, files, dom = [], set(), set()
        for row in rows:
            kind, item = self.table.item(row, 0).data(_ROLE)
            if kind == "css":
                css.append(item)
            elif kind == "file":
                files.add(item.target)
            else:
                dom.add(item.edit_key)
        recipe = self.studio.recipe
        recipe = recipe.with_css([edit for edit in recipe.css if edit.key not in {e.key for e in css}])
        recipe = replace(recipe, replacements=tuple(item for item in recipe.replacements if item.target not in files),
                         dom=tuple(edit for edit in recipe.dom if edit.edit_key not in dom))
        self.studio.update_recipe(recipe)
