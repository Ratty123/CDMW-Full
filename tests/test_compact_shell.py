from __future__ import annotations

import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QLabel,
    QMainWindow,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from cdmw.app.events import AppEventBus
from cdmw.services.service_container import ServiceContainer
from cdmw.services.settings_service import create_settings
from cdmw.ui.main_window import MainWindow
from cdmw.ui.settings_tab import SettingsTab
from cdmw.ui.shell.app_context import AppContext
from cdmw.ui.shell.app_startup import read_shell_startup_theme_key
from cdmw.ui.shell.compact.activity import (
    ActivityHistory,
    CompactStatusSnapshot,
    ToolLogAdapter,
    tool_log_adapter_for,
)
from cdmw.ui.shell.compact.drawer import CompactActivityDrawer
from cdmw.ui.shell.compact.config import (
    COMPACT_SHELL_THEME_SETTING,
    COMPACT_SHELL_VARIANT,
    LEGACY_SHELL_VARIANT,
    SHELL_VARIANT_SETTING,
    active_shell_theme_key,
    normalize_shell_variant,
    read_compact_shell_theme_key,
    read_shell_variant,
)
from cdmw.ui.shell.compact.registry import COMPACT_TOOL_SPECS
from cdmw.ui.shell.compact.snapshots import compact_status_snapshot_for
from cdmw.ui.shell.compact.workspace import (
    CompactWorkspace,
    append_compact_activity,
    sync_compact_workspace_selection,
)
from cdmw.ui.shell.lazy_tool_tab import LazyToolTab
from cdmw.ui.shell.theme_controller import (
    _DATA_FONT_CLASS_NAMES,
    _UI_FONT_CLASS_NAMES,
    ThemeControllerMixin,
    apply_window_data_fonts,
)
from cdmw.ui.themes import UI_THEME_SCHEMES, build_app_stylesheet
from cdmw.ui.texture_workflow.job import TextureJob


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_deferred_column_restore_is_cancelled_with_its_tree(tmp_path, monkeypatch):
    import sys
    import shiboken6
    from cdmw.ui.widgets import make_tree_columns_persistent, persistent_tree_column_widths_key

    app = _app()
    settings = create_settings(settings_file_path=tmp_path / 'columns.cfg')
    settings.setValue(persistent_tree_column_widths_key('owned'), '123,234')
    errors = []
    monkeypatch.setattr(sys, 'excepthook', lambda *error: errors.append(error))
    retired = QTreeWidget()
    retired.setColumnCount(2)
    make_tree_columns_persistent(retired, settings, 'owned')
    shiboken6.delete(retired)
    app.processEvents()
    assert not errors
    current = QTreeWidget()
    current.setColumnCount(2)
    try:
        make_tree_columns_persistent(current, settings, 'owned')
        app.processEvents()
        assert [current.columnWidth(index) for index in range(2)] == [123, 234]
    finally:
        shiboken6.delete(current)


def _button_text_fits(button) -> bool:
    visible_text = button.text().replace("&&", "\0").replace("&", "").replace("\0", "&")
    text_width = button.fontMetrics().horizontalAdvance(visible_text)
    icon_width = button.iconSize().width() + 6 if not button.icon().isNull() else 0
    return text_width + icon_width + 12 <= button.width()


def _bind_feature_test_owner(owner):
    owner.shell = owner
    owner.archive = owner
    owner.textures = owner
    owner.job = TextureJob()
    return owner


class _CompactOwner(QMainWindow):
    def __init__(self, settings) -> None:
        super().__init__()
        _bind_feature_test_owner(self)
        self.settings = settings
        self.requested_keys: list[str] = []
        menu_bar = self.menuBar()
        self.profile_menu = menu_bar.addMenu("Profile")
        self.export_profile_action = self.profile_menu.addAction("Export Profile...")
        self.import_profile_action = self.profile_menu.addAction("Import Profile...")
        self.window_menu = menu_bar.addMenu("Window")
        self.detach_current_tab_action = self.window_menu.addAction("Detach Current Tool")
        self.attach_current_tool_action = self.window_menu.addAction("Reattach Current Tool")
        self.attach_all_tools_action = self.window_menu.addAction("Reattach All Tools")
        self.help_menu = menu_bar.addMenu("Help")
        self.open_documentation_action = self.help_menu.addAction("Documentation")
        self.report_problem_action = self.help_menu.addAction("Report a Problem...")
        self.export_diagnostics_action = self.help_menu.addAction("Export Diagnostics...")
        self.copy_problem_summary_action = self.help_menu.addAction("Copy Latest Problem Summary")
        self.open_crash_reports_action = self.help_menu.addAction("Open Crash Reports Folder")
        self.open_about_action = menu_bar.addAction("About")
        self.open_settings_action = menu_bar.addAction("Settings")
        self.mod_package_tool_action = menu_bar.addAction("Retrofit/Repackage Mods")
        self.support_corner_button = QPushButton("Support Me")
        self.archive_scan_progress_label = QLabel("Ready")
        self.archive_scan_progress_bar = QProgressBar()
        self.archive_cache_status_chip = QLabel("Cache: Unknown")
        self.archive_log_view = QPlainTextEdit()
        self.clear_archive_scan_log = self.archive_log_view.clear
        self._tool_widgets_by_key: dict[str, object] = {}

    def _activate_tool_key(self, key: str) -> None:
        self.requested_keys.append(key)


