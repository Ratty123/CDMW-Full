"""Translation Studio: retranslate the game, one searchable line at a time.

`.paloc` has been readable and writable for a while, but there was no way to reach it
from the app, so the one format where an edit provably cannot corrupt anything was also
the one nobody could use. This is that missing half.

What the shape of the data dictates:

**Search first, browse never.** 187,521 lines is not a list anyone scrolls. The window
opens on a search box, and the table is a virtualised model so filtering 187,521 rows
stays instant.

**A reference language beside the working one.** Translating from English into Polish
means reading the English; proofreading a fan translation means reading the Korean
original. One key-to-text mapping is enough for that, and far cheaper than a second
editable table.

**Edits are visible and cheap to undo.** A pass touches a handful of lines, so edited
rows are highlighted, "Edited only" isolates them, and both a single-row revert and a
whole-pass reset are one click. The shipped text stays in the tooltip.

**Translations can be produced, not only edited.** The panel could always rewrite a line
by hand, which is the wrong tool for 187,521 of them. "Translate with AI" sends the lines
you have filtered to a model on your own API key, checks the markup in every reply, and
writes the ones that came back intact into the same edit map as a hand edit -- so the
result is reviewable, revertable and exported by the same button.

Loading reads straight from the archives on a worker, because a language table is 16-25
MB and the UI thread must not stall on it. Listing the languages runs there too: the
sweep behind it is seconds long the first time on a given install (see
`language_index.py`), and it used to run inside this constructor.
"""

from __future__ import annotations

import re
import threading
from dataclasses import replace
from pathlib import Path
from typing import Mapping, Optional

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.game_languages import game_language_name
from cdmw.ui.mesh_editor.elided_label import ElidedLabel
from cdmw.ui.next_step import highlight_next_step
from cdmw.ui.list_columns import ListColumns
from cdmw.ui.page_header import GAP, NoteLabel, header_bar, new_panel, page_layout, page_title

from .catalogue import (
    TranslationCatalogue,
    attach_reference,
    available_languages,
    export_packages,
    language_of,
    load_catalogue,
    previous_translation,
    read_language_tables,
)
from .drafts import Restored, latest_draft, restore_draft, save_draft
from .table_model import CATEGORY, KEY, REFERENCE, TEXT, TranslationTableModel
from .language_index import PALOC_DIR

_NONE = "(none)"
HINT_TEXT = "Double-click a text to change it."
#: The editing area's empty states (P11 step 6).
TRANSLATIONS_NO_GAME_TEXT = "Choose your game folder to see its translations, or open a .paloc file above."
TRANSLATIONS_CHOOSE_GAME_TEXT = "Choose Game Folder"
TRANSLATIONS_LOAD_TEXT = "Pick a language above and load it to see and edit its lines."
TRANSLATIONS_NO_LANGUAGES_TEXT = "No game languages were found. Check the game folder in Settings > Paths."
#: Cap the rows a search returns. Nobody reads 90,000 hits, and building that view
#: costs more than the search itself.
_MAX_HITS = 5000
#: Other mod managers are not updated for the October 2026 DLC, so packages are written
#: for DMM only, as Placement Studio does.
_PACKAGE_MANAGERS = ("DMM",)

#: Worker threads outlive the widget that started them, deliberately. A `QThread` parented
#: to the tab is destroyed with it, and destroying a running one is an access violation.
#: The process-scoped retainer releases them only after nonblocking `wait(0)` proves native
#: teardown, even when the tab that started the work has already gone away.
_LIVE_THREADS: dict[QThread, QObject] = {}
_THREAD_RETAINER: Optional["_TranslationThreadRetainer"] = None


class _TranslationThreadRetainer(QObject):
    """Retain detached translation workers through native QThread teardown."""

    def watch(self, thread: QThread, worker: QObject) -> None:
        _LIVE_THREADS[thread] = worker
        thread.finished.connect(self._thread_finished, Qt.ConnectionType.QueuedConnection)

    @Slot()
    def _thread_finished(self) -> None:
        thread = self.sender()
        if isinstance(thread, QThread):
            self._retire(thread)

    def _retire(self, thread: QThread) -> None:
        try:
            stopped = thread.wait(0)
        except RuntimeError:
            stopped = True
        if not stopped:
            QTimer.singleShot(1, lambda thread=thread: self._retire(thread))
            return
        worker = _LIVE_THREADS.pop(thread, None)
        if worker is not None:
            worker.deleteLater()
        thread.deleteLater()


def _translation_thread_retainer() -> _TranslationThreadRetainer:
    global _THREAD_RETAINER
    if _THREAD_RETAINER is None:
        _THREAD_RETAINER = _TranslationThreadRetainer(QApplication.instance())
    return _THREAD_RETAINER


def _run_detached(thread: QThread, worker: QObject, *, on_done, done_signal=None) -> None:
    owner_thread = thread.thread()

    def return_worker_to_owner_thread(*_args: object) -> None:
        current_thread = QThread.currentThread()
        if worker.thread() is current_thread:
            worker.moveToThread(owner_thread)
        current_thread.quit()

    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    done = done_signal if done_signal is not None else worker.done
    done.connect(on_done, Qt.ConnectionType.QueuedConnection)
    done.connect(return_worker_to_owner_thread, Qt.ConnectionType.DirectConnection)
    _translation_thread_retainer().watch(thread, worker)
    thread.start(QThread.Priority.LowPriority)


