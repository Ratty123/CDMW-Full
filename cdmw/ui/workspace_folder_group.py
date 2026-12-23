"""Settings > Paths: the folder CDMW keeps its drafts, extracted files, caches and logs in."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QFileDialog, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from cdmw.services.workspace_location import (
    WorkspaceLocationError, cancel_workspace_change, describe_workspace_location, request_workspace_change,
)


class WorkspaceFolderGroup(QGroupBox):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setTitle("Workspace folder")
        self.settings = settings
        layout = QVBoxLayout(self)
        self.folder_edit = QLineEdit()
        self.folder_edit.setObjectName("WorkspaceFolderPath")
        self.folder_edit.setReadOnly(True)
        self.folder_edit.setToolTip("CDMW keeps drafts, projects, extracted files, caches and logs in this folder.")
        layout.addWidget(self.folder_edit)
        buttons = QHBoxLayout()
        self.choose_button = QPushButton("Choose folder...")
        self.choose_button.setToolTip("CDMW makes a folder named workspace inside the folder you choose.")
        self.default_button = QPushButton("Use the CDMW folder")
        self.default_button.setToolTip("Keep the workspace next to CDMW.exe, as a new CDMW does.")
        self.cancel_button = QPushButton("Cancel change")
        self.cancel_button.setToolTip("Stay in the current folder at the next start.")
        for button in (self.choose_button, self.default_button, self.cancel_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.bring_checkbox = QCheckBox("Bring my existing files along")
        self.bring_checkbox.setObjectName("WorkspaceFolderBringFiles")
        self.bring_checkbox.setChecked(True)
        self.bring_checkbox.setToolTip(
            "On the same drive CDMW moves your files. To another drive it copies them and leaves the earlier ones "
            "in place. Caches are not taken along; CDMW builds them again."
        )
        layout.addWidget(self.bring_checkbox)
        self.status_label = QLabel("")
        self.status_label.setObjectName("WorkspaceFolderStatus")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        hint = QLabel(
            "A change takes effect the next time CDMW starts. Settings stay next to CDMW.exe. A folder close to the "
            "start of a drive leaves the most room for long file names. If you installed the Blender add-on, install "
            "it again after a change."
        )
        hint.setObjectName("HintLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.choose_button.clicked.connect(self._browse)
        self.default_button.clicked.connect(lambda: self._try(None))
        self.cancel_button.clicked.connect(self.cancel)
        self.refresh()

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Choose where CDMW keeps its workspace folder", str(describe_workspace_location()["current"]),
        )
        if folder:
            self._try(folder)

    def _try(self, folder: str | None) -> None:
        try:
            self.choose(folder)
        except (OSError, WorkspaceLocationError) as error:
            self._show_status(str(error))

    def choose(self, folder: str | None, *, bring_files: bool | None = None) -> dict[str, object]:
        """Use ``folder`` (None: the CDMW folder) from the next start; raise why it cannot be used."""

        request_workspace_change(
            folder,
            bring_files=self.bring_checkbox.isChecked() if bring_files is None else bring_files,
            game_folder=str(self.settings.value("archive/package_root", "") or ""),
        )
        return self.refresh()

    def cancel(self) -> dict[str, object]:
        cancel_workspace_change()
        return self.refresh()

    def refresh(self) -> dict[str, object]:
        report = describe_workspace_location()
        self.folder_edit.setText(str(report["current"]))
        self.default_button.setEnabled(not report["is_default"])
        self.cancel_button.setVisible(bool(report["next_start"]))
        self._describe(report)
        return report

    def _describe(self, report: dict[str, object]) -> None:
        current, target, files = report["current"], report["next_start"], report["files"]
        if files == "existing":
            self._show_status(
                f"{target} already holds CDMW files. From the next start CDMW uses those. Your current files stay in "
                f"{current}."
            )
        elif files == "stay":
            self._show_status(f"From the next start CDMW works in {target}. Your current files stay in {current}.")
        elif files == "move":
            self._show_status(f"The next time CDMW starts, it moves your files to {target} and works there.")
        elif files == "copy":
            self._show_status(
                f"The next time CDMW starts, it copies your files to {target} and works there. This can take a "
                f"while. The files in {current} stay where they are."
            )
        elif report["problem"]:
            self._show_status(f"CDMW could not change the folder and kept this one. {report['problem']}")
        elif report["earlier"]:
            self._show_status(
                f"CDMW no longer uses {report['earlier']}. You can delete it once you have checked that everything "
                "you need is here."
            )
        else:
            self._show_status("")

    def _show_status(self, message: str) -> None:
        self.status_label.setText(message)
        self.status_label.setVisible(bool(message))
