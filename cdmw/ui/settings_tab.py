from __future__ import annotations

from cdmw.domain.preview_view_modes import read_view_mode, repair_leaked_view_mode, write_view_mode

from collections.abc import Callable
from typing import TYPE_CHECKING, Dict, Optional

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.constants import (
    DEFAULT_UI_DATA_FONT_SIZE,
    DEFAULT_UI_DENSITY,
    DEFAULT_UI_FONT_SIZE,
    DEFAULT_UI_FONT_FAMILY,
    DEFAULT_UI_LOG_FONT_BOLD,
    DEFAULT_UI_LOG_FONT_FAMILY,
    DEFAULT_UI_LOG_FONT_SIZE,
    DEFAULT_UI_LOG_COLOR_SCHEME,
    DEFAULT_UI_LOG_TEXT_STYLE,
    DEFAULT_UI_PREVIEW_COLOR_SCHEME,
    DEFAULT_UI_THEME,
    LOG_FONT_FAMILY_OPTIONS,
    UI_LOG_TEXT_STYLE_OPTIONS,
    UI_TEXT_COLOR_SCHEME_OPTIONS,
    UI_FONT_SIZE_MAX,
    UI_FONT_SIZE_MIN,
    UI_FONT_FAMILY_OPTIONS,
)
from cdmw.models import (
    ArchivePerformanceSettings,
    D3D11_NORMAL_Y_MODE_LABELS,
    D3D11_NORMAL_Y_MODES,
    D3D11_PREVIEW_VIEW_MODE_LABELS,
    D3D11_PREVIEW_VIEW_MODES,
    D3D11_TEXTURE_ADDRESS_MODE_LABELS,
    D3D11_TEXTURE_ADDRESS_MODES,
    MODEL_PREVIEW_ALPHA_HANDLING_LABELS,
    MODEL_PREVIEW_ALPHA_HANDLING_MODES,
    MODEL_PREVIEW_DIFFUSE_SWIZZLE_LABELS,
    MODEL_PREVIEW_DIFFUSE_SWIZZLE_MODES,
    MODEL_PREVIEW_RENDER_LIMITS,
    MODEL_PREVIEW_RENDER_DIAGNOSTIC_MODE_LABELS,
    MODEL_PREVIEW_RENDER_DIAGNOSTIC_MODES,
    MODEL_PREVIEW_SAMPLER_PROBE_LABELS,
    MODEL_PREVIEW_SAMPLER_PROBE_MODES,
    MODEL_PREVIEW_TEXTURE_PROBE_SOURCE_LABELS,
    MODEL_PREVIEW_TEXTURE_PROBE_SOURCES,
    MODEL_PREVIEW_VISIBLE_TEXTURE_MODE_LABELS,
    MODEL_PREVIEW_VISIBLE_TEXTURE_MODES,
    ModelPreviewRenderSettings,
    clamp_archive_performance_settings,
    clamp_model_preview_render_settings,
)
from cdmw.ui.archive_performance_settings_io import read_archive_performance_settings
from cdmw.ui.archive_ignored_folders import ArchiveIgnoredFoldersGroup
from cdmw.services.dmm_runtime_mount import SHOW_MOUNTED_MODS_SETTING
from cdmw.services.settings_service import MESH_EXPORT_TEXTURE_LIMIT, read_mesh_export_texture_limit
from cdmw.ui.dmm_mounted_mods_group import DmmMountedModsGroup
from cdmw.ui.workspace_folder_group import WorkspaceFolderGroup
from cdmw.ui.page_header import PANEL_GAP, PANEL_PADDING, page_layout as new_page_layout, panel
from cdmw.ui.widgets import CollapsibleSection
from cdmw.ui.wrapping_layout import WrappingLayout
from cdmw.domain.camera_bindings import (
    normalize_camera_drag,
    normalize_camera_modifier,
)
from cdmw.domain.localization import (
    BUILTIN_LANGUAGES as BUILTIN_LANGUAGE_SPECS,
    canonical_language_code,
)
from cdmw.ui.shell.compact.settings import CompactWorkspaceSettingsMixin
from cdmw.ui.settings_helper_discovery import (
    SettingsHelperDiscoveryMixin,
    asset_authoring_helper_status_text as _asset_authoring_helper_status_text,
)
from cdmw.ui.themes import UI_THEME_SCHEMES

if TYPE_CHECKING:
    from cdmw.services.asset_authoring_service import AssetAuthoringService



def mesh_history_limits() -> tuple[int, int]:
    """The Mesh Editor service's history limits: steps, and MiB a draft (section 8.7 D5)."""

    from cdmw.services.mesh_service import MeshService

    service = MeshService()
    return int(service.max_history), int(service.max_history_bytes) // (1024 * 1024)

#: One label column and one field width on every Settings page.
LABEL_WIDTH = 190
FIELD_WIDTH = 320
#: A wider page only moves a field away from its button.
PAGE_MAX_WIDTH = 1180
#: Its cards stand in two columns.
PERFORMANCE_MAX_WIDTH = 1480


def _even_form(form: QFormLayout) -> None:
    """Stand the fields of ``form`` in one column, as wide as their values need."""

    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
    for row in range(form.rowCount()):
        label = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
        if label is not None and label.widget() is not None:
            label.widget().setMinimumWidth(LABEL_WIDTH)
        field = form.itemAt(row, QFormLayout.ItemRole.FieldRole)
        if field is not None and isinstance(field.widget(), QComboBox):
            field.widget().setMinimumWidth(FIELD_WIDTH)


