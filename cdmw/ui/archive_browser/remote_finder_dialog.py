"""Lazy paged Item Finder dialog for the Full archive backend."""

from __future__ import annotations

from math import ceil
import re

from PySide6.QtCore import QEvent, QModelIndex, QRect, QSize, QThread, QTimer, Qt
from PySide6.QtGui import QFontMetrics, QIcon, QImage, QPainter, QPalette, QPixmap, QTextOption
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.archives.item_catalogue import (
    ItemCatalogRow,
    ItemCatalogScopeRequest,
    ItemCatalogScopeResult,
    ItemCatalogSearchRequest,
    ItemCatalogSearchResult,
    ItemIconBatchRequest,
    ItemIconBatchResult,
    migrate_legacy_item_catalogue_filter,
)
from cdmw.workers.archive_item_finder_workers import ArchiveItemThumbnailWorker
from cdmw.ui.archive_browser.failure_report import ArchiveFailurePanel
from cdmw.ui.wrapping_layout import WrappingLayout
from cdmw.ui.layout_metrics import icon_letter_pixels, title_font_points


class _ItemFinderGrid(QListWidget):
    """Icon grid with the prior private test hooks retained during the UI transition."""

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)
        self._update_grid_layout()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._update_grid_layout()

    def _update_grid_layout(self) -> None:
        if getattr(self, "_updating_grid_layout", False):
            return
        self._updating_grid_layout = True
        try:
            width = max(1, self.viewport().width() - self.spacing() * 2)
            minimum_width = max(176, self.fontMetrics().horizontalAdvance("Weapon / Shield") + 24)
            columns = max(1, width // minimum_width)
            cell_width = width // columns
            text_width = max(1, cell_width - 24)
            text_height = self.fontMetrics().height() * 2
            for index in range(self.count()):
                text_height = max(text_height, self.fontMetrics().boundingRect(
                    QRect(0, 0, text_width, 10000), Qt.TextWordWrap, self.item(index).text()
                ).height())
            cell_height = self.iconSize().height() + text_height + 24
            self.setGridSize(QSize(cell_width, cell_height))
            item_size = QSize(max(1, cell_width - 8), cell_height - 8)
            for index in range(self.count()):
                item = self.item(index)
                if item.sizeHint() != item_size:
                    item.setSizeHint(item_size)
        finally:
            self._updating_grid_layout = False

    def topLevelItemCount(self) -> int:
        return self.count()

    def topLevelItem(self, index: int) -> QListWidgetItem | None:
        return self.item(index)


class _ItemFinderCategoryDelegate(QStyledItemDelegate):
    """Give wrapped category names enough row height at the current column width."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        tree = self.parent()
        styled = QStyleOptionViewItem(option)
        styled.font = tree.font()
        self.initStyleOption(styled, index)
        styled.fontMetrics = QFontMetrics(styled.font)
        text_rect = tree.style().subElementRect(QStyle.SE_ItemViewItemText, styled, tree)
        text = styled.text
        styled.text = ""
        tree.style().drawControl(QStyle.CE_ItemViewItem, styled, painter, tree)
        painter.save()
        painter.setClipRect(option.rect)
        painter.setFont(styled.font)
        painter.setPen(styled.palette.color(QPalette.Text))
        painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap, text)
        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        size = super().sizeHint(option, index)
        if index.column() != 0:
            return size
        tree = self.parent()
        depth = 1
        parent = index.parent()
        while parent.isValid():
            depth += 1
            parent = parent.parent()
        styled = QStyleOptionViewItem(option)
        styled.font = tree.font()
        self.initStyleOption(styled, index)
        metrics = QFontMetrics(styled.font)
        # A vertical scrollbar can take the last few pixels needed by a label.
        # Measure the same styled text area that paint() uses.
        cell_width = max(1, tree.columnWidth(0) - tree.indentation() * depth)
        styled.rect = QRect(0, 0, cell_width, size.height())
        text_rect = tree.style().subElementRect(QStyle.SE_ItemViewItemText, styled, tree)
        text_height = metrics.boundingRect(
            QRect(0, 0, max(1, text_rect.width()), 10000), Qt.TextWordWrap, styled.text
        ).height()
        padding = max(0, size.height() - metrics.height())
        return QSize(size.width(), text_height + padding)


class _ItemFinderDetailText(QTextBrowser):
    """Selectable plain text that wraps long identifiers without changing their contents."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.setFrameShape(QFrame.NoFrame)
        self.setStyleSheet("QTextBrowser { background: transparent; border: none; padding: 0; }")
        self.document().setDocumentMargin(0)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.ClickFocus)
        policy = QSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.textChanged.connect(self.updateGeometry)
        self.setPlainText(text)

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str) -> None:
        if text != self.toPlainText():
            self.setPlainText(text)

    def heightForWidth(self, width: int) -> int:
        document = self.document().clone()
        document.setDefaultFont(self.font())
        document.setTextWidth(max(1, width))
        return ceil(document.size().height()) + 2

    def sizeHint(self) -> QSize:
        return QSize(200, self.heightForWidth(200))

    def minimumSizeHint(self) -> QSize:
        return QSize(0, self.fontMetrics().height() + 2)