def test_shell_setting_normalization_and_shared_theme(tmp_path: Path) -> None:
    settings = create_settings(settings_file_path=tmp_path / "compact-settings.cfg")
    assert read_shell_variant(settings) == COMPACT_SHELL_VARIANT

    for retired in (LEGACY_SHELL_VARIANT, "classic", "Classic Workspace", "future-shell"):
        settings.setValue(SHELL_VARIANT_SETTING, retired)
        assert normalize_shell_variant(retired) == COMPACT_SHELL_VARIANT
        assert read_shell_variant(settings) == COMPACT_SHELL_VARIANT
        assert settings.value(SHELL_VARIANT_SETTING) == COMPACT_SHELL_VARIANT

    settings.setValue("appearance/theme", "graphite")

    assert normalize_shell_variant(None) == COMPACT_SHELL_VARIANT
    assert read_shell_variant(settings) == COMPACT_SHELL_VARIANT
    assert read_compact_shell_theme_key(settings) == "graphite"
    assert active_shell_theme_key(settings) == "graphite"

    settings.setValue(SHELL_VARIANT_SETTING, COMPACT_SHELL_VARIANT)
    settings.setValue(COMPACT_SHELL_THEME_SETTING, "crimson_desert")
    assert active_shell_theme_key(settings) == "graphite"
    assert read_shell_startup_theme_key(settings) == "graphite"
    assert settings.value("appearance/theme") == "graphite"

    settings.remove("appearance/theme")
    assert read_compact_shell_theme_key(settings) == "crimson_desert"
    assert active_shell_theme_key(settings, COMPACT_SHELL_VARIANT) == "crimson_desert"


def test_compact_registry_has_one_textures_workspace() -> None:
    assert len(COMPACT_TOOL_SPECS) == 14
    assert len({spec.key for spec in COMPACT_TOOL_SPECS}) == len(COMPACT_TOOL_SPECS)
    assert [(spec.category, spec.label) for spec in COMPACT_TOOL_SPECS] == [
        ("Find", "Browse Archives"),
        ("Find", "Model Library"),
        ("Make", "Create New Item"),
        ("Make", "Mesh Editor"),
        ("Make", "Textures"),
        ("Make", "Item Icons"),
        ("Make", "Motion & Combat"),
        ("Make", "Audio & Voiceover"),
        ("Make", "Edit Translations"),
        ("My mods", "Drafts & Mods"),
        ("My mods", "Mod Management"),
        ("Look things up", "Asset Research"),
        ("Look things up", "Search File Text"),
        ("Look things up", "Inspect File Formats"),
    ]


def test_compact_model_library_uses_a_scroll_safe_control_lane_and_adjacent_details(
    tmp_path: Path,
) -> None:
    app = _app()
    from cdmw.ui.model_library import ModelLibraryTab

    settings = create_settings(settings_file_path=tmp_path / "model-library-settings.cfg")
    tab = ModelLibraryTab(settings=settings, base_dir=tmp_path)
    try:
        controls = tab.findChild(QScrollArea, "ModelLibraryControlsScroll")
        assert controls is not None
        assert controls.minimumWidth() == 256
        assert tab._model_library_preview_panel.isAncestorOf(tab.selection_group)

        for width, height in ((1432, 881), (1120, 780), (880, 660)):
            tab.resize(width, height)
            tab.show()
            app.processEvents()

            app.processEvents()
            app.processEvents()

            tab._set_active_results_view("local", persist=False)
            app.processEvents()
            assert controls.horizontalScrollBar().maximum() == 0
            assert 256 <= tab._model_library_splitter.sizes()[0] <= 300
            assert tab._model_library_preview_panel.isAncestorOf(tab.selection_group)
            tab._update_selection_state()
            assert tab.download_button.text() == "Download Checked"
            tab._set_active_results_view("mirror", persist=False)
            assert tab.apply_results_query_button.text() == "Search"
            visible_buttons = [
                button
                for button in tab.findChildren(QPushButton)
                if button.text().strip() and button.isVisibleTo(tab)
            ]
            assert visible_buttons
            assert all(_button_text_fits(button) for button in visible_buttons)

        splitters = tab.findChildren(QSplitter)
        assert [splitter.objectName() for splitter in splitters] == [
            "ModelLibraryWorkspaceSplitter",
            "ModelLibraryContentSplitter",
        ]
    finally:
        tab.close()
        tab.deleteLater()
        app.processEvents()