class _LanguageWorker(QObject):
    """Lists the archives' languages off the UI thread.

    Cold, this walks all 33 package tables and takes seconds; warm, it is a `stat` each.
    It ran in the tab's constructor before, which is what made opening the tab lag.
    """

    done = Signal(object, str)
    #: `(done, total)` package tables swept, driving the progress bar on a cold run.
    progress = Signal(int, int)

    def __init__(self, game_root: Optional[str]) -> None:
        super().__init__()
        self._game_root = game_root

    def run(self) -> None:
        thread = QThread.currentThread()
        if thread.isInterruptionRequested():
            self.done.emit(None, "")
            return

        def emit_progress(finished: int, total: int) -> None:
            if thread.isInterruptionRequested():
                raise InterruptedError
            self.progress.emit(finished, total)

        try:
            root = Path(self._game_root) if self._game_root else None
            languages = available_languages(root, on_progress=emit_progress)
        except InterruptedError:
            self.done.emit(None, "")
            return
        except Exception as error:  # noqa: BLE001 - report, never take the window down
            self.done.emit(None, str(error))
            return
        self.done.emit(tuple(languages), "")


class _LoadWorker(QObject):
    """Reads *and parses* a language table off the UI thread.

    The read was always here, but parsing 187,521 entries -- twice, with a
    reference language -- ran in the loaded handler on the UI thread, and that
    is what froze the window for the seconds a load takes. The catalogue is
    plain Python data, so building it here and handing it over is safe.
    """

    done = Signal(object, str)

    def __init__(
        self, language: str, reference: str, game_root: Optional[str] = None,
        *, file_path: str = "", file_game_path: str = "", draft_folder: Optional[Path] = None,
    ) -> None:
        super().__init__()
        self._draft_folder = draft_folder
        self.restored = Restored()
        self._language = language
        self._reference = reference
        self._game_root = game_root
        self.file_path = file_path
        self.file_game_path = file_game_path

    def run(self) -> None:
        thread = QThread.currentThread()
        if thread.isInterruptionRequested():
            self.done.emit(None, "")
            return
        root = Path(self._game_root) if self._game_root else None
        try:
            data = Path(self.file_path).read_bytes() if self.file_path else read_language_tables(
                self._language, root, is_cancelled=thread.isInterruptionRequested,
            )
            if self.file_path and self.file_game_path:
                data = {self.file_game_path: data}
            if thread.isInterruptionRequested():
                self.done.emit(None, "")
                return
            catalogue = load_catalogue(data, self._language)
            catalogue.search_index()
            catalogue.categories()
            if self._draft_folder is not None:
                self.restored = restore_draft(self._draft_folder, catalogue, self.file_path)
            if thread.isInterruptionRequested():
                self.done.emit(None, "")
                return
            if self._reference:
                attach_reference(catalogue, read_language_tables(
                    self._reference, root, is_cancelled=thread.isInterruptionRequested,
                ), self._reference)
        except InterruptedError:
            self.done.emit(None, "")
            return
        except Exception as error:  # noqa: BLE001 - report, never take the window down
            self.done.emit(None, str(error))
            return
        self.done.emit(catalogue, "")


class _ExportWorker(QObject):
    done = Signal(object, str)

    def __init__(self, catalogue, out_root, name, author, approved_previous=None):
        super().__init__()
        self.approved_previous = approved_previous
        self.catalogue = replace(catalogue, edits=dict(catalogue.edits))
        self.out_root, self.name, self.author = out_root, name, author

    def run(self):
        try:
            results = export_packages(
                self.catalogue, out_root=self.out_root, name=self.name, author=self.author,
                managers=_PACKAGE_MANAGERS, is_cancelled=QThread.currentThread().isInterruptionRequested,
                approved_previous=self.approved_previous,
            )
        except Exception as error:
            self.done.emit(None, str(error))
        else:
            self.done.emit(results, "")


