"""Stylesheets page: browse any shipped `.css`, its rules and properties, and edit them as deltas.

Choosing a file parses it on the studio's worker (a newer choice cancels the older
parse). Edits go into the recipe as `CssEdit`s; the shipped file is never changed.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.ui_hud.css_delta import CssEdit
from cdmw.domain.ui_hud.css_document import CssDocument, CssParseError, normalize_prelude

_ROLE_PATH = Qt.ItemDataRole.UserRole
_ROLE_OCC = Qt.ItemDataRole.UserRole + 1


class StylesheetPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__()
        self.setObjectName("uiHudStylesheetPage")
        self.studio = studio
        self.current_file = ""
        self.current_document: Optional[CssDocument] = None
        self._wanted = ""
        outer = QVBoxLayout(self)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.filter = QLineEdit()
        self.filter.setObjectName("uiHudCssFilter")
        self.filter.setPlaceholderText("Filter stylesheets")
        self.filter.textChanged.connect(self._refill_files)
        left_layout.addWidget(self.filter)
        self.files = QListWidget()
        self.files.setObjectName("uiHudCssFiles")
        self.files.currentItemChanged.connect(self._file_chosen)
        left_layout.addWidget(self.files, 1)
        splitter.addWidget(left)

        middle = QWidget()
        middle_layout = QVBoxLayout(middle)
        middle_layout.setContentsMargins(0, 0, 0, 0)
        self.rule_filter = QLineEdit()
        self.rule_filter.setObjectName("uiHudRuleFilter")
        self.rule_filter.setPlaceholderText("Filter selectors")
        self.rule_filter.textChanged.connect(self._refill_rules)
        middle_layout.addWidget(self.rule_filter)
        self.rules = QTreeWidget()
        self.rules.setObjectName("uiHudCssRules")
        self.rules.setHeaderLabels(["Selector", "Properties"])
        self.rules.currentItemChanged.connect(self._rule_chosen)
        middle_layout.addWidget(self.rules, 1)
        add_row = QHBoxLayout()
        self.new_selector = QLineEdit()
        self.new_selector.setObjectName("uiHudNewSelector")
        self.new_selector.setPlaceholderText("New selector, e.g. #MyWidget")
        add_row.addWidget(self.new_selector, 1)
        self.add_rule_button = QPushButton("Add rule")
        self.add_rule_button.setObjectName("uiHudAddRule")
        self.add_rule_button.clicked.connect(self.add_rule)
        add_row.addWidget(self.add_rule_button)
        middle_layout.addLayout(add_row)
        splitter.addWidget(middle)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.rule_title = QLabel("Choose a rule")
        self.rule_title.setWordWrap(True)
        right_layout.addWidget(self.rule_title)
        self.properties = QTableWidget(0, 3)
        self.properties.setObjectName("uiHudCssProperties")
        self.properties.setHorizontalHeaderLabels(["Property", "Shipped", "Your edit"])
        self.properties.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.properties.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.properties.currentCellChanged.connect(self._property_chosen)
        right_layout.addWidget(self.properties, 2)
        edit_row = QHBoxLayout()
        self.prop_name = QLineEdit()
        self.prop_name.setObjectName("uiHudPropName")
        self.prop_name.setPlaceholderText("property")
        self.prop_value = QLineEdit()
        self.prop_value.setObjectName("uiHudPropValue")
        self.prop_value.setPlaceholderText("value")
        self.set_button = QPushButton("Set")
        self.set_button.setObjectName("uiHudSetProperty")
        self.set_button.clicked.connect(self.set_property)
        self.remove_button = QPushButton("Remove property")
        self.remove_button.setObjectName("uiHudRemoveProperty")
        self.remove_button.clicked.connect(self.remove_property)
        self.revert_button = QPushButton("Undo my edit")
        self.revert_button.setObjectName("uiHudRevertProperty")
        self.revert_button.clicked.connect(self.revert_property)
        for widget in (self.prop_name, self.prop_value, self.set_button, self.remove_button, self.revert_button):
            edit_row.addWidget(widget)
        right_layout.addLayout(edit_row)
        self.rule_text = QPlainTextEdit()
        self.rule_text.setObjectName("uiHudRuleText")
        self.rule_text.setReadOnly(True)
        right_layout.addWidget(self.rule_text, 1)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 4)
        outer.addWidget(splitter, 1)
        self.message = QLabel("")
        self.message.setWordWrap(True)
        outer.addWidget(self.message)
        studio.recipe_changed.connect(self._recipe_changed)

    # --- files ---------------------------------------------------------------------

    def on_index_ready(self) -> None:
        self._refill_files()
        if self._wanted:
            self.select_file(self._wanted)

    def _edited_files(self) -> set[str]:
        return {edit.file for edit in self.studio.recipe.css}

    def _refill_files(self, *_args) -> None:
        index = self.studio.index
        if index is None:
            return
        needle = self.filter.text().strip().lower()
        edited = self._edited_files()
        self.files.blockSignals(True)
        self.files.clear()
        for path in index.css_paths:
            if needle and needle not in path:
                continue
            item = QListWidgetItem(("* " if path in edited else "") + path)
            item.setData(_ROLE_PATH, path)
            self.files.addItem(item)
            if path == self.current_file:
                self.files.setCurrentItem(item)
        self.files.blockSignals(False)

    def select_file(self, path: str) -> None:
        self._wanted = path
        for row in range(self.files.count()):
            item = self.files.item(row)
            if item.data(_ROLE_PATH) == path:
                self.files.setCurrentItem(item)
                return

    def _file_chosen(self, current, _previous) -> None:
        if current is None:
            return
        path = str(current.data(_ROLE_PATH))
        self.load_file(path)

    def load_file(self, path: str) -> None:
        index = self.studio.index
        if index is None:
            return
        self.current_file = path
        self.rules.clear()
        self.message.setText(f"Reading {path}...")

        def task(_stop):
            from cdmw.core.ui_css_patch import parse_css_bytes

            return path, parse_css_bytes(index.read(path))

        def done(result) -> None:
            loaded_path, document = result
            if loaded_path != self.current_file:
                return
            self.current_document = document
            self.studio.documents.setdefault(loaded_path, document)
            self.message.setText(f"{loaded_path}: {len(document.blocks())} rules.")
            self._refill_rules()

        self.studio.run("css", task, done, lambda text: self.message.setText(f"Could not read {path}: {text}"))

    # --- rules -------------------------------------------------------------------------

    def _edits_for(self, path: tuple, occurrences: tuple) -> dict[str, CssEdit]:
        found = {}
        for edit in self.studio.recipe.css:
            if edit.file == self.current_file and edit.path == path and edit.occurrences in (occurrences, (-1,) * len(path)):
                found[edit.property] = edit
        return found

    def _refill_rules(self, *_args) -> None:
        document = self.current_document
        self.rules.clear()
        if document is None:
            return
        needle = self.rule_filter.text().strip().lower()
        parents: dict[tuple, QTreeWidgetItem] = {}
        for path, occurrences, block in document.walk():
            label = path[-1] + (f"  (#{occurrences[-1] + 1})" if document.count(path) > 1 else "")
            if needle and len(path) == 1 and needle not in path[0].lower():
                continue
            item = QTreeWidgetItem([label, str(len(block.declarations()))])
            item.setData(0, _ROLE_PATH, path)
            item.setData(0, _ROLE_OCC, occurrences)
            if self._edits_for(path, occurrences):
                item.setText(0, "* " + label)
            parent = parents.get((path[:-1], occurrences[:-1]))
            if parent is not None:
                parent.addChild(item)
            elif len(path) == 1:
                self.rules.addTopLevelItem(item)
            else:
                continue
            parents[(path, occurrences)] = item

    def current_rule(self):
        item = self.rules.currentItem()
        if item is None or self.current_document is None:
            return None, None, None
        path = tuple(item.data(0, _ROLE_PATH))
        occurrences = tuple(item.data(0, _ROLE_OCC))
        return path, occurrences, self.current_document.find(path, occurrences)

    def _rule_chosen(self, *_args) -> None:
        self._show_rule()

    def _show_rule(self) -> None:
        path, occurrences, block = self.current_rule()
        self.properties.setRowCount(0)
        if path is None:
            self.rule_title.setText("Choose a rule")
            self.rule_text.setPlainText("")
            return
        self.rule_title.setText(f"{' > '.join(path)} in {self.current_file}")
        shipped = block.properties() if block is not None else {}
        edits = self._edits_for(path, occurrences)
        names = list(shipped) + [name for name in edits if name not in shipped]
        self.properties.setRowCount(len(names))
        for row, name in enumerate(names):
            edit = edits.get(name)
            mine = "" if edit is None else ("(removed)" if edit.removes else str(edit.value))
            for column, text in enumerate((name, shipped.get(name, ""), mine)):
                self.properties.setItem(row, column, QTableWidgetItem(text))
        self.rule_text.setPlainText(block.text() if block is not None else "")

    def _property_chosen(self, row: int, *_args) -> None:
        if row < 0:
            return
        name = self.properties.item(row, 0)
        shipped = self.properties.item(row, 1)
        mine = self.properties.item(row, 2)
        if name is not None:
            self.prop_name.setText(name.text())
            value = mine.text() if mine is not None and mine.text() and mine.text() != "(removed)" else (
                shipped.text() if shipped is not None else "")
            self.prop_value.setText(value)

    def _recipe_changed(self) -> None:
        self._show_rule()

    # --- edits --------------------------------------------------------------------------

    def _edit(self, value: Optional[str]) -> Optional[CssEdit]:
        path, occurrences, _block = self.current_rule()
        if path is None:
            self.message.setText("Choose a rule first.")
            return None
        name = self.prop_name.text().strip()
        try:
            edit = CssEdit(self.current_file, path, name, value, occurrences)
            if value is not None:
                from cdmw.domain.ui_hud.css_delta import check_edit_value
                from cdmw.domain.ui_hud.css_document import check_property_name as _check_name, check_property_value as _check_value

                _check_name(name)
                _check_value(value)
                check_edit_value(edit)
        except (ValueError, CssParseError) as exc:
            self.message.setText(str(exc))
            return None
        return edit

    def set_property(self) -> None:
        edit = self._edit(self.prop_value.text())
        if edit is not None:
            self.studio.add_css([edit])
            self.message.setText(f"Set {edit.describe()}.")

    def remove_property(self) -> None:
        edit = self._edit(None)
        if edit is not None:
            self.studio.add_css([edit])
            self.message.setText(f"Removed {edit.property} from {edit.selector} (as an edit).")

    def revert_property(self) -> None:
        path, occurrences, _block = self.current_rule()
        name = self.prop_name.text().strip()
        edits = [edit for edit in self.studio.recipe.css if edit.file == self.current_file and edit.path == path
                 and edit.property == name]
        if edits:
            self.studio.remove_css(edits)

    def add_rule(self) -> None:
        selector = normalize_prelude(self.new_selector.text())
        if not selector or not self.current_file:
            self.message.setText("Choose a stylesheet and type a selector.")
            return
        name = self.prop_name.text().strip() or "display"
        value = self.prop_value.text().strip() or "block"
        try:
            edit = CssEdit(self.current_file, (selector,), name, value)
            from cdmw.domain.ui_hud.css_document import check_property_name as _check_name, check_property_value as _check_value, check_selector as _check_prelude

            _check_prelude(selector)
            _check_name(name)
            _check_value(value)
        except (ValueError, CssParseError) as exc:
            self.message.setText(str(exc))
            return
        self.studio.add_css([edit])
        self.message.setText(f"Added {edit.describe()}; the new rule goes at the end of the file on export.")