def test_compact_theme_payload_applies_the_shared_application_theme() -> None:
    owner = type(
        "ThemeOwner",
        (),
        {"is_compact_shell": True, "current_theme_key": "crimson_desert"},
    )()
    payload = ThemeControllerMixin._normalize_appearance_change_payload(
        owner,
        {
            "theme_key": "graphite",
            "changed": ("theme",),
            "requires_theme_apply": True,
        },
    )

    assert payload["changed"] == ("theme",)
    assert payload["theme_key"] == "graphite"
    assert payload["requires_theme_apply"]


def test_activity_history_coalesces_and_caps_events() -> None:
    assert ActivityHistory().capacity == 2000
    history = ActivityHistory(capacity=3, coalesce_ms=250)
    started = datetime(2026, 8, 26, 12, 0, 0)
    history.append("Scanning", tool_key="archive_browser", timestamp=started)
    history.append(
        "Scanning",
        tool_key="archive_browser",
        timestamp=started + timedelta(milliseconds=240),
    )
    assert len(history.events) == 1
    history.append("One", timestamp=started + timedelta(seconds=1))
    history.append("Two", timestamp=started + timedelta(seconds=2))
    history.append("Three", timestamp=started + timedelta(seconds=3))
    assert [event.message for event in history.events] == ["One", "Two", "Three"]


def test_tool_log_adapter_reuses_the_existing_document() -> None:
    _app()
    owner = _bind_feature_test_owner(type("Owner", (), {})())
    owner.archive_log_view = QPlainTextEdit()
    owner.archive_log_view.setPlainText("Existing archive log")
    owner.clear_archive_scan_log = owner.archive_log_view.clear
    adapter = tool_log_adapter_for(owner, "archive_browser")

    assert adapter.document is owner.archive_log_view.document()
    assert adapter.copy() == "Existing archive log"
    assert _app().clipboard().text() == "Existing archive log"
    adapter.clear()
    assert owner.archive_log_view.toPlainText() == ""

    new_item_tab = QWidget()
    new_item_tab.log = QPlainTextEdit(new_item_tab)
    new_item_tab.log.setPlainText("Reading archives for New Item...")
    owner._tool_widgets_by_key = {"new_item_studio": new_item_tab}
    new_item_adapter = tool_log_adapter_for(owner, "new_item_studio")

    assert new_item_adapter.document is new_item_tab.log.document()
    assert new_item_adapter.text() == "Reading archives for New Item..."
    output_panel = QWidget(new_item_tab)
    output_panel.log = QPlainTextEdit(output_panel)
    output_panel.log.setDocument(new_item_tab.log.document())
    output_panel.log.appendPlainText("Export complete")
    assert new_item_adapter.text().endswith("Export complete")
    new_item_adapter.clear()
    assert output_panel.log.toPlainText() == ""  # type: ignore[attr-defined]


def test_drawer_switch_and_append_do_not_materialize_the_tool_log(monkeypatch):
    app = _app()
    host = QWidget()
    drawer = CompactActivityDrawer(ActivityHistory(parent=host), host)
    source = QPlainTextEdit(host)
    source.setPlainText("Prepared texture\n" * 20000)
    adapter = ToolLogAdapter("model", "Model", source.document())
    original_text = ToolLogAdapter.text
    calls = []

    def text(current):
        calls.append(current.tool_key)
        return original_text(current)

    monkeypatch.setattr(ToolLogAdapter, "text", text)
    try:
        drawer.tabs.setCurrentIndex(1)
        for _ in range(20):
            drawer.set_tool_log(adapter)
            source.appendPlainText("Another texture")
        assert not calls
        assert drawer._tool_log_binding.source_document is source.document()
        assert drawer.tool_log_view.toPlainText() == source.toPlainText()
        assert drawer.tool_log_stack.currentWidget() is drawer.tool_log_view
        assert drawer.copy_button.isEnabled() and drawer.clear_button.isEnabled()
        drawer._copy_current_view()
        assert calls == ["model"]
        assert app.clipboard().text() == source.toPlainText()
        drawer._clear_current_view()
        assert source.document().isEmpty()
        assert not drawer.copy_button.isEnabled() and not drawer.clear_button.isEnabled()
        source.setPlainText(" \n\t\u00a0")
        assert drawer.tool_log_stack.currentWidget() is drawer.tool_log_empty_label
        assert drawer.copy_button.isEnabled()  # Whitespace can still be copied/cleared.
        source.appendPlainText("Visible status")
        assert drawer.tool_log_stack.currentWidget() is drawer.tool_log_view
    finally:
        drawer.set_tool_log(ToolLogAdapter("", ""))
        host.deleteLater()
        app.processEvents()