class SettingsTab(CompactWorkspaceSettingsMixin, SettingsHelperDiscoveryMixin, QWidget):
    theme_changed = Signal(str)
    appearance_change_started = Signal(object)
    appearance_changed = Signal(object)
    crash_capture_changed = Signal(bool)
    model_preview_settings_changed = Signal(object)
    archive_performance_settings_changed = Signal(object)
    language_changed = Signal(str)
    export_language_requested = Signal()
    import_language_requested = Signal()
    export_profile_requested = Signal()
    import_profile_requested = Signal()
    preview_settings_requested = Signal()

    def __init__(
        self,
        *,
        settings,
        theme_key: str,
        asset_authoring_service: AssetAuthoringService | Callable[[], AssetAuthoringService] | None = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.asset_authoring_service = asset_authoring_service if not callable(asset_authoring_service) else None
        self._asset_authoring_service_factory = asset_authoring_service if callable(asset_authoring_service) else None
        self._settings_ready = False
        self._asset_authoring_helper_thread: object | None = None
        self._asset_authoring_helper_worker: object | None = None
        self._asset_authoring_helpers_loaded = False
        self._asset_authoring_helper_discovery_scheduled = False
        self._blender_bridge_install_thread: object | None = None
        self._blender_bridge_install_worker: object | None = None
        self._settings_save_timer = QTimer(self)
        self._settings_save_timer.setSingleShot(True)
        self._settings_save_timer.setInterval(250)
        self._settings_save_timer.timeout.connect(self._save_settings)
        self._appearance_apply_timer = QTimer(self)
        self._appearance_apply_timer.setSingleShot(True)
        self._appearance_apply_timer.setInterval(140)
        self._appearance_apply_timer.timeout.connect(self._apply_pending_appearance_change)
        self._appearance_sync_timer = QTimer(self)
        self._appearance_sync_timer.setSingleShot(True)
        self._appearance_sync_timer.setInterval(650)
        self._appearance_sync_timer.timeout.connect(self._sync_appearance_settings)
        self._last_applied_appearance_state: Dict[str, object] = {}

        root_layout = new_page_layout(self)

        self._build_settings_navigation(root_layout)
        self.workspace_folder_group = WorkspaceFolderGroup(settings, self)
        self.paths_page_layout.addWidget(self.workspace_folder_group)
        self.archive_ignored_folders_group = ArchiveIgnoredFoldersGroup(settings, self)
        self.paths_page_layout.addWidget(self.archive_ignored_folders_group)
        self.dmm_mounted_mods_group = DmmMountedModsGroup(settings, self)
        self.paths_page_layout.addWidget(self.dmm_mounted_mods_group)

        self.appearance_group = QGroupBox("Appearance")
        appearance_layout = QFormLayout(self.appearance_group)
        appearance_layout.setContentsMargins(8, 8, 8, 8)
        appearance_layout.setHorizontalSpacing(12)
        appearance_layout.setVerticalSpacing(6)
        self._build_compact_workspace_settings_ui(appearance_layout)
        self.theme_combo = QComboBox()
        for key, theme in UI_THEME_SCHEMES.items():
            self.theme_combo.addItem(theme["label"], key)
        appearance_layout.addRow("Theme", self.theme_combo)
        self._show_compact_workspace_settings_notice(appearance_layout)
        self.remember_splitters_checkbox = QCheckBox("Remember pane sizes and splitters")
        appearance_layout.addRow("", self.remember_splitters_checkbox)
        language_controls = QWidget()
        language_controls_layout = QHBoxLayout(language_controls)
        language_controls_layout.setContentsMargins(0, 0, 0, 0)
        language_controls_layout.setSpacing(6)
        self.language_combo = QComboBox()
        self.language_combo.setProperty("_i18n_skip_combo_items", True)
        self._populate_language_combo()
        self.export_language_button = QPushButton("Export Language File...")
        self.import_language_button = QPushButton("Import Language File...")
        self.export_language_button.setToolTip(
            "Export a simple JSON file where translators only edit the values under translations. Longer words can make buttons and tabs look crowded."
        )
        self.import_language_button.setToolTip(
            "Import a translated JSON language file. Custom languages are stored beside the app settings and can be selected here."
        )
        self.language_combo.setMinimumWidth(FIELD_WIDTH)
        language_controls_layout.addWidget(self.language_combo)
        language_controls_layout.addWidget(self.export_language_button)
        language_controls_layout.addWidget(self.import_language_button)
        appearance_layout.addRow("Language", language_controls)
        self.language_combo.setToolTip(
            "Language files map English UI text to translated text. Longer translations can make buttons, tabs, and dialogs look crowded or clipped."
        )
        self.ui_font_family_combo = QComboBox()
        for family in UI_FONT_FAMILY_OPTIONS:
            self.ui_font_family_combo.addItem(family, family)
        appearance_layout.addRow("Global font family", self.ui_font_family_combo)
        self.density_combo = QComboBox()
        self.density_combo.addItem("Compact", "compact")
        self.density_combo.addItem("Normal", "normal")
        self.density_combo.addItem("Comfortable", "comfortable")
        appearance_layout.addRow("Density", self.density_combo)
        self.ui_font_size_spin = QSpinBox()
        self.ui_font_size_spin.setRange(UI_FONT_SIZE_MIN, UI_FONT_SIZE_MAX)
        self.ui_font_size_spin.setSuffix(" pt")
        self.ui_font_size_spin.setKeyboardTracking(False)
        self.ui_font_size_spin.setAccelerated(True)
        self.ui_font_size_spin.setToolTip(
            f"Global UI font size. Minimum {UI_FONT_SIZE_MIN} pt, maximum {UI_FONT_SIZE_MAX} pt."
        )
        appearance_layout.addRow(
            f"Global font size ({UI_FONT_SIZE_MIN}-{UI_FONT_SIZE_MAX} pt)",
            self.ui_font_size_spin,
        )
        self.data_font_size_spin = QSpinBox()
        self.data_font_size_spin.setRange(UI_FONT_SIZE_MIN, UI_FONT_SIZE_MAX)
        self.data_font_size_spin.setSuffix(" pt")
        self.data_font_size_spin.setKeyboardTracking(False)
        self.data_font_size_spin.setAccelerated(True)
        self.data_font_size_spin.setToolTip(
            f"Used for dense lists, trees, tables, and column-heavy views. Minimum {UI_FONT_SIZE_MIN} pt, maximum {UI_FONT_SIZE_MAX} pt."
        )
        appearance_layout.addRow(
            f"Lists / columns font size ({UI_FONT_SIZE_MIN}-{UI_FONT_SIZE_MAX} pt)",
            self.data_font_size_spin,
        )
        self.log_font_family_combo = QComboBox()
        for family in LOG_FONT_FAMILY_OPTIONS:
            self.log_font_family_combo.addItem(family, family)
        self.log_font_family_combo.setToolTip("Used for logs and code/text preview panes.")
        appearance_layout.addRow("Log / code font", self.log_font_family_combo)
        self.log_font_size_spin = QSpinBox()
        self.log_font_size_spin.setRange(UI_FONT_SIZE_MIN, UI_FONT_SIZE_MAX)
        self.log_font_size_spin.setSuffix(" pt")
        self.log_font_size_spin.setKeyboardTracking(False)
        self.log_font_size_spin.setAccelerated(True)
        appearance_layout.addRow("Log / code size", self.log_font_size_spin)
        self.log_font_bold_checkbox = QCheckBox("Bold emphasis in logs / code")
        self.log_font_bold_checkbox.setToolTip(
            "Controls whether highlighted log/code tokens use bold emphasis."
        )
        appearance_layout.addRow("", self.log_font_bold_checkbox)
        self.log_text_style_combo = QComboBox()
        for key, label in UI_LOG_TEXT_STYLE_OPTIONS:
            self.log_text_style_combo.addItem(label, key)
        self.log_text_style_combo.setToolTip(
            "Controls highlighting intensity for logs, archive details, preview details, and referenced-file detail panes."
        )
        appearance_layout.addRow("Highlight intensity", self.log_text_style_combo)
        self.log_color_scheme_combo = QComboBox()
        self.preview_color_scheme_combo = QComboBox()
        for key, label in UI_TEXT_COLOR_SCHEME_OPTIONS:
            self.log_color_scheme_combo.addItem(label, key)
            self.preview_color_scheme_combo.addItem(label, key)
        self.log_color_scheme_combo.setToolTip(
            "Color palette used for timestamps, warnings, errors, paths, numbers, backend names, and progress values in log panes."
        )
        self.preview_color_scheme_combo.setToolTip(
            "Color palette used for code/text previews and archive Details metadata panes."
        )
        appearance_layout.addRow("Log color scheme", self.log_color_scheme_combo)
        appearance_layout.addRow("Preview/details color scheme", self.preview_color_scheme_combo)
        _even_form(appearance_layout)
        self.appearance_page_layout.addWidget(self.appearance_group)

        startup_group = QGroupBox("Startup")
        startup_layout = QVBoxLayout(startup_group)
        startup_layout.setContentsMargins(8, 8, 8, 8)
        startup_layout.setSpacing(6)
        self.auto_load_archive_checkbox = QCheckBox("Auto-load Browse Archives on startup")
        self.prefer_cache_checkbox = QCheckBox("Prefer archive cache on startup")
        self.restore_last_tab_checkbox = QCheckBox("Restore last active tab")
        self.prefer_cache_checkbox.setToolTip(
            "When enabled, startup archive loading uses the saved cache when possible. Disable it to force a refresh."
        )
        startup_layout.addWidget(self.auto_load_archive_checkbox)
        startup_layout.addWidget(self.prefer_cache_checkbox)
        startup_layout.addWidget(self.restore_last_tab_checkbox)
        self.auto_load_archive_checkbox.setToolTip(
            "Browse Archives starts with neutral filters. Search by path/item name or choose an extension after the archive is ready."
        )
        self.startup_page_layout.addWidget(startup_group)

        def _performance_group(title: str) -> tuple[QGroupBox, QGridLayout]:
            group = QGroupBox(title)
            group.setObjectName("SettingsPerformanceCard")
            group.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            grid = QGridLayout(group)
            grid.setContentsMargins(8, 8, 8, 8)
            grid.setVerticalSpacing(6)
            return group, grid

        def _add_performance_row(
            grid: QGridLayout,
            row: int,
            label: str,
            control: QWidget,
            note: str,
            *,
            max_control_width: int = 340,
        ) -> int:
            row_widget = QFrame()
            row_widget.setObjectName("SettingsPerformanceRow")
            row_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
            row_layout = QGridLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setHorizontalSpacing(12)
            row_layout.setColumnMinimumWidth(0, LABEL_WIDTH)
            row_layout.setColumnStretch(1, 1)

            label_widget = QLabel(label)
            label_widget.setObjectName("SettingsPerformanceField")
            label_widget.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Maximum)
            # What a choice costs is one hover away: on the name, and on a control that says nothing itself.
            row_widget.setToolTip(note)
            row_layout.addWidget(label_widget, 0, 0, alignment=Qt.AlignLeft | Qt.AlignVCenter)
            if max_control_width > 0:
                control.setMaximumWidth(max_control_width)
                control.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
            if isinstance(control, QComboBox):
                control.setMinimumContentsLength(18)
                control.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            row_layout.addWidget(control, 0, 1, alignment=Qt.AlignLeft | Qt.AlignVCenter)
            grid.addWidget(row_widget, row, 0, 1, 2)
            return row + 1

        performance_content = QWidget()
        performance_content.setObjectName("SettingsPerformanceContent")
        performance_content.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        performance_content_layout = QVBoxLayout(performance_content)
        performance_content_layout.setContentsMargins(0, 0, 0, 0)
        performance_content_layout.setSpacing(PANEL_GAP)

        performance_grid_widget = QWidget()
        performance_grid_widget.setObjectName("SettingsPerformanceGrid")
        performance_grid_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        performance_grid = WrappingLayout(performance_grid_widget, columns=2)
        performance_grid.setContentsMargins(0, 0, 0, 0)
        performance_grid.setSpacing(PANEL_GAP)

        workload_group, workload_layout = _performance_group("Overall Workload")
        self.archive_resource_profile_combo = QComboBox()
        self.archive_resource_profile_combo.addItem("Balanced (recommended)", "balanced_60fps")
        self.archive_resource_profile_combo.addItem("Faster indexing (more CPU / possible lag)", "maximum_throughput")
        self.archive_resource_profile_combo.addItem("Low impact (slower / smoother)", "quiet_laptop")
        self.archive_resource_profile_combo.setMinimumContentsLength(22)
        self.archive_resource_profile_combo.setMinimumWidth(300)
        self.archive_resource_profile_combo.setMaximumWidth(420)
        self.archive_resource_profile_combo.setToolTip(
            "Sets automatic defaults for archive list batches and background worker counts. Your own choices under Advanced take precedence. "
            "Recommended start: Balanced preset, native helper on, sidecar index off. Use Low impact on weak CPUs, laptops, or HDDs."
        )
        _add_performance_row(
            workload_layout,
            0,
            "Preset",
            self.archive_resource_profile_combo,
            "Impact: Balanced is safest. Faster uses more CPU/disk. Low impact is smoother on weak PCs or HDDs.",
            max_control_width=420,
        )
        from cdmw.blender_addon.cdmw_blender_bridge.core.textures import TEXTURE_LIMITS

        self.mesh_export_texture_limit_combo = QComboBox()
        self.mesh_export_texture_limit_combo.addItem("Auto", 0)
        for pixels, label in TEXTURE_LIMITS:
            self.mesh_export_texture_limit_combo.addItem(label, pixels)
        _add_performance_row(
            workload_layout,
            1,
            "Mesh export texture limit",
            self.mesh_export_texture_limit_combo,
            "Limits the longest edge for GLB, FBX, OBJ and Blender. Smaller maps and game files stay unchanged. 8K uses more memory.",
        )
        archive_list_group, archive_list_layout = _performance_group("Archive List Loading")
        archive_list_row = 0
        self.archive_native_acceleration_checkbox = QCheckBox("Enabled (recommended)")
        self.archive_native_acceleration_checkbox.setToolTip(
            "Recommended when the bundled helper is available. It moves expensive archive scan, filter, sort, and index preparation into compiled code. If it fails, the app logs the fallback and continues in Python."
        )
        archive_list_row = _add_performance_row(
            archive_list_layout,
            archive_list_row,
            "Native helper",
            self.archive_native_acceleration_checkbox,
            "Impact: faster scan/filter/index. Turn off only when troubleshooting helper crashes or bad results.",
            max_control_width=360,
        )
        self.archive_fetch_batch_mode_combo = QComboBox()
        self.archive_fetch_batch_mode_combo.addItem("Auto (preset)", 0)
        self.archive_fetch_batch_mode_combo.addItem("100 rows (smooth)", 100)
        self.archive_fetch_batch_mode_combo.addItem("300 rows (balanced)", 300)
        self.archive_fetch_batch_mode_combo.addItem("600 rows (faster)", 600)
        self.archive_fetch_batch_mode_combo.addItem("1000 rows (heavy)", 1000)
        self.archive_fetch_batch_mode_combo.addItem("Custom...", -1)
        self.archive_fetch_batch_mode_combo.setMinimumContentsLength(22)
        self.archive_fetch_batch_mode_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.archive_fetch_batch_mode_combo.setToolTip(
            "Rows fetched per lazy Browse Archives list/folder expansion. Auto follows the preset. Higher values fill large folders sooner but make each UI update chunk heavier."
        )
        self.archive_fetch_batch_spin = QSpinBox()
        self.archive_fetch_batch_spin.setRange(1, 5000)
        self.archive_fetch_batch_spin.setSingleStep(100)
        self.archive_fetch_batch_spin.setValue(300)
        self.archive_fetch_batch_spin.setToolTip(
            "Custom row count. Raise it only if expansion feels too incremental; lower it if each update visibly pauses."
        )
        fetch_batch_row = QWidget()
        fetch_batch_layout = QHBoxLayout(fetch_batch_row)
        fetch_batch_layout.setContentsMargins(0, 0, 0, 0)
        fetch_batch_layout.setSpacing(6)
        fetch_batch_layout.addWidget(self.archive_fetch_batch_mode_combo)
        fetch_batch_layout.addWidget(self.archive_fetch_batch_spin)
        fetch_batch_layout.addStretch(1)
        self.archive_fetch_batch_mode_combo.setMinimumWidth(220)
        self.archive_fetch_batch_mode_combo.setMaximumWidth(280)
        self.archive_fetch_batch_spin.setMaximumWidth(100)
        archive_list_row = _add_performance_row(
            archive_list_layout,
            archive_list_row,
            "Rows per update",
            fetch_batch_row,
            "Impact: lower = smoother UI. Higher = faster folder fill, but larger pauses.",
            max_control_width=400,
        )
        self.archive_durable_exports_checkbox = QCheckBox("Save each file to disk before finishing")
        self.archive_durable_exports_checkbox.setToolTip(
            "Browse Archives exports wait until every exported file is on disk before reporting success. Turning this off makes exports of many files much faster, but a power loss or system crash right after an export can leave some exported files empty or incomplete. Game archives are never written either way."
        )
        archive_list_row = _add_performance_row(
            archive_list_layout,
            archive_list_row,
            "Export safety",
            self.archive_durable_exports_checkbox,
            "Impact: off = much faster many-file exports; a crash right after exporting can damage those files.",
            max_control_width=360,
        )
        related_index_group, related_index_layout = _performance_group("Related-File Indexing")
        related_index_row = 0
        self.archive_sidecar_indexing_checkbox = QCheckBox("Enabled")
        self.archive_sidecar_indexing_checkbox.setToolTip(
            "Optional. Builds a whole-archive .pami/.pac_xml lookup for DDS reverse references and richer related-file lists. Selected .pam/.pac previews still parse direct sidecars when this is off."
        )
        related_index_row = _add_performance_row(
            related_index_layout,
            related_index_row,
            "Sidecar index",
            self.archive_sidecar_indexing_checkbox,
            "Impact: optional long first build. Needed for whole-archive DDS reverse-reference searches.",
            max_control_width=220,
        )
        self.archive_sidecar_worker_mode_combo = QComboBox()
        self.archive_sidecar_worker_mode_combo.addItem("Auto from preset (recommended)", 0)
        self.archive_sidecar_worker_mode_combo.addItem("Manual worker count", 1)
        self.archive_sidecar_worker_spin = QSpinBox()
        self.archive_sidecar_worker_spin.setRange(1, 16)
        self.archive_sidecar_worker_spin.setSingleStep(1)
        self.archive_sidecar_worker_spin.setToolTip(
            "Manual worker count for whole-archive .pami/.pac_xml indexing only. More workers can finish sooner, but can saturate CPU and storage."
        )
        worker_row = QWidget()
        worker_layout = QHBoxLayout(worker_row)
        worker_layout.setContentsMargins(0, 0, 0, 0)
        worker_layout.setSpacing(6)
        worker_layout.addWidget(self.archive_sidecar_worker_mode_combo, stretch=1)
        worker_layout.addWidget(self.archive_sidecar_worker_spin)
        worker_layout.addStretch(1)
        self.archive_sidecar_worker_mode_combo.setMinimumContentsLength(28)
        self.archive_sidecar_worker_mode_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.archive_sidecar_worker_mode_combo.setMinimumWidth(360)
        self.archive_sidecar_worker_mode_combo.setMaximumWidth(420)
        self.archive_sidecar_worker_spin.setMaximumWidth(64)
        related_index_row = _add_performance_row(
            related_index_layout,
            related_index_row,
            "Workers",
            worker_row,
            "Impact: Auto is safest. Too many manual workers can saturate CPU/storage.",
            max_control_width=492,
        )
        self.archive_maximum_indexing_priority_checkbox = QCheckBox("Enabled")
        self.archive_maximum_indexing_priority_checkbox.setToolTip(
            "Prewarms path lookup and item-name search caches and runs indexing at normal priority. This can finish cache work sooner but may make browsing less responsive until it finishes."
        )
        related_index_row = _add_performance_row(
            related_index_layout,
            related_index_row,
            "Cache warmup",
            self.archive_maximum_indexing_priority_checkbox,
            "Impact: searches get ready sooner, but UI can lag while caches warm.",
            max_control_width=220,
        )
        preview_cache_group, preview_cache_layout = _performance_group("Preview Caches")
        preview_cache_row = 0
        self.archive_preview_cache_limit_mode_combo = QComboBox()
        self.archive_preview_cache_limit_mode_combo.addItem("Low 24", 24)
        self.archive_preview_cache_limit_mode_combo.addItem("Balanced 64 (recommended)", 64)
        self.archive_preview_cache_limit_mode_combo.addItem("High 128", 128)
        self.archive_preview_cache_limit_mode_combo.addItem("Max 256", 256)
        self.archive_preview_cache_limit_mode_combo.addItem("Custom...", -1)
        self.archive_preview_cache_limit_mode_combo.setMinimumContentsLength(24)
        self.archive_preview_cache_limit_mode_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.archive_preview_cache_limit_mode_combo.setToolTip(
            "How many recently previewed entries Browse Archives remembers, so revisiting one skips the rebuild. Model previews now live in the resident renderer, so each remembered entry is a small reference to its disk package rather than the preview payload itself. Requires the Preview disk cache below; with that set to Off, nothing can be remembered."
        )
        self.archive_preview_cache_limit_spin = QSpinBox()
        self.archive_preview_cache_limit_spin.setRange(12, 256)
        self.archive_preview_cache_limit_spin.setSingleStep(4)
        self.archive_preview_cache_limit_spin.setValue(64)
        self.archive_preview_cache_limit_spin.setToolTip(
            "Custom entry count for the remembered-preview list."
        )
        preview_cache_limit_row = QWidget()
        preview_cache_limit_layout = QHBoxLayout(preview_cache_limit_row)
        preview_cache_limit_layout.setContentsMargins(0, 0, 0, 0)
        preview_cache_limit_layout.setSpacing(6)
        preview_cache_limit_layout.addWidget(self.archive_preview_cache_limit_mode_combo)
        preview_cache_limit_layout.addWidget(self.archive_preview_cache_limit_spin)
        preview_cache_limit_layout.addStretch(1)
        self.archive_preview_cache_limit_mode_combo.setMinimumWidth(260)
        self.archive_preview_cache_limit_mode_combo.setMaximumWidth(320)
        self.archive_preview_cache_limit_spin.setMaximumWidth(90)
        preview_cache_row = _add_performance_row(
            preview_cache_layout,
            preview_cache_row,
            "Remembered previews",
            preview_cache_limit_row,
            "Impact: higher = more previews skip a rebuild when you return to them. Needs the disk cache below.",
            max_control_width=430,
        )
        self.archive_native_preview_cache_mode_combo = QComboBox()
        self.archive_native_preview_cache_mode_combo.addItem("Off (least disk use)", "off")
        self.archive_native_preview_cache_mode_combo.addItem("Balanced (reuse exact previews)", "balanced")
        self.archive_native_preview_cache_mode_combo.addItem("Aggressive (larger disk budget)", "aggressive")
        self.archive_native_preview_cache_mode_combo.setMinimumContentsLength(36)
        self.archive_native_preview_cache_mode_combo.setMinimumWidth(360)
        self.archive_native_preview_cache_mode_combo.setMaximumWidth(460)
        self.archive_native_preview_cache_mode_combo.setToolTip(
            "Durable Preview .pac preview package cache on disk. Balanced keeps up to 512 MB of packages and 192 MB of decoded textures. Aggressive raises those to 2 GB and 512 MB, so previews you return to stay warm for longer. Off rebuilds every preview and clears what earlier modes wrote."
        )
        preview_cache_row = _add_performance_row(
            preview_cache_layout,
            preview_cache_row,
            "Preview disk cache",
            self.archive_native_preview_cache_mode_combo,
            "Impact: Balanced reuses exact previews. Aggressive keeps more of them on disk. Off makes every preview a rebuild.",
            max_control_width=460,
        )
        self.archive_quick_then_full_checkbox = QCheckBox("Show metadata first")
        self.archive_quick_then_full_checkbox.setToolTip(
            "Shows archive metadata and likely same-stem sidecars immediately, then replaces it with the full 3D preview when ready. This reduces the feeling of a blank/frozen preview pane; final preview quality is unchanged."
        )
        preview_cache_row = _add_performance_row(
            preview_cache_layout,
            preview_cache_row,
            "Preview feedback",
            self.archive_quick_then_full_checkbox,
            "Impact: less blank preview time. Final preview quality and exports unchanged.",
            max_control_width=260,
        )
        performance_grid.addWidget(archive_list_group)
        performance_grid.addWidget(related_index_group)
        performance_grid.addWidget(preview_cache_group)
        performance_content_layout.addWidget(workload_group)
        self.performance_advanced_section = CollapsibleSection("Advanced", expanded=False)
        self.performance_advanced_section.toggle_button.setToolTip(
            "Archive list loading, related-file indexing and preview caches. The preset above already sets good values."
        )
        self.performance_advanced_section.body_layout.setContentsMargins(0, 0, 0, 0)
        self.performance_advanced_section.body_layout.addWidget(performance_grid_widget)
        performance_content_layout.addWidget(self.performance_advanced_section)
        performance_host = QWidget()
        performance_host.setObjectName("SettingsPerformanceHost")
        performance_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        performance_host_layout = QHBoxLayout(performance_host)
        performance_host_layout.setContentsMargins(0, 0, 0, 0)
        performance_host_layout.setSpacing(0)
        performance_host_layout.addWidget(performance_content)
        self.archive_performance_page_layout.addWidget(performance_host)
        self.viewport_defaults_group = QGroupBox("3D Viewport Defaults")
        viewport_defaults_layout = QFormLayout(self.viewport_defaults_group)
        viewport_defaults_layout.setContentsMargins(8, 8, 8, 8)
        viewport_defaults_layout.setHorizontalSpacing(12)
        viewport_defaults_layout.setVerticalSpacing(6)
        self.d3d11_view_mode_combo = QComboBox()
        for mode in D3D11_PREVIEW_VIEW_MODES:
            self.d3d11_view_mode_combo.addItem(D3D11_PREVIEW_VIEW_MODE_LABELS.get(mode, mode), mode)
        viewport_defaults_layout.addRow("Display", self.d3d11_view_mode_combo)
        self.preview_lighting_preset_combo = QComboBox()
        self.preview_lighting_preset_combo.addItem("Neutral studio", userData="neutral_studio")
        self.preview_lighting_preset_combo.addItem("Showcase", userData="showcase")
        self.preview_lighting_preset_combo.addItem("Dark", userData="dark")
        self.preview_lighting_preset_combo.addItem("Studio (fixed lights)", userData="studio_fixed")
        viewport_defaults_layout.addRow("Lighting preset", self.preview_lighting_preset_combo)
        self.preview_shadows_checkbox = QCheckBox("Shadows")
        self.preview_ambient_occlusion_checkbox = QCheckBox("Ambient occlusion")
        self.preview_ground_visible_checkbox = QCheckBox("Ground")
        self.preview_ground_grid_visible_checkbox = QCheckBox("Ground grid")
        viewport_defaults_layout.addRow("", self.preview_shadows_checkbox)
        viewport_defaults_layout.addRow("", self.preview_ambient_occlusion_checkbox)
        viewport_defaults_layout.addRow("", self.preview_ground_visible_checkbox)
        viewport_defaults_layout.addRow("", self.preview_ground_grid_visible_checkbox)
        self.open_preview_settings_button = QPushButton("Preview Settings...")
        self.reset_model_preview_settings_button = QPushButton("Reset Preview Settings")
        self.reset_model_preview_settings_button.setToolTip(
            "Restore all 3D preview graphics and control settings to their default values."
        )
        viewport_buttons_row = QHBoxLayout()
        viewport_buttons_row.setContentsMargins(0, 0, 0, 0)
        viewport_buttons_row.setSpacing(6)
        viewport_buttons_row.addWidget(self.open_preview_settings_button)
        viewport_buttons_row.addWidget(self.reset_model_preview_settings_button)
        viewport_buttons_row.addStretch(1)
        viewport_buttons_widget = QWidget()
        viewport_buttons_widget.setLayout(viewport_buttons_row)
        viewport_defaults_layout.addRow("", viewport_buttons_widget)
        self.viewport_defaults_group.setToolTip(
            "Global defaults applied when any 3D viewport opens. Changes in the Mesh Editor Viewport panel stay local to that session and do not overwrite these defaults."
        )
        _even_form(viewport_defaults_layout)
        self.appearance_page_layout.addWidget(self.viewport_defaults_group)

        preview_group = QGroupBox("3D Preview / Graphics")
        preview_layout = QFormLayout(preview_group)
        preview_layout.setContentsMargins(8, 8, 8, 8)
        preview_layout.setHorizontalSpacing(12)
        preview_layout.setVerticalSpacing(6)
        self.model_preview_use_textures_checkbox = QCheckBox("Load textures automatically after geometry")
        self.model_preview_high_quality_checkbox = QCheckBox("Use support-map preview shading by default")
        preview_layout.addRow("", self.model_preview_use_textures_checkbox)
        preview_layout.addRow("", self.model_preview_high_quality_checkbox)
        self.visible_texture_mode_combo = QComboBox()
        for mode in MODEL_PREVIEW_VISIBLE_TEXTURE_MODES:
            self.visible_texture_mode_combo.addItem(MODEL_PREVIEW_VISIBLE_TEXTURE_MODE_LABELS.get(mode, mode), mode)
        self.visible_texture_mode_combo.setToolTip(
            "Controls whether the preview prefers mesh-derived base textures or lets sidecar-visible layered textures replace them."
        )
        self.render_diagnostic_mode_combo = QComboBox()
        for mode in MODEL_PREVIEW_RENDER_DIAGNOSTIC_MODES:
            self.render_diagnostic_mode_combo.addItem(MODEL_PREVIEW_RENDER_DIAGNOSTIC_MODE_LABELS.get(mode, mode), mode)
        self.d3d11_normal_y_mode_combo = QComboBox()
        for mode in D3D11_NORMAL_Y_MODES:
            self.d3d11_normal_y_mode_combo.addItem(D3D11_NORMAL_Y_MODE_LABELS.get(mode, mode), mode)
        preview_layout.addRow("Preview normal Y", self.d3d11_normal_y_mode_combo)
        self.d3d11_texture_address_mode_combo = QComboBox()
        for mode in D3D11_TEXTURE_ADDRESS_MODES:
            self.d3d11_texture_address_mode_combo.addItem(D3D11_TEXTURE_ADDRESS_MODE_LABELS.get(mode, mode), mode)
        preview_layout.addRow("Preview texture address", self.d3d11_texture_address_mode_combo)
        self.alpha_handling_combo = QComboBox()
        for mode in MODEL_PREVIEW_ALPHA_HANDLING_MODES:
            self.alpha_handling_combo.addItem(MODEL_PREVIEW_ALPHA_HANDLING_LABELS.get(mode, mode), mode)
        self.texture_probe_source_combo = QComboBox()
        for source in MODEL_PREVIEW_TEXTURE_PROBE_SOURCES:
            self.texture_probe_source_combo.addItem(MODEL_PREVIEW_TEXTURE_PROBE_SOURCE_LABELS.get(source, source), source)
        self.sampler_probe_combo = QComboBox()
        for mode in MODEL_PREVIEW_SAMPLER_PROBE_MODES:
            self.sampler_probe_combo.addItem(MODEL_PREVIEW_SAMPLER_PROBE_LABELS.get(mode, mode), mode)
        self.diffuse_swizzle_combo = QComboBox()
        for mode in MODEL_PREVIEW_DIFFUSE_SWIZZLE_MODES:
            self.diffuse_swizzle_combo.addItem(MODEL_PREVIEW_DIFFUSE_SWIZZLE_LABELS.get(mode, mode), mode)
        self.disable_tint_checkbox = QCheckBox("Disable base tint")
        self.disable_brightness_checkbox = QCheckBox("Disable brightness")
        self.disable_uv_scale_checkbox = QCheckBox("Disable UV scale")
        self.force_nearest_no_mipmaps_checkbox = QCheckBox("Force nearest filtering / no mipmaps")
        self.disable_normal_map_checkbox = QCheckBox("Ignore normal map")
        self.disable_material_map_checkbox = QCheckBox("Ignore material map")
        self.disable_height_map_checkbox = QCheckBox("Ignore height map")
        self.disable_all_support_maps_checkbox = QCheckBox("Ignore support maps")
        self.disable_lighting_checkbox = QCheckBox("Disable lighting")
        self.disable_depth_test_checkbox = QCheckBox("Disable depth test")
        self.show_texture_debug_strip_checkbox = QCheckBox("Show texture debug strip")
        self.d3d11_cull_back_faces_checkbox = QCheckBox("Preview cull back faces")
        for checkbox in (
            self.disable_tint_checkbox,
            self.disable_brightness_checkbox,
            self.disable_uv_scale_checkbox,
            self.force_nearest_no_mipmaps_checkbox,
            self.disable_normal_map_checkbox,
            self.disable_material_map_checkbox,
            self.disable_height_map_checkbox,
            self.disable_all_support_maps_checkbox,
            self.disable_lighting_checkbox,
            self.disable_depth_test_checkbox,
            self.show_texture_debug_strip_checkbox,
            self.d3d11_cull_back_faces_checkbox,
        ):
            preview_layout.addRow("", checkbox)
        self.solo_batch_spin = QSpinBox()
        self.solo_batch_spin.setRange(-1, 4096)
        preview_layout.addRow("Solo batch index", self.solo_batch_spin)
        self.preview_texture_max_dimension_spin = self._create_int_spin(
            minimum=int(MODEL_PREVIEW_RENDER_LIMITS["preview_texture_max_dimension"][0]),
            maximum=int(MODEL_PREVIEW_RENDER_LIMITS["preview_texture_max_dimension"][1]),
            step=512,
            suffix=" px",
        )
        self.preview_texture_max_dimension_spin.setToolTip(
            "Maximum DDS preview image size used for 3D model texture preview generation. Higher values preserve more source detail but increase cache size, VRAM use, and upload time."
        )
        preview_layout.addRow("Preview texture max size", self.preview_texture_max_dimension_spin)
        self.low_quality_texture_max_dimension_spin = self._create_int_spin(
            minimum=int(MODEL_PREVIEW_RENDER_LIMITS["low_quality_texture_max_dimension"][0]),
            maximum=int(MODEL_PREVIEW_RENDER_LIMITS["low_quality_texture_max_dimension"][1]),
            step=128,
            suffix=" px",
        )
        self.low_quality_texture_max_dimension_spin.setToolTip(
            "Texture size cap used when High-quality is off."
        )
        preview_layout.addRow("Low-quality texture size", self.low_quality_texture_max_dimension_spin)
        self.max_anisotropy_spin = self._create_int_spin(
            minimum=int(MODEL_PREVIEW_RENDER_LIMITS["max_anisotropy"][0]),
            maximum=int(MODEL_PREVIEW_RENDER_LIMITS["max_anisotropy"][1]),
            step=1,
            suffix="x",
        )
        self.max_anisotropy_spin.setToolTip(
            "Higher anisotropy can improve texture sharpness at grazing angles, but increases GPU work."
        )
        preview_layout.addRow("Anisotropy", self.max_anisotropy_spin)
        self.orbit_sensitivity_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["orbit_sensitivity"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["orbit_sensitivity"][1],
            step=0.01,
            decimals=2,
        )
        preview_layout.addRow("Orbit sensitivity", self.orbit_sensitivity_spin)
        self.pan_sensitivity_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["pan_sensitivity"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["pan_sensitivity"][1],
            step=0.05,
            decimals=2,
        )
        preview_layout.addRow("Pan sensitivity", self.pan_sensitivity_spin)
        invert_controls = QWidget()
        invert_controls_layout = QVBoxLayout(invert_controls)
        invert_controls_layout.setContentsMargins(0, 0, 0, 0)
        invert_controls_layout.setSpacing(6)
        invert_row_one = QHBoxLayout()
        invert_row_one.setContentsMargins(0, 0, 0, 0)
        invert_row_one.setSpacing(6)
        self.invert_orbit_x_checkbox = QCheckBox("Invert orbit X")
        self.invert_orbit_y_checkbox = QCheckBox("Invert orbit Y")
        invert_row_one.addWidget(self.invert_orbit_x_checkbox)
        invert_row_one.addWidget(self.invert_orbit_y_checkbox)
        invert_row_one.addStretch(1)
        invert_controls_layout.addLayout(invert_row_one)
        invert_row_two = QHBoxLayout()
        invert_row_two.setContentsMargins(0, 0, 0, 0)
        invert_row_two.setSpacing(6)
        self.invert_pan_x_checkbox = QCheckBox("Invert pan X")
        self.invert_pan_y_checkbox = QCheckBox("Invert pan Y")
        invert_row_two.addWidget(self.invert_pan_x_checkbox)
        invert_row_two.addWidget(self.invert_pan_y_checkbox)
        invert_row_two.addStretch(1)
        invert_controls_layout.addLayout(invert_row_two)
        preview_layout.addRow("Control inversion", invert_controls)
        preview_hint = QLabel(
            "These values control default 3D preview quality and interaction. Larger texture sizes can improve detail but also increase cache rebuild time and GPU memory use."
        )
        preview_hint.setWordWrap(True)
        preview_hint.setObjectName("HintLabel")
        preview_layout.addRow("", preview_hint)
        preview_group.hide()
        self.appearance_page_layout.addWidget(preview_group)

        shading_group = QGroupBox("Advanced Preview Shading")
        shading_layout = QFormLayout(shading_group)
        shading_layout.setContentsMargins(8, 8, 8, 8)
        shading_layout.setHorizontalSpacing(12)
        shading_layout.setVerticalSpacing(6)
        self.ambient_strength_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["ambient_strength"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["ambient_strength"][1],
            step=0.02,
            decimals=2,
        )
        shading_layout.addRow("Ambient strength", self.ambient_strength_spin)
        self.diffuse_wrap_bias_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["diffuse_wrap_bias"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["diffuse_wrap_bias"][1],
            step=0.02,
            decimals=2,
        )
        shading_layout.addRow("Wrap-light bias", self.diffuse_wrap_bias_spin)
        self.diffuse_light_scale_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["diffuse_light_scale"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["diffuse_light_scale"][1],
            step=0.02,
            decimals=2,
        )
        shading_layout.addRow("Diffuse light scale", self.diffuse_light_scale_spin)
        self.d3d11_mip_lod_bias_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_mip_lod_bias"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_mip_lod_bias"][1],
            step=0.05,
            decimals=2,
        )
        shading_layout.addRow("Preview mip LOD bias", self.d3d11_mip_lod_bias_spin)
        self.d3d11_light_azimuth_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_light_azimuth_degrees"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_light_azimuth_degrees"][1],
            step=5.0,
            decimals=0,
            suffix=" deg",
        )
        shading_layout.addRow("Preview light azimuth", self.d3d11_light_azimuth_spin)
        self.d3d11_light_elevation_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_light_elevation_degrees"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_light_elevation_degrees"][1],
            step=5.0,
            decimals=0,
            suffix=" deg",
        )
        shading_layout.addRow("Preview light elevation", self.d3d11_light_elevation_spin)
        self.normal_strength_cap_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["normal_strength_cap"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["normal_strength_cap"][1],
            step=0.01,
            decimals=2,
        )
        shading_layout.addRow("Normal-map strength cap", self.normal_strength_cap_spin)
        self.normal_strength_floor_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["normal_strength_floor"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["normal_strength_floor"][1],
            step=0.01,
            decimals=2,
        )
        shading_layout.addRow("Normal-map minimum", self.normal_strength_floor_spin)
        self.height_effect_max_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["height_effect_max"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["height_effect_max"][1],
            step=0.01,
            decimals=2,
        )
        shading_layout.addRow("Height effect max", self.height_effect_max_spin)
        self.cavity_clamp_min_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["cavity_clamp_min"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["cavity_clamp_min"][1],
            step=0.01,
            decimals=2,
        )
        shading_layout.addRow("Cavity clamp min", self.cavity_clamp_min_spin)
        self.cavity_clamp_max_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["cavity_clamp_max"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["cavity_clamp_max"][1],
            step=0.01,
            decimals=2,
        )
        shading_layout.addRow("Cavity clamp max", self.cavity_clamp_max_spin)
        self.specular_base_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["specular_base"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["specular_base"][1],
            step=0.005,
            decimals=3,
        )
        shading_layout.addRow("Specular base", self.specular_base_spin)
        self.specular_min_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["specular_min"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["specular_min"][1],
            step=0.005,
            decimals=3,
        )
        shading_layout.addRow("Specular min", self.specular_min_spin)
        self.specular_max_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["specular_max"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["specular_max"][1],
            step=0.005,
            decimals=3,
        )
        shading_layout.addRow("Specular max", self.specular_max_spin)
        self.shininess_base_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["shininess_base"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["shininess_base"][1],
            step=1.0,
            decimals=1,
        )
        shading_layout.addRow("Shininess base", self.shininess_base_spin)
        self.shininess_min_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["shininess_min"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["shininess_min"][1],
            step=1.0,
            decimals=1,
        )
        shading_layout.addRow("Shininess min", self.shininess_min_spin)
        self.shininess_max_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["shininess_max"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["shininess_max"][1],
            step=1.0,
            decimals=1,
        )
        shading_layout.addRow("Shininess max", self.shininess_max_spin)
        self.height_shininess_boost_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["height_shininess_boost"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["height_shininess_boost"][1],
            step=1.0,
            decimals=1,
        )
        shading_layout.addRow("Height shininess boost", self.height_shininess_boost_spin)
        self.d3d11_ao_strength_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_ao_strength"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_ao_strength"][1],
            step=0.05,
            decimals=2,
        )
        shading_layout.addRow("Preview AO strength", self.d3d11_ao_strength_spin)
        self.d3d11_roughness_bias_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_roughness_bias"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_roughness_bias"][1],
            step=0.02,
            decimals=2,
        )
        shading_layout.addRow("Preview roughness bias", self.d3d11_roughness_bias_spin)
        self.d3d11_metalness_scale_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_metalness_scale"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_metalness_scale"][1],
            step=0.05,
            decimals=2,
        )
        shading_layout.addRow("Preview metalness scale", self.d3d11_metalness_scale_spin)
        self.d3d11_environment_strength_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_environment_strength"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_environment_strength"][1],
            step=0.05,
            decimals=2,
        )
        shading_layout.addRow("Preview environment strength", self.d3d11_environment_strength_spin)
        self.d3d11_emissive_gain_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_emissive_gain"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_emissive_gain"][1],
            step=0.05,
            decimals=2,
        )
        shading_layout.addRow("Preview emissive gain", self.d3d11_emissive_gain_spin)
        self.d3d11_tone_exposure_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_tone_exposure"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_tone_exposure"][1],
            step=0.02,
            decimals=2,
        )
        shading_layout.addRow("Preview tone exposure", self.d3d11_tone_exposure_spin)
        self.d3d11_tone_contrast_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_tone_contrast"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_tone_contrast"][1],
            step=0.02,
            decimals=2,
        )
        shading_layout.addRow("Preview tone contrast", self.d3d11_tone_contrast_spin)
        self.d3d11_tone_gamma_spin = self._create_float_spin(
            minimum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_tone_gamma"][0],
            maximum=MODEL_PREVIEW_RENDER_LIMITS["d3d11_tone_gamma"][1],
            step=0.02,
            decimals=2,
        )
        shading_layout.addRow("Preview tone gamma", self.d3d11_tone_gamma_spin)
        shading_hint = QLabel(
            "Changes apply to 3D archive previews. The ranges are intentionally capped to keep the preview usable and avoid values that are likely to look broken or exceed practical GPU limits."
        )
        shading_hint.setWordWrap(True)
        shading_hint.setObjectName("HintLabel")
        shading_layout.addRow("", shading_hint)
        shading_group.hide()
        self.appearance_page_layout.addWidget(shading_group)

        safety_group = QGroupBox("Safety")
        safety_layout = QVBoxLayout(safety_group)
        safety_layout.setContentsMargins(8, 8, 8, 8)
        safety_layout.setSpacing(6)
        self.confirm_workflow_cleanup_checkbox = QCheckBox("Confirm clearing PNG / DDS output folders before Start")
        self.confirm_archive_cleanup_checkbox = QCheckBox("Confirm clearing archive extraction target")
        self.capture_crash_details_checkbox = QCheckBox(
            "Include extra local context in diagnostic reports"
        )
        self.capture_crash_details_checkbox.setToolTip(
            "Fatal startup, crash, and hang reports are always written locally. Enable this to also save additional context for recoverable preview/worker errors."
        )
        self.verbose_archive_logs_checkbox = QCheckBox("Show verbose Browse Archives logs")
        self.verbose_archive_logs_checkbox.setToolTip(
            "Shows timing, cache, and worker diagnostics in the Archive Scan Log. Leave this off for cleaner day-to-day browsing."
        )
        safety_layout.addWidget(self.confirm_workflow_cleanup_checkbox)
        safety_layout.addWidget(self.confirm_archive_cleanup_checkbox)
        safety_layout.addWidget(self.capture_crash_details_checkbox)
        safety_layout.addWidget(self.verbose_archive_logs_checkbox)
        steps, mib = mesh_history_limits()
        self.history_limits_label = QLabel(
            f"Mesh Editor drafts keep up to {steps} undo steps and {mib} MiB each after CDMW closes."
        )
        self.history_limits_label.setToolTip(
            "Edits that were not finished are kept until you finish or discard them; they use at most half of that "
            "space, and the three newest steps always stay. A mesh opened from disk keeps its history only while it is open."
        )
        self.document_budget_label = QLabel("The Mesh Editor keeps the 3D view of up to 4 open documents.")
        self.document_budget_label.setToolTip(
            "When you open more, the one shown longest ago is parked: its view closes, and it opens again with its "
            "edits and history when you show it."
        )
        for limits_label in (self.history_limits_label, self.document_budget_label):
            limits_label.setWordWrap(True)
            limits_label.setObjectName("HintLabel")
            safety_layout.addWidget(limits_label)
        self.safety_page_layout.addWidget(safety_group)

        profile_group = QGroupBox("Profile")
        profile_group.setToolTip(
            "These preferences are stored in the local config beside the EXE and apply across sessions."
        )
        profile_layout = QHBoxLayout(profile_group)
        profile_layout.setContentsMargins(8, 8, 8, 8)
        profile_layout.setSpacing(6)
        self.export_profile_button = QPushButton("Export Profile...")
        self.import_profile_button = QPushButton("Import Profile...")
        profile_layout.addWidget(self.export_profile_button)
        profile_layout.addWidget(self.import_profile_button)
        profile_layout.addStretch(1)
        self.general_page_layout.addWidget(profile_group)

        asset_authoring_group = QGroupBox("Asset Authoring Components")
        asset_authoring_layout = QVBoxLayout(asset_authoring_group)
        asset_authoring_layout.setContentsMargins(8, 8, 8, 8)
        asset_authoring_layout.setSpacing(6)
        asset_authoring_group.setToolTip(
            "Bundled authoring components are detected here. Missing components do not block startup or package output."
        )
        self.asset_authoring_helper_status_label = QLabel("Helper status loads when Setup is shown.")
        self.asset_authoring_helper_status_label.setWordWrap(True)
        self.asset_authoring_helper_status_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.asset_authoring_helper_refresh_button = QPushButton("Refresh Helper Versions")
        self.asset_authoring_helper_refresh_button.setToolTip(
            "Runs helper --version commands in the background and updates this status panel."
        )
        asset_authoring_button_row = QHBoxLayout()
        asset_authoring_button_row.setContentsMargins(0, 0, 0, 0)
        asset_authoring_button_row.addWidget(self.asset_authoring_helper_refresh_button)
        asset_authoring_button_row.addStretch(1)
        asset_authoring_button_widget = QWidget()
        asset_authoring_button_widget.setLayout(asset_authoring_button_row)
        asset_authoring_layout.addWidget(self.asset_authoring_helper_status_label)
        asset_authoring_layout.addWidget(asset_authoring_button_widget)
        self.setup_page_layout.addWidget(asset_authoring_group)

        blender_bridge_group = QGroupBox("Blender and Blender Bridge (Experimental)")
        blender_bridge_layout = QVBoxLayout(blender_bridge_group)
        blender_bridge_layout.setContentsMargins(8, 8, 8, 8)
        blender_bridge_layout.setSpacing(6)
        blender_bridge_group.setToolTip(
            "Choose your Blender executable and install the bundled CDMW Bridge extension so Edit in Blender works from Mesh Editor and Clip Editor."
        )
        self.blender_executable_path_label = QLabel("")
        self.blender_executable_path_label.setWordWrap(True)
        self.blender_executable_path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.blender_bridge_status_label = QLabel("")
        self.blender_bridge_status_label.setWordWrap(True)
        self.blender_bridge_status_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.choose_blender_button = QPushButton("Choose Blender...")
        self.install_blender_bridge_button = QPushButton("Install / Update Bridge in Blender")
        blender_button_row = QHBoxLayout()
        blender_button_row.setContentsMargins(0, 0, 0, 0)
        blender_button_row.setSpacing(6)
        blender_button_row.addWidget(self.choose_blender_button)
        blender_button_row.addWidget(self.install_blender_bridge_button)
        blender_button_row.addStretch(1)
        blender_button_widget = QWidget()
        blender_button_widget.setLayout(blender_button_row)
        blender_bridge_layout.addWidget(self.blender_executable_path_label)
        blender_bridge_layout.addWidget(self.blender_bridge_status_label)
        blender_bridge_layout.addWidget(blender_button_widget)
        self.setup_page_layout.addWidget(blender_bridge_group)
        self.section_nav_list.currentRowChanged.connect(self._handle_settings_section_changed)

        for key, page_layout in self._settings_section_layouts.items():
            if key not in self._full_height_settings_pages:
                page_layout.addStretch(1)

        self.theme_combo.currentIndexChanged.connect(self._handle_appearance_changed)
        self._connect_compact_workspace_settings()
        self.language_combo.currentIndexChanged.connect(self._handle_language_changed)
        self.export_language_button.clicked.connect(self.export_language_requested.emit)
        self.import_language_button.clicked.connect(self.import_language_requested.emit)
        self.export_profile_button.clicked.connect(self.export_profile_requested.emit)
        self.import_profile_button.clicked.connect(self.import_profile_requested.emit)
        self.open_preview_settings_button.clicked.connect(self.preview_settings_requested.emit)
        self.ui_font_family_combo.currentIndexChanged.connect(self._handle_appearance_changed)
        self.density_combo.currentIndexChanged.connect(self._handle_appearance_changed)
        self.ui_font_size_spin.valueChanged.connect(self._handle_appearance_changed)
        self.data_font_size_spin.valueChanged.connect(self._handle_appearance_changed)
        self.log_font_family_combo.currentIndexChanged.connect(self._handle_appearance_changed)
        self.log_font_size_spin.valueChanged.connect(self._handle_appearance_changed)
        self.log_font_bold_checkbox.toggled.connect(self._handle_appearance_changed)
        self.log_text_style_combo.currentIndexChanged.connect(self._handle_appearance_changed)
        self.log_color_scheme_combo.currentIndexChanged.connect(self._handle_appearance_changed)
        self.preview_color_scheme_combo.currentIndexChanged.connect(self._handle_appearance_changed)
        for checkbox in (
            self.auto_load_archive_checkbox,
            self.prefer_cache_checkbox,
            self.restore_last_tab_checkbox,
            self.remember_splitters_checkbox,
            self.confirm_workflow_cleanup_checkbox,
            self.confirm_archive_cleanup_checkbox,
            self.capture_crash_details_checkbox,
            self.verbose_archive_logs_checkbox,
        ):
            checkbox.toggled.connect(self.schedule_settings_save)
        self.archive_resource_profile_combo.currentIndexChanged.connect(self._handle_archive_performance_changed)
        self.archive_fetch_batch_mode_combo.currentIndexChanged.connect(self._handle_archive_performance_changed)
        self.archive_fetch_batch_spin.valueChanged.connect(self._handle_archive_performance_changed)
        self.archive_native_acceleration_checkbox.toggled.connect(self._handle_archive_performance_changed)
        self.archive_sidecar_indexing_checkbox.toggled.connect(self._handle_archive_performance_changed)
        self.archive_sidecar_worker_mode_combo.currentIndexChanged.connect(self._handle_archive_performance_changed)
        self.archive_sidecar_worker_spin.valueChanged.connect(self._handle_archive_performance_changed)
        self.archive_preview_cache_limit_mode_combo.currentIndexChanged.connect(self._handle_archive_performance_changed)
        self.archive_preview_cache_limit_spin.valueChanged.connect(self._handle_archive_performance_changed)
        self.archive_native_preview_cache_mode_combo.currentIndexChanged.connect(self._handle_archive_performance_changed)
        self.archive_quick_then_full_checkbox.toggled.connect(self._handle_archive_performance_changed)
        self.archive_durable_exports_checkbox.toggled.connect(self._handle_archive_performance_changed)
        self.mesh_export_texture_limit_combo.currentIndexChanged.connect(self.schedule_settings_save)
        self.archive_maximum_indexing_priority_checkbox.toggled.connect(self._handle_archive_performance_changed)
        for widget in self._model_preview_setting_widgets():
            if isinstance(widget, QCheckBox):
                widget.toggled.connect(self._handle_model_preview_changed)
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._handle_model_preview_changed)
            elif isinstance(widget, QSpinBox):
                widget.valueChanged.connect(self._handle_model_preview_changed)
            elif isinstance(widget, QDoubleSpinBox):
                widget.valueChanged.connect(self._handle_model_preview_changed)
        self.reset_model_preview_settings_button.clicked.connect(self._reset_model_preview_settings)
        self.asset_authoring_helper_refresh_button.clicked.connect(self._start_asset_authoring_helper_version_refresh)
        self.choose_blender_button.clicked.connect(self._choose_blender_executable)
        self.install_blender_bridge_button.clicked.connect(self._start_blender_bridge_install)

        self._load_settings(theme_key)
        self.refresh_blender_bridge_setup()
        self.sync_archive_performance_controls()
        self._apply_section_nav_style()
        self._settings_ready = True

    def _build_settings_navigation(self, root_layout: QVBoxLayout) -> None:
        """Construct the left navigation and the five persistent Settings pages."""
        settings_workspace = QWidget()
        settings_workspace_layout = QHBoxLayout(settings_workspace)
        settings_workspace_layout.setContentsMargins(0, 0, 0, 0)
        settings_workspace_layout.setSpacing(PANEL_GAP)
        root_layout.addWidget(settings_workspace, stretch=1)

        self.section_nav_panel = QWidget()
        self.section_nav_panel.setObjectName("SettingsSectionNavPanel")
        self.section_nav_panel.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        section_nav_layout = QVBoxLayout(self.section_nav_panel)
        section_nav_layout.setSpacing(0)
        panel(self.section_nav_panel)

        self.section_nav_list = QListWidget()
        self.section_nav_list.setObjectName("SettingsSectionNav")
        self.section_nav_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.section_nav_list.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.section_nav_list.setAlternatingRowColors(False)
        self.section_nav_list.setSpacing(0)
        self.section_nav_list.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        section_nav_layout.addWidget(self.section_nav_list, 0, Qt.AlignTop)
        settings_workspace_layout.addWidget(self.section_nav_panel)

        self.section_stack = QStackedWidget()
        settings_workspace_layout.addWidget(self.section_stack, stretch=1)
        self._settings_section_layouts: dict[str, QVBoxLayout] = {}
        #: Pages whose last widget takes the page's height instead of sitting above a stretch.
        self._full_height_settings_pages: set[str] = set()

        def _add_settings_page(key: str, title: str, summary_text: str) -> QVBoxLayout:
            item = QListWidgetItem(title)
            item.setData(Qt.UserRole, key)
            item.setSizeHint(QSize(0, 28))
            self.section_nav_list.addItem(item)

            scroll_area = QScrollArea()
            scroll_area.setWidgetResizable(True)
            scroll_area.setFrameShape(QFrame.NoFrame)
            content = QWidget()
            content.setMaximumWidth(PAGE_MAX_WIDTH if key != "performance" else PERFORMANCE_MAX_WIDTH)
            scroll_area.setWidget(content)
            layout = QVBoxLayout(content)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(PANEL_GAP)
            layout.setAlignment(Qt.AlignTop)
            page_title = QLabel(title)
            page_title.setObjectName("SectionHeader")
            page_title.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
            page_title.setToolTip(summary_text)
            item.setToolTip(summary_text)
            layout.addWidget(page_title)
            page_title.hide()  # The chosen row beside the page names it.
            self.section_stack.addWidget(scroll_area)
            self._settings_section_layouts[key] = layout
            return layout

        # The game folder comes first: nothing else in CDMW works without it.
        self.paths_page_layout = _add_settings_page(
            "paths",
            "Paths",
            "The game folder, the workspace folder, texture folders, ignored folders and mods mounted in DMM.",
        )
        self.setup_page_layout = _add_settings_page(
            "setup",
            "Setup",
            "Workspace folders, external tools, Blender and the bundled authoring components.",
        )
        self.general_page_layout = _add_settings_page(
            "general",
            "General",
            "Launch behavior, cleanup safeguards, diagnostics, and profile tools.",
        )
        # Compatibility aliases for callers that still address the former pages.
        self.startup_page_layout = self.general_page_layout
        self.safety_page_layout = self.general_page_layout
        self.archive_performance_page_layout = _add_settings_page(
            "performance",
            "Performance",
            "Controls startup/cache work, archive list responsiveness, optional related-file indexing, and preview cache memory/disk use.",
        )
        self.appearance_page_layout = _add_settings_page(
            "appearance",
            "Appearance",
            "Theme, language, fonts, preview colors, and 3D graphics defaults.",
        )
        self.shortcuts_page_layout = _add_settings_page(
            "shortcuts",
            "Shortcuts",
            "Keys for every command, in every tool. Search, change, unbind or reset them; a key used twice is named.",
        )
        self.ai_connections_page_layout = _add_settings_page(
            "ai_connections",
            "AI connections",
            "Let AI apps on this computer use CDMW's tools, and choose what they may do without asking.",
        )
        from cdmw.ui.ai_connections.settings_section import AiConnectionsSettingsSection

        self.ai_connections_section = AiConnectionsSettingsSection(self.settings)
        self.ai_connections_page_layout.addWidget(self.ai_connections_section)
        from cdmw.ui.commands.registry import command_registry
        from cdmw.ui.commands.shortcuts_page import ShortcutsPage

        registry = command_registry()
        if registry is not None:
            self.shortcuts_page = ShortcutsPage(registry, self.settings)
            # The table fills the page: no top alignment and no stretch below it.
            self.shortcuts_page_layout.setAlignment(Qt.AlignmentFlag(0))
            self.shortcuts_page_layout.addWidget(self.shortcuts_page, 1)
            self._full_height_settings_pages.add("shortcuts")
        self.section_nav_list.currentRowChanged.connect(self.section_stack.setCurrentIndex)
        self.section_nav_list.setCurrentRow(0)

    def _apply_section_nav_style(self) -> None:
        nav_font_size = self.current_ui_font_size()
        nav_font = QFont(self.section_nav_list.font())
        nav_font.setFamily(self.current_ui_font_family())
        nav_font.setPointSize(nav_font_size)
        self.section_nav_list.setFont(nav_font)
        nav_metrics = QFontMetrics(nav_font)
        row_height = max(28, nav_metrics.height() + 14)
        widest_label = max(
            (
                nav_metrics.horizontalAdvance(self.section_nav_list.item(row).text())
                for row in range(self.section_nav_list.count())
                if self.section_nav_list.item(row) is not None
            ),
            default=0,
        )
        nav_width = max(150, min(220, widest_label + 42))
        nav_height = (
            2
            + (self.section_nav_list.count() * row_height)
            + (max(0, self.section_nav_list.count() - 1) * self.section_nav_list.spacing())
        )
        self.section_nav_panel.setFixedWidth(nav_width)
        self.section_nav_list.setFixedWidth(nav_width - 2 * PANEL_PADDING)
        self.section_nav_list.setFixedHeight(nav_height)
        for row in range(self.section_nav_list.count()):
            item = self.section_nav_list.item(row)
            if item is not None:
                item.setSizeHint(QSize(0, row_height))

    def add_setup_paths_sections(self, setup_section: QWidget, paths_section: QWidget) -> None:
        """Place app setup and path controls at the top of Settings without duplicating state."""
        self._show_section_as_page_content(setup_section)
        self.setup_page_layout.insertWidget(1, setup_section)
        self.paths_page_layout.insertWidget(2, panel(paths_section, padding=4))

    def add_archive_locations_section(self, archive_locations_section: QWidget) -> None:
        """Open the Paths page on the game folder, always in view."""
        self._show_section_as_page_content(archive_locations_section)
        self.paths_page_layout.insertWidget(1, archive_locations_section)

    @staticmethod
    def _show_section_as_page_content(section: QWidget) -> None:
        """Show a shared fold as part of its page: always open, no fold of its own."""
        if hasattr(section, "set_expanded"):
            section.set_expanded(True)
        toggle_button = getattr(section, "toggle_button", None)
        if toggle_button is not None:
            toggle_button.setVisible(False)
        body_layout = getattr(section, "body_layout", None)
        if body_layout is not None:
            body_layout.setContentsMargins(0, 0, 0, 0)

    def show_settings_section(self, key: str) -> None:
        target = str(key or "").strip()
        target = {"startup": "general", "safety": "general"}.get(target, target)
        for row in range(self.section_nav_list.count()):
            item = self.section_nav_list.item(row)
            if item is not None and str(item.data(Qt.UserRole) or "") == target:
                self.section_nav_list.setCurrentRow(row)
                return


    def _create_int_spin(self, *, minimum: int, maximum: int, step: int, suffix: str = "") -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(int(minimum), int(maximum))
        spin.setSingleStep(max(1, int(step)))
        spin.setKeyboardTracking(False)
        spin.setAccelerated(True)
        if suffix:
            spin.setSuffix(suffix)
        return spin

    def _populate_language_combo(self, language_options: Optional[tuple[tuple[str, str], ...]] = None) -> None:
        current_code = self.current_language_code() if hasattr(self, "language_combo") else "en"
        options = language_options or tuple(
            (spec.code, spec.display_name)
            for spec in BUILTIN_LANGUAGE_SPECS
        )
        self.language_combo.blockSignals(True)
        self.language_combo.clear()
        for code, name in options:
            self.language_combo.addItem(str(name), str(code))
        index = self.language_combo.findData(current_code)
        if index < 0:
            index = self.language_combo.findData("en")
        self.language_combo.setCurrentIndex(max(0, index))
        self.language_combo.blockSignals(False)

    def set_language_options(
        self,
        language_options: tuple[tuple[str, str], ...],
        *,
        current_code: str = "",
    ) -> None:
        self._populate_language_combo(language_options)
        if current_code:
            self.set_language_selection(current_code)

    def _create_float_spin(
        self,
        *,
        minimum: float,
        maximum: float,
        step: float,
        decimals: int,
        suffix: str = "",
    ) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(float(minimum), float(maximum))
        spin.setSingleStep(float(step))
        spin.setDecimals(int(decimals))
        spin.setKeyboardTracking(False)
        spin.setAccelerated(True)
        if suffix:
            spin.setSuffix(suffix)
        return spin

    def _model_preview_setting_widgets(self) -> tuple[QWidget, ...]:
        return (
            self.preview_lighting_preset_combo,
            self.preview_shadows_checkbox,
            self.preview_ambient_occlusion_checkbox,
            self.preview_ground_visible_checkbox,
            self.preview_ground_grid_visible_checkbox,
            self.model_preview_use_textures_checkbox,
            self.model_preview_high_quality_checkbox,
            self.visible_texture_mode_combo,
            self.render_diagnostic_mode_combo,
            self.d3d11_view_mode_combo,
            self.d3d11_normal_y_mode_combo,
            self.d3d11_texture_address_mode_combo,
            self.alpha_handling_combo,
            self.texture_probe_source_combo,
            self.sampler_probe_combo,
            self.diffuse_swizzle_combo,
            self.disable_tint_checkbox,
            self.disable_brightness_checkbox,
            self.disable_uv_scale_checkbox,
            self.force_nearest_no_mipmaps_checkbox,
            self.disable_normal_map_checkbox,
            self.disable_material_map_checkbox,
            self.disable_height_map_checkbox,
            self.disable_all_support_maps_checkbox,
            self.disable_lighting_checkbox,
            self.disable_depth_test_checkbox,
            self.show_texture_debug_strip_checkbox,
            self.d3d11_cull_back_faces_checkbox,
            self.solo_batch_spin,
            self.preview_texture_max_dimension_spin,
            self.low_quality_texture_max_dimension_spin,
            self.max_anisotropy_spin,
            self.orbit_sensitivity_spin,
            self.pan_sensitivity_spin,
            self.invert_orbit_x_checkbox,
            self.invert_orbit_y_checkbox,
            self.invert_pan_x_checkbox,
            self.invert_pan_y_checkbox,
            self.ambient_strength_spin,
            self.diffuse_wrap_bias_spin,
            self.diffuse_light_scale_spin,
            self.d3d11_mip_lod_bias_spin,
            self.d3d11_light_azimuth_spin,
            self.d3d11_light_elevation_spin,
            self.normal_strength_cap_spin,
            self.normal_strength_floor_spin,
            self.height_effect_max_spin,
            self.cavity_clamp_min_spin,
            self.cavity_clamp_max_spin,
            self.specular_base_spin,
            self.specular_min_spin,
            self.specular_max_spin,
            self.shininess_base_spin,
            self.shininess_min_spin,
            self.shininess_max_spin,
            self.height_shininess_boost_spin,
            self.d3d11_ao_strength_spin,
            self.d3d11_roughness_bias_spin,
            self.d3d11_metalness_scale_spin,
            self.d3d11_environment_strength_spin,
            self.d3d11_emissive_gain_spin,
            self.d3d11_tone_exposure_spin,
            self.d3d11_tone_contrast_spin,
            self.d3d11_tone_gamma_spin,
        )

    def _read_bool(self, key: str, default: bool) -> bool:
        value = self.settings.value(key, default)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on"}

    def _read_int(self, key: str, default: int) -> int:
        value = self.settings.value(key, default)
        try:
            return int(value)
        except (TypeError, ValueError):
            return int(default)

    @staticmethod
    def _set_combo_by_value(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index < 0:
            index = combo.findText(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _read_float(self, key: str, default: float) -> float:
        value = self.settings.value(key, default)
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(default)
    def _load_settings(self, theme_key: str) -> None:
        self.archive_ignored_folders_group.reload()
        self.dmm_mounted_mods_group.reload()
        self.sync_appearance_controls(theme_key)
        self._load_compact_workspace_settings()
        limit = read_mesh_export_texture_limit(self.settings)
        self.mesh_export_texture_limit_combo.setCurrentIndex(self.mesh_export_texture_limit_combo.findData(limit))
        self.set_language_selection(str(self.settings.value("appearance/language", "en") or "en"))
        self.auto_load_archive_checkbox.setChecked(
            self._read_bool("preferences/auto_load_archive_on_startup", False)
        )
        self.prefer_cache_checkbox.setChecked(
            self._read_bool("preferences/prefer_archive_cache_on_startup", True)
        )
        self.restore_last_tab_checkbox.setChecked(
            self._read_bool("preferences/restore_last_active_tab", True)
        )
        self.remember_splitters_checkbox.setChecked(
            self._read_bool("preferences/remember_splitter_sizes", True)
        )
        self.confirm_workflow_cleanup_checkbox.setChecked(
            self._read_bool("preferences/confirm_workflow_output_cleanup", True)
        )
        self.confirm_archive_cleanup_checkbox.setChecked(
            self._read_bool("preferences/confirm_archive_extract_cleanup", True)
        )
        self.capture_crash_details_checkbox.setChecked(
            self._read_bool("preferences/capture_crash_details", False)
        )
        self.verbose_archive_logs_checkbox.setChecked(
            self._read_bool("preferences/show_verbose_archive_logs", False)
        )
        self.sync_model_preview_controls()
        self._apply_checkbox_states()

    def _appearance_state(self) -> Dict[str, object]:
        return {
            "theme": self.current_theme_key(),
            "ui_font_family": self.current_ui_font_family(),
            "ui_density": self.current_density_key(),
            "ui_font_size": self.current_ui_font_size(),
            "data_font_size": self.current_data_font_size(),
            "log_font_family": self.current_log_font_family(),
            "log_font_size": self.current_log_font_size(),
            "log_font_bold": self.current_log_font_bold(),
            "log_text_style": self.current_log_text_style(),
            "log_color_scheme": self.current_log_color_scheme(),
            "preview_color_scheme": self.current_preview_color_scheme(),
        }

    def _appearance_change_payload(
        self,
        previous: Dict[str, object],
        current: Dict[str, object],
    ) -> Dict[str, object]:
        changed = tuple(key for key, value in current.items() if previous.get(key) != value)
        full_theme_keys = {"theme", "ui_density", "ui_font_size"}
        ui_font_keys = {"ui_font_family", "ui_font_size", "data_font_size"}
        data_font_keys = {"log_font_family", "log_font_size", "log_font_bold"}
        text_color_keys = {"log_text_style", "log_color_scheme", "preview_color_scheme"}
        requires_theme_apply = any(key in full_theme_keys for key in changed)
        requires_ui_fonts = any(key in ui_font_keys for key in changed)
        requires_data_fonts = any(key in data_font_keys for key in changed)
        requires_text_colors = any(key in text_color_keys for key in changed)
        theme_key = str(current.get("theme") or DEFAULT_UI_THEME)
        theme = UI_THEME_SCHEMES.get(theme_key, UI_THEME_SCHEMES[DEFAULT_UI_THEME])
        if requires_theme_apply:
            title = f"Applying {theme.get('label', 'Theme')} theme"
            detail = "Updating app colors and panes..."
        elif requires_ui_fonts:
            title = "Applying UI font"
            detail = "Updating app fonts and dense views..."
        elif requires_data_fonts:
            title = "Applying text appearance"
            detail = "Updating logs and preview text..."
        else:
            title = "Applying text colors"
            detail = "Updating logs and preview text..."
        return {
            "theme_key": theme_key,
            "changed": changed,
            "requires_theme_apply": requires_theme_apply,
            "requires_ui_fonts": requires_ui_fonts,
            "requires_data_fonts": requires_data_fonts,
            "requires_text_colors": requires_text_colors,
            "title": title,
            "detail": detail,
        }

    def _save_appearance_settings(self, *, sync: bool = True) -> None:
        self.settings.setValue("appearance/theme", self.current_theme_key())
        self.settings.setValue("appearance/language", self.current_language_code())
        self.settings.setValue("appearance/ui_font_family", self.current_ui_font_family())
        self.settings.setValue("appearance/ui_density", self.current_density_key())
        self.settings.setValue("appearance/ui_font_size", self.current_ui_font_size())
        self.settings.setValue("appearance/data_font_size", self.current_data_font_size())
        self.settings.setValue("appearance/log_font_family", self.current_log_font_family())
        self.settings.setValue("appearance/log_font_size", self.current_log_font_size())
        self.settings.setValue("appearance/log_font_bold", self.current_log_font_bold())
        self.settings.setValue("appearance/log_text_style", self.current_log_text_style())
        self.settings.setValue("appearance/log_color_scheme", self.current_log_color_scheme())
        self.settings.setValue("appearance/preview_color_scheme", self.current_preview_color_scheme())
        if sync:
            self.settings.sync()

    def _sync_appearance_settings(self) -> None:
        if self._settings_ready:
            self.settings.sync()

    def _save_settings(self) -> None:
        if not self._settings_ready:
            return
        self.settings.setValue("appearance/theme", self.current_theme_key())
        self.settings.setValue("appearance/language", self.current_language_code())
        self.settings.setValue("appearance/ui_font_family", self.current_ui_font_family())
        self.settings.setValue("appearance/ui_density", self.current_density_key())
        self.settings.setValue("appearance/ui_font_size", self.current_ui_font_size())
        self.settings.setValue("appearance/data_font_size", self.current_data_font_size())
        self.settings.setValue("appearance/log_font_family", self.current_log_font_family())
        self.settings.setValue("appearance/log_font_size", self.current_log_font_size())
        self.settings.setValue("appearance/log_font_bold", self.current_log_font_bold())
        self.settings.setValue("appearance/log_text_style", self.current_log_text_style())
        self.settings.setValue("appearance/log_color_scheme", self.current_log_color_scheme())
        self.settings.setValue("appearance/preview_color_scheme", self.current_preview_color_scheme())
        self._save_compact_workspace_settings()
        self.settings.setValue(MESH_EXPORT_TEXTURE_LIMIT, self.mesh_export_texture_limit_combo.currentData())
        self.settings.setValue("preferences/auto_load_archive_on_startup", self.auto_load_archive_checkbox.isChecked())
        # Written with the rest, so the saved file always holds the choice the page shows (off by default).
        self.settings.setValue(SHOW_MOUNTED_MODS_SETTING, self.dmm_mounted_mods_group.show_checkbox.isChecked())
        self.settings.setValue(
            "preferences/prefer_archive_cache_on_startup",
            self.prefer_cache_checkbox.isChecked(),
        )
        self.settings.setValue(
            "preferences/restore_last_active_tab",
            self.restore_last_tab_checkbox.isChecked(),
        )
        self.settings.setValue(
            "preferences/remember_splitter_sizes",
            self.remember_splitters_checkbox.isChecked(),
        )
        self.settings.setValue(
            "preferences/confirm_workflow_output_cleanup",
            self.confirm_workflow_cleanup_checkbox.isChecked(),
        )
        self.settings.setValue(
            "preferences/confirm_archive_extract_cleanup",
            self.confirm_archive_cleanup_checkbox.isChecked(),
        )
        previous_capture_value = self._read_bool("preferences/capture_crash_details", False)
        current_capture_value = self.capture_crash_details_checkbox.isChecked()
        self.settings.setValue("preferences/capture_crash_details", current_capture_value)
        self.settings.setValue(
            "preferences/show_verbose_archive_logs",
            self.verbose_archive_logs_checkbox.isChecked(),
        )
        archive_performance_settings = self.current_archive_performance_settings()
        self.settings.setValue("performance/resource_profile", archive_performance_settings.resource_profile)
        self.settings.setValue("performance/archive_fetch_batch_size", archive_performance_settings.archive_fetch_batch_size)
        self.settings.setValue("performance/native_archive_acceleration", archive_performance_settings.native_archive_acceleration)
        self.settings.setValue("archive/enable_sidecar_indexing", archive_performance_settings.enable_sidecar_indexing)
        self.settings.setValue("archive/sidecar_worker_count", archive_performance_settings.sidecar_worker_count)
        self.settings.setValue("archive/preview_cache_limit", archive_performance_settings.preview_cache_limit)
        self.settings.setValue("archive/native_preview_cache_mode", archive_performance_settings.native_preview_cache_mode)
        self.settings.setValue("archive/quick_then_full_preview", archive_performance_settings.quick_then_full_preview)
        self.settings.setValue("archive/maximum_indexing_priority", archive_performance_settings.maximum_indexing_priority)
        self.settings.setValue("archive/durable_exports", archive_performance_settings.durable_exports)
        preview_settings = self.current_model_preview_render_settings()
        self.settings.setValue("archive/model_use_textures", preview_settings.use_textures_by_default)
        self.settings.setValue("archive/model_high_quality", preview_settings.high_quality_by_default)
        self.settings.setValue("preview/visible_texture_mode", preview_settings.visible_texture_mode)
        self.settings.setValue("preview/render_diagnostic_mode", preview_settings.render_diagnostic_mode)
        write_view_mode(self.settings, preview_settings.d3d11_view_mode)
        self.settings.setValue("preview/d3d11_normal_y_mode", preview_settings.d3d11_normal_y_mode)
        self.settings.setValue("preview/d3d11_texture_address_mode", preview_settings.d3d11_texture_address_mode)
        self.settings.setValue("preview/alpha_handling_mode", preview_settings.alpha_handling_mode)
        self.settings.setValue("preview/texture_probe_source", preview_settings.texture_probe_source)
        self.settings.setValue("preview/sampler_probe_mode", preview_settings.sampler_probe_mode)
        self.settings.setValue("preview/diffuse_swizzle_mode", preview_settings.diffuse_swizzle_mode)
        self.settings.setValue("preview/disable_tint", preview_settings.disable_tint)
        self.settings.setValue("preview/disable_brightness", preview_settings.disable_brightness)
        self.settings.setValue("preview/disable_uv_scale", preview_settings.disable_uv_scale)
        self.settings.setValue("preview/force_nearest_no_mipmaps", preview_settings.force_nearest_no_mipmaps)
        self.settings.setValue("preview/disable_normal_map", preview_settings.disable_normal_map)
        self.settings.setValue("preview/disable_material_map", preview_settings.disable_material_map)
        self.settings.setValue("preview/disable_height_map", preview_settings.disable_height_map)
        self.settings.setValue("preview/disable_all_support_maps", preview_settings.disable_all_support_maps)
        self.settings.setValue("preview/disable_lighting", preview_settings.disable_lighting)
        self.settings.setValue("preview/disable_depth_test", preview_settings.disable_depth_test)
        self.settings.setValue("preview/show_texture_debug_strip", preview_settings.show_texture_debug_strip)
        self.settings.setValue("preview/d3d11_cull_back_faces", preview_settings.d3d11_cull_back_faces)
        self.settings.setValue("preview/solo_batch_index", preview_settings.solo_batch_index)
        self.settings.setValue("preview/texture_max_dimension", preview_settings.preview_texture_max_dimension)
        self.settings.setValue("preview/low_quality_texture_max_dimension", preview_settings.low_quality_texture_max_dimension)
        self.settings.setValue("preview/max_anisotropy", preview_settings.max_anisotropy)
        self.settings.setValue("preview/d3d11_mip_lod_bias", preview_settings.d3d11_mip_lod_bias)
        self.settings.setValue("preview/d3d11_background_color", preview_settings.d3d11_background_color)
        self.settings.setValue("preview/d3d11_grid_color", preview_settings.d3d11_grid_color)
        self.settings.setValue("preview/d3d11_wire_color", preview_settings.d3d11_wire_color)
        self.settings.setValue("preview/d3d11_vertex_color", preview_settings.d3d11_vertex_color)
        self.settings.setValue("preview/d3d11_grid_spacing_scale", preview_settings.d3d11_grid_spacing_scale)
        self.settings.setValue("preview/d3d11_grid_line_count", preview_settings.d3d11_grid_line_count)
        self.settings.setValue("preview/ambient_strength", preview_settings.ambient_strength)
        self.settings.setValue("preview/diffuse_wrap_bias", preview_settings.diffuse_wrap_bias)
        self.settings.setValue("preview/diffuse_light_scale", preview_settings.diffuse_light_scale)
        self.settings.setValue("preview/d3d11_light_azimuth_degrees", preview_settings.d3d11_light_azimuth_degrees)
        self.settings.setValue("preview/d3d11_light_elevation_degrees", preview_settings.d3d11_light_elevation_degrees)
        self.settings.setValue("preview/orbit_sensitivity", preview_settings.orbit_sensitivity)
        self.settings.setValue("preview/pan_sensitivity", preview_settings.pan_sensitivity)
        self.settings.setValue("preview/invert_orbit_x", preview_settings.invert_orbit_x)
        self.settings.setValue("preview/invert_orbit_y", preview_settings.invert_orbit_y)
        self.settings.setValue("preview/invert_pan_x", preview_settings.invert_pan_x)
        self.settings.setValue("preview/invert_pan_y", preview_settings.invert_pan_y)
        self.settings.setValue("preview/camera_orbit_modifier", preview_settings.camera_orbit_modifier)
        self.settings.setValue("preview/camera_pan_modifier", preview_settings.camera_pan_modifier)
        self.settings.setValue("preview/camera_middle_drag", preview_settings.camera_middle_drag)
        self.settings.setValue("preview/camera_right_drag", preview_settings.camera_right_drag)
        self.settings.setValue("preview/normal_strength_cap", preview_settings.normal_strength_cap)
        self.settings.setValue("preview/normal_strength_floor", preview_settings.normal_strength_floor)
        self.settings.setValue("preview/height_effect_max", preview_settings.height_effect_max)
        self.settings.setValue("preview/cavity_clamp_min", preview_settings.cavity_clamp_min)
        self.settings.setValue("preview/cavity_clamp_max", preview_settings.cavity_clamp_max)
        self.settings.setValue("preview/specular_base", preview_settings.specular_base)
        self.settings.setValue("preview/specular_min", preview_settings.specular_min)
        self.settings.setValue("preview/specular_max", preview_settings.specular_max)
        self.settings.setValue("preview/shininess_base", preview_settings.shininess_base)
        self.settings.setValue("preview/shininess_min", preview_settings.shininess_min)
        self.settings.setValue("preview/shininess_max", preview_settings.shininess_max)
        self.settings.setValue("preview/height_shininess_boost", preview_settings.height_shininess_boost)
        self.settings.setValue("preview/preview_shadows", preview_settings.preview_shadows)
        self.settings.setValue("preview/preview_lighting_preset", preview_settings.preview_lighting_preset)
        self.settings.setValue("preview/preview_ambient_occlusion", preview_settings.preview_ambient_occlusion)
        self.settings.setValue("preview/preview_ground_visible", preview_settings.preview_ground_visible)
        self.settings.setValue("preview/preview_ground_grid_visible", preview_settings.preview_ground_grid_visible)
        self.settings.setValue("preview/d3d11_ao_strength", preview_settings.d3d11_ao_strength)
        self.settings.setValue("preview/d3d11_roughness_bias", preview_settings.d3d11_roughness_bias)
        self.settings.setValue("preview/d3d11_metalness_scale", preview_settings.d3d11_metalness_scale)
        self.settings.setValue("preview/d3d11_environment_strength", preview_settings.d3d11_environment_strength)
        self.settings.setValue("preview/d3d11_emissive_gain", preview_settings.d3d11_emissive_gain)
        self.settings.setValue("preview/d3d11_tone_exposure", preview_settings.d3d11_tone_exposure)
        self.settings.setValue("preview/d3d11_tone_contrast", preview_settings.d3d11_tone_contrast)
        self.settings.setValue("preview/d3d11_tone_gamma", preview_settings.d3d11_tone_gamma)
        self.settings.sync()
        # Every open viewport follows the shared Preview settings just saved.
        from cdmw.ui.preview.preview_settings_hub import preview_settings_hub
        hub = preview_settings_hub()
        if hub is not None:
            hub.refresh()
        self._apply_checkbox_states()
        if previous_capture_value != current_capture_value:
            self.crash_capture_changed.emit(current_capture_value)

    def schedule_settings_save(self, *_args) -> None:
        if not self._settings_ready:
            return
        self._settings_save_timer.start()

    def flush_settings_save(self) -> None:
        if self._appearance_apply_timer.isActive():
            self._appearance_apply_timer.stop()
            self._apply_pending_appearance_change()
        if self._appearance_sync_timer.isActive():
            self._appearance_sync_timer.stop()
            self._sync_appearance_settings()
        if self._settings_save_timer.isActive():
            self._settings_save_timer.stop()
        self._save_settings()

    def _apply_checkbox_states(self) -> None:
        self.prefer_cache_checkbox.setEnabled(self.auto_load_archive_checkbox.isChecked())

    def _handle_appearance_changed(self) -> None:
        if not self._settings_ready:
            return
        current = self._appearance_state()
        previous = self._last_applied_appearance_state or {}
        self.appearance_change_started.emit(self._appearance_change_payload(previous, current))
        self._appearance_apply_timer.start()
    def _handle_language_changed(self) -> None:
        if not self._settings_ready:
            return
        self.settings.setValue("appearance/language", self.current_language_code())
        self.settings.sync()
        self.language_changed.emit(self.current_language_code())

    def _apply_pending_appearance_change(self) -> None:
        if not self._settings_ready:
            return
        previous = self._last_applied_appearance_state or {}
        current = self._appearance_state()
        payload = self._appearance_change_payload(previous, current)
        self._save_appearance_settings(sync=False)
        self._appearance_sync_timer.start()
        self._apply_section_nav_style()
        self._last_applied_appearance_state = dict(current)
        if payload["changed"]:
            self.appearance_changed.emit(payload)
            if payload["requires_theme_apply"]:
                self.theme_changed.emit(self.current_theme_key())

    def _handle_model_preview_changed(self, *_args) -> None:
        if not self._settings_ready:
            return
        self.schedule_settings_save()
        self.model_preview_settings_changed.emit(self.current_model_preview_render_settings())

    def _handle_archive_performance_changed(self, *_args) -> None:
        self._apply_archive_performance_control_states()
        if not self._settings_ready:
            return
        self.schedule_settings_save()
        self.archive_performance_settings_changed.emit(self.current_archive_performance_settings())

    def _reset_model_preview_settings(self) -> None:
        defaults = clamp_model_preview_render_settings()
        self._apply_model_preview_controls(defaults)
        if not self._settings_ready:
            return
        self.settings.setValue("preview/d3d11_background_color", defaults.d3d11_background_color)
        self.schedule_settings_save()
        self.model_preview_settings_changed.emit(self.current_model_preview_render_settings())

    def _read_archive_performance_settings(self) -> ArchivePerformanceSettings:
        return read_archive_performance_settings(self.settings)

    def _archive_performance_setting_widgets(self) -> tuple[QWidget, ...]:
        return (
            self.archive_resource_profile_combo,
            self.archive_fetch_batch_mode_combo,
            self.archive_fetch_batch_spin,
            self.archive_native_acceleration_checkbox,
            self.archive_sidecar_indexing_checkbox,
            self.archive_sidecar_worker_mode_combo,
            self.archive_sidecar_worker_spin,
            self.archive_preview_cache_limit_mode_combo,
            self.archive_preview_cache_limit_spin,
            self.archive_native_preview_cache_mode_combo,
            self.archive_quick_then_full_checkbox,
            self.archive_maximum_indexing_priority_checkbox,
            self.archive_durable_exports_checkbox,
        )

    @staticmethod
    def _combo_int_data(combo: QComboBox, fallback: int = 0) -> int:
        try:
            return int(combo.currentData())
        except (TypeError, ValueError):
            return fallback

    def _set_numeric_preset_controls(self, combo: QComboBox, spin: QSpinBox, value: int) -> None:
        preset_index = combo.findData(value)
        if preset_index >= 0:
            combo.setCurrentIndex(preset_index)
            if value >= spin.minimum():
                spin.setValue(value)
            return
        custom_index = combo.findData(-1)
        combo.setCurrentIndex(custom_index if custom_index >= 0 else 0)
        spin.setValue(max(spin.minimum(), min(spin.maximum(), value)))

    def _numeric_preset_value(self, combo: QComboBox, spin: QSpinBox) -> int:
        preset_value = self._combo_int_data(combo)
        return spin.value() if preset_value == -1 else preset_value

    def _apply_archive_performance_control_states(self) -> None:
        enabled = self.archive_sidecar_indexing_checkbox.isChecked()
        manual = int(self.archive_sidecar_worker_mode_combo.currentData() or 0) == 1
        self.archive_fetch_batch_spin.setVisible(self._combo_int_data(self.archive_fetch_batch_mode_combo) == -1)
        self.archive_fetch_batch_spin.setEnabled(self._combo_int_data(self.archive_fetch_batch_mode_combo) == -1)
        self.archive_sidecar_worker_mode_combo.setEnabled(enabled)
        self.archive_sidecar_worker_spin.setVisible(manual)
        self.archive_sidecar_worker_spin.setEnabled(enabled and manual)
        custom_preview_cache_limit = self._combo_int_data(self.archive_preview_cache_limit_mode_combo) == -1
        # A remembered preview references a durable package, so Off holds none.
        preview_cache_available = str(self.archive_native_preview_cache_mode_combo.currentData() or "balanced") != "off"
        self.archive_preview_cache_limit_mode_combo.setEnabled(preview_cache_available)
        self.archive_preview_cache_limit_spin.setVisible(custom_preview_cache_limit)
        self.archive_preview_cache_limit_spin.setEnabled(custom_preview_cache_limit and preview_cache_available)
        self.archive_maximum_indexing_priority_checkbox.setEnabled(True)

    def sync_archive_performance_controls(
        self,
        settings: Optional[ArchivePerformanceSettings] = None,
    ) -> None:
        clamped = clamp_archive_performance_settings(settings or self._read_archive_performance_settings())
        for widget in self._archive_performance_setting_widgets():
            widget.blockSignals(True)
        try:
            self._set_combo_by_value(self.archive_resource_profile_combo, clamped.resource_profile)
            self._set_numeric_preset_controls(
                self.archive_fetch_batch_mode_combo,
                self.archive_fetch_batch_spin,
                clamped.archive_fetch_batch_size,
            )
            self.archive_native_acceleration_checkbox.setChecked(clamped.native_archive_acceleration)
            self.archive_sidecar_indexing_checkbox.setChecked(clamped.enable_sidecar_indexing)
            self.archive_sidecar_worker_mode_combo.setCurrentIndex(1 if clamped.sidecar_worker_count > 0 else 0)
            self.archive_sidecar_worker_spin.setValue(max(1, clamped.sidecar_worker_count or 4))
            self._set_numeric_preset_controls(
                self.archive_preview_cache_limit_mode_combo,
                self.archive_preview_cache_limit_spin,
                clamped.preview_cache_limit,
            )
            self._set_combo_by_value(self.archive_native_preview_cache_mode_combo, clamped.native_preview_cache_mode)
            self.archive_quick_then_full_checkbox.setChecked(clamped.quick_then_full_preview)
            self.archive_durable_exports_checkbox.setChecked(clamped.durable_exports)
            self.archive_maximum_indexing_priority_checkbox.setChecked(clamped.maximum_indexing_priority)
        finally:
            for widget in self._archive_performance_setting_widgets():
                widget.blockSignals(False)
        self._apply_archive_performance_control_states()

    def current_archive_performance_settings(self) -> ArchivePerformanceSettings:
        worker_count = (
            self.archive_sidecar_worker_spin.value()
            if int(self.archive_sidecar_worker_mode_combo.currentData() or 0)
            else 0
        )
        return clamp_archive_performance_settings(
            ArchivePerformanceSettings(
                resource_profile=str(self.archive_resource_profile_combo.currentData() or "balanced_60fps"),
                archive_fetch_batch_size=self._numeric_preset_value(
                    self.archive_fetch_batch_mode_combo,
                    self.archive_fetch_batch_spin,
                ),
                native_archive_acceleration=self.archive_native_acceleration_checkbox.isChecked(),
                enable_sidecar_indexing=self.archive_sidecar_indexing_checkbox.isChecked(),
                sidecar_worker_count=worker_count,
                preview_cache_limit=self._numeric_preset_value(
                    self.archive_preview_cache_limit_mode_combo,
                    self.archive_preview_cache_limit_spin,
                ),
                native_preview_cache_mode=str(self.archive_native_preview_cache_mode_combo.currentData() or "balanced"),
                quick_then_full_preview=self.archive_quick_then_full_checkbox.isChecked(),
                maximum_indexing_priority=self.archive_maximum_indexing_priority_checkbox.isChecked(),
                durable_exports=self.archive_durable_exports_checkbox.isChecked(),
            )
        )

    def set_theme_selection(self, theme_key: str) -> None:
        resolved_theme_key = theme_key if theme_key in UI_THEME_SCHEMES else DEFAULT_UI_THEME
        index = self.theme_combo.findData(resolved_theme_key)
        if index < 0:
            index = self.theme_combo.findData(DEFAULT_UI_THEME)
        self.theme_combo.blockSignals(True)
        self.theme_combo.setCurrentIndex(max(0, index))
        self.theme_combo.blockSignals(False)
    def sync_appearance_controls(self, theme_key: str) -> None:
        resolved_theme_key = theme_key if theme_key in UI_THEME_SCHEMES else DEFAULT_UI_THEME
        ui_font_family = str(self.settings.value("appearance/ui_font_family", DEFAULT_UI_FONT_FAMILY) or DEFAULT_UI_FONT_FAMILY)
        density_key = str(self.settings.value("appearance/ui_density", DEFAULT_UI_DENSITY) or DEFAULT_UI_DENSITY)
        ui_font_size = self._read_int("appearance/ui_font_size", DEFAULT_UI_FONT_SIZE)
        data_font_size = self._read_int("appearance/data_font_size", DEFAULT_UI_DATA_FONT_SIZE)
        log_font_family = str(
            self.settings.value("appearance/log_font_family", DEFAULT_UI_LOG_FONT_FAMILY)
            or DEFAULT_UI_LOG_FONT_FAMILY
        )
        log_font_size = self._read_int("appearance/log_font_size", DEFAULT_UI_LOG_FONT_SIZE)
        log_font_bold = self._read_bool("appearance/log_font_bold", DEFAULT_UI_LOG_FONT_BOLD)
        log_text_style = str(
            self.settings.value("appearance/log_text_style", DEFAULT_UI_LOG_TEXT_STYLE)
            or DEFAULT_UI_LOG_TEXT_STYLE
        )
        log_color_scheme = str(
            self.settings.value("appearance/log_color_scheme", DEFAULT_UI_LOG_COLOR_SCHEME)
            or DEFAULT_UI_LOG_COLOR_SCHEME
        )
        preview_color_scheme = str(
            self.settings.value("appearance/preview_color_scheme", DEFAULT_UI_PREVIEW_COLOR_SCHEME)
            or DEFAULT_UI_PREVIEW_COLOR_SCHEME
        )
        self.set_theme_selection(resolved_theme_key)
        family_index = self.ui_font_family_combo.findData(ui_font_family)
        if family_index < 0:
            family_index = self.ui_font_family_combo.findData(DEFAULT_UI_FONT_FAMILY)
        self.ui_font_family_combo.blockSignals(True)
        self.ui_font_family_combo.setCurrentIndex(max(0, family_index))
        self.ui_font_family_combo.blockSignals(False)
        density_index = self.density_combo.findData(density_key)
        if density_index < 0:
            density_index = self.density_combo.findData(DEFAULT_UI_DENSITY)
        self.density_combo.blockSignals(True)
        self.density_combo.setCurrentIndex(max(0, density_index))
        self.density_combo.blockSignals(False)
        self.ui_font_size_spin.blockSignals(True)
        self.ui_font_size_spin.setValue(max(UI_FONT_SIZE_MIN, min(UI_FONT_SIZE_MAX, ui_font_size)))
        self.ui_font_size_spin.blockSignals(False)
        self.data_font_size_spin.blockSignals(True)
        self.data_font_size_spin.setValue(max(UI_FONT_SIZE_MIN, min(UI_FONT_SIZE_MAX, data_font_size)))
        self.data_font_size_spin.blockSignals(False)
        log_family_index = self.log_font_family_combo.findData(log_font_family)
        if log_family_index < 0:
            log_family_index = self.log_font_family_combo.findData(DEFAULT_UI_LOG_FONT_FAMILY)
        self.log_font_family_combo.blockSignals(True)
        self.log_font_family_combo.setCurrentIndex(max(0, log_family_index))
        self.log_font_family_combo.blockSignals(False)
        self.log_font_size_spin.blockSignals(True)
        self.log_font_size_spin.setValue(max(8, min(18, log_font_size)))
        self.log_font_size_spin.blockSignals(False)
        self.log_font_bold_checkbox.blockSignals(True)
        self.log_font_bold_checkbox.setChecked(bool(log_font_bold))
        self.log_font_bold_checkbox.blockSignals(False)
        style_index = self.log_text_style_combo.findData(log_text_style)
        if style_index < 0:
            style_index = self.log_text_style_combo.findData(DEFAULT_UI_LOG_TEXT_STYLE)
        self.log_text_style_combo.blockSignals(True)
        self.log_text_style_combo.setCurrentIndex(max(0, style_index))
        self.log_text_style_combo.blockSignals(False)
        log_scheme_index = self.log_color_scheme_combo.findData(log_color_scheme)
        if log_scheme_index < 0:
            log_scheme_index = self.log_color_scheme_combo.findData(DEFAULT_UI_LOG_COLOR_SCHEME)
        self.log_color_scheme_combo.blockSignals(True)
        self.log_color_scheme_combo.setCurrentIndex(max(0, log_scheme_index))
        self.log_color_scheme_combo.blockSignals(False)
        preview_scheme_index = self.preview_color_scheme_combo.findData(preview_color_scheme)
        if preview_scheme_index < 0:
            preview_scheme_index = self.preview_color_scheme_combo.findData(DEFAULT_UI_PREVIEW_COLOR_SCHEME)
        self.preview_color_scheme_combo.blockSignals(True)
        self.preview_color_scheme_combo.setCurrentIndex(max(0, preview_scheme_index))
        self.preview_color_scheme_combo.blockSignals(False)
        self._apply_section_nav_style()
        self._last_applied_appearance_state = self._appearance_state()

    def set_language_selection(self, language_code: str) -> None:
        code = canonical_language_code(language_code)
        index = self.language_combo.findData(code)
        if index < 0:
            index = self.language_combo.findData("en")
        self.language_combo.blockSignals(True)
        self.language_combo.setCurrentIndex(max(0, index))
        self.language_combo.blockSignals(False)

    def _read_model_preview_render_settings(self) -> ModelPreviewRenderSettings:
        from cdmw.ui.archive_browser.preview_settings_migration import (
            migrate_lighting_to_studio,
            migrate_textures_on_by_default,
        )

        migrate_textures_on_by_default(self.settings)
        migrate_lighting_to_studio(self.settings)
        repair_leaked_view_mode(self.settings)
        defaults = clamp_model_preview_render_settings()
        return clamp_model_preview_render_settings(
            ModelPreviewRenderSettings(
                use_textures_by_default=self._read_bool("archive/model_use_textures", defaults.use_textures_by_default),
                high_quality_by_default=self._read_bool("archive/model_high_quality", defaults.high_quality_by_default),
                visible_texture_mode=str(
                    self.settings.value("preview/visible_texture_mode", defaults.visible_texture_mode)
                    or defaults.visible_texture_mode
                ),
                render_diagnostic_mode=str(
                    self.settings.value("preview/render_diagnostic_mode", defaults.render_diagnostic_mode)
                    or defaults.render_diagnostic_mode
                ),
                d3d11_view_mode=read_view_mode(self.settings),
                d3d11_normal_y_mode=str(
                    self.settings.value("preview/d3d11_normal_y_mode", defaults.d3d11_normal_y_mode)
                    or defaults.d3d11_normal_y_mode
                ),
                d3d11_texture_address_mode=str(
                    self.settings.value("preview/d3d11_texture_address_mode", defaults.d3d11_texture_address_mode)
                    or defaults.d3d11_texture_address_mode
                ),
                alpha_handling_mode=str(
                    self.settings.value("preview/alpha_handling_mode", defaults.alpha_handling_mode)
                    or defaults.alpha_handling_mode
                ),
                texture_probe_source=str(
                    self.settings.value("preview/texture_probe_source", defaults.texture_probe_source)
                    or defaults.texture_probe_source
                ),
                sampler_probe_mode=str(
                    self.settings.value("preview/sampler_probe_mode", defaults.sampler_probe_mode)
                    or defaults.sampler_probe_mode
                ),
                diffuse_swizzle_mode=str(
                    self.settings.value("preview/diffuse_swizzle_mode", defaults.diffuse_swizzle_mode)
                    or defaults.diffuse_swizzle_mode
                ),
                disable_tint=self._read_bool("preview/disable_tint", defaults.disable_tint),
                disable_brightness=self._read_bool("preview/disable_brightness", defaults.disable_brightness),
                disable_uv_scale=self._read_bool("preview/disable_uv_scale", defaults.disable_uv_scale),
                force_nearest_no_mipmaps=self._read_bool(
                    "preview/force_nearest_no_mipmaps",
                    defaults.force_nearest_no_mipmaps,
                ),
                disable_normal_map=self._read_bool("preview/disable_normal_map", defaults.disable_normal_map),
                disable_material_map=self._read_bool("preview/disable_material_map", defaults.disable_material_map),
                disable_height_map=self._read_bool("preview/disable_height_map", defaults.disable_height_map),
                disable_all_support_maps=self._read_bool(
                    "preview/disable_all_support_maps",
                    defaults.disable_all_support_maps,
                ),
                disable_lighting=self._read_bool("preview/disable_lighting", defaults.disable_lighting),
                disable_depth_test=self._read_bool("preview/disable_depth_test", defaults.disable_depth_test),
                show_texture_debug_strip=self._read_bool(
                    "preview/show_texture_debug_strip",
                    defaults.show_texture_debug_strip,
                ),
                d3d11_cull_back_faces=self._read_bool(
                    "preview/d3d11_cull_back_faces",
                    defaults.d3d11_cull_back_faces,
                ),
                solo_batch_index=self._read_int("preview/solo_batch_index", defaults.solo_batch_index),
                preview_texture_max_dimension=self._read_int(
                    "preview/texture_max_dimension",
                    defaults.preview_texture_max_dimension,
                ),
                low_quality_texture_max_dimension=self._read_int(
                    "preview/low_quality_texture_max_dimension",
                    defaults.low_quality_texture_max_dimension,
                ),
                max_anisotropy=self._read_int("preview/max_anisotropy", defaults.max_anisotropy),
                d3d11_mip_lod_bias=self._read_float("preview/d3d11_mip_lod_bias", defaults.d3d11_mip_lod_bias),
                d3d11_background_color=str(self.settings.value("preview/d3d11_background_color", defaults.d3d11_background_color) or defaults.d3d11_background_color),
                d3d11_grid_color=str(self.settings.value("preview/d3d11_grid_color", defaults.d3d11_grid_color) or defaults.d3d11_grid_color),
                d3d11_wire_color=str(self.settings.value("preview/d3d11_wire_color", defaults.d3d11_wire_color) or defaults.d3d11_wire_color),
                d3d11_vertex_color=str(self.settings.value("preview/d3d11_vertex_color", defaults.d3d11_vertex_color) or defaults.d3d11_vertex_color),
                d3d11_grid_spacing_scale=self._read_float(
                    "preview/d3d11_grid_spacing_scale", defaults.d3d11_grid_spacing_scale
                ),
                d3d11_grid_line_count=self._read_int(
                    "preview/d3d11_grid_line_count", defaults.d3d11_grid_line_count
                ),
                ambient_strength=self._read_float("preview/ambient_strength", defaults.ambient_strength),
                diffuse_wrap_bias=self._read_float("preview/diffuse_wrap_bias", defaults.diffuse_wrap_bias),
                diffuse_light_scale=self._read_float("preview/diffuse_light_scale", defaults.diffuse_light_scale),
                d3d11_light_azimuth_degrees=self._read_float(
                    "preview/d3d11_light_azimuth_degrees",
                    defaults.d3d11_light_azimuth_degrees,
                ),
                d3d11_light_elevation_degrees=self._read_float(
                    "preview/d3d11_light_elevation_degrees",
                    defaults.d3d11_light_elevation_degrees,
                ),
                orbit_sensitivity=self._read_float("preview/orbit_sensitivity", defaults.orbit_sensitivity),
                pan_sensitivity=self._read_float("preview/pan_sensitivity", defaults.pan_sensitivity),
                invert_orbit_x=self._read_bool("preview/invert_orbit_x", defaults.invert_orbit_x),
                invert_orbit_y=self._read_bool("preview/invert_orbit_y", defaults.invert_orbit_y),
                invert_pan_x=self._read_bool("preview/invert_pan_x", defaults.invert_pan_x),
                invert_pan_y=self._read_bool("preview/invert_pan_y", defaults.invert_pan_y),
                camera_orbit_modifier=normalize_camera_modifier(
                    self.settings.value("preview/camera_orbit_modifier", defaults.camera_orbit_modifier),
                    defaults.camera_orbit_modifier,
                ),
                camera_pan_modifier=normalize_camera_modifier(
                    self.settings.value("preview/camera_pan_modifier", defaults.camera_pan_modifier),
                    defaults.camera_pan_modifier,
                ),
                camera_middle_drag=normalize_camera_drag(
                    self.settings.value("preview/camera_middle_drag", defaults.camera_middle_drag),
                    defaults.camera_middle_drag,
                ),
                camera_right_drag=normalize_camera_drag(
                    self.settings.value("preview/camera_right_drag", defaults.camera_right_drag),
                    defaults.camera_right_drag,
                ),
                normal_strength_cap=self._read_float("preview/normal_strength_cap", defaults.normal_strength_cap),
                normal_strength_floor=self._read_float("preview/normal_strength_floor", defaults.normal_strength_floor),
                height_effect_max=self._read_float("preview/height_effect_max", defaults.height_effect_max),
                cavity_clamp_min=self._read_float("preview/cavity_clamp_min", defaults.cavity_clamp_min),
                cavity_clamp_max=self._read_float("preview/cavity_clamp_max", defaults.cavity_clamp_max),
                specular_base=self._read_float("preview/specular_base", defaults.specular_base),
                specular_min=self._read_float("preview/specular_min", defaults.specular_min),
                specular_max=self._read_float("preview/specular_max", defaults.specular_max),
                shininess_base=self._read_float("preview/shininess_base", defaults.shininess_base),
                shininess_min=self._read_float("preview/shininess_min", defaults.shininess_min),
                shininess_max=self._read_float("preview/shininess_max", defaults.shininess_max),
                height_shininess_boost=self._read_float(
                    "preview/height_shininess_boost",
                    defaults.height_shininess_boost,
                ),
                preview_shadows=self._read_bool("preview/preview_shadows", defaults.preview_shadows),
                preview_lighting_preset=str(self.settings.value("preview/preview_lighting_preset", defaults.preview_lighting_preset)),
                preview_ambient_occlusion=self._read_bool("preview/preview_ambient_occlusion", defaults.preview_ambient_occlusion),
                preview_ground_visible=self._read_bool("preview/preview_ground_visible", defaults.preview_ground_visible),
                preview_ground_grid_visible=self._read_bool("preview/preview_ground_grid_visible", defaults.preview_ground_grid_visible),
                d3d11_ao_strength=self._read_float("preview/d3d11_ao_strength", defaults.d3d11_ao_strength),
                d3d11_roughness_bias=self._read_float("preview/d3d11_roughness_bias", defaults.d3d11_roughness_bias),
                d3d11_metalness_scale=self._read_float(
                    "preview/d3d11_metalness_scale",
                    defaults.d3d11_metalness_scale,
                ),
                d3d11_environment_strength=self._read_float(
                    "preview/d3d11_environment_strength",
                    defaults.d3d11_environment_strength,
                ),
                d3d11_emissive_gain=self._read_float("preview/d3d11_emissive_gain", defaults.d3d11_emissive_gain),
                d3d11_tone_exposure=self._read_float("preview/d3d11_tone_exposure", defaults.d3d11_tone_exposure),
                d3d11_tone_contrast=self._read_float("preview/d3d11_tone_contrast", defaults.d3d11_tone_contrast),
                d3d11_tone_gamma=self._read_float("preview/d3d11_tone_gamma", defaults.d3d11_tone_gamma),
            )
        )

    def _apply_model_preview_controls(self, settings: ModelPreviewRenderSettings) -> None:
        clamped = clamp_model_preview_render_settings(settings)
        for widget in self._model_preview_setting_widgets():
            widget.blockSignals(True)
        try:
            lighting_index = self.preview_lighting_preset_combo.findData(clamped.preview_lighting_preset)
            self.preview_lighting_preset_combo.setCurrentIndex(max(0, lighting_index))
            self.preview_shadows_checkbox.setChecked(clamped.preview_shadows)
            self.preview_ambient_occlusion_checkbox.setChecked(clamped.preview_ambient_occlusion)
            self.preview_ground_visible_checkbox.setChecked(clamped.preview_ground_visible)
            self.preview_ground_grid_visible_checkbox.setChecked(clamped.preview_ground_grid_visible)
            self.model_preview_use_textures_checkbox.setChecked(clamped.use_textures_by_default)
            self.model_preview_high_quality_checkbox.setChecked(clamped.high_quality_by_default)
            visible_texture_mode_index = self.visible_texture_mode_combo.findData(clamped.visible_texture_mode)
            self.visible_texture_mode_combo.setCurrentIndex(max(0, visible_texture_mode_index))
            render_index = self.render_diagnostic_mode_combo.findData(clamped.render_diagnostic_mode)
            self.render_diagnostic_mode_combo.setCurrentIndex(max(0, render_index))
            d3d11_view_index = self.d3d11_view_mode_combo.findData(clamped.d3d11_view_mode)
            self.d3d11_view_mode_combo.setCurrentIndex(max(0, d3d11_view_index))
            d3d11_normal_y_index = self.d3d11_normal_y_mode_combo.findData(clamped.d3d11_normal_y_mode)
            self.d3d11_normal_y_mode_combo.setCurrentIndex(max(0, d3d11_normal_y_index))
            d3d11_address_index = self.d3d11_texture_address_mode_combo.findData(clamped.d3d11_texture_address_mode)
            self.d3d11_texture_address_mode_combo.setCurrentIndex(max(0, d3d11_address_index))
            alpha_index = self.alpha_handling_combo.findData(clamped.alpha_handling_mode)
            self.alpha_handling_combo.setCurrentIndex(max(0, alpha_index))
            source_index = self.texture_probe_source_combo.findData(clamped.texture_probe_source)
            self.texture_probe_source_combo.setCurrentIndex(max(0, source_index))
            sampler_index = self.sampler_probe_combo.findData(clamped.sampler_probe_mode)
            self.sampler_probe_combo.setCurrentIndex(max(0, sampler_index))
            swizzle_index = self.diffuse_swizzle_combo.findData(clamped.diffuse_swizzle_mode)
            self.diffuse_swizzle_combo.setCurrentIndex(max(0, swizzle_index))
            self.disable_tint_checkbox.setChecked(clamped.disable_tint)
            self.disable_brightness_checkbox.setChecked(clamped.disable_brightness)
            self.disable_uv_scale_checkbox.setChecked(clamped.disable_uv_scale)
            self.force_nearest_no_mipmaps_checkbox.setChecked(clamped.force_nearest_no_mipmaps)
            self.disable_normal_map_checkbox.setChecked(clamped.disable_normal_map)
            self.disable_material_map_checkbox.setChecked(clamped.disable_material_map)
            self.disable_height_map_checkbox.setChecked(clamped.disable_height_map)
            self.disable_all_support_maps_checkbox.setChecked(clamped.disable_all_support_maps)
            self.disable_lighting_checkbox.setChecked(clamped.disable_lighting)
            self.disable_depth_test_checkbox.setChecked(clamped.disable_depth_test)
            self.show_texture_debug_strip_checkbox.setChecked(clamped.show_texture_debug_strip)
            self.d3d11_cull_back_faces_checkbox.setChecked(clamped.d3d11_cull_back_faces)
            self.solo_batch_spin.setValue(clamped.solo_batch_index)
            self.preview_texture_max_dimension_spin.setValue(clamped.preview_texture_max_dimension)
            self.low_quality_texture_max_dimension_spin.setValue(clamped.low_quality_texture_max_dimension)
            self.max_anisotropy_spin.setValue(clamped.max_anisotropy)
            self.d3d11_mip_lod_bias_spin.setValue(clamped.d3d11_mip_lod_bias)
            self.orbit_sensitivity_spin.setValue(clamped.orbit_sensitivity)
            self.pan_sensitivity_spin.setValue(clamped.pan_sensitivity)
            self.invert_orbit_x_checkbox.setChecked(clamped.invert_orbit_x)
            self.invert_orbit_y_checkbox.setChecked(clamped.invert_orbit_y)
            self.invert_pan_x_checkbox.setChecked(clamped.invert_pan_x)
            self.invert_pan_y_checkbox.setChecked(clamped.invert_pan_y)
            self.ambient_strength_spin.setValue(clamped.ambient_strength)
            self.diffuse_wrap_bias_spin.setValue(clamped.diffuse_wrap_bias)
            self.diffuse_light_scale_spin.setValue(clamped.diffuse_light_scale)
            self.d3d11_light_azimuth_spin.setValue(clamped.d3d11_light_azimuth_degrees)
            self.d3d11_light_elevation_spin.setValue(clamped.d3d11_light_elevation_degrees)
            self.normal_strength_cap_spin.setValue(clamped.normal_strength_cap)
            self.normal_strength_floor_spin.setValue(clamped.normal_strength_floor)
            self.height_effect_max_spin.setValue(clamped.height_effect_max)
            self.cavity_clamp_min_spin.setValue(clamped.cavity_clamp_min)
            self.cavity_clamp_max_spin.setValue(clamped.cavity_clamp_max)
            self.specular_base_spin.setValue(clamped.specular_base)
            self.specular_min_spin.setValue(clamped.specular_min)
            self.specular_max_spin.setValue(clamped.specular_max)
            self.shininess_base_spin.setValue(clamped.shininess_base)
            self.shininess_min_spin.setValue(clamped.shininess_min)
            self.shininess_max_spin.setValue(clamped.shininess_max)
            self.height_shininess_boost_spin.setValue(clamped.height_shininess_boost)
            self.d3d11_ao_strength_spin.setValue(clamped.d3d11_ao_strength)
            self.d3d11_roughness_bias_spin.setValue(clamped.d3d11_roughness_bias)
            self.d3d11_metalness_scale_spin.setValue(clamped.d3d11_metalness_scale)
            self.d3d11_environment_strength_spin.setValue(clamped.d3d11_environment_strength)
            self.d3d11_emissive_gain_spin.setValue(clamped.d3d11_emissive_gain)
            self.d3d11_tone_exposure_spin.setValue(clamped.d3d11_tone_exposure)
            self.d3d11_tone_contrast_spin.setValue(clamped.d3d11_tone_contrast)
            self.d3d11_tone_gamma_spin.setValue(clamped.d3d11_tone_gamma)
        finally:
            for widget in self._model_preview_setting_widgets():
                widget.blockSignals(False)

    def sync_model_preview_controls(self) -> None:
        self._apply_model_preview_controls(self._read_model_preview_render_settings())

    def set_model_preview_toggle_defaults(
        self,
        *,
        use_textures: bool,
        high_quality: bool,
        persist: bool = False,
    ) -> None:
        current = self.current_model_preview_render_settings()
        current.use_textures_by_default = bool(use_textures)
        current.high_quality_by_default = bool(high_quality)
        self._apply_model_preview_controls(current)
        if persist and self._settings_ready:
            self.schedule_settings_save()

    def current_model_preview_render_settings(self) -> ModelPreviewRenderSettings:
        stored = self._read_model_preview_render_settings()
        return clamp_model_preview_render_settings(
            ModelPreviewRenderSettings(
                use_textures_by_default=self.model_preview_use_textures_checkbox.isChecked(),
                high_quality_by_default=self.model_preview_high_quality_checkbox.isChecked(),
                preview_shadows=self.preview_shadows_checkbox.isChecked(),
                preview_lighting_preset=str(
                    self.preview_lighting_preset_combo.currentData()
                    or ModelPreviewRenderSettings().preview_lighting_preset
                ),
                preview_ambient_occlusion=self.preview_ambient_occlusion_checkbox.isChecked(),
                preview_ground_visible=self.preview_ground_visible_checkbox.isChecked(),
                preview_ground_grid_visible=self.preview_ground_grid_visible_checkbox.isChecked(),
                d3d11_background_color=stored.d3d11_background_color,
                d3d11_grid_color=stored.d3d11_grid_color,
                d3d11_wire_color=stored.d3d11_wire_color,
                d3d11_vertex_color=stored.d3d11_vertex_color,
                d3d11_grid_spacing_scale=stored.d3d11_grid_spacing_scale,
                d3d11_grid_line_count=stored.d3d11_grid_line_count,
                visible_texture_mode=str(
                    self.visible_texture_mode_combo.currentData() or ModelPreviewRenderSettings().visible_texture_mode
                ),
                render_diagnostic_mode=str(
                    self.render_diagnostic_mode_combo.currentData()
                    or ModelPreviewRenderSettings().render_diagnostic_mode
                ),
                d3d11_view_mode=str(
                    self.d3d11_view_mode_combo.currentData() or ModelPreviewRenderSettings().d3d11_view_mode
                ),
                d3d11_normal_y_mode=str(
                    self.d3d11_normal_y_mode_combo.currentData() or ModelPreviewRenderSettings().d3d11_normal_y_mode
                ),
                d3d11_texture_address_mode=str(
                    self.d3d11_texture_address_mode_combo.currentData()
                    or ModelPreviewRenderSettings().d3d11_texture_address_mode
                ),
                alpha_handling_mode=str(
                    self.alpha_handling_combo.currentData() or ModelPreviewRenderSettings().alpha_handling_mode
                ),
                texture_probe_source=str(
                    self.texture_probe_source_combo.currentData() or ModelPreviewRenderSettings().texture_probe_source
                ),
                sampler_probe_mode=str(
                    self.sampler_probe_combo.currentData() or ModelPreviewRenderSettings().sampler_probe_mode
                ),
                diffuse_swizzle_mode=str(
                    self.diffuse_swizzle_combo.currentData() or ModelPreviewRenderSettings().diffuse_swizzle_mode
                ),
                disable_tint=self.disable_tint_checkbox.isChecked(),
                disable_brightness=self.disable_brightness_checkbox.isChecked(),
                disable_uv_scale=self.disable_uv_scale_checkbox.isChecked(),
                force_nearest_no_mipmaps=self.force_nearest_no_mipmaps_checkbox.isChecked(),
                disable_normal_map=self.disable_normal_map_checkbox.isChecked(),
                disable_material_map=self.disable_material_map_checkbox.isChecked(),
                disable_height_map=self.disable_height_map_checkbox.isChecked(),
                disable_all_support_maps=self.disable_all_support_maps_checkbox.isChecked(),
                disable_lighting=self.disable_lighting_checkbox.isChecked(),
                disable_depth_test=self.disable_depth_test_checkbox.isChecked(),
                show_texture_debug_strip=self.show_texture_debug_strip_checkbox.isChecked(),
                d3d11_cull_back_faces=self.d3d11_cull_back_faces_checkbox.isChecked(),
                solo_batch_index=self.solo_batch_spin.value(),
                preview_texture_max_dimension=self.preview_texture_max_dimension_spin.value(),
                low_quality_texture_max_dimension=self.low_quality_texture_max_dimension_spin.value(),
                max_anisotropy=self.max_anisotropy_spin.value(),
                d3d11_mip_lod_bias=self.d3d11_mip_lod_bias_spin.value(),
                ambient_strength=self.ambient_strength_spin.value(),
                diffuse_wrap_bias=self.diffuse_wrap_bias_spin.value(),
                diffuse_light_scale=self.diffuse_light_scale_spin.value(),
                d3d11_light_azimuth_degrees=self.d3d11_light_azimuth_spin.value(),
                d3d11_light_elevation_degrees=self.d3d11_light_elevation_spin.value(),
                orbit_sensitivity=self.orbit_sensitivity_spin.value(),
                pan_sensitivity=self.pan_sensitivity_spin.value(),
                invert_orbit_x=self.invert_orbit_x_checkbox.isChecked(),
                invert_orbit_y=self.invert_orbit_y_checkbox.isChecked(),
                invert_pan_x=self.invert_pan_x_checkbox.isChecked(),
                invert_pan_y=self.invert_pan_y_checkbox.isChecked(),
                # The Settings tab has no control for the camera bindings -- they
                # are edited in Model Preview Settings > Controls -- so carry the
                # stored values through. Omitting them here would silently reset a
                # rebind every time anything else on this tab was saved.
                camera_orbit_modifier=stored.camera_orbit_modifier,
                camera_pan_modifier=stored.camera_pan_modifier,
                camera_middle_drag=stored.camera_middle_drag,
                camera_right_drag=stored.camera_right_drag,
                normal_strength_cap=self.normal_strength_cap_spin.value(),
                normal_strength_floor=self.normal_strength_floor_spin.value(),
                height_effect_max=self.height_effect_max_spin.value(),
                cavity_clamp_min=self.cavity_clamp_min_spin.value(),
                cavity_clamp_max=self.cavity_clamp_max_spin.value(),
                specular_base=self.specular_base_spin.value(),
                specular_min=self.specular_min_spin.value(),
                specular_max=self.specular_max_spin.value(),
                shininess_base=self.shininess_base_spin.value(),
                shininess_min=self.shininess_min_spin.value(),
                shininess_max=self.shininess_max_spin.value(),
                height_shininess_boost=self.height_shininess_boost_spin.value(),
                d3d11_ao_strength=self.d3d11_ao_strength_spin.value(),
                d3d11_roughness_bias=self.d3d11_roughness_bias_spin.value(),
                d3d11_metalness_scale=self.d3d11_metalness_scale_spin.value(),
                d3d11_environment_strength=self.d3d11_environment_strength_spin.value(),
                d3d11_emissive_gain=self.d3d11_emissive_gain_spin.value(),
                d3d11_tone_exposure=self.d3d11_tone_exposure_spin.value(),
                d3d11_tone_contrast=self.d3d11_tone_contrast_spin.value(),
                d3d11_tone_gamma=self.d3d11_tone_gamma_spin.value(),
            )
        )

    def current_theme_key(self) -> str:
        data = self.theme_combo.currentData()
        return str(data) if data is not None else DEFAULT_UI_THEME
    def current_language_code(self) -> str:
        data = self.language_combo.currentData()
        return str(data) if data is not None else "en"

    def current_density_key(self) -> str:
        data = self.density_combo.currentData()
        return str(data) if data is not None else DEFAULT_UI_DENSITY

    def current_ui_font_family(self) -> str:
        data = self.ui_font_family_combo.currentData()
        return str(data) if data is not None else DEFAULT_UI_FONT_FAMILY

    def current_ui_font_size(self) -> int:
        return int(self.ui_font_size_spin.value())

    def current_data_font_size(self) -> int:
        return int(self.data_font_size_spin.value())

    def current_log_font_family(self) -> str:
        data = self.log_font_family_combo.currentData()
        return str(data) if data is not None else DEFAULT_UI_LOG_FONT_FAMILY

    def current_log_font_size(self) -> int:
        return int(self.log_font_size_spin.value())

    def current_log_font_bold(self) -> bool:
        return bool(self.log_font_bold_checkbox.isChecked())

    def current_log_text_style(self) -> str:
        data = self.log_text_style_combo.currentData()
        return str(data) if data is not None else DEFAULT_UI_LOG_TEXT_STYLE

    def current_log_color_scheme(self) -> str:
        data = self.log_color_scheme_combo.currentData()
        return str(data) if data is not None else DEFAULT_UI_LOG_COLOR_SCHEME

    def current_preview_color_scheme(self) -> str:
        data = self.preview_color_scheme_combo.currentData()
        return str(data) if data is not None else DEFAULT_UI_PREVIEW_COLOR_SCHEME
