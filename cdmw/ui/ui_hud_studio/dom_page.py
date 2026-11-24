"""Layouts page: the live element tree of a compiled `.uibinary`, with settled-field edits.

Choosing a layout decodes it on the studio's worker (a newer choice drops the older
result) and proves it re-encodes byte for byte before anything can be edited. The
tree shows every element of the root and of each component; the details pane edits
an element's classes, id, plain attributes and plain text as `LayoutEdit`s in the
recipe. Events, `$...$` expressions and override records are shown read-only.

Evidence limit, shown on the page: each layout ships as a `_game` and a
`_component_game` copy, and templates appear expanded inside the layouts that use
them. Which copy the game loads is not known, so an edit is untested in game.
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

from cdmw.domain.ui_hud.layout_edits import LayoutEditError, node_at, record_edit

_ROLE = Qt.ItemDataRole.UserRole
EVIDENCE_NOTE = ("Each layout ships as a _game and a _component_game copy, and templates are copied into the "
                 "layouts that use them. Which copy the game loads is unknown: layout edits are untested in game.")


class DomTreePage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__()
        self.setObjectName("uiHudDomPage")
        self.studio = studio
        self.current_file = ""
        self.document = None
        self.rows: list = []
        self._wanted = ""
        outer = QVBoxLayout(self)
        note = QLabel(EVIDENCE_NOTE)
        note.setObjectName("uiHudDomEvidence")
        note.setWordWrap(True)
        outer.addWidget(note)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.filter = QLineEdit()
        self.filter.setObjectName("uiHudDomFilter")
        self.filter.setPlaceholderText("Filter layouts")
        self.filter.textChanged.connect(self._refill_files)
        left_layout.addWidget(self.filter)
        self.files = QListWidget()
        self.files.setObjectName("uiHudDomFiles")
        self.files.currentItemChanged.connect(self._file_chosen)
        left_layout.addWidget(self.files, 1)
        splitter.addWidget(left)

        middle = QWidget()
        middle_layout = QVBoxLayout(middle)
        middle_layout.setContentsMargins(0, 0, 0, 0)
        self.node_filter = QLineEdit()
        self.node_filter.setObjectName("uiHudDomNodeFilter")
        self.node_filter.setPlaceholderText("Find an element by id, name or class")
        self.node_filter.returnPressed.connect(self.find_next)
        middle_layout.addWidget(self.node_filter)
        self.tree = QTreeWidget()
        self.tree.setObjectName("uiHudDomTree")
        self.tree.setHeaderLabels(["Element", "Kind", "Classes"])
        self.tree.currentItemChanged.connect(self._node_chosen)
        middle_layout.addWidget(self.tree, 1)
        splitter.addWidget(middle)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel("Choose an element")
        self.title.setObjectName("uiHudDomTitle")
        self.title.setWordWrap(True)
        right_layout.addWidget(self.title)
        self.classes_edit = QLineEdit()
        self.classes_edit.setObjectName("uiHudDomClasses")
        self.classes_edit.setPlaceholderText("classes, separated by spaces")
        self.set_classes_button = QPushButton("Set classes")
        self.set_classes_button.setObjectName("uiHudDomSetClasses")
        self.set_classes_button.clicked.connect(self.set_classes)
        right_layout.addLayout(self._row(QLabel("Classes"), self.classes_edit, self.set_classes_button))
        self.id_edit = QLineEdit()
        self.id_edit.setObjectName("uiHudDomId")
        self.set_id_button = QPushButton("Set id")
        self.set_id_button.setObjectName("uiHudDomSetId")
        self.set_id_button.clicked.connect(self.set_id)
        right_layout.addLayout(self._row(QLabel("Id"), self.id_edit, self.set_id_button))
        self.attributes = QTableWidget(0, 3)
        self.attributes.setObjectName("uiHudDomAttributes")
        self.attributes.setHorizontalHeaderLabels(["Attribute", "Shipped", "Your edit"])
        self.attributes.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.attributes.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.attributes.currentCellChanged.connect(self._attribute_chosen)
        right_layout.addWidget(self.attributes, 2)
        self.attr_name = QLineEdit()
        self.attr_name.setObjectName("uiHudDomAttrName")
        self.attr_name.setPlaceholderText("attribute")
        self.attr_value = QLineEdit()
        self.attr_value.setObjectName("uiHudDomAttrValue")
        self.attr_value.setPlaceholderText("value")
        self.set_attr_button = QPushButton("Set")
        self.set_attr_button.setObjectName("uiHudDomSetAttribute")
        self.set_attr_button.clicked.connect(self.set_attribute)
        self.remove_attr_button = QPushButton("Remove")
        self.remove_attr_button.setObjectName("uiHudDomRemoveAttribute")
        self.remove_attr_button.clicked.connect(self.remove_attribute)
        right_layout.addLayout(self._row(self.attr_name, self.attr_value, self.set_attr_button,
                                         self.remove_attr_button))
        self.texts = QListWidget()
        self.texts.setObjectName("uiHudDomTexts")
        self.texts.currentRowChanged.connect(self._text_chosen)
        right_layout.addWidget(self.texts, 1)
        self.text_edit = QLineEdit()
        self.text_edit.setObjectName("uiHudDomText")
        self.set_text_button = QPushButton("Set text")
        self.set_text_button.setObjectName("uiHudDomSetText")
        self.set_text_button.clicked.connect(self.set_text)
        right_layout.addLayout(self._row(self.text_edit, self.set_text_button))
        self.undo_button = QPushButton("Undo my edits of this element")
        self.undo_button.setObjectName("uiHudDomUndo")
        self.undo_button.clicked.connect(self.undo_element)
        right_layout.addWidget(self.undo_button)
        self.events = QPlainTextEdit()
        self.events.setObjectName("uiHudDomEvents")
        self.events.setReadOnly(True)
        self.events.setPlaceholderText("Events of this element (read-only)")
        right_layout.addWidget(self.events, 1)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 4)
        splitter.setStretchFactor(2, 3)
        outer.addWidget(splitter, 1)
        self.message = QLabel("")
        self.message.setObjectName("uiHudDomMessage")
        self.message.setWordWrap(True)
        outer.addWidget(self.message)
        studio.recipe_changed.connect(self._recipe_changed)

    @staticmethod
    def _row(*widgets) -> QHBoxLayout:
        row = QHBoxLayout()
        for widget in widgets:
            row.addWidget(widget, 1 if isinstance(widget, QLineEdit) else 0)
        return row

    # --- files -----------------------------------------------------------------------

    def on_index_ready(self) -> None:
        self._refill_files()
        if self._wanted:
            self.select_file(self._wanted)

    def on_recipe_replaced(self) -> None:
        self._refill_files()
        self._refill_tree()

    def _refill_files(self, *_args) -> None:
        index = self.studio.index
        if index is None:
            return
        needle = self.filter.text().strip().lower()
        edited = {edit.file for edit in self.studio.recipe.dom}
        self.files.blockSignals(True)
        self.files.clear()
        for path in index.uibinary_paths:
            if needle and needle not in path:
                continue
            item = QListWidgetItem(("* " if path in edited else "") + path)
            item.setData(_ROLE, path)
            self.files.addItem(item)
            if path == self.current_file:
                self.files.setCurrentItem(item)
        self.files.blockSignals(False)

    def select_file(self, path: str) -> None:
        from cdmw.services.ui_hud_index import normalize

        path = normalize(path)
        if not path.endswith(".uibinary"):
            return
        self._wanted = path
        for row in range(self.files.count()):
            item = self.files.item(row)
            if item.data(_ROLE) == path:
                self.files.setCurrentItem(item)
                return

    def _file_chosen(self, current, _previous) -> None:
        if current is not None:
            self.load_file(str(current.data(_ROLE)))

    def load_file(self, path: str) -> None:
        index = self.studio.index
        if index is None:
            return
        self.current_file = path
        self.document = None
        self.rows = []
        self.tree.clear()
        self._show_node()
        self.message.setText(f"Reading {path}...")

        def task(_stop):
            from cdmw.services.ui_hud_layout import layout_rows, load_layout

            document = load_layout(index.read(path))
            return path, document, layout_rows(document)

        def done(result) -> None:
            loaded, document, rows = result
            if loaded != self.current_file:
                return
            self.document, self.rows = document, rows
            self.message.setText(f"{loaded}: {len(rows)} elements, {len(document.components)} components; "
                                 f"compiled from {document.source_path}. It re-encodes byte for byte.")
            self._refill_tree()

        self.studio.run("dom", task, done,
                        lambda text: self.message.setText(f"CDMW will not edit {path}: {text}"))

    # --- tree ------------------------------------------------------------------------

    def _edited_paths(self) -> set:
        return {edit.path for edit in self.studio.recipe.dom if edit.file == self.current_file}

    def _refill_tree(self) -> None:
        current = self.current_path()
        self.tree.setUpdatesEnabled(False)
        self.tree.blockSignals(True)
        self.tree.clear()
        edited = self._edited_paths()
        stack: list[QTreeWidgetItem] = []
        groups: dict[tuple, QTreeWidgetItem] = {}
        select = None
        for row in self.rows:
            label = ("* " if row.path in edited else "") + row.label
            item = QTreeWidgetItem([label, row.kind, " ".join(row.classes)])
            item.setData(0, _ROLE, row.path)
            if not row.editable:
                item.setToolTip(0, row.note)
            if row.depth == 0:
                stack = [item]
                if row.path[0] == "root":
                    self.tree.addTopLevelItem(item)
                else:
                    key = row.path[:2]
                    group = groups.get(key)
                    if group is None:
                        name = self.document.components[row.path[1]]["name"] if self.document else str(row.path[1])
                        group = QTreeWidgetItem([f"component {name}", "component", ""])
                        groups[key] = group
                        self.tree.addTopLevelItem(group)
                    group.addChild(item)
            else:
                del stack[row.depth:]
                if stack:
                    stack[-1].addChild(item)
                stack.append(item)
            if row.path == current:
                select = item
        self.tree.blockSignals(False)
        self.tree.setUpdatesEnabled(True)
        if select is not None:
            self.tree.setCurrentItem(select)
        self._show_node()

    def current_path(self) -> Optional[tuple]:
        item = self.tree.currentItem()
        if item is None:
            return None
        path = item.data(0, _ROLE)
        return tuple(path) if path else None

    def current_node(self):
        path = self.current_path()
        if path is None or self.document is None:
            return None, None
        return path, node_at(self.document.data, path)

    def find_next(self) -> None:
        needle = self.node_filter.text().strip().lower()
        if not needle:
            return
        items = self.tree.findItems(needle, Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive, 0)
        items += [item for item in self.tree.findItems(needle, Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive, 2)
                  if item not in items]
        if not items:
            self.message.setText(f"No element matches {needle!r}.")
            return
        current = self.tree.currentItem()
        position = items.index(current) + 1 if current in items else 0
        self.tree.setCurrentItem(items[position % len(items)])

    def _node_chosen(self, *_args) -> None:
        self._show_node()

    def _my_edits(self, path) -> dict:
        found = {}
        for edit in self.studio.recipe.dom:
            if edit.file == self.current_file and edit.path == path:
                found[(edit.op, edit.key)] = edit
        return found

    def _show_node(self) -> None:
        path, node = self.current_node()
        enabled = node is not None and node["kind"] != 9 and node.get("override") is None
        for widget in (self.classes_edit, self.set_classes_button, self.id_edit, self.set_id_button,
                       self.attr_name, self.attr_value, self.set_attr_button, self.remove_attr_button,
                       self.text_edit, self.set_text_button):
            widget.setEnabled(enabled)
        self.attributes.setRowCount(0)
        self.texts.clear()
        if node is None:
            self.title.setText("Choose an element")
            self.classes_edit.clear()
            self.id_edit.clear()
            self.events.setPlainText("")
            return
        mine = self._my_edits(path)
        note = "" if enabled else " Override record: kept exactly as shipped."
        self.title.setText(f"{'/'.join(str(step) for step in path)} in {self.current_file}.{note}")
        classes = mine.get(("classes", ""))
        self.classes_edit.setText(" ".join(classes.value if classes else node.get("classes") or ()))
        element_id = mine.get(("id", ""))
        self.id_edit.setText(element_id.value if element_id else str(node.get("id") or ""))
        shipped = [tuple(pair) for pair in node.get("attributes") or ()]
        names = [name for name, _value in shipped] + [key for op, key in mine if op == "attribute"
                                                       and key not in {name for name, _ in shipped}]
        self.attributes.setRowCount(len(names))
        values = dict(shipped)
        for row, name in enumerate(names):
            edit = mine.get(("attribute", name))
            yours = "" if edit is None else ("(removed)" if edit.value is None else str(edit.value))
            for column, text in enumerate((name, values.get(name, ""), yours)):
                self.attributes.setItem(row, column, QTableWidgetItem(text))
        for position, text in enumerate(node.get("texts") or ()):
            edit = mine.get(("text", str(position)))
            self.texts.addItem(text if edit is None else f"{edit.value}   (was: {text})")
        from cdmw.services.ui_hud_layout import _event_summary

        self.events.setPlainText("\n".join(_event_summary(node.get("events"))))

    def _attribute_chosen(self, row: int, *_args) -> None:
        if row < 0 or self.attributes.item(row, 0) is None:
            return
        self.attr_name.setText(self.attributes.item(row, 0).text())
        yours = self.attributes.item(row, 2).text()
        self.attr_value.setText(yours if yours and yours != "(removed)" else self.attributes.item(row, 1).text())

    def _text_chosen(self, row: int) -> None:
        _path, node = self.current_node()
        if node is None or row < 0:
            return
        edit = self._my_edits(self.current_path()).get(("text", str(row)))
        self.text_edit.setText(edit.value if edit else (node.get("texts") or [""])[row])

    def _recipe_changed(self) -> None:
        if self.document is not None:
            self._show_node()

    # --- edits ---------------------------------------------------------------------------

    def _record(self, op: str, value, key: str = "") -> bool:
        path, node = self.current_node()
        if node is None:
            self.message.setText("Choose an element first.")
            return False
        try:
            edit = record_edit(self.current_file, path, node, op, value, key)
        except LayoutEditError as exc:
            self.message.setText(str(exc))
            return False
        self.studio.add_dom([edit])
        self.message.setText(f"Recorded {edit.describe()}. Nothing is written until you export.")
        self._mark_current()
        return True

    def _mark_current(self) -> None:
        item = self.tree.currentItem()
        if item is not None and not item.text(0).startswith("* "):
            item.setText(0, "* " + item.text(0))

    def set_classes(self) -> bool:
        return self._record("classes", self.classes_edit.text().split())

    def set_id(self) -> bool:
        return self._record("id", self.id_edit.text().strip())

    def set_attribute(self) -> bool:
        return self._record("attribute", self.attr_value.text(), self.attr_name.text().strip())

    def remove_attribute(self) -> bool:
        return self._record("attribute", None, self.attr_name.text().strip())

    def set_text(self) -> bool:
        row = self.texts.currentRow()
        if row < 0:
            self.message.setText("Choose a text entry first.")
            return False
        return self._record("text", self.text_edit.text(), str(row))

    def undo_element(self) -> None:
        path = self.current_path()
        edits = [edit for edit in self.studio.recipe.dom if edit.file == self.current_file and edit.path == path]
        if edits:
            self.studio.remove_dom(edits)
            item = self.tree.currentItem()
            if item is not None and item.text(0).startswith("* "):
                item.setText(0, item.text(0)[2:])
            self.message.setText(f"Removed {len(edits)} edit(s) of this element.")


__all__ = ["DomTreePage", "EVIDENCE_NOTE"]