def test_compact_status_snapshots_cover_all_tools_without_constructing_lazy_tabs() -> None:
    _app()
    owner = _bind_feature_test_owner(QWidget())
    owner._tool_widgets_by_key = {}
    constructed: list[str] = []
    containers: list[LazyToolTab] = []
    for spec in COMPACT_TOOL_SPECS:
        container = LazyToolTab(
            lambda key=spec.key: constructed.append(key) or QWidget()
        )
        container.setParent(owner)
        owner._tool_widgets_by_key[spec.key] = container
        containers.append(container)

    first = [compact_status_snapshot_for(owner, spec.key) for spec in COMPACT_TOOL_SPECS]
    second = [compact_status_snapshot_for(owner, spec.key) for spec in COMPACT_TOOL_SPECS]

    assert [snapshot.tool_key for snapshot in first] == [spec.key for spec in COMPACT_TOOL_SPECS]
    assert [snapshot.label for snapshot in first] == [spec.label for spec in COMPACT_TOOL_SPECS]
    assert first == second
    assert constructed == []
    assert all(container.widget_if_created() is None for container in containers)
    owner.deleteLater()
    _app().processEvents()


def test_compact_status_snapshots_render_representative_existing_facts() -> None:
    _app()
    owner = _bind_feature_test_owner(QWidget())
    owner._tool_widgets_by_key = {}

    owner.archive_entries = list(range(10))
    owner.archive_filtered_entries = list(range(4))
    owner.archive_tree = QTreeWidget(owner)
    owner.archive_tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
    for index in range(4):
        item = QTreeWidgetItem([f"File {index}"])
        owner.archive_tree.addTopLevelItem(item)
        item.setSelected(index < 2)

    owner.total_files_value = QLabel("10", owner)
    owner.converted_value = QLabel("6", owner)
    owner.skipped_value = QLabel("1", owner)
    owner.failed_value = QLabel("1", owner)

    new_item = QWidget(owner)
    new_item._current_step = 3
    new_item.pages = QStackedWidget(new_item)
    for _index in range(7):
        new_item.pages.addWidget(QWidget())
    new_item.controller = SimpleNamespace(busy=True)
    new_item._pending_template = None
    new_item._pending_model_import = object()
    owner._tool_widgets_by_key["new_item_studio"] = new_item

    mesh_editor = QWidget(owner)
    mesh_editor.current_edit_mode = "edit"
    mesh_editor.current_selection_mode = "brush"
    mesh_editor.current_selection_empty = False
    owner._tool_widgets_by_key["mesh_editor"] = mesh_editor

    assert compact_status_snapshot_for(owner, "archive_browser").facts == (
        "2 selected",
        "4/10 files",
    )
    assert compact_status_snapshot_for(owner, "textures").facts == ("Edit", "0 textures", "0 selected")
    assert compact_status_snapshot_for(owner, "new_item_studio").facts == (
        "Step 4/7",
        "Working",
        "1 pending",
    )
    assert compact_status_snapshot_for(owner, "mesh_editor").facts == (
        "Edit mode",
        "Brush selection",
        "Selection active",
    )
    owner.deleteLater()
    _app().processEvents()


def test_browse_archives_counts_the_files_the_archive_index_holds() -> None:
    _app()
    owner = _bind_feature_test_owner(QWidget())
    owner._tool_widgets_by_key = {}
    owner.archive_entries = owner.archive_filtered_entries = ()
    owner.archive_remote_total_matches = 1_204_511
    assert compact_status_snapshot_for(owner, "archive_browser").facts == ("1,204,511 files",)
    owner.deleteLater()
    _app().processEvents()


def test_compact_workspace_refreshes_bottom_status_and_retains_explicit_snapshot(
    tmp_path: Path,
) -> None:
    app = _app()
    settings = create_settings(settings_file_path=tmp_path / "snapshot-settings.cfg")
    owner = _CompactOwner(settings)
    owner.archive_entries = list(range(5))
    owner.archive_filtered_entries = list(range(2))
    owner.archive_tree = QTreeWidget(owner)
    workspace = CompactWorkspace(owner, QTabWidget())
    owner.setCentralWidget(workspace)

    workspace.set_active_tool("archive_browser")
    assert workspace.status_strip.snapshot_label.text() == "Browse Archives  |  2/5 files"
    owner.archive_filtered_entries.append(2)
    workspace.append_activity("Filter updated", tool_key="archive_browser")
    assert workspace.status_strip.snapshot_label.text() == "Browse Archives  |  3/5 files"

    workspace.set_active_tool("format_explorer")
    workspace.append_activity("Format list refreshed", tool_key="format_explorer")
    assert workspace.status_strip.snapshot_label.text() == (
        "Inspect File Formats  |  Format list refreshed"
    )

    workspace.set_status_snapshot(
        CompactStatusSnapshot(
            tool_key="archive_browser",
            label="Browse Archives",
            facts=("Pinned selection",),
        )
    )
    owner.archive_filtered_entries.append(3)
    workspace.append_activity("Another filter update", tool_key="archive_browser")
    workspace.set_active_tool("archive_browser")
    assert workspace.status_strip.snapshot_label.text() == (
        "Browse Archives  |  Pinned selection"
    )

    owner.close()
    owner.deleteLater()
    app.processEvents()


def test_compact_activity_and_selection_helpers_are_classic_noops() -> None:
    owner = _bind_feature_test_owner(SimpleNamespace(compact_workspace=None))

    append_compact_activity(owner, "Classic status", tool_key="archive_browser")

    assert sync_compact_workspace_selection(owner, "archive_browser") == ""


