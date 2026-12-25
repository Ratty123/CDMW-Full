"""Drafts & Mods: a tool page for saved Mesh Editor drafts, built mods, item packages and projects."""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.services.local_mesh_source import has_inferred_game_path
from cdmw.services.mesh_saved_work_service import (
    STATUS_CHECKING,
    STATUS_GAME_NOT_LOADED,
    STATUS_GAME_UPDATED,
    STATUS_LOCAL_ONLY,
    STATUS_MATCHES,
    STATUS_MOD_MISSING,
    STATUS_ORIGINAL_UNKNOWN,
    STATUS_PACKAGE_FOUND,
    STATUS_PACKAGE_MISSING,
    STATUS_SOURCE_MISSING,
    KIND_DRAFT,
    SavedWorkProject,
    SavedWorkRow,
    add_built_mod_folder,
    folder_model_choices,
    folder_model_shaders,
    assign_project,
    create_project,
    delete_project,
    delete_saved_draft,
    duplicate_saved_draft,
    list_projects,
    list_saved_work,
    mod_brings_its_model,
    remove_built_mod_from_list,
    rename_project,
    saved_work_status,
    update_saved_work_details,
)
from cdmw.domain.packages.game_file_label import game_file_label, shorten_game_path
from cdmw.services.active_ui_translation import translate_active_ui_text
from cdmw.services.item_package_saved_work import add_item_package_file
from cdmw.ui.list_columns import ListBesideView, ListColumns
from cdmw.ui.mesh_editor.elided_label import ElidedLabel
from cdmw.ui.mesh_editor.saved_work_combine import SavedWorkCombineFlow, combine_reason
from cdmw.ui.mesh_editor.saved_work_sources import normalized_archive_path
from cdmw.ui.page_header import page_layout, use_page_tabs

ALL_WORK = "\x00all"
#: The empty list's states (P11 step 6).
SAVED_WORK_EMPTY_TEXT = "Nothing is saved yet. Open a model in Browse Archives and finish an edit to keep it here."
SAVED_WORK_NO_MATCH_TEXT = "Nothing matches this folder or filter."
SAVED_WORK_SHOW_ALL_TEXT = "Show All Work"
OPEN_BROWSE_COMMAND = "shell.open.archive_browser"
NO_PROJECT = ""
_ROW_KEY_ROLE = Qt.ItemDataRole.UserRole
_SORT_ROLE = Qt.ItemDataRole.UserRole + 1
#: The Game file cell's files (a tuple of game paths); the delegate fits them to the column.
_GAME_FILES_ROLE = Qt.ItemDataRole.UserRole + 2
#: "+ N more" for a row that writes several game files; {first} and {count} are filled in.
MORE_FILES_TEMPLATE = "{first} + {count} more"
SAVED_ON, FILE_NAME, GAME_FILE, KIND, EDIT_PASS, STATUS, FOLDER = range(7)
# The columns shown while there is room for them, the most important first. The details of
# the selected row hold them all.
_COLUMN_IMPORTANCE = (FILE_NAME, SAVED_ON, STATUS, GAME_FILE, FOLDER, KIND, EDIT_PASS)
# How many characters of a long column stay before another column is left out.
_LEAST_CHARACTERS = {FILE_NAME: 24, GAME_FILE: 28}
#: The details take this share of the window, between these numbers of characters.
_DETAILS_SHARE = 0.22
_DETAILS_CHARACTERS = (38, 64)
#: Enough rows to know how wide a column's texts are; a long list is not measured whole.
_MEASURED_ROWS = 200


def saved_work_status_text(code: str) -> str:
    if code == STATUS_MATCHES:
        return "Matches the current game files"
    if code == STATUS_GAME_UPDATED:
        return "Game updated since this was made"
    if code == STATUS_SOURCE_MISSING:
        return "Source file not found"
    if code == STATUS_MOD_MISSING:
        return "Mod folder not found"
    if code == STATUS_ORIGINAL_UNKNOWN:
        return "Original game version unknown"
    if code == STATUS_GAME_NOT_LOADED:
        return "Load the game in Browse Archives to check"
    if code == STATUS_LOCAL_ONLY:
        return "Custom file (not in vanilla game)"
    if code == STATUS_PACKAGE_FOUND:
        return "Package file found"
    if code == STATUS_PACKAGE_MISSING:
        return "Package file not found"
    return "Checking the game files..."


def saved_work_kind_text(row: SavedWorkRow) -> str:
    if row.is_item_package:
        return "Item package" if row.has_draft else "Item package (no draft)"
    if not row.is_built_mod:
        return "Saved draft"
    if row.has_draft:
        return "Built mod"
    return "Built mod (no draft)"


def saved_work_game_file_text(row: SavedWorkRow) -> str:
    if row.is_item_package:
        return f"New item based on {row.source_package}" if row.source_package else "New item"
    files = row.game_files
    if len(files) > 1:
        return game_file_label(files, max_chars=1 << 16, more_template=_more_template()).text
    return files[0] if files else row.source_archive_path


def _more_template() -> str:
    template = translate_active_ui_text(MORE_FILES_TEMPLATE)
    return template if "{first}" in template and "{count}" in template else MORE_FILES_TEMPLATE


def fit_game_file_label(paths: Sequence[str], fits: Callable[[str], bool]) -> str:
    """The longest "first file + N more" whose text ``fits``; folders go first, the file name never."""

    files = tuple(str(path) for path in paths)
    if not files:
        return ""
    template = _more_template()
    name = files[0].replace("\\", "/").strip("/").rsplit("/", 1)[-1]
    for limit in range(len(files[0]), 0, -1):
        text = game_file_label(files, max_chars=limit, more_template=template).text
        if fits(text):
            return text
        if shorten_game_path(files[0], limit) == name:
            break  # Only the file name is left; it is never cut.
    return game_file_label(files, max_chars=1, more_template=template).text


def _row_key(row: SavedWorkRow) -> str:
    return f"{row.kind}:{row.row_id}"


