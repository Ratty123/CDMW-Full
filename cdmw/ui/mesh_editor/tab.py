from __future__ import annotations

from importlib import import_module as _import_module
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

from PySide6.QtCore import QSettings, Signal, Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from cdmw.services.workspace_layout import workspace_paths
from cdmw.ui.mesh_editor.tab_support import (
    STANDALONE_NATIVE_TOOL_STATE as _STANDALONE_NATIVE_TOOL_STATE,
)
from cdmw.ui.mesh_editor.tab_lifetime import install_mesh_editor_destroyed_worker_guard

_LEGACY_SCREEN_CAMERA_FIELDS = frozenset(
    {"camera_world", "yaw_degrees", "pitch_degrees", "distance", "vertical_fov_degrees", "pan"}
)

from cdmw.ui.mesh_editor.tab_shell import MeshEditorTabShellMixin
from cdmw.ui.mesh_editor.tab_native_preview import MeshEditorNativePreviewMixin
from cdmw.ui.mesh_editor.tab_packages import MeshEditorPackageMixin
from cdmw.ui.mesh_editor.live_edit import LiveEditComponent, install_live_edit_forwarders
from cdmw.ui.mesh_editor.tab_dotnet_launch import MeshEditorDotNetLaunchMixin
from cdmw.ui.mesh_editor.tab_dotnet_protocol import MeshEditorDotNetProtocolMixin
from cdmw.ui.mesh_editor.tab_dotnet_commands import MeshEditorDotNetCommandMixin
from cdmw.ui.mesh_editor.tab_dotnet_process import MeshEditorDotNetProcessMixin
from cdmw.ui.mesh_editor.tab_reports import MeshEditorReportsMixin
from cdmw.ui.mesh_editor.tab_session_runtime import MeshEditorSessionMixin
from cdmw.ui.mesh_editor.tab_state import MeshEditorStateMixin
from cdmw.ui.mesh_editor.tab_ui_state import MeshEditorUiStateMixin
from cdmw.ui.mesh_editor.tab_interaction import MeshEditorInteractionMixin
from cdmw.ui.mesh_editor.tab_actions import MeshEditorActionsMixin
from cdmw.ui.mesh_editor.tab_output_policy import MeshEditorOutputPolicyMixin
from cdmw.ui.mesh_editor.character_context import MeshEditorCharacterContextMixin