class RemoteArchiveFinderDialog(QDialog):
    """A latest-request-wins Item Finder over one published archive fingerprint."""

    def __init__(self, window: object) -> None:
        super().__init__(window)  # type: ignore[arg-type]
        self._window = window
        self._service = window.archive.archive_catalogue_service
        self._bridge = window.archive.archive_remote_bridge
        session = self._bridge.current_session
        if session is None:
            raise RuntimeError("A Full archive session must be ready before opening a Finder.")
        self._session_id = session.session_id
        self._fingerprint = session.fingerprint
        self._page_size = 72
        self._page_start = 0
        self._total_matches = 0
        self._search_request_id: str | None = None
        self._scope_request_id: str | None = None
        self._icon_request_id: str | None = None
        self._failed_request: tuple[str, str] | None = None
        self._rows: dict[int, ItemCatalogRow] = {}
        self._tree_items: dict[int, QListWidgetItem] = {}
        self._icon_requested: set[int] = set()
        self._applied_icons: dict[int, tuple[str, int]] = {}
        self._icon_threads: set[QThread] = set()
        self._icon_workers: dict[QThread, ArchiveItemThumbnailWorker] = {}
        self._icon_generation = 0
        self._closing = False
        self._facets_ready = False
        self._settings = getattr(window.shell, "settings", None)
        self._warmup = getattr(window.archive, "archive_item_finder_warmup_controller", None)
        self._page_start = max(0, self._read_int_setting("ui/item_finder_page_start"))
        self._preferred_item_id = self._read_int_setting("ui/item_finder_selected_item_id")
        self._preferred_scroll_value = max(0, self._read_int_setting("ui/item_finder_scroll_value"))
        self._preferred_category_scroll = max(0, self._read_int_setting("ui/item_finder_category_scroll_value"))
        self._preferred_detail_scroll = max(0, self._read_int_setting("ui/item_finder_detail_scroll_value"))
        self._restore_pending = True
        try:
            expanded = self._settings.value("ui/item_finder_expanded_categories", []) if self._settings else []
        except Exception:
            expanded = []
        self._expanded_categories = {
            value for value in expanded if isinstance(value, str)
        } if isinstance(expanded, (list, tuple)) else set()
        self._preferred_category = self._read_setting("ui/item_finder_category")
        self._preferred_group = self._read_setting("ui/item_finder_group")
        self._preferred_category, self._preferred_group = migrate_legacy_item_catalogue_filter(
            self._preferred_category,
            self._preferred_group,
        )
        self._item_grid: _ItemFinderGrid | None = None
        self._tree: _ItemFinderGrid | None = None
        self._item_splitter: QSplitter | None = None
        self._build_ui()
        self._restore_geometry()
        self._connect_service()
        self.finished.connect(self._finish_close)
        QTimer.singleShot(0, self._start_search)

    def _read_setting(self, key: str, default: object = "") -> str:
        if self._settings is None:
            return str(default or "")
        try:
            return str(self._settings.value(key, default) or "")
        except Exception:
            return str(default or "")

    def _read_int_setting(self, key: str) -> int:
        try:
            return int(self._read_setting(key) or 0)
        except ValueError:
            return 0

    def _restore_geometry(self) -> None:
        if self._settings is None:
            return
        try:
            geometry = self._settings.value("ui/item_finder_geometry")
            if geometry:
                self.restoreGeometry(geometry)
        except Exception:
            pass

    def _build_ui(self) -> None:
        self.setWindowTitle("Item Finder")
        self.resize(1240, 800)
        self.setMinimumSize(940, 640)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        intro = QLabel(
            "Browse recovered item names, icons, model links, and categories. Results are paged so the Finder stays responsive."
        )
        intro.setObjectName("HintLabel")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        controls = QHBoxLayout()
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search item name, ID, model stem, category, or icon path")
        search_button = QPushButton("Search")
        clear_button = QPushButton("Clear")
        controls.addWidget(self._search_edit, stretch=1)
        controls.addWidget(search_button)
        controls.addWidget(clear_button)
        layout.addLayout(controls)

        self._build_item_results(layout)
        self._failure_panel = ArchiveFailurePanel(self)
        self._failure_panel.retryRequested.connect(self._retry_failed_request)
        layout.addWidget(self._failure_panel)

        buttons = QHBoxLayout()
        self._status = QLabel("Loading catalogue...")
        self._status.setObjectName("HintLabel")
        self._status.setWordWrap(True)
        # Two lines of its own text (P11: no literal height).
        self._status.setMinimumHeight(2 * self._status.fontMetrics().lineSpacing())
        self._previous_button = QPushButton("Previous")
        self._next_button = QPushButton("Next")
        self._retry_button = QPushButton("Retry")
        self._retry_button.setVisible(False)
        self._cancel_button = QPushButton("Cancel Loading")
        close_button = QPushButton("Close")
        buttons.addWidget(self._status, stretch=1)
        buttons.addWidget(self._previous_button)
        buttons.addWidget(self._next_button)
        buttons.addWidget(self._retry_button)
        buttons.addWidget(self._cancel_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._search_timer.setInterval(180)
        self._visible_icon_timer = QTimer(self)
        self._visible_icon_timer.setSingleShot(True)
        self._visible_icon_timer.setInterval(100)
        self._search_edit.textChanged.connect(self._queue_first_page)
        self._category_tree.currentItemChanged.connect(lambda _current, _previous: self._queue_first_page())
        self._only_dlc.toggled.connect(self._queue_first_page)
        self._hide_unequippable.toggled.connect(self._queue_first_page)
        self._armor_fit.currentIndexChanged.connect(self._armor_fit_changed)
        self._search_edit.returnPressed.connect(self._start_search)
        search_button.clicked.connect(self._start_search)
        clear_button.clicked.connect(self._clear_filters)
        self._search_timer.timeout.connect(self._start_search)
        self._visible_icon_timer.timeout.connect(self._request_visible_icons)
        self._item_grid.verticalScrollBar().valueChanged.connect(lambda _value: self._visible_icon_timer.start())
        self._item_grid.itemSelectionChanged.connect(self._update_selected_item_detail)
        self._item_grid.itemClicked.connect(self._discard_browse_restore)
        for view in (self._item_grid, self._category_tree, self._detail_scroll):
            view.verticalScrollBar().sliderPressed.connect(self._discard_browse_restore)
            view.verticalScrollBar().actionTriggered.connect(self._discard_browse_restore)
        self._item_grid.itemDoubleClicked.connect(lambda _item: self._scope_selected(include_related=False))
        self._previous_button.clicked.connect(self._previous_page)
        self._next_button.clicked.connect(self._next_page)
        self._retry_button.clicked.connect(self._start_search)
        self._cancel_button.clicked.connect(self._cancel_search)
        self._exact_button.clicked.connect(lambda: self._scope_selected(include_related=False))
        self._related_button.clicked.connect(lambda: self._scope_selected(include_related=True))
        self._clone_button.clicked.connect(self._clone_selected_as_new_item)
        close_button.clicked.connect(self.reject)
        restored_query = self._read_setting("ui/item_finder_search_text")
        if restored_query:
            blocked = self._search_edit.blockSignals(True)
            try:
                self._search_edit.setText(restored_query)
            finally:
                self._search_edit.blockSignals(blocked)
        localizer = getattr(self._window, "ui_localizer", None)
        if localizer is not None and callable(getattr(localizer, "apply", None)):
            localizer.apply(self)
        self._update_buttons()

    def _build_item_results(self, layout: QVBoxLayout) -> None:
        splitter = QSplitter(Qt.Horizontal)
        self._item_splitter = splitter

        browser_panel = QFrame()
        browser_panel.setObjectName("ItemFinderBrowsePanel")
        browser_layout = QVBoxLayout(browser_panel)
        browser_layout.setContentsMargins(0, 0, 0, 0)
        self._item_grid = _ItemFinderGrid()
        self._tree = self._item_grid
        self._item_grid.setObjectName("ItemFinderGrid")
        self._item_grid.setViewMode(QListView.IconMode)
        self._item_grid.setResizeMode(QListView.Adjust)
        self._item_grid.setMovement(QListView.Static)
        self._item_grid.setWrapping(True)
        self._item_grid.setWordWrap(True)
        self._item_grid.setUniformItemSizes(True)
        # Keep viewport width independent of the row count. At the scrollbar
        # threshold, automatic gutter changes otherwise alternate column counts.
        self._item_grid.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self._item_grid.setIconSize(QSize(112, 112))
        self._item_grid.setGridSize(QSize(176, 184))
        self._item_grid.setSpacing(4)
        self._item_grid.setMinimumWidth(376)
        self._item_grid.setSelectionMode(QAbstractItemView.SingleSelection)
        browser_layout.addWidget(self._item_grid)
        splitter.addWidget(browser_panel)

        detail_panel = QFrame()
        detail_panel.setObjectName("ItemFinderDetailPanel")
        detail_panel.setMinimumWidth(300)
        detail_panel.setMaximumWidth(520)
        detail_layout = QVBoxLayout(detail_panel)
        detail_layout.setContentsMargins(8, 8, 8, 8)

        detail_scroll = QScrollArea()
        self._detail_scroll = detail_scroll
        detail_scroll.setWidgetResizable(True)
        detail_scroll.setFrameShape(QFrame.NoFrame)
        detail_body = QWidget()
        detail_body_layout = QVBoxLayout(detail_body)
        detail_body_layout.setContentsMargins(4, 4, 4, 4)
        detail_body_layout.setSpacing(6)

        header = QHBoxLayout()
        self._detail_icon = QLabel("?")
        self._detail_icon.setObjectName("ItemFinderIconPreview")
        self._detail_icon.setAlignment(Qt.AlignCenter)
        self._detail_icon.setFixedSize(120, 120)
        self._detail_icon.setFrameShape(QFrame.StyledPanel)
        header.addWidget(self._detail_icon, alignment=Qt.AlignTop)
        header_text = QVBoxLayout()
        self._detail_title = self._detail_label("Select an item", prominent=True)
        self._detail_internal = self._detail_label("Recovered item details will appear here.")
        self._detail_category = self._detail_label("")
        self._detail_summary = self._detail_label("")
        header_text.addWidget(self._detail_title)
        header_text.addStretch(1)
        header.addLayout(header_text, stretch=1)
        detail_body_layout.addLayout(header)
        detail_body_layout.addWidget(self._detail_internal)
        detail_body_layout.addWidget(self._detail_category)
        detail_body_layout.addWidget(self._detail_summary)

        self._detail_content = QWidget()
        content_layout = QVBoxLayout(self._detail_content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(6)
        content_layout.addWidget(self._section_label("Evidence"))
        self._detail_evidence = self._detail_label("Select an item to inspect its recovered evidence.")
        self._detail_category_evidence = self._detail_label("")
        content_layout.addWidget(self._detail_evidence)
        content_layout.addWidget(self._detail_category_evidence)
        self._detail_stats = self._add_detail_section(content_layout, "Stats")
        self._detail_description = self._add_detail_section(content_layout, "Description")
        self._detail_localized = self._add_detail_section(content_layout, "Localized names")
        self._detail_models = self._add_detail_section(content_layout, "Models and PAC links")
        self._detail_icons = self._add_detail_section(content_layout, "Icons")
        detail_body_layout.addWidget(self._detail_content)
        detail_body_layout.addStretch(1)
        detail_scroll.setWidget(detail_body)
        detail_layout.addWidget(detail_scroll, stretch=1)

        self._exact_button = QPushButton("Show Exact Links")
        self._exact_button.setToolTip("Show only direct model and icon paths recovered for this item.")
        self._related_button = QPushButton("Show Related Set")
        self._related_button.setToolTip(
            "Show direct links plus indexed companions such as textures, material sidecars, HKX, meshinfo, and rig data."
        )
        self._clone_button = QPushButton("Clone as new item...")
        new_item_tool_name = (
            "Create New Item"
        )
        self._clone_button.setToolTip(
            f"Open {new_item_tool_name} with this item as the template: a brand-new item with its own name, "
            "stats, model and shop slot."
        )
        detail_actions = WrappingLayout()
        detail_actions.addWidget(self._exact_button)
        detail_actions.addWidget(self._related_button)
        detail_actions.addWidget(self._clone_button)
        detail_layout.addLayout(detail_actions)
        splitter.addWidget(detail_panel)
        category_panel = QFrame()
        category_panel.setObjectName("ItemFinderCategoryPanel")
        category_panel.setMaximumWidth(390)
        category_layout = QVBoxLayout(category_panel)
        category_layout.setContentsMargins(0, 0, 4, 0)
        category_layout.addWidget(self._section_label("Categories"))
        self._only_dlc = QCheckBox("Only DLC items")
        self._only_dlc.setToolTip("Show items introduced by DLC in the selected category. Base-game items updated by DLC are excluded.")
        self._only_dlc.setChecked(self._read_setting("ui/item_finder_only_dlc").lower() in ("true", "1"))
        category_layout.addWidget(self._only_dlc)
        self._hide_unequippable = QCheckBox("Hide unequippable gear")
        self._hide_unequippable.setToolTip(
            "Hide gear marked unequippable, hidden or for testing, and gear with only non-player models."
        )
        self._hide_unequippable.setChecked(
            self._read_setting("ui/item_finder_hide_unequippable").lower() in ("true", "1")
        )
        category_layout.addWidget(self._hide_unequippable)
        self._armor_fit = QComboBox()
        self._armor_fit.addItem("All armor", "")
        self._armor_fit.addItem("Male armor", "male")
        self._armor_fit.addItem("Female armor", "female")
        self._armor_fit.setToolTip(
            "Filter Armor by player models. Shared armor appears in both lists. Other categories are unaffected."
        )
        self._armor_fit.setCurrentIndex(max(0, self._armor_fit.findData(self._read_setting("ui/item_finder_armor_fit"))))
        category_layout.addWidget(self._armor_fit)
        self._category_tree = QTreeWidget()
        self._category_tree.setObjectName("ItemFinderCategoryList")
        # Let the layout grow for translated checkbox labels and larger fonts.
        self._category_tree.setMinimumWidth(226)
        self._category_tree.setHeaderLabels(["Category", "Items"])
        self._category_tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self._category_tree.setUniformRowHeights(False)
        self._category_tree.setWordWrap(True)
        self._category_tree.setItemDelegate(_ItemFinderCategoryDelegate(self._category_tree))
        self._category_tree.setTextElideMode(Qt.ElideNone)
        self._category_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self._category_tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self._category_tree.header().setStretchLastSection(False)
        self._category_tree.header().sectionResized.connect(
            lambda _section, _old_size, _new_size: self._category_tree.doItemsLayout()
        )
        all_categories = QTreeWidgetItem(self._category_tree, ["All categories", ""])
        all_categories.setData(0, Qt.UserRole, (None, None))
        self._category_tree.setCurrentItem(all_categories)
        category_layout.addWidget(self._category_tree, stretch=1)
        splitter.insertWidget(0, category_panel)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 2)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes(self._restored_splitter_sizes() or [246, 640, 330])
        layout.addWidget(splitter, stretch=1)

    @staticmethod
    def _detail_label(text: str, *, prominent: bool = False) -> _ItemFinderDetailText:
        label = _ItemFinderDetailText(text)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if prominent:
            font = label.font()
            font.setBold(True)
            font.setPointSize(int(title_font_points(font.pointSize(), 2)))
            label.setFont(font)
        return label

    @staticmethod
    def _section_label(text: str) -> QLabel:
        label = QLabel(text)
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        label.setContentsMargins(0, 10, 0, 0)
        return label

    def _add_detail_section(self, layout: QVBoxLayout, title: str) -> _ItemFinderDetailText:
        layout.addWidget(self._section_label(title))
        value = self._detail_label("None")
        layout.addWidget(value)
        return value

    def _restored_splitter_sizes(self) -> list[int]:
        if self._settings is None:
            return []
        try:
            raw = self._settings.value("ui/item_finder_splitter_sizes")
        except Exception:
            return []
        if not isinstance(raw, (list, tuple)):
            return []
        try:
            sizes = [max(1, int(value)) for value in raw]
        except (TypeError, ValueError):
            return []
        if len(sizes) == 2:
            return [246, max(1, sizes[0] - 246), sizes[1]]
        # Saved widths retain the original browse, detail, category order.
        return [sizes[2], sizes[0], sizes[1]] if len(sizes) == 3 else []

    def _connect_service(self) -> None:
        self._service.result_ready.connect(self._handle_result)
        self._service.request_failed.connect(self._handle_failure)
        self._service.request_cancelled.connect(self._handle_cancelled)
        self._service.progress.connect(self._handle_progress)
        if self._warmup is not None:
            self._warmup.iconsReady.connect(self._handle_warmup_icons_ready)
            self._warmup.iconsFailed.connect(self._handle_warmup_icons_failed)

    def _disconnect_service(self) -> None:
        for signal, slot in (
            (self._service.result_ready, self._handle_result),
            (self._service.request_failed, self._handle_failure),
            (self._service.request_cancelled, self._handle_cancelled),
            (self._service.progress, self._handle_progress),
        ):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        if self._warmup is not None:
            for signal, slot in (
                (self._warmup.iconsReady, self._handle_warmup_icons_ready),
                (self._warmup.iconsFailed, self._handle_warmup_icons_failed),
            ):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass

    def _session_is_current(self) -> bool:
        session = self._bridge.current_session
        return bool(session is not None and session.fingerprint == self._fingerprint)

    def _clear_failure(self) -> None:
        if self._failed_request is not None:
            self._service.cancel(self._failed_request[0])
            self._failed_request = None
        self._failure_panel.clear()

    def _retry_failed_request(self) -> None:
        if self._closing or self._failed_request is None or not self._session_is_current():
            return
        request_id, attribute = self._failed_request
        try:
            replacement = self._service.retry_failed(request_id)
        except (KeyError, RuntimeError):
            return
        self._failed_request = None
        setattr(self, attribute, replacement)
        self._status.setText("Retrying catalogue operation...")
        self._cancel_button.setVisible(True)
        self._failure_panel.retry_button.setEnabled(False)
        self._update_buttons()

    def _armor_fit_changed(self) -> None:
        # Keep a selected slot. From another category, open Armor so the
        # effect is immediately visible without hiding unrelated categories.
        if self._armor_fit.currentData() and self._selected_filters()[0] != "Armor":
            for index in range(self._category_tree.topLevelItemCount()):
                item = self._category_tree.topLevelItem(index)
                if item.data(0, Qt.UserRole) == ("Armor", None):
                    self._category_tree.setCurrentItem(item)
                    break
        self._queue_first_page()

    def _invalidate_scope(self) -> None:
        self._cancel_request("_scope_request_id")
        if self._failed_request and self._failed_request[1] == "_scope_request_id":
            self._clear_failure()
        self._pending_scope_stems = ()

    def _queue_first_page(self) -> None:
        self._invalidate_scope()
        self._cancel_request("_search_request_id")
        self._restore_pending = False
        self._page_start = 0
        self._search_timer.start()
        self._update_buttons()

    def _discard_browse_restore(self) -> None:
        self._restore_pending = False

    def _clear_filters(self) -> None:
        self._search_timer.stop()
        controls = (self._search_edit, self._category_tree, self._only_dlc, self._hide_unequippable, self._armor_fit)
        for widget in controls:
            widget.blockSignals(True)
        try:
            self._search_edit.clear()
            self._only_dlc.setChecked(False)
            self._hide_unequippable.setChecked(False)
            self._armor_fit.setCurrentIndex(0)
            self._category_tree.setCurrentItem(self._category_tree.topLevelItem(0))
        finally:
            for widget in controls:
                widget.blockSignals(False)
        # The saved filter is held here until the first facet response replaces it with
        # a real category selection. Clearing only the controls left the next search still
        # reading it, so Clear pressed before the facets arrived showed "All" over
        # results that were still restricted.
        self._preferred_category = ""
        self._preferred_group = ""
        self._restore_pending = False
        self._page_start = 0
        self._start_search()

    def _selected_filters(self) -> tuple[str | None, str | None]:
        category: str | None = self._preferred_category or None
        group: str | None = self._preferred_group or None
        if category is None:
            item = self._category_tree.currentItem()
            value = item.data(0, Qt.UserRole) if item is not None else None
            if isinstance(value, tuple) and len(value) == 2:
                category = str(value[0]) if value[0] else None
                group = str(value[1]) if value[1] else None
        return category, group

    def _start_search(self) -> None:
        if self._closing:
            return
        self._invalidate_scope()
        self._search_timer.stop()
        if not self._session_is_current():
            self._show_error("The archive was refreshed. Close and reopen this Finder for the new catalogue.")
            return
        self._cancel_request("_search_request_id")
        self._cancel_icon_loading()
        self._clear_failure()
        category, group = self._selected_filters()
        request = ItemCatalogSearchRequest(
            self._session_id,
            query=self._search_edit.text().strip(),
            category=category,
            group=group,
            page_start=self._page_start,
            page_size=self._page_size,
            only_dlc=self._only_dlc.isChecked(),
            hide_unequippable=self._hide_unequippable.isChecked(),
            armor_fit=self._armor_fit.currentData(),
        )
        self._status.setText("Loading catalogue..." if not self._facets_ready else "Searching catalogue...")
        self._retry_button.setVisible(False)
        self._cancel_button.setVisible(True)
        self._item_grid.setEnabled(False)
        cached = self._warmup.cached_search(request) if self._warmup is not None else None
        if isinstance(cached, ItemCatalogSearchResult):
            self._publish_search(cached)
            return
        try:
            self._search_request_id = self._service.search_item_catalog(
                request,
                ui_generation=self._bridge.controller.generation,
            )
        except Exception as exc:
            self._search_request_id = None
            self._show_failure(exc)
        self._update_buttons()

    def _cancel_search(self) -> None:
        if self._cancel_request("_search_request_id"):
            self._status.setText("Catalogue request cancelled. Retry when ready.")
            self._retry_button.setVisible(True)
        self._cancel_button.setVisible(False)
        self._item_grid.setEnabled(True)
        self._visible_icon_timer.start()
        self._update_buttons()

    def _cancel_request(self, attribute: str) -> bool:
        request_id = getattr(self, attribute)
        if not request_id:
            return False
        setattr(self, attribute, None)
        return bool(self._service.cancel(request_id))

    def _cancel_icon_loading(self) -> None:
        self._icon_generation += 1
        self._cancel_request("_icon_request_id")
        self._icon_requested.clear()
        self._applied_icons.clear()
        for worker in tuple(self._icon_workers.values()):
            worker.stop()

    def _handle_progress(self, request_id: str, update: object) -> None:
        if request_id != self._search_request_id:
            return
        phase = str(getattr(update, "phase", "catalogue") or "catalogue").replace("_", " ").capitalize()
        completed = int(getattr(update, "completed", 0) or 0)
        total = int(getattr(update, "total", 0) or 0)
        self._status.setText(f"{phase}: {completed:,} / {total:,}" if total > 0 else f"{phase}...")

    def _handle_result(self, request_id: str, operation: str, result: object) -> None:
        if self._closing or not self._session_is_current():
            return
        if request_id not in (self._search_request_id, self._scope_request_id, self._icon_request_id):
            return
        result_session_id = getattr(result, "session_id", self._session_id)
        if result_session_id != self._session_id:
            recovered = self._service.session(result_session_id)
            if recovered is None or recovered.fingerprint != self._fingerprint:
                return
            self._session_id = recovered.session_id
        self._failure_panel.clear()
        if request_id == self._search_request_id and isinstance(result, ItemCatalogSearchResult):
            self._search_request_id = None
            self._publish_search(result)
            return
        if request_id == self._scope_request_id and isinstance(result, ItemCatalogScopeResult):
            self._scope_request_id = None
            self._publish_scope(result)
            return
        if request_id == self._icon_request_id and isinstance(result, ItemIconBatchResult):
            self._icon_request_id = None
            self._publish_icon_sources(result)

    def _handle_failure(self, request_id: str, error: object) -> None:
        if self._closing or not self._session_is_current():
            return
        for attribute in ("_search_request_id", "_scope_request_id", "_icon_request_id"):
            if request_id == getattr(self, attribute):
                setattr(self, attribute, None)
                self._failed_request = (request_id, attribute)
                self._show_failure(error)
                return

    def _show_failure(self, error: object) -> None:
        session = self._bridge.current_session
        self._show_error(getattr(error, "message", str(error)))
        self._retry_button.setVisible(False)
        self._failure_panel.retry_button.setEnabled(self._failed_request is not None)
        self._failure_panel.show_failure("Catalogue operation failed", error,
            operation="item_catalogue", package_root=str(getattr(session, "package_root", "")))

    def _handle_cancelled(self, request_id: str) -> None:
        for attribute in ("_search_request_id", "_scope_request_id", "_icon_request_id"):
            if getattr(self, attribute) == request_id:
                setattr(self, attribute, None)
        self._update_buttons()

    def _show_error(self, message: str) -> None:
        self._status.setText(f"Catalogue error: {message}")
        self._retry_button.setVisible(True)
        self._cancel_button.setVisible(False)
        self._item_grid.setEnabled(True)
        if self._tree_items and not self._closing:
            self._visible_icon_timer.start()
        self._update_buttons()

    def _publish_search(self, result: ItemCatalogSearchResult) -> None:
        if self._closing or not self._session_is_current() or result.session_id != self._session_id:
            return
        if result.page_start > 0 and result.page_start >= result.total_matches:
            # A refreshed catalogue may have fewer matches than the saved page.
            self._page_start = max(0, result.total_matches - 1) // self._page_size * self._page_size
            self._start_search()
            return
        previous_selection = self._selected_item_ids()
        selected_id = previous_selection[0] if previous_selection else (
            self._preferred_item_id if self._restore_pending else 0
        )
        self._total_matches = result.total_matches
        self._page_start = result.page_start
        self._rows = {row.item_id: row for row in result.items}
        self._tree_items.clear()
        self._icon_requested.clear()
        self._item_grid.clear()
        for row in result.items:
            display_name = row.display_name or row.internal_name or f"Item {row.item_id}"
            item = QListWidgetItem(self._fallback_icon(row), f"{display_name}\n{row.category} / {row.group}")
            item.setData(Qt.UserRole, row.item_id)
            item.setTextAlignment(Qt.AlignHCenter)
            item.setToolTip(
                f"{row.internal_name} (ID {row.item_id})\n"
                f"{row.evidence or row.category_evidence or 'Recovered item catalogue row'}"
            )
            self._item_grid.addItem(item)
            self._tree_items[row.item_id] = item
        if not self._facets_ready:
            self._populate_facets(result)
        self._update_facet_counts(result)
        self._item_grid._update_grid_layout()
        self._facets_ready = True
        if selected_id in self._tree_items:
            self._item_grid.setCurrentItem(self._tree_items[selected_id])
        if self._restore_pending:
            self._preferred_item_id = selected_id if selected_id in self._tree_items else 0
        self._update_selected_item_detail()
        shown_end = min(result.total_matches, result.page_start + len(result.items))
        if result.warning:
            self._status.setText(result.warning)
        elif result.total_matches == 0:
            self._status.setText("No catalogue entries match the current search and filters.")
        else:
            self._status.setText(
                f"Showing {result.page_start + 1:,}–{shown_end:,} of {result.total_matches:,} matching entries."
            )
        self._cancel_button.setVisible(False)
        self._retry_button.setVisible(bool(result.warning))
        self._item_grid.setEnabled(True)
        self._update_buttons()
        self._apply_cached_warmup_icons(tuple(self._tree_items))
        if self._restore_pending:
            generation = self._icon_generation
            QTimer.singleShot(0, lambda: self._restore_browse_position(generation))
        QTimer.singleShot(0, self._request_visible_icons)

    def _restore_browse_position(self, generation: int) -> None:
        if self._closing or not self._restore_pending or generation != self._icon_generation:
            return
        self._item_grid.doItemsLayout()
        self._category_tree.doItemsLayout()
        self._detail_content.layout().activate()
        self._detail_scroll.widget().layout().activate()
        # Height-for-width updates resize the detail content on the next event turn.
        QTimer.singleShot(0, lambda: self._apply_browse_scroll_positions(generation))

    def _apply_browse_scroll_positions(self, generation: int) -> None:
        if self._closing or not self._restore_pending or generation != self._icon_generation:
            return
        self._restore_pending = False
        expected_selection = (self._preferred_item_id,) if self._preferred_item_id else ()
        if self._selected_item_ids() != expected_selection:
            return
        self._item_grid.verticalScrollBar().setValue(self._preferred_scroll_value)
        self._category_tree.verticalScrollBar().setValue(self._preferred_category_scroll)
        self._detail_scroll.verticalScrollBar().setValue(self._preferred_detail_scroll)

    def _fallback_icon(self, row: ItemCatalogRow) -> QIcon:
        builder = getattr(self._window, "_build_archive_asset_catalog_icon", None)
        if callable(builder):
            try:
                icon = builder(row.category, row.display_name or row.internal_name)
                if isinstance(icon, QIcon) and not icon.isNull():
                    return icon
            except Exception:
                pass
        side = 112
        pixmap = QPixmap(side, side)
        palette = self.palette()
        pixmap.fill(palette.color(QPalette.Window))
        painter = QPainter(pixmap)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setPen(palette.color(QPalette.Mid))
            painter.setBrush(palette.color(QPalette.AlternateBase))
            painter.drawRoundedRect(4, 4, 104, 104, 9, 9)
            painter.setPen(palette.color(QPalette.Text))
            font = painter.font()
            font.setBold(True)
            font.setPixelSize(icon_letter_pixels(side))
            painter.setFont(font)
            display_name = row.display_name or row.internal_name or "?"
            fallback = next((character.upper() for character in display_name if character.isalnum()), "?")
            painter.drawText(pixmap.rect(), Qt.AlignCenter, fallback)
        finally:
            painter.end()
        return QIcon(pixmap)

    def _selected_row(self) -> ItemCatalogRow | None:
        item = self._item_grid.currentItem()
        if item is None and self._item_grid.selectedItems():
            item = self._item_grid.selectedItems()[0]
        if item is None:
            return None
        item_id = item.data(Qt.UserRole)
        return self._rows.get(item_id) if isinstance(item_id, int) else None

    def _update_selected_item_detail(self) -> None:
        row = self._selected_row()
        for widget in (self._detail_category, self._detail_summary, self._detail_content):
            widget.setVisible(row is not None)
        if row is None:
            self._detail_icon.clear()
            self._detail_icon.setText("?")
            self._detail_title.setText("Select an item")
            self._detail_internal.setText("Recovered item details will appear here.")
            self._detail_category.clear()
            self._detail_summary.clear()
            self._detail_evidence.setText("Select an item to inspect its recovered evidence.")
            self._detail_category_evidence.clear()
            for label in (
                self._detail_stats,
                self._detail_description,
                self._detail_localized,
                self._detail_models,
                self._detail_icons,
            ):
                label.setText("None")
            self._update_buttons()
            return

        self._update_selected_item_icon(row.item_id)
        self._detail_title.setText(row.display_name or row.internal_name or f"Item {row.item_id}")
        self._detail_internal.setText(f"{row.internal_name or 'Unknown internal name'} (ID {row.item_id})")
        self._detail_category.setText(f"{row.category} / {row.group}")
        self._detail_summary.setText(
            f"{len(row.pac_files):,} PAC link(s), {len(row.icon_paths):,} icon path(s), "
            f"{row.variant_count:,} grouped variant(s)."
        )
        self._detail_evidence.setText(row.evidence or "Recovered item/name evidence.")
        self._detail_category_evidence.setText(
            f"Category evidence: {row.category_evidence}" if row.category_evidence else ""
        )
        stat_lines = []
        if row.equip_type:
            stat_lines.append(f"Equip type: {row.equip_type}")
        # An item that equips to nothing is ordinary -- consumables and quest
        # items have no slot -- so say that rather than leaving the reader to
        # wonder whether the value failed to decode.
        self._detail_stats.setText("\n".join(stat_lines) or "No equip slot; this item is not worn or wielded.")
        self._detail_description.setText(re.sub(r"<br\s*/?>", "\n", row.description, flags=re.IGNORECASE) or "None")
        self._detail_localized.setText(", ".join(row.localized_names) or "None")
        model_lines = [*(f"PAC: {value}" for value in row.pac_files), *(f"Model: {value}" for value in row.model_stems)]
        self._detail_models.setText("\n".join(model_lines) or "None")
        self._detail_icons.setText("\n".join(row.icon_paths) or "None")
        self._update_buttons()

    def _update_selected_item_icon(self, item_id: int) -> None:
        item = self._tree_items.get(item_id)
        if isinstance(item, QListWidgetItem):
            pixmap = item.icon().pixmap(QSize(112, 112))
            if not pixmap.isNull():
                self._detail_icon.setPixmap(pixmap.scaled(112, 112, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _update_facet_counts(self, result: ItemCatalogSearchResult) -> None:
        counts = {
            (facet.category, facet.group): facet.dlc_count if self._only_dlc.isChecked() else facet.count
            for facet in result.categories
        }
        self._category_tree.topLevelItem(0).setText(1, f"{sum(counts.values()):,}")
        for index in range(1, self._category_tree.topLevelItemCount()):
            parent = self._category_tree.topLevelItem(index)
            total = 0
            for child_index in range(parent.childCount()):
                child = parent.child(child_index)
                count = counts.get(child.data(0, Qt.UserRole), 0)
                child.setText(1, f"{count:,}")
                total += count
            parent.setText(1, f"{total:,}")

    def _populate_facets(self, result: ItemCatalogSearchResult) -> None:
        category_value = self._selected_filters()
        blocked = self._category_tree.blockSignals(True)
        try:
            self._category_tree.clear()
            all_categories = QTreeWidgetItem(self._category_tree,
                ["All categories", f"{sum(facet.count for facet in result.categories):,}"])
            all_categories.setData(0, Qt.UserRole, (None, None))
            selected = all_categories
            categories: dict[str, QTreeWidgetItem] = {}
            counts: dict[str, int] = {}
            for facet in result.categories:
                parent = categories.get(facet.category)
                if parent is None:
                    parent = QTreeWidgetItem(self._category_tree, [facet.category, ""])
                    parent.setData(0, Qt.UserRole, (facet.category, None))
                    categories[facet.category] = parent
                    if category_value == (facet.category, None):
                        selected = parent
                counts[facet.category] = counts.get(facet.category, 0) + facet.count
                parent.setText(1, f"{counts[facet.category]:,}")
                item = QTreeWidgetItem(parent, [facet.group, f"{facet.count:,}"])
                item.setData(0, Qt.UserRole, (facet.category, facet.group))
                item.setToolTip(0, f"{facet.category} / {facet.group}")
                if category_value == (facet.category, facet.group):
                    selected = item
            self._category_tree.setCurrentItem(selected)
            for category, parent in categories.items():
                parent.setExpanded(category in self._expanded_categories)
            parent = selected.parent()
            visible_selected = parent if parent is not None and not parent.isExpanded() else selected
            self._category_tree.scrollToItem(visible_selected)
        finally:
            self._category_tree.blockSignals(blocked)
        self._preferred_category = ""
        self._preferred_group = ""

    def _previous_page(self) -> None:
        self._restore_pending = False
        self._page_start = max(0, self._page_start - self._page_size)
        self._start_search()

    def _next_page(self) -> None:
        if self._page_start + self._page_size < self._total_matches:
            self._restore_pending = False
            self._page_start += self._page_size
            self._start_search()

    def _selected_item_ids(self) -> tuple[int, ...]:
        selected = self._item_grid.selectedItems()
        item = selected[0] if selected else self._item_grid.currentItem()
        if item is None:
            return ()
        item_id = item.data(Qt.UserRole)
        return (int(item_id),) if isinstance(item_id, int) else ()

    def _scope_selected(self, *, include_related: bool) -> None:
        if self._search_timer.isActive() or self._search_request_id or self._closing:
            return
        item_ids = self._selected_item_ids()
        if not item_ids:
            QMessageBox.information(self, self.windowTitle(), "Select at least one catalogue row first.")
            return
        row = self._rows.get(item_ids[0])
        if row is None or not (row.pac_files or row.model_stems or row.icon_paths):
            return
        label = self._rows[item_ids[0]].display_name if len(item_ids) == 1 else f"{len(item_ids):,} selected items"
        self._start_scope(
            ItemCatalogScopeRequest(
                self._session_id,
                item_ids=item_ids,
                include_related=include_related,
                only_dlc=self._only_dlc.isChecked(),
                hide_unequippable=self._hide_unequippable.isChecked(),
                armor_fit=self._armor_fit.currentData(),
            ),
            label=f"{self.windowTitle()}: {label}",
        )

    def _start_scope(self, request: ItemCatalogScopeRequest, *, label: str) -> None:
        self._cancel_request("_scope_request_id")
        self._clear_failure()
        self._pending_scope_label, self._pending_scope_item_ids = label, request.item_ids
        self._pending_scope_stems = self._pending_scope_model_stems()
        self._status.setText("Resolving archive links for the selected scope...")
        try:
            self._scope_request_id = self._service.scope_item_catalog(
                request,
                ui_generation=self._bridge.controller.generation,
            )
        except Exception as exc:
            self._scope_request_id = None
            self._show_failure(exc)
        self._update_buttons()

    def _publish_scope(self, result: ItemCatalogScopeResult) -> None:
        if not self._session_is_current() or result.session_id != self._session_id:
            return
        if not result.entry_ids:
            self._status.setText("The search reached its limit. Narrow the selection and try again."
                                 if result.truncated else "The selected catalogue rows have no resolvable archive links.")
            self._update_buttons()
            return
        label = getattr(self, "_pending_scope_label", self.windowTitle())
        if result.truncated:
            label += " (partial results)"
        if self._bridge.apply_entry_id_scope(
            result.entry_ids,
            label=label,
            preferred_prefab_stems=self._pending_scope_stems,
            worn_set=True,
        ):
            suffix = " (result capped)" if result.truncated else ""
            self._status.setText(f"Scoped the Archive Browser to {len(result.entry_ids):,} files{suffix}.")
            self.accept()
        self._update_buttons()

    def _request_visible_icons(self) -> None:
        if self._icon_request_id or not self._tree_items or self._closing or self._failed_request is not None:
            return
        self._apply_cached_warmup_icons(tuple(self._tree_items))
        viewport = self._item_grid.viewport()
        active_rect = viewport.rect().adjusted(-176, -184, 176, 368)
        visible_ids: list[int] = []
        deferred_ids: list[int] = []
        for row_index in range(self._item_grid.count()):
            item = self._item_grid.item(row_index)
            item_id = item.data(Qt.UserRole)
            record = self._rows.get(item_id) if isinstance(item_id, int) else None
            if record is not None and record.icon_paths and item_id not in self._icon_requested:
                item_rect = self._item_grid.visualItemRect(item)
                target = visible_ids if item_rect.isValid() and item_rect.intersects(active_rect) else deferred_ids
                target.append(item_id)
        ids = (visible_ids + deferred_ids)[:24]
        if not ids:
            return
        accepted: set[int] = set()
        if self._warmup is not None:
            try:
                accepted.update(self._warmup.prioritize_icons(self._session_id, ids))
            except Exception:
                accepted.clear()
        if accepted:
            self._icon_requested.update(accepted)
            self._apply_cached_warmup_icons(tuple(accepted))
        fallback_ids = tuple(item_id for item_id in ids if item_id not in accepted)
        if not fallback_ids:
            return
        self._icon_requested.update(fallback_ids)
        try:
            self._icon_request_id = self._service.load_item_icons(
                ItemIconBatchRequest(self._session_id, fallback_ids, thumbnail_size=120),
                ui_generation=self._bridge.controller.generation,
            )
        except Exception:
            self._icon_request_id = None

    def _apply_cached_warmup_icons(self, item_ids: tuple[int, ...]) -> set[int]:
        if self._warmup is None or not item_ids:
            return set()
        try:
            cached = self._warmup.cached_icons(self._session_id, item_ids)
        except Exception:
            return set()
        if not isinstance(cached, dict) or not cached:
            return set()
        self._apply_icons((self._icon_generation, cached))
        ready = {int(item_id) for item_id in cached}
        self._icon_requested.update(ready)
        return ready

    def _handle_warmup_icons_ready(self, session_id: str, item_ids: object) -> None:
        if self._closing or session_id != self._session_id or not isinstance(item_ids, (tuple, list)):
            return
        ready_ids = tuple(int(item_id) for item_id in item_ids)
        self._apply_cached_warmup_icons(ready_ids)
        self._visible_icon_timer.start()

    def _handle_warmup_icons_failed(self, session_id: str, item_ids: object) -> None:
        if self._closing or session_id != self._session_id or not isinstance(item_ids, (tuple, list)):
            return
        for item_id in item_ids:
            self._icon_requested.discard(int(item_id))
        self._visible_icon_timer.start()

    def _publish_icon_sources(self, result: ItemIconBatchResult) -> None:
        if self._closing or result.session_id != self._session_id or not self._session_is_current():
            return
        generation = self._icon_generation
        direct: dict[int, str] = {}
        sources: dict[int, str] = {}
        for item in result.items:
            if item.png_path:
                direct[item.item_id] = item.png_path
            elif item.source_path:
                sources[item.item_id] = item.source_path
        self._apply_icons((generation, direct))
        if not sources:
            self._visible_icon_timer.start()
            return
        thread = QThread(self)
        thread.setObjectName("remote_item_finder_visible_icons")
        worker = ArchiveItemThumbnailWorker(generation, sources, self.thread(), max_dimension=120)
        worker.moveToThread(thread)
        self._icon_threads.add(thread)
        self._icon_workers[thread] = worker
        thread.started.connect(worker.run)
        worker.icon_ready.connect(self._handle_decoded_icon)
        worker.finished.connect(thread.quit)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(self._handle_icon_thread_finished_signal, Qt.QueuedConnection)
        thread.start()

    def _apply_icons(self, payload: object) -> None:
        if (
            not isinstance(payload, tuple)
            or len(payload) != 2
            or not isinstance(payload[0], int)
            or not isinstance(payload[1], dict)
            or payload[0] != self._icon_generation
            or self._closing
        ):
            return
        paths = payload[1]
        selected = self._selected_row()
        for item_id, prepared in paths.items():
            tree_item = self._tree_items.get(int(item_id))
            if not isinstance(tree_item, QListWidgetItem):
                continue
            if (
                isinstance(prepared, tuple)
                and len(prepared) == 2
                and isinstance(prepared[1], QImage)
            ):
                identity = (str(prepared[0]), prepared[1].cacheKey())
                if self._applied_icons.get(int(item_id)) == identity:
                    continue
                pixmap = QPixmap.fromImage(prepared[1])
            else:
                identity = (str(prepared), 0)
                if self._applied_icons.get(int(item_id)) == identity:
                    continue
                pixmap = QPixmap(str(prepared))
            if pixmap.isNull():
                continue
            tree_item.setIcon(QIcon(pixmap.scaled(112, 112, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
            self._applied_icons[int(item_id)] = identity
            if selected is not None and selected.item_id == int(item_id):
                self._update_selected_item_icon(selected.item_id)

    def _handle_decoded_icon(self, generation: int, item_id: int, path: str, image: object) -> None:
        if not isinstance(image, QImage) or image.isNull():
            return
        self._apply_icons((int(generation), {int(item_id): (str(path), image)}))

    def _handle_icon_thread_finished_signal(self) -> None:
        thread = self.sender()
        if isinstance(thread, QThread):
            self._icon_thread_finished(thread)

    def _icon_thread_finished(self, thread: QThread) -> None:
        if not thread.wait(0):
            QTimer.singleShot(1, lambda: self._icon_thread_finished(thread))
            return
        self._icon_threads.discard(thread)
        self._icon_workers.pop(thread, None)
        thread.deleteLater()
        if not self._closing:
            self._visible_icon_timer.start()
        self._release_if_finished()

    def _update_buttons(self) -> None:
        busy = bool(self._search_request_id or self._scope_request_id or self._search_timer.isActive())
        self._previous_button.setEnabled(not busy and self._page_start > 0)
        self._next_button.setEnabled(not busy and self._page_start + self._page_size < self._total_matches)
        has_selection = bool(self._selected_item_ids())
        row = self._selected_row()
        has_assets = row is not None and bool(row.pac_files or row.model_stems or row.icon_paths)
        self._exact_button.setEnabled(not busy and has_assets)
        self._related_button.setEnabled(not busy and has_assets)
        self._clone_button.setEnabled(has_selection and callable(getattr(self._window, "open_new_item_studio", None)))

    def _clone_selected_as_new_item(self) -> None:
        item_ids = self._selected_item_ids()
        opener = getattr(self._window, "open_new_item_studio", None)
        if not item_ids or not callable(opener):
            return
        opener(int(item_ids[0]))
        self.accept()

    def closeEvent(self, event: object) -> None:
        self._finish_close()
        super().closeEvent(event)  # type: ignore[arg-type]

    def _finish_close(self) -> None:
        if self._closing:
            return
        self._save_settings()
        self._closing = True
        self._clear_failure()
        self._search_timer.stop()
        self._visible_icon_timer.stop()
        for attribute in ("_search_request_id", "_scope_request_id"):
            self._cancel_request(attribute)
        self._cancel_icon_loading()
        self._disconnect_service()
        self._release_if_finished()

    def _save_settings(self) -> None:
        if self._settings is None:
            return
        category, group = self._selected_filters()
        try:
            self._settings.setValue("ui/item_finder_geometry", self.saveGeometry())
            if self._item_splitter is not None:
                category_width, browse_width, detail_width = self._item_splitter.sizes()
                self._settings.setValue(
                    "ui/item_finder_splitter_sizes", [browse_width, detail_width, category_width]
                )
            self._settings.setValue("ui/item_finder_search_text", self._search_edit.text())
            self._settings.setValue("ui/item_finder_category", category or "")
            self._settings.setValue("ui/item_finder_group", group or "")
            self._settings.setValue("ui/item_finder_only_dlc", self._only_dlc.isChecked())
            self._settings.setValue("ui/item_finder_hide_unequippable", self._hide_unequippable.isChecked())
            self._settings.setValue("ui/item_finder_armor_fit", self._armor_fit.currentData())
            self._settings.setValue("ui/item_finder_page_start", self._page_start)
            if self._facets_ready:
                self._expanded_categories = {
                    str(item.data(0, Qt.UserRole)[0])
                    for index in range(1, self._category_tree.topLevelItemCount())
                    if (item := self._category_tree.topLevelItem(index)).isExpanded()
                }
            self._settings.setValue("ui/item_finder_expanded_categories", sorted(self._expanded_categories))
            selected = self._selected_item_ids()
            expected_selection = (self._preferred_item_id,) if self._preferred_item_id else ()
            if self._restore_pending and (not self._facets_ready or selected == expected_selection):
                selected_id = self._preferred_item_id
                scroll_value = self._preferred_scroll_value
                detail_scroll = self._preferred_detail_scroll
            elif self._search_request_id is not None or self._search_timer.isActive():
                # The visible rows still belong to the previous search.
                selected_id, scroll_value, detail_scroll = 0, 0, 0
            else:
                selected_id = selected[0] if selected else 0
                scroll_value = self._item_grid.verticalScrollBar().value()
                detail_scroll = self._detail_scroll.verticalScrollBar().value()
            self._settings.setValue("ui/item_finder_selected_item_id", selected_id)
            self._settings.setValue("ui/item_finder_scroll_value", scroll_value)
            self._settings.setValue("ui/item_finder_detail_scroll_value", detail_scroll)
            self._settings.setValue("ui/item_finder_category_scroll_value", (
                self._preferred_category_scroll if self._restore_pending or not self._facets_ready
                else self._category_tree.verticalScrollBar().value()
            ))
        except Exception:
            pass

    def _release_if_finished(self) -> None:
        if not self._closing or self._icon_threads:
            return
        retained = getattr(self._window, "_remote_archive_finder_dialogs", None)
        if isinstance(retained, set):
            retained.discard(self)

    def _pending_scope_model_stems(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                stem
                for item_id in getattr(self, "_pending_scope_item_ids", ())
                for stem in tuple(getattr(self._rows.get(item_id), "model_stems", ()) or ())
                if str(stem or "").strip()
            )
        )


def show_remote_archive_finder(window: object) -> None:
    dialog = RemoteArchiveFinderDialog(window)
    retained = getattr(window, "_remote_archive_finder_dialogs", None)
    if not isinstance(retained, set):
        retained = set()
        setattr(window, "_remote_archive_finder_dialogs", retained)
    retained.add(dialog)
    dialog.exec()
    dialog.close()
    dialog._release_if_finished()


__all__ = ["RemoteArchiveFinderDialog", "show_remote_archive_finder"]
