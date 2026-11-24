"""Fonts & Cursors page (whole-file swaps with coverage checks) and the Sprite Atlas Inspector.

A replacement font is parsed and compared with the shipped font on the studio's
worker; the scripts it would drop are listed before it joins the recipe. The atlas
inspector parses the `ui/xml/texture/*.xml` definitions only; opening an atlas DDS in
the Texture Editor extracts that one file to the workspace first (read-only).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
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
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.ui_hud.recipe import FileReplacement

_ROLE = Qt.ItemDataRole.UserRole


class FontsCursorsPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__()
        self.setObjectName("uiHudFontsPage")
        self.studio = studio
        layout = QVBoxLayout(self)
        note = QLabel("Swap one of the game's interface fonts or animated cursors for your own file. A font is "
                      "checked against the shipped one: scripts it does not cover would show as missing characters "
                      "in those languages. Experimental and untested in game.")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.table = QTableWidget(0, 3)
        self.table.setObjectName("uiHudResourceTable")
        self.table.setHorizontalHeaderLabels(["Game file", "Kind", "Replacement"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.replace_button = QPushButton("Replace with a file...")
        self.replace_button.setObjectName("uiHudReplaceResource")
        self.replace_button.clicked.connect(self.choose_replacement)
        row.addWidget(self.replace_button)
        self.clear_button = QPushButton("Keep the shipped file")
        self.clear_button.setObjectName("uiHudClearResource")
        self.clear_button.clicked.connect(self.clear_replacement)
        row.addWidget(self.clear_button)
        row.addStretch(1)
        layout.addLayout(row)
        self.report = QPlainTextEdit()
        self.report.setObjectName("uiHudResourceReport")
        self.report.setReadOnly(True)
        self.report.setMaximumHeight(160)
        layout.addWidget(self.report)
        studio.recipe_changed.connect(self.refresh)

    def on_index_ready(self) -> None:
        self.refresh()

    def on_recipe_replaced(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        index = self.studio.index
        if index is None:
            return
        chosen = {item.target: item for item in self.studio.recipe.replacements}
        rows = [(path, "font") for path in index.font_paths] + [(path, "cursor") for path in index.cursor_paths]
        selected = self.selected_target()
        self.table.setRowCount(len(rows))
        for number, (path, kind) in enumerate(rows):
            first = QTableWidgetItem(path)
            first.setData(_ROLE, path)
            self.table.setItem(number, 0, first)
            self.table.setItem(number, 1, QTableWidgetItem(kind))
            item = chosen.get(path)
            self.table.setItem(number, 2, QTableWidgetItem(item.source if item else "(shipped)"))
            if path == selected:
                self.table.selectRow(number)

    def selected_target(self) -> str:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return ""
        item = self.table.item(rows[0].row(), 0)
        return str(item.data(_ROLE)) if item is not None else ""

    def choose_replacement(self) -> None:
        target = self.selected_target()
        if not target:
            self.report.setPlainText("Choose a game font or cursor first.")
            return
        pattern = "Fonts (*.ttf *.otf)" if target.endswith(".ttf") else "Animated cursors (*.ani)"
        path, _filter = QFileDialog.getOpenFileName(self, "Replacement file", "", pattern)
        if path:
            self.check_and_add(target, Path(path))

    def check_and_add(self, target: str, source: Path) -> None:
        from cdmw.services.ui_hud_resources import check_cursor_replacement, check_font_replacement

        index = self.studio.index
        if index is None:
            return
        self.report.setPlainText(f"Checking {source.name}...")

        def task(_stop):
            data = source.read_bytes()
            shipped = index.read(target)
            if target.endswith(".ani"):
                warnings, error = check_cursor_replacement(shipped, data)
                lines = []
            else:
                check = check_font_replacement(shipped, data)
                warnings, error = list(check.warnings), check.error
                lines = [f"{source.name}: {check.family or 'unnamed family'}, {check.glyphs:,} glyphs, "
                         f"{check.characters:,} mapped characters."] if check.ok else []
            return hashlib.sha256(data).hexdigest(), lines, warnings, error

        def done(result) -> None:
            digest, lines, warnings, error = result
            if error:
                self.report.setPlainText(f"{source.name} was not added: {error}")
                return
            item = FileReplacement(target, str(source), digest)
            self.studio.update_recipe(self.studio.recipe.with_replacement(item))
            text = lines + ([f"Added as the replacement for {target}."] if not warnings else
                            [f"Added as the replacement for {target}, with warnings:"] + [f"- {w}" for w in warnings])
            self.report.setPlainText("\n".join(text))

        self.studio.run("resource_check", task, done, lambda text: self.report.setPlainText(text))

    def clear_replacement(self) -> None:
        target = self.selected_target()
        if target:
            self.studio.update_recipe(self.studio.recipe.without_replacement(target))
            self.report.setPlainText(f"{target} keeps the shipped file.")


class AtlasPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__()
        self.setObjectName("uiHudAtlasPage")
        self.studio = studio
        self.load = None
        self._sprites = []
        layout = QVBoxLayout(self)
        self.summary = QLabel("The sprite atlases are read when this page is first shown.")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.atlas_list = QListWidget()
        self.atlas_list.setObjectName("uiHudAtlasList")
        self.atlas_list.currentItemChanged.connect(self._atlas_chosen)
        splitter.addWidget(self.atlas_list)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setObjectName("uiHudSpriteSearch")
        self.search.setPlaceholderText("Search every sprite by name (textureid)")
        self.search.textChanged.connect(self._fill_sprites)
        right_layout.addWidget(self.search)
        self.sprites = QTableWidget(0, 4)
        self.sprites.setObjectName("uiHudSpriteTable")
        self.sprites.setHorizontalHeaderLabels(["Sprite", "DDS file", "Rectangle", "Atlas"])
        self.sprites.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.sprites.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.sprites.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        right_layout.addWidget(self.sprites, 1)
        row = QHBoxLayout()
        self.open_button = QPushButton("Edit atlas DDS in Texture Editor")
        self.open_button.setObjectName("uiHudOpenAtlasDds")
        self.open_button.clicked.connect(self.open_in_texture_editor)
        row.addWidget(self.open_button)
        copy = QPushButton("Copy textureid(...)")
        copy.setObjectName("uiHudCopyTextureId")
        copy.clicked.connect(self.copy_textureid)
        row.addWidget(copy)
        row.addStretch(1)
        right_layout.addLayout(row)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 3)
        layout.addWidget(splitter, 1)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt name
        super().showEvent(event)
        self.ensure_loaded()

    def on_index_ready(self) -> None:
        if self.isVisible():
            self.ensure_loaded()

    def ensure_loaded(self) -> None:
        from cdmw.services.ui_hud_resources import load_atlases

        index = self.studio.index
        if index is None or self.load is not None or self.studio.runner.busy("atlases"):
            return
        self.summary.setText("Reading the sprite atlas definitions...")

        def task(stop):
            return load_atlases(index, stop_event=stop)

        self.studio.run("atlases", task, self._loaded, lambda text: self.summary.setText(text))

    def _loaded(self, load) -> None:
        self.load = load
        self.atlas_list.clear()
        for document in load.documents:
            item = QListWidgetItem(f"{document.path}  ({len(document.sprites)})")
            item.setData(_ROLE, document.path)
            self.atlas_list.addItem(item)
        problems = sum(len(document.problems) for document in load.documents)
        commented = sum(document.commented for document in load.documents)
        self.summary.setText(f"{len(load.documents)} atlas definitions, {load.sprite_count:,} sprites"
                             + (f" ({commented:,} more are commented out)" if commented else "")
                             + (f", {problems} entries that could not be read" if problems else "") + ".")
        self._fill_sprites()

    def select_atlas(self, path: str) -> None:
        for row in range(self.atlas_list.count()):
            if self.atlas_list.item(row).data(_ROLE) == path:
                self.atlas_list.setCurrentRow(row)
                return

    def _atlas_chosen(self, *_args) -> None:
        self._fill_sprites()

    def _fill_sprites(self, *_args) -> None:
        if self.load is None:
            return
        needle = self.search.text().strip().lower()
        if needle:
            sprites = [sprite for document in self.load.documents for sprite in document.sprites
                       if needle in sprite.name.lower()][:2000]
        else:
            current = self.atlas_list.currentItem()
            path = current.data(_ROLE) if current is not None else ""
            sprites = next((document.sprites for document in self.load.documents if document.path == path), [])
        self._sprites = list(sprites)
        self.sprites.setRowCount(len(self._sprites))
        for row, sprite in enumerate(self._sprites):
            for column, text in enumerate((sprite.name, sprite.dds_path, ",".join(map(str, sprite.rect)), sprite.atlas)):
                self.sprites.setItem(row, column, QTableWidgetItem(text))

    def selected_sprite(self):
        rows = self.sprites.selectionModel().selectedRows() if self.sprites.selectionModel() else []
        if not rows or rows[0].row() >= len(self._sprites):
            return None
        return self._sprites[rows[0].row()]

    def copy_textureid(self) -> None:
        sprite = self.selected_sprite()
        if sprite is not None:
            QGuiApplication.clipboard().setText(f"textureid({sprite.name})")
            self.studio.set_status(f"Copied textureid({sprite.name}).")

    def open_in_texture_editor(self) -> None:
        sprite = self.selected_sprite()
        index = self.studio.index
        if sprite is None or index is None:
            self.studio.set_status("Choose a sprite first.", error=True)
            return
        if not index.has(sprite.dds_path):
            self.studio.set_status(f"{sprite.dds_path} is not in the game archives.", error=True)
            return

        def task(_stop):
            from cdmw.app.app_folder import workspace_folder
            from cdmw.core.atomic_file import atomic_write_bytes

            target = workspace_folder() / "ui_hud_studio" / "atlas" / Path(sprite.dds_path).name
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(target, index.read(sprite.dds_path))
            return str(target)

        def done(path) -> None:
            self.studio.set_status(f"Opened a copy of {sprite.dds_path} in the Texture Editor. Export the edited "
                                   "texture from there; the game file is unchanged.")
            self.studio.open_in_texture_editor_requested.emit(str(path), None)

        self.studio.run("atlas_dds", task, done, lambda text: self.studio.set_status(text, error=True))
