from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.library.item_icons import ITEM_ICON_DEFAULT_BACKGROUND_MODE, normalize_item_icon_background_mode
from cdmw.ui.button_icons import icon_button
from cdmw.ui.list_columns import ListColumns
from cdmw.ui.page_header import PANEL_GAP, header_bar, new_panel, page_title
from cdmw.ui.panel_widgets import CollapsibleSection
from cdmw.ui.widgets import PreviewLabel, PreviewScrollArea
from cdmw.ui.wrapping_layout import BesideOrBelow, WrappingLayout

_PICTURE_BESIDE_RESULT = 820


class _PathHintLabel(QLabel):
    """Word-wrapped hint label that breaks long paths cleanly at separators."""

    def __init__(
        self,
        text: str = "",
        *,
        hide_when_empty: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        self._full_text = ""
        self._hide_when_empty = bool(hide_when_empty)
        super().__init__(parent)
        self.setObjectName("HintLabel")
        self.setWordWrap(True)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self.setText(text)

    def text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:  # noqa: N802 - Qt override
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        super().setText(self._full_text.replace("\\", "\\\u200b").replace("/", "/\u200b"))
        if self._hide_when_empty:
            self.setVisible(bool(self._full_text.strip()))


def build_header(tab: object) -> QWidget:
    """The page's name, and the two ways to put the finished icon into a mod."""

    bar, row = header_bar("ItemIconsHeader")
    tab.add_to_loose_mod_button = QPushButton("Add to a Mod Folder...")
    tab.add_to_loose_mod_button.setToolTip("Put the icon into a loose mod folder that you already have.")
    tab.export_generated_button = QPushButton("Export Icon...")
    tab.export_generated_button.setProperty("primaryAction", True)
    tab.export_generated_button.setToolTip("Write the icon into a folder you choose, with the game's own path.")
    row.addWidget(page_title("Item Icons"))
    row.addStretch(1)
    row.addWidget(tab.add_to_loose_mod_button)
    row.addWidget(tab.export_generated_button)
    return bar


def build_roots_panel(tab: object) -> QWidget:
    roots_group = QGroupBox("Picture Folders")
    roots_layout = QVBoxLayout(roots_group)
    roots_layout.setSpacing(6)
    tab.roots_list = QListWidget()
    tab.roots_list.setMinimumHeight(48)
    tab.roots_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    tab.roots_list.setTextElideMode(Qt.TextElideMode.ElideNone)
    tab.roots_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    roots_layout.addWidget(tab.roots_list, stretch=1)
    root_buttons = QGridLayout()
    root_buttons.setContentsMargins(0, 0, 0, 0)
    root_buttons.setSpacing(6)
    tab.add_root_button = QPushButton("Add Folder...")
    tab.remove_root_button = QPushButton("Remove")
    tab.remove_root_button.setToolTip("Take the selected folder off this list. Its pictures stay on your disk.")
    tab.rescan_button = QPushButton("Rescan")
    tab.rescan_button.setToolTip("Look for new pictures in these folders.")
    tab.open_edited_folder_button = QPushButton("Edited Pictures")
    tab.open_edited_folder_button.setToolTip("Open the folder where pictures you edited are saved.")
    root_buttons.addWidget(tab.add_root_button, 0, 0)
    root_buttons.addWidget(tab.remove_root_button, 0, 1)
    root_buttons.addWidget(tab.rescan_button, 1, 0)
    root_buttons.addWidget(tab.open_edited_folder_button, 1, 1)
    roots_layout.addLayout(root_buttons)
    tab.roots_status_label = _PathHintLabel("")
    tab.roots_status_label.setContentsMargins(0, 2, 0, 2)
    roots_layout.addWidget(tab.roots_status_label)

    tab.add_root_button.clicked.connect(tab.add_library_root)
    tab.remove_root_button.clicked.connect(tab.remove_selected_library_root)
    tab.rescan_button.clicked.connect(lambda _checked=False: tab.scan_library(show_status=True))
    tab.open_edited_folder_button.clicked.connect(tab.open_edited_folder)
    return roots_group


#: The icon sources' empty states (P11 step 6).
ICON_SOURCES_NO_FOLDER_TEXT = "Add a folder of icon images to build your icon library."
ICON_SOURCES_NONE_FOUND_TEXT = "No icon images were found in your folders. Add another folder, or rescan after adding images."


def build_library_panel(tab: object) -> QWidget:
    box, layout = new_panel()
    # P11 step 6: with no icon sources, the filter and the list give their place to an
    # empty state that adds a folder (or rescans the folders already added).
    from cdmw.ui.empty_states import ActionEmptyState, EmptyStateSwitch

    sources_area = QWidget()
    sources_layout = QVBoxLayout(sources_area)
    sources_layout.setContentsMargins(0, 0, 0, 0)
    sources_layout.setSpacing(layout.spacing())
    tab.sources_empty_state = ActionEmptyState(ICON_SOURCES_NO_FOLDER_TEXT, "Add Folder", icon="image", run=tab.add_library_root)
    tab.sources_switch = EmptyStateSwitch(sources_area, tab.sources_empty_state)
    layout.addWidget(tab.sources_switch, stretch=1)
    filter_row = QHBoxLayout()
    tab.filter_edit = QLineEdit()
    tab.filter_edit.setPlaceholderText("Filter name, path, tags, or notes")
    tab.favorite_only_checkbox = QCheckBox("Favorites")
    filter_row.addWidget(tab.filter_edit, stretch=1)
    filter_row.addWidget(tab.favorite_only_checkbox)
    sources_layout.addLayout(filter_row)
    tab.records_tree = QTreeWidget()
    tab.records_tree.setColumnCount(5)
    tab.records_tree.setHeaderLabels(["Name", "Size", "Tags", "Kind", "Path"])
    tab.records_tree.setRootIsDecorated(False)
    tab.records_tree.setAlternatingRowColors(True)
    tab.records_tree.setUniformRowHeights(True)
    tab.records_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    tab.records_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    tab.records_tree.header().setSortIndicator(0, Qt.SortOrder.AscendingOrder)
    tab.records_tree.setSortingEnabled(True)
    tab.records_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    tab.records_tree.header().setStretchLastSection(False)
    tab.records_tree.header().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    tab.records_tree.header().resizeSection(0, 210)
    tab.records_tree.header().resizeSection(1, 80)
    tab.records_tree.header().resizeSection(2, 140)
    tab.records_tree.header().resizeSection(3, 80)
    tab.records_tree.header().resizeSection(4, 240)
    # Where a picture is stands under it once it is selected.
    tab.records_columns = ListColumns(tab.records_tree, "item_icon_pictures", (0, 1, 2, 3),
                                      least={0: 20, 2: 12}, spare=0)
    sources_layout.addWidget(tab.records_tree, stretch=1)
    tab.library_status_label = QLabel("No pictures yet.")
    tab.library_status_label.setObjectName("HintLabel")
    tab.library_status_label.setWordWrap(True)
    layout.addWidget(tab.library_status_label)

    tab.filter_edit.textChanged.connect(lambda _text="": tab._schedule_records_tree_population())
    tab.favorite_only_checkbox.toggled.connect(lambda _checked=False: tab._schedule_records_tree_population())
    tab.records_tree.currentItemChanged.connect(lambda current, _previous: tab._handle_record_selection(current))
    tab.records_tree.itemDoubleClicked.connect(lambda _item, _column: tab.open_selected_in_texture_editor())
    tab.records_tree.customContextMenuRequested.connect(tab._show_records_context_menu)
    return box


def build_preview_panel(tab: object) -> QWidget:
    source_group = tab.source_group = QGroupBox("1. Picture")
    source_layout = tab._item_icons_source_layout = QVBoxLayout(source_group)
    source_layout.setContentsMargins(8, 8, 8, 8)
    source_layout.setSpacing(6)
    tab.source_preview_label = PreviewLabel("Select a picture in the list.")
    tab.source_preview_scroll = PreviewScrollArea()
    tab.source_preview_scroll.setWidgetResizable(False)
    tab.source_preview_scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
    tab.source_preview_scroll.setWidget(tab.source_preview_label)
    tab.source_preview_label.attach_scroll_area(tab.source_preview_scroll)
    source_layout.addWidget(tab.source_preview_scroll, stretch=1)
    tab.source_meta_label = _PathHintLabel("", hide_when_empty=True)
    source_layout.addWidget(tab.source_meta_label)

    tab.open_editor_button = QPushButton("Edit in Textures")
    tab.open_editor_button.setToolTip("Open this picture in Textures > Edit.")
    tab.delete_source_button = QPushButton("Delete Picture...")
    tab.delete_source_button.setToolTip("Delete this picture from your disk.")
    tab.delete_source_button.setEnabled(False)
    source_actions = QHBoxLayout()
    source_actions.setContentsMargins(0, 0, 0, 0)
    source_actions.setSpacing(6)
    source_actions.addWidget(tab.open_editor_button)
    source_actions.addWidget(tab.delete_source_button)
    source_actions.addStretch(1)
    source_layout.addLayout(source_actions)

    # Tags and notes only help to find a picture again, so they start folded.
    tab.details_section = CollapsibleSection("Favorite, tags and notes")
    metadata_grid = tab._item_icons_metadata_grid = QGridLayout()
    metadata_grid.setContentsMargins(0, 0, 0, 0)
    metadata_grid.setHorizontalSpacing(6)
    metadata_grid.setVerticalSpacing(6)
    tab.favorite_checkbox = QCheckBox("Favorite")
    tab.tags_edit = QLineEdit()
    tab.tags_edit.setMinimumWidth(0)
    tab.tags_edit.setPlaceholderText("comma separated tags")
    tab.notes_edit = QPlainTextEdit()
    tab.notes_edit.setMinimumWidth(0)
    tab.notes_edit.setMaximumHeight(52)
    tab.notes_edit.setPlaceholderText("Notes")
    tab.save_metadata_button = QPushButton("Save Tags and Notes")
    metadata_grid.addWidget(tab.favorite_checkbox, 0, 0, 1, 2)
    metadata_grid.addWidget(QLabel("Tags"), 1, 0)
    metadata_grid.addWidget(tab.tags_edit, 1, 1)
    metadata_grid.addWidget(QLabel("Notes"), 2, 0)
    metadata_grid.addWidget(tab.notes_edit, 2, 1)
    metadata_grid.addWidget(tab.save_metadata_button, 3, 1, Qt.AlignmentFlag.AlignLeft)
    metadata_grid.setColumnStretch(1, 1)
    tab.details_section.body_layout.addLayout(metadata_grid)
    source_layout.addWidget(tab.details_section)

    # The picture and the icon made of it stand beside each other in a wide window.
    icon_side = QWidget()
    layout = QVBoxLayout(icon_side)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(PANEL_GAP)
    item_group = tab.item_group = QGroupBox("2. Game Icon to Replace")
    item_layout = QVBoxLayout(item_group)
    item_layout.setContentsMargins(8, 8, 8, 8)
    item_layout.setSpacing(6)
    tab.target_filter_edit = QLineEdit()
    tab.target_filter_edit.setMinimumWidth(0)
    tab.target_filter_edit.setClearButtonEnabled(True)
    tab.target_filter_edit.setPlaceholderText("Search the game's icons by name, such as sword_0015")
    item_layout.addWidget(tab.target_filter_edit)
    tab.target_combo = QComboBox()
    tab.target_combo.setMinimumWidth(0)
    tab.target_combo.setProperty("_i18n_translate_combo_items", True)
    tab.target_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    item_layout.addWidget(tab.target_combo)
    tab.target_match_label = _PathHintLabel("", hide_when_empty=True)
    item_layout.addWidget(tab.target_match_label)
    tab.use_archive_selection_button = QPushButton("Use File from Browse Archives")
    tab.use_archive_selection_button.setToolTip("Use the item icon selected in Browse Archives.")
    tab.open_target_archive_button = QPushButton("Show in Browse Archives")
    tab.refresh_targets_button = QPushButton("Refresh")
    tab.refresh_targets_button.setToolTip("Read the game's icon list again.")
    item_actions = WrappingLayout()
    item_actions.setSpacing(6)
    item_actions.addWidget(tab.use_archive_selection_button)
    item_actions.addWidget(tab.open_target_archive_button)
    item_actions.addWidget(tab.refresh_targets_button)
    item_layout.addLayout(item_actions)
    layout.addWidget(item_group)

    target_group = tab.target_group = QGroupBox("3. Result")
    target_layout = tab._item_icons_target_layout = QVBoxLayout(target_group)
    target_layout.setContentsMargins(8, 8, 8, 8)
    target_layout.setSpacing(6)
    background_row = QHBoxLayout()
    background_row.setSpacing(6)
    tab.background_mode_combo = QComboBox()
    tab.background_mode_combo.setMinimumWidth(0)
    tab.background_mode_combo.setAccessibleName("Background")
    tab.background_mode_combo.setToolTip("What stands behind the picture in the finished icon.")
    tab.background_mode_combo.addItem("Transparent background", "auto_transparent")
    tab.background_mode_combo.addItem("Keep the picture's background", "keep_source")
    tab.background_mode_combo.addItem("Use the game icon's background", "target_underlay")
    saved_background_mode = normalize_item_icon_background_mode(
        tab.settings.value("item_icons/background_mode", ITEM_ICON_DEFAULT_BACKGROUND_MODE)
    )
    saved_index = tab.background_mode_combo.findData(saved_background_mode)
    if saved_index >= 0:
        tab.background_mode_combo.setCurrentIndex(saved_index)
    background_row.addWidget(tab.background_mode_combo, stretch=1)
    tab.preview_final_button = icon_button("refresh", "Update Preview")
    background_row.addWidget(tab.preview_final_button)
    target_layout.addLayout(background_row)
    tab.final_preview_label = PreviewLabel("Choose a picture and a game icon.")
    tab.final_preview_scroll = PreviewScrollArea()
    tab.final_preview_scroll.setWidgetResizable(False)
    tab.final_preview_scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
    tab.final_preview_scroll.setWidget(tab.final_preview_label)
    tab.final_preview_label.attach_scroll_area(tab.final_preview_scroll)
    target_layout.addWidget(tab.final_preview_scroll, stretch=1)
    tab.target_meta_label = _PathHintLabel("", hide_when_empty=True)
    target_layout.addWidget(tab.target_meta_label)
    layout.addWidget(target_group, stretch=1)

    tab.save_metadata_button.clicked.connect(tab.save_selected_metadata)
    tab.open_editor_button.clicked.connect(tab.open_selected_in_texture_editor)
    tab.delete_source_button.clicked.connect(tab.delete_selected_source)
    tab.refresh_targets_button.clicked.connect(lambda _checked=False: tab.refresh_targets(force=True))
    tab.target_filter_edit.textChanged.connect(lambda _text="": tab._target_filter_timer.start())
    tab.target_combo.currentIndexChanged.connect(lambda _index=0: tab.update_final_preview())
    tab.background_mode_combo.currentIndexChanged.connect(lambda _index=0: tab._handle_background_mode_changed())
    tab.use_archive_selection_button.clicked.connect(tab.use_archive_selection_as_target)
    tab.open_target_archive_button.clicked.connect(tab.open_current_target_in_archive_browser)
    tab.preview_final_button.clicked.connect(lambda _checked=False: tab.update_final_preview(show_errors=True))
    tab.export_generated_button.clicked.connect(tab.export_generated_icon)
    tab.add_to_loose_mod_button.clicked.connect(tab.add_to_existing_loose_mod)

    for preview, scroll in (
        (tab.source_preview_label, tab.source_preview_scroll),
        (tab.final_preview_label, tab.final_preview_scroll),
    ):
        preview.set_empty_minimum_size(QSize(96, 72))
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(84)
    return BesideOrBelow(source_group, icon_side, beside=_PICTURE_BESIDE_RESULT, below=(2, 3), spacing=PANEL_GAP)

__all__ = [
    "build_header",
    "build_library_panel",
    "build_preview_panel",
    "build_roots_panel",
]
