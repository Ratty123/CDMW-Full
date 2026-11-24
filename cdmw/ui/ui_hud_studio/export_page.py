"""Export page: build the recipe on the current game files and write one DMM loose mod.

Building and writing run on the studio's worker. "Send to DMM" writes the same mod
folder into DMM's mods folder (found from Settings or the usual places) and enables
nothing; the user enables it in DMM.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class ExportPage(QWidget):
    def __init__(self, studio) -> None:
        super().__init__()
        self.setObjectName("uiHudExportPage")
        self.studio = studio
        self.last_result = None
        layout = QVBoxLayout(self)
        note = QLabel("Writes every edited stylesheet, layout, font and cursor under its exact game path as one "
                      "DMM loose mod. Its manifest keeps your edits, so Reopen mod and Rebase work on it later. "
                      "The game's files and your other mods are not changed.")
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.title = QLineEdit()
        self.title.setObjectName("uiHudModTitle")
        self.title.setPlaceholderText("My HUD")
        form.addRow("Mod name", self.title)
        self.author = QLineEdit()
        self.author.setObjectName("uiHudModAuthor")
        form.addRow("Author", self.author)
        self.version = QLineEdit("1.0")
        self.version.setObjectName("uiHudModVersion")
        form.addRow("Version", self.version)
        self.description = QLineEdit()
        self.description.setObjectName("uiHudModDescription")
        form.addRow("Description", self.description)
        folder_row = QHBoxLayout()
        self.folder = QLineEdit()
        self.folder.setObjectName("uiHudExportFolder")
        folder_row.addWidget(self.folder, 1)
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        folder_row.addWidget(browse)
        form.addRow("Folder", folder_row)
        self.zip_copy = QCheckBox("Also make a ZIP beside the folder")
        self.zip_copy.setObjectName("uiHudZipCopy")
        form.addRow("", self.zip_copy)
        layout.addLayout(form)
        row = QHBoxLayout()
        self.export_button = QPushButton("Export to folder")
        self.export_button.setObjectName("uiHudExport")
        self.export_button.clicked.connect(lambda: self.export())
        row.addWidget(self.export_button)
        self.send_button = QPushButton("Send to DMM")
        self.send_button.setObjectName("uiHudSendToDmm")
        self.send_button.clicked.connect(self.send_to_dmm)
        row.addWidget(self.send_button)
        from cdmw.ui.saved_work.add_to_project import AddToProjectAction

        self.project_action = AddToProjectAction(self, kind="ui_hud_edit", studio="ui_hud",
                                                 collect=self._project_edits)
        self.project_action.status.connect(lambda text, _error: self.output.setPlainText(text))
        row.addWidget(self.project_action.button)
        row.addStretch(1)
        layout.addLayout(row)
        self.output = QPlainTextEdit()
        self.output.setObjectName("uiHudExportOutput")
        self.output.setReadOnly(True)
        layout.addWidget(self.output, 1)

    def on_recipe_replaced(self) -> None:
        recipe = self.studio.recipe
        if recipe.title and not self.title.text().strip():
            self.title.setText(recipe.title)
        if self.studio.opened_mod is not None:
            self.title.setText(recipe.title or self.studio.opened_mod.name)
            self.folder.setText(str(self.studio.opened_mod.parent))

    def _project_edits(self):
        """The recipe for Add to Active Project: (component name, prepare on the worker)."""

        from cdmw.services.studio_project_components import hud_component

        recipe = self.studio.recipe
        if recipe.empty:
            raise ValueError("There are no edits to add yet.")
        title = self.title.text().strip() or recipe.title or "UI & HUD edits"
        return title, lambda _stop, _title: hud_component(recipe)

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Export folder", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def show_report(self, lines) -> None:
        self.output.setPlainText("\n".join(str(line) for line in lines))

    def send_to_dmm(self) -> None:
        from cdmw.services.ui_hud_dmm_merge import default_mods_folder

        folder = default_mods_folder(str(self.studio._dmm_folder() or ""))
        if folder is None:
            self.output.setPlainText("DMM was not found. Set its folder in Settings, or export to a folder and add "
                                     "that folder in DMM.")
            return
        self.export(parent=folder)

    def export(self, parent: Path | None = None) -> None:
        from cdmw.services.ui_hud_export import build_hud_files, export_hud_mod

        index = self.studio.index
        recipe = self.studio.recipe
        if index is None:
            self.output.setPlainText("Wait until the game's UI files are read.")
            return
        if recipe.empty:
            self.output.setPlainText("There are no edits to export yet.")
            return
        title = self.title.text().strip()
        destination = Path(parent) if parent is not None else Path(self.folder.text().strip() or ".")
        if not title:
            self.output.setPlainText("Name the mod first.")
            return
        if parent is None and not self.folder.text().strip():
            self.output.setPlainText("Choose the folder to export into.")
            return
        author, version, description = self.author.text(), self.version.text(), self.description.text()
        zip_copy = self.zip_copy.isChecked()
        self.output.setPlainText(f"Building {title}...")

        def task(stop):
            build = build_hud_files(recipe, index, stop_event=stop)
            return build, export_hud_mod(recipe, build, parent=destination, title=title, author=author,
                                         version=version, description=description, zip_copy=zip_copy,
                                         stop_event=stop)

        self.studio.run("export", task, self._exported, lambda text: self.output.setPlainText(f"Export failed: {text}"))

    def _exported(self, result) -> None:
        build, exported = result
        self.last_result = exported
        lines = [f"{'Updated' if exported.replaced else 'Wrote'} {exported.folder}", ""]
        lines += [f"  {path}" for path in exported.files]
        if exported.zip_path is not None:
            lines += ["", f"ZIP: {exported.zip_path}"]
        missing = build.missing
        if missing:
            lines += ["", "Selectors the current game files do not have (added as new rules or skipped):"]
            lines += [f"  {outcome.edit.describe()}: {outcome.note}" for outcome in missing]
        if exported.warnings:
            lines += [""] + list(exported.warnings)
        lines += ["", "Enable the mod in DMM. It is experimental and untested in game; disable it there to undo it."]
        self.output.setPlainText("\n".join(lines))
        self.studio.opened_mod = exported.folder
        self.studio.set_status(f"Exported {exported.title}.")