_LAZY_EXPORT_GROUPS = (
    ("dataclasses", ("asdict", "is_dataclass", "replace")),
    ("pathlib", ("Path",)),
    ("types", ("SimpleNamespace",)),
    ("PySide6.QtCore", ("QPoint", "QProcess", "QThread", "Qt", "QTimer", "QUrl")),
    ("PySide6.QtGui", ("QDesktopServices", "QFont")),
    (
        "PySide6.QtWidgets",
        (
            "QApplication",
            "QFileDialog",
            "QGridLayout",
            "QHBoxLayout",
            "QLabel",
            "QMessageBox",
            "QProgressDialog",
            "QPushButton",
            "QTabWidget",
        ),
    ),
    ("cdmw.services.atomic_file_service", ("atomic_write_text",)),
    (
        "cdmw.domain.mesh",
        (
            "DEVELOPER_OVERRIDABLE_REBUILD_BLOCKERS",
            "MeshEditCommand",
            "MeshEditResult",
            "MeshEditSelection",
            "MeshEditSessionView",
        ),
    ),
    ("cdmw.models", ("ArchiveEntry", "ModelPreviewData", "ModelPreviewRenderSettings", "TextureEditorSourceBinding")),
    ("cdmw.services.mesh_workflow_service", ("ParsedMesh", "SceneImportResult")),
    ("cdmw.modding.mesh_native_availability", ("native_mesh_core_available",)),
    ("cdmw.services.mesh_dotnet_material_state", ("mesh_dotnet_material_input_signature", "mesh_dotnet_material_state_payload")),
    ("cdmw.services.mesh_service", ("MeshService",)),
    ("cdmw.ui.shell.settings_bridge", ("read_bool_setting",)),
    ("cdmw.ui.character_context_panel", ("CharacterContextPanel",)),
    ("cdmw.ui.mesh_editor.action_bar", ("MeshEditorActionBar",)),
    ("cdmw.ui.mesh_editor.actions", ("NATIVE_EDITOR_SESSION_COMMANDS", "mesh_editor_actions_by_key")),
    (
        "cdmw.ui.mesh_editor.controller",
        ("MeshEditorActionExecution", "MeshEditorController", "MeshEditorNativeUpdate", "apply_native_update_to_host"),
    ),
    ("cdmw.ui.mesh_editor.native_preview_payloads", ("mesh_pose_to_native_preview",)),
    (
        "cdmw.ui.mesh_editor.live_stroke_dispatcher",
        (
            "MeshLiveStrokeCoalesced",
            "MeshLiveStrokeDispatcher",
            "MeshLiveStrokeFailure",
            "MeshLiveStrokeOutcome",
        ),
    ),
    ("cdmw.ui.mesh_editor.dotnet_update_queue", ("DotNetRevisionUpdateQueue",)),
    (
        "cdmw.ui.mesh_editor.process_io",
        (
            "DOTNET_PROTOCOL_BUFFER_LIMIT",
            "DOTNET_PROTOCOL_EVENT_LIMIT",
            "DOTNET_PROTOCOL_LINE_LIMIT",
            "append_bounded_text",
            "stop_qprocess_async",
        ),
    ),
    ("cdmw.ui.mesh_editor.session", ("MeshEditorSessionRequest",)),
    ("cdmw.ui.mesh_editor.workspace", ("MeshEditorWorkspace",)),
    (
        "cdmw.workers.mesh_editor_workers",
        (
            "MeshEditCommandWorker",
            "MeshDirectOutputResult",
            "MeshDirectOutputWorker",
            "MeshEditablePackageExportWorker",
            "MeshEditablePackageImportWorker",
            "MeshDotNetExperimentPackageWorker",
            "MeshDotNetMaterialUpdateWorker",
            "MeshDotNetSceneFrameWorker",
            "MeshExportValidationWorker",
            "MeshArchiveMaterialContextWorker",
            "MeshArchiveSessionLoadResult",
            "MeshArchiveSessionLoadWorker",
            "MeshFileSessionLoadWorker",
            "MeshRebuildReportWorker",
            "MeshReportWriteWorker",
            "MeshTextureSourceResolveWorker",
        ),
    ),
    ("cdmw.workers.mesh_free_edit_output_worker", ("MeshFreeEditOutputWorker",)),
    (
        "cdmw.ui.mesh_editor.tab_support",
        (
            "_json_safe_report_value",
            "_mesh_edit_result_with_metric",
            "_mesh_editor_tab_index",
            "_mesh_editor_texture_binding_target",
            "_native_update_has_payload",
            "_public_validation_severity",
            "_rebuild_report_json_payload",
            "_validation_report_json_payload",
        ),
    ),
)
_LAZY_EXPORTS = {
    name: (module_name, name)
    for module_name, names in _LAZY_EXPORT_GROUPS
    for name in names
}
_LAZY_EXPORTS.update({name: (name, None) for name in ("json", "os", "shutil", "sys", "time")})


