from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QFrame,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.ui.research.help_widgets import (
    make_research_help_button as _make_help_button,
)
from cdmw.ui.research.layout_state import (
    research_notes_splitter_default_sizes,
)
from cdmw.ui.research.models import archive_picker_item_kind as _archive_picker_item_kind
from cdmw.ui.research.tab_builders import build_preview_zoom_controls
from cdmw.ui.research.tree_helpers import make_research_tree_columns_persistent
from cdmw.ui.wrapping_layout import WrappingLayout
from cdmw.ui.widgets import ArchiveDetailsEditor, EmptyStateTreeWidget, PreviewLabel, PreviewScrollArea


def _surface_card(margins: tuple[int, int, int, int] = (8, 8, 8, 8), spacing: int = 6) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setProperty("surfaceCard", True)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return card, layout


def build_archive_picker_group(self) -> QWidget:
    group, layout = _surface_card(margins=(8, 8, 8, 8), spacing=6)

    list_row = QHBoxLayout()
    list_row.setSpacing(6)
    self.archive_picker_refresh_button = QPushButton("Reload List")
    self.archive_picker_refresh_button.setToolTip(
        "Reload this list from the current Browse Archives view and filter."
    )
    self.archive_picker_use_reference_button = QPushButton("Find References")
    self.archive_picker_use_reference_button.setToolTip(
        "Open the selected file on the References page and resolve what points at it. Double-clicking a file does the same."
    )
    self.archive_picker_use_note_button = QPushButton("Add Note")
    self.archive_picker_use_note_button.setToolTip("Open the selected file on the Notes page.")
    self.archive_picker_view_combo = QComboBox()
    self.archive_picker_view_combo.addItem("Flat files", "flat")
    self.archive_picker_view_combo.addItem("Folders", "folders")
    self.archive_picker_view_combo.setToolTip(
        "Flat files lists the current Browse Archives results directly. Folders keeps the path tree for broad browsing."
    )
    list_row.addWidget(QLabel("View"))
    list_row.addWidget(self.archive_picker_view_combo)
    list_row.addWidget(
        _make_help_button(
            "Uses the current Browse Archives scan/filter state so you can pick files for Research without leaving this tab. DDS semantics can still use loaded archive sidecars when they are available."
        )
    )
    list_row.addStretch(1)
    list_row.addWidget(self.archive_picker_refresh_button)
    layout.addLayout(list_row)

    self.archive_picker_status_label = QLabel("Load or filter archives first to browse related files here.")
    self.archive_picker_status_label.setWordWrap(True)
    self.archive_picker_status_label.setObjectName("HintLabel")
    layout.addWidget(self.archive_picker_status_label)

    self.archive_picker_splitter = QSplitter(Qt.Vertical)
    self.archive_picker_splitter.setChildrenCollapsible(False)

    tree_container = QWidget()
    tree_container.setMinimumHeight(170)
    tree_layout = QVBoxLayout(tree_container)
    tree_layout.setContentsMargins(0, 0, 0, 0)
    tree_layout.setSpacing(6)
    self.archive_picker_tree = EmptyStateTreeWidget(
        "No archive files",
        "Scan archives or broaden the Browse Archives filter to populate this picker.",
    )
    self.archive_picker_tree.setHeaderLabels(["Name", "Type", "Package"])
    self.archive_picker_tree.setSelectionMode(QAbstractItemView.SingleSelection)
    self.archive_picker_tree.setSelectionBehavior(QTreeWidget.SelectRows)
    self.archive_picker_tree.setAlternatingRowColors(False)
    self.archive_picker_tree.setRootIsDecorated(True)
    self.archive_picker_tree.setUniformRowHeights(True)
    self.archive_picker_tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
    self.archive_picker_tree.setProperty("_cdmwKeepElide", True)
    self.archive_picker_tree.setProperty("_cdmwKeepFixedColumns", True)
    self.archive_picker_tree.header().setStretchLastSection(False)
    self.archive_picker_tree.header().setSectionResizeMode(0, QHeaderView.Interactive)
    self.archive_picker_tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
    self.archive_picker_tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
    make_research_tree_columns_persistent(self.archive_picker_tree, self.settings, "archive_picker")
    tree_layout.addWidget(self.archive_picker_tree)
    # What to do with the selected file stands under the list.
    file_row = QHBoxLayout()
    file_row.setSpacing(6)
    file_row.addWidget(self.archive_picker_use_reference_button)
    file_row.addWidget(self.archive_picker_use_note_button)
    file_row.addStretch(1)
    tree_layout.addLayout(file_row)
    self.archive_picker_splitter.addWidget(tree_container)

    preview_group = QWidget()
    preview_group.setMinimumHeight(180)
    preview_layout = QVBoxLayout(preview_group)
    preview_layout.setContentsMargins(0, 4, 0, 0)
    preview_layout.setSpacing(6)

    preview_title_row = WrappingLayout()
    preview_title_row.setSpacing(6)
    self.archive_picker_preview_title_label = QLabel("Select an archive file")
    self.archive_picker_preview_title_label.setObjectName("FlatSectionTitle")
    self.archive_picker_preview_title_label.setWordWrap(True)
    (
        self.archive_picker_preview_zoom_out_button,
        self.archive_picker_preview_zoom_fit_button,
        self.archive_picker_preview_zoom_100_button,
        self.archive_picker_preview_zoom_in_button,
        self.archive_picker_preview_zoom_value,
    ) = build_preview_zoom_controls()
    preview_layout.addWidget(self.archive_picker_preview_title_label)
    preview_title_row.addWidget(self.archive_picker_preview_zoom_out_button)
    preview_title_row.addWidget(self.archive_picker_preview_zoom_fit_button)
    preview_title_row.addWidget(self.archive_picker_preview_zoom_100_button)
    preview_title_row.addWidget(self.archive_picker_preview_zoom_in_button)
    preview_title_row.addWidget(self.archive_picker_preview_zoom_value)
    preview_layout.addLayout(preview_title_row)

    self.archive_picker_preview_meta_label = QLabel("Select a file in Archive Files to preview it here.")
    self.archive_picker_preview_meta_label.setWordWrap(True)
    self.archive_picker_preview_meta_label.setObjectName("HintLabel")
    preview_layout.addWidget(self.archive_picker_preview_meta_label)

    self.archive_picker_preview_warning_label = QLabel("")
    self.archive_picker_preview_warning_label.setWordWrap(True)
    self.archive_picker_preview_warning_label.setObjectName("WarningText")
    self.archive_picker_preview_warning_label.setVisible(False)
    preview_layout.addWidget(self.archive_picker_preview_warning_label)

    self.archive_picker_preview_stack = QStackedWidget()
    self.archive_picker_preview_label = PreviewLabel("Select a file to preview it here.")
    self.archive_picker_preview_scroll = PreviewScrollArea()
    self.archive_picker_preview_scroll.setWidgetResizable(False)
    self.archive_picker_preview_scroll.setAlignment(Qt.AlignCenter)
    self.archive_picker_preview_scroll.setWidget(self.archive_picker_preview_label)
    self.archive_picker_preview_label.attach_scroll_area(self.archive_picker_preview_scroll)
    self.archive_picker_preview_label.set_wheel_zoom_handler(self._adjust_archive_picker_preview_zoom)
    self.archive_picker_preview_text_edit = QPlainTextEdit()
    self.archive_picker_preview_text_edit.setReadOnly(True)
    self.archive_picker_preview_info_edit = QPlainTextEdit()
    self.archive_picker_preview_info_edit.setReadOnly(True)
    self.archive_picker_preview_stack.addWidget(self.archive_picker_preview_scroll)
    self.archive_picker_preview_stack.addWidget(self.archive_picker_preview_text_edit)
    self.archive_picker_preview_stack.addWidget(self.archive_picker_preview_info_edit)

    self.archive_picker_preview_details_edit = ArchiveDetailsEditor(
        theme_key=self.current_theme_key,
        highlight_style=self._current_text_highlight_style(),
        color_scheme=self._current_preview_color_scheme(),
    )
    self.archive_picker_preview_details_edit.document().setMaximumBlockCount(2000)
    self.archive_picker_preview_tabs = QTabWidget()
    self.archive_picker_preview_tabs.setDocumentMode(True)
    preview_tab = QWidget()
    preview_tab_layout = QVBoxLayout(preview_tab)
    preview_tab_layout.setContentsMargins(0, 4, 0, 0)
    preview_tab_layout.setSpacing(0)
    preview_tab_layout.addWidget(self.archive_picker_preview_stack)
    details_tab = QWidget()
    details_tab_layout = QVBoxLayout(details_tab)
    details_tab_layout.setContentsMargins(0, 4, 0, 0)
    details_tab_layout.setSpacing(0)
    details_tab_layout.addWidget(self.archive_picker_preview_details_edit)
    self.archive_picker_preview_tabs.addTab(preview_tab, "Preview")
    self.archive_picker_preview_tabs.addTab(details_tab, "Details")
    preview_layout.addWidget(self.archive_picker_preview_tabs, stretch=1)
    self.archive_picker_splitter.addWidget(preview_group)
    self.archive_picker_splitter.setStretchFactor(0, 44)
    self.archive_picker_splitter.setStretchFactor(1, 56)
    self.archive_picker_splitter.setSizes([280, 340])
    layout.addWidget(self.archive_picker_splitter, stretch=1)

    self.archive_picker_refresh_button.clicked.connect(self.refresh_archive_picker)
    self.archive_picker_view_combo.currentIndexChanged.connect(self._handle_archive_picker_view_changed)
    self.archive_picker_use_reference_button.clicked.connect(self.use_selected_archive_picker_for_reference)
    self.archive_picker_use_note_button.clicked.connect(self.use_selected_archive_picker_for_note)
    self.archive_picker_tree.currentItemChanged.connect(self._handle_archive_picker_current_item_change)
    self.archive_picker_tree.itemExpanded.connect(self._handle_archive_picker_item_expanded)
    self.archive_picker_tree.itemDoubleClicked.connect(
        lambda item, _column: self.use_selected_archive_picker_for_reference()
        if _archive_picker_item_kind(item) == "file"
        else None
    )
    self.archive_picker_preview_zoom_fit_button.clicked.connect(self._set_archive_picker_preview_fit_mode)
    self.archive_picker_preview_zoom_100_button.clicked.connect(lambda: self._set_archive_picker_preview_zoom_factor(1.0))
    self.archive_picker_preview_zoom_out_button.clicked.connect(lambda: self._adjust_archive_picker_preview_zoom(-1))
    self.archive_picker_preview_zoom_in_button.clicked.connect(lambda: self._adjust_archive_picker_preview_zoom(1))
    return group


