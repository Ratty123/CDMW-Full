"""Sound Banks: pick a bank by name, browse Event -> Action -> Container -> Sound -> Media, audition."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from cdmw.domain.audio.hirc_tree import NODE_MEDIA, filter_tree
from cdmw.ui.audio_studio.audition import AuditionPanel
from cdmw.ui.list_columns import ListBesideView, ListColumns, list_pane_width
from cdmw.ui.table_coherence import fit_resizable_columns
from cdmw.ui.page_header import new_panel

_NODE_ROLE = Qt.ItemDataRole.UserRole + 1
_PATH_ROLE = Qt.ItemDataRole.UserRole + 2
_MAXIMUM_SHOWN_TOP_LEVEL = 2_000

_AUTO_EXPAND_ALL_MAX_NODES = 150
_AUTO_EXPAND_UNREACHED_MAX_NODES = 60
_AUTO_EXPAND_EVENTS_PARTIAL_MAX = 25
_AUTO_EXPAND_FILTER_MAX_ITEMS = 400
_SINGLE_CLICK_CHAIN_MAX_SUBTREE = 16


class HircEventsPage(QWidget):
    """Owns no workers: it asks the studio to run `bank` and `audition` work and is handed results."""

    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioHircPage")
        self.view = None
        self.choices = ()
        self._pending_path = ""
        self._auto_expanding = False
        self._base_header_text = ""
        self._bank_pane_width = 0

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        left, left_layout = new_panel()
        self.bank_filter = QLineEdit()
        self.bank_filter.setObjectName("audioStudioBankFilter")
        self.bank_filter.setPlaceholderText("Search banks")
        self.bank_list = QListWidget()
        self.bank_list.setObjectName("audioStudioBankList")
        self.bank_count_label = QLabel("Banks load when the archives are scanned.")
        self.bank_count_label.setObjectName("HintLabel")
        self.bank_count_label.setWordWrap(True)
        left_layout.addWidget(self.bank_filter)
        left_layout.addWidget(self.bank_list, 1)
        left_layout.addWidget(self.bank_count_label)

        right, right_layout = new_panel()
        self.header_label = QLabel("Choose a bank.")
        self.header_label.setObjectName("audioStudioBankHeader")
        self.header_label.setWordWrap(True)
        self.header_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        filter_row = QHBoxLayout()
        filter_row.setContentsMargins(0, 0, 0, 0)
        self.tree_filter = QLineEdit()
        self.tree_filter.setObjectName("audioStudioTreeFilter")
        self.tree_filter.setPlaceholderText("Search this bank by name, id or type")
        self.expand_all_button = QPushButton("Expand All")
        self.expand_all_button.setObjectName("audioStudioHircExpandAll")
        self.collapse_all_button = QPushButton("Collapse All")
        self.collapse_all_button.setObjectName("audioStudioHircCollapseAll")
        filter_row.addWidget(self.tree_filter, 1)
        filter_row.addWidget(self.expand_all_button)
        filter_row.addWidget(self.collapse_all_button)

        self.tree = QTreeWidget()
        self.tree.setObjectName("audioStudioHircTree")
        self.tree.setHeaderLabels(["Name", "Type", "Details"])
        self.tree.setUniformRowHeights(True)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setAlternatingRowColors(True)
        self.columns = ListColumns(self.tree, "audio_bank_contents", (0, 1, 2), least={0: 30, 2: 24}, spare=2)

        self.audition = AuditionPanel(self)
        right_layout.addWidget(self.header_label)
        right_layout.addLayout(filter_row)
        right_layout.addWidget(self.tree, 1)
        right_layout.addWidget(self.audition)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([280, 820])
        self.bank_pane = ListBesideView(splitter, 0, lambda: self._bank_pane_width, share=0.35)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)

        self._bank_filter_timer = QTimer(self)
        self._bank_filter_timer.setSingleShot(True)
        self._bank_filter_timer.setInterval(200)
        self._bank_filter_timer.timeout.connect(self._apply_bank_filter)
        self.bank_filter.textChanged.connect(lambda _text: self._bank_filter_timer.start())
        self._tree_filter_timer = QTimer(self)
        self._tree_filter_timer.setSingleShot(True)
        self._tree_filter_timer.setInterval(250)
        self._tree_filter_timer.timeout.connect(self._fill_tree)
        self.tree_filter.textChanged.connect(lambda _text: self._tree_filter_timer.start())
        self.bank_list.currentItemChanged.connect(self._bank_chosen)
        self.expand_all_button.clicked.connect(self.expand_all)
        self.collapse_all_button.clicked.connect(self.collapse_all)
        self.tree.itemExpanded.connect(self._on_item_expanded)
        self.tree.itemDoubleClicked.connect(lambda item, _column: self.play_item(item))
        self.audition.play_requested.connect(self._play_selected)

    # ------------------------------------------------------------------ banks

    def set_bank_choices(self, choices) -> None:
        self.choices = tuple(choices)
        self.bank_list.blockSignals(True)
        self.bank_list.clear()
        for choice in self.choices:
            item = QListWidgetItem(choice.label)
            item.setData(_PATH_ROLE, choice.path)
            item.setToolTip(f"{choice.path}\nbank id {choice.bank.short_id}"
                            + (" (per language)" if choice.bank.localized else ""))
            self.bank_list.addItem(item)
        self.bank_list.blockSignals(False)
        self._bank_pane_width = list_pane_width(self.bank_list, self.bank_list.parentWidget())
        self.bank_pane.schedule()
        self._apply_bank_filter()
        if self._pending_path:
            path, self._pending_path = self._pending_path, ""
            self.open_bank(path)
        elif self.view is None and self.choices:
            self.header_label.setText(
                "Choose a bank on the left to see its events, containers and sounds."
            )

    def _apply_bank_filter(self) -> None:
        needle = self.bank_filter.text().strip().casefold()
        matches = 0
        for row in range(self.bank_list.count()):
            item = self.bank_list.item(row)
            haystack = f"{item.text()} {item.data(_PATH_ROLE)}".casefold()
            item.setHidden(bool(needle) and needle not in haystack)
            matches += not item.isHidden()
        total = len(self.choices)
        self.bank_count_label.setText(f"{matches:,} of {total:,} named banks." if needle else f"{total:,} named banks.")

    def open_bank(self, path: str) -> bool:
        """Selects the bank stored at `path` (loading it); remembers it until banks are listed."""

        normalized = str(path or "").replace("\\", "/").strip("/").casefold()
        if not self.choices:
            self._pending_path = normalized
            return False
        for row in range(self.bank_list.count()):
            item = self.bank_list.item(row)
            if str(item.data(_PATH_ROLE)).casefold() == normalized:
                item.setHidden(False)
                self.bank_list.setCurrentItem(item)
                self.bank_list.scrollToItem(item)
                return True
        self.studio.load_bank(normalized)
        return False

    def _bank_chosen(self, current, _previous) -> None:
        if current is not None:
            self.studio.load_bank(str(current.data(_PATH_ROLE)))

    # ------------------------------------------------------------------ tree

    def show_loading(self, path: str) -> None:
        self.header_label.setText(f"Reading {path}...")
        self.tree.clear()

    def show_error(self, message: str) -> None:
        self.header_label.setText(message)

    def show_bank(self, view) -> None:
        self.view = view
        title = f"{view.bank_name} ({view.path})" if view.bank_name else view.path
        counts = (f"{len(view.tree.events):,} events, {len(view.embedded_media):,} sounds stored in the bank; "
                  f"{view.decoded_count:,} of {view.object_count:,} Wwise objects read.")
        lines = [title, counts]
        lines.extend(view.notes)
        self._base_header_text = "\n".join(lines)
        self.header_label.setText(self._base_header_text)
        self._fill_tree()

    def _fill_tree(self) -> None:
        self.tree.clear()
        view = self.view
        if view is None:
            return
        filter_text = self.tree_filter.text()
        events = filter_tree(view.tree.events, filter_text)
        unreached = filter_tree(view.tree.unreached, filter_text)
        shown_events = events[:_MAXIMUM_SHOWN_TOP_LEVEL]
        self.tree.setUpdatesEnabled(False)
        try:
            for node in shown_events:
                self.tree.addTopLevelItem(self._item(node))
            if unreached:
                group = QTreeWidgetItem([f"Sounds no event in this bank plays ({len(unreached):,})", "", ""])
                for node in unreached[:_MAXIMUM_SHOWN_TOP_LEVEL]:
                    group.addChild(self._item(node))
                self.tree.addTopLevelItem(group)
            self._smart_expand_tree(filter_text.strip(), bool(unreached), len(shown_events))
            self._fit_tree_columns()
        finally:
            self.tree.setUpdatesEnabled(True)
        if len(events) > _MAXIMUM_SHOWN_TOP_LEVEL:
            self.header_label.setText(
                self._base_header_text
                + f"\nShowing the first {_MAXIMUM_SHOWN_TOP_LEVEL:,} events; filter to narrow."
            )
        elif self._base_header_text:
            self.header_label.setText(self._base_header_text)
        if self.tree.topLevelItemCount() > 0:
            self.tree.setCurrentItem(self.tree.topLevelItem(0))

    def _item(self, node) -> QTreeWidgetItem:
        item = QTreeWidgetItem([node.label, node.kind, node.detail])
        item.setData(0, _NODE_ROLE, node)
        for child in node.children:
            item.addChild(self._item(child))
        return item

    def _count_subtree(self, item: QTreeWidgetItem, limit: int) -> int:
        count = 1
        for index in range(item.childCount()):
            if count >= limit:
                return count
            count += self._count_subtree(item.child(index), limit - count)
        return count

    def _expand_subtree(self, item: QTreeWidgetItem) -> None:
        item.setExpanded(True)
        for index in range(item.childCount()):
            self._expand_subtree(item.child(index))

    def _expand_single_chain(self, item: QTreeWidgetItem) -> QTreeWidgetItem:
        current = item
        while True:
            current.setExpanded(True)
            if current.childCount() != 1:
                return current
            current = current.child(0)

    def _expand_chain(self, item: QTreeWidgetItem) -> None:
        branch = self._expand_single_chain(item)
        if branch.childCount() <= 1:
            return
        if self._count_subtree(branch, _SINGLE_CLICK_CHAIN_MAX_SUBTREE + 1) <= _SINGLE_CLICK_CHAIN_MAX_SUBTREE:
            self._expand_subtree(branch)
            return
        for index in range(branch.childCount()):
            child = branch.child(index)
            if child.childCount() == 1:
                self._expand_single_chain(child)

    def _expand_matching(self, item: QTreeWidgetItem, needle: str, budget: list[int]) -> bool:
        node = item.data(0, _NODE_ROLE)
        if node is not None:
            haystack = f"{node.name} {node.object_id} {node.kind} {node.detail}".casefold()
        else:
            haystack = f"{item.text(0)} {item.text(1)} {item.text(2)}".casefold()
        self_matches = needle in haystack
        child_matched = False
        for index in range(item.childCount()):
            if self._expand_matching(item.child(index), needle, budget):
                child_matched = True
        if child_matched and budget[0] > 0:
            item.setExpanded(True)
            budget[0] -= 1
        elif self_matches and not child_matched and budget[0] > 0:
            self._expand_chain(item)
            budget[0] -= 1
        return self_matches or child_matched

    def _smart_expand_tree(self, filter_text: str, has_unreached: bool, event_count: int) -> None:
        top_count = self.tree.topLevelItemCount()
        if top_count == 0:
            return
        event_items = [self.tree.topLevelItem(i) for i in range(event_count)]
        unreached_group = self.tree.topLevelItem(event_count) if has_unreached and event_count < top_count else None
        self._auto_expanding = True
        try:
            if filter_text:
                total = 0
                for index in range(top_count):
                    total += self._count_subtree(self.tree.topLevelItem(index), _AUTO_EXPAND_FILTER_MAX_ITEMS + 1 - total)
                    if total > _AUTO_EXPAND_FILTER_MAX_ITEMS:
                        break
                if total <= _AUTO_EXPAND_FILTER_MAX_ITEMS:
                    for index in range(top_count):
                        self._expand_subtree(self.tree.topLevelItem(index))
                else:
                    needle = filter_text.casefold()
                    budget = [_AUTO_EXPAND_FILTER_MAX_ITEMS]
                    for index in range(top_count):
                        self._expand_matching(self.tree.topLevelItem(index), needle, budget)
                return

            if event_items:
                event_nodes = 0
                for item in event_items:
                    event_nodes += self._count_subtree(item, _AUTO_EXPAND_ALL_MAX_NODES + 1 - event_nodes)
                    if event_nodes > _AUTO_EXPAND_ALL_MAX_NODES:
                        break
                if event_nodes <= _AUTO_EXPAND_ALL_MAX_NODES:
                    for item in event_items:
                        self._expand_subtree(item)
                    if (
                        unreached_group is not None
                        and self._count_subtree(unreached_group, _AUTO_EXPAND_UNREACHED_MAX_NODES + 1)
                        <= _AUTO_EXPAND_UNREACHED_MAX_NODES
                    ):
                        self._expand_subtree(unreached_group)
                elif event_count <= _AUTO_EXPAND_EVENTS_PARTIAL_MAX:
                    for item in event_items:
                        self._expand_chain(item)
                else:
                    self._expand_chain(event_items[0])
            elif unreached_group is not None:
                if self._count_subtree(unreached_group, _AUTO_EXPAND_ALL_MAX_NODES + 1) <= _AUTO_EXPAND_ALL_MAX_NODES:
                    self._expand_subtree(unreached_group)
                else:
                    unreached_group.setExpanded(True)
                    if unreached_group.childCount() > 0:
                        self._expand_chain(unreached_group.child(0))
        finally:
            self._auto_expanding = False

    def _fit_tree_columns(self) -> None:
        fit_resizable_columns(self.tree)

    def expand_all(self) -> None:
        self._auto_expanding = True
        self.tree.setUpdatesEnabled(False)
        try:
            self.tree.expandAll()
            self._fit_tree_columns()
        finally:
            self.tree.setUpdatesEnabled(True)
            self._auto_expanding = False

    def collapse_all(self) -> None:
        self._auto_expanding = True
        self.tree.setUpdatesEnabled(False)
        try:
            self.tree.collapseAll()
            self._fit_tree_columns()
        finally:
            self.tree.setUpdatesEnabled(True)
            self._auto_expanding = False

    def _on_item_expanded(self, item: QTreeWidgetItem) -> None:
        if self._auto_expanding or item is None:
            return
        self._auto_expanding = True
        try:
            self._expand_chain(item)
            self._fit_tree_columns()
        finally:
            self._auto_expanding = False

    # ------------------------------------------------------------------ audition

    @staticmethod
    def media_of(node):
        """The node's own media, or the first media below it."""

        if node is None:
            return None
        for item in node.walk():
            if item.role == NODE_MEDIA and item.media is not None and item.media.playable:
                return item.media
        return None

    def play_item(self, item) -> None:
        node = item.data(0, _NODE_ROLE) if item is not None else None
        media = self.media_of(node)
        if media is None or self.view is None:
            self.audition.show_error(
                "Choose a row to play first." if node is None else "Nothing under this row has playable media.")
            return
        self.studio.audition_media(self, self.view.path, media, self.view.embedded_media)

    def _play_selected(self) -> None:
        if self.audition.wav_path and self.tree.currentItem() is None:
            self.audition.play()
            return
        self.play_item(self.tree.currentItem())


__all__ = ["HircEventsPage"]
