"""Choose one chart to continue from a multi-chart mod."""

from __future__ import annotations

from pathlib import PurePosixPath

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHeaderView, QLabel, QLineEdit, QSizePolicy, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from cdmw.services.action_chart_edit_service import ChartMod


class ActionChartModDialog(QDialog):
    """Keep the original archive path separate from its display name and translation."""

    def __init__(self, mod: ChartMod, *, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.selected_path = ""
        self.setWindowTitle("Open Action Chart Mod")
        self.resize(760, 480)
        layout = QVBoxLayout(self)
        title = QLabel(f"Mod: {mod.title}, {len(mod.charts)} chart(s)")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title.setWordWrap(True)
        title.setToolTip(f"{mod.title}\n{mod.folder}")
        layout.addWidget(title)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter charts")
        self.filter_edit.setClearButtonEnabled(True)
        layout.addWidget(self.filter_edit)
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setHeaderLabels(["Chart", "Folder"])
        self.tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.tree.setColumnWidth(0, 270)
        for path in sorted(mod.charts, key=str.casefold):
            file = PurePosixPath(path.replace("\\", "/"))
            item = QTreeWidgetItem([file.name, str(file.parent)])
            item.setData(0, Qt.ItemDataRole.UserRole, path)
            item.setToolTip(0, path)
            item.setToolTip(1, path)
            self.tree.addTopLevelItem(item)
        layout.addWidget(self.tree, 1)
        self.empty_label = QLabel("No matches")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty_label, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel, self)
        self.edit_button = buttons.addButton("Edit Chart", QDialogButtonBox.ButtonRole.AcceptRole)
        self.edit_button.setDefault(True)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._edit)
        layout.addWidget(buttons)
        self.filter_edit.textChanged.connect(self._filter)
        self.tree.itemSelectionChanged.connect(self._sync)
        self.tree.itemActivated.connect(self._edit)
        self._filter("")

    def _filter(self, text: str) -> None:
        terms = text.replace("\\", "/").casefold().split()
        first = None
        for row in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(row)
            path = item.data(0, Qt.ItemDataRole.UserRole).replace("\\", "/").casefold()
            item.setHidden(not all(term in path for term in terms))
            if first is None and not item.isHidden():
                first = item
        if not self._path():
            self.tree.setCurrentItem(first)
        self.empty_label.setVisible(first is None)
        self.tree.setVisible(first is not None)
        self._sync()

    def _path(self) -> str:
        item = self.tree.currentItem()
        if item is None or item.isHidden() or not item.isSelected():
            return ""
        return item.data(0, Qt.ItemDataRole.UserRole)

    def _sync(self) -> None:
        self.edit_button.setEnabled(bool(self._path()))

    def _edit(self) -> None:
        path = self._path()
        if path:
            self.selected_path = path
            self.accept()
