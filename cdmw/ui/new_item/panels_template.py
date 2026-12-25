"""New Item Studio, panel 1: choose the template item."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QGroupBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.ui.new_item.controller import NewItemStudioController
#: How long keyboard row navigation waits before it takes a row as chosen. Long enough
#: that arrow-keying through the list passes rows without rebuilding five steps at each
#: one. An explicit mouse click commits immediately through ``_apply_clicked_pick``.
_SETTLE_MS = 180
_MATCH_PAGE_SIZE = 60


class TemplatePanel(QGroupBox):
    """A search box over equipment items; picking one fixes the class the clone inherits."""

    open_archive_entry_requested = Signal(str)
    #: A Recent items entry (``RecentItem``) to open, or its id to take off the list.
    recent_open_requested = Signal(object)
    recent_remove_requested = Signal(str)

    def __init__(self, controller: NewItemStudioController, parent=None) -> None:
        super().__init__("1. Template", parent)
        self._controller = controller
        self._syncing = False
        self._match_options: list[tuple[int, str, str, str]] = []
        self._requested_row_count = _MATCH_PAGE_SIZE
        self._preferred_match_key: Optional[int] = None
        self._matches_snapshot = None
        self._sort_column = -1
        self._sort_order = Qt.SortOrder.AscendingOrder
        self._column_widths_initialized = False
        self._resizing_match_columns = False
        layout = QVBoxLayout(self)
        self.workspace_layout = QHBoxLayout()
        self.workspace_layout.setContentsMargins(0, 0, 0, 0)
        self.workspace_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.workspace_splitter.setChildrenCollapsible(False)
        self.workspace_layout.addWidget(self.workspace_splitter)
        self.selection_column = QWidget(self)
        # The list needs no more than this for its columns; the 3D view gets the rest.
        self.selection_column.setProperty("paneWidth", 780)
        selection_layout = QVBoxLayout(self.selection_column)
        selection_layout.setContentsMargins(0, 0, 6, 0)
        selection_layout.setSpacing(6)
        self._build_recent_row(selection_layout)
        row = QHBoxLayout()
        row.addWidget(QLabel("Find:"))
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Item name, internal name or key")
        self.filter_edit.textChanged.connect(self._refresh_matches)
        row.addWidget(self.filter_edit, 1)
        self.category = QComboBox()
        self.category.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.category.setMinimumContentsLength(16)
        self.category.setMaximumWidth(260)
        self.category.setToolTip("Filter by the game's equipment category or an explicit equipment subcategory. All equipment includes equipment outside those groups.")
        self.category.currentIndexChanged.connect(self._category_changed)
        row.addWidget(self.category)
        # Who wears the template (P8): playable characters, horses, pets, ships and so on.
        self.worn_by = QComboBox()
        self.worn_by.setObjectName("new_item_template_worn_by")
        self.worn_by.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.worn_by.setMinimumContentsLength(12)
        self.worn_by.setMaximumWidth(220)
        self.worn_by.setToolTip("Worn by: show only templates for playable characters, horses, pets, ridable creatures, the dragon, ships, wagons or the war machine.")
        self.worn_by.currentIndexChanged.connect(self._refresh_matches)
        self.worn_by_label = QLabel("Worn by:")
        self.worn_by_label.setBuddy(self.worn_by)
        row.addWidget(self.worn_by_label)
        row.addWidget(self.worn_by)
        # Paintings are not cloned through the equipment steps; they have a template of their own.
        self.painting_button = QPushButton("New painting (Experimental)...")
        self.painting_button.setObjectName("new_item_new_painting")
        self.painting_button.setToolTip("Add your own pictures as new paintings in a DMM mod, each in a frame of the game.")
        self.painting_button.clicked.connect(self._open_painting_dialog)
        self._painting_dialog = None
        row.addWidget(self.painting_button)
        selection_layout.addLayout(row)
        self.compatibility = QLabel()
        self.compatibility.setWordWrap(True)
        selection_layout.addWidget(self.compatibility)
        from cdmw.ui.new_item.wearer_editor import WearerEditor
        self.wearers = WearerEditor(controller, self)
        self.matches = QTreeWidget()
        self.matches.setColumnCount(5)
        self.matches.setHeaderLabels(["Internal Name", "Item Name", "Key", "Type", "Authoring"])
        self.matches.setRootIsDecorated(False)
        self.matches.setUniformRowHeights(True)
        self.matches.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.matches.setAllColumnsShowFocus(True)
        self.matches.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.matches.setProperty("cdmw_disable_auto_column_fill", True)
        header = self.matches.header()
        header.setStretchLastSection(False)
        # Keep logical columns and their data/sort contracts; lead visually with the
        # readable item name rather than the internal table identifier.
        header.moveSection(header.visualIndex(1), 0)
        for column in range(self.matches.columnCount()):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        header.setSectionsClickable(True)
        # Until a heading is clicked the list follows the in-game name, exact matches first.
        header.setSortIndicator(1, Qt.SortOrder.AscendingOrder)
        header.setSortIndicatorShown(True)
        header.setSortIndicatorClearable(False)
        header.setToolTip("Click a column heading to sort; click it again to reverse the order.")
        header.sectionClicked.connect(self._sort_matches_by_column)
        header.sectionResized.connect(self._match_column_resized)
        self.matches.setMinimumHeight(160)
        self.matches.currentItemChanged.connect(self._pick)
        self.matches.itemClicked.connect(self._apply_clicked_pick)
        self.matches.customContextMenuRequested.connect(self._show_match_context_menu)
        self.matches.verticalScrollBar().valueChanged.connect(self._load_more_matches)
        self._column_fit_timer = QTimer(self)
        self._column_fit_timer.setSingleShot(True)
        self._column_fit_timer.timeout.connect(self._fit_match_columns_to_viewport)
        self._matches_viewport = self.matches.viewport()
        self._matches_viewport.installEventFilter(self)
        # Choosing a template rebuilds five steps, which is ~100 ms of work that has to
        # happen; arrow-keying down the list asked for it once per row it passed through.
        # The list still moves at once (Qt owns that); navigation waits for the reader to
        # settle on one, while an explicit mouse click takes that row immediately.
        self._pick_timer = QTimer(self)
        self._pick_timer.setSingleShot(True)
        self._pick_timer.setInterval(_SETTLE_MS)
        self._pick_timer.timeout.connect(self._apply_pick)
        self._pending_key: Optional[int] = None
        selection_layout.addWidget(self.matches, 1)
        self.workspace_splitter.addWidget(self.selection_column)
        self.preview_group = QGroupBox("Preview")
        self.preview_group.setMinimumHeight(340)
        preview_layout = QVBoxLayout(self.preview_group)
        self.preview_holder = QWidget(self.preview_group)
        self.preview_holder_layout = QVBoxLayout(self.preview_holder)
        self.preview_holder_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.addWidget(self.preview_holder, 1)
        self.preview_status = QLabel("")
        self.preview_status.setObjectName("new_item_intro")
        self.preview_status.setWordWrap(True)
        preview_layout.addWidget(self.preview_status)
        preview_layout.addWidget(self.wearers)
        self.workspace_splitter.addWidget(self.preview_group)
        self.workspace_splitter.setStretchFactor(0, 3)
        self.workspace_splitter.setStretchFactor(1, 2)
        self.workspace_splitter.setSizes((720, 480))
        layout.addLayout(self.workspace_layout, 1)
        self._preview = None
        controller.template_search_ready.connect(self._show_matches)
        controller.template_changed.connect(self._show_template)
        controller.snapshot_ready.connect(self._refresh_categories)
        self._refresh_categories()

    def _build_recent_row(self, layout) -> None:
        """The items worked on last; hidden until there is one."""

        self.recent_row = QWidget(self.selection_column)
        row = QHBoxLayout(self.recent_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel("Recent items:"))
        self.recent = QComboBox()
        self.recent.setObjectName("new_item_recent")
        self.recent.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.recent.setMinimumContentsLength(24)
        self.recent.setToolTip("CDMW keeps the settings of the last 20 items you worked on, finished or not.")
        # The newest item stays chosen until someone picks another one.
        self._recent_picked = False
        self.recent.activated.connect(lambda _row: setattr(self, "_recent_picked", True))
        row.addWidget(self.recent, 1)
        self.recent_open = QPushButton("Open")
        self.recent_open.setObjectName("new_item_recent_open")
        self.recent_open.clicked.connect(lambda: self.recent_open_requested.emit(self.recent.currentData()))
        row.addWidget(self.recent_open)
        self.recent_remove = QPushButton("Remove from List")
        self.recent_remove.setObjectName("new_item_recent_remove")
        self.recent_remove.clicked.connect(
            lambda: self.recent_remove_requested.emit(self.recent.currentData().item_id))
        row.addWidget(self.recent_remove)
        self.recent_row.hide()
        layout.addWidget(self.recent_row)

    def show_recent(self, items) -> None:
        from cdmw.services.new_item_recent import saved_text

        chosen = getattr(self.recent.currentData(), "item_id", "") if self._recent_picked else ""
        self._recent_picked = any(item.item_id == chosen for item in items)
        self.recent.clear()
        for item in items:
            self.recent.addItem(" · ".join(dict.fromkeys((item.title, item.template_name, saved_text(item.saved_at)))), item)
            if item.item_id == chosen:
                self.recent.setCurrentIndex(self.recent.count() - 1)
        self.recent_row.setVisible(bool(items))

    def _open_painting_dialog(self) -> None:
        from cdmw.ui.new_item.painting_dialog import PaintingDialog

        if self._painting_dialog is None:
            self._painting_dialog = PaintingDialog(self._controller, self)
        else:
            self._painting_dialog.reload_frames()
        self._painting_dialog.open()

    def iter_shutdown_workers(self):
        """New painting's 3D view builds, for CDMW's exit."""
        if self._painting_dialog is not None:
            return tuple(self._painting_dialog.iter_shutdown_workers())
        return ()

    def request_shutdown(self) -> None:
        if self._painting_dialog is not None:
            self._painting_dialog.request_shutdown()

    def _refresh_categories(self):
        snapshot = self._controller.snapshot
        with QSignalBlocker(self.category):
            prior = self.category.currentData()
            self.category.clear()
            groups = snapshot.item_groups if snapshot else ()
            equipment = next((g for g in groups if g.name == "ItemGroup_Category_Equipment"), None)
            if equipment:
                self.category.addItem("Game equipment", equipment.key)
            self.category.addItem("All equipment", None)
            from cdmw.services.new_item_template_search import USABLE_ITEMS_CATEGORY
            self.category.addItem("Usable items", USABLE_ITEMS_CATEGORY)
            for group in groups:
                if group.name.startswith("ItemGroup_SubCategory_Equip_"):
                    self.category.addItem(group.name.removeprefix("ItemGroup_SubCategory_Equip_"), group.key)
            if prior is not None and self.category.findData(prior) >= 0:
                self.category.setCurrentIndex(self.category.findData(prior))
        self._refresh_worn_by()
        if snapshot:
            descriptor = snapshot.iteminfo.descriptor
            self.compatibility.setText(f"{descriptor['layout'].capitalize()} item tables · {len(snapshot.rows):,} items · {len(snapshot.languages)} languages")
            details = [f"{name}: {pair.payload_entry.path}\n{pair.payload_entry.pamt_path}" for name, pair in (
                ("ItemInfo", snapshot.iteminfo), ("StoreInfo", snapshot.storeinfo), ("StringInfo", snapshot.stringinfo))]
            if snapshot.sources and snapshot.sources.obsolete_packages:
                details.append("Excluded legacy packages (preserved for rebuilding):\n" + "\n".join(sorted(snapshot.sources.obsolete_packages)))
                self.compatibility.setText(self.compatibility.text() + " · Legacy mods excluded")
            self.compatibility.setToolTip("\n\n".join(details))
        self._refresh_matches()

    def _refresh_worn_by(self) -> None:
        """All, then each wearer kind that has templates, with how many it has."""

        from cdmw.ui.new_item.wearer_labels import kind_label

        snapshot = self._controller.snapshot
        with QSignalBlocker(self.worn_by):
            prior = self.worn_by.currentData()
            self.worn_by.clear()
            self.worn_by.addItem("All", None)
            counts = snapshot.template_search_catalogue().wearer_kind_counts() if snapshot is not None else {}
            for kind, count in counts.items():
                self.worn_by.addItem(f"{kind_label(kind)} ({count:,})", kind)
            if prior is not None and self.worn_by.findData(prior) >= 0:
                self.worn_by.setCurrentIndex(self.worn_by.findData(prior))
        self._sync_worn_by_enabled()

    def _sync_worn_by_enabled(self) -> None:
        # Usable items are worn by no one: under that category the filter is All and off.
        from cdmw.services.new_item_template_search import USABLE_ITEMS_CATEGORY

        usable = self.category.currentData() == USABLE_ITEMS_CATEGORY
        if usable and self.worn_by.currentIndex() != 0:
            with QSignalBlocker(self.worn_by):
                self.worn_by.setCurrentIndex(0)
        self.worn_by.setEnabled(not usable and self.worn_by.count() > 1)

    def _category_changed(self, *_args) -> None:
        self._sync_worn_by_enabled()
        self._refresh_matches()

    def _worn_by_kinds(self):
        kind = self.worn_by.currentData() if self.worn_by.isEnabled() else None
        return frozenset({kind}) if kind else None

    def mount_preview(self, preview: QWidget) -> None:
        """Keep the one resident item viewport under the selected template."""

        if self._preview is not preview:
            self._preview = preview
            preview.status_changed.connect(self.preview_status.setText)
        parent = preview.parentWidget()
        if parent is not self.preview_holder:
            # Let PySide retire the old layout-item binding before Qt reparents.
            if parent is not None and parent.layout() is not None:
                parent.layout().removeWidget(preview)
            self.preview_holder_layout.addWidget(preview, 1)

    def _refresh_matches(self, *_args, debounce=True, visible_count=_MATCH_PAGE_SIZE, preferred_key=None) -> None:
        # Supersede both search work and an arrow-key selection from the old results
        # immediately; keep the current rows usable until the new query is ready.
        self._pick_timer.stop()
        self._pending_key = None
        self._requested_row_count = visible_count
        self._preferred_match_key = preferred_key
        if self._matches_snapshot is not self._controller.snapshot:
            self._show_matches([])
        self._controller.request_template_search(
            self.filter_edit.text(), group_key=self.category.currentData(),
            sort_column=self._sort_column,
            descending=self._sort_order == Qt.SortOrder.DescendingOrder,
            debounce=debounce,
            wearer_kinds=self._worn_by_kinds(),
        )

    def _show_matches(self, options) -> None:
        self._pick_timer.stop()
        self._pending_key = None
        self._syncing = True
        try:
            self.matches.clear()
            self._matches_snapshot = self._controller.snapshot
            self._match_options = options
            preferred_key = self._controller.draft.template_key if self._preferred_match_key is None else self._preferred_match_key
            self._append_match_rows(self._requested_row_count, preferred_key=preferred_key)
        finally:
            self._syncing = False

    def _append_match_rows(self, count: int = _MATCH_PAGE_SIZE, *, preferred_key: Optional[int] = None) -> None:
        start = self.matches.topLevelItemCount()
        end = min(start + count, len(self._match_options))
        for key, internal_name, item_name, equip in self._match_options[start:end]:
            item = QTreeWidgetItem([internal_name, item_name or "-", str(key), equip, self._capability_label(key)])
            if not item_name:
                item.setToolTip(1, "No localized item name. The internal identifier is shown separately.")
            item.setData(0, Qt.UserRole, key)
            snapshot = self._controller.snapshot
            if snapshot:
                row = snapshot.rows[key]
                if row.enchant_levels:
                    item.setToolTip(3, f"Stats · Prices · Sockets · Inherent bonuses\n{snapshot.iteminfo.payload_entry.pamt_path}")
                else:
                    item.setToolTip(3, self._capability_label(key) + "\n" + str(snapshot.iteminfo.payload_entry.pamt_path))
                item.setToolTip(4, item.toolTip(3))
            self.matches.addTopLevelItem(item)
            if key == preferred_key:
                self.matches.setCurrentItem(item)

    def _load_more_matches(self, value: int) -> None:
        if self._syncing or self.matches.topLevelItemCount() >= len(self._match_options):
            return
        scroll_bar = self.matches.verticalScrollBar()
        threshold = scroll_bar.maximum() - max(1, scroll_bar.pageStep() // 3)
        if int(value) < threshold:
            return
        self._syncing = True
        try:
            self._append_match_rows()
        finally:
            self._syncing = False

    def _capability_label(self, key):
        snapshot = self._controller.snapshot
        row = snapshot.rows.get(key) if snapshot else None
        if row is None or row.stat_block_offset is None:
            return "Unsupported"
        return "Stats" if row.enchant_levels else "Prices / sockets"

    def _sort_matches_by_column(self, column: int) -> None:
        if self._syncing or not 0 <= int(column) < self.matches.columnCount():
            return
        column = int(column)
        if column == self._sort_column or self._sort_column < 0 and column == 1:
            self._sort_column = column
            self._sort_order = (
                Qt.SortOrder.DescendingOrder
                if self._sort_order == Qt.SortOrder.AscendingOrder
                else Qt.SortOrder.AscendingOrder
            )
        else:
            self._sort_column = column
            self._sort_order = Qt.SortOrder.AscendingOrder

        current = self.matches.currentItem()
        current_key = current.data(0, Qt.UserRole) if current is not None else None
        visible_count = max(_MATCH_PAGE_SIZE, self.matches.topLevelItemCount())
        self.matches.header().setSortIndicator(self._sort_column, self._sort_order)
        self.matches.header().setSortIndicatorShown(True)
        self._refresh_matches(
            debounce=False, visible_count=visible_count,
            preferred_key=current_key if isinstance(current_key, int) else None,
        )

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt virtual method
        if (
            hasattr(self, "_matches_viewport")
            and watched is self._matches_viewport
            and event.type() == QEvent.Type.Resize
        ):
            self._column_fit_timer.start(0)
        return super().eventFilter(watched, event)

    def _match_column_resized(self, column: int, _old_size: int, _new_size: int) -> None:
        if self._column_widths_initialized and not self._resizing_match_columns:
            self._fit_match_columns_to_viewport(changed_column=int(column))

    def _fit_match_columns_to_viewport(self, *, changed_column: int = -1) -> None:
        if self._resizing_match_columns:
            return
        available = self._matches_viewport.width()
        if available < 320:
            return
        header = self.matches.header()
        self._resizing_match_columns = True
        try:
            from cdmw.ui.layout_persistence import restore_header_layout

            if changed_column < 0 and restore_header_layout(header):
                self._column_widths_initialized = True
                return
            if not self._column_widths_initialized:
                key_width = max(80, round(available * 0.11))
                type_width = max(110, round(available * 0.17))
                capability_width = max(90, round(available * 0.12))
                name_width = max(120, available - key_width - type_width - capability_width)
                internal_width = round(name_width * 0.60)
                widths = (internal_width, name_width - internal_width, key_width, type_width, capability_width)
                for column, width in enumerate(widths):
                    header.resizeSection(column, width)
                self._column_widths_initialized = True
                return

            widths = [header.sectionSize(column) for column in range(self.matches.columnCount())]
            gap = available - sum(widths)
            if 0 <= changed_column < self.matches.columnCount():
                if gap > 2:
                    target = 0 if changed_column == self.matches.columnCount() - 1 else self.matches.columnCount() - 1
                    header.resizeSection(target, widths[target] + gap)
                return
            if abs(gap) <= 2:
                return
            remaining = available
            total = max(1, sum(widths))
            for column, width in enumerate(widths):
                fitted = remaining if column == len(widths) - 1 else max(
                    header.minimumSectionSize(),
                    round(available * width / total),
                )
                header.resizeSection(column, fitted)
                remaining -= fitted
        finally:
            self._resizing_match_columns = False

    def _pick(self, current: Optional[QTreeWidgetItem], _previous=None) -> None:
        if self._syncing or current is None:
            return
        key = current.data(0, Qt.UserRole)
        if isinstance(key, int) and key != self._controller.draft.template_key:
            self._pending_key = key
            self._pick_timer.start()

    def _apply_pick(self) -> None:
        """The row the reader stopped on, once they have stopped on it."""

        key, self._pending_key = self._pending_key, None
        if key is None or key == self._controller.draft.template_key:
            return
        if self.confirm_new_template():
            self._controller.set_template(key)
        else:
            self._mark_current_template()

    def confirm_new_template(self) -> bool:
        """Ask before another template clears what was already set up for this one."""

        if not self._controller.has_template_work:
            return True
        return QMessageBox.question(
            self, self.tr("Change the template?"),
            self.tr("Another template clears the stats, model, effect, recipes and other choices made for {value_0}. "
                    "Names, shops and game table edits stay.").format(value_0=self._controller.template_name()),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _mark_current_template(self) -> None:
        """Highlight the chosen template's row again, or none when it is not listed."""

        self._pick_timer.stop()
        self._pending_key = None
        wanted = self._controller.draft.template_key
        self._syncing = True
        try:
            for index in range(self.matches.topLevelItemCount()):
                item = self.matches.topLevelItem(index)
                if item.data(0, Qt.UserRole) == wanted:
                    self.matches.setCurrentItem(item)
                    return
            self.matches.setCurrentItem(None)
        finally:
            self._syncing = False

    def _apply_clicked_pick(self, current: QTreeWidgetItem, _column: int = 0) -> None:
        """Take an explicitly clicked row now; only row navigation needs settling."""

        if self._syncing:
            return
        key = current.data(0, Qt.UserRole)
        self._pick_timer.stop()
        self._pending_key = key if isinstance(key, int) and key != self._controller.draft.template_key else None
        self._apply_pick()

    def _copy_model_filename(self, template_key: int) -> None:
        entry = self._controller.template_primary_entry(int(template_key))
        if entry is not None:
            QApplication.clipboard().setText(entry.basename)

    def _open_model_in_archive(self, template_key: int) -> None:
        entry = self._controller.template_primary_entry(int(template_key))
        if entry is not None:
            self.open_archive_entry_requested.emit(entry.path)

    def _show_match_context_menu(self, position) -> None:
        item = self.matches.itemAt(position)
        if item is None:
            return
        # The menu acts on the row under the pointer; it must not choose that template.
        self._mark_current_template()
        key = item.data(0, Qt.UserRole)
        if not isinstance(key, int):
            return
        entry = self._controller.template_primary_entry(key)
        menu = QMenu(self)
        copy_action = menu.addAction("Copy Filename")
        copy_action.setEnabled(entry is not None)
        copy_action.triggered.connect(
            lambda _checked=False, template_key=key: self._copy_model_filename(template_key)
        )
        open_action = menu.addAction("Show in Browse Archives")
        open_action.setEnabled(entry is not None)
        open_action.triggered.connect(
            lambda _checked=False, template_key=key: self._open_model_in_archive(template_key)
        )
        menu.exec(self.matches.viewport().mapToGlobal(position))

    def apply_pending_pick(self) -> None:
        """Take the pending row now: leaving the step must not leave it unchosen."""

        if self._pick_timer.isActive():
            self._pick_timer.stop()
            self._apply_pick()

    def prefill(self, template_key: int) -> None:
        from cdmw.services.new_item_template_search import USABLE_ITEMS_CATEGORY

        self._pick_timer.stop()
        self._pending_key = None
        snapshot = self._controller.snapshot
        usable = False
        if snapshot is not None:
            catalogue = snapshot.template_search_catalogue()
            usable = int(template_key) in catalogue.category_members.get(USABLE_ITEMS_CATEGORY, frozenset())
        target_category = USABLE_ITEMS_CATEGORY if usable else None
        category_index = self.category.findData(target_category)
        if category_index < 0:
            category_index = self.category.findData(None)
        with QSignalBlocker(self.category):
            if category_index >= 0:
                self.category.setCurrentIndex(category_index)
        with QSignalBlocker(self.worn_by):
            self.worn_by.setCurrentIndex(0)
        self._sync_worn_by_enabled()
        with QSignalBlocker(self.filter_edit):
            self.filter_edit.setText(str(template_key))
        self._controller.set_template(template_key)
        self._refresh_matches(debounce=False)

    def _show_template(self, key: object) -> None:
        if key is None:
            self.preview_status.setText("")


__all__ = ["TemplatePanel"]
