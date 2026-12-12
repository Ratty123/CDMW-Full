"""Paged Body & Face Finder with its own resident interactive preview."""

from __future__ import annotations

from html import escape
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path
import time
from PySide6.QtCore import QEvent, QProcess, QSize, QThread, QTimer, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QListView, QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QPushButton,
    QSplitter, QTabBar, QTabWidget, QTextBrowser, QVBoxLayout, QWidget,
)

from cdmw.domain.archives.character_catalogue import (
    BuildCharacterCatalogResult, CharacterCatalogSearchRequest, CharacterCatalogSearchResult,
    CharacterCatalogDetailRequest, CharacterCatalogDetailResult,
    CharacterCatalogScopeRequest, CharacterCatalogScopeResult,
)
from cdmw.domain.character_finder import (
    CHARACTER_FINDER_CACHED_PAGES, CHARACTER_FINDER_LOOKAHEAD_PAGES, character_preview_detail,
)
from cdmw.ui.character_finder.preview_controller import CharacterFinderPreviewController
from cdmw.ui.character_finder.thumbnail_delegate import CharacterThumbnailDelegate, THUMBNAIL_ACTIVITY_ROLE
from cdmw.ui.preview.rust_host import RustPreviewHostFrame
from cdmw.ui.shell.close_controller import register_transient_worker_controller


ROLE_LABELS = {"body": "Body", "whole_character": "Whole character", "head": "Head",
               "facial_detail": "Facial detail", "hair": "Hair", "beard": "Beard", "unclassified": "Unclassified"}
SOURCE_LABELS = {"humanoid": "Humanoids", "1_pc": "Player families", "2_mon": "Creatures", "3_npc": "NPCs", "4_riding": "Mounts",
                 "6_object": "Objects", "7_montower": "Towers", "unknown": "Unknown"}
STATUS_LABELS = {"base_appearance": "Base appearance", "textures_unavailable": "Textures unavailable",
                 "unresolved_model": "Unresolved model"}
LOOK_PART_LABELS = {0: "Body", 1: "Head", 2: "Hair", 3: "Beard"}
RESOLUTION_LABELS = {"resolved": "Resolved", "inferred": "Inferred", "ambiguous": "Ambiguous", "unresolved": "Unresolved"}
from cdmw.core.filesystem import describe_storage_location
from cdmw.core.helper_progress import (
    HELPER_STAGE_LABELS,
    HelperProgressEvent,
    SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS,
    format_helper_progress_message,
)

PREVIEW_STAGES = {
    "queued": "Queued", "reading_details": "Reading model details…", "checking_cache": "Checking preview cache…",
    "finding_files": "Finding model files…", "preparing_files": "Preparing model files…",
    "waiting_shared": "Waiting for a matching preview…", "preparing_geometry": "Preparing model geometry…",
    "preparing_textures": "Preparing model textures…", "saving_preview": "Saving preview…",
    "rendering_thumbnail": "Rendering thumbnail…", "retrying": "Retrying preview…",
    "reading_model": HELPER_STAGE_LABELS["reading_model"],
    "indexing_archives": HELPER_STAGE_LABELS["indexing_archives"],
    "parsing_model": HELPER_STAGE_LABELS["parsing_model"],
    "resolving_materials": HELPER_STAGE_LABELS["resolving_materials"],
    "decoding_textures": HELPER_STAGE_LABELS["decoding_textures"],
    "writing_package": HELPER_STAGE_LABELS["writing_package"],
}


class CharacterFinderDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self._window = window
        self._service = window.archive.archive_catalogue_service
        self._bridge = window.archive.archive_remote_bridge
        session = self._bridge.current_session
        if session is None:
            raise ValueError("Scan the archives before opening Body & Face Finder.")
        self._session_id, self._fingerprint = session.session_id, session.fingerprint
        self._settings = getattr(window.shell, "settings", None)
        self._warmup = getattr(window.archive, "archive_character_finder_warmup_controller", None)
        self._closing = False
        self._invalid = False
        self._requests = {}
        self._active_search = None
        self._prefetch_search = None
        self._prefetch_failed = set()
        self._search_cache = OrderedDict()
        self._rows = {}
        self._items = {}
        self._details = None
        self._open_when_ready = None
        self._page_start = 0
        self._total = 0
        self._related_key = None
        self._select_after_search = None
        self._pending_package = None
        self._export_preparation = None
        self._export_pending = None
        self._export_token = 0
        self._export_thread = None
        self._export_worker = None
        self._look_preparation = None
        self._look_export = None
        self._creator_folder = self._find_creator_folder()
        self._shown_key = ""
        self._underwear_parts = ()
        self._preview_started_at = 0.0
        self._preview_last_stage = ""
        self._preview_last_completed = 0
        self._preview_last_total = 0
        self._preview_storage_info = None
        self._thumbs = OrderedDict()
        self._thumbnail_icons = OrderedDict()
        self._card_states = {}
        self._build_ui()
        self._loading_timer = QTimer(self)
        self._loading_timer.setInterval(100)
        self._loading_timer.timeout.connect(self._grid.viewport().update)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(220)
        self._search_timer.timeout.connect(self._search)
        self._visible_timer = QTimer(self)
        self._visible_timer.setSingleShot(True)
        self._visible_timer.setInterval(80)
        self._visible_timer.timeout.connect(self._visible)
        self._release_timer = QTimer(self)
        self._release_timer.setInterval(40)
        self._release_timer.timeout.connect(self._release)
        self._preview_slow_timer = QTimer(self)
        self._preview_slow_timer.setInterval(250)
        self._preview_slow_timer.timeout.connect(self._update_preview_slow_notice)
        self._preview = CharacterFinderPreviewController(self._service, fingerprint=self._fingerprint,
            cache_root=Path(window.archive._native_preview_package_cache_root()),
            settings=window.archive._current_model_preview_render_settings(), parent=self)
        self._preview.package_ready.connect(self._package_ready)
        self._preview.thumbnail_ready.connect(self._thumbnail_ready)
        self._preview.failed.connect(self._preview_failed)
        self._preview.progress.connect(self._preview_progress)
        self._preview.idle.connect(self._release)
        self._preview.idle.connect(self._preload_next_page)
        self._host.controller.package_applied.connect(self._package_applied)
        self._host.controller.package_failed.connect(self._package_failed)
        self._search_edit.textChanged.connect(self._queue_search)
        self._tabs.currentChanged.connect(self._tab_changed)
        self._view.currentIndexChanged.connect(self._queue_search)
        for combo in self._filters.values():
            combo.currentIndexChanged.connect(self._queue_search)
        self._grid.currentItemChanged.connect(self._selection_changed)
        self._grid.itemDoubleClicked.connect(self._open_item)
        self._grid.verticalScrollBar().valueChanged.connect(lambda: self._visible_timer.start())
        self._grid.viewport().installEventFilter(self)
        self._service.result_ready.connect(self._result)
        self._service.request_failed.connect(self._failed)
        self._service.progress.connect(self._progress)
        self._service.session_published.connect(self._session_changed)
        self._service.worker_crashed.connect(self._worker_crashed)
        self._restore()
        available = self.screen().availableGeometry()
        self.resize(min(self.width(), available.width() - 24), min(self.height(), available.height() - 60))
        register_transient_worker_controller(window, self)
        if self._warmup is not None:
            self._warmup.pause(self)
        QTimer.singleShot(0, self._build)

    def _build_ui(self):
        self.setWindowTitle("Body & Face Finder")
        self.resize(1360, 900)
        self.setMinimumSize(1040, 690)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        intro = QLabel("Browse character bodies, faces and appearance variants from the installed archives.")
        intro.setObjectName("HintLabel")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        row = QHBoxLayout()
        self._tabs = QTabBar()
        self._tabs.addTab("Bodies")
        self._tabs.addTab("Faces")
        row.addWidget(self._tabs)
        self._view = QComboBox()
        self._view.addItem("Unique assets", "assets")
        self._view.addItem("Appearance variants", "appearances")
        row.addWidget(self._view)
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search names, character IDs or paths")
        self._search_edit.setClearButtonEnabled(True)
        row.addWidget(self._search_edit, 1)
        clear = QPushButton("Clear filters")
        clear.clicked.connect(self._clear_filters)
        row.addWidget(clear)
        self._kliff_look = QPushButton("Kliff's Character Creator look…")
        self._kliff_look.setToolTip("Export the look Khione95's Character Creator gives Kliff, one FBX per part with "
                                    "the face shape its game prefab gives it. The mod's files are only read.")
        self._kliff_look.setEnabled(False)
        self._kliff_look.clicked.connect(self._start_kliff_look)
        row.addWidget(self._kliff_look)
        layout.addLayout(row)
        filters = QHBoxLayout()
        self._filters = {}
        for field, label in (("role", "All components"), ("source_group", "All types"),
                             ("body_family", "All body families"), ("resolution", "All resolution states")):
            combo = QComboBox()
            combo.setMinimumWidth(145)
            combo.addItem(label, "")
            combo.setProperty("allLabel", label)
            self._filters[field] = combo
            filters.addWidget(combo, 1)
        layout.addLayout(filters)
        self._relation_banner = QPushButton("Show all results")
        self._relation_banner.setVisible(False)
        self._relation_banner.clicked.connect(self._clear_filters)
        layout.addWidget(self._relation_banner)
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(self._splitter, 1)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 4, 0)
        self._grid = QListWidget()
        self._grid.setProperty("_i18n_translate_items", True)
        self._grid.setObjectName("CharacterFinderGrid")
        self._grid.setItemDelegate(CharacterThumbnailDelegate(self._grid))
        self._grid.setViewMode(QListView.ViewMode.IconMode)
        self._grid.setResizeMode(QListView.ResizeMode.Adjust)
        self._grid.setMovement(QListView.Movement.Static)
        self._grid.setIconSize(QSize(158, 158))
        self._grid.setGridSize(QSize(180, 254))
        self._grid.setSpacing(6)
        self._grid.setWordWrap(False)
        self._grid.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self._grid.setUniformItemSizes(True)
        left_layout.addWidget(self._grid, 1)
        self._loading_summary = QLabel()
        self._loading_summary.setWordWrap(True)
        self._loading_summary.setToolTip("Thumbnails load automatically. Upcoming pages preload in the background.")
        left_layout.addWidget(self._loading_summary)
        self._page_progress = QProgressBar()
        self._page_progress.setTextVisible(False)
        self._page_progress.setFixedHeight(6)
        self._page_progress.hide()
        left_layout.addWidget(self._page_progress)
        paging = QHBoxLayout()
        self._previous = QPushButton("Previous")
        self._previous.clicked.connect(lambda: self._page(-1))
        self._next_button = QPushButton("Next")
        self._next_button.clicked.connect(lambda: self._page(1))
        self._page_label = QLabel()
        self._page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        paging.addWidget(self._previous)
        paging.addWidget(self._page_label, 1)
        paging.addWidget(self._next_button)
        left_layout.addLayout(paging)
        self._splitter.addWidget(left)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 0, 0, 0)
        self._title = QLabel("Select a body or face")
        font = self._title.font()
        font.setPointSize(font.pointSize() + 2)
        font.setBold(True)
        self._title.setFont(font)
        self._title.setWordWrap(True)
        right_layout.addWidget(self._title)
        self._preview_status = QLabel("The interactive preview appears here.")
        self._preview_status.setWordWrap(True)
        self._preview_status.setObjectName("HintLabel")
        self._preview_cancel_button = QPushButton("Cancel")
        self._preview_cancel_button.setVisible(False)
        self._preview_cancel_button.clicked.connect(self._cancel_selected_preview)
        self._preview_retry_button = QPushButton("Retry")
        self._preview_retry_button.setVisible(False)
        self._preview_retry_button.clicked.connect(self._retry_selected_preview)
        preview_status_row = QHBoxLayout()
        preview_status_row.setContentsMargins(0, 0, 0, 0)
        preview_status_row.setSpacing(6)
        preview_status_row.addWidget(self._preview_status, 1)
        preview_status_row.addWidget(self._preview_cancel_button)
        preview_status_row.addWidget(self._preview_retry_button)
        right_layout.addLayout(preview_status_row)
        self._preview_busy = QProgressBar()
        self._preview_busy.setRange(0, 0)
        self._preview_busy.setTextVisible(False)
        self._preview_busy.setFixedHeight(6)
        self._preview_busy.hide()
        right_layout.addWidget(self._preview_busy)
        self._host = RustPreviewHostFrame(right, terminate_on_close=True,
            ui_localizer=getattr(self._window, "ui_localizer", None))
        self._host.setMinimumSize(360, 250)
        right_layout.addWidget(self._host, 3)
        from cdmw.ui.preview.scene_panel_binding import attach_scene_panel

        self._scene_panel = attach_scene_panel(self._host)  # P5
        preview_tools = QHBoxLayout()
        reset = QPushButton("Reset view")
        reset.clicked.connect(self._reset_view)
        preview_tools.addWidget(reset)
        self._show_underwear = QCheckBox("Show underwear")
        self._show_underwear.setChecked(True)
        self._show_underwear.setEnabled(False)
        self._show_underwear.setToolTip("Show or hide separate underwear meshes in the 3D preview. Clothing painted into skin textures is unaffected.")
        self._show_underwear.toggled.connect(self._apply_underwear_visibility)
        preview_tools.addWidget(self._show_underwear)
        preview_tools.addStretch(1)
        right_layout.addLayout(preview_tools)
        self._info_tabs = QTabWidget()
        self._relations = QListWidget()
        self._relations.setProperty("_i18n_translate_items", True)
        self._relations.itemActivated.connect(self._navigate)
        self._relations.itemClicked.connect(self._navigate)
        self._info_tabs.addTab(self._relations, "Used by / Components")
        self._evidence = QTextBrowser()
        self._evidence.setOpenExternalLinks(False)
        self._info_tabs.addTab(self._evidence, "Details")
        right_layout.addWidget(self._info_tabs, 2)
        actions = QHBoxLayout()
        self._exact = QPushButton("Show exact files")
        self._exact.clicked.connect(lambda: self._scope(False))
        self._related = QPushButton("Show related files")
        self._related.clicked.connect(lambda: self._scope(True))
        self._copy = QPushButton("Copy path")
        self._copy.clicked.connect(self._copy_path)
        self._open_npc = QPushButton("Open in NPC Finder")
        self._open_npc.setToolTip("Open NPC Finder on this appearance to list every piece it wears, armour included.")
        self._open_npc.clicked.connect(self._open_npc_finder)
        self._export = QPushButton("Export FBX…")
        self._export.setToolTip("Export the selected models as FBX with the face shape this appearance gives them.")
        self._export.clicked.connect(self._start_export)
        self._create_hair = QPushButton("Create Hair")
        self._create_hair.clicked.connect(lambda: self._start_hair("generated"))
        self._edit_hair = QPushButton("Edit Hair")
        self._edit_hair.clicked.connect(lambda: self._start_hair("existing"))
        for button in (self._exact, self._related, self._copy, self._open_npc, self._export, self._create_hair, self._edit_hair):
            button.setEnabled(False)
            actions.addWidget(button)
        right_layout.addLayout(actions)
        self._splitter.addWidget(right)
        self._splitter.setSizes([600, 670])
        self._status = QLabel("Indexing bodies and faces…")
        self._status.setObjectName("HintLabel")
        self._status.setWordWrap(True)
        layout.addWidget(self._status)

    def _restore(self):
        self._set_filter("source_group", "humanoid")
        if self._settings is None:
            return
        self._tabs.setCurrentIndex(1 if self._settings.value("ui/character_finder/tab", "bodies") == "faces" else 0)
        self._view.setCurrentIndex(1 if self._settings.value("ui/character_finder/view", "assets") == "appearances" else 0)
        for field, combo in self._filters.items():
            value = str(self._settings.value("ui/character_finder/" + field, "") or "")
            if field == "source_group":
                # Legacy empty values were the old all-types default. Preserve an
                # intentional all-types choice with an explicit persisted value.
                value = "" if value == "all" else value or "humanoid"
            if field == "role" and self._tabs.currentIndex() and value == "head":
                value = ""
            self._set_filter(field, value)
        geometry = self._settings.value("ui/character_finder/geometry")
        if geometry:
            self.restoreGeometry(geometry)
        splitter = self._settings.value("ui/character_finder/splitter")
        if splitter:
            self._splitter.restoreState(splitter)

    def _save(self):
        if self._settings is not None:
            for field, combo in self._filters.items():
                value = combo.currentData() or ("all" if field == "source_group" else "")
                self._settings.setValue("ui/character_finder/" + field, value)
            self._settings.setValue("ui/character_finder/tab", "faces" if self._tabs.currentIndex() else "bodies")
            self._settings.setValue("ui/character_finder/view", self._view.currentData())
            self._settings.setValue("ui/character_finder/geometry", self.saveGeometry())
            self._settings.setValue("ui/character_finder/splitter", self._splitter.saveState())

    def _set_filter(self, field, value):
        combo = self._filters[field]
        index = combo.findData(value)
        if index < 0:
            labels = SOURCE_LABELS if field == "source_group" else ROLE_LABELS if field == "role" else {}
            combo.addItem(labels.get(value, value), value)
            index = combo.count() - 1
        combo.setCurrentIndex(index)

    def _tab_changed(self, *_args):
        combo = self._filters["role"]
        label = "Head" if self._tabs.currentIndex() else "All components"
        combo.setProperty("allLabel", label)
        combo.setItemText(0, label)
        combo.setCurrentIndex(0)
        self._queue_search()

    def _cancel(self, kind):
        request = self._requests.pop(kind, None)
        if request:
            self._service.cancel(request)

    def _build(self):
        if self._closing or self._invalid:
            return
        self._search_timer.stop()
        cached = self._warmup.cached_summary(self._session_id) if self._warmup is not None else None
        if cached is not None:
            self._catalogue_summary = cached
            self._search()
            return
        try:
            self._requests["build"] = self._service.build_character_catalog(self._session_id,
                ui_generation=self._bridge.controller.generation)
        except Exception as error:
            self._status.setText(str(error))

    def _queue_search(self, *_args):
        if self._closing or self._invalid:
            return
        self._page_start = 0
        self._cancel("search")
        self._cancel("detail")
        self._cancel("scope")
        self._cancel("prefetch")
        self._prefetch_search = None
        self._prefetch_failed.clear()
        self._active_search = None
        self._details = None
        self._pending_package = None
        self._preview.clear_page()
        self._reset_loading()
        self._buttons()
        self._search_timer.start()

    def _search(self, *, keep_prepared=False):
        if self._closing or self._invalid or "build" in self._requests:
            return
        self._cancel("search")
        self._cancel("detail")
        if not keep_prepared:
            self._preview.clear_page()
        self._reset_loading()
        self._status.setText("Searching character catalogue…")
        request = CharacterCatalogSearchRequest(self._session_id, query=self._search_edit.text(),
            view=self._view.currentData(), tab="faces" if self._tabs.currentIndex() else "bodies",
            related_key=self._related_key, page_start=self._page_start,
            **{key: combo.currentData() or None for key, combo in self._filters.items()})
        self._active_search = request
        self._prefetch_failed.clear()
        cached = self._cached_search(request)
        if cached is not None:
            self._populate(cached)
            self._buttons()
            return
        if self._prefetch_search == request and "prefetch" in self._requests:
            # Next was clicked before the background catalogue request returned.
            # Promote that exact request instead of cancelling and repeating it.
            self._requests["search"] = self._requests.pop("prefetch")
            self._prefetch_search = None
            self._buttons()
            return
        self._cancel("prefetch")
        self._prefetch_search = None
        try:
            self._requests["search"] = self._service.search_character_catalog(request, ui_generation=self._bridge.controller.generation)
        except Exception as error:
            self._status.setText(str(error))
        self._buttons()

    def _cached_search(self, request):
        cached = self._search_cache.get(request)
        if cached is not None:
            self._search_cache.move_to_end(request)
            return cached
        return self._warmup.cached_search(request) if self._warmup is not None else None

    def _remember_search(self, request, result):
        if request is None:
            return
        self._search_cache[request] = result
        self._search_cache.move_to_end(request)
        while len(self._search_cache) > CHARACTER_FINDER_CACHED_PAGES:
            self._search_cache.popitem(last=False)

    def _preload_next_page(self):
        if (self._closing or self._invalid or self._active_search is None
                or "search" in self._requests or "build" in self._requests):
            return
        wanted = [replace(self._active_search, page_start=self._page_start + offset * 72)
            for offset in range(1, CHARACTER_FINDER_LOOKAHEAD_PAGES + 1)
            if self._page_start + offset * 72 < self._total]
        self._prefetch_failed.intersection_update(wanted)
        if self._prefetch_search not in wanted:
            self._cancel("prefetch")
            self._prefetch_search = None
        pages = [(request, self._cached_search(request)) for request in wanted]
        rows = tuple(row for _, page in pages if page is not None for row in page.rows)
        self._preview.prefetch(rows, session_id=self._session_id, generation=self._bridge.controller.generation)
        if "prefetch" in self._requests:
            return
        for request, cached in pages:
            if cached is not None or request in self._prefetch_failed:
                continue
            self._prefetch_search = request
            try:
                self._requests["prefetch"] = self._service.search_character_catalog(
                    request, ui_generation=self._bridge.controller.generation)
                return  # At most one lookahead catalogue request is outstanding.
            except Exception:
                self._prefetch_failed.add(request)
        self._prefetch_search = None

    def _result(self, request_id, _operation, result):
        if self._closing or self._invalid or getattr(result, "session_id", None) != self._session_id:
            return
        kind = next((kind for kind, token in self._requests.items() if token == request_id), None)
        if kind is None:
            return
        self._requests.pop(kind)
        if kind == "build" and isinstance(result, BuildCharacterCatalogResult):
            self._catalogue_summary = result
            self._search()
        elif kind == "search" and isinstance(result, CharacterCatalogSearchResult):
            self._populate(result)
        elif kind == "prefetch" and isinstance(result, CharacterCatalogSearchResult):
            self._remember_search(self._prefetch_search, result)
            self._prefetch_search = None
            self._preload_next_page()
        elif kind == "detail" and isinstance(result, CharacterCatalogDetailResult):
            if result.row.key == self._selected_key():
                self._show_detail(result)
                if self._open_when_ready == result.row.key:
                    self._open_when_ready = None
                    self._scope(False)
        elif kind == "scope" and isinstance(result, CharacterCatalogScopeResult):
            if self._bridge.current_session is not None and self._bridge.current_session.session_id == self._session_id:
                if self._bridge.apply_entry_id_scope(result.entry_ids, label=self.windowTitle(),
                    preferred_prefab_stems=tuple(c.name for c in self._details.components) if self._details else ()):
                    self.accept()
        self._buttons()

    def _populate(self, result):
        self._remember_search(self._active_search, result)
        self._total = result.total_matches
        self._rows = {row.key: row for row in result.rows}
        self._items.clear()
        self._card_states.clear()
        self._grid.blockSignals(True)
        self._grid.clear()
        for row in result.rows:
            thumb = self._thumbs.get(row.key)
            eligible = row.model_count and row.resolution != "ambiguous"
            if eligible:
                self._card_states[row.key] = "ready" if thumb else "queued"
            status = "Queued" if eligible and not thumb else STATUS_LABELS.get(row.preview_status, row.preview_status)
            text = row.label + "\n" + ROLE_LABELS.get(row.role, row.role) + "\n" + status
            if row.embedded_face:
                text += "\nEmbedded face"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, row.key)
            item.setData(THUMBNAIL_ACTIVITY_ROLE, self._card_states.get(row.key))
            item.setToolTip(row.label + "\n" + row.path + "\n" + row.evidence)
            item.setSizeHint(QSize(176, 250))
            if thumb:
                self._thumbs.move_to_end(row.key)
                item.setIcon(self._thumbnail_icon(thumb))
            else:
                placeholder = QPixmap(158, 158)
                placeholder.fill(self._grid.palette().alternateBase().color())
                item.setIcon(QIcon(placeholder))
            self._grid.addItem(item)
            self._items[row.key] = item
        self._grid.blockSignals(False)
        self._update_loading()
        for field, combo in self._filters.items():
            value = combo.currentData() or ""
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(combo.property("allLabel"), "")
            labels = ROLE_LABELS if field == "role" else SOURCE_LABELS if field == "source_group" else RESOLUTION_LABELS if field == "resolution" else {}
            for facet in result.facets:
                if facet.field == field:
                    label = f"{labels.get(facet.value, facet.value)} ({facet.count:,})"
                    if field == "role" and self._tabs.currentIndex() and facet.value == "head":
                        combo.setItemText(0, label)
                    else:
                        combo.addItem(label, facet.value)
            index = combo.findData(value)
            if index < 0 and value:
                combo.addItem(labels.get(value, value) + " (0)", value)
                index = combo.count() - 1
            combo.setCurrentIndex(max(0, index))
            combo.blockSignals(False)
        self._page_label.setText(f"{self._page_start + 1 if result.rows else 0:,}–{self._page_start + len(result.rows):,} of {self._total:,}")
        self._status.setText(" · ".join(result.warnings) if result.warnings else "Thumbnails load automatically. Upcoming pages preload in the background.")
        # Promote preloaded jobs before selection signals can reprioritize them.
        self._preview.visible(result.rows, session_id=self._session_id, generation=self._bridge.controller.generation)
        selected = self._items.get(self._select_after_search) or (self._grid.item(0) if result.rows else None)
        self._select_after_search = None
        if selected:
            self._grid.setCurrentItem(selected)
        else:
            self._details = None
            self._title.setText("No matching bodies or faces")
            self._preview_busy.hide()
        self._visible()
        self._visible_timer.start()
        self._preload_next_page()

    def _selected_key(self):
        item = self._grid.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _open_item(self, item):
        """Double-click opens the card as Show exact files does, once its details arrive."""
        key = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if key is None or self._closing or self._invalid:
            return
        if self._details is not None and self._details.row.key == key:
            self._scope(False)
        else:
            self._open_when_ready = key

    def _finder_storage_info(self):
        archive = getattr(self._window, "archive", None)
        root_edit = getattr(archive, "archive_package_root_edit", None)
        text_fn = getattr(root_edit, "text", None)
        package_path = text_fn().strip() if callable(text_fn) else ""
        if not package_path:
            row = self._rows.get(self._selected_key())
            package_path = str(getattr(row, "package_path", "") or getattr(row, "path", "") or "")
        return describe_storage_location(package_path or None)

    def _start_preview_slow_timer(self):
        self._preview_started_at = time.perf_counter()
        self._preview_last_stage = "reading_details"
        self._preview_last_completed = 0
        self._preview_last_total = 0
        self._preview_storage_info = self._finder_storage_info()
        if hasattr(self, "_preview_cancel_button"):
            self._preview_cancel_button.setVisible(False)
        if hasattr(self, "_preview_retry_button"):
            self._preview_retry_button.setVisible(False)
        if hasattr(self, "_preview_slow_timer"):
            self._preview_slow_timer.start()

    def _stop_preview_slow_timer(self, *, show_retry: bool = False):
        if hasattr(self, "_preview_slow_timer"):
            self._preview_slow_timer.stop()
        self._preview_started_at = 0.0
        if hasattr(self, "_preview_cancel_button"):
            self._preview_cancel_button.setVisible(False)
        if hasattr(self, "_preview_retry_button"):
            self._preview_retry_button.setVisible(bool(show_retry))

    def _update_preview_slow_notice(self):
        if self._closing or self._invalid or self._preview_started_at <= 0.0:
            self._stop_preview_slow_timer()
            return
        if self._preview_busy.isHidden():
            self._stop_preview_slow_timer()
            return
        elapsed = max(0.0, time.perf_counter() - self._preview_started_at)
        if elapsed < SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS:
            return
        if hasattr(self, "_preview_cancel_button"):
            self._preview_cancel_button.setVisible(True)
        event = HelperProgressEvent(
            stage=self._preview_last_stage or "preparing_textures",
            done=self._preview_last_completed,
            total=self._preview_last_total,
            elapsed_seconds=elapsed,
        )
        self._preview_status.setText(
            format_helper_progress_message(
                event,
                storage_info=self._preview_storage_info,
                elapsed_seconds=elapsed,
            )
        )

    def _cancel_selected_preview(self):
        self._cancel("detail")
        self._cancel("scope")
        self._pending_package = None
        pause_fn = getattr(self._preview, "pause_scheduling", None)
        if callable(pause_fn):
            pause_fn(cancel_active=True)
        self._preview_busy.hide()
        self._stop_preview_slow_timer(show_retry=True)
        self._preview_status.setText("Preview cancelled.")
        self._buttons()

    def _retry_selected_preview(self):
        resume_fn = getattr(self._preview, "resume_scheduling", None)
        if callable(resume_fn):
            resume_fn()
        self._selection_changed()

    def _selection_changed(self, *_args):
        resume_fn = getattr(self._preview, "resume_scheduling", None)
        if callable(resume_fn):
            resume_fn()
        if self._open_when_ready != self._selected_key():
            self._open_when_ready = None
        self._cancel("detail")
        self._cancel("scope")
        self._details = None
        self._pending_package = None
        key = self._selected_key()
        if key is None or self._closing or self._invalid:
            self._preview_busy.hide()
            self._stop_preview_slow_timer()
            self._buttons()
            return
        self._visible_timer.start()
        self._title.setText(self._rows[key].label)
        self._preview_status.setText("Preparing preview…")
        self._preview_busy.show()
        self._start_preview_slow_timer()
        self._relations.clear()
        self._evidence.clear()
        cached = self._preview.cached_detail(key, self._session_id)
        if cached is None and self._warmup is not None:
            cached = self._warmup.cached_detail(key, self._session_id)
        if cached is not None:
            self._show_detail(cached)
            self._buttons()
            return
        try:
            self._requests["detail"] = self._service.get_character_catalog_detail(CharacterCatalogDetailRequest(self._session_id, key),
                ui_generation=self._bridge.controller.generation)
        except Exception as error:
            self._preview_failed(key, str(error))
        self._buttons()

    def _show_detail(self, detail):
        self._details = detail
        row = detail.row
        self._relations.clear()
        for owner in detail.characters:
            item = QListWidgetItem(f"{owner.display_name or owner.internal_name} · ID {owner.character_id}")
            item.setToolTip(owner.evidence)
            self._relations.addItem(item)
        for related in detail.related:
            item = QListWidgetItem(f"{ROLE_LABELS.get(related.role, related.role)} · {related.label}  →")
            item.setData(Qt.ItemDataRole.UserRole, related)
            item.setToolTip(related.path)
            self._relations.addItem(item)
        if not detail.characters and not detail.related:
            self._relations.addItem("No resolved character or appearance links.")
        content = [f"<b>{escape(row.path)}</b>", f"<p>{escape(RESOLUTION_LABELS.get(row.resolution, row.resolution))} · {escape(row.evidence)}</p>"]
        content += ["<p>" + escape(line) + "</p>" for line in detail.evidence]
        content += [f"<p>{escape(f.relation)} · {escape(f.path)}<br><small>{escape(f.source_pamt)}</small></p>" for f in detail.files]
        if detail.truncated:
            content.append(f"<p>Details are bounded: {detail.total_file_count:,} files, {detail.total_related_count:,} related results, {detail.total_character_count:,} characters. Use Show related files for the full bounded archive scope.</p>")
        self._evidence.setHtml("".join(content))
        self._preview.select(detail, self._bridge.controller.generation)
        self._visible_timer.start()

    def _navigate(self, item):
        target = item.data(Qt.ItemDataRole.UserRole)
        if target is None or self._details is None:
            return
        self._related_key = self._details.row.key
        self._select_after_search = target.key
        self._view.setCurrentIndex(self._view.findData(target.view))
        self._tabs.setCurrentIndex(1 if target.role in {"head", "facial_detail", "hair", "beard"} else 0)
        for combo in self._filters.values():
            combo.setCurrentIndex(0)
        if target.role in {"unclassified", "facial_detail", "hair", "beard"}:
            self._set_filter("role", target.role)
        self._search_edit.setText(target.path)
        self._relation_banner.setText("Related results · Show all results")
        self._relation_banner.setVisible(True)
        self._queue_search()

    def _clear_filters(self):
        self._related_key = None
        self._relation_banner.setVisible(False)
        self._search_edit.clear()
        for combo in self._filters.values():
            combo.setCurrentIndex(0)
        self._set_filter("source_group", "humanoid")
        self._queue_search()

    def _reset_view(self):
        self._host.request_canonical_view()

    def _page(self, direction):
        self._page_start = max(0, self._page_start + direction * 72)
        self._cancel("scope")
        self._search(keep_prepared=True)

    def _scope(self, related):
        if self._details is None:
            return
        self._cancel("scope")
        self._requests["scope"] = self._service.scope_character_catalog(CharacterCatalogScopeRequest(
            self._session_id, self._details.row.key, related), ui_generation=self._bridge.controller.generation)
        self._buttons()

    def _copy_path(self):
        if self._details is not None:
            QApplication.clipboard().setText(self._details.row.path)

    def _open_npc_finder(self):
        if self._details is not None and self._details.appearance_path:
            from cdmw.ui.npc_finder.dialog import show_npc_finder
            show_npc_finder(self._window, query=self._details.appearance_path)

    def _export_busy(self):
        return self._export_pending is not None or self._export_thread is not None

    def _export_default_dir(self):
        default = ""
        if self._settings is not None:
            default = str(self._settings.value("ui/character_finder/export_dir", "") or "")
        if not default:
            settings_path = getattr(getattr(self._window, "shell", None), "settings_file_path", None)
            default = str(Path(settings_path).parent / "character_export") if settings_path else ""
        return default

    def _begin_export(self, key, output_dir):
        if self._settings is not None:
            self._settings.setValue("ui/character_finder/export_dir", output_dir)
        if self._export_preparation is None:
            from cdmw.ui.character_finder.preview_preparation import CharacterPreviewPreparation
            self._export_preparation = CharacterPreviewPreparation(self._service, self)
            self._export_preparation.ready.connect(self._export_prepared)
            self._export_preparation.failed.connect(self._export_failed)
        self._export_token += 1
        self._export_pending = (key, Path(output_dir))
        self._buttons()

    def _start_export(self):
        if self._closing or self._invalid or self._details is None or self._export_busy():
            return
        detail = self._details
        output_dir = QFileDialog.getExistingDirectory(self, "Export FBX", self._export_default_dir())
        if not output_dir or self._closing or self._details is not detail:
            return
        self._look_export = None
        self._begin_export(detail.row.key, output_dir)
        self._status.setText("Preparing files for export…")
        self._export_preparation.start(character_preview_detail(detail), self._export_token)

    def _find_creator_folder(self):
        from cdmw.ui.character_finder.creator_look import character_creator_folder
        edit = getattr(getattr(self._window, "archive", None), "archive_package_root_edit", None)
        try:
            return character_creator_folder(edit.text() if edit is not None else "")
        except OSError:
            return None

    def _start_kliff_look(self):
        if self._closing or self._invalid or self._creator_folder is None or self._export_busy():
            return
        from cdmw.domain.character_creator import (
            SUPPORTED_CHARACTER_CREATOR_VERSIONS, CharacterCreatorError, UnsupportedCharacterCreatorVersion,
        )
        from cdmw.ui.character_finder.creator_look import read_kliff_look
        try:
            look = read_kliff_look(self._creator_folder)
        except UnsupportedCharacterCreatorVersion as error:
            supported = ", ".join(SUPPORTED_CHARACTER_CREATOR_VERSIONS)
            QMessageBox.warning(self, "Kliff's Character Creator look",
                f"Character Creator {error.version or '?'} is not supported yet. CDMW reads the files of version "
                f"{supported}; a newer version may number its menus differently.")
            return
        except CharacterCreatorError as error:
            QMessageBox.warning(self, "Kliff's Character Creator look", str(error))
            return
        output_dir = QFileDialog.getExistingDirectory(self, "Export Kliff's Character Creator look",
                                                      self._export_default_dir())
        if not output_dir or self._closing or self._export_busy():
            return
        if self._look_preparation is None:
            from cdmw.ui.character_finder.creator_look import KliffLookPreparation
            self._look_preparation = KliffLookPreparation(self._service, self)
            self._look_preparation.ready.connect(self._kliff_look_resolved)
            self._look_preparation.failed.connect(self._export_failed)
            self._look_preparation.progress.connect(self._kliff_look_progress)
        from cdmw.domain.character_creator import KLIFF_LOOK_KEY
        self._begin_export(KLIFF_LOOK_KEY, output_dir)
        self._look_export = (look, ())
        self._status.setText("Reading Kliff's Character Creator look…")
        self._look_preparation.start(self._session_id, look, self._export_token)

    def _kliff_look_progress(self, token, stage):
        if not self._closing and token == self._export_token:
            self._status.setText(stage)

    def _kliff_look_resolved(self, token, detail, notes):
        if self._closing or token != self._export_token or self._look_export is None:
            return
        self._look_export = (self._look_export[0], tuple(notes))
        self._status.setText("Preparing files for export…")
        self._export_preparation.start(detail, token)

    def _export_prepared(self, token, inputs):
        if token != self._export_token:
            return
        pending, self._export_pending = self._export_pending, None
        if pending is None or self._closing:
            self._buttons()
            return
        if not inputs.dependencies_complete:
            self._export_failed(token, "Export needs the selection's complete file set; its details are bounded.")
            return
        from cdmw.workers.character_finder_export_worker import CharacterFinderExportWorker
        from cdmw.services.settings_service import read_mesh_export_texture_limit

        worker = CharacterFinderExportWorker(token, inputs, pending[1],
                                             texture_max_dimension=read_mesh_export_texture_limit(self._settings))
        thread = QThread(self)
        self._export_thread, self._export_worker = thread, worker
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(self._export_completed)
        worker.failed.connect(self._export_failed)
        worker.progress.connect(self._export_progress)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(self._export_thread_finished)
        self._status.setText("Exporting FBX…")
        thread.start()

    def _export_progress(self, token, completed, total):
        if not self._closing and token == self._export_token and total:
            self._status.setText(f"Exporting FBX… {completed} of {total} models")

    def _export_completed(self, token, result):
        if self._closing or token != self._export_token:
            return
        if self._look_export is not None:
            look, notes = self._look_export
            self._look_export = None
            self._kliff_look_completed(look, notes, result)
            return
        lines = []
        for model in result.models:
            lines.append(f"<b>{escape(Path(model.path).name)}</b>")
            lines.extend(escape(note) for note in model.notes)
        total = len(result.models)
        self._status.setText(f"Exported {result.exported_count} of {total} models to {result.output_dir}")
        QMessageBox.information(self, "Export FBX",
            f"<p>Exported {result.exported_count} of {total} models to {escape(result.output_dir)}.</p>"
            + "<p>" + "<br>".join(lines) + "</p>")

    def _kliff_look_completed(self, look, notes, result):
        from cdmw.ui.character_finder.creator_look import look_report_lines
        total = len(result.models)
        self._status.setText(f"Exported {result.exported_count} of {total} models of Kliff's look to {result.output_dir}")
        parts = []
        for part in look.parts:
            models = [model for model in result.models if model.component == part.prefab]
            if not models:
                continue
            lines = [f"<b>{escape(LOOK_PART_LABELS[part.slot])}</b>: {escape(part.prefab)}"]
            for model in models:
                name = escape(Path(model.path).name)
                lines.append(f"FBX written for {name}" if model.exported else f"No FBX written for {name}")
                lines.extend(escape(note) for note in model.notes)
            parts.append("<p>" + "<br>".join(lines) + "</p>")
        report = "<br>".join(escape(line) for line in (*look_report_lines(look), *notes))
        QMessageBox.information(self, "Kliff's Character Creator look",
            f"<p>Exported {result.exported_count} of {total} models to {escape(result.output_dir)}.</p>"
            + "".join(parts) + f"<p>{report}</p>")

    def _export_failed(self, token, message):
        if token != self._export_token:
            return
        self._export_pending = None
        self._look_export = None
        if not self._closing:
            self._status.setText(f"Export failed: {message}")
            self._buttons()

    def _export_thread_finished(self):
        thread = self._export_thread
        self._export_thread, self._export_worker = None, None
        if thread is not None:
            thread.deleteLater()
        if not self._closing:
            self._buttons()

    def _hair_model(self):
        from cdmw.domain.hair_characters import HAIR_CHARACTERS
        if self._details is None:
            return None
        models = [item for item in self._details.models if any(p.accepts_hair(item.path) for p in HAIR_CHARACTERS)]
        return models[0] if len(models) == 1 else None

    def _start_hair(self, mode):
        if self._closing or self._invalid or self._details is None:
            return
        from cdmw.domain.hair_characters import character_for_appearance, unique_hair_character
        from cdmw.ui.mesh_editor.hair_flow import start_hair_workflow
        model = self._hair_model()
        profile = character_for_appearance(self._details.appearance_path)
        if profile is None and model is not None:
            profile = unique_hair_character(model.path)
        shell = self._window.shell
        tab = shell.mesh_editor_tab
        start_hair_workflow(tab, mode, character=profile.name if profile else None,
                            target_path=model.path if model else "")
        shell._activate_tool_widget(tab)
        self.hide()

    def _visible(self):
        if self._closing or self._invalid or "search" in self._requests:
            return
        viewport = self._grid.viewport().rect()
        visible = {key for key, item in self._items.items() if self._grid.visualItemRect(item).intersects(viewport)}
        rows = [self._rows[key] for key in self._items if key in visible]
        rows.extend(self._rows[key] for key in self._items if key not in visible)
        self._preview.visible(rows, session_id=self._session_id, generation=self._bridge.controller.generation,
            priority_keys=visible or None)

    def eventFilter(self, watched, event):
        if watched is self._grid.viewport() and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            if hasattr(self, "_visible_timer"):
                self._visible_timer.start()
        return super().eventFilter(watched, event)

    def _package_ready(self, key, result):
        if self._closing or key != self._selected_key():
            return
        self._pending_package = (key, result)
        self._preview_status.setText("Opening interactive preview…")
        self._preview_busy.show()
        if not self._host.load_package(result.package_path, reset_view=True):
            self._preview_failed(key, "The interactive preview could not load this package.")
            return
        # The viewport may already show this package: the same row selected again
        # after a search or a page reload. It then loads nothing and says nothing,
        # so "Opening interactive preview" stayed up for good.
        controller = self._host.controller
        applied_path = str(getattr(controller, "applied_package_path", "") or "")
        applied = int(getattr(controller, "applied_package_generation", 0) or 0)
        if (applied > 0 and applied == int(getattr(controller, "package_generation", -1))
                and applied_path and Path(applied_path) == Path(result.package_path)):
            self._package_applied(applied_path, applied)

    def _package_applied(self, path, _generation):
        pending = self._pending_package
        if self._closing or pending is None or pending[0] != self._selected_key():
            return
        key, result = pending
        if Path(path) != Path(result.package_path):
            return
        self._shown_key = key
        self._preview_busy.hide()
        self._stop_preview_slow_timer()
        self._underwear_parts = result.underwear_submesh_indices
        self._show_underwear.setEnabled(bool(self._underwear_parts))
        self._apply_underwear_visibility()
        status = STATUS_LABELS.get(result.status, result.status)
        if self._details and self._details.row.embedded_face:
            status += " · Embedded face; preview uses the owning body."
        self._preview_status.setText(status)
        if result.notes:
            self._evidence.append("<p><b>Preview details</b></p>" + "".join("<p>" + escape(note) + "</p>" for note in result.notes))

    def _package_failed(self, _path, _generation, message):
        if self._pending_package and Path(_path) == Path(self._pending_package[1].package_path):
            self._preview_failed(self._pending_package[0], message)

    def _apply_underwear_visibility(self):
        if self._shown_key and not self._closing:
            self._host.set_hidden_source_submeshes(() if self._show_underwear.isChecked() else self._underwear_parts)

    def _thumbnail_icon(self, path):
        icon = self._thumbnail_icons.get(path)
        if icon is None:
            icon = QIcon(path)
            if icon.isNull():
                return icon
            self._thumbnail_icons[path] = icon
        self._thumbnail_icons.move_to_end(path)
        while len(self._thumbnail_icons) > 72 * CHARACTER_FINDER_CACHED_PAGES:
            self._thumbnail_icons.popitem(last=False)
        return icon

    def _thumbnail_ready(self, key, result):
        if self._closing:
            return
        if result.thumbnail_path:
            self._thumbs[key] = result.thumbnail_path
            self._thumbs.move_to_end(key)
            while len(self._thumbs) > 72 * CHARACTER_FINDER_CACHED_PAGES:
                self._thumbs.popitem(last=False)
            icon = self._thumbnail_icon(result.thumbnail_path)
            item = self._items.get(key)
            if item and key in self._card_states and not self._invalid:
                item.setIcon(icon)
                self._card_states[key] = "ready"
                self._card_caption(key, STATUS_LABELS.get(result.status, result.status))
                self._update_loading()

    def _card_caption(self, key, status, message=""):
        item = self._items[key]
        row = self._rows[key]
        text = row.label + "\n" + ROLE_LABELS.get(row.role, row.role) + "\n" + status
        text += "\nEmbedded face" if row.embedded_face else ""
        # UiLocalizer retains the English list-item source at this role.
        item.setData(int(Qt.ItemDataRole.UserRole) + 1000, text)
        item.setText(text)
        item.setData(THUMBNAIL_ACTIVITY_ROLE, self._card_states.get(key))
        item.setToolTip(row.label + "\n" + row.path + "\n" + row.evidence + "\n" + (message or status))

    def _preview_progress(self, key, stage, completed, total):
        if self._closing or self._invalid or key not in self._card_states:
            return
        text = PREVIEW_STAGES.get(stage, "Preparing preview…")
        if total > 0 and stage == "finding_files":
            text = f"Finding model files… · {completed:,}/{total:,}"
        elif total > 0 and stage == "preparing_files":
            text = f"Preparing model files… · {completed:,}/{total:,}"
        # A cached image stays usable while its selected 3D package is rebuilt.
        if self._card_states[key] != "ready":
            self._card_states[key] = stage
            self._card_caption(key, text)
            self._update_loading()
        if key == self._selected_key() and not self._preview_busy.isHidden() and self._pending_package is None:
            self._preview_last_stage = str(stage or "")
            self._preview_last_completed = int(completed or 0)
            self._preview_last_total = int(total or 0)
            elapsed = (
                max(0.0, time.perf_counter() - self._preview_started_at)
                if self._preview_started_at > 0.0
                else 0.0
            )
            if elapsed >= SLOW_OPERATION_NOTICE_THRESHOLD_SECONDS:
                self._update_preview_slow_notice()
            else:
                self._preview_status.setText(text)

    def _update_loading(self):
        states = tuple(self._card_states.values())
        total = len(states)
        ready, failed, queued = states.count("ready"), states.count("failed"), states.count("queued")
        active = total - ready - failed - queued
        self._loading_summary.setText(
            f"Thumbnails: {ready}/{total} ready · {active} loading · {queued} queued · {failed} unavailable" if total else "")
        self._page_progress.setRange(0, max(1, total))
        self._page_progress.setValue(ready + failed)
        self._page_progress.setVisible(total > 0)
        if active and not self._loading_timer.isActive():
            self._loading_timer.start()
        elif not active:
            self._loading_timer.stop()

    def _reset_loading(self):
        self._loading_timer.stop()
        self._card_states.clear()
        self._loading_summary.clear()
        self._page_progress.hide()
        self._preview_busy.hide()

    def _preview_failed(self, key, message):
        if not self._closing and key == self._selected_key():
            self._preview_busy.hide()
            self._stop_preview_slow_timer(show_retry=True)
            suffix = " The previous preview is still shown." if self._shown_key and self._shown_key != key else ""
            self._preview_status.setText(message + suffix)
        if not self._closing and key in self._card_states and self._card_states[key] != "ready":
            self._card_states[key] = "failed"
            self._card_caption(key, "Preview unavailable", message)
            self._update_loading()

    def _failed(self, request, error):
        kind = next((kind for kind, token in self._requests.items() if token == request), None)
        if kind is not None and not self._closing:
            self._requests.pop(kind)
            if kind == "prefetch":
                if self._prefetch_search is not None:
                    self._prefetch_failed.add(self._prefetch_search)
                self._prefetch_search = None
                self._preload_next_page()
                return
            if kind == "detail":
                self._preview_failed(self._selected_key(), str(getattr(error, "message", error)))
            self._status.setText(str(getattr(error, "message", error)))
            self._buttons()

    def _progress(self, request, update):
        if request in self._requests.values() and request != self._requests.get("prefetch") and not self._closing:
            self._status.setText((update.current_item or "Indexing bodies and faces…") +
                                 (f" · {update.completed:,}/{update.total:,}" if update.total else ""))

    def _buttons(self):
        busy = bool(self._requests.get("search") or self._requests.get("build") or self._requests.get("scope"))
        self._previous.setEnabled(not busy and not self._invalid and self._page_start > 0)
        self._next_button.setEnabled(not busy and not self._invalid and self._page_start + 72 < self._total)
        for button in (self._exact, self._related, self._copy):
            button.setEnabled(self._details is not None and not busy and not self._invalid)
        self._open_npc.setEnabled(self._details is not None and bool(self._details.appearance_path) and not self._invalid
                                  and bool(getattr(self._service, "npc_catalog_available", False)))
        self._export.setEnabled(self._details is not None and bool(self._details.models) and not busy
                                and not self._invalid and not self._export_busy())
        self._kliff_look.setEnabled(self._creator_folder is not None and not self._invalid and not self._export_busy())
        for button in (self._create_hair, self._edit_hair):
            from cdmw.domain.hair_characters import character_for_appearance
            compatible = self._hair_model() is not None or (self._details is not None and character_for_appearance(self._details.appearance_path) is not None)
            button.setEnabled(compatible and not busy and not self._invalid)

    def _session_changed(self, session):
        if session.session_id != self._session_id or session.fingerprint != self._fingerprint:
            self._invalidate("The archive changed. Close and reopen this finder for the current catalogue.")

    def _worker_crashed(self, message):
        self._invalidate(message)

    def _invalidate(self, message):
        self._invalid = True
        self._search_timer.stop()
        self._visible_timer.stop()
        for kind in tuple(self._requests):
            self._cancel(kind)
        self._preview.clear_page()
        self._reset_loading()
        self._search_cache.clear()
        self._thumbs.clear()
        self._thumbnail_icons.clear()
        self._status.setText(message)
        self._buttons()

    def iter_shutdown_workers(self):
        yield from self._preview.iter_shutdown_workers()
        if self._export_thread is not None:
            yield "character_finder_export", self._export_thread, self._export_worker

    def request_shutdown(self):
        self.close()

    def _shutdown(self):
        if self._closing:
            return
        self._save()
        self._closing = True
        self._reset_loading()
        self._stop_preview_slow_timer()
        self._search_timer.stop()
        self._visible_timer.stop()
        for kind in tuple(self._requests):
            self._cancel(kind)
        self._preview.shutdown()
        if self._export_preparation is not None:
            self._export_preparation.cancel()
        if self._look_preparation is not None:
            self._look_preparation.cancel()
        self._export_pending = None
        self._look_export = None
        if self._export_worker is not None:
            self._export_worker.stop()
        self._host.controller.shutdown()
        for signal, slot in ((self._service.result_ready, self._result), (self._service.request_failed, self._failed),
                             (self._service.progress, self._progress), (self._service.session_published, self._session_changed),
                             (self._service.worker_crashed, self._worker_crashed)):
            signal.disconnect(slot)
        self._release_timer.start()

    def done(self, result):
        self._shutdown()
        super().done(result)

    def closeEvent(self, event):
        self._shutdown()
        super().closeEvent(event)

    def _release(self):
        if not self._closing or self._preview.busy or self._export_thread is not None:
            return
        if any(p.state() != QProcess.ProcessState.NotRunning for p in self.findChildren(QProcess)):
            return
        self._release_timer.stop()
        if self._warmup is not None:
            self._warmup.resume(self)
        retained = getattr(self._window, "_character_finder_dialogs", None)
        if retained is not None:
            retained.discard(self)
        self.deleteLater()


def show_character_finder(window):
    service = getattr(window.archive, "archive_catalogue_service", None)
    if service is None or not service.character_catalog_available:
        QMessageBox.information(window, "Body & Face Finder",
            "Body & Face Finder requires an updated archive helper. Rebuild the archive worker or install a current CDMW build, then reopen the archives.")
        return
    retained = getattr(window, "_character_finder_dialogs", None)
    if retained is None:
        retained = set()
        setattr(window, "_character_finder_dialogs", retained)
    for dialog in retained:
        if not dialog._closing and not dialog._invalid:
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
            return dialog
    dialog = CharacterFinderDialog(window)
    retained.add(dialog)
    dialog.show()
    return dialog
