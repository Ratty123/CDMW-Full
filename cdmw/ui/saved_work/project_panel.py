"""The `.cdmwproj` project workspace inside Drafts & Mods (plan `#6` M1).

Pick or create a project folder, see its components (enable toggles, stage order,
presets), add recipes, mod folders and Drafts & Mods rows (linked in place or adopted
into the project), build the unified DMM mod (optionally straight into DMM), export or
import a portable `.cdmwproj.zip`, and hand the project to Mod Management > Conflicts for a
Pre-Send Dry-Run. All file and game work runs on `ProjectJobRunner`; the page keeps the
last project it showed until a new one has been read.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Callable, Optional, Sequence

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.workers.project_jobs import ProjectJobRunner

_ALL = ""


class ProjectWorkspacePanel(QFrame):
    """A project workspace: its component table and the unified build."""

    status_message_requested = Signal(str, bool)
    #: A project folder to dry-run in Mod Management's Conflict Inspector.
    dry_run_requested = Signal(object)
    #: The project shown changed (its folder, or None).
    project_changed = Signal(object)

    COLUMNS = ("Included", "Name", "Kind", "Build step", "In the project as")

    def __init__(
        self,
        *,
        draft_root: Callable[[], Path],
        game_root: Callable[[], str] = lambda: "",
        dmm_folder: Optional[Callable[[], str]] = None,
        selected_rows: Callable[[], Sequence[object]] = lambda: (),
        selected_saved_project: Callable[[], str] = lambda: "",
        saved_projects: Callable[[], Sequence[object]] = lambda: (),
        pick_rows: Optional[Callable[[str], Sequence[object]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SavedWorkProjectWorkspace")
        self.setProperty("surfaceCard", True)
        self._draft_root = draft_root
        self._game_root = game_root
        self._dmm_folder = dmm_folder or self._found_dmm
        self._selected_rows = selected_rows
        self._selected_saved_project = selected_saved_project
        self._saved_projects = saved_projects
        #: Asks which saved work to add; without it the selected rows are used.
        self._pick_rows = pick_rows
        self.project_dir: Optional[Path] = None
        self.project = None
        #: `project_stamp` of the copy in `self.project` (None before one is read).
        self._stamp = None
        self._last_plan = None
        self._reload_pending = False
        self._populating = False
        self.jobs = ProjectJobRunner(self, name="cdmwproj")
        self.jobs.finished.connect(self._job_finished)
        self.jobs.failed.connect(self._job_failed)
        self.jobs.cancelled.connect(lambda _generation, _name: self._set_status(self.tr("Cancelled."), False))
        self.jobs.log.connect(lambda message: self.log.appendPlainText(message))
        self.jobs.busy_changed.connect(lambda _busy: self._sync_buttons())
        self.jobs.busy_changed.connect(lambda busy: None if busy else QTimer.singleShot(0, self._after_job))
        from cdmw.ui.saved_work.add_to_project import project_events

        project_events().component_added.connect(self._external_change)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        header = QHBoxLayout()
        title = QLabel(self.tr("Project"))
        title.setObjectName("SavedWorkProjectWorkspaceTitle")
        title.setToolTip(self.tr("A project (.cdmwproj) gathers edits from several tools and builds them as one mod."))
        header.addWidget(title)
        self.workspace_combo = QComboBox(self)
        self.workspace_combo.setObjectName("SavedWorkProjectWorkspaceCombo")
        self.workspace_combo.setMinimumContentsLength(18)
        self.workspace_combo.activated.connect(self._workspace_chosen)
        header.addWidget(self.workspace_combo, 1)
        self.new_button = QPushButton(self.tr("New..."), self)
        self.new_button.setObjectName("SavedWorkProjectNew")
        self.open_button = QPushButton(self.tr("Open..."), self)
        self.open_button.setObjectName("SavedWorkProjectOpen")
        self.import_button = QPushButton(self.tr("Import..."), self)
        self.import_button.setToolTip(self.tr("Read a project someone exported (.cdmwproj.zip)."))
        self.import_button.setObjectName("SavedWorkProjectImport")
        self.upgrade_button = QPushButton(self.tr("New from Folder..."), self)
        self.upgrade_button.setObjectName("SavedWorkProjectUpgrade")
        self.upgrade_button.setToolTip(self.tr(
            "Make a project of everything in one of your Saved work folders, linked where it is or copied into "
            "the project."))
        for button in (self.new_button, self.open_button, self.import_button, self.upgrade_button):
            header.addWidget(button)
        layout.addLayout(header)
        self.empty_hint = QLabel(self.tr("Choose New... or Open... to gather edits from several tools into one mod."))
        self.empty_hint.setObjectName("HintLabel")
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setWordWrap(True)
        layout.addWidget(self.empty_hint, 1)
        # Everything that needs an open project.
        self.project_body = QWidget(self)
        self.project_body.setObjectName("SavedWorkProjectBody")
        outer = layout
        outer.addWidget(self.project_body, 1)
        layout = QVBoxLayout(self.project_body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.table = QTableWidget(0, len(self.COLUMNS), self)
        self.table.setObjectName("SavedWorkProjectComponents")
        self.table.setHorizontalHeaderLabels([self.tr(name) for name in self.COLUMNS])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._item_changed)
        self.table.itemSelectionChanged.connect(self._sync_buttons)
        layout.addWidget(self.table, 1)

        components = QHBoxLayout()
        self.add_recipe_button = QPushButton(self.tr("Add Table Recipe..."), self)
        self.add_recipe_button.setObjectName("SavedWorkProjectAddRecipe")
        self.add_folder_button = QPushButton(self.tr("Copy Mod Folder into Project..."), self)
        self.add_folder_button.setObjectName("SavedWorkProjectAddFolder")
        self.link_rows_button = QPushButton(self.tr("Link to Project..."), self)
        self.link_rows_button.setObjectName("SavedWorkProjectLinkRows")
        self.link_rows_button.setToolTip(self.tr("Add saved drafts, built mods and item packages where they are. "
                                                 "Later changes to them come along."))
        self.adopt_rows_button = QPushButton(self.tr("Copy into Project..."), self)
        self.adopt_rows_button.setObjectName("SavedWorkProjectAdoptRows")
        self.adopt_rows_button.setToolTip(self.tr("Add copies of saved drafts, built mods and item packages to the project folder."))
        self.remove_button = QPushButton(self.tr("Remove"), self)
        self.remove_button.setObjectName("SavedWorkProjectRemove")
        self.up_button = QPushButton(self.tr("Earlier"), self)
        self.up_button.setObjectName("SavedWorkProjectEarlier")
        self.down_button = QPushButton(self.tr("Later"), self)
        self.down_button.setObjectName("SavedWorkProjectLater")
        for button in (self.link_rows_button, self.adopt_rows_button, self.add_folder_button, self.add_recipe_button,
                       self.remove_button, self.up_button, self.down_button):
            components.addWidget(button)
        components.addStretch(1)
        layout.addLayout(components)

        # Shown once Check Build has found files that two components change.
        self.priority_section = QWidget(self)
        self.priority_section.setObjectName("SavedWorkProjectPrioritySection")
        priority_layout = QVBoxLayout(self.priority_section)
        priority_layout.setContentsMargins(0, 0, 0, 0)
        priority_layout.setSpacing(6)
        priority_header = QHBoxLayout()
        priority_header.addWidget(QLabel(self.tr("When two mods change the same file")))
        priority_header.addStretch(1)
        self.choose_winner_button = QPushButton(self.tr("Choose Which One Wins..."), self)
        self.choose_winner_button.setObjectName("SavedWorkProjectChooseWinner")
        self.choose_winner_button.setToolTip(self.tr(
            "Choose whose version of the selected file goes into the mod."))
        self.clear_winner_button = QPushButton(self.tr("Clear Choice"), self)
        self.clear_winner_button.setObjectName("SavedWorkProjectClearWinner")
        self.clear_winner_button.setToolTip(self.tr("Forget the choice made for the selected file."))
        priority_header.addWidget(self.choose_winner_button)
        priority_header.addWidget(self.clear_winner_button)
        priority_layout.addLayout(priority_header)

        self.priority_table = QTableWidget(0, 3, self)
        self.priority_table.setObjectName("SavedWorkProjectPriorityWinners")
        self.priority_table.setHorizontalHeaderLabels([self.tr("Game file"), self.tr("Status"), self.tr("Wins")])
        self.priority_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.priority_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.priority_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.priority_table.verticalHeader().setVisible(False)
        self.priority_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.priority_table.setMaximumHeight(110)
        self.priority_table.itemSelectionChanged.connect(self._sync_buttons)
        priority_layout.addWidget(self.priority_table)
        self.priority_section.setVisible(False)
        layout.addWidget(self.priority_section)

        build = QHBoxLayout()
        build.addWidget(QLabel(self.tr("Preset")))
        self.preset_combo = QComboBox(self)
        self.preset_combo.setObjectName("SavedWorkProjectPreset")
        self.preset_combo.activated.connect(self._preset_chosen)
        build.addWidget(self.preset_combo)
        self.save_preset_button = QPushButton(self.tr("Save Preset..."), self)
        self.save_preset_button.setObjectName("SavedWorkProjectSavePreset")
        self.save_preset_button.setToolTip(self.tr("Save the ticked components as a named build preset."))
        build.addWidget(self.save_preset_button)
        build.addStretch(1)
        self.send_to_dmm = QCheckBox(self.tr("Send to DMM"), self)
        self.send_to_dmm.setObjectName("SavedWorkProjectSendToDmm")
        self.send_to_dmm.setToolTip(self.tr("Write the mod into DMM's mods folder (a folder CDMW did not "
                                            "write is never replaced). Enable and mount it in DMM afterwards."))
        build.addWidget(self.send_to_dmm)
        self.check_button = QPushButton(self.tr("Check Build"), self)
        self.check_button.setObjectName("SavedWorkProjectCheck")
        self.build_button = QPushButton(self.tr("Build Mod..."), self)
        self.build_button.setObjectName("SavedWorkProjectBuild")
        self.build_button.setProperty("primaryAction", True)
        self.dry_run_button = QPushButton(self.tr("Check Against My Mods..."), self)
        self.dry_run_button.setObjectName("SavedWorkProjectDryRun")
        self.dry_run_button.setToolTip(self.tr("Show in Mod Management > Conflicts what this mod would change "
                                               "beside your DMM mods. Nothing is written."))
        self.export_button = QPushButton(self.tr("Export..."), self)
        self.export_button.setObjectName("SavedWorkProjectExport")
        self.export_button.setToolTip(self.tr("Write a .cdmwproj.zip to share, without game files or your PC's paths."))
        self.cancel_button = QPushButton(self.tr("Cancel"), self)
        self.cancel_button.setObjectName("SavedWorkProjectCancel")
        for button in (self.cancel_button, self.export_button, self.dry_run_button, self.check_button,
                       self.build_button):
            build.addWidget(button)
        layout.addLayout(build)
        layout = outer
        self.status = QLabel("", self)
        self.status.setObjectName("SavedWorkProjectStatus")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.log = QPlainTextEdit(self)
        self.log.setObjectName("SavedWorkProjectLog")
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setMaximumHeight(120)
        from cdmw.ui.panel_widgets import CollapsibleSection

        self.log_section = CollapsibleSection(self.tr("Details"), expanded=False)
        self.log_section.body_layout.addWidget(self.log)
        layout.addWidget(self.log_section)

        self.new_button.clicked.connect(self._new_project)
        self.open_button.clicked.connect(self._open_project_dialog)
        self.import_button.clicked.connect(self._import_archive)
        self.upgrade_button.clicked.connect(self._upgrade_tag)
        self.add_recipe_button.clicked.connect(self._add_recipe)
        self.add_folder_button.clicked.connect(self._add_folder)
        self.link_rows_button.clicked.connect(lambda: self._add_rows(adopt=False))
        self.adopt_rows_button.clicked.connect(lambda: self._add_rows(adopt=True))
        self.remove_button.clicked.connect(self._remove_selected)
        self.up_button.clicked.connect(lambda: self._move_selected(-1))
        self.down_button.clicked.connect(lambda: self._move_selected(1))
        self.choose_winner_button.clicked.connect(self._choose_priority_winner)
        self.clear_winner_button.clicked.connect(self._clear_priority_winner)
        self.save_preset_button.clicked.connect(self._save_preset)
        self.check_button.clicked.connect(lambda: self._build(write=False))
        self.build_button.clicked.connect(lambda: self._build(write=True))
        self.dry_run_button.clicked.connect(self._dry_run)
        self.export_button.clicked.connect(self._export)
        self.cancel_button.clicked.connect(self.jobs.cancel)
        self._sync_buttons()

    # ------------------------------------------------------------ helpers

    @staticmethod
    def _found_dmm() -> str:
        from cdmw.ui.new_item.dmm_send_ui import preferred_dmm_destination

        destination = preferred_dmm_destination()
        return str(destination[0]) if destination is not None else ""

    def _set_status(self, message: str, error: bool = False) -> None:
        self.status.setText(message)
        self.status_message_requested.emit(message, error)

    def _sync_buttons(self) -> None:
        busy = self.jobs.busy
        has = self.project is not None
        self.project_body.setVisible(has)
        self.empty_hint.setVisible(not has)
        selected = bool(self._selected_component_ids())
        for button in (self.new_button, self.open_button, self.import_button, self.upgrade_button):
            button.setEnabled(not busy)
        for button in (self.add_recipe_button, self.add_folder_button, self.link_rows_button,
                       self.adopt_rows_button, self.save_preset_button, self.check_button, self.build_button,
                       self.dry_run_button, self.export_button):
            button.setEnabled(has and not busy)
        for button in (self.remove_button, self.up_button, self.down_button):
            button.setEnabled(has and selected and not busy)
        self.cancel_button.setEnabled(busy)
        self.cancel_button.setVisible(busy)
        self.preset_combo.setEnabled(has and not busy)
        self.table.setEnabled(has and not busy)
        self.priority_table.setEnabled(has and not busy)
        key, members, has_winner = self._selected_priority_row()
        candidates = self._winner_candidate_ids(members)
        self.choose_winner_button.setEnabled(has and bool(key) and len(candidates) > 0 and not busy)
        self.clear_winner_button.setEnabled(has and bool(key and has_winner) and not busy)

    def _selected_component_ids(self) -> list[str]:
        ids = []
        for index in self.table.selectionModel().selectedRows() if self.table.selectionModel() else ():
            item = self.table.item(index.row(), 1)
            if item is not None:
                ids.append(str(item.data(Qt.ItemDataRole.UserRole)))
        return ids

    #: Jobs that save the copy of the project this panel holds.
    _SAVES = frozenset({"save", "add"})

    def _run(self, name: str, job, *, commits: bool = False, guard: Optional[bool] = None) -> None:
        if (name in self._SAVES if guard is None else guard) and self.project_dir is not None:
            job = self._guarded(job, self.project_dir, self._stamp)
        self.log.clear()
        self._set_status(self.tr("Working..."), False)
        self.jobs.start(name, job, commits=commits)

    @staticmethod
    def _guarded(job, folder: Path, stamp):
        """`job`, unless the project changed on disk since this panel read it (a studio's
        Add to Active Project, say): then the project is read again and nothing is saved,
        so the other tool's component is never dropped."""

        def run(stop, log):
            from cdmw.services.cdmwproj_service import open_project, project_stamp

            if stamp is not None and project_stamp(folder) != stamp:
                return "reloaded", (folder, open_project(folder))
            return job(stop, log)

        return run

    def _external_change(self, folder: str) -> None:
        if self.project_dir is None or Path(folder).resolve() != self.project_dir.resolve():
            return
        if self.jobs.busy:
            self._reload_pending = True
            return
        self._reload_pending = False
        self.open_project(self.project_dir)

    def _after_job(self) -> None:
        if self._reload_pending and not self.jobs.busy and self.project_dir is not None:
            self._reload_pending = False
            self.open_project(self.project_dir)

    # ------------------------------------------------------------ workspaces

    def refresh_workspaces(self) -> None:
        root = Path(self._draft_root())

        def job(_stop, _log):
            from cdmw.services.cdmwproj_service import list_workspaces

            return "list", list_workspaces(root)

        self._run("list", job)

    def _show_workspaces(self, workspaces) -> None:
        self.workspace_combo.clear()
        self.workspace_combo.addItem(self.tr("Choose a project..."), "")
        for item in workspaces:
            self._add_workspace(item.name, item.folder, available=item.available)
        self._select_open_project()

    def _add_workspace(self, name: str, folder: Path, *, available: bool = True) -> None:
        label = name if available else self.tr("{name} (folder missing)").format(name=name)
        if self.workspace_combo.findText(label) >= 0:  # a copy or an import keeps its name
            label = f"{label} ({Path(folder).name})"
        self.workspace_combo.addItem(label, str(folder))
        self.workspace_combo.setItemData(self.workspace_combo.count() - 1, str(folder), Qt.ItemDataRole.ToolTipRole)

    def _select_open_project(self) -> None:
        """The list names the project that is shown, also after another one could not be opened."""

        index = self.workspace_combo.findData(str(self.project_dir)) if self.project_dir is not None else 0
        if index >= 0:
            self.workspace_combo.setCurrentIndex(index)

    def _workspace_chosen(self, index: int) -> None:
        folder = self.workspace_combo.itemData(index)
        if folder:
            self.open_project(Path(folder))

    def open_project(self, folder: Path | str) -> None:
        folder = Path(folder)
        root = Path(self._draft_root())

        def job(_stop, _log):
            from cdmw.services.cdmwproj_service import list_workspaces, open_project, register_workspace

            project = open_project(folder)
            register_workspace(root, folder, project)
            return "open", (folder, project, list_workspaces(root))

        self._run("open", job)

    def _new_project(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, self.tr("Choose an empty folder for the new project"))
        if not folder:
            return
        name, ok = QInputDialog.getText(self, self.tr("New Project"), self.tr("Project name:"),
                                        text=Path(folder).name)
        if not ok or not name.strip():
            return
        root = Path(self._draft_root())

        def job(_stop, _log):
            from cdmw.services.cdmwproj_service import create_project, list_workspaces

            return "open", (Path(folder), create_project(folder, name, draft_root=root), list_workspaces(root))

        self._run("new", job)

    def _open_project_dialog(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, self.tr("Open a .cdmwproj project folder"))
        if folder:
            self.open_project(folder)

    def _import_archive(self) -> None:
        archive, _filter = QFileDialog.getOpenFileName(self, self.tr("Import a shared project"), "",
                                                       self.tr("CDMW projects (*.cdmwproj.zip *.zip)"))
        if not archive:
            return
        folder = QFileDialog.getExistingDirectory(self, self.tr("Choose an empty folder to import into"))
        if not folder:
            return
        root, game = Path(self._draft_root()), str(self._game_root() or "")

        def job(stop, _log):
            from cdmw.services.cdmwproj_build import ArchiveGameReader
            from cdmw.services.cdmwproj_service import import_archive

            reader = ArchiveGameReader(game, stop_event=stop) if game else None
            result = import_archive(archive, folder, read_game=reader, draft_root=root, stop_event=stop)
            return "imported", result

        self._run("import", job, commits=True)

    def _upgrade_tag(self) -> None:
        saved = str(self._selected_saved_project() or "")
        folders = tuple(self._saved_projects() or ())
        if folders:
            names = [str(item.name) for item in folders]
            current = next((index for index, item in enumerate(folders) if item.project_id == saved), 0)
            name, accepted = QInputDialog.getItem(self, self.tr("New from Folder"), self.tr("Saved work folder:"),
                                                  names, current, False)
            if not accepted:
                return
            saved = str(folders[names.index(name)].project_id)
        if not saved:
            QMessageBox.information(self, self.tr("New from Folder"),
                                    self.tr("Make a folder under Saved work and move your work into it first."))
            return
        choice = QMessageBox.question(
            self, self.tr("New from Folder"),
            self.tr("Link the folder's work where it is? Choose No to copy its files into the new "
                    "project instead."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel)
        if choice == QMessageBox.StandardButton.Cancel:
            return
        mode = "link" if choice == QMessageBox.StandardButton.Yes else "adopt"
        folder = QFileDialog.getExistingDirectory(self, self.tr("Choose an empty folder for the project"))
        if not folder:
            return
        root = Path(self._draft_root())

        def job(stop, _log):
            from cdmw.services.cdmwproj_service import list_workspaces, migrate_saved_project

            project = migrate_saved_project(root, saved, folder, mode=mode, stop_event=stop)
            return "open", (Path(folder), project, list_workspaces(root))

        self._run("upgrade", job)

    # ------------------------------------------------------------ components

    def _populate(self) -> None:
        from cdmw.domain.projects.project_schema import selected_components

        self._populating = True
        selected = set(self._selected_component_ids())
        try:
            project = self.project
            self.table.setRowCount(0)
            self.preset_combo.clear()
            if project is None:
                return
            self.preset_combo.addItem(self.tr("All ticked components"), _ALL)
            for preset in sorted(project.presets, key=lambda item: item.name.casefold()):
                self.preset_combo.addItem(preset.name, preset.name)
            index = self.preset_combo.findData(project.active_preset)
            self.preset_combo.setCurrentIndex(max(0, index))
            try:
                included = {item.id for item in selected_components(project)}
            except ValueError:
                included = set()
            for component in sorted(project.components, key=lambda item: (item.order, item.id)):
                row = self.table.rowCount()
                self.table.insertRow(row)
                use = QTableWidgetItem()
                use.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                use.setCheckState(Qt.CheckState.Checked if component.enabled else Qt.CheckState.Unchecked)
                use.setData(Qt.ItemDataRole.UserRole, component.id)
                self.table.setItem(row, 0, use)
                name = QTableWidgetItem(component.title)
                name.setData(Qt.ItemDataRole.UserRole, component.id)
                if component.enabled and component.id not in included:
                    name.setToolTip(self.tr("Ticked, but not in the selected preset."))
                self.table.setItem(row, 1, name)
                info = component.info
                self.table.setItem(row, 2, QTableWidgetItem(self.tr(info.label)))
                self.table.setItem(row, 3, QTableWidgetItem(self.tr(info.stage.capitalize())))
                self.table.setItem(row, 4, QTableWidgetItem(self.tr("Linked") if component.linked
                                                            else self.tr("Copied")))
                if component.id in selected:  # Earlier and Later are often used several times
                    for column in range(self.table.columnCount()):
                        self.table.item(row, column).setSelected(True)
        finally:
            self._populating = False
            self._populate_priority_winners()
            self._sync_buttons()

    def _winner_label(self, component_id: str) -> str:
        if not component_id:
            return "-"
        comp = self.project.component(component_id) if self.project is not None else None
        return comp.title if comp is not None else component_id

    def _winner_candidate_ids(self, members: Sequence[str]) -> tuple[str, ...]:
        if self.project is None:
            return ()
        present = {item.id for item in self.project.components}
        from_decision = tuple(mid for mid in members if mid in present)
        if from_decision:
            return from_decision
        return tuple(item.id for item in sorted(self.project.components, key=lambda c: (c.order, c.id)))

    def _selected_priority_row(self) -> tuple[str, tuple[str, ...], bool]:
        if self.project is None:
            return "", (), False
        selected = sorted({item.row() for item in self.priority_table.selectedItems()})
        if not selected:
            return "", (), False
        item = self.priority_table.item(selected[0], 0)
        if item is None:
            return "", (), False
        key = str(item.data(Qt.ItemDataRole.UserRole) or "")
        members = tuple(str(m) for m in (item.data(Qt.ItemDataRole.UserRole + 1) or ()))
        return key, members, key in self.project.priority_winners

    def _populate_priority_winners(self) -> None:
        from cdmw.domain.projects.project_composition import decision_target_path

        chosen, _members, _has_winner = self._selected_priority_row()
        self.priority_table.setRowCount(0)
        project = self.project
        if project is None:
            self.priority_section.setVisible(False)
            return
        rows: list[tuple[str, str, tuple[str, ...], str]] = []
        seen_keys: set[str] = set()
        if self._last_plan is not None:
            for decision in self._last_plan.composition.decisions:
                key = decision_target_path(decision.path)
                if len(decision.owners) <= 1 and key not in project.priority_winners:
                    continue
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                winner_id = project.priority_winners.get(key, decision.winner)
                rows.append((key, decision.label, tuple(decision.owners), winner_id))
        for key, winner_id in sorted(project.priority_winners.items()):
            if key in seen_keys:
                continue
            seen_keys.add(key)
            rows.append((key, self.tr("Your choice"), (), winner_id))

        for key, status, members, winner_id in rows:
            row = self.priority_table.rowCount()
            self.priority_table.insertRow(row)
            path_item = QTableWidgetItem(key)
            path_item.setData(Qt.ItemDataRole.UserRole, key)
            path_item.setData(Qt.ItemDataRole.UserRole + 1, members)
            self.priority_table.setItem(row, 0, path_item)
            self.priority_table.setItem(row, 1, QTableWidgetItem(status))
            self.priority_table.setItem(row, 2, QTableWidgetItem(self._winner_label(winner_id)))
            if key == chosen:
                self.priority_table.selectRow(row)
        self.priority_section.setVisible(bool(rows))

    def _choose_priority_winner(self) -> None:
        if self.project is None:
            return
        key, members, _has_winner = self._selected_priority_row()
        candidates = self._winner_candidate_ids(members)
        if not key or not candidates:
            return
        labels = [f"{self._winner_label(cid)} ({cid})" for cid in candidates]
        current_winner = self.project.priority_winners.get(key, "")
        current_idx = candidates.index(current_winner) if current_winner in candidates else 0
        chosen_label, ok = QInputDialog.getItem(
            self,
            self.tr("Choose Which One Wins"),
            self.tr("Whose version of {path}:").format(path=key),
            labels,
            current_idx,
            False,
        )
        if not ok or chosen_label not in labels:
            return
        from cdmw.domain.projects.project_schema import set_priority_winner

        chosen_id = candidates[labels.index(chosen_label)]
        self._save(set_priority_winner(self.project, key, chosen_id), self.tr("Choice saved."))

    def _clear_priority_winner(self) -> None:
        if self.project is None:
            return
        key, _members, has_winner = self._selected_priority_row()
        if not key or not has_winner:
            return
        from cdmw.domain.projects.project_schema import set_priority_winner

        self._save(set_priority_winner(self.project, key, ""), self.tr("Choice cleared."))

    def _show_project(self, folder: Path, project) -> None:
        from cdmw.services.cdmwproj_service import project_stamp

        folder = Path(folder)
        if self.project_dir != folder:
            self._last_plan = None
        self.project_dir, self.project = folder, project
        self._stamp = project_stamp(self.project_dir)
        self._populate()
        if self.workspace_combo.findData(str(folder)) < 0:
            self._add_workspace(project.name, folder)
        self._select_open_project()
        self.project_changed.emit(self.project_dir)

    def _save(self, project, message: str = "") -> None:
        folder, previous = self.project_dir, self.project

        def job(_stop, _log):
            from cdmw.services.cdmwproj_service import save_project

            return "saved", (folder, save_project(folder, project, expected=previous), message)

        self._run("save", job)

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._populating or self.project is None or item.column() != 0:
            return
        from cdmw.domain.projects.project_schema import set_enabled

        component_id = str(item.data(Qt.ItemDataRole.UserRole))
        self._save(set_enabled(self.project, component_id, item.checkState() == Qt.CheckState.Checked))

    def _preset_chosen(self, index: int) -> None:
        if self.project is None:
            return
        self._save(replace(self.project, active_preset=str(self.preset_combo.itemData(index) or "")))

    def _save_preset(self) -> None:
        if self.project is None:
            return
        name, ok = QInputDialog.getText(self, self.tr("Save Preset"), self.tr("Preset name:"))
        if not ok or not name.strip():
            return
        from cdmw.domain.projects.project_schema import set_preset

        members = [item.id for item in self.project.components if item.enabled]
        self._save(set_preset(self.project, name, members), self.tr("Preset saved."))

    def _add_recipe(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, self.tr("Add a table recipe"), "",
                                                    self.tr("Table recipes (*.cdpatch)"))
        if not path:
            return
        folder, project = self.project_dir, self.project

        def job(_stop, _log):
            from cdmw.services.cdmwproj_service import add_recipe_file

            return "saved", (folder, add_recipe_file(folder, project, path)[0], "")

        self._run("add", job)

    def _add_folder(self) -> None:
        source = QFileDialog.getExistingDirectory(self, self.tr("Add a mod folder to the project"))
        if not source:
            return
        folder, project = self.project_dir, self.project

        def job(stop, _log):
            from cdmw.services.cdmwproj_service import adopt_folder

            return "saved", (folder, adopt_folder(folder, project, "loose_files", Path(source).name, source,
                                                  stop_event=stop)[0], "")

        self._run("add", job)

    def _add_rows(self, *, adopt: bool) -> None:
        if self._pick_rows is not None:
            rows = tuple(self._pick_rows(self.tr("Copy into Project") if adopt else self.tr("Link to Project")) or ())
            if not rows:
                return
        else:
            rows = tuple(self._selected_rows() or ())
        if not rows:
            QMessageBox.information(self, self.tr("Add Work"),
                                    self.tr("Select drafts, built mods or item packages in the list first."))
            return
        folder, project = self.project_dir, self.project

        def job(stop, _log):
            from cdmw.services.cdmwproj_service import adopt_saved_work, link_saved_work

            current = project
            for row in rows:
                try:
                    current = (adopt_saved_work(folder, current, row, stop_event=stop) if adopt
                               else link_saved_work(folder, current, row))[0]
                except (OSError, ValueError) as exc:
                    if current is project:
                        raise
                    # The rows before this one are already saved: show them with the refusal.
                    return "partly_saved", (folder, current, str(exc))
            return "saved", (folder, current, "")

        self._run("add", job)

    def _remove_selected(self) -> None:
        ids = self._selected_component_ids()
        if self.project is None or not ids:
            return
        from cdmw.domain.projects.project_schema import remove_component

        project = self.project
        for component_id in ids:
            project = remove_component(project, component_id)
        self._save(project, self.tr("Removed from the project; copied files stay in its folder."))

    def _move_selected(self, step: int) -> None:
        ids = self._selected_component_ids()
        if self.project is None or len(ids) != 1:
            return
        from cdmw.domain.projects.project_schema import move_component

        self._save(move_component(self.project, ids[0], step))

    # ------------------------------------------------------------ build, dry-run, export

    def _build(self, *, write: bool) -> None:
        if self.project is None:
            return
        folder, project = self.project_dir, self.project
        game = str(self._game_root() or "")
        dmm = ""
        parent = ""
        if write:
            if self.send_to_dmm.isChecked():
                dmm = str(self._dmm_folder() or "")
                if not dmm:
                    from cdmw.ui.new_item.dmm_send_ui import choose_dmm_destination

                    destination = choose_dmm_destination(self)
                    if destination is None:
                        return
                    dmm = str(destination[0])
            else:
                parent = QFileDialog.getExistingDirectory(self, self.tr("Choose where the mod goes"))
                if not parent:
                    return

        def job(stop, log):
            from cdmw.services.cdmwproj_build import default_build_context, execute_build, plan_build

            context = default_build_context(game or None, stop_event=stop, compose_item_packages=write)
            plan = plan_build(folder, project, context, stop_event=stop, on_log=log)
            if not write or plan.blocked:
                return "plan", plan
            result = execute_build(plan, parent=parent or None, dmm_install=dmm or None, stop_event=stop,
                                   on_log=log)
            return "built", (plan, result)

        self._run("build", job, commits=write, guard=write)

    def _dry_run(self) -> None:
        if self.project_dir is not None:
            self.dry_run_requested.emit(self.project_dir)

    def _export(self) -> None:
        if self.project is None:
            return
        from cdmw.domain.packages.layout import sanitize_mod_package_folder_name

        # A project may be named "Ships: v2"; a Windows file may not.
        name = sanitize_mod_package_folder_name(self.project.name)
        target, _filter = QFileDialog.getSaveFileName(self, self.tr("Export a shareable project"),
                                                      f"{name}.cdmwproj.zip",
                                                      self.tr("CDMW projects (*.cdmwproj.zip)"))
        if not target:
            return
        folder, game = self.project_dir, str(self._game_root() or "")

        def job(stop, log):
            from cdmw.services.cdmwproj_build import ArchiveGameReader
            from cdmw.services.cdmwproj_service import export_archive

            reader = ArchiveGameReader(game, stop_event=stop) if game else None
            return "exported", export_archive(folder, target, read_game=reader, stop_event=stop, on_log=log)

        self._run("export", job, commits=True)

    def _describe_plan(self, plan) -> None:
        for decision in plan.composition.decisions:
            line = f"{decision.label}: {decision.path}"
            if decision.detail and decision.outcome != "blocked":
                line += f" ({decision.detail})"
            self.log.appendPlainText(line)
        for note in plan.notes():
            self.log.appendPlainText(note)
        for problem in plan.problems():
            self.log.appendPlainText(problem)

    # ------------------------------------------------------------ results

    def _job_finished(self, _generation: int, _name: str, result: object) -> None:
        kind, payload = result
        if kind == "list":
            self._show_workspaces(payload)
            self.status.setText("")
        elif kind == "open":
            folder, project, workspaces = payload
            self._show_workspaces(workspaces)
            self._show_project(folder, project)
            self._set_status(self.tr("Opened {name}.").format(name=project.name))
        elif kind == "reloaded":
            folder, project = payload
            self._show_project(folder, project)
            self._set_status(self.tr("The project changed outside Drafts & Mods, so it was read again and your "
                                     "change was not saved. Make the change again."), True)
        elif kind in ("saved", "partly_saved"):
            folder, project, message = payload
            self._show_project(folder, project)
            self._set_status(message or self.tr("Saved."), kind == "partly_saved")
        elif kind == "imported":
            self._show_project(payload.folder, payload.project)
            for item in payload.rebinding:
                self.log.appendPlainText(f"{item.status}: {item.path}")
            if payload.mismatched:
                self._set_status(self.tr("Imported. {count} shipped file(s) differ on this PC's game; review before "
                                         "building.").format(count=len(payload.mismatched)), True)
            else:
                self._set_status(self.tr("Imported {name}.").format(name=payload.project.name))
        elif kind == "exported":
            for line in payload.skipped:
                self.log.appendPlainText(line)
            if not payload.checked:
                self._set_status(self.tr("Exported {name}, but no game folder is set, so shipped game files were "
                                         "not checked for and may be inside.").format(name=payload.archive.name), True)
                return
            self._set_status(self.tr("Exported {name} ({count} files; {stripped} shipped game files left out).")
                             .format(name=payload.archive.name, count=payload.files, stripped=len(payload.stripped)))
        elif kind == "plan":
            self._last_plan = payload
            self._populate_priority_winners()
            self._sync_buttons()
            self._describe_plan(payload)
            if payload.blocked:
                self._set_status(self.tr("The build is blocked: {count} problem(s). Untick a component or choose "
                                         "which one wins.").format(count=len(payload.problems())), True)
            else:
                self._set_status(self.tr("Ready: {count} file(s) would be written.")
                                 .format(count=len(payload.composition.files)))
        elif kind == "built":
            plan, built = payload
            self._last_plan = plan
            self._describe_plan(plan)
            for line in built.guidance:
                self.log.appendPlainText(line)
            self.project = built.project
            from cdmw.services.cdmwproj_service import project_stamp

            self._stamp = project_stamp(self.project_dir) if self.project_dir is not None else None
            self._populate_priority_winners()
            self._sync_buttons()
            self._set_status(self.tr("Built {title}: {count} file(s) in {folder}.")
                             .format(title=built.title, count=len(built.files), folder=built.folder))

    def _job_failed(self, _generation: int, _name: str, message: str) -> None:
        self._select_open_project()
        self._set_status(message, True)

    def request_shutdown(self) -> None:
        self.jobs.request_shutdown()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        if self.workspace_combo.count() == 0 and not self.jobs.busy:
            self.refresh_workspaces()


__all__ = ["ProjectWorkspacePanel"]
