"""The Set Up Online Catalogue window: where the online models come from and what to download.

The catalogue is set up once and then only searched, so its settings live in their own
window instead of taking a pane of the page.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from cdmw.domain.library.models import DEFAULT_MODEL_MIRROR_URL
from cdmw.ui.widgets import CollapsibleSection

_FILE_OPTIONS = (
    ("gltf", "glTF ZIP", ""),
    ("glb", "GLB", ""),
    ("source", "Source ZIP", "Original source ZIP (OBJ/FBX/etc.)"),
    ("extra", "Extra ZIP", ""),
)


def build_online_catalogue_dialog(tab: object, path_hint_label: type[QLabel]) -> QDialog:
    dialog = tab.online_catalogue_dialog = QDialog(tab)
    dialog.setObjectName("ModelLibraryOnlineCatalogueDialog")
    dialog.setWindowTitle("Set Up Online Catalogue")
    dialog.setMinimumWidth(460)
    outer = QVBoxLayout(dialog)
    outer.setContentsMargins(14, 14, 14, 14)
    outer.setSpacing(10)

    content = tab.mirror_group = QWidget()
    outer.addWidget(content)
    grid = QGridLayout(content)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(8)
    grid.setVerticalSpacing(8)
    grid.setColumnStretch(1, 1)

    tab.mirror_url_edit = QLineEdit()
    tab.mirror_url_edit.setMinimumWidth(0)
    tab.mirror_url_edit.setPlaceholderText(DEFAULT_MODEL_MIRROR_URL)
    tab.mirror_url_edit.setToolTip("The mirror that serves the models. Downloads start once an address is entered here.")
    grid.addWidget(QLabel("Web address"), 0, 0)
    grid.addWidget(tab.mirror_url_edit, 0, 1, 1, 2)

    tab.catalogue_dir_edit = QLineEdit()
    tab.catalogue_dir_edit.setMinimumWidth(0)
    tab.catalogue_dir_edit.setPlaceholderText("Local catalogue folder")
    tab.catalogue_dir_edit.setToolTip("The search index and the downloaded models are kept here.")
    tab.browse_catalogue_dir_button = QPushButton("Browse")
    grid.addWidget(QLabel("Save in"), 1, 0)
    grid.addWidget(tab.catalogue_dir_edit, 1, 1)
    grid.addWidget(tab.browse_catalogue_dir_button, 1, 2)

    tab.preferred_format_checks = {}
    selected = set(tab._settings_string_list("model_library/preferred_formats_json", default=("gltf",))) or {"gltf"}
    files_row = QHBoxLayout()
    files_row.setSpacing(12)
    for format_key, label, tooltip in _FILE_OPTIONS:
        checkbox = QCheckBox(label)
        if tooltip:
            checkbox.setToolTip(tooltip)
        checkbox.setChecked(format_key in selected)
        checkbox.toggled.connect(lambda _checked=False: tab._save_preferred_format_settings())
        tab.preferred_format_checks[format_key] = checkbox
        files_row.addWidget(checkbox)
    files_row.addStretch(1)
    grid.addWidget(QLabel("Download as"), 2, 0)
    grid.addLayout(files_row, 2, 1, 1, 2)

    tab.max_shards_spin = QSpinBox()
    tab.max_shards_spin.setRange(0, 100_000)
    tab.max_shards_spin.setSpecialValueText("All")
    tab.max_shards_spin.setValue(int(tab.settings.value("model_library/max_shards", 1000) or 1000))
    tab.max_shards_spin.setKeyboardTracking(False)
    tab.max_shards_spin.setToolTip("How many catalogue pages Build Search Index reads. More pages find more models and take longer.")
    tab.result_limit_spin = QSpinBox()
    tab.result_limit_spin.setRange(1, 5000)
    tab.result_limit_spin.setValue(int(tab.settings.value("model_library/result_limit", 100) or 100))
    tab.result_limit_spin.setKeyboardTracking(False)
    tab.result_limit_spin.setToolTip("How many models one search lists.")
    tab.index_current_search_checkbox = QCheckBox("Only index what matches the current search")
    tab.index_current_search_checkbox.setChecked(
        bool(tab.settings.value("model_library/index_current_search", False, type=bool))
    )
    tab.index_current_search_checkbox.setToolTip(
        "Rebuilds the local metadata database with only records matching the Search, License, Creator, Exclude creators, and Format fields. "
        "Catalogue pages still need to be read, but cached shard files are reused."
    )
    advanced = tab.online_catalogue_advanced = CollapsibleSection("Advanced")
    advanced_grid = QGridLayout()
    advanced_grid.setHorizontalSpacing(8)
    advanced_grid.setVerticalSpacing(8)
    advanced_grid.setColumnStretch(4, 1)
    advanced_grid.addWidget(QLabel("Index pages"), 0, 0)
    advanced_grid.addWidget(tab.max_shards_spin, 0, 1)
    advanced_grid.addWidget(QLabel("Results"), 0, 2)
    advanced_grid.addWidget(tab.result_limit_spin, 0, 3)
    advanced_grid.addWidget(tab.index_current_search_checkbox, 1, 0, 1, 5)
    advanced.body_layout.addLayout(advanced_grid)
    outer.addWidget(advanced)

    tab.catalogue_status_label = path_hint_label("")
    outer.addWidget(tab.catalogue_status_label)
    tab.online_catalogue_problem_label = QLabel("")
    tab.online_catalogue_problem_label.setObjectName("WarningText")
    tab.online_catalogue_problem_label.setWordWrap(True)
    tab.online_catalogue_problem_label.setVisible(False)
    outer.addWidget(tab.online_catalogue_problem_label)
    outer.addStretch(1)

    buttons = QHBoxLayout()
    buttons.setSpacing(8)
    buttons.addStretch(1)
    tab.close_online_catalogue_button = QPushButton("Close")
    tab.build_index_button = QPushButton("Build Search Index")
    tab.build_index_button.setProperty("primaryAction", True)
    buttons.addWidget(tab.close_online_catalogue_button)
    buttons.addWidget(tab.build_index_button)
    outer.addLayout(buttons)

    tab.browse_catalogue_dir_button.clicked.connect(tab.browse_catalogue_dir)
    tab.build_index_button.clicked.connect(tab._build_index_from_setup)
    tab.close_online_catalogue_button.clicked.connect(dialog.close)
    tab.index_current_search_checkbox.toggled.connect(
        lambda value: tab.settings.setValue("model_library/index_current_search", bool(value))
    )
    tab.max_shards_spin.valueChanged.connect(lambda value: tab.settings.setValue("model_library/max_shards", value))
    tab.result_limit_spin.valueChanged.connect(lambda value: tab.settings.setValue("model_library/result_limit", value))
    tab.mirror_url_edit.editingFinished.connect(tab._save_mirror_settings)
    tab.mirror_url_edit.textChanged.connect(lambda _value: tab._update_selection_state())
    tab.mirror_url_edit.textChanged.connect(lambda _value: tab._show_online_catalogue_problem(""))
    tab.catalogue_dir_edit.editingFinished.connect(tab._save_mirror_settings)
    dialog.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
    return dialog


__all__ = ["build_online_catalogue_dialog"]
