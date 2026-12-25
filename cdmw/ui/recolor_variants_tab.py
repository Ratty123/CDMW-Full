from __future__ import annotations

import dataclasses
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QSettings, Qt, QThread, QUrl, Signal, Slot
from PySide6.QtGui import QBrush, QColor, QCursor, QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cdmw.services.texture_workflow_service import (
    RecolorVariantAnalysis,
    RecolorVariantBuildResult,
    RecolorVariantOutputProfile,
    RecolorVariantPreviewImage,
    RecolorVariantRule,
    RecolorVariantTemplate,
    analyze_recolor_variant_package,
    export_recolor_variant_templates,
    import_recolor_variant_templates,
    load_recolor_variant_templates,
    matching_recolor_variant_rule,
    preview_recolor_variant_target_image,
    preview_recolor_variant_template,
    recolor_export_options_for_manager,
    save_recolor_variant_templates,
    texture_editor_settings_for_recolor_variant_rule,
)
from cdmw.models import RunCancelled, TextureEditorSourceBinding, TextureEditorToolSettings
from cdmw.ui.shell.lazy_tool_tab import created_tool_widget
from cdmw.ui.widgets import (
    CollapsibleSection,
    EmptyStatePanel,
    FlatSectionPanel,
    build_responsive_splitter_sizes,
    make_tree_columns_persistent,
    responsive_sidebar_bounds,
    set_sidebar_width_policy,
)
from cdmw.workers.recolor_variant_workers import RecolorVariantBuildWorker, RecolorVariantOperationWorker