def test_compact_workspace_executes_rail_footer_status_and_drawer_contracts(tmp_path: Path, monkeypatch) -> None:
    from PySide6.QtGui import QDesktopServices

    app = _app()
    settings = create_settings(settings_file_path=tmp_path / "rail-settings.cfg")
    settings.setValue("preferences/show_asset_research", True)
    owner = _CompactOwner(settings)
    main_tabs = QTabWidget()
    main_tabs.addTab(QLabel("Tool"), "Tool")
    workspace = CompactWorkspace(owner, main_tabs)
    owner.setCentralWidget(workspace)
    owner.resize(1120, 720)
    owner.show()
    app.processEvents()

    assert workspace.rail.width() == workspace.rail.sizeHint().width()
    assert set(workspace.rail.tool_buttons) == {spec.key for spec in COMPACT_TOOL_SPECS}
    row = workspace.rail.tool_buttons["archive_browser"]
    QTest.mouseClick(row, Qt.LeftButton)
    assert owner.requested_keys == ["archive_browser"]
    assert row.isChecked()
    assert row.focusPolicy() == Qt.StrongFocus
    row.setFocus()
    QTest.keyClick(row, Qt.Key_Space)
    assert owner.requested_keys == ["archive_browser", "archive_browser"]
    for spec in COMPACT_TOOL_SPECS[1:]:
        QTest.mouseClick(workspace.rail.tool_buttons[spec.key], Qt.LeftButton)
    assert owner.requested_keys[2:] == [spec.key for spec in COMPACT_TOOL_SPECS[1:]]

    find_header = workspace.rail.category_headers["Find"]
    find_header.setFocus()
    QTest.keyClick(find_header, Qt.Key_Space)
    app.processEvents()
    assert not find_header.isChecked()
    assert str(settings.value("ui/compact_rail/categories/find/expanded")).lower() in {
        "false",
        "0",
    }
    reloaded_settings = create_settings(settings_file_path=tmp_path / "rail-settings.cfg")
    assert str(
        reloaded_settings.value("ui/compact_rail/categories/find/expanded")
    ).lower() in {"false", "0"}
    # The rows take their look from the application's one style sheet, not from a sheet of their own.
    assert workspace.rail.styleSheet() == ""
    assert all(
        f'QToolButton[compactToolRow="true"]{state}' in build_app_stylesheet("graphite")
        for state in (":hover", ":pressed", ":disabled", ":checked", ":focus")
    )
    disabled_tool = QLabel("Disabled")
    disabled_tool.setEnabled(False)
    owner._tool_widgets_by_key["archive_browser"] = disabled_tool
    workspace.refresh_tool_enabled_states()
    assert not row.isEnabled()
    disabled_tool.setEnabled(True)
    workspace.refresh_tool_enabled_states()
    assert row.isEnabled()

    assert workspace.rail.settings_button.defaultAction() is owner.open_settings_action
    opened_urls = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened_urls.append(url.toString()) or True)
    discord = workspace.rail.discord_button
    assert discord.text() == discord.accessibleName() == "Discord"
    assert not discord.isCheckable()
    QTest.mouseClick(discord, Qt.LeftButton)
    discord.setFocus()
    QTest.keyClick(discord, Qt.Key_Space)
    assert opened_urls == ["https://discord.gg/Ucyp39ayUX"] * 2
    assert workspace.rail.help_button.menu() is owner.help_menu
    assert workspace.rail.support_button is owner.support_corner_button
    assert owner.profile_menu.menuAction() in workspace.rail.overflow_menu.actions()
    assert owner.window_menu.menuAction() in workspace.rail.overflow_menu.actions()
    assert owner.report_problem_action not in workspace.rail.overflow_menu.actions()
    assert workspace.rail.report_problem_button.defaultAction() is owner.report_problem_action
    assert owner.report_problem_action in owner.help_menu.actions()
    assert not workspace.rail.report_problem_button.icon().pixmap(18, 18).isNull()
    report_requests = []
    owner.report_problem_action.triggered.connect(lambda checked=False: report_requests.append(checked))
    QTest.mouseClick(workspace.rail.report_problem_button, Qt.LeftButton)
    assert report_requests == [False]
    assert owner.mod_package_tool_action not in workspace.rail.overflow_menu.actions()
    assert workspace.status_strip.ready_label is owner.archive_scan_progress_label
    assert workspace.status_strip.progress_bar is owner.archive_scan_progress_bar
    assert workspace.status_strip.cache_label is owner.archive_cache_status_chip
    assert workspace.status_strip.progress_bar.size().width() == 76
    assert workspace.status_strip.progress_bar.size().height() == 10
    assert workspace.status_strip.height() == 30
    assert workspace.rail.support_button.isFlat()
    footer = workspace.rail.settings_button.parentWidget()
    assert footer is not None
    assert footer.height() <= 193
    assert footer.layout().indexOf(workspace.rail.discord_button) == (
        footer.layout().indexOf(workspace.rail.help_button) - 1
    )
    assert footer.layout().indexOf(workspace.rail.report_problem_button) == (
        footer.layout().indexOf(workspace.rail.support_button) + 1
    )
    shell_buttons = [
        *workspace.rail.tool_buttons.values(),
        workspace.rail.settings_button,
        workspace.rail.discord_button,
        workspace.rail.help_button,
        workspace.rail.support_button,
        workspace.rail.report_problem_button,
        workspace.rail.overflow_button,
        workspace.status_strip.activity_button,
    ]
    for width, height in ((1672, 941), (1360, 840), (1120, 720)):
        owner.resize(width, height)
        app.processEvents()
        assert all(_button_text_fits(button) for button in shell_buttons)
    assert workspace.drawer.isHidden()
    QTest.mouseClick(workspace.status_strip.activity_button, Qt.LeftButton)
    app.processEvents()
    assert workspace.drawer.isVisible()
    workspace.append_activity("Ready", tool_key="archive_browser")
    # The drawer renders on a 40 ms timer; after other test files the event loop can run it
    # later than a fixed wait, so wait for the text with a deadline instead.
    deadline = time.monotonic() + 3.0
    while "Ready" not in workspace.drawer.activity_view.toPlainText() and time.monotonic() < deadline:
        QTest.qWait(20)
    assert workspace.activity_history.events[-1].message == "Ready"
    assert "Ready" in workspace.drawer.activity_view.toPlainText()
    QTest.mouseClick(workspace.drawer.copy_button, Qt.LeftButton)
    assert "Ready" in app.clipboard().text()
    QTest.mouseClick(workspace.drawer.clear_button, Qt.LeftButton)
    assert workspace.activity_history.events == ()

    workspace.set_active_tool("archive_browser")
    assert workspace.drawer._tool_adapter.document is owner.archive_log_view.document()
    assert workspace.drawer.tool_log_empty_label.text() == "This tool's log is empty."
    owner.archive_log_view.setPlainText("Archive detail")
    workspace.drawer.tabs.setCurrentIndex(1)
    app.processEvents()
    QTest.mouseClick(workspace.drawer.copy_button, Qt.LeftButton)
    assert app.clipboard().text() == "Archive detail"
    QTest.mouseClick(workspace.drawer.clear_button, Qt.LeftButton)
    assert owner.archive_log_view.toPlainText() == ""

    owner.close()
    owner.deleteLater()
    app.processEvents()