class TranslationStudioTab(QWidget):
    """Search, retranslate and export the game's string tables."""

    #: Why the changed lines could not be saved, or "" when they were.
    _draft_saved = Signal(str)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        settings=None,
        window=None,
        draft_folder: Optional[Path] = None,
    ) -> None:
        super().__init__(parent)
        #: Where changed lines are kept between sessions; without it they last until the tab closes.
        self._draft_folder = draft_folder
        self._draft_source = ""
        self._draft_revision = 0
        self._draft_number = 0
        self._draft_lock = threading.Lock()
        self._draft_saved.connect(self._on_draft_saved)
        self._draft_timer = QTimer(self)
        self._draft_timer.setSingleShot(True)
        self._draft_timer.setInterval(1500)
        self._draft_timer.timeout.connect(self._save_draft_in_background)
        self._catalogue: Optional[TranslationCatalogue] = None
        self._thread: Optional[QThread] = None
        self._worker: Optional[_LoadWorker] = None
        self._language_thread: Optional[QThread] = None
        self._language_worker: Optional[_LanguageWorker] = None
        self._export_thread: Optional[QThread] = None
        self._export_worker: Optional[_ExportWorker] = None
        self._settings = settings
        self._window = window
        self._shutdown_requested = False
        self._language_refresh_pending = False
        self._archive_load_invalidated = False
        self._pending_focus: Optional[tuple[str, str]] = None
        self._archive_root = self._game_root()
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(250)
        self._refresh_timer.timeout.connect(self._populate_languages)
        self._edit_refresh_timer = QTimer(self)
        self._edit_refresh_timer.setSingleShot(True)
        self._edit_refresh_timer.timeout.connect(self._refresh_view)
        self._build_ui()
        edit = self._archive_root_edit()
        if edit is not None:
            edit.textChanged.connect(self._on_game_root_changed)
        self._populate_languages()

    # ------------------------------------------------------------------ widgets

    def _build_ui(self) -> None:
        outer = page_layout(self)

        header, row = header_bar("TranslationHeader")
        row.addWidget(page_title("Edit Translations"))
        row.addWidget(QLabel("Language"))
        self.language_box = QComboBox()
        self.language_box.setMinimumContentsLength(10)
        row.addWidget(self.language_box)
        row.addWidget(QLabel("Show alongside"))
        self.reference_box = QComboBox()
        self.reference_box.setMinimumContentsLength(10)
        row.addWidget(self.reference_box)
        self.load_button = QPushButton("Load")
        self.load_button.clicked.connect(self._on_load)
        row.addWidget(self.load_button)
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(120)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setVisible(False)
        row.addWidget(self.progress_bar)
        self.status_label = ElidedLabel()
        self.status_label.setObjectName("HintLabel")
        self.status_label.setText("Pick a language and load it.")
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self.status_label, 1)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self._populate_languages)
        row.addWidget(self.refresh_button)
        self.open_file_button = QPushButton("Open File…")
        self.open_file_button.setToolTip("Open a language table (.paloc) from a folder on this PC.")
        self.open_file_button.clicked.connect(self._on_open_file)
        row.addWidget(self.open_file_button)
        outer.addWidget(header)
        # Where the list of languages came from; shown while it loads and when it could not be read.
        self.archive_label = QLabel()
        self.archive_label.setObjectName("HintLabel")
        self.archive_label.setWordWrap(True)
        self.archive_label.setVisible(False)
        outer.addWidget(self.archive_label)

        # P11 step 6: everything below works on a loaded table. Until one is loaded the
        # area gives its place to an empty state that says what to do next.
        from cdmw.ui.empty_states import ActionEmptyState, EmptyStateSwitch

        self.editor_area = QWidget()
        area = QVBoxLayout(self.editor_area)
        area.setContentsMargins(0, 0, 0, 0)
        area.setSpacing(8)
        self.empty_state = ActionEmptyState(TRANSLATIONS_LOAD_TEXT, "Load", run=self._on_load,
                                            reason=self._load_reason)
        self.editor_switch = EmptyStateSwitch(self.editor_area, self.empty_state)
        outer.addWidget(self.editor_switch, 1)

        lines, lines_layout = new_panel()
        area.addWidget(lines, 1)
        search = QHBoxLayout()
        search.setSpacing(GAP)
        search.addWidget(QLabel("Find"))
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Text or key, e.g. Greymane or questdialog_main")
        self.search_box.setClearButtonEnabled(True)
        self._search_interactive = False
        self._search_debounce_timer = QTimer(self)
        self._search_debounce_timer.setSingleShot(True)
        self._search_debounce_timer.setInterval(150)
        self._search_debounce_timer.timeout.connect(self._refresh_view)
        self.search_box.textEdited.connect(self._on_search_text_edited)
        self.search_box.textChanged.connect(self._on_search_text_changed)
        self.search_box.returnPressed.connect(self._flush_search_debounce)
        self.search_box.setEnabled(False)
        search.addWidget(self.search_box, 2)
        search.addWidget(QLabel("Group"))
        self.category_box = QComboBox()
        self.category_box.setMinimumContentsLength(14)
        self.category_box.currentIndexChanged.connect(self._refresh_view_immediate)
        self.category_box.setEnabled(False)
        search.addWidget(self.category_box, 1)
        self.edited_only = QCheckBox("Edited only")
        self.edited_only.toggled.connect(self._refresh_view_immediate)
        self.edited_only.setEnabled(False)
        search.addWidget(self.edited_only)
        self.hits_label = QLabel("")
        self.hits_label.setObjectName("HintLabel")
        search.addWidget(self.hits_label)
        lines_layout.addLayout(search)

        self.model = TranslationTableModel()
        self.model.dataChanged.connect(self._on_table_changed)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(False)
        self.columns = ListColumns(self.table, "translation_lines", (TEXT, REFERENCE, KEY, CATEGORY),
                                   least={TEXT: 40, REFERENCE: 30, KEY: 24}, spare=(TEXT, REFERENCE),
                                   also_empty=(REFERENCE,))
        # A second language only takes room once one is loaded beside the first.
        self.table.setColumnHidden(REFERENCE, True)
        self.columns.leave_out((REFERENCE,))
        self.table.selectionModel().selectionChanged.connect(self._on_selection)
        lines_layout.addWidget(self.table, 1)

        actions = QHBoxLayout()
        actions.setSpacing(GAP)
        self.revert_button = QPushButton("Revert line")
        self.revert_button.setToolTip("Restore the selected line from the loaded table.")
        self.revert_button.clicked.connect(self._on_revert)
        self.revert_button.setEnabled(False)
        actions.addWidget(self.revert_button)
        self.reset_button = QPushButton("Reset all")
        self.reset_button.clicked.connect(self._on_reset)
        self.reset_button.setEnabled(False)
        actions.addWidget(self.reset_button)
        self.ai_button = QPushButton("Translate with AI...")
        self.ai_button.setToolTip(
            "Send the lines you have filtered to a translation model on your own API key."
        )
        self.ai_button.clicked.connect(self._on_ai_translate)
        self.ai_button.setEnabled(False)
        actions.addWidget(self.ai_button)
        self.ai_settings_button = QPushButton("AI settings...")
        self.ai_settings_button.setToolTip("Choose a provider and paste an API key.")
        self.ai_settings_button.clicked.connect(self._on_ai_settings)
        actions.addWidget(self.ai_settings_button)
        self.hint_label = QLabel(HINT_TEXT)
        self.hint_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.hint_label.setObjectName("HintLabel")
        self.hint_label.setWordWrap(True)
        actions.addWidget(self.hint_label, 1)
        lines_layout.addLayout(actions)

        area.addWidget(self._build_export())
        self._sync_empty_state()

    def _build_export(self) -> QWidget:
        box, layout = new_panel()
        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        title = QLabel("Export as a mod")
        title.setObjectName("FlatSectionTitle")
        top_row.addWidget(title)
        self.pending_label = QLabel("Nothing changed yet.")
        self.pending_label.setObjectName("HintLabel")
        self.pending_label.setWordWrap(True)
        top_row.addWidget(self.pending_label, 1)
        layout.addLayout(top_row)
        # Nothing to name or build before a line has changed.
        self.export_fields = QWidget()
        row = QHBoxLayout(self.export_fields)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(GAP)
        row.addWidget(QLabel("Mod name"))
        self.mod_name = QLineEdit("Translation tweak")
        row.addWidget(self.mod_name, 2)
        row.addWidget(QLabel("Author"))
        self.mod_author = QLineEdit()
        row.addWidget(self.mod_author, 1)
        self.export_button = QPushButton("Build Mod…")
        self.export_button.setProperty("primaryAction", True)
        self.export_button.setToolTip("Save the changed lines as a mod folder for DMM.")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self._on_export_clicked)
        row.addWidget(self.export_button)
        layout.addWidget(self.export_fields)
        self.export_note = NoteLabel()
        layout.addWidget(self.export_note)
        return box

    # ------------------------------------------------------------------ loading

    def _archive_root_edit(self):
        archive = getattr(self._window, "archive", self._window)
        return getattr(archive, "archive_package_root_edit", None)

    def _game_root(self) -> str:
        """Prefer the live archive workspace, including an explicitly cleared path."""

        edit = self._archive_root_edit()
        if edit is not None:
            try:
                return str(edit.text() or "").strip()
            except Exception:  # noqa: BLE001 - a widget torn down mid-teardown
                pass
        settings = self._settings
        getter = getattr(settings, "value", None) if settings is not None else None
        if callable(getter):
            return str(getter("archive/package_root", "") or "").strip()
        return ""

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._on_game_root_changed()

    def _on_game_root_changed(self, *_args) -> None:
        root = self._game_root()
        if self._shutdown_requested or root == self._archive_root:
            return
        self._archive_root = root
        self._language_refresh_pending = True
        self.language_box.clear()
        self.reference_box.clear()
        self.load_button.setEnabled(False)
        self._update_archive_label()
        if self._language_thread is not None:
            self._language_thread.requestInterruption()
        if self._thread is not None and self._worker is not None and not self._worker.file_path:
            self._archive_load_invalidated = True
            self._thread.requestInterruption()
        self._refresh_timer.start()

    def _update_archive_label(self) -> None:
        root = self._game_root()
        self._say_source(f"Game archives: {root}" if root else "Game archives: not configured")

    def _say_source(self, text: str, *, shown: bool = False) -> None:
        """Where the languages came from: on the page only while it matters, else beside the list as a tooltip."""

        self.archive_label.setText(text)
        self.archive_label.setVisible(shown)
        self.language_box.setToolTip(text)

    def _populate_languages(self) -> None:
        """List languages on a worker; even warm cache validation performs filesystem I/O."""

        if self._shutdown_requested:
            return
        self._refresh_timer.stop()
        if self._language_thread is not None:
            self._language_refresh_pending = True
            self._language_thread.requestInterruption()
            return
        self._language_refresh_pending = False
        root = self._game_root()
        self._archive_root = root
        self._update_archive_label()
        self.language_box.clear()
        self.reference_box.clear()
        self.load_button.setEnabled(False)
        if self._thread is None:
            self.progress_bar.setVisible(False)
        if not root:
            self._say_source("Set the game path in Settings > Paths, or open a .paloc file.")
            self._sync_empty_state()
            return
        self._say_source(f"Loading archive catalogue: {root}", shown=True)
        if self._thread is None:
            self._show_busy_progress()
        self._language_thread = QThread()
        self._language_worker = _LanguageWorker(root)
        self._language_worker.progress.connect(self._on_language_progress)
        self._language_thread.finished.connect(
            self._on_worker_thread_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        _run_detached(self._language_thread, self._language_worker, on_done=self._on_languages)

    def _show_busy_progress(self) -> None:
        """An indeterminate bar until someone reports real counts."""

        self.progress_bar.setRange(0, 0)
        self.progress_bar.setVisible(True)

    def _on_language_progress(self, finished: int, total: int) -> None:
        sender = self.sender()
        if self._shutdown_requested or self._language_refresh_pending or (
            sender is not None and sender is not self._language_worker
        ):
            return
        if self._thread is not None:
            return
        self.progress_bar.setVisible(True)
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(finished)

    def _on_languages(self, languages, error: str) -> None:
        sender = self.sender()
        if self._shutdown_requested or self._language_refresh_pending or (
            sender is not None and sender is not self._language_worker
        ):
            return
        if self._thread is None:
            self.progress_bar.setVisible(False)
        if error or languages is None:
            self._say_source(f"Could not list languages: {error}", shown=True)
            QTimer.singleShot(0, self, self._sync_empty_state)
            return
        languages = tuple(languages)
        self.language_box.clear()
        self.reference_box.clear()
        if not languages:
            self._say_source(f"No string tables found in: {self._game_root()}", shown=True)
            QTimer.singleShot(0, self, self._sync_empty_state)
            return
        for code in languages:
            self.language_box.addItem(game_language_name(code), code)
        self._sync_empty_state()
        self.reference_box.addItem(_NONE, "")
        for code in languages:
            self.reference_box.addItem(game_language_name(code), code)
        if "eng" in languages:
            self.language_box.setCurrentIndex(languages.index("eng"))
        self._update_load_controls()
        self._say_source(f"{len(languages)} languages available in: {self._game_root()}")
        self._offer_latest_draft(languages)
        if self._pending_focus is not None:
            lang, key = self._pending_focus
            QTimer.singleShot(0, self, lambda lang=lang, key=key: self.focus_entry(lang, key))

    def focus_entry(self, language: str, key: str) -> bool:
        """Load ``language`` (if needed), filter to ``key``, select its exact row, and scroll to it."""

        target_key = str(key or "").strip()
        target_lang = str(language or "").strip()
        if not target_key:
            return False
        self._pending_focus = (target_lang, target_key)
        if self._catalogue is not None and (
            not target_lang or self._catalogue.language.casefold() == target_lang.casefold()
        ):
            self._apply_pending_focus()
            return True
        if self.language_box.count() == 0:
            # Wait for `_on_languages` to finish and re-enter `focus_entry`.
            return True
        if target_lang:
            for idx in range(self.language_box.count()):
                if str(self.language_box.itemData(idx)).casefold() == target_lang.casefold():
                    self.language_box.setCurrentIndex(idx)
                    break
        if self._thread is None and self._game_root():
            self._on_load()
        return True

    def _apply_pending_focus(self) -> None:
        if self._pending_focus is None or self._catalogue is None:
            return
        _lang, key = self._pending_focus
        self._pending_focus = None
        self.edited_only.blockSignals(True)
        self.edited_only.setChecked(False)
        self.edited_only.blockSignals(False)
        self.category_box.blockSignals(True)
        if self.category_box.count() > 0:
            self.category_box.setCurrentIndex(0)
        self.category_box.blockSignals(False)
        self.search_box.blockSignals(True)
        self.search_box.setText(key)
        self.search_box.blockSignals(False)
        self._refresh_view()
        row_count = self.model.rowCount()
        target_row = 0 if row_count > 0 else -1
        for row in range(row_count):
            entry_idx = self.model.entry_index(row)
            if self._catalogue.row(entry_idx).key.casefold() == key.casefold():
                target_row = row
                break
        if target_row >= 0:
            self.table.selectRow(target_row)
            self.table.scrollTo(self.model.index(target_row, 0))
            self.table.setFocus()
            self.status_label.setText(f"Showing {key} in {game_language_name(self._catalogue.language)}.")

    # ------------------------------------------------------------------ drafts

    def _offer_latest_draft(self, languages) -> None:
        if self._draft_folder is None or self._catalogue is not None:
            return
        latest = latest_draft(self._draft_folder)
        if latest is not None and latest[0] in languages:
            language, lines = latest
            self.language_box.setCurrentIndex(languages.index(language))
            self.status_label.setText(f"Load {game_language_name(language)} to continue with your {lines:,} changed line(s).")

    def _note_draft(self) -> None:
        """Save the changed lines soon after the last look found new ones."""

        catalogue = self._catalogue
        if self._draft_folder is not None and catalogue is not None and catalogue.revision != self._draft_revision:
            # Not restarted by the next change, so a long AI run is saved while it goes on.
            if not self._draft_timer.isActive():
                self._draft_timer.start()

    def _draft_job(self):
        catalogue = self._catalogue
        if self._draft_folder is None or catalogue is None or catalogue.revision == self._draft_revision:
            return None
        self._draft_revision = catalogue.revision
        self._draft_number += 1
        number, folder, source = self._draft_number, self._draft_folder, self._draft_source
        edits = dict(catalogue.edits)

        def write() -> str:
            with self._draft_lock:
                if number != self._draft_number:
                    return ""  # a newer state is on its way; an older one must not land after it
                try:
                    save_draft(folder, catalogue, edits, source)
                except OSError as error:
                    return str(error)
            return ""

        return write

    def _save_draft_in_background(self) -> None:
        job = self._draft_job()
        if job is None:
            return

        def work() -> None:
            error = job()
            try:
                self._draft_saved.emit(error)
            except RuntimeError:  # the tab closed meanwhile
                pass

        threading.Thread(target=work, name="cdmw-translation-draft", daemon=True).start()

    def _save_draft_now(self) -> bool:
        self._draft_timer.stop()
        job = self._draft_job()
        error = job() if job is not None else ""
        if error:
            self._on_draft_saved(error)
        return not error

    @Slot(str)
    def _on_draft_saved(self, error: str) -> None:
        if error:
            self._draft_revision = -1  # try again with the next change
            self.status_label.setText(f"Your changed lines could not be saved: {error}")

    def _confirm_replace(self) -> bool:
        if self._catalogue is None or not self._catalogue.edit_count:
            return True
        if self._draft_folder is not None and self._save_draft_now():
            return True  # they come back when this table is loaded again
        return QMessageBox.question(
            self, "Unsaved changes",
            "Loading another table will discard your current edits. Continue?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) == QMessageBox.Yes

    def _on_open_file(self) -> None:
        if self._shutdown_requested or self._thread is not None:
            return
        path, _filter = QFileDialog.getOpenFileName(
            self, "Open language table", "", "Language tables (*.paloc)",
        )
        if not path:
            return
        language = language_of(Path(path).name.lower())
        file_game_path = ""
        if not language:
            candidate = f"{PALOC_DIR}/{Path(path).parent.name.lower()}/{Path(path).name.lower()}"
            language = language_of(candidate)
            if language:
                file_game_path = candidate
        if not language:
            target, accepted = QInputDialog.getText(
                self, "Game table path", "Path inside the game archives, or a language code for a legacy table:",
                text=f"{PALOC_DIR}/{self.language_box.currentData() or 'eng'}/{Path(path).name.lower()}",
            )
            if not accepted:
                return
            target = target.strip().replace("\\", "/").lower()
            if "/" in target:
                if not target.startswith(PALOC_DIR + "/") or ".." in target.split("/") or not language_of(target):
                    self.status_label.setText("Invalid table path. Choose a .paloc path under gamedata/stringtable/binary__.")
                    return
                language, file_game_path = language_of(target), target
            else:
                language = target
        language = language.strip().lower()
        if not re.fullmatch(r"[a-z]{3}(?:-[a-z]{2})?", language):
            self.status_label.setText("Invalid game language code. Use a code such as eng, rus, or zho-cn.")
            return
        if self._confirm_replace():
            self._start_load(_LoadWorker(language, "", file_path=path, file_game_path=file_game_path,
                                         draft_folder=self._draft_folder))

    def _on_load(self) -> None:
        if self._shutdown_requested or self._thread is not None:
            return
        language = str(self.language_box.currentData() or "")
        reference = str(self.reference_box.currentData() or "")
        reference = "" if reference == language else reference
        if not language or not self._game_root() or not self._confirm_replace():
            return
        self._start_load(_LoadWorker(language, reference, self._game_root(), draft_folder=self._draft_folder))

    def _start_load(self, worker: _LoadWorker) -> None:
        self._archive_load_invalidated = False
        self.status_label.setText(
            f"Opening {worker.file_path}..." if worker.file_path
            else f"Reading {game_language_name(worker._language)} from the archives..."
        )
        self._show_busy_progress()
        self._thread = QThread()
        self._worker = worker
        self._update_load_controls()
        self._thread.finished.connect(
            self._on_worker_thread_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        _run_detached(self._thread, self._worker, on_done=self._on_loaded)

    def _on_loaded(self, catalogue, error: str) -> None:
        sender = self.sender()
        if self._shutdown_requested or self._archive_load_invalidated or (
            sender is not None and sender is not self._worker
        ):
            return
        self.progress_bar.setVisible(False)
        if error or catalogue is None:
            self.status_label.setText(f"Load failed: {error}")
            return
        language = game_language_name(catalogue.language)
        self._catalogue = catalogue
        self._draft_source = self._worker.file_path if self._worker is not None else ""
        self._draft_revision = catalogue.revision
        self.search_box.blockSignals(True)
        self.search_box.clear()
        self.search_box.blockSignals(False)
        self.edited_only.blockSignals(True)
        self.edited_only.setChecked(False)
        self.edited_only.blockSignals(False)
        self.export_note.clear()
        self.model.set_catalogue(catalogue)
        self.table.setColumnHidden(REFERENCE, not catalogue.reference_language)
        self.columns.leave_out(() if catalogue.reference_language else (REFERENCE,))

        self.category_box.blockSignals(True)
        self.category_box.clear()
        self.category_box.addItem("All groups", None)
        for code, label in sorted(catalogue.categories().items(), key=lambda kv: kv[1]):
            self.category_box.addItem(f"{label} ({catalogue.group_size(code):,})", code)
        self.category_box.blockSignals(False)

        for widget in (
            self.search_box,
            self.category_box,
            self.edited_only,
            self.reset_button,
            self.ai_button,
        ):
            widget.setEnabled(True)
        reference_note = (
            f", with {game_language_name(catalogue.reference_language)} alongside"
            if catalogue.reference_language else ""
        )
        self.status_label.setText(f"{len(catalogue):,} lines in {language}{reference_note}.")
        if self._worker is not None and self._worker.file_path:
            self.status_label.setText(f"{len(catalogue):,} lines in {language} from {self._worker.file_path}")
        self._say_restored(getattr(self._worker, "restored", Restored()))
        self._refresh_view()
        self._update_load_controls()
        if self._pending_focus is not None:
            lang, _key = self._pending_focus
            if not lang or catalogue.language.casefold() == lang.casefold():
                self._apply_pending_focus()

    def _say_restored(self, restored: Restored) -> None:
        notes = []
        if restored.error:
            notes.append(f"Your changed lines could not be read: {restored.error}")
        if restored.lines:
            notes.append(f"Your {restored.lines:,} changed line(s) from last time are back.")
        if restored.changed_since:
            notes.append(f"The game has changed {restored.changed_since:,} of them since, so check those.")
        if restored.missing:
            notes.append(f"{restored.missing:,} changed line(s) are no longer in the game.")
        if notes:
            self.status_label.setText(" ".join((self.status_label.text(), *notes)))

    def _update_load_controls(self) -> None:
        busy = self._thread is not None or self._export_thread is not None
        self.open_file_button.setEnabled(not busy)
        self.load_button.setEnabled(not busy and bool(self.language_box.count()))
        self.table.setEnabled(not busy)
        self.reset_button.setEnabled(not busy and self._catalogue is not None)
        self.ai_button.setEnabled(not busy and self._catalogue is not None)
        self._on_selection()
        self._refresh_pending()
        self._sync_empty_state()

    # ------------------------------------------------------------------ empty state (P11 step 6)

    def _load_reason(self) -> str:
        if getattr(self, "_thread", None) is not None or getattr(self, "_export_thread", None) is not None:
            return "Wait for the current task to finish."
        if not self.language_box.count():
            if getattr(self, "_language_thread", None) is None and not getattr(self, "_language_refresh_pending", False):
                # The listing ended with nothing to load: say so, not "still being listed".
                return TRANSLATIONS_NO_LANGUAGES_TEXT
            return "The game's languages are still being listed."
        return ""

    def _choose_game_folder(self) -> None:
        focus = getattr(self._window, "focus_archive_locations", None)
        if callable(focus):
            focus()
            return
        from cdmw.ui.commands.registry import command_registry

        registry = command_registry()
        if registry is not None and "shell.settings" in registry:
            registry.run_or_reason("shell.settings")

    def _sync_empty_state(self) -> None:
        switch = getattr(self, "editor_switch", None)
        if switch is None:
            return
        if getattr(self, "_catalogue", None) is not None:
            switch.set_empty(False)
            return
        state = self.empty_state
        if not self._game_root():
            wanted = (TRANSLATIONS_NO_GAME_TEXT, TRANSLATIONS_CHOOSE_GAME_TEXT, self._choose_game_folder, None)
        else:
            wanted = (TRANSLATIONS_LOAD_TEXT, "Load", self._on_load, self._load_reason)
        if getattr(state, "_shown_state", None) != wanted[0]:
            state.set_state(wanted[0], wanted[1], run=wanted[2], reason=wanted[3])
            state._shown_state = wanted[0]
        state.refresh()
        switch.set_empty(True)

    @Slot()
    def _on_worker_thread_finished(self) -> None:
        thread = self.sender()
        if thread is self._language_thread:
            self._language_thread = None
            self._language_worker = None
            self._sync_empty_state()
            if self._language_refresh_pending and not self._refresh_timer.isActive():
                self._populate_languages()
        if thread is self._thread:
            self._thread = None
            self._worker = None
            if self._archive_load_invalidated and not self._shutdown_requested:
                self.progress_bar.setVisible(False)
                self.status_label.setText("Game path changed. Load a language from the updated list.")
            self._update_load_controls()
            if self._pending_focus is not None and not self._shutdown_requested:
                lang, key = self._pending_focus
                QTimer.singleShot(0, self, lambda lang=lang, key=key: self.focus_entry(lang, key))
        if thread is self._export_thread:
            self._export_thread = None
            self._export_worker = None
            self._update_load_controls()

    def iter_shutdown_workers(self) -> tuple[tuple[str, QThread, QObject], ...]:
        workers: list[tuple[str, QThread, QObject]] = []
        if self._language_thread is not None and self._language_worker is not None:
            workers.append(("language listing", self._language_thread, self._language_worker))
        if self._thread is not None and self._worker is not None:
            workers.append(("language load", self._thread, self._worker))
        if self._export_thread is not None and self._export_worker is not None:
            workers.append(("translation export", self._export_thread, self._export_worker))
        for dialog in self.findChildren(QWidget):
            iterator = getattr(dialog, "iter_shutdown_workers", None)
            if callable(iterator):
                workers.extend(iterator())
        return tuple(workers)

    def request_shutdown(self) -> None:
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._save_draft_now()
        self._refresh_timer.stop()
        self._edit_refresh_timer.stop()
        for dialog in self.findChildren(QWidget):
            request = getattr(dialog, "request_shutdown", None)
            if callable(request):
                request()
        for thread in (self._language_thread, self._thread, self._export_thread):
            if thread is not None:
                try:
                    thread.requestInterruption()
                except RuntimeError:
                    pass

    def shutdown(self) -> None:
        self.request_shutdown()

    def closeEvent(self, event) -> None:
        self.request_shutdown()
        super().closeEvent(event)

    # ---------------------------------------------------------------- filtering

    def _refresh_view(self) -> None:
        self._edit_refresh_timer.stop()
        catalogue = self._catalogue
        if catalogue is None or self._shutdown_requested:
            return
        category = self.category_box.currentData()
        hits = catalogue.find(
            self.search_box.text(),
            category=category,
            edited_only=self.edited_only.isChecked(),
            limit=_MAX_HITS,
        )
        self.model.set_view(hits)
        capped = " (first 5,000)" if len(hits) >= _MAX_HITS else ""
        self.hits_label.setText(f"{len(hits):,} line(s){capped}")
        # `setModel` replaces the selection model, so the connection is made there and
        # not here: reconnecting per filter stacked a duplicate slot on every keystroke.
        self.revert_button.setEnabled(False)
        self._refresh_pending()

    def _on_selection(self, *_args) -> None:
        self.revert_button.setEnabled(
            self._thread is None and self._export_thread is None
            and bool(self.table.selectionModel().selectedRows())
        )

    def _on_table_changed(self, top_left=None, bottom_right=None, *_args) -> None:
        if top_left is not None and bottom_right is not None and top_left.row() == bottom_right.row():
            self._warn_about_codes(self.model.entry_index(top_left.row()))
        self._refresh_pending()
        if self.edited_only.isChecked() or self.search_box.text().strip():
            # Let the delegate finish committing its edit before resetting the view.
            self._edit_refresh_timer.start(0)

    # ------------------------------------------------------------------- edits

    def _warn_about_codes(self, index: Optional[int]) -> None:
        """Say it at once when a hand edit lost or added a code the game replaces."""

        codes = self._catalogue.changed_codes(index) if self._catalogue is not None and index is not None else ()
        self.hint_label.setText(
            f"Check this line's codes: {', '.join(codes[:4])}. The game turns them into keys, names and line breaks."
            if codes else HINT_TEXT
        )

    def _selected_row(self) -> int:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        return rows[0].row() if rows else -1

    def _on_revert(self) -> None:
        row = self._selected_row()
        if row >= 0:
            self.model.revert_row(row)
            self._refresh_pending()

    def _on_reset(self) -> None:
        if self._catalogue is None:
            return
        lines = self._catalogue.edit_count
        if lines and QMessageBox.question(
            self, "Reset all lines?",
            f"Put all {lines:,} changed line(s) back to the game's text? This cannot be undone.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self._catalogue.reset()
        self._refresh_view()

    # ---------------------------------------------------------------------- AI

    def _lines_for(self, indexes):
        """Entry indexes as the lines a model gets, with their group as context.

        The group label is worth the two extra words: "Item name" and "Quest dialogue"
        are translated differently, and the model cannot tell them apart from the text.
        """

        from .ai_translate import CatalogueLines

        catalogue = self._catalogue
        if catalogue is None:
            return []
        return CatalogueLines(catalogue, indexes)

    def _on_search_text_edited(self, _text: str = "") -> None:
        self._search_interactive = True
        self._search_debounce_timer.start()

    def _on_search_text_changed(self, _text: str = "") -> None:
        if self._search_interactive:
            self._search_interactive = False
            return
        self._search_debounce_timer.stop()
        self._refresh_view()

    def _flush_search_debounce(self) -> None:
        if self._search_debounce_timer.isActive():
            self._search_debounce_timer.stop()
            self._refresh_view()

    def _refresh_view_immediate(self, *_args) -> None:
        self._search_debounce_timer.stop()
        self._refresh_view()

    def ai_scopes(self) -> list:
        """The choices the translate dialog offers, largest last and never preselected."""

        self._flush_search_debounce()
        catalogue = self._catalogue
        if catalogue is None:
            return []
        scopes = []
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        entries = [entry for index in sorted(rows, key=lambda index: index.row())
                   if (entry := self.model.entry_index(index.row())) is not None]
        if entries:
            label = "The selected line" if len(entries) == 1 else "The selected lines"
            scopes.append((label, self._lines_for(entries)))

        shown = tuple(self.model.entry_index(row) for row in range(self.model.rowCount()))
        shown = tuple(index for index in shown if index is not None)
        scopes.append(("The lines shown below", self._lines_for(shown)))

        category = self.category_box.currentData()
        needle = self.search_box.text()
        filtered = bool(needle.strip() or category is not None or self.edited_only.isChecked())
        if filtered:
            matching = catalogue.find(needle, category=category,
                                      edited_only=self.edited_only.isChecked())
            place = "matching this search"
        else:
            matching = range(len(catalogue))
            place = f"in {game_language_name(catalogue.language)}"
        # After a stopped run, this is the way to go on without paying twice for a line.
        unchanged = tuple(index for index in matching if index not in catalogue.edits)
        if len(unchanged) < len(matching):
            scopes.append((f"Every unchanged line {place}", self._lines_for(unchanged)))
        if len(matching) > len(shown) or not filtered:
            scopes.append((f"Every line {place}", self._lines_for(matching)))
        return scopes

    def apply_ai_translations(self, translations: Mapping[int, str]) -> int:
        """Fold a batch into the same edit map a hand edit uses. Returns lines changed."""

        catalogue = self._catalogue
        if catalogue is None:
            return 0
        applied = 0
        for index, text in translations.items():
            try:
                if catalogue.set_text(int(index), str(text)):
                    applied += 1
            except Exception:  # noqa: BLE001 - one bad index must not lose the batch
                continue
        if applied:
            self.model.refresh()
            self._refresh_pending()
        return applied

    def _on_ai_settings(self) -> None:
        from .ai_panel import ProviderSettingsDialog

        ProviderSettingsDialog(self).exec()

    def _on_ai_translate(self) -> None:
        from .ai_panel import TranslateDialog

        catalogue = self._catalogue
        if catalogue is None:
            return
        scopes = [(label, lines) for label, lines in self.ai_scopes() if lines]
        if not scopes:
            self.status_label.setText("Nothing to translate: no lines are in view.")
            return
        dialog = TranslateDialog(
            scopes=scopes,
            working_language=catalogue.language,
            apply_translations=self.apply_ai_translations,
            parent=self,
            line_name=lambda index: str(catalogue.row(index).key),
        )
        dialog.exec()
        self._refresh_view()

    def _refresh_pending(self) -> None:
        self._note_draft()
        catalogue = self._catalogue
        changed = catalogue is not None and bool(catalogue.edit_count)
        self.export_fields.setVisible(changed)
        self.revert_button.setVisible(changed)
        self.reset_button.setVisible(changed)
        highlight_next_step((self.load_button, self.export_button), self.export_button if changed else self.load_button)
        if not changed:
            self.pending_label.setText("Nothing changed yet.")
            self.export_button.setEnabled(False)
            return
        lines = catalogue.describe_changes()
        more = "" if catalogue.edit_count <= len(lines) else f" (+{catalogue.edit_count - len(lines)} more)"
        self.pending_label.setText(
            f"{catalogue.edit_count} line(s) changed: " + "; ".join(lines) + more
        )
        self.export_button.setEnabled(self._thread is None and self._export_thread is None)

    # ------------------------------------------------------------------ export

    def mod_files(self) -> dict:
        return dict(self._catalogue.changed_files()) if self._catalogue else {}

    def export_mod(self, out_root) -> str:
        catalogue = self._catalogue
        if catalogue is None or not catalogue.edit_count:
            return "Nothing to export: no lines have been changed."
        try:
            results = export_packages(
                catalogue,
                out_root=Path(out_root),
                name=self.mod_name.text().strip() or "Translation tweak",
                author=self.mod_author.text().strip(),
                managers=_PACKAGE_MANAGERS,
            )
        except Exception as error:  # noqa: BLE001
            return f"Export failed: {error}"
        return f"Wrote {len(results)} package(s) to {out_root}"

    def _confirm_changed_codes(self) -> bool:
        damaged = self._catalogue.lines_with_changed_codes()
        if not damaged:
            return True
        first = damaged[0]
        answer = QMessageBox.question(
            self, "Build with changed codes?",
            f"{len(damaged):,} changed line(s) lost or gained a code such as "
            f"{self._catalogue.changed_codes(first)[0]}. The game turns these codes into keys, names and line breaks, "
            f"so such a line can look wrong.\n\nFirst line: {self._catalogue.row(first).key}\n\nBuild the mod anyway?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            self.search_box.setText(self._catalogue.row(first).key)
        return answer == QMessageBox.Yes

    def _on_export_clicked(self) -> None:
        if self._thread is not None or self._export_thread is not None or self._shutdown_requested:
            return
        if self._catalogue is None or not self._catalogue.edit_count or not self._confirm_changed_codes():
            return
        out_root = QFileDialog.getExistingDirectory(self, "Where should the packages go?")
        if out_root:
            from tools.placement_studio.packaging import PackageMetadata, package_destinations

            name = self.mod_name.text().strip() or "Translation tweak"
            try:
                target, = package_destinations(PackageMetadata(name), out_root=Path(out_root),
                                               managers=_PACKAGE_MANAGERS)
                previous = previous_translation(target, self._catalogue.language, _PACKAGE_MANAGERS[0])
            except (OSError, RuntimeError, ValueError) as error:
                self.export_note.setText(f"Export failed: {error}")
                return
            if previous is not None and QMessageBox.question(
                    self, "Replace translation package?",
                    f"Replace the entire translation folder at {target}? "
                    "The previous folder will be kept as a backup.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            self._export_thread = QThread()
            self._export_worker = _ExportWorker(
                self._catalogue, Path(out_root), name, self.mod_author.text().strip(), previous,
            )
            self._export_thread.finished.connect(self._on_worker_thread_finished, Qt.ConnectionType.QueuedConnection)
            self.export_note.setText("Building the mod...")
            self._update_load_controls()
            _run_detached(self._export_thread, self._export_worker, on_done=self._on_exported)

    def _on_exported(self, results, error):
        if self._shutdown_requested or self.sender() is not self._export_worker:
            return
        backup = results[0].backup_root if results else None
        self.export_note.setText(
            f"Export failed: {error}" if error else
            f"Wrote {len(results)} package(s) to {self._export_worker.out_root}"
            + (f". Previous folder saved at {backup}" if backup else "")
        )