def build_analysis_detail_group(self) -> QWidget:
    detail_group, detail_layout = _surface_card(margins=(10, 8, 10, 10), spacing=6)
    title = QLabel("Selected Result Details")
    title.setObjectName("FlatSectionTitle")
    detail_layout.addWidget(title)
    self.analysis_detail_label = QLabel(
        "Select a row in Mip Analysis or Normal Maps to inspect details."
    )
    self.analysis_detail_label.setWordWrap(True)
    self.analysis_detail_label.setObjectName("HintLabel")
    detail_layout.addWidget(self.analysis_detail_label)
    self.analysis_detail_edit = QPlainTextEdit()
    self.analysis_detail_edit.setReadOnly(True)
    self.analysis_detail_edit.setPlaceholderText(
        "Detailed analysis context and warnings will appear here."
    )
    detail_layout.addWidget(self.analysis_detail_edit, stretch=1)
    return detail_group


def build_notes_tab(self) -> QWidget:
    tab = QWidget()
    layout = QVBoxLayout(tab)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)

    self.notes_splitter = QSplitter(Qt.Vertical)
    splitter = self.notes_splitter
    splitter.setChildrenCollapsible(False)
    layout.addWidget(splitter, stretch=1)

    notes_group, notes_layout = _surface_card(margins=(10, 8, 10, 10), spacing=8)
    use_row = WrappingLayout()
    use_row.setSpacing(6)
    self.notes_use_archive_button = QPushButton("Use Selected File")
    self.notes_use_archive_button.setToolTip("Use the file selected in the file list (untick Notes to see it).")
    self.notes_use_search_button = QPushButton("Use Selected Search Result")
    self.notes_use_search_button.setToolTip("Use the result selected in the Search File Text tool.")
    self.notes_use_compare_button = QPushButton("Use Selected Compare File")
    self.notes_use_compare_button.setToolTip("Use the file selected in the Textures tool's Compare view.")
    use_row.addWidget(self.notes_use_archive_button)
    use_row.addWidget(self.notes_use_search_button)
    use_row.addWidget(self.notes_use_compare_button)
    notes_layout.addLayout(use_row)

    form = QFormLayout()
    form.setHorizontalSpacing(6)
    form.setVerticalSpacing(6)
    self.notes_target_edit = QLineEdit()
    self.notes_target_edit.setPlaceholderText("Archive path, search result, or any name")
    self.notes_source_label = QLabel("manual")
    self.notes_source_label.setObjectName("HintLabel")
    self.notes_tags_edit = QLineEdit()
    self.notes_tags_edit.setPlaceholderText("comma,separated,tags")
    form.addRow("Target", self.notes_target_edit)
    form.addRow("Source", self.notes_source_label)
    form.addRow("Tags", self.notes_tags_edit)
    notes_layout.addLayout(form)
    self.notes_edit = QPlainTextEdit()
    self.notes_edit.setPlaceholderText(
        "Add freeform notes, discoveries, unresolved questions, or file relationships here."
    )
    notes_layout.addWidget(self.notes_edit, stretch=1)
    buttons = QHBoxLayout()
    buttons.setSpacing(6)
    self.notes_save_button = QPushButton("Save Note")
    self.notes_save_button.setProperty("primaryAction", True)
    self.notes_delete_button = QPushButton("Delete Note")
    buttons.addWidget(self.notes_save_button)
    buttons.addWidget(self.notes_delete_button)
    buttons.addStretch(1)
    notes_layout.addLayout(buttons)
    splitter.addWidget(notes_group)

    list_group, list_layout = _surface_card(margins=(10, 8, 10, 10), spacing=6)
    list_title = QLabel("Saved Notes")
    list_title.setObjectName("FlatSectionTitle")
    list_layout.addWidget(list_title)
    self.notes_tree = EmptyStateTreeWidget(
        "No notes saved",
        "Saved research notes for archive, search, and compare targets will appear here.",
    )
    self.notes_tree.setRootIsDecorated(False)
    self.notes_tree.setAlternatingRowColors(False)
    self.notes_tree.setHeaderLabels(["Target", "Tags", "Updated", "Source"])
    self.notes_tree.header().resizeSection(0, 360)
    self.notes_tree.header().resizeSection(1, 200)
    self.notes_tree.header().resizeSection(2, 180)
    make_research_tree_columns_persistent(self.notes_tree, self.settings, "notes")
    list_layout.addWidget(self.notes_tree)
    splitter.addWidget(list_group)
    splitter.setSizes(research_notes_splitter_default_sizes())
    return tab
