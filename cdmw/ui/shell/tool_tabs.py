"""Shell-owned construction for primary workspace tool tabs."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget

from cdmw.ui.shell.lazy_tool_tab import LazyToolTab, as_label, created_tool_widget


_texture_editor_tab_class: type | None = None
_texture_editor_import_error: ModuleNotFoundError | None = None
_texture_editor_import_attempted = False

_LAZY_TOOL_PRELOAD_MODULES: dict[str, tuple[str, ...]] = {
    # These modules are intentionally Qt-free. Importing a module that defines
    # QWidget/QObject classes on a worker thread can register Qt types from the
    # wrong thread and crash during teardown. The feature module itself remains
    # in the factory and is imported on the GUI thread after these heavy pure
    # Python/data dependencies are warm.
    "mesh_editor": (
        "cdmw.models",
        "cdmw.ui.localization_catalogs_v2",
        "cdmw.domain.archives.constants",
        "cdmw.modding.static_mesh_types",
        "cdmw.core.upscale_profiles",
    ),
    "item_icons": (
        "cdmw.models",
        "cdmw.ui.localization_catalogs_v2",
        "cdmw.services.archive_preview_service",
        "PIL.Image",
        "numpy",
    ),
    "new_item_studio": (
        "cdmw.ui.new_item.controller",
        "cdmw.models",
        "cdmw.ui.localization_catalogs_v2",
        "cdmw.modding.static_mesh_types",
        "cdmw.core.upscale_profiles",
        "PIL.Image",
        "numpy",
    ),
    "mod_management": (
        "cdmw.ui.new_item.controller",
        "cdmw.services.dmm_conflict_service",
        "cdmw.services.patch_health_service",
        "cdmw.services.dmm_inventory_service",
    ),
    "placement_studio": (
        "numpy",
        "tools.placement_studio.corpus",
        "tools.placement_studio.model",
        "tools.placement_studio.skeleton",
        "tools.placement_studio.resolver",
        "tools.placement_studio.session",
        "tools.placement_studio.editing",
        "tools.placement_studio.armour",
        "tools.placement_studio.loading",
        "tools.placement_studio.archive_loading",
        "tools.placement_studio.meshes",
        "tools.placement_studio.skinning",
        "tools.placement_studio.carry",
        "tools.placement_studio.clips",
        "tools.placement_studio.preflight",
    ),
    "replace_assistant": (
        "cdmw.models",
        "cdmw.ui.localization_catalogs_v2",
        "PIL.Image",
        "numpy",
    ),
    "recolor_variants": (
        "cdmw.models",
        "cdmw.ui.localization_catalogs_v2",
        "PIL.Image",
        "numpy",
    ),
    "texture_editor": (
        "cdmw.models",
        "cdmw.ui.localization_catalogs_v2",
        "cdmw.core.upscale_profiles",
        "PIL.Image",
        "numpy",
    ),
    "research": (
        "cdmw.models",
        "cdmw.ui.localization_catalogs_v2",
        "cdmw.domain.research.contracts",
        "PIL.Image",
        "numpy",
    ),
    "text_search": (
        "cdmw.models",
        "cdmw.ui.localization_catalogs_v2",
    ),
    "settings": (
        "cdmw.services.mesh_service",
    ),
}

_LAZY_TOOL_UI_MODULES: dict[str, tuple[str, ...]] = {
    "mesh_editor": ("cdmw.ui.mesh_editor.tab",),
    "model_library": ("cdmw.ui.model_library",),
    "item_icons": ("cdmw.ui.item_icons",),
    "new_item_studio": ("cdmw.ui.new_item.rust_ui_tab",),
    "replace_assistant": ("cdmw.ui.replace_assistant_tab",),
    "recolor_variants": ("cdmw.ui.recolor_variants_tab",),
    "texture_editor": ("cdmw.ui.texture_editor_tab",),
    "mod_management": ("cdmw.ui.tools.mod_management",),
    "placement_studio": ("tools.placement_studio.tab",),
    "format_explorer": ("tools.format_explorer.tab",),
    "translation_studio": ("tools.translation_studio.tab",),
    "game_tables": ("cdmw.ui.game_tables.studio",),
    "research": ("cdmw.ui.research",),
    "text_search": ("cdmw.ui.text_search",),
    "settings": ("cdmw.ui.settings_tab",),
}


def _preload_lazy_tool_modules(module_names: tuple[str, ...]) -> None:
    for module_name in module_names:
        importlib.import_module(module_name)


def _prepare_lazy_tool_ui_modules(module_names: tuple[str, ...]) -> None:
    for module_name in module_names:
        try:
            importlib.import_module(module_name)
        except Exception:
            # The owning factory retains its existing unavailable/error path.
            # This phase only separates UI-module import from widget construction.
            pass


def _load_texture_editor_tab_class() -> type | None:
    global _texture_editor_import_attempted, _texture_editor_import_error, _texture_editor_tab_class
    if _texture_editor_import_attempted:
        return _texture_editor_tab_class
    _texture_editor_import_attempted = True
    try:
        from cdmw.ui.texture_editor_tab import TextureEditorTab
    except ModuleNotFoundError as exc:
        if (exc.name or "") not in {"cv2", "numpy", "PIL"}:
            raise
        _texture_editor_import_error = exc
        _texture_editor_tab_class = None
    else:
        _texture_editor_tab_class = TextureEditorTab
    return _texture_editor_tab_class


class ShellToolTabsMixin:
    """Register optional tools cheaply; build each tool on first use."""

    def _add_lazy_shell_tool(
        self,
        title: str,
        key: str,
        factory: Callable[[], QWidget],
    ) -> LazyToolTab:
        module_names = _LAZY_TOOL_PRELOAD_MODULES.get(key, ())
        ui_module_names = _LAZY_TOOL_UI_MODULES.get(key, ())
        container = LazyToolTab(
            factory,
            prepare=(
                lambda module_names=module_names: _preload_lazy_tool_modules(module_names)
            )
            if module_names
            else None,
            prepare_ui=(
                lambda module_names=ui_module_names: _prepare_lazy_tool_ui_modules(module_names)
            )
            if ui_module_names
            else None,
        )
        container.setObjectName(key)
        container.when_created(self._finish_lazy_shell_tool)
        container.loading_changed.connect(
            lambda busy, tool_key=key: self._handle_tool_loading_changed(tool_key, busy)
        )
        return container

    def _any_tool_loading(self) -> bool:
        return bool(getattr(self, "_active_loading_tool_keys", ()))

    def _handle_tool_loading_changed(self, tool_key: str, busy: bool) -> None:
        active = getattr(self, "_active_loading_tool_keys", None)
        if active is None:
            active = set()
            self._active_loading_tool_keys = active
        if busy:
            active.add(tool_key)
        else:
            active.discard(tool_key)
        self._any_tool_loading_flag = bool(active)
        if getattr(self, "is_compact_shell", False):
            workspace = getattr(self, "compact_workspace", None)
            setter = getattr(workspace, "set_tool_loading", None) if workspace is not None else None
            if callable(setter):
                setter(tool_key, bool(busy))

    def _finish_lazy_shell_tool(self, widget: QWidget) -> None:
        if self.ui_localizer.language_code != "en":
            self.ui_localizer.apply(widget)
        from cdmw.ui.shell.theme_controller import apply_window_ui_fonts

        app = QApplication.instance()
        if app is not None:
            apply_window_ui_fonts(widget, app, settings=self.settings)
        self._cache_responsive_control_widgets()
        self._apply_responsive_window_defaults(
            apply_expensive_metrics=False,
            adjust_window_geometry=False,
        )
        tool_key = next(
            (
                key
                for key, container in getattr(self, "_tool_widgets_by_key", {}).items()
                if created_tool_widget(container) is widget
            ),
            "",
        )
        if getattr(self, "is_compact_shell", False) and tool_key:
            workspace = getattr(self, "compact_workspace", None)
            if workspace is not None:
                workspace.notify_tool_widget_ready(tool_key)

    def _create_mesh_editor_tab(self) -> QWidget:
        # P15: one Mesh Editor per open document, under a tab strip.
        from cdmw.ui.mesh_editor.documents import MeshDocumentsView

        return MeshDocumentsView(self._build_mesh_editor_document)

    def _build_mesh_editor_document(self, parent: QWidget | None = None) -> QWidget:
        from cdmw.domain.archives.constants import ARCHIVE_MESH_EXTENSIONS
        from cdmw.ui.mesh_editor.tab import MeshEditorTab

        def _archive_mutations() -> object | None:
            services = getattr(getattr(self, "app_context", None), "services", None)
            require = getattr(services, "require_archive_mutations", None)
            return require() if callable(require) else None

        def _archive_material_preview_model() -> object | None:
            result = getattr(self.archive, "current_archive_preview_result", None)
            return getattr(result, "preview_model", None)

        tab = MeshEditorTab(
            settings=self.settings,
            theme_key=self.current_theme_key,
            get_archive_texture_entries_by_normalized_path=lambda: getattr(
                self.archive, "archive_entries_by_normalized_path", {}
            )
            or {},
            get_archive_texture_entries_by_basename=lambda: getattr(
                self.archive, "archive_entries_by_basename", {}
            )
            or {},
            get_archive_sidecar_entries_by_texture_path=lambda: getattr(
                self.archive, "archive_sidecar_entries_by_texture_path", {}
            )
            or {},
            get_archive_sidecar_entries_by_texture_basename=lambda: getattr(
                self.archive, "archive_sidecar_entries_by_texture_basename", {}
            )
            or {},
            # True while the deferred path-lookup build is missing and being
            # started or warmed, so the Mesh Editor can hold its material
            # resolution instead of resolving against empty indexes. The
            # Archive Browser preview makes the identical call before it
            # previews a model.
            ensure_archive_texture_indexes=lambda: bool(
                callable(getattr(self.archive, "_archive_catalogue_lookup_pending", None))
                and self.archive._archive_catalogue_lookup_pending()
            ),
            get_archive_mutation_service=_archive_mutations,
            get_archive_material_preview_model=_archive_material_preview_model,
            character_context_service=getattr(self.archive, "character_context_service", None),
            parent=parent,
        )
        tab.status_message_requested.connect(
            lambda message, is_error: self.set_status_message(
                message, error=is_error, tool_key="mesh_editor"
            )
        )
        runtime_recorder = getattr(self, "_record_runtime_event", None)
        if callable(runtime_recorder):
            tab.runtime_event_requested.connect(
                lambda event, fields, sink=runtime_recorder: sink(event, **dict(fields or {}))
            )
        tab.open_archive_session_requested.connect(self._launch_archive_mesh_editor_for_entry)
        tab.open_local_mesh_requested.connect(self._open_local_mesh_editor_file)
        tab.dropped_paths_requested.connect(
            lambda paths, current=tab: self._handle_mesh_editor_dropped_paths(current, paths)
        )
        from cdmw.ui.mesh_editor.item_set_preparation import switch_item_piece
        tab.switch_item_piece_requested.connect(lambda index: switch_item_piece(self, index))
        tab.archive_result_ready.connect(self.archive.add_mesh_editor_result)
        tab.saved_work_requested.connect(self._open_mesh_editor_saved_work)
        tab.open_archive_target_requested.connect(self._mesh_editor_show_archive_target_requested)
        tab.replace_from_archive_requested.connect(self._mesh_editor_replace_from_archive_requested)
        tab.mesh_action_requested.connect(self._mesh_editor_action_requested)
        current_entry = self.archive._current_archive_entry()
        tab.set_archive_selection(
            current_entry
            if current_entry is not None and current_entry.extension in ARCHIVE_MESH_EXTENSIONS
            else None
        )
        return tab

    def _create_saved_work_tab(self) -> QWidget:
        from cdmw.ui.mesh_editor.saved_work_page import SavedWorkPage
        from cdmw.ui.mesh_editor.saved_work_sources import SavedWorkSourceResolver

        # The page resolves its own game files; continuing uses the bridge's
        # resolver so a status check cannot cancel a pending continue.
        page = SavedWorkPage(
            draft_root=self._mesh_saved_work_root(),
            source_resolver=SavedWorkSourceResolver(self.archive, self),
            active_draft_manifest=self._mesh_saved_work_active_draft,
        )
        page.continue_requested.connect(self._continue_mesh_saved_work)
        page.project_workspace.dry_run_requested.connect(self._open_conflict_dry_run)
        page.status_message_requested.connect(
            lambda message, is_error: self.set_status_message(message, error=is_error, tool_key="saved_work")
        )
        return page

    def _create_model_library_tab(self) -> QWidget:
        from cdmw.ui.model_library import ModelLibraryTab

        tab = ModelLibraryTab(
            settings=self.settings,
            base_dir=self.settings_file_path.parent,
            theme_key=self.current_theme_key,
            record_runtime_event=getattr(self, "_record_runtime_event", None),
            model_library_service=self.app_context.services.require_model_library(),
        )
        tab.status_message_requested.connect(
            lambda message, is_error: self.set_status_message(
                message, error=is_error, tool_key="model_library"
            )
        )
        tab.use_in_new_item_studio_requested.connect(self._use_model_in_new_item_studio)
        tab.preview_mesh_requested.connect(self._preview_model_library_mesh)
        tab.item_icon_source_generated.connect(self.textures._handle_model_library_item_icon_generated)
        return tab

    def _create_text_search_tab(self) -> QWidget:
        from cdmw.ui.text_search import TextSearchTab

        tab = TextSearchTab(
            settings=self.settings,
            base_dir=self.settings_file_path.parent,
            theme_key=self.current_theme_key,
            archive_catalogue_service=getattr(self.archive, "archive_catalogue_service", None),
        )
        tab.status_message_requested.connect(
            lambda message, is_error: self.set_status_message(
                message, error=is_error, tool_key="text_search"
            )
        )
        remote_bridge = getattr(self.archive, "archive_remote_bridge", None)
        if remote_bridge is not None and remote_bridge.displays_v2 and remote_bridge.current_session is not None:
            tab.set_archive_catalogue_session(remote_bridge.current_session)
        else:
            tab.set_archive_entries(
                getattr(self.archive, "archive_entries", []),
                self.archive.archive_package_root_edit.text().strip(),
            )
        return tab

    def _publish_archive_catalogue_session_to_consumers(
        self,
        session: object,
        query_handle: object = None,
    ) -> None:
        for tab_name in ("text_search_tab", "replace_assistant_tab"):
            tab = created_tool_widget(getattr(self, tab_name, None))
            if tab is None:
                continue
            setter = getattr(tab, "set_archive_catalogue_session", None)
            if callable(setter):
                setter(session)
        research_tab = created_tool_widget(getattr(self, "research_tab", None))
        research_setter = getattr(research_tab, "set_archive_catalogue_context", None)
        if callable(research_setter):
            research_setter(session, query_handle)

    def _research_archive_browser_tree_state(self) -> dict[str, object]:
        remote_bridge = getattr(self.archive, "archive_remote_bridge", None)
        if remote_bridge is not None and remote_bridge.displays_v2:
            return {}
        return {
            "entries": self.archive.archive_filtered_entries,
            "tree_child_folders": self.archive.archive_tree_child_folders,
            "tree_direct_files": self.archive.archive_tree_direct_files,
            "tree_folder_entry_indexes": self.archive.archive_tree_folder_entry_indexes,
            "tree_folder_preview_stats": self.archive.archive_tree_folder_preview_stats,
            "tree_index_ready": self.archive.archive_tree_index_ready,
        }

    def _create_research_tab(self) -> QWidget:
        from cdmw.ui.research import ResearchTab

        tab = ResearchTab(
            settings=self.settings,
            base_dir=self.settings_file_path.parent,
            get_archive_entries=lambda: self.archive.archive_entries,
            get_filtered_archive_entries=lambda: self.archive.archive_filtered_entries,
            get_original_root=lambda: self.textures.original_dds_edit.text(),
            get_output_root=lambda: self.textures.output_root_edit.text(),
            get_app_config=self.textures.collect_config,
            get_current_archive_path=self.archive.current_archive_path_for_research,
            get_current_text_search_path=lambda: self.text_search_tab.current_result_path(),
            get_current_compare_path=self.textures.current_compare_path_for_research,
            get_archive_browser_tree_state=self._research_archive_browser_tree_state,
            archive_catalogue_service=getattr(self.archive, "archive_catalogue_service", None),
        )
        tab.set_theme(self.current_theme_key)
        tab.status_message_requested.connect(
            lambda message, is_error: self.set_status_message(
                message, error=is_error, tool_key="research"
            )
        )
        tab.focus_archive_browser_requested.connect(lambda: self._activate_tool_widget(self.archive_browser_tab))
        tab.extract_related_set_requested.connect(self.archive.extract_related_archive_set_from_paths)
        tab.review_reference_in_text_search_requested.connect(self.textures._review_reference_in_text_search)
        remote_bridge = getattr(self.archive, "archive_remote_bridge", None)
        if remote_bridge is not None and remote_bridge.displays_v2 and remote_bridge.current_session is not None:
            tab.set_archive_catalogue_context(remote_bridge.current_session, remote_bridge.model.query_handle)
        return tab

    def _create_replace_assistant_tab(self) -> QWidget:
        from cdmw.ui.replace_assistant_tab import ReplaceAssistantTab

        tab = ReplaceAssistantTab(
            workspace=self.textures,
            settings=self.settings,
            base_dir=self.settings_file_path.parent,
            get_archive_entries=lambda: self.archive.archive_entries,
            get_original_root=lambda: self.textures.original_dds_edit.text(),
            get_current_config=self.textures.collect_config,
            archive_catalogue_service=getattr(self.archive, "archive_catalogue_service", None),
        )
        tab.status_message_requested.connect(
            lambda message, is_error: self.set_status_message(
                message, error=is_error, tool_key="replace_assistant"
            )
        )
        tab.open_in_texture_editor_requested.connect(self.textures._open_source_in_texture_editor)
        remote_bridge = getattr(self.archive, "archive_remote_bridge", None)
        if remote_bridge is not None and remote_bridge.displays_v2 and remote_bridge.current_session is not None:
            tab.set_archive_catalogue_session(remote_bridge.current_session)
        else:
            tab.set_archive_entries(
                getattr(self.archive, "archive_entries", []),
                self.archive.archive_package_root_edit.text().strip(),
            )
        return tab

    def _create_recolor_variants_tab(self) -> QWidget:
        from cdmw.ui.recolor_variants_tab import RecolorVariantsTab

        tab = RecolorVariantsTab(
            settings=self.settings,
            base_dir=self.settings_file_path.parent,
            workspace=self.textures,
        )
        tab.status_message_requested.connect(
            lambda message, is_error: self.set_status_message(
                message, error=is_error, tool_key="recolor_variants"
            )
        )
        tab.open_recolor_target_in_editor_requested.connect(self.textures._open_recolor_variant_target_in_texture_editor)
        return tab

    def _create_texture_editor_tab(self) -> QWidget:
        texture_editor_tab_class = _load_texture_editor_tab_class()
        if texture_editor_tab_class is None:
            from cdmw.ui.texture_workflow.unavailable_editor import UnavailableTextureEditorTab

            tab = UnavailableTextureEditorTab(_texture_editor_import_error)
        else:
            tab = texture_editor_tab_class(
                workspace_job=self.textures.job,
                settings=self.settings,
                base_dir=self.settings_file_path.parent,
                get_png_root=lambda: self.textures.png_root_edit.text(),
                get_original_dds_root=lambda: self.textures.original_dds_edit.text(),
                get_archive_entries=lambda: self.archive.archive_entries,
                get_current_config=self.textures.collect_config,
                # About 0.2 s of widget building, one part per event-loop turn.
                build_in_steps=True,
            )

        def finish_setup() -> None:
            tab.set_ui_translator(self.ui_localizer.translate)
            tab.sync_ui_font_from_application()

        after_construction = getattr(tab, "after_construction", None)
        if callable(after_construction):
            after_construction(finish_setup)
        else:
            finish_setup()
        tab.status_message_requested.connect(
            lambda message, is_error: self.set_status_message(
                message, error=is_error, tool_key="texture_editor"
            )
        )
        tab.browse_archive_requested.connect(self.textures._show_archive_browser_from_texture_editor)
        tab.open_in_compare_requested.connect(self.textures._show_compare_from_texture_editor)
        tab.send_to_replace_assistant_requested.connect(self.textures._handle_texture_editor_send_to_replace_assistant)
        tab.send_to_texture_workflow_requested.connect(self.textures._handle_texture_editor_send_to_texture_workflow)
        tab.send_to_item_icons_requested.connect(self.textures._handle_texture_editor_send_to_item_icons)
        return tab

    def _create_item_icons_tab(self) -> QWidget:
        from cdmw.services.archive_preview_service import ensure_archive_preview_source
        from cdmw.ui.item_icons import ItemIconLibraryTab

        tab = ItemIconLibraryTab(
            settings=self.settings,
            base_dir=self.settings_file_path.parent,
            get_archive_entries=lambda: (
                self.archive.archive_entries or self.archive._selected_archive_entries()
            ),
            resolve_target_template_path=lambda entry: ensure_archive_preview_source(entry)[0],
            get_current_archive_path=self.archive.current_archive_path_for_research,
            item_icon_service=self.app_context.services.require_item_icons(),
        )
        tab.status_message_requested.connect(
            lambda message, is_error: self.set_status_message(
                message, error=is_error, tool_key="item_icons"
            )
        )
        tab.open_in_texture_editor_requested.connect(self.textures._open_source_in_texture_editor)
        tab.open_target_in_archive_requested.connect(
            lambda target_path: self.textures._show_archive_browser_from_texture_editor(target_path)
        )
        return tab

    def _shared_new_item_controller(self):
        controller = getattr(self, "_new_item_controller", None)
        if controller is None:
            from cdmw.ui.new_item.controller import NewItemStudioController
            from cdmw.ui.shell.close_controller import register_transient_worker_controller

            controller = NewItemStudioController(service=self.app_context.services.new_items, parent=self)
            # Drafts & Mods lists each item package written here, with its draft.
            saved_work_root = getattr(self, "_mesh_saved_work_root", None)
            if callable(saved_work_root) and getattr(self, "settings", None) is not None:
                controller.saved_work_root = saved_work_root()
            self._new_item_controller = controller
            # Archive preloading can own a worker before either tool is opened.
            register_transient_worker_controller(self, controller)
        return controller

    def _create_mod_management_tab(self) -> QWidget:
        from cdmw.services.cache_layout import runtime_cache_layout
        from cdmw.ui.tools.rust_mod_management import RustModManagementTab
        tab = RustModManagementTab(
            window=self, controller=self._shared_new_item_controller(),
            get_package_root=lambda: self.archive.archive_package_root_edit.text(),
            set_package_root=self.archive.archive_package_root_edit.setText,
            repackage_owner=self.archive,
            preview_context={
                "native_preview_core_cache_root": runtime_cache_layout(self.archive.archive_cache_root).native_preview_root,
                "render_settings": self.archive._current_model_preview_render_settings(),
                "cache_mode": self.shell._current_archive_performance_settings().native_preview_cache_mode,
            },
        )
        tab.setObjectName("mod_management")
        tab.status_message_requested.connect(
            lambda message, is_error: self.set_status_message(message, error=is_error, tool_key="mod_management")
        )
        return tab

    def _create_placement_studio_tab(self) -> QWidget:
        """Weapon/armour socket placement and draw-animation retargeting.

        Lazily created like every other tool, which matters more here than elsewhere: the tab
        pins a vanilla baseline from the archives on first open, and that must not run during
        startup. It reports its own failures and never raises into the shell.
        """

        from tools.placement_studio.tab import PlacementStudioTab

        archive = getattr(self, "archive", None)
        services = archive.motion_services() if hasattr(archive, "motion_services") else None
        tab = PlacementStudioTab(settings=self.settings, window=self, services=services)
        tab.setObjectName("placement_studio")
        return tab

    def _create_speed_prefabs_tab(self) -> QWidget:
        """The workspace behind Animation speed, Prefabs and the speed game tables (experimental).

        Not a tab any more: its pages are shown by Motion & Combat, Prefabs & World and Game
        Tables (`cdmw/ui/speed_prefabs/hosting.py`). The Archive Browser builds it, because it
        owns the archive reads and the workers; building it reads nothing.
        """

        return self.archive.create_speed_workspace()

    def _speed_page_slot(self, page: str, object_name: str) -> QWidget:
        """A host tab's page that shows the Speed workspace's ``page`` once it is first opened."""

        from cdmw.ui.speed_prefabs.hosting import HostedPageSlot

        def provide():
            archive = getattr(self, "archive", None)
            found = archive.speed_workspace_page(page) if hasattr(archive, "speed_workspace_page") else None
            if found is None:
                return None
            widget = found[1]
            if self.ui_localizer.language_code != "en":
                self.ui_localizer.apply(widget)
            return widget

        def shown():
            workspace = getattr(getattr(self, "archive", None), "_speed_workspace", None)
            if workspace is not None:
                workspace.page_shown(page)

        return HostedPageSlot(provide, on_shown=shown, object_name=object_name)

    def _create_game_tables_tab(self) -> QWidget:
        """Relational game tables and `.cdpatch` recipes. Building it reads nothing: the
        service is made, and the archives scanned, on the studio's first table read."""

        from cdmw.ui.game_tables.studio import GameTablesStudio

        def service():
            from cdmw.services.game_table_relation_service import for_game

            archive = getattr(self, "archive", None)
            root_edit = getattr(archive, "archive_package_root_edit", None)
            root = str(root_edit.text() if root_edit is not None else "").strip()
            entries = tuple(getattr(archive, "archive_entries", ()) or ())
            return for_game(root, entries=entries or None)

        tab = GameTablesStudio(service_factory=service)
        tab.setObjectName("game_tables")
        tab.add_page("speed_tables", "Speed tables", self._speed_page_slot("tables", "gameTablesSpeedTables"))
        return tab

    def open_game_tables(self, table: str, key: int | None = None) -> None:
        """Show Game Tables at `table` (and row `key`), building the tab if needed."""

        container = getattr(self, "game_tables_tab", None)
        if container is None:
            return

        def apply_request(widget: QWidget) -> None:
            if key is not None and hasattr(widget, "open_row"):
                widget.open_row(str(table), int(key))
            elif hasattr(widget, "open_table"):
                widget.open_table(str(table))

        self._activate_tool_widget(container)
        if isinstance(container, LazyToolTab):
            container.when_created(apply_request)
            container.request_widget()
        else:
            apply_request(container)

    def _create_audio_studio_tab(self) -> QWidget:
        """Wwise names, HIRC trees, the init-bank mixer, voice lines and batch audio (Audio & Voiceover).

        The Archive Browser builds it: it owns the scanned entries and the loose-mod export the
        studio writes through. Opening it reads the two .pasound files on a worker.
        """

        return self.archive.create_audio_studio_workspace()

    def _create_format_explorer_tab(self) -> QWidget:
        """What every game file format can and cannot do, and which tool does it.

        Reads the maintained capability manifest, including evidence and editing
        limits. Lazy like the rest; it touches no archives.
        """

        from tools.format_explorer.tab import FormatExplorerTab

        tab = FormatExplorerTab(activate_tool=self._activate_tool_key)
        tab.setObjectName("format_explorer")
        return tab

    def _create_translation_studio_tab(self) -> QWidget:
        """Search, retranslate and machine-translate the game's string tables.

        Lazy like the rest, and for the same reason as Placement Studio: opening it
        lists the languages in the archives, and a language table is 16-25 MB. Neither
        belongs in startup. It takes the window so it can read the configured archive
        root off the Settings widget rather than assuming the default install path.
        """

        from tools.translation_studio.tab import TranslationStudioTab

        tab = TranslationStudioTab(settings=self.settings, window=self)
        tab.setObjectName("translation_studio")
        return tab

    def _create_new_item_studio_tab(self) -> QWidget:
        """Clone an equipment item into a brand-new one, then export or install it.

        Construction stays lazy; post-startup preloading reads the item, string,
        store, group and language tables without constructing this widget. It takes the
        window so it can read the scanned archive list, reach the mutation service
        for an install, and accept a Model Library source in its normal Model step.
        """

        from cdmw.ui.new_item.rust_ui_tab import RustNewItemStudioTab
        from cdmw.ui.new_item.tab import NewItemStudioTab

        controller = self._shared_new_item_controller()
        preload_gate = getattr(self, "_new_item_preload_gate", None)
        if preload_gate is not None:
            preload_gate.promote()
            controller.promote_snapshot()
        workflow = NewItemStudioTab(window=self, controller=controller)
        tab = RustNewItemStudioTab(window=self, workflow=workflow)
        workspace = getattr(self, "compact_workspace", None)
        if workspace is not None:
            tab.workflow.set_model_status_host(workspace.status_strip.tool_status_host("new_item_studio"))
        # the identities the studio hands out are remembered between sessions, so a second
        # item never takes the first one's key and stem
        tab.controller.persist_issued_identities()
        tab.setObjectName("new_item_studio")
        tab.status_message_requested.connect(
            lambda message, is_error: self.set_status_message(
                message, error=is_error, tool_key="new_item_studio"
            )
        )
        tab.open_archive_entry_requested.connect(self.textures._show_archive_browser_from_texture_editor)
        return tab

    def _schedule_new_item_rust_prewarm(self) -> None:
        from cdmw.workers.new_item_lookup import NewItemLookupLane, NewItemPreloadGate
        from cdmw.ui.shell.close_controller import register_transient_worker_controller

        self._new_item_preload_gate = NewItemPreloadGate()
        preparation = NewItemLookupLane(parent=self)
        register_transient_worker_controller(self, preparation)
        imports_ready = False
        timer = QTimer(self)
        timer.setInterval(1000)

        def prepared(_key, _result):
            nonlocal imports_ready
            imports_ready = True
            prepare_when_idle()

        def prepare_when_idle():
            container = self.new_item_studio_tab
            if getattr(self, "_shutting_down", False) or container._shutdown_requested:
                timer.stop()
                return
            if (not self.isVisible() or getattr(self, "_startup_splash_window", None) is not None
                    or QApplication.activeModalWidget() is not None
                    or self.archive._archive_ui_interactive_active()
                    or bool(getattr(self.archive, "archive_remote_query_pending", False))
                    or self._any_tool_loading()):
                return
            if getattr(self, "_new_item_controller", None) is None and not imports_ready:
                # Importing the controller also imports its parsers and services.
                # A QThread around the later data read does not cover this cost.
                if not preparation.busy:
                    preparation.request('imports', lambda _stop: importlib.import_module('cdmw.ui.new_item.controller'))
                return
            controller = self._shared_new_item_controller()
            if controller.busy:
                return
            if controller.snapshot is not None or controller._snapshot_error:
                timer.stop()
                return
            if self._preload_new_item_archive_data(controller):
                timer.stop()

        preparation.completed.connect(prepared)
        preparation.failed.connect(timer.stop)
        timer.timeout.connect(prepare_when_idle)
        timer.start()

    def _schedule_mod_management_prewarm(self) -> None:
        """Start Mod Management's window hidden once the shell is idle.

        Its Rust presentation checks the helper and starts a process, a few seconds
        that the first click otherwise spends on a loading screen.
        """
        timer = QTimer(self)
        timer.setInterval(2000)

        def prewarm_when_idle():
            container = self.mod_management_tab
            if getattr(self, "_shutting_down", False) or getattr(container, "_shutdown_requested", False):
                timer.stop()
                return
            if (not self.isVisible() or getattr(self, "_startup_splash_window", None) is not None
                    or QApplication.activeModalWidget() is not None
                    or self.archive._archive_ui_interactive_active()
                    or bool(getattr(self.archive, "archive_remote_query_pending", False))
                    or self._any_tool_loading()
                    or not getattr(self.archive, "archive_entries", None)):
                return
            timer.stop()
            if isinstance(container, LazyToolTab):
                def _run_prewarm(widget: QWidget) -> None:
                    if getattr(self, "_shutting_down", False):
                        return
                    prewarm = getattr(widget, "prewarm", None)
                    if callable(prewarm):
                        prewarm()

                container.when_created(_run_prewarm)
                container.request_widget(require_visible=False)
            else:
                prewarm = getattr(container, "prewarm", None)
                if callable(prewarm):
                    prewarm()

        timer.timeout.connect(prewarm_when_idle)
        timer.start()

    def _preload_new_item_archive_data(self, controller) -> bool:
        """Capture the catalogue on the UI thread; read data on the owned worker."""
        from pathlib import Path
        from cdmw.core.archive_resident_index import ResidentArchiveSource

        entries = tuple(self.archive.archive_entries or ())
        root_text = str(self.archive.archive_package_root_edit.text() or "").strip()
        package_root = Path(root_text) if not entries and root_text else None
        catalogue = getattr(self.archive, "archive_catalogue_service", None)
        resident_source = (ResidentArchiveSource.capture(catalogue, package_root)
                           if package_root is not None else None)
        if not entries and catalogue is not None and resident_source is None:
            # The shell can paint before the cached catalogue is published.
            # Starting now would independently parse every PAMT while Browse
            # Archives finishes loading, holding the GIL during decompression.
            return False
        return controller.start_snapshot(
            entries,
            package_root=package_root,
            entries_by_normalized_path=self.archive.archive_entries_by_normalized_path,
            entries_by_basename=self.archive.archive_entries_by_basename,
            entries_by_extension=self.archive.archive_entries_by_extension,
            resident_source=resident_source,
            preload_gate=self._new_item_preload_gate,
        )

    def open_new_item_studio(
        self,
        template_key: int | None = None,
        *,
        model_path: object | None = None,
        item_package: object | None = None,
    ) -> None:
        """Show Create New Item, pointed at `template_key` when one is given.

        `item_package` is a Drafts & Mods launch to continue (``ItemPackageLaunch``).
        """

        container = getattr(self, "new_item_studio_tab", None)
        if container is None:
            return

        def apply_request(widget: QWidget) -> None:
            if template_key is not None and hasattr(widget, "prefill_template"):
                widget.prefill_template(int(template_key))
            if model_path is not None and hasattr(widget, "open_model_source"):
                widget.open_model_source(model_path)
            if item_package is not None and hasattr(widget, "continue_item_package"):
                widget.continue_item_package(item_package)

        self._activate_tool_widget(container)
        if isinstance(container, LazyToolTab):
            container.when_created(apply_request)
            container.request_widget()
        else:
            apply_request(container)

    def _use_model_in_new_item_studio(self, import_path_text: str, _model_payload: object) -> None:
        self.open_new_item_studio(model_path=Path(import_path_text))

    def _create_settings_tab(self) -> QWidget:
        from cdmw.ui.settings_tab import SettingsTab

        settings_tab = SettingsTab(
            settings=self.settings,
            theme_key=self.current_theme_key,
            asset_authoring_service=lambda: self.app_context.services.asset_authoring,
        )
        settings_tab.set_language_options(
            self.ui_localizer.available_languages(),
            current_code=self.ui_localizer.language_code,
        )
        language_combo = getattr(settings_tab, "language_combo", None)
        if language_combo is not None:
            language_combo.setProperty("_i18n_skip_combo_items", True)
        settings_tab.add_setup_paths_sections(self.textures.setup_section, self.textures.paths_section)
        settings_tab.add_archive_locations_section(self.archive.archive_locations_section)
        settings_tab.archive_ignored_folders_group.get_package_root = self.archive.archive_package_root_edit.text
        settings_tab.dmm_mounted_mods_group.bind_game_folder(self.archive.archive_package_root_edit)
        settings_tab.appearance_change_started.connect(self._handle_appearance_change_started)
        settings_tab.appearance_changed.connect(self._handle_appearance_changed)
        settings_tab.language_changed.connect(self._handle_language_changed)
        settings_tab.export_language_requested.connect(self._export_language_file)
        settings_tab.import_language_requested.connect(self._import_language_file)
        settings_tab.export_profile_requested.connect(self.export_profile_action.trigger)
        settings_tab.import_profile_requested.connect(self.import_profile_action.trigger)
        settings_tab.preview_settings_requested.connect(self.archive._open_model_preview_settings_dialog)
        settings_tab.export_profile_button.setEnabled(self.export_profile_action.isEnabled())
        settings_tab.import_profile_button.setEnabled(self.import_profile_action.isEnabled())
        self.export_profile_action.changed.connect(
            lambda tab=settings_tab: tab.export_profile_button.setEnabled(self.export_profile_action.isEnabled())
        )
        self.import_profile_action.changed.connect(
            lambda tab=settings_tab: tab.import_profile_button.setEnabled(self.import_profile_action.isEnabled())
        )
        settings_tab.crash_capture_changed.connect(self._set_crash_capture_enabled)
        settings_tab.model_preview_settings_changed.connect(self.archive._handle_model_preview_settings_changed)
        settings_tab.archive_performance_settings_changed.connect(
            self.archive._handle_archive_performance_settings_changed
        )
        holder = getattr(self, "_deferred_settings_sections_holder", None)
        if holder is not None:
            holder.deleteLater()
            self._deferred_settings_sections_holder = None
        return settings_tab

    def _sync_published_settings_tab(self, settings_tab: QWidget) -> None:
        """Show the values in use now on a Settings tab that has just been published.

        The shell pushes Preview, archive, appearance and language changes only to a
        Settings tab that exists; one built on first visit catches up here, after any
        change made while it was still being built.
        """

        for sync in (
            # First what is saved (a profile import while it was pending writes there),
            # then the in-memory values the shell holds.
            lambda: settings_tab._load_settings(self.current_theme_key),
            lambda: settings_tab._apply_model_preview_controls(self.archive._current_model_preview_render_settings()),
            lambda: settings_tab.sync_archive_performance_controls(self._current_archive_performance_settings()),
            lambda: settings_tab.sync_appearance_controls(self.current_theme_key),
            lambda: settings_tab.set_language_options(
                self.ui_localizer.available_languages(),
                current_code=self.ui_localizer.language_code,
            ),
        ):
            try:
                sync()
            except Exception:
                pass

    def _build_shell_tool_tabs(self, pump_startup_splash: Callable[[str], None]) -> None:
        pump_startup_splash("Preparing settings...")
        self.settings_tab = self._add_lazy_shell_tool(
            "Settings",
            "settings",
            self._create_settings_tab,
        )
        when_created = getattr(type(self.settings_tab), "when_created", None)
        if callable(when_created):
            self.settings_tab.when_created(self._sync_published_settings_tab)
        # Keep the shared setup/paths/archive sections owned inside the window
        # tree (and unshown) until SettingsTab is constructed on first visit.
        holder = QWidget(self.settings_tab)
        holder.setObjectName("DeferredSettingsSectionsHolder")
        holder.hide()
        self._deferred_settings_sections_holder = holder
        for section in (
            self.textures.setup_section,
            self.textures.paths_section,
            self.archive.archive_locations_section,
        ):
            section.setParent(holder)

        pump_startup_splash("Registering optional tools...")
        self.mesh_editor_tab = self._add_lazy_shell_tool(
            "Mesh Editor",
            "mesh_editor",
            self._create_mesh_editor_tab,
        )
        self.saved_work_tab = self._add_lazy_shell_tool(
            "Drafts & Mods", "saved_work", self._create_saved_work_tab
        )
        self.model_library_tab = self._add_lazy_shell_tool(
            "Model Library", "model_library", self._create_model_library_tab
        )
        self.item_icons_tab = self._add_lazy_shell_tool(
            "Icon Creator", "item_icons", self._create_item_icons_tab
        )
        self.new_item_studio_tab = self._add_lazy_shell_tool(
            "Create New Item", "new_item_studio", self._create_new_item_studio_tab
        )
        self._schedule_new_item_rust_prewarm()
        self.replace_assistant_tab = self._add_lazy_shell_tool(
            "Texture Replacer",
            "replace_assistant",
            self._create_replace_assistant_tab,
        )
        self.recolor_variants_tab = self._add_lazy_shell_tool(
            "Texture Recolor",
            "recolor_variants",
            self._create_recolor_variants_tab,
        )
        self.texture_editor_tab = self._add_lazy_shell_tool(
            "Texture Editor",
            "texture_editor",
            self._create_texture_editor_tab,
        )
        self.mod_management_tab = self._add_lazy_shell_tool(
            "Mod Management", "mod_management", self._create_mod_management_tab
        )
        self._schedule_mod_management_prewarm()
        # Mod Management handles CDMW packages only; converting mods between
        # managers is retired with the mod folder tools.
        self.mod_package_tool_action.setEnabled(False)
        self.mod_package_tool_action.setToolTip("Converting mods between mod managers is no longer offered.")
        self.mod_package_tool_action.setVisible(False)
        self.mod_package_retrofit_tab = self.mod_management_tab  # Retained attribute for older integrations.
        # Mesh Editor and Placement are complete workspaces, so both sit directly in the
        # main strip instead of adding a second tab bar above their own workspace controls.
        self.placement_studio_tab = self._add_lazy_shell_tool(
            "Motion & Combat",
            "placement_studio",
            self._create_placement_studio_tab,
        )
        # Built on first use but never on the rail or in the tool stack: its pages are hosted
        # by Motion & Combat, Prefabs & World and Game Tables. Hidden under the window so the
        # close sweep still finds its workers.
        self.speed_prefabs_tab = self._add_lazy_shell_tool(
            "Speed & Prefabs",
            "speed_prefabs",
            self._create_speed_prefabs_tab,
        )
        self.speed_prefabs_tab.setParent(self)
        self.speed_prefabs_tab.hide()
        self.game_tables_tab = self._add_lazy_shell_tool(
            "Game Tables",
            "game_tables",
            self._create_game_tables_tab,
        )
        self.audio_studio_tab = self._add_lazy_shell_tool(
            "Audio & Voiceover",
            "audio_studio",
            self._create_audio_studio_tab,
        )
        self.format_explorer_tab = self._add_lazy_shell_tool(
            "Format Explorer",
            "format_explorer",
            self._create_format_explorer_tab,
        )
        self.translation_studio_tab = self._add_lazy_shell_tool(
            "Translations",
            "translation_studio",
            self._create_translation_studio_tab,
        )
        self.research_tab = self._add_lazy_shell_tool(
            "Research", "research", self._create_research_tab
        )
        self.text_search_tab = self._add_lazy_shell_tool(
            "Text Search", "text_search", self._create_text_search_tab
        )

    def _register_shell_tool_tabs(self) -> None:
        self._initialize_archive_cache_status_chip()
        self.textures.build_job_ui(self.texture_editor_tab, self.recolor_variants_tab, self.replace_assistant_tab)
        self._register_detachable_tool("textures", self.textures, "Textures")
        self._register_detachable_tool("archive_browser", self.archive_browser_tab, "Archive Browser")
        self._register_detachable_tool("mesh_editor", self.mesh_editor_tab, "Mesh Editor")
        self._register_detachable_tool("saved_work", self.saved_work_tab, "Drafts & Mods")
        self._register_detachable_tool("model_library", self.model_library_tab, "Model Library")
        self._register_detachable_tool("research", self.research_tab, "Asset Research")
        self._register_detachable_tool("text_search", self.text_search_tab, "Text Search")
        self._register_detachable_tool("item_icons", self.item_icons_tab, "Icon Creator")
        self._register_detachable_tool("new_item_studio", self.new_item_studio_tab, "Create New Item")
        self._register_detachable_tool("mod_management", self.mod_management_tab, "Mod Management")
        self._register_detachable_tool("placement_studio", self.placement_studio_tab, "Motion & Combat")
        self._register_detachable_tool("game_tables", self.game_tables_tab, "Game Tables")
        self._register_detachable_tool("audio_studio", self.audio_studio_tab, "Audio & Voiceover")
        self._register_detachable_tool("settings", self.settings_tab, "Settings")
        self._register_detachable_tool(
            "format_explorer",
            self.format_explorer_tab,
            "Format Explorer",
            detachable=False,
        )
        self._register_detachable_tool(
            "translation_studio",
            self.translation_studio_tab,
            "Translations",
            detachable=False,
        )
        self._build_window_tool_menu_actions()
        if self.classic_navigation is not None:
            self.classic_navigation.refresh_labels()
        if getattr(self, "is_compact_shell", False):
            from cdmw.ui.shell.compact.registry import compact_tool_spec
            from cdmw.ui.shell.compact.workspace import sync_compact_workspace_selection

            for tool_key, container in self._tool_widgets_by_key.items():
                widget = created_tool_widget(container)
                if widget is None or compact_tool_spec(tool_key) is None:
                    continue
                if self.compact_workspace is not None:
                    self.compact_workspace.notify_tool_widget_ready(tool_key)
            sync_compact_workspace_selection(self)


__all__ = ["ShellToolTabsMixin"]
