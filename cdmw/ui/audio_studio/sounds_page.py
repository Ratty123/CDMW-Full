"""Sounds: every named sound the game plays, with its versions to hear and replace."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.audio.audio_batch_plan import bank_sound_target
from cdmw.domain.audio.hirc_tree import NODE_MEDIA
from cdmw.ui.audio_studio.audition import AuditionPanel
from cdmw.ui.audio_studio.cell_button import CellButtonDelegate

_SOUND_ROLE = Qt.ItemDataRole.UserRole + 1
_MEDIA_ROLE = Qt.ItemDataRole.UserRole + 2


def versions_of(view, event_id: int) -> tuple:
    """Every playable media an event reaches in its bank, once each, in stored order."""

    node = next((item for item in view.tree.events if item.object_id == event_id), None)
    if node is None:
        return ()
    found = {item.media.source_id: item.media for item in node.walk()
             if item.role == NODE_MEDIA and item.media is not None and item.media.playable}
    return tuple(found.values())


class SoundsPage(QWidget):
    """Owns no workers: it asks the studio for a sound's bank and is handed the result."""

    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioSoundsPage")
        self.view = None
        self._paths: dict[tuple[str, int], str] = {}

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("audioStudioSoundSearch")
        self.search_edit.setPlaceholderText("Search sounds")
        self.sounds = QTableWidget(0, 3)
        self.sounds.setObjectName("audioStudioSoundTable")
        self.sounds.setHorizontalHeaderLabels(["Sound", "Length", "Bank"])
        self.sounds.verticalHeader().setVisible(False)
        self.sounds.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.sounds.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.sounds.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sounds.setProperty("_cdmwKeepFixedColumns", True)
        header = self.sounds.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, 80), (2, 190)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            self.sounds.setColumnWidth(column, width)
        self.count_label = QLabel("")
        self.count_label.setObjectName("HintLabel")
        left_layout.addWidget(self.search_edit)
        left_layout.addWidget(self.sounds, 1)
        left_layout.addWidget(self.count_label)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.title_label = QLabel("Choose a sound.")
        self.title_label.setObjectName("audioStudioSoundTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.versions = QTableWidget(0, 3)
        self.versions.setObjectName("audioStudioSoundVersions")
        self.versions.setHorizontalHeaderLabels(["Version", "Stored as", ""])
        self.versions.verticalHeader().setVisible(False)
        self.versions.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.versions.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.versions.setProperty("_cdmwKeepFixedColumns", True)
        self.replace_buttons = CellButtonDelegate("Replace...", self.versions)
        self.versions.setItemDelegateForColumn(2, self.replace_buttons)
        header = self.versions.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.versions.setColumnWidth(0, 90)
        self.versions.setColumnWidth(2, self.replace_buttons.width_hint(self.versions.fontMetrics()))
        actions = QHBoxLayout()
        self.replace_all_button = QPushButton("Replace All Versions...")
        self.replace_all_button.setObjectName("audioStudioReplaceAllVersions")
        self.replace_all_button.setToolTip("The game picks one version each time. Use one file for all of them.")
        self.show_bank_button = QPushButton("Show in Sound Banks")
        self.show_bank_button.setObjectName("audioStudioShowSoundBank")
        actions.addWidget(self.replace_all_button)
        actions.addWidget(self.show_bank_button)
        actions.addStretch(1)
        self.audition = AuditionPanel(self)
        right_layout.addWidget(self.title_label)
        right_layout.addWidget(self.versions, 1)
        right_layout.addLayout(actions)
        right_layout.addWidget(self.audition)
        for button in (self.replace_all_button, self.show_bank_button):
            button.hide()

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([660, 440])
        layout = QHBoxLayout(self)
        layout.addWidget(splitter)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self.apply_search)
        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start())
        self.sounds.itemSelectionChanged.connect(self._sound_chosen)
        self.versions.itemDoubleClicked.connect(lambda _item: self.play_selected())
        self.replace_buttons.pressed.connect(lambda row: self.replace_versions([row]))
        self.replace_all_button.clicked.connect(
            lambda: self.replace_versions(range(self.versions.rowCount()), one_file=True))
        self.show_bank_button.clicked.connect(self._show_bank)
        self.audition.play_requested.connect(self.play_selected)

    # ------------------------------------------------------------------ the list of sounds

    def set_sounds(self, names, choices) -> None:
        """Every named event whose bank the archives hold."""

        self._paths = {(choice.root, choice.bank.short_id): choice.path for choice in choices}
        banks = {(choice.root, choice.bank.key): choice.bank for choice in choices}
        rows = []
        if names is not None:
            for root, event in names.events():
                bank = banks.get((root, event.bank_key))
                if bank is not None:
                    rows.append((event.name, root, event, bank))
        rows.sort(key=lambda item: (item[0].casefold(), item[1]))
        self.sounds.setUpdatesEnabled(False)
        self.sounds.setRowCount(len(rows))
        for row, (name, root, event, bank) in enumerate(rows):
            length = "loops" if event.endless else f"{event.duration_ms / 1000:.2f} s" if event.duration_ms else ""
            for column, text in enumerate((name, length, bank.name)):
                item = QTableWidgetItem(text)
                if column == 0:
                    item.setData(_SOUND_ROLE, (event.short_id, self._paths[(root, bank.short_id)]))
                    item.setToolTip(f"{name}\nWwise event {event.short_id}")
                self.sounds.setItem(row, column, item)
        self.sounds.setUpdatesEnabled(True)
        self.apply_search()

    def apply_search(self) -> None:
        words = self.search_edit.text().casefold().split()
        shown = 0
        for row in range(self.sounds.rowCount()):
            haystack = f"{self.sounds.item(row, 0).text()} {self.sounds.item(row, 2).text()}".casefold()
            visible = all(word in haystack for word in words)
            self.sounds.setRowHidden(row, not visible)
            shown += visible
        total = self.sounds.rowCount()
        self.count_label.setText(f"{shown:,} of {total:,} sounds" if shown != total else f"{total:,} sounds")

    def current_sound(self) -> tuple[int, str] | None:
        """(event id, bank path) of the chosen sound."""

        rows = self.sounds.selectionModel().selectedRows() if self.sounds.selectionModel() else []
        item = self.sounds.item(rows[0].row(), 0) if rows else None
        return item.data(_SOUND_ROLE) if item is not None else None

    def _sound_name(self) -> str:
        rows = self.sounds.selectionModel().selectedRows()
        return self.sounds.item(rows[0].row(), 0).text() if rows else ""

    # ------------------------------------------------------------------ one sound

    def _sound_chosen(self) -> None:
        current = self.current_sound()
        self.versions.setRowCount(0)
        self.replace_all_button.hide()
        self.show_bank_button.setVisible(current is not None)
        if current is None:
            self.title_label.setText("Choose a sound.")
            return
        self.title_label.setText(self._sound_name())
        if self.view is not None and self.view.path == current[1]:
            self._show_versions()
        else:
            self.studio.load_sound(current[1])

    def show_bank(self, view) -> None:
        self.view = view
        self._show_versions()

    def show_error(self, message: str) -> None:
        self.title_label.setText(message)

    def _show_versions(self) -> None:
        current = self.current_sound()
        if current is None or self.view is None or self.view.path != current[1]:
            return
        found = versions_of(self.view, current[0])
        self.versions.setRowCount(len(found))
        for row, media in enumerate(found):
            where = "in its bank" if media.embedded and media.stream == "in memory" else "in its own file"
            for column, text in enumerate((f"{row + 1} of {len(found)}", f"{media.codec}, {where}", "")):
                item = QTableWidgetItem(text)
                item.setToolTip(f"Media {media.source_id}" if column < 2 else "Replace this version with your own file")
                if column == 0:
                    item.setData(_MEDIA_ROLE, media)
                self.versions.setItem(row, column, item)
        name = self._sound_name()
        self.title_label.setText(name if found else f"{name}\nIts bank holds no audio for it; another bank plays it.")
        self.replace_all_button.setVisible(len(found) > 1)
        if found:
            self.versions.selectRow(0)

    def _media(self, row: int):
        item = self.versions.item(row, 0)
        return item.data(_MEDIA_ROLE) if item is not None else None

    # ------------------------------------------------------------------ actions

    def play_selected(self) -> None:
        rows = self.versions.selectionModel().selectedRows()
        media = self._media(rows[0].row()) if rows else None
        if media is not None:
            self.studio.audition_media(self, self.view.path, media, self.view.embedded_media)

    def replace_versions(self, rows, *, one_file: bool = False) -> None:
        """Replace... on the versions at `rows`; `one_file` uses a single file for all of them."""

        from cdmw.services.audio_studio_service import (
            AudioStudioError,
            audition_request_for_media,
            lookup_from_browser_mapping,
        )

        lookup = lookup_from_browser_mapping(self.studio._mapping())
        name, total = self._sound_name(), self.versions.rowCount()
        targets = {}
        for row in rows:
            media = self._media(row)
            if media is None:
                continue
            try:
                request = audition_request_for_media(self.view.path, media, self.view.embedded_media, lookup)
            except AudioStudioError as error:
                self.audition.show_error(str(error))
                return
            target = request.wem_path or bank_sound_target(request.bank_path, media.source_id)
            targets[target] = name if total == 1 else f"{name} ({row + 1} of {total})"
        self.studio.replacements.replace(targets, one_file=one_file, title=name)

    def _show_bank(self) -> None:
        current = self.current_sound()
        if current is not None:
            self.studio.open_path(current[1])


__all__ = ["SoundsPage", "versions_of"]
