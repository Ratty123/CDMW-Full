"""Read-only viewer for `sound/soundconfig.xml` and `sound/charactersoundconfig.xml`."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QLabel,
    QListWidget,
    QPlainTextEdit,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from cdmw.ui.list_columns import ListBesideView, list_pane_width
from cdmw.ui.page_header import panel


class SoundConfigPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__(studio)
        self.studio = studio
        self.setObjectName("audioStudioConfigPage")
        self.views = ()
        layout = QVBoxLayout(self)
        panel(self)
        hint = QLabel(
            "The game's sound config files, read only. Editing them is not offered: what they control has not "
            "been confirmed in game. Names that .pasound resolves are listed beside the text."
        )
        hint.setObjectName("HintLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.file_combo = QComboBox()
        self.file_combo.setObjectName("audioStudioConfigFile")
        layout.addWidget(self.file_combo)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.text = QPlainTextEdit()
        self.text.setObjectName("audioStudioConfigText")
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.names = QListWidget()
        self.names.setObjectName("audioStudioConfigNames")
        splitter.addWidget(self.text)
        splitter.addWidget(self.names)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([660, 330])
        self._names_width = 0
        self.names_pane = ListBesideView(splitter, 1, lambda: self._names_width, view=0, share=0.4)
        layout.addWidget(splitter, 1)
        self.status_label = QLabel("The config files load when this page is first shown.")
        self.status_label.setObjectName("HintLabel")
        layout.addWidget(self.status_label)
        self.file_combo.currentIndexChanged.connect(self._show_current)

    def show_loading(self) -> None:
        self.status_label.setText("Reading the sound config files...")

    def show_error(self, message: str) -> None:
        self.status_label.setText(message)

    def show_configs(self, views) -> None:
        self.views = tuple(views)
        self.file_combo.blockSignals(True)
        self.file_combo.clear()
        for view in self.views:
            self.file_combo.addItem(view.path)
        self.file_combo.blockSignals(False)
        self.status_label.setText(f"{len(self.views)} config file(s)." if self.views else
                                  "The archives hold neither sound config file.")
        self._show_current()

    def _show_current(self, *_args) -> None:
        index = self.file_combo.currentIndex()
        self.names.clear()
        if not 0 <= index < len(self.views):
            self.text.setPlainText("")
            return
        view = self.views[index]
        self.text.setPlainText(view.text)
        for word, described in view.named:
            self.names.addItem(f"{word}: {described}" if described != word else word)
        self._names_width = list_pane_width(self.names, self.names)
        self.names_pane.schedule()


__all__ = ["SoundConfigPage"]
