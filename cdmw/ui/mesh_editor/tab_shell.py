from __future__ import annotations

import time
from typing import Mapping, Optional

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel,
    QPlainTextEdit, QPushButton, QSizePolicy, QTabWidget, QVBoxLayout, QWidget,
)

from cdmw.ui.archive_browser.static_replacement_viewport_display_modes import (
    MESH_PREVIEW_TEXTURED_DISPLAY_MODES,
    normalize_mesh_preview_display_mode,
    untextured_fallback_display_mode,
)
from cdmw.ui.shell.settings_bridge import read_bool_setting
from cdmw.ui.mesh_editor import tab_dotnet_material_commit as _material_commit

from cdmw.ui.mesh_editor.tab_compat import facade_globals as _tab
from cdmw.ui.mesh_editor.tab_dotnet_session_events import (
    MeshEditorDotNetSessionEventMixin,
)
from cdmw.ui.mesh_editor.tab_shell_package_state import MeshEditorTabShellPackageStateMixin
from cdmw.ui.mesh_editor.tab_support import (
    STANDALONE_NATIVE_TOOL_STATE as _STANDALONE_NATIVE_TOOL_STATE,
    _mesh_editor_tab_index,
)
from cdmw.ui.mesh_editor.tab_shell_runtime import MeshEditorTabShellRuntimeMixin

#: Marks naming the tab an object's signals are already connected to.
_SHARED_DOTNET_WIRED_MARK = "_mesh_editor_shared_dotnet_wired_to"
_NATIVE_PART_EVENTS_WIRED_MARK = "_mesh_editor_native_part_events_wired_to"


def _already_wired_to(target: object, mark: str, owner: object) -> bool:
    """True when `owner` has already connected its handlers to `target`.

    The mark lives on the object, so it dies with it. A set of `id()` values
    does not: every builder swap brings a new host and a new controller and
    leaves the old addresses behind, and CPython hands those addresses straight
    back to later allocations of the same size. The tab would then take a live
    object for one it had already wired and connect nothing to it, which is
    silent -- the preview appears and then reports nothing, or a part click and
    a brush stroke go nowhere.
    """

    return getattr(target, mark, None) == id(owner)


def _mark_wired_to(target: object, mark: str, owner: object) -> None:
    try:
        setattr(target, mark, id(owner))
    except (AttributeError, RuntimeError):
        # A target that cannot hold the mark is simply wired again next time,
        # which the connect calls themselves already tolerate.
        pass


