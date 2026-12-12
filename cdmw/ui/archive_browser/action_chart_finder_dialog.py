"""Find the action chart a character uses, by character and weapon slot."""

from __future__ import annotations

from typing import Mapping, Optional, Sequence

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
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

from cdmw.services.action_chart_edit_service import CHART_ROOT, CharacterChartRow, is_editable_action_chart_path

_PATH_ROLE = Qt.ItemDataRole.UserRole + 1


def _key(value: str) -> str:
    return value.replace("\\", "/").strip().strip("/").casefold()


class ActionChartFinderDialog(QDialog):
    """Lists every character package's charts; `selected_path` is the chart to edit."""

    def __init__(
        self,
        rows: Sequence[CharacterChartRow],
        *,
        available: Optional[set[str]] = None,
        includes: Optional[Mapping[str, Sequence[str]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.selected_path = ""
        self._available = {_key(path) for path in available} if available is not None else None
        self._includes = {_key(path): children for path, children in (includes or {}).items()}
        self._search: dict[QTreeWidgetItem, str] = {}
        self._expanded: Optional[set[QTreeWidgetItem]] = None
        self.setWindowTitle("Find Action Chart by Character")
        self.resize(900, 640)
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Each character package names the chart for its main actions and one per weapon slot. "
            "Player_Kliff's Sword slot, for example, is upperaction/1_pc/1_phm/sword_upper. "
            "Select a chart and click Edit Chart."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        hint = QLabel(
            "Which chart plays depends on the weapons equipped: check the slot for that loadout and the charts it "
            "includes. Kliff's dual-wield idle, for example, comes from dualweapon_upper, which his SubWeapon chart "
            "includes."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter by character, slot or chart...")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._filter)
        find = QShortcut(QKeySequence.StandardKey.Find, self)
        find.activated.connect(self.filter_edit.setFocus)
        find.activated.connect(self.filter_edit.selectAll)
        layout.addWidget(self.filter_edit)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Character / slot", "Chart", "Status"])
        self.tree.setUniformRowHeights(True)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.tree.setColumnWidth(0, 340)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setColumnHidden(2, True)
        self.tree.itemActivated.connect(self._edit)
        self.tree.itemSelectionChanged.connect(self._sync)
        self.tree.itemCollapsed.connect(self._sync)
        self.tree.itemExpanded.connect(self._sync)
        layout.addWidget(self.tree, 1)
        self.message_label = QLabel()
        self.message_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_label.setWordWrap(True)
        layout.addWidget(self.message_label, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel, self)
        self.edit_button = buttons.addButton("Edit Chart", QDialogButtonBox.ButtonRole.AcceptRole)
        self.edit_button.setDefault(True)
        buttons.accepted.connect(self._edit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._fill(rows)
        self.tree.setVisible(bool(rows))
        self.message_label.setVisible(not rows)
        if not rows:
            self.message_label.setText("No action charts found in the current archives.")
            self.filter_edit.setEnabled(False)
        self._sync()

    def _fill(self, rows: Sequence[CharacterChartRow]) -> None:
        packages: dict[str, QTreeWidgetItem] = {}
        for row in rows:
            parent = packages.get(row.package)
            if parent is None:
                parent = QTreeWidgetItem(self.tree, [row.package, ""])
                packages[row.package] = parent
                self._search[parent] = _key(row.package)
            child = self._chart_item(parent, row.slot, row.chart, row.archive_path)
            if row.main:
                font = child.font(0)
                font.setBold(True)
                child.setFont(0, font)
            self._add_included(child, row.archive_path)

    def _chart_item(self, parent: QTreeWidgetItem, slot: str, name: str, path: str) -> QTreeWidgetItem:
        child = QTreeWidgetItem(parent, [slot, name])
        child.setData(0, _PATH_ROLE, path)
        child.setToolTip(0, slot)
        child.setToolTip(1, path)
        key = _key(path)
        self._search[child] = f"{slot.casefold()} {key}"
        if self._available is not None and key not in self._available:
            child.setText(2, "Missing")
            child.setToolTip(2, "This chart is not in the loaded archives.")
        elif not is_editable_action_chart_path(path):
            child.setText(2, "Not editable")
        if child.text(2):
            child.setDisabled(True)
            self.tree.setColumnHidden(2, False)
        return child

    def _add_included(self, item: QTreeWidgetItem, chart: str) -> None:
        """List the charts `chart` includes under it, each chart once per slot."""

        seen = {_key(chart)}
        stack = [(item, path) for path in reversed(self._includes.get(_key(chart), ()))]
        while stack:
            parent, path = stack.pop()
            key = _key(path)
            if key in seen:
                continue
            seen.add(key)
            name = path.replace("\\", "/").strip("/")
            if key.startswith(CHART_ROOT):
                name = name[len(CHART_ROOT):]
            if name.lower().endswith(".paac"):
                name = name[: -len(".paac")]
            child = self._chart_item(parent, "includes", name, path)
            stack.extend((child, sub) for sub in reversed(self._includes.get(key, ())))

    def _filter(self, text: str) -> None:
        query = _key(text)
        terms = query.split()
        if self._expanded is None:
            if not terms:
                return
            self._expanded = {item for item in self._search if item.isExpanded()}

        # Parents precede children. A query like "Kliff SubWeapon dual" can
        # match across the package, slot and include on a single branch.
        remaining = {}
        visible = set()
        matches = []
        for item, name in self._search.items():
            remaining[item] = [term for term in remaining.get(item.parent(), terms) if term not in name]
            if not remaining[item]:
                visible.add(item)
                if item.parent() is not None:
                    matches.append(item)

        # Keep each matching item's ancestry visible, even for nested includes.
        for item in reversed(self._search):
            shown = item in visible
            if shown and item.parent() is not None:
                visible.add(item.parent())
            item.setHidden(not shown)
            if item.childCount():
                item.setExpanded(shown if terms else item in self._expanded)
        if not terms:
            self._expanded = None
        # A pasted archive path identifies one chart even if several slots use
        # it and each matching row also shows all of that chart's includes.
        target = matches[0] if terms and len(matches) == 1 else None
        if query.endswith(".paac"):
            target = next((item for item in matches if _key(item.data(0, _PATH_ROLE)) == query), target)
        if target is not None and not target.isDisabled():
            self.tree.setCurrentItem(target)
        elif remaining.get(self.tree.currentItem()) or not self._current_path():
            self.tree.setCurrentItem(None)
        self.tree.setVisible(bool(visible))
        self.message_label.setVisible(not visible)
        self.message_label.setText("" if visible else "No results match the current filters.")
        self._sync()

    def _current_path(self) -> str:
        item = self.tree.currentItem()
        if item is None or item.isDisabled() or item.isHidden() or not item.isSelected():
            return ""
        parent = item.parent()
        while parent is not None:
            if parent.isHidden() or not parent.isExpanded():
                return ""
            parent = parent.parent()
        return str(item.data(0, _PATH_ROLE) or "")

    def _sync(self) -> None:
        self.edit_button.setEnabled(bool(self._current_path()))

    def _edit(self) -> None:
        path = self._current_path()
        if path:
            self.selected_path = path
            self.accept()


__all__ = ["ActionChartFinderDialog"]
