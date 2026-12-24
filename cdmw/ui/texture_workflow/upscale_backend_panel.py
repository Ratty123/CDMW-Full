"""Upscaling backend and mod-package setup panel construction."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Dict

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.constants import (
    MOD_READY_PACKAGE_TITLE,
    MOD_READY_PACKAGE_VERSION,
    UPSCALE_BACKEND_CHAINNER,
    UPSCALE_BACKEND_NONE,
    UPSCALE_BACKEND_REALESRGAN_NCNN,
    UPSCALE_POST_CORRECTION_MATCH_HISTOGRAM,
    UPSCALE_POST_CORRECTION_MATCH_LEVELS,
    UPSCALE_POST_CORRECTION_MATCH_MEAN_LUMA,
    UPSCALE_POST_CORRECTION_NONE,
    UPSCALE_POST_CORRECTION_SOURCE_MATCH_BALANCED,
    UPSCALE_POST_CORRECTION_SOURCE_MATCH_EXPERIMENTAL,
    UPSCALE_POST_CORRECTION_SOURCE_MATCH_EXTENDED,
    UPSCALE_TEXTURE_PRESET_ALL,
    UPSCALE_TEXTURE_PRESET_BALANCED,
    UPSCALE_TEXTURE_PRESET_COLOR_UI,
    UPSCALE_TEXTURE_PRESET_COLOR_UI_EMISSIVE,
)
from cdmw.domain.packages.export_policy import (
    MOD_PACKAGE_EXPORT_PROFILES,
    MOD_PACKAGE_MANAGER_PROFILE_LABELS,
    MOD_PACKAGE_METADATA_ARTIFACTS_BY_KEY,
    mod_package_export_options_for_manager,
)
from cdmw.ui.shell.help_widgets import make_help_button
from cdmw.ui.shell.texture_panel_persistence import finish_texture_workflow_panel_body
from cdmw.ui.widgets import CollapsibleSection


class TextureWorkflowUpscaleBackendPanelMixin:
    """Build backend, texture policy, and mod-package controls."""
    def _build_upscale_backend_section(
        self,
        pump_startup_splash: Callable[[str], None],
        *,
        expanded: bool = False,
    ) -> CollapsibleSection:
        self.chainner_section = CollapsibleSection(
            "Upscaling",
            body_builder=lambda body_layout: TextureWorkflowUpscaleBackendPanelMixin._build_upscale_backend_body(
                self,
                body_layout,
                pump_startup_splash,
            ),
        )
        self.chainner_section.set_expanded(expanded)
        return self.chainner_section

    def _build_upscale_backend_body(
        self,
        body_layout: QVBoxLayout,
        pump_startup_splash: Callable[[str], None],
    ) -> None:
        upscale_group = QWidget()
        upscale_layout = QVBoxLayout(upscale_group)
        upscale_layout.setContentsMargins(0, 0, 0, 0)
        upscale_layout.setSpacing(8)
        pump_startup_splash("Preparing processing controls...")

        TextureWorkflowUpscaleBackendPanelMixin._build_upscale_backend_selector(self, upscale_layout)

        TextureWorkflowUpscaleBackendPanelMixin._build_chainner_backend_page(self)

        TextureWorkflowUpscaleBackendPanelMixin._build_upscale_policy_controls(self)

        TextureWorkflowUpscaleBackendPanelMixin._build_upscale_run_row(self, upscale_layout)

        TextureWorkflowUpscaleBackendPanelMixin._build_upscale_policy_layout(
            self, self.upscale_policy_section.body_layout)

        body_layout.addWidget(upscale_group)
        finish_texture_workflow_panel_body(self, "chainner")
        if not any(checkbox.isChecked() for checkbox in self.mod_ready_profile_checkboxes.values()):
            # Saved CDUMM or Field-JSON targets fall back to DMM.
            self.mod_ready_profile_checkboxes["dmm"].setChecked(True)
        # Set-up that is already done stays folded.
        program = self.ncnn_exe_path_edit.text().strip()
        self.ncnn_program_section.set_expanded(not (program and Path(program).expanduser().is_file()))

    def _build_upscale_run_row(self, upscale_layout: QVBoxLayout) -> None:
        """How large, then Run: the end of the short path."""

        self.upscale_size_row = QWidget()
        size_layout = QHBoxLayout(self.upscale_size_row)
        size_layout.setContentsMargins(0, 0, 0, 0)
        size_layout.setSpacing(8)
        size_layout.addWidget(QLabel("Size"))
        self.ncnn_scale_spin.setSuffix("x")
        size_layout.addWidget(self.ncnn_scale_spin)
        size_layout.addStretch(1)
        upscale_layout.addWidget(self.upscale_size_row)
        run_row = QHBoxLayout()
        run_row.setSpacing(8)
        self.run_upscale_button = QPushButton("Run Upscale")
        self.run_upscale_button.setProperty("primaryAction", True)
        self.run_upscale_button.setToolTip("Start with these settings and follow the progress.")
        self.run_upscale_button.clicked.connect(self._run_upscale)
        self.safe_upscale_wizard_button = QPushButton("Run Summary")
        self.safe_upscale_wizard_button.setToolTip(
            "Read what this run would use before you start it: sources, method, texture rules and sizes."
        )
        run_row.addWidget(self.run_upscale_button)
        run_row.addWidget(self.safe_upscale_wizard_button)
        run_row.addStretch(1)
        upscale_layout.addLayout(run_row)

    def show_upscale_run_action(self, *, upscaling: bool) -> None:
        """The button names what the run does: without a method it only makes DDS files."""

        self.run_upscale_button.setText("Run Upscale" if upscaling else "Make DDS Files")

    def _run_upscale(self) -> None:
        self.show_texture_review(operation="upscale")
        self.start_button.click()

    def _build_upscale_backend_selector(self, upscale_layout: QVBoxLayout) -> None:
        upscale_backend_grid = QVBoxLayout()
        upscale_backend_grid.setSpacing(8)
        self.upscale_backend_combo = QComboBox()
        self._add_combo_choice(self.upscale_backend_combo, "No upscaling", UPSCALE_BACKEND_NONE)
        self._add_combo_choice(self.upscale_backend_combo, "chaiNNer", UPSCALE_BACKEND_CHAINNER)
        self._add_combo_choice(self.upscale_backend_combo, "Real-ESRGAN NCNN", UPSCALE_BACKEND_REALESRGAN_NCNN)
        self.upscale_backend_combo.setToolTip(
            "The program that enlarges the textures. Which textures it may change is under Advanced."
        )
        upscale_backend_grid.addWidget(QLabel("Method"))
        upscale_backend_grid.addWidget(self.upscale_backend_combo)
        upscale_layout.addLayout(upscale_backend_grid)

        self.upscale_backend_stack = QStackedWidget()
        self.upscale_backend_stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        upscale_layout.addWidget(self.upscale_backend_stack)

        upscale_none_page = QWidget()
        upscale_none_page.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        upscale_none_layout = QVBoxLayout(upscale_none_page)
        upscale_none_layout.setContentsMargins(0, 0, 0, 0)
        upscale_none_layout.setSpacing(8)
        no_upscale_hint = QLabel(
            "Makes DDS files from the PNG files you already have. With DDS-to-PNG conversion on, it stops after making the PNG files."
        )
        no_upscale_hint.setObjectName("HintLabel")
        no_upscale_hint.setWordWrap(True)
        upscale_none_layout.addWidget(no_upscale_hint)
        self.upscale_backend_stack.addWidget(upscale_none_page)

    def _build_chainner_backend_page(self) -> None:
        chainner_page = QWidget()
        chainner_page.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        chainner_layout = QVBoxLayout(chainner_page)
        chainner_layout.setContentsMargins(0, 0, 0, 0)
        chainner_layout.setSpacing(8)

        chainner_paths_layout = QGridLayout()
        chainner_paths_layout.setHorizontalSpacing(10)
        chainner_paths_layout.setVerticalSpacing(10)
        chainner_paths_layout.setColumnStretch(0, 1)
        self.chainner_exe_path_edit = QLineEdit()
        self.chainner_chain_path_edit = QLineEdit()
        self.chainner_exe_browse_button = self.shell._add_path_row(
            chainner_paths_layout,
            0,
            "chaiNNer exe path",
            self.chainner_exe_path_edit,
            self.shell._browse_chainner_exe_path,
            stacked=True,
        )
        self.chainner_chain_browse_button = self.shell._add_path_row(
            chainner_paths_layout,
            1,
            ".chn file path",
            self.chainner_chain_path_edit,
            self.shell._browse_chainner_chain_path,
            stacked=True,
        )
        chainner_layout.addLayout(chainner_paths_layout)

        chainner_actions = QHBoxLayout()
        chainner_actions.setSpacing(8)
        self.validate_chainner_button = QPushButton("Validate Chain")
        chainner_actions.addStretch(1)
        chainner_actions.addWidget(self.validate_chainner_button)
        chainner_layout.addLayout(chainner_actions)

        chainner_detected_paths_label = QLabel("Chain inspection")
        chainner_detected_paths_label.setObjectName("HintLabel")
        self.chainner_chain_info_view = QPlainTextEdit()
        self.chainner_chain_info_view.setReadOnly(True)
        self.chainner_chain_info_view.setMinimumHeight(128)
        self.chainner_chain_info_view.setMaximumHeight(190)
        self.chainner_chain_info_view.document().setMaximumBlockCount(120)
        self.chainner_chain_info_view.setPlainText(
            "Select a .chn file to inspect and validate its Load Images, Save Images, model paths, and upscale nodes."
        )
        chain_details = CollapsibleSection("Chain Details", expanded=False)
        chain_details.toggled.connect(self._queue_upscale_stack_height)
        chainner_layout.addWidget(chain_details)
        details_layout = chain_details.body_layout
        details_layout.addWidget(chainner_detected_paths_label)
        details_layout.addWidget(self.chainner_chain_info_view)

        chainner_hint = QLabel("Optional override JSON. Supports app path tokens.")
        chainner_hint.setObjectName("HintLabel")
        chainner_hint.setWordWrap(True)
        chainner_hint.setToolTip(
            "Paste either the full chaiNNer override object or just the inputs object. "
            "Supported path tokens: ${original_dds_root}, ${staging_png_root}, ${png_root}, ${output_root}."
        )
        self.chainner_override_edit = QPlainTextEdit()
        self.chainner_override_edit.setPlaceholderText(
            '{\n  "inputs": {\n    "your_override_id": "${png_root}"\n  }\n}'
        )
        self.chainner_override_edit.setMinimumHeight(116)
        self.chainner_override_edit.setMaximumHeight(120)
        details_layout.addWidget(chainner_hint)
        details_layout.addWidget(self.chainner_override_edit)
        self.upscale_backend_stack.addWidget(chainner_page)

    def _build_upscale_policy_controls(self) -> None:
        self.upscale_backend_stack.addWidget(self._build_ncnn_model_picker_page())

        self.ncnn_scale_spin = QSpinBox()
        self.ncnn_scale_spin.setRange(1, 8)
        self.ncnn_tile_size_spin = QSpinBox()
        self.ncnn_tile_size_spin.setRange(0, 32768)
        self.ncnn_tile_size_spin.setSingleStep(32)
        self.ncnn_extra_args_edit = QLineEdit()
        self.upscale_post_correction_combo = QComboBox()
        self.upscale_post_correction_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.upscale_post_correction_combo.setMinimumContentsLength(8)
        self._add_combo_choice(self.upscale_post_correction_combo, "Off", UPSCALE_POST_CORRECTION_NONE)
        self._add_combo_choice(
            self.upscale_post_correction_combo,
            "Match Mean Luma",
            UPSCALE_POST_CORRECTION_MATCH_MEAN_LUMA,
        )
        self._add_combo_choice(
            self.upscale_post_correction_combo,
            "Match Levels",
            UPSCALE_POST_CORRECTION_MATCH_LEVELS,
        )
        self._add_combo_choice(
            self.upscale_post_correction_combo,
            "Match Histogram",
            UPSCALE_POST_CORRECTION_MATCH_HISTOGRAM,
        )
        self._add_combo_choice(
            self.upscale_post_correction_combo,
            "Source Match Balanced (recommended)",
            UPSCALE_POST_CORRECTION_SOURCE_MATCH_BALANCED,
        )
        self._add_combo_choice(
            self.upscale_post_correction_combo,
            "Source Match Extended",
            UPSCALE_POST_CORRECTION_SOURCE_MATCH_EXTENDED,
        )
        self._add_combo_choice(
            self.upscale_post_correction_combo,
            "Source Match Experimental",
            UPSCALE_POST_CORRECTION_SOURCE_MATCH_EXPERIMENTAL,
        )
        self.upscale_texture_preset_combo = QComboBox()
        self.upscale_texture_preset_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.upscale_texture_preset_combo.setMinimumContentsLength(8)
        self._add_combo_choice(self.upscale_texture_preset_combo, "Balanced mixed textures (recommended)", UPSCALE_TEXTURE_PRESET_BALANCED)
        self._add_combo_choice(self.upscale_texture_preset_combo, "Color + UI only (safer)", UPSCALE_TEXTURE_PRESET_COLOR_UI)
        self._add_combo_choice(self.upscale_texture_preset_combo, "Color + UI + emissive", UPSCALE_TEXTURE_PRESET_COLOR_UI_EMISSIVE)
        self._add_combo_choice(self.upscale_texture_preset_combo, "All textures (advanced)", UPSCALE_TEXTURE_PRESET_ALL)
        self.enable_automatic_texture_rules_checkbox = QCheckBox("Automatic texture rules")
        self.enable_automatic_texture_rules_checkbox.setToolTip("Use automatic texture safety rules")
        self.enable_unsafe_technical_override_checkbox = QCheckBox(
            "Force technical maps (unsafe)"
        )
        self.enable_unsafe_technical_override_checkbox.setToolTip("Expert override: force technical maps through PNG/upscale path (unsafe)")
        self.retry_smaller_tile_checkbox = QCheckBox("Retry with smaller tiles")
        self.retry_smaller_tile_checkbox.setToolTip("Retry with smaller tile on failure")
        self.enable_mod_ready_loose_export_checkbox = QCheckBox("Create mod package")
        self.enable_mod_ready_loose_export_checkbox.setToolTip("Create ready mod package after rebuild")
        self.mod_ready_export_root_edit = QLineEdit()
        self.mod_ready_export_browse_button = QPushButton("Browse")
        default_mod_package_options = mod_package_export_options_for_manager("dmm")
        self.mod_ready_create_no_encrypt_checkbox = QCheckBox(MOD_PACKAGE_METADATA_ARTIFACTS_BY_KEY["no_encrypt"].label)
        self.mod_ready_create_no_encrypt_checkbox.setChecked(default_mod_package_options.create_no_encrypt_file)
        self.mod_ready_package_title_edit = QLineEdit()
        self.mod_ready_package_version_edit = QLineEdit()
        self.mod_ready_package_author_edit = QLineEdit()
        self.mod_ready_package_description_edit = QLineEdit()
        self.mod_ready_package_nexus_url_edit = QLineEdit()
        self.mod_ready_manager_combo = QComboBox()
        for profile in MOD_PACKAGE_EXPORT_PROFILES:
            self.mod_ready_manager_combo.addItem(MOD_PACKAGE_MANAGER_PROFILE_LABELS.get(profile, profile), profile)
        self.mod_ready_profile_checkboxes: Dict[str, QCheckBox] = {}
        self.mod_ready_profiles_widget = QWidget()
        mod_ready_profiles_layout = QHBoxLayout(self.mod_ready_profiles_widget)
        mod_ready_profiles_layout.setContentsMargins(0, 0, 0, 0)
        mod_ready_profiles_layout.setSpacing(10)
        for profile in MOD_PACKAGE_EXPORT_PROFILES:
            checkbox = QCheckBox(MOD_PACKAGE_MANAGER_PROFILE_LABELS.get(profile, profile))
            checkbox.setChecked(profile == "dmm")
            mod_ready_profiles_layout.addWidget(checkbox)
            self.mod_ready_profile_checkboxes[profile] = checkbox
        mod_ready_profiles_layout.addStretch(1)
        self.mod_ready_structure_combo = QComboBox()
        self.mod_ready_structure_combo.addItem("Game-relative folders", "game_relative")
        self.mod_ready_structure_combo.addItem("files/ wrapper", "files_wrapper")
        self.mod_ready_structure_combo.addItem("Custom compact paths", "custom_compact_paths")
        self.mod_ready_structure_combo.addItem("DMM texture folder", "dmm_texture")
        self.mod_ready_manifest_checkbox = QCheckBox(MOD_PACKAGE_METADATA_ARTIFACTS_BY_KEY["manifest_json"].label)
        self.mod_ready_manifest_checkbox.setChecked(default_mod_package_options.create_manifest_json)
        self.mod_ready_mod_json_checkbox = QCheckBox(MOD_PACKAGE_METADATA_ARTIFACTS_BY_KEY["mod_json"].label)
        self.mod_ready_mod_json_checkbox.setChecked(default_mod_package_options.create_mod_json)
        self.mod_ready_modinfo_checkbox = QCheckBox(MOD_PACKAGE_METADATA_ARTIFACTS_BY_KEY["modinfo_json"].label)
        self.mod_ready_modinfo_checkbox.setChecked(default_mod_package_options.create_modinfo_json)
        self.mod_ready_info_json_checkbox = QCheckBox(MOD_PACKAGE_METADATA_ARTIFACTS_BY_KEY["info_json"].label)
        self.mod_ready_info_json_checkbox.setChecked(default_mod_package_options.create_info_json)
        self.mod_ready_zip_checkbox = QCheckBox(MOD_PACKAGE_METADATA_ARTIFACTS_BY_KEY["ready_zip"].label)
        self.mod_ready_conflict_mode_combo = QComboBox()
        self.mod_ready_conflict_mode_combo.addItem("Normal", "")
        self.mod_ready_conflict_mode_combo.addItem("Override wins", "override")
        self.mod_ready_target_language_edit = QLineEdit()
        self.mod_ready_target_language_edit.setPlaceholderText("Optional, for language-specific managers")
        self.mod_ready_package_title_edit.setPlaceholderText(MOD_READY_PACKAGE_TITLE)
        self.mod_ready_package_version_edit.setPlaceholderText(MOD_READY_PACKAGE_VERSION)
        self.mod_ready_package_nexus_url_edit.setPlaceholderText("https://www.nexusmods.com/...")
        self.ncnn_scale_spin.setToolTip("")
        self.ncnn_tile_size_spin.setToolTip("")
        self.ncnn_extra_args_edit.setToolTip("")
        self.ncnn_extra_args_edit.setPlaceholderText('Example: -dn 0.2')
        self.upscale_post_correction_combo.setToolTip("")
        self.upscale_texture_preset_combo.setToolTip(
            "Controls which texture types are allowed into the PNG/upscale path and which ones are copied through unchanged."
        )
        self.enable_automatic_texture_rules_checkbox.setToolTip(
            "Applies safer DDS rebuild recommendations for format flags, alpha handling, and technical-map preservation. "
            "This is a safety/policy feature, not a brightness correction feature."
        )
        self.enable_unsafe_technical_override_checkbox.setToolTip(
            "Expert-only override. Forces technical textures such as normals, masks, roughness, height, and vectors onto the generic visible-color PNG/upscale path "
            "instead of preserving them. This can produce broken normals, bad masks, or incorrect shading."
        )

    def _build_upscale_policy_layout(self, upscale_layout: QVBoxLayout) -> None:
        self.texture_policy_group = QGroupBox("Which Textures")
        policy_layout = QFormLayout(self.texture_policy_group)
        policy_layout.setHorizontalSpacing(10)
        policy_layout.setVerticalSpacing(8)
        policy_layout.setRowWrapPolicy(QFormLayout.WrapAllRows)

        policy_layout.addRow("Preset", self.upscale_texture_preset_combo)
        policy_layout.addRow(self.enable_automatic_texture_rules_checkbox)
        policy_layout.addRow(self.enable_unsafe_technical_override_checkbox)
        policy_layout.addRow(self.enable_mod_ready_loose_export_checkbox)
        loose_export_row = QHBoxLayout()
        loose_export_row.setContentsMargins(0, 0, 0, 0)
        loose_export_row.setSpacing(8)
        loose_export_row.addWidget(self.mod_ready_export_root_edit, stretch=1)
        loose_export_row.addWidget(self.mod_ready_export_browse_button)
        policy_layout.addRow("Mod package parent root", loose_export_row)
        self.mod_ready_package_group = QGroupBox("Mod Package Metadata")
        mod_package_layout = QFormLayout(self.mod_ready_package_group)
        mod_package_layout.setHorizontalSpacing(10)
        mod_package_layout.setVerticalSpacing(8)
        mod_package_layout.setRowWrapPolicy(QFormLayout.WrapAllRows)
        mod_package_layout.addRow("Title", self.mod_ready_package_title_edit)
        mod_package_layout.addRow("Version", self.mod_ready_package_version_edit)
        mod_package_layout.addRow("Author", self.mod_ready_package_author_edit)
        mod_package_layout.addRow("Description", self.mod_ready_package_description_edit)
        mod_package_layout.addRow("Target Mod Managers", self.mod_ready_profiles_widget)
        mod_package_layout.addRow("Package output", self.mod_ready_zip_checkbox)
        self.mod_ready_conflict_mode_label = QLabel("Conflict mode")
        self.mod_ready_target_language_label = QLabel("Target language")
        self.mod_ready_conflict_mode_help = make_help_button("CDUMM compatibility metadata. Normal leaves manager conflict behavior unchanged; Override asks compatible managers to prefer this mod when conflicts are detected.")
        self.mod_ready_target_language_help = make_help_button("Optional CDUMM compatibility metadata for language-specific packages. Leave empty for general packages.")
        for label, control, help_button in (
            (self.mod_ready_conflict_mode_label, self.mod_ready_conflict_mode_combo, self.mod_ready_conflict_mode_help),
            (self.mod_ready_target_language_label, self.mod_ready_target_language_edit, self.mod_ready_target_language_help),
        ):
            heading = QHBoxLayout()
            heading.addWidget(label, 1)
            heading.addWidget(help_button)
            mod_package_layout.addRow(heading)
            mod_package_layout.addRow(control)
            # Only CDUMM packages carry these fields, and CDUMM is no longer
            # offered. They stay hidden because settings and config still read them.
            for widget in (label, control, help_button):
                widget.setVisible(False)
        self.mod_ready_package_group.setVisible(False)
        policy_layout.addRow(self.mod_ready_package_group)

        self.texture_policy_hint_panel, self.texture_policy_hint_rows = self._create_guidance_panel(
            [
                ("summary", "Preset summary"),
                ("upscaled", "Upscaled"),
                ("copied", "Copied unchanged"),
                ("rules", "Safety rules"),
                ("override", "Expert override"),
                ("warning", "Warning"),
            ]
        )
        policy_layout.addRow(self.texture_policy_hint_panel)
        policy_layout.addRow(make_help_button(
            "Texture Policy controls which texture types are allowed into the PNG/upscale path and which are copied unchanged. "
            "Preset summary, upscaled/copied categories, safety rules, expert override, and warnings are summarized here when relevant."
        ))
        upscale_layout.addWidget(self.texture_policy_group)

        self.direct_backend_controls_group = QGroupBox("Real-ESRGAN Options")
        direct_layout = QFormLayout(self.direct_backend_controls_group)
        direct_layout.setHorizontalSpacing(10)
        direct_layout.setVerticalSpacing(8)
        direct_layout.setRowWrapPolicy(QFormLayout.WrapAllRows)

        self.ncnn_scale_spin.setToolTip("Final PNG scale for direct backends. Keep close to the selected model's intended native scale for predictable output.")
        tile_size_label = QLabel("Tile size")
        direct_layout.addRow(tile_size_label, self.ncnn_tile_size_spin)
        self.ncnn_tile_size_spin.setToolTip("Tile size for direct backends. 0 means no manual tiling. Smaller values use less VRAM and can recover from failures, but run slower.")
        ncnn_extra_args_label = QLabel("NCNN extra args")
        direct_layout.addRow(ncnn_extra_args_label, self.ncnn_extra_args_edit)
        self.ncnn_extra_args_edit.setToolTip("Optional extra command-line arguments appended to the Real-ESRGAN NCNN call. Example: -dn 0.2. Use only flags supported by the selected NCNN build/model.")
        post_correction_label = QLabel("Post correction")
        direct_layout.addRow(post_correction_label, self.upscale_post_correction_combo)
        self.upscale_post_correction_combo.setToolTip("Optional post-upscale correction applied after direct backend output and before DDS rebuild. Source Match modes decide per texture whether to correct visible RGB, scalar grayscale, or skip.")
        direct_layout.addRow(self.retry_smaller_tile_checkbox)
        upscale_layout.addWidget(self.direct_backend_controls_group)

__all__ = ["TextureWorkflowUpscaleBackendPanelMixin"]