class _RecolorPreviewLabel(QLabel):
    def __init__(self, placeholder: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(placeholder, parent)
        self._placeholder = placeholder
        self._source_pixmap = QPixmap()
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumHeight(220)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setObjectName("PreviewLabel")
        self.setProperty("surfaceCard", True)

    def set_placeholder(self, text: str = "") -> None:
        self._placeholder = text or self._placeholder
        self._source_pixmap = QPixmap()
        self.clear()
        self.setText(self._placeholder)

    def set_preview_path(self, path: Path, fallback: str) -> None:
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            self.set_placeholder(fallback)
            return
        self._placeholder = fallback
        self._source_pixmap = pixmap
        self.setText("")
        self._sync_pixmap()

    def set_preview_image(self, image: QImage, fallback: str) -> None:
        pixmap = QPixmap.fromImage(image)
        if pixmap.isNull():
            self.set_placeholder(fallback)
            return
        self._placeholder = fallback
        self._source_pixmap = pixmap
        self.setText("")
        self._sync_pixmap()

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(event)
        self._sync_pixmap()

    def _sync_pixmap(self) -> None:
        if self._source_pixmap.isNull():
            return
        target_size = self.contentsRect().size()
        if target_size.width() <= 1 or target_size.height() <= 1:
            return
        self.setPixmap(self._source_pixmap.scaled(target_size, Qt.KeepAspectRatio, Qt.SmoothTransformation))


from cdmw.ui.texture_workflow.recolor_mode import SharedRecolorModeMixin


class RecolorVariantsTab(SharedRecolorModeMixin, QWidget):
    status_message_requested = Signal(str, bool)
    open_recolor_target_in_editor_requested = Signal(str, object, object)

    def __init__(
        self,
        *,
        settings: QSettings,
        base_dir: Path,
        parent: Optional[QWidget] = None,
        workspace=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("RecolorVariantsTab")
        self.workspace = workspace
        self.settings = settings
        self.base_dir = Path(base_dir).expanduser().resolve()
        self.analysis: Optional[RecolorVariantAnalysis] = None
        self.templates: List[RecolorVariantTemplate] = list(load_recolor_variant_templates(self.base_dir))
        self.last_output_roots: tuple[Path, ...] = ()
        self.current_preview_image: Optional[RecolorVariantPreviewImage] = None
        self.worker_thread: Optional[QThread] = None
        self.build_worker: Optional[object] = None
        self._worker_kind = ""
        self._operation_request_id = 0
        self._operation_complete_handler: Optional[Callable[[object], None]] = None
        self._operation_error_handler: Optional[Callable[[str], None]] = None
        self._open_in_editor_after_preview_target_id = ""
        self._preview_again_target_id = ""

        if self.workspace is not None:
            self._build_shared_recolor_ui()
        else:
            root_layout = QVBoxLayout(self)
            root_layout.setContentsMargins(0, 0, 0, 0)
            root_layout.setSpacing(6)

            self.splitter = QSplitter(Qt.Horizontal)
            self.splitter.setChildrenCollapsible(False)
            root_layout.addWidget(self.splitter, stretch=1)

            controls_widget = QWidget()
            controls_layout = QVBoxLayout(controls_widget)
            controls_layout.setContentsMargins(0, 0, 0, 0)
            controls_layout.setSpacing(6)
            controls_layout.setAlignment(Qt.AlignTop)
            set_sidebar_width_policy(controls_widget, role="workflow")
            controls_scroll = QScrollArea()
            controls_scroll.setWidgetResizable(True)
            controls_scroll.setFrameShape(QScrollArea.NoFrame)
            controls_scroll.setWidget(controls_widget)
            self.splitter.addWidget(controls_scroll)

            main_widget = QWidget()
            main_layout = QVBoxLayout(main_widget)
            main_layout.setContentsMargins(0, 0, 0, 0)
            main_layout.setSpacing(6)
            self.splitter.addWidget(main_widget)
            content_min, _content_pref, _content_max = responsive_sidebar_bounds(self, role="wide")
            main_widget.setMinimumWidth(content_min)

            self.results_widget = QWidget()
            self.results_widget.setObjectName("RecolorVariantResultsPane")
            results_layout = QVBoxLayout(self.results_widget)
            results_layout.setContentsMargins(0, 0, 0, 0)
            results_layout.setSpacing(6)
            self.results_widget.setMinimumWidth(280)
            self.splitter.addWidget(self.results_widget)
            self.splitter.setStretchFactor(0, 0)
            self.splitter.setStretchFactor(1, 2)
            self.splitter.setStretchFactor(2, 0)
            self.splitter.setSizes(build_responsive_splitter_sizes(1680, [22, 58, 20], [340, 720, 280]))

            self.summary_label = QLabel("Choose a mod folder or .zip, then analyze it to see what can be recolored.")
            self.summary_label.setObjectName("HintLabel")
            self.summary_label.setWordWrap(True)
            controls_layout.addWidget(self.summary_label)

            self._build_source_section(controls_layout)
            self._build_template_section(controls_layout)
            self._build_output_section(controls_layout)
            self._build_results_section(results_layout)

            self.preview_summary_label = QLabel("Shows how many textures and colors the template changes, before you build.")
            self.preview_summary_label.setObjectName("RecolorVariantPreviewSummary")
            self.preview_summary_label.setWordWrap(True)
            main_layout.addWidget(self.preview_summary_label)

            self._build_selected_preview_section(main_layout)

            self.targets_tree = QTreeWidget()
            self.targets_tree.setObjectName("RecolorVariantTargetsTree")
            self.targets_tree.setHeaderLabels(["Target", "Kind", "Slot / Parameter", "Semantic", "State", "DDS"])
            self.targets_tree.setRootIsDecorated(False)
            self.targets_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
            self.targets_tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
            self.targets_tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
            self.targets_tree.header().setSectionResizeMode(3, QHeaderView.ResizeToContents)
            self.targets_tree.header().setSectionResizeMode(4, QHeaderView.ResizeToContents)
            self.targets_tree.header().setSectionResizeMode(5, QHeaderView.ResizeToContents)
            make_tree_columns_persistent(self.targets_tree, self.settings, "recolor_variants/targets_tree")
            self.targets_tree.itemSelectionChanged.connect(self._handle_target_selection_changed)
            main_layout.addWidget(self.targets_tree, stretch=3)

            self.empty_state = EmptyStatePanel(
                "No analysis loaded",
                "Analyze a mod to see its color textures and material colors.",
                compact=True,
            )
            self.empty_state.setVisible(True)
            main_layout.addWidget(self.empty_state)

        self._reload_template_combo()
        self._load_settings()
        self.source_path_edit.textChanged.connect(self._handle_source_path_changed)
        self._sync_template_editor()
        self._sync_action_state()

    def _build_results_section(self, parent_layout: QVBoxLayout) -> None:
        outputs_group = FlatSectionPanel("Build Outputs", body_margins=(8, 8, 8, 8), body_spacing=6)
        self.outputs_tree = QTreeWidget()
        self.outputs_tree.setObjectName("RecolorVariantOutputsTree")
        self.outputs_tree.setHeaderLabels(["Output folder", "Result", "Changed"])
        self.outputs_tree.setRootIsDecorated(False)
        self.outputs_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.outputs_tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.outputs_tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        make_tree_columns_persistent(self.outputs_tree, self.settings, "recolor_variants/outputs_tree")
        outputs_group.body_layout.addWidget(self.outputs_tree)
        parent_layout.addWidget(outputs_group, stretch=2)

        log_group = FlatSectionPanel("Build Log", body_margins=(8, 8, 8, 8), body_spacing=6)
        self.log_edit = QPlainTextEdit()
        self.log_edit.setObjectName("RecolorVariantBuildLog")
        self.log_edit.setReadOnly(True)
        self.log_edit.setMaximumBlockCount(2000)
        log_group.body_layout.addWidget(self.log_edit)
        parent_layout.addWidget(log_group, stretch=3)

    def _build_selected_preview_section(self, parent_layout: QVBoxLayout) -> None:
        section = FlatSectionPanel("Selected Preview", body_margins=(8, 8, 8, 8), body_spacing=6)
        section.setObjectName("RecolorVariantSelectedPreviewSection")
        self.preview_section = section
        self.selected_target_label = QLabel("Select an editable DDS target, then refresh the preview.")
        self.selected_target_label.setObjectName("RecolorVariantSelectedTarget")
        self.selected_target_label.setWordWrap(True)
        section.body_layout.addWidget(self.selected_target_label)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        self.refresh_selected_preview_button = QPushButton("Refresh Preview")
        self.open_selected_in_editor_button = QPushButton("Open In Editor")
        actions.addWidget(self.refresh_selected_preview_button)
        actions.addWidget(self.open_selected_in_editor_button)
        actions.addStretch(1)
        section.body_layout.addLayout(actions)

        image_row = QHBoxLayout()
        image_row.setContentsMargins(0, 0, 0, 0)
        image_row.setSpacing(6)
        self.preview_source_image_label = _RecolorPreviewLabel("Before")
        self.preview_source_image_label.setObjectName("RecolorVariantBeforePreview")
        self.preview_result_image_label = _RecolorPreviewLabel("After")
        self.preview_result_image_label.setObjectName("RecolorVariantAfterPreview")
        for label in (self.preview_source_image_label, self.preview_result_image_label):
            image_row.addWidget(label, stretch=1)
        section.body_layout.addLayout(image_row, stretch=1)

        self.material_preview_widget = QWidget()
        material_layout = QHBoxLayout(self.material_preview_widget)
        material_layout.setContentsMargins(0, 0, 0, 0)
        material_layout.setSpacing(6)
        self.material_current_swatch = QLabel("Current")
        self.material_target_swatch = QLabel("Target")
        for label in (self.material_current_swatch, self.material_target_swatch):
            label.setAlignment(Qt.AlignCenter)
            label.setMinimumHeight(34)
            material_layout.addWidget(label, stretch=1)
        self.material_preview_widget.setVisible(False)
        section.body_layout.addWidget(self.material_preview_widget)

        self.refresh_selected_preview_button.clicked.connect(self.refresh_selected_preview)
        self.open_selected_in_editor_button.clicked.connect(self.open_selected_target_in_editor)
        parent_layout.addWidget(section, stretch=5)

    def _build_source_section(self, parent_layout: QVBoxLayout) -> None:
        section = FlatSectionPanel("Source Mod", body_margins=(8, 8, 8, 8), body_spacing=6)
        section.setObjectName("RecolorVariantSourceSection")
        section.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        section.header_widget.setVisible(False)
        layout = QVBoxLayout()
        layout.setSpacing(6)
        self.source_path_edit = QLineEdit()
        self.source_path_edit.setPlaceholderText("Folder or .zip package")
        self.source_browse_button = QPushButton("Browse")
        self.analyze_button = QPushButton("Analyze Mod")
        layout.addWidget(QLabel("Source Mod"))
        source_row = QHBoxLayout()
        source_row.setContentsMargins(0, 0, 0, 0)
        source_row.setSpacing(6)
        source_row.addWidget(self.source_path_edit, stretch=1)
        source_row.addWidget(self.source_browse_button)
        layout.addLayout(source_row)
        layout.addWidget(self.analyze_button)
        section.body_layout.addLayout(layout)
        parent_layout.addWidget(section)
        self.source_browse_button.clicked.connect(self._browse_source)
        self.analyze_button.clicked.connect(self.analyze_source)

    def _build_color_row(self, line_edit: QLineEdit, tooltip: str) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        button = QPushButton()
        button.setObjectName("RecolorVariantColorPickerButton")
        button.setToolTip(tooltip)
        button.setFixedWidth(34)
        layout.addWidget(button)
        layout.addWidget(line_edit, stretch=1)
        line_edit.textChanged.connect(lambda _text, edit=line_edit, picker=button: self._sync_color_picker_button(edit, picker))
        button.clicked.connect(lambda _checked=False, edit=line_edit: self._pick_color_into(edit))
        self._sync_color_picker_button(line_edit, button)
        return row

    def _build_slider_row(self, slider: QSlider, value_label: QLabel, *, suffix: str = "") -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        value_label.setMinimumWidth(42)
        slider.valueChanged.connect(lambda value, label=value_label, unit=suffix: label.setText(f"{value}{unit}"))
        layout.addWidget(slider, stretch=1)
        layout.addWidget(value_label)
        return row

    def _build_template_section(self, parent_layout: QVBoxLayout) -> None:
        section = FlatSectionPanel("Recolor Template", body_margins=(8, 8, 8, 8), body_spacing=6)
        section.setObjectName("RecolorVariantTemplateSection")
        section.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        layout = QFormLayout()
        layout.setHorizontalSpacing(6)
        layout.setVerticalSpacing(6)
        layout.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.template_combo = QComboBox()
        self.template_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.template_combo.setMinimumContentsLength(8)
        self.template_name_edit = QLineEdit()
        self.target_kind_combo = QComboBox()
        self.target_kind_combo.addItem("Texture slots", "texture_slot")
        self.target_kind_combo.addItem("Material colors", "material_color")
        self.slot_kind_combo = QComboBox()
        self.slot_kind_combo.addItem("Base / overlay", "base")
        self.slot_kind_combo.addItem("Emissive", "emissive")
        self.filename_glob_edit = QLineEdit("*.dds")
        self.parameter_glob_edit = QLineEdit("*")
        self.operation_combo = QComboBox()
        self.operation_combo.addItem("Tint whole texture", "tint")
        self.operation_combo.addItem("Replace selected color", "replace_color")
        self.operation_combo.addItem("Set material color", "set_color")
        self.source_color_edit = QLineEdit("#808080")
        self.target_color_edit = QLineEdit("#C85A30")
        self.source_color_row = self._build_color_row(self.source_color_edit, "Pick source color")
        self.target_color_row = self._build_color_row(self.target_color_edit, "Pick target color")
        self.tolerance_slider = QSlider(Qt.Horizontal)
        self.tolerance_slider.setRange(0, 255)
        self.tolerance_slider.setValue(48)
        self.tolerance_value_label = QLabel("48")
        self.tolerance_row = self._build_slider_row(self.tolerance_slider, self.tolerance_value_label)
        self.strength_slider = QSlider(Qt.Horizontal)
        self.strength_slider.setRange(1, 100)
        self.strength_slider.setValue(100)
        self.strength_value_label = QLabel("100%")
        self.strength_row = self._build_slider_row(self.strength_slider, self.strength_value_label, suffix="%")
        self.preserve_luma_checkbox = QCheckBox("Preserve shading / luminance")
        self.preserve_luma_checkbox.setChecked(True)
        self.import_template_button = QPushButton("Import Template...")
        self.export_template_button = QPushButton("Export Template...")
        self.save_template_button = QPushButton("Save Template")
        self.preview_template_button = QPushButton("Review Targets")

        basic_rows = (
            ("Template", self.template_combo),
            ("Name", self.template_name_edit),
            ("Target color", self.target_color_row),
        )
        for label, widget in basic_rows:
            layout.addRow(label, widget)
        advanced_section = CollapsibleSection("Advanced Template Filters", expanded=False)
        advanced_layout = QFormLayout()
        advanced_layout.setHorizontalSpacing(6)
        advanced_layout.setVerticalSpacing(6)
        advanced_layout.setRowWrapPolicy(QFormLayout.WrapAllRows)
        advanced_rows = (
            ("Target kind", self.target_kind_combo),
            ("Slot kind", self.slot_kind_combo),
            ("Texture glob", self.filename_glob_edit),
            ("Material parameter", self.parameter_glob_edit),
            ("Operation", self.operation_combo),
            ("Source color", self.source_color_row),
            ("Tolerance", self.tolerance_row),
            ("Strength", self.strength_row),
        )
        for label, widget in advanced_rows:
            advanced_layout.addRow(label, widget)
        advanced_layout.addRow(self.preserve_luma_checkbox)
        advanced_section.body_layout.addLayout(advanced_layout)
        layout.addRow(advanced_section)
        actions = QGridLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        actions.addWidget(self.import_template_button, 0, 0)
        actions.addWidget(self.export_template_button, 0, 1)
        actions.addWidget(self.save_template_button, 1, 0)
        actions.addWidget(self.preview_template_button, 1, 1)
        layout.addRow(actions)
        section.body_layout.addLayout(layout)
        parent_layout.addWidget(section)

        self.template_combo.currentIndexChanged.connect(self._sync_template_editor)
        self.target_kind_combo.currentIndexChanged.connect(self._sync_template_kind_controls)
        self.import_template_button.clicked.connect(self.import_templates)
        self.export_template_button.clicked.connect(self.export_templates)
        self.save_template_button.clicked.connect(self.save_current_template)
        self.preview_template_button.clicked.connect(self.preview_current_template)

    def _build_output_section(self, parent_layout: QVBoxLayout) -> None:
        section = FlatSectionPanel("Output", body_margins=(8, 8, 8, 8), body_spacing=6)
        section.setObjectName("RecolorVariantOutputSection")
        section.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        layout = QGridLayout()
        layout.setHorizontalSpacing(6)
        layout.setVerticalSpacing(6)
        layout.setColumnStretch(1, 1)
        self.output_root_edit = QLineEdit(str((self.base_dir / "recolor_variant_export").resolve()))
        self.output_browse_button = QPushButton("Browse")
        self.overwrite_checkbox = QCheckBox("Replace the mod if it is already there")
        self.overwrite_checkbox.setObjectName("RecolorVariantNoInPlaceOverwrite")
        self.overwrite_checkbox.setToolTip("Clears the folder of an earlier build first. The mod you started from is never changed.")
        self.build_button = QPushButton("Build Recolored Mod")
        self.stop_button = QPushButton("Stop")
        self.stop_button.setEnabled(False)
        self.open_output_button = QPushButton("Open Output Folder")
        self.profile_checkboxes: Dict[str, QCheckBox] = {}
        profiles_group = CollapsibleSection("Manager outputs", expanded=False)
        profiles_layout = profiles_group.body_layout
        for profile_id, label, checked in (
            ("dmm", "Definitive Mod Manager", True),
        ):
            checkbox = QCheckBox(label)
            checkbox.setChecked(checked)
            self.profile_checkboxes[profile_id] = checkbox
            profiles_layout.addWidget(checkbox)
        # With a single manager there is nothing to choose.
        profiles_group.setVisible(len(self.profile_checkboxes) > 1)
        layout.addWidget(QLabel("Output folder"), 0, 0)
        output_row = QHBoxLayout()
        output_row.setContentsMargins(0, 0, 0, 0)
        output_row.setSpacing(6)
        output_row.addWidget(self.output_root_edit, stretch=1)
        output_row.addWidget(self.output_browse_button)
        layout.addLayout(output_row, 0, 1)
        layout.addWidget(profiles_group, 1, 0, 1, 2)
        layout.addWidget(self.overwrite_checkbox, 2, 0, 1, 2)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        actions.addWidget(self.build_button)
        actions.addWidget(self.stop_button)
        layout.addLayout(actions, 3, 1)
        layout.addWidget(self.open_output_button, 4, 1)
        section.body_layout.addLayout(layout)
        parent_layout.addWidget(section)

        self.output_browse_button.clicked.connect(self._browse_output_root)
        self.build_button.clicked.connect(self.start_build)
        self.stop_button.clicked.connect(self.stop_build)
        self.open_output_button.clicked.connect(self.open_output_folder)

    def _load_settings(self) -> None:
        self.source_path_edit.setText(str(self.settings.value("recolor_variants/source_path", "")))
        self.output_root_edit.setText(str(self.settings.value("recolor_variants/output_root", self.output_root_edit.text())))
        for profile_id, checkbox in self.profile_checkboxes.items():
            value = self.settings.value(f"recolor_variants/profile_{profile_id}", checkbox.isChecked())
            checkbox.setChecked(_settings_bool(value, checkbox.isChecked()))
        if not any(checkbox.isChecked() for checkbox in self.profile_checkboxes.values()):
            # Settings that chose only CDUMM or Field-JSON outputs fall back to DMM.
            self.profile_checkboxes["dmm"].setChecked(True)
        self.overwrite_checkbox.setChecked(_settings_bool(self.settings.value("recolor_variants/overwrite_output", False), False))

    def _save_settings(self) -> None:
        self.settings.setValue("recolor_variants/source_path", self.source_path_edit.text())
        self.settings.setValue("recolor_variants/output_root", self.output_root_edit.text())
        self.settings.setValue("recolor_variants/overwrite_output", self.overwrite_checkbox.isChecked())
        for profile_id, checkbox in self.profile_checkboxes.items():
            self.settings.setValue(f"recolor_variants/profile_{profile_id}", checkbox.isChecked())

    def _browse_source(self) -> None:
        start = self.source_path_edit.text().strip() or str(self.base_dir)
        menu = QMenu(self)
        folder_action = menu.addAction("Mod Folder...")
        zip_action = menu.addAction("Mod .zip File...")
        chosen = menu.exec(QCursor.pos())
        source = ""
        if chosen is folder_action:
            source = QFileDialog.getExistingDirectory(self, "Choose the mod's folder", start)
        elif chosen is zip_action:
            source, _filter = QFileDialog.getOpenFileName(self, "Choose the mod's .zip file", start, "Mod packages (*.zip)")
        if source:
            self.source_path_edit.setText(source)
            self.analyze_source()

    def _browse_output_root(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "Select recolor variant output root", self.output_root_edit.text().strip() or str(self.base_dir))
        if selected:
            self.output_root_edit.setText(selected)

    def _reload_template_combo(self) -> None:
        current_id = self.current_template().template_id if self.template_combo.count() else ""
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        for template in self.templates:
            self.template_combo.addItem(template.name or "Recolor Template", template.template_id)
        index = self.template_combo.findData(current_id)
        if index >= 0:
            self.template_combo.setCurrentIndex(index)
        self.template_combo.blockSignals(False)

    def current_template(self) -> RecolorVariantTemplate:
        template_id = str(self.template_combo.currentData() or "")
        for template in self.templates:
            if template.template_id == template_id:
                return template
        if self.templates:
            return self.templates[0]
        return RecolorVariantTemplate(name="Recolor Template")

    def _sync_template_editor(self) -> None:
        template = self.current_template()
        rule = template.rules[0] if template.rules else RecolorVariantRule()
        self.template_name_edit.setText(template.name or "Recolor Template")
        self._set_combo_value(self.target_kind_combo, rule.target_kind)
        self._set_combo_value(self.slot_kind_combo, rule.slot_kind or "base")
        self.filename_glob_edit.setText(rule.filename_glob or "*.dds")
        self.parameter_glob_edit.setText(rule.parameter_name or "*")
        self._set_combo_value(self.operation_combo, rule.operation)
        self.source_color_edit.setText(rule.source_color)
        self.target_color_edit.setText(rule.target_color)
        self.tolerance_slider.setValue(rule.tolerance)
        self.strength_slider.setValue(rule.strength)
        self.preserve_luma_checkbox.setChecked(rule.preserve_luminance)
        self._sync_template_kind_controls()

    def _sync_template_kind_controls(self) -> None:
        texture_mode = str(self.target_kind_combo.currentData() or "texture_slot") == "texture_slot"
        self.slot_kind_combo.setEnabled(texture_mode)
        self.filename_glob_edit.setEnabled(texture_mode)
        self.parameter_glob_edit.setEnabled(not texture_mode)
        self.tolerance_row.setEnabled(texture_mode)
        self.preserve_luma_checkbox.setEnabled(texture_mode)

    def _set_combo_value(self, combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _template_from_controls(self) -> RecolorVariantTemplate:
        base = self.current_template()
        target_kind = str(self.target_kind_combo.currentData() or "texture_slot")
        operation = str(self.operation_combo.currentData() or "tint")
        if target_kind == "material_color":
            operation = "set_color"
        rule = RecolorVariantRule(
            rule_id=(base.rules[0].rule_id if base.rules else "rule"),
            label="Template rule",
            target_kind=target_kind,
            slot_kind=str(self.slot_kind_combo.currentData() or "base"),
            filename_glob=self.filename_glob_edit.text().strip() or "*.dds",
            parameter_name=self.parameter_glob_edit.text().strip() or "*",
            operation=operation,
            source_color=self.source_color_edit.text().strip() or "#808080",
            target_color=self.target_color_edit.text().strip() or "#C85A30",
            tolerance=self.tolerance_slider.value(),
            strength=self.strength_slider.value(),
            preserve_luminance=self.preserve_luma_checkbox.isChecked(),
        )
        return dataclasses.replace(
            base,
            name=self.template_name_edit.text().strip() or "Recolor Template",
            rules=(rule,),
        )

    def _replace_or_append_template(self, template: RecolorVariantTemplate) -> None:
        replaced = False
        updated: list[RecolorVariantTemplate] = []
        for item in self.templates:
            if item.template_id == template.template_id:
                updated.append(template)
                replaced = True
            else:
                updated.append(item)
        if not replaced:
            updated.append(template)
        self.templates = updated

    def save_current_template(self) -> None:
        template = self._template_from_controls()
        self._replace_or_append_template(template)
        path = save_recolor_variant_templates(self.base_dir, self.templates)
        self._reload_template_combo()
        self._set_combo_value(self.template_combo, template.template_id)
        self._append_log(f"Saved global recolor template: {path}")
        self.status_message_requested.emit("Recolor template saved.", False)

    def import_templates(self) -> None:
        file_path, _filter = QFileDialog.getOpenFileName(
            self,
            "Import recolor templates",
            str(self.base_dir),
            "Recolor templates (*.json);;All files (*.*)",
        )
        if not file_path:
            return
        try:
            self.templates = list(import_recolor_variant_templates(self.base_dir, Path(file_path), merge=True))
            self._reload_template_combo()
            self._sync_template_editor()
            self._append_log(f"Imported global recolor templates: {file_path}")
            self.status_message_requested.emit("Recolor templates imported.", False)
        except Exception as exc:
            QMessageBox.warning(self, "Import failed", str(exc))
            self.status_message_requested.emit(f"Recolor template import failed: {exc}", True)

    def export_templates(self) -> None:
        file_path, _filter = QFileDialog.getSaveFileName(
            self,
            "Export recolor templates",
            str(self.base_dir / "recolor_variant_templates.json"),
            "Recolor templates (*.json);;All files (*.*)",
        )
        if not file_path:
            return
        try:
            template = self._template_from_controls()
            self._replace_or_append_template(template)
            save_recolor_variant_templates(self.base_dir, self.templates)
            path = export_recolor_variant_templates(self.base_dir, Path(file_path))
            self._append_log(f"Exported global recolor templates: {path}")
            self.status_message_requested.emit("Recolor templates exported.", False)
        except Exception as exc:
            QMessageBox.warning(self, "Export failed", str(exc))
            self.status_message_requested.emit(f"Recolor template export failed: {exc}", True)

    def _start_recolor_operation(
        self,
        kind: str,
        task: Callable[[threading.Event], object],
        complete_handler: Callable[[object], None],
        error_handler: Callable[[str], None],
    ) -> bool:
        if self.worker_thread is not None:
            self.status_message_requested.emit("A recolor operation is already running.", True)
            return False
        self._operation_request_id += 1
        request_id = self._operation_request_id
        thread = QThread(self)
        worker = RecolorVariantOperationWorker(request_id, task)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(self._handle_operation_completed, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self._handle_operation_failed, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._request_recolor_thread_quit, Qt.ConnectionType.QueuedConnection)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(thread, worker)
        thread.finished.connect(self._handle_worker_finished, Qt.ConnectionType.QueuedConnection)
        self.worker_thread = thread
        self.build_worker = worker
        self._worker_kind = str(kind)
        self._operation_complete_handler = complete_handler
        self._operation_error_handler = error_handler
        self._sync_action_state()
        thread.start()
        return True

    @Slot(int, object)
    def _handle_operation_completed(self, request_id: int, result: object) -> None:
        if int(request_id) != int(self._operation_request_id):
            return
        handler = self._operation_complete_handler
        if handler is not None:
            handler(result)

    @Slot(int, str)
    def _handle_operation_failed(self, request_id: int, message: str) -> None:
        if int(request_id) != int(self._operation_request_id):
            return
        handler = self._operation_error_handler
        if handler is not None:
            handler(str(message))

    def _handle_source_path_changed(self, _text: str) -> None:
        if self._worker_kind in {"analysis", "preview"}:
            self._operation_request_id += 1
            worker = self.build_worker
            if worker is not None and hasattr(worker, "stop"):
                worker.stop()
        self.analysis = None
        self.current_preview_image = None
        self._open_in_editor_after_preview_target_id = ""
        self._populate_targets_tree()
        if self.workspace is not None:
            self.workspace.job.cancel("recolor_preview")
            editor = created_tool_widget(self.workspace.editor_container)
            if editor is not None and editor.workspace_preview is not None:
                editor.set_workspace_mode(self.workspace.job.mode)
            self._sync_shared_recolor_target()
        self.summary_label.setText("Choose a mod folder or .zip, then analyze it to see what can be recolored.")
        self._refresh_preview_summary()
        self._sync_action_state()

    @Slot()
    def _request_recolor_thread_quit(self) -> None:
        thread = self.worker_thread
        if thread is not None:
            try:
                thread.quit()
            except RuntimeError:
                pass

    def analyze_source(self) -> None:
        source_text = self.source_path_edit.text().strip()
        if not source_text:
            self.status_message_requested.emit("Choose a mod folder or .zip first.", True)
            return
        source = Path(source_text).expanduser()
        self._save_settings()
        self._append_log(f"Analyzing recolor targets: {source}")
        source_key = str(source.absolute()).casefold()

        def task(stop_event: threading.Event) -> object:
            if not source.exists():
                raise FileNotFoundError(f"There is no mod at {source}")
            if stop_event.is_set():
                raise RunCancelled("Recolor analysis cancelled.")
            result = analyze_recolor_variant_package(source, stop_event=stop_event)
            if stop_event.is_set():
                raise RunCancelled("Recolor analysis cancelled.")
            return result

        def failed(message: str) -> None:
            self.analysis = None
            self.status_message_requested.emit(f"Recolor analysis failed: {message}", True)

        def completed(value: object) -> None:
            if not isinstance(value, RecolorVariantAnalysis):
                failed("Analysis returned an unexpected result.")
                return
            if str(Path(self.source_path_edit.text().strip()).expanduser().absolute()).casefold() != source_key:
                return
            self.analysis = value
            self._populate_targets_tree()
            editable_count = len(value.editable_targets)
            self.summary_label.setText(
                f"{value.package_info.title}: {editable_count:,} texture(s) and color(s) can be recolored. "
                f"{len(value.targets) - editable_count:,} other(s) stay as they are."
            )
            self.outputs_tree.clear()
            self._refresh_preview_summary()
            for warning in value.warnings:
                self._append_log(f"Warning: {warning}")
            self.status_message_requested.emit("Recolor analysis complete.", False)
            self._sync_action_state()

        if self._start_recolor_operation("analysis", task, completed, failed):
            self.status_message_requested.emit("Analyzing recolor targets...", False)

    def _populate_targets_tree(self) -> None:
        if self.workspace is not None:
            self.workspace.set_recolor_analysis(self.analysis)
            return
        self.targets_tree.clear()
        if self.analysis is None:
            self.empty_state.setVisible(True)
            self._handle_target_selection_changed()
            return
        first_editable_item: Optional[QTreeWidgetItem] = None
        for target in self.analysis.targets:
            state = "Editable" if target.editable else f"Stays as it is: {target.locked_reason}"
            dds_text = ""
            if target.width and target.height:
                dds_text = f"{target.width}x{target.height} {target.dds_format} mips {target.mip_count}"
            item = QTreeWidgetItem(
                [
                    target.game_path,
                    target.target_kind,
                    target.slot_kind or target.parameter_name,
                    f"{target.texture_type}/{target.semantic_subtype}" if target.target_kind == "texture_slot" else target.current_value,
                    state,
                    dds_text,
                ]
            )
            item.setData(0, Qt.UserRole, target.target_id)
            if not target.editable:
                item.setBackground(4, QBrush(QColor(184, 134, 11, 72)))
            elif first_editable_item is None:
                first_editable_item = item
            self.targets_tree.addTopLevelItem(item)
        self.empty_state.setVisible(self.targets_tree.topLevelItemCount() == 0)
        if first_editable_item is not None:
            self.targets_tree.setCurrentItem(first_editable_item)
        else:
            self._handle_target_selection_changed()

    def _refresh_preview_summary(self) -> None:
        if self.analysis is None:
            self.preview_summary_label.setText("Shows how many textures and colors the template changes, before you build.")
            if self.workspace is not None:
                self.preview_summary_label.setVisible(False)
            return
        self.preview_summary_label.setVisible(True)
        preview = preview_recolor_variant_template(self.analysis, self._template_from_controls())
        if preview.matched_target_ids:
            self.preview_summary_label.setText(
                f"This template changes {len(preview.matched_texture_paths):,} texture(s)"
                + (f" and the colors in {len(preview.matched_material_paths):,} material file(s)."
                   if preview.matched_material_paths else ".")
            )
        else:
            self.preview_summary_label.setText("This template changes nothing in this mod. Choose another template or change its filters.")

    def preview_current_template(self) -> None:
        if self.analysis is None:
            self.status_message_requested.emit("Analyze a mod first.", True)
            return
        template = self._template_from_controls()
        preview = preview_recolor_variant_template(self.analysis, template)
        self._refresh_preview_summary()
        self._append_log(
            f"Template preview: {len(preview.matched_texture_paths)} texture(s), "
            f"{len(preview.matched_material_paths)} material value(s)."
        )
        for warning in preview.warnings:
            self._append_log(f"Warning: {warning}")
        for skipped in preview.skipped_targets[:12]:
            self._append_log(f"Stays as it is: {skipped}")
        self.status_message_requested.emit("Recolor template preview updated.", False)

    def _selected_target(self):
        if self.workspace is not None:
            asset = self.workspace.job.assets.get(self.workspace.job.active_asset_key)
            if asset is not None and self.analysis is not None and asset.package_path == Path(self.analysis.package_path):
                return asset.package_target
            return None
        if self.analysis is None:
            return None
        item = self.targets_tree.currentItem()
        target_id = str(item.data(0, Qt.UserRole) or "") if item is not None else ""
        if not target_id:
            return None
        return next((target for target in self.analysis.targets if target.target_id == target_id), None)

    def _matching_rule_for_target(self, target) -> Optional[RecolorVariantRule]:
        return matching_recolor_variant_rule(target, self._template_from_controls().rules)

    def _handle_target_selection_changed(self) -> None:
        if self.workspace is not None:
            self._sync_shared_recolor_target()
            return
        if self._worker_kind == "preview":
            self._operation_request_id += 1
            worker = self.build_worker
            if worker is not None and hasattr(worker, "stop"):
                worker.stop()
        self._open_in_editor_after_preview_target_id = ""
        self.current_preview_image = None
        self._clear_preview_images()
        target = self._selected_target()
        if target is None:
            self.selected_target_label.setText("Select an editable DDS target, then refresh the preview.")
            self.material_preview_widget.setVisible(False)
            self._sync_action_state()
            return
        state = "editable" if target.editable else f"stays as it is: {target.locked_reason or 'cannot be recolored'}"
        self.selected_target_label.setText(f"{target.game_path} ({target.target_kind}, {state})")
        if target.target_kind == "material_color":
            rule = self._matching_rule_for_target(target)
            target_color = rule.target_color if rule is not None else "#C85A30"
            self._set_color_swatch(self.material_current_swatch, target.current_value, "Current")
            self._set_color_swatch(self.material_target_swatch, target_color, "Target")
            self.material_preview_widget.setVisible(True)
            self.preview_source_image_label.setText("Material color")
            self.preview_result_image_label.setText("Open DDS preview unavailable")
        else:
            self.material_preview_widget.setVisible(False)
        self._sync_action_state()

    def _clear_preview_images(self) -> None:
        if self.workspace is not None:
            return
        for label, text in (
            (self.preview_source_image_label, "Before"),
            (self.preview_result_image_label, "After"),
        ):
            if isinstance(label, _RecolorPreviewLabel):
                label.set_placeholder(text)
            else:
                label.clear()
                label.setText(text)

    def _set_color_swatch(self, label: QLabel, color_text: str, caption: str) -> None:
        color = self._qcolor_from_text(color_text)
        if color.isValid():
            label.setText(f"{caption}: {color.name().upper()}")
            label.setStyleSheet(f"QLabel {{ background-color: {color.name()}; color: {self._swatch_text_color(color)}; border: 1px solid palette(mid); }}")
        else:
            label.setText(f"{caption}: {color_text or 'unknown'}")
            label.setStyleSheet("QLabel { border: 1px solid palette(mid); }")

    def _sync_color_picker_button(self, line_edit: QLineEdit, button: QPushButton) -> None:
        color = self._qcolor_from_text(line_edit.text())
        if color.isValid():
            button.setText("")
            button.setStyleSheet(f"QPushButton {{ background-color: {color.name()}; border: 1px solid palette(mid); }}")
        else:
            button.setText("...")
            button.setStyleSheet("")

    def _pick_color_into(self, line_edit: QLineEdit) -> None:
        current = self._qcolor_from_text(line_edit.text())
        if not current.isValid():
            current = QColor("#C85A30")
        selected = QColorDialog.getColor(current, self, "Choose recolor color")
        if selected.isValid():
            line_edit.setText(selected.name().upper())

    def _qcolor_from_text(self, color_text: str) -> QColor:
        text = str(color_text or "").strip()
        if len(text) == 9 and text.startswith("#"):
            text = text[:7]
        return QColor(text)

    def _swatch_text_color(self, color: QColor) -> str:
        luma = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
        return "#000000" if luma > 150 else "#ffffff"

    def _set_preview_pixmap(self, label: QLabel, path: Path, fallback: str) -> None:
        if isinstance(label, _RecolorPreviewLabel):
            label.set_preview_path(path, fallback)
            return
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            label.clear()
            label.setText(fallback)
            return
        label.setPixmap(pixmap.scaled(label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _set_preview_image(self, label: QLabel, image: QImage, fallback: str) -> None:
        pixmap = QPixmap.fromImage(image)
        if pixmap.isNull():
            if isinstance(label, _RecolorPreviewLabel):
                label.set_placeholder(fallback)
            else:
                label.setText(fallback)
            return
        if isinstance(label, _RecolorPreviewLabel):
            label.set_preview_image(image, fallback)
            return
        label.setPixmap(pixmap.scaled(label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def _texture_editor_settings_for_rule(self, rule: RecolorVariantRule) -> TextureEditorToolSettings:
        return texture_editor_settings_for_recolor_variant_rule(rule)

    def refresh_selected_preview(self) -> None:
        target = self._selected_target()
        if target is None:
            self.status_message_requested.emit("Select a recolor target first.", True)
            return
        if target.target_kind != "texture_slot":
            self.status_message_requested.emit("Material color targets use swatches instead of DDS preview.", False)
            return
        analysis = self.analysis
        if analysis is None:
            return
        template = self._template_from_controls()
        target_id = target.target_id
        job_operation, edited_snapshot = self._capture_shared_recolor_preview()

        def task(stop_event: threading.Event) -> object:
            source_pixels = None
            if edited_snapshot is not None:
                from cdmw.domain.textures.editor_composite import flatten_texture_editor_layers
                source_pixels = flatten_texture_editor_layers(*edited_snapshot)
            preview = preview_recolor_variant_target_image(
                analysis,
                template,
                target_id,
                stop_event=stop_event,
                source_pixels=source_pixels,
            )
            source_image = QImage(str(preview.source_png))
            result_image = QImage(str(preview.preview_png))
            if source_image.isNull() or result_image.isNull():
                raise ValueError("Recolor preview images could not be decoded.")
            return preview, source_image, result_image

        def failed(message: str) -> None:
            self.current_preview_image = None
            self._clear_preview_images()
            self._open_in_editor_after_preview_target_id = ""
            self.status_message_requested.emit(f"Recolor preview failed: {message}", True)

        def completed(value: object) -> None:
            if not isinstance(value, tuple) or len(value) != 3:
                failed("Preview returned an unexpected result.")
                return
            preview, source_image, result_image = value
            selected = self._selected_target()
            if (
                not isinstance(preview, RecolorVariantPreviewImage)
                or not isinstance(source_image, QImage)
                or not isinstance(result_image, QImage)
                or selected is None
                or selected.target_id != target_id
                or self._template_from_controls() != template
            ):
                return
            if self.workspace is not None:
                self.workspace._synchronize_texture_job()
                if job_operation is None:
                    return
                if not self.workspace.job.accept(job_operation):
                    # The texture finished opening, or was edited, meanwhile: preview what it is now.
                    self._preview_again_target_id = target_id
                    return
                self.workspace.show_texture_result_preview(source_image, result_image)
            else:
                self._set_preview_image(self.preview_source_image_label, source_image, "Before unavailable")
                self._set_preview_image(self.preview_result_image_label, result_image, "After unavailable")
            self.current_preview_image = preview
            for warning in preview.warnings:
                self._append_log(f"Warning: {warning}")
            self.status_message_requested.emit("Selected recolor preview updated.", False)
            self._sync_action_state()
            if self._open_in_editor_after_preview_target_id == target_id:
                self._open_in_editor_after_preview_target_id = ""
                self._emit_selected_target_to_editor(selected)

        if self._start_recolor_operation("preview", task, completed, failed):
            self.status_message_requested.emit("Preparing selected recolor preview...", False)
        else:
            self._open_in_editor_after_preview_target_id = ""

    def open_selected_target_in_editor(self) -> None:
        target = self._selected_target()
        if target is None:
            self.status_message_requested.emit("Select a recolor target first.", True)
            return
        if target.target_kind != "texture_slot":
            self.status_message_requested.emit("Only DDS texture targets can open in Textures.", True)
            return
        if self.current_preview_image is None or self.current_preview_image.target_id != target.target_id:
            self._open_in_editor_after_preview_target_id = target.target_id
            self.refresh_selected_preview()
            return
        self._emit_selected_target_to_editor(target)

    def _emit_selected_target_to_editor(self, target: object) -> None:
        if self.current_preview_image is None or self.analysis is None:
            return
        rule = self._matching_rule_for_target(target)
        if rule is None:
            self.status_message_requested.emit("Current recolor template does not match the selected texture target.", True)
            return
        binding = TextureEditorSourceBinding(
            launch_origin="recolor_variants",
            display_name=target.label or Path(target.game_path).name,
            source_path=str(self.current_preview_image.source_dds_path),
            source_identity_path=f"{self.analysis.package_path}:{target.game_path}" if self.analysis is not None else str(self.current_preview_image.source_dds_path),
            relative_path=target.game_path,
            archive_relative_path=target.game_path,
            original_dds_path=str(self.current_preview_image.source_dds_path),
            original_dds_format=target.dds_format,
            texture_type=target.texture_type,
            semantic_subtype=target.semantic_subtype,
        )
        self.open_recolor_target_in_editor_requested.emit(
            str(self.current_preview_image.source_dds_path),
            binding,
            self._texture_editor_settings_for_rule(rule),
        )
        self.status_message_requested.emit("Opened selected recolor target in Textures.", False)

    def _selected_profiles(self) -> tuple[RecolorVariantOutputProfile, ...]:
        profiles: list[RecolorVariantOutputProfile] = []
        labels = {
            "dmm": "Definitive Mod Manager",
        }
        suffixes = {
            "dmm": "DMM",
        }
        for profile_id, checkbox in self.profile_checkboxes.items():
            if not checkbox.isChecked():
                continue
            export_options = recolor_export_options_for_manager(profile_id)
            profiles.append(
                RecolorVariantOutputProfile(
                    profile_id=profile_id,
                    label=labels.get(profile_id, profile_id),
                    enabled=True,
                    package_title_suffix=suffixes.get(profile_id, profile_id),
                    export_options=export_options,
                )
            )
        return tuple(profiles)

    def start_build(self) -> None:
        if self.worker_thread is not None:
            self.status_message_requested.emit("A recolor operation is already running.", True)
            return
        if self.analysis is None:
            self.status_message_requested.emit("Analyze a mod first.", True)
            return
        source_text = self.source_path_edit.text().strip()
        if not source_text or (
            str(Path(source_text).expanduser().absolute()).casefold()
            != str(Path(self.analysis.package_path).expanduser().absolute()).casefold()
        ):
            self._handle_source_path_changed(source_text)
            self.status_message_requested.emit("Analyze a mod first.", True)
            return
        profiles = self._selected_profiles()
        if not profiles:
            self.status_message_requested.emit("Choose at least one mod manager.", True)
            return
        output_root_text = self.output_root_edit.text().strip()
        if not output_root_text:
            self.status_message_requested.emit("Choose an output folder first.", True)
            return
        self._save_settings()
        template = self._template_from_controls()
        self.build_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self._refresh_preview_summary()
        self._append_log("Building the recolored mod. The mod you started from is not changed.")
        analysis = self.analysis
        edited_inputs = ()
        if self.workspace is not None:
            try:
                edited_inputs = self.workspace.capture_texture_job_inputs(package_only=True)
                selected_ids = {asset.package_target.target_id for key, asset in self.workspace.job.assets.items()
                                if key in self.workspace.job.selected and asset.package_target is not None
                                and asset.package_path == Path(analysis.package_path)}
                if not selected_ids:
                    raise ValueError("Tick at least one texture or color of this mod in the asset list.")
                analysis = dataclasses.replace(analysis, targets=tuple(target for target in analysis.targets if target.target_id in selected_ids))
                self.workspace.begin_texture_operation("recolor")
            except ValueError as exc:
                self.status_message_requested.emit(str(exc), True)
                self._sync_action_state()
                return
        self.worker_thread = QThread(self)
        self.build_worker = RecolorVariantBuildWorker(
            analysis,
            template,
            Path(output_root_text),
            profiles,
            overwrite_existing=self.overwrite_checkbox.isChecked(),
            edited_inputs=edited_inputs,
        )
        self._operation_request_id += 1
        self._worker_kind = "build"
        self._sync_workspace_visibility()
        self._operation_complete_handler = None
        self._operation_error_handler = None
        self.build_worker.moveToThread(self.worker_thread)
        self.worker_thread.started.connect(self.build_worker.run)
        self.build_worker.completed.connect(self._handle_build_complete, Qt.ConnectionType.QueuedConnection)
        self.build_worker.failed.connect(self._handle_build_failed, Qt.ConnectionType.QueuedConnection)
        self.build_worker.log_message.connect(self._append_log, Qt.ConnectionType.QueuedConnection)
        self.build_worker.progress_changed.connect(self._handle_progress, Qt.ConnectionType.QueuedConnection)
        self.build_worker.finished.connect(self._request_recolor_thread_quit, Qt.ConnectionType.QueuedConnection)
        from cdmw.workers.thread_lifetime import release_worker_after_thread
        release_worker_after_thread(self.worker_thread, self.build_worker)
        self.worker_thread.finished.connect(self._handle_worker_finished)
        self.worker_thread.start()

    def stop_build(self) -> None:
        if self.build_worker is not None and hasattr(self.build_worker, "stop"):
            self.build_worker.stop()
            label = "build" if self._worker_kind == "build" else self._worker_kind or "operation"
            self._append_log(f"Stopping recolor {label}...")

    @Slot(object)
    def _handle_build_complete(self, result: RecolorVariantBuildResult) -> None:
        if self.workspace is not None and not self.workspace.finish_texture_operation(result):
            return
        if result.succeeded:
            self.last_output_roots = result.output_roots
        self._populate_outputs_tree(result)
        for warning in result.warnings:
            self._append_log(f"Warning: {warning}")
        for error in result.errors:
            self._append_log(f"Error: {error}")
        if result.succeeded:
            self._append_log(
                f"Built {len(result.output_roots)} recolor output(s), "
                f"changed {len(result.changed_texture_paths)} texture(s) and "
                f"{len(result.changed_material_paths)} material value(s)."
            )
            self.status_message_requested.emit("Recolored mod built.", False)
        else:
            self.status_message_requested.emit(
                result.errors[0] if result.errors else "No recolored mod was written. The build log says why.", True
            )

    @Slot(str)
    def _handle_build_failed(self, message: str) -> None:
        self.outputs_tree.addTopLevelItem(QTreeWidgetItem(["Build", "Failed", message]))
        self._append_log(f"Build failed: {message}")
        self.status_message_requested.emit(f"The recolored mod could not be built: {message}", True)

    def _populate_outputs_tree(self, result: RecolorVariantBuildResult) -> None:
        self.outputs_tree.clear()
        changed_text = f"{len(result.changed_texture_paths)} texture(s), {len(result.changed_material_paths)} material value(s)"
        for output_root in result.output_roots:
            self.outputs_tree.addTopLevelItem(QTreeWidgetItem([str(output_root), "Built", changed_text]))
        for error in result.errors:
            self.outputs_tree.addTopLevelItem(QTreeWidgetItem(["Build", "Error", error]))
        if self.outputs_tree.topLevelItemCount() == 0:
            self.outputs_tree.addTopLevelItem(QTreeWidgetItem(["Build", "Nothing written", "The build log says why."]))

    @Slot(int, int, str)
    def _handle_progress(self, current: int, total: int, label: str) -> None:
        self.status_message_requested.emit(f"Recolor variants: {label}", False)

    @Slot()
    def _handle_worker_finished(self) -> None:
        if self.workspace is not None and self._worker_kind == "build":
            self.workspace.finish_texture_operation()
        if self.worker_thread is not None:
            self.worker_thread.deleteLater()
        self.worker_thread = None
        self.build_worker = None
        self._worker_kind = ""
        self._operation_complete_handler = None
        self._operation_error_handler = None
        self._sync_action_state()
        again, self._preview_again_target_id = self._preview_again_target_id, ""
        target = self._selected_target() if again else None
        if target is not None and target.target_id == again:
            self.refresh_selected_preview()

    def open_output_folder(self) -> None:
        if self.last_output_roots:
            target = self.last_output_roots[0]
        else:
            target = Path(self.output_root_edit.text().strip() or self.base_dir)
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _append_log(self, message: str) -> None:
        self.log_edit.appendPlainText(str(message))

    def _sync_action_state(self) -> None:
        busy = self.worker_thread is not None
        self.analyze_button.setEnabled(not busy)
        self.source_browse_button.setEnabled(not busy)
        self.build_button.setEnabled(self.analysis is not None and not busy)
        self.preview_template_button.setEnabled(self.analysis is not None and not busy)
        target = self._selected_target() if self.analysis is not None else None
        texture_target = target is not None and target.target_kind == "texture_slot" and target.editable
        self.refresh_selected_preview_button.setEnabled(bool(texture_target) and not busy)
        self.open_selected_in_editor_button.setEnabled(bool(texture_target) and not busy)
        if target is not None and target.target_kind == "material_color":
            self.open_selected_in_editor_button.setToolTip("Material color targets show swatches here; Textures opens DDS images only.")
        elif target is not None and not target.editable:
            self.open_selected_in_editor_button.setToolTip(target.locked_reason or "This one cannot be recolored.")
        else:
            self.open_selected_in_editor_button.setToolTip("")
        self.stop_button.setEnabled(busy)
        self._sync_workspace_visibility()

    def _sync_workspace_visibility(self) -> None:
        if self.workspace is not None:
            return
        if not bool(self.property("compactPresentation")):
            self.preview_section.setVisible(True)
            self.results_widget.setVisible(True)
            return
        self.preview_section.setVisible(self._selected_target() is not None)
        has_results = self.outputs_tree.topLevelItemCount() > 0
        self.results_widget.setVisible(self._worker_kind == "build" or has_results)

    def iter_shutdown_workers(self) -> tuple[tuple[str, QThread, object], ...]:
        if self.worker_thread is None or self.build_worker is None:
            return ()
        try:
            if not self.worker_thread.isRunning():
                return ()
        except RuntimeError:
            return ()
        return ((str(getattr(self, "_worker_kind", "") or "build"), self.worker_thread, self.build_worker),)

    def request_shutdown(self) -> None:
        self._operation_request_id = int(getattr(self, "_operation_request_id", 0) or 0) + 1
        self._open_in_editor_after_preview_target_id = ""
        self._operation_complete_handler = None
        self._operation_error_handler = None
        self.stop_build()
        if self.worker_thread is None:
            return
        try:
            self.worker_thread.requestInterruption()
            self.worker_thread.quit()
        except RuntimeError:
            pass

    def closeEvent(self, event: object) -> None:  # type: ignore[override]
        self.request_shutdown()
        super().closeEvent(event)  # type: ignore[arg-type]


def _settings_bool(value: object, default: bool = False) -> bool:
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    return bool(default)