def test_discord_icon_stays_crisp_and_readable_when_switching_themes(tmp_path: Path) -> None:
    from math import ceil
    from PySide6.QtCore import QPoint, QSize
    from cdmw.ui.themes import build_app_palette, build_app_stylesheet

    app = _app()
    previous_palette, previous_stylesheet = app.palette(), app.styleSheet()
    owner = _CompactOwner(create_settings(settings_file_path=tmp_path / "discord-themes.cfg"))
    workspace = CompactWorkspace(owner, QTabWidget())
    owner.setCentralWidget(workspace)
    owner.resize(1120, 720)
    owner.show()

    def luminance(color):
        channels = (color.redF(), color.greenF(), color.blueF())
        linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
        return sum(weight * value for weight, value in zip((0.2126, 0.7152, 0.0722), linear))

    try:
        for theme_key in UI_THEME_SCHEMES:
            app.setPalette(build_app_palette(theme_key))
            app.setStyleSheet(build_app_stylesheet(theme_key))
            workspace.refresh_palette()
            app.processEvents()
            button = workspace.rail.discord_button
            sample = button.mapTo(owner, QPoint(button.width() - 12, button.height() // 2))
            background = luminance(owner.grab().toImage().pixelColor(sample))
            for scale in (1.0, 1.25, 2.0, 3.0):
                pixmap = button.icon().pixmap(QSize(18, 18), scale)
                assert not pixmap.isNull(), theme_key
                assert pixmap.width() == pixmap.height() == ceil(18 * scale)
                assert pixmap.devicePixelRatio() == scale
                image = pixmap.toImage()
                solid = [image.pixelColor(x, y) for y in range(image.height()) for x in range(image.width())
                         if image.pixelColor(x, y).alpha() == 255]
                assert len(solid) > 30 * scale * scale, theme_key
                assert len({color.name() for color in solid}) == 1
                assert solid[0].name() in {"#000000", "#ffffff"}
                foreground = luminance(solid[0])
                assert (max(background, foreground) + 0.05) / (min(background, foreground) + 0.05) >= 4.5, theme_key
    finally:
        owner.close()
        owner.deleteLater()
        app.processEvents()
        app.setPalette(previous_palette)
        app.setStyleSheet(previous_stylesheet)


def test_compact_drawer_follows_appearance_log_font_across_tool_switches(tmp_path: Path) -> None:
    app = _app()
    settings = create_settings(settings_file_path=tmp_path / "drawer-font-settings.cfg")
    settings.setValue("appearance/log_font_size", 16)
    host = QWidget()
    drawer = CompactActivityDrawer(ActivityHistory(parent=host), host)

    class _PreviewFontTarget:
        def apply_font_preferences(self, _font, *, preserve_size: bool = False) -> None:
            assert not preserve_size

    class _Highlighter:
        def set_bold_enabled(self, _enabled: bool) -> None:
            pass

        def set_highlight_style(self, _style: str) -> None:
            pass

        def set_color_scheme(self, _scheme: str) -> None:
            pass

    window = SimpleNamespace(
        settings=settings,
        log_view=QPlainTextEdit(host),
        archive_log_view=QPlainTextEdit(host),
        archive_preview_text_edit=_PreviewFontTarget(),
        archive_preview_info_edit=_PreviewFontTarget(),
        archive_preview_details_edit=_PreviewFontTarget(),
        log_highlighter=_Highlighter(),
        archive_log_highlighter=_Highlighter(),
        compact_workspace=SimpleNamespace(drawer=drawer),
    )

    _bind_feature_test_owner(window)
    try:
        apply_window_data_fonts(window)  # type: ignore[arg-type]

        assert drawer.activity_view.font().pointSize() == 16
        assert drawer.activity_view.document().defaultFont().pointSize() == 16
        assert drawer.tool_log_view.font().pointSize() == 16
        assert drawer.tool_log_view.document().defaultFont().pointSize() == 16

        first_tool_log = QPlainTextEdit(host)
        first_tool_log.setPlainText("first tool")
        first_tool_document = first_tool_log.document()
        drawer.set_tool_log(ToolLogAdapter("first", "First", first_tool_document))
        assert drawer._tool_log_binding.source_document is first_tool_document
        assert drawer.tool_log_view.document().defaultFont().pointSize() == 16

        settings.setValue("appearance/log_font_size", 13)
        apply_window_data_fonts(window)  # type: ignore[arg-type]
        assert drawer.tool_log_view.document().defaultFont().pointSize() == 13

        second_tool_log = QPlainTextEdit(host)
        second_tool_log.setPlainText("second tool")
        second_tool_document = second_tool_log.document()
        drawer.set_tool_log(ToolLogAdapter("second", "Second", second_tool_document))
        assert drawer._tool_log_binding.source_document is second_tool_document
        assert drawer.tool_log_view.font().pointSize() == 13
        assert drawer.tool_log_view.document().defaultFont().pointSize() == 13
    finally:
        drawer.set_tool_log(ToolLogAdapter("", ""))
        host.close()
        host.deleteLater()
        app.processEvents()


def test_settings_combines_layout_and_shared_theme_under_appearance(tmp_path: Path) -> None:
    app = _app()
    settings = create_settings(settings_file_path=tmp_path / "settings-tab.cfg")
    settings.setValue("appearance/theme", "graphite")
    settings.setValue(SHELL_VARIANT_SETTING, "classic")
    tab = SettingsTab(
        settings=settings,
        theme_key="graphite",
    )
    emitted: list[dict[str, object]] = []
    tab.appearance_changed.connect(emitted.append)
    nav_keys = [
        str(tab.section_nav_list.item(row).data(Qt.UserRole))
        for row in range(tab.section_nav_list.count())
    ]
    assert "appearance" in nav_keys
    assert "layout" not in nav_keys
    appearance_form = tab.appearance_group.layout()
    assert appearance_form.labelForField(tab.application_layout_combo) is None
    assert appearance_form.labelForField(tab.theme_combo).text() == "Theme"
    assert tab.application_layout_combo.isHidden()
    assert tab.application_layout_restart_label.isHidden()
    assert tab.application_layout_combo.findData(LEGACY_SHELL_VARIANT) == -1
    assert not hasattr(tab, "compact_shell_theme_combo")
    alternate_theme = next(key for key in UI_THEME_SCHEMES if key != "graphite")
    index = tab.theme_combo.findData(alternate_theme)
    tab.theme_combo.setCurrentIndex(index)
    tab.flush_settings_save()
    app.processEvents()

    assert [payload["theme_key"] for payload in emitted] == [alternate_theme]
    assert emitted[0]["changed"] == ("theme",)
    assert settings.value(SHELL_VARIANT_SETTING) == COMPACT_SHELL_VARIANT
    assert settings.value("appearance/theme") == alternate_theme
    assert settings.value(COMPACT_SHELL_THEME_SETTING) is None
    tab.deleteLater()
    app.processEvents()


def test_real_main_window_compact_wrapper_preserves_tool_authority(tmp_path: Path) -> None:
    app = _app()
    original_font = app.font()
    original_class_fonts = {
        class_name: app.font(class_name)
        for class_name in (*_UI_FONT_CLASS_NAMES, *_DATA_FONT_CLASS_NAMES)
    }
    original_palette = app.palette()
    original_stylesheet = app.styleSheet()
    settings = create_settings(settings_file_path=tmp_path / "compact-main-window.cfg")
    settings.setValue(SHELL_VARIANT_SETTING, COMPACT_SHELL_VARIANT)
    settings.setValue(COMPACT_SHELL_THEME_SETTING, "graphite")
    settings.setValue("appearance/theme", "crimson_desert")
    context = AppContext(
        settings=settings,
        services=ServiceContainer.create_default(settings=settings),
        event_bus=AppEventBus(),
    )
    with patch.dict(os.environ, {"CDMW_GUI_STARTUP_SMOKE": "1"}):
        window = MainWindow(app_context=context)
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.show()
        app.processEvents()
    try:
        assert window.is_compact_shell
        assert window.compact_workspace is not None
        assert window.menuBar().isHidden()
        assert window.main_tabs is window.tool_stack
        assert window.tool_stack.objectName() == "ToolContentStack"
        assert not hasattr(window, "assets_tabs")
        assert not hasattr(window, "texture_tabs")
        assert not hasattr(window, "tools_tabs")
        assert set(window._tool_widgets_by_key) >= {spec.key for spec in COMPACT_TOOL_SPECS}
        assert "format_explorer" not in window._detachable_tool_order
        assert "translation_studio" not in window._detachable_tool_order
        assert window._tool_key_for_widget(window.format_explorer_tab) == "format_explorer"
        assert window._tool_key_for_widget(window.translation_studio_tab) == "translation_studio"
        assert window.compact_workspace.rail.tool_buttons["archive_browser"].isChecked()

        # Mod Management is enabled again since 225b8c4c (.cditem packages). Opening it, and the
        # retired repackage route landing on it, are tests/test_mod_management_navigation.py's.
        assert window.compact_workspace.rail.tool_buttons["mod_management"].isEnabled()
        assert window.mod_management_tab.widget_if_created() is None  # nothing built before it is opened
        assert window.mod_package_retrofit_tab is window.mod_management_tab
        assert 'mod_package_retrofit' not in window._tool_widgets_by_key
        assert window._tool_key_for_widget(window._current_navigation_widget()) == "archive_browser"

        window._activate_tool_key("format_explorer")
        deadline = time.monotonic() + 4.0
        while window.format_explorer_tab.widget_if_created() is None and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.001)
        assert window._tool_key_for_widget(window._current_navigation_widget()) == "format_explorer"
        assert window.compact_workspace.rail.tool_buttons["format_explorer"].isChecked()
        format_panel = window.format_explorer_tab.widget_if_created()
        assert format_panel is not None
        format_panel.search_box.setText(".wem")
        link = format_panel.table.cellWidget(0, 5)
        assert isinstance(link, QLabel)
        link.linkActivated.emit("cdmw-tool:archive_browser")
        app.processEvents()
        assert window._tool_key_for_widget(window._current_navigation_widget()) == "archive_browser"
        assert window.compact_workspace.rail.tool_buttons["archive_browser"].isChecked()

        window._activate_tool_key("mesh_editor")
        deadline = time.monotonic() + 4.0
        while window.mesh_editor_tab.widget_if_created() is None and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.001)
        mesh_editor = window.mesh_editor_tab.widget_if_created()
        assert mesh_editor is not None
        assert mesh_editor.standalone_workspace.native_host_frame._theme_key == "crimson_desert"

        compact_theme = next(
            key
            for key in UI_THEME_SCHEMES
            if key not in {"crimson_desert", "graphite"}
        )
        window.settings_tab.theme_combo.setCurrentIndex(
            window.settings_tab.theme_combo.findData(compact_theme)
        )
        deadline = time.monotonic() + 4.0
        while (
            (
                window.current_theme_key != compact_theme
                or mesh_editor.theme_key != compact_theme
                or settings.value("appearance/theme") != compact_theme
            )
            and time.monotonic() < deadline
        ):
            QTest.qWait(40)
        assert window.current_theme_key == compact_theme
        assert window.compact_workspace.status_strip.progress_bar.height() == 10
        assert settings.value("appearance/theme") == compact_theme
        assert settings.value(COMPACT_SHELL_THEME_SETTING) == "graphite"

        assert mesh_editor.theme_key == compact_theme
        assert mesh_editor.standalone_workspace.native_host_frame._theme_key == compact_theme

        archive_widget = window.archive_browser_tab
        window._detach_tool_key("archive_browser")
        app.processEvents()
        assert window._tool_widgets_by_key["archive_browser"] is archive_widget
        assert window._detached_tool_windows["archive_browser"].windowTitle() == "Browse Archives"
        assert window.compact_workspace.rail.tool_buttons["archive_browser"].isChecked()
        window._attach_detached_tool("archive_browser")
        app.processEvents()
        assert window._tool_widgets_by_key["archive_browser"] is archive_widget
        assert window.tool_stack.indexOf(archive_widget) >= 0
        assert window.compact_workspace.rail.tool_buttons["archive_browser"].isChecked()
        assert (
            window.compact_workspace.drawer._tool_adapter.document
            is window.archive.archive_log_view.document()
        )
    finally:
        window._finalize_close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.setPalette(original_palette)
        app.setStyleSheet(original_stylesheet)
        app.setFont(original_font)
        for class_name, class_font in original_class_fonts.items():
            app.setFont(class_font, class_name)
        app.processEvents()
