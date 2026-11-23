"""DMM HUD Mod Merger page: pick installed DMM mods, merge their stylesheets, resolve conflicts.

Scanning and merging run on the studio's worker and only read DMM's folder. The
merged result becomes the studio's recipe, which the Export page writes as one new mod.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

_ROLE = Qt.ItemDataRole.UserRole


class MergerPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__()
        self.setObjectName("uiHudMergerPage")
        self.studio = studio
        self.mods = []
        self.outcome = None
        self._contents = {}
        layout = QVBoxLayout(self)
        note = QLabel("Reads the HUD mods installed in DMM (nothing in DMM's folder is changed), merges their "
                      "stylesheet edits over the game's own files, and lets you choose where two mods set the same "
                      "property differently. Export the merged edits as one new mod, then enable it in DMM instead "
                      "of the originals.")
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        self.folder = QLineEdit()
        self.folder.setObjectName("uiHudDmmModsFolder")
        self.folder.setPlaceholderText("DMM mods folder")
        row.addWidget(self.folder, 1)
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        row.addWidget(browse)
        self.scan_button = QPushButton("Find HUD mods")
        self.scan_button.setObjectName("uiHudScanDmm")
        self.scan_button.clicked.connect(self.scan)
        row.addWidget(self.scan_button)
        layout.addLayout(row)
        self.mod_list = QListWidget()
        self.mod_list.setObjectName("uiHudDmmMods")
        layout.addWidget(self.mod_list, 1)
        merge_row = QHBoxLayout()
        self.merge_button = QPushButton("Merge the ticked mods")
        self.merge_button.setObjectName("uiHudMergeMods")
        self.merge_button.clicked.connect(self.merge)
        merge_row.addWidget(self.merge_button)
        self.use_button = QPushButton("Use the merged edits")
        self.use_button.setObjectName("uiHudUseMerged")
        self.use_button.setEnabled(False)
        self.use_button.clicked.connect(self.use_merged)
        merge_row.addWidget(self.use_button)
        merge_row.addStretch(1)
        layout.addLayout(merge_row)
        self.conflicts = QTableWidget(0, 5)
        self.conflicts.setObjectName("uiHudMergeConflicts")
        self.conflicts.setHorizontalHeaderLabels(["Game file", "Selector", "Property", "Shipped", "Keep"])
        self.conflicts.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.conflicts, 1)
        self.notes = QPlainTextEdit()
        self.notes.setObjectName("uiHudMergeNotes")
        self.notes.setReadOnly(True)
        self.notes.setMaximumHeight(120)
        layout.addWidget(self.notes)

    def on_index_ready(self) -> None:
        if self.folder.text().strip():
            return
        try:
            from cdmw.services.ui_hud_dmm_merge import default_mods_folder

            found = default_mods_folder(str(self.studio._dmm_folder() or ""))
        except Exception:  # noqa: BLE001 - finding DMM is a convenience, never a failure
            found = None
        if found is not None:
            self.folder.setText(str(found))

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "DMM mods folder", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def scan(self) -> None:
        from cdmw.services.ui_hud_dmm_merge import scan_dmm_hud_mods

        folder = Path(self.folder.text().strip())
        if not str(folder) or not folder.is_dir():
            self.notes.setPlainText("Choose DMM's mods folder first.")
            return
        self.notes.setPlainText(f"Reading {folder} (read-only)...")

        def task(stop):
            return scan_dmm_hud_mods(folder, stop_event=stop)

        self.studio.run("dmm_scan", task, self._scanned, lambda text: self.notes.setPlainText(text))

    def _scanned(self, mods) -> None:
        self.mods = list(mods)
        self.mod_list.clear()
        for mod in self.mods:
            item = QListWidgetItem(f"{mod.name}  ({len(mod.css)} stylesheet(s))")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setData(_ROLE, mod.name)
            item.setToolTip("\n".join(mod.css_paths))
            self.mod_list.addItem(item)
        self.notes.setPlainText(f"Found {len(self.mods)} mod(s) with HUD stylesheets." if self.mods
                                else "No installed mod ships a UI stylesheet.")

    def ticked(self):
        names = {self.mod_list.item(row).data(_ROLE) for row in range(self.mod_list.count())
                 if self.mod_list.item(row).checkState() == Qt.CheckState.Checked}
        return [mod for mod in self.mods if mod.name in names]

    def resolutions(self) -> dict:
        chosen = {}
        for row in range(self.conflicts.rowCount()):
            combo = self.conflicts.cellWidget(row, 4)
            key = self.conflicts.item(row, 0).data(_ROLE) if self.conflicts.item(row, 0) else None
            if isinstance(combo, QComboBox) and key is not None and combo.currentData():
                chosen[key] = combo.currentData()
        return chosen

    def merge(self) -> None:
        from cdmw.services.ui_hud_dmm_merge import merge_hud_mods, read_mod_css

        mods = self.ticked()
        index = self.studio.index
        if index is None:
            self.notes.setPlainText("Wait until the game's UI files are read.")
            return
        if len(mods) < 2:
            self.notes.setPlainText("Tick at least two mods to merge.")
            return
        resolutions = self.resolutions()
        cached = dict(self._contents)

        def task(stop):
            contents = {}
            for mod in mods:
                contents[mod.name] = cached.get(mod.name) or read_mod_css(mod)
            return contents, merge_hud_mods(index, mods, resolutions=resolutions, contents=contents)

        self.studio.run("dmm_merge", task, self._merged, lambda text: self.notes.setPlainText(f"Merge failed: {text}"))

    def _merged(self, result) -> None:
        contents, outcome = result
        self._contents.update(contents)
        self.outcome = outcome
        previous = self.resolutions()
        conflicts = outcome.conflicts
        self.conflicts.setRowCount(len(conflicts))
        for row, conflict in enumerate(conflicts):
            first = QTableWidgetItem(conflict.file)
            first.setData(_ROLE, conflict.key)
            self.conflicts.setItem(row, 0, first)
            self.conflicts.setItem(row, 1, QTableWidgetItem(conflict.selector))
            self.conflicts.setItem(row, 2, QTableWidgetItem(conflict.property))
            self.conflicts.setItem(row, 3, QTableWidgetItem("" if conflict.vanilla is None else str(conflict.vanilla)))
            combo = QComboBox()
            combo.addItem("Choose...", "")
            for source, value in conflict.choices:
                combo.addItem(f"{source}: {'(removed)' if value is None else value}", source)
            combo.addItem(f"Shipped: {conflict.vanilla or '(not set)'}", "vanilla")
            combo.setCurrentIndex(max(0, combo.findData(previous.get(conflict.key, ""))))
            self.conflicts.setCellWidget(row, 4, combo)
        lines = list(outcome.skipped)
        if conflicts:
            lines.insert(0, f"{len(conflicts)} conflict(s): choose a value for each, then merge again.")
            self.use_button.setEnabled(False)
        else:
            count = len(outcome.result.plan.edits)
            lines.insert(0, f"Merged cleanly: {count} edit(s) across {len(outcome.result.files)} stylesheet(s).")
            self.use_button.setEnabled(outcome.recipe is not None)
        self.notes.setPlainText("\n".join(lines))

    def use_merged(self) -> None:
        if self.outcome is None or self.outcome.recipe is None:
            return
        self.studio.opened_mod = None
        self.studio.set_recipe(self.outcome.recipe, note="The merged edits are now the studio's recipe. Export them "
                                                         "as one mod on the Export page.")