class MeshEditorTabShellMixin(
    MeshEditorTabShellPackageStateMixin,
    # `_sync_shared_dotnet_process_identity` records publication transitions when
    # a restarted renderer retires them, so this mixin owns that dependency
    # rather than borrowing it from whatever else the tab happens to compose.
    MeshEditorDotNetSessionEventMixin,
):

    def _initialize_tool_log(self) -> None:
        # The compact drawer borrows this document through its existing adapter.
        self.log_view = QPlainTextEdit(self)
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        self.log_view.hide()
        self.status_message_requested.connect(self._append_tool_log)
        self.status_message_requested.connect(self._show_message_on_result_page)

    def _append_tool_log(self, message: str, _error: bool) -> None:
        timestamp = time.strftime("%H:%M:%S")
        self.log_view.appendPlainText("[" + timestamp + "] " + str(message))

    def _show_message_on_result_page(self, message: str, _error: bool) -> None:
        # The main window's status bar alone is easy to miss: a button there that was
        # refused, such as Start next edit pass for a hairstyle, seemed to do nothing.
        show = getattr(getattr(self, "standalone_native_host_frame", None), "show_result_message", None)
        if callable(show):
            show(message)

    def _initialize_dotnet_material_parameter_state(self) -> None:
        self.standalone_dotnet_material_parameter_generation = 0
        self.standalone_dotnet_sent_material_parameter_generation = 0
        self.standalone_dotnet_applied_material_parameter_generation = 0
        self.standalone_dotnet_completed_material_parameter_generation = 0
        self.standalone_dotnet_material_parameter_revision = 0
        self.standalone_dotnet_material_parameter_session_id = ""
        self.standalone_dotnet_pending_material_parameter_payload: dict[str, object] | None = None
        self.standalone_dotnet_sent_material_parameter_payload: dict[str, object] | None = None
        self.standalone_dotnet_sent_material_resource_payload: dict[str, object] | None = None
        self.standalone_dotnet_lifecycle_counts.update({
            "material_parameter_update_count": 0,
            "material_parameter_applied_count": 0,
            "material_parameter_failed_count": 0,
        })
        self.standalone_dotnet_material_parameter_timer = QTimer(self)
        self.standalone_dotnet_material_parameter_timer.setSingleShot(True)
        self.standalone_dotnet_material_parameter_timer.timeout.connect(
            self._flush_dotnet_material_parameter_update
        )

    def _build_empty_state(self) -> QWidget:
        """What the page shows while no mesh is open: the two ways to open one."""

        from cdmw.ui.button_icons import quiet_icon
        from cdmw.ui.empty_states import PICTURE_EXTENT
        from cdmw.ui.page_header import PANEL_GAP, PANEL_PADDING

        page = QFrame(self)
        page.setObjectName("MeshEditorEmptyState")
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        outer = QVBoxLayout(page)
        outer.setContentsMargins(PANEL_GAP, 0, PANEL_GAP, PANEL_GAP)
        outer.setSpacing(0)

        card = QFrame(page)
        card.setObjectName("MeshEditorEmptyCard")
        card.setProperty("surfaceCard", True)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(PANEL_PADDING, PANEL_PADDING, PANEL_PADDING, PANEL_PADDING)
        layout.setSpacing(PANEL_PADDING)

        def line(name: str, text: str = "") -> QLabel:
            label = QLabel(text, card)
            label.setObjectName(name)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
            return label

        picture = QLabel(card)
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        extent = QSize(PICTURE_EXTENT, PICTURE_EXTENT)
        picture.setPixmap(quiet_icon("mesh", PICTURE_EXTENT).pixmap(extent, self.devicePixelRatioF()))

        self.target_label = line("SectionTitle", "Target: none")
        self.target_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.session_label = line("HintLabel", "Mode: no active session")
        self.session_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.empty_status_label = line(
            "MeshEditorEmptyStatus",
            "Select a supported archive mesh or open a local .pac, .pam, or .pamlod file from disk for mesh editing and export.",
        )
        self.mesh_editor_backend_label = None
        self.mesh_editor_backend_combo = None
        self.mesh_editor_backend_reason_label = line("MeshEditorAvailabilityReason")
        self._initialize_mesh_editor_backend_selector()

        self.open_archive_button = QPushButton("Show Target In Archive")
        self.open_archive_button.setObjectName("MeshEditorShowTargetArchiveButton")
        self.open_archive_button.clicked.connect(self._emit_open_archive_target)
        self.open_selected_mesh_button = QPushButton("Open Selected Mesh")
        self.open_selected_mesh_button.setObjectName("MeshEditorOpenSelectedMeshButton")
        self.open_selected_mesh_button.setProperty("primaryAction", True)
        self.open_selected_mesh_button.setToolTip(
            "Open the selected archive mesh directly in the resident mesh-authoring workspace."
        )
        self.empty_open_local_mesh_button = QPushButton("Open Local Mesh...")
        self.empty_open_local_mesh_button.setObjectName("MeshEditorEmptyOpenLocalMeshButton")
        self.empty_open_local_mesh_button.setToolTip(
            "Open a loose .pac, .pam, or .pamlod mesh file directly from disk."
        )
        self.empty_open_local_mesh_button.clicked.connect(lambda _checked=False: self.open_local_mesh_requested.emit())
        workflow_row = QHBoxLayout()
        workflow_row.setSpacing(6)
        workflow_row.addStretch(1)
        workflow_row.addWidget(self.open_selected_mesh_button)
        workflow_row.addWidget(self.empty_open_local_mesh_button)
        workflow_row.addWidget(self.open_archive_button)
        workflow_row.addStretch(1)

        layout.addStretch(1)
        layout.addWidget(picture)
        layout.addWidget(self.target_label)
        layout.addWidget(self.session_label)
        layout.addWidget(self.empty_status_label)
        layout.addWidget(self.mesh_editor_backend_reason_label)
        layout.addLayout(workflow_row)
        layout.addStretch(1)
        outer.addWidget(card)

        self.open_selected_mesh_button.clicked.connect(
            lambda _checked=False: self._emit_target(self.open_archive_session_requested)
        )
        return page

    def _textures_panel(self):
        """The Textures panel beside this tab's 3D view (step 8), or None."""

        return getattr(getattr(self, "standalone_workspace", None), "textures_dock", None)

    def _texture_tools_panel(self):
        """The texture tools docked under the Textures panel (step 8), or None."""

        return getattr(getattr(self, "standalone_workspace", None), "texture_tools_dock", None)

    def _sync_textures_panel_availability(self, hair_active: bool) -> None:
        hair_active = bool(hair_active)
        workspace = getattr(self, "standalone_workspace", None)
        texture_panels = getattr(workspace, "texture_panels", None) if workspace is not None else None
        set_suppressed = getattr(texture_panels, "set_suppressed", None) if texture_panels is not None else None
        if callable(set_suppressed):
            try:
                set_suppressed(hair_active)
            except RuntimeError:
                pass
        button = getattr(self, "textures_toggle_button", None)
        if button is not None:
            try:
                button.setVisible(not hair_active)
            except RuntimeError:
                pass

    def _build_standalone_workspace(self) -> QWidget:
        from cdmw.ui.mesh_editor.workspace import MeshEditorWorkspace

        page = MeshEditorWorkspace(theme_key=self.theme_key, defer_legacy_panels=True, parent=self)
        page.action_requested.connect(self._handle_action_requested)
        page.native_preview_requested.connect(self._start_standalone_native_preview_requested)
        page.export_editable_package_requested.connect(self._start_standalone_export_editable_package_requested)
        page.import_edited_package_requested.connect(self._start_standalone_import_edited_package_requested)
        page.open_editable_package_folder_requested.connect(self._open_standalone_editable_package_folder)
        page.dotnet_editor_requested.connect(self._start_standalone_dotnet_editor_requested)
        page.object_transform_requested.connect(self._handle_object_transform_requested)
        page.compare_view_requested.connect(self._set_standalone_compare_mode)
        page.skeleton_pose_requested.connect(self._handle_skeleton_pose_request)
        page.part_selection_requested.connect(self._handle_part_selection)
        page.part_context_action_requested.connect(self._handle_part_context_action)
        page.uv_region_selected.connect(self._handle_uv_region_selection)
        page.uv_lasso_selected.connect(self._handle_uv_lasso_selection)
        page.validation_report_requested.connect(self._start_standalone_export_validation_requested)
        page.copy_validation_report_requested.connect(self._copy_standalone_validation_report_requested)
        page.rebuild_report_requested.connect(self._start_standalone_rebuild_report_requested)
        page.replace_from_archive_requested.connect(self._emit_replace_from_archive_requested)
        page.export_mesh_file_requested.connect(self._start_standalone_rebuild_asset_requested)
        page.export_pac_requested.connect(self._start_standalone_export_pac_requested)
        page.build_mod_requested.connect(self._start_mesh_mod_build_requested)
        page.add_to_archive_browser_requested.connect(self._start_archive_browser_result_requested)
        page.continue_modified_mesh_requested.connect(self._continue_editing_modified_mesh_requested)
        page.reopen_edit_requested.connect(self._reopen_rust_editor_requested)
        page.close_session_requested.connect(self._close_standalone_session_requested)
        page.save_rebuild_report_requested.connect(self._save_standalone_rebuild_report_requested)
        self.standalone_preview_stack = page.preview_stack
        self.standalone_native_host_frame = page.native_host_frame
        # An empty document prepares nothing: its host does not say it does.
        self.standalone_native_host_frame.show_idle()
        self.standalone_native_host_frame.retry_requested.connect(
            self._retry_rust_editor_requested
        )
        self.standalone_native_host_frame.focus_requested.connect(
            lambda: self._send_rust_message(self._rust_host_message("focus_request", request_id=0))
        )
        self.standalone_native_host_frame.scale_changed.connect(self._rust_host_scale_changed)
        self.standalone_preview = page.preview
        self.standalone_native_host = page.native_host_frame
        self._wire_shared_dotnet_controller(self.standalone_native_host)
        self._wire_standalone_native_part_events(self.standalone_native_host)
        self.standalone_native_preview_button = page.native_preview_button
        self.standalone_run_validation_report_button = page.run_validation_report_button
        self.standalone_replace_from_archive_button = page.replace_from_archive_button
        self.standalone_export_mesh_file_button = page.export_mesh_file_button
        self.standalone_build_mod_button = page.build_mod_button
        self.standalone_export_editable_package_button = page.export_editable_package_button
        self.standalone_import_edited_package_button = page.import_edited_package_button
        self.standalone_open_editable_package_folder_button = page.open_editable_package_folder_button
        self.standalone_dotnet_editor_button = page.dotnet_editor_button
        self.standalone_status_label = page.status_label
        self.standalone_cancel_operation_button = getattr(page, "cancel_operation_button", None)
        if self.standalone_cancel_operation_button is not None:
            self.standalone_cancel_operation_button.clicked.connect(
                self._cancel_active_rust_protocol_operation
            )
        self.standalone_retry_operation_button = getattr(page, "retry_operation_button", None)
        if self.standalone_retry_operation_button is not None:
            self.standalone_retry_operation_button.clicked.connect(
                self._retry_last_rust_protocol_operation
            )
        return page
    def set_theme(self, theme_key: str) -> None:
        self.theme_key = str(theme_key or self.theme_key)
        for widget in (
            self.action_bar,
            self.standalone_workspace,
            self.embedded_workspace,
            self.active_builder(),
        ):
            if widget is not None and hasattr(widget, "set_theme"):
                widget.set_theme(self.theme_key)
        sync_rust_theme = getattr(self, "_send_rust_theme_update", None)
        if callable(sync_rust_theme):
            sync_rust_theme()
        self.update()
    def sync_ui_font(self, font: QFont, data_font: QFont | None = None) -> None:
        applied_font = QFont(font)
        dense_font = QFont(data_font or applied_font)
        for widget in (
            self,
            self.empty_state,
            self.target_label,
            self.session_label,
            self.empty_status_label,
            self.mesh_editor_backend_label,
            self.mesh_editor_backend_combo,
            self.mesh_editor_backend_reason_label,
            self.open_archive_button,
            self.open_selected_mesh_button,
        ):
            if widget is not None and widget.font().toString() != applied_font.toString():
                widget.setFont(applied_font)
        sync_draft_choice = getattr(self, "_sync_draft_choice_fonts", None)
        if callable(sync_draft_choice):
            sync_draft_choice(applied_font)
        if hasattr(self.action_bar, "sync_ui_font"):
            self.action_bar.sync_ui_font(applied_font, dense_font)
        if hasattr(self.standalone_workspace, "sync_ui_font"):
            self.standalone_workspace.sync_ui_font(applied_font, dense_font)
        if self.embedded_workspace is not None and hasattr(self.embedded_workspace, "sync_ui_font"):
            self.embedded_workspace.sync_ui_font(applied_font, dense_font)
        builder = self.active_builder()
        if builder is not None:
            sync = getattr(builder, "sync_ui_font", None)
            if callable(sync):
                try:
                    sync(applied_font, dense_font)
                except TypeError:
                    sync(applied_font)
        sync_rust_theme = getattr(self, "_send_rust_theme_update", None)
        if callable(sync_rust_theme):
            sync_rust_theme()
    def builder_host(self) -> None:
        """Compatibility probe: replacement builders are no longer hosted here."""
        return None
    def active_builder(self) -> Optional[QWidget]:
        item = self.embedded_builder_host_layout.itemAt(0)
        return item.widget() if item is not None else None
    def has_active_builder(self) -> bool:
        return self.active_builder() is not None
    def has_active_standalone_session(self) -> bool:
        return self.standalone_controller is not None and bool(self.standalone_controller.active_session_id)
    def _dotnet_resident_material_updates_supported(self) -> bool:
        return "resident_material_updates_v2" in self.standalone_dotnet_capabilities
    def _dotnet_resident_material_parameter_updates_supported(self) -> bool:
        return "resident_material_parameter_updates_v1" in self.standalone_dotnet_capabilities
    def _wait_for_dotnet_export_updates(self, timeout_seconds: float) -> bool:
        timeout = max(0.0, float(timeout_seconds))
        started = time.monotonic()
        dispatcher = self.standalone_live_stroke_dispatcher
        if dispatcher is not None and not dispatcher.wait_idle(timeout):
            return False
        deadline = started + timeout
        while (
            self.standalone_dotnet_sent_material_resource_payload is not None
            or self.standalone_dotnet_sent_material_parameter_payload is not None
            or self._dotnet_material_compile_active()
            or self.standalone_dotnet_material_publications.has_compile_work()
        ) and time.monotonic() < deadline:
            time.sleep(min(0.005, max(0.0, deadline - time.monotonic())))
        return bool(
            self.standalone_dotnet_sent_material_resource_payload is None
            and self.standalone_dotnet_sent_material_parameter_payload is None
            and not self._dotnet_material_compile_active()
            and not self.standalone_dotnet_material_publications.has_compile_work()
        )
    def iter_shutdown_workers(self) -> tuple[tuple[str, _tab.QThread | None, object | None], ...]:
        workers: list[tuple[str, _tab.QThread | None, object | None]] = [
            ("archive_session_load", self.archive_session_load_thread, self.archive_session_load_worker),
            ("archive_material_context", self.archive_material_context_thread, self.archive_material_context_worker),
            ("standalone_file_load", self.standalone_file_load_thread, self.standalone_file_load_worker),
            ("standalone_mesh_action", self.standalone_action_thread, self.standalone_action_worker),
            ("standalone_validation", self.standalone_validation_thread, self.standalone_validation_worker),
            ("standalone_rebuild_report", self.standalone_rebuild_report_thread, self.standalone_rebuild_report_worker),
            ("standalone_output", self.standalone_output_thread, self.standalone_output_worker),
            ("standalone_report_write", self.standalone_report_write_thread, self.standalone_report_write_worker),
            ("standalone_dotnet_package", self.standalone_dotnet_package_thread, self.standalone_dotnet_package_worker),
            ("standalone_dotnet_material_update", self.standalone_dotnet_material_update_thread, self.standalone_dotnet_material_update_worker),
            ("standalone_dotnet_scene", self.standalone_dotnet_scene_thread, self.standalone_dotnet_scene_worker),
            ("standalone_editable_export", self.standalone_editable_export_thread, self.standalone_editable_export_worker),
            ("standalone_editable_import", self.standalone_editable_import_thread, self.standalone_editable_import_worker),
            ("standalone_rust_prepare", self.standalone_rust_prepare_thread, self.standalone_rust_prepare_worker),
            ("standalone_rust_protocol", self.standalone_rust_protocol_thread, self.standalone_rust_protocol_worker),
            ("standalone_rust_dispose", self.standalone_rust_dispose_thread, self.standalone_rust_dispose_worker),
        ]
        tools = getattr(getattr(self, "standalone_workspace", None), "texture_tools_dock", None)
        dock_iter = getattr(tools, "iter_shutdown_workers", None)
        if callable(dock_iter):
            workers.extend(dock_iter())
        from cdmw.ui.mesh_editor import blender_bridge_flow

        bridge_iter = getattr(blender_bridge_flow, "iter_shutdown_workers", None)
        if callable(bridge_iter):
            workers.extend(bridge_iter(self))
            live_edit = getattr(self, "live_edit", None)
            if live_edit is not None and live_edit is not self:
                workers.extend(bridge_iter(live_edit))
        return tuple(workers)
    def request_shutdown(self) -> None:
        if self.item_set_preparation is not None:
            self.item_set_preparation.cancel()
        tools = getattr(getattr(self, "standalone_workspace", None), "texture_tools_dock", None)
        dock_shutdown = getattr(tools, "request_shutdown", None)
        if callable(dock_shutdown):
            dock_shutdown()
        from cdmw.ui.mesh_editor import blender_bridge_flow

        bridge_shutdown = getattr(blender_bridge_flow, "shutdown", None)
        if callable(bridge_shutdown):
            live_edit = getattr(self, "live_edit", None)
            if live_edit is not None and live_edit is not self:
                bridge_shutdown(live_edit)
            bridge_shutdown(self)
        self._cancel_dotnet_material_compile()
        self._discard_queued_archive_session_open()
        self.close_standalone_session()
        self._release_reusable_archive_material_context()
        release_warmups = getattr(self, "_release_editor_command_warmups", None)
        if callable(release_warmups):
            release_warmups(force=True)
        dispatcher = self.standalone_live_stroke_dispatcher
        if dispatcher is not None:
            dispatcher.request_stop()
    def mount_embedded_builder(self, builder: QWidget) -> None:
        # Compatibility-only host for retained static-replacement tests and
        # internal callers. ``builder_host()`` no longer exposes this surface,
        # so no normal Archive Browser or Mesh Editor route can mount it.
        self._discard_queued_archive_session_open()
        if self.close_standalone_session() is False:
            return
        while self.embedded_builder_host_layout.count():
            item = self.embedded_builder_host_layout.takeAt(0)
            widget = item.widget()
            if widget is not None and widget is not builder:
                widget.setParent(None)
                widget.deleteLater()
        self.embedded_builder_host_layout.addWidget(builder)
        self.empty_state.setVisible(False)
        self.workspace_stack.setCurrentWidget(self.embedded_builder_host)
        self.set_native_preview_host(builder.findChild(QWidget, "AlignmentDotNetVorticePreviewHost"))
        self._install_embedded_merged_mesh_editing(builder)
        self._wire_embedded_dotnet_button(builder)
        self._sync_state()
        QTimer.singleShot(0, self._start_embedded_dotnet_preview_if_available)
    def show_empty_state(self, message: str = "") -> None:
        # Clear references owned by the embedded builder before teardown. Its
        # QDialog may already have processed deleteLater().
        self.embedded_dotnet_editor_button = None
        self._discard_queued_archive_session_open()
        if self.close_standalone_session() is False:
            return
        self.set_native_preview_host(getattr(self, "standalone_native_host_frame", None))
        self.embedded_workspace = None
        self._embedded_control_tabs = None
        self._embedded_classic_builder = None
        self._embedded_restore_control_widget = None
        self._set_embedded_dotnet_state("closed", active=False)
        while self.embedded_builder_host_layout.count():
            item = self.embedded_builder_host_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
        if message:
            self.empty_status_label.setText(message)
        show_idle = getattr(getattr(self, "standalone_native_host_frame", None), "show_idle", None)
        if callable(show_idle):
            show_idle()  # not the closed session's last page, and not "Preparing..."
        self.empty_state.setVisible(True)
        self.workspace_stack.setCurrentWidget(self.standalone_workspace)
        self.update_editor_session_state(None)
    def _install_embedded_merged_mesh_editing(self, builder: QWidget) -> None:
        control_tabs = builder.findChild(QTabWidget, "MeshAlignmentStickyWorkflowTabs")
        if control_tabs is None or bool(control_tabs.property("meshEditorMergedTabInstalled")):
            return
        classic_index = _mesh_editor_tab_index(control_tabs, "Mesh Editing")
        if classic_index < 0:
            return
        from cdmw.ui.mesh_editor.workspace import MeshEditorWorkspace

        workspace = MeshEditorWorkspace(
            theme_key=self.theme_key,
            embedded_controls_only=True,
            object_name="MeshEditorEmbeddedMergedWorkspace",
            parent=control_tabs,
        )
        workspace.action_requested.connect(self._handle_action_requested)
        workspace.compare_view_requested.connect(self._handle_embedded_compare_mode)
        workspace.viewport_display_requested.connect(self._handle_embedded_viewport_display_mode)
        workspace.skeleton_pose_requested.connect(self._handle_embedded_skeleton_pose_request)
        workspace.part_selection_requested.connect(self._handle_embedded_part_selection)
        workspace.part_context_action_requested.connect(self._handle_embedded_part_context_action)
        workspace.uv_region_selected.connect(self._handle_embedded_uv_region_selection)
        workspace.uv_lasso_selected.connect(self._handle_embedded_uv_lasso_selection)
        advanced_index = control_tabs.addTab(workspace, "Edit Mesh")
        if hasattr(control_tabs, "setTabVisible"):
            control_tabs.setTabVisible(classic_index, False)
            control_tabs.setTabVisible(advanced_index, False)
        control_tabs.setProperty("meshEditorMergedTabInstalled", True)
        self.embedded_workspace = workspace
        self._embedded_control_tabs = control_tabs
        self._embedded_classic_builder = builder
        setattr(builder, "_mesh_editor_embedded_merged_visible", lambda widget=workspace: control_tabs.currentWidget() is widget)
        setattr(builder, "_mesh_editor_embedded_native_part_selected", self._handle_embedded_native_part_selected)
        setattr(builder, "_mesh_editor_embedded_set_part_selection", self._set_embedded_part_selection)
        setattr(builder, "_mesh_editor_embedded_show_part_context_menu", self._show_embedded_part_context_menu)
        setattr(builder, "_mesh_editor_embedded_set_controls_visible", self._set_embedded_edit_controls_visible)
        control_tabs.currentChanged.connect(lambda _index: self._refresh_embedded_workspace_from_builder())
        workspace.right_panels.currentChanged.connect(
            self._refresh_embedded_active_selection_summary
        )
        if control_tabs.currentIndex() == classic_index:
            for index in range(control_tabs.count()):
                is_visible = getattr(control_tabs, "isTabVisible", lambda _index: True)
                if index != classic_index and index != advanced_index and bool(is_visible(index)):
                    control_tabs.setCurrentIndex(index)
                    break
        self._refresh_embedded_workspace_from_builder()
    def _set_embedded_edit_controls_visible(self, visible: bool) -> None:
        tabs = self._embedded_control_tabs
        workspace = self.embedded_workspace
        if tabs is None or workspace is None:
            return
        workspace_index = tabs.indexOf(workspace)
        if workspace_index < 0:
            return
        if visible:
            if tabs.currentWidget() is not workspace:
                self._embedded_restore_control_widget = tabs.currentWidget()
            if hasattr(tabs, "setTabVisible"):
                tabs.setTabVisible(workspace_index, True)
            tabs.setCurrentWidget(workspace)
            return
        if tabs.currentWidget() is workspace:
            restore = self._embedded_restore_control_widget
            restore_index = tabs.indexOf(restore) if restore is not None else -1
            is_visible = getattr(tabs, "isTabVisible", lambda _index: True)
            if restore_index < 0 or not bool(is_visible(restore_index)):
                restore_index = next(
                    (
                        index
                        for index in range(tabs.count())
                        if index != workspace_index and bool(is_visible(index))
                    ),
                    -1,
                )
            if restore_index >= 0:
                tabs.setCurrentIndex(restore_index)
        if hasattr(tabs, "setTabVisible"):
            tabs.setTabVisible(workspace_index, False)
        self._embedded_restore_control_widget = None
    def _embedded_dotnet_runtime_diagnostics(self) -> dict[str, object]:
        builder = self.active_builder()
        package = self.standalone_dotnet_experiment_package
        process = self.standalone_dotnet_editor_process
        status = dict(self.standalone_dotnet_status_payload)
        renderer = status.get("renderer")
        renderer_status = dict(renderer) if isinstance(renderer, Mapping) else {}
        active = bool(
            builder is not None
            and getattr(builder, "_mesh_editor_embedded_dotnet_active", False)
        )
        return {
            "state": str(self.standalone_dotnet_embedded_state or "closed"),
            "active": active,
            "renderer_backend": str(
                renderer_status.get("backend")
                or ("wgpu_d3d12_rust" if active else "")
            ),
            "process": {
                "attached": process is not None,
                "generation": int(self.standalone_dotnet_process_generation),
                "program": str(self.standalone_dotnet_last_program or ""),
                "working_directory": str(self.standalone_dotnet_last_working_directory or ""),
                "embedded_parent_hwnd": int(self.standalone_dotnet_last_parent_hwnd or 0),
            },
            "session": {
                "session_id": str(self.standalone_dotnet_lifecycle_session_id or ""),
                "package_dir": str(getattr(package, "package_dir", "") or ""),
                "status_path": str(getattr(package, "status_path", "") or ""),
                "capabilities": sorted(str(item) for item in self.standalone_dotnet_capabilities),
                "lifecycle_counts": dict(self.standalone_dotnet_lifecycle_counts),
            },
            "scene": {
                "desired": dict(self.standalone_dotnet_scene_desired),
                "generation": int(self.standalone_dotnet_scene_generation),
                "acknowledged_generation": int(self.standalone_dotnet_scene_acknowledged_generation),
                "pending": self.standalone_dotnet_scene_pending is not None,
                "acknowledged": dict(self.standalone_dotnet_scene_acknowledged or {}),
            },
            "presentation": {
                "desired": dict(self.standalone_dotnet_presentation_desired),
                "generation": int(self.standalone_dotnet_presentation_generation),
                "pending": self.standalone_dotnet_presentation_pending is not None,
                "acknowledged": dict(self.standalone_dotnet_presentation_acknowledged or {}),
                "pane_header_behavior": "focuses that pane's independent camera; does not hide the other side-by-side pane",
            },
            "materials": {
                "signature": str(self.standalone_dotnet_material_signature or ""),
                "generation": int(self.standalone_dotnet_material_generation),
                "applied_generation": int(self.standalone_dotnet_applied_material_generation),
                "completed_generation": int(self.standalone_dotnet_completed_material_generation),
                "desired_generation_by_role": dict(
                    self.standalone_dotnet_material_generation_by_role
                ),
                "completed_generation_by_role": dict(
                    self.standalone_dotnet_completed_material_generation_by_role
                ),
                "applied_generation_by_role": dict(
                    self.standalone_dotnet_applied_material_generation_by_role
                ),
                "texture_resources_ready_by_role": dict(
                    self.standalone_dotnet_texture_resources_ready_by_role
                ),
                "errors_by_role": dict(self.standalone_dotnet_material_error_by_role),
                "pending_imported_material_publish": bool(
                    self.standalone_dotnet_pending_imported_material_publish
                ),
                # Which publication is compiling, which are waiting, which are
                # waiting on the renderer, and how each of the finished ones
                # ended. A timeout used to name only the role; this names the
                # publish id and the stage it stopped at.
                "publications": self.standalone_dotnet_material_publications.snapshot(),
                # Per-pane readiness, so a grey viewport can be traced to the
                # pane that is actually blocked rather than to "materials".
                "active_role": self._dotnet_active_material_role(),
                "required_roles": self._dotnet_required_material_roles(),
                "status_by_role": {
                    role: self._dotnet_material_role_status(role)
                    for role in ("editable_imported", "original_reference")
                },
                "blocking_reason_by_role": {
                    role: self._dotnet_material_role_blocking_reason(role)
                    for role in self._dotnet_required_material_roles()
                },
                "pending_textured_view": bool(
                    self.standalone_dotnet_pending_textured_view
                ),
                "pending_textured_view_mode": str(
                    self.standalone_dotnet_pending_textured_view_mode or ""
                ),
                "deferred_textured_view_mode": str(
                    self.standalone_dotnet_deferred_textured_view_mode or ""
                ),
            },
            # Where the Edit Mesh session is, as one explicit state. A session
            # that cannot commit says so here rather than only by refusing.
            "edit_session": self.standalone_dotnet_edit_session.snapshot(),
            "renderer": renderer_status,
            "host_status": status,
        }

    def _set_embedded_dotnet_state(self, state: str, *, active: bool = False) -> None:
        normalized_state = str(state or "closed").strip().lower() or "closed"
        self.standalone_dotnet_embedded_state = normalized_state
        builder = self.active_builder()
        if builder is not None:
            was_active = bool(getattr(builder, "_mesh_editor_embedded_dotnet_active", False))
            setattr(builder, "_mesh_editor_embedded_dotnet_state", normalized_state)
            setattr(builder, "_mesh_editor_embedded_dotnet_active", bool(active))
            if getattr(self, "embedded_workspace", None) is not None:
                self.embedded_workspace.viewport_display_combo.setEnabled(
                    normalized_state == "ready"
                    and bool(active)
                    and "viewport_display_modes_v1" in self.standalone_dotnet_capabilities
                )
            refresh_controls = getattr(builder, "_refresh_material_authority_live_control_states", None)
            if callable(refresh_controls):
                refresh_controls()
            replay_parameters = getattr(builder, "_replay_resident_material_authority_parameters", None)
            capability = getattr(builder, "_mesh_editor_embedded_resident_material_parameters_supported", False)
            parameter_updates_supported = bool(capability()) if callable(capability) else bool(capability)
            if normalized_state == "ready" and active and not was_active and parameter_updates_supported and callable(replay_parameters):
                replay_parameters()

    def _handle_embedded_builder_viewport_display_mode(self, mode: str) -> bool:
        return self._handle_embedded_viewport_display_mode(
            mode,
            use_presentation_state=True,
        )

    def _wire_embedded_dotnet_button(self, builder: QWidget) -> None:
        dotnet_executable = self._dotnet_editor_executable_path(log=False)
        dotnet_available = dotnet_executable is not None and dotnet_executable.is_file()
        dotnet_enabled = read_bool_setting(
            self.settings,
            "mesh_editor/use_embedded_dotnet_viewport",
            True,
        )
        setattr(builder, "_mesh_editor_embedded_start_dotnet", self._start_embedded_dotnet_editor_requested)
        setattr(builder, "_mesh_editor_embedded_stop_dotnet", self._request_embedded_dotnet_editor_close)
        setattr(builder, "_mesh_editor_embedded_set_scene_state", self._send_dotnet_scene_state)
        setattr(
            builder,
            "_mesh_editor_embedded_set_presentation_state",
            self._send_dotnet_presentation_state,
        )
        setattr(
            builder,
            "_mesh_editor_embedded_request_viewport_display",
            self._handle_embedded_builder_viewport_display_mode,
        )
        setattr(
            builder,
            "_mesh_editor_embedded_runtime_diagnostics",
            self._embedded_dotnet_runtime_diagnostics,
        )
        setattr(builder, "_mesh_editor_embedded_send_native_update", self._send_embedded_dotnet_native_update)
        setattr(builder, "_mesh_editor_embedded_apply_material_parameters", self.apply_resident_material_parameters)
        setattr(builder, "_mesh_editor_embedded_apply_material_resources", self.apply_resident_material_resources)
        setattr(
            builder,
            "_mesh_editor_embedded_texture_request_failed",
            self._handle_embedded_texture_request_failed,
        )
        setattr(
            builder,
            "_mesh_editor_embedded_apply_clone_material_resources",
            self.apply_resident_clone_material_resources,
        )
        setattr(
            builder,
            "_mesh_editor_embedded_apply_clone_and_reference_material_resources",
            self.apply_resident_clone_and_reference_material_resources,
        )
        setattr(
            builder,
            "_mesh_editor_embedded_apply_reference_material_resources",
            self.apply_resident_reference_material_resources,
        )
        setattr(
            builder,
            "_mesh_editor_embedded_apply_imported_material_resources",
            self.apply_resident_imported_material_resources,
        )
        setattr(builder, "_mesh_editor_embedded_capture_icon", self.request_resident_dotnet_icon_capture)
        setattr(builder, "_mesh_editor_embedded_resident_material_resources_supported", self._dotnet_resident_material_updates_supported)
        setattr(builder, "_mesh_editor_embedded_resident_material_parameters_supported", self._dotnet_resident_material_parameter_updates_supported)
        setattr(builder, "_mesh_editor_dotnet_available", dotnet_available)
        setattr(builder, "_mesh_editor_use_embedded_dotnet_viewport", dotnet_enabled)
        self._set_embedded_dotnet_state("closed", active=False)
        button = builder.findChild(QPushButton, "MeshAlignmentDotNetExperimentButton")
        self.embedded_dotnet_editor_button = button
        if button is None:
            return
        if button.property("meshEditorDotNetConnectedTo") != id(self):
            button.clicked.connect(self._start_embedded_dotnet_editor_requested)
            button.setProperty("meshEditorDotNetConnectedTo", id(self))
        button.setVisible(False)
        if dotnet_enabled:
            button.setToolTip("Diagnostics-only .NET viewport restart; Edit Mesh starts .NET automatically when available.")
        else:
            button.setToolTip("Diagnostics-only .NET viewport launch; embedded .NET is unavailable or disabled by developer setting.")
        button.setEnabled(dotnet_available and not self._dotnet_task_active() and not self._standalone_dotnet_editor_process_running())

    def _start_embedded_dotnet_preview_if_available(self) -> None:
        if str(QApplication.platformName() or "").strip().lower() == "offscreen":
            return
        builder = self.active_builder()
        if builder is None:
            return
        if not bool(getattr(builder, "_mesh_editor_auto_dotnet_preview", False)):
            return
        if not bool(getattr(builder, "_mesh_editor_use_embedded_dotnet_viewport", False)):
            return
        if not bool(getattr(builder, "_mesh_editor_dotnet_available", False)):
            return
        if self._dotnet_task_active():
            return
        self._start_embedded_dotnet_editor_requested()
    def set_native_preview_host(self, host: object | None) -> None:
        self.standalone_native_host = host if host is not None else getattr(self, "standalone_native_host_frame", None)
        self._wire_shared_dotnet_controller(self.standalone_native_host)
        self._wire_standalone_native_part_events(self.standalone_native_host)
        if self.standalone_native_part_picking_wanted:
            self._request_standalone_native_part_picking(True, retries=2)
        self._sync_standalone_native_mesh_edit_state(force=True)

    def _active_shared_dotnet_controller(self) -> object | None:
        host = (
            self.standalone_native_host
            if self.standalone_dotnet_target_embedded
            else getattr(self, "standalone_native_host_frame", None)
        )
        return getattr(host, "controller", None)

    def _wire_shared_dotnet_controller(self, host: object | None) -> None:
        controller = getattr(host, "controller", None)
        if controller is None or _already_wired_to(controller, _SHARED_DOTNET_WIRED_MARK, self):
            return
        controller.protocol_event.connect(
            lambda payload, target=controller: self._handle_shared_dotnet_protocol_event(target, payload)
        )
        controller.state_changed.connect(
            lambda state, message, target=controller: self._handle_shared_dotnet_state(target, state, message)
        )
        controller.package_applied.connect(
            lambda path, generation, target=controller: self._handle_shared_dotnet_package_applied(
                target, path, generation
            )
        )
        controller.package_failed.connect(
            lambda path, generation, message, target=controller: self._handle_shared_dotnet_package_failed(
                target, path, generation, message
            )
        )
        controller.set_authoring_rehydrator(
            lambda target=controller: self._rehydrate_shared_dotnet_controller(target)
        )
        _mark_wired_to(controller, _SHARED_DOTNET_WIRED_MARK, self)
        try:
            setattr(
                controller,
                "_mesh_editor_shared_dotnet_scene_sender",
                self._send_dotnet_scene_state,
            )
            setattr(
                controller,
                "_mesh_editor_shared_dotnet_presentation_sender",
                self._send_dotnet_presentation_state,
            )
        except (AttributeError, RuntimeError):
            pass
        # The embedded preview host is constructed before Mesh Editor takes
        # ownership of this controller, so it may already have cached generic
        # scene and presentation defaults. Replaying either second owner after
        # a package load races the tab's live Builder snapshots and can leave
        # the acknowledgement queues paired with the wrong requests. Once
        # authoring is shared, the tab rehydrates both complete states itself.
        forget_state = getattr(controller, "forget_state", None)
        if callable(forget_state):
            forget_state("scene")
            forget_state("presentation")

    def _sync_shared_dotnet_process_identity(self, controller: object) -> None:
        """Adopt the resident controller's process and count real launches.

        The shared controller owns the QProcess, so the tab never sees
        QProcess.started and cannot count a launch there. A process-generation
        increase is the launch. It has to be counted here because the
        controller's state and protocol signals arrive before any load path
        runs, which is what left the counters reading zero starts for a
        renderer that was demonstrably running.
        """

        process = getattr(controller, "process", None)
        generation = int(getattr(controller, "process_generation", 0) or 0)
        previous = int(getattr(self, "standalone_dotnet_process_generation", 0) or 0)
        self.standalone_dotnet_editor_process = process
        self.standalone_dotnet_process_generation = generation
        observe_generation = getattr(self, "_observe_mesh_editor_process_generation", None)
        if callable(observe_generation):
            observe_generation(
                generation,
                renderer_capabilities=getattr(controller, "capabilities", ()),
            )
        update_queue = getattr(self, "standalone_dotnet_update_queue", None)
        if update_queue is not None:
            lifecycle_session_id = str(
                getattr(self, "standalone_dotnet_lifecycle_session_id", "") or ""
            ).strip()
            # A same-process controller signal can arrive between lifecycle
            # callbacks with no session id. It is not a session handoff and must
            # not erase the correlated revision the resident queue just acked.
            if lifecycle_session_id or generation != previous:
                update_queue.set_context(
                    session_id=lifecycle_session_id,
                    process_generation=generation,
                )
            update_queue.observe_capabilities(
                {
                    "capabilities": tuple(
                        getattr(controller, "capabilities", ()) or ()
                    )
                }
            )
        if generation <= previous or process is None:
            return
        # A restarted renderer can never acknowledge work that was published to
        # the process that died. Retiring it here is what stops a late reply
        # from the old process marking a pane ready in the new one.
        #
        # getattr: this mixin is composed into hosts that do not run the tab's
        # runtime initialiser, so the coordinator is not guaranteed to exist. A
        # host without one has no publications to retire either.
        publications = getattr(self, "standalone_dotnet_material_publications", None)
        if publications is not None:
            for result in publications.invalidate_generations(
                process_generation=generation,
                reason="renderer_process_restarted",
            ):
                self._record_dotnet_material_publication(result)
        starts = int(self.standalone_dotnet_lifecycle_counts.get("renderer_process_start_count", 0) or 0)
        self.standalone_dotnet_lifecycle_counts["renderer_process_start_count"] = starts + 1
        if starts > 0:
            self.standalone_dotnet_lifecycle_counts["process_restart_count"] += 1
        # Counting the launch is not enough: Mesh Builder startup validation and
        # the lifecycle ledger both read the event stream, not the counters, so
        # dropping this record left that startup check unable to ever observe a
        # launch. This is the same moment the counters treat as the start.
        self._record_mesh_dotnet_event(
            "mesh_dotnet_process_started",
            lifecycle_counts=dict(self.standalone_dotnet_lifecycle_counts),
            **self._dotnet_process_event_payload(process),
        )

    def _handle_shared_dotnet_protocol_event(self, controller: object, payload: object) -> None:
        if controller is not self._active_shared_dotnet_controller() or not isinstance(payload, Mapping):
            return
        self._sync_shared_dotnet_process_identity(controller)
        self.standalone_dotnet_capabilities.update(getattr(controller, "capabilities", ()) or ())
        event = str(payload.get("event", "") or "").strip().lower()
        if event in {
            "material_state_started",
            "material_state_applied",
            "material_state_failed",
            "viewport_display_request",
            "viewport_display_applied",
            "viewport_display_failed",
            "ready_watchdog_ignored",
            "ready_watchdog_expired",
        }:
            watchdog_fields = (
                {
                    "protocol_ready": payload.get("protocol_ready", False),
                    "renderer_ready": payload.get("renderer_ready", False),
                    "session_established": payload.get("session_established", False),
                    "localization_established": payload.get("localization_established", False),
                    "timer_active": payload.get("timer_active", False),
                }
                if event.startswith("ready_watchdog_")
                else {}
            )
            self._record_mesh_dotnet_event(
                "mesh_dotnet_shared_protocol_event",
                helper_event=event,
                request_id=payload.get("request_id", 0),
                process_generation=payload.get("process_generation", 0),
                generation=payload.get("generation", 0),
                reason=payload.get("reason", ""),
                message=payload.get("message", ""),
                resource_count=payload.get("resource_count", 0),
                decoded_resources=payload.get("decoded_resources", 0),
                reused_resources=payload.get("reused_resources", 0),
                optional_resource_failure_count=len(
                    tuple(payload.get("optional_resource_failures", ()) or ())
                ),
                **watchdog_fields,
            )
        self._handle_dotnet_protocol_event(payload)

    def _handle_shared_dotnet_state(self, controller: object, state: str, message: str) -> None:
        if controller is not self._active_shared_dotnet_controller():
            return
        self._sync_shared_dotnet_process_identity(controller)
        self._record_mesh_dotnet_event(
            "mesh_dotnet_shared_host_state",
            state=str(state or ""),
            message=str(message or ""),
            process_generation=self.standalone_dotnet_process_generation,
            package_generation=int(getattr(controller, "package_generation", 0) or 0),
            process_id=int(getattr(controller, "process_id", 0) or 0),
        )
        if str(state) == "ready":
            if self.standalone_dotnet_target_embedded:
                self._set_embedded_dotnet_state("ready", active=True)
            self._set_dotnet_status("Mesh Editor Preview viewport ready.")
        elif str(state) == "error":
            if self.standalone_dotnet_target_embedded:
                self._set_embedded_dotnet_state("failed", active=False)
            self._set_dotnet_status(str(message or "Preview viewport failed."), error=True)
        elif str(state) == "package_error":
            has_resident_scene = bool(getattr(controller, "applied_package_path", ""))
            if self.standalone_dotnet_target_embedded:
                self._set_embedded_dotnet_state(
                    "ready" if has_resident_scene else "failed",
                    active=has_resident_scene,
                )
            self._finish_pending_textured_view(
                success=False,
                reason="package_error",
                status_text=str(message or "Preview package update failed."),
            )
            self._set_dotnet_status(str(message or "Preview package update failed."), error=True)

    def _rehydrate_shared_dotnet_controller(self, controller: object) -> bool:
        if controller is not self._active_shared_dotnet_controller():
            return False
        self._sync_shared_dotnet_process_identity(controller)
        self._invalidate_dotnet_material_state_for_package(
            controller,
            int(getattr(controller, "applied_package_generation", 0) or 0),
        )
        self.standalone_dotnet_capabilities.update(getattr(controller, "capabilities", ()) or ())
        # Applying a package empties the viewport's presentation contexts, so
        # whatever the helper was holding is gone and the snapshot below has to
        # go out even when nothing the reader can see has changed.
        self.standalone_dotnet_presentation_published_content = None
        sent = self._send_dotnet_session_state()
        self._send_dotnet_scene_state()
        # Rebuild from the live Builder before publishing.  A prewarmed host is
        # created with generic Grid/Gizmo-off defaults, while the actual controls
        # may already be checked and the reader may already have chosen Solid.
        # Replaying cached tab state first lets those construction defaults win
        # the package-load race until some unrelated control changes later.
        if not self._sync_embedded_builder_presentation_state():
            self._send_dotnet_presentation_state()
        self._send_dotnet_cached_morph_state()
        # This runs after the package is applied and before the helper is
        # activated, so the interaction mode is settled while the window is
        # still hidden. The `activated` handler used to push the identical
        # state again, after the reveal, and a redundant mesh_edit frame makes
        # the helper re-run its interaction-mode controls and re-assert the
        # tool rail in full view -- the layout visibly rearranging on open.
        self.standalone_dotnet_state_pushed_generation = int(
            getattr(self, "standalone_dotnet_process_generation", 0) or 0
        )
        return bool(sent)

    def _dotnet_state_already_pushed_for_process(self) -> bool:
        """True when the rehydrator has already sent session/scene/presentation state.

        Scoped to the current process generation, so a suspend/resume cycle --
        which activates without a package apply and therefore without a
        rehydrate -- still pushes its state.
        """

        generation = int(getattr(self, "standalone_dotnet_process_generation", 0) or 0)
        pushed = int(getattr(self, "standalone_dotnet_state_pushed_generation", -1) or -1)
        return generation > 0 and pushed == generation
    def _standalone_preview_mesh_snapshot(self) -> _tab.ParsedMesh:
        controller = self.standalone_controller
        if controller is None:
            raise RuntimeError("Mesh Editor has no standalone edit session.")
        mesh = controller.base_mesh(clone=True) if self.standalone_compare_mode == "source" else controller.pose_preview_mesh()
        if self.standalone_compare_mode != "source":
            self._apply_texture_preview_overrides(mesh)
        return mesh
    def _standalone_reference_mesh_snapshot(self) -> _tab.ParsedMesh | None:
        controller = self.standalone_controller
        if controller is None or self.standalone_compare_mode != "ghost":
            return None
        return controller.base_mesh(clone=True)
    def _standalone_pose_native_preview_context(
        self,
    ) -> tuple[_tab.ParsedMesh, object, Mapping[int, tuple[float, float, float]]] | None:
        controller = self.standalone_controller
        if (
            controller is None
            or self.standalone_compare_mode in {"source", "ghost"}
            or self.standalone_texture_preview_overrides
        ):
            return None
        return controller.pose_preview_native_context()
    def _apply_texture_preview_overrides(self, mesh: _tab.ParsedMesh) -> None:
        if not self.standalone_texture_preview_overrides:
            return
        submeshes = tuple(getattr(mesh, "submeshes", ()) or ())
        for submesh_index, texture_path in tuple(self.standalone_texture_preview_overrides.items()):
            if 0 <= int(submesh_index) < len(submeshes):
                submeshes[int(submesh_index)].texture = str(texture_path)

    def _close_standalone_session_requested(self) -> None:
        if not self.has_active_standalone_session():
            # Close also cancels the question asked before a draft loads.
            choice_showing = getattr(self, "_draft_choice_showing", None)
            if callable(choice_showing) and choice_showing():
                self.show_empty_state()
            return
        controller = self.standalone_controller
        closing = getattr(controller, "closing_loses_work", None)
        try:
            loses_work = bool(closing()) if callable(closing) else True
        except Exception:
            loses_work = True
        # The clean mark decides, not the undo steps: a change the history does not
        # hold is lost on close too (section 8.7 D4).
        if loses_work:
            confirmed = _tab.QMessageBox.question(
                self,
                "Discard Unsaved Mesh Editor Changes?",
                "Close this Mesh Editor session without saving its latest geometry and layer changes?",
                _tab.QMessageBox.Yes | _tab.QMessageBox.No,
                _tab.QMessageBox.No,
            )
            if confirmed != _tab.QMessageBox.Yes:
                return
            from cdmw.ui.mesh_editor.live_edit.end_edit_prompt import mark_discarded

            mark_discarded(self)  # the user chose to lose them
            self._forget_unkept_texture_edits()
        elif self._has_unkept_texture_edits():
            # Texture edits are kept in the draft once it exists (Finish creates it).
            # Until then Close would drop them without a word, so it asks, as closing
            # a tab and closing CDMW already do.
            confirmed = _tab.QMessageBox.question(
                self,
                "Close Without Keeping Texture Edits?",
                "The texture edits made in this Mesh Editor session are not kept in a draft yet; "
                "Finish Edit Mesh keeps them. Close this session without them?",
                _tab.QMessageBox.Yes | _tab.QMessageBox.No,
                _tab.QMessageBox.No,
            )
            if confirmed != _tab.QMessageBox.Yes:
                return
            self._forget_unkept_texture_edits()
        self.show_empty_state()

    def _forget_unkept_texture_edits(self) -> None:
        """The user chose to close without them: the document no longer counts as
        holding an edit, so closing CDMW or opening another mesh does not ask again."""

        if self._has_unkept_texture_edits():
            from cdmw.ui.mesh_editor.live_texture_reset import start_texture_edits_afresh

            start_texture_edits_afresh(self)

    def _has_unkept_texture_edits(self) -> bool:
        keeper = getattr(self, "_live_texture_keeping", None)
        try:
            return keeper is not None and keeper.unkept_count() > 0
        except Exception:  # cannot tell: ask rather than lose them
            return True
