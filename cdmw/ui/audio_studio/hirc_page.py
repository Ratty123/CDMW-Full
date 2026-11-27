"""HIRC & Events: pick a bank by name, browse Event -> Action -> Container -> Sound -> Media, audition."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.audio.hirc_tree import NODE_MEDIA, filter_tree
from cdmw.ui.audio_studio.audition import AuditionPanel

_NODE_ROLE = Qt.ItemDataRole.UserRole + 1
_PATH_ROLE = Qt.ItemDataRole.UserRole + 2
_MAXIMUM_SHOWN_TOP_LEVEL = 2_000


class HircEventsPage(QWidget):
    """Owns no workers: it asks the studio to run `bank` and `audition` work and is handed results."""

    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioHircPage")
        self.view = None
        self.choices = ()
        self._pending_path = ""

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.bank_filter = QLineEdit()
        self.bank_filter.setObjectName("audioStudioBankFilter")
        self.bank_filter.setPlaceholderText("Filter banks by name or id")
        self.bank_list = QListWidget()
        self.bank_list.setObjectName("audioStudioBankList")
        self.bank_count_label = QLabel("Banks load when the archives are scanned.")
        self.bank_count_label.setObjectName("HintLabel")
        self.bank_count_label.setWordWrap(True)
        left_layout.addWidget(self.bank_filter)
        left_layout.addWidget(self.bank_list, 1)
        left_layout.addWidget(self.bank_count_label)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.header_label = QLabel("Choose a bank.")
        self.header_label.setObjectName("audioStudioBankHeader")
        self.header_label.setWordWrap(True)
        self.header_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.tree_filter = QLineEdit()
        self.tree_filter.setObjectName("audioStudioTreeFilter")
        self.tree_filter.setPlaceholderText("Filter events by name, id or type")
        self.tree = QTreeWidget()
        self.tree.setObjectName("audioStudioHircTree")
        self.tree.setHeaderLabels(["Wwise object", "Object type", "Details"])
        self.tree.setUniformRowHeights(True)
        self.audition = AuditionPanel(self)
        right_layout.addWidget(self.header_label)
        right_layout.addWidget(self.tree_filter)
        right_layout.addWidget(self.tree, 1)
        right_layout.addWidget(self.audition)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 3)
        layout = QHBoxLayout(self)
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
        self.bank_count_label.setText(f"{len(self.choices):,} named banks.")
        self._apply_bank_filter()
        if self._pending_path:
            path, self._pending_path = self._pending_path, ""
            self.open_bank(path)
        elif self.view is None and self.choices:
            self.header_label.setText(
                f"{len(self.choices):,} named banks ready — select a bank on the left to inspect its HIRC events."
            )

    def _apply_bank_filter(self) -> None:
        needle = self.bank_filter.text().strip().casefold()
        for row in range(self.bank_list.count()):
            item = self.bank_list.item(row)
            haystack = f"{item.text()} {item.data(_PATH_ROLE)}".casefold()
            item.setHidden(bool(needle) and needle not in haystack)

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
        counts = (f"{view.decoded_count:,} of {view.object_count:,} HIRC objects decoded; "
                  f"{len(view.tree.events):,} events; {len(view.embedded_media):,} embedded sounds.")
        lines = [title, counts]
        lines.extend(view.notes)
        self.header_label.setText("\n".join(lines))
        self._fill_tree()

    def _fill_tree(self) -> None:
        self.tree.clear()
        view = self.view
        if view is None:
            return
        events = filter_tree(view.tree.events, self.tree_filter.text())
        unreached = filter_tree(view.tree.unreached, self.tree_filter.text())
        self.tree.setUpdatesEnabled(False)
        try:
            for node in events[:_MAXIMUM_SHOWN_TOP_LEVEL]:
                self.tree.addTopLevelItem(self._item(node))
            if unreached:
                group = QTreeWidgetItem([f"Sounds no event in this bank plays ({len(unreached):,})", "", ""])
                for node in unreached[:_MAXIMUM_SHOWN_TOP_LEVEL]:
                    group.addChild(self._item(node))
                self.tree.addTopLevelItem(group)
        finally:
            self.tree.setUpdatesEnabled(True)
        if len(events) > _MAXIMUM_SHOWN_TOP_LEVEL:
            self.header_label.setText(self.header_label.text()
                                      + f"\nShowing the first {_MAXIMUM_SHOWN_TOP_LEVEL:,} events; filter to narrow.")

    def _item(self, node) -> QTreeWidgetItem:
        item = QTreeWidgetItem([node.label, node.kind, node.detail])
        item.setData(0, _NODE_ROLE, node)
        for child in node.children:
            item.addChild(self._item(child))
        return item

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
            self.audition.show_error("Nothing under this row has playable media.")
            return
        self.studio.audition_media(self, self.view.path, media, self.view.embedded_media)

    def _play_selected(self) -> None:
        if self.audition.wav_path and self.tree.currentItem() is None:
            self.audition.play()
            return
        self.play_item(self.tree.currentItem())


__all__ = ["HircEventsPage"]