def __getattr__(name: str) -> object:
    try:
        module_name, attribute_name = _LAZY_EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(name) from exc
    module = _import_module(module_name)
    value = module if attribute_name is None else getattr(module, attribute_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted((*globals(), *_LAZY_EXPORTS))


class MeshEditorTab(MeshEditorCharacterContextMixin, MeshEditorTabShellMixin, MeshEditorNativePreviewMixin, MeshEditorPackageMixin, MeshEditorDotNetLaunchMixin, MeshEditorDotNetProtocolMixin, MeshEditorDotNetCommandMixin, MeshEditorDotNetProcessMixin, MeshEditorOutputPolicyMixin, MeshEditorReportsMixin, MeshEditorSessionMixin, MeshEditorUiStateMixin, MeshEditorStateMixin, MeshEditorInteractionMixin, MeshEditorActionsMixin, QWidget):
    """Direct resident mesh-authoring workspace host."""

    status_message_requested = Signal(str, bool)
    runtime_event_requested = Signal(str, dict)
    open_archive_session_requested = Signal(object)
    open_local_mesh_requested = Signal()
    dropped_paths_requested = Signal(object)
    switch_item_piece_requested = Signal(int)
    open_archive_target_requested = Signal(object)
    archive_result_ready = Signal(object)
    # Open the Drafts & Mods page, filtered to a game file path when set.
    saved_work_requested = Signal(str)
    replace_from_archive_requested = Signal(object)
    mesh_action_requested = Signal(object)

    def __init__(
        self,
        *,
        settings: QSettings,
        theme_key: str = "graphite",
        get_archive_texture_entries_by_normalized_path: Callable[[], Mapping[str, Sequence[ArchiveEntry]]] | None = None,
        get_archive_texture_entries_by_basename: Callable[[], Mapping[str, Sequence[ArchiveEntry]]] | None = None,
        get_archive_sidecar_entries_by_texture_path: Callable[[], Mapping[str, Sequence[ArchiveEntry]]] | None = None,
        get_archive_sidecar_entries_by_texture_basename: Callable[[], Mapping[str, Sequence[ArchiveEntry]]] | None = None,
        ensure_archive_texture_indexes: Callable[[], bool] | None = None,
        get_archive_mutation_service: Callable[[], object | None] | None = None,
        get_archive_material_preview_model: Callable[[], object | None] | None = None,
        character_context_service: object | None = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        character_context_service = None
        self.settings = settings
        self.get_archive_mutation_service = get_archive_mutation_service
        self.get_archive_material_preview_model = get_archive_material_preview_model
        self.character_context_service = character_context_service
        self.character_context_repackage_generation = 0
        self.character_context_loaded_source_indices: tuple[int, ...] = ()
        self.character_context_next_source_indices: tuple[int, ...] = ()
        self.character_context_visibility_restore_pending = False
        self.character_context_resident_swap_pending = False
        settings_path = Path(str(settings.fileName() or "settings.ini")).expanduser()
        self.mesh_editor_draft_root = workspace_paths(settings_path.parent)[
            "modify_original_sessions_root"
        ]
        self.theme_key = str(theme_key or "graphite")
        # The embedded editor (helper, protocol, viewport host) is a component with
        # state of its own; this tab is its first host (P4 V2).
        self.live_edit = LiveEditComponent(self)
        self._initialize_runtime_state(
            get_archive_texture_entries_by_normalized_path=get_archive_texture_entries_by_normalized_path,
            get_archive_texture_entries_by_basename=get_archive_texture_entries_by_basename,
            get_archive_sidecar_entries_by_texture_path=get_archive_sidecar_entries_by_texture_path,
            get_archive_sidecar_entries_by_texture_basename=get_archive_sidecar_entries_by_texture_basename,
            ensure_archive_texture_indexes=ensure_archive_texture_indexes,
        )
        self._initialize_rust_editor_runtime_state()
        self._initialize_tool_log()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        from cdmw.ui.mesh_editor.action_bar import MeshEditorActionBar

        self.action_bar = MeshEditorActionBar(parent=self)
        self.action_bar.action_requested.connect(self._handle_action_requested)
        root.addWidget(self.action_bar)

        self.character_context_toolbar = QFrame(self)
        self.character_context_toolbar.setObjectName("MeshEditorCharacterContextToolbar")
        character_context_toolbar_layout = QHBoxLayout(self.character_context_toolbar)
        character_context_toolbar_layout.setContentsMargins(8, 3, 8, 3)
        character_context_toolbar_layout.addStretch(1)
        self.character_context_toggle_button = QPushButton("Character Context")
        self.character_context_toggle_button.setCheckable(True)
        self.character_context_toggle_button.setToolTip(
            "Show preview-only authored face pieces and optional compatible hair/body context."
        )
        self.character_context_toggle_button.setVisible(False)
        self.character_context_toggle_button.setEnabled(False)
        character_context_toolbar_layout.addWidget(self.character_context_toggle_button)
        # Live Link: Pick from Game, shown only while Crimson Live Edit is connected; the row shows for it too.
        from cdmw.ui.live_link.pick_button import PickFromGameButton

        self.live_link_pick_button = PickFromGameButton("mesh", self.character_context_toolbar)
        character_context_toolbar_layout.addWidget(self.live_link_pick_button)
        from cdmw.ui.live_link.preview import PreviewInLiveEditButton
        from cdmw.ui.live_link.studio_previews import mesh_geometry_spec, mesh_original_spec, mesh_painted_material_spec

        # The working mesh (geometry and the panels' materials); the painted material and the game's own
        # model are in its menu.
        self.live_link_preview_button = PreviewInLiveEditButton(
            lambda: mesh_geometry_spec(self), op="import", label="Preview in Live Edit",
            parent=self.character_context_toolbar,
            extra=(("Preview Painted Material in Live Edit", lambda: mesh_painted_material_spec(self), "import"),
                   ("Preview Original Model in Live Edit", mesh_original_spec, "original")))
        character_context_toolbar_layout.addWidget(self.live_link_preview_button)
        has_character_context = character_context_service is not None
        toolbar = self.character_context_toolbar
        self.live_link_pick_button.availability_changed.connect(
            lambda available: toolbar.setVisible(has_character_context or available))
        toolbar.setVisible(has_character_context or self.live_link_pick_button.available)
        root.addWidget(self.character_context_toolbar)

        self.empty_state = self._build_empty_state()
        root.addWidget(self.empty_state)

        self.workspace_stack = QStackedWidget(self)
        self.workspace_stack.setObjectName("MeshEditorWorkspaceStack")
        self.standalone_workspace = self._build_standalone_workspace()
        textures_dock = getattr(self.standalone_workspace, "textures_dock", None)
        if textures_dock is not None:
            from cdmw.ui.mesh_editor.textures_panel import remember_dock_layout

            tools = getattr(self.standalone_workspace, "texture_tools_dock", None)
            docks = (textures_dock, tools) if tools is not None else (textures_dock,)
            remember_dock_layout(self.standalone_workspace.dock_host, docks, getattr(self, "settings", None))
            texture_panels = self.standalone_workspace.texture_panels
            texture_panels.use_settings(getattr(self, "settings", None))
            textures_dock.texture_activated.connect(self.open_texture_in_window)
            # Pointing at a part or one of its textures lights that part up on the model.
            textures_dock.part_hovered.connect(
                lambda part: self.live_edit.highlight_part_in_view(part if part >= 0 else None))
            textures_dock.texture_refused.connect(lambda reason: self.status_message_requested.emit(reason, True))
            if tools is not None:
                tools.settings = getattr(self, "settings", None)
                file_name = getattr(tools.settings, "fileName", None)
                if callable(file_name) and file_name():
                    tools.base_dir = Path(file_name()).parent
                tools.texture_edited.connect(self._on_texture_window_edit)
                # Select From Mesh Selection reads this document's editing session.
                tools.mesh_session_reader = lambda: getattr(self, "standalone_rust_authoring_session", None)
                tools.texture_parts_reader = textures_dock.texture_parts
                tools.status_message.connect(self.status_message_requested.emit)
                # One history for mesh and texture edits (B item 4).
                from cdmw.ui.mesh_editor.shared_history_routing import step_from_dock, texture_history_changed

                tools.step_handler = lambda step: step_from_dock(self.live_edit, step)
                tools.history_moved.connect(lambda: texture_history_changed(self.live_edit))
        from cdmw.ui.mesh_editor.hair_flow import build_hair_entry_bar
        entry_bar = build_hair_entry_bar(
            self, close_button=self.standalone_workspace.close_session_button,
        )
        from cdmw.ui.mesh_editor.saved_work_naming import (
            DraftNameLabel,
            name_current_draft,
        )

        # The open draft on the left, the actions that leave it on the right.
        entry_layout = entry_bar.layout()
        self.draft_name_label = DraftNameLabel(entry_bar)
        self.draft_name_label.setObjectName("HintLabel")
        self.draft_name_button = QPushButton("Name Draft...", entry_bar)
        self.draft_name_button.setObjectName("MeshEditorNameDraftButton")
        self.draft_name_button.setToolTip("Name this mesh's draft and choose its project in Drafts & Mods.")
        self.draft_name_button.clicked.connect(lambda _checked=False: name_current_draft(self))
        entry_layout.insertWidget(0, self.draft_name_label, 0)
        entry_layout.insertWidget(1, self.draft_name_button)
        self.saved_work_button = QPushButton("Continue Earlier Work...", entry_bar)
        self.saved_work_button.setObjectName("MeshEditorSavedWorkButton")
        self.saved_work_button.setToolTip(
            "Open your saved drafts and built mods, and continue editing one of them."
        )
        self.saved_work_button.clicked.connect(lambda _checked=False: self.saved_work_requested.emit(""))
        entry_layout.insertWidget(entry_layout.indexOf(self.hair_entry_button), self.saved_work_button)
        self.open_local_mesh_button = QPushButton("Open Local Mesh...", entry_bar)
        self.open_local_mesh_button.setObjectName("MeshEditorOpenLocalMeshButton")
        self.open_local_mesh_button.setToolTip(
            "Open a loose .pac, .pam, or .pamlod mesh file directly from disk."
        )
        self.open_local_mesh_button.clicked.connect(lambda _checked=False: self.open_local_mesh_requested.emit())
        entry_layout.insertWidget(entry_layout.indexOf(self.saved_work_button), self.open_local_mesh_button)
        if textures_dock is not None:
            # The clear option to show the Textures panel: off until it is clicked,
            # and the choice is remembered.
            self.textures_toggle_button = QPushButton("Textures", entry_bar)
            self.textures_toggle_button.setObjectName("MeshEditorTexturesToggle")
            self.textures_toggle_button.setCheckable(True)
            self.textures_toggle_button.setToolTip(
                "Show or hide the Textures panel beside the 3D view. It lists each part's textures; "
                "double-click one to edit it in the Texture Editor."
            )
            self.textures_toggle_button.setChecked(texture_panels.wanted)
            self.textures_toggle_button.toggled.connect(texture_panels.set_wanted)
            texture_panels.wanted_changed.connect(self.textures_toggle_button.setChecked)
            entry_layout.insertWidget(entry_layout.indexOf(self.saved_work_button), self.textures_toggle_button)
        self.draft_name_button.setVisible(False)
        self.draft_name_label.setVisible(False)
        root.insertWidget(0, entry_bar)
        self.embedded_builder_host = QFrame(self)
        self.embedded_builder_host.setObjectName("MeshEditorEmbeddedBuilderHost")
        self.embedded_builder_host.setFrameShape(QFrame.Shape.NoFrame)
        self.embedded_builder_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.embedded_builder_host_layout = QVBoxLayout(self.embedded_builder_host)
        self.embedded_builder_host_layout.setContentsMargins(0, 0, 0, 0)
        self.embedded_builder_host_layout.setSpacing(0)

        self.workspace_stack.addWidget(self.standalone_workspace)
        self.workspace_stack.addWidget(self.embedded_builder_host)
        self.workspace_stack.addWidget(self._build_draft_choice_page())
        self.workspace_stack.setCurrentWidget(self.standalone_workspace)
        self.character_context_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.character_context_splitter.setChildrenCollapsible(True)
        self.character_context_splitter.addWidget(self.workspace_stack)
        if character_context_service is not None:
            from cdmw.ui.character_context_panel import CharacterContextPanel

            self.character_context_panel = CharacterContextPanel(
                character_context_service,
                surface_label="Mesh Editor",
                parent=self.character_context_splitter,
            )
        else:
            self.character_context_panel = QFrame(self.character_context_splitter)
        self.character_context_panel.setVisible(False)
        self.character_context_splitter.addWidget(self.character_context_panel)
        self.character_context_splitter.setCollapsible(0, False)
        self.character_context_splitter.setCollapsible(1, True)
        self.character_context_splitter.setStretchFactor(0, 1)
        self.character_context_splitter.setStretchFactor(1, 0)
        self.character_context_splitter.setSizes([920, 0])
        root.addWidget(self.character_context_splitter, 1)
        self.character_context_toggle_button.toggled.connect(
            self._toggle_mesh_editor_character_context
        )
        if character_context_service is not None:
            self.character_context_panel.panel_hidden.connect(
                lambda: self.character_context_toggle_button.setChecked(False)
            )
            character_context_service.selection_changed.connect(
                self._handle_mesh_character_context_selection
            )
            character_context_service.package_started.connect(
                self._handle_mesh_character_context_package_started
            )
            character_context_service.package_ready.connect(
                self._handle_mesh_character_context_package_ready
            )
            character_context_service.package_failed.connect(
                self._handle_mesh_character_context_package_failed
            )

        self._sync_state()
        self.setAcceptDrops(True)
        for drop_surface in (
            self.empty_state,
            self.standalone_workspace,
            getattr(self, "standalone_native_host_frame", None),
        ):
            if drop_surface is not None:
                drop_surface.setAcceptDrops(True)
                drop_surface.installEventFilter(self)
        install_mesh_editor_destroyed_worker_guard(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API
        from PySide6.QtCore import QEvent

        event_type = event.type()
        if event_type in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            from cdmw.ui.mesh_editor.local_mesh_drop import can_accept_drop_urls

            mime = event.mimeData() if hasattr(event, "mimeData") else None
            if mime is not None and mime.hasUrls() and can_accept_drop_urls(mime.urls()):
                event.acceptProposedAction()
                return True
        elif event_type == QEvent.Type.Drop:
            from cdmw.ui.mesh_editor.local_mesh_drop import drop_urls_to_paths

            mime = event.mimeData() if hasattr(event, "mimeData") else None
            paths = drop_urls_to_paths(mime.urls() if mime is not None else ())
            if paths:
                event.acceptProposedAction()
                self.dropped_paths_requested.emit(paths)
                return True
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt API
        from cdmw.ui.mesh_editor.local_mesh_drop import can_accept_drop_urls

        mime = event.mimeData() if hasattr(event, "mimeData") else None
        if mime is not None and mime.hasUrls() and can_accept_drop_urls(mime.urls()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt API
        from cdmw.ui.mesh_editor.local_mesh_drop import drop_urls_to_paths

        mime = event.mimeData() if hasattr(event, "mimeData") else None
        paths = drop_urls_to_paths(mime.urls() if mime is not None else ())
        if paths:
            event.acceptProposedAction()
            self.dropped_paths_requested.emit(paths)
            return
        super().dropEvent(event)


__all__ = sorted(name for name in (*globals(), *_LAZY_EXPORTS) if not name.startswith("_"))


# Tab code, other mixins and tests use the editor's names on the tab.
install_live_edit_forwarders(MeshEditorTab)