class _SortItem(QTableWidgetItem):
    """A cell that sorts by its stored key rather than its display text."""

    def __lt__(self, other: QTableWidgetItem) -> bool:
        mine, theirs = self.data(_SORT_ROLE), other.data(_SORT_ROLE)
        if mine is None or theirs is None or type(mine) is not type(theirs):
            return super().__lt__(other)
        return mine < theirs


class _GameFileDelegate(QStyledItemDelegate):
    """Fits a game path to its column: the file name stays whole, leading folders go first.

    Two drafts of one armour often differ only in the middle of their paths, so
    a middle elide could show the same text for both. A row that writes several
    files reads "first file + N more"; its tooltip lists every file.
    """

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        files = index.data(_GAME_FILES_ROLE)
        if not files:
            option.textElideMode = Qt.TextElideMode.ElideMiddle
            return
        metrics = option.fontMetrics
        room = max(0, option.rect.width() - metrics.averageCharWidth() - 6)
        option.text = fit_game_file_label(tuple(files), lambda text: metrics.horizontalAdvance(text) <= room)
        option.textElideMode = Qt.TextElideMode.ElideRight


class _Relay(QObject):
    done = Signal(int, object, object, str)


class SavedWorkPage(QWidget):
    """Every saved draft and built mod in the user's folders, and the project that combines them.

    The services and saved files call a folder a project (``project_id``).
    """

    continue_requested = Signal(object)
    status_message_requested = Signal(str, bool)

    def __init__(
        self,
        *,
        draft_root: Path,
        source_resolver: object | None = None,
        active_draft_manifest: Callable[[], Path | None] | None = None,
        game_root: Callable[[], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SavedWorkPage")
        self.draft_root = Path(draft_root)
        self.source_resolver = source_resolver
        self.active_draft_manifest = active_draft_manifest or (lambda: None)
        self._rows: tuple[SavedWorkRow, ...] = ()
        self._projects: tuple[SavedWorkProject, ...] = ()
        self._visible_rows: tuple[SavedWorkRow, ...] = ()
        self._statuses: dict[str, str] = {}
        self._hash_cache: dict[object, str] = {}
        self._token = 0
        #: How often the list has been read, 0 until the page is first shown. An AI tool that
        #: asks while the page is not on screen has it read again and waits for this to change.
        self.lists_read = 0
        #: File work under way, and how the last action ended. An AI tool waits for both and
        #: takes the error itself, instead of leaving a message open in the user's window.
        self.background_jobs = 0
        self.last_action_error = ""
        self.errors_go_to_caller = False
        self._selected_project = ALL_WORK
        self._project_keys: list[str] = [ALL_WORK, NO_PROJECT]
        self._detail_key = ""
        self._splitter_sized = False
        self._relay = _Relay(self)
        self._relay.done.connect(self._handle_background_done)
        self._select_after_refresh = ""
        # The configured game folder, for Combine: Archive Browser's, through the resolver.
        self.game_root = game_root or getattr(source_resolver, "configured_game_root", None) or (lambda: "")
        self.combine_flow = SavedWorkCombineFlow(
            self, draft_root=lambda: self.draft_root, game_root=lambda: self.game_root(),
        )
        self.combine_flow.status_message.connect(self.status_message_requested.emit)
        self.combine_flow.busy_changed.connect(lambda _busy: self._sync_buttons())
        self.combine_flow.finished.connect(self._combine_finished)

        layout = page_layout(self)
        self.filter_edit = QLineEdit(self)
        self.filter_edit.setObjectName("SavedWorkFilter")
        self.filter_edit.setPlaceholderText("Filter by name, game file or notes")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(lambda _text: self._populate())
        self.add_folder_button = QPushButton("Add Mod Folder...", self)
        self.add_folder_button.setObjectName("SavedWorkAddFolder")
        self.add_folder_button.setToolTip(
            "List a mod folder with a changed model, built before saved drafts existed or by someone else. "
            "Continue Editing then opens its finished mesh as a new edit pass."
        )
        self.refresh_button = QPushButton("Refresh", self)
        self.refresh_button.setObjectName("SavedWorkRefresh")
        self.add_package_button = QPushButton("Add Item Package...", self)
        self.add_package_button.setObjectName("SavedWorkAddPackage")
        self.add_package_button.setToolTip(
            "List a .cdmw item package written before Drafts & Mods kept them, or by someone else. "
            "Continue Editing then rebuilds its settings from the package."
        )

        # The saved work, and the .cdmwproj project workspace (plan #6) that builds one mod of it.
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("SavedWorkTabs")
        layout.addWidget(self.tabs, 1)
        self.saved_page = QWidget(self.tabs)
        saved_layout = QVBoxLayout(self.saved_page)
        saved_layout.setContentsMargins(0, 0, 0, 0)
        self.splitter = splitter = QSplitter(Qt.Orientation.Horizontal, self.saved_page)
        splitter.setChildrenCollapsible(False)
        saved_layout.addWidget(splitter, 1)
        self.tabs.addTab(self.saved_page, "Saved work")
        use_page_tabs(self.tabs, (self.add_folder_button, self.add_package_button, self.refresh_button))
        from cdmw.ui.saved_work.project_panel import ProjectWorkspacePanel

        self.project_workspace = ProjectWorkspacePanel(
            draft_root=lambda: self.draft_root,
            game_root=lambda: self.game_root(),
            selected_rows=self._selected_rows,
            selected_saved_project=self._selected_saved_project_id,
            saved_projects=self.projects,
            pick_rows=self._pick_rows_for_project,
            parent=self.tabs,
        )
        self.project_workspace.status_message_requested.connect(self.status_message_requested.emit)
        self.tabs.addTab(self.project_workspace, "Combine into one mod (experimental)")
        splitter.addWidget(self._build_projects_panel(splitter))
        splitter.addWidget(self._build_table_panel(splitter))
        splitter.addWidget(self._build_details_panel(splitter))
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        # The details widen with the window, so a path in them stays readable.
        self.details_pane = ListBesideView(splitter, 2, self._details_width, view=1)
        self._sync_font_metrics()

        self.add_folder_button.clicked.connect(self._add_mod_folder)
        self.add_package_button.clicked.connect(self._add_item_package)
        self.refresh_button.clicked.connect(self.refresh)
        self._sync_buttons()
        from cdmw.ui.mesh_editor.saved_work_commands import install_saved_work_commands

        install_saved_work_commands(self)

    # ------------------------------------------------------------ layout

    def _build_projects_panel(self, parent: QWidget) -> QWidget:
        panel = QFrame(parent)
        panel.setObjectName("SavedWorkProjectsCard")
        panel.setProperty("surfaceCard", True)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        self.project_list = QListWidget(panel)
        self.project_list.setObjectName("SavedWorkProjects")
        self.project_list.setProperty("_i18n_translate_items", True)
        # A long project name is shortened; its tooltip holds the whole name.
        self.project_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.project_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.project_list.currentItemChanged.connect(self._project_selected)
        layout.addWidget(self.project_list, 1)
        self.new_project_button = QPushButton("New Folder...", panel)
        self.new_project_button.setObjectName("SavedWorkNewProject")
        self.rename_project_button = QPushButton("Rename", panel)
        self.rename_project_button.setObjectName("SavedWorkRenameProject")
        self.rename_project_button.setToolTip("Rename the selected folder.")
        self.delete_project_button = QPushButton("Delete", panel)
        self.delete_project_button.setObjectName("SavedWorkDeleteProject")
        self.delete_project_button.setToolTip(
            "Delete this folder. Its drafts and built mods are kept and move to No folder."
        )
        layout.addWidget(self.new_project_button)
        secondary = QHBoxLayout()
        secondary.setContentsMargins(0, 0, 0, 0)
        secondary.setSpacing(6)
        secondary.addWidget(self.rename_project_button, 1)
        secondary.addWidget(self.delete_project_button, 1)
        layout.addLayout(secondary)
        self.new_project_button.clicked.connect(self._new_project)
        self.rename_project_button.clicked.connect(self._rename_project)
        self.delete_project_button.clicked.connect(self._delete_project)
        return panel

    def _build_table_panel(self, parent: QWidget) -> QWidget:
        panel = QFrame(parent)
        panel.setObjectName("SavedWorkTableCard")
        panel.setProperty("surfaceCard", True)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        layout.addWidget(self.filter_edit)
        self.table = QTableWidget(0, 7, panel)
        self.table.setObjectName("SavedWorkTable")
        self.table.setProperty("_cdmwKeepFixedColumns", True)
        self.table.setHorizontalHeaderLabels(
            ["Saved on", "File name", "Game file", "Draft or mod", "Edit pass", "Status", "Folder"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        for column in range(1, self.table.columnCount()):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setWordWrap(False)
        self.columns = ListColumns(self.table, "saved_work", _COLUMN_IMPORTANCE, least=_LEAST_CHARACTERS,
                                   spare=FILE_NAME)
        self.table.setItemDelegateForColumn(GAME_FILE, _GameFileDelegate(self.table))
        self.table.viewport().installEventFilter(self)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.SortOrder.DescendingOrder)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.itemDoubleClicked.connect(lambda _item: self._continue_selected())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_row_menu)
        # P11 step 6: an empty list says what to do next, in the table's place.
        from cdmw.ui.empty_states import ActionEmptyState, EmptyStateSwitch

        self.empty_state = ActionEmptyState(SAVED_WORK_EMPTY_TEXT, "", OPEN_BROWSE_COMMAND, icon="layers", parent=panel)
        self.table_switch = EmptyStateSwitch(self.table, self.empty_state, panel)
        layout.addWidget(self.table_switch, 1)
        self.empty_label = QLabel("", panel)
        self.empty_label.setObjectName("SavedWorkEmpty")
        self.empty_label.setWordWrap(True)
        self.empty_label.setVisible(False)
        layout.addWidget(self.empty_label)
        return panel

    def _build_details_panel(self, parent: QWidget) -> QWidget:
        # Scrolls rather than squeezing its rows at large font sizes.
        scroll = QScrollArea(parent)
        scroll.setObjectName("SavedWorkDetailsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.details_scroll = scroll
        panel = QFrame(scroll)
        panel.setObjectName("SavedWorkDetails")
        panel.setProperty("surfaceCard", True)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        self.continue_button = QPushButton("Continue Editing", panel)
        # The theme's primary action.
        self.continue_button.setObjectName("EditorPrimaryButton")
        self.continue_button.setToolTip("Open the selected draft or mod again. Double-clicking its row does the same.")
        layout.addWidget(self.continue_button)
        form = QFormLayout()
        self.name_edit = QLineEdit(panel)
        self.name_edit.setObjectName("SavedWorkName")
        self.project_combo = QComboBox(panel)
        self.project_combo.setObjectName("SavedWorkProject")
        self.notes_edit = QPlainTextEdit(panel)
        self.notes_edit.setObjectName("SavedWorkNotes")
        self.notes_edit.setPlaceholderText("Notes for yourself, such as what this version changes")
        form.addRow("Name in list", self.name_edit)
        form.addRow("Folder", self.project_combo)
        form.addRow("Your notes", self.notes_edit)
        layout.addLayout(form)
        self.save_details_button = QPushButton("Save Changes", panel)
        self.save_details_button.setObjectName("SavedWorkSaveDetails")
        self.save_details_button.setToolTip("Save the name, folder and notes. The files on disk keep their names.")
        layout.addWidget(self.save_details_button)
        facts = QFormLayout()
        # Paths shorten in the middle; their tooltips hold the whole path.
        self.game_file_value = ElidedLabel(panel, mode=Qt.TextElideMode.ElideMiddle)
        self.kind_value = QLabel("", panel)
        self.edit_pass_value = QLabel("", panel)
        self.status_value = QLabel("", panel)
        self.status_value.setWordWrap(True)
        self.folder_value = ElidedLabel(panel, mode=Qt.TextElideMode.ElideMiddle)
        # Every file of a build that writes several; hidden for one file.
        self.game_files_list = QListWidget(panel)
        self.game_files_list.setObjectName("SavedWorkGameFiles")
        self.game_files_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.game_files_list.setTextElideMode(Qt.TextElideMode.ElideLeft)
        self.game_files_list.setVisible(False)
        facts.addRow("Game file", self.game_file_value)
        facts.addRow("", self.game_files_list)
        facts.addRow("Draft or mod", self.kind_value)
        facts.addRow("Edit pass", self.edit_pass_value)
        facts.addRow("Status", self.status_value)
        facts.addRow("Location", self.folder_value)
        layout.addLayout(facts)
        layout.addStretch(1)
        self.open_folder_button = QPushButton("Open Folder", panel)
        self.open_folder_button.setObjectName("SavedWorkOpenFolder")
        self.duplicate_button = QPushButton("Duplicate...", panel)
        self.duplicate_button.setObjectName("SavedWorkDuplicate")
        self.duplicate_button.setToolTip("Copy this draft into a new one, to try a variation.")
        self.move_button = QPushButton("Move to Folder...", panel)
        self.move_button.setObjectName("SavedWorkMove")
        self.move_button.setToolTip("Put every selected draft and mod into a folder.")
        # The same text as saved_work_combine.LABEL, the command's label.
        self.combine_button = QPushButton("Combine Selected Mods...", panel)
        self.combine_button.setObjectName("SavedWorkCombine")
        self.delete_button = QPushButton("Delete...", panel)
        self.delete_button.setObjectName("SavedWorkDelete")
        for button in (self.open_folder_button, self.duplicate_button,
                       self.move_button, self.combine_button, self.delete_button):
            layout.addWidget(button)
        self.save_details_button.clicked.connect(self._save_details)
        self.continue_button.clicked.connect(self._continue_selected)
        self.open_folder_button.clicked.connect(self._open_selected_folder)
        self.duplicate_button.clicked.connect(self._duplicate_selected)
        self.move_button.clicked.connect(self._move_selected)
        self.combine_button.clicked.connect(self._combine_selected)
        self.delete_button.clicked.connect(self._delete_selected)
        scroll.setWidget(panel)
        self.details_panel = panel
        # Translation can widen the labels after this; re-measure when it does.
        panel.installEventFilter(self)
        return scroll

    # ------------------------------------------------------------ loading

    def set_path_filter(self, text: str) -> None:
        self.filter_edit.setText(str(text or ""))
        self._select_project(ALL_WORK)

    def rows(self) -> tuple[SavedWorkRow, ...]:
        return self._visible_rows

    def projects(self) -> tuple[SavedWorkProject, ...]:
        return self._projects

    def status_code(self, row: SavedWorkRow) -> str:
        return self._statuses.get(_row_key(row), STATUS_CHECKING)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # Translated labels may be wider than the English ones measured at construction.
        self._sync_font_metrics()
        if not self._splitter_sized and self.width() > 0:
            # The first layout follows the font; later drags are the user's.
            self._splitter_sized = True
            char = max(1, self.fontMetrics().averageCharWidth())
            projects = max(char * 22, self.splitter.widget(0).minimumSizeHint().width())
            details = self._details_width()
            self.splitter.setSizes([projects, max(char * 40, self.width() - projects - details), details])
            self.details_pane.schedule()
        self.refresh()

    def _details_width(self) -> int:
        char = max(1, self.fontMetrics().averageCharWidth())
        width = min(max(char * _DETAILS_CHARACTERS[0], int(self.width() * _DETAILS_SHARE)), char * _DETAILS_CHARACTERS[1])
        return max(self.details_scroll.minimumWidth(), width)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._sync_font_metrics()
            QTimer.singleShot(0, self, self._fit_columns)
            # A hidden details area gets no layout requests; measure again once the font has settled.
            QTimer.singleShot(0, self, self._sync_details_width)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Resize and watched is self.table.viewport():
            self._fit_columns()
        elif event.type() == QEvent.Type.LayoutRequest and watched is self.details_panel:
            self._sync_details_width()
        return super().eventFilter(watched, event)

    def _fit_columns(self) -> None:
        """Show the columns there is room for; a long name or path gives way before a column does."""

        table = self.table
        rows = range(min(table.rowCount(), _MEASURED_ROWS))
        cells = [[item.text() if (item := table.item(row, column)) is not None else "" for row in rows]
                 for column in range(table.columnCount())]
        empty = [column for column, texts in enumerate(cells) if texts and not any(texts)]
        needed = [self._wanted_width(column) for column in range(table.columnCount())]
        if not table.isColumnHidden(SAVED_ON):
            needed[SAVED_ON] = table.columnWidth(SAVED_ON)  # This one sizes to its contents by itself.
        self.columns.set_needed(needed, empty)

    def _wanted_width(self, column: int) -> int:
        """The width at which nothing in this column is cut."""

        metrics = self.table.fontMetrics()
        rows = min(self.table.rowCount(), _MEASURED_ROWS)
        texts = (item.text() for item in (self.table.item(row, column) for row in range(rows)) if item is not None)
        longest = max((metrics.horizontalAdvance(text) for text in texts), default=0)
        # The delegate that fits a game path keeps one more character free.
        cell = longest + 2 * metrics.averageCharWidth() + 8
        return max(cell, self.table.horizontalHeader().sectionSizeHint(column))

    def _sync_font_metrics(self) -> None:
        # About five lines of notes, at any font size.
        metrics = self.notes_edit.fontMetrics()
        self.notes_edit.setMaximumHeight(metrics.lineSpacing() * 5 + 12)
        # About four game files before the list scrolls.
        self.game_files_list.setMaximumHeight(self.game_files_list.fontMetrics().lineSpacing() * 4 + 12)
        self._sync_details_width()

    def _sync_details_width(self) -> None:
        # The details never get narrower than their fields; they scroll down instead.
        scrollbar = self.details_scroll.verticalScrollBar().sizeHint().width()
        width = self.details_panel.minimumSizeHint().width() + scrollbar
        if self.details_scroll.minimumWidth() != width:
            self.details_scroll.setMinimumWidth(width)

    def _run(self, task: Callable[[], object], on_done: Callable[[int, object, str], None]) -> None:
        """Run file work off the UI thread; ``on_done`` gets the token, result and error."""
        token, relay = self._token, self._relay

        def run() -> None:
            try:
                result, error = task(), ""
            except (ValueError, OSError, RuntimeError) as exc:  # said in words by the code that refused
                result, error = None, str(exc) or type(exc).__name__
            except Exception as exc:
                result, error = None, f"{type(exc).__name__}: {exc}"
            try:
                relay.done.emit(token, on_done, result, error)
            except RuntimeError:
                pass  # The page closed while this ran.

        self.background_jobs += 1
        threading.Thread(target=run, name="mesh-saved-work", daemon=True).start()

    def refresh(self) -> None:
        self._token += 1
        cancel = getattr(self.source_resolver, "cancel", None)
        if callable(cancel):
            cancel()
        if not self._rows:
            self.empty_label.setText("Reading saved work...")
            self.empty_label.setVisible(True)
        root = self.draft_root
        self._run(lambda: (list_saved_work(root), list_projects(root)), self._list_done)

    def _handle_background_done(self, token: int, on_done: object, result: object, error: str) -> None:
        self.background_jobs = max(0, self.background_jobs - 1)
        if callable(on_done):
            on_done(int(token), result, error)

    def _action_done(self, _token: int, _result: object, error: str) -> None:
        self.last_action_error = error
        if error and not self.errors_go_to_caller:
            QMessageBox.warning(self, "Drafts & Mods", f"That did not work: {error}")
        self.refresh()

    def _list_done(self, token: int, result: object, error: str) -> None:
        if token != self._token:
            return
        self.lists_read += 1
        if error:
            self._rows, self._projects = (), ()
            self._populate()
            # A read error is not an empty list: show the error, not "nothing saved yet".
            self.table_switch.set_empty(False)
            self.empty_label.setText(f"Saved work could not be read: {error}")
            self.empty_label.setVisible(True)
            return
        rows, projects = result
        self._rows, self._projects = tuple(rows), tuple(projects)
        known = {project.project_id for project in self._projects}
        if self._selected_project not in (ALL_WORK, NO_PROJECT) and self._selected_project not in known:
            self._selected_project = ALL_WORK
        self._statuses = {key: code for key, code in self._statuses.items()
                          if any(_row_key(row) == key for row in self._rows)}
        self._populate_projects()
        wanted, self._select_after_refresh = self._select_after_refresh, ""
        if wanted:
            self._select_project(ALL_WORK)
        self._populate()
        if wanted:
            row = next((row for row in self._rows if row.row_id == wanted), None)
            if row is not None:
                self.select_row(row)
        self._check_statuses()

    def _check_statuses(self) -> None:
        rows = self._rows
        if not rows:
            return
        resolve = getattr(self.source_resolver, "resolve", None)
        if not callable(resolve):
            self._sources_resolved(self._token, None)
            return
        token = self._token
        resolve([row.for_continuation().source_archive_path for row in rows],
                lambda sources, target=token: self._sources_resolved(target, sources))

    def _sources_resolved(self, token: int, sources: object) -> None:
        if int(token) != self._token:
            return
        rows = tuple(row.for_continuation() for row in self._rows)
        if sources is None:
            loose_rows = [
                row for row in rows
                if row.is_built_mod
                and row.manifest_path is None
                and not has_inferred_game_path(row.source_archive_path)
            ]
            for row in rows:
                # Missing folders and every package status need no game files.
                code = saved_work_status(row, found=True)
                kept = code in (STATUS_MOD_MISSING, STATUS_PACKAGE_FOUND, STATUS_PACKAGE_MISSING)
                self._statuses[_row_key(row)] = code if kept else STATUS_GAME_NOT_LOADED
            self._populate()
            if loose_rows:
                def check_loose() -> dict[str, str]:
                    statuses: dict[str, str] = {}
                    for row in loose_rows:
                        if mod_brings_its_model(row):
                            statuses[_row_key(row)] = STATUS_LOCAL_ONLY
                    return statuses

                self._run(check_loose, self._status_done)
            return
        live = dict(sources)
        cache = self._hash_cache

        def compute() -> dict[str, str]:
            from cdmw.services.archive_read_service import read_archive_entry_data

            statuses: dict[str, str] = {}
            for row in rows:
                entry = live.get(normalized_archive_path(row.source_archive_path))
                current = ""
                if entry is not None:
                    key = (entry.identity, int(entry.comp_size), int(entry.orig_size), str(entry.prepared_path or ""))
                    if key not in cache:
                        try:
                            cache[key] = hashlib.sha256(read_archive_entry_data(entry)[0]).hexdigest()
                        except Exception:
                            cache[key] = ""
                    current = cache[key]
                local_exists = entry is None and mod_brings_its_model(row)
                statuses[_row_key(row)] = saved_work_status(
                    row,
                    found=entry is not None,
                    current_sha256=current,
                    local_file_exists=local_exists,
                )
            return statuses

        self._run(compute, self._status_done)

    def _status_done(self, token: int, result: object, _error: str) -> None:
        if token == self._token and isinstance(result, dict):
            self._statuses.update(result)
            self._populate()

    # ------------------------------------------------------------ projects

    def request_shutdown(self) -> None:
        """Nonblocking: stop the project workspace's job (the shell's close path calls this)."""

        self.project_workspace.request_shutdown()

    def shutdown(self) -> None:
        """Final teardown: give a running project job a bounded moment to roll back or finish."""

        self.request_shutdown()
        self.project_workspace.jobs.wait(5.0)

    def _selected_saved_project_id(self) -> str:
        """The folder selected on the left ("" for All work / No folder)."""

        selected = self._selected_project
        return "" if selected in (ALL_WORK, NO_PROJECT) else str(selected)

    def _project_name(self, project_id: str) -> str:
        return next((project.name for project in self._projects if project.project_id == project_id), "")

    def _populate_projects(self) -> None:
        counts: dict[str, int] = {}
        for row in self._rows:
            key = row.project_id if self._project_name(row.project_id) else NO_PROJECT
            counts[key] = counts.get(key, 0) + 1
        self.project_list.blockSignals(True)
        self.project_list.clear()
        # The list rows follow these keys; the keys never become display text.
        self._project_keys = [ALL_WORK, NO_PROJECT, *(project.project_id for project in self._projects)]
        self.project_list.addItem(QListWidgetItem(f"All work ({len(self._rows)})"))
        self.project_list.addItem(QListWidgetItem(f"No folder ({counts.get(NO_PROJECT, 0)})"))
        for project in self._projects:
            item = QListWidgetItem(f"{project.name} ({counts.get(project.project_id, 0)})")
            item.setToolTip(project.name)
            self.project_list.addItem(item)
        if self._selected_project in self._project_keys:
            self.project_list.setCurrentRow(self._project_keys.index(self._selected_project))
        self.project_list.blockSignals(False)
        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        self.project_combo.addItem("No folder", NO_PROJECT)
        for project in self._projects:
            self.project_combo.addItem(project.name, project.project_id)
        self.project_combo.blockSignals(False)

    def _select_project(self, project_id: str) -> None:
        self._selected_project = project_id
        if project_id in self._project_keys:
            self.project_list.blockSignals(True)
            self.project_list.setCurrentRow(self._project_keys.index(project_id))
            self.project_list.blockSignals(False)
        self._populate()

    def _project_selected(self, _current: QListWidgetItem | None = None, _previous: object = None) -> None:
        row = self.project_list.currentRow()
        self._selected_project = self._project_keys[row] if 0 <= row < len(self._project_keys) else ALL_WORK
        self._populate()

    def _new_project(self) -> None:
        name, accepted = QInputDialog.getText(self, "New Folder", "Folder name:")
        if not accepted or not str(name or "").strip():
            return
        root = self.draft_root
        self._run(lambda: create_project(root, name), self._project_created)

    def _project_created(self, token: int, result: object, error: str) -> None:
        if isinstance(result, SavedWorkProject):
            self._selected_project = result.project_id
        self._action_done(token, result, error)

    def _rename_project(self) -> None:
        project_id = self._selected_project
        if project_id in (ALL_WORK, NO_PROJECT):
            return
        name, accepted = QInputDialog.getText(
            self, "Rename Folder", "Folder name:", text=self._project_name(project_id),
        )
        if not accepted or not str(name or "").strip():
            return
        root = self.draft_root
        self._run(lambda: rename_project(root, project_id, name), self._action_done)

    def _delete_project(self) -> None:
        project_id = self._selected_project
        if project_id in (ALL_WORK, NO_PROJECT):
            return
        answer = QMessageBox.question(
            self,
            "Delete Folder",
            f"Delete the folder {self._project_name(project_id)}?\n\n"
            "Its drafts and built mods are kept and move to No folder.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            root = self.draft_root
            self._selected_project = ALL_WORK
            self._run(lambda: delete_project(root, project_id), self._action_done)

    # ------------------------------------------------------------ the table

    def _row_in_selected_project(self, row: SavedWorkRow) -> bool:
        if self._selected_project == ALL_WORK:
            return True
        if self._selected_project == NO_PROJECT:
            return not self._project_name(row.project_id)
        return row.project_id == self._selected_project

    def _populate(self) -> None:
        selected_keys = {_row_key(row) for row in self._selected_rows()}
        wanted = self.filter_edit.text().strip().casefold()
        rows = tuple(row for row in self._rows if self._row_in_selected_project(row) and (
            not wanted
            or wanted in row.display_name.casefold()
            or any(wanted in path.replace("\\", "/").casefold() for path in row.game_files)
            or wanted in saved_work_game_file_text(row).casefold()
            or wanted in row.notes.casefold()))
        self._visible_rows = rows
        self.table.blockSignals(True)
        self.table.setSortingEnabled(False)
        # The date column sizes to its contents, measured once after the fill:
        # sized during it, each cell written over an earlier fill made Qt measure
        # the column over every row again (about 100 ms for 60 rows).
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            saved = time.strftime("%Y-%m-%d %H:%M", time.localtime(row.saved_at)) if row.saved_at else ""
            edit_pass = str(row.edit_pass) if row.edit_pass > 0 else "Unknown"
            cells = (
                (_SortItem(saved), float(row.saved_at)),
                (_SortItem(row.display_name), row.display_name.casefold()),
                (_SortItem(saved_work_game_file_text(row)), saved_work_game_file_text(row).casefold()),
                (_SortItem(saved_work_kind_text(row)), row.kind),
                (_SortItem(edit_pass), int(row.edit_pass)),
                (_SortItem(saved_work_status_text(self.status_code(row))), self.status_code(row)),
                (_SortItem(self._project_name(row.project_id)), self._project_name(row.project_id).casefold()),
            )
            for column, (item, key) in enumerate(cells):
                item.setData(_SORT_ROLE, key)
                item.setData(_ROW_KEY_ROLE, _row_key(row))
                self.table.setItem(index, column, item)
            cells[1][0].setToolTip(f"{row.display_name}\n\n{row.notes}" if row.notes else row.display_name)
            if row.is_item_package:
                cells[2][0].setToolTip(str(row.package_path or ""))
            else:
                label = game_file_label(row.game_files, package=row.source_package, max_chars=1 << 16,
                                        more_template=_more_template())
                cells[2][0].setToolTip(label.tooltip or row.source_archive_path)
                if label.paths:
                    cells[2][0].setData(_GAME_FILES_ROLE, label.paths)
            cells[5][0].setToolTip(cells[5][0].text())
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSortingEnabled(True)
        self.table.clearSelection()
        # selectRow would replace the selection in extended mode; add each row.
        model = self.table.selectionModel()
        flags = model.SelectionFlag.Select | model.SelectionFlag.Rows
        for index in range(self.table.rowCount()):
            if self.table.item(index, 0).data(_ROW_KEY_ROLE) in selected_keys:
                model.select(self.table.model().index(index, 0), flags)
        self.table.blockSignals(False)
        # The date column sizes to its contents after this pass.
        QTimer.singleShot(0, self, self._fit_columns)
        self.empty_label.setText("")
        self.empty_label.setVisible(False)
        if self._rows and not rows:
            self.empty_state.set_state(SAVED_WORK_NO_MATCH_TEXT, SAVED_WORK_SHOW_ALL_TEXT, run=self._show_all_work)
        elif not self._rows:
            self.empty_state.set_state(SAVED_WORK_EMPTY_TEXT, "", OPEN_BROWSE_COMMAND)
        self.table_switch.set_empty(not rows)
        # Nothing to show details of: the details panel's controls would all be disabled.
        # Hide the scroll area, not the panel inside it, so the panel keeps sizing itself.
        details = getattr(self, "details_scroll", None)
        if details is not None and details.isVisibleTo(self) != bool(rows):
            details.setVisible(bool(rows))
            if rows:
                self._sync_details_width()
        self._selection_changed()

    def _show_all_work(self) -> None:
        self.filter_edit.clear()
        self._select_project(ALL_WORK)

    def _selected_rows(self) -> list[SavedWorkRow]:
        model = self.table.selectionModel()
        if model is None:
            return []
        by_key = {_row_key(row): row for row in self._visible_rows}
        keys = []
        for index in sorted(model.selectedRows(), key=lambda item: item.row()):
            item = self.table.item(index.row(), 0)
            key = item.data(_ROW_KEY_ROLE) if item is not None else None
            if key in by_key and key not in keys:
                keys.append(key)
        return [by_key[key] for key in keys]

    def _selected_row(self) -> SavedWorkRow | None:
        rows = self._selected_rows()
        return rows[0] if rows else None

    def select_row(self, row: SavedWorkRow) -> None:
        for index in range(self.table.rowCount()):
            if self.table.item(index, 0).data(_ROW_KEY_ROLE) == _row_key(row):
                self.table.selectRow(index)
                return

    def _row_is_open(self, row: SavedWorkRow) -> bool:
        try:
            active = self.active_draft_manifest()
        except RuntimeError:
            active = None
        return bool(active is not None and row.manifest_path is not None
                    and Path(active).resolve() == Path(row.manifest_path).resolve())

    def _selection_changed(self) -> None:
        row = self._selected_row()
        key = _row_key(row) if row is not None else ""
        if key != self._detail_key:
            self._detail_key = key
            self.name_edit.setText(row.display_name if row is not None else "")
            # Show a long name from its start.
            self.name_edit.setCursorPosition(0)
            self.notes_edit.setPlainText(row.notes if row is not None else "")
            index = self.project_combo.findData(row.project_id if row is not None and
                                                self._project_name(row.project_id) else NO_PROJECT)
            self.project_combo.setCurrentIndex(max(0, index))
        files = row.game_files if row is not None and not row.is_item_package else ()
        self.game_files_list.clear()
        for path in files if len(files) > 1 else ():
            self.game_files_list.addItem(path)
            self.game_files_list.item(self.game_files_list.count() - 1).setToolTip(path)
        self.game_files_list.setVisible(len(files) > 1)
        if row is not None:
            self.game_file_value.setText(saved_work_game_file_text(row))
            self.kind_value.setText(saved_work_kind_text(row))
            self.edit_pass_value.setText(str(row.edit_pass) if row.edit_pass > 0 else "Unknown")
            self.status_value.setText(saved_work_status_text(self.status_code(row)))
            self.folder_value.setText(str(row.package_path if row.is_item_package else row.folder))
        else:
            for label in (self.game_file_value, self.kind_value, self.edit_pass_value,
                          self.status_value, self.folder_value):
                label.setText("")
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        rows = self._selected_rows()
        row = rows[0] if rows else None
        single = len(rows) == 1
        for widget in (self.name_edit, self.project_combo, self.notes_edit, self.save_details_button,
                       self.continue_button, self.open_folder_button):
            widget.setEnabled(single)
        self.move_button.setEnabled(bool(rows))
        reason = self.combine_reason()
        self.combine_button.setEnabled(not reason)
        self.combine_button.setToolTip(
            reason or "Write the selected built mods into one new mod. The selected mods are kept as they are."
        )
        self.duplicate_button.setEnabled(single and row is not None and not row.is_built_mod
                                         and not row.is_item_package)
        self.delete_button.setEnabled(single)
        if row is not None and row.is_item_package:
            self.delete_button.setText("Remove from List...")
            self.delete_button.setToolTip("Remove this item package from the list. The .cdmw file is kept.")
        elif row is not None and row.is_built_mod:
            self.delete_button.setText("Remove from List...")
            self.delete_button.setToolTip("Remove this mod from the list. The mod folder and its files are kept.")
        else:
            self.delete_button.setText("Delete...")
            self.delete_button.setToolTip("Delete this draft from your computer.")
        if single and row is not None and row.kind == KIND_DRAFT and self._row_is_open(row):
            self.delete_button.setEnabled(False)
            self.delete_button.setToolTip("This draft is open in Mesh Editor. Close it first.")
        if single and row is not None:
            self.open_folder_button.setEnabled(row.folder.is_dir())
        project_chosen = self._selected_project not in (ALL_WORK, NO_PROJECT)
        self.rename_project_button.setEnabled(project_chosen)
        self.delete_project_button.setEnabled(project_chosen)

    # ------------------------------------------------------------ actions

    def _show_row_menu(self, position: QPoint) -> None:
        """The details card's buttons, on the row under the cursor."""

        if self.table.itemAt(position) is None:
            return
        menu = QMenu(self.table)
        menu.setToolTipsVisible(True)
        for button in (self.continue_button, self.open_folder_button, self.duplicate_button,
                       self.move_button, self.combine_button, self.delete_button):
            if button.isEnabled():
                action = menu.addAction(button.text())
                action.setToolTip(button.toolTip())
                action.triggered.connect(lambda _checked=False, button=button: button.click())
        if menu.actions():
            menu.exec(self.table.viewport().mapToGlobal(position))
        menu.deleteLater()

    def _pick_rows_for_project(self, title: str) -> tuple[SavedWorkRow, ...]:
        """Ask which saved work goes into the project; the rows selected under Saved work start ticked."""

        from cdmw.ui.saved_work.saved_work_picker import SavedWorkPicker

        rows = [(row, f"{row.display_name}  ({saved_work_kind_text(row)}, {saved_work_game_file_text(row)})")
                for row in self._rows]
        if not rows:
            QMessageBox.information(self, title, SAVED_WORK_EMPTY_TEXT)
            return ()
        picker = SavedWorkPicker(title, rows, ticked=self._selected_rows(), parent=self)
        try:
            return picker.chosen() if picker.exec() == QDialog.DialogCode.Accepted else ()
        finally:
            picker.deleteLater()

    def _save_details(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        name = self.name_edit.text()
        notes = self.notes_edit.toPlainText()
        project_id = str(self.project_combo.currentData() or NO_PROJECT)
        root = self.draft_root
        self._detail_key = ""
        self._run(lambda: update_saved_work_details(root, row, name=name, notes=notes, project_id=project_id),
                  self._action_done)

    def _continue_selected(self) -> None:
        row = self._selected_row()
        if row is not None:
            self.continue_requested.emit(row)

    def _open_selected_folder(self) -> None:
        row = self._selected_row()
        if row is not None and row.folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(row.folder)))

    def _duplicate_selected(self) -> None:
        row = self._selected_row()
        if row is None or row.is_built_mod:
            return
        name, accepted = QInputDialog.getText(
            self, "Duplicate Draft", "Name of the copy:", text=f"{row.display_name} copy",
        )
        if not accepted or not str(name or "").strip():
            return
        root = self.draft_root
        self._run(lambda: duplicate_saved_draft(root, row, name), self._action_done)

    def combine_reason(self) -> str:
        """Why Combine into One Mod cannot run for the selection; empty when it can."""

        flow = getattr(self, "combine_flow", None)
        return combine_reason(self._selected_rows(), busy=bool(flow is not None and flow.busy))

    def _combine_selected(self) -> None:
        if not self.combine_reason():
            self.combine_flow.start(self._selected_rows())

    def _combine_finished(self, result: object) -> None:
        record = getattr(result, "record", None)
        if not isinstance(record, dict):
            return
        self._select_after_refresh = str(record.get("id") or "")
        self.refresh()

    def _move_selected(self) -> None:
        rows: Sequence[SavedWorkRow] = tuple(self._selected_rows())
        if not rows:
            return
        choices = ["No folder", *(project.name for project in self._projects)]
        choice, accepted = QInputDialog.getItem(self, "Move to Folder", "Folder:", choices, 0, False)
        if not accepted:
            return
        index = choices.index(choice) if choice in choices else 0
        project_id = NO_PROJECT if index == 0 else self._projects[index - 1].project_id
        root = self.draft_root
        self._run(lambda: assign_project(root, rows, project_id), self._action_done)

    def _delete_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        root = self.draft_root
        if row.is_item_package:
            answer = QMessageBox.question(
                self,
                "Remove from List",
                f"Remove {row.display_name} from this list?\n\n"
                f"The item package is kept:\n{row.package_path}\n\n"
                "Its saved Create New Item settings are removed from CDMW.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._run(lambda: remove_built_mod_from_list(root, row), self._action_done)
            return
        if row.is_built_mod:
            answer = QMessageBox.question(
                self,
                "Remove from List",
                f"Remove {row.display_name} from this list?\n\n"
                f"The mod folder is kept:\n{row.folder}\n\n"
                "Its saved editing state is removed from CDMW. Use Open Folder if you want to delete the mod's files yourself.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self._run(lambda: remove_built_mod_from_list(root, row), self._action_done)
            return
        if self._row_is_open(row):
            return
        answer = QMessageBox.question(
            self,
            "Delete Draft",
            f"Delete the draft {row.display_name}?\n\n"
            "Its saved editing state is removed from this computer. Built mods are not affected.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._run(lambda: delete_saved_draft(root, row), self._action_done)

    def _add_mod_folder(self, *, run_picker: Callable[[QDialog], int] | None = None) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Add a Mod Folder", "")
        if not folder:
            return
        root = self.draft_root
        project_id = self._selected_project if self._selected_project != ALL_WORK else NO_PROJECT

        def choices_done(_token: int, choices: object, error: str) -> None:
            if error:
                self._action_done(_token, None, error)
                return
            models = None
            if choices and choices[0]:
                # An extracted game folder: ask which of its models to list.
                from cdmw.ui.mesh_editor.folder_model_picker import FolderModelPicker

                paths, shaders = choices
                picker = FolderModelPicker(tuple(paths), self, shaders=shaders)
                try:
                    if (run_picker(picker) if run_picker is not None else picker.exec()) != QDialog.DialogCode.Accepted:
                        return
                    models = picker.selected_paths()
                finally:
                    picker.deleteLater()
            self._run(lambda: add_built_mod_folder(root, folder, project_id=project_id, model_paths=models),
                      self._action_done)

        def choices() -> tuple[list[str], dict[str, tuple[str, ...]]]:
            paths = folder_model_choices(folder)
            return paths, folder_model_shaders(folder, paths)

        self._run(choices, choices_done)

    def _add_item_package(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Add an Item Package", "", "Item package (*.cdmw *.cditem)")
        if not path:
            return
        root = self.draft_root
        project_id = self._selected_project if self._selected_project != ALL_WORK else NO_PROJECT
        self._run(lambda: add_item_package_file(root, path, project_id=project_id), self._action_done)


__all__ = ["SavedWorkPage", "saved_work_game_file_text", "saved_work_kind_text", "saved_work_status_text"]
